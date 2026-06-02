"""Deterministic discovery of the *present* state of a Python codebase.

The card unit is a Python **module** (a ``.py`` file). A top-level directory becomes a
*container*; nested packages are not separate nodes — their modules appear as cards
whose name carries the in-container path (e.g. ``sub/io.py``).

Everything returned is sorted, so two runs over the same tree are byte-identical.
"""
from __future__ import annotations

from pathlib import Path, PurePosixPath

# Directory names never descended into / never shown.
IGNORED_DIRS = {"__pycache__"}


def _is_ignored(name: str) -> bool:
    # Hidden entries (.git, .venv, .python-version, ...) and caches are noise.
    return name in IGNORED_DIRS or name.startswith(".")


def scan_modules(root: Path) -> tuple[str, ...]:
    """Return the sorted POSIX relative paths of every ``.py`` module under ``root``.

    Raises ``NotADirectoryError`` if ``root`` is not a directory.
    """
    root = Path(root)
    if not root.is_dir():
        raise NotADirectoryError(f"not a directory: {root}")

    found: list[str] = []
    for path in root.rglob("*.py"):
        rel = path.relative_to(root)
        if any(_is_ignored(part) for part in rel.parts):
            continue
        found.append(rel.as_posix())
    return tuple(sorted(found))


def top_level(rel_path: str) -> str:
    """First path segment of a module path — the container it belongs to.

    A module sitting directly in the root has no segment; it is bucketed under the
    synthetic ``"."`` container.
    """
    parts = PurePosixPath(rel_path).parts
    return parts[0] if len(parts) > 1 else "."


def in_container_name(rel_path: str, container: str) -> str:
    """Display label for a card: the path relative to its container root."""
    if container == ".":
        return rel_path
    return PurePosixPath(rel_path).relative_to(container).as_posix()


def module_exists(root: Path, rel_path: str) -> bool:
    """True if ``rel_path`` is a ``.py`` file that exists under ``root`` (cache-aware)."""
    if rel_path in scan_modules(root):
        return True
    # Fall back to a direct stat for paths the walk skipped for unrelated reasons.
    candidate = Path(root) / rel_path
    return candidate.is_file() and candidate.suffix == ".py"


def scan_tree(root: Path) -> dict[str, list[str]]:
    """Group the discovered modules by container, for the ``scan`` subcommand.

    Returns an ordered mapping ``{container: [in-container module names...]}`` with both
    levels sorted.
    """
    tree: dict[str, list[str]] = {}
    for rel in scan_modules(root):
        container = top_level(rel)
        tree.setdefault(container, []).append(in_container_name(rel, container))
    return {k: sorted(v) for k, v in sorted(tree.items())}
