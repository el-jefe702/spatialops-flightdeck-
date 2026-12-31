"""Unit, integration, and Playwright E2E tests for stdlib Stripe billing and cached entitlement gates."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import io
import json
import mimetypes
import sqlite3
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import billing  # noqa: E402
import db  # noqa: E402
from backend import app as flightdeck_app  # noqa: E402


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    db.init_db()
    return data_dir


class _MockHTTPResponse:
    def __init__(self, payload: Dict[str, Any], status: int = 200) -> None:
        self._raw = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_MockHTTPResponse":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


class _CapturingHandler(flightdeck_app.FlightDeckAPIHandler):
    def __init__(self, path: str, headers: Dict[str, str], raw_body: bytes = b"") -> None:
        self.path = path
        self.headers = headers  # type: ignore[assignment]
        self.rfile = io.BytesIO(raw_body)
        self.wfile = io.BytesIO()
        self.sent: List[Tuple[int, Any]] = []

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self._last_status_code = int(code)
        self._last_json_payload = payload
        self.sent.append((code, payload))


# ---------------------------------------------------------------------------
# 1. Database Schema Initialization (Fresh & Pre-existing Legacy DB)
# ---------------------------------------------------------------------------


def test_db_init_creates_billing_tables_on_fresh_and_legacy_databases(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Fresh DB
    _init_temp_db(monkeypatch, tmp_path / "fresh")
    with db.get_conn() as conn:
        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert {"plans", "subscriptions", "usage_events", "stripe_webhook_events"}.issubset(tables)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(matters)").fetchall()}
        assert "tenant_id" in cols
        plans = db.list_plans()
        assert [p["plan_id"] for p in plans] == [
            "fieldit_starter",
            "fieldit_pro",
            "fieldit_enterprise",
        ]

    # Pre-existing legacy DB with only the original 5 operational tables
    legacy_dir = tmp_path / "legacy" / "data"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    legacy_db = legacy_dir / "flightdeck.db"
    with sqlite3.connect(legacy_db) as conn:
        conn.executescript(
            """
            CREATE TABLE matters (
                matter_id TEXT PRIMARY KEY,
                revision TEXT NOT NULL DEFAULT 'v1.1',
                entity TEXT NOT NULL DEFAULT 'SpatialOps',
                isolated INTEGER NOT NULL DEFAULT 1,
                selected_stage TEXT NOT NULL DEFAULT '00',
                frozen_release INTEGER NOT NULL DEFAULT 0,
                pricing_tier TEXT NOT NULL DEFAULT 'PARTNER_25',
                quote_usd REAL NOT NULL DEFAULT 3600.0,
                webhook_queue_count INTEGER NOT NULL DEFAULT 0,
                idempotency_locked INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO matters (matter_id, entity, created_at, updated_at)
            VALUES ('MAT-20261201-001', 'SpatialOps', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z');
            """
        )

    db.reset_init_state()
    monkeypatch.setattr(db, "DATA_DIR", str(legacy_dir))
    monkeypatch.setattr(db, "DB_PATH", str(legacy_db))
    db.init_db()

    with db.get_conn() as conn:
        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert {"plans", "subscriptions", "usage_events", "stripe_webhook_events"}.issubset(tables)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(matters)").fetchall()}
        assert "tenant_id" in cols
        existing = conn.execute(
            "SELECT matter_id, tenant_id FROM matters WHERE matter_id='MAT-20261201-001'"
        ).fetchone()
        assert existing is not None
        assert existing["tenant_id"] == db.DEFAULT_TENANT_ID


# ---------------------------------------------------------------------------
# 2. HMAC-SHA256 Signature Verification & Replay Rejection
# ---------------------------------------------------------------------------


def test_stripe_signature_verification_and_replay_tolerance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "whsec_test_secret_12345"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)
    monkeypatch.setenv("STRIPE_WEBHOOK_TOLERANCE_SECONDS", "300")

    raw = b'{"id":"evt_sig_1","type":"checkout.session.completed","data":{"object":{}}}'
    now = 1_766_000_000.0
    valid_hdr = billing.build_stripe_signature_header(raw, secret, timestamp=int(now - 30))

    ok, reason = billing.verify_stripe_signature(raw, valid_hdr, now=now)
    assert ok is True
    assert reason == ""

    # Multi-v1 header (Stripe key rotation)
    ts_now = int(now - 10)
    good_v1 = billing.build_stripe_signature_header(raw, secret, timestamp=ts_now).split("v1=")[1]
    ok_multi, _ = billing.verify_stripe_signature(raw, f"t={ts_now},v1=deadbeef,v1={good_v1}", now=now)
    assert ok_multi is True

    # Tampered body fails closed
    ok_tamper, reason_tamper = billing.verify_stripe_signature(raw + b" ", valid_hdr, now=now)
    assert ok_tamper is False
    assert reason_tamper == "signature_mismatch"

    # Expired timestamp fails closed (replay tolerance)
    old_hdr = billing.build_stripe_signature_header(raw, secret, timestamp=int(now - 600))
    ok_old, reason_old = billing.verify_stripe_signature(raw, old_hdr, now=now)
    assert ok_old is False
    assert reason_old == "timestamp_out_of_tolerance"

    # Missing header fails closed
    ok_missing, reason_missing = billing.verify_stripe_signature(raw, "", now=now)
    assert ok_missing is False
    assert reason_missing == "missing_stripe_signature"

    # Missing secret fails closed
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    ok_nosec, reason_nosec = billing.verify_stripe_signature(raw, valid_hdr, now=now)
    assert ok_nosec is False
    assert reason_nosec == "stripe_webhook_secret_not_configured"


# ---------------------------------------------------------------------------
# 3. Checkout Session & Customer Portal Creation (Pure Stdlib urllib.request)
# ---------------------------------------------------------------------------


def test_checkout_and_portal_sessions_via_stdlib_urllib(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    secret_key = "sk_test_super_secret_do_not_leak"
    monkeypatch.setenv("STRIPE_SECRET_KEY", secret_key)
    monkeypatch.setenv("STRIPE_API_BASE", "https://api.stripe.test")
    monkeypatch.setenv("STRIPE_PRICE_FIELDIT_PRO", "price_1TestProMonthly")

    captured_requests: List[Tuple[str, Dict[str, str], Dict[str, List[str]]]] = []

    def _fake_urlopen(req: urllib.request.Request, timeout: float = 15.0) -> _MockHTTPResponse:
        body_qs = urllib.parse.parse_qs((req.data or b"").decode("utf-8"))
        hdrs = {k.lower(): v for k, v in req.header_items()}
        captured_requests.append((req.full_url, hdrs, body_qs))
        if req.full_url.endswith("/v1/checkout/sessions"):
            return _MockHTTPResponse({"id": "cs_test_123", "url": "https://checkout.stripe.com/c/pay/cs_test_123"})
        if req.full_url.endswith("/v1/billing_portal/sessions"):
            return _MockHTTPResponse({"id": "bps_test_456", "url": "https://billing.stripe.com/p/session/bps_test_456"})
        raise AssertionError(f"Unexpected URL: {req.full_url}")

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    code, res = billing.create_checkout_session(
        tenant_id="tenant_acme",
        plan_id="fieldit_pro",
        success_url="https://flightdeck.example.com/?checkout=success",
        cancel_url="https://flightdeck.example.com/?checkout=canceled",
        seats=3,
        customer_email="ops@acme.test",
    )
    assert code == 200
    assert res["ok"] is True
    assert res["session_id"] == "cs_test_123"
    assert res["url"] == "https://checkout.stripe.com/c/pay/cs_test_123"
    assert secret_key not in json.dumps(res)

    url, hdrs, form = captured_requests[0]
    assert url == "https://api.stripe.test/v1/checkout/sessions"
    assert hdrs["authorization"] == f"Bearer {secret_key}"
    assert form["mode"] == ["subscription"]
    assert form["line_items[0][price]"] == ["price_1TestProMonthly"]
    assert form["line_items[0][quantity]"] == ["3"]
    assert form["metadata[tenant_id]"] == ["tenant_acme"]
    assert form["metadata[plan_id]"] == ["fieldit_pro"]

    # Portal fails with 404 before a Stripe customer exists
    code_no_cust, res_no_cust = billing.create_portal_session(
        tenant_id="tenant_acme",
        return_url="https://flightdeck.example.com/",
    )
    assert code_no_cust == 404
    assert res_no_cust["error"] == "no_stripe_customer"

    # Seed customer and create portal session
    db.upsert_subscription(
        "tenant_acme",
        "fieldit_pro",
        stripe_customer_id="cus_acme_999",
        stripe_subscription_id="sub_acme_999",
        status="active",
        provisioned=True,
    )
    code_p, res_p = billing.create_portal_session(
        tenant_id="tenant_acme",
        return_url="https://flightdeck.example.com/",
    )
    assert code_p == 200
    assert res_p["url"] == "https://billing.stripe.com/p/session/bps_test_456"
    assert secret_key not in json.dumps(res_p)
    p_url, _, p_form = captured_requests[1]
    assert p_url == "https://api.stripe.test/v1/billing_portal/sessions"
    assert p_form["customer"] == ["cus_acme_999"]


# ---------------------------------------------------------------------------
# 4. Webhook State Transitions & Idempotent Event Replay Rejection
# ---------------------------------------------------------------------------


def test_webhook_state_transitions_and_replay_rejection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    secret = "whsec_lifecycle_test"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)
    monkeypatch.setenv("BILLING_OFFLINE_GRACE_HOURS", "48")

    now = 1_766_500_000.0

    def _send(event: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        raw = json.dumps(event, separators=(",", ":")).encode("utf-8")
        sig = billing.build_stripe_signature_header(raw, secret, timestamp=int(now))
        return billing.handle_webhook(raw, sig, now=now)

    # 1) checkout.session.completed -> provisions workspace
    code, res = _send(
        {
            "id": "evt_001",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_001",
                    "customer": "cus_100",
                    "subscription": "sub_100",
                    "client_reference_id": "tenant_alpha",
                    "metadata": {"tenant_id": "tenant_alpha", "plan_id": "fieldit_starter", "seat_count": "2"},
                }
            },
        }
    )
    assert code == 200
    assert res["subscription"]["status"] == "active"
    assert res["subscription"]["provisioned"] is True
    assert res["subscription"]["plan_id"] == "fieldit_starter"
    assert res["subscription"]["seat_count"] == 2

    # Replay of evt_001 MUST return idempotent HTTP 200 without mutating subscription state
    sub_before_replay = db.get_subscription("tenant_alpha")
    code_rep, res_rep = _send(
        {
            "id": "evt_001",
            "type": "checkout.session.completed",
            "data": {"object": {"customer": "cus_100", "metadata": {"tenant_id": "tenant_alpha"}}},
        }
    )
    assert code_rep == 200
    assert res_rep["ok"] is True
    assert res_rep["duplicate"] is True
    assert res_rep["handled"] is False
    assert res_rep["event_id"] == "evt_001"
    assert res_rep["first_seen_at"]
    assert db.get_subscription("tenant_alpha") == sub_before_replay

    # 2) customer.subscription.created
    code2, res2 = _send(
        {
            "id": "evt_002",
            "type": "customer.subscription.created",
            "data": {
                "object": {
                    "id": "sub_100",
                    "object": "subscription",
                    "customer": "cus_100",
                    "status": "active",
                    "current_period_start": int(now),
                    "current_period_end": int(now + 30 * 86400),
                    "items": {"data": [{"quantity": 2, "price": {"id": "price_fieldit_starter_monthly"}}]},
                    "metadata": {"tenant_id": "tenant_alpha"},
                }
            },
        }
    )
    assert code2 == 200
    assert res2["subscription"]["plan_id"] == "fieldit_starter"

    # 3) customer.subscription.updated (upgrade to Pro, 5 seats)
    code3, res3 = _send(
        {
            "id": "evt_003",
            "type": "customer.subscription.updated",
            "data": {
                "object": {
                    "id": "sub_100",
                    "object": "subscription",
                    "customer": "cus_100",
                    "status": "active",
                    "current_period_start": int(now),
                    "current_period_end": int(now + 30 * 86400),
                    "items": {"data": [{"quantity": 5, "price": {"id": "price_fieldit_pro_monthly"}}]},
                }
            },
        }
    )
    assert code3 == 200
    assert res3["subscription"]["plan_id"] == "fieldit_pro"
    assert res3["subscription"]["seat_count"] == 5

    # 4) invoice.payment_failed -> past_due with grace window
    code4, res4 = _send(
        {
            "id": "evt_004",
            "type": "invoice.payment_failed",
            "data": {
                "object": {
                    "id": "in_001",
                    "customer": "cus_100",
                    "subscription": "sub_100",
                    "failure_reason": "card_declined",
                }
            },
        }
    )
    assert code4 == 200
    assert res4["subscription"]["status"] == "past_due"
    assert res4["subscription"]["grace_until"] is not None
    assert "card_declined" in res4["subscription"]["last_payment_error"]

    # Within 48h grace window -> still entitled
    ent_grace = billing.check_entitlement("FieldIT", tenant_id="tenant_alpha", action="matter_create", now=now + 24 * 3600)
    assert ent_grace["allowed"] is True
    assert ent_grace["in_grace_period"] is True

    # Past 48h grace window -> denied with 402
    ent_expired = billing.check_entitlement("FieldIT", tenant_id="tenant_alpha", action="matter_create", now=now + 49 * 3600)
    assert ent_expired["allowed"] is False
    assert ent_expired["http_status"] == 402
    assert ent_expired["error"] == "payment_past_due"

    # 5) customer.subscription.deleted -> canceled (denied immediately)
    code5, res5 = _send(
        {
            "id": "evt_005",
            "type": "customer.subscription.deleted",
            "data": {
                "object": {
                    "id": "sub_100",
                    "object": "subscription",
                    "customer": "cus_100",
                    "status": "canceled",
                }
            },
        }
    )
    assert code5 == 200
    assert res5["subscription"]["status"] == "canceled"
    ent_canceled = billing.check_entitlement("FieldIT", tenant_id="tenant_alpha", action="matter_create", now=now)
    assert ent_canceled["allowed"] is False
    assert ent_canceled["http_status"] == 402


# ---------------------------------------------------------------------------
# 5. Transport Auth, Raw-Byte Webhook Route & Entitlement Middleware in app.py
# ---------------------------------------------------------------------------


def test_webhook_bypasses_transport_auth_but_fails_closed_on_signature(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    # Enable strict API token auth
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "tok_strict_secret")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_http_route_test")

    # /api/billing/status MUST require auth token
    ok_status, code_status, _ = flightdeck_app.check_request_auth({}, "/api/billing/status")
    assert ok_status is False
    assert code_status == 401

    # /api/billing/webhook allows transport access, then fails closed on missing signature
    ok_wh, _, _ = flightdeck_app.check_request_auth({}, "/api/billing/webhook")
    assert ok_wh is True

    raw = b'{\n  "id": "evt_raw_bytes_1",\n  "type": "checkout.session.completed",\n  "data": {"object": {"customer": "cus_raw", "subscription": "sub_raw", "metadata": {"tenant_id": "raw_tenant", "plan_id": "fieldit_starter"}}}\n}'
    h_bad = _CapturingHandler("/api/billing/webhook", {"Content-Length": str(len(raw))}, raw)
    h_bad.do_POST()
    assert h_bad.sent[0][0] == 401
    assert h_bad.sent[0][1]["error"] == "invalid_stripe_signature"

    # Valid signature computed over exact raw bytes (with whitespace/newlines preserved) succeeds
    sig = billing.build_stripe_signature_header(raw, "whsec_http_route_test")
    h_good = _CapturingHandler(
        "/api/billing/webhook",
        {"Content-Length": str(len(raw)), "Stripe-Signature": sig},
        raw,
    )
    h_good.do_POST()
    assert h_good.sent[0][0] == 200
    assert h_good.sent[0][1]["ok"] is True
    assert db.get_subscription("raw_tenant")["provisioned"] is True


def test_entitlement_gates_quotas_offline_grace_and_internal_bypass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("BILLING_OFFLINE_GRACE_HOURS", "72")

    # Ensure zero Stripe network calls occur on pipeline hot paths
    def _forbid_network(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("Stripe network call forbidden on Stage 00-05 pipeline hot paths!")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)

    def _post_json(path: str, payload: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> Tuple[int, Any]:
        raw = json.dumps(payload).encode("utf-8")
        hdrs = {"Content-Length": str(len(raw)), "Content-Type": "application/json"}
        if "tenant_id" not in payload and (not headers or "X-Tenant-Id" not in headers):
            hdrs["X-Tenant-Id"] = "internal"
        if headers:
            hdrs.update(headers)
        h = _CapturingHandler(path, hdrs, raw)
        h.do_POST()
        return h.sent[-1]

    # 1) Internal avenues ALWAYS succeed without any subscription record
    for idx, ent in enumerate(("SpatialOps", "SLCreations", "Defiant Fungi"), start=1):
        code, body = _post_json(
            "/api/matters",
            {"matter_id": f"MAT-20261226-10{idx}", "entity": ent, "intake_summary": "Internal build"},
        )
        assert code == 201, f"Internal avenue {ent} should bypass billing gates"
        assert body["entity"] == ent

    # 2) FieldIT without subscription -> HTTP 402
    code_unsub, body_unsub = _post_json(
        "/api/matters",
        {"matter_id": "MAT-20261226-201", "entity": "FieldIT-WhiteLabel", "tenant_id": "t_fieldit"},
    )
    assert code_unsub == 402
    assert body_unsub["error"] == "subscription_required"

    # 3) Active FieldIT subscription -> succeeds and records usage_events locally (zero network)
    future_end = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.upsert_subscription(
        "t_fieldit",
        "fieldit_starter",
        stripe_customer_id="cus_f1",
        stripe_subscription_id="sub_f1",
        status="active",
        seat_count=2,
        active_seats=1,
        current_period_end=future_end,
        provisioned=True,
    )
    code_ok, body_ok = _post_json(
        "/api/matters",
        {"matter_id": "MAT-20261226-201", "entity": "FieldIT-WhiteLabel", "tenant_id": "t_fieldit"},
    )
    assert code_ok == 201
    assert body_ok["matter_id"] == "MAT-20261226-201"
    usage = db.get_monthly_usage("t_fieldit")
    assert usage["matters_used"] == 1

    # 4) Offline grace period: period ended 12h ago (within 72h grace) -> still allowed offline
    past_12h = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.upsert_subscription("t_fieldit", "fieldit_starter", status="active", current_period_end=past_12h)
    code_grace, _ = _post_json(
        "/api/matters",
        {"matter_id": "MAT-20261226-202", "entity": "FieldIT", "tenant_id": "t_fieldit"},
    )
    assert code_grace == 201
    assert db.get_monthly_usage("t_fieldit")["matters_used"] == 2

    # 5) Seat limit exceeded -> HTTP 403
    db.upsert_subscription(
        "t_fieldit",
        "fieldit_starter",
        status="active",
        seat_count=2,
        active_seats=3,
        current_period_end=future_end,
    )
    code_seat, body_seat = _post_json(
        "/api/matters",
        {"matter_id": "MAT-20261226-203", "entity": "FieldIT", "tenant_id": "t_fieldit"},
    )
    assert code_seat == 403
    assert body_seat["error"] == "seat_limit_exceeded"

    # 6) Monthly matter quota exceeded -> HTTP 402
    db.upsert_subscription("t_fieldit", "fieldit_starter", active_seats=1)
    # Starter quota is 15; we already used 2 -> record 13 more
    for _ in range(13):
        db.record_usage_event("t_fieldit", "matter_create")
    code_mq, body_mq = _post_json(
        "/api/matters",
        {"matter_id": "MAT-20261226-204", "entity": "FieldIT", "tenant_id": "t_fieldit"},
    )
    assert code_mq == 402
    assert body_mq["error"] == "monthly_matter_quota_exceeded"

    # 7) Monthly compile quota exceeded -> HTTP 402
    for _ in range(40):
        db.record_usage_event("t_fieldit", "typst_compile")
    code_cq, body_cq = _post_json(
        "/api/stage02c/compile",
        {"matter_id": "MAT-20261226-201", "tenant_id": "t_fieldit"},
    )
    assert code_cq == 402
    assert body_cq["error"] == "monthly_compile_quota_exceeded"


# ---------------------------------------------------------------------------
# 6. Playwright E2E: FieldIT Onboarding, Checkout, Quota Display & Portal
# ---------------------------------------------------------------------------


def test_fieldit_onboarding_checkout_status_and_portal_e2e(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    playwright_sync = pytest.importorskip("playwright.sync_api")
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_e2e_mock")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_e2e_mock")
    monkeypatch.setenv("STRIPE_PRICE_FIELDIT_PRO", "price_1E2eProMonthly")

    def _mock_stripe_urlopen(req: urllib.request.Request, timeout: float = 15.0) -> _MockHTTPResponse:
        if req.full_url.endswith("/v1/checkout/sessions"):
            return _MockHTTPResponse({"id": "cs_e2e_001", "url": "https://checkout.stripe.test/session/cs_e2e_001"})
        if req.full_url.endswith("/v1/billing_portal/sessions"):
            return _MockHTTPResponse({"id": "bps_e2e_001", "url": "https://billing.stripe.test/portal/bps_e2e_001"})
        raise AssertionError(f"Unexpected external URL: {req.full_url}")

    monkeypatch.setattr(urllib.request, "urlopen", _mock_stripe_urlopen)

    class _E2EHandler(flightdeck_app.FlightDeckAPIHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path.startswith("/api/"):
                super().do_GET()
                return
            rel = parsed.path.lstrip("/") or "index.html"
            candidate = (DASHBOARD_DIR / rel).resolve()
            if candidate.is_dir():
                candidate = candidate / "code.html"
            if not str(candidate).startswith(str(DASHBOARD_DIR.resolve())) or not candidate.is_file():
                self.send_response(404)
                self.end_headers()
                return
            ctype, _ = mimetypes.guess_type(str(candidate))
            body = candidate.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _E2EHandler)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            page = context.new_page()

            # Intercept external Stripe redirect navigations so we verify target URLs locally
            intercepted_urls: List[str] = []

            def _intercept_stripe(route: Any) -> None:
                intercepted_urls.append(route.request.url)
                route.fulfill(status=200, content_type="text/html", body="<html><body>Stripe Mock Page</body></html>")

            page.route("https://checkout.stripe.test/**", _intercept_stripe)
            page.route("https://billing.stripe.test/**", _intercept_stripe)

            # 1) Unsubscribed Launchpad: open Setup & Billing modal -> FieldIT Billing tab shows 3 plans and SUBSCRIPTION REQUIRED
            page.goto(f"{base_url}/", wait_until="networkidle")
            page.locator("#btn-open-onboarding-modal").click()
            page.wait_for_selector("#onboarding-billing-modal:not([hidden])")
            page.locator("#tab-fieldit-billing").click()
            page.wait_for_selector("#billing-plans-grid .fd-billing-plan-card")
            assert page.locator("#billing-plans-grid .fd-billing-plan-card").count() == 3
            assert "SUBSCRIPTION REQUIRED" in (page.locator("#billing-status-pill").text_content() or "")
            assert page.locator("#billing-portal-btn").is_hidden()

            # Click Subscribe on FieldIT Pro -> initiates POST /api/billing/checkout and redirects
            page.locator('button[data-checkout-plan="fieldit_pro"]').click()
            page.wait_for_url("https://checkout.stripe.test/**")
            assert any("cs_e2e_001" in u for u in intercepted_urls)

            # 2) Simulate verified Stripe webhook provisioning the tenant workspace
            evt_raw = json.dumps(
                {
                    "id": "evt_e2e_checkout_1",
                    "type": "checkout.session.completed",
                    "data": {
                        "object": {
                            "id": "cs_e2e_001",
                            "customer": "cus_e2e_999",
                            "subscription": "sub_e2e_999",
                            "client_reference_id": "internal",
                            "metadata": {"tenant_id": "internal", "plan_id": "fieldit_pro", "seat_count": "4"},
                        }
                    },
                }
            ).encode("utf-8")
            sig = billing.build_stripe_signature_header(evt_raw, "whsec_e2e_mock")
            code_wh, _ = billing.handle_webhook(evt_raw, sig)
            assert code_wh == 200
            db.record_usage_event("internal", "matter_create", matter_id="MAT-20261226-301")
            db.record_usage_event("internal", "typst_compile", matter_id="MAT-20261226-301")

            # 3) Return to Launchpad -> displays active plan, quotas, and Manage Billing Portal button
            page.goto(f"{base_url}/?checkout=success&plan=fieldit_pro", wait_until="networkidle")
            page.wait_for_selector("#billing-quota-grid:not([hidden])")
            assert "ACTIVE" in (page.locator("#billing-status-pill").text_content() or "")
            assert "FieldIT Pro" in (page.locator("#billing-plan-name").text_content() or "")
            assert page.locator("#billing-quota-seats").text_content() == "1 / 4"
            assert page.locator("#billing-quota-matters").text_content() == "1 / 100"
            assert page.locator("#billing-quota-compiles").text_content() == "1 / 300"
            assert page.locator("#billing-portal-btn").is_visible()

            # 4) Click Manage Billing Portal -> initiates POST /api/billing/portal and redirects
            page.locator("#billing-portal-btn").click()
            page.wait_for_url("https://billing.stripe.test/**")
            assert any("bps_e2e_001" in u for u in intercepted_urls)

            browser.close()
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 7. Active-Sub Guard, Portal Deep-Link, Multi-Seat & Invoice Recovery
# ---------------------------------------------------------------------------


def test_checkout_blocked_with_409_for_active_and_trialing_subscribers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_guard")
    monkeypatch.setenv("STRIPE_API_BASE", "https://api.stripe.test")
    monkeypatch.setenv("STRIPE_PRICE_FIELDIT_PRO", "price_1GuardProMonthly")

    stripe_calls: List[str] = []

    def _mock_urlopen(req: urllib.request.Request, timeout: float = 15.0) -> _MockHTTPResponse:
        stripe_calls.append(req.full_url)
        return _MockHTTPResponse({"id": "cs_resub_1", "url": "https://checkout.stripe.com/c/pay/cs_resub_1"})

    monkeypatch.setattr(urllib.request, "urlopen", _mock_urlopen)

    for status in ("active", "trialing"):
        tid = f"tenant_{status}"
        db.upsert_subscription(
            tid,
            "fieldit_starter",
            stripe_customer_id=f"cus_{status}",
            stripe_subscription_id=f"sub_{status}",
            status=status,
            provisioned=True,
        )
        code, res = billing.create_checkout_session(
            tenant_id=tid,
            plan_id="fieldit_pro",
            success_url="https://flightdeck.example.com/?checkout=success",
            cancel_url="https://flightdeck.example.com/?checkout=canceled",
            seats=3,
        )
        assert code == 409
        assert res["ok"] is False
        assert res["error"] == "active_subscription_exists"
        assert res["portal_endpoint"] == "/api/billing/portal"
        assert stripe_calls == []

    # Also verify via HTTP route POST /api/billing/checkout
    raw = json.dumps(
        {
            "tenant_id": "tenant_active",
            "plan_id": "fieldit_pro",
            "seats": 3,
            "success_url": "https://flightdeck.example.com/?checkout=success",
            "cancel_url": "https://flightdeck.example.com/?checkout=canceled",
        }
    ).encode("utf-8")
    h = _CapturingHandler("/api/billing/checkout", {"Content-Length": str(len(raw)), "Content-Type": "application/json"}, raw)
    h.do_POST()
    assert h.sent[-1][0] == 409
    assert h.sent[-1][1]["error"] == "active_subscription_exists"
    assert stripe_calls == []

    # Canceled subscriber IS allowed to start a fresh Checkout session
    db.upsert_subscription(
        "tenant_canceled",
        "fieldit_starter",
        stripe_customer_id="cus_canceled",
        stripe_subscription_id="sub_old_canceled",
        status="canceled",
    )
    code_ok, res_ok = billing.create_checkout_session(
        tenant_id="tenant_canceled",
        plan_id="fieldit_pro",
        success_url="https://flightdeck.example.com/?checkout=success",
        cancel_url="https://flightdeck.example.com/?checkout=canceled",
        seats=5,
    )
    assert code_ok == 200
    assert res_ok["seats"] == 5
    assert len(stripe_calls) == 1


def test_portal_session_supports_subscription_update_deep_link(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_portal_dl")
    monkeypatch.setenv("STRIPE_API_BASE", "https://api.stripe.test")

    captured_forms: List[Dict[str, List[str]]] = []

    def _mock_urlopen(req: urllib.request.Request, timeout: float = 15.0) -> _MockHTTPResponse:
        captured_forms.append(urllib.parse.parse_qs((req.data or b"").decode("utf-8")))
        return _MockHTTPResponse({"id": "bps_dl_1", "url": "https://billing.stripe.com/p/session/bps_dl_1"})

    monkeypatch.setattr(urllib.request, "urlopen", _mock_urlopen)

    db.upsert_subscription(
        "tenant_dl",
        "fieldit_starter",
        stripe_customer_id="cus_dl_1",
        stripe_subscription_id="sub_dl_1",
        status="active",
        provisioned=True,
    )
    code, res = billing.create_portal_session(
        tenant_id="tenant_dl",
        return_url="https://flightdeck.example.com/",
        flow_type="subscription_update",
    )
    assert code == 200
    assert res["ok"] is True
    assert captured_forms[-1]["customer"] == ["cus_dl_1"]
    assert captured_forms[-1]["flow_data[type]"] == ["subscription_update"]
    assert captured_forms[-1]["flow_data[subscription_update][subscription]"] == ["sub_dl_1"]

    # Also verify via POST /api/billing/portal route
    raw = json.dumps(
        {
            "tenant_id": "tenant_dl",
            "return_url": "https://flightdeck.example.com/",
            "flow_type": "subscription_update",
        }
    ).encode("utf-8")
    h = _CapturingHandler("/api/billing/portal", {"Content-Length": str(len(raw)), "Content-Type": "application/json"}, raw)
    h.do_POST()
    assert h.sent[-1][0] == 200
    assert captured_forms[-1]["flow_data[type]"] == ["subscription_update"]
    assert captured_forms[-1]["flow_data[subscription_update][subscription]"] == ["sub_dl_1"]


def test_webhook_invoice_paid_and_payment_succeeded_restore_past_due_tenant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    secret = "whsec_invoice_recovery_test"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)
    now = 1_766_600_000.0
    next_period_end = int(now + 30 * 86400)

    for idx, event_type in enumerate(("invoice.paid", "invoice.payment_succeeded"), start=1):
        tid = f"tenant_recover_{idx}"
        db.upsert_subscription(
            tid,
            "fieldit_pro",
            stripe_customer_id=f"cus_rec_{idx}",
            stripe_subscription_id=f"sub_rec_{idx}",
            status="past_due",
            seat_count=5,
            grace_until="2026-12-25T00:00:00Z",
            last_payment_error="Your card was declined.",
            provisioned=True,
        )
        evt = {
            "id": f"evt_rec_{idx}",
            "type": event_type,
            "data": {
                "object": {
                    "id": f"in_rec_{idx}",
                    "customer": f"cus_rec_{idx}",
                    "subscription": f"sub_rec_{idx}",
                    "lines": {"data": [{"period": {"end": next_period_end}}]},
                }
            },
        }
        raw = json.dumps(evt, separators=(",", ":")).encode("utf-8")
        sig = billing.build_stripe_signature_header(raw, secret, timestamp=int(now))
        code, res = billing.handle_webhook(raw, sig, now=now)
        assert code == 200
        assert res["ok"] is True
        assert res["handled"] is True
        sub = res["subscription"]
        assert sub["status"] == "active"
        assert not sub["grace_until"]
        assert sub["last_payment_error"] == ""
        assert sub["provisioned"] is True
        assert sub["current_period_end"] == billing._iso_from_unix(next_period_end)
        ent = billing.check_entitlement("FieldIT", tenant_id=tid, action="matter_create", now=now)
        assert ent["allowed"] is True
        assert ent["in_grace_period"] is False


def test_multi_seat_checkout_allows_purchased_seats_without_403(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    secret = "whsec_multiseat_test"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)
    now = 1_766_700_000.0

    evt = {
        "id": "evt_multiseat_5",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_multiseat_5",
                "customer": "cus_ms_5",
                "subscription": "sub_ms_5",
                "client_reference_id": "tenant_crew5",
                "metadata": {"tenant_id": "tenant_crew5", "plan_id": "fieldit_pro", "seat_count": "5"},
            }
        },
    }
    raw = json.dumps(evt, separators=(",", ":")).encode("utf-8")
    sig = billing.build_stripe_signature_header(raw, secret, timestamp=int(now))
    code, res = billing.handle_webhook(raw, sig, now=now)
    assert code == 200
    assert res["subscription"]["seat_count"] == 5

    for active_count in (2, 3, 4, 5):
        db.upsert_subscription("tenant_crew5", active_seats=active_count)
        ent = billing.check_entitlement("FieldIT", tenant_id="tenant_crew5", action="matter_create", now=now)
        assert ent["allowed"] is True, f"Expected {active_count} active seats to be allowed"

    db.upsert_subscription("tenant_crew5", active_seats=6)
    ent_over = billing.check_entitlement("FieldIT", tenant_id="tenant_crew5", action="matter_create", now=now)
    assert ent_over["allowed"] is False
    assert ent_over["http_status"] == 403
    assert ent_over["error"] == "seat_limit_exceeded"
    assert ent_over["seat_limit"] == 5


# ---------------------------------------------------------------------------
# 8. PostgreSQL Routing, Atomic Webhook Transactions & Usage Tenant Isolation
# ---------------------------------------------------------------------------


class _FakePostgresConn:
    """SQLite-backed shim that enforces PostgreSQL %s placeholders and real transaction rollback."""

    def __init__(self, sqlite_conn: sqlite3.Connection, executed_sql: List[str]) -> None:
        self._conn = sqlite_conn
        self._executed_sql = executed_sql

    def execute(self, sql: str, params: Tuple[Any, ...] = ()) -> sqlite3.Cursor:
        assert "?" not in sql, f"PostgreSQL query must use %s placeholders, not ?: {sql}"
        self._executed_sql.append(sql)
        if "resolve_subscription_by_stripe(" in sql:
            sub_id, cust_id = params
            return self._conn.execute(
                """
                SELECT * FROM subscriptions
                WHERE (? <> '' AND stripe_subscription_id = ?)
                   OR (? <> '' AND stripe_customer_id = ?)
                ORDER BY CASE WHEN ? <> '' AND stripe_subscription_id = ? THEN 0 ELSE 1 END
                LIMIT 1
                """,
                (sub_id, sub_id, cust_id, cust_id, sub_id, sub_id),
            )
        translated = sql.replace("%s", "?")
        return self._conn.execute(translated, params)


def _setup_fake_postgres_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Tuple[Path, List[Optional[str]], List[str]]:
    """Initialize a temp DB and route all db calls through a strict fake pg_transaction."""
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    pg_db_path = data_dir / "flightdeck.db"
    recorded_tenants: List[Optional[str]] = []
    executed_sql: List[str] = []

    from contextlib import contextmanager

    @contextmanager
    def _fake_pg_transaction(tenant_id: Optional[str] = None, *, dsn: Optional[str] = None) -> Any:
        recorded_tenants.append(tenant_id)
        conn = sqlite3.connect(pg_db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON;")
            yield _FakePostgresConn(conn, executed_sql)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _forbid_sqlite_get_conn() -> Any:
        raise AssertionError("SQLite get_conn() must not be called when PostgreSQL is enabled!")

    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(db, "pg_transaction", _fake_pg_transaction)
    monkeypatch.setattr(db, "get_conn", _forbid_sqlite_get_conn)
    monkeypatch.setattr(db, "get_write_conn", _forbid_sqlite_get_conn)
    return pg_db_path, recorded_tenants, executed_sql


def test_postgres_routing_and_explicit_tenant_binding_for_billing_helpers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, recorded_tenants, executed_sql = _setup_fake_postgres_mode(monkeypatch, tmp_path)
    secret = "whsec_pg_routing_test"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)
    now = 1_766_800_000.0

    # Direct upsert_subscription + get_subscription + find_subscription_by_stripe
    sub = db.upsert_subscription(
        "tenant_pg_a",
        "fieldit_starter",
        stripe_customer_id="cus_pg_a",
        stripe_subscription_id="sub_pg_a",
        status="active",
        seat_count=3,
        provisioned=True,
    )
    assert sub["tenant_id"] == "tenant_pg_a"
    assert recorded_tenants[-1] == "tenant_pg_a"

    fetched = db.get_subscription("tenant_pg_a")
    assert fetched is not None
    assert fetched["stripe_subscription_id"] == "sub_pg_a"
    assert recorded_tenants[-1] == "tenant_pg_a"

    found_by_sub = db.find_subscription_by_stripe(stripe_subscription_id="sub_pg_a")
    assert found_by_sub is not None
    assert found_by_sub["tenant_id"] == "tenant_pg_a"

    found_by_cust = db.find_subscription_by_stripe(stripe_customer_id="cus_pg_a")
    assert found_by_cust is not None
    assert found_by_cust["tenant_id"] == "tenant_pg_a"

    # Webhook events persist in PostgreSQL mode and are visible to get_subscription()
    def _send(event: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        raw = json.dumps(event, separators=(",", ":")).encode("utf-8")
        sig = billing.build_stripe_signature_header(raw, secret, timestamp=int(now))
        return billing.handle_webhook(raw, sig, now=now)

    # checkout.session.completed
    code1, res1 = _send(
        {
            "id": "evt_pg_1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_pg_1",
                    "customer": "cus_pg_b",
                    "subscription": "sub_pg_b",
                    "metadata": {"tenant_id": "tenant_pg_b", "plan_id": "fieldit_pro", "seat_count": "4"},
                }
            },
        }
    )
    assert code1 == 200
    assert res1["subscription"]["tenant_id"] == "tenant_pg_b"
    assert recorded_tenants[-1] == "tenant_pg_b"
    assert db.get_subscription("tenant_pg_b")["plan_id"] == "fieldit_pro"

    # customer.subscription.updated (resolves tenant via PostgreSQL find_subscription_by_stripe)
    code2, res2 = _send(
        {
            "id": "evt_pg_2",
            "type": "customer.subscription.updated",
            "data": {
                "object": {
                    "id": "sub_pg_b",
                    "object": "subscription",
                    "customer": "cus_pg_b",
                    "status": "active",
                    "items": {"data": [{"quantity": 6, "price": {"id": "price_fieldit_enterprise_monthly"}}]},
                }
            },
        }
    )
    assert code2 == 200
    assert res2["tenant_id"] == "tenant_pg_b"
    assert db.get_subscription("tenant_pg_b")["seat_count"] == 6

    # invoice.payment_failed -> past_due
    code3, res3 = _send(
        {
            "id": "evt_pg_3",
            "type": "invoice.payment_failed",
            "data": {
                "object": {
                    "id": "in_pg_3",
                    "customer": "cus_pg_b",
                    "subscription": "sub_pg_b",
                    "failure_reason": "insufficient_funds",
                }
            },
        }
    )
    assert code3 == 200
    assert db.get_subscription("tenant_pg_b")["status"] == "past_due"

    # invoice.paid -> active
    code4, res4 = _send(
        {
            "id": "evt_pg_4",
            "type": "invoice.paid",
            "data": {
                "object": {
                    "id": "in_pg_4",
                    "customer": "cus_pg_b",
                    "subscription": "sub_pg_b",
                    "period_end": int(now + 30 * 86400),
                }
            },
        }
    )
    assert code4 == 200
    assert db.get_subscription("tenant_pg_b")["status"] == "active"

    # customer.subscription.deleted -> canceled
    code5, res5 = _send(
        {
            "id": "evt_pg_5",
            "type": "customer.subscription.deleted",
            "data": {
                "object": {
                    "id": "sub_pg_b",
                    "object": "subscription",
                    "customer": "cus_pg_b",
                    "status": "canceled",
                }
            },
        }
    )
    assert code5 == 200
    assert db.get_subscription("tenant_pg_b")["status"] == "canceled"

    # Other billing helpers also pass explicit target tid into pg_transaction(tid)
    db.apply_billing_sync_event(
        event_id="sync_pg_1",
        tenant_id="tenant_pg_sync",
        event_type="billing.sync",
        payload_sha256="abc123",
        subscription_data={"plan_code": "pro", "status": "active"},
    )
    assert recorded_tenants[-1] == "tenant_pg_sync"

    db.record_usage_event("tenant_pg_usage", "typst_compile", matter_id="MAT-20261226-901")
    assert recorded_tenants[-1] == "tenant_pg_usage"

    db.get_usage_summary("tenant_pg_usage")
    assert recorded_tenants[-1] == "tenant_pg_usage"

    db.get_monthly_usage("tenant_pg_usage")
    assert recorded_tenants[-1] == "tenant_pg_usage"

    db.record_stripe_webhook_event("evt_pg_direct", "ping", "tenant_pg_evt", "deadbeef")
    assert recorded_tenants[-1] == "tenant_pg_evt"

    assert any("%s" in sql for sql in executed_sql)


def test_webhook_atomic_rollback_on_write_failure_allows_retry_and_rejects_replay_after_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    real_upsert_in_conn = db._upsert_subscription_in_conn
    for mode in ("sqlite", "postgres"):
        mode_dir = tmp_path / mode
        if mode == "sqlite":
            _init_temp_db(monkeypatch, mode_dir)
            db_path = mode_dir / "data" / "flightdeck.db"
        else:
            db_path, _, _ = _setup_fake_postgres_mode(monkeypatch, mode_dir)

        secret = f"whsec_atomic_{mode}"
        monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)
        now = 1_766_900_000.0
        event = {
            "id": f"evt_atomic_{mode}_1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_atomic_1",
                    "customer": "cus_atomic_1",
                    "subscription": "sub_atomic_1",
                    "metadata": {"tenant_id": f"tenant_atomic_{mode}", "plan_id": "fieldit_pro", "seat_count": "3"},
                }
            },
        }
        raw = json.dumps(event, separators=(",", ":")).encode("utf-8")
        sig = billing.build_stripe_signature_header(raw, secret, timestamp=int(now))

        fail_once = {"triggered": False}

        def _flaky_upsert_in_conn(
            *args: Any,
            _fail_once: Dict[str, bool] = fail_once,
            **kwargs: Any,
        ) -> Dict[str, Any]:
            if not _fail_once["triggered"]:
                _fail_once["triggered"] = True
                raise RuntimeError("simulated_transient_db_failure")
            return real_upsert_in_conn(*args, **kwargs)

        monkeypatch.setattr(db, "_upsert_subscription_in_conn", _flaky_upsert_in_conn)

        # First delivery fails during subscription write -> HTTP 500 and full rollback
        code_fail, res_fail = billing.handle_webhook(raw, sig, now=now)
        assert code_fail == 500
        assert res_fail["ok"] is False
        assert res_fail["error"] == "webhook_persistence_failed"

        # Verify NO row persisted in stripe_webhook_events or subscriptions
        with sqlite3.connect(db_path) as check_conn:
            ev_count = check_conn.execute(
                "SELECT COUNT(*) FROM stripe_webhook_events WHERE event_id = ?",
                (event["id"],),
            ).fetchone()[0]
            sub_count = check_conn.execute(
                "SELECT COUNT(*) FROM subscriptions WHERE tenant_id = ?",
                (f"tenant_atomic_{mode}",),
            ).fetchone()[0]
        assert ev_count == 0
        assert sub_count == 0

        # Stripe retries the exact same signed payload -> succeeds with HTTP 200
        code_retry, res_retry = billing.handle_webhook(raw, sig, now=now)
        assert code_retry == 200
        assert res_retry["ok"] is True
        assert res_retry["subscription"]["status"] == "active"
        assert res_retry["subscription"]["plan_id"] == "fieldit_pro"

        # Re-sending the already-committed event -> idempotent HTTP 200 duplicate
        sub_after_commit = db.get_subscription(f"tenant_atomic_{mode}")
        code_replay, res_replay = billing.handle_webhook(raw, sig, now=now)
        assert code_replay == 200
        assert res_replay["ok"] is True
        assert res_replay["duplicate"] is True
        assert res_replay["handled"] is False
        assert res_replay["event_id"] == event["id"]
        assert res_replay["first_seen_at"]
        assert db.get_subscription(f"tenant_atomic_{mode}") == sub_after_commit


def test_get_usage_summary_isolates_active_fieldit_matters_by_tenant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    db_path = data_dir / "flightdeck.db"
    now_iso = db.utc_now()

    # Seed active FieldIT matters for two distinct tenants (plus one archived matter for tenant_a)
    with sqlite3.connect(db_path) as conn:
        conn.executemany(
            """
            INSERT INTO matters (matter_id, tenant_id, entity, archived, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                ("MAT-20261226-701", "tenant_a", "FieldIT", 0, now_iso, now_iso),
                ("MAT-20261226-702", "tenant_a", "FieldIT-WhiteLabel", 0, now_iso, now_iso),
                ("MAT-20261226-703", "tenant_a", "FieldIT", 1, now_iso, now_iso),
                ("MAT-20261226-704", "tenant_b", "FieldIT", 0, now_iso, now_iso),
                ("MAT-20261226-705", "tenant_b", "it_whitelabel", 0, now_iso, now_iso),
                ("MAT-20261226-706", "tenant_b", "IT Field Services", 0, now_iso, now_iso),
            ],
        )
        conn.commit()

    # SQLite mode: tenant_a sees 2 active FieldIT matters, tenant_b sees 3
    summary_a_sqlite = db.get_usage_summary("tenant_a")
    summary_b_sqlite = db.get_usage_summary("tenant_b")
    assert summary_a_sqlite["active_fieldit_matters"] == 2
    assert summary_b_sqlite["active_fieldit_matters"] == 3

    # PostgreSQL mode: same isolation + explicit pg_transaction(tid) binding
    recorded_tenants: List[Optional[str]] = []
    executed_sql: List[str] = []
    from contextlib import contextmanager

    @contextmanager
    def _fake_pg_transaction(tenant_id: Optional[str] = None, *, dsn: Optional[str] = None) -> Any:
        recorded_tenants.append(tenant_id)
        conn = sqlite3.connect(db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield _FakePostgresConn(conn, executed_sql)
            conn.commit()
        finally:
            conn.close()

    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(db, "pg_transaction", _fake_pg_transaction)

    summary_a_pg = db.get_usage_summary("tenant_a")
    summary_b_pg = db.get_usage_summary("tenant_b")
    assert summary_a_pg["active_fieldit_matters"] == 2
    assert summary_b_pg["active_fieldit_matters"] == 3
    assert recorded_tenants == ["tenant_a", "tenant_b"]
    assert any("FROM matters" in sql and "tenant_id = %s" in sql for sql in executed_sql)


# ---------------------------------------------------------------------------
# 9. n8n Billing Proxy Tenant Ownership Enforcement (CWE-639 Regression)
# ---------------------------------------------------------------------------


def test_n8n_billing_proxy_enforces_tenant_ownership_and_customer_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "")
    monkeypatch.setenv("FLIGHTDECK_BILLING_HMAC_SECRET", "billing-hmac-test-secret")
    monkeypatch.setenv("N8N_INTERNAL_SERVICE_TOKEN", "n8n-internal-billing-proxy-token")
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "admin-token-secret")

    captured_n8n_requests: List[Tuple[Dict[str, str], Dict[str, Any]]] = []

    class _N8nCaptureHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            payload = json.loads(raw.decode("utf-8"))
            captured_n8n_requests.append((hdrs, payload))
            resp = json.dumps(
                {
                    "url": f"https://billing.n8n.test/{payload.get('action')}/{payload.get('tenant_id')}",
                    "session_id": f"n8n_{payload.get('action')}_{len(captured_n8n_requests)}",
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    class _QuietAPIHandler(flightdeck_app.FlightDeckAPIHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

    n8n_server = ThreadingHTTPServer(("127.0.0.1", 0), _N8nCaptureHandler)
    n8n_port = n8n_server.server_address[1]
    n8n_thread = threading.Thread(target=n8n_server.serve_forever, daemon=True)
    n8n_thread.start()

    monkeypatch.setenv("N8N_BILLING_CHECKOUT_PORTAL_URL", f"http://127.0.0.1:{n8n_port}/webhook/billing")

    api_server = ThreadingHTTPServer(("127.0.0.1", 0), _QuietAPIHandler)
    api_port = api_server.server_address[1]
    api_base = f"http://127.0.0.1:{api_port}"
    api_thread = threading.Thread(target=api_server.serve_forever, daemon=True)
    api_thread.start()

    # Seed tenant-a admin API key and tenant-b active subscription with victim customer ID
    tenant_a_key = db.create_tenant_api_key("tenant-a", role="tenant_admin", label="tenant-a-admin")["api_key"]
    db.upsert_subscription(
        "tenant-b",
        "fieldit_pro",
        stripe_customer_id="cus_victim_tenant_b_marker",
        stripe_subscription_id="sub_victim_tenant_b",
        status="active",
        provisioned=True,
    )

    def _post_json(
        path: str,
        payload: Dict[str, Any],
        *,
        token: str,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        raw = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        }
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(f"{api_base}{path}", data=raw, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    try:
        # 1) Cross-tenant body tenant_id must fail closed with 403 and dispatch zero n8n calls
        portal_status, portal_body = _post_json(
            "/api/billing/portal",
            {"tenant_id": "tenant-b"},
            token=tenant_a_key,
        )
        checkout_status, checkout_body = _post_json(
            "/api/billing/checkout",
            {"tenant_id": "tenant-b", "plan_code": "starter"},
            token=tenant_a_key,
        )
        assert portal_status == 403
        assert portal_body["error"] == "FORBIDDEN_TENANT_SCOPE"
        assert checkout_status == 403
        assert checkout_body["error"] == "FORBIDDEN_TENANT_SCOPE"
        assert len(captured_n8n_requests) == 0

        # 2) Cross-tenant X-Tenant-Id header must also fail closed with 403 (even if body matches tenant-a)
        hdr_portal_status, hdr_portal_body = _post_json(
            "/api/billing/portal",
            {},
            token=tenant_a_key,
            extra_headers={"X-Tenant-Id": "tenant-b"},
        )
        hdr_checkout_status, hdr_checkout_body = _post_json(
            "/api/billing/checkout",
            {"tenant_id": "tenant-a", "plan_code": "starter"},
            token=tenant_a_key,
            extra_headers={"X-Tenant-Id": "tenant-b"},
        )
        assert hdr_portal_status == 403
        assert hdr_portal_body["error"] == "FORBIDDEN_TENANT_SCOPE"
        assert hdr_checkout_status == 403
        assert hdr_checkout_body["error"] == "FORBIDDEN_TENANT_SCOPE"
        assert len(captured_n8n_requests) == 0

        # 3) Non-admin cannot inject another tenant's stripe_customer_id; omitted tenant_id defaults to principal.tenant_id
        inject_portal_status, inject_portal_body = _post_json(
            "/api/billing/portal",
            {"stripe_customer_id": "cus_victim_tenant_b_marker"},
            token=tenant_a_key,
        )
        assert inject_portal_status == 400
        assert inject_portal_body["error"] == "missing_stripe_customer_id"
        assert len(captured_n8n_requests) == 0

        own_checkout_status, own_checkout_body = _post_json(
            "/api/billing/checkout",
            {"plan_code": "starter", "stripe_customer_id": "cus_victim_tenant_b_marker"},
            token=tenant_a_key,
        )
        assert own_checkout_status == 200
        assert own_checkout_body["ok"] is True
        assert own_checkout_body["tenant_id"] == "tenant-a"
        assert len(captured_n8n_requests) == 1
        n8n_hdrs, n8n_payload = captured_n8n_requests[-1]
        assert n8n_payload["tenant_id"] == "tenant-a"
        assert n8n_payload["stripe_customer_id"] == ""
        assert n8n_hdrs.get("x-billing-signature")

        # 4) Once tenant-a has its own subscription, portal and checkout use tenant-a's customer ID and ignore injected ID
        db.upsert_subscription(
            "tenant-a",
            "fieldit_starter",
            stripe_customer_id="cus_tenant_a_own",
            stripe_subscription_id="sub_tenant_a_own",
            status="active",
            provisioned=True,
        )
        own_portal_status, own_portal_body = _post_json(
            "/api/billing/portal",
            {"tenant_id": "tenant-a", "stripe_customer_id": "cus_victim_tenant_b_marker"},
            token=tenant_a_key,
        )
        assert own_portal_status == 200
        assert own_portal_body["ok"] is True
        assert own_portal_body["tenant_id"] == "tenant-a"
        assert captured_n8n_requests[-1][1]["tenant_id"] == "tenant-a"
        assert captured_n8n_requests[-1][1]["stripe_customer_id"] == "cus_tenant_a_own"

        # 5) internal_admin retains cross-tenant n8n billing access and explicit stripe_customer_id override
        admin_portal_status, admin_portal_body = _post_json(
            "/api/billing/portal",
            {"tenant_id": "tenant-b"},
            token="admin-token-secret",
        )
        assert admin_portal_status == 200
        assert admin_portal_body["tenant_id"] == "tenant-b"
        assert captured_n8n_requests[-1][1]["tenant_id"] == "tenant-b"
        assert captured_n8n_requests[-1][1]["stripe_customer_id"] == "cus_victim_tenant_b_marker"

        admin_override_status, admin_override_body = _post_json(
            "/api/billing/portal",
            {"tenant_id": "tenant-b", "stripe_customer_id": "cus_admin_override"},
            token="admin-token-secret",
        )
        assert admin_override_status == 200
        assert admin_override_body["tenant_id"] == "tenant-b"
        assert captured_n8n_requests[-1][1]["stripe_customer_id"] == "cus_admin_override"
    finally:
        api_server.shutdown()
        api_server.server_close()
        n8n_server.shutdown()
        n8n_server.server_close()


# ---------------------------------------------------------------------------
# 10. Fail-Closed Webhook Tenant Resolution, Period Sync & Newly Wrapped Routes
# ---------------------------------------------------------------------------


def test_webhook_rejects_unresolved_tenant_without_mutating_default_or_recording_replay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    db_path = data_dir / "flightdeck.db"
    secret = "whsec_unresolved_tenant_test"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)
    now = 1_767_000_000.0

    def _send(event: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        raw = json.dumps(event, separators=(",", ":")).encode("utf-8")
        sig = billing.build_stripe_signature_header(raw, secret, timestamp=int(now))
        return billing.handle_webhook(raw, sig, now=now)

    # 1) Signed webhook with no metadata.tenant_id, no client_reference_id, and no matching Stripe IDs
    code, res = _send(
        {
            "id": "evt_unresolved_001",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_unresolved_001",
                    "customer": "cus_unknown_999",
                    "subscription": "sub_unknown_999",
                    "metadata": {"plan_id": "fieldit_pro"},
                }
            },
        }
    )
    assert code == 400
    assert res["ok"] is False
    assert res["error"] == "unresolved_webhook_tenant"

    # Must not mutate "default" tenant or record a deduplication entry
    assert db.get_subscription("default") is None
    with sqlite3.connect(db_path) as conn:
        ev_count = conn.execute(
            "SELECT COUNT(*) FROM stripe_webhook_events WHERE event_id = ?",
            ("evt_unresolved_001",),
        ).fetchone()[0]
    assert ev_count == 0

    # 2) Signed webhook with invalid tenant_id in metadata -> 400 and no replay entry
    code_bad, res_bad = _send(
        {
            "id": "evt_invalid_tid_001",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_bad_tid",
                    "customer": "cus_bad_tid",
                    "subscription": "sub_bad_tid",
                    "metadata": {"tenant_id": "../evil-tenant", "plan_id": "fieldit_pro"},
                }
            },
        }
    )
    assert code_bad == 400
    assert res_bad["error"] == "invalid_tenant_id"
    with sqlite3.connect(db_path) as conn:
        bad_ev_count = conn.execute(
            "SELECT COUNT(*) FROM stripe_webhook_events WHERE event_id = ?",
            ("evt_invalid_tid_001",),
        ).fetchone()[0]
    assert bad_ev_count == 0


