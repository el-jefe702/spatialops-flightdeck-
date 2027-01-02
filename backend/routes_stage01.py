"""Auto-split route handler module for SpatialOps Flightdeck API."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import subprocess
import sys
import threading
from typing import Any

import branding
import db
import doc_helpers
import integrations
import job_runner
import recursive_self_improve as rsi
from request_helpers import parse_float_field, resolve_tenant_or_400, validate_optional_matter_id
import stage_guards
from doc_helpers import (
    strip_forbidden_markers, parse_discovery,
    fallback_discovery_questions, validate_matter_id, validate_revision,
)

STATE_LOCK = db.STATE_LOCK
RSI_LOCK = threading.Lock()
PRE_QUOTE_STAGES = stage_guards.PRE_QUOTE_STAGES
_UNTRUSTED_BYPASS_KEYS = stage_guards.UNTRUSTED_BYPASS_KEYS
MAX_IMPORT_PAYLOAD_BYTES = 512 * 1024  # 512 KiB
MAX_IMPORT_BATCH_SIZE = 100
_IMPORT_FIELD_ALIASES: dict[str, str] = {
    "matter_id": "matter_id",
    "matterid": "matter_id",
    "id": "matter_id",
    "project_id": "matter_id",
    "nickname": "nickname",
    "name": "nickname",
    "title": "nickname",
    "project_name": "nickname",
    "project": "nickname",
    "client_project": "nickname",
    "entity": "entity",
    "brand": "entity",
    "company": "entity",
    "operating_entity": "entity",
    "intake_summary": "intake_summary",
    "summary": "intake_summary",
    "brief": "intake_summary",
    "scope": "intake_summary",
    "scope_brief": "intake_summary",
    "description": "intake_summary",
    "notes": "intake_summary",
    "content": "intake_summary",
    "isolated": "isolated",
    "client_isolated": "isolated",
    "rag_isolated": "isolated",
    "selectedstage": "selectedStage",
    "selected_stage": "selectedStage",
    "stage": "selectedStage",
}


def _parse_import_bool(raw: Any) -> tuple[bool, bool | None]:
    """Parse optional boolean field for matter import. Returns (is_valid, parsed_or_None)."""
    if raw is None:
        return True, None
    if isinstance(raw, bool):
        return True, raw
    if isinstance(raw, (int, float)) and raw in (0, 1):
        return True, bool(raw)
    s = str(raw).strip().lower()
    if s == "":
        return True, None
    if s in ("true", "1", "yes", "y", "isolated", "client-isolated", "[client-isolated]"):
        return True, True
    if s in ("false", "0", "no", "n", "internal"):
        return True, False
    return False, None


def _normalize_import_row(raw_row: dict[str, Any], column_map: dict[str, str] | None = None) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    cmap = {str(k).strip().lower(): str(v).strip() for k, v in (column_map or {}).items() if v}
    for k, v in raw_row.items():
        if k is None:
            continue
        k_clean = str(k).strip().lower()
        target = cmap.get(k_clean)
        if not target:
            k_norm = re.sub(r"[\s\-]+", "_", k_clean)
            target = _IMPORT_FIELD_ALIASES.get(k_norm) or _IMPORT_FIELD_ALIASES.get(k_clean)
        if target and target not in normalized:
            normalized[target] = v
    return normalized


def _extract_import_rows(body: dict[str, Any]) -> tuple[list[dict[str, Any]] | None, tuple[int, dict[str, Any]] | None]:
    fmt = str(body.get("format") or "").strip().lower()
    raw_csv = body.get("csv")
    raw_rows = body.get("rows")
    if raw_rows is None:
        raw_rows = body.get("matters")
    if raw_rows is None and isinstance(body.get("data"), list):
        raw_rows = body.get("data")
    if raw_csv is None and isinstance(body.get("data"), str):
        raw_csv = body.get("data")

    if raw_csv is not None and (fmt == "csv" or raw_rows is None):
        if not isinstance(raw_csv, str):
            return None, (400, {"error": "invalid_csv_payload"})
        if len(raw_csv.encode("utf-8")) > MAX_IMPORT_PAYLOAD_BYTES:
            return None, (413, {"error": "payload_too_large", "max_bytes": MAX_IMPORT_PAYLOAD_BYTES})
        cleaned = raw_csv.lstrip("\ufeff").strip()
        if not cleaned:
            return None, (400, {"error": "no_rows_to_import"})
        try:
            reader = csv.DictReader(io.StringIO(cleaned))
            if not reader.fieldnames:
                return None, (400, {"error": "csv_missing_headers"})
            rows = [dict(r) for r in reader if any(str(v or "").strip() for v in r.values())]
        except csv.Error as exc:
            return None, (400, {"error": "invalid_csv_payload", "detail": str(exc)})
        return rows, None

    if raw_rows is not None:
        if not isinstance(raw_rows, list):
            return None, (400, {"error": "invalid_rows_payload"})
        try:
            encoded_len = len(json.dumps(raw_rows).encode("utf-8"))
        except (TypeError, ValueError) as exc:
            return None, (400, {"error": "invalid_rows_payload", "detail": str(exc)})
        if encoded_len > MAX_IMPORT_PAYLOAD_BYTES:
            return None, (413, {"error": "payload_too_large", "max_bytes": MAX_IMPORT_PAYLOAD_BYTES})
        if not raw_rows:
            return None, (400, {"error": "no_rows_to_import"})
        rows_out: list[dict[str, Any]] = []
        for item in raw_rows:
            rows_out.append(item if isinstance(item, dict) else {"__non_dict__": True})
        return rows_out, None

    return None, (400, {"error": "no_rows_to_import", "message": "Provide 'csv' string or 'rows' JSON array."})


def handle_post_stage01(self: Any, path: str, body: dict[str, Any]) -> bool:
    if path == "/api/matter/fail_hard":
        if not db.require_write(self):
            return True
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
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
                cur = db.get_state(tenant_id, matter_id)
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/matter/fail_hard", cur, matter_id=matter_id
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
                state = db.record_hard_failure(tenant_id, matter_id, reason)
        except db.MatterFrozenError:
            self._send_json(
                409,
                {
                    "error": "MATTER_FROZEN",
                    "message": (
                        f"Matter {matter_id} is frozen (frozenRelease=true) and cannot be modified "
                        "via POST /api/matter/fail_hard."
                    ),
                    "matter_id": matter_id,
                    "frozenRelease": True,
                    "blocking_gate": {
                        "stage": "02",
                        "verdict": "FROZEN",
                        "frozenRelease": True,
                    },
                },
            )
            return True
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
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        content = str(body.get("content") or body.get("summary") or body.get("intake_summary") or "").strip()
        ok_mid, matter_id = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        if matter_id:
            ok_access, _ = db.check_matter_access(self, matter_id)
            if not ok_access:
                return True
        if not content:
            self._send_json(400, {"error": "content is required"})
            return True
        if matter_id:
            try:
                with STATE_LOCK:
                    cur = db.get_state(tenant_id, matter_id)
                    ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                        "POST /api/matter/nickname", cur, matter_id=matter_id
                    )
                    if not ok_guard:
                        self._send_json(guard_code, guard_err)
                        return True
            except LookupError:
                self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": matter_id})
                return True
        nickname, source = self._generate_nickname(content)
        state = None
        if matter_id:
            try:
                with STATE_LOCK:
                    cur = db.get_state(tenant_id, matter_id)
                    ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                        "POST /api/matter/nickname", cur, matter_id=matter_id
                    )
                    if not ok_guard:
                        self._send_json(guard_code, guard_err)
                        return True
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
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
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
                cur = db.get_state(tenant_id, mid)
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/matter/remove", cur, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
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

    if path == "/api/matters/demo/seed":
        if not db.require_write(self):
            return True
        principal = db.get_handler_principal(self)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        raw_entity = body.get("entity") if isinstance(body, dict) else None
        if raw_entity is not None and str(raw_entity).strip():
            entity = str(raw_entity).strip()
        elif principal.is_admin() or "*" in principal.allowed_avenues:
            entity = "SpatialOps"
        else:
            allowed_ents = principal.allowed_entity_names(sorted(db.ALLOWED_ENTITIES))
            if principal.allowed_avenues and principal.allowed_avenues[0] in db.ALLOWED_ENTITIES:
                entity = principal.allowed_avenues[0]
            elif allowed_ents:
                entity = allowed_ents[0]
            elif principal.allowed_avenues:
                entity = principal.allowed_avenues[0]
            else:
                entity = ""
        if not db.require_avenue_access(self, entity):
            return True
        with STATE_LOCK:
            state = db.seed_demo_matter(tenant_id, entity=entity)
        self._send_json(201, {"status": "seeded", "tenant_id": tenant_id, "matter_id": state["matter_id"], "matter": state})
        return True

    if path == "/api/matters/demo/clear":
        if not db.require_write(self):
            return True
        principal = db.get_handler_principal(self)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        allowed_avenues: tuple[str, ...] | None
        if principal.is_admin() or "*" in principal.allowed_avenues:
            allowed_avenues = None
        else:
            allowed_ents = principal.allowed_entity_names(sorted(db.ALLOWED_ENTITIES))
            if not principal.allowed_avenues or not allowed_ents:
                db.require_avenue_access(self, "")
                return True
            allowed_avenues = principal.allowed_avenues
        with STATE_LOCK:
            result = db.clear_demo_matters(tenant_id, allowed_avenues=allowed_avenues)
        self._send_json(200, {"status": "cleared", "tenant_id": tenant_id, **result})
        return True

    if path == "/api/matters/import":
        if not db.require_write(self):
            return True
        principal = db.get_handler_principal(self)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        raw_rows, err_resp = _extract_import_rows(body)
        if err_resp is not None:
            self._send_json(err_resp[0], err_resp[1])
            return True
        assert raw_rows is not None
        if len(raw_rows) == 0:
            self._send_json(400, {"error": "no_rows_to_import"})
            return True
        if len(raw_rows) > MAX_IMPORT_BATCH_SIZE:
            self._send_json(
                400,
                {
                    "error": "batch_size_exceeded",
                    "max_rows": MAX_IMPORT_BATCH_SIZE,
                    "received_rows": len(raw_rows),
                },
            )
            return True

        ok_body_iso, body_iso_err, _ = integrations.validate_ingress_isolation_fields(body)
        if not ok_body_iso and body_iso_err is not None:
            self._send_json(400, body_iso_err)
            return True

        if principal.is_admin() or "*" in principal.allowed_avenues:
            default_entity: str | None = "SpatialOps"
        else:
            allowed_ents = principal.allowed_entity_names(sorted(db.ALLOWED_ENTITIES))
            default_entity = allowed_ents[0] if allowed_ents else None

        column_map = body.get("column_map") if isinstance(body.get("column_map"), dict) else None
        errors: list[dict[str, Any]] = []
        validated_rows: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        for idx, raw_row in enumerate(raw_rows, start=1):
            if raw_row.get("__non_dict__"):
                errors.append({"row": idx, "error": "invalid_row_type", "message": "Each row must be a JSON object."})
                continue
            row = _normalize_import_row(raw_row, column_map=column_map)

            # Validate optional matter_id
            raw_mid = row.get("matter_id")
            row_mid: str | None = None
            if raw_mid is not None and str(raw_mid).strip() != "":
                try:
                    row_mid = validate_matter_id(raw_mid)
                except ValueError:
                    errors.append(
                        {
                            "row": idx,
                            "matter_id": str(raw_mid),
                            "error": "invalid_matter_id",
                            "message": f"Invalid matter_id '{raw_mid}'.",
                        }
                    )
                    continue
                if row_mid in seen_ids:
                    errors.append(
                        {
                            "row": idx,
                            "matter_id": row_mid,
                            "error": "duplicate_matter_id",
                            "message": f"Duplicate matter_id '{row_mid}' within import batch.",
                        }
                    )
                    continue
                seen_ids.add(row_mid)

            # Validate entity and avenue authorization
            raw_entity = str(row.get("entity") or "").strip()
            if raw_entity:
                entity = raw_entity
                if entity not in db.ALLOWED_ENTITIES:
                    errors.append(
                        {
                            "row": idx,
                            "matter_id": row_mid,
                            "error": "invalid_entity",
                            "message": f"Unsupported entity '{entity}'. Allowed: {', '.join(sorted(db.ALLOWED_ENTITIES))}.",
                        }
                    )
                    continue
            else:
                if default_entity is None:
                    errors.append(
                        {
                            "row": idx,
                            "matter_id": row_mid,
                            "error": "FORBIDDEN_AVENUE",
                            "message": f"Tenant '{principal.tenant_id}' is not permitted to access any business avenue.",
                        }
                    )
                    continue
                entity = default_entity

            if not principal.can_access_avenue(entity):
                errors.append(
                    {
                        "row": idx,
                        "matter_id": row_mid,
                        "error": "FORBIDDEN_AVENUE",
                        "message": f"Tenant '{principal.tenant_id}' is not permitted to access avenue '{entity}'.",
                    }
                )
                continue

            # Validate optional canonical classification / isolation fields on the raw row
            ok_row_cls, row_cls_err, row_canonical_cls = integrations.validate_ingress_isolation_fields(
                raw_row, allow_empty_string=True
            )
            if not ok_row_cls and row_cls_err is not None:
                errors.append(
                    {
                        "row": idx,
                        "matter_id": row_mid,
                        **row_cls_err,
                    }
                )
                continue

            # Validate isolated & preserve FieldIT-WhiteLabel isolation defaults
            ok_iso, parsed_iso = _parse_import_bool(row.get("isolated"))
            if not ok_iso:
                errors.append(
                    {
                        "row": idx,
                        "matter_id": row_mid,
                        "error": "invalid_isolated",
                        "allowed": list(integrations.CANONICAL_ISOLATION_VALUES),
                        "message": (
                            f"Invalid isolated value '{row.get('isolated')}'. "
                            f"Use true/false or canonical values: {', '.join(integrations.CANONICAL_ISOLATION_VALUES)}."
                        ),
                    }
                )
                continue
            if row_canonical_cls is not None and parsed_iso is None:
                parsed_iso = row_canonical_cls == integrations.IsolationClassification.CLIENT_ISOLATED.value
            try:
                entity_key = branding.resolve_entity_key(entity)
            except ValueError:
                entity_key = ""
            if entity_key == "it_whitelabel":
                if parsed_iso is False or row_canonical_cls == integrations.IsolationClassification.INTERNAL.value:
                    errors.append(
                        {
                            "row": idx,
                            "matter_id": row_mid,
                            "error": "whitelabel_requires_isolation",
                            "message": f"{entity} matters must remain [CLIENT-ISOLATED] (isolated=true).",
                        }
                    )
                    continue
                isolated = True
            else:
                isolated = True if parsed_iso is None else parsed_iso

            # Validate selectedStage: never bypass Stage 03-m1 commercial quote gates
            raw_stage = str(row.get("selectedStage") or "").strip().lower()
            stage = raw_stage or "00"
            if stage not in db.ALLOWED_STAGES:
                errors.append(
                    {
                        "row": idx,
                        "matter_id": row_mid,
                        "error": "invalid_stage",
                        "message": f"Unknown stage '{stage}'.",
                    }
                )
                continue
            if stage not in PRE_QUOTE_STAGES:
                errors.append(
                    {
                        "row": idx,
                        "matter_id": row_mid,
                        "error": "QUOTE_BRAKE_ENGAGED",
                        "message": (
                            f"Cannot import matter directly into Stage '{stage}'; "
                            "Stage 03-M1 commercial quote gate must be approved first."
                        ),
                    }
                )
                continue

            nickname = str(row.get("nickname") or "").strip()[:120]
            intake_summary = str(row.get("intake_summary") or "").strip()[:4000]
            validated_rows.append(
                {
                    "row": idx,
                    "matter_id": row_mid,
                    "entity": entity,
                    "isolated": isolated,
                    "selected_stage": stage,
                    "nickname": nickname,
                    "intake_summary": intake_summary,
                }
            )

        created: list[dict[str, Any]] = []
        now = db.utc_now()
        with STATE_LOCK:
            db._ensure_initialized()
            if db.is_postgres_enabled():
                if validated_rows:
                    with db.pg_transaction(tenant_id) as conn:
                        db._ensure_tenant_pg(conn, tenant_id, now=now)
                        explicit_ids = [item["matter_id"] for item in validated_rows if item["matter_id"]]
                        existing_ids: set[str] = set()
                        if len(explicit_ids) == 1:
                            if conn.execute(
                                "SELECT 1 FROM matters WHERE tenant_id = %s AND matter_id = %s",
                                (tenant_id, explicit_ids[0]),
                            ).fetchone():
                                existing_ids.add(explicit_ids[0])
                        elif explicit_ids:
                            placeholders = ", ".join(["%s"] * len(explicit_ids))
                            existing_rows = conn.execute(
                                f"SELECT matter_id FROM matters WHERE tenant_id = %s AND matter_id IN ({placeholders})",
                                (tenant_id, *explicit_ids),
                            ).fetchall()
                            existing_ids = {row["matter_id"] for row in existing_rows}
                        auto_count = sum(1 for item in validated_rows if not item["matter_id"])
                        reserved_ids = [mid for mid in explicit_ids if mid not in existing_ids]
                        allocated_ids = iter(
                            db.allocate_matter_id_batch(
                                conn,
                                tenant_id,
                                auto_count,
                                date_str=now[:10],
                                reserved_ids=reserved_ids,
                            )
                        )
                        for item in validated_rows:
                            mid = item["matter_id"]
                            if mid:
                                if mid in existing_ids:
                                    errors.append(
                                        {
                                            "row": item["row"],
                                            "matter_id": mid,
                                            "error": "duplicate_matter_id",
                                            "message": f"Matter '{mid}' already exists.",
                                        }
                                    )
                                    continue
                            else:
                                mid = next(allocated_ids)
                            db._seed_matter_pg(
                                conn,
                                tenant_id,
                                mid,
                                item["entity"],
                                item["isolated"],
                                now,
                                selected_stage=item["selected_stage"],
                                nickname=item["nickname"],
                                intake_summary=item["intake_summary"],
                                is_demo=False,
                            )
                            created.append(
                                {
                                    "row": item["row"],
                                    "matter_id": mid,
                                    "entity": item["entity"],
                                    "isolated": item["isolated"],
                                    "selectedStage": item["selected_stage"],
                                    "nickname": item["nickname"],
                                }
                            )
            else:
                if validated_rows:
                    with db.get_write_conn() as conn:
                        explicit_ids = [item["matter_id"] for item in validated_rows if item["matter_id"]]
                        existing_ids = set()
                        if len(explicit_ids) == 1:
                            if conn.execute(
                                "SELECT 1 FROM matters WHERE tenant_id = ? AND matter_id = ?",
                                (tenant_id, explicit_ids[0]),
                            ).fetchone():
                                existing_ids.add(explicit_ids[0])
                        elif explicit_ids:
                            placeholders = ", ".join(["?"] * len(explicit_ids))
                            existing_rows = conn.execute(
                                f"SELECT matter_id FROM matters WHERE tenant_id = ? AND matter_id IN ({placeholders})",
                                (tenant_id, *explicit_ids),
                            ).fetchall()
                            existing_ids = {row["matter_id"] for row in existing_rows}
                        auto_count = sum(1 for item in validated_rows if not item["matter_id"])
                        reserved_ids = [mid for mid in explicit_ids if mid not in existing_ids]
                        allocated_ids = iter(
                            db.allocate_matter_id_batch(
                                conn,
                                tenant_id,
                                auto_count,
                                date_str=now[:10],
                                reserved_ids=reserved_ids,
                            )
                        )
                        for item in validated_rows:
                            mid = item["matter_id"]
                            if mid:
                                if mid in existing_ids:
                                    errors.append(
                                        {
                                            "row": item["row"],
                                            "matter_id": mid,
                                            "error": "duplicate_matter_id",
                                            "message": f"Matter '{mid}' already exists.",
                                        }
                                    )
                                    continue
                            else:
                                mid = next(allocated_ids)
                            db.seed_matter(
                                conn,
                                tenant_id,
                                mid,
                                item["entity"],
                                item["isolated"],
                                now,
                                selected_stage=item["selected_stage"],
                                nickname=item["nickname"],
                                intake_summary=item["intake_summary"],
                                is_demo=False,
                            )
                            created.append(
                                {
                                    "row": item["row"],
                                    "matter_id": mid,
                                    "entity": item["entity"],
                                    "isolated": item["isolated"],
                                    "selectedStage": item["selected_stage"],
                                    "nickname": item["nickname"],
                                }
                            )

        errors.sort(key=lambda e: e.get("row", 0))
        all_forbidden = bool(errors) and all(e.get("error") == "FORBIDDEN_AVENUE" for e in errors)
        if created:
            status_code = 201
            resp_payload: dict[str, Any] = {
                "status": "imported",
                "total_rows": len(raw_rows),
                "imported_count": len(created),
                "error_count": len(errors),
                "created": created,
                "errors": errors,
            }
        elif all_forbidden:
            status_code = 403
            resp_payload = {
                "status": "forbidden",
                "error": "FORBIDDEN_AVENUE",
                "total_rows": len(raw_rows),
                "imported_count": 0,
                "error_count": len(errors),
                "created": created,
                "errors": errors,
            }
        else:
            status_code = 400
            resp_payload = {
                "status": "validation_failed",
                "total_rows": len(raw_rows),
                "imported_count": 0,
                "error_count": len(errors),
                "created": created,
                "errors": errors,
            }
        self._send_json(status_code, resp_payload)
        return True

    if path == "/api/matters":
        if not db.require_write(self):
            return True
        principal = db.get_handler_principal(self)
        sanitized_body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=sanitized_body)
        if tenant_id is None:
            return True
        ok_mid, mid = validate_optional_matter_id(self, sanitized_body)
        if not ok_mid:
            return True
        if mid is not None:
            ok_access, _ = db.check_matter_access(self, mid, allow_missing=True)
            if not ok_access:
                return True
        if "entity" in sanitized_body:
            raw_entity = sanitized_body.get("entity")
            try:
                resolved_key = branding.resolve_entity_key(raw_entity)
            except ValueError:
                self._send_json(400, {"error": "invalid_entity", "entity": str(raw_entity)})
                return True
            entity = str(raw_entity).strip()
        elif not principal.is_admin() and principal.allowed_avenues:
            allowed_ents = principal.allowed_entity_names(sorted(db.ALLOWED_ENTITIES))
            entity = allowed_ents[0] if allowed_ents else principal.allowed_avenues[0]
            try:
                resolved_key = branding.resolve_entity_key(entity)
            except ValueError:
                resolved_key = "spatialops"
        else:
            entity = "SpatialOps"
            resolved_key = "spatialops"
        if not db.require_avenue_access(self, entity):
            return True
        ok_iso_cls, iso_cls_err, canonical_cls = integrations.validate_ingress_isolation_fields(sanitized_body)
        if not ok_iso_cls and iso_cls_err is not None:
            self._send_json(400, iso_cls_err)
            return True
        if resolved_key == "it_whitelabel":
            isolated = True
        elif "isolated" in sanitized_body:
            isolated = bool(sanitized_body.get("isolated", True))
        elif canonical_cls is not None:
            isolated = canonical_cls == integrations.IsolationClassification.CLIENT_ISOLATED.value
        else:
            isolated = True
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
                    entity=entity,
                    isolated=isolated,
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
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = validate_optional_matter_id(self, body)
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
        ok_iso_cls, iso_cls_err, canonical_cls = integrations.validate_ingress_isolation_fields(sanitized_body)
        if not ok_iso_cls and iso_cls_err is not None:
            self._send_json(400, iso_cls_err)
            return True
        if canonical_cls is not None and "isolated" not in sanitized_body:
            sanitized_body["isolated"] = canonical_cls == integrations.IsolationClassification.CLIENT_ISOLATED.value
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
                if raw_target_stage is not None:
                    target_stage: str | None = str(raw_target_stage).strip().lower()
                    sanitized_body["selectedStage"] = target_stage
                else:
                    target_stage = None
                incoming_gates = sanitized_body.get("gates") if isinstance(sanitized_body.get("gates"), dict) else {}
                incoming_pricing_tier = (
                    str(sanitized_body.get("pricing_tier")).strip()
                    if "pricing_tier" in sanitized_body and sanitized_body.get("pricing_tier") is not None
                    else None
                )
                active_mid = str(current.get("matter_id") or valid_mid or "").strip()
                current_gates = current.get("gates") if isinstance(current.get("gates"), dict) else {}
                wants_parity_clear = (
                    str(current_gates.get("02") or "").strip().upper() == "PARITY_HOLD"
                    and any(
                        str(k).strip().lower() == "02" and str(v or "").strip().upper() == "FILES_PRODUCED"
                        for k, v in incoming_gates.items()
                    )
                )
                has_stage02_output = False
                if wants_parity_clear and active_mid:
                    try:
                        matter_files = doc_helpers.list_matter_files(tenant_id, active_mid)
                        has_stage02_output = bool(doc_helpers.filter_manifest_artifacts(matter_files))
                    except ValueError:
                        has_stage02_output = False
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/state",
                    current,
                    matter_id=active_mid,
                    target_stage=target_stage,
                    incoming_gates=incoming_gates,
                    incoming_pricing_tier=incoming_pricing_tier,
                    incoming_body=sanitized_body,
                    has_stage02_output=has_stage02_output,
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True

                if bool(current.get("frozenRelease")):
                    sanitized_body.pop("revision", None)

                # Enforce white-label isolation lock on effective entity
                effective_entity = (
                    sanitized_body.get("entity") if "entity" in sanitized_body else current.get("entity")
                )
                try:
                    effective_entity_key = branding.resolve_entity_key(effective_entity)
                except ValueError:
                    effective_entity_key = ""
                if effective_entity_key == "it_whitelabel":
                    wants_unisolated = "isolated" in sanitized_body and not bool(sanitized_body.get("isolated"))
                    wants_internal_cls = canonical_cls == integrations.IsolationClassification.INTERNAL.value
                    if wants_unisolated or wants_internal_cls:
                        self._send_json(
                            409,
                            {
                                "error": "WHITELABEL_ISOLATION_LOCKED",
                                "message": (
                                    "White-label matters (it_whitelabel) are permanently client-isolated; "
                                    "isolated=false and INTERNAL classification are not permitted."
                                ),
                                "matter_id": active_mid,
                                "entity": str(effective_entity or ""),
                                "entity_key": effective_entity_key,
                                "isolated": True,
                                "blocking_gate": {
                                    "stage": "isolation",
                                    "verdict": "WHITELABEL_ISOLATION_LOCKED",
                                    "required": "CLIENT_ISOLATED (isolated=true)",
                                },
                                "gates": current_gates,
                            },
                        )
                        return True
                    sanitized_body["isolated"] = True

                # Enforce CAD archetype RBAC (match POST /api/stage02c/compile waiver restriction)
                ok_cad_rbac, cad_rbac_code, cad_rbac_err = stage_guards.check_cad_archetype_rbac(
                    principal,
                    current,
                    sanitized_body,
                    matter_id=active_mid,
                )
                if not ok_cad_rbac:
                    self._send_json(cad_rbac_code, cad_rbac_err)
                    return True

                allowed_protected = stage_guards.allowed_state_protected_gates(
                    current,
                    incoming_gates,
                    has_stage02_output=has_stage02_output,
                )
                state = db.update_state(
                    tenant_id,
                    sanitized_body,
                    allowed_protected_gates=allowed_protected,
                )
        except db.StateConflictError as exc:
            self._send_json(
                409,
                {
                    "error": "STATE_CONFLICT",
                    "message": (
                        "Matter state was updated by another session since your last sync. "
                        "Retry to overwrite with your local edits or reload the server snapshot."
                    ),
                    "matter_id": exc.server_state.get("matter_id"),
                    "base_updated_at": exc.base_updated_at,
                    "server_updated_at": exc.server_updated_at,
                    "server_state": exc.server_state,
                },
            )
            return True
        except (ValueError, TypeError) as exc:
            self._send_json(400, {"error": "invalid_parameter", "message": str(exc)})
            return True
        except PermissionError:
            self._send_json(403, {"error": "TENANT_FORBIDDEN", "message": "Access to another tenant's matter is forbidden."})
            return True
        except LookupError:
            if scoped_mid or valid_mid:
                self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid or valid_mid})
            else:
                self._send_json(404, {"error": "no_active_matter", "tenant_id": tenant_id})
            return True
        self._send_json(200, state)
        return True

    if path == "/api/rsi/run":
        if not db.require_admin(self):
            return True
        tenant_id = None
        has_tenant_hint = bool(
            (isinstance(body, dict) and (body.get("tenant_id") is not None or body.get("tenantId") is not None))
            or (getattr(self, "headers", None) is not None and (self.headers.get("X-Tenant-Id") or self.headers.get("X-Tenant-ID")))
            or ("tenant_id=" in str(getattr(self, "path", "") or ""))
        )
        if has_tenant_hint:
            tenant_id = resolve_tenant_or_400(self, body=body)
            if tenant_id is None:
                return True
        effective_tid = tenant_id if tenant_id is not None else db.DEFAULT_TENANT_ID
        ok_mid, valid_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True

        def _parse_bounded_int(param_name: str, default_val: int) -> int:
            raw_val = body.get(param_name, default_val) if isinstance(body, dict) else default_val
            if raw_val is None or raw_val == "":
                return default_val
            if isinstance(raw_val, bool):
                raise ValueError(f"{param_name} must be an integer, not boolean")
            if isinstance(raw_val, int):
                parsed = raw_val
            elif isinstance(raw_val, str) and raw_val.strip().lstrip("+-").isdigit():
                parsed = int(raw_val.strip())
            else:
                raise ValueError(f"{param_name} must be an integer")
            return max(1, min(parsed, 5))

        try:
            cycles = _parse_bounded_int("cycles", 1)
            max_mut = _parse_bounded_int("max_mutations", 2)
        except ValueError as exc:
            self._send_json(400, {"error": "invalid_parameter", "message": str(exc)})
            return True
        approve_mut = bool(body.get("approve_mutations", False)) if isinstance(body, dict) else False
        try:
            stage_branch = rsi.validate_stage_branch(body.get("stage_branch") if isinstance(body, dict) else None)
        except ValueError as exc:
            self._send_json(400, {"error": "invalid_stage_branch", "message": str(exc)})
            return True
        allowed_mut, rsi_mode, policy_msg = rsi.check_mutation_policy(approve_mut, stage_branch)
        if not allowed_mut:
            self._send_json(
                403,
                {
                    "error": "RSI_MUTATIONS_DISABLED",
                    "message": policy_msg,
                    "rsi_mode": rsi_mode,
                },
            )
            return True
        if valid_mid is not None:
            try:
                with STATE_LOCK:
                    db.get_state(effective_tid, valid_mid)
            except LookupError:
                self._send_json(404, {"error": "matter_not_found", "tenant_id": effective_tid, "matter_id": valid_mid})
                return True
        is_async = bool(body.get("async", False)) if isinstance(body, dict) else False
        if not is_async:
            runs = []
            with RSI_LOCK:
                for cycle_idx in range(cycles):
                    # Do NOT hold STATE_LOCK across multi-cycle RSI runs so /api/health,
                    # job polling, and cancel requests remain non-blocking.
                    try:
                        run_kwargs: dict[str, Any] = {
                            "max_mutations_per_gen": max_mut,
                            "allow_mutations": approve_mut,
                            "stage_branch": stage_branch,
                            "reuse_current_branch": (cycle_idx > 0),
                        }
                        if tenant_id is not None:
                            run_kwargs["tenant_id"] = tenant_id
                        entry = rsi.run_single_generation(**run_kwargs)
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
            if tenant_id is not None or valid_mid is not None:
                try:
                    with STATE_LOCK:
                        state = db.get_state(effective_tid, valid_mid)
                except LookupError:
                    self._send_json(404, {"error": "matter_not_found", "tenant_id": effective_tid, "matter_id": valid_mid})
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
                    run_kwargs: dict[str, Any] = {
                        "max_mutations_per_gen": max_mut,
                        "allow_mutations": approve_mut,
                        "stage_branch": stage_branch,
                        "reuse_current_branch": (cycle_idx > 0),
                    }
                    if tenant_id is not None:
                        run_kwargs["tenant_id"] = tenant_id
                    entry = rsi.run_single_generation(**run_kwargs)
                ctx.data.setdefault("runs", []).append(entry)
                if not entry.get("applied_mutations") and cycles > 1:
                    ctx.data["converged"] = True
                return f"Gen {entry.get('generation')} · score {entry.get('score_before')} -> {entry.get('score_after')}"
            return _step

        def _finalize_rsi(ctx: job_runner.JobContext) -> dict[str, Any]:
            status = rsi.get_rsi_status()
            state = None
            if tenant_id is not None or valid_mid is not None:
                try:
                    with STATE_LOCK:
                        state = db.get_state(effective_tid, valid_mid)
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
                tenant_id=effective_tid,
            )
        except job_runner.JobCapacityError as exc:
            self._send_json(exc.http_status, {"error": exc.code, "message": str(exc)})
            return True
        except ValueError:
            self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(valid_mid)})
            return True
        self._send_json(202, job)
        return True

    if path == "/api/webhook/intake":
        if not db.require_write(self):
            return True
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        ok_iso_cls, iso_cls_err, _ = integrations.validate_ingress_isolation_fields(body)
        if not ok_iso_cls and iso_cls_err is not None:
            self._send_json(400, iso_cls_err)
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
            if scoped_mid is None:
                self._send_json(404, {"error": "no_active_matter", "tenant_id": tenant_id})
            else:
                self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        self._send_json(200, result)
        return True

    if path == "/api/stage01/voice":
        if not db.require_write(self):
            return True
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        transcript = str(body.get("transcript") or "Keep CAD tolerance at ±0.15mm and route quote through Partner -25% tier.").strip()
        try:
            with STATE_LOCK:
                cur = db.get_state(tenant_id, scoped_mid)
                mid = str(cur.get("matter_id") or scoped_mid or "")
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage01/voice", cur, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
                state = db.update_state(
                    tenant_id,
                    {
                        "matter_id": mid,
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
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        factors: dict[str, float] = {}
        for key, default_val in (("margin", 82.0), ("repeatability", 78.0), ("speed", 60.0)):
            raw = body[key] if key in body else default_val
            try:
                val = parse_float_field(raw, field=key)
            except ValueError:
                self._send_json(400, {"error": "invalid_factor", "field": key, "message": f"{key} must be a finite number between 0 and 100"})
                return True
            if val < 0.0 or val > 100.0:
                self._send_json(400, {"error": "invalid_factor", "field": key, "message": f"{key} must be a finite number between 0 and 100"})
                return True
            factors[key] = round(val, 1)
        score = round((factors["margin"] * 0.4) + (factors["repeatability"] * 0.35) + (factors["speed"] * 0.25), 1)
        verdict = "PILOT_PASS" if score >= 70.0 else "HOLD_REVIEW"
        try:
            with STATE_LOCK:
                cur = db.get_state(tenant_id, scoped_mid)
                mid = str(cur.get("matter_id") or scoped_mid or "")
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage01b/score", cur, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
                state = db.update_state(
                    tenant_id,
                    {
                        "matter_id": mid,
                        "viability_score": score,
                        "viability_factors": factors,
                        "gates": {"01b": verdict},
                        "event": f"Stage 01b Million-O-Meter scored {score}/100 ({verdict})",
                    },
                )
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        self._send_json(200, {"score": score, "verdict": verdict, "factors": factors, "state": state})
        return True

    if path == "/api/stage03m1/approve":
        if not db.require_write(self):
            return True
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        try:
            with STATE_LOCK:
                cur = db.get_state(tenant_id, scoped_mid)
                mid = cur["matter_id"]
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage03m1/approve", cur, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
                tier = str(body.get("pricing_tier") or cur.get("pricing_tier") or "PARTNER_25").strip()
                try:
                    full_val = (
                        parse_float_field(body["full_value_usd"], field="full_value_usd")
                        if body.get("full_value_usd") is not None
                        else parse_float_field(cur.get("full_value_usd") or 0.0, field="full_value_usd")
                    )
                    floor_val = (
                        parse_float_field(body["overhead_floor_usd"], field="overhead_floor_usd")
                        if body.get("overhead_floor_usd") is not None
                        else parse_float_field(cur.get("overhead_floor_usd") or 0.0, field="overhead_floor_usd")
                    )
                    quote_val = (
                        parse_float_field(body["quote_usd"], field="quote_usd")
                        if body.get("quote_usd") is not None
                        else parse_float_field(cur.get("quote_usd") or 0.0, field="quote_usd")
                    )
                except (TypeError, ValueError):
                    self._send_json(400, {"error": "invalid_pricing_value"})
                    return True
                gate_verdict = "PILOT_ZERO" if tier.upper() == "PILOT_ZERO" else "APPROVED"
                audit_event = str(body.get("event") or "").strip() or (
                    f"03-M1 Commercial Quote Gate {gate_verdict} ({tier}, quote=${quote_val:,.2f}, "
                    f"full=${full_val:,.2f}, floor=${floor_val:,.2f})"
                )
                update_payload: dict[str, Any] = {
                    "matter_id": mid,
                    "pricing_tier": tier,
                    "full_value_usd": full_val,
                    "overhead_floor_usd": floor_val,
                    "quote_usd": quote_val,
                    "gates": {"03-m1": gate_verdict},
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
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        payload = dict(body)
        try:
            with STATE_LOCK:
                cur = db.get_state(tenant_id, scoped_mid)
                mid = str(cur.get("matter_id") or scoped_mid or "")
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage03m1/quote", cur, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
                if payload.get("reset_defaults"):
                    ent = str(payload.get("entity") or cur.get("entity") or "SpatialOps")
                    defs = db.entity_defaults(ent)
                    payload["line_items"] = db.default_line_items_for_entity(ent)
                    payload["overhead_floor_usd"] = defs["overhead"]
                    payload.setdefault("event", f"03-M1 reset quote line items to {ent} entity defaults")
                state = db.save_quote_bundle(tenant_id, mid, payload)
        except (ValueError, TypeError) as exc:
            self._send_json(400, {"error": "invalid_parameter", "message": str(exc)})
            return True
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
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        try:
            with STATE_LOCK:
                cur = db.get_state(tenant_id, scoped_mid)
                mid = cur["matter_id"]
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage03m1/estimate", cur, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        if "entity" in body and body.get("entity") is not None:
            raw_ent = body.get("entity")
            try:
                ent_key = branding.resolve_entity_key(raw_ent)
            except ValueError:
                self._send_json(400, {"error": "invalid_entity", "entity": str(raw_ent)})
                return True
            ent = str(raw_ent).strip()
            if not db.require_avenue_access(self, ent):
                return True
        else:
            ent = str(cur.get("entity") or "SpatialOps")
            try:
                ent_key = branding.resolve_entity_key(ent)
            except ValueError:
                ent_key = ""
        content = str(body.get("content") or cur.get("intake_summary") or cur.get("nickname") or "").strip()
        est = self._estimate_entity_quote(ent, content)
        tier = str(body.get("pricing_tier") or cur.get("pricing_tier") or "PARTNER_25")
        est_items = db.default_line_items_for_entity(ent, est.get("inputs"))
        try:
            with STATE_LOCK:
                latest = db.get_state(tenant_id, mid)
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage03m1/estimate", latest, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
                state_patch: dict[str, Any] = {
                    "matter_id": mid,
                    "entity": ent,
                    "quote_breakdown": est["inputs"],
                }
                if ent_key == "it_whitelabel":
                    state_patch["isolated"] = True
                db.update_state(tenant_id, state_patch)
                state = db.save_quote_bundle(
                    tenant_id,
                    mid,
                    {
                        "pricing_tier": tier,
                        "overhead_floor_usd": est["overhead_floor_usd"],
                        "line_items": est_items,
                        "event": f"03-M1 estimated {ent} Full Value ${est['full_value_usd']:,.2f} ({est['source']}, {len(est_items)} line items)",
                    },
                )
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": mid})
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
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
                mid = state["matter_id"]
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage01/discover", state, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        nick = state.get("nickname") or ""
        entity = state.get("entity", "SpatialOps")
        brief = str(body.get("brief") or state.get("intake_summary") or nick or "Custom project build").strip()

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
        try:
            with STATE_LOCK:
                latest = db.get_state(tenant_id, mid)
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage01/discover", latest, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
                discovery_payload = dict(parse_discovery(latest))
                discovery_payload.update(
                    {
                        "questions": questions,
                        "voice_prompt": voice_prompt,
                        "notes": discovery_payload.get("notes", ""),
                    }
                )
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
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, valid_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, valid_mid)
        if not ok_access:
            return True
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
                mid = state["matter_id"]
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage01/lock_specs", state, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
                existing = parse_discovery(state)
                raw_questions = body.get("questions")
                locked_questions: list[Any] = (
                    raw_questions if isinstance(raw_questions, list) else existing.get("questions", [])
                )
                notes = str(body.get("notes") if body.get("notes") is not None else existing.get("notes", ""))
                voice_prompt = str(body.get("voice_prompt") if body.get("voice_prompt") is not None else existing.get("voice_prompt", ""))
                payload = dict(existing)
                payload.update({"questions": locked_questions, "notes": notes, "voice_prompt": voice_prompt})
                state = db.update_state(
                    tenant_id,
                    {
                        "matter_id": mid,
                        "discovery_json": payload,
                        "gates": {"01": "SPECS_LOCKED"},
                        "event": f"Stage 01 locked {len(locked_questions)} builder discovery specs",
                    },
                )
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        self._send_json(200, {"status": "locked", "state": state})
        return True

    return False
