"""Unit tests for Gemini breaker symmetry, single-flight half-open probe, and shared 15s deadlines."""
from __future__ import annotations

import base64
import http.client
import io
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from backend import colab_cad_client  # noqa: E402
from backend import db  # noqa: E402
from backend import gemini_breaker  # noqa: E402
from backend import integrations  # noqa: E402
from backend import ollama_helpers  # noqa: E402
from backend.whitelabel import asset_generator  # noqa: E402
from backend.whitelabel import engine as tb  # noqa: E402
from backend.whitelabel import onboarding_assist  # noqa: E402

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _FakeHTTPResponse:
    def __init__(self, body: bytes | dict[str, Any], status: int = 200) -> None:
        self._raw = json.dumps(body).encode("utf-8") if isinstance(body, dict) else bytes(body)
        self.status = status
        self.headers = Message()

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            return self._raw
        return self._raw[:size]

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb_arg: Any) -> bool:
        return False


class _ClockProxy:
    """Module-local time proxy so tests never mutate stdlib time.monotonic globally."""

    def __init__(self, clock: dict[str, float]) -> None:
        self._clock = clock

    def monotonic(self) -> float:
        return self._clock["t"]

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


def _reset_all() -> None:
    gemini_breaker.reset_gemini_circuit_breaker()
    ollama_helpers.reset_ollama_circuit_breaker()
    integrations.reset_embed_circuit_breaker()
    colab_cad_client.reset_cad_circuit_breakers()
    asset_generator.colab_cad_client.reset_cad_circuit_breakers()
    onboarding_assist.colab_cad_client.reset_cad_circuit_breakers()
    onboarding_assist.integrations.reset_embed_circuit_breaker()
    onboarding_assist.ollama_helpers.reset_ollama_circuit_breaker()


@pytest.fixture(autouse=True)
def _reset_breakers_and_db_around_tests() -> Any:
    _reset_all()
    try:
        yield
    finally:
        _reset_all()
        db.reset_init_state()


# ---------------------------------------------------------------------------
# 1. asset_generator._call_gemini_image_api breaker symmetry
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda url: TimeoutError("gemini image timed out"),
        lambda url: urllib.error.HTTPError(url, 503, "Service Unavailable", Message(), io.BytesIO(b"upstream 503")),
        lambda url: urllib.error.HTTPError(url, 429, "Too Many Requests", Message(), io.BytesIO(b"rate limit")),
    ],
)
def test_call_gemini_image_api_trips_cooldown_and_fails_fast(
    monkeypatch: pytest.MonkeyPatch,
    exc_factory: Any,
) -> None:
    _reset_all()
    monkeypatch.setenv("GEMINI_CAD_CIRCUIT_COOLDOWN", "30")
    calls = {"n": 0}

    def fake_open(req: urllib.request.Request, timeout: float = 0.0) -> Any:
        calls["n"] += 1
        raise exc_factory(req.full_url)

    monkeypatch.setattr(asset_generator, "open_no_redirects", fake_open)
    try:
        with pytest.raises(asset_generator.GenerativeProviderError):
            asset_generator._call_gemini_image_api("logo", model="gemini-2.5-flash-image", api_key="test-key")
        assert calls["n"] == 1
        assert colab_cad_client._is_cad_backend_cooling_down("gemini") is True

        # Subsequent call must fail fast without opening a socket
        with pytest.raises(asset_generator.GenerativeProviderError, match="circuit breaker open"):
            asset_generator._call_gemini_image_api("logo", model="gemini-2.5-flash-image", api_key="test-key")
        assert calls["n"] == 1
    finally:
        _reset_all()


@pytest.mark.parametrize("status_code,reason", [(400, "Bad Request"), (403, "Forbidden"), (302, "HTTP redirect (302) blocked")])
def test_call_gemini_image_api_does_not_trip_on_4xx_or_blocked_redirect(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    reason: str,
) -> None:
    _reset_all()
    monkeypatch.setenv("GEMINI_CAD_CIRCUIT_COOLDOWN", "30")
    calls = {"n": 0}

    def fake_open(req: urllib.request.Request, timeout: float = 0.0) -> Any:
        calls["n"] += 1
        raise urllib.error.HTTPError(req.full_url, status_code, reason, Message(), io.BytesIO(b"client/redirect error"))

    monkeypatch.setattr(asset_generator, "open_no_redirects", fake_open)
    try:
        with pytest.raises(asset_generator.GenerativeProviderError):
            asset_generator._call_gemini_image_api("logo", model="gemini-2.5-flash-image", api_key="test-key")
        assert calls["n"] == 1
        assert colab_cad_client._is_cad_backend_cooling_down("gemini") is False
    finally:
        _reset_all()


