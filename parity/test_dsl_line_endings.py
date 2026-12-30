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


def fail_at(src):
    """The DslSyntaxError `src` raises, for the diagnostic-path tests below."""
    try:
        lex(src)
    except DslSyntaxError as exc:
        return exc
    raise AssertionError('expected DslSyntaxError from %r' % (src,))


def geometric_location(src, offset):
    """1-based (line, col) of Python index `offset`, derived from the rule.

    Walks the source with the pinned semantics instead of hand-counting: a
    leading BOM costs nothing, only LF breaks a line, and a column is one UTF-16
    code unit (so an astral char is two). Used to check that the lexer's own
    line/col counter and its span index agree, rather than to restate what it
    printed.
    """
    off = 1 if src.startswith('\ufeff') else 0
    line, col = 1, 1
    for ch in src[off:offset]:
        if ch == '\n':
            line, col = line + 1, 1
        else:
            col += 2 if ord(ch) > 0xFFFF else 1
    return (line, col)


def index_of_u16(src, offset):
    """Python index of UTF-16 code-unit `offset` (`span` offsets are code units)."""
    seen = 0
    for i, ch in enumerate(src):
        if seen >= offset:
            return i
        seen += 2 if ord(ch) > 0xFFFF else 1
    return len(src)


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


class CrUnicodeBoundaryTests(unittest.TestCase):
    """Byte/char boundaries the pinned rules imply but the suite never pinned."""

    def test_tab_is_one_column_and_still_does_not_break(self):
        # Tabs are one unit (not 4/8), and a tab before CRLF must not be read as
        # a second break: `b` is line 2 col 1, EOF col 2.
        self.assertEqual(positions('a\tb'), [
            ('IDENT', 'a', 1, 1), ('IDENT', 'b', 1, 3), ('EOF', '', 1, 4)])
        self.assertEqual(positions('a\t\r\nb'), [
            ('IDENT', 'a', 1, 1), ('IDENT', 'b', 2, 1), ('EOF', '', 2, 2)])

    def test_crlf_after_a_multibyte_astral_keeps_columns_wide(self):
        # The astral char is 2 UTF-16 units, so `@` after the CRLF is at 2:1
        # and the *span* is 2 units wide, not 1 (index vs code-unit split).
        err = fail_at('\U0001F600\r\n@')
        self.assertEqual((err.line, err.col), (1, 1))
        self.assertEqual(err.diagnostic['span'], {'start': 0, 'end': 2})
        err = fail_at('"\U0001F600"\r\n@')
        self.assertEqual((err.line, err.col), (2, 1))
        self.assertEqual(err.diagnostic['span'], {'start': 6, 'end': 7})

    def test_bare_cr_at_the_very_end_is_not_a_line(self):
        # A trailing CR only widens the column; a trailing CRLF breaks the line.
        self.assertEqual(positions('//c\r'), [
            ('COMMENT', '//c\r', 1, 1), ('EOF', '', 1, 5)])
        self.assertEqual(positions('\r\n'), [('EOF', '', 2, 1)])
        self.assertEqual(positions('\r'), [('EOF', '', 1, 2)])


class TripleQuoteBoundaryTests(unittest.TestCase):
    def test_empty_last_content_line_places_the_closer_on_the_next_line(self):
        # `"""a\n"""` has an empty final content line: the closer opens line 2,
        # so `z` is at 2:4, not 1:something. CRLF must agree exactly.
        lf = [('STRING', 'a\n', 1, 1), ('IDENT', 'z', 2, 4), ('EOF', '', 2, 5)]
        self.assertEqual(positions('"""a\n"""z'), lf)
        self.assertEqual(positions('"""a\r\n"""z'),
                         [('STRING', 'a\r\n', 1, 1), ('IDENT', 'z', 2, 4),
                          ('EOF', '', 2, 5)])
        self.assertEqual(positions('"""a\n\n"""z')[1], ('IDENT', 'z', 3, 4))

    def test_trailing_cr_in_the_last_content_line_costs_one_unit(self):
        # Content ending in a CR before the closer keeps the CR in the lexeme
        # and shifts the next token one unit right, in both spellings.
        self.assertEqual(positions('"""a\nb\r"""z'), [
            ('STRING', 'a\nb\r', 1, 1), ('IDENT', 'z', 2, 6),
            ('EOF', '', 2, 7)])
        self.assertEqual(positions('"""a\r\nb\r"""z'),
                         [('STRING', 'a\r\nb\r', 1, 1), ('IDENT', 'z', 2, 6),
                          ('EOF', '', 2, 7)])

    def test_unterminated_triple_quote_span_covers_the_whole_source(self):
        err = fail_at('"""a')
        self.assertEqual(err.diagnostic['code'], 'L002')
        self.assertEqual(err.diagnostic['span'], {'start': 0, 'end': 4})
        # The CR of a CRLF makes the span one unit longer, same location.
        for src in ('x\n"""a\nb', 'x\r\n"""a\r\nb'):
            err = fail_at(src)
            self.assertEqual((err.line, err.col), (2, 1), src)
            # An unterminated string spans from its quote to the end of input.
            self.assertEqual(err.diagnostic['span'],
                             {'start': src.index('"""'), 'end': len(src)}, src)