def test_checkout_session_completed_does_not_store_expires_at_as_current_period_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    secret = "whsec_period_sync_test"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)
    monkeypatch.setenv("BILLING_OFFLINE_GRACE_HOURS", "72")
    now = 1_767_100_000.0
    checkout_expires_24h = int(now + 24 * 3600)
    sub_period_end_30d = int(now + 30 * 86400)

    def _send(event: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        raw = json.dumps(event, separators=(",", ":")).encode("utf-8")
        sig = billing.build_stripe_signature_header(raw, secret, timestamp=int(now))
        return billing.handle_webhook(raw, sig, now=now)

    # 1) checkout.session.completed carries 24h checkout expires_at -> MUST NOT be stored in current_period_end
    code1, res1 = _send(
        {
            "id": "evt_chk_period_001",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_period_001",
                    "customer": "cus_period_001",
                    "subscription": "sub_period_001",
                    "expires_at": checkout_expires_24h,
                    "client_reference_id": "tenant_period",
                    "metadata": {"tenant_id": "tenant_period", "plan_id": "fieldit_pro", "seat_count": "2"},
                }
            },
        }
    )
    assert code1 == 200
    assert not res1["subscription"]["current_period_end"]
    assert res1["subscription"]["current_period_end"] != billing._iso_from_unix(checkout_expires_24h)

    # Tenant remains entitled well past the 24h checkout session expiration while waiting for subscription event
    ent_after_48h = billing.check_entitlement("FieldIT", tenant_id="tenant_period", action="matter_create", now=now + 48 * 3600)
    assert ent_after_48h["allowed"] is True

    # 2) customer.subscription.created populates accurate 30-day current_period_end
    code2, res2 = _send(
        {
            "id": "evt_sub_period_002",
            "type": "customer.subscription.created",
            "data": {
                "object": {
                    "id": "sub_period_001",
                    "object": "subscription",
                    "customer": "cus_period_001",
                    "status": "active",
                    "current_period_start": int(now),
                    "current_period_end": sub_period_end_30d,
                    "items": {"data": [{"quantity": 2, "price": {"id": "price_fieldit_pro_monthly"}}]},
                    "metadata": {"tenant_id": "tenant_period"},
                }
            },
        }
    )
    assert code2 == 200
    assert res2["subscription"]["current_period_end"] == billing._iso_from_unix(sub_period_end_30d)

    # 72h offline grace window past real current_period_end remains intact
    ent_in_grace = billing.check_entitlement(
        "FieldIT", tenant_id="tenant_period", action="matter_create", now=sub_period_end_30d + 24 * 3600
    )
    assert ent_in_grace["allowed"] is True
    assert ent_in_grace["in_grace_period"] is True


