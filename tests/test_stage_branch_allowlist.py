"""Regression tests for strict RSI stage_branch allowlist and safe branch creation."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import db  # noqa: E402
import recursive_self_improve as rsi  # noqa: E402
import routes_stage01  # noqa: E402


class _FakePostHandler:
    def __init__(self) -> None:
        self.status_code: int | None = None
        self.payload: Any = None

    def _send_json(self, status_code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = status_code
        self.payload = payload


def _git(repo_dir: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=repo_dir, text=True).strip()


def _init_temp_git_repo(repo_dir: Path) -> tuple[str, str]:
    """Create a temp git repo where `main` is ahead of `work-branch` and HEAD is `work-branch`."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.check_call(["git", "init", "-b", "main"], cwd=repo_dir, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.check_call(["git", "config", "user.email", "test@spatialops.local"], cwd=repo_dir)
    subprocess.check_call(["git", "config", "user.name", "SpatialOps Test"], cwd=repo_dir)

    (repo_dir / "README.md").write_text("base\n", encoding="utf-8")
    subprocess.check_call(["git", "add", "README.md"], cwd=repo_dir)
    subprocess.check_call(["git", "commit", "-m", "base commit"], cwd=repo_dir, stdout=subprocess.DEVNULL)
    subprocess.check_call(["git", "branch", "work-branch"], cwd=repo_dir)

    # Advance main ahead of work-branch
    (repo_dir / "README.md").write_text("main ahead\n", encoding="utf-8")
    subprocess.check_call(["git", "add", "README.md"], cwd=repo_dir)
    subprocess.check_call(["git", "commit", "-m", "main ahead commit"], cwd=repo_dir, stdout=subprocess.DEVNULL)
    main_sha = _git(repo_dir, "rev-parse", "refs/heads/main")

    # Switch HEAD to work-branch
    subprocess.check_call(["git", "checkout", "work-branch"], cwd=repo_dir, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    work_sha = _git(repo_dir, "rev-parse", "HEAD")
    assert main_sha != work_sha
    return main_sha, work_sha


def _patch_isolated_rsi_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo_dir: Path) -> None:
    db.reset_init_state()
    rsi.reset_rsi_summary_cache()

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"

    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(rsi, "PROJECT_DIR", str(repo_dir))
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "DB_PATH", str(db_path))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(data_dir / "rsi_ledger.json"))
    monkeypatch.setattr(rsi, "STATE_PATH", str(data_dir / "pipeline_state.json"))
    monkeypatch.setattr(rsi, "NGINX_CONF", str(repo_dir / "nginx.conf"))
    monkeypatch.setattr(rsi, "DASHBOARD_DIR", str(repo_dir / "dashboard"))

    dummy_eval: dict[str, Any] = {
        "score": 95.0,
        "max_score": 100.0,
        "breakdown": {},
        "findings": [],
        "inner_quality": {},
        "manifest_digest": "0123456789abcdef",
        "evaluated_at": "2026-12-25T00:00:00Z",
    }
    monkeypatch.setattr(rsi, "evaluate_fitness", lambda: dict(dummy_eval))
    monkeypatch.setattr(rsi, "verify_invariants", lambda: (True, "ok"))
    monkeypatch.setattr(rsi, "MUTATION_PIPELINE", [])
    db.init_db()


@pytest.mark.parametrize(
    "valid_branch,expected",
    [
        (None, ""),
        ("", ""),
        ("   ", ""),
        ("rsi/test-run", "rsi/test-run"),
        ("  rsi/test-run  ", "rsi/test-run"),
        ("rsi/a", "rsi/a"),
        ("rsi/run_01.v2-beta", "rsi/run_01.v2-beta"),
        ("rsi/" + "a" * 64, "rsi/" + "a" * 64),
    ],
)
def test_validate_stage_branch_accepts_valid_inputs(valid_branch: str | None, expected: str) -> None:
    assert rsi.validate_stage_branch(valid_branch) == expected


@pytest.mark.parametrize(
    "invalid_branch",
    [
        "main",
        "master",
        "feature/foo",
        "--force",
        "-B",
        "-f",
        "rsi/",
        "rsi/-flag",
        "rsi/.hidden",
        "rsi/../main",
        "rsi/foo..bar",
        "rsi//foo",
        "rsi/foo/bar",
        "rsi/foo.lock",
        "rsi/foo.",
        "rsi/foo@{1}",
        "rsi/has space",
        "rsi/" + "a" * 65,
        123,
        ["rsi/test-run"],
    ],
)
def test_validate_stage_branch_rejects_invalid_inputs(invalid_branch: Any) -> None:
    with pytest.raises(ValueError):
        rsi.validate_stage_branch(invalid_branch)


