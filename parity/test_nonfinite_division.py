#!/usr/bin/env python3
"""GAP-023 regressions: division by zero in the DSL parser and the non-finite
clamp/format contract (td/noisemaker/compiler/lang/parser.py and
td/noisemaker/compiler/lang/validator.py).

The pinned reference (scripts/test's NM_REFERENCE_SHA_PINNED, run through
tools/dump-validated.mjs) evaluates DSL division with IEEE-754 semantics —
`1 / 0` -> Infinity, `-1 / 0` -> -Infinity, `0 / 0` -> NaN, the zero divisor's
sign included (`1 / -0` -> -Infinity) — and clamps or formats the resulting
non-finite values exactly as JavaScript does. The port must not raise
ZeroDivisionError and its plans and diagnostics must match the reference dump:

  noise(scaleX: 1 / 0)   scaleX=100     S002 "(got Infinity, clamped to 100)"    identifier "Infinity"
  noise(scaleX: -1 / 0)  scaleX=1       S002 "(got -Infinity, clamped to 1)"     identifier "-Infinity"
  noise(scaleX: 0 / 0)   scaleX=null    S002 "(got NaN, clamped to NaN)"         identifier "[Number]"
  let x = 1 / 0 ...      scaleX={"_varRef":"x","value":1}
                                        S002 "(got null, clamped to 1)"          identifier "[Number]"

The let-bound case is two-stage: the reference clone is JSON.parse(JSON.stringify(x)),
so the symbol's non-finite value is null before clamp; clamp(null) coerces null
to 0 for the range comparison (0 < min), and the clamped value keeps the read's
{_varRef, value} shape.
"""

import math
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "td"))

from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate, _json_roundtrip  # noqa: E402

REGISTRY = EffectRegistry.load_from_directory()


def parse_source(source):
    return parse(lex(source), EffectRegistry())


def validate_source(source):
    return validate(parse(lex(source), REGISTRY), REGISTRY)


def noise_step(result, plan=0):
    steps = [s for s in result["plans"][plan]["chain"] if not s.get("builtin")]
    return steps[0]


def diagnostics(result, code):
    return [d for d in result["diagnostics"] if d["code"] == code]


class DivisionSemanticsTests(unittest.TestCase):
    """Parse-level: the folded division literal must not raise, and its value
    must follow IEEE-754 with signed zero, as the JS reference evaluates it."""

    def test_direct_division_semantics(self):
        cases = [
            ("noise(scaleX: 1 / 0).write(o0)", math.inf),
            ("noise(scaleX: -1 / 0).write(o0)", -math.inf),
            ("noise(scaleX: 0 / 0).write(o0)", math.nan),
            ("noise(scaleX: -0 / 0).write(o0)", math.nan),
            ("noise(scaleX: 1 / -0).write(o0)", -math.inf),
            ("noise(scaleX: -1 / -0).write(o0)", math.inf),
            ("noise(scaleX: 0 / -0).write(o0)", math.nan),
        ]
        for source, expected in cases:
            with self.subTest(source=source):
                kwargs = parse_source("search synth\n" + source + "\nrender(o0)\n"
                                      )["plans"][0]["chain"][0]["kwargs"]
                value = kwargs["scaleX"]["value"]
                if math.isnan(expected):
                    self.assertTrue(math.isnan(value))
                else:
                    self.assertEqual(expected, value)

    def test_finite_division_still_exact(self):
        kwargs = parse_source(
            "search synth\nnoise(scaleX: 1 / 4).write(o0)\nrender(o0)\n"
        )["plans"][0]["chain"][0]["kwargs"]
        self.assertEqual(0.25, kwargs["scaleX"]["value"])


