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


def verify_cf_access_jwt(token: str, now: Optional[float] = None) -> Tuple[bool, str]:
    """Cryptographically verify a Cloudflare Access JWT (RS256, exp/nbf, aud, iss).

    Requires CF_ACCESS_AUD and either CF_ACCESS_TEAM_DOMAIN or CF_ACCESS_JWKS_URL.
    """
    raw_tok = str(token or "").strip()
    parts = raw_tok.split(".")
    if len(parts) != 3 or not all(parts):
        return False, "Malformed Cloudflare Access JWT."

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
        )

    try:
        header = json.loads(_b64url_decode(parts[0]).decode("utf-8"))
        payload = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
        sig_bytes = _b64url_decode(parts[2])
    except Exception:
        return False, "Failed to decode Cloudflare Access JWT."

    if not isinstance(header, dict) or not isinstance(payload, dict):
        return False, "Invalid Cloudflare Access JWT structure."
    if header.get("alg") != "RS256":
        return False, "Unsupported Cloudflare Access JWT algorithm."

    ts = time.time() if now is None else float(now)
    leeway = float(os.environ.get("CF_ACCESS_JWT_LEEWAY", "30"))

    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or isinstance(exp, bool):
        return False, "Cloudflare Access JWT missing exp claim."
    if ts > float(exp) + leeway:
        return False, "Cloudflare Access JWT has expired."

    nbf = payload.get("nbf")
    if nbf is not None:
        if not isinstance(nbf, (int, float)) or isinstance(nbf, bool):
            return False, "Cloudflare Access JWT has invalid nbf claim."
        if ts + leeway < float(nbf):
            return False, "Cloudflare Access JWT is not yet valid."

    aud_claim = payload.get("aud")
    if isinstance(aud_claim, str):
        aud_list = [aud_claim]
    elif isinstance(aud_claim, list):
        aud_list = [str(a) for a in aud_claim]
    else:
        aud_list = []
    if not any(a in expected_auds for a in aud_list):
        return False, "Cloudflare Access JWT audience mismatch."

    if team_domain:
        expected_iss = f"https://{team_domain}"
        iss_claim = str(payload.get("iss") or "").rstrip("/")
        if iss_claim != expected_iss:
            return False, "Cloudflare Access JWT issuer mismatch."

    kid = header.get("kid")
    try:
        keys = _fetch_cf_jwks(jwks_url, force_refresh=False)
    except Exception as exc:
        return False, f"Unable to fetch Cloudflare Access JWKS: {exc}"

    candidates = [k for k in keys if isinstance(k, dict) and (not kid or k.get("kid") == kid)]
    if not candidates and kid:
        try:
            keys = _fetch_cf_jwks(jwks_url, force_refresh=True)
            candidates = [k for k in keys if isinstance(k, dict) and k.get("kid") == kid]
        except Exception as exc:
            return False, f"Unable to refresh Cloudflare Access JWKS: {exc}"

    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    for jwk in candidates:
        if _verify_rs256_jwk(signing_input, sig_bytes, jwk):
            return True, ""
    return False, "Cloudflare Access JWT signature verification failed."


def _parse_telegram_allowed_user_ids(raw: str) -> set[int]:
    """Parse comma-separated Telegram numeric user IDs, failing closed on invalid entries."""
    allowed: set[int] = set()
    for part in str(raw or "").split(","):
        tok = part.strip()
        if not tok:
            continue
        if not tok.isdigit():
            return set()
        uid = int(tok)
        if uid <= 0:
            return set()
        allowed.add(uid)
    return allowed


