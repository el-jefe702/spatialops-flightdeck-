#!/usr/bin/env python3
"""
Commercial Print Pack template registry, sanitization, and deterministic Typst
0.15.1 compilation helpers (single + batch) for SpatialOps FlightDeck.
"""
from __future__ import annotations

import contextlib
import copy
import datetime as dt
import json
import os
import tempfile
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

import branding
import db
import doc_helpers
try:
    from request_helpers import (
        is_white_label_locked,
        resolve_brand_tenant_scope,
        resolve_effective_white_label,
    )
    import stage_guards
    import template_catalog as _template_catalog
    import typst_runner
except ImportError:  # pragma: no cover - package-style import fallback
    from backend.request_helpers import (  # type: ignore[no-redef]
        is_white_label_locked,
        resolve_brand_tenant_scope,
        resolve_effective_white_label,
    )
    from backend import stage_guards  # type: ignore[no-redef]
    from backend import template_catalog as _template_catalog  # type: ignore[no-redef]
    from backend import typst_runner  # type: ignore[no-redef]
from doc_helpers import (
    ensure_within_data_dir,
    is_s3_enabled,
    matter_dir,
    persist_typst_artifacts,
    safe_join,
    safe_slug,
    strip_forbidden_markers,
    tenant_dir,
    typst_escape,
    validate_matter_id,
)

_ORIG_IS_S3_ENABLED = is_s3_enabled
_ORIG_PERSIST_TYPST_ARTIFACTS = persist_typst_artifacts


def _is_s3_enabled() -> bool:
    if is_s3_enabled is not _ORIG_IS_S3_ENABLED:
        return bool(is_s3_enabled())
    return bool(doc_helpers.is_s3_enabled())


def _persist_typst_artifacts(
    matter_id: str,
    pdf_path: str,
    meta_path: str | None = None,
    build_log_path: str | None = None,
    *,
    tenant_id: str | None = None,
    cleanup_in_s3: bool = True,
) -> dict[str, Any]:
    if persist_typst_artifacts is not _ORIG_PERSIST_TYPST_ARTIFACTS:
        return persist_typst_artifacts(
            matter_id,
            pdf_path,
            meta_path,
            build_log_path,
            tenant_id=tenant_id,
            cleanup_in_s3=cleanup_in_s3,
        )
    return doc_helpers.persist_typst_artifacts(
        matter_id,
        pdf_path,
        meta_path,
        build_log_path,
        tenant_id=tenant_id,
        cleanup_in_s3=cleanup_in_s3,
    )

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(os.path.dirname(_SCRIPT_DIR)))

VALID_OUTPUT_MODES = _template_catalog.VALID_OUTPUT_MODES
VALID_PAGE_SIZES = _template_catalog.VALID_PAGE_SIZES
VALID_CARD_MODES = _template_catalog.VALID_CARD_MODES

PRINT_PACK_TEMPLATES: dict[str, dict[str, Any]] = _template_catalog.build_print_pack_templates()

_TEMPLATE_ALIASES: dict[str, str] = _template_catalog.build_print_pack_aliases()


def list_print_pack_templates() -> list[dict[str, Any]]:
    """Return metadata for all registered Commercial Print Pack templates."""
    return [copy.deepcopy(spec) for spec in PRINT_PACK_TEMPLATES.values()]


def resolve_template_entry(template_key: str) -> dict[str, Any]:
    """Resolve a template key or filename to its registry metadata (fail-closed)."""
    raw = str(template_key or "").strip().lower()
    if raw.startswith("templates/"):
        raw = raw[len("templates/"):]
    canonical = _TEMPLATE_ALIASES.get(raw)
    if canonical is None:
        raise ValueError(
            f"Unknown print-pack template {template_key!r}; expected one of: {', '.join(PRINT_PACK_TEMPLATES)}"
        )
    return copy.deepcopy(PRINT_PACK_TEMPLATES[canonical])


def _sanitize_value(value: Any, *, white_label: bool, escape_typst: bool) -> Any:
    if isinstance(value, str):
        cleaned = strip_forbidden_markers(value)
        if white_label:
            cleaned = branding.scrub_parent_brands(cleaned)
        if escape_typst:
            cleaned = typst_escape(cleaned)
        return cleaned
    if isinstance(value, list):
        return [_sanitize_value(item, white_label=white_label, escape_typst=escape_typst) for item in value]
    if isinstance(value, dict):
        return {
            str(k): _sanitize_value(v, white_label=white_label, escape_typst=escape_typst)
            for k, v in value.items()
        }
    return value


