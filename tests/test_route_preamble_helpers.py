"""Targeted unit tests for GET and stage POST route preamble helpers."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import db  # noqa: E402
import request_helpers  # noqa: E402
import routes_get  # noqa: E402
import routes_stage02  # noqa: E402
import routes_stage02c_04  # noqa: E402
import stage_guards  # noqa: E402


class _FakeHandler:
    def __init__(
        self,
        *,
        path: str = "/api/state",
        headers: dict[str, str] | None = None,
        tenant_id: str | None = None,
        principal: db.AuthPrincipal | None = None,
    ) -> None:
        self.path = path
        self.headers = headers or {}
        if tenant_id is not None:
            self.tenant_id = tenant_id
        if principal is not None:
            self.auth_principal = principal
        self.responses: list[tuple[int, Any, bool]] = []

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.responses.append((code, payload, send_body))


def _admin_principal(tenant_id: str = "acme-ops") -> db.AuthPrincipal:
    return db.AuthPrincipal(
        user_id="admin@spatialops",
        tenant_id=tenant_id,
        role=db.ROLE_INTERNAL_ADMIN,
        allowed_avenues=("SpatialOps", "SLCreations", "Defiant Fungi", "it_whitelabel"),
        auth_method="oidc",
    )


def _tenant_operator(tenant_id: str = "tenant-fieldit-acme") -> db.AuthPrincipal:
    return db.AuthPrincipal(
        user_id="op@acme",
        tenant_id=tenant_id,
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("it_whitelabel",),
        auth_method="oidc",
    )


# ---------------------------------------------------------------------------
# Part 1: routes_get._validate_active_matter_id & _load_authorized_matter_state
# ---------------------------------------------------------------------------


def test_validate_active_matter_id_valid_and_invalid_with_send_body() -> None:
    h_ok = _FakeHandler()
    assert routes_get._validate_active_matter_id(h_ok, {"matter_id": "MAT-20260417-001"}, send_body=False) == "MAT-20260417-001"
    assert h_ok.responses == []

    h_bad = _FakeHandler()
    assert routes_get._validate_active_matter_id(h_bad, {"matter_id": "../evil"}, send_body=False) is None
    assert h_bad.responses == [
        (400, {"error": "invalid_matter_id", "matter_id": "../evil"}, False),
    ]


def test_load_authorized_matter_state_propagates_send_body_false_on_all_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Missing tenant -> 400 with send_body=False
    h_no_tenant = _FakeHandler()
    ok, tid, state, extra = routes_get._load_authorized_matter_state(
        h_no_tenant, {}, None, send_body=False
    )
    assert (ok, tid, state, extra) == (False, "", {}, None)
    assert h_no_tenant.responses[0][0] == 400
    assert h_no_tenant.responses[0][2] is False

    # 2. Matter access denied -> 403 with send_body=False
    def _deny_access(handler: Any, mid: str | None, *, send_body: bool = True) -> tuple[bool, str | None]:
        handler._send_json(403, {"error": "forbidden_matter"}, send_body=send_body)
        return False, None

    monkeypatch.setattr(routes_get.db, "check_matter_access", _deny_access)
    h_denied = _FakeHandler()
    ok, _, _, _ = routes_get._load_authorized_matter_state(
        h_denied, {"tenant_id": ["acme-ops"]}, "MAT-20260417-001", send_body=False
    )
    assert ok is False
    assert h_denied.responses == [(403, {"error": "forbidden_matter"}, False)]

    # 3. LookupError from db.get_state -> 404 matter_not_found with send_body=False
    monkeypatch.setattr(
        routes_get.db,
        "check_matter_access",
        lambda handler, mid, send_body=True: (True, mid),
    )

    def _raise_lookup(tenant_id: str, matter_id: str | None) -> dict[str, Any]:
        raise LookupError("missing")

    monkeypatch.setattr(routes_get.db, "get_state", _raise_lookup)
    h_404 = _FakeHandler()
    ok, _, _, _ = routes_get._load_authorized_matter_state(
        h_404, {"tenant_id": ["acme-ops"]}, "MAT-20260417-999", send_body=False
    )
    assert ok is False
    assert h_404.responses == [
        (404, {"error": "matter_not_found", "tenant_id": "acme-ops", "matter_id": "MAT-20260417-999"}, False),
    ]


def test_load_authorized_matter_state_runs_after_load_in_lock_inside_single_state_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        routes_get.db,
        "check_matter_access",
        lambda handler, mid, send_body=True: (True, mid),
    )
    monkeypatch.setattr(
        routes_get.db,
        "get_state",
        lambda tenant_id, matter_id: {"matter_id": "MAT-20260417-001", "entity": "SpatialOps"},
    )

    lock_held_in_callback: list[bool] = []

    def _after_load(tid: str, st: dict[str, Any]) -> tuple[bool, str]:
        # STATE_LOCK is a non-reentrant threading.Lock: locked() must be True here
        lock_held_in_callback.append(routes_get.STATE_LOCK.locked())
        return True, f"{tid}:{st['matter_id']}"

    handler = _FakeHandler()
    ok, tid, state, extra = routes_get._load_authorized_matter_state(
        handler,
        {"tenant_id": ["acme-ops"]},
        "MAT-20260417-001",
        send_body=True,
        after_load_in_lock=_after_load,
    )
    assert ok is True
    assert tid == "acme-ops"
    assert state["matter_id"] == "MAT-20260417-001"
    assert extra == "acme-ops:MAT-20260417-001"
    assert lock_held_in_callback == [True]
    assert routes_get.STATE_LOCK.locked() is False


def test_get_routes_preserve_divergent_empty_matter_responses_and_head_send_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        routes_get.db,
        "check_matter_access",
        lambda handler, mid, send_body=True: (True, mid),
    )
    monkeypatch.setattr(
        routes_get.db,
        "get_state",
        lambda tenant_id, matter_id: {"matter_id": None},
    )
    monkeypatch.setattr(routes_get.db, "get_current_tenant_id", lambda: "acme-ops")

    # /api/stage02/files -> 200 with empty: True
    h_files = _FakeHandler(
        path="/api/stage02/files?tenant_id=acme-ops",
        principal=_admin_principal("acme-ops"),
    )
    routes_get.handle_get(h_files, send_body=False)
    assert len(h_files.responses) == 1
    code, payload, sb = h_files.responses[0]
    assert code == 200
    assert payload["empty"] is True
    assert payload["matter_id"] is None
    assert payload["files"] == []
    assert sb is False

    # /api/stage02/file -> 404 without tenant_id
    h_file = _FakeHandler(
        path="/api/stage02/file?tenant_id=acme-ops&name=test.pdf",
        principal=_admin_principal("acme-ops"),
    )
    routes_get.handle_get(h_file, send_body=False)
    assert h_file.responses == [
        (404, {"error": "no_active_matter"}, False),
    ]

    # /api/stage05/bundle -> 404 WITH tenant_id
    h_bundle = _FakeHandler(
        path="/api/stage05/bundle?tenant_id=acme-ops",
        principal=_admin_principal("acme-ops"),
    )
    routes_get.handle_get(h_bundle, send_body=False)
    assert h_bundle.responses == [
        (404, {"error": "no_active_matter", "tenant_id": "acme-ops"}, False),
    ]


def test_get_stage05_bundle_head_propagates_send_body_false_on_precondition_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        routes_get.db,
        "check_matter_access",
        lambda handler, mid, send_body=True: (True, mid),
    )
    monkeypatch.setattr(
        routes_get.db,
        "get_state",
        lambda tenant_id, matter_id: {"matter_id": "MAT-20260417-001", "stage": "01"},
    )
    monkeypatch.setattr(
        stage_guards,
        "check_route_preconditions",
        lambda route_key, state, matter_id=None: (False, 409, {"error": "stage_guard_blocked", "route": route_key}),
    )

    h_bundle = _FakeHandler(
        path="/api/stage05/bundle?tenant_id=acme-ops",
        principal=_admin_principal("acme-ops"),
    )
    routes_get.handle_get(h_bundle, send_body=False)
    assert h_bundle.responses == [
        (409, {"error": "stage_guard_blocked", "route": "GET /api/stage05/bundle"}, False),
    ]


# ---------------------------------------------------------------------------
# Part 2: request_helpers.prepare_stage_post_request
# ---------------------------------------------------------------------------


def test_prepare_stage_post_request_write_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    def _deny_write(handler: Any) -> bool:
        handler._send_json(403, {"error": "write_forbidden"})
        return False

    monkeypatch.setattr(db, "require_write", _deny_write)
    handler = _FakeHandler()
    ctx = request_helpers.prepare_stage_post_request(
        handler, {"tenant_id": "acme-ops"}, route_key="POST /api/stage02/save"
    )
    assert ctx is None
    assert handler.responses == [(403, {"error": "write_forbidden"}, True)]


def test_prepare_stage_post_request_pre_tenant_check_runs_before_tenant_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(db, "require_write", lambda handler: True)
    seen_bodies: list[dict[str, Any]] = []

    def _pre_check(clean_body: dict[str, Any]) -> bool:
        seen_bodies.append(clean_body)
        handler._send_json(400, {"error": "pre_tenant_failed"})
        return False

    handler = _FakeHandler()
    bypass_key = next(iter(stage_guards.UNTRUSTED_BYPASS_KEYS))
    # Intentionally omit tenant_id to prove pre_tenant_check runs before resolve_tenant_or_400
    ctx = request_helpers.prepare_stage_post_request(
        handler,
        {bypass_key: True, "template": "bad"},
        route_key="POST /api/templates/compile",
        pre_tenant_check=_pre_check,
    )
    assert ctx is None
    assert handler.responses == [(400, {"error": "pre_tenant_failed"}, True)]
    assert len(seen_bodies) == 1
    assert bypass_key not in seen_bodies[0]


def test_prepare_stage_post_request_missing_tenant_returns_400(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(db, "require_write", lambda handler: True)
    handler = _FakeHandler()
    ctx = request_helpers.prepare_stage_post_request(
        handler, {}, route_key="POST /api/stage02/save"
    )
    assert ctx is None
    assert len(handler.responses) == 1
    assert handler.responses[0][0] == 400
    assert handler.responses[0][1]["error"] == "missing_tenant_id"


def test_prepare_stage_post_request_brand_scope_runs_before_matter_id_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(db, "require_write", lambda handler: True)
    handler = _FakeHandler(
        headers={"X-Tenant-Slug": "other-tenant"},
        principal=_tenant_operator("tenant-fieldit-acme"),
    )
    # Invalid matter_id would trigger 400 if validated first; brand scope MUST reject 403 first.
    ctx = request_helpers.prepare_stage_post_request(
        handler,
        {"tenant_id": "tenant-fieldit-acme", "matter_id": "../bad-matter-id"},
        route_key="POST /api/templates/letterhead/compile",
        require_matter_state=False,
        resolve_brand_scope=True,
    )
    assert ctx is None
    assert len(handler.responses) == 1
    assert handler.responses[0][0] == 403
    assert handler.responses[0][1]["error"] == "FORBIDDEN_TENANT_SCOPE"


def test_prepare_stage_post_request_post_tenant_check_and_invalid_optional_matter_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(db, "require_write", lambda handler: True)

    h_post = _FakeHandler()
    ctx = request_helpers.prepare_stage_post_request(
        h_post,
        {"tenant_id": "acme-ops"},
        route_key="POST /api/stage02/save",
        post_tenant_check=lambda _b, _t: (h_post._send_json(418, {"error": "post_tenant"}), False)[1],
    )
    assert ctx is None
    assert h_post.responses == [(418, {"error": "post_tenant"}, True)]

    h_mid = _FakeHandler()
    ctx2 = request_helpers.prepare_stage_post_request(
        h_mid,
        {"tenant_id": "acme-ops", "matter_id": "../invalid"},
        route_key="POST /api/stage02/save",
    )
    assert ctx2 is None
    assert h_mid.responses == [
        (400, {"error": "invalid_matter_id", "matter_id": "../invalid"}, True),
    ]


def test_prepare_stage_post_request_unscoped_letterhead_skips_matter_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(db, "require_write", lambda handler: True)

    def _must_not_be_called(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Matter access/state lock must be skipped for unscoped letterhead")

    monkeypatch.setattr(db, "check_matter_access", _must_not_be_called)
    monkeypatch.setattr(db, "get_state", _must_not_be_called)

    handler = _FakeHandler(
        headers={"X-Tenant-Slug": "acme"},
        principal=_tenant_operator("tenant-fieldit-acme"),
    )
    ctx = request_helpers.prepare_stage_post_request(
        handler,
        {"tenant_id": "tenant-fieldit-acme"},
        route_key="POST /api/templates/letterhead/compile",
        require_matter_state=False,
        resolve_brand_scope=True,
    )
    assert ctx is not None
    assert ctx.matter_scoped is False
    assert ctx.tenant_id == "tenant-fieldit-acme"
    assert ctx.matter_id == ""
    assert ctx.state == {}
    assert ctx.revision is None
    assert ctx.tenant_slug == "acme"
    assert ctx.brand_tenant_id == "tenant-fieldit-acme"
    assert handler.responses == []


def test_prepare_stage_post_request_matter_access_avenue_lookup_validation_and_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(db, "require_write", lambda handler: True)

    # 1. check_matter_access denied -> 403
    def _deny_matter(handler: Any, req_mid: str | None) -> tuple[bool, str | None]:
        handler._send_json(403, {"error": "matter_forbidden"})
        return False, None

    monkeypatch.setattr(db, "check_matter_access", _deny_matter)
    h1 = _FakeHandler()
    assert (
        request_helpers.prepare_stage_post_request(
            h1, {"tenant_id": "acme-ops"}, route_key="POST /api/stage02/save"
        )
        is None
    )
    assert h1.responses == [(403, {"error": "matter_forbidden"}, True)]

    # 2. require_avenue_access denied -> 403
    monkeypatch.setattr(db, "check_matter_access", lambda handler, req_mid: (True, req_mid))

    def _deny_avenue(handler: Any, entity: str) -> bool:
        handler._send_json(403, {"error": "avenue_forbidden", "entity": entity})
        return False

    monkeypatch.setattr(db, "require_avenue_access", _deny_avenue)
    h2 = _FakeHandler()
    assert (
        request_helpers.prepare_stage_post_request(
            h2,
            {"tenant_id": "acme-ops", "entity": "SpatialOps"},
            route_key="POST /api/stage02c/compile",
            check_avenue_access=True,
        )
        is None
    )
    assert h2.responses == [(403, {"error": "avenue_forbidden", "entity": "SpatialOps"}, True)]

    # 3. LookupError -> 404 matter_not_found
    monkeypatch.setattr(db, "require_avenue_access", lambda handler, entity: True)
    monkeypatch.setattr(
        db, "get_state", lambda tid, mid: (_ for _ in ()).throw(LookupError("missing"))
    )
    h3 = _FakeHandler()
    assert (
        request_helpers.prepare_stage_post_request(
            h3,
            {"tenant_id": "acme-ops", "matter_id": "MAT-20260417-404"},
            route_key="POST /api/stage02/save",
        )
        is None
    )
    assert h3.responses == [
        (404, {"error": "matter_not_found", "tenant_id": "acme-ops", "matter_id": "MAT-20260417-404"}, True),
    ]

    # 4. Invalid active state["matter_id"] -> 400
    monkeypatch.setattr(db, "get_state", lambda tid, mid: {"matter_id": "../bad"})
    h4 = _FakeHandler()
    assert (
        request_helpers.prepare_stage_post_request(
            h4, {"tenant_id": "acme-ops"}, route_key="POST /api/stage02/save"
        )
        is None
    )
    assert h4.responses == [(400, {"error": "invalid_matter_id", "matter_id": "../bad"}, True)]

    # 5. Invalid state["revision"] when validate_state_revision=True -> 400
    monkeypatch.setattr(
        db, "get_state", lambda tid, mid: {"matter_id": "MAT-20260417-001", "revision": "bad-rev"}
    )
    h5 = _FakeHandler()
    assert (
        request_helpers.prepare_stage_post_request(
            h5,
            {"tenant_id": "acme-ops"},
            route_key="POST /api/stage02c/compile",
            validate_state_revision=True,
        )
        is None
    )
    assert h5.responses == [(400, {"error": "invalid_revision", "revision": "bad-rev"}, True)]

    # 6. Precondition failure -> guard_code, guard_err
    monkeypatch.setattr(
        db, "get_state", lambda tid, mid: {"matter_id": "MAT-20260417-001", "revision": "v1.1"}
    )
    monkeypatch.setattr(
        stage_guards,
        "check_route_preconditions",
        lambda route_key, st, matter_id=None: (False, 409, {"error": "precondition_failed", "route": route_key}),
    )
    h6 = _FakeHandler()
    assert (
        request_helpers.prepare_stage_post_request(
            h6,
            {"tenant_id": "acme-ops"},
            route_key="POST /api/stage02/save",
            validate_state_revision=True,
        )
        is None
    )
    assert h6.responses == [
        (409, {"error": "precondition_failed", "route": "POST /api/stage02/save"}, True),
    ]

    # 7. in_lock_check failure (verifying STATE_LOCK is held)
    monkeypatch.setattr(
        stage_guards,
        "check_route_preconditions",
        lambda route_key, st, matter_id=None: (True, 200, {}),
    )
    lock_states: list[bool] = []
    h7 = _FakeHandler()

    def _fail_in_lock(st: dict[str, Any], mid: str, clean_body: dict[str, Any]) -> bool:
        lock_states.append(db.STATE_LOCK.locked())
        h7._send_json(403, {"error": "cad_rbac_denied", "matter_id": mid})
        return False

    assert (
        request_helpers.prepare_stage_post_request(
            h7,
            {"tenant_id": "acme-ops"},
            route_key="POST /api/stage02/generate",
            validate_state_revision=True,
            in_lock_check=_fail_in_lock,
        )
        is None
    )
    assert lock_states == [True]
    assert db.STATE_LOCK.locked() is False
    assert h7.responses == [(403, {"error": "cad_rbac_denied", "matter_id": "MAT-20260417-001"}, True)]

    # 8. Happy path returns frozen StagePostContext
    h8 = _FakeHandler()
    ctx = request_helpers.prepare_stage_post_request(
        h8,
        {"tenant_id": "acme-ops", "entity": "SpatialOps"},
        route_key="POST /api/stage02c/compile",
        check_avenue_access=True,
        validate_state_revision=True,
    )
    assert ctx is not None
    assert ctx.tenant_id == "acme-ops"
    assert ctx.matter_id == "MAT-20260417-001"
    assert ctx.revision == "v1.1"
    assert ctx.matter_scoped is True
    assert h8.responses == []


def test_stage02_delete_preserves_save_route_key_and_brand_helper_422(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(db, "require_write", lambda handler: True)
    monkeypatch.setattr(db, "check_matter_access", lambda handler, req_mid: (True, req_mid))
    monkeypatch.setattr(
        db, "get_state", lambda tid, mid: {"matter_id": "MAT-20260417-001", "revision": "v1.1"}
    )
    captured_route_keys: list[str] = []

    def _capture_preconditions(route_key: str, st: dict[str, Any], matter_id: str | None = None) -> tuple[bool, int, dict[str, Any]]:
        captured_route_keys.append(route_key)
        return False, 409, {"error": "blocked", "route_key": route_key}

    monkeypatch.setattr(stage_guards, "check_route_preconditions", _capture_preconditions)

    h_del = _FakeHandler(principal=_admin_principal("acme-ops"))
    handled = routes_stage02.handle_post_stage02(
        h_del, "/api/stage02/delete", {"tenant_id": "acme-ops", "name": "notes.md"}
    )
    assert handled is True
    assert captured_route_keys == ["POST /api/stage02/save"]

    # _resolve_stage02_brand returns 422 invalid_brand on unknown entity
    h_brand = _FakeHandler(principal=_admin_principal("acme-ops"))
    ok, _, _, _, brand = routes_stage02._resolve_stage02_brand(h_brand, {}, "nonexistent_entity_xyz")
    assert ok is False
    assert brand is None
    assert len(h_brand.responses) == 1
    assert h_brand.responses[0][0] == 422
    assert h_brand.responses[0][1]["status"] == "ERROR"
    assert h_brand.responses[0][1]["error"] == "invalid_brand"


def test_letterhead_route_rejects_mismatched_scope_before_matter_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(db, "require_write", lambda handler: True)
    handler = _FakeHandler(
        headers={"X-Tenant-Slug": "other-tenant"},
        principal=_tenant_operator("tenant-fieldit-acme"),
    )
    handled = routes_stage02c_04.handle_post_stage02c_04(
        handler,
        "/api/templates/letterhead/compile",
        {"tenant_id": "tenant-fieldit-acme", "matter_id": "../invalid"},
    )
    assert handled is True
    assert len(handler.responses) == 1
    assert handler.responses[0][0] == 403
    assert handler.responses[0][1]["error"] == "FORBIDDEN_TENANT_SCOPE"
