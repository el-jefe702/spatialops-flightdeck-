"""Unit tests for shared stdlib-only runner utilities in backend/runner_utils.py."""
from __future__ import annotations

import ast
import hashlib
import json
import pathlib
import re
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import runner_utils
import typst_runner
import zola_runner


def test_runner_utils_imports_only_stdlib() -> None:
    src_path = pathlib.Path(__file__).resolve().parent.parent / "backend" / "runner_utils.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path))
    allowed = set(sys.stdlib_module_names)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    non_stdlib = imported - allowed
    assert not non_stdlib, f"runner_utils.py must only import stdlib modules, found: {non_stdlib}"


def test_utc_now_format() -> None:
    ts = runner_utils.utc_now()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", ts)


def test_sha256_file_streams_large_file(tmp_path: pathlib.Path) -> None:
    payload = b"spatialops-flightdeck-chunk-" * 5000  # > 128 KiB (multiple 64 KiB chunks)
    target = tmp_path / "sample.bin"
    target.write_bytes(payload)
    expected = hashlib.sha256(payload).hexdigest()
    assert runner_utils.sha256_file(str(target)) == expected


def test_write_build_log_creates_parents_and_writes_json(tmp_path: pathlib.Path) -> None:
    log_path = tmp_path / "nested" / "logs" / "build.json"
    payload = {"status": "OK", "warning_count": 0}
    returned = runner_utils.write_build_log(str(log_path), payload)
    assert returned == str(log_path)
    raw = log_path.read_text(encoding="utf-8")
    assert raw.endswith("\n")
    assert json.loads(raw) == payload


def test_parse_compiler_warnings() -> None:
    stderr = "info: starting\n  warning: unknown font family\nWARNING: deprecated syntax\nerror: boom\n"
    assert runner_utils.parse_compiler_warnings(stderr) == [
        "warning: unknown font family",
        "WARNING: deprecated syntax",
    ]
    assert runner_utils.parse_compiler_warnings("") == []


def test_is_strict_warnings_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEST_STRICT_WARN", raising=False)
    assert runner_utils.is_strict_warnings_enabled("TEST_STRICT_WARN") is False
    assert runner_utils.is_strict_warnings_enabled("TEST_STRICT_WARN", True) is True
    assert runner_utils.is_strict_warnings_enabled("TEST_STRICT_WARN", False) is False

    for truthy in ("1", "true", "TRUE", "yes", " on "):
        monkeypatch.setenv("TEST_STRICT_WARN", truthy)
        assert runner_utils.is_strict_warnings_enabled("TEST_STRICT_WARN") is True
        assert runner_utils.is_strict_warnings_enabled("TEST_STRICT_WARN", False) is False

    monkeypatch.setenv("TEST_STRICT_WARN", "0")
    assert runner_utils.is_strict_warnings_enabled("TEST_STRICT_WARN") is False


def test_runners_preserve_public_symbols_and_delegate() -> None:
    assert typst_runner.sha256_file is runner_utils.sha256_file
    assert typst_runner.write_build_log is runner_utils.write_build_log
    assert typst_runner.parse_typst_warnings is runner_utils.parse_compiler_warnings

    assert zola_runner.sha256_file is runner_utils.sha256_file
    assert zola_runner._sha256_file is runner_utils.sha256_file
    assert zola_runner.write_build_log is runner_utils.write_build_log
    assert zola_runner.parse_zola_warnings is runner_utils.parse_compiler_warnings
