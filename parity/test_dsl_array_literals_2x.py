"""Array literal edge cases in the 2.x DSL frontend: empty, nested, trailing commas.

Offline parity checks for the ported parser (`td/noisemaker/compiler/lang/parser.py`)
against the canonical 2.x rules:

  * `reference/01-dsl-frontend.md` §4.5 — `LBRACKET` builds
    `{type:'ArrayLiteral', elements, loc:{line,col}}` by consuming `[`, then
    comma-separated `parseArg()` elements until `]`, throwing `Expected ']'` when
    the bracket is missing. No rule accepts a comma that is not followed by an
    element, so a trailing comma inside a literal is a `P001` on the `]`.
  * `reference/01-dsl-frontend.md` §4.2 — a call argument list *does* allow a
    trailing comma: after `COMMA`, `break if RPAREN` (step 4, both the keyword
    and the positional branch).
  * `reference/02-validator.md` §6 — an `ArrayLiteral` argument for a non-color,
    non-surface parameter becomes a numeric array, `argSources[key]='array'`,
    with one `S002` and a `0` placeholder per non-`Number` element.

So `[]` must parse as a real zero-element node (not an absent argument), nesting
must survive as nested `ArrayLiteral` nodes rather than being flattened, a
trailing comma must be accepted in `f(a,)` yet rejected in `[a,]`, and elisions
(`[,]`, `[1,,2]`) must fail rather than yield a shorter or padded array.

Python stdlib unittest only: no TouchDesigner, no node, no browser.
"""

import sys
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def parse_program(body):
    """Parse `body` as the single statement of a `search synth` program."""
    return parse(lex('search synth\n%s\n' % body), registry())


def media_node(body):
    """Return the parsed `imageSize` keyword argument of a media() statement.

    `imageSize` is a vec2 parameter, i.e. inside the "any non-color/surface
    type" scope of the reference's ArrayLiteral rule (02 §6).
    """
    chain = parse_program(body)['plans'][0]['chain'][0]
    return (chain.get('kwargs') or {}).get('imageSize')


def parse_error(body):
    """Return (code, line, col) for the first diagnostic, or None if accepted."""
    try:
        parse_program(body)
    except DslSyntaxError as err:
        diag = err.diagnostic
        loc = diag['location']
        return (diag['code'], loc['line'], loc['column'])
    return None


def error_message(body):
    try:
        parse_program(body)
    except DslSyntaxError as err:
        return err.message
    return ''


def validated_image_size(body):
    """Validate a media() program, returning (diagnostics, value, argSources)."""
    graph = validate(parse_program(body), registry())
    diag = [(d['code'], d['location']) for d in graph['diagnostics']]
    step = graph['plans'][0]['chain'][0]
    return diag, step['args'].get('imageSize'), step.get('argSources')


class EmptyArrayLiteralTest(unittest.TestCase):

    def test_empty_literal_is_a_zero_element_node(self):
        node = media_node('media(imageSize: []).write(o0)')
        self.assertEqual('ArrayLiteral', node['type'])
        self.assertEqual([], node['elements'])

    def test_loc_marks_the_opening_bracket_of_the_empty_literal(self):
        # `media(imageSize: ` is 17 characters, so the `[` starts at column 18.
        self.assertEqual({'line': 2, 'col': 18}, media_node('media(imageSize: []).write(o0)')['loc'])

    def test_whitespace_and_newline_bodies_are_the_same_empty_literal(self):
        for body in ('media(imageSize: [ ]).write(o0)',
                     'media(imageSize: [\n]).write(o0)'):
            with self.subTest(body=body):
                node = media_node(body)
                self.assertEqual('ArrayLiteral', node['type'])
                self.assertEqual([], node['elements'])
                self.assertEqual({'line': 2, 'col': 18}, node['loc'])

    def test_empty_literal_validates_to_an_empty_array_not_a_default(self):
        diag, value, sources = validated_image_size('media(imageSize: []).write(o0)')
        self.assertEqual([], diag)
        self.assertEqual([], value)
        self.assertEqual({'imageSize': 'array'}, sources)


class NestedArrayLiteralTest(unittest.TestCase):

    def test_nested_literal_builds_nested_nodes(self):
        node = media_node('media(imageSize: [[1, 2], [3, 4]]).write(o0)')
        self.assertEqual('ArrayLiteral', node['type'])
        self.assertEqual(2, len(node['elements']))
        for child, values in zip(node['elements'], ([1.0, 2.0], [3.0, 4.0])):
            self.assertEqual('ArrayLiteral', child['type'])
            self.assertEqual(values, [el['value'] for el in child['elements']])

    def test_nested_nodes_keep_their_own_bracket_positions(self):
        outer = media_node('media(imageSize: [[1, 2], [3, 4]]).write(o0)')
        self.assertEqual({'line': 2, 'col': 18}, outer['loc'])
        self.assertEqual([{'line': 2, 'col': 19}, {'line': 2, 'col': 27}],
                         [child['loc'] for child in outer['elements']])
        self.assertEqual([[20, 23], [28, 31]],
                         [[el['loc']['col'] for el in child['elements']]
                          for child in outer['elements']])

    def test_singly_nested_empty_literal_stays_nested(self):
        node = media_node('media(imageSize: [[]]).write(o0)')
        self.assertEqual(1, len(node['elements']))
        self.assertEqual('ArrayLiteral', node['elements'][0]['type'])
        self.assertEqual([], node['elements'][0]['elements'])

    def test_nested_literal_is_reported_per_element_not_flattened(self):
        diag, value, sources = validated_image_size(
            'media(imageSize: [[1, 2], [3, 4]]).write(o0)')
        self.assertEqual([('S002', {'line': 2, 'column': 19}),
                          ('S002', {'line': 2, 'column': 27})], diag)
        # One placeholder per offending element: never a flattened 4-vector,
        # and the parameter default is not substituted.
        self.assertEqual([0, 0], value)
        self.assertEqual({'imageSize': 'array'}, sources)

    def test_element_locations_hold_across_lines(self):
        node = media_node('media(imageSize: [\n  1,\n  2\n]).write(o0)')
        self.assertEqual({'line': 2, 'col': 18}, node['loc'])
        self.assertEqual([{'line': 3, 'col': 3}, {'line': 4, 'col': 3}],
                         [el['loc'] for el in node['elements']])


