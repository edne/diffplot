# diffplot

Generates a **deterministic SVG diagram** of *proposed changes* to a Python codebase:
which modules are **present** vs proposed to be **added / removed / modified** (hence
*diff*).

It is a **tool**, not an LLM skill: designed to be driven even by minimally-capable agents.
The agent supplies only a small JSON manifest; diffplot does module discovery, layout,
rendering and validation itself — all deterministic.

- **Standard library only** (no dependencies). Runs anywhere with Python ≥ 3.12.
- **Byte-identical output**: same (codebase + manifest) → the exact same SVG.
- **Always-valid SVG**: the emitted file is re-parsed as XML before being written.

![example](etc/example.svg)

## Model

- The tool **scans** a root directory and discovers the existing `.py` modules (ignoring
  `__pycache__` and hidden entries). Anything discovered and not named in the manifest is
  **`present`**.
- One **container** per top-level directory; modules in subpackages appear as cards with
  their relative name (e.g. `sub/io.py`). Modules in the root go in the `(root)` container.
- A brand-new top-level package (all its cards `add`, directory not yet on disk) is drawn
  as a dashed green container.

## Installation

Install the CLI as a standalone tool (isolated venv, shim on your PATH):

```bash
uv tool install .          # from a checkout
# or:  uv tool install diffplot   # once published
```

This puts `diffplot` in `~/.local/bin` (already on PATH, and inherited by Claude Code
subagents and background runs). Verify with `diffplot --help`.

### Make it usable by Claude Code

This repo ships a skill at [`.claude/skills/diffplot/`](.claude/skills/diffplot/SKILL.md)
that teaches Claude when and how to drive the tool. To make it available in **all** your
projects, symlink it into your personal skills directory:

```bash
ln -s "$PWD/.claude/skills/diffplot" ~/.claude/skills/diffplot
```

