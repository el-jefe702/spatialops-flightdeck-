"""Shared HTTP request validation and tenant-resolution helpers for FlightDeck route handlers."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import math
from typing import Any
import urllib.parse

try:
    import branding
    import db
    import doc_helpers
    import stage_guards
except ImportError:
    from backend import branding  # type: ignore[no-redef]
    from backend import db  # type: ignore[no-redef]
    from backend import doc_helpers  # type: ignore[no-redef]
    from backend import stage_guards  # type: ignore[no-redef]

_NON_WHITELABEL_AVENUES: tuple[str, ...] = ("SpatialOps", "SLCreations", "Defiant Fungi")
_DEFAULT_TENANT_IDS: frozenset[str] = frozenset({db.DEFAULT_TENANT_ID, "spatialops-internal"})
FIELDIT_TENANT_ID_PREFIX: str = "tenant-fieldit-"


def extract_canonical_tenant_slug(tenant_id: str | None) -> str | None:
    """Return the validated bare subdomain slug for a FieldIT tenant_id, or None.

    Strips only the exact ``tenant-fieldit-`` prefix (case-insensitively) and
    validates the remainder with ``db.validate_tenant_slug``. Any missing
    prefix, empty remainder, or invalid/reserved slug fails closed with None.
    """
    raw = str(tenant_id or "").strip().lower()
    if not raw.startswith(FIELDIT_TENANT_ID_PREFIX):
        return None
    bare = raw[len(FIELDIT_TENANT_ID_PREFIX) :]
    if not bare:
        return None
    try:
        return db.validate_tenant_slug(bare)
    except ValueError:
        return None


def matches_principal_tenant_slug(
    candidate_slug: str | None,
    principal_tenant_id: str | None,
) -> bool:
    """Return True when candidate_slug matches principal_tenant_id or its canonical FieldIT slug."""
    cand = str(candidate_slug or "").strip().lower()
    bound = str(principal_tenant_id or "").strip().lower()
    if not cand or not bound:
        return False
    if cand == bound:
        return True
    canonical = extract_canonical_tenant_slug(bound)
    return canonical is not None and cand == canonical


def _send_json_compat(
    handler: Any,
    status: int,
    payload: dict[str, Any],
    *,
    send_body: bool = True,
) -> None:
    if send_body:
        handler._send_json(status, payload)
    else:
        handler._send_json(status, payload, send_body=False)


def _query_param_first(
    handler: Any,
    query: dict[str, Any] | None,
    key: str,
) -> str:
    qs: dict[str, Any] | None = query
    if qs is None:
        raw_path = getattr(handler, "path", "") or ""
        if isinstance(raw_path, str) and "?" in raw_path:
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(raw_path).query)
    if not isinstance(qs, dict):
        return ""
    val = qs.get(key)
    if isinstance(val, (list, tuple)):
        return str(val[0] or "").strip() if val else ""
    if val is not None:
        return str(val).strip()
    return ""


def parse_query_limit(
    qs: dict[str, Any] | None,
    *,
    default: int,
    key: str = "limit",
) -> int:
    """Parse an integer query parameter (defaulting when absent/blank), rejecting booleans and non-integers."""
    raw: Any = qs.get(key) if isinstance(qs, dict) else None
    if isinstance(raw, (list, tuple)):
        raw = raw[0] if raw else None
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ValueError(f"invalid {key}: boolean value is not allowed")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if text == "":
            return default
        try:
            return int(text)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid {key}: {raw!r}") from exc
    raise ValueError(f"invalid {key}: {raw!r}")


def parse_float_field(
    raw: Any,
    *,
    field: str,
    default: float | None = None,
) -> float:
    """Parse a finite float field, rejecting booleans, NaN, inf/-inf, None (unless defaulted), and non-numeric values."""
    if raw is None:
        if default is not None:
            return float(default)
        raise ValueError(f"invalid {field}: numeric value is required")
    if isinstance(raw, bool):
        raise ValueError(f"invalid {field}: boolean value is not allowed")
    if isinstance(raw, (int, float)):
        val = float(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ValueError(f"invalid {field}: numeric value is required")
        try:
            val = float(text)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid {field}: {raw!r}") from exc
    else:
        raise ValueError(f"invalid {field}: {raw!r}")
    if not math.isfinite(val):
        raise ValueError(f"invalid {field}: must be a finite number")
    return val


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
        _send_json_compat(handler, 400, payload, send_body=send_body)
        return None


def request_tenant_slug(
    handler: Any,
    body: dict[str, Any] | None = None,
    query: dict[str, Any] | None = None,
) -> str | None:
    """Extract normalized lowercase X-Tenant-Slug header (or optional body/query tenant_slug), or None if absent."""
    slug = db.get_header_ci(getattr(handler, "headers", None), "X-Tenant-Slug").lower()
    if slug:
        return slug
    if isinstance(body, dict):
        raw_body = str(body.get("tenant_slug") or "").strip().lower()
        if raw_body:
            return raw_body
    raw_query = _query_param_first(handler, query, "tenant_slug").lower()
    if raw_query:
        return raw_query
    return None


def resolve_brand_tenant_scope(
    handler: Any,
    body: dict[str, Any] | None = None,
    *,
    query: dict[str, Any] | None = None,
    send_body: bool = True,
) -> tuple[bool, str | None, str | None]:
    """Resolve (ok, tenant_slug, brand_tenant_id) bound to the authenticated principal for non-admins.

    For non-admin callers, any mismatched X-Tenant-Slug header, query/body tenant_slug,
    or X-Tenant-Id/query/body tenant_id is rejected with HTTP 403 FORBIDDEN_TENANT_SCOPE,
    and tenant_slug/brand_tenant_id are derived exclusively from principal.tenant_id.
    """
    principal = db.get_handler_principal(handler)
    hdr_slug = db.get_header_ci(getattr(handler, "headers", None), "X-Tenant-Slug").strip().lower()
    body_slug = (
        str(body.get("tenant_slug") or "").strip().lower()
        if isinstance(body, dict) and body.get("tenant_slug") is not None
        else ""
    )
    query_slug = _query_param_first(handler, query, "tenant_slug").lower()
    raw_slug = hdr_slug or body_slug or query_slug or None

    hdr_tid = db.get_header_ci(getattr(handler, "headers", None), "X-Tenant-Id").strip()
    body_tid = (
        str(body.get("tenant_id") or "").strip()
        if isinstance(body, dict) and body.get("tenant_id") is not None
        else ""
    )
    query_tid = _query_param_first(handler, query, "tenant_id")

    if principal.is_admin():
        return True, raw_slug, (body_tid or query_tid or None)

    bound_tid = str(principal.tenant_id or "").strip()
    if not bound_tid:
        _send_json_compat(
            handler,
            403,
            {
                "error": "FORBIDDEN_TENANT_SCOPE",
                "message": "Authenticated principal is missing a tenant scope.",
            },
            send_body=send_body,
        )
        return False, None, None

    bound_lower = bound_tid.lower()
    canonical_slug = extract_canonical_tenant_slug(bound_tid)
    for cand_slug in (hdr_slug, body_slug, query_slug):
        if cand_slug and not matches_principal_tenant_slug(cand_slug, bound_tid):
            _send_json_compat(
                handler,
                403,
                {
                    "error": "FORBIDDEN_TENANT_SCOPE",
                    "message": "Requested tenant slug does not match authenticated tenant.",
                    "tenant_id": bound_tid,
                },
                send_body=send_body,
            )
            return False, None, None

    for cand_tid in (body_tid, query_tid, hdr_tid):
        if cand_tid and cand_tid.lower() != bound_lower:
            _send_json_compat(
                handler,
                403,
                {
                    "error": "FORBIDDEN_TENANT_SCOPE",
                    "message": "Requested tenant_id does not match authenticated tenant.",
                    "tenant_id": bound_tid,
                },
                send_body=send_body,
            )
            return False, None, None

    if raw_slug:
        derived_slug: str | None = (
            canonical_slug if (canonical_slug is not None and raw_slug == canonical_slug) else bound_lower
        )
    else:
        derived_slug = None
    return True, derived_slug, bound_tid


def is_white_label_locked(
    handler: Any,
    *,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    entity: str | None = None,
) -> bool:
    """Return True when server-side avenue/tenant policy requires white_label=True."""
    principal = db.get_handler_principal(handler)
    has_non_wl_avenue = principal.is_admin() or any(
        principal.can_access_avenue(avenue) for avenue in _NON_WHITELABEL_AVENUES
    )
    if not has_non_wl_avenue:
        return True

    clean_slug = str(tenant_slug or "").strip().lower()
    if clean_slug:
        return True

    clean_tid = str(tenant_id or "").strip().lower()
    if not principal.is_admin() and clean_tid and clean_tid not in _DEFAULT_TENANT_IDS:
        return True

    if entity is not None and str(entity).strip():
        try:
            if branding.resolve_entity_key(str(entity).strip(), white_label=False) == "it_whitelabel":
                return True
        except ValueError:
            pass

    return False


def resolve_effective_white_label(
    handler: Any,
    *,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    entity: str | None = None,
    requested_white_label: Any = None,
    default_white_label: bool = False,
) -> bool:
    """Derive effective white_label flag from server-side avenue and tenant policy."""
    if is_white_label_locked(
        handler,
        tenant_id=tenant_id,
        tenant_slug=tenant_slug,
        entity=entity,
    ):
        return True
    if requested_white_label is None:
        return bool(default_white_label)
    return bool(requested_white_label)


@dataclass(frozen=True)
class StagePostContext:
    """Validated request context returned by prepare_stage_post_request for stage POST routes."""

    body: dict[str, Any]
    tenant_id: str
    matter_id: str
    state: dict[str, Any]
    revision: str | None = None
    matter_scoped: bool = True
    tenant_slug: str | None = None
    brand_tenant_id: str | None = None


def prepare_stage_post_request(
    handler: Any,
    body: dict[str, Any],
    *,
    route_key: str,
    check_avenue_access: bool = False,
    validate_state_revision: bool = False,
    require_matter_state: bool = True,
    resolve_brand_scope: bool = False,
    pre_tenant_check: Callable[[dict[str, Any]], bool] | None = None,
    post_tenant_check: Callable[[dict[str, Any], str], bool] | None = None,
    in_lock_check: Callable[[dict[str, Any], str, dict[str, Any]], bool] | None = None,
) -> StagePostContext | None:
    """Run the standard fail-closed stage POST preamble and return a StagePostContext or None.

    Execution order:
      1. db.require_write
      2. stage_guards.strip_untrusted_bypass_keys
      3. Optional pre_tenant_check(clean_body)
      4. resolve_tenant_or_400
      5. Optional resolve_brand_tenant_scope (when resolve_brand_scope=True) and post_tenant_check
      6. validate_optional_matter_id
      7. If require_matter_state=False and matter_id is absent, return unscoped context without locking
      8. db.check_matter_access
      9. Optional db.require_avenue_access (when check_avenue_access=True and body['entity'] is not None)
     10. Under db.STATE_LOCK: db.get_state, doc_helpers.validate_matter_id,
         optional doc_helpers.validate_revision, stage_guards.check_route_preconditions,
         and optional in_lock_check(state, matter_id, clean_body).
    """
    if not db.require_write(handler):
        return None
    clean_body = stage_guards.strip_untrusted_bypass_keys(body)
    if pre_tenant_check is not None and not pre_tenant_check(clean_body):
        return None
    tenant_id = resolve_tenant_or_400(handler, body=clean_body)
    if tenant_id is None:
        return None
    tenant_slug: str | None = None
    brand_tenant_id: str | None = None
    if resolve_brand_scope:
        ok_scope, tenant_slug, brand_tenant_id = resolve_brand_tenant_scope(handler, clean_body)
        if not ok_scope:
            return None
    if post_tenant_check is not None and not post_tenant_check(clean_body, tenant_id):
        return None
    ok_mid, req_mid = validate_optional_matter_id(handler, clean_body)
    if not ok_mid:
        return None
    if not require_matter_state and req_mid is None:
        return StagePostContext(
            body=clean_body,
            tenant_id=tenant_id,
            matter_id="",
            state={},
            revision=None,
            matter_scoped=False,
            tenant_slug=tenant_slug,
            brand_tenant_id=brand_tenant_id,
        )
    ok_access, scoped_mid = db.check_matter_access(handler, req_mid)
    if not ok_access:
        return None
    if (
        check_avenue_access
        and clean_body.get("entity") is not None
        and not db.require_avenue_access(handler, str(clean_body.get("entity")))
    ):
        return None
    rev: str | None = None
    try:
        with db.STATE_LOCK:
            state = db.get_state(tenant_id, scoped_mid)
            try:
                mid = doc_helpers.validate_matter_id(state["matter_id"])
            except ValueError:
                handler._send_json(
                    400,
                    {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))},
                )
                return None
            if validate_state_revision:
                try:
                    rev = doc_helpers.validate_revision(state.get("revision", "v1.1"))
                except ValueError:
                    handler._send_json(
                        400,
                        {"error": "invalid_revision", "revision": str(state.get("revision"))},
                    )
                    return None
            ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                route_key, state, matter_id=mid
            )
            if not ok_guard:
                handler._send_json(guard_code, guard_err)
                return None
            if in_lock_check is not None and not in_lock_check(state, mid, clean_body):
                return None
    except LookupError:
        handler._send_json(
            404,
            {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid},
        )
        return None
    return StagePostContext(
        body=clean_body,
        tenant_id=tenant_id,
        matter_id=mid,
        state=state,
        revision=rev,
        matter_scoped=True,
        tenant_slug=tenant_slug,
        brand_tenant_id=brand_tenant_id,
    )
