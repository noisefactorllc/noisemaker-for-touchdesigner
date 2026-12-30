"""Phase 2 `scene()` echo() and iterate(echo: ...) parsing in the 2.x DSL.

Canonical 2.x oracle (bcc623f2588b echo.js) must parse cleanly:

    scene(echo(copies: 6, step: 0.05, boundary: "wrap", order: "oldestFirst",
               curve: "easeOut", opacity: [1, 0.1], scale: [1, 0.5],
               mesh("sphere")))
    scene(echo(copies: 4, span: 0.2, boundary: "clamp", mesh("box")))
    scene(iterate(echo: 3, echo(copies: 2, mesh("sphere"))))

Grammar facts pinned here (reference/01-dsl-frontend.md):
  * §1.3 — `echo` and `iterate` are NOT reserved keywords; both lex as IDENT,
    so `echo` in chain position, in argument position and as a kwarg head are
    the same token and only grammar position decides the role.
  * §4.5 — a lone `echo(...)` used as a value is a bare `Call`; the multi-element
    `mesh("sphere").echo(...)` form is wrapped once in `{type:'Chain'}`.
  * §4.2 — `copies`/`step`/`span` are numeric kwargs (6 stays 6.0); `boundary`,
    `order`, `curve` keep their exact string values; `opacity`/`scale` stay
    two-element `ArrayLiteral`s (no flattening, no vector folding).
  * §4.2 — mixed positional arg + kwargs keeps the named kwargs out of
    `_mixedArgs` hoisting: the mesh node stays the single positional arg.

`scene` / `iterate` / `echo` have no 2.x effect JSON in this repo, so the
validator reports S001 on the head and S005 on the now-first `write`; both are
registry facts asserted below so a grammar regression cannot hide behind them.
Nested `echo(...)` / `mesh(...)` calls are expression nodes and must NOT be
reported as unknown effects.

Python stdlib unittest only: no TouchDesigner, no node, no browser.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_dsl  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

SEARCH = 'search synth, render\n'

ECHO_FULL = ('echo(copies: 6, step: 0.05, boundary: "wrap", '
             'order: "oldestFirst", curve: "easeOut", '
             'opacity: [1, 0.1], scale: [1, 0.5], mesh("sphere"))')
ECHO_SPAN = 'echo(copies: 4, span: 0.2, boundary: "clamp", mesh("box"))'
ECHO_CHAIN = 'echo(copies: 2, mesh("sphere"))'
ITERATE_ECHO = 'iterate(echo: 3, %s)' % ECHO_CHAIN

ORACLE = ''.join('scene(%s).write(o%d)\n' % (body, i) for i, body in
                 enumerate([ECHO_FULL, ECHO_SPAN, ITERATE_ECHO]))

EXPECTED_KWARGS = ['copies', 'step', 'boundary', 'order', 'curve',
                   'opacity', 'scale']

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def parse_program(body):
    return parse(lex(SEARCH + body), registry())


def scene_arg(body):
    """The single positional arg node of the `scene(...)` head."""
    plan = parse_program(body)['plans'][0]
    call = plan['chain'][0]
    assert call['name'] == 'scene', call
    assert len(call['args']) == 1, call['args']
    return call['args'][0]


def kwarg_names(call):
    return list(call.get('kwargs') or {})


def values(array_node):
    return [e['value'] for e in array_node['elements']]


def parse_error(body):
    try:
        parse_program(body)
    except DslSyntaxError as err:
        return err.diagnostic['code'], err.message
    return None


class OracleProgramTest(unittest.TestCase):

    def test_three_statements_parse_to_three_plans(self):
        program = parse_program(ORACLE)
        self.assertEqual(3, len(program['plans']))
        self.assertEqual(['scene'] * 3,
                         [p['chain'][0]['name'] for p in program['plans']])
        self.assertEqual(['o0', 'o1', 'o2'],
                         [p['write']['name'] for p in program['plans']])

    def test_scene_wraps_one_echo_or_iterate_each(self):
        args = [p['chain'][0]['args'] for p in parse_program(ORACLE)['plans']]
        self.assertEqual([1, 1, 1], [len(a) for a in args])
        self.assertEqual(['echo', 'echo', 'iterate'],
                         [a[0]['name'] for a in args])

    def test_source_lines_and_columns(self):
        plans = parse_program(ORACLE)['plans']
        # `search` is line 1, so the statements are lines 2..4, col 1.
        self.assertEqual([{'line': n, 'col': 1} for n in (2, 3, 4)],
                         [p['chain'][0]['loc'] for p in plans])
        self.assertEqual([{'line': n, 'col': 7} for n in (2, 3, 4)],
                         [p['chain'][0]['args'][0]['loc'] for p in plans])
        self.assertEqual([{'line': 2, 'col': 146}, {'line': 3, 'col': 67},
                          {'line': 4, 'col': 58}],
                         [p['chain'][1]['loc'] for p in plans])

    def test_write_is_a_statement_only_node(self):
        for plan in parse_program(ORACLE)['plans']:
            self.assertEqual('Write', plan['chain'][1]['type'])
            self.assertEqual('OutputRef', plan['write']['type'])


class EchoFullKwargTest(unittest.TestCase):

    def node(self):
        return scene_arg('scene(%s)' % ECHO_FULL)

    def test_lone_echo_is_a_bare_call(self):
        node = self.node()
        self.assertEqual('Call', node['type'])
        self.assertEqual('echo', node['name'])

    def test_kwargs_keep_source_order(self):
        self.assertEqual(EXPECTED_KWARGS, kwarg_names(self.node()))

    def test_numeric_kwargs_are_numbers(self):
        node = self.node()
        self.assertEqual('Number', node['kwargs']['copies']['type'])
        self.assertEqual(6.0, node['kwargs']['copies']['value'])
        self.assertEqual('Number', node['kwargs']['step']['type'])
        self.assertEqual(0.05, node['kwargs']['step']['value'])

    def test_string_kwargs_keep_exact_values(self):
        node = self.node()
        for key, text in (('boundary', 'wrap'), ('order', 'oldestFirst'),
                          ('curve', 'easeOut')):
            with self.subTest(key=key):
                self.assertEqual('String', node['kwargs'][key]['type'])
                self.assertEqual(text, node['kwargs'][key]['value'])

    def test_opacity_and_scale_stay_two_element_arrays(self):
        node = self.node()
        for key, want in (('opacity', [1.0, 0.1]), ('scale', [1.0, 0.5])):
            with self.subTest(key=key):
                self.assertEqual('ArrayLiteral', node['kwargs'][key]['type'])
                self.assertEqual(want, values(node['kwargs'][key]))

    def test_mesh_is_the_only_positional_arg(self):
        node = self.node()
        self.assertEqual(1, len(node['args']))
        mesh = node['args'][0]
        self.assertEqual('Call', mesh['type'])
        self.assertEqual('mesh', mesh['name'])
        self.assertEqual(1, len(mesh['args']))
        self.assertEqual('String', mesh['args'][0]['type'])
        self.assertEqual('sphere', mesh['args'][0]['value'])

    def test_kwargs_are_not_hoisted_into_the_positional_arg(self):
        node = self.node()
        self.assertNotIn('kwargs', node['args'][0])
        self.assertEqual({'line': 2, 'col': 20},
                         node['kwargs']['copies']['loc'])


class EchoSpanKwargTest(unittest.TestCase):

    def test_span_alternative_binds_copies_span_boundary(self):
        node = scene_arg('scene(%s)' % ECHO_SPAN)
        self.assertEqual('echo', node['name'])
        self.assertEqual(['copies', 'span', 'boundary'], kwarg_names(node))
        self.assertEqual(4.0, node['kwargs']['copies']['value'])
        self.assertEqual(0.2, node['kwargs']['span']['value'])
        self.assertEqual('clamp', node['kwargs']['boundary']['value'])
        self.assertNotIn('step', node['kwargs'])
        self.assertNotIn('curve', node['kwargs'])

    def test_span_mesh_box_positional_arg(self):
        node = scene_arg('scene(%s)' % ECHO_SPAN)
        self.assertEqual(1, len(node['args']))
        mesh = node['args'][0]
        self.assertEqual('mesh', mesh['name'])
        self.assertEqual('box', mesh['args'][0]['value'])
        self.assertEqual({'line': 2, 'col': 53}, mesh['loc'])

    def test_mixed_args_flag_marks_the_echo_call(self):
        self.assertIs(True, scene_arg('scene(%s)' % ECHO_SPAN)
                      .get('_mixedArgs'))


class IterateEchoBinderTest(unittest.TestCase):

    def iterate(self):
        return scene_arg('scene(%s)' % ITERATE_ECHO)

    def test_echo_keyword_binds_binder_and_does_not_shadow_the_call(self):
        node = self.iterate()
        self.assertEqual('iterate', node['name'])
        self.assertEqual(['echo'], kwarg_names(node))
        self.assertEqual('Number', node['kwargs']['echo']['type'])
        self.assertEqual(3.0, node['kwargs']['echo']['value'])
        self.assertIs(True, node.get('_mixedArgs'))

    def test_inner_echo_call_is_preserved_as_the_body(self):
        node = self.iterate()
        self.assertEqual(1, len(node['args']))
        body = node['args'][0]
        self.assertEqual('Call', body['type'])
        self.assertEqual('echo', body['name'])
        self.assertEqual(2.0, body['kwargs']['copies']['value'])
        self.assertEqual('mesh', body['args'][0]['name'])
        self.assertEqual('sphere', body['args'][0]['args'][0]['value'])

    def test_binder_and_body_are_distinct_nodes_with_distinct_locs(self):
        node = self.iterate()
        self.assertEqual({'line': 2, 'col': 7}, node['loc'])
        self.assertEqual({'line': 2, 'col': 24}, node['args'][0]['loc'])
        self.assertEqual({'line': 2, 'col': 21}, node['kwargs']['echo']['loc'])
        self.assertIsNot(node['kwargs']['echo'], node['args'][0])

    def test_binder_after_the_body_agrees(self):
        node = scene_arg('scene(iterate(%s, echo: 3))' % ECHO_CHAIN)
        self.assertEqual(['echo'], kwarg_names(node))
        self.assertEqual(3.0, node['kwargs']['echo']['value'])
        self.assertEqual('echo', node['args'][0]['name'])

    def test_multiline_iterate_echo_keeps_binder(self):
        node = scene_arg('scene(iterate(echo: 3,\n'
                         '  echo(copies: 2, mesh("sphere"))))')
        self.assertEqual(3.0, node['kwargs']['echo']['value'])
        self.assertEqual({'line': 3, 'col': 3}, node['args'][0]['loc'])

    def test_iterate_binder_survives_reordering_of_other_kwargs(self):
        for body in ('scene(iterate(echo: 3, copies: 2, mesh("box")))',
                     'scene(iterate(copies: 2, echo: 3, mesh("box")))'):
            with self.subTest(body=body):
                node = scene_arg(body)
                self.assertEqual(3.0, node['kwargs']['echo']['value'])
                self.assertEqual(2.0, node['kwargs']['copies']['value'])
                self.assertEqual('mesh', node['args'][0]['name'])


class ChainSpellingTest(unittest.TestCase):

    def test_echo_as_a_chain_element_on_mesh(self):
        node = scene_arg('scene(mesh("sphere").echo(copies: 3, step: 0.05))')
        self.assertEqual('Chain', node['type'])
        self.assertEqual(['mesh', 'echo'], [c['name'] for c in node['chain']])
        self.assertEqual(3.0, node['chain'][1]['kwargs']['copies']['value'])
        self.assertNotIn('kwargs', node['chain'][0])

    def test_chain_and_call_spellings_agree_on_kwargs(self):
        call = scene_arg('scene(%s)' % ECHO_CHAIN)
        chain = scene_arg('scene(mesh("sphere").%s)' % ECHO_CHAIN)
        self.assertEqual(kwarg_names(call), kwarg_names(chain['chain'][1]))
        self.assertEqual(call['kwargs']['copies']['value'],
                         chain['chain'][1]['kwargs']['copies']['value'])

    def test_padded_and_compact_spellings_agree(self):
        compact = scene_arg('scene(echo(copies:6,step:0.05,mesh("s")))')
        padded = scene_arg('scene( echo( copies : 6 , step : 0.05 , '
                           'mesh( "s" ) ) )')
        self.assertEqual([6.0, 0.05],
                         [compact['kwargs']['copies']['value'],
                          compact['kwargs']['step']['value']])
        self.assertEqual([v['value'] for v in padded['kwargs'].values()],
                         [v['value'] for v in compact['kwargs'].values()])

    def test_trailing_comma_after_last_kwarg_is_accepted(self):
        node = scene_arg('scene(echo(copies: 6, mesh("sphere"),))')
        self.assertEqual(['copies'], kwarg_names(node))

    def test_folded_arithmetic_in_binder_and_copies(self):
        node = scene_arg('scene(iterate(echo: 1 + 2, '
                         'echo(copies: 2 + 4, mesh("box"))))')
        self.assertEqual(3.0, node['kwargs']['echo']['value'])
        self.assertEqual(6.0, node['args'][0]['kwargs']['copies']['value'])


class RegistryAndLexingTest(unittest.TestCase):

    def test_head_is_unknown_effect_and_nested_calls_are_not(self):
        validated = validate(parse_program(ORACLE), registry())
        codes = [d['code'] for d in validated['diagnostics']]
        self.assertEqual(['S001', 'S005', 'S001', 'S005', 'S001', 'S005'],
                         codes)
        messages = [d['message'] for d in validated['diagnostics']]
        self.assertEqual(3, sum(m == "Unknown effect: 'scene'"
                                for m in messages))
        for name in ('iterate', 'echo'):
            self.assertFalse(any(name in m for m in messages), name)
        self.assertEqual(3, len(validated['plans']))

    def test_compile_stops_on_the_missing_effects(self):
        with self.assertRaises(CompileError):
            compile_dsl(SEARCH + ORACLE)

    def test_echo_and_iterate_are_not_reserved_keywords(self):
        types = [(t.type, t.lexeme) for t in lex(SEARCH + ORACLE)
                 if t.lexeme in ('echo', 'iterate')]
        self.assertEqual([('IDENT', 'echo'), ('IDENT', 'echo'),
                          ('IDENT', 'iterate'), ('IDENT', 'echo'),
                          ('IDENT', 'echo')], types)

    def test_lexing_is_stable_and_counts_echo_tokens(self):
        src = SEARCH + ORACLE
        first = [(t.type, t.lexeme) for t in lex(src)]
        self.assertEqual(first, [(t.type, t.lexeme) for t in lex(src)])
        self.assertEqual(4, [lx for _, lx in first].count('echo'))
        self.assertEqual(1, [lx for _, lx in first].count('iterate'))


class NegativeTest(unittest.TestCase):

    def test_unclosed_echo_paren_is_reported(self):
        found = parse_error('scene(echo(copies: 6, mesh("sphere"))')
        self.assertIsNotNone(found)
        self.assertEqual('P002', found[0])

    def test_missing_comma_between_kwargs_is_reported(self):
        found = parse_error('scene(echo(copies: 6 step: 0.05))')
        self.assertIsNotNone(found)
        self.assertEqual('P002', found[0])

    def test_kwarg_without_value_is_reported(self):
        found = parse_error('scene(echo(copies: ))')
        self.assertIsNotNone(found)
        self.assertEqual('P001', found[0])

    def test_write_inside_echo_is_rejected(self):
        found = parse_error('scene(echo(copies: 6).write(o0))')
        self.assertIsNotNone(found)
        self.assertEqual('P005', found[0])
        self.assertIn('only allowed in statement context', found[1])

    def test_unbalanced_iterate_bracket_is_reported(self):
        found = parse_error('iterate(echo: 3, echo(copies: 2, mesh("box")')
        self.assertIsNotNone(found)
        self.assertEqual('P002', found[0])


if __name__ == '__main__':
    unittest.main()
