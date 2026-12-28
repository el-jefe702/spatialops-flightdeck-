"""Focused unit tests for PR #4 security hardening & isolation fixes."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import socket
import sys
import types
import urllib.error
import urllib.parse
import urllib.request
import zipfile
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
import doc_helpers  # noqa: E402
from backend import app as flightdeck_app  # noqa: E402
from backend import colab_cad_client  # noqa: E402
from backend import routes_get  # noqa: E402
from backend import routes_stage01  # noqa: E402
from backend import routes_stage02  # noqa: E402
from backend import routes_stage02c_04  # noqa: E402


def _load_mcp_cad_server() -> Any:
    if "mcp" not in sys.modules:
        mcp_pkg = types.ModuleType("mcp")
        server_pkg = types.ModuleType("mcp.server")
        fastmcp_pkg = types.ModuleType("mcp.server.fastmcp")

        class _DummyFastMCP:
            def __init__(self, name: str):
                self.name = name

            def tool(self):
                return lambda fn: fn

            def run(self, transport: str = "stdio"):
                return None

        fastmcp_pkg.FastMCP = _DummyFastMCP
        sys.modules.update(
            {"mcp": mcp_pkg, "mcp.server": server_pkg, "mcp.server.fastmcp": fastmcp_pkg}
        )
    spec = importlib.util.spec_from_file_location(
        "flightdeck_mcp_cad_server_pr4", REPO_ROOT / "mcp" / "mcp_cad_server.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mcp_cad_server = _load_mcp_cad_server()


class _DummyHandler:
    def __init__(self, path: str = "") -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
        self.status_code: int = 0
        self.headers_out: dict[str, str] = {}
        self.json_body: Any = None
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, k: str, v: str) -> None:
        self.headers_out[k] = v

    def end_headers(self) -> None:
        pass

    def _ollama_generate(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
        return "", "fallback"

    def _generate_nickname(self, content: str) -> tuple[str, str]:
        return "Test Rig", "preset"


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.init_db()
    db.seed_demo_matter()
    return data_dir


# ---------------------------------------------------------------------------
# 1. Path traversal & canonical MAT-YYYYMMDD-NNN + revision containment
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_mid",
    [
        "../etc/passwd",
        "MAT-20261216-01",
        "MAT-20261216-0001",
        "MAT-2026121-001",
        "MAT-HARD-FAIL",
        "MAT-20261216-001/../../evil",
        "MAT-20261216-001\\evil",
        "db",
    ],
)
def test_canonical_matter_id_rejected_across_stage_handlers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad_mid: str
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)

    # doc_helpers
    with pytest.raises(ValueError):
        doc_helpers.matter_dir("internal", bad_mid)
    with pytest.raises(ValueError):
        doc_helpers.list_matter_files("internal", bad_mid)

    # Stage 01 handlers
    for route, payload in (
        ("/api/matters", {"matter_id": bad_mid}),
        ("/api/matter/fail_hard", {"matter_id": bad_mid, "reason": "boom"}),
        ("/api/matter/remove", {"matter_id": bad_mid}),
        ("/api/state", {"matter_id": bad_mid, "nickname": "x"}),
    ):
        h = _DummyHandler(route)
        routes_stage01.handle_post_stage01(h, route, payload)
        assert h.status_code == 400, f"Expected 400 for {route} with {bad_mid!r}"
        assert h.json_body["error"] == "invalid_matter_id"

    # Stage 02 handlers
    for route, payload in (
        ("/api/stage02/generate", {"matter_id": bad_mid, "kind": "spec"}),
        ("/api/stage02/revise", {"matter_id": bad_mid, "feedback": "taller"}),
        ("/api/stage02/save", {"matter_id": bad_mid, "name": "ok.md", "content": "hi"}),
    ):
        h = _DummyHandler(route)
        routes_stage02.handle_post_stage02(h, route, payload)
        assert h.status_code == 400, f"Expected 400 for {route} with {bad_mid!r}"
        assert h.json_body["error"] == "invalid_matter_id"

    # Stage 02c-04 handlers
    for route in ("/api/stage02c/compile", "/api/stage03m2/invoice", "/api/stage04/commit"):
        h = _DummyHandler(route)
        routes_stage02c_04.handle_post_stage02c_04(h, route, {"matter_id": bad_mid})
        assert h.status_code == 400, f"Expected 400 for {route} with {bad_mid!r}"
        assert h.json_body["error"] == "invalid_matter_id"

    # GET handler
    h_get = _DummyHandler(f"/api/stage02/files?matter_id={urllib.parse.quote(bad_mid)}")
    routes_get.handle_get(h_get)
    assert h_get.status_code == 400
    assert h_get.json_body["error"] == "invalid_matter_id"

    # Ensure no traversal artifacts were created outside data_dir
    assert not (tmp_path / "lessons").exists()
    assert not (data_dir / "lessons").exists()


@pytest.mark.parametrize(
    "bad_rev",
    [
        "../../etc/cron.d/pwn",
        "v1.1/../../escape",
        "v1..2",
        "v1.1\\evil",
        'v1.1"\r\nX-Injected: 1',
        ".hidden",
        "",
    ],
)
def test_invalid_revision_rejected_before_filesystem_ops(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad_rev: str
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = db.get_state("internal")["matter_id"]

    # POST /api/state rejects invalid revision
    h_state = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h_state, "/api/state", {"matter_id": mid, "revision": bad_rev})
    assert h_state.status_code == 400
    assert h_state.json_body["error"] == "invalid_revision"

    # handle_reinject rejects invalid revision
    if bad_rev != "":
        code, res = flightdeck_app.handle_reinject(
            mid, {"matter_id": mid, "revision": bad_rev}, tenant_id="internal"
        )
        assert code == 400
        assert res["error"] == "invalid_revision"

    # Even if a corrupted revision exists directly in SQLite, Stage 02 / 02c / 03-m2 / 04 reject with 400
    with db.get_conn() as conn:
        conn.execute("UPDATE matters SET revision = ? WHERE matter_id = ?", (bad_rev, mid))

    h_gen = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(h_gen, "/api/stage02/generate", {"matter_id": mid, "kind": "spec"})
    assert h_gen.status_code == 400
    assert h_gen.json_body["error"] == "invalid_revision"

    for route in ("/api/stage02c/compile", "/api/stage03m2/invoice", "/api/stage04/commit"):
        h = _DummyHandler(route)
        routes_stage02c_04.handle_post_stage02c_04(h, route, {"matter_id": mid})
        assert h.status_code == 400
        assert h.json_body["error"] == "invalid_revision"


def test_realpath_containment_blocks_symlink_escape(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("TOP_SECRET", encoding="utf-8")

    mid = db.get_state("internal")["matter_id"]
    mdir = Path(doc_helpers.matter_dir("internal", mid))
    escape_link = mdir / "escape.txt"
    escape_link.symlink_to(outside_secret)

    # ensure_within_data_dir directly raises ValueError
    with pytest.raises(ValueError, match="path_outside_data_dir"):
        doc_helpers.ensure_within_data_dir(str(escape_link), base_dir=str(mdir))

    # /api/stage02/file must not serve symlinked outside file
    h = _DummyHandler(f"/api/stage02/file?matter_id={mid}&name=escape.txt")
    routes_get.handle_get(h)
    assert h.status_code == 404


# ---------------------------------------------------------------------------
# 2. Block SQLite .db disclosure & cross-matter substring matching
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "db_filename",
    [
        "flightdeck.db",
        "flightdeck.db-wal",
        "flightdeck.db-shm",
        "backup.sqlite",
        "backup.sqlite3",
        "state.wal",
        "state.shm",
        "MAT-20261216-001_leak.db",
        "MAT-20261216-001_leak.sqlite3",
    ],
)
def test_stage02_file_blocks_sqlite_and_db_extensions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, db_filename: str
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    mid = db.get_state("internal")["matter_id"]
    mdir = Path(doc_helpers.matter_dir("internal", mid))
    if not db_filename.startswith("flightdeck.db"):
        (data_dir / db_filename).write_bytes(b"SQLite format 3\x00")
    (mdir / db_filename).write_bytes(b"SQLite format 3\x00")

    h = _DummyHandler(f"/api/stage02/file?matter_id={mid}&name={urllib.parse.quote(db_filename)}")
    routes_get.handle_get(h)
    assert h.status_code == 403
    assert h.json_body["error"] == "forbidden_file_type"

    # Also never listed by list_matter_files
    listed_names = [f["name"] for f in doc_helpers.list_matter_files("internal", mid)]
    assert db_filename not in listed_names


def test_exact_matter_lookup_blocks_cross_matter_substring_disclosure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid_a = "MAT-20261216-001"
    mid_b = "MAT-20261216-002"
    db.create_matter("internal", mid_b, entity="SLCreations", isolated=True)
    tenant_root = Path(doc_helpers.tenant_dir("internal"))
    tenant_root.mkdir(parents=True, exist_ok=True)

    # Root-level file belonging to matter A whose filename happens to mention matter B as a substring
    cross_file = f"{mid_a}_ref_{mid_b}_Deliverable_v1.1.pdf"
    own_file_b = f"{mid_b}_Deliverable_v1.1.pdf"
    inv_file_b = f"INV-{mid_b}_v1.1.pdf"
    own_b_bytes = b"%PDF-1.4 matter B own"
    inv_b_bytes = b"%PDF-1.4 matter B invoice"
    (tenant_root / cross_file).write_bytes(b"%PDF-1.4 matter A secret")
    (tenant_root / own_file_b).write_bytes(own_b_bytes)
    (tenant_root / f"{own_file_b[:-4]}.meta.json").write_text(
        json.dumps(
            {
                "tenant_id": "internal",
                "matter_id": mid_b,
                "stage": "02c",
                "brand": "slcreations",
                "pdf_file": own_file_b,
                "pdf_bytes": len(own_b_bytes),
                "pdf_sha256": hashlib.sha256(own_b_bytes).hexdigest(),
                "typst_version": "typst 0.15.1",
            }
        ),
        encoding="utf-8",
    )
    (tenant_root / inv_file_b).write_bytes(inv_b_bytes)
    (tenant_root / f"{inv_file_b}.meta.json").write_text(
        json.dumps(
            {
                "tenant_id": "internal",
                "matter_id": mid_b,
                "brand": "slcreations",
                "pdf": inv_file_b,
                "pdf_bytes": len(inv_b_bytes),
                "pdf_sha256": hashlib.sha256(inv_b_bytes).hexdigest(),
                "typst_version": "typst 0.15.1",
            }
        ),
        encoding="utf-8",
    )

    # Matter B must NOT list or download Matter A's file
    files_b = [f["name"] for f in doc_helpers.list_matter_files("internal", mid_b)]
    assert cross_file not in files_b
    assert own_file_b in files_b
    assert inv_file_b in files_b

    h_cross = _DummyHandler(f"/api/stage02/file?matter_id={mid_b}&name={urllib.parse.quote(cross_file)}")
    routes_get.handle_get(h_cross)
    assert h_cross.status_code == 404

    h_own = _DummyHandler(f"/api/stage02/file?matter_id={mid_b}&name={urllib.parse.quote(own_file_b)}")
    routes_get.handle_get(h_own)
    assert h_own.status_code == 200
    assert b"matter B own" in h_own.wfile.getvalue()

    # Stage 05 bundle for Matter B must not include Matter A's file or any .db files
    db.update_state("internal", {"matter_id": mid_b, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS", "04": "COMMITTED_V1_1"}}, allow_quote_approval=True)
    h_bundle = _DummyHandler(f"/api/stage05/bundle?matter_id={mid_b}")
    routes_get.handle_get(h_bundle)
    assert h_bundle.status_code == 200
    with zipfile.ZipFile(io.BytesIO(h_bundle.wfile.getvalue()), "r") as zf:
        names = set(zf.namelist())
        assert cross_file not in names
        assert "flightdeck.db" not in names
        assert own_file_b in names


# ---------------------------------------------------------------------------
# 3. SSRF & token/key leak in MCP CAD server & Colab client
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://169.254.169.254/latest/meta-data/",
        "https://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:8081/api/state",
        "https://127.0.0.1:8081/api/state",
        "https://10.0.0.5/v1",
        "https://172.16.0.10/v1",
        "https://192.168.1.50/v1",
        "https://[::1]/v1",
        "https://[fe80::1]/v1",
        "https://[fc00::1]/v1",
        "https://localhost/v1",
        "https://metadata.google.internal/computeMetadata/v1/",
        "http://demo.trycloudflare.com",
        "file:///etc/passwd",
        "https://evil.example.com",
        "https://user:pass@demo.trycloudflare.com",
    ],
)
def test_ssrf_urls_rejected_by_colab_and_mcp(
    monkeypatch: pytest.MonkeyPatch, bad_url: str
) -> None:
    monkeypatch.delenv("FLIGHTDECK_COLAB_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("FLIGHTDECK_ALLOW_LOCAL_COLAB_HTTP", raising=False)

    with pytest.raises(ValueError):
        colab_cad_client.validate_colab_url(bad_url)

    prev = os.environ.get("FLIGHTDECK_COLAB_URL", "")
    res = mcp_cad_server.set_colab_url(bad_url)
    assert res["status"] == "error"
    assert os.environ.get("FLIGHTDECK_COLAB_URL", "") == prev


def test_ssrf_dns_rebinding_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_getaddrinfo(host: str, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    with pytest.raises(ValueError, match="blocked internal/private IP"):
        colab_cad_client.validate_colab_url("https://rebind.trycloudflare.com")


def test_colab_allowed_hosts_env_var_and_ssrf_prevents_secret_forwarding(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FLIGHTDECK_COLAB_ALLOWED_HOSTS", "gpu.spatialops.example")
    assert (
        colab_cad_client.validate_colab_url("https://gpu.spatialops.example/")
        == "https://gpu.spatialops.example"
    )

    # Attempt SSRF with a secret key -> _post_json must NOT be called for the SSRF URL,
    # and the secret must NOT appear in logs or errors.
    posted_urls: list[str] = []

    def _fake_post(url: str, payload: dict[str, Any], headers: Any = None, timeout: float = 0) -> dict[str, Any]:
        posted_urls.append(url)
        return {"message": {"content": "cube(1);"}}

    monkeypatch.setenv("FLIGHTDECK_COLAB_URL", "http://169.254.169.254/latest/meta-data")
    monkeypatch.setenv("FLIGHTDECK_COLAB_KEY", "super-secret-colab-key-999")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setattr(colab_cad_client, "_post_json", _fake_post)
    colab_cad_client.ollama_helpers.reset_ollama_circuit_breaker()
    colab_cad_client.reset_cad_circuit_breakers()

    out = colab_cad_client.generate_cad("test cube")
    assert out["backend"] == "ollama-fallback"
    assert not any("169.254.169.254" in u for u in posted_urls)
    captured = capsys.readouterr()
    assert "super-secret-colab-key-999" not in captured.out


def test_mcp_sync_colab_url_blocks_ssrf_and_redacts_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = {"urlopen": False}

    def _fail_if_called(*args: Any, **kwargs: Any) -> Any:
        called["urlopen"] = True
        raise AssertionError("urlopen must not be called for SSRF endpoint")

    monkeypatch.setattr(urllib.request, "urlopen", _fail_if_called)
    res = mcp_cad_server.sync_colab_url(
        get_url="http://169.254.169.254/latest/meta-data",
        token="webhook-secret-xyz-789",
    )
    assert res["status"] == "error"
    assert called["urlopen"] is False
    assert "webhook-secret-xyz-789" not in json.dumps(res)

    # Error containing bearer token / webhook secret must be redacted
    def _raise_leaky_error(req: Any, timeout: float = 10.0) -> Any:
        raise urllib.error.URLError(
            "failed Authorization: Bearer webhook-secret-xyz-789 x-goog-api-key=AIzaSyTestSecretKeyValue1234567890"
        )

    monkeypatch.setattr(urllib.request, "urlopen", _raise_leaky_error)
    res_err = mcp_cad_server.sync_colab_url(
        get_url="https://n8n.defiantfungi.com/webhook/flightdeck-colab-url-get",
        token="webhook-secret-xyz-789",
    )
    assert res_err["status"] == "error"
    dumped = json.dumps(res_err)
    assert "webhook-secret-xyz-789" not in dumped
    assert "AIzaSyTestSecretKeyValue1234567890" not in dumped
    assert "[REDACTED]" in dumped

    # Invalid remote URL from n8n must NOT leak raw payload containing secrets
    class _LeakyResp:
        def read(self) -> bytes:
            return json.dumps(
                {"url": "http://127.0.0.1:8081", "api_key": "internal-n8n-secret-555"}
            ).encode("utf-8")

        def __enter__(self) -> "_LeakyResp":
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=10.0: _LeakyResp())
    res_bad_remote = mcp_cad_server.sync_colab_url(
        get_url="https://n8n.defiantfungi.com/webhook/flightdeck-colab-url-get",
        token="webhook-secret-xyz-789",
    )
    assert res_bad_remote["status"] == "error"
    assert "payload" not in res_bad_remote
    assert "internal-n8n-secret-555" not in json.dumps(res_bad_remote)


# ---------------------------------------------------------------------------
# 4. Content-Disposition header injection hardening
# ---------------------------------------------------------------------------


def test_content_disposition_sanitization_blocks_crlf_quotes_and_separators(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = db.get_state("internal")["matter_id"]

    # Direct sanitizer check
    poisoned = 'report"; filename="evil.exe\r\nX-Injected: yes\\..\\../foo.pdf'
    cleaned = doc_helpers.sanitize_content_disposition_filename(poisoned)
    for forbidden in ("\r", "\n", '"', "\\", "/", ";"):
        assert forbidden not in cleaned

    # /api/stage02/file rejects CRLF / path separators in name query param
    for bad_name in ("a.txt\r\nX-Injected: 1", "a/b.txt", "a\\b.txt", "..\\secret.txt"):
        h = _DummyHandler(f"/api/stage02/file?matter_id={mid}&name={urllib.parse.quote(bad_name)}")
        routes_get.handle_get(h)
        assert h.status_code == 400

    # /api/stage05/bundle sanitizes revision even if DB contains a poisoned revision value
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS", "04": "COMMITTED_V1_1"}}, allow_quote_approval=True)
    with db.get_conn() as conn:
        conn.execute(
            "UPDATE matters SET revision = ? WHERE matter_id = ?",
            ('v1.1"\r\nX-Injected: pwned\\../', mid),
        )
    h_bundle = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_bundle)
    assert h_bundle.status_code == 200
    cd = h_bundle.headers_out.get("Content-Disposition", "")
    assert "\r" not in cd
    assert "\n" not in cd
    assert "\\" not in cd
    assert "/" not in cd
    assert cd.count('"') == 2  # only the two enclosing quotes around filename="..."


# ---------------------------------------------------------------------------
# 5. Quote brake bypass in POST /api/state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("target_stage", ["02", "02b", "02c", "03-m2", "04", "05"])
def test_post_state_enforces_quote_brake_across_all_post_quote_stages_and_ignores_bypass_flags(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, target_stage: str
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = db.get_state("internal")["matter_id"]

    # Unapproved 03-m1 -> blocked even when caller supplies untrusted pilot_zero=True or force=True
    h = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h,
        "/api/state",
        {
            "matter_id": mid,
            "selectedStage": target_stage,
            "pilot_zero": True,
            "bypass_quote_brake": True,
            "force": True,
        },
    )
    assert h.status_code == 409, f"Expected 409 QUOTE_BRAKE_ENGAGED for stage {target_stage}"
    assert h.json_body["error"] == "QUOTE_BRAKE_ENGAGED"

    # Pre-quote stages remain accessible before approval
    h_pre = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h_pre, "/api/state", {"matter_id": mid, "selectedStage": "01"})
    assert h_pre.status_code == 200


def test_post_state_allows_transition_after_03m1_approved_or_pilot_zero_gate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = db.get_state("internal")["matter_id"]

    # Inline self-approval in POST /api/state must be rejected
    h_inline = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_inline,
        "/api/state",
        {"matter_id": mid, "selectedStage": "02", "gates": {"03-m1": "APPROVED"}},
    )
    assert h_inline.status_code == 409
    assert h_inline.json_body["error"] == "QUOTE_BRAKE_ENGAGED"

    # Explicit POST /api/stage03m1/approve unlocks Stage 02 and subsequent stages
    h_approve = _DummyHandler("/api/stage03m1/approve")
    routes_stage01.handle_post_stage01(h_approve, "/api/stage03m1/approve", {"matter_id": mid})
    assert h_approve.status_code == 200
    assert h_approve.json_body["state"]["gates"]["03-m1"] == "APPROVED"

    h_s02 = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h_s02, "/api/state", {"matter_id": mid, "selectedStage": "02"})
    assert h_s02.status_code == 200
    assert h_s02.json_body["selectedStage"] == "02"

    # Jumping straight to Stage 04 via POST /api/state while 02c is PENDING must be rejected
    h_next = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h_next, "/api/state", {"matter_id": mid, "selectedStage": "04"})
    assert h_next.status_code == 409
    assert h_next.json_body["error"] == "STAGE_PRECONDITION_FAILED"

    # Once predecessor gate 02c is PASS, transitioning to Stage 04 succeeds
    db.update_state("internal", {"matter_id": mid, "gates": {"02": "FILES_PRODUCED", "02c": "PASS"}}, allow_protected_gates=True)
    h_next_ok = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(h_next_ok, "/api/state", {"matter_id": mid, "selectedStage": "04"})
    assert h_next_ok.status_code == 200
    assert h_next_ok.json_body["selectedStage"] == "04"

    # Saving PILOT_ZERO pricing_tier without approval does NOT unlock execution stages
    mid2 = "MAT-20261225-002"
    db.create_matter("internal", mid2)
    h_set_pz = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_set_pz,
        "/api/state",
        {"matter_id": mid2, "pricing_tier": "PILOT_ZERO", "quote_usd": 0.0},
    )
    assert h_set_pz.status_code == 200
    assert h_set_pz.json_body["gates"]["03-m1"] == "UNAPPROVED"
    h_pz_blocked = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_pz_blocked,
        "/api/state",
        {"matter_id": mid2, "selectedStage": "02"},
    )
    assert h_pz_blocked.status_code == 409
    assert h_pz_blocked.json_body["error"] == "QUOTE_BRAKE_ENGAGED"

    # Explicit POST /api/stage03m1/approve sets gates["03-m1"] == PILOT_ZERO and unlocks Stage 02
    h_pz_approve = _DummyHandler("/api/stage03m1/approve")
    routes_stage01.handle_post_stage01(
        h_pz_approve,
        "/api/stage03m1/approve",
        {"matter_id": mid2, "pricing_tier": "PILOT_ZERO", "quote_usd": 0.0},
    )
    assert h_pz_approve.status_code == 200
    assert h_pz_approve.json_body["state"]["gates"]["03-m1"] == "PILOT_ZERO"
    h_pz = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_pz,
        "/api/state",
        {"matter_id": mid2, "selectedStage": "02"},
    )
    assert h_pz.status_code == 200
    assert h_pz.json_body["selectedStage"] == "02"
