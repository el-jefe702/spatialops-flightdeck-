import hashlib
import importlib.util
import os
import re
import shutil
import stat
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "release.yml"
CI_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "ci.yml"
ENCODING_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "encoding-check.yml"
REQUIREMENTS_DEV_PATH = ROOT / "requirements-dev.txt"
DOCKERFILE_PATH = ROOT / "Dockerfile"
COMPOSE_PATH = ROOT / "docker-compose.yml"
SELF_REPAIR_PATH = ROOT / "scripts" / "self_repair.sh"
ASSET_MANIFEST_PATH = ROOT / "scripts" / "asset_checksums.sha256"
COLAB_SCRIPT_PATH = ROOT / "colab" / "flightdeck_colab_cad.py"


def _load_colab_module(monkeypatch):
    fake_fastapi = types.ModuleType("fastapi")

    class _FakeApp:
        def __init__(self, *a, **kw):
            pass

        def get(self, *a, **kw):
            return lambda fn: fn

        def post(self, *a, **kw):
            return lambda fn: fn

    class _FakeHTTPException(Exception):
        def __init__(self, status_code: int, detail: str):
            self.status_code, self.detail = status_code, detail

    fake_fastapi.FastAPI = _FakeApp
    fake_fastapi.Depends = lambda dep: dep
    fake_fastapi.Header = lambda default=None: default
    fake_fastapi.HTTPException = _FakeHTTPException

    fake_hf = types.ModuleType("huggingface_hub")
    fake_hf.hf_hub_download = lambda *a, **kw: ""
    fake_llama = types.ModuleType("llama_cpp")
    fake_llama.Llama = object
    fake_pydantic = types.ModuleType("pydantic")
    fake_pydantic.BaseModel = object
    fake_uvicorn = types.ModuleType("uvicorn")
    fake_uvicorn.run = lambda *a, **kw: None

    monkeypatch.setitem(sys.modules, "fastapi", fake_fastapi)
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hf)
    monkeypatch.setitem(sys.modules, "llama_cpp", fake_llama)
    monkeypatch.setitem(sys.modules, "pydantic", fake_pydantic)
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setenv("FLIGHTDECK_SKIP_BOOTSTRAP", "1")

    spec = importlib.util.spec_from_file_location("flightdeck_colab_cad_pin_test", COLAB_SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _assert_workflow_actions_pinned(workflow_path: Path, min_actions: int) -> list[str]:
    text = workflow_path.read_text(encoding="utf-8")
    uses_lines = re.findall(r"^\s*uses:\s*([^\s#]+)", text, re.MULTILINE)
    assert len(uses_lines) >= min_actions, (
        f"Expected at least {min_actions} action uses in {workflow_path.name}, found {len(uses_lines)}"
    )
    for action_ref in uses_lines:
        assert re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$", action_ref), (
            f"Action not pinned to 40-char commit SHA in {workflow_path.name}: {action_ref}"
        )
    return uses_lines


def test_release_workflow_permissions_pins_and_steps():
    text = WORKFLOW_PATH.read_text(encoding="utf-8")

    # Triggered on v* tag pushes
    assert 'tags:' in text
    assert '"v*"' in text or "'v*'" in text

    # Top-level permissions: contents: read and no packages: write anywhere
    assert re.search(r"^permissions:\n  contents: read\b", text, re.MULTILINE)
    assert "packages: write" not in text

    # Job-scoped permissions on release job
    assert "contents: write" in text
    assert "id-token: write" in text
    assert "attestations: write" in text

    # Every third-party action is pinned to a full 40-char commit SHA
    uses_lines = _assert_workflow_actions_pinned(WORKFLOW_PATH, min_actions=4)

    # Required actions and tarball/checksum/docker-verify steps
    assert any(ref.startswith("actions/attest-build-provenance@") for ref in uses_lines)
    assert "SHA256SUMS" in text
    assert "spatialops-flightdeck-${TAG}.tar.gz" in text
    assert "docker build" in text
    assert "gh release create" in text


def _extract_workflow_jobs(text: str) -> dict[str, str]:
    jobs_match = re.search(r"^jobs:\n(.*)$", text, re.MULTILINE | re.DOTALL)
    assert jobs_match, "Workflow is missing a top-level jobs: section"
    jobs_section = jobs_match.group(1)
    headers = list(re.finditer(r"^  ([A-Za-z0-9_-]+):\s*$", jobs_section, re.MULTILINE))
    assert headers, "Workflow defines no jobs"
    jobs: dict[str, str] = {}
    for idx, match in enumerate(headers):
        start = match.end()
        end = headers[idx + 1].start() if idx + 1 < len(headers) else len(jobs_section)
        jobs[match.group(1)] = jobs_section[start:end]
    return jobs


