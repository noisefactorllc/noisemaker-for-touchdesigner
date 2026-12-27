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

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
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


if __name__ == '__main__':
    unittest.main()
