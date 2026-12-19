#!/usr/bin/env python3
"""
SpatialOps Flight Deck -- Live Telemetry, Multi-Matter SQLite WAL & RSI Control API
Listens on 127.0.0.1:8081 inside the FlightDeck container (reverse-proxied by Nginx at /api/*).
Enforces defense-in-depth Cloudflare Access JWT assertion check on tunnel requests.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(SCRIPT_DIR))
sys.path.insert(0, SCRIPT_DIR)
sys.path.insert(0, os.path.join(PROJECT_DIR, "scripts"))

import db  # noqa: E402
import ollama_helpers  # noqa: E402
import routes_get  # noqa: E402
import routes_stage01  # noqa: E402
import routes_stage02  # noqa: E402
import routes_stage02c_04  # noqa: E402

STATE_LOCK = threading.Lock()


def check_request_auth(headers: Any, path: str) -> Tuple[bool, int, Dict[str, str]]:
    """Defense-in-depth auth guard for /api/* routes behind Cloudflare Tunnel."""
    clean_path = (path or "").split("?", 1)[0]
    if clean_path == "/api/health":
        return True, 200, {}

    expected_tok = os.environ.get("FLIGHTDECK_API_TOKEN", "").strip()
    req_tok = str(headers.get("X-FlightDeck-Token") or "").strip()
    auth_hdr = str(headers.get("Authorization") or "").strip()
    token_ok = bool(expected_tok and (req_tok == expected_tok or auth_hdr == f"Bearer {expected_tok}"))
    if token_ok:
        return True, 200, {}

    is_tunnel = bool(headers.get("Cf-Ray") or headers.get("Cf-Connecting-Ip"))
    require_cf = os.environ.get("REQUIRE_CF_ACCESS_JWT", "true").strip().lower() not in {"0", "false", "no"}
    if is_tunnel and require_cf:
        has_cf_assertion = bool(
            str(headers.get("Cf-Access-Jwt-Assertion") or "").strip()
            or str(headers.get("Cf-Access-Authenticated-User-Email") or "").strip()
        )
        if not has_cf_assertion:
            return (
                False,
                403,
                {
                    "error": "CF_ACCESS_REQUIRED",
                    "message": "Cloudflare Zero Trust Access assertion required for tunnel /api/* requests.",
                },
            )
        return True, 200, {}

    if expected_tok:
        return (
            False,
            401,
            {
                "error": "UNAUTHORIZED",
                "message": "Valid X-FlightDeck-Token or Bearer token required.",
            },
        )
    return True, 200, {}


class FlightDeckAPIHandler(BaseHTTPRequestHandler):
    server_version = "SpatialOpsFlightDeckAPI/1.2"
    _ollama_generate = staticmethod(ollama_helpers._ollama_generate)
    _generate_nickname = staticmethod(ollama_helpers._generate_nickname)
    _estimate_entity_quote = staticmethod(ollama_helpers._estimate_entity_quote)

    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            self.wfile.write(raw)

    def do_HEAD(self) -> None:
        self._handle_get(send_body=False)

    def _read_json_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(min(length, 20_971_520))
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def do_GET(self) -> None:
        self._handle_get(send_body=True)

    def _handle_get(self, send_body: bool = True) -> None:
        ok, code, err = check_request_auth(self.headers, self.path)
        if not ok:
            self._send_json(code, err, send_body=send_body)
            return
        routes_get.handle_get(self, send_body=send_body)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        ok, code, err = check_request_auth(self.headers, path)
        if not ok:
            self._send_json(code, err)
            return
        body = self._read_json_body()

        if routes_stage01.handle_post_stage01(self, path, body) is not False:
            return
        if routes_stage02.handle_post_stage02(self, path, body) is not False:
            return
        if routes_stage02c_04.handle_post_stage02c_04(self, path, body) is not False:
            return

        self._send_json(404, {"error": "not_found", "path": path})


def main() -> None:
    host = os.environ.get("FLIGHTDECK_API_HOST", "127.0.0.1")
    port = int(os.environ.get("FLIGHTDECK_API_PORT", "8081"))
    with STATE_LOCK:
        db.init_db()
    server = ThreadingHTTPServer((host, port), FlightDeckAPIHandler)
    print(f"[flightdeck-api] Listening on http://{host}:{port} (SQLite WAL)", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
