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
import re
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


PAYMENT_TERMS_DAYS: Dict[str, int] = {
    "Due on Receipt": 0,
    "Net 15": 15,
    "Net 30": 30,
    "Net 45": 45,
}
VALID_PAYMENT_TERMS = ("Due on Receipt", "Net 15", "Net 30", "Net 45", "Custom")
VALID_DEPOSIT_TYPES = ("percent", "flat")


def _parse_iso_date(val: str) -> Optional[dt.date]:
    raw = str(val or "").strip()[:10]
    if not raw:
        return None
    try:
        return dt.date.fromisoformat(raw)
    except ValueError:
        return None


def calculate_due_date(issue_date: str, payment_terms: str, custom_due_date: str = "") -> str:
    """Calculate ISO YYYY-MM-DD due date from issue_date and payment_terms."""
    base = _parse_iso_date(issue_date) or dt.datetime.now(dt.timezone.utc).date()
    terms = str(payment_terms or "Net 15").strip()
    if terms == "Custom":
        parsed_custom = _parse_iso_date(custom_due_date)
        return parsed_custom.isoformat() if parsed_custom else base.isoformat()
    days = PAYMENT_TERMS_DAYS.get(terms, 15)
    return (base + dt.timedelta(days=days)).isoformat()


def normalize_line_item(raw: Dict[str, Any], sort_order: int = 0) -> Dict[str, Any]:
    """Sanitize and normalize a quote line item dict with deterministic line_total."""
    title = str(raw.get("title") or "").strip()[:200] or "Custom Line Item"
    category = str(raw.get("category") or "Services").strip()[:64] or "Services"
    unit_label = str(raw.get("unit_label") or "hrs").strip()[:32] or "hrs"
    try:
        quantity = max(0.0, float(raw.get("quantity", 1.0)))
    except (TypeError, ValueError):
        quantity = 1.0
    try:
        unit_rate = max(0.0, float(raw.get("unit_rate", 0.0)))
    except (TypeError, ValueError):
        unit_rate = 0.0
    taxable_raw = raw.get("taxable", True)
    if isinstance(taxable_raw, str):
        taxable = taxable_raw.strip().lower() not in ("0", "false", "no", "off")
    else:
        taxable = bool(taxable_raw)
    line_total = round(quantity * unit_rate, 2)
    return {
        "sort_order": int(raw.get("sort_order", sort_order)),
        "title": title,
        "category": category,
        "quantity": round(quantity, 4),
        "unit_label": unit_label,
        "unit_rate": round(unit_rate, 2),
        "taxable": taxable,
        "line_total": line_total,
    }


