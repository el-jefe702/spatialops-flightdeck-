"""Tests for opt-in Zola static site generation in POST /api/stage02c/compile."""
from __future__ import annotations

import json
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
SCRIPTS_DIR = REPO_ROOT / "scripts"
for p in (str(REPO_ROOT), str(BACKEND_DIR), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import branding  # noqa: E402
import db  # noqa: E402
import doc_helpers  # noqa: E402
import job_runner  # noqa: E402
import routes_stage02c_04  # noqa: E402
import zola_runner  # noqa: E402


class _FakeHandler:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.headers: dict[str, str] = headers or {"X-Tenant-Id": "internal"}
        self.status_code = 0
        self.payload: dict[str, Any] = {}

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.status_code = code
        self.payload = payload


def _setup_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    return data_dir


def _seed_ready_matter(
    mid: str,
    *,
    entity: str = "SpatialOps",
    nickname: str = "Telemetry Console",
    intake_summary: str = "Desktop telemetry enclosure with laser faceplate",
    discovery: dict[str, Any] | None = None,
    spec_md: str = "# Spec\n\nLaser cut aluminum faceplate and enclosure.",
    bom_csv: str = "Line Item,Category,Qty/Hrs,Unit Rate ($),Line Total ($)\nFaceplate,Fab,1,120.00,120.00\n",
    svg_bytes: bytes | None = b'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50"></svg>',
) -> None:
    db.create_matter(
        "internal",
        mid,
        entity=entity,
        nickname=nickname,
        intake_summary=intake_summary,
    )
    patch: dict[str, Any] = {
        "matter_id": mid,
        "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"},
    }
    if discovery is not None:
        patch["discovery_json"] = json.dumps(discovery)
    db.update_state("internal", patch, allow_quote_approval=True)

    if spec_md:
        doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", spec_md, tenant_id="internal")
    if bom_csv:
        doc_helpers.put_matter_text(mid, f"{mid}_BOM_Pricing_v1.1.csv", bom_csv, tenant_id="internal")
    if svg_bytes is not None:
        doc_helpers.put_matter_bytes(mid, f"{mid}_LaserLayout_v1.1.svg", svg_bytes, tenant_id="internal")


def _mock_typst_and_zola(
    monkeypatch: pytest.MonkeyPatch,
    *,
    zola_should_fail: bool = False,
    captured_stage_files: dict[str, str] | None = None,
    zola_calls: list[list[str]] | None = None,
) -> None:
    def _fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        exe = Path(cmd[0]).name.lower()
        if "typst" in exe:
            if len(cmd) >= 2 and cmd[1] == "--version":
                return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (mock)\n", stderr="")
            Path(cmd[-1]).write_bytes(b"%PDF-1.4\n%mock\n")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if "zola" in exe:
            if zola_calls is not None:
                zola_calls.append(list(cmd))
            if len(cmd) >= 2 and cmd[1] == "--version":
                return subprocess.CompletedProcess(cmd, 0, stdout=f"zola {zola_runner.REQUIRED_ZOLA_VERSION}\n", stderr="")
            if zola_should_fail:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Error: simulated zola template failure\n")
            root_idx = cmd.index("--root") + 1
            out_idx = cmd.index("--output-dir") + 1
            stage_root = Path(cmd[root_idx])
            out_dir = Path(cmd[out_idx])
            if captured_stage_files is not None:
                for rel in ("config.toml", "content/_index.md", "templates/index.html", "static/brand.css", "static/site.css"):
                    p = stage_root / rel
                    if p.is_file():
                        captured_stage_files[rel] = p.read_text(encoding="utf-8")
            out_dir.mkdir(parents=True, exist_ok=True)
            index_md = (stage_root / "content" / "_index.md").read_text(encoding="utf-8")
            (out_dir / "index.html").write_text(
                f"<!DOCTYPE html><html><body><pre>{index_md}</pre></body></html>",
                encoding="utf-8",
            )
            for css_name in ("brand.css", "site.css"):
                css_src = stage_root / "static" / css_name
                if css_src.is_file():
                    (out_dir / css_name).write_text(css_src.read_text(encoding="utf-8"), encoding="utf-8")
            for md_file in sorted((stage_root / "content").glob("*.md")):
                if md_file.name == "_index.md":
                    continue
                page_dir = out_dir / md_file.stem
                page_dir.mkdir(parents=True, exist_ok=True)
                (page_dir / "index.html").write_text(
                    f"<!DOCTYPE html><html><body><pre>{md_file.read_text(encoding='utf-8')}</pre></body></html>",
                    encoding="utf-8",
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="Done in 12ms.\n", stderr="")
        raise AssertionError(f"Unexpected subprocess command: {cmd}")

    monkeypatch.setattr(subprocess, "run", _fake_run)