class DiagnosticPathTests(unittest.TestCase):
    """L003/L004/L005 and the geo-BOM path recording no line at all."""

    def test_unterminated_block_comment_reports_its_own_start(self):
        # L003 points at the `/*`, not at EOF: line 2 here, and the CRLF
        # spelling shifts only the span offsets.
        for src, span in (('x\n/*a\nb', {'start': 2, 'end': 7}),
                          ('x\r\n/*a\r\nb', {'start': 3, 'end': 9})):
            err = fail_at(src)
            self.assertEqual(err.diagnostic['code'], 'L003', src)
            self.assertEqual((err.line, err.col), (2, 1), src)
            self.assertEqual(err.diagnostic['span'], span, src)
        # A lone CR never splits the comment, so it stays a 1:1 diagnostic.
        err = fail_at('/*a\rb')
        self.assertEqual((err.line, err.col), (1, 1))
        self.assertEqual(err.diagnostic['span'], {'start': 0, 'end': 5})

    def test_out_of_range_output_ref_after_bare_cr_vs_crlf(self):
        # L004 uses the ref token's own start: col 4 after a bare CR (same
        # logical line), 2:1 after the CRLF that really breaks.
        err = fail_at('o0\ro9')
        self.assertEqual(err.diagnostic['code'], 'L004')
        self.assertEqual((err.line, err.col), (1, 4))
        self.assertEqual(err.diagnostic['span'], {'start': 3, 'end': 5})
        err = fail_at('o0\r\no9')
        self.assertEqual((err.line, err.col), (2, 1))
        self.assertEqual(err.diagnostic['span'], {'start': 4, 'end': 6})

    def test_malformed_exponent_span_ignores_the_trailing_break(self):
        # The trailing CR of a CRLF is outside the literal, so both spellings
        # report the same 3-char span and the same location.
        for src in ('let a = 1e+\n', 'let a = 1e+\r\n'):
            err = fail_at(src)
            self.assertEqual(err.diagnostic['code'], 'L005', src)
            self.assertEqual((err.line, err.col), (1, 9), src)
            self.assertEqual(err.diagnostic['span'], {'start': 8, 'end': 11}, src)

    def test_every_lexer_diagnostic_location_agrees_with_its_span_index(self):
        # Cross-check the two independent conventions on one source each: the
        # span offset is in UTF-16 code units, so it is mapped back to an index
        # before the geometric walk. A disagreeing pair is the bug to report,
        # so nothing here is hand-typed.
        for src in ('@', 'a\ufeff', '\ufeff@', 'o0\ro9', 'o0\r\no9',
                    'let a = 1e+\r\n', 'x\r\n/*a\r\nb', 'x\r\n"""a\r\nb',
                    'let s = "abc\r\n', '()\r\n=> 1', '(a\r\n) => 1',
                    'a\t\ufeff', '"\U0001F600"\r\n@', '\U0001F600\r\n@'):
            err = fail_at(src)
            start = err.diagnostic['span']['start']
            self.assertEqual((err.line, err.col),
                             geometric_location(src, index_of_u16(src, start)),
                             (src, err.diagnostic))


class BomBoundaryTests(unittest.TestCase):
    def test_leading_bom_leaves_the_first_diagnostic_at_line_one(self):
        # The BOM is dropped before position tracking, so a bad char right
        # after it is 1:1 while its span still starts at index 1.
        err = fail_at('\ufeff@')
        self.assertEqual(err.diagnostic['code'], 'L001')
        self.assertEqual((err.line, err.col), (1, 1))
        self.assertEqual(err.diagnostic['span'], {'start': 1, 'end': 2})
        # BOM then CRLF: the CR is whitespace and the LF breaks, so `@` is 2:1.
        err = fail_at('\ufeff\r\n@')
        self.assertEqual((err.line, err.col), (2, 1))
        self.assertEqual(err.diagnostic['span'], {'start': 3, 'end': 4})

    def test_bom_before_an_unterminated_comment_does_not_shift_the_line(self):
        err = fail_at('\ufeff\r\n/*')
        self.assertEqual(err.diagnostic['code'], 'L003')
        self.assertEqual((err.line, err.col), (2, 1))
        self.assertEqual(err.diagnostic['span'], {'start': 3, 'end': 5})

    def test_interior_bom_is_a_column_not_a_line(self):
        err = fail_at('a\t\ufeff')
        self.assertEqual((err.line, err.col), (1, 3))
        self.assertEqual(err.diagnostic['span'], {'start': 2, 'end': 3})


if __name__ == '__main__':
    unittest.main()
