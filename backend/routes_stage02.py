"""Auto-split route handler module for SpatialOps Flightdeck API."""
from __future__ import annotations

import base64
import binascii
import csv
import html
import io
import json
import os
import re
import sys
import tempfile
from typing import Any
from collections.abc import Sequence

import branding
import cad_router
import db
import doc_helpers
import job_runner
import ollama_helpers
from request_helpers import resolve_brand_tenant_scope, resolve_tenant_or_400, validate_optional_matter_id
import stage_guards
from svg_sanitizer import sanitize_svg
from doc_helpers import (
    safe_slug_filename, list_matter_files,
    strip_forbidden_markers, parse_discovery,
    fallback_discovery_questions, validate_matter_id, validate_revision,
    is_blocked_db_file,
)

STATE_LOCK = db.STATE_LOCK
ALLOWED_SAVE_EXTS = {
    ".md", ".csv", ".scad", ".svg", ".txt", ".json", ".typ", ".yaml", ".yml",
    ".pdf", ".stl", ".dxf", ".step", ".stp", ".3mf", ".obj",
    ".png", ".jpg", ".jpeg", ".webp", ".zip",
}
MAX_STAGE02_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB


def _hex_to_scad_rgba(hex_color: str, alpha: float = 0.9, fallback: str = "#38BDF8") -> str:
    """Convert a #RRGGBB hex string into an OpenSCAD [r, g, b, alpha] vector."""
    raw = str(hex_color or "").strip().lstrip("#")
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", raw):
        raw = str(fallback or "38BDF8").strip().lstrip("#")
    try:
        r = round(int(raw[0:2], 16) / 255.0, 2)
        g = round(int(raw[2:4], 16) / 255.0, 2)
        b = round(int(raw[4:6], 16) / 255.0, 2)
    except ValueError:
        r, g, b = 0.22, 0.74, 0.97
    return f"[{r}, {g}, {b}, {round(float(alpha), 2)}]"


def _svg_brand_palette(
    entity: str,
    tenant_slug: str | None = None,
    tenant_id: str | None = None,
) -> dict[str, str]:
    """Return SVG/CAD colors and display label driven by backend/branding.py per avenue or tenant."""
    try:
        brand = branding.load_brand(
            entity,
            white_label=bool(tenant_slug),
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
        )
    except (ValueError, LookupError):
        brand = branding.load_brand("it_whitelabel", white_label=True)
    return {
        "label": brand["display_name"].upper(),
        "bg": brand["background"],
        "primary": brand["rule"],
        "accent": brand["accent"],
        "text": brand["masthead_text"],
        "muted": brand["muted"],
        "panel": brand["panel"],
    }


