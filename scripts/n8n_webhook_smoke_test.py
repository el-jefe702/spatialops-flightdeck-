#!/usr/bin/env python3
"""
SpatialOps FlightDeck — 15-Endpoint n8n Webhook Contract Smoke Test Suite

Zero-dependency Python 3 stdlib smoke-test harness exercising all 15 active live/staging
n8n webhook endpoints using non-destructive dry-run and invalid-input contract probes:
  1. /webhook/wf-00-intake
  2. /webhook/wf-00b-fieldit-wo
  3. /webhook/spatialops-flightdeck-intake
  4. /webhook/flightdeck-doc-autodraft
  5. /webhook/flightdeck-print-batch
  6. /webhook/wf-02c-docs
  7. /webhook/wf-01-lock-gate
  8. /webhook/wf-03-quote
  9. /webhook/wf-04-catalog
  10. /webhook/wf-05-audit
  11. /webhook/billing-checkout-portal
  12. /webhook/stripe-billing-webhook
  13. /webhook/spatialops-flightdeck-assistant
  14. /webhook/flightdeck-colab-url
  15. /webhook/flightdeck-colab-url-get

Environment variables (never commit tokens/secrets):
  N8N_BASE_URL              Base n8n URL (default: https://n8n.spatialops.llc)
  N8N_WEBHOOK_AUTH_TOKEN    Header Auth value for protected webhooks (required)
  N8N_WEBHOOK_AUTH_HEADER   Auth header name (default: Authorization)
  CF_ACCESS_JWT             Optional Cf-Access-Jwt-Assertion header
  CF_ACCESS_CLIENT_ID       Optional Cloudflare Access Service Token Client ID
  CF_ACCESS_CLIENT_SECRET   Optional Cloudflare Access Service Token Client Secret
  SMOKE_TIMEOUT_SEC         Per-request timeout in seconds (default: 20)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, NamedTuple

CANONICAL_MATTER_ID_RE = re.compile(r"^MAT-\d{8}-\d{3}$")
CANONICAL_N8N_HOST = "n8n.spatialops.llc"
LEGACY_N8N_HOST = "n8n.defiantfungi.com"
REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
ORIGIN_ERROR_STATUS_CODES = frozenset({502, 503, 504})
PREFLIGHT_MCP_PATH = "/mcp-server/http"
PREFLIGHT_HEALTHZ_PATH = "/healthz"
PREFLIGHT_WEBHOOK_PATH = "/webhook/nonexistent-probe-readonly"

SMOKE_TEST_WEBHOOK_PATHS: tuple[str, ...] = (
    "/webhook/wf-00-intake",
    "/webhook/wf-00b-fieldit-wo",
    "/webhook/spatialops-flightdeck-intake",
    "/webhook/flightdeck-doc-autodraft",
    "/webhook/flightdeck-print-batch",
    "/webhook/wf-02c-docs",
    "/webhook/wf-01-lock-gate",
    "/webhook/wf-03-quote",
    "/webhook/wf-04-catalog",
    "/webhook/wf-05-audit",
    "/webhook/billing-checkout-portal",
    "/webhook/stripe-billing-webhook",
    "/webhook/spatialops-flightdeck-assistant",
    "/webhook/flightdeck-colab-url",
    "/webhook/flightdeck-colab-url-get",
)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Disable automatic HTTP redirect following so edge 3xx responses surface immediately."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


class ProbeResult(NamedTuple):
    status: int
    raw: str
    parsed: Any | None
    diagnostic: str | None = None


def _get_header(headers: Any, name: str) -> str:
    if headers is None:
        return ""
    val = headers.get(name) if hasattr(headers, "get") else None
    if val is not None:
        return str(val).strip()
    if hasattr(headers, "items"):
        target = name.lower()
        for key, value in headers.items():
            if str(key).lower() == target:
                return str(value).strip()
    return ""


def _diagnose_cf_access_redirect(path: str) -> str:
    """Distinguish missing local Access env vars from a rejected Cloudflare Access policy."""
    cf_id = os.environ.get("CF_ACCESS_CLIENT_ID", "").strip()
    cf_secret = os.environ.get("CF_ACCESS_CLIENT_SECRET", "").strip()
    cf_jwt = os.environ.get("CF_ACCESS_JWT", "").strip()

    if cf_id and not cf_secret:
        return (
            "missing local CF_ACCESS_CLIENT_SECRET environment variable "
            "(CF_ACCESS_CLIENT_ID is set, but both are required to send Cloudflare Access "
            f"service-token headers for {path})"
        )
    if cf_secret and not cf_id:
        return (
            "missing local CF_ACCESS_CLIENT_ID environment variable "
            "(CF_ACCESS_CLIENT_SECRET is set, but both are required to send Cloudflare Access "
            f"service-token headers for {path})"
        )
    if not cf_id and not cf_secret and not cf_jwt:
        return (
            "missing local CF_ACCESS_CLIENT_ID and CF_ACCESS_CLIENT_SECRET environment variables "
            f"(export both service-token variables or CF_ACCESS_JWT before probing {path})"
        )

    sent_vars: list[str] = []
    if cf_id and cf_secret:
        sent_vars.append("CF_ACCESS_CLIENT_ID/CF_ACCESS_CLIENT_SECRET")
    if cf_jwt:
        sent_vars.append("CF_ACCESS_JWT")
    sent_desc = " and ".join(sent_vars)
    return (
        f"local credentials ({sent_desc}) were sent but rejected by Cloudflare Access policy "
        f"for {path} — verify the Service Auth policy includes this token/path or rotate expired credentials"
    )


def _diagnose_response(
    *,
    path: str,
    status: int,
    headers: Any,
    expect_json: bool,
) -> str | None:
    if status in REDIRECT_STATUS_CODES:
        location = _get_header(headers, "Location")
        loc_host = urllib.parse.urlparse(location).netloc if location else ""
        lower_loc = location.lower()
        if "cloudflareaccess.com" in lower_loc or "/cdn-cgi/access/login" in lower_loc:
            remediation = _diagnose_cf_access_redirect(path)
            return (
                f"Cloudflare Access redirect (HTTP {status}) to {location} "
                f"(host={loc_host or '<unknown>'}) — {remediation}"
            )
        host_note = f" (host={loc_host})" if loc_host else ""
        return (
            f"Unexpected HTTP {status} redirect on {path} -> "
            f"Location: {location or '<missing>'}{host_note}"
        )

    if status in ORIGIN_ERROR_STATUS_CODES:
        server = _get_header(headers, "server")
        cf_ray = _get_header(headers, "cf-ray")
        meta_parts: list[str] = []
        if server:
            meta_parts.append(f"server={server}")
        if cf_ray:
            meta_parts.append(f"cf-ray={cf_ray}")
        meta_str = f" [{', '.join(meta_parts)}]" if meta_parts else ""
        return (
            f"Origin/gateway error (HTTP {status}) on {path}{meta_str} — "
            f"check cloudflared tunnel and n8n origin process"
        )

    if expect_json:
        resp_ct = _get_header(headers, "Content-Type")
        if "text/html" in resp_ct.lower():
            return (
                f"Unexpected text/html response on JSON webhook endpoint {path} "
                f"(HTTP {status}, Content-Type: {resp_ct})"
            )

    return None


def _is_unexpected_html(diagnostic: str | None) -> bool:
    return bool(diagnostic and "Unexpected text/html" in diagnostic)


def _format_detail(detail: str, diagnostic: str | None) -> str:
    if not diagnostic:
        return detail
    return f"{detail}; {diagnostic}" if detail else diagnostic


def _resolve_base_url(cli_base_url: str | None = None) -> str:
    raw = (
        cli_base_url
        or os.environ.get("N8N_BASE_URL")
        or os.environ.get("N8N_URL")
        or "https://n8n.spatialops.llc"
    )
    return raw.strip().rstrip("/")


def _resolve_auth_token() -> str:
    for env_key in (
        "N8N_WEBHOOK_AUTH_TOKEN",
        "N8N_HEADER_AUTH_VALUE",
        "FLIGHTDECK_API_TOKEN",
    ):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    return ""


def _resolve_auth_header_name() -> str:
    return os.environ.get("N8N_WEBHOOK_AUTH_HEADER", "Authorization").strip() or "Authorization"


def _build_cf_headers() -> dict[str, str]:
    headers: dict[str, str] = {}
    cf_jwt = os.environ.get("CF_ACCESS_JWT", "").strip()
    if cf_jwt:
        headers["Cf-Access-Jwt-Assertion"] = cf_jwt
    cf_id = os.environ.get("CF_ACCESS_CLIENT_ID", "").strip()
    cf_secret = os.environ.get("CF_ACCESS_CLIENT_SECRET", "").strip()
    if cf_id and cf_secret:
        headers["CF-Access-Client-Id"] = cf_id
        headers["CF-Access-Client-Secret"] = cf_secret
    return headers


def send_probe(
    base_url: str,
    path: str,
    *,
    body_bytes: bytes | None = None,
    method: str = "POST",
    content_type: str = "application/json",
    auth_token: str | None = None,
    auth_header: str = "Authorization",
    extra_headers: dict[str, str] | None = None,
    timeout: float = 20.0,
    expect_json: bool = True,
) -> ProbeResult:
    """Send an HTTP probe without following redirects and return a ProbeResult."""
    url = f"{base_url}{path}"
    headers: dict[str, str] = {
        "Accept": "application/json",
        "User-Agent": "SpatialOpsFlightDeck-N8nWebhookSmokeTest/1.0",
    }
    if body_bytes is not None:
        headers["Content-Type"] = content_type
    headers.update(_build_cf_headers())
    if auth_token is not None:
        headers[auth_header] = auth_token
    if extra_headers:
        headers.update(extra_headers)

    req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method)
    opener = urllib.request.build_opener(_NoRedirectHandler())
    resp_headers: Any = None
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = int(resp.status)
            resp_headers = getattr(resp, "headers", None)
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        resp_headers = exc.headers
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception as read_exc:
            print(f"[n8n-smoke] Failed reading HTTP {status} error body: {type(read_exc).__name__}: {read_exc}", file=sys.stderr, flush=True)
            raw = str(exc)
        finally:
            exc.close()
    except Exception as exc:
        print(f"[n8n-smoke] Webhook request failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return ProbeResult(0, str(exc), None, f"Network error on {path}: {exc}")

    diagnostic = _diagnose_response(
        path=path,
        status=status,
        headers=resp_headers,
        expect_json=expect_json,
    )

    parsed: Any | None = None
    if raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
    return ProbeResult(status, raw, parsed, diagnostic)


def check_origin(
    base_url: str,
    timeout: float = 20.0,
) -> tuple[bool, list[str]]:
    """Run lightweight pre-flight probes against /mcp-server/http, /healthz, and a read-only /webhook/* path."""
    failures: list[str] = []
    parsed_base = urllib.parse.urlparse(base_url)
    base_host = (parsed_base.hostname or "").lower()
    if base_host == LEGACY_N8N_HOST or LEGACY_N8N_HOST in base_url.lower():
        line = (
            f"Pre-flight origin host check ({base_url}) "
            f"(legacy {LEGACY_N8N_HOST} origin detected; expected https://{CANONICAL_N8N_HOST} — "
            "see docs/N8N_TUNNEL_ACCESS_RUNBOOK.md for WEBHOOK_URL cutover steps)"
        )
        print(f"[FAIL] {line}")
        failures.append(line)

    probes = (
        (PREFLIGHT_MCP_PATH, False, "Origin MCP endpoint"),
        (PREFLIGHT_HEALTHZ_PATH, True, "Origin health endpoint"),
        (PREFLIGHT_WEBHOOK_PATH, True, "Read-only webhook route"),
    )

    for path, expect_json, label in probes:
        res = send_probe(
            base_url,
            path,
            body_bytes=None,
            method="GET",
            auth_token=None,
            timeout=timeout,
            expect_json=expect_json,
        )
        legacy_origin_leaked = (
            LEGACY_N8N_HOST in (res.raw or "").lower()
            or LEGACY_N8N_HOST in (res.diagnostic or "").lower()
        )
        effective_diag = res.diagnostic
        if legacy_origin_leaked:
            legacy_note = (
                f"legacy {LEGACY_N8N_HOST} origin advertised in response metadata; "
                f"expected https://{CANONICAL_N8N_HOST} (see docs/N8N_TUNNEL_ACCESS_RUNBOOK.md)"
            )
            effective_diag = _format_detail(effective_diag or "", legacy_note)
        ok = (
            res.status != 0
            and res.status not in REDIRECT_STATUS_CODES
            and res.status not in ORIGIN_ERROR_STATUS_CODES
            and not _is_unexpected_html(res.diagnostic)
            and not legacy_origin_leaked
        )
        detail = _format_detail(f"status={res.status}", effective_diag)
        tag = "PASS" if ok else "FAIL"
        line = f"Pre-flight GET {path} ({label}) ({detail})"
        print(f"[{tag}] {line}")
        if not ok:
            failures.append(line)

    return len(failures) == 0, failures


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload).encode("utf-8")


def _extract_dict(parsed: Any) -> dict[str, Any]:
    if isinstance(parsed, dict):
        return parsed
    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
        return parsed[0]
    return {}


def run_smoke_suite(
    base_url: str,
    auth_token: str,
    auth_header: str = "Authorization",
    timeout: float = 20.0,
) -> tuple[int, int, list[str]]:
    """Run all 15 endpoint contract checks. Returns (total_checks, passed_endpoints, failures)."""
    failures: list[str] = []
    total_checks = 0
    passed_endpoints = 0

    def record(ok: bool, label: str, detail: str = "", diagnostic: str | None = None) -> bool:
        nonlocal total_checks
        total_checks += 1
        tag = "PASS" if ok else "FAIL"
        full_detail = _format_detail(detail, diagnostic)
        suffix = f" ({full_detail})" if full_detail else ""
        print(f"[{tag}] {label}{suffix}")
        if not ok:
            failures.append(f"{label}{suffix}")
        return ok

    def probe_missing_tenant(ep_prefix: str, path: str, payload: dict[str, Any]) -> bool:
        code, _, parsed, diag = send_probe(
            base_url,
            path,
            body_bytes=_json_bytes(payload),
            auth_token=auth_token,
            auth_header=auth_header,
            timeout=timeout,
        )
        data = _extract_dict(parsed)
        return record(
            code == 400
            and not _is_unexpected_html(diag)
            and data.get("ok") is False
            and data.get("rejected") is True,
            f"{ep_prefix}. POST {path} rejects missing tenant_id with HTTP 400",
            f"status={code}, ok={data.get('ok')}, rejected={data.get('rejected')}",
            diag,
        )

    # ------------------------------------------------------------------
    # Endpoint 1: /webhook/wf-00-intake (WF_00_Intake_Router)
    # ------------------------------------------------------------------
    ep1_ok = True
    path1 = "/webhook/wf-00-intake"
    code, _, _, diag = send_probe(
        base_url, path1, body_bytes=_json_bytes({"summary": "unauth probe"}), auth_token=None, timeout=timeout
    )
    ep1_ok &= record(
        code in (401, 403) and not _is_unexpected_html(diag),
        f"1a. POST {path1} rejects unauthenticated request (401/403)",
        f"status={code}",
        diag,
    )

    ep1_ok &= probe_missing_tenant(
        "1b",
        path1,
        {"matter_id": "MAT-20261225-001", "summary": "missing tenant_id probe"},
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path1,
        body_bytes=_json_bytes(
            {
                "tenant_id": "spatialops",
                "matter_id": "INVALID-MAT-123",
                "summary": "invalid matter_id probe",
            }
        ),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    ep1_ok &= record(
        code == 400 and not _is_unexpected_html(diag),
        f"1c. POST {path1} rejects non-canonical matter_id with HTTP 400",
        f"status={code}",
        diag,
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path1,
        body_bytes=_json_bytes(
            {
                "tenant_id": "spatialops",
                "matter_id": "MAT-20261225-001",
                "client": "Acme Private Client",
                "summary": "smoke test dry-run client isolation check",
            }
        ),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    data = _extract_dict(parsed)
    ep1_ok &= record(
        code == 200
        and not _is_unexpected_html(diag)
        and data.get("isolation") == "CLIENT-ISOLATED"
        and data.get("allow_qdrant_768d") is False
        and bool(CANONICAL_MATTER_ID_RE.fullmatch(str(data.get("matter_id", "")))),
        f"1d. POST {path1} classifies body.client as CLIENT-ISOLATED and blocks Qdrant",
        f"status={code}, isolation={data.get('isolation')}, allow_qdrant_768d={data.get('allow_qdrant_768d')}",
        diag,
    )
    if ep1_ok:
        passed_endpoints += 1

    # ------------------------------------------------------------------
    # Endpoint 2: /webhook/wf-00b-fieldit-wo (WF_00_Intake_Router FieldIT)
    # ------------------------------------------------------------------
    ep2_ok = True
    path2 = "/webhook/wf-00b-fieldit-wo"
    code, _, _, diag = send_probe(
        base_url, path2, body_bytes=_json_bytes({"dispatch_date": "2026-12-26"}), auth_token=None, timeout=timeout
    )
    ep2_ok &= record(
        code in (401, 403) and not _is_unexpected_html(diag),
        f"2a. POST {path2} rejects unauthenticated request (401/403)",
        f"status={code}",
        diag,
    )

    ep2_ok &= probe_missing_tenant(
        "2b",
        path2,
        {"matter_id": "MAT-20261225-002", "dispatch_date": "2026-12-28"},
    )

    # 2026-12-26 is Saturday; omit avenue to verify default FieldIT + weekend gate
    code, raw, parsed, diag = send_probe(
        base_url,
        path2,
        body_bytes=_json_bytes(
            {
                "tenant_id": "fieldit-smoke",
                "matter_id": "MAT-20261225-002",
                "dispatch_date": "2026-12-26",
                "summary": "smoke test Saturday weekend gate probe",
            }
        ),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    data = _extract_dict(parsed)
    ep2_ok &= record(
        400 <= code < 500
        and not _is_unexpected_html(diag)
        and data.get("status") == "REJECTED_WEEKEND_DISPATCH"
        and data.get("avenue") == "FieldIT",
        f"2c. POST {path2} defaults avenue to FieldIT and blocks weekend dispatch with 4xx",
        f"status={code}, body_status={data.get('status')}, avenue={data.get('avenue')}",
        diag,
    )

    # 2026-12-28 is Monday; omit avenue to verify FieldIT default on weekday
    code, raw, parsed, diag = send_probe(
        base_url,
        path2,
        body_bytes=_json_bytes(
            {
                "tenant_id": "fieldit-smoke",
                "matter_id": "MAT-20261225-002",
                "dispatch_date": "2026-12-28",
                "summary": "smoke test Monday FieldIT probe",
            }
        ),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    data = _extract_dict(parsed)
    ep2_ok &= record(
        code == 200
        and not _is_unexpected_html(diag)
        and data.get("avenue") == "FieldIT"
        and data.get("isolation") == "CLIENT-ISOLATED",
        f"2d. POST {path2} accepts weekday dispatch with canonical FieldIT avenue and CLIENT-ISOLATED",
        f"status={code}, avenue={data.get('avenue')}, isolation={data.get('isolation')}",
        diag,
    )
    if ep2_ok:
        passed_endpoints += 1

    # ------------------------------------------------------------------
    # Endpoint 3: /webhook/spatialops-flightdeck-intake
    # ------------------------------------------------------------------
    ep3_ok = True
    path3 = "/webhook/spatialops-flightdeck-intake"
    code, _, _, diag = send_probe(
        base_url, path3, body_bytes=_json_bytes({"dry_run": True}), auth_token=None, timeout=timeout
    )
    ep3_ok &= record(
        code in (401, 403) and not _is_unexpected_html(diag),
        f"3a. POST {path3} rejects unauthenticated request (401/403)",
        f"status={code}",
        diag,
    )

    ep3_ok &= probe_missing_tenant(
        "3b",
        path3,
        {"matter_id": "MAT-20261225-003", "entity": "FieldIT", "dry_run": True},
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path3,
        body_bytes=_json_bytes(
            {
                "tenant_id": "fieldit-smoke",
                "matter_id": "BAD-MATTER-ID",
                "entity": "FieldIT",
                "dry_run": True,
            }
        ),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    ep3_ok &= record(
        code == 400 and not _is_unexpected_html(diag),
        f"3c. POST {path3} rejects invalid matter_id with HTTP 400",
        f"status={code}",
        diag,
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path3,
        body_bytes=_json_bytes(
            {
                "tenant_id": "fieldit-smoke",
                "matter_id": "MAT-20261225-003",
                "entity": "FieldIT",
                "client": "WhiteLabel Client Co",
                "dry_run": True,
                "title": "Smoke Test Dry Run",
            }
        ),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    data = _extract_dict(parsed)
    ep3_ok &= record(
        code == 200
        and not _is_unexpected_html(diag)
        and data.get("entity") == "FieldIT"
        and data.get("isolation") == "CLIENT-ISOLATED"
        and data.get("dry_run") is True,
        f"3d. POST {path3} preserves FieldIT and classifies body.client as CLIENT-ISOLATED in dry_run",
        f"status={code}, entity={data.get('entity')}, isolation={data.get('isolation')}, dry_run={data.get('dry_run')}",
        diag,
    )
    if ep3_ok:
        passed_endpoints += 1

    # ------------------------------------------------------------------
    # Endpoint 4: /webhook/flightdeck-doc-autodraft (1LbsHxu3AJD1pK66)
    # ------------------------------------------------------------------
    ep4_ok = True
    path4 = "/webhook/flightdeck-doc-autodraft"
    code, _, _, diag = send_probe(
        base_url, path4, body_bytes=_json_bytes({"matter_id": "MAT-20261225-004"}), auth_token=None, timeout=timeout
    )
    ep4_ok &= record(
        code in (401, 403) and not _is_unexpected_html(diag),
        f"4a. POST {path4} rejects unauthenticated request (401/403)",
        f"status={code}",
        diag,
    )

    ep4_ok &= probe_missing_tenant(
        "4b",
        path4,
        {"matter_id": "MAT-20261225-004"},
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path4,
        body_bytes=_json_bytes({"tenant_id": "spatialops"}),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    ep4_ok &= record(
        code == 400 and not _is_unexpected_html(diag),
        f"4c. POST {path4} rejects missing matter_id with HTTP 400",
        f"status={code}",
        diag,
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path4,
        body_bytes=_json_bytes({"tenant_id": "spatialops", "matter_id": "MAT-2026-BAD"}),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    ep4_ok &= record(
        code == 400 and not _is_unexpected_html(diag),
        f"4d. POST {path4} rejects non-canonical matter_id with HTTP 400",
        f"status={code}",
        diag,
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path4,
        body_bytes=_json_bytes(
            {
                "tenant_id": "spatialops",
                "matter_id": "MAT-20261225-004",
                "doc_type": "spec",
                "kind": "spec",
            }
        ),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    data = _extract_dict(parsed)
    if code == 200:
        required_keys = ("status", "matter_id", "doc_type", "kind", "generated", "files", "state")
        missing_keys = [k for k in required_keys if k not in data]
        ep4_valid_ok = (
            not _is_unexpected_html(diag)
            and not missing_keys
            and data.get("status") == "DRAFTED_AWAITING_HUMAN_GATE"
            and data.get("matter_id") == "MAT-20261225-004"
            and data.get("kind") in ("spec", "bom", "cad", "all")
            and isinstance(data.get("generated"), list)
            and isinstance(data.get("files"), list)
        )
        detail4e = (
            f"status={code}, body_status={data.get('status')}, kind={data.get('kind')}, "
            f"missing_keys={missing_keys}"
        )
    else:
        ep4_valid_ok = code == 502 and not _is_unexpected_html(diag)
        detail4e = f"status={code}, body_status={data.get('status')}"
    ep4_ok &= record(
        ep4_valid_ok,
        f"4e. POST {path4} returns Stage 02 contract on HTTP 200 (or clean HTTP 502 if host backend unreachable)",
        detail4e,
        diag,
    )
    if ep4_ok:
        passed_endpoints += 1

    # ------------------------------------------------------------------
    # Endpoint 5: /webhook/flightdeck-print-batch (3wZGtTFQILW268ME)
    # ------------------------------------------------------------------
    ep5_ok = True
    path5 = "/webhook/flightdeck-print-batch"
    code, _, _, diag = send_probe(
        base_url, path5, body_bytes=_json_bytes({"matter_id": "MAT-20261225-005"}), auth_token=None, timeout=timeout
    )
    ep5_ok &= record(
        code in (401, 403) and not _is_unexpected_html(diag),
        f"5a. POST {path5} rejects unauthenticated request (401/403)",
        f"status={code}",
        diag,
    )

    ep5_ok &= probe_missing_tenant(
        "5b",
        path5,
        {"matter_id": "MAT-20261225-005", "dry_run": True},
    )

    # Probe malformed JSON string inside payload so Encode Payload B's try/catch is exercised
    code, raw, parsed, diag = send_probe(
        base_url,
        path5,
        body_bytes=_json_bytes({"tenant_id": "spatialops", "payload": "{not-valid-json"}),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    ep5_ok &= record(
        code == 400 and not _is_unexpected_html(diag),
        f"5c. POST {path5} rejects malformed JSON payload with HTTP 400 (not 200 or 500)",
        f"status={code}",
        diag,
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path5,
        body_bytes=_json_bytes({"tenant_id": "spatialops", "matter_id": "INVALID-PRINT-ID"}),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    ep5_ok &= record(
        code == 400 and not _is_unexpected_html(diag),
        f"5d. POST {path5} rejects invalid matter_id with HTTP 400",
        f"status={code}",
        diag,
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path5,
        body_bytes=_json_bytes(
            {
                "tenant_id": "spatialops",
                "matter_id": "MAT-20261225-005",
                "isolation": "CLIENT-ISOLATED",
                "dry_run": True,
            }
        ),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    ep5_ok &= record(
        code in (200, 502) and not _is_unexpected_html(diag),
        f"5e. POST {path5} accepts valid MAT-YYYYMMDD-NNN payload (HTTP 200 or 502 if host runner offline, never 400)",
        f"status={code}",
        diag,
    )
    if ep5_ok:
        passed_endpoints += 1

    # ------------------------------------------------------------------
    # Endpoint 6: /webhook/wf-02c-docs (ay9WOz67AWetyzOh)
    # ------------------------------------------------------------------
    ep6_ok = True
    path6 = "/webhook/wf-02c-docs"
    code, _, _, diag = send_probe(
        base_url, path6, body_bytes=_json_bytes({"dry_run": True}), auth_token=None, timeout=timeout
    )
    ep6_ok &= record(
        code in (401, 403) and not _is_unexpected_html(diag),
        f"6a. POST {path6} rejects unauthenticated request (401/403)",
        f"status={code}",
        diag,
    )

    ep6_ok &= probe_missing_tenant(
        "6b",
        path6,
        {"matter_id": "MAT-20261225-006", "dry_run": True},
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path6,
        body_bytes=_json_bytes({"tenant_id": "spatialops", "matter_id": "NOT-A-MATTER", "dry_run": True}),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    ep6_ok &= record(
        code == 400 and not _is_unexpected_html(diag),
        f"6c. POST {path6} rejects invalid matter_id with HTTP 400",
        f"status={code}",
        diag,
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path6,
        body_bytes=_json_bytes(
            {
                "tenant_id": "spatialops",
                "matter_id": "MAT-20261225-006",
                "dry_run": True,
                "client": "Isolated Audit Client",
            }
        ),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    data = _extract_dict(parsed)
    mcp_server = str((data.get("doc_engine") or {}).get("mcp_server") or "")
    ep6_ok &= record(
        code == 200
        and not _is_unexpected_html(diag)
        and data.get("dry_run") is True
        and data.get("isolation") == "CLIENT-ISOLATED"
        and data.get("qdrant_allowed") is False
        and "0.0.0.0" not in mcp_server
        and bool(mcp_server),
        f"6d. POST {path6} dry-run enforces CLIENT-ISOLATED and uses routable mcp_server URL",
        f"status={code}, dry_run={data.get('dry_run')}, isolation={data.get('isolation')}, mcp_server={mcp_server!r}",
        diag,
    )
    if ep6_ok:
        passed_endpoints += 1

    # ------------------------------------------------------------------
    # Endpoint 7: /webhook/wf-01-lock-gate (k4gKKV54CGcuktuG)
    # ------------------------------------------------------------------
    ep7_ok = True
    path7 = "/webhook/wf-01-lock-gate"
    code, _, _, diag = send_probe(
        base_url, path7, body_bytes=_json_bytes({"matter_id": "MAT-20261225-007"}), auth_token=None, timeout=timeout
    )
    ep7_ok &= record(
        code in (401, 403) and not _is_unexpected_html(diag),
        f"7a. POST {path7} rejects unauthenticated request (401/403)",
        f"status={code}",
        diag,
    )

    ep7_ok &= probe_missing_tenant(
        "7b",
        path7,
        {"matter_id": "MAT-20261225-007", "isolation": "CLIENT-ISOLATED"},
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path7,
        body_bytes=_json_bytes({"tenant_id": "spatialops", "matter_id": "BAD-ID"}),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    data = _extract_dict(parsed)
    ep7_ok &= record(
        code == 400 and not _is_unexpected_html(diag) and data.get("error") == "invalid_matter_id",
        f"7c. POST {path7} rejects invalid matter_id with HTTP 400",
        f"status={code}, error={data.get('error')}",
        diag,
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path7,
        body_bytes=_json_bytes(
            {
                "tenant_id": "spatialops",
                "matter_id": "MAT-20261225-007",
                "isolation": "CLIENT-ISOLATED",
            }
        ),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    data = _extract_dict(parsed)
    ep7_ok &= record(
        code == 200
        and not _is_unexpected_html(diag)
        and data.get("ok") is True
        and data.get("isolation") == "CLIENT-ISOLATED"
        and data.get("qdrant_allowed") is False,
        f"7d. POST {path7} accepts authenticated request and enforces CLIENT-ISOLATED",
        f"status={code}, ok={data.get('ok')}, isolation={data.get('isolation')}, qdrant_allowed={data.get('qdrant_allowed')}",
        diag,
    )
    if ep7_ok:
        passed_endpoints += 1

    # ------------------------------------------------------------------
    # Endpoint 8: /webhook/wf-03-quote (OG1VuU1FG25wg9hy)
    # ------------------------------------------------------------------
    ep8_ok = True
    path8 = "/webhook/wf-03-quote"
    code, _, _, diag = send_probe(
        base_url, path8, body_bytes=_json_bytes({"dry_run": True}), auth_token=None, timeout=timeout
    )
    ep8_ok &= record(
        code in (401, 403) and not _is_unexpected_html(diag),
        f"8a. POST {path8} rejects unauthenticated request (401/403)",
        f"status={code}",
        diag,
    )

    ep8_ok &= probe_missing_tenant(
        "8b",
        path8,
        {"matter_id": "MAT-20261225-008", "dry_run": True},
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path8,
        body_bytes=_json_bytes({"tenant_id": "spatialops", "matter_id": "BAD-QUOTE-ID", "dry_run": True}),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    ep8_ok &= record(
        code == 400 and not _is_unexpected_html(diag),
        f"8c. POST {path8} rejects invalid matter_id with HTTP 400",
        f"status={code}",
        diag,
    )
    if ep8_ok:
        passed_endpoints += 1

    # ------------------------------------------------------------------
    # Endpoint 9: /webhook/wf-04-catalog (f0w1yNOJCJuRaUic)
    # ------------------------------------------------------------------
    ep9_ok = True
    path9 = "/webhook/wf-04-catalog"
    code, _, _, diag = send_probe(
        base_url, path9, body_bytes=_json_bytes({"dry_run": True}), auth_token=None, timeout=timeout
    )
    ep9_ok &= record(
        code in (401, 403) and not _is_unexpected_html(diag),
        f"9a. POST {path9} rejects unauthenticated request (401/403)",
        f"status={code}",
        diag,
    )

    ep9_ok &= probe_missing_tenant(
        "9b",
        path9,
        {"matter_id": "MAT-20261225-009", "dry_run": True},
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path9,
        body_bytes=_json_bytes({"tenant_id": "spatialops", "matter_id": "BAD-CATALOG-ID", "dry_run": True}),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    ep9_ok &= record(
        code == 400 and not _is_unexpected_html(diag),
        f"9c. POST {path9} rejects invalid matter_id with HTTP 400",
        f"status={code}",
        diag,
    )
    if ep9_ok:
        passed_endpoints += 1

    # ------------------------------------------------------------------
    # Endpoint 10: /webhook/wf-05-audit (ndJSFOaHQ1kRG6JR)
    # ------------------------------------------------------------------
    ep10_ok = True
    path10 = "/webhook/wf-05-audit"
    code, _, _, diag = send_probe(
        base_url, path10, body_bytes=_json_bytes({"matter_id": "MAT-20261225-010"}), auth_token=None, timeout=timeout
    )
    ep10_ok &= record(
        code in (401, 403) and not _is_unexpected_html(diag),
        f"10a. POST {path10} rejects unauthenticated request (401/403)",
        f"status={code}",
        diag,
    )

    ep10_ok &= probe_missing_tenant(
        "10b",
        path10,
        {"matter_id": "MAT-20261225-010", "isolation": "CLIENT-ISOLATED"},
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path10,
        body_bytes=_json_bytes({"tenant_id": "spatialops", "matter_id": "BAD-ID"}),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    data = _extract_dict(parsed)
    ep10_ok &= record(
        code == 400 and not _is_unexpected_html(diag) and data.get("error") == "invalid_matter_id",
        f"10c. POST {path10} rejects invalid matter_id with HTTP 400",
        f"status={code}, error={data.get('error')}",
        diag,
    )

    code, raw, parsed, diag = send_probe(
        base_url,
        path10,
        body_bytes=_json_bytes(
            {
                "tenant_id": "spatialops",
                "matter_id": "MAT-20261225-010",
                "isolation": "CLIENT-ISOLATED",
            }
        ),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    data = _extract_dict(parsed)
    ep10_ok &= record(
        code == 200
        and not _is_unexpected_html(diag)
        and data.get("ok") is True
        and data.get("isolation") == "CLIENT-ISOLATED",
        f"10d. POST {path10} accepts authenticated request and emits CLIENT-ISOLATED",
        f"status={code}, ok={data.get('ok')}, isolation={data.get('isolation')}",
        diag,
    )
    if ep10_ok:
        passed_endpoints += 1

    # ------------------------------------------------------------------
    # Endpoint 11: /webhook/billing-checkout-portal (WF_Billing_Checkout_Portal)
    # ------------------------------------------------------------------
    ep11_ok = True
    path11 = "/webhook/billing-checkout-portal"
    code, _, _, diag = send_probe(
        base_url,
        path11,
        body_bytes=_json_bytes({"action": "checkout", "tenant_id": "fieldit-smoke", "plan_code": "starter"}),
        auth_token=None,
        timeout=timeout,
    )
    ep11_ok &= record(
        code in (401, 403),
        f"11a. POST {path11} rejects unauthenticated request (401/403)",
        f"status={code}",
        diag,
    )

    code, _, _, diag = send_probe(
        base_url,
        path11,
        body_bytes=_json_bytes({"action": "checkout", "tenant_id": "fieldit-smoke", "plan_code": "starter"}),
        auth_token=auth_token,
        auth_header=auth_header,
        extra_headers={"X-Billing-Signature": f"t=1700000000,v1={'0' * 64}"},
        timeout=timeout,
    )
    ep11_ok &= record(
        code in (401, 403),
        f"11b. POST {path11} rejects invalid X-Billing-Signature (401/403)",
        f"status={code}",
        diag,
    )
    if ep11_ok:
        passed_endpoints += 1

    # ------------------------------------------------------------------
    # Endpoint 12: /webhook/stripe-billing-webhook (WF_Billing_Stripe_Webhook)
    # ------------------------------------------------------------------
    ep12_ok = True
    path12 = "/webhook/stripe-billing-webhook"
    stripe_probe_body = _json_bytes(
        {"id": "evt_smoke_probe", "type": "invoice.payment_failed", "data": {"object": {}}}
    )
    code, _, _, diag = send_probe(
        base_url,
        path12,
        body_bytes=stripe_probe_body,
        auth_token=None,
        timeout=timeout,
    )
    ep12_ok &= record(
        code in (401, 403),
        f"12a. POST {path12} rejects unsigned request (401/403)",
        f"status={code}",
        diag,
    )

    code, _, _, diag = send_probe(
        base_url,
        path12,
        body_bytes=stripe_probe_body,
        auth_token=None,
        extra_headers={"Stripe-Signature": f"t=1700000000,v1={'0' * 64}"},
        timeout=timeout,
    )
    ep12_ok &= record(
        code in (401, 403),
        f"12b. POST {path12} rejects invalid Stripe-Signature (401/403)",
        f"status={code}",
        diag,
    )
    if ep12_ok:
        passed_endpoints += 1

    # ------------------------------------------------------------------
    # Endpoint 13: /webhook/spatialops-flightdeck-assistant (FXa3ZhQaBVHD6mxe)
    # ------------------------------------------------------------------
    ep13_ok = True
    path13 = "/webhook/spatialops-flightdeck-assistant"
    code, _, _, diag = send_probe(
        base_url,
        path13,
        body_bytes=_json_bytes({"message": "unauth assistant probe"}),
        auth_token=None,
        timeout=timeout,
    )
    ep13_ok &= record(
        code in (401, 403) and not _is_unexpected_html(diag),
        f"13a. POST {path13} rejects unauthenticated request (401/403)",
        f"status={code}",
        diag,
    )

    ep13_ok &= probe_missing_tenant(
        "13b",
        path13,
        {"matter_id": "MAT-20261225-013", "message": "missing tenant_id probe"},
    )

    # Omit both matter_id and sessionId so Has Identifier? rejects with HTTP 400 before any LLM call
    code, _, _, diag = send_probe(
        base_url,
        path13,
        body_bytes=_json_bytes({"tenant_id": "spatialops", "message": "missing identifier probe"}),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    ep13_ok &= record(
        code == 400 and not _is_unexpected_html(diag),
        f"13c. POST {path13} rejects missing matter_id and sessionId with HTTP 400 (no LLM call)",
        f"status={code}",
        diag,
    )
    if ep13_ok:
        passed_endpoints += 1

    # ------------------------------------------------------------------
    # Endpoint 14: /webhook/flightdeck-colab-url (WMStuQYXo6NEiHtb)
    # ------------------------------------------------------------------
    ep14_ok = True
    path14 = "/webhook/flightdeck-colab-url"
    code, _, _, diag = send_probe(
        base_url,
        path14,
        body_bytes=_json_bytes({"service": "invalid-service", "url": "https://example.invalid"}),
        auth_token=None,
        timeout=timeout,
    )
    ep14_ok &= record(
        code in (401, 403) and not _is_unexpected_html(diag),
        f"14a. POST {path14} rejects unauthenticated request (401/403)",
        f"status={code}",
        diag,
    )

    # Invalid service must fail with HTTP 400 without mutating workflow static data
    code, _, _, diag = send_probe(
        base_url,
        path14,
        body_bytes=_json_bytes(
            {"service": "invalid-service", "url": "https://smoke-probe.trycloudflare.com"}
        ),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    ep14_ok &= record(
        code == 400 and not _is_unexpected_html(diag),
        f"14b. POST {path14} rejects invalid service with HTTP 400 (non-destructive)",
        f"status={code}",
        diag,
    )

    # Non-trycloudflare URL must fail with HTTP 400 without mutating workflow static data
    code, _, _, diag = send_probe(
        base_url,
        path14,
        body_bytes=_json_bytes(
            {"service": "flightdeck-cad", "url": "https://example.com/not-trycloudflare"}
        ),
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    ep14_ok &= record(
        code == 400 and not _is_unexpected_html(diag),
        f"14c. POST {path14} rejects non-trycloudflare URL with HTTP 400 (non-destructive)",
        f"status={code}",
        diag,
    )
    if ep14_ok:
        passed_endpoints += 1

    # ------------------------------------------------------------------
    # Endpoint 15: /webhook/flightdeck-colab-url-get (WMStuQYXo6NEiHtb)
    # ------------------------------------------------------------------
    ep15_ok = True
    path15 = "/webhook/flightdeck-colab-url-get"
    code, _, _, diag = send_probe(
        base_url,
        path15,
        body_bytes=None,
        method="GET",
        auth_token=None,
        timeout=timeout,
    )
    ep15_ok &= record(
        code in (401, 403) and not _is_unexpected_html(diag),
        f"15a. GET {path15} rejects unauthenticated request (401/403)",
        f"status={code}",
        diag,
    )

    code, _, parsed, diag = send_probe(
        base_url,
        path15,
        body_bytes=None,
        method="GET",
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=timeout,
    )
    data = _extract_dict(parsed)
    ep15_ok &= record(
        code == 200
        and not _is_unexpected_html(diag)
        and isinstance(parsed, dict)
        and "url" in data,
        f"15b. GET {path15} returns HTTP 200 JSON when authenticated (read-only)",
        f"status={code}, has_url={'url' in data}",
        diag,
    )
    if ep15_ok:
        passed_endpoints += 1

    return total_checks, passed_endpoints, failures


def main(argv: list[str] | None = None) -> int:
    endpoint_count = len(SMOKE_TEST_WEBHOOK_PATHS)
    parser = argparse.ArgumentParser(
        description=f"SpatialOps FlightDeck {endpoint_count}-endpoint n8n webhook contract smoke test."
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="Override N8N_BASE_URL (default: env N8N_BASE_URL or https://n8n.spatialops.llc)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=float(os.environ.get("SMOKE_TIMEOUT_SEC", "20")),
        help="Per-request HTTP timeout in seconds (default: 20)",
    )
    parser.add_argument(
        "--check-origin",
        action="store_true",
        help="Run lightweight origin and Cloudflare Access pre-flight checks only, then exit.",
    )
    parser.add_argument(
        "--skip-preflight",
        action="store_true",
        help=f"Skip automatic origin/Access pre-flight check before running the {endpoint_count}-endpoint suite.",
    )
    args = parser.parse_args(argv)

    base_url = _resolve_base_url(args.base_url)

    if args.check_origin:
        print(f"Running n8n origin & Cloudflare Access pre-flight check against {base_url} ...")
        ok, preflight_failures = check_origin(base_url=base_url, timeout=args.timeout)
        print("-" * 64)
        if not ok:
            print(
                f"N8N ORIGIN PRE-FLIGHT FAILED: {len(preflight_failures)} check(s) failed "
                f"against {base_url}."
            )
            return 1
        print(f"N8N ORIGIN PRE-FLIGHT PASSED: origin and webhook route reachable at {base_url}.")
        return 0

    auth_token = _resolve_auth_token()
    auth_header = _resolve_auth_header_name()

    if not auth_token:
        print(
            "ERROR: Missing webhook auth token. Set N8N_WEBHOOK_AUTH_TOKEN "
            "(or N8N_HEADER_AUTH_VALUE / FLIGHTDECK_API_TOKEN) in the environment.",
            file=sys.stderr,
        )
        return 2

    if not args.skip_preflight:
        print(f"Running n8n origin & Cloudflare Access pre-flight check against {base_url} ...")
        ok, preflight_failures = check_origin(base_url=base_url, timeout=args.timeout)
        if not ok:
            print("-" * 64)
            print(
                f"N8N ORIGIN PRE-FLIGHT FAILED: aborting {endpoint_count}-endpoint smoke suite "
                f"({len(preflight_failures)} pre-flight check(s) failed against {base_url})."
            )
            return 1

    print(f"Running {endpoint_count}-endpoint n8n webhook contract smoke test against {base_url} ...")
    total_checks, passed_endpoints, failures = run_smoke_suite(
        base_url=base_url,
        auth_token=auth_token,
        auth_header=auth_header,
        timeout=args.timeout,
    )
    print("-" * 64)
    if failures:
        print(
            f"N8N WEBHOOK SMOKE TEST FAILED: {passed_endpoints}/{endpoint_count} endpoints passed "
            f"({len(failures)}/{total_checks} checks failed)."
        )
        return 1

    print(
        f"N8N WEBHOOK SMOKE TEST PASSED: {endpoint_count}/{endpoint_count} endpoints passed "
        f"(all {total_checks} contract checks succeeded against {base_url})."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
