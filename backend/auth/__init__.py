"""OIDC RS256 JWT verification, AuthPrincipal extraction, and internal-admin path checks.

Pure Python standard library implementation (no third-party crypto packages).
"""
from __future__ import annotations

import base64
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Sequence, Tuple

import branding
import db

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
INTERNAL_ADMIN_PATHS = frozenset(
    {
        "/api/rsi/run",
        "/api/rsi/status",
        "/api/esp32/hud",
        "/api/ollama/tags",
        "/api/ollama/embeddings",
        "/api/ollama/chat",
        "/api/diagnostics/export",
        "/api/diagnostics/replay-pending",
    }
)
DEFAULT_INTERNAL_TENANT_ID = "spatialops-internal"
DEFAULT_MAX_OIDC_TOKEN_LIFETIME = 900.0  # 15 minutes
DEFAULT_MAX_CF_ACCESS_TOKEN_LIFETIME = 86400.0  # 24 hours


def b64url_decode(segment: str) -> bytes:
    pad = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode((segment + pad).encode("ascii"))


def is_internal_admin_path(path: str) -> bool:
    """Return True if the normalized API path is restricted to role=internal_admin."""
    clean = (path or "").split("?", 1)[0].rstrip("/") or "/"
    if clean in INTERNAL_ADMIN_PATHS:
        return True
    if clean == "/api/ollama" or clean.startswith("/api/ollama/"):
        return True
    if clean == "/api/diagnostics" or clean.startswith("/api/diagnostics/"):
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


if TYPE_CHECKING:
    from backend.db import AuthPrincipal
else:
    AuthPrincipal = db.AuthPrincipal


OIDC_TOKEN_PROXY_PATH = "/api/auth/oidc/token"
_OIDC_DISCOVERY_LOCK = threading.Lock()
_OIDC_DISCOVERY_CACHE: Dict[str, Dict[str, Any]] = {}


def reset_oidc_discovery_cache() -> None:
    """Clear all cached OIDC discovery metadata."""
    with _OIDC_DISCOVERY_LOCK:
        _OIDC_DISCOVERY_CACHE.clear()


