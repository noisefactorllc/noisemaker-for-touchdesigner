"""Single-line `/*...*/` block comments separate adjacent tokens (2.x lexer).

Pins the port lexer to noisemaker 2.x (shaders/src/lang/lexer.js;
reference/01 §1.4 rule 3): a closed block comment emits one `COMMENT` token and
consumes nothing else, so the characters on either side stay two tokens
(`search/*c*/synth` is SEARCH + COMMENT + IDENT, never `search` glued to
`synth`). The comment costs exactly its own width, so following tokens keep
their true line/column, including after a comment that spans a newline and
after an astral character inside the comment (two UTF-16 units).

Non-vacuity: every case is compared against the same source with the comment
replaced by same-width spaces, which must yield an identical token stream minus
the COMMENT token; each expectation also carries literal lexemes and positions
that change if the lexer swallowed a neighbouring character, dropped the
comment, or advanced the column by the wrong width. Parser-level comment
skipping is out of scope here: these tests pin the lexer's token stream.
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


def separated(src):
    """Source with every single-line block comment blanked to same-width spaces."""
    out = []
    i = 0
    while i < len(src):
        if src.startswith('/*', i):
            j = src.index('*/', i + 2) + 2
            out.append(' ' * (j - i))
            i = j
        else:
            out.append(src[i])
            i += 1
    return ''.join(out)


class SeparationTests(unittest.TestCase):
    def assert_separates(self, src, expected):
        got = tokens(src)
        self.assertEqual(got, expected)
        # The comment is a token of its own; blanking it changes nothing else.
        self.assertIn('COMMENT', [t[0] for t in got])
        self.assertEqual([t for t in got if t[0] != 'COMMENT'],
                         [t for t in tokens(separated(src)) if t[0] != 'COMMENT'])

    def test_keyword_and_namespace_are_split(self):
        self.assert_separates('search/*c*/synth', [
            ('SEARCH', 'search', 1, 1),
            ('COMMENT', '/*c*/', 1, 7),
            ('IDENT', 'synth', 1, 12),
            ('EOF', '', 1, 17),
        ])

    def test_let_keyword_and_binding_name_are_split(self):
        self.assert_separates('let/*c*/x=noise()', [
            ('LET', 'let', 1, 1),
            ('COMMENT', '/*c*/', 1, 4),
            ('IDENT', 'x', 1, 9),
            ('EQUAL', '=', 1, 10),
            ('IDENT', 'noise', 1, 11),
            ('LPAREN', '(', 1, 16),
            ('RPAREN', ')', 1, 17),
            ('EOF', '', 1, 18),
        ])

    def test_named_argument_value_is_split_from_its_colon(self):
        self.assert_separates('noise(scale:/*c*/2)', [
            ('IDENT', 'noise', 1, 1),
            ('LPAREN', '(', 1, 6),
            ('IDENT', 'scale', 1, 7),
            ('COLON', ':', 1, 12),
            ('COMMENT', '/*c*/', 1, 13),
            ('NUMBER', '2', 1, 18),
            ('RPAREN', ')', 1, 19),
            ('EOF', '', 1, 20),
        ])

    def test_operands_and_operator_are_split(self):
        self.assert_separates('1/*c*/+2', [
            ('NUMBER', '1', 1, 1),
            ('COMMENT', '/*c*/', 1, 2),
            ('PLUS', '+', 1, 7),
            ('NUMBER', '2', 1, 8),
            ('EOF', '', 1, 9),
        ])

    def test_two_numbers_do_not_merge_into_one_literal(self):
        self.assert_separates('1/*c*/2', [
            ('NUMBER', '1', 1, 1),
            ('COMMENT', '/*c*/', 1, 2),
            ('NUMBER', '2', 1, 7),
            ('EOF', '', 1, 8),
        ])

    def test_output_ref_does_not_absorb_a_following_digit(self):
        # `o0` and `1` must not lex as a 3-digit surface reference.
        self.assert_separates('o0/*c*/1', [
            ('OUTPUT_REF', 'o0', 1, 1),
            ('COMMENT', '/*c*/', 1, 3),
            ('NUMBER', '1', 1, 8),
            ('EOF', '', 1, 9),
        ])

    def test_back_to_back_comments_and_punctuation(self):
        self.assert_separates('x/*c*/+/*c*/y', [
            ('IDENT', 'x', 1, 1),
            ('COMMENT', '/*c*/', 1, 2),
            ('PLUS', '+', 1, 7),
            ('COMMENT', '/*c*/', 1, 8),
            ('IDENT', 'y', 1, 13),
            ('EOF', '', 1, 14),
        ])

    def test_comment_does_not_glue_dotted_member_access(self):
        self.assertEqual([t[:2] for t in tokens('noise()/*c*/.write(o0)')],
                         [('IDENT', 'noise'), ('LPAREN', '('), ('RPAREN', ')'),
                          ('COMMENT', '/*c*/'), ('DOT', '.'), ('WRITE', 'write'),
                          ('LPAREN', '('), ('OUTPUT_REF', 'o0'), ('RPAREN', ')'),
                          ('EOF', '')])

    def test_comment_after_a_trailing_slash_is_a_comment(self):
        # `/*a*//` = comment then SLASH, not a glued `*/` lookalike.
        self.assert_separates('/*a*//', [
            ('COMMENT', '/*a*/', 1, 1),
            ('SLASH', '/', 1, 6),
            ('EOF', '', 1, 7),
        ])

    def test_empty_and_star_bodied_comments(self):
        for src, lexeme in (('/**/', '/**/'), ('/***/', '/***/'),
                            ('/*/*/', '/*/*/')):
            self.assertEqual(tokens(src)[0], ('COMMENT', lexeme, 1, 1))

    def test_an_unterminated_inner_opener_is_not_a_nested_comment(self):
        # The body ends at the FIRST `*/`, so `/*a/*b*/x` is one comment (not a
        # nested pair) and `x` still sits at its true column.
        self.assert_separates('/*a/*b*/x', [
            ('COMMENT', '/*a/*b*/', 1, 1),
            ('IDENT', 'x', 1, 9),
            ('EOF', '', 1, 10),
        ])

    def test_adjacent_empty_comments_do_not_swallow_the_next_token(self):
        # `/**/` immediately followed by `/**/*`: each opener consumes exactly
        # its own width, so the trailing `*` is still a STAR.
        self.assert_separates('/*c*//**/*', [
            ('COMMENT', '/*c*/', 1, 1),
            ('COMMENT', '/**/', 1, 6),
            ('STAR', '*', 1, 10),
            ('EOF', '', 1, 11),
        ])

    def test_comment_at_the_very_start_keeps_the_next_token_at_its_column(self):
        # The opener occupies cols 1-2 and the closer 4-5, so `x` starts at 6.
        self.assert_separates('/*c*/x', [
            ('COMMENT', '/*c*/', 1, 1),
            ('IDENT', 'x', 1, 6),
            ('EOF', '', 1, 7),
        ])

    def test_bom_before_a_leading_comment_does_not_shift_the_column(self):
        # The BOM is dropped without costing a column, so the comment is 1:1.
        self.assert_separates('\ufeff/*c*/x', [
            ('COMMENT', '/*c*/', 1, 1),
            ('IDENT', 'x', 1, 6),
            ('EOF', '', 1, 7),
        ])

    def test_prefixed_refs_keep_their_full_lexeme_and_stay_separate(self):
        self.assert_separates('vol0/*c*/1', [
            ('VOL_REF', 'vol0', 1, 1),
            ('COMMENT', '/*c*/', 1, 5),
            ('NUMBER', '1', 1, 10),
            ('EOF', '', 1, 11),
        ])
        self.assert_separates('rgba00/*c*/1', [
            ('RGBA_REF', 'rgba00', 1, 1),
            ('COMMENT', '/*c*/', 1, 7),
            ('NUMBER', '1', 1, 12),
            ('EOF', '', 1, 13),
        ])

    def test_leading_dot_number_after_a_comment_is_still_one_literal(self):
        # `1` then `.5` — the comment must not let `.` join the `1`.
        self.assert_separates('1/*c*/.5', [
            ('NUMBER', '1', 1, 1),
            ('COMMENT', '/*c*/', 1, 2),
            ('NUMBER', '.5', 1, 7),
            ('EOF', '', 1, 9),
        ])

    def test_comment_after_a_dangling_dot_is_still_followed_by_its_member(self):
        # `foo.` + comment + `o9`: a member segment is exempt from the o0-o7
        # range check, so this lexes (the bare `/*c*/o9` form is L004 below).
        self.assert_separates('foo./*c*/o9', [
            ('IDENT', 'foo', 1, 1),
            ('DOT', '.', 1, 4),
            ('COMMENT', '/*c*/', 1, 5),
            ('OUTPUT_REF', 'o9', 1, 10),
            ('EOF', '', 1, 12),
        ])


class LocationTests(unittest.TestCase):
    def test_comment_spanning_a_newline_keeps_following_positions(self):
        # `*/` closes on line 2 col 2; `b` starts right after it at 2:4.
        self.assertEqual(tokens('a/*x\ny*/b'), [
            ('IDENT', 'a', 1, 1),
            ('COMMENT', '/*x\ny*/', 1, 2),
            ('IDENT', 'b', 2, 4),
            ('EOF', '', 2, 5),
        ])

    def test_tab_before_the_comment_advances_the_column_by_one(self):
        self.assertEqual(tokens('a\t/*c*/b'), [
            ('IDENT', 'a', 1, 1),
            ('COMMENT', '/*c*/', 1, 3),
            ('IDENT', 'b', 1, 8),
            ('EOF', '', 1, 9),
        ])

    def test_astral_character_inside_the_comment_costs_two_units(self):
        self.assertEqual(tokens('a/*\U0001F600*/b'), [
            ('IDENT', 'a', 1, 1),
            ('COMMENT', '/*\U0001F600*/', 1, 2),
            ('IDENT', 'b', 1, 8),
            ('EOF', '', 1, 9),
        ])

    def test_crlf_inside_the_comment_matches_the_lf_position(self):
        self.assertEqual(tokens('a/*\r\n*/b'), [
            ('IDENT', 'a', 1, 1),
            ('COMMENT', '/*\r\n*/', 1, 2),
            ('IDENT', 'b', 2, 3),
            ('EOF', '', 2, 4),
        ])

    def test_stack_of_separators_then_a_line_comment(self):
        self.assertEqual(tokens('/*c*///t\nz'), [
            ('COMMENT', '/*c*/', 1, 1),
            ('COMMENT', '//t', 1, 6),
            ('IDENT', 'z', 2, 1),
            ('EOF', '', 2, 2),
        ])

    def test_bare_carriage_return_inside_the_comment_costs_one_column(self):
        # Only LF is a line break; a lone CR is an ordinary body unit, so the
        # closer still ends on line 1 and `b` lands at 1:7.
        self.assertEqual(tokens('a/*\r*/b'), [
            ('IDENT', 'a', 1, 1),
            ('COMMENT', '/*\r*/', 1, 2),
            ('IDENT', 'b', 1, 7),
            ('EOF', '', 1, 8),
        ])

    def test_crlf_then_astral_body_sums_both_widths(self):
        # `a`(2-2) opener(3-4) `b`(5) CRLF -> 2:1 `*`(2:1) astral(2:2-3)
        # closer(2:4-5), so `c` starts at 2:5.
        self.assertEqual(tokens('a/*b\r\n\U0001F600*/c'), [
            ('IDENT', 'a', 1, 1),
            ('COMMENT', '/*b\r\n\U0001F600*/', 1, 2),
            ('IDENT', 'c', 2, 5),
            ('EOF', '', 2, 6),
        ])

    def test_comment_only_of_newlines_counts_one_line_each(self):
        self.assertEqual(tokens('/*\n\n*/'), [
            ('COMMENT', '/*\n\n*/', 1, 1),
            ('EOF', '', 3, 3),
        ])

    def test_stacked_comments_each_restore_their_own_line_and_column(self):
        self.assertEqual(tokens('x/*c*/\n/*d*/\ny'), [
            ('IDENT', 'x', 1, 1),
            ('COMMENT', '/*c*/', 1, 2),
            ('COMMENT', '/*d*/', 2, 1),
            ('IDENT', 'y', 3, 1),
            ('EOF', '', 3, 2),
        ])


class UnterminatedCommentTests(unittest.TestCase):
    """An opener with no closer is the canonical L003 diagnostic at the opener."""

    def assert_unterminated(self, src, line, col):
        with self.assertRaises(DslSyntaxError) as ctx:
            lex(src)
        err = ctx.exception
        self.assertEqual(err.diagnostic['code'], 'L003')
        self.assertEqual((err.line, err.col), (line, col))
        self.assertEqual(err.message, f'Unterminated comment at line {line} col {col}')
        # The span covers the opener through end of source, in UTF-16 units.
        end_u16 = len(src.encode('utf-16-le')) // 2
        self.assertEqual(err.diagnostic['span'],
                         {'start': len(src[:src.index('/*')].encode('utf-16-le')) // 2,
                          'end': end_u16})

    def test_bare_opener_reports_at_the_opener(self):
        self.assert_unterminated('/*', 1, 1)

    def test_opener_with_a_single_star_or_slash_is_unterminated(self):
        for src in ('/**', '/*/', '/*x*'):
            with self.subTest(src=src):
                self.assert_unterminated(src, 1, 1)

    def test_unterminated_comment_after_tokens_reports_the_opener_column(self):
        self.assert_unterminated('a/*x', 1, 2)

    def test_unterminated_comment_spanning_a_newline_reports_the_opener(self):
        # The diagnostic is anchored at the opener (1:5), not at EOI.
        self.assert_unterminated('x b /*y\n z ', 1, 5)

    def test_astral_body_is_measured_in_utf16_units(self):
        self.assert_unterminated('a/*\U0001F600', 1, 2)

    def test_comment_body_is_not_a_string_so_a_quote_does_not_hide_the_closer(self):
        self.assertEqual(tokens('/*"*/x'), [
            ('COMMENT', '/*"*/', 1, 1),
            ('IDENT', 'x', 1, 6),
            ('EOF', '', 1, 7),
        ])

    def test_unterminated_comment_is_the_same_error_on_every_pass(self):
        # Deterministic: no state leaks between lexer calls.
        first = second = None
        try:
            lex('/*y')
        except DslSyntaxError as exc:
            first = (exc.diagnostic['code'], exc.line, exc.col, exc.diagnostic['span'])
        try:
            lex('/*y')
        except DslSyntaxError as exc:
            second = (exc.diagnostic['code'], exc.line, exc.col, exc.diagnostic['span'])
        self.assertEqual(first, second)
        self.assertEqual(first[0], 'L003')


class OutputRefRangeTests(unittest.TestCase):
    """The o0-o7 range check is unaffected by a comment on either side."""

    def test_comment_before_an_out_of_range_ref_reports_its_true_column(self):
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('/*c*/o9')
        err = ctx.exception
        self.assertEqual(err.diagnostic['code'], 'L004')
        self.assertEqual((err.line, err.col), (1, 6))
        self.assertIn("'o9'", err.message)

    def test_comment_between_two_refs_does_not_hide_the_second_check(self):
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('o0/*c*/o8')
        err = ctx.exception
        self.assertEqual(err.diagnostic['code'], 'L004')
        self.assertEqual((err.line, err.col), (1, 8))
        self.assertIn("'o8'", err.message)

    def test_in_range_refs_after_a_comment_still_lex(self):
        self.assertEqual(tokens('o0/*c*/o1'), [
            ('OUTPUT_REF', 'o0', 1, 1),
            ('COMMENT', '/*c*/', 1, 3),
            ('OUTPUT_REF', 'o1', 1, 8),
            ('EOF', '', 1, 10),
        ])


class CompileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def effect_keys(self, src):
        return [p.get('effectKey') for p in compile_graph(src, self.registry)['passes']]

    def test_comment_before_a_statement_changes_no_passes(self):
        plain = 'search synth\nnoise().write(o0)\n'
        expected = self.effect_keys(plain)
        self.assertEqual(expected, ['synth.noise', None])
        leading = 'search synth\n/*c*/noise().write(o0)\n'
        chained = 'search synth\nnoise()/*c*/.write(o0)\n'
        self.assertEqual(self.effect_keys(leading), expected)
        self.assertEqual(self.effect_keys(chained), expected)


if __name__ == '__main__':
    unittest.main()
