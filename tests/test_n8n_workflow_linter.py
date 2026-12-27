"""Unit tests for the standalone n8n workflow JSON static linter."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
LINTER_SCRIPT = REPO_ROOT / "scripts" / "lint_n8n_workflows.py"

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import lint_n8n_workflows  # noqa: E402


def _make_workflow(
    *,
    js_code: str,
    mode: str | None = None,
    type_version: int = 2,
    workflow_name: str = "Test Workflow",
    node_name: str = "Test Code Node",
) -> dict[str, Any]:
    params: dict[str, Any] = {"jsCode": js_code}
    if mode is not None:
        params["mode"] = mode
    return {
        "name": workflow_name,
        "nodes": [
            {
                "id": "code-1",
                "name": node_name,
                "type": "n8n-nodes-base.code",
                "typeVersion": type_version,
                "position": [240, 240],
                "parameters": params,
            }
        ],
        "connections": {},
    }


def _write_workflow(tmp_path: Path, filename: str, wf: dict[str, Any]) -> Path:
    path = tmp_path / filename
    path.write_text(json.dumps(wf, indent=2), encoding="utf-8")
    return path


def test_flags_input_item_with_unset_mode(tmp_path: Path) -> None:
    wf = _make_workflow(
        js_code="const inp = $input.item.json || {}; return [{ json: inp }];",
        mode=None,
    )
    path = _write_workflow(tmp_path, "bad_unset_mode.json", wf)
    findings = lint_n8n_workflows.lint_file(path)
    assert len(findings) == 1
    assert findings[0]["rule"] == "code-v2-input-item-mode-mismatch"
    assert findings[0]["mode"] == "runOnceForAllItems"


def test_flags_input_item_with_explicit_run_once_for_all_items(tmp_path: Path) -> None:
    wf = _make_workflow(
        js_code="const inp = $input.item.json || {}; return [{ json: inp }];",
        mode="runOnceForAllItems",
    )
    path = _write_workflow(tmp_path, "bad_all_items_mode.json", wf)
    findings = lint_n8n_workflows.lint_file(path)
    assert len(findings) == 1
    assert findings[0]["rule"] == "code-v2-input-item-mode-mismatch"


def test_allows_input_item_in_run_once_for_each_item_mode(tmp_path: Path) -> None:
    wf = _make_workflow(
        js_code="const inp = $input.item.json || {}; return { json: inp };",
        mode="runOnceForEachItem",
    )
    path = _write_workflow(tmp_path, "ok_each_item_mode.json", wf)
    assert lint_n8n_workflows.lint_file(path) == []


@pytest.mark.parametrize(
    "js_code",
    [
        "const raw = $input.first().json || {}; return [{ json: raw }];",
        "const raw = String($input.first().json?.response || ''); return [{ json: { raw } }];",
        "const x = $input.first( ).json; return [{ json: x }];",
    ],
)
def test_flags_unguarded_input_first_json(tmp_path: Path, js_code: str) -> None:
    wf = _make_workflow(js_code=js_code, mode="runOnceForAllItems")
    path = _write_workflow(tmp_path, "bad_first_json.json", wf)
    findings = lint_n8n_workflows.lint_file(path)
    assert len(findings) == 1
    assert findings[0]["rule"] == "code-v2-unguarded-input-first-json"


def test_allows_optional_chained_input_first_json(tmp_path: Path) -> None:
    wf = _make_workflow(
        js_code="const raw = $input.first()?.json ?? {}; return [{ json: raw }];",
        mode="runOnceForAllItems",
    )
    path = _write_workflow(tmp_path, "ok_optional_first.json", wf)
    assert lint_n8n_workflows.lint_file(path) == []


def test_allows_batch_all_items_loop_with_paired_item(tmp_path: Path) -> None:
    wf = _make_workflow(
        js_code=(
            "return $input.all().map((item, index) => ({\n"
            "  json: { ...(item?.json ?? {}), ok: true },\n"
            "  pairedItem: { item: index }\n"
            "}));"
        ),
        mode="runOnceForAllItems",
    )
    path = _write_workflow(tmp_path, "ok_batch_loop.json", wf)
    assert lint_n8n_workflows.lint_file(path) == []


def test_ignores_commented_out_patterns(tmp_path: Path) -> None:
    wf = _make_workflow(
        js_code=(
            "// Replaced $input.item.json and $input.first().json with $input.all()\n"
            "/* Legacy: $input.item.json */\n"
            "return $input.all().map((item, index) => ({ json: item?.json ?? {}, pairedItem: { item: index } }));"
        ),
        mode="runOnceForAllItems",
    )
    path = _write_workflow(tmp_path, "ok_comments.json", wf)
    assert lint_n8n_workflows.lint_file(path) == []


def test_cli_exits_nonzero_on_negative_fixtures_and_zero_on_clean_exports(tmp_path: Path) -> None:
    bad_path = _write_workflow(
        tmp_path,
        "bad.json",
        _make_workflow(
            js_code="const a = $input.item.json; const b = $input.first().json; return [{ json: { a, b } }];"
        ),
    )
    good_path = _write_workflow(
        tmp_path,
        "good.json",
        _make_workflow(
            js_code="return $input.all().map((item, index) => ({ json: item?.json ?? {}, pairedItem: { item: index } }));",
            mode="runOnceForAllItems",
        ),
    )

    bad_proc = subprocess.run(
        [sys.executable, str(LINTER_SCRIPT), str(bad_path)],
        capture_output=True,
        text=True,
    )
    assert bad_proc.returncode == 1
    assert "code-v2-input-item-mode-mismatch" in bad_proc.stderr
    assert "code-v2-unguarded-input-first-json" in bad_proc.stderr

    good_proc = subprocess.run(
        [sys.executable, str(LINTER_SCRIPT), str(good_path)],
        capture_output=True,
        text=True,
    )
    assert good_proc.returncode == 0
    assert "0 issue(s)" in good_proc.stdout


def test_repo_n8n_workflows_pass_linter() -> None:
    proc = subprocess.run(
        [sys.executable, str(LINTER_SCRIPT), str(REPO_ROOT / "n8n"), "--repo-root", str(REPO_ROOT)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr


def test_cli_repo_root_catches_root_level_workflow_lint_violations(tmp_path: Path) -> None:
    n8n_dir = tmp_path / "n8n"
    n8n_dir.mkdir()
    _write_workflow(
        n8n_dir,
        "clean.json",
        _make_workflow(
            js_code="return $input.all().map((item, index) => ({ json: item?.json ?? {}, pairedItem: { item: index } }));",
            mode="runOnceForAllItems",
        ),
    )
    _write_workflow(
        tmp_path,
        "n8n-stale-root.json",
        _make_workflow(js_code="const raw = $input.first().json || {}; return [{ json: raw }];"),
    )

    proc = subprocess.run(
        [sys.executable, str(LINTER_SCRIPT), str(n8n_dir), "--repo-root", str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1
    assert "code-v2-unguarded-input-first-json" in proc.stderr
    assert "n8n-stale-root.json" in proc.stderr

