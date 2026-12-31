"""Regression tests for centralized finite numeric validation in db helpers and route handlers."""
from __future__ import annotations

import json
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
import routes_stage01  # noqa: E402
import routes_stage02c_04  # noqa: E402


class _FakeHandler:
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


def _assert_strict_json(payload: Any) -> None:
    encoded = json.dumps(payload, allow_nan=False)
    assert isinstance(encoded, str)


# ---------------------------------------------------------------------------
# 1. Direct db.normalize_line_item tests
# ---------------------------------------------------------------------------


def test_normalize_line_item_valid_inputs() -> None:
    item = db.normalize_line_item(
        {
            "title": "LiDAR Scan",
            "category": "Scanning",
            "quantity": "2.5",
            "unit_label": "hrs",
            "unit_rate": "150.25",
            "taxable": "true",
            "sort_order": "3",
        }
    )
    assert item["sort_order"] == 3
    assert item["quantity"] == 2.5
    assert item["unit_rate"] == 150.25
    assert item["line_total"] == 375.62
    assert item["taxable"] is True
    _assert_strict_json(item)

    # Defaults when omitted
    defaulted = db.normalize_line_item({"title": "Defaulted"}, sort_order=2)
    assert defaulted["sort_order"] == 2
    assert defaulted["quantity"] == 1.0
    assert defaulted["unit_rate"] == 0.0
    assert defaulted["line_total"] == 0.0

    # Integer float sort_order and negative clamping
    clamped = db.normalize_line_item({"quantity": -5, "unit_rate": -10, "sort_order": 4.0})
    assert clamped["quantity"] == 0.0
    assert clamped["unit_rate"] == 0.0
    assert clamped["line_total"] == 0.0
    assert clamped["sort_order"] == 4


@pytest.mark.parametrize(
    "bad_value",
    ["abc", "", None, True, False, "nan", "NaN", "inf", "-inf", "Infinity", float("nan"), float("inf"), float("-inf"), []],
)
@pytest.mark.parametrize("field", ["quantity", "unit_rate"])
def test_normalize_line_item_rejects_invalid_quantity_and_unit_rate(field: str, bad_value: Any) -> None:
    with pytest.raises(ValueError):
        db.normalize_line_item({"title": "Bad Item", field: bad_value})


@pytest.mark.parametrize(
    "bad_sort",
    ["abc", "", None, True, False, "nan", "inf", "-inf", 1.5, "1.5", float("nan"), float("inf"), float("-inf"), {}],
)
def test_normalize_line_item_rejects_invalid_sort_order(bad_sort: Any) -> None:
    with pytest.raises(ValueError):
        db.normalize_line_item({"title": "Bad Sort", "quantity": 1, "unit_rate": 100, "sort_order": bad_sort})


def test_normalize_line_item_rejects_overflow_line_total() -> None:
    with pytest.raises(ValueError, match="line_total"):
        db.normalize_line_item({"title": "Overflow", "quantity": 1e308, "unit_rate": 10.0})


# ---------------------------------------------------------------------------
# 2. Direct db.update_state tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "field",
    ["viability_score", "full_value_usd", "overhead_floor_usd", "quote_usd", "tax_rate_pct", "deposit_value"],
)
@pytest.mark.parametrize("bad_value", ["abc", True, False, "nan", "inf", "-inf", float("nan"), float("inf")])
def test_db_update_state_rejects_invalid_numeric_fields(
    isolated_db: Path,
    field: str,
    bad_value: Any,
) -> None:
    mid = "MAT-20261231-101"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Before")
    before = db.get_state("internal", mid)

    with pytest.raises(ValueError):
        db.update_state("internal", {"matter_id": mid, "nickname": "ShouldNotPersist", field: bad_value})

    after = db.get_state("internal", mid)
    assert after["nickname"] == before["nickname"]
    assert after[field] == before[field]
    _assert_strict_json(after)


