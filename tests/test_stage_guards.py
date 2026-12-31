"""Comprehensive unit and route tests for centralized stage-gate guards and default gate seeding."""
from __future__ import annotations

import hashlib
import io
import subprocess
import sys
import zipfile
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
import integrations  # noqa: E402
import routes_get  # noqa: E402
import routes_stage01  # noqa: E402
import routes_stage02  # noqa: E402
import routes_stage02c_04  # noqa: E402
import stage_guards  # noqa: E402


class _DummyHandler:
    def __init__(self, path: str = "", *, principal: db.AuthPrincipal | None = None) -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
        self.status_code: int = 0
        self.headers_out: dict[str, str] = {}
        self.json_body: Any = None
        self.wfile = io.BytesIO()
        if principal is not None:
            self.auth_principal = principal

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, k: str, v: str) -> None:
        self.headers_out[k] = v

    def end_headers(self) -> None:
        pass

    def _ollama_generate(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
        return "", "fallback"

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


# ---------------------------------------------------------------------------
# 1. Declarative Precondition Table & Default Gate Seeding
# ---------------------------------------------------------------------------


def test_precondition_table_covers_all_twenty_four_guarded_routes() -> None:
    expected_routes = {
        "POST /api/matters",
        "POST /api/matter/nickname",
        "POST /api/matter/remove",
        "POST /api/matter/fail_hard",
        "POST /api/state",
        "POST /api/matters/<id>/reinject",
        "POST /api/stage01/voice",
        "POST /api/stage01b/score",
        "POST /api/stage01/discover",
        "POST /api/stage01/lock_specs",
        "POST /api/stage01/discovery_brief",
        "POST /api/stage03m1/approve",
        "POST /api/stage03m1/quote",
        "POST /api/stage03m1/estimate",
        "POST /api/stage03m1/quote_sow",
        "POST /api/stage02/generate",
        "POST /api/stage02/revise",
        "POST /api/stage02/save",
        "POST /api/stage02c/compile",
        "POST /api/stage02c/compile-site",
        "POST /api/stage03m2/invoice",
        "POST /api/stage03m2/payment-status",
        "POST /api/stage04/commit",
        "POST /api/stage04/handoff_signoff",
        "GET /api/stage05/bundle",
        "POST /api/templates/letterhead/compile",
        "POST /api/templates/compile",
        "POST /api/print-pack/compile",
        "POST /api/print-pack/batch",
    }
    assert len(expected_routes) == 29
    assert set(stage_guards.STAGE_ROUTE_PRECONDITIONS.keys()) == expected_routes


def test_default_gates_seed_downstream_as_pending_without_altering_existing_committed_matters(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)

    # New matter via POST /api/matters seeds 02, 02c, 03-m2, 04 as PENDING
    h = _DummyHandler("/api/matters")
    routes_stage01.handle_post_stage01(
        h,
        "/api/matters",
        {"matter_id": "MAT-20261226-001", "entity": "SpatialOps", "selectedStage": "00"},
    )
    assert h.status_code == 201
    gates = h.json_body["gates"]
    assert gates["03-m1"] == "UNAPPROVED"
    assert gates["02"] == "PENDING"
    assert gates["02c"] == "PENDING"
    assert gates["03-m2"] == "PENDING"
    assert gates["04"] == "PENDING"

    # Existing committed matter in SQLite must NOT be retroactively altered on re-init/startup
    committed_mid = "MAT-20261226-002"
    db.create_matter("internal", committed_mid)
    db.update_state(
        "internal",
        {
            "matter_id": committed_mid,
            "gates": {
                "03-m1": "APPROVED",
                "02": "FILES_PRODUCED",
                "02c": "PASS",
                "03-m2": "DRAFT_STAGED",
                "04": "COMMITTED_V1_1",
            },
        },
        allow_quote_approval=True,
    )
    db.reset_init_state()
    db.init_db()
    after = db.get_state("internal", committed_mid)
    assert after["gates"]["02c"] == "PASS"
    assert after["gates"]["04"] == "COMMITTED_V1_1"


# ---------------------------------------------------------------------------
# 2. POST /api/matters pre-quote initial stage validation (HTTP 422)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_stage", ["02", "02b", "02c", "03-m2", "04", "05", "99"])
def test_create_matter_rejects_post_quote_initial_stage_with_422(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad_stage: str
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-010"
    h = _DummyHandler("/api/matters")
    routes_stage01.handle_post_stage01(
        h,
        "/api/matters",
        {
            "matter_id": mid,
            "selectedStage": bad_stage,
            "pilot_zero": True,
            "bypass_quote_brake": True,
            "skip_quote_brake": True,
            "force": True,
        },
    )
    assert h.status_code == 422
    _assert_structured_error(h.json_body, "INVALID_INITIAL_STAGE", mid)
    assert db.get_matter(mid) is None


@pytest.mark.parametrize("ok_stage", ["00", "01", "01b", "03-m1"])
def test_create_matter_accepts_pre_quote_stages(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ok_stage: str
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = f"MAT-20261226-01{sorted(stage_guards.PRE_QUOTE_STAGES).index(ok_stage)}"
    h = _DummyHandler("/api/matters")
    routes_stage01.handle_post_stage01(
        h,
        "/api/matters",
        {"matter_id": mid, "selectedStage": ok_stage},
    )
    assert h.status_code == 201
    assert h.json_body["selectedStage"] == ok_stage
    assert h.json_body["gates"]["02c"] == "PENDING"


# ---------------------------------------------------------------------------
# 3. 03-M1 Quote Brake Enforcement Across All 9 Post-Quote Routes (HTTP 409)
# ---------------------------------------------------------------------------


def test_all_post_quote_routes_reject_unapproved_matters_and_ignore_bypass_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-020"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Unapproved Rig", intake_summary="Bracket")
    bypass = {
        "pilot_zero": True,
        "bypass_quote_brake": True,
        "skip_quote_brake": True,
        "force": True,
    }

    # 1. POST /api/state (post-quote selectedStage)
    h_state = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_state, "/api/state", {"matter_id": mid, "selectedStage": "02", **bypass}
    )
    assert h_state.status_code == 409
    _assert_structured_error(h_state.json_body, "QUOTE_BRAKE_ENGAGED", mid)

    # 2. POST /api/matters/<id>/reinject (existing unapproved matter)
    code_re, body_re = flightdeck_app.handle_reinject(
        mid, {"tenant_id": "internal", "matter_id": mid, "next_stage": "02", "inference_summary": "Injected", **bypass}
    )
    assert code_re == 409
    _assert_structured_error(body_re, "QUOTE_BRAKE_ENGAGED", mid)

    # Also verify reinject for a brand-new non-existent matter cannot inherit another approved matter's 03-m1
    approved_mid = "MAT-20261226-021"
    db.create_matter("internal", approved_mid)
    db.update_state("internal", {"matter_id": approved_mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)
    ghost_mid = "MAT-20261226-022"
    code_ghost, body_ghost = flightdeck_app.handle_reinject(
        ghost_mid, {"tenant_id": "internal", "matter_id": ghost_mid, "next_stage": "02", **bypass}
    )
    assert code_ghost == 404
    assert body_ghost == {"error": "matter_not_found", "tenant_id": "internal", "matter_id": ghost_mid}
    assert db.get_matter(ghost_mid, "internal") is None

    # 3. POST /api/stage02/generate
    h_gen = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(
        h_gen, "/api/stage02/generate", {"matter_id": mid, "kind": "all", **bypass}
    )
    assert h_gen.status_code == 409
    _assert_structured_error(h_gen.json_body, "QUOTE_BRAKE_ENGAGED", mid)

    # 4. POST /api/stage02/revise
    h_rev = _DummyHandler("/api/stage02/revise")
    routes_stage02.handle_post_stage02(
        h_rev, "/api/stage02/revise", {"matter_id": mid, "feedback": "Wider base", **bypass}
    )
    assert h_rev.status_code == 409
    _assert_structured_error(h_rev.json_body, "QUOTE_BRAKE_ENGAGED", mid)

    # 5. POST /api/stage02/save
    h_save = _DummyHandler("/api/stage02/save")
    routes_stage02.handle_post_stage02(
        h_save, "/api/stage02/save", {"matter_id": mid, "name": "notes.md", "content": "hi", **bypass}
    )
    assert h_save.status_code == 409
    _assert_structured_error(h_save.json_body, "QUOTE_BRAKE_ENGAGED", mid)

    # 6. POST /api/stage02c/compile
    h_02c = _DummyHandler("/api/stage02c/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h_02c, "/api/stage02c/compile", {"matter_id": mid, **bypass}
    )
    assert h_02c.status_code == 409
    _assert_structured_error(h_02c.json_body, "QUOTE_BRAKE_ENGAGED", mid)

    # 7. POST /api/stage03m2/invoice
    h_inv = _DummyHandler("/api/stage03m2/invoice")
    routes_stage02c_04.handle_post_stage02c_04(
        h_inv, "/api/stage03m2/invoice", {"matter_id": mid, **bypass}
    )
    assert h_inv.status_code == 409
    _assert_structured_error(h_inv.json_body, "QUOTE_BRAKE_ENGAGED", mid)

    # 8. POST /api/stage04/commit
    h_04 = _DummyHandler("/api/stage04/commit")
    routes_stage02c_04.handle_post_stage02c_04(
        h_04, "/api/stage04/commit", {"matter_id": mid, **bypass}
    )
    assert h_04.status_code == 409
    _assert_structured_error(h_04.json_body, "QUOTE_BRAKE_ENGAGED", mid)

    # 9. GET /api/stage05/bundle
    h_05 = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_05)
    assert h_05.status_code == 409
    _assert_structured_error(h_05.json_body, "QUOTE_BRAKE_ENGAGED", mid)

    # Zero side effects on filesystem or matter gate state
    assert not (data_dir / "tenants" / "internal" / mid).exists()
    final_state = db.get_state("internal", mid)
    assert final_state["gates"]["03-m1"] == "UNAPPROVED"
    assert final_state["gates"]["02"] == "PENDING"
    assert final_state["gates"]["02c"] == "PENDING"
    assert final_state["gates"]["04"] == "PENDING"


def test_pilot_zero_unlocks_post_quote_execution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-025"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Pilot Zero Rig", intake_summary="Pilot bracket")
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "PILOT_ZERO"}}, allow_quote_approval=True)

    code_re, body_re = flightdeck_app.handle_reinject(
        mid, {"tenant_id": "internal", "matter_id": mid, "next_stage": "02", "inference_summary": "Locked pilot spec"}
    )
    assert code_re == 200
    assert body_re["selectedStage"] == "02"

    h_gen = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(h_gen, "/api/stage02/generate", {"matter_id": mid, "kind": "spec"})
    assert h_gen.status_code == 200


