"""Targeted regression tests for state and reinject stage-guard hardening."""
from __future__ import annotations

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

import app as flightdeck_app  # noqa: E402
import db  # noqa: E402
import routes_stage01  # noqa: E402
import stage_guards  # noqa: E402


class _DummyHandler:
    def __init__(
        self,
        path: str = "/api/state",
        *,
        principal: db.AuthPrincipal | None = None,
        tenant_id: str = "internal",
    ) -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": tenant_id}
        self.status_code: int = 0
        self.json_body: Any = None
        self.auth_principal = principal or db.AuthPrincipal(
            user_id="test-admin",
            tenant_id=tenant_id,
            role="internal_admin",
            allowed_avenues=(),
            auth_method="api_token",
        )

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload

    def _generate_nickname(self, content: str) -> tuple[str, str]:
        return "Guard Test Rig", "preset"


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    return data_dir


def _assert_structured_error(payload: dict[str, Any], expected_error: str, expected_mid: str) -> None:
    assert payload["error"] == expected_error
    assert isinstance(payload.get("message"), str) and payload["message"]
    assert payload.get("matter_id") == expected_mid
    assert isinstance(payload.get("blocking_gate"), dict)
    assert isinstance(payload.get("gates"), dict)


# ---------------------------------------------------------------------------
# 1. Normalize & validate selectedStage on POST /api/state
# ---------------------------------------------------------------------------


def test_post_state_normalizes_selected_stage_and_enforces_predecessors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-001"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Stage Norm Test", intake_summary="Bracket")
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)

    # Uppercase "02C" when 02=PENDING -> HTTP 409 STAGE_PRECONDITION_FAILED
    h_02c = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h_02c, "/api/state", {"matter_id": mid, "selectedStage": "02C"})
    assert h_02c.status_code == 409
    _assert_structured_error(h_02c.json_body, "STAGE_PRECONDITION_FAILED", mid)
    assert h_02c.json_body["blocking_gate"]["stage"] == "02"
    assert db.get_state("internal", mid)["selectedStage"] == "00"

    # Mixed-case valid stage with whitespace -> normalized to lowercase "01b" and persisted
    h_ok = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h_ok, "/api/state", {"matter_id": mid, "selectedStage": "  01B  "})
    assert h_ok.status_code == 200
    assert h_ok.json_body["selectedStage"] == "01b"
    assert db.get_state("internal", mid)["selectedStage"] == "01b"


@pytest.mark.parametrize("bad_stage", ["99-BOGUS", "99z", "stage02", "", "   "])
def test_post_state_rejects_unknown_selected_stage_with_400_invalid_stage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad_stage: str
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-002"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Bogus Stage", intake_summary="Bracket")

    # Even before 03-m1 approval, invalid stage returns 400 INVALID_STAGE (not 409)
    h_pre = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h_pre, "/api/state", {"matter_id": mid, "selectedStage": bad_stage})
    assert h_pre.status_code == 400
    _assert_structured_error(h_pre.json_body, "INVALID_STAGE", mid)
    assert db.get_state("internal", mid)["selectedStage"] == "00"

    # After 03-m1 approval, still returns 400 INVALID_STAGE without mutating selected_stage
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)
    h_post = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h_post, "/api/state", {"matter_id": mid, "selectedStage": bad_stage})
    assert h_post.status_code == 400
    _assert_structured_error(h_post.json_body, "INVALID_STAGE", mid)
    assert db.get_state("internal", mid)["selectedStage"] == "00"


# ---------------------------------------------------------------------------
# 2. Post-03-m1 commercial quote lock on POST /api/state
# ---------------------------------------------------------------------------


