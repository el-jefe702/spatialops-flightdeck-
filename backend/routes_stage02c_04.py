"""Auto-split route handler module for SpatialOps Flightdeck API."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import contextlib
import contextvars
import hashlib
import json
import os
import re
import sys
import urllib.parse
from typing import Any

import auth
import billing
import branding
import cad_router
import db
import doc_helpers
import integrations
import job_runner
from request_helpers import (
    is_white_label_locked,
    parse_float_field,
    request_tenant_slug,
    resolve_brand_tenant_scope,
    resolve_effective_white_label,
    resolve_tenant_or_400,
    validate_optional_matter_id,
)
import stage_guards
import tempfile
import typst_runner
import zola_runner
from doc_helpers import (
    safe_slug, safe_join, tenant_dir, matter_dir, list_matter_files, filter_manifest_artifacts,
    typst_escape, typst_str, md_to_typst,
    csv_bom_to_typst_table, strip_forbidden_markers, parse_discovery,
    validate_matter_id, validate_revision,
    ensure_within_data_dir, is_blocked_db_file, sanitize_letterhead_payload, resolve_letterhead_asset_path,
)

STATE_LOCK = db.STATE_LOCK


def _has_valid_image_magic_bytes(head: bytes, ext: str) -> bool:
    """Validate image magic bytes from raw header bytes."""
    ext_l = ext.lower()
    if ext_l == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext_l in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext_l == ".webp":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    return False


def _has_valid_image_magic(path: str, ext: str) -> bool:
    """Validate image magic bytes using standard file I/O (reads at most first 12 bytes)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(12)
    except OSError:
        return False
    return _has_valid_image_magic_bytes(head, ext)


def _resolve_matter_brand(
    self: Any,
    state: dict[str, Any],
    body: dict[str, Any],
    tenant_id: str | None = None,
) -> tuple[bool, dict[str, str] | None, bool]:
    """Validate matter entity and optional brand_override, failing closed on mismatch or white-label conflict."""
    ok_scope, tenant_slug, brand_tenant_id = resolve_brand_tenant_scope(self, body)
    if not ok_scope:
        return False, None, False
    raw_state_entity = state.get("entity")
    try:
        state_key = branding.resolve_entity_key(raw_state_entity, white_label=False)
    except ValueError as exc:
        self._send_json(422, {"status": "ERROR", "error": "invalid_brand", "detail": str(exc)})
        return False, None, False

    explicit_white_label = bool(body.get("white_label", False)) or bool(tenant_slug)
    req_entity = body.get("entity")
    if req_entity is not None:
        try:
            req_key = branding.resolve_entity_key(str(req_entity), white_label=False)
        except ValueError as exc:
            self._send_json(422, {"status": "ERROR", "error": "invalid_brand", "detail": str(exc)})
            return False, None, False
        if (state_key == "it_whitelabel" or tenant_slug) and req_key != "it_whitelabel":
            self._send_json(
                422,
                {
                    "status": "ERROR",
                    "error": "invalid_brand",
                    "detail": f"Entity {req_entity!r} conflicts with white-label lock for matter entity {raw_state_entity!r}",
                },
            )
            return False, None, False
        effective_base_key = req_key
        effective_raw_entity = req_entity
        locked_white_label = explicit_white_label or (state_key == "it_whitelabel") or (req_key == "it_whitelabel")
    else:
        effective_base_key = state_key
        effective_raw_entity = raw_state_entity
        locked_white_label = explicit_white_label or (state_key == "it_whitelabel")

    raw_override = body.get("brand_override")
    if raw_override is not None and str(raw_override).strip() != "":
        try:
            override_key = branding.resolve_entity_key(str(raw_override), white_label=False)
        except ValueError as exc:
            if locked_white_label:
                self._send_json(422, {"status": "ERROR", "error": "invalid_brand", "detail": str(exc)})
            else:
                self._send_json(
                    400,
                    {"error": "invalid_brand_override", "brand_override": str(raw_override)},
                )
            return False, None, False
        if locked_white_label and override_key != "it_whitelabel":
            self._send_json(
                422,
                {
                    "status": "ERROR",
                    "error": "invalid_brand",
                    "detail": (
                        f"Brand override {raw_override!r} conflicts with white-label lock "
                        f"for entity {effective_raw_entity!r}"
                    ),
                },
            )
            return False, None, False
        allow_wl_downgrade = override_key == "it_whitelabel" and explicit_white_label
        if override_key != effective_base_key and not allow_wl_downgrade:
            self._send_json(
                403,
                {
                    "error": "cross_entity_brand_override_forbidden",
                    "message": (
                        f"brand_override {str(raw_override)!r} ({override_key}) does not match "
                        f"matter entity {str(effective_raw_entity)!r} ({effective_base_key})."
                    ),
                    "matter_entity": effective_base_key,
                    "brand_override": override_key,
                },
            )
            return False, None, False

    if not brand_tenant_id:
        if tenant_id:
            brand_tenant_id = tenant_id
        else:
            try:
                brand_tenant_id = db.resolve_request_tenant_id(self, body=body)
            except ValueError:
                brand_tenant_id = None
    try:
        brand = branding.load_brand(
            effective_base_key,
            white_label=locked_white_label,
            tenant_id=brand_tenant_id or tenant_id,
            tenant_slug=tenant_slug,
        )
    except LookupError as exc:
        self._send_json(404, {"status": "ERROR", "error": "tenant_not_found", "detail": str(exc)})
        return False, None, False
    except ValueError as exc:
        self._send_json(422, {"status": "ERROR", "error": "invalid_brand", "detail": str(exc)})
        return False, None, False
    return True, brand, locked_white_label


def _parse_bool_flag(raw: Any, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, str):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return bool(raw)


def _assemble_stage02c_payload(
    *,
    tenant_id: str,
    mid: str,
    slug: str,
    rev: str,
    state: dict[str, Any],
    white_label: bool,
    self_generated_names: set[str],
    ts_override: Any = None,
) -> dict[str, Any]:
    """Assemble and scrub the shared Stage 02c payload consumed by both Typst and Zola."""
    nick = state.get("nickname") or ""
    brief = state.get("intake_summary") or ""
    display_nick = branding.scrub_parent_brands(nick) if white_label else nick
    clean_brief = strip_forbidden_markers(brief)
    if white_label:
        clean_brief = branding.scrub_parent_brands(clean_brief)

    classification = "CLIENT-ISOLATED" if state.get("isolated") else "INTERNAL"
    full_val = float(state.get("full_value_usd") or state.get("quote_usd") or 220.0)
    quote_val = float(state["quote_usd"]) if state.get("quote_usd") is not None else full_val
    credit_val = max(0.0, round(full_val - quote_val, 2))
    tier = str(state.get("pricing_tier", "PARTNER_25"))

    disc = parse_discovery(state)
    raw_questions = disc.get("questions") or []
    scrubbed_questions: list[dict[str, str]] = []
    for q in raw_questions:
        q_text = strip_forbidden_markers(q.get("question", ""))
        a_text = strip_forbidden_markers(q.get("answer", ""))
        if white_label:
            q_text = branding.scrub_parent_brands(q_text)
            a_text = branding.scrub_parent_brands(a_text)
        scrubbed_questions.append(
            {
                "id": str(q.get("id", "SPEC")),
                "question": q_text,
                "answer": a_text,
            }
        )

    # Read produced Spec & BOM from tenant-scoped object storage if present (exact rev first, else highest rev)
    spec_name_opt, spec_raw_opt = doc_helpers.resolve_and_get_matter_text(
        mid, slug, "Spec", ".md", rev=rev, tenant_id=tenant_id
    )
    spec_name_found = spec_name_opt or ""
    spec_raw = spec_raw_opt or ""
    spec_text = strip_forbidden_markers(spec_raw).strip()
    if white_label and spec_text:
        spec_text = branding.scrub_parent_brands(spec_text).strip()

    bom_name_opt, bom_raw_opt = doc_helpers.resolve_and_get_matter_text(
        mid, slug, "BOM_Pricing", ".csv", rev=rev, tenant_id=tenant_id
    )
    bom_name_found = bom_name_opt or ""
    bom_raw_text = bom_raw_opt or ""
    bom_lines = strip_forbidden_markers(bom_raw_text).strip()
    if white_label and bom_lines:
        bom_lines = branding.scrub_parent_brands(bom_lines).strip()

    # Check for latest schematic SVG in tenant-scoped object storage (exact rev first, else highest rev)
    svg_name_opt, svg_bytes = doc_helpers.resolve_and_get_matter_bytes(
        mid, slug, "LaserLayout", ".svg", rev=rev, tenant_id=tenant_id
    )
    svg_name_found = svg_name_opt or ""
    svg_rel_typst = f"/assets/{svg_name_found}" if svg_bytes else ""

    cur_files = filter_manifest_artifacts(
        list_matter_files(tenant_id, mid),
        exclude_names=self_generated_names,
        exclude_invoices=True,
        exclude_handoff_signoff=True,
    )

    build_ts_iso, build_ts_epoch = branding.resolve_build_timestamp(
        state.get("created_at"), override=ts_override
    )

    return {
        "matter_id": mid,
        "slug": slug,
        "revision": rev,
        "display_nick": display_nick,
        "intake_summary": clean_brief,
        "classification": classification,
        "full_val": full_val,
        "quote_val": quote_val,
        "credit_val": credit_val,
        "tier": tier,
        "questions": scrubbed_questions,
        "spec_name": spec_name_found,
        "spec_text": spec_text,
        "bom_name": bom_name_found,
        "bom_lines": bom_lines,
        "svg_name": svg_name_found,
        "svg_bytes": svg_bytes,
        "svg_rel_typst": svg_rel_typst,
        "cur_files": cur_files,
        "build_ts_iso": build_ts_iso,
        "build_ts_epoch": build_ts_epoch,
    }


def _run_stage02c_zola_site_build(
    ctx: job_runner.JobContext,
    *,
    tenant_id: str,
    mid: str,
    rev: str,
    state: dict[str, Any],
    body: dict[str, Any],
    brand: dict[str, str],
    white_label: bool,
    site_zip_name: str,
    site_build_log_name: str,
    site_manifest_name: str,
    is_async: bool,
    non_blocking: bool,
    route_key: str = "POST /api/stage02c/compile-site",
) -> str:
    """Compile and persist a Stage 02c Zola static site without mutating Gate 02c."""
    ctx.check_canceled()
    payload = dict(ctx.data.get("stage02c_payload") or {})
    build_ts_epoch = ctx.data.get("build_ts_epoch")
    extra_static: dict[str, bytes] | None = None
    svg_name = str(payload.get("svg_name") or "").strip()
    svg_bytes_val = payload.get("svg_bytes")
    if svg_name and isinstance(svg_bytes_val, (bytes, bytearray)) and len(svg_bytes_val) > 0:
        extra_static = {os.path.basename(svg_name): bytes(svg_bytes_val)}

    def _run_zola_cancellable(cmd: list[str], env: dict[str, str] | None = None) -> tuple[int, str, str]:
        return ctx.run_subprocess_cancellable(cmd, env=env)

    site_isolated = bool(state.get("isolated", True))
    site_classification = "CLIENT-ISOLATED" if site_isolated else "INTERNAL"
    persisted_log_name = ""
    try:
        site_title = str(payload.get("display_nick") or payload.get("nickname") or mid).strip()
        site_description = f"Matter {mid} ({rev}) Deliverable Portal"
        intake_summary_text = str(payload.get("intake_summary") or "").strip()
        index_sections: list[str] = []
        if intake_summary_text:
            index_sections.append(intake_summary_text)

        extra_pages: list[dict[str, str]] = []
        discovery_rows = payload.get("questions") or payload.get("discovery_rows") or []
        if isinstance(discovery_rows, list) and discovery_rows:
            disc_lines = ["## Locked Discovery", ""]
            for row in discovery_rows:
                if isinstance(row, dict):
                    q = str(row.get("question") or "").strip()
                    a = str(row.get("answer") or "").strip()
                    if q or a:
                        disc_lines.append(f"- **{q}**: {a}")
            if len(disc_lines) > 2:
                disc_md = "\n".join(disc_lines)
                index_sections.append(disc_md)
                extra_pages.append(
                    {
                        "slug": "discovery",
                        "title": "Discovery Record",
                        "description": f"Locked discovery parameters for {mid}",
                        "body": disc_md,
                    }
                )
        spec_md_text = str(ctx.data.get("spec_text") or "").strip()
        if spec_md_text:
            index_sections.append(spec_md_text)
        index_body = "\n\n".join(index_sections) or f"Deliverable package for {mid}."
        bom_raw = ctx.data.get("bom_lines")
        if isinstance(bom_raw, str):
            bom_text = bom_raw.strip()
        elif isinstance(bom_raw, list):
            bom_text = "\n".join(str(line) for line in bom_raw).strip()
        else:
            bom_text = ""
        if bom_text:
            bom_md = "## Bill of Materials\n\n```\n" + bom_text + "\n```"
            extra_pages.append(
                {
                    "slug": "bom",
                    "title": "Bill of Materials",
                    "description": f"Itemized BOM and pricing for {mid}",
                    "body": bom_md,
                }
            )

        with tempfile.TemporaryDirectory(prefix="flightdeck_zola_02c_") as tmp_dir:
            tmp_out_dir = os.path.join(tmp_dir, "public")
            tmp_zip_path = os.path.join(tmp_dir, site_zip_name)
            tmp_log_path = os.path.join(tmp_dir, site_build_log_name)
            try:
                result = zola_runner.build_zola_site(
                    tmp_out_dir,
                    brand["entity"],
                    white_label=white_label,
                    site_title=site_title,
                    site_description=site_description,
                    index_body=index_body,
                    base_url="https://deliverable.invalid",
                    portable_urls=True,
                    extra_pages=extra_pages or None,
                    extra_static_files=extra_static,
                    build_log_path=tmp_log_path,
                    expected_version=zola_runner.REQUIRED_ZOLA_VERSION,
                    source_date_epoch=build_ts_epoch,
                    tenant_id=tenant_id,
                    tenant_slug=brand.get("tenant_slug"),
                    run_cmd=_run_zola_cancellable if is_async else None,
                )
                zip_bytes, zip_sha256 = zola_runner.archive_site_dir(tmp_out_dir, tmp_zip_path)
                with open(tmp_zip_path, "rb") as zf:
                    zip_raw = zf.read()
                site_tree_res = doc_helpers.store_matter_site_tree(
                    mid,
                    rev,
                    tmp_out_dir,
                    tenant_id=tenant_id,
                    isolated=site_isolated,
                    classification=site_classification,
                )
            finally:
                if os.path.isfile(tmp_log_path):
                    try:
                        with open(tmp_log_path, "r", encoding="utf-8") as lf:
                            site_log_raw = lf.read()
                        if site_log_raw:
                            doc_helpers.put_matter_text(
                                mid,
                                site_build_log_name,
                                site_log_raw,
                                tenant_id=tenant_id,
                                content_type="application/json; charset=utf-8",
                                scope="workspace",
                            )
                            persisted_log_name = site_build_log_name
                    except Exception as log_exc:
                        print(
                            f"[stage02c] failed to persist Zola build log for {mid}: {log_exc}",
                            file=sys.stderr,
                            flush=True,
                        )
        doc_helpers.put_matter_bytes(
            mid,
            site_zip_name,
            zip_raw,
            tenant_id=tenant_id,
            content_type="application/zip",
            scope="workspace",
        )
        built_at = db.utc_now()
        site_url = (
            f"/api/stage02/file?tenant_id={urllib.parse.quote(tenant_id)}"
            f"&matter_id={urllib.parse.quote(mid)}&name={urllib.parse.quote(site_zip_name)}"
        )
        manifest_file = str(site_tree_res.get("manifest_name") or site_manifest_name)
        with STATE_LOCK:
            cur = db.get_state(tenant_id, mid)
            ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                route_key, cur, matter_id=mid
            )
            if not ok_guard:
                ctx.data["error_result"] = guard_err
                raise stage_guards.PreconditionConflictError(guard_code, guard_err)
            updated_state = db.update_state(
                tenant_id,
                {
                    "matter_id": mid,
                    "event": (
                        f"Stage 02c compiled static site {site_zip_name} "
                        f"({result.file_count} files · {zip_bytes} bytes · brand={brand['entity']} "
                        f"· sha256={zip_sha256})"
                    ),
                },
            )
        ctx.data["state"] = updated_state
        ctx.data["site_build"] = {
            "status": "PASS",
            "exit_code": result.exit_code,
            "zola_version": result.zola_version,
            "brand": brand["entity"],
            "site_file": site_zip_name,
            "site_bytes": zip_bytes,
            "site_sha256": zip_sha256,
            "manifest_sha256": result.manifest_sha256,
            "site_manifest": manifest_file,
            "site_url": site_url,
            "file_count": result.file_count,
            "total_bytes": result.total_bytes,
            "index_sha256": result.index_sha256,
            "built_at": built_at,
            "build_log": persisted_log_name or site_build_log_name,
            "manifest_file": manifest_file,
            "site_tree_persisted": True,
        }
        return f"Compiled static site {site_zip_name} ({result.file_count} files)"
    except (job_runner.JobCanceledError, stage_guards.PreconditionConflictError):
        raise
    except Exception as exc:
        print(
            f"[stage02c] Zola static site build failed for {mid}: {exc}",
            file=sys.stderr,
            flush=True,
        )
        err_exit = int(getattr(exc, "exit_code", 1))
        err_stderr = str(getattr(exc, "stderr", "") or str(exc))
        err_zola_ver = str(getattr(exc, "zola_version", "") or "")
        err_code = str(getattr(exc, "error_code", "") or "zola_build_failed")
        event_msg = (
            (
                f"Stage 02c static site build failed (non-blocking; Gate 02c unchanged · "
                f"brand={brand['entity']} · exit_code={err_exit}): {exc}"
            )
            if non_blocking
            else (
                f"Stage 02c static site build failed "
                f"(brand={brand['entity']} · exit_code={err_exit}): {exc}"
            )
        )[:240]
        with STATE_LOCK:
            cur = db.get_state(tenant_id, mid)
            ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                route_key, cur, matter_id=mid
            )
            if not ok_guard:
                ctx.data["error_result"] = guard_err
                raise stage_guards.PreconditionConflictError(guard_code, guard_err) from exc
            updated_state = db.update_state(
                tenant_id,
                {
                    "matter_id": mid,
                    "event": event_msg,
                },
            )
        site_err: dict[str, Any] = {
            "status": "ERROR",
            "error_code": err_code,
            "exit_code": err_exit,
            "error": str(exc),
            "stderr": err_stderr,
            "zola_version": err_zola_ver,
            "brand": brand["entity"],
        }
        if persisted_log_name:
            site_err["build_log"] = persisted_log_name
        ctx.data["state"] = updated_state
        ctx.data["site_build"] = site_err
        if non_blocking:
            return f"Static site build degraded ({err_code}, exit_code={err_exit}); Gate 02c unchanged"
        ctx.data["error_result"] = {
            "status": "ERROR",
            "error_code": err_code,
            "exit_code": err_exit,
            "error": str(exc),
            "stderr": err_stderr,
            "brand": brand["entity"],
            "site_build": site_err,
            "state": updated_state,
        }
        raise


