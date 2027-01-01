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
import urllib.parse
import urllib.request
from typing import Any

# Normalized settings keys compared during drift checks (runtime-only metadata ignored).
_SETTINGS_IGNORED_KEYS: frozenset[str] = frozenset(
    {
        "availableInMCP",
        "binaryMode",
        "callerIds",
        "saveManualExecutions",
        "timeSavedMode",
    }
)
_NODE_IGNORED_KEYS: frozenset[str] = frozenset({"credentials", "id", "position", "webhookId"})
_NODE_DEFAULT_MODES: dict[str, str] = {
    "n8n-nodes-base.code": "runOnceForAllItems",
    "n8n-nodes-base.executeWorkflow": "once",
    "n8n-nodes-base.merge": "append",
    "n8n-nodes-base.set": "manual",
    "n8n-nodes-base.switch": "rules",
}
_HTTP_NODE_TYPES: frozenset[str] = frozenset(
    {
        "n8n-nodes-base.httpRequest",
        "n8n-nodes-base.httpRequestTool",
    }
)
_WEBHOOK_NODE_TYPE: str = "n8n-nodes-base.webhook"
_FAILURE_STATUSES: frozenset[str] = frozenset(
    {"error", "duplicate_name", "id_mismatch", "invalid_reference", "invalid_credentials"}
)


def _strip_node_for_compare(node: dict[str, Any]) -> dict[str, Any]:
    stripped = {k: v for k, v in node.items() if k not in _NODE_IGNORED_KEYS}
    raw_params = stripped.get("parameters")
    if isinstance(raw_params, dict):
        params = copy.deepcopy(raw_params)
        if isinstance(params.get("options"), dict) and not params["options"]:
            params.pop("options", None)
        default_mode = _NODE_DEFAULT_MODES.get(str(node.get("type") or ""))
        if default_mode is not None and params.get("mode") == default_mode:
            params.pop("mode", None)
        stripped["parameters"] = params
    return stripped


def _normalize_connections_for_compare(connections: Any) -> dict[str, Any]:
    """Trim trailing empty branch lists from ``main`` connection arrays while preserving active indices."""
    if not isinstance(connections, dict):
        return {}
    normalized: dict[str, Any] = {}
    for source_node, conn_types in connections.items():
        if not isinstance(conn_types, dict):
            normalized[source_node] = copy.deepcopy(conn_types)
            continue
        norm_conn_types: dict[str, Any] = {}
        for conn_type, branches in conn_types.items():
            if conn_type == "main" and isinstance(branches, list):
                trimmed = [copy.deepcopy(branch) for branch in branches]
                while trimmed and trimmed[-1] == []:
                    trimmed.pop()
                norm_conn_types[conn_type] = trimmed
            else:
                norm_conn_types[conn_type] = copy.deepcopy(branches)
        normalized[source_node] = norm_conn_types
    return normalized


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


def _has_bound_credentials(creds: Any) -> bool:
    """Return True when ``creds`` is a non-empty dict containing at least one binding."""
    if not isinstance(creds, dict) or not creds:
        return False
    return any(bool(v) for v in creds.values())


def _is_unauthenticated_http_node(node: dict[str, Any]) -> bool:
    """Return True for HTTP Request nodes whose parameters omit authentication or set it to none."""
    if str(node.get("type") or "") not in _HTTP_NODE_TYPES:
        return False
    params = node.get("parameters")
    auth = str(params.get("authentication") or "").strip() if isinstance(params, dict) else ""
    return auth == "" or auth.lower() == "none"


def _index_live_credentials(
    live_wf: dict[str, Any],
) -> tuple[dict[tuple[str, str], Any], dict[str, Any]]:
    """Index non-empty live node ``credentials`` blocks by ``(name, type)`` and ``name``."""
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
    return by_name_type, by_name


def _format_credential_keys(creds: Any) -> str:
    if isinstance(creds, dict) and creds:
        return ", ".join(sorted(str(k) for k in creds.keys()))
    return "unknown"


