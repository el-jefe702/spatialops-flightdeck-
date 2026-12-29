"""Unit, supply-chain, white-label isolation, and determinism tests for Zola builder & runner."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from backend import branding, zola_runner

DOCKERFILE_PATH = REPO_ROOT / "Dockerfile"
RELEASE_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "release.yml"
ZOLA_TEMPLATES_DIR = REPO_ROOT / "templates" / "zola"

CANONICAL_BRANDS: tuple[tuple[str, bool, str], ...] = (
    ("SpatialOps", False, "spatialops"),
    ("SLCreations", False, "slcreations"),
    ("Defiant Fungi", False, "defiant_fungi"),
    ("FieldIT", False, "it_whitelabel"),
    ("FieldIT-WhiteLabel", True, "it_whitelabel"),
)

_REQUIRES_ZOLA = pytest.mark.skipif(
    shutil.which(os.environ.get("ZOLA_BIN", "zola")) is None,
    reason="zola binary not installed on PATH or ZOLA_BIN",
)


def test_dockerfile_zola_builder_pins_source_and_preserves_typst() -> None:
    text = DOCKERFILE_PATH.read_text(encoding="utf-8")

    # Pinned Rust Alpine builder stage
    assert re.search(
        r"^FROM\s+rust:[^\s]+alpine3\.24@sha256:[0-9a-f]{64}\s+AS\s+zola-builder\b",
        text,
        re.MULTILINE,
    )
    assert "ARG INSTALL_ZOLA=true" in text
    assert f"ARG ZOLA_VERSION={zola_runner.REQUIRED_ZOLA_VERSION}" in text
    assert re.search(r"ARG ZOLA_SOURCE_SHA256=[0-9a-f]{64}\b", text)
    assert 'echo "${ZOLA_SOURCE_SHA256}  /tmp/zola-src.tar.gz" | sha256sum -c -' in text
    assert "crt-static" in text
    assert "cargo build --release --locked" in text
    assert "COPY --from=zola-builder /out/bin/ /usr/local/bin/" in text

    # Typst 0.15.1 pin remains intact
    assert "ARG TYPST_VERSION=0.15.1" in text
    assert 'echo "${TYPST_SHA256}  /tmp/typst.tar.xz" | sha256sum -c -' in text


def test_zola_templates_exist_and_have_zero_js_and_brand_vars() -> None:
    expected_files = (
        ZOLA_TEMPLATES_DIR / "config.toml",
        ZOLA_TEMPLATES_DIR / "templates" / "base.html",
        ZOLA_TEMPLATES_DIR / "templates" / "index.html",
        ZOLA_TEMPLATES_DIR / "templates" / "page.html",
        ZOLA_TEMPLATES_DIR / "static" / "site.css",
    )
    for path in expected_files:
        assert path.is_file(), f"Missing Zola template file: {path}"
        content = path.read_text(encoding="utf-8")
        assert "<script" not in content.lower(), f"Forbidden <script> tag in {path}"
        assert "javascript:" not in content.lower(), f"Forbidden javascript: URI in {path}"
        assert not branding.contains_parent_brand(content), f"Parent brand leaked into {path}"

    site_css = (ZOLA_TEMPLATES_DIR / "static" / "site.css").read_text(encoding="utf-8")
    for var_name in (
        "--fd-brand-bg",
        "--fd-brand-panel",
        "--fd-brand-primary",
        "--fd-brand-accent",
        "--fd-brand-masthead-text",
        "--fd-brand-rule",
        "--fd-brand-muted",
        "--fd-font-heading",
        "--fd-font-body",
        "--fd-font-mono",
        "--fd-font-caption",
    ):
        assert var_name in site_css

    # Release workflow packages both backend/ and templates/
    rel_text = RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8")
    assert "cp -R styles backend cad templates scripts" in rel_text


def test_resolve_zola_binary_honors_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ZOLA_BIN", raising=False)
    assert zola_runner.resolve_zola_binary() == "zola"

    monkeypatch.setenv("ZOLA_BIN", "/opt/custom/bin/zola")
    assert zola_runner.resolve_zola_binary() == "/opt/custom/bin/zola"
    assert zola_runner.resolve_zola_binary("/explicit/zola") == "/explicit/zola"


def test_zola_disabled_via_env_returns_structured_unavailable_payload(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("ZOLA_ENABLED", "false")
    probe = zola_runner.check_zola_availability()
    assert probe["status"] == "UNAVAILABLE"
    assert probe["available"] is False
    assert probe["error_code"] == "zola_unavailable"
    assert "hint" in probe

    log_file = tmp_path / "zola_disabled_log.json"
    with pytest.raises(zola_runner.ZolaUnavailableError) as exc_info:
        zola_runner.build_zola_site(
            str(tmp_path / "out"),
            "SpatialOps",
            build_log_path=str(log_file),
        )
    payload = exc_info.value.to_error_payload()
    assert payload["status"] == "UNAVAILABLE"
    assert payload["available"] is False
    assert payload["error_code"] == "zola_unavailable"
    assert payload["build_log"] == "zola_disabled_log.json"

    log_data = json.loads(log_file.read_text(encoding="utf-8"))
    assert log_data["status"] == "UNAVAILABLE"
    assert log_data["error_code"] == "zola_unavailable"


def test_missing_zola_binary_returns_structured_unavailable_payload(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("ZOLA_ENABLED", "true")
    monkeypatch.setenv("ZOLA_BIN", "/nonexistent/path/to/zola")

    probe = zola_runner.check_zola_availability()
    assert probe["status"] == "UNAVAILABLE"
    assert probe["available"] is False
    assert probe["error_code"] == "zola_unavailable"
    assert probe["exit_code"] == 127
    assert probe["binary"] == "/nonexistent/path/to/zola"

    log_file = tmp_path / "missing_zola.json"
    with pytest.raises(zola_runner.ZolaUnavailableError) as exc_info:
        zola_runner.build_zola_site(
            str(tmp_path / "out"),
            "FieldIT",
            build_log_path=str(log_file),
        )
    assert exc_info.value.exit_code == 127
    assert log_file.is_file()


def test_verify_zola_version_rejects_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZOLA_ENABLED", "true")

    def fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout="zola 0.19.2\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(zola_runner.ZolaVersionError) as exc_info:
        zola_runner.verify_zola_version()
    assert zola_runner.REQUIRED_ZOLA_VERSION in str(exc_info.value)
    assert "0.19.2" in str(exc_info.value)
    assert exc_info.value.to_error_payload()["error_code"] == "zola_version_mismatch"


@pytest.mark.parametrize("entity_label,white_label,expected_canonical", CANONICAL_BRANDS)
def test_stage_zola_project_for_all_canonical_brands(
    tmp_path: Path,
    entity_label: str,
    white_label: bool,
    expected_canonical: str,
) -> None:
    stage = tmp_path / f"stage_{expected_canonical}_{int(white_label)}"
    info = zola_runner.stage_zola_project(
        str(stage),
        entity_label,
        white_label=white_label,
        site_title=f"SpatialOps Brief for {entity_label}",
        index_body="Prepared by SpatialOps, LLC and SLCreations for Defiant Fungi review.",
        extra_pages=[
            {
                "slug": "spec",
                "title": "SpatialOps Specification",
                "body": "Technical details from SLCreations.",
            }
        ],
        source_date_epoch=1767225600,
    )
    assert info["brand"]["entity"] == expected_canonical
    assert (stage / "config.toml").is_file()
    assert (stage / "static" / "brand.css").is_file()
    assert (stage / "static" / "site.css").is_file()
    assert (stage / "templates" / "base.html").is_file()
    assert (stage / "content" / "_index.md").is_file()
    assert (stage / "content" / "spec.md").is_file()

    brand_css = (stage / "static" / "brand.css").read_text(encoding="utf-8")
    for token in (
        "--fd-brand-primary:",
        "--fd-brand-bg:",
        "--fd-brand-accent:",
        "--fd-brand-panel:",
        "--fd-brand-masthead-text:",
        "--fd-brand-rule:",
        "--fd-brand-muted:",
        "--fd-brand-text:",
        "--fd-font-heading:",
        "--fd-font-body:",
        "--fd-font-mono:",
        "--fd-font-caption:",
    ):
        assert token in brand_css

    if expected_canonical == "it_whitelabel":
        assert info["white_label"] is True
        for staged_file in (
            stage / "config.toml",
            stage / "static" / "brand.css",
            stage / "content" / "_index.md",
            stage / "content" / "spec.md",
        ):
            raw = staged_file.read_text(encoding="utf-8")
            assert not branding.contains_parent_brand(raw), f"Parent brand leaked into {staged_file}"


def test_build_zola_site_deterministic_manifest_and_build_log(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("ZOLA_ENABLED", "true")
    monkeypatch.setenv("ZOLA_BIN", "/mock/zola")

    def fake_version(expected_version: str = zola_runner.REQUIRED_ZOLA_VERSION, **kw: Any) -> str:
        return f"zola {expected_version}"

    monkeypatch.setattr(zola_runner, "verify_zola_version", fake_version)
    seen_envs: list[dict[str, str]] = []

    def fake_compile(cmd: list[str], env: dict[str, str]) -> tuple[int, str, str]:
        seen_envs.append(env)
        out_dir = Path(cmd[cmd.index("--output-dir") + 1])
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "index.html").write_text(
            "<!DOCTYPE html><html><body><h1>IT Field Services</h1></body></html>\n",
            encoding="utf-8",
        )
        (out_dir / "brand.css").write_text(":root { --fd-brand-primary: #38BDF8; }\n", encoding="utf-8")
        return 0, "Building site...\nDone.\n", ""

    log1 = tmp_path / "build1.json"
    res1 = zola_runner.build_zola_site(
        str(tmp_path / "out1"),
        "FieldIT-WhiteLabel",
        white_label=True,
        build_log_path=str(log1),
        source_date_epoch=1767225600,
        run_cmd=fake_compile,
    )
    res2 = zola_runner.build_zola_site(
        str(tmp_path / "out2"),
        "FieldIT-WhiteLabel",
        white_label=True,
        source_date_epoch=1767225600,
        run_cmd=fake_compile,
    )

    assert res1.exit_code == 0
    assert res1.entity == "it_whitelabel"
    assert res1.white_label is True
    assert res1.file_count == 2
    assert len(res1.manifest_sha256) == 64
    assert res1.manifest_sha256 == res2.manifest_sha256
    assert seen_envs[0]["SOURCE_DATE_EPOCH"] == "1767225600"
    assert seen_envs[0]["TZ"] == "UTC"

    log_data = json.loads(log1.read_text(encoding="utf-8"))
    assert log_data["status"] == "OK"
    assert log_data["entity"] == "it_whitelabel"
    assert log_data["manifest_sha256"] == res1.manifest_sha256
    assert log_data["source_date_epoch"] == 1767225600
    assert log_data["binary"] == "/mock/zola"


def test_build_zola_site_rejects_js_and_parent_brand_marks_in_whitelabel(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("ZOLA_ENABLED", "true")
    monkeypatch.setattr(
        zola_runner,
        "verify_zola_version",
        lambda expected_version=zola_runner.REQUIRED_ZOLA_VERSION, **kw: f"zola {expected_version}",
    )

    # 1. Rejects <script> tags
    def fake_js_compile(cmd: list[str], env: dict[str, str]) -> tuple[int, str, str]:
        out_dir = Path(cmd[cmd.index("--output-dir") + 1])
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "index.html").write_text(
            "<html><body><script>alert(1)</script></body></html>",
            encoding="utf-8",
        )
        return 0, "", ""

    with pytest.raises(zola_runner.ZolaCompileError) as js_exc:
        zola_runner.build_zola_site(
            str(tmp_path / "out_js"),
            "SpatialOps",
            run_cmd=fake_js_compile,
        )
    assert js_exc.value.error_code == "zola_security_violation"
    assert "<script>" in str(js_exc.value)

    # 2. Rejects leaked parent-brand mark in it_whitelabel mode
    def fake_leak_compile(cmd: list[str], env: dict[str, str]) -> tuple[int, str, str]:
        out_dir = Path(cmd[cmd.index("--output-dir") + 1])
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "index.html").write_text(
            "<html><body>Powered by SpatialOps, LLC</body></html>",
            encoding="utf-8",
        )
        return 0, "", ""

    log_leak = tmp_path / "leak_log.json"
    with pytest.raises(zola_runner.ZolaCompileError) as leak_exc:
        zola_runner.build_zola_site(
            str(tmp_path / "out_leak"),
            "FieldIT-WhiteLabel",
            white_label=True,
            build_log_path=str(log_leak),
            run_cmd=fake_leak_compile,
        )
    assert leak_exc.value.error_code == "zola_security_violation"
    assert "parent-brand" in str(leak_exc.value)
    assert json.loads(log_leak.read_text(encoding="utf-8"))["error_code"] == "zola_security_violation"


@_REQUIRES_ZOLA
@pytest.mark.parametrize("entity_label,white_label,expected_canonical", CANONICAL_BRANDS)
def test_real_zola_compile_repeatable_zero_js_all_brands(
    tmp_path: Path,
    entity_label: str,
    white_label: bool,
    expected_canonical: str,
) -> None:
    res1 = zola_runner.build_zola_site(
        str(tmp_path / f"{expected_canonical}_{int(white_label)}_1"),
        entity_label,
        white_label=white_label,
        site_title=f"Stage 02c Deliverable ({entity_label})",
        index_body="Prepared with SpatialOps, LLC reference context for verification.",
        extra_pages=[{"slug": "summary", "title": "Executive Summary", "body": "Deterministic output."}],
        build_log_path=str(tmp_path / f"{expected_canonical}_{int(white_label)}_log.json"),
        source_date_epoch=1767225600,
    )
    res2 = zola_runner.build_zola_site(
        str(tmp_path / f"{expected_canonical}_{int(white_label)}_2"),
        entity_label,
        white_label=white_label,
        site_title=f"Stage 02c Deliverable ({entity_label})",
        index_body="Prepared with SpatialOps, LLC reference context for verification.",
        extra_pages=[{"slug": "summary", "title": "Executive Summary", "body": "Deterministic output."}],
        source_date_epoch=1767225600,
    )
    assert res1.exit_code == 0
    assert res1.entity == expected_canonical
    assert res1.manifest_sha256 == res2.manifest_sha256
    assert "index.html" in res1.files
    assert "brand.css" in res1.files
    assert "site.css" in res1.files


def test_render_index_markdown_escapes_html_across_untrusted_fields(tmp_path: Path) -> None:
    stage_dir = tmp_path / "stage_untrusted"
    zola_runner.stage_zola_project(
        str(stage_dir),
        "SpatialOps",
        site_title='<script>alert("nick")</script> & Bracket',
        index_body=(
            '<script>alert("nick")</script> & Bracket\n\n'
            "### Tolerance\n"
            "- Gap < 5mm\n"
            '> Blockquote with A & B and <div data-fd-marker="x">raw</div>\n'
        ),
        extra_pages=[
            {
                "slug": "bom",
                "title": "BOM & Artifacts",
                "body": (
                    "| Item | Notes |\n"
                    "| --- | --- |\n"
                    "| <b>Bolt</b> | M4 < 10mm & SS |\n"
                    "| <bad>.step | CAD |\n"
                ),
            }
        ],
    )
    index_md = (stage_dir / "content" / "_index.md").read_text(encoding="utf-8")
    index_body = index_md.split("+++", 2)[2]
    # Untrusted HTML escaped in _index.md body
    assert '&lt;script&gt;alert("nick")&lt;/script&gt; &amp; Bracket' in index_body
    assert '<script>alert("nick")</script>' not in index_body
    # Markdown structure preserved while HTML escaped
    assert "### Tolerance" in index_body
    assert "- Gap &lt; 5mm" in index_body
    assert '> Blockquote with A &amp; B and &lt;div data-fd-marker="x"&gt;raw&lt;/div&gt;' in index_body

    bom_md = (stage_dir / "content" / "bom.md").read_text(encoding="utf-8")
    bom_body = bom_md.split("+++", 2)[2]
    assert "&lt;b&gt;Bolt&lt;/b&gt;" in bom_body
    assert "M4 &lt; 10mm &amp; SS" in bom_body
    assert "&lt;bad&gt;.step" in bom_body
    assert "<b>Bolt</b>" not in bom_body


def test_render_style_css_sanitizes_malformed_fonts_and_hex_colors() -> None:
    base_brand = branding.load_static_brand_defaults("spatialops")
    for field_name, bad_color in (
        ("primary", "#00F2FF; } body { background: url(javascript:alert(1)); }"),
        ("background", "not-a-hex"),
        ("masthead_text", "rgb(0,0,0)"),
        ("rule", "#GGGGGG"),
    ):
        invalid_brand = dict(base_brand)
        invalid_brand[field_name] = bad_color
        with pytest.raises(ValueError):
            branding.validate_brand_config(invalid_brand, source="test-malformed-color")

    malicious_fonts_brand = dict(base_brand)
    malicious_fonts_brand.update(
        {
            "primary": "#00F2FF",
            "background": "#0B0A10",
            "accent": "#123456",
            "panel": "#0F172A",
            "masthead_text": "#F8FAFC",
            "rule": "#00F2FF",
            "muted": "#94A3B8",
            "text": "#0F172A",
            "font_heading": 'Inter"; } body { background: red; }',
            "font_body": "Space Grotesk",
            "font_mono": "JetBrains Mono; color: red",
            "font_caption": 'Barlow"; } body { color: blue; }',
        }
    )
    css = zola_runner.render_zola_brand_css(malicious_fonts_brand)
    assert "javascript:" not in css
    assert "background: red" not in css
    assert "color: blue" not in css
    assert "--fd-brand-primary: #00F2FF;" in css
    assert "--fd-brand-bg: #0B0A10;" in css
    assert "--fd-brand-accent: #123456;" in css
    assert "--fd-brand-masthead-text: #F8FAFC;" in css
    assert "--fd-brand-rule: #00F2FF;" in css
    assert "--fd-font-heading: sans-serif;" in css
    assert "--fd-font-body: 'Space Grotesk', sans-serif;" in css
    assert "--fd-font-mono: monospace;" in css
    assert "--fd-font-caption: sans-serif;" in css


def test_validate_compiled_site_flags_event_handlers_and_embedded_tags_without_false_positives(
    tmp_path: Path,
) -> None:
    clean_dir = tmp_path / "clean"
    clean_dir.mkdir()
    (clean_dir / "index.html").write_text(
        (
            "<!DOCTYPE html><html><body>"
            '<div data-online="true">Clearance &lt; 5mm for A &amp; B, position=1, on=off</div>'
            '<p>&lt;img src=x onerror="alert(1)"&gt; &lt;iframe src="x"&gt;&lt;/iframe&gt;</p>'
            "</body></html>"
        ),
        encoding="utf-8",
    )
    assert zola_runner.validate_compiled_site(str(clean_dir)) == []

    for label, snippet, expected_substr in (
        ("onerror", '<img src="x" onerror="alert(1)">', "event handler"),
        ("onclick", "<div onclick=alert(1)>hi</div>", "event handler"),
        ("iframe", '<iframe src="https://evil.example"></iframe>', "embedded tag"),
        ("object", '<object data="x.swf"></object>', "embedded tag"),
        ("embed", '<embed src="x.swf">', "embedded tag"),
    ):
        bad_dir = tmp_path / f"bad_{label}"
        bad_dir.mkdir()
        (bad_dir / "index.html").write_text(
            f"<!DOCTYPE html><html><body>{snippet}</body></html>",
            encoding="utf-8",
        )
        violations = zola_runner.validate_compiled_site(str(bad_dir))
        assert violations, f"Expected violation for {label}"
        assert any(expected_substr in v for v in violations)


@pytest.mark.parametrize(
    "case_name,filename,file_content,white_label,expected_substr",
    [
        ("js_file", "zero_js_canary.js", "console.log(1);\n", False, "zero_js_canary.js"),
        ("script_tag", "index.html", "<html><body><script>alert(1)</script></body></html>", False, "<script>"),
        ("javascript_uri", "index.html", '<html><body><a href="javascript:alert(1)">x</a></body></html>', False, "javascript:"),
        ("event_handler", "index.html", '<html><body><img src="x" onerror="alert(1)"></body></html>', False, "event handler"),
        ("iframe_tag", "index.html", '<html><body><iframe src="https://evil.example"></iframe></body></html>', False, "embedded tag"),
        ("whitelabel_leak", "index.html", "<html><body>Issued by SpatialOps, LLC</body></html>", True, "parent-brand"),
    ],
)
def test_compile_zola_site_enforces_validate_compiled_site(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case_name: str,
    filename: str,
    file_content: str,
    white_label: bool,
    expected_substr: str,
) -> None:
    monkeypatch.setattr(
        zola_runner,
        "verify_zola_version",
        lambda expected_version=zola_runner.REQUIRED_ZOLA_VERSION, **kw: f"zola {expected_version}",
    )

    def _fake_run(cmd: list[str], env: dict[str, str]) -> tuple[int, str, str]:
        out_dir = Path(cmd[cmd.index("--output-dir") + 1])
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "index.html").write_text("<!DOCTYPE html><html><body>OK</body></html>", encoding="utf-8")
        (out_dir / filename).write_text(file_content, encoding="utf-8")
        return 0, "Done.\n", ""

    log_path = tmp_path / f"{case_name}_log.json"
    with pytest.raises(zola_runner.ZolaCompileError) as exc_info:
        zola_runner.build_zola_site(
            str(tmp_path / f"out_{case_name}"),
            "it_whitelabel" if white_label else "spatialops",
            white_label=white_label,
            build_log_path=str(log_path),
            run_cmd=_fake_run,
        )

    assert exc_info.value.error_code == "zola_security_violation"
    assert expected_substr in str(exc_info.value)
    assert log_path.is_file()
    log_data = json.loads(log_path.read_text(encoding="utf-8"))
    assert log_data["error_code"] == "zola_security_violation"
    assert log_data["status"] == "ERROR"
    assert log_data["violations"]
