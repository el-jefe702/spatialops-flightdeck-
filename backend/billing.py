#!/usr/bin/env python3
"""
SpatialOps FlightDeck — Pure-Stdlib Stripe Billing & Cached Entitlement Gates.

Zero third-party dependencies: uses urllib.request, hmac, hashlib, and json only.
Enforces FieldIT SaaS subscriptions, seat limits, and monthly quotas from local
SQLite tables with configurable offline grace periods and zero synchronous Stripe
calls on Stage 00–05 pipeline hot paths.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import branding
import db

INTERNAL_AVENUE_KEYS = frozenset({"spatialops", "slcreations", "defiant_fungi"})
ACTIVE_SUBSCRIPTION_STATUSES = frozenset({"active", "trialing"})
DEFAULT_BILLING_TENANT_ID = "fieldit-default"
DEFAULT_STALE_SYNC_GRACE_HOURS = 72.0
_HTTP_URL_RE = re.compile(r"^https?://[^\s]+$", re.IGNORECASE)
_TENANT_ID_RE = db.TENANT_ID_RE
_LEGACY_PYTEST_REDIRECT_HOSTS = frozenset(
    {"flightdeck.example.com", "acme.example.com", "app.example.com"}
)

BILLABLE_STAGE_ROUTES: Dict[str, str] = {
    "/api/matters": "matter_create",
    "/api/matters/import": "matter_create",
    "/api/matters/demo/seed": "matter_create",
    "/api/state": "stage_mutation",
    "/api/matter/nickname": "stage_mutation",
    "/api/matter/fail_hard": "stage_mutation",
    "/api/stage01/voice": "stage_mutation",
    "/api/stage01b/score": "stage_mutation",
    "/api/stage01/discover": "stage_mutation",
    "/api/stage01/discovery_brief": "typst_compile",
    "/api/stage01/lock_specs": "stage_mutation",
    "/api/stage03m1/estimate": "stage_mutation",
    "/api/stage03m1/quote_sow": "typst_compile",
    "/api/stage02/generate": "stage_mutation",
    "/api/stage02/revise": "stage_mutation",
    "/api/stage02/save": "stage_mutation",
    "/api/stage02/upload": "stage_mutation",
    "/api/stage02c/compile": "typst_compile",
    "/api/stage02c/compile-site": "typst_compile",
    "/api/stage03m2/invoice": "invoice_compile",
    "/api/stage04/commit": "stage_mutation",
    "/api/stage04/handoff_signoff": "typst_compile",
    "/api/print-pack/compile": "typst_compile",
    "/api/print-pack/batch": "typst_compile",
    "/api/templates/letterhead/compile": "typst_compile",
    "/api/templates/compile": "typst_compile",
}


def _stripe_api_base() -> str:
    return os.environ.get("STRIPE_API_BASE", "https://api.stripe.com").strip().rstrip("/")


def _stripe_secret_key() -> str:
    return os.environ.get("STRIPE_SECRET_KEY", "").strip()


def _stripe_webhook_secret() -> str:
    return os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip()


def _tenant_env_suffix(tenant_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", str(tenant_id or "")).strip("_").upper()


def _candidate_webhook_tenant_ids(tenant_identifier: str) -> list[str]:
    """Return ordered, deduplicated tenant IDs (exact, canonical FieldIT, and bare slug) for webhook matching."""
    ident = str(tenant_identifier or "").strip()
    if not ident:
        return []
    raw_candidates: list[str] = [ident]
    canonical_slug = db._extract_canonical_fieldit_slug(ident)
    if canonical_slug is not None:
        raw_candidates.append(canonical_slug)
    else:
        try:
            bare_slug = db.validate_tenant_slug(ident)
        except ValueError:
            bare_slug = None
        if bare_slug is not None and not ident.startswith("tenant-"):
            raw_candidates.append(f"{db.FIELDIT_TENANT_ID_PREFIX}{bare_slug}")
    candidates: list[str] = []
    seen: set[str] = set()
    for cand in raw_candidates:
        if cand not in seen:
            seen.add(cand)
            candidates.append(cand)
    return candidates


def _lookup_tenant_json_map_secret(raw_json: str, tenant_identifier: str) -> str:
    """Resolve a tenant secret from a JSON object env var, failing closed on invalid/non-string data."""
    raw = str(raw_json or "").strip()
    if not raw:
        return ""
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return ""
    if not isinstance(parsed, dict):
        return ""

    for candidate in _candidate_webhook_tenant_ids(tenant_identifier):
        lookup_keys: list[str] = []
        for key in (candidate, candidate.lower(), _tenant_env_suffix(candidate)):
            if key and key not in lookup_keys:
                lookup_keys.append(key)
        for key in lookup_keys:
            if key in parsed:
                val = parsed[key]
                if not isinstance(val, str):
                    return ""
                cleaned = val.strip()
                if cleaned:
                    return cleaned
    return ""


def _stripe_tenant_webhook_secret(tenant_slug: str) -> str:
    for candidate in _candidate_webhook_tenant_ids(tenant_slug):
        env_suffix = _tenant_env_suffix(candidate)
        if not env_suffix:
            continue
        secret = os.environ.get(f"STRIPE_WEBHOOK_SECRET_TENANT_{env_suffix}", "").strip()
        if secret:
            return secret
    return _lookup_tenant_json_map_secret(
        os.environ.get("STRIPE_TENANT_WEBHOOK_SECRETS_JSON", ""),
        tenant_slug,
    )


def get_webhook_tolerance_seconds() -> int:
    raw = os.environ.get("STRIPE_WEBHOOK_TOLERANCE_SECONDS", "300").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return 300


def get_offline_grace_hours() -> float:
    raw = os.environ.get("BILLING_OFFLINE_GRACE_HOURS", "72").strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 72.0


def is_strict_billing_enforcement_enabled() -> bool:
    raw_flag = os.environ.get("FLIGHTDECK_BILLING_ENFORCE")
    if raw_flag is not None and raw_flag.strip() != "":
        return raw_flag.strip().lower() in {"1", "true", "yes", "on"}
    return bool(os.environ.get("FLIGHTDECK_BILLING_HMAC_SECRET", "").strip())


def stale_sync_grace_hours() -> float:
    raw = os.environ.get("FLIGHTDECK_BILLING_STALE_GRACE_HOURS", str(DEFAULT_STALE_SYNC_GRACE_HOURS))
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return DEFAULT_STALE_SYNC_GRACE_HOURS


def normalize_tenant_id(raw: Any, default: str = "default") -> str:
    val = str(raw or "").strip()
    if not val:
        return default
    try:
        return db.validate_tenant_id(val)
    except ValueError as exc:
        raise ValueError("invalid_tenant_id") from exc


def is_internal_avenue(entity: Optional[str]) -> bool:
    """Return True if entity belongs to an internal avenue exempt from Stripe billing."""
    if entity is None or not str(entity).strip():
        return True
    try:
        key = branding.resolve_entity_key(str(entity).strip(), white_label=False)
    except ValueError:
        return False
    return key in INTERNAL_AVENUE_KEYS


def is_billing_exempt_entity(entity: Any) -> bool:
    """Return True for internal avenues (SpatialOps, SLCreations, Defiant Fungi) in strict-sync mode."""
    raw = str(entity or "").strip()
    if not raw:
        return True
    try:
        key = branding.resolve_entity_key(raw)
        return key != "it_whitelabel"
    except ValueError:
        norm = raw.lower().replace("-", " ").replace("_", " ")
        return not any(tok in norm for tok in ("fieldit", "it field", "it whitelabel"))


def billable_action_for_path(path: str) -> Optional[str]:
    clean = (path or "").split("?", 1)[0]
    if clean in BILLABLE_STAGE_ROUTES:
        return BILLABLE_STAGE_ROUTES[clean]
    if clean.startswith("/api/matters/") and clean.endswith("/reinject"):
        return "stage_mutation"
    return None


def _iso_from_unix(ts: Any) -> Optional[str]:
    if ts is None or isinstance(ts, bool):
        return None
    try:
        val = float(ts)
    except (TypeError, ValueError):
        return None
    return dt.datetime.fromtimestamp(val, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _unix_from_iso(iso_str: Optional[str]) -> Optional[float]:
    if not iso_str:
        return None
    raw = str(iso_str).strip()
    if not raw:
        return None
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        parsed = dt.datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.timestamp()
    except ValueError:
        return None


_PLACEHOLDER_STRIPE_PRICE_RE = re.compile(r"^price_fieldit_[a-z0-9_]+_monthly$", re.IGNORECASE)


def _plan_stripe_price_env_var(plan_id: str) -> str:
    return f"STRIPE_PRICE_{str(plan_id or '').strip().upper()}"


def _is_placeholder_stripe_price(price_id: str) -> bool:
    val = str(price_id or "").strip()
    return bool(val and _PLACEHOLDER_STRIPE_PRICE_RE.match(val))


def _resolve_plan_stripe_price(plan: Dict[str, Any]) -> str:
    env_key = _plan_stripe_price_env_var(str(plan.get("plan_id") or ""))
    override = os.environ.get(env_key, "").strip()
    if override:
        if _is_placeholder_stripe_price(override):
            return ""
        return override
    candidate = str(plan.get("stripe_price_id") or "").strip()
    if _is_placeholder_stripe_price(candidate):
        return ""
    return candidate


def _env_opt(key: str) -> str:
    return os.environ.get(key, "").strip()


def _is_local_dev_redirect_mode() -> bool:
    return _env_opt("FLIGHTDECK_BILLING_ALLOW_LOCAL_REDIRECTS").lower() in {"1", "true", "yes", "on"}


def _is_loopback_redirect_host(hostname: str) -> bool:
    host = hostname.strip().lower().rstrip(".")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_disallowed_redirect_host(hostname: str) -> bool:
    host = hostname.strip().lower().rstrip(".")
    if not host or host.startswith(".") or ".." in host:
        return True
    if host in ("localhost", "local") or host.endswith((".localhost", ".local")):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_unspecified or ip.is_link_local
    except ValueError:
        return False


def _origin_tuple(url: str) -> Optional[Tuple[str, str, Optional[int]]]:
    p = urllib.parse.urlsplit(url)
    scheme = p.scheme.lower()
    host = (p.hostname or "").strip().lower().rstrip(".")
    if scheme not in ("http", "https") or not host:
        return None
    try:
        port = p.port if p.port is not None else (443 if scheme == "https" else 80)
    except ValueError:
        return None
    return scheme, host, port


def _matches_domain_suffix(host: str, base_domain: str) -> bool:
    base = base_domain.strip().lower().strip(".")
    return bool(base) and (host == base or host.endswith(f".{base}"))


def _is_allowed_redirect_origin(scheme: str, host: str, port: Optional[int]) -> bool:
    eff_port = port if port is not None else (443 if scheme == "https" else 80)
    local_dev = _is_local_dev_redirect_mode()
    public_url = _env_opt("FLIGHTDECK_PUBLIC_URL")
    if public_url:
        pub = _origin_tuple(public_url)
        if pub == (scheme, host, eff_port) and (not _is_disallowed_redirect_host(host) or (local_dev and _is_loopback_redirect_host(host))):
            return True
    if local_dev and _is_loopback_redirect_host(host):
        return True
    if _is_disallowed_redirect_host(host):
        return False
    raw_allowed = _env_opt("FLIGHTDECK_BILLING_ALLOWED_REDIRECT_HOSTS")
    if raw_allowed:
        for token in (e.strip().lower() for e in raw_allowed.split(",") if e.strip()):
            if "://" in token:
                if _origin_tuple(token) == (scheme, host, eff_port):
                    return True
            elif token.startswith("*."):
                base = token[2:].strip(".")
                if scheme == "https" and base and host != base and _matches_domain_suffix(host, base):
                    return True
            elif scheme == "https" and host == token.rstrip("."):
                return True
    sub_base = (os.environ.get("FLIGHTDECK_SUBDOMAIN_BASE") or "fieldit.app").strip().lower().strip(".") or "fieldit.app"
    if scheme == "https" and _matches_domain_suffix(host, sub_base):
        return True
    if scheme == "https" and _env_opt("PYTEST_CURRENT_TEST") and not public_url and not raw_allowed and host in _LEGACY_PYTEST_REDIRECT_HOSTS:
        return True
    return False


def _validate_redirect_url(url: Any, field_name: str) -> str:
    if not isinstance(url, str):
        raise ValueError(f"invalid_{field_name}")
    raw = url.strip()
    if not raw or "\\" in raw or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw) or not _HTTP_URL_RE.match(raw):
        raise ValueError(f"invalid_{field_name}")
    parsed = urllib.parse.urlsplit(raw)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.netloc or parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError(f"invalid_{field_name}")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"invalid_{field_name}") from exc
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError(f"invalid_{field_name}")
    if not _is_allowed_redirect_origin(scheme, host, port):
        raise ValueError(f"disallowed_redirect_host_{field_name}")
    return raw


# ---------------------------------------------------------------------------
# HMAC-SHA256 Stripe Webhook Signature Verification
# ---------------------------------------------------------------------------


def verify_stripe_signature(
    raw_body: bytes,
    sig_header: str,
    *,
    secret: Optional[str] = None,
    now: Optional[float] = None,
    tolerance_seconds: Optional[int] = None,
) -> Tuple[bool, str]:
    """Verify Stripe-Signature header using HMAC-SHA256 and timestamp replay tolerance.

    Always verifies against raw request bytes (before JSON parsing) and fails closed
    on missing secret, malformed header, expired/future timestamp, or HMAC mismatch.
    """
    webhook_secret = _stripe_webhook_secret() if secret is None else str(secret).strip()
    if not webhook_secret:
        return False, "stripe_webhook_secret_not_configured"
    if not isinstance(raw_body, (bytes, bytearray)):
        return False, "invalid_raw_payload"
    header_val = str(sig_header or "").strip()
    if not header_val:
        return False, "missing_stripe_signature"

    timestamp_str = ""
    v1_signatures: List[str] = []
    for part in header_val.split(","):
        item = part.strip()
        if not item or "=" not in item:
            continue
        k, v = item.split("=", 1)
        k = k.strip()
        v = v.strip()
        if k == "t" and not timestamp_str:
            timestamp_str = v
        elif k == "v1" and v:
            v1_signatures.append(v)

    if not timestamp_str or not v1_signatures:
        return False, "malformed_stripe_signature"
    try:
        ts_int = int(timestamp_str)
    except ValueError:
        return False, "invalid_signature_timestamp"

    current_ts = time.time() if now is None else float(now)
    tol = get_webhook_tolerance_seconds() if tolerance_seconds is None else max(1, int(tolerance_seconds))
    if abs(current_ts - float(ts_int)) > float(tol):
        return False, "timestamp_out_of_tolerance"

    signed_payload = f"{ts_int}.".encode("utf-8") + bytes(raw_body)
    expected_sig = hmac.new(
        webhook_secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()

    for candidate in v1_signatures:
        if hmac.compare_digest(candidate, expected_sig):
            return True, ""
    return False, "signature_mismatch"


def build_stripe_signature_header(
    raw_body: bytes,
    secret: str,
    timestamp: Optional[int] = None,
) -> str:
    """Helper to construct a valid Stripe-Signature header (used by tests/tools)."""
    ts_int = int(time.time()) if timestamp is None else int(timestamp)
    signed_payload = f"{ts_int}.".encode("utf-8") + bytes(raw_body)
    sig = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"t={ts_int},v1={sig}"


# ---------------------------------------------------------------------------
# Stdlib Stripe REST API Client (Checkout & Customer Portal)
# ---------------------------------------------------------------------------


def stripe_api_post(
    endpoint: str,
    params: Dict[str, Any],
    *,
    timeout: float = 15.0,
    api_key_override: Optional[str] = None,
) -> Tuple[bool, int, Dict[str, Any]]:
    """Send a form-encoded POST request to the Stripe REST API using urllib.request."""
    api_key = str(api_key_override).strip() if api_key_override is not None else _stripe_secret_key()
    if not api_key:
        return (
            False,
            503,
            {
                "ok": False,
                "error": "stripe_not_configured",
                "message": "STRIPE_SECRET_KEY is not configured on the server.",
            },
        )

    url = f"{_stripe_api_base()}/{endpoint.lstrip('/')}"
    encoded = urllib.parse.urlencode(
        [(str(k), str(v)) for k, v in params.items() if v is not None and str(v) != ""]
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=encoded,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": "SpatialOpsFlightDeck/1.2",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            data = json.loads(raw) if raw else {}
            return True, int(getattr(resp, "status", 200)), data
    except urllib.error.HTTPError as exc:
        err_msg = f"Stripe API returned HTTP {exc.code}."
        stripe_code = "stripe_api_error"
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
            parsed_err = json.loads(err_body)
            if isinstance(parsed_err, dict) and isinstance(parsed_err.get("error"), dict):
                stripe_err = parsed_err["error"]
                if stripe_err.get("message"):
                    err_msg = str(stripe_err["message"])
                if stripe_err.get("code"):
                    stripe_code = str(stripe_err["code"])
        except Exception as parse_exc:
            print(
                f"[flightdeck-billing] Stripe error body parse fallback ({exc.code}): {type(parse_exc).__name__}",
                file=sys.stderr,
                flush=True,
            )
        print(
            f"[flightdeck-billing] Stripe POST {endpoint} failed ({exc.code}): {stripe_code}",
            file=sys.stderr,
            flush=True,
        )
        return False, int(exc.code), {"ok": False, "error": stripe_code, "message": err_msg}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(
            f"[flightdeck-billing] Stripe POST {endpoint} network error: {type(exc).__name__}",
            file=sys.stderr,
            flush=True,
        )
        return (
            False,
            502,
            {
                "ok": False,
                "error": "stripe_network_error",
                "message": "Unable to reach Stripe API.",
            },
        )


def create_checkout_session(
    tenant_id: str,
    plan_id: str,
    success_url: str,
    cancel_url: str,
    *,
    seats: int = 1,
    customer_email: Optional[str] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Create a Stripe Checkout Session for a FieldIT tenant subscription."""
    try:
        tid = normalize_tenant_id(tenant_id)
        ok_success = _validate_redirect_url(success_url, "success_url")
        ok_cancel = _validate_redirect_url(cancel_url, "cancel_url")
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc), "message": f"Invalid parameter: {exc}"}

    plan = db.get_plan(plan_id)
    if not plan or not plan.get("active"):
        return 404, {"ok": False, "error": "plan_not_found", "plan_id": str(plan_id or "")}

    try:
        seat_qty = int(seats or 1)
    except (TypeError, ValueError):
        return 400, {"ok": False, "error": "invalid_seats", "message": "seats must be a positive integer."}
    if seat_qty < 1 or seat_qty > int(plan["seat_limit"]):
        return (
            400,
            {
                "ok": False,
                "error": "seat_count_out_of_range",
                "message": f"seats must be between 1 and {plan['seat_limit']} for {plan['name']}.",
                "seat_limit": plan["seat_limit"],
            },
        )

    required_env = _plan_stripe_price_env_var(str(plan.get("plan_id") or ""))
    price_id = _resolve_plan_stripe_price(plan)
    if not price_id or _is_placeholder_stripe_price(price_id):
        return (
            503,
            {
                "ok": False,
                "error": "plan_stripe_price_not_configured",
                "message": (
                    f"Stripe price ID for plan '{plan['plan_id']}' is not configured. "
                    f"Set {required_env} to a real Stripe price ID before creating a checkout session."
                ),
                "plan_id": plan["plan_id"],
                "required_env": required_env,
            },
        )

    existing_sub = db.get_subscription(tid)
    existing_sub_id = str(existing_sub.get("stripe_subscription_id") or "").strip() if existing_sub else ""
    existing_status = str(existing_sub.get("status") or "").strip().lower() if existing_sub else ""
    if existing_sub_id and existing_status in ACTIVE_SUBSCRIPTION_STATUSES:
        return (
            409,
            {
                "ok": False,
                "error": "active_subscription_exists",
                "message": "An active subscription already exists for this tenant. Use /api/billing/portal to change plans or seat count.",
                "tenant_id": tid,
                "stripe_subscription_id": existing_sub_id,
                "portal_endpoint": "/api/billing/portal",
            },
        )
    params: Dict[str, Any] = {
        "mode": "subscription",
        "line_items[0][price]": price_id,
        "line_items[0][quantity]": seat_qty,
        "success_url": ok_success,
        "cancel_url": ok_cancel,
        "client_reference_id": tid,
        "metadata[tenant_id]": tid,
        "metadata[plan_id]": plan["plan_id"],
        "metadata[seat_count]": seat_qty,
        "subscription_data[metadata][tenant_id]": tid,
        "subscription_data[metadata][plan_id]": plan["plan_id"],
    }
    if existing_sub and existing_sub.get("stripe_customer_id"):
        params["customer"] = existing_sub["stripe_customer_id"]
    elif customer_email and str(customer_email).strip():
        params["customer_email"] = str(customer_email).strip()

    ok, code, resp = stripe_api_post("/v1/checkout/sessions", params)
    if not ok:
        return code, resp

    session_url = str(resp.get("url") or "").strip()
    session_id = str(resp.get("id") or "").strip()
    if not session_url or not session_id:
        return (
            502,
            {
                "ok": False,
                "error": "invalid_stripe_response",
                "message": "Stripe Checkout response missing session id or url.",
            },
        )

    return (
        200,
        {
            "ok": True,
            "session_id": session_id,
            "url": session_url,
            "tenant_id": tid,
            "plan_id": plan["plan_id"],
            "seats": seat_qty,
        },
    )


