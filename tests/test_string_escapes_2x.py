"""Escaped quotes and unterminated string literals in the 2.x DSL lexer.

Pins reference/01-dsl-frontend.md §1.4 rule 16: a backslash escapes the next
character (so `\\"` / `\\\\` / `\\'` never close the literal), the lexeme keeps
the escapes undecoded, and a literal that hits an unescaped newline or EOF
raises L002 "Unterminated string literal" at the opening quote with a span
covering the scanned text.

Non-vacuity: every expectation carries a value that changes if escapes are
decoded, if escapes stop consuming the closing quote, or if the diagnostic
moves off the opening quote.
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


def strings(src):
    return [(t.lexeme, t.line, t.col) for t in lex(src) if t.type == 'STRING']


def tokens(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def error(src):
    with unittest.TestCase().assertRaises(DslSyntaxError) as caught:
        lex(src)
    err = caught.exception
    assert err.diagnostic is not None
    return err


class EscapedQuoteTests(unittest.TestCase):
    def test_escaped_double_quote_does_not_close_the_literal(self):
        # `"a\"b"` is ONE string whose raw lexeme keeps the backslash.
        self.assertEqual(strings('"a\\"b"'), [('a\\"b', 1, 1)])
        self.assertEqual(tokens('"a\\"b"')[-1], ('EOF', '', 1, 7))

    def test_escaped_single_quote_does_not_close_a_single_quoted_literal(self):
        self.assertEqual(strings("'a\\'b'"), [("a\\'b", 1, 1)])

    def test_escaped_backslash_pair_keeps_both_backslashes(self):
        # `"a\\\\b"` -> a, then the escaped backslash, then b.
        self.assertEqual(strings('"a\\\\b"'), [('a\\\\b', 1, 1)])

    def test_escaped_quote_after_escaped_backslash(self):
        # Odd/even backslash runs decide whether the quote closes.
        self.assertEqual(strings('"a\\\\\\"b"'), [('a\\\\\\"b', 1, 1)])

    def test_trailing_escaped_backslash_closes_normally(self):
        # `"tail\\\\"` ends with a real closing quote, not a dangling escape.
        self.assertEqual(strings('"tail\\\\"'), [('tail\\\\', 1, 1)])
        self.assertEqual(tokens('"tail\\\\"')[-1], ('EOF', '', 1, 9))

    def test_delimiters_are_not_interchangeable(self):
        # A `"` inside a single-quoted literal is plain content.
        self.assertEqual(tokens("'a\"b'"), [
            ('STRING', 'a"b', 1, 1),
            ('EOF', '', 1, 6),
        ])

    def test_empty_and_whitespace_literals_stay_distinct(self):
        self.assertEqual(strings('"" ""'), [('', 1, 1), ('', 1, 4)])
        # `" "" "` is two literals with a space between, not one nested one.
        self.assertEqual(strings('" "" "'), [(' ', 1, 1), (' ', 1, 4)])
        self.assertEqual(strings('"a""b"'), [('a', 1, 1), ('b', 1, 4)])

    def test_escaped_quotes_inside_a_call_and_a_member_chain(self):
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

    def test_backslash_lf_continuation_keeps_following_positions(self):
        # Supported continuation: the newline is escaped so the literal stays
        # open, but the logical line advances once: `+ 1` sits on line 2 and
        # `z` opens line 3.
        self.assertEqual(tokens('let s = "x\\\ny" + 1\nz')[:4], [
            ('LET', 'let', 1, 1),
            ('IDENT', 's', 1, 5),
            ('EQUAL', '=', 1, 7),
            ('STRING', 'x\\\ny', 1, 9),
        ])
        self.assertEqual(tokens('let s = "x\\\ny" + 1\nz')[4:], [
            ('PLUS', '+', 2, 4),
            ('NUMBER', '1', 2, 6),
            ('IDENT', 'z', 3, 1),
            ('EOF', '', 3, 2),
        ])


class ParserStringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def var_value(self, literal):
        program = parse(lex('search synth\nlet a = ' + literal + '\n'), self.registry)
        return program['vars'][0]['expr']

    def test_parser_keeps_escaped_quotes_raw(self):
        node = self.var_value('"a\\"b"')
        self.assertEqual(node['type'], 'String')
        self.assertEqual(node['value'], 'a\\"b')

    def test_parser_keeps_escaped_backslash_raw(self):
        self.assertEqual(self.var_value('"a\\\\b"')['value'], 'a\\\\b')

    def test_subchain_name_accepts_escaped_quotes(self):
        program = parse(lex(
            'search synth\n'
            'noise(scaleX: 2).subchain(name: "a\\"b", id: "c\\\\d") { .blur() }.write(o0)\n'
        ), self.registry)
        sub = [node for node in program['plans'][0]['chain']
               if node['type'] == 'Subchain'][0]
        self.assertEqual(sub['name'], 'a\\"b')
        self.assertEqual(sub['id'], 'c\\\\d')
        self.assertEqual([call['name'] for call in sub['body']], ['blur'])


class UnterminatedStringTests(unittest.TestCase):
    def assertL002(self, src, line, col, span):
        err = error(src)
        self.assertIn('Unterminated string literal', err.message)
        self.assertTrue(err.message.endswith('at line %d col %d' % (line, col)), err.message)
        self.assertEqual((err.line, err.col), (line, col))
        self.assertEqual(err.diagnostic['code'], 'L002')
        self.assertEqual(err.diagnostic['stage'], 'lexer')
        self.assertEqual(err.diagnostic['severity'], 'error')
        self.assertEqual(err.diagnostic['location'], {'line': line, 'column': col})
        self.assertEqual(err.diagnostic['span'], {'start': span[0], 'end': span[1]})
        return err

    def test_eof_after_an_open_literal(self):
        # Span 28..32 covers `"abc` from its opening quote to end of input.
        self.assertL002('search synth\nsubchain(name: "abc', 2, 16, (28, 32))

    def test_unescaped_newline_ends_the_literal(self):
        # Span 18..22 covers `"abc` plus the newline that broke it.
        self.assertL002('search synth\nread("abc\nlet q = 1\n', 2, 6, (18, 22))

    def test_unescaped_newline_before_a_closing_quote(self):
        self.assertL002('"abc\nq"', 1, 1, (0, 4))

    def test_bare_trailing_backslash_at_eof(self):
        # The escape consumes the last character; still one L002, not a crash.
        self.assertL002('"a\\', 1, 1, (0, 3))

    def test_single_quoted_literal_at_eof(self):
        self.assertL002("'abc", 1, 1, (0, 4))

    def test_escaped_quotes_do_not_delay_the_open_quote_position(self):
        # `read("a\"b` : escapes scanned, then EOF -> reported at the `"` (2:6).
        self.assertL002('search synth\nread("a\\"b', 2, 6, (18, 23))

    def test_tab_and_crlf_do_not_shift_the_reported_column(self):
        self.assertL002('search synth\n\tlet s = "abc\n', 2, 10, (22, 26))
        self.assertL002('search synth\r\nlet s = "abc\r\n', 2, 9, (22, 26))

    def test_unterminated_literal_after_a_multiline_block_comment(self):
        self.assertL002('/*\n*/"abc\n', 2, 3, (5, 9))

    def test_diagnostic_is_a_string_not_a_crash(self):
        err = error('read("abc')
        self.assertIsInstance(err.message, str)
        self.assertIsInstance(str(err), str)


class RobustnessTests(unittest.TestCase):
    def test_escaped_quote_sweep_never_raises_anything_else(self):
        bodies = ['"', "'", '\\', 'a', '\n', ' ', '"\\"', '\\"', '"a\\"', "\\'",
                  '"\\\\"', '"""', '"a\\\\\\"b"', '"\\n"']
        for left in bodies:
            for right in bodies:
                src = left + right
                try:
                    lex(src)
                except DslSyntaxError as exc:
                    self.assertIn(exc.diagnostic['code'], ('L001', 'L002', 'L003'))
                except Exception as exc:  # pragma: no cover - failure path
                    self.fail('%r raised %s: %s' % (src, type(exc).__name__, exc))

    def test_open_literal_terminates_lexing_immediately(self):
        # Nothing after the opening quote is tokenized.
        with self.assertRaises(DslSyntaxError):
            lex('"abc" "def')


if __name__ == '__main__':
    unittest.main()
