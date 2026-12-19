#!/usr/bin/env python3
"""GAP-023 regressions: division by zero in the DSL parser and the non-finite
argument contract (td/noisemaker/compiler/lang/parser.py and
td/noisemaker/compiler/lang/validator.py).

The pinned reference (scripts/test's NM_REFERENCE_SHA_PINNED, run through
tools/dump-validated.mjs) evaluates DSL division with IEEE-754 semantics —
`1 / 0` -> Infinity, `-1 / 0` -> -Infinity, `0 / 0` -> NaN, the zero divisor's
sign included (`1 / -0` -> -Infinity) — and the port must not raise
ZeroDivisionError. A non-finite argument value is rejected: the reference
reports S002 and falls back to the parameter default instead of clamping the
non-finite value, and it keeps a let-bound read's variable reference on the
fallback:

  noise(scaleX: 1 / 0)   scaleX=75   S002 "(got Infinity, requires a finite number)"
  noise(scaleX: -1 / 0)  scaleX=75   S002 "(got -Infinity, requires a finite number)"
  noise(scaleX: 0 / 0)   scaleX=75   S002 "(got NaN, requires a finite number)"
  let x = 0 / 0 ...      scaleX={_varRef: x, value: 75}
  media(imageSize: vec2(1 / 0, 256))  imageSize=[1024, 1024]
  noise(scaleX: [1 / 0])              scaleX=75

The let-bound case is two-stage: the reference clone (validator.js `clone`) is a structural
copy, so the symbol's non-finite value keeps Infinity/NaN through substitution, and the
numeric argument branch then rejects it.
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


class DirectNonFiniteArgumentTests(unittest.TestCase):
    """A direct non-finite numeric argument reports S002 and takes the default."""

    def test_infinity_takes_the_default(self):
        result = validate_source(
            "search synth\nnoise(scaleX: 1 / 0).write(o0)\nrender(o0)\n")
        self.assertEqual(75, noise_step(result)["args"]["scaleX"])
        [diag] = diagnostics(result, "S002")
        self.assertEqual(
            "Argument out of range for 'scaleX' in noise() (got Infinity, "
            "requires a finite number)",
            diag["message"])
        self.assertEqual("Infinity", diag["identifier"])

    def test_negative_infinity_takes_the_default(self):
        result = validate_source(
            "search synth\nnoise(scaleX: -1 / 0).write(o0)\nrender(o0)\n")
        self.assertEqual(75, noise_step(result)["args"]["scaleX"])
        [diag] = diagnostics(result, "S002")
        self.assertEqual(
            "Argument out of range for 'scaleX' in noise() (got -Infinity, "
            "requires a finite number)",
            diag["message"])
        self.assertEqual("-Infinity", diag["identifier"])

    def test_signed_zero_divisor_selects_the_result_sign(self):
        result = validate_source(
            "search synth\nnoise(scaleX: 1 / -0).write(o0)\nrender(o0)\n")
        self.assertEqual(75, noise_step(result)["args"]["scaleX"])
        [diag] = diagnostics(result, "S002")
        self.assertIn("(got -Infinity, requires a finite number)", diag["message"])
        self.assertEqual("-Infinity", diag["identifier"])

    def test_nan_takes_the_default(self):
        result = validate_source(
            "search synth\nnoise(scaleX: 0 / 0).write(o0)\nrender(o0)\n")
        self.assertEqual(75, noise_step(result)["args"]["scaleX"])
        [diag] = diagnostics(result, "S002")
        self.assertEqual(
            "Argument out of range for 'scaleX' in noise() (got NaN, requires a finite number)",
            diag["message"])
        self.assertEqual("[Number]", diag["identifier"])

    def test_array_literal_element_takes_the_default(self):
        result = validate_source(
            "search synth\nnoise(scaleX: [1 / 0]).write(o0)\nrender(o0)\n")
        self.assertEqual(75, noise_step(result)["args"]["scaleX"])
        [diag] = diagnostics(result, "S002")
        self.assertEqual(
            "Argument out of range for 'scaleX' in noise() (got Infinity, "
            "requires a finite number)",
            diag["message"])


class Vec2NonFiniteArgumentTests(unittest.TestCase):
    """A vec2 parameter reports S002 on a non-finite component and takes the default."""

    def test_non_finite_component_takes_the_default(self):
        result = validate_source(
            "search synth\nmedia(imageSize: vec2(1 / 0, 256)).write(o0)\nrender(o0)\n")
        self.assertEqual([1024, 1024], noise_step(result)["args"]["imageSize"])
        [diag] = diagnostics(result, "S002")
        self.assertEqual(
            "Argument out of range for 'imageSize' in media() (got Infinity, "
            "requires a finite number)",
            diag["message"])

    def test_finite_components_are_preserved(self):
        result = validate_source(
            "search synth\nmedia(imageSize: vec2(512, 256)).write(o0)\nrender(o0)\n")
        self.assertEqual([512, 256], noise_step(result)["args"]["imageSize"])
        self.assertEqual([], result["diagnostics"])

    def test_string_argument_is_rejected(self):
        result = validate_source(
            'search synth\nmedia(imageSize: "x").write(o0)\nrender(o0)\n')
        self.assertEqual([1024, 1024], noise_step(result)["args"]["imageSize"])
        self.assertEqual(["S001"], [d["code"] for d in result["diagnostics"]])

    def test_identifier_argument_is_rejected(self):
        result = validate_source(
            "search synth\nmedia(imageSize: undefinedName).write(o0)\nrender(o0)\n")
        self.assertEqual([1024, 1024], noise_step(result)["args"]["imageSize"])
        self.assertEqual(["S003"], [d["code"] for d in result["diagnostics"]])

    def test_state_value_argument_is_rejected(self):
        result = validate_source(
            "search synth\nmedia(imageSize: time).write(o0)\nrender(o0)\n")
        self.assertEqual([1024, 1024], noise_step(result)["args"]["imageSize"])
        self.assertEqual(["S002"], [d["code"] for d in result["diagnostics"]])
        self.assertEqual("Argument out of range for 'imageSize' in media()",
                         result["diagnostics"][0]["message"])


class LetBoundNonFiniteSubstitutionTests(unittest.TestCase):
    """A let-bound non-finite value keeps Infinity/NaN through the structural
    clone, so the argument branch sees the value itself."""

    def _validate_let(self, value):
        return validate_source(
            "search synth\nlet x = %s\nnoise(scaleX: x).write(o0)\nrender(o0)\n" % value)

    def test_let_bound_values_take_the_default_and_keep_the_variable_reference(self):
        cases = [
            ("1 / 0", "Infinity"),
            ("-1 / 0", "-Infinity"),
        ]
        for value, identifier in cases:
            with self.subTest(value=value):
                result = self._validate_let(value)
                self.assertEqual({"_varRef": "x", "value": 75},
                                 noise_step(result)["args"]["scaleX"])
                [diag] = diagnostics(result, "S002")
                self.assertEqual(
                    "Argument out of range for 'scaleX' in noise() (got %s, "
                    "requires a finite number)" % identifier,
                    diag["message"])
                self.assertEqual(identifier, diag["identifier"])

    def test_let_bound_nan_takes_the_default(self):
        result = self._validate_let("0 / 0")
        self.assertEqual({"_varRef": "x", "value": 75},
                         noise_step(result)["args"]["scaleX"])
        [diag] = diagnostics(result, "S002")
        self.assertEqual(
            "Argument out of range for 'scaleX' in noise() (got NaN, requires a finite number)",
            diag["message"])
        self.assertEqual("[Number]", diag["identifier"])

    def test_let_bound_plan_values_dump_like_the_reference_golden(self):
        """validate() returns raw plans; the fallback value is the finite default."""
        result = self._validate_let("0 / 0")
        canonical = _json_roundtrip(noise_step(result)["args"])
        self.assertEqual({"_varRef": "x", "value": 75}, canonical["scaleX"])


if __name__ == "__main__":
    unittest.main()
