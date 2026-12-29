"""Escaped quotes, continuations, and unterminated string literals (2.x lexer).

Pins reference/01-dsl-frontend.md §1.4 rules 15/16 (canonical
shaders/src/lang/lexer.js string rules):

  * rule 16: single/double-quoted literals scan to the matching quote, a
    backslash consumes the *next character* (so ``\\"``, ``\\'`` and ``\\\\``
    never close the literal), the lexeme keeps the escapes undecoded, an
    escaped LF continues the literal on the next line, and an unescaped LF or
    EOF raises L002 "Unterminated string literal" at the opening quote with a
    span from the quote through the scanned text (the breaking LF is outside).
  * rule 15: triple-quoted strings take content verbatim across newlines (no
    escapes at all), leave following tokens at ``lastLine.length + 4``, and an
    unterminated one raises L002 "Unterminated triple-quoted string" at the
    opening quote with a span to EOF.

A ``\\`` before CRLF consumes all three characters as one escaped line break, so
the literal continues; a bare (unescaped) ``\\r`` terminates it exactly like a
bare LF.

Non-vacuity: each expectation carries the exact lexeme, line/col, or
line/col/span, so a lexer that decodes escapes (``\\n`` -> LF), lets an escaped
quote close the literal, accepts a bare newline, moves the diagnostic off the
opening quote, or mishandles the triple-quote position fixup fails.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402


def tokens(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def strings(src):
    return [(t.lexeme, t.line, t.col) for t in lex(src) if t.type == 'STRING']


def error(src):
    try:
        lex(src)
    except DslSyntaxError as exc:
        return exc
    raise AssertionError('%r lexed instead of raising' % (src,))


class EscapedQuoteTests(unittest.TestCase):
    def test_escaped_double_quote_does_not_close_the_literal(self):
        # `"a\"b"` is ONE string; the escape stays in the lexeme.
        self.assertEqual(strings('"a\\"b"'), [('a\\"b', 1, 1)])
        self.assertEqual(tokens('"a\\"b"')[-1], ('EOF', '', 1, 7))

    def test_escaped_single_quote_does_not_close_a_single_quoted_literal(self):
        self.assertEqual(strings("'a\\'b'"), [("a\\'b", 1, 1)])
        self.assertEqual(tokens("'a\\'b'")[-1], ('EOF', '', 1, 7))

    def test_escaped_backslash_keeps_both_backslashes(self):
        self.assertEqual(strings('"a\\\\b"'), [('a\\\\b', 1, 1)])
        self.assertEqual(tokens('"a\\\\b"')[-1], ('EOF', '', 1, 7))

    def test_odd_backslash_run_escapes_the_quote(self):
        # a, escaped backslash, escaped quote, b: the literal stays open.
        self.assertEqual(strings('"a\\\\\\"b"'), [('a\\\\\\"b', 1, 1)])
        self.assertEqual(tokens('"a\\\\\\"b"')[-1], ('EOF', '', 1, 9))

    def test_escape_is_not_decoded_to_a_newline(self):
        # `\n` is two characters, does not start a line, and does not end it.
        self.assertEqual(strings('"a\\nb"'), [('a\\nb', 1, 1)])
        self.assertEqual(tokens('"a\\nb"')[-1], ('EOF', '', 1, 7))

    def test_backslash_escaping_the_other_quote_stays_content(self):
        self.assertEqual(strings('"a\\\'b"'), [("a\\'b", 1, 1)])

    def test_quote_of_the_other_kind_is_plain_content(self):
        self.assertEqual(strings("'a\"b'"), [('a"b', 1, 1)])
        self.assertEqual(strings('"a\'b"'), [("a'b", 1, 1)])

    def test_escaped_quote_inside_a_call_and_member_chain(self):
        self.assertEqual(tokens('read("a\\"b").adjust()'), [
            ('IDENT', 'read', 1, 1),
            ('LPAREN', '(', 1, 5),
            ('STRING', 'a\\"b', 1, 6),
            ('RPAREN', ')', 1, 12),
            ('DOT', '.', 1, 13),
            ('IDENT', 'adjust', 1, 14),
            ('LPAREN', '(', 1, 20),
            ('RPAREN', ')', 1, 21),
            ('EOF', '', 1, 22),
        ])

    def test_escaped_single_quote_inside_a_call(self):
        self.assertEqual(tokens("read('a\\'b')"), [
            ('IDENT', 'read', 1, 1),
            ('LPAREN', '(', 1, 5),
            ('STRING', "a\\'b", 1, 6),
            ('RPAREN', ')', 1, 12),
            ('EOF', '', 1, 13),
        ])


class ContinuationTests(unittest.TestCase):
    def test_escaped_lf_continues_the_literal_on_the_next_line(self):
        # The LF is escaped, so the literal stays open but the logical line
        # advances: `+` and `1` are on line 2 and `z` opens line 3.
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

    def test_escaped_crlf_continues_the_literal(self):
        # `\` + CRLF is one escaped line break, so the following positions match
        # the LF spelling line for line.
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

    def test_escaped_lone_cr_is_content_not_a_line_break(self):
        self.assertEqual(tokens('"x\\\ry" + 1\nz'), [
            ('STRING', 'x\\\ry', 1, 1),
            ('PLUS', '+', 1, 8),
            ('NUMBER', '1', 1, 10),
            ('IDENT', 'z', 2, 1),
            ('EOF', '', 2, 2),
        ])

    def test_bare_cr_terminates_the_literal(self):
        err = error('let s = "x\ry"\nz')
        self.assertIn('Unterminated string literal', err.message)
        self.assertEqual((err.line, err.col), (1, 9))
        self.assertEqual(err.diagnostic['code'], 'L002')
        self.assertEqual(err.diagnostic['span'], {'start': 8, 'end': 10})


class TripleQuotedTests(unittest.TestCase):
    def test_multiline_content_and_following_positions(self):
        self.assertEqual(tokens('"""a\nb""" + 1\nz'), [
            ('STRING', 'a\nb', 1, 1),
            ('PLUS', '+', 2, 6),
            ('NUMBER', '1', 2, 8),
            ('IDENT', 'z', 3, 1),
            ('EOF', '', 3, 2),
        ])

    def test_single_line_fixup_leaves_the_next_token_one_column_after(self):
        self.assertEqual(tokens('"""a\n"""t'),
                         [('STRING', 'a\n', 1, 1), ('IDENT', 't', 2, 4),
                          ('EOF', '', 2, 5)])

    def test_empty_triple_quoted_literal(self):
        self.assertEqual(tokens('""""""'),
                         [('STRING', '', 1, 1), ('EOF', '', 1, 7)])

    def test_triple_quoted_does_not_process_escapes(self):
        # Trailing backslash is literal content; the first `"""` closes.
        self.assertEqual(tokens('"""a\\"""'),
                         [('STRING', 'a\\', 1, 1), ('EOF', '', 1, 9)])

    def test_unterminated_triple_quoted_at_eof(self):
        err = error('"""abc')
        self.assertIn('Unterminated triple-quoted string', err.message)
        self.assertEqual((err.line, err.col), (1, 1))
        self.assertEqual(err.diagnostic['code'], 'L002')
        self.assertEqual(err.diagnostic['stage'], 'lexer')
        self.assertEqual(err.diagnostic['span'], {'start': 0, 'end': 6})

    def test_lone_triple_quote_at_eof(self):
        err = error('"""')
        self.assertEqual((err.line, err.col), (1, 1))
        self.assertEqual(err.diagnostic['span'], {'start': 0, 'end': 3})

    def test_two_quotes_are_not_a_closing_triple(self):
        err = error('"""a""')
        self.assertIn('Unterminated triple-quoted string', err.message)
        self.assertEqual(err.diagnostic['span'], {'start': 0, 'end': 6})


class UnterminatedStringTests(unittest.TestCase):
    def assertL002(self, src, line, col, span):
        err = error(src)
        self.assertIn('Unterminated string literal', err.message)
        self.assertTrue(err.message.endswith('at line %d col %d' % (line, col)),
                        err.message)
        self.assertEqual((err.line, err.col), (line, col))
        self.assertEqual(err.diagnostic['code'], 'L002')
        self.assertEqual(err.diagnostic['stage'], 'lexer')
        self.assertEqual(err.diagnostic['severity'], 'error')
        self.assertEqual(err.diagnostic['location'], {'line': line, 'column': col})
        self.assertEqual(err.diagnostic['span'], {'start': span[0], 'end': span[1]})
        self.assertIsInstance(str(err), str)
        return err

    def test_double_quoted_eof(self):
        self.assertL002('"abc', 1, 1, (0, 4))

    def test_single_quoted_eof(self):
        self.assertL002("'abc", 1, 1, (0, 4))

    def test_unescaped_lf_ends_the_literal(self):
        self.assertL002('"abc\nq"', 1, 1, (0, 4))

    def test_eof_after_an_open_literal_in_a_call(self):
        # Span 28..32 covers `"abc` from its opening quote to end of input.
        self.assertL002('search synth\nsubchain(name: "abc', 2, 16, (28, 32))

    def test_unescaped_lf_inside_a_call(self):
        # Span 18..22 covers `"abc`; the LF that broke it is not in the span.
        self.assertL002('search synth\nread("abc\nlet q = 1\n', 2, 6, (18, 22))

    def test_tab_does_not_shift_the_reported_column(self):
        self.assertL002('\tlet s = "abc\n', 1, 10, (9, 13))

    def test_crlf_source_reports_the_line_after_the_lf(self):
        # The CR is skipped as whitespace; L002 lands on line 2, col 9. The bare
        # CR ends the span, so its offset is excluded just like the LF case.
        self.assertL002('search synth\r\nlet s = "abc\r\n', 2, 9, (22, 26))

    def test_unterminated_literal_after_a_multiline_block_comment(self):
        self.assertL002('/*\n*/"abc\n', 2, 3, (5, 9))

    def test_trailing_backslash_at_eof(self):
        # The escape consumes the last character; still one L002, not a crash.
        self.assertL002('"a\\', 1, 1, (0, 3))

    def test_escaped_quotes_do_not_delay_the_open_quote_position(self):
        # `read("a\"b` : escapes scanned, then EOF -> reported at the `"` (1:6).
        self.assertL002('read("a\\"b', 1, 6, (5, 10))

    def test_second_literal_is_blamed_not_the_first(self):
        self.assertL002('"a" "b', 1, 5, (4, 6))

    def test_unterminated_literal_stops_lexing(self):
        # The first literal closes at 1:5; the failure is blamed on the second
        # opener at 1:7, so lexing stops instead of skipping past it.
        err = error('"abc" "def')
        self.assertEqual((err.line, err.col), (1, 7))
        self.assertEqual(err.diagnostic['span'], {'start': 6, 'end': 10})


if __name__ == '__main__':
    unittest.main()
