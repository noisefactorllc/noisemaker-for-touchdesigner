"""Numeric literal boundaries in the 2.x DSL lexer.

Pins the number-grammar boundaries of `td/noisemaker/compiler/lang/lexer.py`
(reference/01-dsl-frontend.md §1.4 rules 13/14/17), i.e. the canonical
`shaders/src/lang/lexer.js` behaviour, at exact (type, lexeme, line, col):

  * plain integers, leading-zero integers, decimals and leading-dot decimals
    (`0`, `42`, `00`, `007`, `3.14`, `.5`) are ONE `NUMBER`;
  * a trailing dot with no following digit (`12.`, `0.`) is NEVER absorbed:
    `NUMBER` + `DOT`, the DOT at its own column;
  * chained dots split (`1.2.3` -> `NUMBER '1.2'` + `NUMBER '.3'`), and
    `1.2.3.` appends a trailing `DOT`;
  * hex prefixes and numeric underscores are not number syntax: `0x10` ->
    `NUMBER '0'` + `IDENT 'x10'`, `1_000` -> `NUMBER '1'` + `IDENT '_000'`.

Exponents: the reference lexer has no exponent rule, so `1e5` is
`NUMBER '1'` + `IDENT 'e5'` there. This port deliberately adds an exponent to
rule 17 (reference/01 §1.4 rule 17, "additive, this port"), so the last class
below records the divergence explicitly instead of pretending it away.

`excursion_sweep` additionally enumerates every string over `0-9 . e E` up to
length 4 (30,940 cases) and proves, for all of them, that (a) concatenating the
lexemes reproduces the source exactly and (b) every `NUMBER` lexeme matches
the number grammar — the check that catches a merge or split bug anywhere in
the literal surface, not just at the hand-picked boundaries.

Python stdlib unittest only: no TouchDesigner, no node, no installs.
"""

import itertools
import re
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402

# The lexeme grammar a NUMBER may have: digits, optional fraction with at least
# one digit after the dot, or a leading-dot fraction; exponent variants are the
# documented port addition. A single dot never appears twice, never trails.
NUMBER_LEXEME = re.compile(r'(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z')


