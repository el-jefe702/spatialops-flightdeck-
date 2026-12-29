"""Tests for credential-preserving n8n workflow sync and opt-in live parity drift check."""
from __future__ import annotations

import json
import pathlib
import sys
import urllib.error
from typing import Any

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
