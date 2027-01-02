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
    tenant_id: str = "internal",
    entity: str = "SpatialOps",
    nickname: str = "Telemetry Console",
    intake_summary: str = "Desktop telemetry enclosure with laser faceplate",
    discovery: dict[str, Any] | None = None,
    spec_md: str = "# Spec\n\nLaser cut aluminum faceplate and enclosure.",
    bom_csv: str = "Line Item,Category,Qty/Hrs,Unit Rate ($),Line Total ($)\nFaceplate,Fab,1,120.00,120.00\n",
    svg_bytes: bytes | None = b'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50"></svg>',
) -> None:
    db.create_matter(
        tenant_id,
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
    db.update_state(tenant_id, patch, allow_quote_approval=True)

    if spec_md:
        doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", spec_md, tenant_id=tenant_id)
    if bom_csv:
        doc_helpers.put_matter_text(mid, f"{mid}_BOM_Pricing_v1.1.csv", bom_csv, tenant_id=tenant_id)
    if svg_bytes is not None:
        doc_helpers.put_matter_bytes(mid, f"{mid}_LaserLayout_v1.1.svg", svg_bytes, tenant_id=tenant_id)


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
            if captured_stage_files is not None and len(cmd) >= 2 and Path(cmd[-2]).is_file():
                captured_stage_files["deliverable.typ"] = Path(cmd[-2]).read_text(encoding="utf-8")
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
                for rel in (
                    "config.toml",
                    "content/_index.md",
                    "templates/base.html",
                    "templates/index.html",
                    "static/brand.css",
                    "static/site.css",
                ):
                    p = stage_root / rel
                    if p.is_file():
                        captured_stage_files[rel] = p.read_text(encoding="utf-8")
            out_dir.mkdir(parents=True, exist_ok=True)
            index_md = (stage_root / "content" / "_index.md").read_text(encoding="utf-8")
            (out_dir / "index.html").write_text(
                f"<!DOCTYPE html><html><body><pre>{index_md}</pre></body></html>",
                encoding="utf-8",
            )
            static_dir = stage_root / "static"
            if static_dir.is_dir():
                for asset in static_dir.rglob("*"):
                    if asset.is_file():
                        rel_asset = asset.relative_to(static_dir)
                        dst_asset = out_dir / rel_asset
                        dst_asset.parent.mkdir(parents=True, exist_ok=True)
                        dst_asset.write_bytes(asset.read_bytes())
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


def test_stage02c_include_static_site_runs_after_state_update_and_returns_site_build(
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
    assert len(gate_when_zola_started) == 1
    assert h.payload["state"]["gates"]["02c"] == "PASS"
    assert db.get_state("internal", mid)["gates"]["02c"] == "PASS"
    assert len(zola_calls) == 2  # --version + build

    site_build = h.payload["site_build"]
    assert site_build["status"] == "PASS"
    assert site_build["exit_code"] == 0
    assert site_build["brand"] == "spatialops"
    assert zola_runner.REQUIRED_ZOLA_VERSION in site_build["zola_version"]
    assert site_build["site_file"] == f"{mid}_Site_v1.1.zip"
    assert site_build["file_count"] >= 4  # index.html, brand.css, site.css, LaserLayout.svg (+ discovery/bom pages)
    assert len(site_build["index_sha256"]) == 64
    assert len(site_build["manifest_sha256"]) == 64
    assert len(site_build["site_sha256"]) == 64
    assert site_build["site_manifest"] == f"{mid}_StaticSite_v1.1.site_manifest.json"

    zip_bytes = doc_helpers.get_matter_bytes(mid, f"{mid}_Site_v1.1.zip", tenant_id="internal")
    assert zip_bytes is not None
    zip_path = tmp_path / "out.zip"
    zip_path.write_bytes(zip_bytes)
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        assert {"index.html", "brand.css", "site.css", "manifest.json", f"{mid}_LaserLayout_v1.1.svg"}.issubset(names)

    # Verify store_matter_site_tree persisted site manifest
    manifest_raw = doc_helpers.get_matter_text(mid, f"{mid}_StaticSite_v1.1.site_manifest.json", tenant_id="internal")
    assert manifest_raw is not None
    stored_manifest = json.loads(manifest_raw)
    assert stored_manifest["file_count"] >= 4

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


def test_stage02c_zola_failure_is_non_blocking_and_preserves_gate_pass(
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
    assert h.status_code == 200
    assert h.payload["status"] == "PASS"
    assert h.payload["state"]["gates"]["02c"] == "PASS"

    site_build = h.payload["site_build"]
    assert site_build["status"] == "ERROR"
    assert site_build["exit_code"] == 1
    assert "simulated zola template failure" in site_build["stderr"]
    assert site_build["brand"] == "spatialops"

    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["02c"] == "PASS"
    assert any("static site build failed (non-blocking" in ev["msg"] for ev in persisted["events"])
    assert "Zola static site build failed" in capsys.readouterr().err


def test_stage02c_async_mode_runs_zola_after_state_update_and_is_non_blocking(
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
    assert step_ids == ["prepare_typst", "qa_scan", "typst_compile", "state_update", "zola_site_build"]

    deadline = time.monotonic() + 5.0
    final_job: dict[str, Any] = {}
    while time.monotonic() < deadline:
        cur = job_runner.get_job(job_id)
        if cur and cur["status"] in job_runner.TERMINAL_STATUSES:
            final_job = cur
            break
        time.sleep(0.02)

    assert final_job["status"] == "succeeded"
    assert final_job["result"]["status"] == "PASS"
    assert final_job["result"]["state"]["gates"]["02c"] == "PASS"
    assert final_job["result"]["site_build"]["status"] == "ERROR"
    assert final_job["result"]["site_build"]["exit_code"] == 127
    assert db.get_state("internal", mid)["gates"]["02c"] == "PASS"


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
    assert db.get_state("internal", mid)["gates"]["02c"] == "PASS"


def test_zola_runner_missing_binary_raises_version_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def _missing(*args: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError("zola not found")

    monkeypatch.setattr(subprocess, "run", _missing)
    log_path = str(tmp_path / "zola_err.json")
    with pytest.raises(zola_runner.ZolaVersionError) as exc_info:
        zola_runner.build_zola_site(
            str(tmp_path / "public"),
            "spatialops",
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
    assert h.status_code == 200
    assert h.payload["status"] == "PASS"
    assert db.get_state("internal", mid)["gates"]["02c"] == "PASS"
    assert h.payload["site_build"]["status"] == "ERROR"
    assert "zero_js_canary.js" in h.payload["site_build"]["stderr"]
    assert doc_helpers.get_matter_bytes(mid, f"{mid}_Site_v1.1.zip", tenant_id="internal") is None


def test_stage02c_static_site_persists_site_tree_and_passes_stage05_bundle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import io
    import routes_get

    _setup_db(monkeypatch, tmp_path)
    _mock_typst_and_zola(monkeypatch)

    mid = "MAT-20261226-109"
    _seed_ready_matter(mid)

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "include_static_site": True},
    )
    assert h.status_code == 200
    site_build = h.payload["site_build"]
    assert site_build["status"] == "PASS"
    assert site_build["site_tree_persisted"] is True
    assert site_build["manifest_file"] == f"{mid}_StaticSite_v1.1.site_manifest.json"

    # Verify site/<rev>/ objects and manifest exist in matter storage with isolation metadata
    site_objects = doc_helpers.list_matter_site_objects(mid, revision="v1.1", tenant_id="internal")
    relpaths = {obj["relpath"] for obj in site_objects}
    assert {"index.html", "brand.css", "site.css", "manifest.json", f"{mid}_LaserLayout_v1.1.svg", "bom/index.html"}.issubset(relpaths)

    manifest_raw = doc_helpers.get_matter_bytes(
        mid, f"{mid}_StaticSite_v1.1.site_manifest.json", tenant_id="internal"
    )
    assert manifest_raw is not None
    manifest = json.loads(manifest_raw.decode("utf-8"))
    assert manifest["tenant_id"] == "internal"
    assert manifest["matter_id"] == mid
    assert manifest["revision"] == "v1.1"
    assert manifest["classification"] == "CLIENT-ISOLATED"
    assert manifest["file_count"] == len(site_objects)
    assert manifest["file_count"] >= 5

    # Advance gates so Stage 05 bundle export succeeds and verifies deliverables/site/v1.1/
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m2": "INVOICED", "04": "COMMITTED_ISOLATED"}},
        allow_protected_gates=True,
    )

    class _BundleHandler:
        def __init__(self, path: str) -> None:
            self.path = path
            self.headers = {"X-Tenant-Id": "internal"}
            self.status_code = 0
            self.headers_out: dict[str, str] = {}
            self.json_body: Any = None
            self.wfile = io.BytesIO()

        def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = code
            self.json_body = payload

        def send_response(self, code: int) -> None:
            self.status_code = code

        def send_header(self, k: str, v: str) -> None:
            self.headers_out[k] = v

        def end_headers(self) -> None:
            pass

    bh = _BundleHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(bh, send_body=True)
    assert bh.status_code == 200, f"Unexpected bundle error: {bh.json_body}"
    with zipfile.ZipFile(io.BytesIO(bh.wfile.getvalue()), "r") as zf:
        names = set(zf.namelist())
        assert "deliverables/site/v1.1/index.html" in names
        assert "deliverables/site/v1.1/brand.css" in names
        assert "deliverables/site/v1.1/site.css" in names
        assert "deliverables/site/v1.1/manifest.json" in names
        assert f"deliverables/site/v1.1/{mid}_LaserLayout_v1.1.svg" in names
        assert "deliverables/site/v1.1/bom/index.html" in names


def test_stage02c_store_matter_site_tree_failure_is_non_blocking_and_persists_log(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    _mock_typst_and_zola(monkeypatch)

    def _boom_store(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("simulated disk full during site tree persist")

    monkeypatch.setattr(doc_helpers, "store_matter_site_tree", _boom_store)

    mid = "MAT-20261226-110"
    _seed_ready_matter(mid)

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "include_static_site": True},
    )
    assert h.status_code == 200
    assert h.payload["status"] == "PASS"
    assert h.payload["state"]["gates"]["02c"] == "PASS"
    assert h.payload["site_build"]["status"] == "ERROR"
    assert "simulated disk full" in h.payload["site_build"]["error"]
    assert h.payload["site_build"]["build_log"] == f"{mid}_Site_v1.1_build_log.json"


def test_stage02c_zola_failure_still_persists_build_log(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    _mock_typst_and_zola(monkeypatch, zola_should_fail=True)

    mid = "MAT-20261226-111"
    _seed_ready_matter(mid)

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "include_static_site": True},
    )
    assert h.status_code == 200
    assert h.payload["status"] == "PASS"
    assert h.payload["state"]["gates"]["02c"] == "PASS"
    assert h.payload["site_build"]["status"] == "ERROR"
    assert h.payload["site_build"]["build_log"] == f"{mid}_Site_v1.1_build_log.json"
    saved_log = doc_helpers.get_matter_text(mid, f"{mid}_Site_v1.1_build_log.json", tenant_id="internal")
    assert saved_log is not None
    assert "simulated zola template failure" in saved_log


def test_stage02c_html_includes_static_site_controls_and_output_card() -> None:
    s02c_html = (
        REPO_ROOT
        / "stitch_spatialops_flightdeck_dashboard"
        / "stage_02c_pre_compile_qa_colab_status"
        / "code.html"
    ).read_text(encoding="utf-8")
    for token in (
        'id="fd-s02c-static-site-toggle"',
        "Build Static Site (Zola)",
        'id="fd-s02c-site-card"',
        'role="status"',
        'aria-live="polite"',
        "Static Site Output (Zola)",
        'id="fd-s02c-site-status"',
        'id="fd-s02c-site-filename"',
        'id="fd-s02c-site-details"',
        'id="fd-s02c-site-log-link"',
        "View Build Log",
        'id="fd-s02c-site-download-link"',
        "Download Site ZIP",
    ):
        assert token in s02c_html, f"Missing {token!r} in Stage 02c HTML"


def test_frontend_stage02c_static_site_toggle_output_error_and_reload_hydration() -> None:
    import shutil

    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node runtime not available")

    assets_dir = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets"
    script = f"""
const fs = require('fs');
const vm = require('vm');
const ASSETS = {json.dumps(str(assets_dir))};

function makeClassList(el) {{
  return {{
    add(...cls) {{
      const set = new Set((el.className || '').split(/\\s+/).filter(Boolean));
      cls.forEach(c => set.add(c));
      el.className = Array.from(set).join(' ');
    }},
    remove(...cls) {{
      const set = new Set((el.className || '').split(/\\s+/).filter(Boolean));
      cls.forEach(c => set.delete(c));
      el.className = Array.from(set).join(' ');
    }},
    contains(c) {{
      return (el.className || '').split(/\\s+/).includes(c);
    }}
  }};
}}

function createElement(tag) {{
  const el = {{
    tagName: String(tag).toUpperCase(),
    id: '',
    className: '',
    textContent: '',
    value: '',
    checked: false,
    href: '',
    src: '',
    type: '',
    disabled: false,
    hidden: false,
    dataset: {{}},
    attributes: {{}},
    children: [],
    parentElement: null,
    listeners: {{}},
    setAttribute(k, v) {{ this.attributes[k] = String(v); }},
    getAttribute(k) {{ return this.attributes[k] !== undefined ? this.attributes[k] : null; }},
    appendChild(child) {{
      child.parentElement = this;
      this.children.push(child);
      return child;
    }},
    insertAdjacentElement(pos, child) {{
      child.parentElement = this.parentElement;
      if (this.parentElement) this.parentElement.children.push(child);
      return child;
    }},
    addEventListener(evt, fn) {{
      if (!this.listeners[evt]) this.listeners[evt] = [];
      this.listeners[evt].push(fn);
    }},
    dispatch(evt, eventObj) {{
      const fns = this.listeners[evt] || [];
      fns.forEach(fn => fn.call(this, Object.assign({{ currentTarget: this, target: this, preventDefault() {{}}, stopPropagation() {{}} }}, eventObj || {{}})));
    }},
    click() {{ this.dispatch('click'); }},
    querySelector(sel) {{ return queryAll(this, sel)[0] || null; }},
    querySelectorAll(sel) {{ return queryAll(this, sel); }},
    closest() {{ return null; }}
  }};
  el.classList = makeClassList(el);
  return el;
}}

function matchesSel(el, sel) {{
  if (!el) return false;
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('.')) return el.classList.contains(sel.slice(1));
  if (sel === 'button, a') return el.tagName === 'BUTTON' || el.tagName === 'A';
  if (sel.includes('[aria-label=')) {{
    const m = sel.match(/^([a-z]+)\\[aria-label="([^"]+)"\\]$/i);
    if (m) return el.tagName === m[1].toUpperCase() && el.attributes['aria-label'] === m[2];
  }}
  return el.tagName === sel.toUpperCase();
}}

function queryAll(root, sel) {{
  const out = [];
  function walk(node) {{
    if (!node || !node.children) return;
    for (const c of node.children) {{
      if (matchesSel(c, sel)) out.push(c);
      walk(c);
    }}
  }}
  walk(root);
  return out;
}}

function buildStage02cEnv(fetchImpl) {{
  const storage = {{}};
  const body = createElement('body');
  const main = createElement('main');
  body.appendChild(main);

  const sec = createElement('section');
  sec.setAttribute('aria-label', 'Colab Compiler Output');
  sec.appendChild(createElement('header'));
  const actionsWrap = createElement('div'); actionsWrap.id = 'fd-s02c-compile-actions'; sec.appendChild(actionsWrap);
  const sel = createElement('select'); sel.id = 'fd-s02c-brand-select'; sec.appendChild(sel);
  const wl = createElement('input'); wl.id = 'fd-s02c-whitelabel-toggle'; sec.appendChild(wl);
  const siteToggle = createElement('input'); siteToggle.id = 'fd-s02c-static-site-toggle'; sec.appendChild(siteToggle);
  const badge = createElement('span'); badge.id = 'fd-s02c-pdf-brand-badge'; sec.appendChild(badge);
  const fname = createElement('span'); fname.id = 'fd-s02c-pdf-filename'; sec.appendChild(fname);
  const openPdf = createElement('a'); openPdf.id = 'fd-s02c-open-pdf'; openPdf.hidden = true; sec.appendChild(openPdf);
  const dlPdf = createElement('a'); dlPdf.id = 'fd-s02c-download-pdf'; dlPdf.hidden = true; sec.appendChild(dlPdf);
  const emptyPdf = createElement('div'); emptyPdf.id = 'fd-s02c-pdf-empty'; sec.appendChild(emptyPdf);
  const iframePdf = createElement('iframe'); iframePdf.id = 'fd-s02c-pdf-iframe'; iframePdf.hidden = true; sec.appendChild(iframePdf);
  const exitBadge = createElement('span'); exitBadge.id = 'qa-exit-code-badge'; sec.appendChild(exitBadge);

  const siteCard = createElement('div'); siteCard.id = 'fd-s02c-site-card'; siteCard.hidden = true; sec.appendChild(siteCard);
  const siteStatus = createElement('span'); siteStatus.id = 'fd-s02c-site-status'; siteCard.appendChild(siteStatus);
  const siteFilename = createElement('span'); siteFilename.id = 'fd-s02c-site-filename'; siteCard.appendChild(siteFilename);
  const siteDetails = createElement('span'); siteDetails.id = 'fd-s02c-site-details'; siteCard.appendChild(siteDetails);
  const siteLogLink = createElement('a'); siteLogLink.id = 'fd-s02c-site-log-link'; siteLogLink.hidden = true; siteCard.appendChild(siteLogLink);
  const siteDlLink = createElement('a'); siteDlLink.id = 'fd-s02c-site-download-link'; siteDlLink.hidden = true; siteCard.appendChild(siteDlLink);
  main.appendChild(sec);

  const doc = {{
    readyState: 'complete',
    body,
    createElement,
    getElementById(id) {{ return queryAll(body, '#' + id)[0] || null; }},
    querySelector(selStr) {{ return queryAll(body, selStr)[0] || null; }},
    querySelectorAll(selStr) {{ return queryAll(body, selStr); }},
    addEventListener() {{}}
  }};
  const win = {{
    location: {{ pathname: '/stage_02c_pre_compile_qa_colab_status/code.html', hash: '', href: 'http://localhost/stage_02c_pre_compile_qa_colab_status/code.html' }},
    localStorage: {{
      getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
      setItem(k, v) {{ storage[k] = String(v); }},
      removeItem(k) {{ delete storage[k]; }}
    }},
    addEventListener() {{}}
  }};
  const sandbox = {{
    window: win,
    document: doc,
    console: {{ warn() {{}}, log() {{}}, error() {{}} }},
    fetch: fetchImpl,
    setTimeout(fn) {{ fn(); }},
    clearTimeout() {{}},
    Promise, JSON, Object, Array, Number, String, Boolean, Math, Date, RegExp, Error, encodeURIComponent,
    refreshStepperVisuals() {{}}, renderTriageStatusFromRemote() {{}}, mountPipelineStepper() {{}},
    wireHeaderShell() {{}}, wireMainFlightDeck() {{}}, mountStage00LiveIntake() {{}},
    mountStage01DiscoveryWorkbench() {{}}, mountStage03QuoteCalculator() {{}}
  }};
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-core.js', 'utf8'), sandbox, {{ filename: 'flightdeck-core.js' }});
  sandbox.saveLocalOnly({{ matter_id: 'MAT-20261216-001', revision: 'v1.1', entity: 'SpatialOps' }});
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-actions.js', 'utf8'), sandbox, {{ filename: 'flightdeck-actions.js' }});
  return {{
    sandbox, doc, siteToggle, siteCard, siteStatus, siteFilename, siteDetails, siteLogLink, siteDlLink, iframePdf, exitBadge
  }};
}}

(async () => {{
  const posts = [];
  let mode = 'pass';
  const env = buildStage02cEnv(async (url, opts) => {{
    if (url.startsWith('/api/stage02/files')) {{
      return {{ ok: true, status: 200, json: async () => ({{ matter_id: 'MAT-20261216-001', files: [] }}) }};
    }}
    if (url === '/api/stage02c/compile') {{
      const payload = JSON.parse(opts.body);
      posts.push(payload);
      const base = {{
        status: 'PASS',
        brand: 'spatialops',
        pdf_file: 'MAT-20261216-001_Deliverable_v1.1.pdf',
        pdf_bytes: 2048,
        pdf_url: '/api/stage02/file?matter_id=MAT-20261216-001&name=MAT-20261216-001_Deliverable_v1.1.pdf',
        stdout: 'OK'
      }};
      if (payload.include_static_site && mode === 'pass') {{
        base.site_build = {{
          status: 'PASS',
          site_file: 'MAT-20261216-001_Site_v1.1.zip',
          site_bytes: 438272,
          site_sha256: '9f3c2a1b00112233445566778899aabbccddeeff00112233445566778899aabb',
          site_url: '/api/stage02/file?tenant_id=internal&matter_id=MAT-20261216-001&name=MAT-20261216-001_Site_v1.1.zip',
          file_count: 14,
          build_log: 'MAT-20261216-001_Site_v1.1_build_log.json',
          site_tree_persisted: true
        }};
      }} else if (payload.include_static_site && mode === 'error') {{
        return {{
          ok: false,
          status: 500,
          json: async () => ({{
            status: 'ERROR',
            error: 'Zola template error on line 12',
            site_build: {{
              status: 'ERROR',
              exit_code: 1,
              error: 'Zola template error on line 12',
              build_log: 'MAT-20261216-001_Site_v1.1_build_log.json'
            }}
          }})
        }};
      }}
      return {{ ok: true, status: 200, json: async () => base }};
    }}
    return {{ ok: true, status: 200, json: async () => ({{}}) }};
  }});

  const compileBtn = env.doc.getElementById('fd-s02c-compile-btn');
  // 1. Unchecked -> include_static_site: false
  compileBtn.click();
  await new Promise(r => setTimeout(r, 15));

  // 2. Checked -> include_static_site: true (PASS)
  env.siteToggle.checked = true;
  compileBtn.click();
  await new Promise(r => setTimeout(r, 15));
  const passSnapshot = {{
    hidden: env.siteCard.hidden,
    status: env.siteStatus.textContent,
    filename: env.siteFilename.textContent,
    details: env.siteDetails.textContent,
    dlHidden: env.siteDlLink.hidden,
    dlHref: env.siteDlLink.href,
    logHidden: env.siteLogLink.hidden,
    logHref: env.siteLogLink.href
  }};

  // 3. Checked -> fail-closed Zola ERROR renders inline card and sets Gate 02c HOLD
  mode = 'error';
  compileBtn.click();
  await new Promise(r => setTimeout(r, 15));
  const errSnapshot = {{
    hidden: env.siteCard.hidden,
    isErrorClass: env.siteCard.classList.contains('is-error'),
    status: env.siteStatus.textContent,
    details: env.siteDetails.textContent,
    dlHidden: env.siteDlLink.hidden,
    logHidden: env.siteLogLink.hidden,
    exitBadge: env.exitBadge.textContent
  }};

  // 4. Reload hydration detects saved Site ZIP, build log, and manifest
  const envReload = buildStage02cEnv(async (url) => {{
    if (url.startsWith('/api/stage02/files')) {{
      return {{
        ok: true,
        status: 200,
        json: async () => ({{
          matter_id: 'MAT-20261216-001',
          files: [
            {{ name: 'MAT-20261216-001_Deliverable_v1.1.pdf', bytes: 2048 }},
            {{ name: 'MAT-20261216-001_Site_v1.1.zip', bytes: 438272 }},
            {{ name: 'MAT-20261216-001_Site_v1.1_build_log.json', bytes: 512 }},
            {{ name: 'MAT-20261216-001_StaticSite_v1.1.site_manifest.json', bytes: 640 }}
          ]
        }})
      }};
    }}
    if (url.includes('MAT-20261216-001_Site_v1.1_build_log.json')) {{
      return {{
        ok: true,
        status: 200,
        json: async () => ({{
          file_count: 14,
          index_sha256: '9f3c2a1b00112233445566778899aabbccddeeff00112233445566778899aabb'
        }})
      }};
    }}
    return {{ ok: true, status: 200, json: async () => ({{}}) }};
  }});
  await new Promise(r => setTimeout(r, 25));
  const reloadSnapshot = {{
    hidden: envReload.siteCard.hidden,
    status: envReload.siteStatus.textContent,
    filename: envReload.siteFilename.textContent,
    details: envReload.siteDetails.textContent,
    dlHidden: envReload.siteDlLink.hidden,
    dlHref: envReload.siteDlLink.href,
    logHidden: envReload.siteLogLink.hidden,
    logHref: envReload.siteLogLink.href
  }};

  console.log(JSON.stringify({{ posts, passSnapshot, errSnapshot, reloadSnapshot }}));
}})().catch(err => {{ console.error(err); process.exit(1); }});
"""
    proc = subprocess.run([node_bin, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Node VM test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    res = json.loads(proc.stdout.strip())

    assert res["posts"][0]["include_static_site"] is False
    assert res["posts"][1]["include_static_site"] is True

    p = res["passSnapshot"]
    assert p["hidden"] is False
    assert p["status"] == "PASS"
    assert p["filename"] == "MAT-20261216-001_Site_v1.1.zip"
    assert "14 files" in p["details"]
    assert "428 KB" in p["details"]
    assert "SHA-256 9f3c2a1b" in p["details"]
    assert "Stage 05 Tree Synced" in p["details"]
    assert p["dlHidden"] is False
    assert "MAT-20261216-001_Site_v1.1.zip" in p["dlHref"]
    assert "download=1" in p["dlHref"]
    assert p["logHidden"] is False
    assert "MAT-20261216-001_Site_v1.1_build_log.json" in p["logHref"]

    e = res["errSnapshot"]
    assert e["hidden"] is False
    assert e["isErrorClass"] is True
    assert e["status"] == "ERROR"
    assert "Zola template error on line 12" in e["details"]
    assert e["dlHidden"] is True
    assert e["logHidden"] is False
    assert "HOLD" in e["exitBadge"]

    r = res["reloadSnapshot"]
    assert r["hidden"] is False
    assert r["status"] == "PASS"
    assert r["filename"] == "MAT-20261216-001_Site_v1.1.zip"
    assert "14 files" in r["details"]
    assert "428 KB" in r["details"]
    assert "SHA-256 9f3c2a1b" in r["details"]
    assert "Stage 05 Tree Synced" in r["details"]
    assert r["dlHidden"] is False
    assert r["logHidden"] is False


def test_compile_site_sync_succeeds_without_typst_or_gate_mutation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    zola_calls: list[list[str]] = []
    _mock_typst_and_zola(monkeypatch, zola_calls=zola_calls)

    def _forbid_typst(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Typst must not be invoked by POST /api/stage02c/compile-site")

    monkeypatch.setattr(routes_stage02c_04.typst_runner, "compile_typst", _forbid_typst)

    mid = "MAT-20261226-201"
    _seed_ready_matter(mid)
    assert db.get_state("internal", mid)["gates"]["02c"] == "PENDING"

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage02c/compile-site", {"matter_id": mid})
    assert h.status_code == 200
    assert h.payload["status"] == "PASS"
    assert len(zola_calls) == 2

    site_build = h.payload["site_build"]
    assert site_build["status"] == "PASS"
    assert site_build["site_file"] == f"{mid}_Site_v1.1.zip"
    assert len(site_build["site_sha256"]) == 64
    assert len(site_build["manifest_sha256"]) == 64
    assert site_build["site_manifest"] == f"{mid}_StaticSite_v1.1.site_manifest.json"
    assert site_build["build_log"] == f"{mid}_Site_v1.1_build_log.json"

    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["02c"] == "PENDING"
    assert any("compiled static site" in ev["msg"] for ev in persisted["events"])

    # Verify Gate 02c PASS is also preserved on retry
    db.update_state("internal", {"matter_id": mid, "gates": {"02c": "PASS"}}, allow_protected_gates=True)
    h2 = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h2, "/api/stage02c/compile-site", {"matter_id": mid})
    assert h2.status_code == 200
    assert db.get_state("internal", mid)["gates"]["02c"] == "PASS"


def test_compile_site_async_succeeds_and_preserves_gate_02c(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    _mock_typst_and_zola(monkeypatch)

    def _fake_run_cancellable(self_ctx: Any, cmd: list[str], **kwargs: Any) -> tuple[int, str, str]:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        return proc.returncode, proc.stdout or "", proc.stderr or ""

    monkeypatch.setattr(job_runner.JobContext, "run_subprocess_cancellable", _fake_run_cancellable)

    mid = "MAT-20261226-202"
    _seed_ready_matter(mid)

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile-site",
        {"matter_id": mid, "async": True},
    )
    assert h.status_code == 202
    job_id = h.payload["job_id"]
    step_ids = [s["id"] for s in h.payload["steps"]]
    assert step_ids == ["prepare_site_payload", "zola_site_build"]

    deadline = time.monotonic() + 5.0
    final_job: dict[str, Any] = {}
    while time.monotonic() < deadline:
        cur = job_runner.get_job(job_id)
        if cur and cur["status"] in job_runner.TERMINAL_STATUSES:
            final_job = cur
            break
        time.sleep(0.02)

    assert final_job["status"] == "succeeded"
    assert final_job["result"]["status"] == "PASS"
    site_build = final_job["result"]["site_build"]
    assert site_build["site_file"] == f"{mid}_Site_v1.1.zip"
    assert len(site_build["site_sha256"]) == 64
    assert len(site_build["manifest_sha256"]) == 64
    assert site_build["site_manifest"] == f"{mid}_StaticSite_v1.1.site_manifest.json"
    assert site_build["build_log"] == f"{mid}_Site_v1.1_build_log.json"
    assert db.get_state("internal", mid)["gates"]["02c"] == "PENDING"


def test_compile_site_failure_returns_structured_error_without_mutating_gate_02c(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    _mock_typst_and_zola(monkeypatch, zola_should_fail=True)

    mid = "MAT-20261226-203"
    _seed_ready_matter(mid)
    db.update_state("internal", {"matter_id": mid, "gates": {"02c": "PASS"}}, allow_protected_gates=True)

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage02c/compile-site", {"matter_id": mid})
    assert h.status_code == 500
    assert h.payload["status"] == "ERROR"
    assert h.payload["site_build"]["status"] == "ERROR"
    assert h.payload["site_build"]["exit_code"] == 1
    assert "simulated zola template failure" in h.payload["site_build"]["stderr"]
    assert h.payload["site_build"]["build_log"] == f"{mid}_Site_v1.1_build_log.json"

    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["02c"] == "PASS"
    assert any("static site build failed" in ev["msg"] for ev in persisted["events"])

    # Async failure also leaves Gate 02c unchanged
    def _fake_run_cancellable(self_ctx: Any, cmd: list[str], **kwargs: Any) -> tuple[int, str, str]:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        return proc.returncode, proc.stdout or "", proc.stderr or ""

    monkeypatch.setattr(job_runner.JobContext, "run_subprocess_cancellable", _fake_run_cancellable)
    h_async = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h_async,
        "/api/stage02c/compile-site",
        {"matter_id": mid, "async": True},
    )
    assert h_async.status_code == 202
    job_id = h_async.payload["job_id"]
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
    assert db.get_state("internal", mid)["gates"]["02c"] == "PASS"


def test_compile_site_async_preserves_job_canceled_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    _mock_typst_and_zola(monkeypatch)

    mid = "MAT-20261226-204"
    _seed_ready_matter(mid)

    def _canceled(*args: Any, **kwargs: Any) -> zola_runner.ZolaBuildResult:
        raise job_runner.JobCanceledError("Canceled during compile-site")

    monkeypatch.setattr(routes_stage02c_04.zola_runner, "build_zola_site", _canceled)

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile-site",
        {"matter_id": mid, "async": True},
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


def test_compile_site_enforces_route_preconditions_and_billing_registration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app as backend_app
    import billing
    import stage_guards

    _setup_db(monkeypatch, tmp_path)
    _mock_typst_and_zola(monkeypatch)

    assert "POST /api/stage02c/compile-site" in stage_guards.STAGE_ROUTE_PRECONDITIONS
    spec = stage_guards.STAGE_ROUTE_PRECONDITIONS["POST /api/stage02c/compile-site"]
    assert spec.block_frozen is True
    assert spec.require_quote is True
    assert spec.required_predecessors == ("02",)
    assert "/api/stage02c/compile-site" in billing.BILLABLE_STAGE_ROUTES
    assert "/api/stage02c/compile-site" in backend_app._BILLABLE_STAGE_ROUTES

    # 1. Missing quote approval -> 409
    mid_no_quote = "MAT-20261226-205"
    db.create_matter("internal", mid_no_quote, entity="SpatialOps", nickname="No Quote")
    h1 = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h1, "/api/stage02c/compile-site", {"matter_id": mid_no_quote})
    assert h1.status_code == 409

    # 2. Quote approved but Stage 02 not complete -> 409
    db.update_state("internal", {"matter_id": mid_no_quote, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)
    h2 = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h2, "/api/stage02c/compile-site", {"matter_id": mid_no_quote})
    assert h2.status_code == 409

    # 3. Frozen matter -> 409 MATTER_FROZEN
    mid_frozen = "MAT-20261226-206"
    _seed_ready_matter(mid_frozen)
    db.update_state("internal", {"matter_id": mid_frozen, "frozenRelease": True})
    h3 = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h3, "/api/stage02c/compile-site", {"matter_id": mid_frozen})
    assert h3.status_code == 409
    assert h3.payload.get("code") == "MATTER_FROZEN" or h3.payload.get("error") == "MATTER_FROZEN"


def test_compile_site_white_label_scrubbing_and_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    captured_stage: dict[str, str] = {}
    _mock_typst_and_zola(monkeypatch, captured_stage_files=captured_stage)

    mid = "MAT-20261226-207"
    _seed_ready_matter(
        mid,
        entity="IT WhiteLabel",
        nickname="SpatialOps Edge Switch",
        intake_summary="Delivered by SpatialOps, LLC and SLCreations for Defiant Fungi",
        spec_md="# Build Spec\n\nSpatialOps, LLC approved kit.",
    )

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage02c/compile-site", {"matter_id": mid})
    assert h.status_code == 200
    assert h.payload["brand"] == "it_whitelabel"
    assert h.payload["site_build"]["status"] == "PASS"
    assert db.get_state("internal", mid)["gates"]["02c"] == "PENDING"
    for rel_name, file_text in captured_stage.items():
        assert not branding.contains_parent_brand(file_text), f"Parent brand leaked into {rel_name}"

    # Unknown tenant slug fails closed with 404
    h_bad = _FakeHandler(headers={"X-Tenant-Id": "internal", "X-Tenant-Slug": "ghost-tenant"})
    routes_stage02c_04.handle_post_stage02c_04(h_bad, "/api/stage02c/compile-site", {"matter_id": mid})
    assert h_bad.status_code == 404


def test_stage02c_non_default_tenant_header_isolates_artifacts_and_applies_db_brand(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    captured_stage: dict[str, str] = {}
    _mock_typst_and_zola(monkeypatch, captured_stage_files=captured_stage)

    mid = "MAT-20261227-201"
    tenant_id = "acme-ops"

    # Seed distinct default-tenant artifacts under the same matter_id to catch any fallback bleed
    _seed_ready_matter(
        mid,
        tenant_id="internal",
        entity="IT WhiteLabel",
        nickname="Default Tenant Matter",
        spec_md="# Default Spec\n\nINTERNAL-ONLY-SPEC-MARKER",
        bom_csv="Line Item,Category,Qty/Hrs,Unit Rate ($),Line Total ($)\nINTERNAL-ONLY-BOM-ITEM,Fab,1,99.00,99.00\n",
        svg_bytes=b'<svg xmlns="http://www.w3.org/2000/svg"><text>INTERNAL-ONLY-SVG</text></svg>',
    )

    # Seed isolated non-default tenant artifacts and a DB-backed tenant brand
    tenant_svg = b'<svg xmlns="http://www.w3.org/2000/svg"><text>ACME-TENANT-SVG-MARKER</text></svg>'
    _seed_ready_matter(
        mid,
        tenant_id=tenant_id,
        entity="IT WhiteLabel",
        nickname="Acme Rack Deployment",
        spec_md="# Acme Spec\n\nACME-TENANT-SPEC-MARKER",
        bom_csv="Line Item,Category,Qty/Hrs,Unit Rate ($),Line Total ($)\nACME-TENANT-BOM-ITEM,Hardware,2,150.00,300.00\n",
        svg_bytes=tenant_svg,
    )
    db.upsert_tenant_brand(
        tenant_id,
        {
            "entity": "it_whitelabel",
            "display_name": "Acme Field Systems",
            "tagline": "Precision Field Engineering",
            "issuer_line": "Acme Field Systems LLC",
            "logo_path": "",
            "primary": "#1A5F7A",
            "background": "#FFFFFF",
            "accent": "#57C5B6",
            "panel": "#F8FAFC",
            "masthead_text": "#0F172A",
            "rule": "#1E293B",
            "muted": "#64748B",
            "text": "#0F172A",
            "font_heading": "Inter",
            "font_body": "Inter",
            "font_mono": "JetBrains Mono",
            "font_caption": "Inter",
        },
    )

    seen_zola_tenant_ids: list[str | None] = []
    orig_build_zola = zola_runner.build_zola_site

    def _spy_build_zola(*args: Any, **kwargs: Any) -> zola_runner.ZolaBuildResult:
        seen_zola_tenant_ids.append(kwargs.get("tenant_id"))
        return orig_build_zola(*args, **kwargs)

    monkeypatch.setattr(routes_stage02c_04.zola_runner, "build_zola_site", _spy_build_zola)

    # Authenticate via header only — intentionally omit tenant_id from request body
    h = _FakeHandler(headers={"X-Tenant-Id": tenant_id})
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "include_static_site": True},
    )
    assert h.status_code == 200, f"Unexpected error: {h.payload}"
    assert h.payload["status"] == "PASS"
    assert h.payload["site_build"]["status"] == "PASS"
    assert seen_zola_tenant_ids == [tenant_id]

    # Typst deliverable must use tenant-scoped Spec/BOM and never read default tenant files
    typ_content = captured_stage["deliverable.typ"]
    assert "ACME-TENANT-SPEC-MARKER" in typ_content
    assert "ACME-TENANT-BOM-ITEM" in typ_content
    assert "INTERNAL-ONLY-SPEC-MARKER" not in typ_content
    assert "INTERNAL-ONLY-BOM-ITEM" not in typ_content

    # Zola staged files must reflect DB-backed tenant brand tokens and tenant-scoped Spec
    assert "#1A5F7A" in captured_stage["static/brand.css"]
    assert "Acme Field Systems" in captured_stage["config.toml"]
    assert "ACME-TENANT-SPEC-MARKER" in captured_stage["content/_index.md"]
    assert "INTERNAL-ONLY-SPEC-MARKER" not in captured_stage["content/_index.md"]

    # Compiled site ZIP must contain tenant-scoped BOM and SVG, with zero default-tenant leakage
    zip_bytes = doc_helpers.get_matter_bytes(mid, f"{mid}_Site_v1.1.zip", tenant_id=tenant_id)
    assert zip_bytes is not None
    zip_path = tmp_path / "acme_site.zip"
    zip_path.write_bytes(zip_bytes)
    with zipfile.ZipFile(zip_path, "r") as zf:
        bom_html = zf.read("bom/index.html").decode("utf-8")
        svg_out = zf.read(f"{mid}_LaserLayout_v1.1.svg")
    assert "ACME-TENANT-BOM-ITEM" in bom_html
    assert "INTERNAL-ONLY-BOM-ITEM" not in bom_html
    assert svg_out == tenant_svg
    assert b"INTERNAL-ONLY-SVG" not in svg_out


def test_stage02c_non_default_tenant_empty_namespace_does_not_bleed_and_falls_back_to_static_brand(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    captured_stage: dict[str, str] = {}
    _mock_typst_and_zola(monkeypatch, captured_stage_files=captured_stage)

    mid = "MAT-20261227-202"
    tenant_id = "beta-ops"

    # Seed default tenant with Spec, BOM, and SVG under the same matter_id
    _seed_ready_matter(
        mid,
        tenant_id="internal",
        entity="IT WhiteLabel",
        spec_md="# Default Spec\n\nINTERNAL-SECRET-SPEC",
        bom_csv="Line Item,Category,Qty/Hrs,Unit Rate ($),Line Total ($)\nINTERNAL-SECRET-BOM,Fab,1,50.00,50.00\n",
        svg_bytes=b'<svg xmlns="http://www.w3.org/2000/svg"><text>INTERNAL-SECRET-SVG</text></svg>',
    )

    # Seed non-default tenant with NO Spec, BOM, SVG, and NO tenant_brands DB row
    _seed_ready_matter(
        mid,
        tenant_id=tenant_id,
        entity="IT WhiteLabel",
        nickname="Beta Clean Matter",
        spec_md="",
        bom_csv="",
        svg_bytes=None,
    )

    h = _FakeHandler(headers={"X-Tenant-Id": tenant_id})
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "include_static_site": True},
    )
    assert h.status_code == 200, f"Unexpected error: {h.payload}"
    assert h.payload["status"] == "PASS"
    assert h.payload["brand"] == "it_whitelabel"
    assert h.payload["site_build"]["status"] == "PASS"
    assert h.payload["site_build"]["brand"] == "it_whitelabel"

    # Default tenant artifacts must NOT leak into Typst or Zola outputs
    typ_content = captured_stage["deliverable.typ"]
    assert "INTERNAL-SECRET-SPEC" not in typ_content
    assert "INTERNAL-SECRET-BOM" not in typ_content
    assert "INTERNAL-SECRET-SVG" not in typ_content

    assert "INTERNAL-SECRET-SPEC" not in captured_stage["content/_index.md"]

    # Static it_whitelabel brand JSON fallback should be applied cleanly
    static_brand = branding.load_static_brand_defaults("it_whitelabel")
    assert static_brand["primary"] in captured_stage["static/brand.css"]

    zip_bytes = doc_helpers.get_matter_bytes(mid, f"{mid}_Site_v1.1.zip", tenant_id=tenant_id)
    assert zip_bytes is not None
    zip_path = tmp_path / "beta_site.zip"
    zip_path.write_bytes(zip_bytes)
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
    assert "bom/index.html" not in names
    assert f"{mid}_LaserLayout_v1.1.svg" not in names