@pytest.mark.parametrize("field", ["tax_rate_pct", "deposit_value"])
def test_db_update_state_rejects_none_for_non_nullable_tax_and_deposit(
    isolated_db: Path,
    field: str,
) -> None:
    mid = "MAT-20261231-102"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Before")
    before = db.get_state("internal", mid)

    with pytest.raises(ValueError):
        db.update_state("internal", {"matter_id": mid, "nickname": "ShouldNotPersist", field: None})

    after = db.get_state("internal", mid)
    assert after["nickname"] == before["nickname"]
    assert after[field] == before[field]


def test_db_update_state_preserves_nullable_viability_score_and_valid_numeric_strings(isolated_db: Path) -> None:
    mid = "MAT-20261231-103"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Valid Numbers")

    updated = db.update_state(
        "internal",
        {
            "matter_id": mid,
            "viability_score": "84.46",
            "full_value_usd": "5000.5",
            "overhead_floor_usd": 1200,
            "quote_usd": "3750.25",
            "tax_rate_pct": "8.25",
            "deposit_value": "50",
        },
    )
    assert updated["viability_score"] == 84.5
    assert updated["full_value_usd"] == 5000.5
    assert updated["overhead_floor_usd"] == 1200.0
    assert updated["quote_usd"] == 3750.25
    assert updated["tax_rate_pct"] == 8.25
    assert updated["deposit_value"] == 50.0
    _assert_strict_json(updated)

    cleared_none = db.update_state("internal", {"matter_id": mid, "viability_score": None})
    assert cleared_none["viability_score"] is None

    db.update_state("internal", {"matter_id": mid, "viability_score": 72})
    cleared_empty = db.update_state("internal", {"matter_id": mid, "viability_score": ""})
    assert cleared_empty["viability_score"] is None


def test_db_update_state_rolls_back_on_invalid_quote_line_items(isolated_db: Path) -> None:
    mid = "MAT-20261231-104"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="KeepMe")
    db.replace_quote_line_items(
        "internal",
        mid,
        [{"title": "Existing Item", "quantity": 2, "unit_rate": 100.0}],
    )

    with pytest.raises(ValueError):
        db.update_state(
            "internal",
            {
                "matter_id": mid,
                "nickname": "RolledBack",
                "quote_line_items": [{"title": "Bad", "quantity": "inf", "unit_rate": 50.0}],
            },
        )

    after = db.get_state("internal", mid)
    assert after["nickname"] == "KeepMe"
    assert len(after["quote_line_items"]) == 1
    assert after["quote_line_items"][0]["title"] == "Existing Item"


# ---------------------------------------------------------------------------
# 3. POST /api/state route tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload_patch",
    [
        {"viability_score": "abc"},
        {"viability_score": True},
        {"viability_score": "nan"},
        {"viability_score": "inf"},
        {"full_value_usd": "abc"},
        {"full_value_usd": True},
        {"full_value_usd": "inf"},
        {"overhead_floor_usd": "-inf"},
        {"quote_usd": "nan"},
        {"tax_rate_pct": None},
        {"tax_rate_pct": "inf"},
        {"deposit_value": None},
        {"deposit_value": False},
        {"quote_line_items": [{"title": "Bad", "quantity": 1, "unit_rate": 100, "sort_order": None}]},
        {"quote_line_items": [{"title": "Bad", "quantity": "nan", "unit_rate": 100}]},
        {"quote_line_items": [{"title": "Overflow", "quantity": 1e308, "unit_rate": 10.0}]},
    ],
)
def test_post_api_state_returns_400_and_leaves_matter_unchanged(
    isolated_db: Path,
    payload_patch: dict[str, Any],
) -> None:
    mid = "MAT-20261231-201"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Intact")
    before = db.get_state("internal", mid)

    handler = _FakeHandler("/api/state")
    routes_stage01.handle_post_stage01(
        handler,
        "/api/state",
        {"matter_id": mid, "nickname": "Mutated", **payload_patch},
    )
    assert handler.status_code == 400
    assert isinstance(handler.payload, dict)
    assert handler.payload["error"] == "invalid_parameter"
    _assert_strict_json(handler.payload)

    after = db.get_state("internal", mid)
    assert after["nickname"] == "Intact"
    assert after["full_value_usd"] == before["full_value_usd"]
    assert after["quote_usd"] == before["quote_usd"]
    _assert_strict_json(after)