def test_call_gemini_image_api_clears_cooldown_on_valid_response(monkeypatch: pytest.MonkeyPatch) -> None:
    _reset_all()
    # Set an already-expired non-zero cooldown timestamp to verify _clear_cad_backend_cooldown resets it to 0.0
    with colab_cad_client._CAD_BREAKER_LOCK:
        colab_cad_client._CAD_COOLDOWN_UNTIL["gemini"] = time.monotonic() - 1.0

    valid_payload = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "inlineData": {
                                "mimeType": "image/png",
                                "data": base64.b64encode(_TINY_PNG).decode("ascii"),
                            }
                        }
                    ]
                }
            }
        ]
    }

    monkeypatch.setattr(asset_generator, "open_no_redirects", lambda req, timeout=0.0: _FakeHTTPResponse(valid_payload))
    try:
        raw, mime = asset_generator._call_gemini_image_api("logo", model="gemini-2.5-flash-image", api_key="test-key")
        assert raw == _TINY_PNG
        assert mime == "image/png"
        with colab_cad_client._CAD_BREAKER_LOCK:
            assert colab_cad_client._CAD_COOLDOWN_UNTIL["gemini"] == 0.0
    finally:
        _reset_all()


# ---------------------------------------------------------------------------
# 2. colab_cad_client.generate_cad shared 15.0s deadline across stages
# ---------------------------------------------------------------------------


def _seed_cad_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db_path = tmp_path / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    db.reset_init_state()
    db.init_db()
    db.create_matter("internal", "MAT-20261229-001", entity="SpatialOps", isolated=False, nickname="Internal")
    db.create_matter("internal", "MAT-20261229-002", entity="SpatialOps", isolated=True, nickname="Isolated")


