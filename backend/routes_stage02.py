"""Auto-split route handler module for SpatialOps Flightdeck API."""
from __future__ import annotations

import base64
import binascii
import csv
import datetime as dt
import hashlib
import html
import io
import json
import os
import re
import shutil
import tempfile
import threading
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

import branding
import cad_router
import db
import integrations
import ollama_helpers
import recursive_self_improve as rsi
from doc_helpers import (
    safe_slug, safe_slug_filename, safe_join, safe_revision, matter_dir, list_matter_files,
    resolve_matter_artifact,
    typst_escape, typst_str, _inline_md_to_typst, md_to_typst,
    csv_bom_to_typst_table, strip_forbidden_markers, parse_discovery,
    fallback_discovery_questions, validate_matter_id, validate_revision,
    ensure_within_data_dir, is_blocked_db_file,
)

STATE_LOCK = db.STATE_LOCK
EDITABLE_EXTS = {".md", ".csv", ".scad", ".svg", ".txt", ".json", ".typ", ".py", ".xml", ".yaml", ".yml"}
ALLOWED_SAVE_EXTS = {
    ".md", ".csv", ".scad", ".svg", ".txt", ".json", ".typ", ".yaml", ".yml",
    ".pdf", ".stl", ".dxf", ".step", ".stp", ".3mf", ".obj",
    ".png", ".jpg", ".jpeg", ".webp", ".zip",
}
MAX_STAGE02_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB

_SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", _SVG_NS)

_SAFE_SVG_TAGS: Dict[str, str] = {
    "svg": "svg",
    "g": "g",
    "rect": "rect",
    "circle": "circle",
    "ellipse": "ellipse",
    "line": "line",
    "polyline": "polyline",
    "polygon": "polygon",
    "path": "path",
    "text": "text",
    "tspan": "tspan",
    "title": "title",
    "desc": "desc",
    "defs": "defs",
    "clippath": "clipPath",
    "lineargradient": "linearGradient",
    "radialgradient": "radialGradient",
    "stop": "stop",
    "pattern": "pattern",
    "marker": "marker",
    "symbol": "symbol",
}

_SAFE_SVG_ATTRS = {
    "id", "class", "viewbox", "width", "height",
    "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry",
    "d", "points", "transform", "preserveaspectratio",
    "fill", "fill-opacity", "fill-rule",
    "stroke", "stroke-width", "stroke-opacity", "stroke-linecap",
    "stroke-linejoin", "stroke-dasharray", "stroke-dashoffset", "stroke-miterlimit",
    "opacity", "visibility", "display", "vector-effect", "shape-rendering",
    "font-family", "font-size", "font-weight", "font-style",
    "text-anchor", "dominant-baseline", "dx", "dy", "letter-spacing",
    "role", "aria-label", "aria-hidden",
    "offset", "stop-color", "stop-opacity",
    "gradientunits", "gradienttransform", "spreadmethod", "fx", "fy",
    "markerwidth", "markerheight", "refx", "refy", "orient", "markerunits",
    "patternunits",
}

_SAFE_SVG_ATTR_CANONICAL: Dict[str, str] = {
    "viewbox": "viewBox",
    "preserveaspectratio": "preserveAspectRatio",
    "gradientunits": "gradientUnits",
    "gradienttransform": "gradientTransform",
    "spreadmethod": "spreadMethod",
    "markerwidth": "markerWidth",
    "markerheight": "markerHeight",
    "refx": "refX",
    "refy": "refY",
    "markerunits": "markerUnits",
    "patternunits": "patternUnits",
}

_UNSAFE_XML_DECL_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY|ELEMENT|ATTLIST)\b", re.IGNORECASE)
_XML_PROLOG_RE = re.compile(r"^\s*<\?xml(?=\s)[^>]*\?>\s*", re.IGNORECASE)
_UNSAFE_ATTR_VAL_RE = re.compile(r"(?:javascript|vbscript|data)\s*:|expression\s*\(|url\s*\(", re.IGNORECASE)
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


def _svg_brand_palette(entity: str) -> Dict[str, str]:
    """Return SVG colors and display label driven by backend/branding.py per avenue."""
    try:
        brand = branding.load_brand(entity)
    except ValueError:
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


def _split_xml_tag(tag: Any) -> Tuple[str, str]:
    if not isinstance(tag, str):
        return "", ""
    if tag.startswith("{"):
        end = tag.find("}")
        if end != -1:
            return tag[1:end], tag[end + 1:]
    return "", tag


