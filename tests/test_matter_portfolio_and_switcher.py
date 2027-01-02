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


def test_launchpad_filter_persistence_markup_and_allowlist_parity() -> None:
    index_html = (REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "index.html").read_text(encoding="utf-8")

    # Prefixed URL parameters, replaceState, and tenant-scoped sessionStorage hooks
    for token in (
        "lp_q",
        "lp_entity",
        "lp_stage",
        "lp_isolated",
        "lp_archived",
        "lp_sort",
        "lp_all",
        "window.history.replaceState",
        "fd_launchpad_filters:",
        "window.sessionStorage",
        "sanitizeLaunchpadFilterState",
        "persistLaunchpadFilters",
        "hydrateLaunchpadFilters",
        "resetLaunchpadFilters",
    ):
        assert token in index_html, f"Missing Launchpad filter persistence token: {token}"

    # Drawer and zero-match Reset Filters controls
    assert 'id="launchpad-reset-filters"' in index_html
    assert "launchpad-empty-reset" in index_html
    assert "No matters match the current filters." in index_html

    # Hydration must happen before the initial loadLaunchpadMatters() call
    hydrate_idx = index_html.index("hydrateLaunchpadFilters();")
    initial_load_idx = index_html.index("loadLaunchpadMatters();", hydrate_idx)
    assert initial_load_idx > hydrate_idx

    # Frontend allowlists must match backend db allowlists
    for ent in sorted(db.ALLOWED_ENTITIES):
        assert f"'{ent}'" in index_html, f"Missing entity {ent} in index.html allowlist"
    for stg in sorted(db.ALLOWED_STAGES):
        assert f"'{stg}'" in index_html, f"Missing stage {stg} in index.html allowlist"