def test_stage02c_default_omits_static_site_and_skips_zola(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    zola_calls: list[list[str]] = []
    _mock_typst_and_zola(monkeypatch, zola_calls=zola_calls)

    mid = "MAT-20261226-101"
    _seed_ready_matter(mid)

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage02c/compile", {"matter_id": mid})
    assert h.status_code == 200
    assert h.payload["status"] == "PASS"
    assert "site_build" not in h.payload
    assert zola_calls == []
    assert db.get_state("internal", mid)["gates"]["02c"] == "PASS"


def test_stage02c_include_static_site_runs_before_state_update_and_returns_site_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    zola_calls: list[list[str]] = []
    _mock_typst_and_zola(monkeypatch, zola_calls=zola_calls)

    mid = "MAT-20261226-102"
    _seed_ready_matter(
        mid,
        discovery={
            "questions": [
                {"id": "SPEC-1", "question": "Panel material?", "answer": "3mm black anodized aluminum"}
            ]
        },
    )

    gate_when_zola_started: list[str] = []
    orig_build_zola = zola_runner.build_zola_site

    def _spy_build_zola(*args: Any, **kwargs: Any) -> zola_runner.ZolaBuildResult:
        gate_when_zola_started.append(db.get_state("internal", mid)["gates"]["02c"])
        return orig_build_zola(*args, **kwargs)

    monkeypatch.setattr(routes_stage02c_04.zola_runner, "build_zola_site", _spy_build_zola)

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "include_static_site": True},
    )
    assert h.status_code == 200
    assert h.payload["status"] == "PASS"
    assert gate_when_zola_started == ["PENDING"]
    assert db.get_state("internal", mid)["gates"]["02c"] == "PASS"
    assert len(zola_calls) == 2  # --version + build

    site_build = h.payload["site_build"]
    assert site_build["status"] == "PASS"
    assert site_build["exit_code"] == 0
    assert site_build["brand"] == "spatialops"
    assert zola_runner.REQUIRED_ZOLA_VERSION in site_build["zola_version"]
    assert site_build["site_file"] == f"{mid}_Site_v1.1.zip"
    assert site_build["file_count"] >= 3  # index.html, brand.css, site.css (+ discovery/bom pages)
    assert len(site_build["index_sha256"]) == 64
    assert len(site_build["site_sha256"]) == 64
    assert len(site_build["manifest_sha256"]) == 64
    assert site_build["site_manifest"] == f"{mid}_StaticSite_v1.1.site_manifest.json"

    zip_bytes = doc_helpers.get_matter_bytes(mid, f"{mid}_Site_v1.1.zip", tenant_id="internal")
    assert zip_bytes is not None
    zip_path = tmp_path / "out.zip"
    zip_path.write_bytes(zip_bytes)
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        assert {"index.html", "brand.css", "site.css"}.issubset(names)

    # Verify store_matter_site_tree persisted site manifest
    manifest_raw = doc_helpers.get_matter_text(mid, f"{mid}_StaticSite_v1.1.site_manifest.json", tenant_id="internal")
    assert manifest_raw is not None
    stored_manifest = json.loads(manifest_raw)
    assert stored_manifest["file_count"] >= 3

    build_log_raw = doc_helpers.get_matter_text(mid, f"{mid}_Site_v1.1_build_log.json", tenant_id="internal")
    assert build_log_raw is not None
    parsed_log = json.loads(build_log_raw)
    assert parsed_log["entity"] == "spatialops"
    assert parsed_log["exit_code"] == 0


