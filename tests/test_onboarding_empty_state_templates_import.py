"""Unit and HTTP integration tests for empty state, demo mode, entity templates, and CSV/JSON matter import."""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import app as api_app  # noqa: E402
import db  # noqa: E402
import routes_stage01  # noqa: E402


def _setup_fresh_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "127.0.0.1")
    db.init_db()
    return db_path


def _http_req(
    base_url: str,
    path: str,
    method: str = "GET",
    payload: Any = None,
    content_type: str = "application/json",
    headers: Dict[str, str] | None = None,
) -> Tuple[int, Dict[str, Any]]:
    data = None
    req_headers: Dict[str, str] = {"X-Tenant-Id": "internal"}
    if headers:
        req_headers.update(headers)
    if payload is not None:
        if isinstance(payload, bytes):
            data = payload
        elif isinstance(payload, str):
            data = payload.encode("utf-8")
        else:
            data = json.dumps(payload).encode("utf-8")
        req_headers["Content-Type"] = content_type
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _start_server() -> Tuple[ThreadingHTTPServer, str, threading.Thread]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), api_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}", thread


def test_fresh_db_empty_state_and_dependent_get_routes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_fresh_db(monkeypatch, tmp_path)
    server, base_url, thread = _start_server()
    try:
        code, matters_resp = _http_req(base_url, "/api/matters")
        assert code == 200
        assert matters_resp["total_count"] == 0
        assert matters_resp["filtered_count"] == 0
        assert matters_resp["matters"] == []

        code, state = _http_req(base_url, "/api/state")
        assert code == 200
        assert state["empty"] is True
        assert state["has_matters"] is False
        assert state["matter_id"] is None
        assert state["gates"] == {}

        code, hud = _http_req(base_url, "/api/esp32/hud")
        assert code == 200
        assert hud["empty"] is True
        assert hud["mid"] == ""
        assert hud["nick"] == "NO ACTIVE MATTER"

        code, files_resp = _http_req(base_url, "/api/stage02/files")
        assert code == 200
        assert files_resp["empty"] is True
        assert files_resp["matter_id"] is None
        assert files_resp["files"] == []

        code, file_err = _http_req(base_url, "/api/stage02/file?name=spec.md")
        assert code == 404
        assert file_err["error"] == "no_active_matter"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_is_demo_column_migration_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db.reset_init_state()
    data_dir = tmp_path / "legacy_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))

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
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO matters (matter_id, created_at, updated_at) VALUES ('MAT-20261216-001', '2026-12-16T00:00:00Z', '2026-12-16T00:00:00Z')"
        )

    db.init_db()
    db.init_db()

    with db.get_conn() as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(matters)").fetchall()}
        assert "is_demo" in cols
        row = conn.execute("SELECT is_demo FROM matters WHERE matter_id = 'MAT-20261216-001'").fetchone()
        assert row["is_demo"] == 0


