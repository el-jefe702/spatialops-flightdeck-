"""Tests for the Commercial Print Pack Typst 0.15.1 templates and backend wiring."""
from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import re
import shutil
import subprocess
import sys
import threading
import time
import zlib
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.typst_container

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
for _p in (REPO_ROOT, BACKEND_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import db  # noqa: E402
import doc_helpers  # noqa: E402
import print_pack  # noqa: E402
import typst_runner  # noqa: E402
from backend import app as flightdeck_app  # noqa: E402

TYPST_AVAILABLE = shutil.which("typst") is not None
PARENT_BRAND_TOKENS = ("spatialops", "slcreations", "defiant fungi", "defiant_fungi")
ALL_TEMPLATE_KEYS = ("datasheet", "workbook", "cards", "brochure")

EXAMPLE_TEMPLATE_MAP = [
    ("datasheet", "templates/examples/print_pack_datasheet_digital.json"),
    ("datasheet", "templates/examples/print_pack_datasheet_print.json"),
    ("datasheet", "templates/examples/print_pack_whitelabel_fieldit.json"),
    ("workbook", "templates/examples/print_pack_workbook_digital.json"),
    ("workbook", "templates/examples/print_pack_workbook_print.json"),
    ("cards", "templates/examples/print_pack_cards_business_print.json"),
    ("cards", "templates/examples/print_pack_cards_rack_digital.json"),
    ("brochure", "templates/examples/print_pack_brochure_digital.json"),
    ("brochure", "templates/examples/print_pack_brochure_print.json"),
]


class _FakeHandler:
    def __init__(
        self,
        tenant_id: str | None = "internal",
        principal: db.AuthPrincipal | None = None,
    ) -> None:
        self.headers: dict[str, str] = {"X-Tenant-Id": tenant_id} if tenant_id is not None else {}
        if principal is not None:
            self.principal = principal
        self.status_code: int | None = None
        self.payload: dict[str, Any] = {}

    def _send_json(self, code: int, payload: dict[str, Any], send_body: bool = True) -> None:
        self.status_code = code
        self.payload = payload


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _extract_pdf_searchable_text(pdf_path: Path) -> str:
    """Decompress FlateDecode PDF streams + raw PDF bytes to inspect for leaked brand text."""
    raw = pdf_path.read_bytes()
    chunks: list[bytes] = [raw]
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, flags=re.DOTALL):
        stream_data = match.group(1)
        try:
            chunks.append(zlib.decompress(stream_data))
        except zlib.error:
            chunks.append(stream_data)
    return b"\n".join(chunks).decode("latin-1", errors="ignore").lower()


# ----------------------------------------------------------------------------
# Unit Tests (always run, no typst binary required)
# ----------------------------------------------------------------------------


def test_registry_lists_all_four_commercial_print_pack_templates() -> None:
    templates = print_pack.list_print_pack_templates()
    keys = [t["key"] for t in templates]
    assert keys == ["datasheet", "workbook", "cards", "brochure"]
    for spec in templates:
        tpl_path = REPO_ROOT / spec["template_file"]
        assert tpl_path.is_file(), f"Missing template file: {tpl_path}"
        assert "digital" in spec["supported_modes"]
        assert "print" in spec["supported_modes"]
        for ex_rel in spec["example_payloads"]:
            ex_path = REPO_ROOT / ex_rel
            assert ex_path.is_file(), f"Missing example payload: {ex_path}"
            parsed = json.loads(ex_path.read_text(encoding="utf-8"))
            assert isinstance(parsed, dict)


def test_resolve_template_entry_aliases_and_fail_closed() -> None:
    assert print_pack.resolve_template_entry("datasheet")["key"] == "datasheet"
    assert print_pack.resolve_template_entry("print_pack_workbook.typ")["key"] == "workbook"
    assert print_pack.resolve_template_entry("templates/print_pack_cards.typ")["key"] == "cards"
    assert print_pack.resolve_template_entry("print_pack_brochure")["key"] == "brochure"
    with pytest.raises(ValueError, match="Unknown print-pack template"):
        print_pack.resolve_template_entry("letterhead")


def test_typst_special_character_escaping_and_sanitization() -> None:
    special = "Price #1 $250 @ops <tag> *bold* _ital_ [box]"
    escaped = doc_helpers.typst_escape(special)
    for ch in ("#", "$", "@", "<", ">", "*", "_", "[", "]"):
        assert f"\\{ch}" in escaped, f"Character {ch!r} was not escaped in {escaped!r}"

    payload = {
        "title": f"TODO {special}",
        "nested": {"note": "PLACEHOLDER SpatialOps, LLC /content/drive/ SLCreations Defiant Fungi"},
        "items": ["Item #1 $99 @user <ok> *x* _y_ [z]"],
    }
    escaped_payload = print_pack.escape_typst_payload(payload, white_label=True)
    assert escaped_payload["white_label"] is True
    assert "TODO" not in escaped_payload["title"]
    assert r"\#" in escaped_payload["title"]
    assert r"\$" in escaped_payload["title"]
    assert r"\@" in escaped_payload["title"]
    assert "PLACEHOLDER" not in escaped_payload["nested"]["note"]
    assert "/content/drive/" not in escaped_payload["nested"]["note"]
    lowered_note = escaped_payload["nested"]["note"].lower()
    for token in PARENT_BRAND_TOKENS:
        assert token not in lowered_note


def test_get_print_pack_templates_api_route() -> None:
    handler = _FakeHandler()
    handled = print_pack.handle_get_print_pack(handler, "/api/print-pack/templates")
    assert handled is True
    assert handler.status_code == 200
    assert handler.payload["status"] == "ok"
    assert len(handler.payload["templates"]) == 4
    assert handler.payload["output_modes"] == ["digital", "print"]
    assert "business_card" in handler.payload["card_modes"]
    assert "rack_card" in handler.payload["card_modes"]


