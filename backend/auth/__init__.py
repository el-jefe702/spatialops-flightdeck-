"""OIDC RS256 JWT verification, AuthPrincipal extraction, and tenant/avenue RBAC helpers.

Pure Python standard library implementation (no third-party crypto packages).
"""
from __future__ import annotations

import base64
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import branding

logger = logging.getLogger(__name__)

ALLOWED_ROLES = frozenset(
    {
        "internal_admin",
        "tenant_admin",
        "tenant_operator",
        "tenant_viewer",
        "m2m_worker",
    }
)
WRITE_ROLES = frozenset({"internal_admin", "tenant_admin", "tenant_operator", "m2m_worker"})
INTERNAL_ADMIN_PATHS = frozenset(
    {
        "/api/rsi/run",
        "/api/rsi/status",
        "/api/esp32/hud",
        "/api/ollama/tags",
        "/api/ollama/embeddings",
        "/api/ollama/chat",
    }
)
DEFAULT_INTERNAL_TENANT_ID = "spatialops-internal"
DEFAULT_MAX_OIDC_TOKEN_LIFETIME = 900.0  # 15 minutes


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode((segment + pad).encode("ascii"))


def is_internal_admin_path(path: str) -> bool:
    """Return True if the normalized API path is restricted to role=internal_admin."""
    clean = (path or "").split("?", 1)[0].rstrip("/") or "/"
    if clean in INTERNAL_ADMIN_PATHS:
        return True
    if clean == "/api/ollama" or clean.startswith("/api/ollama/"):
        return True
    return False


def _normalize_avenue(raw: Any) -> Optional[str]:
    s = str(raw or "").strip()
    if not s:
        return None
    if s == "*":
        return "*"
    try:
        return branding.resolve_entity_key(s, white_label=False)
    except ValueError:
        return None


def _parse_avenues_claim(raw: Any) -> Tuple[Optional[Tuple[str, ...]], bool]:
    """Parse allowed_avenues claim into canonical brand keys.

    Returns (avenues_tuple_or_None, was_present).
    """
    if raw is None:
        return None, False
    items: List[Any]
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        return (), True

    resolved: List[str] = []
    for item in items:
        norm = _normalize_avenue(item)
        if norm and norm not in resolved:
            resolved.append(norm)
    return tuple(resolved), True


def _extract_claim(payload: Dict[str, Any], name: str, namespace: str = "") -> Any:
    if name in payload and payload[name] is not None:
        return payload[name]
    ns = (namespace or "").strip().rstrip("/")
    if ns:
        ns_key = f"{ns}/{name}"
        if ns_key in payload and payload[ns_key] is not None:
            return payload[ns_key]
    for fallback_prefix in ("https://flightdeck.spatialops.io/", "https://spatialops.io/"):
        key = f"{fallback_prefix}{name}"
        if key in payload and payload[key] is not None:
            return payload[key]
    return None


@dataclass(frozen=True)
class AuthPrincipal:
    """Verified caller identity and authorization scope extracted from a JWT or token."""

    user_id: str
    tenant_id: str
    role: str
    allowed_avenues: Tuple[str, ...]
    auth_source: str = "oidc"
    claims: Dict[str, Any] = field(default_factory=dict)

    def is_internal_admin(self) -> bool:
        return self.role == "internal_admin"

    def can_write(self) -> bool:
        return self.role in WRITE_ROLES

    def can_access_avenue(self, entity: Optional[str]) -> bool:
        if self.is_internal_admin():
            return True
        if "*" in self.allowed_avenues:
            return True
        if not self.allowed_avenues:
            return False
        try:
            entity_key = branding.resolve_entity_key(entity, white_label=False)
        except ValueError:
            return False
        return entity_key in self.allowed_avenues

    def can_access_tenant(self, tenant_id: Optional[str]) -> bool:
        if self.is_internal_admin():
            return True
        if not self.tenant_id or not tenant_id:
            return False
        return str(tenant_id).strip() == self.tenant_id

    def allowed_entity_names(self, all_entities: Iterable[str]) -> Tuple[str, ...]:
        """Expand allowed_avenues canonical keys into matching UI/DB entity names."""
        if self.is_internal_admin() or "*" in self.allowed_avenues:
            return tuple(all_entities)
        matched: List[str] = []
        for ent in all_entities:
            if self.can_access_avenue(ent):
                matched.append(ent)
        return tuple(matched)

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "role": self.role,
            "allowed_avenues": list(self.allowed_avenues),
            "auth_source": self.auth_source,
        }


