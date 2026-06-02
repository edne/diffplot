"""Command-line interface: ``scan``, ``validate``, ``render``.

Designed so a minimal agent can drive it in two steps: ``diffplot scan ROOT`` to see
what exists, then ``diffplot render ROOT --manifest changes.json`` to draw the diff.

Exit codes: 0 ok · 1 usage/bad root · 2 manifest/path validation · 3 emitted-SVG
self-validation failed · 4 I/O error.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path, PurePosixPath

from . import difftomanifest, gitdiff
from . import imports as imports_mod
from . import layout, model, overlay, render, scan, symbols

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_VALIDATION = 2
EXIT_BAD_SVG = 3
EXIT_IO = 4


def _read_manifest_text(arg: str | None) -> str | None:
    """Resolve a path argument (``--manifest`` or ``--diff``) to text. None=absent, '-'=stdin."""
    if arg is None:
        return None
    if arg == "-":
        return sys.stdin.read()
    return Path(arg).read_text(encoding="utf-8")


def _write(out_arg: str | None, text: str) -> None:
    if out_arg is None or out_arg == "-":
        sys.stdout.write(text)
    else:
        Path(out_arg).write_text(text, encoding="utf-8")


def _emit(messages: list[str], kind: str) -> None:
    for m in messages:
        print(f"{kind}: {m}", file=sys.stderr)


def _cmd_scan(args: argparse.Namespace) -> int:
    tree = scan.scan_tree(Path(args.root))
    _write(args.out, json.dumps(tree, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    return EXIT_OK


def _cmd_symbols(args: argparse.Namespace) -> int:
    root = Path(args.root)
    if not root.is_dir():
        raise NotADirectoryError(f"not a directory: {root}")
    rel = PurePosixPath(args.path).as_posix()
    if PurePosixPath(rel).suffix != ".py":
        print(f"error: path '{rel}' must point to a .py module", file=sys.stderr)
        return EXIT_USAGE
    if not (root / rel).is_file():
        print(f"error: module '{rel}' not found under root", file=sys.stderr)
        return EXIT_USAGE
    try:
        syms = symbols.discover(root, rel)
    except symbols.SymbolParseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_VALIDATION
    data = [{"qualname": s.qualname, "kind": s.kind, "signature": s.signature} for s in syms]
    _write(args.out, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return EXIT_OK


def _load_and_validate(
    args: argparse.Namespace, graph: imports_mod.Graph | None = None
) -> tuple[Path, dict] | int:
    """Shared front half of validate/render. Returns (root, manifest) or an exit code."""
    root = Path(args.root)
    text = _read_manifest_text(args.manifest)
    manifest = overlay.load_manifest(text)
    errors, warnings = overlay.validate(manifest, root, graph=graph)
    _emit(warnings, "warning")
    if errors:
        _emit(errors, "error")
        return EXIT_VALIDATION
    return root, manifest


def _diff_changeset(
    root: Path, diff_arg: str, *, compute_impact: bool
) -> tuple[difftomanifest.ChangeSet, imports_mod.Graph | None]:
    """Build a :class:`ChangeSet` from a ``--diff`` argument and (when impact is on) the
    import graph. Deleted modules are kept resolvable so a surviving importer still yields
    a dangling edge. Emits the changeset's own warnings plus a dangling-import warning per
    surviving importer of a removed module, and returns ``(changeset, graph)``."""
    cs = difftomanifest.changeset_from_diff(root, _read_manifest_text(diff_arg))
    warnings = list(cs.warnings)
    graph: imports_mod.Graph | None = None
    if compute_impact:
        removed = {rel for rel, (st, _) in cs.module_level.items() if st == model.REMOVE}
        graph = imports_mod.build_graph(root, extra_resolvable=frozenset(removed))
        warnings += [
            f"'{rem}' is removed but still imported by '{importer}'"
            for importer, rem in imports_mod.dangling(graph, removed)
        ]
    _emit(warnings, "warning")
    return cs, graph


def _cmd_validate(args: argparse.Namespace) -> int:
    if args.diff is not None:
        _diff_changeset(Path(args.root), args.diff, compute_impact=True)
        print("OK", file=sys.stderr)
        return EXIT_OK
    result = _load_and_validate(args)
    if isinstance(result, int):
        return result
    print("OK", file=sys.stderr)
    return EXIT_OK


def _cmd_imports(args: argparse.Namespace) -> int:
    root = Path(args.root)
    if not root.is_dir():
        raise NotADirectoryError(f"not a directory: {root}")
    graph = imports_mod.build_graph(root)
    adjacency: dict[str, list[str]] = {}
    for importer, dep in sorted(graph.edges):
        adjacency.setdefault(importer, []).append(dep)
    data: dict[str, object] = {"dependencies": {k: sorted(v) for k, v in sorted(adjacency.items())}}
    if graph.unparsable:
        data["unparsable"] = list(graph.unparsable)
    if args.manifest:
        manifest = overlay.load_manifest(_read_manifest_text(args.manifest))
        errors, _ = overlay.validate(manifest, root, graph=graph)
        if errors:
            _emit(errors, "error")
            return EXIT_VALIDATION
        diagram = overlay.build_diagram(root, manifest, graph=graph, compute_impact=False)
        cards = {c.rel_path: c for cont in diagram.containers for c in cont.cards}
        changed = {r for r, c in cards.items() if c.status in (model.MODIFY, model.REMOVE)}
        removed = {r for r, c in cards.items() if c.status == model.REMOVE}
        data["impacted"] = imports_mod.impacted(graph, changed)
        data["dangling"] = [
            {"importer": i, "removed": r} for i, r in imports_mod.dangling(graph, removed)
        ]
    _write(args.out, json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    return EXIT_OK


def _cmd_render(args: argparse.Namespace) -> int:
    root = Path(args.root)
    if args.diff is not None:
        cs, graph = _diff_changeset(root, args.diff, compute_impact=not args.no_impact)
        diagram = overlay.assemble(
            root,
            module_level=cs.module_level,
            symbols_by_module=cs.symbols_by_module,
            graph=graph,
            compute_impact=not args.no_impact,
        )
    else:
        graph = None if args.no_impact else imports_mod.build_graph(root)
        result = _load_and_validate(args, graph=graph)
        if isinstance(result, int):
            return result
        root, manifest = result
        diagram = overlay.build_diagram(
            root,
            manifest,
            graph=graph,
            compute_impact=not args.no_impact,
            symbols_context=args.all_symbols,
        )
    lay = layout.compute(diagram)
    try:
        svg = render.render(lay, validate=not args.no_validate)
    except Exception as exc:  # noqa: BLE001 — surface as a clean exit code
        print(f"error: emitted SVG failed validation: {exc}", file=sys.stderr)
        return EXIT_BAD_SVG
    _write(args.out, svg)
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="diffplot",
        description="Deterministic SVG diagrams of proposed changes to a Python codebase.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="dump the discovered module tree as JSON")
    p_scan.add_argument("root", help="codebase root to scan")
    p_scan.add_argument("--out", help="output file (default: stdout)")
    p_scan.set_defaults(func=_cmd_scan)

    p_imp = sub.add_parser("imports", help="dump the internal import graph (and change impact) as JSON")
    p_imp.add_argument("root", help="codebase root")
    p_imp.add_argument("--manifest", help="manifest JSON file, or '-' (adds impacted + dangling)")
    p_imp.add_argument("--out", help="output file (default: stdout)")
    p_imp.set_defaults(func=_cmd_imports)

    p_sym = sub.add_parser("symbols", help="dump the discoverable symbols of one module as JSON")
    p_sym.add_argument("root", help="codebase root")
    p_sym.add_argument("path", help="module path relative to root (e.g. pkg/mod.py)")
    p_sym.add_argument("--out", help="output file (default: stdout)")
    p_sym.set_defaults(func=_cmd_symbols)

    p_val = sub.add_parser("validate", help="validate a diff manifest against the codebase")
    p_val.add_argument("root", help="codebase root")
    src_val = p_val.add_mutually_exclusive_group()
    src_val.add_argument("--manifest", help="manifest JSON file, or '-' for stdin")
    src_val.add_argument("--diff", help="unified diff file, or '-' for stdin (derives the change-set)")
    p_val.set_defaults(func=_cmd_validate)

    p_render = sub.add_parser("render", help="render the diff diagram as SVG")
    p_render.add_argument("root", help="codebase root")
    src_render = p_render.add_mutually_exclusive_group()
    src_render.add_argument("--manifest", help="manifest JSON file, or '-' for stdin")
    src_render.add_argument("--diff", help="unified diff file, or '-' for stdin (derives the change-set)")
    p_render.add_argument("--out", help="output SVG file (default: stdout)")
    p_render.add_argument(
        "--no-validate", action="store_true", help="skip parsing the emitted SVG back as XML"
    )
    p_render.add_argument(
        "--no-impact", action="store_true", help="skip import-graph impact (flat module diff only)"
    )
    p_render.add_argument(
        "--all-symbols",
        action="store_true",
        help="in expanded modules show every symbol, not only the changed ones",
    )
    p_render.set_defaults(func=_cmd_render)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except overlay.ManifestError as exc:
        _emit(exc.errors, "error")
        return EXIT_VALIDATION
    except (gitdiff.DiffParseError, gitdiff.DiffApplyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_VALIDATION
    except NotADirectoryError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except (FileNotFoundError, IsADirectoryError, PermissionError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_IO


if __name__ == "__main__":
    raise SystemExit(main())
