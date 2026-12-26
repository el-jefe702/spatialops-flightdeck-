#!/usr/bin/env python3
"""Verify tracked repository files contain no UTF-8 BOMs and parse cleanly as Python/JSON."""

from __future__ import annotations

import ast
import json
import pathlib
import subprocess
import sys

UTF8_BOM = b"\xef\xbb\xbf"


def _repo_root() -> pathlib.Path:
    output = subprocess.check_output(
        ["git", "rev-parse", "--show-toplevel"],
        text=True,
    ).strip()
    return pathlib.Path(output)


def _tracked_files(root: pathlib.Path) -> list[pathlib.Path]:
    raw = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z"])
    return [root / entry.decode("utf-8") for entry in raw.split(b"\0") if entry]


def check_paths(paths: list[pathlib.Path], root: pathlib.Path | None = None) -> list[str]:
    errors: list[str] = []
    for path in paths:
        if path.is_symlink() or not path.is_file():
            continue

        display = str(path.relative_to(root)) if root and path.is_relative_to(root) else str(path)
        raw = path.read_bytes()

        if raw.startswith(UTF8_BOM):
            errors.append(f"UTF-8 BOM detected: {display}")

        suffix = path.suffix.lower()
        if suffix == ".py":
            try:
                text = raw.decode("utf-8")
                ast.parse(text, filename=display)
            except (UnicodeDecodeError, SyntaxError) as exc:
                errors.append(f"Python ast.parse() failed for {display}: {exc}")
        elif suffix == ".json":
            try:
                text = raw.decode("utf-8")
                json.loads(text)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                errors.append(f"JSON json.loads() failed for {display}: {exc}")

    return errors


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args:
        root = None
        paths = [pathlib.Path(arg) for arg in args]
    else:
        root = _repo_root()
        paths = _tracked_files(root)

    errors = check_paths(paths, root=root)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        print(f"Encoding check failed with {len(errors)} error(s).", file=sys.stderr)
        return 1

    print(f"Encoding check passed for {len(paths)} file(s): 0 BOMs, 0 Python/JSON parse errors.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
