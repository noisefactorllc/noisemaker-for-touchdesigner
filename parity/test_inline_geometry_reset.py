"""2.x: an inline solid drops stale geometry so the next op samples the default sampler."""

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

DIRECT_SOURCE = (
    'search synth, synth3d, render\n'
    'noise3d(volumeSize: x16).renderLandscape3d().write(o0)\n'
    'render(o0)\n'
)

VOLUME_CACHE = 'node_0_volumeCache'
VOLUME_GEO = 'node_0_geoBuffer'


class InlineGeometryResetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reg = EffectRegistry.load_from_directory()
        cls.solid_graph = compile_graph(SOLID_SOURCE, cls.reg)
        cls.direct_graph = compile_graph(DIRECT_SOURCE, cls.reg)

    @staticmethod
    def _only(graph, func):
        found = [p for p in graph['passes'] if p.get('func') == func]
        if len(found) != 1:
            raise AssertionError('expected one %r pass, got %d' % (func, len(found)))
        return found[0]

    def test_volume_producer_still_emits_geometry(self):
        noise3d = self._only(self.solid_graph, 'noise3d')
        self.assertEqual(noise3d['outputs'],
                         {'color': VOLUME_CACHE, 'geoOut': VOLUME_GEO})
        self.assertIn(VOLUME_GEO, self.solid_graph['textures'])

    def test_inline_solid_neither_binds_nor_emits_geometry(self):
        solid = self._only(self.solid_graph, 'solid')
        self.assertEqual(solid['inputs'], {})
        self.assertEqual(solid['outputs'], {'color': 'node_1_out'})

    def test_render_after_inline_solid_reads_default_geometry_sampler(self):
        render = self._only(self.solid_graph, 'renderLandscape3d')
        self.assertEqual(render['inputs']['analyticalGeo'], 'inputGeo')
        self.assertNotIn(VOLUME_GEO, render['inputs'].values())
        self.assertEqual(render['outputs']['geoOut'], 'node_2_screenGeoBuffer')

    def test_direct_volume_input_reaches_the_render(self):
        render = self._only(self.direct_graph, 'renderLandscape3d')
        self.assertEqual(render['inputs'],
                         {'volumeCache': VOLUME_CACHE, 'analyticalGeo': VOLUME_GEO})

    def test_two_inline_starters_in_a_row_reset_geometry_each_time(self):
        graph = compile_graph(
            'search synth, synth3d, render\n'
            'noise3d(volumeSize: x16).solid().solid().renderLandscape3d().write(o0)\n'
            'render(o0)\n',
            self.reg,
        )
        render = self._only(graph, 'renderLandscape3d')
        self.assertEqual(render['inputs']['analyticalGeo'], 'inputGeo')
        self.assertEqual(render['inputs']['volumeCache'], 'inputTex3d')

    def test_blank_or_none_output_geo_names_no_texture(self):
        # A mis-declared outputGeo ("", "none", whitespace) must behave like an absent
        # declaration: the cursor is reset and no unresolvable texture id is emitted.
        base = EffectRegistry.load_from_directory()
        for declared in ('', 'none', '   '):
            with self.subTest(outputGeo=declared):
                definition = dict(base.get_effect('solid').raw)
                definition['outputGeo'] = declared
                reg = EffectRegistry.load_from_directory()
                reg.register(definition)
                graph = compile_graph(SOLID_SOURCE, reg)
                solid = self._only(graph, 'solid')
                self.assertNotIn('geoOut', solid['outputs'])
                render = self._only(graph, 'renderLandscape3d')
                self.assertEqual(render['inputs']['analyticalGeo'], 'inputGeo')
                for value in graph['textures']:
                    self.assertFalse(value.endswith('_') or value.endswith('_none'), value)
                self.assertIn('node_0_geoBuffer', graph['textures'])


if __name__ == '__main__':
    unittest.main()