def test_newly_wrapped_creation_and_typst_routes_enforce_quotas_and_exempt_internal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("FLIGHTDECK_BILLING_ENFORCE", raising=False)
    monkeypatch.delenv("FLIGHTDECK_BILLING_HMAC_SECRET", raising=False)

    # Guarantee zero HTTP calls on hot paths
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Hot path attempted external HTTP call")),
    )

    def _call_post(
        path: str,
        payload: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        raw = json.dumps(payload).encode("utf-8")
        hdrs: Dict[str, str] = {"Content-Type": "application/json", "Content-Length": str(len(raw))}
        if headers:
            hdrs.update(headers)
        h = _CapturingHandler(path, hdrs, raw)
        h.do_POST()
        assert h.sent, f"No response for POST {path}"
        return h.sent[-1]

    newly_wrapped_routes: List[Tuple[str, Dict[str, Any], str]] = [
        ("/api/matters/import", {"rows": [{"entity": "FieldIT", "intake_summary": "Imported rack"}]}, "matter_create"),
        ("/api/matters/demo/seed", {"entity": "FieldIT"}, "matter_create"),
        ("/api/print-pack/compile", {"entity": "FieldIT", "template": "datasheet", "payload": {}}, "typst_compile"),
        ("/api/print-pack/batch", {"items": [{"entity": "FieldIT", "template": "datasheet", "payload": {}}]}, "typst_compile"),
        ("/api/templates/letterhead/compile", {"entity": "FieldIT", "title": "Letter"}, "typst_compile"),
        ("/api/templates/compile", {"entity": "FieldIT", "template": "print_pack_datasheet", "payload": {}}, "typst_compile"),
        ("/api/stage01/discovery_brief", {"entity": "FieldIT"}, "typst_compile"),
        ("/api/stage03m1/quote_sow", {"entity": "FieldIT"}, "typst_compile"),
        ("/api/stage04/handoff_signoff", {"entity": "FieldIT"}, "typst_compile"),
    ]

    # 1) All 9 routes registered in both billing.BILLABLE_STAGE_ROUTES and app._BILLABLE_STAGE_ROUTES
    for route, _, expected_action in newly_wrapped_routes:
        assert billing.BILLABLE_STAGE_ROUTES.get(route) == expected_action
        assert route in flightdeck_app._BILLABLE_STAGE_ROUTES

    # 2) Unsubscribed FieldIT tenant receives HTTP 402 on every newly wrapped route
    for route, payload, _ in newly_wrapped_routes:
        code, body = _call_post(route, payload, headers={"X-Tenant-Id": "tenant_unsub_routes"})
        assert code == 402, f"Expected 402 for unsubscribed FieldIT on {route}, got {code}: {body}"
        assert body["error"] == "subscription_required"

    # Also verify CSV import body with FieldIT row is blocked with 402
    csv_raw = b"entity,intake_summary\nFieldIT,CSV rack import\n"
    h_csv = _CapturingHandler(
        "/api/matters/import",
        {"Content-Type": "text/csv", "Content-Length": str(len(csv_raw)), "X-Tenant-Id": "tenant_unsub_routes"},
        csv_raw,
    )
    h_csv.do_POST()
    assert h_csv.sent[-1][0] == 402

    # 3) Over-quota subscribed FieldIT tenant receives HTTP 402 on every newly wrapped route
    db.upsert_subscription(
        "tenant_overquota_routes",
        "fieldit_starter",
        status="active",
        seat_count=2,
        active_seats=1,
        provisioned=True,
    )
    starter_plan = db.get_plan("fieldit_starter")
    assert starter_plan is not None
    db.record_usage_event("tenant_overquota_routes", "matter_create", quantity=int(starter_plan["monthly_matter_quota"]))
    db.record_usage_event("tenant_overquota_routes", "typst_compile", quantity=int(starter_plan["monthly_compile_quota"]))

    for route, payload, expected_action in newly_wrapped_routes:
        code, body = _call_post(route, payload, headers={"X-Tenant-Id": "tenant_overquota_routes"})
        assert code == 402, f"Expected 402 for over-quota FieldIT on {route}, got {code}: {body}"
        if expected_action == "matter_create":
            assert body["error"] == "monthly_matter_quota_exceeded"
        else:
            assert body["error"] == "monthly_compile_quota_exceeded"

    # 4) Internal avenues bypass billing gate on newly wrapped routes (e.g. demo/seed and import succeed with 201)
    for internal_ent in ("SpatialOps", "SLCreations", "Defiant Fungi"):
        code_imp, body_imp = _call_post(
            "/api/matters/import",
            {"rows": [{"entity": internal_ent, "intake_summary": f"Internal {internal_ent} import"}]},
            headers={"X-Tenant-Id": "internal"},
        )
        assert code_imp == 201, f"Internal avenue {internal_ent} should not be blocked on import: {body_imp}"

    code_seed, body_seed = _call_post("/api/matters/demo/seed", {}, headers={"X-Tenant-Id": "internal"})
    assert code_seed == 201, f"Internal demo seed must succeed: {body_seed}"

    # 5) Subscribed FieldIT tenant with remaining quota succeeds on /api/matters/import and records usage
    db.upsert_subscription(
        "tenant_ok_routes",
        "fieldit_pro",
        status="active",
        seat_count=5,
        active_seats=1,
        provisioned=True,
    )
    code_ok, body_ok = _call_post(
        "/api/matters/import",
        {"rows": [{"entity": "FieldIT", "intake_summary": "Entitled FieldIT import"}]},
        headers={"X-Tenant-Id": "tenant_ok_routes"},
    )
    assert code_ok == 201, f"Subscribed FieldIT import should succeed: {body_ok}"
    usage_ok = db.get_monthly_usage("tenant_ok_routes")
    assert usage_ok["matters_used"] == 1

    # 6) RBAC and avenue authorization take precedence over 402 billing gates, and internal imports
    #    are not blocked by an unrelated active FieldIT matter on the same tenant.
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "billing-rbac-admin-token")
    viewer_key = db.create_tenant_api_key(
        tenant_id="tenant_unsub_viewer",
        role=db.ROLE_TENANT_VIEWER,
        allowed_avenues=("FieldIT",),
        label="unsub-viewer",
    )["api_key"]
    code_v, _ = _call_post(
        "/api/print-pack/compile",
        {"entity": "FieldIT", "template": "datasheet", "payload": {}},
        headers={"Authorization": f"Bearer {viewer_key}", "X-Tenant-Id": "tenant_unsub_viewer"},
    )
    assert code_v == 403

    op_key = db.create_tenant_api_key(
        tenant_id="tenant_unsub_op",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT",),
        label="unsub-op",
    )["api_key"]
    code_forb, body_forb = _call_post(
        "/api/matters/import",
        {"rows": [{"entity": "SpatialOps", "intake_summary": "Forbidden avenue"}]},
        headers={"Authorization": f"Bearer {op_key}", "X-Tenant-Id": "tenant_unsub_op"},
    )
    assert code_forb == 403
    assert body_forb["error"] == "FORBIDDEN_AVENUE"

    # Active FieldIT-WhiteLabel matter on unsubscribed internal tenant does not block internal import
    db.create_matter("internal", "MAT-20261227-901", entity="FieldIT-WhiteLabel", isolated=True)
    code_int2, body_int2 = _call_post(
        "/api/matters/import",
        {"rows": [{"entity": "Defiant Fungi", "intake_summary": "Internal import after FieldIT active"}]},
        headers={"Authorization": "Bearer billing-rbac-admin-token", "X-Tenant-Id": "internal"},
    )
    assert code_int2 == 201, f"Internal import should ignore unrelated active FieldIT matter: {body_int2}"


