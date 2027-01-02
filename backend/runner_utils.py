#!/usr/bin/env python3
"""
Shared stdlib-only utilities for SpatialOps Flight Deck build runners and document modules.
Centralizes version/warning regexes, strict-warning flag parsing, UTC timestamps,
streaming SHA-256 file hashing, and structured JSON build log persistence.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import threading
from collections.abc import Callable
from typing import Any

VERSION_RE = re.compile(r"\b(\d+\.\d+\.\d+)\b")
WARNING_LINE_RE = re.compile(r"^\s*warning:\s*(.+)$", flags=re.IGNORECASE)
TRUTHY_VALUES = {"1", "true", "yes", "on"}

_BINARY_VERSION_CACHE_MAX_SIZE = 128
_BINARY_VERSION_CACHE_LOCK = threading.Lock()
_BINARY_VERSION_CACHE: dict[tuple[Any, ...], str] = {}


def resolve_binary_stat_key(binary: str) -> tuple[str, int, int] | None:
    """Resolve `binary` to `(realpath, st_size, st_mtime_ns)` or None if not stat-able."""
    raw = str(binary or "").strip()
    if not raw:
        return None
    has_sep = os.path.sep in raw or (os.path.altsep is not None and os.path.altsep in raw)
    candidate: str | None
    if has_sep and os.path.isfile(raw):
        candidate = raw
    else:
        candidate = shutil.which(raw)
    if not candidate:
        return None
    try:
        resolved = os.path.realpath(candidate)
        st = os.stat(resolved)
    except OSError:
        return None
    return (resolved, int(st.st_size), int(st.st_mtime_ns))


def clear_binary_version_cache() -> None:
    """Clear all cached binary version probe results (useful in tests)."""
    with _BINARY_VERSION_CACHE_LOCK:
        _BINARY_VERSION_CACHE.clear()


def get_cached_binary_version(
    binary: str,
    probe_fn: Callable[[], str],
    *,
    scope: str = "",
    expected_version: str | None = None,
    probe_identity: Any | None = None,
) -> str:
    """Return a cached version string keyed by binary path/size/mtime_ns, never caching errors."""
    stat_key = resolve_binary_stat_key(binary)
    if stat_key is None:
        return probe_fn()

    try:
        hash(probe_identity)
        identity_token: Any = probe_identity
    except TypeError:
        identity_token = id(probe_identity)

    cache_key: tuple[Any, ...] = (
        str(scope or ""),
        stat_key[0],
        stat_key[1],
        stat_key[2],
        str(expected_version or ""),
        identity_token,
    )
    with _BINARY_VERSION_CACHE_LOCK:
        cached = _BINARY_VERSION_CACHE.get(cache_key)
    if cached is not None:
        return cached

    # Execute probe outside the lock so unrelated callers never block; exceptions are never cached.
    version_out = probe_fn()
    if version_out:
        with _BINARY_VERSION_CACHE_LOCK:
            if len(_BINARY_VERSION_CACHE) >= _BINARY_VERSION_CACHE_MAX_SIZE:
                oldest_key = next(iter(_BINARY_VERSION_CACHE))
                _BINARY_VERSION_CACHE.pop(oldest_key, None)
            _BINARY_VERSION_CACHE[cache_key] = version_out
    return version_out


def utc_now() -> str:
    """Return current UTC timestamp formatted as ISO-8601 (YYYY-MM-DDTHH:MM:SSZ)."""
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_strict_warnings_enabled(
    env_var: str,
    strict_warnings: bool | None = None,
) -> bool:
    """Resolve strict warning-as-error mode from explicit flag or environment variable."""
    if strict_warnings is not None:
        return bool(strict_warnings)
    raw = os.environ.get(env_var, "").strip().lower()
    return raw in TRUTHY_VALUES


def parse_compiler_warnings(stderr: str) -> list[str]:
    """Extract structured compiler warning lines from stderr output."""
    warnings: list[str] = []
    for raw_line in str(stderr or "").splitlines():
        match = WARNING_LINE_RE.match(raw_line)
        if match:
            warnings.append(raw_line.strip())
    return warnings


def sha256_file(path: str) -> str:
    """Compute the lowercase hex SHA-256 digest of a file."""
    hasher = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def write_build_log(log_path: str, payload: dict[str, Any]) -> str:
    """Persist a readable JSON build log to disk."""
    parent = os.path.dirname(os.path.abspath(log_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(log_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")
    return log_path
