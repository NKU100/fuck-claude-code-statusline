"""Name compaction must preserve Python bindings and the package interfaces."""

import ast
import json
import symtable
import unittest
from unittest.mock import patch

import assemble_config as build
import compact_names
from test_stream import commands, tree


def load(source):
    namespace = {"__name__": "fixture"}
    exec(compile(source, "<fixture>", "exec"), namespace)
    return namespace


class Names(unittest.TestCase):
    def test_only_packaged_worker_and_combined_renderer_are_shortened(self):
        original = build.renderer_source()
        self.assertIn("def read_payload(", original)
        self.assertIn("def check_pinned(", build.module_text("controller.py"))
        with patch.object(build, "shorten", wraps=build.shorten) as shorten:
            compact = build.fragment()
        self.assertEqual([c.args[0] for c in shorten.call_args_list],
                         [build.compact_python(original), build.module_text("controller.py")])
        with patch.object(build, "shorten", side_effect=lambda source: source):
            plain = build.fragment()
        for before, after in zip(commands(plain), commands(compact)):
            self.assertLess(len(after.encode()), len(before.encode()))

    def test_shortens_internal_names_but_leaves_protocol_and_keywords_alone(self):
        source = '''
DEFAULT_VALUE = 5
def helper_function(long_parameter, *, multiplier=1):
    temporary_value = DEFAULT_VALUE + long_parameter
    return temporary_value * multiplier
def render(payload, *, protected=False):
    return helper_function(payload["long_parameter"], multiplier=2), protected
def service(argument):
    return render(argument, protected=True)
def entry(argument):
    return service(argument)
'''
        result = build.shorten(source)
        self.assertEqual(result, build.shorten(source))
        identifiers = {n.id for n in ast.walk(tree(result)) if isinstance(n, ast.Name)}
        self.assertTrue(identifiers.isdisjoint({"temporary_value", "long_parameter",
                                               "helper_function", "DEFAULT_VALUE"}))
        namespace = load(result)
        self.assertTrue({"entry", "service", "render"} <= namespace.keys())
        self.assertEqual(namespace["entry"]({"long_parameter": 4}), (18, True))

    def test_closures_comprehensions_exception_targets_and_shadowing(self):
        source = '''
def render(initial_value):
    total_value = initial_value
    def adjust(delta):
        nonlocal total_value
        total_value += delta
        return total_value
    def echo(total_value):
        return total_value
    try:
        raise ValueError("detail")
    except ValueError as problem:
        detail = str(problem)
    values = [adjust(index) for index in range(4)]
    return values, echo(1), total_value, detail
'''
        short = build.shorten(source)
        self.assertNotIn("adjust", short)
        self.assertNotIn("total_value", short)
        self.assertEqual(load(short)["render"](8), ([8, 9, 11, 14], 1, 14, "detail"))

    def test_aliases_globals_attributes_and_existing_short_names_do_not_collide(self):
        source = '''
import math as a
b = 3
CALL_COUNT = 0
def calculate(value):
    return a.floor(value) + b
class Data:
    calculate = 7
    def report(self, value):
        return self.calculate, calculate(value)
def render(argument):
    global CALL_COUNT
    CALL_COUNT += 1
    return Data().report(argument), CALL_COUNT
'''
        namespace = load(build.shorten(source))
        self.assertEqual(namespace["render"](2.1), ((7, 5), 1))
        self.assertEqual(namespace["render"](1.8), ((7, 4), 2))
        self.assertEqual(namespace["Data"].calculate, 7)

    def test_no_capture_of_unbound_names_or_public_methods(self):
        source = '''
class State:
    def method_name(self, value):
        return value
def render(long_value):
    return State().method_name(long_value), a
'''
        ns = load(build.shorten(source))
        with self.assertRaises(NameError):
            ns["render"](41)
        ns["a"] = 42
        self.assertEqual(ns["render"](41), (41, 42))

    def test_method_and_independent_local_can_use_the_same_spelling(self):
        source = '''
class Handler:
    def release(self):
        return 2
def render(argument):
    release = argument + 1
    return release + Handler().release()
'''
        result = build.shorten(source)
        self.assertNotIn("release =", result)
        self.assertEqual(load(result)["render"](3), 6)

    def test_dynamic_keyword_unpacking_cannot_break_a_call(self):
        source = '''
def helper(long_parameter):
    return long_parameter + 1
def render(payload):
    return helper(**payload)
'''
        self.assertEqual(load(build.shorten(source))["render"]({"long_parameter": 4}), 5)

    def test_one_closure_cannot_capture_a_siblings_external_reference(self):
        source = '''
def render(value):
    def first():
        external_value = value
        return external_value
    def second():
        return external_value
    return first(), second()
'''
        ns = load(build.shorten(source))
        ns["external_value"] = 6
        self.assertEqual(ns["render"](4), (4, 6))

    def test_namespace_introspection_keeps_original_names(self):
        for source in (
            'def render(value):\n    return locals()["value"]',
            'def render(value):\n    return eval("value")',
            'OFFSET = 1\ndef render(value):\n    return globals()["OFFSET"] + value',
        ):
            self.assertEqual(load(build.shorten(source))["render"](5), load(source)["render"](5))

    def test_actual_renderer_matches_source_on_both_paths(self):
        source = build.renderer_source()
        before, after = (load(s) for s in (source, build.shorten(source)))
        sample = json.loads((build.ROOT.parent / "examples/status.json").read_bytes())
        with patch("time.time", return_value=1234):
            for payload in (sample, {}, {"model": None, "cost": {"total_cost_usd": -1}}):
                for protected in (False, True):
                    self.assertEqual(after["render"](payload, protected=protected),
                                     before["render"](payload, protected=protected))
        self.assertTrue(callable(after["service"]))

    def test_compiler_resolves_the_same_bindings_in_each_shipped_scope(self):
        # Reversing a spelling change alone cannot detect an accidental capture.
        def symbols(scope, mapping):
            return {
                mapping.get(s.get_name(), s.get_name()): (
                    s.is_local(), s.is_global(), s.is_free(), s.is_nonlocal(),
                    s.is_parameter(), s.is_imported(), s.is_referenced(), s.is_assigned(),
                ) for s in scope.get_symbols()
            }

        def compare(before, after, mapping, locals_iter):
            self.assertEqual(before.get_type(), after.get_type())
            self.assertEqual(symbols(before, mapping), symbols(after, {}), before.get_name())
            for a, b in zip(before.get_children(), after.get_children(), strict=True):
                nested = mapping
                if a.get_type() == "function" and before.get_type() in ("class", "module"):
                    nested = {**mapping, **next(locals_iter)}
                compare(a, b, nested, locals_iter)

        for source in (build.renderer_source(), build.module_text("controller.py")):
            outer, *functions = compact_names.plan(tree(source))
            locals_iter = iter(functions)
            compare(symtable.symtable(source, "<original>", "exec"),
                    symtable.symtable(build.shorten(source), "<packed>", "exec"),
                    outer, locals_iter)
            self.assertIsNone(next(locals_iter, None))


if __name__ == "__main__":
    unittest.main()
