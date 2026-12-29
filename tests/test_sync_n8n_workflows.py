"""Tests for credential-preserving n8n workflow sync and opt-in live parity drift check."""
from __future__ import annotations

import json
import pathlib
import sys
import urllib.error
import urllib.request
from typing import Any

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_n8n_drift  # noqa: E402
import sync_n8n_workflows  # noqa: E402


def _write_wf(directory: pathlib.Path, filename: str, wf: dict[str, Any]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / filename).write_text(json.dumps(wf, indent=2), encoding="utf-8")


def test_merge_credentials_from_live_preserves_creds_without_mutating_inputs() -> None:
    local_wf = {
        "id": "wf123",
        "name": "WF_00_Intake_Router",
        "nodes": [
            {"name": "Google Drive", "type": "n8n-nodes-base.googleDrive", "parameters": {"resource": "file"}},
            {"name": "Guard Code", "type": "n8n-nodes-base.code", "parameters": {"jsCode": "return $input.all();"}},
        ],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }
    live_wf = {
        "id": "wf123",
        "name": "WF_00_Intake_Router",
        "nodes": [
            {
                "name": "Google Drive",
                "type": "n8n-nodes-base.googleDrive",
                "parameters": {"resource": "old"},
                "credentials": {"googleDriveOAuth2Api": {"id": "cred-123", "name": "Live Drive"}},
            },
            {"name": "Guard Code", "type": "n8n-nodes-base.code", "parameters": {"jsCode": "return [];"}},
        ],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }

    merged = sync_n8n_workflows.merge_credentials_from_live(local_wf, live_wf)
    assert merged["nodes"][0]["credentials"] == {"googleDriveOAuth2Api": {"id": "cred-123", "name": "Live Drive"}}
    assert merged["nodes"][0]["parameters"] == {"resource": "file"}
    assert merged["nodes"][1]["parameters"] == {"jsCode": "return $input.all();"}
    assert "credentials" not in local_wf["nodes"][0]


def test_compute_workflow_drift_ignores_credentials_and_detects_real_drift() -> None:
    local_wf = {
        "id": "wf1",
        "name": "WF_Test",
        "nodes": [{"name": "A", "type": "n8n-nodes-base.httpRequest", "parameters": {"url": "http://example"}}],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }
    live_same = {
        "id": "wf1",
        "name": "WF_Test",
        "nodes": [
            {
                "name": "A",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {"url": "http://example"},
                "credentials": {"httpHeaderAuth": {"id": "live-key", "name": "Key"}},
            }
        ],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC", "saveManualExecutions": True},
    }
    assert sync_n8n_workflows.compute_workflow_drift(local_wf, live_same) == []

    live_drifted = {
        "id": "wf1",
        "name": "WF_Test",
        "nodes": [{"name": "A", "type": "n8n-nodes-base.httpRequest", "parameters": {"url": "http://old"}}],
        "connections": {"A": {"main": [[]]}},
        "settings": {},
    }
    drift = sync_n8n_workflows.compute_workflow_drift(local_wf, live_drifted)
    assert "nodes differ" in drift
    assert "connections differ" in drift
    assert "settings differ" in drift


