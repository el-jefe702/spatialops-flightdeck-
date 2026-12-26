from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
SCRIPTS_DIR = REPO_ROOT / "scripts"
for _p in (str(REPO_ROOT), str(BACKEND_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import db  # noqa: E402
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
        self.status_code: int | None = None
        self.payload: Dict[str, Any] = {}

    def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
        self.status_code = code
        self.payload = payload


def _seed_matter(tmp_path: Path, mid: str, entity: str, rev: str = "v1.1") -> Path:
    db.create_matter(
        mid,
        entity=entity,
        nickname=f"{entity} Determinism Check",
        intake_summary="Deterministic Typst epoch-zero build verification.",
    )
    db.update_state(
        {
            "matter_id": mid,
            "revision": rev,
            "pricing_tier": "PARTNER_25",
            "full_value_usd": 240.0,
            "quote_usd": 180.0,
        }
    )
    mdir = tmp_path / "data" / mid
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
    return mdir


def test_stage02c_excludes_self_generated_files_omits_masthead_timestamp_and_writes_sidecar(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    db.init_db()

    mid = "MAT-20261225-210"
    rev = "v1.1"
    _seed_matter(tmp_path, mid, "SpatialOps", rev=rev)

    current_ts = {"value": "2026-12-25T10:00:00Z"}
    monkeypatch.setattr(db, "utc_now", lambda: current_ts["value"])
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "typst 0.15.1\n")

    recorded_cmds: List[List[str]] = []

    def fake_check_call(cmd: List[str], *a: Any, **kw: Any) -> int:
        recorded_cmds.append(list(cmd))
        # Deterministically derive mock PDF bytes from the .typ source
        typ_src = Path(cmd[-2]).read_bytes()
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\n" + hashlib.sha256(typ_src).digest())
        return 0

    monkeypatch.setattr(subprocess, "check_call", fake_check_call)

    h1 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h1, "/api/stage02c/compile", {"matter_id": mid})
    assert h1.status_code == 200
    assert h1.payload["status"] == "PASS"
    assert h1.payload["compiled_at"] == "2026-12-25T10:00:00Z"
    assert _SHA256_HEX_RE.fullmatch(h1.payload["pdf_sha256"])

    typ_path = tmp_path / "data" / f"{mid}_Deliverable_{rev}.typ"
    pdf_path = tmp_path / "data" / f"{mid}_Deliverable_{rev}.pdf"
    meta_path = tmp_path / "data" / f"{mid}_Deliverable_{rev}.meta.json"
    typ_src_1 = typ_path.read_text(encoding="utf-8")
    assert "timestamp:" not in typ_src_1
    assert f"{mid}_Deliverable_{rev}.typ" not in typ_src_1
    assert f"{mid}_Deliverable_{rev}.pdf" not in typ_src_1
    assert f"{mid}_Deliverable_{rev}.meta.json" not in typ_src_1

    assert meta_path.is_file()
    meta_1 = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta_1["pdf_sha256"] == h1.payload["pdf_sha256"]
    assert meta_1["compiled_at"] == "2026-12-25T10:00:00Z"
    assert meta_1["pdf_file"] == pdf_path.name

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

    for cmd in recorded_cmds:
        ts_idx = cmd.index("--creation-timestamp")
        assert cmd[ts_idx + 1] == "0"


def test_stage03m2_omits_masthead_timestamp_writes_sidecar_and_excludes_meta_from_gmail(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    db.init_db()

    mid = "MAT-20261225-211"
    rev = "v1.1"
    _seed_matter(tmp_path, mid, "FieldIT-WhiteLabel", rev=rev)

    current_ts = {"value": "2026-12-25T11:00:00Z"}
    monkeypatch.setattr(db, "utc_now", lambda: current_ts["value"])

    def fake_check_call(cmd: List[str], *a: Any, **kw: Any) -> int:
        typ_src = Path(cmd[-2]).read_bytes()
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\n" + hashlib.sha256(typ_src).digest())
        return 0

    monkeypatch.setattr(subprocess, "check_call", fake_check_call)

    gmail_attachments: List[str] = []

    def fake_create_gmail_draft(draft_payload: Dict[str, Any], pdf_path: str) -> Dict[str, Any]:
        gmail_attachments.append(pdf_path)
        return {"mode": "local_staged"}

    monkeypatch.setattr(integrations, "create_gmail_draft", fake_create_gmail_draft)

    h1 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h1, "/api/stage03m2/invoice", {"matter_id": mid})
    assert h1.status_code == 200
    assert h1.payload["status"] == "DRAFT_STAGED"
    assert h1.payload["compiled_at"] == "2026-12-25T11:00:00Z"
    assert h1.payload["draft"]["staged_at"] == "2026-12-25T11:00:00Z"
    assert h1.payload["draft"]["attachment"] == f"INV-{mid}_{rev}.pdf"
    assert _SHA256_HEX_RE.fullmatch(h1.payload["pdf_sha256"])

    typ_path = tmp_path / "data" / f"INV-{mid}_{rev}.typ"
    meta_path = tmp_path / "data" / f"INV-{mid}_{rev}.meta.json"
    typ_src_1 = typ_path.read_text(encoding="utf-8")
    assert "timestamp:" not in typ_src_1
    typ_body = "\n".join(typ_src_1.splitlines()[1:])
    assert "spatialops" not in typ_body.lower()

    assert meta_path.is_file()
    meta_1 = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta_1["pdf_sha256"] == h1.payload["pdf_sha256"]
    assert meta_1["compiled_at"] == "2026-12-25T11:00:00Z"
    assert meta_1["staged_at"] == "2026-12-25T11:00:00Z"

    current_ts["value"] = "2026-12-25T11:00:05Z"
    h2 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h2, "/api/stage03m2/invoice", {"matter_id": mid})
    assert h2.status_code == 200
    assert h2.payload["compiled_at"] == "2026-12-25T11:00:05Z"
    assert h2.payload["draft"]["staged_at"] == "2026-12-25T11:00:05Z"
    assert h2.payload["pdf_sha256"] == h1.payload["pdf_sha256"]
    assert typ_path.read_text(encoding="utf-8") == typ_src_1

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
        "FONT_SPACE_GROTESK_SHA256",
        "FONT_UNIFRAKTUR_MAGUNTIA_SHA256",
        "FONT_UNIFRAKTUR_COOK_SHA256",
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
    db.init_db()

    rev = "v1.1"
    for entity, mid in ALL_AVENUES:
        _seed_matter(tmp_path, mid, entity, rev=rev)

    first_pass: Dict[str, Dict[str, Any]] = {}
    for entity, mid in ALL_AVENUES:
        h = FakeHandler()
        routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage02c/compile", {"matter_id": mid})
        assert h.status_code == 200, f"Stage 02c pass 1 failed for {entity}: {h.payload}"
        assert h.payload["status"] == "PASS"
        pdf_path = tmp_path / "data" / f"{mid}_Deliverable_{rev}.pdf"
        meta_path = tmp_path / "data" / f"{mid}_Deliverable_{rev}.meta.json"
        actual_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        assert h.payload["pdf_sha256"] == actual_sha
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert meta["pdf_sha256"] == actual_sha
        assert meta["compiled_at"] == h.payload["compiled_at"]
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
        pdf_path = tmp_path / "data" / f"{mid}_Deliverable_{rev}.pdf"
        meta_path = tmp_path / "data" / f"{mid}_Deliverable_{rev}.meta.json"
        actual_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        assert actual_sha == first_pass[entity]["sha"], f"Non-deterministic Stage 02c PDF for {entity}"
        assert h.payload["pdf_sha256"] == actual_sha
        assert h.payload["compiled_at"] != first_pass[entity]["compiled_at"]
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert meta["pdf_sha256"] == actual_sha
        assert meta["compiled_at"] == h.payload["compiled_at"]


