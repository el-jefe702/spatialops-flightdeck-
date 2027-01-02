#!/usr/bin/env python3
"""
SpatialOps Flight Deck — Multi-Tenant PostgreSQL (RLS) Matter & Telemetry Store.

Primary production backend (when DATABASE_URL / FLIGHTDECK_DATABASE_URL is set):
  - Pooled PostgreSQL connections via psycopg + psycopg_pool
  - Mandatory tenant_id partitioning on tenants, matter_sequences, matters,
    stage_gates, triage_items, webhook_idempotency, and events
  - Row-Level Security (ENABLE + FORCE ROW LEVEL SECURITY) enforced via
    transaction-local set_config('app.current_tenant_id', <tenant_id>, true)
  - Per-tenant atomic matter ID sequence table (matter_sequences)
  - Zero cross-tenant or global latest-matter fallbacks

Offline unit-test shim (only when DATABASE_URL is unset):
  - Tenant-partitioned local SQLite WAL store for offline unit tests.
  - No dual-write synchronization between PostgreSQL and SQLite.
"""
from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import stat
import sys
import threading
import urllib.parse
from collections import deque
from contextlib import contextmanager
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

_OTHER_DB_MOD = sys.modules.get("backend.db") if __name__ == "db" else sys.modules.get("db")
STATE_LOCK: threading.Lock = getattr(_OTHER_DB_MOD, "STATE_LOCK", None) or threading.Lock()
_INIT_LOCK: threading.RLock = getattr(_OTHER_DB_MOD, "_INIT_LOCK", None) or threading.RLock()
_INITIALIZED_PATHS: set[str] = getattr(_OTHER_DB_MOD, "_INITIALIZED_PATHS", None)
if _INITIALIZED_PATHS is None:
    _INITIALIZED_PATHS = set()
_PG_POOL_LOCK: threading.RLock = getattr(_OTHER_DB_MOD, "_PG_POOL_LOCK", None) or threading.RLock()
_PG_POOLS: dict[str, Any] = getattr(_OTHER_DB_MOD, "_PG_POOLS", None)
if _PG_POOLS is None:
    _PG_POOLS = {}
_SQLITE_POOL_LOCK: threading.RLock = getattr(_OTHER_DB_MOD, "_SQLITE_POOL_LOCK", None) or threading.RLock()
_SQLITE_POOLS: dict[tuple[str, int, int], Any] = getattr(_OTHER_DB_MOD, "_SQLITE_POOLS", None)
if _SQLITE_POOLS is None:
    _SQLITE_POOLS = {}
_MATTERS_COLUMNS_CACHE: dict[tuple[str, int, int], frozenset[str]] = getattr(
    _OTHER_DB_MOD, "_MATTERS_COLUMNS_CACHE", None
)
if _MATTERS_COLUMNS_CACHE is None:
    _MATTERS_COLUMNS_CACHE = {}

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(SCRIPT_DIR))
DATA_DIR = os.environ.get("FLIGHTDECK_DATA_DIR", os.path.join(PROJECT_DIR, "data"))
DB_PATH = os.environ.get("FLIGHTDECK_DB_PATH", os.path.join(DATA_DIR, "flightdeck.db"))
LEGACY_STATE_PATH = os.path.join(DATA_DIR, "pipeline_state.json")

DEFAULT_TENANT_ID = (
    os.environ.get("FLIGHTDECK_DEFAULT_TENANT_ID", "internal").strip().lower() or "internal"
)
INTERNAL_TENANT_ID = DEFAULT_TENANT_ID
DEFAULT_MATTER_ID = "MAT-20261216-001"
TENANT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

_CURRENT_TENANT_ID: contextvars.ContextVar[str] = getattr(
    _OTHER_DB_MOD, "_CURRENT_TENANT_ID", None
) or contextvars.ContextVar("flightdeck_current_tenant_id", default=DEFAULT_TENANT_ID)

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

ENTITY_PRICING_DEFAULTS: dict[str, dict[str, float]] = {
    "SpatialOps": {"full": 4800.0, "partner": 3600.0, "overhead": 1420.0},
    "SLCreations": {"full": 220.0, "partner": 165.0, "overhead": 65.0},
    "FieldIT": {"full": 520.0, "partner": 390.0, "overhead": 170.0},
    "FieldIT-WhiteLabel": {"full": 520.0, "partner": 390.0, "overhead": 170.0},
    "Defiant Fungi": {"full": 180.0, "partner": 135.0, "overhead": 60.0},
}


def entity_defaults(entity: str) -> dict[str, float]:
    return ENTITY_PRICING_DEFAULTS.get(entity, ENTITY_PRICING_DEFAULTS["SpatialOps"])


PAYMENT_TERMS_DAYS: dict[str, int] = {
    "Due on Receipt": 0,
    "Net 15": 15,
    "Net 30": 30,
    "Net 45": 45,
}
VALID_PAYMENT_TERMS = ("Due on Receipt", "Net 15", "Net 30", "Net 45", "Custom")
VALID_PAYMENT_STATUSES = frozenset({"UNPAID", "DEPOSIT_PAID", "PAID"})
VALID_DEPOSIT_TYPES = ("percent", "flat")


def _parse_iso_date(val: str) -> dt.date | None:
    raw = str(val or "").strip()[:10]
    if not raw:
        return None
    try:
        return dt.date.fromisoformat(raw)
    except ValueError:
        return None


def calculate_due_date(issue_date: str, payment_terms: str, custom_due_date: str = "") -> str:
    """Calculate ISO YYYY-MM-DD due date from issue_date and payment_terms."""
    base = _parse_iso_date(issue_date) or dt.datetime.now(dt.UTC).date()
    terms = str(payment_terms or "Net 15").strip()
    if terms == "Custom":
        parsed_custom = _parse_iso_date(custom_due_date)
        return parsed_custom.isoformat() if parsed_custom else base.isoformat()
    days = PAYMENT_TERMS_DAYS.get(terms, 15)
    return (base + dt.timedelta(days=days)).isoformat()


def _parse_strict_int(raw: Any, *, field: str) -> int:
    """Parse a finite integer field, rejecting booleans, None, NaN, inf/-inf, and non-integer values."""
    if raw is None:
        raise ValueError(f"invalid {field}: integer value is required")
    if isinstance(raw, bool):
        raise ValueError(f"invalid {field}: boolean value is not allowed")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer():
            raise ValueError(f"invalid {field}: must be a finite integer")
        return int(raw)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ValueError(f"invalid {field}: integer value is required")
        try:
            return int(text)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid {field}: {raw!r}") from exc
    raise ValueError(f"invalid {field}: {raw!r}")


def normalize_line_item(raw: dict[str, Any], sort_order: int = 0) -> dict[str, Any]:
    """Sanitize and normalize a quote line item dict with deterministic finite line_total."""
    title = str(raw.get("title") or "").strip()[:200] or "Custom Line Item"
    category = str(raw.get("category") or "Services").strip()[:64] or "Services"
    unit_label = str(raw.get("unit_label") or "hrs").strip()[:32] or "hrs"
    quantity_raw = raw["quantity"] if "quantity" in raw else 1.0
    quantity = max(0.0, _parse_finite_float(quantity_raw, field="quantity"))
    unit_rate_raw = raw["unit_rate"] if "unit_rate" in raw else 0.0
    unit_rate = max(0.0, _parse_finite_float(unit_rate_raw, field="unit_rate"))
    sort_order_raw = raw["sort_order"] if "sort_order" in raw else sort_order
    parsed_sort_order = _parse_strict_int(sort_order_raw, field="sort_order")
    taxable_raw = raw.get("taxable", True)
    if isinstance(taxable_raw, str):
        taxable = taxable_raw.strip().lower() not in ("0", "false", "no", "off")
    else:
        taxable = bool(taxable_raw)
    raw_total = quantity * unit_rate
    if not math.isfinite(raw_total):
        raise ValueError("invalid line_total: must be a finite number")
    line_total = round(raw_total, 2)
    if not math.isfinite(line_total):
        raise ValueError("invalid line_total: must be a finite number")
    return {
        "sort_order": parsed_sort_order,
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
    breakdown: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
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
        items: list[dict[str, Any]] = []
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
    line_items: list[dict[str, Any]],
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
) -> dict[str, Any]:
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
VALID_ROLES = frozenset({"internal_admin", "tenant_operator", "tenant_viewer"})
CANONICAL_MATTER_ID_RE = re.compile(r"^MAT-\d{8}-\d{3}$")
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


def validate_tenant_id(tenant_id: Any) -> str:
    """Validate and normalize a mandatory tenant_id (fail-closed, never defaults)."""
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


def get_header_ci(headers: Any, name: str) -> str:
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
    query: dict[str, list[str]] | None = None,
    body: dict[str, Any] | None = None,
) -> str:
    """Resolve and validate tenant_id from request context, header, query string, or body.

    Fails closed when tenant_id is omitted, invalid, or inconsistent across sources.
    Never defaults to 'internal'.
    """
    candidates: list[str] = []

    principal = get_handler_principal(handler)
    if not principal.is_admin() and principal.tenant_id:
        candidates.append(principal.tenant_id)

    attr_tid = getattr(handler, "tenant_id", None)
    if attr_tid is not None and str(attr_tid).strip() != "":
        candidates.append(str(attr_tid))

    hdr_tid = get_header_ci(getattr(handler, "headers", None), "X-Tenant-Id")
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

    if not candidates and principal.auth_method == "telegram_init_data" and principal.tenant_id:
        candidates.append(principal.tenant_id)

    if not candidates:
        raise ValueError("missing_tenant_id")

    validated = [validate_tenant_id(c) for c in candidates]
    if len(set(validated)) > 1:
        raise ValueError("tenant_id_mismatch")
    return validated[0]


def get_current_tenant_id() -> str:
    return validate_tenant_id(_CURRENT_TENANT_ID.get())


def set_current_tenant_id(tenant_id: str) -> contextvars.Token[str]:
    return _CURRENT_TENANT_ID.set(validate_tenant_id(tenant_id))


@contextlib.contextmanager
def tenant_scope(tenant_id: str) -> Iterator[str]:
    tid = validate_tenant_id(tenant_id)
    token = _CURRENT_TENANT_ID.set(tid)
    try:
        yield tid
    finally:
        _CURRENT_TENANT_ID.reset(token)


def _resolve_tenant(tenant_id: str | None = None) -> str:
    if tenant_id is None or (isinstance(tenant_id, str) and not tenant_id.strip()):
        return get_current_tenant_id()
    return validate_tenant_id(tenant_id)


def validate_matter_id(matter_id: Any) -> str:
    if not isinstance(matter_id, str):
        raise ValueError("invalid_matter_id")
    mid = matter_id.strip()
    if not CANONICAL_MATTER_ID_RE.fullmatch(mid):
        raise ValueError(f"invalid_matter_id: {mid!r}")
    return mid


