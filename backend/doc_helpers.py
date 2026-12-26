"""File-path, S3/MinIO tenant-scoped object storage, Typst escaping, Markdown/CSV rendering & discovery helpers."""
from __future__ import annotations
import csv, datetime as dt, hashlib, io, json, mimetypes, os, re, threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import db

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
_S3_CLIENT_CACHE: Dict[Tuple[str, str, str, str], Any] = {}
_VERIFIED_BUCKETS: set[Tuple[str, str]] = set()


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


def _resolve_tenant(tenant_id: Optional[str]) -> str:
    return db.validate_tenant_id(tenant_id if tenant_id is not None else db.get_current_tenant_id())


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


def matter_prefix(matter_id: str, tenant_id: Optional[str] = None) -> str:
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    return f"tenants/{tid}/matters/{mid}/"


def matter_object_key(matter_id: str, filename: str, tenant_id: Optional[str] = None) -> str:
    base = _validate_object_filename(filename)
    return matter_prefix(matter_id, tenant_id=tenant_id) + base


def lesson_object_key(matter_id: str, tenant_id: Optional[str] = None) -> str:
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    return f"tenants/{tid}/matters/{mid}/lessons/Lessons_{mid}.md"


def compiled_pdf_key(job_id: str, tenant_id: Optional[str] = None) -> str:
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
            kwargs: Dict[str, Any] = {
                "region_name": region,
                "config": Config(s3={"addressing_style": "path"}, retries={"max_attempts": 3}),
            }
            if endpoint:
                kwargs["endpoint_url"] = endpoint
            if access_key and secret_key:
                kwargs["aws_access_key_id"] = access_key
                kwargs["aws_secret_access_key"] = secret_key
            client = boto3.client("s3", **kwargs)
            _S3_CLIENT_CACHE[cache_key] = client
        return client


def ensure_s3_bucket(bucket: Optional[str] = None) -> str:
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
            create_kwargs: Dict[str, Any] = {"Bucket": bname}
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


def put_key_bytes(key: str, data: bytes, content_type: Optional[str] = None) -> Dict[str, Any]:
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


def get_key_bytes(key: str) -> Optional[bytes]:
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


def put_matter_bytes(
    matter_id: str,
    filename: str,
    data: bytes,
    *,
    tenant_id: Optional[str] = None,
    content_type: Optional[str] = None,
    scope: str = "workspace",
) -> Dict[str, Any]:
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    base = _validate_object_filename(filename)
    if is_blocked_db_file(base):
        raise ValueError(f"forbidden_file_type: {base}")
    key = matter_object_key(mid, base, tenant_id=tid)
    if is_s3_enabled():
        return put_key_bytes(key, data, content_type=content_type or _guess_content_type(base))

    # Offline unit-test mode: keep legacy flat path for default internal tenant, tenant-prefixed for others
    if tid == db.DEFAULT_TENANT_ID:
        if scope == "root":
            target_path = safe_join(db.DATA_DIR, base)
        else:
            mdir = safe_join(db.DATA_DIR, safe_slug(mid))
            os.makedirs(mdir, exist_ok=True)
            target_path = safe_join(mdir, base)
    else:
        mdir = safe_join(db.DATA_DIR, "tenants", tid, "matters", safe_slug(mid))
        os.makedirs(mdir, exist_ok=True)
        target_path = safe_join(mdir, base)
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
    tenant_id: Optional[str] = None,
    content_type: Optional[str] = None,
    scope: str = "workspace",
) -> Dict[str, Any]:
    return put_matter_bytes(
        matter_id,
        filename,
        text.encode("utf-8"),
        tenant_id=tenant_id,
        content_type=content_type or _guess_content_type(filename),
        scope=scope,
    )


