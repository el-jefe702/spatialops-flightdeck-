"""Backend unit and route tests for Stage 01b Million-O-Meter scoring and persistence."""
from __future__ import annotations

import io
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
import routes_stage01  # noqa: E402


class _DummyHandler:
    def __init__(self, path: str = "/api/stage01b/score") -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
        self.status_code: int = 0
        self.json_body: Any = None
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    created = db.create_matter("internal", entity="SpatialOps", nickname="Stage 01b Test")
    return str(created["matter_id"])


def test_unscored_matter_returns_none_viability_fields(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mid = _init_temp_db(monkeypatch, tmp_path)
    state = db.get_state("internal", mid)
    assert state["viability_score"] is None
    assert state["viability_factors"] is None


@pytest.mark.parametrize(
    "field,bad_value",
    [
        ("margin", True),
        ("repeatability", False),
        ("speed", None),
        ("margin", "abc"),
        ("repeatability", ""),
        ("speed", float("nan")),
        ("margin", float("inf")),
        ("repeatability", float("-inf")),
        ("speed", -0.1),
        ("margin", 100.1),
    ],
)
def test_stage01b_score_rejects_invalid_inputs_with_400(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    field: str,
    bad_value: Any,
) -> None:
    mid = _init_temp_db(monkeypatch, tmp_path)
    h = _DummyHandler("/api/stage01b/score")
    payload: dict[str, Any] = {
        "matter_id": mid,
        "margin": 80,
        "repeatability": 75,
        "speed": 70,
    }
    payload[field] = bad_value
    handled = routes_stage01.handle_post_stage01(h, "/api/stage01b/score", payload)
    assert handled is True
    assert h.status_code == 400
    assert h.json_body["error"] == "invalid_factor"
    assert h.json_body["field"] == field

    # State remains unscored after rejected request
    persisted = db.get_state("internal", mid)
    assert persisted["viability_score"] is None
    assert persisted["viability_factors"] is None


def test_stage01b_score_pilot_pass_and_persistence_across_reads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mid = _init_temp_db(monkeypatch, tmp_path)
    h = _DummyHandler("/api/stage01b/score")
    handled = routes_stage01.handle_post_stage01(
        h,
        "/api/stage01b/score",
        {"matter_id": mid, "margin": 82, "repeatability": 78, "speed": 75},
    )
    assert handled is True
    assert h.status_code == 200
    expected_score = round(82 * 0.4 + 78 * 0.35 + 75 * 0.25, 1)
    assert h.json_body["score"] == expected_score
    assert h.json_body["verdict"] == "PILOT_PASS"
    assert h.json_body["factors"] == {"margin": 82.0, "repeatability": 78.0, "speed": 75.0}
    assert h.json_body["state"]["viability_score"] == expected_score
    assert h.json_body["state"]["viability_factors"] == {
        "margin": 82.0,
        "repeatability": 78.0,
        "speed": 75.0,
    }
    assert h.json_body["state"]["gates"]["01b"] == "PILOT_PASS"

    # Subsequent get_state read preserves persisted score and factor breakdown
    reloaded = db.get_state("internal", mid)
    assert reloaded["viability_score"] == expected_score
    assert reloaded["viability_factors"] == {
        "margin": 82.0,
        "repeatability": 78.0,
        "speed": 75.0,
    }
    assert reloaded["gates"]["01b"] == "PILOT_PASS"


def test_stage01b_score_thresholds_exact_pass_hold_and_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mid = _init_temp_db(monkeypatch, tmp_path)

    # Exact 70.0 boundary -> PILOT_PASS
    h_pass = _DummyHandler("/api/stage01b/score")
    routes_stage01.handle_post_stage01(
        h_pass,
        "/api/stage01b/score",
        {"matter_id": mid, "margin": 70, "repeatability": 70, "speed": 70},
    )
    assert h_pass.status_code == 200
    assert h_pass.json_body["score"] == 70.0
    assert h_pass.json_body["verdict"] == "PILOT_PASS"

    # Below 70.0 -> HOLD_REVIEW
    h_hold = _DummyHandler("/api/stage01b/score")
    routes_stage01.handle_post_stage01(
        h_hold,
        "/api/stage01b/score",
        {"matter_id": mid, "margin": 50, "repeatability": 60, "speed": 40},
    )
    assert h_hold.status_code == 200
    assert h_hold.json_body["score"] == 51.0
    assert h_hold.json_body["verdict"] == "HOLD_REVIEW"

    # Explicit 0.0 score persists 0.0 (distinct from unscored None)
    h_zero = _DummyHandler("/api/stage01b/score")
    routes_stage01.handle_post_stage01(
        h_zero,
        "/api/stage01b/score",
        {"matter_id": mid, "margin": 0, "repeatability": 0, "speed": 0},
    )
    assert h_zero.status_code == 200
    assert h_zero.json_body["score"] == 0.0
    assert h_zero.json_body["verdict"] == "HOLD_REVIEW"
    reloaded = db.get_state("internal", mid)
    assert reloaded["viability_score"] == 0.0
    assert reloaded["viability_factors"] == {"margin": 0.0, "repeatability": 0.0, "speed": 0.0}


def test_stage01b_score_rejects_frozen_matter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mid = _init_temp_db(monkeypatch, tmp_path)
    db.update_state("internal", {"matter_id": mid, "frozenRelease": True})

    h = _DummyHandler("/api/stage01b/score")
    handled = routes_stage01.handle_post_stage01(
        h,
        "/api/stage01b/score",
        {"matter_id": mid, "margin": 90, "repeatability": 90, "speed": 90},
    )
    assert handled is True
    assert h.status_code in (409, 423)
    assert h.json_body["error"] == "MATTER_FROZEN"
    persisted = db.get_state("internal", mid)
    assert persisted["viability_score"] is None
