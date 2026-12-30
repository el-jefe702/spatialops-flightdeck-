"""Regression tests for silent-swallow elimination, POST JSON hardening, AST audit, and RSI fitness coupling."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import app as backend_app  # noqa: E402
import ast_quality_audit  # noqa: E402
import db  # noqa: E402
import recursive_self_improve as rsi  # noqa: E402
import routes_stage01  # noqa: E402
import routes_stage02  # noqa: E402


class _CapturingHandler(backend_app.FlightDeckAPIHandler):
    """Minimal FlightDeckAPIHandler harness for unit-testing _read_json_body and do_POST."""

    def __init__(self, path: str, headers: dict[str, str], rfile: Any) -> None:
        self.path = path
        self.headers = headers  # type: ignore[assignment]
        self.rfile = rfile
        self.sent: list[tuple[int, Any]] = []

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.sent.append((code, payload))


def _enable_local_auth_opt_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "127.0.0.1")


def test_post_malformed_json_returns_400_and_logs_stderr(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _enable_local_auth_opt_out(monkeypatch)
    raw = b'{"prompt": "truncated'
    handler = _CapturingHandler(
        "/api/ollama/embeddings",
        {"Content-Length": str(len(raw))},
        io.BytesIO(raw),
    )
    handler.do_POST()
    assert len(handler.sent) == 1
    code, payload = handler.sent[0]
    assert code == 400
    assert payload["error"] == "invalid_json"
    err = capsys.readouterr().err
    assert "POST /api/ollama/embeddings rejected (400)" in err
    assert "JSONDecodeError" in err


def test_post_non_object_json_returns_400_and_logs_stderr(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _enable_local_auth_opt_out(monkeypatch)
    raw = b'[1, 2, 3]'
    handler = _CapturingHandler(
        "/api/ollama/embeddings",
        {"Content-Length": str(len(raw))},
        io.BytesIO(raw),
    )
    handler.do_POST()
    assert len(handler.sent) == 1
    code, payload = handler.sent[0]
    assert code == 400
    assert payload["error"] == "invalid_json_object"
    assert "expected JSON object" in capsys.readouterr().err


def test_post_invalid_utf8_returns_400_and_logs_stderr(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _enable_local_auth_opt_out(monkeypatch)
    raw = b"\xff\xfe\xfd"
    handler = _CapturingHandler(
        "/api/ollama/embeddings",
        {"Content-Length": str(len(raw))},
        io.BytesIO(raw),
    )
    handler.do_POST()
    assert len(handler.sent) == 1
    code, payload = handler.sent[0]
    assert code == 400
    assert payload["error"] == "invalid_json"
    assert "UnicodeDecodeError" in capsys.readouterr().err


def test_post_oversized_content_length_returns_413_before_reading_body(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _enable_local_auth_opt_out(monkeypatch)

    class _ExplodingReader:
        def read(self, _n: int = -1) -> bytes:
            raise AssertionError("rfile.read() must not be called when Content-Length exceeds 20_971_520")

    oversized = backend_app.MAX_JSON_BODY_BYTES + 1
    handler = _CapturingHandler(
        "/api/ollama/embeddings",
        {"Content-Length": str(oversized)},
        _ExplodingReader(),
    )
    handler.do_POST()
    assert len(handler.sent) == 1
    code, payload = handler.sent[0]
    assert code == 413
    assert payload["error"] == "payload_too_large"
    assert payload["max_bytes"] == 20_971_520
    assert "rejected (413)" in capsys.readouterr().err


@pytest.mark.parametrize("bad_len", ["not-a-number", "-5"])
def test_post_invalid_content_length_returns_400(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    bad_len: str,
) -> None:
    _enable_local_auth_opt_out(monkeypatch)
    handler = _CapturingHandler(
        "/api/ollama/embeddings",
        {"Content-Length": bad_len},
        io.BytesIO(b"{}"),
    )
    handler.do_POST()
    assert len(handler.sent) == 1
    code, payload = handler.sent[0]
    assert code == 400
    assert payload["error"] == "invalid_content_length"
    assert "rejected (400)" in capsys.readouterr().err


def test_post_empty_body_returns_empty_dict() -> None:
    h_absent = _CapturingHandler("/api/state", {}, io.BytesIO(b""))
    assert h_absent._read_json_body() == {}
    assert h_absent.sent == []

    h_zero = _CapturingHandler("/api/state", {"Content-Length": "0"}, io.BytesIO(b""))
    assert h_zero._read_json_body() == {}
    assert h_zero.sent == []


def test_verify_rs256_jwk_logs_warning_without_leaking_key_material(
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret_n = "SUPER_SECRET_MODULUS_MATERIAL_12345"
    ok = backend_app._verify_rs256_jwk(
        b"header.payload",
        b"sig",
        {"kty": "RSA", "kid": "key-42", "n": f"\u00e9{secret_n}", "e": "AQAB"},
    )
    assert ok is False
    err = capsys.readouterr().err
    assert "JWK RSA key decode failed" in err
    assert "kid=key-42" in err
    assert secret_n not in err


def test_stage01_discover_invalid_ollama_json_logs_and_falls_back(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    db.init_db()
    db.seed_demo_matter()

    class _Stage01Handler:
        def __init__(self) -> None:
            self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
            self.sent: list[tuple[int, Any]] = []

        def _ollama_generate(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
            return "{malformed json from llm", "ollama"

        def _send_json(self, code: int, payload: Any) -> None:
            self.sent.append((code, payload))

    h = _Stage01Handler()
    routes_stage01.handle_post_stage01(
        h,
        "/api/stage01/discover",
        {"matter_id": "MAT-20261216-001", "brief": "Test bracket"},
    )
    assert len(h.sent) == 1
    code, payload = h.sent[0]
    assert code == 200
    assert payload["source"] == "preset"
    assert len(payload["questions"]) >= 3
    err = capsys.readouterr().err
    assert "MAT-20261216-001" in err
    assert "JSONDecodeError" in err


def test_stage02_bom_invalid_quote_breakdown_logs_and_falls_back(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    db.init_db()
    db.create_matter("internal", "MAT-20261216-001", entity="SpatialOps")
    db.update_state(
        "internal",
        {
            "matter_id": "MAT-20261216-001",
            "quote_breakdown": "{corrupt_json",
            "gates": {"03-m1": "APPROVED"},
        },
        allow_quote_approval=True,
    )

    class _Stage02Handler:
        def __init__(self) -> None:
            self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
            self.sent: list[tuple[int, Any]] = []

        def _send_json(self, code: int, payload: Any) -> None:
            self.sent.append((code, payload))

    h = _Stage02Handler()
    routes_stage02.handle_post_stage02(
        h,
        "/api/stage02/generate",
        {"matter_id": "MAT-20261216-001", "kind": "bom"},
    )
    assert len(h.sent) == 1
    code, payload = h.sent[0]
    assert code == 200
    assert any(f.endswith(".csv") for f in payload["generated"])
    err = capsys.readouterr().err
    assert "MAT-20261216-001" in err
    assert "JSONDecodeError" in err


def test_rsi_load_json_and_sqlite_state_log_warnings_to_stderr(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bad_json = tmp_path / "broken.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    res = rsi.load_json(str(bad_json), {"fallback": True})
    assert res == {"fallback": True}
    assert "Failed to load JSON" in capsys.readouterr().err

    bad_db = tmp_path / "flightdeck.db"
    bad_db.write_bytes(b"not a sqlite database")
    monkeypatch.setattr(rsi, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(rsi, "DB_PATH", str(bad_db))
    assert rsi._read_sqlite_pipeline_state() is None
    assert "Failed to read SQLite state" in capsys.readouterr().err


def test_audit_inner_quality_full_coverage_and_zero_swallows() -> None:
    iq = rsi.audit_inner_quality()
    for key in (
        "framework",
        "silent_swallows_total",
        "lessons_indexed",
        "failed_hard_count",
        "cad_template_mismatches",
        "flares_total",
        "files",
        "flares",
        "review_focus",
    ):
        assert key in iq, f"audit_inner_quality() missing key {key!r}"

    assert iq["silent_swallows_total"] == 0
    scanned = {entry["file"] for entry in iq["files"]}

    expected_backend = {
        p.relative_to(REPO_ROOT).as_posix()
        for p in (REPO_ROOT / "backend").rglob("*.py")
        if "__pycache__" not in p.parts
    }
    expected_scripts = {
        p.relative_to(REPO_ROOT).as_posix()
        for p in (REPO_ROOT / "scripts").rglob("*.py")
        if "__pycache__" not in p.parts
    }
    expected_js = {
        p.relative_to(REPO_ROOT).as_posix()
        for p in (REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets").glob("flightdeck-*.js")
    }
    assert len(expected_backend) >= 16
    assert len(expected_js) >= 11
    assert "backend/billing.py" in scanned
    assert "backend/stage_guards.py" in scanned
    assert "backend/auth/__init__.py" in scanned
    assert "backend/print_pack/__init__.py" in scanned
    assert "backend/whitelabel/__init__.py" in scanned
    assert "backend/whitelabel/asset_generator.py" in scanned
    assert "backend/whitelabel/engine.py" in scanned
    assert "backend/whitelabel/routes.py" in scanned
    assert not any("__pycache__" in f for f in scanned)
    assert expected_backend.issubset(scanned)
    assert expected_scripts.issubset(scanned)
    assert expected_js.issubset(scanned)


def test_audit_inner_quality_detects_synthetic_silent_swallows(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (tmp_path / "backend").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "data").mkdir()

    (tmp_path / "backend" / "bad_mod.py").write_text(
        "def f():\n    try:\n        return 1\n    except Exception:\n        return {}\n",
        encoding="utf-8",
    )
    (tmp_path / "scripts" / "bare_mod.py").write_text(
        "def g():\n    try:\n        return 1\n    except:\n        pass\n",
        encoding="utf-8",
    )
    (tmp_path / "backend" / "good_mod.py").write_text(
        "import sys\ndef h():\n    try:\n        return 1\n    except Exception as exc:\n        print(exc, file=sys.stderr)\n        return None\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(rsi, "PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr(rsi, "DASHBOARD_DIR", str(tmp_path / "dash"))
    monkeypatch.setattr(rsi, "DATA_DIR", str(tmp_path / "data"))

    iq = rsi.audit_inner_quality()
    assert iq["silent_swallows_total"] == 2
    assert iq["flares_total"] == 2
    by_file = {f["file"]: f["silent_swallows"] for f in iq["files"]}
    assert by_file["backend/bad_mod.py"] == 1
    assert by_file["scripts/bare_mod.py"] == 1
    assert by_file["backend/good_mod.py"] == 0
    assert all(fl["kind"] == "QUIET_FAILURE" for fl in iq["flares"])

    # Direct AST helper check for re-raising vs unused bound exception
    assert ast_quality_audit.count_python_silent_swallows("try:\n pass\nexcept Exception:\n raise\n") == 0
    assert ast_quality_audit.count_python_silent_swallows("try:\n pass\nexcept Exception as e:\n return {}\n") == 1


def test_evaluate_fitness_couples_flares_and_preserves_clean_breakdown(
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

    clean_iq = {
        "framework": "smarr-chief-of-staff-v1",
        "silent_swallows_total": 0,
        "lessons_indexed": 0,
        "failed_hard_count": 0,
        "cad_template_mismatches": 0,
        "flares_total": 0,
        "files": [],
        "flares": [],
        "review_focus": [],
    }
    monkeypatch.setattr(rsi, "audit_inner_quality", lambda: clean_iq)
    ev_clean = rsi.evaluate_fitness()
    assert ev_clean["breakdown"]["offline_sovereignty"] == 20.0
    assert ev_clean["breakdown"]["delivery_hardening"] == 15.0
    assert ev_clean["breakdown"]["triage_closure"] == 15.0
    assert ev_clean["score"] == 100.0
    assert not any(f["id"].startswith("INNER_QUALITY_") for f in ev_clean["findings"])

    flared_iq = dict(
        clean_iq,
        silent_swallows_total=1,
        flares_total=1,
        flares=[{"kind": "QUIET_FAILURE", "file": "backend/app.py", "msg": "backend/app.py has 1 silent catch"}],
        review_focus=["backend/app.py has 1 silent catch"],
    )
    monkeypatch.setattr(rsi, "audit_inner_quality", lambda: flared_iq)
    ev_flared = rsi.evaluate_fitness()
    assert ev_flared["score"] == 98.0
    assert ev_flared["breakdown"] == ev_clean["breakdown"]
    assert any(f["id"] == "INNER_QUALITY_QUIET_FAILURE" for f in ev_flared["findings"])

    # Penalty is bounded at 10.0 even with many flares
    many_flares_iq = dict(
        clean_iq,
        flares_total=12,
        flares=[{"kind": "QUIET_FAILURE", "file": "backend/app.py", "msg": "swallow"}] * 8,
    )
    monkeypatch.setattr(rsi, "audit_inner_quality", lambda: many_flares_iq)
    ev_capped = rsi.evaluate_fitness()
    assert ev_capped["score"] == 90.0


def test_rsi_cli_status_stdout_stays_valid_json_when_warnings_logged(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "rsi_ledger.json").write_text("{corrupt", encoding="utf-8")
    env = dict(os.environ, FLIGHTDECK_DATA_DIR=str(data_dir))
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "recursive_self_improve.py"), "--status"],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    parsed = json.loads(proc.stdout)
    assert "last_evaluation" in parsed
    assert parsed["last_evaluation"]["inner_quality"]["silent_swallows_total"] == 0
    assert "Failed to load JSON" in proc.stderr


def test_ast_quality_audit_flags_suppress_bound_exc_tuples_and_raises_syntax_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # contextlib.suppress for broad exceptions (sync and async)
    assert ast_quality_audit.count_python_silent_swallows(
        "import contextlib\nwith contextlib.suppress(Exception):\n    x = 1\n"
    ) == 1
    assert ast_quality_audit.count_python_silent_swallows(
        "from contextlib import suppress\nasync def f():\n    async with suppress(BaseException):\n        pass\n"
    ) == 1
    assert ast_quality_audit.count_python_silent_swallows(
        "import contextlib\nwith contextlib.suppress(ValueError, Exception):\n    pass\n"
    ) == 1
    # Narrow suppress remains allowed
    assert ast_quality_audit.count_python_silent_swallows(
        "import contextlib\nwith contextlib.suppress(OSError):\n    pass\n"
    ) == 0

    # Bound-exception return without logging and unlogged diagnostic tuples are flagged
    assert ast_quality_audit.count_python_silent_swallows(
        "def f():\n    try:\n        return 1\n    except Exception as e:\n        return {'err': str(e)}\n"
    ) == 1
    assert ast_quality_audit.count_python_silent_swallows(
        "def f():\n    try:\n        return True, 'ok'\n    except Exception:\n        return False, 'failed'\n"
    ) == 1

    # SyntaxError raises instead of returning 0, and audit_inner_quality emits SYNTAX_ERROR flare
    with pytest.raises(SyntaxError):
        ast_quality_audit.count_python_silent_swallows("def broken(:\n    pass\n", "broken.py")

    (tmp_path / "backend" / "subpkg").mkdir(parents=True)
    (tmp_path / "backend" / "subpkg" / "__pycache__").mkdir(parents=True)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "backend" / "subpkg" / "broken.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
    (tmp_path / "backend" / "subpkg" / "__pycache__" / "ignored.py").write_text("def bad(:\n", encoding="utf-8")

    monkeypatch.setattr(rsi, "PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr(rsi, "DASHBOARD_DIR", str(tmp_path / "dash"))
    monkeypatch.setattr(rsi, "DATA_DIR", str(tmp_path / "data"))

    iq = rsi.audit_inner_quality()
    scanned = {entry["file"] for entry in iq["files"]}
    assert "backend/subpkg/broken.py" in scanned
    assert not any("__pycache__" in f for f in scanned)
    assert any(fl["kind"] == "SYNTAX_ERROR" and fl["file"] == "backend/subpkg/broken.py" for fl in iq["flares"])


def test_js_silent_catch_detector_flags_empty_comment_only_and_promise_catches(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    bad_js = (
        "try { a(); } catch (_) {}\n"
        "try { b(); } catch { /* noop */ }\n"
        "try { c(); } catch (err) {\n  // ignore error\n}\n"
        "fetch('/x').catch(function () {});\n"
        "fetch('/y').catch((err) => { /* silent */ });\n"
        "fetch('/z').catch(async err => {\n  // noop\n});\n"
    )
    assert ast_quality_audit.count_js_silent_catches(bad_js) == 6

    good_js = (
        "try { a(); } catch (err) { console.warn('[test]', err); }\n"
        "fetch('/x').catch(function () { return null; });\n"
        "fetch('/y').catch(function (err) { console.error(err); });\n"
    )
    assert ast_quality_audit.count_js_silent_catches(good_js) == 0

    (tmp_path / "backend").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "data").mkdir()
    assets_dir = tmp_path / "dash" / "assets"
    assets_dir.mkdir(parents=True)
    (assets_dir / "flightdeck-custom.js").write_text(bad_js, encoding="utf-8")

    monkeypatch.setattr(rsi, "PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr(rsi, "DASHBOARD_DIR", str(tmp_path / "dash"))
    monkeypatch.setattr(rsi, "DATA_DIR", str(tmp_path / "data"))

    iq = rsi.audit_inner_quality()
    assert iq["silent_swallows_total"] == 6
    by_file = {entry["file"]: entry["silent_swallows"] for entry in iq["files"]}
    assert by_file["dash/assets/flightdeck-custom.js"] == 6
    assert any(fl["kind"] == "QUIET_FAILURE" and fl["file"] == "dash/assets/flightdeck-custom.js" for fl in iq["flares"])


def test_audit_inner_quality_indexes_tenant_partitioned_lessons_and_scad(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (tmp_path / "backend").mkdir()
    (tmp_path / "scripts").mkdir()
    data_dir = tmp_path / "data"

    # Tenant lessons under data/tenants/<tid>/lessons/ and data/tenants/<tid>/<matter_id>/
    t1_lessons = data_dir / "tenants" / "acme" / "lessons"
    t1_lessons.mkdir(parents=True)
    (t1_lessons / "Lessons_MAT-20261216-001.md").write_text("# Post-Mortem\nStatus: FAILED_HARD\n", encoding="utf-8")

    t1_matter = data_dir / "tenants" / "acme" / "MAT-20261216-002"
    t1_matter.mkdir(parents=True)
    (t1_matter / "MAT-20261216-002_Lessons_v1.0.md").write_text("# Lesson\nFAILED_HARD regression\n", encoding="utf-8")
    (t1_matter / "MAT-20261216-002_Parametric_v1.0.scad").write_text(
        "// Parametric Enclosure / Mounting Plate\n// Project: balsa mustang glider\ncube([10,10,10]);\n",
        encoding="utf-8",
    )

    t2_lessons = data_dir / "tenants" / "beta" / "lessons"
    t2_lessons.mkdir(parents=True)
    (t2_lessons / "Lessons_MAT-20261216-003.md").write_text("# Post-Mortem\nStatus: PASSED\n", encoding="utf-8")

    monkeypatch.setattr(rsi, "PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr(rsi, "DASHBOARD_DIR", str(tmp_path / "dash"))
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))

    iq = rsi.audit_inner_quality()
    assert iq["lessons_indexed"] == 3
    assert iq["failed_hard_count"] == 2
    assert iq["cad_template_mismatches"] == 1
    flare_kinds = [fl["kind"] for fl in iq["flares"]]
    assert flare_kinds.count("FAILED_HARD_LESSON") == 2
    assert flare_kinds.count("CAD_TEMPLATE_MISMATCH") == 1
    cad_flare = next(fl for fl in iq["flares"] if fl["kind"] == "CAD_TEMPLATE_MISMATCH")
    assert cad_flare["file"] == "data/tenants/acme/MAT-20261216-002/MAT-20261216-002_Parametric_v1.0.scad"


def test_critical_flares_sort_before_entropy_bloat_in_audit_and_fitness(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    backend_dir = tmp_path / "backend"
    scripts_dir = tmp_path / "scripts"
    data_dir = tmp_path / "data"
    backend_dir.mkdir()
    scripts_dir.mkdir()
    data_dir.mkdir()

    # Create 10 >1000-line modules whose alphabetical names start with 'a_' so they would
    # crowd out critical flares without severity sorting.
    bloat_src = "x = 1\n" * 1005
    for idx in range(10):
        (backend_dir / f"a_bloat_{idx:02d}.py").write_text(bloat_src, encoding="utf-8")

    # Critical flares with alphabetically late filenames ('z_')
    (backend_dir / "z_syntax.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
    (backend_dir / "z_swallow.py").write_text(
        "def f():\n    try:\n        return 1\n    except Exception:\n        return None\n",
        encoding="utf-8",
    )
    t_matter = data_dir / "tenants" / "zeta" / "MAT-20261216-099"
    t_matter.mkdir(parents=True)
    (t_matter / "MAT-20261216-099_Lessons_v1.0.md").write_text("FAILED_HARD\n", encoding="utf-8")
    (t_matter / "MAT-20261216-099_Parametric_v1.0.scad").write_text(
        "// Parametric Enclosure / Mounting Plate\n// aircraft glider\n",
        encoding="utf-8",
    )

    dash_dir = tmp_path / "dash"
    dash_dir.mkdir()
    (dash_dir / "index.html").write_text("<!doctype html><html><body></body></html>", encoding="utf-8")

    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(rsi, "PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr(rsi, "DASHBOARD_DIR", str(dash_dir))
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "DB_PATH", str(db_path))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(data_dir / "rsi_ledger.json"))
    monkeypatch.setattr(rsi, "STATE_PATH", str(data_dir / "pipeline_state.json"))
    db.init_db()
    db.seed_demo_matter()

    iq = rsi.audit_inner_quality()
    assert iq["flares_total"] == 14
    assert len(iq["flares"]) == 8
    top_kinds = [fl["kind"] for fl in iq["flares"]]
    assert top_kinds[:4] == [
        "SYNTAX_ERROR",
        "FAILED_HARD_LESSON",
        "CAD_TEMPLATE_MISMATCH",
        "QUIET_FAILURE",
    ]
    assert top_kinds[4:] == ["ENTROPY_BLOAT"] * 4
    assert len(iq["review_focus"]) == 4
    assert "z_syntax.py" in iq["review_focus"][0]
    assert "FAILED_HARD" in iq["review_focus"][1]
    assert "generic enclosure box fallback" in iq["review_focus"][2]
    assert "z_swallow.py" in iq["review_focus"][3]

    ev = rsi.evaluate_fitness()
    iq_finding_ids = [f["id"] for f in ev["findings"] if f["id"].startswith("INNER_QUALITY_")]
    assert iq_finding_ids[:4] == [
        "INNER_QUALITY_SYNTAX_ERROR",
        "INNER_QUALITY_FAILED_HARD_LESSON",
        "INNER_QUALITY_CAD_TEMPLATE_MISMATCH",
        "INNER_QUALITY_QUIET_FAILURE",
    ]


def test_ast_quality_audit_cli_clean_fixture_and_optional_assets_dir(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "backend" / "__pycache__").mkdir(parents=True)
    (tmp_path / "scripts").mkdir(parents=True)
    (tmp_path / "backend" / "clean_mod.py").write_text(
        "import sys\ndef f():\n    try:\n        return 1\n    except Exception as exc:\n        print(exc, file=sys.stderr)\n        return 0\n",
        encoding="utf-8",
    )
    # __pycache__ must be ignored even if it contains a broken or silent file
    (tmp_path / "backend" / "__pycache__" / "ignored.py").write_text(
        "def bad(:\n",
        encoding="utf-8",
    )
    (tmp_path / "scripts" / "helper.py").write_text("x = 1\n", encoding="utf-8")

    # Passes when optional stitch_spatialops_flightdeck_dashboard/assets/ directory is absent
    rc_no_assets = ast_quality_audit.main(["--repo-root", str(tmp_path)])
    captured_no_assets = capsys.readouterr()
    assert rc_no_assets == 0
    assert "2" in captured_no_assets.out
    assert captured_no_assets.err == ""

    # Passes when clean JS target exists under stitch_spatialops_flightdeck_dashboard/assets/
    assets_dir = tmp_path / "stitch_spatialops_flightdeck_dashboard" / "assets"
    assets_dir.mkdir(parents=True)
    (assets_dir / "flightdeck-app.js").write_text(
        "try { init(); } catch (err) { console.error(err); }\n",
        encoding="utf-8",
    )
    rc_with_assets = ast_quality_audit.main(["--repo-root", str(tmp_path)])
    captured_with_assets = capsys.readouterr()
    assert rc_with_assets == 0
    assert "3" in captured_with_assets.out
    assert captured_with_assets.err == ""


def test_ast_quality_audit_cli_flags_python_swallow_js_catch_and_syntax_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 1. Python silent swallow
    py_root = tmp_path / "py_swallow"
    (py_root / "backend").mkdir(parents=True)
    (py_root / "backend" / "bad.py").write_text(
        "def f():\n    try:\n        return 1\n    except Exception:\n        pass\n",
        encoding="utf-8",
    )
    rc_py = ast_quality_audit.main(["--repo-root", str(py_root)])
    err_py = capsys.readouterr().err
    assert rc_py == 1
    assert "backend/bad.py" in err_py
    assert "silent" in err_py.lower()

    # 2. JS silent catch
    js_root = tmp_path / "js_swallow"
    assets_dir = js_root / "stitch_spatialops_flightdeck_dashboard" / "assets"
    assets_dir.mkdir(parents=True)
    (assets_dir / "flightdeck-broken.js").write_text(
        "fetch('/api').catch((err) => { /* ignore */ });\n",
        encoding="utf-8",
    )
    rc_js = ast_quality_audit.main(["--repo-root", str(js_root)])
    err_js = capsys.readouterr().err
    assert rc_js == 1
    assert "stitch_spatialops_flightdeck_dashboard/assets/flightdeck-broken.js" in err_js
    assert "silent" in err_js.lower()

    # 3. Python SyntaxError (exits 1 cleanly rather than crashing)
    syntax_root = tmp_path / "py_syntax"
    (syntax_root / "scripts").mkdir(parents=True)
    (syntax_root / "scripts" / "broken_syntax.py").write_text(
        "def broken(:\n    pass\n",
        encoding="utf-8",
    )
    rc_syntax = ast_quality_audit.main(["--repo-root", str(syntax_root)])
    err_syntax = capsys.readouterr().err
    assert rc_syntax == 1
    assert "scripts/broken_syntax.py" in err_syntax
    assert "SyntaxError" in err_syntax


def test_ast_quality_audit_cli_handles_oserror_cleanly(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "backend").mkdir(parents=True)
    unreadable = tmp_path / "backend" / "unreadable.py"
    unreadable.write_text("x = 1\n", encoding="utf-8")

    orig_read_text = Path.read_text

    def _boom(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == unreadable:
            raise OSError("permission denied")
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _boom)
    rc = ast_quality_audit.main(["--repo-root", str(tmp_path)])
    err = capsys.readouterr().err
    assert rc == 1
    assert "backend/unreadable.py" in err
    assert "OSError" in err


def test_ast_quality_audit_cli_subprocess_execution(tmp_path: Path) -> None:
    script = str(REPO_ROOT / "scripts" / "ast_quality_audit.py")
    (tmp_path / "backend").mkdir(parents=True)
    target = tmp_path / "backend" / "sample.py"
    target.write_text("x = 42\n", encoding="utf-8")

    proc_ok = subprocess.run(
        [sys.executable, script, "--repo-root", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_ok.returncode == 0
    assert "1" in proc_ok.stdout
    assert proc_ok.stderr == ""

    target.write_text(
        "def f():\n    try:\n        return 1\n    except Exception:\n        return None\n",
        encoding="utf-8",
    )
    proc_fail = subprocess.run(
        [sys.executable, script, "--repo-root", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_fail.returncode == 1
    assert "backend/sample.py" in proc_fail.stderr
