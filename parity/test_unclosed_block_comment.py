"""Unterminated `/*` block comment diagnostics (2.x DSL lexer).

Pins the lexer to one deterministic failure for an unterminated block comment:
DslSyntaxError with code L003, stage `lexer`, severity `error`, message
`Unterminated comment at line L col C` for the `/*` opener, and span
[start of `/*`, end of source] in UTF-16 code units. It must not hang, must not
silently truncate the comment (no COMMENT token, no partial token list), must
not raise IndexError, and a comment that is closed keeps its lexeme and lets the
code after it compile unchanged.

Non-vacuity: every expectation carries a value that changes if the lexer
emitted a comment instead of failing (token count, span end), if it reported
the wrong opener position (line/col), or if the closed-comment path shifted the
following tokens.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402


def tokens(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


class UnterminatedCommentTests(unittest.TestCase):
    def assert_l003(self, src, line, col):
        with self.assertRaises(DslSyntaxError) as caught:
            lex(src)
        err = caught.exception
        diag = err.diagnostic
        self.assertEqual(diag['code'], 'L003')
        self.assertEqual(diag['stage'], 'lexer')
        self.assertEqual(diag['severity'], 'error')
        self.assertEqual(diag['message'],
                         f"Unterminated comment at line {line} col {col}")
        self.assertEqual(str(err), diag['message'])
        self.assertEqual((err.line, err.col), (line, col))
        self.assertEqual(diag['location'], {'line': line, 'column': col})
        # Spans are UTF-16 code units, so `end` is the source length in units,
        # not in Python characters (an astral char costs two).
        start = len(src[:src.index('/*')].encode('utf-16-le')) // 2
        end = len(src.encode('utf-16-le')) // 2
        self.assertEqual(diag['span'], {'start': start, 'end': end})
        return err

    def test_unclosed_after_code_reports_the_opener(self):
        # `/*` opens at line 2 col 9; source ends without `*/`.
        src = 'search dsl\nnoise() /* unclosed'
        self.assert_l003(src, 2, 9)

    def test_unclosed_at_start_of_source(self):
        self.assert_l003('/* unclosed', 1, 1)

    def test_unclosed_spanning_two_lines_reports_the_opening_line(self):
        src = '/* multi\nline'
        self.assert_l003(src, 1, 1)
        # The opener, not the EOF, is the diagnosed position.
        self.assertNotEqual(src.index('/*'), len(src))

    def test_eof_immediately_after_opener(self):
        self.assert_l003('/*', 1, 1)

    def test_opener_and_body_but_no_closing_slash(self):
        self.assert_l003('/*a*', 1, 1)

    def test_unclosed_comment_after_a_valid_statement_is_not_truncated(self):
        # The statement before the comment is well formed, yet the file must
        # still fail: a COMMENT token or an EOF-only list would be truncation.
        src = 'search synth\nnoise().write(o0) /*'
        self.assert_l003(src, 2, 19)

    def test_compile_graph_propagates_the_lexer_error(self):
        with self.assertRaises(DslSyntaxError) as caught:
            compile_graph('search synth\nnoise() /* x',
                          EffectRegistry.load_from_directory())
        self.assertEqual(caught.exception.diagnostic['code'], 'L003')
        self.assertEqual((caught.exception.line, caught.exception.col), (2, 9))

    def test_error_is_deterministic_across_calls(self):
        src = 'search dsl\nnoise() /* unclosed'
        first = self.assert_l003(src, 2, 9).diagnostic
        second = self.assert_l003(src, 2, 9).diagnostic
        self.assertEqual(first, second)

    def test_no_index_error_for_astral_characters_in_the_comment(self):
        self.assert_l003('/*\U0001F600', 1, 1)
        self.assert_l003('\ufeff/* x', 1, 1)


class ClosedCommentTests(unittest.TestCase):
    def test_closed_comment_keeps_its_lexeme(self):
        self.assertEqual(tokens('/**/'), [
            ('COMMENT', '/**/', 1, 1),
            ('EOF', '', 1, 5),
        ])
        self.assertEqual(tokens('/*a*b*/x')[0],
                         ('COMMENT', '/*a*b*/', 1, 1))

    def test_code_after_a_closed_comment_is_lexed_at_its_own_position(self):
        self.assertEqual(tokens('/* ok */ noise()'), [
            ('COMMENT', '/* ok */', 1, 1),
            ('IDENT', 'noise', 1, 10),
            ('LPAREN', '(', 1, 15),
            ('RPAREN', ')', 1, 16),
            ('EOF', '', 1, 17),
        ])
        self.assertEqual(tokens('/* ok */\nnoise()'), [
            ('COMMENT', '/* ok */', 1, 1),
            ('IDENT', 'noise', 2, 1),
            ('LPAREN', '(', 2, 6),
            ('RPAREN', ')', 2, 7),
            ('EOF', '', 2, 8),
        ])

    def test_closed_comment_does_not_change_the_compiled_passes(self):
        registry = EffectRegistry.load_from_directory()
        plain = 'search synth\nnoise().write(o0)\n'
        with_comment = '/* ok */\n' + plain
        inline = 'search synth\n/* ok */ noise().write(o0)\n'
        expected = [p.get('effectKey')
                    for p in compile_graph(plain, registry)['passes']]
        self.assertEqual(expected, ['synth.noise', None])
        for src in (with_comment, inline):
            self.assertEqual(
                [p.get('effectKey') for p in compile_graph(src, registry)['passes']],
                expected)


if __name__ == '__main__':
    unittest.main()
