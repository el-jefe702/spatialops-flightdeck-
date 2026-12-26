"""Comprehensive tests for multi-tenant SQLite, filesystem, and HTTP API isolation."""
from __future__ import annotations

import io
import sqlite3
import sys
import urllib.parse
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import db  # noqa: E402
import doc_helpers  # noqa: E402
from backend import app as flightdeck_app  # noqa: E402
from backend import routes_get  # noqa: E402
from backend import routes_stage01  # noqa: E402
from backend import routes_stage02  # noqa: E402
from backend import routes_stage02c_04  # noqa: E402


class _DummyHandler:
    def __init__(self, path: str = "", tenant_id: str | None = None, headers: Dict[str, str] | None = None) -> None:
        self.path = path
        self.headers: Dict[str, str] = dict(headers or {})
        if tenant_id is not None:
            self.headers["X-Tenant-Id"] = tenant_id
        self.status_code: int = 0
        self.headers_out: Dict[str, str] = {}
        self.json_body: Any = None
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, k: str, v: str) -> None:
        self.headers_out[k] = v

    def end_headers(self) -> None:
        pass

    def _ollama_generate(self, *args: Any, **kwargs: Any) -> Tuple[str, str]:
        return "", "fallback"

    def _generate_nickname(self, content: str) -> Tuple[str, str]:
        return "Tenant Test Rig", "preset"


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.init_db()
    return data_dir


# ---------------------------------------------------------------------------
# 1. Schema & Composite Primary Keys
# ---------------------------------------------------------------------------


def test_schema_has_tenants_table_and_non_null_tenant_id_columns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)

    with db.get_conn() as conn:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "tenants" in tables
        assert "tenant_sequences" in tables

        internal_row = conn.execute(
            "SELECT tenant_id FROM tenants WHERE tenant_id = 'internal'"
        ).fetchone()
        assert internal_row is not None

        for tbl in ("matters", "stage_gates", "triage_items", "webhook_idempotency", "events"):
            cols = {
                r["name"]: (r["notnull"], r["pk"])
                for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()
            }
            assert "tenant_id" in cols, f"{tbl} missing tenant_id column"
            assert cols["tenant_id"][0] == 1, f"{tbl}.tenant_id must be NOT NULL"

        # Verify composite PKs on matters and webhook_idempotency
        wh_pks = [
            r["name"]
            for r in sorted(
                (r for r in conn.execute("PRAGMA table_info(webhook_idempotency)").fetchall() if r["pk"] > 0),
                key=lambda r: r["pk"],
            )
        ]
        assert wh_pks == ["tenant_id", "idempotency_key"]

        matter_pks = [
            r["name"]
            for r in sorted(
                (r for r in conn.execute("PRAGMA table_info(matters)").fetchall() if r["pk"] > 0),
                key=lambda r: r["pk"],
            )
        ]
        assert matter_pks == ["tenant_id", "matter_id"]


# ---------------------------------------------------------------------------
# 2. Legacy Schema Migration to 'internal' Tenant (Idempotent)
# ---------------------------------------------------------------------------


