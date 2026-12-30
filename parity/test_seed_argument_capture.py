#!/usr/bin/env python3
"""A let's saved argument keeps the texture of the let it was written in (2.x).

`let c = noise()` then `let c = blendMode(blendTex: c())` saves `c()` where the
blend is declared, so blendTex is the first noise, not the blend itself. A
later `let a = a()` re-binds `a` for the statements after it; the argument
saved in `c` still names the `a` declared before it, so the graph matches the
program with no third let.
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
    'noise().c().write(o0)\n'
    'render(o0)\n'
)

SHADOWED = HEAD + (
    'let a = noise()\n'
    'let c = blendMode(blendTex: a())\n'
    'let a = a()\n'
    'noise().c().write(o0)\n'
    'render(o0)\n'
)

UNSHADOWED = HEAD + (
    'let a = noise()\n'
    'let c = blendMode(blendTex: a())\n'
    'noise().c().write(o0)\n'
    'render(o0)\n'
)


def _graph(src):
    return compile_graph(src, EffectRegistry.load_from_directory())


def _row(graph, func):
    rows = [p for p in graph['passes'] if p['func'] == func]
    assert len(rows) == 1, rows
    return rows[0]


def _seeds(graph):
    return [p['uniforms'].get('seed') for p in graph['passes']
            if p['func'] == 'noise']


class SeedArgumentCaptureTest(unittest.TestCase):
    def test_blend_argument_binds_the_noise_before_the_rebinding(self):
        graph = _graph(REPLACING)
        by_id = {p['nodeId']: p for p in graph['passes']}
        blend = _row(graph, 'blendMode')
        # blendTex (shader input `tex`) is the saved `c()`: the 83-noise at
        # node_1. blendMode has no seed uniform, and node_1 has no inputTex;
        # the declaration-time 22-noise at node_0 feeds the blend's inputTex.
        self.assertEqual('node_1_out', blend['inputs']['tex'])
        self.assertEqual('noise', by_id['node_1']['func'])
        self.assertEqual(83, by_id['node_1']['uniforms']['seed'])
        self.assertEqual(22, by_id['node_0']['uniforms']['seed'])
        # The declaration-time noise feeds inputTex; the saved call is tex.
        self.assertEqual('node_0_out', blend['inputs']['inputTex'])
        self.assertNotEqual(blend['inputs']['inputTex'], blend['inputs']['tex'])
        self.assertEqual([22, 83], _seeds(graph)[:2])

    def test_no_pass_consumes_its_own_render_target(self):
        graph = _graph(REPLACING)
        for passed in graph['passes']:
            own = passed['nodeId'] + '_out'
            self.assertNotIn(own, passed['inputs'].values(), passed['nodeId'])
        blend = _row(graph, 'blendMode')
        produced = {p['nodeId'] + '_out' for p in graph['passes']}
        for bound in blend['inputs'].values():
            self.assertIn(bound, produced)

    def test_later_let_leaves_the_captured_texture_at_96(self):
        shadowed = _graph(SHADOWED)
        blend = _row(shadowed, 'blendMode')
        by_id = {p['nodeId']: p for p in shadowed['passes']}
        self.assertEqual('node_1_out', blend['inputs']['tex'])
        self.assertEqual(96, by_id['node_1']['uniforms']['seed'])
        self.assertEqual(22, by_id['node_0']['uniforms']['seed'])

    def test_two_later_lets_leave_the_captured_texture_alone(self):
        # A second rebinding block must not move the saved edge either: the
        # blend still reads the 96-noise, and the last `let a` adds no pass.
        graph = _graph(HEAD + (
            'let a = noise()\n'
            'let c = blendMode(blendTex: a())\n'
            'let a = noise()\n'
            'let a = perlin()\n'
            'noise().c().write(o0)\n'
            'render(o0)\n'
        ))
        blend = _row(graph, 'blendMode')
        by_id = {p['nodeId']: p for p in graph['passes']}
        self.assertEqual('node_1_out', blend['inputs']['tex'])
        self.assertEqual('node_0_out', blend['inputs']['inputTex'])
        self.assertEqual((2, 61), (by_id['node_0']['uniforms']['octaves'],
                                   by_id['node_0']['uniforms']['seed']))
        self.assertEqual((2, 96), (by_id['node_1']['uniforms']['octaves'],
                                   by_id['node_1']['uniforms']['seed']))
        self.assertEqual([p['func'] for p in graph['passes']],
                         ['noise', 'noise', 'blendMode', 'blit'])

    def test_third_let_compiles_to_the_graph_without_it(self):
        self.assertEqual(_seeds(_graph(UNSHADOWED))[:2], [22, 96])
        self.assertEqual(_seeds(_graph(SHADOWED))[:2], _seeds(_graph(UNSHADOWED))[:2])
        self.assertEqual(_row(_graph(SHADOWED), 'blendMode')['inputs'],
                         _row(_graph(UNSHADOWED), 'blendMode')['inputs'])


if __name__ == '__main__':
    unittest.main()
