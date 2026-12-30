"""W26 D25.4 `%` (T.PERCENT) modulo parity, 2.x DSL frontend.

Offline checks for `td/noisemaker/compiler/lang/lexer.py`,
`.../parser.py`, `.../randomize.py` and the validator's deferred-Binary
handling against canonical Noisemaker 2.x (569f3f93dc) `%` semantics:

  * `%` lexes as PERCENT at multiplicative precedence (same tier as `*` and
    `/`, left-associative) — `1 + 7 % 3 * 2` folds to 3, `10 % 6 % 3` to 1;
  * the remainder is a TRUNCATING remainder (`math.fmod`, i.e. JS/Rust `%`),
    never Python's floored `%`: `-7 % 3` is -1 and `7 % -3` is 1;
  * `7 % 0` is preserved as a deferred Binary('%', 7, 0) node — no crash, no
    NaN fold, no ZeroDivisionError at parse time;
  * `/` stays real scalar division: `1 / 4` is 0.25 for integer operands;
  * the deferred Binary is consumable: `7 % 0` in a numeric param compiles
    (S002 warning + default), and `rand() % n` folds like `rand() / n` does.

Python stdlib unittest only: no TouchDesigner, no node, no browser.
"""

import math
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang import diagnostics, randomize  # noqa: E402
from noisemaker.compiler.lang.ast import NodeKind as K  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def expr_of(source):
    program = parse(lex('search synth\nlet a = %s\n' % source), registry())
    return program['vars'][0]['expr']


def value_of(source):
    expr = expr_of(source)
    assert expr['type'] == K.Number, expr
    return expr['value']


def scale_x(source):
    graph = compile_graph('search synth\nnoise(scaleX: %s).write(o0)\n' % source, registry())
    return graph['passes'][0]['uniforms']['scaleX']


def diagnostics_for(source):
    program = parse(lex('search synth\nnoise(scaleX: %s).write(o0)\n' % source), registry())
    return validate(program, registry())['diagnostics']


def resolved(node, seed=1):
    return randomize.resolve_random(node, {'seed': seed})


def binary(op, left, right):
    return {'type': K.Binary, 'op': op,
            'left': {'type': K.Number, 'value': left},
            'right': {'type': K.Number, 'value': right}}


class TestPercentToken(unittest.TestCase):
    def test_percent_lexes_as_percent(self):
        found = [(t.type, t.lexeme) for t in lex('7 % 3') if t.type != 'EOF']
        self.assertEqual(found, [('NUMBER', '7'), ('PERCENT', '%'), ('NUMBER', '3')])


class TestModuloFolding(unittest.TestCase):
    """Every oracle value, folded at parse time."""

    def test_positive(self):
        self.assertEqual(value_of('7 % 3'), 1)

    def test_negative_dividend_truncates(self):
        # -7 % 3 -> -1, not Python's 2.
        self.assertEqual(value_of('-7 % 3'), -1)

    def test_negative_divisor_truncates(self):
        # 7 % -3 -> 1, not Python's -2.
        self.assertEqual(value_of('7 % -3'), 1)

    def test_fractional(self):
        self.assertAlmostEqual(value_of('5.5 % 2'), 1.5, places=12)

    def test_precedence_with_add_and_star(self):
        # Same tier as `*`: 1 + ((7 % 3) * 2) == 3.
        self.assertEqual(value_of('1 + 7 % 3 * 2'), 3)

    def test_left_associative_chain(self):
        # ((10 % 6) % 3) == 1; a right-leaning parse would give 10 % 0.
        self.assertEqual(value_of('10 % 6 % 3'), 1)


class TestModuloByZero(unittest.TestCase):
    def test_zero_divisor_stays_deferred_binary(self):
        expr = expr_of('7 % 0')
        self.assertEqual(expr['type'], 'Binary', expr)
        self.assertEqual(expr['op'], '%', expr)
        self.assertEqual((expr['left']['type'], expr['left']['value']), ('Number', 7))
        self.assertEqual((expr['right']['type'], expr['right']['value']), ('Number', 0))

    def test_zero_divisor_does_not_raise(self):
        # Parsing must complete; a ZeroDivisionError or NaN fold both fail here.
        self.assertEqual(len(parse(lex('search synth\nlet a = 7 % 0\n'), registry())['vars']), 1)

    def test_nested_zero_divisor_stays_deferred(self):
        # The deferred operand must propagate, not crash a neighbour fold.
        expr = expr_of('1 + 7 % 0')
        self.assertEqual(expr['type'], 'Binary', expr)
        self.assertEqual(expr['op'], '+', expr)
        self.assertEqual(expr['right']['op'], '%', expr)


class TestRealDivisionUnchanged(unittest.TestCase):
    def test_one_over_four_is_real(self):
        self.assertEqual(value_of('1 / 4'), 0.25)


