---
name: diffplot
description: Visualize proposed changes to a Python codebase as an SVG diagram — modules and symbols added/removed/modified, plus import blast-radius. Use when planning or reviewing a refactor or feature and you want a picture of which modules and functions change and what they impact.
---

`diffplot` is a deterministic, stdlib-only CLI that turns a tiny JSON manifest of proposed
changes into a self-validated SVG. You (the agent) only write the manifest; the tool does
discovery, layout, the import-graph analysis, rendering and validation.

## Workflow

1. **Discover what exists** (so you address real paths/symbols):
   - `diffplot scan ROOT` → JSON tree of the modules under `ROOT`.
   - `diffplot symbols ROOT pkg/mod.py` → a module's classes / functions / methods, for
     the `::` selectors below.

2. **Write a small `changes.json`** — only the changes; unlisted modules are `present`:
   ```json
   {
     "title": "optional",
     "changes": [
       {"path": "pkg/mod.py", "status": "add|remove|modify", "note": "optional"},
       {"path": "pkg/api.py::Client.run", "status": "modify"}
     ]
   }
   ```
   - `path` is relative to `ROOT` and points to a `.py` module.
   - `path::Symbol` targets a class / function / method (`Class.method`); a `()` suffix on
     a *new* symbol marks it as a callable.
   - `modify`/`remove` require the target to exist; `add` requires it to not exist.

3. **Validate, then render**:
   - `diffplot validate ROOT --manifest changes.json`
   - `diffplot render ROOT --manifest changes.json --out diff.svg`
   - Manifest can be stdin (`--manifest -`); SVG goes to stdout if `--out` is omitted.

4. **Or skip the manifest — read a git diff directly** (when a diff already exists):
   - `git diff | diffplot render ROOT --diff -` derives the change-set from a unified diff.
   - ROOT on disk is taken as the post-change tree; the pre-change side is reconstructed in
     memory. Symbols added/removed/modified are detected automatically. Mutually exclusive
     with `--manifest`.

## What it draws automatically

- Modules grouped by directory; expanded cards for modules with symbol-level changes
  (only the changed symbols, with signatures, bases, and per-symbol size).
- Internal **import graph**: impacted modules (`↯`), 1-hop arrows toward changed modules,
  dangling-import warnings when a removed module is still imported, and fan-in/out + LOC
  metrics. Pass `--no-impact` for a flat module diff.

## Notes

- All manifest errors are collected at once. Exit codes: `0` ok · `1` usage · `2`
  validation · `3` emitted-SVG invalid · `4` I/O.
- Inspect the dependency graph on its own with `diffplot imports ROOT [--manifest M]`.
