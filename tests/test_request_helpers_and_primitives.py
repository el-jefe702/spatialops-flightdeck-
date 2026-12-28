"""Unit tests for shared backend.request_helpers and promoted db/auth primitives."""
from __future__ import annotations

import base64
import datetime as dt
import email.message
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import auth  # noqa: E402
import db  # noqa: E402
import doc_helpers  # noqa: E402
import request_helpers  # noqa: E402


class _FakeHandler:
    def __init__(
        self,
        *,
        headers: dict[str, str] | None = None,
        path: str = "/api/test",
        tenant_id: str | None = None,
        principal: db.AuthPrincipal | None = None,
    ) -> None:
        self.headers = headers
        self.path = path
        if tenant_id is not None:
            self.tenant_id = tenant_id
        if principal is not None:
            self.auth_principal = principal
        self.responses: list[tuple[int, Any, bool]] = []

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.responses.append((code, payload, send_body))


class _TwoArgSendJsonHandler:
    """Fake handler whose _send_json accepts only (code, payload), matching legacy test stubs."""

    def __init__(self, *, headers: dict[str, str] | None = None) -> None:
        self.headers = headers or {}
        self.path = "/api/test"
        self.responses: list[tuple[int, Any]] = []

    def _send_json(self, code: int, payload: Any) -> None:
        self.responses.append((code, payload))


# ---------------------------------------------------------------------------
# request_helpers.validate_optional_matter_id
# ---------------------------------------------------------------------------


def test_validate_optional_matter_id_omitted_or_blank() -> None:
    handler = _FakeHandler()
    assert request_helpers.validate_optional_matter_id(handler, {}) == (True, None)
    assert request_helpers.validate_optional_matter_id(handler, {"matter_id": None}) == (True, None)
    assert request_helpers.validate_optional_matter_id(handler, {"matter_id": "   "}) == (True, None)
    assert handler.responses == []


def test_validate_optional_matter_id_valid() -> None:
    handler = _FakeHandler()
    ok, mid = request_helpers.validate_optional_matter_id(handler, {"matter_id": "  MAT-20260417-001  "})
    assert ok is True
    assert mid == "MAT-20260417-001"
    assert handler.responses == []


def test_validate_optional_matter_id_invalid_sends_400() -> None:
    handler = _FakeHandler()
    ok, mid = request_helpers.validate_optional_matter_id(handler, {"matter_id": "../bad-id"})
    assert ok is False
    assert mid is None
    assert handler.responses == [
        (400, {"error": "invalid_matter_id", "matter_id": "../bad-id"}, True),
    ]


# ---------------------------------------------------------------------------
# request_helpers.resolve_tenant_or_400
# ---------------------------------------------------------------------------


def test_resolve_tenant_or_400_from_query_and_body() -> None:
    handler = _FakeHandler()
    assert request_helpers.resolve_tenant_or_400(handler, query={"tenant_id": ["acme-ops"]}) == "acme-ops"
    assert request_helpers.resolve_tenant_or_400(handler, body={"tenant_id": "beta-ops"}) == "beta-ops"
    assert handler.responses == []


def test_resolve_tenant_or_400_missing_sends_400_and_respects_send_body() -> None:
    handler = _FakeHandler()
    tid = request_helpers.resolve_tenant_or_400(handler, query={}, send_body=False)
    assert tid is None
    assert handler.responses == [
        (400, {"error": "missing_tenant_id", "message": "missing_tenant_id"}, False),
    ]


def test_resolve_tenant_or_400_invalid_and_mismatch_send_400() -> None:
    h_invalid = _FakeHandler()
    assert request_helpers.resolve_tenant_or_400(h_invalid, body={"tenant_id": "../evil"}) is None
    assert len(h_invalid.responses) == 1
    code, payload, send_body = h_invalid.responses[0]
    assert code == 400
    assert payload["error"] == "invalid_tenant_id"
    assert "invalid_tenant_id" in payload["message"]
    assert send_body is True

    h_mismatch = _FakeHandler(headers={"X-Tenant-Id": "acme-ops"})
    assert request_helpers.resolve_tenant_or_400(h_mismatch, body={"tenant_id": "other-ops"}) is None
    assert h_mismatch.responses == [
        (400, {"error": "tenant_id_mismatch", "message": "tenant_id_mismatch"}, True),
    ]


def test_resolve_tenant_or_400_compatible_with_two_arg_send_json_stub() -> None:
    handler = _TwoArgSendJsonHandler()
    assert request_helpers.resolve_tenant_or_400(handler, body={}) is None
    assert handler.responses == [
        (400, {"error": "missing_tenant_id", "message": "missing_tenant_id"}),
    ]


# ---------------------------------------------------------------------------
# request_helpers.request_tenant_slug
# ---------------------------------------------------------------------------


