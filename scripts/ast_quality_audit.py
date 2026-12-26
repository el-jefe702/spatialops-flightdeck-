"""AST-based silent exception swallow detector for Stage 05 RSI inner-quality audits."""
from __future__ import annotations

import ast
import sys
from typing import List, Set

_LOG_OR_REPORT_FUNC_NAMES: Set[str] = {
    "print",
    "record",
    "emit_flare",
    "log_warning",
    "log_error",
    "_trip_breaker",
}

_LOG_OR_REPORT_ATTR_NAMES: Set[str] = {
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
}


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


def _returns_diagnostic_tuple(stmt: ast.AST) -> bool:
    if not isinstance(stmt, ast.Return) or not isinstance(stmt.value, ast.Tuple):
        return False
    elts = stmt.value.elts
    if len(elts) < 2:
        return False
    return any(isinstance(e, ast.Constant) and isinstance(e.value, str) and bool(e.value.strip()) for e in elts)


class SilentSwallowVisitor(ast.NodeVisitor):
    """AST visitor flagging broad except handlers that neither re-raise nor log/surface errors."""

    def __init__(self) -> None:
        self.swallow_lines: List[int] = []
        self._active_exc_names: List[str] = []

    def _handler_surfaces_error(self, node: ast.ExceptHandler, active_names: Set[str]) -> bool:
        for sub in ast.walk(node):
            if sub is node:
                continue
            if isinstance(sub, ast.Raise):
                return True
            if isinstance(sub, ast.Call) and _is_reporting_call(sub):
                return True
            if active_names and isinstance(sub, ast.Name) and sub.id in active_names:
                return True
            if _returns_diagnostic_tuple(sub):
                return True
        return False

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self._active_exc_names.append(node.name)
        active = set(self._active_exc_names)
        if _is_broad_exception_type(node.type) and not self._handler_surfaces_error(node, active):
            self.swallow_lines.append(node.lineno)
        self.generic_visit(node)
        if node.name:
            self._active_exc_names.pop()


def count_python_silent_swallows(text: str, filename: str = "<unknown>") -> int:
    """Return the count of unlogged broad except handlers in a Python source string."""
    try:
        tree = ast.parse(text, filename=filename)
    except SyntaxError as exc:
        print(f"[flightdeck-rsi] AST parse failed for {filename}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 0
    visitor = SilentSwallowVisitor()
    visitor.visit(tree)
    return len(visitor.swallow_lines)
