#!/usr/bin/env python3
"""One-time migration tool: SQLite WAL (data/flightdeck.db) + local disk (data/) -> PostgreSQL (RLS) + S3/MinIO.

Imports existing SpatialOps, SLCreations, and Defiant Fungi matters, stage gates,
triage items, webhook idempotency records, events, matter sequences, and local
artifacts into tenant_id='internal' (configurable via --tenant-id) with full
SHA-256 read-back checksum verification from S3/MinIO.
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
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend import db, doc_helpers  # noqa: E402

MATTER_DIR_RE = re.compile(r"^MAT-\d{8}-\d{3,}$")
ROOT_MATTER_FILE_RE = re.compile(r"^(MAT-\d{8}-\d{3,})_.+$")
BLOCKED_FILENAMES = {
    "flightdeck.db",
    "flightdeck.db-wal",
    "flightdeck.db-shm",
    "flightdeck.db-journal",
}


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


def _sqlite_table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    return row is not None


def _sqlite_columns(conn: sqlite3.Connection, table: str) -> List[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return [str(r[1]) for r in rows]


def migrate_sqlite_to_postgres(
    sqlite_path: Path,
    tenant_id: str,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Import rows from SQLite flightdeck.db into PostgreSQL under tenant_id."""
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"SQLite database not found: {sqlite_path}")
    if not db.is_postgres_enabled():
        raise RuntimeError("DATABASE_URL must be set to a postgresql:// DSN before migrating.")

    tid = db.validate_tenant_id(tenant_id)
    counts: Dict[str, int] = {
        "matters": 0,
        "stage_gates": 0,
        "triage_items": 0,
        "webhook_idempotency": 0,
        "events": 0,
        "matter_sequences": 0,
    }
    migrated_matter_ids: List[str] = []

    src = sqlite3.connect(str(sqlite_path))
    src.row_factory = sqlite3.Row
    try:
        matters_rows = (
            [dict(r) for r in src.execute("SELECT * FROM matters").fetchall()]
            if _sqlite_table_exists(src, "matters")
            else []
        )
        gates_rows = (
            [dict(r) for r in src.execute("SELECT * FROM stage_gates").fetchall()]
            if _sqlite_table_exists(src, "stage_gates")
            else []
        )
        triage_rows = (
            [dict(r) for r in src.execute("SELECT * FROM triage_items").fetchall()]
            if _sqlite_table_exists(src, "triage_items")
            else []
        )
        idem_rows = (
            [dict(r) for r in src.execute("SELECT * FROM webhook_idempotency").fetchall()]
            if _sqlite_table_exists(src, "webhook_idempotency")
            else []
        )
        events_rows = (
            [dict(r) for r in src.execute("SELECT * FROM events ORDER BY id ASC").fetchall()]
            if _sqlite_table_exists(src, "events")
            else []
        )
    finally:
        src.close()

    if dry_run:
        return {
            "dry_run": True,
            "tenant_id": tid,
            "counts": {
                "matters": len(matters_rows),
                "stage_gates": len(gates_rows),
                "triage_items": len(triage_rows),
                "webhook_idempotency": len(idem_rows),
                "events": len(events_rows),
            },
            "matter_ids": [str(r.get("matter_id", "")) for r in matters_rows if r.get("matter_id")],
        }

    db.init_db()
    with db.tenant_scope(tid):
        db.ensure_tenant(tid, name="Internal Operations" if tid == "internal" else tid)
        with db.pg_transaction(tid) as conn, conn.cursor() as cur:
            seq_max: Dict[str, int] = {}

            for r in matters_rows:
                mid = str(r.get("matter_id") or "").strip()
                if not mid:
                    continue
                migrated_matter_ids.append(mid)
                m = re.match(r"^MAT-(\d{8})-(\d+)$", mid)
                if m:
                    ymd, seq_num = m.group(1), int(m.group(2))
                    if seq_num > seq_max.get(ymd, 0):
                        seq_max[ymd] = seq_num
                cur.execute(
                    """
                    INSERT INTO matters (
                        tenant_id, matter_id, revision, entity, isolated, selected_stage,
                        frozen_release, pricing_tier, full_value_usd, overhead_floor_usd,
                        quote_usd, quote_breakdown, webhook_queue_count, idempotency_locked,
                        nickname, intake_summary, discovery_json, cad_archetype, archived, created_at, updated_at
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s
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
                        cad_archetype = EXCLUDED.cad_archetype,
                        archived = EXCLUDED.archived,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        tid,
                        mid,
                        str(r.get("revision") or "v1.1"),
                        str(r.get("entity") or "SpatialOps"),
                        int(r.get("isolated") if r.get("isolated") is not None else 1),
                        str(r.get("selected_stage") or "03-m1"),
                        int(r.get("frozen_release") or 0),
                        str(r.get("pricing_tier") or "PARTNER_25"),
                        float(r.get("full_value_usd") if r.get("full_value_usd") is not None else 4800.0),
                        float(r.get("overhead_floor_usd") if r.get("overhead_floor_usd") is not None else 1420.0),
                        float(r.get("quote_usd") if r.get("quote_usd") is not None else 3600.0),
                        str(r.get("quote_breakdown") or ""),
                        int(r.get("webhook_queue_count") if r.get("webhook_queue_count") is not None else 4),
                        int(r.get("idempotency_locked") if r.get("idempotency_locked") is not None else 1),
                        str(r.get("nickname") or ""),
                        str(r.get("intake_summary") or ""),
                        str(r.get("discovery_json") or ""),
                        str(r.get("cad_archetype") or ""),
                        int(r.get("archived") or 0),
                        str(r.get("created_at") or r.get("updated_at") or db.utc_now()),
                        str(r.get("updated_at") or db.utc_now()),
                    ),
                )
                counts["matters"] += 1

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
                        str(r.get("verdict") or "PENDING"),
                        str(r.get("updated_at") or db.utc_now()),
                    ),
                )
                counts["stage_gates"] += 1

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
                        str(r.get("priority") or "P2"),
                        str(r.get("title") or ""),
                        str(r.get("detail") or ""),
                        str(r.get("status") or "OPEN"),
                        r.get("resolved_at"),
                    ),
                )
                counts["triage_items"] += 1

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
                        str(r.get("payload_sha256") or ""),
                        str(r.get("source") or "n8n"),
                        str(r.get("received_at") or db.utc_now()),
                    ),
                )
                counts["webhook_idempotency"] += 1

            for r in events_rows:
                mid = str(r.get("matter_id") or "").strip()
                if not mid:
                    continue
                cur.execute(
                    """
                    INSERT INTO events (tenant_id, matter_id, ts, actor, msg)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        tid,
                        mid,
                        str(r.get("ts") or db.utc_now()),
                        str(r.get("actor") or "migration"),
                        str(r.get("msg") or ""),
                    ),
                )
                counts["events"] += 1

            for ymd, max_seq in seq_max.items():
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

    return {
        "dry_run": False,
        "tenant_id": tid,
        "counts": counts,
        "matter_ids": migrated_matter_ids,
    }