def test_ci_and_release_workflows_triggers_timeouts_and_pip_caching():
    # 1. All 7 jobs across all 3 workflows must define explicit timeout-minutes
    expected_timeouts = {
        CI_WORKFLOW_PATH: {
            "test": 15,
            "lint": 5,
            "n8n-drift-check": 5,
            "docker-build": 15,
        },
        ENCODING_WORKFLOW_PATH: {
            "encoding-check": 5,
        },
        WORKFLOW_PATH: {
            "build-and-verify": 20,
            "publish-release": 10,
        },
    }
    for workflow_path, expected_jobs in expected_timeouts.items():
        wf_text = workflow_path.read_text(encoding="utf-8")
        jobs = _extract_workflow_jobs(wf_text)
        assert set(jobs.keys()) == set(expected_jobs.keys()), (
            f"Unexpected job IDs in {workflow_path.name}: {sorted(jobs.keys())}"
        )
        for job_id, expected_minutes in expected_jobs.items():
            m = re.search(r"^    timeout-minutes:\s*(\d+)\s*$", jobs[job_id], re.MULTILINE)
            assert m, f"{workflow_path.name}:{job_id} is missing timeout-minutes"
            assert int(m.group(1)) == expected_minutes

    # 2. encoding-check.yml must filter push & pull_request to main and cancel superseded PR runs
    enc_text = ENCODING_WORKFLOW_PATH.read_text(encoding="utf-8")
    assert re.search(r"^  push:\n    branches:\n      - main\b", enc_text, re.MULTILINE)
    assert re.search(r"^  pull_request:\n    branches:\n      - main\b", enc_text, re.MULTILINE)
    assert re.search(
        r"^concurrency:\n  group: \$\{\{ github\.workflow \}\}-\$\{\{ github\.ref \}\}\n"
        r"  cancel-in-progress: \$\{\{ github\.event_name == 'pull_request' \}\}\s*$",
        enc_text,
        re.MULTILINE,
    )

    # 3. ci.yml must key pip cache on requirements-dev.txt + pyproject.toml and use pinned installs
    ci_text = CI_WORKFLOW_PATH.read_text(encoding="utf-8")
    assert 'cache-dependency-path: ".github/workflows/ci.yml"' not in ci_text
    assert not re.search(r"pip install[^\n]*\b(?:pytest|ruff|mypy)\b", ci_text)
    ci_jobs = _extract_workflow_jobs(ci_text)
    for job_id in ("test", "lint"):
        job_body = ci_jobs[job_id]
        assert re.search(
            r"cache-dependency-path:\s*\|\n\s+requirements-dev\.txt\n\s+pyproject\.toml\b",
            job_body,
        ), f"ci.yml:{job_id} must key pip cache on requirements-dev.txt and pyproject.toml"
        assert "python -m pip install -r requirements-dev.txt" in job_body

    # 4. requirements-dev.txt must pin pytest, ruff, and mypy with ==
    req_text = REQUIREMENTS_DEV_PATH.read_text(encoding="utf-8")
    assert re.search(r"^pytest==[0-9]+(?:\.[0-9]+)+$", req_text, re.MULTILINE)
    assert re.search(r"^ruff==[0-9]+(?:\.[0-9]+)+$", req_text, re.MULTILINE)
    assert re.search(r"^mypy==[0-9]+(?:\.[0-9]+)+$", req_text, re.MULTILINE)


def test_ci_and_encoding_workflows_pin_actions_to_full_sha():
    ci_uses = _assert_workflow_actions_pinned(CI_WORKFLOW_PATH, min_actions=10)
    encoding_uses = _assert_workflow_actions_pinned(ENCODING_WORKFLOW_PATH, min_actions=2)

    assert len(ci_uses) == 10
    assert len(encoding_uses) == 2

    # Ensure CI workflows keep read-only top-level permissions
    for workflow_path in (CI_WORKFLOW_PATH, ENCODING_WORKFLOW_PATH):
        text = workflow_path.read_text(encoding="utf-8")
        assert re.search(r"^permissions:\n  contents: read\b", text, re.MULTILINE), (
            f"Missing read-only contents permission in {workflow_path.name}"
        )