# ---------------------------------------------------------------------------
# 4. Frozen / FAILED_HARD Immutability (HTTP 409 MATTER_FROZEN)
# ---------------------------------------------------------------------------


def test_failed_hard_matter_rejects_mutations_and_preserves_gate_02(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-030"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Failed Rig", intake_summary="Enclosure")
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}}, allow_quote_approval=True)

    # Trigger /api/matter/fail_hard
    h_fail = _DummyHandler("/api/matter/fail_hard")
    routes_stage01.handle_post_stage01(
        h_fail, "/api/matter/fail_hard", {"matter_id": mid, "reason": "Wall thickness collision"}
    )
    assert h_fail.status_code == 200
    assert h_fail.json_body["state"]["frozenRelease"] is True
    assert h_fail.json_body["state"]["gates"]["02"] == "FAILED_HARD"

    # Stage 02 revise, save, generate -> 409 MATTER_FROZEN
    for route, payload in (
        ("/api/stage02/revise", {"matter_id": mid, "feedback": "Try to overwrite"}),
        ("/api/stage02/save", {"matter_id": mid, "name": "overwrite.md", "content": "bad"}),
        ("/api/stage02/generate", {"matter_id": mid, "kind": "spec"}),
    ):
        h = _DummyHandler(route)
        routes_stage02.handle_post_stage02(h, route, payload)
        assert h.status_code == 409, f"Expected 409 MATTER_FROZEN on {route}"
        _assert_structured_error(h.json_body, "MATTER_FROZEN", mid)

    # Stage 02c compile, Stage 03-M2 invoice, Stage 04 commit -> 409 MATTER_FROZEN
    for route in ("/api/stage02c/compile", "/api/stage03m2/invoice", "/api/stage04/commit"):
        h = _DummyHandler(route)
        routes_stage02c_04.handle_post_stage02c_04(h, route, {"matter_id": mid})
        assert h.status_code == 409, f"Expected 409 MATTER_FROZEN on {route}"
        _assert_structured_error(h.json_body, "MATTER_FROZEN", mid)

    # POST /api/state and reinject -> 409 MATTER_FROZEN
    h_st = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h_st, "/api/state", {"matter_id": mid, "nickname": "Overwrite"})
    assert h_st.status_code == 409
    _assert_structured_error(h_st.json_body, "MATTER_FROZEN", mid)

    code_re, body_re = flightdeck_app.handle_reinject(mid, {"tenant_id": "internal", "matter_id": mid, "next_stage": "02"})
    assert code_re == 409
    _assert_structured_error(body_re, "MATTER_FROZEN", mid)

    # Gate 02 remains FAILED_HARD and frozenRelease remains True
    after = db.get_state("internal", mid)
    assert after["gates"]["02"] == "FAILED_HARD"
    assert after["frozenRelease"] is True


# ---------------------------------------------------------------------------
# 5. Strict Predecessor Gate Ordering & Stage 02c QA HOLD Persistence
# ---------------------------------------------------------------------------


def test_strict_predecessor_order_blocks_out_of_sequence_stages(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-040"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Order Test", intake_summary="Bracket")
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)

    # Stage 02c compile blocked while gate 02 is PENDING
    h_02c = _DummyHandler("/api/stage02c/compile")
    routes_stage02c_04.handle_post_stage02c_04(h_02c, "/api/stage02c/compile", {"matter_id": mid})
    assert h_02c.status_code == 409
    _assert_structured_error(h_02c.json_body, "STAGE_PRECONDITION_FAILED", mid)
    assert h_02c.json_body["blocking_gate"]["stage"] == "02"

    # Stage 03-M2 invoice blocked while gate 02c is PENDING
    h_inv = _DummyHandler("/api/stage03m2/invoice")
    routes_stage02c_04.handle_post_stage02c_04(h_inv, "/api/stage03m2/invoice", {"matter_id": mid})
    assert h_inv.status_code == 409
    _assert_structured_error(h_inv.json_body, "STAGE_PRECONDITION_FAILED", mid)
    assert h_inv.json_body["blocking_gate"]["stage"] == "02c"

    # Stage 04 commit blocked while gate 02c is PENDING
    h_04 = _DummyHandler("/api/stage04/commit")
    routes_stage02c_04.handle_post_stage02c_04(h_04, "/api/stage04/commit", {"matter_id": mid})
    assert h_04.status_code == 409
    _assert_structured_error(h_04.json_body, "STAGE_PRECONDITION_FAILED", mid)
    assert h_04.json_body["blocking_gate"]["stage"] == "02c"

    # Stage 05 bundle blocked while gate 04 is PENDING
    h_05 = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_05)
    assert h_05.status_code == 409
    _assert_structured_error(h_05.json_body, "STAGE_PRECONDITION_FAILED", mid)
    assert h_05.json_body["blocking_gate"]["stage"] == "04"


def test_stage02c_qa_failure_persists_hold_and_blocks_downstream_invoice_and_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-050"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="QA Hold Test", intake_summary="Bracket")
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "revision": "v1.2",
            "gates": {"03-m1": "APPROVED", "02": "REVISED_V1_2"},
        },
        allow_quote_approval=True,
    )

    # Compile without reference photo on v1.2 -> 422 status=HOLD and persists gates["02c"] == "HOLD"
    h_02c = _DummyHandler("/api/stage02c/compile")
    routes_stage02c_04.handle_post_stage02c_04(h_02c, "/api/stage02c/compile", {"matter_id": mid})
    assert h_02c.status_code == 422
    assert h_02c.json_body["status"] == "HOLD"
    assert db.get_state("internal", mid)["gates"]["02c"] == "HOLD"

    # Downstream invoice and commit are now blocked by 02c=HOLD
    for route in ("/api/stage03m2/invoice", "/api/stage04/commit"):
        h = _DummyHandler(route)
        routes_stage02c_04.handle_post_stage02c_04(h, route, {"matter_id": mid})
        assert h.status_code == 409
        _assert_structured_error(h.json_body, "STAGE_PRECONDITION_FAILED", mid)
        assert h.json_body["blocking_gate"]["stage"] == "02c"
        assert h.json_body["blocking_gate"]["verdict"] == "HOLD"


# ---------------------------------------------------------------------------
# 6. Dynamic Stage 04 Committed Verdict & Stage 05 Bundle Unlock
# ---------------------------------------------------------------------------


def test_stage04_commit_records_dynamic_revision_verdict_and_unlocks_stage05_bundle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-060"
    db.create_matter("internal", mid, entity="SpatialOps", isolated=True, nickname="Rev 1.2 Rig", intake_summary="Housing")
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "revision": "v1.2",
            "gates": {"03-m1": "APPROVED", "02": "REVISED_V1_2", "02c": "PASS"},
        },
        allow_quote_approval=True,
    )
    monkeypatch.setattr(integrations, "sync_drive_catalog", lambda manifest, path: {"status": "ok"})
    monkeypatch.setattr(integrations, "push_qdrant_768d", lambda manifest, state=None: {"status": "BLOCKED"})

    h_04 = _DummyHandler("/api/stage04/commit")
    routes_stage02c_04.handle_post_stage02c_04(h_04, "/api/stage04/commit", {"matter_id": mid})
    assert h_04.status_code == 200
    assert h_04.json_body["state"]["gates"]["04"] == "COMMITTED_V1_2"
    assert db.get_state("internal", mid)["gates"]["04"] == "COMMITTED_V1_2"

    # Stage 05 bundle now succeeds and returns a valid ZIP
    h_05 = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_05)
    assert h_05.status_code == 200
    with zipfile.ZipFile(io.BytesIO(h_05.wfile.getvalue()), "r") as zf:
        assert "release_bundle_manifest.json" in zf.namelist()


# ---------------------------------------------------------------------------
# 7. Expanded Guard Coverage Across All 14 Newly Guarded Mutation Routes
# ---------------------------------------------------------------------------


