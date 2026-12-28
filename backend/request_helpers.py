"""Shared HTTP request validation and tenant-resolution helpers for FlightDeck route handlers."""
from __future__ import annotations

from typing import Any

try:
    import db
except ImportError:
    from backend import db  # type: ignore[no-redef]


def validate_optional_matter_id(handler: Any, body: dict[str, Any]) -> tuple[bool, str | None]:
    """Validate optional body['matter_id'], sending HTTP 400 on invalid format."""
    raw = body.get("matter_id")
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return True, None
    try:
        return True, db.validate_matter_id(raw)
    except ValueError:
        handler._send_json(400, {"error": "invalid_matter_id", "matter_id": str(raw)})
        return False, None


def resolve_tenant_or_400(
    handler: Any,
    *,
    query: dict[str, list[str]] | None = None,
    body: dict[str, Any] | None = None,
    send_body: bool = True,
) -> str | None:
    """Resolve tenant_id from request context, query, or body; send HTTP 400 on ValueError."""
    try:
        return db.resolve_request_tenant_id(handler, query=query, body=body)
    except ValueError as exc:
        err_code = str(exc).split(":", 1)[0]
        payload = {"error": err_code, "message": str(exc)}
        if send_body:
            handler._send_json(400, payload)
        else:
            handler._send_json(400, payload, send_body=False)
        return None


def request_tenant_slug(handler: Any, body: dict[str, Any] | None = None) -> str | None:
    """Extract normalized lowercase X-Tenant-Slug header (or optional body.tenant_slug), or None if absent."""
    slug = db.get_header_ci(getattr(handler, "headers", None), "X-Tenant-Slug").lower()
    if slug:
        return slug
    if isinstance(body, dict):
        raw_body = str(body.get("tenant_slug") or "").strip().lower()
        if raw_body:
            return raw_body
    return None


def resolve_brand_tenant_scope(
    handler: Any,
    body: dict[str, Any] | None = None,
) -> tuple[bool, str | None, str | None]:
    """Resolve (ok, tenant_slug, brand_tenant_id) bound to the authenticated principal for non-admins.

    For non-admin callers, any mismatched X-Tenant-Slug header, body.tenant_slug, or body.tenant_id is rejected
    with HTTP 403 FORBIDDEN_TENANT_SCOPE, and tenant_slug/brand_tenant_id are derived
    exclusively from principal.tenant_id.
    """
    principal = db.get_handler_principal(handler)
    raw_slug = request_tenant_slug(handler, body)
    raw_body_tid = (
        str(body.get("tenant_id") or "").strip()
        if isinstance(body, dict) and body.get("tenant_id") is not None
        else ""
    )
    if principal.is_admin():
        return True, raw_slug, (raw_body_tid or None)

    bound_tid = str(principal.tenant_id or "").strip()
    if not bound_tid:
        handler._send_json(
            403,
            {
                "error": "FORBIDDEN_TENANT_SCOPE",
                "message": "Authenticated principal is missing a tenant scope.",
            },
        )
        return False, None, None

    if raw_slug and raw_slug.lower() != bound_tid.lower():
        handler._send_json(
            403,
            {
                "error": "FORBIDDEN_TENANT_SCOPE",
                "message": "Requested tenant slug does not match authenticated tenant.",
                "tenant_id": bound_tid,
            },
        )
        return False, None, None

    if raw_body_tid and raw_body_tid.lower() != bound_tid.lower():
        handler._send_json(
            403,
            {
                "error": "FORBIDDEN_TENANT_SCOPE",
                "message": "Requested tenant_id does not match authenticated tenant.",
                "tenant_id": bound_tid,
            },
        )
        return False, None, None

    derived_slug = bound_tid.lower() if raw_slug else None
    return True, derived_slug, bound_tid
