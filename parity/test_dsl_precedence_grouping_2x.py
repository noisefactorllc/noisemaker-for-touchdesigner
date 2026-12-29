"""Operator precedence, chained unary operators, and parenthesised grouping in the
2.x DSL frontend.

Offline parity checks for the ported parser (`td/noisemaker/compiler/lang/parser.py`)
against the canonical 2.x rules in `reference/01-dsl-frontend.md`:

  * §2 grammar — `Additive ::= Multiplicative (('+'|'-') Multiplicative)*`,
    `Multiplicative ::= Unary (('*'|'/') Unary)*`, `Unary ::= '+' Unary | '-' Unary
    | Primary`, `Primary ::= ... | '(' Additive ')'`. Multiplicative binds tighter
    than additive, unary binds tightest, and grouping comes from the `LPAREN`
    branch of `Primary`.
  * §4.4 — arithmetic on literals is constant-folded at parse time in IEEE-754
    double, strictly left-to-right within a precedence level, so a fully literal
    expression collapses to one `{type:'Number'}` node and a mis-ordered fold
    changes the value.
  * §4.4 note — there is NO comparison/boolean/relational operator grammar. `!`
    is not a lexer character at all (`L001`), `true`/`false` are `Boolean`
    primaries (§4.5), and using a boolean as an arithmetic operand fails
    `toNumber` with `P001 Expected number`.
  * §4.4/§4.5 — unary over a runtime-deferred operand (`Random`, `Binary`,
    `Unary`) is NOT folded; it yields `{type:'Unary', op:'-', arg}` so the
    negation happens at runtime, while unary over a literal folds to a `Number`.

Python stdlib unittest only: no TouchDesigner, no node, no browser, no fixtures.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402

# `media(imageSize: ` is 17 characters, so an expression starting right after the
# keyword argument colon begins on line 2 column 18.
EXPR_COL = len('media(imageSize: ') + 1


def parse_body(body):
    """Parse `body` as the single statement of a `search synth` program.

    The registry is not consulted on this path: expressions and the `media`
    keyword arguments used here need no effect metadata.
    """
    return parse(lex('search synth\n%s\n' % body), None)


def media_kwargs(body):
    return parse_body(body)['plans'][0]['chain'][0]['kwargs']


def image_size(body):
    """Return the parsed `imageSize` keyword argument of a media() statement."""
    return media_kwargs(body)['imageSize']


def folded_number(body):
    """Return the folded numeric value of a literal `imageSize` expression."""
    node = image_size(body)
    assert node['type'] == 'Number', node
    return node['value']


def parse_error(body):
    """Return (code, line, col) for the first diagnostic, or None if accepted.

    `line`/`col` are None when the diagnostic carries no location, which is the
    case for `P001 Expected number` raised on a non-literal operand.
    """
    try:
        parse_body(body)
    except DslSyntaxError as err:
        diag = err.diagnostic
        loc = diag.get('location') or {}
        return (diag['code'], loc.get('line'), loc.get('column'))
    return None


class ArithmeticPrecedenceTest(unittest.TestCase):
    """Multiplicative binds tighter than additive; each level folds left-to-right."""

    def test_multiplication_binds_tighter_than_addition(self):
        # 1 + (2*3) = 7; a left-to-right single-level fold would give 9.
        self.assertEqual(7.0, folded_number('media(imageSize: 1+2*3).write(o0)'))
        self.assertEqual(5.0, folded_number('media(imageSize: 1*2+3).write(o0)'))

    def test_chained_levels_fold_with_precedence(self):
        # 2 + (3*4) - 5 = 9
        self.assertEqual(9.0, folded_number('media(imageSize: 2+3*4-5).write(o0)'))
        # (2*3) + (4*5) = 26
        self.assertEqual(26.0, folded_number('media(imageSize: 2*3+4*5).write(o0)'))

    def test_addition_level_is_left_associative(self):
        # (10-4)-3 = 3; right association would give 9.
        self.assertEqual(3.0, folded_number('media(imageSize: 10-4-3).write(o0)'))

    def test_division_level_is_left_associative(self):
        # (100/10)/5 = 2; right association would give 50.
        self.assertEqual(2.0, folded_number('media(imageSize: 100/10/5).write(o0)'))
        # (8/4)/2 = 1
        self.assertEqual(1.0, folded_number('media(imageSize: 8/4/2).write(o0)'))
        # (8/2)*2 = 8: '*' and '/' share one left-to-right level.
        self.assertEqual(8.0, folded_number('media(imageSize: 8/2*2).write(o0)'))

    def test_literal_arithmetic_collapses_to_a_single_number_node(self):
        node = image_size('media(imageSize: 1+2*3).write(o0)')
        self.assertEqual({'type': 'Number', 'value': 7.0,
                          'loc': {'line': 2, 'col': EXPR_COL}}, node)
        self.assertNotIn('left', node)
        self.assertNotIn('right', node)

    def test_fold_is_float_and_keeps_double_precision(self):
        self.assertEqual(3.0, folded_number('media(imageSize: 1.5*2).write(o0)'))
        self.assertEqual(15.0, folded_number('media(imageSize: 1+(2*(3+4))).write(o0)'))

    def test_fold_operands_must_be_number_literals(self):
        # Identifiers are not foldable: `2 * speed` is a parse error, not a Binary.
        self.assertEqual(('P001', None, None),
                         parse_error('let speed = 2\nmedia(imageSize: 2*speed).write(o0)'))


class ChainedUnaryTest(unittest.TestCase):
    """Chained unary '+'/'-' bind tightest and fold when the operand is a literal."""

    def test_double_negation_of_a_literal(self):
        self.assertEqual(5.0, folded_number('media(imageSize: --5).write(o0)'))
        self.assertEqual(5.0, folded_number('media(imageSize: - -5).write(o0)'))

    def test_mixed_chained_unary_signs(self):
        self.assertEqual(-5.0, folded_number('media(imageSize: -+5).write(o0)'))
        self.assertEqual(-5.0, folded_number('media(imageSize: +-5).write(o0)'))
        self.assertEqual(5.0, folded_number('media(imageSize: +--5).write(o0)'))
        self.assertEqual(-5.0, folded_number('media(imageSize: - - -5).write(o0)'))

    def test_unary_binds_tighter_than_multiplicative(self):
        # In `-2*3` the sign is folded into the literal first, so the product is
        # (-2)*3 = -6, and `2*-3` folds the same way from the right operand.
        self.assertEqual(-6.0, folded_number('media(imageSize: -2*3).write(o0)'))
        self.assertEqual(-6.0, folded_number('media(imageSize: 2*-3).write(o0)'))
        # Unary applies to the whole parenthesised group, not to its first term:
        # -(1+2)*3 = (-3)*3 = -9, and -(-5)*2 = 5*2 = 10.
        self.assertEqual(-9.0, folded_number('media(imageSize: -(1+2)*3).write(o0)'))
        self.assertEqual(10.0, folded_number('media(imageSize: -(-5)*2).write(o0)'))

    def test_unary_applies_to_math_pi_and_keeps_double_precision(self):
        self.assertEqual(-3.141592653589793,
                         folded_number('media(imageSize: -Math.PI).write(o0)'))

    def test_chained_unary_loc_lands_on_the_innermost_operand(self):
        node = image_size('media(imageSize: +--5).write(o0)')
        self.assertEqual({'line': 2, 'col': EXPR_COL + 3}, node['loc'])

    def test_dangling_unary_operator_needs_an_operand(self):
        self.assertEqual(('P001', 2, EXPR_COL + 2),
                         parse_error('media(imageSize: --).write(o0)'))
        self.assertEqual(('P001', 2, EXPR_COL + 2),
                         parse_error('media(imageSize: 1+).write(o0)'))

    def test_unary_over_a_deferred_call_is_not_folded(self):
        node = image_size('media(imageSize: -rand()).write(o0)')
        self.assertEqual('Unary', node['type'])
        self.assertEqual('-', node['op'])
        self.assertEqual('Random', node['arg']['type'])

    def test_chained_unary_over_a_deferred_call_nests_each_operator(self):
        node = image_size('media(imageSize: --rand()).write(o0)')
        self.assertEqual('Unary', node['type'])
        self.assertEqual('Unary', node['arg']['type'])
        self.assertEqual('Random', node['arg']['arg']['type'])

    def test_deferred_operand_turns_the_operator_into_a_binary_node(self):
        node = image_size('media(imageSize: 2*rand()).write(o0)')
        self.assertEqual({'type': 'Binary', 'op': '*',
                          'left': {'type': 'Number', 'value': 2.0,
                                   'loc': {'line': 2, 'col': EXPR_COL}},
                          'right': {'type': 'Random', 'fn': 'rand', 'args': [],
                                    'loc': {'line': 2, 'col': EXPR_COL + 2}},
                          'loc': {'line': 2, 'col': EXPR_COL}}, node)


class BooleanOperandTest(unittest.TestCase):
    """`true`/`false` are primaries; no boolean operator exists, so `!` never parses."""

    def test_true_and_false_are_boolean_primaries(self):
        self.assertEqual(True, image_size('media(imageSize: true).write(o0)')['value'])
        self.assertEqual(False, image_size('media(imageSize: false).write(o0)')['value'])
        self.assertEqual('Boolean',
                         image_size('media(imageSize: true).write(o0)')['type'])

    def test_logical_not_is_not_a_lexable_character(self):
        # `!true` fails in the lexer: the grammar has no unary boolean operator,
        # so the character is rejected before the parser can build any node.
        self.assertEqual(('L001', 2, EXPR_COL), parse_error('media(imageSize: !true).write(o0)'))

    def test_logical_not_is_rejected_inside_a_condition_too(self):
        self.assertEqual(('L001', 2, 5), parse_error('if (!true) { media().write(o0) }'))

    def test_boolean_flag_positioned_arguments_are_plain_boolean_nodes(self):
        node = media_kwargs('media(imageSize: true).write(o0)')['imageSize']
        self.assertEqual({'type': 'Boolean', 'value': True,
                          'loc': {'line': 2, 'col': EXPR_COL}}, node)

    def test_boolean_is_not_a_numeric_operand(self):
        self.assertEqual(('P001', 2, EXPR_COL + 1),
                         parse_error('media(imageSize: -true).write(o0)'))
        self.assertEqual(('P001', 2, EXPR_COL),
                         parse_error('media(imageSize: true+false).write(o0)'))


class ParenthesizedGroupingTest(unittest.TestCase):
    """`(...)` reorders folding; it works in expressions, call args, and arrays."""

    def test_grouping_overrides_precedence(self):
        # (1+2)*3 = 9 against 1+2*3 = 7
        self.assertEqual(9.0, folded_number('media(imageSize: (1+2)*3).write(o0)'))
        # (2+3)*(4-5) = -5
        self.assertEqual(-5.0, folded_number('media(imageSize: (2+3)*(4-5)).write(o0)'))
        # 2*(3+4) = 14 against 2*3+4 = 10
        self.assertEqual(14.0, folded_number('media(imageSize: 2*(3+4)).write(o0)'))

    def test_nested_grouping_is_transparent_and_free_of_wrappers(self):
        node = image_size('media(imageSize: 1+(2*(3+4))).write(o0)')
        self.assertEqual({'type': 'Number', 'value': 15.0,
                          'loc': {'line': 2, 'col': EXPR_COL}}, node)

    def test_doubly_nested_grouping_keeps_the_innermost_literal_location(self):
        node = image_size('media(imageSize: ((1))).write(o0)')
        self.assertEqual({'type': 'Number', 'value': 1.0,
                          'loc': {'line': 2, 'col': EXPR_COL + 2}}, node)

    def test_grouping_inside_call_arguments_uses_expression_grammar(self):
        kwargs = media_kwargs('media(imageSize: (1+2)*3, brightness: 2*3+1).write(o0)')
        self.assertEqual(9.0, kwargs['imageSize']['value'])
        self.assertEqual(7.0, kwargs['brightness']['value'])

    def test_grouping_inside_array_literal_elements(self):
        node = image_size('media(imageSize: [1+2*3, (1+2)*3]).write(o0)')
        self.assertEqual('ArrayLiteral', node['type'])
        self.assertEqual([7.0, 9.0], [element['value'] for element in node['elements']])
        self.assertEqual({'line': 2, 'col': EXPR_COL}, node['loc'])
        self.assertEqual([{'line': 2, 'col': EXPR_COL + 1},
                          {'line': 2, 'col': EXPR_COL + 9}],
                         [element['loc'] for element in node['elements']])

    def test_group_inside_an_element_does_not_shift_the_array_location(self):
        node = image_size('media(imageSize: [(2+3)*(4-5)]).write(o0)')
        self.assertEqual({'line': 2, 'col': EXPR_COL}, node['loc'])
        self.assertEqual(-5.0, node['elements'][0]['value'])

    def test_empty_parentheses_are_not_an_expression(self):
        self.assertEqual(('P001', 2, EXPR_COL + 1),
                         parse_error('media(imageSize: ()).write(o0)'))

    def test_unclosed_group_reports_a_missing_paren(self):
        self.assertEqual(('P002', 2, EXPR_COL + 5),
                         parse_error('media(imageSize: (1+2).write(o0)'))
        self.assertEqual(('P002', 2, EXPR_COL + 7),
                         parse_error('media(imageSize: 3*(2+1).write(o0)'))


if __name__ == '__main__':
    unittest.main()
