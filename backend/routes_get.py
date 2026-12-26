"""Auto-split route handler module for SpatialOps Flightdeck API."""
from __future__ import annotations

import base64
import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
import shutil
import threading
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import branding
import db
import integrations
import ollama_helpers
import recursive_self_improve as rsi
from whitelabel import routes as routes_branding
from doc_helpers import (
    safe_slug, safe_slug_filename, tenant_dir, matter_dir, list_matter_files, list_typst_templates,
    typst_escape, typst_str, _inline_md_to_typst, md_to_typst,
    csv_bom_to_typst_table, strip_forbidden_markers, parse_discovery,
    fallback_discovery_questions, validate_matter_id, safe_join,
    is_blocked_db_file, matches_matter_root_file, sanitize_content_disposition_filename,
)

STATE_LOCK = db.STATE_LOCK
EDITABLE_EXTS = {".md", ".csv", ".scad", ".svg", ".txt", ".json", ".typ", ".py", ".xml", ".yaml", ".yml"}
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


def _resolve_tenant_or_400(self: Any, qs: Dict[str, List[str]], send_body: bool = True) -> Optional[str]:
    try:
        return db.resolve_request_tenant_id(self, query=qs)
    except ValueError as exc:
        err_code = str(exc).split(":", 1)[0]
        self._send_json(400, {"error": err_code, "message": str(exc)}, send_body=send_body)
        return None


