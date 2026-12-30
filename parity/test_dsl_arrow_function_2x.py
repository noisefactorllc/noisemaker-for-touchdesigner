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
  * A quoted run inside the body follows rule 16: a bare `\\r` or `\\n` is L002
    at the opening quote, while an escaped `\\n` (or `\\` `\\r` `\\n`) keeps the
    literal open across the break.
  * Only `(` and `[` feed the body stack, and only `,` `;` `\\n` `}` end it at
    depth 0: a depth-0 `{` is body text, a depth-0 `\\r` is body text too.
  * `//` is body text and does not shelter; `/* */` does.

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

    def test_leading_space_inside_the_empty_head_is_not_an_arrow(self):
        # The head is exactly `(` `)`; ` ` or `\r` between them is not ws.
        for src in ['( ) => 1', '(\r) => 1']:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            self.assertEqual('L001', ctx.exception.diagnostic['code'])
            self.assertEqual((1, 6), (ctx.exception.line, ctx.exception.col))
            self.assertEqual({'start': 5, 'end': 6},
                             ctx.exception.diagnostic['span'])
            self.assertIn("Unexpected character '>'", str(ctx.exception))

    def test_only_spaces_and_tabs_may_separate_the_arrow_head(self):
        self.assertEqual(toks('(()\t=>\t1)')[1:], [('FUNC', '1', 1, 2),
                                                  ('RPAREN', ')', 1, 9),
                                                  ('EOF', '', 1, 10)])
        # A newline in the head is not skipped: the `>` is the catch-all L001.
        for src, span in [('(()\n=> 1)', {'start': 5, 'end': 6}),
                          ('(()\r\n=> 1)', {'start': 6, 'end': 7})]:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            self.assertEqual('L001', ctx.exception.diagnostic['code'])
            self.assertEqual((2, 2), (ctx.exception.line, ctx.exception.col))
            self.assertEqual(span, ctx.exception.diagnostic['span'])
            self.assertIn("Unexpected character '>'", str(ctx.exception))

    def test_depth_zero_rbracket_ends_the_body_without_error(self):
        # A `]` with an empty stack closes the enclosing group like `)` does;
        # it is not a mismatch, so no L001 and the bracket is the next token.
        self.assertEqual(toks('(() => 1]')[-3:], [('FUNC', '1', 1, 2),
                                                  ('RBRACKET', ']', 1, 9),
                                                  ('EOF', '', 1, 10)])

    def test_depth_zero_lbrace_is_body_text_and_its_rbrace_cuts(self):
        # `{` never feeds the stack, so it neither nests nor shelters.
        self.assertEqual(funcs('(() => {a: 1}}'), [('{a: 1', 1, 2)])
        self.assertEqual(toks('(() => {a: 1}}')[-3:],
                         [('RBRACE', '}', 1, 13),
                          ('RBRACE', '}', 1, 14),
                          ('EOF', '', 1, 15)])

    def test_depth_zero_cr_is_body_text_but_lf_cuts(self):
        # `\r` is not one of the four depth-0 terminators, so it stays in the
        # body; the following `\n` cuts and the run resumes on the next line.
        self.assertEqual(funcs('(() => a\rb)'), [('a\rb', 1, 2)])
        self.assertEqual(toks('(() => a\r\n, b)')[1:],
                         [('FUNC', 'a', 1, 2), ('COMMA', ',', 2, 1),
                          ('IDENT', 'b', 2, 3), ('RPAREN', ')', 2, 4),
                          ('EOF', '', 2, 5)])

    def test_finished_body_hands_the_next_group_back_to_the_lexer(self):
        # A `(` after the closing `)` is a fresh LPAREN, never absorbed.
        self.assertEqual(toks('(() => f)(1)')[1:],
                         [('FUNC', 'f', 1, 2), ('RPAREN', ')', 1, 9),
                          ('LPAREN', '(', 1, 10), ('NUMBER', '1', 1, 11),
                          ('RPAREN', ')', 1, 12), ('EOF', '', 1, 13)])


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

    def test_bare_line_break_inside_a_body_string_is_l002_at_the_quote(self):
        # Same break set as rule 16 outside a body: CR, CRLF and LF all end the
        # literal, reported at the opening quote with the span stopping there.
        for src, col, start, end in [("(() => 'a\rb')", 8, 7, 9),
                                     ("(() => 'a\r\nb')", 8, 7, 9),
                                     ("(() => 'a\nb')", 8, 7, 9),
                                     ("(() => f('a\r\nb'))", 10, 9, 11)]:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            span = ctx.exception.diagnostic['span']
            self.assertEqual('L002', ctx.exception.diagnostic['code'])
            self.assertEqual((start, end), (span['start'], span['end']))
            self.assertEqual(src[end], src[end])
            self.assertIn(src[end], '\r\n')
            self.assertEqual((1, col), (ctx.exception.line, ctx.exception.col))
            self.assertIn('Unterminated string literal', str(ctx.exception))

    def test_escaped_line_break_inside_a_body_string_stays_open(self):
        # `\` + LF and `\` + CRLF keep the literal open, so the `,` inside it is
        # body text and the whole literal is the FUNC.
        self.assertEqual(funcs("(() => 'a\\\nb')"), [("'a\\\nb'", 1, 2)])
        self.assertEqual(funcs("(() => 'a\\\r\nb')"), [("'a\\\r\nb'", 1, 2)])
        self.assertEqual(funcs("(() => f('a\\\r\nb', 1))"),
                         [("f('a\\\r\nb', 1)", 1, 2)])

    def test_trailing_backslash_at_eof_inside_a_body_string_is_l002(self):
        # The escape run cannot walk past the end: the span stays in range.
        for src in ["(() => 'a\\", '(() => "a\\']:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            self.assertEqual('L002', ctx.exception.diagnostic['code'])
            self.assertEqual(len(src), ctx.exception.diagnostic['span']['end'])
            self.assertEqual((1, 8), (ctx.exception.line, ctx.exception.col))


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

    def test_line_comment_does_not_shelter_beyond_its_newline(self):
        # `//` is body text, not a shelter: the `\n` it ends at still cuts, and
        # the `, y` after the cut is lexed normally on the next line.
        src = '(() => a // x, y\n)'
        self.assertEqual(funcs(src), [('a // x', 1, 2)])
        self.assertEqual(toks(src)[1:],
                         [('FUNC', 'a // x', 1, 2), ('COMMA', ',', 1, 14),
                          ('IDENT', 'y', 1, 16), ('RPAREN', ')', 2, 1),
                          ('EOF', '', 2, 2)])
        # A depth-0 `)` ends a `//` body earlier than the newline does.
        self.assertEqual(funcs('(() => a // , b)'), [('a //', 1, 2)])

    def test_comment_only_body_at_eof_is_not_an_empty_body(self):
        # A block comment is non-blank body text, so a comment-only body is a
        # FUNC and a depth-0 `,` after it still cuts.
        self.assertEqual(funcs('(() => /**/)'), [('/**/', 1, 2)])
        self.assertEqual(funcs('(() => /*c*/, 1)'), [('/*c*/', 1, 2)])
        self.assertEqual(toks('(() => /*c*/, 1)')[2], ('COMMA', ',', 1, 13))