def verify_telegram_init_data(init_data: str, now: Optional[float] = None) -> Tuple[bool, int, str, str]:
    """Verify Telegram Mini App initData HMAC-SHA256 signature, replay window, and user allowlist.

    Uses only Python standard library modules (hmac, hashlib, urllib.parse, json).
    Never includes raw initData or TELEGRAM_BOT_TOKEN in error messages.
    """
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    allowed_ids = _parse_telegram_allowed_user_ids(os.environ.get("TELEGRAM_ALLOWED_USER_IDS", ""))
    if not bot_token or not allowed_ids:
        return (
            False,
            401,
            "TELEGRAM_AUTH_NOT_CONFIGURED",
            "Telegram Mini App authentication is not configured.",
        )

    raw_max_age = os.environ.get("TELEGRAM_INIT_DATA_MAX_AGE_SECONDS", "3600").strip()
    try:
        max_age = float(raw_max_age if raw_max_age else "3600")
    except ValueError:
        return (
            False,
            401,
            "TELEGRAM_AUTH_NOT_CONFIGURED",
            "Telegram Mini App replay window configuration is invalid.",
        )
    if max_age <= 0:
        return (
            False,
            401,
            "TELEGRAM_AUTH_NOT_CONFIGURED",
            "Telegram Mini App replay window configuration is invalid.",
        )

    raw = str(init_data or "").strip()
    if not raw:
        return (
            False,
            401,
            "TELEGRAM_INIT_DATA_INVALID",
            "Missing Telegram Mini App initData. Reopen FlightDeck from Telegram.",
        )

    try:
        pairs = urllib.parse.parse_qsl(raw, keep_blank_values=True, strict_parsing=False)
    except Exception:
        return (
            False,
            401,
            "TELEGRAM_INIT_DATA_INVALID",
            "Malformed Telegram Mini App initData. Reopen FlightDeck from Telegram.",
        )

    if not pairs:
        return (
            False,
            401,
            "TELEGRAM_INIT_DATA_INVALID",
            "Malformed Telegram Mini App initData. Reopen FlightDeck from Telegram.",
        )

    fields: Dict[str, str] = {}
    for k, v in pairs:
        if k in fields:
            return (
                False,
                401,
                "TELEGRAM_INIT_DATA_INVALID",
                "Duplicate parameters in Telegram Mini App initData. Reopen FlightDeck from Telegram.",
            )
        fields[k] = v

    provided_hash = fields.get("hash", "").strip().lower()
    if len(provided_hash) != 64:
        return (
            False,
            401,
            "TELEGRAM_INIT_DATA_INVALID",
            "Missing or malformed Telegram Mini App signature. Reopen FlightDeck from Telegram.",
        )

    data_check_string = "\n".join(
        f"{k}={fields[k]}" for k in sorted(fields.keys()) if k != "hash"
    )
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected_hash, provided_hash):
        return (
            False,
            401,
            "TELEGRAM_INIT_DATA_INVALID",
            "Telegram Mini App signature verification failed. Reopen FlightDeck from Telegram.",
        )

    auth_date_raw = fields.get("auth_date", "").strip()
    if not auth_date_raw or not auth_date_raw.isdigit():
        return (
            False,
            401,
            "TELEGRAM_INIT_DATA_INVALID",
            "Telegram Mini App auth_date is missing or invalid. Reopen FlightDeck from Telegram.",
        )
    auth_date = int(auth_date_raw)
    if auth_date <= 0:
        return (
            False,
            401,
            "TELEGRAM_INIT_DATA_INVALID",
            "Telegram Mini App auth_date is invalid. Reopen FlightDeck from Telegram.",
        )

    ts = time.time() if now is None else float(now)
    if auth_date > ts + 60:
        return (
            False,
            401,
            "TELEGRAM_INIT_DATA_INVALID",
            "Telegram Mini App auth_date is in the future. Reopen FlightDeck from Telegram.",
        )
    if (ts - auth_date) > max_age:
        return (
            False,
            401,
            "TELEGRAM_INIT_DATA_EXPIRED",
            "Telegram Mini App session expired. Reopen FlightDeck from Telegram.",
        )

    user_raw = fields.get("user", "").strip()
    if not user_raw:
        return (
            False,
            401,
            "TELEGRAM_INIT_DATA_INVALID",
            "Telegram Mini App user payload is missing. Reopen FlightDeck from Telegram.",
        )
    try:
        user_obj = json.loads(user_raw)
    except Exception:
        return (
            False,
            401,
            "TELEGRAM_INIT_DATA_INVALID",
            "Telegram Mini App user payload is malformed. Reopen FlightDeck from Telegram.",
        )
    if not isinstance(user_obj, dict):
        return (
            False,
            401,
            "TELEGRAM_INIT_DATA_INVALID",
            "Telegram Mini App user payload is malformed. Reopen FlightDeck from Telegram.",
        )
    user_id = user_obj.get("id")
    if not isinstance(user_id, int) or isinstance(user_id, bool):
        return (
            False,
            401,
            "TELEGRAM_INIT_DATA_INVALID",
            "Telegram Mini App user ID is missing or invalid. Reopen FlightDeck from Telegram.",
        )
    if user_id not in allowed_ids:
        return (
            False,
            403,
            "TELEGRAM_USER_NOT_ALLOWED",
            "This Telegram account is not authorized to access FlightDeck.",
        )

    return True, 200, "", ""


