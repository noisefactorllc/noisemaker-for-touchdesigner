"""Labelled pointsEmit: the emitter _id names its particle state all the way through life().

Compiles the reference program twice (search synth, points, render; seed 7;
noise().pointsEmit(...).life().pointsRender().write(o0); render(o0)) with an
unlabelled emitter and with pointsEmit(_id: "emit"), and pins the naming
contract of the ports the emitter establishes:

  * emitter xyz/vel/rgba bind under the element key `id_emit@render.pointsEmit`
    (vs `node_N` for the anonymous emitter) and life() reads and rewrites the
    same three, velocity included;
  * pointsRender deposits sample xyz and rgba only, never velocity;
  * trail, life data and base colour stay chain-scoped (`chain_0`) in both
    graphs, so the label never leaks into per-chain state.

Everything is read from compile_graph output; no definition text is inspected.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

PARTICLE = ('global_xyz', 'global_vel', 'global_rgba')
CHAIN_SCOPED = ('global_life_data_chain_0', 'global_life_base_color_chain_0',
                'global_points_trail_chain_0')


def _graph(emit, registry):
    src = ('search synth, points, render\nseed 7\nnoise().' + emit +
           '.life().pointsRender().write(o0)\nrender(o0)')
    return compile_graph(src, registry)


def _passes(graph, func, prog=None):
    return [p for p in graph['passes']
            if p.get('func') == func and (prog is None or p.get('progName') == prog)]


class LabelledEmitterSuffixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()
        cls.plain = _graph('pointsEmit()', cls.registry)
        cls.labelled = _graph('pointsEmit(_id: "emit")', cls.registry)
        cls.plain_emit = _passes(cls.plain, 'pointsEmit', 'init')[0]
        cls.labelled_emit = _passes(cls.labelled, 'pointsEmit', 'init')[0]

    def _suffix(self, graph, emit):
        """Port suffix the emitter binds: its node id, or its element key."""
        element_keys = graph.get('elementKeys')
        if not element_keys:
            return emit['nodeId']
        self.assertEqual(len(element_keys), 1)
        (decl,) = element_keys.values()
        self.assertEqual(decl['op'], 'render.pointsEmit')
        self.assertEqual(emit['stepIndex'], 1)
        return decl['key']

    def test_unlabelled_suffix_is_the_node_id(self):
        self.assertIsNone(self.plain.get('elementKeys'))
        suffix = self._suffix(self.plain, self.plain_emit)
        self.assertEqual(suffix, 'node_1')
        self._assert_state_is_suffixed(self.plain, self.plain_emit, suffix)

    def test_labelled_suffix_is_the_element_key(self):
        suffix = self._suffix(self.labelled, self.labelled_emit)
        self.assertEqual(suffix, 'id_emit@render.pointsEmit')
        self._assert_state_is_suffixed(self.labelled, self.labelled_emit, suffix)

    def _assert_state_is_suffixed(self, graph, emit, suffix):
        state = graph['stepStateKeys'][str(emit['stepIndex'])]['state']
        self.assertEqual(state['stateSize'], 'stateSize_' + suffix)
        for field in PARTICLE:
            self.assertEqual(state[field], field + '_' + suffix)
            self.assertEqual(graph['textures'][field + '_' + suffix]['width']['param'],
                             'stateSize_' + suffix)

    def _assert_emit_binds(self, graph, emit, suffix):
        for field in PARTICLE:
            name = field + '_' + suffix
            self.assertEqual(emit['inputs'][{'global_xyz': 'xyzTex', 'global_vel': 'velTex',
                                             'global_rgba': 'rgbaTex'}[field]], name)
        self.assertEqual((emit['outputs']['outXYZ'], emit['outputs']['outVel'],
                          emit['outputs']['outRGBA']),
                         tuple(field + '_' + suffix for field in PARTICLE))
        for field in PARTICLE:
            self.assertIn(field + '_' + suffix, graph['textures'])

    def test_life_reads_and_rewrites_the_emitter_state(self):
        for graph, emit in ((self.plain, self.plain_emit), (self.labelled, self.labelled_emit)):
            suffix = self._suffix(graph, emit)
            self._assert_emit_binds(graph, emit, suffix)
            life = _passes(graph, 'life', 'agent')
            self.assertEqual(len(life), 1)
            agent = life[0]
            for field, uniform in (('global_xyz', 'xyzTex'), ('global_vel', 'velTex'),
                                   ('global_rgba', 'rgbaTex')):
                self.assertEqual(agent['inputs'][uniform], field + '_' + suffix)
            # life forces on velocity too: it rewrites all three, not just what is drawn.
            for field, uniform in (('global_xyz', 'outXYZ'), ('global_vel', 'outVel'),
                                   ('global_rgba', 'outRGBA')):
                self.assertEqual(agent['outputs'][uniform], field + '_' + suffix)
            self.assertEqual(agent['outputs']['outData'], 'global_life_data_chain_0')
            # The base-colour pass reads the same emitter xyz/rgba under its key.
            base = _passes(graph, 'life', 'baseColor')[0]
            self.assertEqual(base['inputs']['xyzTex'], 'global_xyz_' + suffix)
            self.assertEqual(base['inputs']['rgbaTex'], 'global_rgba_' + suffix)
            self.assertEqual(base['outputs']['fragColor'], 'global_life_base_color_chain_0')

    def test_deposits_take_position_and_colour_never_velocity(self):
        for graph, emit in ((self.plain, self.plain_emit), (self.labelled, self.labelled_emit)):
            suffix = self._suffix(graph, emit)
            deposits = [p for p in _passes(graph, 'pointsRender', 'deposit')]
            self.assertTrue(deposits)
            for deposit in deposits:
                self.assertEqual(deposit['inputs']['xyzTex'], 'global_xyz_' + suffix)
                self.assertEqual(deposit['inputs']['rgbaTex'], 'global_rgba_' + suffix)
                self.assertNotIn('velTex', deposit['inputs'])
            self.assertFalse(_passes(graph, 'pointsRender', 'agent'))

    def test_trail_life_and_base_color_stay_chain_scoped(self):
        for graph, emit in ((self.plain, self.plain_emit), (self.labelled, self.labelled_emit)):
            for name in CHAIN_SCOPED:
                self.assertIn(name, graph['textures'])
            for name in graph['textures']:
                if name.startswith(('global_life_data', 'global_life_base_color',
                                    'global_points_trail')):
                    self.assertTrue(name.endswith('_chain_0'), name)
                    self.assertNotIn('id_', name)
            # life state, not the emitter label, keys the trail passes.
            for passed in _passes(graph, 'pointsRender'):
                for value in list(passed['inputs'].values()) + list(passed['outputs'].values()):
                    if isinstance(value, str) and 'points_trail' in value:
                        self.assertEqual(value, 'global_points_trail_chain_0')

    def test_ownership_records_follow_the_suffix(self):
        for graph, emit, suffix, identity in (
                (self.plain, self.plain_emit, 'node_1', None),
                (self.labelled, self.labelled_emit, 'id_emit@render.pointsEmit', 'emit')):
            agent = _passes(graph, 'life', 'agent')[0]
            shared = graph['stepStateKeys'][str(agent['stepIndex'])]['shared']
            self.assertEqual(sorted(shared), sorted(PARTICLE))
            for field in PARTICLE:
                record = shared[field]
                self.assertEqual(record['key'], field + '_' + suffix)
                self.assertEqual(record['ownerStep'], emit['stepIndex'])
                self.assertEqual(record['ownerOp'], 'render.pointsEmit')
                self.assertEqual(record['ownerIdentity'], identity)
                self.assertEqual(record['ownerKey'], None if identity is None else suffix)
            # The life step declares no particle state of its own.
            self.assertNotIn('global_xyz', graph['stepStateKeys'][str(agent['stepIndex'])]['state'])

    def test_only_the_emitter_state_carries_the_label(self):
        plain = {name for name in self.plain['textures']
                 if name.startswith(PARTICLE) and '_node_' in name}
        labelled = {name for name in self.labelled['textures']
                    if name.startswith(PARTICLE) and '@' in name}
        self.assertEqual(plain, {field + '_node_1' for field in PARTICLE})
        self.assertEqual(labelled, {field + '_id_emit@render.pointsEmit' for field in PARTICLE})
        self.assertEqual(len(self.plain['passes']), len(self.labelled['passes']))
        self.assertEqual(len(self.plain['textures']), len(self.labelled['textures']))
        self.assertEqual(self.plain['renderSurface'], self.labelled['renderSurface'])

    def test_no_unsuffixed_particle_state_survives_the_label(self):
        # A dropped label would leave the anonymous node_1 state behind next to the
        # labelled one, so no particle texture may exist without the emitter suffix.
        for graph, emit in ((self.plain, self.plain_emit), (self.labelled, self.labelled_emit)):
            suffix = self._suffix(graph, emit)
            stray = [name for name in graph['textures']
                     if name.startswith(PARTICLE) and not name.endswith('_' + suffix)]
            self.assertEqual(stray, [])
            self.assertNotIn('stateSize', graph['textures'])
            for name, texture in graph['textures'].items():
                if isinstance(texture.get('width'), dict):
                    self.assertEqual(texture['width']['param'], 'stateSize_' + suffix, name)

    def test_state_size_port_follows_the_suffix_through_every_pass(self):
        # The emitter's own pass declares the port binding; every later pass that
        # sizes particle state reads the same suffixed uniform, never a bare one.
        for graph, emit in ((self.plain, self.plain_emit), (self.labelled, self.labelled_emit)):
            suffix = self._suffix(graph, emit)
            port = 'stateSize_' + suffix
            for passed in _passes(graph, 'pointsEmit'):
                self.assertEqual(passed['scopedParams'], {'stateSize': port})
                self.assertEqual(passed['uniforms'][port], passed['uniforms']['stateSize'])
            consumers = [p for p in graph['passes']
                         if p['func'] in ('pointsEmit', 'life', 'pointsRender')]
            self.assertTrue(consumers)
            for passed in consumers:
                self.assertEqual(passed['uniforms'][port], 256, passed['id'])

    def test_the_label_changes_no_wiring_and_no_parameter(self):
        # Renaming the suffix must not move a single edge or parameter value.
        plain = self._normalised(self.plain, 'node_1')
        labelled = self._normalised(self.labelled, 'id_emit@render.pointsEmit')
        self.assertEqual(sorted(plain), sorted(labelled))
        for section in plain:
            if section == 'seed':
                continue
            self.assertEqual(plain[section], labelled[section], section)
        # Only element-keyed draws diverge; an explicit _seed pins both graphs.
        self.assertNotEqual(plain['seed'], labelled['seed'])
        pinned = [_passes(_graph(call, self.registry), 'pointsEmit', 'init')[0]['uniforms']['seed']
                  for call in ('pointsEmit(_seed: 7)', 'pointsEmit(_id: "emit", _seed: 7)')]
        self.assertEqual(pinned[0], pinned[1])

    def _normalised(self, graph, suffix):
        def rename(value, key=None):
            if isinstance(value, str):
                return value.replace(suffix, 'node_1')
            if isinstance(value, list):
                return [rename(item) for item in value]
            if isinstance(value, dict):
                return {(rename(k) if k != 'seed' else k):
                        (None if k in ('ownerIdentity', 'ownerKey', 'seed') else rename(v))
                        for k, v in value.items()}
            return value
        sections = {name: rename(graph[name]) for name in
                    ('passes', 'textures', 'stepStateKeys', 'allocations', 'programs',
                     'renderSurface')}
        sections['seed'] = [p['uniforms']['seed'] for p in graph['passes']
                            if 'seed' in p['uniforms']]
        return sections

    def test_the_emitter_declares_exactly_the_particle_ports(self):
        # The label names the emitter's whole port set: position, velocity, colour
        # and the shared size uniform, all owned by render.pointsEmit.
        for graph, emit, identity in (
                (self.plain, self.plain_emit, None),
                (self.labelled, self.labelled_emit, 'emit')):
            state = graph['stepStateKeys'][str(emit['stepIndex'])]['state']
            self.assertEqual(sorted(state), ['global_rgba', 'global_vel', 'global_xyz', 'stateSize'])
            keys = {state[field] for field in PARTICLE + ('stateSize',)}
            self.assertEqual(len(keys), 4, keys)
            if identity is None:
                self.assertEqual(keys, {'global_xyz_node_1', 'global_vel_node_1',
                                        'global_rgba_node_1', 'stateSize_node_1'})
            else:
                suffix = 'id_emit@render.pointsEmit'
                self.assertEqual(keys, {field + '_' + suffix for field in PARTICLE} |
                                 {'stateSize_' + suffix})

    def test_only_the_emitter_step_declares_particle_state(self):
        # life() reads and rewrites the emitter's textures but must not redeclare
        # them; every other step's state is chain-scoped or node-scoped.
        for graph, emit in ((self.plain, self.plain_emit), (self.labelled, self.labelled_emit)):
            for step, entry in graph['stepStateKeys'].items():
                if int(step) == emit['stepIndex']:
                    continue
                declared = entry['state']
                self.assertEqual(declared.get('global_xyz'), None, step)
                self.assertEqual(declared.get('global_vel'), None, step)
                self.assertEqual(declared.get('global_rgba'), None, step)
                self.assertEqual(declared.get('stateSize'), None, step)
                for key in declared:
                    if key.startswith('global_life') or 'points_trail' in key:
                        self.assertTrue(entry['state'][key].endswith('_chain_0'), step)

    def test_a_second_label_renames_the_same_ports(self):
        # The suffix is the authored element key, not a hardcoded "emit".
        graph = _graph('pointsEmit(_id: "spark")', self.registry)
        emit = _passes(graph, 'pointsEmit', 'init')[0]
        suffix = self._suffix(graph, emit)
        self.assertEqual(suffix, 'id_spark@render.pointsEmit')
        self._assert_state_is_suffixed(graph, emit, suffix)
        self._assert_emit_binds(graph, emit, suffix)
        for passed in graph['passes']:
            for value in list(passed['inputs'].values()) + list(passed['outputs'].values()):
                if isinstance(value, str):
                    self.assertNotIn('emit', value)


if __name__ == '__main__':
    unittest.main()
