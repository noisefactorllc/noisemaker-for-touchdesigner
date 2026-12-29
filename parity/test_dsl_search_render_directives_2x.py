"""`search` directive ordering/duplication and `render(oN)` argument edge cases.

Contract (`reference/01-dsl-frontend.md` §3.1, §3.2, §3.3.1) as ported by
`td/noisemaker/compiler/lang/parser.py`:

  * §3.2 — `search a, b, c` keeps namespaces in source order
    (`programSearchOrder = namespaces`, `imports` mirrors it, `default` is
    `namespaces[0]`), with no sorting or de-duplication.
  * §3.2 step 1 — a second `search` raises P004 "Only one search directive is
    allowed per program", and that check precedes namespace validation.
  * §3.1c — `search` after any statement raises P004 "'search' directive must
    appear before other statements"; §3.3.1 — `search` inside a statement
    raises P004 "'search' directive is only allowed at the start of the
    program". `render` terminates the program, so a later `search` is trailing
    input (P001), not an ordering error.
  * §3.2 steps 3/5 — the token after `search` and after each comma must be a
    namespace token, else P004 "Expected namespace identifier after
    search/after comma"; an unregistered name raises P004 "Invalid namespace
    'X'". A trailing comma therefore never silently absorbs the following
    statement across a newline.
  * §3.1 — `parseRenderDirective` requires `(`, an `OUTPUT_REF` ("Expected
    output reference in render()"), then `)` ("Expect ')'").

Non-vacuity: every rejection asserts the diagnostic code AND the line/column
of the offending token AND the message fragment, so a rejection produced by an
unrelated failure (e.g. the chain parser hitting `Expect '('`) cannot pass.
Accepting cases assert the namespace metadata and the OutputRef node.

Python stdlib unittest only: no pytest, no TouchDesigner runtime, no node, no
NM_REFERENCE_ROOT.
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

# A chain statement the parser cannot satisfy: if a directive rejection ever
# falls through to the statement parser it reports this instead.
_CHAIN_FALLTHROUGH = "Expect '('"

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def parse_source(src):
    return parse(lex(src), registry())


def diagnostic(src):
    """(code, line, column, message) of the first error, or None if accepted."""
    try:
        parse_source(src)
    except DslSyntaxError as err:
        diag = err.diagnostic
        loc = diag['location'] or {}
        return (diag['code'], loc.get('line'), loc.get('column'), err.message)
    return None


class _DirectiveTestCase(unittest.TestCase):

    def accept(self, src):
        try:
            return parse_source(src)
        except DslSyntaxError as err:
            self.fail('%r was rejected: %s' % (src, err.message))

    def reject(self, src, code, line, column, fragment):
        got = diagnostic(src)
        self.assertIsNotNone(got, '%r was accepted but must be rejected' % src)
        got_code, got_line, got_col, message = got
        self.assertEqual(code, got_code, '%r: %s' % (src, message))
        self.assertEqual((line, column), (got_line, got_col),
                         '%r reported at the wrong token: %s' % (src, message))
        self.assertIn(fragment, message)
        self.assertNotIn(_CHAIN_FALLTHROUGH, message,
                         '%r fell through to the chain parser: %s' % (src, message))


class MultiNamespaceSearchTest(_DirectiveTestCase):
    """`search a, b, c` parses cleanly and preserves source order."""

    SRC = 'search synth, filter, mixer\nsolid().write(o0)\n'

    def test_three_namespaces_parse_cleanly_in_order(self):
        program = self.accept(self.SRC)
        self.assertEqual(['synth', 'filter', 'mixer'],
                         program['namespace']['searchOrder'])

    def test_imports_mirror_the_search_order(self):
        program = self.accept(self.SRC)
        self.assertEqual(
            [{'name': n, 'source': 'search', 'explicit': True}
             for n in ('synth', 'filter', 'mixer')],
            program['namespace']['imports'])

    def test_first_namespace_is_the_default(self):
        program = self.accept(self.SRC)
        self.assertEqual(
            {'name': 'synth', 'source': 'search', 'explicit': True},
            program['namespace']['default'])

    def test_order_is_not_sorted_or_deduplicated(self):
        program = self.accept(
            'search mixer, filter, synth, filter\nsolid().write(o0)\n')
        self.assertEqual(['mixer', 'filter', 'synth', 'filter'],
                         program['namespace']['searchOrder'])
        self.assertEqual(4, len(program['namespace']['imports']))
        self.assertEqual('mixer', program['namespace']['default']['name'])

    def test_single_namespace_program_is_accepted(self):
        program = self.accept('search synth\nsolid().write(o0)\n')
        self.assertEqual(['synth'], program['namespace']['searchOrder'])
        self.assertEqual(1, len(program['plans']))


class DuplicateSearchTest(_DirectiveTestCase):
    """A second `search` raises P004 'Only one search directive ...'."""

    def test_second_search_is_rejected(self):
        self.reject('search synth\nsearch filter\n',
                    'P004', 2, 1, 'Only one search directive is allowed per program')

    def test_second_search_is_reported_at_its_own_keyword(self):
        self.reject('search synth;\n\n   search filter\n',
                    'P004', 3, 4, 'Only one search directive is allowed per program')

    def test_duplicate_is_checked_before_namespace_validity(self):
        # `bogus` is not a namespace: the duplicate guard must win.
        self.reject('search synth\nsearch bogus\n',
                    'P004', 2, 1, 'Only one search directive is allowed per program')

    def test_duplicate_is_checked_before_missing_namespace(self):
        self.reject('search synth\nsearch\n',
                    'P004', 2, 1, 'Only one search directive is allowed per program')

    def test_duplicate_is_not_reported_as_a_chain_error(self):
        self.reject('search synth\nsearch filter\nnoise().write(o0)\n',
                    'P004', 2, 1, 'Only one search directive is allowed per program')


class SearchOrderingTest(_DirectiveTestCase):
    """`search` after a statement is out of order (P004)."""

    def test_search_after_a_chain_is_out_of_order(self):
        self.reject('search synth\nnoise().write(o0)\nsearch filter\n',
                    'P004', 3, 1, "'search' directive must appear before other statements")

    def test_search_after_a_let_is_out_of_order(self):
        self.reject('search synth\nlet a = noise()\nsearch filter\n',
                    'P004', 3, 1, "'search' directive must appear before other statements")

    def test_search_after_write3d_is_out_of_order(self):
        self.reject('search synth3d\nnoise3d().write3d(vol0, geo0)\nsearch filter3d\n',
                    'P004', 3, 1, "'search' directive must appear before other statements")

    def test_search_as_the_only_statement_is_out_of_order(self):
        self.reject('solid().write(o0)\nsearch synth\n',
                    'P004', 2, 1, "'search' directive must appear before other statements")

    def test_search_inside_a_block_is_only_allowed_at_the_start(self):
        self.reject('search synth\nif (1) { search filter }\n',
                    'P004', 2, 10, "'search' directive is only allowed at the start of the program")

    def test_search_after_render_is_trailing_input(self):
        # `render` terminates the program (reference/01 §3.1d), so this is not
        # an ordering rejection but unparsed trailing input.
        self.reject('search synth\nrender(o0)\nsearch filter\n',
                    'P001', 3, 1, 'Expected end of input')

    def test_valid_order_still_parses(self):
        program = self.accept(
            'search synth, filter\nlet a = noise()\nsolid().write(o0)\n')
        self.assertEqual(['synth', 'filter'], program['namespace']['searchOrder'])
        self.assertEqual(1, len(program['vars']))
        self.assertEqual(1, len(program['plans']))


class MalformedSearchTest(_DirectiveTestCase):
    """Empty, trailing-comma and unknown-namespace `search` raise P004."""

    def test_empty_search_at_end_of_input(self):
        self.reject('search', 'P004', 1, 7,
                    'Expected namespace identifier after search')

    def test_empty_search_before_a_newline(self):
        # The value position is the token after `search`, wherever it starts.
        self.reject('search\nsearch synth\n', 'P004', 2, 1,
                    'Expected namespace identifier after search')

    def test_trailing_comma_at_end_of_input(self):
        self.reject('search synth,', 'P004', 1, 14,
                    'Expected namespace identifier after comma')

    def test_trailing_comma_then_newline_reports_end_of_input(self):
        self.reject('search synth,\n', 'P004', 2, 1,
                    'Expected namespace identifier after comma')

    def test_double_comma(self):
        self.reject('search synth,,\n', 'P004', 1, 14,
                    'Expected namespace identifier after comma')

    def test_trailing_comma_does_not_swallow_a_chain_across_the_newline(self):
        # `noise` must not be silently accepted as a namespace: it is taken as
        # the namespace slot and rejected by the namespace whitelist.
        self.reject('search synth,\nnoise().write(o0)\n', 'P004', 2, 1,
                    "Invalid namespace 'noise'")

    def test_number_after_trailing_comma_is_not_a_namespace(self):
        self.reject('search synth,\n0\n', 'P004', 2, 1,
                    'Expected namespace identifier after comma')

    def test_unknown_namespace_is_rejected(self):
        self.reject('search bogus\n', 'P004', 1, 8, "Invalid namespace 'bogus'")

    def test_unknown_namespace_after_comma_is_rejected(self):
        self.reject('search synth, bogus\n', 'P004', 1, 15,
                    "Invalid namespace 'bogus'")

    def test_namespace_names_are_case_sensitive(self):
        self.reject('search synth, SYNTH\n', 'P004', 1, 15,
                    "Invalid namespace 'SYNTH'")

    def test_first_bad_namespace_wins(self):
        self.reject('search bogus, synth\n', 'P004', 1, 8,
                    "Invalid namespace 'bogus'")


class RenderDirectiveTest(_DirectiveTestCase):
    """`render(oN)` accepts any OutputRef; malformed forms are diagnosed."""

    def test_render_o7_yields_an_output_ref(self):
        program = self.accept('search synth\nrender(o7)\n')
        self.assertEqual({'type': 'OutputRef', 'name': 'o7'}, program['render'])
        self.assertEqual([], program['plans'])

    def test_render_o0_yields_an_output_ref(self):
        program = self.accept('search synth\nsolid().write(o0)\nrender(o0)\n')
        self.assertEqual({'type': 'OutputRef', 'name': 'o0'}, program['render'])

    def test_render_non_reference_is_expected_output_reference(self):
        for src in ('search synth\nrender(foo)\n',
                    'search synth\nrender(noise)\n',
                    'search synth\nrender("o0")\n',
                    'search synth\nrender(7)\n'):
            self.reject(src, 'P005', 2, 8,
                        'Expected output reference in render()')

    def test_render_without_argument_is_expected_output_reference(self):
        self.reject('search synth\nrender()\n', 'P005', 2, 8,
                    'Expected output reference in render()')

    def test_render_empty_argument_is_reported_after_whitespace(self):
        self.reject('search synth\nrender( )\n', 'P005', 2, 9,
                    'Expected output reference in render()')

    def test_render_two_arguments_is_expected_closing_paren(self):
        # Reported at the comma: the first token that is not `)`.
        self.reject('search synth\nrender(o0, o1)\n', 'P002', 2, 10, "Expect ')'")

    def test_render_missing_closing_paren(self):
        self.reject('search synth\nrender(o0\n', 'P002', 3, 1, "Expect ')'")

    def test_render_terminates_the_program(self):
        self.reject('search synth\nrender(o7)\nnoise().write(o0)\n',
                    'P001', 3, 1, 'Expected end of input')

    def test_render_trailing_comment_is_kept(self):
        program = self.accept('search synth\nrender(o7) // final\n')
        self.assertEqual({'type': 'OutputRef', 'name': 'o7'}, program['render'])
        self.assertEqual(['// final'], program['trailingComments'])


if __name__ == '__main__':
    unittest.main()
