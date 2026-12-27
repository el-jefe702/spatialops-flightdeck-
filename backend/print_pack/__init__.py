#!/usr/bin/env python3
"""
Commercial Print Pack template registry, sanitization, and deterministic Typst
0.15.1 compilation helpers (single + batch) for SpatialOps FlightDeck.
"""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from typing import Any

import branding
import db
from doc_helpers import (
    matter_dir,
    safe_join,
    safe_slug,
    strip_forbidden_markers,
    typst_escape,
    validate_matter_id,
)

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(os.path.dirname(_SCRIPT_DIR)))

VALID_OUTPUT_MODES = ("digital", "print")
VALID_PAGE_SIZES = ("us-letter", "a4")
VALID_CARD_MODES = ("business_card", "rack_card", "reference_card")

PRINT_PACK_TEMPLATES: dict[str, dict[str, Any]] = {
    "datasheet": {
        "key": "datasheet",
        "template_file": "templates/print_pack_datasheet.typ",
        "title": "2-Page Product / Service Spec & Sell Sheet",
        "description": (
            "Hero masthead, KPI highlights, value propositions, technical specification "
            "& tier comparison table, pricing/SKU callout, and QR/CTA contact footer."
        ),
        "supported_modes": list(VALID_OUTPUT_MODES),
        "supported_page_sizes": list(VALID_PAGE_SIZES),
        "example_payloads": [
            "templates/examples/print_pack_datasheet_digital.json",
            "templates/examples/print_pack_datasheet_print.json",
            "templates/examples/print_pack_whitelabel_fieldit.json",
        ],
    },
    "workbook": {
        "key": "workbook",
        "template_file": "templates/print_pack_workbook.typ",
        "title": "Printable Client Workbook / SOP Field Manual",
        "description": (
            "Cover page, table of contents, structured modules with printable checklists, "
            "ruled fill-in notes boxes, callouts, and numbered pages with running header/footer."
        ),
        "supported_modes": list(VALID_OUTPUT_MODES),
        "supported_page_sizes": list(VALID_PAGE_SIZES),
        "example_payloads": [
            "templates/examples/print_pack_workbook_digital.json",
            "templates/examples/print_pack_workbook_print.json",
        ],
    },
    "cards": {
        "key": "cards",
        "template_file": "templates/print_pack_cards.typ",
        "title": "Business Card & Rack / Quick-Reference Card Imposition Sheet",
        "description": (
            "US Letter / A4 imposition grid with cut/crop marks supporting 10-up business cards "
            "(3.5x2 in), 2-up rack cards (4x9 in), and 4-up quick-reference cards (3.5x5 in) "
            "with front and duplex-aligned back sheets."
        ),
        "supported_modes": list(VALID_OUTPUT_MODES),
        "supported_page_sizes": list(VALID_PAGE_SIZES),
        "supported_card_modes": list(VALID_CARD_MODES),
        "example_payloads": [
            "templates/examples/print_pack_cards_business_print.json",
            "templates/examples/print_pack_cards_rack_digital.json",
        ],
    },
    "brochure": {
        "key": "brochure",
        "template_file": "templates/print_pack_brochure.typ",
        "title": "Tri-Fold / Executive Overview Brochure",
        "description": (
            "Landscape 3-panel tri-fold layout with fold guides and bleed/trim marks in print mode, "
            "and a clean linear portrait reading layout in digital mode."
        ),
        "supported_modes": list(VALID_OUTPUT_MODES),
        "supported_page_sizes": list(VALID_PAGE_SIZES),
        "example_payloads": [
            "templates/examples/print_pack_brochure_digital.json",
            "templates/examples/print_pack_brochure_print.json",
        ],
    },
}

_TEMPLATE_ALIASES: dict[str, str] = {
    "datasheet": "datasheet",
    "print_pack_datasheet": "datasheet",
    "print_pack_datasheet.typ": "datasheet",
    "workbook": "workbook",
    "print_pack_workbook": "workbook",
    "print_pack_workbook.typ": "workbook",
    "cards": "cards",
    "print_pack_cards": "cards",
    "print_pack_cards.typ": "cards",
    "brochure": "brochure",
    "print_pack_brochure": "brochure",
    "print_pack_brochure.typ": "brochure",
}


