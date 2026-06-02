"""Tests for the unified-diff parser and reverse-apply (gitdiff module)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from diffplot import gitdiff  # noqa: E402

MODIFY_DIFF = """\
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
"""

ADD_DIFF = """\
diff --git a/new.py b/new.py
new file mode 100644
index 0000000..abc1234
--- /dev/null
+++ b/new.py
@@ -0,0 +1,2 @@
+def added():
+    pass
"""

DELETE_DIFF = """\
diff --git a/gone.py b/gone.py
deleted file mode 100644
index abc1234..0000000
--- a/gone.py
+++ /dev/null
@@ -1,2 +0,0 @@
-def old():
-    pass
"""

RENAME_DIFF = """\
diff --git a/old_name.py b/new_name.py
similarity index 100%
rename from old_name.py
rename to new_name.py
"""

NON_PY_DIFF = """\
diff --git a/README.md b/README.md
index abc1234..def5678 100644
--- a/README.md
+++ b/README.md
@@ -1 +1 @@
-old
+new
"""


class ParseTests(unittest.TestCase):
    def test_modify_paths_and_type(self):
        (fc,) = gitdiff.parse(MODIFY_DIFF)
        self.assertEqual(fc.change_type, gitdiff.MODIFY)
        self.assertEqual(fc.old_path, "m.py")
        self.assertEqual(fc.new_path, "m.py")

    def test_modify_hunk_counts_and_markers(self):
        (fc,) = gitdiff.parse(MODIFY_DIFF)
        (h,) = fc.hunks
        self.assertEqual((h.old_start, h.old_count, h.new_start, h.new_count), (1, 2, 1, 6))
        markers = [m for m, _ in h.lines]
        self.assertEqual(markers, [" ", "-", "+", "+", "+", "+", "+"])

    def test_modify_hunk_line_text(self):
        (fc,) = gitdiff.parse(MODIFY_DIFF)
        (h,) = fc.hunks
        texts = [t for _, t in h.lines]
        self.assertEqual(texts[0], "def parse():")
        self.assertEqual(texts[1], "    return 0")
        self.assertEqual(texts[2], "    return 1")

    def test_no_newline_marker_skipped(self):
        diff = (
            "diff --git a/m.py b/m.py\n"
            "--- a/m.py\n"
            "+++ b/m.py\n"
            "@@ -1 +1 @@\n"
            "-old\n"
            "\\ No newline at end of file\n"
            "+new\n"
            "\\ No newline at end of file\n"
        )
        (fc,) = gitdiff.parse(diff)
        (h,) = fc.hunks
        self.assertEqual([m for m, _ in h.lines], ["-", "+"])  # the "\" lines are dropped

    def test_add_file(self):
        (fc,) = gitdiff.parse(ADD_DIFF)
        self.assertEqual(fc.change_type, gitdiff.ADD)
        self.assertIsNone(fc.old_path)
        self.assertEqual(fc.new_path, "new.py")

    def test_delete_file(self):
        (fc,) = gitdiff.parse(DELETE_DIFF)
        self.assertEqual(fc.change_type, gitdiff.DELETE)
        self.assertEqual(fc.old_path, "gone.py")
        self.assertIsNone(fc.new_path)

    def test_rename_no_hunks(self):
        (fc,) = gitdiff.parse(RENAME_DIFF)
        self.assertEqual(fc.change_type, gitdiff.RENAME)
        self.assertEqual(fc.old_path, "old_name.py")
        self.assertEqual(fc.new_path, "new_name.py")
        self.assertEqual(fc.hunks, ())

    def test_non_py_skipped(self):
        self.assertEqual(gitdiff.parse(NON_PY_DIFF), [])

    def test_multiple_files(self):
        changes = gitdiff.parse(MODIFY_DIFF + ADD_DIFF + DELETE_DIFF)
        self.assertEqual([c.change_type for c in changes], [gitdiff.MODIFY, gitdiff.ADD, gitdiff.DELETE])

    def test_empty_input(self):
        self.assertEqual(gitdiff.parse(""), [])

    def test_one_sided_rename_rejected(self):
        diff = (
            "diff --git a/old.py b/new.py\n"
            "similarity index 100%\n"
            "rename from old.py\n"  # no matching "rename to"
        )
        with self.assertRaises(gitdiff.DiffParseError):
            gitdiff.parse(diff)


class ReconstructTests(unittest.TestCase):
    NEW_SRC = "def parse():\n    return 1\n\n\ndef helper():\n    pass\n"

    def test_reconstruct_old_from_modify(self):
        (fc,) = gitdiff.parse(MODIFY_DIFF)
        old = gitdiff.reconstruct_old(self.NEW_SRC, fc)
        self.assertEqual(old, "def parse():\n    return 0\n")

    def test_no_hunks_returns_unchanged(self):
        (fc,) = gitdiff.parse(RENAME_DIFF)
        self.assertEqual(gitdiff.reconstruct_old(self.NEW_SRC, fc), self.NEW_SRC)

    def test_context_mismatch_raises(self):
        (fc,) = gitdiff.parse(MODIFY_DIFF)
        with self.assertRaises(gitdiff.DiffApplyError):
            gitdiff.reconstruct_old("totally different content\n", fc)

    def test_reconstruct_old_multiple_hunks(self):
        # two separate hunks in one file: cursor must advance correctly across both
        new_src = "a = 1\nb = 2\nc = 3\nd = 4\ne = 5\n"
        diff = (
            "diff --git a/x.py b/x.py\n"
            "--- a/x.py\n"
            "+++ b/x.py\n"
            "@@ -1,2 +1,2 @@\n"
            " a = 1\n"
            "-b = 0\n"
            "+b = 2\n"
            "@@ -4,2 +4,2 @@\n"
            " d = 4\n"
            "-e = 0\n"
            "+e = 5\n"
        )
        (fc,) = gitdiff.parse(diff)
        old = gitdiff.reconstruct_old(new_src, fc)
        self.assertEqual(old, "a = 1\nb = 0\nc = 3\nd = 4\ne = 0\n")


if __name__ == "__main__":
    unittest.main()