def sanitize_print_pack_payload(
    payload: dict[str, Any] | None,
    *,
    white_label: bool = False,
    escape_typst: bool = False,
) -> dict[str, Any]:
    """Recursively sanitize a print-pack JSON payload for safe compilation.

    - Strips forbidden markers (TODO, PLACEHOLDER, /content/drive/).
    - Strips inline ``brand`` overrides so brand identity, colors, fonts, and
      logos remain strictly server-authoritative via ``sys.inputs``.
    - When white_label=True, scrubs parent brand marks (SpatialOps, SLCreations,
      Defiant Fungi) from all string values and forces payload['white_label'] = True.
    - When escape_typst=True, escapes Typst markup characters via doc_helpers.typst_escape.
    """
    raw = {k: v for k, v in payload.items() if k != "brand"} if isinstance(payload, dict) else {}
    sanitized = _sanitize_value(raw, white_label=white_label, escape_typst=escape_typst)
    if not isinstance(sanitized, dict):
        sanitized = {}
    sanitized.pop("brand", None)
    if white_label:
        sanitized["white_label"] = True
    return sanitized


def escape_typst_payload(payload: dict[str, Any] | None, *, white_label: bool = False) -> dict[str, Any]:
    """Sanitize and Typst-escape all string fields using doc_helpers.typst_escape."""
    return sanitize_print_pack_payload(payload, white_label=white_label, escape_typst=True)


def compile_print_pack(
    template_key: str,
    payload: dict[str, Any] | None,
    output_pdf: str,
    *,
    entity: str = "SpatialOps",
    brand_override: str | None = None,
    white_label: bool = False,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    matter_id: str | None = None,
    output_mode: str | None = None,
    page_size: str | None = None,
    creation_timestamp: Any | None = None,
    created_at: Any | None = None,
    typst_bin: str = "typst",
    project_root: str | None = None,
    build_log_path: str | None = None,
    strict_warnings: bool | None = None,
    meta_path: str | None = None,
    persist_to_storage: bool = False,
    resolved_brand: tuple[dict[str, str], bool] | None = None,
    payload_already_merged: bool = False,
) -> dict[str, Any]:
    """Deterministically compile a Commercial Print Pack template to PDF + .meta.json sidecar."""
    entry = resolve_template_entry(template_key)
    root_dir = os.path.abspath(project_root or _PROJECT_ROOT)
    template_src = os.path.join(root_dir, entry["template_file"])
    if not os.path.isfile(template_src):
        raise FileNotFoundError(f"Print-pack template not found: {template_src}")

    raw_payload = dict(payload) if isinstance(payload, dict) else {}
    raw_payload.pop("brand", None)
    req_white_label = bool(white_label) or bool(raw_payload.get("white_label", False))
    if resolved_brand is not None:
        brand, resolved_wl = resolved_brand
        effective_wl = bool(resolved_wl) or req_white_label
    else:
        brand, effective_wl = branding.resolve_matter_brand(
            entity,
            brand_override=brand_override,
            white_label=req_white_label,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
        )
    effective_slug = brand.get("tenant_slug") or tenant_slug

    if payload_already_merged:
        merged_payload = raw_payload
    else:
        merged_payload = doc_helpers.resolve_unified_template_payload(
            effective_slug or tenant_id,
            f"print_pack_{entry['key']}",
            raw_payload,
            fallback_tenant_id=tenant_id if effective_slug else None,
            white_label=effective_wl,
        )
    sanitized = sanitize_print_pack_payload(merged_payload, white_label=effective_wl, escape_typst=False)

    eff_mode = str(output_mode or sanitized.get("output_mode") or "digital").strip().lower()
    if eff_mode not in VALID_OUTPUT_MODES:
        raise ValueError(f"Invalid output_mode {eff_mode!r}; expected one of {VALID_OUTPUT_MODES}")
    sanitized["output_mode"] = eff_mode

    eff_size = str(page_size or sanitized.get("page_size") or "us-letter").strip().lower()
    if eff_size not in VALID_PAGE_SIZES:
        raise ValueError(f"Invalid page_size {eff_size!r}; expected one of {VALID_PAGE_SIZES}")
    sanitized["page_size"] = eff_size

    if entry["key"] == "cards" and "card_mode" in sanitized:
        cm = str(sanitized["card_mode"]).strip().lower()
        if cm not in VALID_CARD_MODES:
            raise ValueError(f"Invalid card_mode {cm!r}; expected one of {VALID_CARD_MODES}")
        sanitized["card_mode"] = cm

    build_ts_iso, build_ts_epoch = branding.resolve_build_timestamp(
        created_at,
        override=creation_timestamp,
    )

    out_pdf_abs = os.path.abspath(output_pdf)
    out_meta_abs = (
        os.path.abspath(meta_path)
        if meta_path
        else typst_runner.sidecar_meta_path(out_pdf_abs)
    )
    default_build_log = (
        out_pdf_abs[:-4] + "_build_log.json"
        if out_pdf_abs.lower().endswith(".pdf")
        else out_pdf_abs + "_build_log.json"
    )
    out_build_log_abs = os.path.abspath(build_log_path or default_build_log)
    helper_template = os.path.join(root_dir, "templates", "print_pack_helpers.typ")

    s3_matter_mode = bool(persist_to_storage and matter_id and _is_s3_enabled())
    with contextlib.ExitStack() as stack:
        if s3_matter_mode:
            s3_tmp_dir = stack.enter_context(tempfile.TemporaryDirectory(prefix="flightdeck_printpack_s3_"))
            compile_pdf_abs = os.path.join(s3_tmp_dir, os.path.basename(out_pdf_abs))
            compile_meta_abs = os.path.join(s3_tmp_dir, os.path.basename(out_meta_abs))
            compile_build_log_abs = os.path.join(s3_tmp_dir, os.path.basename(out_build_log_abs))
        else:
            os.makedirs(os.path.dirname(out_pdf_abs), exist_ok=True)
            compile_pdf_abs = out_pdf_abs
            compile_meta_abs = out_meta_abs
            compile_build_log_abs = out_build_log_abs

        payload_tmp_dir = stack.enter_context(tempfile.TemporaryDirectory(prefix="flightdeck_printpack_"))
        payload_path = os.path.join(payload_tmp_dir, "payload.json")
        with open(payload_path, "w", encoding="utf-8") as pf:
            json.dump(sanitized, pf, ensure_ascii=False, indent=2, sort_keys=True)

        compile_res = typst_runner.compile_typst(
            template_src,
            compile_pdf_abs,
            brand["entity"],
            white_label=effective_wl,
            build_log_path=compile_build_log_abs,
            strict_warnings=strict_warnings,
            creation_timestamp=build_ts_epoch,
            binary=typst_bin,
            assets={"/payload.json": payload_path},
            tenant_id=tenant_id,
            tenant_slug=effective_slug,
            extra_inputs={"payload_file": "/payload.json"},
            extra_templates=[helper_template],
        )

        warnings = list(compile_res.warnings)
        pdf_bytes = compile_res.pdf_bytes
        pdf_sha256 = compile_res.pdf_sha256
        compiled_at = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        pdf_name = os.path.basename(compile_pdf_abs)

        meta_payload = typst_runner.build_sidecar_metadata(
            compile_pdf_abs,
            pdf_bytes=pdf_bytes,
            pdf_sha256=pdf_sha256,
            typst_version=compile_res.typst_version,
            brand=brand["entity"],
            white_label=effective_wl,
            tenant_id=tenant_id,
            matter_id=matter_id,
            compiled_at=compiled_at,
            build_timestamp=build_ts_iso,
            creation_timestamp=build_ts_epoch,
            extra={
                "template": entry["template_file"],
                "template_key": entry["key"],
                "output_mode": eff_mode,
                "page_size": eff_size,
                "warnings": warnings,
            },
        )
        typst_runner.write_sidecar_metadata(compile_meta_abs, meta_payload)

        if persist_to_storage and matter_id:
            if s3_matter_mode or doc_helpers.matches_matter_root_file(pdf_name, matter_id):
                _persist_typst_artifacts(
                    matter_id,
                    compile_pdf_abs,
                    compile_meta_abs,
                    compile_build_log_abs,
                    tenant_id=tenant_id,
                    cleanup_in_s3=True,
                )

    return {
        "status": "PASS",
        "exit_code": 0,
        "template_key": entry["key"],
        "template": entry["template_file"],
        "typst_version": compile_res.typst_version,
        "output_mode": eff_mode,
        "page_size": eff_size,
        "brand": brand["entity"],
        "white_label": effective_wl,
        "pdf_path": out_pdf_abs,
        "pdf_file": pdf_name,
        "meta_path": out_meta_abs,
        "meta_file": os.path.basename(out_meta_abs),
        "build_log": os.path.basename(out_build_log_abs),
        "build_log_path": out_build_log_abs,
        "pdf_bytes": pdf_bytes,
        "pdf_sha256": pdf_sha256,
        "compiled_at": compiled_at,
        "creation_timestamp": build_ts_epoch,
        "warnings": warnings,
    }


