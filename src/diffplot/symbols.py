"""Deterministic discovery of the symbols (classes, functions, methods) in a module,
plus parsing of the ``path::Symbol`` manifest selector.

Discovery uses the stdlib :mod:`ast`, so the agent never has to enumerate anything for a
file that exists on disk — it only names the symbols whose status changes.
"""
from __future__ import annotations

import ast
from pathlib import Path

from . import model


class SymbolParseError(Exception):
    """Raised when a module cannot be parsed to discover its symbols."""


def _func_kind(node: ast.AST) -> bool:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))


def discover(root: Path, rel_path: str) -> tuple[model.Symbol, ...]:
    """Return the module's top-level functions/classes and one level of methods.

    Every returned symbol has ``status == present``. Ordered by ``qualname``.
    Raises :class:`SymbolParseError` if the file is not valid Python.
    """
    path = Path(root) / rel_path
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise SymbolParseError(f"cannot parse '{rel_path}': {exc}") from exc

    found: list[model.Symbol] = []
    for node in tree.body:
        if _func_kind(node):
            name = node.name  # type: ignore[attr-defined]
            found.append(model.Symbol(f"{name}()", name, model.FUNCTION, model.PRESENT))
        elif isinstance(node, ast.ClassDef):
            found.append(model.Symbol(node.name, node.name, model.CLASS, model.PRESENT))
            for sub in node.body:
                if _func_kind(sub):
                    qual = f"{node.name}.{sub.name}"  # type: ignore[attr-defined]
                    found.append(model.Symbol(f"{qual}()", qual, model.METHOD, model.PRESENT))
    return tuple(sorted(found, key=lambda s: s.qualname))


def has_selector(sel: str) -> bool:
    """True if a manifest path targets a symbol (contains ``::``)."""
    return "::" in sel


def parse_selector(sel: str) -> tuple[str, str | None, bool]:
    """Split ``path::Symbol`` into ``(module_path, qualname_or_None, is_callable)``.

    A trailing ``()`` marks the symbol as a callable (used to pick the kind of a
    *declared* symbol when no AST is available). Assumes the selector is well-formed;
    use :func:`selector_problem` first to validate.
    """
    if "::" not in sel:
        return sel, None, False
    module, _, raw = sel.partition("::")
    is_callable = raw.endswith("()")
    qual = raw[:-2] if is_callable else raw
    return module, qual, is_callable


def selector_problem(sel: str) -> str | None:
    """Return a problem string for a malformed selector, else None."""
    if sel.count("::") > 1:
        return f"selector '{sel}' has more than one '::'"
    if not has_selector(sel):
        return None
    _, qual, _ = parse_selector(sel)
    if not qual:
        return f"selector '{sel}' has an empty symbol after '::'"
    for seg in qual.split("."):
        if not seg.isidentifier():
            return f"selector '{sel}' has an invalid symbol segment '{seg}'"
    return None