def is_oidc_configured() -> bool:
    """Return True when OIDC verification env vars are configured."""
    issuer = os.environ.get("OIDC_ISSUER", "").strip()
    jwks_url = os.environ.get("OIDC_JWKS_URL", "").strip()
    audience = os.environ.get("OIDC_AUDIENCE", "").strip()
    return bool((issuer or jwks_url) and audience)


def get_public_oidc_config() -> Dict[str, Any]:
    """Return non-secret OIDC client configuration for browser PKCE login."""
    issuer = os.environ.get("OIDC_ISSUER", "").strip().rstrip("/")
    client_id = os.environ.get("OIDC_CLIENT_ID", "").strip()
    audience = os.environ.get("OIDC_AUDIENCE", "").strip()
    authorize_url = os.environ.get("OIDC_AUTHORIZE_URL", "").strip()
    token_url = os.environ.get("OIDC_TOKEN_URL", "").strip()
    redirect_uri = os.environ.get("OIDC_REDIRECT_URI", "").strip()
    scopes = os.environ.get("OIDC_SCOPES", "openid profile email offline_access").strip()
    if issuer and not authorize_url:
        authorize_url = f"{issuer}/authorize"
    if issuer and not token_url:
        token_url = f"{issuer}/oauth/token"
    enabled = bool(is_oidc_configured() and client_id and authorize_url and token_url)
    return {
        "enabled": enabled,
        "issuer": issuer,
        "client_id": client_id,
        "audience": audience,
        "authorize_url": authorize_url,
        "token_url": token_url,
        "redirect_uri": redirect_uri,
        "scopes": scopes,
    }


def verify_rs256_jwt(
    token: str,
    *,
    jwks_url: str,
    expected_auds: Sequence[str],
    expected_issuer: str = "",
    leeway: float = 30.0,
    max_lifetime_seconds: Optional[float] = None,
    fetch_jwks_fn: Callable[[str, bool], List[Dict[str, Any]]],
    verify_sig_fn: Callable[[bytes, bytes, Dict[str, Any]], bool],
    now: Optional[float] = None,
    label: str = "JWT",
) -> Tuple[bool, Optional[Dict[str, Any]], str]:
    """Cryptographically verify an RS256 JWT and return (valid, payload, reason)."""
    raw_tok = str(token or "").strip()
    parts = raw_tok.split(".")
    if len(parts) != 3 or not all(parts):
        return False, None, f"Malformed {label}."

    if not jwks_url or not expected_auds:
        return False, None, f"{label} verification is not configured."

    try:
        header = json.loads(_b64url_decode(parts[0]).decode("utf-8"))
        payload = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
        sig_bytes = _b64url_decode(parts[2])
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.debug("Failed to decode %s: %s", label, exc)
        return False, None, f"Failed to decode {label}."

    if not isinstance(header, dict) or not isinstance(payload, dict):
        return False, None, f"Invalid {label} structure."
    if header.get("alg") != "RS256":
        return False, None, f"Unsupported {label} algorithm."

    ts = time.time() if now is None else float(now)

    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or isinstance(exp, bool):
        return False, None, f"{label} missing exp claim."
    if ts > float(exp) + leeway:
        return False, None, f"{label} has expired."

    nbf = payload.get("nbf")
    if nbf is not None:
        if not isinstance(nbf, (int, float)) or isinstance(nbf, bool):
            return False, None, f"{label} has invalid nbf claim."
        if ts + leeway < float(nbf):
            return False, None, f"{label} is not yet valid."

    iat = payload.get("iat")
    if iat is not None:
        if not isinstance(iat, (int, float)) or isinstance(iat, bool):
            return False, None, f"{label} has invalid iat claim."

    if max_lifetime_seconds is not None and max_lifetime_seconds > 0:
        if iat is not None:
            lifetime = float(exp) - float(iat)
        else:
            lifetime = float(exp) - ts
        if lifetime > max_lifetime_seconds + leeway:
            return (
                False,
                None,
                f"{label} lifetime exceeds maximum allowed duration ({int(max_lifetime_seconds)}s).",
            )

    aud_claim = payload.get("aud")
    if isinstance(aud_claim, str):
        aud_list = [aud_claim]
    elif isinstance(aud_claim, list):
        aud_list = [str(a) for a in aud_claim]
    else:
        aud_list = []
    if not any(a in expected_auds for a in aud_list):
        return False, None, f"{label} audience mismatch."

    if expected_issuer:
        norm_expected_iss = expected_issuer.strip().rstrip("/")
        iss_claim = str(payload.get("iss") or "").strip().rstrip("/")
        if iss_claim != norm_expected_iss:
            return False, None, f"{label} issuer mismatch."

    kid = header.get("kid")
    try:
        keys = fetch_jwks_fn(jwks_url, False)
    except Exception as exc:
        return False, None, f"Unable to fetch {label} JWKS: {exc}"

    candidates = [k for k in keys if isinstance(k, dict) and (not kid or k.get("kid") == kid)]
    if not candidates and kid:
        try:
            keys = fetch_jwks_fn(jwks_url, True)
            candidates = [k for k in keys if isinstance(k, dict) and k.get("kid") == kid]
        except Exception as exc:
            return False, None, f"Unable to refresh {label} JWKS: {exc}"

    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    for jwk in candidates:
        if verify_sig_fn(signing_input, sig_bytes, jwk):
            return True, payload, ""
    return False, None, f"{label} signature verification failed."


