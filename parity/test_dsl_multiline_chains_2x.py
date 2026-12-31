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
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402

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


def tokens_of(source):
    """The 2.x token stream as (type, lexeme) pairs, or None if lexing fails."""
    try:
        return [(token.type, token.lexeme) for token in lex(source)]
    except DslSyntaxError:
        return None


def document_shape(program):
    """Every top-level construct of a parsed program, with positions dropped.

    Unlike `chain_shape`, this also sees `vars`, `render` and the 2.x `parts`
    blocks, so a newline that quietly moved a statement out of the program
    body would show up as a difference here.
    """
    return strip_locs({key: program.get(key)
                       for key in ('plans', 'vars', 'render', 'parts')})


def part_body_shape(program):
    """`[(statement type, element names)]` for the first `parts` block."""
    body = program['parts'][0]['body']
    return [(stmt['type'],
             [node.get('name') or node.get('type') for node in stmt.get('chain', [])])
            for stmt in body]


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


class PartLetContinuationTests(unittest.TestCase):
    """2.x `parts` blocks are the one place a newline *does* end a chain.

    Inside a `part { ... }` body a `let` whose expression is followed by a
    newline and then `.name(...)` hands the dots to a separate `ChainTail`
    statement instead of folding them into the bound expression. On one line
    the same text is a single `Chain` value. That is the documented 2.x
    spelling -- `partTail.dsl` in the corpus relies on it -- so a
    newline-insensitive refactor would silently rewrite these bodies even
    though it keeps every top-level chain identical.
    """

    def test_same_line_dots_fold_into_the_bound_expression(self):
        program = parse_program('part q {\nlet m = noise().blur()\n}\n'
                                'noise().use(q).write(o0)\n')
        self.assertEqual(part_body_shape(program), [('VarAssign', [])])
        self.assertEqual(program['parts'][0]['body'][0]['expr']['type'], 'Chain')
        self.assertEqual([node['name'] for node in
                          program['parts'][0]['body'][0]['expr']['chain']],
                         ['noise', 'blur'])

    def test_a_newline_hands_the_dots_to_a_chain_tail(self):
        program = parse_program('part q {\nlet m = noise()\n.blur()\n}\n'
                                'noise().use(q).write(o0)\n')
        self.assertEqual(part_body_shape(program),
                         [('VarAssign', []), ('ChainTail', ['blur'])])
        body = program['parts'][0]['body']
        self.assertEqual(body[0]['expr']['type'], 'Call')
        self.assertEqual(body[0]['expr']['name'], 'noise')

    def test_the_blank_line_and_comment_spellings_agree_with_one_newline(self):
        tail = parse_program('part q {\nlet m = noise()\n.blur()\n}\n'
                             'noise().use(q).write(o0)\n')
        for body in ('part q {\nlet m = noise()\n\n\n.blur()\n}\n'
                     'noise().use(q).write(o0)\n',
                     'part q {\nlet m = noise()\n// between\n.blur()\n}\n'
                     'noise().use(q).write(o0)\n'):
            with self.subTest(body=body):
                self.assertEqual(part_body_shape(parse_program(body)),
                                 part_body_shape(tail))

    def test_a_block_comment_that_spans_a_newline_also_breaks_the_chain(self):
        broken = parse_program('part q {\nlet m = noise() /* c\nc */ .blur()\n}\n'
                               'noise().use(q).write(o0)\n')
        folded = parse_program('part q {\nlet m = noise() /* c */ .blur()\n}\n'
                               'noise().use(q).write(o0)\n')
        self.assertEqual(part_body_shape(broken),
                         [('VarAssign', []), ('ChainTail', ['blur'])])
        self.assertEqual(part_body_shape(folded), [('VarAssign', [])])
        self.assertEqual(folded['parts'][0]['body'][0]['expr']['type'], 'Chain')

    def test_two_continued_steps_stay_one_tail(self):
        program = parse_program('part q {\nlet m = 1\n.invert()\n.blur()\n}\n'
                                'noise().use(q).write(o0)\n')
        self.assertEqual(part_body_shape(program),
                         [('VarAssign', []), ('ChainTail', ['invert', 'blur'])])
        self.assertEqual(program['parts'][0]['body'][0]['expr']['value'], 1.0)

    def test_a_newline_inside_the_expression_does_not_start_a_tail(self):
        # Operator continuation is unaffected: only a leading `.` makes a tail.
        program = parse_program('part q {\nlet m = 1 +\n 2\n}\n'
                                'noise().use(q).write(o0)\n')
        self.assertEqual(part_body_shape(program), [('VarAssign', [])])
        self.assertEqual(program['parts'][0]['body'][0]['expr']['value'], 3.0)

    def test_a_dot_after_a_closed_subchain_body_is_a_tail(self):
        program = parse_program('part q {\nlet m = noise().subchain(name: "a"){\n'
                                '.blur()\n}\n.invert()\n}\nnoise().use(q).write(o0)\n')
        self.assertEqual(part_body_shape(program),
                         [('VarAssign', []), ('ChainTail', ['invert'])])
        self.assertEqual(program['parts'][0]['body'][0]['expr']['type'], 'Chain')

    def test_the_split_spelling_compiles_like_the_semicolon_spelling(self):
        # `ChainTail` is a real statement, so the split form must produce the
        # same graph as writing an explicit `;` before the dots.
        split = compiled('part q {\nlet m = 1\n.invert(mode: m)\n}\n'
                         'noise().use(q).write(o0)\n')
        explicit = compiled('part q {\nlet m = 1; .invert(mode: m)\n}\n'
                            'noise().use(q).write(o0)\n')
        self.assertEqual(split, explicit)
        self.assertEqual(len(split['passes']), 3)