def test_stage02c_white_label_scrubbing_applies_identically_to_typst_and_zola(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _setup_db(monkeypatch, tmp_path)
    captured_stage: dict[str, str] = {}
    _mock_typst_and_zola(monkeypatch, captured_stage_files=captured_stage)

    mid = "MAT-20261226-103"
    _seed_ready_matter(
        mid,
        entity="IT WhiteLabel",
        nickname="SpatialOps Rack Deployment",
        intake_summary="Prepared by SpatialOps, LLC and SLCreations for Defiant Fungi site",
        discovery={
            "questions": [
                {
                    "id": "WL-1",
                    "question": "Does SpatialOps, LLC supply the rack?",
                    "answer": "Delivered under SLCreations and Defiant Fungi field spec.",
                }
            ]
        },
        spec_md="# Build Spec\n\nSpatialOps, LLC approved rack kit by SLCreations.",
        bom_csv="Line Item,Category,Qty/Hrs,Unit Rate ($),Line Total ($)\nSpatialOps Kit,Hardware,1,220.00,220.00\n",
    )

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "include_static_site": True},
    )
    assert h.status_code == 200
    assert h.payload["brand"] == "it_whitelabel"
    assert h.payload["site_build"]["status"] == "PASS"
    assert h.payload["site_build"]["brand"] == "it_whitelabel"

    typ_path = data_dir / "tenants" / "internal" / f"{mid}_Deliverable_v1.1.typ"
    typ_content = typ_path.read_text(encoding="utf-8")
    assert not branding.contains_parent_brand(typ_content)

    assert "config.toml" in captured_stage
    assert "content/_index.md" in captured_stage
    assert "templates/index.html" in captured_stage
    for rel_name, file_text in captured_stage.items():
        assert not branding.contains_parent_brand(file_text), f"Parent brand leaked into {rel_name}"
    assert "<script" not in captured_stage["templates/index.html"].lower()


def test_stage02c_zola_failure_sets_gate_hold_and_returns_500_with_site_build_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _setup_db(monkeypatch, tmp_path)
    _mock_typst_and_zola(monkeypatch, zola_should_fail=True)

    mid = "MAT-20261226-104"
    _seed_ready_matter(mid)

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "include_static_site": True},
    )
    assert h.status_code == 500
    assert h.payload["status"] == "ERROR"
    assert h.payload["state"]["gates"]["02c"] == "HOLD"

    site_build = h.payload["site_build"]
    assert site_build["status"] == "ERROR"
    assert site_build["exit_code"] == 1
    assert "simulated zola template failure" in site_build["stderr"]
    assert site_build["brand"] == "spatialops"

    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["02c"] == "HOLD"
    assert any("Stage 02c HOLD: static site build failed" in ev["msg"] for ev in persisted["events"])
    assert "Zola static site build failed" in capsys.readouterr().err


