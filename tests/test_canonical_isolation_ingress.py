"""Tests for canonical CLIENT-ISOLATED ingress enforcement and fail-closed egress normalization."""
from __future__ import annotations

import sys
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import db  # noqa: E402
import integrations  # noqa: E402
import routes_stage01  # noqa: E402
import routes_stage02c_04  # noqa: E402


class _DummyHandler:
    """Minimal HTTP handler stub for invoking route dispatchers directly."""

    def __init__(self, principal: db.AuthPrincipal | None = None) -> None:
        self.headers: dict[str, str] = {"X-Tenant-Id": db.INTERNAL_TENANT_ID}
        self.status_code: int | None = None
        self.json_body: Any = None
        self.auth_principal = principal or db.AuthPrincipal(
            user_id="test-admin",
            tenant_id=db.INTERNAL_TENANT_ID,
            role="internal_admin",
            allowed_avenues=(),
            auth_method="api_token",
        )

    def _send_json(self, code: int, payload: Any) -> None:
        self.status_code = code
        self.json_body = payload

    def _generate_nickname(self, summary: str) -> tuple[str, str]:
        return (summary[:40] or "Matter", "auto")


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIGHTDECK_DB_PATH", str(db_path))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    if hasattr(db, "_INITIALIZED_PATHS"):
        monkeypatch.setattr(db, "_INITIALIZED_PATHS", set())
    db.init_db()
    return data_dir


# ---------------------------------------------------------------------------
# 1. Canonical enum & strict ingress validator tests
# ---------------------------------------------------------------------------


def test_canonical_isolation_enum_and_validator() -> None:
    assert integrations.IsolationClassification.CLIENT_ISOLATED.value == "CLIENT-ISOLATED"
    assert integrations.IsolationClassification.INTERNAL.value == "INTERNAL"
    assert integrations.CANONICAL_ISOLATION_VALUES == ("CLIENT-ISOLATED", "INTERNAL")

    assert integrations.validate_isolation_classification(None) is None
    assert integrations.validate_isolation_classification("CLIENT-ISOLATED") == "CLIENT-ISOLATED"
    assert integrations.validate_isolation_classification("INTERNAL") == "INTERNAL"

    for bad in (
        "CLIENT_ISOLATED",
        "client_isolated",
        "client-isolated",
        "internal",
        "[CLIENT-ISOLATED]",
        "UNKNOWN",
        "",
        "   ",
        True,
        123,
    ):
        with pytest.raises(ValueError, match="CLIENT-ISOLATED, INTERNAL"):
            integrations.validate_isolation_classification(bad)


def test_validate_ingress_isolation_fields_rejects_underscore_and_conflicts() -> None:
    ok, err, val = integrations.validate_ingress_isolation_fields({"classification": "CLIENT_ISOLATED"})
    assert ok is False
    assert val is None
    assert err is not None
    assert err["error"] == "invalid_isolation_classification"
    assert err["allowed"] == ["CLIENT-ISOLATED", "INTERNAL"]
    assert "CLIENT-ISOLATED" in err["message"]
    assert "INTERNAL" in err["message"]

    ok_c, err_c, val_c = integrations.validate_ingress_isolation_fields(
        {"classification": "CLIENT-ISOLATED", "isolation": "INTERNAL"}
    )
    assert ok_c is False
    assert val_c is None
    assert err_c is not None
    assert err_c["error"] == "conflicting_isolation_classification"

    ok_v, err_v, val_v = integrations.validate_ingress_isolation_fields(
        {"classification": "CLIENT-ISOLATED", "isolation": "CLIENT-ISOLATED"}
    )
    assert (ok_v, err_v, val_v) == (True, None, "CLIENT-ISOLATED")