class MalformedBodyTests(unittest.TestCase):

    def test_unclosed_delimiter_names_the_innermost_open_group(self):
        # The innermost still-open delimiter is the one reported, and an
        # unclosed body spans head to EOF; a mismatch stops at the offender.
        for src, msg, end in [('(() => ([1, 2', "Unclosed '[' in arrow function body", 13),
                               ('(() => ([)]', "Mismatched ')' in arrow function body", 10),
                               ('(() => f([1))', "Mismatched ')' in arrow function body", 12)]:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            self.assertEqual('L001', ctx.exception.diagnostic['code'])
            self.assertEqual({'start': 1, 'end': end},
                             ctx.exception.diagnostic['span'])
            self.assertEqual((1, 2), (ctx.exception.line, ctx.exception.col))
            self.assertIn(msg, str(ctx.exception))

    def test_unterminated_comment_at_eof_follows_the_enclosing_group(self):
        # At depth 0 the run to EOF is the comment rule's L003; inside an open
        # group the body's own unclosed-delimiter check wins.
        for src, code, msg in [('(() => 1 /* x', 'L003', 'Unterminated comment'),
                               ('(() => (1 /* x', 'L001', "Unclosed '('")]:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            self.assertEqual(code, ctx.exception.diagnostic['code'])
            self.assertIn(msg, str(ctx.exception))
            self.assertEqual(len(src), ctx.exception.diagnostic['span']['end'])

    def test_blank_body_with_an_unterminated_comment_is_empty_not_l003(self):
        # Depth 0: the body never yields non-blank text, so the empty-body check
        # wins over the comment rule; inside an open group the comment wins.
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('(() => /* x')
        self.assertEqual('L001', ctx.exception.diagnostic['code'])
        self.assertEqual({'start': 1, 'end': 7},
                         ctx.exception.diagnostic['span'])
        self.assertIn('Empty arrow function body', str(ctx.exception))
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('(() => (1) /* x')
        self.assertEqual('L003', ctx.exception.diagnostic['code'])
        self.assertEqual((1, 12), (ctx.exception.line, ctx.exception.col))

    def test_depth_zero_rbrace_inside_a_group_is_body_text(self):
        # `}` only cuts at depth 0; inside `(`…`)` it is ordinary body text.
        self.assertEqual(funcs('(() => f(a}b))'), [('f(a}b)', 1, 2)])

    def test_nested_arrow_head_stays_body_text(self):
        # A `()=>` inside a nested group is not re-lexed: the inner `,` is
        # sheltered and the depth-0 `,` after the group is what cuts.
        self.assertEqual(funcs('(() => (() => 1), 2)'),
                         [('(() => 1)', 1, 2)])
        self.assertEqual(toks('(() => (() => 1), 2)')[2], ('COMMA', ',', 1, 17))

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