def _render_zola_tera_subset(
    template_text: str,
    context: dict[str, Any],
    *,
    templates_dir: Path,
) -> str:
    """Minimal deterministic Tera renderer for templates/zola/templates/{base,index,page}.html."""
    import re as _re

    def _lookup(expr: str, scope: dict[str, Any]) -> Any:
        val: Any = scope
        for part in expr.strip().split("."):
            if isinstance(val, dict) and part in val:
                val = val[part]
            else:
                return None
        return val

    def _eval_expr(raw: str, scope: dict[str, Any]) -> Any:
        parts = [p.strip() for p in raw.split("|")]
        val = _lookup(parts[0], scope)
        for flt in parts[1:]:
            if flt == "safe":
                continue
            m_def = _re.match(r"^default\(value=(.+)\)$", flt)
            if m_def:
                arg = m_def.group(1).strip()
                if val is None or val == "":
                    if arg == "false":
                        val = False
                    elif arg == "true":
                        val = True
                    elif (arg.startswith("'") and arg.endswith("'")) or (arg.startswith('"') and arg.endswith('"')):
                        val = arg[1:-1]
                    else:
                        val = _lookup(arg, scope)
                continue
            m_trim = _re.match(r"^trim_start\(pat=(['\"])(.+?)\1\)$", flt)
            if m_trim:
                pat = m_trim.group(2)
                s = str(val or "")
                while s.startswith(pat):
                    s = s[len(pat):]
                val = s
                continue
            raise AssertionError(f"Unsupported Tera filter in test renderer: {flt!r}")
        return val

    def _eval_body(text: str, scope: dict[str, Any]) -> str:
        # 1. Expand {% for var in iter %}...{% endfor %}
        for_re = _re.compile(r"\{%\s*for\s+(\w+)\s+in\s+([^\s%]+)\s*%\}(.*?)\{%\s*endfor\s*%\}", _re.DOTALL)
        while True:
            m = for_re.search(text)
            if not m:
                break
            var_name, iter_expr, body = m.group(1), m.group(2), m.group(3)
            items = _lookup(iter_expr, scope) or []
            rendered = []
            for item in items:
                child_scope = dict(scope)
                child_scope[var_name] = item
                rendered.append(_eval_body(body, child_scope))
            text = text[: m.start()] + "".join(rendered) + text[m.end() :]

        # 2. Expand innermost {% if ... %}...{% else %}...{% endif %}
        if_re = _re.compile(
            r"\{%\s*if\s+([^%]+?)\s*%\}(?:(?!\{%\s*if\b).)*?\{%\s*endif\s*%\}",
            _re.DOTALL,
        )
        while True:
            m = if_re.search(text)
            if not m:
                break
            full = m.group(0)
            cond_expr = m.group(1).strip()
            inner = full[full.index("%}") + 2 : full.rindex("{%")]
            else_parts = _re.split(r"\{%\s*else\s*%\}", inner, maxsplit=1)
            truthy_branch = else_parts[0]
            falsy_branch = else_parts[1] if len(else_parts) > 1 else ""
            chosen = truthy_branch if bool(_eval_expr(cond_expr, scope)) else falsy_branch
            text = text[: m.start()] + chosen + text[m.end() :]

        # 3. Expand {{ expr }}
        var_re = _re.compile(r"\{\{\s*(.+?)\s*\}\}")
        return var_re.sub(lambda vm: str(_eval_expr(vm.group(1), scope) or ""), text)

    ext_m = _re.match(r'^\s*\{%\s*extends\s+"([^"]+)"\s*%\}', template_text)
    if ext_m:
        parent_text = (templates_dir / ext_m.group(1)).read_text(encoding="utf-8")
        child_blocks: dict[str, str] = {}
        for bm in _re.finditer(
            r"\{%\s*block\s+(\w+)\s*%\}(.*?)\{%\s*endblock\s+\1\s*%\}",
            template_text,
            _re.DOTALL,
        ):
            child_blocks[bm.group(1)] = bm.group(2)

        def _replace_block(pm: _re.Match[str]) -> str:
            bname = pm.group(1)
            return child_blocks.get(bname, pm.group(2))

        merged = _re.sub(
            r"\{%\s*block\s+(\w+)\s*%\}(.*?)\{%\s*endblock\s+\1\s*%\}",
            _replace_block,
            parent_text,
            flags=_re.DOTALL,
        )
        return _eval_body(merged, context)

    stripped = _re.sub(
        r"\{%\s*block\s+(\w+)\s*%\}(.*?)\{%\s*endblock\s+\1\s*%\}",
        lambda m: m.group(2),
        template_text,
        flags=_re.DOTALL,
    )
    return _eval_body(stripped, context)