def test_stage02c_async_mode_runs_zola_before_state_update_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    _mock_typst_and_zola(monkeypatch)

    def _fake_run_cancellable(self_ctx: Any, cmd: list[str], **kwargs: Any) -> tuple[int, str, str]:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        return proc.returncode, proc.stdout or "", proc.stderr or ""

    monkeypatch.setattr(job_runner.JobContext, "run_subprocess_cancellable", _fake_run_cancellable)

    mid = "MAT-20261226-105"
    _seed_ready_matter(mid)

    def _boom(*args: Any, **kwargs: Any) -> zola_runner.ZolaBuildResult:
        raise zola_runner.ZolaVersionError("Zola binary 'zola' not found.", exit_code=127, stderr="No such file")

    monkeypatch.setattr(routes_stage02c_04.zola_runner, "build_zola_site", _boom)

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "async": True, "include_static_site": True},
    )
    assert h.status_code == 202
    job_id = h.payload["job_id"]
    step_ids = [s["id"] for s in h.payload["steps"]]
    assert step_ids == ["prepare_typst", "qa_scan", "typst_compile", "zola_site_build", "state_update"]

    deadline = time.monotonic() + 5.0
    final_job: dict[str, Any] = {}
    while time.monotonic() < deadline:
        cur = job_runner.get_job(job_id)
        if cur and cur["status"] in job_runner.TERMINAL_STATUSES:
            final_job = cur
            break
        time.sleep(0.02)

    assert final_job["status"] == "failed"
    assert final_job["result"]["status"] == "ERROR"
    assert final_job["result"]["site_build"]["status"] == "ERROR"
    assert final_job["result"]["site_build"]["exit_code"] == 127
    assert db.get_state("internal", mid)["gates"]["02c"] == "HOLD"


def test_stage02c_async_mode_preserves_job_canceled_error_during_zola(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    _mock_typst_and_zola(monkeypatch)

    def _fake_run_cancellable(self_ctx: Any, cmd: list[str], **kwargs: Any) -> tuple[int, str, str]:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        return proc.returncode, proc.stdout or "", proc.stderr or ""

    monkeypatch.setattr(job_runner.JobContext, "run_subprocess_cancellable", _fake_run_cancellable)

    mid = "MAT-20261226-109"
    _seed_ready_matter(mid)

    def _canceled(*args: Any, **kwargs: Any) -> zola_runner.ZolaBuildResult:
        raise job_runner.JobCanceledError("Canceled during Zola build")

    monkeypatch.setattr(routes_stage02c_04.zola_runner, "build_zola_site", _canceled)

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "async": True, "include_static_site": True},
    )
    assert h.status_code == 202
    job_id = h.payload["job_id"]

    deadline = time.monotonic() + 5.0
    final_job: dict[str, Any] = {}
    while time.monotonic() < deadline:
        cur = job_runner.get_job(job_id)
        if cur and cur["status"] in job_runner.TERMINAL_STATUSES:
            final_job = cur
            break
        time.sleep(0.02)

    assert final_job["status"] == "canceled"
    assert db.get_state("internal", mid)["gates"]["02c"] == "PENDING"


