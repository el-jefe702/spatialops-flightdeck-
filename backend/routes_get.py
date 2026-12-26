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
from doc_helpers import (
    safe_slug, safe_slug_filename, matter_dir, list_matter_files,
    typst_escape, typst_str, _inline_md_to_typst, md_to_typst,
    csv_bom_to_typst_table, strip_forbidden_markers, parse_discovery,
    fallback_discovery_questions,
)

STATE_LOCK = threading.Lock()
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


def handle_get(self: Any, send_body: bool = True) -> None:
    parsed = urllib.parse.urlsplit(self.path)
    path = parsed.path
    qs = urllib.parse.parse_qs(parsed.query)
    matter_id = qs.get("matter_id", [None])[0]

    if path == "/api/health":
        with STATE_LOCK:
            status = rsi.get_rsi_status()
        self._send_json(
            200,
            {
                "status": "ok",
                "service": "spatialops-flightdeck-api",
                "storage": "sqlite-wal",
                "rsi_generation": status.get("generation", 0),
                "fitness_score": status.get("current_score", 0.0),
            },
            send_body=send_body,
        )
        return

    if path == "/api/esp32/hud":
        with STATE_LOCK:
            state = db.get_state(matter_id)
            status = rsi.get_rsi_status()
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
            raw = "\n".join(json.dumps(e) for e in events).encode("utf-8") + (b"\n" if events else b"")
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="flightdeck_events.jsonl"')
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if send_body:
                self.wfile.write(raw)
            return
        self._send_json(200, {"count": len(events), "events": events}, send_body=send_body)
        return

    if path == "/api/matters":
        with STATE_LOCK:
            matters = db.list_matters()
        self._send_json(200, {"matters": matters}, send_body=send_body)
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
        mid = state["matter_id"]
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
        mid = state["matter_id"]
        slug = safe_slug(mid)
        req_name = os.path.basename((qs.get("name", [""])[0] or "").strip())
        if not req_name or req_name in (".", ".."):
            self._send_json(400, {"error": "invalid filename"}, send_body=send_body)
            return
        cand_ws = os.path.join(db.DATA_DIR, slug, req_name)
        cand_root = os.path.join(db.DATA_DIR, req_name)
        fpath = ""
        if os.path.isfile(cand_ws):
            fpath = cand_ws
        elif os.path.isfile(cand_root) and (mid in req_name or slug in req_name):
            fpath = cand_root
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
        safe_hdr_name = req_name.replace('"', "").replace("\r", "").replace("\n", "")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Disposition", f'{disp}; filename="{safe_hdr_name}"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "sandbox")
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
        mid = state["matter_id"]
        slug = safe_slug(mid)
        rev = state.get("revision", "v1.1")
        buf = io.BytesIO()
        included = []
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            mdir = os.path.join(db.DATA_DIR, slug)
            if os.path.isdir(mdir):
                for fname in sorted(os.listdir(mdir)):
                    fpath = os.path.join(mdir, fname)
                    if os.path.isfile(fpath):
                        arc = f"deliverables/{fname}"
                        zf.write(fpath, arcname=arc)
                        included.append(arc)
            if os.path.exists(db.DATA_DIR):
                for fname in sorted(os.listdir(db.DATA_DIR)):
                    fpath = os.path.join(db.DATA_DIR, fname)
                    if not os.path.isfile(fpath):
                        continue
                    if (mid in fname or slug in fname) and not fname.endswith((".db", ".db-wal", ".db-shm")):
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
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f'attachment; filename="{slug}_release_bundle_{rev}.zip"')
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

