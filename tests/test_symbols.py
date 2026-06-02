"""Tests for the symbol-level diff feature (classes / functions / methods)."""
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

from diffplot import layout, model, overlay, render, symbols  # noqa: E402

API_SRC = '''\
class Client:
    def run(self):
        pass

    def close(self):
        pass


def parse():
    pass


def helper():
    pass
'''


TYPED_SRC = '''\
def build(p: Path, n: int = 0) -> bool:
    return True


def make(x: pkg.mod.Thing) -> list[helpers.Node]:
    pass


def _internal() -> None:
    pass


class Svc:
    def run(self, opts: dict[str, int]) -> None:
        pass


class Widget(Svc):
    pass


class Model(pkg.base.Base, Mixin):
    pass


class Plain(object):
    pass
'''

API2_SRC = '''\
__all__ = ["public_fn"]


def public_fn():
    pass


def helper_fn():
    pass


def _private():
    pass
'''


def make_codebase(base: Path) -> Path:
    (base / "pkg").mkdir(parents=True)
    (base / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (base / "pkg" / "api.py").write_text(API_SRC, encoding="utf-8")
    (base / "pkg" / "typed.py").write_text(TYPED_SRC, encoding="utf-8")
    (base / "pkg" / "api2.py").write_text(API2_SRC, encoding="utf-8")
    (base / "pkg" / "broken.py").write_text("def (:\n", encoding="utf-8")
    return base


class DiscoverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_codebase(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_discovers_classes_functions_methods(self):
        syms = symbols.discover(self.root, "pkg/api.py")
        quals = [s.qualname for s in syms]
        self.assertEqual(quals, ["Client", "Client.close", "Client.run", "helper", "parse"])

    def test_kinds_and_signature(self):
        by_qual = {s.qualname: s for s in symbols.discover(self.root, "pkg/api.py")}
        self.assertEqual(by_qual["Client"].kind, model.CLASS)
        self.assertEqual(by_qual["Client"].signature, "")
        self.assertEqual(by_qual["Client.run"].kind, model.METHOD)
        self.assertEqual(by_qual["Client.run"].signature, "()")  # self dropped
        self.assertEqual(by_qual["parse"].kind, model.FUNCTION)
        self.assertEqual(by_qual["parse"].signature, "()")

    def test_all_present(self):
        self.assertTrue(all(s.status == model.PRESENT for s in symbols.discover(self.root, "pkg/api.py")))

    def test_types_only_signature_and_qualifier_stripping(self):
        by_qual = {s.qualname: s for s in symbols.discover(self.root, "pkg/typed.py")}
        self.assertEqual(by_qual["build"].signature, "(Path, int) -> bool")  # names + defaults dropped
        self.assertEqual(by_qual["make"].signature, "(Thing) -> list[Node]")  # qualifiers stripped
        self.assertEqual(by_qual["Svc.run"].signature, "(dict[str, int]) -> None")  # self dropped

    def test_bases_inline_and_stripped(self):
        by_qual = {s.qualname: s for s in symbols.discover(self.root, "pkg/typed.py")}
        self.assertEqual(by_qual["Widget"].bases, "(Svc)")
        self.assertEqual(by_qual["Model"].bases, "(Base, Mixin)")  # qualifiers stripped
        self.assertEqual(by_qual["Plain"].bases, "")  # implicit object dropped

    def test_visibility_by_underscore(self):
        by_qual = {s.qualname: s for s in symbols.discover(self.root, "pkg/typed.py")}
        self.assertTrue(by_qual["build"].public)
        self.assertFalse(by_qual["_internal"].public)

    def test_symbol_loc(self):
        by_qual = {s.qualname: s for s in symbols.discover(self.root, "pkg/api.py")}
        self.assertEqual(by_qual["Client.run"].loc, 2)  # def + body line
        self.assertEqual(by_qual["parse"].loc, 2)
        self.assertGreaterEqual(by_qual["Client"].loc, 5)  # whole class span

    def test_visibility_by_dunder_all(self):
        by_qual = {s.qualname: s for s in symbols.discover(self.root, "pkg/api2.py")}
        self.assertTrue(by_qual["public_fn"].public)
        self.assertFalse(by_qual["helper_fn"].public)  # not listed in __all__
        self.assertFalse(by_qual["_private"].public)

    def test_syntax_error_raises(self):
        with self.assertRaises(symbols.SymbolParseError):
            symbols.discover(self.root, "pkg/broken.py")

    def test_deterministic(self):
        self.assertEqual(symbols.discover(self.root, "pkg/api.py"), symbols.discover(self.root, "pkg/api.py"))


class SelectorTests(unittest.TestCase):
    def test_no_selector(self):
        self.assertEqual(symbols.parse_selector("a.py"), ("a.py", None, False))

    def test_plain_symbol(self):
        self.assertEqual(symbols.parse_selector("a.py::Foo"), ("a.py", "Foo", False))

    def test_callable_marker(self):
        self.assertEqual(symbols.parse_selector("a.py::parse()"), ("a.py", "parse", True))

    def test_qualified_method(self):
        self.assertEqual(symbols.parse_selector("a.py::Foo.bar"), ("a.py", "Foo.bar", False))

    def test_problem_double_selector(self):
        self.assertIn("more than one", symbols.selector_problem("a.py::x::y"))

    def test_problem_empty_symbol(self):
        self.assertIn("empty symbol", symbols.selector_problem("a.py::"))

    def test_problem_invalid_segment(self):
        self.assertIn("invalid symbol segment", symbols.selector_problem("a.py::1bad"))

    def test_problem_none_for_valid(self):
        self.assertIsNone(symbols.selector_problem("a.py::Foo.bar"))
        self.assertIsNone(symbols.selector_problem("a.py"))


class SymbolValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_codebase(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def _errors(self, changes):
        errors, _ = overlay.validate({"changes": changes}, self.root)
        return errors

    def test_valid_symbol_modify(self):
        self.assertEqual(self._errors([{"path": "pkg/api.py::parse", "status": "modify"}]), [])

    def test_add_existing_symbol_rejected(self):
        errors = self._errors([{"path": "pkg/api.py::parse", "status": "add"}])
        self.assertTrue(any("already exists" in e for e in errors))

    def test_modify_absent_symbol_rejected(self):
        errors = self._errors([{"path": "pkg/api.py::ghost", "status": "modify"}])
        self.assertTrue(any("not found in module" in e for e in errors))

    def test_method_selector_valid(self):
        self.assertEqual(self._errors([{"path": "pkg/api.py::Client.run", "status": "remove"}]), [])

    def test_new_module_add_symbol_ok(self):
        self.assertEqual(self._errors([{"path": "pkg/new.py::Thing", "status": "add"}]), [])

    def test_new_module_modify_symbol_rejected(self):
        errors = self._errors([{"path": "pkg/new.py::Thing", "status": "modify"}])
        self.assertTrue(any("does not exist on disk" in e for e in errors))

    def test_conflict_module_remove_plus_symbol(self):
        errors = self._errors(
            [
                {"path": "pkg/api.py", "status": "remove"},
                {"path": "pkg/api.py::parse", "status": "modify"},
            ]
        )
        self.assertTrue(any("both a module-level" in e for e in errors))

    def test_syntax_error_module_rejected(self):
        errors = self._errors([{"path": "pkg/broken.py::x", "status": "modify"}])
        self.assertTrue(any("cannot parse" in e for e in errors))

    def test_malformed_selector_rejected(self):
        errors = self._errors([{"path": "pkg/api.py::", "status": "modify"}])
        self.assertTrue(any("empty symbol" in e for e in errors))

    def test_duplicate_selector_rejected(self):
        errors = self._errors(
            [
                {"path": "pkg/api.py::parse", "status": "modify"},
                {"path": "pkg/api.py::parse", "status": "remove"},
            ]
        )
        self.assertTrue(any("duplicate" in e for e in errors))


class SymbolBuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_codebase(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def _card(self, diagram, rel):
        for c in diagram.containers:
            for card in c.cards:
                if card.rel_path == rel:
                    return card
        return None

    def test_default_shows_only_changed(self):
        d = overlay.build_diagram(
            self.root,
            {"changes": [
                {"path": "pkg/api.py::parse", "status": "modify"},
                {"path": "pkg/api.py::newfn()", "status": "add"},
            ]},
        )
        card = self._card(d, "pkg/api.py")
        self.assertEqual(card.status, model.MODIFY)
        by_qual = {s.qualname: s for s in card.symbols}
        # only the changed symbols — unchanged siblings hidden
        self.assertEqual(set(by_qual), {"parse", "newfn"})
        self.assertEqual(by_qual["parse"].status, model.MODIFY)
        self.assertEqual(by_qual["newfn"].status, model.ADD)
        self.assertEqual(by_qual["newfn"].kind, model.FUNCTION)

    def test_changed_method_keeps_class_header(self):
        d = overlay.build_diagram(
            self.root, {"changes": [{"path": "pkg/api.py::Client.run", "status": "modify"}]}
        )
        by_qual = {s.qualname: s for s in self._card(d, "pkg/api.py").symbols}
        # the modified method plus its class header (for the indentation to make sense)
        self.assertEqual(set(by_qual), {"Client", "Client.run"})
        self.assertEqual(by_qual["Client"].status, model.PRESENT)
        self.assertEqual(by_qual["Client.run"].status, model.MODIFY)

    def test_changed_symbol_carries_loc(self):
        d = overlay.build_diagram(
            self.root, {"changes": [{"path": "pkg/api.py::parse", "status": "modify"}]}
        )
        by_qual = {s.qualname: s for s in self._card(d, "pkg/api.py").symbols}
        self.assertEqual(by_qual["parse"].loc, 2)

    def test_all_symbols_keeps_siblings(self):
        d = overlay.build_diagram(
            self.root,
            {"changes": [{"path": "pkg/api.py::parse", "status": "modify"}]},
            symbols_context=True,
        )
        by_qual = {s.qualname: s for s in self._card(d, "pkg/api.py").symbols}
        self.assertEqual(by_qual["helper"].status, model.PRESENT)
        self.assertEqual(by_qual["Client"].status, model.PRESENT)
        self.assertEqual(by_qual["parse"].status, model.MODIFY)

    def test_symbols_sorted(self):
        d = overlay.build_diagram(self.root, {"changes": [{"path": "pkg/api.py::parse", "status": "modify"}]})
        card = self._card(d, "pkg/api.py")
        quals = [s.qualname for s in card.symbols]
        self.assertEqual(quals, sorted(quals))

    def test_new_module_declared_symbols(self):
        d = overlay.build_diagram(
            self.root,
            {"changes": [
                {"path": "pkg/new.py::Thing", "status": "add"},
                {"path": "pkg/new.py::run()", "status": "add"},
            ]},
        )
        card = self._card(d, "pkg/new.py")
        self.assertEqual(card.status, model.ADD)
        self.assertTrue(all(s.status == model.ADD for s in card.symbols))
        by_qual = {s.qualname: s for s in card.symbols}
        self.assertEqual(by_qual["Thing"].kind, model.CLASS)
        self.assertEqual(by_qual["run"].kind, model.FUNCTION)


def _rects_overlap(a, b) -> bool:
    return not (a.x + a.w <= b.x or b.x + b.w <= a.x or a.y + a.h <= b.y or b.y + b.h <= a.y)


class SymbolLayoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_codebase(Path(self.tmp.name))
        self.diagram = overlay.build_diagram(
            self.root,
            {"changes": [
                {"path": "pkg/api.py::parse", "status": "modify"},
                {"path": "pkg/new.py::Thing", "status": "add"},
            ]},
        )
        self.lay = layout.compute(self.diagram)

    def tearDown(self):
        self.tmp.cleanup()

    def test_expanded_card_taller_than_plain(self):
        many = [model.Symbol(f"f{i}", model.FUNCTION, model.MODIFY) for i in range(5)]
        expanded = model.Card("api.py", "pkg/api.py", model.MODIFY, symbols=many)
        plain = model.Card("x.py", "pkg/x.py", model.PRESENT)
        self.assertGreater(layout._card_height(expanded), layout._card_height(plain))

    def test_lightly_populated_card_not_shorter_than_plain(self):
        one = model.Card("api.py", "pkg/api.py", model.MODIFY, symbols=[
            model.Symbol("parse", model.FUNCTION, model.MODIFY)
        ])
        plain = model.Card("x.py", "pkg/x.py", model.PRESENT)
        self.assertEqual(layout._card_height(one), layout._card_height(plain))

    def test_no_overlap_with_variable_heights(self):
        cards = [c for box in self.lay.containers for c in box.cards]
        for i in range(len(cards)):
            for j in range(i + 1, len(cards)):
                self.assertFalse(_rects_overlap(cards[i], cards[j]))

    def test_cards_within_container(self):
        for box in self.lay.containers:
            for card in box.cards:
                self.assertLessEqual(card.x + card.w, box.x + box.w)
                self.assertLessEqual(card.y + card.h, box.y + box.h)

    def test_long_signature_wraps(self):
        sym = model.Symbol(
            "f", model.FUNCTION, model.MODIFY,
            "(str, int, str | None, list[str], set[str]) -> set[str]",
        )
        wrapped = layout.symbol_lines(sym)
        self.assertGreater(len(wrapped), 1)
        self.assertTrue(all(len(line) <= layout.SYMBOL_WRAP for line in wrapped))

    def test_short_signature_single_line(self):
        self.assertEqual(
            layout.symbol_lines(model.Symbol("g", model.FUNCTION, model.MODIFY, "() -> int")),
            ["g() -> int"],
        )

    def test_class_label_includes_bases(self):
        sym = model.Symbol("Widget", model.CLASS, model.PRESENT, bases="(Svc)")
        self.assertEqual(layout._symbol_label(sym), "Widget(Svc)")


class SymbolRenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_codebase(Path(self.tmp.name))
        self.svg = render.render(
            layout.compute(
                overlay.build_diagram(
                    self.root,
                    {"changes": [
                        {"path": "pkg/api.py::parse", "status": "modify"},
                        {"path": "pkg/api.py::Client.run", "status": "remove"},
                    ]},
                )
            )
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_valid_xml(self):
        minidom.parseString(self.svg)

    def test_symbol_rows_present(self):
        # glyph and label are separate <text> nodes (different colors), so check the labels
        self.assertIn(">parse()<", self.svg)
        self.assertIn(">run()<", self.svg)  # method: short name (no Class. prefix), self dropped

    def test_class_header_shown_for_changed_method(self):
        self.assertIn(">Client<", self.svg)  # header kept so the indented method has context

    def test_unchanged_siblings_hidden_by_default(self):
        self.assertNotIn("helper()", self.svg)  # present sibling not shown by default
        self.assertNotIn("close()", self.svg)

    def test_deterministic(self):
        again = render.render(
            layout.compute(
                overlay.build_diagram(
                    self.root,
                    {"changes": [
                        {"path": "pkg/api.py::parse", "status": "modify"},
                        {"path": "pkg/api.py::Client.run", "status": "remove"},
                    ]},
                )
            )
        )
        self.assertEqual(self.svg, again)

    def test_expanded_uses_per_symbol_loc(self):
        # expanded card: no module-total LOC badge, but module fan-in/out still shown
        self.assertNotIn("LOC</text>", self.svg)  # the "N LOC" badge (note text mentions LOC harmlessly)
        self.assertIn("↓0 ↑0", self.svg)
        self.assertNotIn('stroke-width="2.8"', self.svg)  # hub border removed

    def test_large_symbol_loc_bold(self):
        # a module with a big function: its LOC number is bold, small ones are not
        src = "def big():\n" + "    x = 1\n" * 40 + "\n\ndef small():\n    pass\n"
        (self.root / "pkg" / "sized.py").write_text(src, encoding="utf-8")
        svg = render.render(
            layout.compute(
                overlay.build_diagram(
                    self.root,
                    {"changes": [
                        {"path": "pkg/sized.py::big", "status": "modify"},
                        {"path": "pkg/sized.py::small", "status": "modify"},
                    ]},
                )
            )
        )
        self.assertIn('fill="#475569" font-weight="700">41</text>', svg)  # big() bold
        self.assertIn('fill="#94a3b8">2</text>', svg)  # small() not bold

    def test_internal_symbol_dimmed(self):
        svg = render.render(
            layout.compute(
                overlay.build_diagram(
                    self.root, {"changes": [{"path": "pkg/typed.py::_internal", "status": "modify"}]}
                )
            )
        )
        self.assertIn('fill="#94a3b8"', svg)  # internal name dimmed
        self.assertIn("Dimmed names = internal symbols", svg)


class SymbolCliTests(unittest.TestCase):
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

    def test_symbols_ok(self):
        r = self._run(["symbols", str(self.root), "pkg/api.py"])
        self.assertEqual(r.returncode, 0)
        quals = [s["qualname"] for s in json.loads(r.stdout)]
        self.assertIn("Client.run", quals)

    def test_symbols_non_py_exit_1(self):
        r = self._run(["symbols", str(self.root), "pkg/api.txt"])
        self.assertEqual(r.returncode, 1)

    def test_symbols_missing_exit_1(self):
        r = self._run(["symbols", str(self.root), "pkg/nope.py"])
        self.assertEqual(r.returncode, 1)

    def test_symbols_syntax_error_exit_2(self):
        r = self._run(["symbols", str(self.root), "pkg/broken.py"])
        self.assertEqual(r.returncode, 2)

    def test_render_with_selectors(self):
        manifest = self.root / "m.json"
        manifest.write_text(json.dumps({"changes": [{"path": "pkg/api.py::parse", "status": "modify"}]}))
        r = self._run(["render", str(self.root), "--manifest", str(manifest)])
        self.assertEqual(r.returncode, 0)
        minidom.parseString(r.stdout)


class DiscoverSourceTests(unittest.TestCase):
    SRC = "def f(x: int) -> int:\n    return x\n\n\nclass C(Base):\n    def m(self):\n        pass\n"

    def test_discover_source_matches_file(self):
        syms = symbols.discover_source(self.SRC, "x.py")
        quals = [s.qualname for s in syms]
        self.assertEqual(quals, ["C", "C.m", "f"])

    def test_discover_source_signature(self):
        by_qual = {s.qualname: s for s in symbols.discover_source(self.SRC, "x.py")}
        self.assertEqual(by_qual["f"].signature, "(int) -> int")
        self.assertEqual(by_qual["C"].bases, "(Base)")

    def test_discover_source_syntax_error(self):
        with self.assertRaises(symbols.SymbolParseError):
            symbols.discover_source("def (:\n", "x.py")

    def test_fingerprints_change_on_body_edit(self):
        a = symbols.fingerprints("def f():\n    return 1\n", "x.py")
        b = symbols.fingerprints("def f():\n    return 2\n", "x.py")
        self.assertNotEqual(a["f"], b["f"])

    def test_fingerprints_stable_on_reformat(self):
        a = symbols.fingerprints("def f():\n    return 1\n", "x.py")
        b = symbols.fingerprints("\n\ndef f():\n    return 1\n", "x.py")  # shifted down
        self.assertEqual(a["f"], b["f"])

    def test_fingerprint_class_ignores_method_body(self):
        a = symbols.fingerprints("class C:\n    def m(self):\n        return 1\n", "x.py")
        b = symbols.fingerprints("class C:\n    def m(self):\n        return 2\n", "x.py")
        self.assertEqual(a["C"], b["C"])       # class shell unchanged
        self.assertNotEqual(a["C.m"], b["C.m"])  # method body changed


if __name__ == "__main__":
    unittest.main()