_ORIG_COMPILE_PRINT_PACK = compile_print_pack


def _default_batch_max_workers() -> int:
    """Return a safe bounded default worker count for concurrent batch compiles."""
    return min(4, os.cpu_count() or 1)


def compile_print_pack_batch(
    items: list[dict[str, Any]],
    output_dir: str,
    *,
    entity: str = "SpatialOps",
    brand_override: str | None = None,
    white_label: bool = False,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    matter_id: str | None = None,
    creation_timestamp: Any | None = None,
    created_at: Any | None = None,
    typst_bin: str = "typst",
    project_root: str | None = None,
    strict_warnings: bool | None = None,
    persist_to_storage: bool = False,
    resolved_brands: list[tuple[dict[str, str], bool] | None] | None = None,
    payload_already_merged: bool = False,
    max_workers: int | None = None,
) -> dict[str, Any]:
    """Compile a batch of Commercial Print Pack templates into output_dir."""
    if not isinstance(items, list) or not items:
        raise ValueError("Batch items must be a non-empty list")

    s3_mode = bool(persist_to_storage and _is_s3_enabled())
    caller_tenant_id = db.get_current_tenant_id()

    # Validate all batch items upfront before launching any compile workers.
    prepared: list[dict[str, Any]] = []
    dirs_to_create: list[str] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"Batch item {idx} must be a JSON object")
        t_key = str(item.get("template") or item.get("template_key") or "").strip()
        entry = resolve_template_entry(t_key)
        raw_item_payload = item.get("payload")
        item_payload: dict[str, Any] = raw_item_payload if isinstance(raw_item_payload, dict) else {}
        item_mode = str(item.get("output_mode") or item_payload.get("output_mode") or "digital").strip().lower()
        if item_mode not in VALID_OUTPUT_MODES:
            raise ValueError(f"Invalid output_mode {item_mode!r}; expected one of {VALID_OUTPUT_MODES}")
        item_size = str(item.get("page_size") or item_payload.get("page_size") or "us-letter").strip().lower()
        if item_size not in VALID_PAGE_SIZES:
            raise ValueError(f"Invalid page_size {item_size!r}; expected one of {VALID_PAGE_SIZES}")
        if entry["key"] == "cards" and "card_mode" in item_payload:
            cm = str(item_payload["card_mode"]).strip().lower()
            if cm not in VALID_CARD_MODES:
                raise ValueError(f"Invalid card_mode {cm!r}; expected one of {VALID_CARD_MODES}")
        item_wl = bool(item.get("white_label", white_label))
        item_tenant_id = item.get("tenant_id") or tenant_id
        slug = safe_slug(str(item.get("filename_prefix") or f"print_pack_{entry['key']}_{item_mode}_{idx + 1}"))

        effective_mid = matter_id if matter_id is not None else item.get("matter_id")
        if effective_mid is not None and (
            not isinstance(effective_mid, str) or effective_mid.strip() != ""
        ):
            effective_mid = validate_matter_id(effective_mid)
        else:
            effective_mid = None

        if effective_mid and item_tenant_id and not s3_mode:
            item_out_dir = matter_dir(str(item_tenant_id), effective_mid)
        else:
            item_out_dir = output_dir
            if not (effective_mid and s3_mode):
                dirs_to_create.append(item_out_dir)
        out_pdf = safe_join(item_out_dir, f"{slug}.pdf")

        item_created_at = item.get("created_at") if item.get("created_at") is not None else created_at
        item_resolved_brand = (
            resolved_brands[idx]
            if resolved_brands is not None and idx < len(resolved_brands)
            else None
        )
        scope_tenant_id = str(item_tenant_id).strip() if item_tenant_id else caller_tenant_id
        prepared.append(
            {
                "template_key": entry["key"],
                "item_payload": item_payload,
                "out_pdf": out_pdf,
                "entity": str(item.get("entity") or entity),
                "brand_override": item.get("brand_override", brand_override),
                "white_label": item_wl,
                "output_mode": item_mode,
                "page_size": item_size,
                "creation_timestamp": item.get("creation_timestamp", creation_timestamp),
                "created_at": item_created_at,
                "tenant_id": item_tenant_id,
                "tenant_slug": item.get("tenant_slug") or tenant_slug,
                "matter_id": effective_mid,
                "strict_warnings": item.get("strict_warnings", strict_warnings),
                "resolved_brand": item_resolved_brand,
                "scope_tenant_id": scope_tenant_id,
            }
        )

    for target_dir in dict.fromkeys(dirs_to_create):
        os.makedirs(target_dir, exist_ok=True)

    def _compile_one(spec: dict[str, Any]) -> dict[str, Any]:
        with db.tenant_scope(spec["scope_tenant_id"]):
            return compile_print_pack(
                spec["template_key"],
                spec["item_payload"],
                spec["out_pdf"],
                entity=spec["entity"],
                brand_override=spec["brand_override"],
                white_label=spec["white_label"],
                output_mode=spec["output_mode"],
                page_size=spec["page_size"],
                creation_timestamp=spec["creation_timestamp"],
                created_at=spec["created_at"],
                typst_bin=typst_bin,
                project_root=project_root,
                tenant_id=spec["tenant_id"],
                tenant_slug=spec["tenant_slug"],
                matter_id=spec["matter_id"],
                strict_warnings=spec["strict_warnings"],
                persist_to_storage=persist_to_storage,
                resolved_brand=spec["resolved_brand"],
                payload_already_merged=payload_already_merged,
            )

    requested_workers = (
        max(1, int(max_workers))
        if max_workers is not None
        else _default_batch_max_workers()
    )
    worker_count = min(len(prepared), requested_workers)

    if worker_count <= 1:
        results = [_compile_one(spec) for spec in prepared]
    else:
        with ThreadPoolExecutor(
            max_workers=worker_count,
            thread_name_prefix="fd-printpack",
        ) as executor:
            futures: list[Future[dict[str, Any]]] = [
                executor.submit(_compile_one, spec) for spec in prepared
            ]
            results = [fut.result() for fut in futures]

    return {
        "status": "PASS",
        "count": len(results),
        "items": results,
    }