def test_invoice_checkout_webhook_reconciles_matter_without_mutating_subscriptions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    secret = "whsec_invoice_reconcile_secret"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)
    now = 1_760_000_000.0

    # Seed existing SaaS subscription on acme-it that must remain untouched
    db.upsert_subscription(
        "acme-it",
        "fieldit_pro",
        stripe_customer_id="cus_saas_keep",
        stripe_subscription_id="sub_saas_keep",
        status="active",
        seat_count=5,
        active_seats=2,
        provisioned=True,
    )
    sub_before = db.get_subscription("acme-it")
    assert sub_before is not None

    # Seed matters on acme-it and other-tenant
    mid_main = "MAT-20261228-101"
    db.create_matter("acme-it", matter_id=mid_main, entity="FieldIT", isolated=False)
    db.update_state(
        "acme-it",
        {
            "matter_id": mid_main,
            "pricing_tier": "FULL",
            "full_value_usd": 1000.0,
            "quote_usd": 1000.0,
            "deposit_type": "percent",
            "deposit_value": 25.0,
        },
    )

    mid_other = "MAT-20261228-102"
    db.create_matter("other-tenant", matter_id=mid_other, entity="FieldIT", isolated=False)

    mid_full = "MAT-20261228-103"
    db.create_matter("acme-it", matter_id=mid_full, entity="FieldIT", isolated=False)
    db.update_state(
        "acme-it",
        {
            "matter_id": mid_full,
            "pricing_tier": "FULL",
            "full_value_usd": 800.0,
            "quote_usd": 800.0,
            "deposit_type": "percent",
            "deposit_value": 50.0,
        },
    )

    def _send_evt(event_obj: Dict[str, Any], ts: float = now) -> Tuple[int, Dict[str, Any]]:
        raw = json.dumps(event_obj, separators=(",", ":")).encode("utf-8")
        digest = hmac.new(
            secret.encode("utf-8"),
            f"{int(ts)}.".encode("utf-8") + raw,
            hashlib.sha256,
        ).hexdigest()
        sig = f"t={int(ts)},v1={digest}"
        return billing.handle_webhook(raw, sig, now=ts)

    # 1. Paid deposit checkout -> DEPOSIT_PAID, deposit_paid_at set, subscription untouched
    deposit_evt = {
        "id": "evt_inv_deposit_1",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_inv_dep_1",
                "mode": "payment",
                "payment_status": "paid",
                "client_reference_id": mid_main,
                "metadata": {
                    "tenant_id": "acme-it",
                    "matter_id": mid_main,
                    "payment_kind": "deposit",
                },
            }
        },
    }
    code, res = _send_evt(deposit_evt, now)
    assert code == 200
    assert res["ok"] is True
    assert res["handled"] is True
    assert res["subscription"] is None
    assert res["matter_payment"]["updated"] is True
    assert res["matter_payment"]["payment_status"] == "DEPOSIT_PAID"
    assert res["matter_payment"]["deposit_paid_at"].endswith("Z")
    assert res["matter_payment"]["paid_at"] == ""

    st_dep = db.get_state("acme-it", mid_main)
    assert st_dep["payment_status"] == "DEPOSIT_PAID"
    assert st_dep["deposit_paid_at"] == res["matter_payment"]["deposit_paid_at"]
    assert st_dep["paid_at"] == ""
    dep_ts = st_dep["deposit_paid_at"]

    sub_after_dep = db.get_subscription("acme-it")
    assert sub_after_dep == sub_before

    # 2. Replay same event_id -> idempotent HTTP 200 duplicate, no DB mutation
    code_rep, res_rep = _send_evt(deposit_evt, now + 5)
    assert code_rep == 200
    assert res_rep["ok"] is True
    assert res_rep["duplicate"] is True
    assert res_rep["handled"] is False
    assert res_rep["event_id"] == deposit_evt["id"]
    assert res_rep["first_seen_at"]
    assert db.get_state("acme-it", mid_main)["payment_status"] == "DEPOSIT_PAID"
    assert db.get_subscription("acme-it") == sub_before

    # 3. Unpaid/pending mode="payment" checkout -> ignored, no matter or subscription mutation
    unpaid_evt = {
        "id": "evt_inv_unpaid_1",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_inv_unpaid_1",
                "mode": "payment",
                "payment_status": "unpaid",
                "client_reference_id": mid_main,
                "metadata": {
                    "tenant_id": "acme-it",
                    "matter_id": mid_main,
                    "payment_kind": "balance",
                },
            }
        },
    }
    code_u, res_u = _send_evt(unpaid_evt, now + 10)
    assert code_u == 200
    assert res_u["handled"] is False
    assert res_u["matter_payment"] is None
    assert res_u["subscription"] is None
    assert db.get_state("acme-it", mid_main)["payment_status"] == "DEPOSIT_PAID"
    assert db.get_subscription("acme-it") == sub_before

    # 4. Cross-tenant tenant_id/matter_id mismatch -> never updates other tenant's matter
    cross_evt = {
        "id": "evt_inv_cross_tenant_1",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_inv_cross_1",
                "mode": "payment",
                "payment_status": "paid",
                "client_reference_id": mid_other,
                "metadata": {
                    "tenant_id": "acme-it",
                    "matter_id": mid_other,
                    "payment_kind": "full",
                },
            }
        },
    }
    code_x, res_x = _send_evt(cross_evt, now + 15)
    assert code_x == 200
    assert res_x["matter_payment"]["updated"] is False
    assert res_x["matter_payment"]["reason"] == "matter_not_found"
    st_other = db.get_state("other-tenant", mid_other)
    assert st_other["payment_status"] == "UNPAID"
    assert st_other["paid_at"] == ""

    # 5. Paid balance checkout -> PAID, paid_at recorded, deposit_paid_at preserved
    balance_evt = {
        "id": "evt_inv_balance_1",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_inv_bal_1",
                "mode": "payment",
                "payment_status": "paid",
                "client_reference_id": mid_main,
                "metadata": {
                    "tenant_id": "acme-it",
                    "matter_id": mid_main,
                    "payment_kind": "balance",
                },
            }
        },
    }
    code_b, res_b = _send_evt(balance_evt, now + 20)
    assert code_b == 200
    assert res_b["matter_payment"]["updated"] is True
    assert res_b["matter_payment"]["payment_status"] == "PAID"
    st_paid = db.get_state("acme-it", mid_main)
    assert st_paid["payment_status"] == "PAID"
    assert st_paid["deposit_paid_at"] == dep_ts
    assert st_paid["paid_at"].endswith("Z")
    paid_ts = st_paid["paid_at"]
    assert db.get_subscription("acme-it") == sub_before

    # 6. Out-of-order deposit webhook on PAID matter -> never downgrades PAID
    late_dep_evt = {
        "id": "evt_inv_deposit_late",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_inv_dep_late",
                "mode": "payment",
                "payment_status": "paid",
                "client_reference_id": mid_main,
                "metadata": {
                    "tenant_id": "acme-it",
                    "matter_id": mid_main,
                    "payment_kind": "deposit",
                },
            }
        },
    }
    code_ld, res_ld = _send_evt(late_dep_evt, now + 25)
    assert code_ld == 200
    assert res_ld["matter_payment"]["updated"] is False
    assert res_ld["matter_payment"]["payment_status"] == "PAID"
    st_still_paid = db.get_state("acme-it", mid_main)
    assert st_still_paid["payment_status"] == "PAID"
    assert st_still_paid["paid_at"] == paid_ts

    # 7. Full payment on UNPAID matter with deposit_due > 0 -> PAID and backfills deposit_paid_at
    full_evt = {
        "id": "evt_inv_full_1",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_inv_full_1",
                "mode": "payment",
                "payment_status": "paid",
                "client_reference_id": mid_full,
                "metadata": {
                    "tenant_id": "acme-it",
                    "matter_id": mid_full,
                    "payment_kind": "full",
                },
            }
        },
    }
    code_f, res_f = _send_evt(full_evt, now + 30)
    assert code_f == 200
    assert res_f["matter_payment"]["updated"] is True
    assert res_f["matter_payment"]["payment_status"] == "PAID"
    st_full = db.get_state("acme-it", mid_full)
    assert st_full["payment_status"] == "PAID"
    assert st_full["paid_at"].endswith("Z")
    assert st_full["deposit_paid_at"] == st_full["paid_at"]
    assert db.get_subscription("acme-it") == sub_before


