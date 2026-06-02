"""Load + validate the JSON diff manifest and merge it onto a scan into a Diagram.

The manifest is intentionally tiny — the smallest thing a minimal agent can emit:

    {
      "title":    "optional",
      "subtitle": "optional",
      "changes": [
        {"path": "pkg/mod.py",            "status": "add|remove|modify", "note": "..."},
        {"path": "pkg/mod.py::Class.run", "status": "add|remove|modify", "note": "..."}
      ]
    }

A ``path`` may target a whole module or, with a ``::Symbol`` selector, a class / function /
method inside it. Anything scanned and not named is ``present``.
"""
from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

from . import imports as imports_mod
from . import model, scan, symbols


class ManifestError(Exception):
    """Raised when a manifest is malformed or inconsistent with the codebase.

    Carries the full list of problems so the CLI can print them all at once.
    """

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors))


def load_manifest(text: str | None) -> dict:
    """Parse manifest JSON text. ``None`` / empty means 'no changes'."""
    if text is None or text.strip() == "":
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ManifestError([f"manifest is not valid JSON: {exc}"]) from exc
    if not isinstance(data, dict):
        raise ManifestError(["manifest must be a JSON object at the top level"])
    return data


def _module_path_problem(module_path: str) -> str | None:
    """Validate the module part of a (possibly selector-bearing) path."""
    pure = PurePosixPath(module_path)
    if pure.is_absolute():
        return f"path '{module_path}' must be relative to the root, not absolute"
    if ".." in pure.parts:
        return f"path '{module_path}' must not escape the root with '..'"
    if pure.suffix != ".py":
        return f"path '{module_path}' must point to a .py module"
    return None


class _SymbolCache:
    """Parse each module's symbols at most once during validation."""

    def __init__(self, root: Path):
        self.root = root
        self._cache: dict[str, set[str] | symbols.SymbolParseError] = {}

    def names(self, rel: str) -> set[str]:
        if rel not in self._cache:
            try:
                self._cache[rel] = {s.qualname for s in symbols.discover(self.root, rel)}
            except symbols.SymbolParseError as exc:
                self._cache[rel] = exc
        result = self._cache[rel]
        if isinstance(result, symbols.SymbolParseError):
            raise result
        return result


