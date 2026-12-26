"""HTTP route handlers for white-label tenant brand kits and visual assets."""
from __future__ import annotations

import json
import urllib.parse
from typing import Any

import db
from whitelabel import engine as tb
from doc_helpers import sanitize_content_disposition_filename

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
        except ValueError as exc:
            handler._send_json(400, {"error": "invalid_tenant_slug", "message": str(exc)}, send_body=send_body)
            return True
        except LookupError as exc:
            handler._send_json(404, {"error": "tenant_not_found", "message": str(exc)}, send_body=send_body)
            return True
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

    return False


def handle_post_branding(
    handler: Any,
    path: str,
    body: dict[str, Any],
    qs: dict[str, Any] | None = None,
) -> bool:
    """Handle POST requests for /api/tenants/preview, /api/tenants/<slug>/brand, and /assets."""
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
    if len(parts) != 4:
        return False

    slug = parts[2]
    resource = parts[3]

    if resource == "brand":
        if not db.require_write(handler):
            return True
        ok, _ = _enforce_tenant_scope(handler, target_slug=slug, qs=qs, body=body)
        if not ok:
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

    return False
