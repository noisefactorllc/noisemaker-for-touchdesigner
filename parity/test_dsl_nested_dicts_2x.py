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

`subchain(iterations: N)` is the 2.x loop extension (the `iterations` field of
`passSpec` in `reference/09-authoritative-docs.md` §8.4, `int >= 1`) and is the
only argument that takes a NUMBER instead of a STRING. Like every keyword value
it is floored and clamped to 1, but a number token that lexes fine and still has
no integer value must be rejected as `P006` rather than escaping the parser.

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

    def test_doubled_comma_between_keyword_arguments_is_unexpected(self):
        # The keyword branch consumes one COMMA then expects the next key; a
        # second COMMA has no key to attach to. `solid(a: 1,,` — the stray
        # comma sits at column 12.
        self.assertEqual(
            ('P001', 2, 12),
            parse_error('solid(a: 1,, b: 2).write(o0)'))
        self.assertTrue(
            error_message('solid(a: 1,, b: 2).write(o0)')
            .startswith('Unexpected token COMMA'))

    def test_doubled_comma_inside_a_nested_object_is_unexpected(self):
        # `solid(color: hsl(h: 0.1,,` — the stray comma is at column 25.
        self.assertEqual(
            ('P001', 2, 25),
            parse_error('solid(color: hsl(h: 0.1,,)).write(o0)'))

    def test_doubled_comma_never_silently_drops_a_keyword(self):
        # Both spellings must fail; neither may yield a node with only `a`.
        self.assertIsNotNone(parse_error('solid(a: 1,, b: 2).write(o0)'))
        self.assertIsNotNone(parse_error('solid(a: 1, , b: 2).write(o0)'))

    def test_doubled_comma_in_an_array_literal_is_unexpected(self):
        # `let a = [1,,2]` — the stray comma is at column 12.
        self.assertEqual(('P001', 2, 12), parse_error('let a = [1,,2]'))

    def test_trailing_comma_inside_a_nested_array_value_is_accepted(self):
        inner = call_node(
            'solid(color: hsl(h: 0.1, s: [1, 2,])).write(o0)'
        )['kwargs']['color']['kwargs']['s']
        self.assertEqual('ArrayLiteral', inner['type'])
        self.assertEqual([1.0, 2.0], [e['value'] for e in inner['elements']])

    def test_missing_comma_between_keyword_arguments_is_a_close_paren_error(self):
        # `solid(a: 1 b: 2)` — the parser expects ')' where `b` sits (column 12).
        self.assertEqual(('P002', 2, 12), parse_error('solid(a: 1 b: 2).write(o0)'))

    def test_unterminated_nested_call_reports_the_outer_close_paren(self):
        # `solid(color: hsl(h: 0.1)` closes only the inner call; the outer call
        # then sees `.write` where its ')' belongs (column 26).
        self.assertEqual(
            ('P005', 2, 26),
            parse_error('solid(color: hsl(h: 0.1).write(o0)'))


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


