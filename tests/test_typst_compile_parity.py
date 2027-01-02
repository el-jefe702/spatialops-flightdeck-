"""End-to-end Typst 0.15.1 compile runner, build log, and SHA-256 parity tests."""
from __future__ import annotations

import ast
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.typst_container

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import branding  # noqa: E402
import db  # noqa: E402
import doc_helpers  # noqa: E402
import routes_stage02c_04  # noqa: E402
import typst_runner  # noqa: E402
import verify_typst_parity  # noqa: E402

ALL_ENTITIES: tuple[tuple[str, bool, str], ...] = (
    ("SpatialOps", False, "spatialops"),
    ("SLCreations", False, "slcreations"),
    ("Defiant Fungi", False, "defiant_fungi"),
    ("FieldIT", False, "it_whitelabel"),
    ("FieldIT-WhiteLabel", True, "it_whitelabel"),
)
_REQUIRES_TYPST = pytest.mark.skipif(
    shutil.which("typst") is None,
    reason="typst binary not installed on PATH",
)


class FakeHandler:
    def __init__(self, tenant_id: str = "internal") -> None:
        self.headers: dict[str, str] = {"X-Tenant-Id": tenant_id}
        self.path: str = ""
        self.payload: Any = None
        self.status_code: int | None = None

    def _send_json(self, status_code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = status_code
        self.payload = payload


def _init_isolated_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    db.reset_init_state()
    db.init_db()
    return data_dir


def test_routes_never_call_subprocess_check_call() -> None:
    """Static guardrail: Stage 02c and Stage 03-M2 routes must not call subprocess.check_call."""
    src = (REPO_ROOT / "backend" / "routes_stage02c_04.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "check_call":
            pytest.fail("routes_stage02c_04.py must not call subprocess.check_call")
    assert "typst_runner.compile_typst" in src


@_REQUIRES_TYPST
def test_verify_typst_version_passes_for_pinned_0_15_1() -> None:
    ver = typst_runner.verify_typst_version()
    assert "0.15.1" in ver


def test_verify_typst_version_fails_fast_on_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.14.0 (deadbeef)\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(typst_runner.TypstVersionError) as exc_info:
        typst_runner.verify_typst_version()
    assert "0.15.1" in str(exc_info.value)
    assert "0.14.0" in str(exc_info.value)


def test_verify_typst_version_fails_fast_when_binary_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(*a: Any, **kw: Any) -> Any:
        raise FileNotFoundError("typst not found")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(typst_runner.TypstVersionError) as exc_info:
        typst_runner.verify_typst_version()
    assert "0.15.1" in str(exc_info.value)
    assert exc_info.value.exit_code == 127


@_REQUIRES_TYPST
def test_compile_typst_captures_warnings_and_respects_strict_flag(tmp_path: Path) -> None:
    typ_file = tmp_path / "warn_doc.typ"
    pdf_file = tmp_path / "warn_doc.pdf"
    log_file = tmp_path / "warn_doc_build_log.json"
    typ_file.write_text('#set text(font: "NonExistentFlightDeckFont")\nHello Parity\n', encoding="utf-8")

    # Non-strict mode surfaces warnings without blocking the build
    res = typst_runner.compile_typst(
        str(typ_file),
        str(pdf_file),
        "SpatialOps",
        build_log_path=str(log_file),
        strict_warnings=False,
        creation_timestamp=1767225600,
    )
    assert res.exit_code == 0
    assert "0.15.1" in res.typst_version
    assert res.warning_count >= 1
    assert any("unknown font family" in w.lower() for w in res.warnings)
    assert len(res.pdf_sha256) == 64
    assert pdf_file.read_bytes()[:4] == b"%PDF"

    log_data = json.loads(log_file.read_text(encoding="utf-8"))
    assert log_data["entity"] == "spatialops"
    assert log_data["exit_code"] == 0
    assert log_data["pdf_sha256"] == res.pdf_sha256
    assert log_data["warning_count"] == res.warning_count
    assert "unknown font family" in log_data["stderr"].lower()
    assert log_data["timestamp"]

    # Strict mode turns warnings into a compile error
    with pytest.raises(typst_runner.TypstCompileError) as exc_info:
        typst_runner.compile_typst(
            str(typ_file),
            str(tmp_path / "warn_doc_strict.pdf"),
            "SpatialOps",
            strict_warnings=True,
            creation_timestamp=1767225600,
        )
    assert exc_info.value.warning_count >= 1
    assert "unknown font family" in exc_info.value.stderr.lower()


@_REQUIRES_TYPST
@pytest.mark.parametrize("entity_label,white_label,expected_canonical", ALL_ENTITIES)
def test_stage02c_and_stage03m2_end_to_end_compile_all_entities(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    entity_label: str,
    white_label: bool,
    expected_canonical: str,
) -> None:
    data_dir = _init_isolated_db(monkeypatch, tmp_path)
    mid = "MAT-20261225-101"
    db.create_matter(
        "internal",
        mid,
        entity=entity_label,
        nickname=f"E2E {entity_label}",
        intake_summary=f"End-to-end Typst compile verification for {entity_label}.",
    )
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"}},
        allow_quote_approval=True,
    )
    mdir = data_dir / "tenants" / "internal" / mid
    mdir.mkdir(parents=True, exist_ok=True)
    (mdir / f"{mid}_Spec_v1.1.md").write_text(verify_typst_parity.SAMPLE_SPEC_MD, encoding="utf-8")
    (mdir / f"{mid}_BOM_Pricing_v1.1.csv").write_text(verify_typst_parity.SAMPLE_BOM_CSV, encoding="utf-8")

    # Stage 02c compile route
    h02c = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h02c,
        "/api/stage02c/compile",
        {"matter_id": mid, "white_label": white_label},
    )
    assert h02c.status_code == 200, h02c.payload
    p02c = h02c.payload
    assert p02c["status"] == "PASS"
    assert p02c["exit_code"] == 0
    assert p02c["brand"] == expected_canonical
    assert "0.15.1" in p02c["typst_version"]
    assert len(p02c["pdf_sha256"]) == 64
    assert isinstance(p02c["warnings"], list)
    assert p02c["warning_count"] == len(p02c["warnings"])

    pdf02c_path = mdir / p02c["pdf_file"]
    assert pdf02c_path.is_file()
    assert pdf02c_path.read_bytes()[:4] == b"%PDF"
    assert hashlib.sha256(pdf02c_path.read_bytes()).hexdigest() == p02c["pdf_sha256"]

    log02c_path = mdir / p02c["build_log"]
    assert log02c_path.is_file()
    log02c = json.loads(log02c_path.read_text(encoding="utf-8"))
    assert log02c["entity"] == expected_canonical
    assert log02c["exit_code"] == 0
    assert log02c["pdf_sha256"] == p02c["pdf_sha256"]
    assert "0.15.1" in log02c["typst_version"]
    assert "stderr" in log02c and "timestamp" in log02c

    events_02c = p02c["state"]["events"]
    assert any(p02c["pdf_sha256"] in ev["msg"] for ev in events_02c)

    # Stage 03-M2 invoice compile route
    h03 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h03,
        "/api/stage03m2/invoice",
        {"matter_id": mid, "white_label": white_label},
    )
    assert h03.status_code == 200, h03.payload
    p03 = h03.payload
    assert p03["status"] == "DRAFT_STAGED"
    assert p03["exit_code"] == 0
    assert p03["brand"] == expected_canonical
    assert "0.15.1" in p03["typst_version"]
    assert len(p03["pdf_sha256"]) == 64
    assert isinstance(p03["warnings"], list)
    assert p03["warning_count"] == len(p03["warnings"])

    pdf03_path = mdir / p03["invoice_pdf"]
    assert pdf03_path.is_file()
    assert pdf03_path.read_bytes()[:4] == b"%PDF"
    assert hashlib.sha256(pdf03_path.read_bytes()).hexdigest() == p03["pdf_sha256"]

    log03_path = mdir / p03["build_log"]
    assert log03_path.is_file()
    log03 = json.loads(log03_path.read_text(encoding="utf-8"))
    assert log03["entity"] == expected_canonical
    assert log03["exit_code"] == 0
    assert log03["pdf_sha256"] == p03["pdf_sha256"]
    assert "0.15.1" in log03["typst_version"]
    assert "stderr" in log03 and "timestamp" in log03

    events_03 = p03["state"]["events"]
    assert any(p03["pdf_sha256"] in ev["msg"] for ev in events_03)


