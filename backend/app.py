#!/usr/bin/env python3
"""
SpatialOps Flight Deck -- Live Telemetry, Multi-Matter SQLite WAL & RSI Control API
Listens on 127.0.0.1:8081 inside the FlightDeck container (reverse-proxied by Nginx at /api/*).
Enforces defense-in-depth Cloudflare Access JWT assertion check on tunnel requests.
"""
from __future__ import annotations

import binascii
import csv
import datetime as dt
import hashlib
import hmac
import io
import json
import os
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer as _StdlibThreadingHTTPServer
from typing import Any

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(SCRIPT_DIR))
sys.path.insert(0, SCRIPT_DIR)
sys.path.insert(0, os.path.join(PROJECT_DIR, "scripts"))

import auth  # noqa: E402
import billing  # noqa: E402
import branding  # noqa: E402
import db  # noqa: E402
import health_diagnostics  # noqa: E402
import integrations  # noqa: E402
import job_runner  # noqa: E402
import ollama_helpers  # noqa: E402
import print_pack  # noqa: E402
import routes_get  # noqa: E402
import routes_stage01  # noqa: E402
import routes_stage02  # noqa: E402
import routes_stage02c_04  # noqa: E402
import stage_guards  # noqa: E402
import template_schemas  # noqa: E402
from whitelabel import routes as routes_branding  # noqa: E402

AuthPrincipal = db.AuthPrincipal
AuthResult = db.AuthResult
STATE_LOCK = db.STATE_LOCK
_JWKS_LOCK = threading.Lock()
_JWKS_CACHE: dict[str, Any] = {"url": "", "expires_at": 0.0, "keys": []}
_JWKS_CACHE_BY_URL: dict[str, dict[str, Any]] = {}
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")
MAX_JSON_BODY_BYTES = 20_971_520

_BILLABLE_STAGE_ROUTES: dict[str, tuple[str, str, str]] = {
    "/api/matters": ("matter_create", "00", "matter_created"),
    "/api/matters/import": ("matter_create", "00", "matter_created"),
    "/api/matters/demo/seed": ("matter_create", "00", "matter_created"),
    "/api/stage01/voice": ("mutation", "01", "stage01_voice"),
    "/api/stage01/discover": ("mutation", "01", "stage01_discover"),
    "/api/stage01/discovery_brief": ("compile", "01", "typst_compile"),
    "/api/stage01/lock_specs": ("mutation", "01", "stage01_lock_specs"),
    "/api/stage01b/score": ("mutation", "01b", "stage01b_score"),
    "/api/stage02/generate": ("mutation", "02", "stage02_generate"),
    "/api/stage02/revise": ("mutation", "02", "stage02_revise"),
    "/api/stage02/save": ("mutation", "02", "stage02_save"),
    "/api/stage02c/compile": ("compile", "02c", "typst_compile"),
    "/api/stage02c/compile-site": ("compile", "02c", "typst_compile"),
    "/api/stage03m1/estimate": ("mutation", "03-m1", "stage03m1_estimate"),
    "/api/stage03m1/quote_sow": ("compile", "03-m1", "typst_compile"),
    "/api/stage03m2/invoice": ("compile", "03-m2", "invoice_compile"),
    "/api/stage04/commit": ("mutation", "04", "stage04_commit"),
    "/api/stage04/handoff_signoff": ("compile", "04", "typst_compile"),
    "/api/print-pack/compile": ("compile", "02c", "typst_compile"),
    "/api/print-pack/batch": ("compile", "02c", "typst_compile"),
    "/api/templates/letterhead/compile": ("compile", "02c", "typst_compile"),
    "/api/templates/compile": ("compile", "02c", "typst_compile"),
    "/api/rsi/run": ("mutation", "05", "stage05_rsi_run"),
}

ALLOWED_SUBSCRIPTION_STATUSES = frozenset(
    {"active", "trialing", "past_due", "canceled", "unpaid", "incomplete", "inactive"}
)
DEFAULT_BILLING_TENANT_ID = "fieldit-default"
DEFAULT_STALE_SYNC_GRACE_HOURS = 72.0
DEFAULT_HMAC_MAX_SKEW_SECONDS = 300.0
DEFAULT_HTTP_IDLE_TIMEOUT_SECONDS = 30.0
DEFAULT_HTTP_WORKERS = 64


def _resolve_billing_routing_mode() -> tuple[bool, str]:
    """Return (use_n8n_billing, default_admin_tenant_id) for billing routes."""
    use_n8n_billing = bool(
        os.environ.get("N8N_BILLING_CHECKOUT_PORTAL_URL", "").strip()
        and not os.environ.get("STRIPE_SECRET_KEY", "").strip()
    )
    default_tenant_id = DEFAULT_BILLING_TENANT_ID if use_n8n_billing else "default"
    return use_n8n_billing, default_tenant_id


