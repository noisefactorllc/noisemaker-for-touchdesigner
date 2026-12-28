"""Surface-ref boundary, identifier shape and L001/L004 lexing in the 2.x DSL lexer.

Obligations mirrored from the 2.x reference DSL lexer (shaders/src/lang/lexer.js, surface
reference rules and the final unexpected-character throw), all offline and stdlib-only:

  1. A surface reference is only a reference when the digit run is NOT followed by an
     identifier character ``[A-Za-z0-9_]``. ``o0_foo``, ``o0a``, ``s1_copy``, ``vol0_tmp``,
     ``geo1x``, ``xyz0_pos``, ``vel2_in``, ``rgba0_bg`` and ``mesh0_hi`` are therefore ONE
     plain ``IDENT`` carrying the whole lexeme, not a ref plus a trailing identifier.
  2. Out-of-range output refs ``o8``/``o9``/``o10`` raise ``L004`` standalone; ``o8_custom``
     is an ``IDENT`` and ``a.o8`` after a ``DOT`` is a member segment, so neither raises.
  3. Identifiers may start with ``_`` or an uppercase letter (``_``, ``_a``, ``_0``, ``O0``,
     ``S0``, ``Let``, ``True``, ``Render`` lex as ``IDENT``); keywords and surface refs are
     matched case-sensitively on lowercase lexemes only.
  4. ASCII/non-ASCII characters outside strings and comments raise ``L001`` with the exact
     1-based line and column (UTF-16 code-unit column, as the reference reports it).

Every expected stream is spelled out token-for-token (type, lexeme, line, col) including the
EOF token, so a lexer that emitted a ref plus a trailing identifier, or shifted a column,
fails rather than passing vacuously.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

REFS = [
    ('o', 'OUTPUT_REF'), ('s', 'SOURCE_REF'), ('vol', 'VOL_REF'), ('geo', 'GEO_REF'),
    ('xyz', 'XYZ_REF'), ('vel', 'VEL_REF'), ('rgba', 'RGBA_REF'), ('mesh', 'MESH_REF'),
]

BOUNDARY_NAMES = [
    'o0_foo', 'o0a', 's1_copy', 'vol0_tmp', 'geo1x', 'xyz0_pos', 'vel2_in',
    'rgba0_bg', 'mesh0_hi',
]


def stream(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def one_ident(src):
    return [('IDENT', src, 1, 1), ('EOF', '', 1, 1 + len(src))]


def error_code(src):
    try:
        lex(src)
    except DslSyntaxError as exc:
        return exc
    raise AssertionError('expected a DslSyntaxError for %r' % (src,))


class SurfaceRefTokenTest(unittest.TestCase):
    def test_each_ref_prefix_lexes_all_digits_zero_to_seven(self):
        for prefix, kind in REFS:
            for d in '01234567':
                lexeme = prefix + d
                with self.subTest(lexeme=lexeme):
                    self.assertEqual(stream(lexeme), [(kind, lexeme, 1, 1),
                                                      ('EOF', '', 1, 1 + len(lexeme))])

    def test_reference_then_punctuation_stays_two_tokens(self):
        self.assertEqual(stream('o0,'), [('OUTPUT_REF', 'o0', 1, 1),
                                         ('COMMA', ',', 1, 3), ('EOF', '', 1, 4)])
        self.assertEqual(stream('mesh7)'), [('MESH_REF', 'mesh7', 1, 1),
                                            ('RPAREN', ')', 1, 6), ('EOF', '', 1, 7)])

    def test_reference_then_dot_is_one_ref_and_one_dot(self):
        # '.' is not an identifier character, so the ref does not fall through.
        self.assertEqual(stream('o0.x'), [('OUTPUT_REF', 'o0', 1, 1), ('DOT', '.', 1, 3),
                                          ('IDENT', 'x', 1, 4), ('EOF', '', 1, 5)])
        self.assertEqual(stream('vel2.in'), [('VEL_REF', 'vel2', 1, 1), ('DOT', '.', 1, 5),
                                             ('IDENT', 'in', 1, 6), ('EOF', '', 1, 8)])


class SurfaceRefBoundaryTest(unittest.TestCase):
    def test_named_boundary_cases_are_single_idents(self):
        for src in BOUNDARY_NAMES:
            with self.subTest(src=src):
                self.assertEqual(stream(src), one_ident(src))

    def test_every_prefix_rejects_trailing_identifier_char(self):
        for prefix, _kind in REFS:
            for suffix in ('_x', 'a', '_0', 'Z9'):
                src = prefix + '0' + suffix
                with self.subTest(src=src):
                    self.assertEqual(stream(src), one_ident(src))

    def test_boundary_names_are_usable_where_a_ref_is_not(self):
        # A ref could not be a binding target; the whole name must survive as one IDENT.
        self.assertEqual(stream('let o0_foo = 1'),
                         [('LET', 'let', 1, 1), ('IDENT', 'o0_foo', 1, 5),
                          ('EQUAL', '=', 1, 12), ('NUMBER', '1', 1, 14),
                          ('EOF', '', 1, 15)])


class OutputRefRangeTest(unittest.TestCase):
    def test_out_of_range_output_refs_raise_l004_standalone(self):
        for src in ('o8', 'o9', 'o10'):
            with self.subTest(src=src):
                exc = error_code(src)
                self.assertEqual(exc.diagnostic['code'], 'L004')
                self.assertEqual(exc.diagnostic['location'], {'line': 1, 'column': 1})
                self.assertEqual(exc.diagnostic['span'], {'start': 0, 'end': len(src)})

    def test_l004_column_tracks_leading_tokens(self):
        exc = error_code('let x = 1  o12')
        self.assertEqual(exc.diagnostic['code'], 'L004')
        self.assertEqual(exc.diagnostic['location'], {'line': 1, 'column': 12})

    def test_out_of_range_with_boundary_char_is_ident(self):
        self.assertEqual(stream('o8_custom'), one_ident('o8_custom'))
        self.assertEqual(stream('o10x'), one_ident('o10x'))

    def test_ref_prefixed_name_falling_through_still_reports_l001_afterwards(self):
        # The ref rules decline `o0_foo`, but a bad character after the identifier is
        # still rule 19 (L001) at its own exact column — the fallthrough loses no error.
        exc = error_code('o0_foo @')
        self.assertEqual(exc.diagnostic['code'], 'L001')
        self.assertEqual(exc.diagnostic['location'], {'line': 1, 'column': 8})
        self.assertEqual(exc.diagnostic['span'], {'start': 7, 'end': 8})
        exc = error_code('mesh0_hi\n  $')
        self.assertEqual(exc.diagnostic['code'], 'L001')
        self.assertEqual(exc.diagnostic['location'], {'line': 2, 'column': 3})
        self.assertEqual(exc.diagnostic['span'], {'start': 11, 'end': 12})

    def test_member_segment_o8_after_dot_does_not_raise(self):
        self.assertEqual(stream('a.o8'), [('IDENT', 'a', 1, 1), ('DOT', '.', 1, 2),
                                          ('OUTPUT_REF', 'o8', 1, 3),
                                          ('EOF', '', 1, 5)])

    def test_in_range_member_segment_after_dot_is_ref(self):
        self.assertEqual(stream('a.o3'), [('IDENT', 'a', 1, 1), ('DOT', '.', 1, 2),
                                          ('OUTPUT_REF', 'o3', 1, 3),
                                          ('EOF', '', 1, 5)])


class IdentifierShapeTest(unittest.TestCase):
    def test_underscore_and_uppercase_leading_tokens_are_idents(self):
        for src in ('_', '_a', '_0', 'O0', 'S0', 'Let', 'True', 'Render', '_vol0', '__x9'):
            with self.subTest(src=src):
                self.assertEqual(stream(src), one_ident(src))

    def test_keywords_and_refs_are_case_sensitive(self):
        for src in ('VOL0', 'Geo0', 'XYZ0', 'Vel0', 'RGBA0', 'Mesh0', 'LET', 'WRITE3D'):
            with self.subTest(src=src):
                self.assertEqual(stream(src), one_ident(src))

    def test_lowercase_ref_and_keyword_still_match(self):
        self.assertEqual(stream('mesH0'), one_ident('mesH0'))
        self.assertEqual(stream('true'), [('TRUE', 'true', 1, 1), ('EOF', '', 1, 5)])

    def test_boundary_names_are_registerable_namespaces(self):
        # effect_registry.register_namespace keys off the lexed stream, so a boundary name
        # must be accepted exactly as `ocean`/`meshWork` are, while `o1`/`o7` stay rejected.
        registry = EffectRegistry()
        original = list(registry.namespaces)
        for name in ('o7paint', 'o0_foo', 's1_copy', 'mesh0_hi'):
            with self.subTest(name=name):
                registry.register_namespace(name)
                self.assertTrue(registry.is_valid_namespace(name))
        for name in ('o1', 'o7'):
            with self.subTest(rejected=name):
                with self.assertRaisesRegex(ValueError, 'surface reference'):
                    registry.register_namespace(name)
        self.assertEqual(original, [n for n in registry.namespaces
                                    if n not in ('o7paint', 'o0_foo', 's1_copy', 'mesh0_hi')])


class UnexpectedCharacterTest(unittest.TestCase):
    def test_ascii_symbols_raise_l001_at_exact_column(self):
        for ch in ('@', '$', '~'):
            with self.subTest(ch=ch):
                exc = error_code(ch)
                self.assertEqual(exc.diagnostic['code'], 'L001')
                self.assertEqual(exc.diagnostic['location'], {'line': 1, 'column': 1})
                self.assertEqual(exc.diagnostic['span'], {'start': 0, 'end': 1})
                self.assertIn('line 1 col 1', exc.message)

    def test_l001_line_and_column_across_newlines(self):
        exc = error_code('let a = 1\n  @')
        self.assertEqual(exc.diagnostic['code'], 'L001')
        self.assertEqual(exc.diagnostic['location'], {'line': 2, 'column': 3})
        self.assertEqual(exc.diagnostic['span'], {'start': 12, 'end': 13})

    def test_non_ascii_symbols_raise_l001(self):
        for ch, span_end in (('\u00e9', 1), ('\u20ac', 1), ('\U0001f600', 2)):
            with self.subTest(ch=ch):
                exc = error_code(ch)
                self.assertEqual(exc.diagnostic['code'], 'L001')
                self.assertEqual(exc.diagnostic['location'], {'line': 1, 'column': 1})
                self.assertEqual(exc.diagnostic['span'], {'start': 0, 'end': span_end})

    def test_characters_inside_strings_and_comments_are_not_l001(self):
        self.assertEqual(stream('"@"'), [('STRING', '@', 1, 1), ('EOF', '', 1, 4)])
        self.assertEqual(stream('// $ ~ @'), [('COMMENT', '// $ ~ @', 1, 1),
                                             ('EOF', '', 1, 9)])
        self.assertEqual(stream('/* @ $ */'), [('COMMENT', '/* @ $ */', 1, 1),
                                               ('EOF', '', 1, 10)])
        self.assertEqual(stream('let x = "~\u00e9"'),
                         [('LET', 'let', 1, 1), ('IDENT', 'x', 1, 5),
                          ('EQUAL', '=', 1, 7), ('STRING', '~\u00e9', 1, 9),
                          ('EOF', '', 1, 13)])


if __name__ == '__main__':
    unittest.main()