def test_docker_compose_pins_cloudflared_with_digest_and_no_latest():
    text = COMPOSE_PATH.read_text(encoding="utf-8")
    assert ":latest" not in text
    assert re.search(
        r"image:\s+cloudflare/cloudflared:[0-9]+\.[0-9]+\.[0-9]+@sha256:[0-9a-f]{64}\b",
        text,
    )


def test_dockerfile_pins_base_images_and_verifies_six_fonts():
    text = DOCKERFILE_PATH.read_text(encoding="utf-8")
    from_lines = re.findall(r"^FROM\s+([^\s]+)", text, re.MULTILINE)
    assert len(from_lines) >= 2
    for img in from_lines:
        assert re.search(r"@sha256:[0-9a-f]{64}$", img), f"Unpinned base image in Dockerfile: {img}"

    expected_fonts = [
        "SpaceGrotesk.ttf",
        "UnifrakturMaguntia-Book.ttf",
        "UnifrakturCook-Bold.ttf",
        "Barlow-Regular.ttf",
        "Barlow-Bold.ttf",
        "Lora-Italic.ttf",
    ]
    for font_name in expected_fonts:
        assert f"/usr/share/fonts/truetype/flightdeck/{font_name}" in text
        assert re.search(
            rf"echo \"\$\{{FONT_[A-Z_]+_SHA256\}}\s+/usr/share/fonts/truetype/flightdeck/{re.escape(font_name)}\" \| sha256sum -c -",
            text,
        ), f"Missing SHA-256 verification for {font_name}"
    assert "|| true" not in text


