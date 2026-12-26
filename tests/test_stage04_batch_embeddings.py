"""Regression tests for Stage 04 batch embeddings, Gemini circuit breaker, and Qdrant caching."""
from __future__ import annotations

import io
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from backend import integrations as integ  # noqa: E402


class _FakeResponse:
    def __init__(self, payload: Dict[str, Any], status: int = 200) -> None:
        self._raw = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *args: Any) -> None:
        return None


def test_push_two_tier_uses_batch_endpoints_and_collection_cache(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    integ.reset_embed_circuit_breaker()
    integ.reset_qdrant_collection_cache()

    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-qdrant-key")
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    calls: List[tuple[str, str]] = []

    def fake_urlopen(req: Any, timeout: float = 0) -> _FakeResponse:
        url = req.full_url
        method = req.get_method()
        calls.append((method, url))
        body = json.loads(req.data.decode("utf-8")) if req.data else {}
        if url.endswith("/api/embed"):
            n = len(body["input"])
            return _FakeResponse({"embeddings": [[0.2] * 768 for _ in range(n)]})
        if ":batchEmbedContents" in url:
            n = len(body["requests"])
            return _FakeResponse({"embeddings": [{"values": [0.3] * 768} for _ in range(n)]})
        return _FakeResponse({"status": "ok"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    # 2 documents x 24 chunks = 48 chunks
    long_doc = "\n\n".join(f"Paragraph {i} " + ("x" * 950) for i in range(24))
    docs = [{"id": "d1", "text": long_doc}, {"id": "d2", "text": long_doc}]
    manifest = {
        "matter_slug": "batch_test",
        "entity": "spatialops",
        "qdrant_firewall": "ALLOWED",
    }

    res1 = integ.push_two_tier(manifest, docs, {})
    assert res1["mode"] == "qdrant_pushed"
    assert res1["vault_chunks"] == 48
    assert res1["kb_chunks"] == 48
    assert res1["shared_chunks"] == 48

    # First run: 1 Ollama batch + 1 Gemini batch + 3 collection ensures + 3 point upserts = 8 HTTP calls
    ollama_calls = [u for _, u in calls if "/api/embed" in u]
    gemini_calls = [u for _, u in calls if ":batchEmbedContents" in u]
    assert len(ollama_calls) == 1
    assert len(gemini_calls) == 1
    assert len(calls) == 8

    # Second run (warm collection cache): 1 Ollama batch + 1 Gemini batch + 3 point upserts = 5 HTTP calls
    calls.clear()
    res2 = integ.push_two_tier(manifest, docs, {})
    assert res2["mode"] == "qdrant_pushed"
    assert len(calls) == 5
    assert not any(u.endswith("/collections/client_batch_test_nomic_768d") for _, u in calls)


def test_gemini_circuit_breaker_trips_on_single_timeout_and_stages_pending(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    integ.reset_embed_circuit_breaker()
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("GEMINI_CIRCUIT_COOLDOWN", "30.0")
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.delenv("QDRANT_API_KEY", raising=False)

    gemini_hits = {"n": 0}

    def fake_urlopen(req: Any, timeout: float = 0) -> _FakeResponse:
        url = req.full_url
        if "generativelanguage.googleapis.com" in url:
            gemini_hits["n"] += 1
            raise TimeoutError("gemini timed out")
        body = json.loads(req.data.decode("utf-8")) if req.data else {}
        n = len(body.get("input", []))
        return _FakeResponse({"embeddings": [[0.2] * 768 for _ in range(n)]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    long_doc = "\n\n".join(f"Paragraph {i} " + ("y" * 950) for i in range(24))
    docs = [{"id": "d1", "text": long_doc}, {"id": "d2", "text": long_doc}]
    res = integ.push_two_tier(
        {"matter_slug": "timeout_case", "entity": "spatialops", "qdrant_firewall": "ALLOWED"},
        docs,
        {},
    )
    assert gemini_hits["n"] == 1
    assert res["pending_shared_chunks"] == 48
    pending_file = tmp_path / "data" / "qdrant_stage" / "timeout_case" / "shared_gemini_pending.json"
    assert pending_file.is_file()
    assert len(json.loads(pending_file.read_text(encoding="utf-8"))) == 48

    # Subsequent single call must fast-fail with circuit open without hitting network
    vec, src = integ.embed_gemini_768("another chunk")
    assert vec == []
    assert src == "gemini_circuit_open"
    assert gemini_hits["n"] == 1
    integ.reset_embed_circuit_breaker()


def test_ollama_batch_falls_back_to_legacy_embeddings_on_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    integ.reset_embed_circuit_breaker()
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    seen_urls: List[str] = []

    def fake_urlopen(req: Any, timeout: float = 0) -> _FakeResponse:
        url = req.full_url
        seen_urls.append(url)
        if url.endswith("/api/embed"):
            raise urllib.error.HTTPError(url, 404, "Not Found", hdrs=None, fp=io.BytesIO(b""))
        return _FakeResponse({"embedding": [0.5] * 768})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    out = integ.embed_ollama_batch(["chunk a", "chunk b"])
    assert len(out) == 2
    assert all(src == "ollama" and len(vec) == 768 for vec, src in out)
    assert seen_urls[0].endswith("/api/embed")
    assert seen_urls[1].endswith("/api/embeddings")
    assert seen_urls[2].endswith("/api/embeddings")


def test_qdrant_put_invalidates_cache_and_retries_on_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    integ.reset_qdrant_collection_cache()
    calls: List[str] = []
    upsert_attempts = {"n": 0}

    def fake_urlopen(req: Any, timeout: float = 0) -> _FakeResponse:
        url = req.full_url
        calls.append(url)
        if "/points" in url:
            upsert_attempts["n"] += 1
            if upsert_attempts["n"] == 2:
                raise urllib.error.HTTPError(url, 404, "Collection missing", hdrs=None, fp=io.BytesIO(b""))
        return _FakeResponse({"status": "ok"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    # First put ensures collection and upserts
    integ._qdrant_put("http://127.0.0.1:6333", "secret", "col_a", [{"id": 1, "vector": [0.0] * 768}])
    # Second put hits 404 on cached collection -> re-ensures and retries upsert
    calls.clear()
    res = integ._qdrant_put("http://127.0.0.1:6333", "secret", "col_a", [{"id": 2, "vector": [0.0] * 768}])
    assert res["status"] == "ok"
    assert calls == [
        "http://127.0.0.1:6333/collections/col_a/points?wait=true",
        "http://127.0.0.1:6333/collections/col_a",
        "http://127.0.0.1:6333/collections/col_a/points?wait=true",
    ]


def test_stage04_commit_runs_drive_qdrant_and_two_tier_concurrently(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import threading
    import db
    import routes_stage02c_04

    db.reset_init_state()
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    db.init_db()
    mid = "MAT-20261225-077"
    db.create_matter("internal", mid, entity="SpatialOps", isolated=False, intake_summary="Precision sensor housing")
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}}, allow_quote_approval=True)

    barrier = threading.Barrier(3, timeout=2.0)
    ran: List[str] = []

    def fake_drive(manifest: Dict[str, Any], manifest_path: str) -> Dict[str, Any]:
        barrier.wait()
        ran.append("drive")
        return {"mode": "gdrive_api", "file_id": "f1"}

    def fake_qdrant(manifest: Dict[str, Any], state: Dict[str, Any] | None = None) -> Dict[str, Any]:
        barrier.wait()
        ran.append("qdrant")
        return {"status": "INDEXED", "point_id": 1}

    def fake_two_tier(manifest: Dict[str, Any], docs: list, state: Dict[str, Any]) -> Dict[str, Any]:
        barrier.wait()
        ran.append("two_tier")
        return {"mode": "qdrant_pushed", "vault_chunks": 1, "kb_chunks": 1, "shared_chunks": 1}

    monkeypatch.setattr(routes_stage02c_04.integrations, "sync_drive_catalog", fake_drive)
    monkeypatch.setattr(routes_stage02c_04.integrations, "push_qdrant_768d", fake_qdrant)
    monkeypatch.setattr(routes_stage02c_04.integrations, "push_two_tier", fake_two_tier)

    class _FakePostHandler:
        def __init__(self) -> None:
            self.headers: Dict[str, str] = {"X-Tenant-Id": "internal"}
            self.status_code: int | None = None
            self.payload: Any = None

        def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = code
            self.payload = payload

    h = _FakePostHandler()
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage04/commit", {"matter_id": mid})

    assert h.status_code == 200
    assert set(ran) == {"drive", "qdrant", "two_tier"}
    assert set(h.payload.keys()) == {"status", "manifest", "drive", "qdrant", "qdrant_two_tier", "state"}
    assert h.payload["status"] == "COMMITTED"
    assert h.payload["drive"]["mode"] == "gdrive_api"
    assert h.payload["qdrant"]["status"] == "INDEXED"
    assert h.payload["qdrant_two_tier"]["mode"] == "qdrant_pushed"