def _get_http_idle_timeout(default: float = DEFAULT_HTTP_IDLE_TIMEOUT_SECONDS) -> float:
    raw = os.environ.get("FLIGHTDECK_HTTP_IDLE_TIMEOUT", "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _get_http_workers(default: int = DEFAULT_HTTP_WORKERS) -> int:
    raw = os.environ.get("FLIGHTDECK_HTTP_WORKERS", "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _now_utc(now: float | None = None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(dt.UTC)
    return dt.datetime.fromtimestamp(float(now), tz=dt.UTC)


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


def build_billing_hmac_header(secret: str, raw_body: bytes, timestamp: int | None = None) -> str:
    """Compute X-Billing-Signature header value `t=<ts>,v1=<hex>`."""
    ts = int(time.time()) if timestamp is None else int(timestamp)
    signing_input = f"{ts}.".encode("utf-8") + raw_body
    digest = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).hexdigest()
    return f"t={ts},v1={digest}"


def verify_billing_hmac_signature(
    headers: Any,
    raw_body: bytes,
    now: float | None = None,
) -> tuple[bool, int, dict[str, Any]]:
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
    sig_header = db.get_header_ci(headers, "X-Billing-Signature")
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
        ts_str = db.get_header_ci(headers, "X-Billing-Timestamp")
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
    payload: dict[str, Any],
    now: float | None = None,
) -> tuple[int, dict[str, Any]]:
    """Validate HMAC signature and atomically apply an idempotent billing sync event."""
    ok, code, err = verify_billing_hmac_signature(headers, raw_body, now=now)
    if not ok:
        return code, err

    event_id = str(payload.get("event_id") or db.get_header_ci(headers, "Idempotency-Key") or "").strip()
    if not event_id:
        return (
            400,
            {
                "ok": False,
                "error": "missing_event_id",
                "message": "event_id (or Idempotency-Key header) is required for idempotent billing sync.",
            },
        )

    raw_tenant_id = str(payload.get("tenant_id") or "").strip()
    if not raw_tenant_id:
        return (
            400,
            {
                "ok": False,
                "error": "missing_tenant_id",
                "message": "tenant_id is required for internal billing sync.",
            },
        )
    try:
        tenant_id = billing.normalize_tenant_id(raw_tenant_id, default="")
    except ValueError:
        return (
            400,
            {
                "ok": False,
                "error": "invalid_tenant_id",
                "message": "tenant_id must be a valid tenant identifier.",
            },
        )
    event_type = str(payload.get("event_type") or "subscription.synced").strip() or "subscription.synced"

    if isinstance(payload.get("matter_payment"), dict):
        mp = payload["matter_payment"]
        matter_id = str(mp.get("matter_id") or "").strip()
        if not matter_id:
            return (
                400,
                {
                    "ok": False,
                    "error": "missing_matter_id",
                    "message": "matter_payment.matter_id is required for invoice payment reconciliation.",
                },
            )
        payment_kind = str(mp.get("payment_kind") or "full").strip().lower() or "full"
        if payment_kind not in ("deposit", "balance", "full"):
            return (
                400,
                {
                    "ok": False,
                    "error": "invalid_payment_kind",
                    "message": f"Unsupported payment_kind: {payment_kind!r}",
                    "allowed": ["balance", "deposit", "full"],
                },
            )
        checkout_payment_status = str(mp.get("payment_status") or "").strip().lower()
        matter_payment_update: dict[str, Any] | None = None
        if checkout_payment_status == "paid":
            matter_payment_update = {
                "matter_id": matter_id,
                "payment_kind": payment_kind,
                "payment_status": checkout_payment_status,
                "stripe_session_id": str(mp.get("stripe_session_id") or "").strip(),
                "paid_at": str(mp.get("paid_at") or "").strip() or db.utc_now(),
            }
        payload_sha = hashlib.sha256(raw_body).hexdigest()
        try:
            with STATE_LOCK:
                result = db.apply_stripe_webhook_event(
                    event_id=event_id,
                    event_type=event_type,
                    tenant_id=tenant_id,
                    payload_sha256=payload_sha,
                    subscription_updates=None,
                    matter_payment_update=matter_payment_update,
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

        matter_payment_res = result.get("matter_payment")
        return (
            200,
            {
                "ok": True,
                "applied": bool(isinstance(matter_payment_res, dict) and matter_payment_res.get("updated")),
                "event_id": event_id,
                "tenant_id": tenant_id,
                "event_type": event_type,
                "subscription": None,
                "matter_payment": matter_payment_res,
            },
        )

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
    sub_data: dict[str, Any] = {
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


_UNSET: Any = object()


def evaluate_billing_entitlement(
    entity: Any,
    tenant_id: str = DEFAULT_BILLING_TENANT_ID,
    action: str = "mutation",
    now: float | None = None,
    *,
    subscription: Any = _UNSET,
    plan: Any = _UNSET,
    usage: Any = _UNSET,
    plans: Any = _UNSET,
) -> dict[str, Any]:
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

    if subscription is _UNSET or plan is _UNSET or usage is _UNSET:
        with STATE_LOCK:
            sub = db.get_subscription(tid) if subscription is _UNSET else subscription
            resolved_plan = (db.get_plan(sub["plan_code"]) if sub else None) if plan is _UNSET else plan
            resolved_usage = db.get_usage_summary(tid) if usage is _UNSET else usage
    else:
        sub = subscription
        resolved_plan = plan
        resolved_usage = usage

    if not sub:
        if is_strict_billing_enforcement_enabled():
            return {
                "allowed": False,
                "exempt": False,
                "reason": "subscription_required",
                "message": "An active FieldIT subscription is required before running billable pipeline stages.",
                "entity": ent_str,
                "tenant_id": tid,
                "usage": resolved_usage,
            }
        return {
            "allowed": True,
            "exempt": False,
            "reason": "unconfigured_local_mode",
            "entity": ent_str,
            "tenant_id": tid,
            "usage": resolved_usage,
        }

    status = str(sub.get("status") or "inactive").lower()
    last_synced_dt = db.parse_iso_utc(sub.get("last_synced_at") or "")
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
                "plan": resolved_plan,
                "usage": resolved_usage,
                "stale_sync": True,
            }
    elif status == "past_due":
        grace_dt = db.parse_iso_utc(sub.get("grace_until") or "")
        if grace_dt is None or now_dt > grace_dt:
            return {
                "allowed": False,
                "exempt": False,
                "reason": "billing_grace_expired",
                "message": "Payment failed and the dunning grace period has expired. Update your payment method in the Stripe Customer Portal.",
                "entity": ent_str,
                "tenant_id": tid,
                "subscription": sub,
                "plan": resolved_plan,
                "usage": resolved_usage,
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
            "plan": resolved_plan,
            "usage": resolved_usage,
        }

    if resolved_plan:
        max_matters = int(resolved_plan.get("max_matters") or 0)
        max_compiles = int(resolved_plan.get("max_compiles_per_month") or 0)
        if action == "matter_create" and max_matters > 0 and resolved_usage["active_fieldit_matters"] >= max_matters:
            return {
                "allowed": False,
                "exempt": False,
                "reason": "quota_max_matters_exceeded",
                "message": (
                    f"Plan '{resolved_plan['display_name']}' limit reached ({resolved_usage['active_fieldit_matters']}/{max_matters} active FieldIT matters). "
                    "Upgrade your plan or archive completed matters."
                ),
                "entity": ent_str,
                "tenant_id": tid,
                "subscription": sub,
                "plan": resolved_plan,
                "usage": resolved_usage,
            }
        if action == "compile" and max_compiles > 0 and resolved_usage["compiles_this_month"] >= max_compiles:
            return {
                "allowed": False,
                "exempt": False,
                "reason": "quota_max_compiles_exceeded",
                "message": (
                    f"Plan '{resolved_plan['display_name']}' monthly compile quota reached "
                    f"({resolved_usage['compiles_this_month']}/{max_compiles} compiles this month)."
                ),
                "entity": ent_str,
                "tenant_id": tid,
                "subscription": sub,
                "plan": resolved_plan,
                "usage": resolved_usage,
            }

    reason = "past_due_within_grace" if status == "past_due" else status
    return {
        "allowed": True,
        "exempt": False,
        "reason": reason,
        "entity": ent_str,
        "tenant_id": tid,
        "subscription": sub,
        "plan": resolved_plan,
        "usage": resolved_usage,
        "stale_sync": False,
    }


def get_billing_status(
    tenant_id: str = DEFAULT_BILLING_TENANT_ID,
    entity: str = "FieldIT",
    now: float | None = None,
    *,
    subscription: Any = _UNSET,
    plan: Any = _UNSET,
    usage: Any = _UNSET,
    plans: Any = _UNSET,
) -> dict[str, Any]:
    """Build local SQLite billing status payload for GET /api/billing/status."""
    tid = str(tenant_id or DEFAULT_BILLING_TENANT_ID).strip() or DEFAULT_BILLING_TENANT_ID
    ent = str(entity or "FieldIT").strip() or "FieldIT"
    if plans is _UNSET or subscription is _UNSET or plan is _UNSET or usage is _UNSET:
        with STATE_LOCK:
            resolved_plans = db.list_plans(active_only=True) if plans is _UNSET else plans
            sub = db.get_subscription(tid) if subscription is _UNSET else subscription
            resolved_plan = (db.get_plan(sub["plan_code"]) if sub else None) if plan is _UNSET else plan
            resolved_usage = db.get_usage_summary(tid) if usage is _UNSET else usage
    else:
        resolved_plans = plans
        sub = subscription
        resolved_plan = plan
        resolved_usage = usage

    decision = evaluate_billing_entitlement(
        ent,
        tenant_id=tid,
        action="mutation",
        now=now,
        subscription=sub,
        plan=resolved_plan,
        usage=resolved_usage,
        plans=resolved_plans,
    )
    stale_hours = stale_sync_grace_hours()
    now_dt = _now_utc(now)
    last_synced_at = sub["last_synced_at"] if sub else ""
    last_synced_dt = db.parse_iso_utc(last_synced_at)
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
        "plan": resolved_plan,
        "plans": resolved_plans,
        "usage": {
            "active_fieldit_matters": resolved_usage["active_fieldit_matters"],
            "compiles_this_month": resolved_usage["compiles_this_month"],
            "events_this_month": resolved_usage["events_this_month"],
            "max_matters": int(resolved_plan["max_matters"]) if resolved_plan else 0,
            "max_compiles_per_month": int(resolved_plan["max_compiles_per_month"]) if resolved_plan else 0,
        },
        "sync": {
            "source": db.storage_backend_name(),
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
    payload: dict[str, Any],
    *,
    tenant_id: str,
    allow_customer_override: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Forward user-initiated Checkout or Customer Portal requests to n8n WF_Billing_Checkout_Portal."""
    act = str(action or "").strip().lower()
    if act not in ("checkout", "portal"):
        return 400, {"ok": False, "error": "invalid_billing_action", "message": "action must be 'checkout' or 'portal'."}

    resolved_tenant_id = str(tenant_id or "").strip()
    if not resolved_tenant_id:
        return 400, {"ok": False, "error": "invalid_tenant_id", "message": "tenant_id is required."}
    raw_plan = str(payload.get("plan_code") or payload.get("plan_id") or "starter").strip().lower()
    seat_qty = 1
    if act == "checkout":
        plan = db.get_plan(raw_plan)
        if not plan:
            return 400, {"ok": False, "error": "unknown_plan_code", "plan_code": raw_plan}
        plan_code = str(plan.get("plan_code") or raw_plan).strip().lower()
        try:
            seat_qty = int(payload.get("seats", 1) or 1)
        except (TypeError, ValueError):
            return 400, {"ok": False, "error": "invalid_seats", "message": "seats must be a positive integer."}
        seat_limit = int(plan.get("seat_limit") or 1)
        if seat_qty < 1 or seat_qty > seat_limit:
            return (
                400,
                {
                    "ok": False,
                    "error": "seat_count_out_of_range",
                    "message": f"seats must be between 1 and {seat_limit} for {plan['name']}.",
                    "seat_limit": seat_limit,
                },
            )
    else:
        plan = None
        plan_code = raw_plan

    sub = db.get_subscription(resolved_tenant_id)
    if act == "checkout" and sub:
        sub_id = str(sub.get("stripe_subscription_id") or "").strip()
        sub_status = str(sub.get("status") or "").strip().lower()
        if sub_id and sub_status in billing.ACTIVE_SUBSCRIPTION_STATUSES:
            return (
                409,
                {
                    "ok": False,
                    "error": "active_subscription_exists",
                    "message": "An active subscription already exists for this tenant. Use /api/billing/portal to change plans or seat count.",
                    "tenant_id": resolved_tenant_id,
                    "stripe_subscription_id": sub_id,
                    "portal_endpoint": "/api/billing/portal",
                },
            )
    override_customer_id = str(payload.get("stripe_customer_id") or "").strip() if allow_customer_override else ""
    customer_id = (
        override_customer_id
        or str((sub.get("stripe_customer_id") if sub else "") or "").strip()
    )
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
        "tenant_id": resolved_tenant_id,
        "entity": str(payload.get("entity") or "FieldIT").strip(),
        "plan_code": plan_code,
        "seats": seat_qty,
        "stripe_price_id": plan["stripe_price_id"] if plan else "",
        "stripe_customer_id": customer_id,
        "stripe_subscription_id": str(sub.get("stripe_subscription_id") or "").strip() if sub else "",
        "flow_type": str(payload.get("flow_type") or "").strip(),
        "customer_email": str(payload.get("customer_email") or "").strip(),
        "success_url": str(payload.get("success_url") or "").strip(),
        "cancel_url": str(payload.get("cancel_url") or "").strip(),
        "return_url": str(payload.get("return_url") or "").strip(),
    }
    raw_bytes = json.dumps(req_body, separators=(",", ":"), sort_keys=True).encode("utf-8")
    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "SpatialOpsFlightDeck/1.2",
    }
    secret = os.environ.get("FLIGHTDECK_BILLING_HMAC_SECRET", "").strip()
    if not secret:
        return (
            503,
            {
                "ok": False,
                "error": "billing_hmac_not_configured",
                "workflow": "WF_Billing_Checkout_Portal",
                "message": "FLIGHTDECK_BILLING_HMAC_SECRET must be configured before calling WF_Billing_Checkout_Portal.",
            },
        )
    n8n_token = (
        os.environ.get("N8N_INTERNAL_SERVICE_TOKEN", "").strip()
        or os.environ.get("N8N_WEBHOOK_TOKEN", "").strip()
    )
    if not n8n_token:
        return (
            503,
            {
                "ok": False,
                "error": "billing_n8n_token_not_configured",
                "workflow": "WF_Billing_Checkout_Portal",
                "message": "N8N_INTERNAL_SERVICE_TOKEN or N8N_WEBHOOK_TOKEN must be configured before calling WF_Billing_Checkout_Portal.",
            },
        )
    inbound_api_token = os.environ.get("FLIGHTDECK_API_TOKEN", "").strip()
    if inbound_api_token and hmac.compare_digest(
        n8n_token.encode("utf-8"),
        inbound_api_token.encode("utf-8"),
    ):
        return (
            503,
            {
                "ok": False,
                "error": "billing_n8n_token_reuses_api_token",
                "workflow": "WF_Billing_Checkout_Portal",
                "message": "Outbound n8n bearer token must not match inbound FLIGHTDECK_API_TOKEN; configure a dedicated N8N_INTERNAL_SERVICE_TOKEN or N8N_WEBHOOK_TOKEN.",
            },
        )
    headers["Authorization"] = f"Bearer {n8n_token}"
    headers["X-Billing-Signature"] = build_billing_hmac_header(secret, raw_bytes)

    req = urllib.request.Request(webhook_url, data=raw_bytes, headers=headers, method="POST")
    timeout = ollama_helpers.parse_timeout_env("N8N_BILLING_TIMEOUT", 10.0)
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
                "tenant_id": resolved_tenant_id,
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
    """Clear all cached JWKS entries (Cloudflare Access and OIDC) and OIDC discovery metadata."""
    with _JWKS_LOCK:
        _JWKS_CACHE["url"] = ""
        _JWKS_CACHE["expires_at"] = 0.0
        _JWKS_CACHE["keys"] = []
        _JWKS_CACHE_BY_URL.clear()
    auth.reset_oidc_discovery_cache()


def reset_cf_jwks_cache() -> None:
    """Clear the cached Cloudflare Access and OIDC JWKS (used by unit tests)."""
    reset_jwks_cache()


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
) -> list[dict[str, Any]]:
    now = time.time()
    fallback_ttl = ollama_helpers.parse_positive_float_env("CF_ACCESS_JWKS_TTL", 300.0)
    ttl = ollama_helpers.parse_positive_float_env(ttl_env, fallback_ttl)
    with _JWKS_LOCK:
        cached = _JWKS_CACHE_BY_URL.get(jwks_url)
        if not force_refresh and cached and now < cached["expires_at"] and cached["keys"]:
            return list(cached["keys"])

    req = urllib.request.Request(
        jwks_url,
        headers={"Accept": "application/json", "User-Agent": "SpatialOpsFlightDeck/1.2"},
        method="GET",
    )
    fallback_timeout = ollama_helpers.parse_timeout_env("CF_ACCESS_JWKS_TIMEOUT", 5.0)
    timeout = ollama_helpers.parse_timeout_env(timeout_env, fallback_timeout)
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


def _fetch_cf_jwks(jwks_url: str, force_refresh: bool = False) -> list[dict[str, Any]]:
    return _fetch_jwks(
        jwks_url,
        force_refresh=force_refresh,
        ttl_env="CF_ACCESS_JWKS_TTL",
        timeout_env="CF_ACCESS_JWKS_TIMEOUT",
        provider_label="Cloudflare Access",
    )


def _fetch_oidc_jwks(jwks_url: str, force_refresh: bool = False) -> list[dict[str, Any]]:
    return _fetch_jwks(
        jwks_url,
        force_refresh=force_refresh,
        ttl_env="OIDC_JWKS_TTL",
        timeout_env="OIDC_JWKS_TIMEOUT",
        provider_label="OIDC",
    )


def _verify_rs256_jwk(signing_input: bytes, signature: bytes, jwk: dict[str, Any]) -> bool:
    """Verify an RS256 (RSASSA-PKCS1-v1_5 + SHA-256) signature using a JWK in pure stdlib."""
    if jwk.get("kty") != "RSA" or not jwk.get("n") or not jwk.get("e"):
        return False
    if jwk.get("use") not in (None, "sig"):
        return False
    try:
        n_bytes = auth.b64url_decode(str(jwk["n"]))
        e_bytes = auth.b64url_decode(str(jwk["e"]))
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
    token: str, now: float | None = None
) -> tuple[bool, str, dict[str, Any] | None]:
    """Cryptographically verify a Cloudflare Access JWT (RS256, exp/nbf, aud, iss).

    Requires CF_ACCESS_AUD and either CF_ACCESS_TEAM_DOMAIN or both
    CF_ACCESS_JWKS_URL and CF_ACCESS_ISSUER. Enforces a maximum token lifetime
    via CF_ACCESS_MAX_TOKEN_LIFETIME (default 86400s / 24h).
    Returns (valid, error_reason, verified_claims_dict_or_none).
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
            "Cloudflare Access JWT verification is not configured (set CF_ACCESS_TEAM_DOMAIN and CF_ACCESS_AUD).",
            None,
        )
    expected_iss = (
        f"https://{team_domain}"
        if team_domain
        else os.environ.get("CF_ACCESS_ISSUER", "").strip().rstrip("/")
    )
    if not expected_iss:
        return (
            False,
            "Cloudflare Access JWT issuer verification is not configured (set CF_ACCESS_TEAM_DOMAIN or CF_ACCESS_ISSUER).",
            None,
        )
    leeway = ollama_helpers.parse_non_negative_float_env("CF_ACCESS_JWT_LEEWAY", 30.0)
    raw_max_life = os.environ.get("CF_ACCESS_MAX_TOKEN_LIFETIME", "").strip()
    if raw_max_life:
        max_lifetime = ollama_helpers.parse_positive_float_env("CF_ACCESS_MAX_TOKEN_LIFETIME", -1.0)
        if max_lifetime <= 0.0:
            return False, "Invalid CF_ACCESS_MAX_TOKEN_LIFETIME configuration.", None
    else:
        max_lifetime = auth.DEFAULT_MAX_CF_ACCESS_TOKEN_LIFETIME
    valid, payload, reason = auth.verify_rs256_jwt(
        token,
        jwks_url=jwks_url,
        expected_auds=expected_auds,
        expected_issuer=expected_iss,
        leeway=leeway,
        max_lifetime_seconds=max_lifetime,
        fetch_jwks_fn=_fetch_cf_jwks,
        verify_sig_fn=_verify_rs256_jwk,
        now=now,
        label="Cloudflare Access JWT",
    )
    if not valid or payload is None:
        return False, reason, None
    return True, "", dict(payload)


def is_local_dev_admin_enabled() -> bool:
    """Return True only when explicit local dev admin fallback is opted in via
    FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN=true."""
    raw = os.environ.get("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "false").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def is_cf_access_unmapped_admin_enabled() -> bool:
    """Return True only when the deprecated CF_ACCESS_ALLOW_UNMAPPED_ADMIN opt-in is enabled
    and neither CF_ACCESS_IDENTITY_MAP nor CF_ACCESS_ADMIN_EMAILS is configured."""
    raw = os.environ.get("CF_ACCESS_ALLOW_UNMAPPED_ADMIN", "false").strip().lower()
    if raw not in {"1", "true", "yes", "on"}:
        return False
    if os.environ.get("CF_ACCESS_IDENTITY_MAP", "").strip():
        return False
    if any(a.strip() for a in os.environ.get("CF_ACCESS_ADMIN_EMAILS", "").split(",")):
        return False
    return True


def log_startup_security_warnings() -> bool:
    """Emit startup security warnings for deprecated or weakened auth settings.

    Returns True if any warning was emitted.
    """
    if is_cf_access_unmapped_admin_enabled():
        print(
            "[flightdeck-api] WARNING: DEPRECATED CF_ACCESS_ALLOW_UNMAPPED_ADMIN=true is active. "
            "Unmapped Cloudflare Access JWT identities will be granted internal_admin across all tenants and avenues. "
            "Configure CF_ACCESS_ADMIN_EMAILS or CF_ACCESS_IDENTITY_MAP and unset CF_ACCESS_ALLOW_UNMAPPED_ADMIN "
            "before this temporary opt-in is removed in a future release.",
            file=sys.stderr,
            flush=True,
        )
        return True
    return False


def _resolve_cf_jwt_principal(claims: dict[str, Any]) -> tuple[AuthPrincipal | None, str]:
    """Map verified Cloudflare Access JWT claims to a structured AuthPrincipal."""
    sub = str(claims.get("sub") or "").strip()
    email = str(claims.get("email") or "").strip().lower()
    user_id = email or sub or "cf-access-user"

    # 1. Server-side explicit identity map (CF_ACCESS_IDENTITY_MAP JSON)
    raw_map = os.environ.get("CF_ACCESS_IDENTITY_MAP", "").strip()
    identity_map: dict[str, Any] = {}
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

    # 4. Fail closed by default for unmapped identities.
    # Legacy single-operator fallback is deprecated and only permitted when
    # CF_ACCESS_ALLOW_UNMAPPED_ADMIN=true AND neither CF_ACCESS_IDENTITY_MAP
    # nor CF_ACCESS_ADMIN_EMAILS is configured.
    if raw_map or admin_identities or not is_cf_access_unmapped_admin_enabled():
        return None, "Cloudflare Access identity is not mapped to an authorized tenant."

    # Deprecated legacy single-operator opt-in fallback (CF_ACCESS_ALLOW_UNMAPPED_ADMIN=true)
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


def _extract_jwt_tenant_id(token: str) -> str | None:
    """Read optional tenant_id claim from an already-verified Cloudflare Access JWT."""
    parts = str(token or "").strip().split(".")
    if len(parts) != 3:
        return None
    try:
        payload = json.loads(auth.b64url_decode(parts[1]).decode("utf-8"))
    except Exception as exc:
        print(f"[flightdeck-api] JWT tenant claim decode warning: {type(exc).__name__}", file=sys.stderr, flush=True)
        return None
    if not isinstance(payload, dict):
        return None
    custom = payload.get("custom") if isinstance(payload.get("custom"), dict) else {}
    for candidate in (
        payload.get("tenant_id"),
        custom.get("tenant_id"),
        payload.get("org_id"),
        custom.get("org_id"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip().lower()
    return None


def _resolve_verified_cf_jwt_tenant_id(
    headers: Any,
    principal: AuthPrincipal | None,
) -> str | None:
    """Return validated tenant_id claim when caller authenticated via a verified CF Access JWT."""
    if principal is None or principal.auth_method != "cf_access_jwt":
        return None
    cf_jwt = db.get_header_ci(headers, "Cf-Access-Jwt-Assertion")
    if not cf_jwt:
        return None
    jwt_tid = _extract_jwt_tenant_id(cf_jwt)
    if not jwt_tid:
        return None
    return db.validate_tenant_id(jwt_tid)


def resolve_request_tenant_id(
    headers: Any,
    principal: AuthPrincipal | None = None,
    query: dict[str, list[str]] | None = None,
    path: str = "",
) -> tuple[bool, str, dict[str, str]]:
    """Resolve and validate the caller's tenant_id from authenticated request context."""
    if principal is not None and not principal.is_admin():
        raw_tenant = str(principal.tenant_id or "").strip()
    else:
        raw_tenant = ""
        if principal is not None and principal.auth_method == "cf_access_jwt":
            cf_jwt = db.get_header_ci(headers, "Cf-Access-Jwt-Assertion")
            raw_tenant = (_extract_jwt_tenant_id(cf_jwt) or "") if cf_jwt else ""
        if not raw_tenant:
            raw_tenant = db.get_header_ci(headers, "X-Tenant-Id") or db.get_header_ci(
                headers, "X-FlightDeck-Tenant-Id"
            )
        if not raw_tenant:
            qs = query
            if qs is None and path and "?" in path:
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
            if isinstance(qs, dict):
                q_vals = qs.get("tenant_id")
                if q_vals and q_vals[0] is not None and str(q_vals[0]).strip():
                    raw_tenant = str(q_vals[0]).strip()
    if not raw_tenant:
        return True, db.DEFAULT_TENANT_ID, {}
    try:
        return True, db.validate_tenant_id(raw_tenant), {}
    except ValueError:
        return (
            False,
            "",
            {
                "error": "invalid_tenant_id",
                "message": "Tenant ID must match ^[a-z0-9][a-z0-9_-]{0,62}$.",
                "tenant_id": raw_tenant,
            },
        )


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


def verify_telegram_init_data(init_data: str, now: float | None = None) -> tuple[bool, int, str, str]:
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
    except Exception as exc:
        print(f"[flightdeck-auth] Telegram initData query parse failed: {type(exc).__name__}", file=sys.stderr, flush=True)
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

    fields: dict[str, str] = {}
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
    except Exception as exc:
        print(f"[flightdeck-auth] Telegram initData user JSON parse failed: {type(exc).__name__}", file=sys.stderr, flush=True)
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
    token: str, now: float | None = None
) -> tuple[bool, AuthPrincipal | None, str]:
    """Cryptographically verify an OIDC RS256 JWT and extract AuthPrincipal.

    Requires OIDC_ISSUER and OIDC_AUDIENCE (with optional OIDC_JWKS_URL override).
    Enforces RS256 signature, exp/nbf, issuer, audience, short-lived max lifetime
    (default 900s / 15 min), and tenant/role/avenue claims.
    """
    issuer = os.environ.get("OIDC_ISSUER", "").strip().rstrip("/")
    jwks_url = auth.resolve_oidc_jwks_url(issuer)
    expected_auds = [
        a.strip() for a in os.environ.get("OIDC_AUDIENCE", "").split(",") if a.strip()
    ]
    if not issuer or not jwks_url or not expected_auds:
        return (
            False,
            None,
            "OIDC JWT verification is not configured (set OIDC_ISSUER and OIDC_AUDIENCE).",
        )
    leeway = ollama_helpers.parse_non_negative_float_env("OIDC_JWT_LEEWAY", 30.0)
    max_lifetime = ollama_helpers.parse_positive_float_env(
        "OIDC_MAX_TOKEN_LIFETIME",
        auth.DEFAULT_MAX_OIDC_TOKEN_LIFETIME,
    )

    valid, payload, reason = auth.verify_rs256_jwt(
        token,
        jwks_url=jwks_url,
        expected_auds=expected_auds,
        expected_issuer=issuer,
        leeway=leeway,
        max_lifetime_seconds=max_lifetime,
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


_OIDC_PROXY_ALLOWED_GRANTS = frozenset({"authorization_code", "refresh_token"})
_OIDC_PROXY_MAX_BODY_BYTES = 16384


def _derive_request_origin(headers: Any) -> str:
    """Derive the browser/request origin (scheme://host[:port]) from request headers."""
    origin = db.get_header_ci(headers, "Origin").strip().rstrip("/")
    if origin:
        parsed_o = urllib.parse.urlsplit(origin)
        if parsed_o.scheme in ("http", "https") and parsed_o.netloc:
            return f"{parsed_o.scheme}://{parsed_o.netloc}"
    host = (
        db.get_header_ci(headers, "X-Forwarded-Host").split(",", 1)[0].strip()
        or db.get_header_ci(headers, "Host").strip()
    )
    if not host:
        return ""
    proto = db.get_header_ci(headers, "X-Forwarded-Proto").split(",", 1)[0].strip().lower()
    if proto not in ("http", "https"):
        proto = "http" if host.startswith(("127.0.0.1", "localhost", "[::1]")) else "https"
    return f"{proto}://{host}"


def _proxy_oidc_token_request(raw_body: bytes) -> tuple[int, dict[str, Any]]:
    """Forward whitelisted PKCE form grants strictly to the server-configured OIDC token URL."""
    if not auth.is_oidc_configured():
        return (
            503,
            {
                "error": "OIDC_NOT_CONFIGURED",
                "error_description": "OIDC token proxy is not configured.",
            },
        )
    upstream_url = auth.resolve_oidc_token_url()
    parsed_upstream = urllib.parse.urlsplit(upstream_url)
    if not upstream_url or parsed_upstream.scheme not in ("http", "https") or not parsed_upstream.netloc:
        return (
            503,
            {
                "error": "OIDC_NOT_CONFIGURED",
                "error_description": "Upstream OIDC token endpoint is not configured.",
            },
        )
    if len(raw_body) > _OIDC_PROXY_MAX_BODY_BYTES:
        return (
            413,
            {
                "error": "payload_too_large",
                "error_description": "OIDC token request body exceeds maximum size.",
            },
        )
    try:
        form_text = raw_body.decode("utf-8")
    except UnicodeDecodeError as exc:
        print(f"[flightdeck-api] OIDC token proxy invalid UTF-8: {exc}", file=sys.stderr, flush=True)
        return (
            400,
            {
                "error": "invalid_request",
                "error_description": "Request body must be valid UTF-8 form data.",
            },
        )
    form = urllib.parse.parse_qs(form_text, keep_blank_values=False)

    def _first(key: str) -> str:
        vals = form.get(key)
        return str(vals[0]).strip() if vals else ""

    grant_type = _first("grant_type")
    if grant_type not in _OIDC_PROXY_ALLOWED_GRANTS:
        return (
            400,
            {
                "error": "unsupported_grant_type",
                "error_description": "Only authorization_code and refresh_token grants are supported.",
            },
        )

    configured_client_id = os.environ.get("OIDC_CLIENT_ID", "").strip()
    req_client_id = _first("client_id")
    if configured_client_id and req_client_id and req_client_id != configured_client_id:
        return (
            400,
            {
                "error": "invalid_client",
                "error_description": "client_id does not match configured OIDC client.",
            },
        )
    effective_client_id = req_client_id or configured_client_id
    if not effective_client_id:
        return (
            400,
            {
                "error": "invalid_request",
                "error_description": "client_id is required.",
            },
        )

    forward_params: dict[str, str] = {
        "grant_type": grant_type,
        "client_id": effective_client_id,
    }
    if grant_type == "authorization_code":
        code = _first("code")
        code_verifier = _first("code_verifier")
        redirect_uri = _first("redirect_uri")
        if not code or not code_verifier or not redirect_uri:
            return (
                400,
                {
                    "error": "invalid_request",
                    "error_description": "authorization_code grant requires code, code_verifier, and redirect_uri.",
                },
            )
        forward_params["code"] = code
        forward_params["code_verifier"] = code_verifier
        forward_params["redirect_uri"] = redirect_uri
    else:
        refresh_token = _first("refresh_token")
        if not refresh_token:
            return (
                400,
                {
                    "error": "invalid_request",
                    "error_description": "refresh_token grant requires refresh_token.",
                },
            )
        forward_params["refresh_token"] = refresh_token
        scope = _first("scope")
        if scope:
            forward_params["scope"] = scope

    encoded = urllib.parse.urlencode(forward_params).encode("utf-8")
    req = urllib.request.Request(
        upstream_url,
        data=encoded,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": "SpatialOpsFlightDeck/1.2",
        },
        method="POST",
    )
    timeout = ollama_helpers.parse_timeout_env("OIDC_TOKEN_TIMEOUT", 10.0)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_resp = resp.read().decode("utf-8", errors="replace")
            status_code = int(getattr(resp, "status", 200) or 200)
    except urllib.error.HTTPError as exc:
        err_raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        try:
            err_payload = json.loads(err_raw) if err_raw else {}
        except json.JSONDecodeError as parse_exc:
            print(
                f"[flightdeck-api] OIDC token proxy upstream error JSON parse failed: {parse_exc}",
                file=sys.stderr,
                flush=True,
            )
            err_payload = {}
        if not isinstance(err_payload, dict) or not err_payload:
            err_payload = {
                "error": "oidc_upstream_error",
                "error_description": f"Upstream OIDC token endpoint returned HTTP {exc.code}.",
            }
        return int(exc.code), err_payload
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(
            f"[flightdeck-api] OIDC token proxy upstream unreachable: {type(exc).__name__}: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return (
            502,
            {
                "error": "oidc_upstream_unreachable",
                "error_description": "Unable to reach upstream OIDC token endpoint.",
            },
        )

    try:
        parsed_resp = json.loads(raw_resp) if raw_resp else None
    except json.JSONDecodeError as exc:
        print(
            f"[flightdeck-api] OIDC token proxy invalid JSON response: {exc}",
            file=sys.stderr,
            flush=True,
        )
        parsed_resp = None
    if not isinstance(parsed_resp, dict):
        return (
            502,
            {
                "error": "oidc_invalid_response",
                "error_description": "Upstream OIDC token endpoint returned invalid JSON.",
            },
        )
    return status_code, parsed_resp


def _extract_billing_webhook_tenant_slug(clean_path: str) -> str | None:
    """Return '' for /api/billing/webhook, tenant slug for /api/billing/webhook/<slug>, else None."""
    if clean_path == "/api/billing/webhook":
        return ""
    prefix = "/api/billing/webhook/"
    if clean_path.startswith(prefix):
        slug = clean_path[len(prefix):]
        if slug and "/" not in slug:
            return slug
    return None


def check_request_auth(headers: Any, path: str) -> AuthResult:
    """Fail-closed authentication & route-level RBAC guard for /api/* routes returning AuthResult (with .principal).

    Authentication succeeds when any of the following holds:
      1. Path is /api/health, /api/auth/config, or /api/auth/oidc/token (unauthenticated liveness / public OIDC config & token proxy).
      2. X-FlightDeck-Token or Authorization: Bearer <token> matches an active, unexpired
         SHA-256 hashed key in SQLite tenant_api_keys (constant-time comparison).
      3. FLIGHTDECK_API_TOKEN is configured and matches X-FlightDeck-Token or
         Authorization: Bearer <token> (timing-safe comparison).
      4. OIDC is configured and Authorization: Bearer <jwt> is a cryptographically verified
         RS256 OIDC JWT with valid tenant/role/avenue claims.
      5. Cf-Access-Jwt-Assertion header contains a cryptographically verified
         Cloudflare Access RS256 JWT whose claims map to an authorized AuthPrincipal.
      6. X-Telegram-Init-Data header contains a cryptographically verified Telegram
         Mini App initData payload within the replay window for an allowlisted user ID.
      7. Explicit local/test opt-out: REQUIRE_CF_ACCESS_JWT is false/0/no AND
         FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN is true AND OIDC / FLIGHTDECK_API_TOKEN
         are unset AND bound to loopback.
    """
    clean_path = (path or "").split("?", 1)[0]
    if (
        clean_path in {"/api/auth/config", "/api/auth/oidc/token"}
        or _extract_billing_webhook_tenant_slug(clean_path) is not None
    ):
        return AuthResult(True, 200, {}, None)
    is_health_path = clean_path == "/api/health"

    def _enforce_route_rbac(principal: AuthPrincipal) -> AuthResult:
        if auth.is_internal_admin_path(clean_path) and not principal.is_admin():
            return AuthResult(
                False,
                403,
                {
                    "error": "FORBIDDEN_ADMIN_ONLY",
                    "message": f"Route '{clean_path}' requires internal_admin role.",
                    "role": principal.role,
                    "tenant_id": principal.tenant_id,
                },
                principal,
            )
        return AuthResult(True, 200, {}, principal)

    req_tok = db.get_header_ci(headers, "X-FlightDeck-Token")
    auth_hdr = db.get_header_ci(headers, "Authorization")
    bearer_tok = auth_hdr[7:].strip() if auth_hdr.startswith("Bearer ") else ""
    presented_tokens = [t for t in (req_tok, bearer_tok) if t]
    cf_jwt = db.get_header_ci(headers, "Cf-Access-Jwt-Assertion")
    tg_init_data = db.get_header_ci(headers, "X-Telegram-Init-Data")
    if is_health_path and not presented_tokens and not cf_jwt and not tg_init_data:
        return AuthResult(True, 200, {}, None)
    expected_tok = os.environ.get("FLIGHTDECK_API_TOKEN", "").strip()
    oidc_configured = auth.is_oidc_configured()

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
                return _enforce_route_rbac(principal)
            if expected_tok and hmac.compare_digest(candidate, expected_tok):
                principal = AuthPrincipal(
                    user_id="env:flightdeck_api_token",
                    tenant_id="spatialops-internal",
                    role=db.ROLE_INTERNAL_ADMIN,
                    allowed_avenues=db.ALL_AVENUES,
                    auth_method="legacy_api_token",
                )
                return _enforce_route_rbac(principal)
        if bearer_tok and oidc_configured:
            valid, principal, reason = verify_oidc_jwt(bearer_tok)
            if valid and principal is not None:
                return _enforce_route_rbac(principal)
            if is_health_path:
                return AuthResult(True, 200, {}, None)
            return AuthResult(
                False,
                401,
                {
                    "error": "OIDC_INVALID_JWT",
                    "message": reason,
                },
                None,
            )
        if is_health_path:
            return AuthResult(True, 200, {}, None)
        return AuthResult(
            False,
            401,
            {
                "error": "UNAUTHORIZED",
                "message": "Invalid, expired, or revoked API key.",
            },
            None,
        )

    if cf_jwt:
        valid, reason, claims = verify_cf_access_jwt(cf_jwt)
        if not valid or claims is None:
            if is_health_path:
                return AuthResult(True, 200, {}, None)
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
            if is_health_path:
                return AuthResult(True, 200, {}, None)
            return AuthResult(
                False,
                403,
                {
                    "error": "TENANT_ACCESS_DENIED",
                    "message": map_err,
                },
                None,
            )
        return _enforce_route_rbac(principal)

    if tg_init_data:
        valid, status_code, err_code, reason = verify_telegram_init_data(tg_init_data)
        if valid:
            tg_pairs = dict(urllib.parse.parse_qsl(tg_init_data, keep_blank_values=True, strict_parsing=False))
            tg_user = json.loads(tg_pairs.get("user", "{}"))
            tg_uid = (
                f"telegram:{tg_user['id']}"
                if isinstance(tg_user, dict) and tg_user.get("id") is not None
                else "telegram-user"
            )
            principal = AuthPrincipal(
                user_id=tg_uid,
                tenant_id="spatialops-internal",
                role=db.ROLE_INTERNAL_ADMIN,
                allowed_avenues=db.ALL_AVENUES,
                auth_method="telegram_init_data",
            )
            return _enforce_route_rbac(principal)
        if is_health_path:
            return AuthResult(True, 200, {}, None)
        return AuthResult(
            False,
            status_code,
            {
                "error": err_code,
                "message": reason,
            },
            None,
        )

    if oidc_configured:
        return AuthResult(
            False,
            401,
            {
                "error": "OIDC_REQUIRED",
                "message": "Valid Authorization: Bearer OIDC JWT required for /api/* requests.",
            },
            None,
        )

    if expected_tok:
        return AuthResult(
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
        return AuthResult(
            False,
            403,
            {
                "error": "CF_ACCESS_REQUIRED",
                "message": "Verified OIDC JWT, Cloudflare Access JWT, scoped API key, Telegram initData, or FLIGHTDECK_API_TOKEN required for /api/* requests.",
            },
            None,
        )

    bind_host = os.environ.get("FLIGHTDECK_API_HOST", "127.0.0.1").strip().lower()
    if bind_host in {"127.0.0.1", "::1", "localhost"} and is_local_dev_admin_enabled():
        # Explicit local/test opt-out (REQUIRE_CF_ACCESS_JWT=false,
        # FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN=true, no OIDC/FLIGHTDECK_API_TOKEN, loopback-only)
        return AuthResult(True, 200, {}, db.LOCAL_ADMIN_PRINCIPAL)
    return AuthResult(
        False,
        403,
        {
            "error": "CF_ACCESS_REQUIRED",
            "message": (
                "Local auth opt-out is only permitted when bound to loopback."
                if bind_host not in {"127.0.0.1", "::1", "localhost"}
                else "Local dev admin fallback requires FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN=true in addition to REQUIRE_CF_ACCESS_JWT=false on loopback."
            ),
        },
        None,
    )


class FlightDeckAPIHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True
    server_version = "WorkspaceAPI/1.2"
    sys_version = ""
    _ollama_generate = staticmethod(ollama_helpers._ollama_generate)
    _generate_nickname = staticmethod(ollama_helpers._generate_nickname)
    _estimate_entity_quote = staticmethod(ollama_helpers._estimate_entity_quote)

    def version_string(self) -> str:
        return self.server_version

    def setup(self) -> None:
        if self.timeout is None:
            self.timeout = _get_http_idle_timeout()
        super().setup()

    def _set_server_idle(self, idle: bool) -> None:
        setter = getattr(getattr(self, "server", None), "_set_connection_idle", None)
        if callable(setter):
            conn = getattr(self, "connection", None)
            if conn is not None:
                setter(conn, idle)

    def handle_one_request(self) -> None:
        self._body_consumed = False
        self._set_server_idle(True)
        try:
            super().handle_one_request()
        finally:
            self._set_server_idle(False)

    def parse_request(self) -> bool:
        self._set_server_idle(False)
        return super().parse_request()

    def _has_unconsumed_request_body(self) -> bool:
        if getattr(self, "_body_consumed", False):
            return False
        headers = getattr(self, "headers", None)
        if headers is None:
            return False
        if (headers.get("Transfer-Encoding") or "").strip():
            return True
        raw_len = (headers.get("Content-Length") or "").strip()
        if not raw_len:
            return False
        try:
            return int(raw_len) != 0
        except ValueError:
            return True

    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self._last_status_code = int(code)
        self._last_json_payload = payload
        raw = json.dumps(payload).encode("utf-8")
        force_close = bool(getattr(self, "close_connection", False)) or self._has_unconsumed_request_body()
        if force_close:
            self.close_connection = True
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        if force_close:
            self.send_header("Connection", "close")
        self.end_headers()
        if send_body:
            self.wfile.write(raw)

    def do_HEAD(self) -> None:
        self._handle_get(send_body=False)

    def _read_raw_body(self) -> bytes | None:
        raw_len = (self.headers.get("Content-Length") or "").strip()
        if not raw_len:
            self._body_consumed = True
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
            self._body_consumed = True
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
        data = self.rfile.read(length)
        self._body_consumed = True
        return data

    def _parse_json_object(self, raw: bytes) -> dict[str, Any] | None:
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

    def _read_json_body(self) -> dict[str, Any] | None:
        raw = self._read_raw_body()
        if raw is None:
            return None
        return self._parse_json_object(raw)

    def _resolve_request_tenant_id(
        self,
        body: dict[str, Any] | None = None,
        qs: dict[str, list[str]] | None = None,
        *,
        default: str = "default",
    ) -> str:
        principal = db.get_handler_principal(self)
        if not principal.is_admin() and principal.tenant_id:
            return billing.normalize_tenant_id(principal.tenant_id, default=default)
        raw: Any = None
        if isinstance(body, dict) and body.get("tenant_id") is not None and str(body.get("tenant_id")).strip():
            raw = body.get("tenant_id")
        elif isinstance(qs, dict) and qs.get("tenant_id") and str(qs["tenant_id"][0]).strip():
            raw = qs["tenant_id"][0]
        else:
            hdr_tid = db.get_header_ci(self.headers, "X-Tenant-Id")
            if hdr_tid:
                raw = hdr_tid
        return billing.normalize_tenant_id(raw, default=default)

    def _resolve_billing_tenant_id(
        self,
        body: dict[str, Any] | None,
        *,
        default_tenant_id: str = "default",
    ) -> tuple[str | None, Any]:
        """Resolve and authorize the effective billing tenant_id for checkout/portal endpoints."""
        principal = db.get_handler_principal(self)
        try:
            if principal.is_admin():
                return self._resolve_request_tenant_id(body=body, default=default_tenant_id), principal
            if not principal.tenant_id:
                self._send_json(
                    403,
                    {
                        "error": "FORBIDDEN_TENANT_SCOPE",
                        "message": "Authenticated principal is missing a tenant scope.",
                    },
                )
                return None, principal
            body_tid = str(body.get("tenant_id") or "").strip() if isinstance(body, dict) else ""
            hdr_tid = str(db.get_header_ci(self.headers, "X-Tenant-Id") or "").strip()
            if (body_tid and body_tid != principal.tenant_id) or (hdr_tid and hdr_tid != principal.tenant_id):
                self._send_json(
                    403,
                    {
                        "error": "FORBIDDEN_TENANT_SCOPE",
                        "message": "Requested tenant_id does not match authenticated tenant.",
                    },
                )
                return None, principal
            return billing.normalize_tenant_id(principal.tenant_id, default=DEFAULT_BILLING_TENANT_ID), principal
        except ValueError as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
            return None, principal

    def _extract_billable_entity_hint(self, path: str, body: dict[str, Any]) -> str | None:
        """Inspect request payload and principal scope for an authorized non-internal entity hint."""
        principal = db.get_handler_principal(self)
        explicit_only = False
        if isinstance(body, dict):
            req_entity = body.get("entity")
            if req_entity is not None and str(req_entity).strip():
                req_ent_str = str(req_entity).strip()
                if not billing.is_internal_avenue(req_ent_str):
                    if principal.can_access_avenue(req_ent_str):
                        return req_ent_str
                explicit_only = True
            if body.get("white_label"):
                if principal.can_access_avenue("FieldIT-WhiteLabel"):
                    return "FieldIT-WhiteLabel"
            if path == "/api/matters/import":
                rows = body.get("rows") if isinstance(body.get("rows"), list) else body.get("matters")
                if isinstance(rows, list) and rows:
                    saw_omitted = False
                    for row in rows:
                        if isinstance(row, dict):
                            row_ent = str(row.get("entity") or "").strip()
                            if not row_ent:
                                saw_omitted = True
                            elif not billing.is_internal_avenue(row_ent) and principal.can_access_avenue(row_ent):
                                return row_ent
                    if not saw_omitted:
                        explicit_only = True
                csv_text = body.get("csv")
                if isinstance(csv_text, str) and csv_text.strip():
                    try:
                        reader = csv.DictReader(io.StringIO(csv_text))
                        saw_row = False
                        saw_omitted = False
                        for row in reader:
                            saw_row = True
                            cell = ""
                            for k, v in (row or {}).items():
                                if k and str(k).strip().lower() in ("entity", "brand", "avenue"):
                                    candidate = str(v or "").strip()
                                    if candidate:
                                        cell = candidate
                                        break
                            if not cell:
                                saw_omitted = True
                            elif not billing.is_internal_avenue(cell) and principal.can_access_avenue(cell):
                                return cell
                        if saw_row and not saw_omitted:
                            explicit_only = True
                    except (csv.Error, ValueError) as exc:
                        print(
                            f"[flightdeck-api] CSV entity hint parse fallback: {type(exc).__name__}",
                            file=sys.stderr,
                            flush=True,
                        )
            elif path == "/api/print-pack/batch":
                items = body.get("items")
                if isinstance(items, list) and items:
                    saw_omitted = False
                    for item in items:
                        if isinstance(item, dict):
                            if item.get("white_label") and principal.can_access_avenue("FieldIT-WhiteLabel"):
                                return "FieldIT-WhiteLabel"
                            item_ent = str(item.get("entity") or "").strip()
                            if not item_ent:
                                saw_omitted = True
                            elif not billing.is_internal_avenue(item_ent) and principal.can_access_avenue(item_ent):
                                return item_ent
                    if not saw_omitted:
                        explicit_only = True
        if explicit_only:
            return None
        if not principal.is_admin() and principal.allowed_avenues:
            allowed = [str(a).strip() for a in principal.allowed_avenues if str(a).strip() and str(a).strip() != "*"]
            if allowed and all(not billing.is_internal_avenue(a) for a in allowed):
                return allowed[0]
        return None

    def _resolve_billable_context(
        self, path: str, body: dict[str, Any], tenant_id: str | None = None
    ) -> tuple[str | None, str | None]:
        """Return (effective_entity, matter_id) for entitlement enforcement without mutating state."""
        req_mid: str | None = None
        if path.startswith("/api/matters/") and path.endswith("/reinject"):
            parts = path.strip("/").split("/")
            if len(parts) == 4:
                req_mid = parts[2]
        elif isinstance(body, dict) and body.get("matter_id"):
            req_mid = str(body.get("matter_id")).strip()

        req_entity = body.get("entity") if isinstance(body, dict) else None
        hint_entity = self._extract_billable_entity_hint(path, body)
        if path in ("/api/matters", "/api/matters/import", "/api/matters/demo/seed"):
            if hint_entity:
                return hint_entity, req_mid
            ent = str(req_entity).strip() if req_entity is not None and str(req_entity).strip() else "SpatialOps"
            return ent, req_mid
        if hint_entity:
            return hint_entity, req_mid

        existing_entity: str | None = None
        if req_mid:
            existing = db.get_matter(req_mid, tenant_id=tenant_id) if tenant_id else None
            if existing:
                existing_entity = str(existing.get("entity") or "")
        elif tenant_id and os.path.isfile(db.DB_PATH):
            try:
                with STATE_LOCK:
                    cur_state = db.get_state(tenant_id, None)
                existing_entity = str(cur_state.get("entity") or "")
                req_mid = cur_state.get("matter_id")
            except LookupError:
                existing_entity = None
            except Exception as exc:
                print(
                    f"[flightdeck-api] Failed to resolve active matter for entitlement check: {type(exc).__name__}",
                    file=sys.stderr,
                    flush=True,
                )
                existing_entity = None

        if req_entity is not None and str(req_entity).strip():
            req_ent_str = str(req_entity).strip()
            if not billing.is_internal_avenue(req_ent_str):
                return req_ent_str, req_mid
        if existing_entity and not billing.is_internal_avenue(existing_entity):
            return existing_entity, req_mid
        return (str(req_entity).strip() if req_entity else existing_entity), req_mid

    def _resolve_billable_route(self, path: str) -> tuple[str, str, str] | None:
        if path in _BILLABLE_STAGE_ROUTES:
            return _BILLABLE_STAGE_ROUTES[path]
        if path.startswith("/api/matters/") and path.endswith("/reinject"):
            parts = path.strip("/").split("/")
            if len(parts) == 4:
                return ("mutation", "05", "stage05_reinject")
        return None

    def _resolve_entity_and_matter(
        self, path: str, body: dict[str, Any], tenant_id: str | None = None
    ) -> tuple[str, str]:
        req_entity = body.get("entity")
        req_mid = str(body.get("matter_id") or "").strip()
        if not req_mid and path.startswith("/api/matters/") and path.endswith("/reinject"):
            parts = path.strip("/").split("/")
            if len(parts) == 4:
                req_mid = parts[2]
        hint_entity = self._extract_billable_entity_hint(path, body)
        if hint_entity:
            return hint_entity, req_mid
        if req_entity is not None and str(req_entity).strip():
            return str(req_entity).strip(), req_mid
        if path in ("/api/matters", "/api/matters/import", "/api/matters/demo/seed"):
            return "SpatialOps", req_mid
        lookup_tid = tenant_id
        if not lookup_tid:
            try:
                lookup_tid = db.resolve_request_tenant_id(self, body=body)
            except ValueError:
                lookup_tid = db.INTERNAL_TENANT_ID
        if req_mid:
            row = db.get_matter(req_mid, tenant_id=lookup_tid)
            if row:
                return str(row.get("entity") or "SpatialOps"), req_mid
        try:
            with STATE_LOCK:
                st = db.get_state(lookup_tid, None)
            return str(st.get("entity") or "SpatialOps"), str(st.get("matter_id") or req_mid)
        except LookupError:
            return "SpatialOps", req_mid

    def do_GET(self) -> None:
        self._handle_get(send_body=True)

    def _handle_get(self, send_body: bool = True) -> None:
        auth_res = check_request_auth(self.headers, self.path)
        ok, code, err = auth_res
        self.principal = auth_res.principal
        self.auth_principal = auth_res.principal
        if not ok:
            self._send_json(code, err, send_body=send_body)
            return
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/api/auth/config":
            auth_cfg = auth.get_public_oidc_config(request_origin=_derive_request_origin(self.headers))
            auth_cfg["cf_access_allow_unmapped_admin"] = is_cf_access_unmapped_admin_enabled()
            self._send_json(200, auth_cfg, send_body=send_body)
            return
        if parsed.path == "/api/auth/me":
            if auth_res.principal is None:
                self._send_json(401, {"error": "UNAUTHORIZED", "message": "Authentication required."}, send_body=send_body)
                return
            self._send_json(200, auth_res.principal.to_public_dict(), send_body=send_body)
            return
        qs = urllib.parse.parse_qs(parsed.query)
        ok_tenant, scope_tenant_id, tenant_err = resolve_request_tenant_id(
            self.headers, principal=self.principal, query=qs
        )
        if not ok_tenant:
            if parsed.path == "/api/billing/status":
                self._send_json(
                    400,
                    {"ok": False, "error": tenant_err.get("error", "invalid_tenant_id")},
                    send_body=send_body,
                )
                return
            self._send_json(400, tenant_err, send_body=send_body)
            return
        verified_jwt_tid = _resolve_verified_cf_jwt_tenant_id(self.headers, self.principal)
        if verified_jwt_tid and self.principal is not None and self.principal.is_admin():
            self.tenant_id = verified_jwt_tid
        with db.tenant_scope(scope_tenant_id):
            parsed = urllib.parse.urlsplit(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/api/auth/whoami":
                principal = db.get_handler_principal(self)
                self._send_json(200, principal.to_dict(), send_body=send_body)
                return
            if parsed.path == "/api/auth/keys":
                if not db.require_admin(self, send_body=send_body):
                    return
                tid = (qs.get("tenant_id", [None])[0] or "").strip() or None
                with STATE_LOCK:
                    keys = db.list_tenant_api_keys(tenant_id=tid)
                self._send_json(200, {"count": len(keys), "keys": keys}, send_body=send_body)
                return
            if parsed.path == "/api/billing/plans":
                with STATE_LOCK:
                    plans = db.list_plans(active_only=True)
                self._send_json(200, {"ok": True, "plans": plans}, send_body=send_body)
                return
            if parsed.path == "/api/billing/status":
                principal = db.get_handler_principal(self)
                _, default_billing_tenant_id = _resolve_billing_routing_mode()
                try:
                    if principal.is_admin():
                        tenant_id = self._resolve_request_tenant_id(qs=qs, default=default_billing_tenant_id)
                    else:
                        default_tid = principal.tenant_id or DEFAULT_BILLING_TENANT_ID
                        req_tid = (qs.get("tenant_id", [""])[0] or "").strip() or db.get_header_ci(self.headers, "X-Tenant-Id")
                        if req_tid and req_tid != principal.tenant_id:
                            self._send_json(403, {"error": "FORBIDDEN_TENANT_SCOPE", "message": "Requested tenant_id does not match authenticated tenant."}, send_body=send_body)
                            return
                        tenant_id = billing.normalize_tenant_id(default_tid, default=DEFAULT_BILLING_TENANT_ID)
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)}, send_body=send_body)
                    return
                entity = (qs.get("entity", ["FieldIT"])[0] or "FieldIT").strip()
                now_ts = time.time()
                billing_period = db.current_billing_period(now_ts)
                with STATE_LOCK:
                    snapshot = db.get_billing_status_snapshot(tenant_id, billing_period=billing_period)
                is_internal_admin = principal.is_admin()
                stdlib_status = billing.get_billing_status(
                    tenant_id=tenant_id,
                    now=now_ts,
                    subscription=snapshot["subscription"],
                    plan=snapshot["plan"],
                    usage=snapshot["monthly_usage"],
                    plans=snapshot["plans"],
                    include_internal_avenues=is_internal_admin,
                )
                sync_status = get_billing_status(
                    tenant_id=tenant_id,
                    entity=entity,
                    now=now_ts,
                    subscription=snapshot["subscription"],
                    plan=snapshot["plan"],
                    usage=snapshot["usage_summary"],
                    plans=snapshot["plans"],
                )
                merged_usage = dict(stdlib_status.get("usage") or {})
                merged_usage.update(sync_status.get("usage") or {})
                merged_status = dict(sync_status)
                merged_status.update(stdlib_status)
                merged_status["usage"] = merged_usage
                if not is_internal_admin:
                    merged_status.pop("internal_avenues_exempt", None)
                self._send_json(200, merged_status, send_body=send_body)
                return
            if parsed.path == "/api/ollama/tags":
                if not db.require_admin(self, send_body=send_body):
                    return
                force_refresh = (qs.get("refresh", ["0"])[0] or "0").strip() in {"1", "true", "yes"}
                status_code, result = handle_ollama_tags(force_refresh=force_refresh)
                self._send_json(status_code, result, send_body=send_body)
                return
            if print_pack.handle_get_print_pack(self, parsed.path, send_body=send_body):
                return
            if template_schemas.handle_get_template_schemas(self, parsed.path, qs, send_body=send_body):
                return
            routes_get.handle_get(self, send_body=send_body)

    def do_PUT(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        auth_res = check_request_auth(self.headers, path)
        ok, code, err = auth_res
        self.principal = auth_res.principal
        self.auth_principal = auth_res.principal
        if not ok:
            self._send_json(code, err)
            return
        ok_tenant, scope_tenant_id, tenant_err = resolve_request_tenant_id(
            self.headers, principal=self.principal, query=qs
        )
        if not ok_tenant:
            self._send_json(400, tenant_err)
            return
        verified_jwt_tid = _resolve_verified_cf_jwt_tenant_id(self.headers, self.principal)
        if verified_jwt_tid and self.principal is not None and self.principal.is_admin():
            self.tenant_id = verified_jwt_tid
        with db.tenant_scope(scope_tenant_id):
            if path == "/api/tenant/brand/logo":
                ctype = str(self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ctype == "application/json" or not ctype:
                    body = self._read_json_body()
                    if body is None:
                        return
                    routes_get.handle_upload_tenant_logo(self, path, qs, json_body=body)
                else:
                    routes_get.handle_upload_tenant_logo(self, path, qs, json_body=None)
                return
            body = self._read_json_body()
            if body is None:
                return
            if routes_get.handle_put_tenant_template_defaults(self, path, qs, body):
                return
            if template_schemas.handle_post_put_template_schemas(self, path, body, method="PUT"):
                return
            if routes_get.handle_put_tenant_brand(self, path, qs, body) is not False:
                return
            self._send_json(404, {"error": "not_found", "path": path})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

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

        auth_res = check_request_auth(self.headers, path)
        ok, code, err = auth_res
        self.principal = auth_res.principal
        self.auth_principal = auth_res.principal
        if not ok:
            self._send_json(code, err)
            return
        if path == "/api/auth/oidc/token":
            raw_body = self._read_raw_body()
            if raw_body is None:
                return
            status_code, result = _proxy_oidc_token_request(raw_body)
            self._send_json(status_code, result)
            return
        # Stripe webhook MUST verify HMAC-SHA256 on exact raw request bytes before JSON parsing.
        webhook_tenant_slug = _extract_billing_webhook_tenant_slug(path)
        if webhook_tenant_slug is not None:
            raw_body = self._read_raw_body()
            if raw_body is None:
                return
            sig_header = db.get_header_ci(self.headers, "Stripe-Signature")
            resolved_slug = urllib.parse.unquote(webhook_tenant_slug) if webhook_tenant_slug else None
            with STATE_LOCK:
                status_code, result = billing.handle_webhook(
                    raw_body,
                    sig_header,
                    tenant_slug=resolved_slug,
                )
            self._send_json(status_code, result)
            return

        ok_tenant, scope_tenant_id, tenant_err = resolve_request_tenant_id(
            self.headers, principal=self.principal, query=qs
        )
        if not ok_tenant:
            self._send_json(400, tenant_err)
            return
        verified_jwt_tid = _resolve_verified_cf_jwt_tenant_id(self.headers, self.principal)
        if verified_jwt_tid and self.principal is not None and self.principal.is_admin():
            self.tenant_id = verified_jwt_tid
        if path == "/api/tenant/brand/logo":
            with db.tenant_scope(scope_tenant_id):
                ctype = str(self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ctype == "application/json" or not ctype:
                    body = self._read_json_body()
                    if body is None:
                        return
                    routes_get.handle_upload_tenant_logo(self, path, qs, json_body=body)
                else:
                    routes_get.handle_upload_tenant_logo(self, path, qs, json_body=None)
            return
        if path == "/api/matters/import":
            max_bytes = routes_stage01.MAX_IMPORT_PAYLOAD_BYTES
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
            except ValueError:
                self._send_json(400, {"error": "invalid_content_length"})
                return
            if length > max_bytes:
                self._send_json(413, {"error": "payload_too_large", "max_bytes": max_bytes})
                return
            raw = self.rfile.read(min(max(length, 0), max_bytes + 1)) if length > 0 else b""
            if len(raw) > max_bytes:
                self._send_json(413, {"error": "payload_too_large", "max_bytes": max_bytes})
                return
            self._body_consumed = True
            ctype = db.get_header_ci(self.headers, "Content-Type").lower()
            text = raw.decode("utf-8-sig", errors="replace")
            if "text/csv" in ctype or "text/plain" in ctype:
                body: dict[str, Any] = {"format": "csv", "csv": text}
            else:
                try:
                    parsed_body = json.loads(text) if text.strip() else {}
                except Exception:
                    self._send_json(400, {"error": "invalid_json_payload"})
                    return
                if isinstance(parsed_body, list):
                    body = {"format": "json", "rows": parsed_body}
                elif isinstance(parsed_body, dict):
                    body = parsed_body
                else:
                    self._send_json(400, {"error": "invalid_import_payload"})
                    return
        else:
            body = self._read_json_body()
            if body is None:
                return

        with db.tenant_scope(scope_tenant_id):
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
                revoke_tid = str(body.get("tenant_id") or "").strip() or None
                try:
                    key_id = int(raw_id) if raw_id is not None and str(raw_id).strip() != "" else None
                    with STATE_LOCK:
                        revoked = db.revoke_tenant_api_key(
                            key_id=key_id,
                            key_prefix=key_prefix,
                            tenant_id=revoke_tid,
                        )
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
                nested_payload = body.get("payload")
                nested_raw_mid = nested_payload.get("matter_id") if isinstance(nested_payload, dict) else None
                try:
                    dispatch_mid = _validate_optional_matter_id(body.get("matter_id"))
                    nested_mid = _validate_optional_matter_id(nested_raw_mid)
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": "invalid_matter_id", "message": str(exc)})
                    return
                for mid in dict.fromkeys(m for m in (dispatch_mid, nested_mid) if m is not None):
                    ok_access, _ = db.check_matter_access(self, mid, allow_missing=True)
                    if not ok_access:
                        return
                if not principal.is_admin():
                    req_tid = str(body.get("tenant_id") or body.get("tenantId") or db.get_header_ci(self.headers, "X-Tenant-Id") or "").strip()
                    if req_tid and req_tid != principal.tenant_id:
                        self._send_json(403, {"error": "FORBIDDEN_TENANT_SCOPE", "message": "Requested tenant_id does not match authenticated tenant."})
                        return
                workflow_slug = str(body.get("workflow") or body.get("workflow_slug") or "").strip()
                if workflow_slug:
                    scoped_body = dict(body)
                    scoped_body["entity"] = entity_val
                    if not principal.is_admin() or not (scoped_body.get("tenant_id") or scoped_body.get("tenantId") or db.get_header_ci(self.headers, "X-Tenant-Id")):
                        scoped_body["tenant_id"] = principal.tenant_id
                    status_code, result = handle_n8n_dispatch(self.headers, scoped_body)
                    self._send_json(status_code, result)
                    return
                static_cred = integrations.STATIC_N8N_CREDENTIAL_ID
                for hdr_name in ("Authorization", "X-N8N-Credential-Id", "X-Webhook-Credential"):
                    if static_cred in db.get_header_ci(self.headers, hdr_name):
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
                matter_isolated = bool(
                    isinstance(nested_payload, dict)
                    and (
                        integrations.is_isolated_classification(nested_payload)
                        or integrations.is_client_isolated_payload(nested_payload)
                    )
                )
                if not matter_isolated:
                    for mid in dict.fromkeys(m for m in (dispatch_mid, nested_mid) if m is not None):
                        with db.STATE_LOCK:
                            matter_rec = db.get_matter(mid, tenant_id=principal.tenant_id)
                            if matter_rec is None and principal.is_admin():
                                matter_rec = db.get_matter(mid, unscoped=True)
                        if isinstance(matter_rec, dict) and (
                            bool(matter_rec.get("isolated"))
                            or integrations.is_isolated_classification(matter_rec)
                            or integrations.is_client_isolated_payload(matter_rec)
                        ):
                            matter_isolated = True
                            break
                resolved_avenue = str(
                    body.get("avenue")
                    or (nested_payload.get("avenue") if isinstance(nested_payload, dict) else "")
                    or ""
                ).strip()
                resolved_brand = str(
                    body.get("brand")
                    or (nested_payload.get("brand") if isinstance(nested_payload, dict) else "")
                    or ""
                ).strip()
                dispatched_payload, _ = integrations.stamp_tenant_n8n_payload(
                    principal.tenant_id,
                    dispatched_payload,
                    entity=entity_val,
                    avenue=resolved_avenue,
                    brand=resolved_brand,
                    force_isolated=matter_isolated,
                )
                res = integrations._post_n8n_webhook(dispatched_payload, tenant_id=principal.tenant_id)
                self._send_json(200, {"ok": True, "tenant_id": principal.tenant_id, "entity": entity_val, "n8n": res})
                return

            if path == "/api/billing/checkout":
                if not db.require_tenant_admin(self):
                    return
                use_n8n_billing, default_billing_tenant_id = _resolve_billing_routing_mode()
                tenant_id, principal = self._resolve_billing_tenant_id(
                    body,
                    default_tenant_id=default_billing_tenant_id,
                )
                if tenant_id is None:
                    return
                if use_n8n_billing:
                    status_code, result = request_n8n_billing_session(
                        "checkout",
                        body,
                        tenant_id=tenant_id,
                        allow_customer_override=principal.is_admin(),
                    )
                else:
                    plan_id = str(body.get("plan_id") or body.get("plan_code") or "").strip()
                    success_url = str(body.get("success_url") or "").strip()
                    cancel_url = str(body.get("cancel_url") or "").strip()
                    seats = body.get("seats", 1)
                    customer_email = body.get("customer_email")
                    status_code, result = billing.create_checkout_session(
                        tenant_id=tenant_id,
                        plan_id=plan_id,
                        success_url=success_url,
                        cancel_url=cancel_url,
                        seats=seats,
                        customer_email=customer_email,
                    )
                self._send_json(status_code, result)
                return

            if path == "/api/billing/portal":
                if not db.require_tenant_admin(self):
                    return
                use_n8n_billing, default_billing_tenant_id = _resolve_billing_routing_mode()
                tenant_id, principal = self._resolve_billing_tenant_id(
                    body,
                    default_tenant_id=default_billing_tenant_id,
                )
                if tenant_id is None:
                    return
                if use_n8n_billing:
                    status_code, result = request_n8n_billing_session(
                        "portal",
                        body,
                        tenant_id=tenant_id,
                        allow_customer_override=principal.is_admin(),
                    )
                else:
                    return_url = str(body.get("return_url") or "").strip()
                    flow_type = str(body.get("flow_type") or "").strip() or None
                    status_code, result = billing.create_portal_session(
                        tenant_id=tenant_id,
                        return_url=return_url,
                        flow_type=flow_type,
                    )
                self._send_json(status_code, result)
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

            if routes_branding.handle_post_branding(self, path, body):
                return

            if path == "/api/diagnostics/replay-pending":
                if not db.require_admin(self):
                    return
                from doc_helpers import validate_matter_id
                raw_mid = body.get("matter_id") if isinstance(body, dict) else None
                valid_mid: str | None = None
                if raw_mid is not None and str(raw_mid).strip() != "":
                    try:
                        valid_mid = validate_matter_id(raw_mid)
                    except ValueError:
                        self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(raw_mid)})
                        return
                res = health_diagnostics.replay_pending_queues(matter_id=valid_mid)
                self._send_json(200, res)
                return

            if path.startswith("/api/jobs/"):
                parts = path.strip("/").split("/")
                if len(parts) == 4 and parts[0] == "api" and parts[1] == "jobs":
                    job_id = parts[2]
                    action = parts[3]
                    if action in ("cancel", "retry"):
                        if not db.require_write(self):
                            return
                        principal = db.get_handler_principal(self)
                        job_tenant_id: str | None = None
                        allow_all = principal.is_admin()
                        if not allow_all:
                            try:
                                job_tenant_id = db.resolve_request_tenant_id(
                                    self, body=body if isinstance(body, dict) else None
                                )
                            except ValueError as exc:
                                err_code = str(exc).split(":", 1)[0]
                                self._send_json(400, {"error": err_code, "message": str(exc)})
                                return
                        if action == "cancel":
                            job = job_runner.cancel_job(
                                job_id, tenant_id=job_tenant_id, allow_all_tenants=allow_all
                            )
                            if job is None:
                                self._send_json(404, {"error": "job_not_found", "job_id": job_id})
                                return
                            self._send_json(200, job)
                            return
                        job, err_code = job_runner.retry_job(
                            job_id, tenant_id=job_tenant_id, allow_all_tenants=allow_all
                        )
                        if err_code == "job_not_found":
                            self._send_json(404, {"error": "job_not_found", "job_id": job_id})
                            return
                        if err_code == "invalid_matter_id":
                            self._send_json(400, {"error": "invalid_matter_id", "job_id": job_id})
                            return
                        if err_code == "job_runner_shutting_down":
                            self._send_json(503, {"error": err_code, "job_id": job_id})
                            return
                        if err_code is not None or job is None:
                            self._send_json(409, {"error": err_code or "retry_rejected", "job_id": job_id})
                            return
                        self._send_json(202, job)
                        return

            # Offline-first cached entitlement & quota gate for billable Stage 00-05 mutations
            # (zero runtime HTTP calls to n8n or Stripe; internal avenues always exempt).
            billable_action = billing.billable_action_for_path(path)
            billable_route = self._resolve_billable_route(path)
            effective_entity: str | None = None
            billable_matter_id: str | None = None
            billable_tenant_id = "default"
            entitlement_result: dict[str, Any] | None = None
            usage_ctx: tuple[str, str, str, str] | None = None

            use_n8n_sync_gate = bool(is_strict_billing_enforcement_enabled())

            if (use_n8n_sync_gate and billable_route is not None) or billable_action is not None:
                if not db.require_write(self):
                    return

            if use_n8n_sync_gate and billable_route is not None:
                action_kind, stage_code, usage_event_type = billable_route
                try:
                    sync_tid = self._resolve_request_tenant_id(body=body, default="")
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if not sync_tid:
                    self._send_json(
                        400,
                        {
                            "ok": False,
                            "error": "missing_tenant_id",
                            "message": "tenant_id is required when strict billing enforcement is enabled.",
                        },
                    )
                    return
                entity_val, resolved_mid = self._resolve_entity_and_matter(path, body, tenant_id=sync_tid)
                decision = evaluate_billing_entitlement(entity_val, tenant_id=sync_tid, action=action_kind)
                if not decision.get("allowed", False):
                    self._send_json(
                        402,
                        {
                            "ok": False,
                            "error": decision.get("reason", "billing_entitlement_required"),
                            "message": decision.get("message", "Active FieldIT subscription required."),
                            "stage": stage_code,
                            "entity": entity_val,
                            "tenant_id": sync_tid,
                            "entitlement": decision,
                        },
                    )
                    return
                if not decision.get("exempt", False):
                    usage_ctx = (sync_tid, usage_event_type, stage_code, resolved_mid)
            elif billable_action is not None:
                try:
                    billable_tenant_id = self._resolve_request_tenant_id(body=body)
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                effective_entity, billable_matter_id = self._resolve_billable_context(
                    path, body, tenant_id=billable_tenant_id
                )
                with STATE_LOCK:
                    entitlement_result = billing.check_entitlement(
                        effective_entity,
                        tenant_id=billable_tenant_id,
                        action=billable_action,
                    )
                if not entitlement_result.get("allowed"):
                    self._send_json(int(entitlement_result.get("http_status", 402)), entitlement_result)
                    return

            self._last_status_code = 0
            self._last_json_payload = None
            dispatched = False
            if routes_stage01.handle_post_stage01(self, path, body) is not False:
                dispatched = True
            elif routes_stage02.handle_post_stage02(self, path, body) is not False:
                dispatched = True
            elif routes_stage02c_04.handle_post_stage02c_04(self, path, body) is not False:
                dispatched = True
            elif print_pack.handle_post_print_pack(self, path, body):
                dispatched = True
            elif template_schemas.handle_post_put_template_schemas(self, path, body, method="POST"):
                dispatched = True
            elif path.startswith("/api/matters/") and path.endswith("/reinject"):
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
                        if req_entity is not None and str(req_entity).strip():
                            if not db.require_avenue_access(self, str(req_entity)):
                                return
                        elif not principal.allowed_avenues:
                            self._send_json(403, {"error": "FORBIDDEN_AVENUE", "message": "No allowed avenues configured."})
                            return
                        payload["tenant_id"] = principal.tenant_id
                    try:
                        tenant_id = db.resolve_request_tenant_id(self, body=payload)
                    except ValueError as exc:
                        err_code = str(exc).split(":", 1)[0]
                        self._send_json(400, {"error": err_code, "message": str(exc)})
                        return
                    status_code, result = handle_reinject(matter_id, payload, tenant_id=tenant_id)
                    self._send_json(status_code, result)
                    dispatched = True

            if not dispatched:
                self._send_json(404, {"error": "not_found", "path": path})
                return

            if 200 <= int(getattr(self, "_last_status_code", 0)) < 300:
                if usage_ctx is not None:
                    tid, u_type, stg_code, mid_val = usage_ctx
                    with STATE_LOCK:
                        db.record_usage_event(
                            tenant_id=tid,
                            event_type=u_type,
                            stage_code=stg_code,
                            matter_id=mid_val,
                            metadata={"path": path},
                        )
                elif (
                    billable_action is not None
                    and entitlement_result is not None
                    and not entitlement_result.get("bypassed")
                ):
                    recorded_mid = billable_matter_id
                    if isinstance(self._last_json_payload, dict) and self._last_json_payload.get("matter_id"):
                        recorded_mid = str(self._last_json_payload["matter_id"])
                    with STATE_LOCK:
                        billing.record_billable_usage(
                            effective_entity,
                            billable_tenant_id,
                            billable_action,
                            matter_id=recorded_mid,
                            metadata={"path": path},
                        )


def handle_reinject(
    matter_id: str,
    payload: dict[str, Any],
    tenant_id: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Upsert a Stage 01 inference payload into a matter and advance it to the next stage."""
    from doc_helpers import validate_matter_id, validate_revision

    sanitized_payload = stage_guards.strip_untrusted_bypass_keys(payload)
    raw_tid = tenant_id if tenant_id is not None else sanitized_payload.get("tenant_id")
    try:
        tid = db.validate_tenant_id(raw_tid)
    except ValueError as exc:
        err_code = str(exc).split(":", 1)[0]
        return 400, {"error": err_code, "message": str(exc)}
    try:
        mid = validate_matter_id(matter_id)
    except ValueError:
        return 400, {"error": "invalid_matter_id", "matter_id": str(matter_id or "").strip()}
    body_mid = str(sanitized_payload.get("matter_id") or mid).strip()
    if body_mid != mid:
        return 409, {"error": "matter_id_mismatch", "path": mid, "body": body_mid}
    rev_override: str | None = None
    raw_rev = sanitized_payload.get("revision")
    if raw_rev is not None and str(raw_rev).strip() != "":
        try:
            rev_override = validate_revision(raw_rev)
        except ValueError:
            return 400, {"error": "invalid_revision", "revision": str(raw_rev)}
    next_override: str | None = None
    raw_next_val = sanitized_payload.get("next_stage")
    if raw_next_val is not None and str(raw_next_val).strip() != "":
        next_override = str(raw_next_val).strip().lower()
        if next_override not in db.ALLOWED_STAGES:
            return 400, {
                "error": "INVALID_STAGE",
                "message": (
                    f"Unknown next_stage '{next_override}'; allowed stages are: "
                    f"{', '.join(sorted(db.ALLOWED_STAGES))}."
                ),
                "matter_id": mid,
                "target_stage": next_override,
                "allowed_stages": sorted(db.ALLOWED_STAGES),
                "blocking_gate": {
                    "stage": next_override,
                    "verdict": "INVALID_STAGE",
                    "allowed_stages": sorted(db.ALLOWED_STAGES),
                },
                "gates": {},
            }
    raw_entity = sanitized_payload.get("entity")
    entity_val = str(raw_entity).strip() if raw_entity is not None else ""
    resolved_entity_key: str | None = None
    if entity_val:
        try:
            resolved_entity_key = branding.resolve_entity_key(entity_val)
        except ValueError:
            return 400, {"error": "invalid_entity", "entity": entity_val}
    raw_specs = sanitized_payload.get("locked_specs") or []
    if isinstance(raw_specs, list):
        specs = [str(s).strip() for s in raw_specs if str(s).strip()]
    elif isinstance(raw_specs, str) and raw_specs.strip():
        specs = [raw_specs.strip()]
    else:
        specs = []
    raw_summary = sanitized_payload.get("inference_summary")
    if raw_summary is None or not str(raw_summary).strip():
        raw_summary = sanitized_payload.get("intake_summary")
    incoming_summary_text = str(raw_summary or "").strip()
    raw_nickname = sanitized_payload.get("nickname")
    incoming_nickname = str(raw_nickname).strip() if raw_nickname is not None else ""
    try:
        with STATE_LOCK:
            current_state = db.get_state(tid, mid)
            current_entity = str(current_state.get("entity") or "").strip()
            if entity_val and current_entity:
                try:
                    current_entity_key = branding.resolve_entity_key(current_entity)
                except ValueError:
                    current_entity_key = current_entity.lower()
                if resolved_entity_key != current_entity_key:
                    return 409, {
                        "error": "ENTITY_MISMATCH",
                        "message": (
                            f"Matter {mid} belongs to entity '{current_entity}' and cannot be "
                            f"reassigned to '{entity_val}' via reinject."
                        ),
                        "matter_id": mid,
                        "current_entity": current_entity,
                        "requested_entity": entity_val,
                    }

            current_stage = str(current_state.get("selectedStage") or "").strip().lower()
            next_code = next_override or (current_stage if current_stage in db.ALLOWED_STAGES else "02")
            ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                "POST /api/matters/<id>/reinject",
                current_state,
                matter_id=mid,
                target_stage=next_code,
            )
            if not ok_guard:
                return guard_code, guard_err

            effective_rev = rev_override or str(current_state.get("revision") or "").strip() or "v1.1"
            effective_nickname = incoming_nickname if incoming_nickname else str(current_state.get("nickname") or "")
            existing_summary = str(current_state.get("intake_summary") or "").strip()
            if specs:
                spec_block = "Locked specs:\n" + "\n".join(f"- {s}" for s in specs)
                base_summary = incoming_summary_text or existing_summary
                effective_summary = f"{base_summary}\n\n{spec_block}" if base_summary else spec_block
            else:
                effective_summary = incoming_summary_text if incoming_summary_text else str(current_state.get("intake_summary") or "")

            existing_discovery_raw = current_state.get("discovery_json")
            merged_discovery: dict[str, Any]
            if isinstance(existing_discovery_raw, dict):
                merged_discovery = dict(existing_discovery_raw)
            elif isinstance(existing_discovery_raw, str) and existing_discovery_raw.strip():
                try:
                    parsed_discovery = json.loads(existing_discovery_raw)
                except (TypeError, ValueError):
                    merged_discovery = {"prior_discovery_raw": existing_discovery_raw}
                else:
                    if isinstance(parsed_discovery, dict):
                        merged_discovery = dict(parsed_discovery)
                    else:
                        merged_discovery = {"prior_discovery_raw": parsed_discovery}
            else:
                merged_discovery = {}
            merged_discovery["last_reinject"] = dict(sanitized_payload)

            existing_gates = current_state.get("gates") if isinstance(current_state.get("gates"), dict) else {}
            existing_next_verdict = existing_gates.get(next_code)
            reinject_gates: dict[str, str] = {"01": "LOCKED"}
            if not stage_guards.is_completed_gate_verdict(existing_next_verdict, next_code):
                reinject_gates[next_code] = "ACTIVE"
            needs_protected_gates = any(
                str(k).strip().lower() in stage_guards.PROTECTED_DOWNSTREAM_GATES
                for k in reinject_gates
            )

            update: dict[str, Any] = {
                "matter_id": mid,
                "nickname": effective_nickname,
                "intake_summary": effective_summary.strip(),
                "revision": effective_rev,
                "selectedStage": next_code,
                "discovery_json": merged_discovery,
                "gates": reinject_gates,
                "event": (
                    f"Re-injected Stage {sanitized_payload.get('source_stage', '01')} "
                    f"inference -> {sanitized_payload.get('next_stage') or next_code}."
                ),
            }
            if entity_val and not current_entity:
                update["entity"] = entity_val
            if resolved_entity_key == "it_whitelabel":
                update["isolated"] = True
            if payload.get("tenant_id"):
                update["tenant_id"] = str(payload["tenant_id"]).strip()

            state = db.update_state(tid, update, allow_protected_gates=needs_protected_gates)
    except LookupError:
        return 404, {"error": "matter_not_found", "tenant_id": tid, "matter_id": mid}
    return 200, {"ok": True, "tenant_id": tid, "matter_id": mid, "selectedStage": next_code, "state": state}


def handle_ollama_tags(force_refresh: bool = False) -> tuple[int, dict[str, Any]]:
    """Proxy GET /api/ollama/tags through the shared 15s circuit breaker."""
    res = ollama_helpers.get_ollama_tags(force_refresh=force_refresh)
    return (200 if res.get("ok") else 503), res


def handle_ollama_embeddings(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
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


def handle_ollama_chat(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Proxy POST /api/ollama/chat through ollama_helpers.ollama_chat (zero-egress, 15s breaker)."""
    raw_messages = payload.get("messages")
    messages: list[dict[str, Any]] = []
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


def handle_n8n_dispatch(headers: Any, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Authenticated API-mediated n8n ingress for multi-tenant SaaS workloads.

    Validates tenant_id, rejects direct static n8n webhook credential ID passthrough
    (gXO4TxzGWO2SBo5R), enforces CLIENT-ISOLATED mode for external/FieldIT tenants,
    and dispatches server-side via integrations.dispatch_tenant_n8n_workflow.
    """
    body = payload if isinstance(payload, dict) else {}

    # Reject callers attempting to authenticate or pass through the legacy static n8n credential ID
    static_cred = integrations.STATIC_N8N_CREDENTIAL_ID
    for hdr_name in ("Authorization", "X-N8N-Credential-Id", "X-Webhook-Credential"):
        hdr_val = db.get_header_ci(headers, hdr_name)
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

    header_tenant = db.get_header_ci(headers, "X-Tenant-Id")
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
    dispatch_payload: dict[str, Any] = dict(nested_payload) if isinstance(nested_payload, dict) else {
        k: v for k, v in body.items() if k not in {"workflow", "workflow_slug", "credential_id", "webhook_credential"}
    }
    try:
        _validate_optional_matter_id(body.get("matter_id"))
        _validate_optional_matter_id(dispatch_payload.get("matter_id"))
    except ValueError as exc:
        return 400, {
            "ok": False,
            "error": "invalid_matter_id",
            "message": str(exc),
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


def _validate_optional_matter_id(raw_value: Any) -> str | None:
    """Validate an optional matter_id; treat None/empty/whitespace as omitted."""
    if raw_value is None:
        return None
    if isinstance(raw_value, str):
        stripped = raw_value.strip()
        if not stripped:
            return None
        return db.validate_matter_id(stripped)
    return db.validate_matter_id(raw_value)


def _checkpoint_wal_truncate() -> bool:
    """Checkpoint and truncate the SQLite WAL file under STATE_LOCK during shutdown.

    Returns True only when a SQLite WAL checkpoint completed with busy == 0.
    """
    if db.is_postgres_enabled():
        return False
    try:
        with STATE_LOCK:
            db.close_sqlite_pools()
            if not os.path.isfile(db.DB_PATH):
                return False
            try:
                with db.get_conn() as conn:
                    row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
            finally:
                db.close_sqlite_pools()
        if row is None:
            print(
                "[flightdeck-api] WARNING: WAL checkpoint on shutdown returned no result.",
                file=sys.stderr,
                flush=True,
            )
            return False
        busy, log_frames, checkpointed = int(row[0]), int(row[1]), int(row[2])
        if busy != 0:
            print(
                f"[flightdeck-api] WARNING: WAL checkpoint on shutdown incomplete "
                f"(busy={busy}, log={log_frames}, checkpointed={checkpointed}).",
                file=sys.stderr,
                flush=True,
            )
            return False
        return True
    except Exception as exc:
        print(f"[flightdeck-api] WAL checkpoint on shutdown failed: {exc}", file=sys.stderr, flush=True)
        return False


class BoundedThreadingHTTPServer(_StdlibThreadingHTTPServer):
    """ThreadingHTTPServer with a deeper listen backlog and bounded worker thread pool."""

    request_queue_size = 128
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        RequestHandlerClass: type[BaseHTTPRequestHandler],
        bind_and_activate: bool = True,
        *,
        max_workers: int | None = None,
    ) -> None:
        self.max_workers = max(1, int(max_workers)) if max_workers is not None else _get_http_workers()
        self._idle_lock = threading.Lock()
        self._idle_connections: set[socket.socket] = set()
        self._closing = False
        super().__init__(server_address, RequestHandlerClass, bind_and_activate=bind_and_activate)
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix="flightdeck-http",
        )

    def _set_connection_idle(self, conn: socket.socket, idle: bool) -> None:
        close_now = False
        with self._idle_lock:
            if idle:
                if self._closing:
                    close_now = True
                else:
                    self._idle_connections.add(conn)
            else:
                self._idle_connections.discard(conn)
        if close_now:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def process_request(self, request: Any, client_address: Any) -> None:
        try:
            self._executor.submit(self.process_request_thread, request, client_address)
        except RuntimeError:
            self.shutdown_request(request)

    def server_close(self) -> None:
        with self._idle_lock:
            self._closing = True
            idle_sockets = list(self._idle_connections)
            self._idle_connections.clear()
        for sock in idle_sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        try:
            super().server_close()
        finally:
            executor = getattr(self, "_executor", None)
            if executor is not None:
                executor.shutdown(wait=True, cancel_futures=True)


# Preserve module-level attribute name used by main() and tests/test_job_runner_hardening.py
ThreadingHTTPServer = BoundedThreadingHTTPServer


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

    print(f"[flightdeck-api] Listening on http://{host}:{port} ({db.storage_backend_name()})", flush=True)
    log_startup_security_warnings()
    try:
        server.serve_forever()
    finally:
        server.server_close()
        try:
            shutdown_timeout = float(os.environ.get("FLIGHTDECK_SHUTDOWN_TIMEOUT", "5.0"))
        except ValueError:
            shutdown_timeout = 5.0
        try:
            job_runner.shutdown_job_runner(timeout=shutdown_timeout)
        except Exception as exc:
            print(f"[flightdeck-api] JobRunner shutdown warning: {exc}", flush=True)
        try:
            db.close_pg_pools()
        except Exception as exc:
            print(f"[flightdeck-api] PostgreSQL pool close warning: {exc}", flush=True)
        wal_checkpointed = _checkpoint_wal_truncate()
        if wal_checkpointed:
            print("[flightdeck-api] Shutdown complete (jobs drained, pools closed, WAL checkpointed).", flush=True)
        else:
            print(
                "[flightdeck-api] Shutdown complete (jobs drained, pools closed, WAL checkpoint skipped or incomplete).",
                flush=True,
            )


if __name__ == "__main__":
    main()
