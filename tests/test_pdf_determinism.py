from __future__ import annotations

import hashlib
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
import integrations  # noqa: E402
import routes_stage02c_04  # noqa: E402

ALL_AVENUES = (
    ("SpatialOps", "MAT-20261225-201"),
    ("SLCreations", "MAT-20261225-202"),
    ("Defiant Fungi", "MAT-20261225-203"),
    ("FieldIT", "MAT-20261225-204"),
    ("FieldIT-WhiteLabel", "MAT-20261225-205"),
)

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


class FakeHandler:
    def __init__(self) -> None:
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
        self.status_code: int | None = None
        self.payload: dict[str, Any] = {}

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.status_code = code
        self.payload = payload


def _seed_matter(
    tmp_path: Path,
    mid: str,
    entity: str,
    rev: str = "v1.1",
    isolated: bool = True,
) -> dict[str, Any]:
    created = db.create_matter(
        "internal",
        mid,
        entity=entity,
        isolated=isolated,
        nickname=f"{entity} Determinism Check",
        intake_summary="Deterministic Typst build metadata verification.",
    )
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "revision": rev,
            "pricing_tier": "PARTNER_25",
            "full_value_usd": 240.0,
            "quote_usd": 180.0,
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
        },
        allow_quote_approval=True,
    )
    mdir = tmp_path / "data" / "tenants" / "internal" / mid
    mdir.mkdir(parents=True, exist_ok=True)
    (mdir / f"{mid}_Spec_{rev}.md").write_text(
        f"# {entity} Build Spec\n\n## Overview\nDeterministic build fixture.\n",
        encoding="utf-8",
    )
    (mdir / f"{mid}_BOM_Pricing_{rev}.csv").write_text(
        "Line Item,Category,Qty/Hrs,Unit Rate ($),Line Total ($)\n"
        "Engineering & Fabrication,Services,1,240.00,240.00\n"
        "Partner Credit,Credit,-,-,-60.00\n"
        "Net Locked Quote Total,TOTAL,-,-,180.00\n",
        encoding="utf-8",
    )
    return created


def test_stage02c_preserves_created_at_excludes_sidecar_from_manifest_and_writes_metadata(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()

    mid = "MAT-20261225-210"
    rev = "v1.1"
    created = _seed_matter(tmp_path, mid, "SpatialOps", rev=rev)
    expected_iso, expected_epoch = branding.resolve_build_timestamp(created["created_at"])

    current_ts = {"value": "2026-12-25T10:00:00Z"}
    monkeypatch.setattr(db, "utc_now", lambda: current_ts["value"])

    recorded_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1\n", stderr="")
        recorded_cmds.append(list(cmd))
        # Deterministically derive mock PDF bytes from the .typ source + creation timestamp
        ts_idx = cmd.index("--creation-timestamp")
        typ_src = Path(cmd[-2]).read_bytes()
        Path(cmd[-1]).write_bytes(
            b"%PDF-1.4\n" + hashlib.sha256(typ_src + cmd[ts_idx + 1].encode()).digest()
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    h1 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h1, "/api/stage02c/compile", {"matter_id": mid})
    assert h1.status_code == 200
    assert h1.payload["status"] == "PASS"
    assert h1.payload["compiled_at"] == "2026-12-25T10:00:00Z"
    assert _SHA256_HEX_RE.fullmatch(h1.payload["pdf_sha256"])

    tdir = tmp_path / "data" / "tenants" / "internal"
    typ_path = tdir / f"{mid}_Deliverable_{rev}.typ"
    pdf_path = tdir / f"{mid}_Deliverable_{rev}.pdf"
    meta_path = tdir / f"{mid}_Deliverable_{rev}.meta.json"
    copied_meta_path = tdir / mid / f"{mid}_Deliverable_{rev}.meta.json"
    typ_src_1 = typ_path.read_text(encoding="utf-8")
    assert f'timestamp: "{expected_iso}"' in typ_src_1
    assert f"{mid}_Deliverable_{rev}.typ" not in typ_src_1
    assert f"{mid}_Deliverable_{rev}.pdf" not in typ_src_1
    assert f"{mid}_Deliverable_{rev}.meta.json" not in typ_src_1

    assert meta_path.is_file()
    assert copied_meta_path.is_file()
    meta_1 = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta_1["pdf_sha256"] == h1.payload["pdf_sha256"]
    assert meta_1["compiled_at"] == "2026-12-25T10:00:00Z"
    assert meta_1["build_timestamp"] == expected_iso
    assert meta_1["creation_timestamp"] == expected_epoch
    assert meta_1["pdf_file"] == pdf_path.name
    assert json.loads(copied_meta_path.read_text(encoding="utf-8")) == meta_1

    # Second compile sees previously generated .typ/.pdf/.meta.json on disk and must exclude them
    current_ts["value"] = "2026-12-25T10:00:05Z"
    h2 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h2, "/api/stage02c/compile", {"matter_id": mid})
    assert h2.status_code == 200
    assert h2.payload["compiled_at"] == "2026-12-25T10:00:05Z"
    assert h2.payload["pdf_sha256"] == h1.payload["pdf_sha256"]
    assert typ_path.read_text(encoding="utf-8") == typ_src_1

    meta_2 = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta_2["pdf_sha256"] == h2.payload["pdf_sha256"]
    assert meta_2["compiled_at"] == "2026-12-25T10:00:05Z"
    assert meta_2["creation_timestamp"] == expected_epoch
    assert meta_2["build_timestamp"] == expected_iso

    for cmd in recorded_cmds:
        ts_idx = cmd.index("--creation-timestamp")
        assert cmd[ts_idx + 1] == str(expected_epoch)