def list_print_pack_templates() -> list[dict[str, Any]]:
    """Return metadata for all registered Commercial Print Pack templates."""
    return [copy.deepcopy(spec) for spec in PRINT_PACK_TEMPLATES.values()]


def resolve_template_entry(template_key: str) -> dict[str, Any]:
    """Resolve a template key or filename to its registry metadata (fail-closed)."""
    raw = str(template_key or "").strip().lower()
    if raw.startswith("templates/"):
        raw = raw[len("templates/"):]
    canonical = _TEMPLATE_ALIASES.get(raw)
    if canonical is None:
        raise ValueError(
            f"Unknown print-pack template {template_key!r}; expected one of: {', '.join(PRINT_PACK_TEMPLATES)}"
        )
    return copy.deepcopy(PRINT_PACK_TEMPLATES[canonical])


def _sanitize_value(value: Any, *, white_label: bool, escape_typst: bool) -> Any:
    if isinstance(value, str):
        cleaned = strip_forbidden_markers(value)
        if white_label:
            cleaned = branding.scrub_parent_brands(cleaned)
        if escape_typst:
            cleaned = typst_escape(cleaned)
        return cleaned
    if isinstance(value, list):
        return [_sanitize_value(item, white_label=white_label, escape_typst=escape_typst) for item in value]
    if isinstance(value, dict):
        return {
            str(k): _sanitize_value(v, white_label=white_label, escape_typst=escape_typst)
            for k, v in value.items()
        }
    return value


def sanitize_print_pack_payload(
    payload: dict[str, Any] | None,
    *,
    white_label: bool = False,
    escape_typst: bool = False,
) -> dict[str, Any]:
    """Recursively sanitize a print-pack JSON payload for safe compilation.

    - Strips forbidden markers (TODO, PLACEHOLDER, /content/drive/).
    - When white_label=True, scrubs parent brand marks (SpatialOps, SLCreations,
      Defiant Fungi) from all string values and forces payload['white_label'] = True.
    - When escape_typst=True, escapes Typst markup characters via doc_helpers.typst_escape.
    """
    raw = payload if isinstance(payload, dict) else {}
    sanitized = _sanitize_value(raw, white_label=white_label, escape_typst=escape_typst)
    if not isinstance(sanitized, dict):
        sanitized = {}
    if white_label:
        sanitized["white_label"] = True
    return sanitized


def escape_typst_payload(payload: dict[str, Any] | None, *, white_label: bool = False) -> dict[str, Any]:
    """Sanitize and Typst-escape all string fields using doc_helpers.typst_escape."""
    return sanitize_print_pack_payload(payload, white_label=white_label, escape_typst=True)


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _extract_warnings(stderr_text: str) -> list[str]:
    warnings: list[str] = []
    for line in str(stderr_text or "").splitlines():
        s = line.strip()
        if s.lower().startswith("warning:") or "unknown font family" in s.lower():
            warnings.append(s)
    return warnings


