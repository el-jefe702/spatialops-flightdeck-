"""Unit tests for Ollama half-open breaker probe release and bounded timeout/env parsing."""
from __future__ import annotations

import base64
import json
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from backend import app as flightdeck_app  # noqa: E402
from backend import colab_cad_client  # noqa: E402
from backend import db  # noqa: E402
from backend import integrations  # noqa: E402
from backend import ollama_helpers  # noqa: E402
from backend.whitelabel import asset_generator  # noqa: E402
from backend.whitelabel import onboarding_assist  # noqa: E402


class _FakeHTTPResponse:
    def __init__(self, body: bytes | dict[str, Any], status: int = 200, headers: dict[str, str] | None = None) -> None:
        if isinstance(body, dict):
            self._raw = json.dumps(body).encode("utf-8")
        else:
            self._raw = bytes(body)
        self.status = status
        self.headers = headers or {"Content-Type": "application/json"}
        self.read_sizes: list[int | None] = []

    def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        if size is None or size < 0:
            return self._raw
        return self._raw[:size]

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb_arg: Any) -> bool:
        return False


def _reset_all_breakers() -> None:
    ollama_helpers.reset_ollama_circuit_breaker()
    integrations.reset_embed_circuit_breaker()
    colab_cad_client.reset_cad_circuit_breakers()
    flightdeck_app.reset_jwks_cache()


# ---------------------------------------------------------------------------
# 1. Ollama half-open probe release on empty model resolution
# ---------------------------------------------------------------------------


def test_ollama_chat_releases_half_open_probe_on_empty_model_and_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_all_breakers()
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_MODEL", "")
    monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "12")

    # Force breaker into open state with expired cooldown so next call acquires half-open probe
    with ollama_helpers._BREAKER_LOCK:
        ollama_helpers._BREAKER_STATE["state"] = "open"
        ollama_helpers._BREAKER_STATE["trip_until"] = time.monotonic() - 1.0
        ollama_helpers._BREAKER_STATE["probe_in_flight"] = False
        ollama_helpers._BREAKER_STATE["tags_cache"] = (0.0, [])

    tags_models: list[dict[str, str]] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        if req.full_url.endswith("/api/tags"):
            return _FakeHTTPResponse({"models": list(tags_models)})
        if req.full_url.endswith("/api/chat"):
            return _FakeHTTPResponse(
                {"model": "qwen2.5:3b-instruct", "message": {"role": "assistant", "content": "recovered"}}
            )
        raise AssertionError(f"Unexpected URL: {req.full_url}")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    try:
        # Half-open probe sees empty /api/tags and empty preferred model
        res = ollama_helpers.ollama_chat([{"role": "user", "content": "ping"}], model="")
        assert res["ok"] is False
        assert res["error"] == "ollama_unavailable"

        # Probe slot MUST be released and breaker re-opened for cooldown (never wedged in half_open)
        with ollama_helpers._BREAKER_LOCK:
            assert ollama_helpers._BREAKER_STATE["probe_in_flight"] is False
            assert ollama_helpers._BREAKER_STATE["state"] == "open"
            assert ollama_helpers._BREAKER_STATE["trip_until"] > time.monotonic()

        # Once cooldown expires and Ollama loads a model, subsequent call recovers automatically
        with ollama_helpers._BREAKER_LOCK:
            ollama_helpers._BREAKER_STATE["trip_until"] = time.monotonic() - 1.0
            ollama_helpers._BREAKER_STATE["tags_cache"] = (0.0, [])
        tags_models.append({"name": "qwen2.5:3b-instruct"})

        recovered = ollama_helpers.ollama_chat([{"role": "user", "content": "ping"}], model="")
        assert recovered["ok"] is True
        assert recovered["content"] == "recovered"
        with ollama_helpers._BREAKER_LOCK:
            assert ollama_helpers._BREAKER_STATE["state"] == "closed"
            assert ollama_helpers._BREAKER_STATE["probe_in_flight"] is False
    finally:
        _reset_all_breakers()


