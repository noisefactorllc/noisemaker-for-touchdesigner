#!/usr/bin/env python3
"""String escape-sequence parity in the 2.x DSL front end (offline, stdlib only).

Canonical Noisemaker 2.x keeps escapes RAW in the lexeme
(`reference/01-dsl-frontend.md` §1.4 rule 16, §10 item 5 "String escapes NOT
decoded"): the lexer strips the delimiters and reports the two characters
`\\` + `n`, the parser copies that raw lexeme into `{type:'String', value}`,
and only the validator decodes it (`validator.py`
`_decode_json_string_literal_content`, used for `text.text` / `midi.name` ...
per `reference/02-validator.md` §6.9). These tests pin that split so no layer
silently unescapes or truncates:

  1. Standard escapes (\\n, \\t, \\r, \\\\, \\", \\') survive lexing and
     parsing byte-for-byte and decode to the exact canonical characters.
  2. `"foo\\\\"` - an escaped backslash before the closing quote - closes the
     string cleanly; the closing quote is not swallowed and the next token
     keeps its position.
  3. Non-ASCII / UTF-8 text (BMP, combining, astral) inside a literal passes
     through unchanged, with token columns measured in UTF-16 code units.
  4. An unterminated string ending in a trailing backslash (`"abc\\`) raises
     L002 DslSyntaxError at the opening quote, without crashing or looping.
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
from noisemaker.compiler.lang.validator import (  # noqa: E402
    _decode_json_string_literal_content as decode,
)

REGISTRY = EffectRegistry.load_from_directory()


def stream(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def string_tokens(src):
    return [(t.lexeme, t.line, t.col) for t in lex(src) if t.type == 'STRING']


def parse_literal(src):
    """Parse `let v = <literal>` and return the String AST node."""
    program = parse(lex('search synth\nlet v = ' + src + '\n'), REGISTRY)
    return program['vars'][0]['expr']


class StandardEscapeTests(unittest.TestCase):
    def test_standard_escapes_stay_raw_in_the_lexeme_and_parse_verbatim(self):
        cases = (
            ('"a\\nb"', 'a\\nb'),
            ('"a\\tb"', 'a\\tb'),
            ('"a\\rb"', 'a\\rb'),
            ('"a\\\\b"', 'a\\\\b'),
            ('"a\\"b"', 'a\\"b'),
            ("'a\\'b'", "a\\'b"),
        )
        for source, raw in cases:
            with self.subTest(source=source):
                self.assertEqual(string_tokens(source), [(raw, 1, 1)])
                node = parse_literal(source)
                self.assertEqual(node, {'type': 'String', 'value': raw})

    def test_standard_escapes_decode_to_exact_canonical_characters(self):
        cases = (
            ('a\\nb', 'a\nb'),
            ('a\\tb', 'a\tb'),
            ('a\\rb', 'a\rb'),
            ('a\\\\b', 'a\\b'),
            ('a\\"b', 'a"b'),
            ("a\\'b", "a'b"),
            ('\\n\\t\\r', '\n\t\r'),
            ('\\\\\\"', '\\"'),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(decode(raw), expected)

    def test_escapes_do_not_survive_as_literal_backslash_pairs_after_decode(self):
        node = parse_literal('"tab\\there"')
        self.assertEqual(node['value'], 'tab\\there')
        self.assertNotIn('\t', node['value'])
        self.assertEqual(decode(node['value']), 'tab\there')


class EscapedBackslashBeforeClosingQuoteTests(unittest.TestCase):
    def test_escaped_backslash_does_not_swallow_the_closing_quote(self):
        got = stream('x("foo\\\\")\n')
        self.assertEqual(
            [('IDENT', 'x', 1, 1), ('LPAREN', '(', 1, 2), ('STRING', 'foo\\\\', 1, 3),
             ('RPAREN', ')', 1, 10), ('EOF', '', 2, 1)],
            got,
        )

    def test_parsed_value_is_a_single_trailing_backslash(self):
        node = parse_literal('"foo\\\\"')
        self.assertEqual(node['value'], 'foo\\\\')
        self.assertEqual(decode(node['value']), 'foo\\')

    def test_even_backslashes_then_text_stay_inside_the_literal(self):
        # Two backslashes: the second escapes the first, `b` is ordinary text.
        self.assertEqual(string_tokens('x("a\\\\b", 1)\n'),
                         [('a\\\\b', 1, 3)])
        self.assertEqual(stream('x("a\\\\b", 1)\n')[3:5],
                         [('COMMA', ',', 1, 9), ('NUMBER', '1', 1, 11)])

    def test_odd_backslash_escapes_the_interior_quote_and_runs_on(self):
        # One backslash before an interior quote: that quote is escaped, so the
        # literal continues to the NEXT quote. Distinguishes odd from even.
        self.assertEqual(string_tokens('x("a\\"b", 1)\n'),
                         [('a\\"b', 1, 3)])
        self.assertEqual(stream('x("a\\"b", 1)\n')[3:5],
                         [('COMMA', ',', 1, 9), ('NUMBER', '1', 1, 11)])


class UnicodeLiteralTests(unittest.TestCase):
    def test_bmp_and_combining_text_survives_with_utf16_columns(self):
        text = 'h\u00e9llo\u2192'                 # héllo→
        got = string_tokens('x("' + text + '")\n')
        self.assertEqual(got, [(text, 1, 3)])
        self.assertEqual(stream('x("' + text + '")\n')[3], ('RPAREN', ')', 1, 11))
        self.assertEqual(parse_literal('"' + text + '"')['value'], text)

    def test_astral_text_counts_two_utf16_units_per_code_point(self):
        text = '\U0001d11e'                       # 1 code point, 2 UTF-16 units
        got = stream('x("' + text + '")\n')
        self.assertEqual(got[2], ('STRING', text, 1, 3))
        self.assertEqual(got[3], ('RPAREN', ')', 1, 7))
        self.assertEqual(parse_literal('"' + text + '"')['value'], text)

    def test_unicode_escapes_decode_once_and_stay_unicode(self):
        node = parse_literal('"p\\u00e9rt\\u2192"')
        self.assertEqual(node['value'], 'p\\u00e9rt\\u2192')
        self.assertEqual(decode(node['value']), 'p\u00e9rt\u2192')

    def test_unicode_after_an_escape_keeps_utf16_positions(self):
        text = 'a\\nb\u00e9'
        got = stream('x("' + text + '")\n')
        self.assertEqual(got[2], ('STRING', text, 1, 3))
        # 6 UTF-16 units of content after the opening quote at col 3.
        self.assertEqual(got[3], ('RPAREN', ')', 1, 10))


class UnterminatedStringTests(unittest.TestCase):
    def assert_l002(self, src, col):
        with self.assertRaises(DslSyntaxError) as caught:
            lex(src)
        exc = caught.exception
        self.assertEqual(exc.diagnostic['code'], 'L002')
        self.assertEqual((exc.line, exc.col), (1, col))
        self.assertTrue(exc.diagnostic['message'].startswith('Unterminated string literal'))
        self.assertEqual(exc.diagnostic['severity'], 'error')
        return exc.diagnostic

    def test_trailing_backslash_at_eof_is_a_clean_lexer_diagnostic(self):
        diag = self.assert_l002('x("abc\\', 3)
        self.assertEqual(diag['span'], {'start': 2, 'end': 7})

    def test_trailing_backslash_before_newline_is_a_clean_lexer_diagnostic(self):
        self.assert_l002('x("abc\\\n', 3)

    def test_lone_escape_character_inside_a_string_is_diagnosed_not_looped(self):
        # Repeated runs must terminate identically: a bare trailing '\' cannot
        # drive the scanner past EOF in a retry loop.
        first = self.assert_l002('x("abc\\', 3)
        for _ in range(3):
            self.assertEqual(self.assert_l002('x("abc\\', 3), first)

    def test_unterminated_string_never_produces_a_string_token(self):
        with self.assertRaises(DslSyntaxError):
            for token in lex('x("abc\\'):
                self.assertNotEqual(token.type, 'STRING')


if __name__ == '__main__':
    unittest.main()