def test_checkout_rejects_placeholder_stripe_price_ids_locally(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_placeholder_guard")
    monkeypatch.setenv("STRIPE_API_BASE", "https://api.stripe.test")

    stripe_calls: List[str] = []

    def _forbid_urlopen(req: urllib.request.Request, timeout: float = 15.0) -> _MockHTTPResponse:
        stripe_calls.append(req.full_url)
        raise AssertionError("Stripe API must not be called for placeholder price IDs")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_urlopen)

    expected_envs = {
        "fieldit_starter": "STRIPE_PRICE_FIELDIT_STARTER",
        "fieldit_pro": "STRIPE_PRICE_FIELDIT_PRO",
        "fieldit_enterprise": "STRIPE_PRICE_FIELDIT_ENTERPRISE",
    }

    for plan_id, env_var in expected_envs.items():
        monkeypatch.delenv(env_var, raising=False)
        plan = db.get_plan(plan_id)
        assert plan is not None
        assert billing._resolve_plan_stripe_price(plan) == ""

        code, res = billing.create_checkout_session(
            tenant_id="tenant_placeholder_check",
            plan_id=plan_id,
            success_url="https://flightdeck.example.com/?checkout=success",
            cancel_url="https://flightdeck.example.com/?checkout=canceled",
            seats=1,
        )
        assert code == 503
        assert res["ok"] is False
        assert res["error"] == "plan_stripe_price_not_configured"
        assert res["plan_id"] == plan_id
        assert res["required_env"] == env_var
        assert env_var in res["message"]
        assert stripe_calls == []

        # Explicitly configuring a placeholder value in env must also be rejected locally
        monkeypatch.setenv(env_var, f"price_{plan_id}_monthly")
        assert billing._resolve_plan_stripe_price(plan) == ""
        code_env, res_env = billing.create_checkout_session(
            tenant_id="tenant_placeholder_check",
            plan_id=plan_id,
            success_url="https://flightdeck.example.com/?checkout=success",
            cancel_url="https://flightdeck.example.com/?checkout=canceled",
            seats=1,
        )
        assert code_env == 503
        assert res_env["ok"] is False
        assert res_env["required_env"] == env_var
        assert env_var in res_env["message"]
        assert stripe_calls == []


