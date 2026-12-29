"""TouchDesigner 2.x expression nesting limit inside call arguments.

The reference frontend caps nesting at 512 steps and reports P001
"Maximum nesting of 512 exceeded" at the token that would take the next step.
A unary ``-``/``+`` sign and an open call argument list each cost one step, so a
sign run shares its budget with the calls that lexically enclose it:

    standalone ``X``           512 signs ok, 513rd -> P001 at 2:521
    ``noise(X)``               511 ok, 512 -> P001 at 2:526
    ``noise(outer(X))``        510 ok, 511 -> P001 at 2:531
    ``vec2(X, 0)``             511 ok, 512 -> P001 at 2:525

where ``X`` is N minus signs followed by ``1`` in the canonical
``search synth`` / ``let a = EXPR`` / ``render(o0)`` program.  A call in an
earlier argument is closed before a later argument parses, so sibling calls do
not nest.
"""
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402

SEARCH = 'search synth\n'


def program(expr):
    return SEARCH + 'let a = %s\nrender(o0)\n' % expr


def parse_expr(expr):
    return parse(lex(program(expr)))


def error_of(expr):
    """Return the diagnostic for `expr`, or None when it parses."""
    try:
        parse_expr(expr)
    except DslSyntaxError as err:
        return err
    return None


def first_arg_value(expr):
    tree = parse_expr('vec2(%s, 0)' % expr)
    return tree['vars'][0]['expr']['args'][0]['value']


class BudgetCase(unittest.TestCase):

    def assert_rejected(self, expr, line, col):
        err = error_of(expr)
        self.assertIsNotNone(err, '%r parsed; the nesting limit did not fire' % expr[:40])
        self.assertEqual(err.diagnostic['code'], 'P001')
        self.assertEqual((err.line, err.col), (line, col), err.message)
        self.assertIn('Maximum nesting of 512 exceeded', err.message)


class EnclosingBudgetTest(BudgetCase):
    """The 512-step limit measured at the 2.x boundaries."""

    def test_standalone_run_allows_512_and_rejects_513(self):
        for sign in ('-', '+'):
            with self.subTest(sign=sign):
                self.assertIsNone(error_of(sign * 512 + '1'))
                self.assert_rejected(sign * 513 + '1', 2, 521)

    def test_one_call_allows_511_and_rejects_512(self):
        for sign in ('-', '+'):
            with self.subTest(sign=sign):
                self.assertIsNone(error_of('noise(%s1)' % (sign * 511)))
                self.assert_rejected('noise(%s1)' % (sign * 512), 2, 526)

    def test_kwarg_position_costs_the_same_step(self):
        for sign in ('-', '+'):
            with self.subTest(sign=sign):
                self.assertIsNone(error_of('noise(scale: %s1)' % (sign * 511)))
                self.assert_rejected('noise(scale: %s1)' % (sign * 512), 2, 533)

    def test_two_enclosing_calls_allow_510_and_reject_511(self):
        for sign in ('-', '+'):
            with self.subTest(sign=sign):
                self.assertIsNone(error_of('noise(outer(%s1))' % (sign * 510)))
                self.assert_rejected('noise(outer(%s1))' % (sign * 511), 2, 531)

    def test_sibling_argument_does_not_nest(self):
        for sign in ('-', '+'):
            with self.subTest(sign=sign):
                self.assertIsNone(error_of('vec2(%s1, 0)' % (sign * 511)))
                self.assert_rejected('vec2(%s1, 0)' % (sign * 512), 2, 525)

    def test_earlier_sibling_call_does_not_nest(self):
        for sign in ('-', '+'):
            with self.subTest(sign=sign):
                self.assertIsNone(error_of('vec2(noise(1), %s1)' % (sign * 511)))
                self.assert_rejected('vec2(noise(1), %s1)' % (sign * 512), 2, 535)

    def test_a_sign_run_inside_its_own_sibling_call_nests(self):
        # noise(...) is open while its argument's signs parse, so it costs a step.
        self.assertIsNone(error_of('vec2(noise(1), noise(%s1))' % ('-' * 510)))
        self.assert_rejected('vec2(noise(1), noise(%s1))' % ('-' * 511), 2, 540)

    def test_sign_run_before_a_call_locates_the_open_paren(self):
        # The call's own '(' takes the step, so a sign run that exhausts the
        # budget is reported at the '(' (canonical parser.js enters on LPAREN),
        # not at the first token of the argument list.
        for sign in ('-', '+'):
            with self.subTest(sign=sign):
                self.assertIsNone(error_of('%srand(0, 1)' % (sign * 511)))
                self.assertIsNone(error_of('%srand()' % (sign * 511)))
                self.assert_rejected('%srand(0, 1)' % (sign * 512), 2, 525)
                self.assert_rejected('%srand()' % (sign * 512), 2, 525)
                self.assert_rejected('%srand(\n  0)' % (sign * 512), 2, 525)

    def test_each_argument_has_its_own_budget(self):
        expr = 'vec2(%s1, %s1)' % ('-' * 511, '+' * 511)
        self.assertIsNone(error_of(expr))

    def test_1329_signs_is_a_diagnostic_not_a_crash(self):
        for sign in ('-', '+'):
            with self.subTest(sign=sign):
                self.assert_rejected('noise(scale: %s1)' % (sign * 1329), 2, 533)

    def test_a_rejected_call_does_not_shift_later_budgets(self):
        self.assert_rejected('noise(%s1)' % ('-' * 512), 2, 526)
        self.assertIsNone(error_of('noise(%s1)' % ('-' * 511)))
        self.assertIsNone(error_of('noise(%s1)' % ('-' * 511)))

    def test_comment_between_signs_is_refused_by_the_lexer_contract(self):
        err = error_of('noise(-/*gap*/%s1)' % ('-' * 10))
        self.assertIsNotNone(err)
        self.assertEqual(err.diagnostic['code'], 'P001')
        self.assertIn('Unexpected token COMMENT', err.message)