@pytest.mark.parametrize("bad_branch", ["main", "--force", "rsi/../main"])
def test_post_rsi_run_rejects_disallowed_stage_branch_without_modifying_git(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bad_branch: str,
) -> None:
    repo_dir = tmp_path / "repo"
    main_sha, work_sha = _init_temp_git_repo(repo_dir)
    _patch_isolated_rsi_env(monkeypatch, tmp_path, repo_dir)

    handler = _FakePostHandler()
    handled = routes_stage01.handle_post_stage01(
        handler,
        "/api/rsi/run",
        {"cycles": 1, "approve_mutations": True, "stage_branch": bad_branch},
    )
    assert handled is True
    assert handler.status_code == 400
    assert handler.payload["error"] == "invalid_stage_branch"

    # Verify refs/heads/main is untouched and HEAD remains on work-branch
    assert _git(repo_dir, "rev-parse", "refs/heads/main") == main_sha
    assert _git(repo_dir, "rev-parse", "--abbrev-ref", "HEAD") == "work-branch"
    assert _git(repo_dir, "rev-parse", "HEAD") == work_sha


def test_post_rsi_run_creates_valid_new_rsi_branch_and_supports_multi_cycle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo_dir = tmp_path / "repo"
    main_sha, work_sha = _init_temp_git_repo(repo_dir)
    _patch_isolated_rsi_env(monkeypatch, tmp_path, repo_dir)
    monkeypatch.setenv("RSI_MODE", "mutate")

    # Make mutation pipeline return 1 mutation per cycle so cycles=2 exercises cycle 2 reuse
    call_count = {"n": 0}

    def _noop_mutation() -> tuple[bool, str]:
        call_count["n"] += 1
        return True, f"synthetic mutation {call_count['n']}"

    monkeypatch.setattr(rsi, "MUTATION_PIPELINE", [("MUT-TEST", _noop_mutation)])

    handler = _FakePostHandler()
    routes_stage01.handle_post_stage01(
        handler,
        "/api/rsi/run",
        {"cycles": 2, "approve_mutations": True, "stage_branch": "rsi/test-run"},
    )
    assert handler.status_code == 200
    assert len(handler.payload["runs"]) == 2
    assert handler.payload["runs"][0]["mode"] == "branch:rsi/test-run"
    assert handler.payload["runs"][1]["mode"] == "branch:rsi/test-run"

    assert _git(repo_dir, "rev-parse", "--abbrev-ref", "HEAD") == "rsi/test-run"
    assert _git(repo_dir, "rev-parse", "refs/heads/rsi/test-run") == work_sha
    assert _git(repo_dir, "rev-parse", "refs/heads/main") == main_sha