def test_post_api_state_accepts_valid_numeric_inputs_and_nullable_viability(isolated_db: Path) -> None:
    mid = "MAT-20261231-202"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Valid")

    h1 = _FakeHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h1,
        "/api/state",
        {
            "matter_id": mid,
            "viability_score": "91.2",
            "full_value_usd": "4200",
            "overhead_floor_usd": 1100,
            "quote_usd": "3150.5",
            "tax_rate_pct": "7.5",
            "deposit_value": 25,
        },
    )
    assert h1.status_code == 200
    assert h1.payload["viability_score"] == 91.2
    assert h1.payload["quote_usd"] == 3150.5
    _assert_strict_json(h1.payload)

    h2 = _FakeHandler("/api/state")
    routes_stage01.handle_post_stage01(h2, "/api/state", {"matter_id": mid, "viability_score": None})
    assert h2.status_code == 200
    assert h2.payload["viability_score"] is None
    _assert_strict_json(h2.payload)

    h3 = _FakeHandler("/api/state")
    routes_stage01.handle_post_stage01(h3, "/api/state", {"matter_id": mid, "viability_score": ""})
    assert h3.status_code == 200
    assert h3.payload["viability_score"] is None
    _assert_strict_json(h3.payload)


# ---------------------------------------------------------------------------
# 4. POST /api/stage03m1/approve route tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field", ["full_value_usd", "overhead_floor_usd", "quote_usd"])
@pytest.mark.parametrize("bad_value", ["abc", "", True, False, "nan", "inf", "-inf", float("nan"), float("inf")])
def test_post_stage03m1_approve_rejects_invalid_pricing_values(
    isolated_db: Path,
    field: str,
    bad_value: Any,
) -> None:
    mid = "MAT-20261231-301"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Approve Test")
    before = db.get_state("internal", mid)

    handler = _FakeHandler("/api/stage03m1/approve")
    routes_stage01.handle_post_stage01(
        handler,
        "/api/stage03m1/approve",
        {"matter_id": mid, "pricing_tier": "FULL", field: bad_value},
    )
    assert handler.status_code == 400
    assert handler.payload == {"error": "invalid_pricing_value"}
    _assert_strict_json(handler.payload)

    after = db.get_state("internal", mid)
    assert after["gates"].get("03-m1") != "APPROVED"
    assert after[field] == before[field]
    _assert_strict_json(after)


def test_post_stage03m1_approve_accepts_valid_numeric_strings_and_ints(isolated_db: Path) -> None:
    mid = "MAT-20261231-302"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Approve OK")

    handler = _FakeHandler("/api/stage03m1/approve")
    routes_stage01.handle_post_stage01(
        handler,
        "/api/stage03m1/approve",
        {
            "matter_id": mid,
            "pricing_tier": "PARTNER_25",
            "full_value_usd": "6000",
            "overhead_floor_usd": 1500,
            "quote_usd": "4500.5",
        },
    )
    assert handler.status_code == 200
    assert handler.payload["status"] == "APPROVED"
    assert handler.payload["full_value_usd"] == 6000.0
    assert handler.payload["overhead_floor_usd"] == 1500.0
    assert handler.payload["quote_usd"] == 4500.5
    _assert_strict_json(handler.payload)