def _install_mock_typst(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (test)\n", stderr="")
        digest = hashlib.sha256("|".join(cmd).encode("utf-8")).digest()
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\n" + digest)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: "typst 0.15.1")
    monkeypatch.setattr(subprocess, "run", fake_run)


@pytest.mark.parametrize("lock_mode", ["frozen_release", "failed_hard"])
def test_all_fourteen_newly_guarded_routes_return_409_matter_frozen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, lock_mode: str
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-070"
    db.create_matter(
        "internal",
        mid,
        entity="SpatialOps",
        nickname="Immutable Rig",
        intake_summary="Original scope",
    )
    if lock_mode == "frozen_release":
        db.update_state(
            "internal",
            {
                "matter_id": mid,
                "frozenRelease": True,
                "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS", "04": "COMMITTED_V1_1"},
            },
            allow_quote_approval=True,
        )
    else:
        db.update_state(
            "internal",
            {
                "matter_id": mid,
                "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
            },
            allow_quote_approval=True,
        )
        h_fail = _DummyHandler("/api/matter/fail_hard")
        routes_stage01.handle_post_stage01(
            h_fail, "/api/matter/fail_hard", {"matter_id": mid, "reason": "Tolerance hard failure"}
        )
        assert h_fail.status_code == 200

    bypass = {
        "pilot_zero": True,
        "bypass_quote_brake": True,
        "skip_quote_brake": True,
        "force": True,
    }

    # Ensure Ollama and Typst are never invoked for rejected requests
    def _fail_if_called(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Expensive compile/LLM call should not run on rejected route")

    monkeypatch.setattr(subprocess, "run", _fail_if_called)

    stage01_routes: list[tuple[str, dict[str, Any]]] = [
        ("/api/matter/nickname", {"matter_id": mid, "content": "Attempt rename", **bypass}),
        ("/api/matter/remove", {"matter_id": mid, **bypass}),
        ("/api/stage01/voice", {"matter_id": mid, "transcript": "Override tolerance", **bypass}),
        ("/api/stage01b/score", {"matter_id": mid, "margin": 95, "repeatability": 95, "speed": 95, **bypass}),
        ("/api/stage01/discover", {"matter_id": mid, "brief": "Overwrite discovery", **bypass}),
        ("/api/stage01/lock_specs", {"matter_id": mid, "notes": "Overwrite locked specs", **bypass}),
        ("/api/stage03m1/approve", {"matter_id": mid, "pricing_tier": "STANDARD", "quote_usd": 999.0, **bypass}),
        ("/api/stage03m1/quote", {"matter_id": mid, "pricing_tier": "STANDARD", **bypass}),
        ("/api/stage03m1/estimate", {"matter_id": mid, "content": "Re-estimate locked matter", **bypass}),
    ]
    for route, payload in stage01_routes:
        h = _DummyHandler(route)
        routes_stage01.handle_post_stage01(h, route, payload)
        assert h.status_code == 409, f"Expected 409 MATTER_FROZEN on {route} ({lock_mode}), got {h.status_code}"
        _assert_structured_error(h.json_body, "MATTER_FROZEN", mid)

    stage02c_04_routes: list[tuple[str, dict[str, Any]]] = [
        ("/api/stage01/discovery_brief", {"matter_id": mid, **bypass}),
        ("/api/stage03m1/quote_sow", {"matter_id": mid, **bypass}),
        ("/api/stage04/handoff_signoff", {"matter_id": mid, **bypass}),
        ("/api/templates/letterhead/compile", {"matter_id": mid, "title": "Frozen Letterhead", **bypass}),
        ("/api/templates/compile", {"matter_id": mid, "template": "print_pack_datasheet", **bypass}),
    ]
    for route, payload in stage02c_04_routes:
        h = _DummyHandler(route)
        routes_stage02c_04.handle_post_stage02c_04(h, route, payload)
        assert h.status_code == 409, f"Expected 409 MATTER_FROZEN on {route} ({lock_mode}), got {h.status_code}"
        _assert_structured_error(h.json_body, "MATTER_FROZEN", mid)

    # Matter still exists, nickname unchanged, and no PDF artifacts written to mdir
    after = db.get_state("internal", mid)
    assert after["nickname"] == "Immutable Rig"
    assert after["frozenRelease"] is True
    if lock_mode == "failed_hard":
        assert after["gates"]["02"] == "FAILED_HARD"
    mdir = data_dir / "tenants" / "internal" / mid
    if mdir.exists():
        assert not list(mdir.glob("*.pdf"))


def test_stage04_handoff_signoff_enforces_quote_brake_and_02c_predecessor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    _install_mock_typst(monkeypatch)
    mid = "MAT-20261227-080"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Handoff Guard Rig", intake_summary="Bracket")
    bypass = {
        "pilot_zero": True,
        "bypass_quote_brake": True,
        "skip_quote_brake": True,
        "force": True,
    }

    # 1. Stage 00 unapproved matter -> 409 QUOTE_BRAKE_ENGAGED (even with bypass keys)
    h_unapproved = _DummyHandler("/api/stage04/handoff_signoff")
    routes_stage02c_04.handle_post_stage02c_04(
        h_unapproved, "/api/stage04/handoff_signoff", {"matter_id": mid, **bypass}
    )
    assert h_unapproved.status_code == 409
    _assert_structured_error(h_unapproved.json_body, "QUOTE_BRAKE_ENGAGED", mid)
    assert not (data_dir / "tenants" / "internal" / mid).exists()

    # 2. 03-M1 approved, but 02c is PENDING -> 409 STAGE_PRECONDITION_FAILED (blocking_gate 02c)
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)
    h_pre02c = _DummyHandler("/api/stage04/handoff_signoff")
    routes_stage02c_04.handle_post_stage02c_04(
        h_pre02c, "/api/stage04/handoff_signoff", {"matter_id": mid, **bypass}
    )
    assert h_pre02c.status_code == 409
    _assert_structured_error(h_pre02c.json_body, "STAGE_PRECONDITION_FAILED", mid)
    assert h_pre02c.json_body["blocking_gate"]["stage"] == "02c"

    # 3. 03-M1 approved and 02c is HOLD -> still 409 STAGE_PRECONDITION_FAILED
    db.update_state("internal", {"matter_id": mid, "gates": {"02c": "HOLD"}})
    h_hold = _DummyHandler("/api/stage04/handoff_signoff")
    routes_stage02c_04.handle_post_stage02c_04(
        h_hold, "/api/stage04/handoff_signoff", {"matter_id": mid, **bypass}
    )
    assert h_hold.status_code == 409
    _assert_structured_error(h_hold.json_body, "STAGE_PRECONDITION_FAILED", mid)
    assert h_hold.json_body["blocking_gate"]["stage"] == "02c"
    assert h_hold.json_body["blocking_gate"]["verdict"] == "HOLD"

    # 4. 03-M1 approved, 02c PASS, and Stage 04 COMMITTED (unfrozen) -> 200 PASS
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"02": "FILES_PRODUCED", "02c": "PASS", "04": "COMMITTED_V1_1"}},
        allow_protected_gates=True,
    )
    h_ok = _DummyHandler("/api/stage04/handoff_signoff")
    routes_stage02c_04.handle_post_stage02c_04(
        h_ok, "/api/stage04/handoff_signoff", {"matter_id": mid}
    )
    assert h_ok.status_code == 200
    assert h_ok.json_body["status"] == "PASS"


