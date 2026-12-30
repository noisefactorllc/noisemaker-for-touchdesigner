#!/usr/bin/env python3
"""Regression: explicit heightTex keeps its own source instead of the default chain.

A `lighting(heightTex: read(o1))` chain must bind heightMap to the texture written
to o1 by an earlier generated chain, while the color sampler stays on the main
chain that feeds the lighting step.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402


class TestHeightTexBinding(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def test_explicit_height_tex_binds_earlier_output_not_default_chain(self):
        src = (
            'search synth, filter, mixer\n'
            'shaders 1.0\n'
            'noise().write(o1)\n'
            'noise().lighting(heightTex: read(o1)).write(o0)\n'
            'render(o0)\n'
        )
        graph = compile_graph(src, self.registry)
        passes = graph['passes']

        # The o1 write must precede the lighting step it feeds.
        o1_index = next(i for i, p in enumerate(passes)
                        if p['passType'] == 'blit'
                        and p['outputs'].get('color') == 'global_o1')
        lit_index = next(i for i, p in enumerate(passes)
                         if p['effectKey'] == 'filter.lighting')
        o0_index = next(i for i, p in enumerate(passes)
                        if p['passType'] == 'blit'
                        and p['outputs'].get('color') == 'global_o0')
        self.assertLess(o1_index, lit_index)
        self.assertLess(lit_index, o0_index)

        lighting = passes[lit_index]['inputs']
        height_map = lighting['heightMap']
        color_sampler = lighting['inputTex']

        # heightMap comes from o1, never from the main chain feeding lighting.
        self.assertEqual(height_map, 'global_o1')
        self.assertNotEqual(height_map, color_sampler)

        # Color sampler stays on the main chain: the node written by the o0 chain.
        self.assertTrue(color_sampler.startswith('node_'))
        self.assertEqual(color_sampler, passes[lit_index - 1]['outputs']['fragColor'])
        self.assertEqual(passes[o0_index]['inputs']['src'], passes[lit_index]['outputs']['fragColor'])

    def lighting_passes(self, graph):
        return [p for p in graph['passes'] if p['effectKey'] == 'filter.lighting']

    def test_height_tex_named_read_binds_only_the_height_map(self):
        # `read(o1)` inside heightTex names one surface, so only heightMap moves:
        # the color sampler keeps tracking the main chain (probe: node_N_out).
        graph = compile_graph(
            'search synth, filter, mixer\n'
            'shaders 1.0\n'
            'noise().lighting(heightTex: read(o1)).write(o0)\n'
            'render(o0)\n', self.registry)
        lighting = self.lighting_passes(graph)
        self.assertEqual(len(lighting), 1)
        inputs = lighting[0]['inputs']
        self.assertEqual(inputs['heightMap'], 'global_o1')
        self.assertTrue(inputs['inputTex'].startswith('node_'))

    def test_height_tex_read_of_a_later_write_stays_a_feedback_read(self):
        # The 2.x double-buffer contract makes a read before the write legal, so a
        # heightTex read of a surface written later must still compile and bind the
        # surface name rather than silently fall back to the chain.
        graph = compile_graph(
            'search synth, filter, mixer\n'
            'shaders 1.0\n'
            'noise().lighting(heightTex: read(o1)).write(o0)\n'
            'noise().write(o1)\n'
            'render(o0)\n', self.registry)
        lighting = self.lighting_passes(graph)
        self.assertEqual(lighting[0]['inputs']['heightMap'], 'global_o1')
        self.assertTrue(lighting[0]['inputs']['inputTex'].startswith('node_'))
        # The o1 write lands after the lighting step that read it.
        lit_index = graph['passes'].index(lighting[0])
        self.assertTrue(any(p['passType'] == 'blit' and p['outputs'].get('color') == 'global_o1'
                            for p in graph['passes'][lit_index + 1:]))

    def test_height_tex_none_is_bound_as_none_not_the_default_chain(self):
        graph = compile_graph(
            'search synth, filter, mixer\n'
            'shaders 1.0\n'
            'noise().lighting(heightTex: none).write(o0)\n'
            'render(o0)\n', self.registry)
        inputs = self.lighting_passes(graph)[0]['inputs']
        self.assertEqual(inputs['heightMap'], 'none')
        self.assertNotEqual(inputs['heightMap'], inputs['inputTex'])

    def test_each_lighting_step_keeps_its_own_height_tex(self):
        # Two authored lighting steps in one chain must not share one heightMap.
        graph = compile_graph(
            'search synth, filter, mixer\n'
            'shaders 1.0\n'
            'noise().write(o1)\n'
            'perlin().write(o2)\n'
            'noise().lighting(heightTex: read(o1)).lighting(heightTex: read(o2)).write(o0)\n'
            'render(o0)\n', self.registry)
        heights = [p['inputs']['heightMap'] for p in self.lighting_passes(graph)]
        self.assertEqual(heights, ['global_o1', 'global_o2'])

    def test_a_chain_inside_height_tex_is_diagnosed_at_the_read(self):
        # Only effect calls may run in a bound argument chain: `read(o1).blur()`
        # reports S001 on the `read(` token (line 4, column 29), not on blur().
        src = ('search synth, filter, mixer\n'
               'shaders 1.0\n'
               'noise().write(o1)\n'
               'noise().lighting(heightTex: read(o1).blur()).write(o0)\n'
               'render(o0)\n')
        with self.assertRaises(CompileError) as caught:
            compile_graph(src, self.registry)
        diagnostics = caught.exception.diagnostics
        self.assertEqual([d['code'] for d in diagnostics], ['S001'])
        self.assertIn("'heightMap'", diagnostics[0]['message'])
        # Locate the offending `read(` in the source itself: the diagnostic must point
        # at that token, on that line — derived from the text, not copied from a run.
        lines = src.splitlines()
        line_no = next(i for i, line in enumerate(lines, 1) if 'heightTex: read(o1).blur()' in line)
        self.assertEqual(diagnostics[0]['line'], line_no)
        self.assertEqual(diagnostics[0]['column'], lines[line_no - 1].index('read(o1)') + 1)

    def test_height_tex_is_not_inherited_by_a_later_lighting_step(self):
        # Only the authored step carries an explicit heightMap; a following
        # lighting() with no heightTex must self-sample its own chain texture instead
        # of inheriting the earlier surface.
        graph = compile_graph(
            'search synth, filter, mixer\n'
            'shaders 1.0\n'
            'noise().write(o1)\n'
            'noise().lighting(heightTex: read(o1)).lighting().write(o0)\n'
            'render(o0)\n', self.registry)
        lighting = self.lighting_passes(graph)
        self.assertEqual(lighting[0]['inputs']['heightMap'], 'global_o1')
        # The bare step's height map is its own current chain texture, i.e. the same
        # surface it samples for colour — the documented unspecified-arg default.
        self.assertEqual(lighting[1]['inputs']['heightMap'], lighting[1]['inputs']['inputTex'])
        self.assertNotEqual(lighting[1]['inputs']['heightMap'], 'global_o1')

    def test_height_tex_accepts_only_the_declared_lighting_arguments(self):
        # A neighbouring surface name (diffuseTex) is not a lighting() parameter in
        # 2.x; it must be diagnosed rather than silently dropped.
        src = ('search synth, filter, mixer\n'
               'shaders 1.0\n'
               'noise().lighting(diffuseTex: read(o1)).write(o0)\n'
               'render(o0)\n')
        with self.assertRaises(CompileError) as caught:
            compile_graph(src, self.registry)
        diagnostics = caught.exception.diagnostics
        self.assertEqual([d['code'] for d in diagnostics], ['S001'])
        self.assertIn("'diffuseTex'", diagnostics[0]['message'])
        self.assertEqual(diagnostics[0]['line'], 3)
        # The unknown-argument diagnostic is reported at the offending argument's
        # value expression, not at its key (validator: `_push_diag("S001", kw[key])`).
        self.assertEqual(diagnostics[0]['column'],
                         src.splitlines()[2].index('read(o1)') + 1)


if __name__ == '__main__':
    unittest.main()
