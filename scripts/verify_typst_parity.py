#!/usr/bin/env python3
"""
Cross-platform Typst 0.15.1 parity verification script for SpatialOps Flight Deck.

Compiles a fixed fixture matrix across all five brand entity configurations
(SpatialOps, SLCreations, Defiant Fungi, FieldIT, FieldIT-WhiteLabel) for both
Stage 02c deliverables and Stage 03-M2 commercial invoices, verifies repeated-run
SHA-256 determinism, records warning counts, and optionally compares against a
saved baseline manifest.

Exits 0 on parity match and non-zero on version mismatch, compile failure,
non-determinism, or baseline SHA-256 drift.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import platform
import re
import sys
import tempfile
import zlib
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import branding  # noqa: E402
import doc_helpers  # noqa: E402
import font_manifest  # noqa: E402
import template_catalog  # noqa: E402
import typst_runner  # noqa: E402

_PARENT_BRAND_LEAK_RE = branding._PARENT_BRAND_RE

_PDF_OBJ_RE = re.compile(rb"(\d+)\s+\d+\s+obj\b(.*?)endobj", re.DOTALL)
_PDF_STREAM_RE = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.DOTALL)
_PDF_FONT_REF_RE = re.compile(rb"/([A-Za-z0-9_.-]+)\s+(\d+)\s+\d+\s+R")
_PDF_TOUNICODE_RE = re.compile(rb"/ToUnicode\s+(\d+)\s+\d+\s+R")
_PDF_BFCHAR_BLOCK_RE = re.compile(r"beginbfchar(.*?)endbfchar", re.DOTALL)
_PDF_BFRANGE_BLOCK_RE = re.compile(r"beginbfrange(.*?)endbfrange", re.DOTALL)
_PDF_HEX_PAIR_RE = re.compile(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>")
_PDF_BFRANGE_LINE_RE = re.compile(
    r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(<([0-9A-Fa-f]+)>|\[([^\]]+)\])"
)
_PDF_CONTENT_TOKEN_RE = re.compile(
    rb"/([A-Za-z0-9_.-]+)\s+[0-9.]+\s+Tf|\((?:\\.|[^\\)])*\)|<([0-9A-Fa-f]+)>"
)

FIXED_TIMESTAMP_ISO = "2026-01-01T00:00:00Z"
FIXED_CREATION_TIMESTAMP = 1767225600
FIXED_MATTER_ID = "MAT-20260101-001"
FIXED_REV = "v1.1"

ENTITY_MATRIX: tuple[tuple[str, bool], ...] = (
    ("SpatialOps", False),
    ("SLCreations", False),
    ("Defiant Fungi", False),
    ("FieldIT", False),
    ("FieldIT-WhiteLabel", True),
)

SAMPLE_SPEC_MD = """# Parity Fixture Spec
## 1. Mechanical & Electrical Envelope
- Verify **tolerance** of `+/-0.15mm` with `#` / `$` / `@` / `<` / `>` / `_` / `[` / `]` escaping.
- Mount `ESP32-P4` controller with M3 brass inserts.

