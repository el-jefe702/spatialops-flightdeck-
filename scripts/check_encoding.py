#!/usr/bin/env python3
"""Verify tracked repository files contain no UTF-8 BOMs, text-hygiene defects, or Python/JSON parse errors."""

from __future__ import annotations

import ast
import json
import pathlib
import re
import subprocess
import sys

UTF8_BOM = b"\xef\xbb\xbf"
HYGIENE_EXCLUDE_RE = re.compile(
    r"(?:^|/)stitch_spatialops_flightdeck_dashboard/assets/(vendor|fonts)/"
)
MERGE_CONFLICT_RE = re.compile(
    r"^(?:<{7}(?: |$)|\|{7}(?: |$)|={7}$|>{7}(?: |$))"
)


def _repo_root() -> pathlib.Path:
    output = subprocess.check_output(
        ["git", "rev-parse", "--show-toplevel"],
        text=True,
    ).strip()
    return pathlib.Path(output)


def _tracked_files(root: pathlib.Path) -> list[pathlib.Path]:
    raw = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z"])
    return [root / entry.decode("utf-8") for entry in raw.split(b"\0") if entry]


def _is_hygiene_excluded(display_posix: str) -> bool:
    return bool(HYGIENE_EXCLUDE_RE.search(display_posix))


def _check_text_hygiene(raw: bytes, text: str, display: str) -> list[str]:
    errors: list[str] = []
    if raw and not raw.endswith(b"\n"):
        errors.append(f"Missing trailing newline at EOF: {display}")

    for lineno, line in enumerate(text.splitlines(), start=1):
        if line != line.rstrip(" \t"):
            errors.append(f"Trailing whitespace detected: {display}:{lineno}")
        if MERGE_CONFLICT_RE.match(line):
            errors.append(f"Merge conflict marker detected: {display}:{lineno}")

    return errors


def check_paths(paths: list[pathlib.Path], root: pathlib.Path | None = None) -> list[str]:
    errors: list[str] = []
    for path in paths:
        if path.is_symlink() or not path.is_file():
            continue

        rel_path = path.relative_to(root) if root and path.is_relative_to(root) else path
        display = str(rel_path)
        display_posix = rel_path.as_posix()
        raw = path.read_bytes()

        if raw.startswith(UTF8_BOM):
            errors.append(f"UTF-8 BOM detected: {display}")

        suffix = path.suffix.lower()
        decoded_text: str | None = None
        if suffix == ".py":
            try:
                decoded_text = raw.decode("utf-8")
                ast.parse(decoded_text, filename=display)
            except (UnicodeDecodeError, SyntaxError) as exc:
                errors.append(f"Python ast.parse() failed for {display}: {exc}")
        elif suffix == ".json":
            try:
                decoded_text = raw.decode("utf-8")
                json.loads(decoded_text)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                errors.append(f"JSON json.loads() failed for {display}: {exc}")

        if _is_hygiene_excluded(display_posix) or b"\x00" in raw:
            continue

        if decoded_text is None:
            try:
                decoded_text = raw.decode("utf-8")
            except UnicodeDecodeError:
                # Non-UTF-8 binary asset; skip text-hygiene checks.
                continue

        errors.extend(_check_text_hygiene(raw, decoded_text, display))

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

    print(
        f"Encoding check passed for {len(paths)} file(s): "
        "0 BOMs, 0 hygiene errors, 0 Python/JSON parse errors."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
