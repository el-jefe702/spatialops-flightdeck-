"""HTTP route handlers for white-label tenant brand kits and visual assets."""
from __future__ import annotations

import json
import logging
import urllib.parse
from typing import Any

import brand_publisher
import db
import ollama_helpers
import zola_runner
from whitelabel import asset_generator as ag
from whitelabel import engine as tb
from whitelabel import onboarding_assist
from doc_helpers import sanitize_content_disposition_filename
from request_helpers import FIELDIT_TENANT_ID_PREFIX, matches_principal_tenant_slug

_LOGGER = logging.getLogger(__name__)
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
) -> tuple[list[str], list[str]]:
    """Collect caller-supplied (tenant_ids, tenant_slugs) from path, query, headers, and JSON body."""
    tenant_ids: list[str] = []
    tenant_slugs: list[str] = [str(target_slug).strip()] if target_slug is not None and str(target_slug).strip() else []
    if qs:
        for key, bucket in (("tenant_id", tenant_ids), ("tenant_slug", tenant_slugs)):
            vals = qs.get(key)
            if vals and str(vals[0] or "").strip():
                bucket.append(str(vals[0]).strip())
    headers = getattr(handler, "headers", None)
    if headers is not None:
        for hname in ("X-FlightDeck-Tenant", "X-Tenant-Id", "X-FlightDeck-Tenant-Id"):
            hval = db.get_header_ci(headers, hname)
            if hval:
                tenant_ids.append(hval)
        if hslug := db.get_header_ci(headers, "X-Tenant-Slug"):
            tenant_slugs.append(hslug)
    if isinstance(body, dict):
        for bkey, bucket in (("tenant_id", tenant_ids), ("slug", tenant_slugs), ("tenant_slug", tenant_slugs)):
            bval = body.get(bkey)
            if bval is not None and str(bval).strip():
                bucket.append(str(bval).strip())
    return tenant_ids, tenant_slugs


def _resolve_brand_save_tenant_id(
    principal: db.AuthPrincipal,
    clean_slug: str,
    existing_row: dict[str, Any] | None,
) -> str:
    """Resolve the canonical tenant_id to store when saving a white-label brand kit."""
    if not principal.is_admin():
        bound_tid = str(principal.tenant_id or "").strip()
        if bound_tid:
            return bound_tid
    if existing_row is not None:
        existing_tid = str(existing_row.get("tenant_id") or "").strip()
        if existing_tid:
            return existing_tid
    if clean_slug.startswith("tenant-"):
        return clean_slug
    return f"{FIELDIT_TENANT_ID_PREFIX}{clean_slug}"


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
            {"error": "FORBIDDEN_TENANT_SCOPE", "message": "Authenticated principal is missing a tenant scope."},
            send_body=send_body,
        )
        return False, principal
    tenant_ids, tenant_slugs = _collect_requested_tenants(handler, target_slug=target_slug, qs=qs, body=body)
    if any(c.lower() != bound_tid.lower() for c in tenant_ids) or any(
        not matches_principal_tenant_slug(c, bound_tid) for c in tenant_slugs
    ):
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
                "document_schemas": list(tb.RENDERABLE_DOCUMENT_SCHEMAS),
                "default_document_schemas": list(tb.DEFAULT_DOCUMENT_SCHEMAS),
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
                kit, row = tb.load_tenant_brand_with_row(slug)
            pub_info = brand_publisher.get_tenant_publish_status(kit["slug"], row=row)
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
            raw, ctype, fname = tb.resolve_tenant_asset(slug, slot, generated=generated)
        except ValueError as exc:
            handler._send_json(400, {"error": "invalid_tenant_slug", "message": str(exc)}, send_body=send_body)
            return True
        except LookupError as exc:
            handler._send_json(404, {"error": "asset_not_found", "message": str(exc)}, send_body=send_body)
            return True
        _send_binary(handler, raw, ctype, "inline", fname, send_body=send_body)
        return True

    if resource == "site" and len(parts) == 4:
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
        site_cfg = kit.get("site") or tb.default_site_config(
            str((kit.get("identity") or {}).get("brand_name") or kit["slug"]),
            kit["slug"],
        )
        handler._send_json(200, {"ok": True, "slug": kit["slug"], "site": site_cfg}, send_body=send_body)
        return True

    if resource == "generative":
        ok, _ = _enforce_tenant_scope(handler, target_slug=slug, qs=qs, send_body=send_body)
        if not ok:
            return True
        if len(parts) == 4 or (len(parts) == 5 and parts[4] == "status"):
            try:
                status_payload = ag.get_staging_status(slug)
            except ValueError as exc:
                handler._send_json(400, {"error": "invalid_tenant_slug", "message": str(exc)}, send_body=send_body)
                return True
            handler._send_json(200, status_payload, send_body=send_body)
            return True

        if len(parts) == 7 and parts[4] == "drafts" and parts[6] == "preview":
            slot = parts[5]
            try:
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


