"""Regression tests for os.scandir filtering in doc_helpers.list_matter_files."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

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
    mid = "MAT-20261225-001"
    ws_dir = data_dir / mid
    ws_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))

    # Workspace files (unsorted creation order + blocked DB file + duplicate name in root)
    (ws_dir / "z_spec.md").write_text("# Z", encoding="utf-8")
    (ws_dir / "a_bom.csv").write_text("item,qty\n", encoding="utf-8")
    (ws_dir / "secret.db").write_bytes(b"sqlite")
    (ws_dir / "secret.db-wal").write_bytes(b"wal")
    (ws_dir / f"{mid}_shared.md").write_text("workspace copy", encoding="utf-8")

    # Root files (matching prefixes + duplicate of workspace + other matter + DB files)
    (data_dir / f"{mid}_shared.md").write_text("root copy", encoding="utf-8")
    (data_dir / f"{mid}_catalog_manifest.json").write_text("{}", encoding="utf-8")
    (data_dir / f"INV-{mid}_v1.1.pdf").write_bytes(b"%PDF-1.4")
    (data_dir / f"{mid}_leak.db").write_bytes(b"db")
    (data_dir / "MAT-20261225-002_other.md").write_text("other matter", encoding="utf-8")

    # In-dir symlink is allowed; escape symlink outside DATA_DIR is blocked
    in_dir_target = ws_dir / "a_bom.csv"
    os.symlink(in_dir_target, ws_dir / "m_link_inside.csv")
    outside_file = tmp_path / "outside_secret.txt"
    outside_file.write_text("secret", encoding="utf-8")
    os.symlink(outside_file, ws_dir / "b_escape_link.txt")
    os.symlink(outside_file, data_dir / f"{mid}_escape.txt")

    files = doc_helpers.list_matter_files(mid)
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
    data_dir.mkdir(parents=True, exist_ok=True)
    mid = "MAT-20261225-042"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))

    # Populate 1,000 unrelated root entries and 2 matching files
    for i in range(1000):
        (data_dir / f"MAT-20261201-{i:03d}_artifact.json").write_text("{}", encoding="utf-8")
    (data_dir / f"{mid}_report.md").write_text("# Report", encoding="utf-8")
    (data_dir / f"INV-{mid}_v1.1.pdf").write_bytes(b"%PDF")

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

    files = doc_helpers.list_matter_files(mid)
    assert [f["name"] for f in files] == [f"INV-{mid}_v1.1.pdf", f"{mid}_report.md"]
    # Only the 2 matching entries should incur is_file() + stat() (4 calls total), never all 1,002 entries
    assert stat_calls["n"] == 4
