"""2.x: an inline starter whose outputGeo is inputGeo keeps the upstream geometry.

The inline-starter geometry clear fires only when a starter has no geometry of its
own. A starter that reuses its input (`outputGeo: inputGeo`) must leave the geometry cursor
pointing at the upstream `node_0_geoBuffer`, unlike the unmodified control which binds the
default `inputGeo` sampler.

The starter emits no `outputTex3d`, so the render pass for both graphs reads the
volume from the external `inputTex3d` while the noise3d producer still emits a
`node_0_volumeCache` texture.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

SOLID_SOURCE = (
    'search synth, synth3d, render\n'
    'noise3d(volumeSize: x16).solid().renderLandscape3d().write(o0)\n'
    'render(o0)\n'
)

VOLUME_CACHE = 'node_0_volumeCache'
VOLUME_GEO = 'node_0_geoBuffer'
INPUT_TEX3D = 'inputTex3d'
SOLID_COLOR = 'node_1_out'


class InlineGeometryPassthroughTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # In-memory only: same solid.js definition, plus an outputGeo that reuses its input.
        base = EffectRegistry.load_from_directory()
        definition = dict(base.get_effect('solid').raw)
        definition['outputGeo'] = 'inputGeo'
        cls.reg = EffectRegistry.load_from_directory()
        cls.reg.register(definition)
        cls.passthrough_graph = compile_graph(SOLID_SOURCE, cls.reg)
        cls.control_graph = compile_graph(SOLID_SOURCE, base)

    @staticmethod
    def _only(graph, func):
        found = [p for p in graph['passes'] if p.get('func') == func]
        if len(found) != 1:
            raise AssertionError('expected one %r pass, got %d' % (func, len(found)))
        return found[0]

    def test_registry_definition_is_the_only_change(self):
        self.assertEqual(self.reg.get_effect('solid').output_geo, 'inputGeo')

    def test_volume_producer_still_emits_geometry(self):
        noise3d = self._only(self.passthrough_graph, 'noise3d')
        self.assertEqual(noise3d['outputs'],
                         {'color': VOLUME_CACHE, 'geoOut': VOLUME_GEO})
        self.assertIn(VOLUME_GEO, self.passthrough_graph['textures'])

    def test_passthrough_starter_neither_binds_nor_emits_geometry(self):
        solid = self._only(self.passthrough_graph, 'solid')
        self.assertEqual(solid['inputs'], {})
        self.assertEqual(solid['outputs'], {'color': SOLID_COLOR})

    def test_render_keeps_upstream_geometry_after_passthrough_starter(self):
        render = self._only(self.passthrough_graph, 'renderLandscape3d')
        self.assertEqual(render['inputs'],
                         {'volumeCache': INPUT_TEX3D, 'analyticalGeo': VOLUME_GEO})
        self.assertEqual(render['outputs']['geoOut'], 'node_2_screenGeoBuffer')

    def test_control_starter_still_clears_geometry(self):
        render = self._only(self.control_graph, 'renderLandscape3d')
        self.assertEqual(render['inputs'], {'volumeCache': INPUT_TEX3D,
                                            'analyticalGeo': 'inputGeo'})
        self.assertNotIn(VOLUME_GEO, render['inputs'].values())

    def test_passthrough_and_control_differ(self):
        passthrough = self._only(self.passthrough_graph, 'renderLandscape3d')
        control = self._only(self.control_graph, 'renderLandscape3d')
        self.assertNotEqual(passthrough['inputs'], control['inputs'])


if __name__ == '__main__':
    unittest.main()