class TrailingCommaTest(unittest.TestCase):

    def test_call_argument_trailing_comma_is_accepted(self):
        self.assertIsNone(parse_error('blendMode(a0, b0, 0.5,).out(o0)'))

    def test_keyword_trailing_comma_is_accepted(self):
        self.assertIsNone(parse_error('media(imageSize: [1, 2],).write(o0)'))
        self.assertIsNone(parse_error('media(imageSize: [1, 2], alpha: 1,).write(o0)'))

    def test_keyword_trailing_comma_keeps_the_argument_value(self):
        diag, value, _ = validated_image_size('media(imageSize: [1, 2],).write(o0)')
        self.assertEqual([], diag)
        self.assertEqual([1.0, 2.0], value)

    def test_empty_literal_with_a_call_list_trailing_comma_is_accepted(self):
        self.assertIsNone(parse_error('media(imageSize: [],).write(o0)'))

    def test_trailing_comma_in_array_literal_is_rejected(self):
        # Accepted in the surrounding call list, rejected inside the literal:
        # the diagnostic lands on the `]` that follows the comma.
        self.assertEqual(('P001', 2, 24),
                         parse_error('media(imageSize: [1, 2,]).write(o0)'))
        self.assertIn('RBRACKET', error_message('media(imageSize: [1, 2,]).write(o0)'))

    def test_trailing_comma_in_nested_array_literal_is_rejected(self):
        self.assertEqual(('P001', 2, 25),
                         parse_error('media(imageSize: [[1, 2,], [3, 4]]).write(o0)'))

    def test_trailing_comma_at_the_end_of_a_multiline_literal_is_rejected(self):
        self.assertEqual(('P001', 5, 1),
                         parse_error('media(imageSize: [\n  1,\n  2,\n]).write(o0)'))

    def test_trailing_comma_in_a_let_array_literal_is_rejected(self):
        self.assertEqual(('P001', 2, 15), parse_error('let a = [1, 2,]'))

    def test_elided_elements_are_rejected(self):
        self.assertEqual(('P001', 2, 19), parse_error('media(imageSize: [,]).write(o0)'))
        self.assertEqual(('P001', 2, 21), parse_error('media(imageSize: [1,,2]).write(o0)'))

    def test_double_comma_in_call_list_is_rejected(self):
        self.assertEqual(('P001', 2, 25),
                         parse_error('media(imageSize: [1, 2],,).write(o0)'))

    def test_leading_comma_in_call_list_is_rejected(self):
        self.assertEqual(('P001', 2, 11), parse_error('blendMode(, a0, b0).out(o0)'))

    def test_unterminated_array_reports_a_missing_bracket_at_eof(self):
        self.assertEqual(('P001', 3, 1), parse_error('media(imageSize: [1, 2'))
        self.assertEqual("Expected ']' at line 3 col 1", error_message('media(imageSize: [1, 2'))


class AcceptedArrayValuesTest(unittest.TestCase):

    def test_flat_literal_values_reach_the_resolved_args(self):
        diag, value, _ = validated_image_size('media(imageSize: [1, 2]).write(o0)')
        self.assertEqual([], diag)
        self.assertEqual([1.0, 2.0], value)

    def test_signed_and_fractional_elements_keep_their_exact_value(self):
        _, value, _ = validated_image_size('media(imageSize: [-1, 2.5]).write(o0)')
        self.assertEqual([-1.0, 2.5], value)


class RobustnessTest(unittest.TestCase):

    def test_repeated_runs_give_identical_diagnostics(self):
        body = 'media(imageSize: [1, 2,]).write(o0)'
        first = parse_error(body)
        for _ in range(4):
            self.assertEqual(first, parse_error(body))

    def test_deeply_nested_literals_parse_without_hanging(self):
        depth = 120
        body = 'media(imageSize: ' + '[' * depth + '1' + ']' * depth + ').write(o0)'
        start = time.monotonic()
        try:
            self.assertIsNone(parse_error(body))
        finally:
            self.assertLess(time.monotonic() - start, 5.0)


if __name__ == '__main__':
    unittest.main()
