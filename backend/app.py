#!/usr/bin/env python3
"""
SpatialOps Flight Deck -- Live Telemetry, Multi-Matter SQLite WAL & RSI Control API
Listens on 127.0.0.1:8081 inside the FlightDeck container (reverse-proxied by Nginx at /api/*).
Enforces defense-in-depth Cloudflare Access JWT assertion check on tunnel requests.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(SCRIPT_DIR))
sys.path.insert(0, SCRIPT_DIR)
sys.path.insert(0, os.path.join(PROJECT_DIR, "scripts"))

import auth  # noqa: E402
import db  # noqa: E402
import integrations  # noqa: E402
import ollama_helpers  # noqa: E402
import print_pack  # noqa: E402
import routes_get  # noqa: E402
import routes_stage01  # noqa: E402
import routes_stage02  # noqa: E402
import routes_stage02c_04  # noqa: E402

AuthPrincipal = auth.AuthPrincipal
STATE_LOCK = db.STATE_LOCK
_JWKS_LOCK = threading.Lock()
_JWKS_CACHE: Dict[str, Any] = {"url": "", "expires_at": 0.0, "keys": []}
_JWKS_CACHE_BY_URL: Dict[str, Dict[str, Any]] = {}
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")
MAX_JSON_BODY_BYTES = 20_971_520


def reset_jwks_cache() -> None:
    """Clear all cached JWKS entries (Cloudflare Access and OIDC)."""
    with _JWKS_LOCK:
        _JWKS_CACHE["url"] = ""
        _JWKS_CACHE["expires_at"] = 0.0
        _JWKS_CACHE["keys"] = []
        _JWKS_CACHE_BY_URL.clear()


def reset_cf_jwks_cache() -> None:
    """Clear the cached Cloudflare Access and OIDC JWKS (used by unit tests)."""
    reset_jwks_cache()


def _get_header(headers: Any, name: str) -> str:
    """Case-insensitive header lookup supporting both HTTPMessage and plain dicts."""
    if headers is None:
        return ""
    val = headers.get(name)
    if val is not None:
        return str(val).strip()
    target = name.lower()
    if hasattr(headers, "items"):
        for k, v in headers.items():
            if str(k).lower() == target and v is not None:
                return str(v).strip()
    return ""


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode((segment + pad).encode("ascii"))


def _normalize_cf_team_domain(raw: str) -> str:
    dom = str(raw or "").strip()
    if dom.startswith("https://"):
        dom = dom[len("https://"):]
    elif dom.startswith("http://"):
        dom = dom[len("http://"):]
    return dom.rstrip("/")


def _fetch_jwks(
    jwks_url: str,
    force_refresh: bool = False,
    *,
    ttl_env: str = "OIDC_JWKS_TTL",
    timeout_env: str = "OIDC_JWKS_TIMEOUT",
    provider_label: str = "OIDC",
) -> List[Dict[str, Any]]:
    now = time.time()
    ttl = float(os.environ.get(ttl_env, os.environ.get("CF_ACCESS_JWKS_TTL", "300")))
    with _JWKS_LOCK:
        cached = _JWKS_CACHE_BY_URL.get(jwks_url)
        if not force_refresh and cached and now < cached["expires_at"] and cached["keys"]:
            return list(cached["keys"])

    req = urllib.request.Request(
        jwks_url,
        headers={"Accept": "application/json", "User-Agent": "SpatialOpsFlightDeck/1.2"},
        method="GET",
    )
    timeout = float(os.environ.get(timeout_env, os.environ.get("CF_ACCESS_JWKS_TIMEOUT", "5.0")))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    keys = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(keys, list):
        raise ValueError(f"Invalid JWKS payload from {provider_label}")
    expires_at = time.time() + max(10.0, ttl)
    with _JWKS_LOCK:
        _JWKS_CACHE_BY_URL[jwks_url] = {"expires_at": expires_at, "keys": keys}
        _JWKS_CACHE["url"] = jwks_url
        _JWKS_CACHE["expires_at"] = expires_at
        _JWKS_CACHE["keys"] = keys
    return list(keys)


def _fetch_cf_jwks(jwks_url: str, force_refresh: bool = False) -> List[Dict[str, Any]]:
    return _fetch_jwks(
        jwks_url,
        force_refresh=force_refresh,
        ttl_env="CF_ACCESS_JWKS_TTL",
        timeout_env="CF_ACCESS_JWKS_TIMEOUT",
        provider_label="Cloudflare Access",
    )


def _fetch_oidc_jwks(jwks_url: str, force_refresh: bool = False) -> List[Dict[str, Any]]:
    return _fetch_jwks(
        jwks_url,
        force_refresh=force_refresh,
        ttl_env="OIDC_JWKS_TTL",
        timeout_env="OIDC_JWKS_TIMEOUT",
        provider_label="OIDC",
    )


def _verify_rs256_jwk(signing_input: bytes, signature: bytes, jwk: Dict[str, Any]) -> bool:
    """Verify an RS256 (RSASSA-PKCS1-v1_5 + SHA-256) signature using a JWK in pure stdlib."""
    if jwk.get("kty") != "RSA" or not jwk.get("n") or not jwk.get("e"):
        return False
    if jwk.get("use") not in (None, "sig"):
        return False
    try:
        n_bytes = _b64url_decode(str(jwk["n"]))
        e_bytes = _b64url_decode(str(jwk["e"]))
    except (binascii.Error, ValueError, TypeError) as exc:
        kid = jwk.get("kid") or "unknown"
        print(
            f"[flightdeck-api] JWK RSA key decode failed (kid={kid}): {type(exc).__name__}",
            file=sys.stderr,
            flush=True,
        )
        return False
    n = int.from_bytes(n_bytes, "big")
    e = int.from_bytes(e_bytes, "big")
    if n <= 0 or e < 3 or (e % 2) == 0:
        return False
    k = (n.bit_length() + 7) // 8
    if len(signature) != k:
        return False
    digest = hashlib.sha256(signing_input).digest()
    t = _SHA256_DIGEST_INFO + digest
    # RFC 8017 Section 9.2 requires at least 8 octets of 0xFF padding
    ps_len = k - len(t) - 3
    if ps_len < 8:
        return False
    s = int.from_bytes(signature, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    expected = b"\x00\x01" + (b"\xff" * ps_len) + b"\x00" + t
    return hmac.compare_digest(em, expected)


def verify_cf_access_jwt_with_principal(
    token: str, now: Optional[float] = None
) -> Tuple[bool, Optional[AuthPrincipal], str]:
    """Cryptographically verify a Cloudflare Access JWT and return (valid, principal, reason).

    Requires CF_ACCESS_AUD and either CF_ACCESS_TEAM_DOMAIN or CF_ACCESS_JWKS_URL.
    """
    team_domain = _normalize_cf_team_domain(os.environ.get("CF_ACCESS_TEAM_DOMAIN", ""))
    jwks_url = os.environ.get("CF_ACCESS_JWKS_URL", "").strip()
    if not jwks_url and team_domain:
        jwks_url = f"https://{team_domain}/cdn-cgi/access/certs"
    expected_auds = [
        a.strip() for a in os.environ.get("CF_ACCESS_AUD", "").split(",") if a.strip()
    ]
    if not jwks_url or not expected_auds:
        return (
            False,
            None,
            "Cloudflare Access JWT verification is not configured (set CF_ACCESS_TEAM_DOMAIN and CF_ACCESS_AUD).",
        )
    leeway = float(os.environ.get("CF_ACCESS_JWT_LEEWAY", "30"))
    expected_iss = f"https://{team_domain}" if team_domain else ""
    valid, payload, reason = auth.verify_rs256_jwt(
        token,
        jwks_url=jwks_url,
        expected_auds=expected_auds,
        expected_issuer=expected_iss,
        leeway=leeway,
        max_lifetime_seconds=None,
        fetch_jwks_fn=_fetch_cf_jwks,
        verify_sig_fn=_verify_rs256_jwk,
        now=now,
        label="Cloudflare Access JWT",
    )
    if not valid or payload is None:
        return False, None, reason
    return True, auth.extract_cf_access_principal(payload), ""


def verify_cf_access_jwt(token: str, now: Optional[float] = None) -> Tuple[bool, str]:
    """Cryptographically verify a Cloudflare Access JWT (RS256, exp/nbf, aud, iss)."""
    valid, _principal, reason = verify_cf_access_jwt_with_principal(token, now=now)
    return valid, reason


def verify_oidc_jwt(
    token: str, now: Optional[float] = None
) -> Tuple[bool, Optional[AuthPrincipal], str]:
    """Cryptographically verify an OIDC RS256 JWT and extract AuthPrincipal.

    Requires OIDC_AUDIENCE and either OIDC_JWKS_URL or OIDC_ISSUER.
    Enforces RS256 signature, exp/nbf, issuer, audience, short-lived max lifetime
    (default 900s / 15 min), and tenant/role/avenue claims.
    """
    issuer = os.environ.get("OIDC_ISSUER", "").strip().rstrip("/")
    jwks_url = os.environ.get("OIDC_JWKS_URL", "").strip()
    if not jwks_url and issuer:
        jwks_url = f"{issuer}/.well-known/jwks.json"
    expected_auds = [
        a.strip() for a in os.environ.get("OIDC_AUDIENCE", "").split(",") if a.strip()
    ]
    if not jwks_url or not expected_auds:
        return (
            False,
            None,
            "OIDC JWT verification is not configured (set OIDC_ISSUER/OIDC_JWKS_URL and OIDC_AUDIENCE).",
        )
    leeway = float(os.environ.get("OIDC_JWT_LEEWAY", "30"))
    raw_max_life = os.environ.get("OIDC_MAX_TOKEN_LIFETIME", str(int(auth.DEFAULT_MAX_OIDC_TOKEN_LIFETIME))).strip()
    max_lifetime = float(raw_max_life) if raw_max_life else auth.DEFAULT_MAX_OIDC_TOKEN_LIFETIME

    valid, payload, reason = auth.verify_rs256_jwt(
        token,
        jwks_url=jwks_url,
        expected_auds=expected_auds,
        expected_issuer=issuer,
        leeway=leeway,
        max_lifetime_seconds=max_lifetime if max_lifetime > 0 else None,
        fetch_jwks_fn=_fetch_oidc_jwks,
        verify_sig_fn=_verify_rs256_jwk,
        now=now,
        label="OIDC JWT",
    )
    if not valid or payload is None:
        return False, None, reason
    principal, claim_err = auth.extract_oidc_principal(payload)
    if principal is None:
        return False, None, claim_err
    return True, principal, ""


def authenticate_request(
    headers: Any, path: str
) -> Tuple[bool, int, Dict[str, str], Optional[AuthPrincipal]]:
    """Fail-closed authentication & route-level RBAC guard for /api/* routes.

    Returns (allowed, http_status, error_payload, AuthPrincipal_or_None).
    """
    clean_path = (path or "").split("?", 1)[0]
    if clean_path in {"/api/health", "/api/auth/config"}:
        return True, 200, {}, None

    def _enforce_route_rbac(principal: AuthPrincipal) -> Tuple[bool, int, Dict[str, str], Optional[AuthPrincipal]]:
        if auth.is_internal_admin_path(clean_path) and not principal.is_internal_admin():
            return (
                False,
                403,
                {
                    "error": "FORBIDDEN",
                    "message": f"Route '{clean_path}' requires role=internal_admin.",
                    "role": principal.role,
                },
                principal,
            )
        return True, 200, {}, principal

    req_tok = _get_header(headers, "X-FlightDeck-Token")
    auth_hdr = _get_header(headers, "Authorization")
    bearer_tok = auth_hdr[7:].strip() if auth_hdr.startswith("Bearer ") else ""

    expected_tok = os.environ.get("FLIGHTDECK_API_TOKEN", "").strip()
    if expected_tok:
        if (req_tok and hmac.compare_digest(req_tok, expected_tok)) or (
            bearer_tok and hmac.compare_digest(bearer_tok, expected_tok)
        ):
            return _enforce_route_rbac(
                AuthPrincipal(
                    user_id="api-token",
                    tenant_id=auth.DEFAULT_INTERNAL_TENANT_ID,
                    role="internal_admin",
                    allowed_avenues=("*",),
                    auth_source="api_token",
                )
            )

    oidc_configured = auth.is_oidc_configured()
    if bearer_tok and oidc_configured:
        valid, principal, reason = verify_oidc_jwt(bearer_tok)
        if valid and principal is not None:
            return _enforce_route_rbac(principal)
        return (
            False,
            401,
            {
                "error": "OIDC_INVALID_JWT",
                "message": reason,
            },
            None,
        )

    cf_jwt = _get_header(headers, "Cf-Access-Jwt-Assertion")
    if cf_jwt:
        valid, principal, reason = verify_cf_access_jwt_with_principal(cf_jwt)
        if valid and principal is not None:
            return _enforce_route_rbac(principal)
        return (
            False,
            403,
            {
                "error": "CF_ACCESS_INVALID_JWT",
                "message": reason,
            },
            None,
        )

    if oidc_configured:
        return (
            False,
            401,
            {
                "error": "OIDC_REQUIRED",
                "message": "Valid Authorization: Bearer OIDC JWT required for /api/* requests.",
            },
            None,
        )

    if expected_tok:
        return (
            False,
            401,
            {
                "error": "UNAUTHORIZED",
                "message": "Valid X-FlightDeck-Token, Bearer token, or Cloudflare Access JWT required.",
            },
            None,
        )

    require_cf = os.environ.get("REQUIRE_CF_ACCESS_JWT", "true").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    if require_cf:
        return (
            False,
            403,
            {
                "error": "CF_ACCESS_REQUIRED",
                "message": "Verified OIDC JWT, Cloudflare Access JWT, or FLIGHTDECK_API_TOKEN required for /api/* requests.",
            },
            None,
        )

    bind_host = os.environ.get("FLIGHTDECK_API_HOST", "127.0.0.1").strip().lower()
    if bind_host in {"127.0.0.1", "::1", "localhost"}:
        # Explicit local/test opt-out (REQUIRE_CF_ACCESS_JWT=false, no OIDC/FLIGHTDECK_API_TOKEN, loopback-only)
        return _enforce_route_rbac(
            AuthPrincipal(
                user_id="local-dev",
                tenant_id=auth.DEFAULT_INTERNAL_TENANT_ID,
                role="internal_admin",
                allowed_avenues=("*",),
                auth_source="local_dev",
            )
        )
    return (
        False,
        403,
        {
            "error": "CF_ACCESS_REQUIRED",
            "message": "Local auth opt-out is only permitted when bound to loopback.",
        },
        None,
    )


def check_request_auth(headers: Any, path: str) -> Tuple[bool, int, Dict[str, str]]:
    """Fail-closed authentication & RBAC guard for /api/* routes."""
    ok, code, err, _principal = authenticate_request(headers, path)
    return ok, code, err


class FlightDeckAPIHandler(BaseHTTPRequestHandler):
    server_version = "SpatialOpsFlightDeckAPI/1.2"
    _ollama_generate = staticmethod(ollama_helpers._ollama_generate)
    _generate_nickname = staticmethod(ollama_helpers._generate_nickname)
    _estimate_entity_quote = staticmethod(ollama_helpers._estimate_entity_quote)

    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            self.wfile.write(raw)

    def do_HEAD(self) -> None:
        self._handle_get(send_body=False)

    def _read_json_body(self) -> Optional[Dict[str, Any]]:
        raw_len = (self.headers.get("Content-Length") or "").strip()
        if not raw_len:
            return {}
        try:
            length = int(raw_len)
        except ValueError:
            print(
                f"[flightdeck-api] POST {self.path} rejected (400): invalid Content-Length header {raw_len!r}",
                file=sys.stderr,
                flush=True,
            )
            self._send_json(400, {"error": "invalid_content_length", "message": "Invalid Content-Length header."})
            return None
        if length < 0:
            print(
                f"[flightdeck-api] POST {self.path} rejected (400): negative Content-Length {length}",
                file=sys.stderr,
                flush=True,
            )
            self._send_json(400, {"error": "invalid_content_length", "message": "Content-Length must be non-negative."})
            return None
        if length == 0:
            return {}
        if length > MAX_JSON_BODY_BYTES:
            print(
                f"[flightdeck-api] POST {self.path} rejected (413): Content-Length {length} exceeds {MAX_JSON_BODY_BYTES} bytes",
                file=sys.stderr,
                flush=True,
            )
            self._send_json(
                413,
                {
                    "error": "payload_too_large",
                    "message": f"Request body exceeds maximum size of {MAX_JSON_BODY_BYTES} bytes.",
                    "max_bytes": MAX_JSON_BODY_BYTES,
                },
            )
            return None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            print(
                f"[flightdeck-api] POST {self.path} rejected (400): {type(exc).__name__}: {exc}",
                file=sys.stderr,
                flush=True,
            )
            self._send_json(400, {"error": "invalid_json", "message": "Request body must be valid UTF-8 JSON."})
            return None
        if not isinstance(data, dict):
            print(
                f"[flightdeck-api] POST {self.path} rejected (400): expected JSON object, got {type(data).__name__}",
                file=sys.stderr,
                flush=True,
            )
            self._send_json(400, {"error": "invalid_json_object", "message": "Request body must be a JSON object."})
            return None
        return data

    def do_GET(self) -> None:
        self._handle_get(send_body=True)

    def _handle_get(self, send_body: bool = True) -> None:
        ok, code, err, principal = authenticate_request(self.headers, self.path)
        self.auth_principal = principal
        if not ok:
            self._send_json(code, err, send_body=send_body)
            return
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/api/auth/config":
            self._send_json(200, auth.get_public_oidc_config(), send_body=send_body)
            return
        if parsed.path == "/api/auth/me":
            if principal is None:
                self._send_json(401, {"error": "UNAUTHORIZED", "message": "Authentication required."}, send_body=send_body)
                return
            self._send_json(200, principal.to_public_dict(), send_body=send_body)
            return
        if parsed.path == "/api/ollama/tags":
            if not auth.require_internal_admin(self, send_body=send_body):
                return
            qs = urllib.parse.parse_qs(parsed.query)
            force_refresh = (qs.get("refresh", ["0"])[0] or "0").strip() in {"1", "true", "yes"}
            status_code, result = handle_ollama_tags(force_refresh=force_refresh)
            self._send_json(status_code, result, send_body=send_body)
            return
        if print_pack.handle_get_print_pack(self, parsed.path, send_body=send_body):
            return
        routes_get.handle_get(self, send_body=send_body)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        ok, code, err, principal = authenticate_request(self.headers, path)
        self.auth_principal = principal
        if not ok:
            self._send_json(code, err)
            return
        body = self._read_json_body()
        if body is None:
            return

        if path == "/api/ollama/embeddings":
            if not auth.require_internal_admin(self):
                return
            status_code, result = handle_ollama_embeddings(body)
            self._send_json(status_code, result)
            return
        if path == "/api/ollama/chat":
            if not auth.require_internal_admin(self):
                return
            status_code, result = handle_ollama_chat(body)
            self._send_json(status_code, result)
            return
        if path == "/api/n8n/dispatch":
            status_code, result = handle_n8n_dispatch(self.headers, body)
            self._send_json(status_code, result)
            return

        if routes_stage01.handle_post_stage01(self, path, body) is not False:
            return
        if routes_stage02.handle_post_stage02(self, path, body) is not False:
            return
        if routes_stage02c_04.handle_post_stage02c_04(self, path, body) is not False:
            return
        if print_pack.handle_post_print_pack(self, path, body):
            return

        if path.startswith("/api/matters/") and path.endswith("/reinject"):
            parts = path.strip("/").split("/")
            if len(parts) == 4:
                if not auth.authorize_write(self):
                    return
                matter_id = parts[2]
                payload = body if isinstance(body, dict) else {}
                existing = db.get_matter(matter_id)
                if existing is not None and not auth.authorize_matter(self, existing, require_write=True):
                    return
                req_entity = str(payload.get("entity") or (existing["entity"] if existing else "SpatialOps"))
                if not auth.authorize_avenue(self, req_entity):
                    return
                status_code, result = handle_reinject(
                    matter_id,
                    payload,
                    tenant_id=auth.scoped_tenant_id(self),
                )
                self._send_json(status_code, result)
                return
        self._send_json(404, {"error": "not_found", "path": path})


def handle_reinject(
    matter_id: str,
    payload: Dict[str, Any],
    *,
    tenant_id: Optional[str] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Upsert a Stage 01 inference payload into a matter and advance it to the next stage."""
    import re
    from doc_helpers import validate_matter_id, validate_revision

    try:
        mid = validate_matter_id(matter_id)
    except ValueError:
        return 400, {"error": "invalid_matter_id", "matter_id": str(matter_id or "").strip()}
    body_mid = str(payload.get("matter_id") or mid).strip()
    if body_mid != mid:
        return 409, {"error": "matter_id_mismatch", "path": mid, "body": body_mid}
    raw_rev = payload.get("revision")
    if raw_rev is not None and str(raw_rev).strip() != "":
        try:
            rev = validate_revision(raw_rev)
        except ValueError:
            return 400, {"error": "invalid_revision", "revision": str(raw_rev)}
    else:
        rev = "v1.1"
    m = re.match(r"(\d{2}[a-z]?)", str(payload.get("next_stage") or "02"))
    next_code = m.group(1) if m else "02"
    specs = payload.get("locked_specs") or []
    summary = str(payload.get("inference_summary") or "")
    if specs:
        summary = summary + "\n\nLocked specs:\n" + "\n".join(f"- {s}" for s in specs)
    update: Dict[str, Any] = {
        "matter_id": mid,
        "entity": str(payload.get("entity") or "SpatialOps"),
        "nickname": str(payload.get("nickname") or ""),
        "intake_summary": summary.strip(),
        "revision": rev,
        "selectedStage": next_code,
        "discovery_json": payload,
        "gates": {"01": "LOCKED", next_code: "ACTIVE"},
        "event": f"Re-injected Stage {payload.get('source_stage', '01')} inference -> {payload.get('next_stage', next_code)}.",
    }
    with STATE_LOCK:
        state = db.update_state(update, tenant_id=tenant_id)
    return 200, {"ok": True, "matter_id": mid, "selectedStage": next_code, "state": state}


def handle_ollama_tags(force_refresh: bool = False) -> Tuple[int, Dict[str, Any]]:
    """Proxy GET /api/ollama/tags through the shared 15s circuit breaker."""
    res = ollama_helpers.get_ollama_tags(force_refresh=force_refresh)
    return (200 if res.get("ok") else 503), res


def handle_ollama_embeddings(payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """Proxy POST /api/ollama/embeddings through integrations.embed_768 (zero-egress, 15s breaker)."""
    raw_text = payload.get("prompt")
    if raw_text is None:
        raw_text = payload.get("text")
    if raw_text is None:
        raw_text = payload.get("input")
    text = str(raw_text or "").strip()
    if not text:
        return 400, {
            "ok": False,
            "error": "missing_prompt",
            "message": "Request body must include non-empty 'prompt' or 'text'.",
        }
    vec, src = integrations.embed_768(text)
    if src == "ollama" and len(vec) == 768:
        return 200, {
            "ok": True,
            "degraded": False,
            "circuit_open": False,
            "source": src,
            "model": os.environ.get("OLLAMA_EMBED_MODEL", "nomic-embed-text"),
            "dimensions": 768,
            "embedding": vec,
        }
    circuit_open = src == "ollama_circuit_open" or ollama_helpers.is_ollama_circuit_open()
    return 503, {
        "ok": False,
        "degraded": True,
        "circuit_open": circuit_open,
        "source": src,
        "error": src,
        "message": (
            "Ollama embedding circuit breaker open (cooldown active)."
            if src == "ollama_circuit_open"
            else "Ollama embedding service unavailable."
        ),
        "embedding": [],
    }


def handle_ollama_chat(payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """Proxy POST /api/ollama/chat through ollama_helpers.ollama_chat (zero-egress, 15s breaker)."""
    raw_messages = payload.get("messages")
    messages: List[Dict[str, Any]] = []
    if isinstance(raw_messages, list) and raw_messages:
        for item in raw_messages:
            if isinstance(item, dict) and item.get("role") and item.get("content") is not None:
                messages.append({"role": str(item["role"]), "content": str(item["content"])})
    else:
        system_msg = str(payload.get("system") or payload.get("systemMessage") or "").strip()
        user_msg = str(payload.get("prompt") or payload.get("chatInput") or "").strip()
        if system_msg:
            messages.append({"role": "system", "content": system_msg})
        if user_msg:
            messages.append({"role": "user", "content": user_msg})

    if not messages:
        return 400, {
            "ok": False,
            "error": "missing_messages",
            "message": "Request body must include 'messages' or 'prompt'.",
        }

    model = payload.get("model")
    model_str = str(model).strip() if model is not None and str(model).strip() else None
    try:
        temperature = float(payload.get("temperature", 0.25))
    except (TypeError, ValueError):
        temperature = 0.25
    try:
        num_predict = int(payload.get("num_predict", payload.get("max_tokens", 1024)))
    except (TypeError, ValueError):
        num_predict = 1024
    try:
        timeout = float(payload.get("timeout", 8.0))
    except (TypeError, ValueError):
        timeout = 8.0
    fmt = payload.get("format")
    format_mode = str(fmt).strip() if fmt is not None and str(fmt).strip() else None

    res = ollama_helpers.ollama_chat(
        messages,
        model=model_str,
        temperature=temperature,
        num_predict=num_predict,
        timeout=timeout,
        format_mode=format_mode,
        source="api/ollama/chat",
    )
    return (200 if res.get("ok") else 503), res


def handle_n8n_dispatch(headers: Any, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """Authenticated API-mediated n8n ingress for multi-tenant SaaS workloads.

    Validates tenant_id, rejects direct static n8n webhook credential ID passthrough
    (gXO4TxzGWO2SBo5R), enforces CLIENT-ISOLATED mode for external/FieldIT tenants,
    and dispatches server-side via integrations.dispatch_tenant_n8n_workflow.
    """
    body = payload if isinstance(payload, dict) else {}

    # Reject callers attempting to authenticate or pass through the legacy static n8n credential ID
    static_cred = integrations.STATIC_N8N_CREDENTIAL_ID
    for hdr_name in ("Authorization", "X-N8N-Credential-Id", "X-Webhook-Credential"):
        hdr_val = _get_header(headers, hdr_name)
        if static_cred in hdr_val:
            return 403, {
                "ok": False,
                "error": "static_n8n_credential_forbidden",
                "message": "Direct static n8n webhook credentials are not permitted; authenticate via FlightDeck API.",
            }
    if static_cred in str(body.get("credential_id") or "") or static_cred in str(body.get("webhook_credential") or ""):
        return 403, {
            "ok": False,
            "error": "static_n8n_credential_forbidden",
            "message": "Direct static n8n webhook credentials are not permitted; authenticate via FlightDeck API.",
        }

    header_tenant = _get_header(headers, "X-Tenant-Id")
    body_tenant = str(body.get("tenant_id") or body.get("tenantId") or "").strip()
    if header_tenant and body_tenant and header_tenant != body_tenant:
        return 403, {
            "ok": False,
            "error": "tenant_id_mismatch",
            "message": "X-Tenant-Id header does not match payload tenant_id.",
        }
    raw_tenant = header_tenant or body_tenant
    try:
        tenant_id = integrations.validate_tenant_id(raw_tenant)
    except ValueError as exc:
        return 400, {
            "ok": False,
            "error": "invalid_tenant_id",
            "message": str(exc),
        }

    workflow_slug = str(body.get("workflow") or body.get("workflow_slug") or "").strip()
    if not workflow_slug:
        return 400, {
            "ok": False,
            "error": "missing_workflow",
            "message": "Request body must specify 'workflow' (allowlisted n8n webhook slug).",
        }

    nested_payload = body.get("payload")
    dispatch_payload: Dict[str, Any] = dict(nested_payload) if isinstance(nested_payload, dict) else {
        k: v for k, v in body.items() if k not in {"workflow", "workflow_slug", "credential_id", "webhook_credential"}
    }
    entity = str(body.get("entity") or dispatch_payload.get("entity") or "").strip()
    avenue = str(body.get("avenue") or dispatch_payload.get("avenue") or "").strip()

    try:
        result = integrations.dispatch_tenant_n8n_workflow(
            workflow_slug,
            tenant_id,
            dispatch_payload,
            entity=entity,
            avenue=avenue,
        )
    except ValueError as exc:
        return 400, {
            "ok": False,
            "error": "invalid_workflow",
            "message": str(exc),
        }

    if result.get("mode") == "n8n_webhook":
        return 200, {
            "ok": True,
            "workflow": workflow_slug,
            "tenant_id": tenant_id,
            "is_external_tenant": integrations.is_external_tenant(tenant_id, entity=entity, avenue=avenue),
            "dispatch": result,
        }
    return 502, {
        "ok": False,
        "error": "n8n_dispatch_failed",
        "workflow": workflow_slug,
        "tenant_id": tenant_id,
        "dispatch": result,
    }


def main() -> None:
    host = os.environ.get("FLIGHTDECK_API_HOST", "127.0.0.1")
    port = int(os.environ.get("FLIGHTDECK_API_PORT", "8081"))
    with STATE_LOCK:
        db.init_db()
    server = ThreadingHTTPServer((host, port), FlightDeckAPIHandler)
    print(f"[flightdeck-api] Listening on http://{host}:{port} (SQLite WAL)", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

