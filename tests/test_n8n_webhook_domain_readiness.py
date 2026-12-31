"""Unit tests for n8n webhook domain alignment readiness checks."""

from __future__ import annotations

import json
import pathlib
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_mvp_readiness as readiness


def _write_readiness_fixture(
    tmp_path: pathlib.Path,
    *,
    n8n_base_url: str = "https://n8n.spatialops.llc",
    n8n_push_url: str = "",
    n8n_billing_url: str = "",
    n8n_allowed_hosts: str = "",
) -> pathlib.Path:
    """Create a minimal repository fixture under tmp_path for n8n domain readiness tests."""
    env_lines: list[str] = []
    overrides = {
        "N8N_BASE_URL": n8n_base_url,
        "N8N_PUSH_WEBHOOK_URL": n8n_push_url,
        "N8N_BILLING_CHECKOUT_PORTAL_URL": n8n_billing_url,
    }
    for key in readiness.CANONICAL_MVP_ENV_VARS:
        default_val = overrides.get(key, "")
        env_lines.append(f"      - {key}=${{{key}:-{default_val}}}")
    env_lines.append(f"      - N8N_WEBHOOK_ALLOWED_HOSTS=${{N8N_WEBHOOK_ALLOWED_HOSTS:-{n8n_allowed_hosts}}}")

    compose_content = (
        "services:\n"
        "  spatialops-flightdeck:\n"
        "    environment:\n"
        + "\n".join(env_lines)
        + "\n"
    )
    (tmp_path / "docker-compose.yml").write_text(compose_content, encoding="utf-8")

    dashboard = tmp_path / "stitch_spatialops_flightdeck_dashboard"
    dashboard.mkdir(parents=True, exist_ok=True)
    (dashboard / "sw.js").write_text(
        "'use strict';\nconst PRECACHE_URLS = [\n  '/'\n];\n",
        encoding="utf-8",
    )
    (dashboard / "index.html").write_text("<!doctype html><html></html>\n", encoding="utf-8")
    return tmp_path