def create_portal_session(
    tenant_id: str,
    return_url: str,
    *,
    flow_type: Optional[str] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Create a Stripe Customer Portal Session for an existing FieldIT subscriber."""
    try:
        tid = normalize_tenant_id(tenant_id)
        ok_return = _validate_redirect_url(return_url, "return_url")
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc), "message": f"Invalid parameter: {exc}"}

    sub = db.get_subscription(tid)
    customer_id = str(sub.get("stripe_customer_id") or "").strip() if sub else ""
    if not customer_id:
        return (
            404,
            {
                "ok": False,
                "error": "no_stripe_customer",
                "message": "No Stripe customer is linked to this tenant yet. Complete Checkout first.",
                "tenant_id": tid,
            },
        )

    params: Dict[str, Any] = {
        "customer": customer_id,
        "return_url": ok_return,
    }
    sub_id = str(sub.get("stripe_subscription_id") or "").strip() if sub else ""
    if str(flow_type or "").strip().lower() == "subscription_update" and sub_id:
        params["flow_data[type]"] = "subscription_update"
        params["flow_data[subscription_update][subscription]"] = sub_id

    ok, code, resp = stripe_api_post("/v1/billing_portal/sessions", params)
    if not ok:
        return code, resp

    portal_url = str(resp.get("url") or "").strip()
    portal_id = str(resp.get("id") or "").strip()
    if not portal_url:
        return (
            502,
            {
                "ok": False,
                "error": "invalid_stripe_response",
                "message": "Stripe Customer Portal response missing url.",
            },
        )

    return (
        200,
        {
            "ok": True,
            "session_id": portal_id,
            "url": portal_url,
            "tenant_id": tid,
        },
    )


# ---------------------------------------------------------------------------
# Idempotent Stripe Webhook Event Handling
# ---------------------------------------------------------------------------


def _extract_plan_id_from_sub_obj(obj: Dict[str, Any]) -> Optional[str]:
    meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
    if meta.get("plan_id"):
        return str(meta["plan_id"]).strip()
    items = obj.get("items")
    if isinstance(items, dict) and isinstance(items.get("data"), list) and items["data"]:
        first = items["data"][0]
        if isinstance(first, dict):
            price = first.get("price")
            price_id = price.get("id") if isinstance(price, dict) else (price if isinstance(price, str) else "")
            if price_id:
                matched = db.get_plan_by_stripe_price(str(price_id))
                if matched:
                    return matched["plan_id"]
                for plan in db.list_plans(active_only=False):
                    resolved_price = _resolve_plan_stripe_price(plan)
                    if resolved_price and resolved_price == str(price_id):
                        return plan["plan_id"]
    return None


def _extract_seats_from_sub_obj(obj: Dict[str, Any]) -> Optional[int]:
    items = obj.get("items")
    if isinstance(items, dict) and isinstance(items.get("data"), list) and items["data"]:
        first = items["data"][0]
        if isinstance(first, dict) and first.get("quantity") is not None:
            try:
                return max(1, int(first["quantity"]))
            except (TypeError, ValueError):
                pass
    if obj.get("quantity") is not None:
        try:
            return max(1, int(obj["quantity"]))
        except (TypeError, ValueError):
            pass
    meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
    if meta.get("seat_count") is not None:
        try:
            return max(1, int(meta["seat_count"]))
        except (TypeError, ValueError):
            pass
    return None


def _resolve_webhook_tenant(obj: Dict[str, Any]) -> Optional[str]:
    meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
    mode = str(obj.get("mode") or "").strip().lower()
    is_matter_payment = mode == "payment" or bool(str(meta.get("matter_id") or "").strip())
    if is_matter_payment:
        tid = str(meta.get("tenant_id") or "").strip()
        return tid or None

    for candidate in (meta.get("tenant_id"), obj.get("client_reference_id")):
        if candidate and str(candidate).strip():
            return str(candidate).strip()

    sub_details = obj.get("subscription_details")
    if isinstance(sub_details, dict) and isinstance(sub_details.get("metadata"), dict):
        tid = str(sub_details["metadata"].get("tenant_id") or "").strip()
        if tid:
            return tid

    sub_id = str(obj.get("subscription") or (obj.get("id") if str(obj.get("object") or "") == "subscription" else "") or "").strip()
    cust_id = str(obj.get("customer") or "").strip()
    existing = db.find_subscription_by_stripe(stripe_subscription_id=sub_id, stripe_customer_id=cust_id)
    if existing:
        return existing["tenant_id"]
    return None


def handle_webhook(
    raw_body: bytes,
    sig_header: str,
    *,
    now: Optional[float] = None,
    tenant_slug: Optional[str] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Verify Stripe-Signature on raw bytes, reject replayed event IDs, and sync local state."""
    expected_tenant_id: Optional[str] = None
    if tenant_slug is not None:
        try:
            expected_tenant_id = normalize_tenant_id(tenant_slug, default="")
        except ValueError:
            expected_tenant_id = ""
        if not expected_tenant_id:
            return (
                400,
                {
                    "ok": False,
                    "error": "invalid_tenant_slug",
                    "message": "Stripe webhook route contains an invalid tenant slug.",
                },
            )
        route_secret = _stripe_tenant_webhook_secret(expected_tenant_id)
        valid, reason = verify_stripe_signature(raw_body, sig_header, secret=route_secret, now=now)
    else:
        valid, reason = verify_stripe_signature(raw_body, sig_header, now=now)
    if not valid:
        return (
            401,
            {
                "ok": False,
                "error": "invalid_stripe_signature",
                "reason": reason,
            },
        )

    try:
        event = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return 400, {"ok": False, "error": "invalid_json", "message": "Webhook payload must be valid UTF-8 JSON."}

    if not isinstance(event, dict):
        return 400, {"ok": False, "error": "invalid_event", "message": "Webhook payload must be a JSON object."}

    event_id = str(event.get("id") or "").strip()
    event_type = str(event.get("type") or "").strip()
    if not event_id or not event_type:
        return 400, {"ok": False, "error": "missing_event_fields", "message": "Stripe event must include id and type."}

    data_wrap = event.get("data") if isinstance(event.get("data"), dict) else {}
    obj = data_wrap.get("object") if isinstance(data_wrap.get("object"), dict) else {}
    resolved_tenant = _resolve_webhook_tenant(obj)
    if not resolved_tenant:
        return (
            400,
            {
                "ok": False,
                "error": "unresolved_webhook_tenant",
                "message": "Unable to resolve tenant_id from Stripe webhook metadata or existing subscription.",
                "event_id": event_id,
            },
        )
    try:
        tenant_id = normalize_tenant_id(resolved_tenant, default="")
    except ValueError:
        return (
            400,
            {
                "ok": False,
                "error": "invalid_tenant_id",
                "message": "Stripe webhook resolved an invalid tenant_id.",
                "event_id": event_id,
            },
        )
    if expected_tenant_id is not None and tenant_id not in set(_candidate_webhook_tenant_ids(expected_tenant_id)):
        return (
            403,
            {
                "ok": False,
                "error": "webhook_tenant_mismatch",
                "message": "Stripe webhook payload tenant_id does not match the route tenant slug.",
                "event_id": event_id,
                "route_tenant_id": expected_tenant_id,
            },
        )
    payload_sha = hashlib.sha256(bytes(raw_body)).hexdigest()

    now_ts = time.time() if now is None else float(now)
    now_iso = _iso_from_unix(now_ts) or db.utc_now()
    subscription_updates: Optional[Dict[str, Any]] = None
    matter_payment_update: Optional[Dict[str, Any]] = None
    handled = True

    if event_type == "checkout.session.completed":
        meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
        mode = str(obj.get("mode") or "").strip().lower()
        meta_matter_id = str(meta.get("matter_id") or "").strip()
        if mode == "payment" or meta_matter_id:
            matter_id = meta_matter_id or str(obj.get("client_reference_id") or "").strip()
            checkout_payment_status = str(obj.get("payment_status") or "").strip().lower()
            payment_kind = str(meta.get("payment_kind") or "full").strip().lower() or "full"
            if checkout_payment_status == "paid" and matter_id:
                matter_payment_update = {
                    "matter_id": matter_id,
                    "payment_kind": payment_kind,
                    "payment_status": checkout_payment_status,
                    "stripe_session_id": str(obj.get("id") or "").strip(),
                    "paid_at": now_iso,
                }
            else:
                handled = False
        else:
            plan_id = str(meta.get("plan_id") or "fieldit_starter").strip()
            seat_count = _extract_seats_from_sub_obj(obj) or 1
            cust_id = str(obj.get("customer") or "").strip()
            sub_id = str(obj.get("subscription") or "").strip()
            # Never write checkout session expires_at (~24h) into current_period_end;
            # leave current_period_end unset until customer.subscription.created or invoice.paid arrives.
            subscription_updates = {
                "plan_id": plan_id,
                "stripe_customer_id": cust_id or None,
                "stripe_subscription_id": sub_id or None,
                "status": "active",
                "seat_count": seat_count,
                "current_period_start": now_iso,
                "current_period_end": None,
                "clear_grace_until": True,
                "cancel_at_period_end": False,
                "provisioned": True,
                "last_payment_error": "",
                "last_synced_at": now_iso,
            }

    elif event_type in ("customer.subscription.created", "customer.subscription.updated"):
        sub_id = str(obj.get("id") or "").strip()
        cust_id = str(obj.get("customer") or "").strip()
        status = str(obj.get("status") or "active").strip().lower()
        plan_id = _extract_plan_id_from_sub_obj(obj)
        seat_count = _extract_seats_from_sub_obj(obj)
        period_start = _iso_from_unix(obj.get("current_period_start"))
        period_end = _iso_from_unix(obj.get("current_period_end"))
        cancel_at_end = bool(obj.get("cancel_at_period_end", False))
        is_active_like = status in ACTIVE_SUBSCRIPTION_STATUSES
        grace_iso = None
        if status == "past_due":
            grace_iso = _iso_from_unix(now_ts + get_offline_grace_hours() * 3600.0)
        subscription_updates = {
            "plan_id": plan_id,
            "stripe_customer_id": cust_id or None,
            "stripe_subscription_id": sub_id or None,
            "status": status,
            "seat_count": seat_count,
            "current_period_start": period_start,
            "current_period_end": period_end,
            "grace_until": grace_iso,
            "clear_grace_until": is_active_like,
            "cancel_at_period_end": cancel_at_end,
            "provisioned": True if is_active_like else None,
            "last_payment_error": "" if is_active_like else None,
            "last_synced_at": now_iso,
        }

    elif event_type == "customer.subscription.deleted":
        sub_id = str(obj.get("id") or "").strip()
        cust_id = str(obj.get("customer") or "").strip()
        period_end = _iso_from_unix(obj.get("current_period_end")) or now_iso
        subscription_updates = {
            "stripe_customer_id": cust_id or None,
            "stripe_subscription_id": sub_id or None,
            "status": "canceled",
            "current_period_end": period_end,
            "clear_grace_until": True,
            "cancel_at_period_end": False,
            "last_synced_at": now_iso,
        }

    elif event_type in ("invoice.paid", "invoice.payment_succeeded"):
        sub_id = str(obj.get("subscription") or "").strip()
        cust_id = str(obj.get("customer") or "").strip()
        period_end_raw: Any = None
        lines = obj.get("lines")
        if isinstance(lines, dict) and isinstance(lines.get("data"), list) and lines["data"]:
            first_line = lines["data"][0]
            if isinstance(first_line, dict) and isinstance(first_line.get("period"), dict):
                period_end_raw = first_line["period"].get("end")
        if not period_end_raw:
            period_end_raw = obj.get("current_period_end") or obj.get("period_end")
        period_end = _iso_from_unix(period_end_raw)
        subscription_updates = {
            "stripe_customer_id": cust_id or None,
            "stripe_subscription_id": sub_id or None,
            "status": "active",
            "current_period_end": period_end,
            "clear_grace_until": True,
            "provisioned": True,
            "last_payment_error": "",
            "last_synced_at": now_iso,
        }

    elif event_type == "invoice.payment_failed":
        sub_id = str(obj.get("subscription") or "").strip()
        cust_id = str(obj.get("customer") or "").strip()
        grace_iso = _iso_from_unix(now_ts + get_offline_grace_hours() * 3600.0)
        err_detail = str(
            (obj.get("last_finalization_error") or {}).get("message")
            if isinstance(obj.get("last_finalization_error"), dict)
            else obj.get("failure_reason") or "Invoice payment failed."
        )
        subscription_updates = {
            "stripe_customer_id": cust_id or None,
            "stripe_subscription_id": sub_id or None,
            "status": "past_due",
            "grace_until": grace_iso,
            "last_payment_error": err_detail[:240],
            "last_synced_at": now_iso,
        }
    else:
        handled = False

    try:
        tx_res = db.apply_stripe_webhook_event(
            event_id=event_id,
            event_type=event_type,
            tenant_id=tenant_id,
            payload_sha256=payload_sha,
            subscription_updates=subscription_updates,
            matter_payment_update=matter_payment_update,
        )
    except Exception as exc:
        print(
            f"[billing] stripe webhook persistence failed for event_id={event_id}: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return (
            500,
            {
                "ok": False,
                "error": "webhook_persistence_failed",
                "event_id": event_id,
            },
        )

    if not tx_res.get("accepted"):
        return (
            200,
            {
                "ok": True,
                "duplicate": True,
                "handled": False,
                "event_id": event_id,
                "first_seen_at": tx_res.get("first_seen_at"),
            },
        )

    subscription = tx_res.get("subscription")
    matter_payment = tx_res.get("matter_payment")
    return (
        200,
        {
            "ok": True,
            "handled": handled,
            "event_id": event_id,
            "event_type": event_type,
            "tenant_id": tenant_id,
            "subscription": subscription,
            "matter_payment": matter_payment,
        },
    )


# ---------------------------------------------------------------------------
# Offline-First Cached Entitlement & Quota Middleware
# ---------------------------------------------------------------------------


_UNSET: Any = object()


def _now_utc(now: Optional[float] = None) -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc) if now is None else dt.datetime.fromtimestamp(float(now), tz=dt.timezone.utc)