def _sanitize_svg_element(elem: ET.Element) -> Optional[ET.Element]:
    ns, local = _split_xml_tag(elem.tag)
    if ns not in ("", _SVG_NS):
        return None
    canonical_tag = _SAFE_SVG_TAGS.get(local.lower())
    if not canonical_tag:
        return None

    clean_attrs: Dict[str, str] = {}
    for attr_name, attr_val in elem.attrib.items():
        attr_ns, attr_local = _split_xml_tag(attr_name)
        if attr_ns:
            continue
        lower_attr = attr_local.lower()
        if lower_attr.startswith("on") or lower_attr not in _SAFE_SVG_ATTRS:
            continue
        val_str = str(attr_val or "")
        compact_val = re.sub(r"[\x00-\x20]+", "", val_str)
        if _UNSAFE_ATTR_VAL_RE.search(compact_val):
            continue
        out_name = _SAFE_SVG_ATTR_CANONICAL.get(lower_attr, lower_attr)
        clean_attrs[out_name] = val_str

    clean_el = ET.Element(f"{{{_SVG_NS}}}{canonical_tag}", clean_attrs)
    if elem.text is not None:
        clean_el.text = elem.text
    for child in elem:
        clean_child = _sanitize_svg_element(child)
        if clean_child is not None:
            if child.tail is not None:
                clean_child.tail = child.tail
            clean_el.append(clean_child)
    return clean_el


def sanitize_svg(raw_svg: str) -> str:
    """Parse and sanitize SVG XML, keeping only safe geometric/text elements and non-event attributes."""
    if not isinstance(raw_svg, str):
        raise ValueError("SVG content must be a UTF-8 string")
    text = raw_svg.lstrip("\ufeff").strip()
    if not text:
        raise ValueError("SVG content is empty")
    if _UNSAFE_XML_DECL_RE.search(text):
        raise ValueError("SVG DTD/ENTITY declarations are not allowed")
    text = _XML_PROLOG_RE.sub("", text, count=1)
    if "<?" in text:
        raise ValueError("SVG processing instructions are not allowed")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed SVG XML: {exc}") from exc

    ns, local = _split_xml_tag(root.tag)
    if ns not in ("", _SVG_NS) or local.lower() != "svg":
        raise ValueError("Root element must be <svg>")

    clean_root = _sanitize_svg_element(root)
    if clean_root is None:
        raise ValueError("Root element must be <svg>")
    return ET.tostring(clean_root, encoding="unicode")


def _validate_optional_matter_id(self: Any, body: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    raw = body.get("matter_id")
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return True, None
    try:
        return True, validate_matter_id(raw)
    except ValueError:
        self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(raw)})
        return False, None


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
        rows = [r for r in csv.reader(sf) if any(c.strip() for c in r)]

    if len(rows) < 2 or len(rows[0]) != 5:
        shutil.copy2(src_path, dst_path)
        return

    header = rows[0]
    item_rows: List[List[str]] = []
    memo_rows: List[List[str]] = []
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

    out_rows: List[List[str]] = [header] + item_rows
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

    with open(dst_path, "w", encoding="utf-8", newline="") as df:
        writer = csv.writer(df)
        writer.writerows(out_rows)