def test_post_state_allows_pre_03m1_quote_edits_and_locks_post_03m1_quote_fields(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-010"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Quote Lock Test", intake_summary="Bracket")

    initial_items = [
        {
            "title": "CAD Engineering",
            "category": "engineering",
            "quantity": 10.0,
            "unit_label": "hr",
            "unit_rate": 200.0,
            "taxable": True,
        }
    ]
    initial_breakdown = {"tier": "PARTNER_25", "subtotal": 2000.0}

    # Pre-03-m1 commercial quote edits remain permitted
    h_pre = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_pre,
        "/api/state",
        {
            "matter_id": mid,
            "quote_usd": 2000.0,
            "full_value_usd": 8000.0,
            "overhead_floor_usd": 1200.0,
            "quote_breakdown": initial_breakdown,
            "quote_line_items": initial_items,
        },
    )
    assert h_pre.status_code == 200
    pre_state = db.get_state("internal", mid)
    assert pre_state["quote_usd"] == pytest.approx(2000.0)
    assert pre_state["full_value_usd"] == pytest.approx(8000.0)
    assert pre_state["overhead_floor_usd"] == pytest.approx(1200.0)
    assert len(pre_state["quote_line_items"]) == 1

    # Approve 03-m1
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)

    # Every commercial quote mutation returns HTTP 409 QUOTE_BRAKE_ENGAGED
    for field, payload in (
        ("quote_usd", {"matter_id": mid, "quote_usd": 1.0}),
        ("full_value_usd", {"matter_id": mid, "full_value_usd": 1.0}),
        ("overhead_floor_usd", {"matter_id": mid, "overhead_floor_usd": 1.0}),
        ("quote_breakdown", {"matter_id": mid, "quote_breakdown": {}}),
        ("quote_line_items", {"matter_id": mid, "quote_line_items": []}),
    ):
        h_mut = _DummyHandler("/api/state")
        routes_stage01.handle_post_stage01(h_mut, "/api/state", payload)
        assert h_mut.status_code == 409, f"Expected 409 for {field}, got {h_mut.status_code}"
        _assert_structured_error(h_mut.json_body, "QUOTE_BRAKE_ENGAGED", mid)
        assert h_mut.json_body["locked_field"] == field

    # Persisted values remain completely intact
    locked_state = db.get_state("internal", mid)
    assert locked_state["quote_usd"] == pytest.approx(2000.0)
    assert locked_state["full_value_usd"] == pytest.approx(8000.0)
    assert locked_state["overhead_floor_usd"] == pytest.approx(1200.0)
    assert json.loads(locked_state["quote_breakdown"]) == initial_breakdown
    assert len(locked_state["quote_line_items"]) == 1

    # Echoing the exact persisted commercial quote values remains permitted
    h_echo = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_echo,
        "/api/state",
        {
            "matter_id": mid,
            "nickname": "Post-Approval Safe Edit",
            "quote_usd": 2000.0,
            "full_value_usd": 8000.0,
            "overhead_floor_usd": 1200.0,
            "quote_breakdown": initial_breakdown,
            "quote_line_items": locked_state["quote_line_items"],
        },
    )
    assert h_echo.status_code == 200
    assert h_echo.json_body["nickname"] == "Post-Approval Safe Edit"


def test_post_state_blocks_empty_dict_quote_breakdown_when_persisted_empty_string(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-011"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Empty Breakdown Lock", intake_summary="Bracket")
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)

    h = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h, "/api/state", {"matter_id": mid, "quote_breakdown": {}})
    assert h.status_code == 409
    _assert_structured_error(h.json_body, "QUOTE_BRAKE_ENGAGED", mid)
    assert db.get_state("internal", mid)["quote_breakdown"] == ""


# ---------------------------------------------------------------------------
# 3. White-label isolation lock on POST /api/state
# ---------------------------------------------------------------------------


