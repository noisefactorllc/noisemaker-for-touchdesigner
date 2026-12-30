"""Regression tests for non-finite numeric compile-time defines in graph expansion."""

import json
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler import compile_dsl  # noqa: E402
from noisemaker.compiler.dsl_compiler import CompileError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.expander import _js_number_string, expand  # noqa: E402

HUGE = '1' + '0' * 400


class NonFiniteDefinesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def test_js_number_string_formats_special_and_finite_values(self):
        self.assertEqual(_js_number_string(float('inf')), 'Infinity')
        self.assertEqual(_js_number_string(float('-inf')), '-Infinity')
        self.assertEqual(_js_number_string(float('nan')), 'NaN')
        self.assertEqual(_js_number_string(-0.0), '0')
        self.assertEqual(_js_number_string(42.0), '42')
        self.assertEqual(_js_number_string(1.5), '1.5')
        self.assertEqual(_js_number_string(42), '42')

    def test_nonfinite_int_defines_rejected_by_validator_and_guarded_in_expander(self):
        # 2.x validator refuses non-finite int defines with S016.
        for expr in (HUGE, f'-{HUGE}', f'{HUGE} - {HUGE}'):
            with self.subTest(expr=expr):
                with self.assertRaises(CompileError) as ctx:
                    compile_dsl(f'search synth\nnoise(loopOffset: {expr}).write(o0)\nrender(o0)\n')
                self.assertEqual([d['code'] for d in ctx.exception.diagnostics], ['S016'])

        # Expander itself still formats synthetic non-finite define values safely without ValueError.
        for val, expected_program in (
            (float('inf'), 'node_0_noise__COLOR_MODE_1__LOOP_OFFSET_Infinity__NOISE_TYPE_10'),
            (float('-inf'), 'node_0_noise__COLOR_MODE_1__LOOP_OFFSET_-Infinity__NOISE_TYPE_10'),
            (float('nan'), 'node_0_noise__COLOR_MODE_1__LOOP_OFFSET_NaN__NOISE_TYPE_10'),
        ):
            with self.subTest(synthetic=val):
                plan = {
                    'plans': [{'chain': [{'op': 'synth.noise', 'args': {'loopOffset': val}, 'from': None, 'temp': 0}],
                               'write': {'kind': 'output', 'name': 'o0'}, 'write3d': None, 'final': 0, 'states': []}],
                    'render': 'o0',
                }
                expanded = expand(plan, self.registry)
                effect_pass = expanded['passes'][0]
                self.assertEqual(effect_pass['program'], expected_program)
                self.assertEqual(effect_pass['defines'], {'COLOR_MODE': 1, 'LOOP_OFFSET': None, 'NOISE_TYPE': 10})
                json.dumps(expanded, allow_nan=False)

    def test_int_too_large_for_float_is_treated_as_non_finite(self):
        # A JSON integer with >~308 digits is valid Python but `math.isfinite` raises
        # OverflowError converting it to float. JS Number(x) is +/-Infinity for the
        # same literal, so expansion must take the non-finite define path, not abort.
        for val, marker in ((10 ** 400, 'Infinity'), (-(10 ** 400), '-Infinity')):
            with self.subTest(val=val > 0):
                plan = {
                    'plans': [{'chain': [{'op': 'synth.noise', 'args': {'loopOffset': val},
                                          'from': None, 'temp': 0}],
                               'write': {'kind': 'output', 'name': 'o0'}, 'write3d': None,
                               'final': 0, 'states': []}],
                    'render': 'o0',
                }
                effect_pass = expand(plan, self.registry)['passes'][0]
                self.assertEqual(
                    effect_pass['program'],
                    'node_0_noise__COLOR_MODE_1__LOOP_OFFSET_' + marker + '__NOISE_TYPE_10')
                self.assertEqual(effect_pass['defines'],
                                 {'COLOR_MODE': 1, 'LOOP_OFFSET': None, 'NOISE_TYPE': 10})
                json.dumps(effect_pass, allow_nan=False)

        # An int still exactly representable stays a real define (2^53 boundary).
        plan = {
            'plans': [{'chain': [{'op': 'synth.noise', 'args': {'loopOffset': 2 ** 53},
                                  'from': None, 'temp': 0}],
                       'write': {'kind': 'output', 'name': 'o0'}, 'write3d': None,
                       'final': 0, 'states': []}],
            'render': 'o0',
        }
        effect_pass = expand(plan, self.registry)['passes'][0]
        self.assertEqual(effect_pass['defines']['LOOP_OFFSET'], 2 ** 53)
        self.assertIn('__LOOP_OFFSET_9007199254740992__', effect_pass['program'])

    def test_nonfinite_defines_survive_part_bound_arg_wrapper(self):
        # A part-bound numeric arg reaches the expander as `{_varRef, value}`; the
        # unwrap must not change how a non-finite value formats or is nulled.
        for val in (float('inf'), float('-inf'), float('nan')):
            with self.subTest(synthetic=val):
                plan = {
                    'plans': [{'chain': [{'op': 'synth.noise',
                                          'args': {'loopOffset': {'_varRef': 'k', 'value': val}},
                                          'from': None, 'temp': 0}],
                               'write': {'kind': 'output', 'name': 'o0'}, 'write3d': None,
                               'final': 0, 'states': []}],
                    'render': 'o0',
                }
                effect_pass = expand(plan, self.registry)['passes'][0]
                self.assertEqual(
                    effect_pass['program'],
                    'node_0_noise__COLOR_MODE_1__LOOP_OFFSET_'
                    + _js_number_string(val) + '__NOISE_TYPE_10')
                self.assertEqual(effect_pass['defines']['LOOP_OFFSET'], None)
                json.dumps(effect_pass, allow_nan=False)

    def test_nonfinite_type_and_clamped_nan_defines_rejected_with_s016(self):
        with self.assertRaises(CompileError) as ctx_type:
            compile_dsl(f'search synth\nnoise(type: {HUGE}).write(o0)\nrender(o0)\n')
        self.assertEqual([d['code'] for d in ctx_type.exception.diagnostics], ['S016'])

        with self.assertRaises(CompileError) as ctx_oct:
            compile_dsl(f'search synth\ncurl(octaves: {HUGE} - {HUGE}).write(o0)\nrender(o0)\n')
        self.assertEqual([d['code'] for d in ctx_oct.exception.diagnostics], ['S016'])

    def test_s016_details_and_locations_split_nonfinite_from_out_of_range(self):
        # Approved validator contract (validator.py:2294-2301). Both S016 branches
        # are located on the argument value node (line 2, the call line) and carry
        # the offending value as the identifier; only the detail text differs:
        #   non-finite -> "requires a finite number (got <v>)"
        #   |rounded| >= 2^24 -> "must round to an exact integer within
        #                        |value| < 16777216 (got <v>)"
        # All cases below carry text plus code and location; none carries
        # code+location only.

        def s016(expr, parameter='loopOffset', effect='noise'):
            source = (f'search synth\n{effect}({parameter}: {expr}).write(o0)\n'
                      'render(o0)\n')
            with self.assertRaises(CompileError) as ctx:
                compile_dsl(source)
            return [(d['code'], d['message'], d['location'], d['identifier'])
                    for d in ctx.exception.diagnostics]

        # Non-finite branch: the detail always names the value it got, while the
        # identifier is the value's own text only when it has one. NaN has no
        # text to quote, so its identifier is the port's `[Number]` type tag.
        for expr, got, column, ident in ((HUGE, 'Infinity', 19, 'Infinity'),
                                          (f'-{HUGE}', '-Infinity', 20, '-Infinity'),
                                          (f'{HUGE} - {HUGE}', 'NaN', 19, '[Number]')):
            with self.subTest(expr=expr):
                self.assertEqual(
                    [('S016',
                      "Integer parameter 'loopOffset' in noise() requires a finite "
                      "number (got %s)" % got,
                      {'line': 2, 'column': column}, ident)],
                    s016(expr))

        # Out-of-exact-range branch: exactly 2^24 in either direction.
        for expr, got, column in (('16777216', '16777216', 19),
                                  ('-16777216', '-16777216', 20)):
            with self.subTest(expr=expr):
                self.assertEqual(
                    [('S016',
                      "Integer parameter 'loopOffset' in noise() must round to an exact "
                      "integer within |value| < 16777216 (got %s)" % got,
                      {'line': 2, 'column': column}, got)],
                    s016(expr))

        # Swapped-message discrimination across both branches.
        nonfinite = s016(HUGE)[0]
        out_of_range = s016('16777216')[0]
        self.assertNotEqual(nonfinite[1], out_of_range[1])
        self.assertNotIn('must round to an exact integer', nonfinite[1])
        self.assertNotIn('requires a finite number', out_of_range[1])
        # Same effect, parameter, code, location and severity: only text differs,
        # so an equality check on code+location alone cannot tell them apart.
        self.assertEqual(nonfinite[0], out_of_range[0])
        self.assertEqual(nonfinite[2], out_of_range[2])

        # The detail names the parameter and effect of the failing call.
        self.assertEqual(
            [('S016',
              "Integer parameter 'type' in noise() requires a finite number (got Infinity)",
              {'line': 2, 'column': 13}, 'Infinity')],
            s016(HUGE, parameter='type'))

        # Valid controls: |value| < 2^24 compiles with no diagnostic. compile_dsl
        # returns the graph only on success, so an accepted source is proven by
        # the coerced define itself.
        for expr, expected in (('16777215', 16777215), ('-16777215', -16777215)):
            with self.subTest(control=expr):
                graph = compile_dsl(
                    f'search synth\nnoise(loopOffset: {expr}).write(o0)\nrender(o0)\n')
                self.assertEqual(expected, graph['passes'][0]['defines']['LOOP_OFFSET'])

    def test_finite_and_boolean_define_controls_preserve_existing_behavior(self):
        finite = compile_dsl('search synth\nnoise(loopOffset: 42).write(o0)\nrender(o0)\n')
        self.assertEqual(finite['passes'][0]['program'], 'node_0_noise__COLOR_MODE_1__LOOP_OFFSET_42__NOISE_TYPE_10')
        self.assertEqual(finite['passes'][0]['defines'], {'COLOR_MODE': 1, 'LOOP_OFFSET': 42, 'NOISE_TYPE': 10})

        # 2.x discrete int coercion rounds 1.5 -> 2 before expansion.
        fractional = compile_dsl('search synth\nnoise(loopOffset: 1.5).write(o0)\nrender(o0)\n')
        self.assertEqual(fractional['passes'][0]['program'], 'node_0_noise__COLOR_MODE_1__LOOP_OFFSET_2__NOISE_TYPE_10')
        self.assertEqual(fractional['passes'][0]['defines'], {'COLOR_MODE': 1, 'LOOP_OFFSET': 2, 'NOISE_TYPE': 10})

        neg_zero = compile_dsl('search synth\nnoise(loopOffset: -0).write(o0)\nrender(o0)\n')
        self.assertEqual(neg_zero['passes'][0]['program'], 'node_0_noise__COLOR_MODE_1__LOOP_OFFSET_0__NOISE_TYPE_10')
        self.assertEqual(neg_zero['passes'][0]['defines'], {'COLOR_MODE': 1, 'LOOP_OFFSET': 0, 'NOISE_TYPE': 10})

        bool_true = compile_dsl('search synth\ncurl(ridges: true).write(o0)\nrender(o0)\n')
        self.assertEqual(bool_true['passes'][0]['program'], 'node_0_curl__OCTAVES_1__OUTPUT_MODE_3__RIDGES_true')
        self.assertEqual(bool_true['passes'][0]['defines'], {'OCTAVES': 1, 'OUTPUT_MODE': 3, 'RIDGES': 1})

        bool_false = compile_dsl('search synth\ncurl(ridges: false).write(o0)\nrender(o0)\n')
        self.assertEqual(bool_false['passes'][0]['program'], 'node_0_curl__OCTAVES_1__OUTPUT_MODE_3__RIDGES_false')
        self.assertEqual(bool_false['passes'][0]['defines'], {'OCTAVES': 1, 'OUTPUT_MODE': 3, 'RIDGES': 0})


if __name__ == '__main__':
    unittest.main()