# ---------------------------------------------------------------------------
# 2. Behavioral isolation audit (12 checks, zero outbound HTTP calls)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "variant_field,variant_value",
    [
        ("classification", "CLIENT_ISOLATED"),
        ("isolation", "CLIENT_ISOLATED"),
        ("classification", "[CLIENT_ISOLATED]"),
    ],
)
def test_behavioral_isolation_audit_zero_egress_http_calls(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    variant_field: str,
    variant_value: str,
) -> None:
    """12 behavioral checks (3 variants x 4 egress functions) with isolated=False -> 0 HTTP calls."""
    http_calls: list[str] = []

    def _forbid_urlopen(req: Any, *args: Any, **kwargs: Any) -> Any:
        url = getattr(req, "full_url", str(req))
        http_calls.append(url)
        raise AssertionError(f"Unexpected outbound HTTP call during CLIENT_ISOLATED audit: {url}")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_urlopen)
    monkeypatch.setenv("GMAIL_ACCESS_TOKEN", "ya29.test-gmail-token")
    monkeypatch.setenv("GDRIVE_ACCESS_TOKEN", "ya29.test-gdrive-token")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestGeminiKey123")
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-qdrant-key")
    monkeypatch.setenv("N8N_PUSH_WEBHOOK_URL", "https://n8n.example.com/webhook/push")

    pdf_file = tmp_path / "invoice.pdf"
    pdf_file.write_bytes(b"%PDF-1.4\n%%EOF\n")
    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_text("{}", encoding="utf-8")

    # 1. create_gmail_draft
    gmail_res = integrations.create_gmail_draft(
        {
            "subject": "Invoice",
            "to": "client@example.com",
            "body": "Private client invoice",
            "isolated": False,
            variant_field: variant_value,
        },
        str(pdf_file),
        isolated=False,
    )
    assert gmail_res["status"] == "BLOCKED"
    assert gmail_res["mode"] == "blocked_client_isolated"

    # 2. sync_drive_catalog
    drive_res = integrations.sync_drive_catalog(
        {
            "matter_id": "MAT-20261226-001",
            "isolated": False,
            "qdrant_firewall": "ALLOWED",
            variant_field: variant_value,
        },
        str(manifest_file),
        isolated=False,
    )
    assert drive_res["status"] == "BLOCKED"
    assert drive_res["mode"] == "blocked_client_isolated"

    # 3. push_qdrant_768d
    qdrant_res = integrations.push_qdrant_768d(
        {
            "matter_id": "MAT-20261226-001",
            "entity": "SpatialOps",
            "isolated": False,
            "qdrant_firewall": "ALLOWED",
            "drive_path": "/INTERNAL/MAT-20261226-001/",
            "committed_at": "2026-12-26T00:00:00Z",
            variant_field: variant_value,
        },
        {"isolated": False, "entity": "SpatialOps"},
    )
    assert qdrant_res["status"] == "BLOCKED"
    assert qdrant_res["indexed"] == 0

    # 4. push_two_tier
    two_tier_res = integrations.push_two_tier(
        {
            "matter_id": "MAT-20261226-001",
            "matter_slug": "mat_20261226_001",
            "entity": "SpatialOps",
            "isolated": False,
            "qdrant_firewall": "ALLOWED",
            variant_field: variant_value,
        },
        [{"id": "doc1", "text": "Confidential client architecture notes"}],
        {"isolated": False, "entity": "SpatialOps"},
    )
    assert two_tier_res["status"] == "BLOCKED"
    assert two_tier_res["mode"] == "blocked_client_isolated"
    assert two_tier_res["shared_chunks"] == 0
    assert two_tier_res["kb_chunks"] == 0

    assert http_calls == []


# ---------------------------------------------------------------------------
# 3. Ingress route enforcement in routes_stage01.py & routes_stage02c_04.py
# ---------------------------------------------------------------------------


def test_stage01_ingress_routes_reject_underscore_and_accept_canonical(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)

    # /api/matters: reject CLIENT_ISOLATED
    h = _DummyHandler()
    assert routes_stage01.handle_post_stage01(
        h,
        "/api/matters",
        {"matter_id": "MAT-20261226-101", "entity": "SpatialOps", "classification": "CLIENT_ISOLATED"},
    ) is True
    assert h.status_code == 400
    assert h.json_body["error"] == "invalid_isolation_classification"
    assert h.json_body["allowed"] == ["CLIENT-ISOLATED", "INTERNAL"]

    # /api/matters: accept canonical CLIENT-ISOLATED
    h_ok = _DummyHandler()
    assert routes_stage01.handle_post_stage01(
        h_ok,
        "/api/matters",
        {"matter_id": "MAT-20261226-101", "entity": "SpatialOps", "classification": "CLIENT-ISOLATED"},
    ) is True
    assert h_ok.status_code == 201
    assert h_ok.json_body["isolated"] is True

    # /api/matters: accept canonical INTERNAL
    h_int = _DummyHandler()
    assert routes_stage01.handle_post_stage01(
        h_int,
        "/api/matters",
        {"matter_id": "MAT-20261226-102", "entity": "SpatialOps", "isolation": "INTERNAL"},
    ) is True
    assert h_int.status_code == 201
    assert h_int.json_body["isolated"] is False

    # /api/matters: FieldIT-WhiteLabel remains locked to isolated=True even with INTERNAL
    h_wl = _DummyHandler()
    assert routes_stage01.handle_post_stage01(
        h_wl,
        "/api/matters",
        {"matter_id": "MAT-20261226-103", "entity": "FieldIT-WhiteLabel", "isolation": "INTERNAL"},
    ) is True
    assert h_wl.status_code == 201
    assert h_wl.json_body["isolated"] is True

    # /api/state: reject CLIENT_ISOLATED
    h_st_bad = _DummyHandler()
    assert routes_stage01.handle_post_stage01(
        h_st_bad,
        "/api/state",
        {"matter_id": "MAT-20261226-101", "classification": "CLIENT_ISOLATED"},
    ) is True
    assert h_st_bad.status_code == 400
    assert h_st_bad.json_body["error"] == "invalid_isolation_classification"
    assert h_st_bad.json_body["allowed"] == ["CLIENT-ISOLATED", "INTERNAL"]

    # /api/state: accept canonical CLIENT-ISOLATED
    h_st_ok = _DummyHandler()
    assert routes_stage01.handle_post_stage01(
        h_st_ok,
        "/api/state",
        {"matter_id": "MAT-20261226-102", "classification": "CLIENT-ISOLATED"},
    ) is True
    assert h_st_ok.status_code == 200
    assert h_st_ok.json_body["isolated"] is True

    # /api/webhook/intake: reject CLIENT_ISOLATED
    h_wh_bad = _DummyHandler()
    assert routes_stage01.handle_post_stage01(
        h_wh_bad,
        "/api/webhook/intake",
        {"matter_id": "MAT-20261226-101", "isolation": "CLIENT_ISOLATED"},
    ) is True
    assert h_wh_bad.status_code == 400
    assert h_wh_bad.json_body["error"] == "invalid_isolation_classification"

    # /api/webhook/intake: accept canonical CLIENT-ISOLATED
    h_wh_ok = _DummyHandler()
    assert routes_stage01.handle_post_stage01(
        h_wh_ok,
        "/api/webhook/intake",
        {"matter_id": "MAT-20261226-101", "isolation": "CLIENT-ISOLATED"},
    ) is True
    assert h_wh_ok.status_code == 200