def test_stage02c_passes_portable_urls_true_and_stages_relative_brand_css_logo(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    captured_stage: dict[str, str] = {}
    _mock_typst_and_zola(monkeypatch, captured_stage_files=captured_stage)

    seen_portable_flags: list[Any] = []
    orig_build_zola = zola_runner.build_zola_site

    def _spy_build_zola(*args: Any, **kwargs: Any) -> zola_runner.ZolaBuildResult:
        seen_portable_flags.append(kwargs.get("portable_urls"))
        return orig_build_zola(*args, **kwargs)

    monkeypatch.setattr(routes_stage02c_04.zola_runner, "build_zola_site", _spy_build_zola)

    mid = "MAT-20261229-301"
    _seed_ready_matter(mid, entity="SpatialOps")

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "include_static_site": True},
    )
    assert h.status_code == 200
    assert h.payload["site_build"]["status"] == "PASS"
    assert seen_portable_flags == [True]

    assert "[extra]\nportable_urls = true\n" in captured_stage["config.toml"]
    brand_css = captured_stage["static/brand.css"]
    assert '--fd-tenant-logo-url: url("brand/logo.' in brand_css
    assert 'url("/brand/logo.' not in brand_css

    # Hosted default (portable_urls=False) writes portable_urls = false and keeps relative logo_url
    hosted_stage = tmp_path / "hosted_stage"
    info = zola_runner.stage_zola_project(
        str(hosted_stage),
        "spatialops",
        base_url="https://ops.example.com/site",
    )
    assert info["portable_urls"] is False
    hosted_toml = (hosted_stage / "config.toml").read_text(encoding="utf-8")
    assert "[extra]\nportable_urls = false\n" in hosted_toml
    hosted_css = (hosted_stage / "static" / "brand.css").read_text(encoding="utf-8")
    assert '--fd-tenant-logo-url: url("brand/logo.' in hosted_css
    assert 'url("/brand/logo.' not in hosted_css


