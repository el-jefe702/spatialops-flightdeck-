"""Tests for Stage 03 Mode 2 matter payment status tracking and Stripe payment links."""
from __future__ import annotations

import json
import sqlite3
import sys
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import billing  # noqa: E402
import db  # noqa: E402
import doc_helpers  # noqa: E402
import integrations  # noqa: E402
import routes_stage02c_04  # noqa: E402
import typst_runner  # noqa: E402


class FakeHandler:
    def __init__(self, tenant_id: str = "internal") -> None:
        self.path = ""
        self.headers: dict[str, str] = {"X-Tenant-Id": tenant_id}
        self.payload: Any = None
        self.status_code: int | None = None

    def _send_json(self, status_code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = status_code
        self.payload = payload


class _FakeUrlopenResp:
    def __init__(self, payload: dict[str, Any], status: int = 200) -> None:
        self._raw = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeUrlopenResp":
        return self

    def __exit__(self, *args: Any) -> bool:
        return False


@pytest.fixture
def isolated_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(doc_helpers, "DATA_DIR", str(data_dir), raising=False)
    db.init_db()
    return data_dir


def _stub_typst_and_gmail(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_compile(
        typ_path: str,
        pdf_path: str,
        entity: str,
        **kwargs: Any,
    ) -> typst_runner.TypstCompileResult:
        Path(pdf_path).write_bytes(b"%PDF-1.4\n%fake-invoice\n")
        return typst_runner.TypstCompileResult(
            typst_version="0.15.1",
            entity=entity,
            exit_code=0,
            pdf_path=pdf_path,
            pdf_bytes=22,
            pdf_sha256="a" * 64,
            warnings=[],
            warning_count=0,
        )

    monkeypatch.setattr(typst_runner, "compile_typst", fake_compile)
    monkeypatch.setattr(
        integrations,
        "create_gmail_draft",
        lambda draft_payload, uri: {"mode": "local_stub", "status": "STAGED"},
    )


def _seed_stage03m2_ready_matter(
    tenant_id: str,
    matter_id: str,
    *,
    entity: str = "SpatialOps",
    isolated: bool = False,
    deposit_type: str = "percent",
    deposit_value: float = 0.0,
) -> dict[str, Any]:
    db.create_matter(
        tenant_id,
        matter_id=matter_id,
        entity=entity,
        isolated=isolated,
        nickname="Payment Test Matter",
    )
    return db.update_state(
        tenant_id,
        {
            "matter_id": matter_id,
            "pricing_tier": "FULL",
            "full_value_usd": 1000.0,
            "quote_usd": 1000.0,
            "deposit_type": deposit_type,
            "deposit_value": deposit_value,
            "client_name": "Jordan Rivera",
            "client_email": "jordan@example.com",
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
        },
        allow_quote_approval=True,
    )


def test_legacy_db_migrates_payment_columns_with_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Existing SQLite databases migrate cleanly and populate default payment columns."""
    db.reset_init_state()
    data_dir = tmp_path / "legacy_payment_db"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"

    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE matters (
            matter_id TEXT PRIMARY KEY,
            revision TEXT NOT NULL DEFAULT 'v1.1',
            entity TEXT NOT NULL DEFAULT 'SpatialOps',
            isolated INTEGER NOT NULL DEFAULT 1,
            selected_stage TEXT NOT NULL DEFAULT '03-m1',
            frozen_release INTEGER NOT NULL DEFAULT 0,
            pricing_tier TEXT NOT NULL DEFAULT 'PARTNER_25',
            full_value_usd REAL NOT NULL DEFAULT 4800.0,
            overhead_floor_usd REAL NOT NULL DEFAULT 1420.0,
            quote_usd REAL NOT NULL DEFAULT 3600.0,
            quote_breakdown TEXT NOT NULL DEFAULT '',
            webhook_queue_count INTEGER NOT NULL DEFAULT 4,
            idempotency_locked INTEGER NOT NULL DEFAULT 1,
            nickname TEXT NOT NULL DEFAULT '',
            intake_summary TEXT NOT NULL DEFAULT '',
            discovery_json TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT '2026-12-20T00:00:00Z',
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO matters (matter_id, entity, nickname, updated_at) VALUES (?, ?, ?, ?)",
        ("MAT-20261226-001", "SpatialOps", "Legacy Invoice", "2026-12-26T00:00:00Z"),
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    db.init_db()

    with db.get_conn() as c:
        cols = {row["name"] for row in c.execute("PRAGMA table_info(matters)").fetchall()}
        for col in ("payment_status", "payment_link_url", "deposit_paid_at", "paid_at"):
            assert col in cols

    state = db.get_state("internal", "MAT-20261226-001")
    assert state["payment_status"] == "UNPAID"
    assert state["payment_link_url"] == ""
    assert state["deposit_paid_at"] == ""
    assert state["paid_at"] == ""


def test_payment_status_endpoint_transitions_timestamps_and_audit_events(
    isolated_db: Path,
) -> None:
    """POST /api/stage03m2/payment-status persists status, timestamps, and timeline events."""
    mid = "MAT-20261227-010"
    _seed_stage03m2_ready_matter("internal", mid, deposit_type="percent", deposit_value=50.0)

    # Invalid status -> 400
    h_bad = FakeHandler("internal")
    routes_stage02c_04.handle_post_stage02c_04(
        h_bad,
        "/api/stage03m2/payment-status",
        {"matter_id": mid, "payment_status": "OVERDUE"},
    )
    assert h_bad.status_code == 400
    assert h_bad.payload["error"] == "invalid_payment_status"

    # Mark DEPOSIT_PAID
    h_dep = FakeHandler("internal")
    routes_stage02c_04.handle_post_stage02c_04(
        h_dep,
        "/api/stage03m2/payment-status",
        {"matter_id": mid, "payment_status": "DEPOSIT_PAID", "note": "Check #1042"},
    )
    assert h_dep.status_code == 200
    assert h_dep.payload["payment_status"] == "DEPOSIT_PAID"
    assert h_dep.payload["deposit_paid_at"].endswith("Z")
    assert h_dep.payload["paid_at"] == ""
    dep_ts = h_dep.payload["deposit_paid_at"]
    assert any("DEPOSIT_PAID" in ev["msg"] and "Check #1042" in ev["msg"] for ev in h_dep.payload["state"]["events"])

    # Mark PAID
    h_paid = FakeHandler("internal")
    routes_stage02c_04.handle_post_stage02c_04(
        h_paid,
        "/api/stage03m2/payment-status",
        {"matter_id": mid, "payment_status": "PAID"},
    )
    assert h_paid.status_code == 200
    assert h_paid.payload["payment_status"] == "PAID"
    assert h_paid.payload["deposit_paid_at"] == dep_ts
    assert h_paid.payload["paid_at"].endswith("Z")
    assert any("payment status updated to PAID" in ev["msg"] for ev in h_paid.payload["state"]["events"])

    # Reload from SQLite
    reloaded = db.get_state("internal", mid)
    assert reloaded["payment_status"] == "PAID"
    assert reloaded["paid_at"] == h_paid.payload["paid_at"]

    # Reset to UNPAID clears timestamps
    h_reset = FakeHandler("internal")
    routes_stage02c_04.handle_post_stage02c_04(
        h_reset,
        "/api/stage03m2/payment-status",
        {"matter_id": mid, "payment_status": "UNPAID"},
    )
    assert h_reset.status_code == 200
    assert h_reset.payload["payment_status"] == "UNPAID"
    assert h_reset.payload["deposit_paid_at"] == ""
    assert h_reset.payload["paid_at"] == ""

    # Cross-tenant isolation: another tenant gets 404
    h_other = FakeHandler("acme-it")
    routes_stage02c_04.handle_post_stage02c_04(
        h_other,
        "/api/stage03m2/payment-status",
        {"matter_id": mid, "payment_status": "PAID"},
    )
    assert h_other.status_code == 404


def test_stage03m2_invoice_generates_stripe_payment_link_for_deposit_and_total(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When Stripe is configured on an internal non-isolated matter, invoice embeds payment URL."""
    _stub_typst_and_gmail(monkeypatch)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_internal_key")

    captured: list[tuple[str, str, dict[str, list[str]]]] = []

    def fake_urlopen(req: Any, timeout: float = 15.0) -> _FakeUrlopenResp:
        body_qs = urllib.parse.parse_qs((req.data or b"").decode("utf-8"))
        auth_hdr = req.get_header("Authorization") or ""
        captured.append((req.full_url, auth_hdr, body_qs))
        return _FakeUrlopenResp(
            {"id": "cs_test_123", "url": "https://checkout.stripe.com/c/pay/cs_test_123"}
        )

    monkeypatch.setattr(billing.urllib.request, "urlopen", fake_urlopen)

    # 1. With 25% deposit ($250.00 of $1,000.00) -> charges deposit_due (25000 cents)
    mid_dep = "MAT-20261227-020"
    _seed_stage03m2_ready_matter("internal", mid_dep, isolated=False, deposit_type="percent", deposit_value=25.0)
    h1 = FakeHandler("internal")
    routes_stage02c_04.handle_post_stage02c_04(
        h1,
        "/api/stage03m2/invoice",
        {
            "matter_id": mid_dep,
            "include_payment_link": True,
            "payment_success_url": "https://flightdeck.example.com/?payment=success",
            "payment_cancel_url": "https://flightdeck.example.com/?payment=canceled",
        },
    )
    assert h1.status_code == 200
    assert h1.payload["payment_status"] == "UNPAID"
    assert h1.payload["payment_link_url"] == "https://checkout.stripe.com/c/pay/cs_test_123"
    assert h1.payload["payment_link"]["ok"] is True
    assert h1.payload["draft"]["mode"] == "PLAIN_TEXT"
    assert h1.payload["draft"]["auto_send"] is False
    assert h1.payload["draft"]["messages_send_disabled"] is True
    assert "https://checkout.stripe.com/c/pay/cs_test_123" in h1.payload["draft"]["body"]
    assert db.get_state("internal", mid_dep)["payment_link_url"] == "https://checkout.stripe.com/c/pay/cs_test_123"

    assert len(captured) == 1
    url, auth_hdr, qs = captured[0]
    assert url.endswith("/v1/checkout/sessions")
    assert auth_hdr == "Bearer sk_test_internal_key"
    assert qs["line_items[0][price_data][unit_amount]"] == ["25000"]
    assert qs["metadata[tenant_id]"] == ["internal"]
    assert qs["metadata[matter_id]"] == [mid_dep]
    assert qs["metadata[payment_kind]"] == ["deposit"]

    # 2. Without deposit -> charges net_total (100000 cents)
    mid_full = "MAT-20261227-021"
    _seed_stage03m2_ready_matter("internal", mid_full, isolated=False, deposit_type="percent", deposit_value=0.0)
    h2 = FakeHandler("internal")
    routes_stage02c_04.handle_post_stage02c_04(
        h2,
        "/api/stage03m2/invoice",
        {
            "matter_id": mid_full,
            "include_payment_link": True,
            "payment_success_url": "https://flightdeck.example.com/?payment=success",
            "payment_cancel_url": "https://flightdeck.example.com/?payment=canceled",
        },
    )
    assert h2.status_code == 200
    assert len(captured) == 2
    assert captured[1][2]["line_items[0][price_data][unit_amount]"] == ["100000"]
    assert captured[1][2]["metadata[payment_kind]"] == ["full"]


def test_stage03m2_invoice_graceful_fallback_when_stripe_missing_or_isolated(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing STRIPE_SECRET_KEY or [CLIENT-ISOLATED] skips Stripe without blocking invoice staging."""
    _stub_typst_and_gmail(monkeypatch)
    remote_calls = 0

    def fail_if_called(req: Any, timeout: float = 15.0) -> Any:
        nonlocal remote_calls
        remote_calls += 1
        raise AssertionError("Stripe API must not be called when unconfigured or isolated")

    monkeypatch.setattr(billing.urllib.request, "urlopen", fail_if_called)

    # Case A: STRIPE_SECRET_KEY missing on non-isolated matter
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    mid_unconf = "MAT-20261227-030"
    _seed_stage03m2_ready_matter("internal", mid_unconf, isolated=False)
    h1 = FakeHandler("internal")
    routes_stage02c_04.handle_post_stage02c_04(
        h1,
        "/api/stage03m2/invoice",
        {"matter_id": mid_unconf, "include_payment_link": True},
    )
    assert h1.status_code == 200
    assert h1.payload["status"] == "DRAFT_STAGED"
    assert h1.payload["payment_link"]["status"] == "UNCONFIGURED"
    assert h1.payload["payment_link_url"] == ""
    assert remote_calls == 0

    # Case B: [CLIENT-ISOLATED] active even when STRIPE_SECRET_KEY is configured
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_internal_key")
    mid_iso = "MAT-20261227-031"
    _seed_stage03m2_ready_matter("internal", mid_iso, isolated=True)
    h2 = FakeHandler("internal")
    routes_stage02c_04.handle_post_stage02c_04(
        h2,
        "/api/stage03m2/invoice",
        {"matter_id": mid_iso, "include_payment_link": True},
    )
    assert h2.status_code == 200
    assert h2.payload["status"] == "DRAFT_STAGED"
    assert h2.payload["payment_link"]["status"] == "SKIPPED_ISOLATED"
    assert h2.payload["gmail"]["mode"] == "blocked_client_isolated"
    assert remote_calls == 0


def test_stage03m2_invoice_whitelabel_brand_and_stripe_credential_isolation(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FieldIT white-label tenants never use parent Stripe keys and scrub parent brand strings."""
    _stub_typst_and_gmail(monkeypatch)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_parent_spatialops_secret")
    monkeypatch.delenv("STRIPE_SECRET_KEY_TENANT_ACME_IT", raising=False)

    calls: list[tuple[str, dict[str, list[str]]]] = []

    def fake_urlopen(req: Any, timeout: float = 15.0) -> _FakeUrlopenResp:
        auth_hdr = req.get_header("Authorization") or ""
        qs = urllib.parse.parse_qs((req.data or b"").decode("utf-8"))
        calls.append((auth_hdr, qs))
        return _FakeUrlopenResp(
            {"id": "cs_tenant_999", "url": "https://checkout.stripe.com/c/pay/cs_tenant_999"}
        )

    monkeypatch.setattr(billing.urllib.request, "urlopen", fake_urlopen)

    mid_wl = "MAT-20261227-040"
    _seed_stage03m2_ready_matter("acme-it", mid_wl, entity="SpatialOps", isolated=False)
    db.update_state("acme-it", {"matter_id": mid_wl, "nickname": "SpatialOps Field Audit"})

    # Without tenant-scoped key -> parent key MUST be blocked
    h_blocked = FakeHandler("acme-it")
    routes_stage02c_04.handle_post_stage02c_04(
        h_blocked,
        "/api/stage03m2/invoice",
        {"matter_id": mid_wl, "white_label": True, "include_payment_link": True},
    )
    assert h_blocked.status_code == 200
    assert h_blocked.payload["status"] == "DRAFT_STAGED"
    assert h_blocked.payload["payment_link"]["status"] == "BLOCKED_WHITE_LABEL"
    assert h_blocked.payload["payment_link_url"] == ""
    assert "SpatialOps" not in h_blocked.payload["draft"]["subject"]
    assert "SpatialOps" not in h_blocked.payload["draft"]["body"]
    assert len(calls) == 0

    # With tenant-scoped key -> uses tenant key only
    monkeypatch.setenv("STRIPE_SECRET_KEY_TENANT_ACME_IT", "sk_test_acme_tenant_only")
    h_allowed = FakeHandler("acme-it")
    routes_stage02c_04.handle_post_stage02c_04(
        h_allowed,
        "/api/stage03m2/invoice",
        {
            "matter_id": mid_wl,
            "white_label": True,
            "include_payment_link": True,
            "payment_success_url": "https://acme.example.com/?payment=success",
            "payment_cancel_url": "https://acme.example.com/?payment=canceled",
        },
    )
    assert h_allowed.status_code == 200
    assert h_allowed.payload["payment_link"]["ok"] is True
    assert h_allowed.payload["payment_link_url"] == "https://checkout.stripe.com/c/pay/cs_tenant_999"
    assert "https://checkout.stripe.com/c/pay/cs_tenant_999" in h_allowed.payload["draft"]["body"]
    assert "SpatialOps" not in h_allowed.payload["draft"]["body"]
    assert len(calls) == 1
    assert calls[0][0] == "Bearer sk_test_acme_tenant_only"
    assert "SpatialOps" not in calls[0][1]["line_items[0][price_data][product_data][name]"][0]


def test_stage03_html_and_js_payment_controls_contract() -> None:
    """Stage 03 Mode 2 HTML and JS expose payment status badge, link toggle, URL copy, and manual controls."""
    html = (
        REPO_ROOT
        / "stitch_spatialops_flightdeck_dashboard"
        / "stage_03_rev_invoicer_mode_1_mode_2"
        / "code.html"
    ).read_text(encoding="utf-8")
    core_js = (
        REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-core.js"
    ).read_text(encoding="utf-8")
    actions_js = (
        REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-actions.js"
    ).read_text(encoding="utf-8")

    for elem_id in (
        "fd-m2-payment-status-badge",
        "fd-m2-payment-timestamp",
        "fd-s03m2-include-payment-link",
        "fd-m2-payment-link-url",
        "fd-m2-copy-payment-link-btn",
        "fd-s03m2-mark-deposit-btn",
        "fd-s03m2-mark-paid-btn",
        "fd-s03m2-mark-unpaid-btn",
    ):
        assert elem_id in html, f"Missing element {elem_id} in Stage 03 HTML"

    assert "function refreshStage03PaymentUI" in core_js
    assert "include_payment_link" in actions_js
    assert "payment_success_url" in actions_js
    assert "payment_cancel_url" in actions_js
    assert "/api/stage03m2/payment-status" in actions_js


def test_stage03m2_invoice_state_aware_balance_link_and_paid_skip(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /api/stage03m2/invoice selects deposit, balance, or skips when PAID based on payment_status."""
    _stub_typst_and_gmail(monkeypatch)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_internal_key")

    captured: list[dict[str, list[str]]] = []

    def fake_urlopen(req: Any, timeout: float = 15.0) -> _FakeUrlopenResp:
        qs = urllib.parse.parse_qs((req.data or b"").decode("utf-8"))
        captured.append(qs)
        idx = len(captured)
        return _FakeUrlopenResp(
            {"id": f"cs_test_state_{idx}", "url": f"https://checkout.stripe.com/c/pay/cs_test_state_{idx}"}
        )

    monkeypatch.setattr(billing.urllib.request, "urlopen", fake_urlopen)

    mid = "MAT-20261228-050"
    _seed_stage03m2_ready_matter("internal", mid, isolated=False, deposit_type="percent", deposit_value=25.0)

    # 1. UNPAID with 25% deposit ($250 deposit / $750 balance) -> deposit link + Pay Online (Deposit)
    h_unpaid = FakeHandler("internal")
    routes_stage02c_04.handle_post_stage02c_04(
        h_unpaid,
        "/api/stage03m2/invoice",
        {
            "matter_id": mid,
            "include_payment_link": True,
            "payment_success_url": "https://flightdeck.example.com/?payment=success",
            "payment_cancel_url": "https://flightdeck.example.com/?payment=canceled",
        },
    )
    assert h_unpaid.status_code == 200
    assert len(captured) == 1
    assert captured[0]["line_items[0][price_data][unit_amount]"] == ["25000"]
    assert captured[0]["metadata[payment_kind]"] == ["deposit"]
    assert "Pay Online (Deposit): https://checkout.stripe.com/c/pay/cs_test_state_1" in h_unpaid.payload["draft"]["body"]

    # 2. Mark DEPOSIT_PAID -> invoice link charges balance_due ($750) with payment_kind="balance" and Pay Online (Balance)
    h_mark_dep = FakeHandler("internal")
    routes_stage02c_04.handle_post_stage02c_04(
        h_mark_dep,
        "/api/stage03m2/payment-status",
        {"matter_id": mid, "payment_status": "DEPOSIT_PAID"},
    )
    assert h_mark_dep.status_code == 200

    h_bal = FakeHandler("internal")
    routes_stage02c_04.handle_post_stage02c_04(
        h_bal,
        "/api/stage03m2/invoice",
        {
            "matter_id": mid,
            "include_payment_link": True,
            "payment_success_url": "https://flightdeck.example.com/?payment=success",
            "payment_cancel_url": "https://flightdeck.example.com/?payment=canceled",
        },
    )
    assert h_bal.status_code == 200
    assert h_bal.payload["payment_status"] == "DEPOSIT_PAID"
    assert h_bal.payload["payment_link"]["ok"] is True
    assert h_bal.payload["payment_link"]["payment_kind"] == "balance"
    assert len(captured) == 2
    assert captured[1]["line_items[0][price_data][unit_amount]"] == ["75000"]
    assert captured[1]["metadata[payment_kind]"] == ["balance"]
    assert "(Balance)" in captured[1]["line_items[0][price_data][product_data][name]"][0]
    assert "Pay Online (Balance): https://checkout.stripe.com/c/pay/cs_test_state_2" in h_bal.payload["draft"]["body"]

    # 3. Mark PAID -> skips Stripe session creation and returns SKIPPED_ALREADY_PAID
    h_mark_paid = FakeHandler("internal")
    routes_stage02c_04.handle_post_stage02c_04(
        h_mark_paid,
        "/api/stage03m2/payment-status",
        {"matter_id": mid, "payment_status": "PAID"},
    )
    assert h_mark_paid.status_code == 200

    h_paid = FakeHandler("internal")
    routes_stage02c_04.handle_post_stage02c_04(
        h_paid,
        "/api/stage03m2/invoice",
        {"matter_id": mid, "include_payment_link": True},
    )
    assert h_paid.status_code == 200
    assert h_paid.payload["payment_status"] == "PAID"
    assert h_paid.payload["payment_link"]["ok"] is False
    assert h_paid.payload["payment_link"]["status"] == "SKIPPED_ALREADY_PAID"
    assert "Pay Online" not in h_paid.payload["draft"]["body"]
    assert len(captured) == 2


def test_stage03m2_invoice_creates_checkout_link_before_typst_compile_and_embeds_callout(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Checkout link creation runs before Typst compile and embeds a payment callout in the PDF source."""
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_precompile_order")
    monkeypatch.delenv("STRIPE_INVOICE_SUCCESS_URL", raising=False)
    monkeypatch.delenv("STRIPE_INVOICE_CANCEL_URL", raising=False)

    call_order: list[str] = []
    compiled_typ_sources: list[str] = []

    def fake_urlopen(req: Any, timeout: float = 15.0) -> _FakeUrlopenResp:
        call_order.append("stripe_checkout")
        return _FakeUrlopenResp(
            {"id": "cs_precompile_1", "url": "https://checkout.stripe.com/c/pay/cs_precompile_1"}
        )

    def fake_compile(
        typ_path: str,
        pdf_path: str,
        entity: str,
        **kwargs: Any,
    ) -> typst_runner.TypstCompileResult:
        call_order.append("typst_compile")
        compiled_typ_sources.append(Path(typ_path).read_text(encoding="utf-8"))
        Path(pdf_path).write_bytes(b"%PDF-1.4\n%fake-invoice\n")
        return typst_runner.TypstCompileResult(
            typst_version="0.15.1",
            entity=entity,
            exit_code=0,
            pdf_path=pdf_path,
            pdf_bytes=22,
            pdf_sha256="b" * 64,
            warnings=[],
            warning_count=0,
        )

    monkeypatch.setattr(billing.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(typst_runner, "compile_typst", fake_compile)
    monkeypatch.setattr(
        integrations,
        "create_gmail_draft",
        lambda draft_payload, uri: {"mode": "local_stub", "status": "STAGED"},
    )

    mid = "MAT-20261228-060"
    _seed_stage03m2_ready_matter("internal", mid, isolated=False, deposit_type="percent", deposit_value=25.0)

    # 1. Missing return URLs fail closed with 400 before Typst compilation or Stripe call
    h_missing = FakeHandler("internal")
    routes_stage02c_04.handle_post_stage02c_04(
        h_missing,
        "/api/stage03m2/invoice",
        {"matter_id": mid, "include_payment_link": True},
    )
    assert h_missing.status_code == 400
    assert h_missing.payload["ok"] is False
    assert call_order == []

    # 2. Valid public return URLs create Checkout link FIRST, then compile Typst PDF with embedded link callout
    h_ok = FakeHandler("internal")
    routes_stage02c_04.handle_post_stage02c_04(
        h_ok,
        "/api/stage03m2/invoice",
        {
            "matter_id": mid,
            "include_payment_link": True,
            "payment_success_url": "https://flightdeck.example.com/?payment=success",
            "payment_cancel_url": "https://flightdeck.example.com/?payment=canceled",
        },
    )
    assert h_ok.status_code == 200
    assert call_order == ["stripe_checkout", "typst_compile"]
    assert len(compiled_typ_sources) == 1
    assert "ONLINE PAYMENT (DEPOSIT)" in compiled_typ_sources[0]
    assert '#link("https://checkout.stripe.com/c/pay/cs_precompile_1")' in compiled_typ_sources[0]
    assert "https://checkout.stripe.com/c/pay/cs_precompile_1" in h_ok.payload["draft"]["body"]


def test_stage03m2_invoice_whitelabel_json_map_key_resolution_precedence_and_fail_closed(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """White-label invoice links resolve STRIPE_TENANT_SECRET_KEYS_JSON, honor direct env precedence, and fail closed."""
    _stub_typst_and_gmail(monkeypatch)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_parent_must_never_leak")
    monkeypatch.delenv("STRIPE_SECRET_KEY_TENANT_ACME_IT", raising=False)
    monkeypatch.delenv("STRIPE_SECRET_KEY_TENANT_TENANT_FIELDIT_ACME_IT", raising=False)
    monkeypatch.delenv("STRIPE_TENANT_SECRET_KEYS_JSON", raising=False)

    calls: list[str] = []

    def fake_urlopen(req: Any, timeout: float = 15.0) -> _FakeUrlopenResp:
        calls.append(req.get_header("Authorization") or "")
        return _FakeUrlopenResp(
            {"id": f"cs_wl_json_{len(calls)}", "url": f"https://checkout.stripe.com/c/pay/cs_wl_json_{len(calls)}"}
        )

    monkeypatch.setattr(billing.urllib.request, "urlopen", fake_urlopen)

    mid = "MAT-20261229-070"
    _seed_stage03m2_ready_matter("acme-it", mid, entity="SpatialOps", isolated=False)

    # 1. Malformed JSON, non-object JSON, non-string values, and missing entry all fail closed with BLOCKED_WHITE_LABEL
    for bad_payload in (
        "{bad-json",
        '["sk_test_list"]',
        '"not_an_object"',
        json.dumps({"acme-it": 999}),
        json.dumps({"acme-it": None}),
        json.dumps({"acme-it": {"nested": "sk_test_nested"}}),
        json.dumps({"other-tenant": "sk_test_other"}),
    ):
        monkeypatch.setenv("STRIPE_TENANT_SECRET_KEYS_JSON", bad_payload)
        h_bad = FakeHandler("acme-it")
        routes_stage02c_04.handle_post_stage02c_04(
            h_bad,
            "/api/stage03m2/invoice",
            {
                "matter_id": mid,
                "white_label": True,
                "include_payment_link": True,
                "payment_success_url": "https://acme.example.com/?payment=success",
                "payment_cancel_url": "https://acme.example.com/?payment=canceled",
            },
        )
        assert h_bad.status_code == 200
        assert h_bad.payload["payment_link"]["status"] == "BLOCKED_WHITE_LABEL"
        assert h_bad.payload["payment_link_url"] == ""
    assert calls == []

    # 2. Valid JSON map keyed by normalized tenant ID succeeds with tenant key
    monkeypatch.setenv("STRIPE_TENANT_SECRET_KEYS_JSON", json.dumps({"acme-it": "sk_test_json_slug_key"}))
    h_slug = FakeHandler("acme-it")
    routes_stage02c_04.handle_post_stage02c_04(
        h_slug,
        "/api/stage03m2/invoice",
        {
            "matter_id": mid,
            "white_label": True,
            "include_payment_link": True,
            "payment_success_url": "https://acme.example.com/?payment=success",
            "payment_cancel_url": "https://acme.example.com/?payment=canceled",
        },
    )
    assert h_slug.status_code == 200
    assert h_slug.payload["payment_link"]["ok"] is True
    assert calls[-1] == "Bearer sk_test_json_slug_key"

    # 3. Valid JSON map keyed by uppercase env suffix also succeeds
    monkeypatch.setenv("STRIPE_TENANT_SECRET_KEYS_JSON", json.dumps({"ACME_IT": "sk_test_json_suffix_key"}))
    h_suffix = FakeHandler("acme-it")
    routes_stage02c_04.handle_post_stage02c_04(
        h_suffix,
        "/api/stage03m2/invoice",
        {
            "matter_id": mid,
            "white_label": True,
            "include_payment_link": True,
            "payment_success_url": "https://acme.example.com/?payment=success",
            "payment_cancel_url": "https://acme.example.com/?payment=canceled",
        },
    )
    assert h_suffix.status_code == 200
    assert h_suffix.payload["payment_link"]["ok"] is True
    assert calls[-1] == "Bearer sk_test_json_suffix_key"

    # 4. Direct STRIPE_SECRET_KEY_TENANT_<ENV_SUFFIX> takes precedence over STRIPE_TENANT_SECRET_KEYS_JSON
    monkeypatch.setenv("STRIPE_SECRET_KEY_TENANT_ACME_IT", "sk_test_direct_precedence_key")
    h_direct = FakeHandler("acme-it")
    routes_stage02c_04.handle_post_stage02c_04(
        h_direct,
        "/api/stage03m2/invoice",
        {
            "matter_id": mid,
            "white_label": True,
            "include_payment_link": True,
            "payment_success_url": "https://acme.example.com/?payment=success",
            "payment_cancel_url": "https://acme.example.com/?payment=canceled",
        },
    )
    assert h_direct.status_code == 200
    assert h_direct.payload["payment_link"]["ok"] is True
    assert calls[-1] == "Bearer sk_test_direct_precedence_key"
