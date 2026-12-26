"""HTTP route handlers for white-label tenant brand kits and visual assets."""
from __future__ import annotations

import json
import urllib.parse
from typing import Any

import db
from whitelabel import asset_generator as ag
from whitelabel import engine as tb
from doc_helpers import sanitize_content_disposition_filename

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

    if resource == "generative":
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


def handle_post_branding(handler: Any, path: str, body: dict[str, Any]) -> bool:
    """Handle POST requests for /api/tenants/preview, /api/tenants/<slug>/brand, and /assets."""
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
    if len(parts) < 4:
        return False

    slug = parts[2]
    resource = parts[3]

    if resource == "brand" and len(parts) == 4:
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

    if resource == "assets" and len(parts) == 4:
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

    if resource == "generative" and len(parts) == 5:
        if not db.require_write(handler):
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