def get_matter_bytes(
    matter_id: str,
    filename: str,
    *,
    tenant_id: Optional[str] = None,
) -> Optional[bytes]:
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    base = _validate_object_filename(filename)
    if is_blocked_db_file(base):
        return None
    if is_s3_enabled():
        return get_key_bytes(matter_object_key(mid, base, tenant_id=tid))

    # Offline local mode
    try:
        tdir = safe_join(db.DATA_DIR, "tenants", tid, "matters", safe_slug(mid))
        tcand = safe_join(tdir, base)
        if os.path.isfile(tcand):
            with open(tcand, "rb") as fh:
                return fh.read()
    except ValueError:
        pass

    if tid == db.DEFAULT_TENANT_ID:
        try:
            mdir = safe_join(db.DATA_DIR, safe_slug(mid))
            cand_ws = safe_join(mdir, base)
            if os.path.isfile(cand_ws):
                with open(cand_ws, "rb") as fh:
                    return fh.read()
        except ValueError:
            pass
        if matches_matter_root_file(base, mid):
            try:
                cand_root = safe_join(db.DATA_DIR, base)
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
    tenant_id: Optional[str] = None,
) -> Optional[str]:
    raw = get_matter_bytes(matter_id, filename, tenant_id=tenant_id)
    if raw is None:
        return None
    return raw.decode("utf-8", errors="replace")