# ---------------------------------------------------------------------------
# 5. POST /api/stage03m1/quote route tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_body",
    [
        {"line_items": [{"title": "Bad Sort", "quantity": 1, "unit_rate": 100, "sort_order": None}]},
        {"line_items": [{"title": "Bad Sort", "quantity": 1, "unit_rate": 100, "sort_order": "abc"}]},
        {"line_items": [{"title": "Bad Sort", "quantity": 1, "unit_rate": 100, "sort_order": 1.5}]},
        {"line_items": [{"title": "Bad Sort", "quantity": 1, "unit_rate": 100, "sort_order": True}]},
        {"line_items": [{"title": "Bad Qty", "quantity": "inf", "unit_rate": 100}]},
        {"line_items": [{"title": "Bad Qty", "quantity": True, "unit_rate": 100}]},
        {"line_items": [{"title": "Bad Rate", "quantity": 2, "unit_rate": "nan"}]},
        {"line_items": [{"title": "Overflow", "quantity": 1e308, "unit_rate": 10.0}]},
        {"tax_rate_pct": "inf"},
        {"deposit_value": None},
    ],
)
def test_post_stage03m1_quote_returns_400_and_preserves_existing_items(
    isolated_db: Path,
    bad_body: dict[str, Any],
) -> None:
    mid = "MAT-20261231-401"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Quote Test")
    db.replace_quote_line_items(
        "internal",
        mid,
        [{"title": "Original Line", "quantity": 2, "unit_rate": 250.0}],
    )

    handler = _FakeHandler("/api/stage03m1/quote")
    routes_stage01.handle_post_stage01(
        handler,
        "/api/stage03m1/quote",
        {"matter_id": mid, **bad_body},
    )
    assert handler.status_code == 400
    assert handler.payload["error"] == "invalid_parameter"
    _assert_strict_json(handler.payload)

    items = db.list_quote_line_items("internal", mid)
    assert len(items) == 1
    assert items[0]["title"] == "Original Line"


# ---------------------------------------------------------------------------
# 6. POST /api/stage03m2/invoice route tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_body",
    [
        {"line_items": [{"title": "Null Sort", "quantity": 1, "unit_rate": 100, "sort_order": None}]},
        {"line_items": [{"title": "NonInt Sort", "quantity": 1, "unit_rate": 100, "sort_order": "1.5"}]},
        {"line_items": [{"title": "Bool Sort", "quantity": 1, "unit_rate": 100, "sort_order": False}]},
        {"line_items": [{"title": "Inf Qty", "quantity": "inf", "unit_rate": 100}]},
        {"line_items": [{"title": "NaN Rate", "quantity": 1, "unit_rate": "nan"}]},
        {"line_items": [{"title": "Overflow", "quantity": 1e308, "unit_rate": 10.0}]},
    ],
)
def test_post_stage03m2_invoice_returns_400_before_rendering_or_writing(
    isolated_db: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_body: dict[str, Any],
) -> None:
    mid = "MAT-20261231-501"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Invoice Test")
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}},
        allow_quote_approval=True,
    )

    typst_called = False
    gmail_called = False

    def fail_if_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal typst_called
        typst_called = True
        raise AssertionError("Typst should not be invoked on invalid invoice input")

    def fail_if_gmail(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal gmail_called
        gmail_called = True
        raise AssertionError("Gmail draft should not be invoked on invalid invoice input")

    monkeypatch.setattr(subprocess, "run", fail_if_run)
    monkeypatch.setattr(integrations, "create_gmail_draft", fail_if_gmail)

    handler = _FakeHandler("/api/stage03m2/invoice")
    routes_stage02c_04.handle_post_stage02c_04(
        handler,
        "/api/stage03m2/invoice",
        {"matter_id": mid, **bad_body},
    )
    assert handler.status_code == 400
    assert handler.payload["error"] == "invalid_parameter"
    assert typst_called is False
    assert gmail_called is False
    _assert_strict_json(handler.payload)

    tenant_dir = isolated_db / "tenants" / "internal"
    assert list(tenant_dir.glob(f"INV-{mid}_*")) == []
