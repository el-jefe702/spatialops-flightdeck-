"""Tests for the Commercial Print Pack Typst 0.15.1 templates and backend wiring."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
import zlib
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
for _p in (BACKEND_DIR,):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import db  # noqa: E402
import doc_helpers  # noqa: E402
import print_pack  # noqa: E402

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
    def __init__(self) -> None:
        self.status_code: int | None = None
        self.payload: Dict[str, Any] = {}

    def _send_json(self, code: int, payload: Dict[str, Any], send_body: bool = True) -> None:
        self.status_code = code
        self.payload = payload


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _extract_pdf_searchable_text(pdf_path: Path) -> str:
    """Decompress FlateDecode PDF streams + raw PDF bytes to inspect for leaked brand text."""
    raw = pdf_path.read_bytes()
    chunks: List[bytes] = [raw]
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
        assert Path(item["pdf_path"]).is_file()
        assert Path(item["meta_path"]).is_file()