def test_routes_return_500_with_exact_stderr_and_exit_code_on_compile_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_isolated_db(monkeypatch, tmp_path)
    mid = "MAT-20261225-202"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Broken Compile Test")
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}}, allow_quote_approval=True)

    expected_stderr = "error: unclosed delimiter at line 42\n"

    def fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (9dfd3a08)\n", stderr="")
        return subprocess.CompletedProcess(cmd, 2, stdout="", stderr=expected_stderr)

    monkeypatch.setattr(subprocess, "run", fake_run)

    for route in ("/api/stage02c/compile", "/api/stage03m2/invoice"):
        h = FakeHandler()
        routes_stage02c_04.handle_post_stage02c_04(h, route, {"matter_id": mid})
        assert h.status_code == 500
        assert h.payload["status"] == "ERROR"
        assert h.payload["exit_code"] == 2
        assert h.payload["stderr"] == expected_stderr


def test_routes_return_500_with_explicit_version_error_on_mismatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_isolated_db(monkeypatch, tmp_path)
    mid = "MAT-20261225-203"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Version Drift Test")
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}}, allow_quote_approval=True)

    def fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.13.1 (old)\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    for route in ("/api/stage02c/compile", "/api/stage03m2/invoice"):
        h = FakeHandler()
        routes_stage02c_04.handle_post_stage02c_04(h, route, {"matter_id": mid})
        assert h.status_code == 500
        assert h.payload["status"] == "ERROR"
        assert "0.15.1" in h.payload["error"]


