"""AST-based silent exception swallow detector for Stage 05 RSI inner-quality audits."""
from __future__ import annotations

import argparse
import ast
import os
import pathlib
import re
import sys
from collections.abc import Sequence

_LOG_OR_REPORT_FUNC_NAMES: set[str] = {
    "print",
    "record",
    "emit_flare",
    "log_warning",
    "log_error",
    "_trip_breaker",
    "trip_ollama_circuit_breaker",
}

_LOG_OR_REPORT_ATTR_NAMES: set[str] = {
    "debug",
    "info",
    "warning",
    "warn",
    "error",
    "exception",
    "critical",
    "log",
    "write",
    "send_error",
    "_send_json",
    "trip_ollama_circuit_breaker",
}

_JS_COMMENT_OR_WS = r"(?://[^\n]*|/\*[\s\S]*?\*/|\s)*"
_JS_EMPTY_BLOCK = r"\{\s*" + _JS_COMMENT_OR_WS + r"\}"
_JS_SILENT_CATCH_RE = re.compile(
    r"(?:"
    r"(?<!\.)\bcatch\s*(?:\([^)]*\))?\s*" + _JS_EMPTY_BLOCK
    + r"|\.\s*catch\s*\(\s*(?:"
    r"(?:async\s+)?function(?:\s+[A-Za-z_$][\w$]*)?\s*\([^)]*\)\s*" + _JS_EMPTY_BLOCK
    + r"|(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>\s*" + _JS_EMPTY_BLOCK
    + r")\s*\)"
    r")"
)


def _is_broad_exception_type(exc_type: ast.expr | None) -> bool:
    if exc_type is None:
        return True
    if isinstance(exc_type, ast.Name):
        return exc_type.id in {"Exception", "BaseException"}
    if isinstance(exc_type, ast.Attribute):
        return exc_type.attr in {"Exception", "BaseException"}
    if isinstance(exc_type, ast.Tuple):
        return any(_is_broad_exception_type(elt) for elt in exc_type.elts)
    return False


def _is_reporting_call(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id in _LOG_OR_REPORT_FUNC_NAMES
    if isinstance(func, ast.Attribute):
        if func.attr in _LOG_OR_REPORT_ATTR_NAMES:
            return True
        if func.attr == "append" and isinstance(func.value, ast.Name) and "flare" in func.value.id.lower():
            return True
    return False


def _is_broad_suppress_call(expr: ast.expr) -> bool:
    if not isinstance(expr, ast.Call):
        return False
    func = expr.func
    is_suppress = (
        (isinstance(func, ast.Name) and func.id == "suppress")
        or (isinstance(func, ast.Attribute) and func.attr == "suppress")
    )
    if not is_suppress:
        return False
    return any(_is_broad_exception_type(arg) for arg in expr.args)


class SilentSwallowVisitor(ast.NodeVisitor):
    """AST visitor flagging broad except handlers and contextlib.suppress that silence errors."""

    def __init__(self) -> None:
        self.swallow_lines: list[int] = []

    def _handler_surfaces_error(self, node: ast.ExceptHandler) -> bool:
        for sub in ast.walk(node):
            if sub is node:
                continue
            if isinstance(sub, ast.Raise):
                return True
            if isinstance(sub, ast.Call) and _is_reporting_call(sub):
                return True
        return False

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if _is_broad_exception_type(node.type) and not self._handler_surfaces_error(node):
            self.swallow_lines.append(node.lineno)
        self.generic_visit(node)

    def _visit_with_items(self, node: ast.With | ast.AsyncWith) -> None:
        for item in node.items:
            if _is_broad_suppress_call(item.context_expr):
                self.swallow_lines.append(item.context_expr.lineno)
        self.generic_visit(node)

    def visit_With(self, node: ast.With) -> None:
        self._visit_with_items(node)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        self._visit_with_items(node)


def count_python_silent_swallows(text: str, filename: str = "<unknown>") -> int:
    """Return the count of unlogged broad except/suppress handlers in a Python source string.

    Raises SyntaxError if the source cannot be parsed.
    """
    try:
        tree = ast.parse(text, filename=filename)
    except SyntaxError as exc:
        print(f"[flightdeck-rsi] AST parse failed for {filename}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        raise
    visitor = SilentSwallowVisitor()
    visitor.visit(tree)
    return len(visitor.swallow_lines)


def count_js_silent_catches(text: str) -> int:
    """Return the count of empty/comment-only JS catch blocks and Promise .catch() callbacks."""
    return len(_JS_SILENT_CATCH_RE.findall(text))


def _default_repo_root() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parents[1]


def _discover_python_targets(root_dir: pathlib.Path) -> list[pathlib.Path]:
    """Recursively discover Python files under root_dir, excluding __pycache__ directories."""
    found: list[pathlib.Path] = []
    if not root_dir.is_dir():
        return found
    for dirpath, dirnames, filenames in os.walk(root_dir):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for fname in sorted(filenames):
            if fname.endswith(".py"):
                found.append(pathlib.Path(dirpath) / fname)
    return sorted(found)


def discover_audit_targets(repo_root: pathlib.Path) -> list[pathlib.Path]:
    """Discover canonical Python and JS audit targets under repo_root."""
    assets_dir = repo_root / "stitch_spatialops_flightdeck_dashboard" / "assets"
    js_targets = sorted(assets_dir.glob("flightdeck-*.js")) if assets_dir.is_dir() else []
    candidates = [
        *_discover_python_targets(repo_root / "backend"),
        *_discover_python_targets(repo_root / "scripts"),
        *js_targets,
    ]
    targets: list[pathlib.Path] = []
    seen: set[str] = set()
    for path in candidates:
        norm = os.path.normpath(str(path))
        if norm not in seen:
            seen.add(norm)
            targets.append(path)
    return targets


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Audit canonical Python and JS targets for silent exception swallows.",
    )
    parser.add_argument(
        "--repo-root",
        type=pathlib.Path,
        default=None,
        help="Optional path to the repository root (defaults to parent of scripts/).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve() if args.repo_root is not None else _default_repo_root()

    targets = discover_audit_targets(repo_root)
    findings: list[str] = []
    errors: list[str] = []
    total_swallows = 0

    for target in targets:
        try:
            rel_path = target.relative_to(repo_root).as_posix()
        except ValueError:
            rel_path = target.as_posix()

        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            errors.append(f"AST quality audit error: {rel_path}: {type(exc).__name__}: {exc}")
            continue

        if target.suffix == ".py":
            try:
                count = count_python_silent_swallows(text, rel_path)
            except SyntaxError as exc:
                errors.append(f"AST quality audit error: {rel_path}: {type(exc).__name__}: {exc}")
                continue
        else:
            count = count_js_silent_catches(text)

        if count > 0:
            total_swallows += count
            findings.append(
                f"AST quality audit failed: {rel_path} has {count} silent exception swallow(s)"
            )

    if findings or errors:
        for line in [*findings, *errors]:
            print(line, file=sys.stderr)
        print(
            f"AST quality audit summary: {total_swallows} silent swallow(s), "
            f"{len(errors)} error(s) across {len(targets)} file(s)",
            file=sys.stderr,
        )
        return 1

    print(f"OK: AST quality audit passed ({len(targets)} files audited, 0 silent swallows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