def compile_print_pack(
    template_key: str,
    payload: dict[str, Any] | None,
    output_pdf: str,
    *,
    entity: str = "SpatialOps",
    brand_override: str | None = None,
    white_label: bool = False,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    output_mode: str | None = None,
    page_size: str | None = None,
    creation_timestamp: Any | None = None,
    created_at: Any | None = None,
    typst_bin: str = "typst",
    project_root: str | None = None,
) -> dict[str, Any]:
    """Deterministically compile a Commercial Print Pack template to PDF + .meta.json sidecar."""
    entry = resolve_template_entry(template_key)
    root_dir = os.path.abspath(project_root or _PROJECT_ROOT)
    template_src = os.path.join(root_dir, entry["template_file"])
    if not os.path.isfile(template_src):
        raise FileNotFoundError(f"Print-pack template not found: {template_src}")

    raw_payload = dict(payload) if isinstance(payload, dict) else {}
    req_white_label = bool(white_label) or bool(raw_payload.get("white_label", False))
    brand, effective_wl = branding.resolve_matter_brand(
        entity,
        brand_override=brand_override,
        white_label=req_white_label,
        tenant_id=tenant_id,
        tenant_slug=tenant_slug,
    )
    resolved_tenant_slug = tenant_slug or brand.get("tenant_slug")

    sanitized = sanitize_print_pack_payload(raw_payload, white_label=effective_wl, escape_typst=False)

    eff_mode = str(output_mode or sanitized.get("output_mode") or "digital").strip().lower()
    if eff_mode not in VALID_OUTPUT_MODES:
        raise ValueError(f"Invalid output_mode {eff_mode!r}; expected one of {VALID_OUTPUT_MODES}")
    sanitized["output_mode"] = eff_mode

    eff_size = str(page_size or sanitized.get("page_size") or "us-letter").strip().lower()
    if eff_size not in VALID_PAGE_SIZES:
        raise ValueError(f"Invalid page_size {eff_size!r}; expected one of {VALID_PAGE_SIZES}")
    sanitized["page_size"] = eff_size

    if entry["key"] == "cards" and "card_mode" in sanitized:
        cm = str(sanitized["card_mode"]).strip().lower()
        if cm not in VALID_CARD_MODES:
            raise ValueError(f"Invalid card_mode {cm!r}; expected one of {VALID_CARD_MODES}")
        sanitized["card_mode"] = cm

    build_ts_iso, build_ts_epoch = branding.resolve_build_timestamp(
        created_at,
        override=creation_timestamp,
    )

    out_pdf_abs = os.path.abspath(output_pdf)
    os.makedirs(os.path.dirname(out_pdf_abs), exist_ok=True)
    meta_path = f"{out_pdf_abs}.meta.json"

    with tempfile.TemporaryDirectory(prefix="flightdeck_printpack_") as stage_dir:
        stage_templates = os.path.join(stage_dir, "templates")
        os.makedirs(stage_templates, exist_ok=True)

        for helper_name in ("brand_theme.typ", "print_pack_helpers.typ"):
            src = os.path.join(root_dir, "templates", helper_name)
            shutil.copy2(src, os.path.join(stage_templates, helper_name))

        staged_tpl = os.path.join(stage_templates, os.path.basename(template_src))
        shutil.copy2(template_src, staged_tpl)

        staged_logo = ""
        has_tenant_brand = bool(resolved_tenant_slug or tenant_id)
        if (not effective_wl or has_tenant_brand) and brand.get("logo_path") and os.path.isfile(brand["logo_path"]):
            logo_dst = os.path.join(
                stage_templates, "assets", "brand", os.path.basename(brand["logo_path"])
            )
            os.makedirs(os.path.dirname(logo_dst), exist_ok=True)
            shutil.copy2(brand["logo_path"], logo_dst)
            staged_logo = logo_dst

        payload_path = os.path.join(stage_dir, "payload.json")
        with open(payload_path, "w", encoding="utf-8") as pf:
            json.dump(sanitized, pf, ensure_ascii=False, indent=2, sort_keys=True)

        brand_args = branding.typst_brand_args(
            brand["entity"],
            white_label=effective_wl,
            root=stage_dir,
            logo_path_override=staged_logo,
            tenant_id=tenant_id,
            tenant_slug=resolved_tenant_slug,
        )
        cmd = [
            typst_bin,
            "compile",
            "--root",
            stage_dir,
            "--creation-timestamp",
            str(int(build_ts_epoch)),
            *brand_args,
            "--input",
            "payload_file=/payload.json",
            staged_tpl,
            out_pdf_abs,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(
                f"typst compile failed (exit {proc.returncode}) for {entry['key']}: {proc.stderr.strip()}"
            )

    warnings = _extract_warnings(proc.stderr)
    pdf_bytes = os.path.getsize(out_pdf_abs)
    pdf_sha256 = _sha256_file(out_pdf_abs)
    compiled_at = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    pdf_name = os.path.basename(out_pdf_abs)

    meta_payload = {
        "template": entry["template_file"],
        "template_key": entry["key"],
        "pdf": pdf_name,
        "pdf_file": pdf_name,
        "pdf_bytes": pdf_bytes,
        "pdf_sha256": pdf_sha256,
        "compiled_at": compiled_at,
        "build_timestamp": build_ts_iso,
        "creation_timestamp": build_ts_epoch,
        "output_mode": eff_mode,
        "page_size": eff_size,
        "brand": brand["entity"],
        "white_label": effective_wl,
        "warnings": warnings,
    }
    with open(meta_path, "w", encoding="utf-8") as mf:
        json.dump(meta_payload, mf, indent=2)

    return {
        "status": "PASS",
        "exit_code": 0,
        "template_key": entry["key"],
        "template": entry["template_file"],
        "output_mode": eff_mode,
        "page_size": eff_size,
        "brand": brand["entity"],
        "white_label": effective_wl,
        "pdf_path": out_pdf_abs,
        "pdf_file": pdf_name,
        "meta_path": meta_path,
        "meta_file": os.path.basename(meta_path),
        "pdf_bytes": pdf_bytes,
        "pdf_sha256": pdf_sha256,
        "compiled_at": compiled_at,
        "creation_timestamp": build_ts_epoch,
        "warnings": warnings,
    }


def compile_print_pack_batch(
    items: list[dict[str, Any]],
    output_dir: str,
    *,
    entity: str = "SpatialOps",
    brand_override: str | None = None,
    white_label: bool = False,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    creation_timestamp: Any | None = None,
    created_at: Any | None = None,
    typst_bin: str = "typst",
    project_root: str | None = None,
) -> dict[str, Any]:
    """Compile a batch of Commercial Print Pack templates into output_dir."""
    if not isinstance(items, list) or not items:
        raise ValueError("Batch items must be a non-empty list")

    os.makedirs(output_dir, exist_ok=True)
    results: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"Batch item {idx} must be a JSON object")
        t_key = str(item.get("template") or item.get("template_key") or "").strip()
        entry = resolve_template_entry(t_key)
        item_payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        item_mode = str(item.get("output_mode") or item_payload.get("output_mode") or "digital").strip().lower()
        item_size = str(item.get("page_size") or item_payload.get("page_size") or "us-letter").strip().lower()
        item_wl = bool(item.get("white_label", white_label))
        slug = safe_slug(str(item.get("filename_prefix") or f"print_pack_{entry['key']}_{item_mode}_{idx + 1}"))
        out_pdf = safe_join(output_dir, f"{slug}.pdf")

        res = compile_print_pack(
            entry["key"],
            item_payload,
            out_pdf,
            entity=str(item.get("entity") or entity),
            brand_override=item.get("brand_override", brand_override),
            white_label=item_wl,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            output_mode=item_mode,
            page_size=item_size,
            creation_timestamp=item.get("creation_timestamp", creation_timestamp),
            created_at=created_at,
            typst_bin=typst_bin,
            project_root=project_root,
        )
        results.append(res)

    return {
        "status": "PASS",
        "count": len(results),
        "items": results,
    }


