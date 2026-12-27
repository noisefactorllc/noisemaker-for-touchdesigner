"""2.x: the original saved draw stays bound to the blendTex texture input.

`let a = noise().noise()`, `let c = a()`, `let a = noise` — the saved draw in
`c` must still wire its producer (seed 32, the element the call was saved from)
into blendMode's `tex` input, not the rebinding `noise`. Supplying the saved
call directly (`blendTex: c`) and as an invocation (`blendTex: c()`) must both
resolve to that producer. Ordinary and copied calls keep working.

nodeIds are allocated per graph, so they are only compared inside one graph.
Across graphs the producer is compared by effect (effectKey) and seed.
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

# The saved draw: outer noise (seed 61) feeds inner noise (seed 32), and `c`
# is the invocation saved before `a` is rebound to the bare `noise` op.
SAVED = (
    'let a = noise().noise()\n'
    'let c = a()\n'
    'let a = noise\n'
)


def _compile(source, registry):
    graph = compile_graph(HEAD + source + 'render(o0)\n', registry)
    return graph, graph['passes']


def _edge_pass(passes, edge):
    """The one pass of THIS graph whose output texture the edge names."""
    matches = [p for p in passes if edge in p['outputs'].values()]
    assert len(matches) == 1, (edge, matches)
    return matches[0]


def _blend_edge(passes):
    blends = [p for p in passes if p['func'] == 'blendMode']
    assert len(blends) == 1, blends
    blend = blends[0]
    edge = blend['inputs']['tex']
    assert edge in blend['inputs'].values(), blend['inputs']
    return blend, edge


class DirectTextureRebindTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def blend_producer(self, source):
        _, passes = _compile(source, self.registry)
        blend, edge = _blend_edge(passes)
        producer = _edge_pass(passes, edge)
        # The blendTex edge is wired to a real pass of this graph, and the
        # statement's own draw feeds inputTex instead.
        self.assertEqual(producer['outputs']['fragColor'], edge)
        self.assertIsNot(producer, blend)
        self.assertNotEqual(blend['inputs']['inputTex'], edge)
        return passes, blend, producer

    def assert_saved_draw(self, passes, blend, producer):
        # Linkage WITHIN this graph: the texture consumer is fed by the inner
        # noise element, seed 32, whose own draw is the outer noise.
        self.assertEqual(producer['func'], 'noise')
        self.assertEqual(producer['effectKey'], 'synth.noise')
        self.assertEqual(producer['uniforms'].get('seed'), 32)
        # The statement's draw (outer noise, seed 61) is a different pass and
        # survives on inputTex; the rebinding `let a = noise` replaces neither.
        outer = _edge_pass(passes, blend['inputs']['inputTex'])
        self.assertIsNot(outer, producer)
        self.assertEqual(outer['func'], 'noise')
        self.assertEqual(outer['uniforms'].get('seed'), 61)
        # Across graphs compare what the draw resolves to (effect + seed),
        # never the allocated nodeId: those are per-graph.
        _, saved_only = _compile(SAVED + 'let d = c\nd().write(o0)\n', self.registry)
        blits = [p for p in saved_only if p['func'] == 'blit']
        self.assertEqual(len(blits), 1, saved_only)
        saved_edge = blits[0]['inputs']['src']
        saved_producer = _edge_pass(saved_only, saved_edge)
        self.assertEqual(saved_producer['outputs']['fragColor'], saved_edge)
        self.assertEqual(saved_producer['uniforms'].get('seed'), 32)
        self.assertEqual(
            (producer['func'], producer['effectKey'], producer['uniforms'].get('seed')),
            (saved_producer['func'], saved_producer['effectKey'],
             saved_producer['uniforms'].get('seed')),
        )

    def test_direct_saved_call_binds_original_draw(self):
        passes, blend, producer = self.blend_producer(
            SAVED + 'noise().blendMode(blendTex: c).write(o0)\n'
        )
        self.assert_saved_draw(passes, blend, producer)
        self.assertEqual(blend['func'], 'blendMode')

    def test_invoked_saved_call_binds_original_draw(self):
        passes, blend, producer = self.blend_producer(
            SAVED + 'noise().blendMode(blendTex: c()).write(o0)\n'
        )
        self.assert_saved_draw(passes, blend, producer)
        self.assertEqual(producer['uniforms'].get('seed'), 32)

    def test_saved_call_in_let_then_chained(self):
        for use in ('c', 'c()'):
            with self.subTest(use=use):
                passes, _, producer = self.blend_producer(
                    SAVED + 'let d = blendMode(blendTex: %s)\n'
                    'solid().d().write(o0)\n' % use
                )
                self.assertEqual(producer['func'], 'noise')
                self.assertEqual(producer['uniforms'].get('seed'), 32)
                self.assertEqual(passes[0]['func'], 'solid')

    def test_copied_saved_call_keeps_original_draw(self):
        for use in ('e', 'e()'):
            with self.subTest(use=use):
                _, _, producer = self.blend_producer(
                    SAVED + 'let e = c\n'
                    'noise().blendMode(blendTex: %s).write(o0)\n' % use
                )
                self.assertEqual(producer['uniforms'].get('seed'), 32)

    def test_ordinary_call_still_resolves(self):
        # `c` holds a plain noise; both forms must wire c's own draw, not the
        # statement's outer noise.
        for use in ('c', 'c()'):
            with self.subTest(use=use):
                passes, blend, producer = self.blend_producer(
                    'let c = noise()\n'
                    'noise().blendMode(blendTex: %s).write(o0)\n' % use
                )
                self.assertEqual(producer['func'], 'noise')
                self.assertEqual(producer['effectKey'], 'synth.noise')
                # The allocation for this exact source: c draws at seed 83,
                # the statement's own noise at 22.
                self.assertEqual(producer['uniforms'].get('seed'), 83)
                outer = _edge_pass(passes, blend['inputs']['inputTex'])
                self.assertIsNot(outer, producer)
                self.assertEqual(outer['uniforms'].get('seed'), 22)


if __name__ == '__main__':
    unittest.main()