def list_matter_objects(
    matter_id: str,
    *,
    tenant_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    prefix = matter_prefix(mid, tenant_id=tid)

    if is_s3_enabled():
        bucket = ensure_s3_bucket()
        client = _get_s3_client()
        results: List[Dict[str, Any]] = []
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
                    mtime = last_mod.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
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
        local_items: List[Dict[str, Any]] = []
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
                mtime = dt.datetime.fromtimestamp(st.st_mtime, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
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

    try:
        _scan(safe_join(db.DATA_DIR, "tenants", tid, "matters", safe_slug(mid)), "workspace")
    except ValueError:
        pass
    if tid == db.DEFAULT_TENANT_ID:
        try:
            _scan(safe_join(db.DATA_DIR, safe_slug(mid)), "workspace")
        except ValueError:
            pass
        if os.path.isdir(db.DATA_DIR):
            _scan(db.DATA_DIR, "root", root_filter=True)
    return results


def append_lesson(
    matter_id: str,
    entry: str,
    *,
    tenant_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Append a post-mortem FAILED_HARD entry under the tenant-scoped lessons prefix."""
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    key = lesson_object_key(mid, tenant_id=tid)
    existing = get_key_bytes(key)
    if existing is not None:
        body = existing.decode("utf-8", errors="replace") + entry
    else:
        body = f"# Post-Mortem Lessons — {mid}\n" + entry
    return put_key_bytes(key, body.encode("utf-8"), content_type="text/markdown; charset=utf-8")


def is_valid_matter_id(matter_id: Any) -> bool:
    if not isinstance(matter_id, str):
        return False
    return bool(CANONICAL_MATTER_ID_RE.fullmatch(matter_id.strip()))


def validate_matter_id(matter_id: Any) -> str:
    if not isinstance(matter_id, str):
        raise ValueError("invalid_matter_id")
    mid = matter_id.strip()
    if not CANONICAL_MATTER_ID_RE.fullmatch(mid):
        raise ValueError(f"invalid_matter_id: {mid!r}")
    return mid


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


def ensure_within_data_dir(target_path: str, base_dir: Optional[str] = None) -> str:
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


def matter_dir(matter_id: str, tenant_id: Optional[str] = None) -> str:
    """Return a local workspace path under DATA_DIR (tenant-scoped for non-default tenants or S3 mirror)."""
    tid = _resolve_tenant(tenant_id)
    mid = validate_matter_id(matter_id)
    if tid == db.DEFAULT_TENANT_ID and not is_s3_enabled():
        d = safe_join(db.DATA_DIR, safe_slug(mid))
    else:
        d = safe_join(db.DATA_DIR, "tenants", tid, "matters", safe_slug(mid))
    os.makedirs(d, exist_ok=True)
    return ensure_within_data_dir(d)


def list_matter_files(matter_id: str, tenant_id: Optional[str] = None) -> List[Dict[str, Any]]:
    return list_matter_objects(matter_id, tenant_id=tenant_id)


_TYPST_SLASH_RE = re.compile(r"(https?://)|(/{2,})")
_TYPST_LEADING_EQ_RE = re.compile(r"(?m)^([ \t]*)(=+)")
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


def _emit_fenced_code_block(lines: List[str], lang: str) -> str:
    code_arg = _typst_raw_string("\n".join(lines))
    if lang:
        return f"#raw(block: true, lang: {typst_str(lang)}, {code_arg})"
    return f"#raw(block: true, {code_arg})"


def _inline_md_to_typst(line: str) -> str:
    """Convert basic inline Markdown (**bold**, `code`) to Typst while escaping literals."""
    parts = re.split(r"(\*\*[^*]+\*\*|`[^`]+`)", line)
    out: List[str] = []
    for part in parts:
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            out.append(f"*{typst_escape(part[2:-2])}*")
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            out.append(f"#raw({_typst_raw_string(part[1:-1])})")
        else:
            out.append(typst_escape(part))
    return "".join(out)


def md_to_typst(md_text: str, drop_h1: bool = True) -> str:
    """Convert Markdown spec text into clean, styled Typst markup without raw fences."""
    lines = str(md_text or "").splitlines()
    out: List[str] = []
    skipped_h1 = False
    in_fence = False
    fence_len = 0
    fence_lang = ""
    fence_lines: List[str] = []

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
    row_items: List[str] = []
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
        f")\n"
    )


def strip_forbidden_markers(text: str) -> str:
    out = str(text or "")
    for marker in ("TODO", "PLACEHOLDER", "/content/drive/"):
        out = out.replace(marker, "")
    return out


_TEMPLATE_PARTIALS = {"brand_theme.typ"}
_LETTERHEAD_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".svg"}

TEMPLATE_REGISTRY: Dict[str, Dict[str, Any]] = {
    "letterhead": {
        "name": "letterhead",
        "filename": "letterhead.typ",
        "description": "Multi-brand executive business letterhead supporting dark masthead and clean light header styles, structured sections, callouts, tables, and signature blocks.",
        "example_payload": "templates/examples/letterhead_sample.json",
        "supports_payload_file": True,
        "supports_inline_payload": True,
        "header_styles": ["dark", "light"],
        "compile_endpoint": "/api/templates/letterhead/compile",
    },
}


def list_typst_templates(templates_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    """Discover available dynamic Typst templates under templates/ (excluding shared partials)."""
    if templates_dir is None:
        project_root = os.environ.get(
            "FLIGHTDECK_ROOT", os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
        templates_dir = os.path.join(project_root, "templates")

    discovered: List[Dict[str, Any]] = []
    if not os.path.isdir(templates_dir):
        return discovered

    for fname in sorted(os.listdir(templates_dir)):
        if not fname.endswith(".typ") or fname in _TEMPLATE_PARTIALS:
            continue
        full_path = os.path.join(templates_dir, fname)
        if not os.path.isfile(full_path):
            continue
        stem = os.path.splitext(fname)[0]
        meta = dict(
            TEMPLATE_REGISTRY.get(
                stem,
                {
                    "name": stem,
                    "filename": fname,
                    "description": f"Dynamic Typst template ({fname}).",
                    "example_payload": "",
                    "supports_payload_file": True,
                    "supports_inline_payload": True,
                },
            )
        )
        meta["path"] = f"templates/{fname}"
        discovered.append(meta)
    return discovered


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


def sanitize_letterhead_payload(payload: Any, white_label: bool = False) -> Dict[str, Any]:
    """Validate and sanitize a letterhead JSON payload for safe Typst compilation."""
    if not isinstance(payload, dict):
        raise ValueError("letterhead payload must be a JSON object")
    sanitized = _sanitize_letterhead_value(payload, white_label=white_label)
    if white_label:
        sanitized["white_label"] = True
    return sanitized


def resolve_letterhead_asset_path(raw_path: Any, allowed_roots: List[str]) -> str:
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
    candidates: List[Path] = []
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


def parse_discovery(state: Dict[str, Any]) -> Dict[str, Any]:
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


def fallback_discovery_questions(entity: str, brief: str) -> List[Dict[str, str]]:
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


