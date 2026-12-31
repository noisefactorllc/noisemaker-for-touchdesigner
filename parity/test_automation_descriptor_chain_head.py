#!/usr/bin/env python3
"""An automation descriptor used as a chain element must not crash the validator.

`osc`, `audio` and `midi` are overloaded: `osc(type: tri)` and
`audio(band: vol)` parse to `Oscillator`/`Midi`/`Audio` descriptors, not to
`Call` nodes. When such a descriptor is a chain element instead of a value
argument (`osc(oscKind.tri).write(o0)`), `_process_chain` still routes it
through `_resolve_call`, which read `call['name']` unconditionally and raised
an uncaught `KeyError: 'name'` out of `validate()`.

The reference reads `node.name` on that same node, giving `undefined`, so the
candidate list is built from the literal `"undefined"` and the call reports
`S001` "Unknown effect: 'undefined'" and is skipped. The port now does the
same, so the failure is a diagnostic rather than a traceback.

Scope note: this is the STABLE `osc`-kind surface only. Nothing here depends
on `lang.mixedArguments` (experimental on noisemaker 2.x) or `objectLiteral`.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'td'))

from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

REGISTRY = EffectRegistry.load_from_directory()
SEARCH = "search synth\n"


def run(body):
    """Validate `body`; return (diagnostics, raw exception or None)."""
    source = SEARCH + body + "\nrender(o0)\n"
    try:
        result = validate(parse(lex(source), REGISTRY), REGISTRY)
    except Exception as exc:  # noqa: BLE001 - the point is that this must not happen
        return None, exc
    return result["diagnostics"], None


def codes(body):
    diags, exc = run(body)
    if exc is not None:
        raise AssertionError("validate() raised %s: %s" % (type(exc).__name__, exc))
    return [d.get("code") for d in diags]


class AutomationDescriptorChainHeadTests(unittest.TestCase):
    """Descriptors in a chain element position report S001, never KeyError."""

    def assert_no_crash(self, body):
        diags, exc = run(body)
        self.assertIsNone(exc, "validate() raised %s: %s" % (
            type(exc).__name__ if exc else "", exc))
        found = [d.get("code") for d in diags]
        # The descriptor is not an effect, so it is reported and skipped, and
        # write() then has no input.
        self.assertIn("S001", found)
        self.assertIn("S005", found)
        unknown = [d for d in diags if d.get("code") == "S001"]
        self.assertTrue(
            any("Unknown effect" in str(d.get("message")) for d in unknown),
            "expected an S001 'Unknown effect' diagnostic, got %r"
            % [str(d.get("message")) for d in unknown])

    def test_qualified_osc_kind_as_chain_head(self):
        self.assert_no_crash("osc(oscKind.tri).write(o0)")

    def test_keyword_osc_kind_as_chain_head(self):
        self.assert_no_crash("osc(type: tri).write(o0)")

    def test_bare_osc_kind_with_keyword_as_chain_head(self):
        # `osc(tri, min: 0)` takes the keyword branch of the parser's
        # value-oscillator detection, so it is a descriptor too.
        self.assert_no_crash("osc(tri, min: 0).write(o0)")

    def test_noise2d_kind_as_chain_head(self):
        self.assert_no_crash("osc(oscKind.noise2d).write(o0)")

    def test_audio_descriptor_as_chain_head(self):
        self.assert_no_crash("audio(band: vol).write(o0)")

    def test_midi_descriptor_as_chain_head(self):
        self.assert_no_crash("midi(1, mode: velocity).write(o0)")

    def test_descriptor_in_the_middle_of_a_chain(self):
        # The crash path is not chain-head-specific: any element position that
        # reaches the effect-call branch has no `name` on a descriptor.
        self.assertEqual(["S001"], codes(
            "noise(scaleX: 2).osc(oscKind.tri).write(o0)"))
        self.assertEqual(["S001"], codes(
            "noise(scaleX: 2).audio(band: vol).write(o0)"))
        self.assertEqual(["S001"], codes(
            "noise(scaleX: 2).midi(1, mode: velocity).write(o0)"))

    def test_two_descriptors_in_one_chain(self):
        # Each element reports on its own; write() then has no input.
        self.assertEqual(["S001", "S001", "S005"], codes(
            "osc().osc(oscKind.tri).write(o0)"))

    def test_descriptor_before_write3d(self):
        self.assertEqual(["S001", "S001"], codes(
            "osc(oscKind.tri).write3d(o0, geo1)"))

    def test_descriptor_after_write_reports_but_does_not_crash(self):
        found = codes("noise(scaleX: 2).write(o0).osc()")
        self.assertIn("S006", found)
        self.assertIn("S001", found)

    def test_bare_kind_positional_stays_a_plain_call(self):
        # A lone bare ident is not a value-oscillator trigger (reference/01
        # §4.2), so `osc(sine)` is a `Call` named `osc` and reports the real
        # name; only descriptor nodes fall back to 'undefined'.
        diags, exc = run("osc(sine).write(o0)")
        self.assertIsNone(exc)
        self.assertEqual(["S001", "S005"], [d.get("code") for d in diags])
        self.assertEqual("Unknown effect: 'osc'",
                         diags[0].get("message"))

    def test_descriptor_as_chain_head_does_not_abort_later_statements(self):
        # The diagnostic is per-node: the rest of the program still compiles.
        diags, exc = run("osc(oscKind.tri).write(o0)\nnoise(scaleX: 7).write(o1)")
        self.assertIsNone(exc)
        self.assertIn("S001", [d.get("code") for d in diags])

    def test_descriptor_in_a_value_slot_stays_valid(self):
        # Contrast: the same descriptors are legal where a value is expected,
        # so the fix cannot be passing by refusing descriptors everywhere.
        self.assertEqual([], codes("noise(scaleX: osc(oscKind.tri)).write(o0)"))
        self.assertEqual([], codes("noise(scaleX: osc(type: noise2d)).write(o0)"))
        self.assertEqual([], codes("noise(scaleX: audio(vol)).write(o0)"))
        self.assertEqual([], codes("noise(scaleX: midi(1, velocity)).write(o0)"))

    def test_kind_numbers_are_pinned(self):
        # oscKind: sine=0 tri=1 saw=2 sawInv=3 square=4 noise=5 noise1d=5
        # noise2d=6 (reference/01-dsl-frontend.md §8).
        for spelling, expected in (
                ("osc(oscKind.sine)", 0), ("osc(oscKind.tri)", 1),
                ("osc(oscKind.saw)", 2), ("osc(oscKind.sawInv)", 3),
                ("osc(oscKind.square)", 4), ("osc(oscKind.noise)", 5),
                ("osc(oscKind.noise1d)", 5), ("osc(oscKind.noise2d)", 6)):
            with self.subTest(spelling=spelling):
                result = validate(
                    parse(lex(SEARCH + "noise(scaleX: %s).write(o0)\n"
                              "render(o0)\n" % spelling), REGISTRY), REGISTRY)
                self.assertEqual([], [d.get("code") for d in result["diagnostics"]])
                arg = result["plans"][0]["chain"][0]["args"]["scaleX"]
                self.assertEqual(expected, arg["oscType"])

    def test_bare_kind_positions_agree_with_the_pinned_detection_rule(self):
        # reference/01-dsl-frontend.md §4.2 lists exactly four triggers for
        # the value-oscillator transform: a `type` kwarg, an `oscKind.*`
        # Member in args[0], bare `osc()`, or a kwargs-only call over the
        # valid set. A lone bare ident is NOT a trigger, so `osc(tri)` stays
        # the `synth.osc` effect and its argument is an ordinary positional
        # value, which the effect's schema rejects here.
        self.assertEqual(["S002"], codes("noise(scaleX: osc(tri)).write(o0)"))
        # The qualified spelling is the descriptor.
        self.assertEqual([], codes("noise(scaleX: osc(oscKind.tri)).write(o0)"))


if __name__ == "__main__":
    unittest.main()