def test_matters_import_rejects_underscore_and_preserves_whitelabel_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)

    # Row with underscore classification -> rejected with HTTP 400
    h_bad = _DummyHandler()
    assert routes_stage01.handle_post_stage01(
        h_bad,
        "/api/matters/import",
        {
            "rows": [
                {
                    "matter_id": "MAT-20261226-201",
                    "entity": "SpatialOps",
                    "classification": "CLIENT_ISOLATED",
                }
            ]
        },
    ) is True
    assert h_bad.status_code == 400
    assert h_bad.json_body["error_count"] == 1
    assert h_bad.json_body["errors"][0]["error"] == "invalid_isolation_classification"
    assert h_bad.json_body["errors"][0]["allowed"] == ["CLIENT-ISOLATED", "INTERNAL"]

    # Row with underscore in isolated column -> _parse_import_bool rejects
    h_bad_iso = _DummyHandler()
    assert routes_stage01.handle_post_stage01(
        h_bad_iso,
        "/api/matters/import",
        {
            "rows": [
                {
                    "matter_id": "MAT-20261226-202",
                    "entity": "SpatialOps",
                    "isolated": "CLIENT_ISOLATED",
                }
            ]
        },
    ) is True
    assert h_bad_iso.status_code == 400
    assert h_bad_iso.json_body["errors"][0]["error"] == "invalid_isolated"
    assert h_bad_iso.json_body["errors"][0]["allowed"] == ["CLIENT-ISOLATED", "INTERNAL"]

    # FieldIT-WhiteLabel with INTERNAL classification -> still blocked by whitelabel lock
    h_wl_bad = _DummyHandler()
    assert routes_stage01.handle_post_stage01(
        h_wl_bad,
        "/api/matters/import",
        {
            "rows": [
                {
                    "matter_id": "MAT-20261226-203",
                    "entity": "FieldIT-WhiteLabel",
                    "classification": "INTERNAL",
                }
            ]
        },
    ) is True
    assert h_wl_bad.status_code == 400
    assert h_wl_bad.json_body["errors"][0]["error"] == "whitelabel_requires_isolation"

    # Valid canonical rows succeed
    h_ok = _DummyHandler()
    assert routes_stage01.handle_post_stage01(
        h_ok,
        "/api/matters/import",
        {
            "rows": [
                {
                    "matter_id": "MAT-20261226-204",
                    "entity": "SpatialOps",
                    "classification": "CLIENT-ISOLATED",
                },
                {
                    "matter_id": "MAT-20261226-205",
                    "entity": "SpatialOps",
                    "isolation": "INTERNAL",
                },
            ]
        },
    ) is True
    assert h_ok.status_code == 201
    assert h_ok.json_body["imported_count"] == 2
    by_id = {row["matter_id"]: row for row in h_ok.json_body["created"]}
    assert by_id["MAT-20261226-204"]["isolated"] is True
    assert by_id["MAT-20261226-205"]["isolated"] is False


def test_stage03m2_and_stage04_ingress_reject_underscore_classification(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)

    for route in ("/api/stage03m2/invoice", "/api/stage04/commit"):
        for field in ("classification", "isolation"):
            h = _DummyHandler()
            assert routes_stage02c_04.handle_post_stage02c_04(
                h,
                route,
                {"matter_id": "MAT-20261226-301", field: "CLIENT_ISOLATED"},
            ) is True
            assert h.status_code == 400
            assert h.json_body["error"] == "invalid_isolation_classification"
            assert h.json_body["field"] == field
            assert h.json_body["allowed"] == ["CLIENT-ISOLATED", "INTERNAL"]

        # Canonical CLIENT-ISOLATED passes ingress validation (reaches matter lookup -> 404)
        h_can = _DummyHandler()
        assert routes_stage02c_04.handle_post_stage02c_04(
            h_can,
            route,
            {"matter_id": "MAT-20261226-399", "classification": "CLIENT-ISOLATED"},
        ) is True
        assert h_can.status_code == 404
