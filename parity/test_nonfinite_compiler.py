"""Non-finite arithmetic and JSON-cloned bindings in the DSL compiler."""

import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'td'))

from noisemaker.compiler import compile_dsl
from noisemaker.compiler.dsl_compiler import CompileError
from noisemaker.compiler.lang.effect_registry import EffectRegistry
from noisemaker.compiler.lang.lexer import lex
from noisemaker.compiler.lang.parser import parse
from noisemaker.compiler.lang.validator import validate


class NonFiniteCompilerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def compile(self, call, declarations='', search='synth, filter, classicNoisedeck'):
        source = 'search %s\n%s%s.write(o0)\nrender(o0)\n' % (search, declarations, call)
        return validate(parse(lex(source), self.registry), self.registry)

    def value(self, result, name):
        return next(step['args'][name] for plan in result['plans']
                    for step in plan['chain'] if name in step['args'])

    def assert_values_equal(self, first, second):
        # NaN != NaN, so scalar and per-component NaN need an explicit check
        # instead of assertEqual (which is also True/1 loose for bools).
        if isinstance(first, (list, tuple)):
            self.assertEqual(len(first), len(second))
            for a, b in zip(first, second):
                self.assert_values_equal(a, b)
            return
        if isinstance(first, float) and isinstance(second, float) \
                and math.isnan(first) and math.isnan(second):
            return
        self.assertEqual(first, second)
        self.assertIs(type(first), type(second))

    def test_inline_division_obeys_ieee_signs_and_nan(self):
        for expression, expected, text in (
            ('1 / 0', 100, 'Infinity'),
            ('-1 / 0', 1, '-Infinity'),
            ('1 / -0', 1, '-Infinity'),
            ('-1 / -0', 100, 'Infinity'),
            ('0 / 0', math.nan, 'NaN'),
            ('(0 / 0) / 0', math.nan, 'NaN'),
        ):
            with self.subTest(expression=expression):
                result = self.compile('noise(scaleX: %s)' % expression)
                actual = self.value(result, 'scaleX')
                if math.isnan(expected):
                    self.assertTrue(math.isnan(actual))
                else:
                    self.assertEqual(expected, actual)
                self.assertEqual([('S002', "Argument out of range for 'scaleX' in noise() "
                                  '(got %s, clamped to %s)' % (text, 'NaN' if text == 'NaN' else expected),
                                  '[Number]' if text == 'NaN' else text)],
                                 [(d['code'], d['message'], d['identifier']) for d in result['diagnostics']])

    def test_let_nonfinite_clones_to_null_before_numeric_clamping(self):
        for expression in ('1 / 0', '-1 / 0', '0 / 0'):
            with self.subTest(expression=expression, parameter='scaleX'):
                result = self.compile('noise(scaleX: x)', 'let x = %s\n' % expression)
                self.assertEqual(1, self.value(result, 'scaleX'))
                self.assertEqual([('S002', "Argument out of range for 'scaleX' in noise() "
                                  '(got null, clamped to 1)', '[Number]')],
                                 [(d['code'], d['message'], d['identifier']) for d in result['diagnostics']])
            # 2.x discrete integer contract: non-finite/null int args emit S016 and fall back to default.
            for parameter, default_val in (('octaves', 2), ('speed', 25), ('loopOffset', 300)):
                with self.subTest(expression=expression, parameter=parameter):
                    result = self.compile('noise(%s: x)' % parameter, 'let x = %s\n' % expression)
                    self.assertEqual(default_val, self.value(result, parameter))
                    self.assertEqual(['S016'], [d['code'] for d in result['diagnostics']])

    def test_let_clone_reaches_boolean_color_vector_and_array_paths(self):
        cases = (
            ('noise(ridges: x)', 'let x = 1 / 0\n', 'ridges', True),
            ('media(imageSize: x)', 'let x = vec2(1 / 0, -0)\n', 'imageSize', [None, 0]),
            ('media(imageSize: x)', 'let x = [1 / 0, -0]\n', 'imageSize', [None, 0]),
            ('solid(color: x)', 'let x = [1 / 0, -0, 3, 1]\n', 'color', [None, 0, 3, 1]),
        )
        for call, declarations, parameter, expected in cases:
            with self.subTest(call=call):
                result = self.compile(call, declarations)
                self.assertEqual(expected, self.value(result, parameter))
                self.assertEqual([], result['diagnostics'])
        # vec3 rejects non-finite cloned components with S002 and falls back to default (matches reference).
        vec3_nonfinite = self.compile('fractal(paletteOffset: x)', 'let x = vec3(1 / 0, -0, 3)\n')
        self.assertEqual([0.5, 0.5, 0.5], self.value(vec3_nonfinite, 'paletteOffset'))
        self.assertEqual(
            [('S002', "Argument out of range for 'paletteOffset' in fractal() (got null, requires a finite number)", '[Number]')],
            [(d['code'], d['message'], d['identifier']) for d in vec3_nonfinite['diagnostics']],
        )
        # 2.0.0-pre.23 contract: -0 keeps its sign through vector and array clones too.
        for call, declarations, parameter in (
            ('media(imageSize: x)', 'let x = vec2(1 / 0, -0)\n', 'imageSize'),
            ('fractal(paletteOffset: x)', 'let x = vec3(1, -0, 3)\n', 'paletteOffset'),
            ('media(imageSize: x)', 'let x = [1 / 0, -0]\n', 'imageSize'),
            ('solid(color: x)', 'let x = [1 / 0, -0, 3, 1]\n', 'color'),
        ):
            with self.subTest(call=call, parameter=parameter):
                result = self.compile(call, declarations)
                for element in self.value(result, parameter):
                    if element == 0:
                        self.assertEqual(-1, math.copysign(1, element))
        color = self.compile('solid(color: x)', 'let x = 1 / 0\n')
        self.assertEqual([('S002', '[Number]')], [(d['code'], d['identifier']) for d in color['diagnostics']])

    def test_zero_sign_and_finite_controls(self):
        # Float parameter preserves -0.0 and fractional quotients verbatim.
        for expression, expected in (('-0', -0.0), ('2 / 4', 0.5), ('-4 / 2', -2.0)):
            with self.subTest(expression=expression):
                result = self.compile('noise().adjust(rotation: %s)' % expression)
                actual = self.value(result, 'rotation')
                self.assertEqual(expected, actual)
                self.assertEqual(math.copysign(1, expected), math.copysign(1, actual))
                self.assertEqual([], result['diagnostics'])
        # Discrete integer parameter normalizes -0 to 0 and rounds halves toward +inf.
        for expression, expected in (('-0', 0), ('2 / 4', 1), ('-4 / 2', -2)):
            with self.subTest(int_expression=expression):
                result = self.compile('noise(speed: %s)' % expression)
                actual = self.value(result, 'speed')
                self.assertEqual(expected, actual)
                self.assertEqual([], result['diagnostics'])
        # 2.0.0-pre.23 contract: chained let clones preserve negative zero's sign.
        cloned = self.compile('noise().adjust(rotation: x)', 'let z = -0\nlet x = z\n')
        self.assertEqual(-1, math.copysign(1, self.value(cloned, 'rotation')))
        self.assertEqual([], cloned['diagnostics'])
        chained = self.compile('noise(scaleX: x)', 'let z = 1 / 0\nlet x = z\n')
        self.assertEqual(1, self.value(chained, 'scaleX'))

    def test_nested_surface_calls_match_top_level_rejection(self):
        # An inline call used as a surface argument (`remap(zone0Tex: <call>)`)
        # is validated through the same body as a top-level call, so every
        # non-finite argument must take the identical diagnostic/fallback path.
        cases = (
            ('noise(scaleX: 1 / 0)', 'scaleX', ''),
            ('noise(scaleX: x)', 'scaleX', 'let x = 1 / 0\n'),
            ('noise(scaleX: 0 / 0)', 'scaleX', ''),
            ('media(imageSize: x)', 'imageSize', 'let x = vec2(1 / 0, -0)\n'),
            ('media(imageSize: 1 / 0)', 'imageSize', ''),
            ('solid(color: x)', 'color', 'let x = [1 / 0, -0, 3, 1]\n'),
            ('fractal(paletteOffset: x)', 'paletteOffset', 'let x = vec3(1 / 0, -0, 3)\n'),
            ('noise().adjust(brightness: x)', 'brightness', 'let x = 1 / 0\n'),
            ('noise().adjust(rotation: 0 / 0)', 'rotation', ''),
        )
        for call, parameter, declarations in cases:
            with self.subTest(call=call):
                top = self.compile(call, declarations)
                nested = self.compile('remap(zone0Tex: %s)' % call, declarations)
                self.assertEqual(sorted(d['code'] for d in top['diagnostics']),
                                 sorted(d['code'] for d in nested['diagnostics']))
                self.assert_values_equal(self.value(top, parameter), self.value(nested, parameter))

    def test_nested_integer_nonfinite_rejection(self):
        # S016 is a validator rejection, so a nested call must fail the whole
        # compile instead of leaking a non-finite int into the plan.
        for call, declarations in (
            ('remap(zone0Tex: noise(octaves: 1 / 0))', ''),
            ('remap(zone0Tex: noise(loopOffset: 1 / 0))', ''),
            ('remap(zone0Tex: noise(loopOffset: x))', 'let x = -1 / 0\n'),
        ):
            with self.subTest(call=call, declarations=declarations):
                with self.assertRaises(CompileError) as ctx:
                    compile_dsl('search synth, filter, classicNoisedeck\n%s%s.write(o0)\n'
                                'render(o0)\n' % (declarations, call))
                self.assertEqual(['S016'], [d['code'] for d in ctx.exception.diagnostics])
        # An unbound nested reference is still a scope error, not S016.
        with self.assertRaises(CompileError) as ctx:
            compile_dsl('search synth, filter, classicNoisedeck\n'
                        'remap(zone0Tex: noise(loopOffset: x)).write(o0)\nrender(o0)\n')
        self.assertEqual(['S003'], [d['code'] for d in ctx.exception.diagnostics])
        # The validator itself falls back to the default instead of clamping.
        nested = self.compile('remap(zone0Tex: noise(loopOffset: 1 / 0))')
        self.assertEqual(['S016'], [d['code'] for d in nested['diagnostics']])
        self.assertEqual(300, self.value(nested, 'loopOffset'))

    def test_discrete_integer_boundary_is_exclusive_of_16777216(self):
        # |value| < 2**24 is exclusive: the bound itself is rejected, one less
        # is accepted, and both behave the same inline and through a `let`.
        # loopOffset has no min/max, so the boundary is not masked by clamping
        # (octaves is bounded to 8 and would report S002 instead).
        for expression, code in (('16777216', 'S016'), ('-16777216', 'S016'),
                                 ('16777215', None), ('-16777215', None)):
            for declarations in ('', 'let x = %s\n' % expression):
                arg = 'x' if declarations else expression
                with self.subTest(expression=expression, declarations=declarations):
                    result = self.compile('noise(loopOffset: %s)' % arg, declarations)
                    self.assertEqual([] if code is None else [code],
                                     [d['code'] for d in result['diagnostics']])
                    expected = None if code else int(expression)
                    if expected is None:
                        expected = 300
                    self.assertEqual(expected, self.value(result, 'loopOffset'))
                    self.assertEqual(0.0, self.value(result, 'loopOffset') % 1)

    def test_zero_min_and_unbounded_parameters_keep_nonfinite_semantics(self):
        for expression in ('1 / 0', '-1 / 0', '0 / 0'):
            with self.subTest(expression=expression):
                result = self.compile('noise().adjust(brightness: x)', 'let x = %s\n' % expression)
                self.assertIsNone(self.value(result, 'brightness'))
                self.assertEqual([], result['diagnostics'])
        # Integer parameter loopOffset rejects non-finite values with S016 and falls back to default (300).
        for expr in ('1 / 0', '0 / 0'):
            with self.subTest(loopOffset=expr):
                res = self.compile('noise(loopOffset: %s)' % expr)
                self.assertEqual(300, self.value(res, 'loopOffset'))
                self.assertEqual(['S016'], [d['code'] for d in res['diagnostics']])


if __name__ == '__main__':
    unittest.main()
