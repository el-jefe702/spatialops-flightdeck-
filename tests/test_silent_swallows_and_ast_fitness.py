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
        f"backend/{p.name}" for p in (REPO_ROOT / "backend").glob("*.py")
    }
    expected_scripts = {
        f"scripts/{p.name}" for p in (REPO_ROOT / "scripts").glob("*.py")
    }
    expected_js = {
        f"stitch_spatialops_flightdeck_dashboard/assets/{m}" for m in rsi.FLIGHTDECK_JS_MODULES
    }
    assert len(expected_backend) >= 16
    assert "backend/billing.py" in scanned
    assert "backend/stage_guards.py" in scanned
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