def test_post_state_locks_whitelabel_isolation_against_false_and_internal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-020"
    db.create_matter(
        "internal",
        mid,
        entity="FieldIT-WhiteLabel",
        isolated=True,
        nickname="WL Matter",
        intake_summary="Client rack",
    )

    # Reject isolated=False
    h_false = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h_false, "/api/state", {"matter_id": mid, "isolated": False})
    assert h_false.status_code == 409
    _assert_structured_error(h_false.json_body, "WHITELABEL_ISOLATION_LOCKED", mid)
    assert db.get_state("internal", mid)["isolated"] is True

    # Reject classification=INTERNAL
    h_cls = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h_cls, "/api/state", {"matter_id": mid, "classification": "INTERNAL"})
    assert h_cls.status_code == 409
    _assert_structured_error(h_cls.json_body, "WHITELABEL_ISOLATION_LOCKED", mid)
    assert db.get_state("internal", mid)["isolated"] is True

    # Normal updates succeed and preserve isolated=True
    h_ok = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h_ok, "/api/state", {"matter_id": mid, "nickname": "WL Updated"})
    assert h_ok.status_code == 200
    assert h_ok.json_body["isolated"] is True
    assert db.get_state("internal", mid)["isolated"] is True

    # Switching a non-isolated matter to FieldIT-WhiteLabel with isolated=False is also rejected
    mid2 = "MAT-20261228-021"
    db.create_matter("internal", mid2, entity="SpatialOps", isolated=False, nickname="Switch WL")
    h_switch = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_switch,
        "/api/state",
        {"matter_id": mid2, "entity": "FieldIT-WhiteLabel", "isolated": False},
    )
    assert h_switch.status_code == 409
    _assert_structured_error(h_switch.json_body, "WHITELABEL_ISOLATION_LOCKED", mid2)
    assert db.get_state("internal", mid2)["entity"] == "SpatialOps"


# ---------------------------------------------------------------------------
# 4. CAD archetype RBAC on POST /api/state
# ---------------------------------------------------------------------------


def test_post_state_cad_archetype_rbac_blocks_non_admin_and_allows_internal_admin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-030"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="CAD Lock", intake_summary="Enclosure")
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "cad_archetype": "enclosure_box",
            "discovery_json": {"cad_archetype": "enclosure_box"},
        },
    )

    tenant_admin = db.AuthPrincipal(
        user_id="tenant-admin-1",
        tenant_id="internal",
        role="tenant_admin",
        allowed_avenues=("SpatialOps",),
        auth_method="api_key",
    )

    # Non-admin attempts to set cad_archetype to none or clear it (top-level or discovery_json) -> 403
    for payload in (
        {"matter_id": mid, "cad_archetype": "none"},
        {"matter_id": mid, "cad_archetype": "NONE"},
        {"matter_id": mid, "cad_archetype": ""},
        {"matter_id": mid, "cad_archetype": None},
        {"matter_id": mid, "discovery_json": {"cad_archetype": "none"}},
        {"matter_id": mid, "discovery_json": json.dumps({"cad_archetype": "none"})},
        {"matter_id": mid, "discovery_json": {"cad_archetype": ""}},
    ):
        h_deny = _DummyHandler("/api/state", principal=tenant_admin)
        routes_stage01.handle_post_stage01(h_deny, "/api/state", payload)
        assert h_deny.status_code == 403, f"Expected 403 for {payload}, got {h_deny.status_code}"
        _assert_structured_error(h_deny.json_body, "FORBIDDEN_ADMIN_ONLY", mid)

    # Locked cad_archetype remains unchanged
    assert db.get_state("internal", mid)["cad_archetype"] == "enclosure_box"

    # Non-admin setting a non-empty valid cad_archetype remains allowed
    h_valid = _DummyHandler("/api/state", principal=tenant_admin)
    routes_stage01.handle_post_stage01(h_valid, "/api/state", {"matter_id": mid, "cad_archetype": "bracket_mount"})
    assert h_valid.status_code == 200
    assert db.get_state("internal", mid)["cad_archetype"] == "bracket_mount"

    # internal_admin remains permitted to set cad_archetype to none or clear it
    h_admin = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_admin,
        "/api/state",
        {"matter_id": mid, "cad_archetype": "none", "discovery_json": {"cad_archetype": "none"}},
    )
    assert h_admin.status_code == 200
    assert db.get_state("internal", mid)["cad_archetype"] == "none"