def discover_local_files(data_dir: Path) -> List[Tuple[str, Path]]:
    """Discover local artifacts in data_dir and map them to tenant-relative object keys."""
    discovered: List[Tuple[str, Path]] = []
    if not data_dir.is_dir():
        return discovered

    for entry in sorted(data_dir.iterdir(), key=lambda p: p.name):
        name = entry.name
        if name in BLOCKED_FILENAMES or name.startswith("."):
            continue
        if entry.is_symlink():
            continue

        # 1. Matter subdirectory: data/<MAT-...>/*
        if entry.is_dir() and MATTER_DIR_RE.match(name):
            mid = name
            for child in sorted(entry.rglob("*")):
                if not child.is_file() or child.is_symlink():
                    continue
                rel = child.relative_to(entry).as_posix()
                discovered.append((f"matters/{mid}/{rel}", child))
            continue

        # 2. Lessons directory: data/lessons/*
        if entry.is_dir() and name == "lessons":
            for child in sorted(entry.rglob("*")):
                if not child.is_file() or child.is_symlink():
                    continue
                rel = child.relative_to(entry).as_posix()
                discovered.append((f"lessons/{rel}", child))
            continue

        # 3. Root matter files: data/<MAT-...>_Deliverable_v1.1.pdf etc.
        if entry.is_file():
            m = ROOT_MATTER_FILE_RE.match(name)
            if m:
                mid = m.group(1)
                discovered.append((f"matters/{mid}/{name}", entry))

    return discovered


def migrate_files_to_s3(
    data_dir: Path,
    tenant_id: str,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Upload discovered local artifacts to S3/MinIO under tenants/<tenant_id>/ and verify SHA-256."""
    if not doc_helpers.is_s3_enabled():
        raise RuntimeError("S3_BUCKET must be set before migrating local artifacts to S3/MinIO.")

    tid = db.validate_tenant_id(tenant_id)
    discovered = discover_local_files(data_dir)
    results: List[Dict[str, Any]] = []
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
    sqlite_path: Optional[Path] = None,
    tenant_id: str = "internal",
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Run full SQLite -> PostgreSQL and local disk -> S3/MinIO migration with SHA-256 verification."""
    db_file = sqlite_path or (data_dir / "flightdeck.db")
    db_report = migrate_sqlite_to_postgres(db_file, tenant_id=tenant_id, dry_run=dry_run)
    files_report = migrate_files_to_s3(data_dir, tenant_id=tenant_id, dry_run=dry_run)
    return {
        "ok": True,
        "tenant_id": db.validate_tenant_id(tenant_id),
        "dry_run": dry_run,
        "database": db_report,
        "storage": files_report,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Migrate SpatialOps FlightDeck SQLite DB and local data/ files into PostgreSQL (RLS) and S3/MinIO."
    )
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("FLIGHTDECK_DATA_DIR", str(REPO_ROOT / "data")),
        help="Path to legacy local data directory (default: ./data).",
    )
    parser.add_argument(
        "--sqlite-path",
        default="",
        help="Optional explicit path to flightdeck.db (default: <data-dir>/flightdeck.db).",
    )
    parser.add_argument(
        "--tenant-id",
        default="internal",
        help="Target tenant_id for migrated records and objects (default: internal).",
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
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
