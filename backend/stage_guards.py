"""Centralized declarative stage-gate preconditions for SpatialOps FlightDeck API routes."""
from __future__ import annotations

from dataclasses import dataclass
import json
import sys
from typing import Any
from collections.abc import Callable

PRE_QUOTE_STAGES = frozenset({"00", "01", "01b", "03-m1"})
APPROVED_QUOTE_VERDICTS = frozenset({"APPROVED", "PILOT_ZERO"})
PROTECTED_DOWNSTREAM_GATES = frozenset({"02", "02c", "03-m2", "04"})
ALLOWED_CLIENT_HOLD_VERDICTS = frozenset({"HELD", "HOLD", "PARITY_HOLD"})
STAGE04_CATALOG_MODE_VERDICTS = frozenset({"DRAFT_V1_1", "MASTER_V1_1"})
UNTRUSTED_BYPASS_KEYS = frozenset({"pilot_zero", "bypass_quote_brake", "skip_quote_brake", "force"})
STAGE02C_WAIVER_KEYS = frozenset(
    {"waive_cad_check", "cad_required", "waive_reference_photo", "reference_photo_required"}
)
STAGE02_OUTPUT_VERDICTS = frozenset({"FILES_PRODUCED", "PASS", "COMPLETE"})
POST_APPROVAL_LOCKED_QUOTE_FIELDS: tuple[str, ...] = (
    "quote_usd",
    "full_value_usd",
    "overhead_floor_usd",
    "quote_breakdown",
    "quote_line_items",
)
_NUMERIC_QUOTE_FIELDS = frozenset({"quote_usd", "full_value_usd", "overhead_floor_usd"})
FROZEN_STATE_LIFECYCLE_MUTATION_KEYS = frozenset({"archived", "frozenRelease"})
FROZEN_STATE_ALLOWED_KEYS = frozenset(
    {
        "archived",
        "frozenRelease",
        "event",
        "gates",
        "matter_id",
        "tenant_id",
        "revision",
        "base_updated_at",
    }
)


def _is_allowed_frozen_gates(raw_gates: dict[str, Any], incoming_body: dict[str, Any]) -> bool:
    """Return True iff non-empty gates on a frozen matter only set gate 05 to SHIPPED_V1_1 while freezing/archiving."""
    if not (incoming_body.get("frozenRelease") is True or incoming_body.get("archived") is True):
        return False
    if len(raw_gates) != 1:
        return False
    (gate_key, gate_val), = raw_gates.items()
    return str(gate_key).strip() == "05" and str(gate_val or "").strip() == "SHIPPED_V1_1"


def is_frozen_lifecycle_only_state_payload(
    incoming_body: dict[str, Any] | None,
    *,
    current_state: dict[str, Any] | None = None,
    target_stage: str | None = None,
    incoming_gates: dict[str, Any] | None = None,
    incoming_pricing_tier: str | None = None,
) -> bool:
    """Return True iff a POST /api/state payload mutates only allowed lifecycle fields on a frozen matter."""
    if not isinstance(incoming_body, dict) or not incoming_body:
        return False
    if target_stage is not None or incoming_pricing_tier is not None:
        return False
    if not any(k in incoming_body for k in FROZEN_STATE_LIFECYCLE_MUTATION_KEYS):
        return False
    if not set(incoming_body.keys()).issubset(FROZEN_STATE_ALLOWED_KEYS):
        return False
    if "revision" in incoming_body:
        raw_inc_rev = incoming_body.get("revision")
        if not isinstance(raw_inc_rev, str) or not raw_inc_rev.strip():
            return False
        cur_rev = str((current_state or {}).get("revision") or "").strip()
        if not cur_rev or raw_inc_rev.strip() != cur_rev:
            return False
    if "gates" in incoming_body:
        raw_gates = incoming_body.get("gates")
        if raw_gates is not None:
            if not isinstance(raw_gates, dict):
                return False
            if raw_gates and not _is_allowed_frozen_gates(raw_gates, incoming_body):
                return False
    if incoming_gates:
        if not isinstance(incoming_gates, dict) or not _is_allowed_frozen_gates(incoming_gates, incoming_body):
            return False
    return True


class PreconditionConflictError(Exception):
    """Raised when a stage route precondition re-check fails under STATE_LOCK."""

    def __init__(self, http_status: int, error_payload: dict[str, Any]) -> None:
        self.http_status = int(http_status)
        self.error_payload = dict(error_payload)
        msg = str(error_payload.get("message") or error_payload.get("error") or "Stage precondition conflict")
        super().__init__(msg)



def strip_untrusted_bypass_keys(body: Any) -> dict[str, Any]:
    """Return a shallow copy of a request body with all client-supplied bypass keys removed."""
    if not isinstance(body, dict):
        return {}
    return {k: v for k, v in body.items() if k not in UNTRUSTED_BYPASS_KEYS}


