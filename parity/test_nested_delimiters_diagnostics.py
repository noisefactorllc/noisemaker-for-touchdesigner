"""Nested delimiters and unmatched-delimiter diagnostics in the 2.x DSL frontend.

Offline parity checks for the ported parser (`td/noisemaker/compiler/lang/parser.py`)
against `reference/01-dsl-frontend.md`:

  * §4.5 — `LBRACKET` parses an `ArrayLiteral` recursively through `parseArg()`,
    so `[[1, 2], [3, [4, 5]]]` keeps its three levels of nesting.
  * §4.4 — grouping via Primary `LPAREN` recurses into `parseAdditive()`, so an
    arbitrary run of parentheses folds to a single `Number` at parse time.
  * §4.2 — a call argument may itself be a `Call`, so `blend(a: noise(...), ...)`
    nests calls rather than flattening them.
  * §4.2/§4.5 — a missing `)` after a grouped argument is `P002` ("Expect ')'"),
    a missing `]` in an array literal is `P001` ("Expected ']'").
  * §4.1 — at statement level `_parse_statement()` expects an `IDENT` next, so a
    stray `)`/`}` that closes nothing is `P001` ("Expected identifier").
  * §2.1 `exprStartTokens` omits `LBRACE`; the DSL has no object literals (`{`
    only opens a `maybe(...)`/{...} tail body, §4.6). A `:` argument whose value
    starts with `{` is therefore `P001` "Expected expression after '='" at the
    `{`, not an unclosed-brace diagnostic at the `)`.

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


def parse_program(body):
    """Parse `body` as the single statement of a `search synth` program."""
    return parse(lex('search synth\n%s\n' % body), registry())


def first_step(body):
    return parse_program(body)['plans'][0]['chain'][0]


def parse_error(body):
    """Return (code, line, column, message) for the first diagnostic, or None."""
    try:
        parse_program(body)
    except DslSyntaxError as err:
        diag = err.diagnostic
        loc = diag['location']
        return (diag['code'], loc['line'], loc['column'], err.message)
    return None


class NestedDelimitersAcceptedTest(unittest.TestCase):

    def test_deeply_nested_parentheses_fold_to_one_number(self):
        step = first_step('noise(scaleX: (((((1 + 2)))) )).write(o0)')
        node = step['kwargs']['scaleX']
        self.assertEqual('Number', node['type'])
        self.assertEqual(3.0, node['value'])
        self.assertIsNone(parse_error('noise(scaleX: (((((1 + 2)))) )).write(o0)'))

    def test_nesting_depth_does_not_bound_parsing(self):
        depth = 60
        body = 'noise(scaleX: %s1 + 2%s).write(o0)' % ('(' * depth, ')' * depth)
        step = first_step(body)
        self.assertEqual(3.0, step['kwargs']['scaleX']['value'])

    def test_nested_call_arguments_stay_nested_calls(self):
        step = first_step(
            'blend(a: noise(octaves: 2), '
            'b: solid(color: vec4(0.1, 0.2, 0.3, 1.0))).write(o0)')
        self.assertEqual('Call', step['type'])
        self.assertEqual('blend', step['name'])
        a = step['kwargs']['a']
        b = step['kwargs']['b']
        self.assertEqual(('Call', 'noise'), (a['type'], a['name']))
        self.assertEqual(2, a['kwargs']['octaves']['value'])
        self.assertEqual(('Call', 'solid'), (b['type'], b['name']))
        color = b['kwargs']['color']
        self.assertEqual(('Call', 'vec4'), (color['type'], color['name']))
        self.assertEqual([0.1, 0.2, 0.3, 1.0],
                         [n['value'] for n in color['args']])

    def test_nested_array_literals_keep_every_level(self):
        step = first_step('noise(points: [[1, 2], [3, [4, 5]]]).write(o0)')
        outer = step['kwargs']['points']
        self.assertEqual('ArrayLiteral', outer['type'])
        levels = []

        def walk(node):
            if node.get('type') != 'ArrayLiteral':
                return node['value']
            levels.append(len(node['elements']))
            return [walk(el) for el in node['elements']]

        self.assertEqual([[1, 2], [3, [4, 5]]], walk(outer))
        # Outer, [1, 2], [3, [4, 5]], [4, 5]: four nodes, each with two elements.
        self.assertEqual([2, 2, 2, 2], levels)


class UnmatchedDelimiterDiagnosticsTest(unittest.TestCase):

    def test_unclosed_grouped_paren_is_p002_at_the_rparen(self):
        # `noise(scale: (1 + 2)` closes the group, not the argument list, so the
        # call's `)` is missing and the `.` at column 21 is blamed.
        self.assertEqual(('P002', 2, 21, "Expect ')' at line 2 col 21"),
                         parse_error('noise(scale: (1 + 2).write(o0)'))

    def test_unclosed_array_bracket_is_p001_at_the_rparen(self):
        self.assertEqual(('P001', 2, 19, "Expected ']' at line 2 col 19"),
                         parse_error('noise(color: [1, 2).write(o0)'))

    def test_extra_closing_paren_is_p001_at_statement_level(self):
        # The second `)` closes nothing; the next statement token is not an
        # IDENT, so `_expect(IDENT)` fails on it.
        self.assertEqual(('P001', 2, 16, 'Expected identifier at line 2 col 16'),
                         parse_error('noise(scale: 1)).write(o0)'))

    def test_extra_closing_paren_outside_a_call_chain_is_p001(self):
        self.assertEqual(('P001', 2, 17, 'Expected identifier at line 2 col 17'),
                         parse_error('noise(scaleX: 1)}.write(o0)'))

    def test_brace_after_colon_is_p001_expected_expression(self):
        # §2.1 has no LBRACE in exprStartTokens: `{` cannot start a value, so
        # parseKwarg() blames the `{` at column 12, not the unmatched `)`.
        self.assertEqual(
            ('P001', 2, 12, "Expected expression after '=' at line 2 col 12"),
            parse_error('noise(cfg: { a: 1 ).write(o0)'))


if __name__ == '__main__':
    unittest.main()