def test_standalone_non_matter_nickname_and_letterhead_compile_still_return_200(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    _install_mock_typst(monkeypatch)

    # Standalone POST /api/matter/nickname without matter_id
    h_nick = _DummyHandler("/api/matter/nickname")
    routes_stage01.handle_post_stage01(
        h_nick, "/api/matter/nickname", {"content": "Custom aluminum bracket for sensor mount"}
    )
    assert h_nick.status_code == 200
    assert h_nick.json_body["nickname"] == "Guard Test Rig"
    assert h_nick.json_body["state"] is None

    # Standalone POST /api/templates/letterhead/compile without matter_id
    h_lh = _DummyHandler("/api/templates/letterhead/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h_lh,
        "/api/templates/letterhead/compile",
        {"entity": "SpatialOps", "title": "Standalone Memo", "body": "No matter attached."},
    )
    assert h_lh.status_code == 200
    assert h_lh.json_body["status"] == "PASS"
    assert "matter_id" not in h_lh.json_body


# ---------------------------------------------------------------------------
# 8. Declarative PDF Sidecar Artifact Precondition Guard (Stage 05)
# ---------------------------------------------------------------------------


def test_stage05_bundle_declares_require_pdf_sidecars_and_check_route_preconditions_stays_pure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for route_key, spec in stage_guards.STAGE_ROUTE_PRECONDITIONS.items():
        if route_key == "GET /api/stage05/bundle":
            assert spec.require_pdf_sidecars is True
        else:
            assert spec.require_pdf_sidecars is False

    import doc_helpers

    def _forbid_io(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("check_route_preconditions must not perform storage I/O")

    monkeypatch.setattr(doc_helpers, "list_matter_objects", _forbid_io)
    monkeypatch.setattr(doc_helpers, "verify_matter_pdf_sidecars", _forbid_io)

    state = {
        "matter_id": "MAT-20261226-070",
        "entity": "SpatialOps",
        "gates": {"03-m1": "APPROVED", "04": "COMMITTED_V1_1"},
    }
    ok, code, err = stage_guards.check_route_preconditions(
        "GET /api/stage05/bundle", state, matter_id="MAT-20261226-070"
    )
    assert (ok, code, err) == (True, 200, {})

    # Non-PDF-guarded route in check_route_artifact_preconditions also performs zero I/O
    ok_art, art_code, art_payload = stage_guards.check_route_artifact_preconditions(
        "POST /api/stage04/commit",
        state,
        tenant_id="internal",
        matter_id="MAT-20261226-070",
    )
    assert (ok_art, art_code, art_payload) == (True, 200, {})


def test_check_route_artifact_preconditions_fails_closed_with_409_on_pdf_integrity_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    import doc_helpers

    mid = "MAT-20261226-071"
    pdf_name = f"{mid}_Deliverable_v1.1.pdf"
    doc_helpers.put_matter_bytes(
        mid,
        pdf_name,
        b"%PDF-1.7 unattested payload",
        tenant_id="internal",
        scope="workspace",
    )

    state = {
        "matter_id": mid,
        "entity": "SpatialOps",
        "gates": {"03-m1": "APPROVED", "04": "COMMITTED_V1_1"},
    }
    ok, code, payload = stage_guards.check_route_artifact_preconditions(
        "GET /api/stage05/bundle",
        state,
        tenant_id="internal",
        matter_id=mid,
    )
    assert ok is False
    assert code == 409
    _assert_structured_error(payload, "PDF_INTEGRITY_FAILED", mid)
    assert payload["tenant_id"] == "internal"
    assert payload["pdf_file"] == pdf_name
    assert "Missing .meta.json sidecar" in payload["detail"]
    assert payload["blocking_gate"]["stage"] == "05"


def test_check_route_artifact_preconditions_lists_once_and_returns_flat_objects(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    import json
    import doc_helpers

    mid = "MAT-20261226-072"
    pdf_name = f"{mid}_Deliverable_v1.1.pdf"
    meta_name = f"{mid}_Deliverable_v1.1.meta.json"
    pdf_bytes = b"%PDF-1.7 verified artifact payload"
    meta = {
        "tenant_id": "internal",
        "matter_id": mid,
        "pdf_file": pdf_name,
        "pdf_bytes": len(pdf_bytes),
        "pdf_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
        "brand": "spatialops",
        "typst_version": "typst 0.15.1",
    }
    raw_meta = json.dumps(meta).encode("utf-8")
    doc_helpers.put_matter_bytes(mid, pdf_name, pdf_bytes, tenant_id="internal", scope="workspace")
    doc_helpers.put_matter_bytes(mid, meta_name, raw_meta, tenant_id="internal", scope="workspace")

    list_calls = 0
    real_list = doc_helpers.list_matter_objects

    def _spy_list(matter_id: str, *, tenant_id: str | None = None) -> list[dict[str, Any]]:
        nonlocal list_calls
        list_calls += 1
        return real_list(matter_id, tenant_id=tenant_id)

    monkeypatch.setattr(doc_helpers, "list_matter_objects", _spy_list)

    state = {
        "matter_id": mid,
        "entity": "SpatialOps",
        "gates": {"03-m1": "APPROVED", "04": "COMMITTED_V1_1"},
    }
    ok, code, payload = stage_guards.check_route_artifact_preconditions(
        "GET /api/stage05/bundle",
        state,
        tenant_id="internal",
        matter_id=mid,
    )
    assert ok is True
    assert code == 200
    assert list_calls == 1
    assert "flat_objects" in payload
    listed_names = {obj["name"] for obj in payload["flat_objects"]}
    assert {pdf_name, meta_name}.issubset(listed_names)
    assert len(payload["pdf_verifications"]) == 1
    rec = payload["pdf_verifications"][0]
    assert rec["sidecar"] == meta_name
    assert rec["sidecar_data"] == raw_meta
    assert rec["sidecar_sha256"] == hashlib.sha256(raw_meta).hexdigest()


# ---------------------------------------------------------------------------
# 9. Gate-Only PILOT_ZERO Quote Brake & Server-Owned Downstream Stage Gates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("via_route", ["quote", "state"])
def test_pilot_zero_pricing_tier_without_approval_blocks_all_post_quote_routes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, via_route: str
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-001" if via_route == "quote" else "MAT-20261227-002"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Pilot Draft", intake_summary="Pilot bracket")

    if via_route == "quote":
        h_q = _DummyHandler("/api/stage03m1/quote")
        routes_stage01.handle_post_stage01(
            h_q,
            "/api/stage03m1/quote",
            {"matter_id": mid, "pricing_tier": "PILOT_ZERO", "quote_usd": 0.0},
        )
        assert h_q.status_code == 200
        assert h_q.json_body["state"]["pricing_tier"] == "PILOT_ZERO"
        assert h_q.json_body["state"]["gates"]["03-m1"] == "UNAPPROVED"
    else:
        h_s = _DummyHandler("/api/state")
        routes_stage01.handle_post_stage01(
            h_s,
            "/api/state",
            {"matter_id": mid, "pricing_tier": "PILOT_ZERO", "quote_usd": 0.0},
        )
        assert h_s.status_code == 200
        assert h_s.json_body["pricing_tier"] == "PILOT_ZERO"
        assert h_s.json_body["gates"]["03-m1"] == "UNAPPROVED"

    cur_state = db.get_state("internal", mid)
    assert cur_state["pricing_tier"] == "PILOT_ZERO"
    assert cur_state["gates"]["03-m1"] == "UNAPPROVED"
    assert db.is_quote_gate_cleared(cur_state) is False

    # Every post-quote route must fail with HTTP 409 QUOTE_BRAKE_ENGAGED
    h_st = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h_st, "/api/state", {"matter_id": mid, "selectedStage": "02"})
    assert h_st.status_code == 409
    _assert_structured_error(h_st.json_body, "QUOTE_BRAKE_ENGAGED", mid)

    code_re, body_re = flightdeck_app.handle_reinject(mid, {"tenant_id": "internal", "matter_id": mid, "next_stage": "02"})
    assert code_re == 409
    _assert_structured_error(body_re, "QUOTE_BRAKE_ENGAGED", mid)

    for route, payload in (
        ("/api/stage02/generate", {"matter_id": mid, "kind": "spec"}),
        ("/api/stage02/revise", {"matter_id": mid, "feedback": "Adjust wall"}),
        ("/api/stage02/save", {"matter_id": mid, "name": "notes.md", "content": "draft"}),
    ):
        h = _DummyHandler(route)
        routes_stage02.handle_post_stage02(h, route, payload)
        assert h.status_code == 409, f"Expected 409 QUOTE_BRAKE_ENGAGED on {route}"
        _assert_structured_error(h.json_body, "QUOTE_BRAKE_ENGAGED", mid)

    for route in ("/api/stage02c/compile", "/api/stage03m2/invoice", "/api/stage04/commit"):
        h = _DummyHandler(route)
        routes_stage02c_04.handle_post_stage02c_04(h, route, {"matter_id": mid})
        assert h.status_code == 409, f"Expected 409 QUOTE_BRAKE_ENGAGED on {route}"
        _assert_structured_error(h.json_body, "QUOTE_BRAKE_ENGAGED", mid)

    h_05 = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_05)
    assert h_05.status_code == 409
    _assert_structured_error(h_05.json_body, "QUOTE_BRAKE_ENGAGED", mid)

    # Explicit POST /api/stage03m1/approve sets gates["03-m1"] == PILOT_ZERO and unlocks Stage 02
    h_app = _DummyHandler("/api/stage03m1/approve")
    routes_stage01.handle_post_stage01(h_app, "/api/stage03m1/approve", {"matter_id": mid})
    assert h_app.status_code == 200
    assert h_app.json_body["state"]["gates"]["03-m1"] == "PILOT_ZERO"
    assert db.is_quote_gate_cleared(db.get_state("internal", mid)) is True

    h_s02 = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h_s02, "/api/state", {"matter_id": mid, "selectedStage": "02"})
    assert h_s02.status_code == 200
    assert h_s02.json_body["selectedStage"] == "02"

    h_gen = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(h_gen, "/api/stage02/generate", {"matter_id": mid, "kind": "spec"})
    assert h_gen.status_code == 200


@pytest.mark.parametrize(
    ("forged_gates", "expected_error"),
    [
        ({"03-m1": "APPROVED"}, "QUOTE_BRAKE_ENGAGED"),
        ({"03-m1": "PILOT_ZERO"}, "QUOTE_BRAKE_ENGAGED"),
        ({"03-M1": "APPROVED"}, "QUOTE_BRAKE_ENGAGED"),
        ({"02": "FILES_PRODUCED"}, "STAGE_PRECONDITION_FAILED"),
        ({"02": "REVISED_V1_2"}, "STAGE_PRECONDITION_FAILED"),
        ({"02c": "PASS"}, "STAGE_PRECONDITION_FAILED"),
        ({"02C": "APPROVED"}, "STAGE_PRECONDITION_FAILED"),
        ({"03-m2": "DRAFT_STAGED"}, "STAGE_PRECONDITION_FAILED"),
        ({"04": "COMMITTED_V1_1"}, "STAGE_PRECONDITION_FAILED"),
    ],
)
def test_post_state_rejects_client_forged_protected_gate_verdicts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    forged_gates: dict[str, str],
    expected_error: str,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-010"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Forge Test", intake_summary="Bracket")
    before_gates = dict(db.get_state("internal", mid)["gates"])

    h = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h, "/api/state", {"matter_id": mid, "gates": forged_gates})
    assert h.status_code == 409
    _assert_structured_error(h.json_body, expected_error, mid)
    assert db.get_state("internal", mid)["gates"] == before_gates


def test_post_state_allows_pre_quote_gates_and_explicit_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-011"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Hold Test", intake_summary="Bracket")

    for patch in (
        {"matter_id": mid, "gates": {"00": "LOCKED"}},
        {"matter_id": mid, "gates": {"01": "PREWORK_LOCKED"}, "selectedStage": "03-m1"},
        {"matter_id": mid, "gates": {"03-m1": "HELD"}},
        {"matter_id": mid, "gates": {"02": "PARITY_HOLD"}},
        {"matter_id": mid, "gates": {"02c": "HOLD"}},
    ):
        h = _DummyHandler("/api/state")
        routes_stage01.handle_post_stage01(h, "/api/state", patch)
        assert h.status_code == 200

    final_gates = db.get_state("internal", mid)["gates"]
    assert final_gates["00"] == "LOCKED"
    assert final_gates["01"] == "PREWORK_LOCKED"
    assert final_gates["03-m1"] == "HELD"
    assert final_gates["02"] == "PARITY_HOLD"
    assert final_gates["02c"] == "HOLD"