def handle_post_stage02c_04(self: Any, path: str, body: dict[str, Any]) -> bool:
    if path == "/api/stage02c/compile":
        if not db.require_write(self):
            return True
        body = stage_guards.strip_untrusted_bypass_keys(body)
        waiver_flags = stage_guards.extract_stage02c_waiver_flags(body)
        principal = db.get_handler_principal(self)
        if waiver_flags and not principal.is_admin():
            self._send_json(
                403,
                {
                    "error": "FORBIDDEN_ADMIN_ONLY",
                    "message": "Stage 02c QA waivers require internal_admin role.",
                    "role": principal.role,
                    "tenant_id": principal.tenant_id,
                    "waiver_flags": waiver_flags,
                },
            )
            return True
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, req_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, req_mid)
        if not ok_access:
            return True
        if body.get("entity") is not None and not db.require_avenue_access(self, str(body.get("entity"))):
            return True
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
                try:
                    mid = validate_matter_id(state["matter_id"])
                except ValueError:
                    self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))})
                    return True
                try:
                    rev = validate_revision(state.get("revision", "v1.1"))
                except ValueError:
                    self._send_json(400, {"error": "invalid_revision", "revision": str(state.get("revision"))})
                    return True
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage02c/compile", state, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        slug = mid
        nick = state.get("nickname") or ""
        brief = state.get("intake_summary") or ""
        ok_brand, brand, white_label = _resolve_matter_brand(self, state, body, tenant_id=tenant_id)
        if not ok_brand or brand is None:
            return True
        typ_name = f"{slug}_Deliverable_{rev}.typ"
        pdf_name = f"{slug}_Deliverable_{rev}.pdf"
        meta_name = f"{slug}_Deliverable_{rev}.meta.json"
        disc = parse_discovery(state)
        is_async = bool(body.get("async", False))
        include_static_site = _parse_bool_flag(body.get("include_static_site", False))
        build_log_name = f"{slug}_Deliverable_{rev}_build_log.json"
        site_zip_name = f"{slug}_Site_{rev}.zip"
        site_build_log_name = f"{slug}_Site_{rev}_build_log.json"
        site_manifest_name = doc_helpers.site_manifest_filename(mid, rev)
        out_names = [typ_name, pdf_name, meta_name, build_log_name]
        if include_static_site:
            out_names.extend([site_zip_name, site_build_log_name, site_manifest_name])
        try:
            for _out_name in out_names:
                doc_helpers.matter_object_key(mid, _out_name, tenant_id=tenant_id)
            if not doc_helpers.is_s3_enabled():
                tdir = tenant_dir(tenant_id, create=True)
                safe_join(tdir, typ_name)
                safe_join(tdir, pdf_name)
                safe_join(tdir, meta_name)
                local_mdir = matter_dir(tenant_id, mid)
                safe_join(local_mdir, pdf_name)
                safe_join(local_mdir, meta_name)
                safe_join(local_mdir, build_log_name)
                if include_static_site:
                    safe_join(local_mdir, site_zip_name)
                    safe_join(local_mdir, site_build_log_name)
                    safe_join(local_mdir, site_manifest_name)
        except ValueError:
            self._send_json(400, {"error": "invalid_path"})
            return True

        strict_warnings_opt = body.get("strict_warnings")
        ts_override = body.get("creation_timestamp")
        if ts_override is None or (isinstance(ts_override, str) and not ts_override.strip()):
            ts_override = body.get("build_timestamp")

        def _step_prepare_typst(ctx: job_runner.JobContext) -> str:
            ctx.check_canceled()
            self_generated_names = {
                typ_name,
                pdf_name,
                meta_name,
                build_log_name,
                site_zip_name,
                site_build_log_name,
                site_manifest_name,
            }
            payload = _assemble_stage02c_payload(
                tenant_id=tenant_id,
                mid=mid,
                slug=slug,
                rev=rev,
                state=state,
                white_label=white_label,
                self_generated_names=self_generated_names,
                ts_override=ts_override,
            )
            display_nick = payload["display_nick"]
            clean_brief = payload["intake_summary"]
            classification = payload["classification"]
            full_val = payload["full_val"]
            quote_val = payload["quote_val"]
            credit_val = payload["credit_val"]
            tier = payload["tier"]
            scrubbed_questions = payload["questions"]
            spec_text = payload["spec_text"]
            bom_lines = payload["bom_lines"]
            svg_rel_typst = payload["svg_rel_typst"]
            svg_name_found = payload["svg_name"]
            svg_bytes = payload["svg_bytes"]
            cur_files = payload["cur_files"]
            build_ts_iso = payload["build_ts_iso"]
            build_ts_epoch = payload["build_ts_epoch"]

            kpi_block = (
                "#kpi_grid((\n"
                f'  (label: "FULL CUSTOM VALUE", value: "${full_val:,.2f}", note: "Baseline scope valuation"),\n'
                f'  (label: "TIER / CREDIT", value: "-${credit_val:,.2f}", note: {typst_str(tier)}),\n'
                f'  (label: "NET LOCKED QUOTE", value: "${quote_val:,.2f}", note: "Commercial parity locked"),\n'
                f'  (label: "QA & FIREWALL", value: "PASS", note: {typst_str(classification)}),\n'
                "))\n"
            )

            qa_block = '#section_bar("01", "Project Scope & Locked Discovery Specifications")\n'
            if clean_brief:
                qa_block += f'#callout_box("SCOPE BRIEF", {typst_str(clean_brief)})\n#v(4pt)\n'
            if scrubbed_questions:
                q_rows = ",\n    ".join(
                    f"({typst_str(q['id'])}, {typst_str(q['question'])}, {typst_str(q['answer'])},)"
                    for q in scrubbed_questions
                )
                qa_block += (
                    "#brand_table(\n"
                    "  columns: (68pt, 1fr, 1.2fr),\n"
                    "  headers: (\"SPEC ID\", \"SPECIFICATION QUESTION\", \"LOCKED ENGINEERING ANSWER\"),\n"
                    f"  rows: (\n    {q_rows},\n  ),\n"
                    ")\n"
                )
            elif not clean_brief:
                qa_block += f"{typst_escape(display_nick or mid)}\n"

            spec_block = ""
            if spec_text:
                spec_block = (
                    '\n#section_bar("02", "Build Specification & Assembly SOP")\n'
                    f"{md_to_typst(spec_text, drop_h1=True)}\n"
                )

            bom_block = '\n#section_bar("03", "Commercial Value & Bill of Materials")\n'
            bom_table_markup = csv_bom_to_typst_table(bom_lines)
            if bom_table_markup:
                bom_block += bom_table_markup
            else:
                fallback_rows = [
                    f'("Full Custom Value", "Subtotal", "-", "-", "${full_val:,.2f}",)',
                ]
                if credit_val > 0:
                    fallback_rows.append(f'({typst_str(f"Courtesy / Tier Credit ({tier})")}, "Credit", "-", "-", "-${credit_val:,.2f}",)')
                fallback_rows.append(f'("Net Locked Quote Total", "TOTAL", "-", "-", "${quote_val:,.2f}",)')
                bom_block += (
                    "#brand_table(\n"
                    "  columns: (1fr, 74pt, 56pt, 68pt, 74pt),\n"
                    "  aligns: (left, left, right, right, right),\n"
                    "  headers: (\"Line Item\", \"Category\", \"Qty/Hrs\", \"Unit Rate ($)\", \"Line Total ($)\"),\n"
                    f"  total_row_idx: {len(fallback_rows) - 1},\n"
                    "  rows: (\n    " + ",\n    ".join(fallback_rows) + ",\n  ),\n"
                    ")\n"
                )

            if svg_rel_typst:
                bom_block += (
                    "\n#v(8pt)\n"
                    "#block(width: 100%, fill: brand_bg, radius: 5pt, inset: 8pt, stroke: 0.75pt + brand_rule, breakable: false)[\n"
                    f'  #text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_rule)[SCHEMATIC PREVIEW · {typst_escape(svg_name_found)}]\n'
                    "  #v(4pt)\n"
                    f'  #image({typst_str(svg_rel_typst)}, width: 100%, fit: "contain")\n'
                    "]\n"
                )

            manifest_block = '\n#section_bar("04", "Produced Project Files & CAD Artifacts")\n'
            if cur_files:
                f_rows = ",\n    ".join(
                    f"({typst_str(fi['name'])}, {typst_str(fi['scope'].upper())}, {typst_str(format(fi['bytes'], ',') + ' B')},)"
                    for fi in cur_files
                )
                manifest_block += (
                    "#brand_table(\n"
                    "  columns: (1fr, 80pt, 72pt),\n"
                    "  aligns: (left, center, right),\n"
                    "  headers: (\"ARTIFACT FILENAME\", \"SCOPE\", \"SIZE\"),\n"
                    f"  rows: (\n    {f_rows},\n  ),\n"
                    ")\n"
                )
            else:
                manifest_block += "#callout_box(\"ARTIFACTS\", \"No additional workspace files attached yet.\")\n"

            theme_import = branding.typst_template_import_path()
            typ_source = (
                f'#import "{theme_import}": *\n'
                f'#show: brand_page_setup.with(doc_code: {typst_str(f"{mid} DELIVERABLE")}, classification: {typst_str(classification)}, rev: {typst_str(rev)})\n\n'
                f'#doc_masthead(\n'
                f'  "STAGE 02C · DELIVERABLE PACKAGE",\n'
                f'  {typst_str(display_nick or mid)},\n'
                f'  subtitle: {typst_str(f"Matter {mid}")},\n'
                f'  matter_id: {typst_str(mid)},\n'
                f'  rev: {typst_str(rev)},\n'
                f'  classification: {typst_str(classification)},\n'
                f'  timestamp: {typst_str(build_ts_iso)},\n'
                f')\n\n'
                f'{kpi_block}\n{qa_block}\n{spec_block}\n{bom_block}\n{manifest_block}\n'
            )
            ctx.data.update(
                {
                    "stage02c_payload": payload,
                    "typ_source": typ_source,
                    "cur_files": cur_files,
                    "spec_text": spec_text,
                    "bom_lines": bom_lines,
                    "svg_rel_typst": svg_rel_typst,
                    "svg_name_found": svg_name_found,
                    "svg_bytes": svg_bytes,
                    "build_ts_iso": build_ts_iso,
                    "build_ts_epoch": build_ts_epoch,
                }
            )
            return f"Prepared {typ_name} ({len(cur_files)} workspace files)"

        def _step_qa_scan(ctx: job_runner.JobContext) -> str:
            ctx.check_canceled()
            typ_source = str(ctx.data.get("typ_source") or "")
            cur_files = list(ctx.data.get("cur_files") or [])
            # Pre-compile QA scan (runs BEFORE persisting typ_source)
            qa_issues: list[str] = []
            for marker in ("TODO", "PLACEHOLDER", "/content/drive/"):
                if marker in typ_source:
                    qa_issues.append(f"Detected forbidden marker: {marker}")

            # Hard CAD template mismatch gate (bypassed only by internal_admin waiver flags)
            waive_cad = bool(body.get("waive_cad_check", False)) or (body.get("cad_required") is False)
            non_box_ctx = f"{brief} {nick}".lower()
            is_non_box = any(k in non_box_ctx for k in ("mustang", "balsa", "aircraft", "glider", "flyer", "tree", "jewelry", "p35", "p-35"))
            locked_arch = str(state.get("cad_archetype") or disc.get("cad_archetype") or "").strip().lower()
            if not waive_cad and locked_arch != "none":
                scads = [f["name"] for f in cur_files if str(f.get("name", "")).lower().endswith(".scad")]
                if not doc_helpers.is_s3_enabled():
                    try:
                        local_mdir = matter_dir(tenant_id, mid)
                        if os.path.isdir(local_mdir):
                            for fn in os.listdir(local_mdir):
                                if fn.lower().endswith(".scad") and fn not in scads:
                                    scads.append(fn)
                    except ValueError:
                        pass
                if scads:
                    registry = cad_router.load_registry().get("archetypes", {})
                    active_entity = str(brand.get("entity") or "").strip().lower()
                    has_valid_cad = False
                    found_arches: list[str] = []
                    for sf_name in scads:
                        scad_text = doc_helpers.get_matter_text(mid, sf_name, tenant_id=tenant_id)
                        if scad_text is None:
                            continue
                        parsed_arch = cad_router.parse_scad_archetype(scad_text[:16384])
                        if not parsed_arch:
                            found_arches.append(f"{sf_name}:<missing>")
                            continue
                        found_arches.append(f"{sf_name}:{parsed_arch}")
                        meta = registry.get(parsed_arch)
                        if not meta:
                            continue
                        allowed_tags = [str(t).strip().lower() for t in meta.get("entity_tags", [])]
                        if active_entity not in allowed_tags:
                            continue
                        if locked_arch and parsed_arch != locked_arch:
                            continue
                        if is_non_box and parsed_arch == "enclosure_box":
                            continue
                        has_valid_cad = True
                        break
                    if not has_valid_cad:
                        detail_parts = []
                        if is_non_box:
                            detail_parts.append("non-box project")
                        if locked_arch:
                            detail_parts.append(f"expected archetype '{locked_arch}'")
                        detail_parts.append(f"entity='{active_entity}'")
                        if found_arches:
                            detail_parts.append(f"found={', '.join(found_arches)}")
                        qa_issues.append(
                            f"CAD_TEMPLATE_MISMATCH: no valid matching .scad archetype ({'; '.join(detail_parts)}; "
                            "pass waive_cad_check=true to override)"
                        )
                elif locked_arch or is_non_box:
                    active_entity = str(brand.get("entity") or "").strip().lower()
                    detail_parts = ["no .scad files found"]
                    if is_non_box:
                        detail_parts.append("non-box project")
                    if locked_arch:
                        detail_parts.append(f"expected archetype '{locked_arch}'")
                    detail_parts.append(f"entity='{active_entity}'")
                    qa_issues.append(
                        f"CAD_TEMPLATE_MISMATCH: missing required .scad file ({'; '.join(detail_parts)}; "
                        "pass waive_cad_check=true to override)"
                    )

            # Reference-photo gate: enforce when explicitly required or on revision round 2+ (unless waived)
            waive_ref = bool(body.get("waive_reference_photo", False)) or (body.get("reference_photo_required") is False)
            explicit_ref_req = bool(body.get("require_reference_photo", False)) or (body.get("reference_photo_required") is True)
            rev_match = re.match(r"^v?(\d+)\.(\d+)$", str(rev or "").strip(), flags=re.IGNORECASE)
            is_revised_round = bool(
                (rev_match and (int(rev_match.group(1)) > 1 or int(rev_match.group(2)) > 1))
                or str((state.get("gates") or {}).get("02") or "").startswith("REVISED_")
            )
            if (explicit_ref_req or is_revised_round) and not waive_ref:
                ref_exts = (".png", ".jpg", ".jpeg", ".webp")
                valid_refs = []
                for f in cur_files:
                    fname = str(f.get("name", ""))
                    fext = os.path.splitext(fname)[1].lower()
                    if fext not in ref_exts or int(f.get("bytes", 0) or 0) <= 0:
                        continue
                    raw_ref = doc_helpers.get_matter_bytes(mid, fname, tenant_id=tenant_id)
                    if raw_ref and _has_valid_image_magic_bytes(raw_ref[:12], fext):
                        valid_refs.append(f)
                if not valid_refs:
                    qa_issues.append(
                        "REFERENCE_PHOTO_REQUIRED: at least one valid non-empty reference photo (.png/.jpg/.jpeg/.webp) "
                        "must be attached before Stage 02c compile (pass waive_reference_photo=true to override)"
                    )

            if waiver_flags:
                principal_id = principal.user_id or principal.email or principal.role
                if principal.email and principal.email != principal_id:
                    principal_label = f"{principal_id} ({principal.email})"
                else:
                    principal_label = principal_id
                with STATE_LOCK:
                    cur = db.get_state(tenant_id, mid)
                    ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                        "POST /api/stage02c/compile", cur, matter_id=mid
                    )
                    if not ok_guard:
                        ctx.data["error_result"] = guard_err
                        raise stage_guards.PreconditionConflictError(guard_code, guard_err)
                    db.update_state(
                        tenant_id,
                        {
                            "matter_id": mid,
                            "event": (
                                f"Stage 02c QA waiver applied by {principal_label} "
                                f"({principal.role}): {', '.join(waiver_flags)}"
                            ),
                        },
                    )

            if qa_issues:
                with STATE_LOCK:
                    cur = db.get_state(tenant_id, mid)
                    ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                        "POST /api/stage02c/compile", cur, matter_id=mid
                    )
                    if not ok_guard:
                        ctx.data["error_result"] = guard_err
                        raise stage_guards.PreconditionConflictError(guard_code, guard_err)
                    hold_state = db.update_state(
                        tenant_id,
                        {
                            "matter_id": mid,
                            "gates": {"02c": "HOLD"},
                            "event": f"Stage 02c HOLD ({len(qa_issues)} QA issue(s)): {'; '.join(qa_issues)}"[:240],
                        },
                        allow_protected_gates=True,
                    )
                ctx.data["qa_issues"] = qa_issues
                ctx.data["error_result"] = {
                    "status": "HOLD",
                    "exit_code": 1,
                    "issues": qa_issues,
                    "state": hold_state,
                }
                raise RuntimeError("; ".join(qa_issues))

            doc_helpers.put_matter_text(
                mid, typ_name, typ_source, tenant_id=tenant_id, content_type="text/plain; charset=utf-8", scope="root"
            )
            return "Pre-compile QA scan passed (0 issues)"

        def _step_typst_compile(ctx: job_runner.JobContext) -> str:
            ctx.check_canceled()
            typ_source = str(ctx.data.get("typ_source") or "")
            svg_rel_typst = str(ctx.data.get("svg_rel_typst") or "")
            svg_name_found = str(ctx.data.get("svg_name_found") or "")
            svg_bytes = ctx.data.get("svg_bytes")
            build_ts_iso = ctx.data.get("build_ts_iso")
            build_ts_epoch = ctx.data.get("build_ts_epoch")
            with tempfile.TemporaryDirectory(prefix="flightdeck_typst_02c_") as tmp_dir:
                tmp_typ = os.path.join(tmp_dir, typ_name)
                tmp_pdf = os.path.join(tmp_dir, pdf_name)
                tmp_build_log = os.path.join(tmp_dir, build_log_name)
                with open(tmp_typ, "w", encoding="utf-8") as tf:
                    tf.write(typ_source)
                compile_assets: dict[str, str] | None = None
                if svg_rel_typst and svg_bytes:
                    tmp_svg = os.path.join(tmp_dir, svg_name_found)
                    with open(tmp_svg, "wb") as sf:
                        sf.write(svg_bytes)
                    compile_assets = {svg_rel_typst: tmp_svg}
                compile_brand_tenant_id = (
                    principal.tenant_id
                    if not principal.is_admin()
                    else (
                        (body.get("tenant_id") if isinstance(body, dict) else None)
                        or tenant_id
                    )
                )
                result = typst_runner.compile_typst(
                    tmp_typ,
                    tmp_pdf,
                    brand["entity"],
                    white_label=white_label,
                    build_log_path=tmp_build_log,
                    strict_warnings=strict_warnings_opt,
                    creation_timestamp=build_ts_epoch,
                    assets=compile_assets,
                    tenant_id=compile_brand_tenant_id or tenant_id,
                    tenant_slug=brand.get("tenant_slug"),
                    run_cmd=ctx.run_subprocess_cancellable if is_async else None,
                )
                with open(tmp_pdf, "rb") as pf:
                    pdf_raw = pf.read()
                build_log_raw = ""
                if os.path.isfile(tmp_build_log):
                    with open(tmp_build_log, "r", encoding="utf-8") as blf:
                        build_log_raw = blf.read()
            pdf_bytes = result.pdf_bytes
            pdf_sha256 = result.pdf_sha256
            compiled_at = db.utc_now()
            meta_payload = typst_runner.build_sidecar_metadata(
                pdf_name,
                pdf_bytes=pdf_bytes,
                pdf_sha256=pdf_sha256,
                typst_version=result.typst_version,
                brand=brand["entity"],
                white_label=white_label,
                tenant_id=tenant_id,
                matter_id=mid,
                compiled_at=compiled_at,
                build_timestamp=build_ts_iso,
                creation_timestamp=build_ts_epoch,
                extra={
                    "revision": rev,
                    "stage": "02c",
                },
            )
            meta_json = json.dumps(meta_payload, indent=2)
            stage02c_uploads: list[dict[str, Any]] = [
                {
                    "filename": pdf_name,
                    "data": pdf_raw,
                    "content_type": "application/pdf",
                    "scope": "root",
                    "local_scopes": ("root", "workspace"),
                },
            ]
            if build_log_raw:
                stage02c_uploads.append(
                    {
                        "filename": build_log_name,
                        "text": build_log_raw,
                        "content_type": "application/json; charset=utf-8",
                        "scope": "workspace",
                    }
                )
            stage02c_uploads.append(
                {
                    "filename": meta_name,
                    "text": meta_json,
                    "content_type": "application/json; charset=utf-8",
                    "scope": "root",
                    "local_scopes": ("root", "workspace"),
                }
            )
            doc_helpers.put_matter_batch(mid, stage02c_uploads, tenant_id=tenant_id)
            pdf_url = (
                f"/api/stage02/file?tenant_id={urllib.parse.quote(tenant_id)}"
                f"&matter_id={urllib.parse.quote(mid)}&name={urllib.parse.quote(pdf_name)}"
            )
            q_count = len((ctx.data.get("stage02c_payload") or {}).get("questions") or [])
            stdout = (
                f"$ typst --version -> {result.typst_version}\n"
                f"[BRAND] entity={brand['entity']} display='{brand['display_name']}' logo={'yes' if brand['logo_path'] else 'none'}\n"
                f"[QA] scanning {typ_name} for forbidden tokens & raw Drive path leaks... PASS\n"
                f"[INFO] embedded {q_count} locked specs, spec={bool(ctx.data.get('spec_text'))}, bom={bool(ctx.data.get('bom_lines'))}, svg={bool(ctx.data.get('svg_rel_typst'))}, files={len(ctx.data.get('cur_files') or [])}\n"
                f"$ typst compile --creation-timestamp {build_ts_epoch} {typ_name} {pdf_name}\n"
                f"[OK] compiled {pdf_name} ({pdf_bytes} bytes · sha256={pdf_sha256} · warnings={result.warning_count}) · EXIT CODE: 0 (PASS)"
            )
            ctx.data.update(
                {
                    "exit_code": result.exit_code,
                    "ver": result.typst_version,
                    "pdf_name": pdf_name,
                    "pdf_bytes": pdf_bytes,
                    "pdf_sha256": pdf_sha256,
                    "compiled_at": compiled_at,
                    "warnings": result.warnings,
                    "warning_count": result.warning_count,
                    "build_log": build_log_name,
                    "pdf_url": pdf_url,
                    "stdout": stdout,
                }
            )
            return f"Compiled {pdf_name} ({pdf_bytes} bytes)"

        def _step_state_update(ctx: job_runner.JobContext) -> str:
            ctx.check_canceled()
            pdf_name = ctx.data["pdf_name"]
            pdf_bytes = ctx.data["pdf_bytes"]
            pdf_sha256 = ctx.data["pdf_sha256"]
            warning_count = ctx.data.get("warning_count", 0)
            with STATE_LOCK:
                cur = db.get_state(tenant_id, mid)
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage02c/compile", cur, matter_id=mid
                )
                if not ok_guard:
                    ctx.data["error_result"] = guard_err
                    raise stage_guards.PreconditionConflictError(guard_code, guard_err)
                updated_state = db.update_state(
                    tenant_id,
                    {
                        "matter_id": mid,
                        "gates": {"02c": "PASS"},
                        "event": (
                            f"Stage 02c compiled {pdf_name} ({pdf_bytes} bytes · brand={brand['entity']} "
                            f"· sha256={pdf_sha256} · warnings={warning_count})"
                        ),
                    },
                    allow_protected_gates=True,
                )
            ctx.data["state"] = updated_state
            return "Gate 02c -> PASS"

        def _step_zola_site_build(ctx: job_runner.JobContext) -> str:
            return _run_stage02c_zola_site_build(
                ctx,
                tenant_id=tenant_id,
                mid=mid,
                rev=rev,
                state=state,
                body=body,
                brand=brand,
                white_label=white_label,
                site_zip_name=site_zip_name,
                site_build_log_name=site_build_log_name,
                site_manifest_name=site_manifest_name,
                is_async=is_async,
                non_blocking=True,
                route_key="POST /api/stage02c/compile",
            )

        def _finalize_02c(ctx: job_runner.JobContext) -> dict[str, Any]:
            resp: dict[str, Any] = {
                "status": "PASS",
                "exit_code": ctx.data.get("exit_code", 0),
                "typst_version": ctx.data["ver"],
                "brand": brand["entity"],
                "pdf_file": ctx.data["pdf_name"],
                "pdf_bytes": ctx.data["pdf_bytes"],
                "pdf_sha256": ctx.data["pdf_sha256"],
                "compiled_at": ctx.data["compiled_at"],
                "warnings": ctx.data.get("warnings", []),
                "warning_count": ctx.data.get("warning_count", 0),
                "build_log": ctx.data.get("build_log", build_log_name),
                "pdf_url": ctx.data["pdf_url"],
                "stdout": ctx.data["stdout"],
                "state": ctx.data["state"],
            }
            if include_static_site:
                resp["site_build"] = ctx.data.get("site_build")
            return resp

        steps = [
            ("prepare_typst", "Assemble Typst Deliverable Source", _step_prepare_typst),
            ("qa_scan", "Run Pre-Compile QA & Firewall Checks", _step_qa_scan),
            ("typst_compile", "Compile PDF with Typst", _step_typst_compile),
            ("state_update", "Record Gate 02c PASS", _step_state_update),
        ]
        if include_static_site:
            steps.append(("zola_site_build", "Compile Branded Static Site with Zola", _step_zola_site_build))

        if is_async:
            try:
                job = job_runner.start_job(
                    matter_id=mid,
                    stage="02c",
                    steps=steps,
                    finalize_fn=_finalize_02c,
                    tenant_id=tenant_id,
                )
            except job_runner.JobCapacityError as exc:
                self._send_json(exc.http_status, {"error": exc.code, "message": str(exc)})
                return True
            self._send_json(202, job)
            return True

        sync_ctx = job_runner.JobContext(job_runner.RUNNER, "sync", mid, {})
        try:
            _step_prepare_typst(sync_ctx)
            _step_qa_scan(sync_ctx)
        except stage_guards.PreconditionConflictError as exc:
            self._send_json(exc.http_status, exc.error_payload)
            return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "matter_id": mid})
            return True
        except RuntimeError:
            if sync_ctx.data.get("qa_issues"):
                err_payload = sync_ctx.data.get("error_result") or {
                    "status": "HOLD",
                    "exit_code": 1,
                    "issues": sync_ctx.data["qa_issues"],
                }
                self._send_json(422, err_payload)
                return True
            raise
        try:
            _step_typst_compile(sync_ctx)
            _step_state_update(sync_ctx)
            if include_static_site:
                _step_zola_site_build(sync_ctx)
            self._send_json(200, _finalize_02c(sync_ctx))
        except stage_guards.PreconditionConflictError as exc:
            self._send_json(exc.http_status, exc.error_payload)
            return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "matter_id": mid})
        except typst_runner.TypstError as e:
            self._send_json(500, e.to_error_payload())
        except Exception as e:
            if isinstance(sync_ctx.data.get("error_result"), dict):
                self._send_json(500, sync_ctx.data["error_result"])
            else:
                self._send_json(500, {"status": "ERROR", "exit_code": 1, "error": str(e), "stderr": str(e)})
        return True

    if path == "/api/stage02c/compile-site":
        if not db.require_write(self):
            return True
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, req_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, req_mid)
        if not ok_access:
            return True
        if body.get("entity") is not None and not db.require_avenue_access(self, str(body.get("entity"))):
            return True
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
                try:
                    mid = validate_matter_id(state["matter_id"])
                except ValueError:
                    self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))})
                    return True
                try:
                    rev = validate_revision(state.get("revision", "v1.1"))
                except ValueError:
                    self._send_json(400, {"error": "invalid_revision", "revision": str(state.get("revision"))})
                    return True
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage02c/compile-site", state, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        slug = mid
        ok_brand, brand, white_label = _resolve_matter_brand(self, state, body, tenant_id=tenant_id)
        if not ok_brand or brand is None:
            return True
        typ_name = f"{slug}_Deliverable_{rev}.typ"
        pdf_name = f"{slug}_Deliverable_{rev}.pdf"
        meta_name = f"{slug}_Deliverable_{rev}.meta.json"
        build_log_name = f"{slug}_Deliverable_{rev}_build_log.json"
        site_zip_name = f"{slug}_Site_{rev}.zip"
        site_build_log_name = f"{slug}_Site_{rev}_build_log.json"
        site_manifest_name = doc_helpers.site_manifest_filename(mid, rev)
        is_async = bool(body.get("async", False))
        try:
            for _out_name in (site_zip_name, site_build_log_name, site_manifest_name):
                doc_helpers.matter_object_key(mid, _out_name, tenant_id=tenant_id)
            if not doc_helpers.is_s3_enabled():
                local_mdir = matter_dir(tenant_id, mid)
                safe_join(local_mdir, site_zip_name)
                safe_join(local_mdir, site_build_log_name)
                safe_join(local_mdir, site_manifest_name)
        except ValueError:
            self._send_json(400, {"error": "invalid_path"})
            return True

        ts_override = body.get("creation_timestamp")
        if ts_override is None or (isinstance(ts_override, str) and not ts_override.strip()):
            ts_override = body.get("build_timestamp")

        def _step_prepare_site_payload(ctx: job_runner.JobContext) -> str:
            ctx.check_canceled()
            self_generated_names = {
                typ_name,
                pdf_name,
                meta_name,
                build_log_name,
                site_zip_name,
                site_build_log_name,
                site_manifest_name,
            }
            payload = _assemble_stage02c_payload(
                tenant_id=tenant_id,
                mid=mid,
                slug=slug,
                rev=rev,
                state=state,
                white_label=white_label,
                self_generated_names=self_generated_names,
                ts_override=ts_override,
            )
            ctx.data.update(
                {
                    "stage02c_payload": payload,
                    "spec_text": payload["spec_text"],
                    "bom_lines": payload["bom_lines"],
                    "build_ts_epoch": payload["build_ts_epoch"],
                }
            )
            return f"Assembled static site payload for {mid} ({rev})"

        def _step_zola_site_build_standalone(ctx: job_runner.JobContext) -> str:
            return _run_stage02c_zola_site_build(
                ctx,
                tenant_id=tenant_id,
                mid=mid,
                rev=rev,
                state=state,
                body=body,
                brand=brand,
                white_label=white_label,
                site_zip_name=site_zip_name,
                site_build_log_name=site_build_log_name,
                site_manifest_name=site_manifest_name,
                is_async=is_async,
                non_blocking=False,
                route_key="POST /api/stage02c/compile-site",
            )

        def _finalize_02c_site(ctx: job_runner.JobContext) -> dict[str, Any]:
            site_build = ctx.data.get("site_build") or {}
            return {
                "status": "PASS",
                "exit_code": site_build.get("exit_code", 0),
                "zola_version": site_build.get("zola_version", ""),
                "brand": brand["entity"],
                "site_build": site_build,
                "state": ctx.data["state"],
            }

        steps = [
            ("prepare_site_payload", "Assemble Scrubbed Static Site Payload", _step_prepare_site_payload),
            ("zola_site_build", "Compile Branded Static Site with Zola", _step_zola_site_build_standalone),
        ]

        if is_async:
            try:
                job = job_runner.start_job(
                    matter_id=mid,
                    stage="02c-site",
                    steps=steps,
                    finalize_fn=_finalize_02c_site,
                    tenant_id=tenant_id,
                )
            except job_runner.JobCapacityError as exc:
                self._send_json(exc.http_status, {"error": exc.code, "message": str(exc)})
                return True
            self._send_json(202, job)
            return True

        sync_ctx = job_runner.JobContext(job_runner.RUNNER, "sync", mid, {})
        try:
            _step_prepare_site_payload(sync_ctx)
            _step_zola_site_build_standalone(sync_ctx)
            self._send_json(200, _finalize_02c_site(sync_ctx))
        except stage_guards.PreconditionConflictError as exc:
            self._send_json(exc.http_status, exc.error_payload)
            return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "matter_id": mid})
        except Exception as e:
            if isinstance(sync_ctx.data.get("error_result"), dict):
                self._send_json(500, sync_ctx.data["error_result"])
            else:
                self._send_json(500, {"status": "ERROR", "exit_code": 1, "error": str(e), "stderr": str(e)})
        return True

    if path == "/api/stage03m2/invoice":
        if not db.require_write(self):
            return True
        body = stage_guards.strip_untrusted_bypass_keys(body)
        ok_iso_cls, iso_cls_err, _ = integrations.validate_ingress_isolation_fields(body)
        if not ok_iso_cls and iso_cls_err is not None:
            self._send_json(400, iso_cls_err)
            return True
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, req_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, req_mid)
        if not ok_access:
            return True
        if body.get("entity") is not None and not db.require_avenue_access(self, str(body.get("entity"))):
            return True
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
                try:
                    mid = validate_matter_id(state["matter_id"])
                except ValueError:
                    self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))})
                    return True
                try:
                    rev = validate_revision(state.get("revision", "v1.1"))
                except ValueError:
                    self._send_json(400, {"error": "invalid_revision", "revision": str(state.get("revision"))})
                    return True
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage03m2/invoice", state, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        slug = mid
        nick = state.get("nickname") or ""
        summary = strip_forbidden_markers(state.get("intake_summary") or "")
        ok_brand, brand, white_label = _resolve_matter_brand(self, state, body, tenant_id=tenant_id)
        if not ok_brand or brand is None:
            return True
        if white_label:
            summary = branding.scrub_parent_brands(summary)
        display_nick = branding.scrub_parent_brands(nick) if white_label else nick
        isolated = bool(state.get("isolated", True))
        classification = "CLIENT-ISOLATED" if isolated else "INTERNAL"
        tier = str(body.get("pricing_tier") or state.get("pricing_tier", "PARTNER_25"))
        line_items: list[dict[str, Any]] = list(state.get("quote_line_items") or [])

        ts_override = body.get("creation_timestamp")
        if ts_override is None or (isinstance(ts_override, str) and not ts_override.strip()):
            ts_override = body.get("build_timestamp")
        build_ts_iso, build_ts_epoch = branding.resolve_build_timestamp(
            state.get("created_at"), override=ts_override
        )

        try:
            if isinstance(body.get("line_items"), list):
                line_items = [
                    db.normalize_line_item(it, idx)
                    for idx, it in enumerate(body["line_items"])
                    if isinstance(it, dict)
                ]
            tax_rate_pct = (
                parse_float_field(body["tax_rate_pct"], field="tax_rate_pct")
                if "tax_rate_pct" in body
                else float(state.get("tax_rate_pct") or 0.0)
            )
            deposit_value = (
                parse_float_field(body["deposit_value"], field="deposit_value")
                if "deposit_value" in body
                else float(state.get("deposit_value") or 0.0)
            )
            overhead_floor = (
                parse_float_field(body["overhead_floor_usd"], field="overhead_floor_usd")
                if "overhead_floor_usd" in body
                else float(state.get("overhead_floor_usd") or 0.0)
            )
            fallback_full = (
                parse_float_field(body["full_value_usd"], field="full_value_usd")
                if "full_value_usd" in body
                else float(state.get("full_value_usd") or state.get("quote_usd") or 220.0)
            )
            explicit_quote_body = (
                parse_float_field(body["quote_usd"], field="quote_usd")
                if "quote_usd" in body
                else None
            )
        except (ValueError, TypeError) as exc:
            self._send_json(400, {"error": "invalid_parameter", "message": str(exc)})
            return True

        tax_exempt = bool(body["tax_exempt"]) if "tax_exempt" in body else bool(state.get("tax_exempt", False))
        deposit_type = str(body.get("deposit_type") or state.get("deposit_type") or "percent").strip().lower()
        payment_terms = str(body.get("payment_terms") or state.get("payment_terms") or "Net 15").strip()
        issue_date = str(body.get("issue_date") or state.get("issue_date") or build_ts_iso[:10]).strip()[:10]
        due_date = db.calculate_due_date(
            issue_date,
            payment_terms,
            str(body.get("due_date") or state.get("due_date") or ""),
        )

        client_name = strip_forbidden_markers(str(body.get("client_name") if "client_name" in body else (state.get("client_name") or ""))).strip()
        client_company = strip_forbidden_markers(str(body.get("client_company") if "client_company" in body else (state.get("client_company") or ""))).strip()
        client_email = strip_forbidden_markers(str(body.get("client_email") if "client_email" in body else (state.get("client_email") or ""))).strip()
        client_address = strip_forbidden_markers(str(body.get("client_address") if "client_address" in body else (state.get("client_address") or ""))).strip()
        if white_label:
            payment_terms = branding.scrub_parent_brands(payment_terms)
            client_name = branding.scrub_parent_brands(client_name)
            client_company = branding.scrub_parent_brands(client_company)
            client_email = branding.scrub_parent_brands(client_email)
            client_address = branding.scrub_parent_brands(client_address)

        totals = db.compute_quote_totals(
            line_items=line_items,
            pricing_tier=tier,
            overhead_floor_usd=overhead_floor,
            tax_rate_pct=tax_rate_pct,
            tax_exempt=tax_exempt,
            deposit_type=deposit_type,
            deposit_value=deposit_value,
            fallback_full_usd=fallback_full,
            issue_date=issue_date,
            payment_terms=payment_terms,
            custom_due_date=due_date,
        )
        full_val = totals["subtotal"] if line_items else fallback_full
        credit_val = totals["tier_credit"]
        tax_amount = totals["tax_amount"]
        eff_tax_rate = totals["effective_tax_rate_pct"]
        net_total = totals["net_total"]
        deposit_due = totals["deposit_due"]
        balance_due = totals["balance_due"]
        due_date = totals["due_date"]
        if not line_items and tier != "PILOT_ZERO":
            explicit_quote = (
                explicit_quote_body
                if explicit_quote_body is not None
                else (float(state["quote_usd"]) if state.get("quote_usd") is not None else None)
            )
            if explicit_quote is not None:
                discounted_sub = round(max(0.0, explicit_quote), 2)
                credit_val = round(max(0.0, full_val - discounted_sub), 2)
                tax_amount = 0.0 if tax_exempt else round(discounted_sub * (eff_tax_rate / 100.0), 2)
                net_total = round(discounted_sub + tax_amount, 2)
                if deposit_type == "flat":
                    deposit_due = round(min(net_total, max(0.0, deposit_value)), 2)
                else:
                    deposit_due = round(net_total * (min(100.0, max(0.0, deposit_value)) / 100.0), 2)
                balance_due = round(max(0.0, net_total - deposit_due), 2)

        tdir = tenant_dir(tenant_id, create=True)
        inv_name = f"INV-{mid}_{rev}"
        inv_typ_name = f"{inv_name}.typ"
        inv_pdf_name = f"{inv_name}.pdf"
        inv_meta_name = f"{inv_name}.meta.json"
        inv_draft_name = f"{inv_name}_gmail_draft.json"

        tenant_defaults = doc_helpers.get_tenant_shared_defaults(tenant_id)
        if tenant_defaults.get("issuer_line") and not str(body.get("issuer_line") or "").strip():
            raw_issuer = tenant_defaults["issuer_line"]
        else:
            raw_issuer = str(body.get("issuer_line") or brand["issuer_line"])
        issuer = strip_forbidden_markers(raw_issuer)
        if white_label:
            issuer = branding.scrub_parent_brands(issuer)
        if tenant_defaults.get("payment_terms") and not str(body.get("payment_terms") or "").strip() and not str(state.get("payment_terms") or "").strip():
            payment_terms = strip_forbidden_markers(tenant_defaults["payment_terms"])
            if white_label:
                payment_terms = branding.scrub_parent_brands(payment_terms)
        if tenant_defaults.get("default_classification") and not str(body.get("classification") or "").strip() and not state.get("isolated"):
            classification = strip_forbidden_markers(tenant_defaults["default_classification"])
            if white_label:
                classification = branding.scrub_parent_brands(classification)
        display_name = strip_forbidden_markers(brand["display_name"])
        project_line = strip_forbidden_markers(f"{display_nick} ({mid})" if display_nick else mid)
        staged_at_now = db.utc_now()

        # Priority: 1) quote_line_items, 2) BOM CSV from tenant-scoped storage (exact rev first, else highest rev), 3) legacy quote_breakdown, 4) 1-row lump sum
        bom_name_found, bom_raw = doc_helpers.resolve_and_get_matter_text(
            mid, slug, "BOM_Pricing", ".csv", rev=rev, tenant_id=tenant_id
        )
        bom_table_markup = ""
        source_mode = "lump_sum"

        if not line_items and not bom_raw and state.get("quote_breakdown"):
            try:
                raw_bd = state["quote_breakdown"]
                bd_obj = json.loads(raw_bd) if isinstance(raw_bd, str) else raw_bd
                if isinstance(bd_obj, dict):
                    line_items = db.default_line_items_for_entity(state.get("entity") or brand["entity"], bd_obj)
                    if line_items:
                        totals = db.compute_quote_totals(
                            line_items=line_items,
                            pricing_tier=tier,
                            overhead_floor_usd=overhead_floor,
                            tax_rate_pct=tax_rate_pct,
                            tax_exempt=tax_exempt,
                            deposit_type=deposit_type,
                            deposit_value=deposit_value,
                            fallback_full_usd=fallback_full,
                            issue_date=issue_date,
                            payment_terms=payment_terms,
                            custom_due_date=due_date,
                        )
                        full_val = totals["subtotal"]
                        credit_val = totals["tier_credit"]
                        tax_amount = totals["tax_amount"]
                        eff_tax_rate = totals["effective_tax_rate_pct"]
                        net_total = totals["net_total"]
                        deposit_due = totals["deposit_due"]
                        balance_due = totals["balance_due"]
                        source_mode = "legacy_breakdown"
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                print(
                    f"[stage03m2] Ignoring malformed legacy quote_breakdown for {mid}: {type(exc).__name__}: {exc}",
                    flush=True,
                )

        if line_items:
            if source_mode == "lump_sum":
                source_mode = "sqlite_line_items"
            inv_rows: list[str] = []
            for it in line_items:
                clean_title = strip_forbidden_markers(it.get("title") or "Line Item").strip() or "Line Item"
                clean_cat = strip_forbidden_markers(it.get("category") or "Services").strip() or "Services"
                clean_unit = strip_forbidden_markers(it.get("unit_label") or "hrs").strip() or "hrs"
                if white_label:
                    clean_title = branding.scrub_parent_brands(clean_title)
                    clean_cat = branding.scrub_parent_brands(clean_cat)
                    clean_unit = branding.scrub_parent_brands(clean_unit)
                qty_val = float(it.get("quantity") or 0.0)
                qty_str = f"{int(qty_val)} {clean_unit}" if qty_val == int(qty_val) else f"{qty_val:g} {clean_unit}"
                rate_val = float(it.get("unit_rate") or 0.0)
                lt_val = round(qty_val * rate_val, 2)
                tax_flag = "Exempt" if tax_exempt else ("Yes" if it.get("taxable", True) else "No")
                inv_rows.append(
                    f'({typst_str(clean_title)}, {typst_str(clean_cat)}, {typst_str(qty_str)}, "${rate_val:,.2f}", {typst_str(tax_flag)}, "${lt_val:,.2f}",)'
                )
            inv_rows.append(f'("Subtotal", "SUMMARY", "-", "-", "-", "${full_val:,.2f}",)')
            if credit_val > 0:
                inv_rows.append(f'({typst_str(f"Courtesy / Tier Credit ({tier})")}, "CREDIT", "-", "-", "-", "-${credit_val:,.2f}",)')
            tax_label = "Sales Tax (Exempt)" if tax_exempt else f"Sales Tax ({eff_tax_rate:g}%)"
            inv_rows.append(f'({typst_str(tax_label)}, "TAX", "-", "-", "-", "${tax_amount:,.2f}",)')
            net_row_idx = len(inv_rows)
            inv_rows.append(f'("Net Invoice Total", "TOTAL", "-", "-", "-", "${net_total:,.2f}",)')
            if deposit_due > 0:
                dep_desc = f"Deposit Due ({deposit_value:g}%)" if deposit_type == "percent" else "Deposit Due (Flat)"
                inv_rows.append(f'({typst_str(dep_desc)}, "DEPOSIT", "-", "-", "-", "${deposit_due:,.2f}",)')
                inv_rows.append(f'("Balance Due After Deposit", "BALANCE", "-", "-", "-", "${balance_due:,.2f}",)')
            bom_table_markup = (
                "#brand_table(\n"
                "  columns: (1fr, 66pt, 54pt, 62pt, 42pt, 72pt),\n"
                "  aligns: (left, left, right, right, center, right),\n"
                "  headers: (\"Line Item\", \"Category\", \"Qty\", \"Rate ($)\", \"Tax\", \"Total ($)\"),\n"
                f"  total_row_idx: {net_row_idx},\n"
                "  rows: (\n    " + ",\n    ".join(inv_rows) + ",\n  ),\n"
                ")\n"
            )
        elif bom_raw:
            source_mode = "bom_csv"
            bom_raw = strip_forbidden_markers(bom_raw)
            if white_label:
                bom_raw = branding.scrub_parent_brands(bom_raw)
            bom_table_markup = csv_bom_to_typst_table(bom_raw)
        if not bom_table_markup:
            inv_rows = [
                f'({typst_str(f"Project Execution — {project_line}")}, "Services", "1 lot", "${full_val:,.2f}", "${full_val:,.2f}",)',
            ]
            if credit_val > 0:
                inv_rows.append(f'({typst_str(f"Courtesy / Tier Credit ({tier})")}, "Credit", "-", "-", "-${credit_val:,.2f}",)')
            if tax_amount > 0 or tax_exempt:
                tax_label = "Sales Tax (Exempt)" if tax_exempt else f"Sales Tax ({eff_tax_rate:g}%)"
                inv_rows.append(f'({typst_str(tax_label)}, "Tax", "-", "-", "${tax_amount:,.2f}",)')
            net_row_idx = len(inv_rows)
            inv_rows.append(f'("Net Amount Due", "TOTAL", "-", "-", "${net_total:,.2f}",)')
            if deposit_due > 0:
                inv_rows.append(f'("Deposit Due", "Deposit", "-", "-", "${deposit_due:,.2f}",)')
                inv_rows.append(f'("Balance Due", "Balance", "-", "-", "${balance_due:,.2f}",)')
            bom_table_markup = (
                "#brand_table(\n"
                "  columns: (1fr, 74pt, 56pt, 68pt, 74pt),\n"
                "  aligns: (left, left, right, right, right),\n"
                "  headers: (\"Line Item\", \"Category\", \"Qty/Hrs\", \"Unit Rate ($)\", \"Line Total ($)\"),\n"
                f"  total_row_idx: {net_row_idx},\n"
                "  rows: (\n    " + ",\n    ".join(inv_rows) + ",\n  ),\n"
                ")\n"
            )

        bill_to_parts = [p for p in (client_name, client_company, client_email, client_address) if p]
        bill_to_text = " · ".join(bill_to_parts) if bill_to_parts else f"Client of {project_line}"
        terms_text = f"Terms: {payment_terms} · Issue Date: {issue_date} · Due Date: {due_date}"

        include_payment_link = bool(body.get("include_payment_link", False))
        payment_status = str(state.get("payment_status") or "UNPAID").strip().upper()
        if payment_status not in db.VALID_PAYMENT_STATUSES:
            payment_status = "UNPAID"
        payment_link_url = str(state.get("payment_link_url") or "").strip()
        generated_payment_link_url = ""
        payment_link_result: dict[str, Any] = {
            "ok": False,
            "status": "NOT_REQUESTED",
            "payment_link_url": payment_link_url,
        }
        charge_label = "Total"
        if include_payment_link:
            if payment_status == "PAID":
                payment_link_result = {
                    "ok": False,
                    "status": "SKIPPED_ALREADY_PAID",
                    "reason": "already_paid",
                    "payment_link_url": "",
                }
            else:
                if payment_status == "DEPOSIT_PAID" and balance_due > 0:
                    charge_amount = balance_due
                    charge_kind = "balance"
                    charge_label = "Balance"
                elif payment_status == "UNPAID" and deposit_due > 0:
                    charge_amount = deposit_due
                    charge_kind = "deposit"
                    charge_label = "Deposit"
                elif payment_status == "DEPOSIT_PAID":
                    charge_amount = balance_due
                    charge_kind = "balance"
                    charge_label = "Balance"
                else:
                    charge_amount = net_total
                    charge_kind = "full"
                    charge_label = "Total"
                pl_code, payment_link_result = billing.create_matter_payment_link(
                    tenant_id=tenant_id,
                    matter_id=mid,
                    amount_usd=charge_amount,
                    description=f"Invoice {inv_name} ({charge_label})",
                    entity=brand["entity"],
                    white_label=white_label,
                    isolated=isolated,
                    customer_email=client_email or None,
                    payment_kind=charge_kind,
                    success_url=body.get("payment_success_url"),
                    cancel_url=body.get("payment_cancel_url"),
                )
                if pl_code == 400:
                    self._send_json(
                        400,
                        {
                            "ok": False,
                            "error": payment_link_result.get("reason") or "invalid_payment_redirect_url",
                            "message": payment_link_result.get("message")
                            or "Valid public payment_success_url and payment_cancel_url are required.",
                            "payment_link": payment_link_result,
                        },
                    )
                    return True
                if payment_link_result.get("ok") and payment_link_result.get("payment_link_url"):
                    generated_payment_link_url = str(payment_link_result["payment_link_url"]).strip()
                    payment_link_url = generated_payment_link_url

        payment_callout_markup = ""
        if generated_payment_link_url:
            payment_callout_markup = (
                '#v(6pt)\n'
                f'#callout_box({typst_str(f"ONLINE PAYMENT ({charge_label.upper()})")}, '
                f'[Pay online securely: #link({typst_str(generated_payment_link_url)})])\n'
            )

        theme_import = branding.typst_template_import_path()
        inv_typ = (
            f'#import "{theme_import}": *\n'
            f'#show: brand_page_setup.with(doc_code: {typst_str(inv_name)}, classification: {typst_str(classification)}, rev: {typst_str(rev)})\n\n'
            f'#doc_masthead(\n'
            f'  "STAGE 03-M2 · COMMERCIAL INVOICE",\n'
            f'  {typst_str(f"Invoice {inv_name}")},\n'
            f'  subtitle: {typst_str(project_line)},\n'
            f'  matter_id: {typst_str(mid)},\n'
            f'  rev: {typst_str(rev)},\n'
            f'  classification: {typst_str(classification)},\n'
            f'  timestamp: {typst_str(build_ts_iso)},\n'
            f')\n\n'
            '#grid(columns: (1fr, 1fr), gutter: 10pt,\n'
            f'  callout_box("ISSUED BY", {typst_str(issuer)}),\n'
            f'  callout_box("BILL TO", {typst_str(bill_to_text)}),\n'
            ')\n'
            '#v(4pt)\n'
            '#grid(columns: (1fr, 1fr), gutter: 10pt,\n'
            f'  callout_box("PROJECT & SCOPE", {typst_str(project_line + (f" — {summary[:220]}" if summary else ""))}),\n'
            f'  callout_box("PAYMENT TERMS & SCHEDULE", {typst_str(terms_text)}),\n'
            ')\n\n'
            "#kpi_grid((\n"
            f'  (label: "NET INVOICE TOTAL", value: "${net_total:,.2f}", note: {typst_str(f"Tax: ${tax_amount:,.2f}" if not tax_exempt else "Tax Exempt")}),\n'
            f'  (label: "DEPOSIT DUE", value: "${deposit_due:,.2f}", note: {typst_str(f"{deposit_value:g}% deposit" if deposit_type == "percent" else "Flat deposit")}),\n'
            f'  (label: "BALANCE DUE", value: "${balance_due:,.2f}", note: {typst_str(f"{payment_terms} · Due {due_date}")}),\n'
            "))\n\n"
            '#section_bar("01", "Itemized Value & Commercial Summary")\n'
            f'{bom_table_markup}\n'
            f'{payment_callout_markup}'
            '#v(10pt)\n'
            '#callout_box("DISPATCH & REMITTANCE POLICY", "Delivered as a PLAIN_TEXT Gmail draft only (automated send disabled). Reference invoice number on remittance.")\n'
        )
        doc_helpers.put_matter_text(
            mid, inv_typ_name, inv_typ, tenant_id=tenant_id, content_type="text/plain; charset=utf-8", scope="root"
        )

        inv_build_log_name = f"{inv_name}_build_log.json"
        strict_warnings_opt = body.get("strict_warnings")
        try:
            with tempfile.TemporaryDirectory(prefix="flightdeck_typst_03m2_") as tmp_dir:
                tmp_typ = os.path.join(tmp_dir, inv_typ_name)
                tmp_pdf = os.path.join(tmp_dir, inv_pdf_name)
                tmp_build_log = os.path.join(tmp_dir, inv_build_log_name)
                with open(tmp_typ, "w", encoding="utf-8") as f:
                    f.write(inv_typ)
                inv_principal = db.get_handler_principal(self)
                inv_brand_tenant_id = (
                    inv_principal.tenant_id
                    if not inv_principal.is_admin()
                    else (
                        (body.get("tenant_id") if isinstance(body, dict) else None)
                        or tenant_id
                    )
                )
                result = typst_runner.compile_typst(
                    tmp_typ,
                    tmp_pdf,
                    brand["entity"],
                    white_label=white_label,
                    build_log_path=tmp_build_log,
                    strict_warnings=strict_warnings_opt,
                    creation_timestamp=build_ts_epoch,
                    tenant_id=inv_brand_tenant_id or tenant_id,
                    tenant_slug=brand.get("tenant_slug"),
                )
                with open(tmp_pdf, "rb") as pf:
                    inv_pdf_raw = pf.read()
                inv_build_log_raw = ""
                if os.path.isfile(tmp_build_log):
                    with open(tmp_build_log, "r", encoding="utf-8") as blf:
                        inv_build_log_raw = blf.read()
            pdf_bytes = result.pdf_bytes
            pdf_sha256 = result.pdf_sha256
        except typst_runner.TypstError as e:
            self._send_json(500, e.to_error_payload())
            return True
        except Exception as e:
            self._send_json(500, {"status": "ERROR", "exit_code": 1, "error": str(e), "stderr": str(e)})
            return True

        compiled_at = staged_at_now
        meta_payload = typst_runner.build_sidecar_metadata(
            inv_pdf_name,
            pdf_bytes=pdf_bytes,
            pdf_sha256=pdf_sha256,
            typst_version=result.typst_version,
            brand=brand["entity"],
            white_label=white_label,
            tenant_id=tenant_id,
            matter_id=mid,
            compiled_at=compiled_at,
            build_timestamp=build_ts_iso,
            creation_timestamp=build_ts_epoch,
            extra={
                "revision": rev,
                "stage": "03-m2",
                "staged_at": staged_at_now,
            },
        )

        greeting = f"{client_name}," if client_name else "Hello,"
        credit_line = f"Courtesy / Tier Credit ({tier}): -${credit_val:,.2f}\n" if credit_val > 0 else f"Tier: {tier}\n"
        tax_line = "Sales Tax: $0.00 (Tax Exempt)\n" if tax_exempt else f"Sales Tax ({eff_tax_rate:g}%): ${tax_amount:,.2f}\n"
        deposit_line = (
            f"Deposit Due: ${deposit_due:,.2f} | Balance Due: ${balance_due:,.2f}\n"
            if deposit_due > 0
            else ""
        )
        pay_online_line = (
            f"Pay Online ({charge_label}): {generated_payment_link_url}\n"
            if generated_payment_link_url
            else ""
        )
        draft_subject = f"[{display_name}] Invoice {inv_name} · Net Total ${net_total:,.2f}"
        draft_body = (
            f"{greeting}\n\n"
            f"Attached is invoice {inv_name}.pdf for {project_line} ({rev}).\n\n"
            f"Subtotal: ${full_val:,.2f}\n"
            f"{credit_line}"
            f"{tax_line}"
            f"Net Total: ${net_total:,.2f}\n"
            f"{deposit_line}"
            f"Payment Terms: {payment_terms} (Due {due_date})\n"
            f"{pay_online_line}\n"
            f"Thank you,\n{issuer}"
        )
        if white_label:
            draft_subject = branding.scrub_parent_brands(draft_subject)
            draft_body = branding.scrub_parent_brands(draft_body)
        draft_payload = {
            "matter_id": mid,
            "tenant_id": tenant_id,
            "mode": "PLAIN_TEXT",
            "auto_send": False,
            "messages_send_disabled": True,
            "brand": brand["entity"],
            "to": client_email,
            "client_name": client_name,
            "client_company": client_company,
            "payment_terms": payment_terms,
            "issue_date": issue_date,
            "due_date": due_date,
            "subtotal": full_val,
            "tier_credit": credit_val,
            "tax_rate_pct": eff_tax_rate,
            "tax_exempt": tax_exempt,
            "tax_amount": tax_amount,
            "net_total": net_total,
            "deposit_due": deposit_due,
            "balance_due": balance_due,
            "payment_status": payment_status,
            "payment_link_url": payment_link_url,
            "source_mode": source_mode,
            "isolated": isolated,
            "classification": classification,
            "subject": draft_subject,
            "body": draft_body,
            "attachment": inv_pdf_name,
            "attachment_bytes": pdf_bytes,
            "attachment_sha256": result.pdf_sha256,
            "staged_at": staged_at_now,
        }
        invoice_uploads: list[dict[str, Any]] = [
            {
                "filename": inv_pdf_name,
                "data": inv_pdf_raw,
                "content_type": "application/pdf",
                "scope": "root",
                "local_scopes": ("root", "workspace"),
            },
        ]
        if inv_build_log_raw:
            invoice_uploads.append(
                {
                    "filename": inv_build_log_name,
                    "text": inv_build_log_raw,
                    "content_type": "application/json; charset=utf-8",
                    "scope": "workspace",
                }
            )
        invoice_uploads.extend(
            [
                {
                    "filename": inv_meta_name,
                    "text": json.dumps(meta_payload, indent=2),
                    "content_type": "application/json; charset=utf-8",
                    "scope": "root",
                },
                {
                    "filename": inv_draft_name,
                    "text": json.dumps(draft_payload, indent=2),
                    "content_type": "application/json; charset=utf-8",
                    "scope": "root",
                },
            ]
        )
        try:
            invoice_put_results = doc_helpers.put_matter_batch(mid, invoice_uploads, tenant_id=tenant_id)
        except Exception as e:
            self._send_json(500, {"status": "ERROR", "exit_code": 1, "error": str(e), "stderr": str(e)})
            return True
        inv_put = invoice_put_results[0]

        state_patch: dict[str, Any] = {
            "matter_id": mid,
            "pricing_tier": tier,
            "full_value_usd": full_val,
            "quote_usd": net_total,
            "gates": {"03-m2": "DRAFT_STAGED"},
            "event": (
                f"Stage 03-M2 compiled {inv_pdf_name} (Full ${full_val:,.2f}, Net ${net_total:,.2f}, "
                f"Tax ${tax_amount:,.2f}, Due {due_date}, brand={brand['entity']}, "
                f"sha256={result.pdf_sha256}, warnings={result.warning_count}) "
                f"& staged PLAIN_TEXT draft"
                + (" with Stripe payment link." if generated_payment_link_url else ".")
            ),
        }
        if generated_payment_link_url:
            state_patch["payment_link_url"] = generated_payment_link_url

        try:
            with STATE_LOCK:
                cur = db.get_state(tenant_id, mid)
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage03m2/invoice", cur, matter_id=mid
                )
                if ok_guard:
                    state = db.update_state(tenant_id, state_patch, allow_protected_gates=True)
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": mid})
            return True
        if not ok_guard:
            self._send_json(guard_code, guard_err)
            return True

        if not isolated:
            gmail_result = integrations.create_gmail_draft(draft_payload, inv_put["uri"])
        else:
            gmail_result = {
                "mode": "blocked_client_isolated",
                "status": "BLOCKED",
                "reason": "[CLIENT-ISOLATED] active; Gmail and webhook draft sync blocked (local draft staged only).",
            }
        pdf_name = f"{inv_name}.pdf"
        pdf_url = (
            f"/api/stage02/file?tenant_id={urllib.parse.quote(tenant_id)}"
            f"&matter_id={urllib.parse.quote(mid)}&name={urllib.parse.quote(pdf_name)}"
        )

        self._send_json(
            200,
            {
                "status": "DRAFT_STAGED",
                "exit_code": result.exit_code,
                "typst_version": result.typst_version,
                "brand": brand["entity"],
                "invoice_pdf": pdf_name,
                "pdf_bytes": pdf_bytes,
                "pdf_sha256": pdf_sha256,
                "compiled_at": compiled_at,
                "pdf_url": pdf_url,
                "warnings": result.warnings,
                "warning_count": result.warning_count,
                "build_log": inv_build_log_name,
                "payment_status": state.get("payment_status") or payment_status,
                "payment_link_url": state.get("payment_link_url") or payment_link_url,
                "payment_link": payment_link_result,
                "draft": draft_payload,
                "gmail": gmail_result,
                "state": state,
            },
        )
        return True

    if path == "/api/stage03m2/payment-status":
        if not db.require_write(self):
            return True
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, req_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, req_mid)
        if not ok_access:
            return True
        next_status = str(body.get("payment_status") or "").strip().upper()
        if next_status not in db.VALID_PAYMENT_STATUSES:
            self._send_json(
                400,
                {
                    "error": "invalid_payment_status",
                    "payment_status": next_status,
                    "allowed": sorted(db.VALID_PAYMENT_STATUSES),
                },
            )
            return True
        note = strip_forbidden_markers(str(body.get("note") or "")).strip()[:160]
        try:
            with STATE_LOCK:
                current = db.get_state(tenant_id, scoped_mid)
                mid = validate_matter_id(current["matter_id"])
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage03m2/payment-status", current, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
                now = db.utc_now()
                deposit_paid_at = str(current.get("deposit_paid_at") or "").strip()
                paid_at = str(current.get("paid_at") or "").strip()
                if next_status == "DEPOSIT_PAID":
                    deposit_paid_at = deposit_paid_at or now
                    paid_at = ""
                elif next_status == "PAID":
                    paid_at = now
                    dep_due = float((current.get("quote_totals") or {}).get("deposit_due") or 0.0)
                    if dep_due > 0 and not deposit_paid_at:
                        deposit_paid_at = now
                else:
                    deposit_paid_at = ""
                    paid_at = ""
                ev_msg = f"Stage 03-M2 payment status updated to {next_status}" + (f" ({note})" if note else ".")
                state = db.update_state(
                    tenant_id,
                    {
                        "matter_id": mid,
                        "payment_status": next_status,
                        "deposit_paid_at": deposit_paid_at,
                        "paid_at": paid_at,
                        "event": ev_msg,
                    },
                )
        except ValueError:
            self._send_json(400, {"error": "invalid_matter_id"})
            return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        self._send_json(
            200,
            {
                "ok": True,
                "matter_id": mid,
                "payment_status": state.get("payment_status") or next_status,
                "deposit_paid_at": state.get("deposit_paid_at") or "",
                "paid_at": state.get("paid_at") or "",
                "payment_link_url": state.get("payment_link_url") or "",
                "state": state,
            },
        )
        return True

    if path == "/api/stage04/commit":
        if not db.require_write(self):
            return True
        body = stage_guards.strip_untrusted_bypass_keys(body)
        ok_iso_cls, iso_cls_err, _ = integrations.validate_ingress_isolation_fields(body)
        if not ok_iso_cls and iso_cls_err is not None:
            self._send_json(400, iso_cls_err)
            return True
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, req_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, req_mid)
        if not ok_access:
            return True
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
                try:
                    mid = validate_matter_id(state["matter_id"])
                except ValueError:
                    self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))})
                    return True
                try:
                    rev = validate_revision(state.get("revision", "v1.1"))
                except ValueError:
                    self._send_json(400, {"error": "invalid_revision", "revision": str(state.get("revision"))})
                    return True
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage04/commit", state, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        isolated = bool(state.get("isolated", True))
        route_prefix = "/[CLIENT-ISOLATED]/" if isolated else "/INTERNAL/"
        drive_path = f"{route_prefix}{mid}/"
        slug = safe_slug(mid)
        is_async = bool(body.get("async", False))
        manifest_name = f"{mid}_catalog_manifest.json"
        try:
            doc_helpers.matter_object_key(mid, manifest_name, tenant_id=tenant_id)
            if not doc_helpers.is_s3_enabled():
                tdir = tenant_dir(tenant_id, create=True)
                safe_join(tdir, manifest_name)
        except ValueError:
            self._send_json(400, {"ok": False, "error": "invalid_path"})
            return True

        def _step_build_manifest(ctx: job_runner.JobContext) -> str:
            ctx.check_canceled()
            # Gather compiled & produced artifacts from tenant-scoped object storage
            candidate_items = [
                item
                for item in doc_helpers.list_matter_objects(mid, tenant_id=tenant_id)
                if (fname := str(item.get("name") or ""))
                and not is_blocked_db_file(fname)
                and "catalog_manifest" not in fname
            ]
            s3_mode = doc_helpers.is_s3_enabled()

            def _resolve_artifact_entry(item: dict[str, Any]) -> dict[str, Any] | None:
                fname = str(item.get("name") or "")
                rel_name = fname if item.get("scope") == "root" else f"deliverables/{fname}"
                if s3_mode:
                    key = str(item.get("key") or doc_helpers.matter_object_key(mid, fname, tenant_id=tenant_id))
                    head = doc_helpers.head_key_metadata(key)
                    if head is None:
                        return None
                    meta_sha = str(head.get("sha256") or "").strip().lower()
                    if len(meta_sha) >= 16:
                        size_bytes = int(head["bytes"]) if head.get("bytes") is not None else int(item.get("bytes", 0))
                        return {"file": rel_name, "sha256_prefix": meta_sha[:16], "bytes": size_bytes}
                raw_art = doc_helpers.get_matter_bytes(mid, fname, tenant_id=tenant_id)
                if raw_art is None:
                    return None
                sha = hashlib.sha256(raw_art).hexdigest()[:16]
                return {"file": rel_name, "sha256_prefix": sha, "bytes": len(raw_art)}

            if s3_mode and len(candidate_items) > 1:
                doc_helpers.ensure_s3_bucket()
                with ThreadPoolExecutor(max_workers=min(8, len(candidate_items))) as pool:
                    resolved_entries = list(pool.map(_resolve_artifact_entry, candidate_items))
            else:
                resolved_entries = [_resolve_artifact_entry(item) for item in candidate_items]
            artifacts = [entry for entry in resolved_entries if entry is not None]

            # Hard Qdrant 768-D fail-closed isolation firewall
            raw_entity = str(state.get("entity", "SpatialOps"))
            resolved_entity_key: str | None = None
            entity_resolve_err: str | None = None
            try:
                resolved_entity_key = branding.resolve_entity_key(raw_entity)
            except ValueError as exc:
                entity_resolve_err = str(exc)

            raw_indexing = (
                body.get("qdrant_768d_indexing")
                if isinstance(body, dict) and "qdrant_768d_indexing" in body and body.get("qdrant_768d_indexing") is not None
                else state.get("qdrant_768d_indexing")
            )
            explicit_indexing_opt_out = (
                raw_indexing is False
                or (isinstance(raw_indexing, str) and raw_indexing.strip().lower() == "false")
            )
            if explicit_indexing_opt_out:
                qdrant_768d_indexing = False
            elif raw_indexing is True or (isinstance(raw_indexing, str) and raw_indexing.strip().lower() == "true"):
                qdrant_768d_indexing = True
            else:
                qdrant_768d_indexing = not isolated

            manifest = {
                "tenant_id": tenant_id,
                "matter_id": mid,
                "revision": rev,
                "entity": resolved_entity_key if resolved_entity_key is not None else raw_entity,
                "isolated": isolated,
                "qdrant_768d_indexing": qdrant_768d_indexing,
                "drive_path": drive_path,
                "classification": "CLIENT-ISOLATED" if isolated else "INTERNAL",
                "qdrant_collection": "drive_knowledge_768d",
                "qdrant_firewall": "ALLOWED",
                "qdrant_chunks_indexed": 0,
                "artifacts": artifacts,
                "committed_at": db.utc_now(),
            }
            qdrant_block_mode = integrations._shared_qdrant_block_reason(manifest, state)
            qdrant_blocked = qdrant_block_mode is not None or entity_resolve_err is not None
            qdrant_firewall = "BLOCKED" if qdrant_blocked else "ALLOWED"
            qdrant_indexed = 0 if qdrant_blocked else len(artifacts)
            manifest["qdrant_firewall"] = qdrant_firewall
            manifest["qdrant_chunks_indexed"] = qdrant_indexed
            allow_fieldit_tenant_vault = (
                resolved_entity_key == "it_whitelabel"
                and entity_resolve_err is None
                and qdrant_block_mode != "blocked_unknown_entity"
                and tenant_id is not None
                and tenant_id not in (db.INTERNAL_TENANT_ID, auth.DEFAULT_INTERNAL_TENANT_ID)
                and not explicit_indexing_opt_out
            )

            manifest_put = doc_helpers.put_matter_text(
                mid,
                manifest_name,
                json.dumps(manifest, indent=2),
                tenant_id=tenant_id,
                content_type="application/json; charset=utf-8",
                scope="root",
            )
            ctx.data["manifest"] = manifest
            ctx.data["manifest_path"] = manifest_put["uri"]
            ctx.data["qdrant_firewall"] = qdrant_firewall
            ctx.data["qdrant_blocked"] = qdrant_blocked
            ctx.data["qdrant_block_mode"] = qdrant_block_mode
            ctx.data["resolved_entity_key"] = resolved_entity_key
            ctx.data["entity_resolve_err"] = entity_resolve_err
            ctx.data["raw_entity"] = raw_entity
            ctx.data["qdrant_768d_indexing"] = qdrant_768d_indexing
            ctx.data["explicit_indexing_opt_out"] = explicit_indexing_opt_out
            ctx.data["tenant_id"] = tenant_id
            ctx.data["allow_fieldit_tenant_vault"] = allow_fieldit_tenant_vault
            return f"Manifest written ({len(artifacts)} artifact(s) · Qdrant {qdrant_firewall})"

        def _step_catalog_commit(ctx: job_runner.JobContext) -> str:
            ctx.check_canceled()
            manifest = ctx.data["manifest"]
            qdrant_firewall = ctx.data["qdrant_firewall"]
            committed_verdict = stage_guards.format_committed_verdict(rev)
            with STATE_LOCK:
                cur = db.get_state(tenant_id, mid)
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage04/commit", cur, matter_id=mid
                )
                if not ok_guard:
                    ctx.data["error_result"] = guard_err
                    raise stage_guards.PreconditionConflictError(guard_code, guard_err)
                updated_state = db.update_state(
                    tenant_id,
                    {
                        "matter_id": mid,
                        "gates": {"04": committed_verdict},
                        "event": f"Stage 04 committed {drive_path} ({len(manifest['artifacts'])} artifacts) · Qdrant 768-D {qdrant_firewall}.",
                    },
                    allow_protected_gates=True,
                )
            ctx.data["state"] = updated_state
            return f"Gate 04 -> {committed_verdict}"

        def _step_sync_drive(ctx: job_runner.JobContext) -> str:
            ctx.check_canceled()
            manifest = ctx.data["manifest"]
            if isolated:
                drive_res = {
                    "mode": "blocked_client_isolated",
                    "status": "BLOCKED",
                    "reason": "[CLIENT-ISOLATED] active; Google Drive and webhook catalog sync blocked (local manifest staged only).",
                }
                ctx.data["drive_result"] = drive_res
                return "Drive sync: blocked_client_isolated"
            drive_res = integrations.sync_drive_catalog(manifest, ctx.data["manifest_path"])
            ctx.data["drive_result"] = drive_res
            return f"Drive sync: {drive_res.get('mode', 'done')}"

        def _step_qdrant_push(ctx: job_runner.JobContext) -> str:
            ctx.check_canceled()
            manifest = ctx.data["manifest"]
            cur_state = ctx.data.get("state") or state
            qdrant_blocked = bool(ctx.data.get("qdrant_blocked", isolated))
            qdrant_block_mode = ctx.data.get("qdrant_block_mode")
            resolved_entity_key = ctx.data.get("resolved_entity_key")
            entity_resolve_err = ctx.data.get("entity_resolve_err")
            raw_entity = ctx.data.get("raw_entity", str(cur_state.get("entity", "SpatialOps")))
            qdrant_firewall = ctx.data.get("qdrant_firewall", "BLOCKED" if qdrant_blocked else "ALLOWED")
            qdrant_768d_indexing = bool(ctx.data.get("qdrant_768d_indexing", not isolated))
            explicit_indexing_opt_out = bool(ctx.data.get("explicit_indexing_opt_out", False))
            tenant_id = ctx.data.get("tenant_id")
            allow_fieldit_tenant_vault = bool(ctx.data.get("allow_fieldit_tenant_vault", False))

            # Two-tier Qdrant routing (private vault + sanitized entity KB + optional shared mirror)
            # Hard isolation: when Qdrant guard blocks (except FieldIT tenant-scoped local vault), short-circuit completely.
            two_tier_docs: list[dict[str, str]] = []
            if (not qdrant_blocked) or allow_fieldit_tenant_vault:
                if cur_state.get("intake_summary"):
                    two_tier_docs.append({"id": f"{slug}_intake", "text": str(cur_state["intake_summary"])})
                spec_name_found, spec_raw_opt = doc_helpers.resolve_and_get_matter_text(
                    mid, slug, "Spec", ".md", rev=rev, tenant_id=tenant_id
                )
                spec_txt = (spec_raw_opt or "").strip() if spec_name_found else ""
                if spec_txt:
                    two_tier_docs.append({"id": f"{slug}_spec_{rev}", "text": spec_txt})

            client_name = str(
                (body.get("client_name") if isinstance(body, dict) else None)
                or cur_state.get("client_name")
                or ""
            ).strip()
            body_denylist = body.get("client_denylist") if isinstance(body, dict) and isinstance(body.get("client_denylist"), list) else []
            state_denylist = cur_state.get("client_denylist") if isinstance(cur_state.get("client_denylist"), list) else []
            client_denylist = list(
                dict.fromkeys(
                    str(term).strip()
                    for term in (*state_denylist, *body_denylist)
                    if str(term).strip()
                )
            )

            with ThreadPoolExecutor(max_workers=2) as pool:
                fut_qdrant = pool.submit(integrations.push_qdrant_768d, manifest, cur_state)
                fut_two_tier = None
                if ((not qdrant_blocked) or allow_fieldit_tenant_vault) and two_tier_docs and resolved_entity_key is not None:
                    two_tier_manifest = {
                        **manifest,
                        "matter_slug": slug,
                        "isolated": isolated,
                        "entity": resolved_entity_key,
                        "qdrant_firewall": qdrant_firewall,
                        "qdrant_768d_indexing": (not explicit_indexing_opt_out) if allow_fieldit_tenant_vault else qdrant_768d_indexing,
                        "client_name": client_name,
                        "client_denylist": client_denylist,
                    }
                    if tenant_id is not None:
                        two_tier_manifest["tenant_id"] = tenant_id
                    fut_two_tier = pool.submit(integrations.push_two_tier, two_tier_manifest, two_tier_docs, cur_state)

                qdrant_result = fut_qdrant.result()
                if fut_two_tier is not None:
                    two_tier_res = fut_two_tier.result()
                elif qdrant_block_mode == "blocked_client_isolated":
                    two_tier_res = {
                        "mode": "blocked_client_isolated",
                        "status": "BLOCKED",
                        "reason": "[CLIENT-ISOLATED] active; short-circuited with zero Gemini API calls and zero shared Qdrant upserts.",
                        "vault_collection": None,
                        "kb_collection": None,
                        "shared_collection": None,
                        "vault_chunks": 0,
                        "kb_chunks": 0,
                        "shared_chunks": 0,
                        "pending_vault_chunks": 0,
                        "pending_shared_chunks": 0,
                        "embed_sources": [],
                    }
                elif entity_resolve_err is not None or qdrant_block_mode == "blocked_unknown_entity":
                    two_tier_res = {
                        "mode": "blocked_unknown_entity",
                        "status": "BLOCKED",
                        "reason": f"Fail-closed entity resolution rejected matter entity: {entity_resolve_err or raw_entity}",
                        "vault_collection": None,
                        "kb_collection": None,
                        "shared_collection": None,
                        "vault_chunks": 0,
                        "kb_chunks": 0,
                        "shared_chunks": 0,
                        "pending_vault_chunks": 0,
                        "pending_shared_chunks": 0,
                        "embed_sources": [],
                    }
                else:
                    two_tier_res = {"mode": "skipped", "note": "No text docs to embed."}

            ctx.data["qdrant_result"] = qdrant_result
            ctx.data["two_tier_res"] = two_tier_res
            return f"Qdrant: {qdrant_result.get('status', 'done')} · two-tier: {two_tier_res.get('mode', 'done')}"

        def _finalize_04(ctx: job_runner.JobContext) -> dict[str, Any]:
            return {
                "status": "COMMITTED",
                "manifest": ctx.data["manifest"],
                "drive": ctx.data["drive_result"],
                "qdrant": ctx.data["qdrant_result"],
                "qdrant_two_tier": ctx.data["two_tier_res"],
                "state": ctx.data["state"],
            }

        steps = [
            ("build_manifest", "Build Catalog Manifest & SHA-256 Hashes", _step_build_manifest),
            ("catalog_commit", "Commit Stage 04 Gate in SQLite", _step_catalog_commit),
            ("sync_drive", "Sync Catalog to Drive / n8n", _step_sync_drive),
            ("qdrant_push", "Push Qdrant 768-D & Two-Tier Embeddings", _step_qdrant_push),
        ]

        if is_async:
            try:
                job = job_runner.start_job(
                    matter_id=mid,
                    stage="04",
                    steps=steps,
                    finalize_fn=_finalize_04,
                    tenant_id=tenant_id,
                )
            except job_runner.JobCapacityError as exc:
                self._send_json(exc.http_status, {"error": exc.code, "message": str(exc)})
                return True
            self._send_json(202, job)
            return True

        sync_ctx = job_runner.JobContext(job_runner.RUNNER, "sync", mid, {})
        _step_build_manifest(sync_ctx)
        try:
            _step_catalog_commit(sync_ctx)
        except stage_guards.PreconditionConflictError as exc:
            self._send_json(exc.http_status, exc.error_payload)
            return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "matter_id": mid})
            return True
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_drive = pool.submit(contextvars.copy_context().run, _step_sync_drive, sync_ctx)
            f_qdrant = pool.submit(contextvars.copy_context().run, _step_qdrant_push, sync_ctx)
            f_drive.result()
            f_qdrant.result()
        self._send_json(200, _finalize_04(sync_ctx))
        return True

    if path == "/api/templates/letterhead/compile":
        if not db.require_write(self):
            return True
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_scope, scoped_tenant_slug, brand_tid = resolve_brand_tenant_scope(self, body)
        if not ok_scope:
            return True
        _LETTERHEAD_CONTROL_KEYS = {
            "tenant_id",
            "tenant_slug",
            "matter_id",
            "entity",
            "brand_override",
            "white_label",
            "creation_timestamp",
            "build_timestamp",
            "filename",
            "payload",
            "revision",
            "strict_warnings",
        }
        ok_mid, req_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True

        matter_scoped = req_mid is not None
        state: dict[str, Any] = {}
        mid = ""
        rev = "v1.0"
        req_tenant_slug: str | None = None
        if matter_scoped:
            ok_access, scoped_mid = db.check_matter_access(self, req_mid)
            if not ok_access:
                return True
            try:
                with STATE_LOCK:
                    state = db.get_state(tenant_id, scoped_mid)
                    try:
                        mid = validate_matter_id(state["matter_id"])
                    except ValueError:
                        self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))})
                        return True
                    ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                        "POST /api/templates/letterhead/compile", state, matter_id=mid
                    )
                    if not ok_guard:
                        self._send_json(guard_code, guard_err)
                        return True
            except LookupError:
                self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
                return True
            raw_rev = body.get("revision") or state.get("revision", "v1.1")
            try:
                rev = validate_revision(raw_rev)
            except ValueError:
                self._send_json(400, {"error": "invalid_revision", "revision": str(raw_rev)})
                return True
            ok_brand, brand, white_label = _resolve_matter_brand(self, state, body, tenant_id=tenant_id)
            if not ok_brand or brand is None:
                return True
            req_tenant_slug = brand.get("tenant_slug") or scoped_tenant_slug
        else:
            raw_rev = body.get("revision") or "v1.0"
            try:
                rev = validate_revision(raw_rev)
            except ValueError:
                self._send_json(400, {"error": "invalid_revision", "revision": str(raw_rev)})
                return True
            req_tenant_slug = scoped_tenant_slug
            if req_tenant_slug:
                try:
                    req_tenant_slug = str(db.validate_tenant_slug(req_tenant_slug))
                except ValueError as exc:
                    self._send_json(400, {"error": "invalid_tenant_id", "detail": str(exc)})
                    return True
            wl_locked = is_white_label_locked(
                self,
                tenant_id=brand_tid or tenant_id,
                tenant_slug=req_tenant_slug,
                entity=str(body.get("entity") or "").strip() or None,
            )
            raw_entity = body.get("entity")
            if raw_entity is None or not str(raw_entity).strip():
                raw_entity = "it_whitelabel" if (wl_locked or bool(body.get("white_label", False))) else "SpatialOps"
            if not db.require_avenue_access(self, str(raw_entity)):
                return True
            effective_wl = resolve_effective_white_label(
                self,
                tenant_id=brand_tid or tenant_id,
                tenant_slug=req_tenant_slug,
                entity=str(raw_entity),
                requested_white_label=body.get("white_label"),
                default_white_label=False,
            )
            try:
                brand, white_label = branding.resolve_matter_brand(
                    str(raw_entity or ""),
                    brand_override=body.get("brand_override"),
                    white_label=effective_wl,
                    tenant_id=brand_tid or tenant_id,
                    tenant_slug=req_tenant_slug,
                )
            except LookupError as exc:
                self._send_json(404, {"status": "ERROR", "error": "tenant_not_found", "detail": str(exc)})
                return True
            except ValueError as exc:
                self._send_json(422, {"status": "ERROR", "error": "invalid_brand", "detail": str(exc)})
                return True

        nested_payload = body.get("payload")
        if nested_payload is not None and not isinstance(nested_payload, dict):
            self._send_json(400, {"error": "invalid_payload", "detail": "payload must be a JSON object"})
            return True
        raw_payload: dict[str, Any] = {
            k: v for k, v in body.items() if k not in _LETTERHEAD_CONTROL_KEYS
        }
        if isinstance(nested_payload, dict):
            raw_payload.update(nested_payload)

        import template_schemas

        resolved_slug = brand.get("tenant_slug") or req_tenant_slug
        raw_payload = template_schemas.load_merged_tenant_payload(
            resolved_slug or tenant_id,
            "letterhead",
            raw_payload,
            fallback_tenant_id=tenant_id if resolved_slug else None,
            white_label=white_label,
        )
        lh_errors = template_schemas.validate_template_payload("letterhead", raw_payload)
        if lh_errors:
            self._send_json(
                422,
                {
                    "status": "ERROR",
                    "error": "schema_validation_failed",
                    "template": "letterhead",
                    "errors": lh_errors,
                },
            )
            return True

        try:
            sanitized_payload = sanitize_letterhead_payload(raw_payload, white_label=white_label)
        except ValueError as exc:
            self._send_json(400, {"error": "invalid_payload", "detail": str(exc)})
            return True

        if matter_scoped:
            sanitized_payload.setdefault("matter_id", mid)
            sanitized_payload.setdefault(
                "classification",
                "CLIENT-ISOLATED" if state.get("isolated") else "INTERNAL",
            )
            sanitized_payload.setdefault("rev", rev)
        else:
            sanitized_payload.setdefault("rev", rev)

        project_root = branding._typst_root_dir()
        template_path = os.path.join(project_root, "templates", "letterhead.typ")
        if not os.path.isfile(template_path):
            self._send_json(500, {"status": "ERROR", "error": "template_not_found", "template": "letterhead.typ"})
            return True

        tdir = tenant_dir(tenant_id, create=True)
        mdir = matter_dir(tenant_id, mid) if matter_scoped else ""
        allowed_asset_roots = [project_root] + ([mdir] if mdir else [])
        compile_assets: dict[str, str] = {}
        ts_override = body.get("creation_timestamp")
        if ts_override is None or (isinstance(ts_override, str) and not ts_override.strip()):
            ts_override = body.get("build_timestamp")
        build_ts_iso, build_ts_epoch = branding.resolve_build_timestamp(
            state.get("created_at") if matter_scoped else None,
            override=ts_override,
        )

        with contextlib.ExitStack() as stack:
            s3_asset_stage_dir: str | None = None
            for asset_field in ("signature_image", "watermark_image", "stamp_image"):
                raw_asset = sanitized_payload.get(asset_field)
                if raw_asset is None or not str(raw_asset).strip():
                    continue
                try:
                    resolved_asset = resolve_letterhead_asset_path(raw_asset, allowed_asset_roots)
                except ValueError as exc:
                    resolved_asset = ""
                    if matter_scoped and doc_helpers.is_s3_enabled():
                        raw_str = str(raw_asset).strip()
                        ext = os.path.splitext(raw_str)[1].lower()
                        if (
                            "\x00" not in raw_str
                            and "/" not in raw_str
                            and "\\" not in raw_str
                            and ".." not in raw_str
                            and ext in doc_helpers._LETTERHEAD_IMAGE_EXTS
                        ):
                            try:
                                asset_bytes = doc_helpers.get_matter_bytes(mid, raw_str, tenant_id=tenant_id)
                            except ValueError:
                                asset_bytes = None
                            if asset_bytes is not None:
                                if s3_asset_stage_dir is None:
                                    s3_asset_stage_dir = stack.enter_context(
                                        tempfile.TemporaryDirectory(prefix="flightdeck_letterhead_assets_")
                                    )
                                try:
                                    staged_path = safe_join(s3_asset_stage_dir, os.path.basename(raw_str))
                                    with open(staged_path, "wb") as afh:
                                        afh.write(asset_bytes)
                                    resolved_asset = resolve_letterhead_asset_path(raw_str, [s3_asset_stage_dir])
                                except ValueError:
                                    resolved_asset = ""
                    if not resolved_asset:
                        self._send_json(400, {"error": "invalid_asset_path", "field": asset_field, "detail": str(exc)})
                        return True
                if branding.is_within_typst_root(resolved_asset):
                    rel_asset = branding.typst_asset_path(resolved_asset)
                else:
                    rel_asset = f"/assets/{asset_field}_{os.path.basename(resolved_asset)}"
                compile_assets[rel_asset] = resolved_asset
                sanitized_payload[asset_field] = rel_asset

            raw_fname = str(body.get("filename") or "").strip()
            if matter_scoped:
                stem = safe_slug(os.path.splitext(raw_fname)[0]) if raw_fname else f"{mid}_Letterhead_{rev}"
                if not stem.startswith(f"{mid}_"):
                    stem = f"{mid}_{stem}"
                out_dir = (
                    stack.enter_context(tempfile.TemporaryDirectory(prefix="flightdeck_letterhead_"))
                    if doc_helpers.is_s3_enabled()
                    else tdir
                )
            else:
                out_dir = safe_join(tdir, "letterheads")
                os.makedirs(out_dir, exist_ok=True)
                stem = safe_slug(os.path.splitext(raw_fname)[0]) if raw_fname else f"letterhead_{brand['entity']}_{rev}"

            try:
                payload_path = safe_join(out_dir, f"{stem}.payload.json")
                pdf_path = safe_join(out_dir, f"{stem}.pdf")
                meta_path = typst_runner.sidecar_meta_path(pdf_path)
                build_log_path = safe_join(out_dir, f"{stem}_build_log.json")
            except ValueError:
                self._send_json(400, {"error": "invalid_path"})
                return True

            with open(payload_path, "w", encoding="utf-8") as pf:
                json.dump(sanitized_payload, pf, indent=2, sort_keys=True)

            if branding.is_within_typst_root(template_path) and branding.is_within_typst_root(payload_path):
                payload_typst_path = branding.typst_asset_path(payload_path)
            else:
                payload_typst_path = f"/assets/{os.path.basename(payload_path)}"
            compile_assets[payload_typst_path] = payload_path

            try:
                compile_res = typst_runner.compile_typst(
                    template_path,
                    pdf_path,
                    brand["entity"],
                    white_label=white_label,
                    build_log_path=build_log_path,
                    strict_warnings=body.get("strict_warnings"),
                    creation_timestamp=build_ts_epoch,
                    assets=compile_assets,
                    tenant_id=brand_tid or tenant_id,
                    tenant_slug=resolved_slug,
                    extra_inputs={
                        "payload_file": payload_typst_path,
                        "white_label": "true" if white_label else "false",
                    },
                )
                ver = compile_res.typst_version
                warnings = list(compile_res.warnings)
                pdf_bytes = compile_res.pdf_bytes
                pdf_sha256 = compile_res.pdf_sha256
                compiled_at = db.utc_now()
                pdf_name = os.path.basename(pdf_path)
                meta_name = os.path.basename(meta_path)
                build_log_name = os.path.basename(build_log_path)

                meta_payload = typst_runner.build_sidecar_metadata(
                    pdf_path,
                    pdf_bytes=pdf_bytes,
                    pdf_sha256=pdf_sha256,
                    typst_version=ver,
                    brand=brand["entity"],
                    white_label=white_label,
                    tenant_id=tenant_id,
                    matter_id=mid if matter_scoped else None,
                    compiled_at=compiled_at,
                    build_timestamp=build_ts_iso,
                    creation_timestamp=build_ts_epoch,
                    extra={
                        "template": "letterhead",
                        "revision": rev,
                    },
                )
                typst_runner.write_sidecar_metadata(meta_path, meta_payload)

                pdf_url = ""
                if matter_scoped:
                    doc_helpers.persist_typst_artifacts(
                        mid,
                        pdf_path,
                        meta_path,
                        build_log_path,
                        tenant_id=tenant_id,
                    )
                    pdf_url = (
                        f"/api/stage02/file?tenant_id={urllib.parse.quote(tenant_id)}"
                        f"&matter_id={urllib.parse.quote(mid)}&name={urllib.parse.quote(pdf_name)}"
                    )
                    ok_guard = True
                    guard_code = 200
                    guard_err: dict[str, Any] = {}
                    try:
                        with STATE_LOCK:
                            cur = db.get_state(tenant_id, mid)
                            ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                                "POST /api/templates/letterhead/compile", cur, matter_id=mid
                            )
                            if ok_guard:
                                state = db.update_state(
                                    tenant_id,
                                    {
                                        "matter_id": mid,
                                        "event": f"Compiled letterhead {pdf_name} ({pdf_bytes} bytes · brand={brand['entity']})",
                                    },
                                )
                    except LookupError:
                        self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": mid})
                        return True
                    if not ok_guard:
                        self._send_json(guard_code, guard_err)
                        return True

                resp_body: dict[str, Any] = {
                    "tenant_id": tenant_id,
                    "status": "PASS",
                    "exit_code": 0,
                    "template": "letterhead",
                    "typst_version": ver,
                    "brand": brand["entity"],
                    "white_label": white_label,
                    "pdf_file": pdf_name,
                    "meta_file": meta_name,
                    "build_log": build_log_name,
                    "pdf_bytes": pdf_bytes,
                    "pdf_sha256": pdf_sha256,
                    "compiled_at": compiled_at,
                    "build_timestamp": build_ts_iso,
                    "creation_timestamp": build_ts_epoch,
                    "warnings": warnings,
                }
                if matter_scoped:
                    resp_body["matter_id"] = mid
                    resp_body["pdf_url"] = pdf_url
                    resp_body["state"] = state
                self._send_json(200, resp_body)
            except typst_runner.TypstError as exc:
                self._send_json(500, exc.to_error_payload())
            except Exception as exc:
                self._send_json(500, {"status": "ERROR", "exit_code": 1, "error": str(exc)})
        return True

    if path == "/api/templates/compile":
        if not db.require_write(self):
            return True
        body = stage_guards.strip_untrusted_bypass_keys(body)
        template_name = str(body.get("template") or "").strip()
        if template_name not in branding.DYNAMIC_TEMPLATES:
            self._send_json(
                400,
                {
                    "status": "ERROR",
                    "error": "unknown_template",
                    "template": template_name,
                    "allowed": sorted(branding.DYNAMIC_TEMPLATES.keys()),
                },
            )
            return True

        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True

        ok_mid, req_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, req_mid)
        if not ok_access:
            return True
        if body.get("entity") is not None and not db.require_avenue_access(self, str(body.get("entity"))):
            return True
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
                try:
                    mid = validate_matter_id(state["matter_id"])
                except ValueError:
                    self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))})
                    return True
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/templates/compile", state, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        try:
            rev = validate_revision(body.get("revision") or state.get("revision", "v1.1"))
        except ValueError:
            self._send_json(400, {"error": "invalid_revision", "revision": str(body.get("revision") or state.get("revision"))})
            return True

        ok_brand, brand, white_label = _resolve_matter_brand(self, state, body, tenant_id=tenant_id)
        if not ok_brand or brand is None:
            return True

        raw_payload = body.get("payload")
        if raw_payload is not None and not isinstance(raw_payload, dict):
            self._send_json(400, {"status": "ERROR", "error": "invalid_payload", "detail": "payload must be a JSON object"})
            return True

        import template_schemas

        resolved_slug = brand.get("tenant_slug") or request_tenant_slug(self, body)
        if raw_payload is not None:
            raw_payload = template_schemas.load_merged_tenant_payload(
                resolved_slug or tenant_id,
                template_name,
                raw_payload,
                fallback_tenant_id=tenant_id if resolved_slug else None,
                white_label=white_label,
            )
            dyn_errors = template_schemas.validate_template_payload(template_name, raw_payload)
            if dyn_errors:
                self._send_json(
                    422,
                    {
                        "status": "ERROR",
                        "error": "schema_validation_failed",
                        "template": template_name,
                        "errors": dyn_errors,
                    },
                )
                return True
        elif not body.get("payload_file"):
            merged_defaults = template_schemas.load_merged_tenant_payload(
                resolved_slug or tenant_id,
                template_name,
                None,
                fallback_tenant_id=tenant_id if resolved_slug else None,
                white_label=white_label,
            )
            if merged_defaults:
                dyn_errors = template_schemas.validate_template_payload(template_name, merged_defaults)
                if dyn_errors:
                    self._send_json(
                        422,
                        {
                            "status": "ERROR",
                            "error": "schema_validation_failed",
                            "template": template_name,
                            "errors": dyn_errors,
                        },
                    )
                    return True
                raw_payload = merged_defaults

        tdir = tenant_dir(tenant_id, create=True)
        mdir = matter_dir(tenant_id, mid)

        spec = branding.DYNAMIC_TEMPLATES[template_name]
        stem = spec["output_stem"]
        pdf_name = f"{mid}_{stem}_{rev}.pdf"
        meta_name = typst_runner.sidecar_meta_path(pdf_name)
        build_log_name = f"{mid}_{stem}_{rev}_build_log.json"
        with contextlib.ExitStack() as stack:
            raw_payload_file = body.get("payload_file")
            resolved_payload_file: str | None = None
            if raw_payload_file is not None and str(raw_payload_file).strip():
                cand_pf = str(raw_payload_file).strip()
                examples_dir = os.path.join(branding._PROJECT_ROOT, "templates", "examples")
                try:
                    if os.path.isabs(cand_pf):
                        if branding._is_within_dir(cand_pf, examples_dir):
                            resolved_payload_file = os.path.realpath(cand_pf)
                        else:
                            resolved_payload_file = ensure_within_data_dir(cand_pf, base_dir=tdir)
                    else:
                        cand_in_examples = os.path.join(branding._PROJECT_ROOT, cand_pf.lstrip("/"))
                        if os.path.isfile(cand_in_examples) and branding._is_within_dir(cand_in_examples, examples_dir):
                            resolved_payload_file = os.path.realpath(cand_in_examples)
                        elif doc_helpers.is_s3_enabled():
                            raw_pf_bytes = doc_helpers.get_matter_bytes(mid, cand_pf, tenant_id=tenant_id)
                            if raw_pf_bytes is not None:
                                pf_stage_dir = stack.enter_context(
                                    tempfile.TemporaryDirectory(prefix="flightdeck_payload_s3_")
                                )
                                staged_pf = safe_join(pf_stage_dir, os.path.basename(cand_pf))
                                with open(staged_pf, "wb") as pfh:
                                    pfh.write(raw_pf_bytes)
                                resolved_payload_file = staged_pf
                        else:
                            resolved_payload_file = safe_join(mdir, os.path.basename(cand_pf))
                except ValueError:
                    self._send_json(400, {"status": "ERROR", "error": "invalid_payload_file"})
                    return True
                if not resolved_payload_file or not os.path.isfile(resolved_payload_file):
                    self._send_json(404, {"status": "ERROR", "error": "payload_file_not_found"})
                    return True

            compile_dir = (
                stack.enter_context(tempfile.TemporaryDirectory(prefix="flightdeck_dynamic_"))
                if doc_helpers.is_s3_enabled()
                else tdir
            )
            try:
                pdf_path = safe_join(compile_dir, pdf_name)
                meta_path = safe_join(compile_dir, meta_name)
                build_log_path = safe_join(compile_dir, build_log_name)
            except ValueError:
                self._send_json(400, {"error": "invalid_path"})
                return True

            ts_override = body.get("creation_timestamp")
            if ts_override is None or (isinstance(ts_override, str) and not ts_override.strip()):
                ts_override = body.get("build_timestamp")

            try:
                result = branding.compile_dynamic_template(
                    template_name,
                    pdf_path,
                    brand["entity"],
                    payload=raw_payload,
                    payload_file=resolved_payload_file,
                    white_label=white_label,
                    tenant_id=tenant_id,
                    tenant_slug=resolved_slug,
                    created_at=state.get("created_at"),
                    creation_timestamp=ts_override,
                    matter_id=mid,
                    meta_path=meta_path,
                    use_payload_file_input=bool(body.get("use_payload_file_input", False)),
                    build_log_path=build_log_path,
                    strict_warnings=body.get("strict_warnings"),
                )
                doc_helpers.persist_typst_artifacts(
                    mid,
                    pdf_path,
                    meta_path,
                    build_log_path,
                    tenant_id=tenant_id,
                )
            except ValueError as exc:
                self._send_json(422, {"status": "ERROR", "error": "invalid_brand", "detail": str(exc)})
                return True
            except typst_runner.TypstError as exc:
                self._send_json(500, exc.to_error_payload())
                return True
            except Exception as exc:
                self._send_json(500, {"status": "ERROR", "exit_code": 1, "error": str(exc)})
                return True

        pdf_url = (
            f"/api/stage02/file?tenant_id={urllib.parse.quote(tenant_id)}"
            f"&matter_id={urllib.parse.quote(mid)}&name={urllib.parse.quote(pdf_name)}"
        )
        self._send_json(
            200,
            {
                "status": "PASS",
                "exit_code": 0,
                "tenant_id": tenant_id,
                "template": result["template"],
                "template_name": template_name,
                "matter_id": mid,
                "revision": rev,
                "brand": result["brand"],
                "white_label": result["white_label"],
                "pdf": pdf_name,
                "pdf_file": pdf_name,
                "meta_file": meta_name,
                "pdf_bytes": result["pdf_bytes"],
                "pdf_sha256": result["pdf_sha256"],
                "compiled_at": result["compiled_at"],
                "build_timestamp": result["build_timestamp"],
                "creation_timestamp": result["creation_timestamp"],
                "warnings": result["warnings"],
                "pdf_url": pdf_url,
            },
        )
        return True

    _lifecycle_route_map = {
        "/api/stage01/discovery_brief": "discovery_brief",
        "/api/stage03m1/quote_sow": "quote_sow",
        "/api/stage04/handoff_signoff": "handoff_signoff",
    }
    if path in _lifecycle_route_map:
        if not db.require_write(self):
            return True
        body = stage_guards.strip_untrusted_bypass_keys(body)
        template_name = _lifecycle_route_map[path]

        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True

        ok_mid, req_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, req_mid)
        if not ok_access:
            return True
        if body.get("entity") is not None and not db.require_avenue_access(self, str(body.get("entity"))):
            return True
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
                try:
                    mid = validate_matter_id(state["matter_id"])
                except ValueError:
                    self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))})
                    return True
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    f"POST {path}", state, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        raw_rev = body.get("rev") if body.get("rev") is not None else state.get("revision", "v1.1")
        try:
            rev = validate_revision(raw_rev)
        except ValueError:
            self._send_json(400, {"error": "invalid_revision", "revision": str(raw_rev)})
            return True

        ok_brand, brand, white_label = _resolve_matter_brand(self, state, body, tenant_id=tenant_id)
        if not ok_brand or brand is None:
            return True

        try:
            tdir = tenant_dir(tenant_id, create=True)
        except ValueError:
            self._send_json(400, {"error": "invalid_tenant_id", "tenant_id": tenant_id})
            return True

        raw_payload_file = body.get("payload_file")
        validated_payload_file: str | None = None
        if raw_payload_file is not None and str(raw_payload_file).strip() != "":
            cand_pf = str(raw_payload_file).strip()
            project_root = branding._typst_root_dir()
            examples_dir = os.path.join(project_root, "templates", "examples")
            if not os.path.isabs(cand_pf):
                cand_pf = os.path.join(project_root, cand_pf.lstrip("/"))
            cand_real = os.path.realpath(os.path.abspath(cand_pf))
            in_examples = branding._is_within_dir(cand_real, examples_dir)
            in_data = branding._is_within_dir(cand_real, tdir)
            if not (in_examples or in_data) or not os.path.isfile(cand_real):
                self._send_json(
                    400,
                    {"error": "invalid_payload_file", "payload_file": str(raw_payload_file)},
                )
                return True
            validated_payload_file = cand_real

        spec = doc_helpers.LIFECYCLE_TEMPLATES[template_name]
        pdf_filename = f"{mid}_{spec['filename_prefix']}_{rev}.pdf"
        try:
            pdf_path = safe_join(tdir, pdf_filename)
            mdir = matter_dir(tenant_id, mid)
        except ValueError:
            self._send_json(400, {"error": "invalid_path"})
            return True

        import template_schemas

        resolved_slug = brand.get("tenant_slug") or request_tenant_slug(self, body)
        payload_overrides = body.get("payload") if isinstance(body.get("payload"), dict) else body
        merged_overrides = template_schemas.load_merged_tenant_payload(
            resolved_slug or tenant_id,
            template_name,
            payload_overrides if isinstance(payload_overrides, dict) else {},
            fallback_tenant_id=tenant_id if resolved_slug else None,
            white_label=white_label,
        )
        if template_name == "discovery_brief":
            built_payload = doc_helpers.build_discovery_brief_payload(
                state, merged_overrides, white_label=white_label
            )
        elif template_name == "quote_sow":
            built_payload = doc_helpers.build_quote_sow_payload(
                state, merged_overrides, white_label=white_label
            )
        else:
            built_payload = doc_helpers.build_handoff_signoff_payload(
                state, merged_overrides, white_label=white_label
            )

        lc_errors = template_schemas.validate_template_payload(template_name, built_payload)
        if lc_errors:
            self._send_json(
                422,
                {
                    "status": "ERROR",
                    "error": "schema_validation_failed",
                    "template": template_name,
                    "errors": lc_errors,
                },
            )
            return True

        ts_override = body.get("creation_timestamp")
        if ts_override is None or (isinstance(ts_override, str) and not ts_override.strip()):
            ts_override = body.get("build_timestamp")

        input_mode = str(
            body.get("input_mode")
            or ("payload_file" if validated_payload_file and "payload" not in body else "payload")
        )
        with contextlib.ExitStack() as stack:
            s3_mode = doc_helpers.is_s3_enabled()
            compile_pdf_path = pdf_path
            if s3_mode:
                compile_dir = stack.enter_context(tempfile.TemporaryDirectory(prefix="flightdeck_lifecycle_"))
                try:
                    compile_pdf_path = safe_join(compile_dir, pdf_filename)
                except ValueError:
                    self._send_json(400, {"error": "invalid_path"})
                    return True
            try:
                result = doc_helpers.compile_lifecycle_template(
                    template_name,
                    compile_pdf_path,
                    entity=brand["entity"],
                    white_label=white_label,
                    tenant_id=tenant_id,
                    tenant_slug=resolved_slug,
                    payload=None if (input_mode == "payload_file" and validated_payload_file) else built_payload,
                    payload_file=validated_payload_file,
                    created_at=state.get("created_at"),
                    creation_timestamp_override=ts_override,
                    matter_id=mid,
                    rev=rev,
                    copy_to_dir=None if s3_mode else mdir,
                    persist_to_storage=True,
                    input_mode=input_mode,
                    stamp_image=body.get("stamp_image"),
                    strict_warnings=body.get("strict_warnings"),
                )
            except ValueError as exc:
                self._send_json(422, {"status": "ERROR", "error": "invalid_brand", "detail": str(exc)})
                return True
            except typst_runner.TypstError as exc:
                self._send_json(500, exc.to_error_payload())
                return True
            except Exception as exc:
                self._send_json(500, {"status": "ERROR", "exit_code": 1, "error": str(exc)})
                return True

        ok_guard = True
        guard_code = 200
        guard_err: dict[str, Any] = {}
        try:
            with STATE_LOCK:
                cur = db.get_state(tenant_id, mid)
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    f"POST {path}", cur, matter_id=mid
                )
                if ok_guard:
                    updated_state = db.update_state(
                        tenant_id,
                        {
                            "matter_id": mid,
                            "event": (
                                f"Stage {spec['stage']} compiled {result['pdf_file']} "
                                f"({result['pdf_bytes']} bytes · brand={result['brand']})"
                            ),
                        },
                    )
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": mid})
            return True
        if not ok_guard:
            self._send_json(guard_code, guard_err)
            return True
        pdf_url = (
            f"/api/stage02/file?tenant_id={urllib.parse.quote(tenant_id)}"
            f"&matter_id={urllib.parse.quote(mid)}&name={urllib.parse.quote(result['pdf_file'])}"
        )
        self._send_json(
            200,
            {
                "status": "PASS",
                "exit_code": 0,
                "tenant_id": tenant_id,
                "template": result["template"],
                "stage": result["stage"],
                "brand": result["brand"],
                "white_label": result["white_label"],
                "pdf_file": result["pdf_file"],
                "meta_file": result["meta_file"],
                "pdf_bytes": result["pdf_bytes"],
                "pdf_sha256": result["pdf_sha256"],
                "compiled_at": result["compiled_at"],
                "build_timestamp": result["build_timestamp"],
                "creation_timestamp": result["creation_timestamp"],
                "warnings": result["warnings"],
                "pdf_url": pdf_url,
                "state": updated_state,
            },
        )
        return True

    return False
