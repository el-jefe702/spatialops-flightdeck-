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
COMPOSE_PATH = ROOT / "docker-compose.yml"
DOCKERFILE_PATH = ROOT / "Dockerfile"
SELF_REPAIR_PATH = ROOT / "scripts" / "self_repair.sh"
ASSETS_MANIFEST_PATH = ROOT / "scripts" / "assets.sha256"
COLAB_SCRIPT_PATH = ROOT / "colab" / "flightdeck_colab_cad.py"
NGINX_CONF_PATH = ROOT / "nginx.conf"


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
    fake_llama = types.ModuleType("llama_cpp")
    fake_pydantic = types.ModuleType("pydantic")
    fake_uvicorn = types.ModuleType("uvicorn")
    fake_hf.hf_hub_download = lambda *a, **kw: ""
    fake_llama.Llama = object
    fake_pydantic.BaseModel = object
    fake_uvicorn.run = lambda *a, **kw: None

    monkeypatch.setitem(sys.modules, "fastapi", fake_fastapi)
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hf)
    monkeypatch.setitem(sys.modules, "llama_cpp", fake_llama)
    monkeypatch.setitem(sys.modules, "pydantic", fake_pydantic)
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setenv("FLIGHTDECK_SKIP_BOOTSTRAP", "1")

    spec = importlib.util.spec_from_file_location("flightdeck_colab_cad_supply_chain", COLAB_SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_release_workflow_permissions_pinning_and_provenance():
    text = WORKFLOW_PATH.read_text(encoding="utf-8")

    # Triggered on v* tags
    assert re.search(r"tags:\s*\n\s*-\s*['\"]?v\*['\"]?", text), "release.yml must trigger on v* tag pushes"

    # Top-level permissions must be read-only (contents: read)
    top_perm_match = re.search(r"^permissions:\n((?:  [^\n]+\n)+)", text, re.MULTILINE)
    assert top_perm_match, "Top-level permissions block missing"
    top_perm_block = top_perm_match.group(1)
    assert "contents: read" in top_perm_block
    assert ": write" not in top_perm_block, "Top-level permissions must not grant write access"

    # Job-level publish permissions
    for perm in ("packages: write", "id-token: write", "attestations: write", "contents: write"):
        assert perm in text, f"Expected job-scoped permission {perm}"

    # Every third-party action must be pinned to a full 40-char commit SHA
    uses_refs = re.findall(r"^\s*uses:\s*([^\s#]+)", text, re.MULTILINE)
    assert len(uses_refs) >= 8, f"Expected workflow actions, found {uses_refs}"
    for ref in uses_refs:
        assert re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$", ref), (
            f"Action {ref!r} is not pinned to a full 40-character commit SHA"
        )

    # Required GHCR image, SHA256SUMS, and SLSA build provenance
    assert "ghcr.io/el-jefe702/spatialops-flightdeck-" in text
    assert "actions/attest-build-provenance@" in text
    assert "SHA256SUMS" in text
    assert "softprops/action-gh-release@" in text

    # Upload artifact names must be unique
    upload_names = re.findall(
        r"actions/upload-artifact@[0-9a-f]{40}[^\n]*\n\s+with:\n(?:\s+[^\n]+\n)*?\s+name:\s*([^\n]+)",
        text,
    )
    assert len(upload_names) >= 1
    assert len(upload_names) == len(set(upload_names)), f"Duplicate upload-artifact names: {upload_names}"


def test_docker_compose_pins_images_and_supports_ghcr_digest():
    text = COMPOSE_PATH.read_text(encoding="utf-8")
    assert ":latest" not in text, "docker-compose.yml must not reference mutable :latest tags"
    assert re.search(
        r"image:\s*cloudflare/cloudflared:\d{4}\.\d+\.\d+@sha256:[0-9a-f]{64}",
        text,
    ), "cloudflare/cloudflared must be pinned to a version tag and SHA-256 digest"
    assert "${FLIGHTDECK_IMAGE:-" in text, "spatialops-flightdeck must support pinned GHCR digest via FLIGHTDECK_IMAGE"
    assert "build:" in text and "dockerfile: Dockerfile" in text, "Local build fallback must be preserved"


