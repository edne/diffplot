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


def validate(manifest: dict, root: Path) -> tuple[list[str], list[str]]:
    """Check a manifest against ``root``. Return ``(errors, warnings)``.

    Collects *every* problem rather than stopping at the first.
    """
    errors: list[str] = []
    warnings: list[str] = []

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


def _build_symbols(
    root: Path, rel: str, exists: bool, changes: dict[str, tuple[str, bool]]
) -> list[model.Symbol]:
    """Merge discovered (present) symbols with the manifest's symbol-level changes."""
    result: dict[str, model.Symbol] = {}
    if exists:
        for sym in symbols.discover(root, rel):
            result[sym.qualname] = sym
    for qual, (status, is_callable) in changes.items():
        if qual in result:
            result[qual].status = status
        else:  # a declared (new) symbol — no AST to learn its kind from
            kind = model.FUNCTION if is_callable else model.CLASS
            display = f"{qual}()" if is_callable else qual
            result[qual] = model.Symbol(display, qual, kind, status)
    return sorted(result.values(), key=lambda s: s.qualname)


def build_diagram(root: Path, manifest: dict) -> model.Diagram:
    """Merge a (validated) manifest onto a scan and return a :class:`Diagram`."""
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

    all_modules = set(scan.scan_modules(root)) | set(module_level) | set(symbol_changes)
    scanned = set(scan.scan_modules(root))

    counts = {model.ADD: 0, model.MODIFY: 0, model.REMOVE: 0, model.PRESENT: 0}
    by_container: dict[str, list[model.Card]] = {}
    for rel in sorted(all_modules):
        exists = rel in scanned
        expand = rel in symbol_changes

        if rel in module_level:
            status, note = module_level[rel]
        elif expand:
            status, note = (model.MODIFY if exists else model.ADD), ""
        else:
            status, note = model.PRESENT, ""

        syms = _build_symbols(root, rel, exists, symbol_changes[rel]) if expand else []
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
        cards = sorted(by_container[name], key=lambda c: c.rel_path)
        dir_exists = name == "." or (root / name).is_dir()
        all_added = all(c.status == model.ADD for c in cards)
        status = model.ADD if (not dir_exists and all_added) else model.PRESENT
        containers.append(model.Container(name=name, cards=cards, status=status))

    title = manifest.get("title") or f"Proposed changes — {root.name or root.as_posix()}"
    subtitle = manifest.get("subtitle") or _default_subtitle(counts)
    return model.Diagram(title=title, subtitle=subtitle, containers=containers)
