"""Regression tests for confined Typst asset resolution and white-label stamp guards."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
for _p in (str(REPO_ROOT), str(BACKEND_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import branding  # noqa: E402
import db  # noqa: E402
import doc_helpers  # noqa: E402

# Minimal valid 1x1 PNG bytes for fixture files
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)

IN_PROJECT_BRAND_PNG = (
    REPO_ROOT
    / "stitch_spatialops_flightdeck_dashboard"
    / "assets"
    / "brand"
    / "spatialops-compass-icon.png"
)


def _setup_isolated_stores(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> tuple[Path, Path]:
    data_dir = tmp_path / "data"
    assets_dir = tmp_path / "tenant_assets"
    data_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(assets_dir))
    monkeypatch.delenv("FLIGHTDECK_TENANT_LOGOS_DIR", raising=False)
    db.reset_init_state()
    db.init_db()
    return data_dir, assets_dir


def _fake_typst_run(
    recorded: list[list[str]],
    captured_payloads: list[dict[str, Any]],
) -> Any:
    def _runner(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (test)\n", stderr="")
        recorded.append(list(cmd))
        root_dir = Path(cmd[cmd.index("--root") + 1])
        for idx, token in enumerate(cmd):
            if token == "--input" and idx + 1 < len(cmd):
                entry = cmd[idx + 1]
                if entry.startswith("payload="):
                    captured_payloads.append(json.loads(entry[len("payload=") :]))
                elif entry.startswith("payload_file="):
                    rel = entry[len("payload_file=") :].lstrip("/")
                    pf = root_dir / rel
                    if pf.is_file():
                        captured_payloads.append(json.loads(pf.read_text(encoding="utf-8")))
        ts_val = cmd[cmd.index("--creation-timestamp") + 1]
        out_pdf = Path(cmd[-1])
        out_pdf.write_bytes(
            b"%PDF-1.4\n" + hashlib.sha256(f"ts={ts_val}".encode("utf-8")).digest()
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    return _runner


# ---------------------------------------------------------------------------
# 1. resolve_confined_asset_path: traversal, control chars, symlinks, roots
# ---------------------------------------------------------------------------


def test_resolve_confined_asset_path_rejects_external_traversal_and_malformed(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "project"
    brand_dir = proj / "templates" / "assets" / "brand"
    brand_dir.mkdir(parents=True)
    good_png = brand_dir / "neutral-badge.png"
    good_png.write_bytes(_TINY_PNG)

    ext_png = tmp_path / "outside.png"
    ext_png.write_bytes(_TINY_PNG)
    # Also create an external file with the exact same basename as an in-project file
    ext_same_name = tmp_path / "neutral-badge.png"
    ext_same_name.write_bytes(_TINY_PNG)

    bad_inputs = [
        "/etc/hosts",
        str(ext_png),
        str(ext_same_name),
        "../outside.png",
        "templates/../../../outside.png",
        f"{proj}/../outside.png",
        r"templates\assets\brand\neutral-badge.png",
        r"..\outside.png",
        "neutral-badge.png\x00.txt",
        "\x00",
        "neutral-badge.png\n",
        "\rneutral-badge.png",
        "neutral\tbadge.png",
        "neutral\x1fbadge.png",
        "neutral\x7fbadge.png",
        "C:/templates/assets/brand/neutral-badge.png",
        "/nonexistent/neutral-badge.png",
    ]
    for bad in bad_inputs:
        assert (
            branding.resolve_confined_asset_path(bad, project_root=str(proj)) == ""
        ), f"Expected rejection for {bad!r}"

    # Valid in-project paths succeed
    expected = os.path.realpath(str(good_png))
    assert branding.resolve_confined_asset_path("neutral-badge.png", project_root=str(proj)) == expected
    assert (
        branding.resolve_confined_asset_path(
            "templates/assets/brand/neutral-badge.png", project_root=str(proj)
        )
        == expected
    )
    assert (
        branding.resolve_confined_asset_path(
            "/templates/assets/brand/neutral-badge.png", project_root=str(proj)
        )
        == expected
    )
    assert branding.resolve_confined_asset_path(str(good_png), project_root=str(proj)) == expected


def test_resolve_confined_asset_path_rejects_symlinks_escaping_or_internal(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "project"
    brand_dir = proj / "templates" / "assets" / "brand"
    brand_dir.mkdir(parents=True)
    real_inside = brand_dir / "real.png"
    real_inside.write_bytes(_TINY_PNG)

    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    outside_secret = outside_dir / "secret.png"
    outside_secret.write_bytes(_TINY_PNG)

    # 1. Leaf symlink escaping project_root
    escape_link = brand_dir / "escape.png"
    escape_link.symlink_to(outside_secret)

    # 2. Intermediate directory symlink escaping project_root
    dir_link = proj / "templates" / "assets" / "linked_dir"
    dir_link.symlink_to(outside_dir)

    # 3. Internal symlink inside project_root
    internal_link = brand_dir / "internal_link.png"
    internal_link.symlink_to(real_inside)

    assert branding.resolve_confined_asset_path("escape.png", project_root=str(proj)) == ""
    assert branding.resolve_confined_asset_path(str(escape_link), project_root=str(proj)) == ""
    assert (
        branding.resolve_confined_asset_path(
            "templates/assets/linked_dir/secret.png", project_root=str(proj)
        )
        == ""
    )
    assert branding.resolve_confined_asset_path(str(dir_link / "secret.png"), project_root=str(proj)) == ""
    assert branding.resolve_confined_asset_path("internal_link.png", project_root=str(proj)) == ""
    assert branding.resolve_confined_asset_path(str(internal_link), project_root=str(proj)) == ""


def test_resolve_confined_asset_path_white_label_parent_token_scrubbing(
    tmp_path: Path,
) -> None:
    # Checkout dir name itself contains "spatialops" (mirrors real repo checkout)
    proj = tmp_path / "spatialops-flightdeck-"
    brand_dir = proj / "templates" / "assets" / "brand"
    brand_dir.mkdir(parents=True)
    neutral = brand_dir / "clean-badge.png"
    neutral.write_bytes(_TINY_PNG)
    parent_mark = brand_dir / "spatialops-emblem.png"
    parent_mark.write_bytes(_TINY_PNG)
    slc_mark = brand_dir / "slcreations-seal.png"
    slc_mark.write_bytes(_TINY_PNG)

    # Neutral asset inside a checkout whose parent directory contains "spatialops" still resolves
    assert (
        branding.resolve_confined_asset_path(
            "templates/assets/brand/clean-badge.png",
            project_root=str(proj),
            white_label=True,
        )
        == os.path.realpath(str(neutral))
    )
    # Parent-branded assets are scrubbed when white_label=True
    assert (
        branding.resolve_confined_asset_path(
            "templates/assets/brand/spatialops-emblem.png",
            project_root=str(proj),
            white_label=True,
        )
        == ""
    )
    assert (
        branding.resolve_confined_asset_path(
            "slcreations-seal.png",
            project_root=str(proj),
            white_label=True,
        )
        == ""
    )


# ---------------------------------------------------------------------------
# 2. Tenant-partitioned stores & cross-tenant isolation
# ---------------------------------------------------------------------------


def test_tenant_store_resolution_and_cross_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir, assets_dir = _setup_isolated_stores(monkeypatch, tmp_path)
    proj = tmp_path / "project"
    proj.mkdir()

    # Create assets for tenant-a across all 4 supported partitioned store layouts
    a_logos = data_dir / "tenants" / "tenant-a" / "logos"
    a_logos.mkdir(parents=True)
    a_logo_file = a_logos / "lockup-logos.png"
    a_logo_file.write_bytes(_TINY_PNG)

    a_ext_assets = assets_dir / "tenant-a"
    a_ext_assets.mkdir(parents=True)
    a_ext_file = a_ext_assets / "lockup-ext.png"
    a_ext_file.write_bytes(_TINY_PNG)

    a_legacy = data_dir / "tenant_logos" / "tenant-a"
    a_legacy.mkdir(parents=True)
    a_legacy_file = a_legacy / "lockup-legacy.png"
    a_legacy_file.write_bytes(_TINY_PNG)

    a_wl_assets = data_dir / "tenants" / "acme-slug" / "assets"
    a_wl_assets.mkdir(parents=True)
    a_wl_file = a_wl_assets / "lockup-wl.png"
    a_wl_file.write_bytes(_TINY_PNG)

    # Create foreign tenant-b assets
    b_logos = data_dir / "tenants" / "tenant-b" / "logos"
    b_logos.mkdir(parents=True)
    b_secret = b_logos / "tenant-b-secret.png"
    b_secret.write_bytes(_TINY_PNG)

    b_ext = assets_dir / "tenant-b"
    b_ext.mkdir(parents=True)
    b_ext_secret = b_ext / "tenant-b-ext.png"
    b_ext_secret.write_bytes(_TINY_PNG)

    # Create symlink inside tenant-a pointing to tenant-b's secret
    a_escape_link = a_logos / "stolen.png"
    a_escape_link.symlink_to(b_secret)

    # Tenant A resolves all 4 of its own stores
    assert (
        branding.resolve_confined_asset_path(
            "lockup-logos.png",
            project_root=str(proj),
            tenant_id="tenant-a",
            allow_tenant_store=True,
            white_label=True,
        )
        == os.path.realpath(str(a_logo_file))
    )
    assert (
        branding.resolve_confined_asset_path(
            "tenant-a/lockup-ext.png",
            project_root=str(proj),
            tenant_id="tenant-a",
            allow_tenant_store=True,
            white_label=True,
        )
        == os.path.realpath(str(a_ext_file))
    )
    assert (
        branding.resolve_confined_asset_path(
            "lockup-legacy.png",
            project_root=str(proj),
            tenant_id="tenant-a",
            allow_tenant_store=True,
            white_label=True,
        )
        == os.path.realpath(str(a_legacy_file))
    )
    assert (
        branding.resolve_confined_asset_path(
            "acme-slug/lockup-wl.png",
            project_root=str(proj),
            tenant_id="tenant-a",
            tenant_slug="acme-slug",
            allow_tenant_store=True,
            white_label=True,
        )
        == os.path.realpath(str(a_wl_file))
    )

    # Tenant A referencing Tenant B fails closed in every form
    for foreign in (
        "tenant-b/tenant-b-secret.png",
        str(b_secret),
        str(b_ext_secret),
        "../tenant-b/logos/tenant-b-secret.png",
        "stolen.png",
        str(a_escape_link),
    ):
        assert (
            branding.resolve_confined_asset_path(
                foreign,
                project_root=str(proj),
                tenant_id="tenant-a",
                tenant_slug="acme-slug",
                allow_tenant_store=True,
                white_label=True,
            )
            == ""
        ), f"Tenant A should not resolve foreign/symlink asset {foreign!r}"


# ---------------------------------------------------------------------------
# 3. resolve_verified_stamp_path & _prepare_payload_assets & compile_dynamic_template
# ---------------------------------------------------------------------------


def test_resolve_verified_stamp_path_confinement_and_whitelabel(tmp_path: Path) -> None:
    ext_stamp = tmp_path / "external_stamp.png"
    ext_stamp.write_bytes(_TINY_PNG)

    assert branding.resolve_verified_stamp_path(str(ext_stamp)) == ""
    assert branding.resolve_verified_stamp_path("/etc/hosts") == ""
    assert branding.resolve_verified_stamp_path("../../etc/hosts") == ""
    assert branding.resolve_verified_stamp_path(str(IN_PROJECT_BRAND_PNG), white_label=True) == ""
    assert branding.resolve_verified_stamp_path("", white_label=True) == ""
    assert (
        branding.resolve_verified_stamp_path(str(IN_PROJECT_BRAND_PNG), white_label=False)
        == os.path.realpath(str(IN_PROJECT_BRAND_PNG))
    )


def test_qa_audit_certificate_white_label_suppresses_stamp_and_rejects_external(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ext_stamp = tmp_path / "evil_stamp.png"
    ext_stamp.write_bytes(_TINY_PNG)

    # 1. White-label QA cert with status=VERIFIED clears verified_stamp_path and stages nothing
    updated_wl, staged_wl = branding._prepare_payload_assets(
        "qa_audit_certificate",
        {
            "certificate_id": "CERT-WL-01",
            "status": "VERIFIED",
            "verified_stamp_path": str(IN_PROJECT_BRAND_PNG),
        },
        str(REPO_ROOT),
        white_label=True,
        extra_assets={},
    )
    assert updated_wl["verified_stamp_path"] == ""
    assert staged_wl == {}

    # 2. Non-white-label QA cert with external absolute path rejects it and never stages /assets/
    updated_ext, staged_ext = branding._prepare_payload_assets(
        "qa_audit_certificate",
        {
            "certificate_id": "CERT-EXT-01",
            "status": "VERIFIED",
            "verified_stamp_path": str(ext_stamp),
        },
        str(REPO_ROOT),
        white_label=False,
        extra_assets={},
    )
    assert updated_ext["verified_stamp_path"] == ""
    assert staged_ext == {}

    # 3. End-to-end compile_dynamic_template for white-label qa_audit_certificate
    recorded: list[list[str]] = []
    captured_payloads: list[dict[str, Any]] = []
    monkeypatch.setattr(subprocess, "run", _fake_typst_run(recorded, captured_payloads))

    pdf_out = tmp_path / "qa_wl.pdf"
    res = branding.compile_dynamic_template(
        "qa_audit_certificate",
        str(pdf_out),
        "FieldIT-WhiteLabel",
        payload={
            "certificate_id": "CERT-WL-E2E",
            "status": "VERIFIED",
            "verified_stamp_path": str(IN_PROJECT_BRAND_PNG),
        },
        white_label=True,
        created_at="2026-12-26T00:00:00Z",
    )
    assert res["status"] == "PASS"
    assert res["white_label"] is True
    assert len(captured_payloads) == 1
    assert captured_payloads[0]["verified_stamp_path"] == ""
    assert "spatialops" not in json.dumps(captured_payloads[0]).lower()
    assert Path(res["meta_path"]).is_file()


def test_whitelabel_brand_kit_compile_confines_tenant_lockups(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir, _assets_dir = _setup_isolated_stores(monkeypatch, tmp_path)

    # Tenant A lockup
    a_logos = data_dir / "tenants" / "tenant-a" / "logos"
    a_logos.mkdir(parents=True)
    a_lockup = a_logos / "acme-dark.png"
    a_lockup.write_bytes(_TINY_PNG)

    # Tenant B lockup
    b_logos = data_dir / "tenants" / "tenant-b" / "logos"
    b_logos.mkdir(parents=True)
    b_lockup = b_logos / "rival-dark.png"
    b_lockup.write_bytes(_TINY_PNG)

    # External file outside both project_root and tenant stores
    ext_png = tmp_path / "secret.png"
    ext_png.write_bytes(_TINY_PNG)

    recorded: list[list[str]] = []
    captured_payloads: list[dict[str, Any]] = []
    monkeypatch.setattr(subprocess, "run", _fake_typst_run(recorded, captured_payloads))

    pdf_out = tmp_path / "brand_kit_a.pdf"
    res = branding.compile_dynamic_template(
        "whitelabel_brand_kit",
        str(pdf_out),
        "FieldIT-WhiteLabel",
        white_label=True,
        tenant_id="tenant-a",
        payload={
            "tenant_name": "Acme Field Co",
            "logo_lockups": [
                {"label": "OWN", "surface": "dark", "asset_path": "acme-dark.png"},
                {"label": "FOREIGN_REL", "surface": "dark", "asset_path": "tenant-b/rival-dark.png"},
                {"label": "FOREIGN_ABS", "surface": "dark", "asset_path": str(b_lockup)},
                {"label": "EXTERNAL", "surface": "dark", "asset_path": str(ext_png)},
                {"label": "TRAVERSAL", "surface": "dark", "asset_path": "../../etc/hosts"},
            ],
        },
        created_at="2026-12-26T00:00:00Z",
    )
    assert res["status"] == "PASS"
    assert res["white_label"] is True
    assert len(captured_payloads) == 1
    lockups = captured_payloads[0]["logo_lockups"]
    assert lockups[0]["asset_path"] == "/assets/lockup_0_acme-dark.png"
    assert lockups[1]["asset_path"] == ""
    assert lockups[2]["asset_path"] == ""
    assert lockups[3]["asset_path"] == ""
    assert lockups[4]["asset_path"] == ""


# ---------------------------------------------------------------------------
# 4. doc_helpers._resolve_stamp_asset & quote_sow lifecycle staging confinement
# ---------------------------------------------------------------------------


def test_doc_helpers_resolve_stamp_asset_rejects_out_of_root_and_traversal(
    tmp_path: Path,
) -> None:
    ext_stamp = tmp_path / "ext_stamp.png"
    ext_stamp.write_bytes(_TINY_PNG)

    for bad in (
        "/etc/hosts",
        str(ext_stamp),
        "../../etc/hosts",
        r"..\..\etc\hosts",
        "stamp.png\x00",
        "stamp.png\n",
    ):
        assert (
            doc_helpers._resolve_stamp_asset("VERIFIED", white_label=False, explicit_stamp=bad) == ""
        ), f"Expected _resolve_stamp_asset to reject {bad!r}"

    # White-label always returns empty string even with valid in-project stamp
    assert (
        doc_helpers._resolve_stamp_asset(
            "VERIFIED", white_label=True, explicit_stamp=str(IN_PROJECT_BRAND_PNG)
        )
        == ""
    )
    # Valid in-project stamp succeeds when non-white-label
    assert doc_helpers._resolve_stamp_asset(
        "VERIFIED", white_label=False, explicit_stamp=str(IN_PROJECT_BRAND_PNG)
    ) == os.path.realpath(str(IN_PROJECT_BRAND_PNG))


def test_quote_sow_lifecycle_compiler_rejects_external_stamp_and_clears_payload(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_stores(monkeypatch, tmp_path)
    ext_stamp = tmp_path / "external_stamp.png"
    ext_stamp.write_bytes(_TINY_PNG)

    recorded: list[list[str]] = []
    captured_payloads: list[dict[str, Any]] = []
    monkeypatch.setattr(subprocess, "run", _fake_typst_run(recorded, captured_payloads))

    pdf_out = tmp_path / "quote_ext_stamp.pdf"
    res = doc_helpers.compile_lifecycle_template(
        "quote_sow",
        str(pdf_out),
        entity="SpatialOps",
        payload={
            "matter_id": "MAT-20261226-999",
            "quote_number": "QTE-999",
            "status": "VERIFIED",
            "stamp_image": str(ext_stamp),
        },
        stamp_image=str(ext_stamp),
        created_at="2026-12-26T00:00:00Z",
    )
    assert res["status"] == "PASS"
    assert len(recorded) == 1
    assert not any(tok.startswith("stamp_image=") for tok in recorded[0])
    assert len(captured_payloads) == 1
    assert captured_payloads[0]["stamp_image"] == ""
