#!/usr/bin/env python3
"""
Shared Typst 0.15.1 compile runner for SpatialOps Flight Deck.
Centralizes version verification, captured subprocess execution, warning parsing,
PDF SHA-256 digest computation, and structured JSON build log persistence.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from typing import Any

try:
    import branding
    import runner_utils
except ImportError:  # pragma: no cover - package-style import fallback
    from backend import branding  # type: ignore[no-redef]
    from backend import runner_utils  # type: ignore[no-redef]

REQUIRED_TYPST_VERSION = "0.15.1"
DEFAULT_SIDECAR_TENANT_ID = "internal"
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


class TypstError(RuntimeError):
    """Base error raised by the shared Typst compile runner."""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int = 1,
        stderr: str = "",
        stdout: str = "",
        typst_version: str = "",
        warnings: list[str] | None = None,
        build_log_path: str | None = None,
    ) -> None:
        super().__init__(message)
        self.exit_code = int(exit_code)
        self.stderr = str(stderr or "")
        self.stdout = str(stdout or "")
        self.typst_version = str(typst_version or "")
        self.warnings: list[str] = list(warnings or [])
        self.warning_count = len(self.warnings)
        self.build_log_path = build_log_path

    def to_error_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": "ERROR",
            "exit_code": self.exit_code,
            "error": str(self),
            "stderr": self.stderr,
            "typst_version": self.typst_version,
            "warnings": self.warnings,
            "warning_count": self.warning_count,
        }
        if self.build_log_path:
            payload["build_log"] = os.path.basename(self.build_log_path)
        return payload


class TypstVersionError(TypstError):
    """Raised when Typst is unavailable or does not match the pinned 0.15.1 version."""


class TypstCompileError(TypstError):
    """Raised when `typst compile` fails or violates strict warning enforcement."""


@dataclass
class TypstCompileResult:
    """Structured result returned by `compile_typst` on success."""

    typst_version: str
    entity: str
    exit_code: int
    pdf_path: str
    pdf_bytes: int
    pdf_sha256: str
    warnings: list[str] = field(default_factory=list)
    warning_count: int = 0
    stderr: str = ""
    stdout: str = ""
    build_log_path: str | None = None
    timestamp: str = ""
    strict_warnings: bool = False
    meta_path: str | None = None
    meta: dict[str, Any] | None = None


def is_strict_warnings_enabled(strict_warnings: bool | None = None) -> bool:
    """Resolve strict warning-as-error mode from explicit flag or TYPST_STRICT_WARNINGS."""
    return runner_utils.is_strict_warnings_enabled("TYPST_STRICT_WARNINGS", strict_warnings)


parse_typst_warnings = runner_utils.parse_compiler_warnings
sha256_file = runner_utils.sha256_file
write_build_log = runner_utils.write_build_log


def sidecar_meta_path(pdf_path: str) -> str:
    """Map a compiled PDF path (<stem>.pdf) to its canonical <stem>.meta.json sidecar path."""
    if pdf_path.lower().endswith(".pdf"):
        return pdf_path[:-4] + ".meta.json"
    return pdf_path + ".meta.json"


def extract_typst_version(raw_version: str) -> str:
    """Extract the semantic version (e.g. '0.15.1') from a Typst version string."""
    match = runner_utils.VERSION_RE.search(str(raw_version or ""))
    return match.group(1) if match else ""


def is_pinned_typst_version(
    raw_version: Any,
    expected_version: str = REQUIRED_TYPST_VERSION,
) -> bool:
    """Return True when raw_version is a non-empty string matching the pinned Typst version."""
    if not isinstance(raw_version, str) or not raw_version.strip():
        return False
    return extract_typst_version(raw_version) == expected_version


def _normalize_brand_key(raw_brand: str) -> str:
    cleaned = raw_brand.strip()
    try:
        return branding.resolve_entity_key(cleaned)
    except ValueError:
        return cleaned.lower()


def build_sidecar_metadata(
    pdf_path: str,
    *,
    pdf_bytes: int,
    pdf_sha256: str,
    typst_version: str,
    brand: str,
    white_label: bool = False,
    tenant_id: str | None = None,
    matter_id: str | None = None,
    compiled_at: str | None = None,
    build_timestamp: str | None = None,
    creation_timestamp: int | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the canonical `.meta.json` sidecar payload shared by all PDF compilers."""
    pdf_name = os.path.basename(pdf_path)
    resolved_tenant = (tenant_id or "").strip() or DEFAULT_SIDECAR_TENANT_ID
    resolved_matter = (matter_id or "").strip()
    compiled_at_val = (compiled_at or "").strip() or runner_utils.utc_now()
    build_ts_val = (build_timestamp or "").strip() or compiled_at_val
    creation_ts_val = 0 if creation_timestamp is None else int(creation_timestamp)
    typst_ver_val = str(typst_version or "").strip() or REQUIRED_TYPST_VERSION

    payload: dict[str, Any] = {
        "tenant_id": resolved_tenant,
    }
    if resolved_matter:
        payload["matter_id"] = resolved_matter

    payload.update(
        {
            "pdf": pdf_name,
            "pdf_file": pdf_name,
            "pdf_bytes": int(pdf_bytes),
            "pdf_sha256": str(pdf_sha256).strip().lower(),
            "compiled_at": compiled_at_val,
            "build_timestamp": build_ts_val,
            "creation_timestamp": creation_ts_val,
            "brand": str(brand).strip(),
            "white_label": bool(white_label),
            "typst_version": typst_ver_val,
        }
    )

    if extra:
        for key, value in extra.items():
            if key not in payload:
                payload[key] = value
    return payload


