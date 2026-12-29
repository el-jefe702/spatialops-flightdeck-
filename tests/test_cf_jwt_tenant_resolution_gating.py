"""Regression tests ensuring resolve_request_tenant_id ignores unverified Cf-Access-Jwt-Assertion headers."""

from __future__ import annotations

import base64
import json
import sys
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend import app as backend_app

db = backend_app.db


def _make_unsigned_jwt(payload: dict[str, Any]) -> str:
    header_b64 = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode("utf-8")).rstrip(b"=").decode("ascii")
    payload_b64 = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).rstrip(b"=").decode("ascii")
    return f"{header_b64}.{payload_b64}.invalid"


def _make_admin_principal(auth_method: str) -> backend_app.AuthPrincipal:
    return backend_app.AuthPrincipal(
        user_id=f"admin:{auth_method}",
        tenant_id="spatialops-internal",
        role=db.ROLE_INTERNAL_ADMIN,
        allowed_avenues=db.ALL_AVENUES,
        auth_method=auth_method,
    )


@pytest.mark.parametrize(
    "principal",
    [
        None,
        _make_admin_principal("legacy_api_token"),
        _make_admin_principal("oidc_jwt"),
        _make_admin_principal("telegram_init_data"),
    ],
    ids=["unauthenticated_none", "legacy_api_token", "oidc_jwt_admin", "telegram_admin"],
)
@pytest.mark.parametrize(
    "jwt_payload",
    [
        {"tenant_id": "tenant-spoofed"},
        {"custom": {"tenant_id": "tenant-spoofed-custom"}},
        {"tenant_id": "../evil-tenant"},
        {"custom": {"tenant_id": "INVALID TENANT!"}},
    ],
    ids=["valid_top_level", "valid_custom", "invalid_traversal", "invalid_chars"],
)
def test_resolve_request_tenant_id_ignores_unverified_cf_jwt_for_non_cf_principals(
    principal: backend_app.AuthPrincipal | None,
    jwt_payload: dict[str, Any],
) -> None:
    forged_jwt = _make_unsigned_jwt(jwt_payload)

    # Falls back to X-Tenant-Id header
    ok_hdr, tid_hdr, err_hdr = backend_app.resolve_request_tenant_id(
        {
            "Cf-Access-Jwt-Assertion": forged_jwt,
            "X-Tenant-Id": "tenant-header",
        },
        principal=principal,
        query={"tenant_id": ["tenant-query"]},
    )
    assert (ok_hdr, tid_hdr, err_hdr) == (True, "tenant-header", {})

    # Falls back to ?tenant_id= query parameter when tenant headers are absent
    ok_qs, tid_qs, err_qs = backend_app.resolve_request_tenant_id(
        {"Cf-Access-Jwt-Assertion": forged_jwt},
        principal=principal,
        query={"tenant_id": ["tenant-query"]},
    )
    assert (ok_qs, tid_qs, err_qs) == (True, "tenant-query", {})

    # Falls back to default tenant when neither header nor query param is set
    ok_def, tid_def, err_def = backend_app.resolve_request_tenant_id(
        {"Cf-Access-Jwt-Assertion": forged_jwt},
        principal=principal,
    )
    assert (ok_def, tid_def, err_def) == (True, db.DEFAULT_TENANT_ID, {})


def test_resolve_request_tenant_id_allows_verified_cf_access_jwt_admin_claims() -> None:
    cf_admin = _make_admin_principal("cf_access_jwt")

    jwt_top = _make_unsigned_jwt({"sub": "cf-admin", "tenant_id": "tenant-verified"})
    ok, tid, err = backend_app.resolve_request_tenant_id(
        {
            "Cf-Access-Jwt-Assertion": jwt_top,
            "X-Tenant-Id": "tenant-header",
        },
        principal=cf_admin,
        query={"tenant_id": ["tenant-query"]},
    )
    assert (ok, tid, err) == (True, "tenant-verified", {})

    jwt_custom = _make_unsigned_jwt({"sub": "cf-admin", "custom": {"tenant_id": "tenant-verified-custom"}})
    ok_c, tid_c, err_c = backend_app.resolve_request_tenant_id(
        {
            "Cf-Access-Jwt-Assertion": jwt_custom,
            "X-FlightDeck-Tenant-Id": "tenant-header",
        },
        principal=cf_admin,
    )
    assert (ok_c, tid_c, err_c) == (True, "tenant-verified-custom", {})


