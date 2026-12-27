"""HTTP route handlers for white-label tenant brand kits and visual assets."""
from __future__ import annotations

import json
import os
import urllib.parse
from typing import Any

import brand_publisher
import db
import zola_runner
from whitelabel import asset_generator as ag
from whitelabel import engine as tb
from doc_helpers import safe_join, sanitize_content_disposition_filename

STATE_LOCK = db.STATE_LOCK


def _resolve_actor(handler: Any) -> str:
    principal = db.get_handler_principal(handler)
    user_id = str(getattr(principal, "user_id", "") or "").strip()
    return user_id or "operator"


def _send_binary(
    handler: Any,
    raw: bytes,
    content_type: str,
    disposition: str,
    filename: str,
    send_body: bool = True,
) -> None:
    safe_name = sanitize_content_disposition_filename(filename, fallback="asset")
    handler.send_response(200)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Disposition", f'{disposition}; filename="{safe_name}"')
    handler.send_header("X-Content-Type-Options", "nosniff")
    if content_type.startswith("image/svg+xml"):
        handler.send_header("Content-Security-Policy", "sandbox; default-src 'none'")
    else:
        handler.send_header("Content-Security-Policy", "sandbox")
    handler.send_header("Content-Length", str(len(raw)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    if send_body:
        handler.wfile.write(raw)


def _collect_requested_tenants(
    handler: Any,
    target_slug: str | None = None,
    qs: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
) -> list[str]:
    """Collect all caller-supplied tenant identifiers from path, query, headers, and JSON body."""
    found: list[str] = []
    if target_slug is not None and str(target_slug).strip():
        found.append(str(target_slug).strip())
    if qs:
        for key in ("tenant_id", "tenant_slug"):
            vals = qs.get(key)
            if vals and str(vals[0] or "").strip():
                found.append(str(vals[0]).strip())
    headers = getattr(handler, "headers", None)
    if headers is not None:
        for hname in ("X-FlightDeck-Tenant", "X-Tenant-Id", "X-FlightDeck-Tenant-Id", "X-Tenant-Slug"):
            hval = db._get_header_ci(headers, hname)
            if hval:
                found.append(hval)
    if isinstance(body, dict):
        for bkey in ("tenant_id", "slug", "tenant_slug"):
            bval = body.get(bkey)
            if bval is not None and str(bval).strip():
                found.append(str(bval).strip())
    return found


def _enforce_tenant_scope(
    handler: Any,
    *,
    target_slug: str | None = None,
    qs: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    send_body: bool = True,
) -> tuple[bool, db.AuthPrincipal]:
    """Enforce principal.tenant_id scoping (fail closed with 403 on cross-tenant requests)."""
    principal = db.get_handler_principal(handler)
    if principal.is_admin():
        return True, principal
    bound_tid = str(principal.tenant_id or "").strip()
    if not bound_tid:
        handler._send_json(
            403,
            {
                "error": "FORBIDDEN_TENANT_SCOPE",
                "message": "Authenticated principal is missing a tenant scope.",
            },
            send_body=send_body,
        )
        return False, principal
    for candidate in _collect_requested_tenants(handler, target_slug=target_slug, qs=qs, body=body):
        if candidate.lower() != bound_tid.lower():
            handler._send_json(
                403,
                {
                    "error": "FORBIDDEN_TENANT_SCOPE",
                    "message": "Requested tenant does not match authenticated tenant.",
                    "tenant_id": bound_tid,
                },
                send_body=send_body,
            )
            return False, principal
    return True, principal


def handle_get_branding(handler: Any, path: str, qs: dict[str, Any], send_body: bool = True) -> bool:
    """Handle GET requests for /api/branding/* and /api/tenants/*. Returns True if handled."""
    if path == "/api/branding/presets":
        ok, _ = _enforce_tenant_scope(handler, qs=qs, send_body=send_body)
        if not ok:
            return True
        default_kit = tb.build_brand_kit_payload(
            tb.NEUTRAL_WHITELABEL_DEFAULT["slug"],
            tb.NEUTRAL_WHITELABEL_DEFAULT,
        )
        handler._send_json(
            200,
            {
                "presets": tb.CURATED_PRESETS,
                "emblem_styles": list(tb.ALLOWED_EMBLEM_STYLES),
                "backdrop_styles": list(tb.ALLOWED_BACKDROP_STYLES),
                "fonts": {k: list(v) for k, v in tb.ALLOWED_FONTS.items()},
                "allowed_asset_slots": sorted(tb.ALLOWED_ASSET_SLOTS),
                "neutral_default": default_kit,
            },
            send_body=send_body,
        )
        return True

    if path == "/api/tenants":
        ok, principal = _enforce_tenant_scope(handler, qs=qs, send_body=send_body)
        if not ok:
            return True
        with STATE_LOCK:
            tenants = (
                tb.list_tenant_brands()
                if principal.is_admin()
                else tb.list_tenant_brands(tenant_id=principal.tenant_id)
            )
        handler._send_json(200, {"count": len(tenants), "tenants": tenants}, send_body=send_body)
        return True

    if not path.startswith("/api/tenants/"):
        return False

    parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/")]
    # Expected patterns:
    #   ["api", "tenants", slug, "brand"]
    #   ["api", "tenants", slug, "brand", "export"]
    #   ["api", "tenants", slug, "assets", slot]
    if len(parts) < 4:
        return False

    slug = parts[2]
    resource = parts[3]

    if resource == "brand" and len(parts) == 4:
        ok, _ = _enforce_tenant_scope(handler, target_slug=slug, qs=qs, send_body=send_body)
        if not ok:
            return True
        try:
            with STATE_LOCK:
                kit = tb.load_tenant_brand(slug)
                pub_info = brand_publisher.get_tenant_publish_status(kit["slug"])
        except ValueError as exc:
            handler._send_json(400, {"error": "invalid_tenant_slug", "message": str(exc)}, send_body=send_body)
            return True
        except LookupError as exc:
            handler._send_json(404, {"error": "tenant_not_found", "message": str(exc)}, send_body=send_body)
            return True
        kit["publish_status"] = pub_info["status"]
        kit["subdomain_url"] = pub_info["subdomain_url"]
        kit["publish"] = pub_info
        handler._send_json(200, kit, send_body=send_body)
        return True

    if resource == "brand" and len(parts) == 5 and parts[4] == "export":
        ok, _ = _enforce_tenant_scope(handler, target_slug=slug, qs=qs, send_body=send_body)
        if not ok:
            return True
        try:
            with STATE_LOCK:
                manifest = tb.build_export_manifest(slug)
        except ValueError as exc:
            handler._send_json(400, {"error": "invalid_brand_export", "message": str(exc)}, send_body=send_body)
            return True
        except LookupError as exc:
            handler._send_json(404, {"error": "tenant_not_found", "message": str(exc)}, send_body=send_body)
            return True
        raw = json.dumps(manifest, indent=2).encode("utf-8")
        _send_binary(
            handler,
            raw,
            "application/json; charset=utf-8",
            "attachment",
            f"{manifest['slug']}-brand-kit.json",
            send_body=send_body,
        )
        return True

    if resource == "assets" and len(parts) == 5:
        ok, _ = _enforce_tenant_scope(handler, target_slug=slug, qs=qs, send_body=send_body)
        if not ok:
            return True
        slot = parts[4]
        generated = (qs.get("generated", ["0"])[0] or "0").strip().lower() in {"1", "true", "yes"}
        try:
            with STATE_LOCK:
                raw, ctype, fname = tb.resolve_tenant_asset(slug, slot, generated=generated)
        except ValueError as exc:
            handler._send_json(400, {"error": "invalid_tenant_slug", "message": str(exc)}, send_body=send_body)
            return True
        except LookupError as exc:
            handler._send_json(404, {"error": "asset_not_found", "message": str(exc)}, send_body=send_body)
            return True
        _send_binary(handler, raw, ctype, "inline", fname, send_body=send_body)
        return True

    if resource == "generative":
        ok, _ = _enforce_tenant_scope(handler, target_slug=slug, qs=qs, send_body=send_body)
        if not ok:
            return True
        if len(parts) == 4 or (len(parts) == 5 and parts[4] == "status"):
            try:
                with STATE_LOCK:
                    status_payload = ag.get_staging_status(slug)
            except ValueError as exc:
                handler._send_json(400, {"error": "invalid_tenant_slug", "message": str(exc)}, send_body=send_body)
                return True
            handler._send_json(200, status_payload, send_body=send_body)
            return True

        if len(parts) == 7 and parts[4] == "drafts" and parts[6] == "preview":
            slot = parts[5]
            try:
                with STATE_LOCK:
                    raw, ctype, fname = ag.resolve_staged_draft(slug, slot)
            except ValueError as exc:
                handler._send_json(400, {"error": "invalid_draft_request", "message": str(exc)}, send_body=send_body)
                return True
            except LookupError as exc:
                handler._send_json(404, {"error": "draft_not_found", "message": str(exc)}, send_body=send_body)
                return True
            _send_binary(handler, raw, ctype, "inline", fname, send_body=send_body)
            return True

    return False


def _handle_post_tenant_site_build(
    handler: Any,
    slug: str,
    body: dict[str, Any],
    qs: dict[str, Any] | None = None,
) -> bool:
    """Handle POST /api/tenants/<slug>/site/build via zola_runner.build_zola_site()."""
    if not db.require_write(handler):
        return True

    ok, _ = _enforce_tenant_scope(handler, target_slug=slug, qs=qs, body=body)
    if not ok:
        return True

    try:
        clean_slug = tb.validate_tenant_slug(slug)
    except ValueError as exc:
        handler._send_json(400, {"ok": False, "error": "invalid_tenant_slug", "message": str(exc)})
        return True

    with STATE_LOCK:
        db_row = db.get_tenant_brand(clean_slug)
        kit: dict[str, Any] | None = None
        if db_row is not None:
            try:
                kit = tb.load_tenant_brand(clean_slug)
            except LookupError:
                kit = None

        if db_row is None:
            handler._send_json(
                404,
                {
                    "ok": False,
                    "error": "tenant_not_found",
                    "message": f"Tenant brand kit not found: {clean_slug}",
                },
            )
            return True

    kit_web_raw = kit.get("website") if isinstance(kit, dict) else None
    kit_web: dict[str, Any] = kit_web_raw if isinstance(kit_web_raw, dict) else {}
    merged_site_input: dict[str, Any] = {
        "website_enabled": db_row.get("website_enabled", kit_web.get("website_enabled", False)),
        "site_title": db_row.get("site_title", kit_web.get("site_title", "")),
        "site_description": db_row.get("site_description", kit_web.get("site_description", "")),
        "base_url": db_row.get("base_url", kit_web.get("base_url", "")),
        "index_body": db_row.get("index_body", kit_web.get("index_body", "")),
    }
    if isinstance(body, dict):
        body_web_raw = body.get("website")
        body_web: dict[str, Any] = body_web_raw if isinstance(body_web_raw, dict) else {}
        for key in ("site_title", "site_description", "base_url", "index_body"):
            if key in body_web:
                merged_site_input[key] = body_web[key]
            elif key in body:
                merged_site_input[key] = body[key]

    try:
        site_cfg = tb.validate_website_config(merged_site_input)
    except ValueError as exc:
        handler._send_json(422, {"ok": False, "error": "invalid_site_config", "message": str(exc)})
        return True

    if not site_cfg["website_enabled"]:
        handler._send_json(
            400,
            {
                "ok": False,
                "error": "website_disabled",
                "message": "Static website generation is disabled for this tenant. Enable website_enabled first.",
            },
        )
        return True

    effective_base_url = site_cfg["base_url"]
    if not effective_base_url:
        domain = str(((kit or {}).get("identity") or {}).get("domain") or "").strip().lower()
        candidate_url = f"https://{domain}" if domain else f"https://{clean_slug}.example.invalid"
        try:
            effective_base_url = tb.validate_website_base_url(candidate_url, required=True)
        except ValueError as exc:
            handler._send_json(422, {"ok": False, "error": "invalid_site_config", "message": str(exc)})
            return True

    source_date_epoch: int | None = None
    if isinstance(body, dict) and body.get("source_date_epoch") is not None:
        try:
            source_date_epoch = max(0, int(body["source_date_epoch"]))
        except (TypeError, ValueError):
            handler._send_json(
                422,
                {
                    "ok": False,
                    "error": "invalid_site_config",
                    "message": "Field 'source_date_epoch' must be a non-negative integer.",
                },
            )
            return True

    tdir = tb._tenant_dir(clean_slug)
    site_root = safe_join(tdir, "site")
    site_out_dir = safe_join(site_root, "public")
    build_log_path = safe_join(site_root, "build_log.json")
    os.makedirs(site_root, exist_ok=True)

    try:
        result = zola_runner.build_zola_site(
            output_dir=site_out_dir,
            entity="it_whitelabel",
            white_label=True,
            site_title=site_cfg["site_title"] or None,
            site_description=site_cfg["site_description"] or None,
            index_body=site_cfg["index_body"],
            base_url=effective_base_url,
            build_log_path=build_log_path,
            expected_version=zola_runner.REQUIRED_ZOLA_VERSION,
            source_date_epoch=source_date_epoch,
            tenant_slug=clean_slug,
        )
    except (zola_runner.ZolaUnavailableError, zola_runner.ZolaVersionError) as exc:
        err_payload = exc.to_error_payload()
        err_payload["ok"] = False
        err_payload["slug"] = clean_slug
        handler._send_json(503, err_payload)
        return True
    except zola_runner.ZolaCompileError as exc:
        err_payload = exc.to_error_payload()
        err_payload["ok"] = False
        err_payload["slug"] = clean_slug
        status_code = 422 if exc.error_code == "zola_security_violation" else 500
        handler._send_json(status_code, err_payload)
        return True
    except ValueError as exc:
        handler._send_json(422, {"ok": False, "error": "invalid_site_config", "message": str(exc)})
        return True

    handler._send_json(
        200,
        {
            "ok": True,
            "status": "PASS",
            "slug": clean_slug,
            "entity": result.entity,
            "white_label": result.white_label,
            "zola_version": result.zola_version,
            "base_url": effective_base_url,
            "file_count": result.file_count,
            "total_bytes": result.total_bytes,
            "manifest_sha256": result.manifest_sha256,
            "index_sha256": result.index_sha256,
            "source_date_epoch": result.source_date_epoch,
            "warnings": result.warnings,
            "warning_count": result.warning_count,
            "built_at": result.timestamp,
        },
    )
    return True


def handle_post_branding(
    handler: Any,
    path: str,
    body: dict[str, Any],
    qs: dict[str, Any] | None = None,
) -> bool:
    """Handle POST requests for /api/tenants/preview, /api/tenants/<slug>/brand, /assets, /site/build, and /generative/*."""
    if qs is None:
        raw_url = str(getattr(handler, "path", path) or path)
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(raw_url).query)
    if path == "/api/tenants/preview":
        ok, principal = _enforce_tenant_scope(handler, qs=qs, body=body)
        if not ok:
            return True
        default_slug = (
            principal.tenant_id
            if (not principal.is_admin() and principal.tenant_id)
            else "partner-preview"
        )
        slug = str(body.get("slug") or default_slug).strip()
        try:
            kit = tb.build_brand_kit_payload(slug, body)
        except ValueError as exc:
            handler._send_json(422, {"error": "invalid_brand_kit", "message": str(exc)})
            return True
        handler._send_json(200, {"ok": True, "preview": True, "brand_kit": kit})
        return True

    if not path.startswith("/api/tenants/"):
        return False

    parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/")]
    if len(parts) < 4:
        return False

    slug = parts[2]
    resource = parts[3]

    if resource == "site" and len(parts) == 5 and parts[4] == "build":
        return _handle_post_tenant_site_build(handler, slug, body, qs=qs)

    if resource == "brand" and len(parts) == 4:
        if not db.require_write(handler):
            return True
        ok, _ = _enforce_tenant_scope(handler, target_slug=slug, qs=qs, body=body)
        if not ok:
            return True
        try:
            with STATE_LOCK:
                kit = tb.save_tenant_brand(slug, body)
                pub_info = brand_publisher.get_tenant_publish_status(kit["slug"])
        except ValueError as exc:
            handler._send_json(422, {"error": "invalid_brand_kit", "message": str(exc)})
            return True
        kit["publish_status"] = pub_info["status"]
        kit["subdomain_url"] = pub_info["subdomain_url"]
        kit["publish"] = pub_info
        handler._send_json(
            200,
            {
                "ok": True,
                "brand_kit": kit,
                "publish_status": pub_info["status"],
                "subdomain_url": pub_info["subdomain_url"],
                "publish": pub_info,
            },
        )
        return True

    if resource == "brand" and len(parts) == 5 and parts[4] == "publish":
        if not db.require_write(handler):
            return True
        ok, _ = _enforce_tenant_scope(handler, target_slug=slug, qs=qs, body=body)
        if not ok:
            return True
        try:
            with STATE_LOCK:
                pub_result = brand_publisher.publish_tenant_brand(slug)
        except LookupError as exc:
            handler._send_json(404, {"error": "tenant_not_found", "message": str(exc)})
            return True
        except ValueError as exc:
            handler._send_json(422, {"error": "invalid_brand_publish", "message": str(exc)})
            return True
        except OSError as exc:
            handler._send_json(500, {"error": "publish_io_error", "message": str(exc)})
            return True
        handler._send_json(200, {"ok": True, **pub_result})
        return True

    if resource == "assets" and len(parts) == 4:
        if not db.require_write(handler):
            return True
        ok, _ = _enforce_tenant_scope(handler, target_slug=slug, qs=qs, body=body)
        if not ok:
            return True
        slot = str(body.get("slot") or "").strip().lower()
        filename = str(body.get("filename") or f"{slot}.svg").strip()
        content_type = str(body.get("content_type") or "").strip()
        svg_text = body.get("svg_text")
        b64 = body.get("content_base64")
        try:
            if isinstance(svg_text, str) and svg_text.strip():
                raw_bytes = svg_text.encode("utf-8")
                if not content_type:
                    content_type = "image/svg+xml"
            elif isinstance(b64, str) and b64.strip():
                raw_bytes = tb.decode_base64_asset(b64)
            else:
                raise ValueError("Provide either 'content_base64' or 'svg_text'.")

            with STATE_LOCK:
                meta = tb.save_tenant_asset(slug, slot, filename, content_type, raw_bytes)
        except ValueError as exc:
            handler._send_json(422, {"error": "invalid_asset_upload", "message": str(exc)})
            return True
        handler._send_json(200, {"ok": True, "asset": meta})
        return True

    if resource == "generative" and len(parts) == 5:
        if not db.require_write(handler):
            return True
        ok, _ = _enforce_tenant_scope(handler, target_slug=slug, qs=qs, body=body)
        if not ok:
            return True
        action = parts[4]
        actor = _resolve_actor(handler)

        if action == "consent":
            raw_consent = body.get("cloud_egress_consent")
            if not isinstance(raw_consent, bool):
                handler._send_json(
                    422,
                    {
                        "error": "invalid_consent_payload",
                        "message": "Field 'cloud_egress_consent' must be a boolean.",
                    },
                )
                return True
            try:
                with STATE_LOCK:
                    record = ag.set_tenant_egress_consent(slug, raw_consent, updated_by=actor)
            except ValueError as exc:
                handler._send_json(422, {"error": "invalid_tenant_slug", "message": str(exc)})
                return True
            handler._send_json(200, {"ok": True, "consent": record})
            return True

        if action == "draft":
            slot = str(body.get("slot") or "mark").strip().lower()
            prompt = str(body.get("prompt") or "").strip()
            classification = str(body.get("classification") or "CLIENT-ISOLATED").strip()
            entity = str(body.get("entity") or "it_whitelabel").strip()
            brand_name = str(body.get("brand_name") or "").strip()
            try:
                provenance = ag.generate_staged_draft(
                    slug,
                    slot,
                    prompt,
                    classification=classification,
                    entity=entity,
                    brand_name=brand_name,
                )
            except ag.CloudEgressBlockedError as exc:
                handler._send_json(
                    403,
                    {"error": "cloud_egress_consent_required", "message": str(exc)},
                )
                return True
            except ValueError as exc:
                handler._send_json(
                    422,
                    {"error": "invalid_generation_prompt", "message": str(exc)},
                )
                return True
            except ag.GenerativeProviderError as exc:
                handler._send_json(
                    502,
                    {"error": "generative_provider_error", "message": str(exc)},
                )
                return True
            handler._send_json(
                200,
                {"ok": True, "draft": provenance, "preview_url": provenance["preview_url"]},
            )
            return True

        if action == "approve":
            slot = str(body.get("slot") or "mark").strip().lower()
            try:
                with STATE_LOCK:
                    asset_meta, provenance = ag.approve_and_freeze_draft(
                        slug,
                        slot,
                        approved_by=actor,
                    )
            except LookupError as exc:
                handler._send_json(404, {"error": "draft_not_found", "message": str(exc)})
                return True
            except ValueError as exc:
                handler._send_json(422, {"error": "invalid_asset_approval", "message": str(exc)})
                return True
            handler._send_json(200, {"ok": True, "asset": asset_meta, "provenance": provenance})
            return True

        if action == "reject":
            slot = str(body.get("slot") or "mark").strip().lower()
            try:
                with STATE_LOCK:
                    result = ag.reject_staged_draft(slug, slot)
            except LookupError as exc:
                handler._send_json(404, {"error": "draft_not_found", "message": str(exc)})
                return True
            except ValueError as exc:
                handler._send_json(422, {"error": "invalid_draft_reject", "message": str(exc)})
                return True
            handler._send_json(200, {"ok": True, **result})
            return True

    return False
