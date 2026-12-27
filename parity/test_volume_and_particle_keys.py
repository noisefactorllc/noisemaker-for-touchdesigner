"""2.x: volume buffers and labelled particle emitters keep disjoint state keys.

Two independent isolation guarantees, both asserted against real
`compile_graph` output rather than definition text:

1. Volume buffers. `write3d(vol0, geo0)` and `write3d(vol1, geo1)` from
   separate `heightmap3d` passes must export two surfaces that never alias:
   each producer's `volumeCache` blits into its own `global_volN`, each
   `read3d` picks up the exported surface of the volume it names, and the
   volume size carried by each branch stays that of its own producer
   (x16 vs x32). An in-place rewrite of `vol0` is checked in the same graph
   so a filter cannot leak across to `vol1`.

2. Particle emitters. Two `pointsEmit` calls with distinct `_id` labels must
   allocate independent `global_xyz` / `global_vel` / `global_rgba` textures,
   each sized by its own `stateSize` param, and the `life` / `pointsRender`
   steps after each emitter must bind back to that emitter's keys with no
   collision between the two labels.

Expectations are the compiler's actual output at 2.x commit
9e97ff9f746f906bb3ee0fc5648083840ae16ded.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

# Two volumes with distinct sizes, each read back by its own branch.
VOLUMES = (
    'search synth3d, filter3d, render\n'
    'heightmap3d(volumeSize: x16).write3d(vol0, geo0)\n'
    'heightmap3d(volumeSize: x32).write3d(vol1, geo1)\n'
    'read3d(vol0, geo0).palette3d().renderLandscape3d().write(o0)\n'
    'read3d(vol1, geo1).palette3d().renderLandscape3d().write(o1)\n'
    'render(o0)\n'
)

# vol0 is rewritten in place before it is rendered; vol1 must be untouched.
VOLUME_REWRITE = (
    'search synth3d, filter3d, render\n'
    'heightmap3d(volumeSize: x16).write3d(vol0, geo0)\n'
    'heightmap3d(volumeSize: x32).write3d(vol1, geo1)\n'
    'read3d(vol0, geo0).palette3d().write3d(vol0, geo0)\n'
    'read3d(vol0, geo0).renderLandscape3d().write(o0)\n'
    'read3d(vol1, geo1).renderLandscape3d().write(o1)\n'
    'render(o0)\n'
)

# Two labelled emitters in one chain; each label owns its own particle state.
EMITTERS = (
    'search synth, points, render\n'
    'seed 7\n'
    'noise().pointsEmit(_id: "a").life()'
    '.pointsEmit(_id: "b").life()'
    '.pointsRender().write(o0)\n'
    'render(o0)\n'
)

XYZ_A = 'global_xyz_id_a@render.pointsEmit'
VEL_A = 'global_vel_id_a@render.pointsEmit'
RGBA_A = 'global_rgba_id_a@render.pointsEmit'
XYZ_B = 'global_xyz_id_b@render.pointsEmit'
VEL_B = 'global_vel_id_b@render.pointsEmit'
RGBA_B = 'global_rgba_id_b@render.pointsEmit'
PARTICLE_NAMES = ('global_xyz', 'global_vel', 'global_rgba')


def _passes(graph, func):
    return [p for p in graph['passes'] if p.get('func') == func]


def _one(graph, func):
    found = _passes(graph, func)
    if len(found) != 1:
        raise AssertionError('expected one %r pass, got %d' % (func, len(found)))
    return found[0]


def _state_emitters(graph):
    """The pointsEmit passes that own particle state, not the colour composite."""
    return [p for p in _passes(graph, 'pointsEmit') if 'outXYZ' in p.get('outputs', {})]


def _blit_edges(graph):
    return {(p['inputs'].get('src'), p['outputs'].get('color'))
            for p in _passes(graph, 'blit')}


class VolumeBufferIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        registry = EffectRegistry.load_from_directory()
        cls.graph = compile_graph(VOLUMES, registry)
        cls.rewrite = compile_graph(VOLUME_REWRITE, registry)

    def test_two_volumes_are_two_surfaces(self):
        producers = _passes(self.graph, 'heightmap3d')
        self.assertEqual(len(producers), 2)
        first, second = producers
        self.assertEqual(first['outputs'],
                         {'color': 'node_0_volumeCache', 'geoOut': 'node_0_geoBuffer'})
        self.assertEqual(second['outputs'],
                         {'color': 'node_2_volumeCache', 'geoOut': 'node_2_geoBuffer'})
        # Each producer exports into the volume it was told to write.
        self.assertEqual(first['uniforms']['volumeSize'], 16)
        self.assertEqual(second['uniforms']['volumeSize'], 32)
        edges = _blit_edges(self.graph)
        self.assertIn(('node_0_volumeCache', 'global_vol0'), edges)
        self.assertIn(('node_0_geoBuffer', 'global_geo0'), edges)
        self.assertIn(('node_2_volumeCache', 'global_vol1'), edges)
        self.assertIn(('node_2_geoBuffer', 'global_geo1'), edges)
        # No export crosses over to the sibling volume.
        self.assertNotIn(('node_0_volumeCache', 'global_vol1'), edges)
        self.assertNotIn(('node_2_volumeCache', 'global_vol0'), edges)
        self.assertNotIn(('node_0_geoBuffer', 'global_geo1'), edges)
        self.assertNotIn(('node_2_geoBuffer', 'global_geo0'), edges)

    def test_exported_volume_specs_keep_their_own_size_param(self):
        textures = self.graph['textures']
        for name, param in (('global_vol0', 'volumeSize_chain_0'),
                            ('global_vol1', 'volumeSize_chain_1')):
            self.assertIn(name, textures)
            self.assertEqual(textures[name]['width']['param'], param, name)
            self.assertEqual(textures[name]['height']['param'], param, name)
        self.assertNotEqual(textures['global_vol0']['width']['param'],
                            textures['global_vol1']['width']['param'])

    def test_each_read3d_binds_the_volume_it_names(self):
        reads = {}
        for palette in _passes(self.graph, 'palette3d'):
            self.assertEqual(sorted(palette['inputs']), ['inputTex3d'])
            reads[palette['inputs']['inputTex3d']] = palette['uniforms']['volumeSize']
        # Both exported volumes are read, at their producer's size.
        self.assertEqual(reads, {'global_vol0': 16, 'global_vol1': 32})

        renderers = _passes(self.graph, 'renderLandscape3d')
        self.assertEqual(len(renderers), 2)
        pairs = [(r['inputs']['volumeCache'], r['uniforms']['volumeSize'])
                 for r in renderers]
        # The two branches never share a volume cache or a volume size.
        self.assertEqual(pairs, [('node_5_volumeCache', 16), ('node_9_volumeCache', 32)])
        self.assertNotEqual(pairs[0][0], pairs[1][0])
        self.assertEqual([r['inputs']['analyticalGeo'] for r in renderers],
                         ['global_geo0', 'global_geo1'])

    def test_in_place_volume_rewrite_does_not_alias_sibling(self):
        palette = _one(self.rewrite, 'palette3d')
        self.assertEqual(palette['inputs'], {'inputTex3d': 'global_vol0'})
        self.assertEqual(palette['outputs'], {'fragColor': 'node_5_volumeCache'})
        self.assertEqual(palette['uniforms']['volumeSize'], 16)
        edges = _blit_edges(self.rewrite)
        # The rewrite lands back on vol0 only.
        self.assertIn(('node_5_volumeCache', 'global_vol0'), edges)
        self.assertNotIn(('node_5_volumeCache', 'global_vol1'), edges)
        self.assertEqual([dst for src, dst in edges if src == 'node_5_volumeCache'],
                         ['global_vol0'])
        # vol1 is still produced once, from its own heightmap, at x32.
        self.assertEqual([dst for src, dst in edges if src == 'node_2_volumeCache'],
                         ['global_vol1'])
        renderers = _passes(self.rewrite, 'renderLandscape3d')
        self.assertEqual([(r['inputs']['volumeCache'], r['uniforms']['volumeSize'])
                          for r in renderers],
                         [('global_vol0', 16), ('global_vol1', 32)])


class LabelledEmitterIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = compile_graph(EMITTERS, EffectRegistry.load_from_directory())

    def test_labels_allocate_distinct_element_keys(self):
        keys = self.graph['elementKeys']
        self.assertEqual(sorted(keys), ['a', 'b'])
        self.assertEqual(keys['a']['key'], 'id_a@render.pointsEmit')
        self.assertEqual(keys['b']['key'], 'id_b@render.pointsEmit')
        self.assertEqual(keys['a']['state'],
                         {'global_xyz': XYZ_A,
                          'stateSize': 'stateSize_id_a@render.pointsEmit',
                          'global_vel': VEL_A,
                          'global_rgba': RGBA_A})
        self.assertEqual(keys['b']['state'],
                         {'global_xyz': XYZ_B,
                          'stateSize': 'stateSize_id_b@render.pointsEmit',
                          'global_vel': VEL_B,
                          'global_rgba': RGBA_B})
        # The two labels share no state resource at all.
        self.assertFalse(set(keys['a']['state'].values())
                         & set(keys['b']['state'].values()))

    def test_each_label_allocates_its_own_particle_textures(self):
        textures = self.graph['textures']
        for label, prefix in (('a', 'id_a'), ('b', 'id_b')):
            size_param = 'stateSize_%s@render.pointsEmit' % prefix
            for resource, fmt in (('global_xyz', 'rgba32f'),
                                  ('global_vel', 'rgba32f'),
                                  ('global_rgba', 'rgba8')):
                name = '%s_%s@render.pointsEmit' % (resource, prefix)
                self.assertIn(name, textures, label)
                spec = textures[name]
                self.assertEqual(spec['format'], fmt, name)
                self.assertEqual(spec['width']['param'], size_param, name)
                self.assertEqual(spec['height']['param'], size_param, name)
        owned_a = {k for k in textures if k.startswith(PARTICLE_NAMES) and 'id_a' in k}
        owned_b = {k for k in textures if k.startswith(PARTICLE_NAMES) and 'id_b' in k}
        self.assertEqual(owned_a, {XYZ_A, VEL_A, RGBA_A})
        self.assertEqual(owned_b, {XYZ_B, VEL_B, RGBA_B})
        self.assertFalse(owned_a & owned_b)

    def test_emitter_and_modifier_agree_per_label(self):
        emitters = _state_emitters(self.graph)
        self.assertEqual(len(emitters), 2)
        emit_a, emit_b = emitters
        self.assertEqual(emit_a['inputs']['xyzTex'], XYZ_A)
        self.assertEqual(emit_a['outputs']['outXYZ'], XYZ_A)
        self.assertEqual(emit_a['inputs']['velTex'], VEL_A)
        self.assertEqual(emit_a['outputs']['outVel'], VEL_A)
        self.assertEqual(emit_a['inputs']['rgbaTex'], RGBA_A)
        marker = 'id_a@render.pointsEmit'
        self.assertEqual(emit_a['scopedParams']['stateSize'], 'stateSize_' + marker)
        self.assertEqual(emit_b['inputs']['xyzTex'], XYZ_B)
        self.assertEqual(emit_b['outputs']['outXYZ'], XYZ_B)
        self.assertEqual(emit_b['inputs']['velTex'], VEL_B)
        self.assertEqual(emit_b['outputs']['outVel'], VEL_B)
        self.assertEqual(emit_b['inputs']['rgbaTex'], RGBA_B)
        self.assertEqual(emit_b['scopedParams']['stateSize'],
                         'stateSize_id_b@render.pointsEmit')

        # Each life step reads and writes back its own emitter's pair.
        modifiers = [p for p in _passes(self.graph, 'life') if 'outVel' in p['outputs']]
        self.assertEqual(len(modifiers), 2)
        for modifier, label in zip(modifiers, ('a', 'b')):
            marker = 'id_%s@render.pointsEmit' % label
            self.assertEqual(modifier['inputs']['xyzTex'], 'global_xyz_' + marker)
            self.assertEqual(modifier['outputs']['outXYZ'], 'global_xyz_' + marker)
            self.assertEqual(modifier['inputs']['velTex'], 'global_vel_' + marker)
            self.assertEqual(modifier['outputs']['outVel'], 'global_vel_' + marker)
            self.assertEqual(modifier['inputs']['rgbaTex'], 'global_rgba_' + marker)
            self.assertEqual(modifier['outputs']['outRGBA'], 'global_rgba_' + marker)

    def test_shared_records_point_at_the_matching_owner(self):
        state = self.graph['stepStateKeys']
        emitters = _state_emitters(self.graph)
        modifiers = [p for p in _passes(self.graph, 'life') if 'outVel' in p['outputs']]
        for emitter, modifier, label in zip(emitters, modifiers, ('a', 'b')):
            record = state[str(modifier['stepIndex'])]['shared']
            self.assertEqual(sorted(record), sorted(PARTICLE_NAMES))
            for resource in PARTICLE_NAMES:
                entry = record[resource]
                marker = 'id_%s@render.pointsEmit' % label
                self.assertEqual(entry['key'], '%s_%s' % (resource, marker))
                self.assertEqual(entry['ownerKey'], marker)
                self.assertEqual(entry['ownerIdentity'], label)
                self.assertEqual(entry['ownerStep'], emitter['stepIndex'])
                self.assertEqual(entry['ownerOp'], 'render.pointsEmit')

    def test_draw_samples_the_last_label_without_collision(self):
        draws = [p for p in _passes(self.graph, 'pointsRender')
                 if 'xyzTex' in p.get('inputs', {})]
        self.assertTrue(draws)
        for draw in draws:
            self.assertEqual(draw['inputs']['xyzTex'], XYZ_B)
            self.assertEqual(draw['inputs']['rgbaTex'], RGBA_B)
            self.assertNotEqual(draw['inputs']['xyzTex'], XYZ_A)
        # Every particle resource referenced by any pass is allocated, and each
        # belongs to exactly one label.
        textures = self.graph['textures']
        seen = set()
        for step in self.graph['passes']:
            for value in (list(step.get('inputs', {}).values())
                          + list(step.get('outputs', {}).values())):
                if isinstance(value, str) and value.startswith(PARTICLE_NAMES):
                    self.assertIn(value, textures, value)
                    seen.add(value)
        self.assertEqual(seen, {XYZ_A, VEL_A, RGBA_A, XYZ_B, VEL_B, RGBA_B})


if __name__ == '__main__':
    unittest.main()
