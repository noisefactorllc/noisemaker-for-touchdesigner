"""Phase 2 `scene()` transparency (.blend) and non-solid shapes in the 2.x DSL.

Canonical 2.x oracle (4a53b8f78434 / a67ecb07eeec) must parse cleanly:

    scene(mesh("sphere").material(solid(color: [1, 0.5, 0.2])
                                  .blend(mode: "alpha", opacity: 0.5)))
    scene(billboard(width: 0.5, height: 0.5))
    scene(sprite(size: 0.3))
    scene(line(points: [[0,0,0],[1,1,0]], width: 2))
    scene(ribbon(points: [[0,0,0],[1,0,0],[2,1,0]], width: 0.2))
    scene(mesh("box").wireframe(width: 1.5))

Grammar facts pinned here (reference/01-dsl-frontend.md):
  * §4.5 — a multi-element chain used as a value is wrapped once in a
    `{type:'Chain'}` node (so `mesh(...).material(...)` and
    `mesh(...).wireframe(...)` arrive as Chain, a lone `billboard(...)`/`line(...)`
    as a bare `Call`).
  * §4.5 — nested `solid(...)` inside `material(...)` is itself a Chain
    (`solid().blend()`); the blend kwargs stay inside that inner chain and are
    not hoisted onto `material`.
  * §4.2 — `mode: "alpha"` / `opacity: 0.5` are kwarg heads (plain IDENTs);
    `width` keeps its numeric value exactly (2 stays 2.0, not "2px").
  * §4.5 — `[[0,0,0],[1,1,0]]` is an ArrayLiteral of ArrayLiterals, so point
    lists keep their 3-component shape instead of flattening.

`scene` has no 2.x effect JSON here, so the validator reports S001 on the head
and S005 on the now-first `write`; both are registry facts asserted below so a
grammar regression cannot hide behind them. Nested shape calls are expression
nodes and must NOT be reported as unknown effects.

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

SEARCH = 'search synth, render\n'

BLEND = ('mesh("sphere").material(solid(color: [1, 0.5, 0.2])'
         '.blend(mode: "alpha", opacity: 0.5))')
BILLBOARD = 'billboard(width: 0.5, height: 0.5)'
SPRITE = 'sprite(size: 0.3)'
LINE = 'line(points: [[0,0,0],[1,1,0]], width: 2)'
RIBBON = 'ribbon(points: [[0,0,0],[1,0,0],[2,1,0]], width: 0.2)'
WIREFRAME = 'mesh("box").wireframe(width: 1.5)'

ORACLE = ''.join('scene(%s).write(o%d)\n' % (shape, i)
                 for i, shape in enumerate(
                     [BLEND, BILLBOARD, SPRITE, LINE, RIBBON, WIREFRAME]))

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def parse_program(body):
    return parse(lex(SEARCH + body), registry())


def shape_arg(body):
    """The single positional arg node of the `scene(...)` head."""
    plan = parse_program(body)['plans'][0]
    call = plan['chain'][0]
    assert call['name'] == 'scene', call
    assert len(call['args']) == 1, call['args']
    return call['args'][0]


def values(array_node):
    return [e['value'] for e in array_node['elements']]


def point_lists(array_node):
    return [values(el) for el in array_node['elements']]


def parse_error(body):
    try:
        parse_program(body)
    except DslSyntaxError as err:
        return err.diagnostic['code'], err.message
    return None


def diagnostics(body):
    graph = validate(parse_program(body), registry())
    return [(d['code'], d['message']) for d in graph['diagnostics']]


class OracleProgramTest(unittest.TestCase):

    def test_all_six_shapes_parse_in_one_program(self):
        program = parse_program(ORACLE)
        self.assertEqual(6, len(program['plans']))
        self.assertEqual(['o%d' % i for i in range(6)],
                         [p['write']['name'] for p in program['plans']])
        self.assertEqual(['scene'] * 6,
                         [p['chain'][0]['name'] for p in program['plans']])

    def test_scene_heads_keep_their_source_lines(self):
        locs = [p['chain'][0]['loc'] for p in parse_program(ORACLE)['plans']]
        # `search` is line 1, so the six statements are lines 2..7, col 1.
        self.assertEqual([{'line': n, 'col': 1} for n in range(2, 8)], locs)

    def test_write_surface_is_an_output_ref(self):
        for plan in parse_program(ORACLE)['plans']:
            self.assertEqual('OutputRef', plan['write']['type'])
            self.assertEqual('Write', plan['chain'][1]['type'])


class BlendChainTest(unittest.TestCase):

    def test_material_arg_is_a_chain_of_solid_then_blend(self):
        material = shape_arg('scene(%s)' % BLEND)['chain'][1]
        self.assertEqual('material', material['name'])
        inner = material['args'][0]
        self.assertEqual('Chain', inner['type'])
        self.assertEqual(['solid', 'blend'], [c['name'] for c in inner['chain']])

    def test_solid_color_keeps_three_components(self):
        solid = shape_arg('scene(%s)' % BLEND)['chain'][1]['args'][0]['chain'][0]
        self.assertEqual('solid', solid['name'])
        self.assertEqual([], solid['args'])
        self.assertEqual([1.0, 0.5, 0.2], values(solid['kwargs']['color']))

    def test_blend_kwargs_are_not_hoisted_onto_material(self):
        material = shape_arg('scene(%s)' % BLEND)['chain'][1]
        self.assertNotIn('kwargs', material)
        blend = material['args'][0]['chain'][1]
        self.assertEqual('blend', blend['name'])
        self.assertEqual([], blend['args'])
        self.assertEqual({'mode', 'opacity'}, set(blend['kwargs']))
        self.assertFalse(blend.get('_mixedArgs'))

    def test_blend_mode_string_and_opacity_number(self):
        blend = shape_arg('scene(%s)' % BLEND)['chain'][1]['args'][0]['chain'][1]
        self.assertEqual('String', blend['kwargs']['mode']['type'])
        self.assertEqual('alpha', blend['kwargs']['mode']['value'])
        self.assertEqual('Number', blend['kwargs']['opacity']['type'])
        self.assertEqual(0.5, blend['kwargs']['opacity']['value'])
        self.assertEqual({'line': 2, 'col': 89},
                         blend['kwargs']['opacity']['loc'])

    def test_add_mode_and_swapped_kwarg_order_agree(self):
        for body in ('scene(mesh("s").material(solid(color: [1, 1, 1])'
                     '.blend(mode: "add", opacity: 0.5)))',
                     'scene(mesh("s").material(solid(color: [1, 1, 1])'
                     '.blend(opacity: 0.5, mode: "add")))'):
            with self.subTest(body=body):
                blend = shape_arg(body)['chain'][1]['args'][0]['chain'][1]
                self.assertEqual('add', blend['kwargs']['mode']['value'])
                self.assertEqual(0.5, blend['kwargs']['opacity']['value'])

    def test_three_level_nesting_sprite_solid_blend(self):
        sprite = shape_arg('scene(sprite(size: 0.3).material(solid(color: [1, 1, 1])'
                           '.blend(mode: "alpha", opacity: 0.5)))')
        self.assertEqual('Chain', sprite['type'])
        self.assertEqual(['sprite', 'material'], [c['name'] for c in sprite['chain']])
        self.assertEqual(0.3, sprite['chain'][0]['kwargs']['size']['value'])


class NonSolidShapeTest(unittest.TestCase):

    def test_billboard_is_a_bare_call_with_width_and_height(self):
        node = shape_arg('scene(%s)' % BILLBOARD)
        self.assertEqual('Call', node['type'])
        self.assertEqual('billboard', node['name'])
        self.assertEqual([], node['args'])
        self.assertEqual({'width', 'height'}, set(node['kwargs']))
        self.assertEqual([0.5, 0.5],
                         [v['value'] for v in node['kwargs'].values()])

    def test_sprite_size_kwarg_and_source_col(self):
        node = shape_arg('scene(%s)' % SPRITE)
        self.assertEqual('sprite', node['name'])
        self.assertEqual({'size'}, set(node['kwargs']))
        self.assertEqual(0.3, node['kwargs']['size']['value'])
        self.assertEqual({'line': 2, 'col': 20}, node['kwargs']['size']['loc'])

    def test_line_points_keep_three_components(self):
        node = shape_arg('scene(%s)' % LINE)
        self.assertEqual('line', node['name'])
        self.assertEqual([[0.0, 0.0, 0.0], [1.0, 1.0, 0.0]],
                         point_lists(node['kwargs']['points']))
        self.assertEqual('ArrayLiteral', node['kwargs']['points']['type'])

    def test_line_width_two_stays_a_number(self):
        node = shape_arg('scene(%s)' % LINE)
        self.assertEqual('Number', node['kwargs']['width']['type'])
        self.assertEqual(2.0, node['kwargs']['width']['value'])

    def test_ribbon_has_three_points_and_fractional_width(self):
        node = shape_arg('scene(%s)' % RIBBON)
        self.assertEqual('ribbon', node['name'])
        self.assertEqual([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [2.0, 1.0, 0.0]],
                         point_lists(node['kwargs']['points']))
        self.assertEqual(0.2, node['kwargs']['width']['value'])

    def test_wireframe_is_a_trailing_chain_element_on_mesh(self):
        node = shape_arg('scene(%s)' % WIREFRAME)
        self.assertEqual('Chain', node['type'])
        self.assertEqual(['mesh', 'wireframe'], [c['name'] for c in node['chain']])
        mesh = node['chain'][0]
        self.assertEqual('mesh', mesh['name'])
        self.assertEqual('box', mesh['args'][0]['value'])
        self.assertEqual(1.5, node['chain'][1]['kwargs']['width']['value'])
        self.assertEqual({'width'}, set(node['chain'][1]['kwargs']))

    def test_wireframe_after_other_shapes(self):
        for head in ('billboard(width: 0.5)', 'sprite(size: 0.3)',
                     'ribbon(points: [[0,0,0],[1,0,0]], width: 0.2)'):
            with self.subTest(head=head):
                node = shape_arg('scene(%s.wireframe(width: 2))' % head)
                self.assertEqual('Chain', node['type'])
                self.assertEqual('wireframe', node['chain'][-1]['name'])
                self.assertEqual(2.0, node['chain'][-1]['kwargs']['width']['value'])


class LayoutAndEdgeCaseTest(unittest.TestCase):

    def test_multiline_chain_parses_and_keeps_line_numbers(self):
        # `search` occupies line 1, so `scene(` is line 2, `mesh` line 3 and
        # the leading-dot `.wireframe` line 4 — newlines never end a chain.
        node = shape_arg('scene(\n  mesh("box")\n    .wireframe(width: 1.5)\n)')
        self.assertEqual(['mesh', 'wireframe'], [c['name'] for c in node['chain']])
        self.assertEqual({'line': 3, 'col': 3}, node['chain'][0]['loc'])
        self.assertEqual({'line': 4, 'col': 6}, node['chain'][1]['loc'])

    def test_padded_and_compact_spellings_agree(self):
        compact = shape_arg('scene(billboard(width:0.5,height:0.5))')
        padded = shape_arg('scene( billboard( width : 0.5 , height : 0.5 ) )')
        self.assertEqual([0.5, 0.5],
                         [compact['kwargs']['width']['value'],
                          compact['kwargs']['height']['value']])
        self.assertEqual([v['value'] for v in padded['kwargs'].values()],
                         [v['value'] for v in compact['kwargs'].values()])

    def test_trailing_comma_after_last_kwarg_is_accepted(self):
        node = shape_arg('scene(billboard(width: 0.5, height: 0.5,))')
        self.assertEqual({'width', 'height'}, set(node['kwargs']))

    def test_folded_arithmetic_width(self):
        node = shape_arg('scene(line(points: [[0,0,0],[1,1,0]], width: 1 + 1))')
        self.assertEqual(2.0, node['kwargs']['width']['value'])

    def test_missing_closing_paren_is_reported(self):
        found = parse_error('scene(%s' % WIREFRAME)
        self.assertIsNotNone(found)
        self.assertEqual('P002', found[0])

    def test_kwarg_without_value_is_reported(self):
        found = parse_error('scene(billboard(width: ))')
        self.assertIsNotNone(found)
        self.assertEqual('P001', found[0])

    def test_write_inside_expression_context_is_rejected(self):
        # `.write()` is statement-only (reference/01 §4.1.2d).
        found = parse_error('scene(sprite(size: 0.3).write(o0))')
        self.assertIsNotNone(found)
        self.assertEqual('P005', found[0])

    def test_lexing_is_stable_and_counts_shape_calls(self):
        src = SEARCH + ORACLE
        first = [(t.type, t.lexeme) for t in lex(src)]
        self.assertEqual(first, [(t.type, t.lexeme) for t in lex(src)])
        names = [lx for ty, lx in first if ty == 'IDENT']
        for shape in ('billboard', 'sprite', 'line', 'ribbon',
                      'wireframe', 'blend', 'solid'):
            self.assertEqual(1, names.count(shape), shape)


class SceneRegistryTest(unittest.TestCase):

    def test_scene_head_is_unknown_effect_and_shapes_are_not(self):
        for shape in (BLEND, BILLBOARD, SPRITE, LINE, RIBBON, WIREFRAME):
            with self.subTest(shape=shape):
                codes = [c for c, _ in diagnostics('scene(%s).write(o0)' % shape)]
                self.assertEqual(1, codes.count('S001'))
                self.assertEqual(['S001', 'S005'], codes)


if __name__ == '__main__':
    unittest.main()
