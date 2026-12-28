#!/usr/bin/env python3
"""Arrow-function effect bindings survive this port's DSL frontend as source text.

Shadowing upstream noisemaker 2.x 41e7449e (shaders/src/lang/unparser.js emitted
`[object Object]` for effect bindings holding arrow functions).

This port ships no unparser: reference/01-dsl-frontend.md:7 puts the
unparser/transform layer out of scope, and no module under td/ exports an
unparse/serialize/to_dsl entry point. What the port does own and this file pins
is the preservation path behind such a serializer:

  * the lexer captures the authored arrow body into a `Func.src` string
    (reference/01 §4.5, §6), never an object;
  * a `Func` bound to a numeric/boolean param raises a typed `UnsupportedDsl`
    instead of degrading into object text (reference/02 §6.5, §6.10);
  * a `Func` bound to a non-numeric param is dropped with an explicit S002
    diagnostic (reference/02 §6.2-§6.4), and diagnostics render its body text.

`emit_dsl` below is a TEST FIXTURE, not a port API. It stands in for the
absent unparser so the round trip is exercised end to end; it only covers the
node kinds these programs use and fails loudly otherwise. The product-side
assertions are the AST/AST-JSON checks and the validator/compiler outcomes.
"""

import json
import re
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "td"))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import UnsupportedDsl, validate  # noqa: E402

# What a JS serializer emits when it stringifies an AST node object.
LEAK = "[object Object]"

NUMERIC_ARROW = "search synth\nnoise(scaleX: ()=>sin(state.x)*2).write(o0)\n"
LET_ARROW = ("search synth\nlet f = ()=>sin(state.x)*2\n"
             "noise(scaleX: f).write(o0)\n")
# Whitespace at depth 0 is part of the body, not a terminator.
SPACED_ARROW = "search synth\nnoise(scaleX: ()=>sin(state.x) * 2).write(o0)\n"
SPACED_LET_ARROW = ("search synth\nlet f = ()=>sin(state.x) * 2\n"
                    "noise(scaleX: f).write(o0)\n")
COLOR_ARROW = ("search classicNoisedeck\n"
               "read(o0).colorLab(paletteOffset: ()=>0.25).write(o1)\n")
ARRAY_ARROW = "search synth\nsolid(color: [()=>0.5, 0, 0]).write(o0)\n"

# The exact set the arrow lexer breaks a body on at paren depth 0
# (lexer.py:303-328: `c == ',' or c == ';' or c == '\n' or c == '}'`).
# Whitespace is NOT a terminator -- `()=>sin(state.x) * 2` is one body.
_CUT = re.compile(r"[,;}\n]")


def find_funcs(node, out=None):
    if out is None:
        out = []
    if isinstance(node, dict):
        if node.get("type") == "Func":
            out.append(node)
        for value in node.values():
            find_funcs(value, out)
    elif isinstance(node, (list, tuple)):
        for value in node:
            find_funcs(value, out)
    return out


def strip_locs(node):
    if isinstance(node, dict):
        return {k: strip_locs(v) for k, v in node.items() if k != "loc"}
    if isinstance(node, list):
        return [strip_locs(v) for v in node]
    return node


def _at_depth_zero(src):
    depth = 0
    for ch in src:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0:
            yield ch


def emit_arg(node):
    """TEST FIXTURE: one argument's DSL text."""
    kind = node.get("type")
    if kind == "Func":
        src = node["src"]
        # The lexer stores the body exactly as authored minus surrounding
        # blanks, having already cut it at any depth-0 terminator. Emit it
        # verbatim: parenthesising would change the body text and break the
        # AST round trip, and a parser-produced `src` can never contain one
        # of these characters at depth 0 anyway.
        if any(_CUT.match(ch) for ch in _at_depth_zero(src)):
            raise AssertionError("arrow body not emittable verbatim: %r" % (src,))
        return "()=>" + src
    if kind == "Number":
        value = node["value"]
        return str(int(value)) if float(value).is_integer() else repr(float(value))
    if kind == "Boolean":
        return "true" if node["value"] else "false"
    if kind == "Ident":
        return node["name"]
    if kind == "String":
        return '"' + node["value"] + '"'
    if kind == "ArrayLiteral":
        return "[" + ", ".join(emit_arg(e) for e in node["elements"]) + "]"
    raise AssertionError("emitter has no case for %r" % (kind,))


def emit_call(call):
    parts = [emit_arg(a) for a in call.get("args") or []]
    parts += ["%s: %s" % (k, emit_arg(a)) for k, a in (call.get("kwargs") or {}).items()]
    return "%s(%s)" % (call["name"], ", ".join(parts))


def emit_dsl(ast):
    """TEST FIXTURE: serialize the parsed subset back to DSL source."""
    lines = ["search " + ", ".join(ast["namespace"]["searchOrder"])]
    for var in ast.get("vars") or []:
        lines.append("let %s = %s" % (var["name"], emit_arg(var["expr"])))
    for plan in ast["plans"]:
        text = ""
        for item in plan["chain"]:
            kind = item.get("type")
            if kind == "Read":
                text += "read(%s)" % item["surface"]["name"]
            elif kind == "Call":
                text += ("." if text else "") + emit_call(item)
            elif kind == "Write":
                text += ".write(%s)" % item["surface"]["name"]
            else:
                raise AssertionError("emitter has no case for chain item %r" % (kind,))
        lines.append(text)
    source = "\n".join(lines) + "\n"
    assert LEAK not in source
    return source


