"""Multiline call chains and newline continuation in the 2.x DSL parser.

Newline is whitespace to the 2.x lexer (no NEWLINE token; reference/01 §4.1
steps 2a-2d break a chain only on a non-`DOT` token), so a chain may be broken
before `.`, after `.`, or across an argument list, and must yield the same
chain as the single-line spelling. Statements are separated only by position
(a new statement starts where the previous chain stops) or by `;`, so
consecutive top-level lines stay distinct plans.

Non-vacuity: every multiline case is compared against the single-line chain
it is supposed to equal, both as the parsed chain (node types, call names,
terminal write surface) and as the compiled graph with the per-source `id`
and `source` fields removed. A parser that ended a chain at a newline would
report an extra plan or a shorter chain; one that merged statements would
report one plan where two are expected.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402

SEARCH = 'search synth, filter, render\n'
REGISTRY = EffectRegistry.load_from_directory()

SINGLE = 'noise(scaleX: 3).blur(radiusX: 2).write(o0)\n'


def parse_program(body):
    return parse(lex(SEARCH + body), REGISTRY)


def chain_shape(program):
    """Plan-by-plan [(node type, call name or write surface)] plus the write."""
    shape = []
    for stmt in program['plans']:
        shape.append([(node['type'],
                       node['name'] if 'name' in node
                       else (node['surface']['name'] if node.get('type') == 'Write'
                             else None))
                      for node in stmt['chain']])
    return shape


def compiled(body):
    graph = compile_graph(SEARCH + body + 'render(o0)\n', REGISTRY)
    return _strip_identity(graph)


def _strip_identity(value):
    if isinstance(value, dict):
        return {k: _strip_identity(v) for k, v in value.items()
                if k not in ('id', 'source')}
    if isinstance(value, list):
        return [_strip_identity(v) for v in value]
    return value


def strip_locs(value):
    """Deep copy with `loc` dropped: positions are asserted separately."""
    if isinstance(value, dict):
        return {k: strip_locs(v) for k, v in value.items() if k != 'loc'}
    if isinstance(value, list):
        return [strip_locs(v) for v in value]
    return value


class MultilineChainTests(unittest.TestCase):
    def assert_same_chain(self, body, single=SINGLE):
        single_ast = parse_program(single)
        multi = parse_program(body)
        self.assertEqual(chain_shape(multi), chain_shape(single_ast), body)
        self.assertEqual(chain_shape(single_ast),
                         [[('Call', 'noise'), ('Call', 'blur'), ('Write', 'o0')]])
        self.assertEqual(multi['plans'][0]['write'],
                         {'type': 'OutputRef', 'name': 'o0'})
        self.assertEqual(compiled(body), compiled(single))

    def test_break_before_dot(self):
        self.assert_same_chain('noise(scaleX: 3)\n  .blur(radiusX: 2)\n  .write(o0)\n')

    def test_break_after_dot(self):
        self.assert_same_chain('noise(scaleX: 3).\n  blur(radiusX: 2).\n  write(o0)\n')

    def test_break_inside_argument_list(self):
        self.assert_same_chain(
            'noise(\n  scaleX: 3\n)\n  .blur(\n    radiusX: 2\n  )\n  .write(o0)\n')

    def test_break_between_two_kwargs(self):
        # A comma-separated list broken across lines, compared against its own
        # single-line spelling (radiusY is a real blur param, so the graph
        # differs from SINGLE's graph and its own baseline is used).
        multi = ('noise(scaleX: 3)\n  .blur(radiusX: 2,\n'
                 '        radiusY: 2)\n  .write(o0)\n')
        single = 'noise(scaleX: 3).blur(radiusX: 2, radiusY: 2).write(o0)\n'
        self.assertEqual(chain_shape(parse_program(multi)),
                         chain_shape(parse_program(single)))
        self.assertEqual(compiled(multi), compiled(single))

    def test_blank_lines_and_comments_inside_a_chain(self):
        self.assert_same_chain(
            'noise(scaleX: 3)\n\n  // between elements\n  .blur(radiusX: 2)\n'
            '\n  .write(o0)\n')

    def test_comment_after_dot_keeps_the_chain(self):
        self.assert_same_chain(
            'noise(scaleX: 3).\n  // after the dot\n  blur(radiusX: 2)\n  .write(o0)\n')

    def test_canonical_leading_dot_spelling(self):
        # The exact contract spelling: no args, dot at the head of each line.
        self.assert_same_chain('noise()\n  .blur()\n  .write(o0)\n',
                               single='noise().blur().write(o0)\n')

    def test_canonical_trailing_dot_spelling(self):
        self.assert_same_chain('noise().\n  blur().\n  write(o0)\n',
                               single='noise().blur().write(o0)\n')

    def test_line_and_block_comments_between_steps(self):
        # Contract spelling: a line comment before one step and a block
        # comment before the next must both leave one single chain.
        body = ('noise()\n  // mid\n  .blur()\n  /* block */\n  .write(o0)\n')
        self.assert_same_chain(body, single='noise().blur().write(o0)\n')
        multi = parse_program(body)
        self.assertEqual(multi['plans'][0]['chain'][1]['leadingComments'],
                         ['// mid'])
        self.assertEqual(multi['plans'][0]['chain'][2]['leadingComments'],
                         ['/* block */'])

    def test_block_comment_spanning_a_newline(self):
        # A block comment that itself contains a newline sits between steps
        # without ending the chain.
        self.assert_same_chain(
            'noise()\n/* first\n   second */\n  .blur()\n  .write(o0)\n',
            single='noise().blur().write(o0)\n')

    def test_multiline_args_plus_multiline_chain_is_ast_identical(self):
        # Whole program AST (minus positions) equals the single-line AST,
        # and the positions say where each element actually starts.
        single = parse_program(SINGLE)
        body = ('noise(\n  scaleX: 3\n)\n  .blur(\n    radiusX: 2\n  )\n'
                '  .write(o0)\n')
        multi = parse_program(body)
        self.assertEqual(strip_locs(multi['plans']), strip_locs(single['plans']))
        self.assertEqual([(n['type'], n['loc']['line'], n['loc']['col'])
                          for n in multi['plans'][0]['chain']],
                         [('Call', 2, 1), ('Call', 5, 4), ('Write', 8, 4)])

    def test_multiline_args_and_chain_with_crlf(self):
        # CRLF is whitespace to the 2.x lexer, so the same source in CRLF form
        # parses to the same AST with the same per-element line numbers.
        lf = ('noise(\n  scaleX: 3\n)\n  .blur(\n    radiusX: 2\n  )\n'
              '  .write(o0)\n')
        crlf = lf.replace('\n', '\r\n')
        self.assertEqual(strip_locs(parse_program(crlf)['plans']),
                         strip_locs(parse_program(lf)['plans']))
        self.assertEqual([(n['type'], n['loc']['line'], n['loc']['col'])
                          for n in parse_program(crlf)['plans'][0]['chain']],
                         [('Call', 2, 1), ('Call', 5, 4), ('Write', 8, 4)])
        self.assertEqual(compiled(crlf), compiled(lf))

    def test_crlf_and_tab_indentation_match_the_lf_spelling(self):
        self.assert_same_chain(
            'noise(scaleX: 3)\r\n\t.blur(radiusX: 2)\r\n\t.write(o0)\r\n')

    def test_chain_continues_after_a_terminal_write(self):
        # A dot on the next line still continues this chain: one plan, one
        # more element, and write stays on the first (now non-terminal) write.
        program = parse_program('noise().write(o0)\n  .blur()\n')
        self.assertEqual(len(program['plans']), 1)
        self.assertEqual(chain_shape(program),
                         [[('Call', 'noise'), ('Write', 'o0'), ('Call', 'blur')]])


class StatementSeparationTests(unittest.TestCase):
    def test_consecutive_lines_are_distinct_statements(self):
        program = parse_program('noise(seed: 1).write(o0)\nnoise(seed: 2).write(o1)\n')
        self.assertEqual(chain_shape(program),
                         [[('Call', 'noise'), ('Write', 'o0')],
                          [('Call', 'noise'), ('Write', 'o1')]])

    def test_consecutive_lines_match_the_semicolon_spelling(self):
        lines = 'noise(seed: 1).write(o0)\nnoise(seed: 2).write(o1)\n'
        semis = 'noise(seed: 1).write(o0); noise(seed: 2).write(o1)\n'
        self.assertEqual(chain_shape(parse_program(lines)),
                         chain_shape(parse_program(semis)))
        self.assertEqual(compiled(lines), compiled(semis))
        self.assertEqual(len(compiled(lines)['passes']), 4)

    def test_indented_next_line_is_not_a_chain_continuation(self):
        program = parse_program('noise(seed: 1)\n  noise(seed: 2)\n')
        self.assertEqual(chain_shape(program),
                         [[('Call', 'noise')], [('Call', 'noise')]])

    def test_next_line_render_stays_a_directive(self):
        program = parse_program('noise().write(o0)\nrender(o0)\n')
        self.assertEqual(chain_shape(program), [[('Call', 'noise'), ('Write', 'o0')]])
        self.assertEqual(program['render'], {'type': 'OutputRef', 'name': 'o0'})


if __name__ == '__main__':
    unittest.main()