def test_dockerfile_pins_base_images_and_verifies_all_six_fonts():
    text = DOCKERFILE_PATH.read_text(encoding="utf-8")
    from_lines = re.findall(r"^FROM\s+([^\s]+)", text, re.MULTILINE)
    assert len(from_lines) >= 2
    for img in from_lines:
        assert re.search(r"@sha256:[0-9a-f]{64}$", img), f"Base image {img!r} must be pinned by SHA-256 digest"

    expected_fonts = (
        "SpaceGrotesk.ttf",
        "UnifrakturMaguntia-Book.ttf",
        "UnifrakturCook-Bold.ttf",
        "Barlow-Regular.ttf",
        "Barlow-Bold.ttf",
        "Lora-Italic.ttf",
    )
    for font in expected_fonts:
        assert font in text
        assert f"/usr/share/fonts/truetype/flightdeck/{font}" in text
    assert "|| true" not in text, "Dockerfile must not silently ignore font download or verification failures"
    assert text.count("sha256sum -c -") >= 3, "Dockerfile must verify Tailwind CLI, Typst, and font SHA-256 checksums"


def test_assets_manifest_matches_checked_in_files():
    result = subprocess.run(
        ["sha256sum", "-c", str(ASSETS_MANIFEST_PATH)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"Asset manifest check failed:\n{result.stdout}\n{result.stderr}"


def test_self_repair_static_guards_and_nginx_healthz_intact():
    repair_text = SELF_REPAIR_PATH.read_text(encoding="utf-8")
    assert 'source "${ENV_FILE}"' not in repair_text
    assert "fonts.googleapis.com/css2" not in repair_text
    assert "cdn.tailwindcss.com" not in repair_text or "re.sub" in repair_text
    assert "/api/health" in repair_text
    assert '"spatialops-flightdeck-api"' in repair_text

    nginx_text = NGINX_CONF_PATH.read_text(encoding="utf-8")
    assert "location = /healthz" in nginx_text
    assert 'return 200 \'{"status":"ok","service":"spatialops-flightdeck"}\';' in nginx_text


def test_self_repair_env_parser_blocks_shell_injection(tmp_path):
    pwn_marker = tmp_path / "pwned"
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"INJECT=$(touch {pwn_marker})\n"
        f"BACKTICK=`touch {pwn_marker}`\n"
        f"FLIGHTDECK_PORT=\"8729\"\n",
        encoding="utf-8",
    )
    # Source only the parse_env_port function from scripts/self_repair.sh
    script = (
        f"eval \"$(awk '/^parse_env_port\\(\\)/,/^\\}}/' '{SELF_REPAIR_PATH}')\"\n"
        f"log() {{ :; }}\n"
        f"parse_env_port '{env_file}'\n"
    )
    res = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    assert res.stdout.strip() == "8729"
    assert not pwn_marker.exists(), ".env shell metacharacters were executed!"

    # Also test malicious value inside FLIGHTDECK_PORT itself
    env_file.write_text(f"FLIGHTDECK_PORT=8729; touch {pwn_marker}\n", encoding="utf-8")
    res2 = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    assert res2.stdout.strip() == ""
    assert not pwn_marker.exists(), "Shell metacharacters in FLIGHTDECK_PORT were executed!"


def _make_mini_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy2(SELF_REPAIR_PATH, repo / "scripts" / "self_repair.sh")
    shutil.copy2(ASSETS_MANIFEST_PATH, repo / "scripts" / "assets.sha256")
    shutil.copytree(
        ROOT / "stitch_spatialops_flightdeck_dashboard",
        repo / "stitch_spatialops_flightdeck_dashboard",
    )
    return repo


def test_self_repair_rejects_tampered_tailwind_and_fonts(tmp_path):
    repo = _make_mini_repo(tmp_path)

    # 1. Tamper with tailwind.min.css -> must fail non-zero
    tw = repo / "stitch_spatialops_flightdeck_dashboard" / "assets" / "vendor" / "tailwind.min.css"
    tw.write_text("/* tampered */", encoding="utf-8")
    res = subprocess.run(["bash", str(repo / "scripts" / "self_repair.sh")], capture_output=True, text=True)
    assert res.returncode != 0
    assert "SHA-256 verification failed" in res.stderr

    # Restore tailwind.min.css, tamper with a font binary -> must fail non-zero
    shutil.copy2(ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "vendor" / "tailwind.min.css", tw)
    font = repo / "stitch_spatialops_flightdeck_dashboard" / "assets" / "fonts" / "font_27e1b5c320.woff2"
    font.write_bytes(b"TAMPERED_FONT_BYTES")
    res2 = subprocess.run(["bash", str(repo / "scripts" / "self_repair.sh")], capture_output=True, text=True)
    assert res2.returncode != 0
    assert "SHA-256 verification failed" in res2.stderr


def test_self_repair_exits_nonzero_on_api_health_timeout(tmp_path):
    repo = _make_mini_repo(tmp_path)
    (repo / ".env").write_text("FLIGHTDECK_PORT=8731\n", encoding="utf-8")

    # Provide stub docker, ss, curl in PATH so /api/health always fails and times out quickly
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    for name, body in (
        ("docker", "#!/usr/bin/env bash\nif [[ \"$1\" == \"inspect\" ]]; then echo true; exit 0; fi\nif [[ \"$1\" == \"port\" ]]; then echo '127.0.0.1:8731'; exit 0; fi\nexit 0\n"),
        ("ss", "#!/usr/bin/env bash\nexit 0\n"),
        ("curl", "#!/usr/bin/env bash\nexit 7\n"),
    ):
        p = stub_bin / name
        p.write_text(body, encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IXUSR)

    env = os.environ.copy()
    env["PATH"] = f"{stub_bin}:{env['PATH']}"
    env["FLIGHTDECK_HEALTH_TIMEOUT"] = "1"
    env.pop("FLIGHTDECK_PORT", None)

    res = subprocess.run(
        ["bash", str(repo / "scripts" / "self_repair.sh")],
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "Timed out" in res.stderr and "/api/health" in res.stderr


def test_colab_pins_packages_and_rejects_mismatched_cloudflared_sha256(monkeypatch, tmp_path):
    mod = _load_colab_module(monkeypatch)

    # All 5 packages pinned with exact versions
    assert len(mod.PINNED_PIP_PACKAGES) == 5
    for pkg in mod.PINNED_PIP_PACKAGES:
        assert "==" in pkg, f"Package {pkg!r} must be pinned with =="
    colab_text = COLAB_SCRIPT_PATH.read_text(encoding="utf-8")
    assert '"--upgrade"' not in colab_text
    assert "releases/latest" not in colab_text
    assert re.match(r"^[0-9a-f]{64}$", mod.CLOUDFLARED_SHA256)

    # Test mismatch aborts BEFORE chmod +x
    target = tmp_path / "cloudflared"
    calls = []
    real_run = subprocess.run

    def _fake_run(cmd, *a, **kw):
        calls.append(cmd)
        if cmd[0] == "wget":
            out_idx = cmd.index("-O") + 1
            Path(cmd[out_idx]).write_bytes(b"corrupted-binary-payload")
            return types.SimpleNamespace(returncode=0)
        return real_run(cmd, *a, **kw)

    monkeypatch.setattr(mod.subprocess, "run", _fake_run)
    with pytest.raises((subprocess.CalledProcessError, RuntimeError)):
        mod._install_cloudflared(target_path=target)

    assert not any(cmd[0] == "chmod" for cmd in calls), "chmod +x must not run when SHA-256 verification fails"
    assert not target.exists()
    assert not target.with_name(f".{target.name}.tmp").exists()

    # Test valid SHA-256 succeeds and runs chmod +x
    valid_payload = b"valid-cloudflared-binary"
    valid_sha = hashlib.sha256(valid_payload).hexdigest()
    calls.clear()

    def _fake_run_valid(cmd, *a, **kw):
        calls.append(cmd)
        if cmd[0] == "wget":
            out_idx = cmd.index("-O") + 1
            Path(cmd[out_idx]).write_bytes(valid_payload)
            return types.SimpleNamespace(returncode=0)
        return real_run(cmd, *a, **kw)

    monkeypatch.setattr(mod.subprocess, "run", _fake_run_valid)
    mod._install_cloudflared(target_path=target, expected_sha256=valid_sha)
    assert any(cmd[0] == "chmod" and "+x" in cmd for cmd in calls)
    assert target.exists()
    assert target.read_bytes() == valid_payload
    assert os.access(target, os.X_OK)