def test_admin_default_billing_tenant_id_unified_across_status_checkout_and_portal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    admin_token = "tok_admin_unified_billing_routing"
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", admin_token)
    monkeypatch.setenv("FLIGHTDECK_BILLING_HMAC_SECRET", "whsec_n8n_unified_routing")
    monkeypatch.setenv("N8N_INTERNAL_SERVICE_TOKEN", "n8n-internal-unified-routing-token")
    monkeypatch.setenv("STRIPE_API_BASE", "https://api.stripe.test")
    monkeypatch.setenv("STRIPE_PRICE_FIELDIT_PRO", "price_1UnifiedProMonthly")

    captured_n8n: List[Dict[str, Any]] = []
    captured_stripe: List[Tuple[str, Dict[str, List[str]]]] = []

    class _N8nEchoHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8"))
            captured_n8n.append(payload)
            resp = json.dumps(
                {
                    "ok": True,
                    "url": f"https://billing.n8n.test/{payload.get('action')}/{payload.get('tenant_id')}",
                    "session_id": f"n8n_{payload.get('action')}",
                    "tenant_id": payload.get("tenant_id"),
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    n8n_server = ThreadingHTTPServer(("127.0.0.1", 0), _N8nEchoHandler)
    n8n_port = n8n_server.server_address[1]
    n8n_thread = threading.Thread(target=n8n_server.serve_forever, daemon=True)
    n8n_thread.start()

    real_urlopen = urllib.request.urlopen

    def _hybrid_urlopen(req: urllib.request.Request, timeout: float = 15.0) -> Any:
        if req.full_url.startswith("https://api.stripe.test/"):
            form = urllib.parse.parse_qs((req.data or b"").decode("utf-8"))
            captured_stripe.append((req.full_url, form))
            if req.full_url.endswith("/v1/checkout/sessions"):
                return _MockHTTPResponse({"id": "cs_direct_1", "url": "https://checkout.stripe.test/cs_direct_1"})
            if req.full_url.endswith("/v1/billing_portal/sessions"):
                return _MockHTTPResponse({"id": "bps_direct_1", "url": "https://billing.stripe.test/bps_direct_1"})
            raise AssertionError(f"Unexpected Stripe URL: {req.full_url}")
        return real_urlopen(req, timeout=timeout)

    monkeypatch.setattr(urllib.request, "urlopen", _hybrid_urlopen)

    class _QuietAPIHandler(flightdeck_app.FlightDeckAPIHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

    api_server = ThreadingHTTPServer(("127.0.0.1", 0), _QuietAPIHandler)
    api_port = api_server.server_address[1]
    api_base = f"http://127.0.0.1:{api_port}"
    api_thread = threading.Thread(target=api_server.serve_forever, daemon=True)
    api_thread.start()

    def _call_api(
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        token: str = admin_token,
    ) -> Tuple[int, Dict[str, Any]]:
        headers = {"Authorization": f"Bearer {token}"}
        raw: Optional[bytes] = None
        if payload is not None:
            raw = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{api_base}{path}", data=raw, headers=headers, method=method)
        try:
            with real_urlopen(req, timeout=10.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    # Seed non-admin tenant key to verify tenant scope remains fail-closed
    tenant_key = db.create_tenant_api_key("tenant-scoped", role="tenant_operator", label="scoped-op")["api_key"]

    try:
        # 1) n8n billing mode: N8N_BILLING_CHECKOUT_PORTAL_URL set and STRIPE_SECRET_KEY empty
        monkeypatch.setenv("N8N_BILLING_CHECKOUT_PORTAL_URL", f"http://127.0.0.1:{n8n_port}/webhook/billing")
        monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)

        assert flightdeck_app._resolve_billing_routing_mode() == (True, flightdeck_app.DEFAULT_BILLING_TENANT_ID)

        st_code, st_body = _call_api("GET", "/api/billing/status")
        assert st_code == 200
        assert st_body["tenant_id"] == "fieldit-default"

        co_code, co_body = _call_api(
            "POST",
            "/api/billing/checkout",
            {
                "plan_id": "fieldit_pro",
                "success_url": "https://flightdeck.example.com/?checkout=success",
                "cancel_url": "https://flightdeck.example.com/?checkout=canceled",
            },
        )
        assert co_code == 200
        assert co_body["ok"] is True
        assert captured_n8n[-1]["tenant_id"] == "fieldit-default"

        db.upsert_subscription(
            "fieldit-default",
            "fieldit_pro",
            stripe_customer_id="cus_n8n_fieldit_default",
            stripe_subscription_id="sub_n8n_fieldit_default",
            status="active",
            provisioned=True,
        )
        po_code, po_body = _call_api(
            "POST",
            "/api/billing/portal",
            {"return_url": "https://flightdeck.example.com/"},
        )
        assert po_code == 200
        assert po_body["ok"] is True
        assert captured_n8n[-1]["tenant_id"] == "fieldit-default"
        assert captured_n8n[-1]["stripe_customer_id"] == "cus_n8n_fieldit_default"

        # Non-admin status check still fails closed on cross-tenant query
        na_code, na_body = _call_api("GET", "/api/billing/status?tenant_id=fieldit-default", token=tenant_key)
        assert na_code == 403
        assert na_body["error"] == "FORBIDDEN_TENANT_SCOPE"

        # 2) Direct Stripe billing mode: STRIPE_SECRET_KEY set (even with N8N_BILLING_CHECKOUT_PORTAL_URL present)
        monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_unified_direct")
        assert flightdeck_app._resolve_billing_routing_mode() == (False, "default")

        st_direct_code, st_direct_body = _call_api("GET", "/api/billing/status")
        assert st_direct_code == 200
        assert st_direct_body["tenant_id"] == "default"

        co_direct_code, co_direct_body = _call_api(
            "POST",
            "/api/billing/checkout",
            {
                "plan_id": "fieldit_pro",
                "success_url": "https://flightdeck.example.com/?checkout=success",
                "cancel_url": "https://flightdeck.example.com/?checkout=canceled",
            },
        )
        assert co_direct_code == 200
        assert co_direct_body["tenant_id"] == "default"
        assert captured_stripe[-1][1]["client_reference_id"] == ["default"]
        assert captured_stripe[-1][1]["metadata[tenant_id]"] == ["default"]

        db.upsert_subscription(
            "default",
            "fieldit_pro",
            stripe_customer_id="cus_default_admin",
            stripe_subscription_id="sub_default_admin",
            status="active",
            provisioned=True,
        )
        po_direct_code, po_direct_body = _call_api(
            "POST",
            "/api/billing/portal",
            {"return_url": "https://flightdeck.example.com/"},
        )
        assert po_direct_code == 200
        assert po_direct_body["tenant_id"] == "default"
        assert captured_stripe[-1][1]["customer"] == ["cus_default_admin"]
    finally:
        api_server.shutdown()
        api_server.server_close()
        n8n_server.shutdown()
        n8n_server.server_close()


def test_cloudflare_access_webhook_bypass_manifest_is_valid_and_scoped() -> None:
    manifest_path = REPO_ROOT / "deploy" / "cloudflare" / "access-stripe-webhook-bypass.json"
    readme_path = REPO_ROOT / "deploy" / "cloudflare" / "README.md"
    assert manifest_path.is_file()
    assert readme_path.is_file()

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["tunnel_service"] == "flightdeck-tunnel"
    assert manifest["target_path"] == "/api/billing/webhook"
    assert manifest["allowed_methods"] == ["POST"]
    assert manifest["cloudflare_access_application"]["domain"].endswith("/api/billing/webhook")
    assert manifest["cloudflare_access_policy"]["decision"] == "bypass"
    waf_expr = manifest["recommended_waf_custom_rule"]["expression"]
    assert "/api/billing/webhook" in waf_expr
    assert 'http.request.method ne "POST"' in waf_expr


def test_validate_redirect_url_rejects_local_and_loopback_hosts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """_validate_redirect_url and create_matter_payment_link fail closed on missing, .local, or loopback hosts."""
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_redirect_validation")
    monkeypatch.delenv("STRIPE_INVOICE_SUCCESS_URL", raising=False)
    monkeypatch.delenv("STRIPE_INVOICE_CANCEL_URL", raising=False)

    for bad_url in (
        "",
        "https://pay.local/success",
        "https://flightdeck.local/?checkout=success",
        "http://localhost:8080/ok",
        "https://sub.localhost/ok",
        "http://127.0.0.1:8080/ok",
        "http://[::1]:8080/ok",
        "http://0.0.0.0/ok",
    ):
        with pytest.raises(ValueError):
            billing._validate_redirect_url(bad_url, "success_url")

    assert billing._validate_redirect_url("https://app.example.com/?payment=success", "success_url") == (
        "https://app.example.com/?payment=success"
    )

    # Without env defaults or explicit URLs -> 400 (never falls back to pay.local)
    code, res = billing.create_matter_payment_link(
        tenant_id="internal",
        matter_id="MAT-20261228-901",
        amount_usd=250.0,
        description="Invoice MAT-20261228-901",
    )
    assert code == 400
    assert res["ok"] is False
    assert res["reason"] == "invalid_success_url"
    assert "public" in res["message"].lower()

    # Explicit .local URL -> 400
    code_local, res_local = billing.create_matter_payment_link(
        tenant_id="internal",
        matter_id="MAT-20261228-901",
        amount_usd=250.0,
        description="Invoice MAT-20261228-901",
        success_url="https://pay.local/success",
        cancel_url="https://app.example.com/?payment=canceled",
    )
    assert code_local == 400
    assert res_local["ok"] is False
    assert res_local["reason"] == "disallowed_redirect_host_success_url"


def test_tenant_scoped_webhook_route_verifies_per_tenant_secret_and_blocks_mismatch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """POST /api/billing/webhook/<tenant_slug> verifies STRIPE_WEBHOOK_SECRET_TENANT_<SLUG> and enforces tenant match."""
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "tok_strict_tenant_webhook")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_global_parent_only")
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET_TENANT_ACME_IT", raising=False)

    # Auth transport allows single-segment /api/billing/webhook/<tenant_slug> but not nested paths
    ok_t, _, _ = flightdeck_app.check_request_auth({}, "/api/billing/webhook/acme-it")
    assert ok_t is True
    ok_nested, code_nested, _ = flightdeck_app.check_request_auth({}, "/api/billing/webhook/acme-it/extra")
    assert ok_nested is False
    assert code_nested == 401

    # Seed matters for acme-it and beta-co
    db.create_matter("acme-it", matter_id="MAT-20261228-701", entity="FieldIT", isolated=False, nickname="Acme Job")
    db.create_matter("beta-co", matter_id="MAT-20261228-702", entity="FieldIT", isolated=False, nickname="Beta Job")

    acme_payload = json.dumps(
        {
            "id": "evt_acme_deposit_1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_acme_1",
                    "mode": "payment",
                    "payment_status": "paid",
                    "client_reference_id": "MAT-20261228-701",
                    "metadata": {
                        "tenant_id": "acme-it",
                        "matter_id": "MAT-20261228-701",
                        "payment_kind": "deposit",
                    },
                }
            },
        }
    ).encode("utf-8")

    # 1. Missing tenant webhook secret MUST fail closed (never falls back to global STRIPE_WEBHOOK_SECRET)
    global_sig = billing.build_stripe_signature_header(acme_payload, "whsec_global_parent_only")
    h_missing = _CapturingHandler(
        "/api/billing/webhook/acme-it",
        {"Content-Length": str(len(acme_payload)), "Stripe-Signature": global_sig},
        acme_payload,
    )
    h_missing.do_POST()
    assert h_missing.sent[0][0] == 401
    assert h_missing.sent[0][1]["reason"] == "stripe_webhook_secret_not_configured"
    assert db.get_state("acme-it", "MAT-20261228-701")["payment_status"] == "UNPAID"

    # 2. Configure per-tenant secret; malformed JSON with bad signature fails with 401 BEFORE JSON parsing
    tenant_secret = "whsec_tenant_acme_it_secret"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET_TENANT_ACME_IT", tenant_secret)
    bad_json = b"{not-valid-json"
    h_preparse = _CapturingHandler(
        "/api/billing/webhook/acme-it",
        {"Content-Length": str(len(bad_json)), "Stripe-Signature": "t=1,v1=deadbeef"},
        bad_json,
    )
    h_preparse.do_POST()
    assert h_preparse.sent[0][0] == 401
    assert h_preparse.sent[0][1]["error"] == "invalid_stripe_signature"

    # 3. Valid tenant signature updates matter status to DEPOSIT_PAID
    acme_sig = billing.build_stripe_signature_header(acme_payload, tenant_secret)
    h_ok = _CapturingHandler(
        "/api/billing/webhook/acme-it",
        {"Content-Length": str(len(acme_payload)), "Stripe-Signature": acme_sig},
        acme_payload,
    )
    h_ok.do_POST()
    assert h_ok.sent[0][0] == 200
    assert h_ok.sent[0][1]["ok"] is True
    assert h_ok.sent[0][1]["tenant_id"] == "acme-it"
    assert db.get_state("acme-it", "MAT-20261228-701")["payment_status"] == "DEPOSIT_PAID"

    # 4. Cross-tenant payload signed with acme-it secret targeting beta-co MUST return 403 with zero state changes
    cross_payload = json.dumps(
        {
            "id": "evt_cross_tenant_attack_1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_cross_1",
                    "mode": "payment",
                    "payment_status": "paid",
                    "client_reference_id": "MAT-20261228-702",
                    "metadata": {
                        "tenant_id": "beta-co",
                        "matter_id": "MAT-20261228-702",
                        "payment_kind": "full",
                    },
                }
            },
        }
    ).encode("utf-8")
    cross_sig = billing.build_stripe_signature_header(cross_payload, tenant_secret)
    h_cross = _CapturingHandler(
        "/api/billing/webhook/acme-it",
        {"Content-Length": str(len(cross_payload)), "Stripe-Signature": cross_sig},
        cross_payload,
    )
    h_cross.do_POST()
    assert h_cross.sent[0][0] == 403
    assert h_cross.sent[0][1]["ok"] is False
    assert h_cross.sent[0][1]["error"] == "webhook_tenant_mismatch"
    assert db.get_state("beta-co", "MAT-20261228-702")["payment_status"] == "UNPAID"
    assert db.get_state("acme-it", "MAT-20261228-701")["payment_status"] == "DEPOSIT_PAID"