def handle_get_print_pack(handler: Any, path: str, send_body: bool = True) -> bool:
    """Handle GET /api/print-pack/templates."""
    if path == "/api/print-pack/templates":
        handler._send_json(
            200,
            {
                "status": "ok",
                "templates": list_print_pack_templates(),
                "output_modes": list(VALID_OUTPUT_MODES),
                "page_sizes": list(VALID_PAGE_SIZES),
                "card_modes": list(VALID_CARD_MODES),
            },
            send_body=send_body,
        )
        return True
    return False


def _redact_http_item(item: dict[str, Any]) -> dict[str, Any]:
    """Strip absolute server filesystem paths from a single print-pack HTTP response object."""
    redacted = dict(item)
    redacted.pop("pdf_path", None)
    redacted.pop("meta_path", None)
    redacted.pop("build_log_path", None)
    return redacted


def _redact_http_result(result: dict[str, Any]) -> dict[str, Any]:
    """Strip absolute server filesystem paths from compile or batch HTTP response payloads."""
    redacted = _redact_http_item(result)
    items = redacted.get("items")
    if isinstance(items, list):
        redacted["items"] = [
            _redact_http_item(item) if isinstance(item, dict) else item for item in items
        ]
    return redacted


class _PrintPackOutputTarget(tuple):
    """5-tuple (output_dir, entity, created_at, tenant_id, tenant_slug) carrying resolved matter_id."""

    matter_id: str | None
    matter_state: dict[str, Any] | None
    item_brand_scopes: dict[int, str | None] | None

    def __new__(
        cls,
        output_dir: str,
        entity: str,
        created_at: str | None,
        tenant_id: str | None,
        tenant_slug: str | None,
        *,
        matter_id: str | None = None,
        matter_state: dict[str, Any] | None = None,
        item_brand_scopes: dict[int, str | None] | None = None,
    ) -> _PrintPackOutputTarget:
        obj = super().__new__(cls, (output_dir, entity, created_at, tenant_id, tenant_slug))
        obj.matter_id = matter_id
        obj.matter_state = matter_state
        obj.item_brand_scopes = item_brand_scopes
        return obj


