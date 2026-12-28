"""`write()` / `read()` surface-reference surface in the 2.x DSL frontend.

Offline parity checks for the ported parser (`td/noisemaker/compiler/lang/parser.py`)
against the canonical 2.x rules:

  * `reference/01-dsl-frontend.md` §3.x — `parseWriteCall` requires an explicit
    surface reference: `OutputRef` (`o0`-`o7`), `XyzRef`, `VelRef`, `RgbaRef`,
    `MeshRef`, or the literal `none` target; anything else throws a `P005`
    explicit-surface-reference diagnostic.
  * `reference/01-dsl-frontend.md` §6.3 — `Read` carries `surface:ExprNode|undefined`,
    so `read()` without an argument parses; `reference/02-validator.md` §5.1 then
    reports `S001` ("read() requires a valid surface reference") instead of the
    parser throwing.
  * `reference/01-dsl-frontend.md` §2 — the lexer emits `OUTPUT_REF`/`SOURCE_REF`
    for `o`/`s` + digit; an out-of-range output reference (`o8`) is the lexer
    diagnostic `L004`.

Python stdlib unittest only: no TouchDesigner, no node, no browser.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.token import TokenType  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def parse_source(src):
    return parse(lex(src), registry())


def parse_error(src):
    """Return (code, line, col) for the first error, or None if accepted."""
    try:
        parse_source(src)
    except DslSyntaxError as err:
        diag = err.diagnostic
        loc = diag['location']
        return (diag['code'], loc['line'], loc['column'])
    return None


def error_message(src):
    try:
        parse_source(src)
    except DslSyntaxError as err:
        return err.message
    return ''


def validate_source(src):
    return validate(parse_source(src), registry())


def diagnostics(src):
    return validate_source(src)['diagnostics']


class WriteSurfaceTargetTest(unittest.TestCase):

    def test_write_o0_is_an_output_ref(self):
        program = parse_source('search synth\nsolid().write(o0)')
        write = program['plans'][0]['write']
        self.assertEqual({'type': 'OutputRef', 'name': 'o0'}, write)

    def test_write_o7_is_an_output_ref(self):
        program = parse_source('search synth\nsolid().write(o7)')
        self.assertEqual({'type': 'OutputRef', 'name': 'o7'},
                         program['plans'][0]['write'])

    def test_write_none_is_an_output_ref_literal(self):
        program = parse_source('search synth\nsolid().write(none)')
        self.assertEqual({'type': 'OutputRef', 'name': 'none'},
                         program['plans'][0]['write'])

    def test_write_steps_land_in_the_chain(self):
        program = parse_source('search synth\nsolid().write(o0)')
        chain = program['plans'][0]['chain']
        self.assertEqual(['Call', 'Write'], [n['type'] for n in chain])
        self.assertEqual({'type': 'OutputRef', 'name': 'o0'},
                         chain[-1]['surface'])
        self.assertEqual({'line': 2, 'col': 9}, chain[-1]['loc'])

    def test_every_in_range_output_ref_is_accepted(self):
        for n in range(8):
            with self.subTest(n=n):
                program = parse_source('search synth\nsolid().write(o%d)' % n)
                self.assertEqual({'type': 'OutputRef', 'name': 'o%d' % n},
                                 program['plans'][0]['write'])

    def test_write_none_validates_without_diagnostics(self):
        self.assertEqual([], diagnostics('search synth\nsolid().write(none)'))

    def test_none_target_reaches_the_validator_as_an_output_surface(self):
        plan = validate_source('search synth\nsolid().write(none)')['plans'][0]
        self.assertEqual({'kind': 'output', 'name': 'none'},
                         plan['chain'][-1]['args']['tex'])


class ReadSurfaceTargetTest(unittest.TestCase):

    def test_read_o0_starts_a_chain(self):
        program = parse_source('search synth\nread(o0).write(o0)')
        chain = program['plans'][0]['chain']
        self.assertEqual('Read', chain[0]['type'])
        self.assertEqual({'type': 'OutputRef', 'name': 'o0'},
                         chain[0]['surface'])
        self.assertEqual({'line': 2, 'col': 1}, chain[0]['loc'])

    def test_read_s0_starts_a_chain(self):
        program = parse_source('search synth\nread(s0).write(o0)')
        chain = program['plans'][0]['chain']
        self.assertEqual('Read', chain[0]['type'])
        self.assertEqual({'type': 'SourceRef', 'name': 's0'},
                         chain[0]['surface'])

    def test_source_ref_tokens_are_lexed_for_s0_through_s7(self):
        for n in range(8):
            with self.subTest(n=n):
                toks = lex('read(s%d)' % n)
                self.assertEqual(TokenType.SOURCE_REF, toks[2].type)
                self.assertEqual('s%d' % n, toks[2].lexeme)

    def test_read_chain_validates_without_diagnostics(self):
        self.assertEqual([], diagnostics('search synth\nread(s0).write(o7)'))

    def test_read_surface_reaches_the_validator(self):
        plan = validate_source('search synth\nread(s0).write(o0)')['plans'][0]
        self.assertEqual({'kind': 'source', 'name': 's0'},
                         plan['chain'][0]['args']['tex'])
        self.assertEqual({'kind': 'output', 'name': 'o0'},
                         plan['chain'][-1]['args']['tex'])


class ExplicitSurfaceReferenceP005Test(unittest.TestCase):

    def test_write_plain_identifier_is_p005(self):
        src = 'search synth\nsolid().write(foo)'
        self.assertEqual(('P005', 2, 15), parse_error(src))
        self.assertTrue(error_message(src).startswith(
            'write() requires an explicit surface reference'))

    def test_write_without_argument_is_p005_at_the_closing_paren(self):
        src = 'search synth\nsolid().write()'
        self.assertEqual(('P005', 2, 15), parse_error(src))
        self.assertTrue(error_message(src).startswith(
            'write() requires an explicit surface reference'))

    def test_p005_message_names_the_accepted_surfaces(self):
        msg = error_message('search synth\nsolid().write(foo)')
        for hint in ('o0', 'o1', 'xyz0', 'vel0', 'rgba0', 'mesh0', 'none'):
            self.assertIn(hint, msg)

    def test_write_member_path_is_not_a_surface_reference(self):
        self.assertEqual('P005',
                         parse_error('search synth\nsolid().write(a.b)')[0])


class MissingReadArgumentTest(unittest.TestCase):

    def test_read_without_argument_parses(self):
        program = parse_source('search synth\nread().write(o0)')
        read = program['plans'][0]['chain'][0]
        self.assertEqual('Read', read['type'])
        self.assertIsNone(read['surface'])

    def test_read_without_argument_is_not_a_syntax_error(self):
        self.assertIsNone(parse_error('search synth\nread().write(o0)'))

    def test_validator_reports_s001_for_the_missing_surface(self):
        codes = [d['code'] for d in diagnostics('search synth\nread().write(o0)')]
        self.assertIn('S001', codes)

    def test_validator_message_names_the_missing_surface(self):
        messages = [d['message'] for d in
                    diagnostics('search synth\nread().write(o0)')]
        self.assertTrue(any(m.startswith('read() requires a valid surface reference')
                            for m in messages))


class OutOfRangeOutputRefL004Test(unittest.TestCase):

    def test_write_o8_is_l004_at_the_reference(self):
        src = 'search synth\nsolid().write(o8)'
        self.assertEqual(('L004', 2, 15), parse_error(src))
        self.assertIn("'o8' is out of range; expected o0-o7",
                      error_message(src))

    def test_lexer_rejects_o8_before_the_parser_runs(self):
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('write(o8)')
        self.assertEqual('L004', ctx.exception.diagnostic['code'])

    def test_o9_is_also_l004(self):
        self.assertEqual('L004',
                         parse_error('search synth\nsolid().write(o9)')[0])

    def test_in_range_output_ref_is_not_l004(self):
        toks = lex('write(o7)')
        self.assertEqual(TokenType.OUTPUT_REF, toks[2].type)
        self.assertEqual('o7', toks[2].lexeme)


if __name__ == '__main__':
    unittest.main()
