#!/usr/bin/env python3
"""String literal parity for the 2.x DSL front end (stdlib only, offline).

Pins the canonical 2.x string contract (shaders/src/lang/lexer.js:410-463 and
parser.js:63,1950-1952 as recorded in reference/01-dsl-frontend.md §1.4 rules
15/16) on the points where a hand-written lexer usually drifts:

  * **Triple-quoted** ``\"\"\"...\"\"\"`` is tried before the single/double quote
    rules, captures raw inner text across newlines with no escape processing,
    reports the next token at ``lastLine.length + 4``, and raises ``L002``
    ("Unterminated triple-quoted string at line L col C") at the opening quote
    when EOF arrives first.
  * **Single/double quoted** literals hold the raw, undecoded inner text: the
    escapes ``\\\"``, ``\\'``, ``\\\\`` and the escaped line continuations
    ``\\``+LF / ``\\``+CRLF never close the literal, while a bare ``\\n``, a
    bare ``\\r`` or EOF raises ``L002`` ("Unterminated string literal at line L
    col C") at the opening quote.
  * The parser copies ``token.lexeme`` into ``{type: 'String', value}`` with no
    decoding step.

Non-vacuity: each case asserts the whole token list (lexeme + line/col) or the
exact L002 code/location/span, so a lexer that decodes escapes, closes on an
escaped quote, accepts a bare newline, or loses the triple-quote position fixup
fails here.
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

REGISTRY = EffectRegistry.load_from_directory()


def tokens(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def strings(src):
    return [(t.lexeme, t.line, t.col) for t in lex(src) if t.type == 'STRING']


def parse_literal(src):
    """Parse `let v = <literal>` and return the String AST node."""
    program = parse(lex('search synth\nlet v = ' + src + '\n'), REGISTRY)
    return program['vars'][0]['expr']


def l002(src):
    with unittest.TestCase().assertRaises(DslSyntaxError) as caught:
        lex(src)
    err = caught.exception
    assert err.diagnostic is not None
    return err


class TripleQuotedTests(unittest.TestCase):
    def test_multiline_content_is_raw_and_later_lines_are_tracked(self):
        self.assertEqual(tokens('"""a\nb""" + 1\nz'), [
            ('STRING', 'a\nb', 1, 1),
            ('PLUS', '+', 2, 6),
            ('NUMBER', '1', 2, 8),
            ('IDENT', 'z', 3, 1),
            ('EOF', '', 3, 2),
        ])

    def test_crlf_inside_keeps_the_cr_and_advances_one_line(self):
        self.assertEqual(tokens('"""a\r\nb"""z'), [
            ('STRING', 'a\r\nb', 1, 1),
            ('IDENT', 'z', 2, 5),
            ('EOF', '', 2, 6),
        ])

    def test_single_line_fixup_leaves_the_next_token_one_column_after(self):
        self.assertEqual(tokens('"""a\n"""t'), [
            ('STRING', 'a\n', 1, 1),
            ('IDENT', 't', 2, 4),
            ('EOF', '', 2, 5),
        ])

    def test_lone_cr_stays_on_one_line_inside_the_literal(self):
        self.assertEqual(tokens('"""a\rb"""z'), [
            ('STRING', 'a\rb', 1, 1),
            ('IDENT', 'z', 1, 10),
            ('EOF', '', 1, 11),
        ])

    def test_empty_triple_quoted_literal(self):
        self.assertEqual(tokens('""""""'), [
            ('STRING', '', 1, 1),
            ('EOF', '', 1, 7),
        ])

    def test_bare_and_paired_quotes_are_content_not_delimiters(self):
        self.assertEqual(strings('"""a"b"""'), [('a"b', 1, 1)])
        # `"""a""""` is `"""a"""` followed by a fresh, unterminated `"`.
        self.assertEqual(strings('"""a"""""'), [('a', 1, 1), ('', 1, 8)])

    def test_triple_quoted_strings_do_not_process_escapes(self):
        # The backslash is content; the first `"""` after it closes the string.
        self.assertEqual(tokens('"""a\\""" + 1'), [
            ('STRING', 'a\\', 1, 1),
            ('PLUS', '+', 1, 10),
            ('NUMBER', '1', 1, 12),
            ('EOF', '', 1, 13),
        ])

    def test_astral_text_on_the_last_line_keeps_utf16_columns(self):
        got = tokens('"""a\n\U0001f600b""" + 1')
        self.assertEqual(got[0], ('STRING', 'a\n\U0001f600b', 1, 1))
        self.assertEqual(got[1], ('PLUS', '+', 2, 8))

    def test_parser_stores_the_raw_inner_text(self):
        self.assertEqual(parse_literal('"""a\nb"""'),
                         {'type': 'String', 'value': 'a\nb'})


class TripleQuotedUnterminatedTests(unittest.TestCase):
    def assert_triple_l002(self, src, line, col, span):
        err = l002(src)
        diag = err.diagnostic
        self.assertEqual(diag['code'], 'L002')
        self.assertEqual(diag['severity'], 'error')
        self.assertEqual((err.line, err.col), (line, col))
        self.assertEqual(diag['span'], {'start': span[0], 'end': span[1]})
        self.assertTrue(diag['message'].startswith(
            'Unterminated triple-quoted string at line %d col %d' % (line, col)),
            diag['message'])
        return diag

    def test_eof_before_the_closing_triple_quote(self):
        self.assert_triple_l002('x("""ab\ncd', 1, 3, (2, 10))

    def test_two_quotes_are_not_a_delimiter(self):
        self.assert_triple_l002('"""a""', 1, 1, (0, 6))

    def test_partial_close_after_a_newline_reports_the_opening_position(self):
        self.assert_triple_l002('search synth\nnoise("""ab\ncd', 2, 7, (19, 27))

    def test_no_string_token_is_emitted_for_an_unterminated_triple(self):
        with self.assertRaises(DslSyntaxError):
            for token in lex('x("""ab\ncd'):
                self.assertNotEqual(token.type, 'STRING')


