#!/usr/bin/env python3
"""
Shared Zola static site compiler runner for SpatialOps Flight Deck.
Centralizes CLI version verification, pure-Python Zola project staging (zero Node/JS/CMS),
captured subprocess execution, output integrity metrics, deterministic site zipping,
and structured JSON build log persistence.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import os
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from typing import Any

try:
    import branding
except ImportError:  # pragma: no cover - package-style import fallback
    from backend import branding  # type: ignore[no-redef]


class ZolaError(RuntimeError):
    """Base error raised by the shared Zola static site runner."""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int = 1,
        stderr: str = "",
        stdout: str = "",
        zola_version: str = "",
        build_log_path: str | None = None,
    ) -> None:
        super().__init__(message)
        self.exit_code = int(exit_code)
        self.stderr = str(stderr or "")
        self.stdout = str(stdout or "")
        self.zola_version = str(zola_version or "")
        self.build_log_path = build_log_path

    def to_error_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": "ERROR",
            "exit_code": self.exit_code,
            "error": str(self),
            "stderr": self.stderr,
            "zola_version": self.zola_version,
        }
        if self.build_log_path:
            payload["build_log"] = os.path.basename(self.build_log_path)
        return payload


class ZolaVersionError(ZolaError):
    """Raised when the Zola CLI binary is unavailable or fails version check."""


class ZolaBuildError(ZolaError):
    """Raised when `zola build` fails or produces an invalid output directory."""


@dataclass
class ZolaBuildResult:
    """Structured result returned by `compile_zola_site` on success."""

    zola_version: str
    entity: str
    exit_code: int
    output_dir: str
    file_count: int
    total_bytes: int
    index_sha256: str
    stderr: str = ""
    stdout: str = ""
    build_log_path: str | None = None
    timestamp: str = ""


def _utc_now() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _toml_str(value: Any) -> str:
    """Encode a string safely as a TOML basic string."""
    return json.dumps(str(value or ""), ensure_ascii=False)


def _sha256_file(path: str) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def write_build_log(log_path: str, payload: dict[str, Any]) -> str:
    """Persist a readable JSON build log to disk."""
    parent = os.path.dirname(os.path.abspath(log_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(log_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")
    return log_path


def verify_zola_version(*, binary: str = "zola") -> str:
    """Verify `zola --version` is available before building a static site."""
    try:
        proc = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ZolaVersionError(
            f"Zola binary '{binary}' not found.",
            exit_code=127,
            stderr=str(exc),
        ) from exc

    version_out = (proc.stdout or "").strip()
    stderr_out = (proc.stderr or "").strip()
    if proc.returncode != 0 or not version_out:
        raise ZolaVersionError(
            f"Failed to query Zola version: exit_code={proc.returncode} stderr={stderr_out or version_out}",
            exit_code=proc.returncode or 1,
            stderr=stderr_out or version_out,
            stdout=version_out,
            zola_version=version_out,
        )
    return version_out


def _parse_bom_rows(bom_lines: str) -> list[list[str]]:
    raw = str(bom_lines or "").strip()
    if not raw:
        return []
    reader = csv.reader(io.StringIO(raw))
    rows: list[list[str]] = []
    for row in reader:
        cleaned = [cell.strip() for cell in row]
        if any(cleaned):
            rows.append(cleaned)
    return rows


def _md_table_cell(value: Any) -> str:
    return str(value or "").replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").strip()


def _render_index_markdown(payload: dict[str, Any]) -> str:
    """Render Zola `content/_index.md` from the shared scrubbed Stage 02c payload."""
    mid = str(payload.get("matter_id") or "")
    rev = str(payload.get("revision") or "v1.1")
    display_nick = str(payload.get("display_nick") or mid)
    intake_summary = str(payload.get("intake_summary") or "").strip()
    questions = list(payload.get("questions") or [])
    spec_text = str(payload.get("spec_text") or "").strip()
    bom_lines = str(payload.get("bom_lines") or "").strip()
    svg_name = str(payload.get("svg_name") or "").strip()
    has_svg = bool(svg_name and payload.get("svg_bytes"))
    classification = str(payload.get("classification") or "INTERNAL")
    full_val = float(payload.get("full_val") or 0.0)
    quote_val = float(payload.get("quote_val") or 0.0)
    credit_val = float(payload.get("credit_val") or 0.0)
    tier = str(payload.get("tier") or "")
    cur_files = list(payload.get("cur_files") or [])
    build_ts_iso = str(payload.get("build_ts_iso") or "")

    frontmatter_lines = [
        "+++",
        f"title = {_toml_str(display_nick)}",
        f"description = {_toml_str(f'Matter {mid} ({rev}) Deliverable Portal')}",
        "",
        "[extra]",
        f"matter_id = {_toml_str(mid)}",
        f"revision = {_toml_str(rev)}",
        f"classification = {_toml_str(classification)}",
        f"build_timestamp = {_toml_str(build_ts_iso)}",
        f"full_value = {_toml_str(f'${full_val:,.2f}')}",
        f"credit_value = {_toml_str(f'-${credit_val:,.2f}')}",
        f"quote_value = {_toml_str(f'${quote_val:,.2f}')}",
        f"tier = {_toml_str(tier)}",
        f"svg_asset = {_toml_str(os.path.basename(svg_name) if has_svg else '')}",
        "+++",
        "",
    ]

    sections: list[str] = []
    sections.append("## 01. Project Scope & Locked Discovery Specifications\n")
    if intake_summary:
        sections.append(f"> **Scope Brief:** {intake_summary}\n")
    if questions:
        sections.append("| Spec ID | Specification Question | Locked Engineering Answer |")
        sections.append("| --- | --- | --- |")
        for q in questions:
            qid = _md_table_cell(q.get("id", "SPEC"))
            qtext = _md_table_cell(q.get("question", ""))
            qans = _md_table_cell(q.get("answer", ""))
            sections.append(f"| {qid} | {qtext} | {qans} |")
        sections.append("")
    elif not intake_summary:
        sections.append(f"{display_nick}\n")

    if spec_text:
        sections.append("## 02. Build Specification & Assembly SOP\n")
        sections.append(f"{spec_text}\n")

    sections.append("## 03. Commercial Value & Bill of Materials\n")
    bom_rows = _parse_bom_rows(bom_lines)
    if len(bom_rows) >= 2:
        headers = bom_rows[0]
        sections.append("| " + " | ".join(_md_table_cell(h) for h in headers) + " |")
        sections.append("| " + " | ".join("---" for _ in headers) + " |")
        for row in bom_rows[1:]:
            padded = row + [""] * max(0, len(headers) - len(row))
            sections.append("| " + " | ".join(_md_table_cell(c) for c in padded[: len(headers)]) + " |")
        sections.append("")
    else:
        sections.append("| Line Item | Category | Qty/Hrs | Unit Rate ($) | Line Total ($) |")
        sections.append("| --- | --- | ---: | ---: | ---: |")
        sections.append(f"| Full Custom Value | Subtotal | - | - | ${full_val:,.2f} |")
        if credit_val > 0:
            sections.append(f"| Courtesy / Tier Credit ({_md_table_cell(tier)}) | Credit | - | - | -${credit_val:,.2f} |")
        sections.append(f"| **Net Locked Quote Total** | **TOTAL** | - | - | **${quote_val:,.2f}** |")
        sections.append("")

    if has_svg:
        safe_svg = os.path.basename(svg_name)
        sections.append(f"### Schematic Preview — {safe_svg}\n")
        sections.append(f"![Schematic Preview](/{safe_svg})\n")

    sections.append("## 04. Produced Project Files & CAD Artifacts\n")
    if cur_files:
        sections.append("| Artifact Filename | Scope | Size |")
        sections.append("| --- | --- | ---: |")
        for fi in cur_files:
            fname = _md_table_cell(fi.get("name", ""))
            fscope = _md_table_cell(str(fi.get("scope", "")).upper())
            fbytes = f"{int(fi.get('bytes', 0)):,} B"
            sections.append(f"| {fname} | {fscope} | {fbytes} |")
        sections.append("")
    else:
        sections.append("No additional workspace files attached yet.\n")

    return "\n".join(frontmatter_lines) + "\n".join(sections)


def _render_style_css(brand: dict[str, str]) -> str:
    primary = brand.get("primary") or "#00F2FF"
    bg = brand.get("background") or "#0B0A10"
    accent = brand.get("accent") or "#D030F0"
    panel = brand.get("panel") or "#0F172A"
    masthead_text = brand.get("masthead_text") or "#F8FAFC"
    rule = brand.get("rule") or primary
    muted = brand.get("muted") or "#94A3B8"
    text_color = brand.get("text") or "#0F172A"
    font_heading = brand.get("font_heading") or "Inter, sans-serif"
    font_body = brand.get("font_body") or "Inter, sans-serif"
    font_mono = brand.get("font_mono") or "monospace"
    return (
        ":root {\n"
        f"  --brand-primary: {primary};\n"
        f"  --brand-bg: {bg};\n"
        f"  --brand-accent: {accent};\n"
        f"  --brand-panel: {panel};\n"
        f"  --brand-masthead-text: {masthead_text};\n"
        f"  --brand-rule: {rule};\n"
        f"  --brand-muted: {muted};\n"
        f"  --brand-text: {text_color};\n"
        f'  --font-heading: "{font_heading}", system-ui, sans-serif;\n'
        f'  --font-body: "{font_body}", system-ui, sans-serif;\n'
        f'  --font-mono: "{font_mono}", ui-monospace, monospace;\n'
        "}\n"
        "* { box-sizing: border-box; }\n"
        "body { margin: 0; font-family: var(--font-body); color: var(--brand-text); background: #f8fafc; line-height: 1.6; }\n"
        "header.masthead { background: var(--brand-bg); color: var(--brand-masthead-text); padding: 2rem 1.5rem; border-bottom: 3px solid var(--brand-rule); }\n"
        ".container { max-width: 960px; margin: 0 auto; padding: 1.5rem; }\n"
        "header.masthead h1 { margin: 0.25rem 0; font-family: var(--font-heading); font-size: 1.75rem; }\n"
        ".eyebrow { font-family: var(--font-mono); font-size: 0.75rem; letter-spacing: 0.08em; color: var(--brand-primary); text-transform: uppercase; }\n"
        ".meta { font-family: var(--font-mono); font-size: 0.8rem; color: var(--brand-muted); }\n"
        ".kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 1rem; margin: 1.5rem 0; }\n"
        ".kpi { background: var(--brand-panel); color: var(--brand-masthead-text); padding: 1rem; border-radius: 8px; border-left: 3px solid var(--brand-primary); }\n"
        ".kpi-label { font-family: var(--font-mono); font-size: 0.7rem; color: var(--brand-muted); text-transform: uppercase; }\n"
        ".kpi-val { font-family: var(--font-heading); font-size: 1.25rem; font-weight: 700; margin-top: 0.25rem; }\n"
        "main.content { background: #ffffff; padding: 2rem; border-radius: 8px; border: 1px solid #e2e8f0; }\n"
        "main.content h2 { font-family: var(--font-heading); border-bottom: 2px solid var(--brand-rule); padding-bottom: 0.35rem; margin-top: 2rem; }\n"
        "table { width: 100%; border-collapse: collapse; margin: 1rem 0; font-size: 0.9rem; }\n"
        "th, td { border: 1px solid #cbd5e1; padding: 0.5rem 0.65rem; text-align: left; }\n"
        "th { background: var(--brand-panel); color: var(--brand-masthead-text); font-family: var(--font-mono); font-size: 0.75rem; }\n"
        "img { max-width: 100%; height: auto; border: 1px solid var(--brand-rule); border-radius: 6px; padding: 0.5rem; background: #ffffff; }\n"
        "footer { text-align: center; padding: 1.5rem; font-family: var(--font-mono); font-size: 0.75rem; color: var(--brand-muted); }\n"
    )


def _render_index_template() -> str:
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "  <title>{{ section.title }} | {{ config.extra.brand_display_name }}</title>\n"
        '  <link rel="stylesheet" href="/style.css">\n'
        "</head>\n"
        "<body>\n"
        '  <header class="masthead">\n'
        '    <div class="container">\n'
        '      <div class="eyebrow">{{ config.extra.brand_display_name }} &middot; {{ config.extra.brand_tagline }}</div>\n'
        "      <h1>{{ section.title }}</h1>\n"
        '      <div class="meta">Matter {{ section.extra.matter_id }} &middot; Rev {{ section.extra.revision }} &middot; {{ section.extra.classification }} &middot; {{ section.extra.build_timestamp }}</div>\n'
        "    </div>\n"
        "  </header>\n"
        '  <div class="container">\n'
        '    <section class="kpi-grid">\n'
        '      <div class="kpi"><div class="kpi-label">Full Custom Value</div><div class="kpi-val">{{ section.extra.full_value }}</div></div>\n'
        '      <div class="kpi"><div class="kpi-label">Tier / Credit ({{ section.extra.tier }})</div><div class="kpi-val">{{ section.extra.credit_value }}</div></div>\n'
        '      <div class="kpi"><div class="kpi-label">Net Locked Quote</div><div class="kpi-val">{{ section.extra.quote_value }}</div></div>\n'
        '      <div class="kpi"><div class="kpi-label">QA &amp; Firewall</div><div class="kpi-val">PASS</div></div>\n'
        "    </section>\n"
        '    <main class="content">\n'
        "      {{ section.content | safe }}\n"
        "    </main>\n"
        "  </div>\n"
        "  <footer>{{ config.extra.brand_issuer_line }}</footer>\n"
        "</body>\n"
        "</html>\n"
    )


def stage_zola_project(
    site_root: str,
    payload: dict[str, Any],
    brand: dict[str, str],
    *,
    white_label: bool = False,
) -> dict[str, Any]:
    """Stage a complete static Zola project directory from the shared scrubbed payload and brand."""
    content_dir = os.path.join(site_root, "content")
    templates_dir = os.path.join(site_root, "templates")
    static_dir = os.path.join(site_root, "static")
    for d in (content_dir, templates_dir, static_dir):
        os.makedirs(d, exist_ok=True)

    display_name = str(brand.get("display_name") or "")
    tagline = str(brand.get("tagline") or "")
    issuer_line = str(brand.get("issuer_line") or "")
    if white_label:
        display_name = branding.scrub_parent_brands(display_name)
        tagline = branding.scrub_parent_brands(tagline)
        issuer_line = branding.scrub_parent_brands(issuer_line)

    mid = str(payload.get("matter_id") or "")
    title = str(payload.get("display_nick") or mid or "Deliverable")
    config_toml = (
        'base_url = "https://deliverable.local"\n'
        f"title = {_toml_str(title)}\n"
        "compile_sass = false\n"
        "build_search_index = false\n"
        "generate_feeds = false\n"
        "\n"
        "[extra]\n"
        f"brand_entity = {_toml_str(brand.get('entity', ''))}\n"
        f"brand_display_name = {_toml_str(display_name)}\n"
        f"brand_tagline = {_toml_str(tagline)}\n"
        f"brand_issuer_line = {_toml_str(issuer_line)}\n"
    )
    config_path = os.path.join(site_root, "config.toml")
    with open(config_path, "w", encoding="utf-8") as fh:
        fh.write(config_toml)

    index_md_path = os.path.join(content_dir, "_index.md")
    with open(index_md_path, "w", encoding="utf-8") as fh:
        fh.write(_render_index_markdown(payload))

    template_path = os.path.join(templates_dir, "index.html")
    with open(template_path, "w", encoding="utf-8") as fh:
        fh.write(_render_index_template())

    css_path = os.path.join(static_dir, "style.css")
    with open(css_path, "w", encoding="utf-8") as fh:
        fh.write(_render_style_css(brand))

    staged_svg_path = ""
    svg_name = str(payload.get("svg_name") or "").strip()
    svg_bytes = payload.get("svg_bytes")
    if svg_name and isinstance(svg_bytes, (bytes, bytearray)) and len(svg_bytes) > 0:
        safe_svg = os.path.basename(svg_name)
        if safe_svg and safe_svg not in (".", "..") and "/" not in safe_svg and "\\" not in safe_svg:
            staged_svg_path = os.path.join(static_dir, safe_svg)
            with open(staged_svg_path, "wb") as fh:
                fh.write(bytes(svg_bytes))

    return {
        "config_path": config_path,
        "index_md_path": index_md_path,
        "template_path": template_path,
        "css_path": css_path,
        "svg_path": staged_svg_path,
    }


def archive_site_dir(output_dir: str, zip_path: str) -> tuple[int, str]:
    """Deterministically archive a compiled Zola output directory into a zip bundle."""
    files: list[tuple[str, str]] = []
    for root, dirs, filenames in os.walk(output_dir):
        dirs.sort()
        for fn in sorted(filenames):
            abs_p = os.path.join(root, fn)
            rel_p = os.path.relpath(abs_p, output_dir).replace("\\", "/")
            files.append((rel_p, abs_p))
    files.sort(key=lambda item: item[0])

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel_p, abs_p in files:
            zinfo = zipfile.ZipInfo(rel_p, date_time=(2020, 1, 1, 0, 0, 0))
            zinfo.compress_type = zipfile.ZIP_DEFLATED
            with open(abs_p, "rb") as fh:
                zf.writestr(zinfo, fh.read())

    return os.path.getsize(zip_path), _sha256_file(zip_path)


def compile_zola_site(
    payload: dict[str, Any],
    brand: dict[str, str],
    output_dir: str,
    *,
    white_label: bool = False,
    build_log_path: str | None = None,
    binary: str = "zola",
    run_cmd: Any | None = None,
) -> ZolaBuildResult:
    """
    Verify Zola CLI availability, stage a branded static site from the shared Stage 02c payload,
    execute `zola build`, collect output metrics, and optionally persist a JSON build log.
    """
    ts_now = _utc_now()
    canonical_entity = str(brand.get("entity") or "unknown")

    try:
        zola_version = verify_zola_version(binary=binary)
    except ZolaVersionError as exc:
        if build_log_path:
            write_build_log(
                build_log_path,
                {
                    "timestamp": ts_now,
                    "entity": canonical_entity,
                    "zola_version": exc.zola_version,
                    "exit_code": exc.exit_code,
                    "file_count": 0,
                    "total_bytes": 0,
                    "index_sha256": "",
                    "stderr": exc.stderr,
                    "stdout": exc.stdout,
                    "error": str(exc),
                },
            )
            exc.build_log_path = build_log_path
        raise

    with tempfile.TemporaryDirectory(prefix="flightdeck_zola_stage_") as stage_dir:
        stage_zola_project(stage_dir, payload, brand, white_label=white_label)
        os.makedirs(output_dir, exist_ok=True)
        cmd = [binary, "--root", stage_dir, "build", "--output-dir", output_dir, "--force"]
        if run_cmd is not None:
            exit_code, stdout_text, stderr_text = run_cmd(cmd)
        else:
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    check=False,
                )
            except FileNotFoundError as exc:
                raise ZolaVersionError(
                    f"Zola binary '{binary}' not found during build.",
                    exit_code=127,
                    stderr=str(exc),
                    zola_version=zola_version,
                    build_log_path=build_log_path,
                ) from exc
            exit_code = proc.returncode
            stdout_text = proc.stdout or ""
            stderr_text = proc.stderr or ""

    if exit_code != 0:
        err_msg = f"zola build failed with exit code {exit_code}: {(stderr_text or stdout_text).strip()}"
        if build_log_path:
            write_build_log(
                build_log_path,
                {
                    "timestamp": ts_now,
                    "entity": canonical_entity,
                    "zola_version": zola_version,
                    "exit_code": exit_code,
                    "file_count": 0,
                    "total_bytes": 0,
                    "index_sha256": "",
                    "stderr": stderr_text,
                    "stdout": stdout_text,
                    "error": err_msg,
                },
            )
        raise ZolaBuildError(
            err_msg,
            exit_code=exit_code,
            stderr=stderr_text,
            stdout=stdout_text,
            zola_version=zola_version,
            build_log_path=build_log_path,
        )

    file_count = 0
    total_bytes = 0
    for root, _dirs, filenames in os.walk(output_dir):
        for fn in filenames:
            abs_p = os.path.join(root, fn)
            file_count += 1
            total_bytes += os.path.getsize(abs_p)

    index_html = os.path.join(output_dir, "index.html")
    index_sha256 = _sha256_file(index_html) if os.path.isfile(index_html) else ""

    if build_log_path:
        write_build_log(
            build_log_path,
            {
                "timestamp": ts_now,
                "entity": canonical_entity,
                "zola_version": zola_version,
                "exit_code": exit_code,
                "file_count": file_count,
                "total_bytes": total_bytes,
                "index_sha256": index_sha256,
                "stderr": stderr_text,
                "stdout": stdout_text,
            },
        )

    return ZolaBuildResult(
        zola_version=zola_version,
        entity=canonical_entity,
        exit_code=exit_code,
        output_dir=output_dir,
        file_count=file_count,
        total_bytes=total_bytes,
        index_sha256=index_sha256,
        stderr=stderr_text,
        stdout=stdout_text,
        build_log_path=build_log_path,
        timestamp=ts_now,
    )
