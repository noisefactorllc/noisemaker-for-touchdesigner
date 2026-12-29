"""Surface-reference boundaries, identifier shape and L001/L004 lexing, 2.x DSL.

Obligations mirrored from the canonical 2.x lexer (shaders/src/lang/lexer.js; ported in
td/noisemaker/compiler/lang/lexer.py) and reference/01-dsl-frontend.md rules 4-10 and 19:

  1. ``o0``-``o7`` lex as ``OUTPUT_REF``. A malformed output ref (``o8``, ``o00``,
     ``o12``) raises ``L004`` (``Output surface reference ... is out of range; expected
     o0-o7``) at the reference's first character, unless it is a member segment after a
     ``DOT``.
  2. ``s0``-``s7`` -- and ``s8``, ``s00``, ``s12`` -- lex as ``SOURCE_REF``; source refs
     carry no range check.
  3. A surface ref needs an *unbroken* ``[A-Za-z0-9_]`` digit run: ``o0x``, ``s0_``,
     ``s8x`` lex as one plain ``IDENT``, never ``REF`` + ``IDENT``. Prefix matching is
     case-sensitive, so ``O0``/``S0``/``S8`` are plain ``IDENT``.
  4. Identifiers may begin with ``_`` and contain digits (``_a``, ``a_1``, ``_0``).
  5. ``@``, ``$``, backtick and ``~`` raise ``L001`` (``Unexpected character ...``) with
     the exact 1-based line/column; inside strings and comments they are inert.

Python stdlib unittest only: no TouchDesigner, no node, no installs.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402


def stream(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def one_ident(src):
    return [('IDENT', src, 1, 1), ('EOF', '', 1, 1 + len(src))]


def error(src):
    try:
        lex(src)
    except DslSyntaxError as exc:
        return exc
    raise AssertionError('expected a DslSyntaxError for %r' % (src,))


class OutputSurfaceRefBoundariesTest(unittest.TestCase):
    def test_o0_through_o7_are_output_refs(self):
        for d in '01234567':
            src = 'o' + d
            with self.subTest(src=src):
                self.assertEqual(stream(src),
                                 [('OUTPUT_REF', src, 1, 1), ('EOF', '', 1, 3)])

    def test_out_of_range_suffixes_raise_l004(self):
        # Single leading zero, double zero and multi-digit suffixes are all out of range.
        for src in ('o8', 'o00', 'o12'):
            with self.subTest(src=src):
                exc = error(src)
                self.assertEqual(exc.diagnostic['code'], 'L004')
                self.assertEqual(exc.diagnostic['stage'], 'lexer')
                self.assertEqual(
                    exc.diagnostic['message'],
                    "Output surface reference '%s' is out of range; expected o0-o7"
                    ' at line 1 col 1' % (src,))
                self.assertEqual(exc.diagnostic['location'], {'line': 1, 'column': 1})
                self.assertEqual(exc.diagnostic['span'], {'start': 0, 'end': len(src)})

    def test_l004_column_tracks_preceding_tokens_and_lines(self):
        exc = error('1 o12')
        self.assertEqual(exc.diagnostic['code'], 'L004')
        self.assertEqual(exc.diagnostic['location'], {'line': 1, 'column': 3})
        self.assertEqual(exc.diagnostic['span'], {'start': 2, 'end': 5})

        exc = error('(\n  o8\n)')
        self.assertEqual(exc.diagnostic['code'], 'L004')
        self.assertEqual(exc.diagnostic['location'], {'line': 2, 'column': 3})
        self.assertEqual(exc.diagnostic['span'], {'start': 4, 'end': 6})

    def test_l004_span_ends_at_the_digit_run(self):
        exc = error('o8@')
        self.assertEqual(exc.diagnostic['code'], 'L004')
        self.assertEqual(exc.diagnostic['span'], {'start': 0, 'end': 2})

    def test_member_segment_after_dot_is_exempt_from_range_check(self):
        for lexeme in ('o8', 'o00'):
            with self.subTest(lexeme=lexeme):
                self.assertEqual(stream('a.' + lexeme),
                                 [('IDENT', 'a', 1, 1), ('DOT', '.', 1, 2),
                                  ('OUTPUT_REF', lexeme, 1, 3),
                                  ('EOF', '', 1, 3 + len(lexeme))])

    def test_glued_trailing_ident_char_makes_one_plain_ident(self):
        for src in ('o0x', 'o8x', 'o0_', 'o12_hi', 'o00z9'):
            with self.subTest(src=src):
                self.assertEqual(stream(src), one_ident(src))

    def test_ref_then_separator_emits_two_tokens(self):
        self.assertEqual(stream('o0,'), [('OUTPUT_REF', 'o0', 1, 1),
                                         ('COMMA', ',', 1, 3), ('EOF', '', 1, 4)])
        self.assertEqual(stream('o0 .x'), [('OUTPUT_REF', 'o0', 1, 1),
                                           ('DOT', '.', 1, 4),
                                           ('IDENT', 'x', 1, 5),
                                           ('EOF', '', 1, 6)])


class SourceSurfaceRefBoundariesTest(unittest.TestCase):
    def test_s0_through_s7_are_source_refs(self):
        for d in '01234567':
            src = 's' + d
            with self.subTest(src=src):
                self.assertEqual(stream(src),
                                 [('SOURCE_REF', src, 1, 1), ('EOF', '', 1, 3)])

    def test_source_refs_have_no_range_check(self):
        for src in ('s8', 's00', 's12', 's0007'):
            with self.subTest(src=src):
                self.assertEqual(stream(src),
                                 [('SOURCE_REF', src, 1, 1),
                                  ('EOF', '', 1, 1 + len(src))])

    def test_glued_trailing_ident_char_makes_one_plain_ident(self):
        for src in ('s0_', 's8_', 's0x', 's12_tmp', 's0a'):
            with self.subTest(src=src):
                self.assertEqual(stream(src), one_ident(src))

    def test_uppercase_surface_prefixes_are_idents(self):
        for src in ('S0', 'S7', 'S8', 'O0', 'O8_'):
            with self.subTest(src=src):
                self.assertEqual(stream(src), one_ident(src))

    def test_prefix_without_digit_is_ident(self):
        for src in ('o', 's', 'o_', 's_'):
            with self.subTest(src=src):
                self.assertEqual(stream(src), one_ident(src))

    def test_ref_prefixed_idents_do_not_split(self):
        for src in ('xo0', '_s0', 'oS0'):
            with self.subTest(src=src):
                self.assertEqual(stream(src), one_ident(src))

    def test_ref_follows_a_closing_number(self):
        # The boundary test is on identifier characters only: `1o0` is NUMBER + ref.
        self.assertEqual(stream('1o0'), [('NUMBER', '1', 1, 1),
                                         ('OUTPUT_REF', 'o0', 1, 2),
                                         ('EOF', '', 1, 4)])
        exc = error('1o8')
        self.assertEqual(exc.diagnostic['code'], 'L004')
        self.assertEqual(exc.diagnostic['location'], {'line': 1, 'column': 2})


class IdentifierShapeTest(unittest.TestCase):
    def test_underscore_leading_and_embedded_digits_are_idents(self):
        for src in ('_', '_a', '_0', '__x9', 'a_1', 'a1_2', 'x9_'):
            with self.subTest(src=src):
                self.assertEqual(stream(src), one_ident(src))

    def test_ident_with_leading_underscore_survives_neighbouring_tokens(self):
        self.assertEqual(stream('let _a = o0'),
                         [('LET', 'let', 1, 1), ('IDENT', '_a', 1, 5),
                          ('EQUAL', '=', 1, 8), ('OUTPUT_REF', 'o0', 1, 10),
                          ('EOF', '', 1, 12)])

    def test_case_sensitive_keywords_stay_idents(self):
        for src in ('Let', 'True', 'FALSE', 'Render', 'Write3D', 'Subchain'):
            with self.subTest(src=src):
                self.assertEqual(stream(src), one_ident(src))


class UnexpectedCharacterTest(unittest.TestCase):
    def test_each_unexpected_char_raises_l001_at_1_1(self):
        for ch in ('@', '$', '`', '~'):
            with self.subTest(ch=ch):
                exc = error(ch)
                self.assertEqual(exc.diagnostic['code'], 'L001')
                self.assertEqual(exc.diagnostic['stage'], 'lexer')
                self.assertEqual(exc.diagnostic['message'],
                                 "Unexpected character '%s' at line 1 col 1" % (ch,))
                self.assertEqual(exc.diagnostic['location'], {'line': 1, 'column': 1})
                self.assertEqual(exc.diagnostic['span'], {'start': 0, 'end': 1})
                self.assertEqual((exc.line, exc.col), (1, 1))

    def test_l001_column_after_preceding_tokens(self):
        exc = error('_a $')
        self.assertEqual(exc.diagnostic['code'], 'L001')
        self.assertEqual(exc.diagnostic['location'], {'line': 1, 'column': 4})
        self.assertEqual(exc.diagnostic['span'], {'start': 3, 'end': 4})

        exc = error('o0 ~')
        self.assertEqual(exc.diagnostic['location'], {'line': 1, 'column': 4})

        exc = error('let a=1; `')
        self.assertEqual(exc.diagnostic['location'], {'line': 1, 'column': 10})

    def test_l001_line_and_column_across_newlines_and_tabs(self):
        exc = error('o0x\n\n  @')
        self.assertEqual(exc.diagnostic['location'], {'line': 3, 'column': 3})
        self.assertEqual(exc.diagnostic['span'], {'start': 7, 'end': 8})

        exc = error('\t@')
        self.assertEqual(exc.diagnostic['location'], {'line': 1, 'column': 2})

        exc = error('/*\n*/~')
        self.assertEqual(exc.diagnostic['location'], {'line': 2, 'column': 3})

    def test_unexpected_char_inside_comment_or_string_is_inert(self):
        self.assertEqual(stream('/* @ $ ` ~ */ o0'),
                         [('COMMENT', '/* @ $ ` ~ */', 1, 1),
                          ('OUTPUT_REF', 'o0', 1, 15), ('EOF', '', 1, 17)])
        self.assertEqual(stream('"@$`~"'),
                         [('STRING', '@$`~', 1, 1), ('EOF', '', 1, 7)])
        self.assertEqual(stream('// @$\n o1'),
                         [('COMMENT', '// @$', 1, 1),
                          ('OUTPUT_REF', 'o1', 2, 2), ('EOF', '', 2, 4)])

    def test_non_ascii_is_l001_with_utf16_span(self):
        for ch, span_end in (('\u00e9', 1), ('\U0001f600', 2)):
            with self.subTest(ch=ch):
                exc = error(ch)
                self.assertEqual(exc.diagnostic['code'], 'L001')
                self.assertEqual(exc.diagnostic['location'], {'line': 1, 'column': 1})
                self.assertEqual(exc.diagnostic['span'], {'start': 0, 'end': span_end})


if __name__ == '__main__':
    unittest.main()
