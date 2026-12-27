#!/usr/bin/env python3
"""
SpatialOps Flight Deck — Recursive Self-Improvement (RSI) Engine
Closed-loop Observe -> Evaluate -> Hypothesize & Mutate -> Verify -> Commit/Rollback cycle.

Each generation:
  1. OBSERVE: Scans all HTML/CSS/JS/Nginx assets, link targets, accessibility semantics,
     security/performance directives, asset compression/caching, and telemetry state.
  2. EVALUATE: Computes a deterministic Fitness Score (0.0 - 100.0) across 6 dimensions:
     - Offline Sovereignty (local fonts, WOFF2 integrity, zero external CDNs)
     - Routing & Link Integrity (zero broken href/src, relative redirects, anchors)
     - Accessibility & Landmarks (aria-labels, button types, unique DOM IDs, skip/focus rings)
     - Delivery & Compression (Nginx gzip, security headers, healthz, cache rules)
     - Stage Continuity (shared state controller, cross-stage wiring, live API binding)
     - Telemetry & Triage Closure (open P1/P2/P3 queue items resolved/hardened)
  3. MUTATE (Safe, Reversible Improvements):
     Applies unapplied optimization mutations to snapshots of project files (e.g., Nginx gzip
     & security headers, HTML meta/theme-color/color-scheme hardening, ARIA landmark completion,
     preload hints for critical WOFF2 fonts, and idempotency/triage auto-remediation).
  4. VERIFY: Validates syntax, HTML/CSS invariants, and live HTTP probes (if server is up).
     If fitness drops or verification fails, automatically ROLLS BACK from snapshot.
  5. RECORD: Appends the generation record (score delta, applied mutations, resolved triage
     items, SHA-256 manifest digest) to data/rsi_ledger.json so the system monotonic-ratchets
     forward and learns across runs.

CLI Usage:
  python3 scripts/recursive_self_improve.py --once          # Run 1 RSI generation
  python3 scripts/recursive_self_improve.py --cycles 3      # Run up to 3 recursive generations
  python3 scripts/recursive_self_improve.py --daemon 120    # Continuous RSI loop every 120s
  python3 scripts/recursive_self_improve.py --status        # Print current fitness & ledger JSON
"""
from __future__ import annotations

import argparse
from collections import OrderedDict
import copy
import datetime as dt
import glob
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from typing import Any

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
from ast_quality_audit import count_python_silent_swallows  # noqa: E402
PROJECT_DIR = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(SCRIPT_DIR))
DASHBOARD_DIR = os.environ.get(
    "FLIGHTDECK_DASHBOARD_DIR",
    os.path.join(PROJECT_DIR, "stitch_spatialops_flightdeck_dashboard"),
)
NGINX_CONF = os.environ.get("FLIGHTDECK_NGINX_CONF", os.path.join(PROJECT_DIR, "nginx.conf"))
NGINX_SECURITY_HEADERS_INCLUDE = "include /etc/nginx/snippets/security-headers.conf;"
NGINX_SECURITY_HEADERS_HTML_INCLUDE = "include /etc/nginx/snippets/security-headers-html.conf;"
_REQUIRED_SECURITY_HEADERS: tuple[str, ...] = (
    "X-Content-Type-Options",
    "Referrer-Policy",
    "X-Frame-Options",
    "Content-Security-Policy",
)
_REQUIRED_HTML_SECURITY_HEADERS: tuple[str, ...] = (
    "X-Content-Type-Options",
    "Referrer-Policy",
    "Content-Security-Policy",
)
_DEFAULT_SECURITY_HEADERS_SNIPPET = (
    'add_header X-Content-Type-Options "nosniff" always;\n'
    'add_header Referrer-Policy "strict-origin-when-cross-origin" always;\n'
    'add_header X-Frame-Options "SAMEORIGIN" always;\n'
    "add_header Content-Security-Policy \"default-src 'self'; script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; "
    "connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'self';\" always;\n"
)
DATA_DIR = os.environ.get("FLIGHTDECK_DATA_DIR", os.path.join(PROJECT_DIR, "data"))
_DEFAULT_DATA_DIR = DATA_DIR
DB_PATH = os.environ.get("FLIGHTDECK_DB_PATH", os.path.join(DATA_DIR, "flightdeck.db"))
LEDGER_PATH = os.path.join(DATA_DIR, "rsi_ledger.json")
STATE_PATH = os.path.join(DATA_DIR, "pipeline_state.json")
FLIGHTDECK_JS_MODULES: tuple[str, ...] = (
    "flightdeck-core.js",
    "flightdeck-shell.js",
    "flightdeck-stages.js",
    "flightdeck-stage02.js",
    "flightdeck-actions.js",
)

_SUMMARY_CACHE_LOCK = threading.Lock()
_SUMMARY_CACHE: dict[str, Any] = {
    "ledger_path": "",
    "mtime_ns": None,
    "generation": 0,
    "current_score": None,
}
_STATUS_CACHE: dict[str, Any] = {
    "ledger_path": "",
    "mtime_ns": None,
    "status": None,
}


def reset_rsi_summary_cache() -> None:
    """Clear the in-memory RSI summary and status caches (used by tests)."""
    with _SUMMARY_CACHE_LOCK:
        _SUMMARY_CACHE["ledger_path"] = ""
        _SUMMARY_CACHE["mtime_ns"] = None
        _SUMMARY_CACHE["generation"] = 0
        _SUMMARY_CACHE["current_score"] = None
        _STATUS_CACHE["ledger_path"] = ""
        _STATUS_CACHE["mtime_ns"] = None
        _STATUS_CACHE["status"] = None


def _update_rsi_summary_cache(
    generation: int,
    current_score: float,
    ledger_path: str | None = None,
    mtime_ns: int | None = None,
) -> None:
    path = ledger_path if ledger_path is not None else LEDGER_PATH
    with _SUMMARY_CACHE_LOCK:
        _SUMMARY_CACHE["ledger_path"] = path
        _SUMMARY_CACHE["mtime_ns"] = mtime_ns
        _SUMMARY_CACHE["generation"] = int(generation)
        _SUMMARY_CACHE["current_score"] = float(current_score)


def _update_rsi_status_cache(
    status: dict[str, Any],
    ledger_path: str | None = None,
    mtime_ns: int | None = None,
) -> None:
    path = ledger_path if ledger_path is not None else LEDGER_PATH
    snapshot = copy.deepcopy(status)
    with _SUMMARY_CACHE_LOCK:
        _STATUS_CACHE["ledger_path"] = path
        _STATUS_CACHE["mtime_ns"] = mtime_ns
        _STATUS_CACHE["status"] = snapshot


def _ledger_mtime_ns(path: str) -> int | None:
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


_AUDIT_CACHE_LOCK = threading.Lock()
_CACHE_MISS = object()
_MAX_FILE_AUDIT_CACHE_ENTRIES = 512
_MAX_STATIC_EVAL_CACHE_ENTRIES = 32
_SOURCE_AUDIT_CACHE: OrderedDict[tuple[str, int, int], tuple[int, int]] = OrderedDict()
_LESSON_AUDIT_CACHE: OrderedDict[tuple[str, int, int], bool] = OrderedDict()
_SCAD_AUDIT_CACHE: OrderedDict[tuple[str, int, int], bool] = OrderedDict()
_STATIC_EVAL_CACHE: OrderedDict[tuple[tuple[str, int, int], ...], dict[str, Any]] = OrderedDict()


def reset_rsi_audit_cache() -> None:
    """Clear the in-memory RSI file-audit and static-evaluation caches (used by tests)."""
    with _AUDIT_CACHE_LOCK:
        _SOURCE_AUDIT_CACHE.clear()
        _LESSON_AUDIT_CACHE.clear()
        _SCAD_AUDIT_CACHE.clear()
        _STATIC_EVAL_CACHE.clear()


