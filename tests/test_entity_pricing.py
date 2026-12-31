"""Unit tests for shared entity pricing profiles across quote estimation and Stage 02 BOM generation."""
from __future__ import annotations

import copy
import csv
import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import db  # noqa: E402
import ollama_helpers  # noqa: E402
from backend import routes_stage02  # noqa: E402


class _DummyHandler:
    def __init__(self, path: str = "") -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
        self.status_code: int = 0
        self.headers_out: dict[str, str] = {}
        self.json_body: Any = None
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload

    def _ollama_generate(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
        return "", "fallback"


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.init_db()
    db.seed_demo_matter()
    return data_dir


@pytest.mark.parametrize(
    ("entity", "expected_rates", "expected_defaults"),
    [
        (
            "SLCreations",
            (75.0, 40.0, 50.0, 1.40, 0.0),
            {"design_hrs": 1.6, "machine_hrs": 0.75, "finish_hrs": 0.70, "bom_usd": 25.0},
        ),
        (
            "FieldIT",
            (140.0, 0.0, 0.0, 1.20, 95.0),
            {"design_hrs": 2.5, "machine_hrs": 0.0, "finish_hrs": 0.0, "bom_usd": 62.5},
        ),
        (
            "Defiant Fungi",
            (40.0, 0.0, 0.0, 2.50, 0.0),
            {"design_hrs": 1.5, "machine_hrs": 0.0, "finish_hrs": 0.0, "bom_usd": 48.0},
        ),
        (
            "SpatialOps",
            (150.0, 0.0, 0.0, 1.15, 0.0),
            {"design_hrs": 30.0, "machine_hrs": 0.0, "finish_hrs": 0.0, "bom_usd": 260.87},
        ),
    ],
)
def test_get_entity_pricing_profile_known_entities(
    entity: str,
    expected_rates: tuple[float, float, float, float, float],
    expected_defaults: dict[str, float],
) -> None:
    prof = ollama_helpers.get_entity_pricing_profile(entity)
    assert prof is ollama_helpers.ENTITY_PRICING_PROFILES[entity]
    assert (
        prof["design_rate"],
        prof["machine_rate"],
        prof["finish_rate"],
        prof["bom_mult"],
        prof["base_fee"],
    ) == expected_rates
    assert prof["defaults"] == expected_defaults


def test_get_entity_pricing_profile_whitelabel_alias() -> None:
    prof = ollama_helpers.get_entity_pricing_profile("FieldIT-WhiteLabel")
    assert prof is ollama_helpers.ENTITY_PRICING_PROFILES["FieldIT"]
    assert prof["design_rate"] == 140.0
    assert prof["base_fee"] == 95.0
    assert prof["bom_mult"] == 1.20


@pytest.mark.parametrize("unknown_entity", ["UnknownCorp", "", "NonExistent"])
def test_get_entity_pricing_profile_fallback_to_spatialops(unknown_entity: str) -> None:
    prof = ollama_helpers.get_entity_pricing_profile(unknown_entity)
    assert prof is ollama_helpers.ENTITY_PRICING_PROFILES["SpatialOps"]


def test_estimate_entity_quote_does_not_mutate_shared_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_defaults = copy.deepcopy(
        ollama_helpers.ENTITY_PRICING_PROFILES["SLCreations"]["defaults"]
    )
    override_json = json.dumps(
        {"design_hrs": 4.25, "machine_hrs": 2.5, "finish_hrs": 1.75, "bom_usd": 88.0}
    )
    monkeypatch.setattr(
        ollama_helpers,
        "_ollama_generate",
        lambda *args, **kwargs: (override_json, "ollama"),
    )

    quote = ollama_helpers._estimate_entity_quote("SLCreations", "Custom walnut display case")
    assert quote["source"] == "ollama"
    assert quote["inputs"] == {
        "design_hrs": 4.25,
        "machine_hrs": 2.5,
        "finish_hrs": 1.75,
        "bom_usd": 88.0,
    }
    assert ollama_helpers.ENTITY_PRICING_PROFILES["SLCreations"]["defaults"] == original_defaults


@pytest.mark.parametrize(
    "entity",
    ["SLCreations", "FieldIT", "FieldIT-WhiteLabel", "Defiant Fungi", "SpatialOps"],
)
def test_quote_estimation_and_stage02_bom_share_identical_rates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    entity: str,
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    quote = ollama_helpers._estimate_entity_quote(entity, "")
    prof = ollama_helpers.get_entity_pricing_profile(entity)

    state = db.update_state(
        "internal",
        {
            "matter_id": db.DEFAULT_MATTER_ID,
            "entity": entity,
            "nickname": f"Parity Test {entity}",
            "intake_summary": "Pricing parity check",
            "full_value_usd": quote["full_value_usd"],
            "quote_usd": quote["partner_usd"],
            "overhead_floor_usd": quote["overhead_floor_usd"],
            "quote_breakdown": "",
            "gates": {"03-m1": "APPROVED"},
        },
        allow_quote_approval=True,
    )
    mid = state["matter_id"]

    handler = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(
        handler,
        "/api/stage02/generate",
        {"matter_id": mid, "kind": "bom"},
    )
    if entity == "UnknownEntity":
        # Fail-closed brand resolution rejects unrecognized entities on Stage 02 generation,
        # while pricing profile lookup / quote estimation above falls back to SpatialOps.
        assert handler.status_code == 422
        assert handler.json_body["error"] == "invalid_brand"
        return
    assert handler.status_code == 200
    bom_files = [f for f in handler.json_body["generated"] if f.endswith(".csv")]
    assert len(bom_files) == 1

    bom_path = data_dir / "tenants" / "internal" / mid / bom_files[0]
    with bom_path.open("r", encoding="utf-8", newline="") as bf:
        rows = list(csv.reader(bf))

    row_map = {row[0]: row for row in rows[1:]}
    line_sum = 0.0

    if prof["base_fee"] > 0:
        row = row_map["Dispatch / Truck Roll Base"]
        assert float(row[3]) == prof["base_fee"]
        line_sum += float(row[4])
    else:
        assert "Dispatch / Truck Roll Base" not in row_map

    if prof["design_rate"] > 0 and prof["defaults"]["design_hrs"] > 0:
        row = row_map["CAD / Design / Engineering Labor"]
        assert row[2] == f"{quote['inputs']['design_hrs']:.2f} hr"
        assert float(row[3]) == prof["design_rate"]
        line_sum += float(row[4])

    if prof["machine_rate"] > 0 and prof["defaults"]["machine_hrs"] > 0:
        row = row_map["Machine / Fabrication Runtime"]
        assert row[2] == f"{quote['inputs']['machine_hrs']:.2f} hr"
        assert float(row[3]) == prof["machine_rate"]
        line_sum += float(row[4])
    else:
        assert "Machine / Fabrication Runtime" not in row_map

    if prof["finish_rate"] > 0 and prof["defaults"]["finish_hrs"] > 0:
        row = row_map["Finishing & Assembly"]
        assert row[2] == f"{quote['inputs']['finish_hrs']:.2f} hr"
        assert float(row[3]) == prof["finish_rate"]
        line_sum += float(row[4])
    else:
        assert "Finishing & Assembly" not in row_map

    mat_label = f"Materials & Consumables (BOM x{prof['bom_mult']:.2f})"
    assert mat_label in row_map
    mat_row = row_map[mat_label]
    assert float(mat_row[3]) == quote["inputs"]["bom_usd"]
    line_sum += float(mat_row[4])

    assert round(line_sum, 2) == quote["full_value_usd"]


def test_stage02_bom_fails_closed_for_unknown_entity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    quote = ollama_helpers._estimate_entity_quote("UnknownEntity", "")
    state = db.update_state(
        "internal",
        {
            "entity": "UnknownEntity",
            "nickname": "Unknown Entity Guard",
            "intake_summary": "Fail-closed brand validation check",
            "full_value_usd": quote["full_value_usd"],
            "quote_usd": quote["partner_usd"],
            "overhead_floor_usd": quote["overhead_floor_usd"],
            "quote_breakdown": "",
            "gates": {"03-m1": "APPROVED"},
        },
        allow_quote_approval=True,
    )
    handler = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(
        handler,
        "/api/stage02/generate",
        {"matter_id": state["matter_id"], "kind": "bom"},
    )
    assert handler.status_code == 422
    assert handler.json_body["error"] == "invalid_brand"


def test_single_profile_update_propagates_to_quote_and_bom(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    updated_profile = copy.deepcopy(ollama_helpers.ENTITY_PRICING_PROFILES["FieldIT"])
    updated_profile["design_rate"] = 185.0
    updated_profile["base_fee"] = 125.0
    updated_profile["bom_mult"] = 1.35
    monkeypatch.setitem(ollama_helpers.ENTITY_PRICING_PROFILES, "FieldIT", updated_profile)

    quote = ollama_helpers._estimate_entity_quote("FieldIT-WhiteLabel", "")
    expected_full = round(125.0 + (2.5 * 185.0) + (62.5 * 1.35), 2)
    assert quote["full_value_usd"] == expected_full

    state = db.update_state(
        "internal",
        {
            "matter_id": db.DEFAULT_MATTER_ID,
            "entity": "FieldIT-WhiteLabel",
            "nickname": "Rate Propagation Check",
            "intake_summary": "Verify single source of truth",
            "full_value_usd": quote["full_value_usd"],
            "quote_usd": quote["partner_usd"],
            "overhead_floor_usd": quote["overhead_floor_usd"],
            "quote_breakdown": "",
            "gates": {"03-m1": "APPROVED"},
        },
        allow_quote_approval=True,
    )
    mid = state["matter_id"]

    handler = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(
        handler,
        "/api/stage02/generate",
        {"matter_id": mid, "kind": "bom"},
    )
    assert handler.status_code == 200
    bom_name = [f for f in handler.json_body["generated"] if f.endswith(".csv")][0]
    with (data_dir / "tenants" / "internal" / mid / bom_name).open("r", encoding="utf-8", newline="") as bf:
        rows = list(csv.reader(bf))

    row_map = {row[0]: row for row in rows[1:]}
    assert float(row_map["Dispatch / Truck Roll Base"][3]) == 125.0
    assert float(row_map["CAD / Design / Engineering Labor"][3]) == 185.0
    assert "Materials & Consumables (BOM x1.35)" in row_map
    assert float(row_map["Full Custom Value Subtotal"][4]) == expected_full


def test_stage02_bom_rejects_unknown_entity_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    state = db.update_state(
        "internal",
        {
            "entity": "UnknownEntity",
            "nickname": "Fail Closed Check",
            "intake_summary": "Unknown entity must fail closed on Stage 02 BOM generation",
            "gates": {"03-m1": "APPROVED"},
        },
        allow_quote_approval=True,
    )
    mid = state["matter_id"]

    handler = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(
        handler,
        "/api/stage02/generate",
        {"matter_id": mid, "kind": "bom"},
    )
    assert handler.status_code == 422
    assert handler.json_body["error"] == "invalid_brand"


@pytest.mark.parametrize("approved_verdict", ["APPROVED", "PILOT_ZERO"])
def test_entity_switch_preserves_pricing_after_m1_approval_and_recalculates_before(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    approved_verdict: str,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261230-075"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Entity Pricing Guard", intake_summary="Mount")

    # Before 03-m1 approval, switching entity adopts the new entity's baseline pricing
    pre_switch = db.update_state("internal", {"matter_id": mid, "entity": "SLCreations"})
    slc_defs = db.entity_defaults("SLCreations")
    assert pre_switch["entity"] == "SLCreations"
    assert pre_switch["full_value_usd"] == pytest.approx(slc_defs["full"])
    assert pre_switch["overhead_floor_usd"] == pytest.approx(slc_defs["overhead"])
    assert pre_switch["quote_usd"] == pytest.approx(slc_defs["partner"])

    # Approve 03-m1, then switch entity back to SpatialOps without allow_quote_approval
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": approved_verdict}},
        allow_quote_approval=True,
    )
    post_switch = db.update_state("internal", {"matter_id": mid, "entity": "SpatialOps"})
    assert post_switch["entity"] == "SpatialOps"
    assert post_switch["gates"]["03-m1"] == approved_verdict
    assert post_switch["full_value_usd"] == pytest.approx(slc_defs["full"])
    assert post_switch["overhead_floor_usd"] == pytest.approx(slc_defs["overhead"])
    assert post_switch["quote_usd"] == pytest.approx(slc_defs["partner"])


def test_unapproved_update_state_skips_none_quote_fields(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261230-076"
    db.create_matter("internal", mid, entity="FieldIT", nickname="Null Field Safety", intake_summary="Rack")
    before = db.get_state("internal", mid)

    after = db.update_state(
        "internal",
        {
            "matter_id": mid,
            "pricing_tier": None,
            "full_value_usd": None,
            "overhead_floor_usd": None,
            "quote_usd": None,
            "quote_breakdown": None,
        },
    )
    assert after["pricing_tier"] == before["pricing_tier"]
    assert after["pricing_tier"] != "None"
    assert after["quote_breakdown"] == before["quote_breakdown"]
    assert after["quote_breakdown"] != "None"
    assert after["full_value_usd"] == pytest.approx(before["full_value_usd"])
    assert after["overhead_floor_usd"] == pytest.approx(before["overhead_floor_usd"])
    assert after["quote_usd"] == pytest.approx(before["quote_usd"])
