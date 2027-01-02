"""Auto-split route handler module for SpatialOps Flightdeck API."""
from __future__ import annotations

import base64
import binascii
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from email.parser import BytesParser
from email.policy import default as email_default_policy
import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import urllib.parse
from typing import Any

import brand_publisher
import branding
import db
import doc_helpers
import health_diagnostics
import job_runner
import quality_gates
import recursive_self_improve as rsi
from request_helpers import (
    extract_canonical_tenant_slug,
    matches_principal_tenant_slug,
    parse_query_limit,
    resolve_tenant_or_400,
)
import stage_guards
from whitelabel import routes as routes_branding
from doc_helpers import (
    safe_slug, list_typst_templates,
    validate_matter_id, safe_join,
    is_blocked_db_file, sanitize_content_disposition_filename,
)

_LOGGER = logging.getLogger(__name__)
STATE_LOCK = db.STATE_LOCK
MAX_TENANT_LOGO_BYTES = 2 * 1024 * 1024  # 2 MiB
_ALLOWED_LOGO_MIMES: dict[str, str] = {
    "image/png": ".png",
    "image/svg+xml": ".svg",
}
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MIME_MAP = {
    ".pdf": "application/pdf",
    ".svg": "image/svg+xml",
    ".csv": "text/csv; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
    ".scad": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".typ": "text/plain; charset=utf-8",
    ".py": "text/plain; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".stl": "model/stl",
    ".dxf": "application/dxf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".zip": "application/zip",
}


def _format_content_disposition(disposition: str, filename: str, fallback: str = "download") -> str:
    """Format a safe Content-Disposition header using an allowlist-sanitized filename."""
    disp = "attachment" if disposition == "attachment" else "inline"
    safe_name = sanitize_content_disposition_filename(filename, fallback=fallback)
    return f'{disp}; filename="{safe_name}"'


def _resolve_job_tenant_filter(
    self: Any, qs: dict[str, list[str]], send_body: bool = True
) -> tuple[bool, str | None]:
    principal = db.get_handler_principal(self)
    if principal.is_admin():
        raw_tid = (qs.get("tenant_id", [""])[0] or "").strip()
        if not raw_tid:
            return True, None
        try:
            return True, db.validate_tenant_id(raw_tid)
        except ValueError as exc:
            err_code = str(exc).split(":", 1)[0]
            self._send_json(400, {"error": err_code, "message": str(exc)}, send_body=send_body)
            return False, None
    tenant_id = resolve_tenant_or_400(self, query=qs, send_body=send_body)
    if tenant_id is None:
        return False, None
    return True, tenant_id


def _validate_active_matter_id(
    self: Any,
    state: dict[str, Any],
    *,
    send_body: bool = True,
) -> str | None:
    """Validate state['matter_id'], sending HTTP 400 invalid_matter_id on ValueError."""
    try:
        return validate_matter_id(state["matter_id"])
    except ValueError:
        self._send_json(
            400,
            {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))},
            send_body=send_body,
        )
        return None


def _load_authorized_matter_state(
    self: Any,
    qs: dict[str, list[str]],
    matter_id: str | None,
    *,
    send_body: bool = True,
    after_load_in_lock: Callable[[str, dict[str, Any]], tuple[bool, Any]] | None = None,
) -> tuple[bool, str, dict[str, Any], Any]:
    """Resolve tenant, check matter access, and load state under a single non-nested STATE_LOCK."""
    tenant_id = resolve_tenant_or_400(self, query=qs, send_body=send_body)
    if tenant_id is None:
        return False, "", {}, None
    ok_access, scoped_mid = db.check_matter_access(self, matter_id, send_body=send_body)
    if not ok_access:
        return False, "", {}, None
    extra: Any = None
    try:
        with STATE_LOCK:
            state = db.get_state(tenant_id, scoped_mid)
            if after_load_in_lock is not None:
                ok_after, extra = after_load_in_lock(tenant_id, state)
                if not ok_after:
                    return False, "", {}, None
    except LookupError:
        self._send_json(
            404,
            {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid},
            send_body=send_body,
        )
        return False, "", {}, None
    return True, tenant_id, state, extra


def _load_authorized_matter_projection(
    self: Any,
    qs: dict[str, list[str]],
    matter_id: str | None,
    loader: Callable[[str, str | None], dict[str, Any]],
    *,
    send_body: bool = True,
) -> tuple[bool, str, dict[str, Any]]:
    """Resolve tenant, check matter access, and run a lock-free narrow DB read helper."""
    tenant_id = resolve_tenant_or_400(self, query=qs, send_body=send_body)
    if tenant_id is None:
        return False, "", {}
    ok_access, scoped_mid = db.check_matter_access(self, matter_id, send_body=send_body)
    if not ok_access:
        return False, "", {}
    try:
        projection = loader(tenant_id, scoped_mid)
    except LookupError:
        self._send_json(
            404,
            {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid},
            send_body=send_body,
        )
        return False, "", {}
    return True, tenant_id, projection