def extract_stage02c_waiver_flags(body: Any) -> list[str]:
    """Return active Stage 02c QA waiver flag tokens requested in a compile payload."""
    if not isinstance(body, dict):
        return []
    flags: list[str] = []
    if bool(body.get("waive_cad_check", False)):
        flags.append("waive_cad_check=true")
    if body.get("cad_required") is False:
        flags.append("cad_required=false")
    if bool(body.get("waive_reference_photo", False)):
        flags.append("waive_reference_photo=true")
    if body.get("reference_photo_required") is False:
        flags.append("reference_photo_required=false")
    return flags


def format_committed_verdict(revision: str) -> str:
    """Derive the Stage 04 committed gate verdict from a matter revision (e.g. v1.2 -> COMMITTED_V1_2)."""
    clean = str(revision or "v1.1").strip().upper().replace(".", "_")
    return f"COMMITTED_{clean}"


COMPLETED_GATE_EXACT_VERDICTS = frozenset(
    set(APPROVED_QUOTE_VERDICTS)
    | set(STAGE02_OUTPUT_VERDICTS)
    | {"PASS", "INVOICE_ISSUED", "PAID"}
)
COMPLETED_GATE_PREFIXES: tuple[str, ...] = ("REVISED_", "COMMITTED_", "SHIPPED_")


def is_completed_gate_verdict(verdict: Any, gate_code: str | None = None) -> bool:
    """Return True when a stage gate already holds a completed verdict that must not be downgraded."""
    _ = gate_code
    norm = str(verdict or "").strip().upper()
    if not norm:
        return False
    if norm in COMPLETED_GATE_EXACT_VERDICTS:
        return True
    return any(norm.startswith(prefix) for prefix in COMPLETED_GATE_PREFIXES)