def test_sync_workflows_dry_run_and_apply_preserve_live_credentials(tmp_path: pathlib.Path) -> None:
    _write_wf(
        tmp_path,
        "wf1.json",
        {
            "id": "wf1",
            "name": "WF_One",
            "nodes": [{"name": "Drive", "type": "n8n-nodes-base.googleDrive", "parameters": {"v": 2}}],
            "connections": {},
            "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
        },
    )
    _write_wf(
        tmp_path,
        "wf2.json",
        {
            "id": "wf2",
            "name": "WF_Two",
            "nodes": [{"name": "Start", "type": "n8n-nodes-base.webhook", "parameters": {}}],
            "connections": {},
            "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
        },
    )

    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def fake_request(base_url: str, api_key: str, path: str, *, method: str = "GET", payload: dict[str, Any] | None = None, timeout: float = 10.0) -> dict[str, Any]:
        calls.append((method, path, payload))
        if method == "GET" and path == "/api/v1/workflows/wf1":
            return {
                "id": "wf1",
                "name": "WF_One",
                "nodes": [
                    {
                        "name": "Drive",
                        "type": "n8n-nodes-base.googleDrive",
                        "parameters": {"v": 1},
                        "credentials": {"googleDriveOAuth2Api": {"id": "live-drive-id", "name": "Drive"}},
                    }
                ],
                "connections": {},
                "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
            }
        if method == "GET" and path == "/api/v1/workflows/wf2":
            raise urllib.error.HTTPError(base_url + path, 404, "Not Found", {}, None)  # type: ignore[arg-type]
        return {"ok": True}

    dry = sync_n8n_workflows.sync_workflows(tmp_path, base_url="http://n8n.local", api_key="secret", apply=False, request_fn=fake_request)
    assert dry["drifted"] == 1
    assert dry["missing"] == 1
    assert all(method == "GET" for method, _, _ in calls)

    calls.clear()
    applied = sync_n8n_workflows.sync_workflows(tmp_path, base_url="http://n8n.local", api_key="secret", apply=True, request_fn=fake_request)
    assert applied["updated"] == 1
    assert applied["created"] == 1
    put_calls = [(path, payload) for method, path, payload in calls if method == "PUT"]
    assert len(put_calls) == 1
    assert put_calls[0][0] == "/api/v1/workflows/wf1"
    assert put_calls[0][1] is not None
    assert put_calls[0][1]["nodes"][0]["credentials"]["googleDriveOAuth2Api"]["id"] == "live-drive-id"
    assert put_calls[0][1]["nodes"][0]["parameters"] == {"v": 2}
    post_calls = [(path, payload) for method, path, payload in calls if method == "POST"]
    assert len(post_calls) == 1
    assert post_calls[0][0] == "/api/v1/workflows"


def test_check_live_n8n_parity_reports_drift_and_passes_when_synced(tmp_path: pathlib.Path) -> None:
    wf = {
        "id": "wf1",
        "name": "WF_One",
        "nodes": [{"name": "A", "type": "n8n-nodes-base.webhook", "parameters": {"path": "new"}}],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }
    _write_wf(tmp_path, "wf1.json", wf)

    findings_drifted = check_n8n_drift.check_live_n8n_parity(
        tmp_path,
        base_url="http://n8n.local",
        api_key="secret",
        request_fn=lambda *a, **kw: {**wf, "nodes": [{"name": "A", "type": "n8n-nodes-base.webhook", "parameters": {"path": "old"}}]},
    )
    assert len(findings_drifted) == 1
    assert findings_drifted[0]["rule"] == "live-workflow-drifted"

    findings_ok = check_n8n_drift.check_live_n8n_parity(
        tmp_path,
        base_url="http://n8n.local",
        api_key="secret",
        request_fn=lambda *a, **kw: wf,
    )
    assert findings_ok == []


class _FakeHTTPResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _lower_headers(req: urllib.request.Request) -> dict[str, str]:
    return {k.lower(): v for k, v in req.header_items()}