def test_post_rsi_run_rejects_existing_rsi_branch_with_409(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo_dir = tmp_path / "repo"
    main_sha, work_sha = _init_temp_git_repo(repo_dir)
    # Create an existing rsi/existing branch pointing to main_sha
    subprocess.check_call(["git", "branch", "rsi/existing", "main"], cwd=repo_dir)
    _patch_isolated_rsi_env(monkeypatch, tmp_path, repo_dir)
    monkeypatch.setenv("RSI_MODE", "mutate")

    handler = _FakePostHandler()
    routes_stage01.handle_post_stage01(
        handler,
        "/api/rsi/run",
        {"cycles": 1, "approve_mutations": True, "stage_branch": "rsi/existing"},
    )
    assert handler.status_code == 409
    assert handler.payload["error"] == "stage_branch_exists"

    # Existing rsi/existing branch must not be reset to work-branch
    assert _git(repo_dir, "rev-parse", "refs/heads/rsi/existing") == main_sha
    assert _git(repo_dir, "rev-parse", "--abbrev-ref", "HEAD") == "work-branch"
    assert _git(repo_dir, "rev-parse", "HEAD") == work_sha


def test_post_rsi_run_returns_500_when_git_checkout_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo_dir = tmp_path / "repo"
    _init_temp_git_repo(repo_dir)
    _patch_isolated_rsi_env(monkeypatch, tmp_path, repo_dir)
    monkeypatch.setenv("RSI_MODE", "mutate")

    real_run = subprocess.run

    def _failing_run(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(cmd, list) and cmd[:3] == ["git", "checkout", "-b"]:
            raise subprocess.CalledProcessError(128, cmd, stderr="fatal: simulated checkout failure")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _failing_run)

    handler = _FakePostHandler()
    routes_stage01.handle_post_stage01(
        handler,
        "/api/rsi/run",
        {"cycles": 1, "approve_mutations": True, "stage_branch": "rsi/checkout-fail"},
    )
    assert handler.status_code == 500
    assert handler.payload["error"] == "stage_branch_checkout_failed"
    assert "simulated checkout failure" in handler.payload["message"]


def test_post_rsi_run_empty_and_whitespace_stage_branch_preserves_audit_mode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo_dir = tmp_path / "repo"
    _init_temp_git_repo(repo_dir)
    _patch_isolated_rsi_env(monkeypatch, tmp_path, repo_dir)

    for raw_branch in ("", "   ", None):
        handler = _FakePostHandler()
        routes_stage01.handle_post_stage01(
            handler,
            "/api/rsi/run",
            {"cycles": 1, "approve_mutations": False, "stage_branch": raw_branch},
        )
        assert handler.status_code == 200
        assert handler.payload["runs"][0]["mode"] == "audit_only"
        assert _git(repo_dir, "rev-parse", "--abbrev-ref", "HEAD") == "work-branch"


@pytest.mark.parametrize("bad_branch", ["main", "--force", "rsi/../main"])
def test_run_single_generation_direct_rejects_invalid_stage_branch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bad_branch: str,
) -> None:
    repo_dir = tmp_path / "repo"
    main_sha, _ = _init_temp_git_repo(repo_dir)
    _patch_isolated_rsi_env(monkeypatch, tmp_path, repo_dir)

    with pytest.raises(ValueError):
        rsi.run_single_generation(allow_mutations=True, stage_branch=bad_branch)

    assert _git(repo_dir, "rev-parse", "refs/heads/main") == main_sha
    assert _git(repo_dir, "rev-parse", "--abbrev-ref", "HEAD") == "work-branch"


def test_run_single_generation_direct_creates_new_branch_and_rejects_existing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo_dir = tmp_path / "repo"
    _init_temp_git_repo(repo_dir)
    _patch_isolated_rsi_env(monkeypatch, tmp_path, repo_dir)

    entry = rsi.run_single_generation(allow_mutations=True, stage_branch="rsi/direct-run")
    assert entry["mode"] == "branch:rsi/direct-run"
    assert _git(repo_dir, "rev-parse", "--abbrev-ref", "HEAD") == "rsi/direct-run"

    # Calling again without reuse_current_branch must refuse to overwrite/reset the existing branch
    with pytest.raises(rsi.StageBranchExistsError):
        rsi.run_single_generation(allow_mutations=True, stage_branch="rsi/direct-run")


def test_cli_stage_branch_validation_and_whitespace_handling(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo_dir = tmp_path / "repo"
    main_sha, _ = _init_temp_git_repo(repo_dir)
    _patch_isolated_rsi_env(monkeypatch, tmp_path, repo_dir)

    # Disallowed branch via CLI exits with code 2 and leaves git untouched
    monkeypatch.setattr(sys, "argv", ["recursive_self_improve.py", "--once", "--stage-branch", "main"])
    rc = rsi.main()
    assert rc == 2
    assert "Invalid stage_branch" in capsys.readouterr().err
    assert _git(repo_dir, "rev-parse", "refs/heads/main") == main_sha
    assert _git(repo_dir, "rev-parse", "--abbrev-ref", "HEAD") == "work-branch"

    # Whitespace-only --stage-branch is treated as no branch requested (stays audit_only)
    monkeypatch.setattr(sys, "argv", ["recursive_self_improve.py", "--once", "--stage-branch", "   "])
    rc = rsi.main()
    assert rc == 0
    assert "audit_only" in capsys.readouterr().out
    assert _git(repo_dir, "rev-parse", "--abbrev-ref", "HEAD") == "work-branch"

    # Valid new rsi/ branch via CLI creates and switches to branch when RSI_MODE=mutate
    monkeypatch.setenv("RSI_MODE", "mutate")
    monkeypatch.setattr(sys, "argv", ["recursive_self_improve.py", "--once", "--stage-branch", "rsi/cli-run"])
    rc = rsi.main()
    assert rc == 0
    assert _git(repo_dir, "rev-parse", "--abbrev-ref", "HEAD") == "rsi/cli-run"

    # Re-running with existing rsi/ branch via CLI exits with code 1
    monkeypatch.setattr(sys, "argv", ["recursive_self_improve.py", "--once", "--stage-branch", "rsi/cli-run"])
    rc = rsi.main()
    assert rc == 1
    assert "already exists" in capsys.readouterr().err
