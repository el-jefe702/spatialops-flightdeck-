"""Regression tests ensuring unknown matter IDs fail closed with LookupError / HTTP 404."""
from __future__ import annotations

import io
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import app as flightdeck_app
import db
import recursive_self_improve as rsi
import routes_get
import routes_stage01
import routes_stage02
import routes_stage02c_04


UNKNOWN_MID = "MAT-20261226-999"


class _DummyHandler:
    def __init__(self, path: str = "/", headers: dict[str, str] | None = None) -> None:
        self.path = path
        self.headers = {"X-Tenant-Id": "internal", **(headers or {})}
        self.status_code: int | None = None
        self.json_body: Any = None
        self.headers_out: dict[str, str] = {}
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, key: str, value: str) -> None:
        self.headers_out[key] = value

    def end_headers(self) -> None:
        pass

    def _generate_nickname(self, content: str):
        return "Test Callsign", "preset"

    def _estimate_entity_quote(self, entity: str, content: str):
        return {
            "full_value_usd": 220.0,
            "partner_usd": 165.0,
            "ff_usd": 110.0,
            "overhead_floor_usd": 65.0,
            "inputs": {"design_hrs": 1.0},
            "source": "preset",
        }

    def _ollama_generate(self, *args: Any, **kwargs: Any):
        return "", "preset"


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    db.create_matter("internal", "MAT-20261216-001", entity="SpatialOps", nickname="Seeded Matter")
    return data_dir


def test_db_get_state_and_update_state_fail_closed_on_unknown_matter_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    existing = db.get_state("internal")
    existing_mid = existing["matter_id"]

    with pytest.raises(LookupError, match="matter_not_found"):
        db.get_state("internal", UNKNOWN_MID)

    with pytest.raises(LookupError, match="matter_not_found"):
        db.update_state("internal", {"matter_id": UNKNOWN_MID, "nickname": "Should Not Seed"})

    # Unknown matter must not have been auto-seeded, and existing matter must be untouched
    assert db.get_matter(UNKNOWN_MID, "internal") is None
    assert [m["matter_id"] for m in db.list_matters("internal", archived="all")] == [existing_mid]
    assert db.get_state("internal", existing_mid)["nickname"] == existing["nickname"]


def test_db_blank_or_omitted_matter_id_resolves_latest_and_errors_when_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    latest = db.get_state("internal")

    # Blank / whitespace strings behave like omitted matter_id
    assert db.get_state("internal", None)["matter_id"] == latest["matter_id"]
    assert db.get_state("internal", "")["matter_id"] == latest["matter_id"]
    assert db.get_state("internal", "   ")["matter_id"] == latest["matter_id"]

    updated = db.update_state("internal", {"matter_id": "   ", "nickname": "Whitespace Omitted"})
    assert updated["matter_id"] == latest["matter_id"]
    assert updated["nickname"] == "Whitespace Omitted"

    # Empty matters table returns empty_state for omitted matter_id,
    # fails closed on explicit unknown matter_id, and errors on update_state
    with db.get_conn() as conn:
        conn.execute("DELETE FROM matters")

    empty = db.get_state("internal")
    assert empty["empty"] is True
    assert empty["matter_id"] is None
    with pytest.raises(LookupError, match="matter_not_found"):
        db.get_state("internal", UNKNOWN_MID)
    with pytest.raises(LookupError, match="no_matters_exist|matter_not_found"):
        db.update_state("internal", {"nickname": "Empty Table"})
    with pytest.raises(LookupError, match="matter_not_found"):
        db.update_state("internal", {"matter_id": UNKNOWN_MID, "nickname": "Empty Table"})


@pytest.mark.parametrize(
    "path",
    [
        f"/api/esp32/hud?matter_id={UNKNOWN_MID}",
        f"/api/state?matter_id={UNKNOWN_MID}",
        f"/api/stage03m1/quote?matter_id={UNKNOWN_MID}",
        f"/api/stage02/files?matter_id={UNKNOWN_MID}",
        f"/api/stage02/file?matter_id={UNKNOWN_MID}&name=spec.md",
        f"/api/stage05/bundle?matter_id={UNKNOWN_MID}",
    ],
)
def test_get_routes_return_404_on_unknown_matter_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path: str
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    h = _DummyHandler(path)
    routes_get.handle_get(h)
    assert h.status_code == 404
    assert h.json_body["error"] == "matter_not_found"
    assert h.json_body["matter_id"] == UNKNOWN_MID


def test_get_state_without_matter_id_still_returns_latest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    expected_mid = db.get_state("internal")["matter_id"]

    for query in ("", "?matter_id=", "?matter_id=%20%20"):
        h = _DummyHandler(f"/api/state{query}")
        routes_get.handle_get(h)
        assert h.status_code == 200
        assert h.json_body["matter_id"] == expected_mid


