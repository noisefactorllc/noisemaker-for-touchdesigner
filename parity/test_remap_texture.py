"""2.x: an inline texture argument to a colormode-gated surface param compiles.

`remap(zone0Tex: noise())` binds an inline noise chain to remap's `zone0Tex`
surface global, which carries `colorModeUniform: zone0_active`. The validator
resolves that inline chain to an unnamed `{kind:'temp', index:N}` surface, so the
expander's colormode pass must not index `arg['name']` on it (previously a raw
KeyError 'name' from _args_first_pass). Named surfaces, the `none`/unset default,
and unknown-effect errors keep their existing behavior.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

SEARCH = 'search synth\n'
RENDER = 'render(o0)\n'
INLINE = SEARCH + 'remap(zone0Tex: noise()).write(o0)\n' + RENDER
NAMED = SEARCH + 'noise().write(o1)\nremap(zone0Tex: read(o1)).write(o0)\n' + RENDER
UNSET = SEARCH + 'remap().write(o0)\n' + RENDER
UNKNOWN = SEARCH + 'noise().nosucheffect().write(o0)\n' + RENDER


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


if __name__ == '__main__':
    unittest.main()