def extract_oidc_principal(payload: Dict[str, Any]) -> Tuple[Optional[AuthPrincipal], str]:
    """Extract and validate AuthPrincipal from verified OIDC JWT claims (fail-closed)."""
    namespace = os.environ.get("OIDC_CLAIM_NAMESPACE", "").strip()
    user_id = str(payload.get("sub") or payload.get("email") or "").strip()
    if not user_id:
        return None, "OIDC JWT missing sub claim."

    raw_role = _extract_claim(payload, "role", namespace)
    if raw_role is None:
        raw_role = payload.get("org_role")
    role = str(raw_role or "").strip()
    if role not in ALLOWED_ROLES:
        return None, f"OIDC JWT missing or unsupported role claim ({role!r})."

    raw_tenant = _extract_claim(payload, "tenant_id", namespace)
    if raw_tenant is None:
        raw_tenant = payload.get("org_id")
    tenant_id = str(raw_tenant or "").strip()
    if not tenant_id:
        if role == "internal_admin":
            tenant_id = DEFAULT_INTERNAL_TENANT_ID
        else:
            return None, "OIDC JWT missing tenant_id claim."

    raw_avenues = _extract_claim(payload, "allowed_avenues", namespace)
    parsed_avenues, was_present = _parse_avenues_claim(raw_avenues)
    if was_present:
        avenues = parsed_avenues or ()
        if not avenues and role != "internal_admin":
            return None, "OIDC JWT allowed_avenues claim contains no valid avenues."
    elif role == "internal_admin":
        avenues = ("*",)
    else:
        default_env = os.environ.get("OIDC_DEFAULT_TENANT_AVENUES", "it_whitelabel").strip()
        default_parsed, _ = _parse_avenues_claim(default_env)
        avenues = default_parsed or ()
        if not avenues:
            return None, "OIDC JWT missing allowed_avenues claim."

    return (
        AuthPrincipal(
            user_id=user_id,
            tenant_id=tenant_id,
            role=role,
            allowed_avenues=avenues,
            auth_source="oidc",
            claims=dict(payload),
        ),
        "",
    )


