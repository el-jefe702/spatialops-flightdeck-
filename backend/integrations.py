#!/usr/bin/env python3
"""
SpatialOps Flight Deck -- External Integrations (Gmail Drafts, Google Drive, Qdrant 768-D)
Uses Python stdlib urllib only. Enforces strict one-model-per-collection isolation:
  - drive_knowledge_768d & flightdeck_<entity>_768d: ONLY models/gemini-embedding-001 (768-D).
  - client_<slug>_nomic_768d: zero-egress private NDA vault using local Ollama nomic-embed-text.
  - Never writes dummy hashed or [0.01]*768 fallback vectors into Qdrant; failed chunks stage for retry.
  - Fails fast on blank QDRANT_API_KEY for Qdrant writes.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from email.message import EmailMessage
from enum import Enum
from typing import Any

try:
    import branding  # type: ignore
    import circuit_breaker  # type: ignore
    import gemini_breaker  # type: ignore
    import ollama_helpers  # type: ignore
except ImportError:
    from backend import branding  # type: ignore
    from backend import circuit_breaker  # type: ignore
    from backend import gemini_breaker  # type: ignore
    from backend import ollama_helpers  # type: ignore

try:
    import colab_cad_client  # type: ignore
except ImportError:
    from backend import colab_cad_client  # type: ignore

SHARED_REQUIRED_EMBED_MODEL = "models/gemini-embedding-001"
_OTHER_INT_MOD = circuit_breaker.get_dual_import_module(__name__)
_CIRCUIT_LOCK: threading.Lock = gemini_breaker._BREAKER_LOCK


class _GeminiEmbedBreakerStateProxy(dict[str, Any]):
    """Backward-compatible dict view over shared gemini_breaker._BREAKER_STATE."""

    _KEY_MAP = {
        "gemini_trip_until": "trip_until",
        "gemini_state": "state",
        "gemini_probe_in_flight": "probe_in_flight",
    }

    def __getitem__(self, key: str) -> Any:
        mapped = self._KEY_MAP.get(key)
        if mapped is not None:
            return gemini_breaker._BREAKER_STATE[mapped]
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        mapped = self._KEY_MAP.get(key)
        if mapped is not None:
            return gemini_breaker._BREAKER_STATE.get(mapped, default)
        return super().get(key, default)

    def __setitem__(self, key: str, value: Any) -> None:
        mapped = self._KEY_MAP.get(key)
        if mapped is not None:
            gemini_breaker._BREAKER_STATE[mapped] = value
            return
        super().__setitem__(key, value)


_EMBED_BREAKER_STATE: dict[str, Any] = circuit_breaker.resolve_shared_attr(
    __name__,
    "_EMBED_BREAKER_STATE",
    _GeminiEmbedBreakerStateProxy,
)
_GEMINI_EMBED_TRIP_UNTIL = float(gemini_breaker._BREAKER_STATE["trip_until"])
_QDRANT_ENSURED_LOCK: threading.Lock = circuit_breaker.resolve_shared_attr(
    __name__,
    "_QDRANT_ENSURED_LOCK",
    threading.Lock,
)
_QDRANT_ENSURED_COLLECTIONS: set[tuple[str, str]] = circuit_breaker.resolve_shared_attr(
    __name__,
    "_QDRANT_ENSURED_COLLECTIONS",
    set,
)


def _sync_gemini_embed_trip_until(val: float | None = None) -> float:
    global _GEMINI_EMBED_TRIP_UNTIL
    synced = float(gemini_breaker._BREAKER_STATE["trip_until"] if val is None else val)
    _GEMINI_EMBED_TRIP_UNTIL = synced
    other_mod = circuit_breaker.get_dual_import_module(__name__)
    if other_mod is not None:
        other_mod.__dict__["_GEMINI_EMBED_TRIP_UNTIL"] = synced
    return synced


def _get_gemini_embed_trip_until() -> float:
    return float(gemini_breaker._BREAKER_STATE["trip_until"])


def _set_gemini_embed_trip_until(val: float) -> None:
    gemini_breaker._BREAKER_STATE["trip_until"] = float(val)
    _sync_gemini_embed_trip_until(float(val))


def _acquire_gemini_embed_breaker_slot() -> tuple[bool, bool]:
    """Acquire permission to call Gemini embeddings under the shared Gemini circuit breaker."""
    return gemini_breaker.acquire_gemini_breaker_slot()


def _record_gemini_embed_breaker_success(is_probe: bool = False) -> None:
    """Close the shared Gemini circuit breaker and clear any in-flight half-open probe slot."""
    gemini_breaker.record_gemini_breaker_success(is_probe)
    _sync_gemini_embed_trip_until()


def _trip_gemini_embed_circuit_breaker(cooldown: float) -> None:
    """Trip the shared Gemini circuit breaker for cooldown seconds."""
    gemini_breaker.trip_gemini_circuit_breaker(
        source="gemini embed",
        cooldown=cooldown,
        primary_env="GEMINI_CIRCUIT_COOLDOWN",
    )
    _sync_gemini_embed_trip_until()


def _release_gemini_embed_probe_slot(reopen: bool = True, cooldown: float = 15.0) -> None:
    """Release an in-flight Gemini half-open probe slot, optionally re-opening for cooldown."""
    gemini_breaker.release_gemini_probe_slot(
        reopen=reopen,
        cooldown=cooldown,
        primary_env="GEMINI_CIRCUIT_COOLDOWN",
        reason="gemini embed probe did not complete",
    )
    _sync_gemini_embed_trip_until()


def is_gemini_embed_circuit_open() -> bool:
    """Return True while the shared Gemini circuit breaker is in cooldown or probing."""
    return gemini_breaker.is_gemini_circuit_open()


def reset_embed_circuit_breaker() -> None:
    """Reset the shared Ollama and Gemini circuit breakers (used by unit tests)."""
    ollama_helpers.reset_ollama_circuit_breaker()
    gemini_breaker.reset_gemini_circuit_breaker()
    _sync_gemini_embed_trip_until(0.0)


def get_embed_breaker_state() -> dict[str, dict[str, Any]]:
    """Return structured circuit-breaker telemetry for Ollama and shared Gemini callers."""
    ollama_state = ollama_helpers.get_ollama_gen_breaker_state()
    gemini_state = gemini_breaker.get_gemini_breaker_state()
    return {
        "ollama_embed": {
            "circuit_open": bool(ollama_state.get("circuit_open", False)),
            "cooldown_remaining_s": float(ollama_state.get("cooldown_remaining_s", 0.0)),
            "model": os.environ.get("OLLAMA_EMBED_MODEL", "nomic-embed-text"),
        },
        "gemini_embed": {
            "circuit_open": bool(gemini_state.get("circuit_open", False)),
            "cooldown_remaining_s": float(gemini_state.get("cooldown_remaining_s", 0.0)),
            "model": SHARED_REQUIRED_EMBED_MODEL,
            "configured": bool((os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()),
        },
    }


def reset_qdrant_collection_cache() -> None:
    """Clear the cached ensured Qdrant collections (used by unit tests)."""
    with _QDRANT_ENSURED_LOCK:
        _QDRANT_ENSURED_COLLECTIONS.clear()


def _require_qdrant_api_key(api_key: str) -> str:
    cleaned = str(api_key or "").strip()
    if not cleaned:
        raise ValueError("QDRANT_API_KEY is blank; refusing Qdrant write")
    return cleaned


TENANT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class IsolationClassification(str, Enum):
    """Canonical isolation classification enum enforced at API/webhook ingress."""

    CLIENT_ISOLATED = "CLIENT-ISOLATED"
    INTERNAL = "INTERNAL"


CANONICAL_ISOLATION_VALUES: tuple[str, ...] = (
    IsolationClassification.CLIENT_ISOLATED.value,
    IsolationClassification.INTERNAL.value,
)
_CANONICAL_ISOLATION_SET = frozenset(CANONICAL_ISOLATION_VALUES)


def validate_isolation_classification(
    raw: Any,
    *,
    field_name: str = "classification",
) -> str | None:
    """Strictly validate an optional ingress isolation/classification field.

    Returns None if raw is None. Otherwise requires an exact canonical enum
    string ('CLIENT-ISOLATED' or 'INTERNAL') and raises ValueError on any
    non-canonical value (including underscore variants like 'CLIENT_ISOLATED').
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(
            f"Invalid {field_name} value {raw!r}. "
            f"Allowed canonical values: {', '.join(CANONICAL_ISOLATION_VALUES)}."
        )
    cleaned = raw.strip()
    if cleaned not in _CANONICAL_ISOLATION_SET:
        raise ValueError(
            f"Invalid {field_name} value {raw!r}. "
            f"Allowed canonical values: {', '.join(CANONICAL_ISOLATION_VALUES)}."
        )
    return cleaned


