"""Live integration tests for PostgreSQL RLS, per-tenant sequences, S3/MinIO storage,
two stateless backend instances, and SQLite->PostgreSQL+S3 migration.

Automatically skipped in offline CI when DATABASE_URL and S3_BUCKET are unset.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import http.server
import io
import json
import os
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
import sys
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend import app as app_mod  # noqa: E402
from backend import db, doc_helpers  # noqa: E402
from scripts import migrate_sqlite_to_pg_s3 as mig  # noqa: E402

RUN_LIVE_INTEGRATION = bool(
    os.environ.get("DATABASE_URL", "").strip().startswith(("postgres://", "postgresql://"))
    and os.environ.get("S3_BUCKET", "").strip()
)

pytestmark = pytest.mark.skipif(
    not RUN_LIVE_INTEGRATION,
    reason="Requires live PostgreSQL (DATABASE_URL) and S3/MinIO (S3_BUCKET).",
)


def _http_json(
    base_url: str,
    method: str,
    path: str,
    tenant_id: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"X-Tenant-Id": tenant_id}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = {"raw": body}
        return exc.code, parsed


def _http_bytes(
    base_url: str,
    path: str,
    tenant_id: str,
) -> tuple[int, bytes, dict[str, str]]:
    req = urllib.request.Request(
        f"{base_url}{path}",
        headers={"X-Tenant-Id": tenant_id},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, resp.read(), dict(resp.headers.items())
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers.items())


def test_schema_constraints_and_rls_metadata() -> None:
    """Verify non-superuser role, FORCE ROW LEVEL SECURITY, NOT NULL tenant_id, and composite PKs."""
    db.init_db()
    with db.pg_transaction("internal") as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
        )
        role_row = cur.fetchone()
        assert role_row is not None
        assert role_row["rolsuper"] is False, "Application DB role must NOT be a superuser"
        assert role_row["rolbypassrls"] is False, "Application DB role must have NOBYPASSRLS"

        expected_tables = [
            "matters",
            "quote_line_items",
            "stage_gates",
            "triage_items",
            "webhook_idempotency",
            "events",
            "matter_sequences",
            "subscriptions",
            "usage_events",
            "billing_sync_events",
            "stripe_webhook_events",
            "tenant_brands",
            "tenant_template_defaults",
            "tenant_api_keys",
        ]
        for tbl in expected_tables:
            cur.execute(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = %s",
                (tbl,),
            )
            rls_row = cur.fetchone()
            assert rls_row is not None, f"Missing table {tbl}"
            assert rls_row["relrowsecurity"] is True, f"RLS not enabled on {tbl}"
            assert rls_row["relforcerowsecurity"] is True, f"FORCE RLS not enabled on {tbl}"

            cur.execute(
                """
                SELECT is_nullable FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = %s AND column_name = 'tenant_id'
                """,
                (tbl,),
            )
            col_row = cur.fetchone()
            assert col_row is not None and col_row["is_nullable"] == "NO", (
                f"{tbl}.tenant_id must be NOT NULL"
            )

        # Verify tenants.tenant_id NOT NULL
        cur.execute(
            """
            SELECT is_nullable FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'tenants' AND column_name = 'tenant_id'
            """
        )
        t_col = cur.fetchone()
        assert t_col is not None and t_col["is_nullable"] == "NO"

        # Verify composite PK on webhook_idempotency (tenant_id, idempotency_key)
        cur.execute(
            """
            SELECT a.attname
            FROM pg_index i
            JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
            WHERE i.indrelid = 'webhook_idempotency'::regclass AND i.indisprimary
            ORDER BY array_position(i.indkey, a.attnum)
            """
        )
        pk_cols = [r["attname"] for r in cur.fetchall()]
        assert pk_cols == ["tenant_id", "idempotency_key"]


def test_postgres_rls_rejects_cross_tenant_select_update_delete_without_where() -> None:
    """Prove PostgreSQL RLS isolates SELECT, UPDATE, DELETE, and INSERT even on raw SQL without WHERE."""
    import psycopg

    db.init_db()
    t_a = "rls-tenant-a"
    t_b = "rls-tenant-b"
    mid_a = "MAT-20261226-901"
    mid_b = "MAT-20261226-902"

    db.ensure_tenant(t_a, "RLS Tenant A")
    db.ensure_tenant(t_b, "RLS Tenant B")

    now = db.utc_now()
    with db.pg_transaction(t_a) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM matters")
        cur.execute(
            """
            INSERT INTO matters (tenant_id, matter_id, entity, isolated, nickname, revision, created_at, updated_at)
            VALUES (%s, %s, 'FieldIT', 1, 'Tenant A Secret', 'v1.1', %s, %s)
            """,
            (t_a, mid_a, now, now),
        )

    with db.pg_transaction(t_b) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM matters")
        cur.execute(
            """
            INSERT INTO matters (tenant_id, matter_id, entity, isolated, nickname, revision, created_at, updated_at)
            VALUES (%s, %s, 'FieldIT', 1, 'Tenant B Secret', 'v1.1', %s, %s)
            """,
            (t_b, mid_b, now, now),
        )

    # 1. Raw SELECT without WHERE under tenant-a returns ONLY tenant-a
    with db.pg_transaction(t_a) as conn, conn.cursor() as cur:
        cur.execute("SELECT tenant_id, matter_id, nickname FROM matters")
        rows = cur.fetchall()
        assert [r["matter_id"] for r in rows] == [mid_a]

    # 2. Raw SELECT with unset tenant context fails closed (0 rows)
    with psycopg.connect(db.get_database_url()) as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SELECT set_config('app.current_tenant_id', '', true)")
                cur.execute("SELECT matter_id FROM matters")
                assert cur.fetchall() == []

    # 3. Raw INSERT for tenant-b inside tenant-a transaction is REJECTED by RLS WITH CHECK
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with db.pg_transaction(t_a) as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO matters (tenant_id, matter_id, entity, isolated, nickname, revision, created_at, updated_at)
                VALUES (%s, 'MAT-20261226-999', 'FieldIT', 1, 'Injected', 'v1.1', %s, %s)
                """,
                (t_b, now, now),
            )

    # 4. Raw UPDATE without WHERE under tenant-a does NOT touch tenant-b
    with db.pg_transaction(t_a) as conn, conn.cursor() as cur:
        cur.execute("UPDATE matters SET nickname = 'Tenant A Updated'")
        assert cur.rowcount == 1

    with db.pg_transaction(t_b) as conn, conn.cursor() as cur:
        cur.execute("SELECT nickname FROM matters WHERE matter_id = %s", (mid_b,))
        assert cur.fetchone()["nickname"] == "Tenant B Secret"

    # 5. Raw DELETE without WHERE under tenant-a deletes ONLY tenant-a; tenant-b survives
    with db.pg_transaction(t_a) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM matters")
        assert cur.rowcount == 1

    with db.pg_transaction(t_b) as conn, conn.cursor() as cur:
        cur.execute("SELECT matter_id, nickname FROM matters")
        rows_b = cur.fetchall()
        assert len(rows_b) == 1
        assert rows_b[0]["matter_id"] == mid_b
        assert rows_b[0]["nickname"] == "Tenant B Secret"

    # 6. Composite PK on webhook_idempotency isolates identical idempotency keys across tenants
    shared_key = "idem-shared-key-001"
    with db.pg_transaction(t_a) as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO matters (tenant_id, matter_id, entity, isolated, nickname, revision, created_at, updated_at)
            VALUES (%s, %s, 'FieldIT', 1, 'Tenant A Again', 'v1.1', %s, %s)
            """,
            (t_a, mid_a, now, now),
        )
        cur.execute(
            """
            INSERT INTO webhook_idempotency (tenant_id, idempotency_key, matter_id, payload_sha256, source, received_at)
            VALUES (%s, %s, %s, 'sha-a', 'n8n', %s)
            """,
            (t_a, shared_key, mid_a, now),
        )
    with db.pg_transaction(t_b) as conn, conn.cursor() as cur:
        cur.execute("SELECT payload_sha256 FROM webhook_idempotency WHERE idempotency_key = %s", (shared_key,))
        assert cur.fetchone() is None
        cur.execute(
            """
            INSERT INTO webhook_idempotency (tenant_id, idempotency_key, matter_id, payload_sha256, source, received_at)
            VALUES (%s, %s, %s, 'sha-b', 'n8n', %s)
            """,
            (t_b, shared_key, mid_b, now),
        )
        cur.execute("SELECT payload_sha256 FROM webhook_idempotency WHERE idempotency_key = %s", (shared_key,))
        assert cur.fetchone()["payload_sha256"] == "sha-b"


def test_postgres_rls_billing_and_api_keys_isolation_and_security_definer_lookups() -> None:
    """Verify RLS on billing & API key tables and SECURITY DEFINER lookups under flightdeck_app."""
    import psycopg

    db.init_db()
    t_a = "rls-billing-a"
    t_b = "rls-billing-b"
    db.ensure_tenant(t_a, "Billing Tenant A")
    db.ensure_tenant(t_b, "Billing Tenant B")

    # 1. API keys: scoped create/list/revoke + cross-tenant RLS block + SECURITY DEFINER lookup
    key_a = db.create_tenant_api_key(t_a, role="tenant_operator", label="pg-rls-a")
    key_b = db.create_tenant_api_key(t_b, role="tenant_operator", label="pg-rls-b")

    listed_a = db.list_tenant_api_keys(tenant_id=t_a)
    assert any(k["id"] == key_a["id"] for k in listed_a)
    assert all(k["tenant_id"] == t_a for k in listed_a)

    with db.pg_transaction(t_a) as conn, conn.cursor() as cur:
        cur.execute("SELECT tenant_id FROM tenant_api_keys")
        raw_tenants = {r["tenant_id"] for r in cur.fetchall()}
        assert raw_tenants == {t_a}

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with db.pg_transaction(t_a) as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tenant_api_keys (key_hash, key_prefix, tenant_id, role, allowed_avenues, label, revoked, created_at)
                VALUES ('deadbeef-cross-tenant', 'fd_live_xxxx', %s, 'tenant_operator', '[]', 'bad', 0, %s)
                """,
                (t_b, db.utc_now()),
            )

    looked_up_a = db.lookup_tenant_api_key(key_a["api_key"])
    looked_up_b = db.lookup_tenant_api_key(key_b["api_key"])
    assert looked_up_a is not None and looked_up_a["tenant_id"] == t_a
    assert looked_up_b is not None and looked_up_b["tenant_id"] == t_b

    assert db.revoke_tenant_api_key(key_id=key_a["id"], tenant_id=t_a) is True
    assert db.lookup_tenant_api_key(key_a["api_key"]) is None
    assert db.lookup_tenant_api_key(key_b["api_key"]) is not None

    # 2. Billing tables: subscriptions, usage_events, billing_sync_events, stripe_webhook_events
    db.upsert_subscription(
        t_a,
        "fieldit_pro",
        status="active",
        stripe_customer_id="cus_rls_a",
        stripe_subscription_id="sub_rls_a",
    )
    db.upsert_subscription(
        t_b,
        "fieldit_starter",
        status="active",
        stripe_customer_id="cus_rls_b",
        stripe_subscription_id="sub_rls_b",
    )
    db.record_usage_event(t_a, "typst_compile", quantity=3)
    db.record_usage_event(t_b, "typst_compile", quantity=5)
    db.record_stripe_webhook_event(f"evt_rls_a_{db.utc_now()}", "invoice.paid", t_a, "sha-a")
    db.record_stripe_webhook_event(f"evt_rls_b_{db.utc_now()}", "invoice.paid", t_b, "sha-b")

    with db.pg_transaction(t_a) as conn, conn.cursor() as cur:
        cur.execute("SELECT tenant_id FROM subscriptions")
        assert {r["tenant_id"] for r in cur.fetchall()} == {t_a}
        cur.execute("SELECT tenant_id FROM usage_events")
        assert {r["tenant_id"] for r in cur.fetchall()} == {t_a}
        cur.execute("SELECT tenant_id FROM stripe_webhook_events")
        assert {r["tenant_id"] for r in cur.fetchall()} == {t_a}

    found_b = db.find_subscription_by_stripe(stripe_subscription_id="sub_rls_b")
    assert found_b is not None and found_b["tenant_id"] == t_b
    found_by_cust = db.find_subscription_by_stripe(stripe_customer_id="cus_rls_a")
    assert found_by_cust is not None and found_by_cust["tenant_id"] == t_a