def validate_credential_bindings(workflow: dict[str, Any]) -> list[str]:
    """Validate node credential bindings on a workflow definition.

    Flags:
    - Any node with ``authentication`` set to ``genericCredentialType``,
      ``predefinedCredentialType``, or webhook ``headerAuth`` whose ``credentials``
      block is missing or empty.
    - Any HTTP Request node carrying a non-empty ``credentials`` block when its
      ``parameters`` omit ``authentication`` or set it to ``none``.
    """
    issues: list[str] = []
    nodes = workflow.get("nodes")
    if not isinstance(nodes, list):
        return issues

    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_name = str(node.get("name") or node.get("id") or "<unnamed-node>")
        ntype = str(node.get("type") or "")
        raw_params = node.get("parameters")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
        auth = str(params.get("authentication") or "").strip()
        creds = node.get("credentials")

        requires_creds = auth in ("genericCredentialType", "predefinedCredentialType") or (
            ntype == _WEBHOOK_NODE_TYPE and auth == "headerAuth"
        )
        if requires_creds and not _has_bound_credentials(creds):
            details = [f"authentication={auth!r}"]
            if auth == "genericCredentialType":
                generic_type = str(params.get("genericAuthType") or "").strip()
                if generic_type:
                    details.append(f"genericAuthType={generic_type!r}")
            elif auth == "predefinedCredentialType":
                node_cred_type = str(params.get("nodeCredentialType") or "").strip()
                if node_cred_type:
                    details.append(f"nodeCredentialType={node_cred_type!r}")
            issues.append(
                f"node '{node_name}' requires credentials ({', '.join(details)}) "
                "but has no bound credentials"
            )
            continue

        if _is_unauthenticated_http_node(node) and isinstance(creds, dict) and bool(creds):
            cred_keys = _format_credential_keys(creds)
            issues.append(
                f"node '{node_name}' has orphaned credentials ({cred_keys}) "
                f"without authentication (authentication={auth or 'omitted'!r})"
            )

    return issues


def _find_orphaned_live_http_credentials(
    local_wf: dict[str, Any],
    live_wf: dict[str, Any],
) -> list[str]:
    """Detect orphaned live credentials on unauthenticated HTTP Request nodes stripped during merge."""
    issues: list[str] = []
    if not isinstance(live_wf, dict):
        return issues

    by_name_type, by_name = _index_live_credentials(live_wf)
    for node in local_wf.get("nodes") or []:
        if not isinstance(node, dict) or not _is_unauthenticated_http_node(node):
            continue
        name = str(node.get("name") or "")
        ntype = str(node.get("type") or "")
        live_creds = by_name_type.get((name, ntype))
        if live_creds is None and name:
            live_creds = by_name.get(name)
        if isinstance(live_creds, dict) and bool(live_creds):
            node_name = name or str(node.get("id") or "<unnamed-node>")
            raw_params = node.get("parameters")
            params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
            auth = str(params.get("authentication") or "").strip()
            cred_keys = _format_credential_keys(live_creds)
            issues.append(
                f"node '{node_name}' has orphaned live credentials ({cred_keys}) "
                f"without authentication (authentication={auth or 'omitted'!r})"
            )
    return issues


def merge_credentials_from_live(
    local_wf: dict[str, Any],
    live_wf: dict[str, Any] | None,
) -> dict[str, Any]:
    """Return a deep copy of ``local_wf`` with live node ``credentials`` blocks preserved.

    Matches nodes by ``(name, type)`` first, then falls back to ``name``. Strips orphaned
    credentials from unauthenticated HTTP Request nodes (when ``authentication`` is omitted
    or ``none``). Neither input dict is mutated.
    """
    merged = copy.deepcopy(local_wf)
    if not isinstance(live_wf, dict):
        return merged

    by_name_type, by_name = _index_live_credentials(live_wf)

    for node in merged.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        if _is_unauthenticated_http_node(node):
            node.pop("credentials", None)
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

    if _normalize_connections_for_compare(local_wf.get("connections")) != _normalize_connections_for_compare(
        live_wf.get("connections")
    ):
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


def extract_execute_workflow_targets(workflow: dict[str, Any]) -> list[tuple[str, str]]:
    """Return ``(node_name, target_workflow_id)`` for static database executeWorkflow nodes."""
    targets: list[tuple[str, str]] = []
    nodes = workflow.get("nodes")
    if not isinstance(nodes, list):
        return targets
    for node in nodes:
        if not isinstance(node, dict) or node.get("type") != "n8n-nodes-base.executeWorkflow":
            continue
        node_name = str(node.get("name") or node.get("id") or "<unnamed-node>")
        params = node.get("parameters")
        if not isinstance(params, dict):
            params = {}
        source_mode = str(params.get("source") or "database").strip().lower()
        if source_mode not in ("", "database"):
            continue
        wf_ref = params.get("workflowId")
        if isinstance(wf_ref, dict):
            target_id = str(wf_ref.get("value") or "").strip()
        elif isinstance(wf_ref, str):
            target_id = wf_ref.strip()
        else:
            target_id = ""
        if target_id.startswith("="):
            continue
        targets.append((node_name, target_id))
    return targets


