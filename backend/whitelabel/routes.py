"""HTTP route handlers for white-label tenant brand kits and visual assets."""
from __future__ import annotations

import json
import os
import urllib.parse
from typing import Any

import db
import zola_runner
from whitelabel import engine as tb
from doc_helpers import safe_join, sanitize_content_disposition_filename

STATE_LOCK = db.STATE_LOCK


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


def handle_get_branding(handler: Any, path: str, qs: dict[str, Any], send_body: bool = True) -> bool:
    """Handle GET requests for /api/branding/* and /api/tenants/*. Returns True if handled."""
    if path == "/api/branding/presets":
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
        with STATE_LOCK:
            tenants = tb.list_tenant_brands()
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
        try:
            with STATE_LOCK:
                kit = tb.load_tenant_brand(slug)
        except ValueError as exc:
            handler._send_json(400, {"error": "invalid_tenant_slug", "message": str(exc)}, send_body=send_body)
            return True
        except LookupError as exc:
            handler._send_json(404, {"error": "tenant_not_found", "message": str(exc)}, send_body=send_body)
            return True
        handler._send_json(200, kit, send_body=send_body)
        return True

    if resource == "brand" and len(parts) == 5 and parts[4] == "export":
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

    return False


def _handle_post_tenant_site_build(handler: Any, slug: str, body: dict[str, Any]) -> bool:
    """Handle POST /api/tenants/<slug>/site/build via zola_runner.build_zola_site()."""
    if not db.require_write(handler):
        return True

    try:
        clean_slug = tb.validate_tenant_slug(slug)
    except ValueError as exc:
        handler._send_json(400, {"ok": False, "error": "invalid_tenant_slug", "message": str(exc)})
        return True

    principal = db.get_handler_principal(handler)
    if not principal.is_internal_admin() and principal.tenant_id and principal.tenant_id != clean_slug:
        handler._send_json(
            403,
            {
                "ok": False,
                "error": "FORBIDDEN_TENANT",
                "message": f"Principal for tenant '{principal.tenant_id}' cannot build site for tenant '{clean_slug}'.",
            },
        )
        return True

    with STATE_LOCK:
        db_row = db.get_tenant_brand(clean_slug)
        kit: dict[str, Any] | None = None
        try:
            kit = tb.load_tenant_brand(clean_slug)
        except LookupError:
            kit = None

        if db_row is None and kit is None:
            handler._send_json(
                404,
                {
                    "ok": False,
                    "error": "tenant_not_found",
                    "message": f"Tenant brand kit not found: {clean_slug}",
                },
            )
            return True

        if db_row is None and kit is not None:
            db_row = tb._sync_brand_kit_to_db(clean_slug, kit)

    assert db_row is not None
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


def handle_post_branding(handler: Any, path: str, body: dict[str, Any]) -> bool:
    """Handle POST requests for /api/tenants/preview, /api/tenants/<slug>/brand, /assets, and /site/build."""
    if path == "/api/tenants/preview":
        slug = str(body.get("slug") or "partner-preview").strip()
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
    if len(parts) == 5 and parts[3] == "site" and parts[4] == "build":
        return _handle_post_tenant_site_build(handler, parts[2], body)
    if len(parts) != 4:
        return False

    slug = parts[2]
    resource = parts[3]

    if resource == "brand":
        if not db.require_write(handler):
            return True
        try:
            with STATE_LOCK:
                kit = tb.save_tenant_brand(slug, body)
        except ValueError as exc:
            handler._send_json(422, {"error": "invalid_brand_kit", "message": str(exc)})
            return True
        handler._send_json(200, {"ok": True, "brand_kit": kit})
        return True

    if resource == "assets":
        if not db.require_write(handler):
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

    return False
