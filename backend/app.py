#!/usr/bin/env python3
"""
SpatialOps Flight Deck -- Live Telemetry, Multi-Matter SQLite WAL & RSI Control API
Listens on 127.0.0.1:8081 inside the FlightDeck container (reverse-proxied by Nginx at /api/*).
Enforces defense-in-depth Cloudflare Access JWT assertion check on tunnel requests.
"""
from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import hmac
import json
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(SCRIPT_DIR))
sys.path.insert(0, SCRIPT_DIR)
sys.path.insert(0, os.path.join(PROJECT_DIR, "scripts"))

import auth  # noqa: E402
import branding  # noqa: E402
import db  # noqa: E402
import integrations  # noqa: E402
import ollama_helpers  # noqa: E402
import print_pack  # noqa: E402
import routes_get  # noqa: E402
import routes_stage01  # noqa: E402
import routes_stage02  # noqa: E402
import routes_stage02c_04  # noqa: E402
from whitelabel import routes as routes_branding  # noqa: E402

AuthPrincipal = auth.AuthPrincipal
STATE_LOCK = db.STATE_LOCK
_JWKS_LOCK = threading.Lock()
_JWKS_CACHE: Dict[str, Any] = {"url": "", "expires_at": 0.0, "keys": []}
_JWKS_CACHE_BY_URL: Dict[str, Dict[str, Any]] = {}
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")
MAX_JSON_BODY_BYTES = 20_971_520

_BILLABLE_STAGE_ROUTES: Dict[str, Tuple[str, str, str]] = {
    "/api/matters": ("matter_create", "00", "matter_created"),
    "/api/stage01/voice": ("mutation", "01", "stage01_voice"),
    "/api/stage01/discover": ("mutation", "01", "stage01_discover"),
    "/api/stage01/lock_specs": ("mutation", "01", "stage01_lock_specs"),
    "/api/stage01b/score": ("mutation", "01b", "stage01b_score"),
    "/api/stage02/generate": ("mutation", "02", "stage02_generate"),
    "/api/stage02/revise": ("mutation", "02", "stage02_revise"),
    "/api/stage02/save": ("mutation", "02", "stage02_save"),
    "/api/stage02c/compile": ("compile", "02c", "typst_compile"),
    "/api/stage03m1/estimate": ("mutation", "03-m1", "stage03m1_estimate"),
    "/api/stage03m2/invoice": ("compile", "03-m2", "invoice_compile"),
    "/api/stage04/commit": ("mutation", "04", "stage04_commit"),
    "/api/rsi/run": ("mutation", "05", "stage05_rsi_run"),
}

ALLOWED_SUBSCRIPTION_STATUSES = frozenset(
    {"active", "trialing", "past_due", "canceled", "unpaid", "incomplete", "inactive"}
)
DEFAULT_BILLING_TENANT_ID = "fieldit-default"
DEFAULT_STALE_SYNC_GRACE_HOURS = 72.0
DEFAULT_HMAC_MAX_SKEW_SECONDS = 300.0


def _parse_iso_utc(raw: str) -> Optional[dt.datetime]:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def _now_utc(now: Optional[float] = None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(dt.timezone.utc)
    return dt.datetime.fromtimestamp(float(now), tz=dt.timezone.utc)


def is_billing_exempt_entity(entity: Any) -> bool:
    """Return True for internal avenues (SpatialOps, SLCreations, Defiant Fungi)."""
    raw = str(entity or "").strip()
    if not raw:
        return True
    try:
        key = branding.resolve_entity_key(raw)
        return key != "it_whitelabel"
    except ValueError:
        norm = raw.lower().replace("-", " ").replace("_", " ")
        return not any(tok in norm for tok in ("fieldit", "it field", "it whitelabel"))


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


def build_billing_hmac_header(secret: str, raw_body: bytes, timestamp: Optional[int] = None) -> str:
    """Compute X-Billing-Signature header value `t=<ts>,v1=<hex>`."""
    ts = int(time.time()) if timestamp is None else int(timestamp)
    signing_input = f"{ts}.".encode("utf-8") + raw_body
    digest = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).hexdigest()
    return f"t={ts},v1={digest}"