def _svg_esc(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _build_jewelry_tree_scad(
    header_lines: Sequence[str],
    *,
    stock_mm: float = 3.175,
    total_height: float = 240,
    base_diameter: float = 130,
    branch_tiers: int = 3,
    enable_secondary_forks: bool = False,
    include_earring_holes: bool = False,
    include_2d_base_cutout: bool = False,
    kerf_mm: float = 0.12,
    base_thickness_mm: float = 6.0,
    dish_rim_mm: float = 8,
    trunk_base_width_mm: float = 56,
    trunk_top_width_mm: float = 14,
    earring_hole_d_mm: float = 2.6,
    geometry_section_label: str = "Geometry Parameters",
    brand_palette: dict[str, str] | None = None,
) -> str:
    """Build parametric OpenSCAD source for the interlocking jewelry tree stand."""
    pal = brand_palette or _svg_brand_palette("it_whitelabel")
    scad_primary = _hex_to_scad_rgba(pal.get("primary", "#38BDF8"), 0.9, "#38BDF8")
    scad_accent = _hex_to_scad_rgba(pal.get("accent", "#64748B"), 0.9, "#64748B")
    scad_muted = _hex_to_scad_rgba(pal.get("muted", "#94A3B8"), 0.9, "#94A3B8")
    header_block = "\n".join(f"// {line}" for line in header_lines)
    earring_block = ""
    if include_earring_holes:
        earring_block = """
    for (t = [0 : branch_tiers - 1]) {
        y = total_height_mm * (0.32 + t * (0.58 / max(1, branch_tiers - 1)));
        span = 88 - t * 11;
        for (side = [-1, 1]) {
            translate([side * (span * 0.5), y + 14])
                circle(d = earring_hole_d_mm);
        }
    }"""
    base_cutout_line = (
        "\ntranslate([360, 0]) projection() ring_dish_base();"
        if include_2d_base_cutout
        else ""
    )
    return f"""// =====================================================================
{header_block}
// =====================================================================

/* [Render Mode] */
render_mode = "3d_assembly"; // ["3d_assembly", "2d_laser_projection"]

/* [Material & Kerf] */
stock_thickness_mm = {stock_mm};
kerf_mm = {kerf_mm};
base_thickness_mm = {base_thickness_mm};

/* [{geometry_section_label}] */
total_height_mm = {total_height};
base_diameter_mm = {base_diameter};
dish_rim_mm = {dish_rim_mm};
trunk_base_width_mm = {trunk_base_width_mm};
trunk_top_width_mm = {trunk_top_width_mm};
branch_tiers = {branch_tiers};
enable_secondary_forks = {"true" if enable_secondary_forks else "false"};
earring_hole_d_mm = {earring_hole_d_mm};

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
    }}{earring_block}
}}
}}

if (render_mode == "3d_assembly") {{
color({scad_primary}) ring_dish_base();
color({scad_accent})
    translate([0, -stock_thickness_mm / 2, base_thickness_mm])
        rotate([90, 0, 0]) linear_extrude(stock_thickness_mm) trunk_half_2d(false);
color({scad_muted})
    translate([stock_thickness_mm / 2, 0, base_thickness_mm])
        rotate([90, 0, 90]) linear_extrude(stock_thickness_mm) trunk_half_2d(true);
}} else {{
trunk_half_2d(false);
translate([180, 0]) trunk_half_2d(true);{base_cutout_line}
}}
"""


def _build_tree_svg_paths(
    branch_tiers: int,
    sub_forks: bool,
    stroke_col: str,
    slot_col: str,
    slot_y1: int,
    slot_y2: int,
) -> str:
    """Build SVG trunk, branch, fork, and interlocking slot paths for one tree panel."""
    parts = ['<path d="M-24 0 L24 0 L8 -230 L-8 -230 Z"/>']
    for t in range(branch_tiers):
        y = -int(78 + t * (135 / max(1, branch_tiers - 1)))
        span = 84 - t * 10
        lift = 24 + (t % 2) * 8
        for sgn in (-1, 1):
            parts.append(
                f'<path d="M{sgn*6} {y} L{sgn*span} {y-lift}" stroke="{stroke_col}" stroke-width="6.5" stroke-linecap="round"/>'
            )
            parts.append(
                f'<circle cx="{sgn*(span-1)}" cy="{y-lift-5}" r="3.2" fill="{stroke_col}" stroke="none"/>'
            )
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


def _build_jewelry_tree_svg(
    pal: dict[str, str],
    aria_label: str,
    header_text: str,
    *,
    branch_tiers: int = 3,
    sub_forks: bool = False,
    base_diameter: int = 130,
    feedback_text: str | None = None,
    height: int = 340,
    panel_a_offset: tuple[int, int] = (130, 300),
    panel_b_offset: tuple[int, int] = (335, 300),
    base_dish_offset: tuple[int, int] = (530, 185),
    label_offset: tuple[int, int] = (-48, 22),
) -> str:
    """Build the 640px laser-layout preview SVG for the jewelry tree panels and base dish."""
    esc_aria = _svg_esc(aria_label)
    esc_header = _svg_esc(header_text)
    h_grid = "".join(f"M0 {y}H640" for y in range(40, height - 20, 40))
    v_grid = "".join(f"M{x} 0V{height}" for x in range(80, 640, 80))
    header_y = 24 if feedback_text is not None else 26
    header_font_size = "11.5" if feedback_text is not None else "12"
    feedback_line = ""
    if feedback_text is not None:
        feedback_line = (
            f'\n  <text x="20" y="40" fill="{pal["text"]}" font-family="monospace" font-size="10">'
            f"FEEDBACK: {_svg_esc(feedback_text)}</text>"
        )
    pa = _build_tree_svg_paths(branch_tiers, sub_forks, pal["primary"], pal["accent"], 0, -115)
    pb = _build_tree_svg_paths(branch_tiers, sub_forks, pal["accent"], pal["primary"], -115, -230)
    lbl_x, lbl_y = label_offset
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 {height}" width="640" height="{height}" role="img" aria-label="{esc_aria}">
  <rect width="640" height="{height}" fill="{pal['bg']}"/>
  <g stroke="{pal['muted']}" stroke-width="0.6" opacity="0.35">
<path d="{h_grid}"/>
<path d="{v_grid}"/>
  </g>
  <text x="20" y="{header_y}" fill="{pal['primary']}" font-family="monospace" font-size="{header_font_size}">{esc_header}</text>{feedback_line}
  <g transform="translate({panel_a_offset[0]},{panel_a_offset[1]})" fill="{pal['primary']}" fill-opacity="0.08" stroke="{pal['primary']}" stroke-width="2">
{pa}
<text x="{lbl_x}" y="{lbl_y}" fill="{pal['text']}" fill-opacity="1" stroke="none" font-family="monospace" font-size="10">PANEL A · LOWER SLOT</text>
  </g>
  <g transform="translate({panel_b_offset[0]},{panel_b_offset[1]})" fill="{pal['accent']}" fill-opacity="0.08" stroke="{pal['accent']}" stroke-width="2">
{pb}
<text x="{lbl_x}" y="{lbl_y}" fill="{pal['text']}" fill-opacity="1" stroke="none" font-family="monospace" font-size="10">PANEL B · UPPER SLOT</text>
  </g>
  <g transform="translate({base_dish_offset[0]},{base_dish_offset[1]})">
<circle r="72" fill="{pal['primary']}" fill-opacity="0.07" stroke="{pal['primary']}" stroke-width="2"/>
<circle r="64" fill="none" stroke="{pal['muted']}" stroke-width="1.2" stroke-dasharray="5 4"/>
<rect x="-26" y="-2.5" width="52" height="5" fill="none" stroke="{pal['primary']}" stroke-width="1.6"/>
<rect x="-2.5" y="-26" width="5" height="52" fill="none" stroke="{pal['accent']}" stroke-width="1.6"/>
<text x="{lbl_x}" y="96" fill="{pal['text']}" font-family="monospace" font-size="10">BASE DISH · {base_diameter}mm Ø</text>
  </g>
</svg>"""


def _sync_bom_csv_text_for_revision(
    src_text: str,
    overage_count: int,
    extra_fee_usd: float,
    full_val: float,
    quote_val: float,
    tier: str,
) -> str:
    """Carry forward BOM CSV text to the next revision, upserting Client Revision Overage and recomputing totals."""
    rows = [r for r in csv.reader(io.StringIO(src_text)) if any(c.strip() for c in r)]

    if len(rows) < 2 or len(rows[0]) != 5:
        return src_text

    header = rows[0]
    item_rows: list[list[str]] = []
    memo_rows: list[list[str]] = []
    for row in rows[1:]:
        padded = [c.strip() for c in row[:5]] + [""] * max(0, 5 - len(row))
        label_l = padded[0].lower()
        cat_l = padded[1].lower()
        if label_l == "client revision overage":
            continue
        if cat_l in ("subtotal", "credit", "total"):
            continue
        if cat_l == "memo":
            memo_rows.append(padded)
            continue
        item_rows.append(padded)

    out_rows: list[list[str]] = [header] + item_rows
    if overage_count > 0:
        out_rows.append(
            ["Client Revision Overage", "Revision", f"{overage_count} rev", "40.00", f"{extra_fee_usd:.2f}"]
        )
    out_rows.extend(memo_rows)

    credit_val = max(0.0, round(full_val - quote_val, 2))
    out_rows.append(["Full Custom Value Subtotal", "Subtotal", "-", "-", f"{full_val:.2f}"])
    if credit_val > 0:
        out_rows.append([f"Courtesy / Tier Credit ({tier})", "Credit", "-", "-", f"-{credit_val:.2f}"])
    out_rows.append(["Net Locked Quote Total", "TOTAL", "-", "-", f"{quote_val:.2f}"])

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerows(out_rows)
    return buf.getvalue()


def _sync_bom_csv_for_revision(
    src_path: str,
    dst_path: str,
    overage_count: int,
    extra_fee_usd: float,
    full_val: float,
    quote_val: float,
    tier: str,
) -> None:
    """Carry forward a BOM CSV to the next revision, upserting Client Revision Overage and recomputing totals."""
    with open(src_path, "r", encoding="utf-8", errors="replace", newline="") as sf:
        src_text = sf.read()
    out_text = _sync_bom_csv_text_for_revision(
        src_text,
        overage_count=overage_count,
        extra_fee_usd=extra_fee_usd,
        full_val=full_val,
        quote_val=quote_val,
        tier=tier,
    )
    with open(dst_path, "w", encoding="utf-8", newline="") as df:
        df.write(out_text)


def handle_post_stage02(self: Any, path: str, body: dict[str, Any]) -> bool:
    if path == "/api/stage02/generate":
        if not db.require_write(self):
            return True
        principal = db.get_handler_principal(self)
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, req_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, req_mid)
        if not ok_access:
            return True
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
                try:
                    mid = validate_matter_id(state["matter_id"])
                except ValueError:
                    self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))})
                    return True
                try:
                    rev = validate_revision(state.get("revision", "v1.1"))
                except ValueError:
                    self._send_json(400, {"error": "invalid_revision", "revision": str(state.get("revision"))})
                    return True
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage02/generate", state, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
                ok_cad_rbac, cad_rbac_code, cad_rbac_err = stage_guards.check_cad_archetype_rbac(
                    principal, state, body, matter_id=mid
                )
                if not ok_cad_rbac:
                    self._send_json(cad_rbac_code, cad_rbac_err)
                    return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        slug = mid
        entity = state.get("entity", "SpatialOps")
        ok_brand_scope, tenant_slug, brand_tenant_id = resolve_brand_tenant_scope(self, body)
        if not ok_brand_scope:
            return True
        try:
            if tenant_slug:
                entity_key = "it_whitelabel"
                brand = branding.load_brand(entity_key, white_label=True, tenant_slug=tenant_slug)
            else:
                entity_key = branding.resolve_entity_key(entity)
                brand = branding.load_brand(entity_key, tenant_id=brand_tenant_id)
        except (ValueError, LookupError) as exc:
            self._send_json(422, {"status": "ERROR", "error": "invalid_brand", "detail": str(exc)})
            return True
        is_whitelabel = (entity_key == "it_whitelabel") or bool(tenant_slug)
        display_name = brand["display_name"]
        nick = state.get("nickname") or mid
        brief = state.get("intake_summary") or nick
        display_nick = branding.scrub_parent_brands(nick) if is_whitelabel else nick
        display_brief = branding.scrub_parent_brands(brief) if is_whitelabel else brief
        full_val = float(state.get("full_value_usd") or 220.0)
        quote_val = float(state["quote_usd"]) if state.get("quote_usd") is not None else full_val
        floor_val = float(state.get("overhead_floor_usd") or 65.0)
        tier = state.get("pricing_tier", "PARTNER_25")
        credit_val = max(0.0, round(full_val - quote_val, 2))
        disc = parse_discovery(state)
        questions = disc.get("questions") or fallback_discovery_questions(entity, brief)
        kind = str(body.get("kind") or "all").lower()
        is_async = bool(body.get("async", False))
        ollama_gen_fn = getattr(self, "_ollama_generate", ollama_helpers._ollama_generate)
        explicit_arch = str(body.get("cad_archetype") or disc.get("cad_archetype") or "").strip()
        cad_params = body.get("cad_params") if isinstance(body.get("cad_params"), dict) else {}

        # Pre-validate output object keys upfront
        spec_name = f"{slug}_Spec_{rev}.md"
        bom_name = f"{slug}_BOM_Pricing_{rev}.csv"
        scad_name = f"{slug}_Parametric_{rev}.scad"
        svg_name = f"{slug}_LaserLayout_{rev}.svg"
        try:
            local_mdir = None if doc_helpers.is_s3_enabled() else doc_helpers.matter_dir(tenant_id, mid)
            for _out_name in (spec_name, bom_name, scad_name, svg_name):
                doc_helpers.matter_object_key(mid, _out_name, tenant_id=tenant_id)
                if local_mdir is not None:
                    doc_helpers.safe_join(local_mdir, _out_name)
        except ValueError:
            self._send_json(400, {"error": "invalid_path"})
            return True

        def _step_spec(ctx: job_runner.JobContext) -> str:
            ctx.check_canceled()
            qa_md = "\n".join(
                f"- **{q.get('id', 'SPEC')} — {branding.scrub_parent_brands(q.get('question', '')) if is_whitelabel else q.get('question', '')}**\n"
                f"  - Locked Answer: {branding.scrub_parent_brands(q.get('answer', '')) if is_whitelabel else q.get('answer', '')}"
                for q in questions
            )
            ai_prompt = (
                f"Write a concise, practical fabrication/build specification and step-by-step assembly SOP in Markdown "
                f"for '{display_nick}' ({display_name}). Brief: {display_brief}.\n"
                f"Locked specs:\n{qa_md}\n"
                "Do NOT include placeholder tokens, TODOs, or Google Drive paths. Keep it sharp, builder-ready, under 35 lines."
            )
            ai_text, spec_src = ollama_gen_fn(ai_prompt, json_mode=False, num_predict=650, timeout=22)
            ctx.check_canceled()
            ai_text = strip_forbidden_markers(ai_text)
            if is_whitelabel:
                ai_text = branding.scrub_parent_brands(ai_text)
            if ai_text and spec_src == "ollama":
                spec_md = (
                    f"# {display_name} Build Specification — {display_nick} ({mid} · {rev})\n\n"
                    f"- **Matter ID:** `{mid}`\n"
                    f"- **Entity:** {display_name}\n"
                    f"- **Classification:** {'[CLIENT-ISOLATED]' if state.get('isolated') else 'INTERNAL'}\n"
                    f"- **Commercial Parity:** Full Value ${full_val:,.2f} | Tier `{tier}` | Net Locked Quote ${quote_val:,.2f}\n\n"
                    f"## Locked Discovery Specifications\n\n{qa_md}\n\n"
                    f"## Build Plan & Assembly SOP\n\n{ai_text}\n"
                )
            else:
                spec_md = (
                    f"# {display_name} Build Specification — {display_nick} ({mid} · {rev})\n\n"
                    f"- **Matter ID:** `{mid}`\n"
                    f"- **Entity:** {display_name}\n"
                    f"- **Classification:** {'[CLIENT-ISOLATED]' if state.get('isolated') else 'INTERNAL'}\n"
                    f"- **Scope Brief:** {strip_forbidden_markers(display_brief)}\n"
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
            final_spec_md = strip_forbidden_markers(spec_md)
            if is_whitelabel:
                final_spec_md = branding.scrub_parent_brands(final_spec_md)
            doc_helpers.put_matter_text(
                mid, spec_name, final_spec_md, tenant_id=tenant_id, content_type="text/markdown; charset=utf-8"
            )
            gen = ctx.data.setdefault("generated", [])
            if spec_name not in gen:
                gen.append(spec_name)
            return f"Wrote {spec_name} ({spec_src})"

        def _step_bom(ctx: job_runner.JobContext) -> str:
            ctx.check_canceled()
            bd_raw = state.get("quote_breakdown") or ""
            bd: dict[str, Any] = {}
            if isinstance(bd_raw, str) and bd_raw.strip():
                try:
                    parsed_bd = json.loads(bd_raw)
                    if isinstance(parsed_bd, dict):
                        bd = parsed_bd
                    else:
                        print(
                            f"[flightdeck-stage02] Quote breakdown JSON for {mid} is not an object ({type(parsed_bd).__name__}); using default rates.",
                            file=sys.stderr,
                            flush=True,
                        )
                except (json.JSONDecodeError, TypeError, ValueError) as exc:
                    print(
                        f"[flightdeck-stage02] Quote breakdown JSON parse fallback for {mid}: {type(exc).__name__}: {exc}",
                        file=sys.stderr,
                        flush=True,
                    )
                    bd = {}
            prof = ollama_helpers.get_entity_pricing_profile(entity)
            d_rate = prof["design_rate"]
            m_rate = prof["machine_rate"]
            f_rate = prof["finish_rate"]
            bom_mult = prof["bom_mult"]
            base_fee = prof["base_fee"]
            dvals = prof["defaults"]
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

            csv_buf = io.StringIO()
            writer = csv.writer(csv_buf)
            writer.writerows(rows)
            doc_helpers.put_matter_text(
                mid, bom_name, csv_buf.getvalue(), tenant_id=tenant_id, content_type="text/csv; charset=utf-8"
            )
            gen = ctx.data.setdefault("generated", [])
            if bom_name not in gen:
                gen.append(bom_name)
            return f"Wrote {bom_name}"

        def _step_cad(ctx: job_runner.JobContext) -> str:
            ctx.check_canceled()
            brief_l = f"{brief} {nick}".lower()
            pal = _svg_brand_palette(entity_key, tenant_slug=tenant_slug, tenant_id=brand_tenant_id)
            esc_nick = _svg_esc(display_nick)
            esc_mid = _svg_esc(mid)
            esc_brand = _svg_esc(pal["label"])

            if explicit_arch:
                archetype_id = explicit_arch
            else:
                archetype_id = cad_router.select_template(f"{brief} {nick}", entity=entity_key) or ""

            resolved_cad = cad_router.validate_and_resolve(archetype_id, entity_key, cad_params)
            ctx.data["cad_archetype_used"] = resolved_cad["id"]
            if resolved_cad["id"] != "none":
                header_comment = (
                    f"{display_name} — Parametric CAD ({resolved_cad['id']}) | "
                    f"Matter: {mid} ({display_nick}) | Revision: {rev}"
                )
                if is_whitelabel:
                    header_comment = branding.scrub_parent_brands(header_comment)
                with tempfile.TemporaryDirectory(prefix="flightdeck_cad_") as job_dir:
                    rendered_path = cad_router.render_sandboxed_scad(
                        resolved_cad["id"],
                        entity_key,
                        resolved_cad["params"],
                        job_dir=job_dir,
                        header_comment=header_comment,
                    )
                    with open(rendered_path, "r", encoding="utf-8") as rf:
                        scad_src = rf.read()

                is_tree = resolved_cad["id"] == "vertical_stand" and any(
                    w in brief_l for w in ("tree", "jewelry", "stand", "ring", "earring")
                )
                if is_tree:
                    base_d = int(round(resolved_cad["params"].get("dim_base_d", 130)))
                    svg_src = _build_jewelry_tree_svg(
                        pal,
                        aria_label=f"{display_nick} Laser Cut Layout",
                        header_text=f"{pal['label']} // {mid} — {display_nick} (2D LASER PREVIEW · VERTICAL_STAND)",
                        branch_tiers=3,
                        sub_forks=False,
                        base_diameter=base_d,
                        height=340,
                        panel_a_offset=(130, 300),
                        panel_b_offset=(335, 300),
                        base_dish_offset=(530, 185),
                        label_offset=(-48, 22),
                    )
                else:
                    arch_label = _svg_esc(resolved_cad["id"].upper().replace("_", " "))
                    esc_arch = _svg_esc(resolved_cad["id"])
                    esc_rev = _svg_esc(rev)
                    svg_src = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 300" width="640" height="300" role="img" aria-label="{esc_nick} {arch_label} Layout">
  <rect width="640" height="300" fill="{pal['bg']}"/>
  <text x="20" y="28" fill="{pal['primary']}" font-family="monospace" font-size="12">{esc_brand} // {esc_mid} - {esc_nick} ({arch_label} PREVIEW)</text>
  <rect x="120" y="60" width="400" height="200" rx="16" fill="{pal['primary']}" fill-opacity="0.06" stroke="{pal['primary']}" stroke-width="2"/>
  <rect x="136" y="76" width="368" height="168" rx="10" fill="none" stroke="{pal['accent']}" stroke-width="1.5" stroke-dasharray="6 4"/>
  <circle cx="148" cy="88" r="5" fill="none" stroke="{pal['muted']}" stroke-width="1.5"/>
  <circle cx="492" cy="88" r="5" fill="none" stroke="{pal['muted']}" stroke-width="1.5"/>
  <circle cx="148" cy="232" r="5" fill="none" stroke="{pal['muted']}" stroke-width="1.5"/>
  <circle cx="492" cy="232" r="5" fill="none" stroke="{pal['muted']}" stroke-width="1.5"/>
  <text x="210" y="165" fill="{pal['text']}" font-family="monospace" font-size="13">ARCHETYPE: {esc_arch} ({esc_rev})</text>
</svg>"""
                doc_helpers.put_matter_batch(
                    mid,
                    [
                        {
                            "filename": scad_name,
                            "text": scad_src,
                            "content_type": "text/plain; charset=utf-8",
                        },
                        {
                            "filename": svg_name,
                            "text": svg_src,
                            "content_type": "image/svg+xml",
                        },
                    ],
                    tenant_id=tenant_id,
                )
                gen = ctx.data.setdefault("generated", [])
                for nm in (scad_name, svg_name):
                    if nm not in gen:
                        gen.append(nm)
                return f"Wrote {scad_name}, {svg_name} ({resolved_cad['id']})"
            return f"Archetype {resolved_cad['id']} (no CAD files)"

        def _step_state_update(ctx: job_runner.JobContext) -> str:
            ctx.check_canceled()
            gen = ctx.data.get("generated", [])
            cad_used = ctx.data.get("cad_archetype_used")
            state_update: dict[str, Any] = {
                "matter_id": mid,
                "gates": {"02": "FILES_PRODUCED"},
                "event": f"Stage 02 generated {', '.join(gen)}" + (f" [archetype={cad_used}]" if cad_used else ""),
            }
            if cad_used:
                state_update["cad_archetype"] = cad_used
            with STATE_LOCK:
                cur = db.get_state(tenant_id, mid)
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage02/generate", cur, matter_id=mid
                )
                if not ok_guard:
                    ctx.data["error_result"] = guard_err
                    raise stage_guards.PreconditionConflictError(guard_code, guard_err)
                ok_cad_rbac, cad_rbac_code, cad_rbac_err = stage_guards.check_cad_archetype_rbac(
                    principal, cur, body, matter_id=mid
                )
                if not ok_cad_rbac:
                    ctx.data["error_result"] = cad_rbac_err
                    raise stage_guards.PreconditionConflictError(cad_rbac_code, cad_rbac_err)
                updated_state = db.update_state(tenant_id, state_update, allow_protected_gates=True)
            ctx.data["state"] = updated_state
            return f"Gate 02 -> FILES_PRODUCED ({len(gen)} file(s))"

        def _finalize_stage02(ctx: job_runner.JobContext) -> dict[str, Any]:
            resp_payload: dict[str, Any] = {
                "generated": list(ctx.data.get("generated", [])),
                "files": list_matter_files(tenant_id, mid),
                "state": ctx.data.get("state"),
            }
            if ctx.data.get("cad_archetype_used"):
                resp_payload["cad_archetype"] = ctx.data["cad_archetype_used"]
            return resp_payload

        steps: list[tuple[str, str, Any]] = []
        if kind in ("spec", "all"):
            steps.append(("spec", "Generate Build Specification (.md)", _step_spec))
        if kind in ("bom", "all"):
            steps.append(("bom", "Generate Commercial BOM (.csv)", _step_bom))
        if kind in ("cad", "all"):
            steps.append(("cad", "Generate Parametric CAD & Laser SVG", _step_cad))
        steps.append(("state_update", "Update Matter State & Gate 02", _step_state_update))

        if is_async:
            try:
                job = job_runner.start_job(
                    matter_id=mid,
                    stage="02",
                    steps=steps,
                    finalize_fn=_finalize_stage02,
                    initial_data={"generated": [], "cad_archetype_used": None},
                    tenant_id=tenant_id,
                )
            except job_runner.JobCapacityError as exc:
                self._send_json(exc.http_status, {"error": exc.code, "message": str(exc)})
                return True
            self._send_json(202, job)
            return True

        # Synchronous execution path (backward-compatible)
        sync_ctx = job_runner.JobContext(job_runner.RUNNER, "sync", mid, {"generated": [], "cad_archetype_used": None})
        for step_id, _label, step_fn in steps:
            try:
                step_fn(sync_ctx)
            except stage_guards.PreconditionConflictError as exc:
                self._send_json(exc.http_status, exc.error_payload)
                return True
            except LookupError:
                self._send_json(404, {"error": "matter_not_found", "matter_id": mid})
                return True
            except ValueError as exc:
                if step_id == "cad":
                    self._send_json(400, {"error": "CAD_ROUTER_REJECTED", "detail": str(exc)})
                    return True
                self._send_json(400, {"error": "stage02_validation_error", "detail": str(exc)})
                return True
        self._send_json(200, _finalize_stage02(sync_ctx))
        return True

    if path == "/api/stage02/revise":
        if not db.require_write(self):
            return True
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, req_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, req_mid)
        if not ok_access:
            return True
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
                try:
                    mid = validate_matter_id(state["matter_id"])
                except ValueError:
                    self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))})
                    return True
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage02/revise", state, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        slug = mid
        entity = state.get("entity", "SpatialOps")
        ok_brand_scope, tenant_slug, brand_tenant_id = resolve_brand_tenant_scope(self, body)
        if not ok_brand_scope:
            return True
        try:
            if tenant_slug:
                entity_key = "it_whitelabel"
                brand = branding.load_brand(entity_key, white_label=True, tenant_slug=tenant_slug)
            else:
                entity_key = branding.resolve_entity_key(entity)
                brand = branding.load_brand(entity_key, tenant_id=brand_tenant_id)
        except (ValueError, LookupError) as exc:
            self._send_json(422, {"status": "ERROR", "error": "invalid_brand", "detail": str(exc)})
            return True
        is_whitelabel = (entity_key == "it_whitelabel") or bool(tenant_slug)
        display_name = brand["display_name"]
        nick = state.get("nickname") or mid
        brief = state.get("intake_summary") or nick
        display_nick = branding.scrub_parent_brands(nick) if is_whitelabel else nick
        feedback = str(body.get("feedback") or "").strip()
        if not feedback:
            self._send_json(400, {"error": "feedback is required"})
            return True
        clean_feedback = strip_forbidden_markers(feedback)
        if is_whitelabel:
            clean_feedback = branding.scrub_parent_brands(clean_feedback)

        try:
            cur_rev = validate_revision(state.get("revision") or "v1.1")
        except ValueError:
            self._send_json(400, {"error": "invalid_revision", "revision": str(state.get("revision"))})
            return True
        m_rev = re.match(r"^v?(\d+)\.(\d+)$", cur_rev.strip(), flags=re.IGNORECASE)
        if m_rev:
            new_rev = f"v{int(m_rev.group(1))}.{int(m_rev.group(2)) + 1}"
        else:
            new_rev = "v1.2"
        new_rev = validate_revision(new_rev)

        scad_name = f"{slug}_Parametric_{new_rev}.scad"
        svg_name = f"{slug}_LaserLayout_{new_rev}.svg"

        # Locate prior .scad artifact (current revision first, else latest .scad in matter workspace)
        prev_scad_src = doc_helpers.get_matter_text(mid, f"{slug}_Parametric_{cur_rev}.scad", tenant_id=tenant_id) or ""
        if not prev_scad_src:
            scad_items = [
                it for it in doc_helpers.list_matter_objects(mid, tenant_id=tenant_id)
                if str(it.get("name") or "").lower().endswith(".scad")
            ]
            scad_items.sort(key=lambda it: str(it.get("updated_at") or ""), reverse=True)
            if scad_items:
                prev_scad_src = doc_helpers.get_matter_text(mid, str(scad_items[0]["name"]), tenant_id=tenant_id) or ""

        brief_l = f"{brief} {nick}".lower()
        tree_markers = ("ring_dish_base", "trunk_half_2d", "jewelry tree")
        if prev_scad_src:
            is_tree_artifact = any(m in prev_scad_src.lower() for m in tree_markers)
        else:
            is_tree_artifact = any(w in brief_l for w in ("tree", "jewelry", "earring"))

        fb = feedback.lower()
        rev_params: dict[str, Any] = {}
        preserved_geometry = False
        cad_archetype_used: str | None = None
        cad_params = body.get("cad_params") if isinstance(body.get("cad_params"), dict) else {}

        pal = _svg_brand_palette(entity_key, tenant_slug=tenant_slug, tenant_id=brand_tenant_id)
        esc_nick = _svg_esc(display_nick)
        esc_mid = _svg_esc(mid)
        esc_brand = _svg_esc(pal["label"])
        esc_feedback = _svg_esc(clean_feedback[:76])
        if is_tree_artifact:
            tree_arch = str(body.get("cad_archetype") or state.get("cad_archetype") or "vertical_stand").strip()
            try:
                resolved_tree = cad_router.validate_and_resolve(tree_arch, entity_key, cad_params)
                if resolved_tree["id"] == "none":
                    raise ValueError("Cannot revise OpenSCAD for cad_archetype='none'")
            except ValueError as exc:
                self._send_json(400, {"error": "CAD_ROUTER_REJECTED", "detail": str(exc)})
                return True
            cad_archetype_used = resolved_tree["id"]
            branchier = any(k in fb for k in ("branch", "twig", "fork", "fuller", "more hook", "organic", "dense", "tree"))
            taller = any(k in fb for k in ("tall", "high", "height", "crown", "longer"))
            wider = any(k in fb for k in ("wide", "span", "big", "larger", "broad"))
            thicker = any(k in fb for k in ("thick", "heavy", "sturd", "strong"))

            branch_tiers = 5 if branchier else 3
            total_height = 275 if taller else (255 if branchier else 240)
            base_diameter = 148 if wider else (138 if branchier else 130)
            stock_mm = 4.5 if thicker else 3.175
            sub_forks = branchier

            scad_src = _build_jewelry_tree_scad(
                header_lines=[
                    f"Archetype: {cad_archetype_used} | Z-up | jewelry tree revision",
                    f"{display_name} — Parametric Jewelry Tree ({new_rev} · Client Revision)",
                    f"Matter: {mid} ({display_nick}) | Previous: {cur_rev}",
                    f"Feedback: {clean_feedback}",
                    'Export 2D DXF/SVG for laser cutting by setting render_mode = "2d_laser_projection"',
                ],
                stock_mm=stock_mm,
                total_height=total_height,
                base_diameter=base_diameter,
                branch_tiers=branch_tiers,
                enable_secondary_forks=sub_forks,
                include_earring_holes=False,
                include_2d_base_cutout=False,
                geometry_section_label="Revised Geometry Parameters",
                brand_palette=pal,
            )
            svg_src = _build_jewelry_tree_svg(
                pal,
                aria_label=f"{display_nick} {new_rev} Laser Cut Layout",
                header_text=f"{pal['label']} // {mid} — {display_nick} ({new_rev.upper()} · {branch_tiers} TIERS{' + FORKS' if sub_forks else ''})",
                branch_tiers=branch_tiers,
                sub_forks=sub_forks,
                base_diameter=base_diameter,
                feedback_text=clean_feedback[:76],
                height=350,
                panel_a_offset=(135, 305),
                panel_b_offset=(345, 305),
                base_dish_offset=(538, 195),
                label_offset=(-52, 24),
            )
            rev_params = {
                "branch_tiers": branch_tiers,
                "secondary_forks": sub_forks,
                "total_height_mm": total_height,
                "base_diameter_mm": base_diameter,
                "stock_thickness_mm": stock_mm,
            }
        else:
            # Non-tree / enclosure / general CAD artifact: preserve existing geometry or route via cad_router
            preserved_geometry = True
            rev_header = (
                f"// Revision: {new_rev} (from {cur_rev}) | Matter: {mid} ({display_nick})\n"
                f"// Feedback: {clean_feedback}\n"
            )
            explicit_arch = str(body.get("cad_archetype") or "").strip()
            parsed_prev_arch = cad_router.parse_scad_archetype(prev_scad_src) if prev_scad_src else None
            state_arch = str(state.get("cad_archetype") or "").strip()
            archetype_id = (
                explicit_arch
                or parsed_prev_arch
                or state_arch
                or cad_router.select_template(f"{brief} {nick}", entity=entity_key)
                or ""
            )
            try:
                resolved_cad = cad_router.validate_and_resolve(archetype_id, entity_key, cad_params)
                if resolved_cad["id"] == "none":
                    raise ValueError("Cannot revise OpenSCAD for cad_archetype='none'")
            except ValueError as exc:
                self._send_json(400, {"error": "CAD_ROUTER_REJECTED", "detail": str(exc)})
                return True

            cad_archetype_used = resolved_cad["id"]
            clean_cad_params = resolved_cad["params"]
            if prev_scad_src:
                updated_scad = prev_scad_src
                for pk, pv in clean_cad_params.items():
                    pat = re.compile(rf"^(\s*{re.escape(pk)}\s*=\s*)[^;]+(;)", re.MULTILINE)
                    if pat.search(updated_scad):
                        updated_scad = pat.sub(rf"\g<1>{pv}\g<2>", updated_scad, count=1)
                    else:
                        rev_header += f"{pk} = {pv};\n"
                    rev_params[pk] = pv
                scad_src = rev_header + "\n" + updated_scad
                if is_whitelabel:
                    scad_src = branding.scrub_parent_brands(scad_src)
                rev_params["cad_archetype"] = cad_archetype_used
            else:
                with tempfile.TemporaryDirectory(prefix="flightdeck_cad_rev_") as job_dir:
                    rendered_path = cad_router.render_sandboxed_scad(
                        cad_archetype_used,
                        entity_key,
                        clean_cad_params,
                        job_dir=job_dir,
                        header_comment=f"{display_name} — {cad_archetype_used} ({new_rev}) | Feedback: {clean_feedback}",
                    )
                    with open(rendered_path, "r", encoding="utf-8") as rf:
                        scad_src = rf.read()
                if is_whitelabel:
                    scad_src = branding.scrub_parent_brands(scad_src)
                rev_params.update(clean_cad_params)
                rev_params["cad_archetype"] = cad_archetype_used

            svg_src = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 300" width="640" height="300" role="img" aria-label="{esc_nick} {_svg_esc(new_rev)} CAD Revision Layout">
  <rect width="640" height="300" fill="{pal['bg']}"/>
  <text x="20" y="26" fill="{pal['primary']}" font-family="monospace" font-size="12">{esc_brand} // {esc_mid} - {esc_nick} ({_svg_esc(new_rev.upper())} · PRESERVED CAD GEOMETRY)</text>
  <text x="20" y="44" fill="{pal['text']}" font-family="monospace" font-size="10">FEEDBACK: {esc_feedback}</text>
  <rect x="120" y="64" width="400" height="196" rx="16" fill="{pal['primary']}" fill-opacity="0.06" stroke="{pal['primary']}" stroke-width="2"/>
  <rect x="136" y="80" width="368" height="164" rx="10" fill="none" stroke="{pal['accent']}" stroke-width="1.5" stroke-dasharray="6 4"/>
  <text x="195" y="166" fill="{pal['text']}" font-family="monospace" font-size="12">NON-TREE CAD REVISION · {_svg_esc(new_rev.upper())}</text>