def test_stage03m2_preserves_created_at_writes_sidecar_and_excludes_meta_from_gmail(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()

    mid = "MAT-20261225-211"
    rev = "v1.1"
    created = _seed_matter(tmp_path, mid, "SpatialOps", rev=rev, isolated=False)
    expected_iso, expected_epoch = branding.resolve_build_timestamp(created["created_at"])

    current_ts = {"value": "2026-12-25T11:00:00Z"}
    monkeypatch.setattr(db, "utc_now", lambda: current_ts["value"])

    recorded_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1\n", stderr="")
        recorded_cmds.append(list(cmd))
        ts_idx = cmd.index("--creation-timestamp")
        typ_src = Path(cmd[-2]).read_bytes()
        Path(cmd[-1]).write_bytes(
            b"%PDF-1.4\n" + hashlib.sha256(typ_src + cmd[ts_idx + 1].encode()).digest()
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    gmail_attachments: list[str] = []

    def fake_create_gmail_draft(draft_payload: dict[str, Any], pdf_path: str) -> dict[str, Any]:
        gmail_attachments.append(pdf_path)
        return {"mode": "local_staged"}

    monkeypatch.setattr(integrations, "create_gmail_draft", fake_create_gmail_draft)

    h1 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h1, "/api/stage03m2/invoice", {"matter_id": mid, "white_label": True})
    assert h1.status_code == 200
    assert h1.payload["status"] == "DRAFT_STAGED"
    assert h1.payload["compiled_at"] == "2026-12-25T11:00:00Z"
    assert h1.payload["draft"]["staged_at"] == "2026-12-25T11:00:00Z"
    assert h1.payload["draft"]["attachment"] == f"INV-{mid}_{rev}.pdf"
    assert _SHA256_HEX_RE.fullmatch(h1.payload["pdf_sha256"])

    tdir = tmp_path / "data" / "tenants" / "internal"
    typ_path = tdir / f"INV-{mid}_{rev}.typ"
    meta_path = tdir / f"INV-{mid}_{rev}.meta.json"
    typ_src_1 = typ_path.read_text(encoding="utf-8")
    assert f'timestamp: "{expected_iso}"' in typ_src_1
    typ_body = "\n".join(typ_src_1.splitlines()[1:])
    assert "spatialops" not in typ_body.lower()

    assert meta_path.is_file()
    meta_1 = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta_1["pdf_sha256"] == h1.payload["pdf_sha256"]
    assert meta_1["compiled_at"] == "2026-12-25T11:00:00Z"
    assert meta_1["staged_at"] == "2026-12-25T11:00:00Z"
    assert meta_1["build_timestamp"] == expected_iso
    assert meta_1["creation_timestamp"] == expected_epoch

    current_ts["value"] = "2026-12-25T11:00:05Z"
    h2 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h2, "/api/stage03m2/invoice", {"matter_id": mid, "white_label": True})
    assert h2.status_code == 200
    assert h2.payload["compiled_at"] == "2026-12-25T11:00:05Z"
    assert h2.payload["draft"]["staged_at"] == "2026-12-25T11:00:05Z"
    assert h2.payload["pdf_sha256"] == h1.payload["pdf_sha256"]
    assert typ_path.read_text(encoding="utf-8") == typ_src_1

    for cmd in recorded_cmds:
        ts_idx = cmd.index("--creation-timestamp")
        assert cmd[ts_idx + 1] == str(expected_epoch)

    assert len(gmail_attachments) == 2
    assert all(p.endswith(".pdf") and not p.endswith(".meta.json") for p in gmail_attachments)


