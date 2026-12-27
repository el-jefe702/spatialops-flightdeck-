"""Regression tests for manifest CAD archetype routing and Stage 02c QA gates."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
SCRIPTS_DIR = REPO_ROOT / "scripts"
for p in (str(REPO_ROOT), str(BACKEND_DIR), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import cad_router  # noqa: E402
import db  # noqa: E402
import doc_helpers  # noqa: E402
import routes_stage02  # noqa: E402
import routes_stage02c_04  # noqa: E402


class _FakeHandler:
    def __init__(self, principal: db.AuthPrincipal | None = None) -> None:
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
        self.status_code = 0
        self.payload: dict[str, Any] = {}
        if principal is not None:
            self.principal = principal

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.status_code = code
        self.payload = payload

    def _ollama_generate(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
        return "", "fallback"


def _setup_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    return data_dir


def _mock_typst(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (mock)\n", stderr="")
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\n%mock\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)


def test_stage02c_blocks_enclosure_box_on_non_box_matter_persists_hold_and_writes_no_typ(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _setup_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-001"
    db.create_matter(
        "internal",
        mid,
        entity="SpatialOps",
        nickname="P-35 Mustang Balsa Glider",
        intake_summary="Custom laser-cut balsa aircraft wing and fuselage",
    )
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"}},
        allow_quote_approval=True,
    )
    mdir = Path(doc_helpers.matter_dir("internal", mid))
    cad_router.render_sandboxed_scad(
        "enclosure_box",
        "spatialops",
        {"dim_length": 160, "dim_width": 120, "dim_height": 40, "dim_wall": 3.0},
        job_dir=str(mdir),
        header_comment="SpatialOps — Parametric CAD (enclosure_box) | Matter: MAT-20261226-001",
    )

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage02c/compile", {"matter_id": mid})
    assert h.status_code == 422
    assert h.payload["status"] == "HOLD"
    assert h.payload["exit_code"] == 1
    assert any("CAD_TEMPLATE_MISMATCH" in issue for issue in h.payload["issues"])

    # Blocked run must not write any .typ file to disk
    typ_file = data_dir / "tenants" / "internal" / f"{mid}_Deliverable_v1.1.typ"
    assert not typ_file.exists()

    # Matter state must persist gates["02c"] = "HOLD" and record an audit event
    state = db.get_state("internal", mid)
    assert state["gates"]["02c"] == "HOLD"
    assert any("Stage 02c HOLD" in ev["msg"] for ev in state["events"])


def test_stage02c_validates_locked_archetype_and_entity_tags(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    _mock_typst(monkeypatch)

    # Case 1: locked cad_archetype mismatch (angled_console locked, enclosure_box on disk)
    mid = "MAT-20261226-002"
    db.create_matter(
        "internal",
        mid,
        entity="SpatialOps",
        nickname="Telemetry Console",
        intake_summary="Sloped desktop console for telemetry",
    )
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "cad_archetype": "angled_console",
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"},
        },
        allow_quote_approval=True,
    )
    mdir = Path(doc_helpers.matter_dir("internal", mid))
    cad_router.render_sandboxed_scad("enclosure_box", "spatialops", {}, job_dir=str(mdir))

    h_mismatch = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h_mismatch, "/api/stage02c/compile", {"matter_id": mid})
    assert h_mismatch.status_code == 422
    assert any("CAD_TEMPLATE_MISMATCH" in issue for issue in h_mismatch.payload["issues"])

    # Case 2: cross-brand archetype (bas_relief_frame is slcreations-only, rejected on SpatialOps)
    (mdir / "enclosure_box.scad").unlink()
    cad_router.render_sandboxed_scad("bas_relief_frame", "slcreations", {}, job_dir=str(mdir))
    db.update_state("internal", {"matter_id": mid, "cad_archetype": ""})
    h_cross = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h_cross, "/api/stage02c/compile", {"matter_id": mid})
    assert h_cross.status_code == 422
    assert any("CAD_TEMPLATE_MISMATCH" in issue for issue in h_cross.payload["issues"])

    # Case 3: matching entity-allowed archetype passes
    (mdir / "bas_relief_frame.scad").unlink()
    db.update_state("internal", {"matter_id": mid, "cad_archetype": "angled_console"})
    cad_router.render_sandboxed_scad("angled_console", "spatialops", {}, job_dir=str(mdir))
    h_ok = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h_ok, "/api/stage02c/compile", {"matter_id": mid})
    assert h_ok.status_code == 200
    assert h_ok.payload["status"] == "PASS"


def test_stage02_generate_rejects_unmatched_brief_persists_archetype_and_preserves_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-003"
    db.create_matter(
        "internal",
        mid,
        entity="SpatialOps",
        nickname="Balsa Mustang Flyer",
        intake_summary="Custom lightweight balsa aircraft prototype",
    )
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)

    # Omitted cad_archetype with no matching entity-allowed keyword -> 400 CAD_ROUTER_REJECTED
    h_bad = _FakeHandler()
    routes_stage02.handle_post_stage02(h_bad, "/api/stage02/generate", {"matter_id": mid, "kind": "cad"})
    assert h_bad.status_code == 400
    assert h_bad.payload["error"] == "CAD_ROUTER_REJECTED"

    # Explicit cad_archetype="none" succeeds for doc/laser-only runs and persists "none"
    h_none = _FakeHandler()
    routes_stage02.handle_post_stage02(
        h_none,
        "/api/stage02/generate",
        {"matter_id": mid, "kind": "cad", "cad_archetype": "none"},
    )
    assert h_none.status_code == 200
    assert h_none.payload["cad_archetype"] == "none"
    assert db.get_state("internal", mid)["cad_archetype"] == "none"

    # Valid explicit archetype succeeds and persists cad_archetype in matter state
    h_ok = _FakeHandler()
    routes_stage02.handle_post_stage02(
        h_ok,
        "/api/stage02/generate",
        {"matter_id": mid, "kind": "cad", "cad_archetype": "angled_console"},
    )
    assert h_ok.status_code == 200
    assert h_ok.payload["cad_archetype"] == "angled_console"
    assert db.get_state("internal", mid)["cad_archetype"] == "angled_console"


def test_stage02_revise_enforces_validate_and_resolve_on_existing_and_fresh_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)

    # Fresh-render path (no prior .scad): unmatched brief without cad_archetype -> 400
    mid_fresh = "MAT-20261226-004"
    db.create_matter(
        "internal",
        mid_fresh,
        entity="SpatialOps",
        nickname="Custom Aircraft Rib",
        intake_summary="Balsa glider airfoil rib set",
    )
    db.update_state("internal", {"matter_id": mid_fresh, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)
    h_fresh_missing = _FakeHandler()
    routes_stage02.handle_post_stage02(
        h_fresh_missing,
        "/api/stage02/revise",
        {"matter_id": mid_fresh, "feedback": "adjust chord length"},
    )
    assert h_fresh_missing.status_code == 400
    assert h_fresh_missing.payload["error"] == "CAD_ROUTER_REJECTED"

    # Fresh-render path with disallowed entity archetype -> 400
    h_fresh_disallowed = _FakeHandler()
    routes_stage02.handle_post_stage02(
        h_fresh_disallowed,
        "/api/stage02/revise",
        {"matter_id": mid_fresh, "feedback": "use frame", "cad_archetype": "bas_relief_frame"},
    )
    assert h_fresh_disallowed.status_code == 400
    assert h_fresh_disallowed.payload["error"] == "CAD_ROUTER_REJECTED"

    # Fresh-render path with out-of-bounds param -> 400
    h_fresh_oob = _FakeHandler()
    routes_stage02.handle_post_stage02(
        h_fresh_oob,
        "/api/stage02/revise",
        {
            "matter_id": mid_fresh,
            "feedback": "wider console",
            "cad_archetype": "angled_console",
            "cad_params": {"dim_width": 9999},
        },
    )
    assert h_fresh_oob.status_code == 400
    assert h_fresh_oob.payload["error"] == "CAD_ROUTER_REJECTED"

    # Existing-.scad path: generate valid enclosure_box, then test invalid/valid revisions
    mid_existing = "MAT-20261226-005"
    db.create_matter(
        "internal",
        mid_existing,
        entity="SpatialOps",
        nickname="Field Box",
        intake_summary="Waterproof enclosure box",
    )
    db.update_state("internal", {"matter_id": mid_existing, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)
    h_gen = _FakeHandler()
    routes_stage02.handle_post_stage02(
        h_gen,
        "/api/stage02/generate",
        {"matter_id": mid_existing, "kind": "cad", "cad_archetype": "enclosure_box"},
    )
    assert h_gen.status_code == 200

    # Unknown cad_param on existing .scad -> 400
    h_unk = _FakeHandler()
    routes_stage02.handle_post_stage02(
        h_unk,
        "/api/stage02/revise",
        {"matter_id": mid_existing, "feedback": "add evil param", "cad_params": {"evil_key": 42}},
    )
    assert h_unk.status_code == 400
    assert h_unk.payload["error"] == "CAD_ROUTER_REJECTED"

    # Out-of-bounds cad_param on existing .scad -> 400
    h_oob = _FakeHandler()
    routes_stage02.handle_post_stage02(
        h_oob,
        "/api/stage02/revise",
        {"matter_id": mid_existing, "feedback": "huge wall", "cad_params": {"dim_wall": 500}},
    )
    assert h_oob.status_code == 400
    assert h_oob.payload["error"] == "CAD_ROUTER_REJECTED"

    # Disallowed archetype override on existing .scad -> 400
    h_dis = _FakeHandler()
    routes_stage02.handle_post_stage02(
        h_dis,
        "/api/stage02/revise",
        {"matter_id": mid_existing, "feedback": "switch archetype", "cad_archetype": "bas_relief_frame"},
    )
    assert h_dis.status_code == 400
    assert h_dis.payload["error"] == "CAD_ROUTER_REJECTED"

    # Valid param on existing .scad -> 200
    h_ok = _FakeHandler()
    routes_stage02.handle_post_stage02(
        h_ok,
        "/api/stage02/revise",
        {"matter_id": mid_existing, "feedback": "thicken wall", "cad_params": {"dim_wall": 4.5}},
    )
    assert h_ok.status_code == 200
    assert h_ok.payload["params"]["dim_wall"] == 4.5


@pytest.mark.parametrize(
    ("filename", "payload_bytes", "expect_pass"),
    [
        ("spoofed.png", b"this is plain text pretending to be a png", False),
        ("spoofed.jpg", b"not a jpeg header at all", False),
        ("spoofed.webp", b"RIFF\x00\x00\x00\x00WAVEfmt ", False),
        ("valid.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", True),
        ("valid.jpg", b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01", True),
        ("valid.jpeg", b"\xff\xd8\xff\xe1\x00\x18Exif\x00\x00", True),
        ("valid.webp", b"RIFF\x24\x00\x00\x00WEBPVP8 ", True),
    ],
)
def test_stage02c_reference_photo_magic_bytes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    filename: str,
    payload_bytes: bytes,
    expect_pass: bool,
) -> None:
    data_dir = _setup_db(monkeypatch, tmp_path)
    _mock_typst(monkeypatch)
    mid = "MAT-20261226-006"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Photo Magic Test")
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"}},
        allow_quote_approval=True,
    )
    mdir = Path(doc_helpers.matter_dir("internal", mid))
    (mdir / filename).write_bytes(payload_bytes)

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "require_reference_photo": True},
    )
    typ_file = data_dir / "tenants" / "internal" / f"{mid}_Deliverable_v1.1.typ"
    if expect_pass:
        assert h.status_code == 200
        assert h.payload["status"] == "PASS"
        assert typ_file.is_file()
    else:
        assert h.status_code == 422
        assert h.payload["status"] == "HOLD"
        assert any("REFERENCE_PHOTO_REQUIRED" in issue for issue in h.payload["issues"])
        assert not typ_file.exists()
        assert db.get_state("internal", mid)["gates"]["02c"] == "HOLD"


@pytest.mark.parametrize(
    ("body_flags", "expected_token"),
    [
        ({"waive_cad_check": True}, "waive_cad_check=true"),
        ({"cad_required": False}, "cad_required=false"),
        ({"waive_reference_photo": True, "waive_cad_check": True}, "waive_reference_photo=true"),
        ({"reference_photo_required": False, "cad_required": False}, "reference_photo_required=false"),
    ],
)
def test_stage02c_waivers_allow_admin_compile_and_record_principal_audit_event(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    body_flags: dict[str, Any],
    expected_token: str,
) -> None:
    _setup_db(monkeypatch, tmp_path)
    _mock_typst(monkeypatch)
    mid = "MAT-20261226-007"
    db.create_matter(
        "internal",
        mid,
        entity="SpatialOps",
        nickname="Balsa Mustang Flyer",
        intake_summary="Custom balsa aircraft wing",
    )
    db.update_state("internal", {"matter_id": mid, "revision": "v1.2", "gates": {"03-m1": "APPROVED", "02": "REVISED_V1_2"}}, allow_quote_approval=True)
    mdir = Path(doc_helpers.matter_dir("internal", mid))
    cad_router.render_sandboxed_scad("enclosure_box", "spatialops", {}, job_dir=str(mdir))
    # Attach a valid reference photo when only CAD check is waived
    if "waive_reference_photo" not in body_flags and "reference_photo_required" not in body_flags:
        (mdir / "ref.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")

    admin_principal = db.AuthPrincipal(
        user_id="admin-ops-42",
        tenant_id="internal",
        role=db.ROLE_INTERNAL_ADMIN,
        allowed_avenues=db.ALL_AVENUES,
        auth_method="cf_access_jwt",
        email="ops-admin@spatialops.example",
    )
    req_body: dict[str, Any] = {"matter_id": mid, **body_flags}
    h = _FakeHandler(principal=admin_principal)
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage02c/compile", req_body)
    assert h.status_code == 200
    assert h.payload["status"] == "PASS"

    events = db.get_state("internal", mid)["events"]
    assert any(
        "Stage 02c QA waiver applied" in ev["msg"]
        and "admin-ops-42" in ev["msg"]
        and expected_token in ev["msg"]
        for ev in events
    )


@pytest.mark.parametrize(
    "waiver_body",
    [
        {"waive_cad_check": True},
        {"cad_required": False},
        {"waive_reference_photo": True},
        {"reference_photo_required": False},
    ],
)
def test_stage02c_rejects_tenant_operator_waiver_flags_with_403_before_compile(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    waiver_body: dict[str, Any],
) -> None:
    _setup_db(monkeypatch, tmp_path)

    def _forbid_subprocess(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Typst/Zola must not run when non-admin waiver is rejected")

    monkeypatch.setattr(subprocess, "run", _forbid_subprocess)

    mid = "MAT-20261226-008"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Operator Waiver Test")
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"}},
        allow_quote_approval=True,
    )

    operator = db.AuthPrincipal(
        user_id="op-user-1",
        tenant_id="internal",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("SpatialOps",),
        auth_method="tenant_api_key",
    )
    h = _FakeHandler(principal=operator)
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, **waiver_body},
    )
    assert h.status_code == 403
    assert h.payload["error"] == "FORBIDDEN_ADMIN_ONLY"
    assert db.get_state("internal", mid)["gates"]["02c"] == "PENDING"


def test_stage02c_holds_when_cad_locked_or_non_box_matter_has_zero_scad_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _setup_db(monkeypatch, tmp_path)
    _mock_typst(monkeypatch)

    # Case 1: CAD-locked matter with only a markdown spec (zero .scad files) -> 422 HOLD
    mid_locked = "MAT-20261226-009"
    db.create_matter(
        "internal",
        mid_locked,
        entity="SpatialOps",
        nickname="Telemetry Console",
        intake_summary="Sloped desktop console for telemetry",
    )
    db.update_state(
        "internal",
        {
            "matter_id": mid_locked,
            "cad_archetype": "angled_console",
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"},
        },
        allow_quote_approval=True,
    )
    doc_helpers.put_matter_text(mid_locked, f"{mid_locked}_Spec_v1.1.md", "# Spec\n\nNo CAD yet.", tenant_id="internal")

    h_locked = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h_locked, "/api/stage02c/compile", {"matter_id": mid_locked})
    assert h_locked.status_code == 422
    assert h_locked.payload["status"] == "HOLD"
    assert any("CAD_TEMPLATE_MISMATCH" in issue for issue in h_locked.payload["issues"])
    assert db.get_state("internal", mid_locked)["gates"]["02c"] == "HOLD"
    assert not (data_dir / "tenants" / "internal" / f"{mid_locked}_Deliverable_v1.1.typ").exists()

    # Case 2: Non-box matter with zero .scad files -> 422 HOLD
    mid_non_box = "MAT-20261226-010"
    db.create_matter(
        "internal",
        mid_non_box,
        entity="SpatialOps",
        nickname="P-35 Mustang Balsa Glider",
        intake_summary="Custom laser-cut balsa aircraft wing",
    )
    db.update_state(
        "internal",
        {"matter_id": mid_non_box, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"}},
        allow_quote_approval=True,
    )
    doc_helpers.put_matter_text(mid_non_box, f"{mid_non_box}_Spec_v1.1.md", "# Spec\n\nNo CAD yet.", tenant_id="internal")

    h_non_box = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h_non_box, "/api/stage02c/compile", {"matter_id": mid_non_box})
    assert h_non_box.status_code == 422
    assert h_non_box.payload["status"] == "HOLD"
    assert any("CAD_TEMPLATE_MISMATCH" in issue for issue in h_non_box.payload["issues"])
    assert db.get_state("internal", mid_non_box)["gates"]["02c"] == "HOLD"


def test_stage02c_preserves_doc_only_matters_without_scad_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_db(monkeypatch, tmp_path)
    _mock_typst(monkeypatch)

    # Case 1: Explicit cad_archetype="none" even with non-box keywords
    mid_none = "MAT-20261226-011"
    db.create_matter(
        "internal",
        mid_none,
        entity="SpatialOps",
        nickname="Balsa Aircraft Manual",
        intake_summary="Documentation-only assembly guide",
    )
    db.update_state(
        "internal",
        {
            "matter_id": mid_none,
            "cad_archetype": "none",
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"},
        },
        allow_quote_approval=True,
    )
    h_none = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h_none, "/api/stage02c/compile", {"matter_id": mid_none})
    assert h_none.status_code == 200
    assert h_none.payload["status"] == "PASS"

    # Case 2: Unset cad_archetype without non-box keywords
    mid_doc = "MAT-20261226-012"
    db.create_matter(
        "internal",
        mid_doc,
        entity="SpatialOps",
        nickname="Field Operations SOP",
        intake_summary="Standard operating procedure document",
    )
    db.update_state(
        "internal",
        {"matter_id": mid_doc, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"}},
        allow_quote_approval=True,
    )
    h_doc = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h_doc, "/api/stage02c/compile", {"matter_id": mid_doc})
    assert h_doc.status_code == 200
    assert h_doc.payload["status"] == "PASS"