class TestModuloCompiles(unittest.TestCase):
    """The deferred Binary has to be consumable downstream, not just parseable."""

    def test_zero_divisor_param_warns_and_does_not_crash(self):
        # `7 % 0` survives to the validator: S002 warning, parameter default.
        # Before the validator fix this raised NameError: name 'resolving'.
        codes = [d.get('code') for d in diagnostics_for('7 % 0')]
        self.assertIn('S002', codes)
        self.assertEqual(scale_x('7 % 0'), 75)

    def test_let_bound_zero_divisor_compiles(self):
        graph = compile_graph('search synth\nlet a = 7 % 0\nnoise(scaleX: a).write(o0)\n',
                              registry())
        self.assertEqual(graph['passes'][0]['uniforms']['scaleX'], 75)

    def test_folded_modulo_param_compiles(self):
        self.assertEqual(scale_x('1 + 7 % 3 * 2'), 3)

    def test_random_modulo_compiles(self):
        # `%` is known to resolve_random, so a random-operand modulo folds
        # instead of failing with S012 "unsupported operator '%'".
        self.assertTrue(0 <= scale_x('rand(0, 9) % 3') < 3)

    def test_random_modulo_by_zero_is_a_diagnostic(self):
        # Same contract as `/`: S012, not an uncaught exception.
        with self.assertRaises(CompileError):
            scale_x('rand(0, 9) % 0')


class TestRandomOperandModulo(unittest.TestCase):
    """randomize.resolve_random `%` parity with the parse-time fold."""

    def test_truncating_remainders(self):
        for left, right, expected in ((7, 3, 1), (-7, 3, -1), (7, -3, 1), (5.5, 2, 1.5)):
            with self.subTest(left=left, right=right):
                self.assertAlmostEqual(resolved(binary('%', left, right))['value'],
                                      expected, places=12)

    def test_zero_divisor_is_non_finite_s012(self):
        with self.assertRaises(randomize.RandomCallError) as caught:
            resolved(binary('%', 7, 0))
        self.assertEqual(caught.exception.code, 'S012')
        self.assertTrue(caught.exception.non_finite)

    def test_infinite_divisor_with_finite_dividend_returns_dividend(self):
        # JS/Rust parity: `3 % Infinity` is 3, and math.fmod(3, inf) agrees.
        # A finite dividend with an infinite divisor is NOT an error.
        got = resolved(binary('%', 3, math.inf))
        self.assertEqual(got['type'], K.Number)
        self.assertEqual(got['value'], 3)

    def test_infinite_divisor_folds_at_parse_time(self):
        # The parser must not over-guard: `3 % (1 / 0)` folds to 3, not NaN.
        self.assertEqual(value_of('3 % (1 / 0)'), 3)
        self.assertEqual(scale_x('3 % (1 / 0)'), 3)

    def test_non_finite_dividend_is_s012_not_a_value_error(self):
        # math.fmod(inf, n) raises ValueError('math domain error'); that escape
        # is the defect this guards. `%` must diagnose like `/` and `*` do.
        with self.assertRaises(randomize.RandomCallError) as caught:
            resolved(binary('%', math.inf, 3))
        self.assertEqual(caught.exception.code, 'S012')
        self.assertTrue(caught.exception.non_finite)

    def test_non_finite_dividend_folds_to_nan_at_parse_time(self):
        # JS `Infinity % 3` is NaN; the parser must not raise ValueError.
        self.assertTrue(math.isnan(value_of('(1 / 0) % 3')))

    def test_nan_operand_is_s012(self):
        # fmod(nan, 3) returns NaN rather than raising; the shared finite-value
        # guard still has to reject it.
        with self.assertRaises(randomize.RandomCallError) as caught:
            resolved(binary('%', math.nan, 3))
        self.assertEqual(caught.exception.code, 'S012')
        self.assertTrue(caught.exception.non_finite)

    def test_non_finite_dividend_compiles_to_a_diagnostic(self):
        # End to end: `(1 / 0) % rand()` must be a CompileError carrying S012,
        # exactly like the `/` and `*` forms, never a ValueError escape.
        with self.assertRaises(CompileError) as caught:
            scale_x('(1 / 0) % rand(1, 9)')
        codes = [d.get('code') for d in (caught.exception.diagnostics or [])]
        self.assertIn('S012', codes)

    def test_severity_of_the_deferred_warning_is_not_an_error(self):
        program = parse(lex('search synth\nnoise(scaleX: 7 % 0).write(o0)\n'), registry())
        severities = {d.get('code'): d.get('severity')
                      for d in validate(program, registry())['diagnostics']}
        self.assertEqual(severities.get('S002'), diagnostics.SEVERITY_WARNING)


if __name__ == '__main__':
    unittest.main()
