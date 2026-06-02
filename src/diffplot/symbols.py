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


class _StripQualifiers(ast.NodeTransformer):
    """Drop module qualifiers in a type expression: ``model.Symbol`` → ``Symbol``."""

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        self.generic_visit(node)
        return ast.Name(id=node.attr, ctx=ast.Load())


def _annotation(node: ast.expr) -> str:
    return ast.unparse(_StripQualifiers().visit(node))


def _format_arg(arg: ast.arg) -> str:
    """A parameter shown by its *type* only (or its name when unannotated)."""
    return _annotation(arg.annotation) if arg.annotation is not None else arg.arg


def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef, drop_first: bool) -> str:
    """Build a compact ``(types) -> return`` signature.

    Arguments are shown by type only; ``drop_first`` removes a leading ``self``/``cls``.
    """
    a = node.args
    positional = list(a.posonlyargs) + list(a.args)
    if drop_first and positional and positional[0].arg in ("self", "cls"):
        positional = positional[1:]
    parts = [_format_arg(arg) for arg in positional]
    if a.vararg:
        parts.append("*" + _format_arg(a.vararg))
    elif a.kwonlyargs:
        parts.append("*")
    parts += [_format_arg(arg) for arg in a.kwonlyargs]
    if a.kwarg:
        parts.append("**" + _format_arg(a.kwarg))
    sig = "(" + ", ".join(parts) + ")"
    if node.returns is not None:
        sig += " -> " + _annotation(node.returns)
    return sig


def discover(root: Path, rel_path: str) -> tuple[model.Symbol, ...]:
    """Return the module's top-level functions/classes and one level of methods.

    Every returned symbol has ``status == present`` and a signature (for callables).
    Ordered by ``qualname``. Raises :class:`SymbolParseError` if the file is not valid
    Python.
    """
    path = Path(root) / rel_path
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise SymbolParseError(f"cannot parse '{rel_path}': {exc}") from exc

    found: list[model.Symbol] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.append(model.Symbol(node.name, model.FUNCTION, model.PRESENT, _signature(node, False)))
        elif isinstance(node, ast.ClassDef):
            found.append(model.Symbol(node.name, model.CLASS, model.PRESENT))
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qual = f"{node.name}.{sub.name}"
                    found.append(model.Symbol(qual, model.METHOD, model.PRESENT, _signature(sub, True)))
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
