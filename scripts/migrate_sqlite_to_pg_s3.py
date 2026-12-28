#!/usr/bin/env python3
"""Migration tool: SQLite WAL (data/flightdeck.db) + local disk (data/) -> PostgreSQL (RLS) + S3/MinIO.

Supports both modern tenant-partitioned storage (data/tenants/<tid>/) and legacy
flat data/ layouts, filters multi-tenant SQLite tables by tenant_id, migrates all
16 PostgreSQL tables in foreign-key order under Row Level Security, aligns lesson
files to canonical doc_helpers.lesson_object_key() S3 keys, deduplicates non-PK
tables on re-runs, and provides --all-tenants for full multi-tenant fleet migrations.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
for _p in (str(REPO_ROOT), str(BACKEND_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from backend import db, doc_helpers  # noqa: E402

MATTER_DIR_RE = re.compile(r"^MAT-\d{8}-\d{3,}$")
ROOT_MATTER_FILE_RE = re.compile(r"^(MAT-\d{8}-\d{3,})_.+$")
LESSON_MATTER_FILE_RE = re.compile(r"^Lessons_(MAT-\d{8}-\d{3,})\.md$")
BLOCKED_FILENAMES = {
    "flightdeck.db",
    "flightdeck.db-wal",
    "flightdeck.db-shm",
    "flightdeck.db-journal",
}

ALL_MIGRATED_TABLES: tuple[str, ...] = (
    "plans",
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
)

TENANT_SCOPED_SQLITE_TABLES: tuple[str, ...] = (
    "tenants",
    "matter_sequences",
    "tenant_sequences",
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
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _guess_content_type(filename: str) -> str:
    lower = filename.lower()
    if lower.endswith(".pdf"):
        return "application/pdf"
    if lower.endswith(".json"):
        return "application/json; charset=utf-8"
    if lower.endswith(".md"):
        return "text/markdown; charset=utf-8"
    if lower.endswith(".html") or lower.endswith(".htm"):
        return "text/html; charset=utf-8"
    if lower.endswith(".css"):
        return "text/css; charset=utf-8"
    if lower.endswith(".js"):
        return "application/javascript; charset=utf-8"
    if lower.endswith(".xml"):
        return "application/xml; charset=utf-8"
    if lower.endswith(".typ"):
        return "text/plain; charset=utf-8"
    if lower.endswith(".scad"):
        return "text/plain; charset=utf-8"
    if lower.endswith(".stl"):
        return "application/octet-stream"
    if lower.endswith(".png"):
        return "image/png"
    if lower.endswith(".svg"):
        return "image/svg+xml"
    if lower.endswith(".zip"):
        return "application/zip"
    if lower.endswith(".csv"):
        return "text/csv; charset=utf-8"
    return "application/octet-stream"


def _is_blocked_file(filename: str) -> bool:
    return filename in BLOCKED_FILENAMES or doc_helpers.is_blocked_db_file(filename)


def _is_safe_contained_path(path: Path, root: Path) -> bool:
    """Return True iff path has no symlink segments under root and resolves within root."""
    root_resolved = root.resolve()
    try:
        rel_parts = path.relative_to(root).parts
    except ValueError:
        try:
            rel_parts = path.relative_to(root_resolved).parts
            cur = root_resolved
        except ValueError:
            return False
    else:
        cur = root
    if cur.is_symlink():
        return False
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            return False
    try:
        resolved = path.resolve()
    except OSError:
        return False
    return resolved != root_resolved and resolved.is_relative_to(root_resolved)


def _lesson_rel_key(filename: str, rel_posix: str, tenant_id: str) -> str:
    """Resolve matter lesson files via doc_helpers.lesson_object_key(), keeping other lessons under lessons/."""
    m = LESSON_MATTER_FILE_RE.match(filename)
    if m:
        mid = m.group(1)
        try:
            full_key = doc_helpers.lesson_object_key(mid, tenant_id=tenant_id)
            prefix = f"tenants/{tenant_id}/"
            if full_key.startswith(prefix):
                return full_key[len(prefix) :]
        except ValueError:
            pass
        return f"matters/{mid}/lessons/{filename}"
    return f"lessons/{rel_posix}"


def _sqlite_table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    return row is not None


def _sqlite_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return [str(r[1]) for r in rows]


def _fetch_sqlite_rows(
    conn: sqlite3.Connection,
    table: str,
    tenant_id: str | None = None,
    *,
    order_by: str = "",
    tenant_scoped: bool = True,
) -> list[dict[str, Any]]:
    """Fetch rows from a SQLite table, filtering by tenant_id when present."""
    if not _sqlite_table_exists(conn, table):
        return []
    cols = _sqlite_columns(conn, table)
    order_clause = f" ORDER BY {order_by}" if order_by else ""
    if tenant_scoped and tenant_id is not None and "tenant_id" in cols:
        if table == "tenant_brands" and "subdomain_slug" in cols:
            sql = (
                f"SELECT * FROM {table} "
                f"WHERE tenant_id = ? OR (tenant_id = '' AND subdomain_slug = ?)"
                f"{order_clause}"
            )
            return [dict(r) for r in conn.execute(sql, (tenant_id, tenant_id)).fetchall()]
        sql = f"SELECT * FROM {table} WHERE tenant_id = ?{order_clause}"
        return [dict(r) for r in conn.execute(sql, (tenant_id,)).fetchall()]
    sql = f"SELECT * FROM {table}{order_clause}"
    return [dict(r) for r in conn.execute(sql).fetchall()]


def _is_valid_tenant_id(value: Any) -> bool:
    try:
        db.validate_tenant_id(value)
        return True
    except ValueError:
        return False


def discover_tenants(
    sqlite_path: Path | None = None,
    data_dir: Path | None = None,
) -> list[str]:
    """Discover all distinct valid tenant_ids across SQLite tables and data/tenants/."""
    discovered: set[str] = set()

    if sqlite_path is not None and sqlite_path.is_file():
        src = sqlite3.connect(str(sqlite_path))
        try:
            for table in TENANT_SCOPED_SQLITE_TABLES:
                if not _sqlite_table_exists(src, table):
                    continue
                cols = _sqlite_columns(src, table)
                if "tenant_id" in cols:
                    rows = src.execute(
                        f"SELECT DISTINCT tenant_id FROM {table} "
                        "WHERE tenant_id IS NOT NULL AND TRIM(tenant_id) <> ''"
                    ).fetchall()
                    for row in rows:
                        cand = str(row[0] or "").strip()
                        if _is_valid_tenant_id(cand):
                            discovered.add(cand)
                if table == "tenant_brands" and "subdomain_slug" in cols:
                    where_blank = (
                        "WHERE (tenant_id IS NULL OR TRIM(tenant_id) = '') "
                        if "tenant_id" in cols
                        else ""
                    )
                    rows = src.execute(
                        f"SELECT DISTINCT subdomain_slug FROM tenant_brands {where_blank}"
                    ).fetchall()
                    for row in rows:
                        cand = str(row[0] or "").strip()
                        if _is_valid_tenant_id(cand):
                            discovered.add(cand)
        finally:
            src.close()

    if data_dir is not None and data_dir.is_dir():
        tenants_root = data_dir / "tenants"
        if (
            tenants_root.exists()
            and tenants_root.is_dir()
            and not tenants_root.is_symlink()
            and _is_safe_contained_path(tenants_root, data_dir)
        ):
            for entry in sorted(tenants_root.iterdir(), key=lambda p: p.name):
                if entry.name.startswith(".") or entry.is_symlink() or not entry.is_dir():
                    continue
                if not _is_safe_contained_path(entry, data_dir):
                    continue
                if _is_valid_tenant_id(entry.name):
                    discovered.add(entry.name)

    if not discovered:
        discovered.add(db.DEFAULT_TENANT_ID)

    return sorted(discovered)


def _str_val(row: dict[str, Any], key: str, default: str = "") -> str:
    val = row.get(key)
    return default if val is None else str(val)


def _int_val(row: dict[str, Any], key: str, default: int = 0) -> int:
    val = row.get(key)
    return default if val is None else int(val)


def _float_val(row: dict[str, Any], key: str, default: float = 0.0) -> float:
    val = row.get(key)
    return default if val is None else float(val)


def migrate_sqlite_to_postgres(
    sqlite_path: Path,
    tenant_id: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Import rows for tenant_id from SQLite flightdeck.db into PostgreSQL under RLS."""
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"SQLite database not found: {sqlite_path}")
    if not db.is_postgres_enabled():
        raise RuntimeError("DATABASE_URL must be set to a postgresql:// DSN before migrating.")

    tid = db.validate_tenant_id(tenant_id)
    counts: dict[str, int] = {tbl: 0 for tbl in ALL_MIGRATED_TABLES}
    migrated_matter_ids: list[str] = []

    src = sqlite3.connect(str(sqlite_path))
    src.row_factory = sqlite3.Row
    try:
        plans_rows = _fetch_sqlite_rows(src, "plans", tenant_scoped=False)
        tenants_rows = _fetch_sqlite_rows(src, "tenants", tid)
        matter_seq_rows = _fetch_sqlite_rows(src, "matter_sequences", tid)
        tenant_seq_rows = _fetch_sqlite_rows(src, "tenant_sequences", tid)
        matters_rows = _fetch_sqlite_rows(src, "matters", tid)
        quote_items_rows = _fetch_sqlite_rows(src, "quote_line_items", tid, order_by="id ASC")
        gates_rows = _fetch_sqlite_rows(src, "stage_gates", tid)
        triage_rows = _fetch_sqlite_rows(src, "triage_items", tid)
        idem_rows = _fetch_sqlite_rows(src, "webhook_idempotency", tid)
        events_rows = _fetch_sqlite_rows(src, "events", tid, order_by="id ASC")
        subscriptions_rows = _fetch_sqlite_rows(src, "subscriptions", tid)
        usage_events_rows = _fetch_sqlite_rows(src, "usage_events", tid, order_by="id ASC")
        billing_sync_rows = _fetch_sqlite_rows(src, "billing_sync_events", tid)
        stripe_webhook_rows = _fetch_sqlite_rows(src, "stripe_webhook_events", tid)
        tenant_brands_rows = _fetch_sqlite_rows(src, "tenant_brands", tid)
        template_defaults_rows = _fetch_sqlite_rows(src, "tenant_template_defaults", tid)
        api_keys_rows = _fetch_sqlite_rows(src, "tenant_api_keys", tid, order_by="id ASC")
    finally:
        src.close()

    seq_max: dict[str, int] = {}
    for r in (*matter_seq_rows, *tenant_seq_rows):
        ymd = str(r.get("date_ymd") or "").strip()
        if ymd:
            seq_num = _int_val(r, "last_seq", 0)
            if seq_num > seq_max.get(ymd, 0):
                seq_max[ymd] = seq_num
    for r in matters_rows:
        mid = str(r.get("matter_id") or "").strip()
        m = re.match(r"^MAT-(\d{8})-(\d+)$", mid)
        if m:
            ymd, seq_num = m.group(1), int(m.group(2))
            if seq_num > seq_max.get(ymd, 0):
                seq_max[ymd] = seq_num

    if dry_run:
        return {
            "dry_run": True,
            "tenant_id": tid,
            "counts": {
                "plans": len(plans_rows),
                "tenants": len(tenants_rows) or 1,
                "matter_sequences": len(seq_max),
                "matters": len(matters_rows),
                "quote_line_items": len(quote_items_rows),
                "stage_gates": len(gates_rows),
                "triage_items": len(triage_rows),
                "webhook_idempotency": len(idem_rows),
                "events": len(events_rows),
                "subscriptions": len(subscriptions_rows),
                "usage_events": len(usage_events_rows),
                "billing_sync_events": len(billing_sync_rows),
                "stripe_webhook_events": len(stripe_webhook_rows),
                "tenant_brands": len(tenant_brands_rows),
                "tenant_template_defaults": len(template_defaults_rows),
                "tenant_api_keys": len(api_keys_rows),
            },
            "matter_ids": [str(r.get("matter_id", "")) for r in matters_rows if r.get("matter_id")],
        }

    db.init_db()
    now = db.utc_now()
    with db.tenant_scope(tid):
        tenant_row = tenants_rows[0] if tenants_rows else None
        tenant_name = (
            _str_val(tenant_row, "name", "")
            if tenant_row is not None
            else ("Internal Operations" if tid == "internal" else tid)
        )
        tenant_plan = (
            _str_val(tenant_row, "plan", "internal" if tid == "internal" else "saas")
            if tenant_row is not None
            else ("internal" if tid == "internal" else "saas")
        )
        db.ensure_tenant(tid, name=tenant_name or tid, plan=tenant_plan or "saas")

        with db.pg_transaction(tid) as conn, conn.cursor() as cur:
            # 1. plans (global table, referenced by subscriptions.plan_code)
            for r in plans_rows:
                plan_code = str(r.get("plan_code") or "").strip()
                if not plan_code:
                    continue
                cur.execute(
                    """
                    INSERT INTO plans (
                        plan_code, plan_id, display_name, name, description,
                        monthly_price_usd, monthly_price_cents, currency, stripe_price_id,
                        seat_limit, max_matters, monthly_matter_quota,
                        max_compiles_per_month, monthly_compile_quota,
                        features_json, active, created_at, updated_at
                    ) VALUES (
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s,
                        %s, %s,
                        %s, %s, %s, %s
                    )
                    ON CONFLICT (plan_code) DO UPDATE SET
                        plan_id = EXCLUDED.plan_id,
                        display_name = EXCLUDED.display_name,
                        name = EXCLUDED.name,
                        description = EXCLUDED.description,
                        monthly_price_usd = EXCLUDED.monthly_price_usd,
                        monthly_price_cents = EXCLUDED.monthly_price_cents,
                        currency = EXCLUDED.currency,
                        stripe_price_id = EXCLUDED.stripe_price_id,
                        seat_limit = EXCLUDED.seat_limit,
                        max_matters = EXCLUDED.max_matters,
                        monthly_matter_quota = EXCLUDED.monthly_matter_quota,
                        max_compiles_per_month = EXCLUDED.max_compiles_per_month,
                        monthly_compile_quota = EXCLUDED.monthly_compile_quota,
                        features_json = EXCLUDED.features_json,
                        active = EXCLUDED.active,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        plan_code,
                        _str_val(r, "plan_id", ""),
                        _str_val(r, "display_name", ""),
                        _str_val(r, "name", ""),
                        _str_val(r, "description", ""),
                        _float_val(r, "monthly_price_usd", 0.0),
                        _int_val(r, "monthly_price_cents", 0),
                        _str_val(r, "currency", "usd") or "usd",
                        _str_val(r, "stripe_price_id", ""),
                        _int_val(r, "seat_limit", 1),
                        _int_val(r, "max_matters", 10),
                        _int_val(r, "monthly_matter_quota", 10),
                        _int_val(r, "max_compiles_per_month", 30),
                        _int_val(r, "monthly_compile_quota", 30),
                        _str_val(r, "features_json", "[]") or "[]",
                        _int_val(r, "active", 1),
                        _str_val(r, "created_at", ""),
                        _str_val(r, "updated_at", now) or now,
                    ),
                )
                counts["plans"] += 1

            # 2. tenants (upsert metadata from SQLite if present, preserving created_at/updated_at)
            t_created = (
                _str_val(tenant_row, "created_at", now) or now
                if tenant_row is not None
                else now
            )
            t_updated = (
                _str_val(tenant_row, "updated_at", t_created) or t_created
                if tenant_row is not None
                else now
            )
            cur.execute(
                """
                INSERT INTO tenants (tenant_id, name, plan, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id) DO UPDATE SET
                    name = EXCLUDED.name,
                    plan = EXCLUDED.plan,
                    updated_at = EXCLUDED.updated_at
                """,
                (tid, tenant_name or tid, tenant_plan or "saas", t_created, t_updated),
            )
            counts["tenants"] = 1

            # 3. matter_sequences (FK -> tenants)
            for ymd, max_seq in sorted(seq_max.items()):
                cur.execute(
                    """
                    INSERT INTO matter_sequences (tenant_id, date_ymd, last_seq)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (tenant_id, date_ymd) DO UPDATE SET
                        last_seq = GREATEST(matter_sequences.last_seq, EXCLUDED.last_seq)
                    """,
                    (tid, ymd, max_seq),
                )
                counts["matter_sequences"] += 1

            # 4. matters (FK -> tenants; all 37 columns from backend/db.py)
            for r in matters_rows:
                mid = str(r.get("matter_id") or "").strip()
                if not mid:
                    continue
                migrated_matter_ids.append(mid)
                m_updated = _str_val(r, "updated_at", now) or now
                m_created = _str_val(r, "created_at", m_updated) or m_updated
                cur.execute(
                    """
                    INSERT INTO matters (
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
                        %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s
                    )
                    ON CONFLICT (tenant_id, matter_id) DO UPDATE SET
                        revision = EXCLUDED.revision,
                        entity = EXCLUDED.entity,
                        isolated = EXCLUDED.isolated,
                        selected_stage = EXCLUDED.selected_stage,
                        frozen_release = EXCLUDED.frozen_release,
                        pricing_tier = EXCLUDED.pricing_tier,
                        full_value_usd = EXCLUDED.full_value_usd,
                        overhead_floor_usd = EXCLUDED.overhead_floor_usd,
                        quote_usd = EXCLUDED.quote_usd,
                        quote_breakdown = EXCLUDED.quote_breakdown,
                        webhook_queue_count = EXCLUDED.webhook_queue_count,
                        idempotency_locked = EXCLUDED.idempotency_locked,
                        nickname = EXCLUDED.nickname,
                        intake_summary = EXCLUDED.intake_summary,
                        discovery_json = EXCLUDED.discovery_json,
                        tax_rate_pct = EXCLUDED.tax_rate_pct,
                        tax_exempt = EXCLUDED.tax_exempt,
                        deposit_type = EXCLUDED.deposit_type,
                        deposit_value = EXCLUDED.deposit_value,
                        payment_terms = EXCLUDED.payment_terms,
                        issue_date = EXCLUDED.issue_date,
                        due_date = EXCLUDED.due_date,
                        client_name = EXCLUDED.client_name,
                        client_company = EXCLUDED.client_company,
                        client_email = EXCLUDED.client_email,
                        client_address = EXCLUDED.client_address,
                        cad_archetype = EXCLUDED.cad_archetype,
                        payment_status = EXCLUDED.payment_status,
                        payment_link_url = EXCLUDED.payment_link_url,
                        deposit_paid_at = EXCLUDED.deposit_paid_at,
                        paid_at = EXCLUDED.paid_at,
                        archived = EXCLUDED.archived,
                        is_demo = EXCLUDED.is_demo,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        tid,
                        mid,
                        _str_val(r, "revision", "v1.1") or "v1.1",
                        _str_val(r, "entity", "SpatialOps") or "SpatialOps",
                        _int_val(r, "isolated", 1),
                        _str_val(r, "selected_stage", "03-m1") or "03-m1",
                        _int_val(r, "frozen_release", 0),
                        _str_val(r, "pricing_tier", "PARTNER_25") or "PARTNER_25",
                        _float_val(r, "full_value_usd", 4800.0),
                        _float_val(r, "overhead_floor_usd", 1420.0),
                        _float_val(r, "quote_usd", 3600.0),
                        _str_val(r, "quote_breakdown", ""),
                        _int_val(r, "webhook_queue_count", 4),
                        _int_val(r, "idempotency_locked", 1),
                        _str_val(r, "nickname", ""),
                        _str_val(r, "intake_summary", ""),
                        _str_val(r, "discovery_json", ""),
                        _float_val(r, "tax_rate_pct", 0.0),
                        _int_val(r, "tax_exempt", 0),
                        _str_val(r, "deposit_type", "percent") or "percent",
                        _float_val(r, "deposit_value", 0.0),
                        _str_val(r, "payment_terms", "Net 15") or "Net 15",
                        _str_val(r, "issue_date", ""),
                        _str_val(r, "due_date", ""),
                        _str_val(r, "client_name", ""),
                        _str_val(r, "client_company", ""),
                        _str_val(r, "client_email", ""),
                        _str_val(r, "client_address", ""),
                        _str_val(r, "cad_archetype", ""),
                        _str_val(r, "payment_status", "UNPAID") or "UNPAID",
                        _str_val(r, "payment_link_url", ""),
                        _str_val(r, "deposit_paid_at", ""),
                        _str_val(r, "paid_at", ""),
                        _int_val(r, "archived", 0),
                        _int_val(r, "is_demo", 0),
                        m_created,
                        m_updated,
                    ),
                )
                counts["matters"] += 1

            # 5. quote_line_items (FK -> matters; deduplicated by natural composite key)
            for r in quote_items_rows:
                mid = str(r.get("matter_id") or "").strip()
                title = _str_val(r, "title", "")
                if not mid or not title:
                    continue
                sort_order = _int_val(r, "sort_order", 0)
                category = _str_val(r, "category", "Services") or "Services"
                quantity = _float_val(r, "quantity", 1.0)
                unit_label = _str_val(r, "unit_label", "hrs") or "hrs"
                unit_rate = _float_val(r, "unit_rate", 0.0)
                taxable = _int_val(r, "taxable", 1)
                line_total = _float_val(r, "line_total", 0.0)
                q_updated = _str_val(r, "updated_at", now) or now
                q_created = _str_val(r, "created_at", q_updated) or q_updated

                cur.execute(
                    """
                    SELECT id FROM quote_line_items
                    WHERE tenant_id = %s
                      AND matter_id = %s
                      AND sort_order = %s
                      AND title = %s
                      AND category = %s
                      AND created_at = %s
                    LIMIT 1
                    """,
                    (tid, mid, sort_order, title, category, q_created),
                )
                existing_q = cur.fetchone()
                if existing_q is not None:
                    existing_id = (
                        existing_q["id"]
                        if isinstance(existing_q, dict)
                        else existing_q[0]
                    )
                    cur.execute(
                        """
                        UPDATE quote_line_items
                        SET quantity = %s,
                            unit_label = %s,
                            unit_rate = %s,
                            taxable = %s,
                            line_total = %s,
                            updated_at = %s
                        WHERE id = %s
                        """,
                        (
                            quantity,
                            unit_label,
                            unit_rate,
                            taxable,
                            line_total,
                            q_updated,
                            existing_id,
                        ),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO quote_line_items (
                            tenant_id, matter_id, sort_order, title, category,
                            quantity, unit_label, unit_rate, taxable, line_total,
                            created_at, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            tid,
                            mid,
                            sort_order,
                            title,
                            category,
                            quantity,
                            unit_label,
                            unit_rate,
                            taxable,
                            line_total,
                            q_created,
                            q_updated,
                        ),
                    )
                    counts["quote_line_items"] += 1

            # 6. stage_gates (FK -> matters)
            for r in gates_rows:
                mid = str(r.get("matter_id") or "").strip()
                stage_code = str(r.get("stage_code") or "").strip()
                if not mid or not stage_code:
                    continue
                cur.execute(
                    """
                    INSERT INTO stage_gates (tenant_id, matter_id, stage_code, verdict, updated_at)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (tenant_id, matter_id, stage_code) DO UPDATE SET
                        verdict = EXCLUDED.verdict,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        tid,
                        mid,
                        stage_code,
                        _str_val(r, "verdict", "PENDING") or "PENDING",
                        _str_val(r, "updated_at", now) or now,
                    ),
                )
                counts["stage_gates"] += 1

            # 7. triage_items (FK -> matters)
            for r in triage_rows:
                triage_id = str(r.get("id") or "").strip()
                mid = str(r.get("matter_id") or "").strip()
                if not triage_id or not mid:
                    continue
                cur.execute(
                    """
                    INSERT INTO triage_items (
                        tenant_id, id, matter_id, priority, title, detail, status, resolved_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (tenant_id, id) DO UPDATE SET
                        priority = EXCLUDED.priority,
                        title = EXCLUDED.title,
                        detail = EXCLUDED.detail,
                        status = EXCLUDED.status,
                        resolved_at = EXCLUDED.resolved_at
                    """,
                    (
                        tid,
                        triage_id,
                        mid,
                        _str_val(r, "priority", "P2") or "P2",
                        _str_val(r, "title", ""),
                        _str_val(r, "detail", ""),
                        _str_val(r, "status", "OPEN") or "OPEN",
                        r.get("resolved_at"),
                    ),
                )
                counts["triage_items"] += 1

            # 8. webhook_idempotency (FK -> matters)
            for r in idem_rows:
                idem_key = str(r.get("idempotency_key") or "").strip()
                mid = str(r.get("matter_id") or "").strip()
                if not idem_key or not mid:
                    continue
                cur.execute(
                    """
                    INSERT INTO webhook_idempotency (
                        tenant_id, idempotency_key, matter_id, payload_sha256, source, received_at
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (tenant_id, idempotency_key) DO UPDATE SET
                        matter_id = EXCLUDED.matter_id,
                        payload_sha256 = EXCLUDED.payload_sha256,
                        source = EXCLUDED.source,
                        received_at = EXCLUDED.received_at
                    """,
                    (
                        tid,
                        idem_key,
                        mid,
                        _str_val(r, "payload_sha256", ""),
                        _str_val(r, "source", "n8n") or "n8n",
                        _str_val(r, "received_at", now) or now,
                    ),
                )
                counts["webhook_idempotency"] += 1

            # 9. events (FK -> matters; deduplicated by natural composite key)
            for r in events_rows:
                mid = str(r.get("matter_id") or "").strip()
                if not mid:
                    continue
                ev_ts = _str_val(r, "ts", now) or now
                ev_actor = _str_val(r, "actor", "migration") or "migration"
                ev_msg = _str_val(r, "msg", "")
                cur.execute(
                    """
                    INSERT INTO events (tenant_id, matter_id, ts, actor, msg)
                    SELECT %s, %s, %s, %s, %s
                    WHERE NOT EXISTS (
                        SELECT 1 FROM events
                        WHERE tenant_id = %s
                          AND matter_id = %s
                          AND ts = %s
                          AND actor = %s
                          AND msg = %s
                    )
                    """,
                    (
                        tid,
                        mid,
                        ev_ts,
                        ev_actor,
                        ev_msg,
                        tid,
                        mid,
                        ev_ts,
                        ev_actor,
                        ev_msg,
                    ),
                )
                if cur.rowcount and cur.rowcount > 0:
                    counts["events"] += cur.rowcount

            # 10. subscriptions (FK -> plans)
            for r in subscriptions_rows:
                sub_updated = _str_val(r, "updated_at", now) or now
                cur.execute(
                    """
                    INSERT INTO subscriptions (
                        tenant_id, entity, plan_code, plan_id, status,
                        stripe_customer_id, stripe_subscription_id,
                        seat_count, active_seats,
                        current_period_start, current_period_end, grace_until,
                        cancel_at_period_end, provisioned, last_payment_error,
                        last_synced_at, created_at, updated_at
                    ) VALUES (
                        %s, %s, %s, %s, %s,
                        %s, %s,
                        %s, %s,
                        %s, %s, %s,
                        %s, %s, %s,
                        %s, %s, %s
                    )
                    ON CONFLICT (tenant_id) DO UPDATE SET
                        entity = EXCLUDED.entity,
                        plan_code = EXCLUDED.plan_code,
                        plan_id = EXCLUDED.plan_id,
                        status = EXCLUDED.status,
                        stripe_customer_id = EXCLUDED.stripe_customer_id,
                        stripe_subscription_id = EXCLUDED.stripe_subscription_id,
                        seat_count = EXCLUDED.seat_count,
                        active_seats = EXCLUDED.active_seats,
                        current_period_start = EXCLUDED.current_period_start,
                        current_period_end = EXCLUDED.current_period_end,
                        grace_until = EXCLUDED.grace_until,
                        cancel_at_period_end = EXCLUDED.cancel_at_period_end,
                        provisioned = EXCLUDED.provisioned,
                        last_payment_error = EXCLUDED.last_payment_error,
                        last_synced_at = EXCLUDED.last_synced_at,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        tid,
                        _str_val(r, "entity", "FieldIT") or "FieldIT",
                        _str_val(r, "plan_code", "starter") or "starter",
                        _str_val(r, "plan_id", "fieldit_starter") or "fieldit_starter",
                        _str_val(r, "status", "inactive") or "inactive",
                        _str_val(r, "stripe_customer_id", ""),
                        _str_val(r, "stripe_subscription_id", ""),
                        _int_val(r, "seat_count", 1),
                        _int_val(r, "active_seats", 1),
                        r.get("current_period_start"),
                        _str_val(r, "current_period_end", ""),
                        _str_val(r, "grace_until", ""),
                        _int_val(r, "cancel_at_period_end", 0),
                        _int_val(r, "provisioned", 0),
                        _str_val(r, "last_payment_error", ""),
                        _str_val(r, "last_synced_at", ""),
                        _str_val(r, "created_at", ""),
                        sub_updated,
                    ),
                )
                counts["subscriptions"] += 1

            # 11. usage_events (deduplicated by idempotency_key or natural composite key)
            for r in usage_events_rows:
                ev_type = str(r.get("event_type") or "").strip()
                if not ev_type:
                    continue
                u_matter_id = _str_val(r, "matter_id", "")
                u_qty = _int_val(r, "quantity", 1)
                u_stage = _str_val(r, "stage_code", "")
                u_period = _str_val(r, "billing_period", "")
                u_idem = _str_val(r, "idempotency_key", "")
                u_meta = _str_val(r, "metadata_json", "{}") or "{}"
                u_created = _str_val(r, "created_at", now) or now

                if u_idem:
                    cur.execute(
                        """
                        INSERT INTO usage_events (
                            tenant_id, matter_id, event_type, quantity, stage_code,
                            billing_period, idempotency_key, metadata_json, created_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (tenant_id, idempotency_key) WHERE idempotency_key <> ''
                        DO NOTHING
                        """,
                        (
                            tid,
                            u_matter_id,
                            ev_type,
                            u_qty,
                            u_stage,
                            u_period,
                            u_idem,
                            u_meta,
                            u_created,
                        ),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO usage_events (
                            tenant_id, matter_id, event_type, quantity, stage_code,
                            billing_period, idempotency_key, metadata_json, created_at
                        )
                        SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s
                        WHERE NOT EXISTS (
                            SELECT 1 FROM usage_events
                            WHERE tenant_id = %s
                              AND matter_id = %s
                              AND event_type = %s
                              AND quantity = %s
                              AND stage_code = %s
                              AND billing_period = %s
                              AND idempotency_key = ''
                              AND metadata_json = %s
                              AND created_at = %s
                        )
                        """,
                        (
                            tid,
                            u_matter_id,
                            ev_type,
                            u_qty,
                            u_stage,
                            u_period,
                            "",
                            u_meta,
                            u_created,
                            tid,
                            u_matter_id,
                            ev_type,
                            u_qty,
                            u_stage,
                            u_period,
                            u_meta,
                            u_created,
                        ),
                    )
                if cur.rowcount and cur.rowcount > 0:
                    counts["usage_events"] += cur.rowcount

            # 12. billing_sync_events
            for r in billing_sync_rows:
                event_id = str(r.get("event_id") or "").strip()
                if not event_id:
                    continue
                cur.execute(
                    """
                    INSERT INTO billing_sync_events (
                        event_id, tenant_id, event_type, payload_sha256, status, received_at
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (event_id) DO UPDATE SET
                        event_type = EXCLUDED.event_type,
                        payload_sha256 = EXCLUDED.payload_sha256,
                        status = EXCLUDED.status,
                        received_at = EXCLUDED.received_at
                    """,
                    (
                        event_id,
                        tid,
                        _str_val(r, "event_type", ""),
                        _str_val(r, "payload_sha256", ""),
                        _str_val(r, "status", "applied") or "applied",
                        _str_val(r, "received_at", now) or now,
                    ),
                )
                counts["billing_sync_events"] += 1

            # 13. stripe_webhook_events
            for r in stripe_webhook_rows:
                event_id = str(r.get("event_id") or "").strip()
                if not event_id:
                    continue
                cur.execute(
                    """
                    INSERT INTO stripe_webhook_events (
                        event_id, event_type, tenant_id, payload_sha256, received_at
                    ) VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (event_id) DO UPDATE SET
                        event_type = EXCLUDED.event_type,
                        payload_sha256 = EXCLUDED.payload_sha256,
                        received_at = EXCLUDED.received_at
                    """,
                    (
                        event_id,
                        _str_val(r, "event_type", ""),
                        tid,
                        _str_val(r, "payload_sha256", ""),
                        _str_val(r, "received_at", now) or now,
                    ),
                )
                counts["stripe_webhook_events"] += 1

            # 14. tenant_brands
            for r in tenant_brands_rows:
                slug = str(r.get("subdomain_slug") or "").strip()
                if not slug:
                    continue
                b_updated = _str_val(r, "updated_at", now) or now
                b_created = _str_val(r, "created_at", b_updated) or b_updated
                cur.execute(
                    """
                    INSERT INTO tenant_brands (
                        subdomain_slug, tenant_id, entity, display_name, tagline,
                        issuer_line, logo_path, logo_mime,
                        primary_color, background_color, accent_color, panel_color,
                        masthead_text_color, rule_color, muted_color, text_color,
                        font_heading, font_body, font_mono, font_caption,
                        website_enabled, site_title, site_description, base_url,
                        index_body, studio_kit_json, site_enabled, site_config_json,
                        created_at, updated_at
                    ) VALUES (
                        %s, %s, %s, %s, %s,
                        %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s
                    )
                    ON CONFLICT (subdomain_slug) DO UPDATE SET
                        entity = EXCLUDED.entity,
                        display_name = EXCLUDED.display_name,
                        tagline = EXCLUDED.tagline,
                        issuer_line = EXCLUDED.issuer_line,
                        logo_path = EXCLUDED.logo_path,
                        logo_mime = EXCLUDED.logo_mime,
                        primary_color = EXCLUDED.primary_color,
                        background_color = EXCLUDED.background_color,
                        accent_color = EXCLUDED.accent_color,
                        panel_color = EXCLUDED.panel_color,
                        masthead_text_color = EXCLUDED.masthead_text_color,
                        rule_color = EXCLUDED.rule_color,
                        muted_color = EXCLUDED.muted_color,
                        text_color = EXCLUDED.text_color,
                        font_heading = EXCLUDED.font_heading,
                        font_body = EXCLUDED.font_body,
                        font_mono = EXCLUDED.font_mono,
                        font_caption = EXCLUDED.font_caption,
                        website_enabled = EXCLUDED.website_enabled,
                        site_title = EXCLUDED.site_title,
                        site_description = EXCLUDED.site_description,
                        base_url = EXCLUDED.base_url,
                        index_body = EXCLUDED.index_body,
                        studio_kit_json = EXCLUDED.studio_kit_json,
                        site_enabled = EXCLUDED.site_enabled,
                        site_config_json = EXCLUDED.site_config_json,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        slug,
                        tid,
                        _str_val(r, "entity", "it_whitelabel") or "it_whitelabel",
                        _str_val(r, "display_name", slug) or slug,
                        _str_val(r, "tagline", ""),
                        _str_val(r, "issuer_line", ""),
                        _str_val(r, "logo_path", ""),
                        _str_val(r, "logo_mime", ""),
                        _str_val(r, "primary_color", "#0F172A") or "#0F172A",
                        _str_val(r, "background_color", "#FFFFFF") or "#FFFFFF",
                        _str_val(r, "accent_color", "#2563EB") or "#2563EB",
                        _str_val(r, "panel_color", "#F8FAFC") or "#F8FAFC",
                        _str_val(r, "masthead_text_color", "#FFFFFF") or "#FFFFFF",
                        _str_val(r, "rule_color", "#E2E8F0") or "#E2E8F0",
                        _str_val(r, "muted_color", "#64748B") or "#64748B",
                        _str_val(r, "text_color", "#0F172A") or "#0F172A",
                        _str_val(r, "font_heading", "Inter") or "Inter",
                        _str_val(r, "font_body", "Inter") or "Inter",
                        _str_val(r, "font_mono", "JetBrains Mono") or "JetBrains Mono",
                        _str_val(r, "font_caption", "Inter") or "Inter",
                        _int_val(r, "website_enabled", 0),
                        _str_val(r, "site_title", ""),
                        _str_val(r, "site_description", ""),
                        _str_val(r, "base_url", ""),
                        _str_val(r, "index_body", ""),
                        _str_val(r, "studio_kit_json", ""),
                        _int_val(r, "site_enabled", 0),
                        _str_val(r, "site_config_json", "{}") or "{}",
                        b_created,
                        b_updated,
                    ),
                )
                counts["tenant_brands"] += 1

            # 15. tenant_template_defaults
            for r in template_defaults_rows:
                tmpl_name = _str_val(r, "template_name", "__shared__") or "__shared__"
                cur.execute(
                    """
                    INSERT INTO tenant_template_defaults (
                        tenant_id, template_name, enabled, defaults_json,
                        enabled_templates_json, shared_defaults_json,
                        created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (tenant_id, template_name) DO UPDATE SET
                        enabled = EXCLUDED.enabled,
                        defaults_json = EXCLUDED.defaults_json,
                        enabled_templates_json = EXCLUDED.enabled_templates_json,
                        shared_defaults_json = EXCLUDED.shared_defaults_json,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        tid,
                        tmpl_name,
                        _int_val(r, "enabled", 1),
                        _str_val(r, "defaults_json", "{}") or "{}",
                        _str_val(r, "enabled_templates_json", "[]") or "[]",
                        _str_val(r, "shared_defaults_json", "{}") or "{}",
                        _str_val(r, "created_at", ""),
                        _str_val(r, "updated_at", now) or now,
                    ),
                )
                counts["tenant_template_defaults"] += 1

            # 16. tenant_api_keys
            for r in api_keys_rows:
                key_hash = str(r.get("key_hash") or "").strip()
                key_prefix = str(r.get("key_prefix") or "").strip()
                if not key_hash or not key_prefix:
                    continue
                cur.execute(
                    """
                    INSERT INTO tenant_api_keys (
                        key_hash, key_prefix, tenant_id, role, allowed_avenues,
                        label, expires_at, revoked, revoked_at, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (key_hash) DO UPDATE SET
                        key_prefix = EXCLUDED.key_prefix,
                        role = EXCLUDED.role,
                        allowed_avenues = EXCLUDED.allowed_avenues,
                        label = EXCLUDED.label,
                        expires_at = EXCLUDED.expires_at,
                        revoked = EXCLUDED.revoked,
                        revoked_at = EXCLUDED.revoked_at
                    """,
                    (
                        key_hash,
                        key_prefix,
                        tid,
                        _str_val(r, "role", "tenant_operator") or "tenant_operator",
                        _str_val(r, "allowed_avenues", "[]") or "[]",
                        _str_val(r, "label", ""),
                        r.get("expires_at"),
                        _int_val(r, "revoked", 0),
                        r.get("revoked_at"),
                        _str_val(r, "created_at", now) or now,
                    ),
                )
                counts["tenant_api_keys"] += 1

    return {
        "dry_run": False,
        "tenant_id": tid,
        "counts": counts,
        "matter_ids": migrated_matter_ids,
    }


def _scan_artifact_root(
    scan_root: Path,
    containment_root: Path,
    effective_tid: str,
) -> list[tuple[str, Path]]:
    """Scan a tenant root (data/tenants/<tid>/) or legacy flat data/ directory."""
    discovered: list[tuple[str, Path]] = []
    seen_keys: set[str] = set()

    def _add(rel_key: str, path: Path) -> None:
        if rel_key not in seen_keys:
            seen_keys.add(rel_key)
            discovered.append((rel_key, path))

    def _walk_matter_dir(mid: str, mdir: Path) -> None:
        for child in sorted(mdir.rglob("*")):
            if child.name.startswith(".") or _is_blocked_file(child.name):
                continue
            if not child.is_file() or not _is_safe_contained_path(child, containment_root):
                continue
            rel = child.relative_to(mdir).as_posix()
            if LESSON_MATTER_FILE_RE.match(child.name):
                _add(_lesson_rel_key(child.name, rel, effective_tid), child)
            else:
                _add(f"matters/{mid}/{rel}", child)

    for entry in sorted(scan_root.iterdir(), key=lambda p: p.name):
        name = entry.name
        if _is_blocked_file(name) or name.startswith("."):
            continue
        if entry.is_symlink() or not _is_safe_contained_path(entry, containment_root):
            continue

        # 1. Direct matter workspace directory: <scan_root>/<MAT-...>/*
        if entry.is_dir() and MATTER_DIR_RE.match(name):
            _walk_matter_dir(name, entry)
            continue

        # 2. Nested matters directory: <scan_root>/matters/<MAT-...>/* (includes site/<rev>/*)
        if entry.is_dir() and name == "matters":
            for mid_entry in sorted(entry.iterdir(), key=lambda p: p.name):
                if (
                    mid_entry.name.startswith(".")
                    or mid_entry.is_symlink()
                    or not mid_entry.is_dir()
                    or not MATTER_DIR_RE.match(mid_entry.name)
                    or not _is_safe_contained_path(mid_entry, containment_root)
                ):
                    continue
                _walk_matter_dir(mid_entry.name, mid_entry)
            continue

        # 3. Lessons directory: <scan_root>/lessons/*
        if entry.is_dir() and name == "lessons":
            for child in sorted(entry.rglob("*")):
                if child.name.startswith(".") or _is_blocked_file(child.name):
                    continue
                if not child.is_file() or not _is_safe_contained_path(child, containment_root):
                    continue
                rel = child.relative_to(entry).as_posix()
                _add(_lesson_rel_key(child.name, rel, effective_tid), child)
            continue

        # 4. Compiled PDFs directory: <scan_root>/compiled/*
        if entry.is_dir() and name == "compiled":
            for child in sorted(entry.rglob("*")):
                if child.name.startswith(".") or _is_blocked_file(child.name):
                    continue
                if not child.is_file() or not _is_safe_contained_path(child, containment_root):
                    continue
                rel = child.relative_to(entry).as_posix()
                _add(f"compiled/{rel}", child)
            continue

        # 5. Root matter files: <scan_root>/<MAT-...>_Deliverable_v1.1.pdf etc.
        if entry.is_file():
            m = ROOT_MATTER_FILE_RE.match(name)
            if m:
                mid = m.group(1)
                _add(f"matters/{mid}/{name}", entry)

    return discovered


def discover_local_files(
    data_dir: Path,
    tenant_id: str | None = None,
) -> list[tuple[str, Path]]:
    """Discover local artifacts in data/tenants/<tid>/ (or legacy flat data_dir) and map to tenant-relative keys."""
    if not data_dir.is_dir() or data_dir.is_symlink():
        return []

    if tenant_id is not None:
        tid = db.validate_tenant_id(tenant_id)
        tenants_parent = data_dir / "tenants"
        tenant_subdir = tenants_parent / tid
        if (
            tenant_subdir.exists()
            and tenant_subdir.is_dir()
            and not tenant_subdir.is_symlink()
            and _is_safe_contained_path(tenant_subdir, data_dir)
        ):
            return _scan_artifact_root(tenant_subdir, data_dir, tid)
        # Preserve legacy flat data/ fallback when data/tenants/<tid>/ is absent
        if tenants_parent.is_dir() and tid != db.DEFAULT_TENANT_ID:
            return []
        return _scan_artifact_root(data_dir, data_dir, tid)

    # Direct scan of data_dir (supports both data/tenants/<tid>/ passed directly and legacy flat data/)
    inferred_tid = db.DEFAULT_TENANT_ID
    if data_dir.parent.name == "tenants" and _is_valid_tenant_id(data_dir.name):
        inferred_tid = data_dir.name
    return _scan_artifact_root(data_dir, data_dir, inferred_tid)


def migrate_files_to_s3(
    data_dir: Path,
    tenant_id: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Upload discovered local artifacts to S3/MinIO under tenants/<tenant_id>/ and verify SHA-256."""
    if not doc_helpers.is_s3_enabled():
        raise RuntimeError("S3_BUCKET must be set before migrating local artifacts to S3/MinIO.")

    tid = db.validate_tenant_id(tenant_id)
    discovered = discover_local_files(data_dir, tenant_id=tid)
    results: list[dict[str, Any]] = []
    verified_count = 0
    total_bytes = 0

    for rel_key, local_path in discovered:
        raw = local_path.read_bytes()
        expected_sha = _sha256_bytes(raw)
        s3_key = f"tenants/{tid}/{rel_key}"
        total_bytes += len(raw)

        if dry_run:
            results.append(
                {
                    "local_path": str(local_path),
                    "s3_key": s3_key,
                    "bytes": len(raw),
                    "sha256": expected_sha,
                    "verified": False,
                }
            )
            continue

        doc_helpers.put_key_bytes(s3_key, raw, content_type=_guess_content_type(local_path.name))
        fetched = doc_helpers.get_key_bytes(s3_key)
        if fetched is None:
            raise RuntimeError(f"Checksum verification failed: object missing after upload ({s3_key})")
        actual_sha = _sha256_bytes(fetched)
        if actual_sha != expected_sha:
            raise RuntimeError(
                f"Checksum mismatch for {s3_key}: local={expected_sha} remote={actual_sha}"
            )
        verified_count += 1
        results.append(
            {
                "local_path": str(local_path),
                "s3_key": s3_key,
                "bytes": len(raw),
                "sha256": actual_sha,
                "verified": True,
            }
        )

    return {
        "dry_run": dry_run,
        "tenant_id": tid,
        "bucket": doc_helpers.s3_bucket(),
        "files_discovered": len(discovered),
        "files_verified": verified_count,
        "total_bytes": total_bytes,
        "objects": results,
    }


def run_migration(
    data_dir: Path,
    sqlite_path: Path | None = None,
    tenant_id: str = "internal",
    dry_run: bool = False,
    all_tenants: bool = False,
) -> dict[str, Any]:
    """Run full SQLite -> PostgreSQL and local disk -> S3/MinIO migration with SHA-256 verification."""
    db_file = sqlite_path or (data_dir / "flightdeck.db")
    if all_tenants:
        tenants = discover_tenants(sqlite_path=db_file, data_dir=data_dir)
        per_tenant: dict[str, dict[str, Any]] = {}
        for tid in tenants:
            db_report = migrate_sqlite_to_postgres(db_file, tenant_id=tid, dry_run=dry_run)
            files_report = migrate_files_to_s3(data_dir, tenant_id=tid, dry_run=dry_run)
            per_tenant[tid] = {
                "ok": True,
                "tenant_id": tid,
                "dry_run": dry_run,
                "database": db_report,
                "storage": files_report,
            }
        return {
            "ok": True,
            "all_tenants": True,
            "dry_run": dry_run,
            "tenants": tenants,
            "results": per_tenant,
        }

    tid = db.validate_tenant_id(tenant_id)
    db_report = migrate_sqlite_to_postgres(db_file, tenant_id=tid, dry_run=dry_run)
    files_report = migrate_files_to_s3(data_dir, tenant_id=tid, dry_run=dry_run)
    return {
        "ok": True,
        "tenant_id": tid,
        "dry_run": dry_run,
        "database": db_report,
        "storage": files_report,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Migrate SpatialOps FlightDeck SQLite DB and local data/ files into PostgreSQL (RLS) and S3/MinIO."
    )
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("FLIGHTDECK_DATA_DIR", str(REPO_ROOT / "data")),
        help="Path to local data directory (default: ./data).",
    )
    parser.add_argument(
        "--sqlite-path",
        default="",
        help="Optional explicit path to flightdeck.db (default: <data-dir>/flightdeck.db).",
    )
    parser.add_argument(
        "--tenant-id",
        default="internal",
        help="Target tenant_id for single-tenant migration (default: internal).",
    )
    parser.add_argument(
        "--all-tenants",
        action="store_true",
        help="Discover all distinct tenants across SQLite and data/tenants/ and migrate each in its own RLS transaction.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect rows and files without writing to PostgreSQL or S3/MinIO.",
    )
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir).resolve()
    sqlite_path = Path(args.sqlite_path).resolve() if args.sqlite_path else None
    report = run_migration(
        data_dir=data_dir,
        sqlite_path=sqlite_path,
        tenant_id=args.tenant_id,
        dry_run=args.dry_run,
        all_tenants=args.all_tenants,
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
