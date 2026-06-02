"""Test suite for diffplot — stdlib unittest, no external deps.

Run from the repo root with:  python -m unittest discover -s tests
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import xml.dom.minidom as minidom
from pathlib import Path

# Make src/ importable without an install.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from diffplot import layout, model, overlay, render, scan  # noqa: E402


def make_codebase(base: Path) -> Path:
    """Create a small fixture codebase and return its root."""
    files = [
        "pkg/__init__.py",
        "pkg/core.py",
        "pkg/util.py",
        "pkg/sub/__init__.py",
        "pkg/sub/io.py",
        "tools/build.py",
        "top.py",
        "pkg/__pycache__/core.cpython-312.pyc",  # must be ignored
        ".hidden/secret.py",  # must be ignored
    ]
    for rel in files:
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("# fixture\n", encoding="utf-8")
    return base


CANONICAL_MANIFEST = {
    "title": "Fixture diff",
    "changes": [
        {"path": "pkg/core.py", "status": "modify", "note": "refactor"},
        {"path": "pkg/util.py", "status": "remove", "note": "dead code"},
        {"path": "pkg/new_feature.py", "status": "add", "note": "the feature"},
        {"path": "newpkg/__init__.py", "status": "add"},
        {"path": "newpkg/api.py", "status": "add", "note": "public api"},
    ],
}


class ScanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_codebase(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_discovers_only_real_modules(self):
        mods = scan.scan_modules(self.root)
        self.assertIn("pkg/core.py", mods)
        self.assertIn("pkg/sub/io.py", mods)
        self.assertIn("top.py", mods)

    def test_ignores_pycache_and_hidden(self):
        mods = scan.scan_modules(self.root)
        self.assertFalse(any("__pycache__" in m for m in mods))
        self.assertFalse(any(m.startswith(".hidden") for m in mods))

    def test_output_is_sorted_and_deterministic(self):
        a = scan.scan_modules(self.root)
        b = scan.scan_modules(self.root)
        self.assertEqual(a, b)
        self.assertEqual(list(a), sorted(a))

    def test_top_level_and_in_container_name(self):
        self.assertEqual(scan.top_level("pkg/sub/io.py"), "pkg")
        self.assertEqual(scan.top_level("top.py"), ".")
        self.assertEqual(scan.in_container_name("pkg/sub/io.py", "pkg"), "sub/io.py")
        self.assertEqual(scan.in_container_name("top.py", "."), "top.py")

    def test_scan_tree_groups_and_sorts(self):
        tree = scan.scan_tree(self.root)
        self.assertEqual(list(tree), sorted(tree))
        self.assertEqual(tree["."], ["top.py"])
        self.assertIn("sub/io.py", tree["pkg"])

    def test_bad_root_raises(self):
        with self.assertRaises(NotADirectoryError):
            scan.scan_modules(self.root / "pkg" / "core.py")


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_codebase(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def _errors(self, changes):
        errors, _ = overlay.validate({"changes": changes}, self.root)
        return errors

    def test_unknown_status_message(self):
        errors = self._errors([{"path": "pkg/core.py", "status": "addd"}])
        self.assertEqual(
            errors,
            ["changes[0]: unknown status 'addd' (expected: add, modify, present, remove)"],
        )

    def test_absolute_path_rejected(self):
        errors = self._errors([{"path": "/etc/passwd.py", "status": "add"}])
        self.assertTrue(any("must be relative" in e for e in errors))

    def test_parent_escape_rejected(self):
        errors = self._errors([{"path": "../evil.py", "status": "add"}])
        self.assertTrue(any("must not escape" in e for e in errors))

    def test_non_py_rejected(self):
        errors = self._errors([{"path": "pkg/core.txt", "status": "modify"}])
        self.assertTrue(any("must point to a .py module" in e for e in errors))

    def test_add_existing_rejected(self):
        errors = self._errors([{"path": "pkg/core.py", "status": "add"}])
        self.assertTrue(any("already exists" in e for e in errors))

    def test_modify_absent_rejected(self):
        errors = self._errors([{"path": "pkg/ghost.py", "status": "modify"}])
        self.assertTrue(any("does not exist" in e for e in errors))

    def test_remove_absent_rejected(self):
        errors = self._errors([{"path": "pkg/ghost.py", "status": "remove"}])
        self.assertTrue(any("does not exist" in e for e in errors))

    def test_duplicate_path_rejected(self):
        errors = self._errors(
            [
                {"path": "pkg/core.py", "status": "modify"},
                {"path": "pkg/core.py", "status": "remove"},
            ]
        )
        self.assertTrue(any("duplicate path" in e for e in errors))

    def test_present_is_warning_not_error(self):
        errors, warnings = overlay.validate(
            {"changes": [{"path": "pkg/core.py", "status": "present"}]}, self.root
        )
        self.assertEqual(errors, [])
        self.assertTrue(any("redundant" in w for w in warnings))

    def test_changes_not_a_list(self):
        errors, _ = overlay.validate({"changes": "nope"}, self.root)
        self.assertEqual(errors, ["'changes' must be a list"])

    def test_title_must_be_string(self):
        errors, _ = overlay.validate({"title": 5, "changes": []}, self.root)
        self.assertTrue(any("'title' must be a string" in e for e in errors))

    def test_canonical_manifest_is_valid(self):
        errors, _ = overlay.validate(CANONICAL_MANIFEST, self.root)
        self.assertEqual(errors, [])

    def test_collects_all_errors(self):
        errors = self._errors(
            [
                {"path": "pkg/core.py", "status": "add"},  # exists
                {"path": "pkg/ghost.py", "status": "remove"},  # absent
            ]
        )
        self.assertEqual(len(errors), 2)


class ManifestLoadTests(unittest.TestCase):
    def test_empty_means_no_changes(self):
        self.assertEqual(overlay.load_manifest(None), {})
        self.assertEqual(overlay.load_manifest("  "), {})

    def test_bad_json_raises(self):
        with self.assertRaises(overlay.ManifestError):
            overlay.load_manifest("{not json")

    def test_non_object_raises(self):
        with self.assertRaises(overlay.ManifestError):
            overlay.load_manifest("[1, 2, 3]")


class BuildDiagramTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_codebase(Path(self.tmp.name))
        self.diagram = overlay.build_diagram(self.root, CANONICAL_MANIFEST)

    def tearDown(self):
        self.tmp.cleanup()

    def _card(self, rel):
        for c in self.diagram.containers:
            for card in c.cards:
                if card.rel_path == rel:
                    return card
        return None

    def test_unlisted_module_is_present(self):
        self.assertEqual(self._card("pkg/__init__.py").status, model.PRESENT)

    def test_listed_statuses_applied(self):
        self.assertEqual(self._card("pkg/core.py").status, model.MODIFY)
        self.assertEqual(self._card("pkg/util.py").status, model.REMOVE)
        self.assertEqual(self._card("pkg/new_feature.py").status, model.ADD)

    def test_added_package_becomes_add_container(self):
        newpkg = [c for c in self.diagram.containers if c.name == "newpkg"]
        self.assertEqual(len(newpkg), 1)
        self.assertEqual(newpkg[0].status, model.ADD)

    def test_existing_package_stays_present_container(self):
        pkg = [c for c in self.diagram.containers if c.name == "pkg"][0]
        self.assertEqual(pkg.status, model.PRESENT)

    def test_default_subtitle_counts(self):
        d = overlay.build_diagram(self.root, {"changes": CANONICAL_MANIFEST["changes"]})
        self.assertEqual(d.subtitle, "+3 added · ~1 modified · −1 removed")

    def test_containers_and_cards_sorted(self):
        names = [c.name for c in self.diagram.containers]
        self.assertEqual(names, sorted(names))
        for c in self.diagram.containers:
            rels = [card.rel_path for card in c.cards]
            self.assertEqual(rels, sorted(rels))

    def test_assemble_accepts_prebuilt_symbols(self):
        sym = model.Symbol("foo", model.FUNCTION, model.ADD, "() -> int")
        d = overlay.assemble(
            self.root,
            module_level={},
            symbols_by_module={"pkg/core.py": [sym]},
            compute_impact=False,
        )
        card = None
        for c in d.containers:
            for cd in c.cards:
                if cd.rel_path == "pkg/core.py":
                    card = cd
        self.assertEqual(card.status, model.MODIFY)  # exists on disk → modify
        self.assertEqual([s.qualname for s in card.symbols], ["foo"])
        self.assertEqual(card.symbols[0].status, model.ADD)


def _rects_overlap(a, b) -> bool:
    return not (
        a.x + a.w <= b.x or b.x + b.w <= a.x or a.y + a.h <= b.y or b.y + b.h <= a.y
    )


class LayoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_codebase(Path(self.tmp.name))
        self.lay = layout.compute(overlay.build_diagram(self.root, CANONICAL_MANIFEST))

    def tearDown(self):
        self.tmp.cleanup()

    def test_cards_within_their_container(self):
        for box in self.lay.containers:
            for card in box.cards:
                self.assertGreaterEqual(card.x, box.x)
                self.assertGreaterEqual(card.y, box.y + layout.CONTAINER_HEADER - 1)
                self.assertLessEqual(card.x + card.w, box.x + box.w)
                self.assertLessEqual(card.y + card.h, box.y + box.h)

    def test_containers_within_canvas(self):
        for box in self.lay.containers:
            self.assertGreaterEqual(box.x, 0)
            self.assertGreaterEqual(box.y, 0)
            self.assertLessEqual(box.x + box.w, self.lay.width)
            self.assertLessEqual(box.y + box.h, self.lay.height)

    def test_no_card_overlap(self):
        all_cards = [c for box in self.lay.containers for c in box.cards]
        for i in range(len(all_cards)):
            for j in range(i + 1, len(all_cards)):
                self.assertFalse(
                    _rects_overlap(all_cards[i], all_cards[j]),
                    f"overlap {all_cards[i].card.rel_path} / {all_cards[j].card.rel_path}",
                )

    def test_empty_codebase_layout(self):
        with tempfile.TemporaryDirectory() as empty:
            lay = layout.compute(overlay.build_diagram(Path(empty), {}))
            self.assertEqual(lay.containers, [])
            self.assertTrue(lay.empty_note)


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_codebase(Path(self.tmp.name))
        self.lay = layout.compute(overlay.build_diagram(self.root, CANONICAL_MANIFEST))
        self.svg = render.render(self.lay)

    def tearDown(self):
        self.tmp.cleanup()

    def test_well_formed_xml(self):
        doc = minidom.parseString(self.svg)
        self.assertEqual(doc.documentElement.tagName, "svg")

    def test_has_white_background_first(self):
        first_rect = next(line for line in self.svg.split("\n") if "<rect" in line)
        self.assertIn('x="0" y="0"', first_rect)
        self.assertIn('fill="#ffffff"', first_rect)

    def test_uses_status_palette(self):
        for status, style in model.STYLE.items():
            self.assertIn(style.fill, self.svg, f"missing fill for {status}")

    def test_escapes_special_chars(self):
        d = model.Diagram(title="a & b < c", subtitle="x > y", containers=[])
        svg = render.render(layout.compute(d))
        self.assertIn("a &amp; b &lt; c", svg)
        minidom.parseString(svg)  # still valid

    def test_render_is_deterministic(self):
        self.assertEqual(render.render(self.lay), render.render(self.lay))

    def test_empty_codebase_renders_valid(self):
        with tempfile.TemporaryDirectory() as empty:
            svg = render.render(layout.compute(overlay.build_diagram(Path(empty), {})))
            minidom.parseString(svg)

    def test_long_paths_do_not_break_xml(self):
        deep = "a/" * 30 + "module.py"
        d = model.Diagram(
            title="t",
            subtitle="s",
            containers=[model.Container(name="a", cards=[model.Card(deep, deep, model.ADD, "x" * 200)])],
        )
        minidom.parseString(render.render(layout.compute(d)))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_codebase(Path(self.tmp.name))
        self.manifest = self.root / "m.json"
        self.manifest.write_text(json.dumps(CANONICAL_MANIFEST), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, args, stdin=None):
        return subprocess.run(
            [sys.executable, "-m", "diffplot.cli", *args],
            cwd=ROOT,
            env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"},
            input=stdin,
            capture_output=True,
            text=True,
        )

    def test_scan_emits_json(self):
        r = self._run(["scan", str(self.root)])
        self.assertEqual(r.returncode, 0)
        self.assertIn("pkg", json.loads(r.stdout))

    def test_validate_ok(self):
        r = self._run(["validate", str(self.root), "--manifest", str(self.manifest)])
        self.assertEqual(r.returncode, 0)

    def test_validate_error_exit_2(self):
        bad = self.root / "bad.json"
        bad.write_text(json.dumps({"changes": [{"path": "pkg/ghost.py", "status": "remove"}]}))
        r = self._run(["validate", str(self.root), "--manifest", str(bad)])
        self.assertEqual(r.returncode, 2)

    def test_render_to_stdout(self):
        r = self._run(["render", str(self.root), "--manifest", str(self.manifest)])
        self.assertEqual(r.returncode, 0)
        self.assertTrue(r.stdout.startswith("<svg"))
        minidom.parseString(r.stdout)

    def test_render_manifest_from_stdin(self):
        r = self._run(
            ["render", str(self.root), "--manifest", "-"],
            stdin=json.dumps(CANONICAL_MANIFEST),
        )
        self.assertEqual(r.returncode, 0)
        self.assertTrue(r.stdout.startswith("<svg"))

    def test_bad_root_exit_1(self):
        r = self._run(["scan", str(self.root / "nope")])
        self.assertEqual(r.returncode, 1)

    def test_render_determinism_across_processes(self):
        a = self._run(["render", str(self.root), "--manifest", str(self.manifest)])
        b = self._run(["render", str(self.root), "--manifest", str(self.manifest)])
        self.assertEqual(a.stdout, b.stdout)


if __name__ == "__main__":
    unittest.main()
