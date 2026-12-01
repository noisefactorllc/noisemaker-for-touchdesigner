"""Regression tests for non-finite numeric compile-time defines in graph expansion."""

import json
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler import compile_dsl  # noqa: E402
from noisemaker.compiler.lang.expander import _js_number_string  # noqa: E402

HUGE = '1' + '0' * 400


class NonFiniteDefinesTests(unittest.TestCase):
    def test_js_number_string_formats_special_and_finite_values(self):
        self.assertEqual(_js_number_string(float('inf')), 'Infinity')
        self.assertEqual(_js_number_string(float('-inf')), '-Infinity')
        self.assertEqual(_js_number_string(float('nan')), 'NaN')
        self.assertEqual(_js_number_string(-0.0), '0')
        self.assertEqual(_js_number_string(42.0), '42')
        self.assertEqual(_js_number_string(1.5), '1.5')
        self.assertEqual(_js_number_string(42), '42')

    def test_nonfinite_loop_offset_defines_expand_without_integer_errors(self):
        cases = [
            (HUGE, 'node_0_noise__LOOP_OFFSET_Infinity__NOISE_TYPE_10'),
            (f'-{HUGE}', 'node_0_noise__LOOP_OFFSET_-Infinity__NOISE_TYPE_10'),
            (f'{HUGE} - {HUGE}', 'node_0_noise__LOOP_OFFSET_NaN__NOISE_TYPE_10'),
        ]
        for expr, expected_program in cases:
            with self.subTest(expr=expr):
                graph = compile_dsl(f'search synth\nnoise(loopOffset: {expr}).write(o0)\nrender(o0)\n')
                effect_pass = graph['passes'][0]
                self.assertEqual(effect_pass['program'], expected_program)
                self.assertEqual(effect_pass['defines'], {'LOOP_OFFSET': None, 'NOISE_TYPE': 10})
                json.dumps(graph, allow_nan=False)

    def test_nonfinite_type_and_clamped_nan_defines_expand_to_authority_shape(self):
        inf_type = compile_dsl(f'search synth\nnoise(type: {HUGE}).write(o0)\nrender(o0)\n')
        self.assertEqual(inf_type['passes'][0]['program'], 'node_0_noise__LOOP_OFFSET_300__NOISE_TYPE_Infinity')
        self.assertEqual(inf_type['passes'][0]['defines'], {'LOOP_OFFSET': 300, 'NOISE_TYPE': None})

        nan_octaves = compile_dsl(f'search synth\ncurl(octaves: {HUGE} - {HUGE}).write(o0)\nrender(o0)\n')
        self.assertEqual(nan_octaves['passes'][0]['program'], 'node_0_curl__OCTAVES_NaN__OUTPUT_MODE_3__RIDGES_true')
        self.assertEqual(nan_octaves['passes'][0]['defines'], {'OCTAVES': None, 'OUTPUT_MODE': 3, 'RIDGES': 1})

    def test_finite_and_boolean_define_controls_preserve_existing_behavior(self):
        finite = compile_dsl('search synth\nnoise(loopOffset: 42).write(o0)\nrender(o0)\n')
        self.assertEqual(finite['passes'][0]['program'], 'node_0_noise__LOOP_OFFSET_42__NOISE_TYPE_10')
        self.assertEqual(finite['passes'][0]['defines'], {'LOOP_OFFSET': 42, 'NOISE_TYPE': 10})

        fractional = compile_dsl('search synth\nnoise(loopOffset: 1.5).write(o0)\nrender(o0)\n')
        self.assertEqual(fractional['passes'][0]['program'], 'node_0_noise__LOOP_OFFSET_1.5__NOISE_TYPE_10')
        self.assertEqual(fractional['passes'][0]['defines'], {'LOOP_OFFSET': 1, 'NOISE_TYPE': 10})

        neg_zero = compile_dsl('search synth\nnoise(loopOffset: -0).write(o0)\nrender(o0)\n')
        self.assertEqual(neg_zero['passes'][0]['program'], 'node_0_noise__LOOP_OFFSET_0__NOISE_TYPE_10')
        self.assertEqual(neg_zero['passes'][0]['defines'], {'LOOP_OFFSET': 0, 'NOISE_TYPE': 10})

        bool_true = compile_dsl('search synth\ncurl(ridges: true).write(o0)\nrender(o0)\n')
        self.assertEqual(bool_true['passes'][0]['program'], 'node_0_curl__OCTAVES_1__OUTPUT_MODE_3__RIDGES_true')
        self.assertEqual(bool_true['passes'][0]['defines'], {'OCTAVES': 1, 'OUTPUT_MODE': 3, 'RIDGES': 1})

        bool_false = compile_dsl('search synth\ncurl(ridges: false).write(o0)\nrender(o0)\n')
        self.assertEqual(bool_false['passes'][0]['program'], 'node_0_curl__OCTAVES_1__OUTPUT_MODE_3__RIDGES_false')
        self.assertEqual(bool_false['passes'][0]['defines'], {'OCTAVES': 1, 'OUTPUT_MODE': 3, 'RIDGES': 0})


if __name__ == '__main__':
    unittest.main()
