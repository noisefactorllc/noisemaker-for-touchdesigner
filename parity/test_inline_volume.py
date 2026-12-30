"""2.x: a chained surface op replaces the volume producer without inheriting resources."""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

SOURCE = (
    'search synth, synth3d\n'
    'noise3d(volumeSize: x16).solid(color: #00ff00).write(o0)\n'
    'render(o0)\n'
)

VOLUME_CACHE = 'node_0_volumeCache'
VOLUME_GEO = 'node_0_geoBuffer'
SOLID_OUT = 'node_1_out'


class InlineVolumeReplacementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = compile_graph(SOURCE, EffectRegistry.load_from_directory())
        cls.noise3d = cls._only('noise3d')
        cls.solid = cls._only('solid')
        cls.blit = cls._only('blit')

    @classmethod
    def _only(cls, func):
        found = [p for p in cls.graph['passes'] if p.get('func') == func]
        if len(found) != 1:
            raise AssertionError('expected one %r pass, got %d' % (func, len(found)))
        return found[0]

    def test_volume_producer_allocates_its_own_textures(self):
        self.assertEqual(self.noise3d['namespace'], 'synth3d')
        self.assertEqual(self.noise3d['outputs'],
                         {'color': VOLUME_CACHE, 'geoOut': VOLUME_GEO})
        for name in (VOLUME_CACHE, VOLUME_GEO):
            self.assertIn(name, self.graph['textures'])

    def test_solid_has_no_inputs(self):
        self.assertEqual(self.solid['namespace'], 'synth')
        self.assertEqual(self.solid['inputs'], {})
        volume = {self.noise3d['outputs']['color'], self.noise3d['outputs']['geoOut']}
        self.assertEqual(volume & set(self.solid['inputs'].values()), set())
        self.assertEqual(volume & set(self.solid['outputs'].values()), set())

    def test_solid_is_opaque_green(self):
        color = self.solid['uniforms']['color']
        self.assertEqual(color[:3], [0.0, 1.0, 0.0])
        self.assertEqual(color[3], 1.0)

    def test_solid_output_drives_blit_to_global_o0(self):
        self.assertLess(self.noise3d['stepIndex'], self.solid['stepIndex'])
        self.assertLess(self.solid['stepIndex'], self.blit['stepIndex'])
        self.assertEqual(self.solid['outputs']['color'], SOLID_OUT)
        self.assertEqual(self.blit['inputs'], {'src': SOLID_OUT})
        self.assertEqual(self.blit['outputs']['color'], 'global_o0')
        self.assertEqual(self.graph['renderSurface'], 'o0')
        self.assertNotIn(VOLUME_CACHE, self.blit['inputs'].values())

    def test_starter_allocates_no_volume_of_its_own(self):
        """The replacing op emits no 3D lane of its own.

        Only the upstream noise3d may own volumeCache/geoBuffer; the starter's outputs are
        2D only, so "replaces the producer" is not silently re-created downstream.
        """
        self.assertEqual(list(self.solid['outputs']), ['color'])
        self.assertNotIn('geoOut', self.solid['outputs'])
        self.assertFalse([t for t in self.solid['outputs'].values()
                          if t.endswith('_volumeCache') or t.endswith('_geoBuffer')])
        for name in (VOLUME_CACHE, VOLUME_GEO):
            self.assertIn(name, self.graph['textures'])
        owned = {p['nodeId'] for p in self.graph['passes']
                 if VOLUME_CACHE in (p['outputs'] or {}).values()}
        self.assertEqual(owned, {'node_0'})

    def test_render3d_after_starter_does_not_reuse_the_stale_volume(self):
        """A later render3d falls back to `inputTex3d`, never the superseded volumeCache.

        The starter clears the 3D cursor, so the render samples the global lane instead of
        silently rendering the upstream noise3d volume; its own resolution is re-derived.
        """
        graph = compile_graph(
            'search synth, synth3d, render\n'
            'noise3d(volumeSize: x16).solid(color: #00ff00).render3d().write(o0)\n'
            'render(o0)\n', EffectRegistry.load_from_directory())
        render3d = [p for p in graph['passes'] if p.get('func') == 'render3d']
        self.assertEqual(len(render3d), 1)
        self.assertEqual(render3d[0]['inputs'], {'volumeCache': 'inputTex3d'})
        self.assertIsNot(render3d[0].get('inheritsVolumeSize'), True)
        self.assertNotIn('node_0_volumeCache', render3d[0]['inputs'].values())

    def test_second_3d_producer_reclaims_the_cursor(self):
        """The cleared 3D cursor is not permanent: a new noise3d re-establishes its volume.

        render3d binds the second producer's cache and inherits its resolution, so the
        starter reset cannot leak past the next volume producer.
        """
        graph = compile_graph(
            'search synth, synth3d, render\n'
            'noise3d(volumeSize: x16).solid().noise3d(volumeSize: x32).render3d().write(o0)\n'
            'render(o0)\n', EffectRegistry.load_from_directory())
        render3d = [p for p in graph['passes'] if p.get('func') == 'render3d']
        self.assertEqual(len(render3d), 1)
        self.assertEqual(render3d[0]['inputs'], {'volumeCache': 'node_2_volumeCache'})
        self.assertEqual(render3d[0]['uniforms'].get('volumeSize'), 32)
        self.assertIs(render3d[0].get('inheritsVolumeSize'), True)


if __name__ == '__main__':
    unittest.main()
