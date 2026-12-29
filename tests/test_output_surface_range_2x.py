"""Output surface range o0-o7 and member / non-output ref parity (TouchDesigner 2.x).

Pins the canonical 2.x output-surface contract (noisemaker-2.x
``shaders/tests/test_output_surface_range.js``) against the port's DSL frontend:

  * the o0 and o7 boundaries compile end to end in read, write and render
    (``search synth\\nread(o0).write(o7)\\nrender(o7)``), and ``renderSurface``
    reports the boundary surface that was requested;
  * surfaces outside o0-o7 are rejected while lexing with ``L004``, whose
    message names the offending surface and whose location is the exact
    1-based line/column of that surface token;
  * ``foo.o0``, ``foo.o7``, ``foo.o8`` and ``foo.o99`` stay member access: the
    lexer keeps emitting a ``DOT`` + ``OUTPUT_REF`` pair, so the range guard is
    skipped for a segment after a DOT and no error is raised;
  * the other ref families (``s99``, ``vol99``, ``geo99``, ``xyz99``,
    ``vel99``, ``rgba99``, ``mesh99``) keep their own token types and are never
    folded into the output range rule.

Every case asserts the exact token stream, message text and location, so a
frontend that widened the range, dropped the member exemption or re-tagged a
non-output ref fails instead of passing vacuously.

Offline: stdlib ``unittest`` only, no TouchDesigner API is touched.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_dsl  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402

SEARCH = 'search synth\n'


def tokens(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def lex_error(src):
    try:
        lex(src)
    except DslSyntaxError as exc:
        return exc
    raise AssertionError('expected a DslSyntaxError for %r' % (src,))


class OutputSurfaceBoundsAcceptedTest(unittest.TestCase):
    """o0 and o7 are the inclusive ends of the valid output surface range."""

    def test_boundary_program_compiles_in_read_write_render(self):
        graph = compile_dsl(SEARCH + 'read(o0).write(o7)\nrender(o7)')
        self.assertIsInstance(graph, dict)
        self.assertTrue(graph.get('passes'))
        # render() selects the presented surface; the boundary value survives.
        self.assertEqual(graph.get('renderSurface'), 'o7')

    def test_both_boundaries_round_trip_through_read_write_render(self):
        for read_ref, write_ref in (('o0', 'o7'), ('o7', 'o0')):
            with self.subTest(read=read_ref, write=write_ref):
                src = '%sread(%s).write(%s)\nrender(%s)' % (
                    SEARCH, read_ref, write_ref, write_ref)
                graph = compile_dsl(src)
                self.assertEqual(graph.get('renderSurface'), write_ref)

    def test_boundary_tokens_are_output_refs_at_their_columns(self):
        self.assertEqual(tokens('read(o0)'), [
            ('IDENT', 'read', 1, 1),
            ('LPAREN', '(', 1, 5),
            ('OUTPUT_REF', 'o0', 1, 6),
            ('RPAREN', ')', 1, 8),
            ('EOF', '', 1, 9),
        ])
        self.assertEqual(tokens('write(o7)'), [
            ('WRITE', 'write', 1, 1),
            ('LPAREN', '(', 1, 6),
            ('OUTPUT_REF', 'o7', 1, 7),
            ('RPAREN', ')', 1, 9),
            ('EOF', '', 1, 10),
        ])


class OutputSurfaceOutOfRangeTest(unittest.TestCase):
    """Surfaces past o7 are rejected, naming the surface and its position."""

    CASES = (
        # source,  line, column, offending lexeme
        ('render(o8)', 1, 8, 'o8'),
        ('read(o99).write(o0)', 1, 6, 'o99'),
        ('read(o0).write(o10)', 1, 16, 'o10'),
        (SEARCH + 'render(o8)', 2, 8, 'o8'),
        (SEARCH + 'read(o99).write(o0)', 2, 6, 'o99'),
        (SEARCH + 'read(o0).write(o10)', 2, 16, 'o10'),
    )

    def test_out_of_range_surface_reports_code_surface_and_position(self):
        for src, line, column, lexeme in self.CASES:
            with self.subTest(src=src):
                exc = lex_error(src)
                self.assertEqual(exc.diagnostic['code'], 'L004', exc.message)
                self.assertEqual(exc.diagnostic['location'], {'line': line, 'column': column})
                self.assertEqual((exc.line, exc.col), (line, column))
                self.assertEqual(exc.diagnostic['severity'], 'error')
                # Message names the offending surface and the accepted range.
                self.assertIn("'%s' is out of range" % lexeme, exc.message)
                self.assertIn('o0-o7', exc.message)
                self.assertIn('line %d col %d' % (line, column), exc.message)

    def test_out_of_range_surface_is_not_silently_accepted_by_the_compiler(self):
        # The full pipeline (lex -> parse -> validate) must not swallow the range error.
        for body, line, column, lexeme in (
            ('render(o8)', 2, 8, 'o8'),
            ('read(o99).write(o0)', 2, 6, 'o99'),
            ('read(o0).write(o10)', 2, 16, 'o10'),
        ):
            with self.subTest(body=body):
                with self.assertRaises(DslSyntaxError) as ctx:
                    compile_dsl(SEARCH + body)
                self.assertEqual(ctx.exception.diagnostic['code'], 'L004')
                self.assertEqual(ctx.exception.diagnostic['location'],
                                 {'line': line, 'column': column})
                self.assertIn("'%s'" % lexeme, ctx.exception.message)


class OutputShapedMemberSegmentTest(unittest.TestCase):
    """An output-shaped segment after a DOT is member access, not a surface ref."""

    def test_member_segments_lex_without_error_and_keep_the_ref_token(self):
        for lexeme in ('o0', 'o7', 'o8', 'o99'):
            with self.subTest(lexeme=lexeme):
                src = 'foo.' + lexeme
                self.assertEqual(tokens(src), [
                    ('IDENT', 'foo', 1, 1),
                    ('DOT', '.', 1, 4),
                    ('OUTPUT_REF', lexeme, 1, 5),
                    ('EOF', '', 1, 1 + len(src)),
                ])

    def test_out_of_range_member_segment_is_still_one_dot_member_pair(self):
        # o8/o99 would be rejected standalone; as a member they stay a pair.
        for lexeme in ('o8', 'o99'):
            with self.subTest(lexeme=lexeme):
                stream = tokens('foo.' + lexeme)
                self.assertEqual([t[0] for t in stream], ['IDENT', 'DOT', 'OUTPUT_REF', 'EOF'])
                self.assertEqual(stream[2][1], lexeme)

    def test_standalone_counterpart_of_each_member_still_raises(self):
        # Non-vacuity: the exemption is about the DOT, not about the digits.
        for lexeme in ('o8', 'o99'):
            with self.subTest(lexeme=lexeme):
                self.assertEqual(lex_error(lexeme).diagnostic['code'], 'L004')


class NonOutputRefFamilyTest(unittest.TestCase):
    """Non-output ref families are untouched by the o0-o7 range rule."""

    FAMILIES = (
        ('s99', 'SOURCE_REF'),
        ('vol99', 'VOL_REF'),
        ('geo99', 'GEO_REF'),
        ('xyz99', 'XYZ_REF'),
        ('vel99', 'VEL_REF'),
        ('rgba99', 'RGBA_REF'),
        ('mesh99', 'MESH_REF'),
    )

    def test_high_index_non_output_refs_keep_their_own_token_type(self):
        for lexeme, token_type in self.FAMILIES:
            with self.subTest(lexeme=lexeme):
                self.assertEqual(tokens(lexeme), [
                    (token_type, lexeme, 1, 1),
                    ('EOF', '', 1, 1 + len(lexeme)),
                ])

    def test_non_output_refs_are_not_output_refs(self):
        for lexeme, token_type in self.FAMILIES:
            with self.subTest(lexeme=lexeme):
                stream = tokens(lexeme)
                self.assertNotEqual(stream[0][0], 'OUTPUT_REF')
                self.assertEqual(stream[0][0], token_type)

    def test_vol_is_not_mistaken_for_vel(self):
        self.assertEqual(tokens('vol99')[0][0], 'VOL_REF')
        self.assertEqual(tokens('vel99')[0][0], 'VEL_REF')


if __name__ == '__main__':
    unittest.main()
