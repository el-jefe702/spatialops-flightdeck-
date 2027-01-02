"""Unit tests for scripts/check_mvp_readiness.py."""

from __future__ import annotations

import gzip
import json
import pathlib
import sys
from typing import Any

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_mvp_readiness as readiness  # noqa: E402


def _write_minimal_fixture(
    tmp_path: pathlib.Path,
    *,
    compose_content: str | None = None,
    sw_urls: tuple[str, ...] = ("/", "/assets/app.js"),
    asset_contents: dict[str, bytes] | None = None,
    script_exit_codes: dict[str, int] | None = None,
) -> pathlib.Path:
    """Create a minimal repository fixture under tmp_path for readiness tests."""
    if compose_content is None:
        env_lines = "\n".join(
            f"      - {key}=${{{key}:-}}" for key in readiness.CANONICAL_MVP_ENV_VARS
        )
        compose_content = (
            "services:\n"
            "  spatialops-flightdeck:\n"
            "    environment:\n"
            f"{env_lines}\n"
        )
    (tmp_path / "docker-compose.yml").write_text(compose_content, encoding="utf-8")

    dashboard = tmp_path / "stitch_spatialops_flightdeck_dashboard"
    dashboard.mkdir(parents=True, exist_ok=True)
    url_lines = ",\n".join(f"  '{url}'" for url in sw_urls)
    (dashboard / "sw.js").write_text(
        f"'use strict';\nconst PRECACHE_URLS = [\n{url_lines}\n];\n",
        encoding="utf-8",
    )

    if asset_contents is None:
        asset_contents = {
            "index.html": b"<!doctype html><html><body>FlightDeck</body></html>\n",
            "assets/app.js": b"console.log('ok');\n",
        }
    for rel_path, content in asset_contents.items():
        target = dashboard / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    exit_codes = script_exit_codes or {
        rel: 0 for rel in readiness.STATIC_GUARDRAIL_SCRIPTS
    }
    for rel, code in exit_codes.items():
        script_file = tmp_path / rel
        script_file.parent.mkdir(parents=True, exist_ok=True)
        if code == 0:
            script_file.write_text("print('ok')\n", encoding="utf-8")
        else:
            script_file.write_text(
                f"import sys\nprint('guardrail failed: {rel}', file=sys.stderr)\nsys.exit({code})\n",
                encoding="utf-8",
            )

    return tmp_path


