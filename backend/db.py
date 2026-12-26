#!/usr/bin/env python3
"""
SpatialOps Flight Deck — SQLite WAL Matter & Telemetry Store (data/flightdeck.db)
Replaces single-matter JSON state with persistent multi-matter tables and durable webhook idempotency.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import sqlite3
import sys
import threading
from typing import Any, Dict, List, Optional

_OTHER_DB_MOD = sys.modules.get("backend.db") if __name__ == "db" else sys.modules.get("db")
STATE_LOCK: threading.Lock = getattr(_OTHER_DB_MOD, "STATE_LOCK", None) or threading.Lock()
_INIT_LOCK: threading.RLock = getattr(_OTHER_DB_MOD, "_INIT_LOCK", None) or threading.RLock()
_INITIALIZED_PATHS: set[str] = getattr(_OTHER_DB_MOD, "_INITIALIZED_PATHS", None)
if _INITIALIZED_PATHS is None:
    _INITIALIZED_PATHS = set()

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(SCRIPT_DIR))
DATA_DIR = os.environ.get("FLIGHTDECK_DATA_DIR", os.path.join(PROJECT_DIR, "data"))
DB_PATH = os.environ.get("FLIGHTDECK_DB_PATH", os.path.join(DATA_DIR, "flightdeck.db"))
LEGACY_STATE_PATH = os.path.join(DATA_DIR, "pipeline_state.json")

DEFAULT_GATES = {
    "00": "CLEARED",
    "01": "LOCKED",
    "01b": "PILOT_PASS",
    "03-m1": "UNAPPROVED",
    "02": "ACTIVE",
    "02c": "PASS",
    "03-m2": "DRAFT_READY",
    "04": "DRAFT_V1_1",
    "05": "TRIAGE_OPEN",
}

ENTITY_PRICING_DEFAULTS: Dict[str, Dict[str, float]] = {
    "SpatialOps": {"full": 4800.0, "partner": 3600.0, "overhead": 1420.0},
    "SLCreations": {"full": 220.0, "partner": 165.0, "overhead": 65.0},
    "FieldIT": {"full": 520.0, "partner": 390.0, "overhead": 170.0},
    "FieldIT-WhiteLabel": {"full": 520.0, "partner": 390.0, "overhead": 170.0},
    "Defiant Fungi": {"full": 180.0, "partner": 135.0, "overhead": 60.0},
}


def entity_defaults(entity: str) -> Dict[str, float]:
    return ENTITY_PRICING_DEFAULTS.get(entity, ENTITY_PRICING_DEFAULTS["SpatialOps"])

DEFAULT_TRIAGE = [
    ("TRIAGE-P1-001", "P1", "Lock 03-M1 webhook retry idempotency on server726", "Prevents duplicate quote-brake triggers on n8n replay", "HARDENED"),
    ("TRIAGE-P2-001", "P2", "Cache Typst 0.15.1 font-subsetting in Colab worker", "Cuts 02c compile latency from 1.42s to ~0.65s", "HARDENED"),
    ("TRIAGE-P2-002", "P2", "Auto-tag 02b Client Dossier checksums in 04 Catalog", "Eliminates manual SHA-256 verification step", "HARDENED"),
    ("TRIAGE-P3-001", "P3", "Compress 04 Drive Catalog manifest snapshots", "Archive older v1.0 drafts after 30 days", "LOGGED"),
]


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def reset_init_state() -> None:
    """Clear the cached initialized DB paths (used by tests recreating a DB at the same path)."""
    with _INIT_LOCK:
        _INITIALIZED_PATHS.clear()


def _ensure_initialized() -> None:
    db_key = os.path.abspath(DB_PATH)
    with _INIT_LOCK:
        if db_key in _INITIALIZED_PATHS:
            return
        init_db()
        _INITIALIZED_PATHS.add(db_key)


def get_conn() -> sqlite3.Connection:
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db() -> None:
    db_key = os.path.abspath(DB_PATH)
    with _INIT_LOCK:
        with get_conn() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS matters (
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
                );

                CREATE TABLE IF NOT EXISTS stage_gates (
                    matter_id TEXT NOT NULL,
                    stage_code TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (matter_id, stage_code),
                    FOREIGN KEY (matter_id) REFERENCES matters(matter_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS triage_items (
                    id TEXT PRIMARY KEY,
                    matter_id TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    title TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    status TEXT NOT NULL,
                    resolved_at TEXT,
                    FOREIGN KEY (matter_id) REFERENCES matters(matter_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS webhook_idempotency (
                    idempotency_key TEXT PRIMARY KEY,
                    matter_id TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'n8n',
                    received_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    matter_id TEXT NOT NULL,
                    ts TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    msg TEXT NOT NULL,
                    FOREIGN KEY (matter_id) REFERENCES matters(matter_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_events_matter_id ON events(matter_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_triage_items_matter_id ON triage_items(matter_id);
                CREATE INDEX IF NOT EXISTS idx_matters_updated_at ON matters(updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_webhook_idempotency_matter_id ON webhook_idempotency(matter_id);
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(matters)").fetchall()}
            if "nickname" not in cols:
                conn.execute("ALTER TABLE matters ADD COLUMN nickname TEXT NOT NULL DEFAULT ''")
            if "intake_summary" not in cols:
                conn.execute("ALTER TABLE matters ADD COLUMN intake_summary TEXT NOT NULL DEFAULT ''")
            if "full_value_usd" not in cols:
                conn.execute("ALTER TABLE matters ADD COLUMN full_value_usd REAL NOT NULL DEFAULT 4800.0")
            if "overhead_floor_usd" not in cols:
                conn.execute("ALTER TABLE matters ADD COLUMN overhead_floor_usd REAL NOT NULL DEFAULT 1420.0")
            if "quote_breakdown" not in cols:
                conn.execute("ALTER TABLE matters ADD COLUMN quote_breakdown TEXT NOT NULL DEFAULT ''")
            if "discovery_json" not in cols:
                conn.execute("ALTER TABLE matters ADD COLUMN discovery_json TEXT NOT NULL DEFAULT ''")
            conn.execute(
                "UPDATE matters SET nickname = '726 Telemetry Rig' WHERE matter_id = 'MAT-20261216-001' AND (nickname IS NULL OR nickname = '')"
            )
            # Migrate any non-SpatialOps matter still sitting on untouched legacy $3600/$4800 placeholder
            for ent_name, defs in ENTITY_PRICING_DEFAULTS.items():
                if ent_name != "SpatialOps":
                    conn.execute(
                        """
                        UPDATE matters
                        SET full_value_usd = ?, quote_usd = ?, overhead_floor_usd = ?
                        WHERE entity = ? AND quote_usd = 3600.0 AND (quote_breakdown IS NULL OR quote_breakdown = '')
                        """,
                        (defs["full"], defs["partner"], defs["overhead"], ent_name),
                    )

            row = conn.execute("SELECT COUNT(*) AS c FROM matters").fetchone()
            if row["c"] == 0:
                now = utc_now()
                seed_matter(conn, "MAT-20261216-001", "SpatialOps", True, now, selected_stage="03-m1", nickname="726 Telemetry Rig")
        _INITIALIZED_PATHS.add(db_key)


def seed_matter(
    conn: sqlite3.Connection,
    matter_id: str,
    entity: str,
    isolated: bool,
    now: str,
    selected_stage: str = "00",
    nickname: str = "",
    intake_summary: str = "",
) -> None:
    defs = entity_defaults(entity)
    conn.execute(
        """
        INSERT OR IGNORE INTO matters (
            matter_id, revision, entity, isolated, selected_stage, frozen_release,
            pricing_tier, full_value_usd, overhead_floor_usd, quote_usd, quote_breakdown,
            webhook_queue_count, idempotency_locked,
            nickname, intake_summary, created_at, updated_at
        ) VALUES (?, 'v1.1', ?, ?, ?, 0, 'PARTNER_25', ?, ?, ?, '', 4, 1, ?, ?, ?, ?)
        """,
        (
            matter_id,
            entity,
            1 if isolated else 0,
            selected_stage,
            defs["full"],
            defs["overhead"],
            defs["partner"],
            nickname,
            intake_summary,
            now,
            now,
        ),
    )
    for stage_code, verdict in DEFAULT_GATES.items():
        conn.execute(
            "INSERT OR IGNORE INTO stage_gates (matter_id, stage_code, verdict, updated_at) VALUES (?, ?, ?, ?)",
            (matter_id, stage_code, verdict, now),
        )
    for tid, prio, title, detail, status in DEFAULT_TRIAGE:
        scoped_id = tid if matter_id == "MAT-20261216-001" else f"{matter_id}-{tid}"
        conn.execute(
            "INSERT OR IGNORE INTO triage_items (id, matter_id, priority, title, detail, status, resolved_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (scoped_id, matter_id, prio, title, detail, status, now if status == "HARDENED" else None),
        )
    conn.execute(
        "INSERT INTO events (matter_id, ts, actor, msg) VALUES (?, ?, 'system', ?)",
        (matter_id, now, f"Matter {matter_id} initialized in SQLite WAL store."),
    )


def list_matters() -> List[Dict[str, Any]]:
    _ensure_initialized()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT matter_id, nickname, intake_summary, revision, entity, isolated, selected_stage, frozen_release, pricing_tier, full_value_usd, overhead_floor_usd, quote_usd, updated_at FROM matters ORDER BY updated_at DESC"
        ).fetchall()
        return [
            {
                "matter_id": r["matter_id"],
                "nickname": r["nickname"] or "",
                "intake_summary": r["intake_summary"] or "",
                "revision": r["revision"],
                "entity": r["entity"],
                "isolated": bool(r["isolated"]),
                "selectedStage": r["selected_stage"],
                "frozenRelease": bool(r["frozen_release"]),
                "pricing_tier": r["pricing_tier"],
                "full_value_usd": r["full_value_usd"],
                "overhead_floor_usd": r["overhead_floor_usd"],
                "quote_usd": r["quote_usd"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]


def create_matter(
    matter_id: str,
    entity: str = "SpatialOps",
    isolated: bool = True,
    selected_stage: str = "00",
    nickname: str = "",
    intake_summary: str = "",
) -> Dict[str, Any]:
    _ensure_initialized()
    now = utc_now()
    with get_conn() as conn:
        seed_matter(
            conn,
            matter_id,
            entity,
            isolated,
            now,
            selected_stage=selected_stage,
            nickname=nickname,
            intake_summary=intake_summary,
        )
        return _read_state(conn, matter_id)


def delete_matter(matter_id: str) -> Dict[str, Any]:
    """Delete a matter record and its dependent database rows, preserving generated files."""
    _ensure_initialized()
    mid = str(matter_id or "").strip()
    if not mid:
        raise ValueError("matter_id is required")
    with get_conn() as conn:
        count = conn.execute("SELECT COUNT(*) AS c FROM matters").fetchone()["c"]
        if count <= 1:
            raise ValueError("cannot_delete_last_matter")
        exists = conn.execute("SELECT 1 FROM matters WHERE matter_id = ?", (mid,)).fetchone()
        if not exists:
            raise LookupError("matter_not_found")
        conn.execute("DELETE FROM webhook_idempotency WHERE matter_id = ?", (mid,))
        conn.execute("DELETE FROM matters WHERE matter_id = ?", (mid,))
        fallback = conn.execute("SELECT matter_id FROM matters ORDER BY updated_at DESC LIMIT 1").fetchone()
        return _read_state(conn, fallback["matter_id"])


def record_hard_failure(matter_id: str, reason: str) -> Dict[str, Any]:
    """Freeze a failed matter and enqueue its failure reason for Stage 05 triage."""
    _ensure_initialized()
    mid = str(matter_id or "").strip()
    failure_reason = str(reason or "").strip()
    if not mid or not failure_reason:
        raise ValueError("matter_id and reason are required")
    now = utc_now()
    item_id = "FAILED-HARD-" + hashlib.sha256(mid.encode("utf-8")).hexdigest()[:16]
    event = f"FAILED_HARD: project ended and routed to Stage 05. Reason: {failure_reason[:160]}"
    with get_conn() as conn:
        exists = conn.execute("SELECT 1 FROM matters WHERE matter_id = ?", (mid,)).fetchone()
        if not exists:
            raise LookupError("matter_not_found")
        conn.execute(
            "UPDATE matters SET selected_stage = '05', frozen_release = 1, updated_at = ? WHERE matter_id = ?",
            (now, mid),
        )
        for stage_code, verdict in (("02", "FAILED_HARD"), ("05", "TRIAGE_OPEN")):
            conn.execute(
                "INSERT INTO stage_gates (matter_id, stage_code, verdict, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(matter_id, stage_code) DO UPDATE SET verdict = excluded.verdict, updated_at = excluded.updated_at",
                (mid, stage_code, verdict, now),
            )
        conn.execute(
            "INSERT INTO triage_items (id, matter_id, priority, title, detail, status, resolved_at) "
            "VALUES (?, ?, 'P1', ?, ?, 'OPEN', NULL) "
            "ON CONFLICT(id) DO UPDATE SET title = excluded.title, detail = excluded.detail, status = 'OPEN', resolved_at = NULL",
            (item_id, mid, "FAILED HARD: " + failure_reason[:120], f"Matter {mid} ended after design hard failure. Reason: {failure_reason}"),
        )
        conn.execute(
            "INSERT INTO events (matter_id, ts, actor, msg) VALUES (?, ?, 'operator', ?)",
            (mid, now, event[:240]),
        )
        state = _read_state(conn, mid)
    append_event_jsonl(mid, now, "operator", event[:240])
    return state


def _read_state(conn: sqlite3.Connection, matter_id: Optional[str] = None) -> Dict[str, Any]:
    if matter_id:
        m = conn.execute("SELECT * FROM matters WHERE matter_id = ?", (matter_id,)).fetchone()
    else:
        m = conn.execute("SELECT * FROM matters ORDER BY updated_at DESC LIMIT 1").fetchone()
    if not m:
        m = conn.execute("SELECT * FROM matters ORDER BY updated_at DESC LIMIT 1").fetchone()
    mid = m["matter_id"]

    gates = {
        r["stage_code"]: r["verdict"]
        for r in conn.execute("SELECT stage_code, verdict FROM stage_gates WHERE matter_id = ?", (mid,)).fetchall()
    }
    triage = [
        {
            "id": r["id"],
            "priority": r["priority"],
            "title": r["title"],
            "detail": r["detail"],
            "status": r["status"],
        }
        for r in conn.execute("SELECT id, priority, title, detail, status FROM triage_items WHERE matter_id = ?", (mid,)).fetchall()
    ]
    events = [
        {"ts": r["ts"], "actor": r["actor"], "msg": r["msg"]}
        for r in conn.execute(
            "SELECT ts, actor, msg FROM events WHERE matter_id = ? ORDER BY id DESC LIMIT 25", (mid,)
        ).fetchall()
    ][::-1]

    return {
        "matter_id": mid,
        "nickname": m["nickname"] or "",
        "intake_summary": m["intake_summary"] or "",
        "discovery_json": m["discovery_json"] or "",
        "revision": m["revision"],
        "entity": m["entity"],
        "isolated": bool(m["isolated"]),
        "selectedStage": m["selected_stage"],
        "frozenRelease": bool(m["frozen_release"]),
        "pricing_tier": m["pricing_tier"],
        "full_value_usd": m["full_value_usd"],
        "overhead_floor_usd": m["overhead_floor_usd"],
        "quote_usd": m["quote_usd"],
        "quote_breakdown": m["quote_breakdown"] or "",
        "webhookQueueCount": m["webhook_queue_count"],
        "idempotencyLocked": bool(m["idempotency_locked"]),
        "gates": gates,
        "triage": triage,
        "events": events,
        "created_at": m["created_at"],
        "updated_at": m["updated_at"],
        "storage": "sqlite-wal",
    }


def get_state(matter_id: Optional[str] = None) -> Dict[str, Any]:
    _ensure_initialized()
    with get_conn() as conn:
        return _read_state(conn, matter_id)


def update_state(body: Dict[str, Any]) -> Dict[str, Any]:
    _ensure_initialized()
    now = utc_now()
    mid = body.get("matter_id")
    with get_conn() as conn:
        if mid:
            m = conn.execute("SELECT matter_id FROM matters WHERE matter_id = ?", (mid,)).fetchone()
            if not m:
                seed_matter(conn, mid, body.get("entity", "SpatialOps"), bool(body.get("isolated", True)), now)
        else:
            m = conn.execute("SELECT matter_id FROM matters ORDER BY updated_at DESC LIMIT 1").fetchone()
            mid = m["matter_id"]

        # When switching entity on a matter without a custom quote override, adopt the new entity's baseline pricing
        if "entity" in body and "quote_usd" not in body and "full_value_usd" not in body:
            cur_row = conn.execute(
                "SELECT entity, pricing_tier, full_value_usd, quote_breakdown FROM matters WHERE matter_id = ?", (mid,)
            ).fetchone()
            if cur_row and not (cur_row["quote_breakdown"] or "").strip():
                old_defs = entity_defaults(cur_row["entity"])
                if abs(float(cur_row["full_value_usd"] or 0) - old_defs["full"]) < 1.0:
                    new_defs = entity_defaults(str(body["entity"]))
                    tier = cur_row["pricing_tier"] or "PARTNER_25"
                    body = dict(body)
                    body["full_value_usd"] = new_defs["full"]
                    body["overhead_floor_usd"] = new_defs["overhead"]
                    if tier in ("FULL", "FULL_VALUE"):
                        body["quote_usd"] = new_defs["full"]
                    elif tier in ("FF", "FF_50"):
                        body["quote_usd"] = round(new_defs["full"] * 0.5, 2)
                    elif tier in ("OVERHEAD", "OVERHEAD_FLOOR"):
                        body["quote_usd"] = new_defs["overhead"]
                    elif tier == "PILOT_ZERO":
                        body["quote_usd"] = 0.0
                    else:
                        body["quote_usd"] = new_defs["partner"]

        updates = []
        params: List[Any] = []
        mapping = {
            "nickname": ("nickname", str),
            "intake_summary": ("intake_summary", str),
            "discovery_json": ("discovery_json", lambda v: json.dumps(v) if isinstance(v, (dict, list)) else str(v)),
            "entity": ("entity", str),
            "revision": ("revision", str),
            "isolated": ("isolated", lambda v: 1 if v else 0),
            "selectedStage": ("selected_stage", str),
            "frozenRelease": ("frozen_release", lambda v: 1 if v else 0),
            "pricing_tier": ("pricing_tier", str),
            "full_value_usd": ("full_value_usd", float),
            "overhead_floor_usd": ("overhead_floor_usd", float),
            "quote_usd": ("quote_usd", float),
            "quote_breakdown": ("quote_breakdown", lambda v: json.dumps(v) if isinstance(v, dict) else str(v)),
        }
        for key, (col, cast) in mapping.items():
            if key in body:
                updates.append(f"{col} = ?")
                params.append(cast(body[key]))
        updates.append("updated_at = ?")
        params.append(now)
        params.append(mid)
        conn.execute(f"UPDATE matters SET {', '.join(updates)} WHERE matter_id = ?", params)

        if isinstance(body.get("gates"), dict):
            for stage_code, verdict in body["gates"].items():
                conn.execute(
                    """
                    INSERT INTO stage_gates (matter_id, stage_code, verdict, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(matter_id, stage_code) DO UPDATE SET verdict = excluded.verdict, updated_at = excluded.updated_at
                    """,
                    (mid, str(stage_code), str(verdict), now),
                )

        if isinstance(body.get("event"), str) and body["event"].strip():
            msg = body["event"].strip()[:240]
            conn.execute(
                "INSERT INTO events (matter_id, ts, actor, msg) VALUES (?, ?, 'operator', ?)",
                (mid, now, msg),
            )
            append_event_jsonl(mid, now, "operator", msg)

        return _read_state(conn, mid)


def append_event_jsonl(matter_id: str, ts: str, actor: str, msg: str) -> None:
    """Append event to persistent data/logs/flightdeck_events.jsonl for debugging & inference."""
    try:
        log_dir = os.path.join(DATA_DIR, "logs")
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, "flightdeck_events.jsonl")
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": ts, "matter_id": matter_id, "actor": actor, "msg": msg}) + "\n")
    except Exception as _exc:
        print(f"[flightdeck-db] jsonl log write failed: {_exc}", flush=True)


def list_events(matter_id: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
    _ensure_initialized()
    lim = max(1, min(int(limit or 200), 2000))
    with get_conn() as conn:
        if matter_id:
            rows = conn.execute(
                "SELECT id, matter_id, ts, actor, msg FROM events WHERE matter_id = ? ORDER BY id DESC LIMIT ?",
                (matter_id, lim),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, matter_id, ts, actor, msg FROM events ORDER BY id DESC LIMIT ?",
                (lim,),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "matter_id": r["matter_id"],
                "ts": r["ts"],
                "actor": r["actor"],
                "msg": r["msg"],
            }
            for r in rows
        ]


def record_webhook(idem_key: str, payload_sha256: str, source: str, matter_id: Optional[str] = None) -> Dict[str, Any]:
    _ensure_initialized()
    now = utc_now()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT received_at FROM webhook_idempotency WHERE idempotency_key = ?", (idem_key,)
        ).fetchone()
        if existing:
            return {
                "status": "deduplicated",
                "idempotency_key": idem_key,
                "first_seen_at": existing["received_at"],
            }
        mid = matter_id
        if not mid:
            m = conn.execute("SELECT matter_id FROM matters ORDER BY updated_at DESC LIMIT 1").fetchone()
            mid = m["matter_id"]
        conn.execute(
            "INSERT INTO webhook_idempotency (idempotency_key, matter_id, payload_sha256, source, received_at) VALUES (?, ?, ?, ?, ?)",
            (idem_key, mid, payload_sha256, source, now),
        )
        conn.execute(
            "UPDATE matters SET webhook_queue_count = webhook_queue_count + 1, updated_at = ? WHERE matter_id = ?",
            (now, mid),
        )
        msg = f"Ingested idempotent payload ({idem_key[:10]}...) from {source}"
        conn.execute(
            "INSERT INTO events (matter_id, ts, actor, msg) VALUES (?, ?, 'webhook', ?)",
            (mid, now, msg),
        )
        append_event_jsonl(mid, now, "webhook", msg)
        q = conn.execute("SELECT webhook_queue_count FROM matters WHERE matter_id = ?", (mid,)).fetchone()
        return {
            "status": "accepted",
            "idempotency_key": idem_key,
            "matter_id": mid,
            "queue_depth": q["webhook_queue_count"] if q else 1,
        }