@pytest.mark.skipif(shutil.which("typst") is None, reason="typst CLI not installed")
def test_stage03m2_live_typst_deterministic_across_all_avenues(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    db.init_db()
    monkeypatch.setattr(integrations, "create_gmail_draft", lambda draft, pdf: {"mode": "local_staged"})

    rev = "v1.1"
    for entity, mid in ALL_AVENUES:
        _seed_matter(tmp_path, mid, entity, rev=rev)

    first_pass: Dict[str, Dict[str, Any]] = {}
    for entity, mid in ALL_AVENUES:
        h = FakeHandler()
        routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage03m2/invoice", {"matter_id": mid})
        assert h.status_code == 200, f"Stage 03-M2 pass 1 failed for {entity}: {h.payload}"
        assert h.payload["status"] == "DRAFT_STAGED"
        pdf_path = tmp_path / "data" / f"INV-{mid}_{rev}.pdf"
        meta_path = tmp_path / "data" / f"INV-{mid}_{rev}.meta.json"
        actual_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        assert h.payload["pdf_sha256"] == actual_sha
        assert h.payload["draft"]["staged_at"] == h.payload["compiled_at"]
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert meta["pdf_sha256"] == actual_sha
        assert meta["compiled_at"] == h.payload["compiled_at"]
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
        pdf_path = tmp_path / "data" / f"INV-{mid}_{rev}.pdf"
        meta_path = tmp_path / "data" / f"INV-{mid}_{rev}.meta.json"
        actual_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        assert actual_sha == first_pass[entity]["sha"], f"Non-deterministic Stage 03-M2 PDF for {entity}"
        assert h.payload["pdf_sha256"] == actual_sha
        assert h.payload["compiled_at"] != first_pass[entity]["compiled_at"]
        assert h.payload["draft"]["staged_at"] == h.payload["compiled_at"]
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert meta["pdf_sha256"] == actual_sha
        assert meta["compiled_at"] == h.payload["compiled_at"]
