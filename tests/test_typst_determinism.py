"""Regression tests for deterministic Typst 0.15.1 PDF builds and Dockerfile font pinning."""
from __future__ import annotations

import hashlib
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
SCRIPTS_DIR = REPO_ROOT / "scripts"
for _p in (BACKEND_DIR, SCRIPTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import db  # noqa: E402
import integrations  # noqa: E402
import routes_stage02c_04  # noqa: E402

AVENUES: list[tuple[str, str]] = [
    ("MAT-20261225-101", "SpatialOps"),
    ("MAT-20261225-102", "SLCreations"),
    ("MAT-20261225-103", "Defiant Fungi"),
    ("MAT-20261225-104", "FieldIT"),
    ("MAT-20261225-105", "FieldIT-WhiteLabel"),
]


class FakeHandler:
    def __init__(self) -> None:
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
        self.status_code: int | None = None
        self.payload: dict[str, Any] = {}

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.status_code = code
        self.payload = payload


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_get_state_exposes_immutable_created_at(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()

    created = db.create_matter("internal", "MAT-20261225-100", entity="SpatialOps", nickname="Immutability Check")
    assert created.get("created_at")
    first_created_at = created["created_at"]

    time.sleep(1.1)
    updated = db.update_state("internal", {"matter_id": "MAT-20261225-100", "nickname": "Updated Nickname"})
    assert updated["created_at"] == first_created_at
    assert updated["updated_at"] != first_created_at


@pytest.mark.skipif(shutil.which("typst") is None, reason="typst binary not installed on PATH")
def test_stage02c_compile_is_byte_identical_across_all_avenues_with_delay(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()

    tenant_dir = data_dir / "tenants" / "internal"
    created_timestamps: dict[str, str] = {}
    for mid, entity in AVENUES:
        st = db.create_matter(
            "internal",
            mid,
            entity=entity,
            isolated=True,
            nickname=f"{entity} Determinism Rig",
            intake_summary=f"Deterministic Stage 02c compile check for {entity}.",
        )
        db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"}}, allow_quote_approval=True)
        created_timestamps[mid] = st["created_at"]
        mdir = tenant_dir / mid
        mdir.mkdir(parents=True, exist_ok=True)
        (mdir / f"{mid}_Spec_v1.1.md").write_text(
            f"# Build Spec\n\nDeterministic assembly specification for {entity}.\n",
            encoding="utf-8",
        )

    # First compile pass across all 5 avenues
    first_hashes: dict[str, str] = {}
    for mid, entity in AVENUES:
        handler = FakeHandler()
        routes_stage02c_04.handle_post_stage02c_04(
            handler, "/api/stage02c/compile", {"matter_id": mid}
        )
        assert handler.status_code == 200, f"Run 1 failed for {entity}: {handler.payload}"
        assert handler.payload["status"] == "PASS"
        pdf_path = tenant_dir / f"{mid}_Deliverable_v1.1.pdf"
        typ_path = tenant_dir / f"{mid}_Deliverable_v1.1.typ"
        assert pdf_path.is_file()
        assert typ_path.is_file()

        typ_text = typ_path.read_text(encoding="utf-8")
        assert f'timestamp: "{created_timestamps[mid]}"' in typ_text
        if entity == "FieldIT-WhiteLabel":
            typ_body = "\n".join(
                line for line in typ_text.splitlines() if not line.startswith("#import ")
            )
            assert "spatialops" not in typ_body.lower()

        first_hashes[mid] = _sha256_file(pdf_path)

    # Wait >= 2 seconds so wall-clock time advances cleanly
    time.sleep(2.1)

    # Second compile pass across all 5 avenues
    for mid, entity in AVENUES:
        handler = FakeHandler()
        routes_stage02c_04.handle_post_stage02c_04(
            handler, "/api/stage02c/compile", {"matter_id": mid}
        )
        assert handler.status_code == 200, f"Run 2 failed for {entity}: {handler.payload}"
        assert handler.payload["status"] == "PASS"

        pdf_path = tenant_dir / f"{mid}_Deliverable_v1.1.pdf"
        typ_path = tenant_dir / f"{mid}_Deliverable_v1.1.typ"
        second_hash = _sha256_file(pdf_path)
        assert second_hash == first_hashes[mid], (
            f"Stage 02c SHA-256 mismatch for {entity}: {first_hashes[mid]} != {second_hash}"
        )

        # Self-generated deliverable files must not leak into the Section 04 manifest
        typ_text = typ_path.read_text(encoding="utf-8")
        manifest_section = typ_text.split('#section_bar("04"', 1)[1]
        assert f"{mid}_Deliverable_v1.1.typ" not in manifest_section
        assert f"{mid}_Deliverable_v1.1.pdf" not in manifest_section


@pytest.mark.skipif(shutil.which("typst") is None, reason="typst binary not installed on PATH")
def test_stage03m2_invoice_is_byte_identical_across_all_avenues_with_delay(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setattr(
        integrations,
        "create_gmail_draft",
        lambda payload, pdf_path: {"mode": "test_stub", "status": "ok"},
    )
    db.reset_init_state()
    db.init_db()

    tenant_dir = data_dir / "tenants" / "internal"
    created_timestamps: dict[str, str] = {}
    for mid, entity in AVENUES:
        st = db.create_matter(
            "internal",
            mid,
            entity=entity,
            isolated=True,
            nickname=f"{entity} Invoice Rig",
            intake_summary=f"Deterministic Stage 03-M2 invoice check for {entity}.",
        )
        db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}}, allow_quote_approval=True)
        created_timestamps[mid] = st["created_at"]

    # First invoice pass across all 5 avenues
    first_hashes: dict[str, str] = {}
    first_staged_at: dict[str, str] = {}
    for mid, entity in AVENUES:
        handler = FakeHandler()
        routes_stage02c_04.handle_post_stage02c_04(
            handler, "/api/stage03m2/invoice", {"matter_id": mid}
        )
        assert handler.status_code == 200, f"Run 1 failed for {entity}: {handler.payload}"
        assert handler.payload["status"] == "DRAFT_STAGED"
        pdf_path = tenant_dir / f"INV-{mid}_v1.1.pdf"
        typ_path = tenant_dir / f"INV-{mid}_v1.1.typ"
        assert pdf_path.is_file()
        assert typ_path.is_file()

        typ_text = typ_path.read_text(encoding="utf-8")
        assert f'timestamp: "{created_timestamps[mid]}"' in typ_text
        if entity == "FieldIT-WhiteLabel":
            typ_body = "\n".join(
                line for line in typ_text.splitlines() if not line.startswith("#import ")
            )
            assert "spatialops" not in typ_body.lower()
            assert "spatialops" not in handler.payload["draft"]["subject"].lower()
            assert "spatialops" not in handler.payload["draft"]["body"].lower()

        first_hashes[mid] = _sha256_file(pdf_path)
        first_staged_at[mid] = handler.payload["draft"]["staged_at"]

    # Wait >= 2 seconds so wall-clock time advances cleanly
    time.sleep(2.1)

    # Second invoice pass across all 5 avenues
    for mid, entity in AVENUES:
        handler = FakeHandler()
        routes_stage02c_04.handle_post_stage02c_04(
            handler, "/api/stage03m2/invoice", {"matter_id": mid}
        )
        assert handler.status_code == 200, f"Run 2 failed for {entity}: {handler.payload}"
        assert handler.payload["status"] == "DRAFT_STAGED"

        pdf_path = tenant_dir / f"INV-{mid}_v1.1.pdf"
        second_hash = _sha256_file(pdf_path)
        assert second_hash == first_hashes[mid], (
            f"Stage 03-M2 SHA-256 mismatch for {entity}: {first_hashes[mid]} != {second_hash}"
        )
        # Live wall-clock timestamp preserved for staged_at draft metadata
        assert handler.payload["draft"]["staged_at"] != first_staged_at[mid]


def test_dockerfile_pins_typst_and_six_brand_fonts_with_sha256() -> None:
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")

    # Typst 0.15.1 pin preserved
    assert "ARG TYPST_VERSION=0.15.1" in dockerfile
    assert "ARG TYPST_SHA256=" in dockerfile
    assert 'echo "${TYPST_SHA256}  /tmp/typst.tar.xz" | sha256sum -c -' in dockerfile

    # Immutable Google Fonts commit SHA (40 hex chars) and no mutable /main/ branch URLs
    commit_match = re.search(r"ARG GOOGLE_FONTS_COMMIT=([0-9a-f]{40})\b", dockerfile)
    assert commit_match is not None, "GOOGLE_FONTS_COMMIT must be pinned to a 40-char commit SHA"
    assert "raw.githubusercontent.com/google/fonts/main/" not in dockerfile

    # No || true anywhere on font downloads or fc-cache
    for line in dockerfile.splitlines():
        if any(tok in line for tok in ("google/fonts", "/usr/share/fonts/truetype/flightdeck", "fc-cache")):
            assert "|| true" not in line, f"Found forbidden '|| true' in line: {line}"

    # All 6 brand fonts verified via sha256sum -c -
    expected_fonts = [
        "SpaceGrotesk.ttf",
        "UnifrakturMaguntia-Book.ttf",
        "UnifrakturCook-Bold.ttf",
        "Barlow-Regular.ttf",
        "Barlow-Bold.ttf",
        "Lora-Italic.ttf",
    ]
    for font_name in expected_fonts:
        assert f"/usr/share/fonts/truetype/flightdeck/{font_name}" in dockerfile
        pattern = rf'echo "\$\{{FONT_[A-Z0-9_]+_SHA256\}}  /usr/share/fonts/truetype/flightdeck/{re.escape(font_name)}" \| sha256sum -c -'
        assert re.search(pattern, dockerfile), f"Missing sha256sum verification for {font_name}"
