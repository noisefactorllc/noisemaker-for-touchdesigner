"""Argument-list diagnostics for the 2.x DSL: positional-after-keyword, duplicate
named arguments, unknown named arguments, and valid mixed bindings.

Canonical Noisemaker 2.x (`shaders/src/lang/parser.js` §4.2 step 4) THROWS
"Cannot mix positional and keyword arguments" as soon as a call changes form.
This port intentionally accepts mixed calls (GAP-052, see
parity/test_mixed_arguments.py and PARITY note in validator.py bindArguments);
the tests below pin that divergence explicitly rather than claiming canonical
parity for it, and pin the diagnostics the port does emit with exact
line/column so the binding path cannot silently drift.

Diagnostics are read from validate(), not from compile_graph(): the compiled
graph dict has no 'diagnostics' key, so asserting against it is vacuous.
"""

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "td"))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

HEAD = "search synth, filter\n"


def program(body):
    return HEAD + body + "\nrender(o0)\n"


class DslKwargDiagnostics2xTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def parsed(self, body):
        return parse(lex(program(body)), self.registry)

    def diagnostics(self, body):
        return validate(self.parsed(body), self.registry)["diagnostics"]

    def loc(self, diag):
        return (diag.get("line"), diag.get("column"))

    def pass_for(self, body, func):
        graph = compile_graph(program(body), self.registry)
        return [p for p in graph["passes"] if p.get("func") == func][0]

    # --- 1. positional after a named argument ---------------------------

    def test_positional_after_keyword_is_accepted_mixed_form(self):
        # Documented divergence from parser.js §4.2 (which throws). The call
        # must stay a mixed call so the positional skips the keyword's slot.
        ast = self.parsed("noise(scaleX: 2, 4).write(o0)")
        call = ast["plans"][0]["chain"][0]
        self.assertEqual(call["name"], "noise")
        self.assertEqual(len(call["args"]), 1)
        self.assertEqual(list(call["kwargs"]), ["scaleX"])
        self.assertTrue(call["_mixedArgs"])
        self.assertEqual(self.diagnostics("noise(scaleX: 2, 4).write(o0)"), [])

    def test_positional_after_keyword_binds_next_unfilled_slot(self):
        # 4 lands on `type` (NOISE_TYPE define), not on scaleX.
        p = self.pass_for("noise(scaleX: 2, 4).write(o0)", "noise")
        self.assertEqual(p["defines"]["NOISE_TYPE"], 4)
        self.assertEqual(p["uniforms"]["scaleX"], 2.0)
        named = self.pass_for("noise(type: 4, scaleX: 2).write(o0)", "noise")
        self.assertEqual(p["defines"], named["defines"])
        self.assertEqual(p["uniforms"], named["uniforms"])

    def test_stray_positional_after_keyword_reports_s009_location(self):
        # The one rejection the port does emit on this shape: a positional
        # that no parameter is left for. `solid` takes 2 args; alpha: fills
        # the second, so the trailing 0.25 at col 28 is a stray.
        diags = self.diagnostics("solid(#ff0000, alpha: 0.5, 0.25).write(o0)")
        self.assertEqual([(d["code"], self.loc(d)) for d in diags],
                         [("S009", (2, 28))])
        self.assertIn("Too many positional arguments for solid()",
                      diags[0]["message"])
        self.assertEqual(diags[0]["severity"], "error")
        self.assertEqual(diags[0]["location"], {"line": 2, "column": 28})

    # --- 2. duplicate named argument ------------------------------------

    def test_duplicate_keyword_keeps_one_slot_last_value_wins(self):
        ast = self.parsed("noise(scaleX: 2, scaleX: 3).write(o0)")
        call = ast["plans"][0]["chain"][0]
        self.assertEqual(list(call["kwargs"]), ["scaleX"])
        # Retained value node is the second occurrence, at its own location.
        self.assertEqual(call["kwargs"]["scaleX"]["value"], 3.0)
        node_loc = call["kwargs"]["scaleX"]["loc"]
        self.assertEqual((node_loc["line"], node_loc["col"]), (2, 26))
        self.assertEqual(self.diagnostics("noise(scaleX: 2, scaleX: 3).write(o0)"), [])
        p = self.pass_for("noise(scaleX: 2, scaleX: 3).write(o0)", "noise")
        self.assertEqual(p["uniforms"]["scaleX"], 3.0)

    def test_duplicate_keyword_with_positional_keeps_last_value(self):
        p = self.pass_for(
            "noise().chroma(0.1, targetHue: 0.9, targetHue: 0.7).write(o0)",
            "chroma")
        self.assertEqual(p["uniforms"]["targetHue"], 0.7)
        self.assertEqual(p["uniforms"]["range"], 0.1)

    # --- 3. unknown named argument --------------------------------------

    def test_unknown_keyword_reports_s001_at_value_node(self):
        diags = self.diagnostics("noise(bogus: 1).write(o0)")
        self.assertEqual([(d["code"], self.loc(d)) for d in diags],
                         [("S001", (2, 14))])
        self.assertEqual(diags[0]["message"], "Unknown argument 'bogus' for noise()")
        self.assertEqual(diags[0]["severity"], "error")

    def test_unknown_keyword_location_follows_multiline_call(self):
        diags = self.diagnostics("noise(\n  scaleX: 2,\n  bogus: 1\n).write(o0)")
        self.assertEqual([(d["code"], self.loc(d)) for d in diags],
                         [("S001", (4, 10))])
        self.assertEqual(diags[0]["message"], "Unknown argument 'bogus' for noise()")

    def test_unknown_keyword_in_mixed_call_still_errors(self):
        diags = self.diagnostics("noise(0.5, bogus: 2).write(o0)")
        self.assertEqual([(d["code"], self.loc(d)) for d in diags],
                         [("S001", (2, 19))])

    # --- 4. valid positional-then-keyword bindings ----------------------

    def test_mixed_positional_then_keyword_on_head_is_accepted(self):
        # The head positional must bind the FIRST parameter still unbound, i.e.
        # `type` (NOISE_TYPE). 4 is deliberately NOT the parameter default
        # (10), so a dropped positional cannot pass this test.
        p = self.pass_for("noise(4, scaleX: 2).write(o0)", "noise")
        self.assertEqual(p["defines"]["NOISE_TYPE"], 4)
        self.assertEqual(p["uniforms"]["scaleX"], 2.0)
        # Contrast: omitting the positional must leave the default 10 in place,
        # proving the assertion above discriminates authored from default.
        defaulted = self.pass_for("noise(scaleX: 2).write(o0)", "noise")
        self.assertEqual(defaulted["defines"]["NOISE_TYPE"], 10)
        self.assertEqual(defaulted["uniforms"]["scaleX"], 2.0)
        # The mixed binding equals the all-keyword spelling of the same call.
        named = self.pass_for("noise(type: 4, scaleX: 2).write(o0)", "noise")
        self.assertEqual(p["defines"], named["defines"])
        self.assertEqual(p["uniforms"], named["uniforms"])
        # A valid mixed call must produce no diagnostics at all; asserting the
        # empty list from validate() proves the binding path stayed clean.
        self.assertEqual(self.diagnostics("noise(4, scaleX: 2).write(o0)"), [])

    def test_after_dot_mixed_call_skips_keyword_slot(self):
        p = self.pass_for("noise().chroma(0.1, range: 0.3, 0.15).write(o0)",
                          "chroma")
        self.assertEqual(p["uniforms"]["targetHue"], 0.1)
        self.assertEqual(p["uniforms"]["range"], 0.3)
        self.assertEqual(p["uniforms"]["feather"], 0.15)

    def test_keyword_before_positional_binds_next_slot(self):
        p = self.pass_for("noise().chroma(0.1, 0.2, range: 0.3).write(o0)",
                          "chroma")
        self.assertEqual(p["uniforms"]["targetHue"], 0.1)
        self.assertEqual(p["uniforms"]["range"], 0.3)
        self.assertEqual(p["uniforms"]["feather"], 0.2)


if __name__ == "__main__":
    unittest.main()
