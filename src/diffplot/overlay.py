"""Load + validate the JSON diff manifest and merge it onto a scan into a Diagram.

The manifest is intentionally tiny — the smallest thing a minimal agent can emit:

    {
      "title":    "optional",
      "subtitle": "optional",
      "changes": [
        {"path": "pkg/mod.py", "status": "add|remove|modify", "note": "optional"}
      ]
    }

Anything scanned and not named in ``changes`` is ``present``.
"""
from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

from . import model, scan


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


def _path_problem(raw_path: object) -> str | None:
    """Return a problem string for an unusable path, or None if it is fine."""
    if not isinstance(raw_path, str) or raw_path == "":
        return "path must be a non-empty string"
    pure = PurePosixPath(raw_path)
    if pure.is_absolute():
        return f"path '{raw_path}' must be relative to the root, not absolute"
    if ".." in pure.parts:
        return f"path '{raw_path}' must not escape the root with '..'"
    if pure.suffix != ".py":
        return f"path '{raw_path}' must point to a .py module"
    return None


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
    seen: set[str] = set()

    for i, change in enumerate(changes):
        where = f"changes[{i}]"
        if not isinstance(change, dict):
            errors.append(f"{where} must be an object")
            continue

        raw_path = change.get("path")
        status = change.get("status")

        problem = _path_problem(raw_path)
        if problem:
            errors.append(f"{where}: {problem}")
        if "note" in change and not isinstance(change["note"], str):
            errors.append(f"{where}: 'note' must be a string")

        if status not in model.VALID_STATUSES:
            expected = ", ".join(model.VALID_STATUSES)
            errors.append(f"{where}: unknown status {status!r} (expected: {expected})")
            continue

        # Path-dependent checks only make sense once the path itself is well-formed.
        if problem or not isinstance(raw_path, str):
            continue
        rel = PurePosixPath(raw_path).as_posix()

        if rel in seen:
            errors.append(f"{where}: duplicate path '{rel}'")
        seen.add(rel)

        exists = rel in present_modules
        if status == model.PRESENT:
            warnings.append(f"{where}: status 'present' for '{rel}' is redundant (unlisted modules are already present)")
        elif status == model.ADD and exists:
            errors.append(f"{where}: cannot 'add' '{rel}' — it already exists on disk")
        elif status in (model.MODIFY, model.REMOVE) and not exists:
            errors.append(f"{where}: cannot '{status}' '{rel}' — it does not exist on disk")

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


def build_diagram(root: Path, manifest: dict) -> model.Diagram:
    """Merge a (validated) manifest onto a scan and return a :class:`Diagram`."""
    root = Path(root)

    # path -> (status, note); ignore redundant 'present' entries.
    changes: dict[str, tuple[str, str]] = {}
    for change in manifest.get("changes", []):
        rel = PurePosixPath(change["path"]).as_posix()
        status = change["status"]
        if status == model.PRESENT:
            continue
        changes[rel] = (status, change.get("note", ""))

    # Union of what exists and what is being added.
    all_paths = set(scan.scan_modules(root)) | set(changes)

    counts = {model.ADD: 0, model.MODIFY: 0, model.REMOVE: 0, model.PRESENT: 0}
    by_container: dict[str, list[model.Card]] = {}
    for rel in sorted(all_paths):
        status, note = changes.get(rel, (model.PRESENT, ""))
        counts[status] += 1
        container = scan.top_level(rel)
        card = model.Card(
            name=scan.in_container_name(rel, container),
            rel_path=rel,
            status=status,
            note=note,
        )
        by_container.setdefault(container, []).append(card)

    containers: list[model.Container] = []
    for name in sorted(by_container):
        cards = sorted(by_container[name], key=lambda c: c.rel_path)
        # A top-level container is itself 'add' only when its directory does not yet
        # exist and every module in it is being added.
        dir_exists = name == "." or (root / name).is_dir()
        all_added = all(c.status == model.ADD for c in cards)
        status = model.ADD if (not dir_exists and all_added) else model.PRESENT
        containers.append(model.Container(name=name, cards=cards, status=status))

    title = manifest.get("title") or f"Proposed changes — {root.name or root.as_posix()}"
    subtitle = manifest.get("subtitle") or _default_subtitle(counts)
    return model.Diagram(title=title, subtitle=subtitle, containers=containers)
