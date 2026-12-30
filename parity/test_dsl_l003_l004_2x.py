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
  5. Malformed shapes: `o07` / `o08` / `o000` fail on width (the check is
     length-2 AND digit <= 7), `*/` with no opener is STAR then SLASH, `/*/`
     and `/*a*` are L003, and a line comment swallows a following `/*`.
  6. Positions stay in UTF-16 units when an astral character (surrogate pair)
     precedes the opener/ref, and a leading BOM is dropped from `column` while
     still occupying span offset 0.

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


def l003(src):
    diag = l004(src)
    assert diag['code'] == 'L003', diag
    return diag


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

    def test_empty_comment_consumes_four_units(self):
        self.assertEqual(tokens('/**/'), [('COMMENT', '/**/', 1, 1),
                                          ('EOF', '', 1, 5)])

    def test_body_may_contain_opener_like_text(self):
        # No nesting: the FIRST `*/` closes, so `/* /* */` is one comment and the
        # trailing text after it is skipped as body, never re-opened.
        self.assertEqual(tokens('/* /* */'), [('COMMENT', '/* /* */', 1, 1),
                                              ('EOF', '', 1, 9)])
        self.assertEqual(tokens('/*/*/'), [('COMMENT', '/*/*/', 1, 1),
                                           ('EOF', '', 1, 6)])

    def test_adjacent_comments_stay_separate(self):
        self.assertEqual(tokens('/**//**/x'), [
            ('COMMENT', '/**/', 1, 1),
            ('COMMENT', '/**/', 1, 5),
            ('IDENT', 'x', 1, 9),
            ('EOF', '', 1, 10),
        ])

    def test_closer_without_opener_is_two_punctuation_tokens(self):
        self.assertEqual(tokens('*/'), [('STAR', '*', 1, 1),
                                        ('SLASH', '/', 1, 2),
                                        ('EOF', '', 1, 3)])

    def test_line_comment_swallows_an_opener(self):
        # A rule-3 opener inside a rule-2 comment is body text, not L003.
        self.assertEqual(tokens('// /*'), [('COMMENT', '// /*', 1, 1),
                                           ('EOF', '', 1, 6)])

    def test_astral_body_char_advances_col_by_two_units(self):
        # U+1D11E is a surrogate pair in JS; the next token starts at col 7.
        self.assertEqual(tokens('/*\U0001d11e*/o7')[-2:],
                         [('OUTPUT_REF', 'o7', 1, 7), ('EOF', '', 1, 9)])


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

    def test_opener_at_eof_is_unterminated(self):
        # `/*` with nothing after it: the closer test needs two more characters.
        self.assert_l003('/*', 1, 1)

    def test_opener_and_slash_only_is_unterminated(self):
        # `/*/` — the `/` cannot pair with the `*` at index 1 (it was consumed by
        # the opener), so this is L003 and not a three-char comment.
        self.assert_l003('/*/', 1, 1)

    def test_body_ending_in_a_star_is_unterminated(self):
        self.assert_l003('/*a*', 1, 1)

    def test_opener_after_a_line_comment_that_starred(self):
        # `//` wins first and eats the rest of the line, so SRC has no `/*`.
        self.assertEqual(tokens('// /*')[-1], ('EOF', '', 1, 6))
        self.assert_l003('// c\n/* d', 2, 1)

    def test_opener_after_a_string_raises_at_the_true_column(self):
        # Non-ASCII inside the earlier string shifts the opener in UTF-16 units.
        src = '"\U0001d11e"/*x'
        with raises(src) as exc:
            lex(src)
        diag = exc.diagnostic
        self.assertEqual(diag['code'], 'L003')
        self.assertEqual(diag['location'], {'line': 1, 'column': 5})
        self.assertEqual(diag['span'], {'start': u16('"\U0001d11e"'),
                                        'end': u16(src)})

    def test_opener_after_a_line_comment_with_astral_char(self):
        self.assert_l003('//\U0001d11e\n/*x', 2, 1)

    def test_opener_after_a_leading_bom_stays_at_column_one(self):
        # The dropped BOM occupies offset 0 but must not shift the opener's column.
        with raises('\ufeff/*x') as exc:
            lex('\ufeff/*x')
        diag = exc.diagnostic
        self.assertEqual(diag['code'], 'L003')
        self.assertEqual(diag['location'], {'line': 1, 'column': 1})
        self.assertEqual(diag['span'], {'start': 1, 'end': 4})

    def test_opener_after_a_multi_line_triple_quoted_string(self):
        self.assert_l003('"""a\nb"""/*x', 2, 5)

    def test_opener_after_a_multi_line_arrow_body(self):
        # The `;` ends the arrow body, so the opener is a real (unclosed) comment.
        self.assert_l003('() => (a\nb);/*x', 2, 4)

    def test_opener_glued_to_an_arrow_body_is_swallowed_by_the_body(self):
        # With no separator, `/*x*/` is arrow-body text, so closing it produces no
        # COMMENT token at all -- only an unclosed opener survives as L003.
        src = '() => (a\nb)/*x'
        diag = l003(src)
        self.assertEqual(diag['code'], 'L003')
        self.assertEqual(diag['location'], {'line': 2, 'column': 3})
        self.assertEqual([t for t in tokens(src + '*/') if t[0] == 'COMMENT'], [])
        self.assertEqual(tokens(src + '*/')[0][:2], ('FUNC', '(a\nb)/*x*/'))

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


    def test_leading_zero_is_not_a_valid_two_char_ref(self):
        # The range test is length-2 AND digit<=7, so `o07`/`o08` fail on width.
        for src in ('o07', 'o08', 'o00', 'o000'):
            with self.subTest(src=src):
                diag = l004(src)
                self.assertEqual(diag['code'], 'L004')
                self.assertEqual(diag['location'], {'line': 1, 'column': 1})
                self.assertEqual(diag['span'], {'start': 0, 'end': len(src)})
                self.assertEqual(
                    diag['message'],
                    f"Output surface reference '{src}' is out of range; "
                    f"expected o0-o7 at line 1 col 1")

    def test_l004_span_stops_before_a_trailing_separator(self):
        # `o8.` / `o8[0]` / `write(o8,1)` all end the span at the digit run.
        for src, end in (('o8.', 2), ('o8[0]', 2), ('write(o8,1)', 8),
                         ('o8/*c*/', 2)):
            with self.subTest(src=src):
                self.assertEqual(l004(src)['span'], {'start': src.index('o8'),
                                                     'end': end})

    def test_first_out_of_range_ref_wins(self):
        # Left-to-right: only the first bad ref is reported.
        for src, line, col in (('o8 o9', 1, 1), ('o9 o8', 1, 1),
                               ('a\nb o10 o11', 2, 3)):
            with self.subTest(src=src):
                diag = l004(src)
                self.assertEqual(diag['location'], {'line': line, 'column': col})

    def test_ref_shaped_text_in_a_string_or_comment_is_never_l004(self):
        for src in ('"o8"', "'o9'", '/*o8*/', '// o8'):
            with self.subTest(src=src):
                self.assertNotIn('OUTPUT_REF', [t[0] for t in tokens(src)])

    def test_uppercase_prefix_is_plain_ident(self):
        for src in ('O8', 'O0', 'S8'):
            with self.subTest(src=src):
                self.assertEqual(tokens(src), [('IDENT', src, 1, 1),
                                               ('EOF', '', 1, 1 + len(src))])

    def test_l004_after_an_astral_string_uses_utf16_columns(self):
        diag = l004('"\U0001d11e"o8')
        self.assertEqual(diag['location'], {'line': 1, 'column': 5})
        self.assertEqual(diag['span'], {'start': 4, 'end': 6})

    def test_l004_after_a_leading_bom_counts_the_bom(self):
        # The BOM is dropped from the column but still occupies span offset 0.
        diag = l004('\ufeffo8')
        self.assertEqual(diag['location'], {'line': 1, 'column': 1})
        self.assertEqual(diag['span'], {'start': 1, 'end': 3})

    def test_l004_after_a_multi_newline_comment_lands_on_the_right_line(self):
        diag = l004('x/*a\n\n\n*/o8')
        self.assertEqual(diag['location'], {'line': 4, 'column': 3})
        self.assertEqual(diag['span'], {'start': 9, 'end': 11})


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

    def test_dot_alone_still_exempts_the_ref(self):
        # A DOT with no left-hand operand is enough: the rule keys on the token.
        self.assertEqual(tokens('.o9'), [('DOT', '.', 1, 1),
                                        ('OUTPUT_REF', 'o9', 1, 2),
                                        ('EOF', '', 1, 4)])

    def test_keyword_and_source_ref_operands_exempt_the_member(self):
        self.assertEqual(tokens('true.o8')[:2],
                         [('TRUE', 'true', 1, 1), ('DOT', '.', 1, 5)])
        self.assertEqual(tokens('s8.o8')[:2],
                         [('SOURCE_REF', 's8', 1, 1), ('DOT', '.', 1, 3)])

    def test_every_member_segment_of_a_dot_chain_is_exempt(self):
        self.assertEqual([t[0] for t in tokens('foo.o8.o9')],
                         ['IDENT', 'DOT', 'OUTPUT_REF', 'DOT', 'OUTPUT_REF', 'EOF'])

    def test_dropping_the_dot_from_a_dot_chain_raises(self):
        # Non-vacuity for the chain above.
        self.assertEqual(l004('foo.o8 o9')['code'], 'L004')

    def test_line_comment_between_dot_and_ref_is_skipped(self):
        self.assertEqual(tokens('foo.//c\no8')[-2:],
                         [('OUTPUT_REF', 'o8', 2, 1), ('EOF', '', 2, 3)])

    def test_in_range_member_after_comment_keeps_source_ref_kind(self):
        # Comments also do not disturb the `s` (SOURCE_REF) path.
        self.assertEqual(tokens('foo./*c*/s8')[-2:],
                         [('SOURCE_REF', 's8', 1, 10), ('EOF', '', 1, 12)])


if __name__ == '__main__':
    unittest.main()