class ContinuationErrorPathTests(unittest.TestCase):
    """Continuations that point at nothing must fail as `P001`, never crash."""

    def test_a_dot_with_no_element_reports_the_same_shape_everywhere(self):
        # End of file, a line comment, and a block comment after the dot all
        # leave the chain waiting for a call name.
        for body in ('noise().\n', 'noise().// tail\n', 'noise()./* tail */'):
            with self.subTest(body=body):
                with self.assertRaises(DslSyntaxError) as caught:
                    parse_program(body)
                diagnostic = caught.exception.diagnostic
                self.assertEqual(diagnostic['code'], 'P001', body)
                self.assertEqual(diagnostic['stage'], 'parser', body)
                self.assertGreaterEqual(diagnostic['location']['line'], 1, body)
                self.assertGreaterEqual(diagnostic['location']['column'], 1, body)

    def test_a_doubled_dot_names_the_second_dot(self):
        with self.assertRaises(DslSyntaxError) as caught:
            parse_program('noise()\n..blur()\n')
        diagnostic = caught.exception.diagnostic
        self.assertEqual(diagnostic['code'], 'P001')
        self.assertEqual(diagnostic['location']['line'], 3)
        self.assertEqual(diagnostic['location']['column'], 2)

    def test_a_tail_that_cannot_be_a_call_is_rejected(self):
        for body in ('part q {\nlet m = 1\n.5\n}\nnoise().use(q).write(o0)\n',
                     'part q {\nlet m = 1\n.\n}\nnoise().use(q).write(o0)\n'):
            with self.subTest(body=body):
                with self.assertRaises(DslSyntaxError) as caught:
                    parse_program(body)
                self.assertEqual(caught.exception.diagnostic['code'], 'P001')

    def test_a_continued_call_inside_a_part_still_needs_its_parenthesis(self):
        with self.assertRaises(DslSyntaxError) as caught:
            parse_program('part q {\nlet m = noise()\n.blur(radiusX: 2\n}\n'
                          'noise().use(q).write(o0)\n')
        self.assertEqual(caught.exception.diagnostic['code'], 'P002')
        self.assertEqual(caught.exception.diagnostic['stage'], 'parser')


class CorpusContinuationFidelityTests(unittest.TestCase):
    """The newline property, checked against the whole real `.dsl` corpus.

    Hand-picked programs only cover the shapes their author thought of. This
    inserts a newline at every offset of every program in `parity/programs`
    that leaves the token stream unchanged, and requires the parsed document
    to stay identical. Tokens are compared first, so a newline dropped inside
    a number, identifier or string is skipped instead of being mistaken for a
    continuation regression.
    """

    def test_newline_insertion_never_changes_a_corpus_program(self):
        programs = sorted((REPO / 'parity' / 'programs').glob('*.dsl'))
        self.assertGreater(len(programs), 100, 'corpus is missing')

        checked = 0
        for path in programs:
            source = path.read_text()
            baseline_tokens = tokens_of(source)
            if baseline_tokens is None:
                continue  # not lexable on its own; nothing to compare
            try:
                baseline = document_shape(parse(lex(source), REGISTRY))
            except DslSyntaxError:
                continue  # the corpus file is not a standalone program
            for offset in range(len(source) + 1):
                candidate = source[:offset] + '\n' + source[offset:]
                if tokens_of(candidate) != baseline_tokens:
                    continue
                checked += 1
                with self.subTest(program=path.name, offset=offset):
                    try:
                        shape = document_shape(parse(lex(candidate), REGISTRY))
                    except DslSyntaxError as error:
                        self.fail('newline at offset %d in %s broke parsing: %s'
                                  % (offset, path.name, error))
                    self.assertEqual(shape, baseline,
                                     'newline at offset %d changed %s: %r'
                                     % (offset, path.name, candidate))

        # Non-vacuity: the sweep must really cover thousands of boundaries.
        self.assertGreater(checked, 1000)


if __name__ == '__main__':
    unittest.main()
