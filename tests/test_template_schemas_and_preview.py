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

    def __init__(self, headers: dict[str, str] | None = None, client_ip: str = "127.0.0.1") -> None:
        self.headers = headers or {}
        self.client_address = (client_ip, 54321)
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
