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
import health_diagnostics
import integrations
import job_runner
import ollama_helpers
import recursive_self_improve as rsi
from doc_helpers import (
    safe_slug, safe_slug_filename, matter_dir, list_matter_files,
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
        refresh_flag = str(qs.get("refresh", ["0"])[0] or "0").strip().lower() in {"1", "true", "yes"}
        telemetry = health_diagnostics.get_health_telemetry(refresh_sync=refresh_flag)
        self._send_json(
            200,
            {
                "status": "ok",
                "service": "spatialops-flightdeck-api",
                "storage": "sqlite-wal",
                "rsi_generation": status.get("generation", 0),
                "fitness_score": status.get("current_score", 0.0),
                **telemetry,
            },
            send_body=send_body,
        )
        return

    if path == "/api/jobs":
        stage_filter = (qs.get("stage", [""])[0] or "").strip() or None
        lim = int(qs.get("limit", ["50"])[0] or "50")
        jobs = job_runner.list_jobs(matter_id=matter_id, stage=stage_filter, limit=lim)
        self._send_json(200, {"count": len(jobs), "jobs": jobs}, send_body=send_body)
        return

    if path.startswith("/api/jobs/"):
        parts = path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "jobs":
            job = job_runner.get_job(parts[2])
            if job is None:
                self._send_json(404, {"error": "job_not_found", "job_id": parts[2]}, send_body=send_body)
                return
            self._send_json(200, job, send_body=send_body)
            return

    if path == "/api/diagnostics/export":
        lim = int(qs.get("limit", ["200"])[0] or "200")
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

    if path == "/api/esp32/hud":
        with STATE_LOCK:
            state = db.get_state(matter_id)
        status = rsi.get_rsi_summary()
        gates = state.get("gates") or {}
        self._send_json(
            200,
            {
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
        lim = int(qs.get("limit", ["200"])[0] or "200")
        fmt = (qs.get("format", ["json"])[0] or "json").lower()
        with STATE_LOCK:
            events = db.list_events(matter_id=matter_id, limit=lim)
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
        self._send_json(200, {"count": len(events), "events": events}, send_body=send_body)
        return

    if path == "/api/matters":
        def _qs_first(name: str) -> Optional[str]:
            vals = qs.get(name)
            return vals[0] if vals else None

        try:
            with STATE_LOCK:
                result = db.query_matters(
                    q=_qs_first("q"),
                    entity=_qs_first("entity"),
                    stage=_qs_first("stage"),
                    isolated=_qs_first("isolated"),
                    archived=_qs_first("archived"),
                    sort=_qs_first("sort"),
                    limit=_qs_first("limit"),
                    offset=_qs_first("offset"),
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

    if path == "/api/state":
        with STATE_LOCK:
            state = db.get_state(matter_id)
        self._send_json(200, state, send_body=send_body)
        return

    if path == "/api/rsi/status":
        with STATE_LOCK:
            status = rsi.get_rsi_status()
        self._send_json(200, status, send_body=send_body)
        return

    if path == "/api/stage02/files":
        with STATE_LOCK:
            state = db.get_state(matter_id)
        try:
            mid = validate_matter_id(state["matter_id"])
        except ValueError:
            self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))}, send_body=send_body)
            return
        self._send_json(
            200,
            {
                "matter_id": mid,
                "host_folder": f"C:\\spatialops-flightdeck\\data\\{safe_slug(mid)}",
                "files": list_matter_files(mid),
            },
            send_body=send_body,
        )
        return

    if path == "/api/stage02/file":
        with STATE_LOCK:
            state = db.get_state(matter_id)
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
            mdir = safe_join(db.DATA_DIR, safe_slug(mid))
            cand_ws = safe_join(mdir, req_name)
            if os.path.isfile(cand_ws):
                fpath = cand_ws
        except ValueError:
            fpath = ""
        if not fpath and matches_matter_root_file(req_name, mid):
            try:
                cand_root = safe_join(db.DATA_DIR, req_name)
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
        with STATE_LOCK:
            state = db.get_state(matter_id)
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
                mdir = safe_join(db.DATA_DIR, slug)
            except ValueError:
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
            if os.path.exists(db.DATA_DIR):
                for fname in sorted(os.listdir(db.DATA_DIR)):
                    if not matches_matter_root_file(fname, mid):
                        continue
                    try:
                        fpath = safe_join(db.DATA_DIR, fname)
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

    self._send_json(404, {"error": "not_found", "path": path}, send_body=send_body)

_ollama_generate = staticmethod(ollama_helpers._ollama_generate)
_generate_nickname = staticmethod(ollama_helpers._generate_nickname)
_estimate_entity_quote = staticmethod(ollama_helpers._estimate_entity_quote)

