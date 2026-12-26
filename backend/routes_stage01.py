"""Auto-split route handler module for SpatialOps Flightdeck API."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
from typing import Any

import auth
import branding
import db
import doc_helpers
import job_runner
import recursive_self_improve as rsi
import stage_guards
from doc_helpers import (
    strip_forbidden_markers, parse_discovery,
    fallback_discovery_questions, validate_matter_id, validate_revision,
)

STATE_LOCK = db.STATE_LOCK
RSI_LOCK = threading.Lock()
PRE_QUOTE_STAGES = stage_guards.PRE_QUOTE_STAGES
_UNTRUSTED_BYPASS_KEYS = stage_guards.UNTRUSTED_BYPASS_KEYS


def _validate_optional_matter_id(self: Any, body: dict[str, Any]) -> tuple[bool, str | None]:
    raw = body.get("matter_id")
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return True, None
    try:
        return True, validate_matter_id(raw)
    except ValueError:
        self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(raw)})
        return False, None


def _resolve_tenant_or_400(self: Any, body: dict[str, Any]) -> str | None:
    try:
        return db.resolve_request_tenant_id(self, body=body)
    except ValueError as exc:
        err_code = str(exc).split(":", 1)[0]
        self._send_json(400, {"error": err_code, "message": str(exc)})
        return None


def handle_post_stage01(self: Any, path: str, body: dict[str, Any]) -> bool:
    if path == "/api/matter/fail_hard":
        if not db.require_write(self):
            return True
        tenant_id = _resolve_tenant_or_400(self, body)
        if tenant_id is None:
            return True
        raw_mid = body.get("matter_id")
        if raw_mid is None or (isinstance(raw_mid, str) and not raw_mid.strip()):
            self._send_json(400, {"error": "matter_id is required"})
            return True
        try:
            matter_id = validate_matter_id(raw_mid)
        except ValueError:
            self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(raw_mid)})
            return True
        ok_access, _ = db.check_matter_access(self, matter_id)
        if not ok_access:
            return True
        reason = str(body.get("reason") or body.get("notes") or "").strip()
        if not reason:
            self._send_json(400, {"error": "failure reason is required"})
            return True
        ts = db.utc_now()
        entry = (
            f"\n## FAILED_HARD Entry — {ts}\n\n"
            f"- **Tenant ID:** `{tenant_id}`\n"
            f"- **Matter ID:** `{matter_id}`\n"
            f"- **Reason:** {reason}\n"
            f"- **Source:** Flightdeck Stage 02 `FAILED HARD` button\n"
        )
        try:
            with STATE_LOCK:
                state = db.record_hard_failure(tenant_id, matter_id, reason)
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": matter_id})
            return True
        try:
            lesson_info = doc_helpers.append_lesson(matter_id, entry, tenant_id=tenant_id)
        except ValueError:
            self._send_json(400, {"error": "invalid_path"})
            return True
        self._send_json(
            200,
            {
                "status": "failed_hard",
                "tenant_id": tenant_id,
                "matter_id": matter_id,
                "selectedStage": "05",
                "project_ended": True,
                "flag": "FAILED_HARD",
                "reason": reason,
                "lesson_path": lesson_info["uri"],
                "lesson_key": lesson_info["key"],
                "timestamp": ts,
                "state": state,
            },
        )
        return True

    if path == "/api/matter/nickname":
        if not db.require_write(self):
            return True
        tenant_id = _resolve_tenant_or_400(self, body)
        if tenant_id is None:
            return True
        content = str(body.get("content") or body.get("summary") or body.get("intake_summary") or "").strip()
        ok_mid, matter_id = _validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        if matter_id:
            ok_access, _ = db.check_matter_access(self, matter_id)
            if not ok_access:
                return True
        if not content:
            self._send_json(400, {"error": "content is required"})
            return True
        nickname, source = self._generate_nickname(content)
        state = None
        if matter_id:
            try:
                with STATE_LOCK:
                    state = db.update_state(
                        tenant_id,
                        {
                            "matter_id": matter_id,
                            "nickname": nickname,
                            "intake_summary": content,
                            "event": f"Matter nicknamed '{nickname}' via {source}",
                        },
                    )
            except LookupError:
                self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": matter_id})
                return True
        self._send_json(200, {"nickname": nickname, "source": source, "state": state})
        return True

    if path == "/api/matter/remove":
        if not db.require_write(self):
            return True
        tenant_id = _resolve_tenant_or_400(self, body)
        if tenant_id is None:
            return True
        raw_mid = body.get("matter_id")
        if raw_mid is None or (isinstance(raw_mid, str) and not raw_mid.strip()):
            self._send_json(400, {"error": "matter_id is required"})
            return True
        try:
            mid = validate_matter_id(raw_mid)
        except ValueError:
            self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(raw_mid)})
            return True
        ok_access, _ = db.check_matter_access(self, mid)
        if not ok_access:
            return True
        try:
            with STATE_LOCK:
                state = db.delete_matter(tenant_id, mid)
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": mid})
            return True
        except ValueError as exc:
            self._send_json(409, {"error": str(exc)})
            return True
        self._send_json(
            200,
            {"status": "removed", "tenant_id": tenant_id, "removed_matter_id": mid, "active_matter": state},
        )
        return True

    if path == "/api/matters":
        if not db.require_write(self):
            return True
        principal = db.get_handler_principal(self)
        sanitized_body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = _resolve_tenant_or_400(self, sanitized_body)
        if tenant_id is None:
            return True
        ok_mid, mid = _validate_optional_matter_id(self, sanitized_body)
        if not ok_mid:
            return True
        if mid is not None:
            ok_access, _ = db.check_matter_access(self, mid, allow_missing=True)
            if not ok_access:
                return True
        if "entity" in sanitized_body:
            raw_entity = sanitized_body.get("entity")
            try:
                branding.resolve_entity_key(raw_entity)
            except ValueError:
                self._send_json(400, {"error": "invalid_entity", "entity": str(raw_entity)})
                return True
            entity_val = str(raw_entity).strip()
        elif not principal.is_admin() and principal.allowed_avenues:
            allowed_ents = principal.allowed_entity_names(sorted(db.ALLOWED_ENTITIES))
            entity_val = allowed_ents[0] if allowed_ents else principal.allowed_avenues[0]
        else:
            entity_val = "SpatialOps"
        if not db.require_avenue_access(self, entity_val):
            return True
        raw_stage = sanitized_body.get("selectedStage")
        selected_stage = str(raw_stage).strip() if raw_stage is not None and str(raw_stage).strip() else "00"
        ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
            "POST /api/matters",
            None,
            matter_id=mid or "",
            target_stage=selected_stage,
        )
        if not ok_guard:
            self._send_json(guard_code, guard_err)
            return True
        intake_summary = str(sanitized_body.get("intake_summary") or sanitized_body.get("content") or "").strip()
        nickname = str(sanitized_body.get("nickname") or "").strip()
        nick_source = "manual" if nickname else "none"
        if not nickname and intake_summary:
            nickname, nick_source = self._generate_nickname(intake_summary)
        try:
            with STATE_LOCK:
                state = db.create_matter(
                    tenant_id,
                    mid,
                    entity=entity_val,
                    isolated=bool(sanitized_body.get("isolated", True)),
                    selected_stage=selected_stage,
                    nickname=nickname,
                    intake_summary=intake_summary,
                )
        except FileExistsError:
            self._send_json(409, {"error": "matter_already_exists", "matter_id": mid})
            return True
        except OverflowError:
            self._send_json(409, {"error": "matter_sequence_exhausted"})
            return True
        state["nickname_source"] = nick_source
        self._send_json(201, state)
        return True

    if path == "/api/state":
        if not db.require_write(self):
            return True
        principal = db.get_handler_principal(self)
        tenant_id = _resolve_tenant_or_400(self, body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = _validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        if "revision" in body and body.get("revision") is not None:
            try:
                valid_rev = validate_revision(body.get("revision"))
            except ValueError:
                self._send_json(400, {"error": "invalid_revision", "revision": str(body.get("revision"))})
                return True
        else:
            valid_rev = None

        sanitized_body = stage_guards.strip_untrusted_bypass_keys(body)
        if "entity" in sanitized_body:
            raw_entity = sanitized_body.get("entity")
            try:
                branding.resolve_entity_key(raw_entity)
            except ValueError:
                self._send_json(400, {"error": "invalid_entity", "entity": str(raw_entity)})
                return True
            sanitized_body["entity"] = str(raw_entity).strip()
            if not db.require_avenue_access(self, sanitized_body["entity"]):
                return True
        elif not principal.is_admin() and scoped_mid and db.get_matter(scoped_mid, tenant_id=tenant_id) is None:
            if not principal.allowed_avenues:
                self._send_json(403, {"error": "FORBIDDEN_AVENUE", "message": "No allowed avenues configured."})
                return True
            allowed_ents = principal.allowed_entity_names(sorted(db.ALLOWED_ENTITIES))
            sanitized_body["entity"] = allowed_ents[0] if allowed_ents else principal.allowed_avenues[0]
        if not principal.is_admin():
            sanitized_body["tenant_id"] = principal.tenant_id
        if scoped_mid is not None:
            sanitized_body["matter_id"] = scoped_mid
        if valid_rev is not None:
            sanitized_body["revision"] = valid_rev

        try:
            with STATE_LOCK:
                current = db.get_state(tenant_id, scoped_mid)
                raw_target_stage = sanitized_body.get("selectedStage")
                target_stage = str(raw_target_stage).strip() if raw_target_stage is not None else None
                incoming_gates = sanitized_body.get("gates") if isinstance(sanitized_body.get("gates"), dict) else {}
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/state",
                    current,
                    matter_id=str(current.get("matter_id") or valid_mid or ""),
                    target_stage=target_stage,
                    incoming_gates=incoming_gates,
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
                state = db.update_state(tenant_id, sanitized_body)
        except PermissionError:
            self._send_json(403, {"error": "TENANT_FORBIDDEN", "message": "Access to another tenant's matter is forbidden."})
            return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        self._send_json(200, state)
        return True

    if path == "/api/rsi/run":
        if not db.require_admin(self):
            return True
        tenant_id: str | None = None
        has_tenant_hint = bool(
            (isinstance(body, dict) and (body.get("tenant_id") is not None or body.get("tenantId") is not None))
            or (getattr(self, "headers", None) is not None and (self.headers.get("X-Tenant-Id") or self.headers.get("X-Tenant-ID")))
            or ("tenant_id=" in str(getattr(self, "path", "") or ""))
        )
        if has_tenant_hint:
            tenant_id = _resolve_tenant_or_400(self, body)
            if tenant_id is None:
                return True
        ok_mid, valid_mid = _validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        cycles = max(1, min(int(body.get("cycles", 1) or 1), 5))
        max_mut = max(1, min(int(body.get("max_mutations", 2) or 2), 5))
        approve_mut = bool(body.get("approve_mutations", False))
        try:
            stage_branch = rsi.validate_stage_branch(body.get("stage_branch"))
        except ValueError as exc:
            self._send_json(400, {"error": "invalid_stage_branch", "message": str(exc)})
            return True
        rsi_mode = os.environ.get("RSI_MODE", "audit").strip().lower() or "audit"
        if (approve_mut or stage_branch) and rsi_mode != "mutate":
            self._send_json(
                403,
                {
                    "error": "RSI_MUTATIONS_DISABLED",
                    "message": "Server-side RSI_MODE must be 'mutate' to approve mutations or specify a stage_branch.",
                    "rsi_mode": rsi_mode,
                },
            )
            return True
        if valid_mid is not None:
            try:
                with STATE_LOCK:
                    db.get_state(tenant_id, valid_mid)
            except LookupError:
                self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": valid_mid})
                return True
        is_async = bool(body.get("async", False))
        if not is_async:
            runs = []
            with RSI_LOCK:
                for cycle_idx in range(cycles):
                    # Do NOT hold STATE_LOCK across multi-cycle RSI runs so /api/health,
                    # job polling, and cancel requests remain non-blocking.
                    try:
                        entry = rsi.run_single_generation(
                            max_mutations_per_gen=max_mut,
                            allow_mutations=approve_mut,
                            stage_branch=stage_branch,
                            reuse_current_branch=(cycle_idx > 0),
                        )
                    except ValueError as exc:
                        self._send_json(400, {"error": "invalid_stage_branch", "message": str(exc)})
                        return True
                    except rsi.StageBranchExistsError as exc:
                        self._send_json(409, {"error": "stage_branch_exists", "message": str(exc)})
                        return True
                    except rsi.StageBranchError as exc:
                        self._send_json(500, {"error": "stage_branch_checkout_failed", "message": str(exc)})
                        return True
                    except subprocess.CalledProcessError as exc:
                        self._send_json(
                            500,
                            {
                                "error": "rsi_git_error",
                                "message": f"Git command failed during RSI staging (exit code {exc.returncode}).",
                            },
                        )
                        return True
                    runs.append(entry)
                    if not entry["applied_mutations"] and cycles > 1:
                        break
                status = rsi.get_rsi_status()
            state = None
            if tenant_id is not None:
                try:
                    with STATE_LOCK:
                        state = db.get_state(tenant_id, valid_mid)
                except LookupError:
                    self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": valid_mid})
                    return True
            self._send_json(200, {"runs": runs, "rsi": status, "state": state})
            return True

        # Async multi-cycle job: one step per cycle + final status sync
        def _make_cycle_step(cycle_idx: int):
            def _step(ctx: job_runner.JobContext) -> str:
                ctx.check_canceled()
                if ctx.data.get("converged"):
                    return "Skipped (already converged)"
                with RSI_LOCK:
                    entry = rsi.run_single_generation(
                        max_mutations_per_gen=max_mut,
                        allow_mutations=approve_mut,
                        stage_branch=stage_branch,
                        reuse_current_branch=(cycle_idx > 0),
                    )
                ctx.data.setdefault("runs", []).append(entry)
                if not entry.get("applied_mutations") and cycles > 1:
                    ctx.data["converged"] = True
                return f"Gen {entry.get('generation')} · score {entry.get('score_before')} -> {entry.get('score_after')}"
            return _step

        def _finalize_rsi(ctx: job_runner.JobContext) -> dict[str, Any]:
            status = rsi.get_rsi_status()
            state = None
            if tenant_id is not None:
                try:
                    with STATE_LOCK:
                        state = db.get_state(tenant_id, valid_mid)
                except LookupError:
                    state = None
            return {"runs": ctx.data.get("runs", []), "rsi": status, "state": state}

        steps = [
            (f"rsi_cycle_{i + 1}", f"RSI Generation Cycle {i + 1}/{cycles}", _make_cycle_step(i))
            for i in range(cycles)
        ]
        try:
            job = job_runner.start_job(
                matter_id=valid_mid,
                stage="05",
                steps=steps,
                finalize_fn=_finalize_rsi,
                initial_data={"runs": [], "converged": False},
            )
        except ValueError:
            self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(valid_mid)})
            return True
        self._send_json(202, job)
        return True

    if path == "/api/webhook/intake":
        if not db.require_write(self):
            return True
        tenant_id = _resolve_tenant_or_400(self, body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = _validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        canonical = json.dumps(body, sort_keys=True)
        payload_sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        idem_key = self.headers.get("Idempotency-Key") or payload_sha[:24]
        try:
            with STATE_LOCK:
                result = db.record_webhook(
                    tenant_id,
                    idem_key=idem_key,
                    payload_sha256=payload_sha,
                    source=str(body.get("source", "n8n")),
                    matter_id=scoped_mid,
                )
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        self._send_json(200, result)
        return True

    if path == "/api/stage01/voice":
        if not db.require_write(self):
            return True
        tenant_id = _resolve_tenant_or_400(self, body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = _validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        transcript = str(body.get("transcript") or "Keep CAD tolerance at ±0.15mm and route quote through Partner -25% tier.").strip()
        try:
            with STATE_LOCK:
                state = db.update_state(
                    tenant_id,
                    {
                        "matter_id": scoped_mid,
                        "gates": {"01": "FACTS_EXTRACTED"},
                        "event": f"Stage 01 Voice Interview extracted facts from transcript: {transcript[:100]}",
                    },
                )
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        self._send_json(
            200,
            {
                "status": "extracted",
                "facts_locked": ["FACT-015", "FACT-016"],
                "transcript": transcript,
                "state": state,
            },
        )
        return True

    if path == "/api/stage01b/score":
        if not db.require_write(self):
            return True
        tenant_id = _resolve_tenant_or_400(self, body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = _validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        margin = float(body.get("margin", 82))
        repeatability = float(body.get("repeatability", 78))
        speed = float(body.get("speed", 60))
        score = round((margin * 0.4) + (repeatability * 0.35) + (speed * 0.25), 1)
        verdict = "PILOT_PASS" if score >= 70.0 else "HOLD_REVIEW"
        try:
            with STATE_LOCK:
                state = db.update_state(
                    tenant_id,
                    {
                        "matter_id": scoped_mid,
                        "gates": {"01b": verdict},
                        "event": f"Stage 01b Million-O-Meter scored {score}/100 ({verdict})",
                    },
                )
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        self._send_json(200, {"score": score, "verdict": verdict, "state": state})
        return True

    if path == "/api/stage03m1/approve":
        if not db.require_write(self):
            return True
        tenant_id = _resolve_tenant_or_400(self, body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = _validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        try:
            with STATE_LOCK:
                cur = db.get_state(tenant_id, scoped_mid)
                mid = cur["matter_id"]
                tier = str(body.get("pricing_tier") or cur.get("pricing_tier") or "PARTNER_25").strip()
                try:
                    full_val = (
                        float(body["full_value_usd"])
                        if body.get("full_value_usd") is not None
                        else float(cur.get("full_value_usd") or 0.0)
                    )
                    floor_val = (
                        float(body["overhead_floor_usd"])
                        if body.get("overhead_floor_usd") is not None
                        else float(cur.get("overhead_floor_usd") or 0.0)
                    )
                    quote_val = (
                        float(body["quote_usd"])
                        if body.get("quote_usd") is not None
                        else float(cur.get("quote_usd") or 0.0)
                    )
                except (TypeError, ValueError):
                    self._send_json(400, {"error": "invalid_pricing_value"})
                    return True
                audit_event = str(body.get("event") or "").strip() or (
                    f"03-M1 Commercial Quote Gate APPROVED ({tier}, quote=${quote_val:,.2f}, "
                    f"full=${full_val:,.2f}, floor=${floor_val:,.2f})"
                )
                update_payload: dict[str, Any] = {
                    "matter_id": mid,
                    "pricing_tier": tier,
                    "full_value_usd": full_val,
                    "overhead_floor_usd": floor_val,
                    "quote_usd": quote_val,
                    "gates": {"03-m1": "APPROVED"},
                    "event": audit_event,
                }
                if body.get("quote_breakdown") is not None:
                    update_payload["quote_breakdown"] = body["quote_breakdown"]
                state = db.update_state(tenant_id, update_payload, allow_quote_approval=True)
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        self._send_json(
            200,
            {
                "status": "APPROVED",
                "matter_id": mid,
                "pricing_tier": tier,
                "full_value_usd": full_val,
                "overhead_floor_usd": floor_val,
                "quote_usd": quote_val,
                "state": state,
            },
        )
        return True

    if path == "/api/stage03m1/quote":
        if not db.require_write(self):
            return True
        tenant_id = _resolve_tenant_or_400(self, body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = _validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        payload = dict(body)
        try:
            if payload.get("reset_defaults"):
                with STATE_LOCK:
                    cur = db.get_state(tenant_id, scoped_mid)
                ent = str(payload.get("entity") or cur.get("entity") or "SpatialOps")
                defs = db.entity_defaults(ent)
                payload["line_items"] = db.default_line_items_for_entity(ent)
                payload["overhead_floor_usd"] = defs["overhead"]
                payload.setdefault("event", f"03-M1 reset quote line items to {ent} entity defaults")
            with STATE_LOCK:
                state = db.save_quote_bundle(tenant_id, scoped_mid, payload)
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        self._send_json(
            200,
            {
                "status": "saved",
                "tenant_id": tenant_id,
                "matter_id": state["matter_id"],
                "line_items": state.get("quote_line_items") or [],
                "totals": state.get("quote_totals") or {},
                "state": state,
            },
        )
        return True

    if path == "/api/stage03m1/estimate":
        if not db.require_write(self):
            return True
        tenant_id = _resolve_tenant_or_400(self, body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = _validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        try:
            with STATE_LOCK:
                cur = db.get_state(tenant_id, scoped_mid)
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        if "entity" in body and body.get("entity") is not None:
            raw_ent = body.get("entity")
            try:
                branding.resolve_entity_key(raw_ent)
            except ValueError:
                self._send_json(400, {"error": "invalid_entity", "entity": str(raw_ent)})
                return True
            ent = str(raw_ent).strip()
            if not db.require_avenue_access(self, ent):
                return True
        else:
            ent = str(cur.get("entity") or "SpatialOps")
        content = str(body.get("content") or cur.get("intake_summary") or cur.get("nickname") or "").strip()
        est = self._estimate_entity_quote(ent, content)
        tier = str(body.get("pricing_tier") or cur.get("pricing_tier") or "PARTNER_25")
        est_items = db.default_line_items_for_entity(ent, est.get("inputs"))
        try:
            with STATE_LOCK:
                db.update_state(
                    tenant_id,
                    {
                        "matter_id": cur["matter_id"],
                        "entity": ent,
                        "quote_breakdown": est["inputs"],
                    },
                )
                state = db.save_quote_bundle(
                    tenant_id,
                    cur["matter_id"],
                    {
                        "pricing_tier": tier,
                        "overhead_floor_usd": est["overhead_floor_usd"],
                        "line_items": est_items,
                        "event": f"03-M1 estimated {ent} Full Value ${est['full_value_usd']:,.2f} ({est['source']}, {len(est_items)} line items)",
                    },
                )
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": cur["matter_id"]})
            return True
        totals = state.get("quote_totals") or {}
        est["quote_usd"] = totals.get("net_total", state.get("quote_usd", est["partner_usd"]))
        est["line_items"] = state.get("quote_line_items") or est_items
        est["totals"] = totals
        est["state"] = state
        self._send_json(200, est)
        return True

    if path == "/api/stage01/discover":
        if not db.require_write(self):
            return True
        tenant_id = _resolve_tenant_or_400(self, body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = _validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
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
        questions: list[dict[str, str]] = []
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
            except (json.JSONDecodeError, TypeError, ValueError) as exc:
                print(
                    f"[flightdeck-stage01] Discovery JSON parse fallback for {mid}: {type(exc).__name__}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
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
        try:
            with STATE_LOCK:
                state = db.update_state(
                    tenant_id,
                    {
                        "matter_id": mid,
                        "intake_summary": brief,
                        "discovery_json": discovery_payload,
                        "event": f"Stage 01 generated {len(questions)} discovery specs ({source})",
                    },
                )
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": mid})
            return True
        self._send_json(200, {"questions": questions, "voice_prompt": voice_prompt, "source": source, "state": state})
        return True

    if path == "/api/stage01/lock_specs":
        if not db.require_write(self):
            return True
        tenant_id = _resolve_tenant_or_400(self, body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = _validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        mid = state["matter_id"]
        existing = parse_discovery(state)
        questions = body.get("questions") if isinstance(body.get("questions"), list) else existing.get("questions", [])
        notes = str(body.get("notes") if body.get("notes") is not None else existing.get("notes", ""))
        voice_prompt = str(body.get("voice_prompt") if body.get("voice_prompt") is not None else existing.get("voice_prompt", ""))
        payload = {"questions": questions, "notes": notes, "voice_prompt": voice_prompt}
        try:
            with STATE_LOCK:
                state = db.update_state(
                    tenant_id,
                    {
                        "matter_id": mid,
                        "discovery_json": payload,
                        "gates": {"01": "SPECS_LOCKED"},
                        "event": f"Stage 01 locked {len(questions)} builder discovery specs",
                    },
                )
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": mid})
            return True
        self._send_json(200, {"status": "locked", "state": state})
        return True

    return False