def test_generate_cad_enforces_shared_15s_deadline_across_colab_gemini_ollama(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _reset_all()
    _seed_cad_db(monkeypatch, tmp_path)
    monkeypatch.setenv("FLIGHTDECK_COLAB_URL", "https://worker.trycloudflare.com")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("COLAB_CAD_TIMEOUT", "15")
    monkeypatch.setenv("GEMINI_CAD_TIMEOUT", "15")
    monkeypatch.setenv("OLLAMA_CAD_TIMEOUT", "15")
    monkeypatch.setenv("OLLAMA_MAX_TIMEOUT", "15")

    clock = {"t": 100.0}
    clock_proxy = _ClockProxy(clock)
    monkeypatch.setattr(colab_cad_client, "time", clock_proxy)
    monkeypatch.setattr(ollama_helpers, "time", clock_proxy)
    monkeypatch.setattr(colab_cad_client, "validate_colab_url", lambda u: u)

    recorded: list[tuple[str, float]] = []

    def fake_post(url: str, payload: dict[str, Any], headers: Any = None, timeout: float = 0.0) -> dict[str, Any]:
        recorded.append((url, timeout))
        if "trycloudflare.com" in url:
            clock["t"] += 6.0
            raise TimeoutError("colab timeout")
        if "generativelanguage.googleapis.com" in url:
            clock["t"] += 6.0
            raise TimeoutError("gemini timeout")
        # Ollama gets only remaining ~3.0s
        clock["t"] += timeout
        raise TimeoutError("ollama timeout")

    monkeypatch.setattr(colab_cad_client, "_post_json", fake_post)
    try:
        with pytest.raises(RuntimeError):
            colab_cad_client.generate_cad("bracket", matter_id="MAT-20261229-001")
        assert len(recorded) == 3
        assert recorded[0][1] == pytest.approx(15.0)
        assert recorded[1][1] == pytest.approx(9.0)
        assert recorded[2][1] == pytest.approx(3.0)
        assert clock["t"] - 100.0 <= 15.0 + 1e-6
    finally:
        _reset_all()


def test_generate_cad_skips_subsequent_stages_when_remaining_below_half_second(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _reset_all()
    _seed_cad_db(monkeypatch, tmp_path)
    monkeypatch.setenv("FLIGHTDECK_COLAB_URL", "https://worker.trycloudflare.com")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")

    clock = {"t": 200.0}
    clock_proxy = _ClockProxy(clock)
    monkeypatch.setattr(colab_cad_client, "time", clock_proxy)
    monkeypatch.setattr(ollama_helpers, "time", clock_proxy)
    monkeypatch.setattr(colab_cad_client, "validate_colab_url", lambda u: u)

    called_urls: list[str] = []

    def fake_post(url: str, payload: dict[str, Any], headers: Any = None, timeout: float = 0.0) -> dict[str, Any]:
        called_urls.append(url)
        clock["t"] += 14.7  # leaves only 0.3s (< 0.5s)
        raise TimeoutError("colab slow outage")

    monkeypatch.setattr(colab_cad_client, "_post_json", fake_post)
    try:
        with pytest.raises(RuntimeError, match="deadline exceeded"):
            colab_cad_client.generate_cad("bracket", matter_id="MAT-20261229-001")
        assert len(called_urls) == 1
        assert "trycloudflare.com" in called_urls[0]
    finally:
        _reset_all()


# ---------------------------------------------------------------------------
# 3. integrations.embed_gemini_batch shared 15s deadline & half-open probe lock
# ---------------------------------------------------------------------------


def test_embed_gemini_batch_300_items_enforces_15s_deadline_and_marks_remaining_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_all()
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("GEMINI_EMBED_TIMEOUT", "15")
    monkeypatch.delenv("GEMINI_EMBED_BATCH_TIMEOUT", raising=False)

    clock = {"t": 300.0}
    monkeypatch.setattr(integrations, "time", _ClockProxy(clock))

    chunk_timeouts: list[float] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        chunk_timeouts.append(timeout)
        body = json.loads(req.data.decode("utf-8")) if req.data else {}
        n = len(body.get("requests", []))
        if len(chunk_timeouts) == 1:
            clock["t"] += 9.0
        else:
            clock["t"] += 6.5  # pushes elapsed to 15.5s, exhausting 15.0s deadline before chunk 3
        return _FakeHTTPResponse({"embeddings": [{"values": [0.25] * 768} for _ in range(n)]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    try:
        texts = [f"chunk {i}" for i in range(300)]
        res = integrations.embed_gemini_batch(texts)
        assert len(res) == 300
        assert len(chunk_timeouts) == 2
        assert chunk_timeouts[0] == pytest.approx(15.0)
        assert chunk_timeouts[1] == pytest.approx(6.0)
        assert sum(1 for v, s in res[:200] if len(v) == 768 and s == integrations.SHARED_REQUIRED_EMBED_MODEL) == 200
        assert all(v == [] and s == "gemini_timeout" for v, s in res[200:])
    finally:
        _reset_all()


def test_embed_gemini_batch_single_flight_half_open_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    _reset_all()
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("GEMINI_CIRCUIT_COOLDOWN", "20")

    # Force breaker into open state with expired cooldown
    with integrations._CIRCUIT_LOCK:
        integrations._set_gemini_embed_trip_until(time.monotonic() - 1.0)
        integrations._EMBED_BREAKER_STATE["gemini_state"] = "open"
        integrations._EMBED_BREAKER_STATE["gemini_probe_in_flight"] = False

    entered = threading.Event()
    release = threading.Event()
    network_calls = {"n": 0}
    call_lock = threading.Lock()

    def fake_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        with call_lock:
            network_calls["n"] += 1
        entered.set()
        release.wait(timeout=5.0)
        body = json.loads(req.data.decode("utf-8")) if req.data else {}
        n = len(body.get("requests", []))
        return _FakeHTTPResponse({"embeddings": [{"values": [0.1] * 768} for _ in range(n)]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    try:
        out1: list[Any] = []
        t1 = threading.Thread(target=lambda: out1.extend(integrations.embed_gemini_batch(["alpha"])))
        t1.start()
        assert entered.wait(timeout=2.0), "First caller did not enter half-open probe"

        # While probe is in flight, is_gemini_embed_circuit_open() must be True and concurrent caller must fail fast
        assert integrations.is_gemini_embed_circuit_open() is True
        out2 = integrations.embed_gemini_batch(["beta"])
        assert out2 == [([], "gemini_circuit_open")]
        assert network_calls["n"] == 1

        # Release probe -> breaker closes and subsequent calls succeed
        release.set()
        t1.join(timeout=5.0)
        assert len(out1) == 1 and out1[0][1] == integrations.SHARED_REQUIRED_EMBED_MODEL
        assert integrations.is_gemini_embed_circuit_open() is False

        out3 = integrations.embed_gemini_batch(["gamma"])
        assert len(out3) == 1 and out3[0][1] == integrations.SHARED_REQUIRED_EMBED_MODEL
        assert network_calls["n"] == 2
    finally:
        release.set()
        _reset_all()


# ---------------------------------------------------------------------------
# 4. onboarding_assist.run_onboarding_assist shared 15s deadline
# ---------------------------------------------------------------------------


def _setup_tenant_with_consent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, slug: str = "acme") -> None:
    data_dir = tmp_path / "data"
    assets_dir = tmp_path / "assets"
    data_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(assets_dir))
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    tb.save_tenant_brand(
        slug,
        {
            "slug": slug,
            "isolation_mode": "STANDARD",
            "isolated": False,
            "identity": {"brand_name": "Acme Precision"},
        },
    )
    asset_generator.set_tenant_egress_consent(slug, True, updated_by="test")


def _sample_scrape_result() -> dict[str, Any]:
    return {
        "url": "https://acme.example/",
        "domain": "acme.example",
        "title": "Acme Precision Engineering",
        "site_name": "Acme Precision",
        "meta_description": "Precision robotics and industrial tooling.",
        "theme_color": "#1E3A8A",
        "palette_candidates": ["#1E3A8A", "#F59E0B"],
        "font_hints": ["Inter"],
        "mapped_fonts": {"font_body": "Inter"},
        "text_excerpt": "Acme Precision builds robotic fixtures.",
        "bytes_read": 512,
    }


def test_run_onboarding_assist_passes_remaining_budget_to_gemini_and_ollama(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _reset_all()
    _setup_tenant_with_consent(monkeypatch, tmp_path)

    clock = {"t": 500.0}
    monkeypatch.setattr(onboarding_assist, "time", _ClockProxy(clock))

    def slow_scrape(url: str, *, timeout: float | None = None) -> dict[str, Any]:
        assert timeout is not None and timeout <= 8.0
        clock["t"] += 11.0  # leaves 4.0s out of 15.0s
        return _sample_scrape_result()

    seen_gemini_timeouts: list[float] = []

    def fake_gemini(system_prompt: str, messages: list[dict[str, str]], *, model: str = "", timeout: float = 0.0) -> dict[str, Any]:
        seen_gemini_timeouts.append(timeout)
        return {"ok": True, "model": model, "content": json.dumps({"reply": "Done", "proposed_fields": {"brand_name": "Acme Precision"}})}

    seen_ollama_timeouts: list[float] = []

    def fake_ollama(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        seen_ollama_timeouts.append(float(kwargs["timeout"]))
        return {"ok": True, "model": "qwen2.5:3b-instruct", "content": json.dumps({"reply": "Done", "proposed_fields": {"brand_name": "Acme Precision"}})}

    monkeypatch.setattr(onboarding_assist, "scrape_public_website", slow_scrape)
    monkeypatch.setattr(onboarding_assist, "_call_gemini_json", fake_gemini)
    monkeypatch.setattr(onboarding_assist.ollama_helpers, "ollama_chat", fake_ollama)

    try:
        code_g, payload_g = onboarding_assist.run_onboarding_assist(
            "acme",
            {"url": "https://acme.example/", "use_gemini": True, "isolated": False},
        )
        assert code_g == 200
        assert payload_g["ok"] is True
        assert payload_g["degraded"] is False
        assert seen_gemini_timeouts == [pytest.approx(4.0)]

        clock["t"] = 600.0
        code_o, payload_o = onboarding_assist.run_onboarding_assist(
            "acme",
            {"url": "https://acme.example/", "use_gemini": False, "isolated": False},
        )
        assert code_o == 200
        assert payload_o["ok"] is True
        assert payload_o["degraded"] is False
        assert seen_ollama_timeouts == [pytest.approx(4.0)]
    finally:
        _reset_all()


def test_run_onboarding_assist_degrades_to_deterministic_scrape_proposals_when_budget_exhausted(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _reset_all()
    _setup_tenant_with_consent(monkeypatch, tmp_path)

    clock = {"t": 700.0}
    monkeypatch.setattr(onboarding_assist, "time", _ClockProxy(clock))

    def very_slow_scrape(url: str, *, timeout: float | None = None) -> dict[str, Any]:
        clock["t"] += 14.8  # leaves 0.2s (< 0.5s)
        return _sample_scrape_result()

    def fail_if_called(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("LLM must not be invoked when onboarding deadline is exhausted")

    monkeypatch.setattr(onboarding_assist, "scrape_public_website", very_slow_scrape)
    monkeypatch.setattr(onboarding_assist, "_call_gemini_json", fail_if_called)
    monkeypatch.setattr(onboarding_assist.ollama_helpers, "ollama_chat", fail_if_called)

    try:
        code, payload = onboarding_assist.run_onboarding_assist(
            "acme",
            {"url": "https://acme.example/", "use_gemini": True, "isolated": False},
        )
        assert code == 200
        assert payload["ok"] is True
        assert payload["degraded"] is True
        proposed_keys = {item["field"] for item in payload["proposed_diff"]}
        assert "brand_name" in proposed_keys
        assert "primary" in proposed_keys

        # Also verify Ollama path degrades cleanly without invoking ollama_chat
        clock["t"] = 800.0
        code2, payload2 = onboarding_assist.run_onboarding_assist(
            "acme",
            {"url": "https://acme.example/", "use_gemini": False, "isolated": False},
        )
        assert code2 == 200
        assert payload2["ok"] is True
        assert payload2["degraded"] is True
        assert any(item["field"] == "brand_name" for item in payload2["proposed_diff"])
    finally:
        _reset_all()


# ---------------------------------------------------------------------------
# 5. Shared backend/gemini_breaker.py cross-module parity tests
# ---------------------------------------------------------------------------


def test_gemini_breaker_dual_import_shares_lock_and_state(capsys: pytest.CaptureFixture[str]) -> None:
    import gemini_breaker as bare_gb

    assert bare_gb._BREAKER is gemini_breaker._BREAKER
    assert bare_gb._BREAKER_LOCK is gemini_breaker._BREAKER_LOCK
    assert bare_gb._BREAKER_STATE is gemini_breaker._BREAKER_STATE

    applied = bare_gb.trip_gemini_circuit_breaker(TimeoutError("dual-import secret-token-123"), cooldown=25.0)
    assert applied == 25.0
    assert capsys.readouterr().out == ""
    assert gemini_breaker.is_gemini_circuit_open() is True
    assert integrations.is_gemini_embed_circuit_open() is True
    assert colab_cad_client._is_cad_backend_cooling_down("gemini") is True

    gemini_breaker.reset_gemini_circuit_breaker()
    assert bare_gb.is_gemini_circuit_open() is False


def test_resolve_gemini_cooldown_precedence_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_CIRCUIT_COOLDOWN", raising=False)
    monkeypatch.delenv("GEMINI_CAD_CIRCUIT_COOLDOWN", raising=False)
    assert gemini_breaker.resolve_gemini_cooldown() == 15.0

    monkeypatch.setenv("GEMINI_CAD_CIRCUIT_COOLDOWN", "27.5")
    assert gemini_breaker.resolve_gemini_cooldown() == 27.5
    assert gemini_breaker.resolve_gemini_cooldown("GEMINI_CIRCUIT_COOLDOWN") == 27.5

    monkeypatch.setenv("GEMINI_CIRCUIT_COOLDOWN", "19.0")
    assert gemini_breaker.resolve_gemini_cooldown() == 19.0
    assert gemini_breaker.resolve_gemini_cooldown("GEMINI_CAD_CIRCUIT_COOLDOWN") == 27.5

    monkeypatch.setenv("GEMINI_CIRCUIT_COOLDOWN", "nan")
    monkeypatch.setenv("GEMINI_CAD_CIRCUIT_COOLDOWN", "-5")
    assert gemini_breaker.resolve_gemini_cooldown() == 15.0


@pytest.mark.parametrize(
    "trip_source",
    [
        "cad",
        "embed_single",
        "embed_batch",
        "onboarding",
        "asset",
    ],
)
def test_tripping_gemini_from_any_caller_fast_fails_all_other_callers_and_updates_telemetry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    trip_source: str,
) -> None:
    _reset_all()
    _seed_cad_db(monkeypatch, tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("GEMINI_CIRCUIT_COOLDOWN", "30")
    monkeypatch.setenv("GEMINI_CAD_CIRCUIT_COOLDOWN", "30")
    monkeypatch.delenv("FLIGHTDECK_COLAB_URL", raising=False)
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")

    def raise_503(req_or_url: Any, *args: Any, **kwargs: Any) -> Any:
        url = req_or_url.full_url if hasattr(req_or_url, "full_url") else str(req_or_url)
        if "generativelanguage.googleapis.com" in url:
            raise urllib.error.HTTPError(url, 503, "Service Unavailable", Message(), io.BytesIO(b"upstream 503"))
        return {"model": "qwen2.5:3b-instruct", "message": {"content": "cube([1,1,1]);"}}

    if trip_source == "cad":
        monkeypatch.setattr(colab_cad_client, "_post_json", raise_503)
        out = colab_cad_client.generate_cad("bracket", matter_id="MAT-20261229-001")
        assert out["backend"] == "ollama-fallback"
    elif trip_source == "embed_single":
        monkeypatch.setattr(urllib.request, "urlopen", raise_503)
        vec, src = integrations.embed_gemini_768("hello")
        assert vec == [] and src == "gemini_error"
    elif trip_source == "embed_batch":
        monkeypatch.setattr(urllib.request, "urlopen", raise_503)
        res = integrations.embed_gemini_batch(["hello"])
        assert res == [([], "gemini_error")]
    elif trip_source == "onboarding":
        monkeypatch.setattr(onboarding_assist.colab_cad_client, "open_no_redirects", raise_503)
        res_onb = onboarding_assist._call_gemini_json("sys", [{"role": "user", "content": "hi"}])
        assert res_onb["ok"] is False and res_onb["error"] == "gemini_request_failed"
    elif trip_source == "asset":
        monkeypatch.setattr(asset_generator, "open_no_redirects", raise_503)
        with pytest.raises(asset_generator.GenerativeProviderError):
            asset_generator._call_gemini_image_api("logo", model="gemini-2.5-flash-image", api_key="test-gemini-key")

    # Telemetry and open checks must reflect the open shared Gemini breaker
    assert gemini_breaker.is_gemini_circuit_open() is True
    assert integrations.is_gemini_embed_circuit_open() is True
    assert colab_cad_client._is_cad_backend_cooling_down("gemini") is True
    telemetry = integrations.get_embed_breaker_state()
    assert telemetry["gemini_embed"]["circuit_open"] is True
    assert telemetry["gemini_embed"]["cooldown_remaining_s"] > 0.0

    # Now forbid any outbound Gemini network call and verify ALL 5 callers fail fast
    def forbid_gemini_post(url: str, payload: dict[str, Any], headers: Any = None, timeout: float = 0.0) -> dict[str, Any]:
        if "generativelanguage.googleapis.com" in url:
            raise AssertionError("Gemini HTTP request must not be made while shared breaker is open")
        return {"model": "qwen2.5:3b-instruct", "message": {"content": "cube([2,2,2]);"}}

    def forbid_gemini_open(req: urllib.request.Request, timeout: float = 0.0) -> Any:
        raise AssertionError("Gemini HTTP request must not be made while shared breaker is open")

    monkeypatch.setattr(colab_cad_client, "_post_json", forbid_gemini_post)
    monkeypatch.setattr(urllib.request, "urlopen", forbid_gemini_open)
    monkeypatch.setattr(onboarding_assist.colab_cad_client, "open_no_redirects", forbid_gemini_open)
    monkeypatch.setattr(asset_generator, "open_no_redirects", forbid_gemini_open)

    # 1. CAD skips Gemini and goes straight to Ollama
    cad_res = colab_cad_client.generate_cad("bracket", matter_id="MAT-20261229-001")
    assert cad_res["backend"] == "ollama-fallback"
    # 2. Single embed fails fast
    assert integrations.embed_gemini_768("hello") == ([], "gemini_circuit_open")
    # 3. Batch embed fails fast
    assert integrations.embed_gemini_batch(["hello", "world"]) == [
        ([], "gemini_circuit_open"),
        ([], "gemini_circuit_open"),
    ]
    # 4. Onboarding assist fails fast
    onb_res = onboarding_assist._call_gemini_json("sys", [{"role": "user", "content": "hi"}])
    assert onb_res["ok"] is False and onb_res["error"] == "gemini_circuit_open"
    # 5. Asset generator fails fast
    with pytest.raises(asset_generator.GenerativeProviderError, match="circuit breaker open"):
        asset_generator._call_gemini_image_api("logo", model="gemini-2.5-flash-image", api_key="test-gemini-key")


def test_cross_module_single_flight_half_open_probe_from_cad_blocks_other_callers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _reset_all()
    _seed_cad_db(monkeypatch, tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.delenv("FLIGHTDECK_COLAB_URL", raising=False)

    # Put shared Gemini breaker into expired open state so next caller acquires half-open probe
    with gemini_breaker._BREAKER_LOCK:
        gemini_breaker._BREAKER_STATE["trip_until"] = time.monotonic() - 1.0
        gemini_breaker._BREAKER_STATE["state"] = "open"
        gemini_breaker._BREAKER_STATE["probe_in_flight"] = False

    entered = threading.Event()
    release = threading.Event()
    gemini_calls = {"n": 0}
    call_lock = threading.Lock()

    def fake_cad_post(url: str, payload: dict[str, Any], headers: Any = None, timeout: float = 0.0) -> dict[str, Any]:
        if "generativelanguage.googleapis.com" in url:
            with call_lock:
                gemini_calls["n"] += 1
            entered.set()
            release.wait(timeout=5.0)
            return {"candidates": [{"content": {"parts": [{"text": "cube([10,10,10]);"}]}}]}
        raise AssertionError(f"Unexpected fallback call to {url}")

    def forbid_other_open(req: urllib.request.Request, timeout: float = 0.0) -> Any:
        raise AssertionError("Concurrent caller must fail fast while half-open probe is in flight")

    monkeypatch.setattr(colab_cad_client, "_post_json", fake_cad_post)
    monkeypatch.setattr(urllib.request, "urlopen", forbid_other_open)
    monkeypatch.setattr(onboarding_assist.colab_cad_client, "open_no_redirects", forbid_other_open)
    monkeypatch.setattr(asset_generator, "open_no_redirects", forbid_other_open)

    cad_results: list[dict[str, Any]] = []
    t1 = threading.Thread(
        target=lambda: cad_results.append(colab_cad_client.generate_cad("bracket", matter_id="MAT-20261229-001"))
    )
    try:
        t1.start()
        assert entered.wait(timeout=2.0), "CAD caller did not enter half-open probe"

        # While CAD holds the half-open probe, telemetry reports open and all other modules fail fast
        assert integrations.get_embed_breaker_state()["gemini_embed"]["circuit_open"] is True
        assert integrations.embed_gemini_768("probe-blocked") == ([], "gemini_circuit_open")
        assert integrations.embed_gemini_batch(["probe-blocked"]) == [([], "gemini_circuit_open")]
        onb = onboarding_assist._call_gemini_json("sys", [{"role": "user", "content": "hi"}])
        assert onb["ok"] is False and onb["error"] == "gemini_circuit_open"
        with pytest.raises(asset_generator.GenerativeProviderError, match="circuit breaker open"):
            asset_generator._call_gemini_image_api("logo", model="gemini-2.5-flash-image", api_key="test-gemini-key")
        assert gemini_calls["n"] == 1

        # Release probe -> CAD succeeds and closes shared Gemini breaker
        release.set()
        t1.join(timeout=5.0)
        assert len(cad_results) == 1 and cad_results[0]["backend"] == "gemini"
        assert gemini_breaker.is_gemini_circuit_open() is False
        assert integrations.get_embed_breaker_state()["gemini_embed"]["circuit_open"] is False
    finally:
        release.set()
        t1.join(timeout=2.0)


@pytest.mark.parametrize("status_code", [400, 404])
def test_non_429_4xx_never_trips_shared_gemini_breaker_in_any_caller(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    status_code: int,
) -> None:
    _reset_all()
    _seed_cad_db(monkeypatch, tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("GEMINI_CIRCUIT_COOLDOWN", "30")
    monkeypatch.setenv("GEMINI_CAD_CIRCUIT_COOLDOWN", "30")
    monkeypatch.delenv("FLIGHTDECK_COLAB_URL", raising=False)
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")

    def raise_4xx(req_or_url: Any, *args: Any, **kwargs: Any) -> Any:
        url = req_or_url.full_url if hasattr(req_or_url, "full_url") else str(req_or_url)
        if "generativelanguage.googleapis.com" in url:
            raise urllib.error.HTTPError(url, status_code, "Client Error", Message(), io.BytesIO(b"bad request"))
        return {"model": "qwen2.5:3b-instruct", "message": {"content": "cube([3,3,3]);"}}

    monkeypatch.setattr(colab_cad_client, "_post_json", raise_4xx)
    monkeypatch.setattr(urllib.request, "urlopen", raise_4xx)
    monkeypatch.setattr(onboarding_assist.colab_cad_client, "open_no_redirects", raise_4xx)
    monkeypatch.setattr(asset_generator, "open_no_redirects", raise_4xx)

    # 1. CAD
    cad_res = colab_cad_client.generate_cad("bracket", matter_id="MAT-20261229-001")
    assert cad_res["backend"] == "ollama-fallback"
    assert gemini_breaker.is_gemini_circuit_open() is False

    # 2. Single embed
    assert integrations.embed_gemini_768("hello") == ([], "gemini_error")
    assert gemini_breaker.is_gemini_circuit_open() is False

    # 3. Batch embed
    assert integrations.embed_gemini_batch(["hello"]) == [([], "gemini_error")]
    assert gemini_breaker.is_gemini_circuit_open() is False

    # 4. Onboarding assist
    onb_res = onboarding_assist._call_gemini_json("sys", [{"role": "user", "content": "bad prompt"}])
    assert onb_res["ok"] is False and onb_res["error"] == "gemini_request_failed"
    assert gemini_breaker.is_gemini_circuit_open() is False

    # 5. Asset generator
    with pytest.raises(asset_generator.GenerativeProviderError):
        asset_generator._call_gemini_image_api("logo", model="gemini-2.5-flash-image", api_key="test-gemini-key")
    assert gemini_breaker.is_gemini_circuit_open() is False


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda url: urllib.error.HTTPError(url, 429, "Too Many Requests", Message(), io.BytesIO(b"rate limit")),
        lambda url: urllib.error.HTTPError(url, 500, "Internal Server Error", Message(), io.BytesIO(b"server err")),
        lambda url: urllib.error.HTTPError(url, 503, "Service Unavailable", Message(), io.BytesIO(b"unavailable")),
        lambda url: TimeoutError("request timed out"),
        lambda url: ConnectionResetError("connection reset"),
        lambda url: http.client.RemoteDisconnected("remote closed"),
    ],
)
def test_transient_error_classifier_and_onboarding_tripping(
    monkeypatch: pytest.MonkeyPatch,
    exc_factory: Any,
) -> None:
    _reset_all()
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("GEMINI_CAD_CIRCUIT_COOLDOWN", "25")

    sample_url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
    assert gemini_breaker.is_transient_gemini_error(exc_factory(sample_url)) is True
    assert gemini_breaker.is_transient_gemini_error(
        urllib.error.HTTPError(sample_url, 400, "Bad Request", Message(), io.BytesIO(b"bad"))
    ) is False
    assert gemini_breaker.is_transient_gemini_error(
        urllib.error.HTTPError(sample_url, 404, "Not Found", Message(), io.BytesIO(b"missing"))
    ) is False
    assert gemini_breaker.is_transient_gemini_error(
        urllib.error.HTTPError(sample_url, 302, "HTTP redirect (302) blocked", Message(), io.BytesIO(b""))
    ) is False

    def raise_transient(req: urllib.request.Request, timeout: float = 0.0) -> Any:
        raise exc_factory(req.full_url)

    monkeypatch.setattr(onboarding_assist.colab_cad_client, "open_no_redirects", raise_transient)
    res = onboarding_assist._call_gemini_json("sys", [{"role": "user", "content": "hi"}])
    assert res["ok"] is False and res["error"] == "gemini_request_failed"
    assert gemini_breaker.is_gemini_circuit_open() is True
    assert integrations.get_embed_breaker_state()["gemini_embed"]["circuit_open"] is True


def test_half_open_probe_released_in_finally_when_exit_without_success_or_trip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_all()
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("GEMINI_CAD_CIRCUIT_COOLDOWN", "20")

    # Expire open breaker -> onboarding_assist acquires probe, then returns empty candidates (no success, no exception)
    with gemini_breaker._BREAKER_LOCK:
        gemini_breaker._BREAKER_STATE["trip_until"] = time.monotonic() - 1.0
        gemini_breaker._BREAKER_STATE["state"] = "open"
        gemini_breaker._BREAKER_STATE["probe_in_flight"] = False

    monkeypatch.setattr(
        onboarding_assist.colab_cad_client,
        "open_no_redirects",
        lambda req, timeout=0.0: _FakeHTTPResponse({"candidates": []}),
    )
    res = onboarding_assist._call_gemini_json("sys", [{"role": "user", "content": "hi"}])
    assert res["ok"] is False and res["error"] == "gemini_empty_response"
    assert gemini_breaker._BREAKER_STATE["probe_in_flight"] is False
    assert gemini_breaker._BREAKER_STATE["state"] == "open"
    assert gemini_breaker.is_gemini_circuit_open() is True


def test_reset_wrappers_and_colab_cooldown_independence(monkeypatch: pytest.MonkeyPatch) -> None:
    _reset_all()
    monkeypatch.setenv("COLAB_CAD_CIRCUIT_COOLDOWN", "30")
    monkeypatch.setenv("GEMINI_CIRCUIT_COOLDOWN", "30")

    # Tripping Colab CAD cooldown does NOT open the shared Gemini breaker
    colab_cad_client._trip_cad_backend_cooldown("colab", "COLAB_CAD_CIRCUIT_COOLDOWN")
    assert colab_cad_client._is_cad_backend_cooling_down("colab") is True
    assert gemini_breaker.is_gemini_circuit_open() is False
    assert integrations.is_gemini_embed_circuit_open() is False

    # Tripping Gemini opens shared breaker; reset_embed_circuit_breaker resets Gemini but keeps Colab cooldown independent
    colab_cad_client._trip_cad_backend_cooldown("gemini", "GEMINI_CAD_CIRCUIT_COOLDOWN")
    assert gemini_breaker.is_gemini_circuit_open() is True
    assert integrations.get_embed_breaker_state()["gemini_embed"]["circuit_open"] is True

    integrations.reset_embed_circuit_breaker()
    assert gemini_breaker.is_gemini_circuit_open() is False
    assert colab_cad_client._is_cad_backend_cooling_down("gemini") is False
    assert colab_cad_client._is_cad_backend_cooling_down("colab") is True

    # Tripping Gemini via integrations -> reset_cad_circuit_breakers resets both shared Gemini and Colab cooldown
    integrations._trip_gemini_embed_circuit_breaker(30.0)
    assert gemini_breaker.is_gemini_circuit_open() is True
    colab_cad_client.reset_cad_circuit_breakers()
    assert gemini_breaker.is_gemini_circuit_open() is False
    assert integrations.is_gemini_embed_circuit_open() is False
    assert colab_cad_client._is_cad_backend_cooling_down("colab") is False