def validate(
    manifest: dict, root: Path, graph: imports_mod.Graph | None = None
) -> tuple[list[str], list[str]]:
    """Check a manifest against ``root``. Return ``(errors, warnings)``.

    Collects *every* problem rather than stopping at the first. When the manifest removes
    a module that a surviving module still imports, a 'dangling import' warning is added
    (using ``graph`` if given, else one is built on demand).
    """
    errors: list[str] = []
    warnings: list[str] = []
    removed: set[str] = set()

    for key in ("title", "subtitle"):
        if key in manifest and not isinstance(manifest[key], str):
            errors.append(f"'{key}' must be a string")

    changes = manifest.get("changes", [])
    if not isinstance(changes, list):
        errors.append("'changes' must be a list")
        return errors, warnings

    present_modules = set(scan.scan_modules(root))
    cache = _SymbolCache(root)
    seen: set[str] = set()
    module_level: dict[str, list[str]] = {}  # rel -> module-level statuses seen
    symbol_modules: set[str] = set()

    for i, change in enumerate(changes):
        where = f"changes[{i}]"
        if not isinstance(change, dict):
            errors.append(f"{where} must be an object")
            continue

        raw_path = change.get("path")
        status = change.get("status")
        if "note" in change and not isinstance(change["note"], str):
            errors.append(f"{where}: 'note' must be a string")

        if status not in model.VALID_STATUSES:
            expected = ", ".join(model.VALID_STATUSES)
            errors.append(f"{where}: unknown status {status!r} (expected: {expected})")
            continue
        if not isinstance(raw_path, str) or raw_path == "":
            errors.append(f"{where}: path must be a non-empty string")
            continue

        sel_problem = symbols.selector_problem(raw_path)
        if sel_problem:
            errors.append(f"{where}: {sel_problem}")
            continue

        module_path, qual, _ = symbols.parse_selector(raw_path)
        mp_problem = _module_path_problem(module_path)
        if mp_problem:
            errors.append(f"{where}: {mp_problem}")
            continue
        rel = PurePosixPath(module_path).as_posix()

        dedup_key = rel if qual is None else f"{rel}::{qual}"
        if dedup_key in seen:
            errors.append(f"{where}: duplicate path '{dedup_key}'")
        seen.add(dedup_key)

        exists = rel in present_modules

        if qual is None:
            module_level.setdefault(rel, []).append(status)
            if status == model.REMOVE:
                removed.add(rel)
            if status == model.PRESENT:
                warnings.append(f"{where}: status 'present' for '{rel}' is redundant (unlisted modules are already present)")
            elif status == model.ADD and exists:
                errors.append(f"{where}: cannot 'add' '{rel}' — it already exists on disk")
            elif status in (model.MODIFY, model.REMOVE) and not exists:
                errors.append(f"{where}: cannot '{status}' '{rel}' — it does not exist on disk")
            continue

        # --- symbol-level entry ---
        symbol_modules.add(rel)
        if status == model.PRESENT:
            warnings.append(f"{where}: status 'present' for symbol '{qual}' is redundant")
            continue
        if not exists:
            # Declared symbols of a not-yet-existing module: only 'add' makes sense.
            if status != model.ADD:
                errors.append(
                    f"{where}: cannot '{status}' symbol '{qual}' — module '{rel}' does not exist on disk"
                )
            continue
        try:
            discovered = cache.names(rel)
        except symbols.SymbolParseError as exc:
            errors.append(f"{where}: {exc}")
            continue
        sym_exists = qual in discovered
        if status == model.ADD and sym_exists:
            errors.append(f"{where}: cannot 'add' symbol '{qual}' in '{rel}' — it already exists")
        elif status in (model.MODIFY, model.REMOVE) and not sym_exists:
            errors.append(f"{where}: cannot '{status}' symbol '{qual}' in '{rel}' — not found in module")

    # Cross-entry conflict: a module cannot be added/removed wholesale and edited per-symbol.
    for rel in sorted(symbol_modules):
        conflicting = [s for s in module_level.get(rel, []) if s in (model.ADD, model.REMOVE)]
        if conflicting:
            errors.append(
                f"module '{rel}' has both a module-level {conflicting[0]!r} and symbol-level changes"
            )

    # Dangling: a removed module still imported by a surviving one (warning, not fatal).
    if removed:
        g = graph if graph is not None else imports_mod.build_graph(root)
        for importer, rem in imports_mod.dangling(g, removed):
            warnings.append(f"'{rem}' is removed but still imported by '{importer}'")

    return errors, warnings


def _default_subtitle(counts: dict[str, int]) -> str:
    parts = []
    if counts[model.ADD]:
        parts.append(f"+{counts[model.ADD]} added")
    if counts[model.MODIFY]:
        parts.append(f"~{counts[model.MODIFY]} modified")
    if counts[model.REMOVE]:
        parts.append(f"−{counts[model.REMOVE]} removed")
    return " · ".join(parts) if parts else "no changes"


def _declared_kind(qual: str, is_callable: bool) -> str:
    """Infer a declared (no-AST) symbol's kind from its selector."""
    if "." in qual:
        return model.METHOD
    return model.FUNCTION if is_callable else model.CLASS