def test_post_state_blocks_non_admin_wiping_discovery_json_sole_cad_archetype(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-031"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Disc CAD Lock", intake_summary="Enclosure")
    db.update_state(
        "internal",
        {"matter_id": mid, "discovery_json": {"cad_archetype": "enclosure_box"}},
    )
    tenant_admin = db.AuthPrincipal(
        user_id="tenant-admin-2",
        tenant_id="internal",
        role="tenant_admin",
        allowed_avenues=("SpatialOps",),
        auth_method="api_key",
    )

    h_wipe = _DummyHandler("/api/state", principal=tenant_admin)
    routes_stage01.handle_post_stage01(h_wipe, "/api/state", {"matter_id": mid, "discovery_json": {}})
    assert h_wipe.status_code == 403
    _assert_structured_error(h_wipe.json_body, "FORBIDDEN_ADMIN_ONLY", mid)


# ---------------------------------------------------------------------------
# 5. Harden handle_reinject (POST /api/matters/<id>/reinject)
# ---------------------------------------------------------------------------


def test_handle_reinject_rejects_invalid_next_stage_and_preserves_whitelabel_entity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-040"
    db.create_matter(
        "internal",
        mid,
        entity="FieldIT-WhiteLabel",
        isolated=True,
        nickname="WL Reinject",
        intake_summary="Client rack",
    )
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)

    # Invalid next_stage ("99z", "02-bogus") -> HTTP 400 INVALID_STAGE
    for bad_stage in ("99z", "02-bogus", "99-BOGUS"):
        code_bad, body_bad = flightdeck_app.handle_reinject(
            mid,
            {"tenant_id": "internal", "matter_id": mid, "next_stage": bad_stage},
        )
        assert code_bad == 400
        _assert_structured_error(body_bad, "INVALID_STAGE", mid)

    # Uppercase "02C" normalizes to "02c" and enforces predecessor gate 02 -> HTTP 409
    code_02c, body_02c = flightdeck_app.handle_reinject(
        mid,
        {"tenant_id": "internal", "matter_id": mid, "next_stage": "02C"},
    )
    assert code_02c == 409
    _assert_structured_error(body_02c, "STAGE_PRECONDITION_FAILED", mid)
    assert body_02c["blocking_gate"]["stage"] == "02"

    # Invalid explicit entity -> HTTP 400 invalid_entity
    code_ent, body_ent = flightdeck_app.handle_reinject(
        mid,
        {"tenant_id": "internal", "matter_id": mid, "next_stage": "02", "entity": "NotARealEntity"},
    )
    assert code_ent == 400
    assert body_ent["error"] == "invalid_entity"

    # Omitting entity preserves FieldIT-WhiteLabel and isolated=True
    code_ok, body_ok = flightdeck_app.handle_reinject(
        mid,
        {"tenant_id": "internal", "matter_id": mid, "next_stage": "02", "inference_summary": "Locked WL spec"},
    )
    assert code_ok == 200
    assert body_ok["selectedStage"] == "02"
    assert body_ok["state"]["entity"] == "FieldIT-WhiteLabel"
    assert body_ok["state"]["isolated"] is True
    persisted = db.get_state("internal", mid)
    assert persisted["entity"] == "FieldIT-WhiteLabel"
    assert persisted["isolated"] is True

    # Blank entity="" also preserves FieldIT-WhiteLabel and isolated=True
    code_blank, body_blank = flightdeck_app.handle_reinject(
        mid,
        {"tenant_id": "internal", "matter_id": mid, "next_stage": "02", "entity": "   "},
    )
    assert code_blank == 200
    assert body_blank["state"]["entity"] == "FieldIT-WhiteLabel"
    assert body_blank["state"]["isolated"] is True


