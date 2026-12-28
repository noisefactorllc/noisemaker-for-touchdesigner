"""Phase 2 `scene()` scatter + 2D filter `.scatter()` coexistence in the 2.x DSL.

Canonical 2.x oracle program (5464496c4640 scatter-filter.dsl) mixes three
spellings of "scatter" in one file and they must not shadow each other:

    gradient().scatter(radius: 2).write(o1)                     # filter.scatter chain call
    scene(scatter(layout: "cloud", count: 3,                    # points.scatter *argument*
                  mesh("box").material(surface(o1)))).write(o0)
    iterate(scatter: 3, gradient().scatter(radius: 2))          # kwarg named 'scatter'

Lexically all three are the same `IDENT "scatter"`; only position decides the
role. So the parser must resolve `scatter` by grammar position (chain element
after DOT vs. argument inside a call), not by name lookup. Non-vacuity: each
case is paired with the shape it must produce (call names, args vs kwargs,
terminal write surface, plan count) and with a malformed neighbour that must
still raise, so a parser that silently swallowed the scene() form or that
short-circuited the chain would fail here.

NOTE: this repo's effect registry has no `scene` / `iterate` effect JSON, so
compilation stops in the validator with S001 "Unknown effect". The parser must
still return a complete, well-shaped AST for those statements; these tests
assert exactly that and pin the validator diagnostics so a future parser change
that mangles the AST cannot be hidden behind the S001.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_dsl  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

SEARCH = 'search filter, synth, render, points\n'
REGISTRY = EffectRegistry.load_from_directory()

FILTER_2D = 'gradient().scatter(radius: 2).write(o1)\n'
SCENE = ('scene(scatter(layout: "cloud", count: 3, '
         'mesh("box").material(surface(o1)))).write(o0)\n')
ITERATE = 'iterate(scatter: 3, gradient().scatter(radius: 2)).write(o2)\n'
ORACLE = SEARCH + FILTER_2D + SCENE + ITERATE


def parse_body(body, search=SEARCH):
    return parse(lex(search + body), REGISTRY)


def names(chain):
    return [c.get('name') for c in chain if c.get('type') == 'Call']


class Filter2DScatter(unittest.TestCase):
    def test_chain_call_binds_radius_kwarg(self):
        prog = parse_body(FILTER_2D)
        self.assertEqual(len(prog['plans']), 1)
        plan = prog['plans'][0]
        self.assertEqual(names(plan['chain']), ['gradient', 'scatter'])
        scatter = plan['chain'][1]
        self.assertEqual(scatter['args'], [])
        self.assertEqual(scatter['kwargs']['radius']['value'], 2.0)
        self.assertNotIn('_mixedArgs', scatter)
        self.assertEqual(plan['write']['name'], 'o1')

    def test_filter_scatter_compiles(self):
        graph = compile_dsl(SEARCH + FILTER_2D)
        self.assertEqual(len(graph['passes']), 4)


class SceneScatterArgument(unittest.TestCase):
    def test_scene_arg_is_scatter_call_not_chain_element(self):
        prog = parse_body(SCENE)
        plan = prog['plans'][0]
        self.assertEqual(names(plan['chain']), ['scene'])
        self.assertEqual(plan['write']['name'], 'o0')

        scene = plan['chain'][0]
        self.assertNotIn('kwargs', scene)  # scene() itself takes one positional arg
        self.assertEqual(len(scene['args']), 1)
        arg = scene['args'][0]
        self.assertEqual(arg['type'], 'Call')
        self.assertEqual(arg['name'], 'scatter')

        # Mixed positional (mesh chain) + keyword (layout, count) form.
        self.assertIs(arg.get('_mixedArgs'), True)
        self.assertEqual(sorted(arg['kwargs']), ['count', 'layout'])
        self.assertEqual(arg['kwargs']['layout']['value'], 'cloud')
        self.assertEqual(arg['kwargs']['count']['value'], 3.0)

        mesh_arg = arg['args'][0]
        self.assertEqual(mesh_arg['type'], 'Chain')
        self.assertEqual(names(mesh_arg['chain']), ['mesh', 'material'])
        self.assertEqual(mesh_arg['chain'][0]['args'][0]['value'], 'box')
        material = mesh_arg['chain'][1]
        self.assertEqual(material['args'][0]['name'], 'surface')
        self.assertEqual(material['args'][0]['args'][0]['name'], 'o1')

    def test_scene_parser_ast_complete_despite_unknown_effect(self):
        validated = validate(parse(lex(SEARCH + SCENE), REGISTRY), REGISTRY)
        codes = sorted(d['code'] for d in validated['diagnostics'])
        self.assertEqual(codes, ['S001', 'S005'])
        messages = ' '.join(d['message'] for d in validated['diagnostics'])
        self.assertIn("Unknown effect: 'scene'", messages)
        self.assertEqual(len(validated['plans']), 1)

    def test_scene_coexists_with_2d_scatter_in_one_file(self):
        prog = parse_body(FILTER_2D + SCENE)
        self.assertEqual(len(prog['plans']), 2)
        self.assertEqual(names(prog['plans'][0]['chain']), ['gradient', 'scatter'])
        self.assertEqual(names(prog['plans'][1]['chain']), ['scene'])
        self.assertEqual([p['write']['name'] for p in prog['plans']], ['o1', 'o0'])


class IterateScatterKwarg(unittest.TestCase):
    def test_iterate_scatter_kwarg_and_inner_chain(self):
        prog = parse_body(ITERATE)
        iterate = prog['plans'][0]['chain'][0]
        self.assertEqual(iterate['name'], 'iterate')
        self.assertEqual(iterate['kwargs']['scatter']['value'], 3.0)
        self.assertEqual(len(iterate['args']), 1)
        body = iterate['args'][0]
        self.assertEqual(body['type'], 'Chain')
        self.assertEqual(names(body['chain']), ['gradient', 'scatter'])
        self.assertEqual(body['chain'][1]['kwargs']['radius']['value'], 2.0)

    def test_full_oracle_parses_to_three_plans(self):
        prog = parse(lex(ORACLE), REGISTRY)
        self.assertEqual(len(prog['plans']), 3)
        self.assertEqual([names(p['chain']) for p in prog['plans']],
                         [['gradient', 'scatter'], ['scene'], ['iterate']])
        self.assertEqual([p['write']['name'] for p in prog['plans']],
                         ['o1', 'o0', 'o2'])

    def test_oracle_diagnostics_are_only_the_missing_effects(self):
        validated = validate(parse(lex(ORACLE), REGISTRY), REGISTRY)
        unknown = sorted(d['message'] for d in validated['diagnostics']
                         if d['message'].startswith('Unknown effect'))
        self.assertEqual(unknown, ["Unknown effect: 'iterate'",
                                   "Unknown effect: 'scene'"])
        self.assertEqual(len(validated['plans']), 3)
        with self.assertRaises(CompileError):
            compile_dsl(ORACLE)


class Negative(unittest.TestCase):
    def test_unbalanced_scene_still_raises(self):
        with self.assertRaises(Exception):
            parse_body('scene(scatter(layout: "cloud", count: 3).write(o0)\n')

    def test_write_inside_scene_expression_still_raises(self):
        with self.assertRaises(Exception) as ctx:
            parse_body('iterate(scatter: 3, scene(scatter(layout: "cloud")).write(o0))\n')
        self.assertIn('only allowed in statement context', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
