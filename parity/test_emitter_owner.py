"""Emitter ownership: particle position and velocity stay connected through a named emitter.

Compiles a real graph (search synth, points, render; seed 7; noise().pointsEmit(...)
.life().pointsRender().write(o0); render(o0)) and asserts that the resources the
emitter writes are exactly the ones the particle modifier reads/writes and the
downstream draw samples. Values come from compile_graph output, never from
definition text.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

PARTICLE = ('global_xyz', 'global_vel', 'global_rgba')


def _graph(emit, registry):
    src = ('search synth, points, render\nseed 7\nnoise().' + emit +
           '.life().pointsRender().write(o0)\nrender(o0)')
    return compile_graph(src, registry)


def _passes(graph, func):
    return [p for p in graph['passes'] if p.get('func') == func]


def _emitter_writes(graph):
    return [p for p in _passes(graph, 'pointsEmit') if 'outXYZ' in p.get('outputs', {})]


def _life_writes(graph):
    return [p for p in _passes(graph, 'life') if 'outVel' in p.get('outputs', {})]


def _deposits(graph):
    return [p for p in _passes(graph, 'pointsRender') if 'xyzTex' in p.get('inputs', {})]


class EmitterOwnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def _assert_wired(self, graph, xyz, vel, rgba):
        # The emitter writes position and velocity into the same resource
        # names that it reads back, and both are allocated by the graph.
        emitters = _emitter_writes(graph)
        self.assertEqual(len(emitters), 1)
        emit = emitters[0]
        self.assertEqual(emit['inputs']['xyzTex'], xyz)
        self.assertEqual(emit['inputs']['velTex'], vel)
        self.assertEqual(emit['inputs']['rgbaTex'], rgba)
        self.assertEqual(emit['outputs']['outXYZ'], xyz)
        self.assertEqual(emit['outputs']['outVel'], vel)
        self.assertEqual(emit['outputs']['outRGBA'], rgba)

        # Position and velocity are float particle state, sized by the emitter's
        # own scoped stateSize param (colour state is rgba8 by design).
        for name in (xyz, vel):
            self.assertIn(name, graph['textures'])
            self.assertEqual(graph['textures'][name]['format'], 'rgba32f')
            self.assertEqual(graph['textures'][name]['width']['param'],
                             emit['scopedParams']['stateSize'])
        self.assertIn(rgba, graph['textures'])

        # The modifier keeps reading the very same pair and writes them back.
        mods = _life_writes(graph)
        self.assertEqual(len(mods), 1)
        mod = mods[0]
        self.assertEqual(mod['inputs']['xyzTex'], xyz)
        self.assertEqual(mod['inputs']['velTex'], vel)
        self.assertEqual(mod['outputs']['outXYZ'], xyz)
        self.assertEqual(mod['outputs']['outVel'], vel)

        # Downstream draws sample the emitter's position and colour.
        deposits = _deposits(graph)
        self.assertTrue(deposits)
        for deposit in deposits:
            self.assertEqual(deposit['inputs']['xyzTex'], xyz)
            self.assertEqual(deposit['inputs']['rgbaTex'], rgba)

        # No raw stale key: every particle io name in the graph is allocated.
        for step in graph['passes']:
            for value in list(step.get('inputs', {}).values()) + list(step.get('outputs', {}).values()):
                if isinstance(value, str) and value.startswith(PARTICLE):
                    self.assertIn(value, graph['textures'])
        return emit

    def test_unlabelled_emitter_binds_by_node(self):
        graph = _graph('pointsEmit()', self.registry)
        self.assertIsNone(graph.get('elementKeys'))
        emit = self._assert_wired(graph, 'global_xyz_node_1', 'global_vel_node_1',
                                  'global_rgba_node_1')
        self.assertEqual(graph['stepStateKeys'][str(emit['stepIndex'])]['state']['global_xyz'],
                         'global_xyz_node_1')
        # The modifier's record points back at the emitter, which has no identity.
        step = str(_life_writes(graph)[0]['stepIndex'])
        for resource in PARTICLE:
            record = graph['stepStateKeys'][step]['shared'][resource]
            self.assertEqual(record['key'], resource + '_node_1')
            self.assertEqual(record['ownerStep'], emit['stepIndex'])
            self.assertEqual(record['ownerOp'], 'render.pointsEmit')
            self.assertIsNone(record['ownerIdentity'])
            self.assertIsNone(record['ownerKey'])

    def test_named_emitter_binds_by_identity(self):
        graph = _graph('pointsEmit(_id: "emit")', self.registry)
        self.assertEqual(graph['elementKeys']['emit'],
                         {'op': 'render.pointsEmit', 'key': 'id_emit@render.pointsEmit',
                          'state': {'global_xyz': 'global_xyz_id_emit@render.pointsEmit',
                                    'stateSize': 'stateSize_id_emit@render.pointsEmit',
                                    'global_vel': 'global_vel_id_emit@render.pointsEmit',
                                    'global_rgba': 'global_rgba_id_emit@render.pointsEmit'}})
        emit = self._assert_wired(graph, 'global_xyz_id_emit@render.pointsEmit',
                                  'global_vel_id_emit@render.pointsEmit',
                                  'global_rgba_id_emit@render.pointsEmit')
        step = str(_life_writes(graph)[0]['stepIndex'])
        for resource in PARTICLE:
            record = graph['stepStateKeys'][step]['shared'][resource]
            self.assertEqual(record['key'], resource + '_id_emit@render.pointsEmit')
            self.assertEqual(record['ownerIdentity'], 'emit')
            self.assertEqual(record['ownerKey'], 'id_emit@render.pointsEmit')
            self.assertEqual(record['ownerStep'], emit['stepIndex'])
            self.assertEqual(record['ownerOp'], 'render.pointsEmit')
        for name in PARTICLE:
            self.assertNotIn(name, graph['textures'])

    def test_different_explicit_id_is_a_separate_owner(self):
        named = _graph('pointsEmit(_id: "emit")', self.registry)
        other = _graph('pointsEmit(_id: "other")', self.registry)
        self._assert_wired(other, 'global_xyz_id_other@render.pointsEmit',
                                  'global_vel_id_other@render.pointsEmit',
                                  'global_rgba_id_other@render.pointsEmit')
        self.assertEqual(other['elementKeys']['other']['key'], 'id_other@render.pointsEmit')
        record = other['stepStateKeys'][str(_life_writes(other)[0]['stepIndex'])]['shared']['global_vel']
        self.assertEqual((record['ownerIdentity'], record['ownerKey']),
                         ('other', 'id_other@render.pointsEmit'))
        # The two named owners allocate disjoint particle state.
        named_particle = {k for k in named['textures'] if k.startswith(PARTICLE)}
        other_particle = {k for k in other['textures'] if k.startswith(PARTICLE)}
        self.assertEqual(named_particle, {'global_xyz_id_emit@render.pointsEmit',
                                          'global_vel_id_emit@render.pointsEmit',
                                          'global_rgba_id_emit@render.pointsEmit'})
        self.assertEqual(other_particle, {'global_xyz_id_other@render.pointsEmit',
                                          'global_vel_id_other@render.pointsEmit',
                                          'global_rgba_id_other@render.pointsEmit'})
        self.assertFalse(named_particle & other_particle)

    def test_unlabelled_and_named_emitters_do_not_share_state(self):
        src = ('search synth, points, render\nseed 7\n'
               'noise().pointsEmit().life().pointsEmit(_id: "emit").life()'
               '.pointsRender().write(o0)\nrender(o0)')
        graph = compile_graph(src, self.registry)
        emitters = _emitter_writes(graph)
        self.assertEqual(len(emitters), 2)
        first, second = emitters
        self.assertEqual(first['outputs']['outXYZ'], 'global_xyz_node_1')
        self.assertEqual(first['outputs']['outVel'], 'global_vel_node_1')
        self.assertEqual(second['outputs']['outXYZ'], 'global_xyz_id_emit@render.pointsEmit')
        self.assertEqual(second['outputs']['outVel'], 'global_vel_id_emit@render.pointsEmit')
        # Each modifier reads the pair its own emitter wrote, in chain order.
        self.assertEqual([p['inputs']['velTex'] for p in _life_writes(graph)],
                         ['global_vel_node_1', 'global_vel_id_emit@render.pointsEmit'])
        shared = graph['stepStateKeys'][str(_life_writes(graph)[1]['stepIndex'])]['shared']
        for resource in PARTICLE:
            self.assertEqual(shared[resource]['key'],
                             resource + '_id_emit@render.pointsEmit')
        for step in graph['passes']:
            for value in list(step.get('inputs', {}).values()) + list(step.get('outputs', {}).values()):
                if isinstance(value, str) and value.startswith(PARTICLE):
                    self.assertIn(value, graph['textures'])


if __name__ == '__main__':
    unittest.main()