def handle_post_stage02(self: Any, path: str, body: Dict[str, Any]) -> bool:
    if path == "/api/stage02/generate":
        ok_mid, req_mid = _validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        with STATE_LOCK:
            state = db.get_state(req_mid)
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
        slug = mid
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
            try:
                spec_path = safe_join(mdir, spec_name)
            except ValueError:
                self._send_json(400, {"error": "invalid_path"})
                return True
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
            try:
                bom_path = safe_join(mdir, bom_name)
            except ValueError:
                self._send_json(400, {"error": "invalid_path"})
                return True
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

        cad_archetype_used: Optional[str] = None
        if kind in ("cad", "all"):
            scad_name = f"{slug}_Parametric_{rev}.scad"
            svg_name = f"{slug}_LaserLayout_{rev}.svg"
            try:
                scad_path = safe_join(mdir, scad_name)
                svg_path = safe_join(mdir, svg_name)
            except ValueError:
                self._send_json(400, {"error": "invalid_path"})
                return True
            brief_l = f"{brief} {nick}".lower()
            try:
                entity_key = branding.resolve_entity_key(entity)
            except ValueError as exc:
                self._send_json(422, {"status": "ERROR", "error": "invalid_brand", "detail": str(exc)})
                return True
            pal = _svg_brand_palette(entity_key)
            esc_nick = _svg_esc(nick)
            esc_mid = _svg_esc(mid)
            esc_brand = _svg_esc(pal["label"])
            explicit_arch = str(body.get("cad_archetype") or disc.get("cad_archetype") or "").strip()
            cad_params = body.get("cad_params") if isinstance(body.get("cad_params"), dict) else {}

            if explicit_arch:
                archetype_id = explicit_arch
            else:
                archetype_id = cad_router.select_template(f"{brief} {nick}")
                allowed = cad_router.list_archetypes_for_entity(entity_key)
                if allowed and archetype_id not in allowed:
                    archetype_id = allowed[0]

            try:
                resolved_cad = cad_router.validate_and_resolve(archetype_id, entity_key, cad_params)
            except ValueError as exc:
                self._send_json(400, {"error": "CAD_ROUTER_REJECTED", "detail": str(exc)})
                return

            cad_archetype_used = resolved_cad["id"]
            if resolved_cad["id"] != "none":
                header_comment = (
                    f"{entity} — Parametric CAD ({resolved_cad['id']}) | "
                    f"Matter: {mid} ({nick}) | Revision: {rev}"
                )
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
                    svg_src = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 340" width="640" height="340" role="img" aria-label="{esc_nick} Laser Cut Layout">
  <rect width="640" height="340" fill="{pal['bg']}"/>
  <g stroke="{pal['muted']}" stroke-width="0.6" opacity="0.35">
<path d="M0 40H640M0 80H640M0 120H640M0 160H640M0 200H640M0 240H640M0 280H640"/>
<path d="M80 0V340M160 0V340M240 0V340M320 0V340M400 0V340M480 0V340M560 0V340"/>
  </g>
  <text x="20" y="26" fill="{pal['primary']}" font-family="monospace" font-size="12">{esc_brand} // {esc_mid} — {esc_nick} (2D LASER PREVIEW · VERTICAL_STAND)</text>
  <!-- Panel A: Lower Slot Trunk -->
  <g transform="translate(130,300)" fill="{pal['primary']}" fill-opacity="0.08" stroke="{pal['primary']}" stroke-width="2">
<path d="M-24 0 L24 0 L10 -220 L-10 -220 Z"/>
<path d="M-8 -110 L-72 -140 M8 -110 L72 -140 M-8 -155 L-58 -182 M8 -155 L58 -182 M-7 -196 L-44 -216 M7 -196 L44 -216" stroke-width="8" stroke-linecap="round"/>
<line x1="0" y1="0" x2="0" y2="-110" stroke="{pal['accent']}" stroke-width="3"/>
<text x="-48" y="22" fill="{pal['text']}" fill-opacity="1" stroke="none" font-family="monospace" font-size="10">PANEL A · LOWER SLOT</text>
  </g>
  <!-- Panel B: Upper Slot Trunk -->
  <g transform="translate(335,300)" fill="{pal['accent']}" fill-opacity="0.08" stroke="{pal['accent']}" stroke-width="2">
<path d="M-24 0 L24 0 L10 -220 L-10 -220 Z"/>
<path d="M-8 -110 L-72 -140 M8 -110 L72 -140 M-8 -155 L-58 -182 M8 -155 L58 -182 M-7 -196 L-44 -216 M7 -196 L44 -216" stroke-width="8" stroke-linecap="round"/>
<line x1="0" y1="-110" x2="0" y2="-220" stroke="{pal['primary']}" stroke-width="3"/>
<text x="-48" y="22" fill="{pal['text']}" fill-opacity="1" stroke="none" font-family="monospace" font-size="10">PANEL B · UPPER SLOT</text>
  </g>
  <!-- Base Ring Dish -->
  <g transform="translate(530,185)">
<circle r="72" fill="{pal['primary']}" fill-opacity="0.07" stroke="{pal['primary']}" stroke-width="2"/>
<circle r="64" fill="none" stroke="{pal['muted']}" stroke-width="1.2" stroke-dasharray="5 4"/>
<rect x="-26" y="-2.5" width="52" height="5" fill="none" stroke="{pal['primary']}" stroke-width="1.6"/>
<rect x="-2.5" y="-26" width="5" height="52" fill="none" stroke="{pal['accent']}" stroke-width="1.6"/>
<text x="-48" y="96" fill="{pal['text']}" font-family="monospace" font-size="10">BASE DISH · 130mm Ø</text>
  </g>
