#!/usr/bin/env python3
"""Credential-preserving Git-to-live n8n workflow sync utility.

Reads canonical tracked workflow exports from ``n8n/*.json``, fetches the corresponding
live workflows from the n8n Public REST API (``/api/v1/workflows``), merges live node
``credentials`` blocks onto the Git definitions, and either reports drift (``--dry-run``,
the default) or pushes updated workflows back (``--apply``).

Zero third-party dependencies (Python 3.12 stdlib only). Never prints or logs API keys
or credential secrets.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import pathlib
import sys
import urllib.error
import urllib.request
from typing import Any

# Normalized settings keys compared during drift checks (runtime-only metadata ignored).
_SETTINGS_IGNORED_KEYS: frozenset[str] = frozenset({"callerIds", "saveManualExecutions"})
_NODE_IGNORED_KEYS: frozenset[str] = frozenset({"credentials", "id", "webhookId"})


def _strip_node_for_compare(node: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in node.items() if k not in _NODE_IGNORED_KEYS}


def _strip_settings_for_compare(settings: Any) -> dict[str, Any]:
    if not isinstance(settings, dict):
        return {}
    return {k: v for k, v in settings.items() if k not in _SETTINGS_IGNORED_KEYS}


def load_local_workflows(n8n_dir: pathlib.Path) -> dict[str, dict[str, Any]]:
    """Load canonical tracked workflow dicts keyed by workflow ID from ``n8n_dir``."""
    workflows: dict[str, dict[str, Any]] = {}
    if not n8n_dir.is_dir():
        return workflows
    for path in sorted(p for p in n8n_dir.glob("*.json") if p.is_file()):
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            items = [item for item in raw if isinstance(item, dict)]
        elif isinstance(raw, dict):
            items = [raw]
        else:
            continue
        for wf in items:
            wf_id = str(wf.get("id") or "").strip()
            if wf_id:
                workflows[wf_id] = wf
    return workflows


def merge_credentials_from_live(
    local_wf: dict[str, Any],
    live_wf: dict[str, Any] | None,
) -> dict[str, Any]:
    """Return a deep copy of ``local_wf`` with live node ``credentials`` blocks preserved.

    Matches nodes by ``(name, type)`` first, then falls back to ``name``. Neither input
    dict is mutated.
    """
    merged = copy.deepcopy(local_wf)
    if not isinstance(live_wf, dict):
        return merged

    by_name_type: dict[tuple[str, str], Any] = {}
    by_name: dict[str, Any] = {}
    for node in live_wf.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        creds = node.get("credentials")
        if not creds:
            continue
        name = str(node.get("name") or "")
        ntype = str(node.get("type") or "")
        if name:
            by_name_type[(name, ntype)] = copy.deepcopy(creds)
            by_name.setdefault(name, copy.deepcopy(creds))

    for node in merged.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        name = str(node.get("name") or "")
        ntype = str(node.get("type") or "")
        creds = by_name_type.get((name, ntype))
        if creds is None and name:
            creds = by_name.get(name)
        if creds is not None:
            node["credentials"] = copy.deepcopy(creds)
    return merged


def compute_workflow_drift(
    local_wf: dict[str, Any],
    live_wf: dict[str, Any],
) -> list[str]:
    """Compare Git and live workflow definitions, ignoring node ``credentials`` blocks."""
    reasons: list[str] = []
    local_name = str(local_wf.get("name") or "")
    live_name = str(live_wf.get("name") or "")
    if local_name != live_name:
        reasons.append(f"name differs (git={local_name!r}, live={live_name!r})")

    local_nodes = [
        _strip_node_for_compare(n)
        for n in (local_wf.get("nodes") or [])
        if isinstance(n, dict)
    ]
    live_nodes = [
        _strip_node_for_compare(n)
        for n in (live_wf.get("nodes") or [])
        if isinstance(n, dict)
    ]
    local_nodes_sorted = sorted(local_nodes, key=lambda n: str(n.get("name") or ""))
    live_nodes_sorted = sorted(live_nodes, key=lambda n: str(n.get("name") or ""))
    if local_nodes_sorted != live_nodes_sorted:
        reasons.append("nodes differ")

    if (local_wf.get("connections") or {}) != (live_wf.get("connections") or {}):
        reasons.append("connections differ")

    if _strip_settings_for_compare(local_wf.get("settings")) != _strip_settings_for_compare(
        live_wf.get("settings")
    ):
        reasons.append("settings differ")

    return reasons


def _redact_secrets(text: str, secrets: tuple[str, ...]) -> str:
    """Replace any configured secret values in ``text`` with ``[REDACTED]``."""
    sanitized = text
    for secret in secrets:
        if secret:
            sanitized = sanitized.replace(secret, "[REDACTED]")
    return sanitized


def _n8n_request(
    base_url: str,
    api_key: str,
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 10.0,
    cf_access_client_id: str | None = None,
    cf_access_client_secret: str | None = None,
) -> dict[str, Any]:
    url = base_url.rstrip("/") + path
    headers: dict[str, str] = {
        "Accept": "application/json",
        "X-N8N-API-KEY": api_key,
    }
    cf_id = (cf_access_client_id or "").strip()
    cf_secret = (cf_access_client_secret or "").strip()
    if cf_id:
        headers["CF-Access-Client-Id"] = cf_id
    if cf_secret:
        headers["CF-Access-Client-Secret"] = cf_secret
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
    parsed = json.loads(raw) if raw.strip() else {}
    return parsed if isinstance(parsed, dict) else {"data": parsed}


def build_n8n_update_payload(merged_wf: dict[str, Any]) -> dict[str, Any]:
    """Build the minimal PUT/POST payload accepted by n8n's Public REST API."""
    payload: dict[str, Any] = {
        "name": str(merged_wf.get("name") or ""),
        "nodes": merged_wf.get("nodes") or [],
        "connections": merged_wf.get("connections") or {},
        "settings": merged_wf.get("settings") if isinstance(merged_wf.get("settings"), dict) else {},
    }
    return payload


