"""Regression tests for doc_helpers (file listing, Typst escaping, and Markdown conversion)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.typst_container

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import db  # noqa: E402
import doc_helpers  # noqa: E402


def test_list_matter_files_ordering_dedup_exclusions_and_symlink_containment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    tenant_root = data_dir / "tenants" / "internal"
    mid = "MAT-20261225-001"
    ws_dir = tenant_root / mid
    ws_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))

    # Workspace files (unsorted creation order + blocked DB file + duplicate name in root)
    (ws_dir / "z_spec.md").write_text("# Z", encoding="utf-8")
    (ws_dir / "a_bom.csv").write_text("item,qty\n", encoding="utf-8")
    (ws_dir / "secret.db").write_bytes(b"sqlite")
    (ws_dir / "secret.db-wal").write_bytes(b"wal")
    (ws_dir / f"{mid}_shared.md").write_text("workspace copy", encoding="utf-8")

    # Root files (matching prefixes + duplicate of workspace + other matter + DB files)
    (tenant_root / f"{mid}_shared.md").write_text("root copy", encoding="utf-8")
    (tenant_root / f"{mid}_catalog_manifest.json").write_text("{}", encoding="utf-8")
    (tenant_root / f"INV-{mid}_v1.1.pdf").write_bytes(b"%PDF-1.4")
    (tenant_root / f"{mid}_leak.db").write_bytes(b"db")
    (tenant_root / "MAT-20261225-002_other.md").write_text("other matter", encoding="utf-8")

    # In-dir symlink is allowed; escape symlink outside tenant root is blocked
    in_dir_target = ws_dir / "a_bom.csv"
    os.symlink(in_dir_target, ws_dir / "m_link_inside.csv")
    outside_file = tmp_path / "outside_secret.txt"
    outside_file.write_text("secret", encoding="utf-8")
    os.symlink(outside_file, ws_dir / "b_escape_link.txt")
    os.symlink(outside_file, tenant_root / f"{mid}_escape.txt")

    files = doc_helpers.list_matter_files("internal", mid)
    names_and_scopes = [(f["name"], f["scope"]) for f in files]

    assert names_and_scopes == [
        (f"{mid}_shared.md", "workspace"),
        ("a_bom.csv", "workspace"),
        ("m_link_inside.csv", "workspace"),
        ("z_spec.md", "workspace"),
        (f"INV-{mid}_v1.1.pdf", "root"),
        (f"{mid}_catalog_manifest.json", "root"),
    ]
    by_name = {f["name"]: f for f in files}
    assert by_name["a_bom.csv"]["editable"] is True
    assert by_name[f"INV-{mid}_v1.1.pdf"]["editable"] is False
    assert all({"name", "scope", "bytes", "updated_at", "editable"} == set(f.keys()) for f in files)


def test_list_matter_files_filters_before_stat_on_large_root_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    tenant_root = data_dir / "tenants" / "internal"
    tenant_root.mkdir(parents=True, exist_ok=True)
    mid = "MAT-20261225-042"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))

    # Populate 1,000 unrelated root entries and 2 matching files
    for i in range(1000):
        (tenant_root / f"MAT-20261201-{i:03d}_artifact.json").write_text("{}", encoding="utf-8")
    (tenant_root / f"{mid}_report.md").write_text("# Report", encoding="utf-8")
    (tenant_root / f"INV-{mid}_v1.1.pdf").write_bytes(b"%PDF")

    stat_calls = {"n": 0}
    orig_scandir = os.scandir

    class _CountingEntry:
        def __init__(self, inner: os.DirEntry[str]) -> None:
            self._inner = inner
            self.name = inner.name
            self.path = inner.path

        def is_file(self, *, follow_symlinks: bool = True) -> bool:
            stat_calls["n"] += 1
            return self._inner.is_file(follow_symlinks=follow_symlinks)

        def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
            stat_calls["n"] += 1
            return self._inner.stat(follow_symlinks=follow_symlinks)

    class _CountingScandir:
        def __init__(self, path: Any) -> None:
            self._cm = orig_scandir(path)

        def __enter__(self) -> list[_CountingEntry]:
            entries = self._cm.__enter__()
            return [_CountingEntry(e) for e in entries]

        def __exit__(self, *args: Any) -> None:
            self._cm.__exit__(*args)

    monkeypatch.setattr(os, "scandir", lambda p: _CountingScandir(p))

    files = doc_helpers.list_matter_files("internal", mid)
    assert [f["name"] for f in files] == [f"INV-{mid}_v1.1.pdf", f"{mid}_report.md"]
    # Only the 2 matching entries should incur is_file() + stat() (4 calls total), never all 1,002 entries
    assert stat_calls["n"] == 4


def test_typst_escape_handles_slashes_urls_comments_tilde_and_leading_equals() -> None:
    # Consecutive slash runs outside http(s):// are escaped to prevent Typst line comments
    assert doc_helpers.typst_escape("Part A // Rev 2 // CNC milled") == r"Part A \/\/ Rev 2 \/\/ CNC milled"
    assert doc_helpers.typst_escape("Triple /// slash") == r"Triple \/\/\/ slash"

    # http:// and https:// URL prefixes are preserved
    assert doc_helpers.typst_escape("http://example.com/spec") == "http://example.com/spec"
    assert doc_helpers.typst_escape("https://example.com/spec") == "https://example.com/spec"

    # URL prefixes stay intact while subsequent non-URL // runs on the same line are escaped
    assert (
        doc_helpers.typst_escape("See https://example.com/docs // Rev 2 and http://local.test/a//b")
        == r"See https://example.com/docs \/\/ Rev 2 and http://local.test/a\/\/b"
    )

    # C-style block comments have asterisks escaped so Typst does not open a block comment
    assert doc_helpers.typst_escape("/* block comment */") == r"/\* block comment \*/"

    # Tilde is escaped so Typst renders a literal '~' instead of a non-breaking space
    assert doc_helpers.typst_escape("Gap ~0.5mm (~2%)") == r"Gap \~0.5mm (\~2%)"

    # Leading '=' runs at line starts are escaped so they do not become Typst headings
    assert doc_helpers.typst_escape("= Not a heading") == r"\= Not a heading"
    assert doc_helpers.typst_escape("== Still not a heading") == r"\=\= Still not a heading"
    assert doc_helpers.typst_escape("  = Indented equals") == r"  \= Indented equals"
    assert doc_helpers.typst_escape("Line 1\n= Line 2\n  == Line 3") == "Line 1\n\\= Line 2\n  \\=\\= Line 3"

    # Mid-line '=' and single '/' remain untouched
    assert doc_helpers.typst_escape("tolerance = 1/8\"") == 'tolerance = 1/8"'

    # Existing markup characters remain escaped
    assert doc_helpers.typst_escape(r"\#$@<>*_[]`") == r"\\\#\$\@\<\>\*\_\[\]\`"


def test_typst_escape_leading_list_and_term_markers() -> None:
    # Leading '-', '+', and '/' followed by horizontal whitespace are escaped at line starts
    assert doc_helpers.typst_escape("- Not a bullet") == r"\- Not a bullet"
    assert doc_helpers.typst_escape("+ Not a numbered item") == r"\+ Not a numbered item"
    assert doc_helpers.typst_escape("/ Term: definition") == r"\/ Term: definition"
    assert doc_helpers.typst_escape("  - Indented bullet") == r"  \- Indented bullet"
    assert doc_helpers.typst_escape("\t+ Tab-indented item") == "\t\\+ Tab-indented item"
    assert doc_helpers.typst_escape("  / Indented term: value") == r"  \/ Indented term: value"
    assert (
        doc_helpers.typst_escape("Line 1\n- Line 2\n  + Line 3\n\t/ Term: val")
        == "Line 1\n\\- Line 2\n  \\+ Line 3\n\t\\/ Term: val"
    )

    # Non-list tokens without trailing horizontal whitespace and URLs/comments remain intact
    assert doc_helpers.typst_escape("-10mm") == "-10mm"
    assert doc_helpers.typst_escape("+5V") == "+5V"
    assert doc_helpers.typst_escape("/opt/app") == "/opt/app"
    assert doc_helpers.typst_escape("https://example.com") == "https://example.com"
    assert doc_helpers.typst_escape("http://example.com/path") == "http://example.com/path"
    assert doc_helpers.typst_escape("// comment line") == r"\/\/ comment line"


def test_md_to_typst_fenced_code_blocks_and_unclosed_fence() -> None:
    md = (
        "# Spec Title\n\n"
        "## Firmware Example\n\n"
        "```python\n"
        "# not an h1 heading\n"
        "def build_path(name):\n"
        '    path = "C:\\\\builds\\\\" + name\n'
        "\n"
        '    return f"{path} // ok"\n'
        "```\n\n"
        "Plain fence:\n\n"
        "```\n"
        "  indented line\n"
        "= literal equals\n"
        "```\n"
    )
    rendered = doc_helpers.md_to_typst(md, drop_h1=True)

    # H1 dropped, H2 preserved
    assert "Spec Title" not in rendered
    assert "Firmware Example" in rendered

    # Python fenced code block emitted as #raw(block: true, lang: "python", ...) with preserved indentation/blank lines
    assert (
        '#raw(block: true, lang: "python", '
        '"# not an h1 heading\\ndef build_path(name):\\n'
        '    path = \\"C:\\\\\\\\builds\\\\\\\\\\" + name\\n\\n'
        '    return f\\"{path} // ok\\"")'
    ) in rendered

    # Plain fenced code block emitted without lang argument
    assert '#raw(block: true, "  indented line\\n= literal equals")' in rendered

    # Triple backticks must never leak into _inline_md_to_typst
    assert '#raw("`")' not in rendered


def test_md_to_typst_flushes_unclosed_fence_and_supports_longer_fences() -> None:
    md_unclosed = (
        "Intro text\n\n"
        "```bash\n"
        'echo "hello"\n'
        "  # trailing line\n"
    )
    rendered_unclosed = doc_helpers.md_to_typst(md_unclosed, drop_h1=True)
    assert "Intro text" in rendered_unclosed
    assert '#raw(block: true, lang: "bash", "echo \\"hello\\"\\n  # trailing line")' in rendered_unclosed

    md_nested = (
        "````markdown\n"
        "```python\n"
        "x = 1\n"
        "```\n"
        "````\n"
    )
    rendered_nested = doc_helpers.md_to_typst(md_nested, drop_h1=True)
    assert '#raw(block: true, lang: "markdown", "```python\\nx = 1\\n```")' in rendered_nested


def test_md_to_typst_preserves_existing_markdown_constructs() -> None:
    md = (
        "# Top Heading\n\n"
        "## Section Two\n"
        "### Subsection Three\n"
        "- Bullet with **bold** and `inline \"code\"`\n"
        "  - Nested bullet with Gap ~0.5mm\n"
        "1. First numbered item // Rev 2\n"
        "2. Second item at https://example.com // note\n"
        "= Not a heading\n"
        "/* keep block comment text */\n"
    )
    rendered = doc_helpers.md_to_typst(md, drop_h1=True)
    assert "Top Heading" not in rendered
    assert "[Section Two]" in rendered
    assert "[Subsection Three]" in rendered
    assert any(
        line.startswith("- ") and 'Bullet with #strong[bold] and #raw("inline \\"code\\"")' in line
        for line in rendered.splitlines()
    )
    assert any(
        line.startswith("  - ") and r"Nested bullet with Gap \~0.5mm" in line
        for line in rendered.splitlines()
    )
    assert r"+ First numbered item \/\/ Rev 2" in rendered
    assert r"+ Second item at https://example.com \/\/ note" in rendered
    assert r"\= Not a heading" in rendered
    assert r"/\* keep block comment text \*/" in rendered

    rendered_with_h1 = doc_helpers.md_to_typst("# Top Heading\nBody", drop_h1=False)
    assert "[Top Heading]" in rendered_with_h1

    # Intraword bold uses #strong[...] while single '*' and '_' stay escaped literals
    intraword = doc_helpers.md_to_typst(
        "Clearance **10**mm at **24**V, Prefix **bold**suffix, keep *star* and _under_",
        drop_h1=True,
    )
    assert intraword == (
        r"Clearance #strong[10]mm at #strong[24]V, Prefix #strong[bold]suffix, keep \*star\* and \_under\_"
    )


@pytest.mark.skipif(shutil.which("typst") is None, reason="typst CLI not installed")
def test_typst_cli_compiles_escaped_and_fenced_markdown(tmp_path: Path) -> None:
    md = (
        "# Stage 02c Spec\n\n"
        "## Fabrication Notes\n\n"
        "Part A // Rev 2 // CNC milled\n\n"
        "Clearance **10**mm at **24**V and Prefix **bold**suffix\n\n"
        "= Not a heading\n\n"
        "+ Leading plus plain text\n\n"
        "/ Term: plain text definition\n\n"
        "- Intentional bullet with **10**mm\n"
        "1. Intentional numbered item with **24**V\n\n"
        "Gap ~0.5mm, /* tolerance check */, see https://example.com/spec // ref\n\n"
        "```python\n"
        "def verify():\n"
        '    return "ok\\n"\n'
        "```\n\n"
        "```text\n"
        "unclosed trailing block\n"
    )
    body = doc_helpers.md_to_typst(md, drop_h1=True)
    title_line = doc_helpers.typst_escape(
        "Part A // Rev 2 ~0.5mm\n"
        "= Not a heading\n"
        "- Leading dash plain text\n"
        "  + Indented plus plain text\n"
        "/ Leading term: plain text\n"
        "-10mm +5V /opt/app https://example.com"
    )
    typ_file = tmp_path / "verify.typ"
    pdf_file = tmp_path / "verify.pdf"
    typ_file.write_text(
        '#let heading_stack = ("DejaVu Sans", "Libertinus Serif")\n'
        '#let brand_panel = rgb("#0F172A")\n'
        '#let border_subtle = rgb("#CBD5E1")\n\n'
        f"{title_line}\n\n"
        f"{body}\n",
        encoding="utf-8",
    )

    proc = subprocess.run(
        ["typst", "compile", str(typ_file), str(pdf_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"typst compile failed: {proc.stderr}"
    assert pdf_file.is_file() and pdf_file.stat().st_size > 0


def test_filter_manifest_artifacts_case_insensitive_and_preserves_list_matter_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    assert doc_helpers.VOLATILE_SIDECAR_SUFFIXES == (
        ".meta.json",
        "_build_log.json",
        "_gmail_draft.json",
    )

    assert doc_helpers.is_volatile_sidecar("MAT-20261227-901_Deliverable_v1.1.META.JSON") is True
    assert doc_helpers.is_volatile_sidecar("MAT-20261227-901_Deliverable_v1.1_Build_Log.JSON") is True
    assert doc_helpers.is_volatile_sidecar("INV-MAT-20261227-901_v1.1_GMAIL_DRAFT.json") is True
    assert doc_helpers.is_volatile_sidecar("MAT-20261227-901_Deliverable_v1.1.pdf") is False
    assert doc_helpers.is_volatile_sidecar("MAT-20261227-901_catalog_manifest.json") is False
    assert doc_helpers.is_volatile_sidecar("") is False

    mid = "MAT-20261227-901"
    rev = "v1.1"
    sample_entries = [
        {"name": f"{mid}_Spec_{rev}.md", "scope": "workspace", "bytes": 120},
        {"name": f"{mid}_BOM_Pricing_{rev}.csv", "scope": "workspace", "bytes": 240},
        {"name": f"{mid}_LaserLayout_{rev}.svg", "scope": "workspace", "bytes": 360},
        {"name": f"{mid}_Deliverable_{rev}.pdf", "scope": "workspace", "bytes": 480},
        {"name": f"{mid}_Deliverable_{rev}.typ", "scope": "root", "bytes": 500},
        {"name": f"{mid}_Deliverable_{rev}.meta.json", "scope": "workspace", "bytes": 90},
        {"name": f"{mid}_Deliverable_{rev}.META.JSON", "scope": "root", "bytes": 91},
        {"name": f"{mid}_Deliverable_{rev}_build_log.json", "scope": "workspace", "bytes": 80},
        {"name": f"{mid}_Deliverable_{rev}_Build_Log.JSON", "scope": "workspace", "bytes": 81},
        {"name": f"INV-{mid}_{rev}.pdf", "scope": "root", "bytes": 600},
        {"name": f"inv-{mid}_{rev}.typ", "scope": "root", "bytes": 610},
        {"name": f"INV-{mid}_{rev}_GMAIL_DRAFT.JSON", "scope": "root", "bytes": 70},
        {"name": f"{mid}_HandoffSignOff_{rev}.pdf", "scope": "root", "bytes": 700},
        {"name": f"{mid}_handoffsignoff_{rev}.PDF", "scope": "root", "bytes": 701},
        {"name": f"{mid}_HandoffSignOff_{rev}.meta.json", "scope": "root", "bytes": 71},
        {"name": "", "scope": "workspace", "bytes": 0},
    ]

    # Stage 02c mode: excludes self-generated, volatile sidecars, INV-*, and HandoffSignOff
    stage02c_filtered = doc_helpers.filter_manifest_artifacts(
        sample_entries,
        exclude_names={f"{mid}_Deliverable_{rev}.pdf", f"{mid}_Deliverable_{rev}.typ"},
        exclude_invoices=True,
        exclude_handoff_signoff=True,
    )
    assert [fi["name"] for fi in stage02c_filtered] == [
        f"{mid}_Spec_{rev}.md",
        f"{mid}_BOM_Pricing_{rev}.csv",
        f"{mid}_LaserLayout_{rev}.svg",
    ]

    # Stage 04 mode: excludes HandoffSignOff and volatile sidecars while keeping deliverables and invoices
    stage04_filtered = doc_helpers.filter_manifest_artifacts(
        sample_entries,
        exclude_names={f"{mid}_HandoffSignOff_{rev}.pdf", f"{mid}_HandoffSignOff_{rev}.meta.json"},
        exclude_handoff_signoff=True,
    )
    assert [fi["name"] for fi in stage04_filtered] == [
        f"{mid}_Spec_{rev}.md",
        f"{mid}_BOM_Pricing_{rev}.csv",
        f"{mid}_LaserLayout_{rev}.svg",
        f"{mid}_Deliverable_{rev}.pdf",
        f"{mid}_Deliverable_{rev}.typ",
        f"INV-{mid}_{rev}.pdf",
        f"inv-{mid}_{rev}.typ",
    ]

    # list_matter_files itself remains unfiltered for operator file browsers
    data_dir = tmp_path / "data"
    tenant_root = data_dir / "tenants" / "internal"
    ws_dir = tenant_root / mid
    ws_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    (ws_dir / f"{mid}_Spec_{rev}.md").write_text("# Spec\n", encoding="utf-8")
    (ws_dir / f"{mid}_Deliverable_{rev}_build_log.json").write_text("{}", encoding="utf-8")
    (tenant_root / f"{mid}_Deliverable_{rev}.meta.json").write_text("{}", encoding="utf-8")
    (tenant_root / f"INV-{mid}_{rev}_gmail_draft.json").write_text("{}", encoding="utf-8")

    raw_names = {fi["name"] for fi in doc_helpers.list_matter_files("internal", mid)}
    assert {
        f"{mid}_Spec_{rev}.md",
        f"{mid}_Deliverable_{rev}_build_log.json",
        f"{mid}_Deliverable_{rev}.meta.json",
        f"INV-{mid}_{rev}_gmail_draft.json",
    }.issubset(raw_names)


def _install_fake_botocore(monkeypatch: pytest.MonkeyPatch) -> None:
    import types

    if "botocore" not in sys.modules:
        botocore_mod = types.ModuleType("botocore")
        botocore_exc_mod = types.ModuleType("botocore.exceptions")

        class _FakeClientError(Exception):
            def __init__(self, code: str = "404") -> None:
                super().__init__(code)
                self.response = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": 404}}

        botocore_exc_mod.ClientError = _FakeClientError
        botocore_mod.exceptions = botocore_exc_mod
        monkeypatch.setitem(sys.modules, "botocore", botocore_mod)
        monkeypatch.setitem(sys.modules, "botocore.exceptions", botocore_exc_mod)


def test_put_matter_batch_and_persist_typst_artifacts_run_concurrently_in_s3_mode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import hashlib
    import threading
    import time

    _install_fake_botocore(monkeypatch)
    doc_helpers.reset_storage_cache()
    monkeypatch.setenv("S3_BUCKET", "flightdeck-batch-test")
    monkeypatch.setenv("S3_ENDPOINT_URL", "http://minio:9000")

    head_bucket_calls = 0
    head_lock = threading.Lock()

    class _CountingHeadClient:
        def head_bucket(self, Bucket: str) -> dict[str, Any]:
            nonlocal head_bucket_calls
            with head_lock:
                head_bucket_calls += 1
            return {}

    monkeypatch.setattr(doc_helpers, "_get_s3_client", lambda: _CountingHeadClient())

    sleep_s = 0.08
    state_lock = threading.Lock()
    in_flight = 0
    max_in_flight = 0
    stored: dict[str, tuple[bytes, str | None]] = {}

    def _slow_put_key_bytes(key: str, data: bytes, content_type: str | None = None) -> dict[str, Any]:
        nonlocal in_flight, max_in_flight
        with state_lock:
            in_flight += 1
            if in_flight > max_in_flight:
                max_in_flight = in_flight
        try:
            time.sleep(sleep_s)
            with state_lock:
                stored[key] = (bytes(data), content_type)
            return {
                "storage": "s3",
                "bucket": "flightdeck-batch-test",
                "key": key,
                "uri": f"s3://flightdeck-batch-test/{key}",
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        finally:
            with state_lock:
                in_flight -= 1

    monkeypatch.setattr(doc_helpers, "put_key_bytes", _slow_put_key_bytes)

    tid = "tenant-parallel"
    mid = "MAT-20261230-201"
    uploads = [
        {"filename": f"{mid}_Doc.pdf", "data": b"%PDF-1.7\nbody\n", "content_type": "application/pdf"},
        {"filename": f"{mid}_Doc.meta.json", "text": '{"ok": true}', "content_type": "application/json; charset=utf-8"},
        {"filename": f"{mid}_Doc_build_log.json", "text": '{"warnings": []}', "content_type": "application/json; charset=utf-8"},
        {"filename": f"{mid}_Draft.json", "text": '{"mode": "PLAIN_TEXT"}', "content_type": "application/json; charset=utf-8"},
    ]

    t0 = time.perf_counter()
    results = doc_helpers.put_matter_batch(mid, uploads, tenant_id=tid)
    elapsed = time.perf_counter() - t0

    # Cold-cache bucket verification must happen exactly once before worker submission
    assert head_bucket_calls == 1
    # 4 uploads with 80ms simulated RTT must complete near 1 RTT, failing if executed serially (>= 320ms)
    assert elapsed < sleep_s * 2.5, f"Expected parallel upload (~{sleep_s:.2f}s), took {elapsed:.3f}s"
    assert max_in_flight >= 2, f"Expected concurrent S3 PUTs, saw max_in_flight={max_in_flight}"

    # Verify exact input ordering and required metadata fields
    assert len(results) == 4
    expected_keys = [doc_helpers.matter_object_key(mid, u["filename"], tenant_id=tid) for u in uploads]
    assert [r["key"] for r in results] == expected_keys
    for res, expected_key in zip(results, expected_keys, strict=True):
        assert set(res.keys()) == {"storage", "bucket", "key", "uri", "bytes", "sha256"}
        assert res["storage"] == "s3"
        assert res["bucket"] == "flightdeck-batch-test"
        assert res["uri"] == f"s3://flightdeck-batch-test/{expected_key}"
        assert expected_key in stored

    # Verify persist_typst_artifacts also executes its 3 uploads concurrently and cleans up on success
    in_flight = 0
    max_in_flight = 0
    pdf_path = tmp_path / f"{mid}_Brief_v1.1.pdf"
    meta_path = tmp_path / f"{mid}_Brief_v1.1.meta.json"
    log_path = tmp_path / f"{mid}_Brief_v1.1_build_log.json"
    pdf_path.write_bytes(b"%PDF-1.7\nbrief\n")
    meta_path.write_text('{"pdf_bytes": 15}', encoding="utf-8")
    log_path.write_text('{"warnings": []}', encoding="utf-8")

    t1 = time.perf_counter()
    persisted = doc_helpers.persist_typst_artifacts(
        mid,
        str(pdf_path),
        meta_path=str(meta_path),
        build_log_path=str(log_path),
        tenant_id=tid,
        cleanup_in_s3=True,
    )
    elapsed_persist = time.perf_counter() - t1

    assert elapsed_persist < sleep_s * 2.2, f"persist_typst_artifacts ran serially ({elapsed_persist:.3f}s)"
    assert max_in_flight >= 2
    assert persisted["storage"] == "s3"
    assert persisted["pdf"]["key"].endswith(f"{mid}_Brief_v1.1.pdf")
    assert persisted["meta"]["key"].endswith(f"{mid}_Brief_v1.1.meta.json")
    assert persisted["build_log"]["key"].endswith(f"{mid}_Brief_v1.1_build_log.json")
    assert not pdf_path.exists()
    assert not meta_path.exists()
    assert not log_path.exists()


def test_put_matter_batch_validates_all_items_up_front_before_any_io(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    doc_helpers.reset_storage_cache()
    monkeypatch.setenv("S3_BUCKET", "flightdeck-validate-test")
    called: list[str] = []

    def _unexpected_put(*args: Any, **kwargs: Any) -> dict[str, Any]:
        called.append(str(args))
        raise AssertionError("put_matter_bytes must not be called when validation fails")

    monkeypatch.setattr(doc_helpers, "put_matter_bytes", _unexpected_put)
    monkeypatch.setattr(doc_helpers, "ensure_s3_bucket", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("ensure_s3_bucket should not run")))

    mid = "MAT-20261230-202"
    with pytest.raises(ValueError, match="invalid_filename"):
        doc_helpers.put_matter_batch(
            mid,
            [
                {"filename": "valid.txt", "text": "ok"},
                {"filename": "../escape.txt", "text": "bad"},
            ],
            tenant_id="internal",
        )
    with pytest.raises(ValueError, match="forbidden_file_type"):
        doc_helpers.put_matter_batch(
            mid,
            [
                {"filename": "valid.txt", "text": "ok"},
                {"filename": "leak.sqlite3", "data": b"db"},
            ],
            tenant_id="internal",
        )
    assert called == []


def test_persist_typst_artifacts_failure_propagates_and_preserves_temp_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import hashlib

    _install_fake_botocore(monkeypatch)
    doc_helpers.reset_storage_cache()
    monkeypatch.setenv("S3_BUCKET", "flightdeck-fail-test")
    monkeypatch.setenv("S3_ENDPOINT_URL", "http://minio:9000")

    class _OkHeadClient:
        def head_bucket(self, Bucket: str) -> dict[str, Any]:
            return {}

    monkeypatch.setattr(doc_helpers, "_get_s3_client", lambda: _OkHeadClient())

    def _failing_put_key_bytes(key: str, data: bytes, content_type: str | None = None) -> dict[str, Any]:
        if key.endswith(".meta.json"):
            raise RuntimeError("simulated S3 PUT failure for sidecar")
        return {
            "storage": "s3",
            "bucket": "flightdeck-fail-test",
            "key": key,
            "uri": f"s3://flightdeck-fail-test/{key}",
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }

    monkeypatch.setattr(doc_helpers, "put_key_bytes", _failing_put_key_bytes)

    mid = "MAT-20261230-203"
    pdf_path = tmp_path / f"{mid}_Fail_v1.1.pdf"
    meta_path = tmp_path / f"{mid}_Fail_v1.1.meta.json"
    log_path = tmp_path / f"{mid}_Fail_v1.1_build_log.json"
    pdf_path.write_bytes(b"%PDF-1.7\nkeep\n")
    meta_path.write_text('{"keep": true}', encoding="utf-8")
    log_path.write_text('{"warnings": []}', encoding="utf-8")

    with pytest.raises(RuntimeError, match="simulated S3 PUT failure for sidecar"):
        doc_helpers.persist_typst_artifacts(
            mid,
            str(pdf_path),
            meta_path=str(meta_path),
            build_log_path=str(log_path),
            tenant_id="internal",
            cleanup_in_s3=True,
        )

    # All temporary local files must remain intact when any upload in the batch fails
    assert pdf_path.is_file()
    assert meta_path.is_file()
    assert log_path.is_file()


def test_put_matter_batch_local_mode_writes_sequentially_without_thread_pool(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    doc_helpers.reset_storage_cache()
    monkeypatch.delenv("S3_BUCKET", raising=False)
    monkeypatch.delenv("FLIGHTDECK_S3_BUCKET", raising=False)
    data_dir = tmp_path / "data"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))

    def _forbid_pool(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("ThreadPoolExecutor must not be used in local mode")

    monkeypatch.setattr(doc_helpers, "ThreadPoolExecutor", _forbid_pool)

    tid = "internal"
    mid = "MAT-20261230-204"
    results = doc_helpers.put_matter_batch(
        mid,
        [
            {
                "filename": f"{mid}_Out.pdf",
                "data": b"%PDF-1.7\nlocal\n",
                "content_type": "application/pdf",
                "scope": "root",
                "local_scopes": ("root", "workspace"),
            },
            {
                "filename": f"{mid}_Out_build_log.json",
                "text": '{"warnings": []}',
                "content_type": "application/json; charset=utf-8",
                "scope": "workspace",
            },
        ],
        tenant_id=tid,
    )

    tdir = data_dir / "tenants" / tid
    mdir = tdir / mid
    assert len(results) == 2
    assert results[0]["storage"] == "local"
    assert results[0]["uri"] == str(tdir / f"{mid}_Out.pdf")
    assert (tdir / f"{mid}_Out.pdf").read_bytes() == b"%PDF-1.7\nlocal\n"
    assert (mdir / f"{mid}_Out.pdf").read_bytes() == b"%PDF-1.7\nlocal\n"
    assert (mdir / f"{mid}_Out_build_log.json").read_text(encoding="utf-8") == '{"warnings": []}'
    assert not (tdir / f"{mid}_Out_build_log.json").exists()