class TestComposeEnvAudit:
    def test_parses_list_syntax_with_comments_and_bare_keys(self) -> None:
        compose = """\
services:
  postgres:
    environment:
      - POSTGRES_DB=flightdeck
  spatialops-flightdeck:
    image: example:latest
    environment:
      # Storage vars
      - DATABASE_URL=${DATABASE_URL:-postgres://example}
      - S3_ENDPOINT_URL
      - "S3_BUCKET=my-bucket"
      - 'S3_ACCESS_KEY_ID=super-secret-value-1'
      - "S3_SECRET_ACCESS_KEY"
      - QDRANT_URL=http://qdrant:6333 # inline comment
    volumes:
      - ./data:/app/data
  other:
    environment:
      - ZOLA_ENABLED=true
"""
        found, keys = readiness.parse_compose_service_env_keys(compose)
        assert found is True
        assert keys == {
            "DATABASE_URL",
            "S3_ENDPOINT_URL",
            "S3_BUCKET",
            "S3_ACCESS_KEY_ID",
            "S3_SECRET_ACCESS_KEY",
            "QDRANT_URL",
        }
        assert "POSTGRES_DB" not in keys
        assert "ZOLA_ENABLED" not in keys

    def test_parses_mapping_syntax_and_zero_indent_list(self) -> None:
        compose_mapping = """\
services:
  spatialops-flightdeck:
    environment:
      # Auth & Billing
      REQUIRE_CF_ACCESS_JWT: "true"
      CF_ACCESS_TEAM_DOMAIN:
      "STRIPE_SECRET_KEY": sk_live_should_never_leak
      'ZOLA_ENABLED': true
    depends_on:
      - postgres
"""
        found, keys = readiness.parse_compose_service_env_keys(compose_mapping)
        assert found is True
        assert keys == {
            "REQUIRE_CF_ACCESS_JWT",
            "CF_ACCESS_TEAM_DOMAIN",
            "STRIPE_SECRET_KEY",
            "ZOLA_ENABLED",
        }

        compose_same_indent_list = """\
services:
  spatialops-flightdeck:
    environment:
    - DATABASE_URL=postgres://secret
    - QDRANT_API_KEY
    ports:
      - "8080:8080"
"""
        found2, keys2 = readiness.parse_compose_service_env_keys(compose_same_indent_list)
        assert found2 is True
        assert keys2 == {"DATABASE_URL", "QDRANT_API_KEY"}

    def test_secret_values_never_exposed_in_text_or_json(
        self, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        secret_token = "SUPER_SECRET_SENTINEL_99887766"
        compose = (
            "services:\n"
            "  spatialops-flightdeck:\n"
            "    environment:\n"
            f"      - STRIPE_SECRET_KEY={secret_token}\n"
            f"      DATABASE_URL: postgres://user:{secret_token}@db/prod\n"
        )
        _write_minimal_fixture(tmp_path, compose_content=compose)

        # Text output
        rc_text = readiness.main(["--repo-root", str(tmp_path), "--skip-static"])
        out_text = capsys.readouterr().out
        assert rc_text == 0
        assert secret_token not in out_text
        assert "2/38" in out_text

        # JSON output
        rc_json = readiness.main(["--repo-root", str(tmp_path), "--skip-static", "--json"])
        out_json = capsys.readouterr().out
        assert rc_json == 0
        assert secret_token not in out_json
        payload = json.loads(out_json)
        assert payload["compose_env"]["wired_count"] == 2
        assert payload["compose_env"]["total_expected"] == 38
        assert "STRIPE_SECRET_KEY" in payload["compose_env"]["wired_keys"]
        assert "ZOLA_ENABLED" in payload["compose_env"]["missing_keys"]

    def test_missing_compose_file_and_missing_env_section(self, tmp_path: pathlib.Path) -> None:
        result_missing = readiness.audit_compose_env(tmp_path)
        assert result_missing["file_found"] is False
        assert result_missing["passed"] is False
        assert len(result_missing["missing_keys"]) == 38

        (tmp_path / "docker-compose.yml").write_text(
            "services:\n  spatialops-flightdeck:\n    image: app\n",
            encoding="utf-8",
        )
        result_no_section = readiness.audit_compose_env(tmp_path)
        assert result_no_section["file_found"] is True
        assert result_no_section["section_found"] is False
        assert result_no_section["passed"] is False

    def test_rejects_local_and_loopback_public_url_defaults(self, tmp_path: pathlib.Path) -> None:
        for bad_url, expected_host in (
            ("https://flightdeck.local", "flightdeck.local"),
            ("http://localhost:8080", "localhost"),
            ("https://127.0.0.1:8443", "127.0.0.1"),
            ("https://[::1]/", "::1"),
            ("http://0.0.0.0:8080", "0.0.0.0"),
        ):
            env_lines = [
                f"      - {key}=${{{key}:-{bad_url}}}"
                if key == "FLIGHTDECK_PUBLIC_URL"
                else f"      - {key}=${{{key}:-}}"
                for key in readiness.CANONICAL_MVP_ENV_VARS
            ]
            compose = (
                "services:\n"
                "  spatialops-flightdeck:\n"
                "    environment:\n"
                + "\n".join(env_lines)
                + "\n"
            )
            (tmp_path / "docker-compose.yml").write_text(compose, encoding="utf-8")
            result = readiness.audit_compose_env(tmp_path)
            assert result["passed"] is False
            assert any(
                item["key"] == "FLIGHTDECK_PUBLIC_URL" and item["host"] == expected_host
                for item in result["disallowed_redirect_defaults"]
            )

        valid_env_lines = [
            f"      - {key}=${{{key}:-https://flightdeck.spatialops.llc}}"
            if key == "FLIGHTDECK_PUBLIC_URL"
            else f"      - {key}=${{{key}:-}}"
            for key in readiness.CANONICAL_MVP_ENV_VARS
        ]
        (tmp_path / "docker-compose.yml").write_text(
            "services:\n  spatialops-flightdeck:\n    environment:\n"
            + "\n".join(valid_env_lines)
            + "\n",
            encoding="utf-8",
        )
        valid_result = readiness.audit_compose_env(tmp_path)
        assert valid_result["passed"] is True
        assert valid_result["disallowed_redirect_defaults"] == []


class TestStaticGuardrails:
    def test_all_passing_and_partial_failure(self, tmp_path: pathlib.Path) -> None:
        _write_minimal_fixture(tmp_path)
        res_pass = readiness.run_static_guardrails(tmp_path)
        assert res_pass["skipped"] is False
        assert res_pass["passed"] is True
        assert res_pass["passing"] == 4
        assert res_pass["total"] == 4
        assert res_pass["pass_rate_pct"] == 100.0

        fail_codes = {
            "scripts/ast_quality_audit.py": 0,
            "scripts/check_encoding.py": 1,
            "scripts/lint_n8n_workflows.py": 0,
            "scripts/check_n8n_drift.py": 0,
        }
        _write_minimal_fixture(tmp_path, script_exit_codes=fail_codes)
        res_fail = readiness.run_static_guardrails(tmp_path)
        assert res_fail["passed"] is False
        assert res_fail["passing"] == 3
        assert res_fail["total"] == 4
        assert res_fail["pass_rate_pct"] == 75.0
        failed_entries = [c for c in res_fail["checks"] if not c["passed"]]
        assert len(failed_entries) == 1
        assert failed_entries[0]["script"] == "scripts/check_encoding.py"
        assert "guardrail failed" in failed_entries[0]["diagnostic"]

    def test_skip_static(self, tmp_path: pathlib.Path) -> None:
        res = readiness.run_static_guardrails(tmp_path, skip=True)
        assert res["skipped"] is True
        assert res["passed"] is True
        assert res["checks"] == []
        assert res["pass_rate_pct"] is None

    def test_real_ast_quality_audit_guardrail_pass_and_fail(
        self, tmp_path: pathlib.Path
    ) -> None:
        _write_minimal_fixture(tmp_path)
        real_audit_source = (REPO_ROOT / "scripts" / "ast_quality_audit.py").read_text(
            encoding="utf-8"
        )
        (tmp_path / "scripts" / "ast_quality_audit.py").write_text(
            real_audit_source,
            encoding="utf-8",
        )
        backend_dir = tmp_path / "backend"
        backend_dir.mkdir(parents=True, exist_ok=True)
        target_py = backend_dir / "service.py"
        target_py.write_text(
            "import sys\ndef ok():\n    try:\n        return 1\n    except Exception as exc:\n        print(exc, file=sys.stderr)\n        return 0\n",
            encoding="utf-8",
        )

        # Clean fixture passes with the real AST quality audit script
        res_clean = readiness.run_static_guardrails(tmp_path)
        assert res_clean["passed"] is True
        ast_clean = next(
            c for c in res_clean["checks"] if c["script"] == "scripts/ast_quality_audit.py"
        )
        assert ast_clean["passed"] is True
        assert ast_clean["returncode"] == 0
        assert ast_clean["diagnostic"] == ""

        # Defective fixture with a silent swallow fails with a concise diagnostic
        target_py.write_text(
            "def bad():\n    try:\n        return 1\n    except Exception:\n        pass\n",
            encoding="utf-8",
        )
        res_fail = readiness.run_static_guardrails(tmp_path)
        assert res_fail["passed"] is False
        ast_fail = next(
            c for c in res_fail["checks"] if c["script"] == "scripts/ast_quality_audit.py"
        )
        assert ast_fail["passed"] is False
        assert ast_fail["returncode"] == 1
        assert "backend/service.py" in ast_fail["diagnostic"]
        assert "silent" in ast_fail["diagnostic"].lower()


class TestServiceWorkerPrecacheAudit:
    def test_within_budget_and_ignores_commented_urls(self, tmp_path: pathlib.Path) -> None:
        _write_minimal_fixture(tmp_path)
        sw_path = tmp_path / "stitch_spatialops_flightdeck_dashboard" / "sw.js"
        sw_path.write_text(
            "const PRECACHE_URLS = [\n"
            "  /* '/ignored-block.js', */\n"
            "  // '/ignored-line.js',\n"
            "  '/',\n"
            "  '/assets/app.js'\n"
            "];\n",
            encoding="utf-8",
        )
        res = readiness.audit_sw_precache(tmp_path)
        assert res["sw_found"] is True
        assert res["passed"] is True
        assert res["url_count"] == 2
        assert res["missing_urls"] == []
        assert res["raw_within_budget"] is True
        assert res["gzip1_within_budget"] is True

        expected_raw = len(b"<!doctype html><html><body>FlightDeck</body></html>\n") + len(b"console.log('ok');\n")
        expected_gz1 = (
            len(gzip.compress(b"<!doctype html><html><body>FlightDeck</body></html>\n", compresslevel=1))
            + len(gzip.compress(b"console.log('ok');\n", compresslevel=1))
        )
        assert res["raw_bytes"] == expected_raw
        assert res["gzip1_bytes"] == expected_gz1
        assert res["raw_headroom_bytes"] == readiness.SW_PRECACHE_RAW_LIMIT_BYTES - expected_raw
        assert res["gzip1_headroom_bytes"] == readiness.SW_PRECACHE_GZIP1_LIMIT_BYTES - expected_gz1

    def test_over_raw_budget_fails(self, tmp_path: pathlib.Path) -> None:
        # Highly compressible payload: exceeds raw budget while staying under gzip-1 budget
        big_compressible = b"A" * (readiness.SW_PRECACHE_RAW_LIMIT_BYTES + 20_000)
        _write_minimal_fixture(
            tmp_path,
            sw_urls=("/",),
            asset_contents={"index.html": big_compressible},
        )
        res = readiness.audit_sw_precache(tmp_path)
        assert res["passed"] is False
        assert res["raw_within_budget"] is False
        assert res["gzip1_within_budget"] is True
        assert res["raw_headroom_bytes"] < 0
        assert "Raw bytes" in res["diagnostic"]

    def test_over_gzip1_budget_fails(self, tmp_path: pathlib.Path) -> None:
        # Pseudo-random incompressible bytes: under raw budget (780k) but over gzip-1 budget (230k)
        incompressible = bytes((i * 73 + (i >> 3) * 19 + (i * i) % 251) % 256 for i in range(300_000))
        assert len(gzip.compress(incompressible, compresslevel=1)) > readiness.SW_PRECACHE_GZIP1_LIMIT_BYTES
        _write_minimal_fixture(
            tmp_path,
            sw_urls=("/",),
            asset_contents={"index.html": incompressible},
        )
        res = readiness.audit_sw_precache(tmp_path)
        assert res["passed"] is False
        assert res["raw_within_budget"] is True
        assert res["gzip1_within_budget"] is False
        assert res["gzip1_headroom_bytes"] < 0
        assert "Gzip-1 bytes" in res["diagnostic"]

    def test_missing_precached_file_fails(self, tmp_path: pathlib.Path) -> None:
        _write_minimal_fixture(
            tmp_path,
            sw_urls=("/", "/assets/does-not-exist.js"),
            asset_contents={"index.html": b"<html></html>"},
        )
        res = readiness.audit_sw_precache(tmp_path)
        assert res["passed"] is False
        assert res["missing_urls"] == ["/assets/does-not-exist.js"]
        assert "Missing precached URL" in res["diagnostic"]

    def test_versioned_query_strings_resolve_to_disk_files(self, tmp_path: pathlib.Path) -> None:
        _write_minimal_fixture(
            tmp_path,
            sw_urls=("/", "/assets/app.js?v=3"),
            asset_contents={
                "index.html": b"<!doctype html><html></html>\n",
                "assets/app.js": b"console.log('versioned');\n",
            },
        )
        res = readiness.audit_sw_precache(tmp_path)
        assert res["passed"] is True
        assert res["url_count"] == 2
        assert res["missing_urls"] == []
        assert res["assets"][1]["url"] == "/assets/app.js?v=3"
        assert res["assets"][1]["exists"] is True
        assert res["assets"][1]["raw_bytes"] == len(b"console.log('versioned');\n")


class TestCLIAndEndToEnd:
    def test_cli_exit_codes_and_report_only(
        self, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fail_codes = {
            "scripts/ast_quality_audit.py": 0,
            "scripts/check_encoding.py": 1,
            "scripts/lint_n8n_workflows.py": 0,
            "scripts/check_n8n_drift.py": 0,
        }
        _write_minimal_fixture(tmp_path, script_exit_codes=fail_codes)

        # Default fails with exit code 1 when a static guardrail fails
        rc_fail = readiness.main(["--repo-root", str(tmp_path)])
        assert rc_fail == 1
        assert "FAIL" in capsys.readouterr().out

        # --report-only forces exit code 0 even on failure
        rc_report_only = readiness.main(["--repo-root", str(tmp_path), "--report-only"])
        assert rc_report_only == 0
        assert "FAIL" in capsys.readouterr().out

        # --skip-static bypasses the failing static check -> exit code 0
        rc_skip = readiness.main(["--repo-root", str(tmp_path), "--skip-static", "--json"])
        assert rc_skip == 0
        parsed: dict[str, Any] = json.loads(capsys.readouterr().out)
        assert parsed["overall_passed"] is True
        assert parsed["static_guardrails"]["skipped"] is True

    def test_real_repo_readiness_skip_static(self, capsys: pytest.CaptureFixture[str]) -> None:
        rc = readiness.main(["--repo-root", str(REPO_ROOT), "--skip-static", "--json"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["overall_passed"] is True
        assert payload["compose_env"]["file_found"] is True
        assert payload["compose_env"]["section_found"] is True
        assert payload["compose_env"]["total_expected"] == 38
        assert payload["sw_precache"]["passed"] is True
        assert payload["sw_precache"]["url_count"] == 12
        assert payload["sw_precache"]["raw_within_budget"] is True
        assert payload["sw_precache"]["gzip1_within_budget"] is True
