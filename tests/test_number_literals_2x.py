"""Numeric literals and malformed-literal diagnostics in the 2.x DSL lexer/parser.

Pins reference/01-dsl-frontend.md §1.4 rules 13/17 (as extended by this port):
plain and leading-dot literals (`12`, `3.5`, `.5`), scientific notation
(`1e-3`, `2.5e+2`, `1E+3`, `0e0`, `.5e1`) lexed whole as ONE `NUMBER` token and
parsed to the exact IEEE-754 value, signs as parser unary (`-1e-3` is
MINUS + NUMBER at their own columns), and glued malformed literals rejected
with a positioned diagnostic instead of NaN, a truncated mantissa, or a
mysterious downstream P001:

  * `1e`, `1e+`, `1e-`, `.5e`, `1e3e4`, `1e3E+4` -> `L005` at the literal's
    first character (line/col of the leading digit or `.`), with the span
    covering exactly the malformed text.
  * `1.2.3`, `.5.5`, `1e3.5` goose a glued second fraction -> `P001`
    "Malformed number literal '<whole run>'" at the first fragment.

Non-vacuity: the expected values are the exact doubles (0.001, 250.0, 5.0, ...),
the exact token offsets, and the exact diagnostic line/col/span, so dropping the
exponent from the lexeme, truncating `1e3e4` to `1e3`, reporting at the blamed
`e` instead of the literal start, or merely surfacing the generic downstream
"Expected '(' at ..." all fail. Also asserted: the same text inside a comment or
a string stays trivia/content, and a hex colour containing `e` is untouched.

Python stdlib unittest only; no TouchDesigner, no node.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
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


def lex_error(src):
    with unittest.TestCase().assertRaises(DslSyntaxError) as caught:
        lex(src)
    return caught.exception


def parse_error(src):
    with unittest.TestCase().assertRaises(DslSyntaxError) as caught:
        parse(lex(src), registry())
    return caught.exception


def var_value(literal):
    """Parse `let a = <literal>` and return the folded Number value."""
    program = parse(lex('search synth\nlet a = %s\n' % literal), registry())
    expr = program['vars'][0]['expr']
    assert expr['type'] == 'Number', expr
    return expr['value']


class AcceptedLiteralTests(unittest.TestCase):
    def test_plain_and_fractional_literals_unchanged(self):
        self.assertEqual(numbers('12 3.5 .5'), ['12', '3.5', '.5'])

    def test_scientific_notation_lexes_whole_as_one_number(self):
        for lexeme in ('1e-3', '2.5e+2', '1e5', '1E+3', '0e0', '2e0'):
            with self.subTest(lexeme=lexeme):
                self.assertEqual(numbers(lexeme), [lexeme])

    def test_leading_dot_literal_takes_an_exponent(self):
        self.assertEqual(numbers('.5e1'), ['.5e1'])
        self.assertEqual(numbers('.5e-2'), ['.5e-2'])

    def test_exponent_literal_keeps_start_line_and_column(self):
        self.assertEqual(tokens('1e-3+2'), [
            ('NUMBER', '1e-3', 1, 1),
            ('PLUS', '+', 1, 5),
            ('NUMBER', '2', 1, 6),
            ('EOF', '', 1, 7),
        ])

    def test_sign_stays_a_parser_unary_Token(self):
        self.assertEqual(tokens('-1e-3'), [
            ('MINUS', '-', 1, 1),
            ('NUMBER', '1e-3', 1, 2),
            ('EOF', '', 1, 6),
        ])

    def test_literal_does_not_swallow_a_following_operator_or_member(self):
        self.assertEqual(numbers('1e5*2'), ['1e5', '2'])
        self.assertEqual(numbers('1.5e2+1'), ['1.5e2', '1'])

    def test_hex_colour_with_an_e_is_not_a_number(self):
        self.assertEqual(tokens('#24e4ff'), [('HEX', '#24e4ff', 1, 1), ('EOF', '', 1, 8)])


class AcceptedLiteralValueTests(unittest.TestCase):
    def test_scientific_values_parse_to_exact_doubles(self):
        cases = {
            '1e-3': 0.001,
            '2.5e+2': 250.0,
            '1e5': 100000.0,
            '1E+3': 1000.0,
            '0e0': 0.0,
            '.5e1': 5.0,
        }
        for lexeme, expected in cases.items():
            with self.subTest(lexeme=lexeme):
                self.assertEqual(var_value(lexeme), expected)

    def test_no_nan_from_a_well_formed_literal(self):
        value = var_value('1e-3')
        self.assertFalse(value != value)  # NaN is the only value unequal to itself
        self.assertEqual(value, 0.001)

    def test_unary_minus_applies_to_the_whole_exponent_literal(self):
        self.assertEqual(var_value('-1e-3'), -0.001)
        self.assertEqual(var_value('-2.5e+2'), -250.0)

    def test_exponent_literal_folds_in_arithmetic(self):
        self.assertEqual(var_value('1e5*2'), 200000.0)
        self.assertEqual(var_value('1.5e2+1'), 151.0)


class MalformedExponentTests(unittest.TestCase):
    def assert_malformed_exponent(self, src, literal, line, col):
        err = lex_error(src)
        self.assertIsNotNone(err.diagnostic)
        self.assertEqual(err.diagnostic['code'], 'L005')
        self.assertEqual(err.diagnostic['severity'], 'error')
        self.assertEqual(err.diagnostic['stage'], 'lexer')
        self.assertEqual((err.line, err.col), (line, col))
        self.assertEqual(err.diagnostic['location'], {'line': line, 'column': col})
        self.assertIn("Malformed number literal '%s'" % literal, err.message)
        self.assertTrue(err.message.endswith('at line %d col %d' % (line, col)), err.message)
        # span is zero-based code-unit offsets over the source, covering exactly the
        # malformed text and starting at the literal's first character.
        span = err.diagnostic['span']
        self.assertEqual(span['start'], col - 1)
        self.assertEqual(span['end'] - span['start'], len(literal))

    def test_exponent_without_digits(self):
        self.assert_malformed_exponent('1e', '1e', 1, 1)
        self.assert_malformed_exponent('1e+', '1e+', 1, 1)
        self.assert_malformed_exponent('1e-', '1e-', 1, 1)
        self.assert_malformed_exponent('2.5E', '2.5E', 1, 1)

    def test_leading_dot_literal_without_exponent_digits(self):
        self.assert_malformed_exponent('.5e', '.5e', 1, 1)
        self.assert_malformed_exponent('.5e+', '.5e+', 1, 1)

    def test_second_exponent_marker_is_not_truncated(self):
        self.assert_malformed_exponent('1e3e4', '1e3e4', 1, 1)
        self.assert_malformed_exponent('1e3E+4', '1e3E+4', 1, 1)

    def test_diagnostic_points_at_the_literal_not_the_following_token(self):
        # The lexeme before it is 4 chars on this line; col must be 9, not 10/11.
        src = 'search synth\nlet a = 1e+;'
        err = lex_error(src)
        self.assertEqual(err.diagnostic['code'], 'L005')
        self.assertEqual((err.line, err.col), (2, 9))
        self.assertIn("Malformed number literal '1e+'", err.message)

    def test_trimming_to_the_mantissa_is_rejected_not_silent(self):
        # `1e+2` is valid; `1e+` must NOT lex as just `1` (that was the old behaviour).
        self.assertEqual(numbers('1e+2'), ['1e+2'])
        with self.assertRaises(DslSyntaxError):
            lex('1e+')


class MalformedFractionTests(unittest.TestCase):
    def assert_glued_fraction(self, src, literal, line, col):
        err = parse_error(src)
        self.assertEqual(err.diagnostic['code'], 'P001')
        self.assertEqual(err.diagnostic['stage'], 'parser')
        self.assertEqual((err.line, err.col), (line, col))
        self.assertIn("Malformed number literal '%s'" % literal, err.message)
        self.assertNotIn('Expected', err.message)

    def test_second_decimal_point(self):
        self.assert_glued_fraction('search synth\nlet a = 1.2.3\n', '1.2.3', 2, 9)

    def test_second_decimal_point_after_a_leading_dot_literal(self):
        self.assert_glued_fraction('search synth\nlet a = .5.5\n', '.5.5', 2, 9)

    def test_fraction_after_an_exponent(self):
        self.assert_glued_fraction('search synth\nlet a = 1e3.5\n', '1e3.5', 2, 9)

    def test_plain_fraction_and_member_access_still_parse(self):
        self.assertEqual(var_value('1.25'), 1.25)
        self.assertEqual(var_value('1.2+3'), 4.2)


class TriviaAndStringTests(unittest.TestCase):
    def test_malformed_exponent_in_a_comment_is_trivia(self):
        self.assertEqual(tokens('// 1e + 1e+'), [
            ('COMMENT', '// 1e + 1e+', 1, 1),
            ('EOF', '', 1, 12),
        ])

    def test_malformed_exponent_in_a_string_is_content(self):
        self.assertEqual(tokens('"1e+"'), [('STRING', '1e+', 1, 1), ('EOF', '', 1, 6)])


if __name__ == '__main__':
    unittest.main()