def _build_symbols(
    root: Path, rel: str, exists: bool, changes: dict[str, tuple[str, bool]], context: bool
) -> list[model.Symbol]:
    """Build the symbol rows for an expanded module.

    By default only the *changed* symbols are shown (large modules get noisy otherwise),
    plus the header of any class that owns a shown method so the indentation keeps meaning.
    With ``context=True`` all discovered (present) siblings are kept too.
    """
    discovered = {s.qualname: s for s in symbols.discover(root, rel)} if exists else {}
    result: dict[str, model.Symbol] = dict(discovered) if context else {}

    for qual, (status, is_callable) in changes.items():
        if qual in discovered:
            base = discovered[qual]  # reuse the AST-derived kind + signature + bases + visibility + loc
            result[qual] = model.Symbol(
                base.qualname, base.kind, status, base.signature, base.bases, base.public, base.loc
            )
        else:
            result[qual] = model.Symbol(
                qual, _declared_kind(qual, is_callable), status,
                public=symbols.is_public(qual, None),
            )

    if not context:  # keep the class header of any shown method, for context
        for qual in list(result):
            cls = qual.split(".", 1)[0]
            if "." in qual and cls not in result and cls in discovered:
                result[cls] = discovered[cls]

    return sorted(result.values(), key=lambda s: s.qualname)


def build_diagram(
    root: Path,
    manifest: dict,
    graph: imports_mod.Graph | None = None,
    compute_impact: bool = True,
    symbols_context: bool = False,
) -> model.Diagram:
    """Merge a (validated) manifest onto a scan and return a :class:`Diagram`.

    Parses the manifest into module-level statuses + per-module symbol rows, then hands
    off to :func:`assemble` (shared with the git-diff input path).
    """
    root = Path(root)
    module_level: dict[str, tuple[str, str]] = {}  # rel -> (status, note)
    symbol_changes: dict[str, dict[str, tuple[str, bool]]] = {}  # rel -> {qual: (status, callable)}
    for change in manifest.get("changes", []):
        module_path, qual, is_callable = symbols.parse_selector(change["path"])
        rel = PurePosixPath(module_path).as_posix()
        status = change["status"]
        if status == model.PRESENT:
            continue
        if qual is None:
            module_level[rel] = (status, change.get("note", ""))
        else:
            symbol_changes.setdefault(rel, {})[qual] = (status, is_callable)

    scanned = set(scan.scan_modules(root))
    symbols_by_module = {
        rel: _build_symbols(root, rel, rel in scanned, changes_, symbols_context)
        for rel, changes_ in symbol_changes.items()
    }
    return assemble(
        root,
        module_level=module_level,
        symbols_by_module=symbols_by_module,
        title=manifest.get("title"),
        subtitle=manifest.get("subtitle"),
        graph=graph,
        compute_impact=compute_impact,
    )


def assemble(
    root: Path,
    *,
    module_level: dict[str, tuple[str, str]],
    symbols_by_module: dict[str, list[model.Symbol]],
    title: str | None = None,
    subtitle: str | None = None,
    graph: imports_mod.Graph | None = None,
    compute_impact: bool = True,
) -> model.Diagram:
    """Build a :class:`Diagram` from module-level statuses + prebuilt symbol rows.

    Shared tail of both the manifest path (:func:`build_diagram`) and the git-diff path
    (``difftomanifest``). A module appearing in ``symbols_by_module`` is rendered expanded;
    its module status comes from ``module_level`` if present, else it is ``modify`` (if the
    file exists on disk) or ``add``. Applies import impact + metrics when ``compute_impact``.
    """
    root = Path(root)
    scanned = set(scan.scan_modules(root))
    all_modules = scanned | set(module_level) | set(symbols_by_module)
    # The on-demand fallback builds a plain graph; the git-diff path must pass its own
    # graph (built with extra_resolvable=removed) so deleted modules keep their edges.
    graph_for_layout = (
        (graph if graph is not None else imports_mod.build_graph(root))
        if compute_impact
        else None
    )

    counts = {model.ADD: 0, model.MODIFY: 0, model.REMOVE: 0, model.PRESENT: 0}
    by_container: dict[str, list[model.Card]] = {}
    for rel in sorted(all_modules):
        exists = rel in scanned
        syms = symbols_by_module.get(rel, [])
        expand = bool(syms)
        if rel in module_level:
            status, note = module_level[rel]
        elif expand:
            status, note = (model.MODIFY if exists else model.ADD), ""
        else:
            status, note = model.PRESENT, ""
        counts[status] += 1
        container = scan.top_level(rel)
        by_container.setdefault(container, []).append(
            model.Card(
                name=scan.in_container_name(rel, container),
                rel_path=rel,
                status=status,
                note="" if expand else note,
                symbols=syms,
            )
        )

    containers: list[model.Container] = []
    for name in sorted(by_container):
        cards = _order_cards(by_container[name], graph_for_layout)
        dir_exists = name == "." or (root / name).is_dir()
        all_added = all(c.status == model.ADD for c in cards)
        status = model.ADD if (not dir_exists and all_added) else model.PRESENT
        containers.append(model.Container(name=name, cards=cards, status=status))

    title = title or f"Proposed changes — {root.name or root.as_posix()}"
    subtitle = subtitle or _default_subtitle(counts)
    diagram = model.Diagram(title=title, subtitle=subtitle, containers=containers)

    if compute_impact:
        _apply_impact(root, diagram, graph_for_layout)
    return diagram


