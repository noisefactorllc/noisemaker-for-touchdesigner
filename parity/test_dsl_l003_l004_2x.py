"""L003 (unterminated block comment) and L004 (out-of-range output ref) contract.

Pins the 2.x lexer (reference/01 §1.4 rules 3 and 4) to:

  1. `/* ... */` advances line/col across a multi-line body, so the token after
     the comment starts on the right line and column.
  2. An unclosed `/*` fails with L003 (stage `lexer`, severity `error`) located
     at the opener, with the span running from the opener to EOF in UTF-16
     units, and the message naming the opener line/col (never EOF's).
  3. `o0`..`o7` are OUTPUT_REF; `o8`, `o9`, `o10`, `o99` raise L004 at the
     reference with the range in the message.
  4. Boundaries: `o8x` / `o10_foo` are IDENT (no L004), and a member segment
     after `.` is not range-checked — including when comments intervene
     between the dot and the ref (`foo./*c*/o8`), which must be skipped.

Non-vacuity: every L003 case is re-lexed with `*/` appended; every L004 case is
re-lexed with the same shape at an in-range index (`o7`); the comment-skipping
member cases re-raise L004 when the dot is removed.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402


def tokens(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def u16(text):
    return len(text.encode('utf-16-le')) // 2


def l004(src):
    with raises(src) as exc:
        lex(src)
    return exc.diagnostic


class raises(object):
    """Minimal assertRaises-style helper usable outside a TestCase."""

    def __init__(self, src):
        self.src = src
        self.diagnostic = None

    def __enter__(self):
        return self

    def __exit__(self, kind, exc, tb):
        if exc is None:
            return False
        if not isinstance(exc, DslSyntaxError):
            return False
        self.diagnostic = exc.diagnostic
        return True


class BlockCommentPositionTests(unittest.TestCase):
    def test_multi_line_comment_advances_line_and_column(self):
        self.assertEqual(tokens('/* a\nb */ x'), [
            ('COMMENT', '/* a\nb */', 1, 1),
            ('IDENT', 'x', 2, 6),
            ('EOF', '', 2, 7),
        ])

    def test_token_after_multi_line_comment_keeps_its_own_column(self):
        self.assertEqual(tokens('x = 1/*c\nd*/+2'), [
            ('IDENT', 'x', 1, 1),
            ('EQUAL', '=', 1, 3),
            ('NUMBER', '1', 1, 5),
            ('COMMENT', '/*c\nd*/', 1, 6),
            ('PLUS', '+', 2, 4),
            ('NUMBER', '2', 2, 5),
            ('EOF', '', 2, 6),
        ])

    def test_line_count_matches_comment_newlines(self):
        # Two newlines inside the comment, so the next token is on line 3.
        self.assertEqual(tokens('/*a\n\nb*/q')[-2:],
                         [('IDENT', 'q', 3, 4), ('EOF', '', 3, 5)])


class UnterminatedCommentTests(unittest.TestCase):
    def assert_l003(self, src, line, col, after=0):
        opener = src.index('/*', after)
        with raises(src) as exc:
            lex(src)
        diag = exc.diagnostic
        self.assertEqual(diag['code'], 'L003')
        self.assertEqual(diag['stage'], 'lexer')
        self.assertEqual(diag['severity'], 'error')
        self.assertEqual(diag['message'],
                         f"Unterminated comment at line {line} col {col}")
        self.assertEqual(diag['location'], {'line': line, 'column': col})
        self.assertEqual(diag['span'],
                         {'start': u16(src[:opener]), 'end': u16(src)})
        # Non-vacuity: closing that comment must lex and yield the COMMENT token.
        closed = [t for t in tokens(src + '*/') if t[0] == 'COMMENT']
        self.assertEqual(closed[-1], ('COMMENT', src[opener:] + '*/', line, col))

    def test_single_line_unterminated_reports_the_opener(self):
        self.assert_l003('x /* unclosed', 1, 3)

    def test_multi_line_unterminated_stays_on_the_opener_line(self):
        diag_src = '/* first\nsecond\nthird'
        self.assert_l003(diag_src, 1, 1)
        with raises(diag_src) as exc:
            lex(diag_src)
        # EOF is at 3:6; the diagnostic must not report it.
        self.assertNotEqual(exc.diagnostic['location'], {'line': 3, 'column': 6})
        self.assertEqual(exc.diagnostic['span']['end'], u16(diag_src))

    def test_opener_after_a_closed_comment(self):
        self.assert_l003('/*a*/ /*b\nc', 1, 7, after=5)

    def test_opener_after_a_token_on_a_later_line(self):
        self.assert_l003('a\nbb /* open', 2, 4)


class OutputRefRangeTests(unittest.TestCase):
    def test_in_range_output_refs_lex_as_output_ref(self):
        for d in range(8):
            with self.subTest(o=d):
                self.assertEqual(tokens(f'o{d}'),
                                 [('OUTPUT_REF', f'o{d}', 1, 1), ('EOF', '', 1, 3)])

    def test_out_of_range_output_refs_raise_l004(self):
        for src in ('o8', 'o9', 'o10', 'o99'):
            with self.subTest(src=src):
                diag = l004(src)
                self.assertEqual(diag['code'], 'L004')
                self.assertEqual(diag['stage'], 'lexer')
                self.assertEqual(diag['severity'], 'error')
                self.assertEqual(diag['location'], {'line': 1, 'column': 1})
                self.assertEqual(diag['span'], {'start': 0, 'end': len(src)})
                self.assertEqual(
                    diag['message'],
                    f"Output surface reference '{src}' is out of range; "
                    f"expected o0-o7 at line 1 col 1")

    def test_l004_reports_the_reference_position_inside_source(self):
        diag = l004('solid().write(o8)')
        self.assertEqual(diag['code'], 'L004')
        self.assertEqual(diag['location'], {'line': 1, 'column': 15})
        self.assertEqual(diag['span'], {'start': 14, 'end': 16})
        self.assertEqual([t for t in tokens('solid().write(o7)')
                          if t[0] == 'OUTPUT_REF'],
                         [('OUTPUT_REF', 'o7', 1, 15)])

    def test_l004_on_a_later_line(self):
        diag = l004('a\nb o10')
        self.assertEqual(diag['code'], 'L004')
        self.assertEqual(diag['location'], {'line': 2, 'column': 3})


class OutputRefBoundaryTests(unittest.TestCase):
    def test_identifier_continuing_names_are_ident(self):
        for src in ('o8x', 'o10_foo', 'o9z', 'o99_'):
            with self.subTest(src=src):
                self.assertEqual(tokens(src), [('IDENT', src, 1, 1),
                                               ('EOF', '', 1, 1 + len(src))])

    def test_member_segment_after_dot_is_not_range_checked(self):
        self.assertEqual(tokens('foo.o8'), [
            ('IDENT', 'foo', 1, 1),
            ('DOT', '.', 1, 4),
            ('OUTPUT_REF', 'o8', 1, 5),
            ('EOF', '', 1, 7),
        ])

    def test_comments_between_dot_and_ref_are_skipped(self):
        expected = [('OUTPUT_REF', 'o8', 1, 12), ('EOF', '', 1, 14)]
        self.assertEqual(tokens('foo. /*c*/ o8')[-2:], expected)
        self.assertEqual(tokens('foo./*c*/o8')[-2:],
                         [('OUTPUT_REF', 'o8', 1, 10), ('EOF', '', 1, 12)])

    def test_multi_line_comment_between_dot_and_ref_is_skipped(self):
        self.assertEqual(tokens('foo./*a\nb*/o8')[-2:],
                         [('OUTPUT_REF', 'o8', 2, 4), ('EOF', '', 2, 6)])

    def test_two_comments_between_dot_and_ref_are_skipped(self):
        self.assertEqual(tokens('foo./*a*//*b*/o9')[-2:],
                         [('OUTPUT_REF', 'o9', 1, 15), ('EOF', '', 1, 17)])

    def test_without_the_dot_the_same_ref_still_raises(self):
        # Non-vacuity for the comment-skipping cases: drop the `foo.` prefix.
        for src in (' /*c*/ o8', '/*c*/o8', '/*a\nb*/o8'):
            with self.subTest(src=src):
                self.assertEqual(l004(src)['code'], 'L004')

    def test_in_range_member_after_comment_keeps_source_ref_kind(self):
        # Comments also do not disturb the `s` (SOURCE_REF) path.
        self.assertEqual(tokens('foo./*c*/s8')[-2:],
                         [('SOURCE_REF', 's8', 1, 10), ('EOF', '', 1, 12)])


if __name__ == '__main__':
    unittest.main()