def test_request_tenant_slug_case_insensitive_and_normalized() -> None:
    assert request_helpers.request_tenant_slug(_FakeHandler(headers=None)) is None
    assert request_helpers.request_tenant_slug(_FakeHandler(headers={})) is None
    assert request_helpers.request_tenant_slug(_FakeHandler(headers={"X-Tenant-Slug": "   "})) is None
    assert request_helpers.request_tenant_slug(_FakeHandler(headers={"X-Tenant-Slug": "  Apex-Field  "})) == "apex-field"
    assert request_helpers.request_tenant_slug(_FakeHandler(headers={"x-tenant-slug": "Partner-One"})) == "partner-one"


# ---------------------------------------------------------------------------
# request_helpers FieldIT canonical slug matching & resolve_brand_tenant_scope
# ---------------------------------------------------------------------------


def test_extract_canonical_tenant_slug_and_matches_principal_tenant_slug() -> None:
    assert request_helpers.extract_canonical_tenant_slug("tenant-fieldit-acme") == "acme"
    assert request_helpers.extract_canonical_tenant_slug("  TENANT-FIELDIT-ACME-OPS  ") == "acme-ops"

    # Reject missing prefix, arbitrary prefixes, empty remainder, and invalid/reserved slugs
    for raw in (
        None,
        "",
        "acme",
        "tenant-fieldit-",
        "tenant-other-acme",
        "fieldit-acme",
        "tenant-fieldit-admin",
        "tenant-fieldit-www",
        "tenant-fieldit-spatialops",
        "tenant-fieldit-slcreations",
        "tenant-fieldit-defiant",
        "tenant-fieldit-../etc",
        "tenant-fieldit-BAD_SLUG!",
    ):
        assert request_helpers.extract_canonical_tenant_slug(raw) is None, f"Expected None for {raw!r}"

    # Slug matching accepts exact match or validated tenant-fieldit- canonical slug only
    assert request_helpers.matches_principal_tenant_slug("acme", "tenant-fieldit-acme") is True
    assert request_helpers.matches_principal_tenant_slug("ACME", "tenant-fieldit-acme") is True
    assert request_helpers.matches_principal_tenant_slug("tenant-fieldit-acme", "tenant-fieldit-acme") is True
    assert request_helpers.matches_principal_tenant_slug("acme", "acme") is True

    # Fail closed on cross-tenant, arbitrary prefix, invalid/reserved slug, and empty values
    assert request_helpers.matches_principal_tenant_slug("beta", "tenant-fieldit-acme") is False
    assert request_helpers.matches_principal_tenant_slug("tenant-fieldit-beta", "tenant-fieldit-acme") is False
    assert request_helpers.matches_principal_tenant_slug("acme", "tenant-other-acme") is False
    assert request_helpers.matches_principal_tenant_slug("admin", "tenant-fieldit-admin") is False
    assert request_helpers.matches_principal_tenant_slug("spatialops", "tenant-fieldit-spatialops") is False
    assert request_helpers.matches_principal_tenant_slug("tenant-fieldit-acme", "acme") is False
    assert request_helpers.matches_principal_tenant_slug("", "tenant-fieldit-acme") is False
    assert request_helpers.matches_principal_tenant_slug("acme", "") is False