def test_launchpad_filter_persistence_runtime_behavior_in_node() -> None:
    import shutil
    import subprocess

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available on PATH")

    index_html = (REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "index.html").read_text(encoding="utf-8")
    start_marker = "const LP_FILTER_DEFAULTS = {"
    end_marker = "let lpDebounce = null;"
    assert start_marker in index_html and end_marker in index_html
    helper_src = index_html.split(start_marker, 1)[1].split(end_marker, 1)[0]
    helper_block = start_marker + "\n" + helper_src

    harness = """
const assert = require('assert');
function makeClassList(initial) {
  const set = new Set(initial || []);
  return {
    add: (...cls) => cls.forEach((c) => set.add(c)),
    remove: (...cls) => cls.forEach((c) => set.delete(c)),
    toggle: (c, force) => {
      if (force === undefined) {
        if (set.has(c)) set.delete(c); else set.add(c);
      } else if (force) {
        set.add(c);
      } else {
        set.delete(c);
      }
    },
    contains: (c) => set.has(c),
  };
}
function makeEl(extra) {
  const attrs = {};
  return Object.assign({
    value: '',
    textContent: '',
    hidden: false,
    open: false,
    dataset: {},
    classList: makeClassList(),
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k]; },
  }, extra || {});
}

function runScenario(opts) {
  let currentTenant = opts.tenant || 'internal';
  let currentSearch = opts.search || '';
  let currentHash = opts.hash || '';
  let replacedUrls = [];
  let loadCalls = 0;
  const store = Object.assign({}, opts.initialSession || {});
  const searchEl = makeEl();
  const stageEl = makeEl();
  const isoFilterEl = makeEl({ dataset: { isoMode: 'all' } });
  const sortEl = makeEl({ value: 'updated_desc' });
  const filterDisclosureEl = makeEl({ open: false });
  const activeFiltersBadgeEl = makeEl({ hidden: true });
  const drawerResetBtn = makeEl({ hidden: true });
  const entityButtons = ['', 'SpatialOps', 'SLCreations', 'Defiant Fungi', 'FieldIT', 'FieldIT-WhiteLabel'].map((ent) =>
    makeEl({ dataset: { lpEntity: ent } })
  );
  const lifecycleButtons = ['0', '1', 'all'].map((mode) =>
    makeEl({ dataset: { lpArchived: mode } })
  );

  const window = {
    location: {
      pathname: '/',
      get search() { return currentSearch; },
      get hash() { return currentHash; },
    },
    history: {
      replaceState(_state, _title, url) {
        if (opts.throwHistory) throw new Error('SecurityError');
        replacedUrls.push(url);
        const hashIdx = url.indexOf('#');
        const withoutHash = hashIdx >= 0 ? url.slice(0, hashIdx) : url;
        currentHash = hashIdx >= 0 ? url.slice(hashIdx) : '';
        const qIdx = withoutHash.indexOf('?');
        currentSearch = qIdx >= 0 ? withoutHash.slice(qIdx) : '';
      },
    },
    sessionStorage: {
      getItem(k) {
        if (opts.throwStorage) throw new Error('QuotaExceededError');
        return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null;
      },
      setItem(k, v) {
        if (opts.throwStorage) throw new Error('QuotaExceededError');
        store[k] = String(v);
      },
      removeItem(k) {
        if (opts.throwStorage) throw new Error('QuotaExceededError');
        delete store[k];
      },
    },
  };
  const document = {
    querySelectorAll(sel) {
      if (sel.includes('launchpad-entity-chips')) return entityButtons;
      if (sel.includes('launchpad-lifecycle-filters')) return lifecycleButtons;
      return [];
    },
  };
  let lpDebounce = null;
  function getBillingTenantId() { return currentTenant; }
  function loadLaunchpadMatters() { loadCalls++; }
  const console = { warn() {} };

  __HELPER_BLOCK__

  return {
    lpState,
    searchEl,
    stageEl,
    isoFilterEl,
    sortEl,
    filterDisclosureEl,
    activeFiltersBadgeEl,
    drawerResetBtn,
    entityButtons,
    lifecycleButtons,
    store,
    replacedUrls,
    getLoadCalls: () => loadCalls,
    getSearch: () => currentSearch,
    getHash: () => currentHash,
    hydrateLaunchpadFilters,
    persistLaunchpadFilters,
    resetLaunchpadFilters,
    sanitizeLaunchpadFilterState,
    getLaunchpadFilterStorageKey,
  };
}

// 1. Hydrate valid URL params, preserve unrelated params + hash, sync DOM, auto-open drawer
const s1 = runScenario({
  tenant: 'acme-co',
  search: '?matter_id=MAT-20261216-001&tenant=acme-co&checkout=success&billing=open&lp_q=telemetry&lp_entity=SpatialOps&lp_stage=03-m1&lp_isolated=true&lp_archived=all&lp_sort=quote_desc&lp_all=1',
  hash: '#recent',
});
s1.hydrateLaunchpadFilters();
assert.strictEqual(s1.lpState.q, 'telemetry');
assert.strictEqual(s1.lpState.entity, 'SpatialOps');
assert.strictEqual(s1.lpState.stage, '03-m1');
assert.strictEqual(s1.lpState.isolated, 'true');
assert.strictEqual(s1.lpState.archivedMode, 'all');
assert.strictEqual(s1.lpState.sort, 'quote_desc');
assert.strictEqual(s1.lpState.showAll, true);
assert.strictEqual(s1.searchEl.value, 'telemetry');
assert.strictEqual(s1.stageEl.value, '03-m1');
assert.strictEqual(s1.isoFilterEl.textContent, '[CLIENT-ISOLATED]');
assert.strictEqual(s1.sortEl.value, 'quote_desc');
assert.strictEqual(s1.filterDisclosureEl.open, true);
assert.strictEqual(s1.drawerResetBtn.hidden, false);
assert.ok(s1.getSearch().includes('matter_id=MAT-20261216-001'));
assert.ok(s1.getSearch().includes('tenant=acme-co'));
assert.ok(s1.getSearch().includes('checkout=success'));
assert.ok(s1.getSearch().includes('billing=open'));
assert.strictEqual(s1.getHash(), '#recent');
assert.ok(s1.store['fd_launchpad_filters:acme-co']);

// 2. One-click reset clears lp_* params & sessionStorage while keeping unrelated params
s1.resetLaunchpadFilters();
assert.strictEqual(s1.lpState.q, '');
assert.strictEqual(s1.lpState.entity, '');
assert.strictEqual(s1.lpState.stage, '');
assert.strictEqual(s1.lpState.isolated, 'all');
assert.strictEqual(s1.lpState.archivedMode, '0');
assert.strictEqual(s1.lpState.sort, 'updated_desc');
assert.strictEqual(s1.lpState.showAll, false);
assert.strictEqual(s1.drawerResetBtn.hidden, true);
assert.strictEqual(s1.getLoadCalls(), 1);
assert.ok(!s1.getSearch().includes('lp_'));
assert.ok(s1.getSearch().includes('matter_id=MAT-20261216-001'));
assert.ok(s1.getSearch().includes('tenant=acme-co'));
assert.strictEqual(s1.store['fd_launchpad_filters:acme-co'], undefined);

// 3. Returning without lp_* params restores from tenant-scoped sessionStorage only
const s2 = runScenario({
  tenant: 'tenant-a',
  search: '?tenant=tenant-a',
  initialSession: {
    'fd_launchpad_filters:tenant-a': JSON.stringify({ q: 'relay', entity: 'FieldIT', stage: '02', isolated: 'false', archivedMode: '1', sort: 'nickname_asc', showAll: false }),
    'fd_launchpad_filters:tenant-b': JSON.stringify({ q: 'other', entity: 'SLCreations' }),
  },
});
s2.hydrateLaunchpadFilters();
assert.strictEqual(s2.lpState.q, 'relay');
assert.strictEqual(s2.lpState.entity, 'FieldIT');
assert.strictEqual(s2.lpState.stage, '02');
assert.strictEqual(s2.lpState.isolated, 'false');
assert.strictEqual(s2.lpState.archivedMode, '1');
assert.strictEqual(s2.lpState.sort, 'nickname_asc');
assert.strictEqual(s2.filterDisclosureEl.open, true);
assert.ok(s2.getSearch().includes('lp_entity=FieldIT'));
assert.ok(s2.getSearch().includes('tenant=tenant-a'));

// 4. Tampered URL params and sessionStorage values are rejected against allowlists
const s3 = runScenario({
  tenant: 'internal',
  search: '?lp_entity=UnknownCo&lp_stage=99&lp_isolated=maybe&lp_archived=bogus&lp_sort=quote_usd;DROP+TABLE+matters',
});
s3.hydrateLaunchpadFilters();
assert.strictEqual(s3.lpState.entity, '');
assert.strictEqual(s3.lpState.stage, '');
assert.strictEqual(s3.lpState.isolated, 'all');
assert.strictEqual(s3.lpState.archivedMode, '0');
assert.strictEqual(s3.lpState.sort, 'updated_desc');
assert.strictEqual(s3.filterDisclosureEl.open, false);
assert.ok(!s3.getSearch().includes('lp_'));

// 5. Restricted browser mode (throwing sessionStorage and history.replaceState) works in memory
const s4 = runScenario({
  tenant: 'internal',
  search: '?lp_entity=SpatialOps&lp_stage=03-m1',
  throwStorage: true,
  throwHistory: true,
});
s4.hydrateLaunchpadFilters();
assert.strictEqual(s4.lpState.entity, 'SpatialOps');
assert.strictEqual(s4.lpState.stage, '03-m1');
s4.resetLaunchpadFilters();
assert.strictEqual(s4.lpState.entity, '');
assert.strictEqual(s4.getLoadCalls(), 1);

process.stdout.write('OK\\n');
""".replace("__HELPER_BLOCK__", helper_block)

    proc = subprocess.run(
        [node_bin, "-"],
        input=harness,
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"Node harness failed: stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert proc.stdout.strip() == "OK"


def test_query_matters_default_limit_and_count_dedup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from contextlib import contextmanager

    _setup_temp_db(monkeypatch, tmp_path)
    now = db.utc_now()
    with db.get_write_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO tenants (tenant_id, name, plan, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            ("internal", "internal", "internal", now, now),
        )
        rows = []
        for i in range(1, 251):
            mid = f"MAT-202605{(i // 50) + 1:02d}-{(i % 50) + 1:03d}"
            ent = "SpatialOps" if i % 2 == 0 else "FieldIT"
            rows.append(
                (
                    "internal",
                    mid,
                    "v1.1",
                    ent,
                    1,
                    "03-m1",
                    0,
                    "PARTNER_25",
                    4800.0,
                    1420.0,
                    3600.0,
                    "",
                    0,
                    1,
                    f"Matter {i}",
                    "",
                    "",
                    None,
                    "",
                    0.0,
                    0,
                    0,
                    0,
                    now,
                    f"2026-05-01T{i // 3600:02d}:{(i % 3600) // 60:02d}:{i % 60:02d}Z",
                )
            )
        conn.executemany(
            """INSERT INTO matters (
                tenant_id, matter_id, revision, entity, isolated,
                selected_stage, frozen_release, pricing_tier, full_value_usd,
                overhead_floor_usd, quote_usd, quote_breakdown, webhook_queue_count,
                idempotency_locked, nickname, intake_summary, discovery_json,
                viability_score, viability_factors, tax_rate_pct, tax_exempt,
                archived, is_demo, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            rows,
        )

    # Default limit (omitted or blank) caps at 100 rows while returning exact totals of 250
    res_omitted = db.query_matters("internal", archived="all")
    assert len(res_omitted["matters"]) == 100
    assert res_omitted["total_count"] == 250
    assert res_omitted["filtered_count"] == 250

    res_blank = db.query_matters("internal", archived="all", limit="   ")
    assert len(res_blank["matters"]) == 100
    assert res_blank["total_count"] == 250
    assert res_blank["filtered_count"] == 250

    # Explicit limit up to 500 still works; invalid limits and offsets still fail
    res_explicit = db.query_matters("internal", archived="all", limit=250)
    assert len(res_explicit["matters"]) == 250
    with pytest.raises(ValueError, match="invalid_limit"):
        db.query_matters("internal", limit=0)
    with pytest.raises(ValueError, match="invalid_limit"):
        db.query_matters("internal", limit=501)
    with pytest.raises(ValueError, match="invalid_offset"):
        db.query_matters("internal", offset=-1)

    # Instrument SQLite to count SELECT COUNT(*) executions
    orig_get_conn = db.get_conn
    traced_sql: list[str] = []

    @contextmanager
    def _traced_get_conn(*args: Any, **kwargs: Any):
        with orig_get_conn(*args, **kwargs) as conn:
            conn.set_trace_callback(traced_sql.append)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    monkeypatch.setattr(db, "get_conn", _traced_get_conn)

    # Unfiltered (where_sql == scope_where_sql) runs exactly 1 SELECT COUNT(*)
    traced_sql.clear()
    res_unfiltered = db.query_matters("internal", archived="all")
    assert res_unfiltered["total_count"] == 250
    assert res_unfiltered["filtered_count"] == 250
    unfiltered_counts = [s for s in traced_sql if "SELECT COUNT(*)" in s.upper()]
    assert len(unfiltered_counts) == 1, f"Expected 1 COUNT query when unfiltered, got {len(unfiltered_counts)}: {unfiltered_counts}"

    # Filtered (default archived=0 or entity filter) runs 2 SELECT COUNT(*) queries
    traced_sql.clear()
    res_default_arch = db.query_matters("internal")
    assert len(res_default_arch["matters"]) == 100
    assert res_default_arch["total_count"] == 250
    assert res_default_arch["filtered_count"] == 250
    default_arch_counts = [s for s in traced_sql if "SELECT COUNT(*)" in s.upper()]
    assert len(default_arch_counts) == 2, f"Expected 2 COUNT queries with archived=0 filter, got {len(default_arch_counts)}"

    traced_sql.clear()
    res_entity = db.query_matters("internal", archived="all", entity="SpatialOps")
    assert res_entity["total_count"] == 250
    assert res_entity["filtered_count"] == 125
    entity_counts = [s for s in traced_sql if "SELECT COUNT(*)" in s.upper()]
    assert len(entity_counts) == 2, f"Expected 2 COUNT queries with entity filter, got {len(entity_counts)}"


def test_launchpad_show_all_passes_bounded_limit() -> None:
    index_html = (REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "index.html").read_text(
        encoding="utf-8"
    )
    fn_start = index_html.index("function loadLaunchpadMatters()")
    fn_snippet = index_html[fn_start : fn_start + 700]
    assert "if (!lpState.showAll) params.set('limit'" not in fn_snippet
    assert "params.set('limit', String(lpState.showAll ? 500 : lpState.limit));" in fn_snippet

