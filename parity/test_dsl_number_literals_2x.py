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

import math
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


class GluedFractionRunScopeTests(unittest.TestCase):
    """A glued `.`-fragment run stops at the end of its own source line."""

    def test_run_does_not_absorb_a_coincident_fragment_on_a_later_line(self):
        # Line 3's `.3` starts at column 14, exactly where the run's next
        # fragment would start if the run were allowed to continue past the
        # newline, so this is the shape a column-only comparison swallowed.
        src = 'search synth\nlet a = 1.2.3\n' + ' ' * 13 + '.3\n'
        self.assertEqual(numbers(src), ['1.2', '.3', '.3'])
        err = parse_error(src)
        self.assertEqual(err.diagnostic['code'], 'P001')
        self.assertEqual(err.diagnostic['stage'], 'parser')
        self.assertEqual((err.line, err.col), (2, 9))
        self.assertIn("Malformed number literal '1.2.3'", err.message)
        self.assertNotIn('1.2.3.3', err.message)
        # Non-vacuity: the diagnostic equals the same-line-only program's.
        baseline = parse_error('search synth\nlet a = 1.2.3\n')
        self.assertEqual(err.message, baseline.message)

    def test_run_does_not_absorb_across_a_crlf_break(self):
        src = 'search synth\r\nlet a = 1.2.3\r\n' + ' ' * 13 + '.3\r\n'
        err = parse_error(src)
        self.assertEqual((err.line, err.col), (2, 9))
        self.assertIn("Malformed number literal '1.2.3'", err.message)
        self.assertNotIn('1.2.3.3', err.message)

    def test_run_does_not_absorb_across_an_intervening_comment(self):
        src = ('search synth\nlet a = 1.2.3\n// note\n' + ' ' * 13 + '.3\n')
        err = parse_error(src)
        self.assertEqual((err.line, err.col), (2, 9))
        self.assertIn("Malformed number literal '1.2.3'", err.message)
        self.assertNotIn('1.2.3.3', err.message)

    def test_same_line_run_is_still_reported_whole(self):
        for literal in ('1.2.3', '1.2.3.4', '.5.5.5'):
            with self.subTest(literal=literal):
                err = parse_error('search synth\nlet a = %s\n' % literal)
                self.assertEqual(err.diagnostic['code'], 'P001')
                self.assertEqual((err.line, err.col), (2, 9))
                self.assertIn("Malformed number literal '%s'" % literal, err.message)

    def test_glued_run_inside_array_and_call_argument_keeps_its_column(self):
        for src, col in (('search synth\nlet a = [1.2.3]\n', 10),
                         ('search synth\nblur(radiusX: 1.2.3).out(o0)\n', 15)):
            with self.subTest(src=src):
                err = parse_error(src)
                self.assertEqual(err.diagnostic['code'], 'P001')
                self.assertEqual((err.line, err.col), (2, col))
                self.assertIn("Malformed number literal '1.2.3'", err.message)

    def test_newline_separated_array_elements_are_not_a_glued_run(self):
        src = 'search synth\nlet a = [1.2,\n' + ' ' * 13 + '.3]\n'
        program = parse(lex(src), registry())
        elements = program['vars'][0]['expr']['elements']
        self.assertEqual([(e['type'], e['value'], e['loc']) for e in elements],
                         [('Number', 1.2, {'line': 2, 'col': 10}),
                          ('Number', 0.3, {'line': 3, 'col': 14})])

    def test_whitespace_separated_fragments_are_not_a_glued_run(self):
        # A separator breaks the column chain, so the second fragment is the
        # ordinary "Expected identifier" diagnostic, not a malformed literal.
        for separator, col in ((' ', 13), ('\t', 13), ('  ', 14)):
            with self.subTest(separator=separator):
                err = parse_error('search synth\nlet a = 1.2%s.3\n' % separator)
                self.assertEqual(err.diagnostic['code'], 'P001')
                self.assertNotIn('Malformed number literal', err.message)
                self.assertIn('Expected identifier', err.message)
                self.assertEqual((err.line, err.col), (2, col))