def test_dockerfile_pins_google_fonts_with_checksums_and_fail_fast() -> None:
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "ARG TYPST_VERSION=0.15.1" in dockerfile
    assert "ARG TYPST_SHA256=" in dockerfile
    assert "|| true" not in dockerfile
    assert "raw.githubusercontent.com/google/fonts/main/" not in dockerfile

    commit_match = re.search(r"ARG GOOGLE_FONTS_COMMIT=([0-9a-f]{40})\b", dockerfile)
    assert commit_match is not None, "GOOGLE_FONTS_COMMIT must be pinned to a full 40-char commit SHA"

    expected_font_args = (
        "FONT_SPACEGROTESK_SHA256",
        "FONT_UNIFRAKTURMAGUNTIA_SHA256",
        "FONT_UNIFRAKTURCOOK_SHA256",
        "FONT_BARLOW_REGULAR_SHA256",
        "FONT_BARLOW_BOLD_SHA256",
        "FONT_LORA_ITALIC_SHA256",
    )
    for arg_name in expected_font_args:
        assert re.search(rf"ARG {arg_name}=[0-9a-f]{{64}}\b", dockerfile), f"Missing 64-hex SHA-256 for {arg_name}"
        assert f"${{{arg_name}}}" in dockerfile

    assert dockerfile.count("sha256sum -c -") >= 3
    assert "&& fc-cache -f" in dockerfile