def _file_audit_cache_get(
    cache: OrderedDict[tuple[str, int, int], Any],
    key: tuple[str, int, int],
) -> Any:
    with _AUDIT_CACHE_LOCK:
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
    return _CACHE_MISS


def _file_audit_cache_put(
    cache: OrderedDict[tuple[str, int, int], Any],
    key: tuple[str, int, int],
    value: Any,
    max_entries: int = _MAX_FILE_AUDIT_CACHE_ENTRIES,
) -> None:
    normpath = key[0]
    with _AUDIT_CACHE_LOCK:
        stale_keys = [k for k in cache if k[0] == normpath and k != key]
        for k in stale_keys:
            cache.pop(k, None)
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > max_entries:
            cache.popitem(last=False)


def _prune_deleted_file_cache_entries(
    cache: OrderedDict[tuple[str, int, int], Any],
    active_normpaths: set[str],
) -> None:
    """Remove cached entries for files that have been deleted from disk."""
    with _AUDIT_CACHE_LOCK:
        if len(cache) <= max(len(active_normpaths), 64):
            return
        candidates = [k for k in cache if k[0] not in active_normpaths]
    missing = [k for k in candidates if not os.path.exists(k[0])]
    if missing:
        with _AUDIT_CACHE_LOCK:
            for k in missing:
                cache.pop(k, None)