def handle_get_print_pack(handler: Any, path: str, send_body: bool = True) -> bool:
    """Handle GET /api/print-pack/templates."""
    if path == "/api/print-pack/templates":
        handler._send_json(
            200,
            {
                "status": "ok",
                "templates": list_print_pack_templates(),
                "output_modes": list(VALID_OUTPUT_MODES),
                "page_sizes": list(VALID_PAGE_SIZES),
                "card_modes": list(VALID_CARD_MODES),
            },
            send_body=send_body,
        )
        return True
    return False


def _resolve_output_target(handler: Any, body: dict[str, Any]) -> tuple[str, str, str | None, str | None, str | None]:
    """Resolve (output_dir, entity, created_at, tenant_id, tenant_slug) from request."""
    headers = getattr(handler, "headers", None)
    header_slug = str(headers.get("X-Tenant-Slug") or "").strip().lower() if headers is not None and hasattr(headers, "get") else ""
    body_slug = str(body.get("tenant_slug") or "").strip().lower() if isinstance(body, dict) else ""
    tenant_slug = header_slug or body_slug or None

    raw_mid = body.get("matter_id")
    if raw_mid is not None and str(raw_mid).strip() != "":
        tenant_id = db.resolve_request_tenant_id(handler, body=body)
        mid = validate_matter_id(raw_mid)
        with db.STATE_LOCK:
            state = db.get_state(tenant_id, mid)
        out_dir = matter_dir(tenant_id, mid)
        entity = str(body.get("entity") or state.get("entity") or "SpatialOps")
        return out_dir, entity, state.get("created_at"), tenant_id, tenant_slug

    has_explicit_tenant = bool(
        (headers is not None and hasattr(headers, "get") and headers.get("X-Tenant-Id"))
        or (isinstance(body, dict) and body.get("tenant_id"))
    )
    tenant_id = db.resolve_request_tenant_id(handler, body=body) if has_explicit_tenant else None

    out_dir = safe_join(db.DATA_DIR, "print_pack")
    os.makedirs(out_dir, exist_ok=True)
    entity = str(body.get("entity") or "SpatialOps")
    return out_dir, entity, None, tenant_id, tenant_slug


