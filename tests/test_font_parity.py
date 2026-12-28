"""Canonical font manifest parity, preview sanitization, and strict Typst compile tests."""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path
from typing import Mapping, Sequence

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import branding
import font_manifest
import template_schemas
import typst_runner
import verify_typst_parity
from backend.whitelabel import engine as wl_engine

DOCKERFILE_PATH = REPO_ROOT / "Dockerfile"
CI_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "ci.yml"
BRANDS_DIR = REPO_ROOT / "backend" / "brands"

_REQUIRES_TYPST = pytest.mark.skipif(
    shutil.which("typst") is None,
    reason="typst binary not installed on PATH",
)

_DOCKER_ARG_RE = re.compile(r"^ARG\s+(FONT_[A-Z0-9_]+_SHA256)=([0-9a-f]{64})\s*$", re.MULTILINE)
_DOCKER_COMMIT_RE = re.compile(r"^ARG\s+GOOGLE_FONTS_COMMIT=([0-9a-f]{40})\s*$", re.MULTILINE)
_DOCKER_CURL_RE = re.compile(
    r'curl\s+-fsSL\s+--retry\s+5\s+--retry-delay\s+2\s+--retry-all-errors\s+'
    r'"https://raw\.githubusercontent\.com/google/fonts/\$\{GOOGLE_FONTS_COMMIT\}/([^"]+)"\s+'
    r'-o\s+/usr/share/fonts/truetype/flightdeck/([^\s\\]+)'
)
_DOCKER_SHA_CHECK_RE = re.compile(
    r'echo\s+"\$\{(FONT_[A-Z0-9_]+_SHA256)\}\s+/usr/share/fonts/truetype/flightdeck/([^\s"]+)"\s*\|\s*sha256sum\s+-c\s+-'
)

_CI_COMMIT_RE = re.compile(r'^\s*GOOGLE_FONTS_COMMIT:\s*"([0-9a-f]{40})"\s*$', re.MULTILINE)
_CI_ENV_SHA_RE = re.compile(r'^\s*(FONT_[A-Z0-9_]+_SHA256):\s*"([0-9a-f]{64})"\s*$', re.MULTILINE)
_CI_DOWNLOAD_RE = re.compile(
    r'download_font\s+"([^"]+)"\s+"([^"]+)"\s+"\$\{(FONT_[A-Z0-9_]+_SHA256)\}"'
)


def _parse_dockerfile_fonts(text: str) -> tuple[str, dict[str, str], dict[str, str], dict[str, str]]:
    commit_match = _DOCKER_COMMIT_RE.search(text)
    assert commit_match is not None, "GOOGLE_FONTS_COMMIT ARG missing from Dockerfile"
    arg_shas = {m.group(1): m.group(2) for m in _DOCKER_ARG_RE.finditer(text)}
    curls = {m.group(2): m.group(1) for m in _DOCKER_CURL_RE.finditer(text)}
    sha_checks = {m.group(2): m.group(1) for m in _DOCKER_SHA_CHECK_RE.finditer(text)}
    return commit_match.group(1), arg_shas, curls, sha_checks


def _parse_ci_fonts(text: str) -> tuple[str, dict[str, str], dict[str, tuple[str, str]]]:
    commit_match = _CI_COMMIT_RE.search(text)
    assert commit_match is not None, "GOOGLE_FONTS_COMMIT env var missing from ci.yml"
    env_shas = {m.group(1): m.group(2) for m in _CI_ENV_SHA_RE.finditer(text)}
    downloads = {
        m.group(2): (m.group(1), m.group(3)) for m in _CI_DOWNLOAD_RE.finditer(text)
    }
    return commit_match.group(1), env_shas, downloads


