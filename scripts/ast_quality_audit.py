"""AST-based silent exception swallow detector for Stage 05 RSI inner-quality audits."""
from __future__ import annotations

import ast
import re
import sys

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