def _diags(validated):
    return [(d["code"], d["severity"], d["identifier"]) for d in validated["diagnostics"]]


def _outcome(tree, registry):
    """Diagnostics, or the typed refusal -- numeric/boolean arrows refuse to
    compile rather than emit diagnostics, and both must be identical."""
    try:
        return ("diagnostics", _diags(validate(tree, registry)))
    except UnsupportedDsl as exc:
        return ("unsupported", type(exc).__name__, str(exc))


class UnparserArrowBindingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def parse(self, source):
        return parse(lex(source), self.registry)

    # (1) the AST carries the authored body as text, never an object ----------

    def test_arrow_binding_is_captured_as_body_source(self):
        for source, body in ((NUMERIC_ARROW, "sin(state.x)*2"),
                             (LET_ARROW, "sin(state.x)*2"),
                             (SPACED_ARROW, "sin(state.x) * 2"),
                             (SPACED_LET_ARROW, "sin(state.x) * 2"),
                             (COLOR_ARROW, "0.25"),
                             (ARRAY_ARROW, "0.5")):
            with self.subTest(body=body):
                tree = self.parse(source)
                self.assertEqual([f["src"] for f in find_funcs(tree)], [body])
                self.assertNotIn(LEAK, json.dumps(tree))
                # A parser AST survives a JSON hop unchanged, which is what a
                # serializer working from the AST would see.
                self.assertEqual(json.loads(json.dumps(tree)), tree)

    def test_array_literal_element_arrow_keeps_its_source(self):
        tree = self.parse(ARRAY_ARROW)
        color = tree["plans"][0]["chain"][0]["kwargs"]["color"]
        self.assertEqual(color["type"], "ArrayLiteral")
        self.assertEqual(color["elements"][0]["type"], "Func")
        self.assertEqual(color["elements"][0]["src"], "0.5")

    # (2) unparsed DSL re-parses to the same AST and re-validates identically -

    def test_unparsed_arrow_dsl_reparses_to_identical_ast(self):
        for original in (NUMERIC_ARROW, LET_ARROW, SPACED_ARROW,
                         SPACED_LET_ARROW, COLOR_ARROW, ARRAY_ARROW):
            with self.subTest(source=original.splitlines()[0:2]):
                first = self.parse(original)
                again = self.parse(emit_dsl(first))
                self.assertEqual(json.dumps(strip_locs(again), sort_keys=True),
                                 json.dumps(strip_locs(first), sort_keys=True))
                self.assertEqual(_outcome(again, self.registry),
                                 _outcome(first, self.registry))

    def test_emitted_dsl_is_the_authored_source(self):
        """Bodies go out verbatim, including a depth-0 space, so nothing is
        parenthesised or trimmed on the way through the fixture."""
        for original in (NUMERIC_ARROW, LET_ARROW, SPACED_ARROW,
                         SPACED_LET_ARROW, COLOR_ARROW, ARRAY_ARROW):
            with self.subTest(source=original.splitlines()[0:2]):
                self.assertEqual(emit_dsl(self.parse(original)), original)

    def test_unparsed_color_arrow_dsl_compiles_to_the_same_graph(self):
        """Emitted text is byte-identical here, so the whole graph matches --
        `id` included: it hashes the source text the compiler was handed."""
        source = emit_dsl(self.parse(COLOR_ARROW))
        self.assertEqual(source, COLOR_ARROW)
        compiled = compile_graph(source, self.registry)
        self.assertEqual(json.dumps(compiled, sort_keys=True),
                         json.dumps(compile_graph(COLOR_ARROW, self.registry), sort_keys=True))

    # (3) product outcomes: typed refusal or explicit diagnostic, no objects --

    def test_numeric_and_let_arrows_are_typed_refusals_not_object_text(self):
        for source in (NUMERIC_ARROW, LET_ARROW):
            with self.subTest(source=source.splitlines()[1]):
                with self.assertRaises(UnsupportedDsl) as caught:
                    compile_graph(source, self.registry)
                # Assert the refusal is typed and object-free; the wording
                # itself is internal and deliberately not pinned.
                self.assertIsInstance(caught.exception, UnsupportedDsl)
                self.assertNotIn(LEAK, str(caught.exception))

    def test_color_arrow_is_dropped_with_an_explicit_diagnostic(self):
        """colorLab.paletteOffset is vec3-typed, so a Func is not a color source:
        the validator records S002 and falls back to the param default. The test
        asserts that drop, not equality with a literal that also drops."""
        validated = validate(self.parse(COLOR_ARROW), self.registry)
        self.assertEqual(len(validated["diagnostics"]), 1)
        diag = validated["diagnostics"][0]
        self.assertEqual((diag["code"], diag["severity"]), ("S002", "warning"))
        self.assertIn("paletteOffset", diag["message"])
        # The diagnostic names the arrow body (wrapped in the validator's
        # own delimiters), not the AST node; the exact wrapper is internal.
        self.assertIn("0.25", diag["identifier"])
        self.assertNotIn("Func", diag["identifier"])
        self.assertNotIn(LEAK, json.dumps(validated["diagnostics"]))

        uniforms = {p["func"]: p["uniforms"] for p in compile_graph(COLOR_ARROW, self.registry)["passes"]}
        self.assertEqual(uniforms["colorLab"]["paletteOffset"], [0.78, 0.68, 0.15])
        self.assertNotIn(LEAK, json.dumps(uniforms))
        self.assertNotIn('"type": "Func"', json.dumps(uniforms))


if __name__ == "__main__":
    unittest.main()
