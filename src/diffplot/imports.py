"""Internal import graph + change-impact (blast-radius) analysis.

We parse every module under the root and extract the imports that resolve to *other
modules of the same codebase* (stdlib and third-party imports are dropped). From that
graph and the set of changed modules we compute, by reverse breadth-first search, which
surviving modules are impacted and how far away the change is.

Everything is deterministic: modules and edges are sorted, resolution is fixed.

Known limits (stated, not hidden): dynamic imports (``importlib``) are invisible;
``import *`` resolves to its module; imports inside functions / ``TYPE_CHECKING`` blocks
are included; an ambiguous name resolves package-first.
"""
from __future__ import annotations

import ast
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from . import scan


@dataclass(frozen=True)
class Graph:
    """Directed import graph: an edge ``(importer, imported)`` means importer→imported."""

    edges: frozenset[tuple[str, str]]
    unparsable: tuple[str, ...] = field(default=())

    def importers_of(self, rel: str) -> frozenset[str]:
        return frozenset(i for i, d in self.edges if d == rel)

    def dependencies_of(self, rel: str) -> frozenset[str]:
        return frozenset(d for i, d in self.edges if i == rel)


def _resolve_module(parts: list[str], scanned: set[str]) -> str | None:
    """Map a dotted module name (as path segments) to an internal module path.

    Prefers a package ``__init__.py`` over a same-named module file (fixed, deterministic).
    """
    if not parts:
        return None
    pkg_init = "/".join(parts) + "/__init__.py"
    if pkg_init in scanned:
        return pkg_init
    module = "/".join(parts) + ".py"
    if module in scanned:
        return module
    return None


def _resolve_from(
    importer_rel: str, level: int, module: str | None, names: list[str], scanned: set[str]
) -> set[str]:
    """Resolve a ``from ... import ...`` (absolute or relative) to internal modules."""
    base = importer_rel.split("/")[:-1]  # package directory containing the importer
    if level:
        drop = level - 1
        if drop > len(base):
            return set()  # points above the root
        base = base[: len(base) - drop]
    target_pkg = base + (module.split(".") if module else [])

    deps: set[str] = set()
    for nm in names:
        sub = _resolve_module(target_pkg + [nm], scanned)
        if sub:
            deps.add(sub)  # importing a submodule
        else:
            base_mod = _resolve_module(target_pkg, scanned)
            if base_mod:
                deps.add(base_mod)  # importing a symbol defined in the module/package
    return deps


def build_graph(root: Path, extra_resolvable: frozenset[str] = frozenset()) -> Graph:
    """Parse every module under ``root`` and build the internal import graph.

    ``extra_resolvable`` lists modules that are not on disk but should still count as
    internal import targets — used by the git-diff path so that a surviving module's
    import of a *deleted* module still produces an edge (otherwise the deletion's
    blast-radius / dangling arrow would vanish, since the file is already gone from disk).
    """
    root = Path(root)
    scanned = set(scan.scan_modules(root))
    resolvable = scanned | set(extra_resolvable)
    edges: set[tuple[str, str]] = set()
    unparsable: list[str] = []

    for rel in sorted(scanned):
        try:
            tree = ast.parse((root / rel).read_text(encoding="utf-8"))
        except SyntaxError:
            unparsable.append(rel)
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    dep = _resolve_module(alias.name.split("."), resolvable)
                    if dep and dep != rel:
                        edges.add((rel, dep))
            elif isinstance(node, ast.ImportFrom):
                names = [a.name for a in node.names]
                for dep in _resolve_from(rel, node.level, node.module, names, resolvable):
                    if dep != rel:
                        edges.add((rel, dep))

    return Graph(edges=frozenset(edges), unparsable=tuple(sorted(unparsable)))


def impacted(graph: Graph, changed: set[str]) -> dict[str, int]:
    """Reverse-BFS from changed modules. Return ``{module: distance}`` (1 = direct).

    Changed modules themselves are excluded — they are *changed*, not *impacted*.
    """
    reverse: dict[str, set[str]] = {}
    for importer, dep in graph.edges:
        reverse.setdefault(dep, set()).add(importer)

    result: dict[str, int] = {}
    visited = set(changed)
    queue: deque[tuple[str, int]] = deque((m, 0) for m in sorted(changed))
    while queue:
        node, dist = queue.popleft()
        for importer in sorted(reverse.get(node, ())):
            if importer in visited:
                continue
            visited.add(importer)
            result[importer] = dist + 1
            queue.append((importer, dist + 1))
    return result


def dangling(graph: Graph, removed: set[str]) -> list[tuple[str, str]]:
    """Return ``(importer, removed_module)`` pairs where a surviving module still imports
    a module that is being removed."""
    pairs: list[tuple[str, str]] = []
    for rem in sorted(removed):
        for importer in sorted(graph.importers_of(rem)):
            if importer not in removed:
                pairs.append((importer, rem))
    return pairs