class SubchainIterationsBoundaryTest(unittest.TestCase):
    """`iterations:` is the only NUMBER-valued keyword; it floors, clamps to 1,
    and must reject unrepresentable literals as P006 instead of raising
    OverflowError out of the parser."""

    def test_fractional_iterations_are_floored(self):
        self.assertEqual(3, subchain_node('iterations: 3.9')['iterations'])

    def test_zero_iterations_clamps_to_one(self):
        self.assertEqual(1, subchain_node('iterations: 0')['iterations'])

    def test_negative_iterations_is_rejected_before_clamping(self):
        # `-` lexes as MINUS, so a negative value is not a NUMBER token and the
        # iterations branch reports P006 at the MINUS rather than clamping it.
        self.assertEqual(
            ('P006', 2, 30),
            parse_error('solid().subchain(iterations: -1){ .noise() }.write(o0)'))
        self.assertEqual(
            ('P006', 2, 30),
            parse_error('solid().subchain(iterations: -0.5){ .noise() }.write(o0)'))

    def test_unrepresentable_literal_is_a_subchain_error_not_a_crash(self):
        # `iterations: ` starts at column 19, so `1e999` sits at column 30.
        self.assertEqual(
            ('P006', 2, 30),
            parse_error('solid().subchain(iterations: 1e999){ .noise() }.write(o0)'))
        self.assertTrue(
            error_message('solid().subchain(iterations: 1e999){ .noise() }.write(o0)')
            .startswith('Expected number value for subchain iterations'))

    def test_unrepresentable_negative_literal_is_a_subchain_error(self):
        # `-` is a separate MINUS token, so this is caught by the type check
        # rather than the finiteness guard; both paths must stay P006.
        self.assertEqual(
            ('P006', 2, 30),
            parse_error('solid().subchain(iterations: -1e999){ .noise() }.write(o0)'))

    def test_non_number_iterations_value_is_a_subchain_error(self):
        # A STRING is not accepted where a NUMBER is required.
        self.assertEqual(
            ('P006', 2, 30),
            parse_error('solid().subchain(iterations: "3"){ .noise() }.write(o0)'))

    def test_iterations_absent_leaves_the_field_unset(self):
        self.assertNotIn('iterations', subchain_node('name: "a"'))

    def test_duplicate_iterations_is_last_value_wins_without_warning(self):
        # Unlike name/id, `iterations` is not in the P009 repeat check.
        node = subchain_node('iterations: 2, iterations: 3')
        self.assertEqual(3, node['iterations'])
        self.assertIsNone(node.get('subchainArgumentDiagnostics'))

    def test_trailing_comma_after_iterations_is_accepted(self):
        self.assertEqual(2, subchain_node('iterations: 2,')['iterations'])

    def test_iterations_followed_by_a_string_keyword_keeps_both(self):
        node = subchain_node('iterations: 2, name: "x"')
        self.assertEqual(2, node['iterations'])
        self.assertEqual('x', node['name'])
        self.assertIsNone(node.get('subchainArgumentDiagnostics'))

    def test_hex_literal_is_not_a_number_token_for_iterations(self):
        # `#fff` lexes as HEX, so the required-NUMBER check fires even though
        # the lexeme is numeric-looking. The value sits at column 30.
        self.assertEqual(
            ('P006', 2, 30),
            parse_error('solid().subchain(iterations: #fff){ .noise() }.write(o0)'))

    def test_missing_iterations_value_is_a_subchain_error(self):
        self.assertEqual(
            ('P006', 2, 30),
            parse_error('solid().subchain(iterations: ){ .noise() }.write(o0)'))

    def test_unrepresentable_literal_on_a_later_line_keeps_its_location(self):
        # The guard reports the offending token, not the statement start.
        self.assertEqual(
            ('P006', 3, 30),
            parse_error('let a = 1\nsolid().subchain(iterations: 1e999){ .noise() }.write(o0)'))

    def test_unrepresentable_literal_inside_an_if_body_keeps_its_column(self):
        # `if (1) { solid().subchain(iterations: ` puts `1e999` at column 39.
        self.assertEqual(
            ('P006', 2, 39),
            parse_error('if (1) { solid().subchain(iterations: 1e999){ .noise() }.write(o0) }'))

    def test_second_duplicate_iterations_is_the_one_reported(self):
        # Last-wins means the *later* literal is the one that must be refused,
        # and it is reported at its own column rather than the first one's.
        self.assertEqual(
            ('P006', 2, 45),
            parse_error(
                'solid().subchain(iterations: 3, iterations: 1e999){ .noise() }.write(o0)'))

    def test_underflowing_literal_clamps_to_one_instead_of_failing(self):
        # `1e-999` underflows to 0.0, which is finite, so it is clamped to 1
        # rather than raised: the guard rejects only non-finite values.
        self.assertEqual(1, subchain_node('iterations: 1e-999')['iterations'])

    def test_denormal_literal_clamps_to_one(self):
        self.assertEqual(1, subchain_node('iterations: 5e-324')['iterations'])

    def test_uppercase_exponent_is_refused_like_its_lowercase_form(self):
        self.assertEqual(
            ('P006', 2, 30),
            parse_error('solid().subchain(iterations: 1E999){ .noise() }.write(o0)'))

    def test_subchain_parse_error_is_an_error_severity_not_a_warning(self):
        # P006 escapes as DslSyntaxError; it is never softened into the
        # node's warning list, so a caller that only reads diagnostics still
        # fails loudly.
        try:
            parse_program('solid().subchain(iterations: 1e999){ .noise() }.write(o0)')
        except DslSyntaxError as err:
            self.assertEqual('error', err.diagnostic['severity'])
        else:
            self.fail('1e999 iterations must not parse')


