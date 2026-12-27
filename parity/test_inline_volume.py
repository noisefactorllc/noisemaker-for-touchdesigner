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


if __name__ == '__main__':
    unittest.main()