def _handle_onboarding_assist(
    handler: Any,
    slug: str,
    body: dict[str, Any],
    qs: dict[str, Any] | None = None,
) -> bool:
    """Handle POST /api/tenants/<slug>/onboarding/assist via local zero-egress Ollama."""
    if not db.require_write(handler):
        return True
    ok, _ = _enforce_tenant_scope(handler, target_slug=slug, qs=qs, body=body)
    if not ok:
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


def _handle_dossier_assist(
    handler: Any,
    slug: str,
    body: dict[str, Any],
    qs: dict[str, Any] | None = None,
) -> bool:
    """Handle POST /api/tenants/<slug>/assist via local zero-egress Ollama.

    Returns a validated, parent-brand-scrubbed draft for human review without
    auto-saving or auto-publishing. Returns HTTP 503 when Ollama is unavailable
    or the 15s circuit breaker is open, and HTTP 502 on malformed JSON.
    """
    if not db.require_write(handler):
        return True
    req_body = body if isinstance(body, dict) else {}
    ok, _ = _enforce_tenant_scope(handler, target_slug=slug, qs=qs, body=req_body)
    if not ok:
        return True

    try:
        clean_slug = tb.validate_tenant_slug(slug)
    except ValueError as exc:
        handler._send_json(422, {"ok": False, "error": "invalid_tenant_slug", "message": str(exc)})
        return True

    prompt_fields = (
        "brand_name",
        "description",
        "business_description",
        "summary",
        "prompt",
        "industry",
        "address",
        "street_address",
        "phone",
        "workspace_title",
        "tagline",
        "domain",
        "footer_label",
        "support_label",
    )
    cleaned_inputs: dict[str, str] = {}
    for field_name in prompt_fields:
        raw_val = req_body.get(field_name)
        if raw_val is None:
            continue
        try:
            cleaned_inputs[field_name] = tb.assert_no_parent_brands(str(raw_val), field_name)
        except ValueError as exc:
            handler._send_json(
                422,
                {
                    "ok": False,
                    "error": "parent_brand_forbidden",
                    "message": str(exc),
                },
            )
            return True

    brand_name = cleaned_inputs.get("brand_name", "")
    description = (
        cleaned_inputs.get("description")
        or cleaned_inputs.get("business_description")
        or cleaned_inputs.get("summary")
        or cleaned_inputs.get("prompt")
        or ""
    )
    industry = cleaned_inputs.get("industry", "")
    address = cleaned_inputs.get("address") or cleaned_inputs.get("street_address") or ""
    phone = cleaned_inputs.get("phone", "")

    allowed_presets = ", ".join(p["id"] for p in tb.CURATED_PRESETS)
    allowed_display = ", ".join(tb.ALLOWED_FONTS["display"])
    allowed_body = ", ".join(tb.ALLOWED_FONTS["body"])
    allowed_mono = ", ".join(tb.ALLOWED_FONTS["mono"])

    system_prompt = (
        "You are a white-label brand onboarding assistant. Return ONLY a single JSON object "
        "with two top-level objects: 'identity' and 'theme'. "
        "identity keys: brand_name (<=80), workspace_title (<=64), tagline (<=140), "
        "domain (valid hostname or empty), footer_label (<=120), support_label (<=120), "
        "industry (<=80), address (<=160), phone (<=40). "
        f"theme keys: preset_id (one of: {allowed_presets}), "
        f"font_display (one of: {allowed_display}), "
        f"font_body (one of: {allowed_body}), "
        f"font_mono (one of: {allowed_mono}). "
        "Keep copy concise, professional, and strictly white-label. Never mention any parent platform names."
    )
    user_prompt = (
        f"Tenant slug: {clean_slug}\n"
        f"Brand name: {brand_name or '(derive from description or slug)'}\n"
        f"Industry: {industry or '(infer from description)'}\n"
        f"Address: {address or '(optional)'}\n"
        f"Phone: {phone or '(optional)'}\n"
        f"Business description: {description or 'Independent field engineering and technical operations partner.'}\n"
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
        source="api/tenants/assist",
    )

    if not res.get("ok"):
        circuit_open = bool(res.get("circuit_open"))
        handler._send_json(
            503,
            {
                "ok": False,
                "slug": clean_slug,
                "error": "ollama_circuit_open" if circuit_open else "ollama_unavailable",
                "degraded": True,
                "circuit_open": circuit_open,
                "message": str(
                    res.get("message")
                    or "Local Ollama is unavailable. Continue manual onboarding or retry shortly."
                ),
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
            502,
            {
                "ok": False,
                "slug": clean_slug,
                "error": "malformed_ollama_json",
                "message": "Local Ollama returned malformed JSON output. Continue manual editing or retry.",
            },
        )
        return True

    try:
        draft, scrubbed_fields = tb.validate_brand_dossier_draft(parsed, clean_slug)
    except ValueError as exc:
        handler._send_json(
            422,
            {
                "ok": False,
                "slug": clean_slug,
                "error": "invalid_dossier_draft",
                "message": str(exc),
            },
        )
        return True

    handler._send_json(
        200,
        {
            "ok": True,
            "slug": clean_slug,
            "source": "ollama",
            "model": str(res.get("model") or ""),
            "draft": draft,
            "scrubbed_fields": scrubbed_fields,
            "requires_review": True,
            "message": (
                "Local Ollama brand dossier draft ready for review."
                if not scrubbed_fields
                else "Local Ollama brand dossier draft ready for review (restricted parent-brand terms scrubbed)."
            ),
        },
    )
    return True


def handle_post_branding(
    handler: Any,
    path: str,
    body: dict[str, Any],
    qs: dict[str, Any] | None = None,
) -> bool:
    """Handle POST requests for /api/tenants/preview, /api/tenants/<slug>/brand, /assets, /site/build, /generative/*, and /onboarding/assist."""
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
    if len(parts) == 5 and parts[3] == "onboarding" and parts[4] in ("assist", "scrape"):
        req_body = dict(body) if isinstance(body, dict) else {}
        if parts[4] == "assist" and "summary" in req_body and not any(
            k in req_body for k in ("prompt", "url", "scrape_url", "use_gemini", "messages", "history", "current_state")
        ):
            return _handle_onboarding_assist(handler, parts[2], req_body, qs=qs)
        if not db.require_write(handler):
            return True
        raw_slug = parts[2]
        ok, _ = _enforce_tenant_scope(handler, target_slug=raw_slug, qs=qs, body=req_body)
        if not ok:
            return True
        try:
            clean_slug = tb.validate_tenant_slug(raw_slug)
        except ValueError as exc:
            handler._send_json(400, {"error": "invalid_tenant_slug", "message": str(exc)})
            return True

        if parts[4] == "scrape" and not str(req_body.get("url") or req_body.get("scrape_url") or "").strip():
            handler._send_json(
                400,
                {
                    "ok": False,
                    "error": "missing_url",
                    "message": "Provide a public https:// 'url' to scrape.",
                },
            )
            return True

        status_code, result = onboarding_assist.run_onboarding_assist(clean_slug, req_body)
        handler._send_json(status_code, result)
        return True

    if len(parts) == 5 and parts[3] == "site" and parts[4] == "build":
        if not db.require_write(handler):
            return True
        slug = parts[2]
        ok, _ = _enforce_tenant_scope(handler, target_slug=slug, qs=qs, body=body)
        if not ok:
            return True
        try:
            result = tb.build_and_publish_tenant_site(slug, body)
        except tb.SiteDisabledError as exc:
            handler._send_json(409, {"ok": False, "error": "site_disabled", "message": str(exc)})
            return True
        except LookupError as exc:
            handler._send_json(404, {"ok": False, "error": "tenant_not_found", "message": str(exc)})
            return True
        except ValueError as exc:
            handler._send_json(422, {"ok": False, "error": "invalid_site_config", "message": str(exc)})
            return True
        except (zola_runner.ZolaUnavailableError, zola_runner.ZolaVersionError) as exc:
            err_payload = exc.to_error_payload()
            err_payload.update(
                {
                    "ok": False,
                    "slug": slug,
                    "error": exc.error_code,
                    "message": str(exc),
                    "zola_version": exc.zola_version,
                }
            )
            handler._send_json(503, err_payload)
            return True
        except zola_runner.ZolaCompileError as exc:
            err_payload = exc.to_error_payload()
            err_payload.update(
                {
                    "ok": False,
                    "slug": slug,
                    "error": exc.error_code,
                    "message": str(exc),
                    "stderr": exc.stderr,
                }
            )
            handler._send_json(422, err_payload)
            return True
        handler._send_json(200, result)
        return True

    if len(parts) < 4:
        return False

    slug = parts[2]
    resource = parts[3]

    if resource == "assist" and len(parts) == 4:
        return _handle_dossier_assist(handler, slug, body, qs=qs)

    if resource == "brand" and len(parts) == 4:
        if not db.require_write(handler):
            return True
        ok, principal = _enforce_tenant_scope(handler, target_slug=slug, qs=qs, body=body)
        if not ok:
            return True
        try:
            forbidden_downgrade = False
            saved_row: dict[str, Any] | None = None
            with STATE_LOCK:
                clean_slug = tb.validate_tenant_slug(slug)
                existing_row = db.get_tenant_brand(
                    principal.tenant_id if (not principal.is_admin() and principal.tenant_id) else clean_slug
                )
                if existing_row is None and not principal.is_admin():
                    existing_row = db.get_tenant_brand(clean_slug)
                existing_isolated = False
                if existing_row is not None:
                    existing_kit = tb._row_to_studio_kit(clean_slug, existing_row)
                    existing_isolated, _ = tb._resolve_brand_isolation(existing_kit, existing_isolated=False)
                requested_isolated, _ = tb._resolve_brand_isolation(
                    body if isinstance(body, dict) else {},
                    existing_isolated=existing_isolated,
                )
                if existing_isolated and not requested_isolated:
                    if principal.role not in {db.ROLE_INTERNAL_ADMIN, db.ROLE_TENANT_ADMIN}:
                        forbidden_downgrade = True
                if not forbidden_downgrade:
                    save_tenant_id = _resolve_brand_save_tenant_id(principal, clean_slug, existing_row)
                    kit, saved_row = tb.save_tenant_brand_with_row(
                        slug,
                        body,
                        tenant_id=save_tenant_id,
                        existing_row=existing_row,
                    )
            if forbidden_downgrade:
                handler._send_json(
                    403,
                    {
                        "error": "FORBIDDEN_ADMIN_ONLY",
                        "message": (
                            "Downgrading tenant isolation from CLIENT-ISOLATED to STANDARD "
                            "requires tenant_admin or internal_admin role."
                        ),
                        "role": principal.role,
                        "tenant_id": principal.tenant_id,
                    },
                )
                return True
            if requested_isolated:
                ag.set_tenant_egress_consent(clean_slug, False, updated_by=_resolve_actor(handler))
            try:
                pub_info = brand_publisher.publish_tenant_brand(kit["slug"], row=saved_row)
            except (LookupError, ValueError, OSError) as exc:
                _LOGGER.warning("Failed to publish tenant brand bundle for %r: %s", kit["slug"], exc)
                pub_info = {
                    "status": "publish_failed",
                    "published": False,
                    "subdomain_slug": kit["slug"],
                    "subdomain_url": brand_publisher.build_subdomain_url(kit["slug"]),
                    "error": str(exc),
                }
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
        action = str(body.get("action") or "").strip().lower()
        if action == "remove":
            try:
                res_meta = tb.remove_tenant_asset(slug, slot)
            except ValueError as exc:
                handler._send_json(422, {"error": "invalid_asset_remove", "message": str(exc)})
                return True
            try:
                pub_info = brand_publisher.publish_tenant_brand(slug)
            except (LookupError, ValueError, OSError) as exc:
                _LOGGER.warning("Failed to publish tenant brand bundle after asset remove for %r: %s", slug, exc)
                pub_info = {
                    "status": "publish_failed",
                    "published": False,
                    "subdomain_slug": slug,
                    "error": str(exc),
                }
            handler._send_json(
                200,
                {
                    "ok": True,
                    "asset": res_meta,
                    "publish_status": pub_info["status"],
                    "publish": pub_info,
                },
            )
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

            meta = tb.save_tenant_asset(slug, slot, filename, content_type, raw_bytes)
        except ValueError as exc:
            handler._send_json(422, {"error": "invalid_asset_upload", "message": str(exc)})
            return True
        try:
            pub_info = brand_publisher.publish_tenant_brand(slug)
        except (LookupError, ValueError, OSError) as exc:
            _LOGGER.warning("Failed to publish tenant brand bundle after asset upload for %r: %s", slug, exc)
            pub_info = {
                "status": "publish_failed",
                "published": False,
                "subdomain_slug": slug,
                "error": str(exc),
            }
        handler._send_json(
            200,
            {
                "ok": True,
                "asset": meta,
                "publish_status": pub_info["status"],
                "publish": pub_info,
            },
        )
        return True

    if resource == "generative" and len(parts) == 5:
        if not db.require_write(handler):
            return True
        ok, principal = _enforce_tenant_scope(handler, target_slug=slug, qs=qs, body=body)
        if not ok:
            return True
        action = parts[4]
        actor = _resolve_actor(handler)

        if action == "consent":
            if principal.role not in {db.ROLE_INTERNAL_ADMIN, db.ROLE_TENANT_ADMIN}:
                handler._send_json(
                    403,
                    {
                        "error": "FORBIDDEN_ADMIN_ONLY",
                        "message": "Changing tenant cloud-egress consent requires tenant_admin or internal_admin role.",
                        "role": principal.role,
                        "tenant_id": principal.tenant_id,
                    },
                )
                return True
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
                record = ag.set_tenant_egress_consent(slug, raw_consent, updated_by=actor)
            except ag.TenantNotPersistedError as exc:
                handler._send_json(
                    409,
                    {
                        "ok": False,
                        "error": "TENANT_NOT_SAVED",
                        "message": str(exc),
                        "persisted": False,
                        "isolated": False,
                        "isolation_mode": "UNSAVED",
                    },
                )
                return True
            except ag.ClientIsolatedEgressBlockedError as exc:
                handler._send_json(
                    403,
                    {
                        "ok": False,
                        "error": "CLIENT_ISOLATED_EGRESS_BLOCKED",
                        "message": str(exc),
                        "isolated": True,
                        "isolation_mode": "CLIENT-ISOLATED",
                    },
                )
                return True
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
            except ag.TenantNotPersistedError as exc:
                handler._send_json(
                    409,
                    {
                        "ok": False,
                        "error": "TENANT_NOT_SAVED",
                        "message": str(exc),
                        "persisted": False,
                        "isolated": False,
                        "isolation_mode": "UNSAVED",
                    },
                )
                return True
            except ag.ClientIsolatedEgressBlockedError as exc:
                handler._send_json(
                    403,
                    {
                        "ok": False,
                        "error": "CLIENT_ISOLATED_EGRESS_BLOCKED",
                        "message": str(exc),
                        "isolated": True,
                        "isolation_mode": "CLIENT-ISOLATED",
                    },
                )
                return True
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
            try:
                pub_info = brand_publisher.publish_tenant_brand(slug)
            except (LookupError, ValueError, OSError) as exc:
                _LOGGER.warning(
                    "Failed to publish tenant brand bundle after generative asset approval for %r: %s",
                    slug,
                    exc,
                )
                pub_info = {
                    "status": "publish_failed",
                    "published": False,
                    "subdomain_slug": slug,
                    "error": str(exc),
                }
            handler._send_json(
                200,
                {
                    "ok": True,
                    "asset": asset_meta,
                    "provenance": provenance,
                    "publish_status": pub_info["status"],
                    "publish": pub_info,
                },
            )
            return True

        if action == "reject":
            slot = str(body.get("slot") or "mark").strip().lower()
            try:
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