def check_request_auth(headers: Any, path: str) -> Tuple[bool, int, Dict[str, str]]:
    """Fail-closed authentication guard for /api/* routes.

    Authentication succeeds when any of the following holds:
      1. Path is /api/health (unauthenticated liveness check).
      2. FLIGHTDECK_API_TOKEN is configured and matches X-FlightDeck-Token or
         Authorization: Bearer <token> (timing-safe comparison).
      3. Cf-Access-Jwt-Assertion header contains a cryptographically verified
         Cloudflare Access RS256 JWT matching CF_ACCESS_TEAM_DOMAIN and CF_ACCESS_AUD.
      4. X-Telegram-Init-Data header contains a cryptographically verified Telegram
         Mini App initData payload within the replay window for an allowlisted user ID.
      5. Explicit local/test opt-out: REQUIRE_CF_ACCESS_JWT is false/0/no AND
         FLIGHTDECK_API_TOKEN is unset (and no invalid JWT/Telegram header was supplied).

    Never relies on header-presence-only checks or spoofable Cf-Ray /
    Cf-Connecting-Ip / Cf-Access-Authenticated-User-Email headers.
    """
    clean_path = (path or "").split("?", 1)[0]
    if clean_path == "/api/health":
        return True, 200, {}

    expected_tok = os.environ.get("FLIGHTDECK_API_TOKEN", "").strip()
    if expected_tok:
        req_tok = _get_header(headers, "X-FlightDeck-Token")
        auth_hdr = _get_header(headers, "Authorization")
        bearer_tok = auth_hdr[7:].strip() if auth_hdr.startswith("Bearer ") else ""
        if (req_tok and hmac.compare_digest(req_tok, expected_tok)) or (
            bearer_tok and hmac.compare_digest(bearer_tok, expected_tok)
        ):
            return True, 200, {}

    cf_jwt = _get_header(headers, "Cf-Access-Jwt-Assertion")
    if cf_jwt:
        valid, reason = verify_cf_access_jwt(cf_jwt)
        if valid:
            return True, 200, {}
        return (
            False,
            403,
            {
                "error": "CF_ACCESS_INVALID_JWT",
                "message": reason,
            },
        )

    tg_init_data = _get_header(headers, "X-Telegram-Init-Data")
    if tg_init_data:
        valid, status_code, err_code, reason = verify_telegram_init_data(tg_init_data)
        if valid:
            return True, 200, {}
        return (
            False,
            status_code,
            {
                "error": err_code,
                "message": reason,
            },
        )

    if expected_tok:
        return (
            False,
            401,
            {
                "error": "UNAUTHORIZED",
                "message": "Valid X-FlightDeck-Token, Bearer token, Cloudflare Access JWT, or Telegram initData required.",
            },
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
                "message": "Verified Cloudflare Access JWT, Telegram initData, or FLIGHTDECK_API_TOKEN required for /api/* requests.",
            },
        )

    bind_host = os.environ.get("FLIGHTDECK_API_HOST", "127.0.0.1").strip().lower()
    if bind_host in {"127.0.0.1", "::1", "localhost"}:
        # Explicit local/test opt-out (REQUIRE_CF_ACCESS_JWT=false, no FLIGHTDECK_API_TOKEN, loopback-only)
        return True, 200, {}
    return (
        False,
        403,
        {
            "error": "CF_ACCESS_REQUIRED",
            "message": "Local auth opt-out is only permitted when bound to loopback.",
        },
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
        ok, code, err = check_request_auth(self.headers, self.path)
        if not ok:
            self._send_json(code, err, send_body=send_body)
            return
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/api/ollama/tags":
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
        ok, code, err = check_request_auth(self.headers, path)
        if not ok:
            self._send_json(code, err)
            return
        body = self._read_json_body()
        if body is None:
            return

        if path == "/api/ollama/embeddings":
            status_code, result = handle_ollama_embeddings(body)
            self._send_json(status_code, result)
            return
        if path == "/api/ollama/chat":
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
                matter_id = parts[2]
                payload = body if isinstance(body, dict) else {}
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