def test_per_tenant_webhook_json_map_fallback_precedence_and_fail_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify STRIPE_TENANT_WEBHOOK_SECRETS_JSON fallback, direct env precedence, and fail-closed parsing."""
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_global_parent_must_never_be_used")
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET_TENANT_ACME_IT", raising=False)
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET_TENANT_TENANT_FIELDIT_ACME_IT", raising=False)
    monkeypatch.delenv("STRIPE_TENANT_WEBHOOK_SECRETS_JSON", raising=False)

    db.create_matter("acme-it", matter_id="MAT-20261229-801", entity="FieldIT", isolated=False, nickname="JSON Map Job")

    def _event_bytes(event_id: str, payment_kind: str = "deposit") -> bytes:
        return json.dumps(
            {
                "id": event_id,
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": f"cs_{event_id}",
                        "mode": "payment",
                        "payment_status": "paid",
                        "client_reference_id": "MAT-20261229-801",
                        "metadata": {
                            "tenant_id": "acme-it",
                            "matter_id": "MAT-20261229-801",
                            "payment_kind": payment_kind,
                        },
                    }
                },
            }
        ).encode("utf-8")

    # 1. Fail-closed on malformed JSON, non-object JSON, non-string values, and missing entry (never falls back to global secret)
    for bad_json in (
        "{not-valid-json",
        '["whsec_list_not_object"]',
        '"just_a_string"',
        "12345",
        json.dumps({"acme-it": 12345}),
        json.dumps({"acme-it": None}),
        json.dumps({"acme-it": ["whsec_nested"]}),
        json.dumps({"other-tenant": "whsec_other_only"}),
    ):
        monkeypatch.setenv("STRIPE_TENANT_WEBHOOK_SECRETS_JSON", bad_json)
        assert billing._stripe_tenant_webhook_secret("acme-it") == ""
        raw_fail = _event_bytes("evt_json_fail_1")
        sig_global = billing.build_stripe_signature_header(raw_fail, "whsec_global_parent_must_never_be_used")
        code_fail, res_fail = billing.handle_webhook(raw_fail, sig_global, tenant_slug="acme-it")
        assert code_fail == 401
        assert res_fail["reason"] == "stripe_webhook_secret_not_configured"

    # 2. Normalized tenant ID key in JSON map verifies webhook and updates payment_status
    map_secret_slug = "whsec_json_map_acme_slug"
    monkeypatch.setenv(
        "STRIPE_TENANT_WEBHOOK_SECRETS_JSON",
        json.dumps({"acme-it": map_secret_slug}),
    )
    assert billing._stripe_tenant_webhook_secret("acme-it") == map_secret_slug
    raw_slug = _event_bytes("evt_json_map_slug_1", payment_kind="deposit")
    sig_slug = billing.build_stripe_signature_header(raw_slug, map_secret_slug)
    code_slug, res_slug = billing.handle_webhook(raw_slug, sig_slug, tenant_slug="acme-it")
    assert code_slug == 200
    assert res_slug["ok"] is True
    assert db.get_state("acme-it", "MAT-20261229-801")["payment_status"] == "DEPOSIT_PAID"

    # 3. Uppercase env suffix key in JSON map also resolves
    map_secret_suffix = "whsec_json_map_acme_suffix"
    monkeypatch.setenv(
        "STRIPE_TENANT_WEBHOOK_SECRETS_JSON",
        json.dumps({"ACME_IT": map_secret_suffix}),
    )
    assert billing._stripe_tenant_webhook_secret("acme-it") == map_secret_suffix

    # 4. Direct STRIPE_WEBHOOK_SECRET_TENANT_<ENV_SUFFIX> takes precedence over JSON map
    direct_secret = "whsec_direct_env_overrides_json"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET_TENANT_ACME_IT", direct_secret)
    assert billing._stripe_tenant_webhook_secret("acme-it") == direct_secret
    raw_direct = _event_bytes("evt_json_map_direct_1", payment_kind="full")
    sig_map_rejected = billing.build_stripe_signature_header(raw_direct, map_secret_suffix)
    code_rej, _ = billing.handle_webhook(raw_direct, sig_map_rejected, tenant_slug="acme-it")
    assert code_rej == 401
    sig_direct_ok = billing.build_stripe_signature_header(raw_direct, direct_secret)
    code_ok, res_ok = billing.handle_webhook(raw_direct, sig_direct_ok, tenant_slug="acme-it")
    assert code_ok == 200
    assert res_ok["ok"] is True
    assert db.get_state("acme-it", "MAT-20261229-801")["payment_status"] == "PAID"


def test_checkout_and_webhook_resolve_real_stripe_price_env_vars(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify STRIPE_PRICE_FIELDIT_* env vars unblock create_checkout_session and _extract_plan_id_from_sub_obj."""
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_price_resolution")
    monkeypatch.setenv("STRIPE_PRICE_FIELDIT_STARTER", "price_1LiveStarterReal")
    monkeypatch.setenv("STRIPE_PRICE_FIELDIT_PRO", "price_1LiveProReal")
    monkeypatch.setenv("STRIPE_PRICE_FIELDIT_ENTERPRISE", "price_1LiveEnterpriseReal")

    captured: list[dict[str, Any]] = []

    def _fake_post(path: str, params: dict[str, Any], *, api_key_override: str | None = None) -> tuple[bool, int, dict[str, Any]]:
        captured.append({"path": path, "params": dict(params)})
        return True, 200, {"id": "cs_price_1", "url": "https://checkout.stripe.com/c/pay/cs_price_1"}

    monkeypatch.setattr(billing, "stripe_api_post", _fake_post)

    for plan_id, expected_price in (
        ("fieldit_starter", "price_1LiveStarterReal"),
        ("fieldit_pro", "price_1LiveProReal"),
        ("fieldit_enterprise", "price_1LiveEnterpriseReal"),
    ):
        code, res = billing.create_checkout_session(
            tenant_id="acme-it",
            plan_id=plan_id,
            success_url="https://fieldit.app/?billing=success",
            cancel_url="https://fieldit.app/?billing=canceled",
        )
        assert code == 200
        assert res["ok"] is True
        assert captured[-1]["params"]["line_items[0][price]"] == expected_price
        matched_plan = billing._extract_plan_id_from_sub_obj(
            {"items": {"data": [{"price": {"id": expected_price}}]}}
        )
        assert matched_plan == plan_id