class DirectNonFiniteClampTests(unittest.TestCase):
    """Direct non-finite args clamp with JavaScript number strings."""

    def test_infinity_clamps_to_max(self):
        result = validate_source(
            "search synth\nnoise(scaleX: 1 / 0).write(o0)\nrender(o0)\n")
        self.assertEqual(100, noise_step(result)["args"]["scaleX"])
        [diag] = diagnostics(result, "S002")
        self.assertEqual(
            "Argument out of range for 'scaleX' in noise() (got Infinity, clamped to 100)",
            diag["message"])
        self.assertEqual("Infinity", diag["identifier"])

    def test_negative_infinity_clamps_to_min(self):
        result = validate_source(
            "search synth\nnoise(scaleX: -1 / 0).write(o0)\nrender(o0)\n")
        self.assertEqual(1, noise_step(result)["args"]["scaleX"])
        [diag] = diagnostics(result, "S002")
        self.assertEqual(
            "Argument out of range for 'scaleX' in noise() (got -Infinity, clamped to 1)",
            diag["message"])
        self.assertEqual("-Infinity", diag["identifier"])

    def test_signed_zero_divisor_selects_the_result_sign(self):
        result = validate_source(
            "search synth\nnoise(scaleX: 1 / -0).write(o0)\nrender(o0)\n")
        self.assertEqual(1, noise_step(result)["args"]["scaleX"])
        [diag] = diagnostics(result, "S002")
        self.assertIn("(got -Infinity, clamped to 1)", diag["message"])
        self.assertEqual("-Infinity", diag["identifier"])

    def test_nan_clamps_to_nan(self):
        result = validate_source(
            "search synth\nnoise(scaleX: 0 / 0).write(o0)\nrender(o0)\n")
        self.assertTrue(math.isnan(noise_step(result)["args"]["scaleX"]))
        [diag] = diagnostics(result, "S002")
        self.assertEqual(
            "Argument out of range for 'scaleX' in noise() (got NaN, clamped to NaN)",
            diag["message"])
        self.assertEqual("[Number]", diag["identifier"])


class LetBoundNonFiniteSubstitutionTests(unittest.TestCase):
    """A let-bound non-finite value JSON-round-trips to null before clamp."""

    def _validate_let(self, value):
        return validate_source(
            "search synth\nlet x = %s\nnoise(scaleX: x).write(o0)\nrender(o0)\n" % value)

    def test_let_bound_values_clamp_as_their_own_values(self):
        cases = [
            ("1 / 0", 100, "Infinity",
             "Argument out of range for 'scaleX' in noise() (got Infinity, clamped to 100)"),
            ("-1 / 0", 1, "-Infinity",
             "Argument out of range for 'scaleX' in noise() (got -Infinity, clamped to 1)"),
        ]
        for value, clamped, identifier, message in cases:
            with self.subTest(value=value):
                result = self._validate_let(value)
                self.assertEqual({"_varRef": "x", "value": clamped},
                                 noise_step(result)["args"]["scaleX"])
                [diag] = diagnostics(result, "S002")
                self.assertEqual(message, diag["message"])
                self.assertEqual(identifier, diag["identifier"])

    def test_let_bound_nan_clamps_to_nan(self):
        result = self._validate_let("0 / 0")
        self.assertTrue(math.isnan(noise_step(result)["args"]["scaleX"]["value"]))
        [diag] = diagnostics(result, "S002")
        self.assertEqual(
            "Argument out of range for 'scaleX' in noise() (got NaN, clamped to NaN)",
            diag["message"])
        self.assertEqual("[Number]", diag["identifier"])

    def test_let_bound_plan_values_dump_like_the_reference_golden(self):
        """The validated plan must dump like the reference golden: a let-bound
        non-finite value is null in the dump, never Infinity/NaN."""
        result = self._validate_let("0 / 0")
        self.assertTrue(math.isnan(noise_step(result)["args"]["scaleX"]["value"]))
        canonical = _json_roundtrip(noise_step(result)["args"])
        self.assertIsNone(canonical["scaleX"]["value"])


if __name__ == "__main__":
    unittest.main()