class TestN8nWebhookDomainReadiness:
    def test_matching_defaults_pass_with_blank_allowlist(self, tmp_path: pathlib.Path) -> None:
        _write_readiness_fixture(
            tmp_path,
            n8n_base_url="https://n8n.spatialops.llc",
            n8n_push_url="https://n8n.spatialops.llc/webhook/flightdeck-push",
            n8n_billing_url="https://n8n.spatialops.llc/webhook/billing-checkout-portal",
            n8n_allowed_hosts="",
        )
        res = readiness.audit_n8n_webhook_domains(
            tmp_path,
            n8n_webhook_url="https://n8n.spatialops.llc/webhook/stripe-billing-webhook",
            env={},
        )
        assert res["passed"] is True
        assert res["allowlist_source"] == "default"
        assert res["effective_allowed_hosts"] == ["n8n.spatialops.llc"]
        assert res["invalid_allowlist_hosts"] == []
        assert res["mismatches"] == []
        assert res["diagnostic"] == ""
        assert len(res["checked_urls"]) == 4
        assert all(item["status"] == "PASS" and item["host"] == "n8n.spatialops.llc" for item in res["checked_urls"])

    def test_explicit_allowlist_override_passes_when_all_hosts_match(self, tmp_path: pathlib.Path) -> None:
        _write_readiness_fixture(tmp_path)
        env = {
            "N8N_WEBHOOK_ALLOWED_HOSTS": "hooks.partner.example, n8n.staging.example",
            "N8N_BASE_URL": "https://hooks.partner.example",
            "N8N_PUSH_WEBHOOK_URL": "https://hooks.partner.example/webhook/push",
            "N8N_BILLING_CHECKOUT_PORTAL_URL": "https://n8n.staging.example/webhook/billing",
        }
        res = readiness.audit_n8n_webhook_domains(
            tmp_path,
            n8n_webhook_url="https://n8n.staging.example/",
            env=env,
        )
        assert res["passed"] is True
        assert res["allowlist_source"] == "configured"
        assert res["effective_allowed_hosts"] == ["hooks.partner.example", "n8n.staging.example"]
        assert res["mismatches"] == []
        assert res["diagnostic"] == ""

    @pytest.mark.parametrize(
        ("env_key", "bad_url"),
        [
            ("N8N_BASE_URL", "https://n8n.defiantfungi.com"),
            ("N8N_PUSH_WEBHOOK_URL", "https://n8n.defiantfungi.com/webhook/flightdeck-push"),
            ("N8N_BILLING_CHECKOUT_PORTAL_URL", "https://n8n.defiantfungi.com/webhook/billing-portal"),
            ("N8N_WEBHOOK_URL", "https://n8n.defiantfungi.com/webhook/stripe-billing-webhook"),
            ("WEBHOOK_URL", "https://n8n.defiantfungi.com/"),
        ],
    )
    def test_fail_closed_on_non_allowlisted_host_env_vars(
        self,
        tmp_path: pathlib.Path,
        env_key: str,
        bad_url: str,
    ) -> None:
        _write_readiness_fixture(tmp_path)
        res = readiness.audit_n8n_webhook_domains(tmp_path, env={env_key: bad_url})
        assert res["passed"] is False
        assert res["effective_allowed_hosts"] == ["n8n.spatialops.llc"]
        assert any(
            m["key"] == env_key
            and m["host"] == "n8n.defiantfungi.com"
            and m["reason"] == "host_not_allowlisted"
            for m in res["mismatches"]
        )
        assert "n8n.defiantfungi.com" in res["diagnostic"]
        assert "n8n.spatialops.llc" in res["diagnostic"]

    def test_cli_flag_n8n_webhook_url_fails_closed_on_legacy_domain(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _write_readiness_fixture(tmp_path)
        for key in (
            "N8N_BASE_URL",
            "N8N_PUSH_WEBHOOK_URL",
            "N8N_BILLING_CHECKOUT_PORTAL_URL",
            "N8N_WEBHOOK_ALLOWED_HOSTS",
            "N8N_WEBHOOK_URL",
            "WEBHOOK_URL",
        ):
            monkeypatch.delenv(key, raising=False)

        rc_json = readiness.main(
            [
                "--repo-root",
                str(tmp_path),
                "--skip-static",
                "--json",
                "--n8n-webhook-url",
                "https://n8n.defiantfungi.com/webhook/stripe-billing-webhook",
            ]
        )
        out_json = capsys.readouterr().out
        assert rc_json == 1
        payload = json.loads(out_json)
        assert payload["overall_passed"] is False
        n8n = payload["n8n_webhook_domains"]
        assert n8n["passed"] is False
        assert n8n["mismatches"] == [
            {
                "key": "WEBHOOK_URL",
                "host": "n8n.defiantfungi.com",
                "reason": "host_not_allowlisted",
            }
        ]

        rc_text = readiness.main(
            [
                "--repo-root",
                str(tmp_path),
                "--skip-static",
                "--n8n-webhook-url",
                "https://n8n.defiantfungi.com/webhook/stripe-billing-webhook",
            ]
        )
        out_text = capsys.readouterr().out
        assert rc_text == 1
        assert "n8n Webhook Domain Alignment: FAIL" in out_text
        assert "WEBHOOK_URL -> n8n.defiantfungi.com" in out_text

    @pytest.mark.parametrize(
        "bad_allowlist",
        [
            "*.spatialops.llc",
            "127.0.0.1",
            "localhost",
            "10.0.0.5",
            "::1",
            "host.docker.internal",
            "n8n.internal",
            "n8n.local",
        ],
    )
    def test_rejects_wildcards_and_private_or_loopback_allowlist_entries(
        self,
        tmp_path: pathlib.Path,
        bad_allowlist: str,
    ) -> None:
        _write_readiness_fixture(tmp_path, n8n_base_url="")
        res = readiness.audit_n8n_webhook_domains(
            tmp_path,
            env={"N8N_WEBHOOK_ALLOWED_HOSTS": bad_allowlist},
        )
        assert res["passed"] is False
        assert bad_allowlist in res["invalid_allowlist_hosts"]
        assert res["effective_allowed_hosts"] == []

    def test_rejects_non_https_and_private_ip_urls(self, tmp_path: pathlib.Path) -> None:
        _write_readiness_fixture(tmp_path, n8n_base_url="")
        res = readiness.audit_n8n_webhook_domains(
            tmp_path,
            env={
                "N8N_BASE_URL": "http://n8n.spatialops.llc",
                "N8N_PUSH_WEBHOOK_URL": "https://127.0.0.1/webhook/push",
            },
        )
        assert res["passed"] is False
        reasons = {m["key"]: m["reason"] for m in res["mismatches"]}
        assert reasons["N8N_BASE_URL"] == "non_https_scheme"
        assert reasons["N8N_PUSH_WEBHOOK_URL"] == "disallowed_host"

    def test_secret_hygiene_never_leaks_credentials_queries_or_tokens(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _write_readiness_fixture(tmp_path, n8n_base_url="")
        secret_user = "LEAK_USER_SENTINEL_111"
        secret_pass = "LEAK_PASS_SENTINEL_222"
        secret_query = "LEAK_QUERY_TOKEN_333"
        secret_path = "LEAK_PATH_SEGMENT_444"
        secret_env = "LEAK_ENV_TOKEN_555"

        monkeypatch.setenv("N8N_WEBHOOK_TOKEN", secret_env)
        monkeypatch.setenv("N8N_INTERNAL_SERVICE_TOKEN", secret_env)
        monkeypatch.setenv(
            "N8N_PUSH_WEBHOOK_URL",
            f"https://{secret_user}:{secret_pass}@n8n.defiantfungi.com/{secret_path}?token={secret_query}",
        )
        monkeypatch.delenv("N8N_BASE_URL", raising=False)
        monkeypatch.delenv("N8N_BILLING_CHECKOUT_PORTAL_URL", raising=False)
        monkeypatch.delenv("N8N_WEBHOOK_ALLOWED_HOSTS", raising=False)
        monkeypatch.delenv("N8N_WEBHOOK_URL", raising=False)
        monkeypatch.delenv("WEBHOOK_URL", raising=False)

        cli_url = f"https://n8n.defiantfungi.com/{secret_path}?api_key={secret_query}"
        for extra_args in ([], ["--json"]):
            rc = readiness.main(
                [
                    "--repo-root",
                    str(tmp_path),
                    "--skip-static",
                    "--n8n-webhook-url",
                    cli_url,
                    *extra_args,
                ]
            )
            out = capsys.readouterr().out
            assert rc == 1
            assert "n8n.defiantfungi.com" in out
            for sentinel in (secret_user, secret_pass, secret_query, secret_path, secret_env):
                assert sentinel not in out

    def test_real_repo_compose_and_dotenv_align_on_canonical_n8n_host(self) -> None:
        res = readiness.audit_n8n_webhook_domains(REPO_ROOT, env={})
        assert res["passed"] is True
        assert res["allowlist_source"] == "default"
        assert res["effective_allowed_hosts"] == ["n8n.spatialops.llc"]
        assert res["mismatches"] == []
        assert any(
            item["key"] == "N8N_BASE_URL"
            and item["host"] == "n8n.spatialops.llc"
            and item["status"] == "PASS"
            for item in res["checked_urls"]
        )

        dotenv_text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        assert "N8N_BASE_URL=https://n8n.spatialops.llc" in dotenv_text
        assert "N8N_WEBHOOK_ALLOWED_HOSTS=" in dotenv_text
        assert "n8n.spatialops.llc" in dotenv_text
