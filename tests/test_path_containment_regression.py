"""Regression tests for matter/revision slug sanitization and path containment."""
from __future__ import annotations

import io
import os
import sys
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

import db  # noqa: E402
import doc_helpers  # noqa: E402
import integrations  # noqa: E402
from backend import app as flightdeck_app  # noqa: E402
from backend import routes_stage01  # noqa: E402
from backend import routes_stage02  # noqa: E402
from backend import routes_stage02c_04  # noqa: E402


class _DummyHandler:
    def __init__(self, path: str = "") -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
        self.status_code: int = 0
        self.json_body: Any = None
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload

    def _ollama_generate(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
        return "", "fallback"

    def _generate_nickname(self, content: str) -> tuple[str, str]:
        return "Test Rig", "preset"


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.init_db()
    db.seed_demo_matter()
    return data_dir


def test_safe_join_and_safe_revision_helpers(tmp_path: Path) -> None:
    base = tmp_path / "base"
    base.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")

    # Valid join stays within base
    valid = doc_helpers.safe_join(str(base), "sub", "file.txt")
    assert valid == os.path.realpath(str(base / "sub" / "file.txt"))

    # Traversal, absolute paths, empty parts, null bytes, and escaping symlinks are rejected
    for bad_parts in (
        (),
        ("",),
        ("..", "outside.txt"),
        ("sub", "..", "..", "outside.txt"),
        ("/etc/passwd",),
        ("a\x00b.txt",),
    ):
        with pytest.raises(ValueError, match="path_outside_data_dir"):
            doc_helpers.safe_join(str(base), *bad_parts)

    escape_link = base / "escape.txt"
    escape_link.symlink_to(outside)
    with pytest.raises(ValueError, match="path_outside_data_dir"):
        doc_helpers.safe_join(str(base), "escape.txt")

    # safe_revision preserves normal revisions and neutralizes traversal characters
    assert doc_helpers.safe_revision("v1.1") == "v1.1"
    assert doc_helpers.safe_revision("v2.3-rc1") == "v2.3-rc1"
    for raw in ("../evil", "../../etc/passwd", "v1..2/../../x", "v1.1\\evil", "", "..."):
        cleaned = doc_helpers.safe_revision(raw)
        assert "/" not in cleaned
        assert "\\" not in cleaned
        assert ".." not in cleaned
        assert len(cleaned) >= 1


def test_canary_stage04_traversal_blocked_without_creating_outside_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    canary_mid = "../canary_stage04_marker"

    h_create = _DummyHandler("/api/matters")
    routes_stage01.handle_post_stage01(
        h_create,
        "/api/matters",
        {"matter_id": canary_mid, "entity": "SpatialOps", "isolated": True},
    )
    assert h_create.status_code == 400
    assert h_create.json_body["error"] == "invalid_matter_id"

    h_commit = _DummyHandler("/api/stage04/commit")
    routes_stage02c_04.handle_post_stage02c_04(
        h_commit,
        "/api/stage04/commit",
        {"matter_id": canary_mid},
    )
    assert h_commit.status_code == 400
    assert h_commit.json_body["error"] == "invalid_matter_id"

    assert not (tmp_path / "canary_stage04_marker_catalog_manifest.json").exists()
    assert not (data_dir / "canary_stage04_marker_catalog_manifest.json").exists()


def test_stage02_revise_ignores_symlinked_scad_outside_mdir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = db.get_state("internal", db.DEFAULT_MATTER_ID)["matter_id"]
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)
    mdir = Path(doc_helpers.matter_dir("internal", mid))

    outside_secret = tmp_path / "outside_secret.scad"
    outside_secret.write_text("// TOP_SECRET_OUTSIDE_SCAD\ncube([99,99,99]);\n", encoding="utf-8")

    # Symlink both the exact revision candidate and a fallback .scad file to outside_secret
    (mdir / f"{mid}_Parametric_v1.1.scad").symlink_to(outside_secret)
    (mdir / "zz_fallback.scad").symlink_to(outside_secret)

    h = _DummyHandler("/api/stage02/revise")
    routes_stage02.handle_post_stage02(
        h,
        "/api/stage02/revise",
        {"matter_id": mid, "feedback": "make it taller", "cad_archetype": "enclosure_box"},
    )
    assert h.status_code == 200
    new_scad = mdir / f"{mid}_Parametric_v1.2.scad"
    assert new_scad.is_file()
    assert "TOP_SECRET_OUTSIDE_SCAD" not in new_scad.read_text(encoding="utf-8")


