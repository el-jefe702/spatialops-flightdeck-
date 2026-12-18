#!/usr/bin/env python3
"""
SpatialOps Flight Deck — Live Telemetry, Multi-Matter SQLite WAL & RSI Control API
Listens on 127.0.0.1:8081 inside the FlightDeck container (reverse-proxied by Nginx at /api/*).
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(SCRIPT_DIR))
sys.path.insert(0, SCRIPT_DIR)
sys.path.insert(0, os.path.join(PROJECT_DIR, "scripts"))

import db  # noqa: E402
import integrations  # noqa: E402
import recursive_self_improve as rsi  # noqa: E402

STATE_LOCK = threading.Lock()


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
        raw = self.rfile.read(min(length, 1_048_576))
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

        if path == "/api/stage05/bundle":
            import io
            import zipfile
            with STATE_LOCK:
                state = db.get_state(matter_id)
            mid = state["matter_id"]
            rev = state.get("revision", "v1.1")
            buf = io.BytesIO()
            included = []
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                if os.path.exists(db.DATA_DIR):
                    for fname in sorted(os.listdir(db.DATA_DIR)):
                        if mid in fname and fname.endswith((".pdf", ".typ", ".json")):
                            fpath = os.path.join(db.DATA_DIR, fname)
                            zf.write(fpath, arcname=fname)
                            included.append(fname)
                zf.writestr(
                    "release_bundle_manifest.json",
                    json.dumps(
                        {
                            "matter_id": mid,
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
            self.send_header("Content-Disposition", f'attachment; filename="{mid}_release_bundle_{rev}.zip"')
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if send_body:
                self.wfile.write(raw)
            return

        self._send_json(404, {"error": "not_found", "path": path}, send_body=send_body)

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
        except Exception:
            pass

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
        prof = profiles.get(entity, profiles["SpatialOps"])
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
            except Exception:
                pass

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
        elif entity == "FieldIT":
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

        if path == "/api/stage02c/compile":
            import subprocess
            with STATE_LOCK:
                state = db.get_state(body.get("matter_id"))
            mid = state["matter_id"]
            nick = state.get("nickname") or ""
            rev = state.get("revision", "v1.1")
            entity = state.get("entity", "SpatialOps")
            full_val = float(state.get("full_value_usd") or state.get("quote_usd") or 220.0)
            quote_val = float(state["quote_usd"]) if state.get("quote_usd") is not None else full_val
            credit_val = max(0.0, round(full_val - quote_val, 2))
            typ_path = os.path.join(db.DATA_DIR, f"{mid}_Deliverable_{rev}.typ")
            pdf_path = os.path.join(db.DATA_DIR, f"{mid}_Deliverable_{rev}.pdf")

            title_suffix = f" — {nick}" if nick else ""
            typ_source = (
                f'#set page(paper: "us-letter", margin: 0.75in)\n'
                f'#set text(size: 11pt)\n'
                f'= {entity} Deliverable — {mid}{title_suffix} ({rev})\n'
                f'*Entity:* {entity} | *Classification:* {"CLIENT-ISOLATED" if state.get("isolated") else "INTERNAL"}\n\n'
                f'== Locked Commercial Value & Parity\n'
                f'- Full Custom Value: \\${full_val:,.2f}\n'
                f'- Pricing Tier: {state.get("pricing_tier", "PARTNER_25")}'
                + (f' (Courtesy / Tier Credit: -\\${credit_val:,.2f})\n' if credit_val > 0 else '\n')
                + f'- Locked Quote Total: \\${quote_val:,.2f}\n'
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
                subprocess.check_call(["typst", "compile", typ_path, pdf_path])
                pdf_bytes = os.path.getsize(pdf_path)
                stdout = (
                    f"$ typst --version -> {ver}\n"
                    f"[QA] scanning {os.path.basename(typ_path)} for TODOs & raw Drive path leaks... PASS\n"
                    f"$ typst compile {os.path.basename(typ_path)} {os.path.basename(pdf_path)}\n"
                    f"[OK] compiled {os.path.basename(pdf_path)} ({pdf_bytes} bytes) · EXIT CODE: 0 (PASS)"
                )
                with STATE_LOCK:
                    state = db.update_state(
                        {
                            "matter_id": mid,
                            "gates": {"02c": "PASS"},
                            "event": f"Stage 02c compiled {os.path.basename(pdf_path)} ({pdf_bytes} bytes)",
                        }
                    )
                self._send_json(
                    200,
                    {
                        "status": "PASS",
                        "exit_code": 0,
                        "typst_version": ver,
                        "pdf_file": os.path.basename(pdf_path),
                        "pdf_bytes": pdf_bytes,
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
            nick = state.get("nickname") or ""
            summary = state.get("intake_summary") or ""
            rev = state.get("revision", "v1.1")
            entity = state.get("entity", "SpatialOps")
            tier = str(body.get("pricing_tier") or state.get("pricing_tier", "PARTNER_25"))
            amount = float(body["quote_usd"]) if body.get("quote_usd") is not None else float(state.get("quote_usd", 165.0))
            full_val = float(body["full_value_usd"]) if body.get("full_value_usd") is not None else float(state.get("full_value_usd") or max(amount, 220.0))
            credit_val = max(0.0, round(full_val - amount, 2))

            inv_name = f"INV-{mid}_{rev}"
            typ_path = os.path.join(db.DATA_DIR, f"{inv_name}.typ")
            pdf_path = os.path.join(db.DATA_DIR, f"{inv_name}.pdf")
            draft_path = os.path.join(db.DATA_DIR, f"{inv_name}_gmail_draft.json")

            issuer = "SLCreations (Studio Division · SpatialOps, LLC)" if entity == "SLCreations" else f"{entity} · SpatialOps, LLC"
            project_line = f"{nick} ({mid})" if nick else mid
            credit_typ = f"- Courtesy / Tier Credit ({tier}): -\\${credit_val:,.2f}\n" if credit_val > 0 else ""
            scope_typ = f"\n== Scope Summary\n{summary}\n" if summary else ""

            inv_typ = (
                f'#set page(paper: "us-letter", margin: 0.75in)\n'
                f'#set text(size: 11pt)\n'
                f'= INVOICE {inv_name}\n'
                f'*From:* {issuer} · Orem / Salt Lake City, UT\n\n'
                f'*Project:* {project_line} | *Revision:* {rev}\n'
                f'{scope_typ}\n'
                f'== Value & Commercial Summary\n'
                f'- Full Custom Value: \\${full_val:,.2f}\n'
                f'{credit_typ}'
                f'- *Net Amount Due: \\${amount:,.2f}*\n'
                f'- Delivery: PLAIN_TEXT Gmail Draft (Manual Send Only)\n'
            )
            with open(typ_path, "w", encoding="utf-8") as f:
                f.write(inv_typ)

            try:
                subprocess.check_call(["typst", "compile", typ_path, pdf_path])
                pdf_bytes = os.path.getsize(pdf_path)
            except Exception as e:
                self._send_json(500, {"status": "ERROR", "error": str(e)})
                return

            credit_line = f"Courtesy / Tier Credit ({tier}): -${credit_val:,.2f}\n" if credit_val > 0 else f"Tier: {tier}\n"
            draft_payload = {
                "mode": "PLAIN_TEXT",
                "auto_send": False,
                "messages_send_disabled": True,
                "subject": f"[{entity}] Invoice {inv_name} — {project_line}",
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
                "staged_at": db.utc_now(),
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
                        "event": f"Stage 03-M2 compiled {inv_name}.pdf (Full ${full_val:,.2f}, Due ${amount:,.2f}) & staged PLAIN_TEXT draft.",
                    }
                )

            gmail_result = integrations.create_gmail_draft(draft_payload, pdf_path)

            self._send_json(
                200,
                {
                    "status": "DRAFT_STAGED",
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

            # Gather compiled artifacts for this matter & compute SHA-256 manifest
            artifacts = []
            for fname in sorted(os.listdir(db.DATA_DIR)):
                if mid in fname and fname.endswith((".pdf", ".typ", ".json")) and "catalog_manifest" not in fname:
                    fpath = os.path.join(db.DATA_DIR, fname)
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

            self._send_json(200, {"status": "COMMITTED", "manifest": manifest, "drive": drive_result, "qdrant": qdrant_result, "state": state})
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