@_REQUIRES_TYPST
def test_md_to_typst_and_escaping_compile_cleanly_end_to_end(tmp_path: Path) -> None:
    md_sample = (
        "# Top Title Dropped\n"
        "## Section with #hash $dollar @at <angle> *star* _under_ [brackets] \\slash\n"
        "### Subsection **Bold** and `inline_code_#1`\n"
        "- Bullet with **$100** & `a[0] = <val>`\n"
        "  - Nested bullet with @mention and #tag\n"
        "1. First numbered step with _underscores_\n"
        "2. Second numbered step with `C:\\path\\to\\file`\n"
    )
    rendered = doc_helpers.md_to_typst(md_sample, drop_h1=True)
    assert "Top Title Dropped" not in rendered
    assert r"\#hash" in rendered
    assert r"\$dollar" in rendered
    assert r"\@at" in rendered
    assert '#raw("inline_code_#1")' in rendered

    theme_import = branding.typst_template_import_path()
    typ_file = tmp_path / "md_escape.typ"
    pdf_file = tmp_path / "md_escape.pdf"
    typ_file.write_text(
        f'#import "{theme_import}": *\n'
        '#show: brand_page_setup.with(doc_code: "MD-TEST", classification: "INTERNAL", rev: "v1.1")\n'
        f"{rendered}\n",
        encoding="utf-8",
    )
    res = typst_runner.compile_typst(
        str(typ_file),
        str(pdf_file),
        "SpatialOps",
        creation_timestamp=1767225600,
    )
    assert res.exit_code == 0
    assert pdf_file.read_bytes()[:4] == b"%PDF"