def test_ollama_generate_releases_half_open_probe_on_empty_model_and_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_all_breakers()
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_MODEL", "")
    monkeypatch.setenv("OLLAMA_CIRCUIT_COOLDOWN", "10")

    with ollama_helpers._BREAKER_LOCK:
        ollama_helpers._BREAKER_STATE["state"] = "open"
        ollama_helpers._BREAKER_STATE["trip_until"] = time.monotonic() - 1.0
        ollama_helpers._BREAKER_STATE["probe_in_flight"] = False
        ollama_helpers._BREAKER_STATE["tags_cache"] = (0.0, [])

    tags_models: list[dict[str, str]] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        if req.full_url.endswith("/api/tags"):
            return _FakeHTTPResponse({"models": list(tags_models)})
        if req.full_url.endswith("/api/generate"):
            return _FakeHTTPResponse({"response": "Zero Drift Fixture"})
        raise AssertionError(f"Unexpected URL: {req.full_url}")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    try:
        raw, src = ollama_helpers._ollama_generate("Generate a title")
        assert (raw, src) == ("", "fallback")

        with ollama_helpers._BREAKER_LOCK:
            assert ollama_helpers._BREAKER_STATE["probe_in_flight"] is False
            assert ollama_helpers._BREAKER_STATE["state"] == "open"
            assert ollama_helpers._BREAKER_STATE["trip_until"] > time.monotonic()

        # Simulate cooldown expiry + model loaded
        with ollama_helpers._BREAKER_LOCK:
            ollama_helpers._BREAKER_STATE["trip_until"] = time.monotonic() - 1.0
            ollama_helpers._BREAKER_STATE["tags_cache"] = (0.0, [])
        tags_models.append({"name": "qwen2.5:3b-instruct"})

        raw2, src2 = ollama_helpers._ollama_generate("Generate a title")
        assert (raw2, src2) == ("Zero Drift Fixture", "ollama")
        with ollama_helpers._BREAKER_LOCK:
            assert ollama_helpers._BREAKER_STATE["state"] == "closed"
            assert ollama_helpers._BREAKER_STATE["probe_in_flight"] is False
    finally:
        _reset_all_breakers()


# ---------------------------------------------------------------------------
# 2. Shared bounded finite float parsers & Gemini embedding env hardening
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_val", ["", "   ", "-5", "0", "nan", "NaN", "inf", "-inf", "abc"])
def test_shared_float_parsers_reject_malformed_and_clamp_timeouts(
    monkeypatch: pytest.MonkeyPatch,
    bad_val: str,
) -> None:
    monkeypatch.setenv("TEST_POS_FLOAT", bad_val)
    assert ollama_helpers.parse_positive_float_env("TEST_POS_FLOAT", 7.5) == 7.5
    assert ollama_helpers.parse_timeout_env("TEST_POS_FLOAT", 6.0) == 6.0

    monkeypatch.setenv("TEST_NONNEG_FLOAT", bad_val)
    expected_nonneg = 0.0 if bad_val == "0" else 30.0
    assert ollama_helpers.parse_non_negative_float_env("TEST_NONNEG_FLOAT", 30.0) == expected_nonneg

    monkeypatch.setenv("TEST_POS_FLOAT", "120.0")
    assert ollama_helpers.parse_timeout_env("TEST_POS_FLOAT", 6.0) == 15.0
    monkeypatch.setenv("TEST_POS_FLOAT", "0.05")
    assert ollama_helpers.parse_timeout_env("TEST_POS_FLOAT", 6.0) == 0.5


