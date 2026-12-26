#!/usr/bin/env python3
"""
SpatialOps Flight Deck — Zero-Dependency MCP (Model Context Protocol) Stdio Server
Implements JSON-RPC 2.0 over stdin/stdout (MCP protocolVersion 2024-11-05).

Environment variables:
  FLIGHTDECK_URL            Base URL (default: http://127.0.0.1:8726)
  FLIGHTDECK_TENANT_API_KEY Tenant-scoped bearer API key (preferred; fallback: FLIGHTDECK_BEARER_TOKEN)
  CF_ACCESS_CLIENT_ID       Optional Cloudflare Access Service Token Client ID (for https://fd.defiantfungi.com)
  CF_ACCESS_CLIENT_SECRET   Optional Cloudflare Access Service Token Client Secret
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

BASE_URL = os.environ.get("FLIGHTDECK_URL", "http://127.0.0.1:8726").rstrip("/")
DEFAULT_TENANT_ID = os.environ.get("FLIGHTDECK_TENANT_ID", "").strip()
TENANT_API_KEY = (
    os.environ.get("FLIGHTDECK_TENANT_API_KEY", "").strip()
    or os.environ.get("FLIGHTDECK_BEARER_TOKEN", "").strip()
)
CF_ID = os.environ.get("CF_ACCESS_CLIENT_ID", "").strip()
CF_SECRET = os.environ.get("CF_ACCESS_CLIENT_SECRET", "").strip()

_TENANT_PROP = {
    "tenant_id": {
        "type": "string",
        "description": "Tenant partition slug (required unless FLIGHTDECK_TENANT_ID env var is set)",
    }
}

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "flightdeck_whoami",
        "description": "Inspect the resolved tenant_id, role, and allowed_avenues for the configured bearer key.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "flightdeck_list_matters",
        "description": "List all matters in SpatialOps Flight Deck (SQLite WAL) for a tenant.",
        "inputSchema": {"type": "object", "properties": {**_TENANT_PROP}},
    },
    {
        "name": "flightdeck_create_matter",
        "description": "Create a new matter in SpatialOps Flight Deck.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **_TENANT_PROP,
                "matter_id": {"type": "string", "description": "Optional custom ID (e.g. MAT-20261218-002)"},
                "entity": {"type": "string", "enum": ["SpatialOps", "SLCreations", "Defiant Fungi", "FieldIT", "FieldIT-WhiteLabel"]},
                "isolated": {"type": "boolean", "description": "True for [CLIENT-ISOLATED] (blocks 768-D Qdrant RAG)"},
            },
        },
    },
    {
        "name": "flightdeck_submit_intake",
        "description": "Submit an idempotent Stage 00 intake payload.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **_TENANT_PROP,
                "matter_id": {"type": "string"},
                "source": {"type": "string", "default": "mcp"},
                "idempotency_key": {"type": "string"},
                "payload": {"type": "object"},
            },
        },
    },
    {
        "name": "flightdeck_get_state",
        "description": "Get full pipeline state, stage gates, triage items, and events for a matter.",
        "inputSchema": {
            "type": "object",
            "properties": {**_TENANT_PROP, "matter_id": {"type": "string"}},
        },
    },
    {
        "name": "flightdeck_advance_gate",
        "description": "Update stage selection or approve a gate (enforces 409 QUOTE_BRAKE_ENGAGED before Stage 02).",
        "inputSchema": {
            "type": "object",
            "properties": {
                **_TENANT_PROP,
                "matter_id": {"type": "string"},
                "selectedStage": {"type": "string"},
                "gates": {"type": "object"},
                "pilot_zero": {"type": "boolean"},
                "event": {"type": "string"},
            },
        },
    },
    {
        "name": "flightdeck_compile_02c",
        "description": "Run Stage 02c Pre-Compile QA scan and compile deliverable PDF via Typst 0.15.1.",
        "inputSchema": {
            "type": "object",
            "properties": {**_TENANT_PROP, "matter_id": {"type": "string"}},
        },
    },
    {
        "name": "flightdeck_stage_invoice",
        "description": "Run Stage 03-M2: compile INV-*.pdf via Typst and stage PLAIN_TEXT Gmail draft (no auto-send).",
        "inputSchema": {
            "type": "object",
            "properties": {
                **_TENANT_PROP,
                "matter_id": {"type": "string"},
                "pricing_tier": {"type": "string"},
                "quote_usd": {"type": "number"},
            },
        },
    },
    {
        "name": "flightdeck_commit_catalog",
        "description": "Run Stage 04: commit Drive Catalog manifest and enforce Qdrant 768-D [CLIENT-ISOLATED] firewall.",
        "inputSchema": {
            "type": "object",
            "properties": {**_TENANT_PROP, "matter_id": {"type": "string"}},
        },
    },
    {
        "name": "flightdeck_run_rsi",
        "description": "Run Stage 05 Recursive Self-Improvement (RSI) generations and return fitness score & ledger.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cycles": {"type": "integer", "default": 1},
                "max_mutations": {"type": "integer", "default": 2},
            },
        },
    },
]


def _resolve_bearer_token() -> str:
    return (
        os.environ.get("FLIGHTDECK_TENANT_API_KEY", "").strip()
        or os.environ.get("FLIGHTDECK_BEARER_TOKEN", "").strip()
        or TENANT_API_KEY
    )


def _http(
    method: str,
    path: str,
    body: Optional[Dict[str, Any]] = None,
    extra_headers: Optional[Dict[str, str]] = None,
    tenant_id: Optional[str] = None,
) -> Dict[str, Any]:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "SpatialOpsFlightDeck-MCP/1.0",
    }
    resolved_tenant = (tenant_id or "").strip() or os.environ.get("FLIGHTDECK_TENANT_ID", "").strip() or DEFAULT_TENANT_ID
    if resolved_tenant:
        headers["X-Tenant-Id"] = resolved_tenant
    bearer_token = _resolve_bearer_token()
    if bearer_token:
        headers["Authorization"] = f"Bearer {bearer_token}"
    cf_id = os.environ.get("CF_ACCESS_CLIENT_ID", "").strip() or CF_ID
    cf_secret = os.environ.get("CF_ACCESS_CLIENT_SECRET", "").strip() or CF_SECRET
    if cf_id and cf_secret:
        headers["CF-Access-Client-Id"] = cf_id
        headers["CF-Access-Client-Secret"] = cf_secret
    if extra_headers:
        headers.update(extra_headers)
    base_url = os.environ.get("FLIGHTDECK_URL", BASE_URL).rstrip("/")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return {"http_status": e.code, **json.loads(raw)}
        except Exception:
            return {"http_status": e.code, "error": raw}


def call_tool(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if name == "flightdeck_whoami":
        return _http("GET", "/api/auth/whoami")
    tenant_id = str(args.get("tenant_id") or "").strip() or os.environ.get("FLIGHTDECK_TENANT_ID", "").strip() or DEFAULT_TENANT_ID
    if name == "flightdeck_list_matters":
        return _http("GET", "/api/matters", tenant_id=tenant_id)
    if name == "flightdeck_create_matter":
        return _http("POST", "/api/matters", args, tenant_id=tenant_id)
    if name == "flightdeck_submit_intake":
        hdrs = {"Idempotency-Key": args["idempotency_key"]} if args.get("idempotency_key") else None
        return _http("POST", "/api/webhook/intake", args, extra_headers=hdrs, tenant_id=tenant_id)
    if name == "flightdeck_get_state":
        q = f"?matter_id={urllib.parse.quote(args['matter_id'])}" if args.get("matter_id") else ""
        return _http("GET", f"/api/state{q}", tenant_id=tenant_id)
    if name == "flightdeck_advance_gate":
        return _http("POST", "/api/state", args, tenant_id=tenant_id)
    if name == "flightdeck_compile_02c":
        return _http("POST", "/api/stage02c/compile", args, tenant_id=tenant_id)
    if name == "flightdeck_stage_invoice":
        return _http("POST", "/api/stage03m2/invoice", args, tenant_id=tenant_id)
    if name == "flightdeck_commit_catalog":
        return _http("POST", "/api/stage04/commit", args, tenant_id=tenant_id)
    if name == "flightdeck_run_rsi":
        return _http("POST", "/api/rsi/run", args, tenant_id=tenant_id)
    return {"error": f"Unknown tool: {name}"}


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        if method == "initialize":
            res = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "spatialops-flightdeck-mcp", "version": "1.0.0"},
            }
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            res = {"tools": TOOLS}
        elif method == "tools/call":
            tool_name = params.get("name", "")
            tool_args = params.get("arguments") or {}
            out = call_tool(tool_name, tool_args)
            res = {"content": [{"type": "text", "text": json.dumps(out, indent=2)}]}
        else:
            res = {"error": {"code": -32601, "message": f"Method not found: {method}"}}

        if req_id is not None:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req_id, "result": res}) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