class ExponentBoundaryTests(unittest.TestCase):
    """Where a well-formed exponent ends and the next token starts."""

    def test_trailing_dot_after_an_exponent_stays_a_dot(self):
        for lexeme in ('1e3.', '.5e2.'):
            with self.subTest(lexeme=lexeme):
                self.assertEqual(tokens(lexeme), [
                    ('NUMBER', lexeme[:-1], 1, 1),
                    ('DOT', '.', 1, len(lexeme)),
                    ('EOF', '', 1, len(lexeme) + 1),
                ])
        # `1e3.` is NUMBER + DOT, so the '.' is the statement error site and the
        # mantissa is never rewritten into a "malformed literal".
        err = parse_error('search synth\nlet a = 1e3.\n')
        self.assertEqual(err.diagnostic['code'], 'P001')
        self.assertEqual((err.line, err.col), (2, 12))
        self.assertNotIn('Malformed number literal', err.message)

    def test_identifier_glued_after_an_exponent_is_a_separate_token(self):
        for lexeme, ident in (('1e5foo', 'foo'), ('1e5_', '_')):
            with self.subTest(lexeme=lexeme):
                self.assertEqual(tokens(lexeme), [
                    ('NUMBER', '1e5', 1, 1),
                    ('IDENT', ident, 1, 4),
                    ('EOF', '', 1, len(lexeme) + 1),
                ])

    def test_overflowing_literal_keeps_its_value_and_lexeme(self):
        self.assertEqual(numbers('1e400'), ['1e400'])
        self.assertEqual(var_value('1e400'), float('inf'))
        self.assertEqual(var_value('-1e400'), float('-inf'))
        self.assertEqual(var_value('1e-400'), 0.0)
        self.assertEqual(math.copysign(1.0, var_value('1e-400')), 1.0)
        self.assertEqual(math.copysign(1.0, var_value('-0e0')), -1.0)
        self.assertEqual(var_value('5e-324'), 5e-324)


class MalformedTailScopeTests(unittest.TestCase):
    """The L005 span covers the scanned literal only, in UTF-16 units."""

    def test_tail_stops_at_the_first_non_digit(self):
        for src, literal in (('1e+x', '1e+'), ('1e+abc', '1e+'),
                             ('1E-_x', '1E-'), ('1e+\u00e9', '1e+')):
            with self.subTest(src=src):
                err = lex_error(src)
                self.assertEqual(err.diagnostic['code'], 'L005')
                self.assertIn("Malformed number literal '%s'" % literal, err.message)
                self.assertEqual((err.line, err.col), (1, 1))
                self.assertEqual(err.diagnostic['span'],
                                 {'start': 0, 'end': len(literal)})

    def test_astral_prefix_keeps_utf16_columns_and_span(self):
        # reference/01 §1.2: columns and spans are UTF-16 code units, so the
        # supplementary character in the string costs two of them. A
        # per-codepoint count reports column 15 and offset 27 here.
        src = 'search synth\nlet a = "\U0001d11e" + 1e+\n'
        err = lex_error(src)
        self.assertEqual(err.diagnostic['code'], 'L005')
        self.assertEqual((err.line, err.col), (2, 16))
        self.assertEqual(err.diagnostic['location'], {'line': 2, 'column': 16})
        self.assertEqual(err.diagnostic['span'], {'start': 28, 'end': 31})
        self.assertEqual(src.index('1e+'), 27)


class IterationsFoldingTests(unittest.TestCase):
    """`iterations:` folds a finite literal to int and refuses the rest."""

    SRC = ('search synth\n'
           'solid().subchain(iterations: %s){ .noise() }.write(o0)\n')

    def _iterations(self, literal):
        program = parse(lex(self.SRC % literal), registry())
        found = []

        def walk(node):
            if isinstance(node, dict):
                if node.get('type') == 'Subchain' and 'iterations' in node:
                    found.append(node['iterations'])
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(program)
        return found

    def test_unrepresentable_literal_is_a_diagnostic_not_an_overflow_error(self):
        # `float('9' * 400)` is inf and `int(math.floor(inf))` raises
        # OverflowError, so the frontend has to emit a located P006 instead.
        for literal in ('1e400', '1e309', '9' * 400):
            with self.subTest(literal=literal[:8]):
                err = parse_error(self.SRC % literal)
                self.assertEqual(err.diagnostic['code'], 'P006')
                self.assertEqual(err.diagnostic['stage'], 'parser')
                self.assertEqual(err.diagnostic['severity'], 'error')
                self.assertIn('Expected number value for subchain iterations',
                              err.message)
                self.assertEqual(err.diagnostic['location'],
                                 {'line': 2, 'column': 30})
                self.assertEqual((self.SRC % literal).split('\n')[1][err.col - 1],
                                 literal[0])

    def test_underflow_and_largest_finite_literals_still_fold(self):
        self.assertEqual(self._iterations('4'), [4])
        self.assertEqual(self._iterations('2.9'), [2])
        # Underflow to 0.0 is finite, so the existing clamp to 1 applies.
        self.assertEqual(self._iterations('1e-400'), [1])
        self.assertEqual(self._iterations('5e-324'), [1])
        (big,) = self._iterations('1e308')
        self.assertIsInstance(big, int)
        self.assertEqual(big, int(1e308))


if __name__ == '__main__':
    unittest.main()
