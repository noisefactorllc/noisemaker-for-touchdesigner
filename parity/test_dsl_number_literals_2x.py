"""Numeric literal lexing + malformed-literal diagnostics, 2.x DSL frontend.

Offline parity check for the ported lexer (`td/noisemaker/compiler/lang/lexer.py`)
against canonical Noisemaker 2.x `shaders/src/lang/lexer.js` number rules
(reference/01-dsl-frontend.md §1.4 rules 13/14/17, ported exponents included):

  * integers, `0.5`, `.5`, `5.0` and scientific forms (`1e5`, `1E-3`, `2.5e+2`,
    `.5e2`) are ONE `NUMBER` token with the exact IEEE-754 value and the exact
    start line/column;
  * a trailing `.` is never absorbed: `1.` is NUMBER + DOT, so `1.foo` and a
    `noise().out(o0)` chain keep NUMBER/DOT/IDENT boundaries and columns;
  * malformed exponents (`1e`, `1e+`, `1E-`, `.5e`) raise positioned `L005`,
    malformed fractions (`1.2.3`, `.5.5`, `1e3.5`) raise positioned `P001`,
    and glued identifiers (`12abc`) stay NUMBER + IDENT at accurate columns and
    are rejected by the parser — never an unhandled exception, never a hang.

Determinism, the span of each `L005`, and the exact token columns are asserted,
so swallowing a malformed tail, truncating to the mantissa, or blaming the `e`
instead of the literal start all fail.

Python stdlib unittest only: no TouchDesigner, no node, no browser.
"""

import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
import sys  # noqa: E402

sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def tokens(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def numbers(src):
    return [t.lexeme for t in lex(src) if t.type == 'NUMBER']


def var_value(literal):
    """Fold `let a = <literal>` and return the Number value."""
    program = parse(lex('search synth\nlet a = %s\n' % literal), registry())
    expr = program['vars'][0]['expr']
    assert expr['type'] == 'Number', expr
    return expr['value']


def lex_error(src):
    with unittest.TestCase().assertRaises(DslSyntaxError) as caught:
        lex(src)
    return caught.exception


def parse_error(src):
    with unittest.TestCase().assertRaises(DslSyntaxError) as caught:
        parse(lex(src), registry())
    return caught.exception


class AcceptedLiteralTests(unittest.TestCase):
    def test_integer_and_decimal_forms(self):
        cases = {'12': 12.0, '0.5': 0.5, '.5': 0.5, '.25': 0.25,
                 '12.34': 12.34, '5.0': 5.0, '0': 0.0}
        for lexeme, expected in cases.items():
            with self.subTest(lexeme=lexeme):
                self.assertEqual(numbers(lexeme), [lexeme])
                self.assertEqual(var_value(lexeme), expected)

    def test_scientific_notation_values(self):
        cases = {'1e5': 100000.0, '1E-3': 0.001, '2.5e+2': 250.0,
                 '.5e2': 50.0, '1e-3': 0.001, '0e0': 0.0}
        for lexeme, expected in cases.items():
            with self.subTest(lexeme=lexeme):
                self.assertEqual(numbers(lexeme), [lexeme])
                self.assertEqual(var_value(lexeme), expected)

    def test_exponent_literal_keeps_start_line_and_column(self):
        self.assertEqual(tokens('1e-3+2'), [
            ('NUMBER', '1e-3', 1, 1),
            ('PLUS', '+', 1, 5),
            ('NUMBER', '2', 1, 6),
            ('EOF', '', 1, 7),
        ])

    def test_positions_survive_indent_crlf_and_later_lines(self):
        src = 'search synth\r\nlet a = 1e5\r\nblur(radiusX: .5e2)\r\n'
        found = [(t.lexeme, t.line, t.col) for t in lex(src) if t.type == 'NUMBER']
        self.assertEqual(found, [('1e5', 2, 9), ('.5e2', 3, 15)])
        # A leading tab costs exactly one column, not a tab width.
        tabbed = '\t1E-3'
        self.assertEqual(tokens(tabbed), [('NUMBER', '1E-3', 1, 2), ('EOF', '', 1, 6)])

    def test_literal_folds_through_arithmetic(self):
        self.assertEqual(var_value('1e5*2'), 200000.0)
        self.assertEqual(var_value('1.5e2+1'), 151.0)
        self.assertEqual(var_value('-1e-3'), -0.001)


class TrailingDotAndChainTests(unittest.TestCase):
    def test_trailing_dot_is_a_dot_token_not_part_of_the_number(self):
        self.assertEqual(tokens('1.'), [
            ('NUMBER', '1', 1, 1),
            ('DOT', '.', 1, 2),
            ('EOF', '', 1, 3),
        ])

    def test_trailing_dot_literal_is_not_a_valid_expression(self):
        # `12.` is NUMBER + DOT (canonical: digit required after `.`), so in
        # expression position the dangling DOT is a positioned parser error.
        err = parse_error('search synth\nlet a = 12.\n')
        self.assertEqual(err.diagnostic['code'], 'P001')
        self.assertEqual((err.line, err.col), (2, 11))

    def test_member_chain_after_an_integer(self):
        self.assertEqual(tokens('1.foo'), [
            ('NUMBER', '1', 1, 1),
            ('DOT', '.', 1, 2),
            ('IDENT', 'foo', 1, 3),
            ('EOF', '', 1, 6),
        ])

    def test_member_chain_after_decimal_and_exponent_literals(self):
        for src, lexeme in (('1e5.foo', '1e5'), ('5.0.foo', '5.0'), ('.5e2.foo', '.5e2')):
            with self.subTest(src=src):
                self.assertEqual(tokens(src)[:3], [
                    ('NUMBER', lexeme, 1, 1),
                    ('DOT', '.', 1, len(lexeme) + 1),
                    ('IDENT', 'foo', 1, len(lexeme) + 2),
                ])

    def test_call_chain_around_a_literal_argument_still_parses(self):
        for src in ('search synth\nnoise().out(o0)\n',
                    'search synth\nblur(radiusX: 1e5).out(o0)\n',
                    'search synth\nblur(radiusX: .5e2).out(o0)\n'):
            with self.subTest(src=src):
                program = parse(lex(src), registry())
                self.assertEqual(program.get('plans') is not None, True)

    def test_double_dot_never_glues_into_a_number(self):
        self.assertEqual(tokens('2..5'), [
            ('NUMBER', '2', 1, 1),
            ('DOT', '.', 1, 2),
            ('NUMBER', '.5', 1, 3),
            ('EOF', '', 1, 5),
        ])


class MalformedExponentTests(unittest.TestCase):
    def assert_l005(self, src, literal, line, col):
        err = lex_error(src)
        diag = err.diagnostic
        self.assertEqual(diag['code'], 'L005')
        self.assertEqual(diag['stage'], 'lexer')
        self.assertEqual(diag['severity'], 'error')
        self.assertEqual((err.line, err.col), (line, col))
        self.assertEqual(diag['location'], {'line': line, 'column': col})
        self.assertIn("Malformed number literal '%s'" % literal, err.message)
        self.assertTrue(err.message.endswith('at line %d col %d' % (line, col)), err.message)
        span = diag['span']
        self.assertEqual(span['end'] - span['start'], len(literal))
        # The span starts at the literal's own first character, not at the `e`.
        self.assertEqual(span['start'], len(src[:src.index(literal)].encode('utf-16-le')) // 2)
        return err

    def test_missing_exponent_digits(self):
        for literal in ('1e', '1e+', '1E-', '2.5E', '1e-', '1e+'):
            with self.subTest(literal=literal):
                self.assert_l005(literal, literal, 1, 1)

    def test_leading_dot_literal_without_exponent_digits(self):
        for literal in ('.5e', '.5e+', '.5e-'):
            with self.subTest(literal=literal):
                self.assert_l005(literal, literal, 1, 1)

    def test_second_exponent_marker_covers_the_whole_run(self):
        for literal in ('1e3e4', '1e3E+4', '1e5e5'):
            with self.subTest(literal=literal):
                self.assert_l005(literal, literal, 1, 1)

    def test_position_inside_a_later_line_after_indentation(self):
        src = 'search synth\nlet a = 1\nlet b =\t1e+\n'
        err = self.assert_l005(src, '1e+', 3, 9)
        self.assertEqual(err.diagnostic['span']['start'], src.index('1e+'))

    def test_leading_dot_literal_position_on_a_later_line(self):
        # Rule 13's own fail site must report the literal start too, not the
        # scanner's running column at the `e`.
        src = 'search synth\nlet a = 1\nlet b =\t.5e+\n'
        self.assert_l005(src, '.5e+', 3, 9)

    def test_position_inside_a_call_argument(self):
        src = 'search synth\nblur(radiusX: 1e).out(o0)\n'
        err = self.assert_l005(src, '1e', 2, 15)
        self.assertEqual(err.diagnostic['span']['start'], src.index('1e'))

    def test_valid_exponent_with_digits_is_not_rejected(self):
        for literal in ('1e+2', '1e-3', '1E5', '1e05'):
            with self.subTest(literal=literal):
                self.assertEqual(numbers(literal), [literal])


class MalformedNumberTests(unittest.TestCase):
    def assert_p001(self, src, literal, line, col):
        err = parse_error(src)
        diag = err.diagnostic
        self.assertEqual(diag['code'], 'P001')
        self.assertEqual(diag['stage'], 'parser')
        self.assertEqual((err.line, err.col), (line, col))
        self.assertEqual(diag['location'], {'line': line, 'column': col})
        self.assertIn("Malformed number literal '%s'" % literal, err.message)
        self.assertNotIn('Expected', err.message)
        return err

    def test_second_decimal_point(self):
        self.assert_p001('search synth\nlet a = 1.2.3\n', '1.2.3', 2, 9)
        self.assert_p001('search synth\nlet a = .5.5\n', '.5.5', 2, 9)

    def test_fraction_after_an_exponent(self):
        self.assert_p001('search synth\nblur(radiusX: 1e3.5).out(o0)\n', '1e3.5', 2, 15)

    def test_glued_identifier_stays_two_tokens_at_accurate_columns(self):
        # The lexer must not merge `12abc`; `abc` starts right after `12`.
        self.assertEqual(tokens('12abc'), [
            ('NUMBER', '12', 1, 1),
            ('IDENT', 'abc', 1, 3),
            ('EOF', '', 1, 6),
        ])
        err = parse_error('search synth\nblur(radiusX: 12abc).out(o0)\n')
        self.assertEqual(err.diagnostic['code'], 'P002')
        self.assertIn("Expect ')'", err.message)
        # Location is the glued identifier's own column, cross-checked against lex.
        ident = [t for t in lex('search synth\nblur(radiusX: 12abc).out(o0)\n')
                 if t.type == 'IDENT' and t.lexeme == 'abc'][0]
        self.assertEqual((err.line, err.col), (ident.line, ident.col))
        self.assertEqual((err.line, err.col), (2, 17))

    def test_glued_identifier_as_a_statement_is_rejected_not_accepted(self):
        err = parse_error('search synth\nlet a = 12abc\n')
        self.assertEqual(err.diagnostic['code'], 'P001')
        self.assertIsNotNone(err.diagnostic['location'])
        self.assertIn('at line', err.message)

    def test_leading_dot_edge_cases(self):
        # `.` alone and `.e5` are DOT (+ IDENT) — no number, no crash.
        self.assertEqual(tokens('.'), [('DOT', '.', 1, 1), ('EOF', '', 1, 2)])
        self.assertEqual(tokens('.e5'), [
            ('DOT', '.', 1, 1),
            ('IDENT', 'e5', 1, 2),
            ('EOF', '', 1, 4),
        ])
        self.assertEqual(tokens('..5'), [
            ('DOT', '.', 1, 1),
            ('NUMBER', '.5', 1, 2),
            ('EOF', '', 1, 4),
        ])
        # Inside an expression a bare `.` is a positioned parser diagnostic.
        err = parse_error('search synth\nnoise(.).out(o0)\n')
        self.assertEqual(err.diagnostic['code'], 'P001')
        self.assertEqual((err.line, err.col), (2, 7))
        self.assertIn('Unexpected token DOT', err.message)


class DeterminismAndProgressTests(unittest.TestCase):
    def test_repeated_frontend_runs_give_identical_diagnostics(self):
        # Lex + parse in one pass: `L005` surfaces from the lexer, the glued runs
        # from the parser. Either way three runs must agree exactly.
        for src in ('1e+', 'let a = 1.2.3\n', 'let a = .5.5\n', 'let a = 12abc\n', '1e3e4'):
            with self.subTest(src=src):
                seen = []
                for _ in range(3):
                    try:
                        parse(lex('search synth\n' + src), registry())
                    except DslSyntaxError as exc:
                        seen.append((exc.diagnostic['code'], exc.line, exc.col,
                                     exc.diagnostic['span'], exc.message))
                self.assertEqual(len(seen), 3)
                self.assertEqual(len(set(map(repr, seen))), 1)

    def test_bounded_runs_of_malformed_literals_finish_quickly(self):
        cases = ('1e' * 400, '1e+' * 400, '1.2.3.' * 400, '.' * 400, '12abc' * 400)
        started = time.monotonic()
        for src in cases:
            try:
                lex(src)
            except DslSyntaxError as exc:
                self.assertIn('code', exc.diagnostic)
        self.assertLess(time.monotonic() - started, 5.0)

    def test_long_digit_run_lexes_as_one_number(self):
        src = '1' * 4000
        self.assertEqual(numbers(src), [src])


if __name__ == '__main__':
    unittest.main()