@pytest.mark.parametrize("bad_val", ["", "-3", "0", "nan", "inf", "-inf", "not-a-number", "999"])
def test_gemini_embeddings_handle_malformed_and_oversized_env_vars(
    monkeypatch: pytest.MonkeyPatch,
    bad_val: str,
) -> None:
    _reset_all_breakers()
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("GEMINI_EMBED_TIMEOUT", bad_val)
    monkeypatch.setenv("GEMINI_CIRCUIT_COOLDOWN", bad_val)

    recorded_timeouts: list[float] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        recorded_timeouts.append(timeout)
        if req.full_url.endswith(":embedContent"):
            return _FakeHTTPResponse({"embedding": {"values": [0.1] * 768}})
        if req.full_url.endswith(":batchEmbedContents"):
            return _FakeHTTPResponse({"embeddings": [{"values": [0.2] * 768}]})
        raise AssertionError(f"Unexpected URL: {req.full_url}")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    try:
        vec, src = integrations.embed_gemini_768("hello")
        assert len(vec) == 768
        assert src == integrations.SHARED_REQUIRED_EMBED_MODEL

        batch = integrations.embed_gemini_batch(["hello"])
        assert len(batch) == 1 and len(batch[0][0]) == 768

        assert len(recorded_timeouts) == 2
        for t in recorded_timeouts:
            assert 0.5 <= t <= 15.0
            if bad_val == "999":
                assert t == 15.0
            else:
                assert t == 6.0
    finally:
        _reset_all_breakers()