def test_n8n_request_includes_and_omits_cf_access_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[urllib.request.Request] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float = 10.0) -> _FakeHTTPResponse:
        captured.append(req)
        return _FakeHTTPResponse({"id": "wf1"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    sync_n8n_workflows._n8n_request(
        "https://n8n.spatialops.llc",
        "n8n-api-secret",
        "/api/v1/workflows/wf1",
        cf_access_client_id="cf-client-id-123.access",
        cf_access_client_secret="cf-client-secret-xyz",
    )
    assert len(captured) == 1
    headers = _lower_headers(captured[0])
    assert headers["x-n8n-api-key"] == "n8n-api-secret"
    assert headers["cf-access-client-id"] == "cf-client-id-123.access"
    assert headers["cf-access-client-secret"] == "cf-client-secret-xyz"

    captured.clear()
    sync_n8n_workflows._n8n_request(
        "http://n8n.local",
        "n8n-api-secret",
        "/api/v1/workflows/wf1",
    )
    assert len(captured) == 1
    headers_unset = _lower_headers(captured[0])
    assert headers_unset["x-n8n-api-key"] == "n8n-api-secret"
    assert "cf-access-client-id" not in headers_unset
    assert "cf-access-client-secret" not in headers_unset


def test_sync_n8n_workflows_cli_env_and_flag_override_cf_access_headers(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wf = {
        "id": "wf1",
        "name": "WF_One",
        "nodes": [{"name": "A", "type": "n8n-nodes-base.webhook", "parameters": {"path": "ok"}}],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }
    _write_wf(tmp_path, "wf1.json", wf)

    captured: list[urllib.request.Request] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float = 10.0) -> _FakeHTTPResponse:
        captured.append(req)
        return _FakeHTTPResponse(wf)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    # 1. Unset env + no flags -> CF Access headers omitted
    monkeypatch.delenv("CF_ACCESS_CLIENT_ID", raising=False)
    monkeypatch.delenv("CF_ACCESS_CLIENT_SECRET", raising=False)
    rc = sync_n8n_workflows.main(
        [str(tmp_path), "--base-url", "http://n8n.local", "--api-key", "n8n-key-1"]
    )
    assert rc == 0
    assert len(captured) == 1
    h_unset = _lower_headers(captured[0])
    assert "cf-access-client-id" not in h_unset
    assert "cf-access-client-secret" not in h_unset

    # 2. Env vars set -> CF Access headers sent
    captured.clear()
    monkeypatch.setenv("CF_ACCESS_CLIENT_ID", "env-cf-id.access")
    monkeypatch.setenv("CF_ACCESS_CLIENT_SECRET", "env-cf-secret-super-sensitive")
    rc = sync_n8n_workflows.main(
        [str(tmp_path), "--base-url", "https://n8n.spatialops.llc", "--api-key", "n8n-key-1"]
    )
    assert rc == 0
    assert len(captured) == 1
    h_env = _lower_headers(captured[0])
    assert h_env["cf-access-client-id"] == "env-cf-id.access"
    assert h_env["cf-access-client-secret"] == "env-cf-secret-super-sensitive"

    # 3. CLI flags override env vars
    captured.clear()
    rc = sync_n8n_workflows.main(
        [
            str(tmp_path),
            "--base-url",
            "https://n8n.spatialops.llc",
            "--api-key",
            "n8n-key-1",
            "--cf-access-client-id",
            "cli-cf-id.access",
            "--cf-access-client-secret",
            "cli-cf-secret-super-sensitive",
        ]
    )
    assert rc == 0
    assert len(captured) == 1
    h_cli = _lower_headers(captured[0])
    assert h_cli["cf-access-client-id"] == "cli-cf-id.access"
    assert h_cli["cf-access-client-secret"] == "cli-cf-secret-super-sensitive"

    # Secrets must never appear in stdout/stderr
    out = capsys.readouterr()
    combined = out.out + out.err
    for secret in (
        "env-cf-id.access",
        "env-cf-secret-super-sensitive",
        "cli-cf-id.access",
        "cli-cf-secret-super-sensitive",
        "n8n-key-1",
    ):
        assert secret not in combined


def test_check_n8n_drift_live_url_cf_access_headers_and_omission(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wf = {
        "id": "wf1",
        "name": "WF_One",
        "nodes": [{"name": "A", "type": "n8n-nodes-base.webhook", "parameters": {"path": "ok"}}],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }
    _write_wf(tmp_path, "wf1.json", wf)

    captured: list[urllib.request.Request] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float = 10.0) -> _FakeHTTPResponse:
        captured.append(req)
        return _FakeHTTPResponse(wf)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(check_n8n_drift, "check_n8n_directory", lambda *a, **kw: [])

    # 1. Unset -> headers omitted
    monkeypatch.delenv("CF_ACCESS_CLIENT_ID", raising=False)
    monkeypatch.delenv("CF_ACCESS_CLIENT_SECRET", raising=False)
    rc = check_n8n_drift.main(
        [str(tmp_path), "--live-url", "http://n8n.local", "--live-api-key", "n8n-live-key"]
    )
    assert rc == 0
    assert len(captured) == 1
    h_unset = _lower_headers(captured[0])
    assert "cf-access-client-id" not in h_unset
    assert "cf-access-client-secret" not in h_unset

    # 2. Env vars -> headers included
    captured.clear()
    monkeypatch.setenv("CF_ACCESS_CLIENT_ID", "drift-env-id.access")
    monkeypatch.setenv("CF_ACCESS_CLIENT_SECRET", "drift-env-secret-999")
    rc = check_n8n_drift.main(
        [str(tmp_path), "--live-url", "https://n8n.spatialops.llc", "--live-api-key", "n8n-live-key"]
    )
    assert rc == 0
    assert len(captured) == 1
    h_env = _lower_headers(captured[0])
    assert h_env["cf-access-client-id"] == "drift-env-id.access"
    assert h_env["cf-access-client-secret"] == "drift-env-secret-999"

    # 3. CLI flags override env vars
    captured.clear()
    rc = check_n8n_drift.main(
        [
            str(tmp_path),
            "--live-url",
            "https://n8n.spatialops.llc",
            "--live-api-key",
            "n8n-live-key",
            "--cf-access-client-id",
            "drift-cli-id.access",
            "--cf-access-client-secret",
            "drift-cli-secret-888",
        ]
    )
    assert rc == 0
    assert len(captured) == 1
    h_cli = _lower_headers(captured[0])
    assert h_cli["cf-access-client-id"] == "drift-cli-id.access"
    assert h_cli["cf-access-client-secret"] == "drift-cli-secret-888"

    out = capsys.readouterr()
    combined = out.out + out.err
    for secret in (
        "drift-env-id.access",
        "drift-env-secret-999",
        "drift-cli-id.access",
        "drift-cli-secret-888",
        "n8n-live-key",
    ):
        assert secret not in combined


def test_cf_access_secrets_not_leaked_in_errors_or_dry_run_output(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wf = {
        "id": "wf1",
        "name": "WF_One",
        "nodes": [{"name": "A", "type": "n8n-nodes-base.webhook", "parameters": {"path": "ok"}}],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }
    _write_wf(tmp_path, "wf1.json", wf)

    cf_id = "cf-secret-id-do-not-leak.access"
    cf_secret = "cf-secret-token-do-not-leak-42"
    api_key = "n8n-api-key-do-not-leak-99"

    def fail_url_error(req: urllib.request.Request, timeout: float = 10.0) -> Any:
        raise urllib.error.URLError(
            f"connection rejected for id={cf_id} secret={cf_secret} key={api_key}"
        )

    monkeypatch.setattr(urllib.request, "urlopen", fail_url_error)
    monkeypatch.setattr(check_n8n_drift, "check_n8n_directory", lambda *a, **kw: [])

    # sync_n8n_workflows dry-run text and JSON output
    rc_sync = sync_n8n_workflows.main(
        [
            str(tmp_path),
            "--base-url",
            "https://n8n.spatialops.llc",
            "--api-key",
            api_key,
            "--cf-access-client-id",
            cf_id,
            "--cf-access-client-secret",
            cf_secret,
            "--json",
        ]
    )
    assert rc_sync == 1

    # check_n8n_drift --live-url stderr output
    rc_drift = check_n8n_drift.main(
        [
            str(tmp_path),
            "--live-url",
            "https://n8n.spatialops.llc",
            "--live-api-key",
            api_key,
            "--cf-access-client-id",
            cf_id,
            "--cf-access-client-secret",
            cf_secret,
        ]
    )
    assert rc_drift == 1

    # HTTPError (e.g. 403 from Cloudflare Access)
    def fail_http_error(req: urllib.request.Request, timeout: float = 10.0) -> Any:
        raise urllib.error.HTTPError(
            req.full_url, 403, f"Forbidden ({cf_secret})", {}, None  # type: ignore[arg-type]
        )

    monkeypatch.setattr(urllib.request, "urlopen", fail_http_error)
    rc_http = sync_n8n_workflows.main(
        [
            str(tmp_path),
            "--base-url",
            "https://n8n.spatialops.llc",
            "--api-key",
            api_key,
            "--cf-access-client-id",
            cf_id,
            "--cf-access-client-secret",
            cf_secret,
        ]
    )
    assert rc_http == 1

    out = capsys.readouterr()
    combined = out.out + out.err
    assert cf_id not in combined
    assert cf_secret not in combined
    assert api_key not in combined
    assert "[REDACTED]" in combined