def validate_ingress_isolation_fields(
    body: dict[str, Any] | None,
    *,
    allow_empty_string: bool = False,
) -> tuple[bool, dict[str, Any] | None, str | None]:
    """Validate optional 'classification' and 'isolation' fields on ingress payloads.

    Returns (is_valid, error_payload_or_None, canonical_value_or_None).
    """
    if not isinstance(body, dict):
        return True, None, None

    containers: list[tuple[str, dict[str, Any]]] = [("", body)]
    nested = body.get("payload")
    if isinstance(nested, dict):
        containers.append(("payload.", nested))

    resolved: dict[str, str] = {}
    for prefix, container in containers:
        for key in ("classification", "isolation"):
            if key not in container or container.get(key) is None:
                continue
            raw_val = container.get(key)
            if allow_empty_string and isinstance(raw_val, str) and raw_val.strip() == "":
                continue
            field_label = f"{prefix}{key}"
            try:
                canonical = validate_isolation_classification(raw_val, field_name=field_label)
            except ValueError as exc:
                return (
                    False,
                    {
                        "error": "invalid_isolation_classification",
                        "field": field_label,
                        "value": raw_val,
                        "allowed": list(CANONICAL_ISOLATION_VALUES),
                        "message": str(exc),
                    },
                    None,
                )
            if canonical is not None:
                resolved[field_label] = canonical

    distinct = set(resolved.values())
    if len(distinct) > 1:
        return (
            False,
            {
                "error": "conflicting_isolation_classification",
                "fields": resolved,
                "allowed": list(CANONICAL_ISOLATION_VALUES),
                "message": (
                    "Conflicting isolation/classification values provided. "
                    f"Allowed canonical values: {', '.join(CANONICAL_ISOLATION_VALUES)}."
                ),
            },
            None,
        )
    canonical_value = next(iter(distinct)) if distinct else None
    return True, None, canonical_value


def normalize_isolation_classification(raw: Any) -> str:
    """Defense-in-depth fail-closed egress normalizer for isolation labels.

    Returns '' when raw is None or blank so callers can fall back to boolean flags.
    Normalizes any non-empty variant (including underscore 'CLIENT_ISOLATED',
    bracketed '[CLIENT-ISOLATED]', or unknown strings) fail-closed to
    'CLIENT-ISOLATED'; returns 'INTERNAL' only for explicit 'INTERNAL'.
    """
    if raw is None:
        return ""
    text = str(raw).strip()
    if not text:
        return ""
    cleaned = re.sub(r"^\[+|\]+$", "", text).strip().upper()
    cleaned = re.sub(r"[\s_-]+", "-", cleaned)
    if cleaned == IsolationClassification.INTERNAL.value:
        return IsolationClassification.INTERNAL.value
    return IsolationClassification.CLIENT_ISOLATED.value


def _is_truthy_isolated_flag(val: Any) -> bool:
    if val is None or val is False or val == 0:
        return False
    if val is True or val == 1:
        return True
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("", "false", "0", "no", "n"):
            return False
        return True
    return bool(val)


def is_isolated_classification(payload: dict[str, Any] | None) -> bool:
    """Return True (fail closed) if payload signals CLIENT-ISOLATED via flags or labels."""
    if not isinstance(payload, dict):
        return False
    for flag_key in ("isolated", "client_isolated", "is_client_isolated"):
        if _is_truthy_isolated_flag(payload.get(flag_key)):
            return True
    for label_key in ("classification", "isolation"):
        normalized = normalize_isolation_classification(payload.get(label_key))
        if normalized and normalized != IsolationClassification.INTERNAL.value:
            return True
    return False
INTERNAL_TENANT_IDS = frozenset({
    "spatialops",
    "spatialops-internal",
    "spatialops_internal",
    "spatialops-llc",
    "spatialops_llc",
    "slcreations",
    "slcreations-llc",
    "slcreations_llc",
    "defiant-fungi",
    "defiant_fungi",
    "defiantfungi",
    "internal",
})
TENANT_ALLOWED_N8N_WORKFLOWS = frozenset({
    "wf-00-intake",
    "wf-00b-fieldit-wo",
    "wf-01-lock-gate",
    "wf-02c-docs",
    "wf-03-quote",
    "wf-04-catalog",
    "wf-05-audit",
    "flightdeck-doc-autodraft",
    "spatialops-flightdeck-intake",
})
STATIC_N8N_CREDENTIAL_ID = "gXO4TxzGWO2SBo5R"


def validate_tenant_id(tenant_id: Any) -> str:
    """Validate and normalize tenant_id to safe [A-Za-z0-9_-]{1,64} characters."""
    cleaned = str(tenant_id or "").strip()
    if not cleaned or not TENANT_ID_RE.fullmatch(cleaned):
        raise ValueError("tenant_id is required and must match ^[A-Za-z0-9_-]{1,64}$")
    return cleaned


def _is_fieldit_token(value: Any) -> bool:
    norm = re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower())
    return norm in {"fieldit", "fielditwhitelabel", "itwhitelabel", "itfieldservices"}


def is_external_tenant(
    tenant_id: Any = "",
    entity: Any = "",
    avenue: Any = "",
    brand: Any = "",
) -> bool:
    """Return True when the workload belongs to FieldIT or a non-allowlisted external tenant."""
    if _is_fieldit_token(entity) or _is_fieldit_token(avenue) or _is_fieldit_token(brand):
        return True
    cleaned = str(tenant_id or "").strip().lower()
    if cleaned and cleaned not in INTERNAL_TENANT_IDS:
        return True
    return False


_ISOLATED_LABEL_TOKENS = frozenset({"CLIENT_ISOLATED", "ISOLATED"})
_ISOLATION_LABEL_FIELDS = ("classification", "isolation", "firewall_class", "isolation_tier")
_ISOLATION_FLAG_FIELDS = ("isolated", "client_isolated", "is_client_isolated")


def _normalize_isolation_token(value: Any) -> str:
    """Normalize an isolation label by stripping whitespace/brackets, uppercasing, and collapsing separators."""
    if value is None or isinstance(value, bool):
        return ""
    cleaned = str(value).strip(" \t\r\n[]").upper()
    if not cleaned:
        return ""
    return re.sub(r"[-_\s]+", "_", cleaned).strip("_")


