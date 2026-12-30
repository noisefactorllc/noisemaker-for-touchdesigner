"""Array literal edge cases in the 2.x DSL frontend: empty, nested, trailing commas.

Offline parity checks for the ported parser (`td/noisemaker/compiler/lang/parser.py`)
against the canonical 2.x frontend (`shaders/src/lang/parser.js`, parseArray in the
`LBRACKET` branch):

  * `[]` builds `{type:'ArrayLiteral', elements:[], loc:{line,col}}` — a real
    zero-element node, not an absent argument.
  * Elements are comma-separated `parseArg()` expressions: numbers, unary and
    arithmetic expressions, strings, hex colors, and nested array literals that
    stay nested rather than being flattened.
  * A trailing comma before `]` is accepted (`[1, 2,]`, `[[1,],]`); an elided
    element is not (`[,]`, `[1,,2]`).
  * Comments before an element and before the closing `]` do not break parsing.
  * An unclosed `[` or a missing comma/closing delimiter raises `P001`
    ("Expected ']' at line L col C").
  * `reference/02-validator.md` §6 — an `ArrayLiteral` argument for a non-color,
    non-surface parameter becomes a numeric array, `argSources[key]='array'`,
    with one `S002` and a `0` placeholder per non-`Number` element.
  * A non-finite `Number` element (`[1/0]`, `[0/0]`) rejects the whole literal:
    one `S002` per offending element, and the parameter's default instead of
    the array — unless the offence is nested, which is a plain non-`Number`.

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


def values(node):
    """Element values of an all-flat numeric ArrayLiteral."""
    return [el['value'] for el in node['elements']]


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


class ElementExpressionsTest(unittest.TestCase):

    def test_flat_literal_values_reach_the_resolved_args(self):
        diag, value, _ = validated_image_size('media(imageSize: [1, 2]).write(o0)')
        self.assertEqual([], diag)
        self.assertEqual([1.0, 2.0], value)

    def test_signed_fractional_and_folded_expressions(self):
        node = media_node('media(imageSize: [1, -2, 2.5, Math.PI, (1 + 2) * 3]).write(o0)')
        self.assertEqual([1.0, -2.0, 2.5, 3.141592653589793, 9.0], values(node))

    def test_string_and_hex_color_elements_are_kept_in_order(self):
        node = media_node('media(imageSize: [#ff0000, "a", 1]).write(o0)')
        self.assertEqual(['Color', 'String', 'Number'],
                         [el['type'] for el in node['elements']])
        self.assertEqual([1.0, 0.0, 0.0, 1.0], node['elements'][0]['value'])
        self.assertEqual('a', node['elements'][1]['value'])
        self.assertEqual(1.0, node['elements'][2]['value'])


class NonFiniteElementTest(unittest.TestCase):
    """A non-finite NUMBER element rejects the whole literal (02 §6).

    Same contract vecN() uses: one `S002` per offending element, naming the
    value and pointing at that element, and the parameter's own default in
    place of the array (never a partial array, never `0`).
    """

    def test_infinite_element_reports_once_and_falls_back_to_the_default(self):
        diag, value, sources = validated_image_size('media(imageSize: [1/0, 2]).write(o0)')
        self.assertEqual(1, len(diag))
        code, loc = diag[0]
        self.assertEqual('S002', code)
        self.assertEqual({'line': 2, 'column': 19}, loc)
        # Not `[0, 2.0]` and not a truncated literal: the default stands in.
        self.assertEqual([1024, 1024], value)
        self.assertIsNone(sources)

    def test_non_finite_element_names_the_offending_value(self):
        for body, identifier in (('media(imageSize: [1/0]).write(o0)', 'Infinity'),
                                 ('media(imageSize: [-1/0]).write(o0)', '-Infinity'),
                                 ('media(imageSize: [0/0]).write(o0)', '[Number]'),
                                 ('media(imageSize: [1e400]).write(o0)', 'Infinity')):
            with self.subTest(body=body):
                graph = validate(parse_program(body), registry())
                diags = graph['diagnostics']
                self.assertEqual(1, len(diags))
                self.assertEqual('S002', diags[0]['code'])
                self.assertEqual(identifier, diags[0]['identifier'])
                self.assertIn('requires a finite number', diags[0]['message'])

    def test_nan_element_identifier_matches_the_vec_constructor_form(self):
        # `vec2(0/0, 1)` and a `[0/0]` element label the value the same way,
        # so a consumer cannot tell the two spellings apart by identifier.
        def identifiers(body):
            graph = validate(parse_program(body), registry())
            return [(d['code'], d['identifier']) for d in graph['diagnostics']]
        self.assertEqual(identifiers('media(imageSize: vec2(0/0, 1)).write(o0)'),
                         identifiers('media(imageSize: [0/0]).write(o0)'))

    def test_each_non_finite_element_is_reported_in_element_order(self):
        graph = validate(parse_program('media(imageSize: [1/0, 2/0]).write(o0)'),
                         registry())
        self.assertEqual([('S002', 19), ('S002', 24)],
                         [(d['code'], d['location']['column'])
                          for d in graph['diagnostics']])

    def test_non_finite_element_wins_over_a_later_non_number_element(self):
        graph = validate(parse_program('media(imageSize: [1/0, true]).write(o0)'),
                         registry())
        self.assertEqual(['Argument out of range', 'Array element must be a number'],
                         [d['message'].split(' for ')[0] for d in graph['diagnostics']])
        self.assertEqual([1024, 1024], graph['plans'][0]['chain'][0]['args']['imageSize'])

    def test_non_finite_inside_a_nested_literal_is_only_a_non_number_element(self):
        # Nesting is not flattened, so the inner `[1/0]` is not a Number
        # element of the outer list: one "must be a number", not a fallback.
        diag, value, sources = validated_image_size('media(imageSize: [[1/0]]).write(o0)')
        self.assertEqual([('S002', {'line': 2, 'column': 19})], diag)
        self.assertEqual([0], value)
        self.assertEqual({'imageSize': 'array'}, sources)

    def test_all_finite_literal_is_unaffected(self):
        diag, value, sources = validated_image_size('media(imageSize: [1.5, -0.0]).write(o0)')
        self.assertEqual([], diag)
        self.assertEqual([1.5, -0.0], value)
        self.assertEqual({'imageSize': 'array'}, sources)


class NestedArrayLiteralTest(unittest.TestCase):

    def test_nested_literal_builds_nested_nodes(self):
        outer = media_node('media(imageSize: [[1, 2], [3, 4]]).write(o0)')
        self.assertEqual('ArrayLiteral', outer['type'])
        self.assertEqual(2, len(outer['elements']))
        for child, expected in zip(outer['elements'], ([1.0, 2.0], [3.0, 4.0])):
            self.assertEqual('ArrayLiteral', child['type'])
            self.assertEqual(expected, values(child))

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

    def test_triple_nesting_survives(self):
        outer = media_node('media(imageSize: [[1, [2, 3]]]).write(o0)')
        mid = outer['elements'][0]
        self.assertEqual([1.0, None], [el.get('value') for el in mid['elements']])
        self.assertEqual([2.0, 3.0], values(mid['elements'][1]))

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

    def test_trailing_comma_before_the_closing_bracket_is_accepted(self):
        for body, expected in (
                ('media(imageSize: [1,]).write(o0)', [1.0]),
                ('media(imageSize: [1, 2,]).write(o0)', [1.0, 2.0]),
                ('media(imageSize: [1, 2, ]).write(o0)', [1.0, 2.0]),
                ('media(imageSize: [\n  1,\n  2,\n]).write(o0)', [1.0, 2.0])):
            with self.subTest(body=body):
                self.assertIsNone(parse_error(body))
                self.assertEqual(expected, values(media_node(body)))

    def test_trailing_comma_in_a_nested_literal_is_accepted(self):
        outer = media_node('media(imageSize: [[1, 2,], [3, 4]]).write(o0)')
        self.assertEqual([1.0, 2.0], values(outer['elements'][0]))
        self.assertEqual([3.0, 4.0], values(outer['elements'][1]))

    def test_trailing_comma_after_an_empty_nested_literal_is_accepted(self):
        outer = media_node('media(imageSize: [[],]).write(o0)')
        self.assertEqual(1, len(outer['elements']))
        self.assertEqual([], outer['elements'][0]['elements'])

    def test_trailing_comma_in_a_let_array_literal_is_accepted(self):
        ast = parse_program('let a = [1, 2,]')
        self.assertEqual([1.0, 2.0], values(ast['vars'][0]['expr']))

    def test_trailing_comma_validates_to_the_same_values(self):
        diag, value, _ = validated_image_size('media(imageSize: [1, 2,]).write(o0)')
        self.assertEqual([], diag)
        self.assertEqual([1.0, 2.0], value)

    def test_elided_elements_are_rejected(self):
        # An elision is `,` followed by `,` or `]` where an element belongs.
        self.assertEqual(('P001', 2, 19), parse_error('media(imageSize: [,]).write(o0)'))
        self.assertEqual(('P001', 2, 21), parse_error('media(imageSize: [1,,2]).write(o0)'))
        self.assertEqual(('P001', 2, 21), parse_error('media(imageSize: [1,,]).write(o0)'))

    def test_double_comma_in_call_list_is_rejected(self):
        self.assertEqual(('P001', 2, 25),
                         parse_error('media(imageSize: [1, 2],,).write(o0)'))

    def test_leading_comma_in_call_list_is_rejected(self):
        self.assertEqual(('P001', 2, 11), parse_error('blendMode(, a0, b0).out(o0)'))


class CommentsInArrayLiteralTest(unittest.TestCase):

    def test_line_comments_before_elements_do_not_break_parsing(self):
        body = 'media(imageSize: [\n  // first\n  1,\n  // second\n  2\n]).write(o0)'
        self.assertIsNone(parse_error(body))
        self.assertEqual([1.0, 2.0], values(media_node(body)))

    def test_comment_before_the_closing_bracket_does_not_break_parsing(self):
        for body in ('media(imageSize: [1, 2\n  // done\n]).write(o0)',
                     'media(imageSize: [/* done */]).write(o0)'):
            with self.subTest(body=body):
                self.assertIsNone(parse_error(body))

    def test_comments_around_the_commas_do_not_break_parsing(self):
        for body, expected in (
                ('media(imageSize: [1 /* two */, 2]).write(o0)', [1.0, 2.0]),
                ('media(imageSize: [1, /* two */ 2]).write(o0)', [1.0, 2.0]),
                ('media(imageSize: [1 /* two */,]).write(o0)', [1.0])):
            with self.subTest(body=body):
                self.assertIsNone(parse_error(body))
                self.assertEqual(expected, values(media_node(body)))

    def test_comment_between_the_trailing_comma_and_the_bracket(self):
        # The comment is collected after the COMMA and before the `]` that ends
        # the list, so it neither starts nor elides an element.
        for body, expected in (
                ('media(imageSize: [1, /* c */]).write(o0)', [1.0]),
                ('media(imageSize: [1, 2, /* c */]).write(o0)', [1.0, 2.0]),
                ('media(imageSize: [1, // c\n]).write(o0)', [1.0]),
                ('media(imageSize: [[1, /* c */],]).write(o0)', [None])):
            with self.subTest(body=body):
                self.assertIsNone(parse_error(body))
                self.assertEqual(expected, [el.get('value') for el in
                                            media_node(body)['elements']])

    def test_comment_only_body_after_a_comma_is_still_an_elision(self):
        # `[1, /* c */ ,]` has a second COMMA where an element belongs.
        self.assertEqual(('P001', 2, 30),
                         parse_error('media(imageSize: [1, /* c */ ,]).write(o0)'))

    def test_element_locations_survive_interleaved_comments(self):
        node = media_node('media(imageSize: [1,\n  /* c */\n  2]).write(o0)')
        self.assertEqual([{'line': 2, 'col': 19}, {'line': 4, 'col': 3}],
                         [el['loc'] for el in node['elements']])


class UnclosedBracketDiagnosticTest(unittest.TestCase):

    def test_unclosed_array_reports_a_missing_bracket_at_eof(self):
        self.assertEqual(('P001', 3, 1), parse_error('media(imageSize: [1, 2'))
        self.assertEqual("Expected ']' at line 3 col 1",
                         error_message('media(imageSize: [1, 2'))

    def test_missing_comma_reports_p001_on_the_next_element(self):
        # After `1` the next token is `2`, not `,` and not `]`.
        self.assertEqual(('P001', 2, 21), parse_error('media(imageSize: [1 2]).write(o0)'))
        self.assertEqual("Expected ']' at line 2 col 21",
                         error_message('media(imageSize: [1 2]).write(o0)'))

    def test_unclosed_array_blames_the_enclosing_rparen(self):
        self.assertEqual(('P001', 2, 23), parse_error('media(imageSize: [1, 2).write(o0)'))
        self.assertEqual("Expected ']' at line 2 col 23",
                         error_message('media(imageSize: [1, 2).write(o0)'))

    def test_unclosed_nested_bracket_blames_the_outer_rparen(self):
        # The inner `]` is missing, so the outer list runs into the call's `)`.
        self.assertEqual(('P001', 2, 25), parse_error('media(imageSize: [[1, 2]).write(o0)'))
        self.assertEqual("Expected ']' at line 2 col 25",
                         error_message('media(imageSize: [[1, 2]).write(o0)'))

    def test_unclosed_literal_in_a_let_statement_is_p001(self):
        self.assertEqual(('P001', 3, 1), parse_error('let a = [1, 2'))

    def test_repeated_runs_give_identical_diagnostics(self):
        for body in ('media(imageSize: [1, 2]).write(o0)',
                     'media(imageSize: [1 2]).write(o0)'):
            with self.subTest(body=body):
                first = parse_error(body)
                for _ in range(4):
                    self.assertEqual(first, parse_error(body))


class RobustnessTest(unittest.TestCase):

    def test_deeply_nested_literals_parse_without_hanging(self):
        depth = 120
        body = 'media(imageSize: ' + '[' * depth + '1' + ']' * depth + ').write(o0)'
        start = time.monotonic()
        try:
            self.assertIsNone(parse_error(body))
        finally:
            self.assertLess(time.monotonic() - start, 5.0)

    def test_deeply_nested_literal_with_trailing_commas_parses(self):
        depth = 60
        body = 'media(imageSize: ' + '[' * depth + '1,' + ']' * depth + ').write(o0)'
        self.assertIsNone(parse_error(body))


if __name__ == '__main__':
    unittest.main()
