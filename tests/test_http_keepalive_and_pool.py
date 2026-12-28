"""Regression tests for HTTP/1.1 keep-alive, bounded ThreadPoolExecutor server, and Nginx upstream pool."""
from __future__ import annotations

import http.client
import http.server
import json
import re
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from backend import app as flightdeck_app
from backend import db as flightdeck_db


class _AcceptCountingServer(flightdeck_app.BoundedThreadingHTTPServer):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.accept_count = 0
        self._accept_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def get_request(self) -> tuple[socket.socket, Any]:
        req, addr = super().get_request()
        with self._accept_lock:
            self.accept_count += 1
        return req, addr


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("FLIGHTDECK_OIDC_ISSUER", raising=False)
    monkeypatch.delenv("FLIGHTDECK_OIDC_JWKS_URL", raising=False)
    with flightdeck_app.STATE_LOCK:
        flightdeck_db.init_db()


def test_http11_keepalive_reuses_single_tcp_connection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """FlightDeckAPIHandler advertises HTTP/1.1 and serves sequential requests over one TCP socket."""
    _init_temp_db(monkeypatch, tmp_path)
    assert flightdeck_app.FlightDeckAPIHandler.protocol_version == "HTTP/1.1"
    assert flightdeck_app.FlightDeckAPIHandler.disable_nagle_algorithm is True

    server = _AcceptCountingServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            for idx in range(5):
                conn.request("GET", "/api/health")
                resp = conn.getresponse()
                body = resp.read()
                assert resp.status == 200, f"request {idx} failed with {resp.status}"
                assert resp.version == 11
                assert resp.getheader("Content-Length") == str(len(body))
                assert json.loads(body.decode("utf-8"))["status"] == "ok"

            # HEAD request over the same persistent connection
            conn.request("HEAD", "/api/health")
            head_resp = conn.getresponse()
            head_body = head_resp.read()
            assert head_resp.status == 200
            assert head_resp.version == 11
            assert head_body == b""
            assert int(head_resp.getheader("Content-Length") or "0") > 0

            # 404 JSON error response over the same persistent connection
            conn.request("GET", "/api/nonexistent-keepalive-probe")
            err_resp = conn.getresponse()
            err_body = err_resp.read()
            assert err_resp.status == 404
            assert err_resp.version == 11
            assert err_resp.getheader("Content-Length") == str(len(err_body))

            # Follow-up 200 after 404 proves framing remained synchronized
            conn.request("GET", "/api/health")
            after_resp = conn.getresponse()
            after_body = after_resp.read()
            assert after_resp.status == 200
            assert json.loads(after_body.decode("utf-8"))["status"] == "ok"
        finally:
            conn.close()

        assert server.accept_count == 1
    finally:
        server.shutdown()
        server.server_close()


def test_http11_idle_timeout_closes_idle_connection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Idle HTTP/1.1 persistent connections close cleanly after FLIGHTDECK_HTTP_IDLE_TIMEOUT."""
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("FLIGHTDECK_HTTP_IDLE_TIMEOUT", "0.2")

    server = _AcceptCountingServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", "/api/health")
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 200
            raw_sock = conn.sock
            assert raw_sock is not None

            # Wait past the 0.2s idle timeout and confirm server closed its end (EOF)
            raw_sock.settimeout(2.0)
            time.sleep(0.35)
            eof_bytes = raw_sock.recv(16)
            assert eof_bytes == b""
        finally:
            conn.close()
    finally:
        server.shutdown()
        server.server_close()


def test_early_rejection_with_unconsumed_body_sends_connection_close(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Rejecting a request before reading its body sets Connection: close to prevent framing drift."""
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "false")

    server = _AcceptCountingServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            payload = json.dumps({"title": "unauthenticated"}).encode("utf-8")
            conn.request(
                "POST",
                "/api/matters",
                body=payload,
                headers={"Content-Type": "application/json", "Content-Length": str(len(payload))},
            )
            resp = conn.getresponse()
            body = resp.read()
            assert resp.status == 403
            assert resp.getheader("Content-Length") == str(len(body))
            assert (resp.getheader("Connection") or "").lower() == "close"
        finally:
            conn.close()
    finally:
        server.shutdown()
        server.server_close()


