"""Integration tests for the git-diff input path (difftomanifest + CLI --diff)."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
import xml.dom.minidom as minidom
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from diffplot import difftomanifest, imports as imports_mod, model  # noqa: E402

# Post-change tree: m.py modified (parse body + new helper), gone.py deleted (absent),
# new.py added.
M_NEW = "def parse():\n    return 1\n\n\ndef helper():\n    pass\n"
NEW_NEW = "def added():\n    pass\n"

DIFF = """\
diff --git a/m.py b/m.py
index abc1234..def5678 100644
--- a/m.py
+++ b/m.py
@@ -1,2 +1,6 @@
 def parse():
-    return 0
+    return 1
+
+
+def helper():
+    pass
diff --git a/new.py b/new.py
new file mode 100644
index 0000000..abc1234
--- /dev/null
+++ b/new.py
@@ -0,0 +1,2 @@
+def added():
+    pass
diff --git a/gone.py b/gone.py
deleted file mode 100644
index abc1234..0000000
--- a/gone.py
+++ /dev/null
@@ -1,2 +0,0 @@
-def old():
-    pass
"""


def make_post_change_tree(base: Path) -> Path:
    (base / "m.py").write_text(M_NEW, encoding="utf-8")
    (base / "new.py").write_text(NEW_NEW, encoding="utf-8")
    # gone.py intentionally absent (already deleted on disk)
    return base


class ChangeSetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_post_change_tree(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_module_level_statuses(self):
        cs = difftomanifest.changeset_from_diff(self.root, DIFF)
        self.assertEqual(cs.module_level.get("new.py"), (model.ADD, ""))
        self.assertEqual(cs.module_level.get("gone.py"), (model.REMOVE, ""))
        self.assertNotIn("m.py", cs.module_level)  # modify driven by symbol rows

    def test_modified_file_symbol_rows(self):
        cs = difftomanifest.changeset_from_diff(self.root, DIFF)
        by_qual = {s.qualname: s for s in cs.symbols_by_module["m.py"]}
        self.assertEqual(by_qual["parse"].status, model.MODIFY)
        self.assertEqual(by_qual["parse"].signature, "()")  # from new AST (no annotations in M_NEW)
        self.assertEqual(by_qual["helper"].status, model.ADD)

    def test_removed_symbol_keeps_signature(self):
        # a function removed from a SURVIVING file shows as a remove row WITH its old sig
        new_src = "def keep():\n    pass\n"
        (self.root / "s.py").write_text(new_src, encoding="utf-8")
        diff = (
            "diff --git a/s.py b/s.py\n"
            "index abc..def 100644\n"
            "--- a/s.py\n"
            "+++ b/s.py\n"
            "@@ -1,4 +1,2 @@\n"
            " def keep():\n"
            "     pass\n"
            "-def gone(x: int) -> bool:\n"
            "-    return True\n"
        )
        cs = difftomanifest.changeset_from_diff(self.root, diff)
        by_qual = {s.qualname: s for s in cs.symbols_by_module["s.py"]}
        self.assertEqual(by_qual["gone"].status, model.REMOVE)
        self.assertEqual(by_qual["gone"].signature, "(int) -> bool")  # from reconstructed old AST

    def test_added_file_expanded_with_symbols(self):
        cs = difftomanifest.changeset_from_diff(self.root, DIFF)
        by_qual = {s.qualname: s for s in cs.symbols_by_module["new.py"]}
        self.assertEqual(by_qual["added"].status, model.ADD)


class DiffCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_post_change_tree(Path(self.tmp.name))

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

    def test_render_from_diff_stdin(self):
        r = self._run(["render", str(self.root), "--diff", "-"], stdin=DIFF)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("<svg"))
        minidom.parseString(r.stdout)
        self.assertIn(">parse()<", r.stdout)   # expanded modified symbol (unannotated → "parse()")
        self.assertIn(">added()<", r.stdout)    # expanded added-file symbol

    def test_validate_from_diff_ok(self):
        r = self._run(["validate", str(self.root), "--diff", "-"], stdin=DIFF)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_manifest_and_diff_mutually_exclusive(self):
        r = self._run(["render", str(self.root), "--manifest", "-", "--diff", "-"], stdin=DIFF)
        self.assertEqual(r.returncode, 2)  # argparse usage error

    def test_stale_diff_exit_2(self):
        # diff whose context does not match the on-disk file → DiffApplyError → exit 2
        bad = (
            "diff --git a/m.py b/m.py\n"
            "--- a/m.py\n"
            "+++ b/m.py\n"
            "@@ -1,1 +1,1 @@\n"
            "-this line is not in the file\n"
            "+neither is this\n"
        )
        r = self._run(["render", str(self.root), "--diff", "-"], stdin=bad)
        self.assertEqual(r.returncode, 2)

    def test_deletion_dangling_warning(self):
        # a surviving module still imports the deleted module → dangling warning, even
        # though the deleted file is already gone from disk (blast-radius for deletions)
        (self.root / "core.py").write_text("import gone\n", encoding="utf-8")
        r = self._run(["render", str(self.root), "--diff", "-"], stdin=DIFF)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("'gone.py' is removed but still imported by 'core.py'", r.stderr)

    def test_no_impact_skips_dangling(self):
        (self.root / "core.py").write_text("import gone\n", encoding="utf-8")
        r = self._run(["render", str(self.root), "--diff", "-", "--no-impact"], stdin=DIFF)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("still imported", r.stderr)


class ImportsExtraResolvableTests(unittest.TestCase):
    """The git-diff path keeps deleted modules resolvable so their dangling edge survives."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "core.py").write_text("import gone\n", encoding="utf-8")  # imports a since-deleted module

    def tearDown(self):
        self.tmp.cleanup()

    def test_edge_dropped_without_extra_resolvable(self):
        g = imports_mod.build_graph(self.root)  # gone.py not on disk → edge dropped
        self.assertNotIn(("core.py", "gone.py"), g.edges)

    def test_edge_kept_with_extra_resolvable(self):
        g = imports_mod.build_graph(self.root, extra_resolvable=frozenset({"gone.py"}))
        self.assertIn(("core.py", "gone.py"), g.edges)


if __name__ == "__main__":
    unittest.main()