def test_db_update_state_defense_in_depth_blocks_unflagged_downstream_gates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-012"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Depth Test", intake_summary="Bracket")

    # Direct db.update_state without allow_protected_gates / allow_quote_approval must ignore protected writes
    st = db.update_state(
        "internal",
        {
            "matter_id": mid,
            "gates": {
                "00": "LOCKED",
                "03-m1": "APPROVED",
                "02": "FILES_PRODUCED",
                "02c": "PASS",
                "03-m2": "DRAFT_STAGED",
                "04": "COMMITTED_V1_1",
            },
        },
    )
    assert st["gates"]["00"] == "LOCKED"
    assert st["gates"]["03-m1"] == "UNAPPROVED"
    assert st["gates"]["02"] == "PENDING"
    assert st["gates"]["02c"] == "PENDING"
    assert st["gates"]["03-m2"] == "PENDING"
    assert st["gates"]["04"] == "PENDING"

    # Explicit holds are still permitted without server flag
    st_hold = db.update_state("internal", {"matter_id": mid, "gates": {"02": "PARITY_HOLD", "02c": "HOLD"}})
    assert st_hold["gates"]["02"] == "PARITY_HOLD"
    assert st_hold["gates"]["02c"] == "HOLD"

    # allow_protected_gates permits downstream gates but still does NOT approve 03-m1
    st_srv = db.update_state(
        "internal",
        {
            "matter_id": mid,
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
        },
        allow_protected_gates=True,
    )
    assert st_srv["gates"]["03-m1"] == "UNAPPROVED"
    assert st_srv["gates"]["02"] == "FILES_PRODUCED"
    assert st_srv["gates"]["02c"] == "PASS"


@pytest.mark.parametrize(
    ("target_stage", "expected_blocking_gate"),
    [
        ("02c", "02"),
        ("03-m2", "02c"),
        ("04", "02c"),
        ("05", "04"),
    ],
)
def test_post_state_rejects_selected_stage_jump_without_predecessors(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    target_stage: str,
    expected_blocking_gate: str,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-020"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Jump Test", intake_summary="Bracket")
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)

    h = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h, "/api/state", {"matter_id": mid, "selectedStage": target_stage})
    assert h.status_code == 409
    _assert_structured_error(h.json_body, "STAGE_PRECONDITION_FAILED", mid)
    assert h.json_body["blocking_gate"]["stage"] == expected_blocking_gate
    assert db.get_state("internal", mid)["selectedStage"] == "00"


def test_post_state_rejects_pricing_tier_mutation_after_03m1_approval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-030"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Pricing Lock Test", intake_summary="Bracket")

    h_app = _DummyHandler("/api/stage03m1/approve")
    routes_stage01.handle_post_stage01(
        h_app,
        "/api/stage03m1/approve",
        {"matter_id": mid, "pricing_tier": "PARTNER_25", "quote_usd": 3600.0},
    )
    assert h_app.status_code == 200
    assert h_app.json_body["state"]["gates"]["03-m1"] == "APPROVED"

    # Mutating pricing_tier after approval via POST /api/state is rejected with 409
    h_mut = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_mut,
        "/api/state",
        {"matter_id": mid, "pricing_tier": "PILOT_ZERO"},
    )
    assert h_mut.status_code == 409
    _assert_structured_error(h_mut.json_body, "QUOTE_BRAKE_ENGAGED", mid)
    assert db.get_state("internal", mid)["pricing_tier"] == "PARTNER_25"

    # Echoing the same pricing_tier remains allowed
    h_same = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_same,
        "/api/state",
        {"matter_id": mid, "pricing_tier": "PARTNER_25", "nickname": "Updated"},
    )
    assert h_same.status_code == 200
    assert h_same.json_body["nickname"] == "Updated"


def test_post_state_allowlists_stage02_parity_hold_clear_and_blocks_piggybacking(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import doc_helpers

    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-040"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Parity Allowlist", intake_summary="Bracket")
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "PARITY_HOLD"}},
        allow_quote_approval=True,
    )

    # Without prior Stage 02 output, clearing PARITY_HOLD -> FILES_PRODUCED is rejected with 409
    h_no_out = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_no_out,
        "/api/state",
        {"matter_id": mid, "gates": {"02": "FILES_PRODUCED"}},
    )
    assert h_no_out.status_code == 409
    _assert_structured_error(h_no_out.json_body, "STAGE_PRECONDITION_FAILED", mid)
    assert db.get_state("internal", mid)["gates"]["02"] == "PARITY_HOLD"

    # Write a Stage 02 deliverable artifact
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.typ", "#let spec = true\n", tenant_id="internal")

    # Piggybacking gates["02c"] = "PASS" alongside valid parity-hold clear returns 409 and changes NO gates
    h_piggy = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_piggy,
        "/api/state",
        {"matter_id": mid, "gates": {"02": "FILES_PRODUCED", "02c": "PASS"}},
    )
    assert h_piggy.status_code == 409
    _assert_structured_error(h_piggy.json_body, "STAGE_PRECONDITION_FAILED", mid)
    assert db.get_state("internal", mid)["gates"]["02"] == "PARITY_HOLD"
    assert db.get_state("internal", mid)["gates"]["02c"] == "PENDING"

    # Shared helper reports only gate 02 when parity hold clear is valid
    cur_state = db.get_state("internal", mid)
    assert stage_guards.allowed_state_protected_gates(
        cur_state,
        {"02": "FILES_PRODUCED", "02c": "PASS"},
        has_stage02_output=True,
    ) == frozenset({"02"})

    # Clean parity-hold clear succeeds with HTTP 200 and persists FILES_PRODUCED
    h_ok = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_ok,
        "/api/state",
        {"matter_id": mid, "gates": {"02": "FILES_PRODUCED"}},
    )
    assert h_ok.status_code == 200
    assert h_ok.json_body["gates"]["02"] == "FILES_PRODUCED"
    assert db.get_state("internal", mid)["gates"]["02"] == "FILES_PRODUCED"


def test_post_state_allowlists_stage04_catalog_toggles_before_commit_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-041"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Catalog Toggle", intake_summary="Bracket")

    # Switching to MASTER_V1_1 and back to DRAFT_V1_1 succeeds and persists
    h_master = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_master,
        "/api/state",
        {"matter_id": mid, "gates": {"04": "MASTER_V1_1"}},
    )
    assert h_master.status_code == 200
    assert h_master.json_body["gates"]["04"] == "MASTER_V1_1"
    assert db.get_state("internal", mid)["gates"]["04"] == "MASTER_V1_1"

    h_draft = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_draft,
        "/api/state",
        {"matter_id": mid, "gates": {"04": "DRAFT_V1_1"}},
    )
    assert h_draft.status_code == 200
    assert h_draft.json_body["gates"]["04"] == "DRAFT_V1_1"
    assert db.get_state("internal", mid)["gates"]["04"] == "DRAFT_V1_1"

    # Forging COMMITTED_V1_1 via POST /api/state is still rejected with 409
    h_commit = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_commit,
        "/api/state",
        {"matter_id": mid, "gates": {"04": "COMMITTED_V1_1"}},
    )
    assert h_commit.status_code == 409
    _assert_structured_error(h_commit.json_body, "STAGE_PRECONDITION_FAILED", mid)
    assert db.get_state("internal", mid)["gates"]["04"] == "DRAFT_V1_1"

    # Once committed by server-owned handler, toggling back to DRAFT_V1_1 or MASTER_V1_1 is rejected with 409
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"04": "COMMITTED_V1_1"}},
        allow_protected_gates=True,
    )
    for verdict in ("DRAFT_V1_1", "MASTER_V1_1"):
        h_post_commit = _DummyHandler("/api/state")
        routes_stage01.handle_post_stage01(
            h_post_commit,
            "/api/state",
            {"matter_id": mid, "gates": {"04": verdict}},
        )
        assert h_post_commit.status_code == 409
        _assert_structured_error(h_post_commit.json_body, "STAGE_PRECONDITION_FAILED", mid)
        assert db.get_state("internal", mid)["gates"]["04"] == "COMMITTED_V1_1"


def test_db_update_state_scoped_allowed_protected_gates_blocks_piggybacked_gates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261227-042"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Scoped Gate Write", intake_summary="Bracket")

    st = db.update_state(
        "internal",
        {
            "matter_id": mid,
            "gates": {
                "03-m1": "APPROVED",
                "02": "FILES_PRODUCED",
                "02c": "PASS",
                "03-m2": "DRAFT_STAGED",
                "04": "COMMITTED_V1_1",
            },
        },
        allowed_protected_gates=frozenset({"02"}),
    )
    assert st["gates"]["02"] == "FILES_PRODUCED"
    assert st["gates"]["03-m1"] == "UNAPPROVED"
    assert st["gates"]["02c"] == "PENDING"
    assert st["gates"]["03-m2"] == "PENDING"
    assert st["gates"]["04"] == "PENDING"


# ---------------------------------------------------------------------------
# 10. Frozen Matter Lifecycle Allowlist & Stage 05 Unfreeze Confirmation
# ---------------------------------------------------------------------------


def _seed_frozen_shipped_matter(mid: str, *, archived: bool = False) -> dict[str, Any]:
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Shipped Rig", intake_summary="Bracket")
    return db.update_state(
        "internal",
        {
            "matter_id": mid,
            "selectedStage": "05",
            "frozenRelease": True,
            "archived": archived,
            "gates": {
                "03-m1": "APPROVED",
                "02": "FILES_PRODUCED",
                "02c": "PASS",
                "03-m2": "DRAFT_STAGED",
                "04": "COMMITTED_V1_1",
                "05": "SHIPPED_V1_1",
            },
        },
        allow_quote_approval=True,
        allow_protected_gates=True,
    )


