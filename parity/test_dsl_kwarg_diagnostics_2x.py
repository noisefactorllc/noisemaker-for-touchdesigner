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

    # --- 5. boundary counts for positional slots ------------------------

    def test_exactly_enough_positionals_after_keyword_is_not_a_stray(self):
        # solid takes two slots. With no keyword the second positional fills
        # the last slot and must stay legal; only a third one is a stray.
        self.assertEqual(self.diagnostics("solid(#ff0000, 0.5).write(o0)"), [])
        named = self.pass_for("solid(#ff0000, alpha: 0.5).write(o0)", "solid")
        mixed = self.pass_for("solid(#ff0000, 0.5).write(o0)", "solid")
        self.assertEqual(mixed["uniforms"], named["uniforms"])

    def test_one_positional_past_a_full_call_is_the_only_stray(self):
        # The keyword fills slot two, so 0.5 at col 16 is positional three:
        # exactly one S009, at that argument and nowhere else.
        self.assertEqual(
            [(d["code"], self.loc(d)) for d in
             self.diagnostics("solid(#ff0000, 0.5, alpha: 0.5).write(o0)")],
            [("S009", (2, 16))])
        # Same overflow from the other side: keyword first, then one too many.
        self.assertEqual(
            [(d["code"], self.loc(d)) for d in
             self.diagnostics("solid(#ff0000, alpha: 0.5, 0.5).write(o0)")],
            [("S009", (2, 28))])

    def test_three_positionals_report_one_stray_report(self):
        # Two slots, four positionals: everything past the cursor is surplus,
        # but the contract is ONE S009 per call, sited on the first stray
        # (0.75 at col 17) -- not one report per extra argument. The first
        # argument is also not a colour, so S002 precedes it.
        diags = self.diagnostics("solid(0.1, 0.5, 0.75, 0.9).write(o0)")
        self.assertEqual([d["code"] for d in diags], ["S002", "S009"])
        self.assertEqual(self.loc(diags[1]), (2, 17))
        # Widening the overflow must not multiply the report.
        wider = self.diagnostics("solid(0.1, 0.5, 0.75, 0.9, 0.95).write(o0)")
        self.assertEqual([d["code"] for d in wider], ["S002", "S009"])
        self.assertEqual(self.loc(wider[1]), (2, 17))

    def test_unknown_keyword_still_errors_alongside_a_stray_positional(self):
        # A keyword the effect does not have must not swallow the S009 for the
        # positional that has nowhere to go, and must stay a single report.
        # Order: the stray is reported during binding, the unknown-keyword
        # sweep runs after it.
        diags = self.diagnostics("solid(bogus: 1, #ff0000, 0.5, 0.25).write(o0)")
        self.assertEqual([d["code"] for d in diags], ["S009", "S001"])
        # S001 is sited on the offending value node (the 1), not the key.
        self.assertEqual(self.loc(diags[1]), (2, 14))
        self.assertEqual(diags[1]["message"], "Unknown argument 'bogus' for solid()")

    # --- 6. duplicate keywords past two occurrences ---------------------

    def test_three_duplicate_keywords_keep_last_value_and_one_slot(self):
        ast = self.parsed("noise(scaleX: 1, scaleX: 2, scaleX: 3).write(o0)")
        call = ast["plans"][0]["chain"][0]
        self.assertEqual(list(call["kwargs"]), ["scaleX"])
        self.assertEqual(call["kwargs"]["scaleX"]["value"], 3.0)
        self.assertEqual(self.diagnostics(
            "noise(scaleX: 1, scaleX: 2, scaleX: 3).write(o0)"), [])
        # The extra repetition changes nothing downstream: the compiled pass is
        # byte-identical to the two-occurrence spelling with the same last value.
        self.assertEqual(
            self.pass_for("noise(scaleX: 1, scaleX: 2, scaleX: 3).write(o0)", "noise"),
            self.pass_for("noise(scaleX: 2, scaleX: 3).write(o0)", "noise"))

    def test_duplicate_unknown_keyword_is_reported_once(self):
        # Repeating an unknown name is still one unknown argument, not two.
        self.assertEqual(
            [(d["code"], self.loc(d)) for d in
             self.diagnostics("noise(bogus: 1, bogus: 2).write(o0)")],
            [("S001", (2, 24))])

    # --- 7. deprecated alias rewriting ---------------------------------

    def test_alias_and_current_name_leave_the_current_name_authoritative(self):
        # heightMap is the deprecated spelling of heightTex. When both are
        # written the S007 warning still fires, and the resolved argument is the
        # current name's value, never the alias'.
        diags = self.diagnostics(
            "noise().lighting(heightMap: 1, heightTex: 2).write(o0)")
        self.assertEqual([(d["code"], self.loc(d)) for d in diags],
                         [("S007", (2, 9))])
        # Dropping the alias of a pair whose value the pair already supplies
        # must not change the compiled graph.
        self.assertEqual(
            self.pass_for("noise().lighting(heightMap: 1, heightTex: 2).write(o0)",
                          "lighting"),
            self.pass_for("noise().lighting(heightTex: 2).write(o0)", "lighting"))

    def test_alias_of_an_unwritten_current_name_adds_nothing(self):
        # heightTex is a surface: aliasing it is a warning, not a binding, so a
        # call that only writes the deprecated name compiles like the bare call.
        self.assertEqual(
            self.pass_for("noise().lighting(heightMap: 1).write(o0)", "lighting"),
            self.pass_for("noise().lighting().write(o0)", "lighting"))

    def test_alias_warning_does_not_rewrite_the_parsed_ast(self):
        # Validating the same AST twice must report the same diagnostics: the
        # alias rewrite belongs to the validation pass, not to the input tree.
        # (Regression: the rename used to edit the parser's kwargs dict, so the
        # second pass saw no alias left and silently lost S007.)
        body = "noise().lighting(heightMap: 1).write(o0)"
        ast = self.parsed(body)
        first = validate(ast, self.registry)["diagnostics"]
        second = validate(ast, self.registry)["diagnostics"]
        self.assertEqual([(d["code"], self.loc(d)) for d in first],
                         [("S007", (2, 9))])
        self.assertEqual([(d["code"], self.loc(d)) for d in second],
                         [(d["code"], self.loc(d)) for d in first])
        # The tree the caller handed in still names the argument it wrote.
        # (The plan chain is a flat call list: noise, lighting, write.)
        call = ast["plans"][0]["chain"][1]
        self.assertEqual(call["name"], "lighting")
        self.assertEqual(list(call["kwargs"]), ["heightMap"])
        self.assertEqual(call["kwargs"]["heightMap"]["value"], 1.0)

    def test_two_alias_sites_each_keep_their_own_warning(self):
        body = ("noise().lighting(heightMap: 0).bloom()"
                ".lighting(heightMap: 1).write(o0)")
        ast = self.parsed(body)
        for _ in range(2):
            self.assertEqual(
                [(d["code"], self.loc(d)) for d in
                 validate(ast, self.registry)["diagnostics"]],
                [("S007", (2, 9)), ("S007", (2, 40))])

    def test_duplicate_alias_keyword_warns_once_per_call_site(self):
        # Repeating the deprecated spelling is still one alias in the call.
        self.assertEqual(
            [(d["code"], self.loc(d)) for d in
             self.diagnostics("noise().lighting(heightMap: 1, heightMap: 2).write(o0)")],
            [("S007", (2, 9))])

    def test_duplicate_subchain_argument_across_a_line_break(self):
        # The parser (not the validator) owns duplicate-keyword reporting for
        # subchain arguments: P009, sited on the SECOND key token, and the
        # call still binds the last value. A neighbouring valid call is the
        # control so the assertion cannot pass on a stray diagnostic from
        # some other argument.
        body = 'read(o0).subchain(name: "a",\n  name: "b") { .noise() }.write(o1)'
        diags = self.diagnostics(body)
        self.assertEqual([(d["code"], self.loc(d)) for d in diags],
                         [("P009", (3, 3))])
        self.assertEqual(diags[0]["severity"], "warning")
        self.assertEqual(diags[0]["location"], {"line": 3, "column": 3})
        self.assertIn("Duplicate subchain argument 'name'", diags[0]["message"])
        self.assertIn("line 3 col 3", diags[0]["message"])
        subchain = self.parsed(body)["plans"][0]["chain"][1]
        self.assertEqual((subchain["name"], subchain["id"]), ("b", None))
        # Control: the same call split across lines without the repeat is
        # clean and binds both arguments.
        control = ('read(o0).subchain(\n  name: "a",\n  id: "b"\n)'
                   ' { .noise() }.write(o1)')
        self.assertEqual(self.diagnostics(control), [])
        node = self.parsed(control)["plans"][0]["chain"][1]
        self.assertEqual((node["name"], node["id"]), ("a", "b"))
        # And removing the repeat from the offending call silences it too,
        # proving P009 tracked the duplicate key rather than the line break.
        self.assertEqual(self.diagnostics(
            'read(o0).subchain(name: "a",\n  id: "b") { .noise() }.write(o1)'), [])

    def test_duplicate_keyword_site_follows_the_second_key_token(self):
        # Every separator that pushes the repeat onto a later line must still
        # site P009 on the SECOND key token. The expected line/column is read
        # off the lexer, not copied from the parser's own message, so an
        # off-by-one in the reported column cannot agree with itself.
        separators = (",\n  ", ",\n\n  ", ", /*c*/ ", ",\r\n  ", ",\n\t")
        for sep in separators:
            body = ('read(o0).subchain(name: "a"%sname: "b")'
                    ' { .noise() }.write(o1)' % sep)
            with self.subTest(separator=sep):
                toks = lex(program(body))
                # kwarg heads: IDENT immediately followed by ':'.
                heads = [(t.line, t.col) for i, t in enumerate(toks)
                         if t.type == "IDENT" and t.lexeme == "name"
                         and i + 1 < len(toks) and toks[i + 1].type == "COLON"]
                self.assertEqual(2, len(heads))
                diags = self.diagnostics(body)
                self.assertEqual([("P009", heads[1])],
                                 [(d["code"], self.loc(d)) for d in diags])
                self.assertEqual("warning", diags[0]["severity"])
                self.assertEqual({"line": heads[1][0], "column": heads[1][1]},
                                 diags[0]["location"])
                # Repeat count is per repeat, and the last value still wins.
                node = self.parsed(body)["plans"][0]["chain"][1]
                self.assertEqual(("b", None), (node["name"], node["id"]))
                # Control: the same shape without the repeat is clean, so the
                # warning is tied to the duplicate key and not the separator.
                control = ('read(o0).subchain(name: "a"%sid: "b")'
                           ' { .noise() }.write(o1)' % sep)
                self.assertEqual([], self.diagnostics(control))

    def test_three_duplicates_split_across_lines_report_each_repeat(self):
        # Two repeats after the first key = two P009s, each on its own key.
        body = ('read(o0).subchain(name: "a",\n name: "b",\n name: "c")'
                ' { .noise() }.write(o1)')
        self.assertEqual([("P009", (3, 2)), ("P009", (4, 2))],
                         [(d["code"], self.loc(d)) for d in self.diagnostics(body)])
        node = self.parsed(body)["plans"][0]["chain"][1]
        self.assertEqual("c", node["name"])
        self.assertEqual([(3, 2), (4, 2)],
                         [(d["location"]["line"], d["location"]["column"])
                          for d in node["subchainArgumentDiagnostics"]])

    def test_duplicate_keyword_after_a_blank_line_keeps_the_second_key_site(self):
        # One argument pair is pushed past a BLANK line, which is the shape the
        # separator loop above only covers in passing. The expectation is read
        # off the lexer's kwarg heads, and the neighbouring valid call (same
        # layout, second key is `id` instead of a repeat) must stay clean.
        body = ('read(o0).subchain(name: "a",\n\n  name: "b")'
                ' { .noise() }.write(o1)')
        toks = lex(program(body))
        heads = [(t.line, t.col) for i, t in enumerate(toks)
                 if t.type == "IDENT" and t.lexeme == "name"
                 and i + 1 < len(toks) and toks[i + 1].type == "COLON"]
        self.assertEqual(2, len(heads))
        # The blank line is line 3, so the repeat sits on line 4 at col 3.
        self.assertEqual((2, 19), heads[0])
        self.assertEqual((4, 3), heads[1])
        diags = self.diagnostics(body)
        self.assertEqual([("P009", heads[1])],
                         [(d["code"], self.loc(d)) for d in diags])
        self.assertEqual("warning", diags[0]["severity"])
        self.assertEqual({"line": 4, "column": 3}, diags[0]["location"])
        self.assertEqual("Duplicate subchain argument 'name' at line 4 col 3."
                         " The last value wins.", diags[0]["message"])
        node = self.parsed(body)["plans"][0]["chain"][1]
        self.assertEqual("b", node["name"])
        # Control: the same blank-line layout with a distinct second key is
        # clean and binds both arguments, so P009 is tied to the repeat.
        control = ('read(o0).subchain(name: "a",\n\n  id: "b")'
                   ' { .noise() }.write(o1)')
        self.assertEqual([], self.diagnostics(control))
        node = self.parsed(control)["plans"][0]["chain"][1]
        self.assertEqual(("a", "b"), (node["name"], node["id"]))
        # Deleting only the blank line moves the site up exactly one line and
        # leaves the column alone, which pins the expectation to the layout
        # rather than to a copy of whatever the parser happened to report.
        tightened = ('read(o0).subchain(name: "a",\n  name: "b")'
                     ' { .noise() }.write(o1)')
        tightened_diags = self.diagnostics(tightened)
        self.assertEqual([("P009", (3, 3))],
                         [(d["code"], self.loc(d)) for d in tightened_diags])

    def test_repeated_keyword_diagnostic_is_stable_across_validations(self):
        # Parser-owned diagnostics live on the node, but validate() must not
        # consume or duplicate them: two passes over one AST agree.
        body = ('read(o0).subchain(name: "a",\n  name: "b")'
                ' { .noise() }.write(o1)')
        ast = self.parsed(body)
        first = [(d["code"], self.loc(d))
                 for d in validate(ast, self.registry)["diagnostics"]]
        second = [(d["code"], self.loc(d))
                  for d in validate(ast, self.registry)["diagnostics"]]
        self.assertEqual([("P009", (3, 3))], first)
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
