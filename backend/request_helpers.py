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


def request_tenant_slug(handler: Any) -> str | None:
    """Extract normalized lowercase X-Tenant-Slug header from handler, or None if absent."""
    slug = db.get_header_ci(getattr(handler, "headers", None), "X-Tenant-Slug").lower()
    return slug or None