def extract_cf_access_principal(payload: Dict[str, Any]) -> AuthPrincipal:
    """Extract AuthPrincipal from verified Cloudflare Access JWT claims."""
    user_id = str(payload.get("sub") or payload.get("email") or "cf-access-user").strip()
    raw_role = str(payload.get("role") or "").strip()
    role = raw_role if raw_role in ALLOWED_ROLES else "internal_admin"
    tenant_id = str(payload.get("tenant_id") or DEFAULT_INTERNAL_TENANT_ID).strip()
    parsed_avenues, was_present = _parse_avenues_claim(payload.get("allowed_avenues"))
    if was_present and parsed_avenues is not None:
        avenues = parsed_avenues
    else:
        avenues = ("*",) if role == "internal_admin" else ("it_whitelabel",)
    return AuthPrincipal(
        user_id=user_id,
        tenant_id=tenant_id,
        role=role,
        allowed_avenues=avenues,
        auth_source="cf_access",
        claims=dict(payload),
    )


def get_handler_principal(handler: Any) -> Optional[AuthPrincipal]:
    """Safely read AuthPrincipal attached to an HTTP handler instance."""
    principal = getattr(handler, "auth_principal", None)
    return principal if isinstance(principal, AuthPrincipal) else None


def require_internal_admin(handler: Any, *, send_body: bool = True) -> bool:
    """Enforce internal_admin role on internal operational routes (defense-in-depth).

    Returns True if permitted, or sends HTTP 403 and returns False.
    """
    principal = get_handler_principal(handler)
    if principal is None or principal.is_internal_admin():
        return True
    handler._send_json(
        403,
        {
            "error": "FORBIDDEN",
            "message": "This endpoint requires role=internal_admin.",
            "role": principal.role,
        },
        send_body=send_body,
    )
    return False


def authorize_write(handler: Any) -> bool:
    """Reject read-only principals (e.g. tenant_viewer) on mutating routes."""
    principal = get_handler_principal(handler)
    if principal is None or principal.can_write():
        return True
    handler._send_json(
        403,
        {
            "error": "FORBIDDEN",
            "message": f"Role '{principal.role}' does not have write permission.",
        },
    )
    return False


def authorize_avenue(handler: Any, entity: Optional[str], *, send_body: bool = True) -> bool:
    """Verify the principal is permitted to operate on the given entity/avenue."""
    principal = get_handler_principal(handler)
    if principal is None or principal.is_internal_admin():
        return True
    if not principal.can_access_avenue(entity):
        handler._send_json(
            403,
            {
                "error": "AVENUE_FORBIDDEN",
                "message": f"Principal is not authorized for avenue '{entity}'.",
                "allowed_avenues": list(principal.allowed_avenues),
            },
            send_body=send_body,
        )
        return False
    return True


def authorize_matter(
    handler: Any,
    matter: Optional[Dict[str, Any]],
    *,
    require_write: bool = False,
    send_body: bool = True,
) -> bool:
    """Verify the principal owns the matter's tenant_id and is allowed its avenue."""
    principal = get_handler_principal(handler)
    if principal is None:
        return True
    if require_write and not principal.can_write():
        handler._send_json(
            403,
            {
                "error": "FORBIDDEN",
                "message": f"Role '{principal.role}' does not have write permission.",
            },
            send_body=send_body,
        )
        return False
    if principal.is_internal_admin() or matter is None:
        return True
    matter_tenant = matter.get("tenant_id")
    if not principal.can_access_tenant(matter_tenant):
        handler._send_json(
            403,
            {
                "error": "TENANT_FORBIDDEN",
                "message": "Access to another tenant's matter is forbidden.",
            },
            send_body=send_body,
        )
        return False
    if not principal.can_access_avenue(matter.get("entity")):
        handler._send_json(
            403,
            {
                "error": "AVENUE_FORBIDDEN",
                "message": f"Principal is not authorized for matter avenue '{matter.get('entity')}'.",
            },
            send_body=send_body,
        )
        return False
    return True


def scoped_tenant_id(handler: Any) -> Optional[str]:
    """Return tenant_id for non-admin principals, or None for unscoped internal_admin."""
    principal = get_handler_principal(handler)
    if principal is None or principal.is_internal_admin():
        return None
    return principal.tenant_id
