#!/usr/bin/env python3
"""An inline solid between a point emitter and pointsRender resets particle ownership.

`noise().pointsEmit(stateSize: x64).solid().pointsRender()` replaces the emitter's
chain surface with the solid, so the draw must fall back to its own particle state:
stateSize 256 and its own cooperating xyz/rgba scope, not the replaced emitter's
`global_xyz_node_1`. A direct emitter chain keeps x64. Regression for the inline
starter carrying a stale particle cursor downstream.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

HEAD = 'search synth, points, render\nseed 7\n'


def _graph(body, registry):
    return compile_graph(HEAD + body + '\nrender(o0)', registry)


def _deposits(graph):
    return [p for p in graph['passes'] if p.get('func') == 'pointsRender']


class InlineParticleResetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def test_inline_solid_resets_to_default_particle_state(self):
        graph = _graph('noise().pointsEmit(stateSize: x64).solid()'
                       '.pointsRender().write(o0)', self.registry)
        deposits = _deposits(graph)
        self.assertTrue(deposits)
        for p in deposits:
            self.assertEqual(p['uniforms'].get('stateSize'), 256, p.get('progName'))
        samplers = [p for p in deposits if 'xyzTex' in p.get('inputs', {})]
        self.assertTrue(samplers)
        for p in samplers:
            # Not the replaced emitter's scoped state.
            self.assertNotEqual(p['inputs']['xyzTex'], 'global_xyz_node_1')
            self.assertTrue(p['inputs']['xyzTex'].startswith('global_xyz'), p['inputs']['xyzTex'])
            self.assertTrue(p['inputs']['rgbaTex'].startswith('global_rgba'), p['inputs']['rgbaTex'])
        # The emitter's own passes still precede the draw.
        funcs = [p.get('func') for p in graph['passes']]
        self.assertIn('pointsEmit', funcs)

    def test_inline_starter_specs_are_sized_from_the_draw(self):
        graph = _graph('noise().pointsEmit(stateSize: x64).solid()'
                       '.pointsRender().write(o0)', self.registry)
        sampler = [p for p in _deposits(graph) if 'xyzTex' in p.get('inputs', {})][0]
        # The draw's state scope is its own, not derived from the replaced emitter's
        # stateSize_node_1 allocation.
        suffix = sampler['inputs']['xyzTex'].split('global_xyz', 1)[1]
        self.assertEqual(sampler['inputs']['rgbaTex'], 'global_rgba' + suffix)
        spec = graph['textures'].get(sampler['inputs']['xyzTex'])
        self.assertNotEqual(spec and spec['width'], {'param': 'stateSize_node_1', 'default': 256})

    def test_repeated_inline_reset_lands_on_one_own_scope(self):
        # A second non-forwarding inline starter must not re-derive a scope from the
        # emitter it already discarded: every deposit still shares one own scope.
        graph = _graph('noise().pointsEmit(stateSize: x64).solid().solid()'
                       '.pointsRender().write(o0)', self.registry)
        samplers = [p for p in _deposits(graph) if 'xyzTex' in p.get('inputs', {})]
        self.assertTrue(samplers)
        scopes = {p['inputs']['xyzTex'].split('global_xyz', 1)[1] for p in samplers}
        self.assertEqual(len(scopes), 1, scopes)
        # The suffix carries no per-node id: it is the chain scope, not the emitter's
        # `_node_1` lane that the first starter already superseded.
        for scope in scopes:
            self.assertNotIn('node_1', scope)
        # One starter and two starters must land on the same scope: the second reset
        # does not shift the draw onto a fresh allocation.
        single = _graph('noise().pointsEmit(stateSize: x64).solid()'
                        '.pointsRender().write(o0)', self.registry)
        single_scope = {p['inputs']['xyzTex'].split('global_xyz', 1)[1]
                        for p in _deposits(single) if 'xyzTex' in p.get('inputs', {})}
        self.assertEqual(scopes, single_scope)
        for p in samplers:
            self.assertEqual(p['uniforms'].get('stateSize'), 256, p.get('progName'))

    def test_deposit_lanes_share_one_scope_suffix(self):
        # xyz and rgba must come from the same particle scope, else a draw mixes two
        # unrelated allocations. velTex is not part of the particle reader contract.
        graph = _graph('noise().pointsEmit(stateSize: x64).solid()'
                       '.pointsRender().write(o0)', self.registry)
        for p in _deposits(graph):
            inputs = p.get('inputs', {})
            if 'xyzTex' not in inputs:
                continue
            self.assertIn('rgbaTex', inputs, p.get('progName'))
            self.assertEqual(inputs['rgbaTex'].split('global_rgba', 1)[1],
                             inputs['xyzTex'].split('global_xyz', 1)[1], p.get('progName'))
            self.assertNotIn('velTex', inputs, p.get('progName'))
        # The emitter still initializes exactly once, before the first deposit.
        init = [i for i, p in enumerate(graph['passes'])
                if p.get('func') == 'pointsEmit' and p.get('progName') == 'init']
        self.assertEqual(len(init), 1)
        first_deposit = next(i for i, p in enumerate(graph['passes'])
                             if p.get('func') == 'pointsRender')
        self.assertLess(init[0], first_deposit)

    def test_direct_emitter_keeps_x64(self):
        graph = _graph('noise().pointsEmit(stateSize: x64).life()'
                       '.pointsRender().write(o0)', self.registry)
        init = [p for p in graph['passes']
                if p.get('func') == 'pointsEmit' and p.get('progName') == 'init']
        self.assertEqual(len(init), 1)
        self.assertEqual(init[0]['uniforms'].get('stateSize'), 64)
        self.assertEqual(init[0]['inputs']['xyzTex'], 'global_xyz_node_1')
        for p in _deposits(graph):
            self.assertEqual(p['uniforms'].get('stateSize'), 64, p.get('progName'))
        sampler = [p for p in _deposits(graph) if 'xyzTex' in p.get('inputs', {})][0]
        self.assertEqual(sampler['inputs']['xyzTex'], 'global_xyz_node_1')


if __name__ == '__main__':
    unittest.main()
