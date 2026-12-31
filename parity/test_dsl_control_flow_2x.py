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

    def test_missing_brace_after_a_commented_elif_reports_at_the_next_token(self):
        # The comment is skipped by the elif shape, so the blamed token is the
        # one that would have opened the block, not the comment itself.
        body = 'if (1) { break } elif (0) /*c*/ break'
        self.assertEqual(('P001', 2, 33), parse_error(body))
        self.assertEqual("Expect '{' at line 2 col 33", self._message(body))

    def test_missing_brace_after_a_commented_else_reports_at_the_next_token(self):
        body = 'if (1) { break } else /*c*/ break'
        self.assertEqual(('P001', 2, 29), parse_error(body))
        self.assertEqual("Expect '{' at line 2 col 29", self._message(body))

    def test_missing_brace_after_a_commented_else_following_a_valid_elif(self):
        body = 'if (1) { break } elif (0) { continue } else /*c*/ break'
        self.assertEqual(('P001', 2, 51), parse_error(body))
        self.assertEqual("Expect '{' at line 2 col 51", self._message(body))

    def test_missing_brace_after_a_line_comment_crosses_to_the_next_line(self):
        # A `//` comment runs to end of line, so the next token — and the
        # reported position — is on the following line at column 1.
        for body in ('if (1) { break } elif (0) //c\nbreak',
                     'if (1) { break } else //c\nbreak',
                     'if (1) { break } elif (0) { continue } else //c\nbreak'):
            self.assertEqual(('P001', 3, 1), parse_error(body))
            self.assertEqual("Expect '{' at line 3 col 1", self._message(body))

    def test_missing_brace_after_a_multiline_comment_reports_past_the_comment(self):
        body = 'if (1) { break } elif (0) /*a\nb*/ break'
        self.assertEqual(('P001', 3, 5), parse_error(body))
        self.assertEqual("Expect '{' at line 3 col 5", self._message(body))

    def test_missing_brace_at_eof_after_a_commented_elif_blames_eof(self):
        body = 'if (1) { break } elif (0) /*c*/'
        self.assertEqual(('P001', 2, 32), parse_error(body))
        self.assertEqual("Expect '{' at line 2 col 32", self._message(body))

    def test_same_comments_with_a_braced_block_parse_and_keep_the_comments(self):
        # Control for the five cases above: identical comment placement, but
        # with the brace present the whole chain parses and each comment
        # attaches to the first statement of the branch it precedes.
        body = ('if (1) { break } elif (0) //c\n{ continue } '
                'else /*d*/ { return }\n')
        node = parse_source(body)['plans'][0]
        self.assertEqual('IfStmt', node['type'])
        self.assertEqual(['Continue'], [s['type'] for s in node['elif'][0]['then']])
        self.assertEqual(['//c'], node['elif'][0]['then'][0]['leadingComments'])
        self.assertEqual('Return', node['else'][0]['type'])
        self.assertEqual(['/*d*/'], node['else'][0]['leadingComments'])
        self.assertEqual(1, len(node['elif']))

    def test_elif_after_else_is_rejected_at_the_elif_keyword(self):
        # Ordering invariant: elif* precedes at most one else. Not a brace
        # error — the chain has already closed, so the keyword cannot start a
        # statement.
        for body in ('if (1) { break } else { return } elif (0) { continue }',
                     'if (1) { break } else { return } else { return }'):
            self.assertEqual(('P001', 2, 34), parse_error(body))
            self.assertEqual('Expected identifier at line 2 col 34', self._message(body))

    def test_missing_brace_baselines_without_any_comment(self):
        # Baselines the comment cases below: without trivia, the blamed token
        # is the statement that should have been a block.
        self.assertEqual(('P001', 2, 27), parse_error('if (1) { break } elif (0) break'))
        self.assertEqual("Expect '{' at line 2 col 27",
                         self._message('if (1) { break } elif (0) break'))
        self.assertEqual(('P001', 2, 23), parse_error('if (1) { break } else break'))
        self.assertEqual("Expect '{' at line 2 col 23",
                         self._message('if (1) { break } else break'))

    def test_missing_brace_after_a_comment_with_no_space_is_at_the_next_token(self):
        # The comment still sits between ')' and the token, so the blamed
        # column is the following statement even with no separating space;
        # a comment must never shift the diagnostic back onto itself.
        self.assertEqual(('P001', 2, 31),
                         parse_error('if (1) { break } elif (0)/*c*/break'))
        self.assertEqual(('P001', 2, 27),
                         parse_error('if (1) { break } else/*c*/break'))
        self.assertEqual(('P001', 2, 33),
                         parse_error('if (1) { break } elif (0)\t/*c*/\tbreak'))

    def test_missing_brace_after_a_line_comment_reports_the_indented_next_token(self):
        # A `//` comment ends before the newline, so an indented statement on
        # the next line is blamed at its own column, not at column 1.
        self.assertEqual(('P001', 3, 3),
                         parse_error('if (1) { break } elif (0) //c\n  break'))
        self.assertEqual('Expect \'{\' at line 3 col 3',
                         self._message('if (1) { break } elif (0) //c\n  break'))

    def test_missing_brace_after_stacked_comments_blames_the_statement(self):
        self.assertEqual(('P001', 2, 57),
                         parse_error('if (1) { break } elif (0) { continue } '
                                     'else /*c*/ /*d*/ break'))
        self.assertEqual("Expect '{' at line 2 col 57",
                         self._message('if (1) { break } elif (0) { continue } '
                                       'else /*c*/ /*d*/ break'))

    def test_missing_brace_never_blames_a_comment_token(self):
        # Contract: the message is the brace message, the code is P001, and the
        # reported column is the statement that follows the comment — the
        # comment token itself is never blamed.
        body = 'if (1) { break } elif (0) /*c*/ break'
        code, line, col = parse_error(body)
        self.assertEqual('P001', code)
        self.assertEqual((2, 33), (line, col))
        self.assertGreater(col, body.index('/*c*/') + len('/*c*/'))
        self.assertEqual(body.rindex('break'), col - 1)

    def test_comment_before_a_condition_paren_is_skipped_with_position_restored(self):
        # Asymmetry worth pinning: a comment before '(' is tolerated on both
        # `if` and `elif`, while a non-parenthesis token there is blamed at
        # itself — the skip restores the position, so the message still says
        # "Expect '('" at the token after the comment.
        node = parse_source('if (1) { break } elif /*c*/ (0) { continue }\n')['plans'][0]
        self.assertEqual(1, len(node['elif']))
        self.assertEqual("Expect '(' at line 2 col 4",
                         self._message('if /*c*/ 1 { break }'))
        self.assertEqual("Expect '(' at line 2 col 23",
                         self._message('if (1) { break } elif /*c*/ 0 { break }'))

    def test_brace_comment_after_a_commented_branch_brace_is_retained(self):
        # The skipped comment is not dropped when the block is empty: it lands
        # in the branch's trailingComments, alongside comments inside the brace.
        block = parse_source('if (1) /*a*/ { /*b*/ }')['plans'][0]['then']
        self.assertEqual([], list(block))
        self.assertEqual(['/*a*/', '/*b*/'], block.trailingComments)
        node = parse_source('if (1) { break } elif (0) /*a*/ { /*b*/ }')['plans'][0]
        self.assertEqual(['/*a*/', '/*b*/'], node['elif'][0]['then'].trailingComments)
        node = parse_source('if (1) { break } else /*a*/ { /*b*/ }')['plans'][0]
        self.assertEqual(['/*a*/', '/*b*/'], node['else'].trailingComments)

    def test_empty_branches_keep_their_shapes_distinct(self):
        node = parse_source('if (1) { } elif (0) { } else { }\n')['plans'][0]
        self.assertEqual([], list(node['then']))
        self.assertEqual([], node['elif'][0]['then'])
        self.assertEqual([], node['else'])
        self.assertIsNone(parse_source('if (1) { break }\n')['plans'][0]['else'])
        self.assertEqual([], parse_source('if (1) { break }\n')['plans'][0]['elif'])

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