@pytest.mark.parametrize("bad_claim", ["../evil", "BAD TENANT!", "-leading-dash"])
def test_resolve_request_tenant_id_verified_cf_access_jwt_invalid_claim_returns_400_error_dict(
    bad_claim: str,
) -> None:
    cf_admin = _make_admin_principal("cf_access_jwt")
    bad_jwt = _make_unsigned_jwt({"sub": "cf-admin", "tenant_id": bad_claim})

    ok, tid, err = backend_app.resolve_request_tenant_id(
        {"Cf-Access-Jwt-Assertion": bad_jwt},
        principal=cf_admin,
    )
    assert ok is False
    assert tid == ""
    assert err["error"] == "invalid_tenant_id"
    assert err["tenant_id"] == bad_claim.strip().lower()


def _http_json(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    raw = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = dict(headers)
    if raw is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=raw,
        headers=req_headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_http_get_put_post_ignore_unverified_cf_jwt_with_api_token_and_bearer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "flightdeck.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIGHTDECK_DB_PATH", str(db_path))
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "verify-inert-admin-token-001")
    monkeypatch.setenv("FLIGHTDECK_DEFAULT_TENANT", "default")
    db.init_db()

    observed_scopes: list[str] = []
    real_tenant_scope = db.tenant_scope

    @contextmanager
    def _recording_tenant_scope(tenant_id: str):
        observed_scopes.append(tenant_id)
        with real_tenant_scope(tenant_id):
            yield

    monkeypatch.setattr(db, "tenant_scope", _recording_tenant_scope)

    server = ThreadingHTTPServer(("127.0.0.1", 0), backend_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        forged_valid = _make_unsigned_jwt({"tenant_id": "tenant-spoofed"})
        forged_invalid = _make_unsigned_jwt({"tenant_id": "../evil"})

        auth_variants = [
            {"X-FlightDeck-Token": "verify-inert-admin-token-001"},
            {"Authorization": "Bearer verify-inert-admin-token-001"},
        ]

        for auth_hdr in auth_variants:
            for forged_jwt in (forged_valid, forged_invalid):
                # GET: ?tenant_id=default must not be overridden or rejected by unverified CF JWT
                observed_scopes.clear()
                status_get, payload_get = _http_json(
                    port,
                    "GET",
                    "/api/stage02/files?tenant_id=default",
                    headers={**auth_hdr, "Cf-Access-Jwt-Assertion": forged_jwt},
                )
                assert status_get == 200
                assert payload_get.get("tenant_id") == "default"
                assert observed_scopes == ["default"]

                # GET: X-Tenant-Id must not be overridden or rejected by unverified CF JWT
                observed_scopes.clear()
                status_get_hdr, payload_get_hdr = _http_json(
                    port,
                    "GET",
                    "/api/stage02/files",
                    headers={
                        **auth_hdr,
                        "X-Tenant-Id": "tenant-header",
                        "Cf-Access-Jwt-Assertion": forged_jwt,
                    },
                )
                assert status_get_hdr == 200
                assert payload_get_hdr.get("tenant_id") == "tenant-header"
                assert observed_scopes == ["tenant-header"]

                # PUT: db.tenant_scope receives gated tenant_id (not spoofed JWT or 400)
                observed_scopes.clear()
                status_put, _ = _http_json(
                    port,
                    "PUT",
                    "/api/nonexistent-scope-probe?tenant_id=tenant-put",
                    headers={**auth_hdr, "Cf-Access-Jwt-Assertion": forged_jwt},
                    body={},
                )
                assert status_put == 404
                assert observed_scopes == ["tenant-put"]

                # POST: db.tenant_scope receives gated tenant_id (not spoofed JWT or 400)
                observed_scopes.clear()
                status_post, _ = _http_json(
                    port,
                    "POST",
                    "/api/nonexistent-scope-probe",
                    headers={
                        **auth_hdr,
                        "X-Tenant-Id": "tenant-post",
                        "Cf-Access-Jwt-Assertion": forged_jwt,
                    },
                    body={},
                )
                assert status_post == 404
                assert observed_scopes == ["tenant-post"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
