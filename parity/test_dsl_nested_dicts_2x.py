"""Object ("dict") literal edge cases in the 2.x DSL frontend: empty, nested,
trailing commas, duplicate keys.

Offline parity checks for the ported parser (`td/noisemaker/compiler/lang/parser.py`)
against the canonical 2.x rules:

  * `reference/01-dsl-frontend.md` §2.1 — `exprStartTokens` does NOT contain
    `LBRACE`. `{` is only a statement construct (block / subchain / maybe body),
    never an expression, so there is no object, map or dict literal in the DSL:
    every `{}` an author could write is a block, and a block cannot be used as a
    value.
  * `reference/01-dsl-frontend.md` §4.2 — keyword arguments are written
    `key: value` inside `(...)`. `parseKwarg` does
    `obj[key] = parseArg()`, i.e. a plain object assignment, so a repeated key
    silently overwrites the earlier value with the later one (no diagnostic) and
    keeps the first insertion position.
  * `reference/01-dsl-frontend.md` §4.2 step 4 — after `COMMA` in the keyword
    branch, `break if RPAREN`, so a trailing comma before `)` is accepted.
  * `reference/01-dsl-frontend.md` §7.4 — `subchain(name:/id:)` accepts only a
    `name` and an `id` string. It is the one argument object in the DSL that
    diagnoses repeats: `td/noisemaker/compiler/lang/diagnostics.py` registers
    `P009` ("Duplicate subchain argument key", warning), and the parser puts
    that warning on the `Subchain` node's `subchainArgumentDiagnostics` with
    last-value-wins.

So `{}` must be rejected with `P001` wherever a value is expected (it is a
block), `vec3(1,2,3,)`-style trailing commas must be accepted in keyword mode
but not in array literals, and duplicate keyword keys must resolve last-wins
without diagnostics while duplicate `subchain` keys must warn.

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
from noisemaker.compiler.lang.validator import validate  # noqa: E402

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def parse_program(body):
    """Parse `body` as the statements of a `search synth` program."""
    return parse(lex('search synth\n%s\n' % body), registry())


def call_node(body):
    return parse_program(body)['plans'][0]['chain'][0]


def parse_error(body):
    """Return (code, line, col) for the first error, or None if accepted."""
    try:
        parse_program(body)
    except DslSyntaxError as err:
        diag = err.diagnostic
        loc = diag['location']
        return (diag['code'], loc['line'], loc['column'])
    return None


def error_message(body):
    """Return the first error message, which ends with ' at line L col C'."""
    try:
        parse_program(body)
    except DslSyntaxError as err:
        return err.message
    return ''


def subchain_node(args):
    program = parse_program('solid().subchain(%s){ .noise() }.write(o0)' % args)
    return program['plans'][0]['chain'][1]


class EmptyObjectLiteralTest(unittest.TestCase):

    def test_empty_braces_after_equals_is_a_block_not_a_value(self):
        # `let a = ` is 8 characters, so the `{` sits at column 9.
        self.assertEqual(
            ('P001', 2, 9),
            parse_error('let a = {}'))

    def test_empty_braces_as_a_positional_argument_is_unexpected(self):
        self.assertEqual(
            ('P001', 2, 7),
            parse_error('solid({}).write(o0)'))
        self.assertTrue(
            error_message('solid({}).write(o0)').startswith('Unexpected token LBRACE'))

    def test_empty_braces_as_a_keyword_value_is_not_an_expression(self):
        # `solid(a: ` is 9 characters, so the `{` sits at column 10.
        self.assertEqual(
            ('P001', 2, 10),
            parse_error('solid(a: {}).write(o0)'))

    def test_empty_braces_inside_an_array_literal_are_unexpected(self):
        self.assertEqual(
            ('P001', 2, 11),
            parse_error('let a = [ {} ]'))

    def test_whitespace_between_braces_does_not_make_a_literal(self):
        self.assertEqual(
            ('P001', 2, 9),
            parse_error('let a = { }'))

    def test_empty_block_is_a_statement_body(self):
        program = parse_program('if (1) {}')
        self.assertEqual([], program['plans'][0]['then'])

    def test_call_without_keywords_has_no_kwargs_object(self):
        # `parseCall` sets `kwargs` only in keyword mode (01 §4.2 step 5).
        self.assertNotIn('kwargs', call_node('solid().write(o0)'))

    def test_keyword_mode_with_no_values_is_not_reachable(self):
        # `hsla()` parses as a zero-argument call, not an empty object literal.
        node = call_node('solid(color: hsla()).write(o0)')['kwargs']['color']
        self.assertEqual('Call', node['type'])
        self.assertEqual('hsla', node['name'])
        self.assertEqual([], node['args'])
        self.assertNotIn('kwargs', node)


class NestedObjectLiteralTest(unittest.TestCase):

    def test_nested_keyword_arguments_survive_as_nested_kwargs(self):
        color = call_node(
            'solid(color: hsl(h: 0.1, s: [1, 0.5], l: mixt(mix: 0.25))).write(o0)'
        )['kwargs']['color']
        self.assertEqual('Call', color['type'])
        self.assertEqual('hsl', color['name'])
        self.assertEqual(['h', 's', 'l'], list(color['kwargs']))
        self.assertEqual(0.1, color['kwargs']['h']['value'])
        self.assertEqual('ArrayLiteral', color['kwargs']['s']['type'])
        self.assertEqual([1.0, 0.5],
                         [e['value'] for e in color['kwargs']['s']['elements']])
        self.assertEqual('Call', color['kwargs']['l']['type'])
        self.assertEqual(0.25, color['kwargs']['l']['kwargs']['mix']['value'])

    def test_nested_value_locations_point_at_the_literal_not_the_key(self):
        color = call_node('solid(color: hsl(h: 0.1, s: 1, l: 0.5)).write(o0)')['kwargs']['color']
        # `solid(color: ` is 13 characters, so `hsl` starts at column 14 and
        # `h: 0.1`'s value at column 21.
        self.assertEqual({'line': 2, 'col': 14}, color['loc'])
        self.assertEqual({'line': 2, 'col': 21}, color['kwargs']['h']['loc'])
        self.assertEqual({'line': 2, 'col': 29}, color['kwargs']['s']['loc'])

    def test_three_levels_of_nesting_keep_their_own_keys(self):
        outer = call_node(
            'solid(color: outer(inner(x: 1), y: inner2(z: [1]))).write(o0)')['kwargs']['color']
        self.assertEqual(['y'], list(outer['kwargs']))
        inner2 = outer['kwargs']['y']
        self.assertEqual('inner2', inner2['name'])
        self.assertEqual(['z'], list(inner2['kwargs']))
        self.assertEqual('ArrayLiteral', inner2['kwargs']['z']['type'])

    def test_nested_sibling_calls_are_kept_separately(self):
        outer = call_node(
            'solid(color: outer(a: one(p: 1), b: two(q: 2))).write(o0)')['kwargs']['color']
        self.assertEqual(['a', 'b'], list(outer['kwargs']))
        self.assertEqual('one', outer['kwargs']['a']['name'])
        self.assertEqual('two', outer['kwargs']['b']['name'])
        self.assertEqual(1.0, outer['kwargs']['a']['kwargs']['p']['value'])
        self.assertEqual(2.0, outer['kwargs']['b']['kwargs']['q']['value'])

    def test_nested_object_does_not_leak_keys_to_the_parent(self):
        node = call_node('solid(color: hsl(h: 0.1, s: 1, l: 0.5)).write(o0)')
        self.assertEqual(['color'], list(node['kwargs']))
        self.assertNotIn('h', node['kwargs'])


class TrailingCommaTest(unittest.TestCase):

    def test_trailing_comma_before_rparen_is_accepted(self):
        node = call_node('solid(color: #fff, alpha: 0.5,).write(o0)')
        self.assertEqual(['color', 'alpha'], list(node['kwargs']))
        self.assertIsNone(parse_error('solid(color: #fff, alpha: 0.5,)'))

    def test_trailing_comma_in_a_nested_object_is_accepted(self):
        node = call_node('solid(color: hsl(h: 0.1,)).write(o0)')
        self.assertEqual(['h'], list(node['kwargs']['color']['kwargs']))

    def test_trailing_comma_in_a_value_changes_nothing(self):
        plain = call_node('solid(color: #ff0000, alpha: 0.5).write(o0)')
        trailing = call_node('solid(color: #ff0000, alpha: 0.5,).write(o0)')
        self.assertEqual(plain['kwargs'], trailing['kwargs'])

    def test_trailing_comma_in_an_array_literal_is_accepted(self):
        # ArrayLiteral allows an optional trailing comma before `]`.
        node = parse_program('let a = [1,2,]')['vars'][0]['expr']
        self.assertEqual([1.0, 2.0], [el['value'] for el in node['elements']])

    def test_empty_array_literal_has_no_trailing_comma_ambiguity(self):
        node = parse_program('let a = []')['vars'][0]['expr']
        self.assertEqual('ArrayLiteral', node['type'])
        self.assertEqual([], node['elements'])

    def test_comma_without_a_keyword_argument_is_a_syntax_error(self):
        # `solid(color: ` then `,` — the value slot has no expression.
        self.assertEqual(
            ('P001', 2, 14),
            parse_error('solid(color: ,).write(o0)'))

    def test_missing_value_after_key_reports_at_the_comma(self):
        # `solid(color: #fff, color:)` — `)` sits at column 26.
        self.assertEqual(
            ('P001', 2, 26),
            parse_error('solid(color: #fff, color:).write(o0)'))

    def test_subchain_trailing_comma_is_accepted(self):
        node = subchain_node('name: "a",')
        self.assertEqual('a', node['name'])
        self.assertIsNone(node.get('subchainArgumentDiagnostics'))


class DuplicateKeyTest(unittest.TestCase):

    def test_duplicate_call_keyword_is_last_value_wins(self):
        node = call_node('solid(color: #ff0000, color: #00ff00).write(o0)')
        self.assertEqual(['color'], list(node['kwargs']))
        self.assertEqual([0.0, 1.0, 0.0, 1.0], node['kwargs']['color']['value'])

    def test_duplicate_call_keyword_reports_no_diagnostic(self):
        program = parse_program('solid(alpha: 1, alpha: 2).write(o0)')
        node = program['plans'][0]['chain'][0]
        self.assertEqual(['alpha'], list(node['kwargs']))
        self.assertEqual(2.0, node['kwargs']['alpha']['value'])
        # The only collected diagnostic is the range check on alpha=2, i.e.
        # nothing about the repeated key.
        self.assertEqual(
            ['S002'],
            [d['code'] for d in validate(program, registry())['diagnostics']])

    def test_duplicate_key_keeps_first_position_and_takes_last_location(self):
        node = call_node('solid(alpha: 0.1, color: #fff, alpha: 0.9).write(o0)')
        self.assertEqual(['alpha', 'color'], list(node['kwargs']))
        self.assertEqual(0.9, node['kwargs']['alpha']['value'])
        self.assertEqual({'line': 2, 'col': 39}, node['kwargs']['alpha']['loc'])

    def test_duplicate_inside_nested_object_is_also_last_wins(self):
        color = call_node('solid(color: hsla(h: 0.5, s: 1, l: 0.5, a: 1, h: 0.9)).write(o0)')
        inner = color['kwargs']['color']['kwargs']
        self.assertEqual(['h', 's', 'l', 'a'], list(inner))
        self.assertEqual(0.9, inner['h']['value'])
        self.assertEqual({'line': 2, 'col': 50}, inner['h']['loc'])

    def test_duplicate_in_let_expression_is_last_wins(self):
        node = parse_program('let a = hsla(h: 0.5, h: 0.9)')['vars'][0]['expr']
        self.assertEqual(['h'], list(node['kwargs']))
        self.assertEqual(0.9, node['kwargs']['h']['value'])

    def test_three_duplicates_collapse_to_one_key(self):
        node = call_node('solid(alpha: 1, alpha: 2, alpha: 0.5).write(o0)')
        self.assertEqual(['alpha'], list(node['kwargs']))
        self.assertEqual(0.5, node['kwargs']['alpha']['value'])

    def test_duplicate_subchain_name_warns_and_last_value_wins(self):
        node = subchain_node('name: "a", name: "b"')
        self.assertEqual('b', node['name'])
        diags = node['subchainArgumentDiagnostics']
        self.assertEqual(['P009'], [d['code'] for d in diags])
        self.assertEqual('warning', diags[0]['severity'])
        self.assertEqual(
            "Duplicate subchain argument 'name' at line 2 col 29. The last value wins.",
            diags[0]['message'])
        # Reported at the second `name` key: `solid().subchain(` is 17 chars,
        # `name: "a", ` is 11 more.
        self.assertEqual({'line': 2, 'column': 29}, diags[0]['location'])

    def test_duplicate_subchain_id_warns_and_last_value_wins(self):
        node = subchain_node('id: "a", id: "b"')
        self.assertEqual('b', node['id'])
        self.assertEqual(['P009'],
                         [d['code'] for d in node['subchainArgumentDiagnostics']])

    def test_duplicate_subchain_warning_reaches_validation(self):
        program = parse_program(
            'solid().subchain(name: "a", name: "b"){ .noise() }.write(o0)')
        codes = [d['code'] for d in validate(program, registry())['diagnostics']]
        self.assertIn('P009', codes)

    def test_distinct_subchain_keys_do_not_warn(self):
        node = subchain_node('name: "a", id: "b"')
        self.assertEqual('a', node['name'])
        self.assertEqual('b', node['id'])
        self.assertIsNone(node.get('subchainArgumentDiagnostics'))


if __name__ == '__main__':
    unittest.main()