def test_post_print_pack_compile_rejects_unknown_template_and_wl_conflict(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()

    handler = _FakeHandler()
    print_pack.handle_post_print_pack(
        handler,
        "/api/print-pack/compile",
        {"template": "nonexistent_tpl"},
    )
    assert handler.status_code == 422

    handler2 = _FakeHandler()
    print_pack.handle_post_print_pack(
        handler2,
        "/api/print-pack/compile",
        {
            "template": "datasheet",
            "entity": "FieldIT",
            "brand_override": "SpatialOps",
            "white_label": True,
        },
    )
    assert handler2.status_code == 422


# ----------------------------------------------------------------------------
# Typst 0.15.1 Compilation, Determinism & White-Label Isolation Tests
# ----------------------------------------------------------------------------


@pytest.mark.skipif(not TYPST_AVAILABLE, reason="typst binary not installed on PATH")
@pytest.mark.parametrize("template_key", ALL_TEMPLATE_KEYS)
def test_all_templates_compile_default_fallback_with_zero_warnings(
    template_key: str,
    tmp_path: Path,
) -> None:
    entry = print_pack.resolve_template_entry(template_key)
    tpl_path = REPO_ROOT / entry["template_file"]
    out_pdf = tmp_path / f"{template_key}_default.pdf"

    proc = subprocess.run(
        [
            "typst",
            "compile",
            "--root",
            str(REPO_ROOT),
            "--creation-timestamp",
            "0",
            str(tpl_path),
            str(out_pdf),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Compile failed for {template_key}: {proc.stderr}"
    assert "warning:" not in proc.stderr.lower(), f"Unexpected warnings for {template_key}: {proc.stderr}"
    assert out_pdf.is_file() and out_pdf.stat().st_size > 1000


@pytest.mark.skipif(not TYPST_AVAILABLE, reason="typst binary not installed on PATH")
@pytest.mark.parametrize("template_key", ALL_TEMPLATE_KEYS)
@pytest.mark.parametrize("output_mode", ("digital", "print"))
@pytest.mark.parametrize("page_size", ("us-letter", "a4"))
def test_all_templates_compile_digital_and_print_modes_with_zero_warnings(
    template_key: str,
    output_mode: str,
    page_size: str,
    tmp_path: Path,
) -> None:
    out_pdf = tmp_path / f"{template_key}_{output_mode}_{page_size}.pdf"
    result = print_pack.compile_print_pack(
        template_key,
        {"output_mode": output_mode, "page_size": page_size},
        str(out_pdf),
        entity="SpatialOps",
        creation_timestamp=1735689600,
    )
    assert result["status"] == "PASS"
    assert result["warnings"] == [], f"Unexpected Typst warnings: {result['warnings']}"
    assert out_pdf.is_file() and out_pdf.stat().st_size > 1000

    meta_path = Path(result["meta_path"])
    assert meta_path.is_file()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["pdf_sha256"] == _sha256_file(out_pdf)
    assert meta["output_mode"] == output_mode
    assert meta["page_size"] == page_size
    assert meta["creation_timestamp"] == 1735689600


@pytest.mark.skipif(not TYPST_AVAILABLE, reason="typst binary not installed on PATH")
@pytest.mark.parametrize("card_mode", ("business_card", "rack_card", "reference_card"))
def test_cards_template_supports_all_card_modes(card_mode: str, tmp_path: Path) -> None:
    out_pdf = tmp_path / f"cards_{card_mode}.pdf"
    result = print_pack.compile_print_pack(
        "cards",
        {"output_mode": "print", "card_mode": card_mode, "show_crop_marks": True},
        str(out_pdf),
        entity="SpatialOps",
        creation_timestamp=0,
    )
    assert result["status"] == "PASS"
    assert result["warnings"] == []
    assert out_pdf.is_file() and out_pdf.stat().st_size > 1000


@pytest.mark.skipif(not TYPST_AVAILABLE, reason="typst binary not installed on PATH")
@pytest.mark.parametrize("template_key,example_rel", EXAMPLE_TEMPLATE_MAP)
def test_all_example_payloads_compile_cleanly(
    template_key: str,
    example_rel: str,
    tmp_path: Path,
) -> None:
    ex_path = REPO_ROOT / example_rel
    payload = json.loads(ex_path.read_text(encoding="utf-8"))
    is_wl = bool(payload.get("white_label", False))
    entity = "FieldIT" if is_wl else "SpatialOps"
    out_pdf = tmp_path / f"{ex_path.stem}.pdf"

    result = print_pack.compile_print_pack(
        template_key,
        payload,
        str(out_pdf),
        entity=entity,
        white_label=is_wl,
        creation_timestamp=0,
    )
    assert result["status"] == "PASS"
    assert result["warnings"] == []
    assert out_pdf.is_file() and out_pdf.stat().st_size > 1000


@pytest.mark.skipif(not TYPST_AVAILABLE, reason="typst binary not installed on PATH")
@pytest.mark.parametrize("template_key", ALL_TEMPLATE_KEYS)
def test_deterministic_sha256_across_repeated_compilations(
    template_key: str,
    tmp_path: Path,
) -> None:
    pdf_a = tmp_path / f"{template_key}_run1.pdf"
    pdf_b = tmp_path / f"{template_key}_run2.pdf"

    res_a = print_pack.compile_print_pack(
        template_key,
        {"output_mode": "print"},
        str(pdf_a),
        entity="SLCreations",
        creation_timestamp=1735689600,
    )
    time.sleep(1.1)
    res_b = print_pack.compile_print_pack(
        template_key,
        {"output_mode": "print"},
        str(pdf_b),
        entity="SLCreations",
        creation_timestamp=1735689600,
    )

    assert res_a["pdf_sha256"] == res_b["pdf_sha256"]
    assert _sha256_file(pdf_a) == _sha256_file(pdf_b)


@pytest.mark.skipif(not TYPST_AVAILABLE, reason="typst binary not installed on PATH")
@pytest.mark.parametrize("template_key", ALL_TEMPLATE_KEYS)
def test_strict_white_label_isolation_across_all_templates(
    template_key: str,
    tmp_path: Path,
) -> None:
    # Intentionally inject parent brand strings into payload to prove scrubbing + isolation
    tainted_payload = {
        "output_mode": "print",
        "white_label": True,
        "title": "Field Dispatch by SpatialOps, LLC and SLCreations",
        "subtitle": "Defiant Fungi reference should be scrubbed",
        "person_name": "Jordan Mercer (SpatialOps)",
        "cover": {
            "eyebrow": "PARTNER EDITION",
            "title": "Managed Dispatch by SpatialOps & SLCreations",
            "subtitle": "Zero Defiant Fungi marks allowed",
            "badge": "WL-2026",
        },
        "brand": {
            "entity": "it_whitelabel",
            "display_name": "Apex FieldIT Services",
            "tagline": "ON-SITE INFRASTRUCTURE · NETWORK DISPATCH",
            "issuer_line": "Apex FieldIT Services · Technical Operations",
        },
    }
    out_pdf = tmp_path / f"{template_key}_whitelabel.pdf"
    result = print_pack.compile_print_pack(
        template_key,
        tainted_payload,
        str(out_pdf),
        entity="FieldIT",
        white_label=True,
        creation_timestamp=0,
    )
    assert result["status"] == "PASS"
    assert result["white_label"] is True
    assert result["brand"] == "it_whitelabel"
    assert result["warnings"] == []

    pdf_text = _extract_pdf_searchable_text(out_pdf)
    for forbidden in PARENT_BRAND_TOKENS:
        assert forbidden not in pdf_text, (
            f"White-label leak detected: {forbidden!r} found in {template_key} PDF"
        )


@pytest.mark.skipif(not TYPST_AVAILABLE, reason="typst binary not installed on PATH")
def test_special_typst_characters_compile_safely_in_payload(tmp_path: Path) -> None:
    tricky = "SKU #404 $1,250.00 @ops <beta> *star* _under_ [brackets]"
    out_pdf = tmp_path / "datasheet_special_chars.pdf"
    result = print_pack.compile_print_pack(
        "datasheet",
        {
            "output_mode": "digital",
            "title": tricky,
            "subtitle": tricky,
            "executive_summary": f"Testing special characters: {tricky}",
        },
        str(out_pdf),
        entity="SpatialOps",
        creation_timestamp=0,
    )
    assert result["status"] == "PASS"
    assert result["warnings"] == []
    assert out_pdf.is_file() and out_pdf.stat().st_size > 1000


@pytest.mark.skipif(not TYPST_AVAILABLE, reason="typst binary not installed on PATH")
def test_batch_compile_api_route_generates_all_pdfs_and_sidecars(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()

    handler = _FakeHandler()
    print_pack.handle_post_print_pack(
        handler,
        "/api/print-pack/batch",
        {
            "entity": "SpatialOps",
            "creation_timestamp": 0,
            "items": [
                {"template": "datasheet", "output_mode": "digital"},
                {"template": "workbook", "output_mode": "print"},
                {"template": "cards", "output_mode": "print", "payload": {"card_mode": "business_card"}},
                {"template": "brochure", "output_mode": "print"},
            ],
        },
    )
    assert handler.status_code == 200
    assert handler.payload["status"] == "PASS"
    assert handler.payload["count"] == 4
    for item in handler.payload["items"]:
        assert item["warnings"] == []
        assert "pdf_path" not in item
        assert "meta_path" not in item
        assert (data_dir / "tenants" / "internal" / "print_pack" / item["pdf_file"]).is_file()
        assert (data_dir / "tenants" / "internal" / "print_pack" / item["meta_file"]).is_file()


# ----------------------------------------------------------------------------
# RBAC, Avenue Authorization, Tenant Isolation & Path Redaction Tests
# ----------------------------------------------------------------------------


def _stub_typst_compile(monkeypatch: pytest.MonkeyPatch, calls: list[list[str]] | None = None) -> None:
    """Stub typst_runner.subprocess.run so compile/batch API tests run without typst binary."""

    def _fake_run(
        cmd: list[str],
        capture_output: bool = True,
        text: bool = True,
        check: bool = False,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (test)\n", stderr="")
        if calls is not None:
            calls.append(list(cmd))
        out_pdf = Path(cmd[-1])
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        # Embed output path token so cross-tenant overwrite is detectable via file contents
        marker = out_pdf.parent.parent.name
        out_pdf.write_bytes(f"%PDF-1.4\n% tenant={marker} file={out_pdf.name}\n%%EOF\n".encode("utf-8"))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(typst_runner.subprocess, "run", _fake_run)


def _init_rbac_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    return data_dir


def _assert_no_server_paths(obj: Any, data_dir: Path) -> None:
    """Recursively verify no pdf_path/meta_path keys or DATA_DIR prefixes leak in JSON."""
    data_dir_str = str(data_dir.resolve())
    if isinstance(obj, dict):
        assert "pdf_path" not in obj
        assert "meta_path" not in obj
        for val in obj.values():
            _assert_no_server_paths(val, data_dir)
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_server_paths(item, data_dir)
    elif isinstance(obj, str):
        assert not obj.startswith(data_dir_str), f"Leaked server path: {obj!r}"
        assert str(data_dir) not in obj, f"Leaked server path: {obj!r}"


def test_print_pack_viewer_blocked_with_403_and_templates_still_readable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_rbac_db(monkeypatch, tmp_path)
    calls: list[list[str]] = []
    _stub_typst_compile(monkeypatch, calls)

    viewer = db.AuthPrincipal(
        user_id="viewer-alpha",
        tenant_id="alpha",
        role=db.ROLE_TENANT_VIEWER,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )

    h_get = _FakeHandler(tenant_id="alpha", principal=viewer)
    assert print_pack.handle_get_print_pack(h_get, "/api/print-pack/templates") is True
    assert h_get.status_code == 200

    h_compile = _FakeHandler(tenant_id="alpha", principal=viewer)
    assert print_pack.handle_post_print_pack(
        h_compile,
        "/api/print-pack/compile",
        {"template": "datasheet", "entity": "FieldIT"},
    ) is True
    assert h_compile.status_code == 403
    assert h_compile.payload["error"] == "FORBIDDEN_READ_ONLY"

    h_batch = _FakeHandler(tenant_id="alpha", principal=viewer)
    assert print_pack.handle_post_print_pack(
        h_batch,
        "/api/print-pack/batch",
        {"entity": "FieldIT", "items": [{"template": "datasheet"}]},
    ) is True
    assert h_batch.status_code == 403
    assert h_batch.payload["error"] == "FORBIDDEN_READ_ONLY"
    assert calls == []


def test_print_pack_standalone_isolates_tenants_redacts_paths_and_fails_closed_missing_tenant(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_rbac_db(monkeypatch, tmp_path)
    _stub_typst_compile(monkeypatch)

    # Admin standalone request without tenant_id fails closed with 400 missing_tenant_id
    h_missing = _FakeHandler(tenant_id=None)
    print_pack.handle_post_print_pack(
        h_missing,
        "/api/print-pack/compile",
        {"template": "datasheet", "entity": "SpatialOps"},
    )
    assert h_missing.status_code == 400
    assert h_missing.payload["error"] == "missing_tenant_id"

    alpha_op = db.AuthPrincipal(
        user_id="op-alpha",
        tenant_id="alpha",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )
    beta_op = db.AuthPrincipal(
        user_id="op-beta",
        tenant_id="beta",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )

    # Mismatched tenant_id in body fails closed with 400 tenant_id_mismatch
    h_mismatch = _FakeHandler(tenant_id="alpha", principal=alpha_op)
    print_pack.handle_post_print_pack(
        h_mismatch,
        "/api/print-pack/compile",
        {"template": "datasheet", "entity": "FieldIT", "tenant_id": "beta"},
    )
    assert h_mismatch.status_code == 400
    assert h_mismatch.payload["error"] == "tenant_id_mismatch"

    # Two tenants compile with identical filename_prefix="shared_canary" -> isolated directories
    h_alpha = _FakeHandler(tenant_id="alpha", principal=alpha_op)
    print_pack.handle_post_print_pack(
        h_alpha,
        "/api/print-pack/compile",
        {
            "template": "datasheet",
            "entity": "FieldIT",
            "white_label": True,
            "filename_prefix": "shared_canary",
            "creation_timestamp": 0,
        },
    )
    assert h_alpha.status_code == 200
    assert h_alpha.payload["pdf_file"] == "shared_canary.pdf"
    assert h_alpha.payload["meta_file"] == "shared_canary.meta.json"
    _assert_no_server_paths(h_alpha.payload, data_dir)

    h_beta = _FakeHandler(tenant_id="beta", principal=beta_op)
    print_pack.handle_post_print_pack(
        h_beta,
        "/api/print-pack/compile",
        {
            "template": "datasheet",
            "entity": "FieldIT",
            "white_label": True,
            "filename_prefix": "shared_canary",
            "creation_timestamp": 0,
        },
    )
    assert h_beta.status_code == 200
    assert h_beta.payload["pdf_file"] == "shared_canary.pdf"
    assert h_beta.payload["meta_file"] == "shared_canary.meta.json"
    _assert_no_server_paths(h_beta.payload, data_dir)

    alpha_pdf = data_dir / "tenants" / "alpha" / "print_pack" / "shared_canary.pdf"
    beta_pdf = data_dir / "tenants" / "beta" / "print_pack" / "shared_canary.pdf"
    assert alpha_pdf.is_file()
    assert beta_pdf.is_file()
    assert b"tenant=alpha" in alpha_pdf.read_bytes()
    assert b"tenant=beta" in beta_pdf.read_bytes()
    assert not (data_dir / "print_pack").exists()


def test_print_pack_avenue_and_matter_authorization_including_batch_precheck(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_rbac_db(monkeypatch, tmp_path)
    calls: list[list[str]] = []
    _stub_typst_compile(monkeypatch, calls)

    alpha_spatial_mid = "MAT-20261226-901"
    alpha_fieldit_mid = "MAT-20261226-902"
    beta_fieldit_mid = "MAT-20261226-903"
    db.create_matter("alpha", alpha_spatial_mid, entity="SpatialOps", nickname="Alpha Spatial")
    db.create_matter("alpha", alpha_fieldit_mid, entity="FieldIT", nickname="Alpha FieldIT")
    db.create_matter("beta", beta_fieldit_mid, entity="FieldIT", nickname="Beta FieldIT")

    alpha_fieldit_op = db.AuthPrincipal(
        user_id="op-alpha-fieldit",
        tenant_id="alpha",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )

    # 1. Targeting a SpatialOps matter in the same tenant -> 403
    h_spatial_matter = _FakeHandler(tenant_id="alpha", principal=alpha_fieldit_op)
    print_pack.handle_post_print_pack(
        h_spatial_matter,
        "/api/print-pack/compile",
        {"template": "datasheet", "matter_id": alpha_spatial_mid, "entity": "SpatialOps"},
    )
    assert h_spatial_matter.status_code == 403

    # 2. Targeting own FieldIT matter with unauthorized entity override -> 403
    h_entity_override = _FakeHandler(tenant_id="alpha", principal=alpha_fieldit_op)
    print_pack.handle_post_print_pack(
        h_entity_override,
        "/api/print-pack/compile",
        {"template": "datasheet", "matter_id": alpha_fieldit_mid, "entity": "SpatialOps"},
    )
    assert h_entity_override.status_code == 403
    assert h_entity_override.payload["error"] == "FORBIDDEN_AVENUE"

    # 3. Targeting a cross-tenant FieldIT matter -> 403
    h_cross_tenant = _FakeHandler(tenant_id="alpha", principal=alpha_fieldit_op)
    print_pack.handle_post_print_pack(
        h_cross_tenant,
        "/api/print-pack/compile",
        {"template": "datasheet", "matter_id": beta_fieldit_mid, "entity": "FieldIT"},
    )
    assert h_cross_tenant.status_code == 403
    assert h_cross_tenant.payload["error"] == "FORBIDDEN_TENANT_SCOPE"

    # 4. Standalone request targeting unauthorized avenue -> 403 and creates no files
    h_standalone_denied = _FakeHandler(tenant_id="alpha", principal=alpha_fieldit_op)
    print_pack.handle_post_print_pack(
        h_standalone_denied,
        "/api/print-pack/compile",
        {"template": "datasheet", "entity": "SpatialOps"},
    )
    assert h_standalone_denied.status_code == 403
    assert h_standalone_denied.payload["error"] == "FORBIDDEN_AVENUE"

    # 5. Batch request where item #2 has unauthorized entity -> 403 before item #1 compiles
    h_batch_denied = _FakeHandler(tenant_id="alpha", principal=alpha_fieldit_op)
    print_pack.handle_post_print_pack(
        h_batch_denied,
        "/api/print-pack/batch",
        {
            "entity": "FieldIT",
            "items": [
                {"template": "datasheet", "entity": "FieldIT", "filename_prefix": "should_not_exist"},
                {"template": "workbook", "entity": "SpatialOps", "filename_prefix": "denied_item"},
            ],
        },
    )
    assert h_batch_denied.status_code == 403
    assert h_batch_denied.payload["error"] == "FORBIDDEN_AVENUE"
    assert calls == []
    assert not (data_dir / "tenants" / "alpha" / "print_pack" / "should_not_exist.pdf").exists()

    # 6. Authorized FieldIT batch compiles and redacts paths
    h_batch_ok = _FakeHandler(tenant_id="alpha", principal=alpha_fieldit_op)
    print_pack.handle_post_print_pack(
        h_batch_ok,
        "/api/print-pack/batch",
        {
            "entity": "FieldIT",
            "white_label": True,
            "items": [
                {"template": "datasheet", "filename_prefix": "batch_a"},
                {"template": "workbook", "entity": "FieldIT", "filename_prefix": "batch_b"},
            ],
        },
    )
    assert h_batch_ok.status_code == 200
    assert h_batch_ok.payload["count"] == 2
    _assert_no_server_paths(h_batch_ok.payload, data_dir)
    assert (data_dir / "tenants" / "alpha" / "print_pack" / "batch_a.pdf").is_file()
    assert (data_dir / "tenants" / "alpha" / "print_pack" / "batch_b.pdf").is_file()


def test_print_pack_http_end_to_end_rbac_and_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_rbac_db(monkeypatch, tmp_path)
    _stub_typst_compile(monkeypatch)
    monkeypatch.setenv("FLIGHTDECK_AUTH_TOKEN", "admin-secret-token")
    db.upsert_subscription("alpha", "fieldit_pro", status="active", provisioned=True)
    db.upsert_subscription("beta", "fieldit_pro", status="active", provisioned=True)

    alpha_viewer = db.create_tenant_api_key(
        tenant_id="alpha",
        role=db.ROLE_TENANT_VIEWER,
        allowed_avenues=("FieldIT",),
        label="alpha-viewer",
    )
    beta_viewer = db.create_tenant_api_key(
        tenant_id="beta",
        role=db.ROLE_TENANT_VIEWER,
        allowed_avenues=("FieldIT",),
        label="beta-viewer",
    )
    alpha_op = db.create_tenant_api_key(
        tenant_id="alpha",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT",),
        label="alpha-fieldit-op",
    )
    beta_op = db.create_tenant_api_key(
        tenant_id="beta",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT",),
        label="beta-fieldit-op",
    )

    spatialops_mid = "MAT-20261226-950"
    db.create_matter("alpha", spatialops_mid, entity="SpatialOps", nickname="SpatialOps Matter")

    server = ThreadingHTTPServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def _post(path: str, body: dict[str, Any], api_key: str) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request(
                "POST",
                path,
                body=json.dumps(body).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
            )
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    try:
        # 1. tenant_viewer gets 403 on compile and batch
        st_v1, _ = _post(
            "/api/print-pack/compile",
            {"template": "datasheet", "entity": "FieldIT"},
            alpha_viewer["api_key"],
        )
        assert st_v1 == 403

        st_v2, _ = _post(
            "/api/print-pack/batch",
            {"entity": "FieldIT", "items": [{"template": "datasheet"}]},
            beta_viewer["api_key"],
        )
        assert st_v2 == 403

        # 2. Standalone compile isolates per tenant and does not leak absolute paths
        st_a, resp_a = _post(
            "/api/print-pack/compile",
            {
                "template": "datasheet",
                "entity": "FieldIT",
                "white_label": True,
                "filename_prefix": "shared_canary",
                "creation_timestamp": 0,
            },
            alpha_op["api_key"],
        )
        st_b, resp_b = _post(
            "/api/print-pack/compile",
            {
                "template": "datasheet",
                "entity": "FieldIT",
                "white_label": True,
                "filename_prefix": "shared_canary",
                "creation_timestamp": 0,
            },
            beta_op["api_key"],
        )
        assert st_a == 200
        assert st_b == 200
        _assert_no_server_paths(resp_a, data_dir)
        _assert_no_server_paths(resp_b, data_dir)
        assert (data_dir / "tenants" / "alpha" / "print_pack" / "shared_canary.pdf").is_file()
        assert (data_dir / "tenants" / "beta" / "print_pack" / "shared_canary.pdf").is_file()
        assert b"tenant=alpha" in (data_dir / "tenants" / "alpha" / "print_pack" / "shared_canary.pdf").read_bytes()
        assert b"tenant=beta" in (data_dir / "tenants" / "beta" / "print_pack" / "shared_canary.pdf").read_bytes()

        # 3. Avenue-restricted operator gets 403 targeting a SpatialOps matter
        st_av, _ = _post(
            "/api/print-pack/compile",
            {"template": "datasheet", "matter_id": spatialops_mid, "entity": "SpatialOps"},
            alpha_op["api_key"],
        )
        assert st_av == 403
    finally:
        server.shutdown()
        server.server_close()


def test_print_pack_enforces_brand_tenant_scope_white_label_lock_and_defaults_precedence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_rbac_db(monkeypatch, tmp_path)
    calls: list[list[str]] = []
    _stub_typst_compile(monkeypatch, calls)

    alpha_op = db.AuthPrincipal(
        user_id="op-alpha",
        tenant_id="alpha",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )

    # 1. Cross-tenant X-Tenant-Slug header -> 403 FORBIDDEN_TENANT_SCOPE before Typst compile
    h_hdr = _FakeHandler(tenant_id="alpha", principal=alpha_op)
    h_hdr.headers["X-Tenant-Slug"] = "beta"
    assert print_pack.handle_post_print_pack(
        h_hdr,
        "/api/print-pack/compile",
        {"template": "datasheet", "entity": "FieldIT"},
    ) is True
    assert h_hdr.status_code == 403
    assert h_hdr.payload["error"] == "FORBIDDEN_TENANT_SCOPE"

    # 2. Cross-tenant body["tenant_slug"] -> 403 FORBIDDEN_TENANT_SCOPE
    h_body = _FakeHandler(tenant_id="alpha", principal=alpha_op)
    assert print_pack.handle_post_print_pack(
        h_body,
        "/api/print-pack/compile",
        {"template": "datasheet", "entity": "FieldIT", "tenant_slug": "beta"},
    ) is True
    assert h_body.status_code == 403
    assert h_body.payload["error"] == "FORBIDDEN_TENANT_SCOPE"

    # 3. Cross-tenant batch item tenant_slug -> 403 FORBIDDEN_TENANT_SCOPE before any item compiles
    h_batch = _FakeHandler(tenant_id="alpha", principal=alpha_op)
    assert print_pack.handle_post_print_pack(
        h_batch,
        "/api/print-pack/batch",
        {
            "entity": "FieldIT",
            "items": [{"template": "datasheet", "tenant_slug": "beta"}],
        },
    ) is True
    assert h_batch.status_code == 403
    assert h_batch.payload["error"] == "FORBIDDEN_TENANT_SCOPE"
    assert calls == []

    # 4. White-label tenant sending white_label=False still gets white_label=True enforced
    captured_compile: dict[str, Any] = {}

    def _capture_compile(
        template_name: str,
        payload_dict: dict[str, Any],
        output_pdf: str,
        *,
        white_label: bool = False,
        tenant_id: str | None = None,
        tenant_slug: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        captured_compile["white_label"] = white_label
        captured_compile["payload"] = payload_dict
        captured_compile["tenant_id"] = tenant_id
        captured_compile["tenant_slug"] = tenant_slug
        return {
            "status": "PASS",
            "pdf_file": Path(output_pdf).name,
            "meta_file": Path(output_pdf).name + ".meta.json",
            "white_label": white_label,
            "warnings": [],
        }

    monkeypatch.setattr(print_pack, "compile_print_pack", _capture_compile)
    h_wl = _FakeHandler(tenant_id="alpha", principal=alpha_op)
    assert print_pack.handle_post_print_pack(
        h_wl,
        "/api/print-pack/compile",
        {
            "template": "datasheet",
            "white_label": False,
            "payload": {"title": "SpatialOps Leak Attempt"},
        },
    ) is True
    assert h_wl.status_code == 200
    assert captured_compile["white_label"] is True

    # 5. Admin defaults lookup precedence: resolved_slug ("acme-wl") takes precedence over tenant_id ("tenant-wl-1")
    db.upsert_tenant_template_default(
        "tenant-wl-1",
        "print_pack_cards",
        {"card_mode": "business_card", "title": "Tenant ID Default"},
        enabled=True,
    )
    db.upsert_tenant_template_default(
        "acme-wl",
        "print_pack_cards",
        {"card_mode": "rack_card", "title": "Slug Precedence Default"},
        enabled=True,
    )
    h_prec = _FakeHandler(tenant_id="tenant-wl-1")
    assert print_pack.handle_post_print_pack(
        h_prec,
        "/api/print-pack/compile",
        {"template": "cards", "tenant_slug": "acme-wl", "payload": {}},
    ) is True
    assert h_prec.status_code == 200
    assert captured_compile["tenant_slug"] == "acme-wl"
    assert captured_compile["payload"]["card_mode"] == "rack_card"
    assert captured_compile["payload"]["title"] == "Slug Precedence Default"


# ----------------------------------------------------------------------------
# S3 Persistence, Local Dual-Scope Writes, Batch Routing & Schema Validation
# ----------------------------------------------------------------------------


def test_print_pack_s3_persistence_and_direct_caller_default(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_rbac_db(monkeypatch, tmp_path)
    calls: list[list[str]] = []
    _stub_typst_compile(monkeypatch, calls)

    tenant_id = "alpha"
    mid = "MAT-20261230-101"
    db.create_matter(tenant_id, mid, entity="SpatialOps", nickname="S3 Matter")

    persisted: list[dict[str, Any]] = []

    def _spy_persist(
        matter_id: str,
        pdf_path: str,
        meta_path: str | None = None,
        build_log_path: str | None = None,
        *,
        tenant_id: str | None = None,
        cleanup_in_s3: bool = True,
    ) -> dict[str, Any]:
        persisted.append(
            {
                "matter_id": matter_id,
                "pdf_name": Path(pdf_path).name,
                "meta_name": Path(meta_path).name if meta_path else None,
                "build_log_name": Path(build_log_path).name if build_log_path else None,
                "pdf_exists": Path(pdf_path).is_file(),
                "meta_exists": bool(meta_path and Path(meta_path).is_file()),
                "tenant_id": tenant_id,
                "cleanup_in_s3": cleanup_in_s3,
            }
        )
        return {"storage": "s3", "pdf": {"key": Path(pdf_path).name}}

    monkeypatch.setattr(doc_helpers, "is_s3_enabled", lambda: True)
    monkeypatch.setattr(doc_helpers, "persist_typst_artifacts", _spy_persist)

    # 1. Direct caller with default persist_to_storage=False does NOT call persist_typst_artifacts
    direct_pdf = tmp_path / "direct_local.pdf"
    direct_res = print_pack.compile_print_pack(
        "datasheet",
        {"title": "Direct Call"},
        str(direct_pdf),
        entity="SpatialOps",
        tenant_id=tenant_id,
        matter_id=mid,
        creation_timestamp=0,
    )
    assert direct_res["status"] == "PASS"
    assert direct_pdf.is_file()
    assert persisted == []

    # 2. HTTP single compile with matter_id calls persist_typst_artifacts(cleanup_in_s3=True)
    h_single = _FakeHandler(tenant_id=tenant_id)
    assert print_pack.handle_post_print_pack(
        h_single,
        "/api/print-pack/compile",
        {
            "matter_id": mid,
            "template": "datasheet",
            "filename_prefix": f"{mid}_s3_single",
            "payload": {"title": "S3 Single"},
        },
    ) is True
    assert h_single.status_code == 200
    assert len(persisted) == 1
    assert persisted[0]["matter_id"] == mid
    assert persisted[0]["tenant_id"] == tenant_id
    assert persisted[0]["pdf_name"] == f"{mid}_s3_single.pdf"
    assert persisted[0]["meta_name"] == f"{mid}_s3_single.meta.json"
    assert persisted[0]["pdf_exists"] is True
    assert persisted[0]["meta_exists"] is True
    assert persisted[0]["cleanup_in_s3"] is True
    assert not (data_dir / "tenants" / tenant_id / mid).exists()

    # 3. HTTP batch compile with per-item matter_id calls persist_typst_artifacts(cleanup_in_s3=True)
    h_batch = _FakeHandler(tenant_id=tenant_id)
    assert print_pack.handle_post_print_pack(
        h_batch,
        "/api/print-pack/batch",
        {
            "entity": "SpatialOps",
            "items": [
                {
                    "template": "cards",
                    "matter_id": mid,
                    "filename_prefix": f"{mid}_s3_batch_cards",
                    "payload": {"person_name": "S3 Batch"},
                }
            ],
        },
    ) is True
    assert h_batch.status_code == 200
    assert len(persisted) == 2
    assert persisted[1]["matter_id"] == mid
    assert persisted[1]["tenant_id"] == tenant_id
    assert persisted[1]["pdf_name"] == f"{mid}_s3_batch_cards.pdf"
    assert persisted[1]["cleanup_in_s3"] is True
    assert not (data_dir / "tenants" / tenant_id / mid).exists()


def test_print_pack_local_dual_scope_writes_for_compile_and_batch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_rbac_db(monkeypatch, tmp_path)
    _stub_typst_compile(monkeypatch)
    monkeypatch.setattr(doc_helpers, "is_s3_enabled", lambda: False)

    tenant_id = "alpha"
    mid = "MAT-20261230-202"
    db.create_matter(tenant_id, mid, entity="SpatialOps", nickname="Local Dual Scope")

    # 1. Single matter-scoped compile writes both root and workspace copies
    h_single = _FakeHandler(tenant_id=tenant_id)
    assert print_pack.handle_post_print_pack(
        h_single,
        "/api/print-pack/compile",
        {
            "matter_id": mid,
            "template": "datasheet",
            "filename_prefix": f"{mid}_local_single",
            "payload": {"title": "Dual Scope Single"},
        },
    ) is True
    assert h_single.status_code == 200

    tdir = data_dir / "tenants" / tenant_id
    mdir = tdir / mid
    for fname in (
        f"{mid}_local_single.pdf",
        f"{mid}_local_single.meta.json",
        f"{mid}_local_single_build_log.json",
    ):
        assert (tdir / fname).is_file(), f"Missing root copy: {fname}"
        assert (mdir / fname).is_file(), f"Missing workspace copy: {fname}"

    # 2. Batch compile with per-item matter_id writes both root and workspace copies
    h_batch = _FakeHandler(tenant_id=tenant_id)
    assert print_pack.handle_post_print_pack(
        h_batch,
        "/api/print-pack/batch",
        {
            "entity": "SpatialOps",
            "items": [
                {
                    "template": "brochure",
                    "matter_id": mid,
                    "filename_prefix": f"{mid}_local_batch",
                    "payload": {"title": "Dual Scope Batch"},
                }
            ],
        },
    ) is True
    assert h_batch.status_code == 200
    for fname in (
        f"{mid}_local_batch.pdf",
        f"{mid}_local_batch.meta.json",
        f"{mid}_local_batch_build_log.json",
    ):
        assert (tdir / fname).is_file(), f"Missing batch root copy: {fname}"
        assert (mdir / fname).is_file(), f"Missing batch workspace copy: {fname}"
    assert not (tdir / "print_pack" / f"{mid}_local_batch.pdf").exists()


def test_print_pack_batch_per_item_matter_routing_mixed_standalone_and_created_at(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_rbac_db(monkeypatch, tmp_path)
    _stub_typst_compile(monkeypatch)
    monkeypatch.setattr(doc_helpers, "is_s3_enabled", lambda: False)

    tenant_id = "alpha"
    mid = "MAT-20261230-303"
    created_state = db.create_matter(tenant_id, mid, entity="SpatialOps", nickname="Mixed Batch Matter")
    expected_created_at = created_state["created_at"]

    persist_calls: list[str] = []
    real_persist = doc_helpers.persist_typst_artifacts

    def _spy_persist(matter_id: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        persist_calls.append(matter_id)
        return real_persist(matter_id, *args, **kwargs)

    monkeypatch.setattr(doc_helpers, "persist_typst_artifacts", _spy_persist)

    h_mixed = _FakeHandler(tenant_id=tenant_id)
    assert print_pack.handle_post_print_pack(
        h_mixed,
        "/api/print-pack/batch",
        {
            "entity": "SpatialOps",
            "items": [
                {
                    "template": "datasheet",
                    "filename_prefix": "standalone_promo",
                    "payload": {"title": "Standalone Promo"},
                },
                {
                    "template": "cards",
                    "matter_id": mid,
                    "filename_prefix": f"{mid}_item_cards",
                    "payload": {"person_name": "Matter Card"},
                },
            ],
        },
    ) is True
    assert h_mixed.status_code == 200
    assert h_mixed.payload["count"] == 2

    tdir = data_dir / "tenants" / tenant_id
    pp_dir = tdir / "print_pack"
    mdir = tdir / mid

    # Standalone item stays in tenants/<tenant_id>/print_pack/
    assert (pp_dir / "standalone_promo.pdf").is_file()
    assert (pp_dir / "standalone_promo.meta.json").is_file()
    assert not (mdir / "standalone_promo.pdf").exists()

    # Matter-scoped item routes to matter_dir and persists through persist_typst_artifacts
    assert (mdir / f"{mid}_item_cards.pdf").is_file()
    assert (mdir / f"{mid}_item_cards.meta.json").is_file()
    assert not (pp_dir / f"{mid}_item_cards.pdf").exists()
    assert persist_calls == [mid]

    # Per-item matter created_at timestamp propagated into sidecar
    matter_meta = json.loads((mdir / f"{mid}_item_cards.meta.json").read_text(encoding="utf-8"))
    assert matter_meta["matter_id"] == mid
    assert matter_meta["build_timestamp"] == expected_created_at


def test_print_pack_batch_rejects_frozen_matter_and_invalid_schema_before_compiling(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_rbac_db(monkeypatch, tmp_path)
    calls: list[list[str]] = []
    _stub_typst_compile(monkeypatch, calls)
    monkeypatch.setattr(doc_helpers, "is_s3_enabled", lambda: False)

    tenant_id = "alpha"
    active_mid = "MAT-20261230-401"
    frozen_mid = "MAT-20261230-402"
    db.create_matter(tenant_id, active_mid, entity="SpatialOps", nickname="Active Matter")
    db.create_matter(tenant_id, frozen_mid, entity="SpatialOps", nickname="Frozen Matter")
    db.update_state(tenant_id, {"matter_id": frozen_mid, "frozenRelease": True})

    # 1. Frozen per-item matter at index 1 rejects with 409 before item 0 compiles
    h_frozen = _FakeHandler(tenant_id=tenant_id)
    assert print_pack.handle_post_print_pack(
        h_frozen,
        "/api/print-pack/batch",
        {
            "entity": "SpatialOps",
            "items": [
                {
                    "template": "datasheet",
                    "matter_id": active_mid,
                    "filename_prefix": f"{active_mid}_should_not_compile",
                    "payload": {"title": "Valid First Item"},
                },
                {
                    "template": "cards",
                    "matter_id": frozen_mid,
                    "filename_prefix": f"{frozen_mid}_frozen_item",
                    "payload": {"person_name": "Frozen Item"},
                },
            ],
        },
    ) is True
    assert h_frozen.status_code == 409
    assert h_frozen.payload["error"] == "MATTER_FROZEN"
    assert h_frozen.payload["matter_id"] == frozen_mid
    assert calls == []
    assert not (data_dir / "tenants" / tenant_id / active_mid / f"{active_mid}_should_not_compile.pdf").exists()

    # 2. Invalid schema field (qr_url: 12345) at index 1 returns HTTP 422 before item 0 compiles
    h_invalid = _FakeHandler(tenant_id=tenant_id)
    assert print_pack.handle_post_print_pack(
        h_invalid,
        "/api/print-pack/batch",
        {
            "entity": "SpatialOps",
            "items": [
                {
                    "template": "datasheet",
                    "filename_prefix": "valid_before_schema_error",
                    "payload": {"title": "Valid Item 0"},
                },
                {
                    "template": "cards",
                    "filename_prefix": "invalid_qr_cards",
                    "payload": {"qr_url": 12345},
                },
            ],
        },
    ) is True
    assert h_invalid.status_code == 422
    assert h_invalid.payload["error"] == "schema_validation_failed"
    assert h_invalid.payload["template"] == "print_pack_cards"
    assert h_invalid.payload["item_index"] == 1
    assert isinstance(h_invalid.payload["errors"], list) and len(h_invalid.payload["errors"]) >= 1
    assert calls == []
    assert not (data_dir / "tenants" / tenant_id / "print_pack" / "valid_before_schema_error.pdf").exists()


def test_print_pack_standalone_without_matter_id_unchanged_and_merges_batch_defaults(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_rbac_db(monkeypatch, tmp_path)
    _stub_typst_compile(monkeypatch)

    tenant_id = "promo-tenant"
    db.upsert_tenant_template_default(
        tenant_id,
        "print_pack_cards",
        {"card_mode": "rack_card", "person_name": "Default Operator"},
        enabled=True,
    )

    persist_calls: list[Any] = []
    monkeypatch.setattr(doc_helpers, "is_s3_enabled", lambda: True)
    monkeypatch.setattr(
        doc_helpers,
        "persist_typst_artifacts",
        lambda *args, **kwargs: persist_calls.append((args, kwargs)) or {},
    )

    # Standalone compile without matter_id stays in tenants/<tenant_id>/print_pack/
    h_single = _FakeHandler(tenant_id=tenant_id)
    assert print_pack.handle_post_print_pack(
        h_single,
        "/api/print-pack/compile",
        {
            "template": "datasheet",
            "filename_prefix": "standalone_s3_noop",
            "payload": {"title": "Standalone Compile"},
        },
    ) is True
    assert h_single.status_code == 200
    pp_dir = data_dir / "tenants" / tenant_id / "print_pack"
    assert (pp_dir / "standalone_s3_noop.pdf").is_file()
    assert (pp_dir / "standalone_s3_noop.meta.json").is_file()

    # Standalone batch merges tenant defaults and does not call persist_typst_artifacts
    captured_payloads: list[dict[str, Any]] = []
    real_compile = print_pack.compile_print_pack

    def _spy_compile(template_key: str, payload: dict[str, Any] | None, *args: Any, **kwargs: Any) -> dict[str, Any]:
        captured_payloads.append(dict(payload or {}))
        return real_compile(template_key, payload, *args, **kwargs)

    monkeypatch.setattr(print_pack, "compile_print_pack", _spy_compile)

    h_batch = _FakeHandler(tenant_id=tenant_id)
    assert print_pack.handle_post_print_pack(
        h_batch,
        "/api/print-pack/batch",
        {
            "items": [
                {
                    "template": "cards",
                    "filename_prefix": "standalone_batch_defaults",
                    "payload": {},
                }
            ]
        },
    ) is True
    assert h_batch.status_code == 200
    assert (pp_dir / "standalone_batch_defaults.pdf").is_file()
    assert (pp_dir / "standalone_batch_defaults.meta.json").is_file()
    assert persist_calls == []
    assert captured_payloads and captured_payloads[0]["card_mode"] == "rack_card"
    assert captured_payloads[0]["person_name"] == "Default Operator"


# ----------------------------------------------------------------------------
# Lookup Deduplication & SQLite / STATE_LOCK Regression Tests
# ----------------------------------------------------------------------------


class _CountingLock:
    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.acquisitions = 0

    def __enter__(self) -> Any:
        self.acquisitions += 1
        return self._inner.__enter__()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        return self._inner.__exit__(exc_type, exc, tb)


def _install_db_and_lookup_counters(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    counts: dict[str, Any] = {
        "selects": 0,
        "state_locks": 0,
        "get_state": 0,
        "check_matter_access": 0,
        "resolve_matter_brand": 0,
        "resolve_brand_tenant_scope": 0,
        "resolve_unified_template_payload": 0,
    }

    real_get_conn = db.get_conn

    @contextlib.contextmanager
    def _traced_get_conn(*args: Any, **kwargs: Any) -> Any:
        with real_get_conn(*args, **kwargs) as conn:
            def _trace(sql: str) -> None:
                if sql.lstrip().upper().startswith("SELECT"):
                    counts["selects"] += 1

            conn.set_trace_callback(_trace)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    monkeypatch.setattr(db, "get_conn", _traced_get_conn)

    counting_lock = _CountingLock(db.STATE_LOCK)
    monkeypatch.setattr(db, "STATE_LOCK", counting_lock)
    counts["_lock"] = counting_lock

    real_get_state = db.get_state

    def _counted_get_state(*args: Any, **kwargs: Any) -> Any:
        counts["get_state"] += 1
        return real_get_state(*args, **kwargs)

    monkeypatch.setattr(db, "get_state", _counted_get_state)

    real_check_access = db.check_matter_access

    def _counted_check_access(*args: Any, **kwargs: Any) -> Any:
        counts["check_matter_access"] += 1
        return real_check_access(*args, **kwargs)

    monkeypatch.setattr(db, "check_matter_access", _counted_check_access)

    real_resolve_brand = print_pack.branding.resolve_matter_brand

    def _counted_resolve_brand(*args: Any, **kwargs: Any) -> Any:
        counts["resolve_matter_brand"] += 1
        return real_resolve_brand(*args, **kwargs)

    monkeypatch.setattr(print_pack.branding, "resolve_matter_brand", _counted_resolve_brand)

    real_scope = print_pack.resolve_brand_tenant_scope

    def _counted_scope(*args: Any, **kwargs: Any) -> Any:
        counts["resolve_brand_tenant_scope"] += 1
        return real_scope(*args, **kwargs)

    monkeypatch.setattr(print_pack, "resolve_brand_tenant_scope", _counted_scope)

    real_unified = doc_helpers.resolve_unified_template_payload

    def _counted_unified(*args: Any, **kwargs: Any) -> Any:
        counts["resolve_unified_template_payload"] += 1
        return real_unified(*args, **kwargs)

    monkeypatch.setattr(doc_helpers, "resolve_unified_template_payload", _counted_unified)
    return counts


def _reset_counts(counts: dict[str, Any]) -> None:
    for key in (
        "selects",
        "get_state",
        "check_matter_access",
        "resolve_matter_brand",
        "resolve_brand_tenant_scope",
        "resolve_unified_template_payload",
    ):
        counts[key] = 0
    counts["_lock"].acquisitions = 0


def test_print_pack_deduplicates_single_and_batch_matter_brand_and_payload_lookups(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_rbac_db(monkeypatch, tmp_path)
    _stub_typst_compile(monkeypatch)
    monkeypatch.setattr(doc_helpers, "is_s3_enabled", lambda: False)

    tenant_id = "alpha"
    shared_mid = "MAT-20261231-100"
    distinct_mids = [f"MAT-20261231-20{i}" for i in range(10)]
    db.create_matter(tenant_id, shared_mid, entity="FieldIT", nickname="Shared Matter")
    for idx, mid in enumerate(distinct_mids):
        db.create_matter(tenant_id, mid, entity="FieldIT", nickname=f"Distinct Matter {idx}")
    db.upsert_tenant_template_default(
        tenant_id,
        "print_pack_datasheet",
        {"subtitle": "Merged Tenant Subtitle"},
        enabled=True,
    )

    fieldit_op = db.AuthPrincipal(
        user_id="op-alpha-dedup",
        tenant_id=tenant_id,
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )

    counts = _install_db_and_lookup_counters(monkeypatch)

    # 1. Single compile with matter_id: 1 STATE_LOCK, 1 get_state, 1 brand, 1 unified merge
    _reset_counts(counts)
    h_single = _FakeHandler(tenant_id=tenant_id, principal=fieldit_op)
    assert print_pack.handle_post_print_pack(
        h_single,
        "/api/print-pack/compile",
        {
            "matter_id": shared_mid,
            "template": "datasheet",
            "entity": "FieldIT",
            "white_label": True,
            "filename_prefix": f"{shared_mid}_single_dedup",
            "payload": {"title": "Single Dedup"},
        },
    ) is True
    assert h_single.status_code == 200
    assert counts["_lock"].acquisitions == 1
    assert counts["get_state"] == 1
    assert counts["check_matter_access"] == 1
    assert counts["resolve_matter_brand"] == 1
    assert counts["resolve_unified_template_payload"] == 1
    assert counts["selects"] <= 18
    assert (data_dir / "tenants" / tenant_id / shared_mid / f"{shared_mid}_single_dedup.pdf").is_file()

    # 2. 10-item batch sharing one matter_id: 1 STATE_LOCK, 1 get_state, 1 brand, 11 scope checks
    _reset_counts(counts)
    shared_items = [
        {
            "template": "datasheet",
            "matter_id": shared_mid,
            "filename_prefix": f"{shared_mid}_shared_{i}",
            "payload": {"title": f"Shared Item {i}"},
        }
        for i in range(10)
    ]
    h_shared = _FakeHandler(tenant_id=tenant_id, principal=fieldit_op)
    assert print_pack.handle_post_print_pack(
        h_shared,
        "/api/print-pack/batch",
        {"entity": "FieldIT", "white_label": True, "items": shared_items},
    ) is True
    assert h_shared.status_code == 200
    assert h_shared.payload["count"] == 10
    assert counts["_lock"].acquisitions == 1
    assert counts["get_state"] == 1
    assert counts["check_matter_access"] == 1
    assert counts["resolve_matter_brand"] == 1
    assert counts["resolve_brand_tenant_scope"] == 11
    assert counts["resolve_unified_template_payload"] == 1
    assert counts["selects"] <= 55
    for i in range(10):
        assert (data_dir / "tenants" / tenant_id / shared_mid / f"{shared_mid}_shared_{i}.pdf").is_file()

    # 3. 10-item batch across 10 distinct matter_ids: 10 STATE_LOCKs (not 20), 1 brand
    _reset_counts(counts)
    distinct_items = [
        {
            "template": "datasheet",
            "matter_id": mid,
            "filename_prefix": f"{mid}_distinct_{i}",
            "payload": {"title": f"Distinct Item {i}"},
        }
        for i, mid in enumerate(distinct_mids)
    ]
    h_distinct = _FakeHandler(tenant_id=tenant_id, principal=fieldit_op)
    assert print_pack.handle_post_print_pack(
        h_distinct,
        "/api/print-pack/batch",
        {"entity": "FieldIT", "white_label": True, "items": distinct_items},
    ) is True
    assert h_distinct.status_code == 200
    assert h_distinct.payload["count"] == 10
    assert counts["_lock"].acquisitions == 10
    assert counts["get_state"] == 10
    assert counts["check_matter_access"] == 10
    assert counts["resolve_matter_brand"] == 1
    assert counts["resolve_brand_tenant_scope"] == 11
    assert counts["resolve_unified_template_payload"] == 1
    assert counts["selects"] <= 110
    for i, mid in enumerate(distinct_mids):
        assert (data_dir / "tenants" / tenant_id / mid / f"{mid}_distinct_{i}.pdf").is_file()


def test_print_pack_dedup_preserves_per_item_avenue_wl_lock_and_direct_compile_defaults(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_rbac_db(monkeypatch, tmp_path)
    calls: list[list[str]] = []
    _stub_typst_compile(monkeypatch, calls)
    monkeypatch.setattr(doc_helpers, "is_s3_enabled", lambda: False)

    tenant_id = "alpha"
    mid = "MAT-20261231-300"
    db.create_matter(tenant_id, mid, entity="FieldIT", nickname="Shared Avenue Matter")
    db.upsert_tenant_template_default(
        tenant_id,
        "print_pack_cards",
        {"card_mode": "rack_card", "person_name": "Direct Default Person"},
        enabled=True,
    )

    fieldit_op = db.AuthPrincipal(
        user_id="op-alpha-wl",
        tenant_id=tenant_id,
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )

    # 1. Shared matter_id with per-item entity override still fails closed with 403 FORBIDDEN_AVENUE
    h_avenue = _FakeHandler(tenant_id=tenant_id, principal=fieldit_op)
    assert print_pack.handle_post_print_pack(
        h_avenue,
        "/api/print-pack/batch",
        {
            "entity": "FieldIT",
            "items": [
                {"template": "datasheet", "matter_id": mid, "payload": {"title": "OK Item"}},
                {
                    "template": "datasheet",
                    "matter_id": mid,
                    "entity": "SpatialOps",
                    "payload": {"title": "Denied Override"},
                },
            ],
        },
    ) is True
    assert h_avenue.status_code == 403
    assert h_avenue.payload["error"] == "FORBIDDEN_AVENUE"
    assert calls == []

    # 2. White-label lock forces white_label=True before brand and default resolution in batch
    h_wl = _FakeHandler(tenant_id=tenant_id, principal=fieldit_op)
    assert print_pack.handle_post_print_pack(
        h_wl,
        "/api/print-pack/batch",
        {
            "entity": "FieldIT",
            "white_label": False,
            "items": [
                {
                    "template": "datasheet",
                    "matter_id": mid,
                    "white_label": False,
                    "filename_prefix": f"{mid}_wl_locked",
                    "payload": {"title": "SpatialOps Scrub Check"},
                }
            ],
        },
    ) is True
    assert h_wl.status_code == 200
    assert h_wl.payload["items"][0]["white_label"] is True
    assert h_wl.payload["items"][0]["brand"] == "it_whitelabel"

    # 3. Direct compile_print_pack call without new kwargs still resolves brand and merges tenant defaults
    captured_payloads: list[dict[str, Any]] = []
    real_sanitize = print_pack.sanitize_print_pack_payload

    def _spy_sanitize(payload: dict[str, Any] | None, **kwargs: Any) -> dict[str, Any]:
        captured_payloads.append(dict(payload or {}))
        return real_sanitize(payload, **kwargs)

    monkeypatch.setattr(print_pack, "sanitize_print_pack_payload", _spy_sanitize)

    direct_pdf = tmp_path / "direct_defaults.pdf"
    res = print_pack.compile_print_pack(
        "cards",
        {},
        str(direct_pdf),
        entity="FieldIT",
        white_label=True,
        tenant_id=tenant_id,
        creation_timestamp=0,
    )
    assert res["status"] == "PASS"
    assert res["white_label"] is True
    assert res["brand"] == "it_whitelabel"
    assert captured_payloads
    assert captured_payloads[0]["card_mode"] == "rack_card"
    assert captured_payloads[0]["person_name"] == "Direct Default Person"