def test_validate_compiled_site_rejects_invalid_urls_without_false_positive_on_tenant_hosting(
    tmp_path: Path,
) -> None:
    # 1. Rejects https://deliverable.invalid in HTML
    bad_html_dir = tmp_path / "bad_html"
    bad_html_dir.mkdir()
    (bad_html_dir / "index.html").write_text(
        '<!DOCTYPE html><html><head><link rel="stylesheet" href="https://deliverable.invalid/brand.css" /></head><body>OK</body></html>',
        encoding="utf-8",
    )
    violations = zola_runner.validate_compiled_site(str(bad_html_dir))
    assert any(".invalid" in v for v in violations)

    # 2. Rejects http://example.invalid in HTML
    bad_http_dir = tmp_path / "bad_http"
    bad_http_dir.mkdir()
    (bad_http_dir / "index.html").write_text(
        '<!DOCTYPE html><html><body><a href="http://example.invalid/discovery/">Discovery</a></body></html>',
        encoding="utf-8",
    )
    violations_http = zola_runner.validate_compiled_site(str(bad_http_dir))
    assert any(".invalid" in v for v in violations_http)

    # 3. Rejects https://deliverable.invalid in CSS
    bad_css_dir = tmp_path / "bad_css"
    bad_css_dir.mkdir()
    (bad_css_dir / "index.html").write_text("<!DOCTYPE html><html><body>OK</body></html>", encoding="utf-8")
    (bad_css_dir / "brand.css").write_text(
        ':root { --fd-tenant-logo-url: url("https://deliverable.invalid/brand/logo.png"); }\n',
        encoding="utf-8",
    )
    violations_css = zola_runner.validate_compiled_site(str(bad_css_dir))
    assert any("brand.css" in v and ".invalid" in v for v in violations_css)

    # 4. Allows hosted *.fieldit.app in white-label mode (scrub_tenant_hosting_urls does not false-positive)
    hosted_dir = tmp_path / "hosted_ok"
    hosted_dir.mkdir()
    (hosted_dir / "index.html").write_text(
        '<!DOCTYPE html><html><body><a href="https://meridian.fieldit.app/site">Meridian Portal</a></body></html>',
        encoding="utf-8",
    )
    (hosted_dir / "brand.css").write_text(
        ':root { --fd-tenant-logo-url: url("brand/logo.png"); }\n',
        encoding="utf-8",
    )
    assert zola_runner.validate_compiled_site(str(hosted_dir), white_label=True) == []

    # 5. Allows clean portable relative HTML + CSS
    portable_dir = tmp_path / "portable_ok"
    (portable_dir / "discovery").mkdir(parents=True)
    (portable_dir / "index.html").write_text(
        '<!DOCTYPE html><html><head><link rel="stylesheet" href="brand.css" /></head>'
        '<body><a href="discovery/index.html">Discovery</a></body></html>',
        encoding="utf-8",
    )
    (portable_dir / "discovery" / "index.html").write_text(
        '<!DOCTYPE html><html><head><link rel="stylesheet" href="../brand.css" /></head>'
        '<body><a href="../index.html">Back</a></body></html>',
        encoding="utf-8",
    )
    (portable_dir / "brand.css").write_text(
        ':root { --fd-tenant-logo-url: url("brand/logo.png"); }\n',
        encoding="utf-8",
    )
    assert zola_runner.validate_compiled_site(str(portable_dir), white_label=False) == []


