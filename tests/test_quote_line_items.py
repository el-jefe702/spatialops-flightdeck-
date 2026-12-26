"""Tests for the SQLite line-item quote engine, commercial metadata, and Mode 2 invoice compilation."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import db  # noqa: E402
import doc_helpers  # noqa: E402
import integrations  # noqa: E402
import ollama_helpers  # noqa: E402
import routes_get  # noqa: E402
import routes_stage01  # noqa: E402
import routes_stage02c_04  # noqa: E402


class FakeHandler:
    _estimate_entity_quote = staticmethod(ollama_helpers._estimate_entity_quote)

    def __init__(self, path: str = "") -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
        self.payload: Any = None
        self.status_code: int | None = None

    def _send_json(self, status_code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = status_code
        self.payload = payload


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


def test_legacy_db_migration_and_cascade_delete(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """init_db() migrates a legacy DB lacking quote_line_items & commercial columns, and cascades deletes."""
    db.reset_init_state()
    data_dir = tmp_path / "legacy_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"

    # Create a legacy matters table with pre-existing schema (missing the 11 new commercial columns & quote_line_items)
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
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO matters (matter_id, entity, nickname, updated_at) VALUES (?, ?, ?, ?)",
        ("MAT-20261225-050", "SpatialOps", "Legacy Rig", "2026-12-25T00:00:00Z"),
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    db.init_db()

    # Verify new columns and table exist
    with db.get_conn() as conn:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(matters)").fetchall()}
        for required_col in (
            "tax_rate_pct",
            "tax_exempt",
            "deposit_type",
            "deposit_value",
            "payment_terms",
            "issue_date",
            "due_date",
            "client_name",
            "client_company",
            "client_email",
            "client_address",
        ):
            assert required_col in cols, f"Missing migrated column: {required_col}"

        tbls = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "quote_line_items" in tbls

    # Insert line items and verify ON DELETE CASCADE when deleting the matter
    db.replace_quote_line_items(
        "internal",
        "MAT-20261225-050",
        [
            {"title": "Field Scan", "category": "Scanning", "quantity": 2, "unit_label": "hrs", "unit_rate": 150.0, "taxable": False},
            {"title": "Enclosure Kit", "category": "Hardware", "quantity": 1, "unit_label": "ea", "unit_rate": 200.0, "taxable": True},
        ],
    )
    assert len(db.list_quote_line_items("internal", "MAT-20261225-050")) == 2

    # Ensure another matter exists so delete_matter allows deleting the legacy matter
    db.create_matter("internal", "MAT-20261225-051", entity="SpatialOps", nickname="Keep Matter")
    db.delete_matter("internal", "MAT-20261225-050")
    with db.get_conn() as conn:
        remaining = conn.execute(
            "SELECT COUNT(*) FROM quote_line_items WHERE tenant_id = ? AND matter_id = ?",
            ("internal", "MAT-20261225-050"),
        ).fetchone()[0]
    assert remaining == 0


def test_quote_line_items_crud_and_reorder(isolated_db: Path) -> None:
    mid = "MAT-20261225-101"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="CRUD Rig")

    item_a = db.add_quote_line_item(
        "internal",
        mid,
        {"title": "3D LiDAR Capture", "category": "Scanning", "quantity": 4, "unit_label": "hrs", "unit_rate": 175.0, "taxable": False},
    )
    item_b = db.add_quote_line_item(
        "internal",
        mid,
        {"title": "Carbon Fiber Mounts", "category": "Hardware", "quantity": 3, "unit_label": "ea", "unit_rate": 85.5, "taxable": True},
    )
    assert item_a["line_total"] == 700.0
    assert item_b["line_total"] == 256.5

    # Update item_b quantity
    updated_b = db.update_quote_line_item("internal", mid, item_b["id"], {"quantity": 4, "unit_rate": 90.0})
    assert updated_b is not None
    assert updated_b["line_total"] == 360.0

    # Reorder so B comes before A
    reordered = db.reorder_quote_line_items("internal", mid, [item_b["id"], item_a["id"]])
    assert [row["id"] for row in reordered] == [item_b["id"], item_a["id"]]
    assert [row["sort_order"] for row in reordered] == [0, 1]

    # Delete item_a
    assert db.delete_quote_line_item("internal", mid, item_a["id"]) is True
    remaining = db.list_quote_line_items("internal", mid)
    assert len(remaining) == 1
    assert remaining[0]["id"] == item_b["id"]


def test_compute_quote_totals_tiers_tax_deposit_and_pilot_zero() -> None:
    items = [
        {"title": "Engineering Labor", "category": "Design", "quantity": 10, "unit_label": "hrs", "unit_rate": 100.0, "taxable": False},
        {"title": "Custom Sensor Pack", "category": "Hardware", "quantity": 2, "unit_label": "ea", "unit_rate": 500.0, "taxable": True},
    ]
    # Subtotal = 2000 (1000 non-taxable + 1000 taxable)
    # PARTNER_25 => 25% discount => credit 500, post-discount = 1500, pro-rata taxable = 750
    # 8.25% tax on 750 = 61.88
    totals = db.compute_quote_totals(
        items,
        pricing_tier="PARTNER_25",
        tax_rate_pct=8.25,
        tax_exempt=False,
        deposit_type="percent",
        deposit_value=50.0,
    )
    assert totals["subtotal"] == 2000.0
    assert totals["tier_credit"] == 500.0
    assert totals["taxable_amount"] == 750.0
    assert totals["tax_amount"] == 61.88
    assert totals["net_total"] == 1561.88
    assert totals["deposit_due"] == 780.94
    assert totals["balance_due"] == 780.94
    assert round(totals["deposit_due"] + totals["balance_due"], 2) == totals["net_total"]

    # Tax exempt zeroes tax
    exempt = db.compute_quote_totals(
        items,
        pricing_tier="FULL",
        tax_rate_pct=8.25,
        tax_exempt=True,
        deposit_type="flat",
        deposit_value=450.0,
    )
    assert exempt["tax_amount"] == 0.0
    assert exempt["net_total"] == 2000.0
    assert exempt["deposit_due"] == 450.0
    assert exempt["balance_due"] == 1550.0

    # PILOT_ZERO zeroes all billing amounts
    pilot = db.compute_quote_totals(
        items,
        pricing_tier="PILOT_ZERO",
        tax_rate_pct=8.25,
        tax_exempt=False,
        deposit_type="percent",
        deposit_value=50.0,
    )
    assert pilot["subtotal"] == 2000.0
    assert pilot["tier_credit"] == 2000.0
    assert pilot["tax_amount"] == 0.0
    assert pilot["net_total"] == 0.0
    assert pilot["deposit_due"] == 0.0
    assert pilot["balance_due"] == 0.0


def test_calculate_due_date_payment_terms() -> None:
    assert db.calculate_due_date("2026-12-01", "Due on Receipt") == "2026-12-01"
    assert db.calculate_due_date("2026-12-01", "Net 15") == "2026-12-16"
    assert db.calculate_due_date("2026-12-01", "Net 30") == "2026-12-31"
    assert db.calculate_due_date("2026-12-01", "Net 45") == "2027-01-15"
    assert db.calculate_due_date("2026-12-01", "Custom", custom_due_date="2027-02-10") == "2027-02-10"


def test_stage03m1_quote_get_post_reset_and_estimate_routes(
    isolated_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mid = "MAT-20261225-202"
    db.create_matter("internal", mid, entity="SLCreations", nickname="SLCreations Booth")

    # POST /api/stage03m1/quote with custom items & metadata
    post_handler = FakeHandler()
    routes_stage01.handle_post_stage01(
        post_handler,
        "/api/stage03m1/quote",
        {
            "matter_id": mid,
            "pricing_tier": "FF_50",
            "tax_rate_pct": 7.5,
            "tax_exempt": False,
            "deposit_type": "percent",
            "deposit_value": 40,
            "payment_terms": "Net 30",
            "issue_date": "2026-12-10",
            "client_name": "Elena Vance",
            "client_company": "Vance Exhibits LLC",
            "client_email": "elena@vanceexhibits.example",
            "client_address": "100 Main St, Austin, TX 78701",
            "line_items": [
                {"title": "3D Print Fabrication", "category": "Manufacturing", "quantity": 5, "unit_label": "hrs", "unit_rate": 120.0, "taxable": True},
                {"title": "Design Consultation", "category": "Design", "quantity": 2, "unit_label": "hrs", "unit_rate": 200.0, "taxable": False},
            ],
        },
    )
    assert post_handler.status_code == 200
    assert post_handler.payload["status"] == "saved"
    assert len(post_handler.payload["line_items"]) == 2
    assert post_handler.payload["totals"]["subtotal"] == 1000.0
    assert post_handler.payload["totals"]["tier_credit"] == 500.0
    assert post_handler.payload["totals"]["taxable_amount"] == 300.0
    assert post_handler.payload["totals"]["tax_amount"] == 22.5
    assert post_handler.payload["totals"]["net_total"] == 522.5
    assert post_handler.payload["state"]["due_date"] == "2027-01-09"
    assert post_handler.payload["state"]["client_company"] == "Vance Exhibits LLC"

    # GET /api/stage03m1/quote restores the exact data
    get_handler = FakeHandler(f"/api/stage03m1/quote?matter_id={mid}")
    routes_get.handle_get(get_handler)
    assert get_handler.status_code == 200
    assert len(get_handler.payload["line_items"]) == 2
    assert get_handler.payload["commercial"]["client_email"] == "elena@vanceexhibits.example"
    assert get_handler.payload["totals"]["net_total"] == 522.5

    # POST /api/stage03m1/quote with reset_defaults=True restores SLCreations defaults
    reset_handler = FakeHandler()
    routes_stage01.handle_post_stage01(
        reset_handler,
        "/api/stage03m1/quote",
        {"matter_id": mid, "reset_defaults": True},
    )
    assert reset_handler.status_code == 200
    assert len(reset_handler.payload["line_items"]) >= 3

    # POST /api/stage03m1/estimate populates editable line_items via heuristic fallback when Ollama is unavailable
    import ollama_helpers
    monkeypatch.setattr(ollama_helpers, "_ollama_generate", lambda *a, **kw: ("", "offline"))
    est_handler = FakeHandler()
    routes_stage01.handle_post_stage01(
        est_handler,
        "/api/stage03m1/estimate",
        {"matter_id": mid, "spec": "Build 3 bespoke resin display enclosures with custom CAD modeling and shipping."},
    )
    assert est_handler.status_code == 200
    assert len(est_handler.payload["line_items"]) >= 3
    assert est_handler.payload["totals"]["subtotal"] > 0
    assert len(db.list_quote_line_items("internal", mid)) == len(est_handler.payload["line_items"])


def test_stage03m2_invoice_typst_sanitization_and_gmail_draft(
    isolated_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mid = "MAT-20261225-303"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Warehouse Twin")
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}},
        allow_quote_approval=True,
    )
    db.save_quote_bundle(
        "internal",
        mid,
        {
            "line_items": [
                {
                    "title": "LiDAR Capture TODO remove /content/drive/secret.las",
                    "category": "Scanning",
                    "quantity": 6,
                    "unit_label": "hrs",
                    "unit_rate": 200.0,
                    "taxable": False,
                },
                {
                    "title": "Edge Gateway Box PLACEHOLDER",
                    "category": "Hardware",
                    "quantity": 1,
                    "unit_label": "ea",
                    "unit_rate": 800.0,
                    "taxable": True,
                },
            ],
            "pricing_tier": "FULL",
            "tax_rate_pct": 8.0,
            "tax_exempt": False,
            "deposit_type": "percent",
            "deposit_value": 50.0,
            "payment_terms": "Net 15",
            "issue_date": "2026-12-20",
            "client_name": "Marcus Chen TODO",
            "client_company": "Apex Logistics",
            "client_email": "marcus@apexlogistics.example",
            "client_address": "450 Industrial Pkwy, Reno, NV",
        },
    )
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02c": "PASS"}})

    # Mock typst compile subprocess to create a valid dummy PDF
    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "--version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1\n", stderr="")
        if "compile" in cmd:
            pdf_out = Path(cmd[-1])
            pdf_out.parent.mkdir(parents=True, exist_ok=True)
            pdf_out.write_bytes(b"%PDF-1.4\n%fake-invoice\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(
        integrations,
        "create_gmail_draft",
        lambda payload, pdf_path=None: {"staged": True, "live": False, "to": payload.get("to", "")},
    )

    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02c": "PASS"}})

    handler = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        handler,
        "/api/stage03m2/invoice",
        {"matter_id": mid},
    )

    assert handler.status_code == 200
    assert handler.payload["status"] == "DRAFT_STAGED"
    draft = handler.payload["draft"]
    assert draft["source_mode"] == "sqlite_line_items"

    # Inspect generated Typst source inside DATA_DIR/tenants/internal
    tenant_dir = isolated_db / "tenants" / "internal"
    typ_files = list(tenant_dir.glob(f"INV-{mid}_*.typ"))
    assert len(typ_files) == 1
    typ_src = typ_files[0].read_text(encoding="utf-8")

    # Forbidden markers must be stripped
    for forbidden in ("TODO", "PLACEHOLDER", "/content/drive/"):
        assert forbidden not in typ_src

    # Verify Bill-To, Issued-By, Payment Terms, Line Items, Tax, Deposit, Balance
    assert "ISSUED BY" in typ_src
    assert "BILL TO" in typ_src
    assert "Apex Logistics" in typ_src
    assert "marcus@apexlogistics.example" in typ_src
    assert "PAYMENT TERMS & SCHEDULE" in typ_src
    assert "Net 15" in typ_src
    assert "2027-01-04" in typ_src
    assert "LiDAR Capture" in typ_src
    assert "Edge Gateway Box" in typ_src
    assert "$2,000.00" in typ_src  # Subtotal
    assert "$64.00" in typ_src     # 8% of $800 taxable hardware
    assert "$2,064.00" in typ_src  # Net total
    assert "$1,032.00" in typ_src  # 50% deposit & balance

    # Verify Gmail PLAIN_TEXT draft payload & safety guards
    draft_files = list(tenant_dir.glob(f"INV-{mid}_*_gmail_draft.json"))
    assert len(draft_files) == 1
    disk_draft = json.loads(draft_files[0].read_text(encoding="utf-8"))
    assert disk_draft["mode"] == "PLAIN_TEXT"
    assert disk_draft["auto_send"] is False
    assert disk_draft["messages_send_disabled"] is True
    assert disk_draft["to"] == "marcus@apexlogistics.example"
    assert disk_draft["payment_terms"] == "Net 15"
    assert disk_draft["due_date"] == "2027-01-04"
    assert disk_draft["tax_amount"] == 64.0
    assert disk_draft["deposit_due"] == 1032.0
    assert disk_draft["balance_due"] == 1032.0
    assert disk_draft["net_total"] == 2064.0
    assert "Net 15" in disk_draft["body"]
    assert "2027-01-04" in disk_draft["body"]
    assert "$2,064.00" in disk_draft["body"]


def test_stage03m2_invoice_backward_compatibility_legacy_breakdown(
    isolated_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Matters without quote_line_items fall back cleanly to legacy quote_breakdown."""
    mid = "MAT-20261225-404"
    db.create_matter("internal", mid, entity="FieldIT", nickname="Legacy Network Audit")
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "pricing_tier": "FULL",
            "full_value_usd": 895.0,
            "quote_usd": 895.0,
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
            "quote_breakdown": {
                "design_hrs": 4.0,
                "machine_hrs": 0.0,
                "finish_hrs": 0.0,
                "bom_usd": 200.0,
            },
        },
        allow_quote_approval=True,
    )
    assert db.list_quote_line_items("internal", mid) == []

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "--version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1\n", stderr="")
        if "compile" in cmd:
            Path(cmd[-1]).write_bytes(b"%PDF-1.4\n%legacy\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(integrations, "create_gmail_draft", lambda payload, pdf_path=None: {"staged": True, "live": False})

    handler = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        handler,
        "/api/stage03m2/invoice",
        {"matter_id": mid},
    )
    assert handler.status_code == 200
    assert handler.payload["draft"]["source_mode"] == "legacy_breakdown"
    typ_files = list((isolated_db / "tenants" / "internal").glob(f"INV-{mid}_*.typ"))
    assert len(typ_files) == 1
    typ_src = typ_files[0].read_text(encoding="utf-8")
    assert "On-Site Technician Labor" in typ_src
    assert "$895.00" in typ_src
