#!/usr/bin/env python3
"""
SpatialOps Flight Deck — Live Telemetry, Multi-Matter SQLite WAL & RSI Control API
Listens on 127.0.0.1:8081 inside the FlightDeck container (reverse-proxied by Nginx at /api/*).
"""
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
import sys
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(SCRIPT_DIR))
sys.path.insert(0, SCRIPT_DIR)
sys.path.insert(0, os.path.join(PROJECT_DIR, "scripts"))

import branding  # noqa: E402
import db  # noqa: E402
import integrations  # noqa: E402
import recursive_self_improve as rsi  # noqa: E402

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


def safe_slug(val: str) -> str:
    return re.sub(r"[^A-Za-z0-9._\-]", "_", (val or "").strip()).strip("._") or "MATTER"


def safe_slug_filename(name: str) -> str:
    base = os.path.basename((name or "").strip())
    if not base or base in (".", ".."):
        return ""
    stem, ext = os.path.splitext(base)
    clean_stem = re.sub(r"[^A-Za-z0-9._\-]", "_", stem).strip("._") or "file"
    clean_ext = re.sub(r"[^A-Za-z0-9.]", "", ext.lower())[:12]
    return f"{clean_stem}{clean_ext}"


def matter_dir(matter_id: str) -> str:
    d = os.path.join(db.DATA_DIR, safe_slug(matter_id))
    os.makedirs(d, exist_ok=True)
    return d