def test_stage02c_compile_skips_symlinked_inputs_and_qa_scads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    mid = db.get_state("internal", db.DEFAULT_MATTER_ID)["matter_id"]
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "nickname": "Balsa Mustang Flyer",
            "intake_summary": "mustang glider",
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"},
        },
        allow_quote_approval=True,
    )
    mdir = Path(doc_helpers.matter_dir("internal", mid))

    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("TOP_SECRET_LEAK_TOKEN", encoding="utf-8")

    (mdir / f"{mid}_Spec_v1.1.md").symlink_to(outside_secret)
    (mdir / f"{mid}_BOM_Pricing_v1.1.csv").symlink_to(outside_secret)
    (mdir / f"{mid}_LaserLayout_v1.1.svg").symlink_to(outside_secret)
    (mdir / "escaped.scad").symlink_to(outside_secret)

    h = _DummyHandler("/api/stage02c/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid},
    )
    # Symlinked escaped.scad must be ignored (not counted as real CAD), so CAD_TEMPLATE_MISMATCH triggers HOLD (422)
    assert h.status_code == 422
    assert any("CAD_TEMPLATE_MISMATCH" in issue for issue in h.json_body["issues"])

    # Blocked QA runs must not write a .typ file to disk
    typ_file = data_dir / "tenants" / "internal" / f"{mid}_Deliverable_v1.1.typ"
    assert not typ_file.exists()

    # Even when CAD check is waived, symlinked Spec/BOM/SVG inputs must still be skipped
    import subprocess

    def _fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (mock)\n", stderr="")
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    h_waived = _DummyHandler("/api/stage02c/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h_waived,
        "/api/stage02c/compile",
        {"matter_id": mid, "waive_cad_check": True},
    )
    assert h_waived.status_code == 200
    assert typ_file.is_file()
    assert "TOP_SECRET_LEAK_TOKEN" not in typ_file.read_text(encoding="utf-8")


def test_stage04_commit_skips_symlinked_spec_for_two_tier_indexing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = db.get_state("internal", db.DEFAULT_MATTER_ID)["matter_id"]
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "isolated": False,
            "intake_summary": "Internal build",
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
        },
        allow_quote_approval=True,
    )
    mdir = Path(doc_helpers.matter_dir("internal", mid))

    outside_secret = tmp_path / "outside_spec.md"
    outside_secret.write_text("TOP_SECRET_SPEC_CONTENT", encoding="utf-8")
    (mdir / f"{mid}_Spec_v1.1.md").symlink_to(outside_secret)

    captured_docs: list[dict[str, str]] = []
    monkeypatch.setattr(integrations, "sync_drive_catalog", lambda manifest, path: {"status": "ok"})
    monkeypatch.setattr(integrations, "push_qdrant_768d", lambda manifest, state=None: {"status": "ok"})

    def _fake_push_two_tier(manifest: dict[str, Any], docs: list[dict[str, str]], state: dict[str, Any]) -> dict[str, Any]:
        captured_docs.extend(docs)
        return {"status": "ok"}

    monkeypatch.setattr(integrations, "push_two_tier", _fake_push_two_tier)

    h = _DummyHandler("/api/stage04/commit")
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage04/commit", {"matter_id": mid})
    assert h.status_code == 200
    assert all("TOP_SECRET_SPEC_CONTENT" not in d["text"] for d in captured_docs)


def test_write_target_symlink_escape_returns_400_without_overwriting_outside_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    mid = db.get_state("internal", db.DEFAULT_MATTER_ID)["matter_id"]
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}}, allow_quote_approval=True)
    mdir = Path(doc_helpers.matter_dir("internal", mid))

    outside_target = tmp_path / "protected_outside.txt"
    outside_target.write_text("DO_NOT_OVERWRITE", encoding="utf-8")

    # Stage 02 generate write-target symlink
    (mdir / f"{mid}_Spec_v1.1.md").symlink_to(outside_target)
    h_gen = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(h_gen, "/api/stage02/generate", {"matter_id": mid, "kind": "spec"})
    assert h_gen.status_code == 400
    assert h_gen.json_body["error"] == "invalid_path"
    assert outside_target.read_text(encoding="utf-8") == "DO_NOT_OVERWRITE"

    # Stage 04 manifest write-target symlink
    (data_dir / "tenants" / "internal" / f"{mid}_catalog_manifest.json").symlink_to(outside_target)
    h_commit = _DummyHandler("/api/stage04/commit")
    routes_stage02c_04.handle_post_stage02c_04(h_commit, "/api/stage04/commit", {"matter_id": mid})
    assert h_commit.status_code == 400
    assert h_commit.json_body["error"] == "invalid_path"
    assert outside_target.read_text(encoding="utf-8") == "DO_NOT_OVERWRITE"