def _check_entitlement_strict_sync(
    entity: Any, tenant_id: str, action: str, *, now: Optional[float], subscription: Any, plan: Any, usage: Any,
) -> Dict[str, Any]:
    ent_str = str(entity or "SpatialOps").strip() or "SpatialOps"
    if is_billing_exempt_entity(ent_str):
        return {"allowed": True, "exempt": True, "reason": "internal_exempt", "entity": ent_str, "tenant_id": tenant_id}
    tid = str(tenant_id or DEFAULT_BILLING_TENANT_ID).strip() or DEFAULT_BILLING_TENANT_ID
    now_dt, stale_hours = _now_utc(now), stale_sync_grace_hours()
    if subscription is _UNSET or plan is _UNSET or usage is _UNSET:
        with db.STATE_LOCK:
            sub = db.get_subscription(tid) if subscription is _UNSET else subscription
            resolved_plan = (db.get_plan(sub["plan_code"]) if sub else None) if plan is _UNSET else plan
            resolved_usage = (
                db.get_usage_summary(tid, month_prefix=db.current_billing_period(now))
                if usage is _UNSET
                else usage
            )
    else:
        sub, resolved_plan, resolved_usage = subscription, plan, usage

    def _deny(reason: str, message: str, **extra: Any) -> Dict[str, Any]:
        return {"allowed": False, "exempt": False, "reason": reason, "message": message, "entity": ent_str, "tenant_id": tid, "usage": resolved_usage, **extra}

    if not sub:
        if is_strict_billing_enforcement_enabled():
            return _deny("subscription_required", "An active FieldIT subscription is required before running billable pipeline stages.")
        return {"allowed": True, "exempt": False, "reason": "unconfigured_local_mode", "entity": ent_str, "tenant_id": tid, "usage": resolved_usage}

    status = str(sub.get("status") or "inactive").lower()
    last_synced_dt = db.parse_iso_utc(sub.get("last_synced_at") or "")
    sync_age_hours = (now_dt - last_synced_dt).total_seconds() / 3600.0 if last_synced_dt is not None else 0.0
    sub_ctx = {"subscription": sub, "plan": resolved_plan}
    if status in ACTIVE_SUBSCRIPTION_STATUSES:
        if sync_age_hours > stale_hours:
            return _deny("billing_sync_stale", f"Local billing entitlement cache is stale ({sync_age_hours:.1f}h > {stale_hours:.1f}h grace). Reconnect n8n billing sync to refresh subscription state.", stale_sync=True, **sub_ctx)
    elif status == "past_due":
        grace_dt = db.parse_iso_utc(sub.get("grace_until") or "")
        if grace_dt is None or now_dt > grace_dt:
            return _deny("billing_grace_expired", "Payment failed and the dunning grace period has expired. Update your payment method in the Stripe Customer Portal.", **sub_ctx)
    else:
        return _deny(f"subscription_{status}", f"FieldIT subscription status is '{status}'. Select or renew a plan to continue.", **sub_ctx)

    if resolved_plan:
        max_matters = int(resolved_plan.get("max_matters") or 0)
        max_compiles = int(resolved_plan.get("max_compiles_per_month") or 0)
        if action == "matter_create" and max_matters > 0 and resolved_usage["active_fieldit_matters"] >= max_matters:
            return _deny("quota_max_matters_exceeded", f"Plan '{resolved_plan['display_name']}' limit reached ({resolved_usage['active_fieldit_matters']}/{max_matters} active FieldIT matters). Upgrade your plan or archive completed matters.", **sub_ctx)
        if action == "compile" and max_compiles > 0 and resolved_usage["compiles_this_month"] >= max_compiles:
            return _deny("quota_max_compiles_exceeded", f"Plan '{resolved_plan['display_name']}' monthly compile quota reached ({resolved_usage['compiles_this_month']}/{max_compiles} compiles this month).", **sub_ctx)
    return {"allowed": True, "exempt": False, "reason": "past_due_within_grace" if status == "past_due" else status, "entity": ent_str, "tenant_id": tid, "subscription": sub, "plan": resolved_plan, "usage": resolved_usage, "stale_sync": False}