def verify_billing_hmac_signature(
    headers: Any,
    raw_body: bytes,
    now: Optional[float] = None,
) -> Tuple[bool, int, Dict[str, Any]]:
    """Verify dedicated HMAC-SHA256 signature for POST /api/internal/billing/sync."""
    secret = os.environ.get("FLIGHTDECK_BILLING_HMAC_SECRET", "").strip()
    if not secret:
        return (
            False,
            503,
            {
                "ok": False,
                "error": "billing_hmac_not_configured",
                "message": "FLIGHTDECK_BILLING_HMAC_SECRET must be configured for billing sync.",
            },
        )
    sig_header = _get_header(headers, "X-Billing-Signature")
    if not sig_header:
        return (
            False,
            401,
            {
                "ok": False,
                "error": "missing_billing_signature",
                "message": "X-Billing-Signature header is required.",
            },
        )
    ts_str = ""
    v1_hex = ""
    if "v1=" in sig_header:
        for part in sig_header.split(","):
            kv = part.strip().split("=", 1)
            if len(kv) != 2:
                continue
            k, v = kv[0].strip().lower(), kv[1].strip()
            if k == "t":
                ts_str = v
            elif k == "v1":
                v1_hex = v.lower()
    else:
        v1_hex = sig_header.strip().lower()
        ts_str = _get_header(headers, "X-Billing-Timestamp")
    if not ts_str or not v1_hex:
        return (
            False,
            401,
            {
                "ok": False,
                "error": "malformed_billing_signature",
                "message": "X-Billing-Signature must provide t=<unix_ts>,v1=<hmac_sha256_hex>.",
            },
        )
    try:
        ts_val = int(ts_str)
    except ValueError:
        return (
            False,
            401,
            {
                "ok": False,
                "error": "invalid_billing_timestamp",
                "message": "Billing signature timestamp must be a Unix integer.",
            },
        )
    now_ts = time.time() if now is None else float(now)
    try:
        max_skew = float(
            os.environ.get("FLIGHTDECK_BILLING_MAX_SKEW_SECONDS", str(DEFAULT_HMAC_MAX_SKEW_SECONDS))
        )
    except (TypeError, ValueError):
        max_skew = DEFAULT_HMAC_MAX_SKEW_SECONDS
    if abs(now_ts - float(ts_val)) > max(1.0, max_skew):
        return (
            False,
            401,
            {
                "ok": False,
                "error": "stale_billing_timestamp",
                "message": "Billing sync request timestamp is outside the allowed replay window.",
            },
        )
    signing_input = f"{ts_val}.".encode("utf-8") + raw_body
    expected_hex = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(v1_hex, expected_hex):
        return (
            False,
            401,
            {
                "ok": False,
                "error": "invalid_billing_signature",
                "message": "HMAC-SHA256 signature verification failed.",
            },
        )
    return True, 200, {"timestamp": ts_val}


