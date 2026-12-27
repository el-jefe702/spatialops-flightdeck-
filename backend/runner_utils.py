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
from typing import Any

VERSION_RE = re.compile(r"\b(\d+\.\d+\.\d+)\b")
WARNING_LINE_RE = re.compile(r"^\s*warning:\s*(.+)$", flags=re.IGNORECASE)
TRUTHY_VALUES = {"1", "true", "yes", "on"}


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
