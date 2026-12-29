"""Regression tests for per-item matter_id validation and authorization in print-pack batch."""
from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import db
import print_pack
import typst_runner


class _FakeHandler:
    """Minimal HTTP handler stub carrying an authenticated AuthPrincipal."""

    def __init__(
        self,
        principal: db.AuthPrincipal,
        *,
        path: str = "/api/print-pack/batch",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.auth_principal = principal
        self.path = path
        self.headers: dict[str, str] = dict(headers or {})
        self.status_code: int = 0
        self.json_body: Any = None
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = int(code)
        self.json_body = payload
        if send_body:
            self.wfile.write(json.dumps(payload).encode("utf-8"))


def _init_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIGHTDECK_DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(data_dir / "tenant_assets"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_LOGOS_DIR", str(data_dir / "tenant_logos"))
    db.init_db()
    return data_dir


def _install_compile_spy(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Stub typst_runner.compile_typst while letting print_pack write real .meta.json sidecars."""
    captured: list[dict[str, Any]] = []

    def _fake_compile_typst(
        typ_path: str,
        pdf_path: str,
        entity: str,
        **kwargs: Any,
    ) -> typst_runner.TypstCompileResult:
        captured.append(
            {
                "typ_path": typ_path,
                "pdf_path": pdf_path,
                "entity": entity,
                "tenant_id": kwargs.get("tenant_id"),
                "tenant_slug": kwargs.get("tenant_slug"),
            }
        )
        os.makedirs(os.path.dirname(pdf_path), exist_ok=True)
        Path(pdf_path).write_bytes(b"%PDF-1.4 stub")
        return typst_runner.TypstCompileResult(
            typst_version="0.15.1",
            entity=entity,
            exit_code=0,
            pdf_path=pdf_path,
            pdf_bytes=13,
            pdf_sha256="a" * 64,
            warnings=[],
            warning_count=0,
            stderr="",
            stdout="",
            build_log_path=str(kwargs.get("build_log_path") or ""),
            timestamp="2026-12-28T00:00:00Z",
            strict_warnings=bool(kwargs.get("strict_warnings", False)),
        )

    monkeypatch.setattr(typst_runner, "compile_typst", _fake_compile_typst)
    return captured


def _tenant_operator(
    tenant_id: str,
    allowed_avenues: tuple[str, ...] = ("SpatialOps", "it_whitelabel"),
) -> db.AuthPrincipal:
    return db.AuthPrincipal(
        user_id=f"op@{tenant_id}",
        tenant_id=tenant_id,
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=allowed_avenues,
        auth_method="tenant_api_key",
    )


def _seed_matter(tenant_id: str, matter_id: str, entity: str = "SpatialOps") -> None:
    db.create_matter(tenant_id, matter_id, entity=entity, isolated=True)


@pytest.mark.parametrize(
    "bad_matter_id",
    [
        "NOT-A-VALID-MATTER-ID",
        "   NOT-A-VALID-MATTER-ID   ",
        "../MAT-20260401-001",
        12345,
        ["MAT-20260401-001"],
        {"id": "MAT-20260401-001"},
    ],
)
def test_batch_rejects_malformed_item_matter_id_with_400(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bad_matter_id: Any,
) -> None:
    data_dir = _init_env(monkeypatch, tmp_path)
    captured = _install_compile_spy(monkeypatch)
    op_a = _tenant_operator("tenant-a")

    handler = _FakeHandler(op_a, path="/api/print-pack/batch")
    handled = print_pack.handle_post_print_pack(
        handler,
        "/api/print-pack/batch",
        {
            "entity": "SpatialOps",
            "items": [
                {
                    "template": "datasheet",
                    "matter_id": bad_matter_id,
                    "payload": {"title": "Probe"},
                }
            ],
        },
    )

    assert handled is True
    assert handler.status_code == 400
    assert handler.json_body["status"] == "ERROR"
    assert "invalid_matter_id" in handler.json_body["error"]
    assert captured == []
    assert list(data_dir.rglob("*.meta.json")) == []


def test_batch_rejects_cross_tenant_item_matter_id_with_403(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_env(monkeypatch, tmp_path)
    _seed_matter("tenant-a", "MAT-20260401-001", entity="SpatialOps")
    _seed_matter("tenant-b", "MAT-20260401-999", entity="SpatialOps")
    captured = _install_compile_spy(monkeypatch)
    op_a = _tenant_operator("tenant-a")

    handler = _FakeHandler(op_a, path="/api/print-pack/batch")
    handled = print_pack.handle_post_print_pack(
        handler,
        "/api/print-pack/batch",
        {
            "entity": "SpatialOps",
            "items": [
                {
                    "template": "datasheet",
                    "matter_id": "MAT-20260401-999",
                    "payload": {"title": "Cross-Tenant Probe"},
                }
            ],
        },
    )

    assert handled is True
    assert handler.status_code == 403
    assert handler.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"
    assert handler.json_body["matter_id"] == "MAT-20260401-999"
    assert captured == []
    assert list(data_dir.rglob("*.meta.json")) == []


def test_batch_rejects_unknown_item_matter_id_with_404(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_env(monkeypatch, tmp_path)
    captured = _install_compile_spy(monkeypatch)
    op_a = _tenant_operator("tenant-a")

    handler = _FakeHandler(op_a, path="/api/print-pack/batch")
    handled = print_pack.handle_post_print_pack(
        handler,
        "/api/print-pack/batch",
        {
            "entity": "SpatialOps",
            "items": [
                {
                    "template": "datasheet",
                    "matter_id": "MAT-20260401-888",
                    "payload": {"title": "Missing Matter Probe"},
                }
            ],
        },
    )

    assert handled is True
    assert handler.status_code == 404
    assert handler.json_body["error"] == "matter_not_found"
    assert handler.json_body["matter_id"] == "MAT-20260401-888"
    assert captured == []
    assert list(data_dir.rglob("*.meta.json")) == []


def test_batch_allows_authorized_in_tenant_item_matter_id_with_200(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_env(monkeypatch, tmp_path)
    _seed_matter("tenant-a", "MAT-20260401-001", entity="SpatialOps")
    captured = _install_compile_spy(monkeypatch)
    op_a = _tenant_operator("tenant-a")

    handler = _FakeHandler(op_a, path="/api/print-pack/batch")
    handled = print_pack.handle_post_print_pack(
        handler,
        "/api/print-pack/batch",
        {
            "entity": "SpatialOps",
            "items": [
                {
                    "template": "datasheet",
                    "matter_id": "  MAT-20260401-001  ",
                    "payload": {"title": "Authorized Item"},
                }
            ],
        },
    )

    assert handled is True
    assert handler.status_code == 200
    assert handler.json_body["status"] == "PASS"
    assert handler.json_body["count"] == 1
    assert len(captured) == 1

    meta_files = list(data_dir.rglob("*.meta.json"))
    assert len(meta_files) == 1
    meta = json.loads(meta_files[0].read_text(encoding="utf-8"))
    assert meta["matter_id"] == "MAT-20260401-001"
    assert meta["tenant_id"] == "tenant-a"


def test_batch_still_validates_item_matter_id_when_top_level_matter_id_is_set(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_env(monkeypatch, tmp_path)
    _seed_matter("tenant-a", "MAT-20260401-001", entity="SpatialOps")
    _seed_matter("tenant-b", "MAT-20260401-999", entity="SpatialOps")
    captured = _install_compile_spy(monkeypatch)
    op_a = _tenant_operator("tenant-a")

    h_bad = _FakeHandler(op_a, path="/api/print-pack/batch")
    assert print_pack.handle_post_print_pack(
        h_bad,
        "/api/print-pack/batch",
        {
            "entity": "SpatialOps",
            "matter_id": "MAT-20260401-001",
            "items": [
                {
                    "template": "datasheet",
                    "matter_id": "NOT-A-VALID-MATTER-ID",
                    "payload": {"title": "Smuggled Malformed"},
                }
            ],
        },
    ) is True
    assert h_bad.status_code == 400

    h_cross = _FakeHandler(op_a, path="/api/print-pack/batch")
    assert print_pack.handle_post_print_pack(
        h_cross,
        "/api/print-pack/batch",
        {
            "entity": "SpatialOps",
            "matter_id": "MAT-20260401-001",
            "items": [
                {
                    "template": "datasheet",
                    "matter_id": "MAT-20260401-999",
                    "payload": {"title": "Smuggled Cross-Tenant"},
                }
            ],
        },
    ) is True
    assert h_cross.status_code == 403
    assert h_cross.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"
    assert captured == []
    assert list(data_dir.rglob("*.meta.json")) == []


def test_compile_print_pack_batch_defensively_validates_effective_matter_id(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_env(monkeypatch, tmp_path)
    captured = _install_compile_spy(monkeypatch)
    out_dir = str(tmp_path / "batch_out")

    with pytest.raises(ValueError, match="invalid_matter_id"):
        print_pack.compile_print_pack_batch(
            [{"template": "datasheet", "matter_id": "NOT-A-VALID-MATTER-ID", "payload": {}}],
            out_dir,
            tenant_id="tenant-a",
        )

    with pytest.raises(ValueError, match="invalid_matter_id"):
        print_pack.compile_print_pack_batch(
            [{"template": "datasheet", "matter_id": 99999, "payload": {}}],
            out_dir,
            tenant_id="tenant-a",
        )

    with pytest.raises(ValueError, match="invalid_matter_id"):
        print_pack.compile_print_pack_batch(
            [{"template": "datasheet", "payload": {}}],
            out_dir,
            tenant_id="tenant-a",
            matter_id="BAD-TOP-LEVEL-ID",
        )

    assert captured == []

    res = print_pack.compile_print_pack_batch(
        [{"template": "datasheet", "matter_id": "  MAT-20260401-001  ", "payload": {}}],
        out_dir,
        tenant_id="tenant-a",
    )
    assert res["status"] == "PASS"
    assert res["count"] == 1
    meta = json.loads(Path(res["items"][0]["meta_path"]).read_text(encoding="utf-8"))
    assert meta["matter_id"] == "MAT-20260401-001"