def test_demo_seed_clear_and_delete_last_matter_succeeds(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_fresh_db(monkeypatch, tmp_path)
    server, base_url, thread = _start_server()
    try:
        # Seed demo matter on demand
        code, seeded = _http_req(base_url, "/api/matters/demo/seed", method="POST", payload={})
        assert code == 201
        assert seeded["status"] == "seeded"
        demo_id = seeded["matter_id"]
        assert seeded["matter"]["is_demo"] is True

        # Second seed call is idempotent (still 1 demo matter)
        code, seeded2 = _http_req(base_url, "/api/matters/demo/seed", method="POST", payload={})
        assert code == 201
        assert seeded2["matter_id"] == demo_id

        code, listed = _http_req(base_url, "/api/matters")
        assert code == 200
        assert listed["total_count"] == 1
        assert listed["matters"][0]["is_demo"] is True

        # Clear demo returns to zero matters
        code, cleared = _http_req(base_url, "/api/matters/demo/clear", method="POST", payload={})
        assert code == 200
        assert cleared["cleared_count"] == 1
        assert cleared["active_matter"]["empty"] is True
        assert cleared["active_matter"]["matter_id"] is None

        # Create a real matter and delete it as the last remaining matter -> HTTP 200 (no 409)
        db.upsert_subscription("internal", "fieldit_pro", status="active")
        code, created = _http_req(
            base_url,
            "/api/matters",
            method="POST",
            payload={"entity": "FieldIT-WhiteLabel", "isolated": False, "nickname": "WL Smart Hands"},
        )
        assert code == 201
        # FieldIT-WhiteLabel isolation default preserved
        assert created["isolated"] is True
        real_id = created["matter_id"]

        code, removed = _http_req(
            base_url,
            "/api/matter/remove",
            method="POST",
            payload={"matter_id": real_id},
        )
        assert code == 200
        assert removed["status"] == "removed"
        assert removed["active_matter"]["empty"] is True
        assert removed["active_matter"]["matter_id"] is None

        code, after = _http_req(base_url, "/api/matters")
        assert code == 200
        assert after["total_count"] == 0
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_import_csv_and_json_validation_id_generation_and_guardrails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_fresh_db(monkeypatch, tmp_path)
    db.upsert_subscription("internal", "fieldit_pro", status="active", provisioned=True)
    server, base_url, thread = _start_server()
    try:
        # 1. CSV import with HoneyBook-style column names, valid + invalid rows
        csv_text = "\n".join(
            [
                "Project Name,Brand,Scope,Client Isolated,Stage",
                "Laser Walnut Sign,SLCreations,Custom walnut laser sign,true,00",
                "MSP Rack Cutover,FieldIT-WhiteLabel,White-label switch swap,,01",
                "Bad Entity Job,UnknownCo,Invalid entity test,true,00",
                "Bypass Quote Gate,SpatialOps,Attempt post-quote stage,true,02",
                "WL Unisolated,FieldIT-WhiteLabel,Attempt unisolated WL,false,00",
                "Bad Iso Value,FieldIT,Invalid bool test,maybe,00",
            ]
        )
        code, resp = _http_req(
            base_url,
            "/api/matters/import",
            method="POST",
            payload={"format": "csv", "csv": csv_text},
        )
        assert code == 201
        assert resp["total_rows"] == 6
        assert resp["imported_count"] == 2
        assert resp["error_count"] == 4

        created_ids = [c["matter_id"] for c in resp["created"]]
        assert len(set(created_ids)) == 2
        assert resp["created"][0]["entity"] == "SLCreations"
        assert resp["created"][1]["entity"] == "FieldIT-WhiteLabel"
        assert resp["created"][1]["isolated"] is True

        err_codes = {e["row"]: e["error"] for e in resp["errors"]}
        assert err_codes[3] == "invalid_entity"
        assert err_codes[4] == "QUOTE_BRAKE_ENGAGED"
        assert err_codes[5] == "whitelabel_requires_isolation"
        assert err_codes[6] == "invalid_isolated"

        # 2. Delete first matter, then import via JSON without matter_id -> non-colliding ID generated
        code, _ = _http_req(base_url, "/api/matter/remove", method="POST", payload={"matter_id": created_ids[0]})
        assert code == 200

        json_rows = [
            {"nickname": "Fruiting Chamber Sensor", "entity": "Defiant Fungi", "isolated": False, "brief": "CO2 & RH rig"},
            {"matter_id": created_ids[1], "nickname": "Dup Existing", "entity": "SpatialOps"},
            {"matter_id": "../evil", "nickname": "Bad ID", "entity": "SpatialOps"},
        ]
        code, resp_json = _http_req(
            base_url,
            "/api/matters/import",
            method="POST",
            payload={"format": "json", "rows": json_rows},
        )
        assert code == 201
        assert resp_json["imported_count"] == 1
        assert resp_json["error_count"] == 2
        new_id = resp_json["created"][0]["matter_id"]
        assert new_id not in created_ids
        json_errs = {e["row"]: e["error"] for e in resp_json["errors"]}
        assert json_errs[2] == "duplicate_matter_id"
        assert json_errs[3] == "invalid_matter_id"

        # 3. Raw text/csv Content-Type also supported
        code, raw_resp = _http_req(
            base_url,
            "/api/matters/import",
            method="POST",
            payload="nickname,entity\nRaw CSV Matter,FieldIT\n",
            content_type="text/csv",
        )
        assert code == 201
        assert raw_resp["imported_count"] == 1

        # 4. Batch size cap enforced (> 100 rows -> 400)
        too_many = [{"nickname": f"Row {i}", "entity": "SpatialOps"} for i in range(routes_stage01.MAX_IMPORT_BATCH_SIZE + 1)]
        code, cap_resp = _http_req(base_url, "/api/matters/import", method="POST", payload={"rows": too_many})
        assert code == 400
        assert cap_resp["error"] == "batch_size_exceeded"

        # 5. Payload size cap enforced (> 512 KiB -> 413)
        import http.client
        import urllib.parse

        parsed_base = urllib.parse.urlsplit(base_url)
        conn = http.client.HTTPConnection(parsed_base.hostname, parsed_base.port, timeout=5.0)
        try:
            oversized_len = routes_stage01.MAX_IMPORT_PAYLOAD_BYTES + 1024
            conn.putrequest("POST", "/api/matters/import")
            conn.putheader("Content-Type", "text/csv")
            conn.putheader("Content-Length", str(oversized_len))
            conn.endheaders()
            try:
                conn.send(b"nickname,entity,brief\nBig,SpatialOps,")
            except OSError:
                pass
            http_resp = conn.getresponse()
            code = http_resp.status
            size_resp = json.loads(http_resp.read().decode("utf-8"))
        finally:
            conn.close()
        assert code == 413
        assert size_resp["error"] == "payload_too_large"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_frontend_entity_parity_templates_and_import_modal_present() -> None:
    index_html = (DASHBOARD_DIR / "index.html").read_text(encoding="utf-8")
    actions_js = (DASHBOARD_DIR / "assets" / "flightdeck-actions.js").read_text(encoding="utf-8")
    core_js = (DASHBOARD_DIR / "assets" / "flightdeck-core.js").read_text(encoding="utf-8")

    expected_entities = ["SpatialOps", "SLCreations", "Defiant Fungi", "FieldIT", "FieldIT-WhiteLabel"]

    # Launchpad #new-matter-entity contains all 5 entities
    lp_select = re.search(r'<select[^>]+id="new-matter-entity"[^>]*>(.*?)</select>', index_html, re.DOTALL)
    assert lp_select is not None
    starter_templates_match = re.search(r"const ENTITY_STARTER_TEMPLATES = \{(.*?)\n\};", core_js, re.DOTALL)
    assert starter_templates_match is not None, "flightdeck-core.js missing ENTITY_STARTER_TEMPLATES"
    starter_templates_block = starter_templates_match.group(1)
    for ent in expected_entities:
        assert f'value="{ent}"' in lp_select.group(1), f"Launchpad #new-matter-entity missing {ent}"
        assert f'value="{ent}"' in actions_js, f"Modal #fd-new-matter-entity missing {ent}"
        assert f"'{ent}': [" in starter_templates_block, f"flightdeck-core.js missing starter templates for {ent}"

    # Launchpad has empty-state demo buttons, unified tabbed setup checklist, starter templates, and import modal
    for elem_id in (
        'id="onboarding-steps-list"',
        'id="tab-getting-started"',
        'id="tab-fieldit-billing"',
        'id="new-matter-templates"',
        'id="btn-load-demo"',
        'id="btn-clear-demo"',
        'id="demo-action-status"',
        'id="import-matters-modal"',
        'id="import-file-input"',
        'id="import-column-map"',
        'id="import-preview-body"',
        'id="import-summary"',
    ):
        assert elem_id in index_html, f"index.html missing {elem_id}"

    # In-app modal has starter templates container
    assert 'id="fd-new-matter-templates"' in actions_js


def test_import_enforces_avenue_authorization_and_scoped_default_entity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_fresh_db(monkeypatch, tmp_path)
    db.upsert_subscription("acme-fieldit", "fieldit_pro", status="active", provisioned=True)
    db.upsert_subscription("spatialops-internal", "fieldit_pro", status="active", provisioned=True)
    admin_token = "test-admin-import-token"
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", admin_token)
    server, base_url, thread = _start_server()
    try:
        admin_headers = {"Authorization": f"Bearer {admin_token}", "X-Tenant-Id": "spatialops-internal"}

        # Issue a FieldIT-scoped tenant_operator API key via POST /api/auth/keys
        code, key_resp = _http_req(
            base_url,
            "/api/auth/keys",
            method="POST",
            payload={
                "tenant_id": "acme-fieldit",
                "role": "tenant_operator",
                "allowed_avenues": ["FieldIT"],
                "label": "fieldit-import-test",
            },
            headers=admin_headers,
        )
        assert code == 201, f"Failed to create FieldIT key: {code} {key_resp}"
        fieldit_key = key_resp["api_key"]
        fieldit_headers = {"Authorization": f"Bearer {fieldit_key}", "X-Tenant-Id": "acme-fieldit"}

        # 1. Explicit forbidden entity (SpatialOps) -> 403 FORBIDDEN_AVENUE, 0 created
        code, forbidden_resp = _http_req(
            base_url,
            "/api/matters/import",
            method="POST",
            payload={
                "rows": [
                    {
                        "matter_id": "MAT-20261227-099",
                        "entity": "SpatialOps",
                        "intake_summary": "forbidden explicit entity",
                    }
                ]
            },
            headers=fieldit_headers,
        )
        assert code == 403
        assert forbidden_resp["error"] == "FORBIDDEN_AVENUE"
        assert forbidden_resp["imported_count"] == 0
        assert forbidden_resp["error_count"] == 1
        assert forbidden_resp["errors"][0]["error"] == "FORBIDDEN_AVENUE"

        # 2. Omitted entity defaults to caller's first allowed avenue (FieldIT), not SpatialOps
        code, default_resp = _http_req(
            base_url,
            "/api/matters/import",
            method="POST",
            payload={
                "rows": [
                    {
                        "matter_id": "MAT-20261227-100",
                        "intake_summary": "omitted entity should default to FieldIT",
                    }
                ]
            },
            headers=fieldit_headers,
        )
        assert code == 201
        assert default_resp["imported_count"] == 1
        assert default_resp["error_count"] == 0
        assert default_resp["created"][0]["matter_id"] == "MAT-20261227-100"
        assert default_resp["created"][0]["entity"] == "FieldIT"

        # 3. Mixed JSON batch: only authorized FieldIT rows persisted, forbidden avenues rejected
        code, mixed_resp = _http_req(
            base_url,
            "/api/matters/import",
            method="POST",
            payload={
                "rows": [
                    {"matter_id": "MAT-20261227-101", "entity": "FieldIT", "nickname": "Allowed Switch"},
                    {"matter_id": "MAT-20261227-102", "entity": "SpatialOps", "nickname": "Forbidden Spatial"},
                    {"matter_id": "MAT-20261227-103", "entity": "SLCreations", "nickname": "Forbidden SLC"},
                    {"matter_id": "MAT-20261227-104", "nickname": "Allowed Default"},
                ]
            },
            headers=fieldit_headers,
        )
        assert code == 201
        assert mixed_resp["total_rows"] == 4
        assert mixed_resp["imported_count"] == 2
        assert mixed_resp["error_count"] == 2
        assert [(c["matter_id"], c["entity"]) for c in mixed_resp["created"]] == [
            ("MAT-20261227-101", "FieldIT"),
            ("MAT-20261227-104", "FieldIT"),
        ]
        err_by_row = {e["row"]: e["error"] for e in mixed_resp["errors"]}
        assert err_by_row == {2: "FORBIDDEN_AVENUE", 3: "FORBIDDEN_AVENUE"}

        # 4. Mixed CSV batch also enforces avenue access and scoped defaults
        csv_text = "\n".join(
            [
                "Project Name,Brand,Scope",
                "CSV Allowed Explicit,FieldIT,Firewall replacement",
                "CSV Forbidden,SpatialOps,Should be blocked",
                "CSV Allowed Default,,Cable pull",
            ]
        )
        code, csv_resp = _http_req(
            base_url,
            "/api/matters/import",
            method="POST",
            payload={"format": "csv", "csv": csv_text},
            headers=fieldit_headers,
        )
        assert code == 201
        assert csv_resp["imported_count"] == 2
        assert csv_resp["error_count"] == 1
        assert all(c["entity"] == "FieldIT" for c in csv_resp["created"])
        assert csv_resp["errors"][0]["row"] == 2
        assert csv_resp["errors"][0]["error"] == "FORBIDDEN_AVENUE"

        # 5. Verify via GET /api/matters?tenant_id=acme-fieldit that no SpatialOps matters exist
        code, list_resp = _http_req(
            base_url,
            "/api/matters?tenant_id=acme-fieldit",
            headers={"Authorization": f"Bearer {admin_token}", "X-Tenant-Id": "acme-fieldit"},
        )
        assert code == 200
        matters_by_id = {m["matter_id"]: m for m in list_resp["matters"]}
        assert "MAT-20261227-099" not in matters_by_id
        assert "MAT-20261227-102" not in matters_by_id
        assert "MAT-20261227-103" not in matters_by_id
        assert matters_by_id["MAT-20261227-100"]["entity"] == "FieldIT"
        assert all(m["entity"] == "FieldIT" for m in list_resp["matters"])

        # 6. Non-admin principal with empty allowed_avenues has every row rejected with FORBIDDEN_AVENUE
        empty_key = db.create_tenant_api_key(
            tenant_id="acme-no-avenues",
            role="tenant_operator",
            allowed_avenues=[],
            label="empty-avenues-test",
        )["api_key"]
        empty_headers = {"Authorization": f"Bearer {empty_key}", "X-Tenant-Id": "acme-no-avenues"}
        code, empty_resp = _http_req(
            base_url,
            "/api/matters/import",
            method="POST",
            payload={
                "rows": [
                    {"matter_id": "MAT-20261227-110", "intake_summary": "omitted entity"},
                    {"matter_id": "MAT-20261227-111", "entity": "FieldIT", "intake_summary": "explicit entity"},
                ]
            },
            headers=empty_headers,
        )
        assert code == 403
        assert empty_resp["error"] == "FORBIDDEN_AVENUE"
        assert empty_resp["imported_count"] == 0
        assert empty_resp["error_count"] == 2
        assert [e["error"] for e in empty_resp["errors"]] == ["FORBIDDEN_AVENUE", "FORBIDDEN_AVENUE"]

        # 7. Admin principal keeps default SpatialOps behavior and cross-avenue import access
        code, admin_resp = _http_req(
            base_url,
            "/api/matters/import",
            method="POST",
            payload={
                "rows": [
                    {"matter_id": "MAT-20261227-120", "intake_summary": "admin omitted entity"},
                    {"matter_id": "MAT-20261227-121", "entity": "FieldIT", "intake_summary": "admin explicit FieldIT"},
                ]
            },
            headers=admin_headers,
        )
        assert code == 201
        assert [(c["matter_id"], c["entity"]) for c in admin_resp["created"]] == [
            ("MAT-20261227-120", "SpatialOps"),
            ("MAT-20261227-121", "FieldIT"),
        ]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


class _ImportFakeHandler:
    def __init__(self, tenant_id: str = "internal") -> None:
        self.status_code: int | None = None
        self.payload: Dict[str, Any] | None = None
        self.headers: Dict[str, str] = {"X-Tenant-Id": tenant_id}

    def _send_json(self, status_code: int, payload: Dict[str, Any]) -> None:
        self.status_code = status_code
        self.payload = payload


def test_import_100_row_auto_id_batch_has_bounded_id_allocation_queries(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_fresh_db(monkeypatch, tmp_path)
    monkeypatch.setattr(db, "utc_now", lambda: "2026-12-28T12:00:00Z")

    # Pre-seed 10 existing same-day matters so the scan is non-trivial
    for i in range(1, 11):
        db.create_matter("internal", f"MAT-20261228-{i:03d}", entity="SpatialOps", nickname=f"Seed {i}")

    traced_sql: list[str] = []
    orig_get_write_conn = db.get_write_conn

    from contextlib import contextmanager

    @contextmanager
    def _traced_get_write_conn() -> Any:
        with orig_get_write_conn() as conn:
            conn.set_trace_callback(traced_sql.append)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    monkeypatch.setattr(db, "get_write_conn", _traced_get_write_conn)

    rows = [{"nickname": f"Bulk Auto {i}", "entity": "SpatialOps"} for i in range(100)]
    handler = _ImportFakeHandler("internal")
    routes_stage01.handle_post_stage01(handler, "/api/matters/import", {"format": "json", "rows": rows})

    assert handler.status_code == 201
    assert handler.payload is not None
    assert handler.payload["imported_count"] == 100
    assert handler.payload["error_count"] == 0
    allocated_ids = [item["matter_id"] for item in handler.payload["created"]]
    assert allocated_ids == [f"MAT-20261228-{i:03d}" for i in range(11, 111)]

    # Verify O(1) ID-allocation queries (1 sequence SELECT + 1 same-day LIKE scan) and 0 IN(...) duplicate checks
    seq_selects = [q for q in traced_sql if "FROM matter_sequences" in q]
    like_scans = [q for q in traced_sql if "FROM matters" in q and "LIKE" in q]
    in_checks = [q for q in traced_sql if "FROM matters" in q and "IN (" in q]
    assert len(seq_selects) == 1
    assert len(like_scans) == 1
    assert len(in_checks) == 0


def test_import_mixed_explicit_and_auto_ids_avoids_collisions_and_batches_duplicates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_fresh_db(monkeypatch, tmp_path)
    monkeypatch.setattr(db, "utc_now", lambda: "2026-12-28T14:00:00Z")

    db.create_matter("internal", "MAT-20261228-003", entity="SpatialOps", nickname="Existing 3")

    traced_sql: list[str] = []
    orig_get_write_conn = db.get_write_conn

    from contextlib import contextmanager

    @contextmanager
    def _traced_get_write_conn() -> Any:
        with orig_get_write_conn() as conn:
            conn.set_trace_callback(traced_sql.append)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    monkeypatch.setattr(db, "get_write_conn", _traced_get_write_conn)

    rows = [
        {"nickname": "Auto First", "entity": "SpatialOps"},
        {"matter_id": "MAT-20261228-005", "nickname": "Explicit Same Day", "entity": "FieldIT"},
        {"matter_id": "MAT-20261228-003", "nickname": "Dup Existing", "entity": "SpatialOps"},
        {"matter_id": "MAT-20261228-005", "nickname": "Dup In Batch", "entity": "SpatialOps"},
        {"matter_id": "MAT-20261220-500", "nickname": "Explicit Prior Day", "entity": "SLCreations"},
        {"nickname": "Auto Second", "entity": "Defiant Fungi"},
    ]
    handler = _ImportFakeHandler("internal")
    routes_stage01.handle_post_stage01(handler, "/api/matters/import", {"format": "json", "rows": rows})

    assert handler.status_code == 201
    assert handler.payload is not None
    assert handler.payload["imported_count"] == 4
    assert handler.payload["error_count"] == 2
    assert [(c["row"], c["matter_id"]) for c in handler.payload["created"]] == [
        (1, "MAT-20261228-006"),
        (2, "MAT-20261228-005"),
        (5, "MAT-20261220-500"),
        (6, "MAT-20261228-007"),
    ]
    assert {e["row"]: e["error"] for e in handler.payload["errors"]} == {
        3: "duplicate_matter_id",
        4: "duplicate_matter_id",
    }

    # Exactly one batched IN (...) duplicate query and one O(1) batch ID allocation
    in_checks = [q for q in traced_sql if "FROM matters" in q and "IN (" in q]
    seq_selects = [q for q in traced_sql if "FROM matter_sequences" in q]
    like_scans = [q for q in traced_sql if "FROM matters" in q and "LIKE" in q]
    assert len(in_checks) == 1
    assert len(seq_selects) == 1
    assert len(like_scans) == 1


def test_import_tenant_isolation_and_sequence_overflow_rollback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_fresh_db(monkeypatch, tmp_path)
    monkeypatch.setattr(db, "utc_now", lambda: "2026-12-28T16:00:00Z")

    # Tenant A is near daily exhaustion (998)
    db.create_matter("tenant-a", "MAT-20261228-998", entity="SpatialOps", nickname="A998")

    # Tenant B is completely isolated and imports cleanly starting at -001
    handler_b = _ImportFakeHandler("tenant-b")
    routes_stage01.handle_post_stage01(
        handler_b,
        "/api/matters/import",
        {
            "format": "json",
            "rows": [
                {"nickname": "B1", "entity": "SpatialOps"},
                {"nickname": "B2", "entity": "FieldIT"},
            ],
        },
    )
    assert handler_b.status_code == 201
    assert handler_b.payload is not None
    assert [c["matter_id"] for c in handler_b.payload["created"]] == [
        "MAT-20261228-001",
        "MAT-20261228-002",
    ]

    # Tenant A attempts a batch that overflows (1 explicit -999 + 1 auto -> 1000) -> OverflowError & full rollback
    handler_a = _ImportFakeHandler("tenant-a")
    with pytest.raises(OverflowError, match="matter_sequence_exhausted"):
        routes_stage01.handle_post_stage01(
            handler_a,
            "/api/matters/import",
            {
                "format": "json",
                "rows": [
                    {"matter_id": "MAT-20261228-999", "nickname": "A999", "entity": "SpatialOps"},
                    {"nickname": "AOverflow", "entity": "SpatialOps"},
                ],
            },
        )

    # Verify rollback: MAT-20261228-999 was NOT committed and last_seq remains 998
    tenant_a_ids = [m["matter_id"] for m in db.list_matters("tenant-a", archived="all")]
    assert tenant_a_ids == ["MAT-20261228-998"]
    with db.get_conn() as conn:
        seq_row = conn.execute(
            "SELECT last_seq FROM matter_sequences WHERE tenant_id = ? AND date_ymd = ?",
            ("tenant-a", "20261228"),
        ).fetchone()
        assert seq_row is not None and seq_row["last_seq"] == 998


def test_import_postgres_branch_batches_duplicate_checks_and_id_allocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import contextmanager

    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(db, "utc_now", lambda: "2026-12-28T18:00:00Z")
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)

    class _FakeCursor:
        def __init__(self, one: Dict[str, Any] | None = None, many: list[Dict[str, Any]] | None = None) -> None:
            self._one = one
            self._many = many if many is not None else []

        def fetchone(self) -> Dict[str, Any] | None:
            return self._one

        def fetchall(self) -> list[Dict[str, Any]]:
            return list(self._many)

    class _FakePgConn:
        def __init__(self) -> None:
            self.queries: list[Tuple[str, Tuple[Any, ...]]] = []

        def execute(self, sql: str, params: Tuple[Any, ...] = ()) -> _FakeCursor:
            self.queries.append((sql, params))
            if "IN (" in sql:
                return _FakeCursor(many=[{"matter_id": "MAT-20261228-002"}])
            if "FROM matter_sequences" in sql:
                return _FakeCursor(one={"last_seq": 3})
            if "FROM matters" in sql and "LIKE" in sql:
                return _FakeCursor(many=[{"matter_id": "MAT-20261228-002"}])
            return _FakeCursor()

    fake_conn = _FakePgConn()
    seeded_ids: list[str] = []

    @contextmanager
    def _fake_pg_transaction(tenant_id: str) -> Any:
        assert tenant_id == "tenant-pg"
        yield fake_conn

    monkeypatch.setattr(db, "pg_transaction", _fake_pg_transaction)
    monkeypatch.setattr(db, "_ensure_tenant_pg", lambda conn, tid, now=None: None)
    monkeypatch.setattr(
        db,
        "_seed_matter_pg",
        lambda conn, tid, mid, *args, **kwargs: seeded_ids.append(mid),
    )

    # 1. Mixed batch: 1 batched IN (...) query, 1 batch ID allocation respecting non-duplicate reserved_ids
    handler = _ImportFakeHandler("tenant-pg")
    routes_stage01.handle_post_stage01(
        handler,
        "/api/matters/import",
        {
            "format": "json",
            "rows": [
                {"nickname": "PG Auto 1", "entity": "SpatialOps"},
                {"matter_id": "MAT-20261228-002", "nickname": "PG Dup", "entity": "SpatialOps"},
                {"matter_id": "MAT-20261228-006", "nickname": "PG Explicit", "entity": "FieldIT"},
                {"nickname": "PG Auto 2", "entity": "SLCreations"},
            ],
        },
    )
    assert handler.status_code == 201
    assert handler.payload is not None
    assert [c["matter_id"] for c in handler.payload["created"]] == [
        "MAT-20261228-007",
        "MAT-20261228-006",
        "MAT-20261228-008",
    ]
    assert seeded_ids == ["MAT-20261228-007", "MAT-20261228-006", "MAT-20261228-008"]
    assert handler.payload["errors"] == [
        {
            "row": 2,
            "matter_id": "MAT-20261228-002",
            "error": "duplicate_matter_id",
            "message": "Matter 'MAT-20261228-002' already exists.",
        }
    ]
    in_queries = [q for q in fake_conn.queries if "IN (" in q[0]]
    seq_queries = [q for q in fake_conn.queries if "FROM matter_sequences" in q[0]]
    assert len(in_queries) == 1
    assert in_queries[0][1] == ("tenant-pg", "MAT-20261228-002", "MAT-20261228-006")
    assert len(seq_queries) == 1
    assert "FOR UPDATE" in seq_queries[0][0]

    # 2. Auto-only batch skips the IN (...) query completely
    fake_conn.queries.clear()
    seeded_ids.clear()
    handler_auto = _ImportFakeHandler("tenant-pg")
    routes_stage01.handle_post_stage01(
        handler_auto,
        "/api/matters/import",
        {
            "format": "json",
            "rows": [
                {"nickname": "PG Auto Only 1", "entity": "SpatialOps"},
                {"nickname": "PG Auto Only 2", "entity": "FieldIT"},
            ],
        },
    )
    assert handler_auto.status_code == 201
    assert [q for q in fake_conn.queries if "IN (" in q[0]] == []
    assert len([q for q in fake_conn.queries if "FROM matter_sequences" in q[0]]) == 1
    assert seeded_ids == ["MAT-20261228-004", "MAT-20261228-005"]