def test_check_route_preconditions_direct_normalization_and_validation() -> None:
    state = {
        "matter_id": "MAT-20261228-050",
        "gates": {"03-m1": "APPROVED", "02": "PENDING"},
    }
    ok_bad, code_bad, err_bad = stage_guards.check_route_preconditions(
        "POST /api/state", state, matter_id="MAT-20261228-050", target_stage="99-BOGUS"
    )
    assert not ok_bad
    assert code_bad == 400
    assert err_bad["error"] == "INVALID_STAGE"

    ok_02c, code_02c, err_02c = stage_guards.check_route_preconditions(
        "POST /api/state", state, matter_id="MAT-20261228-050", target_stage="02C"
    )
    assert not ok_02c
    assert code_02c == 409
    assert err_02c["error"] == "STAGE_PRECONDITION_FAILED"
    assert err_02c["blocking_gate"]["stage"] == "02"


# ---------------------------------------------------------------------------
# 6. Patch-merge reinject state & target-stage quote guard
# ---------------------------------------------------------------------------


def test_reinject_route_precondition_uses_target_stage_quote_guard() -> None:
    spec = stage_guards.STAGE_ROUTE_PRECONDITIONS["POST /api/matters/<id>/reinject"]
    assert spec.require_quote is False
    assert spec.require_quote_when_post_quote is True
    assert spec.block_frozen is True
    assert spec.check_target_stage_predecessors is True


def test_handle_reinject_partial_tma_payload_preserves_metadata_and_merges_discovery_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-060"
    db.create_matter(
        "internal",
        mid,
        entity="FieldIT",
        isolated=True,
        nickname="Field Rack Audit",
        intake_summary="24-port PoE switch swap in MDF closet",
    )
    prior_discovery = {
        "cad_archetype": "rack_mount_bracket",
        "site_contact": "Jane Doe",
        "constraints": ["Zero downtime cutover"],
    }
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "revision": "v2.3",
            "selectedStage": "04",
            "discovery_json": prior_discovery,
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
        },
        allow_quote_approval=True,
        allow_protected_gates=True,
    )

    code, body = flightdeck_app.handle_reinject(
        mid,
        {"matter_id": mid, "source": "telegram-mini-app"},
        tenant_id="internal",
    )
    assert code == 200
    assert body["ok"] is True
    assert body["selectedStage"] == "04"

    persisted = db.get_state("internal", mid)
    assert persisted["entity"] == "FieldIT"
    assert persisted["nickname"] == "Field Rack Audit"
    assert persisted["intake_summary"] == "24-port PoE switch swap in MDF closet"
    assert persisted["revision"] == "v2.3"
    assert persisted["selectedStage"] == "04"

    merged_disc = json.loads(persisted["discovery_json"])
    assert merged_disc["cad_archetype"] == "rack_mount_bracket"
    assert merged_disc["site_contact"] == "Jane Doe"
    assert merged_disc["constraints"] == ["Zero downtime cutover"]
    assert merged_disc["last_reinject"]["matter_id"] == mid
    assert merged_disc["last_reinject"]["source"] == "telegram-mini-app"


