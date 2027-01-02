"""Tests for templates/letterhead.typ, template discovery, and backend letterhead compilation."""
from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.typst_container

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
SCRIPTS_DIR = REPO_ROOT / "scripts"
for _p in (str(REPO_ROOT), str(BACKEND_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import branding  # noqa: E402
import db  # noqa: E402
import doc_helpers  # noqa: E402
import routes_get  # noqa: E402
import routes_stage02c_04  # noqa: E402

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


class _FakeHandler:
    def __init__(self, path: str = "", tenant_id: str | None = "internal") -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": tenant_id} if tenant_id is not None else {}
        self.status_code: int = 0
        self.payload: Any = None
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.payload = payload


def test_letterhead_template_and_sample_payload_exist_and_valid() -> None:
    tpl = REPO_ROOT / "templates" / "letterhead.typ"
    sample = REPO_ROOT / "templates" / "examples" / "letterhead_sample.json"
    assert tpl.is_file()
    assert sample.is_file()

    tpl_src = tpl.read_text(encoding="utf-8")
    theme_src = (REPO_ROOT / "templates" / "brand_theme.typ").read_text(encoding="utf-8")
    assert '#import "brand_theme.typ": *' in tpl_src
    assert "load_payload((:))" in tpl_src
    assert 'sys.inputs.at("payload"' in theme_src
    assert 'sys.inputs.at("payload_file"' in theme_src
    assert "brand_page_setup" in tpl_src
    assert "doc_masthead" in tpl_src
    assert "section_bar" in tpl_src
    assert "brand_table" in tpl_src
    assert "callout_box" in tpl_src

    data = json.loads(sample.read_text(encoding="utf-8"))
    assert data["header_style"] in ("dark", "light")
    assert data["subject"]
    assert data["sender"]["name"]
    assert data["recipient"]["name"]
    assert isinstance(data["paragraphs"], list) and len(data["paragraphs"]) >= 1
    assert isinstance(data["sections"], list) and len(data["sections"]) >= 1
    assert isinstance(data["tables"], list) and len(data["tables"]) >= 1


def test_template_discovery_and_get_api_templates() -> None:
    templates = doc_helpers.list_typst_templates()
    names = [t["name"] for t in templates]
    assert "letterhead" in names
    assert "brand_theme" not in names

    lh = next(t for t in templates if t["name"] == "letterhead")
    assert lh["filename"] == "letterhead.typ"
    assert lh["path"] == "templates/letterhead.typ"
    assert lh["compile_endpoint"] == "/api/templates/letterhead/compile"
    assert lh["supports_payload_file"] is True
    assert lh["supports_inline_payload"] is True

    h = _FakeHandler("/api/templates")
    routes_get.handle_get(h)
    assert h.status_code == 200
    assert any(t["name"] == "letterhead" for t in h.payload["templates"])
    assert set(h.payload["brands"]) == {"spatialops", "slcreations", "defiant_fungi", "it_whitelabel"}


def test_sanitize_letterhead_payload_strips_markers_and_scrubs_parent_brands() -> None:
    raw = {
        "subject": "TODO: Update from SpatialOps, LLC and SLCreations",
        "paragraphs": [
            "PLACEHOLDER text from Defiant Fungi at /content/drive/MyDrive/secret",
            "Clean operational update for IT Field Services.",
        ],
        "sender": {"organization": "SpatialOps, LLC", "name": "Ops Lead"},
        "sections": [{"heading": "Scope", "bullets": ["SpatialOps rack handoff"]}],
    }

    normal = doc_helpers.sanitize_letterhead_payload(raw, white_label=False)
    assert "TODO" not in normal["subject"]
    assert "PLACEHOLDER" not in normal["paragraphs"][0]
    assert "/content/drive/" not in normal["paragraphs"][0]
    assert "SpatialOps, LLC" in normal["subject"]

    wl = doc_helpers.sanitize_letterhead_payload(raw, white_label=True)
    assert wl["white_label"] is True
    dumped = json.dumps(wl).lower()
    for forbidden in ("spatialops", "slcreations", "defiant fungi", "todo", "placeholder", "/content/drive/"):
        assert forbidden not in dumped
    assert "IT Field Services" in wl["paragraphs"][1]

    with pytest.raises(ValueError, match="JSON object"):
        doc_helpers.sanitize_letterhead_payload(["not", "a", "dict"])


def test_resolve_letterhead_asset_path_enforces_containment(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    good_png = allowed / "sig.png"
    good_png.write_bytes(b"\x89PNG\r\n\x1a\n")

    outside_png = tmp_path / "outside.png"
    outside_png.write_bytes(b"\x89PNG\r\n\x1a\n")

    bad_ext = allowed / "script.py"
    bad_ext.write_text("print(1)\n", encoding="utf-8")

    assert doc_helpers.resolve_letterhead_asset_path("", [str(allowed)]) == ""
    assert Path(doc_helpers.resolve_letterhead_asset_path("sig.png", [str(allowed)])).resolve() == good_png.resolve()

    for bad in ("../outside.png", str(outside_png), "/etc/passwd", "script.py", "missing.png"):
        with pytest.raises(ValueError, match="invalid_asset_path"):
            doc_helpers.resolve_letterhead_asset_path(bad, [str(allowed)])


def test_letterhead_api_compile_matter_scoped_mocked_typst_determinism_and_sidecar(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()

    mid = "MAT-20261226-301"
    created = db.create_matter("internal", mid, entity="SpatialOps", nickname="Letterhead Matter")
    expected_iso, expected_epoch = branding.resolve_build_timestamp(created["created_at"])

    current_ts = {"value": "2026-12-26T10:00:00Z"}
    monkeypatch.setattr(db, "utc_now", lambda: current_ts["value"])
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "typst 0.15.1\n")

    recorded_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1\n", stderr="")
        recorded_cmds.append(list(cmd))
        ts_idx = cmd.index("--creation-timestamp")
        root_dir = Path(cmd[cmd.index("--root") + 1])
        pf_arg = next(arg for arg in cmd if arg.startswith("payload_file="))
        pf_rel = pf_arg.split("=", 1)[1].lstrip("/")
        payload_bytes = (root_dir / pf_rel).read_bytes()
        Path(cmd[-1]).write_bytes(
            b"%PDF-1.4\n" + hashlib.sha256(payload_bytes + cmd[ts_idx + 1].encode()).digest()
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    req_body = {
        "matter_id": mid,
        "header_style": "light",
        "subject": "Milestone Confirmation",
        "paragraphs": ["Confirmed scope and schedule."],
    }

    h1 = _FakeHandler("/api/templates/letterhead/compile")
    routes_stage02c_04.handle_post_stage02c_04(h1, "/api/templates/letterhead/compile", req_body)
    assert h1.status_code == 200
    assert h1.payload["status"] == "PASS"
    assert h1.payload["template"] == "letterhead"
    assert h1.payload["brand"] == "spatialops"
    assert h1.payload["white_label"] is False
    assert h1.payload["matter_id"] == mid
    assert h1.payload["tenant_id"] == "internal"
    assert h1.payload["pdf_url"].startswith(f"/api/stage02/file?tenant_id=internal&matter_id={mid}&name=")
    assert _SHA256_HEX_RE.fullmatch(h1.payload["pdf_sha256"])

    tenant_root = data_dir / "tenants" / "internal"
    meta_path = tenant_root / h1.payload["meta_file"]
    ws_meta_path = tenant_root / mid / h1.payload["meta_file"]
    assert meta_path.is_file()
    assert ws_meta_path.is_file()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["template"] == "letterhead"
    assert meta["pdf_sha256"] == h1.payload["pdf_sha256"]
    assert meta["build_timestamp"] == expected_iso
    assert meta["creation_timestamp"] == expected_epoch
    assert meta["compiled_at"] == "2026-12-26T10:00:00Z"

    # Second run with later wall-clock time produces identical SHA-256
    current_ts["value"] = "2026-12-26T10:00:10Z"
    h2 = _FakeHandler("/api/templates/letterhead/compile")
    routes_stage02c_04.handle_post_stage02c_04(h2, "/api/templates/letterhead/compile", req_body)
    assert h2.status_code == 200
    assert h2.payload["pdf_sha256"] == h1.payload["pdf_sha256"]
    assert h2.payload["compiled_at"] == "2026-12-26T10:00:10Z"

    for cmd in recorded_cmds:
        assert cmd[cmd.index("--creation-timestamp") + 1] == str(expected_epoch)
        assert not branding._is_filesystem_root(cmd[cmd.index("--root") + 1])


def test_letterhead_api_enforces_white_label_fail_closed_and_asset_containment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()

    # Missing tenant_id -> HTTP 400 fail-closed
    h_missing_tenant = _FakeHandler("/api/templates/letterhead/compile", tenant_id=None)
    routes_stage02c_04.handle_post_stage02c_04(
        h_missing_tenant,
        "/api/templates/letterhead/compile",
        {"entity": "SpatialOps", "subject": "Test"},
    )
    assert h_missing_tenant.status_code == 400
    assert h_missing_tenant.payload["error"] == "missing_tenant_id"

    # Cross-tenant matter access -> HTTP 404
    db.create_matter("internal", "MAT-20261226-309", entity="SpatialOps", nickname="Internal Only")
    h_cross = _FakeHandler("/api/templates/letterhead/compile", tenant_id="acme")
    routes_stage02c_04.handle_post_stage02c_04(
        h_cross,
        "/api/templates/letterhead/compile",
        {"matter_id": "MAT-20261226-309", "subject": "Cross-Tenant Probe"},
    )
    assert h_cross.status_code == 404
    assert h_cross.payload["error"] == "matter_not_found"

    # Unknown entity standalone -> HTTP 422, zero files
    h_unk = _FakeHandler("/api/templates/letterhead/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h_unk,
        "/api/templates/letterhead/compile",
        {"entity": "Unknown-Brand-Typo", "subject": "Test"},
    )
    assert h_unk.status_code == 422
    assert h_unk.payload["error"] == "invalid_brand"
    assert list(data_dir.rglob("*.pdf")) == []

    # FieldIT with conflicting SpatialOps override -> HTTP 422, zero files
    h_conflict = _FakeHandler("/api/templates/letterhead/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h_conflict,
        "/api/templates/letterhead/compile",
        {"entity": "FieldIT-WhiteLabel", "brand_override": "SpatialOps", "subject": "Test"},
    )
    assert h_conflict.status_code == 422
    assert h_conflict.payload["error"] == "invalid_brand"
    assert list(data_dir.rglob("*.pdf")) == []

    # Path traversal in signature_image -> HTTP 400
    h_asset = _FakeHandler("/api/templates/letterhead/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h_asset,
        "/api/templates/letterhead/compile",
        {"entity": "SpatialOps", "signature_image": "../../etc/passwd"},
    )
    assert h_asset.status_code == 400
    assert h_asset.payload["error"] == "invalid_asset_path"

    # White-label standalone run scrubs parent marks from payload and omits parent logo
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "typst 0.15.1\n")
    captured_cmd: list[str] = []

    def fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1\n", stderr="")
        captured_cmd.extend(cmd)
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\nwhitelabel-ok\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    h_wl = _FakeHandler("/api/templates/letterhead/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h_wl,
        "/api/templates/letterhead/compile",
        {
            "entity": "FieldIT-WhiteLabel",
            "subject": "Dispatch from SpatialOps, LLC and Defiant Fungi",
            "paragraphs": ["Prepared by SLCreations, LLC for IT Field Services."],
            "creation_timestamp": 1797379200,
        },
    )
    assert h_wl.status_code == 200
    assert h_wl.payload["brand"] == "it_whitelabel"
    assert h_wl.payload["white_label"] is True

    joined_cmd = " ".join(captured_cmd)
    assert "brand_entity=it_whitelabel" in joined_cmd
    assert "brand_logo=" in joined_cmd
    assert "white_label=true" in joined_cmd
    assert "spatialops" not in joined_cmd.lower()

    payload_json_path = data_dir / "tenants" / "internal" / "letterheads" / "letterhead_it_whitelabel_v1.0.payload.json"
    payload_text = payload_json_path.read_text(encoding="utf-8").lower()
    for forbidden in ("spatialops", "slcreations", "defiant fungi"):
        assert forbidden not in payload_text


@pytest.mark.skipif(shutil.which("typst") is None, reason="typst binary not installed on PATH")
def test_letterhead_live_typst_default_inline_and_payload_file(tmp_path: Path) -> None:
    tpl = REPO_ROOT / "templates" / "letterhead.typ"

    # 1. Standalone default data
    pdf_default = tmp_path / "default.pdf"
    proc_default = subprocess.run(
        ["typst", "compile", "--creation-timestamp", "0", str(tpl), str(pdf_default)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_default.returncode == 0, proc_default.stderr
    assert pdf_default.is_file() and pdf_default.stat().st_size > 1000

    # 2. Sample payload_file + deterministic back-to-back check
    pdf_sample_1 = tmp_path / "sample1.pdf"
    pdf_sample_2 = tmp_path / "sample2.pdf"
    cmd_base = [
        "typst",
        "compile",
        "--root",
        str(REPO_ROOT),
        "--creation-timestamp",
        "1797379200",
        "--input",
        "payload_file=/templates/examples/letterhead_sample.json",
        *branding.typst_brand_args("SpatialOps", root=str(REPO_ROOT)),
        str(tpl),
    ]
    subprocess.run([*cmd_base, str(pdf_sample_1)], check=True, capture_output=True, text=True)
    time.sleep(1.1)
    subprocess.run([*cmd_base, str(pdf_sample_2)], check=True, capture_output=True, text=True)
    assert hashlib.sha256(pdf_sample_1.read_bytes()).hexdigest() == hashlib.sha256(pdf_sample_2.read_bytes()).hexdigest()

    # 3. Inline JSON payload with light header, special Typst chars, watermark, and status stamp
    inline_payload = json.dumps(
        {
            "header_style": "light",
            "subject": "Special chars #1 @client $250 *bold* _italic_ <tag>",
            "paragraphs": ["Inline payload paragraph with #hash and @mention."],
            "watermark_text": "DRAFT",
            "status": "VERIFIED",
        }
    )
    pdf_inline = tmp_path / "inline.pdf"
    proc_inline = subprocess.run(
        [
            "typst",
            "compile",
            "--root",
            str(REPO_ROOT),
            "--creation-timestamp",
            "0",
            "--input",
            f"payload={inline_payload}",
            str(tpl),
            str(pdf_inline),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_inline.returncode == 0, proc_inline.stderr
    assert pdf_inline.is_file() and pdf_inline.stat().st_size > 1000


@pytest.mark.skipif(shutil.which("typst") is None, reason="typst binary not installed on PATH")
def test_letterhead_live_typst_api_multi_brand_and_whitelabel_determinism(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()

    sample_payload = json.loads(
        (REPO_ROOT / "templates" / "examples" / "letterhead_sample.json").read_text(encoding="utf-8")
    )

    for entity in ("SpatialOps", "SLCreations", "Defiant Fungi", "FieldIT-WhiteLabel"):
        body = {
            "entity": entity,
            "creation_timestamp": 1797379200,
            "payload": sample_payload,
        }
        h1 = _FakeHandler("/api/templates/letterhead/compile")
        routes_stage02c_04.handle_post_stage02c_04(h1, "/api/templates/letterhead/compile", body)
        assert h1.status_code == 200, f"Failed for {entity}: {h1.payload}"
        assert h1.payload["status"] == "PASS"

        h2 = _FakeHandler("/api/templates/letterhead/compile")
        routes_stage02c_04.handle_post_stage02c_04(h2, "/api/templates/letterhead/compile", body)
        assert h2.status_code == 200
        assert h2.payload["pdf_sha256"] == h1.payload["pdf_sha256"], f"Non-deterministic letterhead for {entity}"