def test_zola_runner_missing_binary_raises_version_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def _missing(*args: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError("zola not found")

    monkeypatch.setattr(subprocess, "run", _missing)
    log_path = str(tmp_path / "zola_err.json")
    with pytest.raises(zola_runner.ZolaVersionError) as exc_info:
        zola_runner.compile_zola_site(
            {"matter_id": "MAT-20261226-106"},
            {"entity": "spatialops"},
            str(tmp_path / "public"),
            build_log_path=log_path,
        )
    assert exc_info.value.exit_code == 127
    assert Path(log_path).is_file()
    log_data = json.loads(Path(log_path).read_text(encoding="utf-8"))
    assert log_data["exit_code"] == 127


def test_stage02c_escapes_raw_html_markers_and_preserves_markdown_and_technical_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    captured_stage: dict[str, str] = {}
    _mock_typst_and_zola(monkeypatch, captured_stage_files=captured_stage)

    marker = '<div data-fd-marker="raw-html-test">MARKER</div>'
    img_xss = '<img src=x onerror="alert(1)">'
    iframe_xss = '<iframe src="https://evil.example"></iframe>'

    mid = "MAT-20261226-107"
    _seed_ready_matter(
        mid,
        nickname="Bracket < 5mm & Mount",
        intake_summary=f"Enclosure scope {marker} for A & B",
        discovery={
            "questions": [
                {
                    "id": "SPEC-<1>",
                    "question": f"Does panel allow {img_xss}?",
                    "answer": f"No, tolerance < 5mm and {iframe_xss}",
                }
            ]
        },
        spec_md=(
            "## Assembly Notes\n\n"
            "- Clearance < 5mm for A & B rails\n"
            "> Note: Verify A & B gap < 5mm before torque\n"
            f"> Raw tag test: {marker}\n"
            f"{img_xss}\n"
        ),
        bom_csv=(
            "Line Item,Category,Qty/Hrs,Unit Rate ($),Line Total ($)\n"
            f"Panel {marker},Fab,1,120.00,120.00\n"
        ),
    )

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "include_static_site": True},
    )
    assert h.status_code == 200
    assert h.payload["status"] == "PASS"
    assert h.payload["site_build"]["status"] == "PASS"

    staged_md = captured_stage["content/_index.md"]
    assert marker not in staged_md
    assert img_xss not in staged_md
    assert iframe_xss not in staged_md
    assert '&lt;div data-fd-marker="raw-html-test"&gt;MARKER&lt;/div&gt;' in staged_md
    assert '&lt;img src=x onerror="alert(1)"&gt;' in staged_md
    assert '&lt;iframe src="https://evil.example"&gt;&lt;/iframe&gt;' in staged_md
    # Markdown structure and technical expressions preserved
    assert "## Assembly Notes" in staged_md
    assert "- Clearance &lt; 5mm for A &amp; B rails" in staged_md
    assert "> Note: Verify A &amp; B gap &lt; 5mm before torque" in staged_md

    zip_bytes = doc_helpers.get_matter_bytes(mid, f"{mid}_Site_v1.1.zip", tenant_id="internal")
    assert zip_bytes is not None
    zip_path = tmp_path / "escaped.zip"
    zip_path.write_bytes(zip_bytes)
    with zipfile.ZipFile(zip_path, "r") as zf:
        index_html = zf.read("index.html").decode("utf-8")
    assert marker not in index_html
    assert img_xss not in index_html
    assert iframe_xss not in index_html
    assert '&lt;div data-fd-marker="raw-html-test"&gt;MARKER&lt;/div&gt;' in index_html


def test_stage02c_rejects_zero_js_canary_and_does_not_archive_violating_zip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)

    def _fake_run_with_js_canary(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        exe = Path(cmd[0]).name.lower()
        if "typst" in exe:
            if len(cmd) >= 2 and cmd[1] == "--version":
                return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (mock)\n", stderr="")
            Path(cmd[-1]).write_bytes(b"%PDF-1.4\n%mock\n")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if "zola" in exe:
            if len(cmd) >= 2 and cmd[1] == "--version":
                return subprocess.CompletedProcess(cmd, 0, stdout="zola 0.23.6\n", stderr="")
            out_dir = Path(cmd[cmd.index("--output-dir") + 1])
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "index.html").write_text("<!DOCTYPE html><html><body>OK</body></html>", encoding="utf-8")
            (out_dir / "zero_js_canary.js").write_text("console.log('canary');\n", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, stdout="Done.\n", stderr="")
        raise AssertionError(f"Unexpected subprocess command: {cmd}")

    monkeypatch.setattr(subprocess, "run", _fake_run_with_js_canary)

    mid = "MAT-20261226-108"
    _seed_ready_matter(mid)

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "include_static_site": True},
    )
    assert h.status_code == 500
    assert h.payload["status"] == "ERROR"
    assert db.get_state("internal", mid)["gates"]["02c"] == "HOLD"
    assert h.payload["site_build"]["status"] == "ERROR"
    assert "zero_js_canary.js" in h.payload["site_build"]["stderr"]
    assert doc_helpers.get_matter_bytes(mid, f"{mid}_Site_v1.1.zip", tenant_id="internal") is None