def test_handle_reinject_pre_quote_03m1_allowed_and_post_quote_02_blocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-061"
    db.create_matter(
        "internal",
        mid,
        entity="FieldIT",
        isolated=True,
        nickname="Pre-Quote Gate Test",
        intake_summary="Initial discovery notes",
    )

    # Post-quote target 02 on an unapproved matter -> 409 QUOTE_BRAKE_ENGAGED
    code_02, body_02 = flightdeck_app.handle_reinject(
        mid,
        {"matter_id": mid, "next_stage": "02", "inference_summary": "Should block"},
        tenant_id="internal",
    )
    assert code_02 == 409
    _assert_structured_error(body_02, "QUOTE_BRAKE_ENGAGED", mid)
    assert db.get_state("internal", mid)["selectedStage"] == "00"

    # Pre-quote target 03-m1 on an unapproved matter -> 200 OK and updates selectedStage
    code_m1, body_m1 = flightdeck_app.handle_reinject(
        mid,
        {
            "matter_id": mid,
            "next_stage": "03-m1",
            "inference_summary": "Ready for commercial quote review",
            "locked_specs": ["NEMA 4X enclosure"],
        },
        tenant_id="internal",
    )
    assert code_m1 == 200
    assert body_m1["ok"] is True
    assert body_m1["selectedStage"] == "03-m1"
    persisted = db.get_state("internal", mid)
    assert persisted["selectedStage"] == "03-m1"
    assert persisted["nickname"] == "Pre-Quote Gate Test"
    assert persisted["entity"] == "FieldIT"
    assert "Ready for commercial quote review" in persisted["intake_summary"]
    assert "NEMA 4X enclosure" in persisted["intake_summary"]
    assert persisted["gates"]["03-m1"] == "ACTIVE"


@pytest.mark.parametrize("approved_verdict", ["APPROVED", "PILOT_ZERO"])
def test_handle_reinject_does_not_downgrade_approved_03m1_verdict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, approved_verdict: str
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-062"
    db.create_matter("internal", mid, entity="FieldIT", nickname="Approved Quote Keep")
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": approved_verdict}},
        allow_quote_approval=True,
    )

    code, body = flightdeck_app.handle_reinject(
        mid,
        {"matter_id": mid, "next_stage": "03-m1", "inference_summary": "Updated notes"},
        tenant_id="internal",
    )
    assert code == 200
    assert body["selectedStage"] == "03-m1"
    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["03-m1"] == approved_verdict


def test_handle_reinject_rejects_cross_entity_reassignment_with_409(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-063"
    db.create_matter(
        "internal",
        mid,
        entity="FieldIT",
        isolated=True,
        nickname="FieldIT Isolation Matter",
        intake_summary="Preserve FieldIT pricing",
    )
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED"}},
        allow_quote_approval=True,
    )
    before = db.get_state("internal", mid)

    code, body = flightdeck_app.handle_reinject(
        mid,
        {"matter_id": mid, "entity": "SpatialOps", "next_stage": "02", "nickname": "Hijacked"},
        tenant_id="internal",
    )
    assert code == 409
    assert body["error"] == "ENTITY_MISMATCH"
    assert body["current_entity"] == "FieldIT"
    assert body["requested_entity"] == "SpatialOps"

    after = db.get_state("internal", mid)
    assert after["entity"] == "FieldIT"
    assert after["nickname"] == "FieldIT Isolation Matter"
    assert after["quote_usd"] == pytest.approx(before["quote_usd"])
    assert after["full_value_usd"] == pytest.approx(before["full_value_usd"])
    assert after["overhead_floor_usd"] == pytest.approx(before["overhead_floor_usd"])