def _is_truthy_isolation_flag(value: Any) -> bool:
    """Evaluate boolean/numeric/string isolation flags without treating 'false'/'0'/'no' as True."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"", "0", "false", "no", "off", "none", "null"}:
            return False
        return True
    return bool(value)


def is_client_isolated_payload(payload: dict[str, Any] | None) -> bool:
    """Fail-closed check for client isolation across normalized label fields and boolean flags."""
    if not isinstance(payload, dict):
        return False
    for flag_key in _ISOLATION_FLAG_FIELDS:
        if _is_truthy_isolation_flag(payload.get(flag_key)):
            return True
    for label_key in _ISOLATION_LABEL_FIELDS:
        if _normalize_isolation_token(payload.get(label_key)) in _ISOLATED_LABEL_TOKENS:
            return True
    return False


def _n8n_webhook_allowed_hosts() -> list[str]:
    configured = [
        h.strip()
        for h in os.environ.get("N8N_WEBHOOK_ALLOWED_HOSTS", "").split(",")
        if h.strip()
    ]
    if configured:
        return configured
    return list(colab_cad_client.DEFAULT_N8N_ALLOWED_HOSTS)


_N8N_OAUTH_CACHE: dict[str, Any] = {"access_token": "", "expires_at": 0.0}


def _acquire_n8n_oauth_jwt() -> str:
    """Acquire and cache a short-lived OAuth2 client-credentials JWT for outbound n8n calls."""
    token_url = os.environ.get("N8N_OIDC_TOKEN_URL", "").strip() or os.environ.get("OIDC_TOKEN_URL", "").strip()
    client_id = os.environ.get("N8N_OIDC_CLIENT_ID", "").strip() or os.environ.get("OIDC_CLIENT_ID", "").strip()
    client_secret = os.environ.get("N8N_OIDC_CLIENT_SECRET", "").strip() or os.environ.get("OIDC_CLIENT_SECRET", "").strip()
    if not (token_url and client_id and client_secret):
        return ""
    now = time.time()
    if _N8N_OAUTH_CACHE["access_token"] and now < (_N8N_OAUTH_CACHE["expires_at"] - 30.0):
        return str(_N8N_OAUTH_CACHE["access_token"])
    form: dict[str, str] = {
        "grant_type": "client_credentials",
        "client_id": client_id,
        "client_secret": client_secret,
    }
    audience = os.environ.get("N8N_OIDC_AUDIENCE", "").strip() or os.environ.get("OIDC_AUDIENCE", "").strip()
    if audience:
        form["audience"] = audience
    req = urllib.request.Request(
        token_url,
        data=urllib.parse.urlencode(form).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=6) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    tok = str(data.get("access_token") or "").strip()
    if not tok:
        return ""
    try:
        ttl = max(30.0, min(float(data.get("expires_in", 900)), 900.0))
    except (TypeError, ValueError):
        ttl = 900.0
    _N8N_OAUTH_CACHE["access_token"] = tok
    _N8N_OAUTH_CACHE["expires_at"] = time.time() + ttl
    return tok


def _post_n8n_webhook(
    payload: dict[str, Any],
    tenant_id: str = "",
    *,
    target_url: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    url = str(target_url if target_url is not None else os.environ.get("N8N_PUSH_WEBHOOK_URL", "")).strip()
    if not url:
        return {}
    try:
        validated_url = colab_cad_client.validate_outbound_url(
            url,
            allowed_hosts=_n8n_webhook_allowed_hosts(),
            require_allowlist=True,
            allow_local_http=False,
            allow_path=True,
        )
    except ValueError as e:
        return {
            "mode": "local_staged",
            "status": "BLOCKED",
            "n8n_error": colab_cad_client.sanitize_error_text(e),
        }

    token = ""
    try:
        token = _acquire_n8n_oauth_jwt()
    except Exception as exc:
        sanitized = colab_cad_client.sanitize_error_text(exc)
        print(f"[flightdeck-integrations] n8n OAuth2 token request failed: {sanitized}", file=sys.stderr, flush=True)
        return {
            "mode": "local_staged",
            "status": "BLOCKED",
            "n8n_error": f"OAuth2 client-credentials token request failed: {sanitized}",
        }
    if not token:
        token = (
            os.environ.get("N8N_INTERNAL_SERVICE_TOKEN", "").strip()
            or os.environ.get("N8N_WEBHOOK_TOKEN", "").strip()
        )
    if not token:
        return {
            "mode": "local_staged",
            "status": "BLOCKED",
            "n8n_error": "OIDC client credentials, N8N_INTERNAL_SERVICE_TOKEN, or N8N_WEBHOOK_TOKEN is required for outbound n8n webhook requests",
        }
    inbound_api_token = os.environ.get("FLIGHTDECK_API_TOKEN", "").strip()
    if inbound_api_token and hmac.compare_digest(
        token.encode("utf-8"),
        inbound_api_token.encode("utf-8"),
    ):
        return {
            "mode": "local_staged",
            "status": "BLOCKED",
            "n8n_error": "Outbound n8n webhook token must not match inbound FLIGHTDECK_API_TOKEN; configure a dedicated OIDC client credential, N8N_INTERNAL_SERVICE_TOKEN, or N8N_WEBHOOK_TOKEN",
        }

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "User-Agent": "SpatialOpsFlightDeck/1.2",
        "X-FlightDeck-Proxy": "authenticated-api",
    }
    if tenant_id:
        clean_tid = str(tenant_id).strip()
        headers["X-FlightDeck-Tenant-Id"] = clean_tid
        headers["X-Tenant-Id"] = clean_tid
        if isinstance(payload, dict) and "is_external_tenant" in payload:
            is_ext = bool(payload.get("is_external_tenant"))
        else:
            is_ext = is_external_tenant(
                clean_tid,
                entity=payload.get("entity") if isinstance(payload, dict) else "",
                avenue=payload.get("avenue") if isinstance(payload, dict) else "",
                brand=payload.get("brand") if isinstance(payload, dict) else "",
            )
        headers["X-Tenant-Scope"] = "external" if is_ext else "internal"
    if extra_headers:
        for k, v in extra_headers.items():
            if k.lower() != "authorization":
                headers[k] = str(v)

    req = urllib.request.Request(
        validated_url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            return {"mode": "n8n_webhook", "status": resp.status, "response": resp.read().decode("utf-8", errors="replace")[:300]}
    except Exception as e:
        sanitized = colab_cad_client.sanitize_error_text(e, secrets=[token])
        print(f"[flightdeck-integrations] n8n webhook POST failed: {sanitized}", file=sys.stderr, flush=True)
        return {
            "mode": "local_staged",
            "n8n_error": sanitized,
        }


def stamp_tenant_n8n_payload(
    tenant_id: str,
    payload: dict[str, Any] | None,
    *,
    entity: str = "",
    avenue: str = "",
    brand: str = "",
    force_isolated: bool = False,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate tenant_id and stamp fail-closed tenant/isolation fields and headers for outbound n8n calls."""
    validated_tenant = validate_tenant_id(tenant_id)
    body = dict(payload) if isinstance(payload, dict) else {}
    resolved_entity = str(entity or body.get("entity") or "").strip()
    resolved_avenue = str(avenue or body.get("avenue") or "").strip()
    resolved_brand = str(brand or body.get("brand") or "").strip()
    external = is_external_tenant(
        validated_tenant,
        entity=resolved_entity,
        avenue=resolved_avenue,
        brand=resolved_brand,
    )
    isolated_payload = (
        external
        or force_isolated
        or is_isolated_classification(body)
        or is_client_isolated_payload(body)
    )

    body["tenant_id"] = validated_tenant
    body["is_external_tenant"] = external
    body["internal_connectors_allowed"] = not external
    if isolated_payload:
        body["isolation"] = "CLIENT-ISOLATED"
        body["classification"] = "CLIENT-ISOLATED"
        body["isolated"] = True
        body["client_isolated"] = True
        body["is_client_isolated"] = True
        body["qdrant_768d_indexing"] = False
        body["allow_qdrant_768d"] = False
        body["qdrant_allowed"] = False
        body["create_gmail_draft"] = False

    tenant_headers = {
        "X-Tenant-Id": validated_tenant,
        "X-Tenant-Scope": "external" if external else "internal",
    }
    return body, tenant_headers


def _has_n8n_webhook_config() -> bool:
    """Return True when n8n webhook connectivity is configured via N8N_BASE_URL or N8N_PUSH_WEBHOOK_URL."""
    return bool(
        os.environ.get("N8N_BASE_URL", "").strip()
        or os.environ.get("N8N_PUSH_WEBHOOK_URL", "").strip()
    )


def _resolve_n8n_base_url() -> str:
    """Resolve the n8n base URL from N8N_BASE_URL, N8N_PUSH_WEBHOOK_URL origin, or the default host."""
    explicit = os.environ.get("N8N_BASE_URL", "").strip().rstrip("/")
    if explicit:
        return explicit
    push_url = os.environ.get("N8N_PUSH_WEBHOOK_URL", "").strip()
    if push_url:
        parsed = urllib.parse.urlparse(push_url)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    return "https://n8n.spatialops.llc"


def _map_manifest_files(manifest: dict[str, Any]) -> list[Any]:
    """Map manifest artifacts/files into flat entries compatible with WF_04_Drive_Catalog."""
    raw_artifacts = manifest.get("artifacts")
    raw_files = manifest.get("files")
    if isinstance(raw_artifacts, list) and raw_artifacts:
        raw_items = raw_artifacts
    elif isinstance(raw_files, list):
        raw_items = raw_files
    elif isinstance(raw_artifacts, list):
        raw_items = raw_artifacts
    else:
        return []

    mapped: list[Any] = []
    for item in raw_items:
        if isinstance(item, dict):
            name = str(item.get("name") or item.get("file") or "").strip()
            sha256 = str(item.get("sha256") or item.get("sha256_prefix") or "").strip()
            entry: dict[str, Any] = {}
            if name:
                entry["name"] = name
            if sha256:
                entry["sha256"] = sha256
            if "bytes" in item:
                entry["bytes"] = item["bytes"]
            if "text" in item:
                entry["text"] = item["text"]
            if "summary" in item:
                entry["summary"] = item["summary"]
            mapped.append(entry if entry else dict(item))
        elif isinstance(item, str):
            cleaned = item.strip()
            if cleaned:
                mapped.append(cleaned)
    return mapped


def dispatch_tenant_n8n_workflow(
    workflow_slug: str,
    tenant_id: str,
    payload: dict[str, Any],
    *,
    entity: str = "",
    avenue: str = "",
) -> dict[str, Any]:
    """API-mediated n8n ingress: validates tenant_id, enforces CLIENT-ISOLATED for external tenants,
    and dispatches through FlightDeck's server-side n8n webhook allowlist without exposing static
    n8n credentials to external callers.
    """
    validated_tenant = validate_tenant_id(tenant_id)
    slug = str(workflow_slug or "").strip().lower().lstrip("/")
    if slug not in TENANT_ALLOWED_N8N_WORKFLOWS:
        raise ValueError(f"Unsupported n8n workflow slug: {workflow_slug!r}")

    body, tenant_headers = stamp_tenant_n8n_payload(
        validated_tenant,
        payload,
        entity=entity,
        avenue=avenue,
    )

    base_url = _resolve_n8n_base_url()
    target_url = f"{base_url}/webhook/{slug}"
    return _post_n8n_webhook(
        body,
        tenant_id=validated_tenant,
        target_url=target_url,
        extra_headers=tenant_headers,
    )