def validate_font_parity(
    *,
    allowed_fonts: Mapping[str, Sequence[str]],
    safe_font_names: frozenset[str],
    dockerfile_text: str,
    ci_text: str,
) -> list[str]:
    """Validate that ALLOWED_FONTS, _SAFE_FONT_NAMES, Dockerfile, and ci.yml stay synced with font_manifest."""
    errors: list[str] = []

    docker_commit, docker_shas, docker_curls, docker_checks = _parse_dockerfile_fonts(dockerfile_text)
    ci_commit, ci_shas, ci_downloads = _parse_ci_fonts(ci_text)

    if docker_commit != font_manifest.GOOGLE_FONTS_COMMIT:
        errors.append(
            f"Dockerfile GOOGLE_FONTS_COMMIT={docker_commit} != manifest {font_manifest.GOOGLE_FONTS_COMMIT}"
        )
    if ci_commit != font_manifest.GOOGLE_FONTS_COMMIT:
        errors.append(
            f"ci.yml GOOGLE_FONTS_COMMIT={ci_commit} != manifest {font_manifest.GOOGLE_FONTS_COMMIT}"
        )

    for role, families in allowed_fonts.items():
        for family in families:
            spec = font_manifest.get_family_spec(family)
            if spec is None:
                errors.append(f"ALLOWED_FONTS[{role!r}] family {family!r} is missing from font_manifest")
                continue
            if role not in spec.roles:
                errors.append(
                    f"ALLOWED_FONTS[{role!r}] family {family!r} does not declare role {role!r} in manifest"
                )
            if family not in safe_font_names:
                errors.append(
                    f"ALLOWED_FONTS[{role!r}] family {family!r} is missing from _SAFE_FONT_NAMES"
                )

    for spec in font_manifest.FONT_MANIFEST:
        if spec.family not in safe_font_names:
            errors.append(f"Manifest family {spec.family!r} missing from _SAFE_FONT_NAMES")

        # Verify every required style (upright/italic) is backed by either an Alpine package or a TTF file
        file_styles = {f.style for f in spec.files}
        for req_style in spec.required_styles:
            if req_style not in file_styles and not spec.alpine_package:
                errors.append(
                    f"Manifest family {spec.family!r} requires style {req_style!r} but has no matching file or alpine_package"
                )

        if spec.alpine_package and spec.alpine_package not in dockerfile_text:
            errors.append(
                f"Manifest alpine package {spec.alpine_package!r} for {spec.family!r} missing from Dockerfile"
            )

        for file_spec in spec.files:
            if file_spec.bundled_in_docker_download:
                if docker_shas.get(file_spec.env_var) != file_spec.sha256:
                    errors.append(
                        f"Dockerfile ARG {file_spec.env_var} mismatch for {file_spec.filename}"
                    )
                if docker_curls.get(file_spec.filename) != file_spec.google_fonts_path:
                    errors.append(
                        f"Dockerfile curl path mismatch for {file_spec.filename}"
                    )
                if docker_checks.get(file_spec.filename) != file_spec.env_var:
                    errors.append(
                        f"Dockerfile sha256sum check missing/mismatched for {file_spec.filename}"
                    )

            if file_spec.bundled_in_ci_download:
                if ci_shas.get(file_spec.env_var) != file_spec.sha256:
                    errors.append(
                        f"ci.yml env {file_spec.env_var} mismatch for {file_spec.filename}"
                    )
                dl_entry = ci_downloads.get(file_spec.filename)
                if dl_entry != (file_spec.google_fonts_path, file_spec.env_var):
                    errors.append(
                        f"ci.yml download_font mismatch for {file_spec.filename}: got {dl_entry!r}"
                    )

    return errors


def test_canonical_manifest_derives_allowed_and_safe_fonts() -> None:
    """ALLOWED_FONTS and _SAFE_FONT_NAMES both derive directly from backend/font_manifest.py."""
    assert wl_engine.ALLOWED_FONTS == font_manifest.STUDIO_ALLOWED_FONTS
    assert template_schemas._SAFE_FONT_NAMES == font_manifest.SAFE_FONT_NAMES

    # All four studio monospace families and upright Lora are present in both
    expected_monos = {
        "JetBrains Mono",
        "IBM Plex Mono",
        "Fira Code",
        "Roboto Mono",
        "Source Code Pro",
    }
    assert set(wl_engine.ALLOWED_FONTS["mono"]) == expected_monos
    assert expected_monos.issubset(template_schemas._SAFE_FONT_NAMES)
    assert "Lora" in wl_engine.ALLOWED_FONTS["display"]
    assert "Lora" in wl_engine.ALLOWED_FONTS["body"]
    assert "Lora" in template_schemas._SAFE_FONT_NAMES

    # Lora declares both upright (display/body) and italic (caption) faces
    lora_spec = font_manifest.get_family_spec("Lora")
    assert lora_spec is not None
    assert set(lora_spec.required_styles) == {"upright", "italic"}
    assert {f.style for f in lora_spec.files} == {"upright", "italic"}


def test_builtin_brand_configs_covered_by_manifest() -> None:
    """Every font referenced in backend/brands/*.json exists in the canonical manifest."""
    brand_files = sorted(BRANDS_DIR.glob("*.json"))
    checked = 0
    for path in brand_files:
        if path.name == "brand.schema.json":
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        for key in ("font_heading", "font_body", "font_mono", "font_caption"):
            family = data[key]
            spec = font_manifest.get_family_spec(family)
            assert spec is not None, f"{path.name}:{key}={family!r} missing from font_manifest"
            assert family in template_schemas._SAFE_FONT_NAMES
            if key == "font_caption" and family == "Lora":
                assert "italic" in spec.required_styles
        checked += 1
    assert checked >= 4


def test_dockerfile_and_ci_synchronized_with_manifest() -> None:
    """Dockerfile, .github/workflows/ci.yml, ALLOWED_FONTS, and _SAFE_FONT_NAMES match the manifest."""
    dockerfile_text = DOCKERFILE_PATH.read_text(encoding="utf-8")
    ci_text = CI_WORKFLOW_PATH.read_text(encoding="utf-8")

    errors = validate_font_parity(
        allowed_fonts=wl_engine.ALLOWED_FONTS,
        safe_font_names=template_schemas._SAFE_FONT_NAMES,
        dockerfile_text=dockerfile_text,
        ci_text=ci_text,
    )
    assert errors == [], "\n".join(errors)

    # Verify CI cache key invalidates automatically when backend/font_manifest.py changes
    assert "hashFiles('backend/font_manifest.py')" in ci_text
    # Verify CI curl keeps transient HTTP 503 retry flags
    assert "--retry 5 --retry-delay 2 --retry-all-errors" in ci_text


