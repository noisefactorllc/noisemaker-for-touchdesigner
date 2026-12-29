#!/usr/bin/env python3
"""Arrow-function body delimiting in the 2.x DSL: nesting, strings, comments.

Offline parity checks for rule 12 of `reference/01-dsl-frontend.md` §1.4
(canonical `shaders/src/lang/lexer.js`, `scanArrowSource` 27-131 / 346-376),
ported at `td/noisemaker/compiler/lang/lexer.py` under `# 12. arrow function`.

Contract pinned here:

  * `()` [ws] `=>` [ws] then the body is scanned with a delimiter stack over
    `(` and `[`. A `)`/`]` with an empty stack closes the enclosing group and
    ends the body, so `(() => 1 + (2 * 3))` is one FUNC and the group's own `)`
    is the next token.
  * At stack depth 0 `,` `;` `\\n` and `}` also end the body; inside a nested
    group they are body text (a `\\n` inside `f(a,\\n b)` does not cut).
  * Quoted strings and `/* */` block comments inside the body are body text:
    a `,` / `)` inside them neither cuts the body nor feeds the stack.
  * An empty body is L001, a mismatched or unclosed delimiter is L001, and an
    unterminated string is L002 while an unterminated block comment is L003.

Python stdlib unittest only: no TouchDesigner, no node, no browser.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402


def toks(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def funcs(src):
    return [(t.lexeme, t.line, t.col) for t in lex(src) if t.type == 'FUNC']


class NestedDelimiterTests(unittest.TestCase):

    def test_nested_parens_stay_one_body(self):
        src = '(() => 1 + (2 * 3))'
        self.assertEqual(funcs(src), [('1 + (2 * 3)', 1, 2)])
        # The FUNC stops at the group's `)`, which is lexed on its own.
        self.assertEqual(toks(src)[1:], [('FUNC', '1 + (2 * 3)', 1, 2),
                                         ('RPAREN', ')', 1, 19),
                                         ('EOF', '', 1, 20)])

    def test_call_expression_with_parens(self):
        src = '(() => (time * 2 + Math.sin(time)))'
        self.assertEqual(funcs(src), [('(time * 2 + Math.sin(time))', 1, 2)])

    def test_bracketed_indexing_is_one_body(self):
        # `[`/`]` are balanced body delimiters, so the `,` is body text.
        src = '(() => [1, 2][0])'
        self.assertEqual(funcs(src), [('[1, 2][0]', 1, 2)])
        self.assertEqual(toks(src)[-2:], [('RPAREN', ')', 1, 17),
                                         ('EOF', '', 1, 18)])

    def test_top_level_comma_cuts(self):
        self.assertEqual(funcs('(() => 1, 2)'), [('1', 1, 2)])
        self.assertEqual(toks('(() => 1, 2)')[2], ('COMMA', ',', 1, 9))

    def test_top_level_bracketed_body_comma_cuts_after_the_group(self):
        self.assertEqual(funcs('(() => [1, 2][0], x)'), [('[1, 2][0]', 1, 2)])
        self.assertEqual(toks('(() => [1, 2][0], x)')[2], ('COMMA', ',', 1, 17))

    def test_top_level_semicolon_cuts(self):
        self.assertEqual(funcs('(() => 1;'), [('1', 1, 2)])
        self.assertEqual(toks('(() => 1;')[2], ('SEMICOLON', ';', 1, 9))

    def test_top_level_newline_cuts(self):
        src = '(() => 1\n'
        self.assertEqual(funcs(src), [('1', 1, 2)])
        self.assertEqual(toks(src)[-1], ('EOF', '', 2, 1))

    def test_newline_inside_a_group_does_not_cut(self):
        self.assertEqual(funcs('(() => f(a,\n b))'), [('f(a,\n b)', 1, 2)])

    def test_top_level_rbrace_cuts(self):
        src = '(() => a}'
        self.assertEqual(funcs(src), [('a', 1, 2)])
        self.assertEqual(toks(src)[2], ('RBRACE', '}', 1, 9))

    def test_body_reached_without_the_enclosing_group(self):
        # A bare `() => e` is a FUNC too; the head needs `()`+`=>` only.
        self.assertEqual(funcs('() => 1'), [('1', 1, 1)])


class StringLexingTests(unittest.TestCase):

    def test_quoted_comma_and_paren_are_body_text(self):
        src = '(() => "a,b)" /* ) */)'
        self.assertEqual(funcs(src), [('"a,b)" /* ) */', 1, 2)])
        self.assertEqual(toks(src)[-2:], [('RPAREN', ')', 1, 22),
                                         ('EOF', '', 1, 23)])

    def test_quoted_semicolon_does_not_cut(self):
        self.assertEqual(funcs('(() => "a;b)")'), [('"a;b)"', 1, 2)])

    def test_escaped_quote_does_not_close_the_string(self):
        src = r"(() => 'it\'s, fine')"
        self.assertEqual(funcs(src), [(r"'it\'s, fine'", 1, 2)])

    def test_single_and_double_quotes_both_shelter(self):
        self.assertEqual(funcs("(() => ('a', 'b'))"), [("('a', 'b')", 1, 2)])
        self.assertEqual(funcs('(() => ("a", "b"))'), [('("a", "b")', 1, 2)])

    def test_unterminated_string_inside_the_body_is_l002(self):
        with self.assertRaises(DslSyntaxError) as ctx:
            lex("(() => 'a, b)")
        self.assertEqual('L002', ctx.exception.diagnostic['code'])
        self.assertIn('Unterminated string literal', str(ctx.exception))


class CommentLexingTests(unittest.TestCase):

    def test_block_comment_comma_is_body_text(self):
        self.assertEqual(funcs('(() => a /* , b */ * 2)'),
                         [('a /* , b */ * 2', 1, 2)])

    def test_block_comment_rparen_is_body_text(self):
        src = '(() => a /* ) */ b)'
        self.assertEqual(funcs(src), [('a /* ) */ b', 1, 2)])
        self.assertEqual([t[0] for t in toks(src)].count('COMMENT'), 0)

    def test_bare_comma_after_a_comment_still_cuts(self):
        self.assertEqual(funcs('(() => a /* , */ , b)'), [('a /* , */', 1, 2)])
        self.assertEqual(toks('(() => a /* , */ , b)')[2], ('COMMA', ',', 1, 18))

    def test_unterminated_block_comment_inside_the_body_is_l003(self):
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('(() => a /* x')
        self.assertEqual('L003', ctx.exception.diagnostic['code'])
        self.assertIn('Unterminated comment', str(ctx.exception))


class MalformedBodyTests(unittest.TestCase):

    def test_empty_body_is_l001(self):
        for src in ['(() => )', '(() => ', '(() =>']:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            self.assertEqual('L001', ctx.exception.diagnostic['code'])
            self.assertIn('Empty arrow function body', str(ctx.exception))
            self.assertEqual((1, 2), (ctx.exception.line, ctx.exception.col))

    def test_mismatched_delimiters_are_l001(self):
        for src, msg in [('(() => (1 + 2]', "Mismatched ']' in arrow function body"),
                         ('(() => [1, 2)', "Mismatched ')' in arrow function body")]:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            self.assertEqual('L001', ctx.exception.diagnostic['code'])
            self.assertEqual((1, 2), (ctx.exception.line, ctx.exception.col))
            self.assertIn(msg, str(ctx.exception))

    def test_unclosed_delimiter_is_l001(self):
        for src, msg in [('(() => (time + 1', "Unclosed '(' in arrow function body"),
                         ('(() => [1, 2', "Unclosed '[' in arrow function body")]:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            self.assertEqual('L001', ctx.exception.diagnostic['code'])
            self.assertEqual((1, 2), (ctx.exception.line, ctx.exception.col))
            self.assertIn(msg, str(ctx.exception))
            # The span covers the whole arrow token, head to EOF.
            self.assertEqual(len(src), ctx.exception.diagnostic['span']['end'])


if __name__ == '__main__':
    unittest.main()
