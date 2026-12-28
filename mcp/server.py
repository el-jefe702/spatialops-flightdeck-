#!/usr/bin/env python3
"""
SpatialOps Flight Deck — Zero-Dependency MCP (Model Context Protocol) Stdio Server
Implements JSON-RPC 2.0 over stdin/stdout (MCP protocolVersion 2024-11-05).

Environment variables:
  FLIGHTDECK_URL            Base URL (default: http://127.0.0.1:8726)
  OIDC_TOKEN_URL            Optional OAuth2 token endpoint for M2M client credentials JWT
  OIDC_CLIENT_ID            Optional OAuth2 M2M client ID
  OIDC_CLIENT_SECRET        Optional OAuth2 M2M client secret
  OIDC_AUDIENCE             Optional OAuth2 audience (resource/API identifier)
  OIDC_SCOPE                Optional OAuth2 space-delimited scopes
  FLIGHTDECK_TENANT_API_KEY Optional tenant-scoped bearer API key (fallback: FLIGHTDECK_BEARER_TOKEN)
  CF_ACCESS_CLIENT_ID       Optional Cloudflare Access Service Token Client ID (for https://fd.defiantfungi.com)
  CF_ACCESS_CLIENT_SECRET   Optional Cloudflare Access Service Token Client Secret
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

BASE_URL = os.environ.get("FLIGHTDECK_URL", "http://127.0.0.1:8726").rstrip("/")
DEFAULT_TENANT_ID = os.environ.get("FLIGHTDECK_TENANT_ID", "").strip()
TENANT_API_KEY = (
    os.environ.get("FLIGHTDECK_TENANT_API_KEY", "").strip()
    or os.environ.get("FLIGHTDECK_BEARER_TOKEN", "").strip()
)
CF_ID = os.environ.get("CF_ACCESS_CLIENT_ID", "").strip()
CF_SECRET = os.environ.get("CF_ACCESS_CLIENT_SECRET", "").strip()
OIDC_TOKEN_URL = os.environ.get("OIDC_TOKEN_URL", "").strip()
OIDC_CLIENT_ID = os.environ.get("OIDC_CLIENT_ID", "").strip()
OIDC_CLIENT_SECRET = os.environ.get("OIDC_CLIENT_SECRET", "").strip()
OIDC_AUDIENCE = os.environ.get("OIDC_AUDIENCE", "").strip()
OIDC_SCOPE = os.environ.get("OIDC_SCOPE", "").strip()

_TENANT_PROP = {
    "tenant_id": {
        "type": "string",
        "description": "Tenant partition slug (required unless FLIGHTDECK_TENANT_ID env var is set)",
    }
}

_TOKEN_CACHE_LOCK = threading.Lock()
_TOKEN_CACHE: dict[str, Any] = {"access_token": "", "expires_at": 0.0, "cache_key": ""}
_MAX_TOKEN_TTL_SECONDS = 900.0
_TOKEN_SKEW_SECONDS = 30.0


def reset_oidc_token_cache() -> None:
    """Clear the cached M2M OAuth2 bearer token (used by unit tests)."""
    with _TOKEN_CACHE_LOCK:
        _TOKEN_CACHE["access_token"] = ""
        _TOKEN_CACHE["expires_at"] = 0.0
        _TOKEN_CACHE["cache_key"] = ""


def _resolve_oidc_m2m_config() -> tuple[str, str, str, str, str]:
    token_url = (os.environ.get("OIDC_TOKEN_URL", "") or OIDC_TOKEN_URL).strip()
    client_id = (os.environ.get("OIDC_CLIENT_ID", "") or OIDC_CLIENT_ID).strip()
    client_secret = (os.environ.get("OIDC_CLIENT_SECRET", "") or OIDC_CLIENT_SECRET).strip()
    audience = (os.environ.get("OIDC_AUDIENCE", "") or OIDC_AUDIENCE).strip()
    scope = (os.environ.get("OIDC_SCOPE", "") or OIDC_SCOPE).strip()
    return token_url, client_id, client_secret, audience, scope


def _get_oidc_access_token(force_refresh: bool = False) -> str | None:
    """Acquire and cache a short-lived OAuth2 client-credentials JWT from OIDC_TOKEN_URL."""
    token_url, client_id, client_secret, audience, scope = _resolve_oidc_m2m_config()
    if not (token_url and client_id and client_secret):
        return None

    cache_key = f"{token_url}|{client_id}|{audience}|{scope}"
    now = time.time()
    with _TOKEN_CACHE_LOCK:
        if (
            not force_refresh
            and _TOKEN_CACHE["access_token"]
            and _TOKEN_CACHE["cache_key"] == cache_key
            and now < (_TOKEN_CACHE["expires_at"] - _TOKEN_SKEW_SECONDS)
        ):
            return str(_TOKEN_CACHE["access_token"])

    form: dict[str, str] = {
        "grant_type": "client_credentials",
        "client_id": client_id,
        "client_secret": client_secret,
    }
    if audience:
        form["audience"] = audience
    if scope:
        form["scope"] = scope

    req = urllib.request.Request(
        token_url,
        data=urllib.parse.urlencode(form).encode("utf-8"),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": "SpatialOpsFlightDeck-MCP/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    access_token = str(payload.get("access_token") or "").strip()
    if not access_token:
        raise ValueError("OIDC token endpoint response missing access_token")
    try:
        raw_ttl = float(payload.get("expires_in", _MAX_TOKEN_TTL_SECONDS))
    except (TypeError, ValueError):
        raw_ttl = _MAX_TOKEN_TTL_SECONDS
    ttl = max(30.0, min(raw_ttl, _MAX_TOKEN_TTL_SECONDS))
    expires_at = time.time() + ttl
    with _TOKEN_CACHE_LOCK:
        _TOKEN_CACHE["access_token"] = access_token
        _TOKEN_CACHE["expires_at"] = expires_at
        _TOKEN_CACHE["cache_key"] = cache_key
    return access_token

TOOLS: list[dict[str, Any]] = [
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
    body: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    base_url = (os.environ.get("FLIGHTDECK_URL", "") or BASE_URL).rstrip("/")
    cf_id = (os.environ.get("CF_ACCESS_CLIENT_ID", "") or CF_ID).strip()
    cf_secret = (os.environ.get("CF_ACCESS_CLIENT_SECRET", "") or CF_SECRET).strip()
    resolved_tenant = (tenant_id or "").strip() or os.environ.get("FLIGHTDECK_TENANT_ID", "").strip() or DEFAULT_TENANT_ID
    data = json.dumps(body).encode("utf-8") if body is not None else None

    for attempt in range(2):
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "SpatialOpsFlightDeck-MCP/1.0",
        }
        if resolved_tenant:
            headers["X-Tenant-Id"] = resolved_tenant
        if cf_id and cf_secret:
            headers["CF-Access-Client-Id"] = cf_id
            headers["CF-Access-Client-Secret"] = cf_secret
        try:
            oidc_bearer = _get_oidc_access_token(force_refresh=(attempt > 0))
        except Exception as exc:
            return {"http_status": 401, "error": "oidc_token_error", "message": str(exc)}
        bearer = oidc_bearer or _resolve_bearer_token()
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 401 and attempt == 0 and oidc_bearer:
                reset_oidc_token_cache()
                continue
            raw = e.read().decode("utf-8", errors="replace")
            try:
                return {"http_status": e.code, **json.loads(raw)}
            except Exception:
                return {"http_status": e.code, "error": raw}
    return {"http_status": 401, "error": "oidc_unauthorized"}


def call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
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

        res: dict[str, Any]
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