# ---------------------------------------------------------------------------
# 3. Billing, JWKS, and JWT env parsing in backend/app.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_val", ["", "-2", "0", "nan", "inf", "not-a-number", "120"])
def test_billing_and_jwks_timeout_ttl_env_vars_are_bounded_and_never_crash(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bad_val: str,
) -> None:
    _reset_all_breakers()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()

    monkeypatch.setenv("N8N_BILLING_CHECKOUT_PORTAL_URL", "https://n8n.example/webhook/billing")
    monkeypatch.setenv("FLIGHTDECK_BILLING_HMAC_SECRET", "test-hmac-secret")
    monkeypatch.setenv("N8N_INTERNAL_SERVICE_TOKEN", "test-n8n-bearer-token")
    monkeypatch.setenv("N8N_BILLING_TIMEOUT", bad_val)
    monkeypatch.setenv("OIDC_JWKS_TIMEOUT", bad_val)
    monkeypatch.setenv("CF_ACCESS_JWKS_TIMEOUT", bad_val)
    monkeypatch.setenv("OIDC_JWKS_TTL", bad_val)
    monkeypatch.setenv("CF_ACCESS_JWKS_TTL", bad_val)

    recorded: list[tuple[str, float]] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        recorded.append((req.full_url, timeout))
        if "billing" in req.full_url:
            return _FakeHTTPResponse({"url": "https://checkout.stripe.example/cs_123", "session_id": "cs_123"})
        return _FakeHTTPResponse({"keys": [{"kty": "RSA", "kid": "k1", "n": "AQAB", "e": "AQAB"}]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    try:
        code, body = flightdeck_app.request_n8n_billing_session(
            "checkout",
            {"plan_code": "starter", "seats": 1},
            tenant_id="tenant-billing-test",
        )
        assert code == 200 and body["ok"] is True

        keys_cf = flightdeck_app._fetch_cf_jwks("https://team.cloudflareaccess.com/cdn-cgi/access/certs", force_refresh=True)
        keys_oidc = flightdeck_app._fetch_oidc_jwks("https://idp.example/.well-known/jwks.json", force_refresh=True)
        assert len(keys_cf) == 1 and len(keys_oidc) == 1

        assert len(recorded) == 3
        for url, timeout in recorded:
            assert 0.5 <= timeout <= 15.0, (url, timeout)
            if bad_val == "120":
                assert timeout == 15.0
    finally:
        _reset_all_breakers()


@pytest.mark.parametrize("bad_val", ["", "-10", "nan", "inf", "-inf", "not-a-number"])
def test_jwt_leeway_and_max_lifetime_env_vars_do_not_raise_value_error(
    monkeypatch: pytest.MonkeyPatch,
    bad_val: str,
) -> None:
    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", "team.cloudflareaccess.com")
    monkeypatch.setenv("CF_ACCESS_AUD", "aud-1")
    monkeypatch.setenv("CF_ACCESS_JWT_LEEWAY", bad_val)
    monkeypatch.setenv("CF_ACCESS_MAX_TOKEN_LIFETIME", bad_val)

    # Invalid CF_ACCESS_MAX_TOKEN_LIFETIME (non-empty) fails closed cleanly; empty falls back to default.
    # Neither raises ValueError.
    ok_cf, reason_cf, claims_cf = flightdeck_app.verify_cf_access_jwt("not.a.jwt")
    assert ok_cf is False
    assert claims_cf is None
    assert isinstance(reason_cf, str) and reason_cf

    monkeypatch.setenv("OIDC_ISSUER", "https://idp.example")
    monkeypatch.setenv("OIDC_AUDIENCE", "flightdeck-api")
    monkeypatch.setenv("OIDC_JWT_LEEWAY", bad_val)
    monkeypatch.setenv("OIDC_MAX_TOKEN_LIFETIME", bad_val)

    ok_oidc, principal_oidc, reason_oidc = flightdeck_app.verify_oidc_jwt("not.a.jwt")
    assert ok_oidc is False
    assert principal_oidc is None
    assert isinstance(reason_oidc, str) and reason_oidc


# ---------------------------------------------------------------------------
# 4. GEMINI_CAD_MODEL="" fallback in backend/colab_cad_client.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("empty_model", ["", "   "])
def test_colab_cad_client_empty_gemini_cad_model_falls_back_to_default(
    monkeypatch: pytest.MonkeyPatch,
    empty_model: str,
) -> None:
    _reset_all_breakers()
    monkeypatch.setattr(
        colab_cad_client.flightdeck_db,
        "get_matter",
        lambda mid: {"matter_id": mid, "isolated": False},
    )

    monkeypatch.delenv("FLIGHTDECK_COLAB_URL", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("GEMINI_CAD_MODEL", empty_model)

    captured_urls: list[str] = []

    def fake_post_json(
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        captured_urls.append(url)
        return {"candidates": [{"content": {"parts": [{"text": "cube([10,10,10]);"}]}}]}

    monkeypatch.setattr(colab_cad_client, "_post_json", fake_post_json)

    try:
        res = colab_cad_client.generate_cad("10mm cube", matter_id="MAT-20261228-901", isolated=False)
        assert res["backend"] == "gemini"
        assert res["model"] == "gemini-2.5-flash"
        assert len(captured_urls) == 1
        assert "/models/gemini-2.5-flash:generateContent" in captured_urls[0]
    finally:
        _reset_all_breakers()


# ---------------------------------------------------------------------------
# 5. Shared monotonic deadline across redirect hops & IPs in onboarding_assist.py
# ---------------------------------------------------------------------------


def test_scrape_public_website_enforces_shared_deadline_across_ips_and_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Controlled monotonic clock so the test is deterministic and instant
    clock = [1000.0]
    monkeypatch.setattr(onboarding_assist.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(onboarding_assist, "SCRAPE_TIMEOUT_SECONDS", 8.0)

    # Case A: Multiple resolved IPs share one 8.0s deadline instead of resetting 8.0s per IP
    monkeypatch.setattr(
        onboarding_assist,
        "validate_public_https_url",
        lambda u: (u, "slow.example", ["93.184.216.34", "93.184.216.35", "93.184.216.36"]),
    )

    seen_ip_timeouts: list[tuple[str, float]] = []

    class _SlowIPConn:
        def __init__(self, hostname: str, pinned_ip: str, *, port: int = 443, timeout: float = 8.0, context: Any = None) -> None:
            self.pinned_ip = pinned_ip
            self.timeout = timeout
            seen_ip_timeouts.append((pinned_ip, timeout))

        def request(self, method: str, target_path: str, headers: dict[str, str] | None = None) -> None:
            # First IP consumes 5.0s and times out; second IP consumes 3.5s and exhausts deadline
            if self.pinned_ip == "93.184.216.34":
                clock[0] += 5.0
                raise TimeoutError("ip1 timed out")
            clock[0] += 3.5
            raise TimeoutError("ip2 timed out")

        def close(self) -> None:
            pass

    monkeypatch.setattr(onboarding_assist, "_PinnedHTTPSConnection", _SlowIPConn)

    with pytest.raises(ValueError, match="timed out"):
        onboarding_assist.scrape_public_website("https://slow.example/")

    # Third IP must NOT be attempted once shared 8.0s deadline is exhausted
    assert [ip for ip, _ in seen_ip_timeouts] == ["93.184.216.34", "93.184.216.35"]
    assert seen_ip_timeouts[0][1] == pytest.approx(8.0)
    assert seen_ip_timeouts[1][1] == pytest.approx(3.0)

    # Case B: Multiple redirect hops share one 8.0s deadline
    clock[0] = 2000.0
    hop_timeouts: list[float] = []

    def fake_validate_redir(u: str) -> tuple[str, str, list[str]]:
        return (u, "redir.example", ["93.184.216.34"])

    monkeypatch.setattr(onboarding_assist, "validate_public_https_url", fake_validate_redir)

    class _SlowRedirectConn:
        def __init__(self, hostname: str, pinned_ip: str, *, port: int = 443, timeout: float = 8.0, context: Any = None) -> None:
            self.timeout = timeout
            hop_timeouts.append(timeout)

        def request(self, method: str, target_path: str, headers: dict[str, str] | None = None) -> None:
            # Each redirect hop consumes 4.5s; hop 2 exhausts the 8.0s budget before hop 3
            clock[0] += 4.5

        def getresponse(self) -> Any:
            class _Resp:
                status = 302
                headers = {"Location": f"https://redir.example/hop-{len(hop_timeouts)}"}

                def read(self, n: int = -1) -> bytes:
                    return b""

            return _Resp()

        def close(self) -> None:
            pass

    monkeypatch.setattr(onboarding_assist, "_PinnedHTTPSConnection", _SlowRedirectConn)

    with pytest.raises(ValueError, match="timed out"):
        onboarding_assist.scrape_public_website("https://redir.example/start")

    assert len(hop_timeouts) == 2
    assert hop_timeouts[0] == pytest.approx(8.0)
    assert hop_timeouts[1] == pytest.approx(3.5)


# ---------------------------------------------------------------------------
# 6. _call_gemini_json hardening in backend/whitelabel/onboarding_assist.py
# ---------------------------------------------------------------------------


def test_call_gemini_json_empty_candidates_byte_cap_timeout_cap_and_cooldown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_all_breakers()
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    captured_timeouts: list[float] = []
    captured_responses: list[_FakeHTTPResponse] = []

    try:
        # 1. Empty candidates list handled cleanly + timeout clamped to 15.0s
        def fake_empty_candidates(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
            captured_timeouts.append(timeout)
            resp = _FakeHTTPResponse({"candidates": []})
            captured_responses.append(resp)
            return resp

        monkeypatch.setattr(urllib.request, "urlopen", fake_empty_candidates)
        res_empty = onboarding_assist._call_gemini_json(
            "system",
            [{"role": "user", "content": "hello"}],
            timeout=99.0,
        )
        assert res_empty["ok"] is False
        assert res_empty["error"] == "gemini_empty_response"
        assert captured_timeouts[-1] == 15.0
        assert captured_responses[-1].read_sizes == [onboarding_assist.MAX_GEMINI_RESPONSE_BYTES + 1]

        # 2. Oversized response body is rejected by byte cap
        monkeypatch.setattr(onboarding_assist, "MAX_GEMINI_RESPONSE_BYTES", 64)

        def fake_oversized(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
            return _FakeHTTPResponse(b"{" + b"a" * 200 + b"}")

        monkeypatch.setattr(urllib.request, "urlopen", fake_oversized)
        res_big = onboarding_assist._call_gemini_json("system", [{"role": "user", "content": "hello"}])
        assert res_big["ok"] is False
        assert res_big["error"] == "gemini_request_failed"
        assert "byte limit" in res_big["message"].lower()

        # 3. Respects Gemini cooldown state without calling urlopen
        colab_cad_client._trip_cad_backend_cooldown("gemini", "GEMINI_CAD_CIRCUIT_COOLDOWN")

        def forbid_urlopen(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("urlopen must not be called while Gemini cooldown is active")

        monkeypatch.setattr(urllib.request, "urlopen", forbid_urlopen)
        res_cool = onboarding_assist._call_gemini_json("system", [{"role": "user", "content": "hello"}])
        assert res_cool["ok"] is False
        assert res_cool["error"] == "gemini_circuit_open"

        # 4. Also respects integrations Gemini embed cooldown
        colab_cad_client.reset_cad_circuit_breakers()
        with integrations._CIRCUIT_LOCK:
            integrations._set_gemini_embed_trip_until(time.monotonic() + 30.0)
        res_cool2 = onboarding_assist._call_gemini_json("system", [{"role": "user", "content": "hello"}])
        assert res_cool2["ok"] is False
        assert res_cool2["error"] == "gemini_circuit_open"
    finally:
        _reset_all_breakers()


# ---------------------------------------------------------------------------
# 7. asset_generator.py Gemini image timeout cap, read bounds, and cooldown
# ---------------------------------------------------------------------------


def test_asset_generator_timeout_cap_bounded_reads_and_cooldown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_all_breakers()
    assert asset_generator.DEFAULT_GEMINI_IMAGE_TIMEOUT <= 15.0

    valid_png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + b"\x00" * 16
    valid_payload = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "inlineData": {
                                "mimeType": "image/png",
                                "data": base64.b64encode(valid_png).decode("ascii"),
                            }
                        }
                    ]
                }
            }
        ]
    }

    captured_timeouts: list[float] = []
    captured_responses: list[_FakeHTTPResponse] = []

    try:
        # 1. Timeout > 15.0s is clamped to 15.0s and reads are bounded
        def fake_ok(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
            captured_timeouts.append(timeout)
            resp = _FakeHTTPResponse(valid_payload)
            captured_responses.append(resp)
            return resp

        monkeypatch.setattr(urllib.request, "urlopen", fake_ok)
        raw, mime = asset_generator._call_gemini_image_api(
            "minimalist mark",
            model="gemini-2.5-flash-image",
            api_key="test-key",
            timeout=60.0,
        )
        assert raw == valid_png and mime == "image/png"
        assert captured_timeouts[-1] == 15.0
        assert captured_responses[-1].read_sizes == [asset_generator.MAX_GEMINI_IMAGE_RESPONSE_BYTES + 1]

        # 2. Oversized image response is rejected
        monkeypatch.setattr(asset_generator, "MAX_GEMINI_IMAGE_RESPONSE_BYTES", 64)
        monkeypatch.setattr(
            urllib.request,
            "urlopen",
            lambda req, timeout=0.0: _FakeHTTPResponse(b"{" + b"x" * 200 + b"}"),
        )
        with pytest.raises(asset_generator.GenerativeProviderError, match="byte limit"):
            asset_generator._call_gemini_image_api(
                "minimalist mark",
                model="gemini-2.5-flash-image",
                api_key="test-key",
            )

        # 3. Empty candidates guard
        monkeypatch.setattr(asset_generator, "MAX_GEMINI_IMAGE_RESPONSE_BYTES", 1024 * 1024)
        monkeypatch.setattr(
            urllib.request,
            "urlopen",
            lambda req, timeout=0.0: _FakeHTTPResponse({"candidates": []}),
        )
        with pytest.raises(asset_generator.GenerativeProviderError, match="no candidates"):
            asset_generator._call_gemini_image_api(
                "minimalist mark",
                model="gemini-2.5-flash-image",
                api_key="test-key",
            )

        # 4. Respects existing Gemini cooldown without calling urlopen
        colab_cad_client._trip_cad_backend_cooldown("gemini", "GEMINI_CAD_CIRCUIT_COOLDOWN")

        def forbid_urlopen(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("urlopen must not be called while Gemini cooldown is active")

        monkeypatch.setattr(urllib.request, "urlopen", forbid_urlopen)
        with pytest.raises(asset_generator.GenerativeProviderError, match="cooldown"):
            asset_generator._call_gemini_image_api(
                "minimalist mark",
                model="gemini-2.5-flash-image",
                api_key="test-key",
            )
    finally:
        _reset_all_breakers()
