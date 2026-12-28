#!/usr/bin/env python3
"""
Shared Zola static-site compile runner for SpatialOps Flight Deck.
Combines:
- Stage 02c opt-in static site staging, compilation, and deterministic zip archiving
  (`compile_zola_site`, `archive_site_dir`), and
- Source-verified Zola 0.23.6 runner mirroring `backend/typst_runner.py` with `ZOLA_BIN`
  override, `ZOLA_ENABLED` gating, pinned version verification, `SOURCE_DATE_EPOCH`
  determinism, deterministic SHA-256 site manifests, zero-JS enforcement, white-label
  parent-brand scrubbing, and structured JSON build log persistence (`build_zola_site`,
  `check_zola_availability`, `render_zola_brand_css`, `validate_compiled_site`,
  `compute_site_manifest`).
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import html
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field
from typing import Any

try:
    import brand_publisher
    import branding
    import runner_utils
except ImportError:  # pragma: no cover - package-style import fallback
    from backend import brand_publisher  # type: ignore[no-redef]
    from backend import branding  # type: ignore[no-redef]
    from backend import runner_utils  # type: ignore[no-redef]

REQUIRED_ZOLA_VERSION = "0.23.6"
_SCRIPT_TAG_RE = re.compile(r"<\s*script\b|javascript\s*:", flags=re.IGNORECASE)
_EVENT_HANDLER_ATTR_RE = re.compile(
    r"<[a-zA-Z][^>]*?\s+on[a-z]{2,}\s*=",
    flags=re.IGNORECASE | re.DOTALL,
)
_DANGEROUS_EMBED_TAG_RE = re.compile(
    r"<\s*(?:iframe|object|embed)\b",
    flags=re.IGNORECASE,
)
_HEX_COLOR_RE = re.compile(r"^#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{4}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})$")
_MD_BLOCKQUOTE_PREFIX_RE = re.compile(r"^([ \t]*(?:>[ \t]*)+)(.*)$")
_TRUTHY_VALUES = {"1", "true", "yes", "on"}
_FALSY_VALUES = {"0", "false", "no", "off"}
_JS_EXTENSIONS = frozenset({".js", ".mjs", ".cjs"})
_HTML_EXTENSIONS = frozenset({".html", ".htm", ".svg"})
_TEXT_EXTENSIONS = frozenset(
    {".html", ".htm", ".css", ".xml", ".txt", ".json", ".svg", ".webmanifest"}
)
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(_SCRIPT_DIR))
DEFAULT_ZOLA_TEMPLATES_DIR = os.path.join(_PROJECT_ROOT, "templates", "zola")


class ZolaError(RuntimeError):
    """Base error raised by the shared Zola static-site runner."""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int = 1,
        stderr: str = "",
        stdout: str = "",
        zola_version: str = "",
        warnings: list[str] | None = None,
        build_log_path: str | None = None,
        error_code: str = "zola_error",
        status: str = "ERROR",
        binary: str = "",
    ) -> None:
        super().__init__(message)
        self.exit_code = int(exit_code)
        self.stderr = str(stderr or "")
        self.stdout = str(stdout or "")
        self.zola_version = str(zola_version or "")
        self.warnings: list[str] = list(warnings or [])
        self.warning_count = len(self.warnings)
        self.build_log_path = build_log_path
        self.error_code = str(error_code or "zola_error")
        self.status = str(status or "ERROR")
        self.binary = str(binary or "")

    def to_error_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": self.status,
            "error_code": self.error_code,
            "available": self.status != "UNAVAILABLE",
            "exit_code": self.exit_code,
            "error": str(self),
            "stderr": self.stderr,
            "zola_version": self.zola_version,
            "binary": self.binary,
            "warnings": self.warnings,
            "warning_count": self.warning_count,
        }
        if self.build_log_path:
            payload["build_log"] = os.path.basename(self.build_log_path)
        return payload


class ZolaVersionError(ZolaError):
    """Raised when the Zola CLI binary is unavailable, fails version check, or mismatches pinned version."""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int = 1,
        stderr: str = "",
        stdout: str = "",
        zola_version: str = "",
        binary: str = "",
        build_log_path: str | None = None,
        error_code: str = "zola_version_mismatch",
        status: str = "ERROR",
    ) -> None:
        super().__init__(
            message,
            exit_code=exit_code,
            stderr=stderr,
            stdout=stdout,
            zola_version=zola_version,
            warnings=[],
            build_log_path=build_log_path,
            error_code=error_code,
            status=status,
            binary=binary,
        )


class ZolaUnavailableError(ZolaVersionError):
    """Raised when Zola is disabled via ZOLA_ENABLED=false or ZOLA_BIN is absent."""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int = 127,
        stderr: str = "",
        stdout: str = "",
        binary: str = "",
        build_log_path: str | None = None,
    ) -> None:
        super().__init__(
            message,
            exit_code=exit_code,
            stderr=stderr,
            stdout=stdout,
            zola_version="",
            build_log_path=build_log_path,
            error_code="zola_unavailable",
            status="UNAVAILABLE",
            binary=binary,
        )

    def to_error_payload(self) -> dict[str, Any]:
        payload = super().to_error_payload()
        payload["available"] = False
        payload["hint"] = (
            "Rebuild image with --build-arg INSTALL_ZOLA=true or set ZOLA_BIN "
            "to a static musl zola binary."
        )
        return payload


class ZolaCompileError(ZolaError):
    """Raised when `zola build` fails, violates strict warnings, or fails output guards."""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int = 1,
        stderr: str = "",
        stdout: str = "",
        zola_version: str = "",
        warnings: list[str] | None = None,
        build_log_path: str | None = None,
        error_code: str = "zola_compile_error",
        binary: str = "",
    ) -> None:
        super().__init__(
            message,
            exit_code=exit_code,
            stderr=stderr,
            stdout=stdout,
            zola_version=zola_version,
            warnings=warnings,
            build_log_path=build_log_path,
            error_code=error_code,
            status="ERROR",
            binary=binary,
        )


class ZolaBuildError(ZolaCompileError):
    """Raised when `zola build` fails or produces an invalid output directory."""


@dataclass
class ZolaBuildResult:
    """Structured result returned by `compile_zola_site` / `build_zola_site` on success."""

    zola_version: str
    entity: str
    exit_code: int
    output_dir: str
    file_count: int
    total_bytes: int
    index_sha256: str = ""
    white_label: bool = False
    manifest_path: str = ""
    manifest_sha256: str = ""
    files: dict[str, dict[str, Any]] = field(default_factory=dict)
    source_date_epoch: int = 0
    warnings: list[str] = field(default_factory=list)
    warning_count: int = 0
    stderr: str = ""
    stdout: str = ""
    build_log_path: str | None = None
    timestamp: str = ""
    strict_warnings: bool = False


def is_zola_enabled(enabled: bool | None = None) -> bool:
    """Resolve whether Zola builds are enabled from explicit flag or ZOLA_ENABLED env var."""
    if enabled is not None:
        return bool(enabled)
    raw = os.environ.get("ZOLA_ENABLED", "true").strip().lower()
    if not raw:
        return True
    return raw not in _FALSY_VALUES


def resolve_zola_binary(binary: str | None = None) -> str:
    """Resolve Zola executable path from explicit argument, ZOLA_BIN env var, or PATH default."""
    if binary is not None and str(binary).strip():
        return str(binary).strip()
    env_bin = os.environ.get("ZOLA_BIN", "").strip()
    if env_bin:
        return env_bin
    return "zola"


def resolve_source_date_epoch(source_date_epoch: int | None = None) -> int:
    """Resolve deterministic SOURCE_DATE_EPOCH seconds (explicit arg -> env -> 0)."""
    if source_date_epoch is not None:
        return max(0, int(source_date_epoch))
    raw = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if raw and raw.isdigit():
        return int(raw)
    return 0


def is_strict_warnings_enabled(strict_warnings: bool | None = None) -> bool:
    """Resolve strict warning-as-error mode from explicit flag or ZOLA_STRICT_WARNINGS."""
    return runner_utils.is_strict_warnings_enabled("ZOLA_STRICT_WARNINGS", strict_warnings)


parse_zola_warnings = runner_utils.parse_compiler_warnings
sha256_file = runner_utils.sha256_file
_sha256_file = sha256_file
write_build_log = runner_utils.write_build_log


def verify_zola_version(
    expected_version: str | None = REQUIRED_ZOLA_VERSION,
    *,
    binary: str | None = None,
    enabled: bool | None = None,
) -> str:
    """Verify Zola is enabled, present, and (when specified) matches `expected_version`."""
    resolved_bin = resolve_zola_binary(binary)
    if not is_zola_enabled(enabled):
        raise ZolaUnavailableError(
            "Zola builds are disabled via ZOLA_ENABLED=false.",
            exit_code=127,
            stderr="ZOLA_ENABLED=false",
            binary=resolved_bin,
        )

    try:
        proc = subprocess.run(
            [resolved_bin, "--version"],
            capture_output=True,
            text=True,
            check=False,
        )
    except (FileNotFoundError, PermissionError) as exc:
        detail = f"; required version is {expected_version}" if expected_version else ""
        raise ZolaUnavailableError(
            f"Zola binary '{resolved_bin}' is unavailable{detail}.",
            exit_code=127,
            stderr=str(exc),
            binary=resolved_bin,
        ) from exc

    version_out = (proc.stdout or "").strip()
    stderr_out = (proc.stderr or "").strip()
    if proc.returncode != 0 or not version_out:
        req_hint = f" (required {expected_version})" if expected_version else ""
        raise ZolaVersionError(
            f"Failed to query Zola version{req_hint}: "
            f"exit_code={proc.returncode} stderr={stderr_out or version_out}",
            exit_code=proc.returncode or 1,
            stderr=stderr_out or version_out,
            stdout=version_out,
            zola_version=version_out,
            binary=resolved_bin,
        )

    if expected_version:
        match = runner_utils.VERSION_RE.search(version_out)
        detected = match.group(1) if match else ""
        if detected != expected_version:
            raise ZolaVersionError(
                f"Zola version mismatch: required {expected_version}, found '{version_out or 'unknown'}'.",
                exit_code=1,
                stderr=stderr_out
                or f"Zola version mismatch: required {expected_version}, found '{version_out or 'unknown'}'.",
                stdout=version_out,
                zola_version=version_out,
                binary=resolved_bin,
            )
    return version_out


def check_zola_availability(
    *,
    expected_version: str | None = REQUIRED_ZOLA_VERSION,
    binary: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any]:
    """Return a structured availability payload without raising (safe for diagnostics/Stage 02c)."""
    resolved_bin = resolve_zola_binary(binary)
    try:
        version_out = verify_zola_version(
            expected_version=expected_version,
            binary=resolved_bin,
            enabled=enabled,
        )
        return {
            "status": "OK",
            "available": True,
            "binary": resolved_bin,
            "zola_version": version_out,
            "required_version": expected_version or "",
        }
    except ZolaError as exc:
        return exc.to_error_payload()


def _toml_str(value: Any) -> str:
    """Encode a string safely as a TOML basic string."""
    return json.dumps(str(value or ""), ensure_ascii=False)


def _toml_quote(value: str) -> str:
    escaped = (
        str(value or "")
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "")
    )
    return f'"{escaped}"'


def render_zola_brand_css(
    brand: dict[str, str],
    *,
    white_label: bool = False,
    logo_url: str = "",
) -> str:
    """Render canonical --fd-brand-* CSS variables from brand.schema.json tokens."""
    slug = str(brand.get("tenant_slug") or brand["entity"])
    if white_label or brand["entity"] == "it_whitelabel":
        return brand_publisher.render_tenant_brand_css(slug, brand, logo_url=logo_url)

    heading_font = brand_publisher._css_font_token(brand["font_heading"], "sans-serif")
    body_font = brand_publisher._css_font_token(brand["font_body"], "sans-serif")
    mono_font = brand_publisher._css_font_token(brand["font_mono"], "monospace")
    caption_font = brand_publisher._css_font_token(brand["font_caption"], "sans-serif")
    esc_slug = brand_publisher._css_string_escape(slug)
    esc_name = brand_publisher._css_string_escape(brand["display_name"])
    logo_css = f'url("{brand_publisher._css_string_escape(logo_url)}")' if logo_url else "none"

    return (
        f"/* Pre-rendered brand variables for entity: {slug} */\n"
        ":root {\n"
        f"  --fd-bg-canvas: {brand['background']};\n"
        f"  --fd-bg-panel: {brand['panel']};\n"
        f"  --fd-accent-cyan: {brand['primary']};\n"
        f"  --fd-accent-magenta: {brand['accent']};\n"
        f"  --fd-accent-ice: {brand['rule']};\n"
        f"  --fd-text-primary: {brand['masthead_text']};\n"
        f"  --fd-text-muted: {brand['muted']};\n"
        f"  --fd-brand-primary: {brand['primary']};\n"
        f"  --fd-brand-bg: {brand['background']};\n"
        f"  --fd-brand-accent: {brand['accent']};\n"
        f"  --fd-brand-panel: {brand['panel']};\n"
        f"  --fd-brand-masthead-text: {brand['masthead_text']};\n"
        f"  --fd-brand-rule: {brand['rule']};\n"
        f"  --fd-brand-muted: {brand['muted']};\n"
        f"  --fd-brand-text: {brand['text']};\n"
        f"  --fd-font-heading: {heading_font};\n"
        f"  --fd-font-body: {body_font};\n"
        f"  --fd-font-mono: {mono_font};\n"
        f"  --fd-font-caption: {caption_font};\n"
        f'  --fd-tenant-slug: "{esc_slug}";\n'
        f'  --fd-tenant-name: "{esc_name}";\n'
        f"  --fd-tenant-logo-url: {logo_css};\n"
        "}\n\n"
        "body {\n"
        "  background-color: var(--fd-bg-canvas);\n"
        "  font-family: var(--fd-font-body);\n"
        "}\n\n"
        ".font-display,\n"
        ".fd-hero-title {\n"
        "  font-family: var(--fd-font-heading);\n"
        "}\n\n"
        ".font-mono {\n"
        "  font-family: var(--fd-font-mono);\n"
        "}\n"
    )


def _format_epoch_date(epoch: int) -> str:
    return dt.datetime.fromtimestamp(max(0, int(epoch)), tz=dt.UTC).strftime("%Y-%m-%d")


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
    escaped = html.escape(str(value or ""), quote=False)
    return escaped.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").strip()


def _escape_markdown_html(text: str) -> str:
    """Escape raw HTML angle brackets/ampersands while preserving Markdown blockquotes."""
    escaped_lines: list[str] = []
    for line in str(text or "").splitlines():
        match = _MD_BLOCKQUOTE_PREFIX_RE.match(line)
        if match:
            prefix, rest = match.group(1), match.group(2)
            escaped_lines.append(f"{prefix}{html.escape(rest, quote=False)}")
        else:
            escaped_lines.append(html.escape(line, quote=False))
    return "\n".join(escaped_lines)


def _safe_css_hex_color(value: Any, fallback: str) -> str:
    cleaned = str(value or "").strip()
    if _HEX_COLOR_RE.fullmatch(cleaned):
        return cleaned
    return fallback


def render_stage02c_markdown_body(payload: dict[str, Any]) -> str:
    """Render Stage 02c deliverable markdown sections (without frontmatter) for Zola index_body."""
    mid = str(payload.get("matter_id") or "")
    display_nick = str(payload.get("display_nick") or mid)
    intake_summary = str(payload.get("intake_summary") or "").strip()
    questions = list(payload.get("questions") or [])
    spec_text = str(payload.get("spec_text") or "").strip()
    bom_lines = str(payload.get("bom_lines") or "").strip()
    svg_name = str(payload.get("svg_name") or "").strip()
    has_svg = bool(svg_name and payload.get("svg_bytes"))
    full_val = float(payload.get("full_val") or 0.0)
    quote_val = float(payload.get("quote_val") or 0.0)
    credit_val = float(payload.get("credit_val") or 0.0)
    tier = str(payload.get("tier") or "")
    cur_files = list(payload.get("cur_files") or [])

    sections: list[str] = []
    sections.append("## 01. Project Scope & Locked Discovery Specifications\n")
    if intake_summary:
        safe_summary = (
            html.escape(intake_summary, quote=False)
            .replace("\r\n", "\n")
            .replace("\n", "\n> ")
        )
        sections.append(f"> **Scope Brief:** {safe_summary}\n")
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
        sections.append(f"{html.escape(display_nick, quote=False)}\n")

    if spec_text:
        sections.append("## 02. Build Specification & Assembly SOP\n")
        sections.append(f"{_escape_markdown_html(spec_text)}\n")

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
        sections.append(f"### Schematic Preview — {html.escape(safe_svg, quote=False)}\n")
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

    return "\n".join(sections)


def _render_index_markdown(payload: dict[str, Any]) -> str:
    """Render Zola `content/_index.md` from the shared scrubbed Stage 02c payload."""
    mid = str(payload.get("matter_id") or "")
    rev = str(payload.get("revision") or "v1.1")
    display_nick = str(payload.get("display_nick") or mid)
    svg_name = str(payload.get("svg_name") or "").strip()
    has_svg = bool(svg_name and payload.get("svg_bytes"))
    classification = str(payload.get("classification") or "INTERNAL")
    full_val = float(payload.get("full_val") or 0.0)
    quote_val = float(payload.get("quote_val") or 0.0)
    credit_val = float(payload.get("credit_val") or 0.0)
    tier = str(payload.get("tier") or "")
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
    return "\n".join(frontmatter_lines) + render_stage02c_markdown_body(payload)


def _render_style_css(brand: dict[str, str]) -> str:
    primary = _safe_css_hex_color(brand.get("primary"), "#00F2FF")
    bg = _safe_css_hex_color(brand.get("background"), "#0B0A10")
    accent = _safe_css_hex_color(brand.get("accent"), "#D030F0")
    panel = _safe_css_hex_color(brand.get("panel"), "#0F172A")
    masthead_text = _safe_css_hex_color(brand.get("masthead_text"), "#F8FAFC")
    rule = _safe_css_hex_color(brand.get("rule"), primary)
    muted = _safe_css_hex_color(brand.get("muted"), "#94A3B8")
    text_color = _safe_css_hex_color(brand.get("text"), "#0F172A")
    font_heading = brand_publisher._css_font_token(
        brand_publisher._css_string_escape(str(brand.get("font_heading") or "")),
        "system-ui, sans-serif",
    )
    font_body = brand_publisher._css_font_token(
        brand_publisher._css_string_escape(str(brand.get("font_body") or "")),
        "system-ui, sans-serif",
    )
    font_mono = brand_publisher._css_font_token(
        brand_publisher._css_string_escape(str(brand.get("font_mono") or "")),
        "ui-monospace, monospace",
    )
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
        f"  --font-heading: {font_heading};\n"
        f"  --font-body: {font_body};\n"
        f"  --font-mono: {font_mono};\n"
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


def stage_stage02c_zola_project(
    site_root: str,
    payload: dict[str, Any],
    brand: dict[str, str],
    *,
    white_label: bool = False,
) -> dict[str, Any]:
    """Stage a complete static Zola project directory from the shared scrubbed Stage 02c payload and brand."""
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


def stage_zola_project(
    stage_dir: str,
    entity_or_payload: str | dict[str, Any],
    brand: dict[str, str] | None = None,
    *,
    white_label: bool = False,
    templates_dir: str | None = None,
    site_title: str | None = None,
    site_description: str | None = None,
    index_body: str = "",
    base_url: str = "https://example.invalid",
    extra_pages: list[dict[str, str]] | None = None,
    extra_static_files: dict[str, bytes] | None = None,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    source_date_epoch: int = 0,
) -> dict[str, Any]:
    """
    Stage a deterministic, zero-JS Zola project directory.
    Supports both:
    - `(stage_dir, entity: str, *, ...)` using `templates/zola/` and canonical `branding.load_brand(...)`, and
    - `(site_root, payload: dict, brand: dict, *, white_label=False)` for Stage 02c payload rendering.
    """
    if isinstance(entity_or_payload, dict):
        if brand is None:
            raise ValueError("brand dict is required when staging a Stage 02c payload dict.")
        return stage_stage02c_zola_project(
            stage_dir,
            entity_or_payload,
            brand,
            white_label=white_label,
        )

    entity = str(entity_or_payload)
    loaded_brand = branding.load_brand(
        entity,
        white_label=white_label,
        tenant_id=tenant_id,
        tenant_slug=tenant_slug,
    )
    effective_white_label = (
        bool(white_label)
        or loaded_brand["entity"] == "it_whitelabel"
        or bool(tenant_slug)
    )
    if effective_white_label:
        branding.assert_no_parent_brand_marks(loaded_brand, source=f"zola:{loaded_brand['entity']}")

    src_templates = os.path.abspath(templates_dir or DEFAULT_ZOLA_TEMPLATES_DIR)
    os.makedirs(stage_dir, exist_ok=True)

    for subdir in ("templates", "static"):
        src_sub = os.path.join(src_templates, subdir)
        dst_sub = os.path.join(stage_dir, subdir)
        if os.path.isdir(src_sub):
            shutil.copytree(src_sub, dst_sub, dirs_exist_ok=True)
        else:
            os.makedirs(dst_sub, exist_ok=True)

    logo_url = ""
    logo_src = str(loaded_brand.get("logo_path") or "").strip()
    if logo_src and os.path.isfile(logo_src):
        ext = os.path.splitext(logo_src)[1].lower()
        logo_rel = f"brand/logo{ext}"
        logo_dst = os.path.join(stage_dir, "static", "brand", f"logo{ext}")
        os.makedirs(os.path.dirname(logo_dst), exist_ok=True)
        shutil.copy2(logo_src, logo_dst)
        logo_url = logo_rel

    brand_css = render_zola_brand_css(
        loaded_brand,
        white_label=effective_white_label,
        logo_url=f"/{logo_url}" if logo_url else "",
    )
    with open(os.path.join(stage_dir, "static", "brand.css"), "w", encoding="utf-8") as fh:
        fh.write(brand_css)

    if extra_static_files:
        static_root = os.path.join(stage_dir, "static")
        for raw_name, raw_bytes in sorted(extra_static_files.items()):
            safe_name = os.path.basename(str(raw_name or "").strip())
            if not safe_name or safe_name in (".", "..") or "/" in safe_name or "\\" in safe_name:
                continue
            if os.path.splitext(safe_name)[1].lower() in _JS_EXTENSIONS:
                raise ValueError(f"Forbidden JavaScript static asset: {safe_name}")
            if isinstance(raw_bytes, (bytes, bytearray)) and len(raw_bytes) > 0:
                with open(os.path.join(static_root, safe_name), "wb") as sfh:
                    sfh.write(bytes(raw_bytes))

    raw_title = (site_title or f"{loaded_brand['display_name']} Deliverable").strip()
    raw_desc = (site_description or loaded_brand.get("tagline") or "Static deliverable bundle").strip()
    raw_body = (
        index_body
        or f"Static deliverable package compiled for {loaded_brand['display_name']}."
    ).strip()
    if effective_white_label:
        raw_title = branding.scrub_parent_brands(raw_title) or "Operations Deliverable"
        raw_desc = branding.scrub_parent_brands(raw_desc) or "Static deliverable bundle"
        raw_body = branding.scrub_parent_brands(raw_body)

    config_lines = [
        f"base_url = {_toml_quote(base_url.rstrip('/'))}",
        f"title = {_toml_quote(raw_title)}",
        f"description = {_toml_quote(raw_desc)}",
        "compile_sass = false",
        "build_search_index = false",
        "minify_html = false",
        "generate_feeds = false",
        "",
        "[extra.brand]",
        f"entity = {_toml_quote(loaded_brand['entity'])}",
        f"display_name = {_toml_quote(loaded_brand['display_name'])}",
        f"tagline = {_toml_quote(loaded_brand['tagline'])}",
        f"issuer_line = {_toml_quote(loaded_brand['issuer_line'])}",
        f"logo_path = {_toml_quote(logo_url)}",
        f"logo_url = {_toml_quote(logo_url)}",
        f"primary = {_toml_quote(loaded_brand['primary'])}",
        f"background = {_toml_quote(loaded_brand['background'])}",
        f"accent = {_toml_quote(loaded_brand['accent'])}",
        f"panel = {_toml_quote(loaded_brand['panel'])}",
        f"masthead_text = {_toml_quote(loaded_brand['masthead_text'])}",
        f"rule = {_toml_quote(loaded_brand['rule'])}",
        f"muted = {_toml_quote(loaded_brand['muted'])}",
        f"text = {_toml_quote(loaded_brand['text'])}",
        f"font_heading = {_toml_quote(loaded_brand['font_heading'])}",
        f"font_body = {_toml_quote(loaded_brand['font_body'])}",
        f"font_mono = {_toml_quote(loaded_brand['font_mono'])}",
        f"font_caption = {_toml_quote(loaded_brand['font_caption'])}",
        f"white_label = {'true' if effective_white_label else 'false'}",
        "",
    ]
    with open(os.path.join(stage_dir, "config.toml"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(config_lines))

    content_dir = os.path.join(stage_dir, "content")
    os.makedirs(content_dir, exist_ok=True)
    safe_body = _escape_markdown_html(raw_body)
    index_md = (
        "+++\n"
        f"title = {_toml_quote(raw_title)}\n"
        f"description = {_toml_quote(raw_desc)}\n"
        'sort_by = "weight"\n'
        "+++\n\n"
        f"{safe_body}\n"
    )
    with open(os.path.join(content_dir, "_index.md"), "w", encoding="utf-8") as fh:
        fh.write(index_md)

    page_date = _format_epoch_date(source_date_epoch)
    for idx, page in enumerate(extra_pages or [], start=1):
        slug = re.sub(r"[^a-z0-9_-]+", "-", str(page.get("slug") or f"page-{idx}").lower()).strip("-")
        if not slug:
            slug = f"page-{idx}"
        p_title = str(page.get("title") or f"Section {idx}").strip()
        p_desc = str(page.get("description") or "").strip()
        p_body = str(page.get("body") or "").strip()
        if effective_white_label:
            p_title = branding.scrub_parent_brands(p_title) or f"Section {idx}"
            p_desc = branding.scrub_parent_brands(p_desc)
            p_body = branding.scrub_parent_brands(p_body)
        safe_p_body = _escape_markdown_html(p_body)
        page_md = (
            "+++\n"
            f"title = {_toml_quote(p_title)}\n"
            f"description = {_toml_quote(p_desc)}\n"
            f"date = {page_date}\n"
            f"weight = {idx}\n"
            "+++\n\n"
            f"{safe_p_body}\n"
        )
        with open(os.path.join(content_dir, f"{slug}.md"), "w", encoding="utf-8") as fh:
            fh.write(page_md)

    return {
        "brand": loaded_brand,
        "white_label": effective_white_label,
        "stage_dir": stage_dir,
    }


_TENANT_SUBDOMAIN_HOST_RE = re.compile(
    r"(https?://[a-z0-9](?:[a-z0-9-]{0,46}[a-z0-9])?)\.fieldit\.app(?=/|[\"'<\s]|$)",
    re.IGNORECASE,
)


def scrub_tenant_hosting_urls(text: str) -> str:
    """Neutralize only the managed `*.fieldit.app` hosting suffix in tenant URLs.

    Preserves the tenant subdomain slug so forbidden parent-brand slugs
    (e.g. `https://spatialops.fieldit.app/site`) and bare/prose `FieldIT`
    mentions are still caught by `branding.contains_parent_brand()`.
    """
    return _TENANT_SUBDOMAIN_HOST_RE.sub(r"\1.tenant.invalid", str(text or ""))


def validate_compiled_site(output_dir: str, *, white_label: bool = False) -> list[str]:
    """Validate compiled site output: enforce zero-JS and (in white-label mode) zero parent-brand marks."""
    violations: list[str] = []
    if not os.path.isdir(output_dir):
        return [f"Output directory does not exist: {output_dir}"]

    for root, dirs, files in os.walk(output_dir):
        dirs.sort()
        files.sort()
        for fname in files:
            abs_path = os.path.join(root, fname)
            rel_path = os.path.relpath(abs_path, output_dir).replace("\\", "/")
            ext = os.path.splitext(fname)[1].lower()
            if ext in _JS_EXTENSIONS:
                violations.append(f"Forbidden JavaScript asset detected: {rel_path}")
                continue
            if ext in _TEXT_EXTENSIONS:
                try:
                    content = open(abs_path, "r", encoding="utf-8", errors="replace").read()
                except OSError as exc:
                    violations.append(f"Unreadable output file {rel_path}: {exc}")
                    continue
                if _SCRIPT_TAG_RE.search(content):
                    violations.append(f"Forbidden <script> or javascript: reference in {rel_path}")
                if ext in _HTML_EXTENSIONS:
                    if _EVENT_HANDLER_ATTR_RE.search(content):
                        violations.append(
                            f"Forbidden inline event handler attribute detected in {rel_path}"
                        )
                    if _DANGEROUS_EMBED_TAG_RE.search(content):
                        violations.append(
                            f"Forbidden embedded tag (<iframe>/<object>/<embed>) detected in {rel_path}"
                        )
                if white_label and branding.contains_parent_brand(scrub_tenant_hosting_urls(content)):
                    violations.append(
                        f"Forbidden parent-brand mark detected in white-label output: {rel_path}"
                    )
    return violations


def compute_site_manifest(
    output_dir: str,
    *,
    source_date_epoch: int = 0,
    exclude_names: frozenset[str] = frozenset({"manifest.json"}),
) -> tuple[dict[str, Any], str]:
    """Compute a deterministic sorted SHA-256 manifest for all files in `output_dir`."""
    entries: dict[str, dict[str, Any]] = {}
    total_bytes = 0
    manifest_hasher = hashlib.sha256()

    all_rel_paths: list[str] = []
    for root, dirs, files in os.walk(output_dir):
        dirs.sort()
        files.sort()
        for fname in files:
            abs_path = os.path.join(root, fname)
            rel_path = os.path.relpath(abs_path, output_dir).replace("\\", "/")
            if rel_path in exclude_names:
                continue
            all_rel_paths.append(rel_path)

    for rel_path in sorted(all_rel_paths):
        abs_path = os.path.join(output_dir, rel_path)
        file_bytes = os.path.getsize(abs_path)
        file_sha = sha256_file(abs_path)
        entries[rel_path] = {
            "bytes": file_bytes,
            "sha256": file_sha,
        }
        total_bytes += file_bytes
        manifest_hasher.update(f"{rel_path}:{file_sha}:{file_bytes}\n".encode("utf-8"))

    manifest_sha256 = manifest_hasher.hexdigest()
    manifest: dict[str, Any] = {
        "source_date_epoch": int(source_date_epoch),
        "file_count": len(entries),
        "total_bytes": total_bytes,
        "manifest_sha256": manifest_sha256,
        "files": entries,
    }
    return manifest, manifest_sha256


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

    return os.path.getsize(zip_path), sha256_file(zip_path)


def compile_zola_site(
    payload: dict[str, Any],
    brand: dict[str, str],
    output_dir: str,
    *,
    white_label: bool = False,
    build_log_path: str | None = None,
    binary: str | None = None,
    expected_version: str | None = None,
    enabled: bool | None = None,
    run_cmd: Any | None = None,
) -> ZolaBuildResult:
    """
    Verify Zola CLI availability, stage a branded static site from the shared Stage 02c payload,
    execute `zola build`, collect output metrics, and optionally persist a JSON build log.
    """
    ts_now = runner_utils.utc_now()
    canonical_entity = str(brand.get("entity") or "unknown")
    resolved_bin = resolve_zola_binary(binary)

    try:
        zola_version = verify_zola_version(
            expected_version=expected_version,
            binary=resolved_bin,
            enabled=enabled,
        )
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
        stage_stage02c_zola_project(stage_dir, payload, brand, white_label=white_label)
        os.makedirs(output_dir, exist_ok=True)
        cmd = [resolved_bin, "--root", stage_dir, "build", "--output-dir", output_dir, "--force"]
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
                raise ZolaUnavailableError(
                    f"Zola binary '{resolved_bin}' not found during build.",
                    exit_code=127,
                    stderr=str(exc),
                    binary=resolved_bin,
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
            binary=resolved_bin,
        )

    effective_white_label = bool(white_label) or canonical_entity == "it_whitelabel"
    violations = validate_compiled_site(output_dir, white_label=effective_white_label)
    if violations:
        err_msg = "; ".join(violations)
        if build_log_path:
            write_build_log(
                build_log_path,
                {
                    "timestamp": ts_now,
                    "entity": canonical_entity,
                    "white_label": effective_white_label,
                    "status": "ERROR",
                    "error_code": "zola_security_violation",
                    "zola_version": zola_version,
                    "exit_code": 1,
                    "file_count": 0,
                    "total_bytes": 0,
                    "index_sha256": "",
                    "stderr": stderr_text or err_msg,
                    "stdout": stdout_text,
                    "error": err_msg,
                    "violations": violations,
                },
            )
        raise ZolaBuildError(
            f"Zola output failed security/isolation verification: {err_msg}",
            exit_code=1,
            stderr=stderr_text or err_msg,
            stdout=stdout_text,
            zola_version=zola_version,
            build_log_path=build_log_path,
            error_code="zola_security_violation",
            binary=resolved_bin,
        )

    file_count = 0
    total_bytes = 0
    for root, _dirs, filenames in os.walk(output_dir):
        for fn in filenames:
            abs_p = os.path.join(root, fn)
            file_count += 1
            total_bytes += os.path.getsize(abs_p)

    index_html = os.path.join(output_dir, "index.html")
    index_sha256 = sha256_file(index_html) if os.path.isfile(index_html) else ""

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
        white_label=bool(white_label),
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


def build_zola_site(
    output_dir: str,
    entity: str,
    *,
    white_label: bool = False,
    site_dir: str | None = None,
    templates_dir: str | None = None,
    site_title: str | None = None,
    site_description: str | None = None,
    index_body: str = "",
    base_url: str = "https://example.invalid",
    extra_pages: list[dict[str, str]] | None = None,
    extra_static_files: dict[str, bytes] | None = None,
    build_log_path: str | None = None,
    manifest_path: str | None = None,
    expected_version: str = REQUIRED_ZOLA_VERSION,
    strict_warnings: bool | None = None,
    source_date_epoch: int | None = None,
    binary: str | None = None,
    enabled: bool | None = None,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    run_cmd: Any | None = None,
) -> ZolaBuildResult:
    """
    Verify Zola availability and version, stage or compile a zero-JS Zola site into
    `output_dir` with SOURCE_DATE_EPOCH determinism, enforce zero-JS and white-label
    parent-brand guards, write a deterministic SHA-256 manifest, and persist a JSON build log.
    """
    ts_now = runner_utils.utc_now()
    canonical_entity = branding.resolve_entity_key(entity, white_label=white_label)
    effective_white_label = (
        bool(white_label)
        or canonical_entity == "it_whitelabel"
        or bool(tenant_slug)
    )
    strict = is_strict_warnings_enabled(strict_warnings)
    epoch = resolve_source_date_epoch(source_date_epoch)
    resolved_bin = resolve_zola_binary(binary)

    try:
        zola_version = verify_zola_version(
            expected_version,
            binary=resolved_bin,
            enabled=enabled,
        )
    except ZolaError as exc:
        if build_log_path:
            write_build_log(
                build_log_path,
                {
                    "timestamp": ts_now,
                    "entity": canonical_entity,
                    "white_label": effective_white_label,
                    "status": exc.status,
                    "error_code": exc.error_code,
                    "binary": resolved_bin,
                    "zola_version": exc.zola_version,
                    "exit_code": exc.exit_code,
                    "source_date_epoch": epoch,
                    "output_dir": os.path.abspath(output_dir),
                    "file_count": 0,
                    "total_bytes": 0,
                    "manifest_sha256": "",
                    "warning_count": 0,
                    "warnings": [],
                    "stderr": exc.stderr,
                    "stdout": exc.stdout,
                    "strict_warnings": strict,
                    "error": str(exc),
                },
            )
            exc.build_log_path = build_log_path
        raise

    abs_output_dir = os.path.abspath(output_dir)
    os.makedirs(abs_output_dir, exist_ok=True)

    temp_ctx: tempfile.TemporaryDirectory[str] | None = None
    try:
        if site_dir is not None:
            effective_site_dir = os.path.abspath(site_dir)
        else:
            temp_ctx = tempfile.TemporaryDirectory(prefix="flightdeck_zola_")
            effective_site_dir = temp_ctx.name
            stage_zola_project(
                effective_site_dir,
                entity,
                white_label=effective_white_label,
                templates_dir=templates_dir,
                site_title=site_title,
                site_description=site_description,
                index_body=index_body,
                base_url=base_url,
                extra_pages=extra_pages,
                extra_static_files=extra_static_files,
                tenant_id=tenant_id,
                tenant_slug=tenant_slug,
                source_date_epoch=epoch,
            )

        cmd = [
            resolved_bin,
            "--root",
            effective_site_dir,
            "build",
            "--output-dir",
            abs_output_dir,
            "--force",
        ]
        env = os.environ.copy()
        env["SOURCE_DATE_EPOCH"] = str(epoch)
        env["TZ"] = "UTC"

        if run_cmd is not None:
            rc, out_txt, err_txt = run_cmd(cmd, env)
            proc = subprocess.CompletedProcess(cmd, int(rc), out_txt or "", err_txt or "")
        else:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=False,
                env=env,
            )
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()

    stdout_text = proc.stdout or ""
    stderr_text = proc.stderr or ""
    warnings = parse_zola_warnings(stderr_text)
    warning_count = len(warnings)

    log_payload: dict[str, Any] = {
        "timestamp": ts_now,
        "entity": canonical_entity,
        "white_label": effective_white_label,
        "status": "OK" if proc.returncode == 0 else "ERROR",
        "binary": resolved_bin,
        "zola_version": zola_version,
        "exit_code": proc.returncode,
        "source_date_epoch": epoch,
        "output_dir": abs_output_dir,
        "file_count": 0,
        "total_bytes": 0,
        "manifest_sha256": "",
        "warning_count": warning_count,
        "warnings": warnings,
        "stderr": stderr_text,
        "stdout": stdout_text,
        "strict_warnings": strict,
        "command": cmd,
    }

    if proc.returncode != 0:
        if build_log_path:
            write_build_log(build_log_path, log_payload)
        raise ZolaCompileError(
            f"Zola build failed with exit code {proc.returncode}: {stderr_text.strip() or 'no stderr'}",
            exit_code=proc.returncode,
            stderr=stderr_text,
            stdout=stdout_text,
            zola_version=zola_version,
            warnings=warnings,
            build_log_path=build_log_path,
            binary=resolved_bin,
        )

    if strict and warning_count > 0:
        err_msg = f"Zola build emitted {warning_count} warning(s) with strict_warnings enabled."
        log_payload["status"] = "ERROR"
        log_payload["exit_code"] = 1
        log_payload["error"] = err_msg
        if build_log_path:
            write_build_log(build_log_path, log_payload)
        raise ZolaCompileError(
            err_msg,
            exit_code=1,
            stderr=stderr_text,
            stdout=stdout_text,
            zola_version=zola_version,
            warnings=warnings,
            build_log_path=build_log_path,
            binary=resolved_bin,
        )

    violations = validate_compiled_site(abs_output_dir, white_label=effective_white_label)
    if violations:
        err_msg = "; ".join(violations)
        log_payload["status"] = "ERROR"
        log_payload["error_code"] = "zola_security_violation"
        log_payload["exit_code"] = 1
        log_payload["error"] = err_msg
        log_payload["violations"] = violations
        if build_log_path:
            write_build_log(build_log_path, log_payload)
        raise ZolaCompileError(
            f"Zola output failed security/isolation verification: {err_msg}",
            exit_code=1,
            stderr=stderr_text or err_msg,
            stdout=stdout_text,
            zola_version=zola_version,
            warnings=warnings,
            build_log_path=build_log_path,
            error_code="zola_security_violation",
            binary=resolved_bin,
        )

    manifest, manifest_sha256 = compute_site_manifest(abs_output_dir, source_date_epoch=epoch)
    if manifest["file_count"] <= 0:
        err_msg = f"Zola build exited 0 but produced no output files in {abs_output_dir}"
        log_payload["status"] = "ERROR"
        log_payload["exit_code"] = 1
        log_payload["error"] = err_msg
        if build_log_path:
            write_build_log(build_log_path, log_payload)
        raise ZolaCompileError(
            err_msg,
            exit_code=1,
            stderr=stderr_text or err_msg,
            stdout=stdout_text,
            zola_version=zola_version,
            warnings=warnings,
            build_log_path=build_log_path,
            binary=resolved_bin,
        )

    resolved_manifest_path = os.path.abspath(
        manifest_path or os.path.join(abs_output_dir, "manifest.json")
    )
    write_build_log(resolved_manifest_path, manifest)

    index_html = os.path.join(abs_output_dir, "index.html")
    index_sha256 = sha256_file(index_html) if os.path.isfile(index_html) else ""

    log_payload["file_count"] = manifest["file_count"]
    log_payload["total_bytes"] = manifest["total_bytes"]
    log_payload["manifest_sha256"] = manifest_sha256
    log_payload["manifest_file"] = os.path.basename(resolved_manifest_path)

    if build_log_path:
        write_build_log(build_log_path, log_payload)

    return ZolaBuildResult(
        zola_version=zola_version,
        entity=canonical_entity,
        white_label=effective_white_label,
        exit_code=proc.returncode,
        output_dir=abs_output_dir,
        manifest_path=resolved_manifest_path,
        manifest_sha256=manifest_sha256,
        file_count=int(manifest["file_count"]),
        total_bytes=int(manifest["total_bytes"]),
        index_sha256=index_sha256,
        files=manifest["files"],
        source_date_epoch=epoch,
        warnings=warnings,
        warning_count=warning_count,
        stderr=stderr_text,
        stdout=stdout_text,
        build_log_path=build_log_path,
        timestamp=ts_now,
        strict_warnings=strict,
    )