</svg>"""

        try:
            doc_helpers.put_matter_text(
                mid, scad_name, scad_src, tenant_id=tenant_id, content_type="text/plain; charset=utf-8"
            )
            doc_helpers.put_matter_text(
                mid, svg_name, svg_src, tenant_id=tenant_id, content_type="image/svg+xml"
            )
        except ValueError:
            self._send_json(400, {"error": "invalid_path"})
            return True

        generated: list[str] = [scad_name, svg_name]

        # Compute revision cap / overage & incremental fee delta
        included_revs = 1
        if m_rev:
            cur_minor = int(m_rev.group(2))
            new_minor = cur_minor + 1
            prev_rev_count = max(0, cur_minor - 1)
            rev_count = max(0, new_minor - 1)
        else:
            prev_rev_count = 0
            rev_count = 1
        prev_overage_count = max(0, prev_rev_count - included_revs)
        overage_count = max(0, rev_count - included_revs)
        overage_delta_rounds = max(0, overage_count - prev_overage_count)
        extra_fee_usd = round(overage_count * 40.0, 2)
        fee_delta_usd = round(overage_delta_rounds * 40.0, 2)

        tier = str(state.get("pricing_tier") or "PARTNER_25")
        cur_full_val = float(state["full_value_usd"]) if state.get("full_value_usd") is not None else 0.0
        cur_quote_val = float(state["quote_usd"]) if state.get("quote_usd") is not None else cur_full_val
        if fee_delta_usd > 0:
            new_full_val = round(cur_full_val + fee_delta_usd, 2)
            new_quote_val = 0.0 if tier == "PILOT_ZERO" else round(cur_quote_val + fee_delta_usd, 2)
        else:
            new_full_val = cur_full_val
            new_quote_val = cur_quote_val

        # Carry forward latest Spec (.md) with revision feedback entry if one exists
        prev_spec_name, prev_spec_raw = doc_helpers.resolve_and_get_matter_text(
            mid, slug, "Spec", ".md", rev=cur_rev, tenant_id=tenant_id
        )
        if prev_spec_raw is not None:
            spec_name = f"{slug}_Spec_{new_rev}.md"
            prev_spec_text = prev_spec_raw.rstrip()
            clean_fb = strip_forbidden_markers(feedback)
            rev_fee_label = (
                f" (+${fee_delta_usd:.2f} overage; total overage +${extra_fee_usd:.2f})"
                if fee_delta_usd > 0
                else " (included revision)"
            )
            rev_entry = f"- **{new_rev}** (from {cur_rev}): {clean_fb}{rev_fee_label}\n"
            if "## Revision Log" in prev_spec_text:
                new_spec_text = prev_spec_text + "\n" + rev_entry
            else:
                new_spec_text = prev_spec_text + "\n\n## Revision Log\n\n" + rev_entry
            try:
                doc_helpers.put_matter_text(
                    mid,
                    spec_name,
                    strip_forbidden_markers(new_spec_text),
                    tenant_id=tenant_id,
                    content_type="text/plain; charset=utf-8",
                )
            except ValueError:
                self._send_json(400, {"error": "invalid_path"})
                return True
            generated.append(spec_name)

        # Carry forward latest BOM (.csv), upserting overage row and syncing totals if one exists
        prev_bom_name, prev_bom_raw = doc_helpers.resolve_and_get_matter_text(
            mid, slug, "BOM_Pricing", ".csv", rev=cur_rev, tenant_id=tenant_id
        )
        if prev_bom_raw is not None:
            bom_name = f"{slug}_BOM_Pricing_{new_rev}.csv"
            synced_bom = _sync_bom_csv_text_for_revision(
                prev_bom_raw,
                overage_count=overage_count,
                extra_fee_usd=extra_fee_usd,
                full_val=new_full_val,
                quote_val=new_quote_val,
                tier=tier,
            )
            try:
                doc_helpers.put_matter_text(
                    mid, bom_name, synced_bom, tenant_id=tenant_id, content_type="text/csv; charset=utf-8"
                )
            except ValueError:
                self._send_json(400, {"error": "invalid_path"})
                return True
            generated.append(bom_name)

        cur_files = list_matter_files(tenant_id, mid)
        has_ref = any(f["name"].lower().endswith((".png", ".jpg", ".jpeg", ".webp")) for f in cur_files)
        fee_note = f" | OVERAGE +${extra_fee_usd:.2f}" if overage_count > 0 else ""

        rev_state_update: dict[str, Any] = {
            "matter_id": mid,
            "revision": new_rev,
            "gates": {"02": "REVISED_" + new_rev.upper().replace(".", "_")},
            "event": f"Stage 02 revised {cur_rev} -> {new_rev} ({feedback[:70]}){fee_note}",
        }
        if fee_delta_usd > 0:
            rev_state_update["full_value_usd"] = new_full_val
            rev_state_update["quote_usd"] = new_quote_val
        if cad_archetype_used:
            rev_state_update["cad_archetype"] = cad_archetype_used
        try:
            with STATE_LOCK:
                cur = db.get_state(tenant_id, mid)
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage02/revise", cur, matter_id=mid
                )
                if ok_guard:
                    state = db.update_state(tenant_id, rev_state_update, allow_protected_gates=True)
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": mid})
            return True
        if not ok_guard:
            self._send_json(guard_code, guard_err)
            return True
        self._send_json(
            200,
            {
                "revision": new_rev,
                "previous_revision": cur_rev,
                "feedback": feedback,
                "preserved_geometry": preserved_geometry,
                "revision_stats": {
                    "rev_count": rev_count,
                    "included_revs": included_revs,
                    "overage_count": overage_count,
                    "extra_fee_usd": extra_fee_usd,
                    "has_reference_photo": has_ref,
                },
                "params": rev_params,
                "generated": generated,
                "files": cur_files,
                "state": state,
            },
        )
        return True

    if path == "/api/stage02/save":
        if not db.require_write(self):
            return True
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, req_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, req_mid)
        if not ok_access:
            return True
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
                try:
                    mid = validate_matter_id(state["matter_id"])
                except ValueError:
                    self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))})
                    return True
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage02/save", state, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        safe_name = safe_slug_filename(str(body.get("name") or ""))
        if not safe_name:
            self._send_json(400, {"error": "valid filename is required"})
            return True
        ext = os.path.splitext(safe_name)[1].lower()
        if is_blocked_db_file(safe_name) or ext not in ALLOWED_SAVE_EXTS:
            self._send_json(
                400,
                {
                    "error": "disallowed_file_extension",
                    "extension": ext or "(none)",
                    "allowed_extensions": sorted(ALLOWED_SAVE_EXTS),
                },
            )
            return True
        if isinstance(body.get("base64_data"), str) and body["base64_data"].strip():
            b64 = body["base64_data"].strip()
            if "," in b64:
                b64 = b64.split(",", 1)[1]
            max_b64_len = ((MAX_STAGE02_UPLOAD_BYTES + 2) // 3) * 4 + 4
            if len(b64) > max_b64_len:
                self._send_json(
                    413,
                    {"error": "file_too_large", "max_bytes": MAX_STAGE02_UPLOAD_BYTES},
                )
                return True
            try:
                raw_bytes = base64.b64decode(b64)
            except (ValueError, binascii.Error):
                self._send_json(400, {"error": "invalid base64_data"})
                return True
            if len(raw_bytes) > MAX_STAGE02_UPLOAD_BYTES:
                self._send_json(
                    413,
                    {"error": "file_too_large", "max_bytes": MAX_STAGE02_UPLOAD_BYTES},
                )
                return True
            try:
                if ext == ".svg":
                    try:
                        sanitized_svg = sanitize_svg(raw_bytes.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError) as exc:
                        self._send_json(400, {"error": "invalid_svg", "detail": str(exc)})
                        return True
                    put_info = doc_helpers.put_matter_text(
                        mid, safe_name, sanitized_svg, tenant_id=tenant_id, content_type="image/svg+xml"
                    )
                else:
                    put_info = doc_helpers.put_matter_bytes(
                        mid, safe_name, raw_bytes, tenant_id=tenant_id, content_type=doc_helpers._guess_content_type(safe_name)
                    )
            except ValueError:
                self._send_json(400, {"error": "invalid_path"})
                return True
        else:
            text_content = str(body.get("content") or "")
            if len(text_content.encode("utf-8")) > MAX_STAGE02_UPLOAD_BYTES:
                self._send_json(
                    413,
                    {"error": "file_too_large", "max_bytes": MAX_STAGE02_UPLOAD_BYTES},
                )
                return True
            if ext == ".svg":
                try:
                    text_content = sanitize_svg(text_content)
                except ValueError as exc:
                    self._send_json(400, {"error": "invalid_svg", "detail": str(exc)})
                    return True
            try:
                put_info = doc_helpers.put_matter_text(
                    mid, safe_name, text_content, tenant_id=tenant_id, content_type=doc_helpers._guess_content_type(safe_name)
                )
            except ValueError:
                self._send_json(400, {"error": "invalid_path"})
                return True
        size = int(put_info["bytes"])
        try:
            with STATE_LOCK:
                cur = db.get_state(tenant_id, mid)
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage02/save", cur, matter_id=mid
                )
                if ok_guard:
                    db.update_state(
                        tenant_id,
                        {
                            "matter_id": mid,
                            "gates": {"02": "FILES_PRODUCED"},
                            "event": f"Stage 02 saved {safe_name} ({size} bytes)",
                        },
                        allow_protected_gates=True,
                    )
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": mid})
            return True
        if not ok_guard:
            self._send_json(guard_code, guard_err)
            return True
        self._send_json(
            200,
            {"saved": safe_name, "bytes": size, "key": put_info["key"], "files": list_matter_files(tenant_id, mid)},
        )
        return True

    if path == "/api/stage02/delete":
        if not db.require_write(self):
            return True
        body = stage_guards.strip_untrusted_bypass_keys(body)
        tenant_id = resolve_tenant_or_400(self, body=body)
        if tenant_id is None:
            return True
        ok_mid, req_mid = validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        ok_access, scoped_mid = db.check_matter_access(self, req_mid)
        if not ok_access:
            return True
        try:
            with STATE_LOCK:
                state = db.get_state(tenant_id, scoped_mid)
                try:
                    mid = validate_matter_id(state["matter_id"])
                except ValueError:
                    self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))})
                    return True
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage02/save", state, matter_id=mid
                )
                if not ok_guard:
                    self._send_json(guard_code, guard_err)
                    return True
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": scoped_mid})
            return True
        raw_name = str(body.get("name") or "").strip()
        if (
            not raw_name
            or raw_name in (".", "..")
            or any(ch in raw_name for ch in ("/", "\\", "\r", "\n", "\x00"))
            or ".." in raw_name
        ):
            self._send_json(400, {"error": "valid filename is required"})
            return True
        safe_name = safe_slug_filename(raw_name)
        if not safe_name:
            self._send_json(400, {"error": "valid filename is required"})
            return True
        ext = os.path.splitext(safe_name)[1].lower()
        if is_blocked_db_file(safe_name) or ext not in ALLOWED_SAVE_EXTS:
            self._send_json(
                400,
                {
                    "error": "disallowed_file_extension",
                    "extension": ext or "(none)",
                    "allowed_extensions": sorted(ALLOWED_SAVE_EXTS),
                },
            )
            return True
        try:
            deleted = doc_helpers.delete_matter_object(mid, safe_name, tenant_id=tenant_id)
        except ValueError:
            self._send_json(400, {"error": "invalid_path"})
            return True
        if not deleted:
            self._send_json(404, {"error": "file_not_found", "name": safe_name, "matter_id": mid})
            return True
        ok_guard = True
        guard_code = 200
        guard_err = {}
        try:
            with STATE_LOCK:
                cur = db.get_state(tenant_id, mid)
                ok_guard, guard_code, guard_err = stage_guards.check_route_preconditions(
                    "POST /api/stage02/save", cur, matter_id=mid
                )
                if ok_guard:
                    db.update_state(
                        tenant_id,
                        {
                            "matter_id": mid,
                            "event": f"Stage 02 deleted {safe_name}",
                        },
                    )
        except LookupError:
            self._send_json(404, {"error": "matter_not_found", "tenant_id": tenant_id, "matter_id": mid})
            return True
        if not ok_guard:
            self._send_json(guard_code, guard_err)
            return True
        self._send_json(
            200,
            {"deleted": safe_name, "matter_id": mid, "files": list_matter_files(tenant_id, mid)},
        )
        return True

    return False