def test_parity_gate_fails_immediately_on_unbundled_font() -> None:
    """Adding an unbundled font to ALLOWED_FONTS without manifest/Docker/CI entries fails parity."""
    dockerfile_text = DOCKERFILE_PATH.read_text(encoding="utf-8")
    ci_text = CI_WORKFLOW_PATH.read_text(encoding="utf-8")

    tampered_allowed = {
        role: tuple(families) for role, families in wl_engine.ALLOWED_FONTS.items()
    }
    tampered_allowed["mono"] = (*tampered_allowed["mono"], "Unbundled Ghost Mono")

    errors = validate_font_parity(
        allowed_fonts=tampered_allowed,
        safe_font_names=template_schemas._SAFE_FONT_NAMES,
        dockerfile_text=dockerfile_text,
        ci_text=ci_text,
    )
    assert any("Unbundled Ghost Mono" in err for err in errors)


def test_preview_sanitization_preserves_all_studio_fonts_and_rejects_unknown() -> None:
    """_apply_draft_brand_preview preserves every allowed display, body, and mono font."""
    base_brand = branding.load_brand("FieldIT-WhiteLabel", white_label=True)

    for disp in wl_engine.ALLOWED_FONTS["display"]:
        updated = template_schemas._apply_draft_brand_preview(
            base_brand,
            {"font_display": disp},
            white_label=True,
        )
        assert updated["font_heading"] == disp

    for body in wl_engine.ALLOWED_FONTS["body"]:
        updated = template_schemas._apply_draft_brand_preview(
            base_brand,
            {"font_body": body},
            white_label=True,
        )
        assert updated["font_body"] == body

    for mono in wl_engine.ALLOWED_FONTS["mono"]:
        updated = template_schemas._apply_draft_brand_preview(
            base_brand,
            {"font_mono": mono},
            white_label=True,
        )
        assert updated["font_mono"] == mono

    # Unknown / arbitrary fonts must still be rejected and retain the baseline font
    rejected = template_schemas._apply_draft_brand_preview(
        base_brand,
        {
            "font_display": "Comic Sans MS",
            "font_body": "Papyrus",
            "font_mono": "NotARealMonoFont",
        },
        white_label=True,
    )
    assert rejected["font_heading"] == base_brand["font_heading"]
    assert rejected["font_body"] == base_brand["font_body"]
    assert rejected["font_mono"] == base_brand["font_mono"]


@_REQUIRES_TYPST
def test_whitelabel_studio_fonts_compile_strict_zero_warnings_deterministic(
    tmp_path: Path,
) -> None:
    """Every studio display, body, and mono font compiles under strict warnings with deterministic SHA-256."""
    combos = verify_typst_parity.build_whitelabel_font_matrix()
    seen_display: set[str] = set()
    seen_body: set[str] = set()
    seen_mono: set[str] = set()

    for idx, (disp_font, body_font, mono_font, cap_font) in enumerate(combos):
        seen_display.add(disp_font)
        seen_body.add(body_font)
        seen_mono.add(mono_font)

        wl_brand, typ_source = verify_typst_parity.build_whitelabel_font_smoke_fixture(
            disp_font,
            body_font,
            mono_font,
            cap_font,
        )
        typ_file = tmp_path / f"wl_font_{idx}.typ"
        typ_file.write_text(typ_source, encoding="utf-8")

        res1 = typst_runner.compile_typst(
            str(typ_file),
            str(tmp_path / f"wl_font_{idx}_run1.pdf"),
            "FieldIT-WhiteLabel",
            white_label=True,
            brand_config=wl_brand,
            strict_warnings=True,
            creation_timestamp=verify_typst_parity.FIXED_CREATION_TIMESTAMP,
        )
        res2 = typst_runner.compile_typst(
            str(typ_file),
            str(tmp_path / f"wl_font_{idx}_run2.pdf"),
            "FieldIT-WhiteLabel",
            white_label=True,
            brand_config=wl_brand,
            strict_warnings=True,
            creation_timestamp=verify_typst_parity.FIXED_CREATION_TIMESTAMP,
        )
        assert res1.exit_code == 0
        assert res1.warning_count == 0, res1.warnings
        assert res1.pdf_sha256 == res2.pdf_sha256
        assert res1.pdf_bytes == res2.pdf_bytes

    assert seen_display == set(wl_engine.ALLOWED_FONTS["display"])
    assert seen_body == set(wl_engine.ALLOWED_FONTS["body"])
    assert seen_mono == set(wl_engine.ALLOWED_FONTS["mono"])
