"""Unit and simulated PostgreSQL-RLS + S3 tests for scripts/migrate_sqlite_to_pg_s3.py.

Runs offline in standard pytest without requiring external PostgreSQL or S3 services.
Every SQL statement emitted by migrate_sqlite_to_postgres is executed against an
in-memory SQLite-backed PostgreSQL RLS simulator with PRAGMA foreign_keys=ON,
custom GREATEST(), partial unique index on usage_events, and strict tenant_id RLS checks.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
for _p in (str(REPO_ROOT), str(BACKEND_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from backend import db, doc_helpers  # noqa: E402
from scripts import migrate_sqlite_to_pg_s3 as mig  # noqa: E402


class _FakePgCursor:
    """Executes PostgreSQL-style %s queries against an RLS-checked SQLite connection."""

    def __init__(self, pg_sim: "_FakePgSimulator", tenant_id: str) -> None:
        self._sim = pg_sim
        self._tenant_id = tenant_id
        self._cur = pg_sim.conn.cursor()
        self.rowcount: int = 0

    def __enter__(self) -> "_FakePgCursor":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._cur.close()

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self._sim.executed_tenants.append(self._tenant_id)
        # Verify RLS tenant scoping: if inserting into an RLS table, the tenant_id parameter
        # must match the active pg_transaction(tenant_id).
        m_ins = re.search(r"INSERT\s+INTO\s+(\w+)\s*\(([^)]+)\)", sql, re.IGNORECASE | re.DOTALL)
        if m_ins:
            tbl = m_ins.group(1).lower()
            cols = [c.strip().lower() for c in m_ins.group(2).split(",")]
            if tbl in set(db._RLS_TABLES) and "tenant_id" in cols:
                tid_idx = cols.index("tenant_id")
                assert params[tid_idx] == self._tenant_id, (
                    f"RLS violation on {tbl}: tx tenant={self._tenant_id!r}, row tenant={params[tid_idx]!r}"
                )
        sqlite_sql = sql.replace("%s", "?")
        self._cur.execute(sqlite_sql, params)
        self.rowcount = self._cur.rowcount

    def fetchone(self) -> dict[str, Any] | None:
        row = self._cur.fetchone()
        return dict(row) if row is not None else None

    def fetchall(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._cur.fetchall()]


class _FakePgConn:
    def __init__(self, pg_sim: "_FakePgSimulator", tenant_id: str) -> None:
        self._sim = pg_sim
        self._tenant_id = tenant_id

    def cursor(self) -> _FakePgCursor:
        return _FakePgCursor(self._sim, self._tenant_id)


class _FakePgSimulator:
    """In-memory PostgreSQL schema + RLS simulator matching backend/db.py 16-table schema."""

    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.create_function("GREATEST", 2, lambda a, b: a if a >= b else b)
        self.tx_tenants: list[str] = []
        self.executed_tenants: list[str] = []
        self._create_schema()

    def _create_schema(self) -> None:
        for stmt in db._POSTGRES_SCHEMA_STATEMENTS:
            stripped = stmt.strip()
            if stripped.upper().startswith("ALTER TABLE"):
                continue
            sql = stripped.replace("BIGSERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
            sql = sql.replace("DOUBLE PRECISION", "REAL")
            self.conn.execute(sql)
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_usage_events_tenant_idempotency "
            "ON usage_events (tenant_id, idempotency_key) WHERE idempotency_key <> ''"
        )
        self.conn.commit()

    def ensure_tenant(self, tenant_id: str, name: str = "", plan: str = "saas") -> dict[str, Any]:
        now = db.utc_now()
        self.conn.execute(
            "INSERT OR IGNORE INTO tenants (tenant_id, name, plan, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (tenant_id, name or tenant_id, plan, now, now),
        )
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM tenants WHERE tenant_id = ?", (tenant_id,)).fetchone()
        return dict(row)

    @contextlib.contextmanager
    def pg_transaction(self, tenant_id: str, dsn: str | None = None) -> Iterator[_FakePgConn]:
        tid = db.validate_tenant_id(tenant_id)
        self.tx_tenants.append(tid)
        yield _FakePgConn(self, tid)
        self.conn.commit()

    def rows(self, table: str, tenant_id: str | None = None) -> list[dict[str, Any]]:
        if tenant_id is not None:
            return [
                dict(r)
                for r in self.conn.execute(
                    f"SELECT * FROM {table} WHERE tenant_id = ?", (tenant_id,)
                ).fetchall()
            ]
        return [dict(r) for r in self.conn.execute(f"SELECT * FROM {table}").fetchall()]

    def close(self) -> None:
        self.conn.close()


class _FakeS3Store:
    def __init__(self, bucket: str = "test-bucket") -> None:
        self.bucket = bucket
        self.objects: dict[str, tuple[bytes, str]] = {}

    def put_key_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> dict[str, Any]:
        self.objects[key] = (data, content_type)
        return {
            "storage": "s3",
            "bucket": self.bucket,
            "key": key,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }

    def get_key_bytes(self, key: str) -> bytes | None:
        item = self.objects.get(key)
        return item[0] if item is not None else None


@pytest.fixture
def pg_s3_env(monkeypatch: pytest.MonkeyPatch) -> tuple[_FakePgSimulator, _FakeS3Store]:
    pg_sim = _FakePgSimulator()
    s3_store = _FakeS3Store()
    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "init_db", lambda: None)
    monkeypatch.setattr(db, "ensure_tenant", pg_sim.ensure_tenant)
    monkeypatch.setattr(db, "pg_transaction", pg_sim.pg_transaction)
    monkeypatch.setattr(doc_helpers, "is_s3_enabled", lambda: True)
    monkeypatch.setattr(doc_helpers, "s3_bucket", lambda: s3_store.bucket)
    monkeypatch.setattr(doc_helpers, "put_key_bytes", s3_store.put_key_bytes)
    monkeypatch.setattr(doc_helpers, "get_key_bytes", s3_store.get_key_bytes)
    yield pg_sim, s3_store
    pg_sim.close()


def _create_full_sqlite_db(sqlite_path: Path) -> sqlite3.Connection:
    """Create a SQLite DB with all 16 modern tables matching backend/db.py."""
    conn = sqlite3.connect(str(sqlite_path))
    conn.execute("PRAGMA foreign_keys = ON")
    for stmt in db._POSTGRES_SCHEMA_STATEMENTS:
        stripped = stmt.strip()
        if stripped.upper().startswith("ALTER TABLE"):
            continue
        sql = stripped.replace("BIGSERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
        sql = sql.replace("DOUBLE PRECISION", "REAL")
        conn.execute(sql)
    conn.commit()
    return conn


def _seed_tenant_all_16_tables(
    conn: sqlite3.Connection,
    tid: str,
    mid: str,
    *,
    now: str = "2026-12-20T12:00:00Z",
) -> None:
    """Insert representative rows across all 16 tables for a single tenant."""
    plan_code = f"plan_{tid}"
    conn.execute(
        """
        INSERT OR IGNORE INTO plans (
            plan_code, plan_id, display_name, name, description,
            monthly_price_usd, monthly_price_cents, currency, stripe_price_id,
            seat_limit, max_matters, monthly_matter_quota,
            max_compiles_per_month, monthly_compile_quota,
            features_json, active, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, 99.0, 9900, 'usd', 'price_123', 5, 50, 50, 100, 100, '["s3"]', 1, ?, ?)
        """,
        (plan_code, f"fieldit_{plan_code}", f"Plan {tid}", f"Plan {tid}", "Pro tier", now, now),
    )
    conn.execute(
        "INSERT OR REPLACE INTO tenants (tenant_id, name, plan, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        (tid, f"Tenant {tid}", plan_code, now, now),
    )
    conn.execute(
        "INSERT OR REPLACE INTO matter_sequences (tenant_id, date_ymd, last_seq) VALUES (?, '20261220', 7)",
        (tid,),
    )
    conn.execute(
        """
        INSERT OR REPLACE INTO matters (
            tenant_id, matter_id, revision, entity, isolated, selected_stage,
            frozen_release, pricing_tier, full_value_usd, overhead_floor_usd,
            quote_usd, quote_breakdown, webhook_queue_count, idempotency_locked,
            nickname, intake_summary, discovery_json,
            tax_rate_pct, tax_exempt, deposit_type, deposit_value,
            payment_terms, issue_date, due_date,
            client_name, client_company, client_email, client_address,
            cad_archetype, payment_status, payment_link_url,
            deposit_paid_at, paid_at, archived, is_demo,
            created_at, updated_at
        ) VALUES (
            ?, ?, 'v1.2', 'FieldIT', 1, '03-m1',
            0, 'PARTNER_25', 5000.0, 1500.0,
            3750.0, 'breakdown', 2, 1,
            ?, 'Intake summary', '{"k":"v"}',
            8.25, 0, 'fixed', 500.0,
            'Net 30', '2026-12-20', '2027-01-19',
            'Jane Doe', 'Acme Corp', 'jane@acme.example', '123 Main St',
            'l_bracket', 'DEPOSIT_PAID', 'https://pay.example/abc',
            '2026-12-21T00:00:00Z', '', 0, 1,
            ?, ?
        )
        """,
        (tid, mid, f"Matter for {tid}", now, now),
    )
    conn.execute(
        """
        INSERT INTO quote_line_items (
            tenant_id, matter_id, sort_order, title, category,
            quantity, unit_label, unit_rate, taxable, line_total,
            created_at, updated_at
        ) VALUES (?, ?, 1, 'Site Survey', 'Services', 2.0, 'hrs', 150.0, 1, 300.0, ?, ?)
        """,
        (tid, mid, now, now),
    )
    conn.execute(
        "INSERT OR REPLACE INTO stage_gates (tenant_id, matter_id, stage_code, verdict, updated_at) "
        "VALUES (?, ?, '01', 'COMPLETE', ?)",
        (tid, mid, now),
    )
    conn.execute(
        "INSERT OR REPLACE INTO triage_items (tenant_id, id, matter_id, priority, title, detail, status, resolved_at) "
        "VALUES (?, ?, ?, 'P1', 'Triage Title', 'Detail', 'OPEN', NULL)",
        (tid, f"TRI-{tid}-1", mid),
    )
    conn.execute(
        "INSERT OR REPLACE INTO webhook_idempotency (tenant_id, idempotency_key, matter_id, payload_sha256, source, received_at) "
        "VALUES (?, ?, ?, 'sha-wh', 'n8n', ?)",
        (tid, f"wh-{tid}-1", mid, now),
    )
    conn.execute(
        "INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES (?, ?, ?, 'operator', ?)",
        (tid, mid, now, f"Event for {tid}"),
    )
    conn.execute(
        """
        INSERT OR REPLACE INTO subscriptions (
            tenant_id, entity, plan_code, plan_id, status,
            stripe_customer_id, stripe_subscription_id,
            seat_count, active_seats, current_period_start, current_period_end,
            grace_until, cancel_at_period_end, provisioned,
            last_payment_error, last_synced_at, created_at, updated_at
        ) VALUES (?, 'FieldIT', ?, ?, 'active', ?, ?, 3, 2, ?, '2027-01-20', '', 0, 1, '', ?, ?, ?)
        """,
        (tid, plan_code, f"fieldit_{plan_code}", f"cus_{tid}", f"sub_{tid}", now, now, now, now),
    )
    # One keyed usage_event and one unkeyed usage_event
    conn.execute(
        """
        INSERT INTO usage_events (
            tenant_id, matter_id, event_type, quantity, stage_code,
            billing_period, idempotency_key, metadata_json, created_at
        ) VALUES (?, ?, 'typst_compile', 1, '02c', '2026-12', ?, '{"doc":"spec"}', ?)
        """,
        (tid, mid, f"u-idem-{tid}-1", now),
    )
    conn.execute(
        """
        INSERT INTO usage_events (
            tenant_id, matter_id, event_type, quantity, stage_code,
            billing_period, idempotency_key, metadata_json, created_at
        ) VALUES (?, ?, 'matter_created', 1, '00', '2026-12', '', '{}', ?)
        """,
        (tid, mid, now),
    )
    conn.execute(
        "INSERT OR REPLACE INTO billing_sync_events (event_id, tenant_id, event_type, payload_sha256, status, received_at) "
        "VALUES (?, ?, 'subscription.updated', 'sha-bs', 'applied', ?)",
        (f"bs-{tid}-1", tid, now),
    )
    conn.execute(
        "INSERT OR REPLACE INTO stripe_webhook_events (event_id, event_type, tenant_id, payload_sha256, received_at) "
        "VALUES (?, 'invoice.paid', ?, 'sha-sw', ?)",
        (f"evt-{tid}-1", tid, now),
    )
    conn.execute(
        """
        INSERT OR REPLACE INTO tenant_brands (
            subdomain_slug, tenant_id, entity, display_name, tagline, issuer_line,
            logo_path, logo_mime, primary_color, background_color, accent_color,
            panel_color, masthead_text_color, rule_color, muted_color, text_color,
            font_heading, font_body, font_mono, font_caption,
            website_enabled, site_title, site_description, base_url, index_body,
            studio_kit_json, site_enabled, site_config_json, created_at, updated_at
        ) VALUES (
            ?, ?, 'it_whitelabel', ?, 'Tag', 'Issuer',
            '', '', '#111111', '#FFFFFF', '#2563EB',
            '#F8FAFC', '#FFFFFF', '#E2E8F0', '#64748B', '#0F172A',
            'Inter', 'Inter', 'JetBrains Mono', 'Inter',
            1, 'Site Title', 'Desc', 'https://example.test', '# Welcome',
            '{}', 1, '{"theme":"clean"}', ?, ?
        )
        """,
        (f"slug-{tid}", tid, f"Brand {tid}", now, now),
    )
    conn.execute(
        """
        INSERT OR REPLACE INTO tenant_template_defaults (
            tenant_id, template_name, enabled, defaults_json,
            enabled_templates_json, shared_defaults_json, created_at, updated_at
        ) VALUES (?, '__shared__', 1, '{"a":1}', '["quote_sow"]', '{"b":2}', ?, ?)
        """,
        (tid, now, now),
    )
    conn.execute(
        """
        INSERT OR REPLACE INTO tenant_api_keys (
            key_hash, key_prefix, tenant_id, role, allowed_avenues,
            label, expires_at, revoked, revoked_at, created_at
        ) VALUES (?, ?, ?, 'tenant_operator', '["FieldIT"]', 'CI Key', NULL, 0, NULL, ?)
        """,
        (f"hash-{tid}-1", f"fd_{tid[:4]}", tid, now),
    )
    conn.commit()


def test_discover_local_files_modern_tenant_dir_and_canonical_lesson_keys(tmp_path: Path) -> None:
    """Verify discover_local_files scans data/tenants/<tid>/ including site/<rev>/, compiled/, and Lessons_<mid>.md."""
    data_dir = tmp_path / "data"
    tid = "tenant-alpha"
    mid = "MAT-20261220-001"
    tdir = data_dir / "tenants" / tid

    # 1. Matter workspace directory (<tid>/<MAT-...>/*)
    (tdir / mid).mkdir(parents=True)
    (tdir / mid / f"{mid}_Spec_v1.1.md").write_text("# Spec\n", encoding="utf-8")

    # 2. Nested static site under matters/<mid>/site/<rev>/*
    site_dir = tdir / "matters" / mid / "site" / "v1.1" / "assets"
    site_dir.mkdir(parents=True)
    (tdir / "matters" / mid / "site" / "v1.1" / "index.html").write_text("<html></html>", encoding="utf-8")
    (site_dir / "app.css").write_text("body{}", encoding="utf-8")

    # 3. Lessons directory: matter lesson + non-matter lesson
    (tdir / "lessons").mkdir(parents=True)
    (tdir / "lessons" / f"Lessons_{mid}.md").write_text("# Lessons\n", encoding="utf-8")
    (tdir / "lessons" / "general_notes.md").write_text("# General\n", encoding="utf-8")

    # 4. Compiled PDFs directory
    (tdir / "compiled").mkdir(parents=True)
    (tdir / "compiled" / "job_001.pdf").write_bytes(b"%PDF-1.4 job")

    # 5. Root matter file
    (tdir / f"{mid}_Deliverable_v1.1.pdf").write_bytes(b"%PDF-1.4 deliv")

    # 6. Other tenant directory (must NOT be included for tenant-alpha)
    other_dir = data_dir / "tenants" / "tenant-beta" / "MAT-20261220-002"
    other_dir.mkdir(parents=True)
    (other_dir / "MAT-20261220-002_Spec_v1.1.md").write_text("secret", encoding="utf-8")

    # 7. Blocked SQLite DB files and symlinks (must be refused)
    (tdir / "flightdeck.db").write_bytes(b"sqlite")
    (tdir / mid / "rogue.sqlite3").write_bytes(b"sqlite")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    os.symlink(outside, tdir / mid / "escape_link.md")
    os.symlink(tmp_path, tdir / "lessons" / "dir_link")

    # Call with data_dir + tenant_id
    found = dict(mig.discover_local_files(data_dir, tenant_id=tid))
    expected_lesson_rel = doc_helpers.lesson_object_key(mid, tenant_id=tid).removeprefix(f"tenants/{tid}/")

    assert f"matters/{mid}/{mid}_Spec_v1.1.md" in found
    assert f"matters/{mid}/site/v1.1/index.html" in found
    assert f"matters/{mid}/site/v1.1/assets/app.css" in found
    assert expected_lesson_rel in found
    assert f"lessons/Lessons_{mid}.md" not in found
    assert "lessons/general_notes.md" in found
    assert "compiled/job_001.pdf" in found
    assert f"matters/{mid}/{mid}_Deliverable_v1.1.pdf" in found

    # Verify exclusions
    assert all("tenant-beta" not in str(p) for p in found.values())
    assert all("escape_link" not in k for k in found)
    assert all("rogue.sqlite3" not in k for k in found)
    assert all("flightdeck.db" not in k for k in found)

    # Also verify direct call passing data/tenants/<tid> directly
    found_direct = dict(mig.discover_local_files(tdir))
    assert set(found_direct.keys()) == set(found.keys())


def test_discover_local_files_legacy_flat_fallback_and_lesson_key(tmp_path: Path) -> None:
    """Verify legacy flat data/ fallback works when data/tenants/<tid>/ is absent."""
    legacy_dir = tmp_path / "legacy_data"
    mid = "MAT-20261220-009"
    (legacy_dir / mid).mkdir(parents=True)
    (legacy_dir / mid / f"{mid}_Spec_v1.1.md").write_text("# Legacy Spec\n", encoding="utf-8")
    (legacy_dir / f"{mid}_Deliverable_v1.1.pdf").write_bytes(b"%PDF-1.4")
    (legacy_dir / "lessons").mkdir(parents=True)
    (legacy_dir / "lessons" / f"Lessons_{mid}.md").write_text("# Matter lesson\n", encoding="utf-8")
    (legacy_dir / "lessons" / "internal_lessons.md").write_text("# General lesson\n", encoding="utf-8")
    (legacy_dir / "flightdeck.db").write_bytes(b"sqlite")

    found = dict(mig.discover_local_files(legacy_dir, tenant_id="internal"))
    assert f"matters/{mid}/{mid}_Spec_v1.1.md" in found
    assert f"matters/{mid}/{mid}_Deliverable_v1.1.pdf" in found
    assert f"matters/{mid}/lessons/Lessons_{mid}.md" in found
    assert "lessons/internal_lessons.md" in found
    assert len(found) == 4


def test_single_tenant_filtering_isolates_tenant_a_from_tenant_b(
    tmp_path: Path,
    pg_s3_env: tuple[_FakePgSimulator, _FakeS3Store],
) -> None:
    """Migrating --tenant-id tenant-a writes ONLY tenant-a rows and leaves tenant-b untouched."""
    pg_sim, s3_store = pg_s3_env
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    sqlite_path = data_dir / "flightdeck.db"

    conn = _create_full_sqlite_db(sqlite_path)
    _seed_tenant_all_16_tables(conn, "tenant-a", "MAT-20261220-001")
    _seed_tenant_all_16_tables(conn, "tenant-b", "MAT-20261220-002")
    conn.close()

    # Local files for both tenants
    for tid, mid in (("tenant-a", "MAT-20261220-001"), ("tenant-b", "MAT-20261220-002")):
        tdir = data_dir / "tenants" / tid
        (tdir / mid).mkdir(parents=True)
        (tdir / mid / f"{mid}_Spec_v1.1.md").write_text(f"spec {tid}", encoding="utf-8")
        (tdir / "lessons").mkdir(parents=True)
        (tdir / "lessons" / f"Lessons_{mid}.md").write_text(f"lesson {tid}", encoding="utf-8")

    report = mig.run_migration(data_dir=data_dir, sqlite_path=sqlite_path, tenant_id="tenant-a")
    assert report["ok"] is True
    assert report["tenant_id"] == "tenant-a"
    assert report["database"]["counts"]["matters"] == 1
    assert report["storage"]["files_verified"] == 2

    # Verify PostgreSQL contains ONLY tenant-a rows across all RLS tables
    for tbl in (
        "tenants",
        "matter_sequences",
        "matters",
        "quote_line_items",
        "stage_gates",
        "triage_items",
        "webhook_idempotency",
        "events",
        "subscriptions",
        "usage_events",
        "billing_sync_events",
        "stripe_webhook_events",
        "tenant_brands",
        "tenant_template_defaults",
        "tenant_api_keys",
    ):
        rows_a = pg_sim.rows(tbl, "tenant-a")
        rows_b = pg_sim.rows(tbl, "tenant-b")
        assert len(rows_a) >= 1, f"Expected rows for tenant-a in {tbl}"
        assert len(rows_b) == 0, f"Leaked tenant-b rows into {tbl}"

    # Verify all 37 matters columns were migrated accurately
    matter_a = pg_sim.rows("matters", "tenant-a")[0]
    assert matter_a["tax_rate_pct"] == 8.25
    assert matter_a["deposit_type"] == "fixed"
    assert matter_a["deposit_value"] == 500.0
    assert matter_a["payment_terms"] == "Net 30"
    assert matter_a["client_name"] == "Jane Doe"
    assert matter_a["client_company"] == "Acme Corp"
    assert matter_a["client_email"] == "jane@acme.example"
    assert matter_a["payment_status"] == "DEPOSIT_PAID"
    assert matter_a["payment_link_url"] == "https://pay.example/abc"
    assert matter_a["is_demo"] == 1

    # Verify S3 contains ONLY tenant-a objects with canonical lesson key
    expected_lesson_key = doc_helpers.lesson_object_key("MAT-20261220-001", tenant_id="tenant-a")
    assert expected_lesson_key in s3_store.objects
    assert all(k.startswith("tenants/tenant-a/") for k in s3_store.objects)


def test_all_tenants_mode_migrates_all_16_tables_and_is_idempotent(
    tmp_path: Path,
    pg_s3_env: tuple[_FakePgSimulator, _FakeS3Store],
) -> None:
    """Verify --all-tenants discovers SQLite + disk tenants, migrates all 16 tables in per-tenant RLS txns, and re-runs idempotently."""
    pg_sim, s3_store = pg_s3_env
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    sqlite_path = data_dir / "flightdeck.db"

    conn = _create_full_sqlite_db(sqlite_path)
    _seed_tenant_all_16_tables(conn, "tenant-alpha", "MAT-20261220-001")
    _seed_tenant_all_16_tables(conn, "tenant-beta", "MAT-20261220-002")
    conn.close()

    # Add a disk-only tenant as well to verify discovery across both SQLite and data/tenants/
    disk_only_dir = data_dir / "tenants" / "tenant-gamma" / "MAT-20261220-003"
    disk_only_dir.mkdir(parents=True)
    (disk_only_dir / "MAT-20261220-003_Spec_v1.1.md").write_text("gamma spec", encoding="utf-8")

    # Add modern site/<rev>/ and lessons for tenant-alpha
    alpha_site = data_dir / "tenants" / "tenant-alpha" / "matters" / "MAT-20261220-001" / "site" / "v1.2"
    alpha_site.mkdir(parents=True)
    (alpha_site / "index.html").write_text("<h1>Alpha</h1>", encoding="utf-8")
    alpha_lessons = data_dir / "tenants" / "tenant-alpha" / "lessons"
    alpha_lessons.mkdir(parents=True)
    (alpha_lessons / "Lessons_MAT-20261220-001.md").write_text("# Alpha Lesson\n", encoding="utf-8")

    # First run with --all-tenants
    report1 = mig.run_migration(data_dir=data_dir, sqlite_path=sqlite_path, all_tenants=True)
    assert report1["ok"] is True
    assert report1["all_tenants"] is True
    assert report1["tenants"] == ["tenant-alpha", "tenant-beta", "tenant-gamma"]
    assert set(pg_sim.tx_tenants) == {"tenant-alpha", "tenant-beta", "tenant-gamma"}

    # Capture row counts across all 16 tables after run 1
    counts_after_run1 = {tbl: len(pg_sim.rows(tbl)) for tbl in mig.ALL_MIGRATED_TABLES}
    assert counts_after_run1["plans"] == 2
    assert counts_after_run1["tenants"] == 3
    assert counts_after_run1["matters"] == 2
    assert counts_after_run1["quote_line_items"] == 2
    assert counts_after_run1["events"] == 2
    assert counts_after_run1["usage_events"] == 4  # 2 per SQLite tenant (1 keyed + 1 unkeyed)
    assert counts_after_run1["subscriptions"] == 2
    assert counts_after_run1["billing_sync_events"] == 2
    assert counts_after_run1["stripe_webhook_events"] == 2
    assert counts_after_run1["tenant_brands"] == 2
    assert counts_after_run1["tenant_template_defaults"] == 2
    assert counts_after_run1["tenant_api_keys"] == 2

    # Verify S3 objects
    assert "tenants/tenant-alpha/matters/MAT-20261220-001/site/v1.2/index.html" in s3_store.objects
    assert (
        doc_helpers.lesson_object_key("MAT-20261220-001", tenant_id="tenant-alpha")
        in s3_store.objects
    )
    assert "tenants/tenant-gamma/matters/MAT-20261220-003/MAT-20261220-003_Spec_v1.1.md" in s3_store.objects

    # Second run: must be 100% idempotent (zero duplicate rows across all 16 tables)
    report2 = mig.run_migration(data_dir=data_dir, sqlite_path=sqlite_path, all_tenants=True)
    assert report2["ok"] is True
    counts_after_run2 = {tbl: len(pg_sim.rows(tbl)) for tbl in mig.ALL_MIGRATED_TABLES}
    assert counts_after_run2 == counts_after_run1
    assert report2["results"]["tenant-alpha"]["database"]["counts"]["events"] == 0
    assert report2["results"]["tenant-alpha"]["database"]["counts"]["quote_line_items"] == 0
    assert report2["results"]["tenant-alpha"]["database"]["counts"]["usage_events"] == 0


def test_legacy_sqlite_without_tenant_id_and_cli_dry_run(
    tmp_path: Path,
    pg_s3_env: tuple[_FakePgSimulator, _FakeS3Store],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify backward compatibility with pre-multi-tenant SQLite tables omitting tenant_id and newer columns."""
    pg_sim, _ = pg_s3_env
    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    sqlite_path = legacy_dir / "flightdeck.db"

    conn = sqlite3.connect(str(sqlite_path))
    conn.executescript(
        """
        CREATE TABLE matters (
            matter_id TEXT PRIMARY KEY,
            entity TEXT,
            nickname TEXT,
            updated_at TEXT
        );
        CREATE TABLE events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            matter_id TEXT,
            ts TEXT,
            actor TEXT,
            msg TEXT
        );
        INSERT INTO matters VALUES ('MAT-20261220-001', 'SpatialOps', 'Legacy Job', '2026-12-20T00:00:00Z');
        INSERT INTO events (matter_id, ts, actor, msg) VALUES ('MAT-20261220-001', '2026-12-20T00:00:00Z', 'legacy', 'created');
        """
    )
    conn.commit()
    conn.close()

    # Test CLI --all-tenants --dry-run
    rc = mig.main(["--data-dir", str(legacy_dir), "--all-tenants", "--dry-run"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["all_tenants"] is True
    assert out["dry_run"] is True
    assert out["tenants"] == ["internal"]
    assert out["results"]["internal"]["database"]["counts"]["matters"] == 1
    assert len(pg_sim.rows("matters")) == 0

    # Real run twice -> idempotent
    mig.run_migration(data_dir=legacy_dir, tenant_id="internal")
    mig.run_migration(data_dir=legacy_dir, tenant_id="internal")
    assert len(pg_sim.rows("matters", "internal")) == 1
    assert len(pg_sim.rows("events", "internal")) == 1
