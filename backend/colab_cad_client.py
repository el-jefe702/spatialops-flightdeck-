#!/usr/bin/env python3
"""CAD generation client: Gemini primary -> optional Colab GPU override -> local Ollama fallback."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from email.message import Message
from typing import Any

try:
    from backend import db as flightdeck_db
    from backend import gemini_breaker
    from backend import ollama_helpers
except ImportError:
    import db as flightdeck_db  # type: ignore[no-redef]
    import gemini_breaker  # type: ignore[no-redef]
    import ollama_helpers  # type: ignore[no-redef]

CAD_SYSTEM_PROMPT = (
    "You are a precision CAD engineer specializing in parametric OpenSCAD (.scad) "
    "and FreeCAD Python macros. Output valid, manifold code with named top-level "
    "parameters (dim_*, tol_fit), Z-up origin, explicit clearances, and zero placeholder comments."
)

DEFAULT_COLAB_ALLOWED_HOSTS = ("*.trycloudflare.com",)
DEFAULT_N8N_ALLOWED_HOSTS = ("n8n.spatialops.llc",)
_BLOCKED_INTERNAL_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata",
    "metadata.google.internal",
    "instance-data",
    "host.docker.internal",
}
_BLOCKED_INTERNAL_SUFFIXES = (".localhost", ".local", ".internal")
_SECRET_ENV_VARS = (
    "FLIGHTDECK_COLAB_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "FLIGHTDECK_N8N_WEBHOOK_TOKEN",
    "FLIGHTDECK_API_TOKEN",
    "QDRANT_API_KEY",
)

_CAD_UPSTREAM_MAX_TIMEOUT = 15.0
_COLAB_CAD_DEFAULT_TIMEOUT = 15.0
_GEMINI_CAD_DEFAULT_TIMEOUT = 15.0
_CAD_UPSTREAM_DEFAULT_COOLDOWN = 15.0

class _CadCooldownDict(dict[str, float]):
    """Keep Colab CAD cooldown local while proxying 'gemini' to shared gemini_breaker state."""

    def __getitem__(self, key: str) -> float:
        if key == "gemini":
            return float(gemini_breaker._BREAKER_STATE.get("trip_until", 0.0))
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        if key == "gemini":
            return float(gemini_breaker._BREAKER_STATE.get("trip_until", 0.0))
        return super().get(key, default)

    def __setitem__(self, key: str, value: float) -> None:
        if key == "gemini":
            val = float(value)
            gemini_breaker._BREAKER_STATE["trip_until"] = val
            if val <= 0.0:
                gemini_breaker._BREAKER_STATE["state"] = "closed"
                gemini_breaker._BREAKER_STATE["probe_in_flight"] = False
            else:
                gemini_breaker._BREAKER_STATE["state"] = "open"
                gemini_breaker._BREAKER_STATE["probe_in_flight"] = False
            return
        super().__setitem__(key, float(value))


_OTHER_CAD_MOD = (
    sys.modules.get("backend.colab_cad_client")
    if __name__ == "colab_cad_client"
    else sys.modules.get("colab_cad_client")
)
_CAD_BREAKER_LOCK: threading.Lock = getattr(_OTHER_CAD_MOD, "_CAD_BREAKER_LOCK", None) or threading.Lock()
_EXISTING_CAD_COOLDOWN = getattr(_OTHER_CAD_MOD, "_CAD_COOLDOWN_UNTIL", None)
_CAD_COOLDOWN_UNTIL: dict[str, float] = (
    _EXISTING_CAD_COOLDOWN
    if isinstance(_EXISTING_CAD_COOLDOWN, _CadCooldownDict)
    else _CadCooldownDict({"colab": float((_EXISTING_CAD_COOLDOWN or {}).get("colab", 0.0))})
)
_CAD_COOLDOWN_UNTIL.setdefault("colab", 0.0)


def reset_cad_circuit_breakers() -> None:
    """Reset Colab CAD cooldown and the shared Gemini circuit breaker (used by unit tests)."""
    with _CAD_BREAKER_LOCK:
        _CAD_COOLDOWN_UNTIL["colab"] = 0.0
    gemini_breaker.reset_gemini_circuit_breaker()


def _clamp_cad_timeout(env_name: str, default: float, max_timeout: float = _CAD_UPSTREAM_MAX_TIMEOUT) -> float:
    parsed = ollama_helpers.parse_positive_float_env(env_name, default)
    return max(0.5, min(parsed, max_timeout))


def _is_cad_backend_cooling_down(backend: str) -> bool:
    if backend == "gemini":
        return gemini_breaker.is_gemini_circuit_open()
    now = time.monotonic()
    with _CAD_BREAKER_LOCK:
        return now < float(_CAD_COOLDOWN_UNTIL.get(backend, 0.0))


def _trip_cad_backend_cooldown(backend: str, env_name: str) -> float:
    if backend == "gemini":
        return gemini_breaker.trip_gemini_circuit_breaker(
            source="colab_cad_client gemini",
            primary_env=env_name,
        )
    cooldown = ollama_helpers.parse_positive_float_env(env_name, _CAD_UPSTREAM_DEFAULT_COOLDOWN)
    with _CAD_BREAKER_LOCK:
        _CAD_COOLDOWN_UNTIL[backend] = time.monotonic() + cooldown
    return cooldown


def _clear_cad_backend_cooldown(backend: str) -> None:
    if backend == "gemini":
        gemini_breaker.record_gemini_breaker_success(is_probe=True)
        return
    with _CAD_BREAKER_LOCK:
        _CAD_COOLDOWN_UNTIL[backend] = 0.0


def sanitize_error_text(text: Any, secrets: Iterable[str] | None = None) -> str:
    """Redact bearer tokens, API keys, webhook secrets, URL credentials, and raw auth headers from error strings."""
    out = str(text or "")
    candidates: list[str] = []
    if secrets:
        candidates.extend(str(s).strip() for s in secrets if s and str(s).strip())
    for env_name in _SECRET_ENV_VARS:
        val = os.getenv(env_name, "").strip()
        if val:
            candidates.append(val)
    for secret in sorted(set(candidates), key=len, reverse=True):
        if len(secret) >= 4:
            out = out.replace(secret, "[REDACTED]")

    out = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]+", r"\1[REDACTED]", out)
    out = re.sub(
        r"(?i)(authorization|x-goog-api-key|x-flightdeck-webhook-token|x-flightdeck-token|api[_-]?key|access[_-]?token|webhook[_-]?token|token|secret)(\s*[:=]\s*['\"]?)[^\s,'\";&}\]]+",
        r"\1\2[REDACTED]",
        out,
    )
    out = re.sub(r"(?i)([?&](?:key|api_key|token|access_token|secret)=)[^&\s]+", r"\1[REDACTED]", out)
    out = re.sub(r"AIza[0-9A-Za-z_-]{20,}", "[REDACTED]", out)
    out = re.sub(r"(https?://)[^:@/\s]+:[^@/\s]+@", r"\1[REDACTED]@", out)
    return out


def _is_blocked_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return _is_blocked_ip(ip_obj.ipv4_mapped)
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    )


def _parse_ip_literal(hostname: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(hostname)
    except ValueError:
        pass
    # Catch non-standard IPv4 notations (decimal, octal, hex) such as 2130706433 or 0x7f000001
    try:
        packed = socket.inet_aton(hostname)
        return ipaddress.IPv4Address(packed)
    except OSError:
        return None


def _host_matches_allowlist(hostname: str, patterns: Iterable[str]) -> bool:
    host = hostname.lower().rstrip(".")
    if not host or not re.fullmatch(r"[a-z0-9.\-:]+", host):
        return False
    for raw_pat in patterns:
        pat = str(raw_pat or "").strip().lower().rstrip(".")
        if not pat:
            continue
        if pat.startswith("*."):
            suffix = pat[1:]  # ".trycloudflare.com"
            if host.endswith(suffix) and len(host) > len(suffix):
                label = host[: -len(suffix)]
                if re.fullmatch(r"[a-z0-9-]+", label):
                    return True
        elif host == pat:
            return True
    return False


def validate_outbound_url(
    url: str,
    *,
    allowed_hosts: Iterable[str] | None = None,
    require_allowlist: bool = True,
    allow_local_http: bool = False,
    allow_path: bool = False,
    allow_non_default_port: bool = True,
) -> str:
    """Validate an outbound URL against SSRF, scheme, allowlist, and private/metadata IP rules."""
    cleaned = str(url or "").strip().rstrip("/")
    if not cleaned:
        raise ValueError("URL is empty")
    if any(ch in cleaned for ch in ("\r", "\n", "\x00", " ", "\t")):
        raise ValueError("URL contains invalid whitespace or control characters")

    parsed = urllib.parse.urlsplit(cleaned)
    scheme = (parsed.scheme or "").lower()
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL must not contain embedded credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("URL must not contain query parameters or fragments")
    if not allow_path and parsed.path:
        raise ValueError("URL must not contain a trailing path")

    # Validate explicit port syntax if present (raises ValueError on malformed port)
    explicit_port = parsed.port

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise ValueError("URL missing hostname")

    is_explicit_local = allow_local_http and hostname in ("localhost", "127.0.0.1")
    if scheme == "https":
        pass
    elif scheme == "http" and is_explicit_local:
        pass
    else:
        raise ValueError(f"Disallowed URL scheme '{scheme or '(none)'}'; https is required")

    default_port = 443 if scheme == "https" else 80
    if not allow_non_default_port and not is_explicit_local:
        if explicit_port is not None and explicit_port != default_port:
            raise ValueError(f"Disallowed non-default port {explicit_port} for {scheme} URL")

    patterns = [p.strip().lower() for p in (allowed_hosts or ()) if str(p or "").strip()]
    host_netloc = f"[{hostname}]" if ":" in hostname else hostname
    include_port = explicit_port is not None and (allow_non_default_port or is_explicit_local or explicit_port != default_port)
    netloc = f"{host_netloc}:{explicit_port}" if include_port else host_netloc
    normalized = urllib.parse.urlunsplit((scheme, netloc, parsed.path if allow_path else "", "", ""))

    ip_literal = _parse_ip_literal(hostname)
    if ip_literal is not None:
        if not is_explicit_local and _is_blocked_ip(ip_literal):
            raise ValueError("URL targets a blocked private, loopback, link-local, or metadata IP address")
        if require_allowlist and not is_explicit_local and not _host_matches_allowlist(hostname, patterns):
            raise ValueError("URL IP address is not in the configured allowlist")
        return normalized

    if not is_explicit_local:
        if hostname in _BLOCKED_INTERNAL_HOSTNAMES or hostname.endswith(_BLOCKED_INTERNAL_SUFFIXES):
            if not (patterns and _host_matches_allowlist(hostname, patterns)):
                raise ValueError(f"URL hostname '{hostname}' is a blocked internal address")

    if require_allowlist and not is_explicit_local:
        if not _host_matches_allowlist(hostname, patterns):
            raise ValueError(f"URL hostname '{hostname}' is not in the allowed hosts list")

    if not is_explicit_local:
        port = explicit_port or (443 if scheme == "https" else 80)
        try:
            addrinfo = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except socket.gaierror:
            addrinfo = []
        for entry in addrinfo:
            sockaddr = entry[4]
            if not sockaddr:
                continue
            resolved_ip_str = str(sockaddr[0]).split("%", 1)[0]
            try:
                resolved_ip = ipaddress.ip_address(resolved_ip_str)
            except ValueError:
                continue
            if _is_blocked_ip(resolved_ip):
                raise ValueError(f"URL hostname '{hostname}' resolves to a blocked internal/private IP address")

    return normalized


def _colab_allowed_hosts() -> list[str]:
    extra = [h.strip() for h in os.getenv("FLIGHTDECK_COLAB_ALLOWED_HOSTS", "").split(",") if h.strip()]
    return list(DEFAULT_COLAB_ALLOWED_HOSTS) + extra


def _n8n_allowed_hosts() -> list[str]:
    configured = [h.strip() for h in os.getenv("FLIGHTDECK_N8N_ALLOWED_HOSTS", "").split(",") if h.strip()]
    if configured:
        return configured
    env_hosts: list[str] = []
    for env_name in ("FLIGHTDECK_N8N_GET_URL", "FLIGHTDECK_N8N_WEBHOOK_URL", "N8N_URL"):
        raw = os.getenv(env_name, "").strip()
        if not raw:
            continue
        parsed = urllib.parse.urlsplit(raw)
        host = (parsed.hostname or "").strip().lower().rstrip(".")
        if host and host not in env_hosts:
            env_hosts.append(host)
    if env_hosts:
        return env_hosts
    return list(DEFAULT_N8N_ALLOWED_HOSTS)


def validate_colab_url(url: str) -> str:
    """Validate a Colab tunnel URL (https + *.trycloudflare.com or FLIGHTDECK_COLAB_ALLOWED_HOSTS)."""
    allow_local = os.getenv("FLIGHTDECK_ALLOW_LOCAL_COLAB_HTTP", "").strip().lower() in {"1", "true", "yes"}
    return validate_outbound_url(
        url,
        allowed_hosts=_colab_allowed_hosts(),
        require_allowlist=True,
        allow_local_http=allow_local,
        allow_path=False,
        allow_non_default_port=False,
    )


def validate_n8n_url(url: str) -> str:
    """Validate an n8n sync endpoint URL (https, non-private/non-metadata, strictly allowlisted n8n host)."""
    allow_local = os.getenv("FLIGHTDECK_ALLOW_LOCAL_N8N_HTTP", "").strip().lower() in {"1", "true", "yes"}
    return validate_outbound_url(
        url,
        allowed_hosts=_n8n_allowed_hosts(),
        require_allowlist=True,
        allow_local_http=allow_local,
        allow_path=True,
    )


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject HTTP 3xx redirects so Authorization headers cannot be forwarded to unvalidated hosts."""

    def http_error_302(self, req: Any, fp: Any, code: int, msg: str, headers: Any) -> Any:  # type: ignore[override]
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"HTTP redirect ({code}) blocked",
            headers,
            fp,
        )

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


