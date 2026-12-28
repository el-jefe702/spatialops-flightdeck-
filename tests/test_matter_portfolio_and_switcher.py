"""Unit and HTTP integration tests for server-filtered matter portfolio and safe entity switcher."""
from __future__ import annotations

import json
import sqlite3
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import app as api_app  # noqa: E402
import db  # noqa: E402


def _setup_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    db.init_db()
    return db_path


def _seed_portfolio() -> None:
    # Seed MAT-20261216-001: SpatialOps, isolated=True, stage=03-m1, quote=3600.0
    db.create_matter(
        "internal",
        "MAT-20261216-001",
        entity="SpatialOps",
        isolated=True,
        selected_stage="03-m1",
        nickname="726 Telemetry Rig",
        intake_summary="ESP32-P4 MIPI-DSI telemetry enclosure for server726",
    )
    db.update_state(
        "internal",
        {
            "matter_id": "MAT-20261216-001",
            "quote_usd": 3600.0,
        },
    )
    db.create_matter(
        "internal",
        "MAT-20261214-004",
        entity="SpatialOps",
        isolated=False,
        selected_stage="02",
        nickname="Aether Grid Calibration",
        intake_summary="Internal grid calibration array",
    )
    db.update_state("internal", {"matter_id": "MAT-20261214-004", "quote_usd": 4800.0})

    db.create_matter(
        "internal",
        "MAT-20261211-009",
        entity="Defiant Fungi",
        isolated=True,
        selected_stage="04",
        nickname="Mycelium Bio-Sensor Array",
        intake_summary="Humidity and CO2 telemetry for fruiting chamber",
    )
    db.update_state("internal", {"matter_id": "MAT-20261211-009", "quote_usd": 1420.0})

    db.create_matter(
        "internal",
        "MAT-20261209-002",
        entity="FieldIT",
        isolated=False,
        selected_stage="03-m1",
        nickname="FieldIT Edge Relay",
        intake_summary="On-site PoE switch dispatch for warehouse",
    )
    db.update_state("internal", {"matter_id": "MAT-20261209-002", "quote_usd": 390.0})

    db.create_matter(
        "internal",
        "MAT-20261205-007",
        entity="SLCreations",
        isolated=True,
        selected_stage="00",
        nickname="SLCreations Spatial Rig",
        intake_summary="Custom CNC 6061 bracket with 100%_tolerance_check",
    )
    db.update_state("internal", {"matter_id": "MAT-20261205-007", "quote_usd": 220.0})

    # Archived matter (SpatialOps, 03-m1, isolated=True)
    db.create_matter(
        "internal",
        "MAT-20261101-099",
        entity="SpatialOps",
        isolated=True,
        selected_stage="03-m1",
        nickname="Legacy 726 Prototype",
        intake_summary="Archived 726 prototype rig",
    )
    db.update_state("internal", {"matter_id": "MAT-20261101-099", "quote_usd": 5200.0, "archived": True})

    # Explicit updated_at timestamps for deterministic sort testing
    timestamps = {
        "MAT-20261216-001": "2026-12-25T10:00:00Z",
        "MAT-20261214-004": "2026-12-24T10:00:00Z",
        "MAT-20261211-009": "2026-12-23T10:00:00Z",
        "MAT-20261209-002": "2026-12-22T10:00:00Z",
        "MAT-20261205-007": "2026-12-21T10:00:00Z",
        "MAT-20261101-099": "2026-11-01T10:00:00Z",
    }
    with db.get_conn() as conn:
        for mid, ts in timestamps.items():
            conn.execute("UPDATE matters SET updated_at = ? WHERE matter_id = ?", (ts, mid))


def test_archived_column_migration_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db.reset_init_state()
    data_dir = tmp_path / "legacy_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))

    # Create a legacy matters table WITHOUT the archived column
    with sqlite3.connect(db_path) as conn:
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
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO matters (matter_id, created_at, updated_at) VALUES ('MAT-20261216-001', '2026-12-16T00:00:00Z', '2026-12-16T00:00:00Z')"
        )

    # First and second init_db calls must succeed idempotently
    db.init_db()
    db.init_db()

    with db.get_conn() as conn:
        cols = {r["name"]: r for r in conn.execute("PRAGMA table_info(matters)").fetchall()}
        assert "archived" in cols
        row = conn.execute("SELECT archived FROM matters WHERE matter_id = 'MAT-20261216-001'").fetchone()
        assert row["archived"] == 0


