"""2.x: a saved call's surface argument keeps the producer that was in scope when it was saved.

`solid().a().write(o0)` draws `a`, whose `blendTex: c()` was authored while `c` was
`noise(octaves: 3)`; the later `let c = noise(octaves: 5)` must not retarget it.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

HEAD = 'search synth, mixer\nseed 7\n'
OUT = '_out'


def _blend_tex_producer(source, registry):
    """Compile `source` and return (passes, blend, producer) for blendTex's edge.

    The producer is not guessed from the blend's uniforms: it is the pass whose
    own output port is the one wired into blendMode's `tex` input, and that edge
    must be distinct from the blend's main `inputTex` edge.
    """
    graph = compile_graph(HEAD + source + '\nrender(o0)\n', registry)
    passes = graph['passes']
    by_id = {p['nodeId']: p for p in passes}
    blends = [p for p in passes if p['func'] == 'blendMode']
    assert len(blends) == 1, blends
    blend = blends[0]
    edge = blend['inputs']['tex']
    assert edge.endswith(OUT), edge
    producer = by_id[edge[: -len(OUT)]]
    assert producer['nodeId'] + OUT == edge
    assert blend['inputs']['inputTex'] != edge
    assert producer is not blend
    return passes, blend, producer


class SavedTextureOptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def producer(self, source):
        passes, blend, producer = _blend_tex_producer(source, self.registry)
        self.passes = passes
        return blend, producer

    def test_inner_producer_is_the_one_in_scope_at_the_saved_call(self):
        blend, inner = self.producer(
            'let c = noise(octaves: 3)\n'
            'let a = blendMode(blendTex: c())\n'
            'let c = noise(octaves: 5)\n'
            'solid().a().write(o0)\n'
        )
        self.assertEqual(inner['func'], 'noise')
        self.assertEqual(inner['uniforms']['octaves'], 3)
        self.assertEqual(inner['uniforms']['seed'], 83)
        # The blend's own texture globals follow the producer it is bound to.
        self.assertEqual(blend['uniforms']['octaves'], 3)
        self.assertEqual(blend['uniforms']['seed'], 83)
        # Only one noise exists, so the surviving 3/83 cannot be the later 5/22.
        self.assertEqual([(p['uniforms'].get('octaves'), p['uniforms'].get('seed'))
                          for p in self.passes if p['func'] == 'noise'],
                         [(3, 83)])

    def test_control_that_binds_octaves_five_before_saving(self):
        blend, inner = self.producer(
            'let c = noise(octaves: 5)\n'
            'let a = blendMode(blendTex: c())\n'
            'let c = noise(octaves: 3)\n'
            'solid().a().write(o0)\n'
        )
        self.assertEqual(inner['uniforms']['octaves'], 5)
        self.assertEqual(inner['uniforms']['seed'], 83)
        self.assertEqual(blend['uniforms']['octaves'], 5)
        self.assertEqual([(p['uniforms'].get('octaves'), p['uniforms'].get('seed'))
                          for p in self.passes if p['func'] == 'noise'],
                         [(5, 83)])

    def test_later_draw_does_not_retarget_the_saved_binding(self):
        # Drawing the rebound `c` as well gives the later draw its own pass; the
        # saved argument must still be the earlier producer, not that pass.
        source = (
            'let c = noise(octaves: 3)\n'
            'let a = blendMode(blendTex: c())\n'
            'let c = noise(octaves: 5)\n'
            'solid().c().a().write(o0)\n'
        )
        blend, inner = self.producer(source)
        self.assertEqual((inner['uniforms']['octaves'], inner['uniforms']['seed']), (3, 83))
        self.assertEqual((blend['uniforms']['octaves'], blend['uniforms']['seed']), (3, 83))
        later = [(p['uniforms'].get('octaves'), p['uniforms'].get('seed'))
                 for p in self.passes if p['func'] == 'noise' and p is not inner]
        self.assertEqual(later, [(5, 22)])

    def test_bare_effect_rebind_keeps_the_saved_effect(self):
        blend, inner = self.producer(
            'let n = noise\n'
            'let a = blendMode(blendTex: n())\n'
            'let n = perlin\n'
            'solid().a().write(o0)\n'
        )
        self.assertEqual((inner['func'], inner['uniforms']['octaves']), ('noise', 2))
        rebound_passes = self.passes
        baseline_blend, baseline_inner = self.producer(
            'let n = noise\n'
            'let a = blendMode(blendTex: n())\n'
            'solid().a().write(o0)\n'
        )
        self.assertEqual(inner['uniforms'], baseline_inner['uniforms'])
        self.assertEqual(blend['uniforms']['seed'], baseline_blend['uniforms']['seed'])
        self.assertEqual([p['func'] for p in rebound_passes], [p['func'] for p in self.passes])

    def test_a_later_draw_of_the_saved_blend_reuses_the_same_edge(self):
        # The same saved `a` drawn twice keeps one producer edge per draw: each
        # blend copies the 3/83 noise into its own pass, and neither draw's
        # blend reads a stale or its own output.
        source = (
            'let c = noise(octaves: 3)\n'
            'let a = blendMode(blendTex: c())\n'
            'solid().a().write(o0)\n'
            'noise().a().write(o1)\n'
            'render(o0)\n'
        )
        graph = compile_graph(HEAD + source, self.registry)
        blends = [p for p in graph['passes'] if p['func'] == 'blendMode']
        self.assertEqual(2, len(blends))
        saved = [p for p in graph['passes']
                 if p['func'] == 'noise' and p['uniforms']['seed'] == 83]
        self.assertEqual(2, len(saved))
        for blend in blends:
            edge = blend['inputs']['tex']
            producer = next(p for p in saved if p['nodeId'] + OUT == edge)
            self.assertEqual((producer['uniforms']['octaves'],
                              producer['uniforms']['seed']), (3, 83))
            self.assertNotEqual(blend['inputs']['inputTex'], edge)
            self.assertNotIn(blend['nodeId'] + OUT, blend['inputs'].values())
        self.assertEqual((3, 83),
                         (blends[0]['uniforms']['octaves'], blends[0]['uniforms']['seed']))

    def test_a_non_effect_let_does_not_clear_the_saved_binding(self):
        # Rebinding `c` to a number is not a texture, so the saved argument
        # still names the 3/83 noise declared before the blend.
        blend, inner = self.producer(
            'let c = noise(octaves: 3)\n'
            'let a = blendMode(blendTex: c())\n'
            'let c = 5\n'
            'solid().a().write(o0)\n'
        )
        self.assertEqual((inner['func'], inner['uniforms']['octaves'],
                          inner['uniforms']['seed']), ('noise', 3, 83))
        self.assertEqual((blend['uniforms']['octaves'], blend['uniforms']['seed']), (3, 83))


if __name__ == '__main__':
    unittest.main()