class EscapedQuoteTests(unittest.TestCase):
    def test_double_quoted_escapes_stay_raw_in_the_lexeme(self):
        self.assertEqual(tokens('x("a\\"b\\\'c\\\\d")\n'), [
            ('IDENT', 'x', 1, 1),
            ('LPAREN', '(', 1, 2),
            ('STRING', 'a\\"b\\\'c\\\\d', 1, 3),
            ('RPAREN', ')', 1, 15),
            ('EOF', '', 2, 1),
        ])

    def test_single_quoted_escapes_stay_raw_in_the_lexeme(self):
        self.assertEqual(strings("'a\\'b\\\"c\\\\d'"),
                         [('a\\\'b\\"c\\\\d', 1, 1)])

    def test_escaped_quote_does_not_close_the_literal(self):
        self.assertEqual(tokens("'a\\'b' 1"), [
            ('STRING', 'a\\\'b', 1, 1),
            ('NUMBER', '1', 1, 8),
            ('EOF', '', 1, 9),
        ])

    def test_parser_stores_the_raw_lexeme_not_the_decoded_text(self):
        node = parse_literal('"a\\"b"')
        self.assertEqual(node, {'type': 'String', 'value': 'a\\"b'})


class LineContinuationTests(unittest.TestCase):
    def test_backslash_lf_continues_and_keeps_following_positions(self):
        # The escaped LF keeps the literal open and advances the logical line:
        # `+ 1` sits on line 2 and `z` opens line 3.
        self.assertEqual(tokens('let s = "x\\\ny" + 1\nz'), [
            ('LET', 'let', 1, 1),
            ('IDENT', 's', 1, 5),
            ('EQUAL', '=', 1, 7),
            ('STRING', 'x\\\ny', 1, 9),
            ('PLUS', '+', 2, 4),
            ('NUMBER', '1', 2, 6),
            ('IDENT', 'z', 3, 1),
            ('EOF', '', 3, 2),
        ])

    def test_backslash_crlf_continues_the_literal_on_the_next_line(self):
        # `\` + CRLF is one escaped line break (three characters), so the line
        # advances once and the following tokens take the LF spelling's columns.
        self.assertEqual(tokens('let s = "x\\\r\ny" + 1\nz'), [
            ('LET', 'let', 1, 1),
            ('IDENT', 's', 1, 5),
            ('EQUAL', '=', 1, 7),
            ('STRING', 'x\\\r\ny', 1, 9),
            ('PLUS', '+', 2, 4),
            ('NUMBER', '1', 2, 6),
            ('IDENT', 'z', 3, 1),
            ('EOF', '', 3, 2),
        ])

    def test_escaped_lone_cr_is_content(self):
        self.assertEqual(strings('"x\\\ry" + 1'), [('x\\\ry', 1, 1)])

    def test_parser_keeps_a_continued_literal_verbatim(self):
        self.assertEqual(parse_literal('"x\\\r\ny"'),
                         {'type': 'String', 'value': 'x\\\r\ny'})


class UnterminatedQuotedTests(unittest.TestCase):
    def assert_l002(self, src, line, col, span):
        err = l002(src)
        diag = err.diagnostic
        self.assertEqual(diag['code'], 'L002')
        self.assertEqual(diag['severity'], 'error')
        self.assertEqual((err.line, err.col), (line, col))
        self.assertEqual(diag['span'], {'start': span[0], 'end': span[1]})
        self.assertTrue(diag['message'].startswith('Unterminated string literal'))
        return diag

    def test_bare_lf_terminates_a_double_quoted_literal(self):
        self.assert_l002('"abc\nq"', 1, 1, (0, 4))

    def test_bare_lf_terminates_a_single_quoted_literal(self):
        self.assert_l002("'abc\nq'", 1, 1, (0, 4))

    def test_eof_before_the_closing_quote(self):
        self.assert_l002('x("abc', 1, 3, (2, 6))
        self.assert_l002("let s = 'abc", 1, 9, (8, 12))

    def test_eof_after_an_escaped_quote(self):
        self.assert_l002('x("a\\"b', 1, 3, (2, 7))

    def test_bare_cr_terminates_a_double_quoted_literal(self):
        self.assert_l002('"a\rb" 1', 1, 1, (0, 2))

    def test_bare_crlf_terminates_with_the_cr_in_the_span(self):
        # The bare CR is the line break, so the span stops before the LF.
        self.assert_l002('"a\r\nb"', 1, 1, (0, 2))

    def test_bare_cr_terminates_a_single_quoted_literal(self):
        self.assert_l002('let s = "x\ry"\nz', 1, 9, (8, 10))

    def test_second_unterminated_literal_reports_its_own_opening_quote(self):
        self.assert_l002('"a" "b', 1, 5, (4, 6))

    def test_unterminated_literal_after_a_triple_quoted_literal(self):
        # The triple quote ends on line 2 at 2:5, so `x("` leaves `c` at 2:7.
        self.assert_l002('"""a\nb"""x("c', 2, 7, (11, 13))

    def test_no_string_token_is_emitted_for_an_unterminated_literal(self):
        with self.assertRaises(DslSyntaxError):
            for token in lex('x("abc'):
                self.assertNotEqual(token.type, 'STRING')


if __name__ == '__main__':
    unittest.main()