def test_resolve_brand_tenant_scope_fieldit_prefixed_principal() -> None:
    prefixed_principal = db.AuthPrincipal(
        user_id="op@acme",
        tenant_id="tenant-fieldit-acme",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("it_whitelabel",),
        auth_method="oidc",
    )

    # Bare X-Tenant-Slug: acme matches tenant-fieldit-acme and derives canonical slug
    h_ok = _FakeHandler(headers={"X-Tenant-Slug": "acme"}, principal=prefixed_principal)
    assert request_helpers.resolve_brand_tenant_scope(h_ok, {}) == (True, "acme", "tenant-fieldit-acme")
    assert h_ok.responses == []

    # Exact prefixed slug also matches
    h_exact = _FakeHandler(headers={"X-Tenant-Slug": "tenant-fieldit-acme"}, principal=prefixed_principal)
    assert request_helpers.resolve_brand_tenant_scope(h_exact, {}) == (
        True,
        "tenant-fieldit-acme",
        "tenant-fieldit-acme",
    )

    # Cross-tenant X-Tenant-Slug rejected with HTTP 403 FORBIDDEN_TENANT_SCOPE
    h_cross = _FakeHandler(headers={"X-Tenant-Slug": "beta"}, principal=prefixed_principal)
    assert request_helpers.resolve_brand_tenant_scope(h_cross, {}) == (False, None, None)
    assert h_cross.responses[0][0] == 403
    assert h_cross.responses[0][1]["error"] == "FORBIDDEN_TENANT_SCOPE"

    # Spoofed X-Tenant-Id: acme (bare slug in tenant_id slot) rejected with HTTP 403
    h_spoof_tid = _FakeHandler(
        headers={"X-Tenant-Slug": "acme", "X-Tenant-Id": "acme"},
        principal=prefixed_principal,
    )
    assert request_helpers.resolve_brand_tenant_scope(h_spoof_tid, {}) == (False, None, None)
    assert h_spoof_tid.responses[0][0] == 403
    assert h_spoof_tid.responses[0][1]["error"] == "FORBIDDEN_TENANT_SCOPE"

    # Arbitrary prefix principal rejects bare slug with HTTP 403
    other_prefix_principal = db.AuthPrincipal(
        user_id="op@other",
        tenant_id="tenant-other-acme",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("it_whitelabel",),
        auth_method="oidc",
    )
    h_other_prefix = _FakeHandler(headers={"X-Tenant-Slug": "acme"}, principal=other_prefix_principal)
    assert request_helpers.resolve_brand_tenant_scope(h_other_prefix, {}) == (False, None, None)
    assert h_other_prefix.responses[0][0] == 403
    assert h_other_prefix.responses[0][1]["error"] == "FORBIDDEN_TENANT_SCOPE"

    # Reserved/invalid canonical slug rejects bare slug with HTTP 403
    reserved_principal = db.AuthPrincipal(
        user_id="op@admin",
        tenant_id="tenant-fieldit-admin",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("it_whitelabel",),
        auth_method="oidc",
    )
    h_reserved = _FakeHandler(headers={"X-Tenant-Slug": "admin"}, principal=reserved_principal)
    assert request_helpers.resolve_brand_tenant_scope(h_reserved, {}) == (False, None, None)
    assert h_reserved.responses[0][0] == 403
    assert h_reserved.responses[0][1]["error"] == "FORBIDDEN_TENANT_SCOPE"


# ---------------------------------------------------------------------------
# db.get_header_ci
# ---------------------------------------------------------------------------


def test_db_get_header_ci_dict_http_message_and_none() -> None:
    assert db.get_header_ci(None, "X-Tenant-Id") == ""
    assert db.get_header_ci({"x-tenant-id": "  acme-01  "}, "X-Tenant-Id") == "acme-01"
    assert db.get_header_ci({"X-TENANT-ID": "acme-02"}, "x-tenant-id") == "acme-02"
    assert db.get_header_ci({"Other": "val"}, "X-Tenant-Id") == ""

    msg = email.message.Message()
    msg["X-Custom-Header"] = "  hello-world  "
    assert db.get_header_ci(msg, "x-custom-header") == "hello-world"


# ---------------------------------------------------------------------------
# db.parse_iso_utc
# ---------------------------------------------------------------------------


def test_db_parse_iso_utc_valid_and_invalid() -> None:
    assert db.parse_iso_utc(None) is None
    assert db.parse_iso_utc("") is None
    assert db.parse_iso_utc("   ") is None
    assert db.parse_iso_utc("not-a-timestamp") is None
    assert db.parse_iso_utc(12345) is None

    z_dt = db.parse_iso_utc("2026-04-17T12:30:45Z")
    assert z_dt == dt.datetime(2026, 4, 17, 12, 30, 45, tzinfo=dt.UTC)

    naive_dt = db.parse_iso_utc("2026-04-17T12:30:45")
    assert naive_dt == dt.datetime(2026, 4, 17, 12, 30, 45, tzinfo=dt.UTC)

    offset_dt = db.parse_iso_utc("2026-04-17T14:30:45+02:00")
    assert offset_dt == dt.datetime(2026, 4, 17, 12, 30, 45, tzinfo=dt.UTC)


# ---------------------------------------------------------------------------
# auth.b64url_decode
# ---------------------------------------------------------------------------


def test_auth_b64url_decode_unpadded_and_padded() -> None:
    raw = b'{"alg":"RS256","sub":"user-123"}\xff\xfe'
    unpadded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    assert auth.b64url_decode(unpadded) == raw
    padded = base64.urlsafe_b64encode(raw).decode("ascii")
    assert auth.b64url_decode(padded) == raw


# ---------------------------------------------------------------------------
# doc_helpers.validate_matter_id delegation
# ---------------------------------------------------------------------------


def test_doc_helpers_validate_matter_id_delegates_to_db() -> None:
    assert doc_helpers.validate_matter_id("  MAT-20260417-009 ") == "MAT-20260417-009"
    with pytest.raises(ValueError, match="invalid_matter_id"):
        doc_helpers.validate_matter_id("bad-matter")
    with pytest.raises(ValueError, match="invalid_matter_id"):
        doc_helpers.validate_matter_id(None)
