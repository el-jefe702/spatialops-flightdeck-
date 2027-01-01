import fnmatch
import hashlib
import importlib.util
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tomllib
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT_PATH = ROOT / "pyproject.toml"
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

    # Triggered on v* tag pushes and manual workflow_dispatch dry-runs
    assert "tags:" in text
    assert '"v*"' in text or "'v*'" in text
    assert re.search(r"^  workflow_dispatch:\s*$", text, re.MULTILINE)

    # Top-level permissions: contents: read and no packages: write anywhere
    assert re.search(r"^permissions:\n  contents: read\b", text, re.MULTILINE)
    assert "packages: write" not in text

    # Top-level concurrency queues duplicate tag runs without canceling an active release
    assert re.search(
        r"^concurrency:\n  group: \$\{\{ github\.workflow \}\}-\$\{\{ github\.ref \}\}\n"
        r"  cancel-in-progress: false\s*$",
        text,
        re.MULTILINE,
    )

    # Every third-party action is pinned to a full 40-char commit SHA
    uses_lines = _assert_workflow_actions_pinned(WORKFLOW_PATH, min_actions=14)
    assert len(uses_lines) == 14

    # Required actions and tarball/checksum/buildx-verify steps
    assert any(ref.startswith("actions/attest-build-provenance@") for ref in uses_lines)
    assert "SHA256SUMS" in text
    assert "spatialops-flightdeck-${TAG}.tar.gz" in text
    assert "docker buildx build" in text
    assert "--cache-from type=gha" in text
    assert "--cache-to type=gha,mode=max" in text
    assert "--load" in text
    assert "spatialops-flightdeck:release-verify" in text
    assert "${{ github.workspace }}:/workspace:ro" in text
    assert "gh release create" in text

    jobs = _extract_workflow_jobs(text)

    # Pre-publish core CI gates exist in release.yml
    test_job = jobs["test"]
    assert "pytest -v" in test_job
    assert "scripts/subset_material_symbols.py --check" in test_job
    assert "scripts/verify_typst_parity.py" in test_job

    lint_job = jobs["lint"]
    assert "py_compile" in lint_job
    assert "ruff check ." in lint_job
    assert "mypy backend/ mcp/ scripts/ colab/" in lint_job
    assert "pre-commit run --all-files --show-diff-on-failure" in lint_job

    n8n_job = jobs["n8n-drift-check"]
    assert "scripts/lint_n8n_workflows.py" in n8n_job
    assert "scripts/check_n8n_drift.py" in n8n_job

    enc_job = jobs["encoding-check"]
    assert "scripts/check_encoding.py" in enc_job

    # Tag/ancestry validation and dry-run label resolution happen before tarball staging
    build_job = jobs["build-and-verify"]
    assert "fetch-depth: 0" in build_job
    stage_idx = build_job.index("Package deterministic release tarball and SHA256SUMS")
    pre_stage = build_job[:stage_idx]
    assert "^v[0-9]+\\.[0-9]+\\.[0-9]+$" in pre_stage
    assert "git merge-base --is-ancestor HEAD origin/main" in pre_stage
    assert 'RELEASE_LABEL="dry-run"' in pre_stage

    # Artifact upload uses the sanitized release-meta label (safe on dry-run and validated tags)
    assert "name: release-bundle-${{ steps.release-meta.outputs.label }}" in build_job
    assert "dist/spatialops-flightdeck-${{ steps.release-meta.outputs.label }}.tar.gz" in build_job

    # Container verification gates run inside build-and-verify before uploading the release bundle
    upload_idx = build_job.index("actions/upload-artifact@")
    pre_upload = build_job[:upload_idx]

    # Single container pip3 install (merged Typst + Zola container execution)
    assert pre_upload.count("pip3 install") == 1, (
        f"Expected exactly 1 container pip3 install in build-and-verify, found {pre_upload.count('pip3 install')}"
    )

    # Do not bundle tests/ or requirements-dev.txt into the release tarball
    staged_files, staged_dirs = _parse_release_staged_paths(text)
    assert "requirements-dev.txt" not in staged_files
    assert "tests" not in staged_dirs

    expected_container_checks = (
        "docker compose --env-file .env.example config --quiet",
        "python3 scripts/check_n8n_drift.py n8n --repo-root .",
        "typst --version",
        "0.15.1",
        "tests/test_doc_helpers.py",
        "tests/test_letterhead.py",
        "tests/test_lifecycle_templates.py",
        "tests/test_pdf_determinism.py",
        "tests/test_print_pack_templates.py",
        "tests/test_typst_compile_parity.py",
        "tests/test_typst_determinism.py",
        "tests/test_whitelabel_field_qa_templates.py",
        "scripts/verify_typst_parity.py --strict-warnings",
        "zola --version",
        "0.23.6",
        "tests/test_zola_runner.py",
        "tests/test_zola_compile_parity.py",
        "scripts/verify_zola_site_parity.py",
        "assert skipped == 0",
    )
    for token in expected_container_checks:
        assert token in pre_upload, f"Missing release container verification gate before upload: {token}"

    # publish-release depends on all verification gates, skips dry-runs, and requires environment: release
    publish_job = jobs["publish-release"]
    for required_need in ("test", "lint", "n8n-drift-check", "encoding-check", "build-and-verify"):
        assert re.search(rf"^\s*-\s*{re.escape(required_need)}\s*$", publish_job, re.MULTILINE), (
            f"publish-release must depend on {required_need}"
        )
    assert (
        "if: github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')" in publish_job
    )
    assert re.search(r"^    environment:\s*release\s*$", publish_job, re.MULTILINE)

    # Write and attestation permissions are scoped only to publish-release
    assert "contents: write" in publish_job
    assert "id-token: write" in publish_job
    assert "attestations: write" in publish_job
    for non_publish_id, job_body in jobs.items():
        if non_publish_id == "publish-release":
            continue
        assert "contents: write" not in job_body, f"{non_publish_id} must not grant contents: write"
        assert "id-token: write" not in job_body, f"{non_publish_id} must not grant id-token: write"
        assert "attestations: write" not in job_body, f"{non_publish_id} must not grant attestations: write"


