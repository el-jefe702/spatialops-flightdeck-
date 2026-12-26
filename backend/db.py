#!/usr/bin/env python3
"""
SpatialOps Flight Deck — SQLite WAL Matter & Telemetry Store (data/flightdeck.db)
Replaces single-matter JSON state with persistent multi-matter tables and durable webhook idempotency.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import threading
from contextlib import contextmanager
from dataclasses import dataclass
import urllib.parse
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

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
    "02": "PENDING",
    "02c": "PENDING",
    "03-m2": "PENDING",
    "04": "PENDING",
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
INTERNAL_TENANT_ID = "internal"
INTERNAL_ENTITIES = frozenset({"SpatialOps", "SLCreations", "Defiant Fungi"})
DEFAULT_MATTER_ID = "MAT-20261216-001"
ALLOWED_STAGES = frozenset({"00", "01", "01b", "03-m1", "02", "02b", "02c", "03-m2", "04", "05"})
VALID_ROLES = frozenset({"internal_admin", "tenant_operator", "tenant_viewer"})
CANONICAL_MATTER_ID_RE = re.compile(r"^MAT-\d{8}-\d{3}$")
TENANT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
TENANT_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
RESERVED_TENANT_SLUGS = frozenset({
    "spatialops",
    "slcreations",
    "defiantfungi",
    "defiant-fungi",
    "www",
    "api",
    "admin",
    "internal",
    "default",
    "localhost",
    "root",
    "system",
})


def validate_tenant_slug(slug: Any) -> str:
    """Validate and normalize a tenant subdomain slug (fail-closed)."""
    if not isinstance(slug, str):
        raise ValueError("invalid_tenant_slug")
    norm = slug.strip().lower()
    if not TENANT_SLUG_RE.fullmatch(norm):
        raise ValueError(f"invalid_tenant_slug: {slug!r}")
    if norm in RESERVED_TENANT_SLUGS or any(
        mark in norm for mark in ("spatialops", "slcreations", "defiant")
    ):
        raise ValueError(f"reserved_tenant_slug: {norm!r}")
    return norm


def validate_matter_id(matter_id: Any) -> str:
    if not isinstance(matter_id, str):
        raise ValueError("invalid_matter_id")
    mid = matter_id.strip()
    if not CANONICAL_MATTER_ID_RE.fullmatch(mid):
        raise ValueError(f"invalid_matter_id: {mid!r}")
    return mid


def is_valid_tenant_id(tenant_id: Any) -> bool:
    if not isinstance(tenant_id, str):
        return False
    return bool(TENANT_ID_RE.fullmatch(tenant_id.strip()))


def validate_tenant_id(tenant_id: Any) -> str:
    if tenant_id is None:
        raise ValueError("missing_tenant_id")
    if not isinstance(tenant_id, str):
        raise ValueError("invalid_tenant_id")
    tid = tenant_id.strip()
    if not tid:
        raise ValueError("missing_tenant_id")
    if not TENANT_ID_RE.fullmatch(tid):
        raise ValueError(f"invalid_tenant_id: {tid!r}")
    return tid


def _get_header_ci(headers: Any, name: str) -> str:
    if headers is None:
        return ""
    val = headers.get(name)
    if val is not None:
        return str(val).strip()
    target = name.lower()
    if hasattr(headers, "items"):
        for k, v in headers.items():
            if str(k).lower() == target and v is not None:
                return str(v).strip()
    return ""


def resolve_request_tenant_id(
    handler: Any,
    *,
    query: Optional[Dict[str, List[str]]] = None,
    body: Optional[Dict[str, Any]] = None,
) -> str:
    """Resolve and validate tenant_id from request context, header, query string, or body.

    Fails closed when tenant_id is omitted, invalid, or inconsistent across sources.
    Never defaults to 'internal'.
    """
    candidates: List[str] = []

    principal = get_handler_principal(handler)
    if not principal.is_admin() and principal.tenant_id:
        candidates.append(principal.tenant_id)

    attr_tid = getattr(handler, "tenant_id", None)
    if attr_tid is not None and str(attr_tid).strip() != "":
        candidates.append(str(attr_tid))

    hdr_tid = _get_header_ci(getattr(handler, "headers", None), "X-Tenant-Id")
    if hdr_tid != "":
        candidates.append(hdr_tid)

    qs = query
    if qs is None:
        raw_path = getattr(handler, "path", "") or ""
        if "?" in raw_path:
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(raw_path).query)
    if isinstance(qs, dict):
        q_vals = qs.get("tenant_id")
        if q_vals and q_vals[0] is not None and str(q_vals[0]).strip() != "":
            candidates.append(str(q_vals[0]))

    if isinstance(body, dict) and "tenant_id" in body and body.get("tenant_id") is not None:
        raw_body_tid = body.get("tenant_id")
        if not isinstance(raw_body_tid, str) or raw_body_tid.strip() != "":
            candidates.append(raw_body_tid)  # type: ignore[arg-type]

    if not candidates:
        raise ValueError("missing_tenant_id")

    validated = [validate_tenant_id(c) for c in candidates]
    if len(set(validated)) > 1:
        raise ValueError("tenant_id_mismatch")
    return validated[0]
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

DEFAULT_BILLING_PLANS: List[Dict[str, Any]] = [
    {
        "plan_code": "starter",
        "display_name": "FieldIT Starter",
        "monthly_price_usd": 49.0,
        "stripe_price_id": "",
        "max_matters": 10,
        "max_compiles_per_month": 30,
        "features": [
            "Up to 10 active FieldIT matters",
            "30 Typst PDF compiles / month",
            "White-label deliverables (no parent marks)",
            "Offline-first SQLite entitlement cache",
        ],
    },
    {
        "plan_code": "pro",
        "display_name": "FieldIT Pro",
        "monthly_price_usd": 149.0,
        "stripe_price_id": "",
        "max_matters": 50,
        "max_compiles_per_month": 200,
        "features": [
            "Up to 50 active FieldIT matters",
            "200 Typst PDF compiles / month",
            "Automated Stripe dunning & 72h grace window",
            "White-label + parametric CAD pipeline",
        ],
    },
    {
        "plan_code": "enterprise",
        "display_name": "FieldIT Enterprise",
        "monthly_price_usd": 399.0,
        "stripe_price_id": "",
        "max_matters": 500,
        "max_compiles_per_month": 2000,
        "features": [
            "Up to 500 active FieldIT matters",
            "2,000 Typst PDF compiles / month",
            "Self-serve Stripe Customer Portal",
            "Dedicated SLA & multi-tech dispatch seats",
        ],
    },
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


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        yield conn
        conn.commit()
    except BaseException:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def ensure_tenant(
    conn: sqlite3.Connection,
    tenant_id: str,
    now: Optional[str] = None,
    display_name: str = "",
) -> str:
    tid = validate_tenant_id(tenant_id)
    ts = now or utc_now()
    conn.execute(
        "INSERT OR IGNORE INTO tenants (tenant_id, display_name, created_at) VALUES (?, ?, ?)",
        (tid, display_name or tid, ts),
    )
    return tid


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    if not _table_exists(conn, table_name):
        return set()
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}


def _migrate_legacy_tables_to_tenant_schema(conn: sqlite3.Connection) -> None:
    """Idempotently migrate legacy single-tenant tables to tenant_id-partitioned schema.

    Backfills existing SpatialOps, SLCreations, Defiant Fungi (and any legacy unpartitioned)
    rows into tenant_id = 'internal' without losing any rows or dependent records.
    """
    legacy_tables = [
        t
        for t in ("matters", "quote_line_items", "stage_gates", "triage_items", "webhook_idempotency", "events")
        if _table_exists(conn, t) and "tenant_id" not in _table_columns(conn, t)
    ]
    if not legacy_tables:
        return

    now = utc_now()
    # Ensure legacy matters table has all historical columns before rebuilding
    if _table_exists(conn, "matters"):
        m_cols = _table_columns(conn, "matters")
        if "nickname" not in m_cols:
            conn.execute("ALTER TABLE matters ADD COLUMN nickname TEXT NOT NULL DEFAULT ''")
        if "intake_summary" not in m_cols:
            conn.execute("ALTER TABLE matters ADD COLUMN intake_summary TEXT NOT NULL DEFAULT ''")
        if "full_value_usd" not in m_cols:
            conn.execute("ALTER TABLE matters ADD COLUMN full_value_usd REAL NOT NULL DEFAULT 4800.0")
        if "overhead_floor_usd" not in m_cols:
            conn.execute("ALTER TABLE matters ADD COLUMN overhead_floor_usd REAL NOT NULL DEFAULT 1420.0")
        if "quote_breakdown" not in m_cols:
            conn.execute("ALTER TABLE matters ADD COLUMN quote_breakdown TEXT NOT NULL DEFAULT ''")
        if "discovery_json" not in m_cols:
            conn.execute("ALTER TABLE matters ADD COLUMN discovery_json TEXT NOT NULL DEFAULT ''")
        if "archived" not in m_cols:
            conn.execute("ALTER TABLE matters ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")

    # Commit any implicit transaction before changing PRAGMA foreign_keys
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF;")
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tenants (
                tenant_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT OR IGNORE INTO tenants (tenant_id, display_name, created_at) VALUES (?, ?, ?)",
            (INTERNAL_TENANT_ID, "Internal Avenues", now),
        )

        if "matters" in legacy_tables:
            conn.execute(
                """
                CREATE TABLE matters_new (
                    tenant_id TEXT NOT NULL,
                    matter_id TEXT NOT NULL,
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
                    cad_archetype TEXT NOT NULL DEFAULT '',
                    archived INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, matter_id),
                    FOREIGN KEY (tenant_id) REFERENCES tenants(tenant_id) ON DELETE CASCADE
                )
                """
            )
            legacy_matter_cols = _table_columns(conn, "matters")
            copy_cols = [
                c
                for c in (
                    "matter_id",
                    "revision",
                    "entity",
                    "isolated",
                    "selected_stage",
                    "frozen_release",
                    "pricing_tier",
                    "full_value_usd",
                    "overhead_floor_usd",
                    "quote_usd",
                    "quote_breakdown",
                    "webhook_queue_count",
                    "idempotency_locked",
                    "nickname",
                    "intake_summary",
                    "discovery_json",
                    "tax_rate_pct",
                    "tax_exempt",
                    "deposit_type",
                    "deposit_value",
                    "payment_terms",
                    "issue_date",
                    "due_date",
                    "client_name",
                    "client_company",
                    "client_email",
                    "client_address",
                    "cad_archetype",
                    "archived",
                    "created_at",
                    "updated_at",
                )
                if c in legacy_matter_cols
            ]
            cols_sql = ", ".join(copy_cols)
            entity_expr = (
                "CASE WHEN entity IN ('SpatialOps', 'SLCreations', 'Defiant Fungi') THEN 'internal' ELSE 'internal' END"
                if "entity" in legacy_matter_cols
                else "'internal'"
            )
            conn.execute(
                f"INSERT INTO matters_new (tenant_id, {cols_sql}) "
                f"SELECT {entity_expr} AS tenant_id, {cols_sql} FROM matters"
            )
            conn.execute("DROP TABLE matters")
            conn.execute("ALTER TABLE matters_new RENAME TO matters")

        if "quote_line_items" in legacy_tables:
            conn.execute(
                """
                CREATE TABLE quote_line_items_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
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
                    FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
                )
                """
            )
            conn.execute(
                """
                INSERT INTO quote_line_items_new (
                    id, tenant_id, matter_id, sort_order, title, category, quantity,
                    unit_label, unit_rate, taxable, line_total, created_at, updated_at
                )
                SELECT
                    ql.id,
                    COALESCE((SELECT m.tenant_id FROM matters m WHERE m.matter_id = ql.matter_id LIMIT 1), 'internal'),
                    ql.matter_id, ql.sort_order, ql.title, ql.category, ql.quantity,
                    ql.unit_label, ql.unit_rate, ql.taxable, ql.line_total, ql.created_at, ql.updated_at
                FROM quote_line_items ql
                """
            )
            conn.execute("DROP TABLE quote_line_items")
            conn.execute("ALTER TABLE quote_line_items_new RENAME TO quote_line_items")

        if "stage_gates" in legacy_tables:
            conn.execute(
                """
                CREATE TABLE stage_gates_new (
                    tenant_id TEXT NOT NULL,
                    matter_id TEXT NOT NULL,
                    stage_code TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, matter_id, stage_code),
                    FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
                )
                """
            )
            conn.execute(
                """
                INSERT INTO stage_gates_new (tenant_id, matter_id, stage_code, verdict, updated_at)
                SELECT
                    COALESCE((SELECT m.tenant_id FROM matters m WHERE m.matter_id = sg.matter_id LIMIT 1), 'internal'),
                    sg.matter_id, sg.stage_code, sg.verdict, sg.updated_at
                FROM stage_gates sg
                """
            )
            conn.execute("DROP TABLE stage_gates")
            conn.execute("ALTER TABLE stage_gates_new RENAME TO stage_gates")

        if "triage_items" in legacy_tables:
            conn.execute(
                """
                CREATE TABLE triage_items_new (
                    tenant_id TEXT NOT NULL,
                    id TEXT NOT NULL,
                    matter_id TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    title TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    status TEXT NOT NULL,
                    resolved_at TEXT,
                    PRIMARY KEY (tenant_id, id),
                    FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
                )
                """
            )
            conn.execute(
                """
                INSERT INTO triage_items_new (tenant_id, id, matter_id, priority, title, detail, status, resolved_at)
                SELECT
                    COALESCE((SELECT m.tenant_id FROM matters m WHERE m.matter_id = ti.matter_id LIMIT 1), 'internal'),
                    ti.id, ti.matter_id, ti.priority, ti.title, ti.detail, ti.status, ti.resolved_at
                FROM triage_items ti
                """
            )
            conn.execute("DROP TABLE triage_items")
            conn.execute("ALTER TABLE triage_items_new RENAME TO triage_items")

        if "webhook_idempotency" in legacy_tables:
            conn.execute(
                """
                CREATE TABLE webhook_idempotency_new (
                    tenant_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    matter_id TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'n8n',
                    received_at TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, idempotency_key),
                    FOREIGN KEY (tenant_id) REFERENCES tenants(tenant_id) ON DELETE CASCADE,
                    FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
                )
                """
            )
            conn.execute(
                """
                INSERT INTO webhook_idempotency_new (tenant_id, idempotency_key, matter_id, payload_sha256, source, received_at)
                SELECT
                    COALESCE((SELECT m.tenant_id FROM matters m WHERE m.matter_id = wi.matter_id LIMIT 1), 'internal'),
                    wi.idempotency_key, wi.matter_id, wi.payload_sha256, wi.source, wi.received_at
                FROM webhook_idempotency wi
                INNER JOIN matters m ON m.matter_id = wi.matter_id
                """
            )
            conn.execute("DROP TABLE webhook_idempotency")
            conn.execute("ALTER TABLE webhook_idempotency_new RENAME TO webhook_idempotency")

        if "events" in legacy_tables:
            conn.execute(
                """
                CREATE TABLE events_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
                    matter_id TEXT NOT NULL,
                    ts TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    msg TEXT NOT NULL,
                    FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
                )
                """
            )
            conn.execute(
                """
                INSERT INTO events_new (id, tenant_id, matter_id, ts, actor, msg)
                SELECT
                    ev.id,
                    COALESCE((SELECT m.tenant_id FROM matters m WHERE m.matter_id = ev.matter_id LIMIT 1), 'internal'),
                    ev.matter_id, ev.ts, ev.actor, ev.msg
                FROM events ev
                """
            )
            conn.execute("DROP TABLE events")
            conn.execute("ALTER TABLE events_new RENAME TO events")

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON;")


def init_db() -> None:
    db_key = os.path.abspath(DB_PATH)
    with _INIT_LOCK:
        with get_conn() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            _migrate_legacy_tables_to_tenant_schema(conn)
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tenants (
                    tenant_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tenant_sequences (
                    tenant_id TEXT NOT NULL,
                    seq_date TEXT NOT NULL,
                    last_seq INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (tenant_id, seq_date),
                    FOREIGN KEY (tenant_id) REFERENCES tenants(tenant_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS matters (
                    tenant_id TEXT NOT NULL,
                    matter_id TEXT NOT NULL,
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
                    cad_archetype TEXT NOT NULL DEFAULT '',
                    archived INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, matter_id),
                    FOREIGN KEY (tenant_id) REFERENCES tenants(tenant_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS quote_line_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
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
                    FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS stage_gates (
                    tenant_id TEXT NOT NULL,
                    matter_id TEXT NOT NULL,
                    stage_code TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, matter_id, stage_code),
                    FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS triage_items (
                    tenant_id TEXT NOT NULL,
                    id TEXT NOT NULL,
                    matter_id TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    title TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    status TEXT NOT NULL,
                    resolved_at TEXT,
                    PRIMARY KEY (tenant_id, id),
                    FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS webhook_idempotency (
                    tenant_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    matter_id TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'n8n',
                    received_at TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, idempotency_key),
                    FOREIGN KEY (tenant_id) REFERENCES tenants(tenant_id) ON DELETE CASCADE,
                    FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
                    matter_id TEXT NOT NULL,
                    ts TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    msg TEXT NOT NULL,
                    FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS tenant_api_keys (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    key_hash TEXT NOT NULL UNIQUE,
                    key_prefix TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'tenant_operator',
                    allowed_avenues TEXT NOT NULL DEFAULT '[]',
                    label TEXT NOT NULL DEFAULT '',
                    expires_at TEXT,
                    revoked INTEGER NOT NULL DEFAULT 0,
                    revoked_at TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS plans (
                    plan_code TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    monthly_price_usd REAL NOT NULL DEFAULT 0.0,
                    stripe_price_id TEXT NOT NULL DEFAULT '',
                    max_matters INTEGER NOT NULL DEFAULT 10,
                    max_compiles_per_month INTEGER NOT NULL DEFAULT 30,
                    features_json TEXT NOT NULL DEFAULT '[]',
                    active INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS subscriptions (
                    tenant_id TEXT PRIMARY KEY,
                    entity TEXT NOT NULL DEFAULT 'FieldIT',
                    plan_code TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'inactive',
                    stripe_customer_id TEXT NOT NULL DEFAULT '',
                    stripe_subscription_id TEXT NOT NULL DEFAULT '',
                    current_period_end TEXT NOT NULL DEFAULT '',
                    grace_until TEXT NOT NULL DEFAULT '',
                    cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
                    last_synced_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (plan_code) REFERENCES plans(plan_code)
                );

                CREATE TABLE IF NOT EXISTS usage_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
                    matter_id TEXT NOT NULL DEFAULT '',
                    event_type TEXT NOT NULL,
                    quantity INTEGER NOT NULL DEFAULT 1,
                    stage_code TEXT NOT NULL DEFAULT '',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS billing_sync_events (
                    event_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'applied',
                    received_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tenant_brands (
                    subdomain_slug TEXT PRIMARY KEY,
                    entity TEXT NOT NULL DEFAULT 'it_whitelabel',
                    display_name TEXT NOT NULL,
                    tagline TEXT NOT NULL DEFAULT '',
                    issuer_line TEXT NOT NULL,
                    logo_path TEXT NOT NULL DEFAULT '',
                    logo_mime TEXT NOT NULL DEFAULT '',
                    primary_color TEXT NOT NULL,
                    background_color TEXT NOT NULL,
                    accent_color TEXT NOT NULL,
                    panel_color TEXT NOT NULL,
                    masthead_text_color TEXT NOT NULL,
                    rule_color TEXT NOT NULL,
                    muted_color TEXT NOT NULL,
                    text_color TEXT NOT NULL,
                    font_heading TEXT NOT NULL,
                    font_body TEXT NOT NULL,
                    font_mono TEXT NOT NULL,
                    font_caption TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_events_matter_id ON events(matter_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_events_tenant_matter_id ON events(tenant_id, matter_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_triage_items_matter_id ON triage_items(matter_id);
                CREATE INDEX IF NOT EXISTS idx_triage_items_tenant_matter_id ON triage_items(tenant_id, matter_id);
                CREATE INDEX IF NOT EXISTS idx_matters_updated_at ON matters(updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_matters_tenant_updated_at ON matters(tenant_id, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_webhook_idempotency_matter_id ON webhook_idempotency(matter_id);
                CREATE INDEX IF NOT EXISTS idx_webhook_idempotency_tenant_matter_id ON webhook_idempotency(tenant_id, matter_id);
                CREATE INDEX IF NOT EXISTS idx_stage_gates_tenant_matter_id ON stage_gates(tenant_id, matter_id);
                CREATE INDEX IF NOT EXISTS idx_quote_line_items_matter_sort ON quote_line_items(matter_id, sort_order, id);
                CREATE INDEX IF NOT EXISTS idx_quote_line_items_tenant_matter_sort ON quote_line_items(tenant_id, matter_id, sort_order, id);
                CREATE INDEX IF NOT EXISTS idx_tenant_api_keys_hash ON tenant_api_keys(key_hash);
                CREATE INDEX IF NOT EXISTS idx_tenant_api_keys_tenant ON tenant_api_keys(tenant_id);
                CREATE INDEX IF NOT EXISTS idx_subscriptions_status ON subscriptions(status);
                CREATE INDEX IF NOT EXISTS idx_usage_events_tenant_created ON usage_events(tenant_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_billing_sync_events_tenant ON billing_sync_events(tenant_id, received_at DESC);
                CREATE INDEX IF NOT EXISTS idx_tenant_brands_updated_at ON tenant_brands(updated_at DESC);
                """
            )
            ensure_tenant(conn, INTERNAL_TENANT_ID, display_name="Internal Avenues")
            fk_rows = conn.execute("PRAGMA foreign_key_list(webhook_idempotency)").fetchall()
            has_cascade_fk = any(
                r["table"] == "matters"
                and r["from"] == "matter_id"
                and r["to"] == "matter_id"
                and str(r["on_delete"]).upper() == "CASCADE"
                for r in fk_rows
            )
            if not has_cascade_fk:
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                conn.execute("DROP TABLE IF EXISTS webhook_idempotency_new")
                conn.execute(
                    """
                    CREATE TABLE webhook_idempotency_new (
                        tenant_id TEXT NOT NULL,
                        idempotency_key TEXT NOT NULL,
                        matter_id TEXT NOT NULL,
                        payload_sha256 TEXT NOT NULL,
                        source TEXT NOT NULL DEFAULT 'n8n',
                        received_at TEXT NOT NULL,
                        PRIMARY KEY (tenant_id, idempotency_key),
                        FOREIGN KEY (tenant_id) REFERENCES tenants(tenant_id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
                    )
                    """
                )
                conn.execute(
                    """
                    INSERT INTO webhook_idempotency_new (
                        tenant_id, idempotency_key, matter_id, payload_sha256, source, received_at
                    )
                    SELECT w.tenant_id, w.idempotency_key, w.matter_id, w.payload_sha256, w.source, w.received_at
                    FROM webhook_idempotency AS w
                    INNER JOIN matters AS m ON m.tenant_id = w.tenant_id AND m.matter_id = w.matter_id
                    """
                )
                conn.execute("DROP TABLE webhook_idempotency")
                conn.execute("ALTER TABLE webhook_idempotency_new RENAME TO webhook_idempotency")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_webhook_idempotency_matter_id ON webhook_idempotency(matter_id)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_webhook_idempotency_tenant_matter_id "
                    "ON webhook_idempotency(tenant_id, matter_id)"
                )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(matters)").fetchall()}
            if "tenant_id" not in cols:
                conn.execute("ALTER TABLE matters ADD COLUMN tenant_id TEXT NOT NULL DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_matters_tenant_id ON matters(tenant_id)")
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
                ("cad_archetype", "TEXT NOT NULL DEFAULT ''"),
                ("archived", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE matters ADD COLUMN {col_name} {col_ddl}")
            conn.execute(
                "UPDATE matters SET nickname = '726 Telemetry Rig' "
                "WHERE tenant_id = ? AND matter_id = 'MAT-20261216-001' AND (nickname IS NULL OR nickname = '')",
                (INTERNAL_TENANT_ID,),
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

            now_seed = utc_now()
            for plan in DEFAULT_BILLING_PLANS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO plans (
                        plan_code, display_name, monthly_price_usd, stripe_price_id,
                        max_matters, max_compiles_per_month, features_json, active, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        plan["plan_code"],
                        plan["display_name"],
                        float(plan["monthly_price_usd"]),
                        str(plan.get("stripe_price_id") or ""),
                        int(plan["max_matters"]),
                        int(plan["max_compiles_per_month"]),
                        json.dumps(plan.get("features") or []),
                        now_seed,
                    ),
                )

            row = conn.execute("SELECT COUNT(*) AS c FROM matters").fetchone()
            if row["c"] == 0:
                seed_matter(
                    conn,
                    INTERNAL_TENANT_ID,
                    "MAT-20261216-001",
                    "SpatialOps",
                    True,
                    now_seed,
                    selected_stage="03-m1",
                    nickname="726 Telemetry Rig",
                )
        _INITIALIZED_PATHS.add(db_key)


def _advance_matter_sequence(conn: sqlite3.Connection, tenant_id: str, matter_id: str) -> None:
    date_prefix = matter_id[4:12]
    seq_num = int(matter_id[13:16])
    conn.execute(
        """
        INSERT INTO tenant_sequences (tenant_id, seq_date, last_seq)
        VALUES (?, ?, ?)
        ON CONFLICT(tenant_id, seq_date) DO UPDATE SET
            last_seq = MAX(tenant_sequences.last_seq, excluded.last_seq)
        """,
        (tenant_id, date_prefix, seq_num),
    )


def next_matter_id(tenant_id: str, seq_date: Optional[str] = None) -> str:
    """Atomically allocate the next per-tenant MAT-YYYYMMDD-NNN identifier."""
    tid = validate_tenant_id(tenant_id)
    date_part = (seq_date or utc_now()[:10].replace("-", "")).strip()
    if not re.fullmatch(r"\d{8}", date_part):
        raise ValueError("invalid_seq_date")
    _ensure_initialized()
    prefix = f"MAT-{date_part}-"
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_tenant(conn, tid)
        existing_rows = conn.execute(
            "SELECT matter_id FROM matters WHERE tenant_id = ? AND matter_id LIKE ?",
            (tid, f"{prefix}%"),
        ).fetchall()
        max_existing = 0
        for r in existing_rows:
            existing_id = str(r["matter_id"])
            if CANONICAL_MATTER_ID_RE.fullmatch(existing_id):
                max_existing = max(max_existing, int(existing_id[13:16]))
        seq_row = conn.execute(
            "SELECT last_seq FROM tenant_sequences WHERE tenant_id = ? AND seq_date = ?",
            (tid, date_part),
        ).fetchone()
        cur_seq = int(seq_row["last_seq"]) if seq_row else 0
        next_seq = max(cur_seq, max_existing) + 1
        if next_seq > 999:
            raise OverflowError("matter_sequence_exhausted")
        conn.execute(
            """
            INSERT INTO tenant_sequences (tenant_id, seq_date, last_seq)
            VALUES (?, ?, ?)
            ON CONFLICT(tenant_id, seq_date) DO UPDATE SET
                last_seq = MAX(tenant_sequences.last_seq, excluded.last_seq)
            """,
            (tid, date_part, next_seq),
        )
    return f"{prefix}{next_seq:03d}"


def seed_matter(
    conn: sqlite3.Connection,
    tenant_id: str,
    matter_id: str,
    entity: str,
    isolated: bool,
    now: str,
    selected_stage: str = "00",
    nickname: str = "",
    intake_summary: str = "",
) -> None:
    tid = ensure_tenant(conn, tenant_id, now=now)
    matter_id = validate_matter_id(matter_id)
    defs = entity_defaults(entity)
    conn.execute(
        """
        INSERT INTO matters (
            tenant_id, matter_id, revision, entity, isolated, selected_stage, frozen_release,
            pricing_tier, full_value_usd, overhead_floor_usd, quote_usd, quote_breakdown,
            webhook_queue_count, idempotency_locked,
            nickname, intake_summary, created_at, updated_at
        ) VALUES (?, ?, 'v1.1', ?, ?, ?, 0, 'PARTNER_25', ?, ?, ?, '', 4, 1, ?, ?, ?, ?)
        """,
        (
            tid,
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
    _advance_matter_sequence(conn, tid, matter_id)
    for stage_code, verdict in DEFAULT_GATES.items():
        conn.execute(
            "INSERT OR IGNORE INTO stage_gates (tenant_id, matter_id, stage_code, verdict, updated_at) VALUES (?, ?, ?, ?, ?)",
            (tid, matter_id, stage_code, verdict, now),
        )
    for tid_item, prio, title, detail, status in DEFAULT_TRIAGE:
        scoped_id = tid_item if matter_id == "MAT-20261216-001" else f"{matter_id}-{tid_item}"
        conn.execute(
            "INSERT OR IGNORE INTO triage_items (tenant_id, id, matter_id, priority, title, detail, status, resolved_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (tid, scoped_id, matter_id, prio, title, detail, status, now if status == "HARDENED" else None),
        )
    conn.execute(
        "INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES (?, ?, ?, 'system', ?)",
        (tid, matter_id, now, f"Matter {matter_id} initialized in SQLite WAL store."),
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
    tenant_id: str,
    q: Optional[str] = None,
    entity: Optional[str] = None,
    stage: Optional[str] = None,
    isolated: Any = None,
    archived: Any = None,
    sort: Optional[str] = "updated_desc",
    limit: Any = None,
    offset: Any = None,
    allowed_avenues: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Query matters scoped strictly to tenant_id with parameterized filtering, sorting, and pagination."""
    tid = validate_tenant_id(tenant_id)
    sort_key = (str(sort).strip().lower() if sort is not None and str(sort).strip() != "" else "updated_desc")
    if sort_key not in MATTER_SORT_CLAUSES:
        raise ValueError("invalid_sort")
    order_clause = MATTER_SORT_CLAUSES[sort_key]

    scope_clauses: List[str] = ["tenant_id = ?"]
    scope_params: List[Any] = [tid]
    if allowed_avenues is not None:
        avenue_list = [str(a).strip() for a in allowed_avenues if str(a).strip()]
        if "*" not in avenue_list:
            if not avenue_list:
                return {"tenant_id": tid, "total_count": 0, "filtered_count": 0, "matters": []}
            placeholders = ", ".join("?" for _ in avenue_list)
            scope_clauses.append(f"LOWER(entity) IN ({placeholders})")
            scope_params.extend(a.lower() for a in avenue_list)

    where_clauses: List[str] = list(scope_clauses)
    params: List[Any] = list(scope_params)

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

    scope_where_sql = " WHERE " + " AND ".join(scope_clauses)
    where_sql = " WHERE " + " AND ".join(where_clauses)

    _ensure_initialized()
    with get_conn() as conn:
        total_count = int(
            conn.execute(f"SELECT COUNT(*) AS c FROM matters{scope_where_sql}", scope_params).fetchone()["c"]
        )
        filtered_count = int(
            conn.execute(f"SELECT COUNT(*) AS c FROM matters{where_sql}", params).fetchone()["c"]
        )
        sql = (
            "SELECT tenant_id, matter_id, nickname, intake_summary, revision, entity, isolated, "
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
                "tenant_id": r["tenant_id"],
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
            "tenant_id": tid,
            "total_count": total_count,
            "filtered_count": filtered_count,
            "matters": matters,
        }


def list_matters(
    tenant_id: str,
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
        tenant_id,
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
    tenant_id: str,
    matter_id: Optional[str] = None,
    entity: str = "SpatialOps",
    isolated: bool = True,
    selected_stage: str = "00",
    nickname: str = "",
    intake_summary: str = "",
) -> Dict[str, Any]:
    tid = validate_tenant_id(tenant_id)
    validated_mid = validate_matter_id(matter_id) if matter_id is not None else None
    _ensure_initialized()
    now = utc_now()
    try:
        with get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            ensure_tenant(conn, tid, now=now)
            if validated_mid is None:
                date_prefix = now[:10].replace("-", "")
                seq_row = conn.execute(
                    "SELECT last_seq FROM tenant_sequences WHERE tenant_id = ? AND seq_date = ?",
                    (tid, date_prefix),
                ).fetchone()
                last_seq = int(seq_row["last_seq"]) if seq_row else 0
                max_existing = 0
                for row in conn.execute(
                    "SELECT matter_id FROM matters WHERE tenant_id = ? AND matter_id LIKE ?",
                    (tid, f"MAT-{date_prefix}-%"),
                ).fetchall():
                    existing_id = row["matter_id"]
                    if CANONICAL_MATTER_ID_RE.fullmatch(existing_id):
                        suffix = int(existing_id[13:16])
                        if suffix > max_existing:
                            max_existing = suffix
                next_seq = max(last_seq, max_existing) + 1
                if next_seq > 999:
                    raise OverflowError("matter_sequence_exhausted")
                allocated_mid = f"MAT-{date_prefix}-{next_seq:03d}"
            else:
                allocated_mid = validated_mid

            seed_matter(
                conn,
                tid,
                allocated_mid,
                entity,
                isolated,
                now,
                selected_stage=selected_stage,
                nickname=nickname,
                intake_summary=intake_summary,
            )
            return _read_state(conn, tid, allocated_mid)
    except sqlite3.IntegrityError as exc:
        raise FileExistsError("matter_already_exists") from exc


def delete_matter(tenant_id: str, matter_id: str) -> Dict[str, Any]:
    """Delete a matter record and its dependent database rows strictly within tenant_id."""
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    mid = str(matter_id or "").strip()
    if not mid:
        raise ValueError("matter_id is required")
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        exists = conn.execute(
            "SELECT 1 FROM matters WHERE tenant_id = ? AND matter_id = ?",
            (tid, mid),
        ).fetchone()
        if not exists:
            raise LookupError("matter_not_found")
        conn.execute(
            "DELETE FROM matters WHERE tenant_id = ? AND matter_id = ?",
            (tid, mid),
        )
        remaining = conn.execute(
            "SELECT matter_id FROM matters WHERE tenant_id = ? ORDER BY updated_at DESC LIMIT 1",
            (tid,),
        ).fetchone()
        if remaining is None:
            return {"tenant_id": tid, "matter_id": None, "deleted_matter_id": mid}
        return _read_state(conn, tid, remaining["matter_id"])


def record_hard_failure(tenant_id: str, matter_id: str, reason: str) -> Dict[str, Any]:
    """Freeze a failed matter and enqueue its failure reason for Stage 05 triage within tenant_id."""
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    mid = str(matter_id or "").strip()
    failure_reason = str(reason or "").strip()
    if not mid or not failure_reason:
        raise ValueError("matter_id and reason are required")
    now = utc_now()
    item_id = "FAILED-HARD-" + hashlib.sha256(f"{tid}:{mid}".encode("utf-8")).hexdigest()[:16]
    event = f"FAILED_HARD: project ended and routed to Stage 05. Reason: {failure_reason[:160]}"
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        exists = conn.execute(
            "SELECT 1 FROM matters WHERE tenant_id = ? AND matter_id = ?",
            (tid, mid),
        ).fetchone()
        if not exists:
            raise LookupError("matter_not_found")
        conn.execute(
            "UPDATE matters SET selected_stage = '05', frozen_release = 1, updated_at = ? "
            "WHERE tenant_id = ? AND matter_id = ?",
            (now, tid, mid),
        )
        for stage_code, verdict in (("02", "FAILED_HARD"), ("05", "TRIAGE_OPEN")):
            conn.execute(
                "INSERT INTO stage_gates (tenant_id, matter_id, stage_code, verdict, updated_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(tenant_id, matter_id, stage_code) DO UPDATE SET verdict = excluded.verdict, updated_at = excluded.updated_at",
                (tid, mid, stage_code, verdict, now),
            )
        conn.execute(
            "INSERT INTO triage_items (tenant_id, id, matter_id, priority, title, detail, status, resolved_at) "
            "VALUES (?, ?, ?, 'P1', ?, ?, 'OPEN', NULL) "
            "ON CONFLICT(tenant_id, id) DO UPDATE SET title = excluded.title, detail = excluded.detail, status = 'OPEN', resolved_at = NULL",
            (tid, item_id, mid, "FAILED HARD: " + failure_reason[:120], f"Matter {mid} ended after design hard failure. Reason: {failure_reason}"),
        )
        conn.execute(
            "INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES (?, ?, ?, 'operator', ?)",
            (tid, mid, now, event[:240]),
        )
        state = _read_state(conn, tid, mid)
    append_event_jsonl(tid, mid, now, "operator", event[:240])
    return state


def _read_line_items(conn: sqlite3.Connection, tenant_id: str, matter_id: str) -> List[Dict[str, Any]]:
    tid = validate_tenant_id(tenant_id)
    rows = conn.execute(
        """
        SELECT id, tenant_id, matter_id, sort_order, title, category, quantity, unit_label, unit_rate, taxable, line_total, created_at, updated_at
        FROM quote_line_items
        WHERE tenant_id = ? AND matter_id = ?
        ORDER BY sort_order ASC, id ASC
        """,
        (tid, matter_id),
    ).fetchall()
    return [
        {
            "id": r["id"],
            "tenant_id": r["tenant_id"],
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
    tenant_id: str,
    matter_id: str,
    items: List[Dict[str, Any]],
    now: str,
) -> List[Dict[str, Any]]:
    tid = validate_tenant_id(tenant_id)
    conn.execute("DELETE FROM quote_line_items WHERE tenant_id = ? AND matter_id = ?", (tid, matter_id))
    for idx, raw in enumerate(items):
        if not isinstance(raw, dict):
            continue
        norm = normalize_line_item(raw, sort_order=idx)
        conn.execute(
            """
            INSERT INTO quote_line_items (
                tenant_id, matter_id, sort_order, title, category, quantity, unit_label,
                unit_rate, taxable, line_total, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tid,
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
    return _read_line_items(conn, tid, matter_id)


def list_quote_line_items(tenant_id: str, matter_id: str) -> List[Dict[str, Any]]:
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    with get_conn() as conn:
        return _read_line_items(conn, tid, matter_id)


def replace_quote_line_items(tenant_id: str, matter_id: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    now = utc_now()
    with get_conn() as conn:
        return _replace_line_items_conn(conn, tid, matter_id, items, now)


def add_quote_line_item(tenant_id: str, matter_id: str, item: Dict[str, Any]) -> Dict[str, Any]:
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    now = utc_now()
    with get_conn() as conn:
        max_row = conn.execute(
            "SELECT COALESCE(MAX(sort_order), -1) AS m FROM quote_line_items WHERE tenant_id = ? AND matter_id = ?",
            (tid, matter_id),
        ).fetchone()
        next_sort = int(max_row["m"]) + 1 if max_row else 0
        norm = normalize_line_item(item, sort_order=next_sort)
        cur = conn.execute(
            """
            INSERT INTO quote_line_items (
                tenant_id, matter_id, sort_order, title, category, quantity, unit_label,
                unit_rate, taxable, line_total, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tid,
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
        row = conn.execute("SELECT * FROM quote_line_items WHERE id = ? AND tenant_id = ?", (new_id, tid)).fetchone()
        return {
            "id": row["id"],
            "tenant_id": row["tenant_id"],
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


def update_quote_line_item(tenant_id: str, matter_id: str, item_id: int, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    now = utc_now()
    with get_conn() as conn:
        cur_row = conn.execute(
            "SELECT * FROM quote_line_items WHERE id = ? AND tenant_id = ? AND matter_id = ?",
            (int(item_id), tid, matter_id),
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
            WHERE id = ? AND tenant_id = ? AND matter_id = ?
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
                tid,
                matter_id,
            ),
        )
        row = conn.execute("SELECT * FROM quote_line_items WHERE id = ? AND tenant_id = ?", (int(item_id), tid)).fetchone()
        return {
            "id": row["id"],
            "tenant_id": row["tenant_id"],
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


def delete_quote_line_item(tenant_id: str, matter_id: str, item_id: int) -> bool:
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM quote_line_items WHERE id = ? AND tenant_id = ? AND matter_id = ?",
            (int(item_id), tid, matter_id),
        )
        return cur.rowcount > 0


def reorder_quote_line_items(tenant_id: str, matter_id: str, ordered_ids: List[int]) -> List[Dict[str, Any]]:
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    now = utc_now()
    with get_conn() as conn:
        for idx, raw_id in enumerate(ordered_ids):
            conn.execute(
                "UPDATE quote_line_items SET sort_order = ?, updated_at = ? WHERE id = ? AND tenant_id = ? AND matter_id = ?",
                (idx, now, int(raw_id), tid, matter_id),
            )
        return _read_line_items(conn, tid, matter_id)


def save_quote_bundle(tenant_id: str, matter_id: Optional[str], body: Dict[str, Any]) -> Dict[str, Any]:
    """Atomically persist line items, commercial terms, Bill-To fields, and recomputed totals."""
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    now = utc_now()
    event_to_log: Optional[str] = None
    mid_to_log: Optional[str] = None
    with get_conn() as conn:
        if matter_id:
            m = conn.execute(
                "SELECT * FROM matters WHERE tenant_id = ? AND matter_id = ?",
                (tid, matter_id),
            ).fetchone()
        else:
            m = conn.execute(
                "SELECT * FROM matters WHERE tenant_id = ? ORDER BY updated_at DESC LIMIT 1",
                (tid,),
            ).fetchone()
        if not m:
            raise LookupError("matter_not_found")
        mid = m["matter_id"]

        if isinstance(body.get("line_items"), list):
            items = _replace_line_items_conn(conn, tid, mid, body["line_items"], now)
        elif isinstance(body.get("quote_line_items"), list):
            items = _replace_line_items_conn(conn, tid, mid, body["quote_line_items"], now)
        else:
            items = _read_line_items(conn, tid, mid)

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
            WHERE tenant_id = ? AND matter_id = ?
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
                tid,
                mid,
            ),
        )

        event_msg = body.get("event")
        if isinstance(event_msg, str) and event_msg.strip():
            event_to_log = event_msg.strip()[:240]
            mid_to_log = mid
            conn.execute(
                "INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES (?, ?, ?, 'operator', ?)",
                (tid, mid, now, event_to_log),
            )

        state = _read_state(conn, tid, mid)
    if event_to_log is not None and mid_to_log is not None:
        append_event_jsonl(tid, mid_to_log, now, "operator", event_to_log)
    return state


def _read_state(conn: sqlite3.Connection, tenant_id: str, matter_id: Optional[str] = None) -> Dict[str, Any]:
    tid = validate_tenant_id(tenant_id)
    if matter_id:
        m = conn.execute(
            "SELECT * FROM matters WHERE tenant_id = ? AND matter_id = ?",
            (tid, matter_id),
        ).fetchone()
    else:
        m = conn.execute(
            "SELECT * FROM matters WHERE tenant_id = ? ORDER BY updated_at DESC LIMIT 1",
            (tid,),
        ).fetchone()
    if not m:
        raise LookupError("matter_not_found")
    mid = m["matter_id"]

    gates = {
        r["stage_code"]: r["verdict"]
        for r in conn.execute(
            "SELECT stage_code, verdict FROM stage_gates WHERE tenant_id = ? AND matter_id = ?",
            (tid, mid),
        ).fetchall()
    }
    triage = [
        {
            "id": r["id"],
            "priority": r["priority"],
            "title": r["title"],
            "detail": r["detail"],
            "status": r["status"],
        }
        for r in conn.execute(
            "SELECT id, priority, title, detail, status FROM triage_items WHERE tenant_id = ? AND matter_id = ?",
            (tid, mid),
        ).fetchall()
    ]
    events = [
        {"ts": r["ts"], "actor": r["actor"], "msg": r["msg"]}
        for r in conn.execute(
            "SELECT ts, actor, msg FROM events WHERE tenant_id = ? AND matter_id = ? ORDER BY id DESC LIMIT 25",
            (tid, mid),
        ).fetchall()
    ][::-1]
    line_items = _read_line_items(conn, tid, mid)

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
        "tenant_id": tid,
        "matter_id": mid,
        "nickname": m["nickname"] or "",
        "intake_summary": m["intake_summary"] or "",
        "discovery_json": m["discovery_json"] or "",
        "cad_archetype": m["cad_archetype"] or "",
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


_QUOTE_APPROVAL_VERDICTS = frozenset({"APPROVED", "PILOT_ZERO"})


def is_quote_gate_cleared(state: Dict[str, Any]) -> bool:
    """Return True only when persisted server state clears the 03-M1 commercial quote brake."""
    gates = state.get("gates") if isinstance(state.get("gates"), dict) else {}
    m1_verdict = str(gates.get("03-m1") or "UNAPPROVED").strip().upper()
    pricing_tier = str(state.get("pricing_tier") or "PARTNER_25").strip().upper()
    return m1_verdict in _QUOTE_APPROVAL_VERDICTS or pricing_tier == "PILOT_ZERO"


def quote_brake_error(
    state: Dict[str, Any],
    target_stage: str = "02",
    detail: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a canonical HTTP 409 QUOTE_BRAKE_ENGAGED error payload from persisted state."""
    gates = dict(state.get("gates") or {}) if isinstance(state.get("gates"), dict) else {}
    m1_verdict = str(gates.get("03-m1") or "UNAPPROVED").strip()
    pricing_tier = str(state.get("pricing_tier") or "PARTNER_25").strip()
    mid = str(state.get("matter_id") or "").strip()
    message = detail or (
        "03-M1 Commercial Quote Gate must be APPROVED (or persisted pricing_tier PILOT_ZERO) "
        f"before transitioning to Stage {target_stage}."
    )
    return {
        "error": "QUOTE_BRAKE_ENGAGED",
        "message": message,
        "matter_id": mid,
        "target_stage": target_stage,
        "current_03_m1": m1_verdict,
        "pricing_tier": pricing_tier,
        "blocking_gate": {
            "stage": "03-m1",
            "verdict": m1_verdict,
            "required": sorted(_QUOTE_APPROVAL_VERDICTS),
        },
        "gates": gates,
    }


def get_matter(matter_id: Optional[str], tenant_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Look up an exact matter row without creating a DB or falling back to another row."""
    mid = str(matter_id or "").strip()
    if not mid:
        return None
    tid: Optional[str] = None
    if tenant_id is not None:
        tid = validate_tenant_id(tenant_id)
    if not os.path.isfile(DB_PATH):
        return None
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        cols = _table_columns(conn, "matters")
        has_tenant = "tenant_id" in cols
        cad_expr = "cad_archetype" if "cad_archetype" in cols else "'' AS cad_archetype"
        if tid is not None and has_tenant:
            rows = conn.execute(
                f"SELECT tenant_id, matter_id, nickname, intake_summary, {cad_expr}, revision, entity, isolated, "
                "selected_stage, frozen_release, archived, pricing_tier, full_value_usd, "
                "overhead_floor_usd, quote_usd, created_at, updated_at "
                "FROM matters WHERE tenant_id = ? AND matter_id = ?",
                (tid, mid),
            ).fetchall()
        elif has_tenant:
            rows = conn.execute(
                f"SELECT tenant_id, matter_id, nickname, intake_summary, {cad_expr}, revision, entity, isolated, "
                "selected_stage, frozen_release, archived, pricing_tier, full_value_usd, "
                "overhead_floor_usd, quote_usd, created_at, updated_at "
                "FROM matters WHERE matter_id = ?",
                (mid,),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT matter_id, nickname, intake_summary, {cad_expr}, revision, entity, isolated, "
                "selected_stage, frozen_release, archived, pricing_tier, full_value_usd, "
                "overhead_floor_usd, quote_usd, created_at, updated_at "
                "FROM matters WHERE matter_id = ?",
                (mid,),
            ).fetchall()
        if len(rows) != 1:
            return None
        row = rows[0]
        res: Dict[str, Any] = {
            "matter_id": row["matter_id"],
            "nickname": row["nickname"] or "",
            "intake_summary": row["intake_summary"] or "",
            "cad_archetype": row["cad_archetype"] or "",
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
        if has_tenant:
            res["tenant_id"] = row["tenant_id"] or ""
        return res
    finally:
        conn.close()


def get_state(tenant_id: str, matter_id: Optional[str] = None) -> Dict[str, Any]:
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    with get_conn() as conn:
        return _read_state(conn, tid, matter_id)


def update_state(
    tenant_id: str,
    body: Dict[str, Any],
    *,
    create_if_missing: bool = False,
    allow_quote_approval: bool = False,
) -> Dict[str, Any]:
    tid = validate_tenant_id(tenant_id)
    raw_mid = body.get("matter_id")
    if raw_mid is None or (isinstance(raw_mid, str) and raw_mid.strip() == ""):
        mid: Optional[str] = None
    else:
        mid = validate_matter_id(raw_mid)
    _ensure_initialized()
    now = utc_now()
    event_msg: Optional[str] = None
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if mid:
            m = conn.execute(
                "SELECT matter_id FROM matters WHERE tenant_id = ? AND matter_id = ?",
                (tid, mid),
            ).fetchone()
            if not m:
                if create_if_missing:
                    seed_matter(
                        conn,
                        tid,
                        mid,
                        body.get("entity", "SpatialOps"),
                        bool(body.get("isolated", True)),
                        now,
                    )
                else:
                    raise LookupError("matter_not_found")
        else:
            m = conn.execute(
                "SELECT matter_id FROM matters WHERE tenant_id = ? ORDER BY updated_at DESC LIMIT 1",
                (tid,),
            ).fetchone()
            if not m:
                raise LookupError("matter_not_found")
            mid = m["matter_id"]

        # When switching entity on a matter without a custom quote override, adopt the new entity's baseline pricing
        if "entity" in body and "quote_usd" not in body and "full_value_usd" not in body:
            cur_row = conn.execute(
                "SELECT entity, pricing_tier, full_value_usd, quote_breakdown FROM matters "
                "WHERE tenant_id = ? AND matter_id = ?",
                (tid, mid),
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
            "cad_archetype": ("cad_archetype", str),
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
        params.extend([tid, mid])
        conn.execute(
            f"UPDATE matters SET {', '.join(updates)} WHERE tenant_id = ? AND matter_id = ?",
            params,
        )

        if isinstance(body.get("quote_line_items"), list):
            _replace_line_items_conn(conn, tid, mid, body["quote_line_items"], now)

        if isinstance(body.get("gates"), dict):
            for stage_code, verdict in body["gates"].items():
                code_str = str(stage_code)
                verdict_str = str(verdict)
                if (
                    code_str == "03-m1"
                    and verdict_str.strip().upper() in _QUOTE_APPROVAL_VERDICTS
                    and not allow_quote_approval
                ):
                    continue
                conn.execute(
                    """
                    INSERT INTO stage_gates (tenant_id, matter_id, stage_code, verdict, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(tenant_id, matter_id, stage_code) DO UPDATE SET verdict = excluded.verdict, updated_at = excluded.updated_at
                    """,
                    (tid, mid, code_str, verdict_str, now),
                )

        if isinstance(body.get("event"), str) and body["event"].strip():
            event_msg = body["event"].strip()[:240]
            conn.execute(
                "INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES (?, ?, ?, 'operator', ?)",
                (tid, mid, now, event_msg),
            )

        state = _read_state(conn, tid, mid)
    if event_msg is not None and mid is not None:
        append_event_jsonl(tid, mid, now, "operator", event_msg)
    return state


def append_event_jsonl(tenant_id: str, matter_id: str, ts: str, actor: str, msg: str) -> None:
    """Append event to tenant-scoped data/tenants/<tenant_id>/logs/flightdeck_events.jsonl."""
    tid = validate_tenant_id(tenant_id)
    try:
        root = Path(DATA_DIR).resolve()
        tenant_root = (root / "tenants" / tid).resolve()
        if tenant_root == root or not tenant_root.is_relative_to(root):
            raise ValueError("path_outside_data_dir")
        log_dir = (tenant_root / "logs").resolve()
        if log_dir == tenant_root or not log_dir.is_relative_to(tenant_root):
            raise ValueError("path_outside_data_dir")
        os.makedirs(log_dir, exist_ok=True)
        log_path = (log_dir / "flightdeck_events.jsonl").resolve()
        if not log_path.is_relative_to(log_dir):
            raise ValueError("path_outside_data_dir")
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {"tenant_id": tid, "ts": ts, "matter_id": matter_id, "actor": actor, "msg": msg}
                )
                + "\n"
            )
    except Exception as _exc:
        print(f"[flightdeck-db] jsonl log write failed: {_exc}", flush=True)


def list_events(
    tenant_id: str,
    matter_id: Optional[str] = None,
    limit: int = 200,
    allowed_avenues: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    lim = max(1, min(int(limit or 200), 2000))
    with get_conn() as conn:
        if matter_id:
            rows = conn.execute(
                "SELECT id, tenant_id, matter_id, ts, actor, msg FROM events "
                "WHERE tenant_id = ? AND matter_id = ? ORDER BY id DESC LIMIT ?",
                (tid, matter_id, lim),
            ).fetchall()
        elif allowed_avenues is not None:
            clauses: List[str] = ["e.tenant_id = ?"]
            params: List[Any] = [tid]
            avenues = [str(a).strip() for a in allowed_avenues if str(a).strip()]
            if "*" not in avenues:
                if not avenues:
                    return []
                placeholders = ", ".join("?" for _ in avenues)
                clauses.append(f"LOWER(m.entity) IN ({placeholders})")
                params.extend(a.lower() for a in avenues)
            where_sql = " WHERE " + " AND ".join(clauses)
            params.append(lim)
            rows = conn.execute(
                f"SELECT e.id, e.tenant_id, e.matter_id, e.ts, e.actor, e.msg "
                f"FROM events e JOIN matters m ON e.tenant_id = m.tenant_id AND e.matter_id = m.matter_id"
                f"{where_sql} ORDER BY e.id DESC LIMIT ?",
                params,
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, tenant_id, matter_id, ts, actor, msg FROM events "
                "WHERE tenant_id = ? ORDER BY id DESC LIMIT ?",
                (tid, lim),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "tenant_id": r["tenant_id"],
                "matter_id": r["matter_id"],
                "ts": r["ts"],
                "actor": r["actor"],
                "msg": r["msg"],
            }
            for r in rows
        ]


def record_webhook(
    tenant_id: str,
    idem_key: str,
    payload_sha256: str,
    source: str,
    matter_id: Optional[str] = None,
) -> Dict[str, Any]:
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    now = utc_now()
    event_msg: Optional[str] = None
    resolved_mid: Optional[str] = None
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if matter_id:
            exists = conn.execute(
                "SELECT 1 FROM matters WHERE tenant_id = ? AND matter_id = ?",
                (tid, matter_id),
            ).fetchone()
            if not exists:
                raise LookupError("matter_not_found")
            mid = matter_id
        else:
            m = conn.execute(
                "SELECT matter_id FROM matters WHERE tenant_id = ? ORDER BY updated_at DESC LIMIT 1",
                (tid,),
            ).fetchone()
            if not m:
                raise LookupError("matter_not_found")
            mid = m["matter_id"]
        existing = conn.execute(
            "SELECT received_at FROM webhook_idempotency WHERE tenant_id = ? AND idempotency_key = ?",
            (tid, idem_key),
        ).fetchone()
        if existing:
            return {
                "status": "deduplicated",
                "tenant_id": tid,
                "idempotency_key": idem_key,
                "first_seen_at": existing["received_at"],
            }
        conn.execute(
            "INSERT INTO webhook_idempotency (tenant_id, idempotency_key, matter_id, payload_sha256, source, received_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (tid, idem_key, mid, payload_sha256, source, now),
        )
        conn.execute(
            "UPDATE matters SET webhook_queue_count = webhook_queue_count + 1, updated_at = ? "
            "WHERE tenant_id = ? AND matter_id = ?",
            (now, tid, mid),
        )
        event_msg = f"Ingested idempotent payload ({idem_key[:10]}...) from {source}"
        conn.execute(
            "INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES (?, ?, ?, 'webhook', ?)",
            (tid, mid, now, event_msg),
        )
        q = conn.execute(
            "SELECT webhook_queue_count FROM matters WHERE tenant_id = ? AND matter_id = ?",
            (tid, mid),
        ).fetchone()
        resolved_mid = mid
        result = {
            "status": "accepted",
            "tenant_id": tid,
            "idempotency_key": idem_key,
            "matter_id": mid,
            "queue_depth": q["webhook_queue_count"] if q else 1,
        }
    if event_msg is not None and resolved_mid is not None:
        append_event_jsonl(tid, resolved_mid, now, "webhook", event_msg)
    return result


def get_latest_scoped_matter_id(
    tenant_id: Optional[str] = None,
    allowed_avenues: Optional[Sequence[str]] = None,
) -> Optional[str]:
    """Return the most recently updated matter_id visible to the given tenant/avenue scope."""
    _ensure_initialized()
    clauses: List[str] = []
    params: List[Any] = []
    if tenant_id is not None:
        clauses.append("tenant_id = ?")
        params.append(str(tenant_id).strip())
    if allowed_avenues is not None:
        avenues = [str(a).strip() for a in allowed_avenues if str(a).strip()]
        if "*" not in avenues:
            if not avenues:
                return None
            placeholders = ", ".join("?" for _ in avenues)
            clauses.append(f"LOWER(entity) IN ({placeholders})")
            params.extend(a.lower() for a in avenues)
    where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    with get_conn() as conn:
        row = conn.execute(
            f"SELECT matter_id FROM matters{where_sql} ORDER BY updated_at DESC LIMIT 1",
            params,
        ).fetchone()
        return row["matter_id"] if row else None


def hash_api_key(plaintext_key: str) -> str:
    """Return lowercase hex SHA-256 digest of a tenant API key."""
    return hashlib.sha256(str(plaintext_key).encode("utf-8")).hexdigest()


def _parse_utc_iso(raw: Optional[str]) -> Optional[dt.datetime]:
    if not raw or not str(raw).strip():
        return None
    text = str(raw).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def create_tenant_api_key(
    tenant_id: str,
    role: str = "tenant_operator",
    allowed_avenues: Optional[Sequence[str]] = None,
    label: str = "",
    expires_at: Optional[str] = None,
    plaintext_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a scoped tenant API key, storing only its SHA-256 digest and prefix in SQLite.

    The plaintext ``api_key`` is returned once in the response dict and never persisted or logged.
    """
    tid = str(tenant_id or "").strip()
    if not tid:
        raise ValueError("tenant_id is required")
    norm_role = str(role or "").strip()
    if norm_role not in VALID_ROLES:
        raise ValueError(f"invalid_role: {norm_role!r}")

    avenues: List[str] = []
    if allowed_avenues is not None:
        for av in allowed_avenues:
            av_str = str(av or "").strip()
            if av_str and av_str not in avenues:
                avenues.append(av_str)
    if norm_role == "internal_admin" and not avenues:
        avenues = sorted(ALLOWED_ENTITIES)

    norm_expires: Optional[str] = None
    if expires_at is not None and str(expires_at).strip():
        parsed_exp = _parse_utc_iso(expires_at)
        assert parsed_exp is not None
        norm_expires = parsed_exp.strftime("%Y-%m-%dT%H:%M:%SZ")

    raw_key = str(plaintext_key).strip() if plaintext_key else f"fd_live_{secrets.token_urlsafe(32)}"
    if len(raw_key) < 16:
        raise ValueError("api_key must be at least 16 characters")
    key_hash = hash_api_key(raw_key)
    key_prefix = raw_key[:12]
    now = utc_now()

    _ensure_initialized()
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO tenant_api_keys (
                key_hash, key_prefix, tenant_id, role, allowed_avenues,
                label, expires_at, revoked, revoked_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, NULL, ?)
            """,
            (
                key_hash,
                key_prefix,
                tid,
                norm_role,
                json.dumps(avenues),
                str(label or "").strip()[:120],
                norm_expires,
                now,
            ),
        )
        key_id = int(cur.lastrowid)
    return {
        "id": key_id,
        "api_key": raw_key,
        "key_prefix": key_prefix,
        "tenant_id": tid,
        "role": norm_role,
        "allowed_avenues": avenues,
        "label": str(label or "").strip()[:120],
        "expires_at": norm_expires,
        "revoked": False,
        "created_at": now,
    }


def lookup_tenant_api_key(plaintext_key: str) -> Optional[Dict[str, Any]]:
    """Verify a plaintext API key against tenant_api_keys using constant-time SHA-256 digest checks.

    Returns key metadata if valid, active (not revoked), and unexpired; otherwise None.
    Never creates a SQLite file if DB_PATH does not yet exist.
    """
    raw = str(plaintext_key or "").strip()
    if not raw or not os.path.isfile(DB_PATH):
        return None
    candidate_hash = hash_api_key(raw)
    prefix = raw[:12]
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, key_hash, key_prefix, tenant_id, role, allowed_avenues, "
            "label, expires_at, revoked, revoked_at, created_at "
            "FROM tenant_api_keys WHERE key_prefix = ?",
            (prefix,),
        ).fetchall()
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()

    matched = None
    for row in rows:
        stored_hash = str(row["key_hash"] or "")
        if stored_hash and hmac.compare_digest(stored_hash, candidate_hash):
            matched = row
            break
    if matched is None:
        return None
    if int(matched["revoked"] or 0) != 0:
        return None
    exp_raw = matched["expires_at"]
    if exp_raw:
        try:
            exp_dt = _parse_utc_iso(exp_raw)
        except ValueError:
            return None
        if exp_dt is not None and dt.datetime.now(dt.timezone.utc) >= exp_dt:
            return None
    try:
        parsed_avenues = json.loads(matched["allowed_avenues"] or "[]")
        avenues = [str(a).strip() for a in parsed_avenues if str(a).strip()] if isinstance(parsed_avenues, list) else []
    except (json.JSONDecodeError, TypeError):
        avenues = []
    return {
        "id": int(matched["id"]),
        "key_prefix": str(matched["key_prefix"]),
        "tenant_id": str(matched["tenant_id"]),
        "role": str(matched["role"]),
        "allowed_avenues": avenues,
        "label": str(matched["label"] or ""),
        "expires_at": matched["expires_at"],
        "revoked": False,
        "created_at": str(matched["created_at"]),
    }


def revoke_tenant_api_key(
    key_id: Optional[int] = None,
    key_prefix: Optional[str] = None,
) -> bool:
    """Immediately revoke a tenant API key by id or key_prefix."""
    if key_id is None and not (key_prefix and str(key_prefix).strip()):
        raise ValueError("key_id or key_prefix is required")
    _ensure_initialized()
    now = utc_now()
    with get_conn() as conn:
        if key_id is not None:
            cur = conn.execute(
                "UPDATE tenant_api_keys SET revoked = 1, revoked_at = ? WHERE id = ? AND revoked = 0",
                (now, int(key_id)),
            )
        else:
            cur = conn.execute(
                "UPDATE tenant_api_keys SET revoked = 1, revoked_at = ? WHERE key_prefix = ? AND revoked = 0",
                (now, str(key_prefix).strip()),
            )
        return cur.rowcount > 0


def list_tenant_api_keys(tenant_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """List tenant API key metadata without exposing key_hash or plaintext secrets."""
    _ensure_initialized()
    with get_conn() as conn:
        if tenant_id is not None and str(tenant_id).strip():
            rows = conn.execute(
                "SELECT id, key_prefix, tenant_id, role, allowed_avenues, label, "
                "expires_at, revoked, revoked_at, created_at "
                "FROM tenant_api_keys WHERE tenant_id = ? ORDER BY id DESC",
                (str(tenant_id).strip(),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, key_prefix, tenant_id, role, allowed_avenues, label, "
                "expires_at, revoked, revoked_at, created_at "
                "FROM tenant_api_keys ORDER BY id DESC"
            ).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        try:
            av = json.loads(r["allowed_avenues"] or "[]")
            avenues = [str(a).strip() for a in av if str(a).strip()] if isinstance(av, list) else []
        except (json.JSONDecodeError, TypeError):
            avenues = []
        out.append(
            {
                "id": int(r["id"]),
                "key_prefix": str(r["key_prefix"]),
                "tenant_id": str(r["tenant_id"]),
                "role": str(r["role"]),
                "allowed_avenues": avenues,
                "label": str(r["label"] or ""),
                "expires_at": r["expires_at"],
                "revoked": bool(r["revoked"]),
                "revoked_at": r["revoked_at"],
                "created_at": str(r["created_at"]),
            }
        )
    return out


# ── AuthPrincipal & RBAC / Tenant Isolation Enforcement ───────────────────────

ROLE_INTERNAL_ADMIN = "internal_admin"
ROLE_TENANT_OPERATOR = "tenant_operator"
ROLE_TENANT_VIEWER = "tenant_viewer"
VALID_ROLES = frozenset({ROLE_INTERNAL_ADMIN, ROLE_TENANT_OPERATOR, ROLE_TENANT_VIEWER})
ALL_AVENUES: Tuple[str, ...] = tuple(sorted(ALLOWED_ENTITIES))


@dataclass(frozen=True)
class AuthPrincipal:
    """Verified caller identity, tenant boundary, role, and avenue permissions."""

    user_id: str
    tenant_id: str
    role: str
    allowed_avenues: Tuple[str, ...] = ()
    auth_method: str = "unknown"
    email: str = ""
    key_prefix: str = ""

    def is_admin(self) -> bool:
        return self.role == ROLE_INTERNAL_ADMIN

    def can_write(self) -> bool:
        return self.role in {ROLE_INTERNAL_ADMIN, ROLE_TENANT_OPERATOR}

    def can_access_avenue(self, entity: Optional[str]) -> bool:
        if self.is_admin():
            return True
        if "*" in self.allowed_avenues:
            return True
        ent = str(entity or "").strip().lower()
        if not ent:
            return False
        return any(str(av).strip().lower() == ent for av in self.allowed_avenues)

    def can_access_matter(self, matter: Dict[str, Any]) -> bool:
        if self.is_admin():
            return True
        if not self.can_access_avenue(matter.get("entity")):
            return False
        matter_tid = str(matter.get("tenant_id") or "").strip()
        if matter_tid and matter_tid != self.tenant_id:
            return False
        return True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "authenticated": True,
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "role": self.role,
            "allowed_avenues": list(self.allowed_avenues),
            "auth_method": self.auth_method,
            "email": self.email,
        }


LOCAL_ADMIN_PRINCIPAL = AuthPrincipal(
    user_id="local-loopback-admin",
    tenant_id="spatialops-internal",
    role=ROLE_INTERNAL_ADMIN,
    allowed_avenues=ALL_AVENUES,
    auth_method="local_loopback",
)


class AuthResult(tuple):
    """3-tuple (ok, status_code, error_payload) that also carries .principal.

    Preserves full backward compatibility with callers unpacking (ok, code, err)
    or comparing against (True, 200, {}), while exposing the resolved AuthPrincipal.
    """

    principal: Optional[AuthPrincipal]

    def __new__(
        cls,
        ok: bool,
        status_code: int,
        error: Dict[str, str],
        principal: Optional[AuthPrincipal] = None,
    ) -> "AuthResult":
        obj = super().__new__(cls, (ok, status_code, error))
        obj.principal = principal
        return obj


def get_handler_principal(handler: Any) -> AuthPrincipal:
    """Return the AuthPrincipal attached to a request handler.

    Real HTTP requests always attach handler.principal during check_request_auth.
    Direct unit-test dummy handlers that omit the attribute default to LOCAL_ADMIN_PRINCIPAL
    so existing route-level unit tests continue to run while RBAC tests set handler.principal.
    """
    principal = getattr(handler, "principal", None)
    if isinstance(principal, AuthPrincipal):
        return principal
    if not hasattr(handler, "principal"):
        return LOCAL_ADMIN_PRINCIPAL
    return AuthPrincipal(
        user_id="unauthenticated",
        tenant_id="",
        role=ROLE_TENANT_VIEWER,
        allowed_avenues=(),
        auth_method="none",
    )


def require_admin(handler: Any, send_body: bool = True) -> bool:
    """Enforce role == internal_admin, sending HTTP 403 if denied."""
    principal = get_handler_principal(handler)
    if principal.is_admin():
        return True
    handler._send_json(
        403,
        {
            "error": "FORBIDDEN_ADMIN_ONLY",
            "message": "This endpoint requires internal_admin role.",
            "role": principal.role,
            "tenant_id": principal.tenant_id,
        },
        send_body=send_body,
    )
    return False


def require_write(handler: Any) -> bool:
    """Enforce write role (internal_admin or tenant_operator), sending HTTP 403 for viewers."""
    principal = get_handler_principal(handler)
    if principal.can_write():
        return True
    handler._send_json(
        403,
        {
            "error": "FORBIDDEN_READ_ONLY",
            "message": f"Role '{principal.role}' does not have write permissions.",
            "role": principal.role,
            "tenant_id": principal.tenant_id,
        },
    )
    return False


def require_avenue_access(handler: Any, entity: Optional[str], send_body: bool = True) -> bool:
    """Enforce that the caller is permitted to access or target the given entity/avenue."""
    principal = get_handler_principal(handler)
    if principal.can_access_avenue(entity):
        return True
    handler._send_json(
        403,
        {
            "error": "FORBIDDEN_AVENUE",
            "message": f"Tenant '{principal.tenant_id}' is not permitted to access avenue '{entity}'.",
            "entity": str(entity or ""),
            "allowed_avenues": list(principal.allowed_avenues),
        },
        send_body=send_body,
    )
    return False


def check_matter_access(
    handler: Any,
    matter_id: Optional[str],
    *,
    send_body: bool = True,
    allow_missing: bool = False,
) -> Tuple[bool, Optional[str]]:
    """Verify the caller can access matter_id (or resolve latest scoped matter when omitted).

    Returns (allowed, resolved_matter_id). On denial, sends 403 or 404 and returns (False, None).
    """
    principal = get_handler_principal(handler)
    if principal.is_admin():
        return True, matter_id

    if matter_id:
        existing = get_matter(matter_id, tenant_id=principal.tenant_id) if principal.tenant_id else None
        if existing is None:
            exists_elsewhere = False
            if os.path.isfile(DB_PATH):
                with get_conn() as conn:
                    row = conn.execute(
                        "SELECT 1 FROM matters WHERE matter_id = ? LIMIT 1",
                        (matter_id,),
                    ).fetchone()
                    exists_elsewhere = row is not None
            if exists_elsewhere:
                handler._send_json(
                    403,
                    {
                        "error": "FORBIDDEN_TENANT_SCOPE",
                        "message": (
                            f"Caller '{principal.tenant_id}' is not authorized to access matter '{matter_id}'."
                        ),
                        "matter_id": matter_id,
                    },
                    send_body=send_body,
                )
                return False, None
            if allow_missing:
                return True, matter_id
            handler._send_json(
                404,
                {"error": "matter_not_found", "matter_id": matter_id},
                send_body=send_body,
            )
            return False, None
        if not principal.can_access_matter(existing):
            handler._send_json(
                403,
                {
                    "error": "FORBIDDEN_TENANT_SCOPE",
                    "message": (
                        f"Caller '{principal.tenant_id}' is not authorized to access matter '{matter_id}'."
                    ),
                    "matter_id": matter_id,
                },
                send_body=send_body,
            )
            return False, None
        return True, matter_id

    scoped_mid = get_latest_scoped_matter_id(
        tenant_id=principal.tenant_id,
        allowed_avenues=principal.allowed_avenues,
    )
    if not scoped_mid:
        handler._send_json(
            404,
            {
                "error": "no_accessible_matters",
                "message": f"No matters found in tenant scope '{principal.tenant_id}'.",
            },
            send_body=send_body,
        )
        return False, None
    return True, scoped_mid


def normalize_avenues(raw: Any) -> Tuple[str, ...]:
    """Normalize a string or sequence of avenue names into a clean tuple."""
    if raw is None:
        return ()
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        return tuple(dict.fromkeys(parts))
    if isinstance(raw, Sequence):
        parts = [str(p).strip() for p in raw if str(p).strip()]
        return tuple(dict.fromkeys(parts))
    return ()


def _row_to_plan(r: sqlite3.Row) -> Dict[str, Any]:
    raw_features = r["features_json"] or "[]"
    try:
        features = json.loads(raw_features)
        if not isinstance(features, list):
            features = []
    except (ValueError, TypeError):
        features = []
    return {
        "plan_code": r["plan_code"],
        "display_name": r["display_name"],
        "monthly_price_usd": float(r["monthly_price_usd"]),
        "stripe_price_id": r["stripe_price_id"] or "",
        "max_matters": int(r["max_matters"]),
        "max_compiles_per_month": int(r["max_compiles_per_month"]),
        "features": features,
        "active": bool(r["active"]),
        "updated_at": r["updated_at"],
    }


def _row_to_subscription(r: sqlite3.Row) -> Dict[str, Any]:
    return {
        "tenant_id": r["tenant_id"],
        "entity": r["entity"],
        "plan_code": r["plan_code"],
        "status": r["status"],
        "stripe_customer_id": r["stripe_customer_id"] or "",
        "stripe_subscription_id": r["stripe_subscription_id"] or "",
        "current_period_end": r["current_period_end"] or "",
        "grace_until": r["grace_until"] or "",
        "cancel_at_period_end": bool(r["cancel_at_period_end"]),
        "last_synced_at": r["last_synced_at"],
        "updated_at": r["updated_at"],
    }


def list_plans(active_only: bool = True) -> List[Dict[str, Any]]:
    """Return available SaaS billing plans from local SQLite."""
    _ensure_initialized()
    with get_conn() as conn:
        if active_only:
            rows = conn.execute(
                "SELECT * FROM plans WHERE active = 1 ORDER BY monthly_price_usd ASC, plan_code ASC"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM plans ORDER BY monthly_price_usd ASC, plan_code ASC"
            ).fetchall()
        return [_row_to_plan(r) for r in rows]


def get_plan(plan_code: str) -> Optional[Dict[str, Any]]:
    """Return a single plan row from local SQLite or None."""
    code = str(plan_code or "").strip().lower()
    if not code:
        return None
    _ensure_initialized()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM plans WHERE plan_code = ?", (code,)).fetchone()
        return _row_to_plan(row) if row else None


def get_subscription(tenant_id: str = "default") -> Optional[Dict[str, Any]]:
    """Return the cached subscription record for tenant_id from local SQLite."""
    tid = str(tenant_id or "default").strip() or "default"
    _ensure_initialized()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM subscriptions WHERE tenant_id = ?", (tid,)).fetchone()
        return _row_to_subscription(row) if row else None


def apply_billing_sync_event(
    *,
    event_id: str,
    tenant_id: str,
    event_type: str,
    payload_sha256: str,
    subscription_data: Dict[str, Any],
    plan_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Atomically deduplicate event_id and upsert plans + subscriptions in SQLite."""
    eid = str(event_id or "").strip()
    tid = str(tenant_id or "default").strip() or "default"
    etype = str(event_type or "billing.sync").strip() or "billing.sync"
    if not eid:
        raise ValueError("missing_event_id")

    _ensure_initialized()
    now = utc_now()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT event_id, received_at, status FROM billing_sync_events WHERE event_id = ?",
            (eid,),
        ).fetchone()
        if existing:
            return {
                "applied": False,
                "deduplicated": True,
                "event_id": eid,
                "first_seen_at": existing["received_at"],
            }

        plan_code = str(
            (plan_data or {}).get("plan_code")
            or subscription_data.get("plan_code")
            or "starter"
        ).strip().lower()

        if isinstance(plan_data, dict) and plan_code:
            existing_plan = conn.execute(
                "SELECT * FROM plans WHERE plan_code = ?", (plan_code,)
            ).fetchone()
            display_name = str(
                plan_data.get("display_name")
                or (existing_plan["display_name"] if existing_plan else f"FieldIT {plan_code.title()}")
            ).strip()
            monthly_price = float(
                plan_data.get(
                    "monthly_price_usd",
                    existing_plan["monthly_price_usd"] if existing_plan else 0.0,
                )
            )
            stripe_price_id = str(
                plan_data.get(
                    "stripe_price_id",
                    existing_plan["stripe_price_id"] if existing_plan else "",
                )
                or ""
            ).strip()
            max_matters = int(
                plan_data.get(
                    "max_matters",
                    existing_plan["max_matters"] if existing_plan else 10,
                )
            )
            max_compiles = int(
                plan_data.get(
                    "max_compiles_per_month",
                    existing_plan["max_compiles_per_month"] if existing_plan else 30,
                )
            )
            raw_feats = plan_data.get("features")
            if isinstance(raw_feats, list):
                features_json = json.dumps([str(f) for f in raw_feats])
            elif existing_plan:
                features_json = existing_plan["features_json"]
            else:
                features_json = "[]"
            active_flag = 1 if plan_data.get("active", True) else 0
            conn.execute(
                """
                INSERT INTO plans (
                    plan_code, display_name, monthly_price_usd, stripe_price_id,
                    max_matters, max_compiles_per_month, features_json, active, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(plan_code) DO UPDATE SET
                    display_name = excluded.display_name,
                    monthly_price_usd = excluded.monthly_price_usd,
                    stripe_price_id = excluded.stripe_price_id,
                    max_matters = excluded.max_matters,
                    max_compiles_per_month = excluded.max_compiles_per_month,
                    features_json = excluded.features_json,
                    active = excluded.active,
                    updated_at = excluded.updated_at
                """,
                (
                    plan_code,
                    display_name,
                    monthly_price,
                    stripe_price_id,
                    max_matters,
                    max_compiles,
                    features_json,
                    active_flag,
                    now,
                ),
            )
        else:
            plan_exists = conn.execute(
                "SELECT 1 FROM plans WHERE plan_code = ?", (plan_code,)
            ).fetchone()
            if not plan_exists:
                raise ValueError(f"unknown_plan_code: {plan_code}")

        existing_sub = conn.execute(
            "SELECT * FROM subscriptions WHERE tenant_id = ?", (tid,)
        ).fetchone()
        entity = str(
            subscription_data.get("entity")
            or (existing_sub["entity"] if existing_sub else "FieldIT")
        ).strip()
        status = str(subscription_data.get("status") or "inactive").strip().lower()
        stripe_customer_id = str(
            subscription_data.get(
                "stripe_customer_id",
                existing_sub["stripe_customer_id"] if existing_sub else "",
            )
            or ""
        ).strip()
        stripe_subscription_id = str(
            subscription_data.get(
                "stripe_subscription_id",
                existing_sub["stripe_subscription_id"] if existing_sub else "",
            )
            or ""
        ).strip()
        current_period_end = str(
            subscription_data.get(
                "current_period_end",
                existing_sub["current_period_end"] if existing_sub else "",
            )
            or ""
        ).strip()
        if "grace_until" in subscription_data:
            grace_until = str(subscription_data.get("grace_until") or "").strip()
        elif status in ("active", "trialing"):
            grace_until = ""
        else:
            grace_until = existing_sub["grace_until"] if existing_sub else ""
        cancel_at_period_end = 1 if subscription_data.get(
            "cancel_at_period_end",
            bool(existing_sub["cancel_at_period_end"]) if existing_sub else False,
        ) else 0
        last_synced_at = str(subscription_data.get("last_synced_at") or now).strip() or now

        conn.execute(
            """
            INSERT INTO subscriptions (
                tenant_id, entity, plan_code, status, stripe_customer_id,
                stripe_subscription_id, current_period_end, grace_until,
                cancel_at_period_end, last_synced_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(tenant_id) DO UPDATE SET
                entity = excluded.entity,
                plan_code = excluded.plan_code,
                status = excluded.status,
                stripe_customer_id = excluded.stripe_customer_id,
                stripe_subscription_id = excluded.stripe_subscription_id,
                current_period_end = excluded.current_period_end,
                grace_until = excluded.grace_until,
                cancel_at_period_end = excluded.cancel_at_period_end,
                last_synced_at = excluded.last_synced_at,
                updated_at = excluded.updated_at
            """,
            (
                tid,
                entity,
                plan_code,
                status,
                stripe_customer_id,
                stripe_subscription_id,
                current_period_end,
                grace_until,
                cancel_at_period_end,
                last_synced_at,
                now,
            ),
        )

        conn.execute(
            """
            INSERT INTO billing_sync_events (
                event_id, tenant_id, event_type, payload_sha256, status, received_at
            ) VALUES (?, ?, ?, ?, 'applied', ?)
            """,
            (eid, tid, etype, payload_sha256, now),
        )

        sub_row = conn.execute("SELECT * FROM subscriptions WHERE tenant_id = ?", (tid,)).fetchone()
        plan_row = conn.execute("SELECT * FROM plans WHERE plan_code = ?", (plan_code,)).fetchone()
        return {
            "applied": True,
            "deduplicated": False,
            "event_id": eid,
            "received_at": now,
            "subscription": _row_to_subscription(sub_row),
            "plan": _row_to_plan(plan_row),
        }


def record_usage_event(
    *,
    tenant_id: str,
    event_type: str,
    stage_code: str = "",
    matter_id: str = "",
    quantity: int = 1,
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Record a local metered usage event in SQLite without external calls."""
    tid = str(tenant_id or "default").strip() or "default"
    etype = str(event_type or "stage_mutation").strip()
    qty = max(1, int(quantity or 1))
    now = utc_now()
    meta_json = json.dumps(metadata if isinstance(metadata, dict) else {})
    _ensure_initialized()
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO usage_events (
                tenant_id, matter_id, event_type, quantity, stage_code, metadata_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (tid, str(matter_id or "").strip(), etype, qty, str(stage_code or "").strip(), meta_json, now),
        )
        return {
            "id": int(cur.lastrowid or 0),
            "tenant_id": tid,
            "matter_id": str(matter_id or "").strip(),
            "event_type": etype,
            "quantity": qty,
            "stage_code": str(stage_code or "").strip(),
            "created_at": now,
        }


def get_usage_summary(tenant_id: str = "default", month_prefix: Optional[str] = None) -> Dict[str, int]:
    """Return local SQLite counts for active FieldIT matters and monthly compiles."""
    tid = str(tenant_id or "default").strip() or "default"
    ym = month_prefix or utc_now()[:7]
    like_month = f"{ym}%"
    _ensure_initialized()
    with get_conn() as conn:
        matters_row = conn.execute(
            """
            SELECT COUNT(*) AS c FROM matters
            WHERE archived = 0
              AND (LOWER(entity) LIKE 'fieldit%' OR LOWER(entity) = 'it_whitelabel' OR LOWER(entity) = 'it field services')
            """
        ).fetchone()
        compiles_row = conn.execute(
            """
            SELECT COALESCE(SUM(quantity), 0) AS c FROM usage_events
            WHERE tenant_id = ?
              AND event_type IN ('typst_compile', 'invoice_compile')
              AND created_at LIKE ?
            """,
            (tid, like_month),
        ).fetchone()
        total_events_row = conn.execute(
            """
            SELECT COALESCE(SUM(quantity), 0) AS c FROM usage_events
            WHERE tenant_id = ? AND created_at LIKE ?
            """,
            (tid, like_month),
        ).fetchone()
        return {
            "active_fieldit_matters": int(matters_row["c"] or 0),
            "compiles_this_month": int(compiles_row["c"] or 0),
            "events_this_month": int(total_events_row["c"] or 0),
        }


def resolve_brand_tenant_id(tenant_id: Any = None) -> str:
    """Validate and normalize a tenant brand identifier (defaults to env or 'default')."""
    if tenant_id is None:
        env_tid = os.environ.get("FLIGHTDECK_TENANT_ID", "default").strip().lower()
        tid = env_tid or "default"
    else:
        if not isinstance(tenant_id, str):
            raise ValueError("invalid_tenant_id")
        tid = tenant_id.strip().lower()
        if not tid:
            tid = os.environ.get("FLIGHTDECK_TENANT_ID", "default").strip().lower() or "default"
    if not TENANT_ID_RE.fullmatch(tid):
        raise ValueError(f"invalid_tenant_id: {tid!r}")
    return tid


def _row_to_tenant_brand(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "subdomain_slug": row["subdomain_slug"],
        "tenant_id": row["subdomain_slug"],
        "entity": row["entity"],
        "display_name": row["display_name"],
        "tagline": row["tagline"],
        "issuer_line": row["issuer_line"],
        "logo_path": row["logo_path"],
        "logo_mime": row["logo_mime"],
        "primary": row["primary_color"],
        "background": row["background_color"],
        "accent": row["accent_color"],
        "panel": row["panel_color"],
        "masthead_text": row["masthead_text_color"],
        "rule": row["rule_color"],
        "muted": row["muted_color"],
        "text": row["text_color"],
        "font_heading": row["font_heading"],
        "font_body": row["font_body"],
        "font_mono": row["font_mono"],
        "font_caption": row["font_caption"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def upsert_tenant_brand(
    subdomain_slug: Optional[str],
    brand_config: Dict[str, Any],
    logo_mime: Optional[str] = None,
) -> Dict[str, Any]:
    """Insert or update a schema-valid white-label tenant brand row in SQLite."""
    slug = resolve_brand_tenant_id(subdomain_slug)
    if not isinstance(brand_config, dict):
        raise ValueError("brand_config must be a dict")
    _ensure_initialized()
    now = utc_now()
    entity = str(brand_config.get("entity") or "it_whitelabel").strip()
    if entity != "it_whitelabel":
        raise ValueError(f"Tenant brand entity must be 'it_whitelabel', got {entity!r}")
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT logo_mime FROM tenant_brands WHERE subdomain_slug = ?",
            (slug,),
        ).fetchone()
        eff_mime = (
            str(logo_mime)
            if logo_mime is not None
            else (str(existing["logo_mime"]) if existing and brand_config.get("logo_path") else "")
        )
        conn.execute(
            """
            INSERT INTO tenant_brands (
                subdomain_slug, entity, display_name, tagline, issuer_line, logo_path, logo_mime,
                primary_color, background_color, accent_color, panel_color,
                masthead_text_color, rule_color, muted_color, text_color,
                font_heading, font_body, font_mono, font_caption,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(subdomain_slug) DO UPDATE SET
                entity = excluded.entity,
                display_name = excluded.display_name,
                tagline = excluded.tagline,
                issuer_line = excluded.issuer_line,
                logo_path = excluded.logo_path,
                logo_mime = excluded.logo_mime,
                primary_color = excluded.primary_color,
                background_color = excluded.background_color,
                accent_color = excluded.accent_color,
                panel_color = excluded.panel_color,
                masthead_text_color = excluded.masthead_text_color,
                rule_color = excluded.rule_color,
                muted_color = excluded.muted_color,
                text_color = excluded.text_color,
                font_heading = excluded.font_heading,
                font_body = excluded.font_body,
                font_mono = excluded.font_mono,
                font_caption = excluded.font_caption,
                updated_at = excluded.updated_at
            """,
            (
                slug,
                entity,
                str(brand_config["display_name"]),
                str(brand_config.get("tagline", "")),
                str(brand_config["issuer_line"]),
                str(brand_config.get("logo_path", "")),
                eff_mime,
                str(brand_config["primary"]),
                str(brand_config["background"]),
                str(brand_config["accent"]),
                str(brand_config["panel"]),
                str(brand_config["masthead_text"]),
                str(brand_config["rule"]),
                str(brand_config["muted"]),
                str(brand_config["text"]),
                str(brand_config["font_heading"]),
                str(brand_config["font_body"]),
                str(brand_config["font_mono"]),
                str(brand_config["font_caption"]),
                now,
                now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM tenant_brands WHERE subdomain_slug = ?",
            (slug,),
        ).fetchone()
        return _row_to_tenant_brand(row)


def update_tenant_brand_logo(
    tenant_id: Optional[str],
    logo_path: str,
    logo_mime: str,
    fallback_config: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Attach an uploaded logo reference to a tenant_brands row, seeding defaults if needed."""
    tid = resolve_brand_tenant_id(tenant_id)
    _ensure_initialized()
    now = utc_now()
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT * FROM tenant_brands WHERE subdomain_slug = ?", (tid,)
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE tenant_brands SET logo_path = ?, logo_mime = ?, updated_at = ? WHERE subdomain_slug = ?",
                (logo_path, logo_mime, now, tid),
            )
            row = conn.execute(
                "SELECT * FROM tenant_brands WHERE subdomain_slug = ?", (tid,)
            ).fetchone()
            return _row_to_tenant_brand(row)
    if fallback_config is None:
        raise LookupError(f"tenant_brand_not_found: {tid}")
    seeded = dict(fallback_config)
    seeded["logo_path"] = logo_path
    return upsert_tenant_brand(tid, seeded, logo_mime=logo_mime)


def get_tenant_brand(subdomain_slug: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Look up an exact tenant_brands row without creating a DB if DB_PATH does not exist."""
    try:
        slug = resolve_brand_tenant_id(subdomain_slug)
    except ValueError:
        return None
    if not os.path.isfile(DB_PATH):
        return None
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    try:
        conn.row_factory = sqlite3.Row
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'tenant_brands'"
        ).fetchone()
        if not has_tbl:
            return None
        row = conn.execute(
            "SELECT * FROM tenant_brands WHERE subdomain_slug = ?",
            (slug,),
        ).fetchone()
        return _row_to_tenant_brand(row) if row else None
    finally:
        conn.close()


def list_tenant_brands() -> List[Dict[str, Any]]:
    """Return all configured tenant_brands rows ordered by subdomain_slug."""
    _ensure_initialized()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM tenant_brands ORDER BY subdomain_slug ASC"
        ).fetchall()
        return [_row_to_tenant_brand(r) for r in rows]


def delete_tenant_brand(subdomain_slug: Optional[str] = None) -> bool:
    """Delete a tenant_brands row by subdomain_slug/tenant_id; return True if a row was removed."""
    slug = validate_tenant_id(subdomain_slug)
    _ensure_initialized()
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "DELETE FROM tenant_brands WHERE subdomain_slug = ?",
            (slug,),
        )
        return cur.rowcount > 0