_DEFAULT_URLOPEN = urllib.request.urlopen
_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def open_no_redirects(req: urllib.request.Request, timeout: float = 30.0) -> Any:
    """Open an HTTP request without following 3xx redirects."""
    if urllib.request.urlopen is not _DEFAULT_URLOPEN:
        resp = urllib.request.urlopen(req, timeout=timeout)
        status = getattr(resp, "status", None)
        if isinstance(status, int) and 300 <= status < 400:
            if hasattr(resp, "close"):
                resp.close()
            raw_headers = getattr(resp, "headers", None)
            err_headers = raw_headers if isinstance(raw_headers, Message) else Message()
            raise urllib.error.HTTPError(
                req.full_url,
                status,
                f"HTTP redirect ({status}) blocked",
                err_headers,
                None,
            )
        return resp
    return _NO_REDIRECT_OPENER.open(req, timeout=timeout)


def _post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    with open_no_redirects(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


_ORIG_POST_JSON = _post_json


def _coerce_caller_isolated(isolated: Any) -> bool:
    """Interpret caller-supplied isolated flag, failing closed on unrecognized values."""
    if isolated is None:
        return False
    if isinstance(isolated, bool):
        return isolated
    if isinstance(isolated, (int, float)):
        return bool(isolated)
    if isinstance(isolated, str):
        cleaned = isolated.strip().lower()
        if cleaned in ("false", "0", "no", ""):
            return False
        return True
    return True


def resolve_cad_isolation(
    matter_id: str | None = None,
    isolated: bool | None = None,
) -> tuple[bool, str, str | None]:
    """Resolve effective CAD isolation (fail-closed).

    Returns (effective_isolated, isolation_mode, normalized_matter_id).
    Cloud routing (Colab/Gemini) is permitted ONLY when matter_id matches an exact
    existing row in backend/db.py with isolated=False AND caller did not pass isolated=True.
    """
    mid = str(matter_id or "").strip() or None
    caller_isolated = _coerce_caller_isolated(isolated)
    if caller_isolated or not mid:
        return True, "CLIENT-ISOLATED", mid

    try:
        matter = flightdeck_db.get_matter(mid)
    except Exception as exc:
        safe_msg = sanitize_error_text(exc)
        print(f"[FlightDeck-CAD] Matter lookup failed ({safe_msg}); failing closed to CLIENT-ISOLATED.", flush=True)
        return True, "CLIENT-ISOLATED", mid

    if not isinstance(matter, dict) or matter.get("matter_id") != mid:
        return True, "CLIENT-ISOLATED", mid

    if bool(matter.get("isolated", True)):
        return True, "CLIENT-ISOLATED", mid

    return False, "INTERNAL", mid


def generate_cad(
    prompt: str,
    model_alias: str = "cad-14b",
    system_prompt: str = CAD_SYSTEM_PROMPT,
    max_tokens: int = 2048,
    temperature: float = 0.25,
    matter_id: str | None = None,
    isolated: bool | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    effective_isolated, isolation_mode, resolved_matter_id = resolve_cad_isolation(
        matter_id=matter_id,
        isolated=isolated,
    )
    total_budget = (
        ollama_helpers.clamp_timeout_value(
            timeout,
            _CAD_UPSTREAM_MAX_TIMEOUT,
            min_value=0.5,
            max_value=_CAD_UPSTREAM_MAX_TIMEOUT,
        )
        if timeout is not None
        else ollama_helpers.parse_timeout_env(
            "CAD_TOTAL_TIMEOUT",
            _CAD_UPSTREAM_MAX_TIMEOUT,
            min_value=0.5,
            max_value=_CAD_UPSTREAM_MAX_TIMEOUT,
        )
    )
    deadline = time.monotonic() + total_budget
    min_stage_budget = 0.5

    colab_url = os.getenv("FLIGHTDECK_COLAB_URL", "").strip().rstrip("/")
    colab_key = os.getenv("FLIGHTDECK_COLAB_KEY", "").strip()
    gemini_key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    gemini_model = os.getenv("GEMINI_CAD_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    fallback_model = os.getenv("OLLAMA_FALLBACK_MODEL", os.getenv("OLLAMA_MODEL", "qwen2.5:3b-instruct")).strip()
    default_ollama_timeout = ollama_helpers.parse_positive_float_env("OLLAMA_MAX_TIMEOUT", 8.0)
    ollama_timeout = ollama_helpers.parse_positive_float_env("OLLAMA_CAD_TIMEOUT", default_ollama_timeout)

    messages: list[dict[str, str]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": prompt},
    ]

    if not effective_isolated:
        # 1. Optional Colab Multi-Model GPU Worker (only when verified INTERNAL & URL validated)
        if colab_url and not _is_cad_backend_cooling_down("colab"):
            remaining = deadline - time.monotonic()
            if remaining >= min_stage_budget:
                validated_colab_url: str | None = None
                try:
                    validated_colab_url = validate_colab_url(colab_url)
                    colab_timeout = min(
                        _clamp_cad_timeout("COLAB_CAD_TIMEOUT", _COLAB_CAD_DEFAULT_TIMEOUT),
                        remaining,
                    )
                    headers = {"Authorization": f"Bearer {colab_key}"} if colab_key else {}
                    resp = _post_json(
                        f"{validated_colab_url}/v1/chat/completions",
                        payload={
                            "model": model_alias,
                            "messages": messages,
                            "max_tokens": max_tokens,
                            "temperature": temperature,
                            "repeat_penalty": 1.1,
                            "min_p": 0.05,
                        },
                        headers=headers,
                        timeout=colab_timeout,
                    )
                    _clear_cad_backend_cooldown("colab")
                    return {
                        "backend": "colab",
                        "model": str(resp.get("model") or model_alias),
                        "content": str(resp["choices"][0]["message"]["content"]),
                        "isolated": False,
                        "isolation_mode": isolation_mode,
                        "matter_id": resolved_matter_id,
                    }
                except Exception as exc:
                    safe_msg = sanitize_error_text(exc, secrets=[colab_key])
                    if validated_colab_url is not None:
                        cooldown = _trip_cad_backend_cooldown("colab", "COLAB_CAD_CIRCUIT_COOLDOWN")
                        print(
                            f"[FlightDeck-CAD] Colab unreachable ({safe_msg}); cooldown {cooldown:.0f}s, trying Gemini/Ollama.",
                            flush=True,
                        )
                    else:
                        print(f"[FlightDeck-CAD] Colab unreachable ({safe_msg}); trying Gemini/Ollama.", flush=True)

        # 2. Primary cloud path: Gemini API (only when verified INTERNAL)
        if gemini_key:
            remaining = deadline - time.monotonic()
            if remaining >= min_stage_budget:
                allowed, is_probe = gemini_breaker.acquire_gemini_breaker_slot()
                if allowed:
                    succeeded = False
                    tripped = False
                    try:
                        gemini_timeout = min(
                            _clamp_cad_timeout("GEMINI_CAD_TIMEOUT", _GEMINI_CAD_DEFAULT_TIMEOUT),
                            remaining,
                        )
                        url = f"https://generativelanguage.googleapis.com/v1beta/models/{gemini_model}:generateContent"
                        resp = _post_json(
                            url,
                            payload={
                                "systemInstruction": {"parts": [{"text": system_prompt}]},
                                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                                "generationConfig": {
                                    "temperature": temperature,
                                    "maxOutputTokens": max_tokens,
                                },
                            },
                            headers={"x-goog-api-key": gemini_key},
                            timeout=gemini_timeout,
                        )
                        text = resp["candidates"][0]["content"]["parts"][0]["text"]
                        gemini_breaker.record_gemini_breaker_success(is_probe)
                        succeeded = True
                        return {
                            "backend": "gemini",
                            "model": gemini_model,
                            "content": str(text),
                            "isolated": False,
                            "isolation_mode": isolation_mode,
                            "matter_id": resolved_matter_id,
                        }
                    except Exception as exc:
                        safe_msg = sanitize_error_text(exc, secrets=[gemini_key])
                        if gemini_breaker.is_transient_gemini_error(exc):
                            cooldown = gemini_breaker.trip_gemini_circuit_breaker(
                                exc,
                                source="colab_cad_client gemini",
                                primary_env="GEMINI_CAD_CIRCUIT_COOLDOWN",
                            )
                            tripped = True
                            print(
                                f"[FlightDeck-CAD] Gemini unavailable ({safe_msg}); cooldown {cooldown:.0f}s, falling back to local Ollama.",
                                flush=True,
                            )
                        else:
                            print(
                                f"[FlightDeck-CAD] Gemini request rejected ({safe_msg}); falling back to local Ollama.",
                                flush=True,
                            )
                    finally:
                        if is_probe and not succeeded and not tripped:
                            gemini_breaker.release_gemini_probe_slot(
                                reopen=True,
                                primary_env="GEMINI_CAD_CIRCUIT_COOLDOWN",
                                reason="colab_cad_client gemini probe did not complete",
                            )

    # 3. Local Ollama (mandatory for CLIENT-ISOLATED/unknown matters; fallback for INTERNAL)
    # Routed through shared ollama_helpers.ollama_chat (model resolution + timeout clamp + 15s circuit breaker)
    remaining = deadline - time.monotonic()
    if remaining < min_stage_budget:
        raise RuntimeError(
            "CAD generation deadline exceeded (remaining budget below 0.5s); skipping local Ollama fallback."
        )
    effective_ollama_timeout = min(ollama_timeout, remaining)
    res = ollama_helpers.ollama_chat(
        messages,
        model=fallback_model,
        temperature=temperature,
        num_predict=max_tokens,
        timeout=effective_ollama_timeout,
        source="colab_cad_client ollama",
        post_json=_post_json,
        resolve_model=(_post_json is _ORIG_POST_JSON),
    )
    if not res.get("ok"):
        if res.get("error") == "ollama_circuit_open":
            raise RuntimeError("Ollama circuit breaker open (cooldown active); skipping local fallback request.")
        raise RuntimeError(
            f"Ollama fallback failed: {sanitize_error_text(res.get('error') or 'unknown error', secrets=[colab_key, gemini_key])}"
        ) from None
    return {
        "backend": "ollama-fallback",
        "model": str(res.get("model") or fallback_model),
        "content": str(res.get("content") or ""),
        "isolated": effective_isolated,
        "isolation_mode": isolation_mode,
        "matter_id": resolved_matter_id,
    }


if __name__ == "__main__":
    out = generate_cad(
        "Create a parametric OpenSCAD NEMA 17 L-bracket with 4mm walls and M3 mounting slots.",
        model_alias="cad-14b",
    )
    print(f"[{out['backend']} | {out['model']}]\n{out['content']}")
