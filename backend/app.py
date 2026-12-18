#!/usr/bin/env python3
"""
SpatialOps Flight Deck — Live Telemetry, Webhook Idempotency & RSI Control API
Listens on 127.0.0.1:8081 inside the FlightDeck container (reverse-proxied by Nginx at /api/*).

Endpoints:
  GET  /api/health          -> API + RSI health status
  GET  /api/state           -> Shared pipeline state (entity, classification, gates, triage, events)
  POST /api/state           -> Merge patch into shared pipeline state (persisted to data/pipeline_state.json)
  POST /api/webhook/intake  -> Idempotent Stage 00/03-M1 webhook receiver (SHA-256 replay protection)
  GET  /api/rsi/status      -> Current RSI fitness score, 6-axis breakdown, findings & generation ledger
  POST /api/rsi/run         -> Trigger 1..N recursive self-improvement generations on demand
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.environ.get("FLIGHTDECK_ROOT", os.path.dirname(SCRIPT_DIR))
sys.path.insert(0, os.path.join(PROJECT_DIR, "scripts"))

import recursive_self_improve as rsi  # noqa: E402

STATE_LOCK = threading.Lock()
SEEN_WEBHOOK_KEYS: Dict[str, str] = {}


class FlightDeckAPIHandler(BaseHTTPRequestHandler):
    server_version = "SpatialOpsFlightDeckAPI/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Quiet standard access logs unless error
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
        raw = self.rfile.read(min(length, 1_048_576))
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def do_GET(self) -> None:
        self._handle_get(send_body=True)

    def _handle_get(self, send_body: bool = True) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            with STATE_LOCK:
                status = rsi.get_rsi_status()
            self._send_json(
                200,
                {
                    "status": "ok",
                    "service": "spatialops-flightdeck-api",
                    "rsi_generation": status.get("generation", 0),
                    "fitness_score": status.get("current_score", 0.0),
                },
                send_body=send_body,
            )
            return

        if path == "/api/state":
            with STATE_LOCK:
                state = rsi.get_pipeline_state()
            self._send_json(200, state, send_body=send_body)
            return

        if path == "/api/rsi/status":
            with STATE_LOCK:
                status = rsi.get_rsi_status()
            self._send_json(200, status, send_body=send_body)
            return

        self._send_json(404, {"error": "not_found", "path": path}, send_body=send_body)

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        body = self._read_json_body()

        if path == "/api/state":
            with STATE_LOCK:
                state = rsi.get_pipeline_state()
                for key in ("entity", "isolated", "selectedStage", "frozenRelease", "revision", "matter_id"):
                    if key in body:
                        state[key] = body[key]
                if isinstance(body.get("gates"), dict):
                    state.setdefault("gates", {}).update(body["gates"])
                if isinstance(body.get("event"), str) and body["event"].strip():
                    state.setdefault("events", []).append(
                        {"ts": rsi.utc_now(), "actor": "operator", "msg": body["event"].strip()[:240]}
                    )
                    state["events"] = state["events"][-40:]
                state["updated_at"] = rsi.utc_now()
                rsi.save_json_atomic(rsi.STATE_PATH, state)
            self._send_json(200, state)
            return

        if path == "/api/rsi/run":
            cycles = max(1, min(int(body.get("cycles", 1) or 1), 5))
            max_mut = max(1, min(int(body.get("max_mutations", 2) or 2), 5))
            runs = []
            with STATE_LOCK:
                for _ in range(cycles):
                    entry = rsi.run_single_generation(max_mutations_per_gen=max_mut)
                    runs.append(entry)
                    if not entry["applied_mutations"] and cycles > 1:
                        break
                status = rsi.get_rsi_status()
                state = rsi.get_pipeline_state()
            self._send_json(200, {"runs": runs, "rsi": status, "state": state})
            return

        if path == "/api/webhook/intake":
            canonical = json.dumps(body, sort_keys=True)
            idem_key = self.headers.get("Idempotency-Key") or hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
            with STATE_LOCK:
                if idem_key in SEEN_WEBHOOK_KEYS:
                    self._send_json(
                        200,
                        {
                            "status": "deduplicated",
                            "idempotency_key": idem_key,
                            "first_seen_at": SEEN_WEBHOOK_KEYS[idem_key],
                        },
                    )
                    return
                ts = rsi.utc_now()
                SEEN_WEBHOOK_KEYS[idem_key] = ts
                state = rsi.get_pipeline_state()
                state["webhookQueueCount"] = int(state.get("webhookQueueCount", 4)) + 1
                state.setdefault("events", []).append(
                    {
                        "ts": ts,
                        "actor": "webhook",
                        "msg": f"Ingested idempotent payload ({idem_key[:10]}...) from {body.get('source', 'n8n')}",
                    }
                )
                state["events"] = state["events"][-40:]
                state["updated_at"] = ts
                rsi.save_json_atomic(rsi.STATE_PATH, state)
            self._send_json(
                200,
                {
                    "status": "accepted",
                    "idempotency_key": idem_key,
                    "queue_depth": state["webhookQueueCount"],
                },
            )
            return

        self._send_json(404, {"error": "not_found", "path": path})


def main() -> None:
    host = os.environ.get("FLIGHTDECK_API_HOST", "127.0.0.1")
    port = int(os.environ.get("FLIGHTDECK_API_PORT", "8081"))
    with STATE_LOCK:
        rsi.get_pipeline_state()
    server = ThreadingHTTPServer((host, port), FlightDeckAPIHandler)
    print(f"[flightdeck-api] Listening on http://{host}:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