### Assembly Sequence
1. Inspect laser-cut stock and verify kerf compensation.
2. Dry-fit interlocking tabs and verify **QA** sign-off.
"""

SAMPLE_BOM_CSV = """Line Item,Category,Qty/Hrs,Unit Rate ($),Line Total ($)
Precision Fabrication & QA,Manufacturing,2,$85.00,$170.00
Courtesy / Tier Credit (PARTNER_25),Credit,-,-,-$42.50
Net Locked Quote Total,TOTAL,-,-,$127.50
"""


def _decompress_pdf_stream(raw_stream: bytes) -> bytes | None:
    """Attempt to decompress a PDF FlateDecode stream using stdlib zlib."""
    for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
        try:
            return zlib.decompress(raw_stream, wbits)
        except zlib.error:
            continue
    return None


def _hex_to_unicode(hex_str: str) -> str:
    """Decode a PDF CMap hex string into Unicode text."""
    padded = hex_str if len(hex_str) % 2 == 0 else f"0{hex_str}"
    raw = bytes.fromhex(padded)
    if len(raw) >= 2 and len(raw) % 2 == 0:
        return raw.decode("utf-16-be", errors="ignore")
    return raw.decode("latin-1", errors="ignore")


def _parse_tounicode_cmap(cmap_text: str) -> dict[int, str]:
    """Parse PDF ToUnicode CMap beginbfchar/beginbfrange tables into CID->text mappings."""
    mapping: dict[int, str] = {}
    for block in _PDF_BFCHAR_BLOCK_RE.findall(cmap_text):
        for src_hex, dst_hex in _PDF_HEX_PAIR_RE.findall(block):
            mapping[int(src_hex, 16)] = _hex_to_unicode(dst_hex)
    for block in _PDF_BFRANGE_BLOCK_RE.findall(cmap_text):
        for match in _PDF_BFRANGE_LINE_RE.finditer(block):
            start = int(match.group(1), 16)
            end = int(match.group(2), 16)
            if match.group(4):
                base = int(match.group(4), 16)
                for offset in range(end - start + 1):
                    mapping[start + offset] = chr(base + offset)
            elif match.group(5):
                targets = re.findall(r"<([0-9A-Fa-f]+)>", match.group(5))
                for offset, target_hex in enumerate(targets):
                    if start + offset <= end:
                        mapping[start + offset] = _hex_to_unicode(target_hex)
    return mapping


def _unescape_pdf_literal(data: bytes) -> bytes:
    """Unescape PDF literal string escapes and octal sequences."""
    out = bytearray()
    idx = 0
    length = len(data)
    while idx < length:
        byte = data[idx]
        if byte == 92 and idx + 1 < length:
            nxt = data[idx + 1]
            if nxt == ord("n"):
                out.append(10)
                idx += 2
            elif nxt == ord("r"):
                out.append(13)
                idx += 2
            elif nxt == ord("t"):
                out.append(9)
                idx += 2
            elif nxt == ord("b"):
                out.append(8)
                idx += 2
            elif nxt == ord("f"):
                out.append(12)
                idx += 2
            elif nxt in (ord("("), ord(")"), 92):
                out.append(nxt)
                idx += 2
            elif nxt in (10, 13):
                idx += 2
                if nxt == 13 and idx < length and data[idx] == 10:
                    idx += 1
            elif 48 <= nxt <= 55:
                oct_digits = bytes([nxt])
                idx += 2
                for _ in range(2):
                    if idx < length and 48 <= data[idx] <= 55:
                        oct_digits += bytes([data[idx]])
                        idx += 1
                    else:
                        break
                out.append(int(oct_digits, 8) & 0xFF)
            else:
                out.append(nxt)
                idx += 2
        else:
            out.append(byte)
            idx += 1
    return bytes(out)


def _decode_pdf_bytes_with_cmap(data: bytes, cmap: dict[int, str] | None) -> str:
    """Decode PDF string bytes through an optional 2-byte/1-byte ToUnicode CMap."""
    if not cmap:
        return data.decode("latin-1", errors="ignore")
    if len(data) >= 2 and len(data) % 2 == 0:
        chars: list[str] = []
        hits = 0
        for pos in range(0, len(data), 2):
            cid = (data[pos] << 8) | data[pos + 1]
            if cid in cmap:
                chars.append(cmap[cid])
                hits += 1
        if hits > 0:
            return "".join(chars)
    return "".join(cmap.get(b, chr(b)) for b in data)


def extract_pdf_text_segments(pdf_bytes: bytes) -> list[str]:
    """Extract raw PDF text, decompressed FlateDecode stream text, and ToUnicode-decoded text."""
    segments: list[str] = [pdf_bytes.decode("latin-1", errors="ignore")]

    # Scan all FlateDecode streams (including standalone/synthetic streams outside obj wrappers)
    for stream_match in _PDF_STREAM_RE.finditer(pdf_bytes):
        decompressed = _decompress_pdf_stream(stream_match.group(1))
        if decompressed is not None:
            segments.append(decompressed.decode("latin-1", errors="ignore"))

    # Parse indirect objects to reconstruct Typst's ToUnicode CID->Unicode text streams
    objs: dict[int, tuple[bytes, bytes | None]] = {}
    for obj_match in _PDF_OBJ_RE.finditer(pdf_bytes):
        oid = int(obj_match.group(1))
        body = obj_match.group(2)
        sm = _PDF_STREAM_RE.search(body)
        dec = _decompress_pdf_stream(sm.group(1)) if sm else None
        objs[oid] = (body, dec)

    font_cmaps: dict[int, dict[int, str]] = {}
    for oid, (body, _) in objs.items():
        tu_match = _PDF_TOUNICODE_RE.search(body)
        if tu_match:
            tu_oid = int(tu_match.group(1))
            if tu_oid in objs and objs[tu_oid][1] is not None:
                tu_bytes = objs[tu_oid][1]
                assert tu_bytes is not None
                cmap = _parse_tounicode_cmap(tu_bytes.decode("latin-1", errors="ignore"))
                if cmap:
                    font_cmaps[oid] = cmap

    name_to_cmap: dict[str, dict[int, str]] = {}
    for _oid, (body, _) in objs.items():
        if b"/Font" in body:
            for fm in _PDF_FONT_REF_RE.finditer(body):
                fname = fm.group(1).decode("latin-1", errors="ignore")
                ref_oid = int(fm.group(2))
                if ref_oid in font_cmaps:
                    name_to_cmap[fname] = font_cmaps[ref_oid]

    for _oid, (_body, dec) in objs.items():
        if dec is None or b"BT" not in dec:
            continue
        cur_cmap: dict[int, str] | None = None
        decoded_parts: list[str] = []
        for token in _PDF_CONTENT_TOKEN_RE.finditer(dec):
            if token.group(1) is not None:
                fname = token.group(1).decode("latin-1", errors="ignore")
                cur_cmap = name_to_cmap.get(fname)
            elif token.group(2) is not None:
                hex_str = token.group(2).decode("ascii", errors="ignore")
                if len(hex_str) % 2 == 0:
                    decoded_parts.append(
                        _decode_pdf_bytes_with_cmap(bytes.fromhex(hex_str), cur_cmap)
                    )
            else:
                lit_bytes = _unescape_pdf_literal(token.group(0)[1:-1])
                decoded_parts.append(_decode_pdf_bytes_with_cmap(lit_bytes, cur_cmap))
        if decoded_parts:
            segments.append("".join(decoded_parts))

    return segments


def scan_whitelabel_leaks(pdf_path: Path, meta_path: Path | None = None) -> list[str]:
    """Scan a white-label PDF (raw, FlateDecode, ToUnicode text) and .meta.json for parent brand leaks."""
    leaks: set[str] = set()
    pdf_bytes = pdf_path.read_bytes()
    for segment in extract_pdf_text_segments(pdf_bytes):
        for match in branding._PARENT_BRAND_RE.findall(segment):
            leaks.add(match)

    if meta_path is not None and meta_path.is_file():
        meta_text = meta_path.read_text(encoding="utf-8", errors="ignore")
        for match in branding._PARENT_BRAND_RE.findall(meta_text):
            leaks.add(match)

    return sorted(leaks)


def build_stage02c_fixture_source(entity_label: str, white_label: bool) -> str:
    """Build deterministic Stage 02c deliverable Typst source for a given entity."""
    brand = branding.load_brand(entity_label, white_label=white_label)
    display_label = brand["display_name"] if white_label else entity_label
    theme_import = branding.typst_template_import_path()
    classification = "CLIENT-ISOLATED"
    slug = FIXED_MATTER_ID
    nick = f"Parity Fixture ({display_label})"
    brief = f"Deterministic Stage 02c parity build for {display_label}."
    questions = doc_helpers.fallback_discovery_questions(display_label, brief)

    kpi_block = (
        "#kpi_grid((\n"
        '  (label: "FULL CUSTOM VALUE", value: "$170.00", note: "Baseline scope valuation"),\n'
        '  (label: "TIER / CREDIT", value: "-$42.50", note: "PARTNER_25"),\n'
        '  (label: "NET LOCKED QUOTE", value: "$127.50", note: "Commercial parity locked"),\n'
        f'  (label: "QA & FIREWALL", value: "PASS", note: {doc_helpers.typst_str(classification)}),\n'
        "))\n"
    )
    q_rows = ",\n    ".join(
        f"({doc_helpers.typst_str(q['id'])}, {doc_helpers.typst_str(q['question'])}, {doc_helpers.typst_str(q['answer'])},)"
        for q in questions
    )
    qa_block = (
        '#section_bar("01", "Project Scope & Locked Discovery Specifications")\n'
        f'#callout_box("SCOPE BRIEF", {doc_helpers.typst_str(brief)})\n#v(4pt)\n'
        "#brand_table(\n"
        "  columns: (68pt, 1fr, 1.2fr),\n"
        '  headers: ("SPEC ID", "SPECIFICATION QUESTION", "LOCKED ENGINEERING ANSWER"),\n'
        f"  rows: (\n    {q_rows},\n  ),\n"
        ")\n"
    )
    spec_block = (
        '\n#section_bar("02", "Build Specification & Assembly SOP")\n'
        f"{doc_helpers.md_to_typst(SAMPLE_SPEC_MD, drop_h1=True)}\n"
    )
    bom_block = (
        '\n#section_bar("03", "Commercial Value & Bill of Materials")\n'
        f"{doc_helpers.csv_bom_to_typst_table(SAMPLE_BOM_CSV)}"
    )
    manifest_block = (
        '\n#section_bar("04", "Produced Project Files & CAD Artifacts")\n'
        '#callout_box("ARTIFACTS", "Fixed parity fixture matrix.")\n'
    )
    return (
        f'#import "{theme_import}": *\n'
        f'#show: brand_page_setup.with(doc_code: {doc_helpers.typst_str(f"{slug} DELIVERABLE")}, '
        f'classification: {doc_helpers.typst_str(classification)}, rev: {doc_helpers.typst_str(FIXED_REV)})\n\n'
        "#doc_masthead(\n"
        '  "STAGE 02C · DELIVERABLE PACKAGE",\n'
        f"  {doc_helpers.typst_str(nick)},\n"
        f'  subtitle: {doc_helpers.typst_str(f"Matter {slug}")},\n'
        f"  matter_id: {doc_helpers.typst_str(slug)},\n"
        f"  rev: {doc_helpers.typst_str(FIXED_REV)},\n"
        f"  classification: {doc_helpers.typst_str(classification)},\n"
        f"  timestamp: {doc_helpers.typst_str(FIXED_TIMESTAMP_ISO)},\n"
        ")\n\n"
        f"{kpi_block}\n{qa_block}\n{spec_block}\n{bom_block}\n{manifest_block}\n"
    )


def build_stage03m2_fixture_source(entity_label: str, white_label: bool) -> str:
    """Build deterministic Stage 03-M2 commercial invoice Typst source for a given entity."""
    brand = branding.load_brand(entity_label, white_label=white_label)
    display_label = brand["display_name"] if white_label else entity_label
    theme_import = branding.typst_template_import_path()
    classification = "CLIENT-ISOLATED"
    inv_name = f"INV-{FIXED_MATTER_ID}_{FIXED_REV}"
    project_line = f"Parity Fixture ({display_label}) ({FIXED_MATTER_ID})"
    issuer = brand["issuer_line"]
    bom_table_markup = doc_helpers.csv_bom_to_typst_table(SAMPLE_BOM_CSV)

    return (
        f'#import "{theme_import}": *\n'
        f'#show: brand_page_setup.with(doc_code: {doc_helpers.typst_str(inv_name)}, '
        f'classification: {doc_helpers.typst_str(classification)}, rev: {doc_helpers.typst_str(FIXED_REV)})\n\n'
        "#doc_masthead(\n"
        '  "STAGE 03-M2 · COMMERCIAL INVOICE",\n'
        f'  {doc_helpers.typst_str(f"Invoice {inv_name}")},\n'
        f"  subtitle: {doc_helpers.typst_str(project_line)},\n"
        f"  matter_id: {doc_helpers.typst_str(FIXED_MATTER_ID)},\n"
        f"  rev: {doc_helpers.typst_str(FIXED_REV)},\n"
        f"  classification: {doc_helpers.typst_str(classification)},\n"
        f"  timestamp: {doc_helpers.typst_str(FIXED_TIMESTAMP_ISO)},\n"
        ")\n\n"
        "#grid(columns: (1fr, 1fr), gutter: 10pt,\n"
        f'  callout_box("ISSUED BY", {doc_helpers.typst_str(issuer)}),\n'
        f'  callout_box("PROJECT & SCOPE", {doc_helpers.typst_str(project_line)}),\n'
        ")\n\n"
        "#kpi_grid((\n"
        '  (label: "FULL CUSTOM VALUE", value: "$170.00", note: "Pre-credit baseline"),\n'
        '  (label: "TIER / COURTESY CREDIT", value: "-$42.50", note: "PARTNER_25"),\n'
        '  (label: "NET AMOUNT DUE", value: "$127.50", note: "Draft staged — manual send"),\n'
        "))\n\n"
        '#section_bar("01", "Itemized Value & Commercial Summary")\n'
        f"{bom_table_markup}\n"
        "#v(10pt)\n"
        '#callout_box("DISPATCH & REMITTANCE POLICY", "Delivered as a PLAIN_TEXT Gmail draft only (automated send disabled). Reference invoice number on remittance.")\n'
    )


def build_whitelabel_font_matrix() -> list[tuple[str, str, str, str]]:
    """Build (display, body, mono, caption) combinations covering every studio font in the manifest."""
    allowed = font_manifest.STUDIO_ALLOWED_FONTS
    displays = allowed["display"]
    bodies = allowed["body"]
    monos = allowed["mono"]
    count = max(len(displays), len(bodies), len(monos))
    combos: list[tuple[str, str, str, str]] = []
    for idx in range(count):
        disp = displays[idx % len(displays)]
        body = bodies[idx % len(bodies)]
        mono = monos[idx % len(monos)]
        caption = "Lora" if (disp == "Lora" or body == "Lora") else "Inter"
        combos.append((disp, body, mono, caption))
    return combos


def build_whitelabel_font_smoke_fixture(
    display_font: str,
    body_font: str,
    mono_font: str,
    caption_font: str,
) -> tuple[dict[str, str], str]:
    """Build a neutral white-label brand config and Typst smoke fixture for a studio font combo."""
    base_brand = branding.load_brand("FieldIT-WhiteLabel", white_label=True)
    wl_brand = dict(base_brand)
    wl_brand.update(
        {
            "display_name": "Apex Telemetry Systems",
            "tagline": "PRECISION FIELD OPERATIONS · VERIFIED HANDOFF",
            "issuer_line": "Apex Telemetry Systems · Technical Operations",
            "logo_path": "",
            "font_heading": display_font,
            "font_body": body_font,
            "font_mono": mono_font,
            "font_caption": caption_font,
        }
    )

    theme_import = branding.typst_template_import_path()
    font_summary = (
        f"Display: {display_font} | Body: {body_font} | "
        f"Mono: {mono_font} | Caption: {caption_font}"
    )
    typ_source = (
        f'#import "{theme_import}": *\n'
        '#show: brand_page_setup.with(doc_code: "WL-FONT-SMOKE", '
        'classification: "CLIENT-ISOLATED", rev: "v1.1")\n\n'
        "#doc_masthead(\n"
        '  "WHITE-LABEL TYPOGRAPHY SMOKE FIXTURE",\n'
        '  "Studio Font Parity Verification",\n'
        f"  subtitle: {doc_helpers.typst_str(font_summary)},\n"
        f"  matter_id: {doc_helpers.typst_str(FIXED_MATTER_ID)},\n"
        f"  rev: {doc_helpers.typst_str(FIXED_REV)},\n"
        '  classification: "CLIENT-ISOLATED",\n'
        f"  timestamp: {doc_helpers.typst_str(FIXED_TIMESTAMP_ISO)},\n"
        ")\n\n"
        "#kpi_grid((\n"
        f'  (label: "DISPLAY", value: {doc_helpers.typst_str(display_font)}, note: "Heading face"),\n'
        f'  (label: "BODY", value: {doc_helpers.typst_str(body_font)}, note: "Body copy face"),\n'
        f'  (label: "MONO", value: {doc_helpers.typst_str(mono_font)}, note: "Technical code face"),\n'
        "))\n\n"
        '#section_bar("01", "Typography & Code Rendering Verification")\n'
        f'#callout_box("FONT STACK", {doc_helpers.typst_str(font_summary)})\n'
        "#v(4pt)\n"
        'Regular body copy with *bold emphasis* and inline telemetry `SHA256=OK PORT=8080`.\n\n'
        "#brand_table(\n"
        "  columns: (90pt, 1fr, 1fr),\n"
        '  headers: ("ROLE", "SELECTED FAMILY", "SAMPLE"),\n'
        "  rows: (\n"
        f'    ("display", {doc_helpers.typst_str(display_font)}, "Heading Telemetry"),\n'
        f'    ("body", {doc_helpers.typst_str(body_font)}, "Operational Specification"),\n'
        f'    ("mono", {doc_helpers.typst_str(mono_font)}, raw("0x4A9F :: 10.0.42.1/24")),\n'
        "  ),\n"
        ")\n"
    )
    return wl_brand, typ_source


def _discover_standalone_templates() -> list[dict[str, Any]]:
    """Discover standalone templates from the canonical catalog and verify disk parity."""
    discovered = doc_helpers.list_typst_templates(str(REPO_ROOT / "templates"))
    discovered_names = sorted(str(t["name"]) for t in discovered)
    catalog_names = sorted(template_catalog.CANONICAL_TEMPLATE_CATALOG.keys())
    if discovered_names != catalog_names:
        raise typst_runner.TypstCompileError(
            f"Template catalog mismatch: disk={discovered_names} vs catalog={catalog_names}",
            exit_code=1,
        )
    return discovered


def _discover_example_fixtures() -> list[tuple[str, Path]]:
    """Discover all example JSON payloads from the canonical catalog and verify none are unmapped."""
    examples_dir = REPO_ROOT / "templates" / "examples"
    catalog_pairs = template_catalog.iter_example_fixtures()
    mapped_rel_paths: set[str] = set()
    fixtures: list[tuple[str, Path]] = []
    for tpl_name, rel_path in catalog_pairs:
        norm_rel = rel_path.replace("\\", "/")
        abs_path = (REPO_ROOT / norm_rel).resolve()
        if not abs_path.is_file():
            raise typst_runner.TypstCompileError(
                f"Catalog example fixture not found on disk: {norm_rel}",
                exit_code=1,
            )
        mapped_rel_paths.add(norm_rel)
        fixtures.append((tpl_name, abs_path))

    disk_rel_paths = {
        f"templates/examples/{p.name}"
        for p in sorted(examples_dir.glob("*.json"))
        if p.is_file()
    }
    unmapped = sorted(disk_rel_paths - mapped_rel_paths)
    if unmapped:
        raise typst_runner.TypstCompileError(
            f"Unmapped example JSON fixtures found in templates/examples/: {unmapped}",
            exit_code=1,
        )
    return fixtures


def _compile_dynamic_parity_entry(
    *,
    tmp_path: Path,
    fixture_key: str,
    template_name: str,
    entity_label: str,
    white_label: bool,
    payload_file: Path | None,
    repeat: int,
    strict_warnings: bool,
    creation_timestamp: int,
    typst_version: str,
) -> tuple[dict[str, Any], bool]:
    """Compile a standalone template default or example fixture repeatedly and verify determinism."""
    # Use a neutral hash stem so harness fixture keys (e.g. FieldIT-WhiteLabel) do not pollute .meta.json
    neutral_stem = hashlib.sha256(fixture_key.encode("utf-8")).hexdigest()[:16]
    digests: list[str] = []
    last_result: dict[str, Any] | None = None
    last_leaks: list[str] = []

    for run_idx in range(max(1, repeat)):
        pdf_file = tmp_path / f"dyn_{neutral_stem}_run{run_idx}.pdf"
        meta_file = tmp_path / f"dyn_{neutral_stem}_run{run_idx}.pdf.meta.json"
        try:
            res = branding.compile_dynamic_template(
                template_name,
                str(pdf_file),
                entity_label,
                payload_file=str(payload_file) if payload_file is not None else None,
                white_label=white_label,
                created_at=FIXED_TIMESTAMP_ISO,
                creation_timestamp=creation_timestamp,
                matter_id=FIXED_MATTER_ID,
                meta_path=str(meta_file),
                use_payload_file_input=payload_file is not None,
            )
        except Exception as exc:
            raise typst_runner.TypstCompileError(
                f"Standalone template compile failed for {fixture_key}: {exc}",
                exit_code=1,
                stderr=str(exc),
                typst_version=typst_version,
            ) from exc

        warnings = list(res.get("warnings") or [])
        if strict_warnings and warnings:
            raise typst_runner.TypstCompileError(
                f"Typst emitted {len(warnings)} warning(s) for {fixture_key} in strict mode",
                exit_code=1,
                stderr=str(res.get("stderr") or "\n".join(warnings)),
                typst_version=typst_version,
                warnings=warnings,
            )

        if white_label:
            leaks = scan_whitelabel_leaks(pdf_file, meta_file)
            if leaks:
                raise typst_runner.TypstCompileError(
                    f"Parent brand leak(s) detected in white-label output for {fixture_key}: {leaks}",
                    exit_code=1,
                    stderr=f"Parent brand leaks: {leaks}",
                    typst_version=typst_version,
                )
            last_leaks = leaks

        digests.append(str(res["pdf_sha256"]))
        last_result = res

    assert last_result is not None
    deterministic = len(set(digests)) == 1
    entry: dict[str, Any] = {
        "entity_input": entity_label,
        "entity_canonical": str(last_result["brand"]),
        "white_label": bool(last_result["white_label"]),
        "doc_type": "example_fixture" if payload_file is not None else "standalone_template_default",
        "template_name": template_name,
        "example_payload": (
            f"templates/examples/{payload_file.name}" if payload_file is not None else ""
        ),
        "pdf_sha256": str(last_result["pdf_sha256"]),
        "pdf_bytes": int(last_result["pdf_bytes"]),
        "warning_count": len(last_result.get("warnings") or []),
        "warnings": list(last_result.get("warnings") or []),
        "parent_brand_leaks": last_leaks,
        "deterministic": deterministic,
        "runs": len(digests),
    }
    return entry, deterministic


def run_fixture_matrix(
    *,
    repeat: int = 2,
    strict_warnings: bool = False,
    creation_timestamp: int = FIXED_CREATION_TIMESTAMP,
) -> dict[str, Any]:
    """Compile all synthetic, standalone template, and example fixtures and verify SHA-256 determinism."""
    typst_version = typst_runner.verify_typst_version()
    standalone_templates = _discover_standalone_templates()
    example_fixtures = _discover_example_fixtures()

    fixtures: dict[str, dict[str, Any]] = {}
    whitelabel_font_fixtures: dict[str, dict[str, Any]] = {}
    nondeterministic: list[str] = []
    synthetic_count = 0
    standalone_count = 0
    example_count = 0

    with tempfile.TemporaryDirectory(prefix="flightdeck_typst_parity_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        for entity_label, white_label in ENTITY_MATRIX:
            slug = doc_helpers.safe_slug(entity_label)
            doc_specs = (
                ("stage02c_deliverable", build_stage02c_fixture_source(entity_label, white_label)),
                ("stage03m2_invoice", build_stage03m2_fixture_source(entity_label, white_label)),
            )
            for doc_type, typ_source in doc_specs:
                fixture_key = f"{entity_label}::{doc_type}"
                typ_file = tmp_path / f"{slug}_{doc_type}.typ"
                typ_file.write_text(typ_source, encoding="utf-8")

                digests: list[str] = []
                last_result: typst_runner.TypstCompileResult | None = None
                last_leaks: list[str] = []
                for run_idx in range(max(1, repeat)):
                    pdf_file = tmp_path / f"{slug}_{doc_type}_run{run_idx}.pdf"
                    log_file = tmp_path / f"{slug}_{doc_type}_run{run_idx}_build_log.json"
                    res = typst_runner.compile_typst(
                        str(typ_file),
                        str(pdf_file),
                        entity_label,
                        white_label=white_label,
                        build_log_path=str(log_file),
                        strict_warnings=strict_warnings,
                        creation_timestamp=creation_timestamp,
                    )
                    if white_label:
                        leaks = scan_whitelabel_leaks(pdf_file)
                        if leaks:
                            raise typst_runner.TypstCompileError(
                                f"Parent brand leak(s) detected in white-label output for {fixture_key}: {leaks}",
                                exit_code=1,
                                stderr=f"Parent brand leaks: {leaks}",
                                typst_version=typst_version,
                            )
                        last_leaks = leaks
                    digests.append(res.pdf_sha256)
                    last_result = res

                assert last_result is not None
                deterministic = len(set(digests)) == 1
                if not deterministic:
                    nondeterministic.append(fixture_key)

                fixtures[fixture_key] = {
                    "entity_input": entity_label,
                    "entity_canonical": last_result.entity,
                    "white_label": white_label,
                    "doc_type": doc_type,
                    "pdf_sha256": last_result.pdf_sha256,
                    "pdf_bytes": last_result.pdf_bytes,
                    "warning_count": last_result.warning_count,
                    "warnings": last_result.warnings,
                    "parent_brand_leaks": last_leaks,
                    "deterministic": deterministic,
                    "runs": len(digests),
                }
                synthetic_count += 1

        # Compile all 11 standalone templates and 16 example fixtures across all 5 ENTITY_MATRIX
        # brands concurrently via ThreadPoolExecutor while preserving deterministic manifest order.
        max_workers = max(1, min(8, os.cpu_count() or 4))
        standalone_tasks: list[tuple[str, str, str, bool]] = [
            (
                f"template::{str(tpl['name'])}::{entity_label}::default",
                str(tpl["name"]),
                entity_label,
                white_label,
            )
            for tpl in standalone_templates
            for entity_label, white_label in ENTITY_MATRIX
        ]
        example_tasks: list[tuple[str, str, Path, str, bool]] = [
            (
                f"example::{tpl_name}::{example_path.name}::{entity_label}",
                tpl_name,
                example_path,
                entity_label,
                white_label,
            )
            for tpl_name, example_path in example_fixtures
            for entity_label, white_label in ENTITY_MATRIX
        ]

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            standalone_futures = [
                (
                    fixture_key,
                    pool.submit(
                        _compile_dynamic_parity_entry,
                        tmp_path=tmp_path,
                        fixture_key=fixture_key,
                        template_name=tpl_name,
                        entity_label=entity_label,
                        white_label=white_label,
                        payload_file=None,
                        repeat=repeat,
                        strict_warnings=strict_warnings,
                        creation_timestamp=creation_timestamp,
                        typst_version=typst_version,
                    ),
                )
                for fixture_key, tpl_name, entity_label, white_label in standalone_tasks
            ]
            example_futures = [
                (
                    fixture_key,
                    pool.submit(
                        _compile_dynamic_parity_entry,
                        tmp_path=tmp_path,
                        fixture_key=fixture_key,
                        template_name=tpl_name,
                        entity_label=entity_label,
                        white_label=white_label,
                        payload_file=example_path,
                        repeat=repeat,
                        strict_warnings=strict_warnings,
                        creation_timestamp=creation_timestamp,
                        typst_version=typst_version,
                    ),
                )
                for fixture_key, tpl_name, example_path, entity_label, white_label in example_tasks
            ]

            for fixture_key, fut in standalone_futures:
                entry, deterministic = fut.result()
                if not deterministic:
                    nondeterministic.append(fixture_key)
                fixtures[fixture_key] = entry
                standalone_count += 1

            for fixture_key, fut in example_futures:
                entry, deterministic = fut.result()
                if not deterministic:
                    nondeterministic.append(fixture_key)
                fixtures[fixture_key] = entry
                example_count += 1

        # Compile white-label studio font smoke fixtures under strict warning enforcement
        for idx, (disp_font, body_font, mono_font, cap_font) in enumerate(
            build_whitelabel_font_matrix()
        ):
            wl_brand, typ_source = build_whitelabel_font_smoke_fixture(
                disp_font,
                body_font,
                mono_font,
                cap_font,
            )
            fixture_key = (
                f"whitelabel_font::{idx}::{disp_font}::{body_font}::{mono_font}::{cap_font}"
            )
            safe_key = doc_helpers.safe_slug(f"wl_font_{idx}_{disp_font}_{body_font}_{mono_font}")
            body_without_import = "\n".join(
                line for line in typ_source.splitlines() if not line.startswith("#import ")
            )
            brand_args_text = " ".join(
                branding.typst_brand_args(
                    "FieldIT-WhiteLabel",
                    white_label=True,
                    brand_config=wl_brand,
                )
            )
            leaks = sorted(
                set(
                    _PARENT_BRAND_LEAK_RE.findall(body_without_import)
                    + _PARENT_BRAND_LEAK_RE.findall(brand_args_text)
                )
            )
            if leaks:
                raise typst_runner.TypstCompileError(
                    f"Parent brand leak(s) detected in white-label font smoke fixture {fixture_key}: {leaks}",
                    exit_code=1,
                    stderr=f"Parent brand leaks: {leaks}",
                    typst_version=typst_version,
                )

            typ_file = tmp_path / f"{safe_key}.typ"
            typ_file.write_text(typ_source, encoding="utf-8")

            digests = []
            last_wl_result: typst_runner.TypstCompileResult | None = None
            for run_idx in range(max(1, repeat)):
                pdf_file = tmp_path / f"{safe_key}_run{run_idx}.pdf"
                log_file = tmp_path / f"{safe_key}_run{run_idx}_build_log.json"
                res = typst_runner.compile_typst(
                    str(typ_file),
                    str(pdf_file),
                    "FieldIT-WhiteLabel",
                    white_label=True,
                    brand_config=wl_brand,
                    build_log_path=str(log_file),
                    strict_warnings=True,
                    creation_timestamp=creation_timestamp,
                )
                pdf_leaks = scan_whitelabel_leaks(pdf_file)
                if pdf_leaks:
                    raise typst_runner.TypstCompileError(
                        f"Parent brand leak(s) detected in white-label font smoke PDF {fixture_key}: {pdf_leaks}",
                        exit_code=1,
                        stderr=f"Parent brand leaks: {pdf_leaks}",
                        typst_version=typst_version,
                    )
                digests.append(res.pdf_sha256)
                last_wl_result = res

            assert last_wl_result is not None
            deterministic = len(set(digests)) == 1
            if not deterministic:
                nondeterministic.append(fixture_key)
            whitelabel_font_fixtures[fixture_key] = {
                "entity_canonical": last_wl_result.entity,
                "white_label": True,
                "fonts": {
                    "display": disp_font,
                    "body": body_font,
                    "mono": mono_font,
                    "caption": cap_font,
                },
                "pdf_sha256": last_wl_result.pdf_sha256,
                "pdf_bytes": last_wl_result.pdf_bytes,
                "warning_count": last_wl_result.warning_count,
                "warnings": last_wl_result.warnings,
                "parent_brand_leaks": leaks,
                "deterministic": deterministic,
                "runs": len(digests),
            }

    whitelabel_leak_count = sum(
        len(v.get("parent_brand_leaks") or [])
        for v in (*fixtures.values(), *whitelabel_font_fixtures.values())
    )

    return {
        "schema_version": 1,
        "required_typst_version": typst_runner.REQUIRED_TYPST_VERSION,
        "typst_version": typst_version,
        "creation_timestamp": creation_timestamp,
        "platform": platform.platform(),
        "synthetic_fixture_count": synthetic_count,
        "standalone_template_count": standalone_count,
        "example_fixture_count": example_count,
        "fixture_count": len(fixtures),
        "deterministic_count": sum(1 for v in fixtures.values() if v["deterministic"]),
        "whitelabel_font_fixture_count": len(whitelabel_font_fixtures),
        "whitelabel_font_deterministic_count": sum(
            1 for v in whitelabel_font_fixtures.values() if v["deterministic"]
        ),
        "whitelabel_leak_count": whitelabel_leak_count,
        "nondeterministic": nondeterministic,
        "fixtures": fixtures,
        "whitelabel_font_fixtures": whitelabel_font_fixtures,
    }


def compare_with_baseline(
    current: dict[str, Any],
    baseline: dict[str, Any],
) -> list[dict[str, Any]]:
    """Compare current fixture SHA-256 digests against a baseline manifest."""
    mismatches: list[dict[str, Any]] = []
    cur_fixtures = current.get("fixtures") or {}
    base_fixtures = baseline.get("fixtures") or {}

    all_keys = sorted(set(cur_fixtures.keys()) | set(base_fixtures.keys()))
    for key in all_keys:
        if key not in base_fixtures:
            mismatches.append({"fixture": key, "reason": "missing_in_baseline", "actual": cur_fixtures[key].get("pdf_sha256")})
            continue
        if key not in cur_fixtures:
            mismatches.append({"fixture": key, "reason": "missing_in_current", "expected": base_fixtures[key].get("pdf_sha256")})
            continue
        expected_sha = base_fixtures[key].get("pdf_sha256")
        actual_sha = cur_fixtures[key].get("pdf_sha256")
        if expected_sha != actual_sha:
            mismatches.append(
                {
                    "fixture": key,
                    "reason": "sha256_drift",
                    "expected": expected_sha,
                    "actual": actual_sha,
                }
            )
    return mismatches


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify Typst 0.15.1 deterministic PDF SHA-256 parity across all FlightDeck brand entities."
    )
    parser.add_argument(
        "--baseline",
        type=str,
        default="",
        help="Path to a baseline JSON manifest to compare SHA-256 digests against.",
    )
    parser.add_argument(
        "--write-baseline",
        type=str,
        default="",
        help="Write the generated JSON manifest to this path.",
    )
    parser.add_argument(
        "--output",
        type=str,
        default="",
        help="Optional path to also save the current run's JSON manifest.",
    )
    parser.add_argument(
        "--repeat",
        type=int,
        default=2,
        help="Number of repeated compiles per fixture to verify determinism (default: 2).",
    )
    parser.add_argument(
        "--strict-warnings",
        action="store_true",
        help="Fail if Typst emits any warnings.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        manifest = run_fixture_matrix(
            repeat=args.repeat,
            strict_warnings=args.strict_warnings,
        )
    except typst_runner.TypstError as exc:
        err_report = {
            "status": "ERROR",
            **exc.to_error_payload(),
        }
        print(json.dumps(err_report, indent=2), file=sys.stderr)
        return exc.exit_code or 1

    if args.write_baseline:
        out_path = Path(args.write_baseline)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    exit_code = 0
    if manifest["nondeterministic"]:
        manifest["status"] = "FAIL_NONDETERMINISTIC"
        exit_code = 1

    if args.baseline:
        baseline_path = Path(args.baseline)
        if not baseline_path.is_file():
            manifest["status"] = "FAIL_MISSING_BASELINE"
            manifest["baseline_error"] = f"Baseline file not found: {baseline_path}"
            print(json.dumps(manifest, indent=2))
            return 1
        baseline_data = json.loads(baseline_path.read_text(encoding="utf-8"))
        mismatches = compare_with_baseline(manifest, baseline_data)
        manifest["baseline_checked"] = str(baseline_path)
        manifest["baseline_mismatches"] = mismatches
        if mismatches:
            manifest["status"] = "FAIL_SHA256_DRIFT"
            exit_code = 1
        elif exit_code == 0:
            manifest["status"] = "PASS"
    elif exit_code == 0:
        manifest["status"] = "PASS"

    print(json.dumps(manifest, indent=2))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
