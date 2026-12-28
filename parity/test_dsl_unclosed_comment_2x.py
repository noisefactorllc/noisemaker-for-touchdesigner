"""Block-comment edge cases: unterminated, non-nested, stray `*/`, inside strings.

Pins the 2.x lexer (reference/01 §1.4 rule 3, from shaders/src/lang/lexer.js) to
four behaviours:

  1. An unclosed `/*`, whether it ends on its opener line or swallows later
     lines, fails with diagnostic L003 (stage `lexer`, severity `error`) located
     at the `/*` opener — line and column of the opener, not of EOF and not of
     the token before it. The span runs from the opener to the end of source in
     UTF-16 code units.
  2. Block comments do not nest: `/* /* */` closes at the first `*/` and leaves
     the remainder as ordinary tokens.
  3. A stray `*/` outside any comment is not a comment token; it lexes as STAR +
     SLASH and the front end rejects the source with a syntax diagnostic (P001)
     cleanly, without L003 and without truncating the token stream.
  4. `/*` and `*/` inside single-, double- and triple-quoted strings are string
     text: one STRING token, nothing stripped, and a following STRING opener is
     not mistaken for an unterminated comment.

Non-vacuity: each L003 case is re-lexed with `*/` appended, which must succeed
and yield a COMMENT token, so a lexer that ignored `/*` (or stopped obligation
after it) cannot pass. The stray-`*/` cases assert the exact STAR/SLASH lexemes
and positions, so silently swallowing the pair fails, and every location is a
literal value that changes if the reported position drifts.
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


def u16(text):
    return len(text.encode('utf-16-le')) // 2


def unterminated_opener(src):
    """Index of the `/*` the lexer must report: the one lacking a `*/`.

    Walks the source with the lexer's own comment rule order (line comments
    first, block comments non-nested), so a `/*` inside a closed comment or a
    string is never mistaken for the failing opener.
    """
    i = 0
    while i < len(src):
        if src[i] == '"' or src[i] == "'":
            quote = src[i:i + 3] if src.startswith(src[i] * 3, i) else src[i]
            i += len(quote)
            while i < len(src):
                if src[i] == '\\':
                    i += 2
                    continue
                if src.startswith(quote, i):
                    i += len(quote)
                    break
                i += 1
            continue
        if src.startswith('//', i):
            newline = src.find('\n', i)
            i = len(src) if newline < 0 else newline
            continue
        if src.startswith('/*', i):
            close = src.find('*/', i + 2)
            if close < 0:
                return i
            i = close + 2
            continue
        i += 1
    raise AssertionError(f'no unterminated /* in {src!r}')


class UnterminatedCommentTests(unittest.TestCase):
    def assert_l003(self, src, line, col):
        opener = unterminated_opener(src)
        with self.assertRaises(DslSyntaxError) as caught:
            lex(src)
        diag = caught.exception.diagnostic
        self.assertEqual(diag['code'], 'L003')
        self.assertEqual(diag['stage'], 'lexer')
        self.assertEqual(diag['severity'], 'error')
        self.assertEqual(diag['message'],
                         f"Unterminated comment at line {line} col {col}")
        self.assertEqual(diag['location'], {'line': line, 'column': col})
        self.assertEqual(diag['span'],
                         {'start': u16(src[:opener]), 'end': u16(src)})
        # Non-vacuity: the same source with that one comment closed must lex,
        # and the comment must carry exactly the text that was unterminated.
        closed = [t for t in tokens(src + '*/') if t[0] == 'COMMENT']
        self.assertEqual(closed[-1][1], src[opener:] + '*/')
        self.assertEqual(closed[-1][2:], (line, col))
        return diag

    def test_single_line_unterminated_reports_the_opener_column(self):
        # `/*` opens on line 2 at col 12: three spaces, `noise()` (7), one space.
        src = 'search synth\n   noise() /* unclosed'
        self.assert_l003(src, 2, 12)
        self.assertNotEqual(src.index('/*'), 0)

    def test_multi_line_unterminated_reports_the_opening_line_not_eof(self):
        src = '/* first\nsecond\nthird'
        diag = self.assert_l003(src, 1, 1)
        self.assertEqual(diag['span']['start'], 0)
        self.assertEqual(diag['span']['end'], u16(src))
        self.assertEqual(diag['location'], {'line': 1, 'column': 1})
        # EOF sits on line 3 col 6; the diagnostic must not report that.
        self.assertNotEqual(diag['location'], {'line': 3, 'column': 6})

    def test_unterminated_after_a_nested_lookalike_opener(self):
        # `/* /*` opens once at col 3 and never closes: still L003 at the opener.
        self.assert_l003('x /* /*', 1, 3)

    def test_unterminated_opener_after_a_closed_comment(self):
        self.assert_l003('/*a*/ /*b', 1, 7)

    def test_astral_and_crlf_body_do_not_shift_the_opener_column(self):
        # The astral char inside the string costs two UTF-16 units, so `/*`
        # sits at 1:10, and the diagnosed line stays the opener's line across
        # a CRLF body.
        self.assert_l003('x = "\U0001F600" /* open', 1, 10)
        self.assert_l003('/* a\r\nb', 1, 1)

    def test_compile_graph_surfaces_l003_for_a_multi_line_case(self):
        registry = EffectRegistry.load_from_directory()
        with self.assertRaises(DslSyntaxError) as caught:
            compile_graph('search synth\nnoise() /* a\nb\nc', registry)
        diag = caught.exception.diagnostic
        self.assertEqual(diag['code'], 'L003')
        self.assertEqual(diag['location'], {'line': 2, 'column': 9})


class NonNestingTests(unittest.TestCase):
    def test_comment_closes_at_the_first_terminator(self):
        self.assertEqual(tokens('/* /* */ x'), [
            ('COMMENT', '/* /* */', 1, 1),
            ('IDENT', 'x', 1, 10),
            ('EOF', '', 1, 11),
        ])

    def test_three_openers_still_close_once(self):
        self.assertEqual(tokens('/* /* /* */ y'), [
            ('COMMENT', '/* /* /* */', 1, 1),
            ('IDENT', 'y', 1, 13),
            ('EOF', '', 1, 14),
        ])

    def test_second_opener_is_never_outstanding(self):
        # A non-nesting lexer that left `/* /* */` open would raise L003 here.
        self.assertEqual([t[:2] for t in tokens('a /* /* */')],
                         [('IDENT', 'a'), ('COMMENT', '/* /* */'), ('EOF', '')])

    def test_text_after_the_first_close_is_lexed_normally(self):
        self.assertEqual(tokens('/* /* */ */ z'), [
            ('COMMENT', '/* /* */', 1, 1),
            ('STAR', '*', 1, 10),
            ('SLASH', '/', 1, 11),
            ('IDENT', 'z', 1, 13),
            ('EOF', '', 1, 14),
        ])


class StrayTerminatorTests(unittest.TestCase):
    def test_bare_terminator_lexes_as_star_then_slash(self):
        self.assertEqual(tokens('*/'), [
            ('STAR', '*', 1, 1),
            ('SLASH', '/', 1, 2),
            ('EOF', '', 1, 3),
        ])

    def test_terminator_between_identifiers_keeps_both(self):
        self.assertEqual(tokens('a */ b'), [
            ('IDENT', 'a', 1, 1),
            ('STAR', '*', 1, 3),
            ('SLASH', '/', 1, 4),
            ('IDENT', 'b', 1, 6),
            ('EOF', '', 1, 7),
        ])

    def test_stray_terminator_is_a_syntax_diagnostic_not_l003(self):
        registry = EffectRegistry.load_from_directory()
        for src, line, col in (('*/', 1, 1),
                              ('a */ b', 1, 3),
                              ('search synth\nnoise().write(o0) */', 2, 19)):
            with self.assertRaises(DslSyntaxError) as caught:
                compile_graph(src, registry)
            diag = caught.exception.diagnostic
            self.assertNotEqual(diag['code'], 'L003')
            self.assertIn(diag['stage'], ('lexer', 'parser'))
            self.assertEqual(diag['severity'], 'error')
            self.assertEqual(diag['location'], {'line': line, 'column': col})

    def test_stray_terminator_after_a_closed_comment_is_not_consumed(self):
        self.assertEqual([t[:2] for t in tokens('/*a*/ */')],
                         [('COMMENT', '/*a*/'), ('STAR', '*'), ('SLASH', '/'),
                          ('EOF', '')])


class TerminatorInsideStringTests(unittest.TestCase):
    def test_double_quoted_comment_markers_are_string_text(self):
        self.assertEqual(tokens('render("/*x*/")'), [
            ('RENDER', 'render', 1, 1),
            ('LPAREN', '(', 1, 7),
            ('STRING', '/*x*/', 1, 8),
            ('RPAREN', ')', 1, 15),
            ('EOF', '', 1, 16),
        ])

    def test_opener_only_inside_a_string_does_not_open_a_comment(self):
        # An unterminated-block-comment bug would raise L003 on `"/*"`.
        self.assertEqual(tokens('"/*" x'), [
            ('STRING', '/*', 1, 1),
            ('IDENT', 'x', 1, 6),
            ('EOF', '', 1, 7),
        ])

    def test_terminator_only_inside_a_string_is_not_star_slash(self):
        self.assertEqual(tokens('f(a, "*/")'), [
            ('IDENT', 'f', 1, 1),
            ('LPAREN', '(', 1, 2),
            ('IDENT', 'a', 1, 3),
            ('COMMA', ',', 1, 4),
            ('STRING', '*/', 1, 6),
            ('RPAREN', ')', 1, 10),
            ('EOF', '', 1, 11),
        ])

    def test_single_and_triple_quoted_bodies_are_preserved(self):
        self.assertEqual(tokens("'/*' 1")[:2],
                         [('STRING', '/*', 1, 1), ('NUMBER', '1', 1, 6)])
        self.assertEqual(tokens('"""a/*b*/c"""'),
                         [('STRING', 'a/*b*/c', 1, 1), ('EOF', '', 1, 14)])

    def test_escaped_quote_does_not_end_the_string_early(self):
        self.assertEqual([t[:2] for t in tokens('render("a\\"/*b*/")')],
                         [('RENDER', 'render'), ('LPAREN', '('),
                          ('STRING', 'a\\"/*b*/'), ('RPAREN', ')'),
                          ('EOF', '')])


if __name__ == '__main__':
    unittest.main()
