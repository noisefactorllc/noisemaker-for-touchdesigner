"""Caret alignment for the diagnostic error formatter (reference/01 §9).

Pins the pointer column of `error_formatter.format_dsl_error` on lines holding
leading/inline tabs and characters above the BMP, under LF and CRLF, against
the 1-based line/col the lexer reports. The lexer counts UTF-16 code units (a
tab is 1, an astral character is 2), while a rendered row holds one cell per
character, so the caret must land on the character at that column — exactly the
cell `error-formatter.js` reaches with `row.charAt(col-1)`. Non-vacuity: each
caret assertion fails if the formatter expanded tabs (caret too far right),
counted an astral character as one column (caret a cell short), or shifted the
gutter by one.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.error_formatter import (  # noqa: E402
    POINTER, extract_message, format_dsl_error, is_dsl_syntax_error, parse_location)
from noisemaker.compiler.lang.lexer import lex  # noqa: E402


def diagnose(src):
    try:
        lex(src)
    except DslSyntaxError as err:
        return err
    raise AssertionError('source did not fail to lex: %r' % (src,))


def caret_col(rendered):
    rows = [r for r in rendered.split('\n') if r.endswith(POINTER)]
    assert len(rows) == 1, rendered
    return rows[0].index(POINTER)


def _located(line, column):
    """A SyntaxError carrying only a location, for column sweeps without lexing."""
    return SyntaxError('boom at line %d col %d' % (line, column))


def _unit_columns(raw):
    """(column, index) for each character of `raw`, columns in UTF-16 units."""
    column = 1
    for index, ch in enumerate(raw):
        yield column, index
        column += 2 if ord(ch) > 0xFFFF else 1


LF_TAB = 'search synth\n\t@ noise()\n'
LF_TABS = 'let a = 1\n\t\t@ 2\n'
INLINE_TAB = 'search synth\nlet a = 1\nlet b =\t@ 2\n'
BAD_CRLF = LF_TABS.replace('\n', '\r\n')
# `"a😀"` is 6 UTF-16 code units (`"`, `a`, the two surrogates of U+1F600, `"`),
# then the tab is unit 6 and `@` is unit 7: the lexer's reported column.
NON_BMP_TAB = '"a\U0001F600"\t@\n'


class LexerPositionTests(unittest.TestCase):
    def test_leading_tab_puts_the_bad_char_at_column_two(self):
        err = diagnose(LF_TAB)
        self.assertEqual((err.line, err.col), (2, 2))
        self.assertEqual(err.diagnostic['location'], {'line': 2, 'column': 2})

    def test_two_leading_tabs_cost_two_columns(self):
        err = diagnose(LF_TABS)
        self.assertEqual((err.line, err.col), (2, 3))

    def test_inline_tab_counts_one_column(self):
        # `let b =` is 7 columns, the tab is column 8, `@` is column 9.
        err = diagnose(INLINE_TAB)
        self.assertEqual((err.line, err.col), (3, 9))

    def test_crlf_reports_the_same_line_and_column_as_lf(self):
        self.assertEqual((diagnose(BAD_CRLF).line, diagnose(BAD_CRLF).col),
                         (diagnose(LF_TABS).line, diagnose(LF_TABS).col))
        self.assertEqual((diagnose(BAD_CRLF).line, diagnose(BAD_CRLF).col), (2, 3))

    def test_eof_after_a_trailing_tab(self):
        lf = lex('let a = 1\n\t')[-1]
        crlf = lex('let a = 1\r\n\t')[-1]
        self.assertEqual((lf.type, lf.line, lf.col), ('EOF', 2, 2))
        self.assertEqual((crlf.type, crlf.line, crlf.col), ('EOF', 2, 2))
        self.assertEqual(lex('\t')[-1].col, 2)

    def test_non_bmp_counts_two_columns_then_the_tab_one(self):
        for eol in ('\n', '\r\n'):
            err = diagnose(NON_BMP_TAB.replace('\n', eol))
            self.assertEqual((err.line, err.col), (1, 7))


class CaretAlignmentTests(unittest.TestCase):
    def assert_caret_at_column(self, src, column):
        err = diagnose(src)
        rendered = format_dsl_error(src, err)
        self.assertEqual(err.col, column)
        self.assertEqual(rendered.split('\n')[1],
                         '  --> line %d, column %d' % (err.line, column))
        # Line numbers are one digit wide here, so the gutter is 1+3 spaces.
        self.assertEqual(caret_col(rendered), 4 + (column - 1), rendered)
        return rendered

    def test_leading_tab_caret_lands_under_the_char(self):
        rendered = self.assert_caret_at_column(LF_TAB, 2)
        self.assertIn('\n2 | \t@ noise()\n     ^-- error here\n', rendered)

    def test_two_leading_tabs_shift_the_caret_two_cells(self):
        rendered = self.assert_caret_at_column(LF_TABS, 3)
        self.assertIn('\n2 | \t\t@ 2\n      ^-- error here\n', rendered)

    def test_inline_tab_caret_is_not_a_tab_stop(self):
        # Code-unit offsets: `let b =` (7) + tab (1) puts `@` at col 9. The
        # assertion is a string-offset one: the row keeps a literal tab, so a
        # display that expands tabs draws it wider than the caret row. That is
        # the JS behaviour (reference/01 §1.2+§9: one tab = one column), not a
        # claim about a tab-stop rendering.
        rendered = self.assert_caret_at_column(INLINE_TAB, 9)
        self.assertIn('\n3 | let b =\t@ 2\n            ^-- error here\n', rendered)

    def test_crlf_caret_matches_the_lf_caret_column(self):
        lf = format_dsl_error(LF_TABS, diagnose(LF_TABS))
        crlf = format_dsl_error(BAD_CRLF, diagnose(BAD_CRLF))
        self.assertEqual(caret_col(crlf), caret_col(lf))
        self.assertEqual(caret_col(crlf), 6)

    def test_non_bmp_tab_caret_lands_under_the_char(self):
        # `"a😀"` covers units 1-5 and the tab unit 6, so `@` is column 7. One
        # caret cell per displayed character puts `^` on the row's 9th cell
        # (gutter 4 + 5 characters): under `@`, not past the end of the line.
        for eol in ('\n', '\r\n'):
            src = NON_BMP_TAB.replace('\n', eol)
            err = diagnose(src)
            rendered = format_dsl_error(src, err)
            self.assertEqual((err.line, err.col), (1, 7))
            self.assertEqual(rendered.split('\n')[1], '  --> line 1, column 7')
            row = [r for r in rendered.split('\n') if r.startswith('1 | ')][0]
            self.assertEqual(row, '1 | "a\U0001F600"\t@' + ('\r' if eol != '\n' else ''))
            self.assertEqual(caret_col(rendered), 9)
            self.assertEqual(row[caret_col(rendered)], '@')
            # Never a tab stop, and never a raw-unit offset that would float the
            # caret to or past the end of the row.
            self.assertNotIn('\t', [r for r in rendered.split('\n')
                                    if r.endswith(POINTER)][0])
            self.assertLess(caret_col(rendered), len(row))

    def test_non_bmp_without_a_tab_still_lands_on_the_char(self):
        # Astral characters alone: `"a😀"` is 5 units, `@` is column 6, the row
        # shows 8 cells before it.
        for eol in ('\n', '\r\n'):
            src = '"a\U0001F600"@' + eol
            err = diagnose(src)
            rendered = format_dsl_error(src, err)
            self.assertEqual(err.col, 6)
            self.assertEqual(caret_col(rendered), 4 + 4)
            row = [r for r in rendered.split('\n') if r.startswith('1 | ')][0]
            self.assertEqual(row[caret_col(rendered)], '@')

    def test_tabbed_error_line_keeps_its_text_verbatim(self):
        # No tab expansion in the displayed row either: the tab is one char.
        rendered = format_dsl_error(LF_TABS, diagnose(LF_TABS))
        self.assertIn('\t\t@ 2', rendered)
        self.assertNotIn('    @ 2', rendered)

    def test_two_digit_gutter_keeps_the_tab_at_one_cell(self):
        # Line 11 makes the number column two wide, so the gutter is 2+3 spaces.
        src = ''.join('let v%d = %d\n' % (i, i) for i in range(1, 11)) + '\t@ 1\n'
        err = diagnose(src)
        self.assertEqual((err.line, err.col), (11, 2))
        rendered = format_dsl_error(src, err)
        self.assertIn('\n11 | \t@ 1\n', rendered)
        self.assertEqual(caret_col(rendered), 5 + (2 - 1))


class EdgeTests(unittest.TestCase):
    def test_location_parsing_is_one_based_and_optional_column_word(self):
        self.assertEqual(parse_location('boom at line 3 col 7'), (3, 7))
        self.assertEqual(parse_location('boom at line 3 column 7'), (3, 7))
        self.assertIsNone(parse_location('boom'))

    def test_extract_message(self):
        self.assertEqual(extract_message('boom at line 3 col 7'), 'boom')
        self.assertEqual(extract_message('boom'), 'boom')

    def test_predicate_requires_a_syntax_error_type(self):
        # reference/01 §9: `error instanceof SyntaxError && parseLocation(msg)!==null`.
        err = diagnose(LF_TAB)
        self.assertTrue(is_dsl_syntax_error(err))
        self.assertTrue(is_dsl_syntax_error(SyntaxError('boom at line 1 col 2')))
        self.assertFalse(is_dsl_syntax_error(SyntaxError('boom')))
        # A location in the text is not enough: the type gate comes first.
        self.assertFalse(is_dsl_syntax_error(ValueError('x at line 2 col 3')))
        self.assertFalse(is_dsl_syntax_error('boom at line 1 col 1'))

    def test_malformed_error_without_a_location_is_rejected(self):
        with self.assertRaises(ValueError):
            format_dsl_error('a\nb', 'boom')

    def test_column_past_the_end_still_offsets_from_the_gutter(self):
        # A stale over-wide column must not be clamped or shift the gutter.
        rendered = format_dsl_error('a\nb', 'boom at line 2 col 9')
        self.assertIn('\n2 | b\n', rendered)
        self.assertEqual(caret_col(rendered), 4 + 8)

    def test_error_line_past_the_end_does_not_draw_a_caret_row(self):
        # An out-of-bounds location (stale error) must not invent a source row.
        rendered = format_dsl_error('a\nb', 'boom at line 9 col 2')
        self.assertNotIn(POINTER, rendered)
        self.assertIn('  --> line 9, column 2', rendered)

    def test_context_window_is_clamped_to_the_source(self):
        rendered = format_dsl_error(LF_TAB, diagnose(LF_TAB))
        rows = rendered.split('\n')
        self.assertEqual([r.split(' | ')[0] for r in rows if ' | ' in r],
                         ['1', '2', '3'])
        self.assertTrue(rows[-1].startswith('4 | ') is False)

    def test_column_one_caret_sits_at_the_first_source_cell(self):
        src = '@ noise()\n'
        self.assertIn('\n1 | @ noise()\n    ^-- error here\n',
                      format_dsl_error(src, diagnose(src)))

    def test_crlf_error_line_carriage_return_does_not_shift_the_caret(self):
        # The trailing `\r` of the error line sits past the caret column: with or
        # without a final newline the caret stays at gutter + (col-1).
        for src in ('let a = 1\r\n\t@ 2\r\n', 'let a = 1\r\n\t@ 2'):
            err = diagnose(src)
            rendered = format_dsl_error(src, err)
            self.assertEqual((err.line, err.col), (2, 2))
            self.assertEqual(caret_col(rendered), 4 + 1)
            self.assertIn('2 | \t@ 2', rendered)

    def test_crlf_display_row_keeps_its_carriage_return(self):
        # JS split('\n') leaves the '\r'; the caret column must not move for it.
        rendered = format_dsl_error(BAD_CRLF, diagnose(BAD_CRLF))
        self.assertIn('let a = 1\r', rendered)

    def test_every_tabbed_column_lands_on_its_own_character(self):
        # Exhaustive sweep: for each character of tabbed rows, the cell under the
        # caret is that character. A tab-stop renderer or an off-by-one gutter
        # fails on the tab columns specifically.
        for body in ('\t@a\n\t@b\n', 'x\t@y\nqq\t@z\n', '\t\t\t@\n', 'a\tb\tc\t@\n'):
            for eol in ('\n', '\r\n'):
                src = body.replace('\n', eol)
                raw = src.split('\n')[0]
                first = [r for r in format_dsl_error(src, _located(1, 1)).split('\n')
                         if r.startswith('1 | ')][0]
                gutter = first.index(' | ') + 3
                for column, index in _unit_columns(raw):
                    rendered = format_dsl_error(src, _located(1, column))
                    prow = [r for r in rendered.split('\n') if r.endswith(POINTER)][0]
                    self.assertEqual(first[gutter + index], raw[index])
                    self.assertEqual(prow.index(POINTER), gutter + index,
                                     (eol, column, repr(body)))

    def test_every_non_bmp_column_lands_on_its_own_character(self):
        # Astral characters cost two lexer columns but one row cell: sweeping
        # both the first and second column of each pair must not move the caret.
        for body in ('"a\U0001F600"\t@\n', '\U0001F600\U0001F600@\n',
                     'x\U0001F600y\t@\n'):
            for eol in ('\n', '\r\n'):
                src = body.replace('\n', eol)
                raw = src.split('\n')[0]
                first = [r for r in format_dsl_error(src, _located(1, 1)).split('\n')
                         if r.startswith('1 | ')][0]
                gutter = first.index(' | ') + 3
                for column, index in _unit_columns(raw):
                    rendered = format_dsl_error(src, _located(1, column))
                    prow = [r for r in rendered.split('\n') if r.endswith(POINTER)][0]
                    self.assertEqual(prow.index(POINTER), gutter + index,
                                     (eol, column, repr(body)))
                    self.assertEqual(first[gutter + index], raw[index])


class LeadingBomTests(unittest.TestCase):
    """A dropped BOM must not shift the caret: the lexer never counts it."""

    def test_bom_before_a_tabbed_line_does_not_shift_the_caret(self):
        for eol in ('\n', '\r\n'):
            plain = '\t@ x' + eol
            bom = '\ufeff' + plain
            self.assertEqual((diagnose(bom).line, diagnose(bom).col),
                             (diagnose(plain).line, diagnose(plain).col))
            rendered = format_dsl_error(bom, diagnose(bom))
            self.assertNotIn('\ufeff', rendered)
            self.assertEqual(caret_col(rendered), caret_col(format_dsl_error(plain, diagnose(plain))))
            self.assertEqual(caret_col(rendered), 4 + 1)

    def test_bom_with_an_inline_tab_keeps_the_reported_column(self):
        src = '\ufeffnoise(1,\t@)\n'
        err = diagnose(src)
        rendered = format_dsl_error(src, err)
        self.assertEqual((err.line, err.col), (1, 10))
        self.assertEqual(caret_col(rendered), 4 + (err.col - 1))
        row = [r for r in rendered.split('\n') if r.startswith('1 | ')][0]
        self.assertEqual(row[caret_col(rendered)], '@')


class NonBmpBomTests(unittest.TestCase):
    """A dropped BOM must not shift a caret on an astral, tabbed line either."""

    def test_bom_before_astral_and_tab_does_not_shift_the_caret(self):
        for eol in ('\n', '\r\n'):
            plain = NON_BMP_TAB.replace('\n', eol)
            bom = '\ufeff' + plain
            err = diagnose(bom)
            self.assertEqual((err.line, err.col), (1, 7))
            rendered = format_dsl_error(bom, err)
            self.assertNotIn('\ufeff', rendered)
            self.assertEqual(caret_col(rendered), caret_col(format_dsl_error(plain, err)))
            self.assertEqual(caret_col(rendered), 9)


class ParserPositionTests(unittest.TestCase):
    """Parser-raised diagnostics, not just lexer ones, on tabbed LF/CRLF lines."""

    def test_parser_error_after_tabs_points_at_the_reported_token(self):
        from noisemaker.compiler import compile_dsl

        for eol in ('\n', '\r\n'):
            src = ('search synth' + eol + 'let a = 1' + eol + '\t\twrite o0' + eol)
            with self.assertRaises(DslSyntaxError) as cm:
                compile_dsl(src)
            err = cm.exception
            self.assertEqual((err.line, err.col), (3, 3))
            rendered = format_dsl_error(src, err)
            self.assertEqual(caret_col(rendered), 4 + 2)
            self.assertIn('3 | \t\twrite o0', rendered)

    def test_eof_after_a_tabbed_open_call_keeps_the_caret_on_column_one(self):
        from noisemaker.compiler import compile_dsl

        for eol in ('\n', '\r\n'):
            src = 'search synth' + eol + '\tnoise(1,' + eol + '\t\t' + eol
            with self.assertRaises(DslSyntaxError) as cm:
                compile_dsl(src)
            err = cm.exception
            self.assertEqual((err.line, err.col), (4, 1))
            # Line 4 is the empty tail after the final newline: the caret sits on
            # the gutter's first source cell, not one tab to the right.
            rendered = format_dsl_error(src, err)
            self.assertIn('4 | \n', rendered)
            self.assertEqual(caret_col(rendered), 4)


class LiveDiagnosticPathTests(unittest.TestCase):
    """The formatter runs on the error `nm.set_dsl` actually raises."""

    def _renderer(self):
        from noisemaker.runtime.nm_renderer import NMRenderer
        renderer = NMRenderer.__new__(NMRenderer)
        renderer.set_graph_dict = lambda graph: graph
        return renderer

    def test_set_dsl_raises_the_formatted_tabbed_crlf_error(self):
        # `set_dsl` keeps its plain raise (no print side effect); the formatted
        # display is built from the source it was handed, so a caller that
        # chooses to show it gets aligned carets on tabbed CRLF lines.
        import contextlib
        import io

        renderer = self._renderer()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), self.assertRaises(DslSyntaxError) as cm:
            renderer.set_dsl(BAD_CRLF)
        err = cm.exception
        self.assertEqual(buf.getvalue(), '')  # no stdout side effect
        self.assertEqual((err.line, err.col), (2, 3))
        formatted = format_dsl_error(BAD_CRLF, err)
        self.assertIn('\n2 | \t\t@ 2\r\n      ^-- error here\n', formatted)
        self.assertEqual(caret_col(formatted), 6)

    def test_set_dsl_leaves_a_valid_program_unformatted(self):
        renderer = self._renderer()
        graph = renderer.set_dsl('search synth\nnoise().write(o0)\n')
        self.assertIsInstance(graph, dict)


if __name__ == '__main__':
    unittest.main()
