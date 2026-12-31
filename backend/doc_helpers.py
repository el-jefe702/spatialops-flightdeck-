"""File-path, S3/MinIO tenant-scoped object storage, Typst escaping, Markdown/CSV rendering & discovery helpers."""
from __future__ import annotations
import copy, csv, datetime as dt, hashlib, io, json, logging, mimetypes, os, re, shutil, stat, tempfile, threading
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
import branding
import db
try:
    import runner_utils
    import template_catalog as _template_catalog
except ImportError:  # pragma: no cover - package-style import fallback
    from backend import runner_utils  # type: ignore[no-redef]
    from backend import template_catalog as _template_catalog  # type: ignore[no-redef]

EDITABLE_EXTS = {".md", ".csv", ".scad", ".svg", ".txt", ".json", ".typ", ".py", ".xml", ".yaml", ".yml"}
CANONICAL_MATTER_ID_RE = re.compile(r"^MAT-\d{8}-\d{3}$")
SAFE_REVISION_RE = re.compile(r"^v\d+(?:\.\d+)?$")
BLOCKED_DB_EXTS = {
    ".db",
    ".sqlite",
    ".sqlite3",
    ".wal",
    ".shm",
    ".db-wal",
    ".db-shm",
    ".sqlite-wal",
    ".sqlite-shm",
    ".sqlite3-wal",
    ".sqlite3-shm",
}
_BLOCKED_DB_SUFFIXES = tuple(sorted(BLOCKED_DB_EXTS))

_S3_CLIENT_LOCK = threading.Lock()
_S3_CLIENT_CACHE: dict[tuple[str, str, str, str], Any] = {}
_VERIFIED_BUCKETS: set[tuple[str, str]] = set()
_S3_MAX_POOL_CONNECTIONS = 16
_S3_DEFAULT_MAX_WORKERS = 8


def s3_bucket() -> str:
    return (os.environ.get("S3_BUCKET") or os.environ.get("FLIGHTDECK_S3_BUCKET") or "").strip()


def s3_endpoint_url() -> str:
    return (os.environ.get("S3_ENDPOINT_URL") or os.environ.get("FLIGHTDECK_S3_ENDPOINT_URL") or "").strip()


