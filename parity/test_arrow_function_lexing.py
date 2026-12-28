#!/usr/bin/env python3
"""Arrow-function body delimiting, string and comment lexing in the 2.x DSL.

Pins rule 12 of reference/01-dsl-frontend.md §1.4 (`scanArrowSource`,
lexer.js lines 27-131 / 346-376), ported at
`td/noisemaker/compiler/lang/lexer.py:308-335`:

  `()` [ws] `=>` [ws] then the body is scanned with paren depth ONLY. `(` ++,
  `)` -- and at depth 0 a `)` terminates. At depth 0 `,` `;` `\\n` and `}`
  also terminate. The body is trimmed, emitted as one FUNC, `col += j-i`.

The body scan opens no string and no comment, so quote and comment delimiters
carry no depth or shielding of their own: at depth 0 they cut exactly like any
other character. Only a `(` observed by the scan shelters what follows.

Locked down here (each expectation read off the port; the reference scan is
character-for-character the same, so there is no divergence to report):

  1. Nested parens stay one body. `,` inside `[`/`{` is NOT sheltered -- only
     `(`/`)` feed the counter, so `() => [1, 2][0]` ends at the `,`.
  2. `}` at depth 0 ends the body; a `}` inside parens is body text.
  3. Because the scan is quote-blind, a quoted `,`/`)`/`}` at depth 0 still
     cuts the body; the quote left dangling by the cut then meets the string
     rule and yields L002 at that quote. Escape handling is therefore only
     observable at token level, in a string reached after the body is cut:
     `(() => 1, 'a\\'b, c')` closes on the last quote, `(() => 1, 'a'b, c')`
     closes early and throws L002. Wrapping the quote in a call -- the old
     `f('a, b')` shape -- hides this behind paren depth.
  4. `/* */` and `//` are body text, never COMMENT tokens, and carry no depth
     of their own: `)`, `,`, `}` inside them behave as outside. A `//` body
     only ends at the `\\n` (or an earlier depth-0 `)`), never swallowing the
     next line.
  5. An unclosed `(` body runs to EOF without raising; `;` splits statements.
  6. Backticks are ordinary body characters, kept verbatim in the FUNC; after
     a cut the leftover backtick is L001.

These are exact token streams, so dropping `}` or `\\n` from the terminator set
(or adding `[`/`{` awareness) fails the suite.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402


def toks(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def funcs(src):
    return [(t.lexeme, t.line, t.col) for t in lex(src) if t.type == 'FUNC']


def after(src):
    """Tokens following the first FUNC."""
    ts = toks(src)
    return ts[[t[0] for t in ts].index('FUNC') + 1:]


class BalancedDelimiterTests(unittest.TestCase):

    def test_nested_parens_are_one_body(self):
        src = '(() => (time * 2 + Math.sin(time)))'
        self.assertEqual(funcs(src), [('(time * 2 + Math.sin(time))', 1, 2)])
        self.assertEqual(after(src), [('RPAREN', ')', 1, 35),
                                      ('EOF', '', 1, 36)])

    def test_comma_in_own_call_args_is_not_a_terminator(self):
        self.assertEqual(funcs('(() => f(g(1,2),3))'),
                         [('f(g(1,2),3)', 1, 2)])

    def test_depth0_rbrace_terminates(self):
        # Mutation guard: `c == '}'` is the only rule that cuts here.
        src = '(() => a}b'
        self.assertEqual(funcs(src), [('a', 1, 2)])
        self.assertEqual(after(src), [('RBRACE', '}', 1, 9),
                                      ('IDENT', 'b', 1, 10),
                                      ('EOF', '', 1, 11)])

    def test_rbrace_inside_parens_is_body_text(self):
        self.assertEqual(funcs('(() => f(a})b)'), [('f(a})b', 1, 2)])

    def test_depth0_comma_inside_brackets_cuts_reference_way(self):
        # Braces/brackets are invisible to the depth counter.
        self.assertEqual(funcs('(() => [1, 2][0])'), [('[1', 1, 2)])
        self.assertEqual(after('(() => [1, 2][0])')[:2],
                         [('COMMA', ',', 1, 10), ('NUMBER', '2', 1, 12)])

    def test_semicolon_and_newline_terminate(self):
        self.assertEqual(funcs('(() => a; b)'), [('a', 1, 2)])
        self.assertEqual(after('(() => a; b)')[:2],
                         [('SEMICOLON', ';', 1, 9), ('IDENT', 'b', 1, 11)])
        src = '(() => a\nb)'
        self.assertEqual(funcs(src), [('a', 1, 2)])
        self.assertEqual(after(src)[:2], [('IDENT', 'b', 2, 1),
                                         ('RPAREN', ')', 2, 2)])

    def test_empty_body_and_non_arrow_head(self):
        self.assertEqual(funcs('(() => )'), [('', 1, 2)])
        # `(x) => e`: `(` punct, then `>` is L001 (only `()` heads an arrow).
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('((x) => 1)')
        self.assertEqual((ctx.exception.line, ctx.exception.col), (1, 7))
        self.assertIn("Unexpected character '>'", str(ctx.exception))


class StringLexingTests(unittest.TestCase):

    def test_depth0_trailing_comma_cuts_before_the_quote(self):
        # The scan is quote-blind: `'a` is the body, the `,` cuts it.
        src = "(() => 'a, b)"
        self.assertEqual(funcs(src), [("'a", 1, 2)])
        self.assertEqual(after(src), [('COMMA', ',', 1, 10),
                                      ('IDENT', 'b', 1, 12),
                                      ('RPAREN', ')', 1, 13),
                                      ('EOF', '', 1, 14)])

    def test_depth0_quote_left_by_the_cut_is_l002(self):
        # Same cut as above, plus the closing quote: the orphaned `'` throws.
        for src, col in [("(() => 'a, b')", 13), ("(() => 'a,b')", 12)]:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            self.assertIn('Unterminated string literal', str(ctx.exception))
            self.assertEqual((ctx.exception.line, ctx.exception.col), (1, col))

    def test_depth0_rparen_and_rbrace_cut_inside_quotes(self):
        for src in ["(() => 'a ) b')", "(() => 'a } b')"]:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            self.assertIn('Unterminated string literal', str(ctx.exception))
            self.assertEqual((ctx.exception.line, ctx.exception.col), (1, 14))

    def test_escaped_quote_closes_where_the_plain_one_does_not(self):
        # Token level, after the body is cut: escapes consume 2 chars.
        src = r"(() => 1, 'a\'b, c')"
        self.assertEqual(funcs(src), [('1', 1, 2)])
        self.assertEqual(after(src), [('COMMA', ',', 1, 9),
                                      ('STRING', r"a\'b, c", 1, 11),
                                      ('RPAREN', ')', 1, 20),
                                      ('EOF', '', 1, 21)])
        src = r'(() => 1, "a\"b, c")'
        self.assertEqual([t[1] for t in toks(src) if t[0] == 'STRING'],
                         [r'a\"b, c'])
        # Mutation guard: drop the backslash and the string closes early.
        for plain in ["(() => 1, 'a'b, c')", '(() => 1, "a"b, c")']:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(plain)
            self.assertIn('Unterminated string literal', str(ctx.exception))
            self.assertEqual((ctx.exception.line, ctx.exception.col), (1, 18))

    def test_delimiters_and_slashes_inside_sheltered_string_are_text(self):
        # `(` shelters the quote, so the string rule sees `,`/`}`/`//`.
        self.assertEqual(funcs("(() => f('a, } // b'))"),
                         [("f('a, } // b')", 1, 2)])
        self.assertEqual(funcs("(() => f('a//b, c'))"),
                         [("f('a//b, c')", 1, 2)])
        self.assertEqual(funcs('(() => f("a, } // b"))'),
                         [('f("a, } // b")', 1, 2)])

    def test_backticks_are_plain_body_characters(self):
        self.assertEqual(funcs('(() => `a`)'), [('`a`', 1, 2)])
        self.assertEqual(funcs('(() => `a // b`)'), [('`a // b`', 1, 2)])
        # After a cut the orphaned backtick reaches the catch-all.
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('(() => 1, `x`)')
        self.assertIn("Unexpected character '`'", str(ctx.exception))
        self.assertEqual((ctx.exception.line, ctx.exception.col), (1, 11))

    def test_quote_sheltered_whole_body_rbrace(self):
        self.assertEqual(funcs('(() => f(a /* x */ b))'),
                         [('f(a /* x */ b)', 1, 2)])


class CommentLexingTests(unittest.TestCase):

    def test_block_comment_inside_parens_is_body_text(self):
        src = '(() => f(a /* , ) */ * 2))'
        self.assertEqual(funcs(src), [('f(a /* , ) */ * 2', 1, 2)])
        self.assertEqual([t[0] for t in toks(src)].count('COMMENT'), 0)

    def test_block_comment_is_not_sheltered_at_depth_zero(self):
        # The scan opens no comment, so `)`/`,` inside `/* */` still cut.
        self.assertEqual(funcs('(() => a /* ) */ b)'), [('a /*', 1, 2)])
        self.assertEqual(funcs('(() => a /* x */, b)'), [('a /* x */', 1, 2)])
        # A `(` inside the comment still feeds the counter.
        self.assertEqual(funcs('(() => a /* ( */ b)'), [('a /* ( */ b)', 1, 2)])

    def test_line_comment_ends_at_newline(self):
        # Mutation guard: only the `\n` terminator cuts here, and the next
        # line keeps its own line/col.
        src = '(() => a // b\nc)'
        self.assertEqual(funcs(src), [('a // b', 1, 2)])
        self.assertEqual(after(src), [('IDENT', 'c', 2, 1),
                                      ('RPAREN', ')', 2, 2),
                                      ('EOF', '', 2, 3)])

    def test_line_comment_before_depth0_comma(self):
        src = '(() => a // , b)'
        self.assertEqual(funcs(src), [('a //', 1, 2)])
        self.assertEqual(after(src)[:2], [('COMMA', ',', 1, 13),
                                          ('IDENT', 'b', 1, 15)])


class MalformedBodyTests(unittest.TestCase):

    def test_unclosed_paren_body_runs_to_eof(self):
        self.assertEqual(toks('(() => (a + b)'),
                         [('LPAREN', '(', 1, 1), ('FUNC', '(a + b)', 1, 2),
                          ('EOF', '', 1, 15)])
        self.assertEqual(funcs('(() => f(a'), [('f(a', 1, 2)])

    def test_unterminated_comment_text_runs_to_eof(self):
        self.assertEqual(funcs('(() => a /* x'), [('a /* x', 1, 2)])

    def test_multiple_statements_split(self):
        self.assertEqual(funcs('(() => a); (() => b)'),
                         [('a', 1, 2), ('b', 1, 13)])
        self.assertEqual(toks('(() => a, b)')[2], ('COMMA', ',', 1, 9))


if __name__ == '__main__':
    unittest.main()
