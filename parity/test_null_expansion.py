#!/usr/bin/env python3
"""GAP-026 regressions: explicit null arguments must survive graph expansion.

td/noisemaker/compiler/lang/expander.py resolves validated arguments into
uniforms and compile-time defines. The reference expander distinguishes an
absent argument (use the declared default) from an explicit null argument
(keep the null uniform; omit the null define from the program entry and its
name suffix, while the normalized pass carries that define as 0). A let-bound
argument arrives as a {_varRef, value} read; the reference contributes its
clamped value. The validator's clone is structural, so a let-bound non-finite
value keeps Infinity/NaN: a clamped parameter receives the range end and an
unclamped define receives the raw value with its JS String() suffix, while a
NaN survives as NaN (the dump's JSON.stringify maps it to null).

The runtime binder then converts null numeric components at the upload
boundary, mirroring the reference WebGL2 backend: packed arrays and matrices
use zero, ordinary vectors follow the WebGL2 defaults (a null fourth
component becomes one), and an explicit null scalar binds zero. Non-finite
components pass through raw, as the reference uniform upload does.
"""

import json
import math
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "td"))

from noisemaker.compiler import compile_dsl  # noqa: E402
from noisemaker.runtime import uniform_binder  # noqa: E402


class NullExpansionTests(unittest.TestCase):
    def compile(self, call, declarations=""):
        return compile_dsl("search synth, filter\n%s%s.write(o0)\nrender(o0)\n"
                           % (declarations, call))

    def effect_pass(self, graph, effect):
        return next(p for p in graph["passes"] if p.get("func") == effect)

    def test_let_bound_nonfinite_arguments_contribute_their_clamped_values(self):
        cases = [
            ("noise(speed: x)", "noise", "speed",
             {"1 / 0": 100, "-1 / 0": -100, "0 / 0": float("nan")}),
            ("noise().adjust(brightness: x)", "adjust", "brightness",
             {"1 / 0": 10, "-1 / 0": 0, "0 / 0": float("nan")}),
            ("noise().adjust(rotation: x)", "adjust", "rotation",
             {"1 / 0": 180, "-1 / 0": -180, "0 / 0": float("nan")}),
        ]
        for call, effect, parameter, expected in cases:
            for expression, value in expected.items():
                with self.subTest(expression=expression, parameter=parameter):
                    graph = self.compile(call, "let x = %s\n" % expression)
                    uniform = self.effect_pass(graph, effect)["uniforms"][parameter]
                    if math.isnan(value):
                        self.assertTrue(math.isnan(uniform))
                    else:
                        self.assertEqual(value, uniform)

    def test_let_bound_nonfinite_define_keeps_its_value_and_suffix(self):
        for expression, suffix, raw in (
            ("1 / 0", "Infinity", float("inf")),
            ("-1 / 0", "-Infinity", float("-inf")),
            ("0 / 0", "NaN", float("nan")),
        ):
            with self.subTest(expression=expression):
                graph = self.compile("noise(loopOffset: x)", "let x = %s\n" % expression)
                render_pass = self.effect_pass(graph, "noise")
                self.assertIn("__LOOP_OFFSET_%s" % suffix, render_pass["program"])
                define = render_pass["defines"]["LOOP_OFFSET"]
                if math.isnan(raw):
                    self.assertTrue(math.isnan(define))
                else:
                    self.assertEqual(raw, define)

    def test_let_bound_finite_argument_contributes_its_value(self):
        graph = self.compile("noise(speed: x)", "let x = 5\n")
        self.assertEqual(5, self.effect_pass(graph, "noise")["uniforms"]["speed"])

    def test_absent_and_finite_arguments_keep_defaults_and_values(self):
        for call, effect, parameter, expected in (
            ("noise()", "noise", "speed", 25),
            ("noise(speed: 5)", "noise", "speed", 5),
            ("noise().adjust()", "adjust", "brightness", 1),
            ("noise().adjust(brightness: 0)", "adjust", "brightness", 0),
            ("noise().adjust(rotation: -5)", "adjust", "rotation", -5),
        ):
            with self.subTest(call=call):
                graph = self.compile(call)
                self.assertEqual(expected, self.effect_pass(graph, effect)["uniforms"][parameter])
        for call, expected in (("noise()", 300), ("noise(loopOffset: 0)", 0)):
            with self.subTest(call=call):
                graph = self.compile(call)
                render_pass = self.effect_pass(graph, "noise")
                self.assertEqual(expected, render_pass["defines"]["LOOP_OFFSET"])
                self.assertIn("__LOOP_OFFSET_%s" % expected, render_pass["program"])

    def test_real_remap_layout_packs_nonfinite_components_raw(self):
        huge = "1" + "0" * 400
        graph = self.compile("remap(zoneCount: 1, zone0_bounds: bounds)",
                             "let bounds = [%s, -0, 3, 4]\n" % huge)
        render_pass = self.effect_pass(graph, "remap")
        root = REPO / "td" / "noisemaker"
        definition = json.loads((root / "effects/synth/remap.json").read_text())
        shader = (root / "shaders/effects/synth/remap/remap.frag").read_text()
        self.assertIn("data", uniform_binder.declared_array_uniforms(shader))
        layout = definition["uniformLayout"]
        packed = uniform_binder.pack_uniforms_with_layout(render_pass["uniforms"], layout)
        offset = layout["zone0_bounds"]["slot"] * 4
        quad = packed[offset:offset + 4]
        self.assertTrue(math.isinf(quad[0]) and quad[0] > 0)
        self.assertEqual(0.0, quad[1])
        self.assertLess(math.copysign(1.0, quad[1]), 0)
        self.assertEqual([3.0, 4.0], quad[2:4])
        self.assertEqual(uniform_binder.declared_array_uniforms(shader)["data"]["length"] * 4,
                         len(packed))

    def test_vector_binding_carries_nonfinite_components_raw(self):
        graph = self.compile("solid(color: color)", "let color = [1 / 0, 0.5, 0.25, 1 / 0]\n")
        value = self.effect_pass(graph, "solid")["uniforms"]["color"]
        self.assertEqual([float("inf"), 0.5, 0.25, float("inf")], value)
        target = SimpleNamespace(par=SimpleNamespace())
        self.assertEqual(1, uniform_binder.bind_uniforms(target, {"color": value}))
        self.assertEqual("color", target.par.vec0name)
        self.assertEqual([float("inf"), 0.5, 0.25, float("inf")],
                         [getattr(target.par, "vec0" + c) for c in uniform_binder.VEC_COMPONENTS])

    def test_scalar_binding_binds_the_clamped_let_value(self):
        graph = self.compile("noise(speed: x)", "let x = 1 / 0\n")
        value = self.effect_pass(graph, "noise")["uniforms"]["speed"]
        self.assertEqual(100, value)
        target = SimpleNamespace(par=SimpleNamespace())
        self.assertEqual(1, uniform_binder.bind_uniforms(target, {"speed": value}))
        self.assertEqual("speed", target.par.vec0name)
        self.assertEqual(100, target.par.vec0valuex)

    def test_scalar_binding_preserves_explicit_null_as_zero(self):
        target = SimpleNamespace(par=SimpleNamespace())
        self.assertEqual(1, uniform_binder.bind_uniforms(target, {"speed": None}))
        self.assertEqual("speed", target.par.vec0name)
        self.assertEqual(0, target.par.vec0valuex)

    def test_matrix_components_convert_null_without_changing_finite_values(self):
        target = SimpleNamespace(par=SimpleNamespace())
        values = [None, 0, 0, 0, 1, 0, 0, 0, 1]
        with mock.patch.object(uniform_binder, "_bind_matrices") as matrices:
            uniform_binder.bind_uniforms(target, {"cubeBasis": values})
        matrices.assert_called_once_with(target, [("cubeBasis", 3, [0, 0, 0, 0, 1, 0, 0, 0, 1])])


if __name__ == "__main__":
    unittest.main()