def _parse_discovery_dict(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return None
        if isinstance(parsed, dict):
            return parsed
    return None


def check_cad_archetype_rbac(
    principal: Any,
    current_state: dict[str, Any] | None,
    incoming_body: dict[str, Any] | None,
    *,
    matter_id: str = "",
) -> tuple[bool, int, dict[str, Any]]:
    """Enforce admin-only RBAC for setting cad_archetype='none' or clearing an existing archetype."""
    if principal is not None and bool(getattr(principal, "is_admin", lambda: False)()):
        return True, 200, {}

    state = current_state if isinstance(current_state, dict) else {}
    body = incoming_body if isinstance(incoming_body, dict) else {}
    gates = dict(state.get("gates") or {})
    mid = str(matter_id or state.get("matter_id") or "").strip()

    persisted_top_arch = str(state.get("cad_archetype") or "").strip().lower()
    persisted_disc_dict = _parse_discovery_dict(state.get("discovery_json")) or {}
    persisted_disc_arch = str(persisted_disc_dict.get("cad_archetype") or "").strip().lower()
    existing_arch = persisted_top_arch or persisted_disc_arch

    cad_rbac_blocked = False
    if "cad_archetype" in body:
        inc_top_arch = str(body.get("cad_archetype") or "").strip().lower()
        if inc_top_arch == "none" or (inc_top_arch == "" and bool(existing_arch)):
            cad_rbac_blocked = True

    if not cad_rbac_blocked and "discovery_json" in body:
        inc_disc_dict = _parse_discovery_dict(body.get("discovery_json"))
        if isinstance(inc_disc_dict, dict) and "cad_archetype" in inc_disc_dict:
            inc_disc_arch = str(inc_disc_dict.get("cad_archetype") or "").strip().lower()
            if inc_disc_arch == "none" or (inc_disc_arch == "" and bool(existing_arch)):
                cad_rbac_blocked = True
        elif not persisted_top_arch and bool(persisted_disc_arch):
            new_top_arch = str(body.get("cad_archetype") or "").strip().lower()
            if not new_top_arch or new_top_arch == "none":
                cad_rbac_blocked = True

    if cad_rbac_blocked:
        return (
            False,
            403,
            {
                "error": "FORBIDDEN_ADMIN_ONLY",
                "message": (
                    "Setting cad_archetype to 'none' or clearing an existing cad_archetype "
                    "requires internal_admin role."
                ),
                "matter_id": mid,
                "role": str(getattr(principal, "role", "") or ""),
                "tenant_id": str(getattr(principal, "tenant_id", "") or ""),
                "blocking_gate": {
                    "stage": "02c",
                    "verdict": "FORBIDDEN_ADMIN_ONLY",
                    "required": "internal_admin",
                },
                "gates": gates,
            },
        )
    return True, 200, {}


def _is_stage02_output_ready(verdict: str) -> bool:
    v = str(verdict or "").strip()
    return v in STAGE02_OUTPUT_VERDICTS or v.startswith("REVISED_")


def _is_stage02c_pass(verdict: str) -> bool:
    return str(verdict or "").strip() == "PASS"


def _is_stage04_committed(verdict: str) -> bool:
    return str(verdict or "").strip().upper().startswith("COMMITTED_")


def _is_allowed_state_protected_gate_transition(
    gates: dict[str, Any],
    gate_code: str,
    requested_verdict: str,
    *,
    has_stage02_output: bool = False,
) -> bool:
    """Return True when a POST /api/state protected gate transition matches a narrow toggle allowlist."""
    if gate_code == "02":
        persisted_02 = str(gates.get("02") or "").strip().upper()
        persisted_m1 = str(gates.get("03-m1", "UNAPPROVED") or "UNAPPROVED").strip().upper()
        return (
            requested_verdict == "FILES_PRODUCED"
            and persisted_02 == "PARITY_HOLD"
            and persisted_m1 in APPROVED_QUOTE_VERDICTS
            and bool(has_stage02_output)
        )
    if gate_code == "04":
        persisted_04 = str(gates.get("04") or "").strip().upper()
        return requested_verdict in STAGE04_CATALOG_MODE_VERDICTS and not _is_stage04_committed(persisted_04)
    return False


def allowed_state_protected_gates(
    state: dict[str, Any] | None,
    incoming_gates: dict[str, Any] | None,
    *,
    has_stage02_output: bool = False,
) -> frozenset[str]:
    """Return the exact set of protected gate codes explicitly allowlisted for a POST /api/state transition."""
    current_state = state if isinstance(state, dict) else {}
    gates = dict(current_state.get("gates") or {})
    inc_gates = incoming_gates if isinstance(incoming_gates, dict) else {}
    allowed: set[str] = set()
    disallowed: set[str] = set()
    for raw_gate_code, raw_verdict in inc_gates.items():
        gate_code = str(raw_gate_code).strip().lower()
        if gate_code not in PROTECTED_DOWNSTREAM_GATES:
            continue
        requested_verdict = str(raw_verdict or "").strip().upper()
        if requested_verdict in ALLOWED_CLIENT_HOLD_VERDICTS:
            continue
        if _is_allowed_state_protected_gate_transition(
            gates,
            gate_code,
            requested_verdict,
            has_stage02_output=has_stage02_output,
        ):
            allowed.add(gate_code)
        else:
            disallowed.add(gate_code)
    return frozenset(allowed - disallowed)


@dataclass(frozen=True)
class PredecessorCheck:
    gate: str
    required_description: str
    predicate: Callable[[str], bool]


PREDECESSOR_CHECKS: dict[str, PredecessorCheck] = {
    "02": PredecessorCheck(
        gate="02",
        required_description="Stage 02 output (FILES_PRODUCED or REVISED_*)",
        predicate=_is_stage02_output_ready,
    ),
    "02c": PredecessorCheck(
        gate="02c",
        required_description="PASS",
        predicate=_is_stage02c_pass,
    ),
    "04": PredecessorCheck(
        gate="04",
        required_description="COMMITTED_*",
        predicate=_is_stage04_committed,
    ),
}

STAGE_TARGET_PREDECESSORS: dict[str, tuple[str, ...]] = {
    "02c": ("02",),
    "03-m2": ("02c",),
    "04": ("02c",),
    "05": ("04",),
}


@dataclass(frozen=True)
class RoutePrecondition:
    route_key: str
    stage_label: str
    pre_quote_only: bool = False
    block_frozen: bool = True
    block_failed_hard: bool = True
    require_quote: bool = False
    require_quote_when_post_quote: bool = False
    block_post_approval_quote: bool = False
    required_predecessors: tuple[str, ...] = ()
    check_target_stage_predecessors: bool = False
    require_pdf_sidecars: bool = False


# Declarative precondition table covering all 29 backend stage, mutation, and document routes.
STAGE_ROUTE_PRECONDITIONS: dict[str, RoutePrecondition] = {
    "POST /api/matters": RoutePrecondition(
        route_key="POST /api/matters",
        stage_label="00",
        pre_quote_only=True,
        block_frozen=False,
        block_failed_hard=False,
        require_quote=False,
    ),
    "POST /api/matter/nickname": RoutePrecondition(
        route_key="POST /api/matter/nickname",
        stage_label="matter",
        block_frozen=True,
        require_quote=False,
    ),
    "POST /api/matter/remove": RoutePrecondition(
        route_key="POST /api/matter/remove",
        stage_label="matter",
        block_frozen=True,
        require_quote=False,
    ),
    "POST /api/matter/fail_hard": RoutePrecondition(
        route_key="POST /api/matter/fail_hard",
        stage_label="matter",
        block_frozen=True,
        require_quote=False,
    ),
    "POST /api/state": RoutePrecondition(
        route_key="POST /api/state",
        stage_label="state",
        block_frozen=True,
        require_quote_when_post_quote=True,
        check_target_stage_predecessors=True,
    ),
    "POST /api/matters/<id>/reinject": RoutePrecondition(
        route_key="POST /api/matters/<id>/reinject",
        stage_label="reinject",
        block_frozen=True,
        require_quote=False,
        require_quote_when_post_quote=True,
        check_target_stage_predecessors=True,
    ),
    "POST /api/stage01/voice": RoutePrecondition(
        route_key="POST /api/stage01/voice",
        stage_label="01",
        block_frozen=True,
        require_quote=False,
    ),
    "POST /api/stage01b/score": RoutePrecondition(
        route_key="POST /api/stage01b/score",
        stage_label="01b",
        block_frozen=True,
        require_quote=False,
    ),
    "POST /api/stage01/discover": RoutePrecondition(
        route_key="POST /api/stage01/discover",
        stage_label="01",
        block_frozen=True,
        require_quote=False,
    ),
    "POST /api/stage01/lock_specs": RoutePrecondition(
        route_key="POST /api/stage01/lock_specs",
        stage_label="01",
        block_frozen=True,
        require_quote=False,
    ),
    "POST /api/stage01/discovery_brief": RoutePrecondition(
        route_key="POST /api/stage01/discovery_brief",
        stage_label="01",
        block_frozen=True,
        require_quote=False,
    ),
    "POST /api/stage03m1/approve": RoutePrecondition(
        route_key="POST /api/stage03m1/approve",
        stage_label="03-m1",
        block_frozen=True,
        require_quote=False,
    ),
    "POST /api/stage03m1/quote": RoutePrecondition(
        route_key="POST /api/stage03m1/quote",
        stage_label="03-m1",
        block_frozen=True,
        require_quote=False,
        block_post_approval_quote=True,
    ),
    "POST /api/stage03m1/estimate": RoutePrecondition(
        route_key="POST /api/stage03m1/estimate",
        stage_label="03-m1",
        block_frozen=True,
        require_quote=False,
        block_post_approval_quote=True,
    ),
    "POST /api/stage03m1/quote_sow": RoutePrecondition(
        route_key="POST /api/stage03m1/quote_sow",
        stage_label="03-m1",
        block_frozen=True,
        require_quote=False,
    ),
    "POST /api/stage02/generate": RoutePrecondition(
        route_key="POST /api/stage02/generate",
        stage_label="02",
        block_frozen=True,
        require_quote=True,
    ),
    "POST /api/stage02/revise": RoutePrecondition(
        route_key="POST /api/stage02/revise",
        stage_label="02",
        block_frozen=True,
        require_quote=True,
    ),
    "POST /api/stage02/save": RoutePrecondition(
        route_key="POST /api/stage02/save",
        stage_label="02",
        block_frozen=True,
        require_quote=True,
    ),
    "POST /api/stage02c/compile": RoutePrecondition(
        route_key="POST /api/stage02c/compile",
        stage_label="02c",
        block_frozen=True,
        require_quote=True,
        required_predecessors=("02",),
    ),
    "POST /api/stage02c/compile-site": RoutePrecondition(
        route_key="POST /api/stage02c/compile-site",
        stage_label="02c",
        block_frozen=True,
        require_quote=True,
        required_predecessors=("02",),
    ),
    "POST /api/stage03m2/invoice": RoutePrecondition(
        route_key="POST /api/stage03m2/invoice",
        stage_label="03-m2",
        block_frozen=True,
        require_quote=True,
        required_predecessors=("02c",),
    ),
    "POST /api/stage03m2/payment-status": RoutePrecondition(
        route_key="POST /api/stage03m2/payment-status",
        stage_label="03-m2",
        block_frozen=True,
        require_quote=True,
        required_predecessors=("02c",),
    ),
    "POST /api/stage04/commit": RoutePrecondition(
        route_key="POST /api/stage04/commit",
        stage_label="04",
        block_frozen=True,
        require_quote=True,
        required_predecessors=("02c",),
    ),
    "POST /api/stage04/handoff_signoff": RoutePrecondition(
        route_key="POST /api/stage04/handoff_signoff",
        stage_label="04",
        block_frozen=True,
        require_quote=True,
        required_predecessors=("02c",),
    ),
    "GET /api/stage05/bundle": RoutePrecondition(
        route_key="GET /api/stage05/bundle",
        stage_label="05",
        block_frozen=False,
        block_failed_hard=True,
        require_quote=True,
        required_predecessors=("04",),
        require_pdf_sidecars=True,
    ),
    "POST /api/templates/letterhead/compile": RoutePrecondition(
        route_key="POST /api/templates/letterhead/compile",
        stage_label="templates",
        block_frozen=True,
        require_quote=False,
    ),
    "POST /api/templates/compile": RoutePrecondition(
        route_key="POST /api/templates/compile",
        stage_label="templates",
        block_frozen=True,
        require_quote=False,
    ),
    "POST /api/print-pack/compile": RoutePrecondition(
        route_key="POST /api/print-pack/compile",
        stage_label="print_pack",
        block_frozen=True,
        require_quote=False,
    ),
    "POST /api/print-pack/batch": RoutePrecondition(
        route_key="POST /api/print-pack/batch",
        stage_label="print_pack",
        block_frozen=True,
        require_quote=False,
    ),
}


def _get_db_module() -> Any:
    """Resolve the active db module consistently across backend.db and db import styles."""
    mod = sys.modules.get("db") or sys.modules.get("backend.db")
    if mod is not None:
        return mod
    try:
        import db as _db_mod
    except ImportError:
        from backend import db as _db_mod  # type: ignore[no-redef]
    return _db_mod


def _normalize_quote_breakdown(val: Any) -> Any:
    if isinstance(val, dict):
        return val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return ""
        try:
            parsed = json.loads(s)
        except (TypeError, ValueError):
            return s
        if isinstance(parsed, dict):
            return parsed
        return s
    return str(val)


def _normalize_quote_line_items(items: Any) -> tuple[bool, Any]:
    if not isinstance(items, list):
        return False, items
    normalized: list[tuple[str, str, float, str, float, bool]] = []
    for item in items:
        if not isinstance(item, dict):
            return False, items
        try:
            qty = round(float(item.get("quantity") or 0.0), 6)
            rate = round(float(item.get("unit_rate") or 0.0), 6)
        except (TypeError, ValueError):
            return False, items
        normalized.append(
            (
                str(item.get("title") or "").strip(),
                str(item.get("category") or "").strip(),
                qty,
                str(item.get("unit_label") or "").strip(),
                rate,
                bool(item.get("taxable", True)),
            )
        )
    return True, normalized


def _quote_field_differs(field: str, incoming_val: Any, persisted_state: dict[str, Any]) -> bool:
    if field in _NUMERIC_QUOTE_FIELDS:
        try:
            in_num = float(incoming_val)
            cur_num = float(persisted_state.get(field) or 0.0)
        except (TypeError, ValueError):
            return True
        return abs(in_num - cur_num) > 1e-6
    if field == "quote_breakdown":
        cur_raw = persisted_state.get("quote_breakdown")
        cur_val = "" if cur_raw is None else cur_raw
        return _normalize_quote_breakdown(incoming_val) != _normalize_quote_breakdown(cur_val)
    if field == "quote_line_items":
        ok_in, norm_in = _normalize_quote_line_items(incoming_val)
        if not ok_in:
            return True
        ok_cur, norm_cur = _normalize_quote_line_items(persisted_state.get("quote_line_items") or [])
        if not ok_cur:
            return True
        return bool(norm_in != norm_cur)
    return bool(incoming_val != persisted_state.get(field))


def check_route_preconditions(
    route_key: str,
    state: dict[str, Any] | None,
    *,
    matter_id: str = "",
    target_stage: str | None = None,
    incoming_gates: dict[str, Any] | None = None,
    incoming_pricing_tier: str | None = None,
    incoming_body: dict[str, Any] | None = None,
    has_stage02_output: bool = False,
) -> tuple[bool, int, dict[str, Any]]:
    """Evaluate declarative stage-gate preconditions for a route.

    Returns ``(ok, http_status, error_payload)``. When ``ok`` is True, ``http_status`` is 200
    and ``error_payload`` is empty. Every rejection includes ``error``, ``message``,
    ``matter_id``, and blocking gate state.
    """
    spec = STAGE_ROUTE_PRECONDITIONS[route_key]
    current_state = state if isinstance(state, dict) else {}
    gates = dict(current_state.get("gates") or {})
    mid = str(matter_id or current_state.get("matter_id") or "").strip()

    # 1. Pre-quote-only check (POST /api/matters)
    if spec.pre_quote_only:
        stg = str(target_stage if target_stage is not None else "00").strip() or "00"
        if stg not in PRE_QUOTE_STAGES:
            return (
                False,
                422,
                {
                    "error": "INVALID_INITIAL_STAGE",
                    "message": (
                        f"New matters must start in a pre-quote stage ({', '.join(sorted(PRE_QUOTE_STAGES))}); "
                        f"cannot initialize at Stage {stg}."
                    ),
                    "matter_id": mid,
                    "selectedStage": stg,
                    "allowed_stages": sorted(PRE_QUOTE_STAGES),
                    "blocking_gate": {
                        "stage": "03-m1",
                        "verdict": "UNAPPROVED",
                        "required": sorted(APPROVED_QUOTE_VERDICTS),
                    },
                },
            )
        return True, 200, {}

    # 2. Frozen mutation guard & decoupled FAILED_HARD guard
    is_frozen = bool(current_state.get("frozenRelease"))
    gate_02 = str(gates.get("02") or "").strip()
    is_failed_hard = gate_02 == "FAILED_HARD"

    allow_frozen_lifecycle = (
        route_key == "POST /api/state"
        and is_frozen
        and not is_failed_hard
        and is_frozen_lifecycle_only_state_payload(
            incoming_body,
            current_state=current_state,
            target_stage=target_stage,
            incoming_gates=incoming_gates,
            incoming_pricing_tier=incoming_pricing_tier,
        )
    )

    if spec.block_frozen and (is_failed_hard or (is_frozen and not allow_frozen_lifecycle)):
        reason_parts = []
        if is_frozen:
            reason_parts.append("frozenRelease=true")
        if is_failed_hard:
            reason_parts.append("gate 02=FAILED_HARD")
        return (
            False,
            409,
            {
                "error": "MATTER_FROZEN",
                "message": (
                    f"Matter {mid} is frozen ({', '.join(reason_parts)}) and cannot be modified "
                    f"via {route_key}."
                ),
                "matter_id": mid,
                "frozenRelease": is_frozen,
                "blocking_gate": {
                    "stage": "02",
                    "verdict": gate_02 or ("FROZEN" if is_frozen else "UNKNOWN"),
                    "frozenRelease": is_frozen,
                },
                "gates": gates,
            },
        )

    if spec.block_failed_hard and is_failed_hard:
        return (
            False,
            409,
            {
                "error": "MATTER_FAILED_HARD",
                "message": (
                    f"Matter {mid} is blocked (gate 02=FAILED_HARD) and cannot proceed "
                    f"via {route_key}."
                ),
                "matter_id": mid,
                "frozenRelease": is_frozen,
                "blocking_gate": {
                    "stage": "02",
                    "verdict": "FAILED_HARD",
                    "frozenRelease": is_frozen,
                },
                "gates": gates,
            },
        )

    # 2b. Normalize & validate target_stage against canonical db.ALLOWED_STAGES
    norm_target_stage: str | None = (
        str(target_stage).strip().lower() if target_stage is not None else None
    )
    if norm_target_stage is not None:
        allowed_stages = _get_db_module().ALLOWED_STAGES
        if norm_target_stage not in allowed_stages:
            return (
                False,
                400,
                {
                    "error": "INVALID_STAGE",
                    "message": (
                        f"Unknown stage '{norm_target_stage}'; allowed stages are: "
                        f"{', '.join(sorted(allowed_stages))}."
                    ),
                    "matter_id": mid,
                    "target_stage": norm_target_stage,
                    "allowed_stages": sorted(allowed_stages),
                    "blocking_gate": {
                        "stage": norm_target_stage,
                        "verdict": "INVALID_STAGE",
                        "allowed_stages": sorted(allowed_stages),
                    },
                    "gates": gates,
                },
            )

    # 3. 03-M1 Commercial Quote Brake check (evaluated strictly from persisted SQLite state)
    inc_gates = incoming_gates if isinstance(incoming_gates, dict) else {}
    persisted_m1 = str(gates.get("03-m1", "UNAPPROVED") or "UNAPPROVED").strip()
    persisted_tier = str(current_state.get("pricing_tier") or "PARTNER_25").strip()

    if spec.block_post_approval_quote and persisted_m1.upper() in APPROVED_QUOTE_VERDICTS:
        return (
            False,
            409,
            {
                "error": "QUOTE_BRAKE_ENGAGED",
                "message": (
                    f"Quote cannot be modified via {route_key} after 03-M1 Commercial Quote Gate "
                    "approval; use POST /api/stage03m1/approve."
                ),
                "matter_id": mid,
                "target_stage": norm_target_stage or spec.stage_label,
                "current_03_m1": persisted_m1,
                "pricing_tier": persisted_tier,
                "blocking_gate": {
                    "stage": "03-m1",
                    "verdict": persisted_m1,
                    "pricing_tier": persisted_tier,
                },
                "gates": gates,
            },
        )

    # Block inline 03-M1 self-approval, forged downstream gates, and post-approval pricing_tier/quote mutations
    # through generic POST /api/state updates.
    if route_key == "POST /api/state":
        for raw_gate_code, raw_verdict in inc_gates.items():
            gate_code = str(raw_gate_code).strip().lower()
            requested_verdict = str(raw_verdict or "").strip().upper()
            if gate_code == "03-m1" and requested_verdict in APPROVED_QUOTE_VERDICTS:
                stage_desc = norm_target_stage or "02"
                return (
                    False,
                    409,
                    {
                        "error": "QUOTE_BRAKE_ENGAGED",
                        "message": (
                            "03-M1 Commercial Quote Gate cannot be approved inline via POST /api/state; "
                            "use POST /api/stage03m1/approve."
                        ),
                        "matter_id": mid,
                        "target_stage": stage_desc,
                        "current_03_m1": persisted_m1,
                        "pricing_tier": persisted_tier,
                        "blocking_gate": {
                            "stage": "03-m1",
                            "verdict": persisted_m1,
                            "required": sorted(APPROVED_QUOTE_VERDICTS),
                        },
                        "gates": gates,
                    },
                )
            if gate_code in PROTECTED_DOWNSTREAM_GATES and requested_verdict not in ALLOWED_CLIENT_HOLD_VERDICTS:
                if _is_allowed_state_protected_gate_transition(
                    gates,
                    gate_code,
                    requested_verdict,
                    has_stage02_output=has_stage02_output,
                ):
                    continue
                actual_verdict = str(gates.get(gate_code) or "PENDING").strip() or "PENDING"
                return (
                    False,
                    409,
                    {
                        "error": "STAGE_PRECONDITION_FAILED",
                        "message": (
                            f"Gate {gate_code} cannot be advanced to '{str(raw_verdict or '').strip()}' via POST /api/state; "
                            f"only server-owned stage handlers may record advancing verdicts for Stage {gate_code}."
                        ),
                        "matter_id": mid,
                        "target_stage": norm_target_stage or gate_code,
                        "blocking_gate": {
                            "stage": gate_code,
                            "verdict": actual_verdict,
                            "requested": str(raw_verdict or "").strip(),
                            "allowed_client_verdicts": sorted(ALLOWED_CLIENT_HOLD_VERDICTS),
                        },
                        "gates": gates,
                    },
                )
        if persisted_m1.upper() in APPROVED_QUOTE_VERDICTS:
            has_body_pricing_tier = isinstance(incoming_body, dict) and "pricing_tier" in incoming_body
            if incoming_pricing_tier is not None or has_body_pricing_tier:
                raw_tier = (
                    incoming_pricing_tier
                    if incoming_pricing_tier is not None
                    else (incoming_body.get("pricing_tier") if isinstance(incoming_body, dict) else None)
                )
                if raw_tier is None or str(raw_tier).strip().upper() != persisted_tier.upper():
                    req_tier = None if raw_tier is None else str(raw_tier).strip().upper()
                    return (
                        False,
                        409,
                        {
                            "error": "QUOTE_BRAKE_ENGAGED",
                            "message": (
                                "pricing_tier cannot be modified via POST /api/state after 03-M1 Commercial Quote Gate "
                                "approval; use POST /api/stage03m1/approve."
                            ),
                            "matter_id": mid,
                            "target_stage": norm_target_stage or "03-m1",
                            "current_03_m1": persisted_m1,
                            "pricing_tier": persisted_tier,
                            "locked_field": "pricing_tier",
                            "blocking_gate": {
                                "stage": "03-m1",
                                "verdict": persisted_m1,
                                "pricing_tier": persisted_tier,
                                "locked_field": "pricing_tier",
                                "requested_pricing_tier": req_tier,
                            },
                            "gates": gates,
                        },
                    )
            if isinstance(incoming_body, dict):
                for quote_field in POST_APPROVAL_LOCKED_QUOTE_FIELDS:
                    if quote_field in incoming_body:
                        incoming_val = incoming_body.get(quote_field)
                        if incoming_val is None or _quote_field_differs(quote_field, incoming_val, current_state):
                            return (
                                False,
                                409,
                                {
                                    "error": "QUOTE_BRAKE_ENGAGED",
                                    "message": (
                                        f"{quote_field} cannot be modified via POST /api/state after 03-M1 Commercial "
                                        "Quote Gate approval; use POST /api/stage03m1/approve."
                                    ),
                                    "matter_id": mid,
                                    "target_stage": norm_target_stage or "03-m1",
                                    "current_03_m1": persisted_m1,
                                    "pricing_tier": persisted_tier,
                                    "locked_field": quote_field,
                                    "blocking_gate": {
                                        "stage": "03-m1",
                                        "verdict": persisted_m1,
                                        "locked_field": quote_field,
                                    },
                                    "gates": gates,
                                },
                            )

    needs_quote = spec.require_quote
    effective_target = norm_target_stage
    if not needs_quote and spec.require_quote_when_post_quote:
        if norm_target_stage is not None and norm_target_stage not in PRE_QUOTE_STAGES:
            needs_quote = True
    elif needs_quote and effective_target is None:
        effective_target = spec.stage_label

    quote_cleared = persisted_m1.upper() in APPROVED_QUOTE_VERDICTS
    if needs_quote and not quote_cleared:
        stage_desc = effective_target or spec.stage_label
        return (
            False,
            409,
            {
                "error": "QUOTE_BRAKE_ENGAGED",
                "message": (
                    "03-M1 Commercial Quote Gate must be APPROVED or PILOT_ZERO "
                    f"before transitioning to Stage {stage_desc}."
                ),
                "matter_id": mid,
                "target_stage": stage_desc,
                "current_03_m1": persisted_m1,
                "pricing_tier": persisted_tier,
                "blocking_gate": {
                    "stage": "03-m1",
                    "verdict": persisted_m1,
                    "required": sorted(APPROVED_QUOTE_VERDICTS),
                },
                "gates": gates,
            },
        )

    # 4. Strict predecessor gate ordering checks
    preds_to_check = list(spec.required_predecessors)
    if spec.check_target_stage_predecessors and norm_target_stage:
        for extra_pred in STAGE_TARGET_PREDECESSORS.get(norm_target_stage, ()):
            if extra_pred not in preds_to_check:
                preds_to_check.append(extra_pred)

    for pred_code in preds_to_check:
        check = PREDECESSOR_CHECKS[pred_code]
        actual = str(gates.get(pred_code) or "PENDING").strip() or "PENDING"
        if not check.predicate(actual):
            stage_desc = norm_target_stage or spec.stage_label
            return (
                False,
                409,
                {
                    "error": "STAGE_PRECONDITION_FAILED",
                    "message": (
                        f"Predecessor gate {pred_code} must be {check.required_description} "
                        f"before executing Stage {stage_desc} (current: {actual})."
                    ),
                    "matter_id": mid,
                    "target_stage": stage_desc,
                    "blocking_gate": {
                        "stage": pred_code,
                        "verdict": actual,
                        "required": check.required_description,
                    },
                    "gates": gates,
                },
            )

    return True, 200, {}


def _get_doc_helpers() -> Any:
    try:
        import doc_helpers as _dh
    except ImportError:
        from backend import doc_helpers as _dh  # type: ignore[no-redef]
    return _dh


def check_route_artifact_preconditions(
    route_key: str,
    state: dict[str, Any] | None,
    *,
    tenant_id: str,
    matter_id: str = "",
) -> tuple[bool, int, dict[str, Any]]:
    """Evaluate storage-backed artifact preconditions outside ``STATE_LOCK``.

    Returns ``(ok, http_status, payload)``. When ``ok`` is True, ``payload`` includes
    ``{"pdf_verifications": [...]}`` for routes with ``require_pdf_sidecars=True`` (or
    ``{}`` otherwise). When ``ok`` is False, returns HTTP 409 ``PDF_INTEGRITY_FAILED``
    with structured ``blocking_gate`` metadata.
    """
    spec = STAGE_ROUTE_PRECONDITIONS[route_key]
    if not spec.require_pdf_sidecars:
        return True, 200, {}

    current_state = state if isinstance(state, dict) else {}
    mid = str(matter_id or current_state.get("matter_id") or "").strip()
    expected_brand = str(current_state.get("entity") or "").strip() or None

    dh = _get_doc_helpers()
    flat_objects = dh.list_matter_objects(mid, tenant_id=tenant_id)
    ok, verified_records, failure = dh.verify_matter_pdf_sidecars(
        mid,
        tenant_id=tenant_id,
        expected_brand=expected_brand,
        objects=flat_objects,
    )
    if not ok:
        fail_info = failure if isinstance(failure, dict) else {}
        pdf_file = str(fail_info.get("pdf_file") or "")
        sidecar = fail_info.get("sidecar")
        detail = str(fail_info.get("detail") or "PDF sidecar verification failed")
        fail_tid = str(fail_info.get("tenant_id") or tenant_id)
        return (
            False,
            409,
            {
                "error": "PDF_INTEGRITY_FAILED",
                "message": (
                    f"PDF sidecar verification failed for {pdf_file}: {detail}"
                    if pdf_file
                    else f"PDF sidecar verification failed: {detail}"
                ),
                "matter_id": mid,
                "tenant_id": fail_tid,
                "pdf_file": pdf_file,
                "sidecar": sidecar,
                "detail": detail,
                "blocking_gate": {
                    "stage": spec.stage_label,
                    "verdict": "PDF_INTEGRITY_FAILED",
                    "required": "valid .meta.json sidecar with matching SHA-256 and metadata",
                    "pdf_file": pdf_file,
                },
            },
        )

    return True, 200, {
        "pdf_verifications": verified_records,
        "flat_objects": flat_objects,
    }