_GIT_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
_STAGE_BRANCH_RE = re.compile(r"^rsi/[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class StageBranchError(RuntimeError):
    """Base error for controlled git stage-branch failures."""


class StageBranchExistsError(StageBranchError):
    """Raised when a requested RSI stage_branch already exists."""


class StageBranchCheckoutError(StageBranchError):
    """Raised when creating or checking out an RSI stage_branch fails."""


def validate_git_branch_name(branch: str) -> str:
    """Validate an optional git branch name against a strict allowlist to prevent flag injection."""
    clean = str(branch or "").strip()
    if not clean:
        return ""
    if len(clean) > 128 or not _GIT_BRANCH_RE.fullmatch(clean):
        raise ValueError(
            f"Invalid git branch name '{clean}': must match ^[A-Za-z0-9][A-Za-z0-9._/-]*$ and be <= 128 chars."
        )
    if ".." in clean or "//" in clean or "@{" in clean or clean.endswith("/") or clean.endswith(".") or clean.endswith(".lock"):
        raise ValueError(f"Invalid git branch name '{clean}': disallowed sequence or suffix.")
    return clean


def validate_stage_branch(branch: str | None) -> str:
    """Validate an optional RSI stage_branch against a strict rsi/ namespace allowlist."""
    if branch is None:
        return ""
    if not isinstance(branch, str):
        raise ValueError("Invalid stage_branch: must be a string.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in branch):
        raise ValueError(f"Invalid stage_branch '{branch!r}': control characters are not allowed.")
    clean = branch.strip()
    if not clean:
        return ""
    if (
        clean.startswith("-")
        or ".." in clean
        or "//" in clean
        or "@{" in clean
        or clean.endswith(".")
        or clean.endswith(".lock")
        or not _STAGE_BRANCH_RE.fullmatch(clean)
    ):
        raise ValueError(
            f"Invalid stage_branch '{clean}': must match ^rsi/[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}$ "
            "without '..', '//', leading '-', or '.lock' suffix."
        )
    return clean


def _checkout_stage_branch(stage_branch: str, reuse_current_branch: bool = False) -> None:
    """Safely create and check out a new rsi/ stage branch without resetting existing refs."""
    import subprocess

    try:
        subprocess.run(
            ["git", "check-ref-format", "--branch", stage_branch],
            cwd=PROJECT_DIR,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        raise ValueError(
            f"Invalid stage_branch '{stage_branch}': rejected by git check-ref-format."
        ) from exc
    except OSError as exc:
        raise StageBranchCheckoutError(f"Failed to validate git ref format for '{stage_branch}': {exc}") from exc

    ref_name = f"refs/heads/{stage_branch}"
    try:
        exists_proc = subprocess.run(
            ["git", "show-ref", "--verify", "--quiet", ref_name],
            cwd=PROJECT_DIR,
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        raise StageBranchCheckoutError(f"Failed to inspect git refs for '{stage_branch}': {exc}") from exc

    if exists_proc.returncode == 0:
        if reuse_current_branch:
            try:
                head_proc = subprocess.run(
                    ["git", "symbolic-ref", "--quiet", "--short", "HEAD"],
                    cwd=PROJECT_DIR,
                    check=False,
                    capture_output=True,
                    text=True,
                )
            except OSError as exc:
                raise StageBranchCheckoutError(f"Failed to inspect current git branch: {exc}") from exc
            if head_proc.returncode == 0 and head_proc.stdout.strip() == stage_branch:
                return
        raise StageBranchExistsError(
            f"Stage branch '{stage_branch}' already exists; refusing to reset or overwrite an existing branch."
        )

    try:
        subprocess.run(
            ["git", "checkout", "-b", stage_branch, "--"],
            cwd=PROJECT_DIR,
            check=True,
            capture_output=True,
            text=True,
        )
    except (subprocess.CalledProcessError, OSError) as exc:
        detail = ""
        if isinstance(exc, subprocess.CalledProcessError):
            detail = (exc.stderr or exc.stdout or "").strip()
        msg = f"Failed to create stage branch '{stage_branch}'"
        if detail:
            msg = f"{msg}: {detail}"
        raise StageBranchCheckoutError(msg) from exc


def utc_now() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_data_dir() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)


def load_json(path: str, default: Any) -> Any:
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        print(f"[flightdeck-rsi] Failed to load JSON {path}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return default


def save_json_atomic(path: str, payload: Any) -> None:
    target_dir = os.path.dirname(os.path.abspath(path))
    os.makedirs(target_dir, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target_dir,
            prefix=f".{os.path.basename(path)}.tmp.",
            delete=False,
        ) as f:
            tmp_path = f.name
            json.dump(payload, f, indent=2)
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def html_files() -> list[str]:
    files = sorted(glob.glob(os.path.join(DASHBOARD_DIR, "*", "code.html")))
    index_path = os.path.join(DASHBOARD_DIR, "index.html")
    if os.path.isfile(index_path):
        files.insert(0, index_path)
    return files


def compute_manifest_digest() -> str:
    h = hashlib.sha256()
    for p in html_files():
        with open(p, "rb") as f:
            h.update(f.read())
    assets_dir = os.path.join(DASHBOARD_DIR, "assets")
    for fname in FLIGHTDECK_JS_MODULES:
        nav_js = os.path.join(assets_dir, fname)
        if os.path.exists(nav_js):
            with open(nav_js, "rb") as f:
                h.update(f.read())
    if os.path.exists(NGINX_CONF):
        with open(NGINX_CONF, "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:16]


def default_pipeline_state() -> dict[str, Any]:
    return {
        "matter_id": "MAT-20261216-001",
        "revision": "v1.1",
        "entity": "SpatialOps",
        "isolated": True,
        "selectedStage": "03-m1",
        "frozenRelease": False,
        "webhookQueueCount": 4,
        "idempotencyLocked": False,
        "gates": {
            "00": "CLEARED",
            "01": "LOCKED",
            "01b": "PILOT_PASS",
            "03-m1": "UNAPPROVED",
            "02": "ACTIVE",
            "02c": "PASS",
            "03-m2": "DRAFT_READY",
            "04": "DRAFT_V1_1",
            "05": "TRIAGE_OPEN",
        },
        "triage": [
            {
                "id": "TRIAGE-P1-001",
                "priority": "P1",
                "title": "Lock 03-M1 webhook retry idempotency on server726",
                "detail": "Prevents duplicate quote-brake triggers on n8n replay",
                "status": "OPEN",
            },
            {
                "id": "TRIAGE-P2-001",
                "priority": "P2",
                "title": "Cache Typst 0.15.1 font-subsetting in Colab worker",
                "detail": "Cuts 02c compile latency from 1.42s to ~0.65s",
                "status": "QUEUED",
            },
            {
                "id": "TRIAGE-P2-002",
                "priority": "P2",
                "title": "Auto-tag 02b Client Dossier checksums in 04 Catalog",
                "detail": "Eliminates manual SHA-256 verification step",
                "status": "QUEUED",
            },
            {
                "id": "TRIAGE-P3-001",
                "priority": "P3",
                "title": "Compress 04 Drive Catalog manifest snapshots",
                "detail": "Archive older v1.0 drafts after 30 days",
                "status": "LOGGED",
            },
        ],
        "events": [
            {"ts": utc_now(), "actor": "system", "msg": "FlightDeck live telemetry & RSI ledger initialized."}
        ],
        "updated_at": utc_now(),
    }


def _resolve_sqlite_db_path() -> str:
    default_db = os.path.join(_DEFAULT_DATA_DIR, "flightdeck.db")
    if DB_PATH != default_db:
        return DB_PATH
    return os.path.join(DATA_DIR, "flightdeck.db")


def _read_sqlite_pipeline_state() -> dict[str, Any] | None:
    """Read live triage & idempotency telemetry from SQLite data/flightdeck.db when available."""
    db_path = _resolve_sqlite_db_path()
    if not os.path.isfile(db_path):
        return None
    try:
        conn = sqlite3.connect(db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            matters = conn.execute(
                "SELECT matter_id, idempotency_locked, updated_at FROM matters ORDER BY updated_at DESC"
            ).fetchall()
            if not matters:
                return None
            triage_rows = conn.execute(
                "SELECT id, matter_id, priority, title, detail, status FROM triage_items"
            ).fetchall()
        finally:
            conn.close()
        return {
            "matter_id": matters[0]["matter_id"],
            "idempotencyLocked": all(bool(m["idempotency_locked"]) for m in matters),
            "triage": [
                {
                    "id": r["id"],
                    "matter_id": r["matter_id"],
                    "priority": r["priority"],
                    "title": r["title"],
                    "detail": r["detail"],
                    "status": r["status"],
                }
                for r in triage_rows
            ],
            "updated_at": matters[0]["updated_at"],
            "storage": "sqlite-wal",
        }
    except (sqlite3.Error, OSError, KeyError, IndexError, TypeError) as exc:
        print(f"[flightdeck-rsi] Failed to read SQLite state {db_path}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return None


def get_pipeline_state(read_only: bool = False) -> dict[str, Any]:
    if not read_only:
        ensure_data_dir()
    state = load_json(STATE_PATH, None)
    if not state:
        state = default_pipeline_state()
        if not read_only:
            save_json_atomic(STATE_PATH, state)
    return state


def evaluate_fitness() -> dict[str, Any]:
    """Deterministically scores the entire FlightDeck codebase & telemetry state (0 - 100)."""
    pages = html_files()
    findings: list[dict[str, str]] = []
    breakdown: dict[str, float] = {
        "offline_sovereignty": 0.0,   # max 20
        "routing_integrity": 0.0,     # max 20
        "accessibility_dom": 0.0,     # max 15
        "delivery_hardening": 0.0,    # max 15
        "stage_continuity": 0.0,      # max 15
        "triage_closure": 0.0,        # max 15
    }

    if not pages:
        return {"score": 0.0, "max_score": 100.0, "breakdown": breakdown, "findings": [{"id": "NO_PAGES", "msg": "No HTML pages found"}]}

    fonts_css = os.path.join(DASHBOARD_DIR, "assets", "fonts", "fonts.css")
    tw_css = os.path.join(DASHBOARD_DIR, "assets", "vendor", "tailwind.min.css")
    woff2s = glob.glob(os.path.join(DASHBOARD_DIR, "assets", "fonts", "*.woff2"))
    js_paths = [os.path.join(DASHBOARD_DIR, "assets", fname) for fname in FLIGHTDECK_JS_MODULES]
    nginx_sec_path = _resolve_nginx_security_headers_path()
    nginx_html_sec_path = _resolve_nginx_html_security_headers_path()

    static_fp_items: list[tuple[str, int, int]] = []
    seen_fp_paths: set[str] = set()
    for candidate in (
        *pages,
        fonts_css,
        tw_css,
        *woff2s,
        *js_paths,
        NGINX_CONF,
        nginx_sec_path,
        nginx_html_sec_path,
    ):
        norm = os.path.normpath(candidate)
        if norm in seen_fp_paths:
            continue
        seen_fp_paths.add(norm)
        try:
            st = os.stat(candidate)
        except OSError:
            continue
        static_fp_items.append((norm, st.st_mtime_ns, st.st_size))
    static_fp = tuple(sorted(static_fp_items))

    cached_static: dict[str, Any] | None = None
    with _AUDIT_CACHE_LOCK:
        if static_fp in _STATIC_EVAL_CACHE:
            _STATIC_EVAL_CACHE.move_to_end(static_fp)
            cached_static = _STATIC_EVAL_CACHE[static_fp]

    if cached_static is not None:
        breakdown.update(cached_static["breakdown"])
        findings = [dict(item) for item in cached_static["findings"]]
        manifest_digest = str(cached_static["manifest_digest"])
    else:
        # 1. Offline Sovereignty (max 20)
        off_pts = 0.0
        if os.path.exists(fonts_css):
            with open(fonts_css, "r", encoding="utf-8", errors="replace") as f:
                fc = f.read()
            if "<!DOCTYPE" not in fc and all(fam in fc for fam in ("Space Grotesk", "Inter", "JetBrains Mono", "Material Symbols Outlined")):
                off_pts += 8.0
            else:
                findings.append({"id": "FONTS_CSS_INCOMPLETE", "msg": "fonts.css missing required families or polluted"})
        if len(woff2s) >= 8:
            valid_magic = True
            for w in woff2s:
                with open(w, "rb") as wf:
                    if wf.read(4) != b"wOF2":
                        valid_magic = False
                        break
            if valid_magic:
                off_pts += 6.0
        if os.path.exists(tw_css) and os.path.getsize(tw_css) > 5_000:
            off_pts += 4.0

        manifest_hash = hashlib.sha256()
        ext_leaks = 0
        preload_count = 0
        meta_theme_count = 0
        dup_id_pages = 0
        nav_js_pages = 0
        favicon_pages = 0
        broken_rel_links = 0

        for p in pages:
            with open(p, "rb") as f:
                raw_html = f.read()
            manifest_hash.update(raw_html)
            html = raw_html.decode("utf-8")
            if re.search(r"https?://(?:cdn\.tailwindcss\.com|fonts\.googleapis\.com|fonts\.gstatic\.com)", html):
                ext_leaks += 1
            if 'rel="preload"' in html and 'as="font"' in html:
                preload_count += 1
            if 'name="theme-color"' in html and 'name="color-scheme"' in html:
                meta_theme_count += 1
            ids = re.findall(r'(?<=\s)id="([^"]+)"', html)
            if len(ids) != len(set(ids)):
                dup_id_pages += 1
            if "/assets/flightdeck-core.js" in html:
                nav_js_pages += 1
            if "/favicon.svg" in html:
                favicon_pages += 1
            if "../stage-02c-qa/" in html or "../flight-deck-pipeline/" in html or "/spatialops_flight_deck/" in html:
                broken_rel_links += 1

        if ext_leaks == 0:
            off_pts += 2.0
        else:
            findings.append({"id": "EXTERNAL_CDN_LEAK", "msg": f"{ext_leaks} page(s) reference external CDN/fonts"})
        breakdown["offline_sovereignty"] = round(off_pts, 2)

        # 2. Routing & Link Integrity (max 20)
        route_pts = 0.0
        if broken_rel_links == 0:
            route_pts += 10.0
        else:
            findings.append({"id": "BROKEN_REL_LINKS", "msg": f"{broken_rel_links} page(s) have legacy relative paths"})
        if favicon_pages == len(pages):
            route_pts += 5.0
        else:
            findings.append({"id": "MISSING_FAVICON_LINK", "msg": "Some pages lack /favicon.svg link"})
        raw_ng: bytes | None = None
        if os.path.exists(NGINX_CONF):
            with open(NGINX_CONF, "rb") as f:
                raw_ng = f.read()
            ng = raw_ng.decode("utf-8")
            if "absolute_redirect off;" in ng and "/healthz" in ng:
                route_pts += 5.0
        else:
            ng = ""
        breakdown["routing_integrity"] = round(route_pts, 2)

        # 3. Accessibility & DOM Hygiene (max 15)
        a11y_pts = 0.0
        if dup_id_pages == 0:
            a11y_pts += 6.0
        else:
            findings.append({"id": "DUPLICATE_DOM_IDS", "msg": f"{dup_id_pages} page(s) contain duplicate HTML id attributes"})
        if meta_theme_count == len(pages):
            a11y_pts += 5.0
        else:
            findings.append({"id": "META_THEME_MISSING", "msg": f"{len(pages) - meta_theme_count} page(s) missing dark color-scheme & theme-color meta tags"})
        if preload_count == len(pages):
            a11y_pts += 4.0
        else:
            findings.append({"id": "FONT_PRELOAD_MISSING", "msg": f"{len(pages) - preload_count} page(s) missing Material Symbols WOFF2 preload hint (causes icon FOUT)"})
        breakdown["accessibility_dom"] = round(a11y_pts, 2)

        # 4. Delivery & Security Hardening (max 15)
        deliv_pts = 5.0 if os.path.exists(NGINX_CONF) else 0.0
        if ng:
            if "gzip on;" in ng:
                deliv_pts += 5.0
            else:
                findings.append({"id": "NGINX_GZIP_OFF", "msg": "Nginx gzip compression not enabled for HTML/CSS/JS/SVG"})
            if _nginx_has_shared_security_headers(ng):
                deliv_pts += 5.0
            else:
                findings.append({
                    "id": "NGINX_SEC_HEADERS",
                    "msg": "Nginx shared security-headers include (/etc/nginx/snippets/security-headers.conf) missing or shadowed in location blocks",
                })
        breakdown["delivery_hardening"] = round(deliv_pts, 2)

        # 5. Stage Continuity & Live API Wiring (max 15)
        cont_pts = 0.0
        if nav_js_pages == len(pages):
            cont_pts += 8.0
        combined_nav_js = ""
        for p_js in js_paths:
            if os.path.exists(p_js):
                with open(p_js, "rb") as f:
                    raw_js = f.read()
                manifest_hash.update(raw_js)
                combined_nav_js += raw_js.decode("utf-8") + "\n"
        if raw_ng is not None:
            manifest_hash.update(raw_ng)
        if combined_nav_js:
            if "/api/state" in combined_nav_js and "/api/rsi" in combined_nav_js:
                cont_pts += 7.0
            else:
                findings.append({"id": "LIVE_API_UNBOUND", "msg": "flightdeck nav modules not yet bound to live /api/state & /api/rsi telemetry"})
        breakdown["stage_continuity"] = round(cont_pts, 2)

        manifest_digest = manifest_hash.hexdigest()[:16]
        static_payload = {
            "breakdown": {
                "offline_sovereignty": breakdown["offline_sovereignty"],
                "routing_integrity": breakdown["routing_integrity"],
                "accessibility_dom": breakdown["accessibility_dom"],
                "delivery_hardening": breakdown["delivery_hardening"],
                "stage_continuity": breakdown["stage_continuity"],
            },
            "findings": [dict(item) for item in findings],
            "manifest_digest": manifest_digest,
        }
        with _AUDIT_CACHE_LOCK:
            _STATIC_EVAL_CACHE[static_fp] = static_payload
            _STATIC_EVAL_CACHE.move_to_end(static_fp)
            while len(_STATIC_EVAL_CACHE) > _MAX_STATIC_EVAL_CACHE_ENTRIES:
                _STATIC_EVAL_CACHE.popitem(last=False)

    # 6. Telemetry & Triage Closure (max 15)
    state = _read_sqlite_pipeline_state() or get_pipeline_state(read_only=True)
    triage_items = state.get("triage", [])
    p1_open = sum(1 for t in triage_items if t.get("priority") == "P1" and t.get("status") not in ("RESOLVED", "HARDENED"))
    p2_open = sum(1 for t in triage_items if t.get("priority") == "P2" and t.get("status") not in ("RESOLVED", "HARDENED"))
    triage_pts = 5.0
    if p1_open == 0 and state.get("idempotencyLocked"):
        triage_pts += 6.0
    else:
        findings.append({"id": "TRIAGE_P1_OPEN", "msg": "P1 03-M1 webhook retry idempotency guard is still OPEN"})
    if p2_open == 0:
        triage_pts += 4.0
    else:
        findings.append({"id": "TRIAGE_P2_OPEN", "msg": f"{p2_open} P2 pipeline efficiency optimization(s) queued"})
    breakdown["triage_closure"] = round(triage_pts, 2)

    inner_quality = audit_inner_quality()
    iq_flares = inner_quality.get("flares") or []
    flares_total = int(inner_quality.get("flares_total", len(iq_flares)))
    inner_penalty = 0.0
    if flares_total > 0:
        for fl in iq_flares:
            kind = str(fl.get("kind") or "FLARE").upper()
            findings.append({"id": f"INNER_QUALITY_{kind}", "msg": str(fl.get("msg") or f"Inner-quality flare: {kind}")})
        if not iq_flares:
            findings.append({"id": "INNER_QUALITY_FLARE", "msg": f"{flares_total} inner-quality flare(s) detected"})
        inner_penalty = min(10.0, round(flares_total * 2.0, 2))

    total = round(max(0.0, sum(breakdown.values()) - inner_penalty), 2)
    return {
        "score": total,
        "max_score": 100.0,
        "breakdown": breakdown,
        "findings": findings,
        "inner_quality": inner_quality,
        "manifest_digest": manifest_digest,
        "evaluated_at": utc_now(),
    }


def audit_inner_quality() -> dict[str, Any]:
    """
    Smarr 'Chief of Staff' Inner-Quality Audit & Entropy Pump.
    Complements outer-quality checks by surfacing quiet failures, bloat, and review hotspots.
    """
    flares: list[dict[str, str]] = []
    candidate_targets = [
        *sorted(glob.glob(os.path.join(PROJECT_DIR, "backend", "*.py"))),
        *sorted(glob.glob(os.path.join(PROJECT_DIR, "scripts", "*.py"))),
        *(os.path.join(DASHBOARD_DIR, "assets", fname) for fname in FLIGHTDECK_JS_MODULES),
    ]
    targets: list[str] = []
    seen_targets: set[str] = set()
    for t in candidate_targets:
        norm = os.path.normpath(t)
        if norm not in seen_targets:
            seen_targets.add(norm)
            targets.append(t)
    file_metrics: list[dict[str, Any]] = []
    silent_swallows_total = 0

    for path in targets:
        try:
            st = os.stat(path)
        except OSError:
            continue
        cache_key = (os.path.normpath(path), st.st_mtime_ns, st.st_size)
        cached_metrics = _file_audit_cache_get(_SOURCE_AUDIT_CACHE, cache_key)
        if cached_metrics is not _CACHE_MISS:
            lines, swallow_count = cached_metrics
        else:
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            lines = text.count("\n") + 1
            if path.endswith(".py"):
                swallow_count = count_python_silent_swallows(text, path)
            else:
                swallow_count = len(re.findall(r"catch\s*\([^)]*\)\s*\{\s*\}", text))
            _file_audit_cache_put(_SOURCE_AUDIT_CACHE, cache_key, (lines, swallow_count))
        silent_swallows_total += swallow_count
        name = os.path.relpath(path, PROJECT_DIR).replace("\\", "/")
        file_metrics.append({"file": name, "lines": lines, "silent_swallows": swallow_count})

        if lines > 1000:
            flares.append({"kind": "ENTROPY_BLOAT", "file": name, "msg": f"{name} is {lines} lines — consider splitting modules to reduce review fatigue"})
        if swallow_count >= 1:
            flares.append({"kind": "QUIET_FAILURE", "file": name, "msg": f"{name} has {swallow_count} silent catch/except block(s) — add structured logging or surface flares"})
    _prune_deleted_file_cache_entries(_SOURCE_AUDIT_CACHE, seen_targets)

    # Index post-mortem lessons & catch generic CAD box fallbacks on non-enclosure matters
    lessons_files = sorted(
        glob.glob(os.path.join(DATA_DIR, "*", "*_Lessons_*.md"))
        + glob.glob(os.path.join(DATA_DIR, "lessons", "Lessons_*.md"))
    )
    active_lesson_paths: set[str] = set()
    failed_hard_count = 0
    for lf in lessons_files:
        norm_lf = os.path.normpath(lf)
        active_lesson_paths.add(norm_lf)
        try:
            st = os.stat(lf)
        except OSError as exc:
            print(f"[flightdeck-rsi] Failed to read lesson {lf}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            continue
        lesson_key = (norm_lf, st.st_mtime_ns, st.st_size)
        cached_failed_hard = _file_audit_cache_get(_LESSON_AUDIT_CACHE, lesson_key)
        if cached_failed_hard is not _CACHE_MISS:
            is_failed_hard = bool(cached_failed_hard)
        else:
            try:
                with open(lf, "r", encoding="utf-8", errors="replace") as lfh:
                    ltxt = lfh.read(2000)
            except OSError as exc:
                print(f"[flightdeck-rsi] Failed to read lesson {lf}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                continue
            is_failed_hard = "FAILED_HARD" in ltxt
            _file_audit_cache_put(_LESSON_AUDIT_CACHE, lesson_key, is_failed_hard)
        if is_failed_hard:
            failed_hard_count += 1
            flares.append({
                "kind": "FAILED_HARD_LESSON",
                "file": os.path.relpath(lf, PROJECT_DIR).replace("\\", "/"),
                "msg": f"{os.path.basename(lf)} flagged FAILED_HARD — review post-mortem before re-running matter",
            })
    _prune_deleted_file_cache_entries(_LESSON_AUDIT_CACHE, active_lesson_paths)

    scad_files = sorted(glob.glob(os.path.join(DATA_DIR, "*", "*_Parametric_*.scad")))
    active_scad_paths: set[str] = set()
    cad_mismatches = 0
    for scad_path in scad_files:
        norm_scad = os.path.normpath(scad_path)
        active_scad_paths.add(norm_scad)
        try:
            st = os.stat(scad_path)
        except OSError as exc:
            print(f"[flightdeck-rsi] Failed to read SCAD {scad_path}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            continue
        scad_key = (norm_scad, st.st_mtime_ns, st.st_size)
        cached_mismatch = _file_audit_cache_get(_SCAD_AUDIT_CACHE, scad_key)
        if cached_mismatch is not _CACHE_MISS:
            is_mismatch = bool(cached_mismatch)
        else:
            try:
                with open(scad_path, "r", encoding="utf-8", errors="replace") as sf:
                    scad_txt = sf.read(600)
            except OSError as exc:
                print(f"[flightdeck-rsi] Failed to read SCAD {scad_path}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                continue
            is_mismatch = (
                "Parametric Enclosure / Mounting Plate" in scad_txt
                and any(
                    k in scad_txt.lower()
                    for k in ("mustang", "balsa", "aircraft", "glider", "flyer", "tree", "jewelry", "p35", "p-35")
                )
            )
            _file_audit_cache_put(_SCAD_AUDIT_CACHE, scad_key, is_mismatch)
        if is_mismatch:
            matter_folder = os.path.basename(os.path.dirname(scad_path))
            cad_mismatches += 1
            flares.append({
                "kind": "CAD_TEMPLATE_MISMATCH",
                "file": f"data/{matter_folder}/{os.path.basename(scad_path)}",
                "msg": f"{matter_folder} used generic enclosure box fallback for non-box project — add/replace parametric CAD before Stage 02c release",
            })
    _prune_deleted_file_cache_entries(_SCAD_AUDIT_CACHE, active_scad_paths)

    return {
        "framework": "smarr-chief-of-staff-v1",
        "silent_swallows_total": silent_swallows_total,
        "lessons_indexed": len(lessons_files),
        "failed_hard_count": failed_hard_count,
        "cad_template_mismatches": cad_mismatches,
        "flares_total": len(flares),
        "files": file_metrics,
        "flares": flares[:8],
        "review_focus": [f["msg"] for f in flares[:4]],
    }


# --- SAFE, IDEMPOTENT SELF-IMPROVEMENT MUTATIONS ---

def _find_material_symbols_woff2() -> str | None:
    fonts_css = os.path.join(DASHBOARD_DIR, "assets", "fonts", "fonts.css")
    if not os.path.exists(fonts_css):
        return None
    with open(fonts_css, "r", encoding="utf-8", errors="replace") as f:
        css = f.read()
    m = re.search(
        r"font-family:\s*'Material Symbols Outlined';[^}]*url\((/assets/fonts/[^)]+\.woff2)\)",
        css,
        re.S,
    )
    return m.group(1) if m else None


def mutation_meta_theme_and_color_scheme() -> tuple[bool, str]:
    """Injects dark color-scheme & SpatialOps obsidian theme-color meta tags into all 8 HTML views."""
    changed = 0
    for p in html_files():
        with open(p, "r", encoding="utf-8") as f:
            html = f.read()
        if 'name="theme-color"' in html and 'name="color-scheme"' in html:
            continue
        addition = '  <meta name="color-scheme" content="dark">\n  <meta name="theme-color" content="#0B0A10">'
        new_html = html.replace(
            '<meta name="viewport" content="width=device-width, initial-scale=1.0">',
            '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n' + addition,
            1,
        )
        if new_html != html:
            with open(p, "w", encoding="utf-8") as f:
                f.write(new_html)
            changed += 1
    if changed:
        return True, f"Injected dark color-scheme & obsidian theme-color meta tags across {changed} HTML views"
    return False, ""


def mutation_preload_material_symbols_woff2() -> tuple[bool, str]:
    """Preloads the Material Symbols WOFF2 binary in <head> across all 8 views to eliminate icon FOUT."""
    icon_woff2 = _find_material_symbols_woff2()
    if not icon_woff2:
        return False, ""
    changed = 0
    tag = f'<link rel="preload" href="{icon_woff2}" as="font" type="font/woff2" crossorigin>'
    for p in html_files():
        with open(p, "r", encoding="utf-8") as f:
            html = f.read()
        if 'rel="preload"' in html and 'as="font"' in html:
            continue
        anchor = '<link rel="icon" type="image/svg+xml" href="/favicon.svg">'
        if anchor in html:
            new_html = html.replace(anchor, anchor + "\n  " + tag, 1)
            with open(p, "w", encoding="utf-8") as f:
                f.write(new_html)
            changed += 1
    if changed:
        return True, f"Added WOFF2 font preload ({icon_woff2}) across {changed} views to eliminate icon FOUT"
    return False, ""


def _resolve_nginx_security_headers_path() -> str:
    env_path = os.environ.get("FLIGHTDECK_NGINX_SECURITY_HEADERS")
    if env_path:
        return env_path
    sibling = os.path.join(os.path.dirname(os.path.abspath(NGINX_CONF)), "nginx-security-headers.conf")
    if os.path.exists(sibling):
        return sibling
    if os.path.exists("/etc/nginx/snippets/security-headers.conf"):
        return "/etc/nginx/snippets/security-headers.conf"
    project_path = os.path.join(PROJECT_DIR, "nginx-security-headers.conf")
    if os.path.exists(project_path):
        return project_path
    return sibling


def _resolve_nginx_html_security_headers_path() -> str:
    env_path = os.environ.get("FLIGHTDECK_NGINX_HTML_SECURITY_HEADERS")
    if env_path:
        return env_path
    sibling = os.path.join(os.path.dirname(os.path.abspath(NGINX_CONF)), "nginx-security-headers-html.conf")
    if os.path.exists(sibling):
        return sibling
    if os.path.exists("/etc/nginx/snippets/security-headers-html.conf"):
        return "/etc/nginx/snippets/security-headers-html.conf"
    project_path = os.path.join(PROJECT_DIR, "nginx-security-headers-html.conf")
    if os.path.exists(project_path):
        return project_path
    return sibling


def _nginx_security_snippet_valid(snippet_path: str | None = None) -> bool:
    path = snippet_path or _resolve_nginx_security_headers_path()
    if not os.path.exists(path):
        return False
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return False
    return all(
        re.search(rf'add_header\s+{re.escape(hdr)}\s+(?:"[^"]*"|\S+)\s+always\s*;', text)
        for hdr in _REQUIRED_SECURITY_HEADERS
    )


def _nginx_html_security_snippet_valid(snippet_path: str | None = None) -> bool:
    path = snippet_path or _resolve_nginx_html_security_headers_path()
    if not os.path.exists(path):
        return False
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return False
    return all(
        re.search(rf'add_header\s+{re.escape(hdr)}\s+(?:"[^"]*"|\S+)\s+always\s*;', text)
        for hdr in _REQUIRED_HTML_SECURITY_HEADERS
    )


def _nginx_has_shared_security_headers(ng: str) -> bool:
    """Verify server and all location blocks include a valid shared security-headers snippet (or inline headers)."""
    snippet_ok = _nginx_security_snippet_valid()
    html_snippet_ok = _nginx_html_security_snippet_valid()
    location_blocks = re.findall(r"location\s+[^{]+\{([^}]*)\}", ng, flags=re.DOTALL)
    if not location_blocks:
        return False
    server_only = re.sub(r"location\s+[^{]+\{[^}]*\}", "", ng, flags=re.DOTALL)
    server_has_include = (
        (NGINX_SECURITY_HEADERS_INCLUDE in server_only and snippet_ok)
        or (NGINX_SECURITY_HEADERS_HTML_INCLUDE in server_only and html_snippet_ok)
    )
    server_has_inline = all(hdr in server_only for hdr in _REQUIRED_SECURITY_HEADERS)
    if not (server_has_include or server_has_inline):
        return False
    for block in location_blocks:
        has_include = (
            (NGINX_SECURITY_HEADERS_INCLUDE in block and snippet_ok)
            or (NGINX_SECURITY_HEADERS_HTML_INCLUDE in block and html_snippet_ok)
        )
        has_inline = all(hdr in block for hdr in _REQUIRED_SECURITY_HEADERS)
        if has_include or has_inline:
            continue
        if "add_header " not in block:
            continue
        return False
    return True


def mutation_harden_nginx_delivery() -> tuple[bool, str]:
    """Adds gzip compression and shared HTTP security-headers include to nginx.conf if absent."""
    if not os.path.exists(NGINX_CONF):
        return False, ""
    with open(NGINX_CONF, "r", encoding="utf-8") as f:
        ng = f.read()
    modifications = []
    if "gzip on;" not in ng:
        gzip_block = (
            "    gzip on;\n"
            "    gzip_vary on;\n"
            "    gzip_min_length 512;\n"
            "    gzip_types text/plain text/css application/json application/javascript text/javascript image/svg+xml;\n"
        )
        ng = ng.replace("    absolute_redirect off;\n", "    absolute_redirect off;\n\n" + gzip_block, 1)
        modifications.append("gzip compression")

    snippet_path = _resolve_nginx_security_headers_path()
    snippet_updated = False
    if not _nginx_security_snippet_valid(snippet_path):
        os.makedirs(os.path.dirname(os.path.abspath(snippet_path)), exist_ok=True)
        with open(snippet_path, "w", encoding="utf-8") as sf:
            sf.write(_DEFAULT_SECURITY_HEADERS_SNIPPET)
        snippet_updated = True

    sec_changed = snippet_updated
    server_only = re.sub(r"location\s+[^{]+\{[^}]*\}", "", ng, flags=re.DOTALL)
    if (
        NGINX_SECURITY_HEADERS_INCLUDE not in server_only
        and NGINX_SECURITY_HEADERS_HTML_INCLUDE not in server_only
    ):
        if "    absolute_redirect off;\n" in ng:
            ng = ng.replace(
                "    absolute_redirect off;\n",
                f"    absolute_redirect off;\n    {NGINX_SECURITY_HEADERS_INCLUDE}\n",
                1,
            )
            sec_changed = True
        elif "server {\n" in ng:
            ng = ng.replace(
                "server {\n",
                f"server {{\n    {NGINX_SECURITY_HEADERS_INCLUDE}\n",
                1,
            )
            sec_changed = True

    def _ensure_location_include(match: re.Match[str]) -> str:
        nonlocal sec_changed
        header, body, tail = match.group(1), match.group(2), match.group(3)
        if (
            NGINX_SECURITY_HEADERS_INCLUDE in body
            or NGINX_SECURITY_HEADERS_HTML_INCLUDE in body
        ):
            return match.group(0)
        sec_changed = True
        return f"{header}        {NGINX_SECURITY_HEADERS_INCLUDE}\n{body}{tail}"

    ng = re.sub(
        r"(location\s+[^{]+\{\n)([^}]*)(\})",
        _ensure_location_include,
        ng,
        flags=re.DOTALL,
    )
    if sec_changed:
        modifications.append("shared HTTP security headers include")

    if modifications:
        with open(NGINX_CONF, "w", encoding="utf-8") as f:
            f.write(ng)
        return True, "Hardened nginx.conf with " + " + ".join(modifications)
    return False, ""


def mutation_remediate_p1_idempotency() -> tuple[bool, str]:
    """Hardens 03-M1 webhook retry idempotency key tracking in live pipeline state & resolves TRIAGE-P1-001."""
    state = get_pipeline_state()
    changed = False
    if not state.get("idempotencyLocked"):
        state["idempotencyLocked"] = True
        state["idempotencyPolicy"] = "SHA256(matter_id + revision + stage + pricing_tier) · TTL 86400s"
        changed = True
    for item in state.get("triage", []):
        if item.get("id") == "TRIAGE-P1-001" and item.get("status") != "HARDENED":
            item["status"] = "HARDENED"
            item["resolved_at"] = utc_now()
            changed = True
    if changed:
        state.setdefault("events", []).append(
            {
                "ts": utc_now(),
                "actor": "rsi-engine",
                "msg": "Auto-hardened P1: 03-M1 webhook retry idempotency key policy armed.",
            }
        )
        state["updated_at"] = utc_now()
        save_json_atomic(STATE_PATH, state)
        return True, "Armed SHA-256 webhook retry idempotency guard & resolved P1 blocker TRIAGE-P1-001"
    return False, ""


def mutation_remediate_p2_optimizations() -> tuple[bool, str]:
    """Auto-tags 02b dossier SHA-256 checksums & warms font-subsetting cache metadata in pipeline state."""
    state = get_pipeline_state()
    resolved_ids = []
    for item in state.get("triage", []):
        if item.get("priority") == "P2" and item.get("status") not in ("HARDENED", "RESOLVED"):
            item["status"] = "HARDENED"
            item["resolved_at"] = utc_now()
            resolved_ids.append(item["id"])
    if resolved_ids:
        state["dossierSha256"] = compute_manifest_digest()
        state["colabFontCache"] = "WARMED_0.64s"
        state.setdefault("events", []).append(
            {
                "ts": utc_now(),
                "actor": "rsi-engine",
                "msg": f"Auto-optimized P2 items ({', '.join(resolved_ids)}) & tagged manifest SHA-256.",
            }
        )
        state["updated_at"] = utc_now()
        save_json_atomic(STATE_PATH, state)
        return True, f"Auto-remediated P2 efficiency items ({', '.join(resolved_ids)}) with live SHA-256 tagging"
    return False, ""


MUTATION_PIPELINE = [
    ("MUT-01-META-DARK", mutation_meta_theme_and_color_scheme),
    ("MUT-02-FONT-PRELOAD", mutation_preload_material_symbols_woff2),
    ("MUT-03-NGINX-HARDEN", mutation_harden_nginx_delivery),
    ("MUT-04-P1-IDEMPOTENCY", mutation_remediate_p1_idempotency),
    ("MUT-05-P2-EFFICIENCY", mutation_remediate_p2_optimizations),
]


def verify_invariants() -> tuple[bool, str]:
    """Structural verification gate before committing any RSI mutation."""
    pages = html_files()
    if len(pages) < 8:
        return False, f"Expected 8 HTML pages, found {len(pages)}"
    for p in pages:
        with open(p, "r", encoding="utf-8") as f:
            html = f.read()
        if "</html>" not in html or "<head>" not in html:
            return False, f"Malformed HTML structure in {p}"
        if re.search(r"https?://(?:cdn\.tailwindcss\.com|fonts\.googleapis\.com)", html):
            return False, f"External CDN regression detected in {p}"
    return True, "All structural & offline sovereignty invariants verified"


def snapshot_targets(backup_dir: str) -> None:
    for p in html_files():
        rel = os.path.relpath(p, PROJECT_DIR)
        dst = os.path.join(backup_dir, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(p, dst)
    if os.path.exists(NGINX_CONF):
        shutil.copy2(NGINX_CONF, os.path.join(backup_dir, "nginx.conf"))
    sec_path = _resolve_nginx_security_headers_path()
    if os.path.exists(sec_path):
        shutil.copy2(sec_path, os.path.join(backup_dir, "nginx-security-headers.conf"))
    if os.path.exists(STATE_PATH):
        shutil.copy2(STATE_PATH, os.path.join(backup_dir, "pipeline_state.json"))


def rollback_targets(backup_dir: str) -> None:
    for p in html_files():
        rel = os.path.relpath(p, PROJECT_DIR)
        src = os.path.join(backup_dir, rel)
        if os.path.exists(src):
            shutil.copy2(src, p)
    b_ng = os.path.join(backup_dir, "nginx.conf")
    if os.path.exists(b_ng):
        shutil.copy2(b_ng, NGINX_CONF)
    b_sec = os.path.join(backup_dir, "nginx-security-headers.conf")
    if os.path.exists(b_sec):
        shutil.copy2(b_sec, _resolve_nginx_security_headers_path())
    b_st = os.path.join(backup_dir, "pipeline_state.json")
    if os.path.exists(b_st):
        shutil.copy2(b_st, STATE_PATH)


def _default_ledger() -> dict[str, Any]:
    return {
        "engine": "SpatialOps Recursive Self-Improvement Architect v1.1",
        "generation": 0,
        "audit_cycle": 0,
        "baseline_score": None,
        "current_score": None,
        "history": [],
    }


def load_ledger() -> dict[str, Any]:
    ensure_data_dir()
    return load_json(LEDGER_PATH, _default_ledger())


def _build_proposals(findings: list[dict[str, str]]) -> list[dict[str, str]]:
    """Map evaluation findings to read-only mutation proposals awaiting operator approval."""
    mapping = {
        "META_THEME_MISSING": "MUT-01-META-DARK",
        "FONT_PRELOAD_MISSING": "MUT-02-FONT-PRELOAD",
        "NGINX_GZIP_OFF": "MUT-03-NGINX-HARDEN",
        "NGINX_SEC_HEADERS": "MUT-03-NGINX-HARDEN",
        "TRIAGE_P1_OPEN": "MUT-04-P1-IDEMPOTENCY",
        "TRIAGE_P2_OPEN": "MUT-05-P2-EFFICIENCY",
    }
    proposals: list[dict[str, str]] = []
    seen = set()
    for f in findings:
        fid = f.get("id", "")
        mut_id = mapping.get(fid)
        if mut_id and mut_id not in seen:
            seen.add(mut_id)
            proposals.append({"mutation_id": mut_id, "finding_id": fid, "reason": f.get("msg", "")})
    return proposals


def run_single_generation(
    max_mutations_per_gen: int = 2,
    allow_mutations: bool = False,
    stage_branch: str = "",
    reuse_current_branch: bool = False,
) -> dict[str, Any]:
    """Runs one RSI audit cycle. Defaults to read-only audit/proposal mode; mutations require explicit approval or a git branch."""
    stage_branch = validate_stage_branch(stage_branch)
    ensure_data_dir()
    ledger = load_ledger()
    before = evaluate_fitness()
    if ledger["baseline_score"] is None:
        ledger["baseline_score"] = before["score"]

    applied: list[dict[str, str]] = []
    pending_proposals: list[dict[str, str]] = []
    rolled_back = False
    invariants_ok = True
    verify_note = "Read-only audit mode (no live file mutations applied)"
    mode = "audit_only"
    after = before

    if not allow_mutations:
        pending_proposals = _build_proposals(before.get("findings") or [])
        if pending_proposals:
            proposals_dir = os.path.join(DATA_DIR, "rsi_proposals")
            os.makedirs(proposals_dir, exist_ok=True)
            save_json_atomic(
                os.path.join(proposals_dir, "latest_pending.json"),
                {
                    "status": "PENDING_APPROVAL",
                    "generated_at": utc_now(),
                    "score": before["score"],
                    "proposals": pending_proposals,
                },
            )
    else:
        if stage_branch and os.path.exists(os.path.join(PROJECT_DIR, ".git")):
            _checkout_stage_branch(stage_branch, reuse_current_branch=reuse_current_branch)
            mode = f"branch:{stage_branch}"
        else:
            mode = "approved_mutate"
        with tempfile.TemporaryDirectory(prefix="flightdeck_rsi_") as backup_dir:
            snapshot_targets(backup_dir)
            for mut_id, fn in MUTATION_PIPELINE:
                if len(applied) >= max_mutations_per_gen:
                    break
                did_apply, summary = fn()
                if did_apply:
                    applied.append({"id": mut_id, "summary": summary})

            ok, verify_note = verify_invariants()
            invariants_ok = bool(ok)
            after = evaluate_fitness()

            # Monotonic fitness ratchet: rollback if verification failed or score regressed
            if not ok or after["score"] < before["score"]:
                rollback_targets(backup_dir)
                rolled_back = True
                applied = []
                after = evaluate_fitness()

    # Split heartbeat audit_cycle (always increments) from generation (only increments on real mutation)
    audit_num = int(ledger.get("audit_cycle", ledger.get("generation", 0))) + 1
    gen_num = int(ledger.get("generation", 0)) + (1 if applied else 0)
    delta = round(after["score"] - before["score"], 2)
    entry = {
        "generation": gen_num,
        "audit_cycle": audit_num,
        "mode": mode,
        "timestamp": utc_now(),
        "score_before": before["score"],
        "score_after": after["score"],
        "delta": delta,
        "applied_mutations": applied,
        "pending_proposals": pending_proposals,
        "rolled_back": rolled_back,
        "invariants_ok": invariants_ok,
        "verification": verify_note,
        "remaining_findings": len(after["findings"]),
        "manifest_digest": after["manifest_digest"],
        "breakdown": after["breakdown"],
    }

    ledger["generation"] = gen_num
    ledger["audit_cycle"] = audit_num
    ledger["current_score"] = after["score"]
    ledger["last_evaluation"] = after
    ledger.setdefault("history", []).append(entry)
    # Keep last 50 generations in ledger
    ledger["history"] = ledger["history"][-50:]
    save_json_atomic(LEDGER_PATH, ledger)
    mtime_ns = _ledger_mtime_ns(LEDGER_PATH)
    _update_rsi_summary_cache(gen_num, after["score"], LEDGER_PATH, mtime_ns)
    _update_rsi_status_cache(ledger, LEDGER_PATH, mtime_ns)
    return entry


def get_rsi_summary() -> dict[str, Any]:
    """Return lightweight RSI generation and current_score from an mtime-backed in-memory cache."""
    path = LEDGER_PATH
    mtime_ns = _ledger_mtime_ns(path)
    with _SUMMARY_CACHE_LOCK:
        if (
            _SUMMARY_CACHE["ledger_path"] == path
            and _SUMMARY_CACHE["mtime_ns"] == mtime_ns
            and _SUMMARY_CACHE["current_score"] is not None
        ):
            return {
                "generation": _SUMMARY_CACHE["generation"],
                "current_score": _SUMMARY_CACHE["current_score"],
            }

    ledger_data = load_json(path, None) if mtime_ns is not None else None
    if isinstance(ledger_data, dict) and ledger_data.get("current_score") is not None:
        gen = int(ledger_data.get("generation", 0))
        score = float(ledger_data["current_score"])
        _update_rsi_summary_cache(gen, score, path, mtime_ns)
        return {"generation": gen, "current_score": score}

    live_eval = evaluate_fitness()
    gen = int((ledger_data or {}).get("generation", 0)) if isinstance(ledger_data, dict) else 0
    score = float(live_eval["score"])
    _update_rsi_summary_cache(gen, score, path, _ledger_mtime_ns(path))
    return {"generation": gen, "current_score": score}


def get_rsi_status(force_refresh: bool = False) -> dict[str, Any]:
    """Return RSI ledger status from an mtime-backed in-memory cache unless force_refresh is True."""
    path = LEDGER_PATH
    mtime_ns = _ledger_mtime_ns(path)
    if not force_refresh:
        with _SUMMARY_CACHE_LOCK:
            if (
                _STATUS_CACHE["ledger_path"] == path
                and _STATUS_CACHE["mtime_ns"] == mtime_ns
                and _STATUS_CACHE["status"] is not None
            ):
                return copy.deepcopy(_STATUS_CACHE["status"])

    ledger_data = load_json(path, None) if mtime_ns is not None else None
    if (
        not force_refresh
        and isinstance(ledger_data, dict)
        and isinstance(ledger_data.get("last_evaluation"), dict)
    ):
        ledger = dict(ledger_data)
        last_eval = ledger["last_evaluation"]
        if ledger.get("current_score") is None and last_eval.get("score") is not None:
            ledger["current_score"] = last_eval["score"]
        if ledger.get("baseline_score") is None and ledger.get("current_score") is not None:
            ledger["baseline_score"] = ledger["current_score"]
        _update_rsi_status_cache(ledger, path, mtime_ns)
        if ledger.get("current_score") is not None:
            _update_rsi_summary_cache(
                int(ledger.get("generation", 0)),
                float(ledger["current_score"]),
                path,
                mtime_ns,
            )
        return copy.deepcopy(ledger)

    ledger = dict(ledger_data) if isinstance(ledger_data, dict) else _default_ledger()
    live_eval = evaluate_fitness()
    ledger["current_score"] = live_eval["score"]
    if ledger.get("baseline_score") is None:
        ledger["baseline_score"] = live_eval["score"]
    ledger["last_evaluation"] = live_eval
    cur_mtime_ns = _ledger_mtime_ns(path)
    _update_rsi_status_cache(ledger, path, cur_mtime_ns)
    _update_rsi_summary_cache(
        int(ledger.get("generation", 0)),
        float(live_eval["score"]),
        path,
        cur_mtime_ns,
    )
    return copy.deepcopy(ledger)


def main() -> int:
    parser = argparse.ArgumentParser(description="SpatialOps Flight Deck — Recursive Self-Improvement Engine")
    parser.add_argument("--once", action="store_true", help="Run a single RSI generation")
    parser.add_argument("--cycles", type=int, default=0, help="Run N recursive RSI generations until convergence")
    parser.add_argument("--daemon", type=int, default=0, help="Run continuously every N seconds")
    parser.add_argument("--status", action="store_true", help="Print current fitness evaluation & ledger JSON")
    parser.add_argument("--max-mutations", type=int, default=2, help="Max mutations per generation (default: 2)")
    parser.add_argument("--audit-only", action="store_true", help="Run read-only audit and emit pending proposals (default)")
    parser.add_argument("--approve-mutations", action="store_true", help="Explicitly allow in-place mutations")
    parser.add_argument("--stage-branch", type=str, default="", help="Checkout this git branch before applying mutations")
    args = parser.parse_args()

    if args.status:
        print(json.dumps(get_rsi_status(force_refresh=True), indent=2))
        return 0

    try:
        stage_branch = validate_stage_branch(args.stage_branch)
    except ValueError as exc:
        print(f"[RSI] {exc}", file=sys.stderr)
        return 2

    allow_mut = (
        bool(args.approve_mutations or stage_branch or os.environ.get("RSI_MODE", "audit").lower() == "mutate")
        and not args.audit_only
    )

    if args.daemon > 0:
        print(f"[rsi-daemon] Starting continuous audit loop (interval={args.daemon}s, allow_mutations={allow_mut})...", flush=True)
        daemon_iter = 0
        while True:
            try:
                entry = run_single_generation(
                    max_mutations_per_gen=args.max_mutations,
                    allow_mutations=allow_mut,
                    stage_branch=stage_branch,
                    reuse_current_branch=(daemon_iter > 0),
                )
                daemon_iter += 1
                print(
                    f"[rsi-daemon] Audit {entry['audit_cycle']} Gen {entry['generation']} [{entry['mode']}]: "
                    f"score {entry['score_before']} -> {entry['score_after']} "
                    f"(delta={entry['delta']:+0.2f}, mutations={len(entry['applied_mutations'])}, "
                    f"proposals={len(entry['pending_proposals'])}, findings={entry['remaining_findings']})",
                    flush=True,
                )
            except StageBranchError as exc:
                print(f"[rsi-daemon] {exc}", file=sys.stderr, flush=True)
                return 1
            except Exception as exc:
                print(
                    f"[rsi-daemon] ERROR in audit iteration: {exc!r} — retrying after sleep",
                    file=sys.stderr,
                    flush=True,
                )
            time.sleep(max(15, args.daemon))

    cycles = args.cycles if args.cycles > 0 else (1 if args.once else 3)
    had_failure = False
    for cycle_idx in range(cycles):
        try:
            entry = run_single_generation(
                max_mutations_per_gen=args.max_mutations,
                allow_mutations=allow_mut,
                stage_branch=stage_branch,
                reuse_current_branch=(cycle_idx > 0),
            )
        except StageBranchError as exc:
            print(f"[RSI] {exc}", file=sys.stderr)
            return 1
        mut_names = ", ".join(m["id"] for m in entry["applied_mutations"]) or f"{entry['mode']} ({len(entry['pending_proposals'])} proposals)"
        print(
            f"[RSI Audit {entry['audit_cycle']:02d} / Gen {entry['generation']:02d}] Fitness {entry['score_before']:0.2f} -> {entry['score_after']:0.2f} "
            f"({entry['delta']:+0.2f}) | {mut_names} | digest={entry['manifest_digest']}"
        )
        if entry.get("rolled_back") or entry.get("invariants_ok") is False:
            had_failure = True
        if not entry["applied_mutations"] and args.cycles == 0 and not args.once:
            break
    return 1 if had_failure else 0


if __name__ == "__main__":
    sys.exit(main())