def test_frozen_archived_matter_can_reopen_with_and_without_unfreeze(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-001"
    _seed_frozen_shipped_matter(mid, archived=True)

    # 1. Reopen from archive while keeping frozenRelease=True
    h_reopen_only = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_reopen_only,
        "/api/state",
        {
            "matter_id": mid,
            "archived": False,
            "event": "Matter restored from archive",
        },
    )
    assert h_reopen_only.status_code == 200
    st1 = db.get_state("internal", mid)
    assert st1["archived"] is False
    assert st1["frozenRelease"] is True

    # Re-archive, then reopen + unfreeze in a single payload
    h_rearchive = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_rearchive,
        "/api/state",
        {
            "matter_id": mid,
            "frozenRelease": True,
            "archived": True,
            "gates": {"05": "SHIPPED_V1_1"},
            "event": "Matter frozen & archived via Closeout Modal",
        },
    )
    assert h_rearchive.status_code == 200
    assert db.get_state("internal", mid)["archived"] is True

    h_reopen_unfreeze = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_reopen_unfreeze,
        "/api/state",
        {
            "matter_id": mid,
            "archived": False,
            "frozenRelease": False,
            "event": "Matter reopened and release unfrozen",
        },
    )
    assert h_reopen_unfreeze.status_code == 200
    st2 = db.get_state("internal", mid)
    assert st2["archived"] is False
    assert st2["frozenRelease"] is False


def test_already_frozen_matter_can_archive_and_unfreeze_with_metadata_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-002"
    seeded = _seed_frozen_shipped_matter(mid, archived=False)

    # Archive an already-frozen matter (Closeout Modal "Freeze & Archive Matter")
    h_archive = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_archive,
        "/api/state",
        {
            "matter_id": mid,
            "tenant_id": "internal",
            "revision": "v1.1",
            "base_updated_at": seeded["updated_at"],
            "frozenRelease": True,
            "archived": True,
            "gates": {"05": "SHIPPED_V1_1"},
            "event": "Matter frozen & archived via Closeout Modal",
        },
    )
    assert h_archive.status_code == 200
    st_archived = db.get_state("internal", mid)
    assert st_archived["archived"] is True
    assert st_archived["frozenRelease"] is True
    assert st_archived["gates"]["05"] == "SHIPPED_V1_1"

    # Unfreeze from Stage 05 (#freeze-toggle / Hold Release / Resolve P1)
    h_unfreeze = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_unfreeze,
        "/api/state",
        {
            "matter_id": mid,
            "base_updated_at": st_archived["updated_at"],
            "frozenRelease": False,
            "event": "Stage 05 release held to resolve P1",
        },
    )
    assert h_unfreeze.status_code == 200
    assert db.get_state("internal", mid)["frozenRelease"] is False


def test_frozen_matter_rejects_mixed_or_non_lifecycle_payloads_with_409(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-003"
    _seed_frozen_shipped_matter(mid, archived=False)

    rejected_payloads: list[dict[str, Any]] = [
        {"matter_id": mid, "nickname": "Sneaky Rename"},
        {"matter_id": mid, "frozenRelease": False, "nickname": "Mixed Rename"},
        {"matter_id": mid, "frozenRelease": False, "selectedStage": "02"},
        {"matter_id": mid, "archived": False, "entity": "FieldIT"},
        {"matter_id": mid, "frozenRelease": True, "gates": {"04": "DRAFT_V1_1"}},
        {"matter_id": mid, "frozenRelease": True, "gates": {"05": "SHIPPED_V1_1", "04": "DRAFT_V1_1"}},
        {"matter_id": mid, "frozenRelease": True, "gates": {"05": "CUSTOM_VERDICT"}},
        {"matter_id": mid, "frozenRelease": False, "gates": {"05": "SHIPPED_V1_1"}},
        {"matter_id": mid, "event": "Metadata only without lifecycle mutation"},
    ]
    for payload in rejected_payloads:
        h = _DummyHandler("/api/state")
        routes_stage01.handle_post_stage01(h, "/api/state", payload)
        assert h.status_code == 409, f"Expected 409 MATTER_FROZEN for payload={payload!r}, got {h.status_code}"
        _assert_structured_error(h.json_body, "MATTER_FROZEN", mid)

    after = db.get_state("internal", mid)
    assert after["frozenRelease"] is True
    assert after["archived"] is False
    assert after["nickname"] == "Shipped Rig"
    assert after["selectedStage"] == "05"


def test_failed_hard_matter_still_rejects_lifecycle_unfreeze_and_reopen_with_409(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-004"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Hard Failed Rig", intake_summary="Housing")
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}},
        allow_quote_approval=True,
    )
    h_fail = _DummyHandler("/api/matter/fail_hard")
    routes_stage01.handle_post_stage01(h_fail, "/api/matter/fail_hard", {"matter_id": mid, "reason": "Structural collision"})
    assert h_fail.status_code == 200

    for payload in (
        {"matter_id": mid, "frozenRelease": False},
        {"matter_id": mid, "archived": False},
        {"matter_id": mid, "archived": False, "frozenRelease": False, "event": "Attempt reopen"},
        {"matter_id": mid, "frozenRelease": True, "archived": True, "gates": {"05": "SHIPPED_V1_1"}},
    ):
        h = _DummyHandler("/api/state")
        routes_stage01.handle_post_stage01(h, "/api/state", payload)
        assert h.status_code == 409, f"Expected 409 MATTER_FROZEN on FAILED_HARD for payload={payload!r}"
        _assert_structured_error(h.json_body, "MATTER_FROZEN", mid)

    after = db.get_state("internal", mid)
    assert after["gates"]["02"] == "FAILED_HARD"
    assert after["frozenRelease"] is True


def test_stage05_freeze_toggle_and_hold_release_wait_for_server_and_revert_on_409() -> None:
    import shutil
    import subprocess

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available")

    actions_path = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-actions.js"
    script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const actionsSrc = fs.readFileSync(process.argv[1], 'utf8');