def test_billing_checkout_and_portal_require_tenant_admin_or_internal_admin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify POST /api/billing/checkout and /api/billing/portal enforce tenant_admin/internal_admin RBAC in both Stripe and n8n modes."""
    _init_temp_db(monkeypatch, tmp_path)
    admin_token = "billing-rbac-internal-admin-token"
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", admin_token)
    monkeypatch.setenv("FLIGHTDECK_BILLING_HMAC_SECRET", "billing-rbac-hmac-secret")
    monkeypatch.setenv("N8N_INTERNAL_SERVICE_TOKEN", "n8n-rbac-service-token")
    monkeypatch.setenv("STRIPE_API_BASE", "https://api.stripe.test")
    monkeypatch.setenv("STRIPE_PRICE_FIELDIT_PRO", "price_1RbacProMonthly")

    real_urlopen = urllib.request.urlopen
    captured_stripe_calls: List[Tuple[str, Dict[str, List[str]]]] = []
    captured_n8n_calls: List[Dict[str, Any]] = []

    def _mock_urlopen(req: urllib.request.Request, timeout: float = 15.0) -> Any:
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if url.startswith("https://api.stripe.test/"):
            form = urllib.parse.parse_qs((req.data or b"").decode("utf-8"))
            captured_stripe_calls.append((url, form))
            if "/billing_portal/sessions" in url:
                return _MockHTTPResponse({"id": "bps_rbac_1", "url": "https://billing.stripe.com/p/session/bps_rbac_1"})
            return _MockHTTPResponse({"id": "cs_rbac_1", "url": "https://checkout.stripe.com/c/pay/cs_rbac_1"})
        return real_urlopen(req, timeout=timeout)

    monkeypatch.setattr(urllib.request, "urlopen", _mock_urlopen)

    class _N8nCaptureHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8"))
            captured_n8n_calls.append(payload)
            resp = json.dumps(
                {
                    "url": f"https://billing.n8n.test/{payload.get('action')}/{payload.get('tenant_id')}",
                    "session_id": f"n8n_{payload.get('action')}_{len(captured_n8n_calls)}",
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    class _QuietAPIHandler(flightdeck_app.FlightDeckAPIHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

    n8n_server = ThreadingHTTPServer(("127.0.0.1", 0), _N8nCaptureHandler)
    n8n_port = n8n_server.server_address[1]
    n8n_thread = threading.Thread(target=n8n_server.serve_forever, daemon=True)
    n8n_thread.start()

    api_server = ThreadingHTTPServer(("127.0.0.1", 0), _QuietAPIHandler)
    api_port = api_server.server_address[1]
    api_base = f"http://127.0.0.1:{api_port}"
    api_thread = threading.Thread(target=api_server.serve_forever, daemon=True)
    api_thread.start()

    role_keys = {
        "tenant_operator": db.create_tenant_api_key("tenant-rbac", role="tenant_operator", label="rbac-op")["api_key"],
        "tenant_viewer": db.create_tenant_api_key("tenant-rbac", role="tenant_viewer", label="rbac-viewer")["api_key"],
        "m2m_worker": db.create_tenant_api_key("tenant-rbac", role="m2m_worker", label="rbac-worker")["api_key"],
        "tenant_admin": db.create_tenant_api_key("tenant-rbac", role="tenant_admin", label="rbac-admin")["api_key"],
    }

    def _call_api(
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        token: str,
    ) -> Tuple[int, Dict[str, Any]]:
        headers = {"Authorization": f"Bearer {token}"}
        raw: Optional[bytes] = None
        if payload is not None:
            raw = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{api_base}{path}", data=raw, headers=headers, method=method)
        try:
            with real_urlopen(req, timeout=10.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    checkout_payload = {
        "plan_id": "fieldit_pro",
        "success_url": "https://flightdeck.example.com/?checkout=success",
        "cancel_url": "https://flightdeck.example.com/?checkout=canceled",
    }
    portal_payload = {"return_url": "https://flightdeck.example.com/"}

    try:
        # --- Mode 1: Direct Stripe billing mode ---
        monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_rbac_direct")
        monkeypatch.delenv("N8N_BILLING_CHECKOUT_PORTAL_URL", raising=False)

        for denied_role in ("tenant_operator", "tenant_viewer", "m2m_worker"):
            for route, payload in (
                ("/api/billing/checkout", checkout_payload),
                ("/api/billing/portal", portal_payload),
            ):
                code, body = _call_api("POST", route, payload, token=role_keys[denied_role])
                assert code == 403, f"Expected 403 for {denied_role} on {route} (Stripe mode), got {code}: {body}"
                assert body["error"] == "FORBIDDEN_ADMIN_ONLY"
                assert body["role"] == denied_role
                assert body["tenant_id"] == "tenant-rbac"
        assert len(captured_stripe_calls) == 0
        assert len(captured_n8n_calls) == 0

        # Non-admin roles retain read access to /api/billing/plans and /api/billing/status
        for reader_role in ("tenant_operator", "tenant_viewer"):
            plans_code, plans_body = _call_api("GET", "/api/billing/plans", token=role_keys[reader_role])
            assert plans_code == 200
            assert plans_body["ok"] is True
            status_code, status_body = _call_api("GET", "/api/billing/status", token=role_keys[reader_role])
            assert status_code == 200
            assert status_body["tenant_id"] == "tenant-rbac"

        # tenant_admin succeeds on own checkout in direct Stripe mode, and remains tenant-scoped
        ta_co_code, ta_co_body = _call_api("POST", "/api/billing/checkout", checkout_payload, token=role_keys["tenant_admin"])
        assert ta_co_code == 200
        assert ta_co_body["ok"] is True
        assert ta_co_body["tenant_id"] == "tenant-rbac"
        assert len(captured_stripe_calls) == 1

        cross_code, cross_body = _call_api(
            "POST",
            "/api/billing/checkout",
            {**checkout_payload, "tenant_id": "tenant-other"},
            token=role_keys["tenant_admin"],
        )
        assert cross_code == 403
        assert cross_body["error"] == "FORBIDDEN_TENANT_SCOPE"
        assert len(captured_stripe_calls) == 1

        # Seed active subscription for tenant-rbac so portal succeeds for tenant_admin and internal_admin
        db.upsert_subscription(
            "tenant-rbac",
            "fieldit_pro",
            stripe_customer_id="cus_rbac_tenant",
            stripe_subscription_id="sub_rbac_tenant",
            status="active",
            provisioned=True,
        )
        ta_po_code, ta_po_body = _call_api("POST", "/api/billing/portal", portal_payload, token=role_keys["tenant_admin"])
        assert ta_po_code == 200
        assert ta_po_body["ok"] is True
        assert ta_po_body["tenant_id"] == "tenant-rbac"
        assert len(captured_stripe_calls) == 2

        # internal_admin succeeds on both checkout (explicit tenant) and portal (cross-tenant) in direct Stripe mode
        ia_co_code, ia_co_body = _call_api(
            "POST",
            "/api/billing/checkout",
            {**checkout_payload, "tenant_id": "tenant-fresh-direct"},
            token=admin_token,
        )
        assert ia_co_code == 200
        assert ia_co_body["ok"] is True
        assert ia_co_body["tenant_id"] == "tenant-fresh-direct"
        assert len(captured_stripe_calls) == 3

        ia_po_code, ia_po_body = _call_api(
            "POST",
            "/api/billing/portal",
            {**portal_payload, "tenant_id": "tenant-rbac"},
            token=admin_token,
        )
        assert ia_po_code == 200
        assert ia_po_body["ok"] is True
        assert ia_po_body["tenant_id"] == "tenant-rbac"
        assert len(captured_stripe_calls) == 4

        # --- Mode 2: n8n billing proxy mode ---
        monkeypatch.setenv("N8N_BILLING_CHECKOUT_PORTAL_URL", f"http://127.0.0.1:{n8n_port}/webhook/billing")
        monkeypatch.setenv("STRIPE_SECRET_KEY", "")
        stripe_count_before_n8n = len(captured_stripe_calls)

        for denied_role in ("tenant_operator", "tenant_viewer", "m2m_worker"):
            for route, payload in (
                ("/api/billing/checkout", {"plan_code": "starter"}),
                ("/api/billing/portal", portal_payload),
            ):
                code, body = _call_api("POST", route, payload, token=role_keys[denied_role])
                assert code == 403, f"Expected 403 for {denied_role} on {route} (n8n mode), got {code}: {body}"
                assert body["error"] == "FORBIDDEN_ADMIN_ONLY"
                assert body["role"] == denied_role
                assert body["tenant_id"] == "tenant-rbac"
        assert len(captured_n8n_calls) == 0
        assert len(captured_stripe_calls) == stripe_count_before_n8n

        # tenant_admin succeeds on own checkout (when no active subscription) and portal (when active) in n8n mode
        db.upsert_subscription(
            "tenant-rbac",
            "fieldit_pro",
            stripe_customer_id="cus_rbac_tenant",
            stripe_subscription_id="sub_rbac_tenant",
            status="canceled",
            provisioned=False,
        )
        n8n_ta_co_code, n8n_ta_co_body = _call_api(
            "POST", "/api/billing/checkout", {"plan_code": "starter"}, token=role_keys["tenant_admin"]
        )
        assert n8n_ta_co_code == 200
        assert n8n_ta_co_body["ok"] is True
        assert n8n_ta_co_body["tenant_id"] == "tenant-rbac"
        assert len(captured_n8n_calls) == 1

        db.upsert_subscription(
            "tenant-rbac",
            "fieldit_pro",
            stripe_customer_id="cus_rbac_tenant",
            stripe_subscription_id="sub_rbac_tenant",
            status="active",
            provisioned=True,
        )
        n8n_ta_po_code, n8n_ta_po_body = _call_api(
            "POST", "/api/billing/portal", portal_payload, token=role_keys["tenant_admin"]
        )
        assert n8n_ta_po_code == 200
        assert n8n_ta_po_body["ok"] is True
        assert n8n_ta_po_body["tenant_id"] == "tenant-rbac"
        assert len(captured_n8n_calls) == 2

        # internal_admin succeeds on both checkout and portal in n8n mode
        n8n_ia_co_code, n8n_ia_co_body = _call_api(
            "POST",
            "/api/billing/checkout",
            {"tenant_id": "tenant-fresh-n8n", "plan_code": "pro"},
            token=admin_token,
        )
        assert n8n_ia_co_code == 200
        assert n8n_ia_co_body["ok"] is True
        assert n8n_ia_co_body["tenant_id"] == "tenant-fresh-n8n"
        assert len(captured_n8n_calls) == 3

        n8n_ia_po_code, n8n_ia_po_body = _call_api(
            "POST",
            "/api/billing/portal",
            {"tenant_id": "tenant-rbac"},
            token=admin_token,
        )
        assert n8n_ia_po_code == 200
        assert n8n_ia_po_body["ok"] is True
        assert n8n_ia_po_body["tenant_id"] == "tenant-rbac"
        assert len(captured_n8n_calls) == 4
    finally:
        api_server.shutdown()
        api_server.server_close()
        n8n_server.shutdown()
        n8n_server.server_close()


def test_redirect_url_allowlist_blocks_open_redirects_across_all_billing_entrypoints(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Checkout, portal, n8n billing proxy, and matter payment links reject untrusted redirect URLs with HTTP 400."""
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_redirect_allowlist")
    monkeypatch.setenv("STRIPE_PRICE_FIELDIT_STARTER", "price_live_starter_redirect")
    monkeypatch.delenv("FLIGHTDECK_PUBLIC_URL", raising=False)
    monkeypatch.delenv("FLIGHTDECK_BILLING_ALLOWED_REDIRECT_HOSTS", raising=False)
    monkeypatch.delenv("FLIGHTDECK_BILLING_ALLOW_LOCAL_REDIRECTS", raising=False)
    monkeypatch.delenv("STRIPE_INVOICE_SUCCESS_URL", raising=False)
    monkeypatch.delenv("STRIPE_INVOICE_CANCEL_URL", raising=False)

    db.upsert_subscription(
        "tenant-portal-test",
        "fieldit_starter",
        stripe_customer_id="cus_portal_redirect_test",
        stripe_subscription_id="sub_portal_redirect_test",
        status="active",
        provisioned=True,
    )

    stripe_calls: List[Tuple[str, Dict[str, Any]]] = []
    n8n_calls: List[str] = []

    def _fake_stripe(endpoint: str, params: Dict[str, Any], *, api_key_override: Optional[str] = None) -> Tuple[bool, int, Dict[str, Any]]:
        stripe_calls.append((endpoint, dict(params)))
        return True, 200, {"id": "cs_allowlist_ok", "url": "https://checkout.stripe.com/c/pay/cs_allowlist_ok"}

    def _fail_urlopen(req: Any, timeout: float = 10.0) -> Any:
        n8n_calls.append(str(getattr(req, "full_url", "")))
        return _MockHTTPResponse({"ok": True, "url": "https://checkout.stripe.com/c/pay/n8n_ok", "session_id": "cs_n8n_ok"})

    monkeypatch.setattr(billing, "stripe_api_post", _fake_stripe)
    monkeypatch.setattr(flightdeck_app.urllib.request, "urlopen", _fail_urlopen)

    malicious_urls = (
        "https://example.invalid/after-checkout",
        "https://app.fieldit.app@example.invalid/phish",
        "https://user:pass@tenant.fieldit.app/phish",
        "https://evilfieldit.app/spoof",
        "https://fieldit.app.example.invalid/spoof",
        "https://example.invalid\\@tenant.fieldit.app/backslash",
        "https://tenant.fieldit.app\\@example.invalid/backslash",
        "https://tenant.fieldit.app/\r\nLocation:https://example.invalid",
        "javascript:alert(1)",
        "http://tenant.fieldit.app/downgrade",
        "http://example.invalid/plain",
        "http://localhost:8080/local-disabled",
        "http://127.0.0.1:8080/local-disabled",
    )

    # 1. Direct Stripe checkout & portal HTTP routes reject every malicious URL with 400
    for bad_url in malicious_urls:
        raw_co = json.dumps({
            "tenant_id": "tenant-checkout-test",
            "plan_id": "fieldit_starter",
            "success_url": bad_url,
            "cancel_url": "https://tenant.fieldit.app/canceled",
        }).encode("utf-8")
        h_co = _CapturingHandler("/api/billing/checkout", {"Content-Length": str(len(raw_co)), "Content-Type": "application/json"}, raw_co)
        h_co.do_POST()
        assert h_co.sent[-1][0] == 400, f"Expected 400 on /api/billing/checkout for {bad_url!r}, got {h_co.sent[-1]}"

        raw_po = json.dumps({
            "tenant_id": "tenant-portal-test",
            "return_url": bad_url,
        }).encode("utf-8")
        h_po = _CapturingHandler("/api/billing/portal", {"Content-Length": str(len(raw_po)), "Content-Type": "application/json"}, raw_po)
        h_po.do_POST()
        assert h_po.sent[-1][0] == 400, f"Expected 400 on /api/billing/portal for {bad_url!r}, got {h_po.sent[-1]}"

        # 2. Matter payment links reject malicious caller-supplied URLs AND malicious env defaults
        code_ml, res_ml = billing.create_matter_payment_link(
            tenant_id="internal",
            matter_id="MAT-20261231-001",
            amount_usd=125.0,
            description="Invoice MAT-20261231-001",
            success_url=bad_url,
            cancel_url="https://tenant.fieldit.app/?payment=canceled",
        )
        assert code_ml == 400, f"Expected 400 on create_matter_payment_link for {bad_url!r}, got {code_ml}: {res_ml}"

    monkeypatch.setenv("STRIPE_INVOICE_SUCCESS_URL", "https://example.invalid/default-success")
    monkeypatch.setenv("STRIPE_INVOICE_CANCEL_URL", "https://tenant.fieldit.app/default-cancel")
    code_env_bad, res_env_bad = billing.create_matter_payment_link(
        tenant_id="internal",
        matter_id="MAT-20261231-002",
        amount_usd=125.0,
        description="Invoice MAT-20261231-002",
    )
    assert code_env_bad == 400
    assert res_env_bad["ok"] is False
    monkeypatch.delenv("STRIPE_INVOICE_SUCCESS_URL", raising=False)
    monkeypatch.delenv("STRIPE_INVOICE_CANCEL_URL", raising=False)

    # 3. n8n billing proxy mode rejects malicious success_url, cancel_url, and return_url with exact error codes
    monkeypatch.setenv("STRIPE_SECRET_KEY", "")
    monkeypatch.setenv("N8N_BILLING_CHECKOUT_PORTAL_URL", "https://n8n.spatialops.llc/webhook/billing")
    monkeypatch.setenv("FLIGHTDECK_BILLING_HMAC_SECRET", "whsec_n8n_redirect_test")
    monkeypatch.setenv("N8N_INTERNAL_SERVICE_TOKEN", "n8n-service-tok-redirect")

    for bad_url in malicious_urls:
        c_s, r_s = flightdeck_app.request_n8n_billing_session(
            "checkout",
            {"plan_code": "starter", "success_url": bad_url, "cancel_url": "https://tenant.fieldit.app/cancel"},
            tenant_id="tenant-checkout-test",
        )
        assert c_s == 400 and r_s["error"] == "invalid_success_url", f"Failed on {bad_url!r}: {(c_s, r_s)}"

        c_c, r_c = flightdeck_app.request_n8n_billing_session(
            "checkout",
            {"plan_code": "starter", "success_url": "https://tenant.fieldit.app/ok", "cancel_url": bad_url},
            tenant_id="tenant-checkout-test",
        )
        assert c_c == 400 and r_c["error"] == "invalid_cancel_url", f"Failed on {bad_url!r}: {(c_c, r_c)}"

        c_r, r_r = flightdeck_app.request_n8n_billing_session(
            "portal",
            {"return_url": bad_url},
            tenant_id="tenant-portal-test",
        )
        assert c_r == 400 and r_r["error"] == "invalid_return_url", f"Failed on {bad_url!r}: {(c_r, r_r)}"

    assert len(stripe_calls) == 0
    assert len(n8n_calls) == 0

    # 4. Allowed origins succeed: *.fieldit.app, FLIGHTDECK_PUBLIC_URL, FLIGHTDECK_BILLING_ALLOWED_REDIRECT_HOSTS, local dev loopback
    c_ok, r_ok = flightdeck_app.request_n8n_billing_session(
        "checkout",
        {
            "plan_code": "starter",
            "success_url": "https://acme.fieldit.app/billing?ok=1",
            "cancel_url": "https://fieldit.app/billing?cancel=1",
        },
        tenant_id="tenant-checkout-test",
    )
    assert c_ok == 200 and r_ok["ok"] is True

    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_redirect_allowlist")
    monkeypatch.setenv("FLIGHTDECK_PUBLIC_URL", "https://ops.custom-flightdeck.org:8443/dashboard")
    assert billing._validate_redirect_url("https://ops.custom-flightdeck.org:8443/billing/done", "success_url").startswith("https://ops.custom-flightdeck.org:8443/")
    with pytest.raises(ValueError):
        billing._validate_redirect_url("https://ops.custom-flightdeck.org/billing/done", "success_url")

    monkeypatch.setenv("FLIGHTDECK_BILLING_ALLOWED_REDIRECT_HOSTS", "portal.partner.io, *.whitelabel.net")
    assert billing._validate_redirect_url("https://portal.partner.io/return", "return_url") == "https://portal.partner.io/return"
    assert billing._validate_redirect_url("https://tenant1.whitelabel.net/return", "return_url") == "https://tenant1.whitelabel.net/return"
    with pytest.raises(ValueError):
        billing._validate_redirect_url("https://evilwhitelabel.net/return", "return_url")

    monkeypatch.setenv("FLIGHTDECK_BILLING_ALLOW_LOCAL_REDIRECTS", "true")
    assert billing._validate_redirect_url("http://localhost:8080/billing", "return_url") == "http://localhost:8080/billing"
    assert billing._validate_redirect_url("http://127.0.0.1:8726/billing", "return_url") == "http://127.0.0.1:8726/billing"


def test_consolidated_billing_engine_delegation_and_modes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """backend/app.py delegates billing helpers, entitlement modes, and unified status assembly to backend/billing.py."""
    _init_temp_db(monkeypatch, tmp_path)
    assert flightdeck_app.is_billing_exempt_entity is billing.is_billing_exempt_entity
    assert flightdeck_app.is_strict_billing_enforcement_enabled is billing.is_strict_billing_enforcement_enabled
    assert flightdeck_app.stale_sync_grace_hours is billing.stale_sync_grace_hours

    tid = "tenant-unified-check"
    db.upsert_subscription(
        tid,
        "fieldit_pro",
        stripe_customer_id="cus_unified_1",
        stripe_subscription_id="sub_unified_1",
        status="active",
        seat_count=3,
        active_seats=1,
        provisioned=True,
        last_synced_at=db.utc_now(),
    )

    off_dec = billing.check_entitlement("FieldIT", tenant_id=tid, action="stage_mutation", mode="offline_grace")
    sync_dec = billing.check_entitlement("FieldIT", tenant_id=tid, action="mutation", mode="strict_sync")
    assert off_dec["allowed"] is True and off_dec["http_status"] == 200
    assert sync_dec["allowed"] is True and sync_dec["exempt"] is False

    snapshot = db.get_billing_status_snapshot(tid, billing_period=db.current_billing_period())
    admin_status = billing.get_billing_status(tenant_id=tid, entity="FieldIT", snapshot=snapshot, include_internal_avenues=True)
    tenant_status = billing.get_billing_status(tenant_id=tid, entity="FieldIT", snapshot=snapshot, include_internal_avenues=False)
    assert admin_status["entitled"] is True
    assert admin_status["entitlement"]["allowed"] is True
    assert admin_status["sync"]["source"] == db.storage_backend_name()
    assert "internal_avenues_exempt" in admin_status
    assert "internal_avenues_exempt" not in tenant_status

