"""Regression tests for single-operator stage mutation state sync and HTTP 409 concurrency."""
from __future__ import annotations

import datetime as dt
import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
SCRIPTS_DIR = REPO_ROOT / "scripts"
ASSETS_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets"

for _path in (str(REPO_ROOT), str(BACKEND_DIR), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import app  # type: ignore[import-not-found]
import auth  # type: ignore[import-not-found]
import db  # type: ignore[import-not-found]
import doc_helpers  # type: ignore[import-not-found]


class _AdvancingClock:
    """Deterministic UTC clock that advances by 5 seconds on every read (>1s utc_now step)."""

    def __init__(self, start: dt.datetime | None = None) -> None:
        self._current = start or dt.datetime(2027, 1, 1, 12, 0, 0, tzinfo=dt.timezone.utc)
        self._lock = threading.Lock()

    def now_iso(self) -> str:
        with self._lock:
            self._current += dt.timedelta(seconds=5)
            return self._current.strftime("%Y-%m-%dT%H:%M:%SZ")


def _http_post_json(
    base_url: str,
    path: str,
    payload: dict[str, Any],
    *,
    tenant_id: str = "internal",
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Tenant-Id": tenant_id,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, json.loads(raw) if raw else {}


def _http_get_json(
    base_url: str,
    path: str,
    *,
    tenant_id: str = "internal",
) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(
        f"{base_url}{path}",
        method="GET",
        headers={"X-Tenant-Id": tenant_id},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, json.loads(raw) if raw else {}


@pytest.fixture()
def live_flightdeck_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Spin up an isolated FlightDeck HTTP server with an advancing >1s UTC clock."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"

    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIGHTDECK_DB_PATH", str(db_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("S3_BUCKET", raising=False)
    monkeypatch.delenv("S3_ENDPOINT_URL", raising=False)

    clock = _AdvancingClock()

    db_modules = [db]
    other_mod = getattr(db, "_OTHER_DB_MOD", None)
    if other_mod is not None and other_mod is not db:
        db_modules.append(other_mod)

    for mod in db_modules:
        monkeypatch.setattr(mod, "DATA_DIR", str(data_dir), raising=False)
        monkeypatch.setattr(mod, "DB_PATH", str(db_path), raising=False)
        monkeypatch.setattr(mod, "utc_now", clock.now_iso, raising=False)
        if hasattr(mod, "reset_init_state"):
            mod.reset_init_state()

    monkeypatch.setattr(doc_helpers, "DATA_DIR", str(data_dir), raising=False)
    monkeypatch.setattr(auth, "REQUIRE_CF_ACCESS_JWT", False, raising=False)

    # Stub Ollama helpers so Stage 00 nickname / Stage 01 discover / Stage 03-M1 estimate run deterministically offline
    import ollama_helpers  # type: ignore[import-not-found]

    monkeypatch.setattr(ollama_helpers, "ollama_generate", lambda *a, **kw: None, raising=False)
    monkeypatch.setattr(
        app.FlightDeckAPIHandler,
        "_generate_nickname",
        lambda self, content: ("TestCallsign", "local-stub"),
    )
    monkeypatch.setattr(
        app.FlightDeckAPIHandler,
        "_estimate_entity_quote",
        lambda self, entity, content: {
            "full_value_usd": 1200.0,
            "overhead_floor_usd": 300.0,
            "partner_usd": 300.0,
            "inputs": {"hours": 8},
            "source": "local-stub",
        },
    )

    db.init_db()
    db.upsert_subscription("internal", "fieldit_pro", status="active", provisioned=True)

    server = ThreadingHTTPServer(("127.0.0.1", 0), app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", clock
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        for mod in db_modules:
            if hasattr(mod, "reset_init_state"):
                mod.reset_init_state()


def _create_matter(base_url: str, matter_id: str) -> dict[str, Any]:
    code, body = _http_post_json(
        base_url,
        "/api/matters",
        {
            "matter_id": matter_id,
            "entity": "SpatialOps",
            "isolated": False,
            "nickname": "InitialName",
            "intake_summary": "Initial scope summary",
        },
    )
    assert code in (200, 201), f"Expected 200/201 creating matter, got {code}: {body}"
    state = body.get("state") if isinstance(body.get("state"), dict) else body
    assert state.get("matter_id") == matter_id
    assert state.get("updated_at")
    return state


def test_single_operator_stage_mutations_avoid_409_across_pipeline(live_flightdeck_server) -> None:
    """Single-operator mutations across Stages 00, 01, 03-M1, 02, 02c HOLD, and Reinject sync updated_at cleanly."""
    base_url, _clock = live_flightdeck_server
    mid = "MAT-20270101-101"
    state = _create_matter(base_url, mid)
    last_updated_at = state["updated_at"]

    # 1. Stage 00 nickname -> POST /api/state
    code, nick_res = _http_post_json(
        base_url,
        "/api/matter/nickname",
        {"matter_id": mid, "content": "Custom aluminum sensor mount"},
    )
    assert code == 200, nick_res
    assert isinstance(nick_res.get("state"), dict)
    assert nick_res["state"]["updated_at"] > last_updated_at
    last_updated_at = nick_res["state"]["updated_at"]

    code, st_res = _http_post_json(
        base_url,
        "/api/state",
        {"matter_id": mid, "selectedStage": "01", "base_updated_at": last_updated_at},
    )
    assert code == 200, f"Stage 00 nickname -> /api/state failed: {st_res}"
    last_updated_at = st_res["updated_at"]

    # 2. Stage 01 discover -> POST /api/state
    code, disc_res = _http_post_json(
        base_url,
        "/api/stage01/discover",
        {"matter_id": mid, "brief": "Sensor mount tolerances"},
    )
    assert code == 200, disc_res
    assert isinstance(disc_res.get("state"), dict)
    assert disc_res["state"]["updated_at"] > last_updated_at
    last_updated_at = disc_res["state"]["updated_at"]

    code, st_res = _http_post_json(
        base_url,
        "/api/state",
        {"matter_id": mid, "selectedStage": "01", "base_updated_at": last_updated_at},
    )
    assert code == 200, f"Stage 01 discover -> /api/state failed: {st_res}"
    last_updated_at = st_res["updated_at"]

    # 3. Stage 01 voice -> POST /api/state
    code, voice_res = _http_post_json(
        base_url,
        "/api/stage01/voice",
        {"matter_id": mid, "transcript": "Bracket needs M4 bolts and 6061 aluminum."},
    )
    assert code == 200, voice_res
    assert isinstance(voice_res.get("state"), dict)
    assert voice_res["state"]["updated_at"] > last_updated_at
    last_updated_at = voice_res["state"]["updated_at"]

    code, st_res = _http_post_json(
        base_url,
        "/api/state",
        {"matter_id": mid, "selectedStage": "01", "base_updated_at": last_updated_at},
    )
    assert code == 200, f"Stage 01 voice -> /api/state failed: {st_res}"
    last_updated_at = st_res["updated_at"]

    # 4. Stage 01 lock_specs -> POST /api/state
    code, lock_res = _http_post_json(
        base_url,
        "/api/stage01/lock_specs",
        {
            "matter_id": mid,
            "questions": [{"id": "Q1", "question": "Material?", "answer": "6061-T6"}],
            "voice_prompt": "Prompt",
            "notes": "Locked notes",
        },
    )
    assert code == 200, lock_res
    assert isinstance(lock_res.get("state"), dict)
    assert lock_res["state"]["updated_at"] > last_updated_at
    last_updated_at = lock_res["state"]["updated_at"]

    code, st_res = _http_post_json(
        base_url,
        "/api/state",
        {"matter_id": mid, "selectedStage": "03-m1", "base_updated_at": last_updated_at},
    )
    assert code == 200, f"Stage 01 lock_specs -> /api/state failed: {st_res}"
    last_updated_at = st_res["updated_at"]

    # 5. Stage 03-M1 quote -> estimate -> approve -> POST /api/state (unlock Stage 02)
    code, quote_res = _http_post_json(
        base_url,
        "/api/stage03m1/quote",
        {"matter_id": mid, "entity": "SpatialOps", "reset_defaults": True},
    )
    assert code == 200, quote_res
    assert quote_res["state"]["updated_at"] > last_updated_at
    last_updated_at = quote_res["state"]["updated_at"]

    code, est_res = _http_post_json(
        base_url,
        "/api/stage03m1/estimate",
        {"matter_id": mid, "entity": "SpatialOps", "pricing_tier": "PARTNER_25"},
    )
    assert code == 200, est_res
    assert est_res["state"]["updated_at"] > last_updated_at
    last_updated_at = est_res["state"]["updated_at"]

    code, approve_res = _http_post_json(
        base_url,
        "/api/stage03m1/approve",
        {
            "matter_id": mid,
            "pricing_tier": "PARTNER_25",
            "full_value_usd": 1200.0,
            "overhead_floor_usd": 300.0,
            "quote_usd": 300.0,
        },
    )
    assert code == 200, approve_res
    assert isinstance(approve_res.get("state"), dict)
    assert approve_res["state"]["updated_at"] > last_updated_at
    last_updated_at = approve_res["state"]["updated_at"]

    code, st_res = _http_post_json(
        base_url,
        "/api/state",
        {"matter_id": mid, "selectedStage": "02", "base_updated_at": last_updated_at},
    )
    assert code == 200, f"Stage 03-M1 approve -> /api/state(02) failed: {st_res}"
    last_updated_at = st_res["updated_at"]

    # 6. Stage 02 save -> verify response contract + POST /api/state(02c)
    code, save_res = _http_post_json(
        base_url,
        "/api/stage02/save",
        {"matter_id": mid, "name": "build_notes.md", "content": "# Build notes\n\nOK\n"},
    )
    assert code == 200, save_res
    assert save_res["saved"] == "build_notes.md"
    assert save_res["bytes"] > 0
    assert save_res["key"]
    assert isinstance(save_res["files"], list)
    assert isinstance(save_res.get("state"), dict)
    assert save_res.get("updated_at") == save_res["state"]["updated_at"]
    assert save_res["updated_at"] > last_updated_at
    last_updated_at = save_res["updated_at"]

    code, st_res = _http_post_json(
        base_url,
        "/api/state",
        {"matter_id": mid, "selectedStage": "02c", "base_updated_at": last_updated_at},
    )
    assert code == 200, f"Stage 02 save -> /api/state(02c) failed: {st_res}"
    last_updated_at = st_res["updated_at"]

    # 7. Stage 02 delete -> verify response contract + POST /api/state
    code, del_res = _http_post_json(
        base_url,
        "/api/stage02/delete",
        {"matter_id": mid, "name": "build_notes.md"},
    )
    assert code == 200, del_res
    assert del_res["deleted"] == "build_notes.md"
    assert del_res["matter_id"] == mid
    assert isinstance(del_res["files"], list)
    assert isinstance(del_res.get("state"), dict)
    assert del_res.get("updated_at") == del_res["state"]["updated_at"]
    assert del_res["updated_at"] > last_updated_at
    last_updated_at = del_res["updated_at"]

    code, st_res = _http_post_json(
        base_url,
        "/api/state",
        {"matter_id": mid, "selectedStage": "02c", "base_updated_at": last_updated_at},
    )
    assert code == 200, f"Stage 02 delete -> /api/state failed: {st_res}"
    last_updated_at = st_res["updated_at"]

    # 8. Stage 02c compile HOLD (require_reference_photo=True triggers deterministic QA HOLD before Typst)
    code, hold_res = _http_post_json(
        base_url,
        "/api/stage02c/compile",
        {"matter_id": mid, "async": False, "require_reference_photo": True},
    )
    assert code == 422, f"Expected QA HOLD 422, got {code}: {hold_res}"
    assert hold_res.get("status") == "HOLD"
    assert isinstance(hold_res.get("state"), dict)
    assert hold_res["state"]["updated_at"] > last_updated_at
    last_updated_at = hold_res["state"]["updated_at"]

    code, st_res = _http_post_json(
        base_url,
        "/api/state",
        {"matter_id": mid, "selectedStage": "02", "base_updated_at": last_updated_at},
    )
    assert code == 200, f"Stage 02c HOLD -> /api/state failed: {st_res}"
    last_updated_at = st_res["updated_at"]

    # 9. Reinject -> POST /api/state
    code, reinj_res = _http_post_json(
        base_url,
        f"/api/matters/{mid}/reinject",
        {
            "matter_id": mid,
            "targetStage": "02",
            "revision": "v1.2",
            "files": [{"name": "reinject_spec.json", "content": json.dumps({"spec": "updated"})}],
        },
    )
    assert code == 200, reinj_res
    assert isinstance(reinj_res.get("state"), dict)
    assert reinj_res["state"]["updated_at"] > last_updated_at
    last_updated_at = reinj_res["state"]["updated_at"]

    code, st_res = _http_post_json(
        base_url,
        "/api/state",
        {"matter_id": mid, "selectedStage": "02", "base_updated_at": last_updated_at},
    )
    assert code == 200, f"Reinject -> /api/state failed: {st_res}"


def test_two_session_stale_base_updated_at_still_returns_409_state_conflict(live_flightdeck_server) -> None:
    """Multi-session optimistic concurrency enforcement remains active when Session B sends stale base_updated_at."""
    base_url, _clock = live_flightdeck_server
    mid = "MAT-20270101-202"
    initial = _create_matter(base_url, mid)
    stale_t0 = initial["updated_at"]

    # Session A approves 03-M1 quote and saves a Stage 02 file, advancing updated_at twice
    code, approve_res = _http_post_json(
        base_url,
        "/api/stage03m1/approve",
        {
            "matter_id": mid,
            "pricing_tier": "PARTNER_25",
            "full_value_usd": 1200.0,
            "overhead_floor_usd": 300.0,
            "quote_usd": 300.0,
        },
    )
    assert code == 200, approve_res
    code, save_res = _http_post_json(
        base_url,
        "/api/stage02/save",
        {"matter_id": mid, "name": "session_a.md", "content": "Session A edit"},
    )
    assert code == 200, save_res
    fresh_t2 = save_res["updated_at"]
    assert fresh_t2 > stale_t0

    # Session B still holds stale_t0 and tries to write via POST /api/state -> MUST get HTTP 409 STATE_CONFLICT
    code, conflict_res = _http_post_json(
        base_url,
        "/api/state",
        {
            "matter_id": mid,
            "selectedStage": "02c",
            "base_updated_at": stale_t0,
        },
    )
    assert code == 409, f"Expected HTTP 409 STATE_CONFLICT for stale session, got {code}: {conflict_res}"
    assert conflict_res.get("error") == "STATE_CONFLICT"

    # Session A (or refreshed Session B) using fresh_t2 succeeds with HTTP 200
    code, ok_res = _http_post_json(
        base_url,
        "/api/state",
        {
            "matter_id": mid,
            "selectedStage": "02c",
            "base_updated_at": fresh_t2,
        },
    )
    assert code == 200, f"Expected HTTP 200 with fresh base_updated_at, got {code}: {ok_res}"

    # Sanity check GET /api/state reflects the committed stage
    code, latest = _http_get_json(base_url, f"/api/state?matter_id={mid}")
    assert code == 200
    assert latest["selectedStage"] == "02c"


def test_frontend_stage_mutation_handlers_use_apply_server_state_local() -> None:
    """Static regression checks ensuring targeted stage mutation handlers call applyServerStateLocal."""
    actions_js = (ASSETS_DIR / "flightdeck-actions.js").read_text(encoding="utf-8")
    stage02_js = (ASSETS_DIR / "flightdeck-stage02.js").read_text(encoding="utf-8")
    stages_js = (ASSETS_DIR / "flightdeck-stages.js").read_text(encoding="utf-8")
    shell_js = (ASSETS_DIR / "flightdeck-shell.js").read_text(encoding="utf-8")
    upload_js = (ASSETS_DIR / "flightdeck-upload.js").read_text(encoding="utf-8")

    # Stage 03-M1 Approve Quote & Unlock 02: applyServerStateLocal must run before syncRemoteState({ selectedStage: '02' })
    approve_idx = actions_js.index("apiFetch('/api/stage03m1/approve'")
    approve_block = actions_js[approve_idx : approve_idx + 1400]
    assert "applyServerStateLocal(Object.assign({}, approvedState" in approve_block
    assert approve_block.index("applyServerStateLocal(Object.assign({}, approvedState") < approve_block.index(
        "syncRemoteState("
    )
    assert "saveLocalOnly({\n          pricing_tier:" not in approve_block

    # Stage 02c compile HOLD (both onSuccess non-PASS and onFailure)
    compile_idx = actions_js.index("url: '/api/stage02c/compile'")
    compile_block = actions_js[compile_idx : compile_idx + 4500]
    assert "const nextHold = applyServerStateLocal(holdPatch02c);" in compile_block
    assert "const nextHold = applyServerStateLocal(holdFailPatch02c);" in compile_block
    assert "saveLocalOnly({ gates: { '02c': 'HOLD' } })" not in compile_block

    # Stage 01 voice extraction & header nickname in flightdeck-actions.js
    voice_idx = actions_js.index("apiFetch('/api/stage01/voice'")
    voice_block = actions_js[voice_idx : voice_idx + 1600]
    assert "applyServerStateLocal(res.state)" in voice_block
    assert "saveLocalOnly(res.state)" not in voice_block

    header_nick_idx = actions_js.index("apiFetch('/api/matter/nickname'")
    header_nick_block = actions_js[header_nick_idx : header_nick_idx + 900]
    assert "applyServerStateLocal(Object.assign({}, res.state" in header_nick_block

    # Stage 02 file save, create, upload, fail_hard, and revise in flightdeck-stage02.js
    assert stage02_js.count("applyServerStateLocal(data.state)") == 3
    fail_hard_idx = stage02_js.index("apiFetch('/api/matter/fail_hard'")
    fail_hard_block = stage02_js[fail_hard_idx : fail_hard_idx + 1100]
    assert "applyServerStateLocal(failHardPatch)" in fail_hard_block
    assert "failHardPatch.updated_at = d.state.updated_at" in fail_hard_block

    revise_idx = stage02_js.index("apiFetch('/api/stage02/revise'")
    revise_block = stage02_js[revise_idx : revise_idx + 1200]
    assert "applyServerStateLocal(Object.assign({}, res.state" in revise_block

    # Stage 03-M1 quote save, quote reset, estimate, and Stage 01 discover + lock_specs in flightdeck-stages.js
    assert stages_js.count("applyServerStateLocal(res.data.state)") == 2
    assert "applyServerStateLocal(res.state)" in stages_js
    assert "applyServerStateLocal(Object.assign({}, res.state, { discovery_json:" in stages_js
    assert "applyServerStateLocal(Object.assign({}, lockData.state," in stages_js
    # Purely local UI updates still use saveLocalOnly
    assert "saveLocalOnly({ lastRoute:" in stages_js

    # Stage 00 nickname in flightdeck-shell.js
    shell_nick_idx = shell_js.index("apiFetch('/api/matter/nickname'")
    shell_nick_block = shell_js[shell_nick_idx : shell_nick_idx + 900]
    assert "applyServerStateLocal(Object.assign({}, d.state" in shell_nick_block
    assert "saveLocalOnly({ lastRoute: p })" in shell_js

    # Reinject modal in flightdeck-upload.js
    assert "global.applyServerStateLocal(serverState)" in upload_js
