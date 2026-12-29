"""Hex color literal lengths and L001 invalid-# diagnostics, 2.x DSL lexer.

Offline parity check of the ported lexer (`td/noisemaker/compiler/lang/lexer.py`,
rule 11) against the canonical 2.x oracle `shaders/src/lang/lexer.js`
(reference/01-dsl-frontend.md §1.4 rule 11):

  * `#` consumes `[0-9a-fA-F]` and emits ONE `HEX` token only when the run
    including `#` is exactly 4, 7 or 9 characters -- 3, 6 or 8 hex digits
    (`#abc`, `#000`, `#fff`, `#a1b2c3`, `#11223344`, mixed case preserved);
  * every other `#` run falls through to the catch-all and raises `L001`
    `Unexpected character '#'` at the `#` position: empty run (`#`), wrong
    lengths (`#12`, `#1234`, `#12345`, `#1234567`, `#123456789`), non-hex
    characters (`#ggg`), and a valid-length run followed by `[A-Za-z0-9_]`
    (`#123g`, `#123_`), which must never split into HEX + IDENT.

Token counts, exact lexemes, start line/column, and diagnostic code/stage/
severity/location/span are asserted. Python stdlib unittest only.

Position anchors below were read off the live lexer, not assumed:
`solid(color: #a1b2c3)` puts `#` at col 14 and `HEX` at 1:14..(col 21 for `)`).
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402

# Valid: 3, 6 and 8 hex digits, lower/upper/mixed.
VALID = ['#abc', '#000', '#fff', '#a1b2c3', '#11223344', '#AbCdEf', '#ABCDEF12']

# Invalid: bad lengths, non-hex letters, bare '#', trailing ident char.
INVALID = [
    '#', '#12', '#1234', '#12345', '#1234567', '#123456789',
    '#ggg', '#123g', '#123_',
]


def tokens(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def lex_error(src):
    with unittest.TestCase().assertRaises(DslSyntaxError) as caught:
        lex(src)
    return caught.exception


class ValidHexLiteralTests(unittest.TestCase):
    def test_valid_hex_is_one_hex_token_at_1_1(self):
        for literal in VALID:
            with self.subTest(literal=literal):
                self.assertEqual(
                    tokens(literal),
                    [('HEX', literal, 1, 1), ('EOF', '', 1, len(literal) + 1)])

    def test_valid_hex_lengths_are_exactly_4_7_or_9(self):
        for literal in VALID:
            with self.subTest(literal=literal):
                self.assertIn(len(literal), (4, 7, 9))
                (token,) = [t for t in lex(literal) if t.type == 'HEX']
                self.assertEqual(token.lexeme, literal)

    def test_hex_digit_counts_are_3_6_or_8(self):
        counts = {len(t.lexeme) - 1 for t in lex(' '.join(VALID)) if t.type == 'HEX'}
        self.assertEqual(counts, {3, 6, 8})

    def test_hex_in_effect_call_argument_keeps_punctuation_positions(self):
        self.assertEqual(
            tokens('solid(color: #a1b2c3)'),
            [('IDENT', 'solid', 1, 1), ('LPAREN', '(', 1, 6),
             ('IDENT', 'color', 1, 7), ('COLON', ':', 1, 12),
             ('HEX', '#a1b2c3', 1, 14), ('RPAREN', ')', 1, 21),
             ('EOF', '', 1, 22)])

    def test_eight_digit_hex_in_call_with_semicolon_and_comma(self):
        self.assertEqual(
            tokens('write(o0, #11223344);'),
            [('WRITE', 'write', 1, 1), ('LPAREN', '(', 1, 6),
             ('OUTPUT_REF', 'o0', 1, 7), ('COMMA', ',', 1, 9),
             ('HEX', '#11223344', 1, 11), ('RPAREN', ')', 1, 20),
             ('SEMICOLON', ';', 1, 21), ('EOF', '', 1, 22)])

    def test_two_hex_literals_in_one_statement(self):
        types = [t[0] for t in tokens('let a=#11223344, b=#abc;')]
        self.assertEqual(types.count('HEX'), 2)


class InvalidHexDiagnosticTests(unittest.TestCase):
    def assert_l001(self, src, start, line=1, col=1):
        err = lex_error(src)
        diag = err.diagnostic
        self.assertEqual((err.line, err.col), (line, col))
        self.assertEqual(diag['code'], 'L001')
        self.assertEqual(diag['stage'], 'lexer')
        self.assertEqual(diag['severity'], 'error')
        self.assertEqual(diag['location'], {'line': line, 'column': col})
        self.assertEqual(diag['span'], {'start': start, 'end': start + 1})
        self.assertEqual(err.message,
                         "Unexpected character '#' at line %d col %d" % (line, col))

    def test_every_invalid_form_raises_l001_at_1_1(self):
        for src in INVALID:
            with self.subTest(src=src):
                self.assert_l001(src, 0)

    def test_invalid_forms_never_yield_a_hex_token(self):
        for src in INVALID:
            with self.subTest(src=src):
                with self.assertRaises(DslSyntaxError):
                    lex(src)

    def test_invalid_hex_inside_effect_call_anchors_on_hash(self):
        # '#' of `#12345` sits at 1:14; `(`=6, colon=12.
        self.assert_l001('solid(color: #12345)', 13, line=1, col=14)

    def test_invalid_hex_after_valid_hex_on_later_line(self):
        src = 'search synth\nsolid(color: #ggg)'
        self.assertEqual(lex('search synth\nsolid(color: #abc)')[-1].line, 2)
        self.assert_l001(src, 26, line=2, col=14)

    def test_invalid_hex_after_equals_in_expression(self):
        self.assert_l001('let a = #1234567', 8, line=1, col=9)


if __name__ == '__main__':
    unittest.main()