def test_zola_templates_render_portable_and_hosted_modes_without_invalid_urls(
    tmp_path: Path,
) -> None:
    templates_dir = REPO_ROOT / "templates" / "zola" / "templates"
    index_tpl = (templates_dir / "index.html").read_text(encoding="utf-8")
    page_tpl = (templates_dir / "page.html").read_text(encoding="utf-8")

    pages = [
        {
            "title": "Discovery Record",
            "description": "Locked discovery parameters",
            "date": "2026-12-29",
            "path": "/discovery/",
            "components": ["discovery"],
            "content": "<p>Discovery body</p>",
        },
        {
            "title": "Bill of Materials",
            "description": "Itemized BOM",
            "date": "2026-12-29",
            "path": "/bom/",
            "components": ["bom"],
            "content": "<p>BOM body</p>",
        },
    ]
    deep_page = {
        "title": "Nested Detail",
        "description": "Depth 2 page",
        "date": "2026-12-29",
        "path": "/sections/deep/",
        "components": ["sections", "deep"],
        "content": "<p>Deep body</p>",
    }

    def _ctx(portable: bool, *, page_obj: dict[str, Any] | None = None) -> dict[str, Any]:
        base = {
            "config": {
                "title": "Telemetry Console Deliverable",
                "description": "Portable engineering package",
                "base_url": "https://deliverable.invalid" if portable else "https://meridian.fieldit.app/site",
                "extra": {
                    "portable_urls": portable,
                    "brand": {
                        "entity": "spatialops" if portable else "it_whitelabel",
                        "display_name": "Meridian Ops",
                        "tagline": "Deterministic Engineering",
                        "issuer_line": "Meridian Ops LLC",
                        "background": "#0B0D14",
                        "logo_url": "brand/logo.png",
                    },
                },
            },
            "section": {
                "title": "Telemetry Console Deliverable",
                "description": "Summary",
                "content": "<p>Overview</p>",
                "pages": pages,
            },
        }
        if page_obj is not None:
            base["page"] = page_obj
        return base

    # 1. Portable mode (portable_urls=True)
    portable_out = tmp_path / "portable_rendered"
    portable_out.mkdir()
    root_html = _render_zola_tera_subset(index_tpl, _ctx(True), templates_dir=templates_dir)
    (portable_out / "index.html").write_text(root_html, encoding="utf-8")
    assert 'href="brand.css"' in root_html
    assert 'href="site.css"' in root_html
    assert 'src="brand/logo.png"' in root_html
    assert 'href="index.html"' in root_html
    assert 'href="discovery/index.html"' in root_html
    assert 'href="bom/index.html"' in root_html
    assert ".invalid" not in root_html
    assert "<script" not in root_html.lower()

    for pg in pages:
        sub_html = _render_zola_tera_subset(page_tpl, _ctx(True, page_obj=pg), templates_dir=templates_dir)
        slug = pg["components"][0]
        sub_dir = portable_out / slug
        sub_dir.mkdir(parents=True, exist_ok=True)
        (sub_dir / "index.html").write_text(sub_html, encoding="utf-8")
        assert 'href="../brand.css"' in sub_html
        assert 'href="../site.css"' in sub_html
        assert 'src="../brand/logo.png"' in sub_html
        assert 'href="../index.html"' in sub_html
        assert ".invalid" not in sub_html

    deep_html = _render_zola_tera_subset(page_tpl, _ctx(True, page_obj=deep_page), templates_dir=templates_dir)
    assert 'href="../../brand.css"' in deep_html
    assert 'href="../../site.css"' in deep_html
    assert 'src="../../brand/logo.png"' in deep_html
    assert 'href="../../index.html"' in deep_html
    assert ".invalid" not in deep_html

    (portable_out / "brand.css").write_text(
        ':root { --fd-tenant-logo-url: url("brand/logo.png"); }\n',
        encoding="utf-8",
    )
    assert zola_runner.validate_compiled_site(str(portable_out), white_label=False) == []

    # 2. Hosted mode (portable_urls=False)
    hosted_out = tmp_path / "hosted_rendered"
    hosted_out.mkdir()
    hosted_root = _render_zola_tera_subset(index_tpl, _ctx(False), templates_dir=templates_dir)
    (hosted_out / "index.html").write_text(hosted_root, encoding="utf-8")
    assert 'href="brand.css"' in hosted_root
    assert 'href="site.css"' in hosted_root
    assert 'src="brand/logo.png"' in hosted_root
    assert 'href="./"' in hosted_root
    assert 'href="discovery/"' in hosted_root
    assert 'href="bom/"' in hosted_root
    assert ".invalid" not in hosted_root

    hosted_sub = _render_zola_tera_subset(page_tpl, _ctx(False, page_obj=pages[0]), templates_dir=templates_dir)
    (hosted_out / "discovery").mkdir()
    (hosted_out / "discovery" / "index.html").write_text(hosted_sub, encoding="utf-8")
    assert 'href="../brand.css"' in hosted_sub
    assert 'href="../site.css"' in hosted_sub
    assert 'src="../brand/logo.png"' in hosted_sub
    assert 'href="../"' in hosted_sub
    assert ".invalid" not in hosted_sub

    assert zola_runner.validate_compiled_site(str(hosted_out), white_label=True) == []