(Or copy it. For a single project, drop it under that project's `.claude/skills/`.)

Optionally, allowlist the command so it runs without permission prompts — add to
`~/.claude/settings.json` (all projects) or a project's `.claude/settings.json`:

```json
{ "permissions": { "allow": ["Bash(diffplot *)"] } }
```

## Usage

```bash
# 1. See what exists (to write the manifest)
diffplot scan src

# 1b. See a module's symbols (for path::Symbol selectors)
diffplot symbols src pkg/mod.py

# 2. Validate a manifest against the codebase
diffplot validate src --manifest changes.json

# 3. Render the diagram
diffplot render src --manifest changes.json --out diff.svg
```

Without installing, from a checkout:

```bash
PYTHONPATH=src python3 -m diffplot.cli render src --manifest changes.json --out diff.svg
# or
python3 main.py render src --manifest changes.json --out diff.svg
```

The manifest can come from stdin with `--manifest -`; the SVG goes to stdout if you omit
`--out`.

## Manifest format

```json
{
  "title": "optional",
  "subtitle": "optional (default: +N/~N/−N counts)",
  "changes": [
    {"path": "pkg/mod.py", "status": "add|remove|modify", "note": "optional one-liner"}
  ]
}
```

- `path` is relative to the root and must point to a `.py` module.
- Unlisted modules are automatically `present`; listing `present` is redundant (emits a
  warning).
- Validation rules: `modify`/`remove` require the file to **exist**; `add` requires it to
  **not** exist; no absolute or `..` paths; no duplicates. **All** errors are collected at
  once.

### Symbol level (classes / functions / methods)

A `path` can point to a **symbol** inside a module with the `::` selector:

```json
{"path": "pkg/api.py::Client.run", "status": "modify", "note": "retry"}
{"path": "pkg/api.py::legacy",     "status": "remove"}
{"path": "pkg/api.py::parse()",    "status": "add"}
```

- diffplot **AST-parses** the module. Only modules with at least one symbol-level change
  are **expanded**; the others stay compact cards.
- By default an expanded card shows **only the changed symbols** (add/remove/modify) — on
  large modules listing everything is noisy — plus the header of the class that owns a
  changed method (so the indentation stays meaningful). With `--all-symbols` all `present`
  siblings are shown as context too.
- Granularity: top-level functions and classes, plus methods (qualified name
  `Class.method`).
- **Kind** rendering: classes are header rows, their methods are indented underneath (short
  name, no `Class.` prefix), top-level functions stay flush left.
- Each function/method shows the **signature** extracted from the AST: parameters are shown
  by **type** (names and defaults omitted, module qualifiers stripped — `model.Symbol` →
  `Symbol`, `self`/`cls` dropped from methods) plus the return type. Long signatures **wrap**
  (no truncation) and the card grows taller. Also visible via `diffplot symbols`.
- Classes show their **bases inline** (inheritance): `ManifestError(Exception)` (qualifiers
  stripped, implicit `object` omitted).
- **API visibility**: **internal** symbols have a dimmed (grey) name; "public" is defined by
  `__all__` if present, otherwise by the underscore convention (dunders like `__init__`
  count as public). The status glyph stays colored.
- A module with symbol entries automatically becomes `modify` (or `add` if the file does
  not yet exist — in that case its symbols must all be declared as `add`, with the `()`
  marker to tell functions from classes).
- Validation: adding a symbol requires it to **not** exist; `modify`/`remove` require it to
  exist; no conflict between a module-level `add`/`remove` entry and symbol entries on the
  same file; modules that fail to parse (`SyntaxError`) are an error.

Use `diffplot symbols ROOT PATH` to list a module's addressable symbols.

A full example (modules + symbols) is in
[`etc/example-manifest.json`](etc/example-manifest.json).

### Import graph and blast-radius

diffplot AST-parses **all** modules and reconstructs the **internal** import graph (stdlib
and third-party dropped). Given the set of changed modules (`modify`/`remove`), it
highlights what is affected:

- **Impacted** modules get the `↯` tag — strong for direct importers (1-hop), faint for
  transitive ones (along the chain).
- An **arrow** connects each direct importer to the changed module; the arrow toward a
  `remove`d module is rose (a *dangling* import).
- A module that is removed but still imported by a surviving one emits a **warning** (it
  does not block the render).

When impact is on, within each package the modules are ordered by **import dependency**
(imported modules sit higher, importers lower), so the arrows — drawn as Bézier curves —
tend to flow in the same direction. With `--no-impact` the order falls back to alphabetical.

On **changed and impacted** modules the **metrics** also appear:
- **fan-in/fan-out** at the bottom-right of the card (`↓N ↑M`): the module's coupling
  (↓ = how many modules import it, ↑ = how many it imports).
- **size (LOC)** at the granularity of the change: the **module total** at the bottom-left
  on non-expanded cards; the **size of each symbol** (number to the right of the row) on
  expanded cards. The number of the **largest symbols** is bold, so substantial changes
  stand out.

Metrics derive from the graph, so they follow `--no-impact`.

The analysis is automatic when a manifest is present; use `--no-impact` for the "flat" diff.
To inspect the graph on its own:

```bash
diffplot imports src                      # dependency graph (JSON)
diffplot imports src --manifest changes.json   # + impacted modules (with level) and dangling
```

Stated limits: dynamic imports (`importlib`) are invisible; `import *` resolves to its
module; imports inside functions / `TYPE_CHECKING` blocks are included.

## Reading from a git diff

Instead of hand-writing a manifest, point diffplot at a **unified diff** and it derives
the change-set automatically — which makes it a handy human CLI:

```bash
git diff | diffplot render src --diff -              # working-tree changes
git diff --staged | diffplot render src --diff -     # staged changes
git diff main...HEAD | diffplot render src --diff -  # a branch / PR
```

`--diff` takes a diff file or `-` for stdin, and is mutually exclusive with `--manifest`.
diffplot does **not** run git itself — you pipe the diff in, so any source works.

**Model:** ROOT on disk is treated as the **post-change** tree (e.g. your working tree);
the diff is what produced it. The change-set is authoritative, so the manifest existence
rules are skipped. For each changed `.py` file diffplot reconstructs the pre-change source
**in memory** (reverse-applying the hunks — it never writes to your files) and diffs the
two ASTs:

- added / removed / modified symbols are detected per function/class/method, with their
  signatures (removed symbols keep the signature from the reconstructed old version);
- a whole new file becomes an expanded `add` card; a deleted file a compact `remove` card;
- a renamed file becomes `modify` with a `renamed from X` note.

**Limits:** non-`.py` and binary files are ignored. If a hunk's context does not match the
file on disk (a stale diff, or ROOT is not the post-change tree) diffplot fails with a
clear error rather than guessing. A file renamed *and* edited expands to show its symbol
changes, and the `renamed from` note is currently shown only on pure renames. A brand-new
top-level *package* does not get the dashed-green container outline on this path (its
directory already exists on disk), though its modules still render as green `add` cards.

## Statuses and palette (light theme)

| Status | Glyph | Color (fill / stroke) |
|---|---|---|
| present | ✓ | `#cffafe` / `#0891b2` (cyan) |
| add | + | `#d1fae5` / `#059669` (green) |
| modify | ~ | `#fffbeb` / `#d97706` (amber, dashed) |
| remove | − | `#fef2f2` / `#e11d48` (rose, dashed) |

## Exit codes

`0` ok · `1` usage / invalid root · `2` manifest validation error · `3` emitted-SVG
self-validation failed · `4` I/O error.

## Tests

```bash
python3 -m unittest discover -s tests
```
