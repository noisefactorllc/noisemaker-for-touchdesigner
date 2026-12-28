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