def _resolve_output_target(
    handler: Any, body: dict[str, Any], *, route_key: str | None = None
) -> _PrintPackOutputTarget | None:
    """Resolve (output_dir, entity, created_at, tenant_id, tenant_slug) with resolved matter_id attribute.

    Returns None when an authorization/not-found/stage-guard response has already been sent to the handler.
    """
    tenant_id = db.resolve_request_tenant_id(handler, body=body)
    ok_scope, scoped_slug, _brand_tid = resolve_brand_tenant_scope(handler, body)
    if not ok_scope:
        return None
    tenant_slug = str(db.validate_tenant_slug(scoped_slug)) if scoped_slug else None

    is_wl = resolve_effective_white_label(
        handler,
        tenant_id=tenant_id,
        tenant_slug=tenant_slug,
        requested_white_label=body.get("white_label"),
        default_white_label=False,
    )
    default_entity = "it_whitelabel" if is_wl else "SpatialOps"

    raw_mid = body.get("matter_id")
    if raw_mid is not None and str(raw_mid).strip() != "":
        mid = validate_matter_id(raw_mid)
        ok_access, scoped_mid = db.check_matter_access(handler, mid)
        if not ok_access:
            return None
        resolved_mid = scoped_mid or mid
        guard_result: tuple[bool, int, dict[str, Any] | None] | None = None
        with db.STATE_LOCK:
            state = db.get_state(tenant_id, resolved_mid)
            if route_key:
                guard_result = stage_guards.check_route_preconditions(
                    route_key, state, matter_id=resolved_mid
                )
        entity = str(body.get("entity") or state.get("entity") or default_entity)
        if not db.require_avenue_access(handler, entity):
            return None
        if guard_result is not None:
            ok_guard, guard_code, guard_err = guard_result
            if not ok_guard:
                handler._send_json(guard_code, guard_err)
                return None
        out_dir = (
            safe_join(tenant_dir(tenant_id, create=False), safe_slug(resolved_mid))
            if _is_s3_enabled()
            else matter_dir(tenant_id, resolved_mid)
        )
        return _PrintPackOutputTarget(
            out_dir,
            entity,
            state.get("created_at"),
            tenant_id,
            tenant_slug,
            matter_id=resolved_mid,
            matter_state=state,
        )

    entity = str(body.get("entity") or default_entity)
    if not db.require_avenue_access(handler, entity):
        return None
    item_brand_scopes: dict[int, str | None] | None = None
    if route_key == "POST /api/print-pack/batch" and isinstance(body.get("items"), list):
        item_brand_scopes = {}
        for item_idx, item in enumerate(body["items"]):
            if isinstance(item, dict):
                ok_item_scope, item_slug, _ = resolve_brand_tenant_scope(handler, item)
                if not ok_item_scope:
                    return None
                item_brand_scopes[item_idx] = item_slug
    tdir = tenant_dir(tenant_id, create=True)
    out_dir = ensure_within_data_dir(safe_join(tdir, "print_pack"), base_dir=tdir)
    os.makedirs(out_dir, exist_ok=True)
    return _PrintPackOutputTarget(
        out_dir,
        entity,
        None,
        tenant_id,
        tenant_slug,
        matter_id=None,
        item_brand_scopes=item_brand_scopes,
    )


