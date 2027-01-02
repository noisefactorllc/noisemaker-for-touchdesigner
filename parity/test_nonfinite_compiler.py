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

    def test_round_then_clamp_reports_the_rounded_value_not_the_source(self):
        # Discrete ints are rounded BEFORE the range check (reference/02 §6.10),
        # so the S002 text quotes the rounded integer (8.5 -> got 9) while the
        # identifier stays the source literal, and a value that rounds back
        # inside [min, max] is silent. seed's [1, 100] range never binds at 8.5.
        cases = (
            ('8.5', 8, 'got 9, clamped to 8', '8.5'),
            ('-0.5', 1, 'got 0, clamped to 1', '-0.5'),
            ('8.4', 8, None, None),
            ('7.5', 8, None, None),
            ('0.5', 1, None, None),
        )
        for expression, expected, text, identifier in cases:
            with self.subTest(expression=expression):
                result = self.compile('noise(octaves: %s)' % expression)
                actual = self.value(result, 'octaves')
                self.assertEqual(expected, actual)
                self.assertIs(type(actual), int)
                if text is None:
                    self.assertEqual([], result['diagnostics'])
                else:
                    self.assertEqual(
                        [('S002', "Argument out of range for 'octaves' in noise() (%s)" % text,
                          identifier)],
                        [(d['code'], d['message'], d['identifier'])
                         for d in result['diagnostics']])
        # Same rounding, wider range: 8.5 is in range for seed, so no diagnostic.
        self.assertEqual(9, self.value(self.compile('noise(seed: 8.5)'), 'seed'))
        seed = self.compile('noise(seed: -0.5)')
        self.assertEqual(1, self.value(seed, 'seed'))
        self.assertEqual(['S002'], [d['code'] for d in seed['diagnostics']])

    def test_let_binding_keeps_the_int_contract_but_reports_null(self):
        # A let-bound literal is JSON-cloned to null, so the int checks run on
        # the resolved value: S016 says "got null" and the identifier degrades
        # to '[Number]' instead of carrying the original literal text. The
        # exact-integer limit |v| < 2^24 applies to plain finite literals too.
        for expression, expected in (('16777216', 300), ('-16777216', 300),
                                     ('16777215.5', 300), ('-16777215.5', -16777215)):
            with self.subTest(expression=expression):
                result = self.compile('noise(loopOffset: x)', 'let x = %s\n' % expression)
                actual = self.value(result, 'loopOffset')
                self.assertEqual(expected, actual)
                self.assertIs(type(actual), int)
                diagnostics = result['diagnostics']
                if expression == '-16777215.5':
                    # rounds to -16777215, inside the limit, so it is kept as-is
                    self.assertEqual([], diagnostics)
                else:
                    self.assertEqual(['S016'], [d['code'] for d in diagnostics])
                    self.assertIn('must round to an exact integer', diagnostics[0]['message'])
                    self.assertEqual(expression, diagnostics[0]['identifier'])
        for parameter, default in (('octaves', 2), ('seed', 1), ('speed', 25),
                                   ('loopOffset', 300)):
            for expression in ('1 / 0', '-1 / 0', '0 / 0'):
                with self.subTest(parameter=parameter, expression=expression):
                    result = self.compile('noise(%s: x)' % parameter, 'let x = %s\n' % expression)
                    diagnostics = result['diagnostics']
                    self.assertEqual(default, self.value(result, parameter))
                    self.assertEqual(['S016'], [d['code'] for d in diagnostics])
                    self.assertIn('requires a finite number (got null)', diagnostics[0]['message'])
                    self.assertEqual('[Number]', diagnostics[0]['identifier'])

    def test_diagnostic_position_is_the_offending_node(self):
        # An inline literal points at the literal column; a `let`-bound value
        # points at the identifier node the resolver hands to _push_diag, and a
        # nested call keeps its own absolute position inside the outer call.
        for result, column in (
            (self.compile('noise(scaleX: 1 / 0)'), 15),
            (self.compile('noise(scaleX: x)', 'let x = 1 / 0\n'), 9),
        ):
            with self.subTest(column=column):
                diagnostic = result['diagnostics'][0]
                self.assertEqual((2, column), (diagnostic['line'], diagnostic['column']))
                self.assertEqual({'line': 2, 'column': column}, diagnostic['location'])
        nested = self.compile('remap(zone0Tex: noise(octaves: 1 / 0))')
        self.assertEqual((2, 32),
                         (nested['diagnostics'][0]['line'], nested['diagnostics'][0]['column']))
        self.assertEqual('Infinity', nested['diagnostics'][0]['identifier'])

    def test_diagnostic_numbers_use_ecmascript_string_rules(self):
        # S002/S016 quote the offending value with `String(n)` in the reference.
        # Python's str(float) disagrees at the switch points -- it is decimal
        # below 1e-4 and exponential from 1e16 -- so the message text and the
        # `identifier` both have to follow the ES rules: decimal for
        # 1e-6 <= |v| < 1e21, exponential outside it.
        for expression, text, clamp in (('1e-7', '1e-7', 1),
                                        ('0.0000012', '0.0000012', 1),
                                        ('1e20', '100000000000000000000', 100),
                                        ('1e21', '1e+21', 100),
                                        ('1e300', '1e+300', 100),
                                        ('-1e21', '-1e+21', 1),
                                        ('5e-324', '5e-324', 1)):
            with self.subTest(expression=expression):
                result = self.compile('noise(scaleX: %s)' % expression)
                diagnostic = result['diagnostics'][0]
                self.assertEqual('S002', diagnostic['code'])
                self.assertEqual(("Argument out of range for 'scaleX' in noise() "
                                  '(got %s, clamped to %d)' % (text, clamp)),
                                 diagnostic['message'])
                self.assertEqual(text, diagnostic['identifier'])
        # Boundary denominator: every value with -6 < n <= 0 renders as 0.000...
        # including the 1e-6 exclusion edge, and -1e-7 switches to exponential
        # text on the literal's own column.
        for expression, text, column in (('0.000001', '0.000001', 15),
                                         ('-0.000001', '-0.000001', 16),
                                         ('1e-7', '1e-7', 15),
                                         ('-1e-7', '-1e-7', 16)):
            with self.subTest(expression=expression):
                result = self.compile('noise(scaleX: %s)' % expression)
                diagnostic = result['diagnostics'][0]
                self.assertEqual(('S002', 2, column, text),
                                 (diagnostic['code'], diagnostic['line'],
                                  diagnostic['column'], diagnostic['identifier']))
                self.assertIn('(got %s, clamped to 1)' % text, diagnostic['message'])
        # The int path quotes the same text and stays on the literal's column.
        # |v| >= 2^24 is rejected before any rounding, so the token keeps every
        # source digit; `round()` is only reached below the limit. 1e16 and 1e21
        # are short source lexemes (4 columns); a 21-digit literal is longer
        # than the value's own text and shows the column is the token start.
        for expression, text, column in (('1e21', '1e+21', 16),
                                         ('-1e300', '-1e+300', 17),
                                         ('1e16', '10000000000000000', 16),
                                         ('123456789012345680000', '123456789012345680000', 16)):
            with self.subTest(expression=expression):
                result = self.compile('noise(octaves: %s)' % expression)
                diagnostic = result['diagnostics'][0]
                self.assertEqual(('S016', 2, column, text),
                                 (diagnostic['code'], diagnostic['line'],
                                  diagnostic['column'], diagnostic['identifier']))
                self.assertIn('(got %s)' % text, diagnostic['message'])
                self.assertEqual(2, self.value(result, 'octaves'))

    def test_diagnostic_numbers_cover_remaining_ecmascript_branches(self):
        # Branches of the ES renderer the switch-point cases above do not reach:
        # the unchanged fractional decimal (123.456), the `n == 21` fix-up digit
        # `k <= n` pads with, where `repr()`'s 17-significant-digit binary64 is
        # re-normalised to the digits `String(n)` prints (1000000000000000128 ->
        # ...0100), the `n > 21` exponential tail,
        # and `String(-0) === '0'` on the discrete-int path. Every case rides the
        # S002/S016 `identifier` (String(node.value)) at the literal's column.
        for expression, text, column in (('123.456', '123.456', 15),
                                         ('1000000000000000128', '1000000000000000100', 15),
                                         ('123456789012345678901', '123456789012345680000', 15)):
            with self.subTest(expression=expression):
                diagnostic = self.compile('noise(scaleX: %s)' % expression)['diagnostics'][0]
                self.assertEqual(('S002', 2, column, text),
                                 (diagnostic['code'], diagnostic['line'],
                                  diagnostic['column'], diagnostic['identifier']))
                self.assertIn('(got %s, clamped to 100)' % text, diagnostic['message'])
        # 1e20's nearest double is 100000000000000000000.0 and its 17-digit repr
        # pads back to the same text the switch-point case already pins.
        self.assertEqual('100000000000000000000',
                         self.compile('noise(scaleX: 1e20)')['diagnostics'][0]['identifier'])
        # -0 is finite, so S016 does not fire; seed's [1, 100] range does, and
        # the quoted value has no sign (String(-0) is '0') while the token
        # column still points at the literal, not the unary minus.
        zero = self.compile('noise(seed: -0)')['diagnostics'][0]
        self.assertEqual(('S002', '0', 14), (zero['code'], zero['identifier'], zero['column']))
        self.assertEqual(1, self.value(self.compile('noise(seed: -0)'), 'seed'))

    def test_array_literal_nonfinite_element_reports_its_own_column(self):
        # Each rejected inline array element carries its own S002, quoting the
        # ES text of that element (Infinity / [Number] for NaN) at the element's
        # column, and the whole parameter falls back to its default.
        result = self.compile('media(imageSize: [1 / 0, 0 / 0])')
        self.assertEqual([('S002', 'Infinity', 2, 19,
                           "Argument out of range for 'imageSize' in media() "
                           '(got Infinity, requires a finite number)'),
                          ('S002', '[Number]', 2, 26,
                           "Argument out of range for 'imageSize' in media() "
                           '(got NaN, requires a finite number)')],
                         [(d['code'], d['identifier'], d['line'], d['column'],
                           d['message']) for d in result['diagnostics']])
        self.assertEqual([[1024, 1024]], [self.value(result, 'imageSize')] * len(result['plans']))
        # An overflowed literal reaches the same element check as `1 / 0`.
        overflow = self.compile('media(imageSize: [1, 1e400])')
        self.assertEqual([('S002', 'Infinity', 2, 22)],
                         [(d['code'], d['identifier'], d['line'], d['column'])
                          for d in overflow['diagnostics']])

    def test_automation_range_diagnostics_use_ecmascript_string_rules(self):
        # The osc()/midi() range text goes through `_literal_text`, which claims
        # the same JS literal display as `_jsnum`: 1e21/1e22 print `1e+21`/
        # `1e+22`, never the 22/23-digit integer run Python's str(int(...)) has.
        for expression, text in (('midi(channel: 1e21)', '1e+21'),
                                 ('midi(channel: 1e22)', '1e+22'),
                                 ('midi(channel: 33)', '33'),
                                 ('midi(channel: -1)', '-1')):
            with self.subTest(expression=expression):
                diagnostic = self.compile('noise(speed: %s)' % expression)['diagnostics'][0]
                self.assertEqual(('S002', 2), (diagnostic['code'], diagnostic['line']))
                self.assertIn('(got %s)' % text, diagnostic['message'])
        # A fraction keeps the ES exponent form too, not Python's `1.5e-07`.
        self.assertEqual(
            "midi() channel must be an integer: '1.5e-7'",
            self.compile('noise(speed: midi(channel: 1.5e-7))')['diagnostics'][0]['message'])


if __name__ == '__main__':
    unittest.main()
