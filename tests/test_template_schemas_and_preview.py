"""Tests for canonical template registry, Draft-07 JSON Schemas, tenant defaults + RLS,
tenant_id/tenant_slug propagation, and deterministic Typst 0.15.1 preview endpoint.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import branding  # noqa: E402
import db  # noqa: E402
import doc_helpers  # noqa: E402
import print_pack  # noqa: E402
import routes_stage02c_04  # noqa: E402
import template_schemas  # noqa: E402
import typst_runner  # noqa: E402

TYPST_AVAILABLE = shutil.which("typst") is not None

EXPECTED_11_TEMPLATES = {
    "discovery_brief",
    "field_runsheet",
    "handoff_signoff",
    "letterhead",
    "print_pack_brochure",
    "print_pack_cards",
    "print_pack_datasheet",
    "print_pack_workbook",
    "qa_audit_certificate",
    "quote_sow",
    "whitelabel_brand_kit",
}

EXAMPLE_FILE_TO_TEMPLATE = {
    "discovery_brief.sample.json": "discovery_brief",
    "field_runsheet.json": "field_runsheet",
    "handoff_signoff.sample.json": "handoff_signoff",
    "letterhead_sample.json": "letterhead",
    "print_pack_brochure_digital.json": "print_pack_brochure",
    "print_pack_brochure_print.json": "print_pack_brochure",
    "print_pack_cards_business_print.json": "print_pack_cards",
    "print_pack_cards_rack_digital.json": "print_pack_cards",
    "print_pack_datasheet_digital.json": "print_pack_datasheet",
    "print_pack_datasheet_print.json": "print_pack_datasheet",
    "print_pack_whitelabel_fieldit.json": "print_pack_datasheet",
    "print_pack_workbook_digital.json": "print_pack_workbook",
    "print_pack_workbook_print.json": "print_pack_workbook",
    "qa_audit_certificate.json": "qa_audit_certificate",
    "quote_sow.sample.json": "quote_sow",
    "whitelabel_brand_kit.json": "whitelabel_brand_kit",
}


class _FakeHandler:
    """Minimal HTTP handler stub for route dispatch tests."""

    def __init__(
        self,
        headers: dict[str, str] | None = None,
        client_ip: str = "127.0.0.1",
        principal: db.AuthPrincipal | None = None,
    ) -> None:
        self.headers = headers or {}
        self.client_address = (client_ip, 54321)
        if principal is not None:
            self.principal = principal
        self.status_code: int = 0
        self.payload: Any = None
        self.raw_bytes: bytes | None = None
        self.response_headers: dict[str, str] = {}

    def _send_json(self, status: int, data: Any = None, *, send_body: bool = True) -> None:
        self.status_code = status
        self.payload = data

    def send_response(self, status: int) -> None:
        self.status_code = status

    def send_header(self, key: str, value: str) -> None:
        self.response_headers[key] = value

    def end_headers(self) -> None:
        return None


@pytest.fixture()
def isolated_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    with template_schemas._PREVIEW_RATE_LOCK:
        template_schemas._PREVIEW_RATE_BUCKETS.clear()
    return data_dir


def test_canonical_catalog_unifies_all_11_templates_and_excludes_partials() -> None:
    assert "brand_theme.typ" in doc_helpers._TEMPLATE_PARTIALS
    assert "print_pack_helpers.typ" in doc_helpers._TEMPLATE_PARTIALS

    catalog = doc_helpers.list_typst_templates()
    names = {item["name"] for item in catalog}
    assert names == EXPECTED_11_TEMPLATES
    assert "brand_theme" not in names
    assert "print_pack_helpers" not in names

    for item in catalog:
        assert item["schema_url"] == f"/api/templates/{item['name']}/schema"
        assert (REPO_ROOT / item["path"]).is_file()
        assert (REPO_ROOT / item["schema_path"]).is_file()


@pytest.mark.parametrize("template_name", sorted(EXPECTED_11_TEMPLATES))
def test_schema_file_is_valid_draft07_json(template_name: str) -> None:
    schema = template_schemas.load_template_schema(template_name)
    assert schema["$schema"] == "http://json-schema.org/draft-07/schema#"
    assert schema["type"] == "object"
    assert isinstance(schema.get("properties"), dict)
    assert len(schema["properties"]) > 0
    assert schema.get("title")


@pytest.mark.parametrize("example_file,template_name", sorted(EXAMPLE_FILE_TO_TEMPLATE.items()))
def test_every_example_payload_validates_against_its_schema(
    example_file: str, template_name: str
) -> None:
    example_path = REPO_ROOT / "templates" / "examples" / example_file
    assert example_path.is_file(), f"Missing example file: {example_path}"
    payload = json.loads(example_path.read_text(encoding="utf-8"))
    errors = template_schemas.validate_template_payload(template_name, payload)
    assert errors == [], f"{example_file} failed {template_name} schema: {errors}"


def test_schema_validator_rejects_bad_types_and_enums() -> None:
    errs = template_schemas.validate_template_payload(
        "print_pack_cards",
        {"card_mode": "not_a_real_mode", "output_mode": "invalid_mode", "page_size": 12345},
    )
    assert len(errs) >= 3
    paths = {e["path"] for e in errs}
    assert "$.card_mode" in paths
    assert "$.output_mode" in paths
    assert "$.page_size" in paths


_TYPST_SHARED_HELPER_KEYS = frozenset(
    {"brand", "output_mode", "page_size", "show_crop_marks", "white_label"}
)
_TYPST_HELPER_OBJECT_PROPS = {
    # Keys consumed by templates/print_pack_helpers.typ:resolve_brand(data)
    "brand": frozenset(
        {
            "accent",
            "background",
            "display_name",
            "entity",
            "font_body",
            "font_caption",
            "font_heading",
            "font_mono",
            "issuer_line",
            "masthead_text",
            "muted",
            "panel",
            "primary",
            "rule",
            "tagline",
            "text",
        }
    ),
    # Keys consumed by templates/brand_theme.typ:kpi_grid(kpis)
    "kpis": frozenset({"label", "note", "value"}),
}


def _collect_schema_keys(
    node: dict[str, Any], *, parent_key: str | None = None
) -> tuple[set[str], set[str]]:
    all_keys: set[str] = set()
    helper_keys: set[str] = set()
    props = node.get("properties")
    if isinstance(props, dict):
        for prop_name, prop_schema in props.items():
            all_keys.add(prop_name)
            if (
                parent_key in _TYPST_HELPER_OBJECT_PROPS
                and prop_name in _TYPST_HELPER_OBJECT_PROPS[parent_key]
            ):
                helper_keys.add(prop_name)
            if isinstance(prop_schema, dict):
                child_all, child_helper = _collect_schema_keys(prop_schema, parent_key=prop_name)
                all_keys |= child_all
                helper_keys |= child_helper
    items = node.get("items")
    if isinstance(items, dict):
        item_all, item_helper = _collect_schema_keys(items, parent_key=parent_key)
        all_keys |= item_all
        helper_keys |= item_helper
    return all_keys, helper_keys


def _extract_typst_field_reads(typ_text: str) -> tuple[str, set[str], set[str]]:
    root_match = re.search(
        r"#let\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:load_payload|pp_load_payload)\b",
        typ_text,
    )
    root_var = root_match.group(1) if root_match else "data"

    get_matches = re.findall(
        r'\bget_(?:str|list|dict)\s*\(\s*([A-Za-z_][A-Za-z0-9_.-]*)\s*,\s*"([^"]+)"',
        typ_text,
    )
    at_matches = re.findall(
        r'\b([A-Za-z_][A-Za-z0-9_.-]*)\.at\s*\(\s*"([^"]+)"',
        typ_text,
    )

    top_keys: set[str] = set()
    all_keys: set[str] = set()
    for obj, key in get_matches + at_matches:
        if obj == "sys.inputs":
            continue
        all_keys.add(key)
        if obj == root_var:
            top_keys.add(key)
    return root_var, top_keys, all_keys


@pytest.mark.parametrize("template_name", sorted(EXPECTED_11_TEMPLATES))
def test_schema_matches_typst_template_field_reads(template_name: str) -> None:
    typ_path = REPO_ROOT / "templates" / f"{template_name}.typ"
    typ_text = typ_path.read_text(encoding="utf-8")
    schema = template_schemas.load_template_schema(template_name)

    assert schema.get("additionalProperties") is True, (
        f"{template_name}.schema.json must keep root additionalProperties=true"
    )

    _, typ_top_keys, typ_all_keys = _extract_typst_field_reads(typ_text)
    schema_top_keys = set(schema.get("properties", {}).keys())
    schema_all_keys, schema_helper_keys = _collect_schema_keys(schema)

    missing_top = sorted(typ_top_keys - schema_top_keys)
    assert missing_top == [], (
        f"{template_name}.typ reads top-level keys missing from schema: {missing_top}"
    )

    unread_top = sorted((schema_top_keys - typ_top_keys) - _TYPST_SHARED_HELPER_KEYS)
    assert unread_top == [], (
        f"{template_name}.schema.json declares unread top-level keys: {unread_top}"
    )

    missing_nested = sorted(typ_all_keys - schema_all_keys)
    assert missing_nested == [], (
        f"{template_name}.typ reads nested keys missing from schema: {missing_nested}"
    )

    unread_nested = sorted(
        (schema_all_keys - typ_all_keys) - _TYPST_SHARED_HELPER_KEYS - schema_helper_keys
    )
    assert unread_nested == [], (
        f"{template_name}.schema.json declares unread nested keys: {unread_nested}"
    )


def test_print_pack_workbook_validates_structured_steps_and_rejects_invalid_types() -> None:
    valid_payload = {
        "title": "Field Commissioning Workbook",
        "modules": [
            {
                "number": "01",
                "title": "Rack Power Verification",
                "steps": [
                    "Verify dual PDU feeds before energising switches",
                    {
                        "text": "Confirm UPS load sharing on Bank A and Bank B",
                        "note": "Target < 65% continuous load",
                    },
                ],
            }
        ],
    }
    assert template_schemas.validate_template_payload("print_pack_workbook", valid_payload) == []

    invalid_payload = {
        "modules": [
            {
                "number": "01",
                "title": "Invalid Steps",
                "steps": [
                    123,
                    True,
                    {"text": 42, "note": ["not-a-string"]},
                ],
            }
        ]
    }
    errs = template_schemas.validate_template_payload("print_pack_workbook", invalid_payload)
    paths = {e["path"] for e in errs}
    assert "$.modules[0].steps[0]" in paths
    assert "$.modules[0].steps[1]" in paths
    assert "$.modules[0].steps[2].text" in paths
    assert "$.modules[0].steps[2].note" in paths


def test_letterhead_validates_watermark_body_and_section_callout_table() -> None:
    valid_payload = {
        "watermark_text": "CONFIDENTIAL DRAFT",
        "body": [
            "Opening correspondence paragraph.",
            "Second fallback body paragraph.",
        ],
        "sections": [
            {
                "number": "01",
                "heading": "Deployment Summary",
                "paragraphs": ["Section overview."],
                "bullets": ["Rack A verified"],
                "callout": {
                    "title": "Safety Notice",
                    "body": "Confirm lockout/tagout prior to breaker transfer.",
                },
                "table": {
                    "title": "Circuit Schedule",
                    "columns": ["1fr", "auto"],
                    "aligns": ["left", "right"],
                    "headers": ["Circuit", "Load"],
                    "rows": [["PDU-A1", "12A"], ["Total", "12A"]],
                    "total_row_idx": 1,
                },
            }
        ],
    }
    assert template_schemas.validate_template_payload("letterhead", valid_payload) == []
    assert (
        template_schemas.validate_template_payload(
            "letterhead",
            {"body": "Single body paragraph."},
        )
        == []
    )

    invalid_payload = {
        "watermark_text": 999,
        "body": 123,
        "sections": [
            {
                "callout": {"title": 123, "body": False},
                "table": {"title": "Bad Table", "total_row_idx": "last"},
            }
        ],
    }
    errs = template_schemas.validate_template_payload("letterhead", invalid_payload)
    paths = {e["path"] for e in errs}
    assert "$.watermark_text" in paths
    assert "$.body" in paths
    assert "$.sections[0].callout.title" in paths
    assert "$.sections[0].callout.body" in paths
    assert "$.sections[0].table.total_row_idx" in paths

    invalid_body_items = template_schemas.validate_template_payload(
        "letterhead",
        {"body": ["ok", 456]},
    )
    assert any(e["path"] == "$.body[1]" for e in invalid_body_items)


def test_removed_unread_fields_remain_backwards_compatible_with_additional_properties() -> None:
    assert (
        template_schemas.validate_template_payload(
            "print_pack_brochure",
            {"doc_code": "BR-01", "classification": "LEGACY SAVED DEFAULT"},
        )
        == []
    )
    assert (
        template_schemas.validate_template_payload(
            "whitelabel_brand_kit",
            {
                "palette": [
                    {
                        "token": "brand_bg",
                        "hex": "#0F172A",
                        "paired_with": "#F8FAFC",
                    }
                ]
            },
        )
        == []
    )


def test_get_schema_endpoint_returns_200_for_all_templates_and_404_for_partials() -> None:
    for name in sorted(EXPECTED_11_TEMPLATES):
        h = _FakeHandler()
        handled = template_schemas.handle_get_template_schemas(
            h, f"/api/templates/{name}/schema", {}
        )
        assert handled is True
        assert h.status_code == 200
        assert h.payload["$schema"] == "http://json-schema.org/draft-07/schema#"
        assert h.payload["type"] == "object"
        assert isinstance(h.payload.get("properties"), dict)

    # Short Print Pack aliases resolve cleanly
    h_alias = _FakeHandler()
    assert template_schemas.handle_get_template_schemas(h_alias, "/api/templates/cards/schema", {})
    assert h_alias.status_code == 200
    assert h_alias.payload["$schema"] == "http://json-schema.org/draft-07/schema#"
    assert "card_mode" in h_alias.payload["properties"]

    # Partials and unknown names return 404
    for bad in ("brand_theme", "print_pack_helpers", "nonexistent_tpl"):
        h_bad = _FakeHandler()
        assert template_schemas.handle_get_template_schemas(
            h_bad, f"/api/templates/{bad}/schema", {}
        )
        assert h_bad.status_code == 404


def test_tenant_template_defaults_crud_isolation_and_rls_config(isolated_db: Path) -> None:
    # RLS coverage checks (code + SQL migration parity)
    assert "tenant_template_defaults" in db._RLS_TABLES
    assert any("tenant_template_defaults" in stmt for stmt in db._POSTGRES_SCHEMA_STATEMENTS)
    rls_sql = (REPO_ROOT / "deploy" / "postgres" / "init-rls.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS tenant_template_defaults" in rls_sql
    assert "ALTER TABLE tenant_template_defaults ENABLE ROW LEVEL SECURITY" in rls_sql
    assert "ALTER TABLE tenant_template_defaults FORCE ROW LEVEL SECURITY" in rls_sql
    assert "CREATE POLICY tenant_isolation ON tenant_template_defaults" in rls_sql

    # SQLite CRUD + tenant isolation
    saved_a = db.upsert_tenant_template_default(
        "tenant-alpha",
        "letterhead",
        {"doc_title": "Alpha Notice", "reference": "ALP-01"},
        enabled=True,
    )
    assert saved_a["tenant_id"] == "tenant-alpha"
    assert saved_a["template_name"] == "letterhead"
    assert saved_a["enabled"] is True
    assert saved_a["defaults"]["doc_title"] == "Alpha Notice"

    saved_b = db.upsert_tenant_template_default(
        "tenant-beta",
        "letterhead",
        {"doc_title": "Beta Notice"},
        enabled=False,
    )
    assert saved_b["enabled"] is False

    got_a = db.get_tenant_template_default("tenant-alpha", "letterhead")
    got_b = db.get_tenant_template_default("tenant-beta", "letterhead")
    assert got_a is not None and got_a["defaults"]["doc_title"] == "Alpha Notice"
    assert got_b is not None and got_b["defaults"]["doc_title"] == "Beta Notice"
    assert db.get_tenant_template_default("tenant-gamma", "letterhead") is None

    list_a = db.list_tenant_template_defaults("tenant-alpha")
    assert len(list_a) == 1
    assert list_a[0]["tenant_id"] == "tenant-alpha"

    assert db.delete_tenant_template_default("tenant-alpha", "letterhead") is True
    assert db.get_tenant_template_default("tenant-alpha", "letterhead") is None
    assert db.get_tenant_template_default("tenant-beta", "letterhead") is not None


def test_defaults_http_endpoints_validate_scrub_and_persist(isolated_db: Path) -> None:
    headers = {"X-Tenant-Id": "acme-it", "Cf-Access-Authenticated-User-Email": "ops@acme.test"}

    # Invalid payload -> 422
    h_bad = _FakeHandler(headers=headers)
    handled = template_schemas.handle_post_put_template_schemas(
        h_bad,
        "/api/templates/print_pack_cards/defaults",
        {"enabled": True, "defaults": {"card_mode": "invalid_card_mode"}},
        method="PUT",
    )
    assert handled is True
    assert h_bad.status_code == 422
    assert h_bad.payload["error"] == "schema_validation_failed"

    # Valid payload with parent-brand mark -> scrubbed on white-label save
    h_save = _FakeHandler(headers=headers)
    handled = template_schemas.handle_post_put_template_schemas(
        h_save,
        "/api/templates/letterhead/defaults",
        {
            "enabled": True,
            "white_label": True,
            "defaults": {
                "doc_title": "Acme Field Notice",
                "reference": "SpatialOps Ref 99",
            },
        },
        method="PUT",
    )
    assert handled is True
    assert h_save.status_code == 200
    assert h_save.payload["ok"] is True
    assert h_save.payload["defaults"]["doc_title"] == "Acme Field Notice"
    assert "spatialops" not in h_save.payload["defaults"]["reference"].lower()

    # GET restores saved defaults
    h_list = _FakeHandler(headers=headers)
    assert template_schemas.handle_get_template_schemas(h_list, "/api/templates/defaults", {})
    assert h_list.status_code == 200
    assert "letterhead" in h_list.payload["defaults"]
    assert h_list.payload["defaults"]["letterhead"]["defaults"]["doc_title"] == "Acme Field Notice"


def test_preview_endpoint_enforces_size_limit_validation_and_rate_limit(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = {"X-Tenant-Id": "acme-it"}

    # Payload size bound -> 413
    monkeypatch.setattr(template_schemas, "MAX_PREVIEW_PAYLOAD_BYTES", 256)
    h_big = _FakeHandler(headers=headers)
    assert template_schemas.handle_post_put_template_schemas(
        h_big,
        "/api/templates/letterhead/preview",
        {"payload": {"doc_title": "X" * 512}},
        method="POST",
    )
    assert h_big.status_code == 413
    assert h_big.payload["error"] == "payload_too_large"
    monkeypatch.undo()

    # Schema validation -> 422
    h_inv = _FakeHandler(headers=headers)
    assert template_schemas.handle_post_put_template_schemas(
        h_inv,
        "/api/templates/print_pack_cards/preview",
        {"payload": {"card_mode": "bogus_mode"}},
        method="POST",
    )
    assert h_inv.status_code == 422

    # Unknown tenant_slug without draft_brand -> fail-closed 404
    h_slug = _FakeHandler(headers=headers)
    assert template_schemas.handle_post_put_template_schemas(
        h_slug,
        "/api/templates/letterhead/preview",
        {"tenant_slug": "nonexistent-tenant-xyz", "payload": {"doc_title": "Test"}},
        method="POST",
    )
    assert h_slug.status_code == 404
    assert h_slug.payload["error"] == "tenant_not_found"

    # Rate limit -> 429
    monkeypatch.setenv("FLIGHTDECK_PREVIEW_RATE_LIMIT", "1")
    monkeypatch.setenv("FLIGHTDECK_PREVIEW_RATE_WINDOW_SECONDS", "60")
    with template_schemas._PREVIEW_RATE_LOCK:
        template_schemas._PREVIEW_RATE_BUCKETS.clear()

    # Stub compile_template_preview so rate-limit test runs even without typst binary
    monkeypatch.setattr(
        template_schemas,
        "compile_template_preview",
        lambda *a, **kw: {
            "status": "PASS",
            "template": "letterhead",
            "pdf_sha256": "0" * 64,
            "pdf_bytes": 10,
            "pdf_base64": base64.b64encode(b"%PDF-1.7\n").decode("ascii"),
            "warnings": [],
            "meta": {"pdf_sha256": "0" * 64},
        },
    )
    h1 = _FakeHandler(headers=headers)
    template_schemas.handle_post_put_template_schemas(
        h1, "/api/templates/letterhead/preview", {"payload": {"doc_title": "First"}}, method="POST"
    )
    assert h1.status_code == 200

    h2 = _FakeHandler(headers=headers)
    template_schemas.handle_post_put_template_schemas(
        h2, "/api/templates/letterhead/preview", {"payload": {"doc_title": "Second"}}, method="POST"
    )
    assert h2.status_code == 429
    assert h2.payload["error"] == "rate_limit_exceeded"
    assert int(h2.payload["retry_after_seconds"]) >= 1


@pytest.mark.skipif(not TYPST_AVAILABLE, reason="typst binary not installed on PATH")
def test_live_preview_determinism_and_white_label_isolation(isolated_db: Path) -> None:
    db.upsert_tenant_template_default(
        "acme-wl",
        "letterhead",
        enabled=True,
        defaults={"doc_title": "Saved Default Title", "reference": "ACME-2026"},
    )
    res1 = template_schemas.compile_template_preview(
        "letterhead",
        payload_overrides={"subject": "Onboarding Preview Verification"},
        entity="it_whitelabel",
        white_label=True,
        tenant_id="acme-wl",
        draft_brand={
            "display_name": "Acme Field IT",
            "tagline": "Independent Partner",
            "issuer_line": "Acme Field IT LLC",
        },
        creation_timestamp=0,
    )
    res2 = template_schemas.compile_template_preview(
        "letterhead",
        payload_overrides={"subject": "Onboarding Preview Verification"},
        entity="it_whitelabel",
        white_label=True,
        tenant_id="acme-wl",
        draft_brand={
            "display_name": "Acme Field IT",
            "tagline": "Independent Partner",
            "issuer_line": "Acme Field IT LLC",
        },
        creation_timestamp=0,
    )
    assert res1["status"] == "PASS"
    assert re.fullmatch(r"[0-9a-f]{64}", res1["pdf_sha256"])
    assert res1["pdf_sha256"] == res2["pdf_sha256"]
    assert res1["meta"]["pdf_sha256"] == res1["pdf_sha256"]

    pdf_bytes = base64.b64decode(res1["pdf_base64"])
    assert pdf_bytes.startswith(b"%PDF-")
    lowered = pdf_bytes.lower()
    for forbidden in (b"spatialops", b"slcreations", b"defiant fungi"):
        assert forbidden not in lowered


def test_tenant_id_and_slug_propagate_and_defaults_merge_in_compile_routes(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Seed saved tenant brand + saved template defaults
    base_brand, _ = branding.resolve_matter_brand("it_whitelabel")
    base_brand = dict(base_brand)
    base_brand.update(
        {
            "display_name": "Acme Field IT",
            "tagline": "Partner Tagline",
            "issuer_line": "Acme Field IT LLC",
            "primary": "#1B4965",
            "accent": "#E07A5F",
        }
    )
    db.upsert_tenant_brand("acme-wl", base_brand)
    db.upsert_tenant_template_default(
        "tenant-wl-1",
        "discovery_brief",
        {
            "client_name": "Default Client Co",
            "client_contact": "default@client.test",
        },
        enabled=True,
    )

    captured: dict[str, Any] = {}

    def _fake_compile_lifecycle(
        template_name: str,
        output_pdf: str,
        *,
        entity: str = "SpatialOps",
        white_label: bool = False,
        tenant_id: str | None = None,
        tenant_slug: str | None = None,
        payload: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        captured["template_name"] = template_name
        captured["payload"] = payload or {}
        captured["tenant_id"] = tenant_id
        captured["tenant_slug"] = tenant_slug
        captured["white_label"] = white_label
        os.makedirs(os.path.dirname(output_pdf), exist_ok=True)
        Path(output_pdf).write_bytes(b"%PDF-1.7\n")
        return {
            "status": "PASS",
            "template": template_name,
            "stage": "01",
            "pdf_path": output_pdf,
            "pdf_file": os.path.basename(output_pdf),
            "meta_file": os.path.basename(output_pdf) + ".meta.json",
            "brand": entity,
            "white_label": white_label,
            "pdf_sha256": "a" * 64,
            "pdf_bytes": 9,
            "compiled_at": "2026-01-01T00:00:00Z",
            "build_timestamp": "2026-01-01T00:00:00Z",
            "creation_timestamp": 0,
            "warnings": [],
        }

    monkeypatch.setattr(doc_helpers, "compile_lifecycle_template", _fake_compile_lifecycle)

    # Create a matter bound to tenant-wl-1
    matter = db.create_matter(
        "tenant-wl-1",
        entity="it_whitelabel",
        nickname="Site Audit",
    )
    matter_id = matter["matter_id"]

    # Call lifecycle compile route with explicit override on client_contact only
    h = _FakeHandler(headers={"X-Tenant-Id": "tenant-wl-1"})
    handled = routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage01/discovery_brief",
        {
            "matter_id": matter_id,
            "tenant_slug": "acme-wl",
            "payload": {"client_contact": "override@client.test"},
        },
    )
    assert handled is True
    assert h.status_code == 200
    assert captured["tenant_id"] == "tenant-wl-1"
    assert captured["tenant_slug"] == "acme-wl"
    assert captured["payload"]["client_name"] == "Default Client Co"
    assert captured["payload"]["client_contact"] == "override@client.test"

    # Verify Print Pack also propagates tenant_id/tenant_slug and merges defaults
    db.upsert_tenant_template_default(
        "tenant-wl-1",
        "print_pack_cards",
        {"card_mode": "rack_card", "title": "Default Card Title"},
        enabled=True,
    )
    pp_captured: dict[str, Any] = {}

    def _fake_compile_pp(
        template_name: str,
        payload_dict: dict[str, Any],
        output_pdf: str,
        *,
        entity: str = "SpatialOps",
        brand_override: str | None = None,
        white_label: bool = False,
        tenant_id: str | None = None,
        tenant_slug: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        pp_captured["template_name"] = template_name
        pp_captured["payload"] = payload_dict
        pp_captured["tenant_id"] = tenant_id
        pp_captured["tenant_slug"] = tenant_slug
        return {
            "status": "PASS",
            "pdf_path": output_pdf,
            "pdf_sha256": "b" * 64,
            "pdf_bytes": 9,
            "warnings": [],
        }

    monkeypatch.setattr(print_pack, "compile_print_pack", _fake_compile_pp)
    h_pp = _FakeHandler(headers={"X-Tenant-Id": "tenant-wl-1"})
    assert print_pack.handle_post_print_pack(
        h_pp,
        "/api/print-pack/compile",
        {
            "template": "cards",
            "tenant_slug": "acme-wl",
            "payload": {"title": "Explicit Card Override"},
        },
    )
    assert h_pp.status_code == 200
    assert pp_captured["tenant_id"] == "tenant-wl-1"
    assert pp_captured["tenant_slug"] == "acme-wl"
    assert pp_captured["payload"]["card_mode"] == "rack_card"
    assert pp_captured["payload"]["title"] == "Explicit Card Override"

    # Also verify branding.resolve_matter_brand resolves tenant-wl-1 directly
    resolved_brand, resolved_wl = branding.resolve_matter_brand(
        "it_whitelabel",
        tenant_id="tenant-wl-1",
        tenant_slug="acme-wl",
    )
    assert resolved_wl is True
    assert resolved_brand["display_name"] == "Acme Field IT"


def test_template_endpoints_block_cross_tenant_idor_and_preserve_admin_override(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.upsert_tenant_template_default(
        "tenant-beta",
        "letterhead",
        {"doc_title": "Beta Confidential Default"},
        enabled=True,
    )

    alpha_op = db.AuthPrincipal(
        user_id="op-alpha",
        tenant_id="tenant-alpha",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )

    db_calls: list[str] = []
    orig_list = db.list_tenant_template_defaults
    orig_get = db.get_tenant_template_default
    orig_upsert = db.upsert_tenant_template_default

    def _spy_list(tid: str) -> list[dict[str, Any]]:
        db_calls.append(f"list:{tid}")
        return orig_list(tid)

    def _spy_get(tid: str, tname: str) -> dict[str, Any] | None:
        db_calls.append(f"get:{tid}:{tname}")
        return orig_get(tid, tname)

    def _spy_upsert(tid: str, tname: str, defaults: dict[str, Any], *, enabled: bool = True) -> dict[str, Any]:
        db_calls.append(f"upsert:{tid}:{tname}")
        return orig_upsert(tid, tname, defaults, enabled=enabled)

    preview_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(db, "list_tenant_template_defaults", _spy_list)
    monkeypatch.setattr(db, "get_tenant_template_default", _spy_get)
    monkeypatch.setattr(db, "upsert_tenant_template_default", _spy_upsert)
    monkeypatch.setattr(
        template_schemas,
        "compile_template_preview",
        lambda *a, **kw: preview_calls.append(kw) or {"status": "PASS"},
    )

    # 1. GET /api/templates/defaults cross-tenant via X-Tenant-Slug, qs["tenant_slug"], qs["tenant_id"]
    for hdrs, qs in (
        ({"X-Tenant-Id": "tenant-alpha", "X-Tenant-Slug": "tenant-beta"}, {}),
        ({"X-Tenant-Id": "tenant-alpha"}, {"tenant_slug": ["tenant-beta"]}),
        ({"X-Tenant-Id": "tenant-alpha"}, {"tenant_id": ["tenant-beta"]}),
    ):
        h = _FakeHandler(headers=hdrs, principal=alpha_op)
        assert template_schemas.handle_get_template_schemas(h, "/api/templates/defaults", qs) is True
        assert h.status_code == 403
        assert h.payload["error"] == "FORBIDDEN_TENANT_SCOPE"

    # 2. GET /api/templates/<name>/defaults cross-tenant via header and query
    for hdrs, qs in (
        ({"X-Tenant-Id": "tenant-alpha", "X-Tenant-Slug": "tenant-beta"}, {}),
        ({"X-Tenant-Id": "tenant-alpha"}, {"tenant_slug": ["tenant-beta"]}),
        ({"X-Tenant-Id": "tenant-alpha"}, {"tenant_id": ["tenant-beta"]}),
    ):
        h = _FakeHandler(headers=hdrs, principal=alpha_op)
        assert (
            template_schemas.handle_get_template_schemas(h, "/api/templates/letterhead/defaults", qs)
            is True
        )
        assert h.status_code == 403
        assert h.payload["error"] == "FORBIDDEN_TENANT_SCOPE"

    # 3. PUT /api/templates/<name>/defaults cross-tenant via header and body
    for hdrs, body in (
        (
            {"X-Tenant-Id": "tenant-alpha", "X-Tenant-Slug": "tenant-beta"},
            {"defaults": {"doc_title": "Poisoned"}},
        ),
        (
            {"X-Tenant-Id": "tenant-alpha"},
            {"tenant_slug": "tenant-beta", "defaults": {"doc_title": "Poisoned"}},
        ),
        (
            {"X-Tenant-Id": "tenant-alpha"},
            {"tenant_id": "tenant-beta", "defaults": {"doc_title": "Poisoned"}},
        ),
    ):
        h = _FakeHandler(headers=hdrs, principal=alpha_op)
        assert (
            template_schemas.handle_post_put_template_schemas(
                h, "/api/templates/letterhead/defaults", body, method="PUT"
            )
            is True
        )
        assert h.status_code == 403
        assert h.payload["error"] == "FORBIDDEN_TENANT_SCOPE"

    # 4. POST /api/templates/<name>/preview cross-tenant via header and body
    for hdrs, body in (
        (
            {"X-Tenant-Id": "tenant-alpha", "X-Tenant-Slug": "tenant-beta"},
            {"payload": {"doc_title": "Exfil"}},
        ),
        (
            {"X-Tenant-Id": "tenant-alpha"},
            {"tenant_slug": "tenant-beta", "payload": {"doc_title": "Exfil"}},
        ),
        (
            {"X-Tenant-Id": "tenant-alpha"},
            {"tenant_id": "tenant-beta", "payload": {"doc_title": "Exfil"}},
        ),
    ):
        h = _FakeHandler(headers=hdrs, principal=alpha_op)
        assert (
            template_schemas.handle_post_put_template_schemas(
                h, "/api/templates/letterhead/preview", body, method="POST"
            )
            is True
        )
        assert h.status_code == 403
        assert h.payload["error"] == "FORBIDDEN_TENANT_SCOPE"

    # Verify fail-closed: zero DB calls and zero Typst preview calls occurred
    assert db_calls == []
    assert preview_calls == []

    # 5. Admin principal retains explicit tenant_slug override after syntax validation
    h_admin_bad = _FakeHandler(headers={"X-Tenant-Id": "internal"})
    assert (
        template_schemas.handle_get_template_schemas(
            h_admin_bad, "/api/templates/defaults", {"tenant_slug": ["../bad-slug"]}
        )
        is True
    )
    assert h_admin_bad.status_code == 400
    assert h_admin_bad.payload["error"] == "invalid_tenant_id"

    h_admin_ok = _FakeHandler(headers={"X-Tenant-Id": "internal"})
    assert (
        template_schemas.handle_get_template_schemas(
            h_admin_ok, "/api/templates/letterhead/defaults", {"tenant_slug": ["tenant-beta"]}
        )
        is True
    )
    assert h_admin_ok.status_code == 200
    assert h_admin_ok.payload["tenant_id"] == "tenant-beta"
    assert h_admin_ok.payload["defaults"]["doc_title"] == "Beta Confidential Default"


def test_preview_rate_limit_cannot_be_evaded_by_rotating_tenant_slug(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLIGHTDECK_PREVIEW_RATE_LIMIT", "1")
    monkeypatch.setenv("FLIGHTDECK_PREVIEW_RATE_WINDOW_SECONDS", "60")
    template_schemas.reset_preview_rate_limits()

    monkeypatch.setattr(
        template_schemas,
        "compile_template_preview",
        lambda *a, **kw: {
            "status": "PASS",
            "template": "letterhead",
            "pdf_sha256": "0" * 64,
            "pdf_bytes": 10,
            "pdf_base64": base64.b64encode(b"%PDF-1.7\n").decode("ascii"),
            "warnings": [],
            "meta": {"pdf_sha256": "0" * 64},
        },
    )

    alpha_op = db.AuthPrincipal(
        user_id="op-alpha",
        tenant_id="tenant-alpha",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )

    # First preview succeeds
    h1 = _FakeHandler(headers={"X-Tenant-Id": "tenant-alpha"}, principal=alpha_op)
    assert (
        template_schemas.handle_post_put_template_schemas(
            h1, "/api/templates/letterhead/preview", {"payload": {"doc_title": "Run 1"}}, method="POST"
        )
        is True
    )
    assert h1.status_code == 200

    # Rotating to another tenant_slug fails closed with 403 FORBIDDEN_TENANT_SCOPE
    h_rot = _FakeHandler(headers={"X-Tenant-Id": "tenant-alpha"}, principal=alpha_op)
    assert (
        template_schemas.handle_post_put_template_schemas(
            h_rot,
            "/api/templates/letterhead/preview",
            {"tenant_slug": "tenant-beta", "payload": {"doc_title": "Run 2"}},
            method="POST",
        )
        is True
    )
    assert h_rot.status_code == 403
    assert h_rot.payload["error"] == "FORBIDDEN_TENANT_SCOPE"

    # Toggling own tenant_slug/header hits the same verified bucket -> 429
    h2 = _FakeHandler(
        headers={"X-Tenant-Id": "tenant-alpha", "X-Tenant-Slug": "TENANT-ALPHA"},
        principal=alpha_op,
    )
    assert (
        template_schemas.handle_post_put_template_schemas(
            h2,
            "/api/templates/letterhead/preview",
            {"tenant_slug": "tenant-alpha", "payload": {"doc_title": "Run 3"}},
            method="POST",
        )
        is True
    )
    assert h2.status_code == 429
    assert h2.payload["error"] == "rate_limit_exceeded"


def test_template_defaults_and_preview_enforce_avenue_access_and_white_label_lock(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alpha_wl_op = db.AuthPrincipal(
        user_id="op-alpha-wl",
        tenant_id="tenant-alpha",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )

    # 1. Defaults write with white_label=False still scrubs parent brand strings
    h_put = _FakeHandler(headers={"X-Tenant-Id": "tenant-alpha"}, principal=alpha_wl_op)
    assert (
        template_schemas.handle_post_put_template_schemas(
            h_put,
            "/api/templates/letterhead/defaults",
            {
                "white_label": False,
                "defaults": {
                    "doc_title": "SpatialOps Secret Notice",
                    "reference": "SLCreations / Defiant Fungi",
                },
            },
            method="PUT",
        )
        is True
    )
    assert h_put.status_code == 200
    saved_blob = json.dumps(h_put.payload["defaults"]).lower()
    assert "spatialops" not in saved_blob
    assert "slcreations" not in saved_blob
    assert "defiant fungi" not in saved_blob

    # 2. Defaults write targeting unauthorized avenue entity="SpatialOps" -> 403 FORBIDDEN_AVENUE
    h_put_av = _FakeHandler(headers={"X-Tenant-Id": "tenant-alpha"}, principal=alpha_wl_op)
    assert (
        template_schemas.handle_post_put_template_schemas(
            h_put_av,
            "/api/templates/letterhead/defaults",
            {"entity": "SpatialOps", "white_label": False, "defaults": {"doc_title": "Blocked"}},
            method="PUT",
        )
        is True
    )
    assert h_put_av.status_code == 403
    assert h_put_av.payload["error"] == "FORBIDDEN_AVENUE"

    # 3. Preview targeting unauthorized entity or brand_override -> 403 FORBIDDEN_AVENUE before compiler
    preview_kwargs: list[dict[str, Any]] = []
    monkeypatch.setattr(
        template_schemas,
        "compile_template_preview",
        lambda *a, **kw: preview_kwargs.append(kw) or {"status": "PASS", "white_label": kw["white_label"]},
    )

    h_prev_av = _FakeHandler(headers={"X-Tenant-Id": "tenant-alpha"}, principal=alpha_wl_op)
    assert (
        template_schemas.handle_post_put_template_schemas(
            h_prev_av,
            "/api/templates/letterhead/preview",
            {"entity": "SpatialOps", "white_label": False, "payload": {"doc_title": "Blocked"}},
            method="POST",
        )
        is True
    )
    assert h_prev_av.status_code == 403
    assert h_prev_av.payload["error"] == "FORBIDDEN_AVENUE"

    h_prev_ov = _FakeHandler(headers={"X-Tenant-Id": "tenant-alpha"}, principal=alpha_wl_op)
    assert (
        template_schemas.handle_post_put_template_schemas(
            h_prev_ov,
            "/api/templates/letterhead/preview",
            {"entity": "it_whitelabel", "brand_override": "SpatialOps", "payload": {"doc_title": "Blocked"}},
            method="POST",
        )
        is True
    )
    assert h_prev_ov.status_code == 403
    assert h_prev_ov.payload["error"] == "FORBIDDEN_AVENUE"
    assert preview_kwargs == []

    # 4. Preview with white_label=False forces white_label=True for white-label tenant
    h_prev_wl = _FakeHandler(headers={"X-Tenant-Id": "tenant-alpha"}, principal=alpha_wl_op)
    assert (
        template_schemas.handle_post_put_template_schemas(
            h_prev_wl,
            "/api/templates/letterhead/preview",
            {"white_label": False, "payload": {"doc_title": "Partner Preview"}},
            method="POST",
        )
        is True
    )
    assert h_prev_wl.status_code == 200
    assert len(preview_kwargs) == 1
    assert preview_kwargs[0]["white_label"] is True
    assert preview_kwargs[0]["tenant_id"] == "tenant-alpha"


def test_defaults_lookup_precedence_prefers_resolved_slug_over_tenant_id(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_brand, _ = branding.resolve_matter_brand("it_whitelabel")
    acme_brand = dict(base_brand, display_name="Acme Field IT")
    db.upsert_tenant_brand("acme-wl", acme_brand)

    # Seed conflicting defaults under tenant_id vs tenant_slug for both dynamic and lifecycle templates
    db.upsert_tenant_template_default(
        "tenant-wl-1",
        "discovery_brief",
        {"client_name": "Tenant ID Client"},
        enabled=True,
    )
    db.upsert_tenant_template_default(
        "acme-wl",
        "discovery_brief",
        {"client_name": "Slug Precedence Client"},
        enabled=True,
    )
    db.upsert_tenant_template_default(
        "tenant-wl-1",
        "field_runsheet",
        {"site_name": "Tenant ID Site"},
        enabled=True,
    )
    db.upsert_tenant_template_default(
        "acme-wl",
        "field_runsheet",
        {"site_name": "Slug Precedence Site"},
        enabled=True,
    )

    matter = db.create_matter("tenant-wl-1", entity="it_whitelabel", nickname="Precedence Check")
    matter_id = matter["matter_id"]

    lifecycle_captured: dict[str, Any] = {}

    def _fake_lifecycle(
        template_name: str,
        output_pdf: str,
        *,
        payload: dict[str, Any] | None = None,
        entity: str = "it_whitelabel",
        white_label: bool = True,
        **kwargs: Any,
    ) -> dict[str, Any]:
        lifecycle_captured["payload"] = payload or {}
        os.makedirs(os.path.dirname(output_pdf), exist_ok=True)
        Path(output_pdf).write_bytes(b"%PDF-1.7\n")
        return {
            "status": "PASS",
            "template": template_name,
            "stage": "01",
            "pdf_path": output_pdf,
            "pdf_file": os.path.basename(output_pdf),
            "meta_file": os.path.basename(output_pdf) + ".meta.json",
            "brand": entity,
            "white_label": white_label,
            "pdf_sha256": "a" * 64,
            "pdf_bytes": 9,
            "compiled_at": "2026-01-01T00:00:00Z",
            "build_timestamp": "2026-01-01T00:00:00Z",
            "creation_timestamp": 0,
            "warnings": [],
        }

    dynamic_captured: dict[str, Any] = {}

    def _fake_dynamic(
        template_name: str,
        pdf_path: str,
        entity: str,
        *,
        payload: dict[str, Any] | None = None,
        white_label: bool = True,
        meta_path: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        dynamic_captured["payload"] = payload or {}
        os.makedirs(os.path.dirname(pdf_path), exist_ok=True)
        Path(pdf_path).write_bytes(b"%PDF-1.7\n")
        if meta_path:
            Path(meta_path).write_text("{}", encoding="utf-8")
        return {
            "status": "PASS",
            "template": f"templates/{template_name}.typ",
            "brand": entity,
            "white_label": white_label,
            "pdf_bytes": 9,
            "pdf_sha256": "b" * 64,
            "compiled_at": "2026-01-01T00:00:00Z",
            "build_timestamp": "2026-01-01T00:00:00Z",
            "creation_timestamp": 0,
            "warnings": [],
        }

    monkeypatch.setattr(doc_helpers, "compile_lifecycle_template", _fake_lifecycle)
    monkeypatch.setattr(branding, "compile_dynamic_template", _fake_dynamic)

    # Lifecycle compile resolves acme-wl defaults before tenant-wl-1
    h_lc = _FakeHandler(headers={"X-Tenant-Id": "tenant-wl-1"})
    assert (
        routes_stage02c_04.handle_post_stage02c_04(
            h_lc,
            "/api/stage01/discovery_brief",
            {"matter_id": matter_id, "tenant_slug": "acme-wl", "payload": {}},
        )
        is True
    )
    assert h_lc.status_code == 200
    assert lifecycle_captured["payload"]["client_name"] == "Slug Precedence Client"

    # Dynamic compile with payload resolves acme-wl defaults before tenant-wl-1
    h_dyn = _FakeHandler(headers={"X-Tenant-Id": "tenant-wl-1"})
    assert (
        routes_stage02c_04.handle_post_stage02c_04(
            h_dyn,
            "/api/templates/compile",
            {
                "matter_id": matter_id,
                "template": "field_runsheet",
                "tenant_slug": "acme-wl",
                "payload": {},
            },
        )
        is True
    )
    assert h_dyn.status_code == 200
    assert dynamic_captured["payload"]["site_name"] == "Slug Precedence Site"


_PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def test_preview_payload_image_asset_staging_containment_and_whitelabel_scrub(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "proj"
    assets_dir = proj / "assets"
    assets_dir.mkdir(parents=True)

    valid_img = assets_dir / "partner_logo.png"
    valid_img.write_bytes(_PNG_1X1)
    parent_img = assets_dir / "spatialops_mark.png"
    parent_img.write_bytes(_PNG_1X1)
    outside_img = tmp_path / "outside.png"
    outside_img.write_bytes(_PNG_1X1)

    symlink_inside = assets_dir / "symlink_inside.png"
    symlink_inside.symlink_to(valid_img)
    symlink_outside = assets_dir / "symlink_outside.png"
    symlink_outside.symlink_to(outside_img)

    raw_payload: dict[str, Any] = {
        "signature_image": "assets/partner_logo.png",
        "watermark_image": "../outside.png",
        "stamp_image": str(outside_img),
        "verified_stamp_path": "assets/symlink_inside.png",
        "logo_lockups": [
            {"label": "VALID", "asset_path": "assets/partner_logo.png"},
            {"label": "SYMLINK_OUT", "asset_path": "assets/symlink_outside.png"},
            {"label": "PARENT_MARK", "asset_path": "assets/spatialops_mark.png"},
            {"label": "MISSING", "asset_path": "assets/missing.png"},
        ],
    }

    updated_wl, staged_wl = template_schemas._stage_preview_payload_assets(
        raw_payload, str(proj), white_label=True
    )
    assert updated_wl["signature_image"] == "/assets/partner_logo.png"
    assert updated_wl["watermark_image"] == ""
    assert updated_wl["stamp_image"] == ""
    assert updated_wl["verified_stamp_path"] == ""
    assert updated_wl["logo_lockups"][0]["asset_path"] == "/assets/partner_logo.png"
    assert updated_wl["logo_lockups"][1]["asset_path"] == ""
    assert updated_wl["logo_lockups"][2]["asset_path"] == ""
    assert updated_wl["logo_lockups"][3]["asset_path"] == ""
    assert list(staged_wl.keys()) == ["/assets/partner_logo.png"]
    assert staged_wl["/assets/partner_logo.png"] == os.path.realpath(str(valid_img))

    # Non-white-label allows non-traversing project-contained parent asset
    updated_non_wl, staged_non_wl = template_schemas._stage_preview_payload_assets(
        {"logo_lockups": [{"label": "PARENT", "asset_path": "assets/spatialops_mark.png"}]},
        str(proj),
        white_label=False,
    )
    assert updated_non_wl["logo_lockups"][0]["asset_path"] == "/assets/spatialops_mark.png"
    assert "/assets/spatialops_mark.png" in staged_non_wl


@pytest.mark.skipif(not TYPST_AVAILABLE, reason="typst binary not installed on PATH")
def test_live_preview_runner_enforcement_build_log_and_lockup_asset(
    isolated_db: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # 1. Valid repo-relative logo_lockups[].asset_path renders cleanly with canonical sidecar + build log
    build_log = tmp_path / "brand_kit_preview_build_log.json"
    res = template_schemas.compile_template_preview(
        "whitelabel_brand_kit",
        payload_overrides={
            "logo_lockups": [
                {
                    "label": "PRIMARY LOCKUP",
                    "surface": "dark",
                    "asset_path": "stitch_spatialops_flightdeck_dashboard/icon-192.png",
                    "format": "PNG",
                    "usage": "Header lockup",
                }
            ]
        },
        entity="SpatialOps",
        white_label=False,
        creation_timestamp=0,
        build_log_path=str(build_log),
    )
    assert res["status"] == "PASS"
    assert "0.15.1" in res["typst_version"]
    assert res["meta"]["typst_version"] == res["typst_version"]
    assert res["meta_file"] == "whitelabel_brand_kit_preview.meta.json"
    assert not res["meta_file"].endswith(".pdf.meta.json")
    assert base64.b64decode(res["pdf_base64"]).startswith(b"%PDF-")
    assert build_log.is_file()
    log_data = json.loads(build_log.read_text(encoding="utf-8"))
    assert log_data["exit_code"] == 0
    assert "0.15.1" in log_data["typst_version"]

    # 2. Disallowed traversal & white-label parent-brand paths are cleared rather than crashing/staging
    res_wl = template_schemas.compile_template_preview(
        "whitelabel_brand_kit",
        payload_overrides={
            "logo_lockups": [
                {
                    "label": "TRAVERSAL",
                    "surface": "dark",
                    "asset_path": "../../etc/passwd",
                    "format": "PNG",
                    "usage": "Blocked",
                },
                {
                    "label": "PARENT BRAND",
                    "surface": "light",
                    "asset_path": "stitch_spatialops_flightdeck_dashboard/assets/brand/spatialops-compass-icon.png",
                    "format": "PNG",
                    "usage": "Blocked",
                },
            ]
        },
        entity="it_whitelabel",
        white_label=True,
        tenant_slug="unsaved-live-partner",
        draft_brand={"display_name": "Unsaved Live Partner", "primary": "#0EA5E9"},
        creation_timestamp=0,
    )
    assert res_wl["status"] == "PASS"
    assert base64.b64decode(res_wl["pdf_base64"]).startswith(b"%PDF-")

    # 3. Non-0.15.1 binary raises TypstVersionError
    fake_old_typst = tmp_path / "typst_0_14_0.sh"
    fake_old_typst.write_text('#!/bin/sh\necho "typst 0.14.0"\n', encoding="utf-8")
    fake_old_typst.chmod(0o755)
    with pytest.raises(typst_runner.TypstVersionError):
        template_schemas.compile_template_preview(
            "letterhead",
            typst_bin=str(fake_old_typst),
        )

    # 4. TYPST_STRICT_WARNINGS=1 raises TypstCompileError on compiler warnings
    real_typst = shutil.which("typst")
    assert real_typst is not None
    warn_wrapper = tmp_path / "typst_warn_wrapper.sh"
    warn_wrapper.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = "--version" ]; then exec "{real_typst}" --version; fi\n'
        f'"{real_typst}" "$@"\n'
        "rc=$?\n"
        'echo "warning: unknown font family: SyntheticStrictTestFont" >&2\n'
        "exit $rc\n",
        encoding="utf-8",
    )
    warn_wrapper.chmod(0o755)
    monkeypatch.setenv("TYPST_STRICT_WARNINGS", "1")
    with pytest.raises(typst_runner.TypstCompileError):
        template_schemas.compile_template_preview(
            "letterhead",
            typst_bin=str(warn_wrapper),
        )
