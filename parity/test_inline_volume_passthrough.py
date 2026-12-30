"""2.x: an inline starter whose outputTex3d is inputTex3d keeps the upstream volume.

The inline-starter volume clear fires only when a starter produces no volume of its
own. A starter that reuses its input (`outputTex3d: inputTex3d`) must leave the 3D
cursor on the upstream `node_0_volumeCache`, so the following render3d() samples that
16-cell volume at the producer's `volumeSize: 16`, unlike the unmodified control which
binds the external `inputTex3d` sampler and falls back to solid's `volumeSize: 64`.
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
    'noise3d(volumeSize: x16).solid().render3d().write(o0)\n'
    'render(o0)\n'
)

VOLUME_CACHE = 'node_0_volumeCache'
INPUT_TEX3D = 'inputTex3d'


class InlineVolumePassthroughTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # In-memory only: same solid.js definition, plus an outputTex3d that reuses its input.
        base = EffectRegistry.load_from_directory()
        definition = dict(base.get_effect('solid').raw)
        definition['outputTex3d'] = 'inputTex3d'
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
        self.assertEqual(self.reg.get_effect('solid').output_tex3d, 'inputTex3d')

    def test_passthrough_starter_binds_no_inputs_and_emits_a_color(self):
        solid = self._only(self.passthrough_graph, 'solid')
        self.assertEqual(solid['inputs'], {})
        self.assertEqual(solid['outputs'], {'color': 'node_1_out'})

    def test_render_keeps_the_upstream_volume_after_passthrough_starter(self):
        render = self._only(self.passthrough_graph, 'render3d')
        self.assertEqual(render['inputs']['volumeCache'], VOLUME_CACHE)
        self.assertNotIn(INPUT_TEX3D, render['inputs'].values())

    def test_render_keeps_the_producer_volume_size(self):
        render = self._only(self.passthrough_graph, 'render3d')
        self.assertEqual(render['uniforms']['volumeSize'], 16)
        noise3d = self._only(self.passthrough_graph, 'noise3d')
        self.assertEqual(noise3d['uniforms']['volumeSize'], 16)
        self.assertEqual(noise3d['outputs']['color'], VOLUME_CACHE)

    def test_control_starter_still_clears_the_volume(self):
        render = self._only(self.control_graph, 'render3d')
        self.assertEqual(render['inputs']['volumeCache'], INPUT_TEX3D)
        self.assertNotIn(VOLUME_CACHE, render['inputs'].values())
        self.assertEqual(render['uniforms']['volumeSize'], 64)

    def test_blank_or_none_output_tex3d_names_no_volume(self):
        # Neither names a volume, so both behave like a starter with no 3D output at all:
        # no `${nodeId}_none` texture is minted and no pass ever samples one.
        for declared in ('none', '   ', ''):
            definition = dict(self.reg.get_effect('solid').raw)
            definition['outputTex3d'] = declared
            reg = EffectRegistry.load_from_directory()
            reg.register(definition)
            graph = compile_graph(SOLID_SOURCE, reg)
            render = self._only(graph, 'render3d')
            self.assertEqual(INPUT_TEX3D, render['inputs']['volumeCache'], declared)
            self.assertEqual(64, render['uniforms']['volumeSize'], declared)
            # inputTex3d is the external sampler, so nothing is minted for solid: no
            # `node_1_none`/`node_1_` volume ever appears in the texture table.
            self.assertEqual(['node_1_out'], [n for n in graph['textures']
                                              if n.startswith('node_1_')])

    def test_passthrough_volume_survives_a_following_3d_filter(self):
        # The reuse is registered as this node's _out3d, so a downstream 3D filter that
        # declares outputTex3d: volumeCache keeps sampling the producer's 16-cell volume.
        source = (
            'search synth, synth3d, filter3d, render\n'
            'noise3d(volumeSize: x16).solid().palette3d().render3d().write(o0)\n'
            'render(o0)\n'
        )
        graph = compile_graph(source, self.reg)
        palette = self._only(graph, 'palette3d')
        self.assertEqual(VOLUME_CACHE, palette['inputs']['inputTex3d'])
        render = self._only(graph, 'render3d')
        self.assertEqual(16, render['uniforms']['volumeSize'])
        self.assertNotIn(INPUT_TEX3D, render['inputs'].values())

    def test_passthrough_only_reaches_the_chain_it_is_inline_in(self):
        # A starter at the head of its own chain has no upstream to reuse, so it clears
        # the 3D cursor exactly as the control does: the overlay must not leak across chains.
        source = (
            'search synth, synth3d, render\n'
            'noise3d(volumeSize: x16).write(o0)\n'
            'solid().render3d().write(o1)\n'
            'render(o1)\n'
        )
        graph = compile_graph(source, self.reg)
        render = self._only(graph, 'render3d')
        self.assertEqual(INPUT_TEX3D, render['inputs']['volumeCache'])
        self.assertEqual(64, render['uniforms']['volumeSize'])

    def test_passthrough_and_control_differ(self):
        passthrough = self._only(self.passthrough_graph, 'render3d')
        control = self._only(self.control_graph, 'render3d')
        self.assertNotEqual(passthrough['inputs'], control['inputs'])
        self.assertNotEqual(passthrough['uniforms']['volumeSize'],
                            control['uniforms']['volumeSize'])


if __name__ == '__main__':
    unittest.main()
