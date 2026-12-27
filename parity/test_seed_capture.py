#!/usr/bin/env python3
"""A replacing let that calls its own name reads the binding it shadows (2.x).

`let c = noise()` then `let c = blendMode(blendTex: c())` re-binds `c`. The
`c()` in the blend's argument is resolved where the let is declared, so it
names the first noise and that noise's output becomes the blend's `blendTex`
input. The `c()` written after the re-binding names the blend itself. The
renamed form binds the blend to `d` and calls `d()`, and produces the same
graph: the nested reference is captured lexically, not drawn again.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

HEAD = 'search synth, mixer\nseed 7\n'

REPLACING = HEAD + (
    'let c = noise()\n'
    'let c = blendMode(blendTex: c())\n'
    'noise().c().noise().write(o0)\n'
    'render(o0)\n'
)

RENAMED = HEAD + (
    'let c = noise()\n'
    'let d = blendMode(blendTex: c())\n'
    'noise().d().noise().write(o0)\n'
    'render(o0)\n'
)


def _graph(src):
    return compile_graph(src, EffectRegistry.load_from_directory())


def _seed(pass_):
    """Only noise passes carry a seed; every other row reports None."""
    return pass_['uniforms'].get('seed') if pass_['func'] == 'noise' else None


def _steps(graph):
    """Every pass in emission order: function, seed, node id, bound inputs."""
    return [(p['func'], _seed(p), p['nodeId'],
             tuple(sorted(p['inputs'].items())))
            for p in graph['passes']]


def _noise_seeds(graph):
    return [p['uniforms'].get('seed') for p in graph['passes']
            if p['func'] == 'noise']


class SeedCaptureTest(unittest.TestCase):
    def test_nested_texture_binds_the_noise_before_the_blend(self):
        graph = _graph(REPLACING)
        blend = [p for p in graph['passes'] if p['func'] == 'blendMode']
        self.assertEqual(1, len(blend))
        self.assertEqual({'inputTex': 'node_0_out', 'tex': 'node_1_out'},
                         blend[0]['inputs'])
        # The captured input is the first noise's render target: node_0 draws
        # seed 22 and that resource is allocated in the graph.
        by_id = {p['nodeId']: p for p in graph['passes']}
        self.assertEqual('noise', by_id['node_0']['func'])
        self.assertEqual(22, by_id['node_0']['uniforms']['seed'])
        self.assertIn('node_0_out', graph['textures'])
        self.assertIn('node_0_out', graph['allocations'])
        self.assertIn('node_1_out', graph['textures'])

    def test_outer_call_after_rebinding_names_the_blend(self):
        # Steps: chain node_0, then the captured let:c noise on node_1 that the
        # blend consumes, the blend itself, closing noise, blit.
        self.assertEqual(
            [('noise', 22, 'node_0', ()),
             ('noise', 83, 'node_1', ()),
             ('blendMode', None, 'node_2',
              (('inputTex', 'node_0_out'), ('tex', 'node_1_out'))),
             ('noise', 61, 'node_3', ()),
             ('blit', None, 'node_4', (('src', 'node_3_out'),))],
            _steps(_graph(REPLACING)))
        self.assertEqual([22, 83, 61], _noise_seeds(_graph(REPLACING)))

    def test_replacing_let_draws_what_the_renamed_let_draws(self):
        replacing = _graph(REPLACING)
        renamed = _graph(RENAMED)
        self.assertEqual([('noise', 22, 'node_0', ()),
                          ('noise', 83, 'node_1', ()),
                          ('blendMode', None, 'node_2',
                           (('inputTex', 'node_0_out'), ('tex', 'node_1_out'))),
                          ('noise', 61, 'node_3', ()),
                          ('blit', None, 'node_4', (('src', 'node_3_out'),))],
                         _steps(renamed))
        self.assertEqual([22, 83, 61], _noise_seeds(renamed))
        self.assertEqual(_steps(renamed), _steps(replacing))
        self.assertEqual(renamed['textures'], replacing['textures'])
        self.assertEqual(renamed['allocations'], replacing['allocations'])


if __name__ == '__main__':
    unittest.main()