def _parse_positive_float_env(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
        return val if val > 0 else default
    except ValueError:
        logger.debug("Invalid float for %s=%r; using default %s", name, raw, default)
        return default


def _is_http_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    s = value.strip()
    if not s:
        return False
    parsed = urllib.parse.urlsplit(s)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def discover_oidc_metadata(
    issuer: str,
    *,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """Fetch and cache OIDC provider metadata from {issuer}/.well-known/openid-configuration."""
    norm_issuer = str(issuer or "").strip().rstrip("/")
    if not _is_http_url(norm_issuer):
        return {}
    now = time.time()
    ttl = _parse_positive_float_env("OIDC_DISCOVERY_TTL", 300.0)
    with _OIDC_DISCOVERY_LOCK:
        cached = _OIDC_DISCOVERY_CACHE.get(norm_issuer)
        if not force_refresh and cached and now < float(cached.get("expires_at", 0.0)):
            return dict(cached.get("metadata") or {})

    discovery_url = f"{norm_issuer}/.well-known/openid-configuration"
    timeout = _parse_positive_float_env("OIDC_DISCOVERY_TIMEOUT", 5.0)
    req = urllib.request.Request(
        discovery_url,
        headers={"Accept": "application/json", "User-Agent": "SpatialOpsFlightDeck/1.2"},
        method="GET",
    )
    metadata: Dict[str, Any] = {}
    cache_ttl = min(ttl, 30.0)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            parsed = json.loads(resp.read().decode("utf-8"))
        if isinstance(parsed, dict):
            metadata = parsed
            cache_ttl = max(10.0, ttl)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
        logger.debug("OIDC discovery failed for %s: %s: %s", discovery_url, type(exc).__name__, exc)

    with _OIDC_DISCOVERY_LOCK:
        _OIDC_DISCOVERY_CACHE[norm_issuer] = {
            "expires_at": time.time() + cache_ttl,
            "metadata": dict(metadata),
        }
    return metadata


def _fallback_oidc_endpoint(issuer: str, kind: str) -> str:
    norm_issuer = str(issuer or "").strip().rstrip("/")
    if not norm_issuer:
        return ""
    is_keycloak = "/realms/" in norm_issuer
    if kind == "authorize":
        return f"{norm_issuer}/protocol/openid-connect/auth" if is_keycloak else f"{norm_issuer}/authorize"
    if kind == "token":
        return f"{norm_issuer}/protocol/openid-connect/token" if is_keycloak else f"{norm_issuer}/oauth/token"
    if kind == "jwks":
        return f"{norm_issuer}/protocol/openid-connect/certs" if is_keycloak else f"{norm_issuer}/.well-known/jwks.json"
    return ""


def _resolve_single_oidc_endpoint(
    env_var: str,
    discovery_key: str,
    fallback_kind: str,
    issuer: Optional[str] = None,
) -> str:
    explicit = os.environ.get(env_var, "").strip()
    if explicit:
        return explicit
    norm_issuer = (
        str(issuer).strip().rstrip("/")
        if issuer is not None
        else os.environ.get("OIDC_ISSUER", "").strip().rstrip("/")
    )
    if not norm_issuer:
        return ""
    meta = discover_oidc_metadata(norm_issuer)
    discovered = meta.get(discovery_key)
    if _is_http_url(discovered):
        return str(discovered).strip()
    return _fallback_oidc_endpoint(norm_issuer, fallback_kind)


def resolve_oidc_authorize_url(issuer: Optional[str] = None) -> str:
    """Resolve OIDC authorization endpoint from env override, discovery, or IdP fallback."""
    return _resolve_single_oidc_endpoint("OIDC_AUTHORIZE_URL", "authorization_endpoint", "authorize", issuer=issuer)


def resolve_oidc_token_url(issuer: Optional[str] = None) -> str:
    """Resolve upstream OIDC token endpoint from env override, discovery, or IdP fallback."""
    return _resolve_single_oidc_endpoint("OIDC_TOKEN_URL", "token_endpoint", "token", issuer=issuer)


def resolve_oidc_jwks_url(issuer: Optional[str] = None) -> str:
    """Resolve OIDC JWKS endpoint from env override, discovery, or IdP fallback."""
    return _resolve_single_oidc_endpoint("OIDC_JWKS_URL", "jwks_uri", "jwks", issuer=issuer)


def resolve_same_origin_redirect_uri(configured_redirect_uri: str, request_origin: str = "") -> str:
    """Return a same-origin redirect_uri when unset or when configured URI belongs to another origin."""
    configured = str(configured_redirect_uri or "").strip()
    req_orig = str(request_origin or "").strip().rstrip("/")
    req_parts = urllib.parse.urlsplit(req_orig) if req_orig else None
    has_req_origin = bool(req_parts and req_parts.scheme in ("http", "https") and req_parts.netloc)
    if configured:
        cfg_parts = urllib.parse.urlsplit(configured)
        if not has_req_origin:
            return configured
        assert req_parts is not None
        if (
            cfg_parts.scheme.lower() == req_parts.scheme.lower()
            and cfg_parts.netloc.lower() == req_parts.netloc.lower()
        ):
            return configured
        path = cfg_parts.path or "/"
        return f"{req_parts.scheme}://{req_parts.netloc}{path}"
    if has_req_origin and req_parts is not None:
        return f"{req_parts.scheme}://{req_parts.netloc}/"
    return ""


def is_oidc_configured() -> bool:
    """Return True when OIDC verification env vars are configured."""
    issuer = os.environ.get("OIDC_ISSUER", "").strip().rstrip("/")
    audience = os.environ.get("OIDC_AUDIENCE", "").strip()
    return bool(issuer and audience)


def get_public_oidc_config(request_origin: str = "") -> Dict[str, Any]:
    """Return non-secret OIDC client configuration for browser PKCE login."""
    issuer = os.environ.get("OIDC_ISSUER", "").strip().rstrip("/")
    client_id = os.environ.get("OIDC_CLIENT_ID", "").strip()
    audience = os.environ.get("OIDC_AUDIENCE", "").strip()
    authorize_url = resolve_oidc_authorize_url(issuer)
    upstream_token_url = resolve_oidc_token_url(issuer)
    redirect_uri = resolve_same_origin_redirect_uri(
        os.environ.get("OIDC_REDIRECT_URI", "").strip(),
        request_origin=request_origin,
    )
    scopes = os.environ.get("OIDC_SCOPES", "openid profile email offline_access").strip()
    enabled = bool(is_oidc_configured() and client_id and authorize_url and upstream_token_url)
    return {
        "enabled": enabled,
        "issuer": issuer,
        "client_id": client_id,
        "audience": audience,
        "authorize_url": authorize_url,
        "token_url": OIDC_TOKEN_PROXY_PATH if upstream_token_url else "",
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

    norm_expected_iss = str(expected_issuer or "").strip().rstrip("/")
    if not jwks_url or not expected_auds or not norm_expected_iss:
        return False, None, f"{label} verification is not configured."

    try:
        header = json.loads(b64url_decode(parts[0]).decode("utf-8"))
        payload = json.loads(b64url_decode(parts[1]).decode("utf-8"))
        sig_bytes = b64url_decode(parts[2])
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

    raw_iss = payload.get("iss")
    if not isinstance(raw_iss, str) or not raw_iss.strip():
        return False, None, f"{label} missing iss claim."
    iss_claim = raw_iss.strip().rstrip("/")
    if iss_claim != norm_expected_iss:
        return False, None, f"{label} issuer mismatch."

    kid = header.get("kid")
    try:
        keys = fetch_jwks_fn(jwks_url, False)
    except Exception as exc:
        logger.warning("Unable to fetch %s JWKS: %s: %s", label, type(exc).__name__, exc)
        return False, None, f"Unable to fetch {label} JWKS: {exc}"

    candidates = [k for k in keys if isinstance(k, dict) and (not kid or k.get("kid") == kid)]
    if not candidates and kid:
        try:
            keys = fetch_jwks_fn(jwks_url, True)
            candidates = [k for k in keys if isinstance(k, dict) and k.get("kid") == kid]
        except Exception as exc:
            logger.warning("Unable to refresh %s JWKS: %s: %s", label, type(exc).__name__, exc)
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
            auth_method="oidc",
            email=str(payload.get("email") or "").strip().lower(),
            claims=dict(payload),
        ),
        "",
    )