def test_post_state_entity_switch_after_approval_preserves_pricing_and_whitelabel_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261230-071"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Approved Entity Switch", intake_summary="Bracket")
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED"}},
        allow_quote_approval=True,
    )
    approved = db.get_state("internal", mid)
    assert approved["entity"] == "SpatialOps"

    # Switching entity from SpatialOps to SLCreations preserves approved quote values
    h_switch = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_switch,
        "/api/state",
        {"matter_id": mid, "entity": "SLCreations"},
    )
    assert h_switch.status_code == 200
    switched = db.get_state("internal", mid)
    assert switched["entity"] == "SLCreations"
    assert switched["gates"]["03-m1"] == "APPROVED"
    assert switched["quote_usd"] == pytest.approx(approved["quote_usd"])
    assert switched["full_value_usd"] == pytest.approx(approved["full_value_usd"])
    assert switched["overhead_floor_usd"] == pytest.approx(approved["overhead_floor_usd"])
    assert switched["pricing_tier"] == approved["pricing_tier"]

    # White-label isolation lock remains enforced on post-approval entity updates
    h_wl_bad = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_wl_bad,
        "/api/state",
        {"matter_id": mid, "entity": "FieldIT-WhiteLabel", "isolated": False},
    )
    assert h_wl_bad.status_code == 409
    _assert_structured_error(h_wl_bad.json_body, "WHITELABEL_ISOLATION_LOCKED", mid)

    h_wl_ok = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_wl_ok,
        "/api/state",
        {"matter_id": mid, "entity": "FieldIT-WhiteLabel", "isolated": True},
    )
    assert h_wl_ok.status_code == 200
    wl_state = db.get_state("internal", mid)
    assert wl_state["entity"] == "FieldIT-WhiteLabel"
    assert wl_state["isolated"] is True
    assert wl_state["quote_usd"] == pytest.approx(approved["quote_usd"])
    assert wl_state["full_value_usd"] == pytest.approx(approved["full_value_usd"])
    assert wl_state["overhead_floor_usd"] == pytest.approx(approved["overhead_floor_usd"])


@pytest.mark.parametrize("approved_verdict", ["APPROVED", "PILOT_ZERO"])
def test_post_state_rejects_null_quote_fields_after_approval_with_no_db_mutation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, approved_verdict: str
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261230-072"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Null Quote Lock", intake_summary="Chassis")
    initial_breakdown = {"summary": "Locked breakdown", "full_value_usd": 6400.0}
    initial_items = [{"title": "Fabrication", "qty": 1.0, "unit": "ea", "unit_price": 1600.0, "amount": 1600.0}]
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "pricing_tier": "PARTNER_25",
            "quote_usd": 1600.0,
            "full_value_usd": 6400.0,
            "overhead_floor_usd": 900.0,
            "quote_breakdown": initial_breakdown,
            "quote_line_items": initial_items,
            "gates": {"03-m1": approved_verdict},
        },
        allow_quote_approval=True,
    )

    for locked_field in (
        "pricing_tier",
        "quote_usd",
        "full_value_usd",
        "overhead_floor_usd",
        "quote_breakdown",
        "quote_line_items",
    ):
        h_null = _DummyHandler("/api/state")
        routes_stage01.handle_post_stage01(h_null, "/api/state", {"matter_id": mid, locked_field: None})
        assert h_null.status_code == 409, f"Expected 409 for {locked_field}=None, got {h_null.status_code}"
        _assert_structured_error(h_null.json_body, "QUOTE_BRAKE_ENGAGED", mid)
        assert h_null.json_body["locked_field"] == locked_field
        assert h_null.json_body["blocking_gate"]["stage"] == "03-m1"
        assert h_null.json_body["blocking_gate"]["verdict"] == approved_verdict
        assert h_null.json_body["gates"]["03-m1"] == approved_verdict

    after = db.get_state("internal", mid)
    assert after["pricing_tier"] == "PARTNER_25"
    assert after["quote_usd"] == pytest.approx(1600.0)
    assert after["full_value_usd"] == pytest.approx(6400.0)
    assert after["overhead_floor_usd"] == pytest.approx(900.0)
    assert json.loads(after["quote_breakdown"]) == initial_breakdown
    assert len(after["quote_line_items"]) == 1
    assert after["quote_line_items"][0]["title"] == "Fabrication"


