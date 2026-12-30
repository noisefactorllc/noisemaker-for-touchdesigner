"""Leading-zero fractions and the decimal member separator, 2.x DSL lexer.

Pins the canonical 2.x `shaders/src/lang/lexer.js` contract
(`reference/01-dsl-frontend.md` §1.4 rules 13/14/17) for the two places where a
`0`-padded digit run and a `.` can be confused in the ported lexer
(`td/noisemaker/compiler/lang/lexer.py`):

  * a `0`-padded digit run is plain decimal, never octal and never a lex
    error: `00`, `007`, `090` are one `NUMBER` with value 0.0 / 7.0 / 90.0;
  * a `0`-padded run followed by `.` and digits is ONE fractional `NUMBER`:
    `00.5` -> 0.5, `000.25` -> 0.25, `0000.125` -> 0.125;
  * the separator rule is decided by the character after the `.`: a digit is
    absorbed into the literal (`1.5`, `00.5`), anything else ends the number
    and emits `DOT` (`1.foo`, `000.5.foo`, `0.5.foo`), so the identifiers and
    the `.` columns stay exact.

Non-vacuity: every case asserts the full `(type, lexeme, line, col)` tuple and
the folded Number value, so absorbing the dot into `1.foo`, splitting `00.5`
after its second `0`, dropping a leading zero from the lexeme, or reading
`090` as octal all fail. Exponent and trailing-dot behaviour are deliberately
not asserted here; they are covered by `tests/test_number_literals_2x.py` and
`parity/test_number_literal_edge_cases.py`.

Python stdlib unittest only: no TouchDesigner, no node.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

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


def var_value(literal):
    """Fold `let a = <literal>` and return the Number value."""
    program = parse(lex('search synth\nlet a = %s\n' % literal), registry())
    expr = program['vars'][0]['expr']
    assert expr['type'] == 'Number', expr
    return expr['value']


class LeadingZeroFractionTests(unittest.TestCase):
    def test_zero_padded_fraction_is_one_number_token(self):
        for literal in ('00.5', '000.25', '0000.125'):
            with self.subTest(literal=literal):
                self.assertEqual(tokens(literal), [
                    ('NUMBER', literal, 1, 1),
                    ('EOF', '', 1, len(literal) + 1),
                ])

    def test_zero_padded_fraction_keeps_its_exact_double(self):
        for literal, expected in (('00.5', 0.5), ('000.25', 0.25),
                                  ('0000.125', 0.125)):
            with self.subTest(literal=literal):
                self.assertEqual(var_value(literal), expected)

    def test_zero_padded_lexeme_is_not_normalised(self):
        self.assertEqual([t.lexeme for t in lex('00.5') if t.type == 'NUMBER'],
                         ['00.5'])
        self.assertEqual([t.lexeme for t in lex('000.25') if t.type == 'NUMBER'],
                         ['000.25'])

    def test_zero_padded_fraction_ahead_of_an_operator(self):
        self.assertEqual(tokens('000.25+00.5'), [
            ('NUMBER', '000.25', 1, 1),
            ('PLUS', '+', 1, 7),
            ('NUMBER', '00.5', 1, 8),
            ('EOF', '', 1, 12),
        ])
        self.assertEqual(var_value('000.25+00.5'), 0.75)


class LeadingZeroIntegerControlTests(unittest.TestCase):
    def test_zero_padded_integer_is_decimal_not_octal(self):
        for literal, expected in (('00', 0.0), ('007', 7.0), ('090', 90.0),
                                  ('000', 0.0)):
            with self.subTest(literal=literal):
                self.assertEqual(tokens(literal)[0], ('NUMBER', literal, 1, 1))
                self.assertEqual(var_value(literal), expected)

    def test_zero_padded_integer_run_is_not_split(self):
        self.assertEqual(tokens('090+007')[:3], [
            ('NUMBER', '090', 1, 1),
            ('PLUS', '+', 1, 4),
            ('NUMBER', '007', 1, 5),
        ])


class DecimalMemberSeparatorTests(unittest.TestCase):
    def test_digit_after_the_dot_is_absorbed(self):
        for literal in ('1.5', '0.5', '00.5'):
            with self.subTest(literal=literal):
                self.assertEqual(tokens(literal), [
                    ('NUMBER', literal, 1, 1),
                    ('EOF', '', 1, len(literal) + 1),
                ])

    def test_identifier_after_the_dot_ends_the_number(self):
        self.assertEqual(tokens('1.foo'), [
            ('NUMBER', '1', 1, 1),
            ('DOT', '.', 1, 2),
            ('IDENT', 'foo', 1, 3),
            ('EOF', '', 1, 6),
        ])

    def test_identifier_after_a_fraction_ends_the_number(self):
        for literal, ident_col in (('0.5.foo', 5), ('1.5.foo', 5)):
            with self.subTest(literal=literal):
                number = literal.split('.')[0] + '.' + literal.split('.')[1]
                self.assertEqual(tokens(literal), [
                    ('NUMBER', number, 1, 1),
                    ('DOT', '.', 1, 4),
                    ('IDENT', 'foo', 1, ident_col),
                    ('EOF', '', 1, 8),
                ])

    def test_identifier_after_a_zero_padded_fraction_ends_the_number(self):
        self.assertEqual(tokens('00.5.foo'), [
            ('NUMBER', '00.5', 1, 1),
            ('DOT', '.', 1, 5),
            ('IDENT', 'foo', 1, 6),
            ('EOF', '', 1, 9),
        ])

    def test_member_separator_after_a_zero_padded_integer(self):
        self.assertEqual(tokens('010.foo'), [
            ('NUMBER', '010', 1, 1),
            ('DOT', '.', 1, 4),
            ('IDENT', 'foo', 1, 5),
            ('EOF', '', 1, 8),
        ])

    def test_separator_decision_follows_the_immediate_next_character(self):
        # `.` then digit -> number; `.` then `.` -> DOT + leading-dot number.
        self.assertEqual(tokens('1..5'), [
            ('NUMBER', '1', 1, 1),
            ('DOT', '.', 1, 2),
            ('NUMBER', '.5', 1, 3),
            ('EOF', '', 1, 5),
        ])

    def test_fraction_then_member_keeps_its_value(self):
        self.assertEqual(var_value('0.5'), 0.5)
        self.assertEqual(var_value('1.5'), 1.5)


if __name__ == '__main__':
    unittest.main()