def sync_workflows(
    n8n_dir: pathlib.Path,
    *,
    base_url: str,
    api_key: str,
    apply: bool = False,
    workflow_ids: set[str] | None = None,
    timeout: float = 10.0,
    cf_access_client_id: str | None = None,
    cf_access_client_secret: str | None = None,
    request_fn: Any = None,
) -> dict[str, Any]:
    """Compare and optionally sync local ``n8n/*.json`` workflows to live n8n."""
    cf_id = (cf_access_client_id or "").strip()
    cf_secret = (cf_access_client_secret or "").strip()
    secrets_to_redact = (api_key, cf_id, cf_secret)

    def _call_request(
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if request_fn is None:
            return _n8n_request(
                base_url,
                api_key,
                path,
                method=method,
                payload=payload,
                timeout=timeout,
                cf_access_client_id=cf_id,
                cf_access_client_secret=cf_secret,
            )
        extra_kwargs: dict[str, Any] = {}
        if cf_id:
            extra_kwargs["cf_access_client_id"] = cf_id
        if cf_secret:
            extra_kwargs["cf_access_client_secret"] = cf_secret
        if payload is not None:
            result: dict[str, Any] = request_fn(
                base_url,
                api_key,
                path,
                method=method,
                payload=payload,
                timeout=timeout,
                **extra_kwargs,
            )
            return result
        result = request_fn(
            base_url,
            api_key,
            path,
            method=method,
            timeout=timeout,
            **extra_kwargs,
        )
        return result

    local_wfs = load_local_workflows(n8n_dir)
    if workflow_ids:
        local_wfs = {k: v for k, v in local_wfs.items() if k in workflow_ids}

    results: list[dict[str, Any]] = []
    for wf_id in sorted(local_wfs.keys()):
        local_wf = local_wfs[wf_id]
        name = str(local_wf.get("name") or wf_id)
        try:
            live_wf = _call_request(f"/api/v1/workflows/{wf_id}", method="GET")
            exists = True
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                live_wf = None
                exists = False
            else:
                results.append(
                    {
                        "id": wf_id,
                        "name": name,
                        "status": "error",
                        "reasons": [f"HTTP {exc.code} fetching live workflow"],
                    }
                )
                continue
        except (urllib.error.URLError, OSError, ValueError) as exc:
            results.append(
                {
                    "id": wf_id,
                    "name": name,
                    "status": "error",
                    "reasons": [_redact_secrets(str(exc), secrets_to_redact)],
                }
            )
            continue

        if not exists or live_wf is None:
            if apply:
                body = build_n8n_update_payload(local_wf)
                _call_request("/api/v1/workflows", method="POST", payload=body)
                results.append({"id": wf_id, "name": name, "status": "created", "reasons": ["missing in live n8n"]})
            else:
                results.append({"id": wf_id, "name": name, "status": "missing", "reasons": ["missing in live n8n"]})
            continue

        drift = compute_workflow_drift(local_wf, live_wf)
        if not drift:
            results.append({"id": wf_id, "name": name, "status": "in_sync", "reasons": []})
            continue

        merged = merge_credentials_from_live(local_wf, live_wf)
        if apply:
            body = build_n8n_update_payload(merged)
            _call_request(f"/api/v1/workflows/{wf_id}", method="PUT", payload=body)
            results.append({"id": wf_id, "name": name, "status": "updated", "reasons": drift})
        else:
            results.append({"id": wf_id, "name": name, "status": "drifted", "reasons": drift})

    summary = {
        "mode": "apply" if apply else "dry-run",
        "total": len(results),
        "in_sync": sum(1 for r in results if r["status"] == "in_sync"),
        "drifted": sum(1 for r in results if r["status"] == "drifted"),
        "missing": sum(1 for r in results if r["status"] == "missing"),
        "updated": sum(1 for r in results if r["status"] == "updated"),
        "created": sum(1 for r in results if r["status"] == "created"),
        "errors": sum(1 for r in results if r["status"] == "error"),
        "workflows": results,
    }
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Sync canonical Git n8n/*.json workflows to a live n8n instance while "
            "preserving existing live node credentials blocks."
        )
    )
    parser.add_argument(
        "n8n_dir",
        nargs="?",
        type=pathlib.Path,
        default=pathlib.Path(__file__).resolve().parents[1] / "n8n",
        help="Path to the tracked n8n/ workflow directory.",
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("N8N_API_URL") or os.environ.get("N8N_BASE_URL") or "",
        help="Base URL of the live n8n instance (env: N8N_API_URL or N8N_BASE_URL).",
    )
    parser.add_argument(
        "--api-key",
        default=os.environ.get("N8N_API_KEY") or "",
        help="n8n Public REST API key (env: N8N_API_KEY).",
    )
    parser.add_argument(
        "--cf-access-client-id",
        default=None,
        help="Optional Cloudflare Access Service Token Client ID (env: CF_ACCESS_CLIENT_ID).",
    )
    parser.add_argument(
        "--cf-access-client-secret",
        default=None,
        help="Optional Cloudflare Access Service Token Client Secret (env: CF_ACCESS_CLIENT_SECRET).",
    )
    parser.add_argument(
        "--workflow-id",
        action="append",
        dest="workflow_ids",
        default=None,
        help="Optional workflow ID filter (repeatable).",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Compare Git vs live workflows without modifying live n8n (default).",
    )
    mode_group.add_argument(
        "--apply",
        action="store_true",
        default=False,
        help="Push drifted/missing workflows to live n8n while preserving live credentials.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit sync report as JSON.",
    )
    args = parser.parse_args(argv)

    if not args.base_url or not args.api_key:
        print(
            "ERROR: --base-url (or N8N_API_URL) and --api-key (or N8N_API_KEY) are required.",
            file=sys.stderr,
        )
        return 2

    cf_access_client_id = (
        args.cf_access_client_id
        if args.cf_access_client_id is not None
        else (os.environ.get("CF_ACCESS_CLIENT_ID") or "")
    )
    cf_access_client_secret = (
        args.cf_access_client_secret
        if args.cf_access_client_secret is not None
        else (os.environ.get("CF_ACCESS_CLIENT_SECRET") or "")
    )

    id_filter = set(args.workflow_ids) if args.workflow_ids else None
    report = sync_workflows(
        args.n8n_dir,
        base_url=args.base_url,
        api_key=args.api_key,
        apply=bool(args.apply),
        workflow_ids=id_filter,
        cf_access_client_id=cf_access_client_id,
        cf_access_client_secret=cf_access_client_secret,
    )

    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"n8n sync ({report['mode']}): total={report['total']} in_sync={report['in_sync']} "
            f"drifted={report['drifted']} missing={report['missing']} "
            f"updated={report['updated']} created={report['created']} errors={report['errors']}"
        )
        for wf in report["workflows"]:
            if wf["status"] != "in_sync":
                print(f"  [{wf['status'].upper()}] {wf['id']} ({wf['name']}): {', '.join(wf['reasons'])}")

    if report["errors"] > 0:
        return 1
    if not args.apply and (report["drifted"] > 0 or report["missing"] > 0):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