@_REQUIRES_TYPST
@pytest.mark.parametrize("entity_label,white_label", (("FieldIT", False), ("FieldIT-WhiteLabel", True)))
def test_fieldit_whitelabel_isolation_zero_spatialops_marks(
    tmp_path: Path,
    entity_label: str,
    white_label: bool,
) -> None:
    brand_args = " ".join(branding.typst_brand_args(entity_label, white_label=white_label))
    assert "spatialops" not in brand_args.lower()

    for doc_type, typ_source in (
        ("stage02c", verify_typst_parity.build_stage02c_fixture_source(entity_label, white_label)),
        ("stage03m2", verify_typst_parity.build_stage03m2_fixture_source(entity_label, white_label)),
    ):
        body_without_import = "\n".join(
            line for line in typ_source.splitlines() if not line.startswith("#import ")
        )
        assert "spatialops" not in body_without_import.lower()
        typ_file = tmp_path / f"{entity_label}_{doc_type}.typ"
        pdf_file = tmp_path / f"{entity_label}_{doc_type}.pdf"
        typ_file.write_text(typ_source, encoding="utf-8")
        res = typst_runner.compile_typst(
            str(typ_file),
            str(pdf_file),
            entity_label,
            white_label=white_label,
            creation_timestamp=1767225600,
        )
        assert res.entity == "it_whitelabel"
        assert pdf_file.read_bytes()[:4] == b"%PDF"


@_REQUIRES_TYPST
@pytest.mark.parametrize("entity_label,white_label,_canonical", ALL_ENTITIES)
def test_repeated_run_sha256_parity_all_entities(
    tmp_path: Path,
    entity_label: str,
    white_label: bool,
    _canonical: str,
) -> None:
    for doc_type, typ_source in (
        ("stage02c", verify_typst_parity.build_stage02c_fixture_source(entity_label, white_label)),
        ("stage03m2", verify_typst_parity.build_stage03m2_fixture_source(entity_label, white_label)),
    ):
        typ_file = tmp_path / f"{doc_helpers.safe_slug(entity_label)}_{doc_type}.typ"
        typ_file.write_text(typ_source, encoding="utf-8")
        res1 = typst_runner.compile_typst(
            str(typ_file),
            str(tmp_path / f"{doc_helpers.safe_slug(entity_label)}_{doc_type}_1.pdf"),
            entity_label,
            white_label=white_label,
            creation_timestamp=verify_typst_parity.FIXED_CREATION_TIMESTAMP,
        )
        res2 = typst_runner.compile_typst(
            str(typ_file),
            str(tmp_path / f"{doc_helpers.safe_slug(entity_label)}_{doc_type}_2.pdf"),
            entity_label,
            white_label=white_label,
            creation_timestamp=verify_typst_parity.FIXED_CREATION_TIMESTAMP,
        )
        assert res1.pdf_sha256 == res2.pdf_sha256
        assert res1.pdf_bytes == res2.pdf_bytes


@_REQUIRES_TYPST
def test_verify_typst_parity_cli_exits_0_on_match_and_nonzero_on_drift(tmp_path: Path) -> None:
    script = str(REPO_ROOT / "scripts" / "verify_typst_parity.py")
    baseline = tmp_path / "baseline.json"

    proc_write = subprocess.run(
        [sys.executable, script, "--write-baseline", str(baseline), "--repeat", "2"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_write.returncode == 0, proc_write.stderr
    written = json.loads(baseline.read_text(encoding="utf-8"))
    assert written["synthetic_fixture_count"] == 10
    assert written["standalone_template_count"] == 55
    assert written["example_fixture_count"] == 80
    assert written["fixture_count"] == 145
    assert written["deterministic_count"] == 145
    assert written["nondeterministic"] == []

    # Matching baseline must exit 0
    proc_ok = subprocess.run(
        [sys.executable, script, "--baseline", str(baseline), "--repeat", "1"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_ok.returncode == 0, proc_ok.stdout + proc_ok.stderr
    ok_report = json.loads(proc_ok.stdout)
    assert ok_report["status"] == "PASS"
    assert ok_report["baseline_mismatches"] == []

    # Tampered baseline must exit non-zero and report sha256_drift
    written["fixtures"]["SpatialOps::stage02c_deliverable"]["pdf_sha256"] = "0" * 64
    baseline.write_text(json.dumps(written, indent=2), encoding="utf-8")

    proc_drift = subprocess.run(
        [sys.executable, script, "--baseline", str(baseline), "--repeat", "1"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_drift.returncode != 0
    drift_report = json.loads(proc_drift.stdout)
    assert drift_report["status"] == "FAIL_SHA256_DRIFT"
    assert len(drift_report["baseline_mismatches"]) == 1
    assert drift_report["baseline_mismatches"][0]["reason"] == "sha256_drift"
