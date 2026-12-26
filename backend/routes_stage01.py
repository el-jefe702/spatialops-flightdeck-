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


def handle_post_stage01(self: Any, path: str, body: Dict[str, Any]) -> bool:
    if path == "/api/matter/fail_hard":
        matter_id = str(body.get("matter_id") or "").strip()
        if not matter_id:
            self._send_json(400, {"error": "matter_id is required"})
            return
        reason = str(body.get("reason") or body.get("notes") or "").strip()
        if not reason:
            self._send_json(400, {"error": "failure reason is required"})
            return
        ts = db.utc_now()
        lessons_dir = os.path.join(db.DATA_DIR, "lessons")
        os.makedirs(lessons_dir, exist_ok=True)
        lesson_file = os.path.join(lessons_dir, f"Lessons_{safe_slug(matter_id)}.md")
        entry = (
            f"\n## FAILED_HARD Entry — {ts}\n\n"
            f"- **Matter ID:** `{matter_id}`\n"
            f"- **Reason:** {reason}\n"
            f"- **Source:** Flightdeck Stage 02 `FAILED HARD` button\n"
        )
        mode = "a" if os.path.exists(lesson_file) else "w"
        with open(lesson_file, mode, encoding="utf-8") as fh:
            if mode == "w":
                fh.write(f"# Post-Mortem Lessons — {matter_id}\n")
            fh.write(entry)
        try:
            with STATE_LOCK:
                state = db.record_hard_failure(matter_id, reason)
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "matter_id": matter_id})
            return
        self._send_json(
            200,
            {
                "status": "failed_hard",
                "matter_id": matter_id,
                "selectedStage": "05",
                "project_ended": True,
                "flag": "FAILED_HARD",
                "reason": reason,
                "lesson_path": lesson_file,
                "timestamp": ts,
                "state": state,
            },
        )
        return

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

    if path == "/api/matter/remove":
        mid = str(body.get("matter_id") or "").strip()
        if not mid:
            self._send_json(400, {"error": "matter_id is required"})
            return
        try:
            with STATE_LOCK:
                state = db.delete_matter(mid)
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "matter_id": mid})
            return
        except ValueError as exc:
            self._send_json(409, {"error": str(exc)})
            return
        self._send_json(200, {"status": "removed", "removed_matter_id": mid, "active_matter": state})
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
        approve_mut = bool(body.get("approve_mutations", False))
        stage_branch = str(body.get("stage_branch") or "").strip()
        try:
            stage_branch = rsi.validate_git_branch_name(stage_branch)
        except ValueError as exc:
            self._send_json(400, {"error": "invalid_stage_branch", "message": str(exc)})
            return
        runs = []
        with STATE_LOCK:
            for _ in range(cycles):
                entry = rsi.run_single_generation(
                    max_mutations_per_gen=max_mut,
                    allow_mutations=approve_mut,
                    stage_branch=stage_branch,
                )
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

    return False
