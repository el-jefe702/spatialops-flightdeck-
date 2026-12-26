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

import db  # noqa: E402
import integrations  # noqa: E402
import ollama_helpers  # noqa: E402
import print_pack  # noqa: E402
import routes_get  # noqa: E402
import routes_stage01  # noqa: E402
import routes_stage02  # noqa: E402
import routes_stage02c_04  # noqa: E402

AuthPrincipal = db.AuthPrincipal
AuthResult = db.AuthResult

STATE_LOCK = db.STATE_LOCK
_JWKS_LOCK = threading.Lock()
_JWKS_CACHE: Dict[str, Any] = {"url": "", "expires_at": 0.0, "keys": []}
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")
MAX_JSON_BODY_BYTES = 20_971_520


def reset_cf_jwks_cache() -> None:
    """Clear the cached Cloudflare Access JWKS (used by unit tests)."""
    with _JWKS_LOCK:
        _JWKS_CACHE["url"] = ""
        _JWKS_CACHE["expires_at"] = 0.0
        _JWKS_CACHE["keys"] = []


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


def _fetch_cf_jwks(jwks_url: str, force_refresh: bool = False) -> List[Dict[str, Any]]:
    now = time.time()
    ttl = float(os.environ.get("CF_ACCESS_JWKS_TTL", "300"))
    with _JWKS_LOCK:
        if (
            not force_refresh
            and _JWKS_CACHE["url"] == jwks_url
            and now < _JWKS_CACHE["expires_at"]
            and _JWKS_CACHE["keys"]
        ):
            return list(_JWKS_CACHE["keys"])

    req = urllib.request.Request(
        jwks_url,
        headers={"Accept": "application/json", "User-Agent": "SpatialOpsFlightDeck/1.2"},
        method="GET",
    )
    timeout = float(os.environ.get("CF_ACCESS_JWKS_TIMEOUT", "5.0"))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    keys = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(keys, list):
        raise ValueError("Invalid JWKS payload from Cloudflare Access")
    with _JWKS_LOCK:
        _JWKS_CACHE["url"] = jwks_url
        _JWKS_CACHE["expires_at"] = time.time() + max(10.0, ttl)
        _JWKS_CACHE["keys"] = keys
    return list(keys)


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


def verify_cf_access_jwt(
    token: str, now: Optional[float] = None
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """Cryptographically verify a Cloudflare Access JWT (RS256, exp/nbf, aud, iss).

    Requires CF_ACCESS_AUD and either CF_ACCESS_TEAM_DOMAIN or CF_ACCESS_JWKS_URL.
    Returns (valid, error_reason, verified_claims_dict_or_none).
    """
    raw_tok = str(token or "").strip()
    parts = raw_tok.split(".")
    if len(parts) != 3 or not all(parts):
        return False, "Malformed Cloudflare Access JWT.", None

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
            "Cloudflare Access JWT verification is not configured (set CF_ACCESS_TEAM_DOMAIN and CF_ACCESS_AUD).",
            None,
        )

    try:
        header = json.loads(_b64url_decode(parts[0]).decode("utf-8"))
        payload = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
        sig_bytes = _b64url_decode(parts[2])
    except Exception:
        return False, "Failed to decode Cloudflare Access JWT.", None

    if not isinstance(header, dict) or not isinstance(payload, dict):
        return False, "Invalid Cloudflare Access JWT structure.", None
    if header.get("alg") != "RS256":
        return False, "Unsupported Cloudflare Access JWT algorithm.", None

    ts = time.time() if now is None else float(now)
    leeway = float(os.environ.get("CF_ACCESS_JWT_LEEWAY", "30"))

    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or isinstance(exp, bool):
        return False, "Cloudflare Access JWT missing exp claim.", None
    if ts > float(exp) + leeway:
        return False, "Cloudflare Access JWT has expired.", None

    nbf = payload.get("nbf")
    if nbf is not None:
        if not isinstance(nbf, (int, float)) or isinstance(nbf, bool):
            return False, "Cloudflare Access JWT has invalid nbf claim.", None
        if ts + leeway < float(nbf):
            return False, "Cloudflare Access JWT is not yet valid.", None

    aud_claim = payload.get("aud")
    if isinstance(aud_claim, str):
        aud_list = [aud_claim]
    elif isinstance(aud_claim, list):
        aud_list = [str(a) for a in aud_claim]
    else:
        aud_list = []
    if not any(a in expected_auds for a in aud_list):
        return False, "Cloudflare Access JWT audience mismatch.", None

    if team_domain:
        expected_iss = f"https://{team_domain}"
        iss_claim = str(payload.get("iss") or "").rstrip("/")
        if iss_claim != expected_iss:
            return False, "Cloudflare Access JWT issuer mismatch.", None

    kid = header.get("kid")
    try:
        keys = _fetch_cf_jwks(jwks_url, force_refresh=False)
    except Exception as exc:
        return False, f"Unable to fetch Cloudflare Access JWKS: {exc}", None

    candidates = [k for k in keys if isinstance(k, dict) and (not kid or k.get("kid") == kid)]
    if not candidates and kid:
        try:
            keys = _fetch_cf_jwks(jwks_url, force_refresh=True)
            candidates = [k for k in keys if isinstance(k, dict) and k.get("kid") == kid]
        except Exception as exc:
            return False, f"Unable to refresh Cloudflare Access JWKS: {exc}", None

    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    for jwk in candidates:
        if _verify_rs256_jwk(signing_input, sig_bytes, jwk):
            return True, "", dict(payload)
    return False, "Cloudflare Access JWT signature verification failed.", None


