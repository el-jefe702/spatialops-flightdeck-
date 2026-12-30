"""End-to-end tests for Stripe billing orchestration in n8n and local SQLite entitlement sync."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import io
import json
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
N8N_DIR = REPO_ROOT / "n8n"
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import app as backend_app  # noqa: E402
import db  # noqa: E402

billing = backend_app


class _CapturingHandler(backend_app.FlightDeckAPIHandler):
    """Minimal in-memory FlightDeckAPIHandler harness for testing GET and POST routes."""

    def __init__(self, path: str, headers: dict[str, str], raw_body: bytes = b"") -> None:
        self.path = path
        self.headers = dict(headers)  # type: ignore[assignment]
        if raw_body and "Content-Length" not in self.headers:
            self.headers["Content-Length"] = str(len(raw_body))
        self.rfile = io.BytesIO(raw_body)
        self.sent: list[tuple[int, Any]] = []
        self._last_status_code = 0

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self._last_status_code = code
        self.sent.append((code, payload))


def _setup_isolated_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "127.0.0.1")
    db.init_db()
    return db_path


def _post(path: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    hdrs = {"Content-Type": "application/json", "Content-Length": str(len(raw))}
    if headers:
        hdrs.update(headers)
    h = _CapturingHandler(path, hdrs, raw)
    h.do_POST()
    assert h.sent, f"No response sent for POST {path}"
    return h.sent[-1]


def _get(path: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    h = _CapturingHandler(path, headers or {})
    h.do_GET()
    assert h.sent, f"No response sent for GET {path}"
    return h.sent[-1]


def _run_code_node(js_code: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")
    harness = (
        "const inputItems = JSON.parse(process.argv[1]).map(j => ({ json: j }));\n"
        "const $input = { all: () => inputItems, first: () => inputItems[0] };\n"
        "const fn = new Function('$input', " + json.dumps(js_code) + ");\n"
        "const out = fn($input);\n"
        "process.stdout.write(JSON.stringify(out.map(x => x.json)));\n"
    )
    proc = subprocess.run(
        [node_bin, "-e", harness, json.dumps(items)],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def _load_wf(filename: str) -> dict[str, Any]:
    return json.loads((N8N_DIR / filename).read_text(encoding="utf-8"))


def _get_node(wf: dict[str, Any], name: str) -> dict[str, Any]:
    for node in wf["nodes"]:
        if node.get("name") == name:
            return node
    raise AssertionError(f"Node {name!r} not found in {wf.get('name')}")


def test_sqlite_billing_tables_and_seeded_plans(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    with db.get_conn() as conn:
        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        indexes = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
        }
    assert {"plans", "subscriptions", "usage_events", "billing_sync_events"}.issubset(tables)
    assert {
        "idx_subscriptions_status",
        "idx_usage_events_tenant_created",
        "idx_billing_sync_events_tenant",
    }.issubset(indexes)

    plans = db.list_plans()
    assert [p["plan_code"] for p in plans] == ["starter", "pro", "enterprise"]
    assert plans[0]["monthly_price_usd"] == 49.0


def test_internal_billing_sync_hmac_auth_replay_and_atomic_upsert(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    monkeypatch.delenv("FLIGHTDECK_BILLING_HMAC_SECRET", raising=False)

    payload = {
        "event_id": "evt_sync_001",
        "event_type": "checkout.session.completed",
        "tenant_id": "fieldit-default",
        "entity": "FieldIT",
        "plan_code": "pro",
        "status": "active",
        "stripe_customer_id": "cus_test_123",
        "stripe_subscription_id": "sub_test_123",
        "current_period_end": "2027-01-26T00:00:00Z",
    }

    # 1. Fail-closed when HMAC secret is not configured
    code, res = _post("/api/internal/billing/sync", payload)
    assert code == 503
    assert res["error"] == "billing_hmac_not_configured"

    secret = "whsec_dedicated_flightdeck_billing_secret_987"
    monkeypatch.setenv("FLIGHTDECK_BILLING_HMAC_SECRET", secret)
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "shared-api-token-should-not-work")

    # 2. Reject unsigned request even if shared API token is provided
    code, res = _post(
        "/api/internal/billing/sync",
        payload,
        headers={"Authorization": "Bearer shared-api-token-should-not-work"},
    )
    assert code == 401
    assert res["error"] == "missing_billing_signature"

    # 3. Reject invalid signature
    code, res = _post(
        "/api/internal/billing/sync",
        payload,
        headers={"X-Billing-Signature": f"t={int(time.time())},v1={'0' * 64}"},
    )
    assert code == 401
    assert res["error"] == "invalid_billing_signature"

    # 4. Reject stale timestamp
    raw_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    stale_ts = int(time.time()) - 900
    code, res = _post(
        "/api/internal/billing/sync",
        payload,
        headers={"X-Billing-Signature": billing.build_billing_hmac_header(secret, raw_bytes, stale_ts)},
    )
    assert code == 401
    assert res["error"] == "stale_billing_timestamp"

    # 5. Reject missing event_id even with valid HMAC signature
    no_eid_payload = {k: v for k, v in payload.items() if k != "event_id"}
    no_eid_raw = json.dumps(no_eid_payload, separators=(",", ":")).encode("utf-8")
    code, res = _post(
        "/api/internal/billing/sync",
        no_eid_payload,
        headers={"X-Billing-Signature": billing.build_billing_hmac_header(secret, no_eid_raw)},
    )
    assert code == 400
    assert res["error"] == "missing_event_id"

    # 6. Valid signed payload atomically updates plans & subscriptions
    sync_with_plan = dict(payload)
    sync_with_plan["plan"] = {
        "plan_code": "pro",
        "display_name": "FieldIT Pro",
        "monthly_price_usd": 149.0,
        "stripe_price_id": "price_live_pro_149",
        "max_matters": 50,
        "max_compiles_per_month": 200,
    }
    raw_valid = json.dumps(sync_with_plan, separators=(",", ":")).encode("utf-8")
    sig_valid = billing.build_billing_hmac_header(secret, raw_valid)
    code, res = _post(
        "/api/internal/billing/sync",
        sync_with_plan,
        headers={"X-Billing-Signature": sig_valid},
    )
    assert code == 200
    assert res["ok"] is True
    assert res["subscription"]["status"] == "active"
    assert res["subscription"]["stripe_customer_id"] == "cus_test_123"
    assert res["plan"]["stripe_price_id"] == "price_live_pro_149"

    # 7. Replay of same event_id is rejected with 409 and does not mutate state
    code, res = _post(
        "/api/internal/billing/sync",
        sync_with_plan,
        headers={"X-Billing-Signature": sig_valid},
    )
    assert code == 409
    assert res["error"] == "replayed_event_id"
    assert res["deduplicated"] is True


def test_offline_entitlement_quota_grace_and_internal_exemptions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    secret = "whsec_offline_gate_secret_123"
    monkeypatch.setenv("FLIGHTDECK_BILLING_HMAC_SECRET", secret)
    monkeypatch.setenv("FLIGHTDECK_BILLING_ENFORCE", "true")

    # Guarantee zero HTTP calls to n8n or Stripe during Stage 00-05 hot paths
    def _fail_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Stage 00-05 hot path attempted an external HTTP call!")

    monkeypatch.setattr(urllib.request, "urlopen", _fail_network)

    # 1. Internal avenues remain exempt even with no subscription
    for idx, ent in enumerate(("SpatialOps", "SLCreations", "Defiant Fungi"), start=1):
        code, res = _post(
            "/api/matters",
            {"matter_id": f"MAT-20261226-{idx:03d}", "entity": ent, "intake_summary": f"Internal {ent}"},
            headers={"X-Tenant-Id": "internal"},
        )
        assert code == 201, f"Internal avenue {ent} must remain exempt: {res}"

    # 2. Unsubscribed FieldIT tenant is blocked locally with 402
    code, res = _post(
        "/api/matters",
        {"matter_id": "MAT-20261226-101", "entity": "FieldIT", "intake_summary": "Rack install"},
        headers={"X-Tenant-Id": "fieldit-default"},
    )
    assert code == 402
    assert res["error"] == "subscription_required"

    # 3. Sync an active Starter plan with max_matters=1, max_compiles_per_month=1
    active_payload = {
        "event_id": "evt_quota_001",
        "event_type": "checkout.session.completed",
        "tenant_id": "fieldit-default",
        "entity": "FieldIT",
        "plan_code": "starter",
        "status": "active",
        "stripe_customer_id": "cus_quota_1",
        "plan": {
            "plan_code": "starter",
            "display_name": "FieldIT Starter",
            "monthly_price_usd": 49.0,
            "max_matters": 1,
            "max_compiles_per_month": 1,
        },
    }
    raw = json.dumps(active_payload, separators=(",", ":")).encode("utf-8")
    code, _ = _post(
        "/api/internal/billing/sync",
        active_payload,
        headers={"X-Billing-Signature": billing.build_billing_hmac_header(secret, raw)},
    )
    assert code == 200

    # 4. First FieldIT matter succeeds offline and logs usage_events in SQLite
    code, created = _post(
        "/api/matters",
        {"matter_id": "MAT-20261226-101", "entity": "FieldIT", "intake_summary": "Switch swap"},
        headers={"X-Tenant-Id": "fieldit-default"},
    )
    assert code == 201
    assert created["matter_id"] == "MAT-20261226-101"

    # 5. Second FieldIT matter hits local max_matters=1 quota -> 402
    code, blocked = _post(
        "/api/matters",
        {"matter_id": "MAT-20261226-102", "entity": "FieldIT-WhiteLabel", "intake_summary": "AP mount"},
        headers={"X-Tenant-Id": "fieldit-default"},
    )
    assert code == 402
    assert blocked["error"] == "quota_max_matters_exceeded"

    # 6. GET /api/billing/status reflects local SQLite state and usage
    code, status_res = _get("/api/billing/status?tenant_id=fieldit-default&entity=FieldIT")
    assert code == 200
    assert status_res["entitled"] is True
    assert status_res["status"] == "active"
    assert status_res["usage"]["active_fieldit_matters"] == 1
    assert status_res["usage"]["max_matters"] == 1

    # 7. Payment failure pushes past_due with future grace_until -> mutations allowed during grace
    future_grace = (dt.datetime.now(dt.UTC) + dt.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    past_due_ok = {
        "event_id": "evt_dunning_001",
        "event_type": "invoice.payment_failed",
        "tenant_id": "fieldit-default",
        "entity": "FieldIT",
        "plan_code": "starter",
        "status": "past_due",
        "grace_until": future_grace,
    }
    raw_pd = json.dumps(past_due_ok, separators=(",", ":")).encode("utf-8")
    code, _ = _post(
        "/api/internal/billing/sync",
        past_due_ok,
        headers={"X-Billing-Signature": billing.build_billing_hmac_header(secret, raw_pd)},
    )
    assert code == 200

    code, voice_ok = _post(
        "/api/stage01/voice",
        {"matter_id": "MAT-20261226-101", "transcript": "Install 24-port PoE switch"},
        headers={"X-Tenant-Id": "fieldit-default"},
    )
    assert code == 200
    assert voice_ok["status"] == "extracted"

    # 8. Expired grace_until blocks billable mutations with 402
    expired_grace = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    past_due_exp = {
        "event_id": "evt_dunning_002",
        "event_type": "invoice.payment_failed",
        "tenant_id": "fieldit-default",
        "entity": "FieldIT",
        "plan_code": "starter",
        "status": "past_due",
        "grace_until": expired_grace,
    }
    raw_exp = json.dumps(past_due_exp, separators=(",", ":")).encode("utf-8")
    code, _ = _post(
        "/api/internal/billing/sync",
        past_due_exp,
        headers={"X-Billing-Signature": billing.build_billing_hmac_header(secret, raw_exp)},
    )
    assert code == 200

    code, voice_blocked = _post(
        "/api/stage01/voice",
        {"matter_id": "MAT-20261226-101", "transcript": "Should be blocked after grace"},
        headers={"X-Tenant-Id": "fieldit-default"},
    )
    assert code == 402
    assert voice_blocked["error"] == "billing_grace_expired"

    # 9. Stale sync timestamp beyond FLIGHTDECK_BILLING_STALE_GRACE_HOURS blocks with 402
    monkeypatch.setenv("FLIGHTDECK_BILLING_STALE_GRACE_HOURS", "12")
    stale_ts = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    stale_active = {
        "event_id": "evt_stale_001",
        "event_type": "invoice.paid",
        "tenant_id": "fieldit-default",
        "entity": "FieldIT",
        "plan_code": "starter",
        "status": "active",
        "last_synced_at": stale_ts,
    }
    raw_stale = json.dumps(stale_active, separators=(",", ":")).encode("utf-8")
    code, _ = _post(
        "/api/internal/billing/sync",
        stale_active,
        headers={"X-Billing-Signature": billing.build_billing_hmac_header(secret, raw_stale)},
    )
    assert code == 200
    code, stale_blocked = _post(
        "/api/stage01/voice",
        {"matter_id": "MAT-20261226-101", "transcript": "Stale sync check"},
        headers={"X-Tenant-Id": "fieldit-default"},
    )
    assert code == 402
    assert stale_blocked["error"] == "billing_sync_stale"


def test_n8n_billing_workflows_static_guardrails_and_isolation() -> None:
    billing_files = {
        "WF_Billing_Checkout_Portal.json": "CMBEj0ILCA4a8fL6",
        "WF_Billing_Stripe_Webhook.json": "hj2jefXmYFGfx42l",
        "WF_Billing_Dunning.json": "r8ELpiTC8ZCc8KyA",
    }
    forbidden_tokens = (
        "gXO4TxzGWO2SBo5R",
        "7935209535",
        "8FHEu6TEkvLJurNu",
    )
    http_node_count = 0
    for fname, expected_id in billing_files.items():
        path = N8N_DIR / fname
        assert path.is_file(), f"Missing workflow file: {fname}"
        raw_text = path.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            assert token not in raw_text, f"Forbidden internal credential/target {token} found in {fname}"
        wf = json.loads(raw_text)
        assert wf["id"] == expected_id, f"{fname} must use canonical workflow ID {expected_id}"
        assert (wf.get("settings") or {}).get("errorWorkflow") == "51wm6aCPgbnUSRSC", (
            f"{fname} must wire settings.errorWorkflow to 51wm6aCPgbnUSRSC"
        )
        for node in wf["nodes"]:
            assert "credentials" not in node, f"{fname}:{node['name']} must not commit credentials"
            if node.get("type") == "n8n-nodes-base.code":
                js = str(node["parameters"]["jsCode"])
                assert "$input.item" not in js, f"Unsafe $input.item in {fname}:{node['name']}"
                assert "process.env" not in js, f"Forbidden process.env in {fname}:{node['name']}"
            if node.get("type") == "n8n-nodes-base.httpRequest":
                http_node_count += 1
                assert node.get("retryOnFail") is True, f"{fname}:{node['name']} missing retryOnFail=true"
                assert node.get("maxTries") == 3, f"{fname}:{node['name']} missing maxTries=3"
                params = node.get("parameters") or {}
                assert params.get("sendHeaders") is True, f"{fname}:{node['name']} missing sendHeaders=true"
                hdrs = (params.get("headerParameters") or {}).get("parameters") or []
                assert any(
                    str(h.get("name", "")).lower() == "accept"
                    and "application/json" in str(h.get("value", "")).lower()
                    for h in hdrs
                ), f"{fname}:{node['name']} missing Accept: application/json header"
    assert http_node_count == 5, f"Expected 5 billing HTTP Request nodes, found {http_node_count}"


def test_n8n_checkout_portal_stripe_webhook_dunning_and_wf03_routing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    stripe_secret = "whsec_test_stripe_signing_secret"
    fd_secret = "whsec_test_flightdeck_sync_secret"
    monkeypatch.setenv("FLIGHTDECK_BILLING_HMAC_SECRET", fd_secret)
    now_epoch = int(time.time())

    # 1. WF_Billing_Checkout_Portal: Checkout & Portal payload generation
    wf_cp = _load_wf("WF_Billing_Checkout_Portal.json")
    cp_js = _get_node(wf_cp, "Validate & Build Stripe Session Request")["parameters"]["jsCode"]

    [checkout_out] = _run_code_node(
        cp_js,
        [
            {
                "action": "checkout",
                "tenant_id": "fieldit-default",
                "entity": "FieldIT",
                "plan_code": "pro",
                "_price_pro": "price_pro_149",
                "_app_base_url": "https://flightdeck.example.com",
            }
        ],
    )
    assert checkout_out["ok"] is True
    assert checkout_out["action"] == "checkout"
    assert checkout_out["stripe_price_id"] == "price_pro_149"
    assert checkout_out["stripe_endpoint"] == "https://api.stripe.com/v1/checkout/sessions"
    assert checkout_out["stripe_form"]["metadata[tenant_id]"] == "fieldit-default"

    [portal_out] = _run_code_node(
        cp_js,
        [
            {
                "action": "portal",
                "tenant_id": "fieldit-default",
                "stripe_customer_id": "cus_portal_99",
                "_app_base_url": "https://flightdeck.example.com",
            }
        ],
    )
    assert portal_out["ok"] is True
    assert portal_out["action"] == "portal"
    assert portal_out["stripe_endpoint"] == "https://api.stripe.com/v1/billing_portal/sessions"
    assert portal_out["stripe_form"]["customer"] == "cus_portal_99"

    # 2. WF_Billing_Stripe_Webhook: Stripe-Signature verification + FlightDeck HMAC sync handoff
    wf_wh = _load_wf("WF_Billing_Stripe_Webhook.json")
    wh_js = _get_node(wf_wh, "Verify Stripe-Signature & Sign Sync Payload")["parameters"]["jsCode"]

    stripe_evt = {
        "id": "evt_stripe_e2e_001",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "customer": "cus_e2e_1",
                "subscription": "sub_e2e_1",
                "client_reference_id": "fieldit-default",
                "metadata": {"tenant_id": "fieldit-default", "entity": "FieldIT", "plan_code": "pro"},
            }
        },
    }
    raw_stripe_body = json.dumps(stripe_evt, separators=(",", ":"))
    good_sig = hmac.new(
        stripe_secret.encode("utf-8"),
        f"{now_epoch}.{raw_stripe_body}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    # Valid Stripe-Signature succeeds and produces a FlightDeck-signed sync request
    [wh_ok] = _run_code_node(
        wh_js,
        [
            {
                "headers": {"Stripe-Signature": f"t={now_epoch},v1={good_sig}"},
                "rawBody": raw_stripe_body,
                "body": stripe_evt,
                "_stripe_webhook_secret": stripe_secret,
                "_billing_hmac_secret": fd_secret,
                "_now_epoch": now_epoch,
            }
        ],
    )
    assert wh_ok["signature_valid"] is True
    assert wh_ok["status"] == "active"
    assert wh_ok["trigger_dunning"] is False
    assert "_stripe_webhook_secret" not in wh_ok
    assert "_billing_hmac_secret" not in wh_ok

    # Feed the exact output of WF_Billing_Stripe_Webhook directly into FlightDeck's sync handler!
    sync_raw_bytes = wh_ok["sync_body_raw"].encode("utf-8")
    sync_code, sync_res = billing.handle_internal_billing_sync(
        {"X-Billing-Signature": wh_ok["billing_signature"], "Idempotency-Key": wh_ok["event_id"]},
        sync_raw_bytes,
        json.loads(wh_ok["sync_body_raw"]),
        now=float(now_epoch),
    )
    assert sync_code == 200
    assert sync_res["subscription"]["plan_code"] == "pro"
    assert sync_res["subscription"]["status"] == "active"

    # Tampered Stripe-Signature is rejected with 401
    [wh_bad] = _run_code_node(
        wh_js,
        [
            {
                "headers": {"Stripe-Signature": f"t={now_epoch},v1={'f' * 64}"},
                "rawBody": raw_stripe_body,
                "body": stripe_evt,
                "_stripe_webhook_secret": stripe_secret,
                "_billing_hmac_secret": fd_secret,
                "_now_epoch": now_epoch,
            }
        ],
    )
    assert wh_bad["signature_valid"] is False
    assert wh_bad["http_code"] == 401

    # invoice.payment_failed triggers past_due + grace_until + dunning
    failed_evt = {
        "id": "evt_stripe_fail_001",
        "type": "invoice.payment_failed",
        "data": {
            "object": {
                "customer": "cus_e2e_1",
                "subscription": "sub_e2e_1",
                "attempt_count": 1,
                "customer_email": "ops@fieldit-customer.example",
                "hosted_invoice_url": "https://invoice.stripe.com/i/test_123",
                "subscription_details": {
                    "metadata": {"tenant_id": "fieldit-default", "entity": "FieldIT", "plan_code": "pro"}
                },
            }
        },
    }
    raw_fail = json.dumps(failed_evt, separators=(",", ":"))
    fail_sig = hmac.new(
        stripe_secret.encode("utf-8"),
        f"{now_epoch}.{raw_fail}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    [wh_fail] = _run_code_node(
        wh_js,
        [
            {
                "headers": {"Stripe-Signature": f"t={now_epoch},v1={fail_sig}"},
                "rawBody": raw_fail,
                "body": failed_evt,
                "_stripe_webhook_secret": stripe_secret,
                "_billing_hmac_secret": fd_secret,
                "_dunning_grace_hours": 72,
                "_now_epoch": now_epoch,
            }
        ],
    )
    assert wh_fail["signature_valid"] is True
    assert wh_fail["status"] == "past_due"
    assert wh_fail["trigger_dunning"] is True
    assert wh_fail["grace_until"]

    # 3. WF_Billing_Dunning: stages 1 -> 2 -> 3 transitions
    wf_dun = _load_wf("WF_Billing_Dunning.json")
    dun_js = _get_node(wf_dun, "Evaluate Dunning Stage & Build Reminder")["parameters"]["jsCode"]

    [dun1, dun2, dun3] = _run_code_node(
        dun_js,
        [
            {
                "tenant_id": "fieldit-default",
                "plan_code": "pro",
                "attempt_count": 1,
                "customer_email": "ops@fieldit-customer.example",
                "hosted_invoice_url": "https://invoice.stripe.com/i/test_123",
                "_billing_hmac_secret": fd_secret,
                "_billing_mailer_url": "https://mailer.example.test/v1/dunning",
                "_now_epoch": now_epoch,
            },
            {
                "tenant_id": "fieldit-default",
                "plan_code": "pro",
                "attempt_count": 2,
                "customer_email": "ops@fieldit-customer.example",
                "_billing_hmac_secret": fd_secret,
                "_billing_mailer_url": "https://mailer.example.test/v1/dunning",
                "_now_epoch": now_epoch,
            },
            {
                "tenant_id": "fieldit-default",
                "plan_code": "pro",
                "attempt_count": 3,
                "customer_email": "ops@fieldit-customer.example",
                "_billing_hmac_secret": fd_secret,
                "_billing_mailer_url": "https://mailer.example.test/v1/dunning",
                "_now_epoch": now_epoch,
            },
        ],
    )
    assert dun1["dunning_stage"] == "notice_24h"
    assert dun1["subscription_status"] == "past_due"
    assert dun1["notification_channel"] == "TRANSACTIONAL_BILLING_MAILER"
    assert dun2["dunning_stage"] == "warning_48h"
    assert dun3["dunning_stage"] == "final_suspension_72h"
    assert dun3["subscription_status"] == "unpaid"
    assert dun3["sync_to_flightdeck"] is True

    # Verify dunning sync signature is accepted by FlightDeck backend
    ok_sig, _, _ = billing.verify_billing_hmac_signature(
        {"X-Billing-Signature": dun3["billing_signature"]},
        dun3["sync_body_raw"].encode("utf-8"),
        now=float(now_epoch),
    )
    assert ok_sig is True

    # 4. WF_03_Rev_Invoicer routes FieldIT to Stripe billing instead of internal Gmail drafts
    guard_wf = _load_wf("WF_Common_Isolation_Guard.json")
    guard_js = _get_node(guard_wf, "Normalize & Enforce Fail-Closed Isolation")["parameters"]["jsCode"]
    wf03 = _load_wf("WF_03_Rev_Invoicer.json")
    wf03_js = _get_node(wf03, "Compute Invoice & Draft Payload")["parameters"]["jsCode"]

    guarded_fieldit = _run_code_node(
        guard_js,
        [
            {
                "matter_id": "MAT-20261226-201",
                "entity": "FieldIT",
                "mode": "MODE_2_CLOSEOUT",
                "gross_amount": 520,
                "to": "customer@fieldit-client.example",
                "create_gmail_draft": True,
                "tenant_id": "fieldit-default",
                "plan_code": "pro",
            }
        ],
    )
    [fieldit_inv] = _run_code_node(wf03_js, guarded_fieldit)
    assert fieldit_inv["is_fieldit_billing"] is True
    assert fieldit_inv["route_to_stripe_billing"] is True
    assert fieldit_inv["create_gmail_draft"] is False
    assert fieldit_inv["gmail_draft_blocked"] is True
    assert fieldit_inv["billing_route"] == "STRIPE_BILLING_WORKFLOW"
    assert fieldit_inv["email_policy"] == "EXTERNAL_TENANT_GMAIL_BLOCKED"


def test_n8n_billing_fail_closed_auth_stripe_form_and_subworkflow_wiring() -> None:
    now_epoch = int(time.time())
    fd_secret = "whsec_fail_closed_test_secret"

    # 1. WF_Billing_Checkout_Portal: headerAuth + fail-closed verifySignature when secret is empty
    wf_cp = _load_wf("WF_Billing_Checkout_Portal.json")
    wh_trigger = _get_node(wf_cp, "Webhook Trigger")
    assert wh_trigger["parameters"].get("authentication") == "headerAuth"

    cp_js = _get_node(wf_cp, "Validate & Build Stripe Session Request")["parameters"]["jsCode"]
    raw_body = json.dumps({"action": "checkout", "tenant_id": "fieldit-t1", "plan_code": "pro"})

    # Empty secret on webhook call MUST fail closed with 503 billing_hmac_not_configured
    [empty_secret_res] = _run_code_node(
        cp_js,
        [
            {
                "headers": {"content-type": "application/json"},
                "rawBody": raw_body,
                "body": json.loads(raw_body),
                "_billing_hmac_secret": "",
                "_now_epoch": now_epoch,
            }
        ],
    )
    assert empty_secret_res["ok"] is False
    assert empty_secret_res["http_code"] == 503
    assert empty_secret_res["error"] == "billing_hmac_not_configured"

    # Configured secret with missing or invalid X-Billing-Signature MUST fail closed with 401
    [missing_sig_res] = _run_code_node(
        cp_js,
        [
            {
                "headers": {"content-type": "application/json"},
                "rawBody": raw_body,
                "body": json.loads(raw_body),
                "_billing_hmac_secret": fd_secret,
                "_now_epoch": now_epoch,
            }
        ],
    )
    assert missing_sig_res["ok"] is False
    assert missing_sig_res["http_code"] == 401
    assert missing_sig_res["error"] == "invalid_billing_signature"

    [invalid_sig_res] = _run_code_node(
        cp_js,
        [
            {
                "headers": {"X-Billing-Signature": f"t={now_epoch},v1={'0' * 64}"},
                "rawBody": raw_body,
                "body": json.loads(raw_body),
                "_billing_hmac_secret": fd_secret,
                "_now_epoch": now_epoch,
            }
        ],
    )
    assert invalid_sig_res["ok"] is False
    assert invalid_sig_res["http_code"] == 401
    assert invalid_sig_res["error"] == "invalid_billing_signature"

    # Valid signature on webhook call succeeds and builds stripe_form with customer_email + entity metadata
    valid_sig = hmac.new(
        fd_secret.encode("utf-8"),
        f"{now_epoch}.{raw_body}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    [signed_ok] = _run_code_node(
        cp_js,
        [
            {
                "headers": {"X-Billing-Signature": f"t={now_epoch},v1={valid_sig}"},
                "rawBody": raw_body,
                "body": {
                    "action": "checkout",
                    "tenant_id": "fieldit-t1",
                    "entity": "FieldIT",
                    "plan_code": "pro",
                    "customer_email": "billing@fieldit.example",
                },
                "_billing_hmac_secret": fd_secret,
                "_now_epoch": now_epoch,
            }
        ],
    )
    assert signed_ok["ok"] is True
    assert signed_ok["stripe_form"]["subscription_data[metadata][entity]"] == "FieldIT"
    assert signed_ok["stripe_form"]["customer_email"] == "billing@fieldit.example"
    assert "customer" not in signed_ok["stripe_form"]

    # Verify Stripe Create Checkout Session HTTP node forwards stripe_form via URL-encoded string without empty keys
    checkout_http = _get_node(wf_cp, "Stripe Create Checkout Session")
    assert checkout_http["parameters"]["contentType"] == "form-urlencoded"
    assert checkout_http["parameters"]["specifyBody"] == "string"
    body_expr = str(checkout_http["parameters"]["body"]).strip()
    assert body_expr.startswith("={{") and body_expr.endswith("}}")
    inner_expr = body_expr[3:-2].strip()
    [encoded_res] = _run_code_node(
        f"const $json = $input.all()[0].json; return [{{ json: {{ encoded: ({inner_expr}) }} }}];",
        [signed_ok],
    )
    encoded_body = encoded_res["encoded"]
    assert "subscription_data%5Bmetadata%5D%5Bentity%5D=FieldIT" in encoded_body
    assert "customer_email=billing%40fieldit.example" in encoded_body
    assert "customer=" not in encoded_body

    # 2. WF_Billing_Stripe_Webhook: Preserve Dunning Context + mode=id + onError=continueRegularOutput
    wf_wh = _load_wf("WF_Billing_Stripe_Webhook.json")
    ctx_node = _get_node(wf_wh, "Preserve Dunning Context")
    assigned_names = {
        a["name"] for a in ctx_node["parameters"]["assignments"]["assignments"]
    }
    assert {
        "customer_email",
        "hosted_invoice_url",
        "attempt_count",
        "event_id",
        "tenant_id",
        "entity",
        "plan_code",
        "grace_until",
    }.issubset(assigned_names)

    # Trigger Dunning Workflow? true branch -> Preserve Dunning Context -> Invoke WF_Billing_Dunning
    assert wf_wh["connections"]["Trigger Dunning Workflow?"]["main"][0][0]["node"] == "Preserve Dunning Context"
    assert wf_wh["connections"]["Preserve Dunning Context"]["main"][0][0]["node"] == "Invoke WF_Billing_Dunning"

    inv_dun = _get_node(wf_wh, "Invoke WF_Billing_Dunning")
    assert inv_dun["parameters"]["workflowId"]["mode"] == "id"
    assert inv_dun["parameters"]["workflowId"]["value"] == "r8ELpiTC8ZCc8KyA"
    assert inv_dun.get("onError") == "continueRegularOutput"

    # Passing preserved dunning fields into WF_Billing_Dunning yields send_notification == True
    wf_dun = _load_wf("WF_Billing_Dunning.json")
    dun_js = _get_node(wf_dun, "Evaluate Dunning Stage & Build Reminder")["parameters"]["jsCode"]
    [dun_out] = _run_code_node(
        dun_js,
        [
            {
                "event_id": "evt_fail_999",
                "tenant_id": "fieldit-t1",
                "entity": "FieldIT",
                "plan_code": "pro",
                "grace_until": "2027-01-01T00:00:00Z",
                "attempt_count": 1,
                "customer_email": "billing@fieldit.example",
                "hosted_invoice_url": "https://invoice.stripe.com/i/999",
                "_billing_hmac_secret": fd_secret,
                "_billing_mailer_url": "https://mailer.example.test/v1/dunning",
                "_now_epoch": now_epoch,
            }
        ],
    )
    assert dun_out["send_notification"] is True
    assert dun_out["dunning_event_id"] == "evt_fail_999:dunning:1"
    assert dun_out["notification_payload"]["hosted_invoice_url"] == "https://invoice.stripe.com/i/999"

    # 3. WF_03_Rev_Invoicer: Invoke WF_Billing_Checkout_Portal by ID with continueErrorOutput -> 502
    wf03 = _load_wf("WF_03_Rev_Invoicer.json")
    inv_cp = _get_node(wf03, "Invoke WF_Billing_Checkout_Portal")
    assert inv_cp["parameters"]["workflowId"]["mode"] == "id"
    assert inv_cp["parameters"]["workflowId"]["value"] == "CMBEj0ILCA4a8fL6"
    assert inv_cp.get("onError") == "continueErrorOutput"
    err_targets = [c["node"] for c in wf03["connections"]["Invoke WF_Billing_Checkout_Portal"]["main"][1]]
    assert err_targets == ["Respond Billing Error (502)"]
    err_node = _get_node(wf03, "Respond Billing Error (502)")
    assert err_node["parameters"]["options"]["responseCode"] == 502


def test_n8n_checkout_validates_and_forwards_seats_and_guards_active_sub(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    wf_cp = _load_wf("WF_Billing_Checkout_Portal.json")
    cp_js = _get_node(wf_cp, "Validate & Build Stripe Session Request")["parameters"]["jsCode"]

    # Valid seat counts across Starter (1..2), Pro (1..10), Enterprise (1..50)
    pro_out: dict[str, Any] = {}
    for plan_code, seats in (("starter", 2), ("pro", 5), ("enterprise", 50)):
        [out] = _run_code_node(
            cp_js,
            [
                {
                    "action": "checkout",
                    "tenant_id": f"tenant_{plan_code}",
                    "entity": "FieldIT",
                    "plan_code": plan_code,
                    "seats": seats,
                }
            ],
        )
        assert out["ok"] is True
        assert out["seats"] == seats
        assert out["stripe_form"]["line_items[0][quantity]"] == str(seats)
        assert out["stripe_form"]["metadata[seat_count]"] == str(seats)
        assert out["stripe_form"]["subscription_data[metadata][seat_count]"] == str(seats)
        if plan_code == "pro":
            pro_out = out

    # Out-of-range seats rejected with 400
    for plan_code, bad_seats in (("starter", 3), ("pro", 0), ("pro", 11), ("enterprise", 51)):
        [err] = _run_code_node(
            cp_js,
            [
                {
                    "action": "checkout",
                    "tenant_id": "tenant_bad_seats",
                    "plan_code": plan_code,
                    "seats": bad_seats,
                }
            ],
        )
        assert err["ok"] is False
        assert err["http_code"] == 400
        assert err["error"] == "seat_count_out_of_range"

    # Verify HTTP Request node dynamically encodes seats from $json.stripe_form instead of hardcoded "1"
    http_node = _get_node(wf_cp, "Stripe Create Checkout Session")
    assert http_node["parameters"]["specifyBody"] == "string"
    body_expr = str(http_node["parameters"]["body"]).strip()
    assert body_expr.startswith("={{") and body_expr.endswith("}}")
    inner_expr = body_expr[3:-2].strip()
    [encoded_res] = _run_code_node(
        f"const $json = $input.all()[0].json; return [{{ json: {{ encoded: ({inner_expr}) }} }}];",
        [pro_out],
    )
    encoded_body = encoded_res["encoded"]
    assert "line_items%5B0%5D%5Bquantity%5D=5" in encoded_body
    assert "metadata%5Bseat_count%5D=5" in encoded_body
    assert "subscription_data%5Bmetadata%5D%5Bseat_count%5D=5" in encoded_body

    # Backend n8n bridge fails closed without HMAC secret, signs outbound requests when configured,
    # forwards seats, and blocks active subscribers with 409
    monkeypatch.setenv("N8N_BILLING_CHECKOUT_PORTAL_URL", "https://n8n.example.test/webhook/billing-checkout-portal")
    captured_payloads: list[dict[str, Any]] = []
    captured_requests: list[tuple[dict[str, str], bytes]] = []

    class _FakeResp:
        def read(self) -> bytes:
            return json.dumps({"ok": True, "url": "https://checkout.stripe.test/n8n_1", "session_id": "cs_n8n_1"}).encode("utf-8")

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
            return False

    def _fake_urlopen(req: urllib.request.Request, timeout: float = 10.0) -> _FakeResp:
        raw_req = req.data or b"{}"
        captured_payloads.append(json.loads(raw_req.decode("utf-8")))
        captured_requests.append(({k.lower(): v for k, v in req.header_items()}, raw_req))
        return _FakeResp()

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    # Unset FLIGHTDECK_BILLING_HMAC_SECRET must fail closed with 503 without calling n8n
    monkeypatch.delenv("FLIGHTDECK_BILLING_HMAC_SECRET", raising=False)
    monkeypatch.delenv("N8N_INTERNAL_SERVICE_TOKEN", raising=False)
    monkeypatch.delenv("N8N_WEBHOOK_TOKEN", raising=False)
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    code_503, res_503 = billing.request_n8n_billing_session(
        "checkout",
        {"tenant_id": "tenant_n8n_new", "plan_id": "fieldit_pro", "seats": 5},
        tenant_id="tenant_n8n_new",
    )
    assert code_503 == 503
    assert res_503["ok"] is False
    assert res_503["error"] == "billing_hmac_not_configured"
    assert len(captured_payloads) == 0

    # Unset N8N_INTERNAL_SERVICE_TOKEN and N8N_WEBHOOK_TOKEN must fail closed with 503
    monkeypatch.setenv("FLIGHTDECK_BILLING_HMAC_SECRET", "whsec_test_checkout_bridge_secret")
    code_no_tok, res_no_tok = billing.request_n8n_billing_session(
        "checkout",
        {"tenant_id": "tenant_n8n_new", "plan_id": "fieldit_pro", "seats": 5},
        tenant_id="tenant_n8n_new",
    )
    assert code_no_tok == 503
    assert res_no_tok["ok"] is False
    assert res_no_tok["error"] == "billing_n8n_token_not_configured"
    assert len(captured_payloads) == 0

    # Reusing FLIGHTDECK_API_TOKEN as outbound n8n bearer token must fail closed with 503
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "shared-inbound-api-token")
    monkeypatch.setenv("N8N_WEBHOOK_TOKEN", "shared-inbound-api-token")
    code_reuse_wh, res_reuse_wh = billing.request_n8n_billing_session(
        "checkout",
        {"tenant_id": "tenant_n8n_new", "plan_id": "fieldit_pro", "seats": 5},
        tenant_id="tenant_n8n_new",
    )
    assert code_reuse_wh == 503
    assert res_reuse_wh["ok"] is False
    assert res_reuse_wh["error"] == "billing_n8n_token_reuses_api_token"
    assert len(captured_payloads) == 0

    monkeypatch.setenv("N8N_INTERNAL_SERVICE_TOKEN", "shared-inbound-api-token")
    monkeypatch.setenv("N8N_WEBHOOK_TOKEN", "distinct-webhook-fallback-token")
    code_reuse_int, res_reuse_int = billing.request_n8n_billing_session(
        "checkout",
        {"tenant_id": "tenant_n8n_new", "plan_id": "fieldit_pro", "seats": 5},
        tenant_id="tenant_n8n_new",
    )
    assert code_reuse_int == 503
    assert res_reuse_int["ok"] is False
    assert res_reuse_int["error"] == "billing_n8n_token_reuses_api_token"
    assert len(captured_payloads) == 0

    # Fallback to N8N_WEBHOOK_TOKEN when N8N_INTERNAL_SERVICE_TOKEN is unset sends both Authorization and X-Billing-Signature
    monkeypatch.delenv("N8N_INTERNAL_SERVICE_TOKEN", raising=False)
    monkeypatch.setenv("N8N_WEBHOOK_TOKEN", "n8n-webhook-bearer-token-1")
    code_wh, res_wh = billing.request_n8n_billing_session(
        "checkout",
        {"tenant_id": "tenant_n8n_new", "plan_id": "fieldit_pro", "seats": 5},
        tenant_id="tenant_n8n_new",
    )
    assert code_wh == 200
    assert res_wh["ok"] is True
    wh_headers, wh_raw_bytes = captured_requests[-1]
    assert wh_headers.get("authorization") == "Bearer n8n-webhook-bearer-token-1"
    assert "x-billing-signature" in wh_headers
    wh_sig_ok, _, _ = billing.verify_billing_hmac_signature(
        {"X-Billing-Signature": wh_headers["x-billing-signature"]},
        wh_raw_bytes,
    )
    assert wh_sig_ok is True

    # N8N_INTERNAL_SERVICE_TOKEN takes precedence over N8N_WEBHOOK_TOKEN when both are set
    monkeypatch.setenv("N8N_INTERNAL_SERVICE_TOKEN", "n8n-internal-service-token-2")
    code, res = billing.request_n8n_billing_session(
        "checkout",
        {"tenant_id": "tenant_n8n_new", "plan_id": "fieldit_pro", "seats": 5},
        tenant_id="tenant_n8n_new",
    )
    assert code == 200
    assert res["ok"] is True
    assert captured_payloads[-1]["seats"] == 5
    assert captured_payloads[-1]["plan_code"] == "pro"
    req_headers, req_raw_bytes = captured_requests[-1]
    assert req_headers.get("authorization") == "Bearer n8n-internal-service-token-2"
    assert "x-billing-signature" in req_headers
    sig_ok, _, _ = billing.verify_billing_hmac_signature(
        {"X-Billing-Signature": req_headers["x-billing-signature"]},
        req_raw_bytes,
    )
    assert sig_ok is True

    # Active subscriber is rejected with 409 without calling n8n
    db.upsert_subscription(
        "tenant_n8n_active",
        "fieldit_starter",
        stripe_customer_id="cus_n8n_act",
        stripe_subscription_id="sub_n8n_act",
        status="active",
        provisioned=True,
    )
    prior_calls = len(captured_payloads)
    code_409, res_409 = billing.request_n8n_billing_session(
        "checkout",
        {"tenant_id": "tenant_n8n_active", "plan_id": "fieldit_pro", "seats": 5},
        tenant_id="tenant_n8n_active",
    )
    assert code_409 == 409
    assert res_409["error"] == "active_subscription_exists"
    assert len(captured_payloads) == prior_calls


def test_strict_billing_tenant_resolution_and_internal_sync_fail_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    secret = "whsec_strict_tenant_resolution_secret"
    monkeypatch.setenv("FLIGHTDECK_BILLING_HMAC_SECRET", secret)
    monkeypatch.setenv("FLIGHTDECK_BILLING_ENFORCE", "true")

    # 1. handle_internal_billing_sync rejects missing or invalid tenant_id with HTTP 400
    for bad_payload, expected_err in (
        ({"event_id": "evt_no_tid", "status": "active", "plan_code": "pro"}, "missing_tenant_id"),
        ({"event_id": "evt_blank_tid", "tenant_id": "   ", "status": "active", "plan_code": "pro"}, "missing_tenant_id"),
        ({"event_id": "evt_bad_tid", "tenant_id": "../evil", "status": "active", "plan_code": "pro"}, "invalid_tenant_id"),
    ):
        raw_bad = json.dumps(bad_payload, separators=(",", ":")).encode("utf-8")
        code_bad, res_bad = _post(
            "/api/internal/billing/sync",
            bad_payload,
            headers={"X-Billing-Signature": billing.build_billing_hmac_header(secret, raw_bad)},
        )
        assert code_bad == 400
        assert res_bad["error"] == expected_err

    # 2. Seed an active subscription for fieldit-default so falling back to it would wrongly allow access
    db.upsert_subscription("fieldit-default", "fieldit_pro", status="active", provisioned=True, last_synced_at=db.utc_now())

    # Admin omitting tenant_id and X-Tenant-Id under strict billing mode fails closed with HTTP 400
    code_missing, res_missing = _post(
        "/api/matters",
        {"matter_id": "MAT-20261227-801", "entity": "FieldIT", "intake_summary": "No tenant header"},
    )
    assert code_missing == 400
    assert res_missing["error"] == "missing_tenant_id"

    # 3. Non-admin FieldIT user omitting tenant_id & X-Tenant-Id is evaluated against principal.tenant_id (NOT fieldit-default)
    non_admin_principal = db.AuthPrincipal(
        user_id="user@tenant-beta.example",
        email="user@tenant-beta.example",
        tenant_id="tenant-beta",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT",),
        auth_method="api_key",
    )
    monkeypatch.setattr(db, "get_handler_principal", lambda _handler: non_admin_principal)

    code_402, res_402 = _post(
        "/api/matters",
        {"matter_id": "MAT-20261227-802", "entity": "FieldIT", "intake_summary": "Beta unsubscribed"},
    )
    assert code_402 == 402
    assert res_402["tenant_id"] == "tenant-beta"
    assert res_402["error"] == "subscription_required"

    # 4. Cross-tenant quota isolation: tenant-alpha having an active matter does NOT block tenant-beta (max_matters=1)
    db.upsert_subscription("tenant-alpha", "fieldit_starter", status="active", provisioned=True, last_synced_at=db.utc_now())
    db.upsert_subscription("tenant-beta", "fieldit_starter", status="active", provisioned=True, last_synced_at=db.utc_now())
    with db.get_conn() as conn:
        conn.execute("UPDATE plans SET max_matters = 1 WHERE plan_code = 'starter'")
        now_iso = db.utc_now()
        conn.execute(
            "INSERT OR IGNORE INTO tenants (tenant_id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
            ("tenant-alpha", "Tenant Alpha", now_iso, now_iso),
        )
        conn.execute(
            "INSERT OR IGNORE INTO tenants (tenant_id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
            ("tenant-beta", "Tenant Beta", now_iso, now_iso),
        )
        conn.execute(
            """
            INSERT INTO matters (matter_id, tenant_id, entity, archived, created_at, updated_at)
            VALUES ('MAT-20261227-803', 'tenant-alpha', 'FieldIT', 0, ?, ?)
            """,
            (now_iso, now_iso),
        )
        conn.commit()

    code_ok, res_ok = _post(
        "/api/matters",
        {"matter_id": "MAT-20261227-804", "entity": "FieldIT", "intake_summary": "Beta first matter"},
    )
    assert code_ok == 201, f"Tenant alpha's matter must not block tenant beta: {res_ok}"
    assert res_ok["matter_id"] == "MAT-20261227-804"


def test_n8n_checkout_portal_and_dunning_fail_closed() -> None:
    now_epoch = int(time.time())
    cp_raw = (N8N_DIR / "WF_Billing_Checkout_Portal.json").read_text(encoding="utf-8")
    dun_raw = (N8N_DIR / "WF_Billing_Dunning.json").read_text(encoding="utf-8")

    # Static regression assertions: no placeholder mailer URL or fieldit-default fallback
    assert "billing-mailer.invalid" not in dun_raw
    assert "fieldit-default" not in dun_raw
    assert "fieldit-default" not in cp_raw

    # 1. WF_Billing_Checkout_Portal fails closed when HMAC secret is unset on webhook requests
    wf_cp = json.loads(cp_raw)
    cp_js = _get_node(wf_cp, "Validate & Build Stripe Session Request")["parameters"]["jsCode"]

    [no_secret_out] = _run_code_node(
        cp_js,
        [
            {
                "headers": {},
                "body": {"action": "checkout", "tenant_id": "tenant-acme", "plan_code": "pro"},
                "_billing_hmac_secret": "",
                "_now_epoch": now_epoch,
            }
        ],
    )
    assert no_secret_out["ok"] is False
    assert no_secret_out["http_code"] == 503
    assert no_secret_out["error"] == "billing_hmac_not_configured"

    # Webhook with configured secret and valid signature still rejects missing tenant_id with 400
    secret = "whsec_cp_fail_closed_test"
    body_no_tid = json.dumps({"action": "checkout", "plan_code": "pro"}, separators=(",", ":"))
    good_sig = hmac.new(
        secret.encode("utf-8"),
        f"{now_epoch}.{body_no_tid}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    [no_tid_out] = _run_code_node(
        cp_js,
        [
            {
                "headers": {"X-Billing-Signature": f"t={now_epoch},v1={good_sig}"},
                "rawBody": body_no_tid,
                "body": {"action": "checkout", "plan_code": "pro"},
                "_billing_hmac_secret": secret,
                "_now_epoch": now_epoch,
            }
        ],
    )
    assert no_tid_out["ok"] is False
    assert no_tid_out["http_code"] == 400
    assert no_tid_out["error"] == "missing_tenant_id"

    # 2. WF_Billing_Dunning fails closed when BILLING_NOTIFICATION_WEBHOOK_URL or tenant_id is missing
    wf_dun = json.loads(dun_raw)
    dun_js = _get_node(wf_dun, "Evaluate Dunning Stage & Build Reminder")["parameters"]["jsCode"]

    [dun_no_tid, dun_no_mailer] = _run_code_node(
        dun_js,
        [
            {
                "plan_code": "pro",
                "attempt_count": 3,
                "customer_email": "ops@example.com",
                "_billing_hmac_secret": secret,
                "_billing_mailer_url": "https://mailer.example.test/v1/dunning",
                "_now_epoch": now_epoch,
            },
            {
                "tenant_id": "tenant-acme",
                "plan_code": "pro",
                "attempt_count": 3,
                "customer_email": "ops@example.com",
                "_billing_hmac_secret": secret,
                "_billing_mailer_url": "",
                "_now_epoch": now_epoch,
            },
        ],
    )
    assert dun_no_tid["ok"] is False
    assert dun_no_tid["http_code"] == 400
    assert dun_no_tid["error"] == "missing_tenant_id"
    assert dun_no_tid["send_notification"] is False
    assert dun_no_tid["sync_to_flightdeck"] is False

    assert dun_no_mailer["ok"] is False
    assert dun_no_mailer["http_code"] == 503
    assert dun_no_mailer["error"] == "billing_mailer_not_configured"
    assert dun_no_mailer["send_notification"] is False
    assert dun_no_mailer["sync_to_flightdeck"] is False


def test_n8n_billing_workflows_fail_closed_tenant_validation_and_normalization() -> None:
    now_epoch = int(time.time())
    stripe_secret = "whsec_tenant_validation_test_secret"
    fd_secret = "whsec_fd_tenant_validation_test_secret"

    # 1. Zero hardcoded 'fieldit-default' fallbacks in any billing workflow export
    for fname in (
        "WF_Billing_Stripe_Webhook.json",
        "WF_Billing_Checkout_Portal.json",
        "WF_Billing_Dunning.json",
    ):
        raw_text = (N8N_DIR / fname).read_text(encoding="utf-8")
        assert "fieldit-default" not in raw_text.lower(), f"{fname} must not contain 'fieldit-default'"

    # 2. WF_Billing_Stripe_Webhook graph wiring: Supported Billing Event? -> Valid Tenant ID? -> Sync / 400
    wf_wh = _load_wf("WF_Billing_Stripe_Webhook.json")
    wh_js = _get_node(wf_wh, "Verify Stripe-Signature & Sign Sync Payload")["parameters"]["jsCode"]
    supported_main = wf_wh["connections"]["Supported Billing Event?"]["main"]
    assert [e["node"] for e in supported_main[0]] == ["Valid Tenant ID?"]
    assert [e["node"] for e in supported_main[1]] == ["Respond Webhook OK (200)"]

    tenant_if_node = _get_node(wf_wh, "Valid Tenant ID?")
    tenant_if_main = wf_wh["connections"]["Valid Tenant ID?"]["main"]
    assert [e["node"] for e in tenant_if_main[0]] == ["Sync Entitlement to FlightDeck"]
    assert [e["node"] for e in tenant_if_main[1]] == ["Respond Invalid Tenant (400)"]

    respond_400 = _get_node(wf_wh, "Respond Invalid Tenant (400)")
    assert respond_400["type"] == "n8n-nodes-base.respondToWebhook"
    assert "400" in str(respond_400["parameters"]["options"]["responseCode"])
    assert "$json.error" in str(respond_400["parameters"]["responseBody"])

    def _sign_stripe(evt: dict[str, Any], *, sig_override: str | None = None) -> dict[str, Any]:
        raw_body = json.dumps(evt, separators=(",", ":"))
        sig_hex = hmac.new(
            stripe_secret.encode("utf-8"),
            f"{now_epoch}.{raw_body}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        sig_hdr = sig_override if sig_override is not None else f"t={now_epoch},v1={sig_hex}"
        [res] = _run_code_node(
            wh_js,
            [
                {
                    "headers": {"Stripe-Signature": sig_hdr},
                    "rawBody": raw_body,
                    "body": evt,
                    "_stripe_webhook_secret": stripe_secret,
                    "_billing_hmac_secret": fd_secret,
                    "_now_epoch": now_epoch,
                }
            ],
        )
        return res

    # 2a. Bad Stripe-Signature still returns 401 even when tenant_id is missing
    bad_sig_out = _sign_stripe(
        {"id": "evt_bad_sig", "type": "checkout.session.completed", "data": {"object": {}}},
        sig_override=f"t={now_epoch},v1={'0' * 64}",
    )
    assert bad_sig_out["signature_valid"] is False
    assert bad_sig_out["http_code"] == 401
    assert bad_sig_out["error"] == "invalid_stripe_signature"

    # 2b. Unsupported Stripe event without tenant_id is still ignored (HTTP 200 path)
    unsupported_out = _sign_stripe(
        {"id": "evt_charge_001", "type": "charge.succeeded", "data": {"object": {"id": "ch_123"}}}
    )
    assert unsupported_out["ok"] is True
    assert unsupported_out["signature_valid"] is True
    assert unsupported_out["ignored"] is True
    assert unsupported_out["trigger_dunning"] is False

    # 2c. Supported events with missing tenant_id return HTTP 400 missing_tenant_id and fail Valid Tenant ID?
    for evt_type in ("checkout.session.completed", "invoice.payment_failed"):
        missing_out = _sign_stripe(
            {
                "id": f"evt_missing_{evt_type}",
                "type": evt_type,
                "data": {"object": {"customer": "cus_no_tid", "metadata": {"tenant_id": "   "}}},
            }
        )
        assert missing_out["ok"] is False
        assert missing_out["signature_valid"] is True
        assert missing_out["ignored"] is False
        assert missing_out["tenant_valid"] is False
        assert missing_out["http_code"] == 400
        assert missing_out["error"] == "missing_tenant_id"
        assert missing_out["trigger_dunning"] is False

    # 2d. Supported events with malformed tenant_id return HTTP 400 invalid_tenant_id
    for bad_tid in ("../evil", "-leading-dash", "_leading_underscore", "has space", "a" * 65):
        invalid_out = _sign_stripe(
            {
                "id": "evt_bad_tid",
                "type": "checkout.session.completed",
                "data": {"object": {"customer": "cus_bad_tid", "metadata": {"tenant_id": bad_tid}}},
            }
        )
        assert invalid_out["ok"] is False
        assert invalid_out["signature_valid"] is True
        assert invalid_out["ignored"] is False
        assert invalid_out["tenant_valid"] is False
        assert invalid_out["http_code"] == 400
        assert invalid_out["error"] == "invalid_tenant_id"
        assert invalid_out["trigger_dunning"] is False

    # 2e. Mixed-case valid tenant_id is normalized to lowercase and passes Valid Tenant ID?
    mixed_out = _sign_stripe(
        {
            "id": "evt_mixed_tid",
            "type": "checkout.session.completed",
            "data": {"object": {"customer": "cus_mixed", "metadata": {"tenant_id": "Acme_Corp-01"}}},
        }
    )
    assert mixed_out["ok"] is True
    assert mixed_out["signature_valid"] is True
    assert mixed_out["ignored"] is False
    assert mixed_out["tenant_valid"] is True
    assert mixed_out["tenant_id"] == "acme_corp-01"
    assert mixed_out["sync_payload"]["tenant_id"] == "acme_corp-01"
    assert "tenant_valid === true" in json.dumps(tenant_if_node["parameters"])

    # 3. WF_Billing_Checkout_Portal enforces TENANT_ID_RE and lowercase normalization
    wf_cp = _load_wf("WF_Billing_Checkout_Portal.json")
    cp_js = _get_node(wf_cp, "Validate & Build Stripe Session Request")["parameters"]["jsCode"]

    for bad_tid in ("../evil", "-leading-dash", "has space", "a" * 65):
        [cp_err] = _run_code_node(
            cp_js,
            [{"action": "checkout", "tenant_id": bad_tid, "plan_code": "pro"}],
        )
        assert cp_err["ok"] is False
        assert cp_err["http_code"] == 400
        assert cp_err["error"] == "invalid_tenant_id"

    [cp_mixed_checkout, cp_mixed_portal] = _run_code_node(
        cp_js,
        [
            {"action": "checkout", "tenant_id": "Acme_Corp-01", "plan_code": "pro"},
            {"action": "portal", "tenant_id": "Acme_Corp-01", "stripe_customer_id": "cus_123"},
        ],
    )
    assert cp_mixed_checkout["ok"] is True
    assert cp_mixed_checkout["tenant_id"] == "acme_corp-01"
    assert cp_mixed_checkout["stripe_form"]["client_reference_id"] == "acme_corp-01"
    assert cp_mixed_checkout["stripe_form"]["metadata[tenant_id]"] == "acme_corp-01"
    assert cp_mixed_checkout["stripe_form"]["subscription_data[metadata][tenant_id]"] == "acme_corp-01"
    assert cp_mixed_portal["ok"] is True
    assert cp_mixed_portal["tenant_id"] == "acme_corp-01"

    # 4. WF_Billing_Dunning enforces TENANT_ID_RE and lowercase normalization
    wf_dun = _load_wf("WF_Billing_Dunning.json")
    dun_js = _get_node(wf_dun, "Evaluate Dunning Stage & Build Reminder")["parameters"]["jsCode"]

    for bad_tid in ("../evil", "-leading-dash", "has space", "a" * 65):
        [dun_err] = _run_code_node(
            dun_js,
            [
                {
                    "tenant_id": bad_tid,
                    "plan_code": "pro",
                    "attempt_count": 3,
                    "customer_email": "ops@example.com",
                    "_billing_hmac_secret": fd_secret,
                    "_billing_mailer_url": "https://mailer.example.test/v1/dunning",
                    "_now_epoch": now_epoch,
                }
            ],
        )
        assert dun_err["ok"] is False
        assert dun_err["http_code"] == 400
        assert dun_err["error"] == "invalid_tenant_id"
        assert dun_err["send_notification"] is False
        assert dun_err["sync_to_flightdeck"] is False

    [dun_mixed] = _run_code_node(
        dun_js,
        [
            {
                "tenant_id": "Acme_Corp-01",
                "plan_code": "pro",
                "attempt_count": 1,
                "customer_email": "ops@example.com",
                "_billing_hmac_secret": fd_secret,
                "_billing_mailer_url": "https://mailer.example.test/v1/dunning",
                "_now_epoch": now_epoch,
            }
        ],
    )
    assert dun_mixed["ok"] is True
    assert dun_mixed["tenant_id"] == "acme_corp-01"
    assert dun_mixed["sync_payload"]["tenant_id"] == "acme_corp-01"
    assert dun_mixed["notification_payload"]["tenant_id"] == "acme_corp-01"


def test_n8n_stripe_webhook_and_internal_sync_reconcile_matter_payment_without_touching_subscription(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    stripe_secret = "whsec_n8n_invoice_test_secret"
    fd_secret = "whsec_n8n_fd_sync_secret"
    monkeypatch.setenv("FLIGHTDECK_BILLING_HMAC_SECRET", fd_secret)
    now_epoch = int(time.time())

    # Seed existing SaaS subscription on acme-it that must never be overwritten by client invoice checkouts
    db.upsert_subscription(
        "acme-it",
        "fieldit_pro",
        stripe_customer_id="cus_pro_keep",
        stripe_subscription_id="sub_pro_keep",
        status="active",
        seat_count=4,
        active_seats=1,
        provisioned=True,
    )
    sub_before = db.get_subscription("acme-it")
    assert sub_before is not None

    mid = "MAT-20261228-201"
    db.create_matter("acme-it", matter_id=mid, entity="FieldIT", isolated=False)
    db.update_state(
        "acme-it",
        {
            "matter_id": mid,
            "pricing_tier": "FULL",
            "full_value_usd": 1200.0,
            "quote_usd": 1200.0,
            "deposit_type": "percent",
            "deposit_value": 25.0,
        },
    )

    wf_wh = _load_wf("WF_Billing_Stripe_Webhook.json")
    wh_js = _get_node(wf_wh, "Verify Stripe-Signature & Sign Sync Payload")["parameters"]["jsCode"]

    def _run_wh(evt: dict[str, Any]) -> dict[str, Any]:
        raw = json.dumps(evt, separators=(",", ":"))
        sig = hmac.new(
            stripe_secret.encode("utf-8"),
            f"{now_epoch}.{raw}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        [out] = _run_code_node(
            wh_js,
            [
                {
                    "headers": {"Stripe-Signature": f"t={now_epoch},v1={sig}"},
                    "rawBody": raw,
                    "body": evt,
                    "_stripe_webhook_secret": stripe_secret,
                    "_billing_hmac_secret": fd_secret,
                    "_now_epoch": now_epoch,
                }
            ],
        )
        return out

    # 1. Paid deposit invoice checkout -> emits dedicated matter_payment sync payload (no plan_code/status)
    dep_evt = {
        "id": "evt_n8n_inv_dep_1",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_n8n_dep_1",
                "mode": "payment",
                "payment_status": "paid",
                "client_reference_id": mid,
                "metadata": {
                    "tenant_id": "acme-it",
                    "matter_id": mid,
                    "payment_kind": "deposit",
                },
            }
        },
    }
    wh_dep = _run_wh(dep_evt)
    assert wh_dep["ok"] is True
    assert wh_dep["signature_valid"] is True
    assert wh_dep["ignored"] is False
    assert wh_dep["tenant_valid"] is True
    assert wh_dep["trigger_dunning"] is False
    assert "plan_code" not in wh_dep["sync_payload"]
    assert "status" not in wh_dep["sync_payload"]
    assert wh_dep["sync_payload"]["matter_payment"]["matter_id"] == mid
    assert wh_dep["sync_payload"]["matter_payment"]["payment_kind"] == "deposit"
    assert wh_dep["sync_payload"]["matter_payment"]["payment_status"] == "paid"

    sync_raw = wh_dep["sync_body_raw"].encode("utf-8")
    sync_code, sync_res = billing.handle_internal_billing_sync(
        {"X-Billing-Signature": wh_dep["billing_signature"], "Idempotency-Key": wh_dep["event_id"]},
        sync_raw,
        json.loads(wh_dep["sync_body_raw"]),
        now=float(now_epoch),
    )
    assert sync_code == 200
    assert sync_res["ok"] is True
    assert sync_res["applied"] is True
    assert sync_res["subscription"] is None
    assert sync_res["matter_payment"]["payment_status"] == "DEPOSIT_PAID"
    assert db.get_state("acme-it", mid)["payment_status"] == "DEPOSIT_PAID"
    assert db.get_subscription("acme-it") == sub_before

    # Replay same event_id -> 409 with no DB mutation
    rep_code, rep_res = billing.handle_internal_billing_sync(
        {"X-Billing-Signature": wh_dep["billing_signature"], "Idempotency-Key": wh_dep["event_id"]},
        sync_raw,
        json.loads(wh_dep["sync_body_raw"]),
        now=float(now_epoch),
    )
    assert rep_code == 409
    assert rep_res["error"] == "replayed_event_id"
    assert db.get_subscription("acme-it") == sub_before

    # 2. Unpaid invoice checkout -> ignored in n8n workflow
    unpaid_evt = {
        "id": "evt_n8n_inv_unpaid_1",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_n8n_unpaid_1",
                "mode": "payment",
                "payment_status": "unpaid",
                "client_reference_id": mid,
                "metadata": {
                    "tenant_id": "acme-it",
                    "matter_id": mid,
                    "payment_kind": "balance",
                },
            }
        },
    }
    wh_unpaid = _run_wh(unpaid_evt)
    assert wh_unpaid["ok"] is True
    assert wh_unpaid["ignored"] is True

    # 3. Missing metadata.tenant_id on invoice checkout -> fail closed with 400 (must not use client_reference_id as tenant)
    missing_tid_evt = {
        "id": "evt_n8n_inv_notenant_1",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_n8n_notenant_1",
                "mode": "payment",
                "payment_status": "paid",
                "client_reference_id": mid,
                "metadata": {
                    "matter_id": mid,
                    "payment_kind": "balance",
                },
            }
        },
    }
    wh_notenant = _run_wh(missing_tid_evt)
    assert wh_notenant["ok"] is False
    assert wh_notenant["tenant_valid"] is False
    assert wh_notenant["http_code"] == 400
    assert wh_notenant["error"] == "missing_tenant_id"

    # 4. Paid balance invoice checkout -> reconciles matter to PAID without mutating subscription
    bal_evt = {
        "id": "evt_n8n_inv_bal_1",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_n8n_bal_1",
                "mode": "payment",
                "payment_status": "paid",
                "client_reference_id": mid,
                "metadata": {
                    "tenant_id": "acme-it",
                    "matter_id": mid,
                    "payment_kind": "balance",
                },
            }
        },
    }
    wh_bal = _run_wh(bal_evt)
    assert wh_bal["ok"] is True
    assert wh_bal["ignored"] is False
    bal_code, bal_res = billing.handle_internal_billing_sync(
        {"X-Billing-Signature": wh_bal["billing_signature"], "Idempotency-Key": wh_bal["event_id"]},
        wh_bal["sync_body_raw"].encode("utf-8"),
        json.loads(wh_bal["sync_body_raw"]),
        now=float(now_epoch),
    )
    assert bal_code == 200
    assert bal_res["applied"] is True
    assert bal_res["matter_payment"]["payment_status"] == "PAID"
    st_final = db.get_state("acme-it", mid)
    assert st_final["payment_status"] == "PAID"
    assert st_final["paid_at"].endswith("Z")
    assert st_final["deposit_paid_at"].endswith("Z")
    assert db.get_subscription("acme-it") == sub_before


def test_n8n_billing_portal_forwards_flow_data_and_encodes_stripe_form() -> None:
    wf_cp = _load_wf("WF_Billing_Checkout_Portal.json")
    cp_js = _get_node(wf_cp, "Validate & Build Stripe Session Request")["parameters"]["jsCode"]

    # 1. Portal with flow_type='subscription_update' and non-empty stripe_subscription_id encodes flow_data
    [portal_update, portal_plain, portal_no_sub] = _run_code_node(
        cp_js,
        [
            {
                "action": "portal",
                "tenant_id": "acme-it",
                "stripe_customer_id": "cus_portal_123",
                "stripe_subscription_id": "sub_portal_456",
                "flow_type": " SUBSCRIPTION_UPDATE ",
                "return_url": "https://flightdeck.example.com/billing",
            },
            {
                "action": "portal",
                "tenant_id": "acme-it",
                "stripe_customer_id": "cus_portal_123",
                "stripe_subscription_id": "sub_portal_456",
                "return_url": "https://flightdeck.example.com/billing",
            },
            {
                "action": "portal",
                "tenant_id": "acme-it",
                "stripe_customer_id": "cus_portal_123",
                "stripe_subscription_id": "   ",
                "flow_type": "subscription_update",
                "return_url": "https://flightdeck.example.com/billing",
            },
        ],
    )
    assert portal_update["ok"] is True
    assert portal_update["stripe_form"] == {
        "customer": "cus_portal_123",
        "return_url": "https://flightdeck.example.com/billing",
        "flow_data[type]": "subscription_update",
        "flow_data[subscription_update][subscription]": "sub_portal_456",
    }

    assert portal_plain["ok"] is True
    assert portal_plain["stripe_form"] == {
        "customer": "cus_portal_123",
        "return_url": "https://flightdeck.example.com/billing",
    }
    assert "flow_data[type]" not in portal_plain["stripe_form"]

    assert portal_no_sub["ok"] is True
    assert portal_no_sub["stripe_form"] == {
        "customer": "cus_portal_123",
        "return_url": "https://flightdeck.example.com/billing",
    }
    assert "flow_data[type]" not in portal_no_sub["stripe_form"]

    # 2. Stripe Create Billing Portal Session HTTP node uses specifyBody='string' with URL-encoded $json.stripe_form
    portal_http = _get_node(wf_cp, "Stripe Create Billing Portal Session")
    assert portal_http["parameters"]["contentType"] == "form-urlencoded"
    assert portal_http["parameters"]["specifyBody"] == "string"
    assert "bodyParameters" not in portal_http["parameters"]
    body_expr = str(portal_http["parameters"]["body"]).strip()
    assert body_expr.startswith("={{") and body_expr.endswith("}}")
    inner_expr = body_expr[3:-2].strip()

    [encoded_update, encoded_plain] = _run_code_node(
        f"return $input.all().map((item) => {{ const $json = item.json; return {{ json: {{ encoded: ({inner_expr}) }} }}; }});",
        [portal_update, portal_plain],
    )
    assert "customer=cus_portal_123" in encoded_update["encoded"]
    assert "return_url=https%3A%2F%2Fflightdeck.example.com%2Fbilling" in encoded_update["encoded"]
    assert "flow_data%5Btype%5D=subscription_update" in encoded_update["encoded"]
    assert "flow_data%5Bsubscription_update%5D%5Bsubscription%5D=sub_portal_456" in encoded_update["encoded"]

    assert "customer=cus_portal_123" in encoded_plain["encoded"]
    assert "flow_data" not in encoded_plain["encoded"]