MATTER_SORT_CLAUSES: dict[str, str] = {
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

_PLAN_CODE_TO_ID: dict[str, str] = {
    "starter": "fieldit_starter",
    "pro": "fieldit_pro",
    "enterprise": "fieldit_enterprise",
}
_PLAN_ID_TO_CODE: dict[str, str] = {v: k for k, v in _PLAN_CODE_TO_ID.items()}


def _normalize_plan_code(raw: Any, default: str = "starter") -> str:
    val = str(raw or "").strip().lower()
    if not val:
        return default
    if val in _PLAN_ID_TO_CODE:
        return _PLAN_ID_TO_CODE[val]
    if val.startswith("fieldit_"):
        return val[len("fieldit_"):] or default
    return val


def _normalize_plan_id(raw: Any, default: str = "fieldit_starter") -> str:
    val = str(raw or "").strip().lower()
    if not val:
        return default
    if val in _PLAN_CODE_TO_ID:
        return _PLAN_CODE_TO_ID[val]
    if val.startswith("fieldit_"):
        return val
    return f"fieldit_{val}"


_POSTGRES_SCHEMA_STATEMENTS: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS tenants (
        tenant_id TEXT PRIMARY KEY,
        name TEXT NOT NULL DEFAULT '',
        plan TEXT NOT NULL DEFAULT 'internal',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CONSTRAINT chk_tenants_tenant_id_nonempty CHECK (length(trim(tenant_id)) > 0)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS matter_sequences (
        tenant_id TEXT NOT NULL REFERENCES tenants(tenant_id) ON DELETE CASCADE,
        date_ymd TEXT NOT NULL,
        last_seq INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (tenant_id, date_ymd)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS matters (
        tenant_id TEXT NOT NULL REFERENCES tenants(tenant_id) ON DELETE CASCADE,
        matter_id TEXT NOT NULL,
        revision TEXT NOT NULL DEFAULT 'v1.1',
        entity TEXT NOT NULL DEFAULT 'SpatialOps',
        isolated INTEGER NOT NULL DEFAULT 1,
        selected_stage TEXT NOT NULL DEFAULT '03-m1',
        frozen_release INTEGER NOT NULL DEFAULT 0,
        pricing_tier TEXT NOT NULL DEFAULT 'PARTNER_25',
        full_value_usd DOUBLE PRECISION NOT NULL DEFAULT 4800.0,
        overhead_floor_usd DOUBLE PRECISION NOT NULL DEFAULT 1420.0,
        quote_usd DOUBLE PRECISION NOT NULL DEFAULT 3600.0,
        quote_breakdown TEXT NOT NULL DEFAULT '',
        webhook_queue_count INTEGER NOT NULL DEFAULT 4,
        idempotency_locked INTEGER NOT NULL DEFAULT 1,
        nickname TEXT NOT NULL DEFAULT '',
        intake_summary TEXT NOT NULL DEFAULT '',
        discovery_json TEXT NOT NULL DEFAULT '',
        viability_score DOUBLE PRECISION,
        viability_factors TEXT NOT NULL DEFAULT '',
        tax_rate_pct DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        tax_exempt INTEGER NOT NULL DEFAULT 0,
        deposit_type TEXT NOT NULL DEFAULT 'percent',
        deposit_value DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        payment_terms TEXT NOT NULL DEFAULT 'Net 15',
        issue_date TEXT NOT NULL DEFAULT '',
        due_date TEXT NOT NULL DEFAULT '',
        client_name TEXT NOT NULL DEFAULT '',
        client_company TEXT NOT NULL DEFAULT '',
        client_email TEXT NOT NULL DEFAULT '',
        client_address TEXT NOT NULL DEFAULT '',
        cad_archetype TEXT NOT NULL DEFAULT '',
        payment_status TEXT NOT NULL DEFAULT 'UNPAID',
        payment_link_url TEXT NOT NULL DEFAULT '',
        deposit_paid_at TEXT NOT NULL DEFAULT '',
        paid_at TEXT NOT NULL DEFAULT '',
        archived INTEGER NOT NULL DEFAULT 0,
        is_demo INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (tenant_id, matter_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS quote_line_items (
        id BIGSERIAL PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        matter_id TEXT NOT NULL,
        sort_order INTEGER NOT NULL DEFAULT 0,
        title TEXT NOT NULL,
        category TEXT NOT NULL DEFAULT 'Services',
        quantity DOUBLE PRECISION NOT NULL DEFAULT 1.0,
        unit_label TEXT NOT NULL DEFAULT 'hrs',
        unit_rate DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        taxable INTEGER NOT NULL DEFAULT 1,
        line_total DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS stage_gates (
        tenant_id TEXT NOT NULL,
        matter_id TEXT NOT NULL,
        stage_code TEXT NOT NULL,
        verdict TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (tenant_id, matter_id, stage_code),
        FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
    )
    """,
    """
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
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS webhook_idempotency (
        tenant_id TEXT NOT NULL,
        idempotency_key TEXT NOT NULL,
        matter_id TEXT NOT NULL,
        payload_sha256 TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'n8n',
        received_at TEXT NOT NULL,
        PRIMARY KEY (tenant_id, idempotency_key),
        FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS events (
        id BIGSERIAL PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        matter_id TEXT NOT NULL,
        ts TEXT NOT NULL,
        actor TEXT NOT NULL,
        msg TEXT NOT NULL,
        FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS plans (
        plan_code TEXT PRIMARY KEY,
        plan_id TEXT NOT NULL DEFAULT '',
        display_name TEXT NOT NULL DEFAULT '',
        name TEXT NOT NULL DEFAULT '',
        description TEXT NOT NULL DEFAULT '',
        monthly_price_usd DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        monthly_price_cents INTEGER NOT NULL DEFAULT 0,
        currency TEXT NOT NULL DEFAULT 'usd',
        stripe_price_id TEXT NOT NULL DEFAULT '',
        seat_limit INTEGER NOT NULL DEFAULT 1,
        max_matters INTEGER NOT NULL DEFAULT 10,
        monthly_matter_quota INTEGER NOT NULL DEFAULT 10,
        max_compiles_per_month INTEGER NOT NULL DEFAULT 30,
        monthly_compile_quota INTEGER NOT NULL DEFAULT 30,
        features_json TEXT NOT NULL DEFAULT '[]',
        active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS subscriptions (
        tenant_id TEXT PRIMARY KEY,
        entity TEXT NOT NULL DEFAULT 'FieldIT',
        plan_code TEXT NOT NULL DEFAULT 'starter' REFERENCES plans(plan_code),
        plan_id TEXT NOT NULL DEFAULT 'fieldit_starter',
        status TEXT NOT NULL DEFAULT 'inactive',
        stripe_customer_id TEXT NOT NULL DEFAULT '',
        stripe_subscription_id TEXT NOT NULL DEFAULT '',
        seat_count INTEGER NOT NULL DEFAULT 1,
        active_seats INTEGER NOT NULL DEFAULT 1,
        current_period_start TEXT,
        current_period_end TEXT DEFAULT '',
        grace_until TEXT DEFAULT '',
        cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
        provisioned INTEGER NOT NULL DEFAULT 0,
        last_payment_error TEXT NOT NULL DEFAULT '',
        last_synced_at TEXT DEFAULT '',
        created_at TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS usage_events (
        id BIGSERIAL PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        matter_id TEXT NOT NULL DEFAULT '',
        event_type TEXT NOT NULL,
        quantity INTEGER NOT NULL DEFAULT 1,
        stage_code TEXT NOT NULL DEFAULT '',
        billing_period TEXT NOT NULL DEFAULT '',
        idempotency_key TEXT NOT NULL DEFAULT '',
        metadata_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS billing_sync_events (
        event_id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        event_type TEXT NOT NULL,
        payload_sha256 TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'applied',
        received_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS stripe_webhook_events (
        event_id TEXT PRIMARY KEY,
        event_type TEXT NOT NULL,
        tenant_id TEXT NOT NULL DEFAULT '',
        payload_sha256 TEXT NOT NULL,
        received_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tenant_brands (
        subdomain_slug TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL DEFAULT '',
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
        website_enabled INTEGER NOT NULL DEFAULT 0,
        site_title TEXT NOT NULL DEFAULT '',
        site_description TEXT NOT NULL DEFAULT '',
        base_url TEXT NOT NULL DEFAULT '',
        index_body TEXT NOT NULL DEFAULT '',
        studio_kit_json TEXT NOT NULL DEFAULT '',
        site_enabled INTEGER NOT NULL DEFAULT 0,
        site_config_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS website_enabled INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS site_title TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS site_description TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS base_url TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS index_body TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS site_enabled INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS site_config_json TEXT NOT NULL DEFAULT '{}'",
    """
    CREATE TABLE IF NOT EXISTS tenant_template_defaults (
        tenant_id TEXT NOT NULL,
        template_name TEXT NOT NULL DEFAULT '__shared__',
        enabled INTEGER NOT NULL DEFAULT 1,
        defaults_json TEXT NOT NULL DEFAULT '{}',
        enabled_templates_json TEXT NOT NULL DEFAULT '[]',
        shared_defaults_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL,
        PRIMARY KEY (tenant_id, template_name)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tenant_api_keys (
        id BIGSERIAL PRIMARY KEY,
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
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_events_matter_id ON events (tenant_id, matter_id, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_events_tenant_id_desc ON events (tenant_id, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_triage_items_matter_id ON triage_items (tenant_id, matter_id)",
    "CREATE INDEX IF NOT EXISTS idx_matters_updated_at ON matters (tenant_id, updated_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_webhook_idempotency_matter_id ON webhook_idempotency (tenant_id, matter_id)",
    "CREATE INDEX IF NOT EXISTS idx_quote_line_items_matter_sort ON quote_line_items (tenant_id, matter_id, sort_order, id)",
    "CREATE INDEX IF NOT EXISTS idx_tenant_api_keys_hash ON tenant_api_keys (key_hash)",
    "CREATE INDEX IF NOT EXISTS idx_tenant_api_keys_prefix ON tenant_api_keys (key_prefix)",
    "CREATE INDEX IF NOT EXISTS idx_tenant_api_keys_tenant ON tenant_api_keys (tenant_id)",
    "CREATE INDEX IF NOT EXISTS idx_subscriptions_status ON subscriptions (status)",
    "CREATE INDEX IF NOT EXISTS idx_subscriptions_stripe_customer ON subscriptions (stripe_customer_id)",
    "CREATE INDEX IF NOT EXISTS idx_subscriptions_stripe_sub ON subscriptions (stripe_subscription_id)",
    "CREATE INDEX IF NOT EXISTS idx_usage_events_tenant_created ON usage_events (tenant_id, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_usage_events_tenant_period ON usage_events (tenant_id, billing_period, event_type)",
    "CREATE INDEX IF NOT EXISTS idx_usage_events_matter_id ON usage_events (matter_id)",
    "CREATE INDEX IF NOT EXISTS idx_billing_sync_events_tenant ON billing_sync_events (tenant_id, received_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_plans_plan_id ON plans (plan_id)",
    "CREATE INDEX IF NOT EXISTS idx_tenant_brands_updated_at ON tenant_brands (updated_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_tenant_brands_tenant_id ON tenant_brands (tenant_id, subdomain_slug)",
    "CREATE INDEX IF NOT EXISTS idx_tenant_template_defaults_updated_at ON tenant_template_defaults (updated_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_tenant_template_defaults_tenant ON tenant_template_defaults (tenant_id, template_name)",
]

_RLS_TABLES = (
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

_POSTGRES_MATTERS_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("tax_rate_pct", "DOUBLE PRECISION NOT NULL DEFAULT 0.0"),
    ("tax_exempt", "INTEGER NOT NULL DEFAULT 0"),
    ("deposit_type", "TEXT NOT NULL DEFAULT 'percent'"),
    ("deposit_value", "DOUBLE PRECISION NOT NULL DEFAULT 0.0"),
    ("payment_terms", "TEXT NOT NULL DEFAULT 'Net 15'"),
    ("issue_date", "TEXT NOT NULL DEFAULT ''"),
    ("due_date", "TEXT NOT NULL DEFAULT ''"),
    ("client_name", "TEXT NOT NULL DEFAULT ''"),
    ("client_company", "TEXT NOT NULL DEFAULT ''"),
    ("client_email", "TEXT NOT NULL DEFAULT ''"),
    ("client_address", "TEXT NOT NULL DEFAULT ''"),
    ("payment_status", "TEXT NOT NULL DEFAULT 'UNPAID'"),
    ("payment_link_url", "TEXT NOT NULL DEFAULT ''"),
    ("deposit_paid_at", "TEXT NOT NULL DEFAULT ''"),
    ("paid_at", "TEXT NOT NULL DEFAULT ''"),
    ("viability_score", "DOUBLE PRECISION"),
    ("viability_factors", "TEXT NOT NULL DEFAULT ''"),
    ("is_demo", "INTEGER NOT NULL DEFAULT 0"),
)

_POSTGRES_RLS_HELPER_FUNCTIONS: tuple[str, ...] = (
    """
    CREATE OR REPLACE FUNCTION resolve_tenant_api_key_by_prefix(p_key_prefix TEXT)
    RETURNS TABLE (
        id BIGINT,
        key_hash TEXT,
        key_prefix TEXT,
        tenant_id TEXT,
        role TEXT,
        allowed_avenues TEXT,
        label TEXT,
        expires_at TEXT,
        revoked INTEGER,
        revoked_at TEXT,
        created_at TEXT
    )
    LANGUAGE sql
    SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
        SELECT id, key_hash, key_prefix, tenant_id, role, allowed_avenues,
               label, expires_at, revoked, revoked_at, created_at
        FROM tenant_api_keys
        WHERE key_prefix = p_key_prefix
    $$
    """,
    """
    CREATE OR REPLACE FUNCTION list_tenant_api_keys_admin()
    RETURNS TABLE (
        id BIGINT,
        key_prefix TEXT,
        tenant_id TEXT,
        role TEXT,
        allowed_avenues TEXT,
        label TEXT,
        expires_at TEXT,
        revoked INTEGER,
        revoked_at TEXT,
        created_at TEXT
    )
    LANGUAGE sql
    SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
        SELECT id, key_prefix, tenant_id, role, allowed_avenues,
               label, expires_at, revoked, revoked_at, created_at
        FROM tenant_api_keys
        ORDER BY id DESC
    $$
    """,
    """
    CREATE OR REPLACE FUNCTION revoke_tenant_api_key_scoped(
        p_key_id BIGINT,
        p_key_prefix TEXT,
        p_revoked_at TEXT
    )
    RETURNS INTEGER
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
    DECLARE
        affected INTEGER := 0;
    BEGIN
        IF p_key_id IS NOT NULL THEN
            UPDATE tenant_api_keys
            SET revoked = 1, revoked_at = p_revoked_at
            WHERE id = p_key_id AND revoked = 0;
        ELSE
            UPDATE tenant_api_keys
            SET revoked = 1, revoked_at = p_revoked_at
            WHERE key_prefix = p_key_prefix AND revoked = 0;
        END IF;
        GET DIAGNOSTICS affected = ROW_COUNT;
        RETURN affected;
    END;
    $$
    """,
    """
    CREATE OR REPLACE FUNCTION resolve_subscription_by_stripe(
        p_sub_id TEXT,
        p_cust_id TEXT
    )
    RETURNS SETOF subscriptions
    LANGUAGE sql
    SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
        SELECT *
        FROM subscriptions
        WHERE (p_sub_id <> '' AND stripe_subscription_id = p_sub_id)
           OR (p_cust_id <> '' AND stripe_customer_id = p_cust_id)
        ORDER BY CASE WHEN p_sub_id <> '' AND stripe_subscription_id = p_sub_id THEN 0 ELSE 1 END
        LIMIT 1
    $$
    """,
    """
    CREATE OR REPLACE FUNCTION list_tenant_brands_admin()
    RETURNS SETOF tenant_brands
    LANGUAGE sql
    SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
        SELECT *
        FROM tenant_brands
        ORDER BY subdomain_slug ASC
    $$
    """,
    "REVOKE ALL ON FUNCTION resolve_tenant_api_key_by_prefix(TEXT) FROM PUBLIC",
    "REVOKE ALL ON FUNCTION list_tenant_api_keys_admin() FROM PUBLIC",
    "REVOKE ALL ON FUNCTION revoke_tenant_api_key_scoped(BIGINT, TEXT, TEXT) FROM PUBLIC",
    "REVOKE ALL ON FUNCTION resolve_subscription_by_stripe(TEXT, TEXT) FROM PUBLIC",
    "REVOKE ALL ON FUNCTION list_tenant_brands_admin() FROM PUBLIC",
    """
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flightdeck_app') THEN
            GRANT EXECUTE ON FUNCTION resolve_tenant_api_key_by_prefix(TEXT) TO flightdeck_app;
            GRANT EXECUTE ON FUNCTION list_tenant_api_keys_admin() TO flightdeck_app;
            GRANT EXECUTE ON FUNCTION revoke_tenant_api_key_scoped(BIGINT, TEXT, TEXT) TO flightdeck_app;
            GRANT EXECUTE ON FUNCTION resolve_subscription_by_stripe(TEXT, TEXT) TO flightdeck_app;
            GRANT EXECUTE ON FUNCTION list_tenant_brands_admin() TO flightdeck_app;
        END IF;
    END
    $$
    """,
)

DEFAULT_PLANS: list[dict[str, Any]] = [
    {
        "plan_code": "starter",
        "plan_id": "fieldit_starter",
        "display_name": "FieldIT Starter",
        "name": "FieldIT Starter",
        "description": "Solo field operator workspace with white-label deliverables and offline entitlement caching.",
        "stripe_price_id": "price_fieldit_starter_monthly",
        "monthly_price_usd": 49.0,
        "monthly_price_cents": 4900,
        "currency": "usd",
        "seat_limit": 2,
        "max_matters": 10,
        "monthly_matter_quota": 15,
        "max_compiles_per_month": 30,
        "monthly_compile_quota": 40,
        "features": [
            "Up to 10 active FieldIT matters",
            "30 Typst PDF compiles / month",
            "White-label deliverables (no parent marks)",
            "Offline-first SQLite entitlement cache",
        ],
    },
    {
        "plan_code": "pro",
        "plan_id": "fieldit_pro",
        "display_name": "FieldIT Pro",
        "name": "FieldIT Pro",
        "description": "Growing field IT crew with multi-seat access, higher monthly matter quotas, and priority Typst compiles.",
        "stripe_price_id": "price_fieldit_pro_monthly",
        "monthly_price_usd": 149.0,
        "monthly_price_cents": 14900,
        "currency": "usd",
        "seat_limit": 10,
        "max_matters": 50,
        "monthly_matter_quota": 100,
        "max_compiles_per_month": 200,
        "monthly_compile_quota": 300,
        "features": [
            "Up to 50 active FieldIT matters",
            "200 Typst PDF compiles / month",
            "Automated Stripe dunning & 72h grace window",
            "White-label + parametric CAD pipeline",
        ],
    },
    {
        "plan_code": "enterprise",
        "plan_id": "fieldit_enterprise",
        "display_name": "FieldIT Enterprise",
        "name": "FieldIT Enterprise",
        "description": "Multi-site MSP fleet workspace with high-volume matter throughput and extended seat capacity.",
        "stripe_price_id": "price_fieldit_enterprise_monthly",
        "monthly_price_usd": 399.0,
        "monthly_price_cents": 39900,
        "currency": "usd",
        "seat_limit": 50,
        "max_matters": 500,
        "monthly_matter_quota": 1000,
        "max_compiles_per_month": 2000,
        "monthly_compile_quota": 3000,
        "features": [
            "Up to 500 active FieldIT matters",
            "2,000 Typst PDF compiles / month",
            "Self-serve Stripe Customer Portal",
            "Dedicated SLA & multi-tech dispatch seats",
        ],
    },
]
DEFAULT_BILLING_PLANS: list[dict[str, Any]] = DEFAULT_PLANS

def utc_now() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class MatterFrozenError(PermissionError):
    """Raised when a mutation attempts to overwrite a matter with frozen_release already set."""


class StateConflictError(Exception):
    """Raised when POST /api/state supplies a stale base_updated_at timestamp."""

    def __init__(
        self,
        server_state: dict[str, Any],
        base_updated_at: str,
        server_updated_at: str,
    ) -> None:
        super().__init__("STATE_CONFLICT")
        self.server_state = server_state
        self.base_updated_at = base_updated_at
        self.server_updated_at = server_updated_at


def parse_iso_utc(raw: Any) -> dt.datetime | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = dt.datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.UTC)
        return parsed.astimezone(dt.UTC)
    except ValueError:
        return None


def get_database_url() -> str:
    return (os.environ.get("DATABASE_URL") or os.environ.get("FLIGHTDECK_DATABASE_URL") or "").strip()


def get_database_admin_url() -> str:
    return (
        os.environ.get("DATABASE_ADMIN_URL")
        or os.environ.get("FLIGHTDECK_DATABASE_ADMIN_URL")
        or ""
    ).strip()


def is_postgres_enabled() -> bool:
    return bool(get_database_url())


def storage_backend_name() -> str:
    return "postgres-rls" if is_postgres_enabled() else "sqlite-wal"


def reset_init_state() -> None:
    """Clear cached initialized DB keys, close SQLite pools, and clear schema caches."""
    with _INIT_LOCK:
        _INITIALIZED_PATHS.clear()
    close_sqlite_pools()


def close_sqlite_pools() -> None:
    """Close all idle pooled SQLite connections and clear cached schema metadata."""
    conns_to_close: list[sqlite3.Connection] = []
    with _SQLITE_POOL_LOCK:
        for bucket in list(_SQLITE_POOLS.values()):
            bucket.closed = True
            while bucket.idle:
                conns_to_close.append(bucket.idle.pop())
        _SQLITE_POOLS.clear()
        _MATTERS_COLUMNS_CACHE.clear()
    for conn in conns_to_close:
        try:
            conn.close()
        except Exception as exc:
            print(f"[flightdeck-db] sqlite pool close warning: {exc}", file=sys.stderr, flush=True)


def close_pg_pools() -> None:
    """Close all open PostgreSQL connection pools (used on shutdown or between tests)."""
    with _PG_POOL_LOCK:
        for pool in list(_PG_POOLS.values()):
            try:
                pool.close()
            except Exception as exc:
                print(f"[flightdeck-db] pool close warning: {exc}", file=sys.stderr, flush=True)
        _PG_POOLS.clear()


def _get_pg_pool(dsn: str | None = None) -> Any:
    target_dsn = (dsn or get_database_url()).strip()
    if not target_dsn:
        raise RuntimeError("DATABASE_URL is not configured")
    with _PG_POOL_LOCK:
        pool = _PG_POOLS.get(target_dsn)
        if pool is None:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool

            min_size = max(1, int(os.environ.get("PG_POOL_MIN_SIZE", "1")))
            max_size = max(min_size, int(os.environ.get("PG_POOL_MAX_SIZE", "10")))
            pool = ConnectionPool(
                conninfo=target_dsn,
                min_size=min_size,
                max_size=max_size,
                kwargs={"row_factory": dict_row},
                open=True,
            )
            _PG_POOLS[target_dsn] = pool
        return pool


@contextlib.contextmanager
def pg_transaction(tenant_id: str | None = None, *, dsn: str | None = None) -> Iterator[Any]:
    """Open a PostgreSQL transaction and bind SET LOCAL app.current_tenant_id before any query."""
    tid = _resolve_tenant(tenant_id)
    pool = _get_pg_pool(dsn=dsn)
    with pool.connection() as conn:
        with conn.transaction():
            conn.execute("SELECT set_config('app.current_tenant_id', %s, true)", (tid,))
            yield conn


def _init_key() -> str:
    if is_postgres_enabled():
        return f"pg:{get_database_url()}"
    return os.path.abspath(DB_PATH)


def _ensure_initialized() -> None:
    key = _init_key()
    with _INIT_LOCK:
        if key in _INITIALIZED_PATHS:
            return
        init_db()
        _INITIALIZED_PATHS.add(key)


@dataclass
class _SQLitePoolBucket:
    idle: deque[sqlite3.Connection] = field(default_factory=deque)
    checked_out: int = 0
    closed: bool = False


class _PooledSQLiteConnection:
    """Single-owner checkout proxy over a pooled sqlite3.Connection."""

    __slots__ = ("_conn",)
    _is_sqlite_lease = True

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn: sqlite3.Connection | None = conn

    def _require_open(self) -> sqlite3.Connection:
        conn = self._conn
        if conn is None:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        return conn

    def _invalidate(self) -> None:
        self._conn = None

    def execute(self, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
        return self._require_open().execute(*args, **kwargs)

    def executemany(self, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
        return self._require_open().executemany(*args, **kwargs)

    def executescript(self, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
        return self._require_open().executescript(*args, **kwargs)

    def cursor(self, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
        return self._require_open().cursor(*args, **kwargs)

    def commit(self) -> None:
        self._require_open().commit()

    def rollback(self) -> None:
        self._require_open().rollback()

    def set_trace_callback(self, callback: Any) -> None:
        self._require_open().set_trace_callback(callback)

    @property
    def in_transaction(self) -> bool:
        return self._require_open().in_transaction

    @property
    def row_factory(self) -> Any:
        return self._require_open().row_factory

    @row_factory.setter
    def row_factory(self, value: Any) -> None:
        self._require_open().row_factory = value

    def __getattr__(self, name: str) -> Any:
        return getattr(self._require_open(), name)


def _is_sqlite_conn(conn: Any) -> bool:
    return isinstance(conn, (sqlite3.Connection, _PooledSQLiteConnection)) or bool(
        getattr(conn, "_is_sqlite_lease", False)
    )


def _sqlite_pool_max_size() -> int:
    raw = os.environ.get("FLIGHTDECK_SQLITE_POOL_SIZE", "8").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return 8


def _sqlite_file_key(abs_path: str) -> tuple[str, int, int] | None:
    try:
        st = os.stat(abs_path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return (abs_path, st.st_dev, st.st_ino)


def _evict_stale_sqlite_entries_locked(abs_path: str, active_key: tuple[str, int, int] | None) -> list[sqlite3.Connection]:
    conns_to_close: list[sqlite3.Connection] = []
    stale_pool_keys = [k for k in _SQLITE_POOLS if k[0] == abs_path and k != active_key]
    for stale_key in stale_pool_keys:
        bucket = _SQLITE_POOLS.pop(stale_key, None)
        if bucket is not None:
            bucket.closed = True
            while bucket.idle:
                conns_to_close.append(bucket.idle.pop())
    stale_schema_keys = [k for k in _MATTERS_COLUMNS_CACHE if k[0] == abs_path and k != active_key]
    for stale_key in stale_schema_keys:
        _MATTERS_COLUMNS_CACHE.pop(stale_key, None)
    return conns_to_close


def _close_sqlite_conns(conns: list[sqlite3.Connection]) -> None:
    for conn in conns:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def _open_sqlite_connection(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA synchronous=NORMAL;")
    except BaseException:
        try:
            conn.close()
        except sqlite3.Error:
            pass
        raise
    return conn


def _checkout_sqlite_conn(
    abs_path: str,
    *,
    file_key: tuple[str, int, int] | None = None,
) -> tuple[sqlite3.Connection, _SQLitePoolBucket | None, tuple[str, int, int] | None, bool]:
    key = file_key if file_key is not None else _sqlite_file_key(abs_path)
    max_size = _sqlite_pool_max_size()
    stale_to_close: list[sqlite3.Connection] = []
    bucket: _SQLitePoolBucket | None = None
    pooled = False

    if key is not None:
        with _SQLITE_POOL_LOCK:
            stale_to_close = _evict_stale_sqlite_entries_locked(abs_path, key)
            bucket = _SQLITE_POOLS.get(key)
            if bucket is None:
                bucket = _SQLitePoolBucket()
                _SQLITE_POOLS[key] = bucket
            if bucket.idle:
                conn = bucket.idle.pop()
                bucket.checked_out += 1
                if stale_to_close:
                    _close_sqlite_conns(stale_to_close)
                return conn, bucket, key, True
            if bucket.checked_out < max_size:
                bucket.checked_out += 1
                pooled = True
        if stale_to_close:
            _close_sqlite_conns(stale_to_close)
        try:
            conn = _open_sqlite_connection(abs_path)
        except BaseException:
            if pooled and bucket is not None:
                with _SQLITE_POOL_LOCK:
                    bucket.checked_out = max(0, bucket.checked_out - 1)
            raise
        return conn, bucket if pooled else None, key if pooled else None, pooled

    # DB file does not exist yet: open to create it, then register under its new file identity.
    conn = _open_sqlite_connection(abs_path)
    new_key = _sqlite_file_key(abs_path)
    if new_key is None:
        return conn, None, None, False
    with _SQLITE_POOL_LOCK:
        stale_to_close = _evict_stale_sqlite_entries_locked(abs_path, new_key)
        bucket = _SQLITE_POOLS.get(new_key)
        if bucket is None:
            bucket = _SQLitePoolBucket()
            _SQLITE_POOLS[new_key] = bucket
        if bucket.checked_out < max_size:
            bucket.checked_out += 1
            pooled = True
    if stale_to_close:
        _close_sqlite_conns(stale_to_close)
    return conn, bucket if pooled else None, new_key if pooled else None, pooled


def _return_sqlite_conn(
    raw_conn: sqlite3.Connection,
    bucket: _SQLitePoolBucket | None,
    key: tuple[str, int, int] | None,
    pooled: bool,
    *,
    discard: bool,
) -> None:
    try:
        raw_conn.set_trace_callback(None)
        if raw_conn.row_factory is not sqlite3.Row:
            raw_conn.row_factory = sqlite3.Row
        if raw_conn.in_transaction:
            discard = True
    except sqlite3.Error:
        discard = True

    if not pooled or bucket is None or key is None:
        try:
            raw_conn.close()
        except sqlite3.Error:
            pass
        return

    should_close = discard
    with _SQLITE_POOL_LOCK:
        bucket.checked_out = max(0, bucket.checked_out - 1)
        if not should_close:
            if (
                not bucket.closed
                and _SQLITE_POOLS.get(key) is bucket
                and len(bucket.idle) < _sqlite_pool_max_size()
            ):
                bucket.idle.append(raw_conn)
            else:
                should_close = True
    if should_close:
        try:
            raw_conn.close()
        except sqlite3.Error:
            pass


def _get_matters_columns(
    conn: Any,
    file_key: tuple[str, int, int] | None = None,
) -> frozenset[str]:
    key = file_key if file_key is not None else _sqlite_file_key(os.path.abspath(DB_PATH))
    if key is not None:
        with _SQLITE_POOL_LOCK:
            cached = _MATTERS_COLUMNS_CACHE.get(key)
            if cached is not None:
                return cached
    cols = frozenset(r["name"] for r in conn.execute("PRAGMA table_info(matters)").fetchall())
    if key is not None and cols:
        with _SQLITE_POOL_LOCK:
            _MATTERS_COLUMNS_CACHE[key] = cols
    return cols


def _clear_matters_columns_cache(abs_path: str | None = None) -> None:
    with _SQLITE_POOL_LOCK:
        if abs_path is None:
            _MATTERS_COLUMNS_CACHE.clear()
        else:
            for k in [k for k in _MATTERS_COLUMNS_CACHE if k[0] == abs_path]:
                _MATTERS_COLUMNS_CACHE.pop(k, None)


@contextmanager
def _checkout_sqlite_context(
    abs_path: str,
    *,
    readonly: bool,
    file_key: tuple[str, int, int] | None = None,
) -> Iterator[sqlite3.Connection]:
    raw_conn, bucket, key, pooled = _checkout_sqlite_conn(abs_path, file_key=file_key)
    lease = _PooledSQLiteConnection(raw_conn)
    discard = False
    try:
        yield lease  # type: ignore[misc]
        if readonly:
            if raw_conn.in_transaction:
                try:
                    raw_conn.rollback()
                except sqlite3.Error:
                    discard = True
        else:
            raw_conn.commit()
    except BaseException:
        try:
            raw_conn.rollback()
        except sqlite3.Error:
            discard = True
        raise
    finally:
        lease._invalidate()
        _return_sqlite_conn(raw_conn, bucket, key, pooled, discard=discard)


@contextmanager
def get_conn(db_path: str | None = None, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
    """Yield a pooled local SQLite connection (offline unit-test shim when DATABASE_URL is unset)."""
    target_path = db_path or DB_PATH
    abs_path = os.path.abspath(target_path)
    if not readonly:
        target_dir = os.path.dirname(abs_path) if db_path else DATA_DIR
        os.makedirs(target_dir, exist_ok=True)
    with _checkout_sqlite_context(abs_path, readonly=readonly) as conn:
        yield conn


_DEFAULT_GET_CONN = get_conn


@contextmanager
def _get_existing_readonly_conn() -> Iterator[tuple[sqlite3.Connection | None, tuple[str, int, int] | None]]:
    """Yield (conn, file_key) for an existing SQLite DB without creating files or directories."""
    abs_path = os.path.abspath(DB_PATH)
    key = _sqlite_file_key(abs_path)
    if key is None:
        yield None, None
        return
    if get_conn is not _DEFAULT_GET_CONN:
        try:
            ctx = get_conn(readonly=True)
        except TypeError:
            ctx = get_conn()
        with ctx as conn:
            yield conn, key
        return
    with _checkout_sqlite_context(abs_path, readonly=True, file_key=key) as conn:
        yield conn, key


@contextmanager
def get_write_conn() -> Iterator[sqlite3.Connection]:
    """Yield a local SQLite connection with an immediate write lock acquired before any query."""
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        yield conn


def _apply_postgres_schema(dsn: str) -> None:
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(dsn, row_factory=dict_row, autocommit=False) as conn:
        for stmt in _POSTGRES_SCHEMA_STATEMENTS:
            conn.execute(stmt)
        for col_name, col_ddl in _POSTGRES_MATTERS_MIGRATION_COLUMNS:
            conn.execute(
                f"ALTER TABLE matters ADD COLUMN IF NOT EXISTS {col_name} {col_ddl}"
            )
        conn.execute(
            "ALTER TABLE usage_events ADD COLUMN IF NOT EXISTS idempotency_key TEXT NOT NULL DEFAULT ''"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_usage_events_tenant_idempotency "
            "ON usage_events (tenant_id, idempotency_key) WHERE idempotency_key <> ''"
        )
        conn.execute(
            "ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT ''"
        )
        conn.execute(
            "UPDATE tenant_brands SET tenant_id = subdomain_slug WHERE tenant_id = ''"
        )
        conn.execute(
            "ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS studio_kit_json TEXT NOT NULL DEFAULT ''"
        )
        for fn_stmt in _POSTGRES_RLS_HELPER_FUNCTIONS:
            conn.execute(fn_stmt)
        for tbl in _RLS_TABLES:
            conn.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY")
            conn.execute(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY")
            conn.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {tbl}")
            conn.execute(
                f"CREATE POLICY tenant_isolation ON {tbl} "
                "USING (tenant_id = current_setting('app.current_tenant_id', true)) "
                "WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true))"
            )
        conn.commit()


def _init_postgres_db() -> None:
    admin_dsn = get_database_admin_url()
    app_dsn = get_database_url()
    if admin_dsn:
        _apply_postgres_schema(admin_dsn)
    else:
        # Check if tables were already provisioned by deploy/postgres/init-rls.sql
        # (common when connecting as least-privilege non-superuser role flightdeck_app).
        tables_present = False
        try:
            with pg_transaction(DEFAULT_TENANT_ID, dsn=app_dsn) as conn:
                row = conn.execute(
                    "SELECT to_regclass('public.matters') AS tbl"
                ).fetchone()
                tables_present = bool(row and row.get("tbl"))
        except Exception as exc:
            print(f"[flightdeck-db] schema probe warning: {exc}", file=sys.stderr, flush=True)
            tables_present = False
        if not tables_present:
            _apply_postgres_schema(app_dsn)

    # Seed internal tenant and default matter if internal tenant has no matters yet
    now = utc_now()
    with pg_transaction(DEFAULT_TENANT_ID, dsn=app_dsn) as conn:
        _ensure_tenant_pg(conn, DEFAULT_TENANT_ID, name="Internal Avenues", plan="internal", now=now)
        for plan in DEFAULT_PLANS:
            conn.execute(
                """
                INSERT INTO plans (
                    plan_code, plan_id, display_name, name, description,
                    monthly_price_usd, monthly_price_cents, currency, stripe_price_id,
                    seat_limit, max_matters, monthly_matter_quota,
                    max_compiles_per_month, monthly_compile_quota,
                    features_json, active, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, %s, %s)
                ON CONFLICT (plan_code) DO NOTHING
                """,
                (
                    plan["plan_code"],
                    plan["plan_id"],
                    plan["display_name"],
                    plan["name"],
                    plan["description"],
                    float(plan["monthly_price_usd"]),
                    int(plan["monthly_price_cents"]),
                    plan["currency"],
                    str(plan.get("stripe_price_id") or ""),
                    int(plan["seat_limit"]),
                    int(plan["max_matters"]),
                    int(plan["monthly_matter_quota"]),
                    int(plan["max_compiles_per_month"]),
                    int(plan["monthly_compile_quota"]),
                    json.dumps(plan.get("features") or []),
                    now,
                    now,
                ),
            )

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
    """Idempotently migrate legacy single-tenant SQLite tables to composite-PK tenant_id schema."""
    legacy_tables = [
        t
        for t in ("matters", "quote_line_items", "stage_gates", "triage_items", "webhook_idempotency", "events")
        if _table_exists(conn, t) and "tenant_id" not in _table_columns(conn, t)
    ]
    if not legacy_tables:
        return
    now = utc_now()
    conn.execute("PRAGMA foreign_keys=OFF;")
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tenants (
                tenant_id TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT '',
                plan TEXT NOT NULL DEFAULT 'internal',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT OR IGNORE INTO tenants (tenant_id, name, plan, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (INTERNAL_TENANT_ID, "Internal", "internal", now, now),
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
                    viability_score REAL,
                    viability_factors TEXT NOT NULL DEFAULT '',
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
                    payment_status TEXT NOT NULL DEFAULT 'UNPAID',
                    payment_link_url TEXT NOT NULL DEFAULT '',
                    deposit_paid_at TEXT NOT NULL DEFAULT '',
                    paid_at TEXT NOT NULL DEFAULT '',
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
                    "matter_id", "revision", "entity", "isolated", "selected_stage",
                    "frozen_release", "pricing_tier", "full_value_usd", "overhead_floor_usd",
                    "quote_usd", "quote_breakdown", "webhook_queue_count", "idempotency_locked",
                    "nickname", "intake_summary", "discovery_json", "viability_score", "viability_factors", "tax_rate_pct", "tax_exempt",
                    "deposit_type", "deposit_value", "payment_terms", "issue_date", "due_date",
                    "client_name", "client_company", "client_email", "client_address",
                    "cad_archetype", "payment_status", "payment_link_url", "deposit_paid_at", "paid_at",
                    "archived", "created_at", "updated_at",
                )
                if c in legacy_matter_cols
            ]
            cols_sql = ", ".join(copy_cols)
            conn.execute(
                f"INSERT INTO matters_new (tenant_id, {cols_sql}) "
                f"SELECT 'internal' AS tenant_id, {cols_sql} FROM matters"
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
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON;")


def _init_sqlite_db() -> None:
    with get_conn() as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        _migrate_legacy_tables_to_tenant_schema(conn)
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tenants (
                tenant_id TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT '',
                plan TEXT NOT NULL DEFAULT 'internal',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tenant_sequences (
                tenant_id TEXT NOT NULL,
                date_ymd TEXT NOT NULL,
                last_seq INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (tenant_id, date_ymd),
                FOREIGN KEY (tenant_id) REFERENCES tenants(tenant_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS matter_sequences (
                tenant_id TEXT NOT NULL,
                date_ymd TEXT NOT NULL,
                last_seq INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (tenant_id, date_ymd)
            );

            CREATE TABLE IF NOT EXISTS matters (
                tenant_id TEXT NOT NULL DEFAULT 'internal',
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
                viability_score REAL,
                viability_factors TEXT NOT NULL DEFAULT '',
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
                payment_status TEXT NOT NULL DEFAULT 'UNPAID',
                payment_link_url TEXT NOT NULL DEFAULT '',
                deposit_paid_at TEXT NOT NULL DEFAULT '',
                paid_at TEXT NOT NULL DEFAULT '',
                archived INTEGER NOT NULL DEFAULT 0,
                is_demo INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (tenant_id, matter_id),
                FOREIGN KEY (tenant_id) REFERENCES tenants(tenant_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS quote_line_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL DEFAULT 'internal',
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
                tenant_id TEXT NOT NULL DEFAULT 'internal',
                matter_id TEXT NOT NULL,
                stage_code TEXT NOT NULL,
                verdict TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (tenant_id, matter_id, stage_code),
                FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS triage_items (
                tenant_id TEXT NOT NULL DEFAULT 'internal',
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
                tenant_id TEXT NOT NULL DEFAULT 'internal',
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
                tenant_id TEXT NOT NULL DEFAULT 'internal',
                matter_id TEXT NOT NULL,
                ts TEXT NOT NULL,
                actor TEXT NOT NULL,
                msg TEXT NOT NULL,
                FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS plans (
                plan_code TEXT PRIMARY KEY,
                plan_id TEXT NOT NULL DEFAULT '',
                display_name TEXT NOT NULL DEFAULT '',
                name TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                monthly_price_usd REAL NOT NULL DEFAULT 0.0,
                monthly_price_cents INTEGER NOT NULL DEFAULT 0,
                currency TEXT NOT NULL DEFAULT 'usd',
                stripe_price_id TEXT NOT NULL DEFAULT '',
                seat_limit INTEGER NOT NULL DEFAULT 1,
                max_matters INTEGER NOT NULL DEFAULT 10,
                monthly_matter_quota INTEGER NOT NULL DEFAULT 10,
                max_compiles_per_month INTEGER NOT NULL DEFAULT 30,
                monthly_compile_quota INTEGER NOT NULL DEFAULT 30,
                features_json TEXT NOT NULL DEFAULT '[]',
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS subscriptions (
                tenant_id TEXT PRIMARY KEY,
                entity TEXT NOT NULL DEFAULT 'FieldIT',
                plan_code TEXT NOT NULL DEFAULT 'starter',
                plan_id TEXT NOT NULL DEFAULT 'fieldit_starter',
                status TEXT NOT NULL DEFAULT 'inactive',
                stripe_customer_id TEXT NOT NULL DEFAULT '',
                stripe_subscription_id TEXT NOT NULL DEFAULT '',
                seat_count INTEGER NOT NULL DEFAULT 1,
                active_seats INTEGER NOT NULL DEFAULT 1,
                current_period_start TEXT,
                current_period_end TEXT DEFAULT '',
                grace_until TEXT DEFAULT '',
                cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
                provisioned INTEGER NOT NULL DEFAULT 0,
                last_payment_error TEXT NOT NULL DEFAULT '',
                last_synced_at TEXT DEFAULT '',
                created_at TEXT NOT NULL DEFAULT '',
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
                billing_period TEXT NOT NULL DEFAULT '',
                idempotency_key TEXT NOT NULL DEFAULT '',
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

            CREATE TABLE IF NOT EXISTS stripe_webhook_events (
                event_id TEXT PRIMARY KEY,
                event_type TEXT NOT NULL,
                tenant_id TEXT NOT NULL DEFAULT '',
                payload_sha256 TEXT NOT NULL,
                received_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tenant_brands (
                subdomain_slug TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL DEFAULT '',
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
                website_enabled INTEGER NOT NULL DEFAULT 0,
                site_title TEXT NOT NULL DEFAULT '',
                site_description TEXT NOT NULL DEFAULT '',
                base_url TEXT NOT NULL DEFAULT '',
                index_body TEXT NOT NULL DEFAULT '',
                studio_kit_json TEXT NOT NULL DEFAULT '',
                site_enabled INTEGER NOT NULL DEFAULT 0,
                site_config_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tenant_template_defaults (
                tenant_id TEXT NOT NULL,
                template_name TEXT NOT NULL DEFAULT '__shared__',
                enabled INTEGER NOT NULL DEFAULT 1,
                defaults_json TEXT NOT NULL DEFAULT '{}',
                enabled_templates_json TEXT NOT NULL DEFAULT '[]',
                shared_defaults_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (tenant_id, template_name)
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

            CREATE INDEX IF NOT EXISTS idx_tenant_template_defaults_tenant ON tenant_template_defaults(tenant_id, template_name);
            CREATE INDEX IF NOT EXISTS idx_events_matter_id ON events(matter_id, id DESC);
            CREATE INDEX IF NOT EXISTS idx_events_tenant_matter_id ON events(tenant_id, matter_id, id DESC);
            CREATE INDEX IF NOT EXISTS idx_events_tenant_id_desc ON events(tenant_id, id DESC);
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
            CREATE INDEX IF NOT EXISTS idx_tenant_api_keys_prefix ON tenant_api_keys(key_prefix);
            CREATE INDEX IF NOT EXISTS idx_tenant_api_keys_tenant ON tenant_api_keys(tenant_id);
            CREATE INDEX IF NOT EXISTS idx_subscriptions_status ON subscriptions(status);
            CREATE INDEX IF NOT EXISTS idx_subscriptions_stripe_customer ON subscriptions(stripe_customer_id);
            CREATE INDEX IF NOT EXISTS idx_subscriptions_stripe_sub ON subscriptions(stripe_subscription_id);
            CREATE INDEX IF NOT EXISTS idx_usage_events_tenant_created ON usage_events(tenant_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_usage_events_tenant_period ON usage_events(tenant_id, billing_period, event_type);
            CREATE INDEX IF NOT EXISTS idx_usage_events_matter_id ON usage_events(matter_id);
            CREATE INDEX IF NOT EXISTS idx_billing_sync_events_tenant ON billing_sync_events(tenant_id, received_at DESC);
            CREATE INDEX IF NOT EXISTS idx_plans_plan_id ON plans(plan_id);
            CREATE INDEX IF NOT EXISTS idx_tenant_brands_updated_at ON tenant_brands(updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_tenant_template_defaults_updated_at ON tenant_template_defaults(updated_at DESC);
            """
        )
        for tbl in ("matters", "quote_line_items", "stage_gates", "triage_items", "webhook_idempotency", "events"):
            tcols = {r["name"] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
            if "tenant_id" not in tcols:
                conn.execute(f"ALTER TABLE {tbl} ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'internal'")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_matters_tenant_updated_at ON matters(tenant_id, updated_at DESC)")
        fk_rows = conn.execute("PRAGMA foreign_key_list(webhook_idempotency)").fetchall()
        fk_groups: dict[int, list[sqlite3.Row]] = {}
        for r in fk_rows:
            fk_groups.setdefault(int(r["id"]), []).append(r)
        has_composite_matters_fk = False
        has_tenants_fk = False
        has_invalid_matters_fk = False
        for group in fk_groups.values():
            ordered = sorted(group, key=lambda r: int(r["seq"]))
            ref_table = str(ordered[0]["table"]).lower()
            pairs = [(str(r["from"]), str(r["to"])) for r in ordered]
            on_delete = str(ordered[0]["on_delete"]).upper()
            if ref_table == "matters":
                if pairs == [("tenant_id", "tenant_id"), ("matter_id", "matter_id")] and on_delete == "CASCADE":
                    has_composite_matters_fk = True
                else:
                    has_invalid_matters_fk = True
            elif ref_table == "tenants":
                if pairs == [("tenant_id", "tenant_id")] and on_delete == "CASCADE":
                    has_tenants_fk = True
        if not has_composite_matters_fk or not has_tenants_fk or has_invalid_matters_fk:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            matters_pk = [
                str(r["name"])
                for r in sorted(
                    (r for r in conn.execute("PRAGMA table_info(matters)").fetchall() if int(r["pk"]) > 0),
                    key=lambda r: int(r["pk"]),
                )
            ]
            if matters_pk != ["tenant_id", "matter_id"]:
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_matters_tenant_matter_unique ON matters(tenant_id, matter_id)"
                )
            now_mig = utc_now()
            conn.execute(
                "INSERT OR IGNORE INTO tenants (tenant_id, name, plan, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (DEFAULT_TENANT_ID, "Internal Avenues", "internal", now_mig, now_mig),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO tenants (tenant_id, name, plan, created_at, updated_at)
                SELECT DISTINCT COALESCE(tenant_id, 'internal'), COALESCE(tenant_id, 'internal'), 'saas', ?, ?
                FROM matters
                WHERE COALESCE(tenant_id, 'internal') <> ''
                """,
                (now_mig, now_mig),
            )
            conn.execute("DROP TABLE IF EXISTS webhook_idempotency_new")
            conn.execute(
                """
                CREATE TABLE webhook_idempotency_new (
                    tenant_id TEXT NOT NULL DEFAULT 'internal',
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
                SELECT COALESCE(w.tenant_id, 'internal'), w.idempotency_key, w.matter_id,
                       w.payload_sha256, w.source, w.received_at
                FROM webhook_idempotency AS w
                INNER JOIN matters AS m
                    ON m.tenant_id = COALESCE(w.tenant_id, 'internal')
                   AND m.matter_id = w.matter_id
                """
            )
            conn.execute("DROP TABLE webhook_idempotency")
            conn.execute("ALTER TABLE webhook_idempotency_new RENAME TO webhook_idempotency")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_webhook_idempotency_matter_id ON webhook_idempotency(matter_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_webhook_idempotency_tenant_matter_id ON webhook_idempotency(tenant_id, matter_id)"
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
            ("cad_archetype", "TEXT NOT NULL DEFAULT ''"),
            ("payment_status", "TEXT NOT NULL DEFAULT 'UNPAID'"),
            ("payment_link_url", "TEXT NOT NULL DEFAULT ''"),
            ("deposit_paid_at", "TEXT NOT NULL DEFAULT ''"),
            ("paid_at", "TEXT NOT NULL DEFAULT ''"),
            ("archived", "INTEGER NOT NULL DEFAULT 0"),
            ("viability_score", "REAL"),
            ("viability_factors", "TEXT NOT NULL DEFAULT ''"),
            ("is_demo", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col_name not in cols:
                conn.execute(f"ALTER TABLE matters ADD COLUMN {col_name} {col_ddl}")
        plan_cols = {r["name"] for r in conn.execute("PRAGMA table_info(plans)").fetchall()}
        for col_name, col_ddl in (
            ("plan_id", "TEXT NOT NULL DEFAULT ''"),
            ("name", "TEXT NOT NULL DEFAULT ''"),
            ("description", "TEXT NOT NULL DEFAULT ''"),
            ("monthly_price_cents", "INTEGER NOT NULL DEFAULT 0"),
            ("currency", "TEXT NOT NULL DEFAULT 'usd'"),
            ("seat_limit", "INTEGER NOT NULL DEFAULT 1"),
            ("monthly_matter_quota", "INTEGER NOT NULL DEFAULT 10"),
            ("monthly_compile_quota", "INTEGER NOT NULL DEFAULT 30"),
            ("created_at", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col_name not in plan_cols:
                conn.execute(f"ALTER TABLE plans ADD COLUMN {col_name} {col_ddl}")
        sub_cols = {r["name"] for r in conn.execute("PRAGMA table_info(subscriptions)").fetchall()}
        for col_name, col_ddl in (
            ("plan_id", "TEXT NOT NULL DEFAULT 'fieldit_starter'"),
            ("seat_count", "INTEGER NOT NULL DEFAULT 1"),
            ("active_seats", "INTEGER NOT NULL DEFAULT 1"),
            ("current_period_start", "TEXT"),
            ("provisioned", "INTEGER NOT NULL DEFAULT 0"),
            ("last_payment_error", "TEXT NOT NULL DEFAULT ''"),
            ("created_at", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col_name not in sub_cols:
                conn.execute(f"ALTER TABLE subscriptions ADD COLUMN {col_name} {col_ddl}")
        usage_cols = {r["name"] for r in conn.execute("PRAGMA table_info(usage_events)").fetchall()}
        if "billing_period" not in usage_cols:
            conn.execute("ALTER TABLE usage_events ADD COLUMN billing_period TEXT NOT NULL DEFAULT ''")
        if "idempotency_key" not in usage_cols:
            conn.execute("ALTER TABLE usage_events ADD COLUMN idempotency_key TEXT NOT NULL DEFAULT ''")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_usage_events_tenant_idempotency "
            "ON usage_events(tenant_id, idempotency_key) WHERE idempotency_key <> ''"
        )
        tb_cols = {r["name"] for r in conn.execute("PRAGMA table_info(tenant_brands)").fetchall()}
        if "logo_mime" not in tb_cols:
            conn.execute("ALTER TABLE tenant_brands ADD COLUMN logo_mime TEXT NOT NULL DEFAULT ''")
        if "tenant_id" not in tb_cols:
            conn.execute("ALTER TABLE tenant_brands ADD COLUMN tenant_id TEXT NOT NULL DEFAULT ''")
            conn.execute("UPDATE tenant_brands SET tenant_id = subdomain_slug WHERE tenant_id = ''")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_tenant_brands_tenant_id "
            "ON tenant_brands(tenant_id, subdomain_slug)"
        )
        if "studio_kit_json" not in tb_cols:
            conn.execute("ALTER TABLE tenant_brands ADD COLUMN studio_kit_json TEXT NOT NULL DEFAULT ''")
        for col_name, col_ddl in (
            ("website_enabled", "INTEGER NOT NULL DEFAULT 0"),
            ("site_title", "TEXT NOT NULL DEFAULT ''"),
            ("site_description", "TEXT NOT NULL DEFAULT ''"),
            ("base_url", "TEXT NOT NULL DEFAULT ''"),
            ("index_body", "TEXT NOT NULL DEFAULT ''"),
            ("site_enabled", "INTEGER NOT NULL DEFAULT 0"),
            ("site_config_json", "TEXT NOT NULL DEFAULT '{}'"),
        ):
            if col_name not in tb_cols:
                conn.execute(f"ALTER TABLE tenant_brands ADD COLUMN {col_name} {col_ddl}")
        now = utc_now()
        conn.execute(
            "INSERT OR IGNORE INTO tenants (tenant_id, name, plan, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (DEFAULT_TENANT_ID, "Internal Avenues", "internal", now, now),
        )
        conn.execute(
            "UPDATE matters SET nickname = '726 Telemetry Rig' WHERE matter_id = 'MAT-20261216-001' AND (nickname IS NULL OR nickname = '')"
        )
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

        for plan in DEFAULT_PLANS:
            conn.execute(
                """
                INSERT OR IGNORE INTO plans (
                    plan_code, plan_id, display_name, name, description,
                    monthly_price_usd, monthly_price_cents, currency, stripe_price_id,
                    seat_limit, max_matters, monthly_matter_quota,
                    max_compiles_per_month, monthly_compile_quota,
                    features_json, active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    plan["plan_code"],
                    plan["plan_id"],
                    plan["display_name"],
                    plan["name"],
                    plan["description"],
                    float(plan["monthly_price_usd"]),
                    int(plan["monthly_price_cents"]),
                    plan["currency"],
                    str(plan.get("stripe_price_id") or ""),
                    int(plan["seat_limit"]),
                    int(plan["max_matters"]),
                    int(plan["monthly_matter_quota"]),
                    int(plan["max_compiles_per_month"]),
                    int(plan["monthly_compile_quota"]),
                    json.dumps(plan.get("features") or []),
                    now,
                    now,
                ),
            )
        file_key = _sqlite_file_key(os.path.abspath(DB_PATH))
        if file_key is not None:
            cols = frozenset(r["name"] for r in conn.execute("PRAGMA table_info(matters)").fetchall())
            if cols:
                with _SQLITE_POOL_LOCK:
                    _MATTERS_COLUMNS_CACHE[file_key] = cols

def init_db() -> None:
    key = _init_key()
    with _INIT_LOCK:
        if is_postgres_enabled():
            _init_postgres_db()
        else:
            _clear_matters_columns_cache(os.path.abspath(DB_PATH))
            _init_sqlite_db()
        _INITIALIZED_PATHS.add(key)


def _ensure_tenant_pg(
    conn: Any,
    tenant_id: str,
    name: str = "",
    plan: str = "saas",
    now: str | None = None,
) -> None:
    ts = now or utc_now()
    conn.execute(
        """
        INSERT INTO tenants (tenant_id, name, plan, created_at, updated_at)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (tenant_id) DO NOTHING
        """,
        (tenant_id, name or tenant_id, plan, ts, ts),
    )


def generate_next_matter_id(
    conn: Any,
    date_str: str | None = None,
    tenant_id: str | None = None,
) -> str:
    """Allocate the next monotonic, non-colliding MAT-YYYYMMDD-NNN matter ID safely even after deletions."""
    tid = _resolve_tenant(tenant_id)
    date_ymd = (date_str or utc_now()[:10]).replace("-", "")
    is_pg = not _is_sqlite_conn(conn)
    if is_pg:
        seq_row = conn.execute(
            "SELECT last_seq FROM matter_sequences WHERE tenant_id = %s AND date_ymd = %s FOR UPDATE",
            (tid, date_ymd),
        ).fetchone()
    else:
        seq_row = conn.execute(
            "SELECT last_seq FROM matter_sequences WHERE tenant_id = ? AND date_ymd = ?",
            (tid, date_ymd),
        ).fetchone()
    last_seq = int(seq_row["last_seq"]) if seq_row else 0
    max_existing = 0
    if is_pg:
        existing_rows = conn.execute(
            "SELECT matter_id FROM matters WHERE tenant_id = %s AND matter_id LIKE %s",
            (tid, f"MAT-{date_ymd}-%"),
        ).fetchall()
    else:
        existing_rows = conn.execute(
            "SELECT matter_id FROM matters WHERE tenant_id = ? AND matter_id LIKE ?",
            (tid, f"MAT-{date_ymd}-%"),
        ).fetchall()
    for row in existing_rows:
        existing_id = row["matter_id"]
        if CANONICAL_MATTER_ID_RE.fullmatch(existing_id):
            suffix = int(existing_id[13:16])
            if suffix > max_existing:
                max_existing = suffix
    next_seq = max(last_seq, max_existing) + 1
    if next_seq > 999:
        raise OverflowError("matter_sequence_exhausted")
    return f"MAT-{date_ymd}-{next_seq:03d}"


def allocate_matter_id_batch(
    conn: Any,
    tenant_id: str | None,
    count: int,
    date_str: str | None = None,
    reserved_ids: Iterable[str] | None = None,
) -> list[str]:
    """Pre-allocate a contiguous batch of monotonic MAT-YYYYMMDD-NNN matter IDs within an active transaction."""
    if count <= 0:
        return []
    tid = _resolve_tenant(tenant_id)
    date_ymd = (date_str or utc_now()[:10]).replace("-", "")
    is_pg = not _is_sqlite_conn(conn)
    if is_pg:
        seq_row = conn.execute(
            "SELECT last_seq FROM matter_sequences WHERE tenant_id = %s AND date_ymd = %s FOR UPDATE",
            (tid, date_ymd),
        ).fetchone()
    else:
        seq_row = conn.execute(
            "SELECT last_seq FROM matter_sequences WHERE tenant_id = ? AND date_ymd = ?",
            (tid, date_ymd),
        ).fetchone()
    last_seq = int(seq_row["last_seq"]) if seq_row else 0
    max_existing = 0
    prefix = f"MAT-{date_ymd}-"
    if is_pg:
        existing_rows = conn.execute(
            "SELECT matter_id FROM matters WHERE tenant_id = %s AND matter_id LIKE %s",
            (tid, f"{prefix}%"),
        ).fetchall()
    else:
        existing_rows = conn.execute(
            "SELECT matter_id FROM matters WHERE tenant_id = ? AND matter_id LIKE ?",
            (tid, f"{prefix}%"),
        ).fetchall()
    for row in existing_rows:
        existing_id = row["matter_id"]
        if CANONICAL_MATTER_ID_RE.fullmatch(existing_id):
            suffix = int(existing_id[13:16])
            if suffix > max_existing:
                max_existing = suffix
    max_reserved = 0
    if reserved_ids:
        for reserved_id in reserved_ids:
            if (
                isinstance(reserved_id, str)
                and reserved_id.startswith(prefix)
                and CANONICAL_MATTER_ID_RE.fullmatch(reserved_id)
            ):
                suffix = int(reserved_id[13:16])
                if suffix > max_reserved:
                    max_reserved = suffix
    start_seq = max(last_seq, max_existing, max_reserved) + 1
    end_seq = start_seq + count - 1
    if end_seq > 999:
        raise OverflowError("matter_sequence_exhausted")
    if is_pg:
        conn.execute(
            """
            INSERT INTO matter_sequences (tenant_id, date_ymd, last_seq)
            VALUES (%s, %s, %s)
            ON CONFLICT (tenant_id, date_ymd) DO UPDATE SET
                last_seq = GREATEST(matter_sequences.last_seq, EXCLUDED.last_seq)
            """,
            (tid, date_ymd, end_seq),
        )
    else:
        conn.execute(
            """
            INSERT INTO matter_sequences (tenant_id, date_ymd, last_seq)
            VALUES (?, ?, ?)
            ON CONFLICT(tenant_id, date_ymd) DO UPDATE SET
                last_seq = MAX(matter_sequences.last_seq, excluded.last_seq)
            """,
            (tid, date_ymd, end_seq),
        )
    return [f"{prefix}{seq:03d}" for seq in range(start_seq, end_seq + 1)]


def ensure_tenant(
    tenant_id: str,
    name: str = "",
    plan: str = "saas",
) -> dict[str, Any]:
    """Ensure a tenant row exists under the tenant's own RLS context."""
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    now = utc_now()
    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            _ensure_tenant_pg(conn, tid, name=name, plan=plan, now=now)
            row = conn.execute("SELECT * FROM tenants WHERE tenant_id = %s", (tid,)).fetchone()
            return dict(row)
    with get_write_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO tenants (tenant_id, name, plan, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (tid, name or tid, plan, now, now),
        )
        row = conn.execute("SELECT * FROM tenants WHERE tenant_id = ?", (tid,)).fetchone()
        return dict(row)


def next_matter_id(
    tenant_id: str,
    date_ymd: str | None = None,
) -> str:
    """Atomically allocate the next per-tenant MAT-YYYYMMDD-NNN identifier."""
    tid = validate_tenant_id(tenant_id)
    ymd = (date_ymd or utc_now()[:10].replace("-", "")).strip()
    if not re.fullmatch(r"\d{8}", ymd):
        raise ValueError(f"invalid_date_ymd: {ymd!r}")
    _ensure_initialized()
    now = utc_now()
    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            _ensure_tenant_pg(conn, tid, now=now)
            row = conn.execute(
                """
                INSERT INTO matter_sequences (tenant_id, date_ymd, last_seq)
                VALUES (%s, %s, 1)
                ON CONFLICT (tenant_id, date_ymd)
                DO UPDATE SET last_seq = matter_sequences.last_seq + 1
                RETURNING last_seq
                """,
                (tid, ymd),
            ).fetchone()
            seq = int(row["last_seq"])
            if seq > 999:
                raise OverflowError("matter_sequence_exhausted")
        return f"MAT-{ymd}-{seq:03d}"

    with get_write_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO tenants (tenant_id, name, plan, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (tid, tid, "internal" if tid == DEFAULT_TENANT_ID else "saas", now, now),
        )
        conn.execute(
            """
            INSERT INTO matter_sequences (tenant_id, date_ymd, last_seq)
            VALUES (?, ?, 1)
            ON CONFLICT(tenant_id, date_ymd)
            DO UPDATE SET last_seq = last_seq + 1
            """,
            (tid, ymd),
        )
        row = conn.execute(
            "SELECT last_seq FROM matter_sequences WHERE tenant_id = ? AND date_ymd = ?",
            (tid, ymd),
        ).fetchone()
        seq = int(row["last_seq"])
        if seq > 999:
            raise OverflowError("matter_sequence_exhausted")
    return f"MAT-{ymd}-{seq:03d}"


def _advance_matter_sequence_pg(conn: Any, tenant_id: str, matter_id: str) -> None:
    date_ymd = matter_id[4:12]
    seq_num = int(matter_id[13:16])
    conn.execute(
        """
        INSERT INTO matter_sequences (tenant_id, date_ymd, last_seq)
        VALUES (%s, %s, %s)
        ON CONFLICT (tenant_id, date_ymd) DO UPDATE SET
            last_seq = GREATEST(matter_sequences.last_seq, EXCLUDED.last_seq)
        """,
        (tenant_id, date_ymd, seq_num),
    )


def _advance_matter_sequence_sqlite(conn: sqlite3.Connection, tenant_id: str, matter_id: str) -> None:
    date_ymd = matter_id[4:12]
    seq_num = int(matter_id[13:16])
    conn.execute(
        """
        INSERT INTO matter_sequences (tenant_id, date_ymd, last_seq)
        VALUES (?, ?, ?)
        ON CONFLICT(tenant_id, date_ymd) DO UPDATE SET
            last_seq = MAX(matter_sequences.last_seq, excluded.last_seq)
        """,
        (tenant_id, date_ymd, seq_num),
    )


def _is_whitelabel_entity(entity: Any) -> bool:
    """Return True when entity resolves to canonical key 'it_whitelabel' (lazy import avoids circularity)."""
    if entity is None:
        return False
    raw = str(entity).strip()
    if not raw:
        return False
    branding_mod = sys.modules.get("branding") or sys.modules.get("backend.branding")
    if branding_mod is None:
        try:
            import branding as branding_mod
        except ImportError:
            try:
                from backend import branding as branding_mod
            except ImportError:
                branding_mod = None
    if branding_mod is not None:
        try:
            return bool(branding_mod.resolve_entity_key(raw, white_label=False) == "it_whitelabel")
        except ValueError:
            return False
    norm = re.sub(r"[-_\s]+", " ", raw.lower())
    return norm in {
        "fieldit",
        "it whitelabel",
        "it white label",
        "it field services",
        "fieldit whitelabel",
        "fieldit white label",
        "fieldit (white label)",
        "fieldit (whitelabel)",
        "whitelabel",
        "white label",
    }


def _seed_matter_pg(
    conn: Any,
    tenant_id: str,
    matter_id: str,
    entity: str,
    isolated: bool,
    now: str,
    selected_stage: str = "00",
    nickname: str = "",
    intake_summary: str = "",
    is_demo: bool = False,
    ignore_conflict: bool = False,
) -> None:
    mid = validate_matter_id(matter_id)
    effective_isolated = True if _is_whitelabel_entity(entity) else bool(isolated)
    defs = entity_defaults(entity)
    _ensure_tenant_pg(conn, tenant_id, now=now)
    conflict_clause = "ON CONFLICT (tenant_id, matter_id) DO NOTHING" if ignore_conflict else ""
    conn.execute(
        f"""
        INSERT INTO matters (
            tenant_id, matter_id, revision, entity, isolated, selected_stage, frozen_release,
            pricing_tier, full_value_usd, overhead_floor_usd, quote_usd, quote_breakdown,
            webhook_queue_count, idempotency_locked,
            nickname, intake_summary, is_demo, created_at, updated_at
        ) VALUES (%s, %s, 'v1.1', %s, %s, %s, 0, 'PARTNER_25', %s, %s, %s, '', 4, 1, %s, %s, %s, %s, %s)
        {conflict_clause}
        """,
        (
            tenant_id,
            mid,
            entity,
            1 if effective_isolated else 0,
            selected_stage,
            defs["full"],
            defs["overhead"],
            defs["partner"],
            nickname,
            intake_summary,
            1 if is_demo else 0,
            now,
            now,
        ),
    )
    _advance_matter_sequence_pg(conn, tenant_id, mid)
    for stage_code, verdict in DEFAULT_GATES.items():
        conn.execute(
            """
            INSERT INTO stage_gates (tenant_id, matter_id, stage_code, verdict, updated_at)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, matter_id, stage_code) DO NOTHING
            """,
            (tenant_id, mid, stage_code, verdict, now),
        )
    for tid_item, prio, title, detail, status in DEFAULT_TRIAGE:
        scoped_id = tid_item if mid == "MAT-20261216-001" else f"{mid}-{tid_item}"
        conn.execute(
            """
            INSERT INTO triage_items (tenant_id, id, matter_id, priority, title, detail, status, resolved_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, id) DO NOTHING
            """,
            (tenant_id, scoped_id, mid, prio, title, detail, status, now if status == "HARDENED" else None),
        )
    conn.execute(
        "INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES (%s, %s, %s, 'system', %s)",
        (tenant_id, mid, now, f"Matter {mid} initialized in PostgreSQL RLS store."),
    )


def seed_matter(
    conn: Any,
    tenant_id: str,
    matter_id: str,
    entity: str,
    isolated: bool,
    now: str,
    selected_stage: str = "00",
    nickname: str = "",
    intake_summary: str = "",
    is_demo: bool = False,
    ignore_conflict: bool = False,
) -> None:
    tid = validate_tenant_id(tenant_id)
    effective_isolated = True if _is_whitelabel_entity(entity) else bool(isolated)
    if not _is_sqlite_conn(conn):
        _seed_matter_pg(
            conn,
            tid,
            matter_id,
            entity,
            effective_isolated,
            now,
            selected_stage=selected_stage,
            nickname=nickname,
            intake_summary=intake_summary,
            is_demo=is_demo,
            ignore_conflict=ignore_conflict,
        )
        return
    matter_id = validate_matter_id(matter_id)
    defs = entity_defaults(entity)
    conn.execute(
        "INSERT OR IGNORE INTO tenants (tenant_id, name, plan, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        (tid, tid, "internal" if tid == DEFAULT_TENANT_ID else "saas", now, now),
    )
    insert_verb = "INSERT OR IGNORE INTO" if ignore_conflict else "INSERT INTO"
    conn.execute(
        f"""
        {insert_verb} matters (
            tenant_id, matter_id, revision, entity, isolated, selected_stage, frozen_release,
            pricing_tier, full_value_usd, overhead_floor_usd, quote_usd, quote_breakdown,
            webhook_queue_count, idempotency_locked,
            nickname, intake_summary, is_demo, created_at, updated_at
        ) VALUES (?, ?, 'v1.1', ?, ?, ?, 0, 'PARTNER_25', ?, ?, ?, '', 4, 1, ?, ?, ?, ?, ?)
        """,
        (
            tid,
            matter_id,
            entity,
            1 if effective_isolated else 0,
            selected_stage,
            defs["full"],
            defs["overhead"],
            defs["partner"],
            nickname,
            intake_summary,
            1 if is_demo else 0,
            now,
            now,
        ),
    )
    _advance_matter_sequence_sqlite(conn, tid, matter_id)
    for stage_code, verdict in DEFAULT_GATES.items():
        conn.execute(
            "INSERT OR IGNORE INTO stage_gates (tenant_id, matter_id, stage_code, verdict, updated_at) VALUES (?, ?, ?, ?, ?)",
            (tid, matter_id, stage_code, verdict, now),
        )
    for item_id, prio, title, detail, status in DEFAULT_TRIAGE:
        scoped_id = item_id if matter_id == "MAT-20261216-001" else f"{matter_id}-{item_id}"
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


def _parse_bool_filter(raw: Any, param_name: str) -> int | None:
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


def _parse_archived_filter(raw: Any) -> int | None:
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


def _expand_allowed_entities(allowed_avenues: Sequence[str] | None) -> list[str] | None:
    """Expand avenue names or canonical brand keys into matching ALLOWED_ENTITIES names.

    Returns None when all avenues are allowed (None or contains '*'), or a list of
    matching entity names (possibly empty if nothing matches).
    """
    if allowed_avenues is None:
        return None
    avenues = [str(a).strip() for a in allowed_avenues if str(a).strip()]
    if "*" in avenues:
        return None
    if not avenues:
        return []
    av_lower = {a.lower() for a in avenues}
    try:
        import branding as _branding
    except ImportError as exc:
        print(f"[flightdeck-db] branding module unavailable during avenue expansion: {exc}", file=sys.stderr, flush=True)
        _branding = None
    av_keys: set[str] = set()
    if _branding is not None:
        for av in avenues:
            try:
                av_keys.add(_branding.resolve_entity_key(av, white_label=False))
            except ValueError:
                av_keys.add(av.lower())
    matched: list[str] = []
    for ent in sorted(ALLOWED_ENTITIES):
        if ent.lower() in av_lower:
            matched.append(ent)
            continue
        if _branding is not None:
            try:
                ek = _branding.resolve_entity_key(ent, white_label=False)
            except ValueError:
                ek = ""
            if ek and ek in av_keys:
                matched.append(ent)
    return matched


DEFAULT_MATTER_QUERY_LIMIT = 100
MAX_MATTER_QUERY_LIMIT = 500


def query_matters(
    tenant_id: str,
    q: str | None = None,
    entity: str | None = None,
    stage: str | None = None,
    isolated: Any = None,
    archived: Any = None,
    sort: str | None = "updated_desc",
    limit: Any = None,
    offset: Any = None,
    allowed_entities: list[str] | None = None,
    allowed_avenues: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Query tenant-scoped matters with parameterized filtering, allowlisted sorting, and pagination."""
    tid = validate_tenant_id(tenant_id)
    sort_key = (str(sort).strip().lower() if sort is not None and str(sort).strip() != "" else "updated_desc")
    if sort_key not in MATTER_SORT_CLAUSES:
        raise ValueError("invalid_sort")
    order_clause = MATTER_SORT_CLAUSES[sort_key]

    ph = "%s" if is_postgres_enabled() else "?"
    scope_clauses: list[str] = [f"tenant_id = {ph}"]
    scope_params: list[Any] = [tid]

    effective_allowed: list[str] | None = None
    if allowed_entities is not None:
        effective_allowed = [e for e in allowed_entities if e in ALLOWED_ENTITIES]
    elif allowed_avenues is not None:
        effective_allowed = _expand_allowed_entities(allowed_avenues)

    if effective_allowed is not None:
        if not effective_allowed:
            return {"total_count": 0, "filtered_count": 0, "matters": []}
        placeholders = ", ".join(ph for _ in effective_allowed)
        scope_clauses.append(f"entity IN ({placeholders})")
        scope_params.extend(effective_allowed)

    where_clauses: list[str] = list(scope_clauses)
    params: list[Any] = list(scope_params)

    if q is not None:
        q_str = str(q).strip()
        if q_str:
            like_val = f"%{_escape_like(q_str.lower())}%"
            where_clauses.append(
                f"(LOWER(matter_id) LIKE {ph} ESCAPE '\\' OR LOWER(nickname) LIKE {ph} ESCAPE '\\' OR LOWER(intake_summary) LIKE {ph} ESCAPE '\\')"
            )
            params.extend([like_val, like_val, like_val])

    if entity is not None:
        ent_str = str(entity).strip()
        if ent_str and ent_str.lower() != "all":
            if ent_str not in ALLOWED_ENTITIES:
                raise ValueError("invalid_entity")
            where_clauses.append(f"entity = {ph}")
            params.append(ent_str)

    if stage is not None:
        stg_str = str(stage).strip().lower()
        if stg_str and stg_str != "all":
            if stg_str not in ALLOWED_STAGES:
                raise ValueError("invalid_stage")
            where_clauses.append(f"LOWER(selected_stage) = {ph}")
            params.append(stg_str)

    iso_val = _parse_bool_filter(isolated, "isolated")
    if iso_val is not None:
        where_clauses.append(f"isolated = {ph}")
        params.append(iso_val)

    arch_val = _parse_archived_filter(archived)
    if arch_val is not None:
        where_clauses.append(f"archived = {ph}")
        params.append(arch_val)

    limit_int: int = DEFAULT_MATTER_QUERY_LIMIT
    if limit is not None and str(limit).strip() != "":
        try:
            limit_int = int(limit)
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid_limit") from exc
        if limit_int < 1 or limit_int > MAX_MATTER_QUERY_LIMIT:
            raise ValueError("invalid_limit")

    offset_int: int | None = None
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

    def _run(conn: Any) -> dict[str, Any]:
        total_count = int(
            conn.execute(f"SELECT COUNT(*) AS c FROM matters{scope_where_sql}", scope_params).fetchone()["c"]
        )
        if where_sql == scope_where_sql and params == scope_params:
            filtered_count = total_count
        else:
            filtered_count = int(
                conn.execute(f"SELECT COUNT(*) AS c FROM matters{where_sql}", params).fetchone()["c"]
            )
        sql = (
            "SELECT matter_id, nickname, intake_summary, revision, entity, tenant_id, isolated, "
            "selected_stage, frozen_release, archived, is_demo, pricing_tier, full_value_usd, "
            f"overhead_floor_usd, quote_usd, updated_at FROM matters{where_sql} ORDER BY {order_clause}"
        )
        query_params = list(params)
        sql += f" LIMIT {ph}"
        query_params.append(limit_int)
        if offset_int is not None:
            sql += f" OFFSET {ph}"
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
                "is_demo": bool(r["is_demo"]),
                "pricing_tier": r["pricing_tier"],
                "full_value_usd": r["full_value_usd"],
                "overhead_floor_usd": r["overhead_floor_usd"],
                "quote_usd": r["quote_usd"],
                "tenant_id": r["tenant_id"] or "spatialops-internal",
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]
        return {
            "total_count": total_count,
            "filtered_count": filtered_count,
            "matters": matters,
        }

    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _run(conn)
    with get_conn(readonly=True) as conn:
        return _run(conn)


def list_matters(
    tenant_id: str,
    q: str | None = None,
    entity: str | None = None,
    stage: str | None = None,
    isolated: Any = None,
    archived: Any = None,
    sort: str | None = "updated_desc",
    limit: Any = None,
    offset: Any = None,
) -> list[dict[str, Any]]:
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


def get_matter_by_slug(tenant_id: str, slug: str) -> dict[str, Any] | None:
    """Return narrow matter metadata (including archived matters) for a staged slug."""
    tid = validate_tenant_id(tenant_id)
    norm_slug = re.sub(r"[^a-z0-9]+", "_", str(slug or "").lower()).strip("_")
    if not norm_slug:
        return None
    candidate_mid = norm_slug.upper().replace("_", "-")
    raw_slug = str(slug or "").strip()
    _ensure_initialized()
    ph = "%s" if is_postgres_enabled() else "?"
    cols = "matter_id, tenant_id, entity, isolated, archived"

    def _run(conn: Any) -> dict[str, Any] | None:
        row = conn.execute(
            f"SELECT {cols} FROM matters WHERE tenant_id = {ph} AND matter_id = {ph} LIMIT 1",
            (tid, candidate_mid),
        ).fetchone()
        if row is None and raw_slug and raw_slug != candidate_mid:
            row = conn.execute(
                f"SELECT {cols} FROM matters WHERE tenant_id = {ph} AND matter_id = {ph} LIMIT 1",
                (tid, raw_slug),
            ).fetchone()
        if row is None:
            row = conn.execute(
                f"SELECT {cols} FROM matters WHERE tenant_id = {ph} AND LOWER(REPLACE(matter_id, '-', '_')) = {ph} LIMIT 1",
                (tid, norm_slug),
            ).fetchone()
        if row is None:
            return None
        return {
            "matter_id": row["matter_id"],
            "tenant_id": row["tenant_id"] or "spatialops-internal",
            "entity": row["entity"],
            "isolated": bool(row["isolated"]),
            "archived": bool(row["archived"]),
        }

    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _run(conn)
    with get_conn(readonly=True) as conn:
        return _run(conn)


def list_matter_isolation_records(tenant_id: str) -> list[dict[str, Any]]:
    """Return lightweight matter isolation metadata across active and archived matters for a tenant."""
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    ph = "%s" if is_postgres_enabled() else "?"
    sql = f"SELECT matter_id, entity, isolated FROM matters WHERE tenant_id = {ph}"

    def _run(conn: Any) -> list[dict[str, Any]]:
        rows = conn.execute(sql, (tid,)).fetchall()
        return [
            {
                "matter_id": row["matter_id"],
                "entity": row["entity"],
                "isolated": bool(row["isolated"]),
            }
            for row in rows
        ]

    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _run(conn)
    with get_conn(readonly=True) as conn:
        return _run(conn)


def create_matter(
    tenant_id: str,
    matter_id: str | None = None,
    entity: str = "SpatialOps",
    isolated: bool = True,
    selected_stage: str = "00",
    nickname: str = "",
    intake_summary: str = "",
    is_demo: bool = False,
) -> dict[str, Any]:
    tid = validate_tenant_id(tenant_id)
    validated_mid = validate_matter_id(matter_id) if matter_id is not None else None
    effective_isolated = True if _is_whitelabel_entity(entity) else bool(isolated)
    _ensure_initialized()
    now = utc_now()
    if is_postgres_enabled():
        try:
            with pg_transaction(tid) as conn:
                _ensure_tenant_pg(conn, tid, now=now)
                if validated_mid is None:
                    allocated_mid = generate_next_matter_id(conn, date_str=now[:10], tenant_id=tid)
                else:
                    allocated_mid = validated_mid
                _seed_matter_pg(
                    conn,
                    tid,
                    allocated_mid,
                    entity,
                    effective_isolated,
                    now,
                    selected_stage=selected_stage,
                    nickname=nickname,
                    intake_summary=intake_summary,
                    is_demo=is_demo,
                    ignore_conflict=False,
                )
                return _read_state(conn, tid, allocated_mid)
        except Exception as exc:
            if getattr(exc, "sqlstate", None) == "23505":
                raise FileExistsError("matter_already_exists") from exc
            raise
    try:
        with get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if validated_mid is None:
                allocated_mid = generate_next_matter_id(conn, date_str=now[:10], tenant_id=tid)
            else:
                allocated_mid = validated_mid
            seed_matter(
                conn,
                tid,
                allocated_mid,
                entity,
                effective_isolated,
                now,
                selected_stage=selected_stage,
                nickname=nickname,
                intake_summary=intake_summary,
                is_demo=is_demo,
                ignore_conflict=False,
            )
            return _read_state(conn, tid, allocated_mid)
    except sqlite3.IntegrityError as exc:
        raise FileExistsError("matter_already_exists") from exc


def seed_demo_matter(tenant_id: str | None = None, entity: str = "SpatialOps") -> dict[str, Any]:
    """Idempotently seed one flagged demo matter (is_demo = 1) on demand."""
    tid = _resolve_tenant(tenant_id)
    _ensure_initialized()
    now = utc_now()
    is_pg = is_postgres_enabled()
    ph = "%s" if is_pg else "?"
    target_entity = str(entity or "SpatialOps").strip() or "SpatialOps"
    is_whitelabel = False
    try:
        import branding as _branding
        is_whitelabel = _branding.resolve_entity_key(target_entity, white_label=False) == "it_whitelabel"
    except (ImportError, ValueError):
        is_whitelabel = target_entity.lower().replace("-", "_").replace(" ", "_") in {
            "it_whitelabel",
            "fieldit",
            "fieldit_whitelabel",
        }
    if is_whitelabel:
        if target_entity not in ALLOWED_ENTITIES:
            target_entity = "FieldIT-WhiteLabel"
        demo_nickname = "Branch Site Network Cutover"
        demo_summary = (
            "Sample managed IT site survey, rack remediation, and structured cabling dispatch "
            "for guided operations portal walkthrough."
        )
    else:
        demo_nickname = "726 Telemetry Rig"
        demo_summary = (
            "Sample SpatialOps telemetry enclosure & ESP32-P4 MIPI-DSI desk HUD build "
            "for guided FlightDeck walkthrough."
        )

    def _run(conn: Any) -> dict[str, Any]:
        existing = conn.execute(
            f"SELECT matter_id FROM matters WHERE tenant_id = {ph} AND is_demo = 1 AND entity = {ph} ORDER BY updated_at DESC LIMIT 1",
            (tid, target_entity),
        ).fetchone()
        if existing:
            return _read_state(conn, tid, existing["matter_id"])
        preferred_id = "MAT-20261216-001"
        taken = conn.execute(
            f"SELECT 1 FROM matters WHERE tenant_id = {ph} AND matter_id = {ph}",
            (tid, preferred_id),
        ).fetchone()
        mid = generate_next_matter_id(conn, tenant_id=tid) if taken else preferred_id
        seed_matter(
            conn,
            tid,
            mid,
            target_entity,
            True,
            now,
            selected_stage="03-m1",
            nickname=demo_nickname,
            intake_summary=demo_summary,
            is_demo=True,
        )
        return _read_state(conn, tid, mid)

    if is_pg:
        with pg_transaction(tid) as conn:
            return _run(conn)
    with get_write_conn() as conn:
        return _run(conn)


def clear_demo_matters(
    tenant_id: str | None = None,
    allowed_avenues: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Delete flagged demo matters (is_demo = 1) within allowed avenues and return updated active state."""
    tid = _resolve_tenant(tenant_id)
    _ensure_initialized()
    is_pg = is_postgres_enabled()
    ph = "%s" if is_pg else "?"
    effective_allowed = _expand_allowed_entities(allowed_avenues)

    if effective_allowed is not None and not effective_allowed:
        return {
            "cleared_count": 0,
            "cleared_matter_ids": [],
            "active_matter": empty_state(tenant_id=tid),
        }

    def _run(conn: Any) -> dict[str, Any]:
        if effective_allowed is not None:
            placeholders = ", ".join(ph for _ in effective_allowed)
            rows = conn.execute(
                f"SELECT matter_id FROM matters WHERE tenant_id = {ph} AND is_demo = 1 AND entity IN ({placeholders})",
                (tid, *effective_allowed),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT matter_id FROM matters WHERE tenant_id = {ph} AND is_demo = 1",
                (tid,),
            ).fetchall()
        demo_ids = [r["matter_id"] for r in rows]
        for mid in demo_ids:
            conn.execute(
                f"DELETE FROM webhook_idempotency WHERE tenant_id = {ph} AND matter_id = {ph}",
                (tid, mid),
            )
            conn.execute(
                f"DELETE FROM matters WHERE tenant_id = {ph} AND matter_id = {ph}",
                (tid, mid),
            )
        if effective_allowed is not None:
            placeholders = ", ".join(ph for _ in effective_allowed)
            next_row = conn.execute(
                f"SELECT matter_id FROM matters WHERE tenant_id = {ph} AND entity IN ({placeholders}) ORDER BY updated_at DESC LIMIT 1",
                (tid, *effective_allowed),
            ).fetchone()
            active_matter = (
                _read_state(conn, tid, next_row["matter_id"])
                if next_row
                else empty_state(tenant_id=tid)
            )
        else:
            active_matter = _read_state(conn, tid, None)
        return {
            "cleared_count": len(demo_ids),
            "cleared_matter_ids": demo_ids,
            "active_matter": active_matter,
        }

    if is_pg:
        with pg_transaction(tid) as conn:
            return _run(conn)
    with get_write_conn() as conn:
        return _run(conn)


def delete_matter(tenant_id: str, matter_id: str) -> dict[str, Any]:
    """Delete a tenant-scoped matter record and its dependent rows, never falling back cross-tenant."""
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    mid = str(matter_id or "").strip()
    if not mid:
        raise ValueError("matter_id is required")
    is_pg = is_postgres_enabled()
    ph = "%s" if is_pg else "?"

    def _run(conn: Any) -> dict[str, Any]:
        if not is_pg:
            conn.execute("BEGIN IMMEDIATE")
        exists = conn.execute(
            f"SELECT 1 FROM matters WHERE tenant_id = {ph} AND matter_id = {ph}", (tid, mid)
        ).fetchone()
        if not exists:
            raise LookupError("matter_not_found")
        conn.execute(
            f"DELETE FROM matters WHERE tenant_id = {ph} AND matter_id = {ph}", (tid, mid)
        )
        next_row = conn.execute(
            f"SELECT matter_id FROM matters WHERE tenant_id = {ph} ORDER BY updated_at DESC LIMIT 1",
            (tid,),
        ).fetchone()
        if not next_row:
            return empty_state(tenant_id=tid)
        return _read_state(conn, tid, next_row["matter_id"])

    if is_pg:
        with pg_transaction(tid) as conn:
            return _run(conn)
    with get_conn() as conn:
        return _run(conn)


def record_hard_failure(tenant_id: str, matter_id: str, reason: str) -> dict[str, Any]:
    """Freeze a failed matter and enqueue its failure reason for Stage 05 triage."""
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    mid = str(matter_id or "").strip()
    failure_reason = str(reason or "").strip()
    if not mid or not failure_reason:
        raise ValueError("matter_id and reason are required")
    now = utc_now()
    item_id = "FAILED-HARD-" + hashlib.sha256(mid.encode("utf-8")).hexdigest()[:16]
    event = f"FAILED_HARD: project ended and routed to Stage 05. Reason: {failure_reason[:160]}"

    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            exists = conn.execute(
                "SELECT 1 FROM matters WHERE tenant_id = %s AND matter_id = %s", (tid, mid)
            ).fetchone()
            if not exists:
                raise LookupError("matter_not_found")
            frozen_row = conn.execute(
                "SELECT frozen_release FROM matters WHERE tenant_id = %s AND matter_id = %s",
                (tid, mid),
            ).fetchone()
            if frozen_row is not None:
                is_frozen = bool(
                    frozen_row["frozen_release"] if isinstance(frozen_row, dict) else frozen_row[0]
                )
                if is_frozen:
                    raise MatterFrozenError(
                        f"Matter {mid} has frozen_release set and cannot be overwritten by record_hard_failure"
                    )
            conn.execute(
                "UPDATE matters SET selected_stage = '05', frozen_release = 1, updated_at = %s WHERE tenant_id = %s AND matter_id = %s",
                (now, tid, mid),
            )
            for stage_code, verdict in (("02", "FAILED_HARD"), ("04", "REVOKED"), ("05", "TRIAGE_OPEN")):
                conn.execute(
                    "INSERT INTO stage_gates (tenant_id, matter_id, stage_code, verdict, updated_at) VALUES (%s, %s, %s, %s, %s) "
                    "ON CONFLICT (tenant_id, matter_id, stage_code) DO UPDATE SET verdict = EXCLUDED.verdict, updated_at = EXCLUDED.updated_at",
                    (tid, mid, stage_code, verdict, now),
                )
            conn.execute(
                "INSERT INTO triage_items (tenant_id, id, matter_id, priority, title, detail, status, resolved_at) "
                "VALUES (%s, %s, %s, 'P1', %s, %s, 'OPEN', NULL) "
                "ON CONFLICT (tenant_id, id) DO UPDATE SET title = EXCLUDED.title, detail = EXCLUDED.detail, status = 'OPEN', resolved_at = NULL",
                (tid, item_id, mid, "FAILED HARD: " + failure_reason[:120], f"Matter {mid} ended after design hard failure. Reason: {failure_reason}"),
            )
            conn.execute(
                "INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES (%s, %s, %s, 'operator', %s)",
                (tid, mid, now, event[:240]),
            )
            state = _read_state(conn, tid, mid)
        append_event_jsonl(tid, mid, now, "operator", event[:240])
        return state

    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT frozen_release FROM matters WHERE tenant_id = ? AND matter_id = ?", (tid, mid)
        ).fetchone()
        if not row:
            raise LookupError("matter_not_found")
        if bool(row["frozen_release"]):
            raise MatterFrozenError(
                f"Matter {mid} has frozen_release set and cannot be overwritten by record_hard_failure"
            )
        conn.execute(
            "UPDATE matters SET selected_stage = '05', frozen_release = 1, updated_at = ? WHERE tenant_id = ? AND matter_id = ?",
            (now, tid, mid),
        )
        for stage_code, verdict in (("02", "FAILED_HARD"), ("04", "REVOKED"), ("05", "TRIAGE_OPEN")):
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


def empty_state(tenant_id: str | None = None) -> dict[str, Any]:
    """Return a safe empty-state payload when zero matters exist for the active tenant."""
    tid = _resolve_tenant(tenant_id)
    return {
        "empty": True,
        "has_matters": False,
        "tenant_id": tid,
        "matter_id": None,
        "nickname": "",
        "intake_summary": "",
        "discovery_json": "",
        "viability_score": None,
        "viability_factors": None,
        "cad_archetype": "",
        "revision": "v1.1",
        "entity": "SpatialOps",
        "isolated": True,
        "selectedStage": "00",
        "frozenRelease": False,
        "archived": False,
        "is_demo": False,
        "pricing_tier": "PARTNER_25",
        "full_value_usd": 0.0,
        "overhead_floor_usd": 0.0,
        "quote_usd": 0.0,
        "quote_breakdown": "",
        "quote_line_items": [],
        "tax_rate_pct": 0.0,
        "tax_exempt": False,
        "deposit_type": "percent",
        "deposit_value": 0.0,
        "payment_terms": "Net 15",
        "issue_date": "",
        "due_date": "",
        "client_name": "",
        "client_company": "",
        "client_email": "",
        "client_address": "",
        "payment_status": "UNPAID",
        "payment_link_url": "",
        "deposit_paid_at": "",
        "paid_at": "",
        "quote_totals": {},
        "webhookQueueCount": 0,
        "idempotencyLocked": True,
        "gates": {},
        "triage": [],
        "events": [],
        "created_at": "",
        "updated_at": "",
        "storage": "postgres-rls" if is_postgres_enabled() else "sqlite-wal",
    }


def _row_to_line_item(r: Any) -> dict[str, Any]:
    return {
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


def _read_line_items(
    conn: Any,
    matter_id: str,
    *,
    tenant_id: str | None = None,
) -> list[dict[str, Any]]:
    tid = _resolve_tenant(tenant_id)
    is_pg = not _is_sqlite_conn(conn)
    ph = "%s" if is_pg else "?"
    rows = conn.execute(
        f"""
        SELECT id, matter_id, sort_order, title, category, quantity, unit_label, unit_rate, taxable, line_total, created_at, updated_at
        FROM quote_line_items
        WHERE tenant_id = {ph} AND matter_id = {ph}
        ORDER BY sort_order ASC, id ASC
        """,
        (tid, matter_id),
    ).fetchall()
    return [_row_to_line_item(r) for r in rows]


def _replace_line_items_conn(
    conn: Any,
    matter_id: str,
    items: list[dict[str, Any]],
    now: str,
    *,
    tenant_id: str | None = None,
) -> list[dict[str, Any]]:
    tid = _resolve_tenant(tenant_id)
    is_pg = not _is_sqlite_conn(conn)
    ph = "%s" if is_pg else "?"
    normalized_items: list[tuple[int, dict[str, Any]]] = [
        (idx, normalize_line_item(raw, sort_order=idx))
        for idx, raw in enumerate(items)
        if isinstance(raw, dict)
    ]
    conn.execute(
        f"DELETE FROM quote_line_items WHERE tenant_id = {ph} AND matter_id = {ph}",
        (tid, matter_id),
    )
    for idx, norm in normalized_items:
        conn.execute(
            f"""
            INSERT INTO quote_line_items (
                tenant_id, matter_id, sort_order, title, category, quantity, unit_label,
                unit_rate, taxable, line_total, created_at, updated_at
            ) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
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
    return _read_line_items(conn, matter_id, tenant_id=tid)


def list_quote_line_items(tenant_id: str, matter_id: str) -> list[dict[str, Any]]:
    _ensure_initialized()
    tid = validate_tenant_id(tenant_id)
    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _read_line_items(conn, matter_id, tenant_id=tid)
    with get_conn(readonly=True) as conn:
        return _read_line_items(conn, matter_id, tenant_id=tid)


def replace_quote_line_items(
    tenant_id: str,
    matter_id: str,
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    _ensure_initialized()
    tid = validate_tenant_id(tenant_id)
    now = utc_now()
    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _replace_line_items_conn(conn, matter_id, items, now, tenant_id=tid)
    with get_write_conn() as conn:
        return _replace_line_items_conn(conn, matter_id, items, now, tenant_id=tid)


def add_quote_line_item(
    tenant_id: str,
    matter_id: str,
    item: dict[str, Any],
) -> dict[str, Any]:
    _ensure_initialized()
    tid = validate_tenant_id(tenant_id)
    now = utc_now()
    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            max_row = conn.execute(
                "SELECT COALESCE(MAX(sort_order), -1) AS m FROM quote_line_items WHERE tenant_id = %s AND matter_id = %s",
                (tid, matter_id),
            ).fetchone()
            next_sort = int(max_row["m"]) + 1 if max_row else 0
            norm = normalize_line_item(item, sort_order=next_sort)
            row = conn.execute(
                """
                INSERT INTO quote_line_items (
                    tenant_id, matter_id, sort_order, title, category, quantity, unit_label,
                    unit_rate, taxable, line_total, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *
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
            ).fetchone()
            return _row_to_line_item(row)
    with get_write_conn() as conn:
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
        return _row_to_line_item(row)


def update_quote_line_item(
    tenant_id: str,
    matter_id: str,
    item_id: int,
    patch: dict[str, Any],
) -> dict[str, Any] | None:
    _ensure_initialized()
    tid = validate_tenant_id(tenant_id)
    now = utc_now()
    ctx = pg_transaction(tid) if is_postgres_enabled() else get_write_conn()
    with ctx as conn:
        is_pg = not _is_sqlite_conn(conn)
        ph = "%s" if is_pg else "?"
        cur_row = conn.execute(
            f"SELECT * FROM quote_line_items WHERE id = {ph} AND tenant_id = {ph} AND matter_id = {ph}",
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
        norm = normalize_line_item(merged, sort_order=int(cur_row["sort_order"]))
        conn.execute(
            f"""
            UPDATE quote_line_items
            SET sort_order = {ph}, title = {ph}, category = {ph}, quantity = {ph}, unit_label = {ph},
                unit_rate = {ph}, taxable = {ph}, line_total = {ph}, updated_at = {ph}
            WHERE id = {ph} AND tenant_id = {ph} AND matter_id = {ph}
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
        row = conn.execute(
            f"SELECT * FROM quote_line_items WHERE id = {ph} AND tenant_id = {ph}",
            (int(item_id), tid),
        ).fetchone()
        return _row_to_line_item(row)


def delete_quote_line_item(tenant_id: str, matter_id: str, item_id: int) -> bool:
    _ensure_initialized()
    tid = validate_tenant_id(tenant_id)
    ctx = pg_transaction(tid) if is_postgres_enabled() else get_write_conn()
    with ctx as conn:
        is_pg = not _is_sqlite_conn(conn)
        ph = "%s" if is_pg else "?"
        cur = conn.execute(
            f"DELETE FROM quote_line_items WHERE id = {ph} AND tenant_id = {ph} AND matter_id = {ph}",
            (int(item_id), tid, matter_id),
        )
        return cur.rowcount > 0


def reorder_quote_line_items(
    tenant_id: str,
    matter_id: str,
    ordered_ids: list[int],
) -> list[dict[str, Any]]:
    _ensure_initialized()
    tid = validate_tenant_id(tenant_id)
    now = utc_now()
    ctx = pg_transaction(tid) if is_postgres_enabled() else get_write_conn()
    with ctx as conn:
        is_pg = not _is_sqlite_conn(conn)
        ph = "%s" if is_pg else "?"
        for idx, raw_id in enumerate(ordered_ids):
            conn.execute(
                f"UPDATE quote_line_items SET sort_order = {ph}, updated_at = {ph} "
                f"WHERE id = {ph} AND tenant_id = {ph} AND matter_id = {ph}",
                (idx, now, int(raw_id), tid, matter_id),
            )
        return _read_line_items(conn, matter_id, tenant_id=tid)


def _parse_finite_float(raw: Any, *, field: str) -> float:
    """Parse a required finite float field, rejecting booleans, None, NaN, inf/-inf, and non-numeric values."""
    if raw is None:
        raise ValueError(f"invalid {field}: numeric value is required")
    if isinstance(raw, bool):
        raise ValueError(f"invalid {field}: boolean value is not allowed")
    if isinstance(raw, (int, float)):
        val = float(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ValueError(f"invalid {field}: numeric value is required")
        try:
            val = float(text)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid {field}: {raw!r}") from exc
    else:
        raise ValueError(f"invalid {field}: {raw!r}")
    if not math.isfinite(val):
        raise ValueError(f"invalid {field}: must be a finite number")
    return val


def save_quote_bundle(
    tenant_id: str,
    matter_id: str | None,
    body: dict[str, Any],
) -> dict[str, Any]:
    """Atomically persist line items, commercial terms, Bill-To fields, and recomputed totals."""
    _ensure_initialized()
    tid = validate_tenant_id(tenant_id)
    now = utc_now()
    ctx = pg_transaction(tid) if is_postgres_enabled() else get_write_conn()
    event_to_log: tuple[str, str] | None = None
    with ctx as conn:
        is_pg = not _is_sqlite_conn(conn)
        ph = "%s" if is_pg else "?"
        if matter_id:
            m = conn.execute(
                f"SELECT * FROM matters WHERE tenant_id = {ph} AND matter_id = {ph}",
                (tid, matter_id),
            ).fetchone()
        else:
            m = conn.execute(
                f"SELECT * FROM matters WHERE tenant_id = {ph} ORDER BY updated_at DESC LIMIT 1",
                (tid,),
            ).fetchone()
        if not m:
            raise LookupError("matter_not_found")
        mid = m["matter_id"]

        if isinstance(body.get("line_items"), list):
            items = _replace_line_items_conn(conn, mid, body["line_items"], now, tenant_id=tid)
        elif isinstance(body.get("quote_line_items"), list):
            items = _replace_line_items_conn(conn, mid, body["quote_line_items"], now, tenant_id=tid)
        else:
            items = _read_line_items(conn, mid, tenant_id=tid)

        tier = str(body.get("pricing_tier") or m["pricing_tier"] or "PARTNER_25").strip()
        overhead_floor = (
            _parse_finite_float(body["overhead_floor_usd"], field="overhead_floor_usd")
            if "overhead_floor_usd" in body
            else float(m["overhead_floor_usd"] or 0.0)
        )
        tax_rate_pct = (
            round(max(0.0, min(100.0, _parse_finite_float(body["tax_rate_pct"], field="tax_rate_pct"))), 4)
            if "tax_rate_pct" in body
            else float(m["tax_rate_pct"] or 0.0)
        )
        tax_exempt = bool(body["tax_exempt"]) if "tax_exempt" in body else bool(m["tax_exempt"])
        dep_type_raw = str(body.get("deposit_type") or m["deposit_type"] or "percent").strip().lower()
        deposit_type = dep_type_raw if dep_type_raw in VALID_DEPOSIT_TYPES else "percent"
        deposit_value = (
            round(max(0.0, _parse_finite_float(body["deposit_value"], field="deposit_value")), 2)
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

        fallback_full = (
            _parse_finite_float(body["full_value_usd"], field="full_value_usd")
            if "full_value_usd" in body
            else float(m["full_value_usd"] or 0.0)
        )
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
            f"""
            UPDATE matters
            SET pricing_tier = {ph}, full_value_usd = {ph}, overhead_floor_usd = {ph}, quote_usd = {ph},
                tax_rate_pct = {ph}, tax_exempt = {ph}, deposit_type = {ph}, deposit_value = {ph},
                payment_terms = {ph}, issue_date = {ph}, due_date = {ph},
                client_name = {ph}, client_company = {ph}, client_email = {ph}, client_address = {ph},
                updated_at = {ph}
            WHERE tenant_id = {ph} AND matter_id = {ph}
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
            msg = event_msg.strip()[:240]
            conn.execute(
                f"INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES ({ph}, {ph}, {ph}, 'operator', {ph})",
                (tid, mid, now, msg),
            )
            event_to_log = (mid, msg)

        state = _read_state(conn, tid, mid)
    if event_to_log:
        append_event_jsonl(tid, event_to_log[0], now, "operator", event_to_log[1])
    return state


def _read_state(
    conn: Any,
    tenant_id: str,
    matter_id: str | None = None,
) -> dict[str, Any]:
    tid = validate_tenant_id(tenant_id)
    is_pg = not _is_sqlite_conn(conn)
    ph = "%s" if is_pg else "?"
    mid_arg = str(matter_id).strip() if matter_id is not None else ""
    if mid_arg:
        m = conn.execute(
            f"SELECT * FROM matters WHERE tenant_id = {ph} AND matter_id = {ph}",
            (tid, mid_arg),
        ).fetchone()
        if not m:
            raise LookupError("matter_not_found")
    else:
        m = conn.execute(
            f"SELECT * FROM matters WHERE tenant_id = {ph} ORDER BY updated_at DESC LIMIT 1",
            (tid,),
        ).fetchone()
        if not m:
            return empty_state(tenant_id=tid)
    mid = m["matter_id"]

    gates = {
        r["stage_code"]: r["verdict"]
        for r in conn.execute(
            f"SELECT stage_code, verdict FROM stage_gates WHERE tenant_id = {ph} AND matter_id = {ph}",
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
            f"SELECT id, priority, title, detail, status FROM triage_items WHERE tenant_id = {ph} AND matter_id = {ph}",
            (tid, mid),
        ).fetchall()
    ]
    events = [
        {"ts": r["ts"], "actor": r["actor"], "msg": r["msg"]}
        for r in conn.execute(
            f"SELECT ts, actor, msg FROM events WHERE tenant_id = {ph} AND matter_id = {ph} ORDER BY id DESC LIMIT 25",
            (tid, mid),
        ).fetchall()
    ][::-1]
    line_items = _read_line_items(conn, mid, tenant_id=tid)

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

    raw_vscore = m["viability_score"] if "viability_score" in m.keys() else None
    viability_score: float | None = float(raw_vscore) if raw_vscore is not None else None
    raw_vfactors = m["viability_factors"] if "viability_factors" in m.keys() else ""
    viability_factors: dict[str, Any] | None = None
    if isinstance(raw_vfactors, str) and raw_vfactors.strip():
        try:
            parsed_vf = json.loads(raw_vfactors)
            if isinstance(parsed_vf, dict):
                viability_factors = parsed_vf
        except (json.JSONDecodeError, TypeError, ValueError):
            viability_factors = None
    elif isinstance(raw_vfactors, dict):
        viability_factors = raw_vfactors

    return {
        "empty": False,
        "has_matters": True,
        "matter_id": mid,
        "nickname": m["nickname"] or "",
        "intake_summary": m["intake_summary"] or "",
        "discovery_json": m["discovery_json"] or "",
        "viability_score": viability_score,
        "viability_factors": viability_factors,
        "cad_archetype": m["cad_archetype"] or "",
        "revision": m["revision"],
        "entity": m["entity"],
        "isolated": bool(m["isolated"]),
        "selectedStage": m["selected_stage"],
        "frozenRelease": bool(m["frozen_release"]),
        "archived": bool(m["archived"]),
        "is_demo": bool(m["is_demo"]),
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
        "payment_status": (m["payment_status"] or "UNPAID") if "payment_status" in m.keys() else "UNPAID",
        "payment_link_url": (m["payment_link_url"] or "") if "payment_link_url" in m.keys() else "",
        "deposit_paid_at": (m["deposit_paid_at"] or "") if "deposit_paid_at" in m.keys() else "",
        "paid_at": (m["paid_at"] or "") if "paid_at" in m.keys() else "",
        "quote_totals": quote_totals,
        "webhookQueueCount": m["webhook_queue_count"],
        "idempotencyLocked": bool(m["idempotency_locked"]),
        "gates": gates,
        "triage": triage,
        "events": events,
        "tenant_id": m["tenant_id"] if "tenant_id" in m.keys() and m["tenant_id"] else "spatialops-internal",
        "created_at": m["created_at"],
        "updated_at": m["updated_at"],
        "storage": "postgres-rls" if is_pg else "sqlite-wal",
    }


_QUOTE_APPROVAL_VERDICTS = frozenset({"APPROVED", "PILOT_ZERO"})
_LOCKED_QUOTE_MATTER_FIELDS = frozenset(
    {
        "pricing_tier",
        "full_value_usd",
        "overhead_floor_usd",
        "quote_usd",
        "quote_breakdown",
    }
)
_PROTECTED_DOWNSTREAM_GATES = frozenset({"02", "02c", "03-m2", "04"})
_ALLOWED_CLIENT_HOLD_VERDICTS = frozenset({"HELD", "HOLD", "PARITY_HOLD"})


def is_quote_gate_cleared(state: dict[str, Any]) -> bool:
    """Return True only when persisted server state clears the 03-M1 commercial quote brake."""
    gates = state.get("gates") if isinstance(state.get("gates"), dict) else {}
    m1_verdict = str(gates.get("03-m1") or "UNAPPROVED").strip().upper()
    return m1_verdict in _QUOTE_APPROVAL_VERDICTS


def quote_brake_error(
    state: dict[str, Any],
    target_stage: str = "02",
    detail: str | None = None,
) -> dict[str, Any]:
    """Build a canonical HTTP 409 QUOTE_BRAKE_ENGAGED error payload from persisted state."""
    gates = dict(state.get("gates") or {}) if isinstance(state.get("gates"), dict) else {}
    m1_verdict = str(gates.get("03-m1") or "UNAPPROVED").strip()
    pricing_tier = str(state.get("pricing_tier") or "PARTNER_25").strip()
    mid = str(state.get("matter_id") or "").strip()
    message = detail or (
        "03-M1 Commercial Quote Gate must be APPROVED or PILOT_ZERO "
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


def get_matter(
    matter_id: str | None,
    tenant_id: str | None = None,
    *,
    unscoped: bool = False,
) -> dict[str, Any] | None:
    """Look up an exact tenant-scoped matter row by matter_id without creating a DB or falling back."""
    mid = str(matter_id or "").strip()
    if not mid:
        return None
    tid = _resolve_tenant(tenant_id)
    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            row = conn.execute(
                "SELECT tenant_id, matter_id, nickname, intake_summary, cad_archetype, revision, entity, isolated, "
                "selected_stage, frozen_release, archived, pricing_tier, full_value_usd, "
                "overhead_floor_usd, quote_usd, created_at, updated_at "
                "FROM matters WHERE tenant_id = %s AND matter_id = %s",
                (tid, mid),
            ).fetchone()
            if not row:
                return None
            return {
                "tenant_id": row["tenant_id"],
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

    with _get_existing_readonly_conn() as (conn, file_key):
        if conn is None:
            return None
        cols = _get_matters_columns(conn, file_key)
        cad_col = "cad_archetype" if "cad_archetype" in cols else "'' AS cad_archetype"
        tid_col = "tenant_id" if "tenant_id" in cols else f"'{DEFAULT_TENANT_ID}' AS tenant_id"
        if "tenant_id" in cols and not unscoped:
            row = conn.execute(
                f"SELECT matter_id, nickname, intake_summary, {cad_col}, revision, entity, {tid_col}, isolated, "
                "selected_stage, frozen_release, archived, pricing_tier, full_value_usd, "
                "overhead_floor_usd, quote_usd, created_at, updated_at "
                "FROM matters WHERE tenant_id = ? AND matter_id = ?",
                (tid, mid),
            ).fetchone()
        else:
            row = conn.execute(
                f"SELECT matter_id, nickname, intake_summary, {cad_col}, revision, entity, {tid_col}, isolated, "
                "selected_stage, frozen_release, archived, pricing_tier, full_value_usd, "
                "overhead_floor_usd, quote_usd, created_at, updated_at "
                "FROM matters WHERE matter_id = ?",
                (mid,),
            ).fetchone()
        if not row:
            return None
        return {
            "tenant_id": row["tenant_id"] or tid,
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


def get_state(tenant_id: str, matter_id: str | None = None) -> dict[str, Any]:
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _read_state(conn, tid, matter_id)
    with get_conn(readonly=True) as conn:
        return _read_state(conn, tid, matter_id)


def _read_matter_identity(
    conn: Any,
    tenant_id: str,
    matter_id: str | None = None,
) -> dict[str, Any]:
    tid = validate_tenant_id(tenant_id)
    is_pg = not _is_sqlite_conn(conn)
    ph = "%s" if is_pg else "?"
    mid_arg = str(matter_id).strip() if matter_id is not None else ""
    if mid_arg:
        row = conn.execute(
            f"SELECT matter_id, entity FROM matters WHERE tenant_id = {ph} AND matter_id = {ph}",
            (tid, mid_arg),
        ).fetchone()
        if not row:
            raise LookupError("matter_not_found")
    else:
        row = conn.execute(
            f"SELECT matter_id, entity FROM matters WHERE tenant_id = {ph} ORDER BY updated_at DESC LIMIT 1",
            (tid,),
        ).fetchone()
        if not row:
            return {
                "empty": True,
                "tenant_id": tid,
                "matter_id": None,
                "entity": "SpatialOps",
            }
    return {
        "empty": False,
        "tenant_id": tid,
        "matter_id": row["matter_id"],
        "entity": row["entity"],
    }


def get_matter_identity(tenant_id: str, matter_id: str | None = None) -> dict[str, Any]:
    """Return narrow (matter_id, entity) identity in 1 query without STATE_LOCK."""
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _read_matter_identity(conn, tid, matter_id)
    with get_conn(readonly=True) as conn:
        return _read_matter_identity(conn, tid, matter_id)


def _read_hud_state(
    conn: Any,
    tenant_id: str,
    matter_id: str | None = None,
) -> dict[str, Any]:
    tid = validate_tenant_id(tenant_id)
    is_pg = not _is_sqlite_conn(conn)
    ph = "%s" if is_pg else "?"
    mid_arg = str(matter_id).strip() if matter_id is not None else ""
    hud_cols = (
        "matter_id, nickname, entity, selected_stage, isolated, "
        "quote_usd, frozen_release, webhook_queue_count"
    )
    if mid_arg:
        m = conn.execute(
            f"SELECT {hud_cols} FROM matters WHERE tenant_id = {ph} AND matter_id = {ph}",
            (tid, mid_arg),
        ).fetchone()
        if not m:
            raise LookupError("matter_not_found")
    else:
        m = conn.execute(
            f"SELECT {hud_cols} FROM matters WHERE tenant_id = {ph} ORDER BY updated_at DESC LIMIT 1",
            (tid,),
        ).fetchone()
        if not m:
            return {
                "empty": True,
                "tenant_id": tid,
                "matter_id": None,
                "nickname": "",
                "entity": "SpatialOps",
                "selectedStage": "00",
                "isolated": True,
                "quote_usd": 0.0,
                "frozenRelease": False,
                "webhookQueueCount": 0,
                "gates": {},
            }
    mid = m["matter_id"]
    gates = {
        r["stage_code"]: r["verdict"]
        for r in conn.execute(
            f"SELECT stage_code, verdict FROM stage_gates "
            f"WHERE tenant_id = {ph} AND matter_id = {ph} AND stage_code IN ({ph}, {ph})",
            (tid, mid, "03-m1", "02c"),
        ).fetchall()
    }
    return {
        "empty": False,
        "tenant_id": tid,
        "matter_id": mid,
        "nickname": m["nickname"] or "",
        "entity": m["entity"],
        "selectedStage": m["selected_stage"],
        "isolated": bool(m["isolated"]),
        "quote_usd": m["quote_usd"],
        "frozenRelease": bool(m["frozen_release"]),
        "webhookQueueCount": m["webhook_queue_count"],
        "gates": gates,
    }


def get_hud_state(tenant_id: str, matter_id: str | None = None) -> dict[str, Any]:
    """Return narrow HUD projection (8 matter columns + 03-m1/02c gates) in <=2 queries without STATE_LOCK."""
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _read_hud_state(conn, tid, matter_id)
    with get_conn(readonly=True) as conn:
        return _read_hud_state(conn, tid, matter_id)


def _read_quote_state(
    conn: Any,
    tenant_id: str,
    matter_id: str | None = None,
) -> dict[str, Any]:
    tid = validate_tenant_id(tenant_id)
    is_pg = not _is_sqlite_conn(conn)
    ph = "%s" if is_pg else "?"
    mid_arg = str(matter_id).strip() if matter_id is not None else ""
    quote_cols = (
        "matter_id, entity, pricing_tier, full_value_usd, overhead_floor_usd, "
        "tax_rate_pct, tax_exempt, deposit_type, deposit_value, payment_terms, "
        "issue_date, due_date, client_name, client_company, client_email, "
        "client_address, created_at"
    )
    if mid_arg:
        m = conn.execute(
            f"SELECT {quote_cols} FROM matters WHERE tenant_id = {ph} AND matter_id = {ph}",
            (tid, mid_arg),
        ).fetchone()
        if not m:
            raise LookupError("matter_not_found")
    else:
        m = conn.execute(
            f"SELECT {quote_cols} FROM matters WHERE tenant_id = {ph} ORDER BY updated_at DESC LIMIT 1",
            (tid,),
        ).fetchone()
        if not m:
            return {
                "empty": True,
                "tenant_id": tid,
                "matter_id": None,
                "entity": "SpatialOps",
                "pricing_tier": "PARTNER_25",
                "overhead_floor_usd": 0.0,
                "quote_line_items": [],
                "tax_rate_pct": 0.0,
                "tax_exempt": False,
                "deposit_type": "percent",
                "deposit_value": 0.0,
                "payment_terms": "Net 15",
                "issue_date": "",
                "due_date": "",
                "client_name": "",
                "client_company": "",
                "client_email": "",
                "client_address": "",
                "quote_totals": {},
            }
    mid = m["matter_id"]
    line_items = _read_line_items(conn, mid, tenant_id=tid)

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
        "empty": False,
        "tenant_id": tid,
        "matter_id": mid,
        "entity": m["entity"],
        "pricing_tier": m["pricing_tier"],
        "overhead_floor_usd": m["overhead_floor_usd"],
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
    }


def get_quote_state(tenant_id: str, matter_id: str | None = None) -> dict[str, Any]:
    """Return narrow quote projection (quote columns + quote_line_items + totals) in <=2 queries without STATE_LOCK."""
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _read_quote_state(conn, tid, matter_id)
    with get_conn(readonly=True) as conn:
        return _read_quote_state(conn, tid, matter_id)


def update_state(
    tenant_id: str,
    body: dict[str, Any],
    *,
    create_if_missing: bool = False,
    allow_quote_approval: bool = False,
    allow_protected_gates: bool = False,
    allowed_protected_gates: Iterable[str] | None = None,
) -> dict[str, Any]:
    allowed_protected_set = (
        {str(code).strip().lower() for code in allowed_protected_gates if str(code).strip()}
        if allowed_protected_gates is not None
        else set()
    )
    tid = validate_tenant_id(tenant_id)
    raw_mid = body.get("matter_id")
    if raw_mid is None or (isinstance(raw_mid, str) and raw_mid.strip() == ""):
        mid: str | None = None
    else:
        mid = validate_matter_id(raw_mid)
    _ensure_initialized()
    now = utc_now()
    is_pg = is_postgres_enabled()
    ph = "%s" if is_pg else "?"
    event_msg: str | None = None

    def _run(conn: Any) -> dict[str, Any]:
        nonlocal body, mid, event_msg
        if not is_pg:
            conn.execute("BEGIN IMMEDIATE")
        if mid:
            m = conn.execute(
                f"SELECT matter_id, updated_at, entity FROM matters WHERE tenant_id = {ph} AND matter_id = {ph}",
                (tid, mid),
            ).fetchone()
            if not m:
                if not create_if_missing:
                    raise LookupError("matter_not_found")
                seed_matter(
                    conn,
                    tid,
                    mid,
                    body.get("entity", "SpatialOps"),
                    bool(body.get("isolated", True)),
                    now,
                )
        else:
            m = conn.execute(
                f"SELECT matter_id, updated_at, entity FROM matters WHERE tenant_id = {ph} ORDER BY updated_at DESC LIMIT 1",
                (tid,),
            ).fetchone()
            if not m:
                raise LookupError("no_matters_exist")
            mid = m["matter_id"]

        raw_base_ts = body.get("base_updated_at")
        if isinstance(raw_base_ts, str) and raw_base_ts.strip():
            stored_ts = str(m["updated_at"] or "").strip() if m else ""
            base_dt = parse_iso_utc(raw_base_ts)
            stored_dt = parse_iso_utc(stored_ts)
            is_newer = False
            if base_dt is not None and stored_dt is not None:
                is_newer = stored_dt > base_dt
            elif stored_ts and stored_ts > raw_base_ts.strip():
                is_newer = True
            if is_newer:
                raise StateConflictError(
                    server_state=_read_state(conn, tid, mid),
                    base_updated_at=raw_base_ts.strip(),
                    server_updated_at=stored_ts,
                )

        m1_row = conn.execute(
            f"SELECT verdict FROM stage_gates WHERE tenant_id = {ph} AND matter_id = {ph} AND stage_code = {ph}",
            (tid, mid, "03-m1"),
        ).fetchone()
        persisted_m1_verdict = str((m1_row["verdict"] if m1_row else None) or "UNAPPROVED").strip().upper()
        is_m1_approved = persisted_m1_verdict in _QUOTE_APPROVAL_VERDICTS
        entity_reprice_locked = is_m1_approved and not allow_quote_approval
        quote_locked = is_m1_approved and not (allow_quote_approval or allow_protected_gates)

        # When switching entity on a matter without a custom quote override, adopt the new entity's baseline pricing
        # only when the 03-M1 commercial quote gate is not locked.
        if not entity_reprice_locked and "entity" in body and "quote_usd" not in body and "full_value_usd" not in body:
            cur_row = conn.execute(
                f"SELECT entity, pricing_tier, full_value_usd, quote_breakdown FROM matters WHERE tenant_id = {ph} AND matter_id = {ph}",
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
        params: list[Any] = []
        mapping = {
            "nickname": ("nickname", str),
            "intake_summary": ("intake_summary", str),
            "discovery_json": ("discovery_json", lambda v: json.dumps(v) if isinstance(v, (dict, list)) else str(v)),
            "viability_score": (
                "viability_score",
                lambda v: None if v is None or v == "" else round(_parse_finite_float(v, field="viability_score"), 1),
            ),
            "viability_factors": (
                "viability_factors",
                lambda v: json.dumps(v) if isinstance(v, dict) and v else (str(v) if isinstance(v, str) and v.strip() else ""),
            ),
            "cad_archetype": ("cad_archetype", str),
            "entity": ("entity", str),
            "revision": ("revision", lambda v: re.sub(r"[\x00-\x1f\x7f]", "", str(v or "")).strip() or "v1.1"),
            "isolated": ("isolated", lambda v: 1 if v else 0),
            "selectedStage": ("selected_stage", str),
            "frozenRelease": ("frozen_release", lambda v: 1 if v else 0),
            "archived": ("archived", lambda v: 1 if v else 0),
            "pricing_tier": ("pricing_tier", str),
            "full_value_usd": ("full_value_usd", lambda v: _parse_finite_float(v, field="full_value_usd")),
            "overhead_floor_usd": ("overhead_floor_usd", lambda v: _parse_finite_float(v, field="overhead_floor_usd")),
            "quote_usd": ("quote_usd", lambda v: _parse_finite_float(v, field="quote_usd")),
            "quote_breakdown": ("quote_breakdown", lambda v: json.dumps(v) if isinstance(v, dict) else str(v)),
            "tax_rate_pct": (
                "tax_rate_pct",
                lambda v: round(max(0.0, min(100.0, _parse_finite_float(v, field="tax_rate_pct"))), 4),
            ),
            "tax_exempt": ("tax_exempt", lambda v: 1 if v else 0),
            "deposit_type": ("deposit_type", lambda v: str(v or "percent").strip().lower() if str(v or "percent").strip().lower() in VALID_DEPOSIT_TYPES else "percent"),
            "deposit_value": (
                "deposit_value",
                lambda v: round(max(0.0, _parse_finite_float(v, field="deposit_value")), 2),
            ),
            "payment_terms": ("payment_terms", lambda v: str(v or "Net 15").strip() if str(v or "Net 15").strip() in VALID_PAYMENT_TERMS else "Net 15"),
            "issue_date": ("issue_date", lambda v: str(v or "").strip()[:10]),
            "due_date": ("due_date", lambda v: str(v or "").strip()[:10]),
            "client_name": ("client_name", lambda v: str(v or "").strip()[:160]),
            "client_company": ("client_company", lambda v: str(v or "").strip()[:160]),
            "client_email": ("client_email", lambda v: str(v or "").strip()[:160]),
            "client_address": ("client_address", lambda v: str(v or "").strip()[:320]),
            "payment_status": (
                "payment_status",
                lambda v: str(v or "UNPAID").strip().upper()
                if str(v or "UNPAID").strip().upper() in VALID_PAYMENT_STATUSES
                else "UNPAID",
            ),
            "payment_link_url": ("payment_link_url", lambda v: str(v or "").strip()[:2048]),
            "deposit_paid_at": ("deposit_paid_at", lambda v: str(v or "").strip()[:40]),
            "paid_at": ("paid_at", lambda v: str(v or "").strip()[:40]),
        }
        stored_entity = m["entity"] if m is not None else body.get("entity", "SpatialOps")
        effective_entity = body["entity"] if "entity" in body else stored_entity
        force_isolated = _is_whitelabel_entity(effective_entity)

        for key, (col, cast) in mapping.items():
            if key in body:
                if key in _LOCKED_QUOTE_MATTER_FIELDS and (quote_locked or body[key] is None):
                    continue
                updates.append(f"{col} = {ph}")
                if key == "isolated" and force_isolated:
                    params.append(1)
                else:
                    params.append(cast(body[key]))
        if force_isolated and "isolated" not in body:
            updates.append(f"isolated = {ph}")
            params.append(1)
        updates.append(f"updated_at = {ph}")
        params.append(now)
        params.extend([tid, mid])
        conn.execute(
            f"UPDATE matters SET {', '.join(updates)} WHERE tenant_id = {ph} AND matter_id = {ph}",
            params,
        )

        if not quote_locked and isinstance(body.get("quote_line_items"), list):
            _replace_line_items_conn(conn, mid, body["quote_line_items"], now, tenant_id=tid)

        if isinstance(body.get("gates"), dict):
            for stage_code, verdict in body["gates"].items():
                code_str = str(stage_code)
                code_norm = code_str.strip().lower()
                verdict_str = str(verdict)
                verdict_norm = verdict_str.strip().upper()
                if (
                    code_norm == "03-m1"
                    and verdict_norm in _QUOTE_APPROVAL_VERDICTS
                    and not allow_quote_approval
                ):
                    continue
                if (
                    code_norm in _PROTECTED_DOWNSTREAM_GATES
                    and verdict_norm not in _ALLOWED_CLIENT_HOLD_VERDICTS
                    and not (
                        allow_protected_gates
                        or allow_quote_approval
                        or code_norm in allowed_protected_set
                    )
                ):
                    continue
                if is_pg:
                    conn.execute(
                        """
                        INSERT INTO stage_gates (tenant_id, matter_id, stage_code, verdict, updated_at)
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (tenant_id, matter_id, stage_code)
                        DO UPDATE SET verdict = EXCLUDED.verdict, updated_at = EXCLUDED.updated_at
                        """,
                        (tid, mid, code_str, verdict_str, now),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO stage_gates (tenant_id, matter_id, stage_code, verdict, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(tenant_id, matter_id, stage_code)
                        DO UPDATE SET verdict = excluded.verdict, updated_at = excluded.updated_at
                        """,
                        (tid, mid, code_str, verdict_str, now),
                    )

        if isinstance(body.get("event"), str) and body["event"].strip():
            event_msg = body["event"].strip()[:240]
            conn.execute(
                f"INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES ({ph}, {ph}, {ph}, 'operator', {ph})",
                (tid, mid, now, event_msg),
            )

        return _read_state(conn, tid, mid)

    if is_pg:
        with pg_transaction(tid) as conn:
            state = _run(conn)
    else:
        with get_conn() as conn:
            state = _run(conn)
    if event_msg is not None and mid is not None:
        append_event_jsonl(tid, mid, now, "operator", event_msg)
    return state


def append_event_jsonl(
    tenant_id: str,
    matter_id: str,
    ts: str,
    actor: str,
    msg: str,
) -> None:
    """Append tenant-scoped event JSONL log (skipped on local disk when running stateless PG+S3)."""
    tid = validate_tenant_id(tenant_id)
    if is_postgres_enabled():
        return
    try:
        log_dir = os.path.join(DATA_DIR, "tenants", tid, "logs")
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, "flightdeck_events.jsonl")
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(
                json.dumps({"tenant_id": tid, "ts": ts, "matter_id": matter_id, "actor": actor, "msg": msg})
                + "\n"
            )
    except Exception as _exc:
        print(f"[flightdeck-db] jsonl log write failed: {_exc}", flush=True)


def list_events(
    tenant_id: str,
    matter_id: str | None = None,
    limit: int = 200,
    allowed_avenues: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    lim = max(1, min(int(limit or 200), 2000))
    ph = "%s" if is_postgres_enabled() else "?"

    def _run(conn: Any) -> list[dict[str, Any]]:
        if matter_id:
            rows = conn.execute(
                f"SELECT id, tenant_id, matter_id, ts, actor, msg FROM events WHERE tenant_id = {ph} AND matter_id = {ph} ORDER BY id DESC LIMIT {ph}",
                (tid, matter_id, lim),
            ).fetchall()
        elif allowed_avenues is not None:
            clauses: list[str] = [f"e.tenant_id = {ph}", f"m.tenant_id = {ph}"]
            params: list[Any] = [tid, tid]
            expanded = _expand_allowed_entities(allowed_avenues)
            if expanded is not None:
                if not expanded:
                    return []
                placeholders = ", ".join(ph for _ in expanded)
                clauses.append(f"m.entity IN ({placeholders})")
                params.extend(expanded)
            where_sql = " WHERE " + " AND ".join(clauses)
            params.append(lim)
            rows = conn.execute(
                f"SELECT e.id, e.tenant_id, e.matter_id, e.ts, e.actor, e.msg "
                f"FROM events e JOIN matters m ON e.matter_id = m.matter_id"
                f"{where_sql} ORDER BY e.id DESC LIMIT {ph}",
                params,
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT id, tenant_id, matter_id, ts, actor, msg FROM events WHERE tenant_id = {ph} ORDER BY id DESC LIMIT {ph}",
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

    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _run(conn)
    with get_conn(readonly=True) as conn:
        return _run(conn)


def record_webhook(
    tenant_id: str,
    idem_key: str,
    payload_sha256: str,
    source: str,
    matter_id: str | None = None,
) -> dict[str, Any]:
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    now = utc_now()
    is_pg = is_postgres_enabled()
    ph = "%s" if is_pg else "?"
    event_msg: str | None = None
    resolved_mid: str | None = None

    def _run(conn: Any) -> dict[str, Any]:
        nonlocal event_msg, resolved_mid
        if not is_pg:
            conn.execute("BEGIN IMMEDIATE")
        if matter_id:
            exists = conn.execute(
                f"SELECT 1 FROM matters WHERE tenant_id = {ph} AND matter_id = {ph}",
                (tid, matter_id),
            ).fetchone()
            if not exists:
                raise LookupError(f"matter_not_found: {matter_id}")
            mid = matter_id
        else:
            m = conn.execute(
                f"SELECT matter_id FROM matters WHERE tenant_id = {ph} ORDER BY updated_at DESC LIMIT 1",
                (tid,),
            ).fetchone()
            if not m:
                raise LookupError("matter_not_found")
            mid = m["matter_id"]
        existing = conn.execute(
            f"SELECT received_at FROM webhook_idempotency WHERE tenant_id = {ph} AND idempotency_key = {ph}",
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
            f"INSERT INTO webhook_idempotency (tenant_id, idempotency_key, matter_id, payload_sha256, source, received_at) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph})",
            (tid, idem_key, mid, payload_sha256, source, now),
        )
        conn.execute(
            f"UPDATE matters SET webhook_queue_count = webhook_queue_count + 1, updated_at = {ph} WHERE tenant_id = {ph} AND matter_id = {ph}",
            (now, tid, mid),
        )
        event_msg = f"Ingested idempotent payload ({idem_key[:10]}...) from {source}"
        conn.execute(
            f"INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES ({ph}, {ph}, {ph}, 'webhook', {ph})",
            (tid, mid, now, event_msg),
        )
        q = conn.execute(
            f"SELECT webhook_queue_count FROM matters WHERE tenant_id = {ph} AND matter_id = {ph}",
            (tid, mid),
        ).fetchone()
        resolved_mid = mid
        return {
            "status": "accepted",
            "tenant_id": tid,
            "idempotency_key": idem_key,
            "matter_id": mid,
            "webhookQueueCount": q["webhook_queue_count"] if q else 1,
            "received_at": now,
        }

    if is_pg:
        with pg_transaction(tid) as conn:
            result = _run(conn)
    else:
        with get_conn() as conn:
            result = _run(conn)
    if event_msg is not None and resolved_mid is not None:
        append_event_jsonl(tid, resolved_mid, now, "webhook", event_msg)
    return result

def get_latest_scoped_matter_id(
    tenant_id: str | None = None,
    allowed_avenues: Sequence[str] | None = None,
) -> str | None:
    """Return the most recently updated matter_id visible to the given tenant/avenue scope."""
    tid = _resolve_tenant(tenant_id)
    _ensure_initialized()
    ph = "%s" if is_postgres_enabled() else "?"
    clauses: list[str] = [f"tenant_id = {ph}"]
    params: list[Any] = [tid]
    if allowed_avenues is not None:
        expanded = _expand_allowed_entities(allowed_avenues)
        if expanded is not None:
            if not expanded:
                return None
            placeholders = ", ".join(ph for _ in expanded)
            clauses.append(f"entity IN ({placeholders})")
            params.extend(expanded)
    where_sql = " WHERE " + " AND ".join(clauses)
    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            row = conn.execute(
                f"SELECT matter_id FROM matters{where_sql} ORDER BY updated_at DESC LIMIT 1",
                params,
            ).fetchone()
            return row["matter_id"] if row else None
    with get_conn(readonly=True) as conn:
        row = conn.execute(
            f"SELECT matter_id FROM matters{where_sql} ORDER BY updated_at DESC LIMIT 1",
            params,
        ).fetchone()
        return row["matter_id"] if row else None


def hash_api_key(plaintext_key: str) -> str:
    """Return lowercase hex SHA-256 digest of a tenant API key."""
    return hashlib.sha256(str(plaintext_key).encode("utf-8")).hexdigest()


def _parse_utc_iso(raw: str | None) -> dt.datetime | None:
    if not raw or not str(raw).strip():
        return None
    text = str(raw).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC)


def create_tenant_api_key(
    tenant_id: str,
    role: str = "tenant_operator",
    allowed_avenues: Sequence[str] | None = None,
    label: str = "",
    expires_at: str | None = None,
    plaintext_key: str | None = None,
) -> dict[str, Any]:
    """Create a scoped tenant API key, storing only its SHA-256 digest and prefix.

    The plaintext ``api_key`` is returned once in the response dict and never persisted or logged.
    """
    tid = str(tenant_id or "").strip()
    if not tid:
        raise ValueError("tenant_id is required")
    norm_role = str(role or "").strip()
    if norm_role not in VALID_ROLES:
        raise ValueError(f"invalid_role: {norm_role!r}")

    avenues: list[str] = []
    if allowed_avenues is not None:
        for av in allowed_avenues:
            av_str = str(av or "").strip()
            if av_str and av_str not in avenues:
                avenues.append(av_str)
    if norm_role == "internal_admin" and not avenues:
        avenues = sorted(ALLOWED_ENTITIES)

    norm_expires: str | None = None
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
    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            row = conn.execute(
                """
                INSERT INTO tenant_api_keys (
                    key_hash, key_prefix, tenant_id, role, allowed_avenues,
                    label, expires_at, revoked, revoked_at, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, 0, NULL, %s)
                RETURNING id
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
            ).fetchone()
            key_id = int(row["id"])
    else:
        with get_write_conn() as conn:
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


def lookup_tenant_api_key(plaintext_key: str) -> dict[str, Any] | None:
    """Verify a plaintext API key against tenant_api_keys using constant-time SHA-256 digest checks.

    Returns key metadata if valid, active (not revoked), and unexpired; otherwise None.
    Never creates a SQLite file if DB_PATH does not yet exist.
    """
    raw = str(plaintext_key or "").strip()
    if not raw:
        return None
    candidate_hash = hash_api_key(raw)
    prefix = raw[:12]
    if is_postgres_enabled():
        try:
            with pg_transaction(DEFAULT_TENANT_ID) as conn:
                rows = conn.execute(
                    "SELECT id, key_hash, key_prefix, tenant_id, role, allowed_avenues, "
                    "label, expires_at, revoked, revoked_at, created_at "
                    "FROM resolve_tenant_api_key_by_prefix(%s)",
                    (prefix,),
                ).fetchall()
        except Exception as exc:
            print(f"[flightdeck-db] lookup_tenant_api_key pg warning: {exc}", file=sys.stderr, flush=True)
            return None
    else:
        with _get_existing_readonly_conn() as (conn, _file_key):
            if conn is None:
                return None
            try:
                rows = conn.execute(
                    "SELECT id, key_hash, key_prefix, tenant_id, role, allowed_avenues, "
                    "label, expires_at, revoked, revoked_at, created_at "
                    "FROM tenant_api_keys WHERE key_prefix = ?",
                    (prefix,),
                ).fetchall()
            except sqlite3.OperationalError:
                return None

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
        if exp_dt is not None and dt.datetime.now(dt.UTC) >= exp_dt:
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
    key_id: int | None = None,
    key_prefix: str | None = None,
    tenant_id: str | None = None,
) -> bool:
    """Immediately revoke a tenant API key by id or key_prefix."""
    if key_id is None and not (key_prefix and str(key_prefix).strip()):
        raise ValueError("key_id or key_prefix is required")
    _ensure_initialized()
    now = utc_now()
    ph = "%s" if is_postgres_enabled() else "?"

    def _run(conn: Any) -> bool:
        if key_id is not None:
            cur = conn.execute(
                f"UPDATE tenant_api_keys SET revoked = 1, revoked_at = {ph} WHERE id = {ph} AND revoked = 0",
                (now, int(key_id)),
            )
        else:
            cur = conn.execute(
                f"UPDATE tenant_api_keys SET revoked = 1, revoked_at = {ph} WHERE key_prefix = {ph} AND revoked = 0",
                (now, str(key_prefix).strip()),
            )
        return cur.rowcount > 0

    if is_postgres_enabled():
        scoped_tid = str(tenant_id).strip() if tenant_id is not None and str(tenant_id).strip() else ""
        if scoped_tid:
            with pg_transaction(scoped_tid) as conn:
                return _run(conn)
        with pg_transaction(DEFAULT_TENANT_ID) as conn:
            row = conn.execute(
                "SELECT revoke_tenant_api_key_scoped(%s, %s, %s) AS affected",
                (
                    int(key_id) if key_id is not None else None,
                    str(key_prefix).strip() if key_prefix is not None else "",
                    now,
                ),
            ).fetchone()
            return int(row["affected"] or 0) > 0 if row else False
    with get_write_conn() as conn:
        return _run(conn)


def list_tenant_api_keys(tenant_id: str | None = None) -> list[dict[str, Any]]:
    """List tenant API key metadata without exposing key_hash or plaintext secrets."""
    _ensure_initialized()
    ph = "%s" if is_postgres_enabled() else "?"
    scoped_tid = str(tenant_id).strip() if tenant_id is not None and str(tenant_id).strip() else ""

    def _run(conn: Any) -> list[Any]:
        if scoped_tid:
            return conn.execute(
                "SELECT id, key_prefix, tenant_id, role, allowed_avenues, label, "
                "expires_at, revoked, revoked_at, created_at "
                f"FROM tenant_api_keys WHERE tenant_id = {ph} ORDER BY id DESC",
                (scoped_tid,),
            ).fetchall()
        if is_postgres_enabled():
            return conn.execute(
                "SELECT id, key_prefix, tenant_id, role, allowed_avenues, label, "
                "expires_at, revoked, revoked_at, created_at "
                "FROM list_tenant_api_keys_admin()"
            ).fetchall()
        return conn.execute(
            "SELECT id, key_prefix, tenant_id, role, allowed_avenues, label, "
            "expires_at, revoked, revoked_at, created_at "
            "FROM tenant_api_keys ORDER BY id DESC"
        ).fetchall()

    if is_postgres_enabled():
        with pg_transaction(scoped_tid or DEFAULT_TENANT_ID) as conn:
            rows = _run(conn)
    else:
        with get_conn(readonly=True) as conn:
            rows = _run(conn)
    out: list[dict[str, Any]] = []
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
ROLE_TENANT_ADMIN = "tenant_admin"
ROLE_TENANT_OPERATOR = "tenant_operator"
ROLE_TENANT_VIEWER = "tenant_viewer"
ROLE_M2M_WORKER = "m2m_worker"
VALID_ROLES = frozenset(
    {
        ROLE_INTERNAL_ADMIN,
        ROLE_TENANT_ADMIN,
        ROLE_TENANT_OPERATOR,
        ROLE_TENANT_VIEWER,
        ROLE_M2M_WORKER,
    }
)
ALL_AVENUES: tuple[str, ...] = tuple(sorted(ALLOWED_ENTITIES))


@dataclass(frozen=True)
class AuthPrincipal:
    """Verified caller identity, tenant boundary, role, and avenue permissions."""

    user_id: str
    tenant_id: str
    role: str
    allowed_avenues: tuple[str, ...] = ()
    auth_method: str = "unknown"
    email: str = ""
    key_prefix: str = ""
    claims: dict[str, Any] = field(default_factory=dict)

    @property
    def auth_source(self) -> str:
        return self.auth_method

    def is_admin(self) -> bool:
        return self.role == ROLE_INTERNAL_ADMIN

    def is_internal_admin(self) -> bool:
        return self.role == ROLE_INTERNAL_ADMIN

    def can_write(self) -> bool:
        return self.role in {
            ROLE_INTERNAL_ADMIN,
            ROLE_TENANT_ADMIN,
            ROLE_TENANT_OPERATOR,
            ROLE_M2M_WORKER,
        }

    def can_access_tenant(self, tenant_id: str | None) -> bool:
        if self.is_admin():
            return True
        if not self.tenant_id or not tenant_id:
            return False
        return str(tenant_id).strip() == self.tenant_id

    def can_access_avenue(self, entity: str | None) -> bool:
        if self.is_admin():
            return True
        if "*" in self.allowed_avenues:
            return True
        ent = str(entity or "").strip()
        if not ent or not self.allowed_avenues:
            return False
        ent_lower = ent.lower()
        if any(str(av).strip().lower() == ent_lower for av in self.allowed_avenues):
            return True
        try:
            import branding as _branding
        except ImportError:
            return False
        try:
            entity_key = _branding.resolve_entity_key(ent, white_label=False)
        except ValueError:
            return False
        for av in self.allowed_avenues:
            av_str = str(av).strip()
            if av_str.lower() == entity_key:
                return True
            try:
                av_key = _branding.resolve_entity_key(av_str, white_label=False)
            except ValueError:
                av_key = ""
            if av_key and av_key == entity_key:
                return True
        return False

    def can_access_matter(self, matter: dict[str, Any]) -> bool:
        if self.is_admin():
            return True
        if not self.can_access_avenue(matter.get("entity")):
            return False
        matter_tid = str(matter.get("tenant_id") or "spatialops-internal").strip()
        if matter_tid != self.tenant_id:
            return False
        return True

    def allowed_entity_names(self, all_entities: Sequence[str]) -> tuple[str, ...]:
        if self.is_admin() or "*" in self.allowed_avenues:
            return tuple(all_entities)
        return tuple(ent for ent in all_entities if self.can_access_avenue(ent))

    def to_dict(self) -> dict[str, Any]:
        return {
            "authenticated": True,
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "role": self.role,
            "allowed_avenues": list(self.allowed_avenues),
            "auth_method": self.auth_method,
            "auth_source": self.auth_method,
            "email": self.email,
        }

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "role": self.role,
            "allowed_avenues": list(self.allowed_avenues),
            "auth_source": self.auth_method,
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

    principal: AuthPrincipal | None

    def __new__(
        cls,
        ok: bool,
        status_code: int,
        error: dict[str, str],
        principal: AuthPrincipal | None = None,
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
    if principal is None:
        principal = getattr(handler, "auth_principal", None)
    if isinstance(principal, AuthPrincipal):
        return principal
    if not hasattr(handler, "principal") and not hasattr(handler, "auth_principal"):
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


def require_tenant_admin(handler: Any, send_body: bool = True) -> bool:
    """Enforce role in {internal_admin, tenant_admin}, sending HTTP 403 if denied."""
    principal = get_handler_principal(handler)
    if principal.role in {ROLE_INTERNAL_ADMIN, ROLE_TENANT_ADMIN}:
        return True
    handler._send_json(
        403,
        {
            "error": "FORBIDDEN_ADMIN_ONLY",
            "message": "This endpoint requires tenant_admin or internal_admin role.",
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


def require_avenue_access(handler: Any, entity: str | None, send_body: bool = True) -> bool:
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
    matter_id: str | None,
    *,
    send_body: bool = True,
    allow_missing: bool = False,
) -> tuple[bool, str | None]:
    """Verify the caller can access matter_id (or resolve latest scoped matter when omitted).

    Returns (allowed, resolved_matter_id). On denial, sends 403 or 404 and returns (False, None).
    """
    principal = get_handler_principal(handler)
    if principal.is_admin():
        return True, matter_id

    if matter_id:
        scoped_existing = get_matter(matter_id, tenant_id=principal.tenant_id)
        if scoped_existing is not None:
            if not principal.can_access_matter(scoped_existing):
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

        existing = get_matter(matter_id, unscoped=True)
        if existing is None:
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


def normalize_avenues(raw: Any) -> tuple[str, ...]:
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


def current_billing_period(now_ts: float | None = None) -> str:
    if now_ts is None:
        now_dt = dt.datetime.now(dt.UTC)
    else:
        now_dt = dt.datetime.fromtimestamp(float(now_ts), tz=dt.UTC)
    return now_dt.strftime("%Y-%m")


def _row_to_plan(r: Any) -> dict[str, Any]:
    raw_features = r["features_json"] or "[]"
    try:
        features = json.loads(raw_features)
        if not isinstance(features, list):
            features = []
    except (ValueError, TypeError):
        features = []
    plan_code = r["plan_code"]
    plan_id = r["plan_id"] or _normalize_plan_id(plan_code)
    display_name = r["display_name"] or r["name"] or f"FieldIT {plan_code.title()}"
    name = r["name"] or display_name
    monthly_price_usd = float(r["monthly_price_usd"] or 0.0)
    monthly_price_cents = int(r["monthly_price_cents"] or round(monthly_price_usd * 100))
    return {
        "plan_code": plan_code,
        "plan_id": plan_id,
        "display_name": display_name,
        "name": name,
        "description": r["description"] or "",
        "monthly_price_usd": monthly_price_usd,
        "monthly_price_cents": monthly_price_cents,
        "currency": r["currency"] or "usd",
        "stripe_price_id": r["stripe_price_id"] or "",
        "seat_limit": int(r["seat_limit"] or 1),
        "max_matters": int(r["max_matters"] or 0),
        "monthly_matter_quota": int(r["monthly_matter_quota"] or r["max_matters"] or 0),
        "max_compiles_per_month": int(r["max_compiles_per_month"] or 0),
        "monthly_compile_quota": int(r["monthly_compile_quota"] or r["max_compiles_per_month"] or 0),
        "features": features,
        "active": bool(r["active"]),
        "created_at": r["created_at"] or r["updated_at"],
        "updated_at": r["updated_at"],
    }


_plan_row_to_dict = _row_to_plan


def _row_to_subscription(r: Any) -> dict[str, Any]:
    plan_code = r["plan_code"] or _normalize_plan_code(r["plan_id"])
    plan_id = r["plan_id"] or _normalize_plan_id(plan_code)
    return {
        "tenant_id": r["tenant_id"],
        "entity": r["entity"] or "FieldIT",
        "plan_code": plan_code,
        "plan_id": plan_id,
        "status": r["status"] or "inactive",
        "stripe_customer_id": r["stripe_customer_id"] or "",
        "stripe_subscription_id": r["stripe_subscription_id"] or "",
        "seat_count": int(r["seat_count"] or 1),
        "active_seats": int(r["active_seats"] or 1),
        "current_period_start": r["current_period_start"],
        "current_period_end": r["current_period_end"] or "",
        "grace_until": r["grace_until"] or "",
        "cancel_at_period_end": bool(r["cancel_at_period_end"]),
        "provisioned": bool(r["provisioned"]),
        "last_payment_error": r["last_payment_error"] or "",
        "last_synced_at": r["last_synced_at"] or "",
        "created_at": r["created_at"] or r["updated_at"],
        "updated_at": r["updated_at"],
    }


_subscription_row_to_dict = _row_to_subscription


def list_plans(active_only: bool = True) -> list[dict[str, Any]]:
    """Return available SaaS billing plans."""
    _ensure_initialized()

    def _run(conn: Any) -> list[dict[str, Any]]:
        if active_only:
            rows = conn.execute(
                "SELECT * FROM plans WHERE active = 1 ORDER BY monthly_price_cents ASC, plan_code ASC"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM plans ORDER BY monthly_price_cents ASC, plan_code ASC"
            ).fetchall()
        return [_row_to_plan(r) for r in rows]

    if is_postgres_enabled():
        with pg_transaction() as conn:
            return _run(conn)
    with get_conn(readonly=True) as conn:
        return _run(conn)


def get_plan(plan_ref: str) -> dict[str, Any] | None:
    """Return a single plan row by plan_code or plan_id, or None."""
    ref = str(plan_ref or "").strip().lower()
    if not ref:
        return None
    _ensure_initialized()

    def _run(conn: Any, ph: str) -> dict[str, Any] | None:
        row = conn.execute(
            f"SELECT * FROM plans WHERE LOWER(plan_code) = {ph} OR LOWER(plan_id) = {ph} LIMIT 1",
            (ref, ref),
        ).fetchone()
        return _row_to_plan(row) if row else None

    if is_postgres_enabled():
        with pg_transaction() as conn:
            return _run(conn, "%s")
    with get_conn(readonly=True) as conn:
        return _run(conn, "?")


def get_plan_by_stripe_price(stripe_price_id: str) -> dict[str, Any] | None:
    price_id = str(stripe_price_id or "").strip()
    if not price_id:
        return None
    _ensure_initialized()

    def _run(conn: Any, ph: str) -> dict[str, Any] | None:
        row = conn.execute(
            f"SELECT * FROM plans WHERE stripe_price_id = {ph} LIMIT 1", (price_id,)
        ).fetchone()
        return _row_to_plan(row) if row else None

    if is_postgres_enabled():
        with pg_transaction() as conn:
            return _run(conn, "%s")
    with get_conn(readonly=True) as conn:
        return _run(conn, "?")


def get_subscription(tenant_id: str = "default") -> dict[str, Any] | None:
    """Return the cached subscription record for tenant_id."""
    tid = str(tenant_id or "").strip()
    if not tid:
        return None
    _ensure_initialized()

    def _run(conn: Any, ph: str) -> dict[str, Any] | None:
        row = conn.execute(f"SELECT * FROM subscriptions WHERE tenant_id = {ph}", (tid,)).fetchone()
        return _row_to_subscription(row) if row else None

    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _run(conn, "%s")
    with get_conn(readonly=True) as conn:
        return _run(conn, "?")


def find_subscription_by_stripe(
    stripe_subscription_id: str = "",
    stripe_customer_id: str = "",
) -> dict[str, Any] | None:
    sub_id = str(stripe_subscription_id or "").strip()
    cust_id = str(stripe_customer_id or "").strip()
    if not sub_id and not cust_id:
        return None
    _ensure_initialized()

    def _run(conn: Any, ph: str) -> dict[str, Any] | None:
        if sub_id:
            row = conn.execute(
                f"SELECT * FROM subscriptions WHERE stripe_subscription_id = {ph} LIMIT 1",
                (sub_id,),
            ).fetchone()
            if row:
                return _row_to_subscription(row)
        if cust_id:
            row = conn.execute(
                f"SELECT * FROM subscriptions WHERE stripe_customer_id = {ph} LIMIT 1",
                (cust_id,),
            ).fetchone()
            if row:
                return _row_to_subscription(row)
        return None

    if is_postgres_enabled():
        with pg_transaction(DEFAULT_TENANT_ID) as conn:
            try:
                row = conn.execute(
                    "SELECT * FROM resolve_subscription_by_stripe(%s, %s) LIMIT 1",
                    (sub_id, cust_id),
                ).fetchone()
            except Exception as exc:
                if "resolve_subscription_by_stripe" in str(exc):
                    raise RuntimeError(
                        "PostgreSQL SECURITY DEFINER function resolve_subscription_by_stripe(TEXT, TEXT) "
                        "is missing or inaccessible; run init-rls.sql / schema initialization."
                    ) from exc
                raise
            return _row_to_subscription(row) if row else None
    with get_conn(readonly=True) as conn:
        return _run(conn, "?")

def apply_billing_sync_event(
    *,
    event_id: str,
    tenant_id: str,
    event_type: str,
    payload_sha256: str,
    subscription_data: dict[str, Any],
    plan_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Atomically deduplicate event_id and upsert plans + subscriptions."""
    eid = str(event_id or "").strip()
    tid = str(tenant_id or "default").strip() or "default"
    etype = str(event_type or "billing.sync").strip() or "billing.sync"
    if not eid:
        raise ValueError("missing_event_id")

    _ensure_initialized()
    now = utc_now()

    def _run(conn: Any, ph: str) -> dict[str, Any]:
        p4 = ", ".join([ph] * 4)
        ev_cur = conn.execute(
            f"""
            INSERT INTO billing_sync_events (
                event_id, tenant_id, event_type, payload_sha256, status, received_at
            ) VALUES ({p4}, 'applied', {ph})
            ON CONFLICT(event_id) DO NOTHING
            """,
            (eid, tid, etype, payload_sha256, now),
        )
        if ev_cur.rowcount == 0:
            existing = conn.execute(
                f"SELECT event_id, received_at, status FROM billing_sync_events WHERE event_id = {ph}",
                (eid,),
            ).fetchone()
            return {
                "applied": False,
                "deduplicated": True,
                "event_id": eid,
                "first_seen_at": existing["received_at"] if existing else now,
            }

        raw_plan = (
            (plan_data or {}).get("plan_code")
            or (plan_data or {}).get("plan_id")
            or subscription_data.get("plan_code")
            or subscription_data.get("plan_id")
            or "starter"
        )
        plan_code = _normalize_plan_code(raw_plan, default="starter")
        plan_id = _normalize_plan_id(raw_plan, default="fieldit_starter")

        if isinstance(plan_data, dict) and plan_code:
            existing_plan = conn.execute(
                f"SELECT * FROM plans WHERE plan_code = {ph}", (plan_code,)
            ).fetchone()
            display_name = str(
                plan_data.get("display_name")
                or plan_data.get("name")
                or (existing_plan["display_name"] if existing_plan else f"FieldIT {plan_code.title()}")
            ).strip()
            monthly_price = float(
                plan_data.get(
                    "monthly_price_usd",
                    existing_plan["monthly_price_usd"] if existing_plan else 0.0,
                )
            )
            monthly_price_cents = int(
                plan_data.get("monthly_price_cents", round(monthly_price * 100))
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
            monthly_matter_quota = int(
                plan_data.get(
                    "monthly_matter_quota",
                    existing_plan["monthly_matter_quota"] if existing_plan else max_matters,
                )
            )
            max_compiles = int(
                plan_data.get(
                    "max_compiles_per_month",
                    existing_plan["max_compiles_per_month"] if existing_plan else 30,
                )
            )
            monthly_compile_quota = int(
                plan_data.get(
                    "monthly_compile_quota",
                    existing_plan["monthly_compile_quota"] if existing_plan else max_compiles,
                )
            )
            seat_limit = int(
                plan_data.get(
                    "seat_limit",
                    existing_plan["seat_limit"] if existing_plan else 2,
                )
            )
            description = str(
                plan_data.get(
                    "description",
                    existing_plan["description"] if existing_plan else "",
                )
                or ""
            )
            raw_feats = plan_data.get("features")
            if isinstance(raw_feats, list):
                features_json = json.dumps([str(f) for f in raw_feats])
            elif existing_plan:
                features_json = existing_plan["features_json"]
            else:
                features_json = "[]"
            active_flag = 1 if plan_data.get("active", True) else 0
            created_plan_at = existing_plan["created_at"] if existing_plan and existing_plan["created_at"] else now
            p7 = ", ".join([ph] * 7)
            p10 = ", ".join([ph] * 10)
            conn.execute(
                f"""
                INSERT INTO plans (
                    plan_code, plan_id, display_name, name, description,
                    monthly_price_usd, monthly_price_cents, currency, stripe_price_id,
                    seat_limit, max_matters, monthly_matter_quota,
                    max_compiles_per_month, monthly_compile_quota,
                    features_json, active, created_at, updated_at
                ) VALUES ({p7}, 'usd', {p10})
                ON CONFLICT(plan_code) DO UPDATE SET
                    plan_id = excluded.plan_id,
                    display_name = excluded.display_name,
                    name = excluded.name,
                    description = excluded.description,
                    monthly_price_usd = excluded.monthly_price_usd,
                    monthly_price_cents = excluded.monthly_price_cents,
                    stripe_price_id = excluded.stripe_price_id,
                    seat_limit = excluded.seat_limit,
                    max_matters = excluded.max_matters,
                    monthly_matter_quota = excluded.monthly_matter_quota,
                    max_compiles_per_month = excluded.max_compiles_per_month,
                    monthly_compile_quota = excluded.monthly_compile_quota,
                    features_json = excluded.features_json,
                    active = excluded.active,
                    updated_at = excluded.updated_at
                """,
                (
                    plan_code,
                    plan_id,
                    display_name,
                    display_name,
                    description,
                    monthly_price,
                    monthly_price_cents,
                    stripe_price_id,
                    seat_limit,
                    max_matters,
                    monthly_matter_quota,
                    max_compiles,
                    monthly_compile_quota,
                    features_json,
                    active_flag,
                    created_plan_at,
                    now,
                ),
            )
        else:
            plan_exists = conn.execute(
                f"SELECT 1 FROM plans WHERE plan_code = {ph}", (plan_code,)
            ).fetchone()
            if not plan_exists:
                raise ValueError(f"unknown_plan_code: {plan_code}")

        existing_sub = conn.execute(
            f"SELECT * FROM subscriptions WHERE tenant_id = {ph}", (tid,)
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
        provisioned = 1 if status in ("active", "trialing") else (
            int(existing_sub["provisioned"]) if existing_sub else 0
        )
        last_synced_at = str(subscription_data.get("last_synced_at") or now).strip() or now
        created_sub_at = existing_sub["created_at"] if existing_sub and existing_sub["created_at"] else now

        p14 = ", ".join([ph] * 14)
        conn.execute(
            f"""
            INSERT INTO subscriptions (
                tenant_id, entity, plan_code, plan_id, status, stripe_customer_id,
                stripe_subscription_id, current_period_end, grace_until,
                cancel_at_period_end, provisioned, last_synced_at, created_at, updated_at
            ) VALUES ({p14})
            ON CONFLICT(tenant_id) DO UPDATE SET
                entity = excluded.entity,
                plan_code = excluded.plan_code,
                plan_id = excluded.plan_id,
                status = excluded.status,
                stripe_customer_id = excluded.stripe_customer_id,
                stripe_subscription_id = excluded.stripe_subscription_id,
                current_period_end = excluded.current_period_end,
                grace_until = excluded.grace_until,
                cancel_at_period_end = excluded.cancel_at_period_end,
                provisioned = excluded.provisioned,
                last_synced_at = excluded.last_synced_at,
                updated_at = excluded.updated_at
            """,
            (
                tid,
                entity,
                plan_code,
                plan_id,
                status,
                stripe_customer_id,
                stripe_subscription_id,
                current_period_end,
                grace_until,
                cancel_at_period_end,
                provisioned,
                last_synced_at,
                created_sub_at,
                now,
            ),
        )

        sub_row = conn.execute(f"SELECT * FROM subscriptions WHERE tenant_id = {ph}", (tid,)).fetchone()
        plan_row = conn.execute(f"SELECT * FROM plans WHERE plan_code = {ph}", (plan_code,)).fetchone()
        return {
            "applied": True,
            "deduplicated": False,
            "event_id": eid,
            "received_at": now,
            "subscription": _row_to_subscription(sub_row),
            "plan": _row_to_plan(plan_row),
        }

    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _run(conn, "%s")
    with get_write_conn() as conn:
        return _run(conn, "?")


def _upsert_subscription_in_conn(
    conn: Any,
    ph: str,
    tid: str,
    plan_id: str | None = None,
    *,
    stripe_customer_id: str | None = None,
    stripe_subscription_id: str | None = None,
    status: str | None = None,
    seat_count: int | None = None,
    active_seats: int | None = None,
    current_period_start: str | None = None,
    current_period_end: str | None = None,
    grace_until: str | None = None,
    clear_grace_until: bool = False,
    cancel_at_period_end: bool | None = None,
    provisioned: bool | None = None,
    last_payment_error: str | None = None,
    last_synced_at: str | None = None,
    entity: str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    ts = now or utc_now()
    existing = conn.execute(
        f"SELECT * FROM subscriptions WHERE tenant_id = {ph}", (tid,)
    ).fetchone()
    raw_plan = str(plan_id or "").strip() or (
        existing["plan_id"] if existing and existing["plan_id"] else "fieldit_starter"
    )
    plan_row = conn.execute(
        f"SELECT plan_code, plan_id FROM plans WHERE LOWER(plan_id) = {ph} OR LOWER(plan_code) = {ph} LIMIT 1",
        (raw_plan.lower(), raw_plan.lower()),
    ).fetchone()
    if plan_row:
        resolved_plan_code = plan_row["plan_code"]
        resolved_plan_id = plan_row["plan_id"]
    else:
        resolved_plan_code = "starter"
        resolved_plan_id = "fieldit_starter"

    entity_val = (
        str(entity).strip()
        if entity is not None and str(entity).strip()
        else (existing["entity"] if existing and existing["entity"] else "FieldIT")
    )
    cust_val = (
        str(stripe_customer_id).strip()
        if stripe_customer_id is not None
        else (existing["stripe_customer_id"] if existing else "")
    )
    sub_val = (
        str(stripe_subscription_id).strip()
        if stripe_subscription_id is not None
        else (existing["stripe_subscription_id"] if existing else "")
    )
    status_val = (
        str(status).strip().lower()
        if status is not None
        else (existing["status"] if existing else "inactive")
    )
    seats_val = (
        max(1, int(seat_count))
        if seat_count is not None
        else (int(existing["seat_count"]) if existing else 1)
    )
    active_seats_val = (
        max(1, int(active_seats))
        if active_seats is not None
        else (int(existing["active_seats"]) if existing else 1)
    )
    period_start_val = (
        current_period_start
        if current_period_start is not None
        else (existing["current_period_start"] if existing else None)
    )
    period_end_val = (
        current_period_end
        if current_period_end is not None
        else (existing["current_period_end"] if existing else None)
    )
    if clear_grace_until:
        grace_val = None
    elif grace_until is not None:
        grace_val = grace_until
    else:
        grace_val = existing["grace_until"] if existing else None
    cancel_val = (
        (1 if cancel_at_period_end else 0)
        if cancel_at_period_end is not None
        else (int(existing["cancel_at_period_end"]) if existing else 0)
    )
    prov_val = (
        (1 if provisioned else 0)
        if provisioned is not None
        else (int(existing["provisioned"]) if existing else 0)
    )
    pay_err_val = (
        str(last_payment_error)
        if last_payment_error is not None
        else (existing["last_payment_error"] if existing else "")
    )
    synced_val = (
        last_synced_at
        if last_synced_at is not None
        else (existing["last_synced_at"] if existing and existing["last_synced_at"] else ts)
    )
    created_val = existing["created_at"] if existing and existing["created_at"] else ts

    p18 = ", ".join([ph] * 18)
    conn.execute(
        f"""
        INSERT INTO subscriptions (
            tenant_id, entity, plan_code, plan_id, stripe_customer_id, stripe_subscription_id,
            status, seat_count, active_seats, current_period_start,
            current_period_end, grace_until, cancel_at_period_end,
            provisioned, last_payment_error, last_synced_at, created_at, updated_at
        ) VALUES ({p18})
        ON CONFLICT(tenant_id) DO UPDATE SET
            entity = excluded.entity,
            plan_code = excluded.plan_code,
            plan_id = excluded.plan_id,
            stripe_customer_id = excluded.stripe_customer_id,
            stripe_subscription_id = excluded.stripe_subscription_id,
            status = excluded.status,
            seat_count = excluded.seat_count,
            active_seats = excluded.active_seats,
            current_period_start = excluded.current_period_start,
            current_period_end = excluded.current_period_end,
            grace_until = excluded.grace_until,
            cancel_at_period_end = excluded.cancel_at_period_end,
            provisioned = excluded.provisioned,
            last_payment_error = excluded.last_payment_error,
            last_synced_at = excluded.last_synced_at,
            updated_at = excluded.updated_at
        """,
        (
            tid,
            entity_val,
            resolved_plan_code,
            resolved_plan_id,
            cust_val,
            sub_val,
            status_val,
            seats_val,
            active_seats_val,
            period_start_val,
            period_end_val,
            grace_val,
            cancel_val,
            prov_val,
            pay_err_val,
            synced_val,
            created_val,
            ts,
        ),
    )
    row = conn.execute(
        f"SELECT * FROM subscriptions WHERE tenant_id = {ph}", (tid,)
    ).fetchone()
    return _row_to_subscription(row)


def upsert_subscription(
    tenant_id: str,
    plan_id: str | None = None,
    *,
    stripe_customer_id: str | None = None,
    stripe_subscription_id: str | None = None,
    status: str | None = None,
    seat_count: int | None = None,
    active_seats: int | None = None,
    current_period_start: str | None = None,
    current_period_end: str | None = None,
    grace_until: str | None = None,
    clear_grace_until: bool = False,
    cancel_at_period_end: bool | None = None,
    provisioned: bool | None = None,
    last_payment_error: str | None = None,
    last_synced_at: str | None = None,
    entity: str | None = None,
) -> dict[str, Any]:
    tid = str(tenant_id or "").strip()
    if not tid:
        raise ValueError("tenant_id is required")
    _ensure_initialized()
    now = utc_now()
    def _run(conn: Any, ph: str) -> dict[str, Any]:
        return _upsert_subscription_in_conn(
            conn,
            ph,
            tid,
            plan_id,
            stripe_customer_id=stripe_customer_id,
            stripe_subscription_id=stripe_subscription_id,
            status=status,
            seat_count=seat_count,
            active_seats=active_seats,
            current_period_start=current_period_start,
            current_period_end=current_period_end,
            grace_until=grace_until,
            clear_grace_until=clear_grace_until,
            cancel_at_period_end=cancel_at_period_end,
            provisioned=provisioned,
            last_payment_error=last_payment_error,
            last_synced_at=last_synced_at,
            entity=entity,
            now=now,
        )

    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _run(conn, "%s")
    with get_write_conn() as conn:
        return _run(conn, "?")


def _apply_matter_payment_in_conn(
    conn: Any,
    ph: str,
    tid: str,
    matter_payment_update: dict[str, Any],
    *,
    now: str,
) -> dict[str, Any]:
    """Reconcile a paid client invoice checkout onto a tenant-owned matter inside an active transaction."""
    matter_id = str(matter_payment_update.get("matter_id") or "").strip()
    payment_kind = str(matter_payment_update.get("payment_kind") or "full").strip().lower()
    checkout_payment_status = str(matter_payment_update.get("payment_status") or "").strip().lower()
    paid_at_ts = str(matter_payment_update.get("paid_at") or "").strip() or now
    session_id = str(matter_payment_update.get("stripe_session_id") or "").strip()

    if not matter_id or checkout_payment_status != "paid":
        return {
            "updated": False,
            "reason": "unpaid_or_missing_matter_id",
            "tenant_id": tid,
            "matter_id": matter_id,
            "payment_kind": payment_kind,
        }

    if payment_kind not in ("deposit", "balance", "full"):
        return {
            "updated": False,
            "reason": "unsupported_payment_kind",
            "tenant_id": tid,
            "matter_id": matter_id,
            "payment_kind": payment_kind,
        }

    m = conn.execute(
        f"SELECT * FROM matters WHERE tenant_id = {ph} AND matter_id = {ph}",
        (tid, matter_id),
    ).fetchone()
    if m is None:
        return {
            "updated": False,
            "reason": "matter_not_found",
            "tenant_id": tid,
            "matter_id": matter_id,
            "payment_kind": payment_kind,
        }

    current_status = str(m["payment_status"] or "UNPAID").strip().upper()
    if current_status not in VALID_PAYMENT_STATUSES:
        current_status = "UNPAID"
    current_deposit_paid_at = str(m["deposit_paid_at"] or "").strip()
    current_paid_at = str(m["paid_at"] or "").strip()

    next_status = current_status
    next_deposit_paid_at = current_deposit_paid_at
    next_paid_at = current_paid_at

    if payment_kind == "deposit":
        if current_status != "PAID":
            next_status = "DEPOSIT_PAID"
            next_deposit_paid_at = current_deposit_paid_at or paid_at_ts
    else:
        line_items = _read_line_items(conn, matter_id, tenant_id=tid)
        issue_date = m["issue_date"] or (m["created_at"][:10] if m["created_at"] else now[:10])
        payment_terms = m["payment_terms"] or "Net 15"
        due_date = m["due_date"] or calculate_due_date(issue_date, payment_terms)
        quote_totals = compute_quote_totals(
            line_items=line_items,
            pricing_tier=m["pricing_tier"],
            overhead_floor_usd=float(m["overhead_floor_usd"] or 0.0),
            tax_rate_pct=float(m["tax_rate_pct"] or 0.0),
            tax_exempt=bool(m["tax_exempt"]),
            deposit_type=m["deposit_type"] or "percent",
            deposit_value=float(m["deposit_value"] or 0.0),
            fallback_full_usd=float(m["full_value_usd"] or 0.0),
            issue_date=issue_date,
            payment_terms=payment_terms,
            custom_due_date=due_date,
        )
        deposit_due = float(quote_totals.get("deposit_due") or 0.0)
        next_status = "PAID"
        next_paid_at = current_paid_at or paid_at_ts
        if deposit_due > 0 and not next_deposit_paid_at:
            next_deposit_paid_at = paid_at_ts

    changed = (
        next_status != current_status
        or next_deposit_paid_at != current_deposit_paid_at
        or next_paid_at != current_paid_at
    )
    if changed:
        conn.execute(
            f"""
            UPDATE matters
            SET payment_status = {ph}, deposit_paid_at = {ph}, paid_at = {ph}, updated_at = {ph}
            WHERE tenant_id = {ph} AND matter_id = {ph}
            """,
            (next_status, next_deposit_paid_at, next_paid_at, now, tid, matter_id),
        )
        ev_msg = (
            f"Stripe invoice payment ({payment_kind}) reconciled -> {next_status}"
            + (f" ({session_id})" if session_id else ".")
        )[:240]
        conn.execute(
            f"INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES ({ph}, {ph}, {ph}, 'stripe-webhook', {ph})",
            (tid, matter_id, now, ev_msg),
        )

    return {
        "updated": changed,
        "tenant_id": tid,
        "matter_id": matter_id,
        "payment_kind": payment_kind,
        "payment_status": next_status,
        "deposit_paid_at": next_deposit_paid_at,
        "paid_at": next_paid_at,
    }


def apply_stripe_webhook_event(
    *,
    event_id: str,
    event_type: str,
    tenant_id: str,
    payload_sha256: str,
    subscription_updates: dict[str, Any] | None = None,
    matter_payment_update: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Atomically deduplicate event_id, upsert subscription or reconcile matter payment, and record event_id."""
    eid = str(event_id or "").strip()
    if not eid:
        raise ValueError("event_id is required")
    tid = str(tenant_id or "").strip() or DEFAULT_TENANT_ID
    _ensure_initialized()
    now = utc_now()

    def _run(conn: Any, ph: str) -> dict[str, Any]:
        p5 = ", ".join([ph] * 5)
        ev_cur = conn.execute(
            f"""
            INSERT INTO stripe_webhook_events (event_id, event_type, tenant_id, payload_sha256, received_at)
            VALUES ({p5})
            ON CONFLICT(event_id) DO NOTHING
            """,
            (eid, str(event_type or ""), tid, str(payload_sha256 or ""), now),
        )
        if ev_cur.rowcount == 0:
            existing = conn.execute(
                f"SELECT received_at FROM stripe_webhook_events WHERE event_id = {ph}",
                (eid,),
            ).fetchone()
            return {
                "accepted": False,
                "applied": False,
                "deduplicated": True,
                "event_id": eid,
                "first_seen_at": existing["received_at"] if existing else now,
                "subscription": None,
                "matter_payment": None,
            }

        subscription: dict[str, Any] | None = None
        if subscription_updates is not None:
            subscription = _upsert_subscription_in_conn(
                conn,
                ph,
                tid,
                now=now,
                **subscription_updates,
            )

        matter_payment: dict[str, Any] | None = None
        if matter_payment_update is not None:
            matter_payment = _apply_matter_payment_in_conn(
                conn,
                ph,
                tid,
                matter_payment_update,
                now=now,
            )

        return {
            "accepted": True,
            "applied": True,
            "deduplicated": False,
            "event_id": eid,
            "received_at": now,
            "subscription": subscription,
            "matter_payment": matter_payment,
        }

    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _run(conn, "%s")
    with get_write_conn() as conn:
        return _run(conn, "?")


def record_usage_event(
    tenant_id: str,
    event_type: str,
    matter_id: str | None = None,
    quantity: int = 1,
    metadata: dict[str, Any] | None = None,
    billing_period: str | None = None,
    stage_code: str = "",
    idempotency_key: str = "",
) -> dict[str, Any]:
    """Record a local metered usage event without external calls.

    When ``idempotency_key`` is non-empty, duplicate ``(tenant_id, idempotency_key)``
    inserts are deduplicated and the existing row is returned without double-counting.
    """
    tid = str(tenant_id or "default").strip() or "default"
    etype = str(event_type or "").strip()
    if not etype:
        raise ValueError("event_type is required")
    qty = max(1, int(quantity or 1))
    period = str(billing_period or "").strip() or current_billing_period()
    meta_json = json.dumps(metadata if isinstance(metadata, dict) else {}, sort_keys=True)
    mid_val = str(matter_id or "").strip()
    stg_val = str(stage_code or "").strip()
    idem_key = str(idempotency_key or "").strip()
    now = utc_now()
    _ensure_initialized()

    def _row_to_usage_dict(row: Any, *, deduplicated: bool) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "tenant_id": str(row["tenant_id"]),
            "matter_id": str(row["matter_id"] or ""),
            "event_type": str(row["event_type"]),
            "quantity": int(row["quantity"]),
            "stage_code": str(row["stage_code"] or ""),
            "billing_period": str(row["billing_period"] or ""),
            "idempotency_key": str(row["idempotency_key"] or ""),
            "created_at": str(row["created_at"]),
            "deduplicated": deduplicated,
        }

    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            if idem_key:
                row = conn.execute(
                    """
                    INSERT INTO usage_events (
                        tenant_id, matter_id, event_type, quantity, stage_code,
                        billing_period, idempotency_key, metadata_json, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (tenant_id, idempotency_key) WHERE idempotency_key <> '' DO NOTHING
                    RETURNING id, tenant_id, matter_id, event_type, quantity,
                              stage_code, billing_period, idempotency_key, created_at
                    """,
                    (tid, mid_val, etype, qty, stg_val, period, idem_key, meta_json, now),
                ).fetchone()
                if row is not None:
                    return _row_to_usage_dict(row, deduplicated=False)
                existing = conn.execute(
                    """
                    SELECT id, tenant_id, matter_id, event_type, quantity,
                           stage_code, billing_period, idempotency_key, created_at
                    FROM usage_events
                    WHERE tenant_id = %s AND idempotency_key = %s
                    """,
                    (tid, idem_key),
                ).fetchone()
                if existing is not None:
                    return _row_to_usage_dict(existing, deduplicated=True)
                ev_id = 0
            else:
                row = conn.execute(
                    """
                    INSERT INTO usage_events (
                        tenant_id, matter_id, event_type, quantity, stage_code,
                        billing_period, idempotency_key, metadata_json, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (tid, mid_val, etype, qty, stg_val, period, "", meta_json, now),
                ).fetchone()
                ev_id = int(row["id"]) if row else 0
    else:
        with get_write_conn() as conn:
            if idem_key:
                cur = conn.execute(
                    """
                    INSERT INTO usage_events (
                        tenant_id, matter_id, event_type, quantity, stage_code,
                        billing_period, idempotency_key, metadata_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(tenant_id, idempotency_key) WHERE idempotency_key <> '' DO NOTHING
                    """,
                    (tid, mid_val, etype, qty, stg_val, period, idem_key, meta_json, now),
                )
                if cur.rowcount == 0:
                    existing = conn.execute(
                        """
                        SELECT id, tenant_id, matter_id, event_type, quantity,
                               stage_code, billing_period, idempotency_key, created_at
                        FROM usage_events
                        WHERE tenant_id = ? AND idempotency_key = ?
                        """,
                        (tid, idem_key),
                    ).fetchone()
                    if existing is not None:
                        return _row_to_usage_dict(existing, deduplicated=True)
                ev_id = int(cur.lastrowid or 0)
            else:
                cur = conn.execute(
                    """
                    INSERT INTO usage_events (
                        tenant_id, matter_id, event_type, quantity, stage_code,
                        billing_period, idempotency_key, metadata_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (tid, mid_val, etype, qty, stg_val, period, "", meta_json, now),
                )
                ev_id = int(cur.lastrowid or 0)
    return {
        "id": ev_id,
        "tenant_id": tid,
        "matter_id": matter_id if matter_id is not None else mid_val,
        "event_type": etype,
        "quantity": qty,
        "stage_code": stg_val,
        "billing_period": period,
        "idempotency_key": idem_key,
        "created_at": now,
        "deduplicated": False,
    }


def get_usage_summary(tenant_id: str = "default", month_prefix: str | None = None) -> dict[str, int]:
    """Return counts for active FieldIT matters and monthly compiles."""
    tid = str(tenant_id or "default").strip() or "default"
    period = str(month_prefix or "").strip() or current_billing_period()
    _ensure_initialized()

    def _run(conn: Any, ph: str) -> dict[str, int]:
        matters_row = conn.execute(
            f"""
            SELECT COUNT(*) AS c FROM matters
            WHERE tenant_id = {ph}
              AND archived = 0
              AND (LOWER(entity) LIKE 'fieldit%' OR LOWER(entity) = 'it_whitelabel' OR LOWER(entity) = 'it field services')
            """,
            (tid,),
        ).fetchone()
        usage_rows = conn.execute(
            f"""
            SELECT event_type, COALESCE(SUM(quantity), 0) AS total
            FROM usage_events
            WHERE tenant_id = {ph} AND billing_period = {ph}
            GROUP BY event_type
            """,
            (tid, period),
        ).fetchall()
        counts: dict[str, int] = {str(r["event_type"]): int(r["total"] or 0) for r in usage_rows}
        compiles_this_month = counts.get("typst_compile", 0) + counts.get("invoice_compile", 0)
        events_this_month = sum(counts.values())
        return {
            "active_fieldit_matters": int(matters_row["c"] or 0),
            "compiles_this_month": compiles_this_month,
            "events_this_month": events_this_month,
        }

    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _run(conn, "%s")
    with get_conn(readonly=True) as conn:
        return _run(conn, "?")


def get_monthly_usage(
    tenant_id: str,
    billing_period: str | None = None,
) -> dict[str, int]:
    tid = str(tenant_id or "default").strip() or "default"
    period = str(billing_period or "").strip() or current_billing_period()
    _ensure_initialized()

    def _run(conn: Any, ph: str) -> list[Any]:
        return conn.execute(
            f"""
            SELECT event_type, COALESCE(SUM(quantity), 0) AS total
            FROM usage_events
            WHERE tenant_id = {ph} AND billing_period = {ph}
            GROUP BY event_type
            """,
            (tid, period),
        ).fetchall()

    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            rows = _run(conn, "%s")
    else:
        with get_conn(readonly=True) as conn:
            rows = _run(conn, "?")
    counts: dict[str, int] = {str(r["event_type"]): int(r["total"] or 0) for r in rows}
    matters_used = counts.get("matter_create", 0)
    compiles_used = counts.get("typst_compile", 0) + counts.get("invoice_compile", 0)
    return {
        "matters_used": matters_used,
        "compiles_used": compiles_used,
        "total_events": sum(counts.values()),
        "by_type": counts,  # type: ignore[dict-item]
    }


def get_billing_status_snapshot(
    tenant_id: str = "default",
    billing_period: str | None = None,
) -> dict[str, Any]:
    """Read plans, tenant subscription, grouped monthly usage, and active FieldIT matter count in one transaction."""
    tid = str(tenant_id or "default").strip() or "default"
    period = str(billing_period or "").strip() or current_billing_period()
    _ensure_initialized()

    def _run(conn: Any, ph: str) -> dict[str, Any]:
        plan_rows = conn.execute(
            "SELECT * FROM plans WHERE active = 1 ORDER BY monthly_price_cents ASC, plan_code ASC"
        ).fetchall()
        plans = [_row_to_plan(r) for r in plan_rows]

        sub_row = conn.execute(
            f"SELECT * FROM subscriptions WHERE tenant_id = {ph}",
            (tid,),
        ).fetchone()
        subscription = _row_to_subscription(sub_row) if sub_row else None

        usage_rows = conn.execute(
            f"""
            SELECT event_type, COALESCE(SUM(quantity), 0) AS total
            FROM usage_events
            WHERE tenant_id = {ph} AND billing_period = {ph}
            GROUP BY event_type
            """,
            (tid, period),
        ).fetchall()
        counts: dict[str, int] = {str(r["event_type"]): int(r["total"] or 0) for r in usage_rows}
        matters_used = counts.get("matter_create", 0)
        compiles_used = counts.get("typst_compile", 0) + counts.get("invoice_compile", 0)
        total_events = sum(counts.values())

        matters_row = conn.execute(
            f"""
            SELECT COUNT(*) AS c FROM matters
            WHERE tenant_id = {ph}
              AND archived = 0
              AND (LOWER(entity) LIKE 'fieldit%' OR LOWER(entity) = 'it_whitelabel' OR LOWER(entity) = 'it field services')
            """,
            (tid,),
        ).fetchone()
        active_fieldit_matters = int(matters_row["c"] or 0)

        plan: dict[str, Any] | None = None
        if subscription is not None:
            ref_id = str(subscription.get("plan_id") or "").strip().lower()
            ref_code = str(subscription.get("plan_code") or "").strip().lower()
            refs = {ref for ref in (ref_id, ref_code) if ref}
            for candidate in plans:
                if (
                    str(candidate.get("plan_id") or "").strip().lower() in refs
                    or str(candidate.get("plan_code") or "").strip().lower() in refs
                ):
                    plan = candidate
                    break
            if plan is None and refs:
                ref_a = ref_id or ref_code
                ref_b = ref_code or ref_id
                fallback_row = conn.execute(
                    f"""
                    SELECT * FROM plans
                    WHERE LOWER(plan_code) = {ph}
                       OR LOWER(plan_id) = {ph}
                       OR LOWER(plan_code) = {ph}
                       OR LOWER(plan_id) = {ph}
                    LIMIT 1
                    """,
                    (ref_a, ref_a, ref_b, ref_b),
                ).fetchone()
                if fallback_row is not None:
                    plan = _row_to_plan(fallback_row)

        return {
            "tenant_id": tid,
            "billing_period": period,
            "plans": plans,
            "subscription": subscription,
            "plan": plan,
            "monthly_usage": {
                "matters_used": matters_used,
                "compiles_used": compiles_used,
                "total_events": total_events,
                "by_type": counts,
            },
            "usage_summary": {
                "active_fieldit_matters": active_fieldit_matters,
                "compiles_this_month": compiles_used,
                "events_this_month": total_events,
            },
        }

    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _run(conn, "%s")
    with get_conn(readonly=True) as conn:
        return _run(conn, "?")


def record_stripe_webhook_event(
    event_id: str,
    event_type: str,
    tenant_id: str,
    payload_sha256: str,
) -> dict[str, Any]:
    eid = str(event_id or "").strip()
    if not eid:
        raise ValueError("event_id is required")
    tid = str(tenant_id or "").strip() or DEFAULT_TENANT_ID
    _ensure_initialized()
    now = utc_now()

    def _run(conn: Any, ph: str) -> dict[str, Any]:
        p5 = ", ".join([ph] * 5)
        cur = conn.execute(
            f"""
            INSERT INTO stripe_webhook_events (event_id, event_type, tenant_id, payload_sha256, received_at)
            VALUES ({p5})
            ON CONFLICT(event_id) DO NOTHING
            """,
            (eid, str(event_type or ""), tid, str(payload_sha256 or ""), now),
        )
        if cur.rowcount == 0:
            existing = conn.execute(
                f"SELECT received_at FROM stripe_webhook_events WHERE event_id = {ph}",
                (eid,),
            ).fetchone()
            return {
                "accepted": False,
                "event_id": eid,
                "first_seen_at": existing["received_at"] if existing else now,
            }
        return {
            "accepted": True,
            "event_id": eid,
            "received_at": now,
        }

    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _run(conn, "%s")
    with get_write_conn() as conn:
        return _run(conn, "?")


def _parse_site_config_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError) as exc:
        print(f"[db] Failed to parse tenant site_config_json: {exc}", file=sys.stderr, flush=True)
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _row_to_tenant_brand(row: Any) -> dict[str, Any]:
    keys = set(row.keys()) if hasattr(row, "keys") else set()
    tenant_id = row["tenant_id"] if ("tenant_id" in keys and row["tenant_id"]) else row["subdomain_slug"]
    studio_kit_json = row["studio_kit_json"] if "studio_kit_json" in keys else ""
    raw_site_enabled = row["site_enabled"] if "site_enabled" in keys else 0
    raw_site_cfg = row["site_config_json"] if "site_config_json" in keys else "{}"
    return {
        "subdomain_slug": row["subdomain_slug"],
        "tenant_id": tenant_id,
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
        "website_enabled": bool(row["website_enabled"]) if "website_enabled" in keys else False,
        "site_title": str(row["site_title"] or "") if "site_title" in keys else "",
        "site_description": str(row["site_description"] or "") if "site_description" in keys else "",
        "base_url": str(row["base_url"] or "") if "base_url" in keys else "",
        "index_body": str(row["index_body"] or "") if "index_body" in keys else "",
        "studio_kit_json": studio_kit_json,
        "site_enabled": bool(raw_site_enabled),
        "site_config": _parse_site_config_json(raw_site_cfg),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


FIELDIT_TENANT_ID_PREFIX = "tenant-fieldit-"


def _extract_canonical_fieldit_slug(tenant_id: str | None) -> str | None:
    """Return the validated bare subdomain slug for a canonical tenant-fieldit-<slug> ID, or None."""
    raw = str(tenant_id or "").strip().lower()
    if not raw.startswith(FIELDIT_TENANT_ID_PREFIX):
        return None
    bare = raw[len(FIELDIT_TENANT_ID_PREFIX) :]
    if not bare:
        return None
    try:
        return validate_tenant_slug(bare)
    except ValueError:
        return None


def _candidate_tenant_brand_pg_scopes(
    identifier: str,
    *,
    explicit_tenant_id: str | None = None,
) -> list[str]:
    """Return ordered, deduplicated PostgreSQL RLS tenant_id scopes for tenant_brands operations.

    When ``explicit_tenant_id`` is provided, it is probed first. For canonical
    ``tenant-fieldit-<slug>`` IDs or bare subdomain slugs (not starting with ``tenant-``),
    probes ``tenant-fieldit-<slug>`` before falling back to ``<slug>``.
    """
    raw_scopes: list[str] = []
    if explicit_tenant_id is not None:
        raw_scopes.append(explicit_tenant_id)
    canonical_slug = _extract_canonical_fieldit_slug(identifier)
    if canonical_slug is not None:
        raw_scopes.extend([identifier, canonical_slug])
    else:
        try:
            bare_slug = validate_tenant_slug(identifier)
        except ValueError:
            bare_slug = None
        if bare_slug is not None and not identifier.startswith("tenant-"):
            raw_scopes.append(f"{FIELDIT_TENANT_ID_PREFIX}{bare_slug}")
        raw_scopes.append(identifier)
    scopes: list[str] = []
    seen: set[str] = set()
    for scope_tid in raw_scopes:
        if scope_tid not in seen:
            seen.add(scope_tid)
            scopes.append(scope_tid)
    return scopes


def upsert_tenant_brand(
    subdomain_slug: str | None,
    brand_config: dict[str, Any],
    logo_mime: str | None = None,
    studio_kit_json: str | dict[str, Any] | None = None,
    *,
    tenant_id: str | None = None,
    site_enabled: bool | None = None,
    site_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Insert or update a schema-valid white-label tenant brand row."""
    slug = validate_tenant_id(subdomain_slug)
    explicit_tid = validate_tenant_id(tenant_id) if tenant_id is not None else None
    if not isinstance(brand_config, dict):
        raise ValueError("brand_config must be a dict")
    _ensure_initialized()
    now = utc_now()
    entity = str(brand_config.get("entity") or "it_whitelabel").strip()
    if entity != "it_whitelabel":
        raise ValueError(f"Tenant brand entity must be 'it_whitelabel', got {entity!r}")
    serialized_kit: str | None = None
    if studio_kit_json is not None:
        serialized_kit = (
            json.dumps(studio_kit_json)
            if isinstance(studio_kit_json, dict)
            else str(studio_kit_json)
        )

    def _run(conn: Any, ph: str) -> dict[str, Any]:
        if ph == "?":
            conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            f"""
            SELECT tenant_id, logo_mime, studio_kit_json, website_enabled, site_title, site_description, base_url, index_body, site_enabled, site_config_json
            FROM tenant_brands WHERE subdomain_slug = {ph}
            """,
            (slug,),
        ).fetchone()
        if explicit_tid is not None:
            eff_tenant_id = explicit_tid
        elif existing is not None and str(existing["tenant_id"] or "").strip():
            eff_tenant_id = str(existing["tenant_id"]).strip()
        else:
            eff_tenant_id = slug
        eff_mime = (
            str(logo_mime)
            if logo_mime is not None
            else (str(existing["logo_mime"]) if existing and brand_config.get("logo_path") else "")
        )
        if "website_enabled" in brand_config:
            eff_website_enabled = 1 if bool(brand_config["website_enabled"]) else 0
        else:
            eff_website_enabled = int(existing["website_enabled"]) if existing else 0
        if "site_title" in brand_config:
            eff_site_title = str(brand_config.get("site_title") or "")
        else:
            eff_site_title = str(existing["site_title"] or "") if existing else ""
        if "site_description" in brand_config:
            eff_site_description = str(brand_config.get("site_description") or "")
        else:
            eff_site_description = str(existing["site_description"] or "") if existing else ""
        if "base_url" in brand_config:
            eff_base_url = str(brand_config.get("base_url") or "")
        else:
            eff_base_url = str(existing["base_url"] or "") if existing else ""
        if "index_body" in brand_config:
            eff_index_body = str(brand_config.get("index_body") or "")
        else:
            eff_index_body = str(existing["index_body"] or "") if existing else ""
        eff_kit = (
            serialized_kit
            if serialized_kit is not None
            else (str(existing["studio_kit_json"]) if existing else "")
        )
        if site_enabled is not None:
            eff_site_enabled = 1 if site_enabled else 0
        elif "site_enabled" in brand_config:
            eff_site_enabled = 1 if brand_config["site_enabled"] else 0
        elif "website_enabled" in brand_config:
            eff_site_enabled = eff_website_enabled
        elif existing is not None:
            eff_site_enabled = int(existing["site_enabled"] or 0)
        else:
            eff_site_enabled = 0

        if site_config is not None:
            eff_site_cfg_json = json.dumps(site_config, sort_keys=True)
        elif isinstance(brand_config.get("site_config"), dict):
            eff_site_cfg_json = json.dumps(brand_config["site_config"], sort_keys=True)
        elif existing is not None:
            eff_site_cfg_json = str(existing["site_config_json"] or "{}")
        else:
            eff_site_cfg_json = "{}"

        placeholders = ", ".join([ph] * 30)
        conn.execute(
            f"""
            INSERT INTO tenant_brands (
                subdomain_slug, tenant_id, entity, display_name, tagline, issuer_line, logo_path, logo_mime,
                primary_color, background_color, accent_color, panel_color,
                masthead_text_color, rule_color, muted_color, text_color,
                font_heading, font_body, font_mono, font_caption,
                website_enabled, site_title, site_description, base_url, index_body,
                studio_kit_json, site_enabled, site_config_json,
                created_at, updated_at
            ) VALUES ({placeholders})
            ON CONFLICT(subdomain_slug) DO UPDATE SET
                tenant_id = excluded.tenant_id,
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
                website_enabled = excluded.website_enabled,
                site_title = excluded.site_title,
                site_description = excluded.site_description,
                base_url = excluded.base_url,
                index_body = excluded.index_body,
                studio_kit_json = excluded.studio_kit_json,
                site_enabled = excluded.site_enabled,
                site_config_json = excluded.site_config_json,
                updated_at = excluded.updated_at
            """,
            (
                slug,
                eff_tenant_id,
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
                eff_website_enabled,
                eff_site_title,
                eff_site_description,
                eff_base_url,
                eff_index_body,
                eff_kit,
                eff_site_enabled,
                eff_site_cfg_json,
                now,
                now,
            ),
        )
        row = conn.execute(
            f"SELECT * FROM tenant_brands WHERE subdomain_slug = {ph}",
            (slug,),
        ).fetchone()
        return _row_to_tenant_brand(row)

    if is_postgres_enabled():
        pg_tid: str | None = explicit_tid
        if pg_tid is None:
            for scope_tid in _candidate_tenant_brand_pg_scopes(slug):
                with pg_transaction(scope_tid) as conn:
                    existing_row = conn.execute(
                        "SELECT tenant_id FROM tenant_brands WHERE subdomain_slug = %s",
                        (slug,),
                    ).fetchone()
                    if existing_row is not None:
                        pg_tid = str(existing_row["tenant_id"] or "").strip() or scope_tid
                        break
        if pg_tid is None:
            pg_tid = slug
        with pg_transaction(pg_tid) as conn:
            return _run(conn, "%s")
    with get_conn() as conn:
        return _run(conn, "?")


def update_tenant_site_settings(
    subdomain_slug: str | None,
    *,
    site_enabled: bool | None = None,
    site_config: dict[str, Any] | None = None,
    studio_kit_json: str | dict[str, Any] | None = None,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Update site_enabled, site_config_json, and optionally studio_kit_json for an existing tenant_brands row."""
    slug = validate_tenant_id(subdomain_slug)
    explicit_tid = validate_tenant_id(tenant_id) if tenant_id is not None else None
    canonical_slug = _extract_canonical_fieldit_slug(slug)
    _ensure_initialized()
    now = utc_now()
    serialized_kit: str | None = None
    if studio_kit_json is not None:
        serialized_kit = (
            json.dumps(studio_kit_json)
            if isinstance(studio_kit_json, dict)
            else str(studio_kit_json)
        )

    def _run(conn: Any, ph: str) -> dict[str, Any] | None:
        if ph == "?":
            conn.execute("BEGIN IMMEDIATE")
        if canonical_slug is not None:
            existing = conn.execute(
                f"""
                SELECT subdomain_slug, site_enabled, site_config_json, studio_kit_json
                FROM tenant_brands
                WHERE tenant_id = {ph} OR subdomain_slug = {ph} OR subdomain_slug = {ph}
                ORDER BY CASE
                    WHEN tenant_id = {ph} THEN 0
                    WHEN subdomain_slug = {ph} THEN 1
                    ELSE 2
                END
                LIMIT 1
                """,
                (slug, slug, canonical_slug, slug, slug),
            ).fetchone()
        else:
            existing = conn.execute(
                f"SELECT subdomain_slug, site_enabled, site_config_json, studio_kit_json FROM tenant_brands WHERE subdomain_slug = {ph}",
                (slug,),
            ).fetchone()
        if existing is None:
            return None
        target_slug = str(existing["subdomain_slug"])
        eff_enabled = (1 if site_enabled else 0) if site_enabled is not None else int(existing["site_enabled"] or 0)
        eff_cfg = (
            json.dumps(site_config, sort_keys=True)
            if site_config is not None
            else str(existing["site_config_json"] or "{}")
        )
        eff_kit = serialized_kit if serialized_kit is not None else str(existing["studio_kit_json"] or "")
        conn.execute(
            f"UPDATE tenant_brands SET site_enabled = {ph}, site_config_json = {ph}, studio_kit_json = {ph}, updated_at = {ph} WHERE subdomain_slug = {ph}",
            (eff_enabled, eff_cfg, eff_kit, now, target_slug),
        )
        row = conn.execute(
            f"SELECT * FROM tenant_brands WHERE subdomain_slug = {ph}",
            (target_slug,),
        ).fetchone()
        return _row_to_tenant_brand(row)

    if is_postgres_enabled():
        for scope_tid in _candidate_tenant_brand_pg_scopes(slug, explicit_tenant_id=explicit_tid):
            with pg_transaction(scope_tid) as conn:
                updated = _run(conn, "%s")
                if updated is not None:
                    return updated
        raise LookupError(f"Tenant brand not found: {slug!r}")
    with get_conn() as conn:
        updated = _run(conn, "?")
        if updated is not None:
            return updated
    raise LookupError(f"Tenant brand not found: {slug!r}")


def update_tenant_brand_logo(
    tenant_id: str | None,
    logo_path: str,
    logo_mime: str,
    fallback_config: dict[str, str] | None = None,
    studio_kit_json: str | dict[str, Any] | None = None,
    *,
    owner_tenant_id: str | None = None,
) -> dict[str, Any]:
    """Attach an uploaded logo reference to a tenant_brands row, seeding defaults if needed."""
    tid = validate_tenant_id(tenant_id)
    explicit_tid = validate_tenant_id(owner_tenant_id) if owner_tenant_id is not None else None
    canonical_slug = _extract_canonical_fieldit_slug(tid)
    _ensure_initialized()
    now = utc_now()
    serialized_kit: str | None = None
    if studio_kit_json is not None:
        serialized_kit = (
            json.dumps(studio_kit_json)
            if isinstance(studio_kit_json, dict)
            else str(studio_kit_json)
        )

    def _update(conn: Any, ph: str) -> dict[str, Any] | None:
        if ph == "?":
            conn.execute("BEGIN IMMEDIATE")
        if canonical_slug is not None:
            existing = conn.execute(
                f"""
                SELECT * FROM tenant_brands
                WHERE tenant_id = {ph} OR subdomain_slug = {ph} OR subdomain_slug = {ph}
                ORDER BY CASE
                    WHEN tenant_id = {ph} THEN 0
                    WHEN subdomain_slug = {ph} THEN 1
                    ELSE 2
                END
                LIMIT 1
                """,
                (tid, tid, canonical_slug, tid, tid),
            ).fetchone()
        else:
            existing = conn.execute(
                f"SELECT * FROM tenant_brands WHERE subdomain_slug = {ph}", (tid,)
            ).fetchone()
        if existing:
            target_slug = str(existing["subdomain_slug"])
            if serialized_kit is not None:
                conn.execute(
                    f"UPDATE tenant_brands SET logo_path = {ph}, logo_mime = {ph}, studio_kit_json = {ph}, updated_at = {ph} WHERE subdomain_slug = {ph}",
                    (logo_path, logo_mime, serialized_kit, now, target_slug),
                )
            else:
                conn.execute(
                    f"UPDATE tenant_brands SET logo_path = {ph}, logo_mime = {ph}, updated_at = {ph} WHERE subdomain_slug = {ph}",
                    (logo_path, logo_mime, now, target_slug),
                )
            row = conn.execute(
                f"SELECT * FROM tenant_brands WHERE subdomain_slug = {ph}", (target_slug,)
            ).fetchone()
            return _row_to_tenant_brand(row)
        return None

    if is_postgres_enabled():
        updated = None
        for scope_tid in _candidate_tenant_brand_pg_scopes(tid, explicit_tenant_id=explicit_tid):
            with pg_transaction(scope_tid) as conn:
                updated = _update(conn, "%s")
                if updated is not None:
                    break
    else:
        with get_conn() as conn:
            updated = _update(conn, "?")
    if updated is not None:
        return updated
    if fallback_config is None:
        raise LookupError(f"tenant_brand_not_found: {tid}")
    seeded = dict(fallback_config)
    seeded["logo_path"] = logo_path
    seed_slug = canonical_slug if canonical_slug is not None else tid
    seed_tid = explicit_tid if explicit_tid is not None else (tid if canonical_slug is not None else None)
    return upsert_tenant_brand(
        seed_slug,
        seeded,
        logo_mime=logo_mime,
        studio_kit_json=serialized_kit,
        tenant_id=seed_tid,
    )


def get_tenant_brand(subdomain_slug: str | None = None) -> dict[str, Any] | None:
    """Look up a tenant_brands row by subdomain_slug, tenant_id, or canonical FieldIT slug."""
    try:
        identifier = validate_tenant_id(subdomain_slug)
    except ValueError:
        return None
    canonical_slug = _extract_canonical_fieldit_slug(identifier)
    if is_postgres_enabled():
        _ensure_initialized()
        for scope_tid in _candidate_tenant_brand_pg_scopes(identifier):
            with pg_transaction(scope_tid) as conn:
                if canonical_slug is not None:
                    row = conn.execute(
                        """
                        SELECT * FROM tenant_brands
                        WHERE tenant_id = %s OR subdomain_slug = %s OR subdomain_slug = %s
                        ORDER BY CASE
                            WHEN tenant_id = %s THEN 0
                            WHEN subdomain_slug = %s THEN 1
                            ELSE 2
                        END
                        LIMIT 1
                        """,
                        (identifier, identifier, canonical_slug, identifier, identifier),
                    ).fetchone()
                else:
                    row = conn.execute(
                        """
                        SELECT * FROM tenant_brands
                        WHERE subdomain_slug = %s OR tenant_id = %s
                        ORDER BY CASE WHEN subdomain_slug = %s THEN 0 ELSE 1 END
                        LIMIT 1
                        """,
                        (identifier, identifier, identifier),
                    ).fetchone()
                if row:
                    return _row_to_tenant_brand(row)
        return None
    with _get_existing_readonly_conn() as (conn, _file_key):
        if conn is None:
            return None
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'tenant_brands'"
        ).fetchone()
        if not has_tbl:
            return None
        if canonical_slug is not None:
            row = conn.execute(
                """
                SELECT * FROM tenant_brands
                WHERE tenant_id = ? OR subdomain_slug = ? OR subdomain_slug = ?
                ORDER BY CASE
                    WHEN tenant_id = ? THEN 0
                    WHEN subdomain_slug = ? THEN 1
                    ELSE 2
                END
                LIMIT 1
                """,
                (identifier, identifier, canonical_slug, identifier, identifier),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT * FROM tenant_brands
                WHERE subdomain_slug = ? OR tenant_id = ?
                ORDER BY CASE WHEN subdomain_slug = ? THEN 0 ELSE 1 END
                LIMIT 1
                """,
                (identifier, identifier, identifier),
            ).fetchone()
        return _row_to_tenant_brand(row) if row else None


def list_tenant_brands(tenant_id: str | None = None) -> list[dict[str, Any]]:
    """Return configured tenant_brands rows ordered by subdomain_slug (optionally scoped to tenant_id)."""
    _ensure_initialized()
    scoped_tid = validate_tenant_id(tenant_id) if tenant_id is not None else None
    if is_postgres_enabled():
        if scoped_tid is not None:
            canonical_slug = _extract_canonical_fieldit_slug(scoped_tid)
            by_slug: dict[str, dict[str, Any]] = {}
            for scope_tid in _candidate_tenant_brand_pg_scopes(scoped_tid):
                with pg_transaction(scope_tid) as conn:
                    if canonical_slug is not None:
                        rows = conn.execute(
                            "SELECT * FROM tenant_brands WHERE tenant_id = %s OR subdomain_slug = %s OR subdomain_slug = %s ORDER BY subdomain_slug ASC",
                            (scoped_tid, scoped_tid, canonical_slug),
                        ).fetchall()
                    else:
                        rows = conn.execute(
                            "SELECT * FROM tenant_brands WHERE tenant_id = %s OR subdomain_slug = %s ORDER BY subdomain_slug ASC",
                            (scoped_tid, scoped_tid),
                        ).fetchall()
                    for r in rows:
                        brand = _row_to_tenant_brand(r)
                        by_slug.setdefault(brand["subdomain_slug"], brand)
            return [by_slug[k] for k in sorted(by_slug)]
        with pg_transaction(DEFAULT_TENANT_ID) as conn:
            rows = conn.execute(
                "SELECT * FROM list_tenant_brands_admin()"
            ).fetchall()
            return [_row_to_tenant_brand(r) for r in rows]
    with get_conn(readonly=True) as conn:
        if scoped_tid is not None:
            canonical_slug = _extract_canonical_fieldit_slug(scoped_tid)
            if canonical_slug is not None:
                rows = conn.execute(
                    "SELECT * FROM tenant_brands WHERE tenant_id = ? OR subdomain_slug = ? OR subdomain_slug = ? ORDER BY subdomain_slug ASC",
                    (scoped_tid, scoped_tid, canonical_slug),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM tenant_brands WHERE tenant_id = ? OR subdomain_slug = ? ORDER BY subdomain_slug ASC",
                    (scoped_tid, scoped_tid),
                ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM tenant_brands ORDER BY subdomain_slug ASC"
            ).fetchall()
        return [_row_to_tenant_brand(r) for r in rows]


def delete_tenant_brand(subdomain_slug: str | None = None) -> bool:
    """Delete a tenant_brands row by subdomain_slug/tenant_id; return True if a row was removed."""
    slug = validate_tenant_id(subdomain_slug)
    canonical_slug = _extract_canonical_fieldit_slug(slug)
    _ensure_initialized()
    if is_postgres_enabled():
        for scope_tid in _candidate_tenant_brand_pg_scopes(slug):
            with pg_transaction(scope_tid) as conn:
                if canonical_slug is not None:
                    cur = conn.execute(
                        "DELETE FROM tenant_brands WHERE tenant_id = %s OR subdomain_slug = %s OR subdomain_slug = %s",
                        (slug, slug, canonical_slug),
                    )
                else:
                    cur = conn.execute(
                        "DELETE FROM tenant_brands WHERE subdomain_slug = %s OR tenant_id = %s",
                        (slug, slug),
                    )
                if cur.rowcount > 0:
                    return True
        return False
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if canonical_slug is not None:
            cur = conn.execute(
                "DELETE FROM tenant_brands WHERE tenant_id = ? OR subdomain_slug = ? OR subdomain_slug = ?",
                (slug, slug, canonical_slug),
            )
        else:
            cur = conn.execute(
                "DELETE FROM tenant_brands WHERE subdomain_slug = ? OR tenant_id = ?",
                (slug, slug),
            )
        return cur.rowcount > 0


_SHARED_TEMPLATE_DEFAULTS_KEY = "__shared__"


def _row_to_tenant_template_defaults(row: Any) -> dict[str, Any]:
    raw_enabled = row["enabled_templates_json"] if row["enabled_templates_json"] else "[]"
    raw_defaults = row["shared_defaults_json"] if row["shared_defaults_json"] else "{}"
    try:
        enabled_list = json.loads(raw_enabled) if isinstance(raw_enabled, str) else list(raw_enabled)
    except (ValueError, TypeError) as exc:
        print(f"[flightdeck-db] malformed enabled_templates_json: {exc}", file=sys.stderr, flush=True)
        enabled_list = []
    if not isinstance(enabled_list, list):
        enabled_list = []
    try:
        defaults_obj = json.loads(raw_defaults) if isinstance(raw_defaults, str) else dict(raw_defaults)
    except (ValueError, TypeError) as exc:
        print(f"[flightdeck-db] malformed shared_defaults_json: {exc}", file=sys.stderr, flush=True)
        defaults_obj = {}
    if not isinstance(defaults_obj, dict):
        defaults_obj = {}
    return {
        "tenant_id": row["tenant_id"],
        "enabled_templates": [str(x) for x in enabled_list if isinstance(x, str)],
        "shared_defaults": {str(k): v for k, v in defaults_obj.items()},
        "enabled_templates_json": raw_enabled if isinstance(raw_enabled, str) else json.dumps(enabled_list),
        "shared_defaults_json": raw_defaults if isinstance(raw_defaults, str) else json.dumps(defaults_obj, sort_keys=True),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def upsert_tenant_template_defaults(
    tenant_id: str | None,
    enabled_templates: list[str],
    shared_defaults: dict[str, Any],
) -> dict[str, Any]:
    """Insert or update a tenant-scoped Typst shared template defaults row."""
    tid = validate_tenant_id(tenant_id)
    if not isinstance(enabled_templates, list):
        raise ValueError("enabled_templates must be a list")
    if not isinstance(shared_defaults, dict):
        raise ValueError("shared_defaults must be a dict")
    _ensure_initialized()
    now = utc_now()
    enabled_json = json.dumps([str(x) for x in enabled_templates], ensure_ascii=False)
    defaults_json = json.dumps(shared_defaults, ensure_ascii=False, sort_keys=True)

    def _run(conn: Any, ph: str) -> dict[str, Any]:
        if ph == "?":
            conn.execute("BEGIN IMMEDIATE")
        placeholders = ", ".join([ph] * 8)
        conn.execute(
            f"""
            INSERT INTO tenant_template_defaults (
                tenant_id, template_name, enabled, defaults_json,
                enabled_templates_json, shared_defaults_json, created_at, updated_at
            ) VALUES ({placeholders})
            ON CONFLICT(tenant_id, template_name) DO UPDATE SET
                enabled_templates_json = excluded.enabled_templates_json,
                shared_defaults_json = excluded.shared_defaults_json,
                updated_at = excluded.updated_at
            """,
            (tid, _SHARED_TEMPLATE_DEFAULTS_KEY, 1, "{}", enabled_json, defaults_json, now, now),
        )
        row = conn.execute(
            f"SELECT * FROM tenant_template_defaults WHERE tenant_id = {ph} AND template_name = {ph}",
            (tid, _SHARED_TEMPLATE_DEFAULTS_KEY),
        ).fetchone()
        return _row_to_tenant_template_defaults(row)

    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            return _run(conn, "%s")
    with get_conn() as conn:
        return _run(conn, "?")


def get_tenant_template_defaults(tenant_id: str | None = None) -> dict[str, Any] | None:
    """Look up a tenant_template_defaults shared row without creating DB_PATH if absent."""
    try:
        tid = validate_tenant_id(tenant_id)
    except ValueError:
        return None
    if is_postgres_enabled():
        _ensure_initialized()
        with pg_transaction(tid) as conn:
            row = conn.execute(
                "SELECT * FROM tenant_template_defaults WHERE tenant_id = %s AND template_name = %s",
                (tid, _SHARED_TEMPLATE_DEFAULTS_KEY),
            ).fetchone()
            return _row_to_tenant_template_defaults(row) if row else None
    with _get_existing_readonly_conn() as (conn, _file_key):
        if conn is None:
            return None
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'tenant_template_defaults'"
        ).fetchone()
        if not has_tbl:
            return None
        row = conn.execute(
            "SELECT * FROM tenant_template_defaults WHERE tenant_id = ? AND template_name = ?",
            (tid, _SHARED_TEMPLATE_DEFAULTS_KEY),
        ).fetchone()
        return _row_to_tenant_template_defaults(row) if row else None


def _row_to_template_default(row: Any) -> dict[str, Any]:
    raw_json = str(row["defaults_json"] or "{}")
    try:
        parsed = json.loads(raw_json)
        defaults = parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError as exc:
        print(
            f"[flightdeck-db] invalid defaults_json for {row['tenant_id']}/{row['template_name']}: {exc}",
            file=sys.stderr,
            flush=True,
        )
        defaults = {}
    return {
        "tenant_id": str(row["tenant_id"]),
        "template_name": str(row["template_name"]),
        "enabled": bool(int(row["enabled"])),
        "defaults": defaults,
        "updated_at": str(row["updated_at"] or ""),
    }


def list_tenant_template_defaults(tenant_id: str) -> list[dict[str, Any]]:
    """List all saved per-template default overrides for a tenant."""
    tid = validate_tenant_id(tenant_id)
    _ensure_initialized()
    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            rows = conn.execute(
                "SELECT tenant_id, template_name, enabled, defaults_json, updated_at "
                "FROM tenant_template_defaults WHERE tenant_id = %s AND template_name != %s ORDER BY template_name ASC",
                (tid, _SHARED_TEMPLATE_DEFAULTS_KEY),
            ).fetchall()
            return [_row_to_template_default(r) for r in rows]
    with get_conn(readonly=True) as conn:
        rows = conn.execute(
            "SELECT tenant_id, template_name, enabled, defaults_json, updated_at "
            "FROM tenant_template_defaults WHERE tenant_id = ? AND template_name != ? ORDER BY template_name ASC",
            (tid, _SHARED_TEMPLATE_DEFAULTS_KEY),
        ).fetchall()
        return [_row_to_template_default(r) for r in rows]


def get_tenant_template_default(tenant_id: str, template_name: str) -> dict[str, Any] | None:
    """Fetch a single tenant's saved defaults for template_name, or None if not set."""
    tid = validate_tenant_id(tenant_id)
    tname = str(template_name or "").strip().lower()
    if not tname:
        raise ValueError("template_name is required")
    _ensure_initialized()
    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            row = conn.execute(
                "SELECT tenant_id, template_name, enabled, defaults_json, updated_at "
                "FROM tenant_template_defaults WHERE tenant_id = %s AND template_name = %s",
                (tid, tname),
            ).fetchone()
            return _row_to_template_default(row) if row else None
    with get_conn(readonly=True) as conn:
        row = conn.execute(
            "SELECT tenant_id, template_name, enabled, defaults_json, updated_at "
            "FROM tenant_template_defaults WHERE tenant_id = ? AND template_name = ?",
            (tid, tname),
        ).fetchone()
        return _row_to_template_default(row) if row else None


def upsert_tenant_template_default(
    tenant_id: str,
    template_name: str,
    defaults: dict[str, Any],
    *,
    enabled: bool = True,
) -> dict[str, Any]:
    """Insert or update a tenant's per-template defaults and enablement flag."""
    tid = validate_tenant_id(tenant_id)
    tname = str(template_name or "").strip().lower()
    if not tname:
        raise ValueError("template_name is required")
    if not isinstance(defaults, dict):
        raise ValueError("defaults must be a JSON object")
    defaults_str = json.dumps(defaults, ensure_ascii=False, sort_keys=True)
    enabled_int = 1 if enabled else 0
    now = utc_now()
    _ensure_initialized()
    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            conn.execute(
                """
                INSERT INTO tenant_template_defaults (tenant_id, template_name, enabled, defaults_json, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, template_name) DO UPDATE SET
                    enabled = EXCLUDED.enabled,
                    defaults_json = EXCLUDED.defaults_json,
                    updated_at = EXCLUDED.updated_at
                """,
                (tid, tname, enabled_int, defaults_str, now, now),
            )
        return {
            "tenant_id": tid,
            "template_name": tname,
            "enabled": bool(enabled_int),
            "defaults": defaults,
            "updated_at": now,
        }
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            INSERT INTO tenant_template_defaults (tenant_id, template_name, enabled, defaults_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(tenant_id, template_name) DO UPDATE SET
                enabled = excluded.enabled,
                defaults_json = excluded.defaults_json,
                updated_at = excluded.updated_at
            """,
            (tid, tname, enabled_int, defaults_str, now, now),
        )
    return {
        "tenant_id": tid,
        "template_name": tname,
        "enabled": bool(enabled_int),
        "defaults": defaults,
        "updated_at": now,
    }


def delete_tenant_template_default(tenant_id: str, template_name: str) -> bool:
    """Delete a tenant's saved defaults for template_name."""
    tid = validate_tenant_id(tenant_id)
    tname = str(template_name or "").strip().lower()
    if not tname:
        raise ValueError("template_name is required")
    _ensure_initialized()
    if is_postgres_enabled():
        with pg_transaction(tid) as conn:
            cur = conn.execute(
                "DELETE FROM tenant_template_defaults WHERE tenant_id = %s AND template_name = %s",
                (tid, tname),
            )
            return cur.rowcount > 0
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "DELETE FROM tenant_template_defaults WHERE tenant_id = ? AND template_name = ?",
            (tid, tname),
        )
        return cur.rowcount > 0