def test_atomic_per_tenant_matter_sequences_concurrent() -> None:
    """Verify concurrent per-tenant matter_sequences generate collision-free monotonic IDs."""
    db.init_db()
    ymd = "20261231"
    t1 = "seq-tenant-1"
    t2 = "seq-tenant-2"
    db.ensure_tenant(t1)
    db.ensure_tenant(t2)

    with db.pg_transaction(t1) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM matter_sequences WHERE date_ymd = %s", (ymd,))
    with db.pg_transaction(t2) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM matter_sequences WHERE date_ymd = %s", (ymd,))

    def _alloc(tid: str) -> str:
        with db.tenant_scope(tid):
            return db.next_matter_id(tenant_id=tid, date_ymd=ymd)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futs_1 = [pool.submit(_alloc, t1) for _ in range(10)]
        futs_2 = [pool.submit(_alloc, t2) for _ in range(10)]
        ids_1 = sorted(f.result() for f in futs_1)
        ids_2 = sorted(f.result() for f in futs_2)

    expected = [f"MAT-{ymd}-{i:03d}" for i in range(1, 11)]
    assert ids_1 == expected
    assert ids_2 == expected


def test_two_stateless_instances_share_postgres_and_s3_with_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove artifact upload, list, download, and Stage 05 bundle work across two stateless instances."""
    db.init_db()
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "")

    srv_1 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), app_mod.FlightDeckAPIHandler)
    srv_2 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), app_mod.FlightDeckAPIHandler)
    t1 = threading.Thread(target=srv_1.serve_forever, daemon=True)
    t2 = threading.Thread(target=srv_2.serve_forever, daemon=True)
    t1.start()
    t2.start()
    url_1 = f"http://127.0.0.1:{srv_1.server_address[1]}"
    url_2 = f"http://127.0.0.1:{srv_2.server_address[1]}"

    try:
        tenant_alpha = "fieldit-alpha"
        tenant_beta = "fieldit-beta"
        db.ensure_tenant(tenant_alpha, "FieldIT Alpha")
        db.ensure_tenant(tenant_beta, "FieldIT Beta")
        db.upsert_subscription(tenant_alpha, "fieldit_pro", status="active", provisioned=True)
        db.upsert_subscription(tenant_beta, "fieldit_pro", status="active", provisioned=True)

        # 1. Create matter on Instance 1 for tenant-alpha
        status, body = _http_json(
            url_1,
            "POST",
            "/api/matters",
            tenant_alpha,
            {
                "entity": "FieldIT",
                "nickname": "Stateless S3 Verification Matter",
                "intake_summary": "Cross-instance artifact persistence check.",
                "isolated": True,
            },
        )
        assert status == 201 or status == 200, body
        mid = body.get("matter_id") or (body.get("matter") or {}).get("matter_id") or (body.get("state") or {}).get("matter_id")
        assert mid and mid.startswith("MAT-"), body
        db.update_state(
            tenant_alpha,
            {"matter_id": mid, "gates": {"03-m1": "APPROVED", "04": "COMMITTED_V1_1"}},
            allow_quote_approval=True,
            allow_protected_gates=True,
        )

        # 2. Save artifact on Instance 1
        spec_name = f"{mid}_Spec_v1.1.md"
        spec_content = "# Stateless Spec\n\nVerified across two instances via S3/MinIO.\n"
        status, save_body = _http_json(
            url_1,
            "POST",
            "/api/stage02/save",
            tenant_alpha,
            {"matter_id": mid, "name": spec_name, "content": spec_content},
        )
        assert status == 200, save_body
        assert save_body.get("saved") == spec_name, save_body
        assert save_body.get("key") == f"tenants/{tenant_alpha}/matters/{mid}/{spec_name}", save_body

        # 3. List artifacts on Instance 2 for tenant-alpha
        status, files_body = _http_json(
            url_2,
            "GET",
            f"/api/stage02/files?matter_id={urllib.parse.quote(mid)}",
            tenant_alpha,
        )
        assert status == 200, files_body
        listed_names = [f["name"] for f in files_body["files"]]
        assert spec_name in listed_names

        # 4. Download/preview artifact on Instance 2 for tenant-alpha
        status, raw_file, _ = _http_bytes(
            url_2,
            f"/api/stage02/file?matter_id={urllib.parse.quote(mid)}&name={urllib.parse.quote(spec_name)}",
            tenant_alpha,
        )
        assert status == 200
        assert raw_file.decode("utf-8") == spec_content

        # 5. Export Stage 05 ZIP bundle on Instance 2 for tenant-alpha
        status, zip_bytes, headers = _http_bytes(
            url_2,
            f"/api/stage05/bundle?matter_id={urllib.parse.quote(mid)}",
            tenant_alpha,
        )
        assert status == 200
        assert "application/zip" in headers.get("Content-Type", "")
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            names = zf.namelist()
            assert any(n.endswith(spec_name) for n in names), names
            assert any(n.endswith("_bundle_manifest.json") for n in names), names

        # 6. Cross-tenant isolation: tenant-beta on Instance 2 cannot read or list tenant-alpha's matter
        status_b_file, _, _ = _http_bytes(
            url_2,
            f"/api/stage02/file?matter_id={urllib.parse.quote(mid)}&name={urllib.parse.quote(spec_name)}",
            tenant_beta,
        )
        assert status_b_file == 404

        status_b_files, body_b_files = _http_json(
            url_2,
            "GET",
            f"/api/stage02/files?matter_id={urllib.parse.quote(mid)}",
            tenant_beta,
        )
        assert status_b_files == 404, body_b_files
    finally:
        srv_1.shutdown()
        srv_2.shutdown()
        srv_1.server_close()
        srv_2.server_close()


def test_migration_script_moves_internal_avenues_with_verified_sha256(tmp_path: Path) -> None:
    """Verify scripts/migrate_sqlite_to_pg_s3.py imports SpatialOps, SLCreations, and Defiant Fungi
    into tenant_id='internal' with SHA-256 read-back verification."""
    legacy_dir = tmp_path / "legacy_data"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    sqlite_path = legacy_dir / "flightdeck.db"

    conn = sqlite3.connect(str(sqlite_path))
    conn.executescript(
        """
        CREATE TABLE matters (
            matter_id TEXT PRIMARY KEY,
            revision TEXT,
            entity TEXT,
            isolated INTEGER,
            selected_stage TEXT,
            frozen_release INTEGER,
            pricing_tier TEXT,
            full_value_usd REAL,
            overhead_floor_usd REAL,
            quote_usd REAL,
            quote_breakdown TEXT,
            webhook_queue_count INTEGER,
            idempotency_locked INTEGER,
            nickname TEXT,
            intake_summary TEXT,
            discovery_json TEXT,
            archived INTEGER,
            created_at TEXT,
            updated_at TEXT
        );
        CREATE TABLE stage_gates (
            matter_id TEXT,
            stage_code TEXT,
            verdict TEXT,
            updated_at TEXT,
            PRIMARY KEY (matter_id, stage_code)
        );
        CREATE TABLE triage_items (
            id TEXT PRIMARY KEY,
            matter_id TEXT,
            priority TEXT,
            title TEXT,
            detail TEXT,
            status TEXT,
            resolved_at TEXT
        );
        CREATE TABLE webhook_idempotency (
            idempotency_key TEXT PRIMARY KEY,
            matter_id TEXT,
            payload_sha256 TEXT,
            source TEXT,
            received_at TEXT
        );
        CREATE TABLE events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            matter_id TEXT,
            ts TEXT,
            actor TEXT,
            msg TEXT
        );
        """
    )

    avenue_matters = [
        ("MAT-20261220-001", "SpatialOps", 0, "SpatialOps CAD Bracket"),
        ("MAT-20261220-002", "SLCreations", 0, "SLCreations Laser Engraved Sign"),
        ("MAT-20261220-003", "Defiant Fungi", 0, "Defiant Fungi Lab SOP"),
    ]
    now = db.utc_now()
    for mid, entity, iso, nickname in avenue_matters:
        conn.execute(
            """
            INSERT INTO matters (
                matter_id, revision, entity, isolated, selected_stage, frozen_release,
                pricing_tier, full_value_usd, overhead_floor_usd, quote_usd, quote_breakdown,
                webhook_queue_count, idempotency_locked, nickname, intake_summary,
                discovery_json, archived, created_at, updated_at
            ) VALUES (?, 'v1.1', ?, ?, '02', 0, 'PARTNER_25', 1000.0, 400.0, 1000.0, '', 0, 1, ?, 'Legacy summary', '', 0, ?, ?)
            """,
            (mid, entity, iso, nickname, now, now),
        )
        conn.execute(
            "INSERT INTO stage_gates (matter_id, stage_code, verdict, updated_at) VALUES (?, '01', 'COMPLETE', ?)",
            (mid, now),
        )
        conn.execute(
            "INSERT INTO events (matter_id, ts, actor, msg) VALUES (?, ?, 'legacy', ?)",
            (mid, now, f"Legacy event for {entity}"),
        )
        mdir = legacy_dir / mid
        mdir.mkdir(parents=True, exist_ok=True)
        (mdir / f"{mid}_Spec_v1.1.md").write_text(f"# Spec for {entity}\n", encoding="utf-8")
        (legacy_dir / f"{mid}_Deliverable_v1.1.pdf").write_bytes(f"%PDF-1.4 {entity}".encode("utf-8"))

    lessons_dir = legacy_dir / "lessons"
    lessons_dir.mkdir(parents=True, exist_ok=True)
    (lessons_dir / "internal_lessons.md").write_text("# Lessons Learned\n- RLS active\n", encoding="utf-8")

    conn.execute(
        "INSERT INTO triage_items VALUES ('TRI-MIG-001', 'MAT-20261220-001', 'P2', 'Legacy Triage', 'note', 'OPEN', NULL)"
    )
    conn.execute(
        "INSERT INTO webhook_idempotency VALUES ('mig-idem-001', 'MAT-20261220-001', 'sha256-legacy', 'n8n', ?)",
        (now,),
    )
    conn.commit()
    conn.close()

    db.init_db()
    db.ensure_tenant("internal", "Internal")
    with db.pg_transaction("internal") as pg_conn, pg_conn.cursor() as cur:
        cur.execute("DELETE FROM matter_sequences WHERE date_ymd = %s", ("20261220",))

    report = mig.run_migration(data_dir=legacy_dir, tenant_id="internal")
    assert report["ok"] is True
    assert report["tenant_id"] == "internal"
    assert report["database"]["counts"]["matters"] == 3
    assert report["database"]["counts"]["stage_gates"] == 3
    assert report["database"]["counts"]["triage_items"] == 1
    assert report["database"]["counts"]["webhook_idempotency"] == 1
    assert report["storage"]["files_discovered"] == 7
    assert report["storage"]["files_verified"] == 7

    # Verify PostgreSQL rows under tenant_id='internal'
    with db.tenant_scope("internal"):
        matters = {m["matter_id"]: m for m in db.list_matters("internal")}
        for mid, entity, _, nickname in avenue_matters:
            assert mid in matters
            assert matters[mid]["entity"] == entity
            assert matters[mid]["nickname"] == nickname
            # Verify S3 object checksum matches local file
            spec_bytes = doc_helpers.get_matter_bytes(mid, f"{mid}_Spec_v1.1.md", tenant_id="internal")
            assert spec_bytes is not None
            expected_sha = hashlib.sha256((legacy_dir / mid / f"{mid}_Spec_v1.1.md").read_bytes()).hexdigest()
            assert hashlib.sha256(spec_bytes).hexdigest() == expected_sha

        # Verify sequence was synced past 003 for 20261220
        next_mid = db.next_matter_id(tenant_id="internal", date_ymd="20261220")
        assert next_mid == "MAT-20261220-004"


def test_migration_script_multi_tenant_all_tenants_and_idempotency(tmp_path: Path) -> None:
    """Verify --all-tenants migrates multi-tenant SQLite + data/tenants/<tid>/ with RLS isolation,
    canonical lesson_object_key() alignment, site/<rev>/ artifacts, and idempotent re-runs."""
    data_dir = tmp_path / "modern_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    sqlite_path = data_dir / "flightdeck.db"

    conn = sqlite3.connect(str(sqlite_path))
    conn.execute("PRAGMA foreign_keys = ON")
    for stmt in db._POSTGRES_SCHEMA_STATEMENTS:
        stripped = stmt.strip()
        if stripped.upper().startswith("ALTER TABLE"):
            continue
        sql = stripped.replace("BIGSERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
        sql = sql.replace("DOUBLE PRECISION", "REAL")
        conn.execute(sql)

    now = db.utc_now()
    tenants_spec = [
        ("mig-mt-alpha", "MAT-20261222-001"),
        ("mig-mt-beta", "MAT-20261222-002"),
    ]
    for tid, mid in tenants_spec:
        conn.execute(
            "INSERT INTO tenants (tenant_id, name, plan, created_at, updated_at) VALUES (?, ?, 'starter', ?, ?)",
            (tid, f"Name {tid}", now, now),
        )
        conn.execute(
            """
            INSERT INTO matters (
                tenant_id, matter_id, revision, entity, isolated, selected_stage,
                nickname, client_name, payment_status, is_demo, created_at, updated_at
            ) VALUES (?, ?, 'v1.1', 'FieldIT', 1, '02', ?, ?, 'DEPOSIT_PAID', 0, ?, ?)
            """,
            (tid, mid, f"MT Matter {tid}", f"Client {tid}", now, now),
        )
        conn.execute(
            """
            INSERT INTO quote_line_items (
                tenant_id, matter_id, sort_order, title, category,
                quantity, unit_label, unit_rate, taxable, line_total, created_at, updated_at
            ) VALUES (?, ?, 1, 'Install', 'Services', 1.0, 'ea', 250.0, 1, 250.0, ?, ?)
            """,
            (tid, mid, now, now),
        )
        conn.execute(
            "INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES (?, ?, ?, 'mig', ?)",
            (tid, mid, now, f"MT event {tid}"),
        )
        conn.execute(
            """
            INSERT INTO usage_events (
                tenant_id, matter_id, event_type, quantity, stage_code,
                billing_period, idempotency_key, metadata_json, created_at
            ) VALUES (?, ?, 'typst_compile', 1, '02c', '2026-12', ?, '{}', ?)
            """,
            (tid, mid, f"mt-usage-{tid}", now),
        )
        tdir = data_dir / "tenants" / tid
        (tdir / "lessons").mkdir(parents=True, exist_ok=True)
        (tdir / "lessons" / f"Lessons_{mid}.md").write_text(f"# Lesson for {tid}\n", encoding="utf-8")
        site_dir = tdir / "matters" / mid / "site" / "v1.1"
        site_dir.mkdir(parents=True, exist_ok=True)
        (site_dir / "index.html").write_text(f"<h1>{tid}</h1>", encoding="utf-8")

    conn.commit()
    conn.close()

    report1 = mig.run_migration(data_dir=data_dir, sqlite_path=sqlite_path, all_tenants=True)
    assert report1["ok"] is True
    assert report1["tenants"] == ["mig-mt-alpha", "mig-mt-beta"]

    # Re-run to verify idempotency across events, quote_line_items, and usage_events
    report2 = mig.run_migration(data_dir=data_dir, sqlite_path=sqlite_path, all_tenants=True)
    assert report2["ok"] is True

    for tid, mid in tenants_spec:
        with db.pg_transaction(tid) as pg_conn, pg_conn.cursor() as cur:
            cur.execute("SELECT matter_id, client_name, payment_status FROM matters")
            m_rows = cur.fetchall()
            assert [r["matter_id"] for r in m_rows] == [mid]
            assert m_rows[0]["client_name"] == f"Client {tid}"
            assert m_rows[0]["payment_status"] == "DEPOSIT_PAID"

            cur.execute("SELECT COUNT(*) AS c FROM events WHERE matter_id = %s", (mid,))
            assert cur.fetchone()["c"] == 1
            cur.execute("SELECT COUNT(*) AS c FROM quote_line_items WHERE matter_id = %s", (mid,))
            assert cur.fetchone()["c"] == 1
            cur.execute("SELECT COUNT(*) AS c FROM usage_events WHERE matter_id = %s", (mid,))
            assert cur.fetchone()["c"] == 1

        lesson_bytes = doc_helpers.get_key_bytes(doc_helpers.lesson_object_key(mid, tenant_id=tid))
        assert lesson_bytes is not None
        assert f"Lesson for {tid}" in lesson_bytes.decode("utf-8")

        site_bytes = doc_helpers.get_matter_site_file(mid, "v1.1", "index.html", tenant_id=tid)
        assert site_bytes is not None
        assert f"<h1>{tid}</h1>" == site_bytes.decode("utf-8")

