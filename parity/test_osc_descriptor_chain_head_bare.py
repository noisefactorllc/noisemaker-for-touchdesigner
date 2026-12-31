"""Bare osc() in chain position and the eight bare oscKind spellings (1936d7e3).

The parser turns `osc()` into a value-Oscillator descriptor node (reference/01
§4.2: bare `osc()`, `osc(type: ...)`, `osc(oscKind.x)`, all-osc-kwargs). A
descriptor in chain position has no `name` key, and the reference validator
reaches its effect-call branch with `call.name === undefined`, reporting
`Unknown effect: 'undefined'` plus the downstream S005 for the write. The port
raised an uncaught KeyError instead, so the chain never produced diagnostics.

This module pins the reference behaviour for that position and re-checks the
stable descriptor surface the card covers: every oscKind member spelled bare in
the `type` slot, its qualified spelling, and a shadowing `let`.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'td'))

from noisemaker.compiler.lang import enums  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

REGISTRY = EffectRegistry.load_from_directory()

ESTABLISHED = ['sine', 'tri', 'saw', 'sawInv', 'square', 'noise',
               'noise1d', 'noise2d']


def run(source):
    """Validate a full program; returns (diagnostics, plans)."""
    return validate(parse(lex(source), REGISTRY), REGISTRY)


def chain_scale_x(expression, prelude=""):
    source = ("search synth\n" + prelude +
              "noise(scaleX: %s).write(o0)\nrender(o0)" % expression)
    result = run(source)
    return ([d.get("code") for d in result["diagnostics"]],
            result["plans"][0]["chain"][0]["args"]["scaleX"])


class BareOscChainHeadTests(unittest.TestCase):
    """A descriptor node in chain position reports S001, never raises."""

    def assert_unknown_osc(self, expression):
        source = "search synth\n%s.write(o0)\nrender(o0)" % expression
        result = run(source)
        codes = [d.get("code") for d in result["diagnostics"]]
        self.assertEqual(["S001", "S005"], codes)
        message = result["diagnostics"][0].get("message")
        self.assertEqual("Unknown effect: 'undefined'", message)
        # The skipped descriptor leaves write() with no input, so the plan keeps
        # its write target with an empty chain rather than disappearing.
        self.assertEqual(1, len(result["plans"]))
        self.assertEqual([], result["plans"][0]["chain"])

    def test_bare_osc_with_no_arguments(self):
        self.assert_unknown_osc("osc()")

    def test_bare_osc_with_a_type_keyword(self):
        self.assert_unknown_osc("osc(type: tri)")

    def test_bare_osc_with_a_bare_kind_keyword(self):
        self.assert_unknown_osc("osc(type: sine)")

    def test_bare_osc_with_a_qualified_kind(self):
        self.assert_unknown_osc("osc(oscKind.noise2d)")

    def test_bare_osc_with_every_established_kind_keyword(self):
        for kind in ESTABLISHED:
            with self.subTest(kind=kind):
                self.assert_unknown_osc("osc(type: %s)" % kind)

    def test_descriptor_let_still_binds_as_a_value(self):
        # The same node is legal where a value is expected, so the guard is
        # specific to chain position.
        codes, descriptor = chain_scale_x("osc()")
        self.assertEqual([], codes)
        self.assertEqual(0, descriptor["oscType"])


class BareOscKindDescriptorTests(unittest.TestCase):
    """Every oscKind member spelled bare in the `type` slot (stable surface)."""

    def test_every_established_member_matches_its_qualified_form(self):
        for kind in ESTABLISHED:
            with self.subTest(kind=kind):
                number = enums.try_get_head('oscKind')[kind]['value']
                bare_codes, bare = chain_scale_x("osc(type: %s)" % kind)
                qual_codes, qual = chain_scale_x("osc(type: oscKind.%s)" % kind)
                self.assertEqual([], bare_codes)
                self.assertEqual([], qual_codes)
                self.assertEqual(number, bare["oscType"])
                self.assertEqual(number, qual["oscType"])

    def test_member_spelling_with_the_oscKind_prefix_binds_the_member(self):
        for kind in ESTABLISHED:
            with self.subTest(kind=kind):
                number = enums.try_get_head('oscKind')[kind]['value']
                codes, descriptor = chain_scale_x("osc(oscKind.%s)" % kind)
                self.assertEqual([], codes)
                self.assertEqual(number, descriptor["oscType"])

    def test_shadowing_let_loses_to_the_enum_in_the_type_slot_only(self):
        for kind in ESTABLISHED:
            with self.subTest(kind=kind):
                number = enums.try_get_head('oscKind')[kind]['value']
                prelude = "let %s = 0.5\nlet gain = 0.25\n" % kind
                codes, descriptor = chain_scale_x(
                    "osc(type: %s, offset: gain)" % kind, prelude=prelude)
                self.assertEqual([], codes)
                self.assertEqual(number, descriptor["oscType"])
                self.assertEqual(0.25, descriptor["offset"])


if __name__ == "__main__":
    unittest.main()