def test_legacy_db_migration_backfills_internal_entities_idempotently(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"

    # Build a pre-migration legacy SQLite database without tenant_id columns
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE matters (
            matter_id TEXT PRIMARY KEY,
            entity TEXT NOT NULL DEFAULT 'SpatialOps',
            nickname TEXT NOT NULL DEFAULT '',
            stage TEXT NOT NULL DEFAULT '01',
            revision TEXT NOT NULL DEFAULT 'v1.1',
            status TEXT NOT NULL DEFAULT 'IN_PROGRESS',
            intake_summary TEXT NOT NULL DEFAULT '',
            isolated INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE stage_gates (
            matter_id TEXT NOT NULL,
            stage_code TEXT NOT NULL,
            verdict TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (matter_id, stage_code)
        );
        CREATE TABLE triage_items (
            id TEXT PRIMARY KEY,
            matter_id TEXT NOT NULL,
            priority TEXT NOT NULL,
            title TEXT NOT NULL,
            detail TEXT NOT NULL,
            status TEXT NOT NULL,
            resolved_at TEXT
        );
        CREATE TABLE webhook_idempotency (
            idempotency_key TEXT PRIMARY KEY,
            matter_id TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'n8n',
            received_at TEXT NOT NULL
        );
        CREATE TABLE events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            matter_id TEXT NOT NULL,
            ts TEXT NOT NULL,
            actor TEXT NOT NULL,
            msg TEXT NOT NULL
        );
        """
    )
    now = "2026-12-20T00:00:00Z"
    legacy_matters = [
        ("MAT-20261220-001", "SpatialOps", "Legacy Rig"),
        ("MAT-20261220-002", "SLCreations", "Walnut Stand"),
        ("MAT-20261220-003", "Defiant Fungi", "Lab Sensor"),
    ]
    for idx, (mid, ent, nick) in enumerate(legacy_matters, start=1):
        conn.execute(
            "INSERT INTO matters (matter_id, entity, nickname, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (mid, ent, nick, now, now),
        )
        conn.execute(
            "INSERT INTO stage_gates (matter_id, stage_code, verdict, updated_at) VALUES (?, '01', 'APPROVED', ?)",
            (mid, now),
        )
        conn.execute(
            "INSERT INTO triage_items (id, matter_id, priority, title, detail, status) VALUES (?, ?, 'P1', 'Check spec', 'detail', 'OPEN')",
            (f"TR-{idx}", mid),
        )
        conn.execute(
            "INSERT INTO events (matter_id, ts, actor, msg) VALUES (?, ?, 'legacy', 'Legacy event')",
            (mid, now),
        )
    conn.execute(
        "INSERT INTO webhook_idempotency (idempotency_key, matter_id, payload_sha256, source, received_at) "
        "VALUES ('legacy-key-1', 'MAT-20261220-001', 'sha-legacy', 'n8n', ?)",
        (now,),
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))

    # Run init_db twice to verify idempotent migration
    db.init_db()
    db.reset_init_state()
    db.init_db()

    internal_matters = db.query_matters("internal")["matters"]
    by_id = {m["matter_id"]: m for m in internal_matters}
    assert set(by_id.keys()) == {"MAT-20261220-001", "MAT-20261220-002", "MAT-20261220-003"}
    assert by_id["MAT-20261220-001"]["entity"] == "SpatialOps"
    assert by_id["MAT-20261220-002"]["entity"] == "SLCreations"
    assert by_id["MAT-20261220-003"]["entity"] == "Defiant Fungi"
    assert all(m["tenant_id"] == "internal" for m in internal_matters)

    st = db.get_state("internal", "MAT-20261220-002")
    assert st["gates"]["01"] == "APPROVED"
    assert len(st["triage"]) == 1
    assert db.record_webhook("internal", "legacy-key-1", "sha-legacy", "n8n", matter_id="MAT-20261220-001")["status"] == "deduplicated"
    db.create_matter("tenant-b", "MAT-20261220-001")
    assert db.record_webhook("tenant-b", "legacy-key-1", "sha-b", "n8n", matter_id="MAT-20261220-001")["status"] == "accepted"

    # Another tenant cannot see legacy internal rows
    assert [m["matter_id"] for m in db.query_matters("tenant-b")["matters"]] == ["MAT-20261220-001"]
    with pytest.raises(LookupError):
        db.get_state("tenant-b", "MAT-20261220-002")


# ---------------------------------------------------------------------------
# 3. Strict Tenant Validation (Fail-Closed 400, Never Default to 'internal')
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_tenant",
    [None, "", "   ", "../evil", "UPPER", "has space", "bad/slash", "a" * 65, "-leading-dash"],
)
def test_missing_or_invalid_tenant_id_rejected_fail_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad_tenant: Any
) -> None:
    _init_temp_db(monkeypatch, tmp_path)

    with pytest.raises(ValueError):
        db.validate_tenant_id(bad_tenant)

    # GET routes must return 400
    for path in (
        "/api/matters",
        "/api/state",
        "/api/events",
        "/api/stage02/files?matter_id=MAT-20261216-001",
        "/api/stage02/file?matter_id=MAT-20261216-001&name=a.md",
        "/api/stage05/bundle?matter_id=MAT-20261216-001",
    ):
        headers = {"X-Tenant-Id": bad_tenant} if bad_tenant is not None else {}
        h = _DummyHandler(path, headers=headers)
        routes_get.handle_get(h)
        assert h.status_code == 400, f"Expected 400 for GET {path} with tenant={bad_tenant!r}"

    # POST routes must return 400
    headers = {"X-Tenant-Id": bad_tenant} if bad_tenant is not None else {}
    for route, payload in (
        ("/api/matters", {"entity": "SpatialOps", "intake_summary": "test"}),
        ("/api/state", {"matter_id": "MAT-20261216-001", "nickname": "x"}),
        ("/api/matter/fail_hard", {"matter_id": "MAT-20261216-001", "reason": "boom"}),
        ("/api/matter/remove", {"matter_id": "MAT-20261216-001"}),
    ):
        h = _DummyHandler(route, headers=headers)
        routes_stage01.handle_post_stage01(h, route, payload)
        assert h.status_code == 400, f"Expected 400 for POST {route} with tenant={bad_tenant!r}"

    for route, payload in (
        ("/api/stage02/generate", {"matter_id": "MAT-20261216-001", "kind": "spec"}),
        ("/api/stage02/save", {"matter_id": "MAT-20261216-001", "name": "a.md", "content": "hi"}),
    ):
        h = _DummyHandler(route, headers=headers)
        routes_stage02.handle_post_stage02(h, route, payload)
        assert h.status_code == 400, f"Expected 400 for POST {route} with tenant={bad_tenant!r}"

    for route in ("/api/stage02c/compile", "/api/stage03m2/invoice", "/api/stage04/commit"):
        h = _DummyHandler(route, headers=headers)
        routes_stage02c_04.handle_post_stage02c_04(h, route, {"matter_id": "MAT-20261216-001"})
        assert h.status_code == 400, f"Expected 400 for POST {route} with tenant={bad_tenant!r}"


def test_conflicting_tenant_header_and_query_or_body_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)

    h_get = _DummyHandler("/api/matters?tenant_id=tenant-b", tenant_id="tenant-a")
    routes_get.handle_get(h_get)
    assert h_get.status_code == 400
    assert h_get.json_body["error"] == "tenant_id_mismatch"

    h_post = _DummyHandler("/api/matters", tenant_id="tenant-a")
    routes_stage01.handle_post_stage01(h_post, "/api/matters", {"tenant_id": "tenant-b", "entity": "SpatialOps"})
    assert h_post.status_code == 400
    assert h_post.json_body["error"] == "tenant_id_mismatch"


# ---------------------------------------------------------------------------
# 4. Zero Global Fallback & Cross-Tenant Isolation (404)
# ---------------------------------------------------------------------------


def test_empty_tenant_has_no_global_latest_matter_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    # 'internal' has a seeded demo matter, but 'tenant-empty' has none and must NEVER fall back to 'internal'
    seeded = db.seed_demo_matter("internal")
    empty_state = db.get_state("tenant-empty")
    assert empty_state["empty"] is True
    assert empty_state["matter_id"] is None
    assert empty_state["tenant_id"] == "tenant-empty"
    assert empty_state["matter_id"] != seeded["matter_id"]

    h = _DummyHandler("/api/state", tenant_id="tenant-empty")
    routes_get.handle_get(h)
    assert h.status_code == 200
    assert h.json_body["empty"] is True
    assert h.json_body["matter_id"] is None
    assert h.json_body["tenant_id"] == "tenant-empty"


def test_cross_tenant_matter_and_file_access_returns_404(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)

    # Tenant A creates a matter and saves a secret file
    h_create = _DummyHandler("/api/matters", tenant_id="tenant-alpha")
    routes_stage01.handle_post_stage01(
        h_create,
        "/api/matters",
        {"entity": "SpatialOps", "intake_summary": "Alpha confidential bracket"},
    )
    assert h_create.status_code == 201
    mid_a = h_create.json_body["matter_id"]
    db.update_state(
        "tenant-alpha",
        {"matter_id": mid_a, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS", "04": "COMMITTED_V1_1"}},
        allow_quote_approval=True,
    )

    h_save = _DummyHandler("/api/stage02/save", tenant_id="tenant-alpha")
    routes_stage02.handle_post_stage02(
        h_save,
        "/api/stage02/save",
        {"matter_id": mid_a, "name": "alpha_secret.md", "content": "ALPHA_ONLY_DATA"},
    )
    assert h_save.status_code == 200
    assert (data_dir / "tenants" / "tenant-alpha" / mid_a / "alpha_secret.md").is_file()

    # Tenant B lists matters -> must not see Tenant A's matter
    h_list_b = _DummyHandler("/api/matters", tenant_id="tenant-beta")
    routes_get.handle_get(h_list_b)
    assert h_list_b.status_code == 200
    assert h_list_b.json_body["matters"] == []

    # Tenant B tries to read Tenant A's state, files, single file, and bundle -> all 404
    for path in (
        f"/api/state?matter_id={mid_a}",
        f"/api/stage02/files?matter_id={mid_a}",
        f"/api/stage02/file?matter_id={mid_a}&name=alpha_secret.md",
        f"/api/stage05/bundle?matter_id={mid_a}",
    ):
        h_b = _DummyHandler(path, tenant_id="tenant-beta")
        routes_get.handle_get(h_b)
        assert h_b.status_code == 404, f"Expected 404 for Tenant B GET {path}, got {h_b.status_code}"

    # Tenant B events query does not leak Tenant A's events
    h_ev_b = _DummyHandler(f"/api/events?matter_id={mid_a}", tenant_id="tenant-beta")
    routes_get.handle_get(h_ev_b)
    assert h_ev_b.status_code == 200
    assert h_ev_b.json_body["events"] == []

    # Tenant B mutating routes targeting Tenant A's matter_id -> all 404
    for route, payload in (
        ("/api/state", {"matter_id": mid_a, "nickname": "hijack"}),
        ("/api/matter/fail_hard", {"matter_id": mid_a, "reason": "sabotage"}),
        ("/api/matter/remove", {"matter_id": mid_a}),
    ):
        h_mut = _DummyHandler(route, tenant_id="tenant-beta")
        routes_stage01.handle_post_stage01(h_mut, route, payload)
        assert h_mut.status_code == 404, f"Expected 404 for Tenant B POST {route}"

    for route, payload in (
        ("/api/stage02/generate", {"matter_id": mid_a, "kind": "spec"}),
        ("/api/stage02/revise", {"matter_id": mid_a, "feedback": "hijack"}),
        ("/api/stage02/save", {"matter_id": mid_a, "name": "evil.md", "content": "x"}),
    ):
        h_s2 = _DummyHandler(route, tenant_id="tenant-beta")
        routes_stage02.handle_post_stage02(h_s2, route, payload)
        assert h_s2.status_code == 404, f"Expected 404 for Tenant B POST {route}"

    for route in ("/api/stage02c/compile", "/api/stage03m2/invoice", "/api/stage04/commit"):
        h_s4 = _DummyHandler(route, tenant_id="tenant-beta")
        routes_stage02c_04.handle_post_stage02c_04(h_s4, route, {"matter_id": mid_a})
        assert h_s4.status_code == 404, f"Expected 404 for Tenant B POST {route}"

    # Reinject under Tenant B for a matter that only exists in Tenant A must fail closed with 404
    code_re_blocked, body_re_blocked = flightdeck_app.handle_reinject(
        mid_a, {"matter_id": mid_a, "nickname": "Beta Own", "next_stage": "01b"}, tenant_id="tenant-beta"
    )
    assert code_re_blocked == 404
    assert body_re_blocked["error"] == "matter_not_found"

    # Once Tenant B approves 03-m1 on its own matter, reinject updates strictly inside tenant-beta, never touching tenant-alpha
    db.update_state(
        "tenant-beta",
        {"matter_id": mid_a, "gates": {"03-m1": "APPROVED"}},
        create_if_missing=True,
        allow_quote_approval=True,
    )
    code_re, body_re = flightdeck_app.handle_reinject(
        mid_a, {"matter_id": mid_a, "nickname": "Beta Own", "next_stage": "01b"}, tenant_id="tenant-beta"
    )
    assert code_re == 200
    assert body_re["tenant_id"] == "tenant-beta"
    assert db.get_state("tenant-alpha", mid_a)["nickname"] != "Beta Own"
    assert db.get_state("tenant-beta", mid_a)["nickname"] == "Beta Own"

    # Tenant A's matter & file remain completely intact
    h_file_a = _DummyHandler(
        f"/api/stage02/file?matter_id={mid_a}&name=alpha_secret.md",
        tenant_id="tenant-alpha",
    )
    routes_get.handle_get(h_file_a)
    assert h_file_a.status_code == 200
    assert b"ALPHA_ONLY_DATA" in h_file_a.wfile.getvalue()


# ---------------------------------------------------------------------------
# 5. Per-Tenant Matter Sequences & Simultaneous Identical Matter IDs
# ---------------------------------------------------------------------------


def test_per_tenant_matter_sequences_are_independent_and_isolated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    today = datetime.now(timezone.utc).strftime("%Y%m%d")

    # Mint two matters for tenant-alpha and two for tenant-beta
    alpha_ids = []
    beta_ids = []
    for _ in range(2):
        h_a = _DummyHandler("/api/matters", tenant_id="tenant-alpha")
        routes_stage01.handle_post_stage01(h_a, "/api/matters", {"entity": "SpatialOps", "intake_summary": "Alpha job"})
        assert h_a.status_code == 201
        alpha_ids.append(h_a.json_body["matter_id"])

        h_b = _DummyHandler("/api/matters", tenant_id="tenant-beta")
        routes_stage01.handle_post_stage01(h_b, "/api/matters", {"entity": "SLCreations", "intake_summary": "Beta job"})
        assert h_b.status_code == 201
        beta_ids.append(h_b.json_body["matter_id"])

    assert alpha_ids == [f"MAT-{today}-001", f"MAT-{today}-002"]
    assert beta_ids == [f"MAT-{today}-001", f"MAT-{today}-002"]

    shared_mid = f"MAT-{today}-001"
    # Save different files under the same matter_id in each tenant
    for tid, content in (("tenant-alpha", "ALPHA_PAYLOAD"), ("tenant-beta", "BETA_PAYLOAD")):
        db.update_state(
            tid,
            {"matter_id": shared_mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS", "04": "COMMITTED_V1_1"}},
            allow_quote_approval=True,
        )
        h_s = _DummyHandler("/api/stage02/save", tenant_id=tid)
        routes_stage02.handle_post_stage02(
            h_s,
            "/api/stage02/save",
            {"matter_id": shared_mid, "name": "notes.md", "content": content},
        )
        assert h_s.status_code == 200

    # Verify each tenant reads only its own file and bundle
    for tid, expected in (("tenant-alpha", b"ALPHA_PAYLOAD"), ("tenant-beta", b"BETA_PAYLOAD")):
        h_f = _DummyHandler(f"/api/stage02/file?matter_id={shared_mid}&name=notes.md", tenant_id=tid)
        routes_get.handle_get(h_f)
        assert h_f.status_code == 200
        assert h_f.wfile.getvalue() == expected

        h_z = _DummyHandler(f"/api/stage05/bundle?matter_id={shared_mid}", tenant_id=tid)
        routes_get.handle_get(h_z)
        assert h_z.status_code == 200
        with zipfile.ZipFile(io.BytesIO(h_z.wfile.getvalue()), "r") as zf:
            note_entries = [n for n in zf.namelist() if n.endswith("notes.md")]
            assert len(note_entries) == 1
            assert zf.read(note_entries[0]) == expected

    # Verify tenant-scoped event logs and hard-failure lessons directories
    h_fail = _DummyHandler("/api/matter/fail_hard", tenant_id="tenant-alpha")
    routes_stage01.handle_post_stage01(
        h_fail, "/api/matter/fail_hard", {"matter_id": shared_mid, "reason": "Alpha tolerance drift"}
    )
    assert h_fail.status_code == 200
    assert (data_dir / "tenants" / "tenant-alpha" / "lessons").is_dir()
    assert any((data_dir / "tenants" / "tenant-alpha" / "lessons").glob("Lessons_*.md"))
    assert not (data_dir / "tenants" / "tenant-beta" / "lessons").exists()
    assert (data_dir / "tenants" / "tenant-alpha" / "logs" / "flightdeck_events.jsonl").is_file()
    assert (data_dir / "tenants" / "tenant-beta" / "logs" / "flightdeck_events.jsonl").is_file()
    assert not (data_dir / "lessons").exists()


# ---------------------------------------------------------------------------
# 6. Scoped Webhook Idempotency & Tenant Filesystem Containment
# ---------------------------------------------------------------------------


def test_webhook_idempotency_is_scoped_per_tenant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261225-001"
    db.create_matter("tenant-alpha", mid)
    db.create_matter("tenant-beta", mid)

    assert db.record_webhook("tenant-alpha", "idem-001", "sha-a", "n8n", matter_id=mid)["status"] == "accepted"
    assert db.record_webhook("tenant-alpha", "idem-001", "sha-a", "n8n", matter_id=mid)["status"] == "deduplicated"
    # Same key in another tenant must succeed independently
    assert db.record_webhook("tenant-beta", "idem-001", "sha-b", "n8n", matter_id=mid)["status"] == "accepted"
    assert db.record_webhook("tenant-beta", "idem-001", "sha-b", "n8n", matter_id=mid)["status"] == "deduplicated"


def test_symlink_escape_across_tenants_is_blocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261225-001"
    db.create_matter("tenant-alpha", mid)
    db.create_matter("tenant-beta", mid)

    alpha_file = Path(doc_helpers.matter_dir("tenant-alpha", mid)) / "secret.md"
    alpha_file.write_text("ALPHA_SECRET", encoding="utf-8")

    # Plant a symlink inside tenant-beta pointing to tenant-alpha's file
    beta_link = Path(doc_helpers.matter_dir("tenant-beta", mid)) / "stolen.md"
    beta_link.symlink_to(alpha_file)

    h = _DummyHandler(
        f"/api/stage02/file?matter_id={mid}&name={urllib.parse.quote('stolen.md')}",
        tenant_id="tenant-beta",
    )
    routes_get.handle_get(h)
    assert h.status_code == 404