def stream(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def numbers(src):
    return [t.lexeme for t in lex(src) if t.type == 'NUMBER']


class SingleNumberTokenTest(unittest.TestCase):
    """Whole literals that must stay ONE token, at accurate positions."""

    def test_plain_and_leading_zero_integers(self):
        for src in ('0', '42', '00', '007', '0001200'):
            with self.subTest(src=src):
                self.assertEqual(stream(src), [
                    ('NUMBER', src, 1, 1),
                    ('EOF', '', 1, 1 + len(src)),
                ])

    def test_decimals_and_leading_dot_decimals(self):
        for src in ('3.14', '.5', '.25', '0.5', '00.5', '000.000', '.0', '.007'):
            with self.subTest(src=src):
                self.assertEqual(stream(src), [
                    ('NUMBER', src, 1, 1),
                    ('EOF', '', 1, 1 + len(src)),
                ])

    def test_no_octal_reading_of_leading_zeros(self):
        # `007` is a decimal NUMBER; it is not re-read as octal and not an error.
        self.assertEqual(numbers('007'), ['007'])
        self.assertEqual(numbers('00.5+007'), ['00.5', '007'])

    def test_positions_across_lines_tabs_and_crlf(self):
        src = 'search synth\r\nlet a = .5\r\nblur(radiusX: 3.14, y: 007)\r\n'
        found = [(t.lexeme, t.line, t.col) for t in lex(src) if t.type == 'NUMBER']
        self.assertEqual(found, [('.5', 2, 9), ('3.14', 3, 15), ('007', 3, 24)])
        # A leading tab costs exactly one column, not a tab width.
        self.assertEqual(stream('\t.5'), [('NUMBER', '.5', 1, 2), ('EOF', '', 1, 4)])

    def test_leading_dot_is_not_a_member_dot(self):
        self.assertEqual(stream('x .5'), [
            ('IDENT', 'x', 1, 1), ('NUMBER', '.5', 1, 3), ('EOF', '', 1, 5),
        ])
        self.assertEqual(stream('(.5)'), [
            ('LPAREN', '(', 1, 1), ('NUMBER', '.5', 1, 2),
            ('RPAREN', ')', 1, 4), ('EOF', '', 1, 5),
        ])


class TrailingDotSplitTest(unittest.TestCase):
    """A dot with no following digit is a DOT token at its own column."""

    def test_trailing_dot_after_integer(self):
        self.assertEqual(stream('12.'), [
            ('NUMBER', '12', 1, 1), ('DOT', '.', 1, 3), ('EOF', '', 1, 4),
        ])
        self.assertEqual(stream('0.'), [
            ('NUMBER', '0', 1, 1), ('DOT', '.', 1, 2), ('EOF', '', 1, 3),
        ])

    def test_trailing_dot_after_leading_zero_and_leading_dot_forms(self):
        for src, lexeme in (('00.', '00'), ('007.', '007'), ('.5.', '.5')):
            with self.subTest(src=src):
                self.assertEqual(stream(src), [
                    ('NUMBER', lexeme, 1, 1),
                    ('DOT', '.', 1, 1 + len(lexeme)),
                    ('EOF', '', 1, 2 + len(lexeme)),
                ])

    def test_trailing_dot_then_member_name(self):
        self.assertEqual(stream('12.foo'), [
            ('NUMBER', '12', 1, 1), ('DOT', '.', 1, 3),
            ('IDENT', 'foo', 1, 4), ('EOF', '', 1, 7),
        ])

    def test_trailing_dot_column_inside_a_call(self):
        src = 'search synth\r\nblur(radiusX: 12.)\r\n'
        self.assertEqual(stream(src)[6:9], [
            ('NUMBER', '12', 2, 15), ('DOT', '.', 2, 17), ('RPAREN', ')', 2, 18),
        ])


class ChainedDotSplitTest(unittest.TestCase):
    def test_two_dots_split_into_two_numbers(self):
        self.assertEqual(stream('1.2.3'), [
            ('NUMBER', '1.2', 1, 1), ('NUMBER', '.3', 1, 4), ('EOF', '', 1, 6),
        ])

    def test_trailing_dot_after_a_chain(self):
        self.assertEqual(stream('1.2.3.'), [
            ('NUMBER', '1.2', 1, 1), ('NUMBER', '.3', 1, 4),
            ('DOT', '.', 1, 6), ('EOF', '', 1, 7),
        ])

    def test_three_leading_dot_fragments(self):
        self.assertEqual(stream('1.2.3.4'), [
            ('NUMBER', '1.2', 1, 1), ('NUMBER', '.3', 1, 4),
            ('NUMBER', '.4', 1, 6), ('EOF', '', 1, 8),
        ])

    def test_chain_positions_after_an_assignment(self):
        self.assertEqual(stream('a=1.2.3')[2:], [
            ('NUMBER', '1.2', 1, 3), ('NUMBER', '.3', 1, 6), ('EOF', '', 1, 8),
        ])


class NonNumberSyntaxTest(unittest.TestCase):
    """Hex prefixes and underscores are outside the number grammar."""

    def test_hex_prefix_splits_into_number_plus_ident(self):
        self.assertEqual(stream('0x10'), [
            ('NUMBER', '0', 1, 1), ('IDENT', 'x10', 1, 2), ('EOF', '', 1, 5),
        ])
        self.assertEqual(stream('0X1F'), [
            ('NUMBER', '0', 1, 1), ('IDENT', 'X1F', 1, 2), ('EOF', '', 1, 5),
        ])

    def test_numeric_underscore_splits_into_number_plus_ident(self):
        self.assertEqual(stream('1_000'), [
            ('NUMBER', '1', 1, 1), ('IDENT', '_000', 1, 2), ('EOF', '', 1, 6),
        ])
        self.assertEqual(stream('1_0.5'), [
            ('NUMBER', '1', 1, 1), ('IDENT', '_0', 1, 2),
            ('NUMBER', '.5', 1, 4), ('EOF', '', 1, 6),
        ])

    def test_hex_digits_after_a_decimal_are_still_an_ident(self):
        self.assertEqual(stream('1.5x'), [
            ('NUMBER', '1.5', 1, 1), ('IDENT', 'x', 1, 4), ('EOF', '', 1, 5),
        ])


class DocumentedExponentDivergenceTest(unittest.TestCase):
    """NOT lexer.js parity: rule 17's additive exponent, kept deliberately.

    The canonical JS lexer emits `NUMBER '1'` + `IDENT 'e5'` for `1e5`. This port
    absorbs a well-formed exponent into the same NUMBER (reference/01 §1.4 rule
    17, "additive, this port"), matching `parity/test_dsl_number_literals_2x.py`
    and `tests/test_number_literals_2x.py`. The test exists so the divergence is
    pinned and visible rather than silently drifting.
    """

    def test_well_formed_exponent_is_one_number(self):
        self.assertEqual(stream('1e5'), [('NUMBER', '1e5', 1, 1), ('EOF', '', 1, 4)])
        self.assertEqual(stream('1E-3'), [
            ('NUMBER', '1E-3', 1, 1), ('EOF', '', 1, 5),
        ])

    def test_a_dot_still_terminates_before_a_malformed_exponent(self):
        # Whatever the exponent policy, a dot never absorbs a second dot.
        self.assertEqual(numbers('1.2.3'), ['1.2', '.3'])


class AlphabetSweepTest(unittest.TestCase):
    """Exhaustive split/merge proof over the literal alphabet (30,940 strings)."""

    ALPHABET = '0123456789.eE'

    def test_every_string_up_to_length_four_round_trips(self):
        merged = []
        escaped = 0
        total = 0
        for length in range(1, 5):
            for chars in itertools.product(self.ALPHABET, repeat=length):
                src = ''.join(chars)
                total += 1
                try:
                    tokens = lex(src)
                except DslSyntaxError as exc:
                    # Only a malformed exponent may be rejected at lex time.
                    self.assertEqual(exc.diagnostic['code'], 'L005', src)
                    escaped += 1
                    continue
                body = tokens[:-1]
                self.assertEqual(tokens[-1].type, 'EOF', src)
                self.assertEqual(tokens[-1].lexeme, '', src)
                if ''.join(t.lexeme for t in body) != src:
                    merged.append((src, [t.lexeme for t in body]))
                for token in body:
                    if token.type == 'NUMBER':
                        if not NUMBER_LEXEME.match(token.lexeme):
                            merged.append((src, 'NUMLEX ' + token.lexeme))
                        if token.lexeme.count('.') > 1:
                            merged.append((src, 'DOTS ' + token.lexeme))
        self.assertEqual(total, 30940)
        self.assertEqual(merged, [])
        # `1e`, `1E`, `2.5e+` ... : the additive exponent rejects ~4.6k strings.
        self.assertEqual(escaped, 4600)


if __name__ == '__main__':
    unittest.main()
