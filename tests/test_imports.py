"""Tests for the import graph + blast-radius (impact) feature."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import xml.dom.minidom as minidom
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from diffplot import imports, layout, overlay, render  # noqa: E402

FILES = {
    "pkg/__init__.py": "",
    "pkg/core.py": "def f():\n    pass\n",
    "pkg/util.py": "from . import core\n",
    "pkg/api.py": "from .util import x\nimport pkg.core\n",
    "pkg/sub/__init__.py": "",
    "pkg/sub/io.py": "from .. import core\n",
    "top.py": "import os\nfrom pkg import api\n",
}


def make_codebase(base: Path) -> Path:
    for rel, src in FILES.items():
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")
    return base


class GraphTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_codebase(Path(self.tmp.name))
        self.g = imports.build_graph(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_relative_and_absolute_edges(self):
        self.assertIn(("pkg/util.py", "pkg/core.py"), self.g.edges)
        self.assertIn(("pkg/api.py", "pkg/util.py"), self.g.edges)
        self.assertIn(("pkg/api.py", "pkg/core.py"), self.g.edges)  # import pkg.core
        self.assertIn(("pkg/sub/io.py", "pkg/core.py"), self.g.edges)  # from .. import core
        self.assertIn(("top.py", "pkg/api.py"), self.g.edges)

    def test_external_imports_dropped(self):
        self.assertFalse(any("os" in dep for _, dep in self.g.edges))

    def test_no_self_edges(self):
        self.assertFalse(any(i == d for i, d in self.g.edges))

    def test_importers_of(self):
        self.assertEqual(
            self.g.importers_of("pkg/core.py"),
            frozenset({"pkg/util.py", "pkg/api.py", "pkg/sub/io.py"}),
        )

    def test_unparsable_recorded(self):
        (self.root / "pkg" / "broken.py").write_text("def (:\n", encoding="utf-8")
        g = imports.build_graph(self.root)
        self.assertIn("pkg/broken.py", g.unparsable)

    def test_deterministic(self):
        self.assertEqual(imports.build_graph(self.root), self.g)


class ImpactTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_codebase(Path(self.tmp.name))
        self.g = imports.build_graph(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_levels(self):
        imp = imports.impacted(self.g, {"pkg/core.py"})
        self.assertEqual(imp["pkg/util.py"], 1)
        self.assertEqual(imp["pkg/api.py"], 1)
        self.assertEqual(imp["pkg/sub/io.py"], 1)
        self.assertEqual(imp["top.py"], 2)  # top -> api -> core

    def test_changed_excluded(self):
        imp = imports.impacted(self.g, {"pkg/core.py"})
        self.assertNotIn("pkg/core.py", imp)

    def test_dangling(self):
        pairs = imports.dangling(self.g, {"pkg/core.py"})
        importers = {i for i, _ in pairs}
        self.assertEqual(importers, {"pkg/util.py", "pkg/api.py", "pkg/sub/io.py"})


class BuildImpactTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_codebase(Path(self.tmp.name))
        self.diagram = overlay.build_diagram(
            self.root, {"changes": [{"path": "pkg/core.py", "status": "modify"}]}
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _card(self, rel):
        for c in self.diagram.containers:
            for card in c.cards:
                if card.rel_path == rel:
                    return card
        return None

    def test_present_cards_tagged(self):
        self.assertEqual(self._card("pkg/util.py").impact, 1)
        self.assertEqual(self._card("top.py").impact, 2)

    def test_changed_card_not_tagged(self):
        self.assertEqual(self._card("pkg/core.py").impact, 0)

    def test_edges_point_to_changed(self):
        self.assertTrue(self.diagram.edges)
        self.assertTrue(all(dep == "pkg/core.py" for _, dep, _ in self.diagram.edges))

    def test_cards_ordered_by_import_dependency(self):
        pkg = next(c for c in self.diagram.containers if c.name == "pkg")
        rels = [c.rel_path for c in pkg.cards]
        # imported modules sit above their importers
        self.assertLess(rels.index("pkg/core.py"), rels.index("pkg/util.py"))
        self.assertLess(rels.index("pkg/util.py"), rels.index("pkg/api.py"))

    def test_no_impact_when_disabled(self):
        d = overlay.build_diagram(
            self.root,
            {"changes": [{"path": "pkg/core.py", "status": "modify"}]},
            compute_impact=False,
        )
        self.assertEqual(d.edges, [])
        self.assertTrue(all(c.impact == 0 for cont in d.containers for c in cont.cards))

    def test_dangling_edges_kind(self):
        d = overlay.build_diagram(
            self.root, {"changes": [{"path": "pkg/core.py", "status": "remove"}]}
        )
        kinds = {kind for _, _, kind in d.edges}
        self.assertEqual(kinds, {"dangling"})

    def test_metrics_on_changed_and_impacted(self):
        core = self._card("pkg/core.py")  # changed
        self.assertTrue(core.metrics)
        self.assertEqual(core.fan_in, 3)  # util, api, sub/io import core
        self.assertEqual(core.fan_out, 0)
        self.assertEqual(core.loc, 2)  # "def f():\n    pass\n"
        util = self._card("pkg/util.py")  # impacted
        self.assertTrue(util.metrics)
        self.assertEqual(util.fan_out, 1)

    def test_no_metrics_on_unrelated(self):
        init = self._card("pkg/__init__.py")
        self.assertFalse(init.metrics)  # neither changed nor impacted

    def test_no_metrics_without_impact(self):
        d = overlay.build_diagram(
            self.root, {"changes": [{"path": "pkg/core.py", "status": "modify"}]}, compute_impact=False
        )
        self.assertTrue(all(not c.metrics for cont in d.containers for c in cont.cards))


class ImpactRenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_codebase(Path(self.tmp.name))
        self.svg = render.render(
            layout.compute(
                overlay.build_diagram(
                    self.root, {"changes": [{"path": "pkg/core.py", "status": "modify"}]}
                )
            )
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_valid_xml(self):
        minidom.parseString(self.svg)

    def test_has_arrows_and_marker(self):
        self.assertIn("<defs>", self.svg)
        self.assertIn("marker-end", self.svg)

    def test_has_impact_tag_and_legend(self):
        self.assertIn("↯", self.svg)
        self.assertIn("impatto import", self.svg)

    def test_flat_when_no_impact(self):
        flat = render.render(
            layout.compute(
                overlay.build_diagram(
                    self.root,
                    {"changes": [{"path": "pkg/core.py", "status": "modify"}]},
                    compute_impact=False,
                )
            )
        )
        self.assertNotIn("marker-end", flat)
        self.assertNotIn("impatto import", flat)


class ImportsCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_codebase(Path(self.tmp.name))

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

    def test_imports_graph(self):
        r = self._run(["imports", str(self.root)])
        self.assertEqual(r.returncode, 0)
        data = json.loads(r.stdout)
        self.assertIn("pkg/core.py", data["dependencies"]["pkg/util.py"])

    def test_imports_with_manifest_impact(self):
        manifest = self.root / "m.json"
        manifest.write_text(json.dumps({"changes": [{"path": "pkg/core.py", "status": "remove"}]}))
        r = self._run(["imports", str(self.root), "--manifest", str(manifest)])
        self.assertEqual(r.returncode, 0)
        data = json.loads(r.stdout)
        self.assertEqual(data["impacted"]["pkg/util.py"], 1)
        self.assertTrue(data["dangling"])

    def test_render_no_impact_flag(self):
        manifest = self.root / "m.json"
        manifest.write_text(json.dumps({"changes": [{"path": "pkg/core.py", "status": "modify"}]}))
        r = self._run(["render", str(self.root), "--manifest", str(manifest), "--no-impact"])
        self.assertEqual(r.returncode, 0)
        self.assertNotIn("marker-end", r.stdout)

    def test_render_determinism_with_impact(self):
        manifest = self.root / "m.json"
        manifest.write_text(json.dumps({"changes": [{"path": "pkg/core.py", "status": "modify"}]}))
        a = self._run(["render", str(self.root), "--manifest", str(manifest)])
        b = self._run(["render", str(self.root), "--manifest", str(manifest)])
        self.assertEqual(a.stdout, b.stdout)


if __name__ == "__main__":
    unittest.main()