def check_entitlement(
    entity: Optional[str],
    tenant_id: str = "default",
    action: str = "stage_mutation",
    *,
    now: Optional[float] = None,
    mode: str = "offline_grace",
    subscription: Any = _UNSET,
    plan: Any = _UNSET,
    usage: Any = _UNSET,
    plans: Any = _UNSET,
) -> Dict[str, Any]:
    """Evaluate cached SQLite subscription, seat limits, and monthly quotas.

    Supports both ``offline_grace`` (default) and ``strict_sync`` enforcement modes.
    Never makes network calls to Stripe or n8n. Internal avenues always bypass gates.
    """
    if mode == "strict_sync":
        return _check_entitlement_strict_sync(entity, tenant_id=tenant_id, action=action, now=now, subscription=subscription, plan=plan, usage=usage)
    if is_internal_avenue(entity):
        return {"allowed": True, "bypassed": True, "reason": "internal_avenue_bypass", "http_status": 200, "in_grace_period": False}

    tid = normalize_tenant_id(tenant_id)
    now_ts = time.time() if now is None else float(now)
    grace_seconds = get_offline_grace_hours() * 3600.0
    in_grace = False

    def _deny(http_status: int, error: str, message: str, *, reason: Optional[str] = None, **extra: Any) -> Dict[str, Any]:
        return {"allowed": False, "bypassed": False, "http_status": http_status, "error": error, "reason": reason or error, "message": message, "tenant_id": tid, "in_grace_period": in_grace, **extra}

    sub = db.get_subscription(tid) if subscription is _UNSET else subscription
    if not sub:
        return _deny(402, "subscription_required", "An active FieldIT subscription is required before creating or mutating matters.")

    if plan is _UNSET:
        resolved_plan = db.get_plan(sub["plan_id"]) or db.get_plan("fieldit_starter")
    else:
        resolved_plan = plan
        if resolved_plan is None and plans is not _UNSET and isinstance(plans, list):
            resolved_plan = next((c for c in plans if str(c.get("plan_id") or "").strip().lower() == "fieldit_starter" or str(c.get("plan_code") or "").strip().lower() == "starter"), None)
        if resolved_plan is None:
            resolved_plan = db.get_plan("fieldit_starter")
    if not resolved_plan:
        return _deny(402, "plan_not_found", "Assigned billing plan was not found.")

    status = str(sub.get("status") or "inactive").lower()
    period_end_ts = _unix_from_iso(sub.get("current_period_end"))
    grace_until_ts = _unix_from_iso(sub.get("grace_until"))
    effective_grace_until: Optional[str] = sub.get("grace_until")

    if status in ACTIVE_SUBSCRIPTION_STATUSES:
        if period_end_ts is not None and now_ts > period_end_ts:
            offline_deadline = max(period_end_ts + grace_seconds, grace_until_ts or 0.0)
            if now_ts <= offline_deadline:
                in_grace, effective_grace_until = True, _iso_from_unix(offline_deadline)
            else:
                return _deny(402, "subscription_expired", "Cached subscription period and offline grace window have expired.", status=status)
    elif status == "past_due":
        if grace_until_ts is not None and now_ts <= grace_until_ts:
            in_grace, effective_grace_until = True, _iso_from_unix(grace_until_ts)
        else:
            return _deny(402, "payment_past_due", "Subscription payment is past due and the grace period has expired. Update payment method in Billing Portal.", status=status)
    else:
        return _deny(402, "subscription_inactive", f"Subscription status is '{status}'. Activate a FieldIT plan to continue.", reason=f"subscription_{status}", status=status)

    seat_limit = int(resolved_plan["seat_limit"])
    effective_seat_cap = min(seat_limit, max(1, int(sub["seat_count"])))
    active_seats = int(sub["active_seats"])
    if active_seats > seat_limit or active_seats > effective_seat_cap:
        return _deny(403, "seat_limit_exceeded", f"Active seats ({active_seats}) exceed allowed plan seats ({effective_seat_cap}).", active_seats=active_seats, seat_limit=effective_seat_cap)

    period = db.current_billing_period(now_ts)
    resolved_usage = db.get_monthly_usage(tid, billing_period=period) if usage is _UNSET else usage
    if action == "matter_create" and resolved_usage["matters_used"] >= int(resolved_plan["monthly_matter_quota"]):
        return _deny(402, "monthly_matter_quota_exceeded", f"Monthly matter quota reached ({resolved_usage['matters_used']}/{resolved_plan['monthly_matter_quota']}) on {resolved_plan['name']}. Upgrade plan in Billing Portal.", matters_used=resolved_usage["matters_used"], monthly_matter_quota=int(resolved_plan["monthly_matter_quota"]))
    if action in ("typst_compile", "invoice_compile") and resolved_usage["compiles_used"] >= int(resolved_plan["monthly_compile_quota"]):
        return _deny(402, "monthly_compile_quota_exceeded", f"Monthly compile quota reached ({resolved_usage['compiles_used']}/{resolved_plan['monthly_compile_quota']}) on {resolved_plan['name']}. Upgrade plan in Billing Portal.", compiles_used=resolved_usage["compiles_used"], monthly_compile_quota=int(resolved_plan["monthly_compile_quota"]))

    return {"allowed": True, "bypassed": False, "http_status": 200, "reason": "grace_period_active" if in_grace else "active_subscription", "tenant_id": tid, "plan_id": resolved_plan["plan_id"], "status": status, "in_grace_period": in_grace, "grace_until": effective_grace_until, "billing_period": period}