def _resolve_cf_jwt_principal(claims: Dict[str, Any]) -> Tuple[Optional[AuthPrincipal], str]:
    """Map verified Cloudflare Access JWT claims to a structured AuthPrincipal."""
    sub = str(claims.get("sub") or "").strip()
    email = str(claims.get("email") or "").strip().lower()
    user_id = email or sub or "cf-access-user"

    # 1. Server-side explicit identity map (CF_ACCESS_IDENTITY_MAP JSON)
    raw_map = os.environ.get("CF_ACCESS_IDENTITY_MAP", "").strip()
    identity_map: Dict[str, Any] = {}
    if raw_map:
        try:
            parsed_map = json.loads(raw_map)
            if isinstance(parsed_map, dict):
                identity_map = {str(k).strip().lower(): v for k, v in parsed_map.items()}
        except json.JSONDecodeError:
            return None, "Invalid CF_ACCESS_IDENTITY_MAP configuration."

    mapped_entry = None
    if identity_map:
        for lookup_key in (email, sub.lower()):
            if lookup_key and lookup_key in identity_map:
                mapped_entry = identity_map[lookup_key]
                break
        if mapped_entry is None and "@" in email:
            domain_key = "@" + email.split("@", 1)[1]
            mapped_entry = identity_map.get(domain_key)

    if isinstance(mapped_entry, dict):
        role = str(mapped_entry.get("role") or db.ROLE_TENANT_OPERATOR).strip()
        if role not in db.VALID_ROLES:
            return None, f"Invalid mapped role '{role}'."
        tenant_id = str(mapped_entry.get("tenant_id") or "").strip()
        if not tenant_id:
            return None, "Mapped Cloudflare Access identity missing tenant_id."
        avenues = db.normalize_avenues(mapped_entry.get("allowed_avenues"))
        if role == db.ROLE_INTERNAL_ADMIN and not avenues:
            avenues = db.ALL_AVENUES
        return (
            AuthPrincipal(
                user_id=user_id,
                tenant_id=tenant_id,
                role=role,
                allowed_avenues=avenues,
                auth_method="cf_access_jwt",
                email=email,
            ),
            "",
        )

    # 2. Explicit admin email/subject allowlist (CF_ACCESS_ADMIN_EMAILS)
    admin_identities = {
        a.strip().lower()
        for a in os.environ.get("CF_ACCESS_ADMIN_EMAILS", "").split(",")
        if a.strip()
    }
    if admin_identities and ((email and email in admin_identities) or (sub and sub.lower() in admin_identities)):
        return (
            AuthPrincipal(
                user_id=user_id,
                tenant_id="spatialops-internal",
                role=db.ROLE_INTERNAL_ADMIN,
                allowed_avenues=db.ALL_AVENUES,
                auth_method="cf_access_jwt",
                email=email,
            ),
            "",
        )

    # 3. Verified JWT custom claims (top-level or nested under "custom")
    custom = claims.get("custom") if isinstance(claims.get("custom"), dict) else {}
    claim_role = str(custom.get("role") or claims.get("role") or "").strip()
    claim_tenant = str(custom.get("tenant_id") or claims.get("tenant_id") or "").strip()
    claim_avenues_raw = (
        custom.get("allowed_avenues")
        if "allowed_avenues" in custom
        else claims.get("allowed_avenues", custom.get("avenues", claims.get("avenues")))
    )
    if claim_role or claim_tenant or claim_avenues_raw is not None:
        role = claim_role or db.ROLE_TENANT_OPERATOR
        if role not in db.VALID_ROLES:
            return None, f"Unsupported role claim '{role}' in Cloudflare Access JWT."
        tenant_id = claim_tenant or ("spatialops-internal" if role == db.ROLE_INTERNAL_ADMIN else "")
        if not tenant_id:
            return None, "Cloudflare Access JWT missing tenant_id claim."
        avenues = db.normalize_avenues(claim_avenues_raw)
        if role == db.ROLE_INTERNAL_ADMIN and not avenues:
            avenues = db.ALL_AVENUES
        return (
            AuthPrincipal(
                user_id=user_id,
                tenant_id=tenant_id,
                role=role,
                allowed_avenues=avenues,
                auth_method="cf_access_jwt",
                email=email,
            ),
            "",
        )

    # 4. If server-side identity mapping or admin allowlist is configured, fail closed for unmapped identities.
    if identity_map or admin_identities:
        return None, "Cloudflare Access identity is not mapped to an authorized tenant."

    # Default internal operator/admin principal when CF Access is configured without tenant mapping
    return (
        AuthPrincipal(
            user_id=user_id,
            tenant_id="spatialops-internal",
            role=db.ROLE_INTERNAL_ADMIN,
            allowed_avenues=db.ALL_AVENUES,
            auth_method="cf_access_jwt",
            email=email,
        ),
        "",
    )


