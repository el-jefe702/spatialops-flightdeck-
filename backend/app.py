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

STATE_LOCK = db.STATE_LOCK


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

        if path.startswith("/api/matters/") and path.endswith("/reinject"):
            parts = path.strip("/").split("/")
            if len(parts) == 4:
                matter_id = parts[2]
                payload = body if isinstance(body, dict) else {}
                status_code, result = handle_reinject(matter_id, payload)
                self._send_json(status_code, result)
                return
        self._send_json(404, {"error": "not_found", "path": path})


def handle_reinject(matter_id: str, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """Upsert a Stage 01 inference payload into a matter and advance it to the next stage."""
    import re
    mid = str(matter_id or "").strip()
    if not re.fullmatch(r"MAT-\d{8}-\d{3}", mid):
        return 400, {"error": "invalid_matter_id", "matter_id": mid}
    body_mid = str(payload.get("matter_id") or mid).strip()
    if body_mid != mid:
        return 409, {"error": "matter_id_mismatch", "path": mid, "body": body_mid}
    m = re.match(r"(\d{2}[a-z]?)", str(payload.get("next_stage") or "02"))
    next_code = m.group(1) if m else "02"
    specs = payload.get("locked_specs") or []
    summary = str(payload.get("inference_summary") or "")
    if specs:
        summary = summary + "\n\nLocked specs:\n" + "\n".join(f"- {s}" for s in specs)
    update: Dict[str, Any] = {
        "matter_id": mid,
        "entity": str(payload.get("entity") or "SpatialOps"),
        "nickname": str(payload.get("nickname") or ""),
        "intake_summary": summary.strip(),
        "revision": str(payload.get("revision") or "v1.1"),
        "selectedStage": next_code,
        "discovery_json": payload,
        "gates": {"01": "LOCKED", next_code: "ACTIVE"},
        "event": f"Re-injected Stage {payload.get('source_stage', '01')} inference -> {payload.get('next_stage', next_code)}.",
    }
    with STATE_LOCK:
        state = db.update_state(update)
    return 200, {"ok": True, "matter_id": mid, "selectedStage": next_code, "state": state}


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