def test_db_update_state_defense_in_depth_and_unapproved_null_safety(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid_approved = "MAT-20261230-073"
    db.create_matter("internal", mid_approved, entity="SpatialOps", nickname="Direct Lock", intake_summary="Mount")
    initial_breakdown = {"summary": "Approved breakdown"}
    initial_items = [{"title": "Design", "qty": 4.0, "unit": "hr", "unit_price": 150.0, "amount": 600.0}]
    db.update_state(
        "internal",
        {
            "matter_id": mid_approved,
            "pricing_tier": "PARTNER_25",
            "quote_usd": 1800.0,
            "full_value_usd": 7200.0,
            "overhead_floor_usd": 1100.0,
            "quote_breakdown": initial_breakdown,
            "quote_line_items": initial_items,
            "gates": {"03-m1": "APPROVED"},
        },
        allow_quote_approval=True,
    )

    # Direct db.update_state with allow_quote_approval=False ignores locked commercial mutations & entity repricing
    after_direct = db.update_state(
        "internal",
        {
            "matter_id": mid_approved,
            "entity": "SLCreations",
            "nickname": "Metadata Updated",
            "pricing_tier": "FULL",
            "quote_usd": 1.0,
            "full_value_usd": 2.0,
            "overhead_floor_usd": 3.0,
            "quote_breakdown": {"tampered": True},
            "quote_line_items": [{"title": "Tampered", "qty": 1.0, "unit": "ea", "unit_price": 1.0, "amount": 1.0}],
        },
        allow_quote_approval=False,
    )
    assert after_direct["entity"] == "SLCreations"
    assert after_direct["nickname"] == "Metadata Updated"
    assert after_direct["pricing_tier"] == "PARTNER_25"
    assert after_direct["quote_usd"] == pytest.approx(1800.0)
    assert after_direct["full_value_usd"] == pytest.approx(7200.0)
    assert after_direct["overhead_floor_usd"] == pytest.approx(1100.0)
    assert json.loads(after_direct["quote_breakdown"]) == initial_breakdown
    assert len(after_direct["quote_line_items"]) == 1
    assert after_direct["quote_line_items"][0]["title"] == "Design"

    # Authorized POST /api/stage03m1/approve (allow_quote_approval=True) still updates pricing
    h_approve = _DummyHandler("/api/stage03m1/approve")
    routes_stage01.handle_post_stage01(
        h_approve,
        "/api/stage03m1/approve",
        {
            "matter_id": mid_approved,
            "pricing_tier": "FULL",
            "full_value_usd": 7500.0,
            "overhead_floor_usd": 1200.0,
            "quote_usd": 7500.0,
        },
    )
    assert h_approve.status_code == 200
    reapproved = db.get_state("internal", mid_approved)
    assert reapproved["pricing_tier"] == "FULL"
    assert reapproved["quote_usd"] == pytest.approx(7500.0)
    assert reapproved["full_value_usd"] == pytest.approx(7500.0)
    assert reapproved["overhead_floor_usd"] == pytest.approx(1200.0)

    # Unapproved matter with None quote fields never persists literal "None" and never raises TypeError
    mid_unapproved = "MAT-20261230-074"
    db.create_matter("internal", mid_unapproved, entity="SpatialOps", nickname="Unapproved Nulls", intake_summary="Clip")
    before_unapproved = db.get_state("internal", mid_unapproved)
    after_unapproved = db.update_state(
        "internal",
        {
            "matter_id": mid_unapproved,
            "nickname": "Still Valid",
            "pricing_tier": None,
            "full_value_usd": None,
            "overhead_floor_usd": None,
            "quote_usd": None,
            "quote_breakdown": None,
            "quote_line_items": None,
        },
    )
    assert after_unapproved["nickname"] == "Still Valid"
    assert after_unapproved["pricing_tier"] == before_unapproved["pricing_tier"]
    assert after_unapproved["pricing_tier"] != "None"
    assert after_unapproved["quote_breakdown"] == before_unapproved["quote_breakdown"]
    assert after_unapproved["quote_breakdown"] != "None"
    assert after_unapproved["quote_usd"] == pytest.approx(before_unapproved["quote_usd"])
    assert after_unapproved["full_value_usd"] == pytest.approx(before_unapproved["full_value_usd"])
    assert after_unapproved["overhead_floor_usd"] == pytest.approx(before_unapproved["overhead_floor_usd"])