def test_asset_checksum_manifest_matches_checked_in_assets():
    assert ASSET_MANIFEST_PATH.is_file()
    result = subprocess.run(
        ["sha256sum", "-c", str(ASSET_MANIFEST_PATH)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_self_repair_static_hardening_guards():
    text = SELF_REPAIR_PATH.read_text(encoding="utf-8")
    assert 'source "${ENV_FILE}"' not in text
    assert '. "${ENV_FILE}"' not in text
    assert "/healthz" not in text
    assert "/api/health" in text
    assert '"spatialops-flightdeck-api"' in text

    syntax = subprocess.run(["bash", "-n", str(SELF_REPAIR_PATH)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr


def _prepare_temp_project(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    shutil.copytree(ROOT / "scripts", proj / "scripts")
    shutil.copytree(ROOT / "stitch_spatialops_flightdeck_dashboard", proj / "stitch_spatialops_flightdeck_dashboard")
    return proj


def _write_stub(bin_dir: Path, name: str, content: str) -> None:
    path = bin_dir / name
    path.write_text(f"#!/usr/bin/env bash\n{content}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def test_self_repair_rejects_tampered_tailwind_and_font_assets(tmp_path):
    proj = _prepare_temp_project(tmp_path)

    # 1. Tamper with tailwind.min.css -> must fail non-zero
    tw = proj / "stitch_spatialops_flightdeck_dashboard" / "assets" / "vendor" / "tailwind.min.css"
    tw.write_text("/* tampered */\n", encoding="utf-8")
    res_tw = subprocess.run(
        ["bash", str(proj / "scripts" / "self_repair.sh")],
        cwd=proj,
        capture_output=True,
        text=True,
    )
    assert res_tw.returncode != 0
    assert "SHA-256 verification failed" in res_tw.stderr

    # Restore tailwind, tamper with a font file -> must fail non-zero
    shutil.copy2(ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "vendor" / "tailwind.min.css", tw)
    font = proj / "stitch_spatialops_flightdeck_dashboard" / "assets" / "fonts" / "font_27e1b5c320.woff2"
    font.write_bytes(b"wOF2tampered")
    res_font = subprocess.run(
        ["bash", str(proj / "scripts" / "self_repair.sh")],
        cwd=proj,
        capture_output=True,
        text=True,
    )
    assert res_font.returncode != 0
    assert "SHA-256 verification failed" in res_font.stderr


def test_self_repair_safe_env_parser_and_api_health_timeout(tmp_path):
    proj = _prepare_temp_project(tmp_path)
    pwn_marker = tmp_path / "pwned_marker"
    (proj / ".env").write_text(
        f'EVIL=$(touch "{pwn_marker}")\n'
        f'export FLIGHTDECK_PORT="8791" # comment\n',
        encoding="utf-8",
    )

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _write_stub(
        fake_bin,
        "docker",
        'if [[ "$1" == "inspect" ]]; then echo "true"; exit 0; fi\n'
        'if [[ "$1" == "port" ]]; then echo "127.0.0.1:8791"; exit 0; fi\n'
        'exit 0',
    )
    _write_stub(fake_bin, "ss", "exit 1")
    # curl always fails -> /api/health times out and must exit non-zero
    _write_stub(fake_bin, "curl", "exit 22")

    env = os.environ.copy()
    env["PATH"] = f"{fake_bin}:{env['PATH']}"
    env["FLIGHTDECK_HEALTH_TIMEOUT"] = "1"

    res_timeout = subprocess.run(
        ["bash", str(proj / "scripts" / "self_repair.sh")],
        cwd=proj,
        env=env,
        capture_output=True,
        text=True,
    )
    assert not pwn_marker.exists(), ".env shell command must NEVER be executed"
    assert res_timeout.returncode != 0
    assert "8791" in res_timeout.stderr
    assert "/api/health" in res_timeout.stderr

    # Non-integer FLIGHTDECK_PORT in .env must be rejected without execution
    (proj / ".env").write_text(f'FLIGHTDECK_PORT=$(touch "{pwn_marker}")\n', encoding="utf-8")
    res_bad_port = subprocess.run(
        ["bash", str(proj / "scripts" / "self_repair.sh")],
        cwd=proj,
        env=env,
        capture_output=True,
        text=True,
    )
    assert not pwn_marker.exists(), "FLIGHTDECK_PORT command substitution must NEVER be executed"
    assert res_bad_port.returncode != 0
    assert "Invalid FLIGHTDECK_PORT" in res_bad_port.stderr


def test_colab_script_pins_packages_and_rejects_cloudflared_sha256_mismatch(monkeypatch, tmp_path):
    mod = _load_colab_module(monkeypatch)

    # All 5 packages pinned with ==
    assert len(mod.PINNED_PIP_PACKAGES) == 5
    for pkg in mod.PINNED_PIP_PACKAGES:
        assert "==" in pkg, f"Package not pinned: {pkg}"
    source_text = COLAB_SCRIPT_PATH.read_text(encoding="utf-8")
    assert "--upgrade" not in source_text
    assert "releases/latest" not in source_text
    assert re.match(
        r"^https://github\.com/cloudflare/cloudflared/releases/download/[0-9]+\.[0-9]+\.[0-9]+/cloudflared-linux-amd64$",
        mod.CLOUDFLARED_URL,
    )
    assert re.match(r"^[0-9a-f]{64}$", mod.CLOUDFLARED_SHA256)

    # Simulate tampered download: sha256sum must fail BEFORE chmod +x
    dest = tmp_path / "cloudflared"
    real_run = subprocess.run
    seen_cmds = []

    def _fake_run(cmd, *args, **kwargs):
        seen_cmds.append(cmd)
        if cmd[0] == "wget":
            out_path = Path(cmd[cmd.index("-O") + 1])
            out_path.write_bytes(b"tampered-binary-payload")
            return types.SimpleNamespace(returncode=0)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(mod.subprocess, "run", _fake_run)
    with pytest.raises(subprocess.CalledProcessError):
        mod._install_cloudflared(dest=dest, expected_sha256="0" * 64)

    assert not dest.exists()
    assert not dest.with_name(f".{dest.name}.tmp").exists()
    assert not any(cmd[0] == "chmod" for cmd in seen_cmds), "chmod +x must NOT run on SHA-256 mismatch"

    # Simulate valid download: sha256sum passes and chmod +x + mv succeed
    seen_cmds.clear()
    payload = b"valid-cloudflared-binary"
    good_sha = hashlib.sha256(payload).hexdigest()

    def _fake_good_run(cmd, *args, **kwargs):
        seen_cmds.append(cmd)
        if cmd[0] == "wget":
            out_path = Path(cmd[cmd.index("-O") + 1])
            out_path.write_bytes(payload)
            return types.SimpleNamespace(returncode=0)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(mod.subprocess, "run", _fake_good_run)
    mod._install_cloudflared(dest=dest, expected_sha256=good_sha)
    assert dest.is_file()
    assert dest.read_bytes() == payload
    assert os.access(dest, os.X_OK)
    assert [c[0] for c in seen_cmds] == ["wget", "sha256sum", "chmod", "mv"]
