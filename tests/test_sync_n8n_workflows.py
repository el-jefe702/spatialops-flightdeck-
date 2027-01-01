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
    assert len(captured) >= 1
    for req in captured:
        h_unset = _lower_headers(req)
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
    assert len(captured) >= 1
    for req in captured:
        h_env = _lower_headers(req)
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
    assert len(captured) >= 1
    for req in captured:
        h_cli = _lower_headers(req)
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
    assert len(captured) >= 1
    for req in captured:
        h_unset = _lower_headers(req)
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
    assert len(captured) >= 1
    for req in captured:
        h_env = _lower_headers(req)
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
    assert len(captured) >= 1
    for req in captured:
        h_cli = _lower_headers(req)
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


def test_sync_workflows_refuses_post_on_id_mismatch_and_duplicate_name(tmp_path: pathlib.Path) -> None:
    _write_wf(
        tmp_path,
        "WF_Billing_Checkout_Portal.json",
        {
            "id": "placeholder_checkout_id",
            "name": "WF_Billing_Checkout_Portal",
            "nodes": [{"name": "Start", "type": "n8n-nodes-base.webhook", "parameters": {}}],
            "connections": {},
            "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
        },
    )
    _write_wf(
        tmp_path,
        "WF_Billing_Dunning.json",
        {
            "id": "placeholder_dunning_id",
            "name": "WF_Billing_Dunning",
            "nodes": [{"name": "Start", "type": "n8n-nodes-base.executeWorkflowTrigger", "parameters": {}}],
            "connections": {},
            "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
        },
    )

    calls: list[tuple[str, str]] = []

    def fake_request(
        base_url: str,
        api_key: str,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        calls.append((method, path))
        if method == "GET" and path == "/api/v1/workflows":
            return {
                "data": [
                    {"id": "CMBEj0ILCA4a8fL6", "name": "WF_Billing_Checkout_Portal"},
                    {"id": "r8ELpiTC8ZCc8KyA", "name": "WF_Billing_Dunning"},
                ],
                "nextCursor": "page-2",
            }
        if method == "GET" and path == "/api/v1/workflows?cursor=page-2":
            return {
                "data": [
                    {"id": "XdW5NKkJC9CkawkE", "name": "WF_Billing_Dunning"},
                    {"id": "archived123", "name": "WF_Billing_Checkout_Portal", "isArchived": True},
                ],
                "nextCursor": None,
            }
        raise AssertionError(f"Unexpected request: {method} {path}")

    report = sync_n8n_workflows.sync_workflows(
        tmp_path,
        base_url="https://n8n.defiantfungi.com",
        api_key="secret",
        apply=True,
        request_fn=fake_request,
    )

    assert report["created"] == 0
    assert report["id_mismatch"] == 1
    assert report["duplicate_name"] == 1
    assert report["errors"] == 2
    assert not any(method == "POST" for method, _ in calls)

    by_name = {wf["name"]: wf for wf in report["workflows"]}
    assert by_name["WF_Billing_Checkout_Portal"]["status"] == "id_mismatch"
    assert "CMBEj0ILCA4a8fL6" in by_name["WF_Billing_Checkout_Portal"]["reasons"][0]
    assert by_name["WF_Billing_Dunning"]["status"] == "duplicate_name"
    assert "r8ELpiTC8ZCc8KyA" in by_name["WF_Billing_Dunning"]["reasons"][0]
    assert "XdW5NKkJC9CkawkE" in by_name["WF_Billing_Dunning"]["reasons"][0]


def test_sync_workflows_blocks_put_when_execute_workflow_target_is_unknown(tmp_path: pathlib.Path) -> None:
    _write_wf(
        tmp_path,
        "WF_03_Rev_Invoicer.json",
        {
            "id": "OG1VuU1FG25wg9hy",
            "name": "WF_03_Rev_Invoicer",
            "nodes": [
                {
                    "name": "Invoke WF_Billing_Checkout_Portal",
                    "type": "n8n-nodes-base.executeWorkflow",
                    "parameters": {
                        "source": "database",
                        "workflowId": {"__rl": True, "mode": "id", "value": "unknownPlaceholderId"},
                    },
                }
            ],
            "connections": {},
            "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
        },
    )
    _write_wf(
        tmp_path,
        "WF_String_Ref.json",
        {
            "id": "wfStringRef1",
            "name": "WF_String_Ref",
            "nodes": [
                {
                    "name": "Invoke String Target",
                    "type": "n8n-nodes-base.executeWorkflow",
                    "parameters": {
                        "source": "database",
                        "workflowId": "missingStringId",
                    },
                }
            ],
            "connections": {},
            "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
        },
    )

    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def fake_request(
        base_url: str,
        api_key: str,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        calls.append((method, path, payload))
        if method == "GET" and path == "/api/v1/workflows":
            return {
                "data": [
                    {
                        "id": "OG1VuU1FG25wg9hy",
                        "name": "WF_03_Rev_Invoicer",
                        "nodes": [
                            {
                                "name": "Invoke WF_Billing_Checkout_Portal",
                                "type": "n8n-nodes-base.executeWorkflow",
                                "parameters": {
                                    "source": "database",
                                    "workflowId": {"__rl": True, "mode": "id", "value": "CMBEj0ILCA4a8fL6"},
                                },
                            }
                        ],
                        "connections": {},
                        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
                    },
                    {
                        "id": "wfStringRef1",
                        "name": "WF_String_Ref",
                        "nodes": [],
                        "connections": {},
                        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
                    },
                    {
                        "id": "CMBEj0ILCA4a8fL6",
                        "name": "WF_Billing_Checkout_Portal",
                        "nodes": [],
                        "connections": {},
                        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
                    },
                ]
            }
        raise AssertionError(f"Unexpected request: {method} {path}")

    blocked = sync_n8n_workflows.sync_workflows(
        tmp_path,
        base_url="https://n8n.defiantfungi.com",
        api_key="secret",
        apply=True,
        request_fn=fake_request,
    )
    assert blocked["updated"] == 0
    assert blocked["invalid_reference"] == 2
    assert blocked["errors"] == 2
    assert not any(method == "PUT" for method, _, _ in calls)
    by_id = {wf["id"]: wf for wf in blocked["workflows"]}
    assert by_id["OG1VuU1FG25wg9hy"]["status"] == "invalid_reference"
    assert "unknownPlaceholderId" in by_id["OG1VuU1FG25wg9hy"]["reasons"][0]
    assert by_id["wfStringRef1"]["status"] == "invalid_reference"
    assert "missingStringId" in by_id["wfStringRef1"]["reasons"][0]

    # Updating target to a live ID in the index allows PUT and preserves credentials
    _write_wf(
        tmp_path,
        "WF_03_Rev_Invoicer.json",
        {
            "id": "OG1VuU1FG25wg9hy",
            "name": "WF_03_Rev_Invoicer",
            "nodes": [
                {
                    "name": "Invoke WF_Billing_Checkout_Portal",
                    "type": "n8n-nodes-base.executeWorkflow",
                    "parameters": {
                        "source": "database",
                        "workflowId": {"__rl": True, "mode": "id", "value": "CMBEj0ILCA4a8fL6"},
                    },
                },
                {
                    "name": "New Node",
                    "type": "n8n-nodes-base.noOp",
                    "parameters": {},
                },
            ],
            "connections": {},
            "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
        },
    )

    put_calls: list[tuple[str, dict[str, Any] | None]] = []

    def fake_request_valid(
        base_url: str,
        api_key: str,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        if method == "PUT":
            put_calls.append((path, payload))
            return {"ok": True}
        return fake_request(base_url, api_key, path, method=method, payload=payload, timeout=timeout)

    ok_report = sync_n8n_workflows.sync_workflows(
        tmp_path,
        base_url="https://n8n.defiantfungi.com",
        api_key="secret",
        apply=True,
        workflow_ids={"OG1VuU1FG25wg9hy"},
        request_fn=fake_request_valid,
    )
    assert ok_report["updated"] == 1
    assert ok_report["errors"] == 0
    assert len(put_calls) == 1
    assert put_calls[0][0] == "/api/v1/workflows/OG1VuU1FG25wg9hy"


def test_sync_workflows_reports_duplicate_active_live_names_for_existing_id_in_dry_run_and_apply(
    tmp_path: pathlib.Path,
) -> None:
    dunning_wf = {
        "id": "r8ELpiTC8ZCc8KyA",
        "name": "WF_Billing_Dunning",
        "nodes": [{"name": "Start", "type": "n8n-nodes-base.executeWorkflowTrigger", "parameters": {}}],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }
    _write_wf(tmp_path, "WF_Billing_Dunning.json", dunning_wf)

    calls: list[tuple[str, str]] = []

    def fake_request_dup(
        base_url: str,
        api_key: str,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        calls.append((method, path))
        if method == "GET" and path == "/api/v1/workflows":
            return {
                "data": [
                    {**dunning_wf, "active": True},
                    {
                        "id": "XdW5NKkJC9CkawkE",
                        "name": "WF_Billing_Dunning",
                        "active": True,
                        "nodes": [],
                        "connections": {},
                        "settings": {},
                    },
                ],
                "nextCursor": None,
            }
        raise AssertionError(f"Unexpected request: {method} {path}")

    for apply_mode in (False, True):
        calls.clear()
        report = sync_n8n_workflows.sync_workflows(
            tmp_path,
            base_url="https://n8n.defiantfungi.com",
            api_key="secret",
            apply=apply_mode,
            request_fn=fake_request_dup,
        )
        assert report["mode"] == ("apply" if apply_mode else "dry-run")
        assert report["duplicate_name"] == 1
        assert report["errors"] == 1
        assert report["in_sync"] == 0
        assert report["updated"] == 0
        assert not any(method in ("PUT", "POST") for method, _ in calls)
        wf_entry = report["workflows"][0]
        assert wf_entry["id"] == "r8ELpiTC8ZCc8KyA"
        assert wf_entry["status"] == "duplicate_name"
        assert "r8ELpiTC8ZCc8KyA" in wf_entry["reasons"][0]
        assert "XdW5NKkJC9CkawkE" in wf_entry["reasons"][0]

    # Once the duplicate is deactivated (active=False) or archived (isArchived=True), sync succeeds
    for dup_flags in ({"active": False}, {"active": True, "isArchived": True}):
        def fake_request_clean(
            base_url: str,
            api_key: str,
            path: str,
            *,
            method: str = "GET",
            payload: dict[str, Any] | None = None,
            timeout: float = 10.0,
            _flags: dict[str, Any] = dup_flags,
        ) -> dict[str, Any]:
            if method == "GET" and path == "/api/v1/workflows":
                return {
                    "data": [
                        {**dunning_wf, "active": True},
                        {
                            "id": "XdW5NKkJC9CkawkE",
                            "name": "WF_Billing_Dunning",
                            "nodes": [],
                            "connections": {},
                            "settings": {},
                            **_flags,
                        },
                    ],
                    "nextCursor": None,
                }
            raise AssertionError(f"Unexpected request: {method} {path}")

        clean_report = sync_n8n_workflows.sync_workflows(
            tmp_path,
            base_url="https://n8n.defiantfungi.com",
            api_key="secret",
            apply=False,
            request_fn=fake_request_clean,
        )
        assert clean_report["duplicate_name"] == 0
        assert clean_report["errors"] == 0
        assert clean_report["in_sync"] == 1


def test_validate_credential_bindings_flags_missing_and_orphaned_and_passes_clean() -> None:
    broken_wf = {
        "id": "wf-broken",
        "name": "WF_Broken_Creds",
        "nodes": [
            {
                "name": "Check Qdrant 768-D Collection",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {
                    "url": "http://qdrant:6333/collections/kb",
                    "authentication": "genericCredentialType",
                    "genericAuthType": "httpHeaderAuth",
                },
            },
            {
                "name": "Stripe Billing Call",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {
                    "url": "https://api.stripe.com/v1/customers",
                    "authentication": "predefinedCredentialType",
                    "nodeCredentialType": "stripeApi",
                },
                "credentials": {},
            },
            {
                "name": "Protected Webhook",
                "type": "n8n-nodes-base.webhook",
                "parameters": {"path": "secure-hook", "authentication": "headerAuth"},
                "credentials": {"httpHeaderAuth": {}},
            },
            {
                "name": "Check Ollama (Sablier)",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {"url": "http://ollama:11434/api/tags"},
                "credentials": {"httpHeaderAuth": {"id": "cred-orphan-1", "name": "Orphan"}},
            },
            {
                "name": "Unauth HTTP Tool",
                "type": "n8n-nodes-base.httpRequestTool",
                "parameters": {"url": "http://example.local", "authentication": "none"},
                "credentials": {"httpHeaderAuth": {"id": "cred-orphan-2", "name": "Orphan Tool"}},
            },
        ],
    }

    issues = sync_n8n_workflows.validate_credential_bindings(broken_wf)
    assert len(issues) == 5
    joined = "\n".join(issues)
    assert "Check Qdrant 768-D Collection" in joined
    assert "genericCredentialType" in joined
    assert "httpHeaderAuth" in joined
    assert "Stripe Billing Call" in joined
    assert "predefinedCredentialType" in joined
    assert "stripeApi" in joined
    assert "Protected Webhook" in joined
    assert "headerAuth" in joined
    assert "Check Ollama (Sablier)" in joined
    assert "orphaned" in joined
    assert "Unauth HTTP Tool" in joined

    clean_wf = {
        "id": "wf-clean",
        "name": "WF_Clean_Creds",
        "nodes": [
            {
                "name": "Check Qdrant 768-D Collection",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {
                    "url": "http://qdrant:6333/collections/kb",
                    "authentication": "genericCredentialType",
                    "genericAuthType": "httpHeaderAuth",
                },
                "credentials": {"httpHeaderAuth": {"id": "cred-ok-1", "name": "Header Auth"}},
            },
            {
                "name": "Stripe Billing Call",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {
                    "url": "https://api.stripe.com/v1/customers",
                    "authentication": "predefinedCredentialType",
                    "nodeCredentialType": "stripeApi",
                },
                "credentials": {"stripeApi": {"id": "cred-ok-2", "name": "Stripe"}},
            },
            {
                "name": "Protected Webhook",
                "type": "n8n-nodes-base.webhook",
                "parameters": {"path": "secure-hook", "authentication": "headerAuth"},
                "credentials": {"httpHeaderAuth": {"id": "cred-ok-3", "name": "Webhook Auth"}},
            },
            {
                "name": "Check Ollama (Sablier)",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {"url": "http://ollama:11434/api/tags"},
            },
            {
                "name": "Public Health Check",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {"url": "http://flightdeck:8000/health", "authentication": "none"},
            },
            {
                "name": "Google Drive",
                "type": "n8n-nodes-base.googleDrive",
                "parameters": {"resource": "file"},
                "credentials": {"googleDriveOAuth2Api": {"id": "cred-ok-4", "name": "Drive"}},
            },
        ],
    }
    assert sync_n8n_workflows.validate_credential_bindings(clean_wf) == []


def test_merge_credentials_from_live_strips_orphaned_http_credentials() -> None:
    local_wf = {
        "id": "wf-strip",
        "name": "WF_Strip_Orphan",
        "nodes": [
            {
                "name": "Check Ollama (Sablier)",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {"url": "http://ollama:11434/api/tags"},
            },
            {
                "name": "Public Ping",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {"url": "http://example.local", "authentication": "none"},
            },
            {
                "name": "Check Qdrant",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {
                    "url": "http://qdrant:6333/collections/kb",
                    "authentication": "genericCredentialType",
                    "genericAuthType": "httpHeaderAuth",
                },
            },
            {
                "name": "Google Drive",
                "type": "n8n-nodes-base.googleDrive",
                "parameters": {"resource": "file"},
            },
        ],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }
    live_wf = {
        **local_wf,
        "nodes": [
            {
                **local_wf["nodes"][0],
                "credentials": {"httpHeaderAuth": {"id": "cred-orphan-1", "name": "Orphan"}},
            },
            {
                **local_wf["nodes"][1],
                "credentials": {"httpHeaderAuth": {"id": "cred-orphan-2", "name": "Orphan None"}},
            },
            {
                **local_wf["nodes"][2],
                "credentials": {"httpHeaderAuth": {"id": "cred-valid-1", "name": "Header Auth"}},
            },
            {
                **local_wf["nodes"][3],
                "credentials": {"googleDriveOAuth2Api": {"id": "cred-drive-1", "name": "Drive"}},
            },
        ],
    }

    merged = sync_n8n_workflows.merge_credentials_from_live(local_wf, live_wf)
    by_name = {n["name"]: n for n in merged["nodes"]}
    assert "credentials" not in by_name["Check Ollama (Sablier)"]
    assert "credentials" not in by_name["Public Ping"]
    assert by_name["Check Qdrant"]["credentials"]["httpHeaderAuth"]["id"] == "cred-valid-1"
    assert by_name["Google Drive"]["credentials"]["googleDriveOAuth2Api"]["id"] == "cred-drive-1"
    assert sync_n8n_workflows.validate_credential_bindings(merged) == []
    # Live input must remain unmutated
    assert "credentials" in live_wf["nodes"][0]


def test_sync_workflows_flags_missing_credentials_with_zero_structural_drift_and_blocks_apply(
    tmp_path: pathlib.Path,
) -> None:
    local_wf = {
        "id": "wf-preflight",
        "name": "Automated Pipeline Checks (Pre-Flight Gate)",
        "nodes": [
            {
                "name": "Check Qdrant 768-D Collection",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {
                    "url": "http://qdrant:6333/collections/kb",
                    "authentication": "genericCredentialType",
                    "genericAuthType": "httpHeaderAuth",
                },
            },
            {
                "name": "Stripe Health",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {
                    "url": "https://api.stripe.com/v1/balance",
                    "authentication": "predefinedCredentialType",
                    "nodeCredentialType": "stripeApi",
                },
            },
            {
                "name": "Inbound Hook",
                "type": "n8n-nodes-base.webhook",
                "parameters": {"path": "preflight", "authentication": "headerAuth"},
            },
        ],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }
    _write_wf(tmp_path, "preflight.json", local_wf)

    # Live workflow is structurally identical (zero structural drift), but missing all 3 credentials
    live_wf = json.loads(json.dumps(local_wf))
    assert sync_n8n_workflows.compute_workflow_drift(local_wf, live_wf) == []

    calls: list[tuple[str, str]] = []

    def fake_request(
        base_url: str,
        api_key: str,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        calls.append((method, path))
        if method == "GET" and path == "/api/v1/workflows":
            return {"data": [live_wf], "nextCursor": None}
        raise AssertionError(f"Unexpected request: {method} {path}")

    for apply_mode in (False, True):
        calls.clear()
        report = sync_n8n_workflows.sync_workflows(
            tmp_path,
            base_url="http://n8n.local",
            api_key="secret",
            apply=apply_mode,
            request_fn=fake_request,
        )
        assert report["in_sync"] == 0
        assert report["updated"] == 0
        assert report["invalid_credentials"] == 1
        assert report["errors"] == 1
        assert not any(method == "PUT" for method, _ in calls)
        wf_entry = report["workflows"][0]
        assert wf_entry["status"] == "invalid_credentials"
        joined = "\n".join(wf_entry["reasons"])
        assert "Check Qdrant 768-D Collection" in joined
        assert "Stripe Health" in joined
        assert "Inbound Hook" in joined


def test_sync_workflows_orphaned_http_credentials_dry_run_and_apply_strip(
    tmp_path: pathlib.Path,
) -> None:
    local_wf = {
        "id": "wf-router",
        "name": "SpatialOps FlightDeck Telegram Router",
        "nodes": [
            {
                "name": "Check Ollama (Sablier)",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {"url": "http://ollama:11434/api/tags"},
            },
            {
                "name": "Public Status",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {"url": "http://flightdeck:8000/health", "authentication": "none"},
            },
            {
                "name": "Authenticated FlightDeck Call",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {
                    "url": "http://flightdeck:8000/api/status",
                    "authentication": "genericCredentialType",
                    "genericAuthType": "httpHeaderAuth",
                },
            },
        ],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }
    _write_wf(tmp_path, "router.json", local_wf)

    live_wf = {
        **local_wf,
        "nodes": [
            {
                **local_wf["nodes"][0],
                "credentials": {"httpHeaderAuth": {"id": "cred-orphan-ollama", "name": "Header Auth"}},
            },
            {
                **local_wf["nodes"][1],
                "credentials": {"httpHeaderAuth": {"id": "cred-orphan-status", "name": "Header Auth"}},
            },
            {
                **local_wf["nodes"][2],
                "credentials": {"httpHeaderAuth": {"id": "cred-valid-fd", "name": "Header Auth"}},
            },
        ],
    }
    # Zero structural drift; only orphaned credentials differ
    assert sync_n8n_workflows.compute_workflow_drift(local_wf, live_wf) == []

    put_payloads: list[tuple[str, dict[str, Any] | None]] = []

    def fake_request(
        base_url: str,
        api_key: str,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        if method == "GET" and path == "/api/v1/workflows":
            return {"data": [live_wf], "nextCursor": None}
        if method == "PUT":
            put_payloads.append((path, payload))
            return {"ok": True}
        raise AssertionError(f"Unexpected request: {method} {path}")

    dry = sync_n8n_workflows.sync_workflows(
        tmp_path,
        base_url="http://n8n.local",
        api_key="secret",
        apply=False,
        request_fn=fake_request,
    )
    assert dry["in_sync"] == 0
    assert dry["drifted"] == 1
    assert dry["errors"] == 0
    assert put_payloads == []
    dry_reasons = "\n".join(dry["workflows"][0]["reasons"])
    assert "Check Ollama (Sablier)" in dry_reasons
    assert "Public Status" in dry_reasons
    assert "cred-orphan-ollama" not in dry_reasons

    applied = sync_n8n_workflows.sync_workflows(
        tmp_path,
        base_url="http://n8n.local",
        api_key="secret",
        apply=True,
        request_fn=fake_request,
    )
    assert applied["updated"] == 1
    assert applied["errors"] == 0
    assert len(put_payloads) == 1
    assert put_payloads[0][0] == "/api/v1/workflows/wf-router"
    assert put_payloads[0][1] is not None
    pushed_by_name = {n["name"]: n for n in put_payloads[0][1]["nodes"]}
    assert "credentials" not in pushed_by_name["Check Ollama (Sablier)"]
    assert "credentials" not in pushed_by_name["Public Status"]
    assert pushed_by_name["Authenticated FlightDeck Call"]["credentials"]["httpHeaderAuth"]["id"] == "cred-valid-fd"


def test_sync_workflows_clean_merged_workflow_reports_in_sync(tmp_path: pathlib.Path) -> None:
    local_wf = {
        "id": "wf-clean-sync",
        "name": "WF_Clean_Sync",
        "nodes": [
            {
                "name": "Qdrant Check",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {
                    "url": "http://qdrant:6333/collections/kb",
                    "authentication": "genericCredentialType",
                    "genericAuthType": "httpHeaderAuth",
                },
            },
            {
                "name": "Stripe Call",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {
                    "url": "https://api.stripe.com/v1/charges",
                    "authentication": "predefinedCredentialType",
                    "nodeCredentialType": "stripeApi",
                },
            },
            {
                "name": "Secure Webhook",
                "type": "n8n-nodes-base.webhook",
                "parameters": {"path": "hook", "authentication": "headerAuth"},
            },
            {
                "name": "Ollama Health",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {"url": "http://ollama:11434/api/tags"},
            },
        ],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }
    _write_wf(tmp_path, "clean.json", local_wf)

    live_wf = {
        **local_wf,
        "nodes": [
            {**local_wf["nodes"][0], "credentials": {"httpHeaderAuth": {"id": "c1", "name": "Header"}}},
            {**local_wf["nodes"][1], "credentials": {"stripeApi": {"id": "c2", "name": "Stripe"}}},
            {**local_wf["nodes"][2], "credentials": {"httpHeaderAuth": {"id": "c3", "name": "Hook"}}},
            {**local_wf["nodes"][3]},
        ],
    }

    report = sync_n8n_workflows.sync_workflows(
        tmp_path,
        base_url="http://n8n.local",
        api_key="secret",
        apply=False,
        request_fn=lambda *a, **kw: {"data": [live_wf], "nextCursor": None},
    )
    assert report["in_sync"] == 1
    assert report["drifted"] == 0
    assert report["invalid_credentials"] == 0
    assert report["errors"] == 0


def test_check_live_n8n_parity_surfaces_credential_validation_failures(tmp_path: pathlib.Path) -> None:
    wf_missing = {
        "id": "wf-missing-cred",
        "name": "WF_Missing_Cred",
        "nodes": [
            {
                "name": "Check Qdrant 768-D Collection",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {
                    "url": "http://qdrant:6333/collections/kb",
                    "authentication": "genericCredentialType",
                    "genericAuthType": "httpHeaderAuth",
                },
            }
        ],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }
    wf_orphan = {
        "id": "wf-orphan-cred",
        "name": "WF_Orphan_Cred",
        "nodes": [
            {
                "name": "Check Ollama (Sablier)",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {"url": "http://ollama:11434/api/tags"},
            }
        ],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }
    _write_wf(tmp_path, "missing.json", wf_missing)
    _write_wf(tmp_path, "orphan.json", wf_orphan)

    live_missing = json.loads(json.dumps(wf_missing))
    live_orphan = {
        **wf_orphan,
        "nodes": [
            {
                **wf_orphan["nodes"][0],
                "credentials": {"httpHeaderAuth": {"id": "cred-orphan", "name": "Orphan"}},
            }
        ],
    }

    findings = check_n8n_drift.check_live_n8n_parity(
        tmp_path,
        base_url="http://n8n.local",
        api_key="secret",
        request_fn=lambda *a, **kw: {"data": [live_missing, live_orphan], "nextCursor": None},
    )
    assert len(findings) == 2
    by_source = {f["source"]: f for f in findings}
    missing_finding = by_source["wf-missing-cred (WF_Missing_Cred)"]
    assert missing_finding["rule"] == "live-workflow-invalid-credentials"
    assert "Check Qdrant 768-D Collection" in missing_finding["message"]

    orphan_finding = by_source["wf-orphan-cred (WF_Orphan_Cred)"]
    assert orphan_finding["rule"] == "live-workflow-drifted"
    assert "Check Ollama (Sablier)" in orphan_finding["message"]


def test_compute_workflow_drift_and_sync_ignore_n8n_v2_runtime_settings_keys(
    tmp_path: pathlib.Path,
) -> None:
    local_wf = {
        "id": "CMBEj0ILCA4a8fL6",
        "name": "WF_Billing_Checkout_Portal",
        "nodes": [{"name": "Start", "type": "n8n-nodes-base.webhook", "parameters": {"path": "checkout"}}],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC", "executionOrder": "v1"},
    }
    _write_wf(tmp_path, "WF_Billing_Checkout_Portal.json", local_wf)

    live_wf_with_v2_meta = {
        **local_wf,
        "settings": {
            "errorWorkflow": "51wm6aCPgbnUSRSC",
            "executionOrder": "v1",
            "availableInMCP": False,
            "timeSavedMode": "fixed",
            "binaryMode": "separate",
            "callerIds": "all",
            "saveManualExecutions": True,
        },
    }

    assert sync_n8n_workflows.compute_workflow_drift(local_wf, live_wf_with_v2_meta) == []

    # Real settings changes must still be detected alongside ignored v2 runtime keys
    live_wf_real_settings_drift = {
        **live_wf_with_v2_meta,
        "settings": {
            **live_wf_with_v2_meta["settings"],
            "errorWorkflow": "differentErrorWf",
        },
    }
    assert sync_n8n_workflows.compute_workflow_drift(local_wf, live_wf_real_settings_drift) == [
        "settings differ"
    ]

    calls: list[tuple[str, str]] = []

    def fake_request(
        base_url: str,
        api_key: str,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        calls.append((method, path))
        if method == "GET" and path == "/api/v1/workflows":
            return {"data": [live_wf_with_v2_meta], "nextCursor": None}
        raise AssertionError(f"Unexpected request: {method} {path}")

    for apply_mode in (False, True):
        calls.clear()
        report = sync_n8n_workflows.sync_workflows(
            tmp_path,
            base_url="https://n8n.defiantfungi.com",
            api_key="secret",
            apply=apply_mode,
            request_fn=fake_request,
        )
        assert report["in_sync"] == 1
        assert report["drifted"] == 0
        assert report["updated"] == 0
        assert report["errors"] == 0
        assert not any(method in ("PUT", "POST") for method, _ in calls)


def test_compute_workflow_drift_normalizes_position_defaults_and_trailing_empty_branches() -> None:
    local_wf = {
        "id": "wf-norm",
        "name": "WF_Normalized",
        "nodes": [
            {
                "name": "Code Guard",
                "type": "n8n-nodes-base.code",
                "position": [200, 300],
                "parameters": {"jsCode": "return $input.all();"},
            },
            {
                "name": "Set Context",
                "type": "n8n-nodes-base.set",
                "position": [400, 300],
                "parameters": {"assignments": {"assignments": []}},
            },
            {
                "name": "Route Switch",
                "type": "n8n-nodes-base.switch",
                "position": [600, 300],
                "parameters": {"rules": {"values": []}},
            },
            {
                "name": "HTTP Call",
                "type": "n8n-nodes-base.httpRequest",
                "position": [800, 300],
                "retryOnFail": True,
                "onError": "continueRegularOutput",
                "parameters": {
                    "url": "http://flightdeck:8081/api/health",
                    "authentication": "genericCredentialType",
                },
            },
        ],
        "connections": {
            "Code Guard": {
                "main": [[{"node": "Set Context", "type": "main", "index": 0}]],
            },
            "Route Switch": {
                "main": [[], [{"node": "HTTP Call", "type": "main", "index": 0}]],
            },
        },
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }

    live_equivalent = {
        "id": "wf-norm",
        "name": "WF_Normalized",
        "nodes": [
            {
                "name": "Code Guard",
                "type": "n8n-nodes-base.code",
                "position": [208, 304],
                "parameters": {
                    "mode": "runOnceForAllItems",
                    "jsCode": "return $input.all();",
                    "options": {},
                },
            },
            {
                "name": "Set Context",
                "type": "n8n-nodes-base.set",
                "position": [416, 320],
                "parameters": {
                    "mode": "manual",
                    "assignments": {"assignments": []},
                    "options": {},
                },
            },
            {
                "name": "Route Switch",
                "type": "n8n-nodes-base.switch",
                "position": [624, 320],
                "parameters": {
                    "mode": "rules",
                    "rules": {"values": []},
                    "options": {},
                },
            },
            {
                "name": "HTTP Call",
                "type": "n8n-nodes-base.httpRequest",
                "position": [832, 320],
                "retryOnFail": True,
                "onError": "continueRegularOutput",
                "parameters": {
                    "url": "http://flightdeck:8081/api/health",
                    "authentication": "genericCredentialType",
                    "options": {},
                },
            },
        ],
        "connections": {
            "Code Guard": {
                "main": [[{"node": "Set Context", "type": "main", "index": 0}], []],
            },
            "Route Switch": {
                "main": [[], [{"node": "HTTP Call", "type": "main", "index": 0}], [], []],
            },
        },
        "settings": {
            "errorWorkflow": "51wm6aCPgbnUSRSC",
            "availableInMCP": False,
            "binaryMode": "separate",
            "timeSavedMode": "fixed",
        },
    }

    assert sync_n8n_workflows.compute_workflow_drift(local_wf, live_equivalent) == []
    # Normalization must not mutate inputs
    assert "options" in live_equivalent["nodes"][0]["parameters"]
    assert "mode" in live_equivalent["nodes"][0]["parameters"]
    assert len(live_equivalent["connections"]["Code Guard"]["main"]) == 2


def test_compute_workflow_drift_preserves_strict_detection_for_real_changes() -> None:
    base_wf = {
        "id": "wf-strict",
        "name": "WF_Strict",
        "nodes": [
            {
                "name": "Code Guard",
                "type": "n8n-nodes-base.code",
                "position": [200, 300],
                "parameters": {"jsCode": "return $input.all();"},
            },
            {
                "name": "HTTP Call",
                "type": "n8n-nodes-base.httpRequest",
                "position": [400, 300],
                "retryOnFail": True,
                "onError": "continueRegularOutput",
                "parameters": {
                    "url": "http://flightdeck:8081/api/stage02c/compile",
                    "authentication": "genericCredentialType",
                    "options": {},
                },
            },
        ],
        "connections": {
            "Code Guard": {
                "main": [[], [{"node": "HTTP Call", "type": "main", "index": 0}]],
            }
        },
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }

    # Non-default mode change must be detected
    non_default_mode = json.loads(json.dumps(base_wf))
    non_default_mode["nodes"][0]["parameters"]["mode"] = "runOnceForEachItem"
    assert "nodes differ" in sync_n8n_workflows.compute_workflow_drift(base_wf, non_default_mode)

    # Non-empty options change must be detected
    non_empty_opts = json.loads(json.dumps(base_wf))
    non_empty_opts["nodes"][1]["parameters"]["options"] = {"timeout": 10000}
    assert "nodes differ" in sync_n8n_workflows.compute_workflow_drift(base_wf, non_empty_opts)

    # jsCode, url, authentication, retryOnFail, onError, continueOnFail changes must be detected
    for mutator in (
        lambda wf: wf["nodes"][0]["parameters"].__setitem__("jsCode", "return [];"),
        lambda wf: wf["nodes"][1]["parameters"].__setitem__("url", "http://flightdeck:8081/api/jobs/compile"),
        lambda wf: wf["nodes"][1]["parameters"].__setitem__("authentication", "none"),
        lambda wf: wf["nodes"][1].__setitem__("retryOnFail", False),
        lambda wf: wf["nodes"][1].__setitem__("onError", "stopWorkflow"),
        lambda wf: wf["nodes"][1].__setitem__("continueOnFail", True),
    ):
        mutated = json.loads(json.dumps(base_wf))
        mutator(mutated)
        assert "nodes differ" in sync_n8n_workflows.compute_workflow_drift(base_wf, mutated)

    # Active branch index shift must be detected (index 1 vs index 0)
    shifted_branch = json.loads(json.dumps(base_wf))
    shifted_branch["connections"]["Code Guard"]["main"] = [
        [{"node": "HTTP Call", "type": "main", "index": 0}]
    ]
    assert "connections differ" in sync_n8n_workflows.compute_workflow_drift(base_wf, shifted_branch)

    # Non-empty connection target change must be detected
    changed_target = json.loads(json.dumps(base_wf))
    changed_target["connections"]["Code Guard"]["main"][1][0]["node"] = "Other Node"
    assert "connections differ" in sync_n8n_workflows.compute_workflow_drift(base_wf, changed_target)

    # errorWorkflow change must be detected
    changed_error_wf = json.loads(json.dumps(base_wf))
    changed_error_wf["settings"]["errorWorkflow"] = "otherWorkflowId"
    assert "settings differ" in sync_n8n_workflows.compute_workflow_drift(base_wf, changed_error_wf)