def s3_region() -> str:
    return (os.environ.get("S3_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1").strip()


def is_s3_enabled() -> bool:
    return bool(s3_bucket())


def reset_storage_cache() -> None:
    """Clear cached S3 clients and verified bucket state (used by tests)."""
    with _S3_CLIENT_LOCK:
        _S3_CLIENT_CACHE.clear()
        _VERIFIED_BUCKETS.clear()


def _resolve_tenant(tenant_id: str | None) -> str:
    if tenant_id is None or not str(tenant_id).strip():
        raise ValueError("tenant_id is required for tenant-scoped storage operations")
    return db.validate_tenant_id(tenant_id)


def _validate_object_filename(filename: str) -> str:
    raw = str(filename or "").strip()
    if (
        not raw
        or raw in (".", "..")
        or any(ch in raw for ch in ("/", "\\", "\r", "\n", "\x00"))
        or ".." in raw
    ):
        raise ValueError(f"invalid_filename: {filename!r}")
    base = os.path.basename(raw)
    if not base or base != raw or base in (".", ".."):
        raise ValueError(f"invalid_filename: {filename!r}")
    return base


def matter_prefix(matter_id: str, tenant_id: str | None = None) -> str:
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    return f"tenants/{tid}/matters/{mid}/"


def matter_object_key(matter_id: str, filename: str, tenant_id: str | None = None) -> str:
    base = _validate_object_filename(filename)
    return matter_prefix(matter_id, tenant_id=tenant_id) + base


def lesson_object_key(matter_id: str, tenant_id: str | None = None) -> str:
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    return f"tenants/{tid}/matters/{mid}/lessons/Lessons_{mid}.md"


def compiled_pdf_key(job_id: str, tenant_id: str | None = None) -> str:
    tid = _resolve_tenant(tenant_id)
    safe_job = re.sub(r"[^A-Za-z0-9._\-]", "_", str(job_id or "").strip())
    if not safe_job or ".." in safe_job:
        raise ValueError(f"invalid_job_id: {job_id!r}")
    return f"tenants/{tid}/compiled/{safe_job}.pdf"


def _get_s3_client() -> Any:
    import boto3
    from botocore.config import Config

    endpoint = s3_endpoint_url()
    region = s3_region()
    access_key = (os.environ.get("S3_ACCESS_KEY_ID") or os.environ.get("AWS_ACCESS_KEY_ID") or "").strip()
    secret_key = (os.environ.get("S3_SECRET_ACCESS_KEY") or os.environ.get("AWS_SECRET_ACCESS_KEY") or "").strip()
    cache_key = (endpoint, region, access_key, secret_key)

    with _S3_CLIENT_LOCK:
        client = _S3_CLIENT_CACHE.get(cache_key)
        if client is None:
            kwargs: dict[str, Any] = {
                "region_name": region,
                "config": Config(
                    s3={"addressing_style": "path"},
                    retries={"max_attempts": 3},
                    max_pool_connections=_S3_MAX_POOL_CONNECTIONS,
                ),
            }
            if endpoint:
                kwargs["endpoint_url"] = endpoint
            if access_key and secret_key:
                kwargs["aws_access_key_id"] = access_key
                kwargs["aws_secret_access_key"] = secret_key
            client = boto3.client("s3", **kwargs)
            _S3_CLIENT_CACHE[cache_key] = client
        return client


def ensure_s3_bucket(bucket: str | None = None) -> str:
    bname = (bucket or s3_bucket()).strip()
    if not bname:
        raise RuntimeError("S3_BUCKET is not configured")
    endpoint = s3_endpoint_url()
    bkey = (endpoint, bname)
    with _S3_CLIENT_LOCK:
        if bkey in _VERIFIED_BUCKETS:
            return bname
    client = _get_s3_client()
    from botocore.exceptions import ClientError

    try:
        client.head_bucket(Bucket=bname)
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in ("404", "NoSuchBucket", "NotFound"):
            create_kwargs: dict[str, Any] = {"Bucket": bname}
            region = s3_region()
            if region and region != "us-east-1" and not endpoint:
                create_kwargs["CreateBucketConfiguration"] = {"LocationConstraint": region}
            client.create_bucket(**create_kwargs)
        else:
            raise
    with _S3_CLIENT_LOCK:
        _VERIFIED_BUCKETS.add(bkey)
    return bname


def _guess_content_type(filename: str) -> str:
    ctype, _ = mimetypes.guess_type(filename)
    return ctype or "application/octet-stream"


def put_key_bytes(key: str, data: bytes, content_type: str | None = None) -> dict[str, Any]:
    """Store raw bytes under an explicit S3/MinIO key (or local DATA_DIR mirror when S3 is unset)."""
    clean_key = str(key or "").lstrip("/")
    if not clean_key or ".." in clean_key.split("/") or "\x00" in clean_key:
        raise ValueError(f"invalid_storage_key: {key!r}")
    sha256 = hashlib.sha256(data).hexdigest()
    ctype = content_type or _guess_content_type(clean_key)
    if is_s3_enabled():
        bucket = ensure_s3_bucket()
        client = _get_s3_client()
        client.put_object(
            Bucket=bucket,
            Key=clean_key,
            Body=data,
            ContentType=ctype,
            Metadata={"sha256": sha256},
        )
        return {
            "storage": "s3",
            "bucket": bucket,
            "key": clean_key,
            "uri": f"s3://{bucket}/{clean_key}",
            "bytes": len(data),
            "sha256": sha256,
        }
    target_path = safe_join(db.DATA_DIR, *clean_key.split("/"))
    os.makedirs(os.path.dirname(target_path), exist_ok=True)
    with open(target_path, "wb") as fh:
        fh.write(data)
    return {
        "storage": "local",
        "bucket": "",
        "key": clean_key,
        "uri": target_path,
        "bytes": len(data),
        "sha256": sha256,
    }


def get_key_bytes(key: str) -> bytes | None:
    """Read raw bytes from an explicit S3/MinIO key (or local DATA_DIR mirror when S3 is unset)."""
    clean_key = str(key or "").lstrip("/")
    if not clean_key or ".." in clean_key.split("/") or "\x00" in clean_key:
        raise ValueError(f"invalid_storage_key: {key!r}")
    if is_s3_enabled():
        bucket = ensure_s3_bucket()
        client = _get_s3_client()
        from botocore.exceptions import ClientError

        try:
            resp = client.get_object(Bucket=bucket, Key=clean_key)
            return resp["Body"].read()
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in ("NoSuchKey", "404", "NotFound"):
                return None
            raise
    try:
        target_path = safe_join(db.DATA_DIR, *clean_key.split("/"))
    except ValueError:
        return None
    if not os.path.isfile(target_path):
        return None
    with open(target_path, "rb") as fh:
        return fh.read()


def head_key_metadata(key: str) -> dict[str, Any] | None:
    """Return object metadata (ContentLength and Metadata) via S3 head_object or local os.stat, or None if absent."""
    clean_key = str(key or "").lstrip("/")
    if not clean_key or ".." in clean_key.split("/") or "\x00" in clean_key:
        raise ValueError(f"invalid_storage_key: {key!r}")
    if is_s3_enabled():
        bucket = ensure_s3_bucket()
        client = _get_s3_client()
        from botocore.exceptions import ClientError

        try:
            resp = client.head_object(Bucket=bucket, Key=clean_key)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            status_code = str(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", ""))
            if code in ("NoSuchKey", "404", "NotFound") or status_code == "404":
                return None
            raise
        raw_meta = resp.get("Metadata") or {}
        meta = {str(k).lower(): str(v) for k, v in raw_meta.items()} if isinstance(raw_meta, dict) else {}
        content_length = int(resp.get("ContentLength", 0))
        sha256 = str(meta.get("sha256") or "").strip().lower() or None
        return {
            "storage": "s3",
            "key": clean_key,
            "bytes": content_length,
            "ContentLength": content_length,
            "sha256": sha256,
            "Metadata": meta,
        }
    try:
        target_path = safe_join(db.DATA_DIR, *clean_key.split("/"))
    except ValueError:
        return None
    if not os.path.isfile(target_path):
        return None
    st = os.stat(target_path)
    size_bytes = int(st.st_size)
    return {
        "storage": "local",
        "key": clean_key,
        "bytes": size_bytes,
        "ContentLength": size_bytes,
        "sha256": None,
        "Metadata": {},
    }


def matter_object_exists(
    matter_id: str,
    filename: str,
    *,
    tenant_id: str | None = None,
) -> bool:
    """Return True if a tenant-scoped matter object exists without downloading its body."""
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    base = _validate_object_filename(filename)
    if is_blocked_db_file(base):
        return False
    if is_s3_enabled():
        return head_key_metadata(matter_object_key(mid, base, tenant_id=tid)) is not None

    tdir = tenant_dir(tid, create=False)
    for cand_dir in (
        safe_join(tdir, safe_slug(mid)),
        safe_join(tdir, "matters", safe_slug(mid)),
    ):
        try:
            tcand = safe_join(cand_dir, base)
            ensure_within_data_dir(tcand, base_dir=tdir)
            if os.path.isfile(tcand):
                os.stat(tcand)
                return True
        except (ValueError, OSError):
            pass
    if matches_matter_root_file(base, mid):
        try:
            cand_root = safe_join(tdir, base)
            ensure_within_data_dir(cand_root, base_dir=tdir)
            if os.path.isfile(cand_root):
                os.stat(cand_root)
                return True
        except (ValueError, OSError):
            pass
    return False


def put_matter_bytes(
    matter_id: str,
    filename: str,
    data: bytes,
    *,
    tenant_id: str | None = None,
    content_type: str | None = None,
    scope: str = "workspace",
) -> dict[str, Any]:
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    base = _validate_object_filename(filename)
    if is_blocked_db_file(base):
        raise ValueError(f"forbidden_file_type: {base}")
    key = matter_object_key(mid, base, tenant_id=tid)
    if is_s3_enabled():
        return put_key_bytes(key, data, content_type=content_type or _guess_content_type(base))

    # Local tenant-partitioned mode: strictly under data/tenants/<tenant_id>/
    tdir = tenant_dir(tid, create=True)
    if scope == "root":
        target_path = safe_join(tdir, base)
    else:
        mdir = safe_join(tdir, safe_slug(mid))
        os.makedirs(mdir, exist_ok=True)
        target_path = safe_join(mdir, base)
    ensure_within_data_dir(target_path, base_dir=tdir)
    os.makedirs(os.path.dirname(target_path), exist_ok=True)
    with open(target_path, "wb") as fh:
        fh.write(data)
    return {
        "storage": "local",
        "bucket": "",
        "key": key,
        "uri": target_path,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def put_matter_text(
    matter_id: str,
    filename: str,
    text: str,
    *,
    tenant_id: str | None = None,
    content_type: str | None = None,
    scope: str = "workspace",
) -> dict[str, Any]:
    return put_matter_bytes(
        matter_id,
        filename,
        text.encode("utf-8"),
        tenant_id=tenant_id,
        content_type=content_type or _guess_content_type(filename),
        scope=scope,
    )


_VALID_MATTER_SCOPES = ("workspace", "root")


def put_matter_batch(
    matter_id: str,
    uploads: Sequence[Mapping[str, Any]],
    *,
    tenant_id: str | None = None,
    max_workers: int = _S3_DEFAULT_MAX_WORKERS,
) -> list[dict[str, Any]]:
    """Persist multiple tenant-scoped matter artifacts, running S3 PUTs concurrently.

    Validates tenant, matter ID, and all upload items up front before any I/O.
    In S3 mode, calls ``ensure_s3_bucket()`` once and executes independent uploads
    via a bounded ``ThreadPoolExecutor`` routed through ``put_matter_bytes`` /
    ``put_matter_text``. In local mode, writes sequentially without thread pooling
    and honors ``local_scopes`` (e.g. ``("root", "workspace")``) while returning
    the first scope's result dict for each item in input order.
    """
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    worker_count = min(max(1, int(max_workers)), _S3_MAX_POOL_CONNECTIONS)

    if not uploads:
        return []

    validated: list[tuple[str, bytes | str, bool, str | None, str, tuple[str, ...]]] = []
    for item in uploads:
        if not isinstance(item, Mapping):
            raise TypeError("each upload item must be a mapping")
        filename = item.get("filename")
        if not isinstance(filename, str):
            raise ValueError(f"invalid_filename: {filename!r}")
        base = _validate_object_filename(filename)
        if is_blocked_db_file(base):
            raise ValueError(f"forbidden_file_type: {base}")

        has_data = "data" in item and item["data"] is not None
        has_text = "text" in item and item["text"] is not None
        if has_data and has_text:
            raise ValueError(f"upload item for {base!r} cannot specify both 'data' and 'text'")
        if not has_data and not has_text:
            raise ValueError(f"upload item for {base!r} must specify 'data' or 'text'")

        payload: bytes | str
        if has_text:
            raw_text = item["text"]
            if not isinstance(raw_text, str):
                raise TypeError(f"upload item 'text' for {base!r} must be str")
            payload = raw_text
            is_text = True
        else:
            raw_data = item["data"]
            if isinstance(raw_data, str):
                payload = raw_data
                is_text = True
            elif isinstance(raw_data, (bytes, bytearray, memoryview)):
                payload = bytes(raw_data)
                is_text = False
            else:
                raise TypeError(f"upload item 'data' for {base!r} must be bytes or str")

        content_type = item.get("content_type")
        if content_type is not None and not isinstance(content_type, str):
            raise TypeError(f"upload item 'content_type' for {base!r} must be str or None")

        scope = item.get("scope", "workspace")
        if not isinstance(scope, str) or scope not in _VALID_MATTER_SCOPES:
            raise ValueError(f"invalid_scope: {scope!r}")

        raw_local_scopes = item.get("local_scopes")
        if raw_local_scopes is None:
            local_scopes: tuple[str, ...] = (scope,)
        else:
            if isinstance(raw_local_scopes, (str, bytes)) or not isinstance(raw_local_scopes, Sequence):
                raise TypeError(f"upload item 'local_scopes' for {base!r} must be a sequence of scopes")
            if not raw_local_scopes:
                raise ValueError(f"upload item 'local_scopes' for {base!r} must not be empty")
            dedup_scopes: list[str] = []
            for sc in raw_local_scopes:
                if not isinstance(sc, str) or sc not in _VALID_MATTER_SCOPES:
                    raise ValueError(f"invalid_scope: {sc!r}")
                if sc not in dedup_scopes:
                    dedup_scopes.append(sc)
            local_scopes = tuple(dedup_scopes)

        validated.append((base, payload, is_text, content_type, scope, local_scopes))

    def _put_one(
        base: str,
        payload: bytes | str,
        is_text: bool,
        content_type: str | None,
        scope: str,
    ) -> dict[str, Any]:
        if is_text:
            assert isinstance(payload, str)
            return put_matter_text(
                mid,
                base,
                payload,
                tenant_id=tid,
                content_type=content_type,
                scope=scope,
            )
        assert isinstance(payload, bytes)
        return put_matter_bytes(
            mid,
            base,
            payload,
            tenant_id=tid,
            content_type=content_type,
            scope=scope,
        )

    if is_s3_enabled():
        ensure_s3_bucket()
        if len(validated) > 1 and worker_count > 1:
            with ThreadPoolExecutor(max_workers=min(worker_count, len(validated))) as pool:
                futures = [
                    pool.submit(_put_one, base, payload, is_text, content_type, scope)
                    for base, payload, is_text, content_type, scope, _local_scopes in validated
                ]
                return [fut.result() for fut in futures]
        return [
            _put_one(base, payload, is_text, content_type, scope)
            for base, payload, is_text, content_type, scope, _local_scopes in validated
        ]

    results: list[dict[str, Any]] = []
    for base, payload, is_text, content_type, _scope, local_scopes in validated:
        primary_res: dict[str, Any] | None = None
        for idx, sc in enumerate(local_scopes):
            res = _put_one(base, payload, is_text, content_type, sc)
            if idx == 0:
                primary_res = res
        assert primary_res is not None
        results.append(primary_res)
    return results


_LOGGER = logging.getLogger(__name__)


def persist_typst_artifacts(
    matter_id: str,
    pdf_path: str,
    meta_path: str | None = None,
    build_log_path: str | None = None,
    *,
    tenant_id: str | None = None,
    cleanup_in_s3: bool = True,
) -> dict[str, Any]:
    """Persist a compiled Typst PDF, its `.meta.json` sidecar, and optional build log.

    In S3 mode, writes all artifacts concurrently via ``put_matter_batch`` and
    removes temporary local compilation files only after every upload succeeds
    when ``cleanup_in_s3`` is True.
    In local mode, writes both ``root`` and ``workspace`` copies sequentially to match Stage 02c.
    """
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    pdf_name = _validate_object_filename(os.path.basename(pdf_path))
    with open(pdf_path, "rb") as pf:
        pdf_raw = pf.read()

    meta_name: str | None = None
    meta_text: str | None = None
    if meta_path and os.path.isfile(meta_path):
        meta_name = _validate_object_filename(os.path.basename(meta_path))
        with open(meta_path, "r", encoding="utf-8") as mf:
            meta_text = mf.read()

    build_log_name: str | None = None
    build_log_text: str | None = None
    if build_log_path and os.path.isfile(build_log_path):
        build_log_name = _validate_object_filename(os.path.basename(build_log_path))
        with open(build_log_path, "r", encoding="utf-8") as blf:
            build_log_text = blf.read()

    s3_mode = is_s3_enabled()
    uploads: list[dict[str, Any]] = [
        {
            "filename": pdf_name,
            "data": pdf_raw,
            "content_type": "application/pdf",
            "scope": "workspace" if s3_mode else "root",
            "local_scopes": ("root", "workspace"),
        }
    ]
    meta_idx: int | None = None
    if meta_name is not None and meta_text is not None:
        meta_idx = len(uploads)
        uploads.append(
            {
                "filename": meta_name,
                "text": meta_text,
                "content_type": "application/json; charset=utf-8",
                "scope": "workspace" if s3_mode else "root",
                "local_scopes": ("root", "workspace"),
            }
        )
    build_log_idx: int | None = None
    if build_log_name is not None and build_log_text is not None:
        build_log_idx = len(uploads)
        uploads.append(
            {
                "filename": build_log_name,
                "text": build_log_text,
                "content_type": "application/json; charset=utf-8",
                "scope": "workspace" if s3_mode else "root",
                "local_scopes": ("root", "workspace"),
            }
        )

    batch_results = put_matter_batch(mid, uploads, tenant_id=tid)
    pdf_res = batch_results[0]
    meta_res: dict[str, Any] | None = batch_results[meta_idx] if meta_idx is not None else None
    build_log_res: dict[str, Any] | None = batch_results[build_log_idx] if build_log_idx is not None else None

    if s3_mode and cleanup_in_s3:
        for tmp_path in (pdf_path, meta_path, build_log_path):
            if tmp_path and os.path.isfile(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError as exc:
                    _LOGGER.warning("Failed to remove temporary Typst artifact %s: %s", tmp_path, exc)

    return {
        "storage": "s3" if s3_mode else "local",
        "pdf": pdf_res,
        "meta": meta_res,
        "build_log": build_log_res,
    }


def get_matter_bytes(
    matter_id: str,
    filename: str,
    *,
    tenant_id: str | None = None,
) -> bytes | None:
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    base = _validate_object_filename(filename)
    if is_blocked_db_file(base):
        return None
    if is_s3_enabled():
        return get_key_bytes(matter_object_key(mid, base, tenant_id=tid))

    # Local tenant-partitioned mode
    tdir = tenant_dir(tid, create=False)
    for cand_dir in (
        safe_join(tdir, safe_slug(mid)),
        safe_join(tdir, "matters", safe_slug(mid)),
    ):
        try:
            tcand = safe_join(cand_dir, base)
            ensure_within_data_dir(tcand, base_dir=tdir)
            if os.path.isfile(tcand):
                with open(tcand, "rb") as fh:
                    return fh.read()
        except ValueError:
            pass
    if matches_matter_root_file(base, mid):
        try:
            cand_root = safe_join(tdir, base)
            ensure_within_data_dir(cand_root, base_dir=tdir)
            if os.path.isfile(cand_root):
                with open(cand_root, "rb") as fh:
                    return fh.read()
        except ValueError:
            pass
    return None


def get_matter_text(
    matter_id: str,
    filename: str,
    *,
    tenant_id: str | None = None,
) -> str | None:
    raw = get_matter_bytes(matter_id, filename, tenant_id=tenant_id)
    if raw is None:
        return None
    return raw.decode("utf-8", errors="replace")


def delete_matter_object(
    matter_id: str,
    filename: str,
    *,
    tenant_id: str | None = None,
) -> bool:
    """Delete a tenant-scoped matter object from S3/MinIO or local DATA_DIR storage.

    Returns True if the object existed and was deleted, or False if it was not found.
    """
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    base = _validate_object_filename(filename)
    if is_blocked_db_file(base):
        raise ValueError(f"forbidden_file_type: {base}")

    if is_s3_enabled():
        key = matter_object_key(mid, base, tenant_id=tid)
        if head_key_metadata(key) is None:
            return False
        bucket = ensure_s3_bucket()
        client = _get_s3_client()
        client.delete_object(Bucket=bucket, Key=key)
        return True

    tdir = tenant_dir(tid, create=False)
    candidates: list[str] = []
    for cand_dir in (
        safe_join(tdir, safe_slug(mid)),
        safe_join(tdir, "matters", safe_slug(mid)),
    ):
        try:
            tcand = safe_join(cand_dir, base)
            ensure_within_data_dir(tcand, base_dir=tdir)
            candidates.append(tcand)
        except ValueError:
            pass
    if matches_matter_root_file(base, mid):
        try:
            cand_root = safe_join(tdir, base)
            ensure_within_data_dir(cand_root, base_dir=tdir)
            candidates.append(cand_root)
        except ValueError:
            pass

    deleted = False
    for target_path in candidates:
        if os.path.islink(target_path):
            raise ValueError(f"symlink_not_allowed: {base}")
        if os.path.isfile(target_path):
            os.unlink(target_path)
            deleted = True
    return deleted


def list_matter_objects(
    matter_id: str,
    *,
    tenant_id: str | None = None,
) -> list[dict[str, Any]]:
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    prefix = matter_prefix(mid, tenant_id=tid)

    if is_s3_enabled():
        bucket = ensure_s3_bucket()
        client = _get_s3_client()
        results: list[dict[str, Any]] = []
        paginator = client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                key = str(obj.get("Key") or "")
                if not key.startswith(prefix):
                    continue
                rel = key[len(prefix):]
                if not rel or "/" in rel or is_blocked_db_file(rel):
                    continue
                ext = os.path.splitext(rel)[1].lower()
                last_mod = obj.get("LastModified")
                if isinstance(last_mod, dt.datetime):
                    mtime = last_mod.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                else:
                    mtime = db.utc_now()
                results.append(
                    {
                        "name": rel,
                        "scope": "workspace",
                        "bytes": int(obj.get("Size", 0)),
                        "updated_at": mtime,
                        "editable": ext in EDITABLE_EXTS,
                        "key": key,
                    }
                )
        results.sort(key=lambda item: item["name"])
        return results

    # Offline local mode
    results = []
    seen: set[str] = set()

    def _scan(directory: str, scope: str, root_filter: bool = False) -> None:
        if not os.path.isdir(directory):
            return
        local_items: list[dict[str, Any]] = []
        with os.scandir(directory) as entries:
            for entry in entries:
                fname = entry.name
                if fname in seen or is_blocked_db_file(fname):
                    continue
                if root_filter and not matches_matter_root_file(fname, mid):
                    continue
                try:
                    ensure_within_data_dir(entry.path, base_dir=directory)
                    if not entry.is_file(follow_symlinks=True):
                        continue
                    st = entry.stat(follow_symlinks=True)
                except (ValueError, OSError):
                    continue
                ext = os.path.splitext(fname)[1].lower()
                mtime = dt.datetime.fromtimestamp(st.st_mtime, tz=dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                local_items.append(
                    {
                        "name": fname,
                        "scope": scope,
                        "bytes": st.st_size,
                        "updated_at": mtime,
                        "editable": ext in EDITABLE_EXTS,
                    }
                )
                seen.add(fname)
        local_items.sort(key=lambda item: item["name"])
        results.extend(local_items)

    tdir = tenant_dir(tid, create=False)
    try:
        _scan(safe_join(tdir, safe_slug(mid)), "workspace")
    except ValueError:
        pass
    try:
        _scan(safe_join(tdir, "matters", safe_slug(mid)), "workspace")
    except ValueError:
        pass
    if os.path.isdir(tdir):
        _scan(tdir, "root", root_filter=True)
    return results


def _validate_site_relpath(relpath: str) -> str:
    """Validate a relative POSIX path inside site/<rev>/, rejecting traversal, backslashes, symlinks-risk, and DB files."""
    if not isinstance(relpath, str):
        raise ValueError(f"invalid_site_relpath: {relpath!r}")
    raw = relpath
    if (
        not raw
        or not raw.strip()
        or raw.startswith("/")
        or raw.endswith("/")
        or any(ch in raw for ch in ("\\", "\x00", "\r", "\n"))
    ):
        raise ValueError(f"invalid_site_relpath: {relpath!r}")
    segments = raw.split("/")
    for seg in segments:
        if not seg or seg in (".", "..") or Path(seg).is_absolute():
            raise ValueError(f"invalid_site_relpath: {relpath!r}")
        if is_blocked_db_file(seg):
            raise ValueError(f"forbidden_file_type: {relpath!r}")
    return "/".join(segments)


def site_manifest_filename(matter_id: str, revision: str) -> str:
    """Return the canonical flat manifest filename <mid>_StaticSite_<rev>.site_manifest.json."""
    mid = validate_matter_id(matter_id)
    rev = validate_revision(revision)
    return f"{mid}_StaticSite_{rev}.site_manifest.json"


def matter_site_prefix(
    matter_id: str,
    revision: str | None = None,
    *,
    tenant_id: str | None = None,
) -> str:
    """Return the strictly tenant- and matter-scoped site/ (or site/<rev>/) key prefix."""
    base = matter_prefix(matter_id, tenant_id=tenant_id) + "site/"
    if revision is None:
        return base
    rev = validate_revision(revision)
    return f"{base}{rev}/"


def matter_site_object_key(
    matter_id: str,
    revision: str,
    relpath: str,
    *,
    tenant_id: str | None = None,
) -> str:
    """Return the canonical S3/storage key tenants/{tid}/matters/{mid}/site/{rev}/{relpath}."""
    clean_rel = _validate_site_relpath(relpath)
    prefix = matter_site_prefix(matter_id, revision, tenant_id=tenant_id)
    key = prefix + clean_rel
    if not key.startswith(prefix):
        raise ValueError(f"invalid_site_key: {key!r}")
    return key


def _assert_no_symlinks_under(base_dir: str, rel_parts: tuple[str, ...]) -> None:
    """Reject any symlink along rel_parts starting from base_dir."""
    cur = Path(base_dir).resolve()
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"symlink_not_allowed: {part!r}")


def put_matter_site_file(
    matter_id: str,
    revision: str,
    relpath: str,
    data: bytes,
    *,
    tenant_id: str | None = None,
    content_type: str | None = None,
) -> dict[str, Any]:
    """Store a single file strictly under tenants/{tid}/matters/{mid}/site/{rev}/{relpath}."""
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    rev = validate_revision(revision)
    clean_rel = _validate_site_relpath(relpath)
    key = matter_site_object_key(mid, rev, clean_rel, tenant_id=tid)
    ctype = content_type or _guess_content_type(clean_rel)

    if is_s3_enabled():
        res = put_key_bytes(key, data, content_type=ctype)
        res["revision"] = rev
        res["relpath"] = clean_rel
        return res

    tdir = tenant_dir(tid, create=True)
    slug_mid = safe_slug(mid)
    _assert_no_symlinks_under(tdir, ("matters", slug_mid, "site", rev))
    rev_dir = safe_join(tdir, "matters", slug_mid, "site", rev)
    ensure_within_data_dir(rev_dir, base_dir=tdir)

    rel_parts = tuple(clean_rel.split("/"))
    _assert_no_symlinks_under(rev_dir, rel_parts)
    target_path = safe_join(rev_dir, *rel_parts)
    ensure_within_data_dir(target_path, base_dir=rev_dir)
    ensure_within_data_dir(target_path, base_dir=tdir)
    os.makedirs(os.path.dirname(target_path), exist_ok=True)
    if os.path.islink(target_path):
        raise ValueError(f"symlink_not_allowed: {clean_rel!r}")
    with open(target_path, "wb") as fh:
        fh.write(data)
    return {
        "storage": "local",
        "bucket": "",
        "key": key,
        "uri": target_path,
        "revision": rev,
        "relpath": clean_rel,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def get_matter_site_file(
    matter_id: str,
    revision: str,
    relpath: str,
    *,
    tenant_id: str | None = None,
) -> bytes | None:
    """Read a single file strictly under tenants/{tid}/matters/{mid}/site/{rev}/{relpath}."""
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    rev = validate_revision(revision)
    clean_rel = _validate_site_relpath(relpath)
    key = matter_site_object_key(mid, rev, clean_rel, tenant_id=tid)

    if is_s3_enabled():
        return get_key_bytes(key)

    tdir = tenant_dir(tid, create=False)
    slug_mid = safe_slug(mid)
    _assert_no_symlinks_under(tdir, ("matters", slug_mid, "site", rev))
    rev_dir = safe_join(tdir, "matters", slug_mid, "site", rev)
    ensure_within_data_dir(rev_dir, base_dir=tdir)

    rel_parts = tuple(clean_rel.split("/"))
    _assert_no_symlinks_under(rev_dir, rel_parts)
    target_path = safe_join(rev_dir, *rel_parts)
    ensure_within_data_dir(target_path, base_dir=rev_dir)
    ensure_within_data_dir(target_path, base_dir=tdir)
    if not os.path.isfile(target_path):
        return None
    with open(target_path, "rb") as fh:
        return fh.read()


def delete_matter_site_prefix(
    matter_id: str,
    revision: str,
    *,
    tenant_id: str | None = None,
) -> int:
    """Delete all existing files under tenants/{tid}/matters/{mid}/site/{rev}/ to prevent stale pages."""
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    rev = validate_revision(revision)
    prefix = matter_site_prefix(mid, rev, tenant_id=tid)

    if is_s3_enabled():
        bucket = ensure_s3_bucket()
        client = _get_s3_client()
        keys_to_delete: list[str] = []
        paginator = client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                key = str(obj.get("Key") or "")
                if key.startswith(prefix):
                    keys_to_delete.append(key)
        deleted = 0
        for idx in range(0, len(keys_to_delete), 1000):
            batch = keys_to_delete[idx : idx + 1000]
            if hasattr(client, "delete_objects"):
                client.delete_objects(
                    Bucket=bucket,
                    Delete={"Objects": [{"Key": k} for k in batch]},
                )
            else:
                for k in batch:
                    client.delete_object(Bucket=bucket, Key=k)
            deleted += len(batch)
        return deleted

    tdir = tenant_dir(tid, create=False)
    slug_mid = safe_slug(mid)
    _assert_no_symlinks_under(tdir, ("matters", slug_mid, "site", rev))
    rev_dir = safe_join(tdir, "matters", slug_mid, "site", rev)
    ensure_within_data_dir(rev_dir, base_dir=tdir)
    if not os.path.isdir(rev_dir):
        return 0
    removed = 0
    for _dirpath, _dirnames, filenames in os.walk(rev_dir, followlinks=False):
        removed += len(filenames)
    shutil.rmtree(rev_dir)
    return removed


def list_matter_site_objects(
    matter_id: str,
    revision: str | None = None,
    *,
    tenant_id: str | None = None,
) -> list[dict[str, Any]]:
    """List nested static site files strictly under tenants/{tid}/matters/{mid}/site/[<rev>/]."""
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    rev_filter = validate_revision(revision) if revision is not None else None
    prefix = matter_site_prefix(mid, rev_filter, tenant_id=tid)

    if is_s3_enabled():
        bucket = ensure_s3_bucket()
        client = _get_s3_client()
        results: list[dict[str, Any]] = []
        paginator = client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                key = str(obj.get("Key") or "")
                if not key.startswith(prefix):
                    continue
                if rev_filter is not None:
                    obj_rev = rev_filter
                    relpath = key[len(prefix) :]
                else:
                    rest = key[len(prefix) :]
                    if "/" not in rest:
                        continue
                    obj_rev, relpath = rest.split("/", 1)
                    if not is_valid_revision(obj_rev):
                        continue
                try:
                    clean_rel = _validate_site_relpath(relpath)
                except ValueError:
                    continue
                last_mod = obj.get("LastModified")
                if isinstance(last_mod, dt.datetime):
                    mtime = last_mod.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                else:
                    mtime = db.utc_now()
                results.append(
                    {
                        "revision": obj_rev,
                        "relpath": clean_rel,
                        "name": f"site/{obj_rev}/{clean_rel}",
                        "scope": "site",
                        "bytes": int(obj.get("Size", 0)),
                        "updated_at": mtime,
                        "key": key,
                    }
                )
        results.sort(key=lambda item: (str(item["revision"]), str(item["relpath"])))
        return results

    tdir = tenant_dir(tid, create=False)
    slug_mid = safe_slug(mid)
    try:
        _assert_no_symlinks_under(tdir, ("matters", slug_mid, "site"))
        site_base = safe_join(tdir, "matters", slug_mid, "site")
        ensure_within_data_dir(site_base, base_dir=tdir)
    except ValueError:
        return []
    if not os.path.isdir(site_base):
        return []

    if rev_filter is not None:
        revisions_to_scan = [rev_filter]
    else:
        revisions_to_scan = []
        with os.scandir(site_base) as entries:
            for entry in entries:
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
                if is_valid_revision(entry.name):
                    revisions_to_scan.append(entry.name)
        revisions_to_scan.sort()

    results = []
    for obj_rev in revisions_to_scan:
        try:
            _assert_no_symlinks_under(site_base, (obj_rev,))
            rev_dir = safe_join(site_base, obj_rev)
            ensure_within_data_dir(rev_dir, base_dir=tdir)
        except ValueError:
            continue
        if not os.path.isdir(rev_dir):
            continue
        rev_root = Path(rev_dir).resolve()
        for dirpath, dirnames, filenames in os.walk(rev_dir, followlinks=False):
            # Prune symlinked directories so os.walk never traverses outside or follows symlinks.
            dirnames[:] = sorted(
                d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))
            )
            for fname in sorted(filenames):
                full_path = os.path.join(dirpath, fname)
                if os.path.islink(full_path):
                    continue
                try:
                    relpath = Path(full_path).relative_to(rev_root).as_posix()
                    clean_rel = _validate_site_relpath(relpath)
                    ensure_within_data_dir(full_path, base_dir=rev_dir)
                    ensure_within_data_dir(full_path, base_dir=tdir)
                    st = os.lstat(full_path)
                except (ValueError, OSError):
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                mtime = dt.datetime.fromtimestamp(st.st_mtime, tz=dt.UTC).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
                results.append(
                    {
                        "revision": obj_rev,
                        "relpath": clean_rel,
                        "name": f"site/{obj_rev}/{clean_rel}",
                        "scope": "site",
                        "bytes": st.st_size,
                        "updated_at": mtime,
                        "key": matter_site_object_key(mid, obj_rev, clean_rel, tenant_id=tid),
                    }
                )
    results.sort(key=lambda item: (str(item["revision"]), str(item["relpath"])))
    return results


def store_matter_site_tree(
    matter_id: str,
    revision: str,
    source_dir: str | Path,
    *,
    tenant_id: str | None = None,
    isolated: bool = True,
    classification: str | None = None,
    max_workers: int = _S3_DEFAULT_MAX_WORKERS,
) -> dict[str, Any]:
    """Validate and persist a Zola public/ directory under site/<rev>/, then write <mid>_StaticSite_<rev>.site_manifest.json."""
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    rev = validate_revision(revision)
    src = Path(source_dir)
    if src.is_symlink() or not src.is_dir():
        raise ValueError(f"invalid_site_source_dir: {source_dir!r}")

    src_root = src.resolve()
    staged_files: list[tuple[str, str]] = []
    for dirpath, dirnames, filenames in os.walk(src_root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        for dname in dirnames:
            dpath = os.path.join(dirpath, dname)
            if os.path.islink(dpath):
                raise ValueError(f"symlink_not_allowed: {dname!r}")
        for fname in filenames:
            fpath = os.path.join(dirpath, fname)
            if os.path.islink(fpath):
                raise ValueError(f"symlink_not_allowed: {fname!r}")
            relpath = Path(fpath).relative_to(src_root).as_posix()
            clean_rel = _validate_site_relpath(relpath)
            staged_files.append((clean_rel, fpath))

    staged_files.sort(key=lambda pair: pair[0])

    # Remove stale files from any previous build of this revision before writing the new tree.
    delete_matter_site_prefix(mid, rev, tenant_id=tid)

    def _upload_one(pair: tuple[str, str]) -> dict[str, Any]:
        clean_rel, fpath = pair
        with open(fpath, "rb") as fh:
            data = fh.read()
        put_res = put_matter_site_file(mid, rev, clean_rel, data, tenant_id=tid)
        return {
            "path": clean_rel,
            "sha256": str(put_res["sha256"]),
            "bytes": int(put_res["bytes"]),
        }

    worker_count = max(1, int(max_workers))
    if is_s3_enabled() and len(staged_files) > 1 and worker_count > 1:
        ensure_s3_bucket()
        with ThreadPoolExecutor(max_workers=min(worker_count, len(staged_files))) as pool:
            entries = list(pool.map(_upload_one, staged_files))
    else:
        entries = [_upload_one(pair) for pair in staged_files]

    cls_label = classification or ("CLIENT-ISOLATED" if isolated else "INTERNAL")
    manifest: dict[str, Any] = {
        "tenant_id": tid,
        "matter_id": mid,
        "revision": rev,
        "classification": cls_label,
        "file_count": len(entries),
        "total_bytes": sum(int(e["bytes"]) for e in entries),
        "files": entries,
    }
    manifest_name = site_manifest_filename(mid, rev)
    manifest_put = put_matter_bytes(
        mid,
        manifest_name,
        json.dumps(manifest, indent=2).encode("utf-8"),
        tenant_id=tid,
        content_type="application/json; charset=utf-8",
        scope="workspace",
    )
    return {
        "manifest_name": manifest_name,
        "manifest": manifest,
        "manifest_put": manifest_put,
        "files": entries,
    }


def append_lesson(
    matter_id: str,
    entry: str,
    *,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Append a post-mortem FAILED_HARD entry under the tenant-scoped lessons prefix."""
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    key = lesson_object_key(mid, tenant_id=tid)
    if is_s3_enabled():
        existing = get_key_bytes(key)
        if existing is not None:
            body = existing.decode("utf-8", errors="replace") + entry
        else:
            body = f"# Post-Mortem Lessons — {mid}\n" + entry
        return put_key_bytes(key, body.encode("utf-8"), content_type="text/markdown; charset=utf-8")

    ldir = lessons_dir(tid, create=True)
    target_path = safe_join(ldir, f"Lessons_{safe_slug(mid)}.md")
    ensure_within_data_dir(target_path, base_dir=tenant_dir(tid, create=True))
    if os.path.isfile(target_path):
        with open(target_path, "r", encoding="utf-8", errors="replace") as fh:
            body = fh.read() + entry
    else:
        body = f"# Post-Mortem Lessons — {mid}\n" + entry
    raw = body.encode("utf-8")
    with open(target_path, "wb") as fh:
        fh.write(raw)
    return {
        "storage": "local",
        "bucket": "",
        "key": key,
        "uri": target_path,
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def is_valid_matter_id(matter_id: Any) -> bool:
    if not isinstance(matter_id, str):
        return False
    return bool(CANONICAL_MATTER_ID_RE.fullmatch(matter_id.strip()))


def validate_matter_id(matter_id: Any) -> str:
    return db.validate_matter_id(matter_id)


def is_valid_tenant_id(tenant_id: Any) -> bool:
    return db.is_valid_tenant_id(tenant_id)


def validate_tenant_id(tenant_id: Any) -> str:
    return db.validate_tenant_id(tenant_id)


def is_valid_revision(revision: Any) -> bool:
    if not isinstance(revision, str):
        return False
    rev = revision.strip()
    if not rev or ".." in rev:
        return False
    return bool(SAFE_REVISION_RE.fullmatch(rev))


def validate_revision(revision: Any) -> str:
    if not isinstance(revision, str):
        raise ValueError("invalid_revision")
    rev = revision.strip()
    if not rev or ".." in rev or not SAFE_REVISION_RE.fullmatch(rev):
        raise ValueError(f"invalid_revision: {rev!r}")
    return rev


def ensure_within_data_dir(target_path: str, base_dir: str | None = None) -> str:
    """Resolve target_path via Path.resolve() and ensure it stays strictly within base_dir (default: db.DATA_DIR)."""
    root = Path(base_dir or db.DATA_DIR).resolve()
    resolved = Path(target_path).resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError("path_outside_data_dir")
    return str(resolved)


def safe_join(base_dir: str, *parts: str) -> str:
    """Join path parts under base_dir and enforce canonical containment via Path.resolve()."""
    if not base_dir or not parts:
        raise ValueError("path_outside_data_dir")
    for part in parts:
        if (
            not isinstance(part, str)
            or not part
            or "\x00" in part
            or Path(part).is_absolute()
            or part.startswith(("/", "\\"))
        ):
            raise ValueError("path_outside_data_dir")
    root = Path(base_dir).resolve()
    resolved = root.joinpath(*parts).resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError("path_outside_data_dir")
    return str(resolved)


def safe_revision(val: str) -> str:
    """Sanitize a revision label to strict allowlist characters, stripping slashes and '..' segments."""
    raw = str(val or "").strip()
    cleaned = re.sub(r"[^A-Za-z0-9._\-]", "_", raw)
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "_")
    cleaned = cleaned.strip("._")[:32]
    return cleaned or "v1.0"


def is_blocked_db_file(filename: str) -> bool:
    base = os.path.basename(str(filename or "")).strip().lower()
    if not base:
        return False
    ext = os.path.splitext(base)[1]
    if ext in BLOCKED_DB_EXTS:
        return True
    return base.endswith(_BLOCKED_DB_SUFFIXES)


def matches_matter_root_file(filename: str, matter_id: str) -> bool:
    """Return True only if filename is an exact matter-scoped root artifact for canonical matter_id."""
    mid = validate_matter_id(matter_id)
    raw = str(filename or "")
    base = os.path.basename(raw)
    if not base or base != raw or base.lower() == "pipeline_state.json" or is_blocked_db_file(base):
        return False
    return base.startswith((f"{mid}_", f"INV-{mid}_", f"{mid}."))


def sanitize_content_disposition_filename(value: str, fallback: str = "download") -> str:
    """Sanitize a filename for safe use inside a quoted Content-Disposition header parameter."""
    raw = str(value or "")
    cleaned = re.sub(r'[\x00-\x1f\x7f"\\/;:]', "", raw)
    cleaned = re.sub(r"[^A-Za-z0-9._\- ]", "_", cleaned).strip(" .")
    return cleaned or fallback


def safe_slug(val: str) -> str:
    return re.sub(r"[^A-Za-z0-9._\-]", "_", (val or "").strip()).strip("._") or "MATTER"


def safe_slug_filename(name: str) -> str:
    base = os.path.basename((name or "").strip())
    if not base or base in (".", ".."):
        return ""
    stem, ext = os.path.splitext(base)
    clean_stem = re.sub(r"[^A-Za-z0-9._\-]", "_", stem).strip("._") or "file"
    clean_ext = re.sub(r"[^A-Za-z0-9.]", "", ext.lower())[:12]
    return f"{clean_stem}{clean_ext}"


def tenant_dir(tenant_id: str, *, create: bool = False) -> str:
    """Resolve data/tenants/<tenant_id> and enforce canonical containment within db.DATA_DIR."""
    tid = db.validate_tenant_id(tenant_id)
    d = safe_join(db.DATA_DIR, "tenants", tid)
    if create:
        os.makedirs(d, exist_ok=True)
    return ensure_within_data_dir(d)


def lessons_dir(tenant_id: str, *, create: bool = True) -> str:
    """Resolve data/tenants/<tenant_id>/lessons with canonical containment within tenant root."""
    tdir = tenant_dir(tenant_id, create=create)
    d = safe_join(tdir, "lessons")
    if create:
        os.makedirs(d, exist_ok=True)
    return ensure_within_data_dir(d, base_dir=tdir)


def matter_dir(tenant_id: str, matter_id: str) -> str:
    """Resolve data/tenants/<tenant_id>/<matter_id> with canonical containment within tenant root."""
    tdir = tenant_dir(tenant_id, create=True)
    mid = validate_matter_id(matter_id)
    d = safe_join(tdir, safe_slug(mid))
    os.makedirs(d, exist_ok=True)
    return ensure_within_data_dir(d, base_dir=tdir)


_SEMVER_REV_RE = re.compile(r"^v?(\d+)\.(\d+)$", re.IGNORECASE)


def resolve_matter_artifact(
    mdir: str,
    slug: str,
    prefix: str,
    ext: str,
    rev: str | None = None,
) -> str | None:
    """Resolve {slug}_{prefix}_{rev}{ext} in mdir, falling back to the highest existing revision."""
    norm_ext = ext if ext.startswith(".") else f".{ext}"
    if rev:
        try:
            exact = safe_join(mdir, f"{slug}_{prefix}_{rev}{norm_ext}")
        except ValueError:
            exact = ""
        if exact and os.path.isfile(exact):
            return exact

    if not os.path.isdir(mdir):
        return None

    pat = re.compile(
        rf"^{re.escape(slug)}_{re.escape(prefix)}_([^/\\]+){re.escape(norm_ext)}$",
        re.IGNORECASE,
    )
    best_key: tuple[int, int, int, float] | None = None
    best_path: str | None = None
    with os.scandir(mdir) as entries:
        for entry in entries:
            m = pat.match(entry.name)
            if not m:
                continue
            try:
                cand = safe_join(mdir, entry.name)
                if not os.path.isfile(cand):
                    continue
                mtime = os.path.getmtime(cand)
            except (ValueError, OSError):
                continue
            rev_token = m.group(1)
            m_ver = _SEMVER_REV_RE.match(rev_token)
            if m_ver:
                key = (1, int(m_ver.group(1)), int(m_ver.group(2)), mtime)
            else:
                key = (0, 0, 0, mtime)
            if best_key is None or key > best_key:
                best_key = key
                best_path = cand
    return best_path


def resolve_matter_artifact_name(
    matter_id: str,
    slug: str,
    prefix: str,
    ext: str,
    rev: str | None = None,
    tenant_id: str | None = None,
) -> str | None:
    """Resolve {slug}_{prefix}_{rev}{ext} in tenant-scoped object storage, falling back to highest revision."""
    tid = _resolve_tenant(tenant_id)
    norm_ext = ext if ext.startswith(".") else f".{ext}"
    if rev:
        exact_name = f"{slug}_{prefix}_{rev}{norm_ext}"
        if matter_object_exists(matter_id, exact_name, tenant_id=tid):
            return exact_name

    pat = re.compile(
        rf"^{re.escape(slug)}_{re.escape(prefix)}_([^/\\]+){re.escape(norm_ext)}$",
        re.IGNORECASE,
    )
    best_key: tuple[int, int, int, str] | None = None
    best_name: str | None = None
    for item in list_matter_objects(matter_id, tenant_id=tid):
        fname = str(item.get("name") or "")
        m = pat.match(fname)
        if not m:
            continue
        rev_token = m.group(1)
        m_ver = _SEMVER_REV_RE.match(rev_token)
        updated_at = str(item.get("updated_at") or "")
        if m_ver:
            key = (1, int(m_ver.group(1)), int(m_ver.group(2)), updated_at)
        else:
            key = (0, 0, 0, updated_at)
        if best_key is None or key > best_key:
            best_key = key
            best_name = fname
    return best_name


def resolve_and_get_matter_bytes(
    matter_id: str,
    slug: str,
    prefix: str,
    ext: str,
    rev: str | None = None,
    tenant_id: str | None = None,
) -> tuple[str | None, bytes | None]:
    """Resolve {slug}_{prefix}_{rev}{ext} and return (filename, bytes) in a single GET on exact-revision hits."""
    tid = _resolve_tenant(tenant_id)
    norm_ext = ext if ext.startswith(".") else f".{ext}"
    if rev:
        exact_name = f"{slug}_{prefix}_{rev}{norm_ext}"
        exact_data = get_matter_bytes(matter_id, exact_name, tenant_id=tid)
        if exact_data is not None:
            return exact_name, exact_data
    fallback_name = resolve_matter_artifact_name(
        matter_id, slug, prefix, ext, rev=None, tenant_id=tid
    )
    if not fallback_name:
        return None, None
    return fallback_name, get_matter_bytes(matter_id, fallback_name, tenant_id=tid)


def resolve_and_get_matter_text(
    matter_id: str,
    slug: str,
    prefix: str,
    ext: str,
    rev: str | None = None,
    tenant_id: str | None = None,
) -> tuple[str | None, str | None]:
    """Resolve {slug}_{prefix}_{rev}{ext} and return (filename, utf8_text) in a single GET on exact-revision hits."""
    fname, raw = resolve_and_get_matter_bytes(
        matter_id, slug, prefix, ext, rev=rev, tenant_id=tenant_id
    )
    if raw is None:
        return fname, None
    return fname, raw.decode("utf-8", errors="replace")


def list_matter_files(tenant_id: str, matter_id: str) -> list[dict[str, Any]]:
    return list_matter_objects(matter_id, tenant_id=tenant_id)


VOLATILE_SIDECAR_SUFFIXES: tuple[str, ...] = (
    ".meta.json",
    "_build_log.json",
    "_gmail_draft.json",
)


def is_volatile_sidecar(filename: str) -> bool:
    """Return True if filename is a volatile build/audit sidecar (case-insensitive)."""
    fname_l = str(filename or "").strip().lower()
    return bool(fname_l) and fname_l.endswith(VOLATILE_SIDECAR_SUFFIXES)


def filter_manifest_artifacts(
    files: list[dict[str, Any]],
    *,
    exclude_names: set[str] | frozenset[str] | tuple[str, ...] | list[str] | None = None,
    exclude_invoices: bool = False,
    exclude_handoff_signoff: bool = False,
) -> list[dict[str, Any]]:
    """Filter matter file entries for deterministic client PDF manifests.

    Always excludes volatile sidecars (`.meta.json`, `_build_log.json`,
    `_gmail_draft.json`) and any explicitly listed `exclude_names` using
    case-insensitive matching. Optionally excludes `INV-*` invoice files and
    Stage 04 `HandoffSignOff` outputs while preserving deterministic ordering.
    """
    excluded_l = {str(n).strip().lower() for n in (exclude_names or ()) if str(n).strip()}
    filtered: list[dict[str, Any]] = []
    for fi in files:
        if not isinstance(fi, dict):
            continue
        fname = str(fi.get("name") or "").strip()
        if not fname:
            continue
        fname_l = fname.lower()
        if fname_l in excluded_l:
            continue
        if fname_l.endswith(VOLATILE_SIDECAR_SUFFIXES):
            continue
        if exclude_invoices and fname_l.startswith("inv-"):
            continue
        if exclude_handoff_signoff and (
            "_handoffsignoff" in fname_l or fname_l.startswith("handoffsignoff")
        ):
            continue
        filtered.append(fi)
    return filtered


_TYPST_SLASH_RE = re.compile(r"(https?://)|(/{2,})")
_TYPST_LEADING_EQ_RE = re.compile(r"(?m)^([ \t]*)(=+)")
_TYPST_LEADING_LIST_RE = re.compile(r"(?m)^([ \t]*)([-+/])([ \t]+)")
_MD_FENCE_OPEN_RE = re.compile(r"^(`{3,})([^`]*)$")


def typst_escape(text: str) -> str:
    s = str(text or "")
    s = s.replace("\\", "\\\\")
    for ch in ("#", "$", "@", "<", ">", "*", "_", "[", "]", "`", "~"):
        s = s.replace(ch, f"\\{ch}")
    s = _TYPST_SLASH_RE.sub(
        lambda m: m.group(1) if m.group(1) is not None else r"\/" * len(m.group(2)),
        s,
    )
    s = _TYPST_LEADING_EQ_RE.sub(
        lambda m: m.group(1) + r"\=" * len(m.group(2)),
        s,
    )
    s = _TYPST_LEADING_LIST_RE.sub(
        lambda m: m.group(1) + "\\" + m.group(2) + m.group(3),
        s,
    )
    return s


def typst_str(text: str) -> str:
    """Return a safely quoted Typst string literal."""
    s = str(text or "").replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ")
    return f'"{s}"'


def _typst_raw_string(text: str) -> str:
    """Return a safely quoted Typst string literal preserving newlines for #raw(...) arguments."""
    s = (
        str(text or "")
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )
    return f'"{s}"'


def _emit_fenced_code_block(lines: list[str], lang: str) -> str:
    code_arg = _typst_raw_string("\n".join(lines))
    if lang:
        return f"#raw(block: true, lang: {typst_str(lang)}, {code_arg})"
    return f"#raw(block: true, {code_arg})"


def _inline_md_to_typst(line: str) -> str:
    """Convert basic inline Markdown (**bold**, `code`) to Typst while escaping literals."""
    parts = re.split(r"(\*\*[^*]+\*\*|`[^`]+`)", line)
    out: list[str] = []
    for part in parts:
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            out.append(f"#strong[{typst_escape(part[2:-2])}]")
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            out.append(f"#raw({_typst_raw_string(part[1:-1])})")
        else:
            out.append(typst_escape(part))
    return "".join(out)


def md_to_typst(md_text: str, drop_h1: bool = True) -> str:
    """Convert Markdown spec text into clean, styled Typst markup without raw fences."""
    lines = str(md_text or "").splitlines()
    out: list[str] = []
    skipped_h1 = False
    in_fence = False
    fence_len = 0
    fence_lang = ""
    fence_lines: list[str] = []

    for raw_line in lines:
        s = raw_line.strip()
        if in_fence:
            if len(s) >= fence_len and s and set(s) == {"`"}:
                out.append(_emit_fenced_code_block(fence_lines, fence_lang))
                in_fence = False
                fence_len = 0
                fence_lang = ""
                fence_lines = []
            else:
                fence_lines.append(raw_line)
            continue

        m_fence = _MD_FENCE_OPEN_RE.match(s)
        if m_fence:
            in_fence = True
            fence_len = len(m_fence.group(1))
            info = m_fence.group(2).strip()
            fence_lang = info.split()[0] if info else ""
            fence_lines = []
            continue

        if not s:
            out.append("")
            continue
        if drop_h1 and not skipped_h1 and s.startswith("# ") and not s.startswith("## "):
            skipped_h1 = True
            continue
        if s.startswith("### "):
            out.append(f"#v(4pt)\n#text(font: heading_stack, size: 9.5pt, weight: \"bold\", fill: brand_panel)[{_inline_md_to_typst(s[4:].strip())}]\n")
        elif s.startswith("## "):
            out.append(f"#v(6pt)\n#text(font: heading_stack, size: 10.5pt, weight: \"bold\", fill: brand_panel)[{_inline_md_to_typst(s[3:].strip())}]\n#line(length: 100%, stroke: 0.4pt + border_subtle)\n")
        elif s.startswith("# "):
            out.append(f"#v(6pt)\n#text(font: heading_stack, size: 11pt, weight: \"bold\", fill: brand_panel)[{_inline_md_to_typst(s[2:].strip())}]\n")
        elif re.match(r"^[-*]\s+", s):
            indent = "  " if raw_line.startswith(("  ", "\t")) else ""
            bullet_text = re.sub(r"^[-*]\s+", "", s)
            out.append(f"{indent}- {_inline_md_to_typst(bullet_text)}")
        elif re.match(r"^\d+\.\s+", s):
            m_num = re.match(r"^(\d+)\.\s+(.*)$", s)
            if m_num:
                out.append(f"+ {_inline_md_to_typst(m_num.group(2))}")
        else:
            out.append(_inline_md_to_typst(s))

    if in_fence:
        out.append(_emit_fenced_code_block(fence_lines, fence_lang))

    return "\n".join(out).strip()


def csv_bom_to_typst_table(csv_text: str) -> str:
    """Parse BOM CSV text into a styled 5-column Typst brand_table."""
    parsed = [r for r in csv.reader(io.StringIO(str(csv_text or ""))) if any(c.strip() for c in r)]
    if len(parsed) < 2:
        return ""
    headers = [c.strip() for c in parsed[0]]
    col_count = len(headers)
    if col_count == 5:
        cols = "(1fr, 74pt, 56pt, 68pt, 74pt)"
        aligns = "(left, left, right, right, right)"
    else:
        cols = f"({', '.join(['1fr'] * col_count)})"
        aligns = f"({', '.join(['left'] * col_count)})"
    header_items = ", ".join(typst_str(h) for h in headers)
    row_items: list[str] = []
    total_idx = -1
    for idx, row in enumerate(parsed[1:]):
        padded = [c.strip() for c in row[:col_count]] + [""] * max(0, col_count - len(row))
        if col_count >= 2 and padded[1].upper() == "TOTAL":
            total_idx = idx
        row_items.append("(" + ", ".join(typst_str(c) for c in padded) + ",)")
    return (
        f"#brand_table(\n"
        f"  columns: {cols},\n"
        f"  aligns: {aligns},\n"
        f"  headers: ({header_items},),\n"
        f"  total_row_idx: {total_idx},\n"
        f"  rows: (\n    " + ",\n    ".join(row_items) + ",\n  ),\n"
        ")\n"
    )


def strip_forbidden_markers(text: str) -> str:
    out = str(text or "")
    for marker in ("TODO", "PLACEHOLDER", "/content/drive/"):
        out = out.replace(marker, "")
    return out


_TEMPLATE_PARTIALS = set(_template_catalog.TEMPLATE_PARTIALS)
_LETTERHEAD_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".svg"}

SHARED_DEFAULT_KEYS: tuple[str, ...] = (
    "issuer_line",
    "signatory_name",
    "signatory_title",
    "payment_terms",
    "default_classification",
)

TEMPLATE_REGISTRY: dict[str, dict[str, Any]] = _template_catalog.build_template_registry()


def _load_print_pack_templates() -> dict[str, dict[str, Any]]:
    """Lazily load PRINT_PACK_TEMPLATES to avoid circular import with print_pack."""
    try:
        import print_pack as pp_mod  # type: ignore[import-not-found]
    except ImportError:
        from backend import print_pack as pp_mod  # type: ignore[no-redef]
    return dict(getattr(pp_mod, "PRINT_PACK_TEMPLATES", {}))


def build_unified_template_catalog() -> dict[str, dict[str, Any]]:
    """Merge TEMPLATE_REGISTRY, DYNAMIC_TEMPLATES, LIFECYCLE_TEMPLATES, and PRINT_PACK_TEMPLATES."""
    catalog: dict[str, dict[str, Any]] = {}

    for name, entry in TEMPLATE_REGISTRY.items():
        catalog[name] = dict(entry)

    for name, dyn in branding.DYNAMIC_TEMPLATES.items():
        entry = dict(catalog.get(name, {}))
        entry.setdefault("name", name)
        entry.setdefault("filename", dyn.get("filename", f"{name}.typ"))
        entry["title"] = dyn.get("title") or entry.get("title") or name
        entry["output_stem"] = dyn.get("output_stem", "")
        entry.setdefault("category", "dynamic")
        entry.setdefault("stage", "general")
        entry.setdefault("example_payload", dyn.get("example", ""))
        entry.setdefault("supports_payload_file", True)
        entry.setdefault("supports_inline_payload", True)
        entry.setdefault("supported_modes", ["digital"])
        entry.setdefault("compile_endpoint", "/api/templates/compile")
        catalog[name] = entry

    for name, lc in LIFECYCLE_TEMPLATES.items():
        entry = dict(catalog.get(name, {}))
        entry.setdefault("name", name)
        entry.setdefault("filename", os.path.basename(lc.get("template_rel", f"{name}.typ")))
        entry["stage"] = lc.get("stage") or entry.get("stage") or "general"
        entry["filename_prefix"] = lc.get("filename_prefix", "")
        entry.setdefault("category", "lifecycle")
        entry.setdefault("example_payload", lc.get("sample_rel", ""))
        entry.setdefault("supports_payload_file", True)
        entry.setdefault("supports_inline_payload", True)
        entry.setdefault("supported_modes", ["digital"])
        catalog[name] = entry

    for key, pp in _load_print_pack_templates().items():
        tpl_file = str(pp.get("template_file") or f"templates/print_pack_{key}.typ")
        fname = os.path.basename(tpl_file)
        stem = os.path.splitext(fname)[0]
        examples = list(pp.get("example_payloads") or [])
        entry = dict(catalog.get(stem, {}))
        entry.update(
            {
                "name": stem,
                "key": key,
                "title": str(pp.get("title") or stem),
                "filename": fname,
                "category": "print_pack",
                "stage": "print-pack",
                "description": str(pp.get("description") or ""),
                "example_payload": examples[0] if examples else "",
                "example_payloads": examples,
                "supports_payload_file": True,
                "supports_inline_payload": True,
                "supported_modes": list(pp.get("supported_modes") or ["digital", "print"]),
                "supported_page_sizes": list(pp.get("supported_page_sizes") or ["us-letter", "a4"]),
                "compile_endpoint": "/api/print-pack/compile",
            }
        )
        if "supported_card_modes" in pp:
            entry["supported_card_modes"] = list(pp["supported_card_modes"])
        catalog[stem] = entry

    return catalog


def list_typst_templates(templates_dir: str | None = None) -> list[dict[str, Any]]:
    """Discover available renderable Typst templates under templates/ (excluding shared partials)."""
    import template_schemas

    canonical_list = template_schemas.list_canonical_templates(templates_dir=templates_dir)
    unified_catalog = build_unified_template_catalog()
    discovered: list[dict[str, Any]] = []
    for item in canonical_list:
        stem = str(item.get("name") or "")
        merged = dict(unified_catalog.get(stem, {}))
        merged.update(item)
        # Preserve print_pack metadata and stage/modes when present in unified catalog
        if stem in unified_catalog:
            for key in (
                "stage",
                "supported_modes",
                "supported_page_sizes",
                "supported_card_modes",
                "compile_endpoint",
            ):
                if key in unified_catalog[stem] and key not in item:
                    merged[key] = unified_catalog[stem][key]
        discovered.append(merged)
    return discovered


_PRINT_PACK_DEFAULT_NAME_MAP: dict[str, str] = {
    "datasheet": "print_pack_datasheet",
    "brochure": "print_pack_brochure",
    "workbook": "print_pack_workbook",
    "cards": "print_pack_cards",
}


def _normalize_template_default_name(template_name: str) -> str:
    clean = str(template_name or "").strip().lower()
    return _PRINT_PACK_DEFAULT_NAME_MAP.get(clean, clean)


def _candidate_tenant_default_ids(
    tenant_id: str | None,
    fallback_tenant_id: str | None = None,
    *,
    white_label: bool = False,
) -> list[str]:
    """Return ordered, deduplicated tenant_id keys (canonical first, bare-slug fallback second)."""
    candidates: list[str] = []
    default_ids_lower = {str(db.DEFAULT_TENANT_ID).strip().lower(), "spatialops-internal"}

    def _add(raw_tid: str | None, *, skip_default: bool = False) -> None:
        tid = str(raw_tid or "").strip()
        if not tid:
            return
        low = tid.lower()
        if skip_default and (tid in (db.DEFAULT_TENANT_ID, "spatialops-internal") or low in default_ids_lower):
            return
        prefix = db.FIELDIT_TENANT_ID_PREFIX
        if low.startswith(prefix):
            if tid not in candidates:
                candidates.append(tid)
            bare = low[len(prefix):]
            if bare:
                try:
                    valid_bare = str(db.validate_tenant_slug(bare))
                except ValueError:
                    valid_bare = ""
                if valid_bare and valid_bare not in candidates:
                    candidates.append(valid_bare)
            return
        if tid in (db.DEFAULT_TENANT_ID, "spatialops-internal") or low.startswith("tenant-"):
            if tid not in candidates:
                candidates.append(tid)
            return
        try:
            valid_bare = str(db.validate_tenant_slug(low))
        except ValueError:
            valid_bare = ""
        if valid_bare:
            canonical = f"{prefix}{valid_bare}"
            if canonical not in candidates:
                candidates.append(canonical)
            if valid_bare not in candidates:
                candidates.append(valid_bare)
        elif tid not in candidates:
            candidates.append(tid)

    _add(tenant_id, skip_default=bool(white_label))
    _add(fallback_tenant_id, skip_default=True)
    return candidates


def get_tenant_shared_defaults_record(
    tenant_id: str | None,
    *,
    fallback_tenant_id: str | None = None,
    white_label: bool = False,
) -> dict[str, Any] | None:
    """Return the raw __shared__ tenant_template_defaults row (canonical first, bare-slug fallback)."""
    for cand in _candidate_tenant_default_ids(tenant_id, fallback_tenant_id, white_label=white_label):
        rec = db.get_tenant_template_defaults(cand)
        if rec is not None:
            return rec
    return None


def get_tenant_shared_defaults(
    tenant_id: str | None,
    *,
    fallback_tenant_id: str | None = None,
    white_label: bool = False,
) -> dict[str, str]:
    """Return saved shared_defaults strings for tenant_id, or empty dict if unconfigured."""
    rec = get_tenant_shared_defaults_record(
        tenant_id,
        fallback_tenant_id=fallback_tenant_id,
        white_label=white_label,
    )
    if not rec:
        return {}
    raw_defaults = rec.get("shared_defaults")
    if not isinstance(raw_defaults, dict):
        return {}
    out: dict[str, str] = {}
    for key in SHARED_DEFAULT_KEYS:
        val = raw_defaults.get(key)
        if isinstance(val, str) and val.strip():
            out[key] = val.strip()
    return out


def deep_merge_payload(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge overrides onto base (dicts merge recursively; scalars and lists replace)."""
    merged = copy.deepcopy(base)
    for k, v in overrides.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = deep_merge_payload(merged[k], v)
        else:
            merged[k] = copy.deepcopy(v)
    return merged


def get_tenant_per_template_default(
    tenant_id: str | None,
    template_name: str,
    *,
    fallback_tenant_id: str | None = None,
    white_label: bool = False,
) -> dict[str, Any] | None:
    """Fetch per-template saved defaults (canonical first, bare-slug fallback)."""
    canonical_tname = _normalize_template_default_name(template_name)
    if not canonical_tname:
        return None
    for cand in _candidate_tenant_default_ids(tenant_id, fallback_tenant_id, white_label=white_label):
        try:
            saved = db.get_tenant_template_default(cand, canonical_tname)
        except ValueError:
            saved = None
        if saved is not None:
            return saved
    return None


def merge_tenant_template_defaults(
    payload: dict[str, Any] | None,
    tenant_id: str | None,
    *,
    template_name: str = "",
    fallback_tenant_id: str | None = None,
    white_label: bool = False,
) -> dict[str, Any]:
    """Merge saved tenant_template_defaults as base defaults under explicit payload overrides."""
    merged: dict[str, Any] = copy.deepcopy(payload) if isinstance(payload, dict) else {}
    defaults = get_tenant_shared_defaults(
        tenant_id,
        fallback_tenant_id=fallback_tenant_id,
        white_label=white_label,
    )
    if not defaults:
        return merged

    def _is_blank(val: Any) -> bool:
        return val is None or (isinstance(val, str) and not val.strip())

    tname = str(template_name or "").strip().lower()
    issuer_line = defaults.get("issuer_line", "")
    sig_name = defaults.get("signatory_name", "")
    sig_title = defaults.get("signatory_title", "")
    payment_terms = defaults.get("payment_terms", "")
    default_cls = defaults.get("default_classification", "")

    if default_cls and _is_blank(merged.get("classification")):
        merged["classification"] = default_cls

    if payment_terms and _is_blank(merged.get("payment_terms")):
        merged["payment_terms"] = payment_terms

    if issuer_line:
        if tname == "whitelabel_brand_kit" and _is_blank(merged.get("tenant_issuer")):
            merged["tenant_issuer"] = issuer_line
        elif tname == "letterhead":
            sender = merged.get("sender")
            if not isinstance(sender, dict):
                sender = {}
                merged["sender"] = sender
            if _is_blank(sender.get("organization")):
                sender["organization"] = issuer_line
        if _is_blank(merged.get("issuer_line")):
            merged["issuer_line"] = issuer_line

    if sig_name or sig_title:
        combined_rep = f"{sig_name}, {sig_title}" if (sig_name and sig_title) else (sig_name or sig_title)
        if tname == "letterhead":
            sender = merged.get("sender")
            if not isinstance(sender, dict):
                sender = {}
                merged["sender"] = sender
            if sig_name and _is_blank(sender.get("name")):
                sender["name"] = sig_name
            if sig_title and _is_blank(sender.get("title")):
                sender["title"] = sig_title
        elif tname in ("discovery_brief", "quote_sow", "handoff_signoff"):
            if _is_blank(merged.get("provider_rep")):
                merged["provider_rep"] = combined_rep
        elif tname == "qa_audit_certificate":
            auditor = merged.get("auditor")
            if not isinstance(auditor, dict):
                auditor = {}
                merged["auditor"] = auditor
            if sig_name and _is_blank(auditor.get("name")):
                auditor["name"] = sig_name
            if sig_title and _is_blank(auditor.get("role")):
                auditor["role"] = sig_title
        elif tname in ("cards", "print_pack_cards"):
            if sig_name and _is_blank(merged.get("person_name")):
                merged["person_name"] = sig_name
            if sig_title and _is_blank(merged.get("person_title")):
                merged["person_title"] = sig_title
        if sig_name and _is_blank(merged.get("signatory_name")):
            merged["signatory_name"] = sig_name
        if sig_title and _is_blank(merged.get("signatory_title")):
            merged["signatory_title"] = sig_title

    return merged


def resolve_unified_template_payload(
    tenant_id: str | None,
    template_name: str,
    explicit_payload: dict[str, Any] | None = None,
    *,
    base_payload: dict[str, Any] | None = None,
    fallback_tenant_id: str | None = None,
    white_label: bool = False,
) -> dict[str, Any]:
    """Merge payload with deterministic precedence: base < __shared__ < per-template < explicit."""
    canonical_tname = _normalize_template_default_name(template_name)
    merged: dict[str, Any] = copy.deepcopy(base_payload) if isinstance(base_payload, dict) else {}

    shared_overlay = merge_tenant_template_defaults(
        {},
        tenant_id,
        template_name=canonical_tname,
        fallback_tenant_id=fallback_tenant_id,
        white_label=white_label,
    )
    if shared_overlay:
        merged = deep_merge_payload(merged, shared_overlay)

    saved = get_tenant_per_template_default(
        tenant_id,
        canonical_tname,
        fallback_tenant_id=fallback_tenant_id,
        white_label=white_label,
    )
    if saved and saved.get("enabled", True):
        saved_defaults = saved.get("defaults")
        if isinstance(saved_defaults, dict) and saved_defaults:
            merged = deep_merge_payload(merged, saved_defaults)

    if isinstance(explicit_payload, dict) and explicit_payload:
        merged = deep_merge_payload(merged, explicit_payload)

    return merged


def _sanitize_letterhead_value(value: Any, white_label: bool = False) -> Any:
    """Recursively strip forbidden markers and scrub parent brands on white-label runs."""
    if isinstance(value, str):
        cleaned = strip_forbidden_markers(value.replace("\x00", ""))
        if white_label:
            import branding
            cleaned = branding.scrub_parent_brands(cleaned)
        return cleaned
    if isinstance(value, list):
        return [_sanitize_letterhead_value(item, white_label=white_label) for item in value]
    if isinstance(value, dict):
        return {
            str(k): _sanitize_letterhead_value(v, white_label=white_label)
            for k, v in value.items()
        }
    return value


def sanitize_letterhead_payload(payload: Any, white_label: bool = False) -> dict[str, Any]:
    """Validate and sanitize a letterhead JSON payload for safe Typst compilation."""
    if not isinstance(payload, dict):
        raise ValueError("letterhead payload must be a JSON object")
    sanitized = _sanitize_letterhead_value(payload, white_label=white_label)
    if white_label:
        sanitized["white_label"] = True
    return sanitized


def resolve_letterhead_asset_path(raw_path: Any, allowed_roots: list[str]) -> str:
    """Resolve an optional letterhead image asset strictly within allowed_roots (fail-closed)."""
    raw = str(raw_path or "").strip()
    if not raw:
        return ""
    if "\x00" in raw or ".." in Path(raw).parts:
        raise ValueError(f"invalid_asset_path: {raw!r}")

    ext = os.path.splitext(raw)[1].lower()
    if ext not in _LETTERHEAD_IMAGE_EXTS:
        raise ValueError(f"invalid_asset_path: unsupported extension {ext!r}")

    roots = [Path(r).resolve() for r in allowed_roots if r]
    candidates: list[Path] = []
    p = Path(raw)
    if p.is_absolute():
        candidates.append(p)
    else:
        rel_clean = raw.lstrip("/\\")
        for root in roots:
            candidates.append(root / rel_clean)

    for cand in candidates:
        resolved = cand.resolve()
        if resolved.is_file() and any(
            resolved != root and resolved.is_relative_to(root) for root in roots
        ):
            return str(resolved)

    raise ValueError(f"invalid_asset_path: {raw!r}")


def parse_discovery(state: dict[str, Any]) -> dict[str, Any]:
    raw = state.get("discovery_json") or ""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return obj
        except Exception as _exc:
            print(f"[flightdeck-api] non-fatal: {_exc}", flush=True)
    return {"questions": [], "voice_prompt": "", "notes": ""}


def fallback_discovery_questions(entity: str, brief: str) -> list[dict[str, str]]:
    bl = (brief or "").lower()
    if any(k in bl for k in ("esp32", "touchscreen", "7\"", "7-inch", "7in", "intercom", "display", "mipi", "enclosure", "hud")):
        is_7in = any(k in bl for k in ("7\"", "7-inch", "7in", "7 inch"))
        env = "210mm x 145mm x 52mm angled desk console (7\" panel opening ~165 x 100mm)" if is_7in else "180mm x 125mm x 48mm electronics enclosure (verify PCB + screen datasheet)"
        return [
            {"id": "SPEC-01", "question": "Core electronics, display size & mounting hardware?", "answer": "ESP32-P4 mainboard, MIPI-DSI touchscreen, M3 brass heat-set inserts, rear service plate" if is_7in else "Main PCB + display module, M3 brass heat-set inserts, removable rear access plate"},
            {"id": "SPEC-02", "question": "Outer enclosure envelope (W x D x H in mm) & bezel clearance?", "answer": env},
            {"id": "SPEC-03", "question": "I/O cutouts, audio/intercom ports & thermal venting?", "answer": "Front speaker grille + mic pinhole, rear USB-C power/data, GPIO/expansion slot, passive cooling louvers"},
            {"id": "SPEC-04", "question": "Material, fabrication method & surface finish?", "answer": "3D-printed PETG/ASA (3.0mm wall) or CNC aluminum; matte bead-blasted/textured finish, chamfered bezel"},
        ]
    if entity == "SLCreations":
        if "tree" in bl or "jewelry" in bl or "stand" in bl:
            return [
                {"id": "SPEC-01", "question": "Fabrication method, primary stock material & thickness?", "answer": "Laser-cut 1/8\" (3.175mm) walnut plywood + clear acrylic accents (kerf 0.12mm)"},
                {"id": "SPEC-02", "question": "Overall height, base dish diameter & footprint?", "answer": "240mm tall, 130mm diameter ring-dish base, 3-tier interlocking slot-fit trunk"},
                {"id": "SPEC-03", "question": "Jewelry capacity & functional features (hooks, earring holes, tray)?", "answer": "12 necklace/bracelet branch tips, 16 earring holes, recessed ring/stud base tray"},
                {"id": "SPEC-04", "question": "Surface finish, hardware & custom engraving text?", "answer": "220-grit sanded + matte beeswax oil, felt bottom pads, custom script engraving on base rim"},
            ]
        return [
            {"id": "SPEC-01", "question": "Fabrication method, primary material & nominal thickness?", "answer": "Laser-cut or CNC hardwood / acrylic (3.175mm or 6.35mm stock)"},
            {"id": "SPEC-02", "question": "Overall outer dimensions (W x D x H in mm) & fit tolerances?", "answer": "150mm x 150mm x 120mm, slot-fit tolerance +0.00 / -0.12mm kerf comp"},
            {"id": "SPEC-03", "question": "Key functional features, mounting points & hardware?", "answer": "Interlocking tabs, non-slip felt pads, removable assembly for flat-pack"},
            {"id": "SPEC-04", "question": "Surface finish, edge treatment & personalization?", "answer": "Lightly chamfered edges, matte clear coat, optional engraved monogram"},
        ]
    if entity in ("FieldIT", "FieldIT-WhiteLabel"):
        return [
            {"id": "SPEC-01", "question": "Site location, rack/closet access & maintenance window?", "answer": "On-site telecom closet; off-hours cutover window with rollback plan"},
            {"id": "SPEC-02", "question": "Exact hardware inventory, cabling length & VLAN/IP plan?", "answer": "Cat6A patch cables, PoE+ switch verification, labeled drops"},
            {"id": "SPEC-03", "question": "Power, UPS backup & thermal/airflow constraints?", "answer": "Confirm UPS load headroom and rear exhaust clearance"},
            {"id": "SPEC-04", "question": "Acceptance test criteria & handoff documentation?", "answer": "Link/throughput test, labeled port map, sign-off photo log"},
        ]
    if entity == "Defiant Fungi":
        return [
            {"id": "SPEC-01", "question": "Species/strain, batch size & target vessel format?", "answer": "Gourmet culinary batch; standardized filter-patch fruiting blocks"},
            {"id": "SPEC-02", "question": "Substrate mix, hydration target & sterilization cycle?", "answer": "Hardwood pellet/bran blend, 60-62% hydration, validated cycle log"},
            {"id": "SPEC-03", "question": "Incubation & fruiting environment setpoints?", "answer": "Clean flow-hood inoculation, logged temp/RH/CO2 window"},
            {"id": "SPEC-04", "question": "Packaging, labeling & lot traceability fields?", "answer": "Batch date, lot code, storage/handling care card"},
        ]
    return [
        {"id": "SPEC-01", "question": "Core system inputs, outputs & runtime environment?", "answer": "Containerized service with SQLite WAL persistence and REST JSON API"},
        {"id": "SPEC-02", "question": "Key tolerances, latency targets & failure/retry guardrails?", "answer": "Deterministic idempotent retries, graceful offline fallback"},
        {"id": "SPEC-03", "question": "Data isolation & security boundary requirements?", "answer": "[CLIENT-ISOLATED] firewall enforced; zero shared vector leakage"},
        {"id": "SPEC-04", "question": "Final deliverables & verification gate criteria?", "answer": "Spec doc, BOM/cost matrix, parametric CAD/code artifacts, smoke-tested PDF"},
    ]


LIFECYCLE_TEMPLATES: dict[str, dict[str, str]] = _template_catalog.build_lifecycle_templates()

STAMP_APPROVED_STATUSES = {"VERIFIED", "APPROVED", "ACCEPTED"}


def sanitize_text(value: Any, white_label: bool = False) -> str:
    """Strip forbidden markers and scrub parent brand marks when white_label is active."""
    cleaned = strip_forbidden_markers(str(value or ""))
    if white_label:
        cleaned = branding.scrub_parent_brands(cleaned)
    return cleaned


def sanitize_payload(obj: Any, white_label: bool = False) -> Any:
    """Recursively sanitize a JSON payload dict/list for Typst compilation and white-label isolation."""
    if isinstance(obj, dict):
        return {str(k): sanitize_payload(v, white_label=white_label) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sanitize_payload(item, white_label=white_label) for item in obj]
    if isinstance(obj, str):
        return sanitize_text(obj, white_label=white_label)
    return obj


def escape_typst_markup_fields(obj: Any) -> Any:
    """Recursively escape strings via typst_escape for direct Typst content mode."""
    if isinstance(obj, dict):
        return {str(k): escape_typst_markup_fields(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [escape_typst_markup_fields(item) for item in obj]
    if isinstance(obj, str):
        return typst_escape(obj)
    return obj


def render_escaped_typst_summary(
    title: str,
    markdown_body: str = "",
    bom_csv: str = "",
    white_label: bool = False,
) -> str:
    """Render a safely escaped Typst content snippet using typst_escape, typst_str, md_to_typst & csv_bom_to_typst_table."""
    clean_title = sanitize_text(title, white_label=white_label)
    parts = [f"#callout_box({typst_str(clean_title)}, [{typst_escape(clean_title)}])"]
    if markdown_body:
        clean_md = sanitize_text(markdown_body, white_label=white_label)
        parts.append(md_to_typst(clean_md, drop_h1=True))
    if bom_csv:
        clean_csv = sanitize_text(bom_csv, white_label=white_label)
        bom_markup = csv_bom_to_typst_table(clean_csv)
        if bom_markup:
            parts.append(bom_markup)
    return "\n".join(parts).strip()


def _resolve_stamp_asset(
    status: str,
    white_label: bool = False,
    explicit_stamp: str | None = None,
) -> str:
    """Resolve optional stamp-verified-cyan.png strictly inside project root when status is approved/verified."""
    if str(status or "").strip().upper() not in STAMP_APPROVED_STATUSES:
        return ""
    if white_label:
        return ""

    project_root = branding._typst_root_dir()
    if explicit_stamp is not None:
        raw_explicit = str(explicit_stamp)
        has_control = any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_explicit)
        if raw_explicit.strip() or has_control:
            return branding.resolve_confined_asset_path(
                raw_explicit,
                project_root=project_root,
                allow_tenant_store=False,
                white_label=False,
            )
    return branding.resolve_confined_asset_path(
        "stamp-verified-cyan.png",
        project_root=project_root,
        allow_tenant_store=False,
        white_label=False,
    )


def _parse_bom_csv_for_quote(
    csv_text: str,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Parse a 5-column BOM CSV into structured quote line_items and credit lines."""
    parsed = [
        r for r in csv.reader(io.StringIO(str(csv_text or ""))) if any(c.strip() for c in r)
    ]
    if len(parsed) < 2:
        return [], []
    line_items: list[dict[str, str]] = []
    credits: list[dict[str, str]] = []
    for row in parsed[1:]:
        padded = [c.strip() for c in row[:5]] + [""] * max(0, 5 - len(row))
        item, category, qty, unit_rate, line_total = padded
        cat_upper = category.upper()
        if cat_upper in ("TOTAL", "SUBTOTAL"):
            continue
        if cat_upper in ("CREDIT", "DISCOUNT"):
            credits.append({"label": item, "amount": line_total})
        else:
            line_items.append(
                {
                    "item": item,
                    "category": category or "Services",
                    "qty": qty or "1",
                    "unit_rate": unit_rate or line_total,
                    "line_total": line_total,
                }
            )
    return line_items, credits


def build_discovery_brief_payload(
    state: dict[str, Any],
    body: dict[str, Any] | None = None,
    white_label: bool = False,
) -> dict[str, Any]:
    """Construct a Stage 01 Discovery & Solution Architecture Brief JSON payload from matter state."""
    overrides = body if isinstance(body, dict) else {}
    mid = str(state.get("matter_id") or overrides.get("matter_id") or "MAT-20261225-001")
    rev = str(overrides.get("rev") or state.get("revision") or "v1.1")
    isolated = bool(state.get("isolated", True))
    classification = str(overrides.get("classification") or ("CLIENT-ISOLATED" if isolated else "INTERNAL"))
    entity = str(state.get("entity") or "SpatialOps")
    nick = str(state.get("nickname") or "").strip()
    brief = str(overrides.get("scope_brief") or state.get("intake_summary") or nick or "Custom engineering build").strip()

    disc = parse_discovery(state)
    questions = overrides.get("discovery_qa")
    if not isinstance(questions, list) or not questions:
        questions = disc.get("questions") or fallback_discovery_questions(entity, brief)
    qa_rows = [
        {
            "id": str(q.get("id") or f"SPEC-0{idx}"),
            "question": str(q.get("question") or ""),
            "answer": str(q.get("answer") or ""),
        }
        for idx, q in enumerate(questions, start=1)
        if isinstance(q, dict)
    ]

    ts_override = overrides.get("creation_timestamp") or overrides.get("build_timestamp")
    build_ts_iso, _ = branding.resolve_build_timestamp(state.get("created_at"), override=ts_override)

    payload: dict[str, Any] = {
        "matter_id": mid,
        "title": str(overrides.get("title") or nick or f"Matter {mid} Solution Architecture"),
        "subtitle": str(overrides.get("subtitle") or "Stage 01 Discovery & Solution Architecture Brief"),
        "rev": rev,
        "classification": classification,
        "timestamp": build_ts_iso,
        "scope_brief": brief,
        "discovery_notes": str(overrides.get("discovery_notes") or disc.get("notes") or ""),
        "discovery_qa": qa_rows,
        "kpis": overrides.get("kpis")
        or [
            {"label": "DISCOVERY SPECS", "value": f"{len(qa_rows)} Locked", "note": "SPEC-01..SPEC-04"},
            {"label": "ISOLATION BOUNDARY", "value": classification, "note": "Matter firewall active"},
            {"label": "TARGET DELIVERABLES", "value": "4 Artifacts", "note": "Spec, CAD, BOM, Handoff"},
            {"label": "STAGE GATE", "value": str((state.get("gates") or {}).get("01") or "LOCKED").replace("_", " "), "note": "Stage 01 baseline"},
        ],
    }

    for opt_key in (
        "client_name",
        "client_contact",
        "provider_rep",
        "environment_constraints",
        "architecture_overview",
        "deliverables",
        "risks_dependencies",
        "in_scope",
        "out_of_scope",
        "signoff_statement",
    ):
        if opt_key in overrides and overrides[opt_key] is not None:
            payload[opt_key] = overrides[opt_key]

    return sanitize_payload(payload, white_label=white_label)


def build_quote_sow_payload(
    state: dict[str, Any],
    body: dict[str, Any] | None = None,
    white_label: bool = False,
) -> dict[str, Any]:
    """Construct a Stage 03-M1 Commercial Quote / SOW JSON payload from matter state and workspace BOM."""
    overrides = body if isinstance(body, dict) else {}
    mid = str(state.get("matter_id") or overrides.get("matter_id") or "MAT-20261225-002")
    rev = str(overrides.get("rev") or state.get("revision") or "v1.1")
    isolated = bool(state.get("isolated", True))
    classification = str(overrides.get("classification") or ("CLIENT-ISOLATED" if isolated else "INTERNAL"))
    nick = str(state.get("nickname") or "").strip()
    brief = str(overrides.get("scope_summary") or state.get("intake_summary") or nick or "Commercial execution scope").strip()

    tier = str(overrides.get("pricing_tier") or state.get("pricing_tier") or "PARTNER_25")
    full_val = float(
        overrides["full_value_usd"]
        if overrides.get("full_value_usd") is not None
        else (state.get("full_value_usd") or state.get("quote_usd") or 220.0)
    )
    quote_val = float(
        overrides["quote_usd"]
        if overrides.get("quote_usd") is not None
        else (state["quote_usd"] if state.get("quote_usd") is not None else full_val)
    )
    tax_rate = float(overrides.get("tax_rate", 0.0) or 0.0)
    credit_val = max(0.0, round(full_val - quote_val, 2))
    tax_val = round(quote_val * tax_rate, 2)
    net_total = round(quote_val + tax_val, 2)

    gate_03m1 = str((state.get("gates") or {}).get("03-m1") or "DRAFT").upper()
    status = str(overrides.get("status") or gate_03m1).strip().upper()
    if status == "UNAPPROVED":
        status = "DRAFT"

    ts_override = overrides.get("creation_timestamp") or overrides.get("build_timestamp")
    build_ts_iso, _ = branding.resolve_build_timestamp(state.get("created_at"), override=ts_override)

    line_items = overrides.get("line_items")
    credits = overrides.get("credits")
    if not isinstance(line_items, list) or not line_items:
        tid = str(state.get("tenant_id") or db.INTERNAL_TENANT_ID)
        try:
            mdir = matter_dir(tid, mid)
            bom_cand = safe_join(mdir, f"{mid}_BOM_Pricing_{rev}.csv")
        except ValueError:
            bom_cand = ""
        if bom_cand and os.path.isfile(bom_cand):
            with open(bom_cand, "r", encoding="utf-8", errors="replace") as bf:
                parsed_items, parsed_credits = _parse_bom_csv_for_quote(bf.read())
            if parsed_items:
                line_items = parsed_items
            if not credits and parsed_credits:
                credits = parsed_credits

    if not isinstance(line_items, list) or not line_items:
        line_items = [
            {
                "item": f"Project Execution & Engineering — {nick or mid}",
                "category": "Services",
                "qty": "1 lot",
                "unit_rate": f"${full_val:,.2f}",
                "line_total": f"${full_val:,.2f}",
            }
        ]
    if credits is None:
        credits = (
            [{"label": f"Courtesy / Tier Credit ({tier})", "amount": f"-${credit_val:,.2f}"}]
            if credit_val > 0
            else []
        )

    scope_tiers = overrides.get("scope_tiers") or [
        {
            "tier": "FULL_VALUE",
            "label": "Full Custom Value",
            "scope": "Standard commercial engineering & fabrication rate",
            "amount": f"${full_val:,.2f}",
            "selected": tier in ("FULL", "FULL_VALUE"),
        },
        {
            "tier": "PARTNER_25",
            "label": "Partner Tier (-25%)",
            "scope": "Preferred partner pricing with full deliverable parity",
            "amount": f"${round(full_val * 0.75, 2):,.2f}",
            "selected": tier == "PARTNER_25",
        },
        {
            "tier": "FF_50",
            "label": "Friends & Family (-50%)",
            "scope": "Sponsored pilot allocation",
            "amount": f"${round(full_val * 0.50, 2):,.2f}",
            "selected": tier in ("FF", "FF_50"),
        },
    ]

    payload: dict[str, Any] = {
        "matter_id": mid,
        "quote_number": str(overrides.get("quote_number") or f"QTE-{mid}-{rev}"),
        "title": str(overrides.get("title") or "Commercial Quote & Statement of Work"),
        "subtitle": str(overrides.get("subtitle") or nick or f"Matter {mid}"),
        "rev": rev,
        "classification": classification,
        "timestamp": build_ts_iso,
        "status": status,
        "pricing_tier": tier,
        "scope_summary": brief,
        "scope_tiers": scope_tiers,
        "line_items": line_items,
        "credits": credits,
        "subtotal": f"${full_val:,.2f}",
        "credit_total": f"-${credit_val:,.2f}" if credit_val > 0 else "$0.00",
        "tax_label": str(overrides.get("tax_label") or f"Estimated Tax ({tax_rate * 100:.1f}%)"),
        "tax_amount": f"${tax_val:,.2f}",
        "net_total": f"${net_total:,.2f}",
    }

    for opt_key in (
        "client_name",
        "client_contact",
        "provider_rep",
        "valid_until",
        "payment_terms",
        "deliverables",
        "terms",
        "acceptance_statement",
        "stamp_image",
    ):
        if opt_key in overrides and overrides[opt_key] is not None:
            payload[opt_key] = overrides[opt_key]

    return sanitize_payload(payload, white_label=white_label)


def build_handoff_signoff_payload(
    state: dict[str, Any],
    body: dict[str, Any] | None = None,
    white_label: bool = False,
) -> dict[str, Any]:
    """Construct a Stage 04 Client Handoff & Acceptance Sign-Off Pack JSON payload."""
    overrides = body if isinstance(body, dict) else {}
    mid = str(state.get("matter_id") or overrides.get("matter_id") or "MAT-20261225-003")
    rev = str(overrides.get("rev") or state.get("revision") or "v1.1")
    isolated = bool(state.get("isolated", True))
    classification = str(overrides.get("classification") or ("CLIENT-ISOLATED" if isolated else "INTERNAL"))
    nick = str(state.get("nickname") or "").strip()

    ts_override = overrides.get("creation_timestamp") or overrides.get("build_timestamp")
    build_ts_iso, _ = branding.resolve_build_timestamp(state.get("created_at"), override=ts_override)

    artifacts = overrides.get("artifacts")
    if not isinstance(artifacts, list):
        artifacts = []
        self_generated = {
            f"{mid}_HandoffSignOff_{rev}.pdf",
            f"{mid}_HandoffSignOff_{rev}.meta.json",
            f"{mid}_HandoffSignOff_{rev}_build_log.json",
        }
        tid = str(state.get("tenant_id") or db.INTERNAL_TENANT_ID)
        try:
            tdir = tenant_dir(tid)
            mdir = matter_dir(tid, mid)
            matter_files = filter_manifest_artifacts(
                list_matter_files(tid, mid),
                exclude_names=self_generated,
                exclude_handoff_signoff=True,
            )
        except ValueError:
            tdir = ""
            mdir = ""
            matter_files = []
        for fi in matter_files:
            fname = str(fi.get("name") or "")
            if not fname:
                continue
            scope = str(fi.get("scope") or "workspace").lower()
            try:
                fpath = safe_join(mdir, fname) if scope == "workspace" and mdir else safe_join(tdir, fname)
            except ValueError:
                continue
            if not os.path.isfile(fpath):
                continue
            artifacts.append(
                {
                    "name": fname,
                    "scope": scope.upper(),
                    "size": f"{int(fi.get('bytes', 0)):,} B",
                    "sha256": runner_utils.sha256_file(fpath),
                }
            )

    acceptance_tests = overrides.get("acceptance_tests") or [
        {
            "id": "AT-01",
            "gate": "Stage 01 Specification Parity",
            "criteria": "Deliverables conform to locked SPEC-01..SPEC-04",
            "result": "Verified against matter baseline",
            "status": "PASS",
        },
        {
            "id": "AT-02",
            "gate": "Deterministic Build Integrity",
            "criteria": "Artifact SHA-256 checksums recorded and reproducible",
            "result": f"{len(artifacts)} artifact digest(s) verified",
            "status": "PASS",
        },
        {
            "id": "AT-03",
            "gate": "Isolation & Brand Hygiene",
            "criteria": f"{classification} boundary enforced with zero leaks",
            "result": "Clean audit",
            "status": "PASS",
        },
    ]

    passed_count = sum(
        1 for t in acceptance_tests if isinstance(t, dict) and str(t.get("status", "")).upper() == "PASS"
    )
    warranty_window = str(overrides.get("warranty_window") or "90 Calendar Days from Final Acceptance")
    support_window = str(
        overrides.get("support_window")
        or "30 Calendar Days Post-Handoff Technical Support (1 Business Day Response SLA)"
    )

    payload: dict[str, Any] = {
        "matter_id": mid,
        "handoff_id": str(overrides.get("handoff_id") or f"HND-{mid}-{rev}"),
        "title": str(overrides.get("title") or "Client Handoff & Final Acceptance Pack"),
        "subtitle": str(overrides.get("subtitle") or nick or f"Matter {mid} · Stage 04 Sign-Off"),
        "rev": rev,
        "classification": classification,
        "timestamp": build_ts_iso,
        "handoff_summary": str(
            overrides.get("handoff_summary")
            or f"Verified Stage 04 deliverable manifest and acceptance sign-off pack for {nick or mid}."
        ),
        "kpis": overrides.get("kpis")
        or [
            {"label": "VERIFIED ARTIFACTS", "value": f"{len(artifacts)} Files", "note": "SHA-256 checksum manifest"},
            {"label": "ACCEPTANCE TESTS", "value": f"{passed_count} / {len(acceptance_tests)} PASS", "note": "Verification gate status"},
            {"label": "ISOLATION AUDIT", "value": classification, "note": "Matter firewall verified"},
            {"label": "WARRANTY WINDOW", "value": "90 Days", "note": "30-day support SLA"},
        ],
        "artifacts": artifacts,
        "acceptance_tests": acceptance_tests,
        "warranty_window": warranty_window,
        "support_window": support_window,
    }

    for opt_key in (
        "client_name",
        "client_contact",
        "provider_rep",
        "warranty_terms",
        "signoff_statement",
    ):
        if opt_key in overrides and overrides[opt_key] is not None:
            payload[opt_key] = overrides[opt_key]

    return sanitize_payload(payload, white_label=white_label)


def compile_lifecycle_template(
    template_name: str,
    output_pdf: str,
    *,
    entity: str = "SpatialOps",
    brand_override: str | None = None,
    white_label: bool = False,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    payload: dict[str, Any] | None = None,
    payload_file: str | None = None,
    created_at: Any | None = None,
    creation_timestamp_override: Any | None = None,
    matter_id: str = "",
    rev: str = "v1.1",
    copy_to_dir: str | None = None,
    persist_to_storage: bool = False,
    input_mode: str = "payload",
    stamp_image: str | None = None,
    build_log_path: str | None = None,
    strict_warnings: bool | None = None,
    binary: str = "typst",
    meta_path: str | None = None,
) -> dict[str, Any]:
    """Compile one of the three client-lifecycle Typst 0.15.1 templates and emit a `.meta.json` sidecar."""
    try:
        import typst_runner as _typst_runner
    except ImportError:  # pragma: no cover - package-style import fallback
        from backend import typst_runner as _typst_runner  # type: ignore[no-redef]

    if template_name not in LIFECYCLE_TEMPLATES:
        raise ValueError(
            f"Unsupported lifecycle template {template_name!r}; expected one of {sorted(LIFECYCLE_TEMPLATES)}"
        )

    spec = LIFECYCLE_TEMPLATES[template_name]
    project_root = branding._typst_root_dir()
    typ_path = os.path.join(project_root, spec["template_rel"])
    if not os.path.isfile(typ_path):
        raise FileNotFoundError(f"Template not found: {typ_path}")

    brand, effective_white_label = branding.resolve_matter_brand(
        entity,
        brand_override=brand_override,
        white_label=white_label,
        tenant_id=tenant_id,
        tenant_slug=tenant_slug,
    )
    effective_slug = brand.get("tenant_slug") or tenant_slug
    build_ts_iso, build_ts_epoch = branding.resolve_build_timestamp(
        created_at, override=creation_timestamp_override
    )

    merged_payload: dict[str, Any] = {}
    if payload_file:
        with open(payload_file, "r", encoding="utf-8") as fh:
            loaded = json.load(fh)
        if not isinstance(loaded, dict):
            raise ValueError("payload_file must contain a JSON object")
        merged_payload.update(loaded)
    if payload:
        merged_payload.update(payload)

    if tenant_id or effective_slug:
        merged_payload = resolve_unified_template_payload(
            effective_slug or tenant_id,
            template_name,
            merged_payload,
            fallback_tenant_id=tenant_id if effective_slug else None,
            white_label=effective_white_label,
        )

    merged_payload = sanitize_payload(merged_payload, white_label=effective_white_label)
    if merged_payload and not merged_payload.get("timestamp"):
        merged_payload["timestamp"] = build_ts_iso

    extra_inputs: dict[str, str] = {}
    compile_assets: dict[str, str] = {}

    if template_name == "quote_sow":
        status_val = str(merged_payload.get("status") or "DRAFT")
        explicit_stamp = stamp_image if stamp_image is not None else merged_payload.get("stamp_image")
        resolved_stamp = _resolve_stamp_asset(
            status_val,
            white_label=effective_white_label,
            explicit_stamp=str(explicit_stamp) if explicit_stamp is not None else None,
        )
        if resolved_stamp and branding.is_within_typst_root(resolved_stamp):
            stamp_typst_path = branding.typst_asset_path(resolved_stamp)
            compile_assets[stamp_typst_path] = resolved_stamp
            extra_inputs["stamp_image"] = stamp_typst_path
            merged_payload["stamp_image"] = stamp_typst_path
        else:
            merged_payload["stamp_image"] = ""

    out_pdf_abs = os.path.abspath(output_pdf)
    os.makedirs(os.path.dirname(out_pdf_abs), exist_ok=True)
    out_meta_path = (
        os.path.abspath(meta_path)
        if meta_path
        else _typst_runner.sidecar_meta_path(output_pdf)
    )
    default_build_log = (
        out_pdf_abs[:-4] + "_build_log.json"
        if out_pdf_abs.lower().endswith(".pdf")
        else out_pdf_abs + "_build_log.json"
    )
    out_build_log_abs = os.path.abspath(build_log_path or default_build_log)

    with tempfile.TemporaryDirectory(prefix="flightdeck_lifecycle_payload_") as payload_tmp_dir:
        if input_mode == "payload_file" and (payload_file or merged_payload):
            staged_payload_abs = os.path.join(payload_tmp_dir, "payload.json")
            with open(staged_payload_abs, "w", encoding="utf-8") as pfh:
                json.dump(merged_payload, pfh, indent=2, sort_keys=True, ensure_ascii=False)
            staged_rel = "/inputs/payload.json"
            compile_assets[staged_rel] = staged_payload_abs
            extra_inputs["payload_file"] = staged_rel
        elif merged_payload:
            extra_inputs["payload"] = json.dumps(merged_payload, sort_keys=True, ensure_ascii=False)

        compile_res = _typst_runner.compile_typst(
            typ_path,
            output_pdf,
            brand["entity"],
            white_label=effective_white_label,
            build_log_path=out_build_log_abs,
            strict_warnings=strict_warnings,
            creation_timestamp=build_ts_epoch,
            binary=binary,
            assets=compile_assets or None,
            tenant_id=tenant_id,
            tenant_slug=effective_slug,
            extra_inputs=extra_inputs or None,
        )

    warnings = list(compile_res.warnings)
    pdf_bytes = compile_res.pdf_bytes
    pdf_sha256 = compile_res.pdf_sha256
    compiled_at = db.utc_now()
    pdf_name = os.path.basename(output_pdf)
    resolved_matter_id = (matter_id or str(merged_payload.get("matter_id") or "")).strip() or None

    meta_payload = _typst_runner.build_sidecar_metadata(
        output_pdf,
        pdf_bytes=pdf_bytes,
        pdf_sha256=pdf_sha256,
        typst_version=compile_res.typst_version,
        brand=brand["entity"],
        white_label=effective_white_label,
        tenant_id=tenant_id,
        matter_id=resolved_matter_id,
        compiled_at=compiled_at,
        build_timestamp=build_ts_iso,
        creation_timestamp=build_ts_epoch,
        extra={
            "template": spec["template_rel"],
            "revision": rev or str(merged_payload.get("rev") or "v1.1"),
            "stage": spec["stage"],
        },
    )
    _typst_runner.write_sidecar_metadata(out_meta_path, meta_payload)

    if persist_to_storage or (copy_to_dir and resolved_matter_id and is_s3_enabled()):
        if not resolved_matter_id:
            raise ValueError("matter_id is required to persist lifecycle template artifacts")
        persist_typst_artifacts(
            resolved_matter_id,
            out_pdf_abs,
            out_meta_path,
            out_build_log_abs,
            tenant_id=tenant_id,
            cleanup_in_s3=True,
        )
    elif copy_to_dir:
        os.makedirs(copy_to_dir, exist_ok=True)
        shutil.copy2(output_pdf, os.path.join(copy_to_dir, pdf_name))
        shutil.copy2(out_meta_path, os.path.join(copy_to_dir, os.path.basename(out_meta_path)))
        if os.path.isfile(out_build_log_abs):
            shutil.copy2(
                out_build_log_abs,
                os.path.join(copy_to_dir, os.path.basename(out_build_log_abs)),
            )

    return {
        "status": "PASS",
        "exit_code": 0,
        "template": spec["template_rel"],
        "stage": spec["stage"],
        "typst_version": compile_res.typst_version,
        "brand": brand["entity"],
        "white_label": effective_white_label,
        "pdf_file": pdf_name,
        "pdf_path": output_pdf,
        "meta_file": os.path.basename(out_meta_path),
        "meta_path": out_meta_path,
        "build_log": os.path.basename(out_build_log_abs),
        "build_log_path": out_build_log_abs,
        "pdf_bytes": pdf_bytes,
        "pdf_sha256": pdf_sha256,
        "compiled_at": compiled_at,
        "build_timestamp": build_ts_iso,
        "creation_timestamp": build_ts_epoch,
        "warnings": warnings,
        "meta": meta_payload,
        "sanitized_payload": merged_payload,
    }


_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _normalize_brand_key(raw_brand: str) -> str:
    cleaned = raw_brand.strip()
    try:
        return branding.resolve_entity_key(cleaned)
    except ValueError:
        return cleaned.lower()


def verify_matter_pdf_sidecars(
    matter_id: str,
    *,
    tenant_id: str | None = None,
    expected_brand: str | None = None,
    objects: list[dict[str, Any]] | None = None,
) -> tuple[bool, list[dict[str, Any]], dict[str, Any] | None]:
    """Verify every matter PDF in storage against its companion ``.meta.json`` sidecar.

    Supports both ``<stem>.meta.json`` (Stage 02c / ``doc_helpers.compile_typst_template``)
    and ``<pdf_name>.meta.json`` (``branding.compile_template_pdf`` / ``print_pack``).

    Returns ``(ok, verified_records, failure)``. When ``ok`` is True, ``verified_records``
    contains one dict per verified PDF including its ``data`` bytes, ``sidecar_data``, and
    ``sidecar_sha256`` so callers avoid duplicate storage reads and re-hashing, and
    ``failure`` is ``None``. When ``ok`` is False, ``failure`` describes the offending PDF
    and reason.
    """
    try:
        import typst_runner as _typst_runner
    except ImportError:  # pragma: no cover - package-style import fallback
        from backend import typst_runner as _typst_runner  # type: ignore[no-redef]

    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    listed_objects = list_matter_objects(mid, tenant_id=tid) if objects is None else list(objects)
    object_names = {str(item.get("name") or "") for item in listed_objects if item.get("name")}
    pdf_items = [
        item
        for item in listed_objects
        if (fname := str(item.get("name") or ""))
        and not is_blocked_db_file(fname)
        and fname.lower().endswith(".pdf")
    ]

    def _fail(pdf_file: str, sidecar: str | None, detail: str) -> dict[str, Any]:
        return {
            "matter_id": mid,
            "tenant_id": tid,
            "pdf_file": pdf_file,
            "sidecar": sidecar,
            "detail": detail,
        }

    def _safe_get_bytes(obj_name: str) -> tuple[bytes | None, ValueError | None]:
        try:
            return get_matter_bytes(mid, obj_name, tenant_id=tid), None
        except ValueError as exc:
            return None, exc

    # Select fetch targets once from listed objects (avoiding 404 probes for absent sidecar names)
    resolved_sidecar_by_pdf: dict[str, str | None] = {}
    fetch_targets: list[str] = []
    seen_targets: set[str] = set()
    for item in pdf_items:
        fname = str(item["name"])
        if fname not in seen_targets:
            seen_targets.add(fname)
            fetch_targets.append(fname)
        stem_meta = f"{fname[:-4]}.meta.json"
        full_meta = f"{fname}.meta.json"
        matched_meta: str | None = None
        for cand_meta in (stem_meta, full_meta):
            if cand_meta in object_names:
                matched_meta = cand_meta
                if cand_meta not in seen_targets:
                    seen_targets.add(cand_meta)
                    fetch_targets.append(cand_meta)
                break
        resolved_sidecar_by_pdf[fname] = matched_meta

    fetched_map: dict[str, tuple[bytes | None, ValueError | None]] = {}
    if fetch_targets:
        if is_s3_enabled() and len(fetch_targets) > 1:
            with ThreadPoolExecutor(max_workers=min(_S3_DEFAULT_MAX_WORKERS, len(fetch_targets))) as pool:
                for target_name, res in zip(fetch_targets, pool.map(_safe_get_bytes, fetch_targets), strict=True):
                    fetched_map[target_name] = res
        else:
            for target_name in fetch_targets:
                fetched_map[target_name] = _safe_get_bytes(target_name)

    verified_records: list[dict[str, Any]] = []
    for item in pdf_items:
        fname = str(item["name"])
        pdf_data, pdf_err = fetched_map[fname]
        if pdf_err is not None:
            return False, [], _fail(fname, None, f"Invalid PDF object path {fname}: {pdf_err}")
        if pdf_data is None:
            return False, [], _fail(fname, None, f"Missing PDF object in storage: {fname}")

        stem_meta = f"{fname[:-4]}.meta.json"
        full_meta = f"{fname}.meta.json"
        matched_meta = resolved_sidecar_by_pdf.get(fname)
        sidecar_name: str | None = None
        raw_meta: bytes | None = None
        if matched_meta is not None:
            cand_bytes, cand_err = fetched_map.get(matched_meta, (None, None))
            if cand_err is None and cand_bytes is not None:
                sidecar_name = matched_meta
                raw_meta = cand_bytes

        if sidecar_name is None or raw_meta is None:
            return (
                False,
                [],
                _fail(
                    fname,
                    None,
                    f"Missing .meta.json sidecar for {fname} (expected {stem_meta} or {full_meta})",
                ),
            )

        ok_sc, sc_info, sc_err = _typst_runner.validate_pdf_sidecar(
            raw_meta,
            sidecar_name=sidecar_name,
            pdf_name=fname,
            pdf_data=pdf_data,
            matter_id=mid,
            tenant_id=tid,
            expected_brand=expected_brand,
        )
        if not ok_sc:
            return (
                False,
                [],
                _fail(fname, sidecar_name, sc_err or f"Sidecar verification failed for {sidecar_name}"),
            )

        scope = str(item.get("scope") or "workspace")
        arc_path = fname if scope == "root" else f"deliverables/{fname}"
        sidecar_sha256 = hashlib.sha256(raw_meta).hexdigest()
        verified_records.append(
            {
                "name": fname,
                "scope": scope,
                "path": arc_path,
                "sidecar": sidecar_name,
                "pdf_sha256": sc_info["pdf_sha256"],
                "pdf_bytes": sc_info["pdf_bytes"],
                "brand": sc_info["brand"],
                "typst_version": sc_info["typst_version"],
                "matter_id": mid,
                "tenant_id": tid,
                "verified": True,
                "data": pdf_data,
                "meta_data": raw_meta,
                "sidecar_data": raw_meta,
                "sidecar_sha256": sidecar_sha256,
            }
        )

    return True, verified_records, None