</svg>"""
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
                    "event": f"Stage 02 generated {', '.join(generated)}" + (f" [archetype={cad_archetype_used}]" if cad_archetype_used else ""),
                }
            )
        resp_payload: Dict[str, Any] = {"generated": generated, "files": list_matter_files(mid), "state": state}
        if cad_archetype_used:
            resp_payload["cad_archetype"] = cad_archetype_used
        self._send_json(200, resp_payload)
        return

    if path == "/api/stage02/revise":
        ok_mid, req_mid = _validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        with STATE_LOCK:
            state = db.get_state(req_mid)
        try:
            mid = validate_matter_id(state["matter_id"])
        except ValueError:
            self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))})
            return True
        slug = mid
        entity = state.get("entity", "SpatialOps")
        nick = state.get("nickname") or mid
        brief = state.get("intake_summary") or nick
        feedback = str(body.get("feedback") or "").strip()
        if not feedback:
            self._send_json(400, {"error": "feedback is required"})
            return True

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

        mdir = matter_dir(mid)
        scad_name = f"{slug}_Parametric_{new_rev}.scad"
        svg_name = f"{slug}_LaserLayout_{new_rev}.svg"
        try:
            scad_path = safe_join(mdir, scad_name)
            svg_path = safe_join(mdir, svg_name)
        except ValueError:
            self._send_json(400, {"error": "invalid_path"})
            return True

        # Locate prior .scad artifact (current revision first, else latest .scad in matter workspace)
        prev_scad_src = ""
        try:
            prev_scad_cand = safe_join(mdir, f"{slug}_Parametric_{cur_rev}.scad")
        except ValueError:
            prev_scad_cand = ""
        if prev_scad_cand and os.path.isfile(prev_scad_cand):
            with open(prev_scad_cand, "r", encoding="utf-8", errors="replace") as pf:
                prev_scad_src = pf.read()
        elif os.path.isdir(mdir):
            safe_scad_paths: List[str] = []
            for fn in os.listdir(mdir):
                if not fn.lower().endswith(".scad"):
                    continue
                try:
                    cand = safe_join(mdir, fn)
                except ValueError:
                    continue
                if os.path.isfile(cand):
                    safe_scad_paths.append(cand)
            safe_scad_paths.sort(key=lambda p: os.path.getmtime(p), reverse=True)
            if safe_scad_paths:
                with open(safe_scad_paths[0], "r", encoding="utf-8", errors="replace") as pf:
                    prev_scad_src = pf.read()

        brief_l = f"{brief} {nick}".lower()
        tree_markers = ("ring_dish_base", "trunk_half_2d", "jewelry tree")
        if prev_scad_src:
            is_tree_artifact = any(m in prev_scad_src.lower() for m in tree_markers)
        else:
            is_tree_artifact = any(w in brief_l for w in ("tree", "jewelry", "earring"))

        fb = feedback.lower()
        rev_params: Dict[str, Any] = {}
        preserved_geometry = False

        try:
            entity_key = branding.resolve_entity_key(entity)
        except ValueError as exc:
            self._send_json(422, {"status": "ERROR", "error": "invalid_brand", "detail": str(exc)})
            return True
        pal = _svg_brand_palette(entity_key)
        esc_nick = _svg_esc(nick)
        esc_mid = _svg_esc(mid)
        esc_brand = _svg_esc(pal["label"])
        esc_feedback = _svg_esc(strip_forbidden_markers(feedback)[:76])
        if is_tree_artifact:
            branchier = any(k in fb for k in ("branch", "twig", "fork", "fuller", "more hook", "organic", "dense", "tree"))
            taller = any(k in fb for k in ("tall", "high", "height", "crown", "longer"))
            wider = any(k in fb for k in ("wide", "span", "big", "larger", "broad"))
            thicker = any(k in fb for k in ("thick", "heavy", "sturd", "strong"))

            branch_tiers = 5 if branchier else 3
            total_height = 275 if taller else (255 if branchier else 240)
            base_diameter = 148 if wider else (138 if branchier else 130)
            stock_mm = 4.5 if thicker else 3.175
            sub_forks = branchier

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

            pa = build_tree_paths(pal["primary"], pal["accent"], 0, -115)
            pb = build_tree_paths(pal["accent"], pal["primary"], -115, -230)
            svg_src = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 350" width="640" height="350" role="img" aria-label="{esc_nick} {_svg_esc(new_rev)} Laser Cut Layout">
  <rect width="640" height="350" fill="{pal['bg']}"/>
  <g stroke="{pal['muted']}" stroke-width="0.6" opacity="0.35">
<path d="M0 40H640M0 80H640M0 120H640M0 160H640M0 200H640M0 240H640M0 280H640M0 320H640"/>
<path d="M80 0V350M160 0V350M240 0V350M320 0V350M400 0V350M480 0V350M560 0V350"/>
  </g>
  <text x="20" y="24" fill="{pal['primary']}" font-family="monospace" font-size="11.5">{esc_brand} // {esc_mid} — {esc_nick} ({_svg_esc(new_rev.upper())} · {branch_tiers} TIERS{" + FORKS" if sub_forks else ""})</text>
  <text x="20" y="40" fill="{pal['text']}" font-family="monospace" font-size="10">FEEDBACK: {esc_feedback}</text>
  <g transform="translate(135,305)" fill="{pal['primary']}" fill-opacity="0.08" stroke="{pal['primary']}" stroke-width="2">
{pa}
<text x="-52" y="24" fill="{pal['text']}" fill-opacity="1" stroke="none" font-family="monospace" font-size="10">PANEL A · LOWER SLOT</text>
  </g>
  <g transform="translate(345,305)" fill="{pal['accent']}" fill-opacity="0.08" stroke="{pal['accent']}" stroke-width="2">
{pb}
<text x="-52" y="24" fill="{pal['text']}" fill-opacity="1" stroke="none" font-family="monospace" font-size="10">PANEL B · UPPER SLOT</text>
  </g>
  <g transform="translate(538,195)">
<circle r="72" fill="{pal['primary']}" fill-opacity="0.07" stroke="{pal['primary']}" stroke-width="2"/>
<circle r="64" fill="none" stroke="{pal['muted']}" stroke-width="1.2" stroke-dasharray="5 4"/>
<rect x="-26" y="-2.5" width="52" height="5" fill="none" stroke="{pal['primary']}" stroke-width="1.6"/>
<rect x="-2.5" y="-26" width="5" height="52" fill="none" stroke="{pal['accent']}" stroke-width="1.6"/>
<text x="-52" y="96" fill="{pal['text']}" font-family="monospace" font-size="10">BASE DISH · {base_diameter}mm Ø</text>
  </g>
</svg>"""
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
                f"// Revision: {new_rev} (from {cur_rev}) | Matter: {mid} ({nick})\n"
                f"// Feedback: {strip_forbidden_markers(feedback)}\n"
            )
            cad_params = body.get("cad_params") if isinstance(body.get("cad_params"), dict) else {}
            if prev_scad_src:
                updated_scad = prev_scad_src
                for pk, pv in cad_params.items():
                    if isinstance(pk, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", pk) and isinstance(pv, (int, float)) and not isinstance(pv, bool):
                        pat = re.compile(rf"^(\s*{re.escape(pk)}\s*=\s*)[^;]+(;)", re.MULTILINE)
                        if pat.search(updated_scad):
                            updated_scad = pat.sub(rf"\g<1>{pv}\g<2>", updated_scad, count=1)
                        else:
                            rev_header += f"{pk} = {pv};\n"
                        rev_params[pk] = pv
                scad_src = rev_header + "\n" + updated_scad
            else:
                archetype_id = str(body.get("cad_archetype") or "").strip() or cad_router.select_template(f"{brief} {nick}")
                allowed = cad_router.list_archetypes_for_entity(entity_key)
                if allowed and archetype_id not in allowed:
                    archetype_id = allowed[0]
                with tempfile.TemporaryDirectory(prefix="flightdeck_cad_rev_") as job_dir:
                    rendered_path = cad_router.render_sandboxed_scad(
                        archetype_id,
                        entity_key,
                        cad_params,
                        job_dir=job_dir,
                        header_comment=f"{entity} — {archetype_id} ({new_rev}) | Feedback: {strip_forbidden_markers(feedback)}",
                    )
                    with open(rendered_path, "r", encoding="utf-8") as rf:
                        scad_src = rf.read()
                rev_params["cad_archetype"] = archetype_id

            svg_src = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 300" width="640" height="300" role="img" aria-label="{esc_nick} {_svg_esc(new_rev)} CAD Revision Layout">
  <rect width="640" height="300" fill="{pal['bg']}"/>
  <text x="20" y="26" fill="{pal['primary']}" font-family="monospace" font-size="12">{esc_brand} // {esc_mid} - {esc_nick} ({_svg_esc(new_rev.upper())} · PRESERVED CAD GEOMETRY)</text>
  <text x="20" y="44" fill="{pal['text']}" font-family="monospace" font-size="10">FEEDBACK: {esc_feedback}</text>
  <rect x="120" y="64" width="400" height="196" rx="16" fill="{pal['primary']}" fill-opacity="0.06" stroke="{pal['primary']}" stroke-width="2"/>
  <rect x="136" y="80" width="368" height="164" rx="10" fill="none" stroke="{pal['accent']}" stroke-width="1.5" stroke-dasharray="6 4"/>
  <text x="195" y="166" fill="{pal['text']}" font-family="monospace" font-size="12">NON-TREE CAD REVISION · {_svg_esc(new_rev.upper())}</text>
</svg>"""

        with open(scad_path, "w", encoding="utf-8") as cf:
            cf.write(scad_src)
        with open(svg_path, "w", encoding="utf-8") as vf:
            vf.write(svg_src)

        generated: List[str] = [scad_name, svg_name]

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
        prev_spec_path = resolve_matter_artifact(mdir, slug, "Spec", ".md", rev=cur_rev)
        if prev_spec_path and os.path.isfile(prev_spec_path):
            spec_name = f"{slug}_Spec_{new_rev}.md"
            try:
                spec_path = safe_join(mdir, spec_name)
            except ValueError:
                self._send_json(400, {"error": "invalid_path"})
                return True
            with open(prev_spec_path, "r", encoding="utf-8", errors="replace") as pf:
                prev_spec_text = pf.read().rstrip()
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
            with open(spec_path, "w", encoding="utf-8") as sf:
                sf.write(strip_forbidden_markers(new_spec_text))
            generated.append(spec_name)

        # Carry forward latest BOM (.csv), upserting overage row and syncing totals if one exists
        prev_bom_path = resolve_matter_artifact(mdir, slug, "BOM_Pricing", ".csv", rev=cur_rev)
        if prev_bom_path and os.path.isfile(prev_bom_path):
            bom_name = f"{slug}_BOM_Pricing_{new_rev}.csv"
            try:
                bom_path = safe_join(mdir, bom_name)
            except ValueError:
                self._send_json(400, {"error": "invalid_path"})
                return True
            _sync_bom_csv_for_revision(
                prev_bom_path,
                bom_path,
                overage_count=overage_count,
                extra_fee_usd=extra_fee_usd,
                full_val=new_full_val,
                quote_val=new_quote_val,
                tier=tier,
            )
            generated.append(bom_name)

        cur_files = list_matter_files(mid)
        has_ref = any(f["name"].lower().endswith((".png", ".jpg", ".jpeg", ".webp")) for f in cur_files)
        fee_note = f" | OVERAGE +${extra_fee_usd:.2f}" if overage_count > 0 else ""

        state_patch: Dict[str, Any] = {
            "matter_id": mid,
            "revision": new_rev,
            "gates": {"02": "REVISED_" + new_rev.upper().replace(".", "_")},
            "event": f"Stage 02 revised {cur_rev} -> {new_rev} ({feedback[:70]}){fee_note}",
        }
        if fee_delta_usd > 0:
            state_patch["full_value_usd"] = new_full_val
            state_patch["quote_usd"] = new_quote_val

        with STATE_LOCK:
            state = db.update_state(state_patch)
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
        return

    if path == "/api/stage02/save":
        ok_mid, req_mid = _validate_optional_matter_id(self, body)
        if not ok_mid:
            return True
        with STATE_LOCK:
            state = db.get_state(req_mid)
        try:
            mid = validate_matter_id(state["matter_id"])
        except ValueError:
            self._send_json(400, {"error": "invalid_matter_id", "matter_id": str(state.get("matter_id"))})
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
        mdir = matter_dir(mid)
        try:
            fpath = safe_join(mdir, safe_name)
        except ValueError:
            self._send_json(400, {"error": "invalid_path"})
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
            if ext == ".svg":
                try:
                    sanitized_svg = sanitize_svg(raw_bytes.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as exc:
                    self._send_json(400, {"error": "invalid_svg", "detail": str(exc)})
                    return True
                with open(fpath, "w", encoding="utf-8") as tf:
                    tf.write(sanitized_svg)
            else:
                with open(fpath, "wb") as bf:
                    bf.write(raw_bytes)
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

    return False