class FoldSemanticsTest(unittest.TestCase):
    """The limit must not disturb ordinary unary folding."""

    def test_short_runs_still_fold(self):
        self.assertEqual(first_arg_value('--1'), 1.0)
        self.assertEqual(first_arg_value('---1'), -1.0)
        self.assertEqual(first_arg_value('+-1'), -1.0)
        self.assertEqual(first_arg_value('-+1'), -1.0)
        self.assertEqual(first_arg_value('+1'), 1.0)

    def test_negated_zero_keeps_its_sign(self):
        value = first_arg_value('-0')
        self.assertEqual(value, 0.0)
        self.assertEqual(repr(value), '-0.0')

    def test_deferred_unary_semantics_are_unchanged(self):
        self.assertEqual(first_arg_value('-(1-2)'), 1.0)
        self.assertEqual(first_arg_value('--(1-2)'), -1.0)
        self.assertEqual(first_arg_value('+-(1-2)'), 1.0)
        self.assertEqual(first_arg_value('-(-1-2)'), 3.0)

    def test_a_chain_step_still_compiles(self):
        tree = parse_expr('noise(scale: -1).octaves(2)')
        names = [step['name'] for step in tree['vars'][0]['expr']['chain']]
        self.assertEqual(names, ['noise', 'octaves'])


class GroupBudgetTest(BudgetCase):
    """Grouping and recursion behaviour outside the sign/call budget is intact."""

    def test_long_alternating_group_expression_still_parses(self):
        # Each fold unwinds before the next sign, so the run never accumulates.
        self.assertIsNone(error_of('noise(scale: -%s1)' % ('-1+' * 600)))

    def test_300_parentheses_still_hit_the_recursion_budget(self):
        expr = '(' * 300 + '-0.5' + ')' * 300
        with self.assertRaises(RecursionError):
            parse_expr(expr)

    def test_short_grouped_runs_are_fine(self):
        self.assertIsNone(error_of('noise(scale: -(-(-1)))'))
        self.assertEqual(first_arg_value('-(-(-1))'), -1.0)
        self.assertEqual(first_arg_value('--(-2)'), -2.0)


if __name__ == '__main__':
    unittest.main()