def test_bounded_server_queue_depth_worker_cap_and_clean_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BoundedThreadingHTTPServer sets request_queue_size>=128, bounds concurrency, and shuts down cleanly."""
    assert issubclass(flightdeck_app.BoundedThreadingHTTPServer, http.server.ThreadingHTTPServer)
    assert flightdeck_app.ThreadingHTTPServer is flightdeck_app.BoundedThreadingHTTPServer
    assert flightdeck_app.BoundedThreadingHTTPServer.request_queue_size >= 128
    assert flightdeck_app.BoundedThreadingHTTPServer.daemon_threads is True

    # Default and env-var worker configuration
    monkeypatch.delenv("FLIGHTDECK_HTTP_WORKERS", raising=False)
    assert flightdeck_app._get_http_workers() == 64
    monkeypatch.setenv("FLIGHTDECK_HTTP_WORKERS", "32")
    assert flightdeck_app._get_http_workers() == 32
    monkeypatch.setenv("FLIGHTDECK_HTTP_WORKERS", "invalid")
    assert flightdeck_app._get_http_workers() == 64

    # Verify bounded concurrency with max_workers=2
    active_lock = threading.Lock()
    active_count = 0
    max_observed = 0
    both_running = threading.Event()

    class _SlowHandler(flightdeck_app.FlightDeckAPIHandler):
        def do_GET(self) -> None:
            nonlocal active_count, max_observed
            with active_lock:
                active_count += 1
                if active_count > max_observed:
                    max_observed = active_count
                if active_count == 2:
                    both_running.set()
            time.sleep(0.15)
            with active_lock:
                active_count -= 1
            self._send_json(200, {"ok": True})

    server = flightdeck_app.BoundedThreadingHTTPServer(("127.0.0.1", 0), _SlowHandler, max_workers=2)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    idle_conn: http.client.HTTPConnection | None = None
    try:
        def _one_call() -> int:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                c.request("GET", "/probe", headers={"Connection": "close"})
                r = c.getresponse()
                r.read()
                return r.status
            finally:
                c.close()

        with ThreadPoolExecutor(max_workers=4) as client_pool:
            statuses = list(client_pool.map(lambda _: _one_call(), range(4)))
        assert statuses == [200, 200, 200, 200]
        assert both_running.is_set()
        assert max_observed <= 2

        # Leave a persistent keep-alive connection idle and verify server_close() does not hang for 30s
        idle_conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        idle_conn.request("GET", "/probe")
        r = idle_conn.getresponse()
        r.read()
        assert r.status == 200

        t0 = time.monotonic()
        server.shutdown()
        server.server_close()
        close_elapsed = time.monotonic() - t0
        assert close_elapsed < 2.0, f"server_close() blocked on idle keep-alive socket ({close_elapsed:.2f}s)"
        assert server._executor._shutdown is True
    finally:
        if idle_conn is not None:
            idle_conn.close()
        server.shutdown()
        server.server_close()


def _extract_blocks(text: str, header_pattern: str) -> list[str]:
    blocks: list[str] = []
    for match in re.finditer(header_pattern, text, re.MULTILINE):
        brace_start = text.find("{", match.start())
        assert brace_start != -1
        depth = 0
        end = -1
        for idx in range(brace_start, len(text)):
            ch = text[idx]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = idx + 1
                    break
        assert end != -1, f"Unclosed block matching {header_pattern}"
        blocks.append(text[match.start() : end])
    return blocks


def test_nginx_conf_upstream_keepalive_pool_and_proxy_locations() -> None:
    """nginx.conf defines upstream flightdeck_api keepalive pool and uses it in all 3 API locations."""
    nginx_raw = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    proxy_snippet = (REPO_ROOT / "nginx-proxy-headers.conf").read_text(encoding="utf-8")
    nginx = nginx_raw.replace("include /etc/nginx/snippets/proxy-api-headers.conf;", proxy_snippet)

    upstream_blocks = _extract_blocks(nginx, r"^\s*upstream\s+flightdeck_api\s*\{")
    assert len(upstream_blocks) == 1, "Expected exactly one upstream flightdeck_api block in nginx.conf"
    upstream = upstream_blocks[0]
    assert "server 127.0.0.1:8081;" in upstream

    ka_match = re.search(r"\bkeepalive\s+(\d+)\s*;", upstream)
    assert ka_match is not None, "Missing keepalive directive in upstream flightdeck_api"
    keepalive_conns = int(ka_match.group(1))
    assert 0 < keepalive_conns < flightdeck_app.DEFAULT_HTTP_WORKERS

    kat_match = re.search(r"\bkeepalive_timeout\s+(\d+)s\s*;", upstream)
    assert kat_match is not None, "Missing keepalive_timeout directive in upstream flightdeck_api"
    keepalive_timeout_s = int(kat_match.group(1))
    assert 0 < keepalive_timeout_s < flightdeck_app.DEFAULT_HTTP_IDLE_TIMEOUT_SECONDS

    # Verify all three proxy locations route through http://flightdeck_api/ with HTTP/1.1 and empty Connection header
    api_locations = _extract_blocks(nginx, r"^\s*location\s+/api/\s*\{")
    assert len(api_locations) == 2, "Expected default and wildcard tenant location /api/ blocks"
    for loc in api_locations:
        assert "proxy_pass http://flightdeck_api/api/;" in loc
        assert "proxy_http_version 1.1;" in loc
        assert 'proxy_set_header Connection "";' in loc
        assert "include /etc/nginx/snippets/security-headers.conf;" in loc
        assert 'add_header Cache-Control "no-store";' in loc

    manifest_locations = _extract_blocks(nginx, r"^\s*location\s+=\s+/site\.webmanifest\s*\{")
    proxied_manifests = [loc for loc in manifest_locations if "proxy_pass" in loc]
    assert len(proxied_manifests) == 1, "Expected one proxied location = /site.webmanifest block"
    manifest_loc = proxied_manifests[0]
    assert "proxy_pass http://flightdeck_api/api/tenant/manifest;" in manifest_loc
    assert "proxy_http_version 1.1;" in manifest_loc
    assert 'proxy_set_header Connection "";' in manifest_loc
    assert "include /etc/nginx/snippets/security-headers.conf;" in manifest_loc
    assert 'add_header Cache-Control "no-store";' in manifest_loc
