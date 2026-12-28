"""W26 P1-8 signal-expression forms in the 2.x DSL frontend.

Two canonical calls must lex and parse unchanged inside a `scene(...)` argument
list (and, equivalently, inside an effect argument list):

  * ``map(0.5, [0, 1], [0, 10], clamp: true)``
  * ``snoise(1.0, 2.0, 3.0, seed: 7)``

Rules exercised (reference/01-dsl-frontend.md):
  * §4.2 — a call list may interleave positional args with a trailing
    `IDENT COLON` kwarg group; mixing sets `_mixedArgs` so the validator binds
    positionals in declaration order instead of by index.
  * §4.5 — `[0, 1]` builds an `ArrayLiteral` node with per-element `loc`, so the
    range pairs survive as arrays rather than being flattened or folded.
  * §4.3/§1.4 rule 14 — `map`/`snoise`/`scene`/`clamp`/`seed` are plain
    `IDENT`s; none is a reserved word, so `clamp: true` is a kwarg head and not
    a keyword token.
  * §4.4 — arithmetic operands must be numeric literals, so `snoise(...) + map(...)`
    is a deliberate `Expected number` error, not a signal-grammar defect.

`scene` is not a registered 2.x effect, so the validator reports `S001`
(unknown effect) for it; that is a registry fact, asserted here so a future
grammar change is caught. Signal calls nested in an argument position are
opaque expression nodes and must NOT be reported as unknown effects.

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

MAP = 'map(0.5, [0, 1], [0, 10], clamp: true)'
SNOISE = 'snoise(1.0, 2.0, 3.0, seed: 7)'

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def parse_program(body):
    return parse(lex('search synth\n%s\n' % body), registry())


def first_call(body):
    """First chain element of the first plan (a `scene(...)`/`noise(...)` call)."""
    return parse_program(body)['plans'][0]['chain'][0]


def arg_calls(body):
    """The `Call` nodes that are direct positional args of the first chain element."""
    return [a for a in first_call(body)['args'] if a.get('type') == 'Call']


def single_arg_call(body):
    calls = arg_calls(body)
    assert len(calls) == 1, calls
    return calls[0]


def token_signature(src):
    return [(t.type, t.lexeme) for t in lex(src)]


def parse_error(body):
    try:
        parse_program(body)
    except DslSyntaxError as err:
        return err.diagnostic['code'], err.message
    return None


def diagnostics(body):
    graph = validate(parse_program(body), registry())
    return [(d['code'], d['message']) for d in graph['diagnostics']]


class CanonicalFormTest(unittest.TestCase):

    def test_map_inside_scene_is_a_call_with_two_range_arrays(self):
        call = single_arg_call('scene(%s)' % MAP)
        self.assertEqual('map', call['name'])
        self.assertEqual(['Number', 'ArrayLiteral', 'ArrayLiteral'],
                         [a['type'] for a in call['args']])
        self.assertEqual(0.5, call['args'][0]['value'])
        self.assertEqual([[0.0, 1.0], [0.0, 10.0]],
                         [[e['value'] for e in a['elements']] for a in call['args'][1:]])

    def test_map_clamp_kwarg_is_a_boolean_true(self):
        call = single_arg_call('scene(%s)' % MAP)
        self.assertEqual({'clamp'}, set(call['kwargs']))
        self.assertEqual('Boolean', call['kwargs']['clamp']['type'])
        self.assertIs(True, call['kwargs']['clamp']['value'])

    def test_map_positional_plus_kwarg_sets_mixed_args(self):
        call = single_arg_call('scene(%s)' % MAP)
        self.assertTrue(call.get('_mixedArgs'))

    def test_snoise_inside_scene_has_three_floats_and_a_seed_kwarg(self):
        call = single_arg_call('scene(%s)' % SNOISE)
        self.assertEqual('snoise', call['name'])
        self.assertEqual([1.0, 2.0, 3.0], [a['value'] for a in call['args']])
        self.assertEqual(7.0, call['kwargs']['seed']['value'])
        self.assertTrue(call.get('_mixedArgs'))

    def test_both_signals_coexist_in_one_argument_list(self):
        calls = arg_calls('scene(%s, %s)' % (MAP, SNOISE))
        self.assertEqual(['map', 'snoise'], [c['name'] for c in calls])

    def test_signals_are_opaque_args_of_a_real_effect(self):
        # `noise(scaleX: <signal>)` must parse; the nested calls stay expression
        # nodes and are never resolved as effects.
        for body in ('noise(scaleX: %s).write(o0)' % MAP,
                     'noise(scaleX: %s).write(o0)' % SNOISE):
            with self.subTest(body=body):
                node = (first_call(body).get('kwargs') or {}).get('scaleX')
                self.assertEqual('Call', node['type'])
                codes = [c for c, _ in diagnostics(body)]
                self.assertNotIn('S001', codes)

    def test_signal_chain_in_let_binding_and_use(self):
        body = 'let s = %s\nnoise(scaleX: s).write(o0)' % SNOISE
        program = parse_program(body)
        # `let` bindings are hoisted into the program-level `vars` list; the
        # plan chain holds only the effect and its write.
        self.assertEqual(dict, type(program))
        binding = program['vars'][0]
        self.assertEqual('VarAssign', binding['type'])
        self.assertEqual('s', binding['name'])
        self.assertEqual('Call', binding['expr']['type'])
        self.assertEqual('snoise', binding['expr']['name'])
        self.assertNotIn('S001', [c for c, _ in diagnostics(body)])


class WhitespaceAndLayoutTest(unittest.TestCase):

    def test_compact_and_padded_spellings_agree(self):
        compact = single_arg_call('scene(map(0.5,[0,1],[0,10],clamp:true))')
        padded = single_arg_call('scene(map(0.5, [ 0 , 1 ], [ 0 , 10 ], clamp: true))')
        self.assertEqual(compact['args'][0]['value'], padded['args'][0]['value'])
        self.assertEqual([[0.0, 1.0], [0.0, 10.0]],
                         [[e['value'] for e in a['elements']] for a in padded['args'][1:]])
        self.assertIs(True, padded['kwargs']['clamp']['value'])

    def test_multiline_call_bodies_parse_and_keep_line_numbers(self):
        call = single_arg_call('scene(\n  map(\n    snoise(1.0, 2.0, 3.0, seed: 7),\n'
                              '    [0, 1],\n    [0, 10],\n    clamp: true\n  )\n)')
        self.assertEqual('map', call['name'])
        self.assertEqual('Call', call['args'][0]['type'])
        # Body begins on line 2; `map(` on 3, `snoise(` on 4, `clamp: true` on 7.
        self.assertEqual(4, call['args'][0]['loc']['line'])
        self.assertEqual({'line': 7, 'col': 12}, call['kwargs']['clamp']['loc'])

    def test_map_call_and_clamp_kwarg_columns(self):
        # `scene(` is 6 chars: `map` starts at column 7. A kwarg's `loc` is the
        # value token, not the key: `clamp` is at 35, its `true` at 40.
        call = single_arg_call('scene(%s)' % MAP)
        self.assertEqual({'line': 2, 'col': 7}, call['loc'])
        self.assertEqual({'line': 2, 'col': 40}, call['kwargs']['clamp']['loc'])

    def test_snoise_seed_kwarg_column(self):
        # `seed` starts at column 30 inside the call (column 23 in SNOISE itself);
        # a kwarg's `loc` is its value, so `7` at 35.
        call = single_arg_call('scene(%s)' % SNOISE)
        self.assertEqual({'line': 2, 'col': 35}, call['kwargs']['seed']['loc'])

    def test_trailing_comment_after_the_call_is_ignored(self):
        self.assertEqual('map', single_arg_call('scene(%s) // note' % MAP)['name'])


class EdgeCaseTest(unittest.TestCase):

    def test_trailing_comma_in_signal_call_lists_is_accepted(self):
        self.assertEqual('snoise',
                         single_arg_call('scene(snoise(1.0, 2.0, 3.0, seed: 7,))')['name'])

    def test_clamp_false_stays_a_boolean(self):
        call = single_arg_call('scene(map(0.5, [0, 1], [0, 10], clamp: false))')
        self.assertIs(False, call['kwargs']['clamp']['value'])

    def test_negative_and_exponent_operands_keep_exact_values(self):
        call = single_arg_call('scene(map(-0.5, [-1, 1], [0.0, 1e1], clamp: true))')
        self.assertEqual(-0.5, call['args'][0]['value'])
        self.assertEqual([-1.0, 1.0], [e['value'] for e in call['args'][1]['elements']])
        self.assertEqual([0.0, 10.0], [e['value'] for e in call['args'][2]['elements']])

    def test_arithmetic_across_signal_calls_is_still_a_number_error(self):
        # reference/01 §4.4: operands must fold to literals. Documented behaviour,
        # asserted so the signal grammar is not "fixed" into accepting identifiers.
        found = parse_error('scene(%s + %s)' % (SNOISE, MAP))
        self.assertIsNotNone(found)
        self.assertEqual('P001', found[0])
        self.assertIn('Expected number', found[1])

    def test_missing_closing_paren_is_reported(self):
        found = parse_error('scene(%s' % MAP)
        self.assertIsNotNone(found)
        self.assertEqual('P002', found[0])

    def test_lexing_is_stable_across_repeats(self):
        src = 'search synth\nscene(%s, %s)\n' % (MAP, SNOISE)
        first = token_signature(src)
        self.assertEqual(first, token_signature(src))
        self.assertEqual(3, sum(1 for t in first if t[0] in ('LPAREN', 'RPAREN')) // 2)


class SceneRegistryTest(unittest.TestCase):

    def test_scene_head_is_parsed_but_not_a_registered_effect(self):
        # The grammar accepts `scene(...)`; the 2.x effect registry has no such
        # effect, so validation reports S001 on the head only.
        codes = [c for c, _ in diagnostics('scene(%s).write(o0)' % MAP)]
        self.assertIn('S001', codes)
        self.assertEqual(1, codes.count('S001'))


if __name__ == '__main__':
    unittest.main()