def handle_get(self: Any, send_body: bool = True) -> None:
    parsed = urllib.parse.urlsplit(self.path)
    path = parsed.path
    qs = urllib.parse.parse_qs(parsed.query)
    raw_matter_id = qs.get("matter_id", [None])[0]
    matter_id: str | None = None
    if raw_matter_id is not None and str(raw_matter_id).strip() != "":
        try:
            matter_id = validate_matter_id(raw_matter_id)
        except ValueError:
            self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(raw_matter_id)}, send_body=send_body)
            return

    if handle_get_tenant_brand(self, path, qs, send_body=send_body):
        return

    if handle_get_tenant_template_defaults(self, path, qs, send_body=send_body):
        return

    if path == "/api/health":
        refresh_flag = str(qs.get("refresh", ["0"])[0] or "0").strip().lower() in {"1", "true", "yes"}
        integrity_flag = str(qs.get("integrity", ["0"])[0] or "0").strip().lower() in {"1", "true", "yes"}
        principal = db.get_handler_principal(self)
        is_admin = principal is not None and principal.is_admin()
        if integrity_flag and not is_admin:
            if principal is None or principal.auth_method == "none":
                self._send_json(
                    401,
                    {
                        "error": "UNAUTHORIZED",
                        "message": "Admin authentication required for /api/health?integrity=1.",
                    },
                    send_body=send_body,
                )
            else:
                self._send_json(
                    403,
                    {
                        "error": "FORBIDDEN_ADMIN_ONLY",
                        "message": "Health integrity check requires internal_admin role.",
                        "role": principal.role,
                        "tenant_id": principal.tenant_id,
                    },
                    send_body=send_body,
                )
            return
        status = rsi.get_rsi_summary()
        telemetry = health_diagnostics.get_health_telemetry(refresh_sync=refresh_flag and is_admin)

        db_ok = False
        db_detail = "ok"
        try:
            if db.is_postgres_enabled():
                with db.pg_transaction() as conn:
                    row = conn.execute("SELECT 1 AS ok").fetchone()
                if row and int(row["ok"]) == 1:
                    db_ok = True
                else:
                    db_detail = "empty postgres health check result"
            elif integrity_flag:
                with db._get_existing_readonly_conn() as (conn, _file_key):
                    if conn is None:
                        db_detail = "sqlite database file missing"
                    else:
                        rows = conn.execute("PRAGMA quick_check;").fetchall()
                        results = [str(r[0]).strip().lower() for r in rows] if rows else []
                        if results == ["ok"]:
                            db_ok = True
                        else:
                            db_detail = "; ".join(str(r[0]) for r in rows) if rows else "empty quick_check result"
            else:
                with db._get_existing_readonly_conn() as (conn, _file_key):
                    if conn is None:
                        db_detail = "sqlite database file missing"
                    else:
                        row = conn.execute("SELECT 1 AS ok").fetchone()
                        if row is not None:
                            ok_val = row["ok"] if isinstance(row, dict) else row[0]
                            if int(ok_val) == 1:
                                db_ok = True
                            else:
                                db_detail = f"unexpected sqlite health check result: {ok_val}"
                        else:
                            db_detail = "empty sqlite health check result"
        except Exception as exc:
            db_detail = str(exc)
            print(f"[flightdeck-api] Health check DB probe failed: {type(exc).__name__}: {db_detail}", file=sys.stderr, flush=True)

        payload: dict[str, Any] = {
            **telemetry,
            "status": "ok" if db_ok else "degraded",
            "service": "workspace-api",
            "storage": db.storage_backend_name(),
            "object_storage": "s3" if doc_helpers.is_s3_enabled() else "local",
            "db_status": "ok" if db_ok else "error",
            "db_ok": db_ok,
            "rsi_generation": status.get("generation", 0),
            "fitness_score": status.get("current_score", 0.0),
        }
        if not db_ok:
            payload["error"] = "database_unhealthy"
            payload["db_error"] = db_detail
        self._send_json(200 if db_ok else 503, payload, send_body=send_body)
        return

    if path == "/api/jobs":
        ok_tid, job_tenant_id = _resolve_job_tenant_filter(self, qs, send_body=send_body)
        if not ok_tid:
            return
        stage_filter = (qs.get("stage", [""])[0] or "").strip() or None
        try:
            lim = parse_query_limit(qs, default=50)
        except ValueError as exc:
            self._send_json(400, {"error": "invalid_limit", "message": str(exc)}, send_body=send_body)
            return
        all_tenants_flag = (
            job_tenant_id is None
            and str(qs.get("all_tenants", ["0"])[0] or "0").strip().lower() in {"1", "true", "yes"}
            and db.get_handler_principal(self).is_admin()
        )
        jobs = job_runner.list_jobs(
            matter_id=matter_id,
            stage=stage_filter,
            tenant_id=job_tenant_id,
            limit=lim,
            allow_all_tenants=all_tenants_flag,
        )
        self._send_json(200, {"count": len(jobs), "jobs": jobs}, send_body=send_body)
        return

    if path.startswith("/api/jobs/"):
        parts = path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "jobs":
            ok_tid, job_tenant_id = _resolve_job_tenant_filter(self, qs, send_body=send_body)
            if not ok_tid:
                return
            all_tenants_flag = (
                job_tenant_id is None
                and str(qs.get("all_tenants", ["0"])[0] or "0").strip().lower() in {"1", "true", "yes"}
                and db.get_handler_principal(self).is_admin()
            )
            job = job_runner.get_job(
                parts[2],
                tenant_id=job_tenant_id,
                allow_all_tenants=all_tenants_flag,
            )
            if job is None:
                self._send_json(404, {"error": "job_not_found", "job_id": parts[2]}, send_body=send_body)
                return
            self._send_json(200, job, send_body=send_body)
            return

    if path == "/api/diagnostics/export":
        if not db.require_admin(self, send_body=send_body):
            return
        try:
            lim = parse_query_limit(qs, default=200)
        except ValueError as exc:
            self._send_json(400, {"error": "invalid_limit", "message": str(exc)}, send_body=send_body)
            return
        bundle = health_diagnostics.build_diagnostics_export(matter_id=matter_id, event_limit=lim)
        raw = json.dumps(bundle, indent=2).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="flightdeck_diagnostics.json"')
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            self.wfile.write(raw)
        return

    if path == "/api/rsi/status":
        if not db.require_admin(self, send_body=send_body):
            return
        raw_refresh = str((qs.get("refresh") or [""])[0] or "").strip().lower()
        force_refresh = raw_refresh in {"1", "true"}
        status = rsi.get_rsi_status(force_refresh=force_refresh)
        self._send_json(200, status, send_body=send_body)
        return

    if path == "/api/esp32/hud":
        if not db.require_admin(self, send_body=send_body):
            return
        has_explicit_tid = bool(
            getattr(self, "tenant_id", None)
            or (getattr(self, "headers", None) is not None and (self.headers.get("X-Tenant-Id") or self.headers.get("X-Tenant-ID")))
            or (qs.get("tenant_id") and str(qs["tenant_id"][0] or "").strip())
        )
        if has_explicit_tid:
            tenant_id = resolve_tenant_or_400(self, query=qs, send_body=send_body)
            if tenant_id is None:
                return
        else:
            tenant_id = db.INTERNAL_TENANT_ID
        try:
            state = db.get_hud_state(tenant_id, matter_id)
        except LookupError:
            self._send_json(
                404,
                {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": matter_id},
                send_body=send_body,
            )
            return
        status = rsi.get_rsi_summary()
        gates = state.get("gates") or {}
        mid = state.get("matter_id")
        is_empty = not mid
        self._send_json(
            200,
            {
                "tid": tenant_id,
                "empty": is_empty,
                "mid": mid or "",
                "nick": (state.get("nickname") or mid) if mid else "NO ACTIVE MATTER",
                "ent": state.get("entity", "SpatialOps"),
                "stg": state.get("selectedStage", "00"),
                "iso": bool(state.get("isolated", True)),
                "usd": float(state.get("quote_usd", 0.0) or 0.0),
                "m1": gates.get("03-m1", "UNAPPROVED"),
                "qa": gates.get("02c", "PASS" if not is_empty else "IDLE"),
                "frz": bool(state.get("frozenRelease", False)),
                "q": state.get("webhookQueueCount", 0),
                "gen": status.get("generation", 0),
                "fit": status.get("current_score", 100.0),
                "ts": db.utc_now(),
            },
            send_body=send_body,
        )
        return

    if path == "/api/events":
        tenant_id = resolve_tenant_or_400(self, query=qs, send_body=send_body)
        if tenant_id is None:
            return
        try:
            lim = parse_query_limit(qs, default=200)
        except ValueError as exc:
            self._send_json(400, {"error": "invalid_limit", "message": str(exc)}, send_body=send_body)
            return
        fmt = (qs.get("format", ["json"])[0] or "json").lower()
        principal = db.get_handler_principal(self)
        if matter_id is not None:
            ok_access, scoped_mid = db.check_matter_access(self, matter_id, send_body=send_body)
            if not ok_access:
                return
            with STATE_LOCK:
                events = db.list_events(tenant_id, matter_id=scoped_mid, limit=lim)
        elif not principal.is_admin():
            with STATE_LOCK:
                events = db.list_events(
                    tenant_id,
                    matter_id=None,
                    limit=lim,
                    allowed_avenues=principal.allowed_avenues,
                )
        else:
            with STATE_LOCK:
                events = db.list_events(tenant_id, matter_id=None, limit=lim)
        if fmt == "jsonl":
            redacted_events = health_diagnostics.redact_diagnostics_payload(events)
            raw = "\n".join(json.dumps(e) for e in redacted_events).encode("utf-8") + (b"\n" if redacted_events else b"")
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Content-Disposition", _format_content_disposition("attachment", "flightdeck_events.jsonl"))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if send_body:
                self.wfile.write(raw)
            return
        self._send_json(200, {"tenant_id": tenant_id, "count": len(events), "events": events}, send_body=send_body)
        return

    if path == "/api/matters":
        tenant_id = resolve_tenant_or_400(self, query=qs, send_body=send_body)
        if tenant_id is None:
            return

        def _qs_first(name: str) -> str | None:
            vals = qs.get(name)
            return vals[0] if vals else None

        principal = db.get_handler_principal(self)
        req_entity = _qs_first("entity")
        if not principal.is_admin() and req_entity and req_entity.strip().lower() != "all":
            if not db.require_avenue_access(self, req_entity, send_body=send_body):
                return

        try:
            with STATE_LOCK:
                result = db.query_matters(
                    tenant_id,
                    q=_qs_first("q"),
                    entity=req_entity,
                    stage=_qs_first("stage"),
                    isolated=_qs_first("isolated"),
                    archived=_qs_first("archived"),
                    sort=_qs_first("sort"),
                    limit=_qs_first("limit"),
                    offset=_qs_first("offset"),
                    allowed_avenues=None if principal.is_admin() else principal.allowed_avenues,
                )
        except ValueError as exc:
            self._send_json(
                400,
                {"error": "invalid_query_param", "detail": str(exc)},
                send_body=send_body,
            )
            return
        self._send_json(200, result, send_body=send_body)
        return

    if path == "/api/templates":
        principal = db.get_handler_principal(self)
        allowed_brands = list(
            principal.allowed_entity_names(["spatialops", "slcreations", "defiant_fungi", "it_whitelabel"])
        )
        self._send_json(
            200,
            {
                "templates": list_typst_templates(),
                "brands": allowed_brands,
            },
            send_body=send_body,
        )
        return

    if path == "/api/state":
        ok_state, _tenant_id, state, _ = _load_authorized_matter_state(
            self, qs, matter_id, send_body=send_body
        )
        if not ok_state:
            return
        self._send_json(200, state, send_body=send_body)
        return

    if path == "/api/stage03m1/quote":
        ok_state, tenant_id, state = _load_authorized_matter_projection(
            self, qs, matter_id, db.get_quote_state, send_body=send_body
        )
        if not ok_state:
            return
        self._send_json(
            200,
            {
                "tenant_id": tenant_id,
                "matter_id": state["matter_id"],
                "entity": state["entity"],
                "pricing_tier": state["pricing_tier"],
                "overhead_floor_usd": state["overhead_floor_usd"],
                "line_items": state.get("quote_line_items") or [],
                "commercial": {
                    "tax_rate_pct": state.get("tax_rate_pct", 0.0),
                    "tax_exempt": state.get("tax_exempt", False),
                    "deposit_type": state.get("deposit_type", "percent"),
                    "deposit_value": state.get("deposit_value", 0.0),
                    "payment_terms": state.get("payment_terms", "Net 15"),
                    "issue_date": state.get("issue_date", ""),
                    "due_date": state.get("due_date", ""),
                    "client_name": state.get("client_name", ""),
                    "client_company": state.get("client_company", ""),
                    "client_email": state.get("client_email", ""),
                    "client_address": state.get("client_address", ""),
                },
                "totals": state.get("quote_totals") or {},
            },
            send_body=send_body,
        )
        return

    if path == "/api/brand":
        principal = db.get_handler_principal(self)
        headers = getattr(self, "headers", None)
        raw_slug = db.get_header_ci(headers, "X-Tenant-Slug").lower() if headers is not None else ""
        if not principal.is_admin():
            bound_tid = str(principal.tenant_id or "").strip()
            if not bound_tid:
                self._send_json(
                    403,
                    {"error": "FORBIDDEN_TENANT_SCOPE", "message": "Authenticated principal is missing a tenant scope."},
                    send_body=send_body,
                )
                return
            slug_candidates: list[str] = []
            if raw_slug:
                slug_candidates.append(raw_slug)
            if qs.get("tenant_slug") and str(qs["tenant_slug"][0] or "").strip():
                slug_candidates.append(str(qs["tenant_slug"][0]).strip())
            tid_candidates: list[str] = []
            if qs.get("tenant_id") and str(qs["tenant_id"][0] or "").strip():
                tid_candidates.append(str(qs["tenant_id"][0]).strip())
            if headers is not None:
                for hname in ("X-FlightDeck-Tenant", "X-Tenant-Id", "X-FlightDeck-Tenant-Id"):
                    hval = db.get_header_ci(headers, hname)
                    if hval:
                        tid_candidates.append(hval)
            slug_mismatch = any(not matches_principal_tenant_slug(cand, bound_tid) for cand in slug_candidates)
            tid_mismatch = any(cand.lower() != bound_tid.lower() for cand in tid_candidates)
            if slug_mismatch or tid_mismatch:
                self._send_json(
                    403,
                    {
                        "error": "FORBIDDEN_TENANT_SCOPE",
                        "message": "Requested tenant does not match authenticated tenant.",
                        "tenant_id": bound_tid,
                    },
                    send_body=send_body,
                )
                return
        if not raw_slug:
            self._send_json(404, {"error": "tenant_not_configured"}, send_body=send_body)
            return
        try:
            brand = branding.load_brand("it_whitelabel", white_label=True, tenant_slug=raw_slug)
        except (ValueError, LookupError):
            self._send_json(404, {"error": "tenant_not_found", "tenant_slug": raw_slug}, send_body=send_body)
            return
        safe_payload = {
            "subdomain_slug": raw_slug,
            "entity": brand["entity"],
            "white_label": True,
            "display_name": brand["display_name"],
            "tagline": brand["tagline"],
            "issuer_line": brand["issuer_line"],
            "primary": brand["primary"],
            "background": brand["background"],
            "accent": brand["accent"],
            "panel": brand["panel"],
            "masthead_text": brand["masthead_text"],
            "rule": brand["rule"],
            "muted": brand["muted"],
            "text": brand["text"],
            "font_heading": brand["font_heading"],
            "font_body": brand["font_body"],
            "font_mono": brand["font_mono"],
            "font_caption": brand["font_caption"],
        }
        self._send_json(200, safe_payload, send_body=send_body)
        return
    if path == "/api/stage02/files":
        ok_state, tenant_id, state = _load_authorized_matter_projection(
            self, qs, matter_id, db.get_matter_identity, send_body=send_body
        )
        if not ok_state:
            return
        is_admin = db.get_handler_principal(self).is_admin()
        if not state.get("matter_id"):
            empty_payload: dict[str, Any] = {
                "empty": True,
                "tenant_id": db.get_current_tenant_id(),
                "matter_id": None,
                "files": [],
            }
            if is_admin:
                empty_payload["host_folder"] = ""
            self._send_json(
                200,
                empty_payload,
                send_body=send_body,
            )
            return
        mid = _validate_active_matter_id(self, state, send_body=send_body)
        if mid is None:
            return
        prefix = doc_helpers.matter_prefix(mid, tenant_id=tenant_id)
        files_payload: dict[str, Any] = {
            "empty": False,
            "tenant_id": tenant_id,
            "matter_id": mid,
            "storage_prefix": prefix,
            "files": doc_helpers.list_matter_objects(mid, tenant_id=tenant_id),
        }
        if is_admin:
            files_payload["host_folder"] = (
                f"s3://{doc_helpers.s3_bucket()}/{prefix}"
                if doc_helpers.is_s3_enabled()
                else f"data/tenants/{tenant_id}/{safe_slug(mid)}"
            )
        self._send_json(
            200,
            files_payload,
            send_body=send_body,
        )
        return

    if path == "/api/stage02/file":
        ok_state, tenant_id, state = _load_authorized_matter_projection(
            self, qs, matter_id, db.get_matter_identity, send_body=send_body
        )
        if not ok_state:
            return
        if not state.get("matter_id"):
            self._send_json(404, {"error": "no_active_matter"}, send_body=send_body)
            return
        mid = _validate_active_matter_id(self, state, send_body=send_body)
        if mid is None:
            return
        raw_name = (qs.get("name", [""])[0] or "").strip()
        if (
            not raw_name
            or raw_name in (".", "..")
            or any(ch in raw_name for ch in ("/", "\\", "\r", "\n", "\x00"))
            or ".." in raw_name
        ):
            self._send_json(400, {"error": "invalid filename"}, send_body=send_body)
            return
        req_name = os.path.basename(raw_name)
        if not req_name or req_name != raw_name or req_name in (".", ".."):
            self._send_json(400, {"error": "invalid filename"}, send_body=send_body)
            return
        if is_blocked_db_file(req_name):
            self._send_json(403, {"error": "forbidden_file_type", "name": req_name}, send_body=send_body)
            return
        file_bytes: bytes | None
        try:
            file_bytes = doc_helpers.get_matter_bytes(mid, req_name, tenant_id=tenant_id)
        except ValueError:
            file_bytes = None
        if file_bytes is None:
            self._send_json(404, {"error": "file not found", "name": req_name}, send_body=send_body)
            return
        if qs.get("raw", ["0"])[0] == "1":
            text = file_bytes.decode("utf-8", errors="replace")
            self._send_json(
                200,
                {"name": req_name, "content": text, "bytes": len(file_bytes)},
                send_body=send_body,
            )
            return
        ext = os.path.splitext(req_name)[1].lower()
        ctype = MIME_MAP.get(ext, "application/octet-stream")
        safe_inline_exts = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".svg", ".txt", ".md", ".csv", ".json"}
        force_download = qs.get("download", ["0"])[0] == "1" or ext not in safe_inline_exts
        disp = "attachment" if force_download else "inline"
        if ctype == "image/svg+xml":
            csp = "sandbox; default-src 'none'"
        elif ext == ".pdf":
            csp = "default-src 'self'; script-src 'none'; object-src 'self'; frame-ancestors 'self'"
        else:
            csp = "sandbox"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Disposition", _format_content_disposition(disp, req_name, fallback="download"))
        self.send_header("X-Content-Type-Options", "nosniff")
        if ext == ".pdf":
            self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Content-Security-Policy", csp)
        self.send_header("Content-Length", str(len(file_bytes)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            self.wfile.write(file_bytes)
        return

    if path == "/api/stage05/bundle":
        import zipfile

        def _check_bundle_in_lock(tid: str, st: dict[str, Any]) -> tuple[bool, str | None]:
            if not st.get("matter_id"):
                self._send_json(404, {"error": "no_active_matter", "tenant_id": tid}, send_body=send_body)
                return False, None
            valid_mid = _validate_active_matter_id(self, st, send_body=send_body)
            if valid_mid is None:
                return False, None
            ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                "GET /api/stage05/bundle", st, matter_id=valid_mid
            )
            if not ok_guard:
                self._send_json(guard_code, guard_err, send_body=send_body)
                return False, None
            return True, valid_mid

        ok_state, tenant_id, state, mid = _load_authorized_matter_state(
            self,
            qs,
            matter_id,
            send_body=send_body,
            after_load_in_lock=_check_bundle_in_lock,
        )
        if not ok_state or mid is None:
            return
        ok_art, art_code, art_payload = stage_guards.check_route_artifact_preconditions(
            "GET /api/stage05/bundle", state, tenant_id=tenant_id, matter_id=mid
        )
        if not ok_art:
            self._send_json(art_code, art_payload, send_body=send_body)
            return
        verified_pdfs: list[dict[str, Any]] = list(art_payload.get("pdf_verifications") or [])
        verified_pdf_by_name: dict[str, dict[str, Any]] = {
            str(rec["name"]): rec for rec in verified_pdfs if rec.get("name")
        }
        slug = safe_slug(mid)
        rev = str(state.get("revision") or "v1.1")
        if "flat_objects" in art_payload and art_payload["flat_objects"] is not None:
            flat_objects = list(art_payload["flat_objects"])
        else:
            flat_objects = doc_helpers.list_matter_objects(mid, tenant_id=tenant_id)
        site_objects = doc_helpers.list_matter_site_objects(mid, tenant_id=tenant_id)

        site_manifest_pat = re.compile(
            rf"^{re.escape(mid)}_StaticSite_(v\d+(?:\.\d+)?)\.site_manifest\.json$"
        )
        site_objects_by_rev: dict[str, dict[str, dict[str, Any]]] = {}
        for s_item in site_objects:
            s_rev = str(s_item.get("revision") or "")
            s_rel = str(s_item.get("relpath") or "")
            if s_rev and s_rel:
                site_objects_by_rev.setdefault(s_rev, {})[s_rel] = s_item

        manifest_revs: set[str] = set()
        for f_item in flat_objects:
            fname = str(f_item.get("name") or "")
            m_site = site_manifest_pat.match(fname)
            if m_site:
                manifest_revs.add(m_site.group(1))

        def _fail_site_integrity(detail: str, site_rev: str) -> None:
            self._send_json(
                409,
                {
                    "error": "site_integrity_error",
                    "detail": detail,
                    "tenant_id": tenant_id,
                    "matter_id": mid,
                    "revision": site_rev,
                },
                send_body=send_body,
            )

        all_site_revs = sorted(set(site_objects_by_rev.keys()) | manifest_revs)
        s3_mode = doc_helpers.is_s3_enabled()
        bundle_max_workers = 8
        bundle_batch_size = 8
        spool_max_bytes = 256 * 1024
        stream_chunk_bytes = 65536

        if s3_mode:
            doc_helpers.ensure_s3_bucket()

        cached_flat_bytes: dict[str, bytes] = {}
        cached_flat_sha256: dict[str, str] = {}
        for rec in verified_pdfs:
            sc_name = rec.get("sidecar")
            sc_raw = rec.get("sidecar_data")
            if not isinstance(sc_raw, (bytes, bytearray)):
                sc_raw = rec.get("meta_data")
            if sc_name and isinstance(sc_raw, (bytes, bytearray)):
                sc_key = str(sc_name)
                cached_flat_bytes[sc_key] = bytes(sc_raw)
                sc_sha = rec.get("sidecar_sha256")
                if isinstance(sc_sha, str) and sc_sha:
                    cached_flat_sha256[sc_key] = sc_sha
        manifest_names_by_rev = {
            site_rev: doc_helpers.site_manifest_filename(mid, site_rev)
            for site_rev in all_site_revs
        }
        if s3_mode and len(all_site_revs) > 1:
            with ThreadPoolExecutor(max_workers=min(bundle_max_workers, len(all_site_revs))) as manifest_pool:
                fetched_manifests = list(
                    manifest_pool.map(
                        lambda sr: doc_helpers.get_matter_bytes(mid, manifest_names_by_rev[sr], tenant_id=tenant_id),
                        all_site_revs,
                    )
                )
        else:
            fetched_manifests = [
                doc_helpers.get_matter_bytes(mid, manifest_names_by_rev[sr], tenant_id=tenant_id)
                for sr in all_site_revs
            ]

        validated_site_plans: list[tuple[str, list[tuple[str, str, int]]]] = []
        for site_rev, raw_site_manifest in zip(all_site_revs, fetched_manifests, strict=True):
            manifest_fname = manifest_names_by_rev[site_rev]
            if raw_site_manifest is None:
                _fail_site_integrity(f"Missing site manifest: {manifest_fname}", site_rev)
                return
            cached_flat_bytes[manifest_fname] = raw_site_manifest
            try:
                site_manifest = json.loads(raw_site_manifest.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                _fail_site_integrity(f"Corrupt site manifest {manifest_fname}: {exc}", site_rev)
                return
            if (
                not isinstance(site_manifest, dict)
                or site_manifest.get("tenant_id") != tenant_id
                or site_manifest.get("matter_id") != mid
                or site_manifest.get("revision") != site_rev
                or not isinstance(site_manifest.get("files"), list)
            ):
                _fail_site_integrity(f"Site manifest metadata mismatch in {manifest_fname}", site_rev)
                return

            expected_by_path: dict[str, tuple[str, int]] = {}
            for entry in site_manifest["files"]:
                if not isinstance(entry, dict):
                    _fail_site_integrity(f"Malformed file entry in {manifest_fname}", site_rev)
                    return
                raw_rel = entry.get("path")
                exp_sha = entry.get("sha256")
                exp_bytes = entry.get("bytes")
                if (
                    not isinstance(raw_rel, str)
                    or not isinstance(exp_sha, str)
                    or isinstance(exp_bytes, bool)
                    or not isinstance(exp_bytes, int)
                    or exp_bytes < 0
                ):
                    _fail_site_integrity(f"Invalid file entry fields in {manifest_fname}", site_rev)
                    return
                try:
                    clean_rel = doc_helpers._validate_site_relpath(raw_rel)
                except ValueError as exc:
                    _fail_site_integrity(f"Invalid site relpath in {manifest_fname}: {exc}", site_rev)
                    return
                if clean_rel in expected_by_path:
                    _fail_site_integrity(f"Duplicate site relpath in {manifest_fname}: {clean_rel}", site_rev)
                    return
                expected_by_path[clean_rel] = (exp_sha.lower(), exp_bytes)

            actual_paths = set(site_objects_by_rev.get(site_rev, {}).keys())
            extra_paths = sorted(actual_paths - set(expected_by_path.keys()))
            if extra_paths:
                _fail_site_integrity(
                    f"Unmanifested site file(s) under site/{site_rev}/: {extra_paths[0]}",
                    site_rev,
                )
                return

            validated_site_plans.append(
                (
                    site_rev,
                    [
                        (clean_rel, expected_by_path[clean_rel][0], expected_by_path[clean_rel][1])
                        for clean_rel in sorted(expected_by_path.keys())
                    ],
                )
            )

        def _fail_bundle_integrity(
            error_code: str,
            detail: str,
            *,
            extra: dict[str, Any] | None = None,
        ) -> None:
            payload: dict[str, Any] = {
                "error": error_code,
                "detail": detail,
                "message": detail,
                "tenant_id": tenant_id,
                "matter_id": mid,
                "revision": rev,
            }
            if extra:
                payload.update(extra)
            self._send_json(409, payload, send_body=send_body)

        flat_candidates = [
            item
            for item in flat_objects
            if (fname := str(item.get("name") or "")) and not is_blocked_db_file(fname)
        ]

        def _fetch_flat_object(fname: str) -> tuple[bytes | None, Exception | None]:
            try:
                return doc_helpers.get_matter_bytes(mid, fname, tenant_id=tenant_id), None
            except Exception as exc:
                print(
                    f"[flightdeck-stage05] Failed reading flat deliverable {tenant_id}/{mid}/{fname}: "
                    f"{type(exc).__name__}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
                return None, exc

        def _fetch_site_object(site_rev: str, clean_rel: str) -> tuple[bytes | None, ValueError | None]:
            try:
                return (
                    doc_helpers.get_matter_site_file(mid, site_rev, clean_rel, tenant_id=tenant_id),
                    None,
                )
            except ValueError as exc:
                return None, exc

        spool = tempfile.SpooledTemporaryFile(max_size=spool_max_bytes)
        bundle_pool: ThreadPoolExecutor | None = (
            ThreadPoolExecutor(max_workers=bundle_max_workers) if s3_mode else None
        )
        try:
            def _iter_bounded(
                items: list[Any],
                worker: Any,
            ) -> Any:
                if bundle_pool is None or len(items) <= 1:
                    for it_item in items:
                        yield it_item, worker(it_item)
                    return
                pending: deque[tuple[Any, Future[Any]]] = deque()
                it = iter(items)
                try:
                    for _ in range(bundle_batch_size):
                        try:
                            nxt = next(it)
                        except StopIteration:
                            break
                        pending.append((nxt, bundle_pool.submit(worker, nxt)))
                    while pending:
                        cur_item, fut = pending.popleft()
                        res = fut.result()
                        try:
                            nxt = next(it)
                        except StopIteration:
                            pass
                        else:
                            pending.append((nxt, bundle_pool.submit(worker, nxt)))
                        yield cur_item, res
                finally:
                    for _rem_item, rem_fut in pending:
                        rem_fut.cancel()

            def _fetch_flat_item(item: dict[str, Any]) -> tuple[bytes | None, Exception | None]:
                fname = str(item.get("name") or "")
                if fname in cached_flat_bytes or fname.lower().endswith(".pdf"):
                    return None, None
                return _fetch_flat_object(fname)

            included: list[str] = []
            file_entries: list[dict[str, Any]] = []
            pdf_manifest_verifications: list[dict[str, Any]] = []
            flat_by_name: dict[str, tuple[bytes, str]] = {}
            flat_by_arc: dict[str, tuple[bytes, str]] = {}
            with zipfile.ZipFile(spool, "w", zipfile.ZIP_DEFLATED) as zf:
                for item, (fetched_data, fetch_err) in _iter_bounded(flat_candidates, _fetch_flat_item):
                    fname = str(item.get("name") or "")
                    arc = fname if item.get("scope") == "root" else f"deliverables/{fname}"
                    data: bytes | None
                    if fname.lower().endswith(".pdf"):
                        pdf_rec = verified_pdf_by_name.get(fname)
                        if pdf_rec is None:
                            self._send_json(
                                409,
                                {
                                    "error": "PDF_INTEGRITY_FAILED",
                                    "message": f"PDF sidecar verification failed for {fname}: unverified PDF detected during bundling",
                                    "matter_id": mid,
                                    "tenant_id": tenant_id,
                                    "pdf_file": fname,
                                    "sidecar": None,
                                    "detail": f"Unverified PDF detected during bundling: {fname}",
                                    "blocking_gate": {
                                        "stage": "05",
                                        "verdict": "PDF_INTEGRITY_FAILED",
                                        "required": "valid .meta.json sidecar with matching SHA-256 and metadata",
                                        "pdf_file": fname,
                                    },
                                },
                                send_body=send_body,
                            )
                            return
                        data = pdf_rec["data"]
                        file_sha = str(pdf_rec["pdf_sha256"])
                        pdf_manifest_verifications.append(
                            {
                                "path": arc,
                                "sidecar": pdf_rec["sidecar"],
                                "pdf_sha256": file_sha,
                                "pdf_bytes": int(pdf_rec["pdf_bytes"]),
                                "brand": pdf_rec["brand"],
                                "typst_version": pdf_rec["typst_version"],
                                "verified": True,
                            }
                        )
                    else:
                        if fname in cached_flat_bytes:
                            data = cached_flat_bytes.pop(fname)
                            file_sha = cached_flat_sha256.pop(fname, "") or hashlib.sha256(data).hexdigest()
                        else:
                            if fetch_err is not None:
                                _fail_bundle_integrity(
                                    "bundle_integrity_error",
                                    f"Failed to read flat deliverable {fname}: {fetch_err}",
                                    extra={"file": fname},
                                )
                                return
                            data = fetched_data
                            if data is None:
                                _fail_bundle_integrity(
                                    "bundle_integrity_error",
                                    f"Missing or unreadable flat deliverable: {fname}",
                                    extra={"file": fname},
                                )
                                return
                            file_sha = hashlib.sha256(data).hexdigest()
                    assert data is not None
                    flat_by_name[fname] = (data, file_sha)
                    flat_by_arc[arc] = (data, file_sha)
                    zf.writestr(arc, data)
                    included.append(arc)
                    file_entries.append(
                        {
                            "path": arc,
                            "sha256": file_sha,
                            "bytes": len(data),
                        }
                    )

                try:
                    verified_sidecar_count = quality_gates.verify_pdf_sidecars(
                        mid,
                        tenant_id,
                        flat_by_name,
                        pre_verified_pdfs=verified_pdfs,
                    )
                    catalog_manifest_present, verified_catalog_count = quality_gates.verify_catalog_manifest(
                        mid, tenant_id, flat_by_name, flat_by_arc
                    )
                    quality_flares = quality_gates.audit_matter_quality(
                        mid,
                        tenant_id=tenant_id,
                        flat_data_by_name={fname: data for fname, (data, _) in flat_by_name.items()},
                    )
                except quality_gates.BundleIntegrityError as exc:
                    _fail_bundle_integrity(exc.error_code, exc.detail, extra=exc.extra)
                    return

                if quality_flares:
                    first_flare = quality_flares[0]
                    _fail_bundle_integrity(
                        "quality_gate_failed",
                        f"Matter quality gate blocked release ({first_flare['kind']}): {first_flare['msg']}",
                        extra={"flares": quality_flares, "file": first_flare.get("file", "")},
                    )
                    return

                for site_rev, site_entries_plan in validated_site_plans:
                    for (clean_rel, exp_sha, exp_bytes), (site_data, val_err) in _iter_bounded(
                        site_entries_plan,
                        lambda spec, _sr=site_rev: _fetch_site_object(_sr, spec[0]),
                    ):
                        if val_err is not None:
                            _fail_site_integrity(
                                f"Invalid site file site/{site_rev}/{clean_rel}: {val_err}",
                                site_rev,
                            )
                            return
                        if site_data is None:
                            _fail_site_integrity(
                                f"Missing site file: site/{site_rev}/{clean_rel}",
                                site_rev,
                            )
                            return
                        actual_sha = hashlib.sha256(site_data).hexdigest()
                        if actual_sha != exp_sha or len(site_data) != exp_bytes:
                            _fail_site_integrity(
                                f"SHA-256 mismatch for site/{site_rev}/{clean_rel}",
                                site_rev,
                            )
                            return
                        arc = f"deliverables/site/{site_rev}/{clean_rel}"
                        zf.writestr(arc, site_data)
                        included.append(arc)
                        file_entries.append(
                            {
                                "path": arc,
                                "sha256": actual_sha,
                                "bytes": len(site_data),
                            }
                        )

                zf.writestr(
                    "release_bundle_manifest.json",
                    json.dumps(
                        {
                            "tenant_id": tenant_id,
                            "matter_id": mid,
                            "nickname": state.get("nickname", ""),
                            "revision": rev,
                            "entity": state.get("entity"),
                            "classification": "CLIENT-ISOLATED" if state.get("isolated") else "INTERNAL",
                            "frozen_release": bool(state.get("frozenRelease")),
                            "files": included,
                            "file_entries": file_entries,
                            "pdf_verifications": pdf_manifest_verifications,
                            "site_revisions": all_site_revs,
                            "verified_sidecar_count": verified_sidecar_count,
                            "verified_catalog_count": verified_catalog_count,
                            "catalog_manifest_present": catalog_manifest_present,
                            "quality_gate_passed": True,
                            "sha256_verified": True,
                            "generated_at": db.utc_now(),
                        },
                        indent=2,
                    ),
                )

            spool.seek(0, os.SEEK_END)
            content_length = spool.tell()
            spool.seek(0)
            safe_rev = sanitize_content_disposition_filename(rev, fallback="v1.1")
            bundle_filename = f"{slug}_release_bundle_{safe_rev}.zip"
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header(
                "Content-Disposition",
                _format_content_disposition("attachment", bundle_filename, fallback=f"{slug}_release_bundle_v1.1.zip"),
            )
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(content_length))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if send_body:
                while True:
                    chunk = spool.read(stream_chunk_bytes)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        finally:
            if bundle_pool is not None:
                bundle_pool.shutdown(wait=True, cancel_futures=True)
            spool.close()
        return

    if routes_branding.handle_get_branding(self, path, qs, send_body=send_body):
        return

    self._send_json(404, {"error": "not_found", "path": path}, send_body=send_body)

def _is_whitelabel_env_enabled() -> bool:
    """Return True if global white-label mode is enabled via env."""
    raw = str(os.environ.get("FLIGHTDECK_WHITELABEL_MODE", "")).strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _extract_tenant_id(handler: Any, qs: dict[str, list[str]], body: dict[str, Any] | None = None) -> str:
    """Resolve tenant_id bound to principal.tenant_id for non-admins (403 on conflict)."""
    principal = db.get_handler_principal(handler)
    headers = getattr(handler, "headers", None)

    if not principal.is_admin():
        bound_raw = str(principal.tenant_id or "").strip()
        if not bound_raw:
            raise PermissionError("Authenticated principal is missing a tenant scope.")
        bound_tid = db.validate_tenant_id(bound_raw)
        tid_candidates: list[str] = []
        slug_candidates: list[str] = []
        if qs:
            if qs.get("tenant_id") and str(qs["tenant_id"][0] or "").strip():
                tid_candidates.append(str(qs["tenant_id"][0]).strip())
            if qs.get("tenant_slug") and str(qs["tenant_slug"][0] or "").strip():
                slug_candidates.append(str(qs["tenant_slug"][0]).strip())
        if headers is not None:
            for hname in ("X-FlightDeck-Tenant", "X-Tenant-Id", "X-FlightDeck-Tenant-Id"):
                hval = db.get_header_ci(headers, hname)
                if hval:
                    tid_candidates.append(hval)
            slug_hdr = db.get_header_ci(headers, "X-Tenant-Slug")
            if slug_hdr:
                slug_candidates.append(slug_hdr)
        if isinstance(body, dict):
            tid_val = body.get("tenant_id")
            if tid_val is not None and str(tid_val).strip():
                tid_candidates.append(str(tid_val).strip())
            for bkey in ("slug", "tenant_slug"):
                bval = body.get(bkey)
                if bval is not None and str(bval).strip():
                    slug_candidates.append(str(bval).strip())
        for cand in tid_candidates:
            if cand.lower() != bound_tid.lower():
                raise PermissionError(
                    f"Requested tenant {cand!r} does not match authenticated tenant {bound_tid!r}."
                )
        for cand in slug_candidates:
            if not matches_principal_tenant_slug(cand, bound_tid):
                raise PermissionError(
                    f"Requested tenant {cand!r} does not match authenticated tenant {bound_tid!r}."
                )
        return bound_tid

    raw = None
    if qs and qs.get("tenant_id"):
        raw = qs["tenant_id"][0]
    if not raw and headers is not None:
        raw = db.get_header_ci(headers, "X-FlightDeck-Tenant") or db.get_header_ci(headers, "X-Tenant-Id")
    if not raw and isinstance(body, dict):
        raw = body.get("tenant_id")
    if not raw:
        raw = os.environ.get("FLIGHTDECK_DEFAULT_TENANT", "default")
    return db.validate_tenant_id(str(raw))


def _find_parent_brand_fields(payload: dict[str, Any]) -> list[str]:
    """Return field names whose string values contain forbidden parent-brand marks."""
    bad: list[str] = []
    for key in ("display_name", "tagline", "issuer_line", "logo_path"):
        val = payload.get(key)
        if isinstance(val, str) and branding.contains_parent_brand(val):
            bad.append(key)
    return bad


def _resolve_canonical_brand_slug(tenant_id: str) -> str:
    """Return the bare canonical subdomain slug for FieldIT tenant IDs, or tenant_id unchanged."""
    return extract_canonical_tenant_slug(tenant_id) or tenant_id


def _resolve_tenant_logo_for_brand(logo_rel: str, tenant_id: str, canonical_slug: str) -> str:
    """Resolve a tenant logo path under canonical_slug first, falling back to tenant_id."""
    resolved = branding.resolve_tenant_logo_path(logo_rel, tenant_id=canonical_slug)
    if not resolved and canonical_slug != tenant_id:
        resolved = branding.resolve_tenant_logo_path(logo_rel, tenant_id=tenant_id)
    return resolved


def _build_brand_payload(tenant_id: str, record: dict[str, Any] | None) -> dict[str, Any]:
    """Build the GET /api/tenant/brand JSON response payload."""
    canonical_slug = _resolve_canonical_brand_slug(tenant_id)
    base = branding.load_static_brand_defaults("it_whitelabel")
    configured = record is not None
    if record is not None:
        merged = dict(base)
        for key in base:
            if key in record and record[key] is not None:
                merged[key] = record[key]
        updated_at = record.get("updated_at")
    else:
        merged = dict(base)
        updated_at = None

    has_logo = bool(_resolve_tenant_logo_for_brand(merged.get("logo_path", ""), tenant_id, canonical_slug))
    logo_url = f"/api/tenant/brand/logo?tenant_id={urllib.parse.quote(tenant_id)}" if has_logo else ""
    white_label = configured or _is_whitelabel_env_enabled()

    resp: dict[str, Any] = dict(merged)
    resp.update(
        {
            "tenant_id": tenant_id,
            "configured": configured,
            "white_label": white_label,
            "has_logo": has_logo,
            "logo_url": logo_url,
            "updated_at": updated_at,
        }
    )
    return resp


def _parse_raw_or_multipart_logo(
    handler: Any,
    qs: dict[str, list[str]],
) -> tuple[str | None, str | None, bytes | None, tuple[int, dict[str, Any]] | None]:
    """Parse raw image/* or multipart/form-data logo upload."""
    content_type = str(handler.headers.get("Content-Type") or "").strip()
    media_type = content_type.split(";", 1)[0].strip().lower()
    raw_len = handler.headers.get("Content-Length")
    try:
        length = int(raw_len or "0")
    except ValueError:
        return None, None, None, (400, {"error": "invalid_content_length"})
    if length <= 0:
        return None, None, None, (400, {"error": "empty_upload"})
    if length > MAX_TENANT_LOGO_BYTES + 65536:
        return None, None, None, (413, {"error": "logo_too_large", "max_bytes": MAX_TENANT_LOGO_BYTES})

    raw_bytes = handler.rfile.read(length)
    handler._body_consumed = True
    if media_type in _ALLOWED_LOGO_MIMES:
        filename = (qs.get("filename", [""])[0] or "").strip() or f"logo{_ALLOWED_LOGO_MIMES[media_type]}"
        return filename, media_type, raw_bytes, None

    if media_type == "multipart/form-data":
        header_block = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
        msg = BytesParser(policy=email_default_policy).parsebytes(header_block + raw_bytes)
        if not msg.is_multipart():
            return None, None, None, (400, {"error": "invalid_multipart_payload"})
        for part in msg.iter_parts():
            disp = str(part.get("Content-Disposition") or "")
            if "filename=" in disp or part.get_filename():
                part_filename = part.get_filename() or "logo"
                part_ctype = str(part.get_content_type() or "").strip().lower()
                raw_part_payload = part.get_payload(decode=True)
                part_bytes = raw_part_payload if isinstance(raw_part_payload, bytes) else b""
                return part_filename, part_ctype, part_bytes, None
        return None, None, None, (400, {"error": "missing_logo_file_part"})

    return None, None, None, (
        415,
        {
            "error": "unsupported_media_type",
            "allowed": sorted(_ALLOWED_LOGO_MIMES.keys()),
        },
    )


def _parse_json_logo(
    body: dict[str, Any],
) -> tuple[str | None, str | None, bytes | None, tuple[int, dict[str, Any]] | None]:
    """Parse JSON logo upload ({filename, content_type, base64_data | content})."""
    filename = str(body.get("filename") or "logo").strip()
    media_type = str(body.get("content_type") or "").split(";", 1)[0].strip().lower()
    if not media_type:
        if filename.lower().endswith(".svg"):
            media_type = "image/svg+xml"
        elif filename.lower().endswith(".png"):
            media_type = "image/png"

    if "base64_data" in body and body["base64_data"] is not None:
        raw_b64 = str(body["base64_data"]).strip()
        if raw_b64.startswith("data:") and "," in raw_b64:
            header, raw_b64 = raw_b64.split(",", 1)
            if not media_type and ";" in header:
                media_type = header[5:].split(";", 1)[0].strip().lower()
        try:
            data = base64.b64decode(raw_b64, validate=True)
        except (binascii.Error, ValueError):
            return None, None, None, (400, {"error": "invalid_base64_logo"})
        return filename, media_type, data, None

    if "content" in body and body["content"] is not None:
        data = str(body["content"]).encode("utf-8")
        return filename, media_type or "image/svg+xml", data, None

    return None, None, None, (400, {"error": "missing_logo_data"})


def _try_publish_tenant_brand(tenant_slug: str) -> dict[str, Any]:
    """Publish a tenant's static Nginx bundle outside STATE_LOCK, logging and surfacing errors without failing saves."""
    slug = _resolve_canonical_brand_slug(tenant_slug)
    try:
        return brand_publisher.publish_tenant_brand(slug)
    except (LookupError, ValueError, OSError) as exc:
        _LOGGER.warning("Failed to publish tenant brand bundle for %r: %s", slug, exc)
        return {
            "status": "publish_failed",
            "published": False,
            "subdomain_slug": str(slug),
            "error": str(exc),
        }


def _validate_and_store_logo(
    tenant_id: str,
    filename: str,
    media_type: str,
    data: bytes,
) -> tuple[int, dict[str, Any]]:
    """Validate MIME, filename, size, magic bytes/SVG safety, and store under tenant assets dir."""
    if not filename or any(ch in filename for ch in ("/", "\\", "\x00", "\r", "\n")) or ".." in filename:
        return 400, {"error": "invalid_logo_filename"}

    if media_type not in _ALLOWED_LOGO_MIMES:
        return 415, {
            "error": "unsupported_logo_mime",
            "content_type": media_type,
            "allowed": sorted(_ALLOWED_LOGO_MIMES.keys()),
        }

    if not data:
        return 400, {"error": "empty_logo"}
    if len(data) > MAX_TENANT_LOGO_BYTES:
        return 413, {"error": "logo_too_large", "max_bytes": MAX_TENANT_LOGO_BYTES}

    ext = _ALLOWED_LOGO_MIMES[media_type]
    if media_type == "image/png":
        if not data.startswith(_PNG_MAGIC):
            return 400, {"error": "invalid_png_magic_bytes"}
    elif media_type == "image/svg+xml":
        try:
            svg_text = data.decode("utf-8")
        except UnicodeDecodeError:
            return 400, {"error": "invalid_svg_encoding"}
        try:
            clean_svg = branding.validate_and_sanitize_brand_svg(svg_text)
        except branding.ParentBrandInSvgError:
            return 422, {"error": "parent_brand_forbidden_in_logo"}
        except branding.UnsafeSvgContentError as exc:
            return 400, {"error": "unsafe_svg_content", "detail": str(exc)}
        data = clean_svg.encode("utf-8")

    canonical_slug = _resolve_canonical_brand_slug(tenant_id)
    assets_root = branding.get_tenant_assets_dir()
    os.makedirs(assets_root, exist_ok=True)
    tenant_dir = safe_join(assets_root, canonical_slug)
    os.makedirs(tenant_dir, exist_ok=True)

    target_name = f"logo{ext}"
    target_path = safe_join(tenant_dir, target_name)

    for other_ext in (".png", ".svg"):
        if other_ext != ext:
            other_path = safe_join(tenant_dir, f"logo{other_ext}")
            if os.path.isfile(other_path):
                os.remove(other_path)

    with open(target_path, "wb") as fh:
        fh.write(data)

    rel_logo_path = f"{canonical_slug}/{target_name}"
    with STATE_LOCK:
        existing = db.get_tenant_brand(canonical_slug)
        if existing is None:
            defaults = branding.load_static_brand_defaults("it_whitelabel")
            defaults["logo_path"] = rel_logo_path
            branding.validate_brand_config(defaults, source=f"tenant:{canonical_slug}")
            record = db.upsert_tenant_brand(
                canonical_slug,
                defaults,
                logo_mime=media_type,
                tenant_id=tenant_id,
            )
        elif existing.get("subdomain_slug") != canonical_slug or (
            db.is_postgres_enabled() and str(existing.get("tenant_id") or "").strip() != canonical_slug
        ):
            updated_cfg = dict(existing)
            updated_cfg["logo_path"] = rel_logo_path
            eff_tid = str(existing.get("tenant_id") or tenant_id).strip() or tenant_id
            record = db.upsert_tenant_brand(
                canonical_slug,
                updated_cfg,
                logo_mime=media_type,
                tenant_id=eff_tid,
            )
        else:
            record = db.update_tenant_brand_logo(canonical_slug, rel_logo_path, media_type)

    pub_info = _try_publish_tenant_brand(canonical_slug)
    payload = _build_brand_payload(tenant_id, record)
    payload["ok"] = True
    payload["bytes"] = len(data)
    payload["content_type"] = media_type
    payload["publish_status"] = pub_info["status"]
    payload["publish"] = pub_info
    return 200, payload


def handle_get_tenant_brand(self: Any, path: str, qs: dict[str, list[str]], send_body: bool = True) -> bool:
    """Handle GET /api/tenant/brand, /api/tenant/brand/logo, and /api/tenant/manifest."""
    if path not in ("/api/tenant/brand", "/api/tenant/brand/logo", "/api/tenant/manifest"):
        return False

    try:
        tenant_id = _extract_tenant_id(self, qs)
    except PermissionError as exc:
        self._send_json(403, {"error": "FORBIDDEN_TENANT_SCOPE", "message": str(exc)}, send_body=send_body)
        return True
    except ValueError as exc:
        self._send_json(400, {"error": "invalid_tenant_id", "detail": str(exc)}, send_body=send_body)
        return True

    canonical_slug = _resolve_canonical_brand_slug(tenant_id)

    if path == "/api/tenant/brand":
        with STATE_LOCK:
            record = db.get_tenant_brand(canonical_slug)
        self._send_json(200, _build_brand_payload(tenant_id, record), send_body=send_body)
        return True

    if path == "/api/tenant/brand/logo":
        with STATE_LOCK:
            record = db.get_tenant_brand(canonical_slug)
        logo_rel = record.get("logo_path", "") if record else ""
        logo_path = _resolve_tenant_logo_for_brand(logo_rel, tenant_id, canonical_slug)
        if not logo_path or not os.path.isfile(logo_path):
            self._send_json(404, {"error": "tenant_logo_not_found", "tenant_id": tenant_id}, send_body=send_body)
            return True
        ext = os.path.splitext(logo_path)[1].lower()
        ctype = "image/svg+xml" if ext == ".svg" else "image/png"
        with open(logo_path, "rb") as fh:
            raw = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("X-Content-Type-Options", "nosniff")
        if ctype == "image/svg+xml":
            self.send_header("Content-Security-Policy", "sandbox; default-src 'none'")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            self.wfile.write(raw)
        return True

    # GET /api/tenant/manifest -> dynamic site.webmanifest
    with STATE_LOCK:
        record = db.get_tenant_brand(canonical_slug)
    brand_payload = _build_brand_payload(tenant_id, record)
    display_name = str(brand_payload.get("display_name") or "White-Label Operations")
    bg_color = str(brand_payload.get("background") or "#0F172A")
    icons: list[dict[str, Any]] = []
    if brand_payload.get("has_logo") and brand_payload.get("logo_url"):
        logo_rel = str(brand_payload.get("logo_path") or "")
        is_svg = logo_rel.lower().endswith(".svg")
        icons.append(
            {
                "src": brand_payload["logo_url"],
                "sizes": "any" if is_svg else "512x512",
                "type": "image/svg+xml" if is_svg else "image/png",
                "purpose": "any",
            }
        )
    manifest = {
        "name": f"{display_name} — Operations Portal",
        "short_name": display_name[:24],
        "start_url": "/",
        "display": "standalone",
        "background_color": bg_color,
        "theme_color": bg_color,
        "icons": icons,
    }
    raw = json.dumps(manifest, indent=2).encode("utf-8")
    self.send_response(200)
    self.send_header("Content-Type", "application/manifest+json; charset=utf-8")
    self.send_header("X-Content-Type-Options", "nosniff")
    self.send_header("Content-Length", str(len(raw)))
    self.send_header("Cache-Control", "no-store")
    self.end_headers()
    if send_body:
        self.wfile.write(raw)
    return True


def handle_put_tenant_brand(self: Any, path: str, qs: dict[str, list[str]], body: dict[str, Any]) -> bool:
    """Handle PUT /api/tenant/brand with strict path match, RBAC, schema validation, and parent-mark rejection."""
    if path != "/api/tenant/brand":
        return False

    if not db.require_write(self):
        return True

    try:
        tenant_id = _extract_tenant_id(self, qs, body)
    except PermissionError as exc:
        self._send_json(403, {"error": "FORBIDDEN_TENANT_SCOPE", "message": str(exc)})
        return True
    except ValueError as exc:
        self._send_json(400, {"error": "invalid_tenant_id", "detail": str(exc)})
        return True

    candidate = dict(body)
    candidate.pop("tenant_id", None)

    if candidate.get("entity") is None:
        candidate["entity"] = "it_whitelabel"
    if str(candidate.get("entity")) != "it_whitelabel":
        self._send_json(
            422,
            {
                "error": "invalid_tenant_entity",
                "detail": "Tenant brand entity must be 'it_whitelabel'.",
            },
        )
        return True

    canonical_slug = _resolve_canonical_brand_slug(tenant_id)

    if "logo_path" not in candidate or candidate["logo_path"] is None:
        with STATE_LOCK:
            existing = db.get_tenant_brand(canonical_slug)
        candidate["logo_path"] = existing.get("logo_path", "") if existing else ""

    bad_fields = _find_parent_brand_fields(candidate)
    if bad_fields:
        self._send_json(
            422,
            {
                "error": "parent_brand_forbidden",
                "fields": bad_fields,
                "detail": "Tenant brand tokens must not contain parent-brand identifiers.",
            },
        )
        return True

    try:
        validated = branding.validate_brand_config(candidate, source=f"PUT /api/tenant/brand ({canonical_slug})")
        validated["logo_path"] = branding.validate_tenant_logo_path(
            canonical_slug,
            validated.get("logo_path", ""),
            source=f"PUT /api/tenant/brand ({canonical_slug})",
        )
    except ValueError as exc:
        self._send_json(422, {"error": "invalid_brand_config", "detail": str(exc)})
        return True

    with STATE_LOCK:
        saved = db.upsert_tenant_brand(canonical_slug, validated, tenant_id=tenant_id)

    pub_info = _try_publish_tenant_brand(canonical_slug)
    payload = _build_brand_payload(tenant_id, saved)
    payload["ok"] = True
    payload["publish_status"] = pub_info["status"]
    payload["publish"] = pub_info
    self._send_json(200, payload)
    return True


def handle_upload_tenant_logo(
    self: Any,
    path: str,
    qs: dict[str, list[str]],
    json_body: dict[str, Any] | None = None,
) -> None:
    """Handle POST/PUT /api/tenant/brand/logo (JSON base64/content, raw image/*, or multipart)."""
    if not db.require_write(self):
        return

    try:
        tenant_id = _extract_tenant_id(self, qs, json_body)
    except PermissionError as exc:
        self._send_json(403, {"error": "FORBIDDEN_TENANT_SCOPE", "message": str(exc)})
        return
    except ValueError as exc:
        self._send_json(400, {"error": "invalid_tenant_id", "detail": str(exc)})
        return

    if json_body is not None:
        filename, media_type, data, err = _parse_json_logo(json_body)
    else:
        filename, media_type, data, err = _parse_raw_or_multipart_logo(self, qs)

    if err is not None:
        self._send_json(err[0], err[1])
        return

    assert filename is not None and media_type is not None and data is not None
    status_code, resp = _validate_and_store_logo(tenant_id, filename, media_type, data)
    self._send_json(status_code, resp)


def _canonicalize_template_defaults_tenant_id(raw_tid: str) -> str:
    """Normalize a bare white-label slug to canonical tenant-fieldit-<slug>."""
    tid = db.validate_tenant_id(raw_tid)
    if tid in (db.DEFAULT_TENANT_ID, "spatialops-internal") or tid.startswith("tenant-"):
        return tid
    existing_brand = db.get_tenant_brand(tid)
    if existing_brand is not None:
        existing_tid = str(existing_brand.get("tenant_id") or "").strip()
        if existing_tid.startswith("tenant-"):
            return db.validate_tenant_id(existing_tid)
    return db.validate_tenant_id(f"{db.FIELDIT_TENANT_ID_PREFIX}{tid}")


def _resolve_verified_template_defaults_tenant(
    self: Any,
    qs: dict[str, list[str]],
    body: dict[str, Any] | None = None,
    *,
    send_body: bool = True,
) -> str | None:
    """Resolve tenant_id using server-verified principal scope, rejecting cross-tenant access with 403."""
    principal = db.get_handler_principal(self)
    explicit_candidates: list[str] = []
    if qs and qs.get("tenant_id"):
        q_tid = str(qs["tenant_id"][0] or "").strip()
        if q_tid:
            explicit_candidates.append(q_tid)
    headers = getattr(self, "headers", None)
    if headers is not None:
        h_tid = str(headers.get("X-Tenant-Id") or headers.get("x-tenant-id") or "").strip()
        if h_tid:
            explicit_candidates.append(h_tid)
    if isinstance(body, dict) and body.get("tenant_id") is not None:
        b_tid = str(body.get("tenant_id") or "").strip()
        if b_tid:
            explicit_candidates.append(b_tid)

    try:
        validated_explicit = [db.validate_tenant_id(c) for c in explicit_candidates]
    except ValueError as exc:
        self._send_json(400, {"error": "invalid_tenant_id", "detail": str(exc)}, send_body=send_body)
        return None

    if not principal.is_admin():
        if not principal.tenant_id:
            self._send_json(
                403,
                {"error": "FORBIDDEN_TENANT_SCOPE", "message": "Authenticated principal has no tenant scope."},
                send_body=send_body,
            )
            return None
        scoped_tid = db.validate_tenant_id(principal.tenant_id)
        for cand in validated_explicit:
            if not matches_principal_tenant_slug(cand, scoped_tid):
                self._send_json(
                    403,
                    {
                        "error": "FORBIDDEN_TENANT_SCOPE",
                        "message": "Requested tenant_id does not match authenticated tenant.",
                    },
                    send_body=send_body,
                )
                return None
        return scoped_tid

    if validated_explicit:
        canonical_explicit = [_canonicalize_template_defaults_tenant_id(c) for c in validated_explicit]
        if len(set(canonical_explicit)) > 1:
            self._send_json(
                403,
                {"error": "FORBIDDEN_TENANT_SCOPE", "message": "Conflicting tenant_id values in request."},
                send_body=send_body,
            )
            return None
        return canonical_explicit[0]

    try:
        return _canonicalize_template_defaults_tenant_id(db.get_current_tenant_id())
    except ValueError as exc:
        self._send_json(400, {"error": "missing_tenant_id", "detail": str(exc)}, send_body=send_body)
        return None


def _build_template_defaults_payload(tenant_id: str, record: dict[str, Any] | None) -> dict[str, Any]:
    if record is None:
        return {
            "tenant_id": tenant_id,
            "configured": False,
            "enabled_templates": [],
            "shared_defaults": {k: "" for k in doc_helpers.SHARED_DEFAULT_KEYS},
            "created_at": "",
            "updated_at": "",
        }
    shared = {k: str(record["shared_defaults"].get(k, "") or "") for k in doc_helpers.SHARED_DEFAULT_KEYS}
    return {
        "tenant_id": tenant_id,
        "configured": True,
        "enabled_templates": list(record["enabled_templates"]),
        "shared_defaults": shared,
        "created_at": record["created_at"],
        "updated_at": record["updated_at"],
    }


def handle_get_tenant_template_defaults(
    self: Any,
    path: str,
    qs: dict[str, list[str]],
    send_body: bool = True,
) -> bool:
    """Handle GET /api/tenant/template-defaults using server-verified tenant scope."""
    if path != "/api/tenant/template-defaults":
        return False

    tenant_id = _resolve_verified_template_defaults_tenant(self, qs, send_body=send_body)
    if tenant_id is None:
        return True

    with STATE_LOCK:
        record = doc_helpers.get_tenant_shared_defaults_record(tenant_id)
    self._send_json(200, _build_template_defaults_payload(tenant_id, record), send_body=send_body)
    return True


def handle_put_tenant_template_defaults(
    self: Any,
    path: str,
    qs: dict[str, list[str]],
    body: dict[str, Any],
) -> bool:
    """Handle PUT /api/tenant/template-defaults with strict validation, parent-mark rejection, and tenant scope."""
    if path != "/api/tenant/template-defaults":
        return False

    if not db.require_write(self):
        return True

    tenant_id = _resolve_verified_template_defaults_tenant(self, qs, body=body)
    if tenant_id is None:
        return True

    raw_enabled = body.get("enabled_templates", [])
    if not isinstance(raw_enabled, list) or not all(isinstance(x, str) for x in raw_enabled):
        self._send_json(
            422,
            {
                "error": "invalid_enabled_templates",
                "detail": "enabled_templates must be a list of template names.",
            },
        )
        return True

    valid_names = {str(t.get("name") or "") for t in list_typst_templates()}
    unknown_names = sorted({x.strip() for x in raw_enabled if x.strip() not in valid_names})
    if unknown_names:
        self._send_json(
            422,
            {
                "error": "invalid_enabled_templates",
                "unknown_templates": unknown_names,
                "allowed_templates": sorted(valid_names),
                "detail": f"Unknown template name(s): {', '.join(unknown_names)}",
            },
        )
        return True

    deduped_enabled: list[str] = []
    seen: set[str] = set()
    for name in raw_enabled:
        clean = name.strip()
        if clean and clean not in seen:
            seen.add(clean)
            deduped_enabled.append(clean)

    raw_defaults = body.get("shared_defaults", {})
    if not isinstance(raw_defaults, dict):
        self._send_json(
            422,
            {
                "error": "invalid_shared_defaults",
                "detail": "shared_defaults must be a JSON object.",
            },
        )
        return True

    allowed_keys = set(doc_helpers.SHARED_DEFAULT_KEYS)
    unknown_keys = sorted(set(raw_defaults.keys()) - allowed_keys)
    if unknown_keys:
        self._send_json(
            422,
            {
                "error": "invalid_shared_defaults",
                "unknown_keys": unknown_keys,
                "allowed_keys": list(doc_helpers.SHARED_DEFAULT_KEYS),
                "detail": f"Unsupported shared_defaults key(s): {', '.join(unknown_keys)}",
            },
        )
        return True

    clean_defaults: dict[str, str] = {}
    bad_parent_fields: list[str] = []
    for key in doc_helpers.SHARED_DEFAULT_KEYS:
        val = raw_defaults.get(key, "")
        if val is None:
            val = ""
        if not isinstance(val, str):
            self._send_json(
                422,
                {
                    "error": "invalid_shared_defaults",
                    "field": key,
                    "detail": f"shared_defaults.{key} must be a string.",
                },
            )
            return True
        cleaned = doc_helpers.strip_forbidden_markers(val.replace("\x00", "")).strip()
        if cleaned and branding.contains_parent_brand(cleaned):
            bad_parent_fields.append(key)
        clean_defaults[key] = cleaned

    if bad_parent_fields:
        self._send_json(
            422,
            {
                "error": "parent_brand_forbidden",
                "fields": bad_parent_fields,
                "detail": "Tenant template defaults must not contain parent-brand identifiers.",
            },
        )
        return True

    with STATE_LOCK:
        saved = db.upsert_tenant_template_defaults(tenant_id, deduped_enabled, clean_defaults)

    payload = _build_template_defaults_payload(tenant_id, saved)
    payload["ok"] = True
    self._send_json(200, payload)
    return True
