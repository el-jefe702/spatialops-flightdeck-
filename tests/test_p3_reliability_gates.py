"""Focused unit tests for Priority 3 pipeline reliability, quality gates, and RSI fixes."""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import app as flightdeck_app  # noqa: E402
import cad_router  # noqa: E402
import colab_cad_client  # noqa: E402
import db  # noqa: E402
import ollama_helpers  # noqa: E402
import recursive_self_improve as rsi  # noqa: E402
import routes_get  # noqa: E402
import routes_stage01  # noqa: E402
import routes_stage02  # noqa: E402
import routes_stage02c_04  # noqa: E402


class FakeHandler:
    def __init__(self) -> None:
        self.payload: Any = None
        self.status_code: int | None = None

    def _send_json(self, status_code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = status_code
        self.payload = payload

    @staticmethod
    def _ollama_generate(*args: Any, **kwargs: Any) -> tuple[str, str]:
        return "", "fallback"


def _load_colab_module(monkeypatch: pytest.MonkeyPatch, env_vars: dict[str, str | None]) -> Any:
    fake_fastapi = types.ModuleType("fastapi")

    class _FakeApp:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        def get(self, *a: Any, **kw: Any) -> Any:
            return lambda fn: fn

        def post(self, *a: Any, **kw: Any) -> Any:
            return lambda fn: fn

    class _FakeHTTPException(Exception):
        def __init__(self, status_code: int, detail: str) -> None:
            self.status_code = status_code
            self.detail = detail

    fake_fastapi.FastAPI = _FakeApp  # type: ignore[attr-defined]
    fake_fastapi.Depends = lambda dep: dep  # type: ignore[attr-defined]
    fake_fastapi.Header = lambda default=None: default  # type: ignore[attr-defined]
    fake_fastapi.HTTPException = _FakeHTTPException  # type: ignore[attr-defined]

    fake_hf = types.ModuleType("huggingface_hub")
    fake_llama = types.ModuleType("llama_cpp")
    fake_pydantic = types.ModuleType("pydantic")
    fake_uvicorn = types.ModuleType("uvicorn")
    fake_hf.hf_hub_download = lambda *a, **kw: ""  # type: ignore[attr-defined]
    fake_llama.Llama = object  # type: ignore[attr-defined]
    fake_pydantic.BaseModel = object  # type: ignore[attr-defined]
    fake_uvicorn.run = lambda *a, **kw: None  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "fastapi", fake_fastapi)
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hf)
    monkeypatch.setitem(sys.modules, "llama_cpp", fake_llama)
    monkeypatch.setitem(sys.modules, "pydantic", fake_pydantic)
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setenv("FLIGHTDECK_SKIP_BOOTSTRAP", "1")
    for k, v in env_vars.items():
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)

    spec = importlib.util.spec_from_file_location(
        "flightdeck_colab_cad_offcolab_test",
        REPO_ROOT / "colab" / "flightdeck_colab_cad.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_colab_module_imports_off_colab_without_creating_content_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    custom_dir = tmp_path / "lazy_models"
    mod = _load_colab_module(monkeypatch, {"FLIGHTDECK_MODEL_DIR": str(custom_dir)})
    assert mod.MODEL_DIR == custom_dir
    # Directory creation is deferred until runtime use
    assert not custom_dir.exists()
    created = mod._ensure_model_dir(custom_dir)
    assert created == custom_dir
    assert custom_dir.is_dir()

    # Without FLIGHTDECK_MODEL_DIR off-Colab, resolves to a writable fallback rather than failing
    mod_default = _load_colab_module(monkeypatch, {"FLIGHTDECK_MODEL_DIR": None})
    assert str(mod_default.MODEL_DIR) != ""
    ensured = mod_default._ensure_model_dir(Path("/nonexistent_readonly_root/flightdeck_models"))
    assert ensured.is_dir()


def test_shared_state_lock_identity_across_app_and_routes() -> None:
    assert flightdeck_app.STATE_LOCK is db.STATE_LOCK
    assert routes_get.STATE_LOCK is db.STATE_LOCK
    assert routes_stage01.STATE_LOCK is db.STATE_LOCK
    assert routes_stage02.STATE_LOCK is db.STATE_LOCK
    assert routes_stage02c_04.STATE_LOCK is db.STATE_LOCK


@pytest.mark.parametrize(
    "bad_branch",
    [
        "--upload-pack=touch /tmp/pwn",
        "-f",
        "-B",
        "feat..evil",
        "feat//double",
        "bad branch",
        "trailing/",
        "branch.lock",
        "/leading-slash",
    ],
)
def test_stage_branch_rejects_git_flag_injection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bad_branch: str,
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    db.init_db()

    handler = FakeHandler()
    routes_stage01.handle_post_stage01(
        handler,
        "/api/rsi/run",
        {"approve_mutations": True, "stage_branch": bad_branch},
    )
    assert handler.status_code == 400
    assert handler.payload["error"] == "invalid_stage_branch"

    with pytest.raises(ValueError):
        rsi.validate_git_branch_name(bad_branch)


def test_stage_branch_accepts_valid_git_branch_names() -> None:
    assert rsi.validate_git_branch_name("") == ""
    assert rsi.validate_git_branch_name("rsi/cycle-1") == "rsi/cycle-1"
    assert rsi.validate_git_branch_name("feature/p3_gate.v1") == "feature/p3_gate.v1"


def test_stage02_generate_uses_cad_router_and_enforces_schema(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    db.init_db()
    db.create_matter(
        "internal",
        "MAT-20261225-010",
        entity="SpatialOps",
        nickname="SOAC Angled Console",
        intake_summary="Sloped desktop console housing for telemetry display",
    )
    db.update_state("internal", {"matter_id": "MAT-20261225-010", "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)

    called: dict[str, Any] = {}
    orig_render = cad_router.render_sandboxed_scad

    def spy_render(archetype_id: str, entity: str, params: Any, job_dir: str, header_comment: str = "") -> str:
        called["archetype_id"] = archetype_id
        called["entity"] = entity
        called["params"] = params
        return orig_render(archetype_id, entity, params, job_dir, header_comment)

    monkeypatch.setattr(cad_router, "render_sandboxed_scad", spy_render)
    db.update_state("internal", {"matter_id": "MAT-20261225-010", "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)

    handler = FakeHandler()
    routes_stage02.handle_post_stage02(
        handler,
        "/api/stage02/generate",
        {
            "tenant_id": "internal",
            "matter_id": "MAT-20261225-010",
            "kind": "cad",
            "cad_archetype": "angled_console",
            "cad_params": {"dim_width": 220, "tol_fit": 0.2},
        },
    )
    assert handler.status_code == 200
    assert called["archetype_id"] == "angled_console"
    assert called["entity"] == "spatialops"
    assert called["params"]["dim_width"] == 220.0
    assert handler.payload["cad_archetype"] == "angled_console"

    scad_file = tmp_path / "data" / "tenants" / "internal" / "MAT-20261225-010" / "MAT-20261225-010_Parametric_v1.1.scad"
    assert scad_file.is_file()
    scad_text = scad_file.read_text(encoding="utf-8")
    assert "dim_width = 220.0;" in scad_text
    assert "ring_dish_base" not in scad_text

    # Out-of-bounds parameter is rejected by cad_router gate
    bad_handler = FakeHandler()
    routes_stage02.handle_post_stage02(
        bad_handler,
        "/api/stage02/generate",
        {
            "tenant_id": "internal",
            "matter_id": "MAT-20261225-010",
            "kind": "cad",
            "cad_archetype": "angled_console",
            "cad_params": {"dim_width": 9999},
        },
    )
    assert bad_handler.status_code == 400
    assert bad_handler.payload["error"] == "CAD_ROUTER_REJECTED"


def test_stage02_revise_preserves_non_tree_geometry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    db.init_db()
    db.create_matter(
        "internal",
        "MAT-20261225-011",
        entity="SpatialOps",
        nickname="Telemetry Enclosure",
        intake_summary="Rugged waterproof enclosure box with M3 mounts",
    )
    db.update_state("internal", {"matter_id": "MAT-20261225-011", "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)

    gen_handler = FakeHandler()
    routes_stage02.handle_post_stage02(
        gen_handler,
        "/api/stage02/generate",
        {"tenant_id": "internal", "matter_id": "MAT-20261225-011", "kind": "cad", "cad_archetype": "enclosure_box"},
    )
    assert gen_handler.status_code == 200

    rev_handler = FakeHandler()
    routes_stage02.handle_post_stage02(
        rev_handler,
        "/api/stage02/revise",
        {
            "tenant_id": "internal",
            "matter_id": "MAT-20261225-011",
            "feedback": "Thicken walls to 4mm for drop resistance",
            "cad_params": {"dim_wall": 4.0},
        },
    )
    assert rev_handler.status_code == 200
    assert rev_handler.payload["revision"] == "v1.2"
    assert rev_handler.payload["preserved_geometry"] is True

    rev_scad = tmp_path / "data" / "tenants" / "internal" / "MAT-20261225-011" / "MAT-20261225-011_Parametric_v1.2.scad"
    assert rev_scad.is_file()
    txt = rev_scad.read_text(encoding="utf-8")
    import re
    assert re.search(r"dim_wall\s*=\s*4\.0;", txt)
    assert "rounded_box" in txt
    assert "ring_dish_base" not in txt
    assert "trunk_half_2d" not in txt
    assert "Jewelry Tree" not in txt


def test_stage02c_enforces_reference_photo_gate(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import subprocess

    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    db.init_db()
    db.create_matter("internal", "MAT-20261225-012", entity="SpatialOps", nickname="Ref Gate Test")
    db.update_state(
        "internal",
        {"matter_id": "MAT-20261225-012", "revision": "v1.2", "gates": {"03-m1": "APPROVED", "02": "REVISED_V1_2"}},
        allow_quote_approval=True,
    )

    # Without reference photo on v1.2, Stage 02c must HOLD with 422
    h_missing = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h_missing,
        "/api/stage02c/compile",
        {"tenant_id": "internal", "matter_id": "MAT-20261225-012"},
    )
    assert h_missing.status_code == 422
    assert h_missing.payload["status"] == "HOLD"
    assert any("REFERENCE_PHOTO_REQUIRED" in issue for issue in h_missing.payload["issues"])

    # Empty 0-byte photo must still fail validation
    mdir = tmp_path / "data" / "tenants" / "internal" / "MAT-20261225-012"
    mdir.mkdir(parents=True, exist_ok=True)
    empty_img = mdir / "ref_empty.png"
    empty_img.write_bytes(b"")
    h_empty = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h_empty,
        "/api/stage02c/compile",
        {"tenant_id": "internal", "matter_id": "MAT-20261225-012", "require_reference_photo": True},
    )
    assert h_empty.status_code == 422
    assert any("REFERENCE_PHOTO_REQUIRED" in issue for issue in h_empty.payload["issues"])

    # Attaching a valid non-empty reference photo clears the gate
    (mdir / "client_reference.png").write_bytes(b"\x89PNG\r\n\x1a\nfake-png-bytes")

    def fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (mock)\n", stderr="")
        # Typst compile writes the output PDF at the final positional argument
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\n%mock\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    h_ok = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h_ok,
        "/api/stage02c/compile",
        {"tenant_id": "internal", "matter_id": "MAT-20261225-012", "require_reference_photo": True},
    )
    assert h_ok.status_code == 200
    assert h_ok.payload["status"] == "PASS"


def test_rsi_evaluate_fitness_reads_sqlite_and_scans_routes_and_js(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "DB_PATH", str(db_path))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(data_dir / "rsi_ledger.json"))
    monkeypatch.setattr(rsi, "STATE_PATH", str(data_dir / "pipeline_state.json"))

    db.init_db()
    db.seed_demo_matter()
    # Seeded SQLite DB has P1 & P2 HARDENED and idempotency_locked=1 -> full 15/15 triage_closure
    ev_clean = rsi.evaluate_fitness()
    assert ev_clean["breakdown"]["triage_closure"] == 15.0
    assert not (data_dir / "pipeline_state.json").exists()

    # Recording a hard failure opens a P1 triage item in SQLite -> evaluate_fitness reflects it immediately
    db.record_hard_failure("internal", "MAT-20261216-001", "CAD wall collision")
    ev_open_p1 = rsi.evaluate_fitness()
    assert ev_open_p1["breakdown"]["triage_closure"] < 15.0
    assert any(f["id"] == "TRIAGE_P1_OPEN" for f in ev_open_p1["findings"])

    # Inner-quality scan covers backend/routes_*.py and active flightdeck-*.js files
    scanned_files = {f["file"] for f in ev_clean["inner_quality"]["files"]}
    assert "backend/routes_get.py" in scanned_files
    assert "backend/routes_stage01.py" in scanned_files
    assert "backend/routes_stage02.py" in scanned_files
    assert "backend/routes_stage02c_04.py" in scanned_files
    assert "stitch_spatialops_flightdeck_dashboard/assets/flightdeck-core.js" in scanned_files
    assert "stitch_spatialops_flightdeck_dashboard/assets/flightdeck-stage02.js" in scanned_files
    assert "stitch_spatialops_flightdeck_dashboard/assets/flightdeck-actions.js" in scanned_files


def test_colab_cad_client_reuses_shared_ollama_circuit_breaker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ollama_helpers.reset_ollama_circuit_breaker()
    monkeypatch.delenv("FLIGHTDECK_COLAB_URL", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "15.0")

    calls = {"n": 0}

    def fail_post(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls["n"] += 1
        raise TimeoutError("ollama down")

    monkeypatch.setattr(colab_cad_client, "_post_json", fail_post)

    # First call attempts Ollama, fails, and trips shared breaker
    with pytest.raises(RuntimeError, match="Ollama fallback failed: ollama down"):
        colab_cad_client.generate_cad("test bracket")
    assert calls["n"] == 1
    assert ollama_helpers.is_ollama_circuit_open() is True

    # Second call within cooldown fast-fails without calling _post_json again
    with pytest.raises(RuntimeError, match="circuit breaker open"):
        colab_cad_client.generate_cad("test bracket 2")
    assert calls["n"] == 1

    ollama_helpers.reset_ollama_circuit_breaker()
