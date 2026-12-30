"""2.x: an explicit write3d/read3d handoff does not survive a 2D starter into render3d.

`read3d(vol0, geo0).solid().render3d()` clears the 3D cursor at the inline
`solid()` starter, which has no volume lane. The renderer therefore falls back to
the external `inputTex3d` sampler, while keeping the volume size the read3d
handoff established (x16). The control without the 2D starter keeps the read3d
cursor and binds the exported `global_vol0` texture at the same size.

Expectations below are the compiler's actual output at engine pin
0bd35aa1adf866a17d22f4cbff1a3d0597625f7c (before pre.47), not a target value.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

HEADER = 'search synth, synth3d, render\n'
PRODUCER = 'noise3d(volumeSize: x16).write3d(vol0, geo0)\n'
TAIL = 'write(o0)\nrender(o0)\n'
HANDOFF = HEADER + PRODUCER + 'read3d(vol0, geo0).solid().render3d().' + TAIL
CONTROL = HEADER + PRODUCER + 'read3d(vol0, geo0).render3d().' + TAIL

VOLUME_CACHE = 'node_0_volumeCache'
VOLUME_GEO = 'node_0_geoBuffer'
EXPORTED_VOL = 'global_vol0'
EXPORTED_GEO = 'global_geo0'
INPUT_TEX3D = 'inputTex3d'
SIZE = 16


class VolumeHandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        registry = EffectRegistry.load_from_directory()
        cls.handoff = compile_graph(HANDOFF, registry)
        cls.control = compile_graph(CONTROL, registry)

    @staticmethod
    def _only(graph, func):
        found = [p for p in graph['passes'] if p.get('func') == func]
        if len(found) != 1:
            raise AssertionError('expected one %r pass, got %d' % (func, len(found)))
        return found[0]

    @staticmethod
    def _final_blit(graph):
        blits = [p for p in graph['passes']
                 if p.get('func') == 'blit' and p['outputs'].get('color') == 'global_o0']
        if len(blits) != 1:
            raise AssertionError('expected one blit to global_o0, got %d' % len(blits))
        return blits[0]

    def test_producer_writes_the_named_volume_and_geometry(self):
        for graph in (self.handoff, self.control):
            noise = self._only(graph, 'noise3d')
            self.assertEqual(noise['namespace'], 'synth3d')
            self.assertEqual(noise['outputs'],
                             {'color': VOLUME_CACHE, 'geoOut': VOLUME_GEO})
            self.assertEqual(noise['uniforms']['volumeSize'], SIZE)
            blits = {p['outputs'].get('color'): p['inputs'].get('src')
                     for p in graph['passes'] if p.get('func') == 'blit'}
            self.assertEqual(blits[EXPORTED_VOL], VOLUME_CACHE)
            self.assertEqual(blits[EXPORTED_GEO], VOLUME_GEO)
            self.assertIn(EXPORTED_VOL, graph['textures'])
            self.assertIn(EXPORTED_GEO, graph['textures'])

    def test_handoff_starter_drops_the_volume_cursor(self):
        solid = self._only(self.handoff, 'solid')
        self.assertEqual(solid['namespace'], 'synth')
        self.assertEqual(solid['inputs'], {})
        self.assertNotEqual(solid['outputs']['color'], EXPORTED_VOL)

    def test_handoff_renderer_falls_back_to_input_tex3d_at_the_handoff_size(self):
        render = self._only(self.handoff, 'render3d')
        self.assertEqual(render['inputs'], {'volumeCache': INPUT_TEX3D})
        self.assertEqual(render['uniforms']['volumeSize'], SIZE)
        for ref in render['inputs'].values():
            self.assertNotIn(ref, (VOLUME_CACHE, VOLUME_GEO, EXPORTED_VOL, EXPORTED_GEO),
                             ref)

    def test_control_renderer_reads_the_exported_volume(self):
        render = self._only(self.control, 'render3d')
        self.assertEqual(render['inputs'], {'volumeCache': EXPORTED_VOL})
        self.assertEqual(render['uniforms']['volumeSize'], SIZE)
        self.assertTrue(render.get('inheritsVolumeSize', False))

    def test_final_pass_fields(self):
        expected = ((self.handoff, 'solid', 6), (self.control, None, 5))
        for graph, starter, count in expected:
            render = self._only(graph, 'render3d')
            blit = self._final_blit(graph)
            self.assertEqual(blit['inputs'], {'src': render['outputs']['color']})
            self.assertEqual(blit['outputs']['color'], 'global_o0')
            self.assertIs(graph['passes'][-1], blit)
            self.assertLess(render['stepIndex'], blit['stepIndex'])
            self.assertEqual(graph['renderSurface'], 'o0')
            self.assertEqual(len(graph['passes']), count)
            self.assertEqual([p['func'] for p in graph['passes']].count(starter),
                             1 if starter else 0)
            self.assertEqual(render['namespace'], 'render')
            self.assertEqual(render['outputs']['geoOut'],
                             render['outputs']['color'].replace('_out', '_screenGeoBuffer'))
            self.assertEqual(render['uniforms']['volumeSize_chain_0'], SIZE)

    def test_handoff_drops_inherits_flag_while_control_sets_it(self):
        # inheritsVolumeSize marks that render3d reads its size from the bound
        # upstream volume; a 2D starter clears the 3D cursor, so the handoff
        # renderer must own its size instead of inheriting one it cannot see.
        self.assertNotIn('inheritsVolumeSize', self._only(self.handoff, 'render3d'))
        self.assertIs(self._only(self.control, 'render3d')['inheritsVolumeSize'], True)

    def test_volume_size_follows_the_producer_enum(self):
        # The size is taken from the producer's own volumeSize, not from
        # render3d's default (64), in both the handoff and the control path.
        registry = EffectRegistry.load_from_directory()
        for size, enum_member in ((32, 'x32'), (128, 'x128')):
            with self.subTest(enum_member=enum_member):
                producer = 'noise3d(volumeSize: %s).write3d(vol0, geo0)\n' % enum_member
                for source in (HANDOFF, CONTROL):
                    compiled = compile_graph(
                        HEADER + producer + source[len(HEADER) + len(PRODUCER):], registry)
                    render = self._only(compiled, 'render3d')
                    self.assertEqual(render['uniforms']['volumeSize'], size)
                    self.assertEqual(render['uniforms']['volumeSize_chain_0'], size)


if __name__ == '__main__':
    unittest.main()
