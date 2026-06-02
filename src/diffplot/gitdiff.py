"""Parse a unified diff (git format) into structured per-file changes — and
reverse-apply hunks to reconstruct a file's pre-change content in memory.

Pure text → data: no I/O, no git invocation. A later ``difftomanifest`` step will consume
this to derive a change-set; ``reconstruct_old`` rebuilds the old source so symbol-level
diffs can be computed without reading the base version from git.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# change types
ADD = "add"
MODIFY = "modify"
DELETE = "delete"
RENAME = "rename"

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class DiffParseError(Exception):
    """Raised when the diff text is malformed."""


class DiffApplyError(Exception):
    """Raised when a hunk's context/added lines do not match the on-disk file — the diff
    is stale or ROOT is not the post-change tree."""


@dataclass(frozen=True)
class Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: tuple[tuple[str, str], ...]  # (marker, text); marker in {" ", "+", "-"}


@dataclass(frozen=True)
class FileChange:
    change_type: str       # ADD | MODIFY | DELETE | RENAME
    old_path: str | None   # None for a pure add
    new_path: str | None   # None for a pure delete
    hunks: tuple[Hunk, ...]


def _strip_prefix(path: str) -> str:
    """Drop git's a/ or b/ prefix and any surrounding quotes."""
    path = path.strip()
    if len(path) >= 2 and path[0] == '"' and path[-1] == '"':
        path = path[1:-1]
    if path[:2] in ("a/", "b/"):
        return path[2:]
    return path


def parse(diff_text: str) -> list[FileChange]:
    """Parse unified-diff text into a list of :class:`FileChange`.

    Strips a/ b/ prefixes, skips binary files and any file whose path is not ``.py``.
    Hunk bodies are consumed by their declared line counts, so diff content that itself
    looks like a header (e.g. an added ``diff --git`` line) is not misread.
    """
    lines = diff_text.splitlines()
    n = len(lines)
    changes: list[FileChange] = []
    i = 0
    while i < n:
        if not lines[i].startswith("diff --git "):
            i += 1
            continue
        i += 1
        change_type = MODIFY
        old_path: str | None = None
        new_path: str | None = None
        rename_from: str | None = None
        rename_to: str | None = None
        is_binary = False

        # header lines, up to the first hunk or the next file section
        while i < n and not lines[i].startswith("@@") and not lines[i].startswith("diff --git "):
            line = lines[i]
            if line.startswith("new file mode"):
                change_type = ADD
            elif line.startswith("deleted file mode"):
                change_type = DELETE
            elif line.startswith("rename from "):
                rename_from = _strip_prefix(line[len("rename from "):])
            elif line.startswith("rename to "):
                rename_to = _strip_prefix(line[len("rename to "):])
            elif line.startswith("--- "):
                p = line[4:].strip()
                old_path = None if p == "/dev/null" else _strip_prefix(p)
            elif line.startswith("+++ "):
                p = line[4:].strip()
                new_path = None if p == "/dev/null" else _strip_prefix(p)
            elif line.startswith("Binary files") or line.startswith("GIT binary patch"):
                is_binary = True
            i += 1

        # hunks
        hunks: list[Hunk] = []
        while i < n and lines[i].startswith("@@"):
            m = _HUNK_RE.match(lines[i])
            if not m:
                raise DiffParseError(f"malformed hunk header: {lines[i]!r}")
            old_start, old_count = int(m.group(1)), int(m.group(2) or 1)
            new_start, new_count = int(m.group(3)), int(m.group(4) or 1)
            i += 1
            body: list[tuple[str, str]] = []
            old_seen = new_seen = 0
            while i < n and (old_seen < old_count or new_seen < new_count):
                bl = lines[i]
                if bl.startswith("\\"):  # "\ No newline at end of file"
                    i += 1
                    continue
                marker = bl[:1] if bl else " "
                text = bl[1:] if bl else ""
                if marker == " ":
                    old_seen += 1
                    new_seen += 1
                elif marker == "-":
                    old_seen += 1
                elif marker == "+":
                    new_seen += 1
                else:
                    # unexpected line terminates the hunk defensively; note that this can
                    # leave len(lines) < the declared counts — reconstruct_old must not
                    # assume they match.
                    break
                body.append((marker, text))
                i += 1
            hunks.append(Hunk(old_start, old_count, new_start, new_count, tuple(body)))

        if is_binary:
            continue
        if rename_from is not None or rename_to is not None:
            if rename_from is None or rename_to is None:
                raise DiffParseError("rename is missing its 'rename from'/'rename to' pair")
            change_type = RENAME
            old_path, new_path = rename_from, rename_to
        # A mode-change-only diff has no ---/+++ lines, so probe is None → skipped:
        # there is no content change to draw.
        probe = new_path or old_path
        if probe is None or not probe.endswith(".py"):
            continue
        changes.append(FileChange(change_type, old_path, new_path, tuple(hunks)))
    return changes


def reconstruct_old(new_source: str, change: FileChange) -> str:
    """Rebuild the pre-change content of a file by reverse-applying its hunks onto the
    post-change ``new_source``.

    Context and added (``+``) lines are verified against ``new_source``; on any mismatch
    a :class:`DiffApplyError` is raised rather than emitting a wrong reconstruction. With
    no hunks (a pure rename) ``new_source`` is returned unchanged.
    """
    if not change.hunks:
        return new_source
    new_lines = new_source.splitlines()
    old_lines: list[str] = []
    cursor = 0  # 0-based index of the next unconsumed new line
    for h in change.hunks:
        # new_start is 1-based; for a pure-deletion hunk (new_count==0) it means "after
        # line N", so it is already the 0-based insertion index — no -1 adjustment.
        start = (h.new_start - 1) if h.new_count > 0 else h.new_start
        if start < cursor:
            raise DiffApplyError("overlapping or out-of-order hunks")
        old_lines.extend(new_lines[cursor:start])  # unchanged region: identical in old
        cursor = start
        for marker, text in h.lines:
            if marker == " ":
                if cursor >= len(new_lines) or new_lines[cursor] != text:
                    raise DiffApplyError(f"context mismatch at new line {cursor + 1}")
                old_lines.append(text)
                cursor += 1
            elif marker == "+":
                if cursor >= len(new_lines) or new_lines[cursor] != text:
                    raise DiffApplyError(f"added-line mismatch at new line {cursor + 1}")
                cursor += 1  # present only in new
            elif marker == "-":
                old_lines.append(text)  # present only in old
    old_lines.extend(new_lines[cursor:])
    return "\n".join(old_lines) + ("\n" if old_lines else "")
