"""`search` directive ordering/duplication and `render()` argument edge cases in
the 2.x DSL frontend.

Offline parity checks for the ported parser (`td/noisemaker/compiler/lang/parser.py`)
against the canonical 2.x rules:

  * `reference/01-dsl-frontend.md` §3.2 — `parseSearchDirective` keeps the
    namespace list in source order: `programSearchOrder = namespaces`,
    `imports = namespaces.map(...)`, `default = namespaces[0]`. No sorting or
    de-duplication; a second `search` throws "Only one search directive is
    allowed per program" while `programSearchOrder !== null`.
  * `reference/01-dsl-frontend.md` §3.1c — a `search` seen after any plan,
    `let` or `render` throws "'search' directive must appear before other
    statements"; §3.3.1 — a `search` inside a statement throws "'search'
    directive is only allowed at the start of the program".
  * `reference/01-dsl-frontend.md` §3.2 steps 3 and 5 — after `search` or a
    comma the next token must be a namespace token, else "Expected namespace
    identifier after search/after comma"; an unknown name throws "Invalid
    namespace 'X' ... Valid namespaces: ...".
  * `reference/01-dsl-frontend.md` §3.1 — `parseRenderDirective` requires
    `OUTPUT_REF` ("Expected output reference in render()") then `expect RPAREN`
    ("Expect ')'"), and `render` terminates program parse.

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


class MultiNamespaceSearchTest(unittest.TestCase):

    def test_three_namespaces_parse_cleanly_in_source_order(self):
        program = parse_source('search synth, filter, mixer\nsolid().write(o0)')
        self.assertEqual(['synth', 'filter', 'mixer'],
                         program['namespace']['searchOrder'])

    def test_imports_mirror_the_search_order(self):
        program = parse_source('search synth, filter, mixer\nsolid().write(o0)')
        self.assertEqual(
            [{'name': n, 'source': 'search', 'explicit': True}
             for n in ('synth', 'filter', 'mixer')],
            program['namespace']['imports'])

    def test_default_namespace_is_the_first_one(self):
        program = parse_source('search synth, filter, mixer\nsolid().write(o0)')
        self.assertEqual(
            {'name': 'synth', 'source': 'search', 'explicit': True},
            program['namespace']['default'])

    def test_order_is_not_sorted_or_deduplicated(self):
        program = parse_source('search mixer, filter, synth\nsolid().write(o0)')
        self.assertEqual(['mixer', 'filter', 'synth'],
                         program['namespace']['searchOrder'])
        self.assertEqual('mixer', program['namespace']['default']['name'])

    def test_commas_may_have_no_surrounding_space(self):
        program = parse_source('search synth,filter,mixer\nsolid().write(o0)')
        self.assertEqual(['synth', 'filter', 'mixer'],
                         program['namespace']['searchOrder'])

    def test_single_namespace_has_no_comma(self):
        program = parse_source('search synth\nsolid().write(o0)')
        self.assertEqual(['synth'], program['namespace']['searchOrder'])
        self.assertEqual(
            [{'name': 'synth', 'source': 'search', 'explicit': True}],
            program['namespace']['imports'])

    def test_trailing_semicolons_are_consumed(self):
        program = parse_source('search synth;;;\nsolid().write(o0)')
        self.assertEqual(['synth'], program['namespace']['searchOrder'])
        self.assertEqual(1, len(program['plans']))

    def test_search_only_program_is_accepted(self):
        program = parse_source('search synth\n')
        self.assertEqual(['synth'], program['namespace']['searchOrder'])
        self.assertEqual([], program['plans'])
        self.assertIsNone(program['render'])


class DuplicateSearchTest(unittest.TestCase):

    def test_second_search_raises_only_one_allowed(self):
        src = 'search synth\nsearch filter\nsolid().write(o0)'
        self.assertEqual(('P004', 2, 1), parse_error(src))
        self.assertTrue(error_message(src).startswith(
            'Only one search directive is allowed per program'))

    def test_second_search_is_reported_at_the_second_keyword(self):
        src = 'search synth search filter\nsolid().write(o0)'
        self.assertEqual(('P004', 1, 14), parse_error(src))

    def test_duplicate_is_reported_before_the_namespace_is_validated(self):
        # `bogus` would be an invalid namespace; the duplicate wins.
        src = 'search synth\nsearch bogus\nsolid().write(o0)'
        self.assertEqual(('P004', 2, 1), parse_error(src))
        self.assertIn('Only one search directive', error_message(src))

    def test_duplicate_is_rejected_even_with_no_statements(self):
        self.assertEqual(('P004', 2, 1),
                         parse_error('search synth\nsearch filter\n'))


class SearchPositionTest(unittest.TestCase):

    def test_search_after_a_chain_statement_is_out_of_order(self):
        src = 'solid().write(o0)\nsearch synth'
        self.assertEqual(('P004', 2, 1), parse_error(src))
        self.assertEqual(
            "'search' directive must appear before other statements "
            'at line 2 col 1',
            error_message(src))

    def test_search_after_a_let_is_out_of_order(self):
        self.assertEqual(('P004', 2, 1),
                         parse_error('let a = 1\nsearch synth'))

    def test_search_inside_a_block_is_only_allowed_at_the_start(self):
        src = 'search synth\nif (1) { search filter }'
        self.assertEqual(('P004', 2, 10), parse_error(src))
        self.assertIn("'search' directive is only allowed at the start "
                      'of the program', error_message(src))

    def test_missing_search_is_reported(self):
        src = 'solid().write(o0)'
        self.assertEqual('P004', parse_error(src)[0])
        self.assertTrue(error_message(src).startswith(
            "Missing required 'search' directive"))

    def test_search_before_statements_still_parses(self):
        program = parse_source('search synth\nsolid().write(o0)')
        self.assertEqual(['synth'], program['namespace']['searchOrder'])
        self.assertEqual(1, len(program['plans']))


class InvalidNamespaceSearchTest(unittest.TestCase):

    def test_trailing_comma_at_end_of_input(self):
        self.assertEqual(('P004', 1, 14), parse_error('search synth,'))
        self.assertTrue(error_message('search synth,').startswith(
            'Expected namespace identifier after comma'))

    def test_trailing_comma_after_a_list(self):
        self.assertEqual(('P004', 1, 29),
                         parse_error('search synth, filter, mixer,'))

    def test_trailing_comma_swallows_the_next_statement(self):
        # The newline is not a separator: `solid` is taken as the namespace
        # slot, then rejected by the namespace whitelist.
        src = 'search synth,\nsolid().write(o0)'
        self.assertEqual(('P004', 2, 1), parse_error(src))
        self.assertIn("Invalid namespace 'solid'", error_message(src))

    def test_empty_search_has_no_namespace(self):
        self.assertEqual(('P004', 1, 7), parse_error('search'))
        self.assertTrue(error_message('search').startswith(
            'Expected namespace identifier after search'))

    def test_unknown_namespace_is_rejected(self):
        src = 'search bogus\nsolid().write(o0)'
        self.assertEqual(('P004', 1, 8), parse_error(src))
        self.assertIn("Invalid namespace 'bogus'", error_message(src))
        self.assertIn('Valid namespaces:', error_message(src))

    def test_unknown_namespace_after_comma_is_rejected(self):
        src = 'search synth, bogus\nsolid().write(o0)'
        self.assertEqual(('P004', 1, 15), parse_error(src))
        self.assertIn("Invalid namespace 'bogus'", error_message(src))


class RenderDirectiveTest(unittest.TestCase):

    def test_render_o7_yields_an_output_ref(self):
        program = parse_source('search synth\nrender(o7)')
        self.assertEqual({'type': 'OutputRef', 'name': 'o7'}, program['render'])

    def test_render_o0_is_also_accepted(self):
        program = parse_source('search synth\nrender(o0)')
        self.assertEqual({'type': 'OutputRef', 'name': 'o0'}, program['render'])

    def test_render_non_reference_is_expected_output_reference(self):
        src = 'search synth\nrender(foo)'
        self.assertEqual(('P005', 2, 8), parse_error(src))
        self.assertTrue(error_message(src).startswith(
            'Expected output reference in render()'))

    def test_render_without_argument_is_expected_output_reference(self):
        src = 'search synth\nrender()'
        self.assertEqual(('P005', 2, 8), parse_error(src))
        self.assertTrue(error_message(src).startswith(
            'Expected output reference in render()'))

    def test_render_two_arguments_is_expected_closing_paren(self):
        src = 'search synth\nrender(o0, o1)'
        self.assertEqual(('P002', 2, 10), parse_error(src))
        self.assertEqual("Expect ')' at line 2 col 10", error_message(src))

    def test_render_out_of_range_reference_is_a_lexer_error(self):
        src = 'search synth\nrender(o9)'
        self.assertEqual(('L004', 2, 8), parse_error(src))

    def test_render_terminates_the_program(self):
        src = 'search synth\nrender(o0)\nsolid().write(o0)'
        self.assertEqual(('P001', 3, 1), parse_error(src))
        self.assertTrue(error_message(src).startswith('Expected end of input'))

    def test_render_keeps_trailing_comments(self):
        program = parse_source('search synth\nrender(o0) // tail')
        self.assertEqual({'type': 'OutputRef', 'name': 'o0'}, program['render'])
        self.assertEqual(['// tail'], program['trailingComments'])


if __name__ == '__main__':
    unittest.main()