def test_normal_matter_id_and_revision_filenames_preserved(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261216-001"
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02c": "PASS"}},
        allow_quote_approval=True,
    )
    tdir = data_dir / "tenants" / "internal"
    mdir = tdir / mid

    monkeypatch.setattr(integrations, "sync_drive_catalog", lambda manifest, path: {"status": "ok"})
    monkeypatch.setattr(integrations, "push_qdrant_768d", lambda manifest, state=None: {"status": "ok"})

    h_gen = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(
        h_gen,
        "/api/stage02/generate",
        {"matter_id": mid, "kind": "all", "cad_archetype": "enclosure_box"},
    )
    assert h_gen.status_code == 200
    assert f"{mid}_Spec_v1.1.md" in h_gen.json_body["generated"]
    assert f"{mid}_BOM_Pricing_v1.1.csv" in h_gen.json_body["generated"]
    assert (mdir / f"{mid}_Spec_v1.1.md").is_file()
    assert (mdir / f"{mid}_BOM_Pricing_v1.1.csv").is_file()

    h_commit = _DummyHandler("/api/stage04/commit")
    routes_stage02c_04.handle_post_stage02c_04(h_commit, "/api/stage04/commit", {"matter_id": mid})
    assert h_commit.status_code == 200
    assert (tdir / f"{mid}_catalog_manifest.json").is_file()


def test_safe_join_rejects_absolute_path_even_inside_base(tmp_path: Path) -> None:
    base = tmp_path / "base"
    base.mkdir()
    inside_abs = str(base / "sub" / "file.txt")
    with pytest.raises(ValueError, match="path_outside_data_dir"):
        doc_helpers.safe_join(str(base), inside_abs)
    with pytest.raises(ValueError, match="path_outside_data_dir"):
        doc_helpers.safe_join(str(base), ".")


def test_strict_revision_validation_enforced_across_helpers_and_routes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = db.get_state("internal", db.DEFAULT_MATTER_ID)["matter_id"]

    for good_rev in ("v1", "v1.0", "v1.1", "v2.0", "v12.34"):
        assert doc_helpers.is_valid_revision(good_rev) is True
        assert doc_helpers.validate_revision(good_rev) == good_rev

    for bad_rev in ("1.1", "V1.1", "v1.2.3", "v1.2-rc1", "arbitrary", "../v1.1", "v1.1/evil", ""):
        assert doc_helpers.is_valid_revision(bad_rev) is False
        with pytest.raises(ValueError):
            doc_helpers.validate_revision(bad_rev)

        h_state = _DummyHandler("/api/state")
        routes_stage01.handle_post_stage01(
            h_state, "/api/state", {"matter_id": mid, "revision": bad_rev}
        )
        assert h_state.status_code == 400
        assert h_state.json_body["error"] == "invalid_revision"

        if bad_rev != "":
            code, payload = flightdeck_app.handle_reinject(
                mid, {"matter_id": mid, "revision": bad_rev}, tenant_id="internal"
            )
            assert code == 400
            assert payload["error"] == "invalid_revision"


def test_all_required_matter_id_endpoints_reject_malformed_ids(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    bad_mid = "../canary_escape"

    for route, payload in (
        ("/api/matters", {"matter_id": bad_mid, "entity": "SpatialOps", "isolated": True}),
        ("/api/state", {"matter_id": bad_mid, "nickname": "Escape"}),
        ("/api/webhook/intake", {"matter_id": bad_mid, "source": "n8n"}),
        ("/api/matter/fail_hard", {"matter_id": bad_mid, "reason": "test"}),
        ("/api/matter/remove", {"matter_id": bad_mid}),
        ("/api/matter/nickname", {"matter_id": bad_mid, "content": "Custom build"}),
    ):
        h = _DummyHandler(route)
        routes_stage01.handle_post_stage01(h, route, payload)
        assert h.status_code == 400, f"Expected 400 for {route}"
        assert h.json_body["error"] == "invalid_matter_id"

    code, res = flightdeck_app.handle_reinject(bad_mid, {"matter_id": bad_mid}, tenant_id="internal")
    assert code == 400
    assert res["error"] == "invalid_matter_id"
