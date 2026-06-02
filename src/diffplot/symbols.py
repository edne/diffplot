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


def _span(node: ast.AST) -> int:
    """Lines of code covered by a definition (its AST line span)."""
    end = getattr(node, "end_lineno", None) or getattr(node, "lineno", 0)
    return end - node.lineno + 1  # type: ignore[attr-defined]


def _bases(node: ast.ClassDef) -> str:
    """Inline base classes (qualifiers stripped, implicit ``object`` dropped)."""
    names = [_annotation(b) for b in node.bases]
    names = [n for n in names if n != "object"]
    return "(" + ", ".join(names) + ")" if names else ""


def _dunder_all(tree: ast.Module) -> set[str] | None:
    """The module's ``__all__`` as a set of names, or None if it has none."""
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        if value is None or not any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
            continue
        if isinstance(value, (ast.List, ast.Tuple)):
            return {e.value for e in value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
    return None


def _is_dunder(leaf: str) -> bool:
    return leaf.startswith("__") and leaf.endswith("__")


def is_public(qualname: str, all_names: set[str] | None) -> bool:
    """Public-API test. Top-level names defer to ``__all__`` when present; methods and
    the no-``__all__`` case fall back to the underscore convention (dunders are public)."""
    leaf = qualname.rsplit(".", 1)[-1]
    is_method = "." in qualname
    if all_names is not None and not is_method:
        return qualname in all_names
    return _is_dunder(leaf) or not leaf.startswith("_")


def discover(root: Path, rel_path: str) -> tuple[model.Symbol, ...]:
    """Discover the symbols of a module on disk. See :func:`discover_source`."""
    source = (Path(root) / rel_path).read_text(encoding="utf-8")
    return discover_source(source, rel_path)


def discover_source(source: str, rel_path: str) -> tuple[model.Symbol, ...]:
    """Return the source's top-level functions/classes and one level of methods.

    Every returned symbol has ``status == present``, a signature (callables), inline
    bases (classes), and a public/internal flag. Ordered by ``qualname``. Raises
    :class:`SymbolParseError` if the source is not valid Python. ``rel_path`` is used only
    for error messages, so reconstructed in-memory sources work too.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise SymbolParseError(f"cannot parse '{rel_path}': {exc}") from exc

    all_names = _dunder_all(tree)
    found: list[model.Symbol] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.append(model.Symbol(
                node.name, model.FUNCTION, model.PRESENT,
                signature=_signature(node, False), public=is_public(node.name, all_names),
                loc=_span(node),
            ))
        elif isinstance(node, ast.ClassDef):
            found.append(model.Symbol(
                node.name, model.CLASS, model.PRESENT,
                bases=_bases(node), public=is_public(node.name, all_names), loc=_span(node),
            ))
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qual = f"{node.name}.{sub.name}"
                    found.append(model.Symbol(
                        qual, model.METHOD, model.PRESENT,
                        signature=_signature(sub, True), public=is_public(qual, all_names),
                        loc=_span(sub),
                    ))
    return tuple(sorted(found, key=lambda s: s.qualname))


def fingerprints(source: str, rel_path: str) -> dict[str, str]:
    """Map each symbol's qualname to a structural fingerprint (line-independent).

    A symbol counts as *modified* between two versions iff its fingerprint changes, so
    pure line shifts / reformatting are ignored. A class fingerprint covers only its
    bases + decorators (method bodies are tracked under the methods' own qualnames), so a
    change inside one method does not mark the whole class modified. Raises
    :class:`SymbolParseError` on invalid Python.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise SymbolParseError(f"cannot parse '{rel_path}': {exc}") from exc

    out: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out[node.name] = ast.dump(node)
        elif isinstance(node, ast.ClassDef):
            decorators = ",".join(ast.dump(d) for d in node.decorator_list)
            out[node.name] = f"bases:{_bases(node)}|dec:{decorators}"
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out[f"{node.name}.{sub.name}"] = ast.dump(sub)
    return out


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
