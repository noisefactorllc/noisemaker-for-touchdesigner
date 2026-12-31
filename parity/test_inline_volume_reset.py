#!/usr/bin/env python3
"""2.x: an inline 2D starter clears the 3D input so a later render3d reads its own volume.

`solid()` has no volume input lane, so `.solid().render3d()` must raymarch an
unbound volume at render3d's default size, exactly like `solid().render3d()`.
Regression for the expander leaving the upstream volume cursor (and the
inherited `volumeSize`) pointing at the pre-solid `noise3d` cache.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

HEADER = 'search synth, synth3d, render\n'
TAIL = 'write(o0)\nrender(o0)\n'
INLINE = HEADER + 'noise3d(volumeSize: x16).solid(color: #00ff00).render3d().' + TAIL
SOLID_ONLY = HEADER + 'solid(color: #00ff00).render3d().' + TAIL
DIRECT = HEADER + 'noise3d(volumeSize: x16).render3d().' + TAIL
AFTER_INLINE = HEADER + 'noise3d(volumeSize: x16).solid(color: #00ff00).noise3d().' + TAIL

NOISE_CACHE = 'node_0_volumeCache'
NOISE_GEO = 'node_0_geoBuffer'


class TestInlineVolumeReset(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()
        cls.inline = compile_graph(INLINE, cls.registry)
        cls.solid_only = compile_graph(SOLID_ONLY, cls.registry)
        cls.direct = compile_graph(DIRECT, cls.registry)

    @staticmethod
    def _only(graph, func):
        found = [p for p in graph['passes'] if p.get('func') == func]
        if len(found) != 1:
            raise AssertionError('expected one %r pass, got %d' % (func, len(found)))
        return found[0]

    def test_noise3d_still_produces_the_volume(self):
        noise = self._only(self.inline, 'noise3d')
        self.assertEqual(noise['namespace'], 'synth3d')
        self.assertEqual(noise['outputs'], {'color': NOISE_CACHE, 'geoOut': NOISE_GEO})
        self.assertEqual(noise['uniforms']['volumeSize'], 16)

    def test_inline_solid_clears_the_3d_input(self):
        render = self._only(self.inline, 'render3d')
        self.assertEqual(render['inputs'], {'volumeCache': 'inputTex3d'})
        self.assertNotIn(NOISE_CACHE, render['inputs'].values())
        self.assertNotIn(NOISE_GEO, render['inputs'].values())

    def test_inline_solid_matches_solid_only_render_size(self):
        render = self._only(self.inline, 'render3d')
        plain = self._only(self.solid_only, 'render3d')
        self.assertEqual(render['uniforms']['volumeSize'], 64)
        self.assertEqual(render['uniforms']['volumeSize'], plain['uniforms']['volumeSize'])
        self.assertEqual(render['inputs'], plain['inputs'])
        self.assertFalse(render.get('inheritsVolumeSize', False))

    def test_render3d_allocates_no_stale_volume_cache(self):
        self.assertIn(NOISE_CACHE, self.inline['textures'])
        for pass_def in self.inline['passes']:
            if pass_def.get('func') == 'render3d':
                for ref in pass_def['inputs'].values():
                    self.assertFalse(ref.endswith('volumeCache'), ref)

    def test_starter_after_inline_resets_the_volume_cursor(self):
        # A 2D starter clears the 3D cursor, so the noise3d after it must own a
        # fresh volume: its own cache and its own volumeSize default, not the
        # pre-starter x16 cache or the x16 size.
        graph = compile_graph(AFTER_INLINE, self.registry)
        noises = [p for p in graph['passes'] if p.get('func') == 'noise3d']
        self.assertEqual(len(noises), 2)
        first, second = noises
        self.assertEqual(first['uniforms']['volumeSize'], 16)
        self.assertEqual(second['outputs'], {'color': 'node_2_volumeCache',
                                             'geoOut': 'node_2_geoBuffer'})
        self.assertEqual(second['uniforms']['volumeSize'], 64)
        self.assertNotEqual(first['scopedParams']['volumeSize'],
                            second['scopedParams']['volumeSize'])
        for tex_id in ('node_2_volumeCache', 'node_2_geoBuffer'):
            self.assertIn(tex_id, graph['textures'])

    def test_direct_noise3d_to_render3d_still_binds_the_cache(self):
        noise = self._only(self.direct, 'noise3d')
        render = self._only(self.direct, 'render3d')
        self.assertEqual(noise['outputs']['color'], NOISE_CACHE)
        self.assertEqual(render['inputs'], {'volumeCache': NOISE_CACHE})
        self.assertEqual(render['uniforms']['volumeSize'], 16)
        self.assertTrue(render.get('inheritsVolumeSize', False))


if __name__ == '__main__':
    unittest.main()