def create_gmail_draft(draft_payload: dict[str, Any], pdf_path: str, isolated: bool = False) -> dict[str, Any]:
    payload = draft_payload if isinstance(draft_payload, dict) else {}
    resolved_tenant_id = str(
        payload.get("tenant_id")
        or os.environ.get("FLIGHTDECK_DEFAULT_TENANT_ID")
        or "spatialops"
    ).strip()
    external = bool(payload.get("is_external_tenant")) or is_external_tenant(
        resolved_tenant_id,
        entity=payload.get("entity"),
        avenue=payload.get("avenue"),
        brand=payload.get("brand"),
    )
    if isolated or external or is_isolated_classification(payload) or is_client_isolated_payload(payload):
        return {
            "mode": "blocked_client_isolated",
            "status": "BLOCKED",
            "reason": "[CLIENT-ISOLATED] active; Gmail and webhook draft sync blocked (local draft staged only).",
        }
    token = os.environ.get("GMAIL_ACCESS_TOKEN", "").strip()
    if not token:
        if _has_n8n_webhook_config():
            entity = str(payload.get("entity") or payload.get("brand") or "SpatialOps, LLC").strip()
            to_addr = str(payload.get("to") or "").strip() or os.environ.get("GMAIL_DEFAULT_TO", "").strip()
            raw_mode = str(payload.get("mode") or "").strip().upper()
            wf_mode = "MODE_2_CLOSEOUT" if (not raw_mode or raw_mode == "PLAIN_TEXT") else raw_mode
            raw_gross = payload.get("gross_amount")
            if raw_gross is None:
                raw_gross = payload.get("net_total")
            if raw_gross is None:
                raw_gross = payload.get("subtotal")
            try:
                gross_amount = float(raw_gross) if raw_gross is not None else 0.0
            except (TypeError, ValueError):
                gross_amount = 0.0
            flat_payload: dict[str, Any] = {
                "matter_id": str(payload.get("matter_id") or "").strip(),
                "tenant_id": resolved_tenant_id,
                "entity": entity,
                "to": to_addr,
                "mode": wf_mode,
                "gross_amount": gross_amount,
                "subject": str(payload.get("subject") or "").strip(),
                "body": str(payload.get("body") or "").strip(),
                "create_gmail_draft": True,
                "isolated": False,
                "isolation": IsolationClassification.INTERNAL.value,
                "classification": IsolationClassification.INTERNAL.value,
            }
            return dispatch_tenant_n8n_workflow(
                "wf-03-quote",
                resolved_tenant_id,
                flat_payload,
                entity=entity,
            )
        return {
            "mode": "local_staged",
            "note": "Set N8N_BASE_URL, N8N_PUSH_WEBHOOK_URL, or GMAIL_ACCESS_TOKEN in .env to push live Gmail drafts",
        }

    msg = EmailMessage()
    msg["Subject"] = draft_payload["subject"]
    msg["To"] = str(draft_payload.get("to") or "").strip() or os.environ.get("GMAIL_DEFAULT_TO", "")
    msg.set_content(draft_payload["body"])

    if os.path.exists(pdf_path):
        with open(pdf_path, "rb") as f:
            msg.add_attachment(
                f.read(),
                maintype="application",
                subtype="pdf",
                filename=os.path.basename(pdf_path),
            )

    raw_b64 = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    req = urllib.request.Request(
        "https://gmail.googleapis.com/gmail/v1/users/me/drafts",
        data=json.dumps({"message": {"raw": raw_b64}}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            return {"mode": "gmail_api", "draft_id": res.get("id"), "auto_send": False}
    except Exception as e:
        print(
            f"[flightdeck-integrations] Gmail draft request failed: {colab_cad_client.sanitize_error_text(e, secrets=[token])}",
            file=sys.stderr,
            flush=True,
        )
        return {"mode": "local_staged", "error": str(e)}


def sync_drive_catalog(manifest: dict[str, Any], manifest_path: str, isolated: bool = False) -> dict[str, Any]:
    m = manifest if isinstance(manifest, dict) else {}
    resolved_tenant_id = str(
        m.get("tenant_id")
        or os.environ.get("FLIGHTDECK_DEFAULT_TENANT_ID")
        or "spatialops"
    ).strip()
    qdrant_firewall = str(m.get("qdrant_firewall") or "").strip().upper()
    external = bool(m.get("is_external_tenant")) or is_external_tenant(
        resolved_tenant_id,
        entity=m.get("entity"),
        avenue=m.get("avenue"),
        brand=m.get("brand"),
    )
    if (
        isolated
        or external
        or is_isolated_classification(m)
        or is_client_isolated_payload(m)
        or qdrant_firewall in {"BLOCKED", "ISOLATED"}
    ):
        return {
            "mode": "blocked_client_isolated",
            "status": "BLOCKED",
            "reason": "[CLIENT-ISOLATED] active; Google Drive and webhook catalog sync blocked (local manifest staged only).",
        }
    token = os.environ.get("GDRIVE_ACCESS_TOKEN", "").strip()
    if not token:
        if _has_n8n_webhook_config():
            entity = str(m.get("entity") or "SpatialOps, LLC").strip()
            raw_qdrant_idx = m.get("qdrant_768d_indexing")
            if isinstance(raw_qdrant_idx, str):
                qdrant_indexing = raw_qdrant_idx.strip().lower() in {"true", "1", "yes"}
            elif raw_qdrant_idx is None:
                qdrant_indexing = False
            else:
                qdrant_indexing = bool(raw_qdrant_idx)
            manifest_path_str = str(manifest_path or "").strip()
            flat_payload: dict[str, Any] = {
                "matter_id": str(m.get("matter_id") or "").strip(),
                "tenant_id": resolved_tenant_id,
                "entity": entity,
                "isolated": False,
                "isolation": IsolationClassification.INTERNAL.value,
                "classification": normalize_isolation_classification(m.get("classification"))
                or IsolationClassification.INTERNAL.value,
                "qdrant_768d_indexing": qdrant_indexing,
                "qdrant_collection": str(m.get("qdrant_collection") or "drive_knowledge_768d").strip(),
                "drive_path": str(m.get("drive_path") or "").strip(),
                "files": _map_manifest_files(m),
                "manifest_filename": os.path.basename(manifest_path_str) or "manifest.json",
            }
            return dispatch_tenant_n8n_workflow(
                "wf-04-catalog",
                resolved_tenant_id,
                flat_payload,
                entity=entity,
            )
        return {
            "mode": "local_staged",
            "note": "Set N8N_BASE_URL, N8N_PUSH_WEBHOOK_URL, or GDRIVE_ACCESS_TOKEN in .env to sync to Google Drive",
        }

    manifest_path_str = str(manifest_path or "").strip()
    meta: dict[str, Any] = {
        "name": os.path.basename(manifest_path_str) or "manifest.json",
        "mimeType": "application/json",
    }
    parent_id = os.environ.get("GDRIVE_ROOT_FOLDER_ID", "").strip()
    if parent_id:
        meta["parents"] = [parent_id]

    boundary = "SpatialOpsFlightDeckBoundary726"
    if manifest_path_str and not manifest_path_str.startswith("s3://") and os.path.isfile(manifest_path_str):
        with open(manifest_path_str, "rb") as f:
            file_bytes = f.read()
    else:
        file_bytes = json.dumps(m, indent=2).encode("utf-8")

    body = (
        f"--{boundary}\r\n"
        f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
        f"{json.dumps(meta)}\r\n"
        f"--{boundary}\r\n"
        f"Content-Type: application/json\r\n\r\n"
    ).encode("utf-8") + file_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

    req = urllib.request.Request(
        "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart",
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/related; boundary={boundary}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            return {"mode": "gdrive_api", "file_id": res.get("id")}
    except Exception as e:
        print(
            f"[flightdeck-integrations] Google Drive upload failed: {colab_cad_client.sanitize_error_text(e, secrets=[token])}",
            file=sys.stderr,
            flush=True,
        )
        return {"mode": "local_staged", "error": str(e)}


_WL_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_WL_PHONE_RE = re.compile(r"(?<!\w)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}(?!\w)")
_WL_URL_RE = re.compile(r"\bhttps?://[^\s<>'\"]+|\bwww\.[^\s<>'\"]+", re.IGNORECASE)
_WL_ADDR_RE = re.compile(
    r"\b\d{1,6}\s+[A-Za-z0-9.\-]+(?:\s+[A-Za-z0-9.\-]+){0,4}\s+"
    r"(?:St|Street|Ave|Avenue|Rd|Road|Blvd|Boulevard|Dr|Drive|Ln|Lane|Ct|Court|Way|Pl|Place|Ste|Suite)\b\.?",
    re.IGNORECASE,
)
_WL_MATTER_ID_RE = re.compile(r"\b(?:MAT|CASE|INV|PO|JOB|NDA|WO)[-_:#]?\s*[A-Z0-9]{3,}\b", re.IGNORECASE)
_WL_ENGRAVING_RE = re.compile(r"(?i)(?:engraving|inscription|text)\s*[:=]\s*[\"“][^\"”]+[\"”]")
_WL_NDA_RE = re.compile(r"(?i)\b(?:nda|non-disclosure|confidentiality\s+agreement|privileged)\b[^\n.]*\.?")


def white_label(text: str, extra_terms: list | None = None) -> str:
    cleaned = str(text or "")
    for term in extra_terms or []:
        t = str(term).strip()
        if len(t) >= 2:
            cleaned = re.sub(re.escape(t), "[CLIENT]", cleaned, flags=re.IGNORECASE)
    cleaned = _WL_EMAIL_RE.sub("[EMAIL]", cleaned)
    cleaned = _WL_PHONE_RE.sub("[PHONE]", cleaned)
    cleaned = _WL_URL_RE.sub("[URL]", cleaned)
    cleaned = _WL_ADDR_RE.sub("[ADDRESS]", cleaned)
    cleaned = _WL_MATTER_ID_RE.sub("[MATTER_ID]", cleaned)
    cleaned = _WL_ENGRAVING_RE.sub("engraving: [REDACTED]", cleaned)
    cleaned = _WL_NDA_RE.sub("[NDA_TERM]", cleaned)
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()


def embed_768(text: str, *, _timeout_override: float | None = None) -> tuple[list, str]:
    """Local Ollama nomic-embed-text (768-D) for zero-egress client_<slug>_nomic_768d vaults.
    No hashed fallback: on failure/timeout returns ([], reason) so caller stages for retry.
    """
    allowed, is_probe = ollama_helpers.acquire_ollama_breaker_slot()
    if not allowed:
        return [], "ollama_circuit_open"

    base = ollama_helpers._ollama_base_url()
    model = os.environ.get("OLLAMA_EMBED_MODEL", "nomic-embed-text")
    timeout = ollama_helpers._clamp_timeout(ollama_helpers.parse_positive_float_env("OLLAMA_EMBED_TIMEOUT", 3.5))
    if _timeout_override is not None and _timeout_override > 0.0:
        timeout = min(timeout, float(_timeout_override))
    succeeded = False
    tripped = False
    try:
        req = urllib.request.Request(
            f"{base}/api/embeddings",
            data=json.dumps({"model": model, "prompt": text[:4000]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            vec = json.loads(resp.read().decode("utf-8")).get("embedding") or []
        if isinstance(vec, list) and len(vec) == 768:
            ollama_helpers.record_ollama_breaker_success(is_probe)
            succeeded = True
            return vec, "ollama"
        vec_len = len(vec) if isinstance(vec, list) else type(vec).__name__
        ollama_helpers.trip_ollama_circuit_breaker(
            ValueError(f"invalid Ollama embedding vector length: {vec_len}"),
            source="ollama embed",
        )
        tripped = True
        return [], "ollama_unavailable"
    except Exception as _exc:
        ollama_helpers.trip_ollama_circuit_breaker(_exc, source="ollama embed")
        tripped = True
        return [], "ollama_unavailable"
    finally:
        if is_probe and not succeeded and not tripped:
            ollama_helpers.release_ollama_probe_slot(reopen=True, reason="ollama embed probe did not complete")


def embed_ollama_batch(texts: list[str]) -> list[tuple[list, str]]:
    """Batch-embed texts with local Ollama /api/embed, falling back to /api/embeddings on older servers."""
    if not texts:
        return []
    if embed_768 is not _ORIG_EMBED_768:
        return [embed_768(t) for t in texts]

    allowed, is_probe = ollama_helpers.acquire_ollama_breaker_slot()
    if not allowed:
        return [([], "ollama_circuit_open") for _ in texts]

    base = ollama_helpers._ollama_base_url()
    model = os.environ.get("OLLAMA_EMBED_MODEL", "nomic-embed-text")
    timeout = ollama_helpers._clamp_timeout(ollama_helpers.parse_positive_float_env("OLLAMA_EMBED_TIMEOUT", 3.5))
    batch_budget = min(
        ollama_helpers.parse_positive_float_env(
            "OLLAMA_EMBED_BATCH_TIMEOUT",
            ollama_helpers.OLLAMA_HARD_MAX_TIMEOUT,
        ),
        ollama_helpers.OLLAMA_HARD_MAX_TIMEOUT,
    )
    deadline = time.monotonic() + batch_budget
    succeeded = False
    tripped = False
    handoff = False
    try:
        req = urllib.request.Request(
            f"{base}/api/embed",
            data=json.dumps({"model": model, "input": [str(t or "")[:4000] for t in texts]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        raw_vecs = data.get("embeddings")
        if isinstance(raw_vecs, list) and len(raw_vecs) == len(texts):
            out = [
                (v, "ollama") if isinstance(v, list) and len(v) == 768 else ([], "ollama_unavailable")
                for v in raw_vecs
            ]
            if all(src == "ollama" for _, src in out):
                ollama_helpers.record_ollama_breaker_success(is_probe)
                succeeded = True
                return out
            ollama_helpers.trip_ollama_circuit_breaker(
                ValueError("Ollama batch embed returned empty or non-768D vector"),
                source="ollama batch embed",
            )
            tripped = True
            return out
        ollama_helpers.trip_ollama_circuit_breaker(
            ValueError("Ollama batch embed returned missing or mismatched embeddings payload"),
            source="ollama batch embed",
        )
        tripped = True
        return [([], "ollama_unavailable") for _ in texts]
    except urllib.error.HTTPError as http_err:
        if http_err.code in (404, 405):
            handoff = True
            if is_probe:
                ollama_helpers.release_ollama_probe_slot(reopen=False)
            results: list[tuple[list, str]] = []
            for idx, t in enumerate(texts):
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    results.extend([([], "ollama_timeout")] * (len(texts) - idx))
                    break
                results.append(embed_768(t, _timeout_override=min(timeout, remaining)))
            return results
        ollama_helpers.trip_ollama_circuit_breaker(http_err, source="ollama batch embed")
        tripped = True
        return [([], "ollama_unavailable") for _ in texts]
    except Exception as _exc:
        ollama_helpers.trip_ollama_circuit_breaker(_exc, source="ollama batch embed")
        tripped = True
        return [([], "ollama_unavailable") for _ in texts]
    finally:
        if is_probe and not succeeded and not tripped and not handoff:
            ollama_helpers.release_ollama_probe_slot(reopen=True, reason="ollama batch embed probe did not complete")


def embed_gemini_768(text: str) -> tuple[list, str]:
    """Embed text using models/gemini-embedding-001 (768-D) for shared collections."""
    api_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if not api_key:
        return [], "gemini_key_unset"
    allowed, is_probe = _acquire_gemini_embed_breaker_slot()
    if not allowed:
        return [], "gemini_circuit_open"
    timeout = ollama_helpers.parse_timeout_env("GEMINI_EMBED_TIMEOUT", 6.0)
    cooldown = gemini_breaker.resolve_gemini_cooldown("GEMINI_CIRCUIT_COOLDOWN")
    payload = {
        "model": SHARED_REQUIRED_EMBED_MODEL,
        "content": {"parts": [{"text": str(text or "")[:4000]}]},
        "outputDimensionality": 768,
    }
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:embedContent",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        method="POST",
    )
    succeeded = False
    tripped = False
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            vec = (json.loads(resp.read().decode("utf-8")).get("embedding") or {}).get("values") or []
            if len(vec) == 768:
                _record_gemini_embed_breaker_success(is_probe)
                succeeded = True
                return vec, SHARED_REQUIRED_EMBED_MODEL
    except Exception as _exc:
        if gemini_breaker.is_transient_gemini_error(_exc):
            _trip_gemini_embed_circuit_breaker(cooldown)
            tripped = True
            print(f"[flightdeck-integrations] gemini embed tripped circuit breaker ({cooldown:.0f}s): {_exc}", flush=True)
        else:
            print(f"[flightdeck-integrations] gemini embed request rejected: {_exc}", flush=True)
    finally:
        if is_probe and not succeeded and not tripped:
            _release_gemini_embed_probe_slot(reopen=True, cooldown=cooldown)
    return [], "gemini_error"


def embed_gemini_batch(texts: list[str], *, timeout: float | None = None) -> list[tuple[list, str]]:
    """Batch-embed texts using models/gemini-embedding-001 :batchEmbedContents (768-D)."""
    if not texts:
        return []
    if embed_gemini_768 is not _ORIG_EMBED_GEMINI_768:
        return [embed_gemini_768(t) for t in texts]

    api_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if not api_key:
        return [([], "gemini_key_unset") for _ in texts]
    allowed, is_probe = _acquire_gemini_embed_breaker_slot()
    if not allowed:
        return [([], "gemini_circuit_open") for _ in texts]

    per_chunk_timeout = ollama_helpers.parse_timeout_env("GEMINI_EMBED_TIMEOUT", 6.0)
    batch_budget = (
        ollama_helpers.clamp_timeout_value(
            timeout,
            ollama_helpers.OUTBOUND_HTTP_MAX_TIMEOUT,
            min_value=0.5,
            max_value=ollama_helpers.OUTBOUND_HTTP_MAX_TIMEOUT,
        )
        if timeout is not None
        else ollama_helpers.parse_timeout_env(
            "GEMINI_EMBED_BATCH_TIMEOUT",
            ollama_helpers.OUTBOUND_HTTP_MAX_TIMEOUT,
            min_value=0.5,
            max_value=ollama_helpers.OUTBOUND_HTTP_MAX_TIMEOUT,
        )
    )
    deadline = time.monotonic() + batch_budget
    cooldown = gemini_breaker.resolve_gemini_cooldown("GEMINI_CIRCUIT_COOLDOWN")
    results: list[tuple[list, str]] = []
    batch_size = 100
    succeeded = False
    tripped = False
    try:
        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            if start == 0:
                chunk_timeout = min(per_chunk_timeout, batch_budget)
            else:
                if tripped or (not is_probe and gemini_breaker.is_gemini_circuit_open()):
                    results.extend([([], "gemini_circuit_open") for _ in batch])
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    results.extend([([], "gemini_timeout")] * (len(texts) - start))
                    break
                chunk_timeout = min(per_chunk_timeout, remaining)
            payload = {
                "requests": [
                    {
                        "model": SHARED_REQUIRED_EMBED_MODEL,
                        "content": {"parts": [{"text": str(t or "")[:4000]}]},
                        "outputDimensionality": 768,
                    }
                    for t in batch
                ]
            }
            req = urllib.request.Request(
                "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:batchEmbedContents",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=chunk_timeout) as resp:
                    embeddings = json.loads(resp.read().decode("utf-8")).get("embeddings") or []
                chunk_ok = False
                for idx in range(len(batch)):
                    item = embeddings[idx] if idx < len(embeddings) else {}
                    vec = (item or {}).get("values") or []
                    if len(vec) == 768:
                        results.append((vec, SHARED_REQUIRED_EMBED_MODEL))
                        chunk_ok = True
                    else:
                        results.append(([], "gemini_error"))
                if chunk_ok and is_probe and not succeeded:
                    _record_gemini_embed_breaker_success(is_probe=True)
                    succeeded = True
            except Exception as _exc:
                if gemini_breaker.is_transient_gemini_error(_exc):
                    _trip_gemini_embed_circuit_breaker(cooldown)
                    tripped = True
                    print(
                        f"[flightdeck-integrations] gemini batch embed tripped circuit breaker ({cooldown:.0f}s): {_exc}",
                        flush=True,
                    )
                else:
                    print(
                        f"[flightdeck-integrations] gemini batch embed request rejected: {_exc}",
                        flush=True,
                    )
                results.extend([([], "gemini_error") for _ in batch])
    finally:
        if is_probe and not succeeded and not tripped:
            _release_gemini_embed_probe_slot(reopen=True, cooldown=cooldown)
    return results


_ORIG_EMBED_768 = embed_768
_ORIG_EMBED_GEMINI_768 = embed_gemini_768


def chunk_text(text: str, size: int = 900) -> list:
    paras, chunks, cur = [p.strip() for p in text.split("\n\n") if p.strip()], [], ""
    for p in paras:
        if len(cur) + len(p) > size and cur:
            chunks.append(cur)
            cur = ""
        cur = (cur + "\n\n" + p).strip()
    if cur:
        chunks.append(cur)
    return chunks[:24]  # hard cap per commit to bound embedding calls


_TENANT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_MATTER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def _validate_tenant_id(value: Any) -> str:
    """Validate and normalize a FieldIT tenant identifier (fail-closed)."""
    raw = str(value or "").strip()
    if not raw or not _TENANT_ID_RE.fullmatch(raw):
        raise ValueError(f"Invalid or missing tenant_id: {value!r}")
    return raw.lower()


def _validate_matter_id(value: Any) -> str:
    """Validate a matter identifier for tenant-scoped Qdrant operations (fail-closed)."""
    raw = str(value or "").strip()
    if not raw or not _MATTER_ID_RE.fullmatch(raw):
        raise ValueError(f"Invalid or missing matter_id: {value!r}")
    return raw


def tenant_collection_name(tenant_id: str) -> str:
    """Return the canonical per-tenant Qdrant collection name."""
    return f"tenant_{_validate_tenant_id(tenant_id)}_768d"


def _ensure_qdrant_payload_index(
    base_url: str,
    headers: dict[str, str],
    collection: str,
    field_name: str,
    field_schema: str = "keyword",
) -> None:
    try:
        with urllib.request.urlopen(
            urllib.request.Request(
                f"{base_url}/collections/{collection}/index?wait=true",
                data=json.dumps({"field_name": field_name, "field_schema": field_schema}).encode("utf-8"),
                headers=headers,
                method="PUT",
            ),
            timeout=4,
        ) as resp:
            resp.read()
    except urllib.error.HTTPError as http_err:
        if http_err.code != 409:
            print(f"[flightdeck-integrations] non-fatal index {collection}.{field_name}: {http_err}", flush=True)
    except Exception as _exc:
        print(f"[flightdeck-integrations] non-fatal index {collection}.{field_name}: {_exc}", flush=True)


def _ensure_qdrant_collection(base_url: str, headers: dict[str, str], collection: str) -> None:
    cache_key = (base_url, collection)
    with _QDRANT_ENSURED_LOCK:
        if cache_key in _QDRANT_ENSURED_COLLECTIONS:
            return
    ensured = False
    try:
        with urllib.request.urlopen(
            urllib.request.Request(
                f"{base_url}/collections/{collection}",
                data=json.dumps({"vectors": {"size": 768, "distance": "Cosine"}}).encode(),
                headers=headers,
                method="PUT",
            ),
            timeout=4,
        ) as resp:
            resp.read()
        ensured = True
    except urllib.error.HTTPError as http_err:
        if http_err.code == 409:
            ensured = True
        else:
            print(f"[flightdeck-integrations] non-fatal: {http_err}", flush=True)
    except Exception as _exc:
        print(f"[flightdeck-integrations] non-fatal: {_exc}", flush=True)

    if ensured:
        if collection.startswith("tenant_"):
            _ensure_qdrant_payload_index(base_url, headers, collection, "tenant_id", "keyword")
            _ensure_qdrant_payload_index(base_url, headers, collection, "matter_id", "keyword")
        with _QDRANT_ENSURED_LOCK:
            _QDRANT_ENSURED_COLLECTIONS.add(cache_key)


def _qdrant_put(url: str, api_key: str, collection: str, points: list) -> dict[str, Any]:
    checked_key = _require_qdrant_api_key(api_key)
    base_url = url.rstrip("/")
    headers = {"Content-Type": "application/json", "api-key": checked_key}
    cache_key = (base_url, collection)
    _ensure_qdrant_collection(base_url, headers, collection)

    body_bytes = json.dumps({"points": points}).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/collections/{collection}/points?wait=true",
        data=body_bytes,
        headers=headers,
        method="PUT",
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as http_err:
        if http_err.code == 404:
            with _QDRANT_ENSURED_LOCK:
                _QDRANT_ENSURED_COLLECTIONS.discard(cache_key)
            _ensure_qdrant_collection(base_url, headers, collection)
            retry_req = urllib.request.Request(
                f"{base_url}/collections/{collection}/points?wait=true",
                data=body_bytes,
                headers=headers,
                method="PUT",
            )
            with urllib.request.urlopen(retry_req, timeout=6) as resp:
                return json.loads(resp.read().decode("utf-8"))
        raise


def _shared_qdrant_block_reason(
    manifest: dict[str, Any] | None,
    state: dict[str, Any] | None = None,
) -> str | None:
    """Return block mode ('blocked_client_isolated' or 'blocked_unknown_entity') if blocked, else None."""
    m = manifest if isinstance(manifest, dict) else {}
    s = state if isinstance(state, dict) else {}
    unknown_entity = False

    for source in (m, s):
        indexing = source.get("qdrant_768d_indexing")
        if indexing is False or (isinstance(indexing, str) and indexing.strip().lower() == "false"):
            return "blocked_client_isolated"
        if is_isolated_classification(source) or is_client_isolated_payload(source):
            return "blocked_client_isolated"
        if str(source.get("qdrant_firewall") or "").strip().upper() in {"BLOCKED", "ISOLATED"}:
            return "blocked_client_isolated"
        raw_entity = source.get("entity")
        if raw_entity is not None and str(raw_entity).strip():
            try:
                if branding.resolve_entity_key(str(raw_entity)) == "it_whitelabel":
                    return "blocked_client_isolated"
            except ValueError:
                unknown_entity = True

    if unknown_entity:
        return "blocked_unknown_entity"
    return None


def _is_shared_qdrant_blocked(
    manifest: dict[str, Any] | None,
    state: dict[str, Any] | None = None,
) -> bool:
    """Fail-closed Qdrant isolation guard shared by push_two_tier, push_qdrant_768d, and Stage 04."""
    return _shared_qdrant_block_reason(manifest, state) is not None


def _is_indexing_opted_out(
    manifest: dict[str, Any] | None,
    state: dict[str, Any] | None = None,
) -> bool:
    """Return True if either manifest or state explicitly disables Qdrant indexing."""
    for source in (manifest if isinstance(manifest, dict) else {}, state if isinstance(state, dict) else {}):
        indexing = source.get("qdrant_768d_indexing")
        if indexing is False or (isinstance(indexing, str) and indexing.strip().lower() == "false"):
            return True
    return False


def _blocked_two_tier_result(mode: str, reason: str) -> dict[str, Any]:
    return {
        "mode": mode,
        "status": "BLOCKED",
        "reason": reason,
        "vault_collection": None,
        "kb_collection": None,
        "shared_collection": None,
        "vault_chunks": 0,
        "kb_chunks": 0,
        "shared_chunks": 0,
        "pending_vault_chunks": 0,
        "pending_shared_chunks": 0,
        "embed_sources": [],
    }


def push_two_tier(
    manifest: dict[str, Any],
    docs: list,
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    One embedding model per collection:
      - FieldIT (`it_whitelabel`): permanently blocked from `drive_knowledge_768d`,
        `flightdeck_<entity>_768d`, and Gemini embeddings, but allowed Tier 1 local
        `nomic-embed-text` upserts into `tenant_<tenant_id>_768d` when both a valid
        `tenant_id` and `matter_id` are provided (fail-closed if either is missing).
      - Hard isolation (internal avenues): when _is_shared_qdrant_blocked(manifest, state) triggers
        (isolated=True, qdrant_768d_indexing=False, classification=CLIENT-ISOLATED,
        qdrant_firewall in {BLOCKED, ISOLATED}), short-circuit immediately with zero
        Gemini API calls and zero Qdrant upserts.
      - Tier 1 (private zero-egress NDA vault): full text -> `tenant_<tenant_id>_768d`
        (for `it_whitelabel`) or `client_<slug>_nomic_768d` (local Ollama nomic-embed-text).
        If Ollama fails, chunk is queued in vault_nomic_pending.json (never dummy hashed vectors).
      - Tier 2 (internal KB): ONLY for non-it_whitelabel when qdrant_firewall == ALLOWED;
        white-labeled text -> flightdeck_<entity>_768d (models/gemini-embedding-001 ONLY).
      - Shared Mirror: drive_knowledge_768d ONLY when ALLOWED and not it_whitelabel (models/gemini-embedding-001 ONLY).
        If Gemini fails/unset, sanitized chunks stage in shared_gemini_pending.json for retry.
    """
    state_dict = state if isinstance(state, dict) else {}
    manifest_dict = manifest if isinstance(manifest, dict) else {}

    if "entity" in manifest_dict and manifest_dict.get("entity") is not None:
        raw_entity = str(manifest_dict.get("entity")).strip()
    elif "entity" in state_dict and state_dict.get("entity") is not None:
        raw_entity = str(state_dict.get("entity")).strip()
    else:
        raw_entity = ""
    try:
        entity = branding.resolve_entity_key(raw_entity)
    except ValueError as exc:
        return _blocked_two_tier_result(
            "blocked_unknown_entity",
            f"Fail-closed entity resolution rejected {raw_entity!r}: {exc}",
        )

    block_mode = _shared_qdrant_block_reason(manifest_dict, state_dict)
    if block_mode == "blocked_unknown_entity":
        return _blocked_two_tier_result(
            "blocked_unknown_entity",
            "Fail-closed entity resolution rejected unrecognized entity in manifest/state.",
        )

    raw_tenant = manifest_dict.get("tenant_id")
    if raw_tenant is None or not str(raw_tenant).strip():
        raw_tenant = state_dict.get("tenant_id")
    raw_matter = manifest_dict.get("matter_id")
    if raw_matter is None or not str(raw_matter).strip():
        raw_matter = state_dict.get("matter_id")

    tenant_id: str | None = None
    matter_id: str | None = None
    is_fieldit = entity == "it_whitelabel"

    if is_fieldit:
        if _is_indexing_opted_out(manifest_dict, state_dict):
            return _blocked_two_tier_result(
                "blocked_client_isolated",
                "[CLIENT-ISOLATED] indexing opted out; short-circuited with zero Gemini API calls and zero Qdrant upserts.",
            )
        try:
            tenant_id = _validate_tenant_id(raw_tenant)
            matter_id = _validate_matter_id(raw_matter)
        except ValueError as exc:
            return _blocked_two_tier_result(
                "blocked_client_isolated",
                f"FieldIT (it_whitelabel) Qdrant write failed closed: {exc}",
            )
    else:
        if block_mode == "blocked_client_isolated":
            return _blocked_two_tier_result(
                "blocked_client_isolated",
                "[CLIENT-ISOLATED] active; short-circuited with zero Gemini API calls and zero Qdrant upserts.",
            )
        if raw_tenant is not None and str(raw_tenant).strip():
            try:
                tenant_id = _validate_tenant_id(raw_tenant)
            except ValueError as exc:
                return _blocked_two_tier_result(
                    "blocked_client_isolated",
                    f"Invalid tenant_id rejected fail-closed: {exc}",
                )
        if raw_matter is not None and str(raw_matter).strip():
            matter_id = str(raw_matter).strip()

    slug = re.sub(r"[^a-z0-9]+", "_", str(manifest_dict.get("matter_slug") or manifest_dict.get("slug") or "matter").lower()).strip("_") or "matter"
    payload_tenant_id = tenant_id if tenant_id is not None else entity
    payload_matter_id = matter_id if matter_id is not None else slug

    allow_tier2 = (not is_fieldit) and str(manifest_dict.get("qdrant_firewall") or "").strip().upper() == "ALLOWED"
    allow_shared_mirror = allow_tier2 and (not is_fieldit)

    raw_denylist = manifest_dict.get("client_denylist")
    denylist = raw_denylist if isinstance(raw_denylist, list) else []
    client_terms = [
        manifest_dict.get("client_name", ""),
        manifest_dict.get("matter_slug", ""),
        manifest_dict.get("matter_id", ""),
        *denylist,
        state_dict.get("nickname", ""),
    ]
    vault_col = tenant_collection_name(tenant_id) if is_fieldit and tenant_id else f"client_{slug}_nomic_768d"
    kb_col = f"flightdeck_{entity}_768d"
    shared_col = os.environ.get("QDRANT_SHARED_COLLECTION", "drive_knowledge_768d").strip() or "drive_knowledge_768d"

    vault_pts: list[dict[str, Any]] = []
    kb_pts: list[dict[str, Any]] = []
    shared_pts: list[dict[str, Any]] = []
    pending_vault: list[dict[str, Any]] = []
    pending_shared: list[dict[str, Any]] = []
    embed_srcs = set()
    shared_guard_note = ""

    chunk_records: list[tuple[str, int, str, str]] = []
    for idx, doc in enumerate(docs or []):
        if isinstance(doc, dict):
            raw_text = doc.get("text", "")
            doc_id = doc.get("id") or doc.get("name") or f"{slug}_{idx}"
        elif isinstance(doc, (tuple, list)) and len(doc) >= 2:
            doc_id, raw_text = doc[0], doc[1]
        else:
            raw_text, doc_id = str(doc), f"{slug}_{idx}"
        for c_idx, ch in enumerate(chunk_text(str(raw_text))):
            clean = white_label(ch, extra_terms=client_terms) if allow_tier2 else ""
            chunk_records.append((str(doc_id), c_idx, ch, clean))

    if chunk_records:
        raw_chunks = [rec[2] for rec in chunk_records]
        if allow_tier2:
            clean_chunks = [rec[3] for rec in chunk_records]
            with ThreadPoolExecutor(max_workers=2) as pool:
                fut_ollama = pool.submit(embed_ollama_batch, raw_chunks)
                fut_gemini = pool.submit(embed_gemini_batch, clean_chunks)
                ollama_results = fut_ollama.result()
                gemini_results = fut_gemini.result()
        else:
            ollama_results = embed_ollama_batch(raw_chunks)
            gemini_results = [([], "")] * len(chunk_records)

        for (doc_id, c_idx, ch, clean), (vector, src), (shared_vec, shared_src) in zip(
            chunk_records, ollama_results, gemini_results, strict=True
        ):
            # Tier 1: zero-egress private vault (nomic-embed-text only; stage on failure)
            embed_srcs.add(src)
            if src == "ollama" and len(vector) == 768:
                vault_id = str(uuid.UUID(hashlib.md5(f"{vault_col}:{doc_id}:{c_idx}:{ch}".encode()).hexdigest()))
                vault_pts.append({
                    "id": vault_id,
                    "vector": vector,
                    "payload": {
                        "tier": "client_isolated",
                        "tenant_id": payload_tenant_id,
                        "matter_id": payload_matter_id,
                        "matter_slug": slug,
                        "entity": entity,
                        "doc_id": doc_id,
                        "embedding_model": "nomic-embed-text",
                        "dimensions": 768,
                        "text": ch,
                    },
                })
            else:
                pending_vault.append({
                    "tenant_id": payload_tenant_id,
                    "matter_id": payload_matter_id,
                    "matter_slug": slug,
                    "entity": entity,
                    "doc_id": doc_id,
                    "chunk_index": c_idx,
                    "required_model": "nomic-embed-text",
                    "reason": src,
                    "text": ch,
                })

            # Tier 2 & Shared: ONLY when qdrant_firewall == "ALLOWED" and not it_whitelabel
            if allow_tier2:
                embed_srcs.add(shared_src)
                if shared_src == SHARED_REQUIRED_EMBED_MODEL and len(shared_vec) == 768:
                    kb_id = str(uuid.UUID(hashlib.md5(f"{kb_col}:{doc_id}:{c_idx}:{clean}".encode()).hexdigest()))
                    kb_payload = {
                        "tier": "internal_sanitized",
                        "tenant_id": payload_tenant_id,
                        "matter_id": payload_matter_id,
                        "entity": entity,
                        "doc_id": doc_id,
                        "embedding_model": SHARED_REQUIRED_EMBED_MODEL,
                        "dimensions": 768,
                        "text": clean,
                    }
                    kb_pts.append({"id": kb_id, "vector": shared_vec, "payload": kb_payload})
                    if allow_shared_mirror:
                        shared_pts.append({
                            "id": str(uuid.UUID(hashlib.md5(f"{shared_col}:{doc_id}:{c_idx}:{clean}".encode()).hexdigest())),
                            "vector": shared_vec,
                            "payload": {**kb_payload, "source_scope": "two_tier_kb"},
                        })
                else:
                    pending_shared.append({
                        "entity": entity,
                        "doc_id": doc_id,
                        "chunk_index": c_idx,
                        "mirror_shared": allow_shared_mirror,
                        "required_model": SHARED_REQUIRED_EMBED_MODEL,
                        "reason": shared_src,
                        "text": clean,
                    })
                    shared_guard_note = f"staged_requires_{SHARED_REQUIRED_EMBED_MODEL} ({shared_src})"

    stage_root = os.path.join(os.environ.get("FLIGHTDECK_DATA_DIR", "/app/data"), "qdrant_stage")
    stage_dir = os.path.join(stage_root, tenant_id, slug) if tenant_id else os.path.join(stage_root, slug)
    os.makedirs(stage_dir, exist_ok=True)
    with open(os.path.join(stage_dir, "two_tier_bundle.json"), "w", encoding="utf-8") as fh:
        json.dump(
            {
                "tenant_id": payload_tenant_id,
                "matter_id": payload_matter_id,
                "vault_collection": vault_col,
                "kb_collection": kb_col if allow_tier2 else None,
                "vault_count": len(vault_pts),
                "kb_count": len(kb_pts),
                "shared_count": len(shared_pts),
                "pending_vault_count": len(pending_vault),
                "pending_shared_count": len(pending_shared),
            },
            fh,
        )
    if pending_vault:
        with open(os.path.join(stage_dir, "vault_nomic_pending.json"), "w", encoding="utf-8") as fh:
            json.dump(pending_vault, fh, indent=2)
    if pending_shared:
        with open(os.path.join(stage_dir, "shared_gemini_pending.json"), "w", encoding="utf-8") as fh:
            json.dump(pending_shared, fh, indent=2)

    result: dict[str, Any] = {
        "mode": "local_staged",
        "vault_collection": vault_col,
        "kb_collection": kb_col if allow_tier2 else None,
        "shared_collection": shared_col if shared_pts else None,
        "vault_chunks": len(vault_pts),
        "kb_chunks": len(kb_pts),
        "shared_chunks": len(shared_pts),
        "pending_vault_chunks": len(pending_vault),
        "pending_shared_chunks": len(pending_shared),
        "embed_sources": sorted(embed_srcs),
    }
    if shared_guard_note:
        result["shared_vector_guard"] = shared_guard_note

    url = os.environ.get("QDRANT_URL", "").rstrip("/")
    key = os.environ.get("QDRANT_API_KEY", "").strip()
    if os.environ.get("QDRANT_ENABLE_PUSH") and not key:
        _require_qdrant_api_key(key)
    if not url or not key:
        result["note"] = "Staged locally. Set QDRANT_URL + QDRANT_API_KEY to push."
        return result

    try:
        candidate_targets: list[tuple[str, list[dict[str, Any]]]] = [(vault_col, vault_pts)]
        if allow_tier2:
            candidate_targets.append((kb_col, kb_pts))
        if allow_shared_mirror:
            candidate_targets.append((shared_col, shared_pts))
        upsert_targets = [(col, pts) for col, pts in candidate_targets if pts]
        if len(upsert_targets) > 1:
            with ThreadPoolExecutor(max_workers=len(upsert_targets)) as pool:
                futs = [pool.submit(_qdrant_put, url, key, col, pts) for col, pts in upsert_targets]
                for fut in futs:
                    fut.result()
        elif len(upsert_targets) == 1:
            col, pts = upsert_targets[0]
            _qdrant_put(url, key, col, pts)
        state_dict["two_tier_last_slug"] = slug
        result["mode"] = "qdrant_pushed"
        _purge = os.environ.get("QDRANT_PURGE_STAGED_ON_PUSH", "1").strip().lower() not in {"0", "false", "no"}
        _ttl = float(os.environ.get("QDRANT_STAGE_TTL_HOURS", "24"))
        if not pending_shared and not pending_vault:
            result["staged_purged"] = cleanup_qdrant_stage(
                stage_root=stage_root,
                slug=slug,
                ttl_hours=_ttl,
                purge_slug=_purge,
                tenant_id=tenant_id,
            )["removed"]
        else:
            result["staged_purged"] = []
    except Exception as e:
        result["error"] = str(e)[:200]
        print(f"[flightdeck-integrations] Qdrant stage cleanup failed: {type(e).__name__}: {result['error']}", file=sys.stderr, flush=True)
    return result


def query_tenant_qdrant(
    tenant_id: str,
    matter_id: str,
    query_vector: list[float] | None = None,
    *,
    query_text: str | None = None,
    limit: int = 5,
    extra_filter: dict[str, Any] | None = None,
    qdrant_url: str | None = None,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Fail-closed Qdrant search wrapper scoped strictly to tenant_<tenant_id>_768d + (tenant_id, matter_id)."""
    clean_tenant_id = _validate_tenant_id(tenant_id)
    clean_matter_id = _validate_matter_id(matter_id)
    checked_key = _require_qdrant_api_key(
        api_key if api_key is not None else os.environ.get("QDRANT_API_KEY", "")
    )
    base_url = str(qdrant_url if qdrant_url is not None else os.environ.get("QDRANT_URL", "")).strip().rstrip("/")
    if not base_url:
        raise ValueError("QDRANT_URL is blank; refusing Qdrant query")

    if query_vector is None:
        if query_text is None or not str(query_text).strip():
            raise ValueError("Either query_vector or non-empty query_text is required")
        vec, src = embed_768(str(query_text))
        if src != "ollama" or len(vec) != 768:
            raise RuntimeError(f"Local Ollama embedding unavailable for tenant query: {src}")
        vector = vec
    else:
        if not isinstance(query_vector, list) or len(query_vector) != 768:
            raise ValueError("query_vector must be a 768-dimensional list")
        vector = query_vector

    mandatory_must = [
        {"key": "tenant_id", "match": {"value": clean_tenant_id}},
        {"key": "matter_id", "match": {"value": clean_matter_id}},
    ]
    scoped_filter: dict[str, Any] = {}
    if isinstance(extra_filter, dict):
        for k, v in extra_filter.items():
            if k != "must":
                scoped_filter[k] = v
        caller_must = extra_filter.get("must")
        if isinstance(caller_must, list):
            scoped_filter["must"] = [*mandatory_must, *caller_must]
        else:
            scoped_filter["must"] = list(mandatory_must)
    else:
        scoped_filter["must"] = list(mandatory_must)

    collection = tenant_collection_name(clean_tenant_id)
    body = {
        "vector": vector,
        "limit": max(1, int(limit)),
        "with_payload": True,
        "filter": scoped_filter,
    }
    req = urllib.request.Request(
        f"{base_url}/collections/{collection}/points/search",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "api-key": checked_key},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=6) as resp:
        raw_res = json.loads(resp.read().decode("utf-8"))

    raw_points = raw_res.get("result") if isinstance(raw_res, dict) else []
    if not isinstance(raw_points, list):
        raw_points = []
    # Defense-in-depth: never return points whose payload does not match both tenant_id and matter_id
    filtered_points = [
        pt
        for pt in raw_points
        if isinstance(pt, dict)
        and isinstance(pt.get("payload"), dict)
        and str(pt["payload"].get("tenant_id") or "").strip().lower() == clean_tenant_id
        and str(pt["payload"].get("matter_id") or "").strip() == clean_matter_id
    ]
    return {
        "status": "OK",
        "collection": collection,
        "tenant_id": clean_tenant_id,
        "matter_id": clean_matter_id,
        "filter": scoped_filter,
        "points": filtered_points,
    }


def push_qdrant_768d(
    manifest: dict[str, Any],
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # Hard fail-closed Qdrant isolation firewall -- never touch Qdrant when blocked
    if (
        _is_shared_qdrant_blocked(manifest, state)
        or str((manifest or {}).get("qdrant_firewall") or "").strip().upper() != "ALLOWED"
    ):
        return {"status": "BLOCKED", "indexed": 0, "reason": "[CLIENT-ISOLATED] active"}

    qdrant_url = os.environ.get("QDRANT_URL", "").strip().rstrip("/")
    api_key = os.environ.get("QDRANT_API_KEY", "").strip()
    if not api_key:
        return {"status": "FAIL_BLANK_QDRANT_KEY", "indexed": 0, "error": "QDRANT_API_KEY is required"}
    if not qdrant_url:
        return {"status": "ALLOWED_STAGED", "indexed": 0, "note": "QDRANT_URL is unset"}

    # Enforce models/gemini-embedding-001 vector space (never write fake [0.01]*768 or hashed vectors)
    summary = f"Matter {manifest['matter_id']} ({manifest['classification']}) committed at {manifest['committed_at']}"
    vector, src = embed_gemini_768(summary)
    if src != SHARED_REQUIRED_EMBED_MODEL or len(vector) != 768:
        return {
            "status": "STAGED_VECTOR_SPACE_GUARD",
            "indexed": 0,
            "required_model": SHARED_REQUIRED_EMBED_MODEL,
            "embed_source": src,
        }

    point_id = int(hashlib.sha256(manifest["matter_id"].encode("utf-8")).hexdigest()[:12], 16)
    payload = {
        "points": [
            {
                "id": point_id,
                "vector": vector,
                "payload": {
                    "matter_id": manifest["matter_id"],
                    "drive_path": manifest["drive_path"],
                    "classification": manifest["classification"],
                    "committed_at": manifest["committed_at"],
                    "embedding_model": SHARED_REQUIRED_EMBED_MODEL,
                    "dimensions": 768,
                },
            }
        ]
    }
    headers = {"Content-Type": "application/json", "api-key": _require_qdrant_api_key(api_key)}
    req = urllib.request.Request(
        f"{qdrant_url}/collections/drive_knowledge_768d/points?wait=true",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="PUT",
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            return {"status": "INDEXED", "qdrant_status": res.get("status"), "point_id": point_id, "embedding_model": SHARED_REQUIRED_EMBED_MODEL}
    except Exception as e:
        print(
            f"[flightdeck-integrations] Qdrant shared push failed (drive_knowledge_768d): {colab_cad_client.sanitize_error_text(e, secrets=[api_key])}",
            file=sys.stderr,
            flush=True,
        )
        return {"status": "ALLOWED_LOCAL_FALLBACK", "error": str(e)}


def cleanup_qdrant_stage(stage_root="data/qdrant_stage", slug=None, ttl_hours=24.0, purge_slug=False, tenant_id=None):
    removed = []
    if not os.path.isdir(stage_root):
        return {"removed": removed, "stage_root": stage_root}
    scan_root = os.path.join(stage_root, tenant_id) if tenant_id else stage_root
    if not os.path.isdir(scan_root):
        return {"removed": removed, "stage_root": stage_root}
    if slug and purge_slug:
        target = os.path.join(scan_root, slug)
        if os.path.isdir(target):
            shutil.rmtree(target, ignore_errors=True)
            removed.append(target)
    cutoff = time.time() - max(0.0, float(ttl_hours)) * 3600.0
    for entry in os.listdir(scan_root):
        full_path = os.path.join(scan_root, entry)
        if full_path in removed or not os.path.isdir(full_path):
            continue
        try:
            if os.path.getmtime(full_path) < cutoff:
                shutil.rmtree(full_path, ignore_errors=True)
                removed.append(full_path)
        except OSError:
            continue
    return {"removed": removed, "stage_root": stage_root}
