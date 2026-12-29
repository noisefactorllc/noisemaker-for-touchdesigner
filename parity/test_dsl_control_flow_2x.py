"""Control flow in the TouchDesigner 2.x DSL parser: `if`/`elif`/`else`, `let`,
`break`/`continue`/`return`, and mid-program `search` diagnostics.

Canonical Noisemaker 2.x (`shaders/src/lang/parser.js`, core DSL control flow,
not listed in stability.js) skips comments at each point the `if` shape visits
before it decides: before `elif`, before `else`, and around the condition
(`if /*a*/ ( /*b*/ 1 /*c*/ ) { ... }`). Positions the grammar reads with
`expect(...)` and no `collectComments()` call — the `IDENT` after `let`, the
`=` of a `let`, the namespace after `search` — do not skip a comment.

Every case below goes through `parse()` (td/noisemaker/compiler/lang/parser.py):
the validator still rejects `if`/`elif`/`else` (`UnsupportedDsl`,
reference/02 §4.1), so a compile-level assertion would test the validator, not
this parser contract.

Python stdlib unittest only: no TouchDesigner, no node, no pytest.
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


def parse_source(body):
    return parse(lex('search synth\n' + body), registry())


def parse_error(body):
    try:
        parse_source(body)
    except DslSyntaxError as exc:
        return (exc.diagnostic['code'], exc.line, exc.col)
    raise AssertionError('expected DslSyntaxError')


class IfElifElseTest(unittest.TestCase):
    def test_comments_before_elif_and_else_between_branches(self):
        body = ('if (1) { noise().write(o0) } /*c1*/ '
                'elif (0) { solid().write(o0) } /*c2*/ '
                'else { noise().write(o0) }\nrender(o0)\n')
        node = parse_source(body)['plans'][0]
        self.assertEqual(node['type'], 'IfStmt')
        self.assertEqual(1.0, node['condition']['value'])
        self.assertEqual(0.0, node['elif'][0]['condition']['value'])
        self.assertEqual('solid', node['elif'][0]['then'][0]['chain'][0]['name'])
        self.assertEqual('noise', node['else'][0]['chain'][0]['name'])

    def test_comments_around_the_condition(self):
        node = parse_source('if /*a*/ ( /*b*/ 1 /*c*/ ) { noise().write(o0) }')['plans'][0]
        self.assertEqual(node['type'], 'IfStmt')
        self.assertEqual(1.0, node['condition']['value'])
        self.assertEqual([], node['elif'])
        self.assertIsNone(node['else'])

    def test_comments_on_their_own_lines_before_elif_and_else(self):
        body = ('if (1) { noise().write(o0) }\n/*c1*/\n'
                'elif (0) { noise().write(o0) }\n/*c2*/\n'
                'else { noise().write(o0) }\n')
        node = parse_source(body)['plans'][0]
        self.assertEqual(1, len(node['elif']))
        self.assertEqual(1, len(node['else']))

    def test_chain_after_an_if_still_parses(self):
        plans = parse_source('if (1) { noise().write(o0) }\nnoise().write(o1)')['plans']
        self.assertEqual(2, len(plans))
        self.assertEqual('IfStmt', plans[0]['type'])
        self.assertEqual('o1', plans[1]['write']['name'])

    def test_comment_after_an_if_belongs_to_the_next_statement(self):
        plans = parse_source('if (1) { noise().write(o0) } /*c*/\nnoise().write(o1)')['plans']
        self.assertNotIn('leadingComments', plans[0])
        self.assertEqual(['/*c*/'], plans[1]['leadingComments'])

    def test_comments_before_each_branch_brace_attach_to_the_branch(self):
        body = ('if (1) /*a*/ { break } elif (0) /*b*/ { continue } '
                'else /*c*/ { return }\n')
        node = parse_source(body)['plans'][0]
        self.assertEqual(['Break'], [s['type'] for s in node['then']])
        self.assertEqual(['/*a*/'], node['then'][0]['leadingComments'])
        self.assertEqual('Continue', node['elif'][0]['then'][0]['type'])
        self.assertEqual(['/*b*/'], node['elif'][0]['then'][0]['leadingComments'])
        self.assertEqual('Return', node['else'][0]['type'])
        self.assertEqual(['/*c*/'], node['else'][0]['leadingComments'])

    def test_line_comments_before_each_branch_brace_attach_to_the_branch(self):
        body = 'if (1) //a\n{ break } elif (0) //b\n{ continue } else //c\n{ return }\n'
        node = parse_source(body)['plans'][0]
        self.assertEqual(['//a'], node['then'][0]['leadingComments'])
        self.assertEqual(['//b'], node['elif'][0]['then'][0]['leadingComments'])
        self.assertEqual(['//c'], node['else'][0]['leadingComments'])

    def test_branch_brace_comment_stays_apart_from_trailing_comments(self):
        node = parse_source('if (1) { /*a*/ break /*t*/ }\n')['plans'][0]
        self.assertEqual(['/*a*/'], node['then'][0]['leadingComments'])
        self.assertEqual(['/*t*/'], node['then'].trailingComments)

    def test_missing_brace_after_a_branch_comment_reports_at_the_next_token(self):
        self.assertEqual(('P001', 2, 14), parse_error('if (1) /*a*/ break\n'))
        self.assertEqual("Expect '{' at line 2 col 14",
                         self._message('if (1) /*a*/ break\n'))

    def test_missing_paren_reports_at_the_value(self):
        self.assertEqual(('P001', 2, 4), parse_error('if 1 { noise().write(o0) }'))
        self.assertEqual("Expect '(' at line 2 col 4",
                         self._message('if 1 { noise().write(o0) }'))

    def test_orphan_elif_is_not_a_statement(self):
        self.assertEqual(('P001', 2, 1), parse_error('elif (1) { noise().write(o0) }'))
        self.assertEqual(('P001', 2, 1), parse_error('else { noise().write(o0) }'))

    def test_unclosed_block_reports_at_eof(self):
        self.assertEqual(('P001', 3, 1), parse_error('if (1) { noise().write(o0)\n'))

    def _message(self, body):
        try:
            parse_source(body)
        except DslSyntaxError as exc:
            return exc.message
        raise AssertionError('expected DslSyntaxError')


class BlockControlStatementTest(unittest.TestCase):
    def test_break_continue_bare_and_valued_return(self):
        body = 'if (1) { break\ncontinue\nreturn\nreturn 42 }\n'
        then = parse_source(body)['plans'][0]['then']
        self.assertEqual(['Break', 'Continue', 'Return', 'Return'], [s['type'] for s in then])
        self.assertNotIn('value', then[2])
        self.assertEqual(42.0, then[3]['value']['value'])

    def test_return_value_may_be_a_folded_expression(self):
        then = parse_source('if (1) { return 2 * 3 + 1 }')['plans'][0]['then']
        self.assertEqual(7.0, then[0]['value']['value'])


class LetBindingTest(unittest.TestCase):
    def test_arithmetic_rhs_folds_to_a_number(self):
        program = parse_source('let x = 1 + 2\nrender(o0)\n')
        self.assertEqual([], program['plans'])
        var = program['vars'][0]
        self.assertEqual(('VarAssign', 'x'), (var['type'], var['name']))
        self.assertEqual(3.0, var['expr']['value'])

    def test_missing_rhs_reports_at_the_next_token(self):
        self.assertEqual(('P001', 3, 1), parse_error('let x = \nrender(o0)'))
        self.assertIn("Expected expression after '='",
                      self._message('let x = \nrender(o0)'))

    def test_comment_after_let_is_not_skipped(self):
        self.assertEqual(('P001', 2, 5), parse_error('let /*c*/ x = 1'))

    def test_comment_before_equals_is_not_skipped(self):
        self.assertEqual(('P001', 2, 7), parse_error('let x /*c*/ = 1'))

    def test_missing_name_reports_after_let(self):
        self.assertEqual(('P001', 2, 5), parse_error('let 1 = 2'))

    def _message(self, body):
        try:
            parse_source(body)
        except DslSyntaxError as exc:
            return exc.message
        raise AssertionError('expected DslSyntaxError')


class MidProgramSearchTest(unittest.TestCase):
    def test_second_search_after_a_plan_is_p004(self):
        self.assertEqual(('P004', 3, 1),
                         parse_error('noise().write(o0)\nsearch filter\nrender(o0)'))

    def test_leading_comment_does_not_move_the_reported_search_position(self):
        self.assertEqual(('P004', 4, 1),
                         parse_error('noise().write(o0)\n/*c*/\nsearch filter'))

    def test_search_inside_a_block_points_at_the_keyword(self):
        self.assertEqual(('P004', 2, 10), parse_error('if (1) { search filter }'))


if __name__ == '__main__':
    unittest.main()