def _fetch_live_workflow_index(
    call_request: Any,
) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]], bool]:
    """Fetch paginated live workflows from ``GET /api/v1/workflows``.

    Returns ``(live_by_id, live_by_name, index_loaded)`` skipping archived workflows.
    """
    live_by_id: dict[str, dict[str, Any]] = {}
    live_by_name: dict[str, list[str]] = {}
    index_loaded = False
    cursor: str | None = None
    seen_cursors: set[str] = set()

    while True:
        path = "/api/v1/workflows"
        if cursor:
            path = f"/api/v1/workflows?cursor={urllib.parse.quote(cursor, safe='')}"
        resp = call_request(path, method="GET")
        data = resp.get("data") if isinstance(resp, dict) else None
        if not isinstance(data, list):
            break
        index_loaded = True
        for item in data:
            if not isinstance(item, dict):
                continue
            if item.get("isArchived") is True:
                continue
            wf_id = str(item.get("id") or "").strip()
            if not wf_id:
                continue
            live_by_id[wf_id] = item
            wf_name = str(item.get("name") or "").strip()
            if wf_name:
                ids_for_name = live_by_name.setdefault(wf_name, [])
                if wf_id not in ids_for_name:
                    ids_for_name.append(wf_id)

        next_cursor = resp.get("nextCursor") if isinstance(resp, dict) else None
        if not isinstance(next_cursor, str) or not next_cursor.strip():
            break
        next_cursor = next_cursor.strip()
        if next_cursor in seen_cursors:
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor

    for wf_name in live_by_name:
        live_by_name[wf_name].sort()

    return live_by_id, live_by_name, index_loaded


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
    try:
        live_by_id, live_by_name, index_loaded = _fetch_live_workflow_index(_call_request)
    except urllib.error.HTTPError as exc:
        reason = _redact_secrets(
            f"HTTP {exc.code} fetching live workflow index: {exc}",
            secrets_to_redact,
        )
        for wf_id in sorted(local_wfs.keys()):
            name = str(local_wfs[wf_id].get("name") or wf_id)
            results.append({"id": wf_id, "name": name, "status": "error", "reasons": [reason]})
        return {
            "mode": "apply" if apply else "dry-run",
            "total": len(results),
            "in_sync": 0,
            "drifted": 0,
            "missing": 0,
            "updated": 0,
            "created": 0,
            "id_mismatch": 0,
            "duplicate_name": 0,
            "invalid_reference": 0,
            "invalid_credentials": 0,
            "errors": len(results),
            "workflows": results,
        }
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = _redact_secrets(str(exc), secrets_to_redact)
        for wf_id in sorted(local_wfs.keys()):
            name = str(local_wfs[wf_id].get("name") or wf_id)
            results.append({"id": wf_id, "name": name, "status": "error", "reasons": [reason]})
        return {
            "mode": "apply" if apply else "dry-run",
            "total": len(results),
            "in_sync": 0,
            "drifted": 0,
            "missing": 0,
            "updated": 0,
            "created": 0,
            "id_mismatch": 0,
            "duplicate_name": 0,
            "invalid_reference": 0,
            "invalid_credentials": 0,
            "errors": len(results),
            "workflows": results,
        }

    known_live_ids: set[str] = set(live_by_id.keys())

    for wf_id in sorted(local_wfs.keys()):
        local_wf = local_wfs[wf_id]
        name = str(local_wf.get("name") or wf_id)
        live_wf: dict[str, Any] | None = None
        exists = False

        if index_loaded and wf_id not in live_by_id:
            live_wf = None
            exists = False
        elif wf_id in live_by_id and isinstance(live_by_id[wf_id].get("nodes"), list):
            live_wf = live_by_id[wf_id]
            exists = True
        else:
            try:
                live_wf = _call_request(f"/api/v1/workflows/{wf_id}", method="GET")
                exists = True
                known_live_ids.add(wf_id)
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
                            "reasons": [
                                _redact_secrets(
                                    f"HTTP {exc.code} fetching live workflow",
                                    secrets_to_redact,
                                )
                            ],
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
            matching_live_ids = live_by_name.get(name, [])
            if len(matching_live_ids) > 1:
                results.append(
                    {
                        "id": wf_id,
                        "name": name,
                        "status": "duplicate_name",
                        "reasons": [
                            f"multiple live workflows share name {name!r}: {', '.join(matching_live_ids)}; "
                            "refusing to POST duplicate workflow"
                        ],
                    }
                )
                continue
            if len(matching_live_ids) == 1:
                existing_live_id = matching_live_ids[0]
                results.append(
                    {
                        "id": wf_id,
                        "name": name,
                        "status": "id_mismatch",
                        "reasons": [
                            f"live workflow {name!r} already exists with id '{existing_live_id}' "
                            f"(local id '{wf_id}'); reconcile git ID instead of calling POST"
                        ],
                    }
                )
                continue
            if apply:
                body = build_n8n_update_payload(local_wf)
                created_resp = _call_request("/api/v1/workflows", method="POST", payload=body)
                created_id = str((created_resp or {}).get("id") or "").strip() if isinstance(created_resp, dict) else ""
                if created_id:
                    known_live_ids.add(created_id)
                known_live_ids.add(wf_id)
                results.append({"id": wf_id, "name": name, "status": "created", "reasons": ["missing in live n8n"]})
            else:
                results.append({"id": wf_id, "name": name, "status": "missing", "reasons": ["missing in live n8n"]})
            continue

        active_matching_ids = [
            lid
            for lid in live_by_name.get(name, [])
            if live_by_id.get(lid, {}).get("active") is not False
        ]
        if len(active_matching_ids) > 1:
            results.append(
                {
                    "id": wf_id,
                    "name": name,
                    "status": "duplicate_name",
                    "reasons": [
                        f"multiple active live workflows share name {name!r}: {', '.join(active_matching_ids)}; "
                        "deactivate or archive duplicate live workflows before syncing"
                    ],
                }
            )
            continue

        drift = compute_workflow_drift(local_wf, live_wf)
        merged = merge_credentials_from_live(local_wf, live_wf)
        merged_cred_issues = validate_credential_bindings(merged)
        orphaned_cred_issues = _find_orphaned_live_http_credentials(local_wf, live_wf)

        if merged_cred_issues:
            results.append(
                {
                    "id": wf_id,
                    "name": name,
                    "status": "invalid_credentials",
                    "reasons": [*merged_cred_issues, *orphaned_cred_issues, *drift],
                }
            )
            continue

        effective_drift = [*drift, *orphaned_cred_issues]
        if not effective_drift:
            results.append({"id": wf_id, "name": name, "status": "in_sync", "reasons": []})
            continue

        if apply:
            unknown_refs = [
                (node_name, target_id)
                for node_name, target_id in extract_execute_workflow_targets(merged)
                if not target_id or target_id not in known_live_ids
            ]
            if unknown_refs:
                results.append(
                    {
                        "id": wf_id,
                        "name": name,
                        "status": "invalid_reference",
                        "reasons": [
                            f"executeWorkflow node '{node_name}' references unknown live workflowId '{target_id}'; refusing PUT"
                            for node_name, target_id in unknown_refs
                        ],
                    }
                )
                continue
            body = build_n8n_update_payload(merged)
            _call_request(f"/api/v1/workflows/{wf_id}", method="PUT", payload=body)
            results.append({"id": wf_id, "name": name, "status": "updated", "reasons": effective_drift})
        else:
            results.append({"id": wf_id, "name": name, "status": "drifted", "reasons": effective_drift})

    summary = {
        "mode": "apply" if apply else "dry-run",
        "total": len(results),
        "in_sync": sum(1 for r in results if r["status"] == "in_sync"),
        "drifted": sum(1 for r in results if r["status"] == "drifted"),
        "missing": sum(1 for r in results if r["status"] == "missing"),
        "updated": sum(1 for r in results if r["status"] == "updated"),
        "created": sum(1 for r in results if r["status"] == "created"),
        "id_mismatch": sum(1 for r in results if r["status"] == "id_mismatch"),
        "duplicate_name": sum(1 for r in results if r["status"] == "duplicate_name"),
        "invalid_reference": sum(1 for r in results if r["status"] == "invalid_reference"),
        "invalid_credentials": sum(1 for r in results if r["status"] == "invalid_credentials"),
        "errors": sum(1 for r in results if r["status"] in _FAILURE_STATUSES),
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
