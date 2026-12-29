"""DSL line-break and diagnostic-position semantics (2.x lexer).

Pins the port lexer to noisemaker 2.x (shaders/src/lang/lexer.js; upstream
test_diagnostic_locations.js:10-11, f03c7769): only U+000A advances the line.
`\r` is ordinary whitespace that advances the column by one, so a CRLF pair
reports the same 1-based line as a bare LF and never skips a line; a lone CR
does NOT start a line (`lex("a\rb")` puts `b` at 1:3, not 2:1). `//` and `/* */`
comments absorb every character up to LF, CR included, so they never split a
line either. reference/01 §1.4 rules 1-3 and 15 record the same rule.

Non-vacuity: each expectation carries a value that would change if the lexer
gained a CR-only line break (a different line/col, a different diagnostic
location, or a different comment lexeme), and the CRLF graph/comment tests are
paired with the LF source so a both-sides regression cannot pass silently.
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


SEARCH = 'search synth, filter, render\n'
BODY = (SEARCH
        + '// lead comment\n'
          'let scale = 0.5\n'
          'noise(scaleX: 3).blur(radiusX: 2).write(o0)\n')

# `@` matches no lexer rule: line 3 below in both spellings (1-based).
BAD_LF = 'search synth\nlet a = 1\n@ noise()\n'
BAD_CRLF = BAD_LF.replace('\n', '\r\n')


def positions(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def idents(src):
    return [(t.lexeme, t.line, t.col) for t in lex(src) if t.type == 'IDENT']


class LineBreakTests(unittest.TestCase):
    def test_lf_advances_line_and_resets_column(self):
        self.assertEqual(idents('a\nb'),
                         [('a', 1, 1), ('b', 2, 1)])

    def test_cr_is_one_column_and_does_not_advance_line(self):
        # The parity anchor: CR alone is not a line break.
        self.assertEqual(idents('a\rb'),
                         [('a', 1, 1), ('b', 1, 3)])

    def test_lone_cr_alone_is_whitespace_at_the_end_of_source(self):
        self.assertEqual(positions('a\r'),
                         [('IDENT', 'a', 1, 1), ('EOF', '', 1, 3)])

    def test_crlf_advances_exactly_one_line(self):
        # A CR-only break would put `b` on line 3; a CRLF read as two breaks
        # would too, so both the CR and the LF interpretations are excluded.
        self.assertEqual(idents('a\r\nb'),
                         [('a', 1, 1), ('b', 2, 1)])

    def test_repeated_crlf_matches_repeated_lf_line_for_line(self):
        lf = 'a\nb\n\nc'
        crlf = lf.replace('\n', '\r\n')
        self.assertEqual(idents(crlf),
                         [('a', 1, 1), ('b', 2, 1), ('c', 4, 1)])
        self.assertEqual(idents(crlf), idents(lf))

    def test_crlf_source_tokens_match_lf_source_tokens_including_eof(self):
        lf = positions('let x = 1\nlet y = 2\n')
        self.assertEqual(positions('let x = 1\r\nlet y = 2\r\n'), lf)
        self.assertEqual(lf[-1], ('EOF', '', 3, 1))


class CommentTests(unittest.TestCase):
    def test_line_comment_consumes_cr_and_stops_at_lf(self):
        # CRLF spools into the comment lexeme; the comment still owns one line
        # and the next token lands on line 2 (a CR-only break would say 3).
        self.assertEqual(positions('a\r\n//c\r\nz'), [
            ('IDENT', 'a', 1, 1),
            ('COMMENT', '//c\r', 2, 1),
            ('IDENT', 'z', 3, 1),
            ('EOF', '', 3, 2),
        ])

    def test_line_comment_keeps_a_lone_cr_inside_the_comment(self):
        # `//` runs to LF, so the CR after `c` does not end the comment.
        self.assertEqual(positions('a //c\rb\nz'), [
            ('IDENT', 'a', 1, 1),
            ('COMMENT', '//c\rb', 1, 3),
            ('IDENT', 'z', 2, 1),
            ('EOF', '', 2, 2),
        ])

    def test_block_comment_tracks_lf_only_and_crlf_matches_lf(self):
        lf = positions('/*a\nb*/z')
        crlf = positions('/*a\r\nb*/z')
        self.assertEqual(lf, [
            ('COMMENT', '/*a\nb*/', 1, 1),
            ('IDENT', 'z', 2, 4),
            ('EOF', '', 2, 5),
        ])
        # `\r` inside the block comment costs one column and no line, so the
        # closing `*/` and the following token shift one column right.
        self.assertEqual(crlf, [
            ('COMMENT', '/*a\r\nb*/', 1, 1),
            ('IDENT', 'z', 2, 4),
            ('EOF', '', 2, 5),
        ])


class DiagnosticLocationTests(unittest.TestCase):
    def location(self, src):
        with self.assertRaises(DslSyntaxError) as caught:
            lex(src)
        err = caught.exception
        diag = err.diagnostic
        self.assertEqual(diag['location']['line'], err.line)
        self.assertEqual(diag['location']['column'], err.col)
        self.assertEqual(diag['span']['start'], src.index('@'))
        return (err.line, err.col)

    def test_lf_diagnostic_uses_one_based_line(self):
        self.assertEqual(self.location(BAD_LF), (3, 1))

    def test_crlf_diagnostic_reports_the_same_line_as_lf(self):
        self.assertEqual(self.location(BAD_CRLF), (3, 1))

    def test_diagnostic_column_after_crlf_mid_line(self):
        self.assertEqual(self.location('let a = 1\r\nlet b = @ 2\r\n'), (2, 9))

    def test_cr_only_does_not_advance_the_diagnostic_line(self):
        # `@` sits on the same logical line: column 1 for `let`, +4 for `b`,
        # and the lone CR is one more column.
        self.assertEqual(self.location('let a\r@ 2'), (1, 7))

    def test_lone_cr_inside_a_token_run_does_not_split_the_line(self):
        self.assertEqual(self.location('\r\r@'), (1, 3))

    def test_unterminated_string_after_crlf_keeps_the_string_line(self):
        with self.assertRaises(DslSyntaxError) as caught:
            lex('let s = 1\r\nlet t = "abc\r\n')
        self.assertEqual(caught.exception.line, 2)
        self.assertEqual(caught.exception.col, 9)

    def test_comment_then_crlf_does_not_offset_the_diagnostic_line(self):
        self.assertEqual(self.location('// c\r\n// c\r\n@'), (3, 1))


class EscapedLineBreakTests(unittest.TestCase):
    def test_backslash_crlf_continues_a_single_quoted_string(self):
        # `\`+CRLF is one escaped line break (three characters consumed), so the
        # line advances once and `+ 1` follows on line 2, `z` on line 3.
        self.assertEqual(positions('let s = "x\\\r\ny" + 1\nz'), [
            ('LET', 'let', 1, 1),
            ('IDENT', 's', 1, 5),
            ('EQUAL', '=', 1, 7),
            ('STRING', 'x\\\r\ny', 1, 9),
            ('PLUS', '+', 2, 4),
            ('NUMBER', '1', 2, 6),
            ('IDENT', 'z', 3, 1),
            ('EOF', '', 3, 2),
        ])

    def test_bare_cr_terminates_a_single_quoted_string(self):
        with self.assertRaises(DslSyntaxError) as caught:
            lex('let s = "x\ry"\nz')
        self.assertEqual((caught.exception.line, caught.exception.col), (1, 9))

    def test_backslash_lf_continuation_keeps_the_next_token_on_its_line(self):
        # A supported continuation must not corrupt the following positions:
        # the escaped LF advances the line once, so `+ 1` is on line 2.
        self.assertEqual(positions('let s = "x\\\ny" + 1\nz'), [
            ('LET', 'let', 1, 1),
            ('IDENT', 's', 1, 5),
            ('EQUAL', '=', 1, 7),
            ('STRING', 'x\\\ny', 1, 9),
            ('PLUS', '+', 2, 4),
            ('NUMBER', '1', 2, 6),
            ('IDENT', 'z', 3, 1),
            ('EOF', '', 3, 2),
        ])

    def test_triple_quoted_string_tracks_lf_and_crlf_alike(self):
        lf = positions('"""a\nb"""z')
        self.assertEqual(lf, [
            ('STRING', 'a\nb', 1, 1),
            ('IDENT', 'z', 2, 5),
            ('EOF', '', 2, 6),
        ])
        self.assertEqual(positions('"""a\r\nb"""z'), [
            ('STRING', 'a\r\nb', 1, 1),
            ('IDENT', 'z', 2, 5),
            ('EOF', '', 2, 6),
        ])

    def test_triple_quoted_string_keeps_a_lone_cr_on_one_line(self):
        self.assertEqual(positions('"""a\rb"""z'), [
            ('STRING', 'a\rb', 1, 1),
            ('IDENT', 'z', 1, 10),
            ('EOF', '', 1, 11),
        ])


class CrlfCompileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def test_crlf_program_compiles_to_the_lf_pass_list(self):
        lf = compile_graph(BODY, self.registry)
        crlf = compile_graph(BODY.replace('\n', '\r\n'), self.registry)
        lf_keys = [p.get('effectKey') for p in lf['passes']]
        self.assertEqual(lf_keys, ['synth.noise', 'filter.blur', 'filter.blur', None])
        self.assertEqual([p.get('effectKey') for p in crlf['passes']], lf_keys)
        self.assertEqual([p['uniforms'] for p in crlf['passes']],
                         [p['uniforms'] for p in lf['passes']])


if __name__ == '__main__':
    unittest.main()