def _intra_levels(rels: set[str], edges) -> dict[str, int]:
    """Longest intra-container dependency depth per module (imported modules → lower)."""
    deps: dict[str, set[str]] = {r: set() for r in rels}
    for importer, dep in edges:
        if importer in deps and dep in rels and importer != dep:
            deps[importer].add(dep)

    level: dict[str, int] = {}
    in_progress: set[str] = set()

    def depth(r: str) -> int:
        if r in level:
            return level[r]
        if r in in_progress:  # import cycle: break deterministically
            return 0
        in_progress.add(r)
        out = deps[r]
        value = 0 if not out else 1 + max(depth(x) for x in sorted(out))
        in_progress.discard(r)
        level[r] = value
        return value

    for r in sorted(rels):
        depth(r)
    return level


def _order_cards(cards: list[model.Card], graph: imports_mod.Graph | None) -> list[model.Card]:
    """Order cards within a container: by import dependency when a graph is available
    (imported modules first), else alphabetically."""
    if graph is None:
        return sorted(cards, key=lambda c: c.rel_path)
    level = _intra_levels({c.rel_path for c in cards}, graph.edges)
    return sorted(cards, key=lambda c: (level[c.rel_path], c.rel_path))


def _module_loc(root: Path, rel: str) -> int:
    try:
        return len((Path(root) / rel).read_text(encoding="utf-8").splitlines())
    except OSError:
        return 0


def _apply_impact(
    root: Path, diagram: model.Diagram, graph: imports_mod.Graph | None
) -> None:
    """Tag impacted cards, add 1-hop import arrows, and attach quantitative metrics
    (fan-in/out, module LOC) to changed and impacted modules."""
    cards = {c.rel_path: c for cont in diagram.containers for c in cont.cards}
    changed = {rel for rel, c in cards.items() if c.status in (model.MODIFY, model.REMOVE)}
    if not changed:
        return
    removed = {rel for rel, c in cards.items() if c.status == model.REMOVE}

    g = graph if graph is not None else imports_mod.build_graph(root)
    for rel, level in imports_mod.impacted(g, changed).items():
        if rel in cards and cards[rel].status == model.PRESENT:
            cards[rel].impact = level

    edges: list[tuple[str, str, str]] = []
    for importer, dep in sorted(g.edges):
        if dep not in changed or importer not in cards:
            continue
        kind = "dangling" if (dep in removed and importer not in removed) else "import"
        edges.append((importer, dep, kind))
    diagram.edges = edges

    # --- metrics: fan-in / fan-out / LOC, on changed & impacted modules only ---
    indeg: dict[str, int] = {}
    outdeg: dict[str, int] = {}
    for importer, dep in g.edges:
        outdeg[importer] = outdeg.get(importer, 0) + 1
        indeg[dep] = indeg.get(dep, 0) + 1

    for rel, card in cards.items():
        if card.status in (model.MODIFY, model.REMOVE) or card.impact > 0:
            card.metrics = True
            card.fan_in = indeg.get(rel, 0)
            card.fan_out = outdeg.get(rel, 0)
            card.loc = _module_loc(root, rel)
