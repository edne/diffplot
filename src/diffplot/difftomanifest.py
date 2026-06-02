"""Derive a change-set from a unified diff plus the post-change tree on disk.

The diff is authoritative (the changes already happened), so disk-existence validation is
skipped. For each changed ``.py`` file the pre-change source is reconstructed in memory
(:func:`gitdiff.reconstruct_old`) and the two ASTs are diffed: set-difference for
added/removed symbols, fingerprint comparison for modified ones. The result feeds
:func:`overlay.assemble`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import gitdiff, model, symbols


@dataclass
class ChangeSet:
    module_level: dict[str, tuple[str, str]] = field(default_factory=dict)  # rel -> (status, note)
    symbols_by_module: dict[str, list[model.Symbol]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _read(root: Path, rel: str) -> str:
    return (Path(root) / rel).read_text(encoding="utf-8")


def _row(sym: model.Symbol, status: str) -> model.Symbol:
    """Copy a discovered symbol with a new status (keeps signature/bases/loc/visibility)."""
    return model.Symbol(sym.qualname, sym.kind, status, sym.signature, sym.bases, sym.public, sym.loc)


def _symbol_rows(old_src: str, new_src: str, rel: str, warnings: list[str]) -> list[model.Symbol]:
    """Diff two versions of a module into add/modify/remove symbol rows.

    Removed symbols carry their signature from the reconstructed old AST; added/modified
    carry it from the new AST. The class header of any shown method is added as a present
    context row. On a parse failure of either side, returns [] and records a warning.
    """
    try:
        old = {s.qualname: s for s in symbols.discover_source(old_src, rel)}
        new = {s.qualname: s for s in symbols.discover_source(new_src, rel)}
        old_fp = symbols.fingerprints(old_src, rel)
        new_fp = symbols.fingerprints(new_src, rel)
    except symbols.SymbolParseError as exc:
        warnings.append(str(exc))
        return []

    rows: dict[str, model.Symbol] = {}
    for qual, sym in new.items():
        if qual not in old:
            rows[qual] = _row(sym, model.ADD)
        elif old_fp.get(qual) != new_fp.get(qual):
            rows[qual] = _row(sym, model.MODIFY)
    for qual, sym in old.items():
        if qual not in new:
            rows[qual] = _row(sym, model.REMOVE)

    # keep the class header for any shown method, so indentation stays meaningful
    for qual in list(rows):
        if "." in qual:
            cls = qual.split(".", 1)[0]
            if cls not in rows:
                header = new.get(cls) or old.get(cls)
                if header is not None:
                    rows[cls] = _row(header, model.PRESENT)

    return sorted(rows.values(), key=lambda s: s.qualname)


def changeset_from_diff(root: Path, diff_text: str) -> ChangeSet:
    """Build a :class:`ChangeSet` from unified-diff text against the post-change ``root``.

    Raises :class:`gitdiff.DiffApplyError` if a hunk does not match the on-disk file.
    """
    root = Path(root)
    cs = ChangeSet()
    for change in gitdiff.parse(diff_text):
        # parse() guarantees the relevant path per change_type; assert narrows the type
        # and turns a malformed diff into a clear error instead of a confusing crash.
        if change.change_type == gitdiff.ADD:
            rel = change.new_path
            assert rel is not None
            cs.module_level[rel] = (model.ADD, "")
            rows = _symbol_rows("", _read(root, rel), rel, cs.warnings)
            if rows:
                cs.symbols_by_module[rel] = rows

        elif change.change_type == gitdiff.DELETE:
            rel = change.old_path
            assert rel is not None
            cs.module_level[rel] = (model.REMOVE, "")  # compact, not expanded

        elif change.change_type == gitdiff.RENAME:
            rel = change.new_path
            assert rel is not None
            cs.module_level[rel] = (model.MODIFY, f"renamed from {change.old_path}")
            if change.hunks:
                new_src = _read(root, rel)
                old_src = gitdiff.reconstruct_old(new_src, change)
                rows = _symbol_rows(old_src, new_src, rel, cs.warnings)
                if rows:
                    cs.symbols_by_module[rel] = rows

        else:  # MODIFY
            rel = change.new_path
            assert rel is not None
            new_src = _read(root, rel)
            old_src = gitdiff.reconstruct_old(new_src, change)
            rows = _symbol_rows(old_src, new_src, rel, cs.warnings)
            if rows:
                cs.symbols_by_module[rel] = rows
            else:
                cs.module_level[rel] = (model.MODIFY, "")  # changed, but no symbol-level rows
    return cs
