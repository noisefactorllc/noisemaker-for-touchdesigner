#!/usr/bin/env python3
"""Arrow-function body delimiting, string and comment lexing in the 2.x DSL.

Pins rule 12 of reference/01-dsl-frontend.md §1.4 (`scanArrowSource`,
lexer.js lines 27-131 / 346-376), ported at
`td/noisemaker/compiler/lang/lexer.py` under `# 12. arrow function`:

  `()` [ws] `=>` [ws] then the body is scanned with a delimiter stack over
  `(` and `[`. A `)`/`]` with an empty stack closes the enclosing group and
  ends the body; at stack depth 0 `,` `;` `\\n` and `}` also terminate. The
  body is trimmed, emitted as one FUNC, `col += j-i` (the port advances
  `line`/`col` across the run instead; see the position note below).

The body scan also opens quoted strings and `/* */` comments, so either one
shelters its own `,`/`)`. An unterminated string is L002, an unterminated
comment L003, and a mismatched or unclosed delimiter L001.

Locked down here (each expectation read off the port; the body scan matches the
reference for the token stream, and the one position divergence is recorded
below):

  1. Nested `(`/`[` groups stay one body. `() => [1, 2][0]` is a single FUNC
     and the enclosing group's `)` is the token after it; only a `,` at stack
     depth 0 cuts.
  2. `}` at depth 0 ends the body; a `}` inside a group is body text.
  3. A complete quoted run at depth 0 shelters its `,`/`)`/`;`. Escape
     handling stays observable at token level: `(() => 1, 'a\\'b, c')` closes
     on the final quote, while an unterminated string is L002 at that quote.
  4. `/* */` and `//` are body text, never COMMENT tokens; the `,`/`)` inside
     a block comment do not cut. A `//` body only ends at the `\\n` (or an
     earlier depth-0 `)`), never swallowing the next line.
  5. An unclosed `(`/`[` body is L001; `;` splits statements.
  6. Backticks are ordinary body characters, kept verbatim in the FUNC; after
     a cut the leftover backtick is L001.

These are exact token streams, so dropping `}` or `\\n` from the terminator set
(or dropping `,` from it) fails the suite.

Positions after a body that spans lines: the reference advances only `col +=
j-i` at rule 12, so it would keep every following token on the body's first
line. The port advances `line`/`col` across the consumed head+body run instead
(same convention as rule 16 and §1.2). This is a recorded divergence, not a
parity invariant: reference/01-dsl-frontend.md §1.4 rule 12 carries the
"additive, this port" note. No corpus or program file contains a multi-line
arrow body. The quoted-string rules inside the body are rule 16's, so `\\` + LF
and `\\` + CRLF are escaped breaks and a bare LF/CR before the close is L002;
rule 15 triple-quoted strings are not special-cased inside a body.

A body string that never closes is L002 at that quote (rule 16's position), and
the message names the quote's own line/col so it agrees with `location` and
`span` even when the body already crossed a line.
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

    def test_comma_inside_brackets_does_not_cut_the_body(self):
        # `[`/`]` are balanced body delimiters, so the `,` is body text and the
        # whole indexing expression stays one FUNC.
        self.assertEqual(funcs('(() => [1, 2][0])'), [('[1, 2][0]', 1, 2)])
        self.assertEqual(after('(() => [1, 2][0])'),
                         [('RPAREN', ')', 1, 17), ('EOF', '', 1, 18)])

    def test_semicolon_and_newline_terminate(self):
        self.assertEqual(funcs('(() => a; b)'), [('a', 1, 2)])
        self.assertEqual(after('(() => a; b)')[:2],
                         [('SEMICOLON', ';', 1, 9), ('IDENT', 'b', 1, 11)])
        src = '(() => a\nb)'
        self.assertEqual(funcs(src), [('a', 1, 2)])
        self.assertEqual(after(src)[:2], [('IDENT', 'b', 2, 1),
                                         ('RPAREN', ')', 2, 2)])

    def test_empty_body_and_non_arrow_head(self):
        # `() => ` has no expression: L001, never a FUNC with an empty lexeme.
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('(() => )')
        self.assertEqual(ctx.exception.diagnostic['code'], 'L001')
        self.assertEqual('Empty arrow function body at line 1 col 2',
                         str(ctx.exception))
        # `(x) => e`: `(` punct, then `>` is L001 (only `()` heads an arrow).
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('((x) => 1)')
        self.assertEqual((ctx.exception.line, ctx.exception.col), (1, 7))
        self.assertIn("Unexpected character '>'", str(ctx.exception))


class StringLexingTests(unittest.TestCase):

    def test_depth0_trailing_comma_after_a_sheltered_string_cuts(self):
        # The quoted `,` is body text; the bare `,` after the closing quote cuts.
        src = "(() => 'a, b', c)"
        self.assertEqual(funcs(src), [("'a, b'", 1, 2)])
        self.assertEqual(after(src), [('COMMA', ',', 1, 14),
                                      ('IDENT', 'c', 1, 16),
                                      ('RPAREN', ')', 1, 17),
                                      ('EOF', '', 1, 18)])

    def test_quoted_comma_and_paren_are_body_text(self):
        # A complete quoted run inside the body never cuts and never throws.
        src = '(() => "a,b)" /* ) */)'
        self.assertEqual(funcs(src), [('"a,b)" /* ) */', 1, 2)])

    def test_unterminated_string_inside_the_body_is_l002(self):
        # Reported at the offending quote itself (the body scan never consumed it).
        for src in ["(() => 'a, b)", "(() => 'a,b)"]:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            self.assertEqual(ctx.exception.diagnostic['code'], 'L002')
            self.assertIn('Unterminated string literal', str(ctx.exception))
            self.assertEqual((ctx.exception.line, ctx.exception.col), (1, 8))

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
        self.assertEqual([t[0] for t in toks(src)].count('COMMENT'), 0)

    def test_block_comment_shelters_its_delimiters(self):
        # `,` and `)` inside `/* */` are comment text, not terminators.
        self.assertEqual(funcs('(() => a /* , b */ * 2)'),
                         [('a /* , b */ * 2', 1, 2)])
        self.assertEqual(funcs('(() => "a,b)" /* ) */)'),
                         [('"a,b)" /* ) */', 1, 2)])

    def test_block_comment_at_depth_zero_still_balances_parens(self):
        # The body ends at the `)` that closes the enclosing group; parens
        # written inside the comment are not counted.
        self.assertEqual(funcs('(() => a)); (() => b)'),
                         [('a', 1, 2), ('b', 1, 14)])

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

    def test_mismatched_and_unclosed_delimiters_are_l001(self):
        # The body is delimited, so an unbalanced `(`/`[` is rejected at the head.
        for src, msg in [('(() => [1, 2', "Unclosed '[' in arrow function body"),
                         ('(() => f(a', "Unclosed '(' in arrow function body"),
                         ('(() => (1 + 2]', "Mismatched ']' in arrow function body"),
                         ('(() => [1, 2)', "Mismatched ')' in arrow function body")]:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            self.assertEqual('L001', ctx.exception.diagnostic['code'])
            self.assertEqual((1, 2), (ctx.exception.line, ctx.exception.col))
            self.assertIn(msg, str(ctx.exception))

    def test_unterminated_block_comment_inside_the_body_is_l003(self):
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('(() => a /* x')
        self.assertEqual('L003', ctx.exception.diagnostic['code'])
        self.assertIn('Unterminated comment', str(ctx.exception))

    def test_multiple_statements_split(self):
        self.assertEqual(funcs('(() => a); (() => b)'),
                         [('a', 1, 2), ('b', 1, 13)])
        self.assertEqual(toks('(() => a, b)')[2], ('COMMA', ',', 1, 9))


class BodyLineBreakTests(unittest.TestCase):
    """Bodies that span lines keep the same break rules as top-level strings."""

    def test_escaped_line_break_keeps_the_body_string_open(self):
        # `\` + LF and `\` + CRLF are escaped breaks, exactly as rule 16 has
        # them at top level, so the quote after them does not open a new string.
        for eol in ['\n', '\r\n']:
            src = "(() => 'a\\" + eol + "b')"
            self.assertEqual(funcs(src), [("'a\\" + eol + "b'", 1, 2)])
            self.assertEqual(after(src)[:1], [('RPAREN', ')', 2, 3)])

    def test_bare_carriage_return_in_the_body_string_is_l002(self):
        # A bare CR is a line break with no escaping backslash: L002 at the quote.
        with self.assertRaises(DslSyntaxError) as ctx:
            lex("(() => 'a\rb')")
        self.assertEqual('L002', ctx.exception.diagnostic['code'])
        self.assertEqual((1, 8), (ctx.exception.line, ctx.exception.col))

    def test_positions_after_a_multiline_group_resume_on_the_last_line(self):
        src = '(() => f(a,\n b))\nrender'
        self.assertEqual(funcs(src), [('f(a,\n b)', 1, 2)])
        self.assertEqual(after(src), [('RPAREN', ')', 2, 4),
                                      ('RENDER', 'render', 3, 1),
                                      ('EOF', '', 3, 7)])

    def test_positions_after_a_multiline_comment_are_on_the_last_line(self):
        # The diagnostic for the next line must not be reported on line 1.
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('(() => a /*\n, ) */ b)\n@')
        self.assertEqual((3, 1), (ctx.exception.line, ctx.exception.col))
        self.assertIn("Unexpected character '@' at line 3 col 1",
                      str(ctx.exception))

    def test_multiline_crlf_body_resumes_on_its_last_line(self):
        # CRLF is one break here (rule 16), so the body's own `\r\n` costs one
        # line, not two, and the CRLF after the body starts the next line.
        src = '(() => f(a,\r\n b))\r\nrender'
        self.assertEqual(after(src), [('RPAREN', ')', 2, 4),
                                      ('RENDER', 'render', 3, 1),
                                      ('EOF', '', 3, 7)])

    def test_adjacent_multiline_bodies_keep_independent_positions(self):
        # The second FUNC starts on the line the first one ended on, so the
        # per-body advance has to carry across statements, not just to EOF.
        src = '(() => f(a,\n b); (() => g(c,\n d)))'
        self.assertEqual(funcs(src), [('f(a,\n b)', 1, 2), ('g(c,\n d)', 2, 7)])
        # `;` follows the first body on its last line; the group's `)` follows
        # the second body on the third line.
        self.assertEqual(after(src), [('SEMICOLON', ';', 2, 4),
                                      ('LPAREN', '(', 2, 6),
                                      ('FUNC', 'g(c,\n d)', 2, 7),
                                      ('RPAREN', ')', 3, 4),
                                      ('RPAREN', ')', 3, 5),
                                      ('EOF', '', 3, 6)])

    def test_widened_body_columns_count_utf16_units(self):
        # The last body line holds one astral char (2 UTF-16 units, rule §1.2),
        # so the `)` that follows is at col 7, not col 6.
        src = '(() => f(a,\n "\U0001F600"))x'
        self.assertEqual(after(src), [('RPAREN', ')', 2, 7),
                                      ('IDENT', 'x', 2, 8),
                                      ('EOF', '', 2, 9)])

    def test_cr_inside_a_group_does_not_start_a_line(self):
        # `\r` is whitespace (rule 1): a CR-only break inside a body group is
        # body text that costs one column and no line.
        src = '(() => f(a,\rb))x'
        self.assertEqual(funcs(src), [('f(a,\rb)', 1, 2)])
        self.assertEqual(after(src), [('RPAREN', ')', 1, 15),
                                      ('IDENT', 'x', 1, 16),
                                      ('EOF', '', 1, 17)])

    def test_body_string_message_names_the_quote_not_the_arrow_head(self):
        # Rule 16 reports the opening quote's own position; a body that already
        # crossed a line must not name the arrow head (1,2) in the message while
        # `location` names the quote (2,2) — message and location must agree.
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('(() => f(a,\n "b)')
        diag = ctx.exception.diagnostic
        self.assertEqual('L002', diag['code'])
        self.assertEqual({'line': 2, 'column': 2}, diag['location'])
        self.assertEqual('Unterminated string literal at line 2 col 2',
                         diag['message'])
        self.assertEqual({'start': 13, 'end': 16}, diag['span'])

    def test_single_line_body_string_message_matches_its_location(self):
        # Same rule with nothing between head and quote: the quote's column.
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('(() => "b)')
        diag = ctx.exception.diagnostic
        self.assertEqual({'line': 1, 'column': 8}, diag['location'])
        self.assertEqual('Unterminated string literal at line 1 col 8',
                         diag['message'])

    def test_multiline_func_start_position_is_the_head(self):
        # Decoration before the head must not be folded into its position: the
        # FUNC starts at the `(` of `()`, on the head's own line and column.
        src = 'x\n  (() => f(a,\r\n b))'
        self.assertEqual(funcs(src), [('f(a,\r\n b)', 2, 4)])
        self.assertEqual(after(src), [('RPAREN', ')', 3, 4),
                                      ('EOF', '', 3, 5)])

    def test_bom_before_a_multiline_body_string_keeps_message_and_location(self):
        # fail() drops a leading BOM from its own coordinate scan; the message
        # text must agree with it, so both name the quote at col 8, not col 9.
        for src, want in [('\ufeff(() => "b)', (1, 8)),
                          ('\ufeff(() => f(a,\n "b)', (2, 2))]:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            diag = ctx.exception.diagnostic
            self.assertEqual(want, (diag['location']['line'],
                                    diag['location']['column']))
            self.assertEqual('Unterminated string literal at line %d col %d'
                             % want, diag['message'])

    def test_crlf_block_comment_costs_one_line_inside_the_body(self):
        # CRLF is one break in a body comment too, so the following token is on
        # line 2; counting the CR as a second break would push it to line 3.
        src = '(() => a /*\r\n, ) */ b)x'
        self.assertEqual(funcs(src), [('a /*\r\n, ) */ b', 1, 2)])
        self.assertEqual(after(src), [('RPAREN', ')', 2, 9),
                                      ('IDENT', 'x', 2, 10),
                                      ('EOF', '', 2, 11)])

    def test_indented_arrow_keeps_its_column_and_reports_the_body_end(self):
        # Two leading spaces shift the head; the body starts after `=> ` and the
        # token after the body lands on the last body line.
        src = '  (() => f(a,\n b))'
        self.assertEqual(funcs(src), [('f(a,\n b)', 1, 4)])
        self.assertEqual(after(src), [('RPAREN', ')', 2, 4),
                                      ('EOF', '', 2, 5)])


class HeadBoundaryTests(unittest.TestCase):
    """The `()` [ws] `=>` [ws] head is exact; decoration is not part of it."""

    def test_whitespace_only_body_is_empty(self):
        # Tabs are head/body whitespace, so they trim away and leave no expr;
        # the diagnostic spans the head plus the skipped run.
        # The span ends after the skipped run: a trailing space is inside it,
        # the `\n` that cuts the body is not.
        for src, end in [('(() =>\t\t)', 8), ('(() => )', 7),
                         ('(() => \n1)', 7)]:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            diag = ctx.exception.diagnostic
            self.assertEqual('L001', diag['code'])
            self.assertEqual((1, 2), (diag['location']['line'],
                                      diag['location']['column']))
            self.assertEqual({'start': 1, 'end': end}, diag['span'])
            self.assertIn('Empty arrow function body', diag['message'])

    def test_cr_between_head_and_arrow_is_not_head_whitespace(self):
        # Only space/tab are skipped in the head, so `(()\r=> 1)` is not an
        # arrow at all: the `>` falls through to the catch-all at its own col.
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('(()\r=> 1)')
        self.assertEqual('L001', ctx.exception.diagnostic['code'])
        self.assertEqual((1, 6), (ctx.exception.line, ctx.exception.col))
        self.assertIn("Unexpected character '>'", str(ctx.exception))

    def test_unclosed_group_with_a_comma_is_l001_not_a_cut(self):
        # The `,` sits at depth 1, so it is body text and the `(` never closes:
        # L001 naming the head, spanning head through end of source.
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('(() => (a, b')
        diag = ctx.exception.diagnostic
        self.assertEqual('L001', diag['code'])
        self.assertEqual({'start': 1, 'end': 12}, diag['span'])
        self.assertEqual("Unclosed '(' in arrow function body at line 1 col 2",
                         diag['message'])


class BodyShelfBoundaryTests(unittest.TestCase):
    """Which runs shelter a delimiter, and which do not."""

    def test_extra_closer_after_the_body_is_its_own_token(self):
        # The body ends at the first depth-0 `]`; the surplus one is lexed, not
        # swallowed into the FUNC and not reported as a mismatch.
        src = '(() => [1, 2][0]]'
        self.assertEqual(funcs(src), [('[1, 2][0]', 1, 2)])
        self.assertEqual(after(src), [('RBRACKET', ']', 1, 17),
                                      ('EOF', '', 1, 18)])

    def test_second_block_comment_opener_is_body_text(self):
        # `/*` does not nest: the scan closes on the first `*/`, so the body is
        # `a/*/*/` and the following `)` closes the enclosing group.
        self.assertEqual(funcs('(() => a/*/*/)'), [('a/*/*/', 1, 2)])

    def test_quote_inside_a_block_comment_opens_no_string(self):
        self.assertEqual(funcs("(() => a /* ' */ , b)"), [("a /* ' */", 1, 2)])
        self.assertEqual(after("(() => a /* ' */ , b)")[0],
                         ('COMMA', ',', 1, 18))

    def test_comment_opener_inside_a_string_is_text(self):
        # The quote shelters `/*`, so it neither starts a comment nor lets the
        # inner `,` cut the body.
        self.assertEqual(funcs("(() => f('a /* b', c))"),
                         [("f('a /* b', c)", 1, 2)])


class BodyStringBoundaryTests(unittest.TestCase):

    def test_trailing_backslash_at_end_of_source_is_l002(self):
        # A backslash with nothing after it consumes the last char; the quote is
        # still open, so L002 names the opening quote and ends at the source end.
        with self.assertRaises(DslSyntaxError) as ctx:
            lex("(() => 'a\\")
        diag = ctx.exception.diagnostic
        self.assertEqual('L002', diag['code'])
        self.assertEqual({'start': 7, 'end': 10}, diag['span'])
        self.assertEqual('Unterminated string literal at line 1 col 8',
                         diag['message'])

    def test_escaped_bare_cr_keeps_the_literal_open(self):
        # `\` + CR is an escaped break (only CRLF needs 3 chars), so the string
        # closes on the quote and the body is not cut at the CR.
        src = "(() => 'a\\\rb')"
        self.assertEqual(funcs(src), [("'a\\\rb'", 1, 2)])
        self.assertEqual(after(src), [('RPAREN', ')', 1, 14),
                                      ('EOF', '', 1, 15)])

    def test_astral_char_in_a_body_string_shifts_columns_by_two(self):
        # Rule §1.2: one astral char is 2 UTF-16 units, so the `)` after the
        # closed string is at col 12 and a following token at col 13.
        src = '(() => \'\U0001F600\')x'
        self.assertEqual(funcs(src), [("'\U0001F600'", 1, 2)])
        self.assertEqual(after(src), [('RPAREN', ')', 1, 12),
                                      ('IDENT', 'x', 1, 13),
                                      ('EOF', '', 1, 14)])

    def test_astral_char_before_the_failing_quote_keeps_span_in_utf16(self):
        # The span is UTF-16 based, so the astral char earlier in the body
        # widens both offsets by one: the quote at index 15 is offset 16.
        with self.assertRaises(DslSyntaxError) as ctx:
            lex("(() => f('\U0001F600', 'a\\")
        diag = ctx.exception.diagnostic
        self.assertEqual('L002', diag['code'])
        self.assertEqual({'start': 15, 'end': 18}, diag['span'])
        self.assertEqual((1, 16), (diag['location']['line'],
                                   diag['location']['column']))

    def test_hex_literal_text_in_the_body_is_not_tokenized(self):
        # `#` never reaches rule 11 inside a body: it stays FUNC text, so an
        # invalid hex run cannot raise L001 here.
        self.assertEqual(funcs('(() => a #fff)'), [('a #fff', 1, 2)])


if __name__ == '__main__':
    unittest.main()