def handle_internal_billing_sync(
    headers: Any,
    raw_body: bytes,
    payload: Dict[str, Any],
    now: Optional[float] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Validate HMAC signature and atomically apply an idempotent billing sync event."""
    ok, code, err = verify_billing_hmac_signature(headers, raw_body, now=now)
    if not ok:
        return code, err

    event_id = str(payload.get("event_id") or _get_header(headers, "Idempotency-Key") or "").strip()
    if not event_id:
        return (
            400,
            {
                "ok": False,
                "error": "missing_event_id",
                "message": "event_id (or Idempotency-Key header) is required for idempotent billing sync.",
            },
        )

    tenant_id = str(payload.get("tenant_id") or DEFAULT_BILLING_TENANT_ID).strip() or DEFAULT_BILLING_TENANT_ID
    event_type = str(payload.get("event_type") or "subscription.synced").strip() or "subscription.synced"

    sub_in = payload.get("subscription") if isinstance(payload.get("subscription"), dict) else payload
    status = str(sub_in.get("status") or "").strip().lower()
    if status not in ALLOWED_SUBSCRIPTION_STATUSES:
        return (
            400,
            {
                "ok": False,
                "error": "invalid_subscription_status",
                "message": f"Unsupported subscription status: {status!r}",
                "allowed": sorted(ALLOWED_SUBSCRIPTION_STATUSES),
            },
        )

    plan_data = payload.get("plan") if isinstance(payload.get("plan"), dict) else None
    sub_data: Dict[str, Any] = {
        "entity": str(sub_in.get("entity") or payload.get("entity") or "FieldIT").strip(),
        "plan_code": str(sub_in.get("plan_code") or payload.get("plan_code") or "starter").strip().lower(),
        "status": status,
        "stripe_customer_id": sub_in.get("stripe_customer_id", payload.get("stripe_customer_id", "")),
        "stripe_subscription_id": sub_in.get("stripe_subscription_id", payload.get("stripe_subscription_id", "")),
        "current_period_end": sub_in.get("current_period_end", payload.get("current_period_end", "")),
        "cancel_at_period_end": bool(sub_in.get("cancel_at_period_end", payload.get("cancel_at_period_end", False))),
        "last_synced_at": str(sub_in.get("last_synced_at") or payload.get("last_synced_at") or db.utc_now()),
    }
    if "grace_until" in sub_in or "grace_until" in payload:
        sub_data["grace_until"] = sub_in.get("grace_until", payload.get("grace_until", ""))

    payload_sha = hashlib.sha256(raw_body).hexdigest()
    try:
        with STATE_LOCK:
            result = db.apply_billing_sync_event(
                event_id=event_id,
                tenant_id=tenant_id,
                event_type=event_type,
                payload_sha256=payload_sha,
                subscription_data=sub_data,
                plan_data=plan_data,
            )
    except ValueError as exc:
        return 400, {"ok": False, "error": "invalid_billing_payload", "message": str(exc)}

    if result.get("deduplicated"):
        return (
            409,
            {
                "ok": False,
                "error": "replayed_event_id",
                "deduplicated": True,
                "event_id": event_id,
                "first_seen_at": result.get("first_seen_at"),
                "message": "Billing sync event_id was already processed.",
            },
        )

    return (
        200,
        {
            "ok": True,
            "applied": True,
            "event_id": event_id,
            "tenant_id": tenant_id,
            "event_type": event_type,
            "subscription": result["subscription"],
            "plan": result["plan"],
        },
    )


def evaluate_billing_entitlement(
    entity: Any,
    tenant_id: str = DEFAULT_BILLING_TENANT_ID,
    action: str = "mutation",
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Evaluate local SQLite subscription status, grace windows, and usage quotas."""
    ent_str = str(entity or "SpatialOps").strip() or "SpatialOps"
    if is_billing_exempt_entity(ent_str):
        return {
            "allowed": True,
            "exempt": True,
            "reason": "internal_exempt",
            "entity": ent_str,
            "tenant_id": tenant_id,
        }

    tid = str(tenant_id or DEFAULT_BILLING_TENANT_ID).strip() or DEFAULT_BILLING_TENANT_ID
    now_dt = _now_utc(now)
    stale_hours = stale_sync_grace_hours()

    with STATE_LOCK:
        sub = db.get_subscription(tid)
        plan = db.get_plan(sub["plan_code"]) if sub else None
        usage = db.get_usage_summary(tid)

    if not sub:
        if is_strict_billing_enforcement_enabled():
            return {
                "allowed": False,
                "exempt": False,
                "reason": "subscription_required",
                "message": "An active FieldIT subscription is required before running billable pipeline stages.",
                "entity": ent_str,
                "tenant_id": tid,
                "usage": usage,
            }
        return {
            "allowed": True,
            "exempt": False,
            "reason": "unconfigured_local_mode",
            "entity": ent_str,
            "tenant_id": tid,
            "usage": usage,
        }

    status = str(sub.get("status") or "inactive").lower()
    last_synced_dt = _parse_iso_utc(sub.get("last_synced_at") or "")
    sync_age_hours = (
        (now_dt - last_synced_dt).total_seconds() / 3600.0
        if last_synced_dt is not None
        else 0.0
    )
    stale_sync = sync_age_hours > stale_hours

    if status in ("active", "trialing"):
        if stale_sync:
            return {
                "allowed": False,
                "exempt": False,
                "reason": "billing_sync_stale",
                "message": (
                    f"Local billing entitlement cache is stale ({sync_age_hours:.1f}h > {stale_hours:.1f}h grace). "
                    "Reconnect n8n billing sync to refresh subscription state."
                ),
                "entity": ent_str,
                "tenant_id": tid,
                "subscription": sub,
                "plan": plan,
                "usage": usage,
                "stale_sync": True,
            }
    elif status == "past_due":
        grace_dt = _parse_iso_utc(sub.get("grace_until") or "")
        if grace_dt is None or now_dt > grace_dt:
            return {
                "allowed": False,
                "exempt": False,
                "reason": "billing_grace_expired",
                "message": "Payment failed and the dunning grace period has expired. Update your payment method in the Stripe Customer Portal.",
                "entity": ent_str,
                "tenant_id": tid,
                "subscription": sub,
                "plan": plan,
                "usage": usage,
            }
    else:
        return {
            "allowed": False,
            "exempt": False,
            "reason": f"subscription_{status}",
            "message": f"FieldIT subscription status is '{status}'. Select or renew a plan to continue.",
            "entity": ent_str,
            "tenant_id": tid,
            "subscription": sub,
            "plan": plan,
            "usage": usage,
        }

    if plan:
        max_matters = int(plan.get("max_matters") or 0)
        max_compiles = int(plan.get("max_compiles_per_month") or 0)
        if action == "matter_create" and max_matters > 0 and usage["active_fieldit_matters"] >= max_matters:
            return {
                "allowed": False,
                "exempt": False,
                "reason": "quota_max_matters_exceeded",
                "message": (
                    f"Plan '{plan['display_name']}' limit reached ({usage['active_fieldit_matters']}/{max_matters} active FieldIT matters). "
                    "Upgrade your plan or archive completed matters."
                ),
                "entity": ent_str,
                "tenant_id": tid,
                "subscription": sub,
                "plan": plan,
                "usage": usage,
            }
        if action == "compile" and max_compiles > 0 and usage["compiles_this_month"] >= max_compiles:
            return {
                "allowed": False,
                "exempt": False,
                "reason": "quota_max_compiles_exceeded",
                "message": (
                    f"Plan '{plan['display_name']}' monthly compile quota reached "
                    f"({usage['compiles_this_month']}/{max_compiles} compiles this month)."
                ),
                "entity": ent_str,
                "tenant_id": tid,
                "subscription": sub,
                "plan": plan,
                "usage": usage,
            }

    reason = "past_due_within_grace" if status == "past_due" else status
    return {
        "allowed": True,
        "exempt": False,
        "reason": reason,
        "entity": ent_str,
        "tenant_id": tid,
        "subscription": sub,
        "plan": plan,
        "usage": usage,
        "stale_sync": False,
    }


def get_billing_status(
    tenant_id: str = DEFAULT_BILLING_TENANT_ID,
    entity: str = "FieldIT",
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Build local SQLite billing status payload for GET /api/billing/status."""
    tid = str(tenant_id or DEFAULT_BILLING_TENANT_ID).strip() or DEFAULT_BILLING_TENANT_ID
    ent = str(entity or "FieldIT").strip() or "FieldIT"
    with STATE_LOCK:
        plans = db.list_plans(active_only=True)
        sub = db.get_subscription(tid)
        plan = db.get_plan(sub["plan_code"]) if sub else None
        usage = db.get_usage_summary(tid)

    decision = evaluate_billing_entitlement(ent, tenant_id=tid, action="mutation", now=now)
    stale_hours = stale_sync_grace_hours()
    now_dt = _now_utc(now)
    last_synced_at = sub["last_synced_at"] if sub else ""
    last_synced_dt = _parse_iso_utc(last_synced_at)
    sync_age_hours = (
        round((now_dt - last_synced_dt).total_seconds() / 3600.0, 2)
        if last_synced_dt is not None
        else None
    )

    return {
        "ok": True,
        "tenant_id": tid,
        "entity": ent,
        "exempt": bool(decision.get("exempt", False)),
        "entitled": bool(decision.get("allowed", False)),
        "reason": decision.get("reason", "unsubscribed"),
        "status": sub["status"] if sub else "unsubscribed",
        "subscription": sub,
        "plan": plan,
        "plans": plans,
        "usage": {
            "active_fieldit_matters": usage["active_fieldit_matters"],
            "compiles_this_month": usage["compiles_this_month"],
            "events_this_month": usage["events_this_month"],
            "max_matters": int(plan["max_matters"]) if plan else 0,
            "max_compiles_per_month": int(plan["max_compiles_per_month"]) if plan else 0,
        },
        "sync": {
            "source": "sqlite-wal",
            "last_synced_at": last_synced_at,
            "age_hours": sync_age_hours,
            "stale_grace_hours": stale_hours,
            "stale": bool(sync_age_hours is not None and sync_age_hours > stale_hours),
        },
        "billing_enforcement_enabled": is_strict_billing_enforcement_enabled(),
        "workflows": {
            "checkout_portal": "WF_Billing_Checkout_Portal",
            "stripe_webhook": "WF_Billing_Stripe_Webhook",
            "dunning": "WF_Billing_Dunning",
        },
    }


def request_n8n_billing_session(
    action: str,
    payload: Dict[str, Any],
) -> Tuple[int, Dict[str, Any]]:
    """Forward user-initiated Checkout or Customer Portal requests to n8n WF_Billing_Checkout_Portal."""
    act = str(action or "").strip().lower()
    if act not in ("checkout", "portal"):
        return 400, {"ok": False, "error": "invalid_billing_action", "message": "action must be 'checkout' or 'portal'."}

    tenant_id = str(payload.get("tenant_id") or DEFAULT_BILLING_TENANT_ID).strip() or DEFAULT_BILLING_TENANT_ID
    plan_code = str(payload.get("plan_code") or "starter").strip().lower()
    if act == "checkout":
        plan = db.get_plan(plan_code)
        if not plan:
            return 400, {"ok": False, "error": "unknown_plan_code", "plan_code": plan_code}
    else:
        plan = None

    sub = db.get_subscription(tenant_id)
    customer_id = str(
        payload.get("stripe_customer_id")
        or (sub.get("stripe_customer_id") if sub else "")
        or ""
    ).strip()
    if act == "portal" and not customer_id:
        return (
            400,
            {
                "ok": False,
                "error": "missing_stripe_customer_id",
                "message": "No Stripe customer record is linked to this tenant yet. Subscribe to a plan first.",
            },
        )

    webhook_url = os.environ.get("N8N_BILLING_CHECKOUT_PORTAL_URL", "").strip()
    if not webhook_url:
        return (
            503,
            {
                "ok": False,
                "error": "billing_workflow_not_configured",
                "workflow": "WF_Billing_Checkout_Portal",
                "message": "Set N8N_BILLING_CHECKOUT_PORTAL_URL to route Checkout and Customer Portal requests through n8n.",
            },
        )

    req_body = {
        "action": act,
        "tenant_id": tenant_id,
        "entity": str(payload.get("entity") or "FieldIT").strip(),
        "plan_code": plan_code,
        "stripe_price_id": plan["stripe_price_id"] if plan else "",
        "stripe_customer_id": customer_id,
        "customer_email": str(payload.get("customer_email") or "").strip(),
        "success_url": str(payload.get("success_url") or "").strip(),
        "cancel_url": str(payload.get("cancel_url") or "").strip(),
        "return_url": str(payload.get("return_url") or "").strip(),
    }
    raw_bytes = json.dumps(req_body, separators=(",", ":"), sort_keys=True).encode("utf-8")
    headers: Dict[str, str] = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "SpatialOpsFlightDeck/1.2",
    }
    secret = os.environ.get("FLIGHTDECK_BILLING_HMAC_SECRET", "").strip()
    if secret:
        headers["X-Billing-Signature"] = build_billing_hmac_header(secret, raw_bytes)

    req = urllib.request.Request(webhook_url, data=raw_bytes, headers=headers, method="POST")
    timeout = float(os.environ.get("N8N_BILLING_TIMEOUT", "10.0"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_data = json.loads(resp.read().decode("utf-8"))
        if not isinstance(resp_data, dict):
            resp_data = {"raw": resp_data}
        return (
            200,
            {
                "ok": True,
                "action": act,
                "workflow": "WF_Billing_Checkout_Portal",
                "tenant_id": tenant_id,
                "plan_code": plan_code if act == "checkout" else (sub["plan_code"] if sub else ""),
                "url": resp_data.get("url") or resp_data.get("checkout_url") or resp_data.get("portal_url") or "",
                "session_id": resp_data.get("session_id") or resp_data.get("id") or "",
                "upstream": resp_data,
            },
        )
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        print(
            f"[flightdeck-billing] n8n WF_Billing_Checkout_Portal call failed ({act}): {type(exc).__name__}: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return (
            502,
            {
                "ok": False,
                "error": "billing_workflow_unreachable",
                "workflow": "WF_Billing_Checkout_Portal",
                "message": f"Failed to reach n8n billing workflow: {type(exc).__name__}",
            },
        )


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

    tg_init_data = _get_header(headers, "X-Telegram-Init-Data")
    if tg_init_data:
        valid, status_code, err_code, reason = verify_telegram_init_data(tg_init_data)
        if valid:
            return _enforce_route_rbac(
                AuthPrincipal(
                    user_id="telegram",
                    tenant_id=auth.DEFAULT_INTERNAL_TENANT_ID,
                    role="internal_admin",
                    allowed_avenues=("*",),
                    auth_source="telegram",
                )
            )
        return (
            False,
            status_code,
            {
                "error": err_code,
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
                "message": "Valid X-FlightDeck-Token, Bearer token, Cloudflare Access JWT, or Telegram initData required.",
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
                "message": "Verified OIDC JWT, Cloudflare Access JWT, Telegram initData, or FLIGHTDECK_API_TOKEN required for /api/* requests.",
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
        self._last_status_code = code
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

    def _read_raw_body(self) -> Optional[bytes]:
        raw_len = (self.headers.get("Content-Length") or "").strip()
        if not raw_len:
            return b""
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
            return b""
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
        return self.rfile.read(length)

    def _parse_json_object(self, raw: bytes) -> Optional[Dict[str, Any]]:
        if not raw:
            return {}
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

    def _read_json_body(self) -> Optional[Dict[str, Any]]:
        raw = self._read_raw_body()
        if raw is None:
            return None
        return self._parse_json_object(raw)

    def _resolve_billable_route(self, path: str) -> Optional[Tuple[str, str, str]]:
        if path in _BILLABLE_STAGE_ROUTES:
            return _BILLABLE_STAGE_ROUTES[path]
        if path.startswith("/api/matters/") and path.endswith("/reinject"):
            parts = path.strip("/").split("/")
            if len(parts) == 4:
                return ("mutation", "05", "stage05_reinject")
        return None

    def _resolve_entity_and_matter(self, path: str, body: Dict[str, Any]) -> Tuple[str, str]:
        req_entity = body.get("entity")
        req_mid = str(body.get("matter_id") or "").strip()
        if not req_mid and path.startswith("/api/matters/") and path.endswith("/reinject"):
            parts = path.strip("/").split("/")
            if len(parts) == 4:
                req_mid = parts[2]
        if req_entity is not None and str(req_entity).strip():
            return str(req_entity).strip(), req_mid
        if path == "/api/matters":
            return "SpatialOps", req_mid
        if req_mid:
            row = db.get_matter(req_mid)
            if row:
                return str(row.get("entity") or "SpatialOps"), req_mid
        with STATE_LOCK:
            st = db.get_state(None)
        return str(st.get("entity") or "SpatialOps"), str(st.get("matter_id") or req_mid)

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
        if parsed.path == "/api/billing/status":
            qs = urllib.parse.parse_qs(parsed.query)
            tenant_id = (qs.get("tenant_id", [DEFAULT_BILLING_TENANT_ID])[0] or DEFAULT_BILLING_TENANT_ID).strip()
            entity = (qs.get("entity", ["FieldIT"])[0] or "FieldIT").strip()
            result = get_billing_status(tenant_id=tenant_id, entity=entity)
            self._send_json(200, result, send_body=send_body)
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
        # Dedicated HMAC-SHA256 authenticated internal billing sync endpoint
        # (never accepts shared n8n Header Auth credentials).
        if path == "/api/internal/billing/sync":
            raw = self._read_raw_body()
            if raw is None:
                return
            ok_sig, sig_code, sig_err = verify_billing_hmac_signature(self.headers, raw)
            if not ok_sig:
                self._send_json(sig_code, sig_err)
                return
            body = self._parse_json_object(raw)
            if body is None:
                return
            status_code, result = handle_internal_billing_sync(self.headers, raw, body)
            self._send_json(status_code, result)
            return

        ok, code, err, principal = authenticate_request(self.headers, path)
        self.auth_principal = principal
        if not ok:
            self._send_json(code, err)
            return
        body = self._read_json_body()
        if body is None:
            return

        if path == "/api/billing/checkout":
            status_code, result = request_n8n_billing_session("checkout", body)
            self._send_json(status_code, result)
            return
        if path == "/api/billing/portal":
            status_code, result = request_n8n_billing_session("portal", body)
            self._send_json(status_code, result)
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

        if routes_branding.handle_post_branding(self, path, body):
            return

        # Local SQLite entitlement & quota check for billable Stage 00-05 mutations
        # (zero runtime HTTP calls to n8n or Stripe; internal avenues always exempt).
        billable = self._resolve_billable_route(path)
        usage_ctx: Optional[Tuple[str, str, str, str]] = None
        if billable is not None:
            action_kind, stage_code, usage_event_type = billable
            entity_val, resolved_mid = self._resolve_entity_and_matter(path, body)
            tenant_id = str(
                body.get("tenant_id")
                or _get_header(self.headers, "X-Tenant-Id")
                or DEFAULT_BILLING_TENANT_ID
            ).strip() or DEFAULT_BILLING_TENANT_ID
            decision = evaluate_billing_entitlement(entity_val, tenant_id=tenant_id, action=action_kind)
            if not decision.get("allowed", False):
                self._send_json(
                    402,
                    {
                        "ok": False,
                        "error": decision.get("reason", "billing_entitlement_required"),
                        "message": decision.get("message", "Active FieldIT subscription required."),
                        "stage": stage_code,
                        "entity": entity_val,
                        "tenant_id": tenant_id,
                        "entitlement": decision,
                    },
                )
                return
            if not decision.get("exempt", False):
                usage_ctx = (tenant_id, usage_event_type, stage_code, resolved_mid)

        self._last_status_code = 0
        handled = False
        if routes_stage01.handle_post_stage01(self, path, body) is not False:
            handled = True
        elif routes_stage02.handle_post_stage02(self, path, body) is not False:
            handled = True
        elif routes_stage02c_04.handle_post_stage02c_04(self, path, body) is not False:
            handled = True
        elif print_pack.handle_post_print_pack(self, path, body):
            handled = True
        elif path.startswith("/api/matters/") and path.endswith("/reinject"):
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
                handled = True

        if handled:
            if usage_ctx is not None and 200 <= int(getattr(self, "_last_status_code", 0)) < 300:
                tid, u_type, stg_code, mid_val = usage_ctx
                with STATE_LOCK:
                    db.record_usage_event(
                        tenant_id=tid,
                        event_type=u_type,
                        stage_code=stg_code,
                        matter_id=mid_val,
                        metadata={"path": path},
                    )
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


def _checkpoint_wal_truncate() -> None:
    """Checkpoint and truncate the SQLite WAL file under STATE_LOCK during shutdown."""
    try:
        with STATE_LOCK:
            with db.get_conn() as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    except Exception as exc:
        print(f"[flightdeck-api] WAL checkpoint on shutdown failed: {exc}", flush=True)


def main() -> None:
    host = os.environ.get("FLIGHTDECK_API_HOST", "127.0.0.1")
    port = int(os.environ.get("FLIGHTDECK_API_PORT", "8081"))
    with STATE_LOCK:
        db.init_db()
    server = ThreadingHTTPServer((host, port), FlightDeckAPIHandler)

    shutdown_started = threading.Event()

    def _handle_shutdown_signal(signum: int, _frame: Any) -> None:
        if shutdown_started.is_set():
            return
        shutdown_started.set()
        print(f"[flightdeck-api] Received signal {signum}; shutting down HTTP server...", flush=True)
        threading.Thread(target=server.shutdown, name="flightdeck-shutdown", daemon=True).start()

    signal.signal(signal.SIGTERM, _handle_shutdown_signal)
    signal.signal(signal.SIGINT, _handle_shutdown_signal)

    print(f"[flightdeck-api] Listening on http://{host}:{port} (SQLite WAL)", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        _checkpoint_wal_truncate()
        print("[flightdeck-api] Shutdown complete (WAL checkpointed).", flush=True)


if __name__ == "__main__":
    main()

