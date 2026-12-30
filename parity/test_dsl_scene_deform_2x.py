"""Phase 2 `scene()` `.deform()` parsing in the 2.x DSL.

Canonical 2.x oracle (a2bf4ff566db) must parse cleanly and keep every kwarg:

    scene(mesh("box").deform(mode: "twist", strength: 0.5)).write(o0)
    scene(mesh("plane").deform(mode: "wave", strength: 0.2,
                               frequency: 3, phase: 1.5)).write(o1)
    scene(mesh("sphere").deform(mode: "noise", strength: 0.15,
                                frequency: 2, seed: 42)).write(o2)
    scene(mesh("plane").deform(mode: "heightMap", strength: 0.5,
                               frequency: 1, heightMap: o1)).write(o3)
    scene(iterate(deform: 3,
                  mesh("box").deform(mode: "twist", strength: 0.5))).write(o4)

plus the remaining two modes of the six (`bend`, `taper`).

Grammar facts pinned here (reference/01-dsl-frontend.md):
  * §4.5 — `mesh(...).deform(...)` is a two-element chain used as a value, so
    `scene` receives ONE `{type:'Chain'}` arg whose `chain[0]` is the `mesh`
    call and whose `chain[1]` is the `deform` call. `deform` takes no
    positional args; every parameter is a kwarg.
  * §4.2 — `mode` keeps its raw string payload ("heightMap" stays
    case-sensitive and is NOT treated as a keyword); numeric kwargs stay
    numbers (3 -> 3.0, 0.15 stays 0.15).
  * §4.5 — `heightMap: o1` is built by `parsePrimary` as an `OutputRef` node,
    not a String/IDENT, so the surface binding survives parsing.
  * §1.3 — `deform` used as an `iterate` binder kwarg is a plain IDENT; the
    binder stays on the `iterate` call while the inner chain keeps its own
    `.deform()` call. The two must not shadow each other.

`scene` / `iterate` have no 2.x effect JSON in this repo, so the validator
reports S001 on each head and S005 on the now-first `write`; both are pinned
here so a grammar regression cannot hide behind them, and the shapes /
`deform` calls must NOT be reported as unknown effects.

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

TWIST = 'mesh("box").deform(mode: "twist", strength: 0.5)'
BEND = 'mesh("plane").deform(mode: "bend", strength: 0.5)'
TAPER = 'mesh("cone").deform(mode: "taper", strength: 0.7)'
WAVE = 'mesh("plane").deform(mode: "wave", strength: 0.2, frequency: 3, phase: 1.5)'
NOISE = 'mesh("sphere").deform(mode: "noise", strength: 0.15, frequency: 2, seed: 42)'
HEIGHT = ('mesh("plane").deform(mode: "heightMap", strength: 0.5,'
          ' frequency: 1, heightMap: o1)')
BINDER = 'iterate(deform: 3, mesh("box").deform(mode: "twist", strength: 0.5))'

SHAPES = [TWIST, BEND, TAPER, WAVE, NOISE, HEIGHT]

ORACLE = ''.join('scene(%s).write(o%d)\n' % (shape, i)
                 for i, shape in enumerate(SHAPES + [BINDER]))

ORACLE_CTX = ('scene(%s).write(o%d)\n' % (HEIGHT, 0)
              + 'scene(%s).write(o%d)\n' % (BINDER, 1))

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def parse_program(body):
    return parse(lex(SEARCH + body), registry())


def parse_body(body):
    return parse(lex(body), registry())


def shape_arg(body):
    """The single positional arg node of the `scene(...)` head."""
    plan = parse_program(body)['plans'][0]
    call = plan['chain'][0]
    assert call['name'] == 'scene', call
    assert len(call['args']) == 1, call['args']
    return call['args'][0]


def deform_of(shape):
    """The `.deform(...)` call of a `mesh(...).deform(...)` chain."""
    chain = shape_arg('scene(%s)' % shape)
    assert chain['type'] == 'Chain', chain
    nodes = [c for c in chain['chain'] if c['name'] == 'deform']
    assert len(nodes) == 1, chain['chain']
    return nodes[0]


def kwarg_values(call):
    """Literal kwarg payloads only; `heightMap: o1` is an OutputRef node."""
    return {k: v['value'] for k, v in call['kwargs'].items() if 'value' in v}


def parse_error(body):
    try:
        parse_program(body)
    except DslSyntaxError as err:
        return err.diagnostic['code'], err.message
    return None


class OracleProgramTest(unittest.TestCase):

    def test_all_seven_statements_parse(self):
        program = parse_program(ORACLE)
        self.assertEqual(7, len(program['plans']))
        self.assertEqual(['o%d' % i for i in range(7)],
                         [p['write']['name'] for p in program['plans']])
        self.assertEqual(['scene'] * 7,
                         [p['chain'][0]['name'] for p in program['plans']])

    def test_scene_heads_keep_their_source_lines(self):
        locs = [p['chain'][0]['loc'] for p in parse_program(ORACLE)['plans']]
        self.assertEqual([{'line': n, 'col': 1} for n in range(2, 9)], locs)

    def test_write_surface_is_an_output_ref(self):
        for plan in parse_program(ORACLE)['plans']:
            self.assertEqual('OutputRef', plan['write']['type'])
            self.assertEqual('Write', plan['chain'][1]['type'])

    def test_compile_stops_on_scene_and_iterate_only(self):
        with self.assertRaises(CompileError):
            compile_dsl(SEARCH + ORACLE, registry=registry())
        with self.assertRaises(CompileError) as ctx:
            compile_dsl(SEARCH + ORACLE_CTX, registry=registry())
        diags = ctx.exception.diagnostics
        # Per statement, in source order: unknown head (S001) then the write.
        self.assertEqual(['S001', 'S005', 'S001', 'S005'],
                         [d['code'] for d in diags])
        self.assertEqual(['scene', 'scene'],
                         [d['identifier'] for d in diags if d['code'] == 'S001'])
        # The nested `iterate(...)` is an argument, not a chain head.
        self.assertNotIn('iterate', ' '.join(d['message'] for d in diags))
        # No shape / `deform` call is reported as an unknown effect.
        self.assertNotIn('deform', ' '.join(d['message'] for d in diags))


class DeformModesTest(unittest.TestCase):

    def test_all_six_modes_are_parsed_verbatim(self):
        self.assertEqual(
            ['twist', 'bend', 'taper', 'wave', 'noise', 'heightMap'],
            [kwarg_values(deform_of(s))['mode'] for s in SHAPES])

    def test_mode_payload_is_case_sensitive_and_not_keywordised(self):
        self.assertEqual('heightMap', kwarg_values(deform_of(HEIGHT))['mode'])
        self.assertEqual('heightmap',
                         kwarg_values(deform_of('mesh("p").deform(mode: "heightmap")'))['mode'])

    def test_every_shape_lands_in_one_chain_of_mesh_then_deform(self):
        for shape in SHAPES:
            chain = shape_arg('scene(%s)' % shape)
            self.assertEqual('Chain', chain['type'])
            self.assertEqual(['mesh', 'deform'], [c['name'] for c in chain['chain']])
            self.assertEqual(2, len(chain['chain']))
            self.assertEqual([], chain['chain'][1]['args'])
            self.assertTrue(chain['chain'][1]['kwargs'])

    def test_twist_strength(self):
        self.assertEqual({'mode': 'twist', 'strength': 0.5},
                         kwarg_values(deform_of(TWIST)))
        self.assertEqual(['box'],
                         [a['value'] for a in shape_arg('scene(%s)' % TWIST)
                          ['chain'][0]['args']])

    def test_wave_keeps_frequency_and_phase(self):
        self.assertEqual({'mode': 'wave', 'strength': 0.2,
                          'frequency': 3.0, 'phase': 1.5},
                         kwarg_values(deform_of(WAVE)))

    def test_noise_keeps_seed(self):
        self.assertEqual({'mode': 'noise', 'strength': 0.15,
                          'frequency': 2.0, 'seed': 42.0},
                         kwarg_values(deform_of(NOISE)))

    def test_height_map_is_an_output_ref(self):
        call = deform_of(HEIGHT)
        self.assertEqual({'mode': 'heightMap', 'strength': 0.5, 'frequency': 1.0},
                         kwarg_values(call))
        bound = call['kwargs']['heightMap']
        self.assertEqual('OutputRef', bound['type'])
        self.assertEqual('o1', bound['name'])
        self.assertNotIn('value', bound)

    def test_kwarg_order_does_not_change_the_values(self):
        forward = kwarg_values(deform_of(HEIGHT))
        reversed_ = kwarg_values(deform_of(
            'mesh("plane").deform(heightMap: o1, frequency: 1,'
            ' strength: 0.5, mode: "heightMap")'))
        self.assertEqual(forward, reversed_)

    def test_repeated_deform_calls_stay_separate_chain_elements(self):
        chain = shape_arg('scene(mesh("plane").deform(mode: "wave", strength: 0.2)'
                          '.deform(mode: "twist", strength: 0.1)'
                          '.deform(mode: "taper", strength: 0.3))')
        self.assertEqual(['mesh', 'deform', 'deform', 'deform'],
                         [c['name'] for c in chain['chain']])
        self.assertEqual(['wave', 'twist', 'taper'],
                         [c['kwargs']['mode']['value'] for c in chain['chain'][1:]])

    def test_deform_lexes_as_a_plain_identifier(self):
        tokens = [(t.type, t.lexeme) for t in lex(
            'mesh("box").deform(mode: "twist", strength: 0.5)')]
        self.assertIn(('IDENT', 'deform'), tokens)
        self.assertNotIn('DEFORM', [t for t, _ in tokens])

    def test_multiline_deform_keeps_every_kwarg(self):
        node = shape_arg('scene(mesh("plane").deform(\n'
                         '  mode: "heightMap",\n'
                         '  strength: 0.5,\n'
                         '  frequency: 1,\n'
                         '  heightMap: o1\n'
                         '))')
        self.assertEqual(['mesh', 'deform'], [c['name'] for c in node['chain']])
        self.assertEqual({'mode': 'heightMap', 'strength': 0.5, 'frequency': 1.0},
                         kwarg_values(node['chain'][1]))


class IterateBinderTest(unittest.TestCase):

    def binder(self):
        plan = parse_program('scene(%s).write(o0)' % BINDER)['plans'][0]
        node = plan['chain'][0]['args'][0]
        self.assertEqual('iterate', node['name'])
        return node

    def test_iterate_deform_binder_is_a_kwarg(self):
        node = self.binder()
        self.assertIs(True, node.get('_mixedArgs'))
        self.assertEqual({'deform': 3.0},
                         {k: v['value'] for k, v in node['kwargs'].items()})

    def test_binder_does_not_shadow_the_inner_deform_call(self):
        node = self.binder()
        self.assertEqual(1, len(node['args']))
        inner = node['args'][0]
        self.assertEqual('Chain', inner['type'])
        self.assertEqual(['mesh', 'deform'], [c['name'] for c in inner['chain']])
        self.assertEqual({'mode': 'twist', 'strength': 0.5},
                         kwarg_values(inner['chain'][1]))

    def test_binder_survives_kwarg_reordering(self):
        for body in ('iterate(deform: 3, copies: 2, mesh("box"))',
                     'iterate(copies: 2, deform: 3, mesh("box"))'):
            node = parse_program('scene(%s).write(o0)' % body)['plans'][0]['chain'][0]['args'][0]
            self.assertEqual('iterate', node['name'])
            self.assertEqual(3.0, node['kwargs']['deform']['value'])
            self.assertIs(True, node.get('_mixedArgs'))


class DeformRegistryTest(unittest.TestCase):

    def test_only_scene_heads_are_unknown_effects(self):
        validated = validate(parse_program(ORACLE), registry())
        unknowns = [d['message'] for d in validated['diagnostics']
                    if d['code'] == 'S001']
        self.assertEqual(["Unknown effect: 'scene'"] * 7, unknowns)
        self.assertTrue(all('deform' not in m for m in unknowns))
        self.assertEqual(7, len(validated['plans']))


class Negative(unittest.TestCase):

    def test_write_inside_scene_expression_still_raises(self):
        found = parse_error('scene(mesh("box").deform(mode: "twist",'
                            ' strength: 0.5).write(o0)')
        self.assertIsNotNone(found)
        self.assertIn('only allowed in statement context', found[1])

    def test_missing_comma_between_deform_kwargs_raises(self):
        found = parse_error('scene(mesh("box").deform(mode: "twist"'
                            ' strength: 0.5)).write(o0)')
        self.assertIsNotNone(found)
        self.assertIn("Expect ')'", found[1])

    def test_empty_deform_kwarg_value_raises(self):
        found = parse_error('scene(mesh("box").deform(mode: "twist",'
                            ' strength: )).write(o0)')
        self.assertIsNotNone(found)
        self.assertIn('Expected expression', found[1])

    def test_unbalanced_deform_bracket_raises(self):
        found = parse_error('scene(mesh("plane").deform(mode: "wave",'
                            ' strength: 0.2)\n')
        self.assertIsNotNone(found)

    def test_deform_does_not_swallow_the_next_statement(self):
        plan = parse_program('scene(%s).write(o0)\n'
                             'scene(%s).write(o1)\n' % (TWIST, HEIGHT))
        self.assertEqual(2, len(plan['plans']))
        self.assertEqual(['o0', 'o1'],
                         [p['write']['name'] for p in plan['plans']])


if __name__ == '__main__':
    unittest.main()