def handle_post_print_pack(handler: Any, path: str, body: dict[str, Any]) -> bool:
    """Handle POST /api/print-pack/compile and POST /api/print-pack/batch."""
    if path not in ("/api/print-pack/compile", "/api/print-pack/batch"):
        return False

    if not db.require_write(handler):
        return True

    body = stage_guards.strip_untrusted_bypass_keys(body)

    try:
        target = _resolve_output_target(handler, body, route_key=f"POST {path}")
    except LookupError:
        req_mid = str(body.get("matter_id") or "").strip() or None
        handler._send_json(404, {"status": "ERROR", "error": "matter_not_found", "matter_id": req_mid})
        return True
    except ValueError as exc:
        handler._send_json(400, {"status": "ERROR", "error": str(exc)})
        return True

    if target is None:
        return True
    out_dir, entity, created_at, tenant_id, tenant_slug = target
    resolved_matter_id = getattr(target, "matter_id", None)

    brand_override = body.get("brand_override")
    white_label = resolve_effective_white_label(
        handler,
        tenant_id=tenant_id,
        tenant_slug=tenant_slug,
        entity=entity,
        requested_white_label=body.get("white_label"),
        default_white_label=False,
    )
    creation_ts = body.get("creation_timestamp")
    strict_warnings_opt = body.get("strict_warnings")

    if path == "/api/print-pack/compile":
        import template_schemas

        t_key = str(body.get("template") or body.get("template_key") or "").strip()
        raw_payload = body.get("payload")
        payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
        output_mode = body.get("output_mode")
        page_size = body.get("page_size")
        try:
            entry = resolve_template_entry(t_key)
            canonical_name = f"print_pack_{entry['key']}"
            req_white_label = bool(white_label) or bool(payload.get("white_label", False))
            resolved_brand: tuple[dict[str, str], bool] | None = None
            effective_slug = tenant_slug
            effective_wl = req_white_label
            if compile_print_pack is _ORIG_COMPILE_PRINT_PACK:
                resolved_brand = branding.resolve_matter_brand(
                    entity,
                    brand_override=brand_override,
                    white_label=req_white_label,
                    tenant_id=tenant_id,
                    tenant_slug=tenant_slug,
                )
                effective_slug = resolved_brand[0].get("tenant_slug") or tenant_slug
                effective_wl = resolved_brand[1]
            merged_payload = template_schemas.load_merged_tenant_payload(
                effective_slug or tenant_id,
                canonical_name,
                payload,
                fallback_tenant_id=tenant_id if effective_slug else None,
                white_label=effective_wl,
            )
            schema_errors = template_schemas.validate_template_payload(canonical_name, merged_payload)
            if schema_errors:
                handler._send_json(
                    422,
                    {
                        "status": "ERROR",
                        "error": "schema_validation_failed",
                        "template": canonical_name,
                        "errors": schema_errors,
                    },
                )
                return True
            eff_mode = str(output_mode or merged_payload.get("output_mode") or "digital").strip().lower()
            prefix = safe_slug(str(body.get("filename_prefix") or f"print_pack_{entry['key']}_{eff_mode}"))
            with contextlib.ExitStack() as stack:
                compile_dir = (
                    stack.enter_context(tempfile.TemporaryDirectory(prefix="flightdeck_printpack_http_"))
                    if (resolved_matter_id and _is_s3_enabled())
                    else out_dir
                )
                out_pdf = safe_join(compile_dir, f"{prefix}.pdf")
                result = compile_print_pack(
                    entry["key"],
                    merged_payload,
                    out_pdf,
                    entity=entity,
                    brand_override=brand_override,
                    white_label=effective_wl,
                    tenant_id=tenant_id,
                    tenant_slug=effective_slug,
                    matter_id=resolved_matter_id,
                    output_mode=output_mode,
                    page_size=page_size,
                    creation_timestamp=creation_ts,
                    created_at=created_at,
                    strict_warnings=strict_warnings_opt,
                    persist_to_storage=True,
                    resolved_brand=resolved_brand,
                    payload_already_merged=True,
                )
        except LookupError as exc:
            handler._send_json(404, {"status": "ERROR", "error": "tenant_not_found", "detail": str(exc)})
            return True
        except ValueError as exc:
            handler._send_json(422, {"status": "ERROR", "error": str(exc)})
            return True
        except typst_runner.TypstError as exc:
            handler._send_json(500, exc.to_error_payload())
            return True
        except Exception as exc:
            handler._send_json(500, {"status": "ERROR", "error": str(exc)})
            return True

        handler._send_json(200, _redact_http_result(result))
        return True

    # POST /api/print-pack/batch
    import template_schemas

    items = body.get("items")
    sanitized_items: list[Any] = []
    resolved_brands: list[tuple[dict[str, str], bool] | None] = []
    if isinstance(items, list):
        wl_locked = is_white_label_locked(
            handler,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            entity=entity,
        )
        cached_item_scopes = getattr(target, "item_brand_scopes", None)
        matter_cache: dict[tuple[str | None, str], tuple[str, dict[str, Any]]] = {}
        target_matter_state = getattr(target, "matter_state", None)
        if resolved_matter_id and isinstance(target_matter_state, dict):
            matter_cache[(tenant_id, resolved_matter_id)] = (resolved_matter_id, target_matter_state)
        brand_cache: dict[
            tuple[str, str | None, bool, str | None, str | None], tuple[dict[str, str], bool]
        ] = {}
        defaults_cache: dict[tuple[str | None, str, str | None, bool], dict[str, Any]] = {}
        can_preresolve_brand = compile_print_pack is _ORIG_COMPILE_PRINT_PACK

        for item_index, item in enumerate(items):
            if not isinstance(item, dict):
                handler._send_json(
                    422,
                    {"status": "ERROR", "error": f"Batch item {item_index} must be a JSON object"},
                )
                return True
            if cached_item_scopes is not None and item_index in cached_item_scopes:
                item_slug = cached_item_scopes[item_index]
            else:
                ok_item_scope, item_slug, _ = resolve_brand_tenant_scope(handler, item)
                if not ok_item_scope:
                    return True
            item_entity = item.get("entity")
            if item_entity is not None and str(item_entity).strip() != "":
                if not db.require_avenue_access(handler, str(item_entity)):
                    return True
            item_copy = dict(item)
            item_resolved_entity = str(item_entity or entity)
            raw_item_mid = item.get("matter_id")
            if raw_item_mid is not None and (
                not isinstance(raw_item_mid, str) or raw_item_mid.strip() != ""
            ):
                try:
                    item_mid = validate_matter_id(raw_item_mid)
                except ValueError as exc:
                    handler._send_json(400, {"status": "ERROR", "error": str(exc)})
                    return True
                cached_matter = matter_cache.get((tenant_id, item_mid))
                if cached_matter is not None:
                    item_resolved_mid, item_state = cached_matter
                    item_matter_entity = str(item_entity or item_state.get("entity") or entity)
                    if not db.require_avenue_access(handler, item_matter_entity):
                        return True
                else:
                    ok_matter_access, scoped_mid = db.check_matter_access(handler, item_mid)
                    if not ok_matter_access:
                        return True
                    item_resolved_mid = scoped_mid or item_mid
                    cached_scoped = matter_cache.get((tenant_id, item_resolved_mid))
                    if cached_scoped is not None:
                        item_resolved_mid, item_state = cached_scoped
                        matter_cache[(tenant_id, item_mid)] = cached_scoped
                        item_matter_entity = str(item_entity or item_state.get("entity") or entity)
                        if not db.require_avenue_access(handler, item_matter_entity):
                            return True
                    else:
                        try:
                            with db.STATE_LOCK:
                                item_state = db.get_state(tenant_id, item_resolved_mid)
                                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                                    "POST /api/print-pack/batch", item_state, matter_id=item_resolved_mid
                                )
                        except LookupError:
                            handler._send_json(
                                404,
                                {
                                    "status": "ERROR",
                                    "error": "matter_not_found",
                                    "matter_id": item_resolved_mid,
                                },
                            )
                            return True
                        item_matter_entity = str(item_entity or item_state.get("entity") or entity)
                        if not db.require_avenue_access(handler, item_matter_entity):
                            return True
                        if not ok_guard:
                            handler._send_json(guard_code, guard_err)
                            return True
                        entry_cached = (item_resolved_mid, item_state)
                        matter_cache[(tenant_id, item_resolved_mid)] = entry_cached
                        matter_cache[(tenant_id, item_mid)] = entry_cached
                item_resolved_entity = item_matter_entity
                item_copy["matter_id"] = item_resolved_mid
                if item_entity is None or str(item_entity).strip() == "":
                    item_copy["entity"] = item_matter_entity
                if item_state.get("created_at") is not None:
                    item_copy["created_at"] = item_state.get("created_at")
            elif "matter_id" in item_copy:
                item_copy["matter_id"] = None

            item_t_key = str(item_copy.get("template") or item_copy.get("template_key") or "").strip()
            raw_item_payload = item_copy.get("payload")
            item_raw_payload: dict[str, Any] = raw_item_payload if isinstance(raw_item_payload, dict) else {}
            item_effective_slug = item_slug or tenant_slug
            item_wl_locked = wl_locked or is_white_label_locked(
                handler,
                tenant_id=tenant_id,
                tenant_slug=item_effective_slug,
                entity=item_resolved_entity,
            )
            try:
                item_entry = resolve_template_entry(item_t_key)
                item_canonical_name = f"print_pack_{item_entry['key']}"
                if item_wl_locked:
                    item_white_label = True
                else:
                    item_white_label = resolve_effective_white_label(
                        handler,
                        tenant_id=tenant_id,
                        tenant_slug=item_effective_slug,
                        entity=item_resolved_entity,
                        requested_white_label=(
                            item_copy.get("white_label")
                            if item_copy.get("white_label") is not None
                            else item_raw_payload.get("white_label")
                        ),
                        default_white_label=white_label,
                    )
                item_req_wl = bool(item_white_label) or bool(item_raw_payload.get("white_label", False))
                item_brand_override = item_copy.get("brand_override", brand_override)
                item_resolved_brand: tuple[dict[str, str], bool] | None = None
                item_brand_slug = item_effective_slug
                item_effective_wl = item_req_wl
                if can_preresolve_brand:
                    if isinstance(item_brand_override, (str, type(None))):
                        bkey = (
                            item_resolved_entity,
                            item_brand_override,
                            item_req_wl,
                            tenant_id,
                            item_effective_slug,
                        )
                        if bkey not in brand_cache:
                            brand_cache[bkey] = branding.resolve_matter_brand(
                                item_resolved_entity,
                                brand_override=item_brand_override,
                                white_label=item_req_wl,
                                tenant_id=tenant_id,
                                tenant_slug=item_effective_slug,
                            )
                        item_resolved_brand = brand_cache[bkey]
                    else:
                        item_resolved_brand = branding.resolve_matter_brand(
                            item_resolved_entity,
                            brand_override=item_brand_override,
                            white_label=item_req_wl,
                            tenant_id=tenant_id,
                            tenant_slug=item_effective_slug,
                        )
                    item_brand_slug = item_resolved_brand[0].get("tenant_slug") or item_effective_slug
                    item_effective_wl = item_resolved_brand[1]

                primary_tid = item_brand_slug or tenant_id
                fallback_tid = tenant_id if item_brand_slug else None
                dkey = (primary_tid, item_canonical_name, fallback_tid, item_effective_wl)
                if dkey not in defaults_cache:
                    defaults_cache[dkey] = template_schemas.load_merged_tenant_payload(
                        primary_tid,
                        item_canonical_name,
                        {},
                        fallback_tenant_id=fallback_tid,
                        white_label=item_effective_wl,
                    )
                item_base_defaults = defaults_cache[dkey]
                item_merged_payload = (
                    template_schemas.deep_merge_payload(item_base_defaults, item_raw_payload)
                    if item_raw_payload
                    else copy.deepcopy(item_base_defaults)
                )
            except LookupError as exc:
                handler._send_json(404, {"status": "ERROR", "error": "tenant_not_found", "detail": str(exc)})
                return True
            except ValueError as exc:
                handler._send_json(422, {"status": "ERROR", "error": str(exc)})
                return True

            item_schema_errors = template_schemas.validate_template_payload(
                item_canonical_name, item_merged_payload
            )
            if item_schema_errors:
                handler._send_json(
                    422,
                    {
                        "status": "ERROR",
                        "error": "schema_validation_failed",
                        "template": item_canonical_name,
                        "item_index": item_index,
                        "errors": item_schema_errors,
                    },
                )
                return True

            item_copy["template"] = item_entry["key"]
            item_copy["payload"] = item_merged_payload
            if item_slug is not None:
                item_copy["tenant_slug"] = item_slug
            if item_wl_locked:
                item_copy["white_label"] = True
            sanitized_items.append(item_copy)
            resolved_brands.append(item_resolved_brand)
    try:
        with contextlib.ExitStack() as stack:
            batch_out_dir = (
                stack.enter_context(tempfile.TemporaryDirectory(prefix="flightdeck_printpack_batch_"))
                if (resolved_matter_id and _is_s3_enabled())
                else out_dir
            )
            result = compile_print_pack_batch(
                sanitized_items,
                batch_out_dir,
                entity=entity,
                brand_override=brand_override,
                white_label=white_label,
                tenant_id=tenant_id,
                tenant_slug=tenant_slug,
                matter_id=resolved_matter_id,
                creation_timestamp=creation_ts,
                created_at=created_at,
                strict_warnings=strict_warnings_opt,
                persist_to_storage=True,
                resolved_brands=resolved_brands,
                payload_already_merged=True,
            )
    except LookupError as exc:
        handler._send_json(404, {"status": "ERROR", "error": "tenant_not_found", "detail": str(exc)})
        return True
    except ValueError as exc:
        handler._send_json(422, {"status": "ERROR", "error": str(exc)})
        return True
    except typst_runner.TypstError as exc:
        handler._send_json(500, exc.to_error_payload())
        return True
    except Exception as exc:
        handler._send_json(500, {"status": "ERROR", "error": str(exc)})
        return True

    handler._send_json(200, _redact_http_result(result))
    return True