def default_line_items_for_entity(
    entity: str,
    breakdown: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Build editable line items from entity pricing profiles or a legacy quote_breakdown dict."""
    ent = str(entity or "SpatialOps")
    if ent == "FieldIT-WhiteLabel":
        ent = "FieldIT"

    if isinstance(breakdown, dict) and any(
        k in breakdown for k in ("design_hrs", "machine_hrs", "finish_hrs", "bom_usd")
    ):
        d = max(0.0, float(breakdown.get("design_hrs") or 0.0))
        m = max(0.0, float(breakdown.get("machine_hrs") or 0.0))
        f = max(0.0, float(breakdown.get("finish_hrs") or 0.0))
        b = max(0.0, float(breakdown.get("bom_usd") or 0.0))
        items: List[Dict[str, Any]] = []
        if ent == "SLCreations":
            if d > 0:
                items.append({"title": "CAD / Design", "category": "Engineering", "quantity": d, "unit_label": "hrs", "unit_rate": 75.0, "taxable": True})
            if m > 0:
                items.append({"title": "Laser / CNC Fabrication", "category": "Fabrication", "quantity": m, "unit_label": "hrs", "unit_rate": 40.0, "taxable": True})
            if f > 0:
                items.append({"title": "Finish & Assembly", "category": "Services", "quantity": f, "unit_label": "hrs", "unit_rate": 50.0, "taxable": True})
            if b > 0:
                items.append({"title": "Raw Materials (x1.40)", "category": "Materials", "quantity": 1.0, "unit_label": "lot", "unit_rate": round(b * 1.40, 2), "taxable": True})
        elif ent == "FieldIT":
            items.append({"title": "Field Dispatch / Roll Fee", "category": "Dispatch", "quantity": 1.0, "unit_label": "ea", "unit_rate": 95.0, "taxable": False})
            if d > 0:
                items.append({"title": "On-Site Technician Labor", "category": "Services", "quantity": d, "unit_label": "hrs", "unit_rate": 140.0, "taxable": False})
            if b > 0:
                items.append({"title": "Hardware & Cabling Parts (x1.20)", "category": "Materials", "quantity": 1.0, "unit_label": "lot", "unit_rate": round(b * 1.20, 2), "taxable": True})
        elif ent == "Defiant Fungi":
            if d > 0:
                items.append({"title": "Lab & Cultivation Prep", "category": "Cultivation", "quantity": d, "unit_label": "hrs", "unit_rate": 40.0, "taxable": False})
            if b > 0:
                items.append({"title": "Substrate & Spawn COGS (x2.50)", "category": "Materials", "quantity": 1.0, "unit_label": "kit", "unit_rate": round(b * 2.50, 2), "taxable": True})
        else:
            if d > 0:
                items.append({"title": "Principal Systems Engineering", "category": "Engineering", "quantity": d, "unit_label": "hrs", "unit_rate": 150.0, "taxable": True})
            if b > 0:
                items.append({"title": "Cloud & Hardware BOM (x1.15)", "category": "Materials", "quantity": 1.0, "unit_label": "lot", "unit_rate": round(b * 1.15, 2), "taxable": True})
        if items:
            return [normalize_line_item(it, idx) for idx, it in enumerate(items)]

    if ent == "SLCreations":
        seed = [
            {"title": "CAD / Design", "category": "Engineering", "quantity": 1.6, "unit_label": "hrs", "unit_rate": 75.0, "taxable": True},
            {"title": "Laser / CNC Fabrication", "category": "Fabrication", "quantity": 0.75, "unit_label": "hrs", "unit_rate": 40.0, "taxable": True},
            {"title": "Finish & Assembly", "category": "Services", "quantity": 0.70, "unit_label": "hrs", "unit_rate": 50.0, "taxable": True},
            {"title": "Raw Materials (x1.40)", "category": "Materials", "quantity": 1.0, "unit_label": "lot", "unit_rate": 35.0, "taxable": True},
        ]
    elif ent == "FieldIT":
        seed = [
            {"title": "Field Dispatch / Roll Fee", "category": "Dispatch", "quantity": 1.0, "unit_label": "ea", "unit_rate": 95.0, "taxable": False},
            {"title": "On-Site Technician Labor", "category": "Services", "quantity": 2.5, "unit_label": "hrs", "unit_rate": 140.0, "taxable": False},
            {"title": "Hardware & Cabling Parts (x1.20)", "category": "Materials", "quantity": 1.0, "unit_label": "lot", "unit_rate": 75.0, "taxable": True},
        ]
    elif ent == "Defiant Fungi":
        seed = [
            {"title": "Lab & Cultivation Prep", "category": "Cultivation", "quantity": 1.5, "unit_label": "hrs", "unit_rate": 40.0, "taxable": False},
            {"title": "Substrate & Spawn Batch (x2.50)", "category": "Materials", "quantity": 1.0, "unit_label": "kit", "unit_rate": 120.0, "taxable": True},
        ]
    else:
        seed = [
            {"title": "Telemetry Rig Pipeline Architecture", "category": "Engineering", "quantity": 24.0, "unit_label": "hrs", "unit_rate": 150.0, "taxable": True},
            {"title": "Edge Sensor Harness & Enclosure BOM", "category": "Materials", "quantity": 1.0, "unit_label": "lot", "unit_rate": 840.0, "taxable": True},
            {"title": "On-Site Commissioning & QA Sign-Off", "category": "Services", "quantity": 4.0, "unit_label": "hrs", "unit_rate": 90.0, "taxable": False},
        ]
    return [normalize_line_item(it, idx) for idx, it in enumerate(seed)]


def compute_quote_totals(
    line_items: List[Dict[str, Any]],
    pricing_tier: str = "PARTNER_25",
    overhead_floor_usd: float = 0.0,
    tax_rate_pct: float = 0.0,
    tax_exempt: bool = False,
    deposit_type: str = "percent",
    deposit_value: float = 0.0,
    fallback_full_usd: float = 0.0,
    issue_date: str = "",
    payment_terms: str = "Net 15",
    custom_due_date: str = "",
) -> Dict[str, Any]:
    """Deterministically compute subtotal, tier credit, tax, net total, deposit, and balance."""
    if line_items:
        subtotal = round(sum(round(max(0.0, float(it.get("quantity", 0.0))) * max(0.0, float(it.get("unit_rate", 0.0))), 2) for it in line_items), 2)
        raw_taxable = round(
            sum(
                round(max(0.0, float(it.get("quantity", 0.0))) * max(0.0, float(it.get("unit_rate", 0.0))), 2)
                for it in line_items
                if bool(it.get("taxable", True))
            ),
            2,
        )
    else:
        subtotal = round(max(0.0, float(fallback_full_usd or 0.0)), 2)
        raw_taxable = subtotal

    tier = str(pricing_tier or "PARTNER_25").strip().upper()
    floor = max(0.0, float(overhead_floor_usd or 0.0))
    if tier in ("FULL", "FULL_VALUE"):
        discounted_subtotal = subtotal
    elif tier in ("FF", "FF_50"):
        discounted_subtotal = round(subtotal * 0.50, 2)
    elif tier in ("OVERHEAD", "OVERHEAD_FLOOR"):
        discounted_subtotal = round(min(subtotal, floor) if subtotal > 0 else 0.0, 2)
    elif tier == "PILOT_ZERO":
        discounted_subtotal = 0.0
    else:
        discounted_subtotal = round(subtotal * 0.75, 2)

    tier_credit = max(0.0, round(subtotal - discounted_subtotal, 2))
    effective_tax_rate = 0.0 if tax_exempt else round(max(0.0, min(100.0, float(tax_rate_pct or 0.0))), 4)

    if tier == "PILOT_ZERO" or subtotal <= 0.0 or discounted_subtotal <= 0.0:
        taxable_amount = 0.0
        tax_amount = 0.0
        net_total = 0.0
        deposit_due = 0.0
        balance_due = 0.0
    else:
        discount_ratio = discounted_subtotal / subtotal
        taxable_amount = round(raw_taxable * discount_ratio, 2)
        tax_amount = round(taxable_amount * (effective_tax_rate / 100.0), 2)
        net_total = round(discounted_subtotal + tax_amount, 2)
        dep_type = str(deposit_type or "percent").strip().lower()
        dep_val = max(0.0, float(deposit_value or 0.0))
        if dep_type == "flat":
            deposit_due = round(min(net_total, dep_val), 2)
        else:
            deposit_due = round(net_total * (min(100.0, dep_val) / 100.0), 2)
        balance_due = round(max(0.0, net_total - deposit_due), 2)

    due_date = calculate_due_date(issue_date, payment_terms, custom_due_date)
    return {
        "subtotal": subtotal,
        "tier_credit": tier_credit,
        "discounted_subtotal": discounted_subtotal,
        "taxable_amount": taxable_amount,
        "effective_tax_rate_pct": effective_tax_rate,
        "tax_amount": tax_amount,
        "net_total": net_total,
        "deposit_due": deposit_due,
        "balance_due": balance_due,
        "line_item_count": len(line_items),
        "due_date": due_date,
    }


ALLOWED_ENTITIES = frozenset(ENTITY_PRICING_DEFAULTS.keys())
ALLOWED_STAGES = frozenset({"00", "01", "01b", "03-m1", "02", "02b", "02c", "03-m2", "04", "05"})
CANONICAL_MATTER_ID_RE = re.compile(r"^MAT-\d{8}-\d{3}$")


def validate_matter_id(matter_id: Any) -> str:
    if not isinstance(matter_id, str):
        raise ValueError("invalid_matter_id")
    mid = matter_id.strip()
    if not CANONICAL_MATTER_ID_RE.fullmatch(mid):
        raise ValueError(f"invalid_matter_id: {mid!r}")
    return mid
MATTER_SORT_CLAUSES: Dict[str, str] = {
    "updated_desc": "updated_at DESC",
    "updated_asc": "updated_at ASC",
    "quote_desc": "quote_usd DESC, updated_at DESC",
    "nickname_asc": "LOWER(CASE WHEN nickname != '' THEN nickname ELSE matter_id END) ASC, matter_id ASC",
    "stage_asc": "selected_stage ASC, updated_at DESC",
}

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
                    tax_rate_pct REAL NOT NULL DEFAULT 0.0,
                    tax_exempt INTEGER NOT NULL DEFAULT 0,
                    deposit_type TEXT NOT NULL DEFAULT 'percent',
                    deposit_value REAL NOT NULL DEFAULT 0.0,
                    payment_terms TEXT NOT NULL DEFAULT 'Net 15',
                    issue_date TEXT NOT NULL DEFAULT '',
                    due_date TEXT NOT NULL DEFAULT '',
                    client_name TEXT NOT NULL DEFAULT '',
                    client_company TEXT NOT NULL DEFAULT '',
                    client_email TEXT NOT NULL DEFAULT '',
                    client_address TEXT NOT NULL DEFAULT '',
                    archived INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS quote_line_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    matter_id TEXT NOT NULL,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    title TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'Services',
                    quantity REAL NOT NULL DEFAULT 1.0,
                    unit_label TEXT NOT NULL DEFAULT 'hrs',
                    unit_rate REAL NOT NULL DEFAULT 0.0,
                    taxable INTEGER NOT NULL DEFAULT 1,
                    line_total REAL NOT NULL DEFAULT 0.0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (matter_id) REFERENCES matters(matter_id) ON DELETE CASCADE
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
                CREATE INDEX IF NOT EXISTS idx_quote_line_items_matter_sort ON quote_line_items(matter_id, sort_order, id);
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
            for col_name, col_ddl in (
                ("tax_rate_pct", "REAL NOT NULL DEFAULT 0.0"),
                ("tax_exempt", "INTEGER NOT NULL DEFAULT 0"),
                ("deposit_type", "TEXT NOT NULL DEFAULT 'percent'"),
                ("deposit_value", "REAL NOT NULL DEFAULT 0.0"),
                ("payment_terms", "TEXT NOT NULL DEFAULT 'Net 15'"),
                ("issue_date", "TEXT NOT NULL DEFAULT ''"),
                ("due_date", "TEXT NOT NULL DEFAULT ''"),
                ("client_name", "TEXT NOT NULL DEFAULT ''"),
                ("client_company", "TEXT NOT NULL DEFAULT ''"),
                ("client_email", "TEXT NOT NULL DEFAULT ''"),
                ("client_address", "TEXT NOT NULL DEFAULT ''"),
                ("archived", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE matters ADD COLUMN {col_name} {col_ddl}")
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
    matter_id = validate_matter_id(matter_id)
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


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _parse_bool_filter(raw: Any, param_name: str) -> Optional[int]:
    if raw is None:
        return None
    if isinstance(raw, bool):
        return 1 if raw else 0
    s = str(raw).strip().lower()
    if s in ("", "all"):
        return None
    if s in ("true", "1", "yes"):
        return 1
    if s in ("false", "0", "no"):
        return 0
    raise ValueError(f"invalid_{param_name}")


def _parse_archived_filter(raw: Any) -> Optional[int]:
    """Return 0 (hide archived, default), 1 (archived only), or None (all)."""
    if raw is None:
        return 0
    if isinstance(raw, bool):
        return 1 if raw else 0
    s = str(raw).strip().lower()
    if s in ("", "false", "0", "no"):
        return 0
    if s in ("true", "1", "yes"):
        return 1
    if s == "all":
        return None
    raise ValueError("invalid_archived")


def query_matters(
    q: Optional[str] = None,
    entity: Optional[str] = None,
    stage: Optional[str] = None,
    isolated: Any = None,
    archived: Any = None,
    sort: Optional[str] = "updated_desc",
    limit: Any = None,
    offset: Any = None,
) -> Dict[str, Any]:
    """Query matters with parameterized filtering, allowlisted sorting, and pagination."""
    sort_key = (str(sort).strip().lower() if sort is not None and str(sort).strip() != "" else "updated_desc")
    if sort_key not in MATTER_SORT_CLAUSES:
        raise ValueError("invalid_sort")
    order_clause = MATTER_SORT_CLAUSES[sort_key]

    where_clauses: List[str] = []
    params: List[Any] = []

    if q is not None:
        q_str = str(q).strip()
        if q_str:
            like_val = f"%{_escape_like(q_str.lower())}%"
            where_clauses.append(
                "(LOWER(matter_id) LIKE ? ESCAPE '\\' OR LOWER(nickname) LIKE ? ESCAPE '\\' OR LOWER(intake_summary) LIKE ? ESCAPE '\\')"
            )
            params.extend([like_val, like_val, like_val])

    if entity is not None:
        ent_str = str(entity).strip()
        if ent_str and ent_str.lower() != "all":
            if ent_str not in ALLOWED_ENTITIES:
                raise ValueError("invalid_entity")
            where_clauses.append("entity = ?")
            params.append(ent_str)

    if stage is not None:
        stg_str = str(stage).strip().lower()
        if stg_str and stg_str != "all":
            if stg_str not in ALLOWED_STAGES:
                raise ValueError("invalid_stage")
            where_clauses.append("LOWER(selected_stage) = ?")
            params.append(stg_str)

    iso_val = _parse_bool_filter(isolated, "isolated")
    if iso_val is not None:
        where_clauses.append("isolated = ?")
        params.append(iso_val)

    arch_val = _parse_archived_filter(archived)
    if arch_val is not None:
        where_clauses.append("archived = ?")
        params.append(arch_val)

    limit_int: Optional[int] = None
    if limit is not None and str(limit).strip() != "":
        try:
            limit_int = int(limit)
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid_limit") from exc
        if limit_int < 1 or limit_int > 500:
            raise ValueError("invalid_limit")

    offset_int: Optional[int] = None
    if offset is not None and str(offset).strip() != "":
        try:
            offset_int = int(offset)
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid_offset") from exc
        if offset_int < 0:
            raise ValueError("invalid_offset")

    where_sql = (" WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

    _ensure_initialized()
    with get_conn() as conn:
        total_count = int(conn.execute("SELECT COUNT(*) AS c FROM matters").fetchone()["c"])
        filtered_count = int(
            conn.execute(f"SELECT COUNT(*) AS c FROM matters{where_sql}", params).fetchone()["c"]
        )
        sql = (
            "SELECT matter_id, nickname, intake_summary, revision, entity, isolated, "
            "selected_stage, frozen_release, archived, pricing_tier, full_value_usd, "
            f"overhead_floor_usd, quote_usd, updated_at FROM matters{where_sql} ORDER BY {order_clause}"
        )
        query_params = list(params)
        if limit_int is not None:
            sql += " LIMIT ?"
            query_params.append(limit_int)
            if offset_int is not None:
                sql += " OFFSET ?"
                query_params.append(offset_int)
        elif offset_int is not None:
            sql += " LIMIT -1 OFFSET ?"
            query_params.append(offset_int)

        rows = conn.execute(sql, query_params).fetchall()
        matters = [
            {
                "matter_id": r["matter_id"],
                "nickname": r["nickname"] or "",
                "intake_summary": r["intake_summary"] or "",
                "revision": r["revision"],
                "entity": r["entity"],
                "isolated": bool(r["isolated"]),
                "selectedStage": r["selected_stage"],
                "frozenRelease": bool(r["frozen_release"]),
                "archived": bool(r["archived"]),
                "pricing_tier": r["pricing_tier"],
                "full_value_usd": r["full_value_usd"],
                "overhead_floor_usd": r["overhead_floor_usd"],
                "quote_usd": r["quote_usd"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]
        return {
            "total_count": total_count,
            "filtered_count": filtered_count,
            "matters": matters,
        }


def list_matters(
    q: Optional[str] = None,
    entity: Optional[str] = None,
    stage: Optional[str] = None,
    isolated: Any = None,
    archived: Any = None,
    sort: Optional[str] = "updated_desc",
    limit: Any = None,
    offset: Any = None,
) -> List[Dict[str, Any]]:
    return query_matters(
        q=q,
        entity=entity,
        stage=stage,
        isolated=isolated,
        archived=archived,
        sort=sort,
        limit=limit,
        offset=offset,
    )["matters"]


def create_matter(
    matter_id: str,
    entity: str = "SpatialOps",
    isolated: bool = True,
    selected_stage: str = "00",
    nickname: str = "",
    intake_summary: str = "",
) -> Dict[str, Any]:
    mid = validate_matter_id(matter_id)
    _ensure_initialized()
    now = utc_now()
    with get_conn() as conn:
        seed_matter(
            conn,
            mid,
            entity,
            isolated,
            now,
            selected_stage=selected_stage,
            nickname=nickname,
            intake_summary=intake_summary,
        )
        return _read_state(conn, mid)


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


def _read_line_items(conn: sqlite3.Connection, matter_id: str) -> List[Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, matter_id, sort_order, title, category, quantity, unit_label, unit_rate, taxable, line_total, created_at, updated_at
        FROM quote_line_items
        WHERE matter_id = ?
        ORDER BY sort_order ASC, id ASC
        """,
        (matter_id,),
    ).fetchall()
    return [
        {
            "id": r["id"],
            "matter_id": r["matter_id"],
            "sort_order": r["sort_order"],
            "title": r["title"],
            "category": r["category"],
            "quantity": float(r["quantity"]),
            "unit_label": r["unit_label"],
            "unit_rate": float(r["unit_rate"]),
            "taxable": bool(r["taxable"]),
            "line_total": float(r["line_total"]),
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]


def _replace_line_items_conn(
    conn: sqlite3.Connection,
    matter_id: str,
    items: List[Dict[str, Any]],
    now: str,
) -> List[Dict[str, Any]]:
    conn.execute("DELETE FROM quote_line_items WHERE matter_id = ?", (matter_id,))
    for idx, raw in enumerate(items):
        if not isinstance(raw, dict):
            continue
        norm = normalize_line_item(raw, sort_order=idx)
        conn.execute(
            """
            INSERT INTO quote_line_items (
                matter_id, sort_order, title, category, quantity, unit_label,
                unit_rate, taxable, line_total, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                matter_id,
                idx,
                norm["title"],
                norm["category"],
                norm["quantity"],
                norm["unit_label"],
                norm["unit_rate"],
                1 if norm["taxable"] else 0,
                norm["line_total"],
                now,
                now,
            ),
        )
    return _read_line_items(conn, matter_id)


def list_quote_line_items(matter_id: str) -> List[Dict[str, Any]]:
    _ensure_initialized()
    with get_conn() as conn:
        return _read_line_items(conn, matter_id)


def replace_quote_line_items(matter_id: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    _ensure_initialized()
    now = utc_now()
    with get_conn() as conn:
        return _replace_line_items_conn(conn, matter_id, items, now)


def add_quote_line_item(matter_id: str, item: Dict[str, Any]) -> Dict[str, Any]:
    _ensure_initialized()
    now = utc_now()
    with get_conn() as conn:
        max_row = conn.execute(
            "SELECT COALESCE(MAX(sort_order), -1) AS m FROM quote_line_items WHERE matter_id = ?",
            (matter_id,),
        ).fetchone()
        next_sort = int(max_row["m"]) + 1 if max_row else 0
        norm = normalize_line_item(item, sort_order=next_sort)
        cur = conn.execute(
            """
            INSERT INTO quote_line_items (
                matter_id, sort_order, title, category, quantity, unit_label,
                unit_rate, taxable, line_total, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                matter_id,
                norm["sort_order"],
                norm["title"],
                norm["category"],
                norm["quantity"],
                norm["unit_label"],
                norm["unit_rate"],
                1 if norm["taxable"] else 0,
                norm["line_total"],
                now,
                now,
            ),
        )
        new_id = cur.lastrowid
        row = conn.execute("SELECT * FROM quote_line_items WHERE id = ?", (new_id,)).fetchone()
        return {
            "id": row["id"],
            "matter_id": row["matter_id"],
            "sort_order": row["sort_order"],
            "title": row["title"],
            "category": row["category"],
            "quantity": float(row["quantity"]),
            "unit_label": row["unit_label"],
            "unit_rate": float(row["unit_rate"]),
            "taxable": bool(row["taxable"]),
            "line_total": float(row["line_total"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }


def update_quote_line_item(matter_id: str, item_id: int, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    _ensure_initialized()
    now = utc_now()
    with get_conn() as conn:
        cur_row = conn.execute(
            "SELECT * FROM quote_line_items WHERE id = ? AND matter_id = ?",
            (int(item_id), matter_id),
        ).fetchone()
        if not cur_row:
            return None
        merged = {
            "sort_order": patch.get("sort_order", cur_row["sort_order"]),
            "title": patch.get("title", cur_row["title"]),
            "category": patch.get("category", cur_row["category"]),
            "quantity": patch.get("quantity", cur_row["quantity"]),
            "unit_label": patch.get("unit_label", cur_row["unit_label"]),
            "unit_rate": patch.get("unit_rate", cur_row["unit_rate"]),
            "taxable": patch.get("taxable", bool(cur_row["taxable"])),
        }
        norm = normalize_line_item(merged, sort_order=int(merged["sort_order"]))
        conn.execute(
            """
            UPDATE quote_line_items
            SET sort_order = ?, title = ?, category = ?, quantity = ?, unit_label = ?,
                unit_rate = ?, taxable = ?, line_total = ?, updated_at = ?
            WHERE id = ? AND matter_id = ?
            """,
            (
                norm["sort_order"],
                norm["title"],
                norm["category"],
                norm["quantity"],
                norm["unit_label"],
                norm["unit_rate"],
                1 if norm["taxable"] else 0,
                norm["line_total"],
                now,
                int(item_id),
                matter_id,
            ),
        )
        row = conn.execute("SELECT * FROM quote_line_items WHERE id = ?", (int(item_id),)).fetchone()
        return {
            "id": row["id"],
            "matter_id": row["matter_id"],
            "sort_order": row["sort_order"],
            "title": row["title"],
            "category": row["category"],
            "quantity": float(row["quantity"]),
            "unit_label": row["unit_label"],
            "unit_rate": float(row["unit_rate"]),
            "taxable": bool(row["taxable"]),
            "line_total": float(row["line_total"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }


def delete_quote_line_item(matter_id: str, item_id: int) -> bool:
    _ensure_initialized()
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM quote_line_items WHERE id = ? AND matter_id = ?",
            (int(item_id), matter_id),
        )
        return cur.rowcount > 0


def reorder_quote_line_items(matter_id: str, ordered_ids: List[int]) -> List[Dict[str, Any]]:
    _ensure_initialized()
    now = utc_now()
    with get_conn() as conn:
        for idx, raw_id in enumerate(ordered_ids):
            conn.execute(
                "UPDATE quote_line_items SET sort_order = ?, updated_at = ? WHERE id = ? AND matter_id = ?",
                (idx, now, int(raw_id), matter_id),
            )
        return _read_line_items(conn, matter_id)


def save_quote_bundle(matter_id: Optional[str], body: Dict[str, Any]) -> Dict[str, Any]:
    """Atomically persist line items, commercial terms, Bill-To fields, and recomputed totals."""
    _ensure_initialized()
    now = utc_now()
    with get_conn() as conn:
        if matter_id:
            m = conn.execute("SELECT * FROM matters WHERE matter_id = ?", (matter_id,)).fetchone()
        else:
            m = conn.execute("SELECT * FROM matters ORDER BY updated_at DESC LIMIT 1").fetchone()
        if not m:
            raise LookupError("matter_not_found")
        mid = m["matter_id"]

        if isinstance(body.get("line_items"), list):
            items = _replace_line_items_conn(conn, mid, body["line_items"], now)
        elif isinstance(body.get("quote_line_items"), list):
            items = _replace_line_items_conn(conn, mid, body["quote_line_items"], now)
        else:
            items = _read_line_items(conn, mid)

        tier = str(body.get("pricing_tier") or m["pricing_tier"] or "PARTNER_25").strip()
        overhead_floor = (
            float(body["overhead_floor_usd"])
            if body.get("overhead_floor_usd") is not None
            else float(m["overhead_floor_usd"] or 0.0)
        )
        tax_rate_pct = (
            round(max(0.0, min(100.0, float(body["tax_rate_pct"] or 0.0))), 4)
            if "tax_rate_pct" in body
            else float(m["tax_rate_pct"] or 0.0)
        )
        tax_exempt = bool(body["tax_exempt"]) if "tax_exempt" in body else bool(m["tax_exempt"])
        dep_type_raw = str(body.get("deposit_type") or m["deposit_type"] or "percent").strip().lower()
        deposit_type = dep_type_raw if dep_type_raw in VALID_DEPOSIT_TYPES else "percent"
        deposit_value = (
            round(max(0.0, float(body["deposit_value"] or 0.0)), 2)
            if "deposit_value" in body
            else float(m["deposit_value"] or 0.0)
        )
        terms_raw = str(body.get("payment_terms") or m["payment_terms"] or "Net 15").strip()
        payment_terms = terms_raw if terms_raw in VALID_PAYMENT_TERMS else "Net 15"
        issue_date = str(
            body["issue_date"] if "issue_date" in body else (m["issue_date"] or (m["created_at"][:10] if m["created_at"] else now[:10]))
        ).strip()[:10] or now[:10]
        raw_due = str(body["due_date"] if "due_date" in body else (m["due_date"] or "")).strip()[:10]
        due_date = calculate_due_date(issue_date, payment_terms, raw_due)

        client_name = str(body["client_name"] if "client_name" in body else (m["client_name"] or "")).strip()[:160]
        client_company = str(body["client_company"] if "client_company" in body else (m["client_company"] or "")).strip()[:160]
        client_email = str(body["client_email"] if "client_email" in body else (m["client_email"] or "")).strip()[:160]
        client_address = str(body["client_address"] if "client_address" in body else (m["client_address"] or "")).strip()[:320]

        fallback_full = float(body["full_value_usd"]) if body.get("full_value_usd") is not None else float(m["full_value_usd"] or 0.0)
        totals = compute_quote_totals(
            line_items=items,
            pricing_tier=tier,
            overhead_floor_usd=overhead_floor,
            tax_rate_pct=tax_rate_pct,
            tax_exempt=tax_exempt,
            deposit_type=deposit_type,
            deposit_value=deposit_value,
            fallback_full_usd=fallback_full,
            issue_date=issue_date,
            payment_terms=payment_terms,
            custom_due_date=due_date,
        )

        full_val = totals["subtotal"] if items else fallback_full
        if overhead_floor > full_val and full_val > 0:
            overhead_floor = round(min(overhead_floor, full_val), 2)

        conn.execute(
            """
            UPDATE matters
            SET pricing_tier = ?, full_value_usd = ?, overhead_floor_usd = ?, quote_usd = ?,
                tax_rate_pct = ?, tax_exempt = ?, deposit_type = ?, deposit_value = ?,
                payment_terms = ?, issue_date = ?, due_date = ?,
                client_name = ?, client_company = ?, client_email = ?, client_address = ?,
                updated_at = ?
            WHERE matter_id = ?
            """,
            (
                tier,
                full_val,
                overhead_floor,
                totals["net_total"],
                tax_rate_pct,
                1 if tax_exempt else 0,
                deposit_type,
                deposit_value,
                payment_terms,
                issue_date,
                totals["due_date"],
                client_name,
                client_company,
                client_email,
                client_address,
                now,
                mid,
            ),
        )

        event_msg = body.get("event")
        if isinstance(event_msg, str) and event_msg.strip():
            msg = event_msg.strip()[:240]
            conn.execute(
                "INSERT INTO events (matter_id, ts, actor, msg) VALUES (?, ?, 'operator', ?)",
                (mid, now, msg),
            )
            append_event_jsonl(mid, now, "operator", msg)

        return _read_state(conn, mid)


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
    line_items = _read_line_items(conn, mid)

    issue_date = m["issue_date"] or (m["created_at"][:10] if m["created_at"] else utc_now()[:10])
    payment_terms = m["payment_terms"] or "Net 15"
    due_date = m["due_date"] or calculate_due_date(issue_date, payment_terms)
    tax_rate_pct = float(m["tax_rate_pct"] or 0.0)
    tax_exempt = bool(m["tax_exempt"])
    deposit_type = m["deposit_type"] or "percent"
    deposit_value = float(m["deposit_value"] or 0.0)

    quote_totals = compute_quote_totals(
        line_items=line_items,
        pricing_tier=m["pricing_tier"],
        overhead_floor_usd=float(m["overhead_floor_usd"] or 0.0),
        tax_rate_pct=tax_rate_pct,
        tax_exempt=tax_exempt,
        deposit_type=deposit_type,
        deposit_value=deposit_value,
        fallback_full_usd=float(m["full_value_usd"] or 0.0),
        issue_date=issue_date,
        payment_terms=payment_terms,
        custom_due_date=due_date,
    )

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
        "archived": bool(m["archived"]),
        "pricing_tier": m["pricing_tier"],
        "full_value_usd": m["full_value_usd"],
        "overhead_floor_usd": m["overhead_floor_usd"],
        "quote_usd": m["quote_usd"],
        "quote_breakdown": m["quote_breakdown"] or "",
        "quote_line_items": line_items,
        "tax_rate_pct": tax_rate_pct,
        "tax_exempt": tax_exempt,
        "deposit_type": deposit_type,
        "deposit_value": deposit_value,
        "payment_terms": payment_terms,
        "issue_date": issue_date,
        "due_date": due_date,
        "client_name": m["client_name"] or "",
        "client_company": m["client_company"] or "",
        "client_email": m["client_email"] or "",
        "client_address": m["client_address"] or "",
        "quote_totals": quote_totals,
        "webhookQueueCount": m["webhook_queue_count"],
        "idempotencyLocked": bool(m["idempotency_locked"]),
        "gates": gates,
        "triage": triage,
        "events": events,
        "created_at": m["created_at"],
        "updated_at": m["updated_at"],
        "storage": "sqlite-wal",
    }


def get_matter(matter_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """Look up an exact matter row by matter_id without creating a DB or falling back to another row."""
    mid = str(matter_id or "").strip()
    if not mid:
        return None
    if not os.path.isfile(DB_PATH):
        return None
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT matter_id, nickname, intake_summary, revision, entity, isolated, "
            "selected_stage, frozen_release, archived, pricing_tier, full_value_usd, "
            "overhead_floor_usd, quote_usd, created_at, updated_at "
            "FROM matters WHERE matter_id = ?",
            (mid,),
        ).fetchone()
        if not row:
            return None
        return {
            "matter_id": row["matter_id"],
            "nickname": row["nickname"] or "",
            "intake_summary": row["intake_summary"] or "",
            "revision": row["revision"],
            "entity": row["entity"],
            "isolated": bool(row["isolated"]),
            "selectedStage": row["selected_stage"],
            "frozenRelease": bool(row["frozen_release"]),
            "archived": bool(row["archived"]),
            "pricing_tier": row["pricing_tier"],
            "full_value_usd": row["full_value_usd"],
            "overhead_floor_usd": row["overhead_floor_usd"],
            "quote_usd": row["quote_usd"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
    finally:
        conn.close()


def get_state(matter_id: Optional[str] = None) -> Dict[str, Any]:
    _ensure_initialized()
    with get_conn() as conn:
        return _read_state(conn, matter_id)


def update_state(body: Dict[str, Any]) -> Dict[str, Any]:
    raw_mid = body.get("matter_id")
    if raw_mid is None or (isinstance(raw_mid, str) and raw_mid.strip() == ""):
        mid: Optional[str] = None
    else:
        mid = validate_matter_id(raw_mid)
    _ensure_initialized()
    now = utc_now()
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
            "revision": ("revision", lambda v: re.sub(r"[\x00-\x1f\x7f]", "", str(v or "")).strip() or "v1.1"),
            "isolated": ("isolated", lambda v: 1 if v else 0),
            "selectedStage": ("selected_stage", str),
            "frozenRelease": ("frozen_release", lambda v: 1 if v else 0),
            "archived": ("archived", lambda v: 1 if v else 0),
            "pricing_tier": ("pricing_tier", str),
            "full_value_usd": ("full_value_usd", float),
            "overhead_floor_usd": ("overhead_floor_usd", float),
            "quote_usd": ("quote_usd", float),
            "quote_breakdown": ("quote_breakdown", lambda v: json.dumps(v) if isinstance(v, dict) else str(v)),
            "tax_rate_pct": ("tax_rate_pct", lambda v: round(max(0.0, min(100.0, float(v or 0.0))), 4)),
            "tax_exempt": ("tax_exempt", lambda v: 1 if v else 0),
            "deposit_type": ("deposit_type", lambda v: str(v or "percent").strip().lower() if str(v or "percent").strip().lower() in VALID_DEPOSIT_TYPES else "percent"),
            "deposit_value": ("deposit_value", lambda v: round(max(0.0, float(v or 0.0)), 2)),
            "payment_terms": ("payment_terms", lambda v: str(v or "Net 15").strip() if str(v or "Net 15").strip() in VALID_PAYMENT_TERMS else "Net 15"),
            "issue_date": ("issue_date", lambda v: str(v or "").strip()[:10]),
            "due_date": ("due_date", lambda v: str(v or "").strip()[:10]),
            "client_name": ("client_name", lambda v: str(v or "").strip()[:160]),
            "client_company": ("client_company", lambda v: str(v or "").strip()[:160]),
            "client_email": ("client_email", lambda v: str(v or "").strip()[:160]),
            "client_address": ("client_address", lambda v: str(v or "").strip()[:320]),
        }
        for key, (col, cast) in mapping.items():
            if key in body:
                updates.append(f"{col} = ?")
                params.append(cast(body[key]))
        updates.append("updated_at = ?")
        params.append(now)
        params.append(mid)
        conn.execute(f"UPDATE matters SET {', '.join(updates)} WHERE matter_id = ?", params)

        if isinstance(body.get("quote_line_items"), list):
            _replace_line_items_conn(conn, mid, body["quote_line_items"], now)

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