def test_post_state_unknown_matter_id_returns_404_and_cannot_bypass_quote_brake(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    existing = db.get_state("internal")
    existing_mid = existing["matter_id"]
    initial_stage = existing["selectedStage"]
    # Approve 03-m1 on the existing matter; previously an unknown matter_id fell back
    # to this approved matter during the quote-brake check and then auto-seeded the unknown ID.
    db.update_state("internal", {"matter_id": existing_mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)

    h = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h,
        "/api/state",
        {"matter_id": UNKNOWN_MID, "selectedStage": "02", "nickname": "Sneaky Seed"},
    )
    assert h.status_code == 404
    assert h.json_body["error"] == "matter_not_found"
    assert h.json_body["matter_id"] == UNKNOWN_MID
    assert db.get_matter(UNKNOWN_MID, "internal") is None
    assert db.get_state("internal", existing_mid)["selectedStage"] == initial_stage


@pytest.mark.parametrize(
    ("route", "payload"),
    [
        ("/api/matter/nickname", {"matter_id": UNKNOWN_MID, "content": "Custom aluminum bracket"}),
        ("/api/rsi/run", {"matter_id": UNKNOWN_MID, "cycles": 1}),
        ("/api/rsi/run", {"matter_id": UNKNOWN_MID, "cycles": 1, "async": True}),
        ("/api/stage01/voice", {"matter_id": UNKNOWN_MID, "transcript": "Tolerance +-0.1mm"}),
        ("/api/stage01b/score", {"matter_id": UNKNOWN_MID, "margin": 85, "repeatability": 80, "speed": 75}),
        ("/api/stage03m1/approve", {"matter_id": UNKNOWN_MID, "pricing_tier": "PARTNER_25"}),
        ("/api/stage03m1/quote", {"matter_id": UNKNOWN_MID, "pricing_tier": "PARTNER_25"}),
        ("/api/stage03m1/quote", {"matter_id": UNKNOWN_MID, "reset_defaults": True}),
        ("/api/stage03m1/estimate", {"matter_id": UNKNOWN_MID, "entity": "SpatialOps"}),
        ("/api/stage01/discover", {"matter_id": UNKNOWN_MID, "brief": "CNC bracket"}),
        ("/api/stage01/lock_specs", {"matter_id": UNKNOWN_MID, "questions": []}),
    ],
)
def test_stage01_routes_return_404_on_unknown_matter_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, route: str, payload: dict[str, Any]
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    existing_mid = db.get_state("internal")["matter_id"]
    rsi_called = {"n": 0}
    monkeypatch.setattr(
        rsi,
        "run_single_generation",
        lambda **kwargs: rsi_called.__setitem__("n", rsi_called["n"] + 1) or {"applied_mutations": []},
    )

    h = _DummyHandler(route)
    handled = routes_stage01.handle_post_stage01(h, route, payload)
    assert handled is not False
    assert h.status_code == 404
    assert h.json_body["error"] == "matter_not_found"
    assert h.json_body["matter_id"] == UNKNOWN_MID
    assert db.get_matter(UNKNOWN_MID, "internal") is None
    assert [m["matter_id"] for m in db.list_matters("internal", archived="all")] == [existing_mid]
    assert rsi_called["n"] == 0


@pytest.mark.parametrize(
    ("route", "payload"),
    [
        ("/api/stage02/generate", {"matter_id": UNKNOWN_MID, "kind": "spec"}),
        ("/api/stage02/revise", {"matter_id": UNKNOWN_MID, "feedback": "Make it taller"}),
        ("/api/stage02/save", {"matter_id": UNKNOWN_MID, "name": "notes.md", "content": "hello"}),
    ],
)
def test_stage02_routes_return_404_on_unknown_matter_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, route: str, payload: dict[str, Any]
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    h = _DummyHandler(route)
    handled = routes_stage02.handle_post_stage02(h, route, payload)
    assert handled is not False
    assert h.status_code == 404
    assert h.json_body["error"] == "matter_not_found"
    assert h.json_body["matter_id"] == UNKNOWN_MID
    assert db.get_matter(UNKNOWN_MID, "internal") is None
    assert not (data_dir / UNKNOWN_MID).exists()


@pytest.mark.parametrize(
    ("route", "payload"),
    [
        ("/api/stage02c/compile", {"matter_id": UNKNOWN_MID}),
        ("/api/stage03m2/invoice", {"matter_id": UNKNOWN_MID}),
        ("/api/stage04/commit", {"matter_id": UNKNOWN_MID}),
        ("/api/templates/letterhead/compile", {"matter_id": UNKNOWN_MID}),
    ],
)
def test_stage02c_to_04_routes_return_404_on_unknown_matter_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, route: str, payload: dict[str, Any]
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    h = _DummyHandler(route)
    handled = routes_stage02c_04.handle_post_stage02c_04(h, route, payload)
    assert handled is not False
    assert h.status_code == 404
    assert h.json_body["error"] == "matter_not_found"
    assert h.json_body["matter_id"] == UNKNOWN_MID
    assert db.get_matter(UNKNOWN_MID, "internal") is None
    assert not (data_dir / UNKNOWN_MID).exists()


def test_handle_reinject_returns_404_on_unknown_matter_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    code, body = flightdeck_app.handle_reinject(
        UNKNOWN_MID,
        {"matter_id": UNKNOWN_MID, "inference_summary": "Stage 01 summary", "next_stage": "02"},
        tenant_id="internal",
    )
    assert code == 404
    assert body["error"] == "matter_not_found"
    assert body["matter_id"] == UNKNOWN_MID
    assert db.get_matter(UNKNOWN_MID, "internal") is None


def test_post_matters_still_creates_explicit_new_matter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    h = _DummyHandler("/api/matters")
    routes_stage01.handle_post_stage01(
        h,
        "/api/matters",
        {"matter_id": UNKNOWN_MID, "entity": "SpatialOps", "nickname": "Fresh Matter"},
    )
    assert h.status_code == 201
    assert h.json_body["matter_id"] == UNKNOWN_MID
    assert db.get_state("internal", UNKNOWN_MID)["nickname"] == "Fresh Matter"