def handle_get(self: Any, send_body: bool = True) -> None:
    parsed = urllib.parse.urlsplit(self.path)
    path = parsed.path
    qs = urllib.parse.parse_qs(parsed.query)
    raw_matter_id = qs.get("matter_id", [None])[0]
    matter_id: Optional[str] = None
    if raw_matter_id is not None and str(raw_matter_id).strip() != "":
        try:
            matter_id = validate_matter_id(raw_matter_id)
        except ValueError:
            self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(raw_matter_id)}, send_body=send_body)
            return

    if path == "/api/health":
        status = rsi.get_rsi_summary()
        db_ok = False
        db_detail = "ok"
        try:
            with db.get_conn() as conn:
                rows = conn.execute("PRAGMA quick_check;").fetchall()
            results = [str(r[0]).strip().lower() for r in rows] if rows else []
            if results == ["ok"]:
                db_ok = True
            else:
                db_detail = "; ".join(str(r[0]) for r in rows) if rows else "empty quick_check result"
        except Exception as exc:
            db_detail = str(exc)

        payload: Dict[str, Any] = {
            "status": "ok" if db_ok else "degraded",
            "service": "spatialops-flightdeck-api",
            "storage": "sqlite-wal",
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

    if path == "/api/rsi/status":
        if not db.require_admin(self, send_body=send_body):
            return
        with STATE_LOCK:
            status = rsi.get_rsi_status()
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
            tenant_id = _resolve_tenant_or_400(self, qs, send_body=send_body)
            if tenant_id is None:
                return
        else:
            tenant_id = db.INTERNAL_TENANT_ID
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, matter_id)
        except LookupError:
            self._send_json(
                404,
                {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": matter_id},
                send_body=send_body,
            )
            return
        status = rsi.get_rsi_summary()
        gates = state.get("gates") or {}
        self._send_json(
            200,
            {
                "tid": tenant_id,
                "mid": state["matter_id"],
                "nick": state.get("nickname") or state["matter_id"],
                "ent": state.get("entity", "SpatialOps"),
                "stg": state.get("selectedStage", "00"),
                "iso": bool(state.get("isolated", True)),
                "usd": state.get("quote_usd", 3600.0),
                "m1": gates.get("03-m1", "UNAPPROVED"),
                "qa": gates.get("02c", "PASS"),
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
        tenant_id = _resolve_tenant_or_400(self, qs, send_body=send_body)
        if tenant_id is None:
            return
        lim = int(qs.get("limit", ["200"])[0] or "200")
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
            raw = "\n".join(json.dumps(e) for e in events).encode("utf-8") + (b"\n" if events else b"")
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
        tenant_id = _resolve_tenant_or_400(self, qs, send_body=send_body)
        if tenant_id is None:
            return

        def _qs_first(name: str) -> Optional[str]:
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
        self._send_json(
            200,
            {
                "templates": list_typst_templates(),
                "brands": ["spatialops", "slcreations", "defiant_fungi", "it_whitelabel"],
            },
            send_body=send_body,
        )
        return

    if path == "/api/state":
        tenant_id = _resolve_tenant_or_400(self, qs, send_body=send_body)
        if tenant_id is None:
            return
        ok_access, scoped_mid = db.check_matter_access(self, matter_id, send_body=send_body)
        if not ok_access:
            return
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
        except LookupError:
            self._send_json(
                404,
                {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid},
                send_body=send_body,
            )
            return
        self._send_json(200, state, send_body=send_body)
        return
    if path == "/api/brand":
        headers = getattr(self, "headers", None)
        raw_slug = ""
        if headers is not None:
            raw_slug = str(headers.get("X-Tenant-Slug") or headers.get("x-tenant-slug") or "").strip().lower()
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
        tenant_id = _resolve_tenant_or_400(self, qs, send_body=send_body)
        if tenant_id is None:
            return
        ok_access, scoped_mid = db.check_matter_access(self, matter_id, send_body=send_body)
        if not ok_access:
            return
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
        except LookupError:
            self._send_json(
                404,
                {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid},
                send_body=send_body,
            )
            return
        try:
            mid = validate_matter_id(state["matter_id"])
        except ValueError:
            self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))}, send_body=send_body)
            return
        self._send_json(
            200,
            {
                "tenant_id": tenant_id,
                "matter_id": mid,
                "host_folder": f"data/tenants/{tenant_id}/{safe_slug(mid)}",
                "files": list_matter_files(tenant_id, mid),
            },
            send_body=send_body,
        )
        return

    if path == "/api/stage02/file":
        tenant_id = _resolve_tenant_or_400(self, qs, send_body=send_body)
        if tenant_id is None:
            return
        ok_access, scoped_mid = db.check_matter_access(self, matter_id, send_body=send_body)
        if not ok_access:
            return
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
        except LookupError:
            self._send_json(
                404,
                {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid},
                send_body=send_body,
            )
            return
        try:
            mid = validate_matter_id(state["matter_id"])
        except ValueError:
            self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))}, send_body=send_body)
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
        fpath = ""
        try:
            tdir = tenant_dir(tenant_id, create=False)
            mdir = safe_join(tdir, safe_slug(mid))
            cand_ws = safe_join(mdir, req_name)
            if os.path.isfile(cand_ws):
                fpath = cand_ws
        except ValueError:
            fpath = ""
            tdir = ""
        if not fpath and tdir and matches_matter_root_file(req_name, mid):
            try:
                cand_root = safe_join(tdir, req_name)
                if os.path.isfile(cand_root):
                    fpath = cand_root
            except ValueError:
                fpath = ""
        if not fpath:
            self._send_json(404, {"error": "file not found", "name": req_name}, send_body=send_body)
            return
        if qs.get("raw", ["0"])[0] == "1":
            with open(fpath, "r", encoding="utf-8", errors="replace") as rf:
                text = rf.read()
            self._send_json(
                200,
                {"name": req_name, "content": text, "bytes": os.path.getsize(fpath)},
                send_body=send_body,
            )
            return
        with open(fpath, "rb") as bf:
            raw = bf.read()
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
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            self.wfile.write(raw)
        return

    if path == "/api/stage05/bundle":
        import zipfile
        tenant_id = _resolve_tenant_or_400(self, qs, send_body=send_body)
        if tenant_id is None:
            return
        ok_access, scoped_mid = db.check_matter_access(self, matter_id, send_body=send_body)
        if not ok_access:
            return
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
        except LookupError:
            self._send_json(
                404,
                {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid},
                send_body=send_body,
            )
            return
        try:
            mid = validate_matter_id(state["matter_id"])
        except ValueError:
            self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))}, send_body=send_body)
            return
        slug = safe_slug(mid)
        rev = str(state.get("revision") or "v1.1")
        buf = io.BytesIO()
        included = []
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            try:
                tdir = tenant_dir(tenant_id, create=False)
                mdir = safe_join(tdir, slug)
            except ValueError:
                tdir = ""
                mdir = ""
            if mdir and os.path.isdir(mdir):
                for fname in sorted(os.listdir(mdir)):
                    if is_blocked_db_file(fname):
                        continue
                    try:
                        fpath = safe_join(mdir, fname)
                    except ValueError:
                        continue
                    if os.path.isfile(fpath):
                        arc = f"deliverables/{fname}"
                        zf.write(fpath, arcname=arc)
                        included.append(arc)
            if tdir and os.path.isdir(tdir):
                for fname in sorted(os.listdir(tdir)):
                    if not matches_matter_root_file(fname, mid):
                        continue
                    try:
                        fpath = safe_join(tdir, fname)
                    except ValueError:
                        continue
                    if not os.path.isfile(fpath):
                        continue
                    zf.write(fpath, arcname=fname)
                    included.append(fname)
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
                        "generated_at": db.utc_now(),
                    },
                    indent=2,
                ),
            )
        raw = buf.getvalue()
        safe_rev = sanitize_content_disposition_filename(rev, fallback="v1.1")
        bundle_filename = f"{slug}_release_bundle_{safe_rev}.zip"
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header(
            "Content-Disposition",
            _format_content_disposition("attachment", bundle_filename, fallback=f"{slug}_release_bundle_v1.1.zip"),
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            self.wfile.write(raw)
        return

    if routes_branding.handle_get_branding(self, path, qs, send_body=send_body):
        return

    self._send_json(404, {"error": "not_found", "path": path}, send_body=send_body)

_ollama_generate = staticmethod(ollama_helpers._ollama_generate)
_generate_nickname = staticmethod(ollama_helpers._generate_nickname)
_estimate_entity_quote = staticmethod(ollama_helpers._estimate_entity_quote)