def list_matter_files(matter_id: str) -> List[Dict[str, Any]]:
    slug = safe_slug(matter_id)
    results: List[Dict[str, Any]] = []
    seen = set()

    mdir = os.path.join(db.DATA_DIR, slug)
    if os.path.isdir(mdir):
        for fname in sorted(os.listdir(mdir)):
            fpath = os.path.join(mdir, fname)
            if not os.path.isfile(fpath):
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext in (".db", ".db-wal", ".db-shm"):
                continue
            st = os.stat(fpath)
            mtime = dt.datetime.fromtimestamp(st.st_mtime, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            results.append(
                {
                    "name": fname,
                    "scope": "workspace",
                    "bytes": st.st_size,
                    "updated_at": mtime,
                    "editable": ext in EDITABLE_EXTS,
                }
            )
            seen.add(fname)

    if os.path.isdir(db.DATA_DIR):
        for fname in sorted(os.listdir(db.DATA_DIR)):
            if fname in seen:
                continue
            fpath = os.path.join(db.DATA_DIR, fname)
            if not os.path.isfile(fpath):
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext in (".db", ".db-wal", ".db-shm"):
                continue
            if matter_id in fname or slug in fname:
                st = os.stat(fpath)
                mtime = dt.datetime.fromtimestamp(st.st_mtime, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                results.append(
                    {
                        "name": fname,
                        "scope": "root",
                        "bytes": st.st_size,
                        "updated_at": mtime,
                        "editable": ext in EDITABLE_EXTS,
                    }
                )
    return results


def typst_escape(text: str) -> str:
    s = str(text or "")
    s = s.replace("\\", "\\\\")
    for ch in ("#", "$", "@", "<", ">", "*", "_", "[", "]", "`"):
        s = s.replace(ch, f"\\{ch}")
    return s


def typst_str(text: str) -> str:
    """Return a safely quoted Typst string literal."""
    s = str(text or "").replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ")
    return f'"{s}"'


def _inline_md_to_typst(line: str) -> str:
    """Convert basic inline Markdown (**bold**, `code`) to Typst while escaping literals."""
    parts = re.split(r"(\*\*[^*]+\*\*|`[^`]+`)", line)
    out: List[str] = []
    for part in parts:
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            out.append(f"*{typst_escape(part[2:-2])}*")
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            inner = part[1:-1].replace("\\", "\\\\").replace('"', '\\"')
            out.append(f'#raw("{inner}")')
        else:
            out.append(typst_escape(part))
    return "".join(out)


def md_to_typst(md_text: str, drop_h1: bool = True) -> str:
    """Convert Markdown spec text into clean, styled Typst markup without raw fences."""
    lines = str(md_text or "").splitlines()
    out: List[str] = []
    skipped_h1 = False
    for raw_line in lines:
        s = raw_line.strip()
        if not s:
            out.append("")
            continue
        if drop_h1 and not skipped_h1 and s.startswith("# ") and not s.startswith("## "):
            skipped_h1 = True
            continue
        if s.startswith("### "):
            out.append(f"#v(4pt)\n#text(font: heading_stack, size: 9.5pt, weight: \"bold\", fill: brand_panel)[{_inline_md_to_typst(s[4:].strip())}]\n")
        elif s.startswith("## "):
            out.append(f"#v(6pt)\n#text(font: heading_stack, size: 10.5pt, weight: \"bold\", fill: brand_panel)[{_inline_md_to_typst(s[3:].strip())}]\n#line(length: 100%, stroke: 0.4pt + border_subtle)\n")
        elif s.startswith("# "):
            out.append(f"#v(6pt)\n#text(font: heading_stack, size: 11pt, weight: \"bold\", fill: brand_panel)[{_inline_md_to_typst(s[2:].strip())}]\n")
        elif re.match(r"^[-*]\s+", s):
            indent = "  " if raw_line.startswith(("  ", "\t")) else ""
            out.append(f"{indent}- {_inline_md_to_typst(re.sub(r'^[-*]\\s+', '', s))}")
        elif re.match(r"^\d+\.\s+", s):
            m_num = re.match(r"^(\d+)\.\s+(.*)$", s)
            if m_num:
                out.append(f"+ {_inline_md_to_typst(m_num.group(2))}")
        else:
            out.append(_inline_md_to_typst(s))
    return "\n".join(out).strip()


def csv_bom_to_typst_table(csv_text: str) -> str:
    """Parse BOM CSV text into a styled 5-column Typst brand_table."""
    parsed = [r for r in csv.reader(io.StringIO(str(csv_text or ""))) if any(c.strip() for c in r)]
    if len(parsed) < 2:
        return ""
    headers = [c.strip() for c in parsed[0]]
    col_count = len(headers)
    if col_count == 5:
        cols = "(1fr, 74pt, 56pt, 68pt, 74pt)"
        aligns = "(left, left, right, right, right)"
    else:
        cols = f"({', '.join(['1fr'] * col_count)})"
        aligns = f"({', '.join(['left'] * col_count)})"
    header_items = ", ".join(typst_str(h) for h in headers)
    row_items: List[str] = []
    total_idx = -1
    for idx, row in enumerate(parsed[1:]):
        padded = [c.strip() for c in row[:col_count]] + [""] * max(0, col_count - len(row))
        if col_count >= 2 and padded[1].upper() == "TOTAL":
            total_idx = idx
        row_items.append("(" + ", ".join(typst_str(c) for c in padded) + ",)")
    return (
        f"#brand_table(\n"
        f"  columns: {cols},\n"
        f"  aligns: {aligns},\n"
        f"  headers: ({header_items},),\n"
        f"  total_row_idx: {total_idx},\n"
        f"  rows: (\n    " + ",\n    ".join(row_items) + ",\n  ),\n"
        f")\n"
    )


def strip_forbidden_markers(text: str) -> str:
    out = str(text or "")
    for marker in ("TODO", "PLACEHOLDER", "/content/drive/"):
        out = out.replace(marker, "")
    return out


def parse_discovery(state: Dict[str, Any]) -> Dict[str, Any]:
    raw = state.get("discovery_json") or ""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return obj
        except Exception as _exc:
            print(f"[flightdeck-api] non-fatal: {_exc}", flush=True)
    return {"questions": [], "voice_prompt": "", "notes": ""}


def fallback_discovery_questions(entity: str, brief: str) -> List[Dict[str, str]]:
    bl = (brief or "").lower()
    if entity == "SLCreations":
        if "tree" in bl or "jewelry" in bl or "stand" in bl:
            return [
                {"id": "SPEC-01", "question": "Fabrication method, primary stock material & thickness?", "answer": "Laser-cut 1/8\" (3.175mm) walnut plywood + clear acrylic accents (kerf 0.12mm)"},
                {"id": "SPEC-02", "question": "Overall height, base dish diameter & footprint?", "answer": "240mm tall, 130mm diameter ring-dish base, 3-tier interlocking slot-fit trunk"},
                {"id": "SPEC-03", "question": "Jewelry capacity & functional features (hooks, earring holes, tray)?", "answer": "12 necklace/bracelet branch tips, 16 earring holes, recessed ring/stud base tray"},
                {"id": "SPEC-04", "question": "Surface finish, hardware & custom engraving text?", "answer": "220-grit sanded + matte beeswax oil, felt bottom pads, custom script engraving on base rim"},
            ]
        return [
            {"id": "SPEC-01", "question": "Fabrication method, primary material & nominal thickness?", "answer": "Laser-cut or CNC hardwood / acrylic (3.175mm or 6.35mm stock)"},
            {"id": "SPEC-02", "question": "Overall outer dimensions (W x D x H in mm) & fit tolerances?", "answer": "150mm x 150mm x 120mm, slot-fit tolerance +0.00 / -0.12mm kerf comp"},
            {"id": "SPEC-03", "question": "Key functional features, mounting points & hardware?", "answer": "Interlocking tabs, non-slip felt pads, removable assembly for flat-pack"},
            {"id": "SPEC-04", "question": "Surface finish, edge treatment & personalization?", "answer": "Lightly chamfered edges, matte clear coat, optional engraved monogram"},
        ]
    if entity in ("FieldIT", "FieldIT-WhiteLabel"):
        return [
            {"id": "SPEC-01", "question": "Site location, rack/closet access & maintenance window?", "answer": "On-site telecom closet; off-hours cutover window with rollback plan"},
            {"id": "SPEC-02", "question": "Exact hardware inventory, cabling length & VLAN/IP plan?", "answer": "Cat6A patch cables, PoE+ switch verification, labeled drops"},
            {"id": "SPEC-03", "question": "Power, UPS backup & thermal/airflow constraints?", "answer": "Confirm UPS load headroom and rear exhaust clearance"},
            {"id": "SPEC-04", "question": "Acceptance test criteria & handoff documentation?", "answer": "Link/throughput test, labeled port map, sign-off photo log"},
        ]
    if entity == "Defiant Fungi":
        return [
            {"id": "SPEC-01", "question": "Species/strain, batch size & target vessel format?", "answer": "Gourmet culinary batch; standardized filter-patch fruiting blocks"},
            {"id": "SPEC-02", "question": "Substrate mix, hydration target & sterilization cycle?", "answer": "Hardwood pellet/bran blend, 60-62% hydration, validated cycle log"},
            {"id": "SPEC-03", "question": "Incubation & fruiting environment setpoints?", "answer": "Clean flow-hood inoculation, logged temp/RH/CO2 window"},
            {"id": "SPEC-04", "question": "Packaging, labeling & lot traceability fields?", "answer": "Batch date, lot code, storage/handling care card"},
        ]
    return [
        {"id": "SPEC-01", "question": "Core system inputs, outputs & runtime environment?", "answer": "Containerized service with SQLite WAL persistence and REST JSON API"},
        {"id": "SPEC-02", "question": "Key tolerances, latency targets & failure/retry guardrails?", "answer": "Deterministic idempotent retries, graceful offline fallback"},
        {"id": "SPEC-03", "question": "Data isolation & security boundary requirements?", "answer": "[CLIENT-ISOLATED] firewall enforced; zero shared vector leakage"},
        {"id": "SPEC-04", "question": "Final deliverables & verification gate criteria?", "answer": "Spec doc, BOM/cost matrix, parametric CAD/code artifacts, smoke-tested PDF"},
    ]


class FlightDeckAPIHandler(BaseHTTPRequestHandler):
    server_version = "SpatialOpsFlightDeckAPI/1.2"

    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            self.wfile.write(raw)

    def do_HEAD(self) -> None:
        self._handle_get(send_body=False)

    def _read_json_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(min(length, 20_971_520))
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def do_GET(self) -> None:
        self._handle_get(send_body=True)

    def _handle_get(self, send_body: bool = True) -> None:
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
            disp = "attachment" if qs.get("download", ["0"])[0] == "1" else "inline"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Disposition", f'{disp}; filename="{req_name}"')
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

    @staticmethod
    def _ollama_generate(prompt: str, json_mode: bool = False, num_predict: int = 400, timeout: int = 22) -> Tuple[str, str]:
        base_env = os.environ.get("OLLAMA_URL", "http://host.docker.internal:11434").strip().rstrip("/")
        base_url = base_env[: -len("/api/generate")] if base_env.endswith("/api/generate") else base_env
        preferred = os.environ.get("OLLAMA_MODEL", "qwen2.5:3b-instruct").strip()
        model_to_use = preferred
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{base_url}/api/tags"), timeout=2.5) as tr:
                names = [m.get("name", "") for m in (json.loads(tr.read().decode("utf-8")).get("models") or []) if m.get("name")]
                if names and preferred not in names:
                    instruct = [n for n in names if "instruct" in n.lower()]
                    model_to_use = instruct[0] if instruct else names[0]
        except Exception as _exc:
            print(f"[flightdeck-api] non-fatal: {_exc}", flush=True)
        payload: Dict[str, Any] = {
            "model": model_to_use,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.25, "num_predict": num_predict},
        }
        if json_mode:
            payload["format"] = "json"
        try:
            req = urllib.request.Request(
                f"{base_url}/api/generate",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = str(json.loads(resp.read().decode("utf-8")).get("response") or "")
                raw = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE).strip()
                if raw:
                    return raw, "ollama"
        except Exception as _exc:
            print(f"[flightdeck-api] non-fatal: {_exc}", flush=True)
        return "", "fallback"

    @staticmethod
    def _generate_nickname(content: str) -> tuple[str, str]:
        import re
        base_env = os.environ.get("OLLAMA_URL", "http://host.docker.internal:11434").strip().rstrip("/")
        if base_env.endswith("/api/generate"):
            base_url = base_env[: -len("/api/generate")]
        else:
            base_url = base_env
        gen_url = f"{base_url}/api/generate"
        preferred = os.environ.get("OLLAMA_MODEL", "qwen2.5:3b-instruct").strip()

        model_to_use = preferred
        try:
            tags_req = urllib.request.Request(f"{base_url}/api/tags", method="GET")
            with urllib.request.urlopen(tags_req, timeout=2.5) as tr:
                tdata = json.loads(tr.read().decode("utf-8"))
                names = [m.get("name", "") for m in (tdata.get("models") or []) if m.get("name")]
                if names and preferred not in names:
                    instruct = [n for n in names if "instruct" in n.lower()]
                    model_to_use = instruct[0] if instruct else names[0]
        except Exception as _exc:
            print(f"[flightdeck-api] non-fatal: {_exc}", flush=True)

        banned = {"argon", "gemini", "claude", "cascade", "jetski", "antigravity", "omni", "nexus", "synergy", "aether"}
        nickname = ""
        source = "ollama"
        if content:
            try:
                prompt = (
                    "Write a short 2 or 3 word tactical engineering project title separated by spaces "
                    "(for example: P4 Telemetry Enclosure, Zero Drift Fixture, Fiber Rack Cutover). "
                    "Reply with ONLY the 2 or 3 words separated by spaces, no punctuation:\n\n"
                    + content[:1000]
                )
                req = urllib.request.Request(
                    gen_url,
                    data=json.dumps(
                        {
                            "model": model_to_use,
                            "prompt": prompt,
                            "stream": False,
                            "options": {"temperature": 0.3, "num_predict": 20},
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=20) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    raw = str(data.get("response") or "")
                    raw = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE).strip()
                    raw = raw.strip("\"'`*_.:;- \n\t").splitlines()[0] if raw else ""
                    words = [w for w in re.split(r"\s+", raw) if w and w.lower().strip(".,") not in banned][:4]
                    nickname = " ".join(words)[:44].strip()
            except Exception:
                source = "fallback"

        if not nickname:
            stop = {"the", "and", "for", "with", "that", "this", "from", "into", "build", "need", "want"}
            words = [
                w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]*", content)
                if w.lower() not in stop and w.lower() not in banned
            ][:3]
            nickname = " ".join(w if any(c.isdigit() or c.isupper() for c in w[1:]) else w.capitalize() for w in words) or "726 Ops Build"
            source = "fallback"
        return nickname, source

    @staticmethod
    def _estimate_entity_quote(entity: str, content: str) -> Dict[str, Any]:
        import re
        profiles: Dict[str, Dict[str, Any]] = {
            "SLCreations": {
                "design_rate": 75.0,
                "machine_rate": 40.0,
                "finish_rate": 50.0,
                "bom_mult": 1.40,
                "base_fee": 0.0,
                "defaults": {"design_hrs": 1.6, "machine_hrs": 0.75, "finish_hrs": 0.70, "bom_usd": 25.0},
                "hint": "physical studio craft (laser cutting, CNC routing, 3D printing, bespoke gifts/wood/acrylic). Typical single bespoke item: design_hrs 1.0-2.5, machine_hrs 0.4-1.5, finish_hrs 0.5-1.2, bom_usd 15-50.",
            },
            "FieldIT": {
                "design_rate": 140.0,
                "machine_rate": 0.0,
                "finish_rate": 0.0,
                "bom_mult": 1.20,
                "base_fee": 95.0,
                "defaults": {"design_hrs": 2.5, "machine_hrs": 0.0, "finish_hrs": 0.0, "bom_usd": 62.5},
                "hint": "on-site IT/network/rack field work order. design_hrs = on-site tech hours (1.0-8.0), machine_hrs = 0, finish_hrs = 0, bom_usd = cables/hardware parts (0-400).",
            },
            "Defiant Fungi": {
                "design_rate": 40.0,
                "machine_rate": 0.0,
                "finish_rate": 0.0,
                "bom_mult": 2.50,
                "base_fee": 0.0,
                "defaults": {"design_hrs": 1.5, "machine_hrs": 0.0, "finish_hrs": 0.0, "bom_usd": 48.0},
                "hint": "mycology cultivation kit or batch run. design_hrs = lab/prep hours (0.5-6.0), machine_hrs = 0, finish_hrs = 0, bom_usd = raw substrate/spawn/packaging COGS (15-200).",
            },
            "SpatialOps": {
                "design_rate": 150.0,
                "machine_rate": 0.0,
                "finish_rate": 0.0,
                "bom_mult": 1.15,
                "base_fee": 0.0,
                "defaults": {"design_hrs": 30.0, "machine_hrs": 0.0, "finish_hrs": 0.0, "bom_usd": 260.87},
                "hint": "systems architecture, CAD automation, XR, or software pipeline build. design_hrs = engineering hours (8-60), machine_hrs = 0, finish_hrs = 0, bom_usd = cloud/compute/hardware pass-through (50-800).",
            },
        }
        prof = profiles.get("FieldIT" if entity == "FieldIT-WhiteLabel" else entity, profiles["SpatialOps"])
        vals = dict(prof["defaults"])
        source = "preset"

        if content.strip():
            base_env = os.environ.get("OLLAMA_URL", "http://host.docker.internal:11434").strip().rstrip("/")
            base_url = base_env[: -len("/api/generate")] if base_env.endswith("/api/generate") else base_env
            preferred = os.environ.get("OLLAMA_MODEL", "qwen2.5:3b-instruct").strip()
            model_to_use = preferred
            try:
                with urllib.request.urlopen(urllib.request.Request(f"{base_url}/api/tags"), timeout=2.5) as tr:
                    names = [m.get("name", "") for m in (json.loads(tr.read().decode("utf-8")).get("models") or []) if m.get("name")]
                    if names and preferred not in names:
                        instruct = [n for n in names if "instruct" in n.lower()]
                        model_to_use = instruct[0] if instruct else names[0]
            except Exception as _exc:
                print(f"[flightdeck-api] non-fatal: {_exc}", flush=True)

            prompt = (
                f"Estimate realistic effort and raw material cost for entity '{entity}' ({prof['hint']}).\n"
                f"Project brief: {content[:800]}\n"
                "Return ONLY valid JSON with numeric keys: "
                '{"design_hrs": number, "machine_hrs": number, "finish_hrs": number, "bom_usd": number}'
            )
            try:
                req = urllib.request.Request(
                    f"{base_url}/api/generate",
                    data=json.dumps(
                        {
                            "model": model_to_use,
                            "prompt": prompt,
                            "stream": False,
                            "format": "json",
                            "options": {"temperature": 0.2, "num_predict": 90},
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=18) as resp:
                    raw = str(json.loads(resp.read().decode("utf-8")).get("response") or "")
                    raw = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE).strip()
                    m_json = re.search(r"\{[\s\S]*\}", raw)
                    if m_json:
                        parsed = json.loads(m_json.group(0))
                        for k in ("design_hrs", "machine_hrs", "finish_hrs", "bom_usd"):
                            if isinstance(parsed.get(k), (int, float)) and parsed[k] >= 0:
                                vals[k] = round(float(parsed[k]), 2)
                        source = "ollama"
            except Exception:
                source = "preset"

        full_val = round(
            prof["base_fee"]
            + (vals["design_hrs"] * prof["design_rate"])
            + (vals["machine_hrs"] * prof["machine_rate"])
            + (vals["finish_hrs"] * prof["finish_rate"])
            + (vals["bom_usd"] * prof["bom_mult"]),
            2,
        )
        if entity == "SLCreations":
            floor_val = round((vals["bom_usd"] * prof["bom_mult"]) + (vals["machine_hrs"] * prof["machine_rate"]), 2)
        elif entity in ("FieldIT", "FieldIT-WhiteLabel"):
            floor_val = round(prof["base_fee"] + (vals["bom_usd"] * prof["bom_mult"]), 2)
        elif entity == "Defiant Fungi":
            floor_val = round(vals["bom_usd"] * 1.25, 2)
        else:
            floor_val = round(max(vals["bom_usd"] * prof["bom_mult"], full_val * 0.2958), 2)

        floor_val = max(15.0, min(floor_val, full_val))
        return {
            "entity": entity,
            "source": source,
            "inputs": vals,
            "full_value_usd": full_val,
            "partner_usd": round(full_val * 0.75, 2),
            "ff_usd": round(full_val * 0.50, 2),
            "overhead_floor_usd": floor_val,
        }

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        body = self._read_json_body()

        if path == "/api/matter/nickname":
            content = str(body.get("content") or body.get("summary") or body.get("intake_summary") or "").strip()
            matter_id = body.get("matter_id")
            if not content:
                self._send_json(400, {"error": "content is required"})
                return
            nickname, source = self._generate_nickname(content)
            state = None
            if matter_id:
                with STATE_LOCK:
                    state = db.update_state(
                        {
                            "matter_id": str(matter_id),
                            "nickname": nickname,
                            "intake_summary": content,
                            "event": f"Matter nicknamed '{nickname}' via {source}",
                        }
                    )
            self._send_json(200, {"nickname": nickname, "source": source, "state": state})
            return

        if path == "/api/matters":
            mid = str(body.get("matter_id") or "").strip()
            if not mid:
                mid = f"MAT-{db.utc_now()[:10].replace('-', '')}-{len(db.list_matters()) + 1:03d}"
            intake_summary = str(body.get("intake_summary") or body.get("content") or "").strip()
            nickname = str(body.get("nickname") or "").strip()
            nick_source = "manual" if nickname else "none"
            if not nickname and intake_summary:
                nickname, nick_source = self._generate_nickname(intake_summary)
            with STATE_LOCK:
                state = db.create_matter(
                    mid,
                    entity=str(body.get("entity", "SpatialOps")),
                    isolated=bool(body.get("isolated", True)),
                    selected_stage=str(body.get("selectedStage", "00")),
                    nickname=nickname,
                    intake_summary=intake_summary,
                )
            state["nickname_source"] = nick_source
            self._send_json(201, state)
            return

        if path == "/api/state":
            with STATE_LOCK:
                current = db.get_state(body.get("matter_id"))
                target_stage = body.get("selectedStage")
                incoming_gates = body.get("gates") if isinstance(body.get("gates"), dict) else {}
                m1_verdict = incoming_gates.get("03-m1", current.get("gates", {}).get("03-m1"))
                pilot_zero = bool(body.get("pilot_zero", False))
                if target_stage == "02" and m1_verdict != "APPROVED" and not pilot_zero:
                    self._send_json(
                        409,
                        {
                            "error": "QUOTE_BRAKE_ENGAGED",
                            "message": "03-M1 Commercial Quote Gate must be APPROVED (or PILOT-ZERO signed off) before Stage 02 execution.",
                            "current_03_m1": m1_verdict,
                        },
                    )
                    return
                state = db.update_state(body)
            self._send_json(200, state)
            return

        if path == "/api/rsi/run":
            cycles = max(1, min(int(body.get("cycles", 1) or 1), 5))
            max_mut = max(1, min(int(body.get("max_mutations", 2) or 2), 5))
            runs = []
            with STATE_LOCK:
                for _ in range(cycles):
                    entry = rsi.run_single_generation(max_mutations_per_gen=max_mut)
                    runs.append(entry)
                    if not entry["applied_mutations"] and cycles > 1:
                        break
                status = rsi.get_rsi_status()
                state = db.get_state(body.get("matter_id"))
            self._send_json(200, {"runs": runs, "rsi": status, "state": state})
            return

        if path == "/api/webhook/intake":
            canonical = json.dumps(body, sort_keys=True)
            payload_sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            idem_key = self.headers.get("Idempotency-Key") or payload_sha[:24]
            with STATE_LOCK:
                result = db.record_webhook(
                    idem_key=idem_key,
                    payload_sha256=payload_sha,
                    source=str(body.get("source", "n8n")),
                    matter_id=body.get("matter_id"),
                )
            self._send_json(200, result)
            return

        if path == "/api/stage01/voice":
            transcript = str(body.get("transcript") or "Keep CAD tolerance at ±0.15mm and route quote through Partner -25% tier.").strip()
            with STATE_LOCK:
                state = db.update_state(
                    {
                        "matter_id": body.get("matter_id"),
                        "gates": {"01": "FACTS_EXTRACTED"},
                        "event": f"Stage 01 Voice Interview extracted facts from transcript: {transcript[:100]}",
                    }
                )
            self._send_json(
                200,
                {
                    "status": "extracted",
                    "facts_locked": ["FACT-015", "FACT-016"],
                    "transcript": transcript,
                    "state": state,
                },
            )
            return

        if path == "/api/stage01b/score":
            margin = float(body.get("margin", 82))
            repeatability = float(body.get("repeatability", 78))
            speed = float(body.get("speed", 60))
            score = round((margin * 0.4) + (repeatability * 0.35) + (speed * 0.25), 1)
            verdict = "PILOT_PASS" if score >= 70.0 else "HOLD_REVIEW"
            with STATE_LOCK:
                state = db.update_state(
                    {
                        "matter_id": body.get("matter_id"),
                        "gates": {"01b": verdict},
                        "event": f"Stage 01b Million-O-Meter scored {score}/100 ({verdict})",
                    }
                )
            self._send_json(200, {"score": score, "verdict": verdict, "state": state})
            return

        if path == "/api/stage03m1/estimate":
            with STATE_LOCK:
                cur = db.get_state(body.get("matter_id"))
            ent = str(body.get("entity") or cur.get("entity") or "SpatialOps")
            content = str(body.get("content") or cur.get("intake_summary") or cur.get("nickname") or "").strip()
            est = self._estimate_entity_quote(ent, content)
            tier = str(body.get("pricing_tier") or cur.get("pricing_tier") or "PARTNER_25")
            if tier in ("FULL", "FULL_VALUE"):
                chosen = est["full_value_usd"]
            elif tier in ("FF", "FF_50"):
                chosen = est["ff_usd"]
            elif tier in ("OVERHEAD", "OVERHEAD_FLOOR"):
                chosen = est["overhead_floor_usd"]
            elif tier == "PILOT_ZERO":
                chosen = 0.0
            else:
                chosen = est["partner_usd"]
            with STATE_LOCK:
                state = db.update_state(
                    {
                        "matter_id": cur["matter_id"],
                        "entity": ent,
                        "pricing_tier": tier,
                        "full_value_usd": est["full_value_usd"],
                        "overhead_floor_usd": est["overhead_floor_usd"],
                        "quote_usd": chosen,
                        "quote_breakdown": est["inputs"],
                        "event": f"03-M1 estimated {ent} Full Value ${est['full_value_usd']:,.2f} ({est['source']})",
                    }
                )
            est["quote_usd"] = chosen
            est["state"] = state
            self._send_json(200, est)
            return

        if path == "/api/stage01/discover":
            with STATE_LOCK:
                state = db.get_state(body.get("matter_id"))
            mid = state["matter_id"]
            nick = state.get("nickname") or ""
            entity = state.get("entity", "SpatialOps")
            brief = str(body.get("brief") or state.get("intake_summary") or nick or "Custom project build").strip()
            existing = parse_discovery(state)

            prompt = (
                f"You are a practical shop & engineering co-designer for '{entity}'. "
                f"Generate exactly 4 concise discovery specification questions (with sensible suggested default answers) "
                f"for this build:\nBrief: {brief}\nCallsign: {nick}\n"
                "Return ONLY valid JSON of the form: "
                '{"questions":[{"id":"SPEC-01","question":"...","answer":"..."},{"id":"SPEC-02",...},{"id":"SPEC-03",...},{"id":"SPEC-04",...}]}'
            )
            raw, source = self._ollama_generate(prompt, json_mode=True, num_predict=450, timeout=22)
            questions: List[Dict[str, str]] = []
            if raw:
                try:
                    m_json = re.search(r"\{[\s\S]*\}", raw)
                    parsed = json.loads(m_json.group(0)) if m_json else json.loads(raw)
                    qlist = parsed.get("questions") if isinstance(parsed, dict) else parsed
                    if isinstance(qlist, list):
                        for idx, q in enumerate(qlist[:4], start=1):
                            if isinstance(q, dict) and q.get("question"):
                                questions.append(
                                    {
                                        "id": str(q.get("id") or f"SPEC-0{idx}"),
                                        "question": strip_forbidden_markers(str(q["question"]).strip()),
                                        "answer": strip_forbidden_markers(str(q.get("answer") or "").strip()),
                                    }
                                )
                except Exception:
                    questions = []

            if len(questions) < 3:
                questions = fallback_discovery_questions(entity, brief)
                source = "preset"

            title_part = f' ("{nick}")' if nick else ""
            q_lines = "\n".join(f"{i}. {q['question']} (draft default: {q['answer']})" for i, q in enumerate(questions, start=1))
            voice_prompt = (
                f"You are co-designing matter {mid}{title_part} for {entity}.\n"
                f"Brief: {brief}\n"
                "Interview me one question at a time on these 4 build specs, challenge vague tolerances, "
                "and end by outputting a concise bulleted spec summary I can paste back into Flightdeck:\n"
                f"{q_lines}"
            )
            discovery_payload = {
                "questions": questions,
                "voice_prompt": voice_prompt,
                "notes": existing.get("notes", ""),
            }
            with STATE_LOCK:
                state = db.update_state(
                    {
                        "matter_id": mid,
                        "intake_summary": brief,
                        "discovery_json": discovery_payload,
                        "event": f"Stage 01 generated {len(questions)} discovery specs ({source})",
                    }
                )
            self._send_json(200, {"questions": questions, "voice_prompt": voice_prompt, "source": source, "state": state})
            return

        if path == "/api/stage01/lock_specs":
            with STATE_LOCK:
                state = db.get_state(body.get("matter_id"))
            mid = state["matter_id"]
            existing = parse_discovery(state)
            questions = body.get("questions") if isinstance(body.get("questions"), list) else existing.get("questions", [])
            notes = str(body.get("notes") if body.get("notes") is not None else existing.get("notes", ""))
            voice_prompt = str(body.get("voice_prompt") if body.get("voice_prompt") is not None else existing.get("voice_prompt", ""))
            payload = {"questions": questions, "notes": notes, "voice_prompt": voice_prompt}
            with STATE_LOCK:
                state = db.update_state(
                    {
                        "matter_id": mid,
                        "discovery_json": payload,
                        "gates": {"01": "SPECS_LOCKED"},
                        "event": f"Stage 01 locked {len(questions)} builder discovery specs",
                    }
                )
            self._send_json(200, {"status": "locked", "state": state})
            return

        if path == "/api/stage02/generate":
            with STATE_LOCK:
                state = db.get_state(body.get("matter_id"))
            mid = state["matter_id"]
            slug = safe_slug(mid)
            rev = state.get("revision", "v1.1")
            entity = state.get("entity", "SpatialOps")
            nick = state.get("nickname") or mid
            brief = state.get("intake_summary") or nick
            full_val = float(state.get("full_value_usd") or 220.0)
            quote_val = float(state["quote_usd"]) if state.get("quote_usd") is not None else full_val
            floor_val = float(state.get("overhead_floor_usd") or 65.0)
            tier = state.get("pricing_tier", "PARTNER_25")
            credit_val = max(0.0, round(full_val - quote_val, 2))
            disc = parse_discovery(state)
            questions = disc.get("questions") or fallback_discovery_questions(entity, brief)
            kind = str(body.get("kind") or "all").lower()
            mdir = matter_dir(mid)
            generated: List[str] = []

            if kind in ("spec", "all"):
                spec_name = f"{slug}_Spec_{rev}.md"
                spec_path = os.path.join(mdir, spec_name)
                qa_md = "\n".join(
                    f"- **{q.get('id', 'SPEC')} — {q.get('question', '')}**\n  - Locked Answer: {q.get('answer', '')}"
                    for q in questions
                )
                ai_prompt = (
                    f"Write a concise, practical fabrication/build specification and step-by-step assembly SOP in Markdown "
                    f"for '{nick}' ({entity}). Brief: {brief}.\n"
                    f"Locked specs:\n{qa_md}\n"
                    "Do NOT include placeholder tokens, TODOs, or Google Drive paths. Keep it sharp, builder-ready, under 35 lines."
                )
                ai_text, spec_src = self._ollama_generate(ai_prompt, json_mode=False, num_predict=650, timeout=22)
                ai_text = strip_forbidden_markers(ai_text)
                if ai_text and spec_src == "ollama":
                    spec_md = (
                        f"# {entity} Build Specification — {nick} ({mid} · {rev})\n\n"
                        f"- **Matter ID:** `{mid}`\n"
                        f"- **Entity:** {entity}\n"
                        f"- **Classification:** {'[CLIENT-ISOLATED]' if state.get('isolated') else 'INTERNAL'}\n"
                        f"- **Commercial Parity:** Full Value ${full_val:,.2f} | Tier `{tier}` | Net Locked Quote ${quote_val:,.2f}\n\n"
                        f"## Locked Discovery Specifications\n\n{qa_md}\n\n"
                        f"## Build Plan & Assembly SOP\n\n{ai_text}\n"
                    )
                else:
                    spec_md = (
                        f"# {entity} Build Specification — {nick} ({mid} · {rev})\n\n"
                        f"- **Matter ID:** `{mid}`\n"
                        f"- **Entity:** {entity}\n"
                        f"- **Classification:** {'[CLIENT-ISOLATED]' if state.get('isolated') else 'INTERNAL'}\n"
                        f"- **Scope Brief:** {strip_forbidden_markers(brief)}\n"
                        f"- **Commercial Parity:** Full Value ${full_val:,.2f} | Tier `{tier}` | Courtesy Credit -${credit_val:,.2f} | Net Due ${quote_val:,.2f}\n\n"
                        f"## 1. Locked Discovery Specifications\n\n{qa_md}\n\n"
                        "## 2. Fabrication & Tooling Checklist\n\n"
                        "1. Confirm raw stock caliper thickness matches CAD parameter (`stock_thickness_mm`).\n"
                        "2. Run a single-slot test coupon before cutting full sheets to dial kerf compensation.\n"
                        "3. Deburr, dry-fit interlocking joints, then apply specified surface finish.\n\n"
                        "## 3. Quality Gate & Handoff\n\n"
                        "- Dimensional fit verified against Stage 01 answers.\n"
                        "- Zero sharp edges, wobbles, or unsealed raw faces.\n"
                        "- Package Spec, BOM CSV, parametric CAD/SVG, and compiled Typst Deliverable PDF.\n"
                    )
                with open(spec_path, "w", encoding="utf-8") as sf:
                    sf.write(strip_forbidden_markers(spec_md))
                generated.append(spec_name)

            if kind in ("bom", "all"):
                bom_name = f"{slug}_BOM_Pricing_{rev}.csv"
                bom_path = os.path.join(mdir, bom_name)
                bd_raw = state.get("quote_breakdown") or ""
                bd: Dict[str, Any] = {}
                if isinstance(bd_raw, str) and bd_raw.strip():
                    try:
                        bd = json.loads(bd_raw)
                    except Exception:
                        bd = {}
                rate_map = {
                    "SLCreations": (75.0, 40.0, 50.0, 1.40, 0.0, {"design_hrs": 1.6, "machine_hrs": 0.75, "finish_hrs": 0.70, "bom_usd": 25.0}),
                    "FieldIT": (140.0, 0.0, 0.0, 1.20, 95.0, {"design_hrs": 2.5, "machine_hrs": 0.0, "finish_hrs": 0.0, "bom_usd": 62.5}),
                    "FieldIT-WhiteLabel": (140.0, 0.0, 0.0, 1.20, 95.0, {"design_hrs": 2.5, "machine_hrs": 0.0, "finish_hrs": 0.0, "bom_usd": 62.5}),
                    "Defiant Fungi": (40.0, 0.0, 0.0, 2.50, 0.0, {"design_hrs": 1.5, "machine_hrs": 0.0, "finish_hrs": 0.0, "bom_usd": 48.0}),
                    "SpatialOps": (150.0, 0.0, 0.0, 1.15, 0.0, {"design_hrs": 30.0, "machine_hrs": 0.0, "finish_hrs": 0.0, "bom_usd": 260.87}),
                }
                d_rate, m_rate, f_rate, bom_mult, base_fee, dvals = rate_map.get(entity, rate_map["SpatialOps"])
                dh = float(bd.get("design_hrs", dvals["design_hrs"]))
                mh = float(bd.get("machine_hrs", dvals["machine_hrs"]))
                fh = float(bd.get("finish_hrs", dvals["finish_hrs"]))
                bm = float(bd.get("bom_usd", dvals["bom_usd"]))

                rows = [["Line Item", "Category", "Qty/Hrs", "Unit Rate ($)", "Line Total ($)"]]
                if base_fee > 0:
                    rows.append(["Dispatch / Truck Roll Base", "Base Fee", "1.00", f"{base_fee:.2f}", f"{base_fee:.2f}"])
                if dh > 0 and d_rate > 0:
                    rows.append(["CAD / Design / Engineering Labor", "Labor", f"{dh:.2f} hr", f"{d_rate:.2f}", f"{dh * d_rate:.2f}"])
                if mh > 0 and m_rate > 0:
                    rows.append(["Machine / Fabrication Runtime", "Machine", f"{mh:.2f} hr", f"{m_rate:.2f}", f"{mh * m_rate:.2f}"])
                if fh > 0 and f_rate > 0:
                    rows.append(["Finishing & Assembly", "Labor", f"{fh:.2f} hr", f"{f_rate:.2f}", f"{fh * f_rate:.2f}"])
                mat_total = round(bm * bom_mult, 2)
                rows.append([f"Materials & Consumables (BOM x{bom_mult:.2f})", "Materials", "1 lot", f"{bm:.2f}", f"{mat_total:.2f}"])
                rows.append(["Hard Shop / Overhead Floor", "Memo", "-", "-", f"{floor_val:.2f}"])
                rows.append(["Full Custom Value Subtotal", "Subtotal", "-", "-", f"{full_val:.2f}"])
                if credit_val > 0:
                    rows.append([f"Courtesy / Tier Credit ({tier})", "Credit", "-", "-", f"-{credit_val:.2f}"])
                rows.append(["Net Locked Quote Total", "TOTAL", "-", "-", f"{quote_val:.2f}"])

                with open(bom_path, "w", encoding="utf-8", newline="") as bf:
                    writer = csv.writer(bf)
                    writer.writerows(rows)
                generated.append(bom_name)

            if kind in ("cad", "all"):
                scad_name = f"{slug}_Parametric_{rev}.scad"
                svg_name = f"{slug}_LaserLayout_{rev}.svg"
                scad_path = os.path.join(mdir, scad_name)
                svg_path = os.path.join(mdir, svg_name)
                is_tree = any(w in f"{brief} {nick}".lower() for w in ("tree", "jewelry", "stand", "ring", "earring"))

                if is_tree:
                    scad_src = f"""// =====================================================================
// {entity} — Parametric Slot-Fit Jewelry Tree + Ring Dish Base
// Matter: {mid} ({nick}) | Revision: {rev}
// Export 2D DXF/SVG for laser cutting by setting render_mode = "2d_laser_projection"
// =====================================================================

/* [Render Mode] */
render_mode = "3d_assembly"; // ["3d_assembly", "2d_laser_projection"]

/* [Material & Kerf] */
stock_thickness_mm = 3.175;  // 1/8 inch plywood or acrylic
kerf_mm = 0.12;              // Dial after single-slot coupon test
base_thickness_mm = 6.0;

/* [Overall Geometry] */
total_height_mm = 240;
base_diameter_mm = 130;
dish_rim_mm = 8;
trunk_base_width_mm = 54;
trunk_top_width_mm = 16;
branch_tiers = 3;
earring_hole_d_mm = 2.6;

slot_w = stock_thickness_mm - kerf_mm;
$fn = 72;

module ring_dish_base() {{
    difference() {{
        union() {{
            cylinder(d = base_diameter_mm, h = base_thickness_mm);
            translate([0, 0, base_thickness_mm])
                difference() {{
                    cylinder(d = base_diameter_mm, h = dish_rim_mm);
                    translate([0, 0, -0.5])
                        cylinder(d = base_diameter_mm - 12, h = dish_rim_mm + 1);
                }}
        }}
        // Cross slots for interlocking trunk panels
        translate([0, 0, base_thickness_mm / 2 + 1]) {{
            cube([trunk_base_width_mm - 2, slot_w, base_thickness_mm + 6], center = true);
            rotate([0, 0, 90])
                cube([trunk_base_width_mm - 2, slot_w, base_thickness_mm + 6], center = true);
        }}
    }}
}}

module trunk_half_2d(upper_slot = false) {{
    difference() {{
        union() {{
            // Tapered central trunk
            polygon([
                [-trunk_base_width_mm / 2, 0],
                [ trunk_base_width_mm / 2, 0],
                [ trunk_top_width_mm / 2, total_height_mm],
                [-trunk_top_width_mm / 2, total_height_mm]
            ]);
            // Swept branch tiers
            for (t = [0 : branch_tiers - 1]) {{
                y = total_height_mm * (0.42 + t * 0.19);
                span = 76 - t * 14;
                for (side = [-1, 1]) {{
                    hull() {{
                        translate([side * 6, y]) circle(d = 14 - t * 1.5);
                        translate([side * span, y + 26]) circle(d = 9 - t * 1.0);
                    }}
                    // Anti-slip tip notch nub
                    translate([side * (span - 2), y + 31]) circle(d = 6.5);
                }}
            }}
        }}
        // Earring perforation grid on lower branches
        for (t = [0 : 1]) {{
            y = total_height_mm * (0.45 + t * 0.19);
            for (side = [-1, 1])
                for (k = [1 : 3])
                    translate([side * (16 + k * 14), y + k * 5])
                        circle(d = earring_hole_d_mm);
        }}
        // Half-lap interlocking slot
        if (upper_slot) {{
            translate([-slot_w / 2, total_height_mm / 2])
                square([slot_w, total_height_mm / 2 + 2]);
        }} else {{
            translate([-slot_w / 2, -1])
                square([slot_w, total_height_mm / 2 + 1]);
        }}
    }}
}}

if (render_mode == "3d_assembly") {{
    color([0.0, 0.95, 1.0, 0.9]) ring_dish_base();
    color([0.82, 0.19, 0.94, 0.9])
        translate([0, -stock_thickness_mm / 2, base_thickness_mm])
            rotate([90, 0, 0]) linear_extrude(stock_thickness_mm) trunk_half_2d(false);
    color([0.49, 0.83, 0.99, 0.9])
        translate([stock_thickness_mm / 2, 0, base_thickness_mm])
            rotate([90, 0, 90]) linear_extrude(stock_thickness_mm) trunk_half_2d(true);
}} else {{
    // Flat 2D laser sheet layout
    trunk_half_2d(false);
    translate([165, 0]) trunk_half_2d(true);
    translate([82, -85]) difference() {{
        circle(d = base_diameter_mm);
        square([trunk_base_width_mm - 2, slot_w], center = true);
        rotate([0, 0, 90]) square([trunk_base_width_mm - 2, slot_w], center = true);
    }}
}}
"""
                    svg_src = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 340" width="640" height="340" role="img" aria-label="{nick} Laser Cut Layout">
  <rect width="640" height="340" fill="#0B0A10"/>
  <g stroke="#334155" stroke-width="0.6" opacity="0.5">
    <path d="M0 40H640M0 80H640M0 120H640M0 160H640M0 200H640M0 240H640M0 280H640"/>
    <path d="M80 0V340M160 0V340M240 0V340M320 0V340M400 0V340M480 0V340M560 0V340"/>
  </g>
  <text x="20" y="26" fill="#00F2FF" font-family="monospace" font-size="12">{entity.upper()} // {mid} — {nick} (2D LASER PREVIEW · 3.175mm)</text>
  <!-- Panel A: Lower Slot Trunk -->
  <g transform="translate(130,300)" fill="rgba(0,242,255,0.08)" stroke="#00F2FF" stroke-width="2">
    <path d="M-24 0 L24 0 L10 -220 L-10 -220 Z"/>
    <path d="M-8 -110 L-72 -140 M8 -110 L72 -140 M-8 -155 L-58 -182 M8 -155 L58 -182 M-7 -196 L-44 -216 M7 -196 L44 -216" stroke-width="8" stroke-linecap="round"/>
    <line x1="0" y1="0" x2="0" y2="-110" stroke="#D030F0" stroke-width="3"/>
    <text x="-48" y="22" fill="#CBD5E1" stroke="none" font-family="monospace" font-size="10">PANEL A · LOWER SLOT</text>
  </g>
  <!-- Panel B: Upper Slot Trunk -->
  <g transform="translate(335,300)" fill="rgba(208,48,240,0.08)" stroke="#D030F0" stroke-width="2">
    <path d="M-24 0 L24 0 L10 -220 L-10 -220 Z"/>
    <path d="M-8 -110 L-72 -140 M8 -110 L72 -140 M-8 -155 L-58 -182 M8 -155 L58 -182 M-7 -196 L-44 -216 M7 -196 L44 -216" stroke-width="8" stroke-linecap="round"/>
    <line x1="0" y1="-110" x2="0" y2="-220" stroke="#00F2FF" stroke-width="3"/>
    <text x="-48" y="22" fill="#CBD5E1" stroke="none" font-family="monospace" font-size="10">PANEL B · UPPER SLOT</text>
  </g>
  <!-- Base Ring Dish -->
  <g transform="translate(530,185)">
    <circle r="72" fill="rgba(125,211,252,0.07)" stroke="#7DD3FC" stroke-width="2"/>
    <circle r="64" fill="none" stroke="#334155" stroke-width="1.2" stroke-dasharray="5 4"/>
    <rect x="-26" y="-2.5" width="52" height="5" fill="none" stroke="#00F2FF" stroke-width="1.6"/>
    <rect x="-2.5" y="-26" width="5" height="52" fill="none" stroke="#D030F0" stroke-width="1.6"/>
    <text x="-48" y="96" fill="#CBD5E1" font-family="monospace" font-size="10">BASE DISH · 130mm Ø</text>
  </g>
</svg>"""
                else:
                    scad_src = f"""// =====================================================================
// {entity} — Parametric Enclosure / Mounting Plate
// Matter: {mid} ({nick}) | Revision: {rev}
// =====================================================================

/* [Outer Envelope] */
length_mm = 150;
width_mm = 110;
wall_mm = 3.0;
height_mm = 38;
corner_r_mm = 6;
mount_hole_d_mm = 3.4;  // M3 clearance
standoff_inset_mm = 8;

$fn = 48;

module rounded_plate(l, w, h, r) {{
    hull() {{
        for (x = [-l/2 + r, l/2 - r], y = [-w/2 + r, w/2 - r])
            translate([x, y, 0]) cylinder(r = r, h = h);
    }}
}}

difference() {{
    rounded_plate(length_mm, width_mm, height_mm, corner_r_mm);
    translate([0, 0, wall_mm])
        rounded_plate(length_mm - 2*wall_mm, width_mm - 2*wall_mm, height_mm, max(1, corner_r_mm - wall_mm));
    for (x = [-length_mm/2 + standoff_inset_mm, length_mm/2 - standoff_inset_mm],
         y = [-width_mm/2 + standoff_inset_mm, width_mm/2 - standoff_inset_mm])
        translate([x, y, -1]) cylinder(d = mount_hole_d_mm, h = wall_mm + 2);
}}
"""
                    svg_src = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 300" width="640" height="300" role="img" aria-label="{nick} Plate Layout">
  <rect width="640" height="300" fill="#0B0A10"/>
  <text x="20" y="28" fill="#00F2FF" font-family="monospace" font-size="12">{entity.upper()} // {mid} — {nick} (ENCLOSURE / PLATE PREVIEW)</text>
  <rect x="120" y="60" width="400" height="200" rx="16" fill="rgba(0,242,255,0.06)" stroke="#00F2FF" stroke-width="2"/>
  <rect x="136" y="76" width="368" height="168" rx="10" fill="none" stroke="#D030F0" stroke-width="1.5" stroke-dasharray="6 4"/>
  <circle cx="148" cy="88" r="5" fill="none" stroke="#7DD3FC" stroke-width="1.5"/>
  <circle cx="492" cy="88" r="5" fill="none" stroke="#7DD3FC" stroke-width="1.5"/>
  <circle cx="148" cy="232" r="5" fill="none" stroke="#7DD3FC" stroke-width="1.5"/>
  <circle cx="492" cy="232" r="5" fill="none" stroke="#7DD3FC" stroke-width="1.5"/>
  <text x="235" y="165" fill="#CBD5E1" font-family="monospace" font-size="13">150mm × 110mm × 38mm</text>
</svg>"""
                with open(scad_path, "w", encoding="utf-8") as cf:
                    cf.write(scad_src)
                with open(svg_path, "w", encoding="utf-8") as vf:
                    vf.write(svg_src)
                generated.extend([scad_name, svg_name])

            with STATE_LOCK:
                state = db.update_state(
                    {
                        "matter_id": mid,
                        "gates": {"02": "FILES_PRODUCED"},
                        "event": f"Stage 02 generated {', '.join(generated)}",
                    }
                )
            self._send_json(200, {"generated": generated, "files": list_matter_files(mid), "state": state})
            return

        if path == "/api/stage02/revise":
            with STATE_LOCK:
                state = db.get_state(body.get("matter_id"))
            mid = state["matter_id"]
            slug = safe_slug(mid)
            entity = state.get("entity", "SpatialOps")
            nick = state.get("nickname") or mid
            brief = state.get("intake_summary") or nick
            feedback = str(body.get("feedback") or "").strip()
            if not feedback:
                self._send_json(400, {"error": "feedback is required"})
                return

            cur_rev = str(state.get("revision") or "v1.1")
            m_rev = re.match(r"^v?(\d+)\.(\d+)$", cur_rev.strip(), flags=re.IGNORECASE)
            if m_rev:
                new_rev = f"v{int(m_rev.group(1))}.{int(m_rev.group(2)) + 1}"
            else:
                new_rev = "v1.2"

            fb = feedback.lower()
            branchier = any(k in fb for k in ("branch", "twig", "fork", "fuller", "more hook", "organic", "dense", "tree"))
            taller = any(k in fb for k in ("tall", "high", "height", "crown", "longer"))
            wider = any(k in fb for k in ("wide", "span", "big", "larger", "broad"))
            thicker = any(k in fb for k in ("thick", "heavy", "sturd", "strong"))

            branch_tiers = 5 if branchier else 3
            total_height = 275 if taller else (255 if branchier else 240)
            base_diameter = 148 if wider else (138 if branchier else 130)
            stock_mm = 4.5 if thicker else 3.175
            sub_forks = branchier

            mdir = matter_dir(mid)
            scad_name = f"{slug}_Parametric_{new_rev}.scad"
            svg_name = f"{slug}_LaserLayout_{new_rev}.svg"
            scad_path = os.path.join(mdir, scad_name)
            svg_path = os.path.join(mdir, svg_name)

            scad_src = f"""// =====================================================================
// {entity} — Parametric Jewelry Tree ({new_rev} · Client Revision)
// Matter: {mid} ({nick}) | Previous: {cur_rev}
// Feedback: {strip_forbidden_markers(feedback)}
// Export 2D DXF/SVG for laser cutting by setting render_mode = "2d_laser_projection"
// =====================================================================

/* [Render Mode] */
render_mode = "3d_assembly"; // ["3d_assembly", "2d_laser_projection"]

/* [Material & Kerf] */
stock_thickness_mm = {stock_mm};
kerf_mm = 0.12;
base_thickness_mm = 6.0;

/* [Revised Geometry Parameters] */
total_height_mm = {total_height};
base_diameter_mm = {base_diameter};
dish_rim_mm = 8;
trunk_base_width_mm = 56;
trunk_top_width_mm = 14;
branch_tiers = {branch_tiers};
enable_secondary_forks = {"true" if sub_forks else "false"};
earring_hole_d_mm = 2.6;

slot_w = stock_thickness_mm - kerf_mm;
$fn = 72;

module ring_dish_base() {{
    difference() {{
        union() {{
            cylinder(d = base_diameter_mm, h = base_thickness_mm);
            translate([0, 0, base_thickness_mm])
                difference() {{
                    cylinder(d = base_diameter_mm, h = dish_rim_mm);
                    translate([0, 0, -0.5])
                        cylinder(d = base_diameter_mm - 12, h = dish_rim_mm + 1);
                }}
        }}
        translate([0, 0, base_thickness_mm / 2 + 1]) {{
            cube([trunk_base_width_mm - 2, slot_w, base_thickness_mm + 6], center = true);
            rotate([0, 0, 90])
                cube([trunk_base_width_mm - 2, slot_w, base_thickness_mm + 6], center = true);
        }}
    }}
}}

module trunk_half_2d(upper_slot = false) {{
    difference() {{
        union() {{
            polygon([
                [-trunk_base_width_mm / 2, 0],
                [ trunk_base_width_mm / 2, 0],
                [ trunk_top_width_mm / 2, total_height_mm],
                [-trunk_top_width_mm / 2, total_height_mm]
            ]);
            for (t = [0 : branch_tiers - 1]) {{
                y = total_height_mm * (0.32 + t * (0.58 / max(1, branch_tiers - 1)));
                span = 88 - t * 11;
                for (side = [-1, 1]) {{
                    hull() {{
                        translate([side * 6, y]) circle(d = 12 - t * 0.9);
                        translate([side * span, y + 26 + (t % 2) * 8]) circle(d = 7.5 - t * 0.5);
                    }}
                    translate([side * (span - 2), y + 32 + (t % 2) * 8]) circle(d = 6.0);
                    if (enable_secondary_forks) {{
                        hull() {{
                            translate([side * (span * 0.52), y + 14]) circle(d = 6.5);
                            translate([side * (span * 0.72), y + 42]) circle(d = 4.5);
                        }}
                        hull() {{
                            translate([side * (span * 0.68), y + 18]) circle(d = 5.5);
                            translate([side * (span + 12), y + 6]) circle(d = 4.2);
                        }}
                    }}
                }}
            }}
        }}
        if (upper_slot) {{
            translate([-slot_w / 2, total_height_mm / 2])
                square([slot_w, total_height_mm / 2 + 2]);
        }} else {{
            translate([-slot_w / 2, -1])
                square([slot_w, total_height_mm / 2 + 1]);
        }}
    }}
}}

if (render_mode == "3d_assembly") {{
    color([0.0, 0.95, 1.0, 0.9]) ring_dish_base();
    color([0.82, 0.19, 0.94, 0.9])
        translate([0, -stock_thickness_mm / 2, base_thickness_mm])
            rotate([90, 0, 0]) linear_extrude(stock_thickness_mm) trunk_half_2d(false);
    color([0.49, 0.83, 0.99, 0.9])
        translate([stock_thickness_mm / 2, 0, base_thickness_mm])
            rotate([90, 0, 90]) linear_extrude(stock_thickness_mm) trunk_half_2d(true);
}} else {{
    trunk_half_2d(false);
    translate([180, 0]) trunk_half_2d(true);
}}
"""

            def build_tree_paths(stroke_col: str, slot_col: str, slot_y1: int, slot_y2: int) -> str:
                parts = ['<path d="M-24 0 L24 0 L8 -230 L-8 -230 Z"/>']
                for t in range(branch_tiers):
                    y = -int(78 + t * (135 / max(1, branch_tiers - 1)))
                    span = 84 - t * 10
                    lift = 24 + (t % 2) * 8
                    for sgn in (-1, 1):
                        parts.append(
                            f'<path d="M{sgn*6} {y} L{sgn*span} {y-lift}" stroke="{stroke_col}" stroke-width="6.5" stroke-linecap="round"/>'
                        )
                        parts.append(f'<circle cx="{sgn*(span-1)}" cy="{y-lift-5}" r="3.2" fill="{stroke_col}" stroke="none"/>')
                        if sub_forks:
                            fx = int(sgn * span * 0.56)
                            fy = y - int(lift * 0.52)
                            parts.append(
                                f'<path d="M{fx} {fy} L{int(sgn*span*0.76)} {fy-24}" stroke="{stroke_col}" stroke-width="3.6" stroke-linecap="round"/>'
                            )
                            parts.append(
                                f'<path d="M{int(sgn*span*0.66)} {y-int(lift*0.66)} L{sgn*(span+10)} {y-6}" stroke="{stroke_col}" stroke-width="3.2" stroke-linecap="round"/>'
                            )
                parts.append(f'<line x1="0" y1="{slot_y1}" x2="0" y2="{slot_y2}" stroke="{slot_col}" stroke-width="3"/>')
                return "\n    ".join(parts)

            pa = build_tree_paths("#00F2FF", "#D030F0", 0, -115)
            pb = build_tree_paths("#D030F0", "#00F2FF", -115, -230)
            svg_src = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 350" width="640" height="350" role="img" aria-label="{nick} {new_rev} Laser Cut Layout">
  <rect width="640" height="350" fill="#0B0A10"/>
  <g stroke="#334155" stroke-width="0.6" opacity="0.45">
    <path d="M0 40H640M0 80H640M0 120H640M0 160H640M0 200H640M0 240H640M0 280H640M0 320H640"/>
    <path d="M80 0V350M160 0V350M240 0V350M320 0V350M400 0V350M480 0V350M560 0V350"/>
  </g>
  <text x="20" y="24" fill="#00F2FF" font-family="monospace" font-size="11.5">{entity.upper()} // {mid} — {nick} ({new_rev.upper()} · {branch_tiers} TIERS{" + FORKS" if sub_forks else ""})</text>
  <text x="20" y="40" fill="#CBD5E1" font-family="monospace" font-size="10">FEEDBACK: {strip_forbidden_markers(feedback)[:76].replace("<","").replace(">","")}</text>
  <g transform="translate(135,305)" fill="rgba(0,242,255,0.08)" stroke="#00F2FF" stroke-width="2">
    {pa}
    <text x="-52" y="24" fill="#CBD5E1" stroke="none" font-family="monospace" font-size="10">PANEL A · LOWER SLOT</text>
  </g>
  <g transform="translate(345,305)" fill="rgba(208,48,240,0.08)" stroke="#D030F0" stroke-width="2">
    {pb}
    <text x="-52" y="24" fill="#CBD5E1" stroke="none" font-family="monospace" font-size="10">PANEL B · UPPER SLOT</text>
  </g>
  <g transform="translate(538,195)">
    <circle r="72" fill="rgba(125,211,252,0.07)" stroke="#7DD3FC" stroke-width="2"/>
    <circle r="64" fill="none" stroke="#334155" stroke-width="1.2" stroke-dasharray="5 4"/>
    <rect x="-26" y="-2.5" width="52" height="5" fill="none" stroke="#00F2FF" stroke-width="1.6"/>
    <rect x="-2.5" y="-26" width="5" height="52" fill="none" stroke="#D030F0" stroke-width="1.6"/>
    <text x="-52" y="96" fill="#CBD5E1" font-family="monospace" font-size="10">BASE DISH · {base_diameter}mm Ø</text>
  </g>
</svg>"""
            with open(scad_path, "w", encoding="utf-8") as cf:
                cf.write(scad_src)
            with open(svg_path, "w", encoding="utf-8") as vf:
                vf.write(svg_src)

            # Compute revision cap / overage & check for reference photo
            cur_files = list_matter_files(mid)
            rev_count = max(0, int(m_rev.group(2)) - 1) if m_rev else 1
            included_revs = 1
            overage_count = max(0, rev_count - included_revs)
            extra_fee_usd = round(overage_count * 40.0, 2)
            has_ref = any(f["name"].lower().endswith((".png", ".jpg", ".jpeg", ".webp")) for f in cur_files)
            fee_note = f" | OVERAGE +${extra_fee_usd:.2f}" if overage_count > 0 else ""

            with STATE_LOCK:
                state = db.update_state(
                    {
                        "matter_id": mid,
                        "revision": new_rev,
                        "gates": {"02": "REVISED_" + new_rev.upper().replace(".", "_")},
                        "event": f"Stage 02 revised {cur_rev} -> {new_rev} ({feedback[:70]}){fee_note}",
                    }
                )
            self._send_json(
                200,
                {
                    "revision": new_rev,
                    "previous_revision": cur_rev,
                    "feedback": feedback,
                    "revision_stats": {
                        "rev_count": rev_count,
                        "included_revs": included_revs,
                        "overage_count": overage_count,
                        "extra_fee_usd": extra_fee_usd,
                        "has_reference_photo": has_ref,
                    },
                    "params": {
                        "branch_tiers": branch_tiers,
                        "secondary_forks": sub_forks,
                        "total_height_mm": total_height,
                        "base_diameter_mm": base_diameter,
                        "stock_thickness_mm": stock_mm,
                    },
                    "generated": [scad_name, svg_name],
                    "files": cur_files,
                    "state": state,
                },
            )
            return

        if path == "/api/stage02/save":
            with STATE_LOCK:
                state = db.get_state(body.get("matter_id"))
            mid = state["matter_id"]
            safe_name = safe_slug_filename(str(body.get("name") or ""))
            if not safe_name:
                self._send_json(400, {"error": "valid filename is required"})
                return
            mdir = matter_dir(mid)
            fpath = os.path.join(mdir, safe_name)
            if isinstance(body.get("base64_data"), str) and body["base64_data"].strip():
                b64 = body["base64_data"].strip()
                if "," in b64:
                    b64 = b64.split(",", 1)[1]
                raw_bytes = base64.b64decode(b64)
                with open(fpath, "wb") as bf:
                    bf.write(raw_bytes)
            else:
                text_content = str(body.get("content") or "")
                with open(fpath, "w", encoding="utf-8") as tf:
                    tf.write(text_content)
            size = os.path.getsize(fpath)
            with STATE_LOCK:
                db.update_state(
                    {
                        "matter_id": mid,
                        "gates": {"02": "FILES_PRODUCED"},
                        "event": f"Stage 02 saved {safe_name} ({size} bytes)",
                    }
                )
            self._send_json(200, {"saved": safe_name, "bytes": size, "files": list_matter_files(mid)})
            return

        if path == "/api/stage02c/compile":
            import subprocess
            with STATE_LOCK:
                state = db.get_state(body.get("matter_id"))
            mid = state["matter_id"]
            slug = safe_slug(mid)
            nick = state.get("nickname") or ""
            brief = state.get("intake_summary") or ""
            rev = state.get("revision", "v1.1")
            entity = state.get("entity", "SpatialOps")
            white_label = bool(body.get("white_label", False)) or entity == "FieldIT-WhiteLabel"
            brand_key_in = str(body.get("brand_override") or entity)
            brand = branding.load_brand(brand_key_in, white_label=white_label)
            classification = "CLIENT-ISOLATED" if state.get("isolated") else "INTERNAL"
            full_val = float(state.get("full_value_usd") or state.get("quote_usd") or 220.0)
            quote_val = float(state["quote_usd"]) if state.get("quote_usd") is not None else full_val
            credit_val = max(0.0, round(full_val - quote_val, 2))
            tier = str(state.get("pricing_tier", "PARTNER_25"))
            mdir = matter_dir(mid)

            typ_path = os.path.join(db.DATA_DIR, f"{slug}_Deliverable_{rev}.typ")
            pdf_path = os.path.join(db.DATA_DIR, f"{slug}_Deliverable_{rev}.pdf")
            disc = parse_discovery(state)
            questions = disc.get("questions") or []

            # Read produced Spec & BOM from matter workspace if present
            spec_text = ""
            spec_cand = os.path.join(mdir, f"{slug}_Spec_{rev}.md")
            if os.path.isfile(spec_cand):
                with open(spec_cand, "r", encoding="utf-8", errors="replace") as sf:
                    spec_text = strip_forbidden_markers(sf.read()).strip()

            bom_lines = ""
            bom_cand = os.path.join(mdir, f"{slug}_BOM_Pricing_{rev}.csv")
            if os.path.isfile(bom_cand):
                with open(bom_cand, "r", encoding="utf-8", errors="replace") as bf:
                    bom_lines = strip_forbidden_markers(bf.read()).strip()

            # Check for latest schematic SVG (exact rev first, else newest)
            svg_rel_typst = ""
            svg_name_found = ""
            svg_cand = os.path.join(mdir, f"{slug}_LaserLayout_{rev}.svg")
            if os.path.isfile(svg_cand):
                svg_rel_typst = branding.typst_asset_path(svg_cand)
                svg_name_found = os.path.basename(svg_cand)

            kpi_block = (
                "#kpi_grid((\n"
                f'  (label: "FULL CUSTOM VALUE", value: "${full_val:,.2f}", note: "Baseline scope valuation"),\n'
                f'  (label: "TIER / CREDIT", value: "-${credit_val:,.2f}", note: {typst_str(tier)}),\n'
                f'  (label: "NET LOCKED QUOTE", value: "${quote_val:,.2f}", note: "Commercial parity locked"),\n'
                f'  (label: "QA & FIREWALL", value: "PASS", note: {typst_str(classification)}),\n'
                "))\n"
            )

            qa_block = '#section_bar("01", "Project Scope & Locked Discovery Specifications")\n'
            if brief:
                qa_block += f'#callout_box("SCOPE BRIEF", {typst_str(strip_forbidden_markers(brief))})\n#v(4pt)\n'
            if questions:
                q_rows = ",\n    ".join(
                    f"({typst_str(q.get('id', 'SPEC'))}, {typst_str(strip_forbidden_markers(q.get('question', '')))}, {typst_str(strip_forbidden_markers(q.get('answer', '')))},)"
                    for q in questions
                )
                qa_block += (
                    "#brand_table(\n"
                    "  columns: (68pt, 1fr, 1.2fr),\n"
                    "  headers: (\"SPEC ID\", \"SPECIFICATION QUESTION\", \"LOCKED ENGINEERING ANSWER\"),\n"
                    f"  rows: (\n    {q_rows},\n  ),\n"
                    ")\n"
                )
            elif not brief:
                qa_block += f"{typst_escape(nick or mid)}\n"

            spec_block = ""
            if spec_text:
                spec_block = (
                    '\n#section_bar("02", "Build Specification & Assembly SOP")\n'
                    f"{md_to_typst(spec_text, drop_h1=True)}\n"
                )

            bom_block = '\n#section_bar("03", "Commercial Value & Bill of Materials")\n'
            bom_table_markup = csv_bom_to_typst_table(bom_lines)
            if bom_table_markup:
                bom_block += bom_table_markup
            else:
                fallback_rows = [
                    f'("Full Custom Value", "Subtotal", "-", "-", "${full_val:,.2f}",)',
                ]
                if credit_val > 0:
                    fallback_rows.append(f'({typst_str(f"Courtesy / Tier Credit ({tier})")}, "Credit", "-", "-", "-${credit_val:,.2f}",)')
                fallback_rows.append(f'("Net Locked Quote Total", "TOTAL", "-", "-", "${quote_val:,.2f}",)')
                bom_block += (
                    "#brand_table(\n"
                    "  columns: (1fr, 74pt, 56pt, 68pt, 74pt),\n"
                    "  aligns: (left, left, right, right, right),\n"
                    "  headers: (\"Line Item\", \"Category\", \"Qty/Hrs\", \"Unit Rate ($)\", \"Line Total ($)\"),\n"
                    f"  total_row_idx: {len(fallback_rows) - 1},\n"
                    "  rows: (\n    " + ",\n    ".join(fallback_rows) + ",\n  ),\n"
                    ")\n"
                )

            if svg_rel_typst:
                bom_block += (
                    "\n#v(8pt)\n"
                    "#block(width: 100%, fill: rgb(\"#0B0A10\"), radius: 5pt, inset: 8pt, stroke: 0.75pt + brand_rule, breakable: false)[\n"
                    f'  #text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_rule)[SCHEMATIC PREVIEW · {typst_escape(svg_name_found)}]\n'
                    "  #v(4pt)\n"
                    f'  #image({typst_str(svg_rel_typst)}, width: 100%, fit: "contain")\n'
                    "]\n"
                )

            cur_files = list_matter_files(mid)
            manifest_block = '\n#section_bar("04", "Produced Project Files & CAD Artifacts")\n'
            if cur_files:
                f_rows = ",\n    ".join(
                    f"({typst_str(fi['name'])}, {typst_str(fi['scope'].upper())}, {typst_str(format(fi['bytes'], ',') + ' B')},)"
                    for fi in cur_files
                )
                manifest_block += (
                    "#brand_table(\n"
                    "  columns: (1fr, 80pt, 72pt),\n"
                    "  aligns: (left, center, right),\n"
                    "  headers: (\"ARTIFACT FILENAME\", \"SCOPE\", \"SIZE\"),\n"
                    f"  rows: (\n    {f_rows},\n  ),\n"
                    ")\n"
                )
            else:
                manifest_block += "#callout_box(\"ARTIFACTS\", \"No additional workspace files attached yet.\")\n"

            theme_import = branding.typst_template_import_path()
            ts_now = db.utc_now()
            typ_source = (
                f'#import "{theme_import}": *\n'
                f'#show: brand_page_setup.with(doc_code: {typst_str(f"{mid} DELIVERABLE")}, classification: {typst_str(classification)}, rev: {typst_str(rev)})\n\n'
                f'#doc_masthead(\n'
                f'  "STAGE 02C · DELIVERABLE PACKAGE",\n'
                f'  {typst_str(nick or mid)},\n'
                f'  subtitle: {typst_str(f"Matter {mid}")},\n'
                f'  matter_id: {typst_str(mid)},\n'
                f'  rev: {typst_str(rev)},\n'
                f'  classification: {typst_str(classification)},\n'
                f'  timestamp: {typst_str(ts_now)},\n'
                f')\n\n'
                f'{kpi_block}\n{qa_block}\n{spec_block}\n{bom_block}\n{manifest_block}\n'
            )
            with open(typ_path, "w", encoding="utf-8") as f:
                f.write(typ_source)

            # Pre-compile QA scan
            qa_issues = []
            for marker in ("TODO", "PLACEHOLDER", "/content/drive/"):
                if marker in typ_source:
                    qa_issues.append(f"Detected forbidden marker: {marker}")

            if qa_issues:
                self._send_json(422, {"status": "HOLD", "exit_code": 1, "issues": qa_issues})
                return

            try:
                ver = subprocess.check_output(["typst", "--version"], text=True).strip()
                cmd = branding.typst_compile_cmd(typ_path, pdf_path, brand_key_in, white_label=white_label)
                subprocess.check_call(cmd)
                shutil.copy2(pdf_path, os.path.join(mdir, os.path.basename(pdf_path)))
                pdf_bytes = os.path.getsize(pdf_path)
                pdf_name = os.path.basename(pdf_path)
                pdf_url = f"/api/stage02/file?matter_id={urllib.parse.quote(mid)}&name={urllib.parse.quote(pdf_name)}"
                stdout = (
                    f"$ typst --version -> {ver}\n"
                    f"[BRAND] entity={brand['entity']} display='{brand['display_name']}' logo={'yes' if brand['logo_path'] else 'none'}\n"
                    f"[QA] scanning {os.path.basename(typ_path)} for forbidden tokens & raw Drive path leaks... PASS\n"
                    f"[INFO] embedded {len(questions)} locked specs, spec={bool(spec_text)}, bom={bool(bom_lines)}, svg={bool(svg_rel_typst)}, files={len(cur_files)}\n"
                    f"$ typst compile {os.path.basename(typ_path)} {pdf_name}\n"
                    f"[OK] compiled {pdf_name} ({pdf_bytes} bytes) · EXIT CODE: 0 (PASS)"
                )
                with STATE_LOCK:
                    state = db.update_state(
                        {
                            "matter_id": mid,
                            "gates": {"02c": "PASS"},
                            "event": f"Stage 02c compiled {pdf_name} ({pdf_bytes} bytes · brand={brand['entity']})",
                        }
                    )
                self._send_json(
                    200,
                    {
                        "status": "PASS",
                        "exit_code": 0,
                        "typst_version": ver,
                        "brand": brand["entity"],
                        "pdf_file": pdf_name,
                        "pdf_bytes": pdf_bytes,
                        "pdf_url": pdf_url,
                        "stdout": stdout,
                        "state": state,
                    },
                )
            except Exception as e:
                self._send_json(500, {"status": "ERROR", "exit_code": 1, "error": str(e)})
            return

        if path == "/api/stage03m2/invoice":
            import subprocess
            with STATE_LOCK:
                state = db.get_state(body.get("matter_id"))
            mid = state["matter_id"]
            slug = safe_slug(mid)
            nick = state.get("nickname") or ""
            summary = strip_forbidden_markers(state.get("intake_summary") or "")
            rev = state.get("revision", "v1.1")
            entity = state.get("entity", "SpatialOps")
            white_label = bool(body.get("white_label", False)) or entity == "FieldIT-WhiteLabel"
            brand_key_in = str(body.get("brand_override") or entity)
            brand = branding.load_brand(brand_key_in, white_label=white_label)
            classification = "CLIENT-ISOLATED" if state.get("isolated") else "INTERNAL"
            tier = str(body.get("pricing_tier") or state.get("pricing_tier", "PARTNER_25"))
            amount = float(body["quote_usd"]) if body.get("quote_usd") is not None else float(state.get("quote_usd", 165.0))
            full_val = float(body["full_value_usd"]) if body.get("full_value_usd") is not None else float(state.get("full_value_usd") or max(amount, 220.0))
            credit_val = max(0.0, round(full_val - amount, 2))

            inv_name = f"INV-{mid}_{rev}"
            typ_path = os.path.join(db.DATA_DIR, f"{inv_name}.typ")
            pdf_path = os.path.join(db.DATA_DIR, f"{inv_name}.pdf")
            draft_path = os.path.join(db.DATA_DIR, f"{inv_name}_gmail_draft.json")

            issuer = brand["issuer_line"]
            display_name = brand["display_name"]
            project_line = f"{nick} ({mid})" if nick else mid
            ts_now = db.utc_now()

            # Read BOM CSV if produced so invoice itemizes actual line items
            bom_cand = os.path.join(matter_dir(mid), f"{slug}_BOM_Pricing_{rev}.csv")
            bom_table_markup = ""
            if os.path.isfile(bom_cand):
                with open(bom_cand, "r", encoding="utf-8", errors="replace") as bf:
                    bom_table_markup = csv_bom_to_typst_table(strip_forbidden_markers(bf.read()))
            if not bom_table_markup:
                inv_rows = [
                    f'({typst_str(f"Project Execution — {project_line}")}, "Services", "1 lot", "${full_val:,.2f}", "${full_val:,.2f}",)',
                ]
                if credit_val > 0:
                    inv_rows.append(f'({typst_str(f"Courtesy / Tier Credit ({tier})")}, "Credit", "-", "-", "-${credit_val:,.2f}",)')
                inv_rows.append(f'("Net Amount Due", "TOTAL", "-", "-", "${amount:,.2f}",)')
                bom_table_markup = (
                    "#brand_table(\n"
                    "  columns: (1fr, 74pt, 56pt, 68pt, 74pt),\n"
                    "  aligns: (left, left, right, right, right),\n"
                    "  headers: (\"Line Item\", \"Category\", \"Qty/Hrs\", \"Unit Rate ($)\", \"Line Total ($)\"),\n"
                    f"  total_row_idx: {len(inv_rows) - 1},\n"
                    "  rows: (\n    " + ",\n    ".join(inv_rows) + ",\n  ),\n"
                    ")\n"
                )

            theme_import = branding.typst_template_import_path()
            inv_typ = (
                f'#import "{theme_import}": *\n'
                f'#show: brand_page_setup.with(doc_code: {typst_str(inv_name)}, classification: {typst_str(classification)}, rev: {typst_str(rev)})\n\n'
                f'#doc_masthead(\n'
                f'  "STAGE 03-M2 · COMMERCIAL INVOICE",\n'
                f'  {typst_str(f"Invoice {inv_name}")},\n'
                f'  subtitle: {typst_str(project_line)},\n'
                f'  matter_id: {typst_str(mid)},\n'
                f'  rev: {typst_str(rev)},\n'
                f'  classification: {typst_str(classification)},\n'
                f'  timestamp: {typst_str(ts_now)},\n'
                f')\n\n'
                '#grid(columns: (1fr, 1fr), gutter: 10pt,\n'
                f'  callout_box("ISSUED BY", {typst_str(issuer)}),\n'
                f'  callout_box("PROJECT & SCOPE", {typst_str(project_line + (f" — {summary[:220]}" if summary else ""))}),\n'
                ')\n\n'
                "#kpi_grid((\n"
                f'  (label: "FULL CUSTOM VALUE", value: "${full_val:,.2f}", note: "Pre-credit baseline"),\n'
                f'  (label: "TIER / COURTESY CREDIT", value: "-${credit_val:,.2f}", note: {typst_str(tier)}),\n'
                f'  (label: "NET AMOUNT DUE", value: "${amount:,.2f}", note: "Draft staged — manual send"),\n'
                "))\n\n"
                '#section_bar("01", "Itemized Value & Commercial Summary")\n'
                f'{bom_table_markup}\n'
                '#v(10pt)\n'
                '#callout_box("DISPATCH & REMITTANCE POLICY", "Delivered as a PLAIN_TEXT Gmail draft only (automated send disabled). Reference invoice number on remittance.")\n'
            )
            with open(typ_path, "w", encoding="utf-8") as f:
                f.write(inv_typ)

            try:
                cmd = branding.typst_compile_cmd(typ_path, pdf_path, brand_key_in, white_label=white_label)
                subprocess.check_call(cmd)
                pdf_bytes = os.path.getsize(pdf_path)
            except Exception as e:
                self._send_json(500, {"status": "ERROR", "error": str(e)})
                return

            credit_line = f"Courtesy / Tier Credit ({tier}): -${credit_val:,.2f}\n" if credit_val > 0 else f"Tier: {tier}\n"
            draft_payload = {
                "mode": "PLAIN_TEXT",
                "auto_send": False,
                "messages_send_disabled": True,
                "brand": brand["entity"],
                "subject": f"[{display_name}] Invoice {inv_name} — {project_line}",
                "body": (
                    f"Hello,\n\n"
                    f"Attached is invoice {inv_name}.pdf for {project_line} ({rev}).\n\n"
                    f"Full Custom Value: ${full_val:,.2f}\n"
                    f"{credit_line}"
                    f"Net Amount Due: ${amount:,.2f}\n\n"
                    f"Thank you,\n{issuer}"
                ),
                "attachment": f"{inv_name}.pdf",
                "attachment_bytes": pdf_bytes,
                "staged_at": ts_now,
            }
            with open(draft_path, "w", encoding="utf-8") as f:
                json.dump(draft_payload, f, indent=2)

            with STATE_LOCK:
                state = db.update_state(
                    {
                        "matter_id": mid,
                        "pricing_tier": tier,
                        "full_value_usd": full_val,
                        "quote_usd": amount,
                        "gates": {"03-m2": "DRAFT_STAGED"},
                        "event": f"Stage 03-M2 compiled {inv_name}.pdf (Full ${full_val:,.2f}, Due ${amount:,.2f}, brand={brand['entity']}) & staged PLAIN_TEXT draft.",
                    }
                )

            gmail_result = integrations.create_gmail_draft(draft_payload, pdf_path)

            self._send_json(
                200,
                {
                    "status": "DRAFT_STAGED",
                    "brand": brand["entity"],
                    "invoice_pdf": f"{inv_name}.pdf",
                    "pdf_bytes": pdf_bytes,
                    "draft": draft_payload,
                    "gmail": gmail_result,
                    "state": state,
                },
            )
            return

        if path == "/api/stage04/commit":
            with STATE_LOCK:
                state = db.get_state(body.get("matter_id"))
            mid = state["matter_id"]
            rev = state.get("revision", "v1.1")
            isolated = bool(state.get("isolated", True))
            route_prefix = "/[CLIENT-ISOLATED]/" if isolated else "/INTERNAL/"
            drive_path = f"{route_prefix}{mid}/"

            # Gather compiled & produced artifacts from both matter workspace and root data/
            slug = safe_slug(mid)
            artifacts = []
            seen_files = set()
            mdir = os.path.join(db.DATA_DIR, slug)
            if os.path.isdir(mdir):
                for fname in sorted(os.listdir(mdir)):
                    fpath = os.path.join(mdir, fname)
                    if not os.path.isfile(fpath) or "catalog_manifest" in fname:
                        continue
                    with open(fpath, "rb") as af:
                        sha = hashlib.sha256(af.read()).hexdigest()[:16]
                    artifacts.append({"file": f"deliverables/{fname}", "sha256_prefix": sha, "bytes": os.path.getsize(fpath)})
                    seen_files.add(fname)
            for fname in sorted(os.listdir(db.DATA_DIR)):
                if fname in seen_files or "catalog_manifest" in fname:
                    continue
                fpath = os.path.join(db.DATA_DIR, fname)
                if not os.path.isfile(fpath) or fname.endswith((".db", ".db-wal", ".db-shm")):
                    continue
                if mid in fname or slug in fname:
                    with open(fpath, "rb") as af:
                        sha = hashlib.sha256(af.read()).hexdigest()[:16]
                    artifacts.append({"file": fname, "sha256_prefix": sha, "bytes": os.path.getsize(fpath)})

            # Hard Qdrant 768-D [CLIENT-ISOLATED] firewall
            qdrant_firewall = "BLOCKED" if isolated else "ALLOWED"
            qdrant_indexed = 0 if isolated else len(artifacts)

            manifest = {
                "matter_id": mid,
                "revision": rev,
                "drive_path": drive_path,
                "classification": "CLIENT-ISOLATED" if isolated else "INTERNAL",
                "qdrant_collection": "drive_knowledge_768d",
                "qdrant_firewall": qdrant_firewall,
                "qdrant_chunks_indexed": qdrant_indexed,
                "artifacts": artifacts,
                "committed_at": db.utc_now(),
            }
            manifest_path = os.path.join(db.DATA_DIR, f"{mid}_catalog_manifest.json")
            with open(manifest_path, "w", encoding="utf-8") as mf:
                json.dump(manifest, mf, indent=2)

            with STATE_LOCK:
                state = db.update_state(
                    {
                        "matter_id": mid,
                        "gates": {"04": "COMMITTED_V1_1"},
                        "event": f"Stage 04 committed {drive_path} ({len(artifacts)} artifacts) · Qdrant 768-D {qdrant_firewall}.",
                    }
                )

            drive_result = integrations.sync_drive_catalog(manifest, manifest_path)
            qdrant_result = integrations.push_qdrant_768d(manifest)

            # Two-tier Qdrant routing (private vault + sanitized entity KB + optional shared mirror)
            two_tier_docs: List[Dict[str, str]] = []
            if state.get("intake_summary"):
                two_tier_docs.append({"id": f"{slug}_intake", "text": str(state["intake_summary"])})
            spec_cand = os.path.join(mdir, f"{slug}_Spec_{rev}.md")
            if os.path.isfile(spec_cand):
                with open(spec_cand, "r", encoding="utf-8", errors="replace") as sf:
                    spec_txt = sf.read().strip()
                if spec_txt:
                    two_tier_docs.append({"id": f"{slug}_spec_{rev}", "text": spec_txt})
            two_tier_res = (
                integrations.push_two_tier(
                    {
                        **manifest,
                        "matter_slug": slug,
                        "entity": branding.resolve_entity_key(str(state.get("entity", "SpatialOps"))),
                        "qdrant_firewall": "ISOLATED" if isolated else "ALLOWED",
                    },
                    two_tier_docs,
                    state,
                )
                if two_tier_docs
                else {"mode": "skipped", "note": "No text docs to embed."}
            )

            self._send_json(
                200,
                {
                    "status": "COMMITTED",
                    "manifest": manifest,
                    "drive": drive_result,
                    "qdrant": qdrant_result,
                    "qdrant_two_tier": two_tier_res,
                    "state": state,
                },
            )
            return

        self._send_json(404, {"error": "not_found", "path": path})


def main() -> None:
    host = os.environ.get("FLIGHTDECK_API_HOST", "127.0.0.1")
    port = int(os.environ.get("FLIGHTDECK_API_PORT", "8081"))
    with STATE_LOCK:
        db.init_db()
    server = ThreadingHTTPServer((host, port), FlightDeckAPIHandler)
    print(f"[flightdeck-api] Listening on http://{host}:{port} (SQLite WAL)", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