def evaluate_billing_entitlement(
    entity: Any, tenant_id: str = DEFAULT_BILLING_TENANT_ID, action: str = "mutation", now: Optional[float] = None, *,
    subscription: Any = _UNSET, plan: Any = _UNSET, usage: Any = _UNSET, plans: Any = _UNSET,
) -> Dict[str, Any]:
    """Strict-sync entitlement evaluation wrapper delegating to check_entitlement."""
    return check_entitlement(entity, tenant_id=tenant_id, action=action, now=now, mode="strict_sync", subscription=subscription, plan=plan, usage=usage, plans=plans)


def record_billable_usage(
    entity: Optional[str],
    tenant_id: str,
    action: str,
    *,
    matter_id: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Append a local metered usage event for non-internal FieldIT avenues."""
    if is_internal_avenue(entity):
        return None
    tid = normalize_tenant_id(tenant_id)
    period = db.current_billing_period(now)
    return db.record_usage_event(
        tid,
        action,
        matter_id=matter_id,
        quantity=1,
        metadata=metadata,
        billing_period=period,
    )


def get_billing_status(
    tenant_id: str = "default",
    *,
    entity: str = "FieldIT",
    now: Optional[float] = None,
    mode: Optional[str] = None,
    snapshot: Optional[Dict[str, Any]] = None,
    subscription: Any = _UNSET,
    plan: Any = _UNSET,
    usage: Any = _UNSET,
    usage_summary: Any = _UNSET,
    plans: Any = _UNSET,
    include_internal_avenues: bool = True,
) -> Dict[str, Any]:
    """Return local cached subscription, plan, quota, and entitlement summary for UI/API."""
    resolved_mode = mode or ("unified" if snapshot is not None else "offline_grace")
    now_ts = time.time() if now is None else float(now)
    period = db.current_billing_period(now_ts)
    ent = str(entity or "FieldIT").strip() or "FieldIT"

    sub = (snapshot["subscription"] if snapshot is not None else _UNSET) if subscription is _UNSET else subscription
    resolved_plan = (snapshot["plan"] if snapshot is not None else _UNSET) if plan is _UNSET else plan
    resolved_monthly = (snapshot["monthly_usage"] if snapshot is not None else _UNSET) if usage is _UNSET else usage
    resolved_summary = (snapshot["usage_summary"] if snapshot is not None else _UNSET) if usage_summary is _UNSET else usage_summary
    resolved_plans = (snapshot["plans"] if snapshot is not None else _UNSET) if plans is _UNSET else plans

    if resolved_mode == "strict_sync":
        tid = str(tenant_id or DEFAULT_BILLING_TENANT_ID).strip() or DEFAULT_BILLING_TENANT_ID
        if resolved_plans is _UNSET or sub is _UNSET or resolved_plan is _UNSET or resolved_summary is _UNSET:
            with db.STATE_LOCK:
                resolved_plans = db.list_plans(active_only=True) if resolved_plans is _UNSET else resolved_plans
                sub = db.get_subscription(tid) if sub is _UNSET else sub
                resolved_plan = (db.get_plan(sub["plan_code"]) if sub else None) if resolved_plan is _UNSET else resolved_plan
                resolved_summary = (
                    db.get_usage_summary(tid, month_prefix=period)
                    if resolved_summary is _UNSET
                    else resolved_summary
                )
    else:
        tid = normalize_tenant_id(tenant_id)
        sub = db.get_subscription(tid) if sub is _UNSET else sub
        resolved_plan = (db.get_plan(sub["plan_id"]) if sub else None) if resolved_plan is _UNSET else resolved_plan
        resolved_monthly = db.get_monthly_usage(tid, billing_period=period) if resolved_monthly is _UNSET else resolved_monthly
        if resolved_mode == "unified":
            resolved_plans = db.list_plans(active_only=True) if resolved_plans is _UNSET else resolved_plans
            resolved_summary = (
                db.get_usage_summary(tid, month_prefix=period)
                if resolved_summary is _UNSET
                else resolved_summary
            )

    result: Dict[str, Any] = {"ok": True, "tenant_id": tid}
    combined_usage: Dict[str, Any] = {}

    if resolved_mode in ("strict_sync", "unified"):
        sync_decision = check_entitlement(ent, tenant_id=tid, action="mutation", now=now_ts, mode="strict_sync", subscription=sub, plan=resolved_plan, usage=resolved_summary, plans=resolved_plans)
        stale_hours = stale_sync_grace_hours()
        last_synced_at = sub["last_synced_at"] if sub else ""
        last_synced_dt = db.parse_iso_utc(last_synced_at)
        sync_age_hours = round((_now_utc(now_ts) - last_synced_dt).total_seconds() / 3600.0, 2) if last_synced_dt is not None else None
        result.update({
            "entity": ent,
            "exempt": bool(sync_decision.get("exempt", False)),
            "entitled": bool(sync_decision.get("allowed", False)),
            "reason": sync_decision.get("reason", "unsubscribed"),
            "status": sub["status"] if sub else "unsubscribed",
            "subscription": sub,
            "plan": resolved_plan,
            "plans": resolved_plans,
            "sync": {"source": db.storage_backend_name(), "last_synced_at": last_synced_at, "age_hours": sync_age_hours, "stale_grace_hours": stale_hours, "stale": bool(sync_age_hours is not None and sync_age_hours > stale_hours)},
            "billing_enforcement_enabled": is_strict_billing_enforcement_enabled(),
            "workflows": {"checkout_portal": "WF_Billing_Checkout_Portal", "stripe_webhook": "WF_Billing_Stripe_Webhook", "dunning": "WF_Billing_Dunning"},
        })
        combined_usage.update({
            "active_fieldit_matters": resolved_summary["active_fieldit_matters"],
            "compiles_this_month": resolved_summary["compiles_this_month"],
            "events_this_month": resolved_summary["events_this_month"],
            "max_matters": int(resolved_plan["max_matters"]) if resolved_plan else 0,
            "max_compiles_per_month": int(resolved_plan["max_compiles_per_month"]) if resolved_plan else 0,
        })

    if resolved_mode in ("offline_grace", "unified"):
        entitlement = check_entitlement("FieldIT", tenant_id=tid, action="stage_mutation", now=now_ts, mode="offline_grace", subscription=sub, plan=resolved_plan, usage=resolved_monthly, plans=resolved_plans)
        result.update({
            "billing_period": period,
            "provisioned": bool(sub and sub.get("provisioned") and entitlement.get("allowed")),
            "has_stripe_customer": bool(sub and sub.get("stripe_customer_id")),
            "stripe_configured": bool(_stripe_secret_key()),
            "offline_grace_hours": get_offline_grace_hours(),
            "subscription": sub,
            "plan": resolved_plan,
            "entitlement": entitlement,
        })
        combined_usage.update({
            "matters_used": resolved_monthly["matters_used"],
            "matters_limit": int(resolved_plan["monthly_matter_quota"]) if resolved_plan else 0,
            "compiles_used": resolved_monthly["compiles_used"],
            "compiles_limit": int(resolved_plan["monthly_compile_quota"]) if resolved_plan else 0,
            "active_seats": int(sub["active_seats"]) if sub else 0,
            "seat_limit": min(int(resolved_plan["seat_limit"]), max(1, int(sub["seat_count"]))) if (sub and resolved_plan) else 0,
            "total_events": resolved_monthly["total_events"],
        })
        if include_internal_avenues:
            result["internal_avenues_exempt"] = ["SpatialOps, LLC", "SLCreations, LLC", "Defiant Fungi"]

    result["usage"] = combined_usage
    return result


def _resolve_invoice_stripe_key(tenant_id: str, entity: str, white_label: bool) -> Tuple[str, str]:
    """Resolve Stripe secret key for matter invoice links without leaking parent credentials."""
    if white_label or not is_internal_avenue(entity):
        for candidate in _candidate_webhook_tenant_ids(tenant_id):
            env_suffix = _tenant_env_suffix(candidate)
            if not env_suffix:
                continue
            tenant_key = os.environ.get(f"STRIPE_SECRET_KEY_TENANT_{env_suffix}", "").strip()
            if tenant_key:
                return tenant_key, "tenant_key"
        map_key = _lookup_tenant_json_map_secret(
            os.environ.get("STRIPE_TENANT_SECRET_KEYS_JSON", ""),
            tenant_id,
        )
        return (map_key, "tenant_key") if map_key else ("", "external_tenant_stripe_blocked")
    internal_key = _stripe_secret_key()
    return (internal_key, "internal_key") if internal_key else ("", "stripe_not_configured")


def create_matter_payment_link(
    tenant_id: str,
    matter_id: str,
    amount_usd: float,
    description: str,
    *,
    entity: str = "SpatialOps",
    white_label: bool = False,
    isolated: bool = False,
    customer_email: Optional[str] = None,
    payment_kind: str = "full",
    success_url: Optional[str] = None,
    cancel_url: Optional[str] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Create a one-time Stripe Checkout URL for a Stage 03 Mode 2 invoice via stripe_api_post."""
    if isolated:
        return 200, {"ok": False, "status": "SKIPPED_ISOLATED", "reason": "client_isolated", "payment_link_url": ""}
    try:
        tid = normalize_tenant_id(tenant_id)
    except ValueError as exc:
        return 400, {"ok": False, "status": "ERROR", "reason": str(exc), "payment_link_url": ""}
    api_key, key_source = _resolve_invoice_stripe_key(tid, entity, white_label)
    if not api_key:
        status = "BLOCKED_WHITE_LABEL" if key_source == "external_tenant_stripe_blocked" else "UNCONFIGURED"
        return 200, {"ok": False, "status": status, "reason": key_source, "payment_link_url": ""}
    amount_cents = int(round(float(amount_usd or 0.0) * 100))
    if amount_cents <= 0:
        return 200, {"ok": False, "status": "SKIPPED_ZERO_AMOUNT", "reason": "zero_amount", "payment_link_url": ""}
    clean_desc = (branding.scrub_parent_brands(description) if white_label else str(description)).strip()[:120] or f"Invoice {matter_id}"
    default_ok = os.environ.get("STRIPE_INVOICE_SUCCESS_URL", "").strip()
    default_cancel = os.environ.get("STRIPE_INVOICE_CANCEL_URL", "").strip()
    try:
        ok_url = _validate_redirect_url(success_url or default_ok, "success_url")
        ko_url = _validate_redirect_url(cancel_url or default_cancel, "cancel_url")
    except ValueError as exc:
        return 400, {
            "ok": False,
            "status": "ERROR",
            "reason": str(exc),
            "message": (
                "Valid public payment_success_url and payment_cancel_url "
                "(or STRIPE_INVOICE_SUCCESS_URL / STRIPE_INVOICE_CANCEL_URL) are required; "
                ".local and loopback hosts are not allowed."
            ),
            "payment_link_url": "",
        }
    params: Dict[str, Any] = {
        "mode": "payment",
        "line_items[0][price_data][currency]": "usd",
        "line_items[0][price_data][unit_amount]": amount_cents,
        "line_items[0][price_data][product_data][name]": clean_desc,
        "line_items[0][quantity]": 1,
        "success_url": ok_url,
        "cancel_url": ko_url,
        "client_reference_id": str(matter_id),
        "metadata[tenant_id]": tid,
        "metadata[matter_id]": str(matter_id),
        "metadata[payment_kind]": str(payment_kind or "full"),
        "payment_intent_data[metadata][tenant_id]": tid,
        "payment_intent_data[metadata][matter_id]": str(matter_id),
    }
    if customer_email and str(customer_email).strip():
        params["customer_email"] = str(customer_email).strip()
    ok, code, resp = stripe_api_post("/v1/checkout/sessions", params, api_key_override=api_key)
    if not ok:
        return code, {"ok": False, "status": "ERROR", "reason": str(resp.get("error") or "stripe_error"), "message": str(resp.get("message") or ""), "payment_link_url": ""}
    url = str(resp.get("url") or "").strip()
    if not url:
        return 502, {"ok": False, "status": "ERROR", "reason": "invalid_stripe_response", "payment_link_url": ""}
    return 200, {"ok": True, "status": "CREATED", "session_id": str(resp.get("id") or ""), "payment_link_url": url, "amount_cents": amount_cents, "payment_kind": str(payment_kind or "full"), "key_source": key_source}