def _extract_release_validation_script(workflow_text: str) -> str:
    match = re.search(
        r"      - name: Validate release tag and resolve bundle label\n"
        r"        id: release-meta\n"
        r"        shell: bash\n"
        r"        run: \|\n"
        r"((?:          .*\n|\n)+?)"
        r"(?=      - name: )",
        workflow_text,
    )
    assert match, "Could not locate release-meta validation script in release.yml"
    lines = match.group(1).splitlines()
    return "\n".join(line[10:] if line.startswith(" " * 10) else line for line in lines) + "\n"


def test_release_tag_validation_script_enforces_semver_main_ancestry_and_dry_run(tmp_path):
    script = _extract_release_validation_script(WORKFLOW_PATH.read_text(encoding="utf-8"))

    # Create a bare origin repo and a working clone with main + an unmerged feature commit
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "--bare", "--initial-branch=main", str(origin)], check=True, capture_output=True)
    subprocess.run(["git", "clone", str(origin), str(work)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@example.com"], cwd=work, check=True)
    subprocess.run(["git", "config", "user.name", "CI"], cwd=work, check=True)

    (work / "README.md").write_text("main commit\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=work, check=True)
    subprocess.run(["git", "push", "-u", "origin", "main"], cwd=work, check=True, capture_output=True)
    main_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=work, text=True).strip()

    def _run_validation(event_name: str, ref_name: str, sha: str) -> tuple[subprocess.CompletedProcess[str], str]:
        gh_out = tmp_path / f"github_output_{event_name}_{ref_name.replace('/', '_')}"
        gh_out.write_text("", encoding="utf-8")
        env = os.environ.copy()
        env.update(
            {
                "GITHUB_EVENT_NAME": event_name,
                "GITHUB_REF_NAME": ref_name,
                "GITHUB_SHA": sha,
                "GITHUB_OUTPUT": str(gh_out),
            }
        )
        res = subprocess.run(["bash", "-c", script], cwd=work, env=env, capture_output=True, text=True)
        return res, gh_out.read_text(encoding="utf-8")

    # 1. Valid semver tag on origin/main succeeds and emits label=v1.2.3
    res_ok, out_ok = _run_validation("push", "v1.2.3", main_sha)
    assert res_ok.returncode == 0, res_ok.stderr
    assert "label=v1.2.3\n" in out_ok

    # 2. Malformed slash tag v1/beta fails immediately
    res_slash, _ = _run_validation("push", "v1/beta", main_sha)
    assert res_slash.returncode != 0
    assert "Invalid release tag" in res_slash.stderr

    # 3. Non-semver pre-release tag fails immediately
    res_pre, _ = _run_validation("push", "v1.2.3-rc1", main_sha)
    assert res_pre.returncode != 0
    assert "Invalid release tag" in res_pre.stderr

    # 4. workflow_dispatch dry-run succeeds and emits sanitized label=dry-run
    res_dry, out_dry = _run_validation("workflow_dispatch", "main", main_sha)
    assert res_dry.returncode == 0, res_dry.stderr
    assert "label=dry-run\n" in out_dry

    # 5. Valid semver tag on an unmerged branch commit (not an ancestor of origin/main) fails
    subprocess.run(["git", "checkout", "-b", "feature-unmerged"], cwd=work, check=True, capture_output=True)
    (work / "unmerged.txt").write_text("unmerged\n", encoding="utf-8")
    subprocess.run(["git", "add", "unmerged.txt"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-m", "unmerged feature"], cwd=work, check=True)
    feat_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=work, text=True).strip()

    res_unmerged, _ = _run_validation("push", "v1.2.4", feat_sha)
    assert res_unmerged.returncode != 0
    assert "not an ancestor of origin/main" in res_unmerged.stderr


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
    # 1. All 13 jobs across all 3 workflows must define explicit timeout-minutes
    expected_timeouts = {
        CI_WORKFLOW_PATH: {
            "test": 15,
            "lint": 5,
            "n8n-drift-check": 5,
            "zola-site-parity": 20,
            "docker-build": 15,
            "postgres-s3-integration": 15,
        },
        ENCODING_WORKFLOW_PATH: {
            "encoding-check": 5,
        },
        WORKFLOW_PATH: {
            "test": 15,
            "lint": 5,
            "n8n-drift-check": 5,
            "encoding-check": 5,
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

    # 3. ci.yml and release.yml must key pip cache on requirements-dev.txt + pyproject.toml and use pinned installs
    for wf_path in (CI_WORKFLOW_PATH, WORKFLOW_PATH):
        wf_text = wf_path.read_text(encoding="utf-8")
        assert 'cache-dependency-path: ".github/workflows/ci.yml"' not in wf_text
        assert not re.search(
            r"pip install[^\n]*\b(?:pytest-xdist|pytest|ruff|mypy|fonttools|brotli|pre-commit)\b",
            wf_text,
        )
        wf_jobs = _extract_workflow_jobs(wf_text)
        for job_id in ("test", "lint"):
            job_body = wf_jobs[job_id]
            assert re.search(
                r"cache-dependency-path:\s*\|\n\s+requirements-dev\.txt\n\s+pyproject\.toml\b",
                job_body,
            ), f"{wf_path.name}:{job_id} must key pip cache on requirements-dev.txt and pyproject.toml"
            assert "python -m pip install -r requirements-dev.txt" in job_body
        assert "pre-commit run --all-files" in wf_jobs["lint"]

    # 4. requirements-dev.txt must pin pytest, pytest-xdist, fonttools, brotli, ruff, mypy, and pre-commit with ==
    req_text = REQUIREMENTS_DEV_PATH.read_text(encoding="utf-8")
    assert re.search(r"^pytest==[0-9]+(?:\.[0-9]+)+$", req_text, re.MULTILINE)
    assert re.search(r"^pytest-xdist==[0-9]+(?:\.[0-9]+)+$", req_text, re.MULTILINE)
    assert re.search(r"^fonttools==[0-9]+(?:\.[0-9]+)+$", req_text, re.MULTILINE)
    assert re.search(r"^brotli==[0-9]+(?:\.[0-9]+)+$", req_text, re.MULTILINE)
    assert re.search(r"^ruff==[0-9]+(?:\.[0-9]+)+$", req_text, re.MULTILINE)
    assert re.search(r"^mypy==[0-9]+(?:\.[0-9]+)+$", req_text, re.MULTILINE)
    assert re.search(r"^pre-commit==[0-9]+(?:\.[0-9]+)+$", req_text, re.MULTILINE)


def test_ci_and_encoding_workflows_pin_actions_to_full_sha():
    ci_uses = _assert_workflow_actions_pinned(CI_WORKFLOW_PATH, min_actions=15)
    encoding_uses = _assert_workflow_actions_pinned(ENCODING_WORKFLOW_PATH, min_actions=2)

    assert len(ci_uses) == 15
    assert len(encoding_uses) == 2

    # Ensure CI workflows keep read-only top-level permissions
    for workflow_path in (CI_WORKFLOW_PATH, ENCODING_WORKFLOW_PATH):
        text = workflow_path.read_text(encoding="utf-8")
        assert re.search(r"^permissions:\n  contents: read\b", text, re.MULTILINE), (
            f"Missing read-only contents permission in {workflow_path.name}"
        )


def _parse_release_staged_paths(workflow_text: str) -> tuple[set[str], set[str]]:
    staged_files: set[str] = set()
    staged_dirs: set[str] = set()
    for line in workflow_text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("cp "):
            continue
        tokens = shlex.split(stripped)
        if not tokens or tokens[0] != "cp":
            continue
        if tokens[-1].rstrip("/") != "${STAGE_DIR}":
            continue
        flags = [tok for tok in tokens[1:-1] if tok.startswith("-")]
        sources = [tok.removeprefix("./").rstrip("/") for tok in tokens[1:-1] if not tok.startswith("-")]
        if any(flag in ("-R", "-r", "--recursive") for flag in flags):
            staged_dirs.update(sources)
        else:
            staged_files.update(sources)
    return staged_files, staged_dirs


def _is_path_staged(rel_path: str, staged_files: set[str], staged_dirs: set[str]) -> bool:
    normalized = rel_path.removeprefix("./").rstrip("/")
    if normalized in staged_files or normalized in staged_dirs:
        return True
    parts = Path(normalized).parts
    return any("/".join(parts[:i]) in staged_dirs for i in range(1, len(parts)))


def test_release_workflow_stages_required_docker_and_compose_paths():
    workflow_text = WORKFLOW_PATH.read_text(encoding="utf-8")
    staged_files, staged_dirs = _parse_release_staged_paths(workflow_text)

    assert staged_files, "Expected file cp staging command in release.yml"
    assert staged_dirs, "Expected recursive cp -R staging command in release.yml"

    for rel_file in staged_files:
        assert (ROOT / rel_file).is_file(), f"Staged file missing in repo: {rel_file}"
    for rel_dir in staged_dirs:
        assert (ROOT / rel_dir).is_dir(), f"Staged directory missing in repo: {rel_dir}"

    # 1. Every host build-context COPY source in Dockerfile (excluding multi-stage COPY --from=...)
    dockerfile_sources: list[str] = []
    for raw_line in DOCKERFILE_PATH.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^\s*COPY\s+(.+)$", raw_line, re.IGNORECASE)
        if not match:
            continue
        tokens = shlex.split(match.group(1))
        flags = [tok for tok in tokens if tok.startswith("--")]
        if any(flag.startswith("--from=") for flag in flags):
            continue
        positional = [tok for tok in tokens if not tok.startswith("--")]
        assert len(positional) >= 2, f"Unexpected COPY syntax in Dockerfile: {raw_line}"
        dockerfile_sources.extend(positional[:-1])

    assert dockerfile_sources, "Expected at least one host COPY source in Dockerfile"
    missing_docker_sources = [
        src for src in dockerfile_sources if not _is_path_staged(src, staged_files, staged_dirs)
    ]
    assert not missing_docker_sources, (
        f"Dockerfile COPY sources missing from release.yml staging: {missing_docker_sources}"
    )

    # 2. Every Git-tracked relative bind mount in docker-compose.yml
    tracked_files = set(
        subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).splitlines()
    )
    compose_lines = COMPOSE_PATH.read_text(encoding="utf-8").splitlines()
    tracked_bind_mounts: list[str] = []
    in_volumes = False
    volumes_indent = -1
    for raw_line in compose_lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if re.match(r"^volumes:\s*$", stripped):
            in_volumes = True
            volumes_indent = indent
            continue
        if in_volumes and indent <= volumes_indent:
            in_volumes = False
        if not in_volumes:
            continue
        mount_match = re.match(r'^-\s*["\']?(\./[^:"\'\s]+):', stripped)
        if not mount_match:
            continue
        host_path = mount_match.group(1).removeprefix("./").rstrip("/")
        is_tracked = host_path in tracked_files or any(
            tf.startswith(f"{host_path}/") for tf in tracked_files
        )
        if is_tracked:
            tracked_bind_mounts.append(host_path)

    assert tracked_bind_mounts, "Expected at least one Git-tracked bind mount in docker-compose.yml"
    missing_compose_mounts = [
        mount for mount in tracked_bind_mounts if not _is_path_staged(mount, staged_files, staged_dirs)
    ]
    assert not missing_compose_mounts, (
        f"Git-tracked docker-compose.yml bind mounts missing from release.yml staging: {missing_compose_mounts}"
    )

    # 3. .dockerignore and operator deployment files must be staged while dev/test files remain excluded
    for required_file in (".dockerignore", ".env.example", "README.md"):
        assert (ROOT / required_file).is_file(), f"Required release file missing in repo: {required_file}"
        assert _is_path_staged(required_file, staged_files, staged_dirs), (
            f"{required_file} must be staged in release.yml"
        )
    for required_dir in ("n8n", "mcp"):
        assert (ROOT / required_dir).is_dir(), f"Required release directory missing in repo: {required_dir}"
        assert _is_path_staged(required_dir, staged_files, staged_dirs), (
            f"{required_dir}/ must be staged in release.yml"
        )
    assert "requirements-dev.txt" not in staged_files
    assert "tests" not in staged_dirs


def _extract_n8n_live_parity_script(workflow_text: str) -> str:
    match = re.search(
        r"      - name: Verify live n8n workflow parity\n"
        r"(?:        if: .*\n)?"
        r"        shell: bash\n"
        r"        env:\n"
        r"(?:          .*\n)+?"
        r"        run: \|\n"
        r"((?:          .*\n|\n)+?)"
        r"(?=\n  [A-Za-z0-9_-]+:|\n      - name: |\Z)",
        workflow_text,
    )
    assert match, "Could not locate Verify live n8n workflow parity script"
    lines = match.group(1).splitlines()
    return "\n".join(line[10:] if line.startswith(" " * 10) else line for line in lines) + "\n"


def test_live_n8n_parity_steps_fail_closed_on_protected_runs():
    release_text = WORKFLOW_PATH.read_text(encoding="utf-8")
    release_script = _extract_n8n_live_parity_script(release_text)

    # Release workflow must always fail closed (exit 1) when N8N_API_URL or N8N_API_KEY is missing/blank
    for api_url, api_key in (("", ""), ("https://n8n.example.com", ""), ("", "secret"), ("   ", "   ")):
        env = os.environ.copy()
        env["N8N_API_URL"] = api_url
        env["N8N_API_KEY"] = api_key
        res = subprocess.run(["bash", "-c", release_script], cwd=ROOT, env=env, capture_output=True, text=True)
        assert res.returncode == 1, f"Expected release parity step to exit 1, got {res.returncode}: {res.stdout}{res.stderr}"
        assert "::error::" in res.stderr

    # CI workflow keeps pull_request runs excluded via step if: and fails closed on primary repo protected runs
    ci_text = CI_WORKFLOW_PATH.read_text(encoding="utf-8")
    ci_n8n_job = _extract_workflow_jobs(ci_text)["n8n-drift-check"]
    assert (
        "if: (github.event_name == 'push' && github.ref == 'refs/heads/main') || github.event_name == 'workflow_dispatch'"
        in ci_n8n_job
    )
    ci_script = _extract_n8n_live_parity_script(ci_text)

    env_primary = os.environ.copy()
    env_primary["GITHUB_REPOSITORY"] = "el-jefe702/spatialops-flightdeck-"
    env_primary["N8N_API_URL"] = ""
    env_primary["N8N_API_KEY"] = ""
    res_primary = subprocess.run(["bash", "-c", ci_script], cwd=ROOT, env=env_primary, capture_output=True, text=True)
    assert res_primary.returncode == 1, res_primary.stdout + res_primary.stderr
    assert "::error::" in res_primary.stderr

    env_fork = os.environ.copy()
    env_fork["GITHUB_REPOSITORY"] = "contributor-fork/spatialops-flightdeck-"
    env_fork["N8N_API_URL"] = ""
    env_fork["N8N_API_KEY"] = ""
    res_fork = subprocess.run(["bash", "-c", ci_script], cwd=ROOT, env=env_fork, capture_output=True, text=True)
    assert res_fork.returncode == 0, res_fork.stdout + res_fork.stderr
    assert "::notice::" in res_fork.stdout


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


def test_pyproject_setuptools_subpackage_discovery_and_ci_wheel_check():
    pyproject = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
    setuptools_cfg = pyproject.get("tool", {}).get("setuptools", {})
    packages_cfg = setuptools_cfg.get("packages")

    # Static [tool.setuptools] packages = [...] must not override subpackage discovery
    assert isinstance(packages_cfg, dict), (
        f"Expected [tool.setuptools.packages.find] table, got packages={packages_cfg!r}"
    )
    find_cfg = packages_cfg.get("find")
    assert isinstance(find_cfg, dict), "Missing [tool.setuptools.packages.find] section in pyproject.toml"

    include_patterns = find_cfg.get("include", [])
    exclude_patterns = find_cfg.get("exclude", [])
    assert isinstance(include_patterns, list) and "backend*" in include_patterns, (
        f"Expected 'backend*' in [tool.setuptools.packages.find] include, got {include_patterns!r}"
    )

    # Every package directory containing __init__.py under backend/ must be covered by discovery
    discovered_packages = sorted(
        ".".join(init_file.parent.relative_to(ROOT).parts)
        for init_file in (ROOT / "backend").rglob("__init__.py")
    )
    for expected_pkg in (
        "backend",
        "backend.auth",
        "backend.print_pack",
        "backend.template_schemas",
        "backend.whitelabel",
    ):
        assert expected_pkg in discovered_packages, f"Expected package directory not found: {expected_pkg}"

    for pkg in discovered_packages:
        assert any(fnmatch.fnmatchcase(pkg, pat) for pat in include_patterns), (
            f"Package {pkg!r} is not matched by [tool.setuptools.packages.find] include={include_patterns!r}"
        )
        assert not any(fnmatch.fnmatchcase(pkg, pat) for pat in exclude_patterns), (
            f"Package {pkg!r} is excluded by [tool.setuptools.packages.find] exclude={exclude_patterns!r}"
        )

    # Non-package top-level directories must not be matched by include patterns
    for non_pkg in ("tests", "scripts", "mcp", "colab"):
        assert not any(fnmatch.fnmatchcase(non_pkg, pat) for pat in include_patterns), (
            f"Non-package directory {non_pkg!r} must not match include={include_patterns!r}"
        )

    # CI test job must build the wheel and inspect it with zipfile after pytest
    ci_jobs = _extract_workflow_jobs(CI_WORKFLOW_PATH.read_text(encoding="utf-8"))
    test_job = ci_jobs["test"]
    pytest_idx = test_job.index("pytest -n auto --dist worksteal -v")
    wheel_cmd = "python -m pip wheel --no-deps --wheel-dir /tmp/dist ."
    assert wheel_cmd in test_job, "ci.yml test job is missing wheel build command"
    wheel_idx = test_job.index(wheel_cmd)
    assert wheel_idx > pytest_idx, "Wheel build and inspection step must run after pytest in ci.yml test job"
    assert "import zipfile" in test_job[wheel_idx:], "ci.yml test job must inspect the built wheel with zipfile"
    assert "zipfile.ZipFile" in test_job[wheel_idx:], "ci.yml test job must open the built wheel with zipfile.ZipFile"