def handle_post_print_pack(handler: Any, path: str, body: dict[str, Any]) -> bool:
    """Handle POST /api/print-pack/compile and POST /api/print-pack/batch."""
    if path not in ("/api/print-pack/compile", "/api/print-pack/batch"):
        return False

    try:
        out_dir, entity, created_at, tenant_id, tenant_slug = _resolve_output_target(handler, body)
    except LookupError:
        req_mid = str(body.get("matter_id") or "").strip() or None
        handler._send_json(404, {"status": "ERROR", "error": "matter_not_found", "matter_id": req_mid})
        return True
    except ValueError as exc:
        handler._send_json(400, {"status": "ERROR", "error": str(exc)})
        return True

    brand_override = body.get("brand_override")
    white_label = bool(body.get("white_label", False))
    creation_ts = body.get("creation_timestamp")

    if path == "/api/print-pack/compile":
        import template_schemas

        t_key = str(body.get("template") or body.get("template_key") or "").strip()
        payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}
        output_mode = body.get("output_mode")
        page_size = body.get("page_size")
        try:
            entry = resolve_template_entry(t_key)
            canonical_name = f"print_pack_{entry['key']}"
            merged_payload = template_schemas.load_merged_tenant_payload(
                tenant_id or tenant_slug,
                canonical_name,
                payload,
            )
            schema_errors = template_schemas.validate_template_payload(canonical_name, merged_payload)
            if schema_errors:
                handler._send_json(
                    422,
                    {
                        "status": "ERROR",
                        "error": "schema_validation_failed",
                        "template": canonical_name,
                        "errors": schema_errors,
                    },
                )
                return True
            eff_mode = str(output_mode or merged_payload.get("output_mode") or "digital").strip().lower()
            prefix = safe_slug(str(body.get("filename_prefix") or f"print_pack_{entry['key']}_{eff_mode}"))
            out_pdf = safe_join(out_dir, f"{prefix}.pdf")
            result = compile_print_pack(
                entry["key"],
                merged_payload,
                out_pdf,
                entity=entity,
                brand_override=brand_override,
                white_label=white_label,
                tenant_id=tenant_id,
                tenant_slug=tenant_slug,
                output_mode=output_mode,
                page_size=page_size,
                creation_timestamp=creation_ts,
                created_at=created_at,
            )
        except ValueError as exc:
            handler._send_json(422, {"status": "ERROR", "error": str(exc)})
            return True
        except Exception as exc:
            handler._send_json(500, {"status": "ERROR", "error": str(exc)})
            return True

        handler._send_json(200, result)
        return True

    # POST /api/print-pack/batch
    items = body.get("items")
    try:
        result = compile_print_pack_batch(
            items if isinstance(items, list) else [],
            out_dir,
            entity=entity,
            brand_override=brand_override,
            white_label=white_label,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            creation_timestamp=creation_ts,
            created_at=created_at,
        )
    except ValueError as exc:
        handler._send_json(422, {"status": "ERROR", "error": str(exc)})
        return True
    except Exception as exc:
        handler._send_json(500, {"status": "ERROR", "error": str(exc)})
        return True

    handler._send_json(200, result)
    return True