@pytest.mark.skipif(shutil.which("typst") is None, reason="typst CLI not installed")
def test_stage02c_live_typst_deterministic_across_all_avenues(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()

    rev = "v1.1"
    expected_ts: dict[str, tuple[str, int]] = {}
    for entity, mid in ALL_AVENUES:
        created = _seed_matter(tmp_path, mid, entity, rev=rev)
        expected_ts[mid] = branding.resolve_build_timestamp(created["created_at"])

    tdir = tmp_path / "data" / "tenants" / "internal"
    first_pass: dict[str, dict[str, Any]] = {}
    for entity, mid in ALL_AVENUES:
        h = FakeHandler()
        routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage02c/compile", {"matter_id": mid})
        assert h.status_code == 200, f"Stage 02c pass 1 failed for {entity}: {h.payload}"
        assert h.payload["status"] == "PASS"
        pdf_path = tdir / f"{mid}_Deliverable_{rev}.pdf"
        typ_path = tdir / f"{mid}_Deliverable_{rev}.typ"
        meta_path = tdir / f"{mid}_Deliverable_{rev}.meta.json"
        expected_iso, expected_epoch = expected_ts[mid]
        assert f'timestamp: "{expected_iso}"' in typ_path.read_text(encoding="utf-8")
        actual_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        assert h.payload["pdf_sha256"] == actual_sha
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert meta["pdf_sha256"] == actual_sha
        assert meta["compiled_at"] == h.payload["compiled_at"]
        assert meta["creation_timestamp"] == expected_epoch
        assert meta["build_timestamp"] == expected_iso
        first_pass[entity] = {
            "sha": actual_sha,
            "compiled_at": h.payload["compiled_at"],
        }

    # Wait >= 2 seconds so wall-clock timestamps advance before second compile pass
    time.sleep(2.1)

    for entity, mid in ALL_AVENUES:
        h = FakeHandler()
        routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage02c/compile", {"matter_id": mid})
        assert h.status_code == 200, f"Stage 02c pass 2 failed for {entity}: {h.payload}"
        pdf_path = tdir / f"{mid}_Deliverable_{rev}.pdf"
        meta_path = tdir / f"{mid}_Deliverable_{rev}.meta.json"
        expected_iso, expected_epoch = expected_ts[mid]
        actual_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        assert actual_sha == first_pass[entity]["sha"], f"Non-deterministic Stage 02c PDF for {entity}"
        assert h.payload["pdf_sha256"] == actual_sha
        assert h.payload["compiled_at"] != first_pass[entity]["compiled_at"]
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert meta["pdf_sha256"] == actual_sha
        assert meta["compiled_at"] == h.payload["compiled_at"]
        assert meta["creation_timestamp"] == expected_epoch
        assert meta["build_timestamp"] == expected_iso


@pytest.mark.skipif(shutil.which("typst") is None, reason="typst CLI not installed")
def test_stage03m2_live_typst_deterministic_across_all_avenues(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    monkeypatch.setattr(integrations, "create_gmail_draft", lambda draft, pdf: {"mode": "local_staged"})

    rev = "v1.1"
    expected_ts: dict[str, tuple[str, int]] = {}
    for entity, mid in ALL_AVENUES:
        created = _seed_matter(tmp_path, mid, entity, rev=rev)
        expected_ts[mid] = branding.resolve_build_timestamp(created["created_at"])

    tdir = tmp_path / "data" / "tenants" / "internal"
    first_pass: dict[str, dict[str, Any]] = {}
    for entity, mid in ALL_AVENUES:
        h = FakeHandler()
        routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage03m2/invoice", {"matter_id": mid})
        assert h.status_code == 200, f"Stage 03-M2 pass 1 failed for {entity}: {h.payload}"
        assert h.payload["status"] == "DRAFT_STAGED"
        pdf_path = tdir / f"INV-{mid}_{rev}.pdf"
        typ_path = tdir / f"INV-{mid}_{rev}.typ"
        meta_path = tdir / f"INV-{mid}_{rev}.meta.json"
        expected_iso, expected_epoch = expected_ts[mid]
        assert f'timestamp: "{expected_iso}"' in typ_path.read_text(encoding="utf-8")
        actual_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        assert h.payload["pdf_sha256"] == actual_sha
        assert h.payload["draft"]["staged_at"] == h.payload["compiled_at"]
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert meta["pdf_sha256"] == actual_sha
        assert meta["compiled_at"] == h.payload["compiled_at"]
        assert meta["creation_timestamp"] == expected_epoch
        assert meta["build_timestamp"] == expected_iso
        first_pass[entity] = {
            "sha": actual_sha,
            "compiled_at": h.payload["compiled_at"],
        }

    # Wait >= 2 seconds so wall-clock timestamps advance before second compile pass
    time.sleep(2.1)

    for entity, mid in ALL_AVENUES:
        h = FakeHandler()
        routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage03m2/invoice", {"matter_id": mid})
        assert h.status_code == 200, f"Stage 03-M2 pass 2 failed for {entity}: {h.payload}"
        pdf_path = tdir / f"INV-{mid}_{rev}.pdf"
        meta_path = tdir / f"INV-{mid}_{rev}.meta.json"
        expected_iso, expected_epoch = expected_ts[mid]
        actual_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        assert actual_sha == first_pass[entity]["sha"], f"Non-deterministic Stage 03-M2 PDF for {entity}"
        assert h.payload["pdf_sha256"] == actual_sha
        assert h.payload["compiled_at"] != first_pass[entity]["compiled_at"]
        assert h.payload["draft"]["staged_at"] == h.payload["compiled_at"]
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert meta["pdf_sha256"] == actual_sha
        assert meta["compiled_at"] == h.payload["compiled_at"]
        assert meta["creation_timestamp"] == expected_epoch
        assert meta["build_timestamp"] == expected_iso


def test_cross_stage_determinism_stage02c_stage03m2_and_stage04(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()

    mid = "MAT-20261227-901"
    rev = "v1.1"
    _seed_matter(tmp_path, mid, "SpatialOps", rev=rev, isolated=True)
    mdir = tmp_path / "data" / "tenants" / "internal" / mid
    (mdir / f"{mid}_LaserLayout_{rev}.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>\n',
        encoding="utf-8",
    )

    current_ts = {"value": "2026-12-27T10:00:00Z"}
    monkeypatch.setattr(db, "utc_now", lambda: current_ts["value"])
    monkeypatch.setattr(integrations, "create_gmail_draft", lambda draft, pdf: {"mode": "local_staged"})

    def fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1\n", stderr="")
        ts_idx = cmd.index("--creation-timestamp")
        typ_src = Path(cmd[-2]).read_bytes()
        inputs = [cmd[i + 1] for i in range(len(cmd) - 1) if cmd[i] == "--input"]
        digest = hashlib.sha256(
            typ_src + cmd[ts_idx + 1].encode("utf-8") + "|".join(inputs).encode("utf-8")
        ).digest()
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\n" + digest)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    tdir = tmp_path / "data" / "tenants" / "internal"

    # 1. Initial Stage 02c compile
    h02c_1 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h02c_1, "/api/stage02c/compile", {"matter_id": mid})
    assert h02c_1.status_code == 200, h02c_1.payload
    typ_02c_1 = (tdir / f"{mid}_Deliverable_{rev}.typ").read_text(encoding="utf-8")

    # 2. Stage 03-M2 invoice generation at a later wall-clock timestamp
    current_ts["value"] = "2026-12-27T10:05:00Z"
    h03_1 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h03_1, "/api/stage03m2/invoice", {"matter_id": mid})
    assert h03_1.status_code == 200, h03_1.payload
    assert (tdir / f"INV-{mid}_{rev}.pdf").is_file()
    assert (tdir / f"INV-{mid}_{rev}.meta.json").is_file()
    assert (tdir / f"INV-{mid}_{rev}_gmail_draft.json").is_file()
    assert (mdir / f"INV-{mid}_{rev}_build_log.json").is_file()

    # 3. Recompile Stage 02c after Stage 03-M2 -> byte-identical PDF & clean Section 04
    current_ts["value"] = "2026-12-27T10:10:00Z"
    h02c_2 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h02c_2, "/api/stage02c/compile", {"matter_id": mid})
    assert h02c_2.status_code == 200, h02c_2.payload
    assert h02c_2.payload["pdf_sha256"] == h02c_1.payload["pdf_sha256"]
    typ_02c_2 = (tdir / f"{mid}_Deliverable_{rev}.typ").read_text(encoding="utf-8")
    assert typ_02c_2 == typ_02c_1
    section04 = typ_02c_2.split("Produced Project Files & CAD Artifacts", 1)[1]
    assert f"INV-{mid}" not in section04
    assert ".meta.json" not in section04.lower()
    assert "_build_log.json" not in section04.lower()
    assert "_gmail_draft.json" not in section04.lower()
    assert "handoffsignoff" not in section04.lower()

    # 4. Initial Stage 04 Handoff Sign-Off
    current_ts["value"] = "2026-12-27T10:15:00Z"
    h04_1 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h04_1, "/api/stage04/handoff_signoff", {"matter_id": mid})
    assert h04_1.status_code == 200, h04_1.payload

    # 5. Recompile Stage 02c and Stage 03-M2 at later timestamps (updating sidecars on disk)
    current_ts["value"] = "2026-12-27T10:20:00Z"
    h02c_3 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h02c_3, "/api/stage02c/compile", {"matter_id": mid})
    assert h02c_3.status_code == 200, h02c_3.payload
    assert h02c_3.payload["pdf_sha256"] == h02c_1.payload["pdf_sha256"]
    assert (tdir / f"{mid}_Deliverable_{rev}.typ").read_text(encoding="utf-8") == typ_02c_1

    current_ts["value"] = "2026-12-27T10:25:00Z"
    h03_2 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h03_2, "/api/stage03m2/invoice", {"matter_id": mid})
    assert h03_2.status_code == 200, h03_2.payload
    assert h03_2.payload["pdf_sha256"] == h03_1.payload["pdf_sha256"]

    # 6. Regenerate Stage 04 Handoff Sign-Off -> byte-identical PDF & zero volatile sidecars
    current_ts["value"] = "2026-12-27T10:30:00Z"
    h04_2 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h04_2, "/api/stage04/handoff_signoff", {"matter_id": mid})
    assert h04_2.status_code == 200, h04_2.payload
    assert h04_2.payload["pdf_sha256"] == h04_1.payload["pdf_sha256"]

    state = db.get_state("internal", mid)
    handoff_payload = doc_helpers.build_handoff_signoff_payload(state)
    artifact_names = [a["name"] for a in handoff_payload["artifacts"]]
    assert all(not doc_helpers.is_volatile_sidecar(n) for n in artifact_names)
    assert all("handoffsignoff" not in n.lower() for n in artifact_names)
    assert f"{mid}_Deliverable_{rev}.pdf" in artifact_names
    assert f"INV-{mid}_{rev}.pdf" in artifact_names
    assert f"{mid}_Spec_{rev}.md" in artifact_names
    assert f"{mid}_BOM_Pricing_{rev}.csv" in artifact_names
    assert f"{mid}_LaserLayout_{rev}.svg" in artifact_names

    # Operator file listing still exposes all sidecars on disk
    all_matter_names = {fi["name"] for fi in doc_helpers.list_matter_files("internal", mid)}
    assert f"{mid}_Deliverable_{rev}.meta.json" in all_matter_names
    assert f"{mid}_Deliverable_{rev}_build_log.json" in all_matter_names
    assert f"INV-{mid}_{rev}_gmail_draft.json" in all_matter_names
