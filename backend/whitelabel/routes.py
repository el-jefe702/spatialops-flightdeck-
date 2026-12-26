"""HTTP route handlers for white-label tenant brand kits and visual assets."""
from __future__ import annotations

import json
import urllib.parse
from typing import Any

import db
import ollama_helpers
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
                "document_schemas": list(tb.RENDERABLE_DOCUMENT_SCHEMAS),
                "default_document_schemas": list(tb.DEFAULT_DOCUMENT_SCHEMAS),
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


def _handle_onboarding_assist(handler: Any, slug: str, body: dict[str, Any]) -> bool:
    """Handle POST /api/tenants/<slug>/onboarding/assist via local zero-egress Ollama."""
    if not db.require_write(handler):
        return True

    try:
        clean_slug = tb.validate_tenant_slug(slug)
    except ValueError as exc:
        handler._send_json(422, {"error": "invalid_tenant_slug", "message": str(exc)})
        return True

    summary = str(body.get("summary") or "").strip()
    brand_name = str(body.get("brand_name") or "").strip()
    industry = str(body.get("industry") or "").strip()
    for field_name, val in (("summary", summary), ("brand_name", brand_name), ("industry", industry)):
        if val and tb.contains_parent_brand(val):
            handler._send_json(
                422,
                {
                    "error": "parent_brand_forbidden",
                    "message": f"Field '{field_name}' contains a restricted parent-brand identifier.",
                },
            )
            return True

    fallback = tb.build_onboarding_assist_fallback(
        clean_slug,
        summary=summary,
        brand_name=brand_name,
        industry=industry,
    )

    system_prompt = (
        "You are a white-label brand onboarding assistant. Given a short business summary, "
        "return ONLY a JSON object with keys: brand_name, workspace_title, tagline, footer_label, "
        "support_label, legal_entity, industry, core_services, brand_tone, recommended_preset, "
        "recommended_schemas. Keep values concise and professional. Never mention any parent platform "
        "names. Valid recommended_preset values: arctic-telemetry, emerald-avionics, amber-dispatch, "
        "cobalt-precision, crimson-ops. Valid recommended_schemas values: discovery_brief, quote_sow, "
        "field_runsheet, handoff_signoff, qa_audit_certificate, letterhead, whitelabel_brand_kit, "
        "print_pack_brochure, print_pack_datasheet, print_pack_cards, print_pack_workbook."
    )
    user_prompt = (
        f"Tenant slug: {clean_slug}\n"
        f"Brand name hint: {brand_name or '(derive from summary or slug)'}\n"
        f"Industry hint: {industry or '(infer from summary)'}\n"
        f"Business summary: {summary or 'Independent field engineering and technical operations partner.'}\n"
        "Respond with valid JSON only."
    )

    res = ollama_helpers.ollama_chat(
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.25,
        num_predict=512,
        timeout=8.0,
        format_mode="json",
        source="api/tenants/onboarding/assist",
    )

    if not res.get("ok"):
        handler._send_json(
            200,
            {
                "ok": True,
                "slug": clean_slug,
                "source": "fallback",
                "degraded": True,
                "circuit_open": bool(res.get("circuit_open")),
                "suggestions": fallback,
                "rejected_fields": [],
                "message": "Local Ollama unavailable; applied deterministic white-label suggestions.",
            },
        )
        return True

    raw_content = str(res.get("content") or "").strip()
    parsed: Any = None
    try:
        parsed = json.loads(raw_content)
    except (json.JSONDecodeError, TypeError):
        start = raw_content.find("{")
        end = raw_content.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(raw_content[start : end + 1])
            except (json.JSONDecodeError, TypeError):
                parsed = None

    if not isinstance(parsed, dict):
        handler._send_json(
            200,
            {
                "ok": True,
                "slug": clean_slug,
                "source": "fallback",
                "degraded": True,
                "circuit_open": False,
                "suggestions": fallback,
                "rejected_fields": [],
                "message": "Local Ollama returned non-JSON output; applied deterministic white-label suggestions.",
            },
        )
        return True

    sanitized, rejected_fields = tb.sanitize_onboarding_suggestions(parsed, fallback)
    handler._send_json(
        200,
        {
            "ok": True,
            "slug": clean_slug,
            "source": "ollama",
            "degraded": False,
            "circuit_open": False,
            "model": str(res.get("model") or ""),
            "suggestions": sanitized,
            "rejected_fields": rejected_fields,
            "message": (
                "AI dossier suggestions generated via local Ollama."
                if not rejected_fields
                else "AI dossier suggestions generated (restricted brand terms filtered)."
            ),
        },
    )
    return True


def handle_post_branding(handler: Any, path: str, body: dict[str, Any]) -> bool:
    """Handle POST requests for /api/tenants/preview, /api/tenants/<slug>/brand, /assets, and /onboarding/assist."""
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
    if len(parts) == 5 and parts[3] == "onboarding" and parts[4] == "assist":
        return _handle_onboarding_assist(handler, parts[2], body)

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
        action = str(body.get("action") or "").strip().lower()
        if action == "remove":
            try:
                with STATE_LOCK:
                    res_meta = tb.remove_tenant_asset(slug, slot)
            except ValueError as exc:
                handler._send_json(422, {"error": "invalid_asset_remove", "message": str(exc)})
                return True
            handler._send_json(200, {"ok": True, "asset": res_meta})
            return True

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