def test_list_matters_and_query_matters_filter_combinations(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_temp_db(monkeypatch, tmp_path)
    _seed_portfolio()

    # Default hides archived rows (5 active out of 6 total)
    res_default = db.query_matters("internal")
    assert res_default["total_count"] == 6
    assert res_default["filtered_count"] == 5
    assert len(res_default["matters"]) == 5
    assert all(not m["archived"] for m in res_default["matters"])
    assert [m["matter_id"] for m in res_default["matters"]] == [
        "MAT-20261216-001",
        "MAT-20261214-004",
        "MAT-20261211-009",
        "MAT-20261209-002",
        "MAT-20261205-007",
    ]

    # archived=true returns only archived rows
    archived_only = db.list_matters("internal", archived="true")
    assert [m["matter_id"] for m in archived_only] == ["MAT-20261101-099"]
    assert archived_only[0]["archived"] is True

    # archived=all returns all 6 rows
    res_all = db.query_matters("internal", archived="all")
    assert res_all["total_count"] == 6
    assert res_all["filtered_count"] == 6
    assert len(res_all["matters"]) == 6

    # Case-insensitive q across matter_id, nickname, and intake_summary
    assert [m["matter_id"] for m in db.list_matters("internal", q="telemetry")] == ["MAT-20261216-001", "MAT-20261211-009"]
    assert [m["matter_id"] for m in db.list_matters("internal", q="MAT-20261209")] == ["MAT-20261209-002"]
    assert [m["matter_id"] for m in db.list_matters("internal", q="warehouse")] == ["MAT-20261209-002"]
    # SQL LIKE wildcards in q are escaped literally
    assert [m["matter_id"] for m in db.list_matters("internal", q="100%_tolerance")] == ["MAT-20261205-007"]
    assert db.list_matters("internal", q="%") == [m for m in db.list_matters("internal") if m["matter_id"] == "MAT-20261205-007"]

    # Combined filters: q + entity + stage + isolated + sort
    res_combo = db.query_matters(
        "internal",
        q="726",
        entity="SpatialOps",
        stage="03-m1",
        isolated="true",
        sort="quote_desc",
    )
    assert res_combo["total_count"] == 6
    assert res_combo["filtered_count"] == 1
    assert [m["matter_id"] for m in res_combo["matters"]] == ["MAT-20261216-001"]

    # Same combined filter with archived=all sorts quote_desc (5200 before 3600)
    res_combo_all = db.query_matters(
        "internal",
        q="726",
        entity="SpatialOps",
        stage="03-m1",
        isolated="true",
        archived="all",
        sort="quote_desc",
    )
    assert res_combo_all["filtered_count"] == 2
    assert [m["matter_id"] for m in res_combo_all["matters"]] == ["MAT-20261101-099", "MAT-20261216-001"]

    # All allowlisted sort orders
    assert [m["matter_id"] for m in db.list_matters("internal", sort="updated_asc")][:2] == [
        "MAT-20261205-007",
        "MAT-20261209-002",
    ]
    assert [m["matter_id"] for m in db.list_matters("internal", sort="quote_desc")] == [
        "MAT-20261214-004",
        "MAT-20261216-001",
        "MAT-20261211-009",
        "MAT-20261209-002",
        "MAT-20261205-007",
    ]
    assert [m["nickname"] for m in db.list_matters("internal", sort="nickname_asc")] == [
        "726 Telemetry Rig",
        "Aether Grid Calibration",
        "FieldIT Edge Relay",
        "Mycelium Bio-Sensor Array",
        "SLCreations Spatial Rig",
    ]
    assert [m["selectedStage"] for m in db.list_matters("internal", sort="stage_asc")] == [
        "00",
        "02",
        "03-m1",
        "03-m1",
        "04",
    ]

    # Pagination (limit & offset)
    page2 = db.query_matters("internal", sort="quote_desc", limit=2, offset=2)
    assert page2["total_count"] == 6
    assert page2["filtered_count"] == 5
    assert [m["matter_id"] for m in page2["matters"]] == ["MAT-20261211-009", "MAT-20261209-002"]


def test_http_get_api_matters_query_parsing_and_validation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_temp_db(monkeypatch, tmp_path)
    _seed_portfolio()
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)

    server = ThreadingHTTPServer(("127.0.0.1", 0), api_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def _get(path: str) -> tuple[int, dict[str, Any]]:
        url = f"http://127.0.0.1:{port}{path}"
        req = urllib.request.Request(url, headers={"X-Tenant-Id": "internal"})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    try:
        # Backward-compatible no-query request
        code, body = _get("/api/matters")
        assert code == 200
        assert body["total_count"] == 6
        assert body["filtered_count"] == 5
        assert len(body["matters"]) == 5

        # Full acceptance criteria query
        code, body = _get("/api/matters?q=726&entity=SpatialOps&stage=03-m1&isolated=true&sort=quote_desc")
        assert code == 200
        assert body["total_count"] == 6
        assert body["filtered_count"] == 1
        assert [m["matter_id"] for m in body["matters"]] == ["MAT-20261216-001"]

        # Invalid sort / SQL injection attempt -> HTTP 400
        code, body = _get("/api/matters?sort=quote_usd;DROP+TABLE+matters")
        assert code == 400
        assert body["error"] == "invalid_query_param"

        # Invalid isolated value -> HTTP 400
        code, body = _get("/api/matters?isolated=maybe")
        assert code == 400
        assert body["error"] == "invalid_query_param"

        # Invalid archived / limit / offset -> HTTP 400
        for bad_qs in ("archived=bogus", "limit=0", "limit=abc", "offset=-1", "entity=UnknownCo", "stage=99"):
            code, body = _get(f"/api/matters?{bad_qs}")
            assert code == 400, f"Expected 400 for {bad_qs}, got {code}"
            assert body["error"] == "invalid_query_param"
    finally:
        server.shutdown()
        server.server_close()


def test_frontend_entity_switcher_decoupled_and_launchpad_untruncated() -> None:
    shell_js = (
        REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-shell.js"
    ).read_text(encoding="utf-8")
    # Entity switcher click handler must open Matter Portfolio Drawer, not call saveState
    switcher_chunk = shell_js.split('nav[aria-label="Entity switcher"] button[data-entity]', 1)[1].split(
        "findClassificationButton()", 1
    )[0]
    assert "openMatterPortfolioDrawer" in switcher_chunk
    assert "saveState(" not in switcher_chunk

    # Inspector must provide explicit entity reassignment with confirmation
    assert "fd-inspector-entity-meta" in shell_js
    assert "fd-inspector-entity-confirm" in shell_js

    # Launchpad must not hard-truncate to 6 matters
    index_html = (REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "index.html").read_text(encoding="utf-8")
    assert "matters.slice(0, 6)" not in index_html
    assert "launchpad-search" in index_html
    assert "launchpad-show-all" in index_html

    # Main flight deck inline script must not mutate active-entity-readout on chip click
    assert "document.getElementById('active-entity-readout').textContent = chip.dataset.entity" not in index_html