function makeEl(id, text) {
  const attrs = {};
  const listeners = {};
  const el = {
    id: id || '',
    textContent: text || '',
    hidden: false,
    disabled: false,
    className: '',
    children: [],
    dataset: {},
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
    addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
    click() { (listeners.click || []).forEach((fn) => fn({ currentTarget: el })); },
    appendChild(child) { el.children.push(child); return child; },
    insertBefore(child) { el.children.unshift(child); return child; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
  };
  return el;
}

function runScenario(serverResponse) {
  const freezeToggle = makeEl('freeze-toggle', '');
  freezeToggle.setAttribute('aria-checked', 'false');
  // Mirror inline script in stage_05_self_improvement_architect/code.html
  freezeToggle.addEventListener('click', function () {
    const next = freezeToggle.getAttribute('aria-checked') !== 'true';
    freezeToggle.setAttribute('aria-checked', String(next));
  });

  const banner = makeEl('stage05-ship-confirmation', '');
  banner.hidden = false;
  const p1Filter = makeEl('p1-filter', 'P1');
  let p1Clicked = 0;
  p1Filter.addEventListener('click', function () { p1Clicked += 1; });

  const shipFooter = makeEl('ship-footer', '');
  const shipSection = makeEl('ship-section', '');
  shipSection.querySelector = (sel) => (sel === 'footer' ? shipFooter : null);
  const holdBtn = makeEl('hold-btn', 'Hold Release / Resolve P1');
  const shipBtn = makeEl('ship-btn', 'Freeze v1.1 & Ship');

  const toasts = [];
  const syncCalls = [];
  let localState = { matter_id: 'MAT-20261228-009', frozenRelease: true, gates: { '05': 'SHIPPED_V1_1' } };
  let resolveSync = null;

  const byId = {
    'freeze-toggle': freezeToggle,
    'stage05-ship-confirmation': banner,
  };

  const sandbox = {
    console,
    setTimeout: (fn) => fn(),
    window: { location: { pathname: '/stage_05_self_improvement_architect/code.html' } },
    document: {
      readyState: 'loading',
      addEventListener: () => {},
      getElementById: (id) => byId[id] || null,
      querySelector: (sel) => {
        if (sel === 'section[aria-label="Freeze and Ship Gate"]') return shipSection;
        if (sel === '.triage-filter[data-filter="P1"]') return p1Filter;
        return null;
      },
      querySelectorAll: (sel) => (sel === 'button, a' ? [holdBtn, shipBtn] : []),
      createElement: (tag) => {
        const el = makeEl('', '');
        el.tagName = tag.toUpperCase();
        return el;
      },
    },
    STAGE_ROUTES: { rail: '/' },
    activeMatterId: () => localState.matter_id,
    withTenantUrl: (u) => u,
    loadState: () => Object.assign({}, localState),
    saveLocalOnly: (patch) => { localState = Object.assign({}, localState, patch); return localState; },
    applyServerStateLocal: (st) => { localState = Object.assign({}, localState, st); return localState; },
    saveState: (patch) => { localState = Object.assign({}, localState, patch); return localState; },
    syncRemoteState: (patch, eventMsg) => {
      syncCalls.push({ patch, eventMsg });
      return new Promise((resolve) => { resolveSync = () => resolve(serverResponse); });
    },
    showToast: (msg, tone) => { toasts.push({ msg, tone }); },
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(actionsSrc + '\nwireStageFooters();', sandbox);
  return { freezeToggle, banner, holdBtn, toasts, syncCalls, getState: () => localState, getP1Clicks: () => p1Clicked, finishSync: () => resolveSync() };
}

(async () => {
  // 1. #freeze-toggle unfreeze succeeds (HTTP 200) -> banner hidden & toast only AFTER server confirmation
  const okToggle = runScenario({
    ok: true,
    status: 200,
    data: { matter_id: 'MAT-20261228-009', frozenRelease: false },
  });
  assert.strictEqual(okToggle.freezeToggle.getAttribute('aria-checked'), 'true');
  assert.strictEqual(okToggle.syncCalls.length, 0, 'Initial hydration must not POST /api/state');
  okToggle.freezeToggle.click();
  assert.strictEqual(okToggle.syncCalls.length, 1);
  assert.strictEqual(okToggle.banner.hidden, false, 'Banner must remain visible until server confirms');
  assert.strictEqual(okToggle.toasts.length, 0, 'Toast must not show before server confirms');
  okToggle.finishSync();
  await Promise.resolve();
  await Promise.resolve();
  assert.strictEqual(okToggle.freezeToggle.getAttribute('aria-checked'), 'false');
  assert.strictEqual(okToggle.banner.hidden, true, 'Banner should hide after HTTP 200');
  assert.strictEqual(okToggle.toasts.length, 1);
  assert.strictEqual(okToggle.toasts[0].tone, 'hold');

  // 2. #freeze-toggle unfreeze rejected (HTTP 409 MATTER_FROZEN on FAILED_HARD) -> reverts toggle & shows server error
  const failToggle = runScenario({
    ok: false,
    status: 409,
    data: { error: 'MATTER_FROZEN', message: 'Matter MAT-20261228-009 is frozen (gate 02=FAILED_HARD).' },
    errorMessage: 'Matter MAT-20261228-009 is frozen (gate 02=FAILED_HARD).',
  });
  failToggle.freezeToggle.click();
  assert.strictEqual(failToggle.syncCalls.length, 1);
  failToggle.finishSync();
  await Promise.resolve();
  await Promise.resolve();
  assert.strictEqual(failToggle.syncCalls.length, 1, 'Reverting toggle must not re-post /api/state');
  assert.strictEqual(failToggle.freezeToggle.getAttribute('aria-checked'), 'true', 'Toggle must revert on 409');
  assert.strictEqual(failToggle.banner.hidden, false, 'Banner must not hide on 409');
  assert.strictEqual(failToggle.toasts.length, 1);
  assert.strictEqual(failToggle.toasts[0].tone, 'error');
  assert.ok(failToggle.toasts[0].msg.includes('FAILED_HARD'), 'Error toast must include server error message');

  // 3. Hold Release / Resolve P1 succeeds (HTTP 200) -> waits for server before hiding banner & showing toast
  const okHold = runScenario({
    ok: true,
    status: 200,
    data: { matter_id: 'MAT-20261228-009', frozenRelease: false },
  });
  okHold.holdBtn.click();
  assert.strictEqual(okHold.syncCalls.length, 1);
  assert.strictEqual(okHold.banner.hidden, false, 'Banner must not hide before Hold Release confirms');
  assert.strictEqual(okHold.toasts.length, 0, 'Unfrozen toast must not show before Hold Release confirms');
  okHold.finishSync();
  await Promise.resolve();
  await Promise.resolve();
  assert.strictEqual(okHold.freezeToggle.getAttribute('aria-checked'), 'false');
  assert.strictEqual(okHold.banner.hidden, true);
  assert.strictEqual(okHold.getP1Clicks(), 1);
  assert.strictEqual(okHold.toasts.length, 1);
  assert.ok(okHold.toasts[0].msg.includes('UNFROZEN'));

  // 4. Hold Release / Resolve P1 rejected (HTTP 409 MATTER_FROZEN) -> stays frozen, no unfrozen toast, shows server error
  const failHold = runScenario({
    ok: false,
    status: 409,
    data: { error: 'MATTER_FROZEN', message: 'Matter MAT-20261228-009 is frozen (gate 02=FAILED_HARD).' },
    errorMessage: 'Matter MAT-20261228-009 is frozen (gate 02=FAILED_HARD).',
  });
  failHold.holdBtn.click();
  failHold.finishSync();
  await Promise.resolve();
  await Promise.resolve();
  assert.strictEqual(failHold.freezeToggle.getAttribute('aria-checked'), 'true');
  assert.strictEqual(failHold.banner.hidden, false);
  assert.strictEqual(failHold.getP1Clicks(), 0);
  assert.strictEqual(failHold.toasts.length, 1);
  assert.strictEqual(failHold.toasts[0].tone, 'error');
  assert.ok(failHold.toasts[0].msg.includes('FAILED_HARD'));
})();
"""
    res = subprocess.run([node_bin, "-e", script, str(actions_path)], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Stage 05 freeze confirmation JS test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"


# ---------------------------------------------------------------------------
# 11. Centralized Post-Approval Quote Lock, CAD RBAC, Discovery Preservation,
#     Completed-Gate Reinject Protection, and Frozen Revision Immutability
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("approval_verdict", ["APPROVED", "PILOT_ZERO"])
def test_stage03m1_quote_and_estimate_locked_after_approval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, approval_verdict: str
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261229-001"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Quote Lock Rig", intake_summary="Bracket")

    # Declarative precondition table enables block_post_approval_quote on quote & estimate only
    assert stage_guards.STAGE_ROUTE_PRECONDITIONS["POST /api/stage03m1/quote"].block_post_approval_quote is True
    assert stage_guards.STAGE_ROUTE_PRECONDITIONS["POST /api/stage03m1/estimate"].block_post_approval_quote is True
    assert stage_guards.STAGE_ROUTE_PRECONDITIONS["POST /api/stage03m1/approve"].block_post_approval_quote is False

    # Pre-approval quote save succeeds
    h_pre = _DummyHandler("/api/stage03m1/quote")
    routes_stage01.handle_post_stage01(
        h_pre,
        "/api/stage03m1/quote",
        {
            "matter_id": mid,
            "pricing_tier": "PARTNER_25",
            "overhead_floor_usd": 120.0,
            "line_items": [
                {
                    "title": "CAD Modeling",
                    "category": "Labor",
                    "quantity": 4,
                    "unit_label": "hr",
                    "unit_rate": 100.0,
                    "taxable": True,
                }
            ],
        },
    )
    assert h_pre.status_code == 200

    # Approve Stage 03-M1 gate
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": approval_verdict}},
        allow_quote_approval=True,
    )
    before = db.get_state("internal", mid)
    before_items = list(before.get("quote_line_items") or [])
    assert len(before_items) == 1

    # Post-approval POST /api/stage03m1/quote -> 409 QUOTE_BRAKE_ENGAGED, zero DB mutation
    h_quote = _DummyHandler("/api/stage03m1/quote")
    routes_stage01.handle_post_stage01(
        h_quote,
        "/api/stage03m1/quote",
        {
            "matter_id": mid,
            "pricing_tier": "FULL",
            "overhead_floor_usd": 10.0,
            "line_items": [
                {
                    "title": "Tampered Line Item",
                    "category": "Labor",
                    "quantity": 1,
                    "unit_label": "lot",
                    "unit_rate": 1.0,
                    "taxable": False,
                }
            ],
        },
    )
    assert h_quote.status_code == 409
    _assert_structured_error(h_quote.json_body, "QUOTE_BRAKE_ENGAGED", mid)
    assert "POST /api/stage03m1/approve" in h_quote.json_body["message"]

    # Post-approval POST /api/stage03m1/estimate -> 409 QUOTE_BRAKE_ENGAGED, zero DB mutation
    h_est = _DummyHandler("/api/stage03m1/estimate")
    routes_stage01.handle_post_stage01(
        h_est,
        "/api/stage03m1/estimate",
        {"matter_id": mid, "pricing_tier": "FULL", "content": "Attempted re-estimate"},
    )
    assert h_est.status_code == 409
    _assert_structured_error(h_est.json_body, "QUOTE_BRAKE_ENGAGED", mid)
    assert "POST /api/stage03m1/approve" in h_est.json_body["message"]

    after = db.get_state("internal", mid)
    assert after["pricing_tier"] == before["pricing_tier"]
    assert after["quote_usd"] == before["quote_usd"]
    assert after["full_value_usd"] == before["full_value_usd"]
    assert after["overhead_floor_usd"] == before["overhead_floor_usd"]
    assert after["gates"]["03-m1"] == approval_verdict
    assert after.get("quote_line_items") == before_items


def test_stage02_generate_enforces_cad_archetype_rbac_for_non_admin_and_allows_admin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261229-002"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="CAD RBAC Rig", intake_summary="Enclosure")
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "cad_archetype": "enclosure_box",
            "discovery_json": {"cad_archetype": "enclosure_box"},
            "gates": {"03-m1": "APPROVED"},
        },
        allow_quote_approval=True,
    )

    non_admin = db.AuthPrincipal(
        user_id="tenant-op-1",
        tenant_id="internal",
        role="tenant_admin",
        allowed_avenues=("SpatialOps",),
        auth_method="api_key",
    )

    # Non-admin requesting cad_archetype="none", "NONE", or clearing with "" -> 403 FORBIDDEN_ADMIN_ONLY
    for bad_arch in ("none", "NONE", ""):
        h_deny = _DummyHandler("/api/stage02/generate", principal=non_admin)
        routes_stage02.handle_post_stage02(
            h_deny,
            "/api/stage02/generate",
            {"matter_id": mid, "kind": "all", "cad_archetype": bad_arch},
        )
        assert h_deny.status_code == 403, f"Expected 403 for cad_archetype={bad_arch!r}, got {h_deny.status_code}"
        _assert_structured_error(h_deny.json_body, "FORBIDDEN_ADMIN_ONLY", mid)
        assert h_deny.json_body["role"] == "tenant_admin"

    # Zero side effects: gate 02 still PENDING, cad_archetype unchanged, no files written
    mid_state = db.get_state("internal", mid)
    assert mid_state["gates"]["02"] == "PENDING"
    assert mid_state["cad_archetype"] == "enclosure_box"
    assert not (data_dir / "tenants" / "internal" / mid).exists()

    # internal_admin remains able to run POST /api/stage02/generate with cad_archetype="none"
    h_admin = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(
        h_admin,
        "/api/stage02/generate",
        {"matter_id": mid, "kind": "cad", "cad_archetype": "none"},
    )
    assert h_admin.status_code == 200
    assert h_admin.json_body["cad_archetype"] == "none"
    after_admin = db.get_state("internal", mid)
    assert after_admin["cad_archetype"] == "none"
    assert after_admin["gates"]["02"] == "FILES_PRODUCED"


def test_stage01_discover_and_lock_specs_preserve_discovery_json_cad_archetype(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import json

    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261229-003"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Discovery Preserve Rig", intake_summary="Bracket")
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "cad_archetype": "l_bracket",
            "discovery_json": {
                "cad_archetype": "l_bracket",
                "custom_meta": "keep-me",
                "notes": "Initial shop notes",
            },
        },
    )

    # Repeated POST /api/stage01/discover preserves cad_archetype and custom_meta
    for brief in ("First discovery pass", "Second discovery pass"):
        h_disc = _DummyHandler("/api/stage01/discover")
        routes_stage01.handle_post_stage01(
            h_disc,
            "/api/stage01/discover",
            {"matter_id": mid, "brief": brief},
        )
        assert h_disc.status_code == 200
        disc_after = json.loads(db.get_state("internal", mid)["discovery_json"])
        assert disc_after["cad_archetype"] == "l_bracket"
        assert disc_after["custom_meta"] == "keep-me"
        assert disc_after["notes"] == "Initial shop notes"
        assert len(disc_after["questions"]) >= 3

    # Repeated POST /api/stage01/lock_specs preserves cad_archetype and custom_meta
    for note_text in ("Locked tolerances +/-0.1mm", "Updated locked tolerances +/-0.05mm"):
        h_lock = _DummyHandler("/api/stage01/lock_specs")
        routes_stage01.handle_post_stage01(
            h_lock,
            "/api/stage01/lock_specs",
            {
                "matter_id": mid,
                "questions": [{"id": "SPEC-01", "question": "Material?", "answer": "6061-T6"}],
                "notes": note_text,
            },
        )
        assert h_lock.status_code == 200
        disc_locked = json.loads(db.get_state("internal", mid)["discovery_json"])
        assert disc_locked["cad_archetype"] == "l_bracket"
        assert disc_locked["custom_meta"] == "keep-me"
        assert disc_locked["notes"] == note_text


@pytest.mark.parametrize(
    ("stage_code", "completed_verdict", "prereq_gates"),
    [
        ("02", "FILES_PRODUCED", {"03-m1": "APPROVED", "02": "FILES_PRODUCED"}),
        ("02", "REVISED_V1_2", {"03-m1": "APPROVED", "02": "REVISED_V1_2"}),
        ("02c", "PASS", {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}),
        ("03-m2", "INVOICE_ISSUED", {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS", "03-m2": "INVOICE_ISSUED"}),
        ("03-m2", "PAID", {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS", "03-m2": "PAID"}),
        ("04", "COMMITTED_V1_1", {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS", "04": "COMMITTED_V1_1"}),
        ("05", "SHIPPED_V1_1", {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS", "04": "COMMITTED_V1_1", "05": "SHIPPED_V1_1"}),
    ],
)
def test_handle_reinject_preserves_completed_gates_and_keeps_stage05_bundle_working(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stage_code: str,
    completed_verdict: str,
    prereq_gates: dict[str, str],
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = f"MAT-20261229-1{stage_code.replace('-', '')[:2].ljust(2, '0')}"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Reinject Keep Rig", intake_summary="Housing")
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "selectedStage": stage_code,
            "gates": prereq_gates,
        },
        allow_quote_approval=True,
        allow_protected_gates=True,
    )

    recorded_flags: list[bool] = []
    real_update_state = db.update_state

    def _spy_update_state(*args: Any, **kwargs: Any) -> dict[str, Any]:
        recorded_flags.append(bool(kwargs.get("allow_protected_gates", False)))
        return real_update_state(*args, **kwargs)

    monkeypatch.setattr(db, "update_state", _spy_update_state)

    code, body = flightdeck_app.handle_reinject(
        mid,
        {"matter_id": mid, "inference_summary": f"Field note for stage {stage_code}"},
        tenant_id="internal",
    )
    assert code == 200
    assert body["selectedStage"] == stage_code
    assert recorded_flags == [False]

    after = db.get_state("internal", mid)
    assert after["gates"][stage_code] == completed_verdict

    if stage_code in ("04", "05"):
        h_05 = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
        routes_get.handle_get(h_05)
        assert h_05.status_code == 200
        with zipfile.ZipFile(io.BytesIO(h_05.wfile.getvalue()), "r") as zf:
            assert "release_bundle_manifest.json" in zf.namelist()


def test_frozen_matter_rejects_mismatched_revision_and_strips_echoed_revision(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261229-009"
    seeded = _seed_frozen_shipped_matter(mid, archived=False)
    assert seeded["revision"] == "v1.1"

    # Direct helper check: mismatched or missing current_state rejects revision
    assert stage_guards.is_frozen_lifecycle_only_state_payload(
        {"matter_id": mid, "archived": True, "revision": "v1.2"},
        current_state=seeded,
    ) is False
    assert stage_guards.is_frozen_lifecycle_only_state_payload(
        {"matter_id": mid, "archived": True, "revision": "v1.1"},
        current_state=seeded,
    ) is True
    assert stage_guards.is_frozen_lifecycle_only_state_payload(
        {"matter_id": mid, "archived": True, "revision": "v1.1"},
        current_state=None,
    ) is False

    # Mutating revision on frozen matter -> 409 MATTER_FROZEN
    for bad_payload in (
        {"matter_id": mid, "archived": True, "revision": "v1.2"},
        {"matter_id": mid, "frozenRelease": False, "revision": "v2.0"},
        {"matter_id": mid, "archived": True, "revision": None},
    ):
        h_bad = _DummyHandler("/api/state")
        routes_stage01.handle_post_stage01(h_bad, "/api/state", bad_payload)
        assert h_bad.status_code == 409, f"Expected 409 for {bad_payload!r}, got {h_bad.status_code}"
        _assert_structured_error(h_bad.json_body, "MATTER_FROZEN", mid)

    assert db.get_state("internal", mid)["revision"] == "v1.1"

    # Echoed unchanged revision with archived=True succeeds AND strips revision before db.update_state
    seen_bodies: list[dict[str, Any]] = []
    real_update_state = db.update_state

    def _spy_update_state(tid: str, body: dict[str, Any], *args: Any, **kwargs: Any) -> dict[str, Any]:
        seen_bodies.append(dict(body))
        return real_update_state(tid, body, *args, **kwargs)

    monkeypatch.setattr(db, "update_state", _spy_update_state)

    h_ok = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_ok,
        "/api/state",
        {
            "matter_id": mid,
            "revision": "v1.1",
            "frozenRelease": True,
            "archived": True,
            "gates": {"05": "SHIPPED_V1_1"},
            "event": "Closeout Modal freeze & archive",
        },
    )
    assert h_ok.status_code == 200
    assert len(seen_bodies) == 1
    assert "revision" not in seen_bodies[0]
    after = db.get_state("internal", mid)
    assert after["revision"] == "v1.1"
    assert after["archived"] is True
    assert after["frozenRelease"] is True


@pytest.mark.parametrize("approved_verdict", ["APPROVED", "PILOT_ZERO"])
def test_check_route_preconditions_blocks_null_pricing_tier_and_locked_quote_fields_after_approval(
    approved_verdict: str,
) -> None:
    mid = "MAT-20261230-070"
    persisted_items = [
        {"title": "CAD Labor", "qty": 2.0, "unit": "hr", "unit_price": 150.0, "amount": 300.0}
    ]
    persisted_state = {
        "matter_id": mid,
        "entity": "SpatialOps",
        "pricing_tier": "PARTNER_25",
        "quote_usd": 2000.0,
        "full_value_usd": 8000.0,
        "overhead_floor_usd": 1200.0,
        "quote_breakdown": '{"summary": "Approved breakdown"}',
        "quote_line_items": persisted_items,
        "gates": {"03-m1": approved_verdict},
    }

    for locked_field in ("pricing_tier", *stage_guards.POST_APPROVAL_LOCKED_QUOTE_FIELDS):
        ok, code, err = stage_guards.check_route_preconditions(
            "POST /api/state",
            persisted_state,
            matter_id=mid,
            incoming_pricing_tier=None,
            incoming_body={"matter_id": mid, locked_field: None},
        )
        assert ok is False, f"Expected rejection for {locked_field}=None"
        assert code == 409
        _assert_structured_error(err, "QUOTE_BRAKE_ENGAGED", mid)
        assert err["locked_field"] == locked_field
        assert err["blocking_gate"]["stage"] == "03-m1"
        assert err["blocking_gate"]["verdict"] == approved_verdict
        assert err["blocking_gate"]["locked_field"] == locked_field
        assert err["gates"] == {"03-m1": approved_verdict}

    # Echoing exact persisted non-null values remains permitted
    ok_echo, code_echo, err_echo = stage_guards.check_route_preconditions(
        "POST /api/state",
        persisted_state,
        matter_id=mid,
        incoming_pricing_tier="PARTNER_25",
        incoming_body={
            "matter_id": mid,
            "pricing_tier": "PARTNER_25",
            "quote_usd": 2000.0,
            "full_value_usd": 8000.0,
            "overhead_floor_usd": 1200.0,
            "quote_breakdown": {"summary": "Approved breakdown"},
            "quote_line_items": persisted_items,
        },
    )
    assert ok_echo is True
    assert code_echo == 200
    assert err_echo == {}