def write_sidecar_metadata(meta_path: str, payload: dict[str, Any]) -> str:
    """Persist a canonical `.meta.json` sidecar payload to disk."""
    out_abs = os.path.abspath(meta_path)
    parent = os.path.dirname(out_abs)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(out_abs, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    return out_abs


def validate_pdf_sidecar(
    raw_meta: bytes | str | dict[str, Any],
    *,
    sidecar_name: str,
    pdf_name: str,
    pdf_data: bytes,
    matter_id: str,
    tenant_id: str,
    expected_brand: str | None = None,
    expected_typst_version: str = REQUIRED_TYPST_VERSION,
    actual_sha256: str | None = None,
) -> tuple[bool, dict[str, Any], str | None]:
    """Strictly validate a matter PDF sidecar against its PDF bytes and canonical contract.

    Returns ``(ok, info, error_detail)``. Used by both ``doc_helpers.verify_matter_pdf_sidecars``
    (stage guards) and ``quality_gates.verify_pdf_sidecars`` (Stage 05 bundle export) so both
    enforce identical rules.
    """
    meta: Any
    if isinstance(raw_meta, bytes):
        try:
            meta = json.loads(raw_meta.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return False, {}, f"Corrupt sidecar {sidecar_name}: {exc}"
    elif isinstance(raw_meta, str):
        try:
            meta = json.loads(raw_meta)
        except json.JSONDecodeError as exc:
            return False, {}, f"Corrupt sidecar {sidecar_name}: {exc}"
    else:
        meta = raw_meta

    if not isinstance(meta, dict):
        return False, {}, f"Sidecar {sidecar_name} must be a JSON object"

    # 1. Verify pdf_sha256 against PDF bytes
    exp_sha_raw = meta.get("pdf_sha256")
    if not isinstance(exp_sha_raw, str) or not exp_sha_raw.strip():
        return False, {}, f"Sidecar {sidecar_name} missing required pdf_sha256"
    exp_sha = exp_sha_raw.strip().lower()
    if not _SHA256_HEX_RE.fullmatch(exp_sha):
        return False, {}, f"Sidecar {sidecar_name} has invalid pdf_sha256 format"
    computed_sha = (actual_sha256 or hashlib.sha256(pdf_data).hexdigest()).strip().lower()
    if computed_sha != exp_sha:
        return (
            False,
            {},
            f"SHA-256 mismatch for {pdf_name}: expected {exp_sha}, got {computed_sha}",
        )

    # 2. Verify pdf_bytes against PDF byte length
    exp_bytes = meta.get("pdf_bytes")
    if isinstance(exp_bytes, bool) or not isinstance(exp_bytes, int) or exp_bytes < 0:
        return False, {}, f"Sidecar {sidecar_name} missing or invalid pdf_bytes"
    actual_bytes = len(pdf_data)
    if actual_bytes != exp_bytes:
        return (
            False,
            {},
            f"Byte length mismatch for {pdf_name}: expected {exp_bytes}, got {actual_bytes}",
        )

    # 3. Require matching matter_id
    meta_mid = meta.get("matter_id")
    if not isinstance(meta_mid, str) or not meta_mid.strip():
        return False, {}, f"Sidecar {sidecar_name} missing required matter_id"
    if meta_mid.strip() != matter_id:
        return (
            False,
            {},
            f"Sidecar {sidecar_name} matter_id mismatch: expected {matter_id!r}, got {meta_mid!r}",
        )

    # 4. Require matching tenant_id
    meta_tid = meta.get("tenant_id")
    if not isinstance(meta_tid, str) or not meta_tid.strip():
        return False, {}, f"Sidecar {sidecar_name} missing required tenant_id"
    if meta_tid.strip() != tenant_id:
        return (
            False,
            {},
            f"Sidecar {sidecar_name} tenant_id mismatch: expected {tenant_id!r}, got {meta_tid!r}",
        )

    # 5. Verify pdf_file and/or pdf filename when present
    for name_key in ("pdf_file", "pdf"):
        if name_key in meta and meta[name_key] is not None:
            meta_pdf_name = meta[name_key]
            if not isinstance(meta_pdf_name, str) or meta_pdf_name.strip() != pdf_name:
                return (
                    False,
                    {},
                    f"Sidecar {sidecar_name} {name_key} mismatch: expected {pdf_name!r}, got {meta_pdf_name!r}",
                )

    # 6. Verify brand when present
    exp_brand_norm = (
        _normalize_brand_key(expected_brand)
        if isinstance(expected_brand, str) and expected_brand.strip()
        else None
    )
    meta_brand_str: str | None = None
    if "brand" in meta and meta["brand"] is not None:
        meta_brand = meta["brand"]
        if not isinstance(meta_brand, str) or not meta_brand.strip():
            return False, {}, f"Sidecar {sidecar_name} has invalid brand"
        meta_brand_str = meta_brand.strip()
        if exp_brand_norm is not None and _normalize_brand_key(meta_brand_str) != exp_brand_norm:
            return (
                False,
                {},
                f"Sidecar {sidecar_name} brand mismatch: expected {exp_brand_norm!r}, got {meta_brand_str!r}",
            )

    # 7. Require pinned typst_version (0.15.1) for all matter PDFs
    typst_ver_raw = meta.get("typst_version")
    if typst_ver_raw is None or (isinstance(typst_ver_raw, str) and not typst_ver_raw.strip()):
        return (
            False,
            {},
            f"Sidecar {sidecar_name} missing required typst_version (expected {expected_typst_version})",
        )
    if not isinstance(typst_ver_raw, str):
        return False, {}, f"Sidecar {sidecar_name} has invalid typst_version"
    typst_ver_str = typst_ver_raw.strip()
    if extract_typst_version(typst_ver_str) != expected_typst_version:
        return (
            False,
            {},
            f"Sidecar {sidecar_name} typst_version mismatch: required {expected_typst_version}, got {typst_ver_str!r}",
        )

    return (
        True,
        {
            "pdf_sha256": computed_sha,
            "pdf_bytes": actual_bytes,
            "brand": meta_brand_str,
            "typst_version": typst_ver_str,
            "meta": meta,
        },
        None,
    )


def verify_typst_version(
    expected_version: str = REQUIRED_TYPST_VERSION,
    *,
    binary: str = "typst",
) -> str:
    """Verify `typst --version` reports the pinned version (0.15.1) before compiling."""
    def _probe() -> str:
        try:
            proc = subprocess.run(
                [binary, "--version"],
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError as exc:
            raise TypstVersionError(
                f"Typst binary '{binary}' not found; required version is {expected_version}.",
                exit_code=127,
                stderr=str(exc),
            ) from exc

        version_out = (proc.stdout or "").strip()
        stderr_out = (proc.stderr or "").strip()
        if proc.returncode != 0:
            raise TypstVersionError(
                f"Failed to query Typst version (required {expected_version}): "
                f"exit_code={proc.returncode} stderr={stderr_out or version_out}",
                exit_code=proc.returncode,
                stderr=stderr_out or version_out,
                stdout=version_out,
                typst_version=version_out,
            )

        match = runner_utils.VERSION_RE.search(version_out)
        detected = match.group(1) if match else ""
        if detected != expected_version:
            raise TypstVersionError(
                f"Typst version mismatch: required {expected_version}, found '{version_out or 'unknown'}'.",
                exit_code=1,
                stderr=stderr_out or f"Typst version mismatch: required {expected_version}, found '{version_out or 'unknown'}'.",
                stdout=version_out,
                typst_version=version_out,
            )
        return version_out

    return runner_utils.get_cached_binary_version(
        binary,
        _probe,
        scope="typst",
        expected_version=expected_version,
        probe_identity=subprocess.run,
    )


def _build_compile_cmd(
    typ_path: str,
    pdf_path: str,
    entity: str,
    *,
    white_label: bool = False,
    creation_timestamp: int | None = None,
    binary: str = "typst",
    tenant_slug: str | None = None,
    tenant_id: str | None = None,
    brand_config: dict[str, str] | None = None,
) -> list[str]:
    ts_arg = 0 if creation_timestamp is None else int(creation_timestamp)
    cmd = branding.typst_compile_cmd(
        typ_path,
        pdf_path,
        entity,
        white_label=white_label,
        creation_timestamp=ts_arg,
        tenant_slug=tenant_slug,
        tenant_id=tenant_id,
        brand_config=brand_config,
    )
    if binary and binary != "typst":
        cmd = [binary, *cmd[1:]]
    return cmd


def compile_typst(
    typ_path: str,
    pdf_path: str,
    entity: str,
    *,
    white_label: bool = False,
    build_log_path: str | None = None,
    expected_version: str = REQUIRED_TYPST_VERSION,
    strict_warnings: bool | None = None,
    creation_timestamp: int | None = None,
    binary: str = "typst",
    assets: dict[str, str] | None = None,
    tenant_slug: str | None = None,
    tenant_id: str | None = None,
    extra_inputs: dict[str, str] | None = None,
    font_paths: list[str] | None = None,
    extra_templates: list[str] | None = None,
    brand_config: dict[str, str] | None = None,
    timeout: float | None = None,
    run_cmd: Any | None = None,
    write_sidecar: bool = False,
    meta_path: str | None = None,
    matter_id: str | None = None,
    build_timestamp: str | None = None,
    compiled_at: str | None = None,
    sidecar_extra: dict[str, Any] | None = None,
) -> TypstCompileResult:
    """
    Verify Typst version, compile `typ_path` to `pdf_path` with captured stdout/stderr,
    compute PDF SHA-256 digest, and optionally persist a JSON build log.
    """
    ts_now = runner_utils.utc_now()
    canonical_entity = branding.resolve_entity_key(entity, white_label=white_label)
    strict = is_strict_warnings_enabled(strict_warnings)

    try:
        typst_version = verify_typst_version(expected_version, binary=binary)
    except TypstVersionError as exc:
        if build_log_path:
            write_build_log(
                build_log_path,
                {
                    "timestamp": ts_now,
                    "entity": canonical_entity,
                    "typst_version": exc.typst_version,
                    "exit_code": exc.exit_code,
                    "pdf_file": os.path.basename(pdf_path),
                    "pdf_bytes": 0,
                    "pdf_sha256": "",
                    "warning_count": 0,
                    "warnings": [],
                    "stderr": exc.stderr,
                    "stdout": exc.stdout,
                    "strict_warnings": strict,
                    "error": str(exc),
                },
            )
            exc.build_log_path = build_log_path
        raise

    ts_arg = 0 if creation_timestamp is None else int(creation_timestamp)
    with branding.prepare_typst_compile(
        typ_path,
        pdf_path,
        entity,
        white_label=white_label,
        creation_timestamp=ts_arg,
        assets=assets,
        tenant_slug=tenant_slug,
        tenant_id=tenant_id,
        extra_inputs=extra_inputs,
        font_paths=font_paths,
        extra_templates=extra_templates,
        brand_config=brand_config,
    ) as cmd:
        if binary and binary != "typst":
            cmd = [binary, *cmd[1:]]
        if run_cmd is not None:
            rc, out_txt, err_txt = run_cmd(cmd)
            proc = subprocess.CompletedProcess(cmd, int(rc), out_txt or "", err_txt or "")
        else:
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=timeout,
                )
            except subprocess.TimeoutExpired as exc:
                err_msg = (
                    f"Typst compile timed out after {float(timeout):.1f}s"
                    if timeout is not None
                    else "Typst compile timed out"
                )
                out_raw = exc.stdout
                err_raw = exc.stderr
                out_str = (
                    out_raw.decode("utf-8", errors="replace")
                    if isinstance(out_raw, bytes)
                    else str(out_raw or "")
                )
                err_str = (
                    err_raw.decode("utf-8", errors="replace")
                    if isinstance(err_raw, bytes)
                    else str(err_raw or "")
                )
                if build_log_path:
                    write_build_log(
                        build_log_path,
                        {
                            "timestamp": ts_now,
                            "entity": canonical_entity,
                            "typst_version": typst_version,
                            "exit_code": 124,
                            "pdf_file": os.path.basename(pdf_path),
                            "pdf_bytes": 0,
                            "pdf_sha256": "",
                            "warning_count": 0,
                            "warnings": [],
                            "stderr": err_str or err_msg,
                            "stdout": out_str,
                            "strict_warnings": strict,
                            "command": cmd,
                            "error": err_msg,
                        },
                    )
                raise TimeoutError(err_msg) from exc
    stdout_text = proc.stdout or ""
    stderr_text = proc.stderr or ""
    warnings = parse_typst_warnings(stderr_text)
    warning_count = len(warnings)

    pdf_exists = os.path.isfile(pdf_path)
    pdf_bytes = os.path.getsize(pdf_path) if pdf_exists else 0
    pdf_sha256 = sha256_file(pdf_path) if pdf_exists and pdf_bytes > 0 else ""

    log_payload: dict[str, Any] = {
        "timestamp": ts_now,
        "entity": canonical_entity,
        "typst_version": typst_version,
        "exit_code": proc.returncode,
        "pdf_file": os.path.basename(pdf_path),
        "pdf_bytes": pdf_bytes,
        "pdf_sha256": pdf_sha256,
        "warning_count": warning_count,
        "warnings": warnings,
        "stderr": stderr_text,
        "stdout": stdout_text,
        "strict_warnings": strict,
        "command": cmd,
    }

    if proc.returncode != 0:
        if build_log_path:
            write_build_log(build_log_path, log_payload)
        raise TypstCompileError(
            f"Typst compile failed with exit code {proc.returncode}: {stderr_text.strip() or 'no stderr'}",
            exit_code=proc.returncode,
            stderr=stderr_text,
            stdout=stdout_text,
            typst_version=typst_version,
            warnings=warnings,
            build_log_path=build_log_path,
        )

    if not pdf_exists or pdf_bytes <= 0:
        err_msg = f"Typst compile exited 0 but did not produce a non-empty PDF at {pdf_path}"
        log_payload["exit_code"] = 1
        log_payload["error"] = err_msg
        if build_log_path:
            write_build_log(build_log_path, log_payload)
        raise TypstCompileError(
            err_msg,
            exit_code=1,
            stderr=stderr_text or err_msg,
            stdout=stdout_text,
            typst_version=typst_version,
            warnings=warnings,
            build_log_path=build_log_path,
        )

    if strict and warning_count > 0:
        err_msg = f"Typst compile emitted {warning_count} warning(s) with strict_warnings enabled."
        log_payload["exit_code"] = 1
        log_payload["error"] = err_msg
        if build_log_path:
            write_build_log(build_log_path, log_payload)
        raise TypstCompileError(
            err_msg,
            exit_code=1,
            stderr=stderr_text,
            stdout=stdout_text,
            typst_version=typst_version,
            warnings=warnings,
            build_log_path=build_log_path,
        )

    if build_log_path:
        write_build_log(build_log_path, log_payload)

    written_meta_path: str | None = None
    written_meta: dict[str, Any] | None = None
    if write_sidecar or meta_path is not None:
        resolved_meta_path = (
            os.path.abspath(meta_path)
            if meta_path
            else os.path.abspath(sidecar_meta_path(pdf_path))
        )
        written_meta = build_sidecar_metadata(
            pdf_path,
            pdf_bytes=pdf_bytes,
            pdf_sha256=pdf_sha256,
            typst_version=typst_version,
            brand=canonical_entity,
            white_label=white_label,
            tenant_id=tenant_id,
            matter_id=matter_id,
            compiled_at=compiled_at or ts_now,
            build_timestamp=build_timestamp,
            creation_timestamp=ts_arg,
            extra=sidecar_extra,
        )
        written_meta_path = write_sidecar_metadata(resolved_meta_path, written_meta)

    return TypstCompileResult(
        typst_version=typst_version,
        entity=canonical_entity,
        exit_code=proc.returncode,
        pdf_path=pdf_path,
        pdf_bytes=pdf_bytes,
        pdf_sha256=pdf_sha256,
        warnings=warnings,
        warning_count=warning_count,
        stderr=stderr_text,
        stdout=stdout_text,
        build_log_path=build_log_path,
        timestamp=ts_now,
        strict_warnings=strict,
        meta_path=written_meta_path,
        meta=written_meta,
    )