class KeywordCommaAndCommentBoundaryTest(unittest.TestCase):
    """Commas and comments around keyword values: a comment is a separator,
    an elided element is not, and a comma inside `[...]` is a close-bracket
    error rather than a close-paren one."""

    def test_comment_between_keyword_arguments_is_accepted(self):
        node = call_node('solid(a: 1, /*c*/ b: 2).write(o0)')
        self.assertEqual(['a', 'b'], list(node['kwargs']))

    def test_comment_before_a_keyword_value_is_accepted(self):
        self.assertEqual(1.0, call_node('solid(a: /*c*/ 1).write(o0)')
                         ['kwargs']['a']['value'])

    def test_comment_after_a_trailing_comma_is_accepted(self):
        node = call_node('solid(color: hsl(h: 0.1, /*c*/)).write(o0)')
        self.assertEqual(['h'], list(node['kwargs']['color']['kwargs']))

    def test_empty_array_literal_in_a_keyword_value_is_accepted(self):
        array = call_node('solid(a: []).write(o0)')['kwargs']['a']
        self.assertEqual('ArrayLiteral', array['type'])
        self.assertEqual([], array['elements'])

    def test_array_closed_by_a_paren_reports_the_paren_not_the_element(self):
        # `solid(a: [1,2,)` — trailing comma consumed, then ')' at column 15.
        self.assertEqual(('P001', 2, 15), parse_error('solid(a: [1,2,).write(o0)'))
        self.assertIn('RPAREN', error_message('solid(a: [1,2,).write(o0)'))

    def test_elided_element_in_a_nested_array_is_unexpected(self):
        # `solid(color: hsl(s: [1,,2]))` — the second comma is at column 24.
        self.assertEqual(
            ('P001', 2, 24),
            parse_error('solid(color: hsl(s: [1,,2])).write(o0)'))
        self.assertIn('COMMA', error_message('solid(color: hsl(s: [1,,2])).write(o0)'))

    def test_let_array_of_only_a_comment_has_no_elements(self):
        program = parse_program('let a = [ /*c*/ ]')
        expr = program['vars'][0]['expr']
        self.assertEqual('ArrayLiteral', expr['type'])
        self.assertEqual([], expr['elements'])


class NestingBudgetBoundaryTest(unittest.TestCase):
    """The frontend takes one nesting step per open argument list and per
    folded unary sign, and refuses the step past 512 with P001. Grouping and
    array brackets are not part of that budget, so they must not consume it.

    Reaching the 512-step budget needs more Python frames than the default
    limit allows, so each case runs under a raised limit that is restored
    afterwards; the budget itself is the parser's, not Python's.
    """

    def setUp(self):
        self._saved_limit = sys.getrecursionlimit()
        sys.setrecursionlimit(20000)
        self.addCleanup(sys.setrecursionlimit, self._saved_limit)

    @staticmethod
    def _nested_calls(depth):
        return 'solid(a: %s1%s).write(o0)' % ('f(' * depth, ')' * depth)

    def test_511_nested_argument_lists_are_accepted(self):
        self.assertIsNone(parse_error(self._nested_calls(511)))

    def test_512_nested_argument_lists_take_the_rejected_step(self):
        # The opening list is the rejected step, so 512 is one too many.
        self.assertEqual(('P001', 2), parse_error(self._nested_calls(512))[:2])
        self.assertTrue(
            error_message(self._nested_calls(512))
            .startswith('Maximum nesting of 512 exceeded'))

    def test_grouping_and_array_brackets_do_not_consume_the_budget(self):
        # 513 `(` and 513 `[` nest deeper than 512 lists yet stay accepted:
        # only argument lists and unary signs are counted.
        self.assertIsNone(parse_error('solid(a: %s1%s).write(o0)'
                                      % ('(' * 513, ')' * 513)))
        self.assertIsNone(parse_error('solid(a: %s1%s).write(o0)'
                                      % ('[' * 513, ']' * 513)))

    def test_nested_keyword_lists_share_the_same_budget(self):
        # Each `a: f(` opens a list, so the keyword form spends the budget too.
        self.assertIsNone(parse_error(
            'solid(%s1%s).write(o0)' % ('a: f(' * 511, ')' * 511)))
        self.assertEqual(
            ('P001', 2),
            parse_error('solid(%s1%s).write(o0)'
                        % ('a: f(' * 513, ')' * 513))[:2])


