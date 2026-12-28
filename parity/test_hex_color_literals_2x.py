"""Hex color literal lengths + invalid-hex L001 diagnostics, 2.x DSL lexer.

Offline parity check for the ported lexer (`td/noisemaker/compiler/lang/lexer.py`)
against the canonical Noisemaker 2.x oracle (`shaders/src/lang/lexer.js` @
569f3f93dc; reference/01-dsl-frontend.md §1.4 rule 11 / §1.9):

  * `#` consumes `[0-9a-fA-F]` and yields ONE `HEX` token only when the whole
    run including `#` is exactly 4, 7 or 9 characters (`#fff`, `#123456`,
    `#12345678`); letter case is preserved in the lexeme (`#aBc`,
    `#AbCdEf09`);
  * every other hex run is NOT a token: the `#` falls through to the catch-all
    and raises `L001` with the exact message `Unexpected character '#' at line
    L col C`, stage `lexer`, severity `error`, a one-character span on the `#`.
    That covers the empty run (`#`), short/long runs (`#1` .. `#123456789`),
    non-hex letters (`#ggg`) and — canonically — a valid-length hex run that is
    immediately followed by an identifier character, because the literal must
    not be followed by `[A-Za-z0-9_]` (`#123g`, `#123456z`, `#123_`).

Every case comes straight from the oracle list; token counts, exact lexemes,
start line/column and diagnostic spans are asserted so an over-long hex run, a
silently truncated lexeme, or a HEX+IDENT split cannot pass.

Python stdlib unittest only: no TouchDesigner, no node, no browser.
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

# Oracle: valid HEX lexemes (leading '#' included).
VALID = [
    '#fff',
    '#123456',
    '#12345678',
    '#aBc',
    '#AbCdEf09',
]

# Oracle: every one of these is L001 at line 1 col 1.
INVALID = [
    '#',
    '#1',
    '#12',
    '#1234',
    '#12345',
    '#1234567',
    '#123456789',
    '#ggg',
    '#123g',
    '#123456z',
    '#123_',
]

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def tokens(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def lex_error(src):
    with unittest.TestCase().assertRaises(DslSyntaxError) as caught:
        lex(src)
    return caught.exception


class HexLiteralLengthTests(unittest.TestCase):
    def test_valid_hex_is_one_hex_token_at_1_1(self):
        for literal in VALID:
            with self.subTest(literal=literal):
                self.assertEqual(tokens(literal),
                                 [('HEX', literal, 1, 1), ('EOF', '', 1, len(literal) + 1)])

    def test_valid_hex_lexeme_preserves_case(self):
        for literal in VALID:
            with self.subTest(literal=literal):
                hexes = [t for t in lex(literal) if t.type == 'HEX']
                self.assertEqual(len(hexes), 1)
                self.assertEqual(hexes[0].lexeme, literal)
                self.assertEqual(len(hexes[0].lexeme), len(literal))

    def test_valid_hex_lengths_are_4_7_9(self):
        self.assertEqual(sorted({len(t.lexeme) for t in lex('#fff #123456 #12345678')
                                 if t.type == 'HEX'}), [4, 7, 9])

    def test_valid_hex_parses_to_color_of_matching_arity(self):
        expected = {
            '#fff': [0xFF / 255.0, 0xFF / 255.0, 0xFF / 255.0, 1.0],
            '#123456': [0x12 / 255.0, 0x34 / 255.0, 0x56 / 255.0, 1.0],
            '#12345678': [0x12 / 255.0, 0x34 / 255.0, 0x56 / 255.0, 0x78 / 255.0],
            '#aBc': [0xAA / 255.0, 0xBB / 255.0, 0xCC / 255.0, 1.0],
            '#AbCdEf09': [0xAB / 255.0, 0xCD / 255.0, 0xEF / 255.0, 0x09 / 255.0],
        }
        for literal, value in expected.items():
            with self.subTest(literal=literal):
                program = parse(lex('search synth\nlet a = %s\n' % literal), registry())
                expr = program['vars'][0]['expr']
                self.assertEqual(expr['type'], 'Color')
                self.assertEqual(expr['value'], value)


class InvalidHexDiagnosticTests(unittest.TestCase):
    def assert_l001(self, src, start, line=1, col=1):
        err = lex_error(src)
        diag = err.diagnostic
        self.assertEqual(diag['code'], 'L001')
        self.assertEqual(diag['stage'], 'lexer')
        self.assertEqual(diag['severity'], 'error')
        self.assertEqual((err.line, err.col), (line, col))
        self.assertEqual(diag['location'], {'line': line, 'column': col})
        self.assertEqual(diag['span'], {'start': start, 'end': start + 1})
        self.assertEqual(err.message,
                         "Unexpected character '#' at line %d col %d" % (line, col))

    def test_every_invalid_form_raises_l001_at_1_1(self):
        for src in INVALID:
            with self.subTest(src=src):
                self.assert_l001(src, 0)

    def test_invalid_hex_never_yields_a_hex_token(self):
        for src in INVALID:
            with self.subTest(src=src):
                with self.assertRaises(DslSyntaxError):
                    lex(src)

    def test_hex_followed_by_identifier_char_is_l001_not_hex_plus_ident(self):
        # Canonical oracle: the literal may not be followed by [A-Za-z0-9_].
        for src in ('#123g', '#123456z', '#123_', '#123456789'):
            with self.subTest(src=src):
                err = lex_error(src)
                self.assertEqual(err.diagnostic['code'], 'L001')
                self.assertEqual(err.message,
                                 "Unexpected character '#' at line 1 col 1")

    def test_invalid_hex_position_inside_expression(self):
        src = 'let a = #12345'
        self.assert_l001(src, 8, line=1, col=9)

    def test_invalid_hex_position_on_later_line(self):
        src = 'search synth\n #1234567'
        self.assert_l001(src, 14, line=2, col=2)


if __name__ == '__main__':
    unittest.main()