def check_request_auth(headers: Any, path: str) -> AuthResult:
    """Fail-closed authentication guard for /api/* routes returning AuthResult (with .principal).

    Authentication succeeds when any of the following holds:
      1. Path is /api/health (unauthenticated liveness check).
      2. X-FlightDeck-Token or Authorization: Bearer <token> matches an active, unexpired
         SHA-256 hashed key in SQLite tenant_api_keys (constant-time comparison).
      3. FLIGHTDECK_API_TOKEN is configured and matches X-FlightDeck-Token or
         Authorization: Bearer <token> (timing-safe comparison).
      4. Cf-Access-Jwt-Assertion header contains a cryptographically verified
         Cloudflare Access RS256 JWT whose claims map to an authorized AuthPrincipal.
      5. Explicit local/test opt-out: REQUIRE_CF_ACCESS_JWT is false/0/no AND
         FLIGHTDECK_API_TOKEN is unset AND bound to loopback (binds local internal_admin).

    Never relies on header-presence-only checks or spoofable Cf-Ray /
    Cf-Connecting-Ip / Cf-Access-Authenticated-User-Email headers.
    """
    clean_path = (path or "").split("?", 1)[0]
    if clean_path == "/api/health":
        return AuthResult(True, 200, {}, None)

    req_tok = _get_header(headers, "X-FlightDeck-Token")
    auth_hdr = _get_header(headers, "Authorization")
    bearer_tok = auth_hdr[7:].strip() if auth_hdr.startswith("Bearer ") else ""
    presented_tokens = [t for t in (req_tok, bearer_tok) if t]
    expected_tok = os.environ.get("FLIGHTDECK_API_TOKEN", "").strip()

    if presented_tokens:
        for candidate in presented_tokens:
            key_row = db.lookup_tenant_api_key(candidate)
            if key_row is not None:
                principal = AuthPrincipal(
                    user_id=f"key:{key_row['key_prefix']}",
                    tenant_id=key_row["tenant_id"],
                    role=key_row["role"],
                    allowed_avenues=tuple(key_row["allowed_avenues"]),
                    auth_method="tenant_api_key",
                    key_prefix=key_row["key_prefix"],
                )
                return AuthResult(True, 200, {}, principal)
            if expected_tok and hmac.compare_digest(candidate, expected_tok):
                principal = AuthPrincipal(
                    user_id="env:flightdeck_api_token",
                    tenant_id="spatialops-internal",
                    role=db.ROLE_INTERNAL_ADMIN,
                    allowed_avenues=db.ALL_AVENUES,
                    auth_method="legacy_api_token",
                )
                return AuthResult(True, 200, {}, principal)
        return AuthResult(
            False,
            401,
            {
                "error": "UNAUTHORIZED",
                "message": "Invalid, expired, or revoked API key.",
            },
            None,
        )

    cf_jwt = _get_header(headers, "Cf-Access-Jwt-Assertion")
    if cf_jwt:
        valid, reason, claims = verify_cf_access_jwt(cf_jwt)
        if not valid or claims is None:
            return AuthResult(
                False,
                403,
                {
                    "error": "CF_ACCESS_INVALID_JWT",
                    "message": reason,
                },
                None,
            )
        principal, map_err = _resolve_cf_jwt_principal(claims)
        if principal is None:
            return AuthResult(
                False,
                403,
                {
                    "error": "TENANT_ACCESS_DENIED",
                    "message": map_err,
                },
                None,
            )
        return AuthResult(True, 200, {}, principal)

    if expected_tok:
        return AuthResult(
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
        return AuthResult(
            False,
            403,
            {
                "error": "CF_ACCESS_REQUIRED",
                "message": "Verified Cloudflare Access JWT or scoped API key required for /api/* requests.",
            },
            None,
        )

    bind_host = os.environ.get("FLIGHTDECK_API_HOST", "127.0.0.1").strip().lower()
    if bind_host in {"127.0.0.1", "::1", "localhost"}:
        # Explicit local/test opt-out (REQUIRE_CF_ACCESS_JWT=false, no FLIGHTDECK_API_TOKEN, loopback-only)
        return AuthResult(True, 200, {}, db.LOCAL_ADMIN_PRINCIPAL)
    return AuthResult(
        False,
        403,
        {
            "error": "CF_ACCESS_REQUIRED",
            "message": "Local auth opt-out is only permitted when bound to loopback.",
        },
        None,
    )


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
        auth_res = check_request_auth(self.headers, self.path)
        ok, code, err = auth_res
        if not ok:
            self._send_json(code, err, send_body=send_body)
            return
        self.principal = auth_res.principal
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/api/auth/whoami":
            principal = db.get_handler_principal(self)
            self._send_json(200, principal.to_dict(), send_body=send_body)
            return
        if parsed.path == "/api/auth/keys":
            if not db.require_admin(self, send_body=send_body):
                return
            qs = urllib.parse.parse_qs(parsed.query)
            tid = (qs.get("tenant_id", [None])[0] or "").strip() or None
            with STATE_LOCK:
                keys = db.list_tenant_api_keys(tenant_id=tid)
            self._send_json(200, {"count": len(keys), "keys": keys}, send_body=send_body)
            return
        if parsed.path == "/api/ollama/tags":
            if not db.require_admin(self, send_body=send_body):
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
        auth_res = check_request_auth(self.headers, path)
        ok, code, err = auth_res
        if not ok:
            self._send_json(code, err)
            return
        self.principal = auth_res.principal
        body = self._read_json_body()
        if body is None:
            return

        if path == "/api/auth/keys":
            if not db.require_admin(self):
                return
            try:
                with STATE_LOCK:
                    created = db.create_tenant_api_key(
                        tenant_id=str(body.get("tenant_id") or "").strip(),
                        role=str(body.get("role") or db.ROLE_TENANT_OPERATOR).strip(),
                        allowed_avenues=db.normalize_avenues(body.get("allowed_avenues")),
                        label=str(body.get("label") or "").strip(),
                        expires_at=body.get("expires_at"),
                    )
            except ValueError as exc:
                self._send_json(400, {"error": "invalid_api_key_request", "message": str(exc)})
                return
            self._send_json(201, created)
            return

        if path == "/api/auth/keys/revoke":
            if not db.require_admin(self):
                return
            raw_id = body.get("id")
            key_prefix = body.get("key_prefix")
            try:
                key_id = int(raw_id) if raw_id is not None and str(raw_id).strip() != "" else None
                with STATE_LOCK:
                    revoked = db.revoke_tenant_api_key(key_id=key_id, key_prefix=key_prefix)
            except ValueError as exc:
                self._send_json(400, {"error": "invalid_revoke_request", "message": str(exc)})
                return
            if not revoked:
                self._send_json(404, {"error": "api_key_not_found"})
                return
            self._send_json(200, {"status": "revoked", "id": key_id, "key_prefix": key_prefix})
            return

        if path == "/api/n8n/dispatch":
            if not db.require_write(self):
                return
            principal = db.get_handler_principal(self)
            raw_entity = body.get("entity")
            if raw_entity is None or not str(raw_entity).strip():
                if not principal.is_admin() and principal.allowed_avenues:
                    entity_val = principal.allowed_avenues[0]
                else:
                    entity_val = "SpatialOps"
            else:
                entity_val = str(raw_entity).strip()
            if not db.require_avenue_access(self, entity_val):
                return
            raw_mid = str(body.get("matter_id") or "").strip() or None
            if raw_mid is not None:
                ok_access, _ = db.check_matter_access(self, raw_mid, allow_missing=True)
                if not ok_access:
                    return
            if not principal.is_admin():
                req_tid = str(body.get("tenant_id") or body.get("tenantId") or _get_header(self.headers, "X-Tenant-Id") or "").strip()
                if req_tid and req_tid != principal.tenant_id:
                    self._send_json(403, {"error": "FORBIDDEN_TENANT_SCOPE", "message": "Requested tenant_id does not match authenticated tenant."})
                    return
            workflow_slug = str(body.get("workflow") or body.get("workflow_slug") or "").strip()
            if workflow_slug:
                scoped_body = dict(body)
                scoped_body["entity"] = entity_val
                if not principal.is_admin() or not (scoped_body.get("tenant_id") or scoped_body.get("tenantId") or _get_header(self.headers, "X-Tenant-Id")):
                    scoped_body["tenant_id"] = principal.tenant_id
                status_code, result = handle_n8n_dispatch(self.headers, scoped_body)
                self._send_json(status_code, result)
                return
            static_cred = integrations.STATIC_N8N_CREDENTIAL_ID
            for hdr_name in ("Authorization", "X-N8N-Credential-Id", "X-Webhook-Credential"):
                if static_cred in _get_header(self.headers, hdr_name):
                    self._send_json(403, {
                        "ok": False,
                        "error": "static_n8n_credential_forbidden",
                        "message": "Direct static n8n webhook credentials are not permitted; authenticate via FlightDeck API.",
                    })
                    return
            if static_cred in str(body.get("credential_id") or "") or static_cred in str(body.get("webhook_credential") or ""):
                self._send_json(403, {
                    "ok": False,
                    "error": "static_n8n_credential_forbidden",
                    "message": "Direct static n8n webhook credentials are not permitted; authenticate via FlightDeck API.",
                })
                return
            dispatched_payload = dict(body)
            dispatched_payload["entity"] = entity_val
            dispatched_payload["tenant_id"] = principal.tenant_id
            dispatched_payload["dispatched_by"] = principal.user_id
            res = integrations._post_n8n_webhook(dispatched_payload, tenant_id=principal.tenant_id)
            self._send_json(200, {"ok": True, "tenant_id": principal.tenant_id, "entity": entity_val, "n8n": res})
            return

        if path == "/api/ollama/embeddings":
            if not db.require_admin(self):
                return
            status_code, result = handle_ollama_embeddings(body)
            self._send_json(status_code, result)
            return
        if path == "/api/ollama/chat":
            if not db.require_admin(self):
                return
            status_code, result = handle_ollama_chat(body)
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
                if not db.require_write(self):
                    return
                matter_id = parts[2]
                ok_access, _ = db.check_matter_access(self, matter_id, allow_missing=True)
                if not ok_access:
                    return
                principal = db.get_handler_principal(self)
                payload = dict(body) if isinstance(body, dict) else {}
                req_entity = payload.get("entity")
                if not principal.is_admin():
                    if req_entity is None or not str(req_entity).strip():
                        if not principal.allowed_avenues:
                            self._send_json(403, {"error": "FORBIDDEN_AVENUE", "message": "No allowed avenues configured."})
                            return
                        payload["entity"] = principal.allowed_avenues[0]
                    elif not db.require_avenue_access(self, str(req_entity)):
                        return
                    payload["tenant_id"] = principal.tenant_id
                status_code, result = handle_reinject(matter_id, payload)
                self._send_json(status_code, result)
                return
        self._send_json(404, {"error": "not_found", "path": path})


def handle_reinject(matter_id: str, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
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
    if payload.get("tenant_id"):
        update["tenant_id"] = str(payload["tenant_id"]).strip()
    with STATE_LOCK:
        state = db.update_state(update)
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