class UnarySignNestingBudgetTest(unittest.TestCase):
    """Unary signs spend the same 512-step budget as open argument lists, and
    each sign releases its step when it folds, so signs share the budget of the
    calls lexically enclosing them but never accumulate across siblings.

    Like `NestingBudgetBoundaryTest`, each case needs a raised Python limit;
    the budget under test is the parser's own.
    """

    def setUp(self):
        self._saved_limit = sys.getrecursionlimit()
        sys.setrecursionlimit(20000)
        self.addCleanup(sys.setrecursionlimit, self._saved_limit)

    def test_511_signs_ahead_of_a_value_are_accepted(self):
        self.assertIsNone(parse_error('solid(a: %s1).write(o0)' % ('- ' * 511)))

    def test_512_signs_ahead_of_a_value_take_the_rejected_step(self):
        # The 512th `-` is the step past the budget, reported at its own column.
        self.assertEqual(
            ('P001', 2, 1032),
            parse_error('solid(a: %s1).write(o0)' % ('- ' * 512)))
        self.assertTrue(
            error_message('solid(a: %s1).write(o0)' % ('- ' * 512))
            .startswith('Maximum nesting of 512 exceeded'))

    def test_plus_signs_spend_the_budget_too(self):
        self.assertIsNone(parse_error('solid(a: %s1).write(o0)' % ('+ ' * 511)))
        self.assertEqual(
            ('P001', 2, 1032),
            parse_error('solid(a: %s1).write(o0)' % ('+ ' * 512)))

    def test_signs_share_the_budget_of_the_enclosing_argument_list(self):
        # `noise(` already took one step, so 510 more signs fit and 511 do not.
        self.assertIsNone(parse_error('noise(outer(%s1)).write(o0)' % ('- ' * 510)))
        self.assertEqual(
            ('P001', 2),
            parse_error('noise(outer(%s1)).write(o0)' % ('- ' * 511))[:2])

    def test_signs_release_their_step_so_siblings_do_not_accumulate(self):
        # 500 + 500 signs are never held at once: the first argument's signs
        # have all folded before the second argument is parsed.
        self.assertIsNone(
            parse_error('vec2(%s1, %s2).write(o0)' % ('- ' * 500, '- ' * 500)))

    def test_grouping_parens_do_not_spend_the_sign_budget(self):
        self.assertIsNone(parse_error('solid(a: %s1%s).write(o0)'
                                      % ('(' * 600, ')' * 600)))

    def test_sign_run_below_the_budget_keeps_its_value(self):
        # 511 signs is odd, so the folded value is negated exactly once.
        self.assertEqual(
            -1.0, call_node('solid(a: %s1).write(o0)' % ('- ' * 511))['kwargs']['a']['value'])
        self.assertEqual(
            1.0, call_node('solid(a: %s1).write(o0)' % ('- ' * 510))['kwargs']['a']['value'])

    def test_sign_run_at_the_budget_in_a_nested_value_stays_finite(self):
        # The budget bounds the sign run, not the value: an even run under 512
        # signs folds back to `1`, so accepting it must not leak a bad number.
        self.assertEqual(
            1.0, call_node('solid(a: outer(x: %s1)).write(o0)' % ('- ' * 510))
            ['kwargs']['a']['kwargs']['x']['value'])


class SubchainArgumentListBoundaryTest(unittest.TestCase):
    """The subchain argument list is a closed grammar: at most one positional
    name, then `key: value` pairs. Anything else must be a located error or a
    diagnostic, never a silently shortened argument list."""

    def test_positional_name_then_keyword_arguments_is_a_close_paren_error(self):
        # `solid().subchain("a", …` — the comma after the name is column 21;
        # a positional name may not be followed by a keyword pair.
        self.assertEqual(
            ('P002', 2, 21),
            parse_error('solid().subchain("a", iterations: 2){ .noise() }.write(o0)'))

    def test_comment_only_value_is_not_an_expression(self):
        # `solid(a: /*c*/ )` — comments elide, they never stand in for a value,
        # so the `)` at column 16 is the unexpected token.
        self.assertEqual(('P001', 2, 16), parse_error('solid(a: /*c*/ ).write(o0)'))

    def test_duplicate_iterations_still_type_checks_the_last_value(self):
        # Last-wins does not skip the NUMBER check: the `"x"` at column 45 is
        # refused as P006 rather than silently replacing the accepted 2.
        self.assertEqual(
            ('P006', 2, 45),
            parse_error(
                'solid().subchain(iterations: 2, iterations: "x"){ .noise() }.write(o0)'))

    def test_missing_comma_before_unknown_key_keeps_the_valid_argument(self):
        # `iterations: 2 hidden: "x"` has no comma, yet the known argument is
        # kept and both the missing comma and the unknown key are reported.
        node = subchain_node('iterations: 2 hidden: "x"')
        self.assertEqual(2, node['iterations'])
        self.assertNotIn('hidden', node)
        self.assertEqual(
            ['P010', 'P008'],
            [d['code'] for d in node['subchainArgumentDiagnostics']])


if __name__ == '__main__':
    unittest.main()
