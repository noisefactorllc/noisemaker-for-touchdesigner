"""2.x: inline textures reaching colormode-gated surface params compile and route.

`remap(zone0Tex: noise())` and `mashup(layer0Tex: noise())` bind an inline noise
chain to a surface global that carries a `colorModeUniform`. The validator
resolves that inline chain to an unnamed `{kind:'temp', index:N}` surface, so the
expander's colormode pass must not index `arg['name']` on it (previously a raw
KeyError 'name' from _args_first_pass). Inline generators on a points input and
consumers of the same param keep resolving their producer. Named surfaces, the
`none`/unset default, and unknown-effect errors keep their existing behavior.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

SEARCH = 'search synth\n'
SEARCH_POINTS = 'search synth, render, points\n'
SEARCH_MIXER = 'search synth, mixer\n'
RENDER = 'render(o0)\n'
INLINE = SEARCH + 'remap(zone0Tex: noise()).write(o0)\n' + RENDER
NAMED = SEARCH + 'noise().write(o1)\nremap(zone0Tex: read(o1)).write(o0)\n' + RENDER
UNSET = SEARCH + 'remap().write(o0)\n' + RENDER
UNKNOWN = SEARCH + 'noise().nosucheffect().write(o0)\n' + RENDER
MASHUP_INLINE = SEARCH_MIXER + 'noise().mashup(layer0Tex: noise()).write(o0)\n' + RENDER
MASHUP_UNSET = SEARCH_MIXER + 'noise().mashup().write(o0)\n' + RENDER
MASHUP_NAMED = SEARCH_MIXER + 'noise().write(o1)\nnoise().mashup(layer0Tex: read(o1)).write(o0)\n' + RENDER
POINTS_INLINE = (SEARCH_POINTS
                 + 'noise().pointsEmit(stateSize: x64, diffuseTex: noise())'
                   '.pointsRender().write(o0)\n' + RENDER)
POINTS_UNSET = (SEARCH_POINTS + 'noise().pointsEmit(stateSize: x64)'
                '.pointsRender().write(o0)\n' + RENDER)


class TestRemapTexture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def _compile(self, src):
        return compile_graph(src, self.registry)

    def _passes(self, graph, prog_name):
        return [p for p in graph['passes'] if p.get('progName') == prog_name]

    def test_inline_texture_compiles(self):
        graph = self._compile(INLINE)
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(remap), 1, graph['passes'])
        # zone0_active: 1 marks the zone as carrying a texture.
        self.assertEqual(remap[0]['uniforms'].get('zone0_active'), 1)

    def test_inline_texture_consumes_noise_producer(self):
        graph = self._compile(INLINE)
        noise = self._passes(graph, 'noise')
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(noise), 1)
        self.assertEqual(len(remap), 1)
        bound = remap[0]['inputs'].get('zone0_tex')
        self.assertEqual(bound, noise[0]['outputs'].get('fragColor'))
        self.assertIn(bound, graph['textures'])
        # Untouched zones stay explicitly unbound.
        self.assertEqual(remap[0]['inputs'].get('zone1_tex'), 'none')

    def test_named_texture_reference_preserved(self):
        graph = self._compile(NAMED)
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(remap), 1)
        self.assertEqual(remap[0]['inputs'].get('zone0_tex'), 'global_o1')
        self.assertEqual(remap[0]['uniforms'].get('zone0_active'), 1)

    def test_unset_texture_stays_inactive(self):
        graph = self._compile(UNSET)
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(remap), 1)
        self.assertEqual(remap[0]['inputs'].get('zone0_tex'), 'none')
        self.assertEqual(remap[0]['uniforms'].get('zone0_active'), 0)

    def test_unknown_effect_still_errors(self):
        with self.assertRaises(CompileError) as ctx:
            self._compile(UNKNOWN)
        messages = [d.get('message') for d in (ctx.exception.diagnostics or [])]
        self.assertTrue(any("Unknown effect: 'nosucheffect'" in (m or '') for m in messages),
                        messages)

    # mashup: layer0Tex carries `colorModeUniform: layer0_active`.

    @staticmethod
    def _producer(graph, surface):
        for p in graph['passes']:
            if surface in (p.get('outputs') or {}).values():
                return p
        raise AssertionError('no pass produces %r' % (surface,))

    def test_mashup_inline_layer_routes_from_noise(self):
        graph = self._compile(MASHUP_INLINE)
        mashup = self._passes(graph, 'mashup')
        self.assertEqual(len(mashup), 1, graph['passes'])
        self.assertEqual(mashup[0]['inputs'].get('source'), 'node_0_out')
        self.assertEqual(mashup[0]['inputs'].get('layer0_tex'), 'node_1_out')
        self.assertEqual(mashup[0]['uniforms'].get('layer0_active'), 1)
        self.assertIn('node_0_out', graph['textures'])
        self.assertIn('node_1_out', graph['textures'])
        for surface in ('node_0_out', 'node_1_out'):
            producer = self._producer(graph, surface)
            self.assertEqual(producer.get('func'), 'noise', producer)
            self.assertEqual(producer.get('inputs'), {}, producer)

    def test_mashup_unset_layer_stays_inactive(self):
        graph = self._compile(MASHUP_UNSET)
        mashup = self._passes(graph, 'mashup')
        self.assertEqual(len(mashup), 1)
        self.assertEqual(mashup[0]['inputs'].get('layer0_tex'), 'none')
        self.assertEqual(mashup[0]['uniforms'].get('layer0_active'), 0)

    def test_mashup_named_layer_preserved(self):
        graph = self._compile(MASHUP_NAMED)
        mashup = self._passes(graph, 'mashup')
        self.assertEqual(len(mashup), 1)
        self.assertEqual(mashup[0]['inputs'].get('layer0_tex'), 'global_o1')
        self.assertEqual(mashup[0]['uniforms'].get('layer0_active'), 1)

    # points: pointsEmit's diffuseTex is a registered surface param on a points effect.

    @staticmethod
    def _points_emit_init(graph):
        init = [p for p in graph['passes']
                if p.get('func') == 'pointsEmit' and p.get('progName') == 'init']
        if len(init) != 1:
            raise AssertionError(init)
        return init[0]

    def test_points_inline_texture_routes_from_noise(self):
        graph = self._compile(POINTS_INLINE)
        init = self._points_emit_init(graph)
        bound = init['inputs'].get('diffuseTex')
        self.assertEqual(bound, 'node_1_out')
        self.assertEqual(init['inputs'].get('inputTex'), 'node_0_out')
        self.assertIn(bound, graph['textures'])
        producer = self._producer(graph, bound)
        self.assertEqual(producer.get('func'), 'noise', producer)
        self.assertEqual(producer.get('inputs'), {}, producer)
        # The inline layer producer is distinct from the chain's own surface.
        self.assertNotEqual(producer, self._producer(graph, 'node_0_out'))

    def test_points_unset_texture_stays_unset(self):
        graph = self._compile(POINTS_UNSET)
        init = self._points_emit_init(graph)
        self.assertEqual(init['inputs'].get('diffuseTex'), 'none')
        self.assertEqual(init['inputs'].get('inputTex'), 'node_0_out')


if __name__ == '__main__':
    unittest.main()
