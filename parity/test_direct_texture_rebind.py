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

    def test_rebound_alias_copied_after_rebind_keeps_saved_draw(self):
        # `e = c` copies the *saved call*, so the copy still names the original
        # element even though `a` was rebound to a bare `noise` first.
        _, _, producer = self.blend_producer(
            SAVED + 'let e = c\n'
            'solid().blendMode(blendTex: e).write(o0)\n'
        )
        self.assertEqual(producer['func'], 'noise')
        self.assertEqual(producer['uniforms'].get('seed'), 32)

    def test_rebinding_through_a_two_hop_alias_of_solid_rebinds_like_the_bare_name(self):
        # `let a = s` where `let s = solid`: the second hop resolves to the bare
        # effect, so `c` follows it exactly as it follows `let a = solid`.
        hop = _compile(SAVED + 'let s = solid\nlet a = s\n'
                       'noise().blendMode(blendTex: c).write(o0)\n', self.registry)[1]
        bare = _compile(SAVED + 'let a = solid\n'
                        'noise().blendMode(blendTex: c).write(o0)\n', self.registry)[1]
        for passes in (hop, bare):
            blend, edge = _blend_edge(passes)
            producer = _edge_pass(passes, edge)
            self.assertEqual('solid', producer['func'])
            self.assertEqual(61, producer['uniforms'].get('seed'))
            self.assertNotEqual(blend['inputs']['inputTex'], edge)
            # The saved noise element is dropped along with the rebinding: no
            # pass keeps the seed of the element the call was saved from.
            self.assertEqual([], [p for p in passes
                                  if p['func'] == 'noise'
                                  and p['uniforms'].get('seed') == 32])

    def test_rebinding_through_an_alias_of_noise_keeps_the_saved_element(self):
        # A one-hop alias (`let n = noise`) hands the call site the effect's
        # name, which is not the multi-step chain it was saved from, so the
        # saved element still feeds the blend (seed 32) rather than the reuse.
        passes, blend, producer = self.blend_producer(
            SAVED + 'let n = noise\nlet a = n\n'
            'noise().blendMode(blendTex: c()).write(o0)\n'
        )
        self.assert_saved_draw(passes, blend, producer)

    def test_saved_call_passed_positionally_follows_the_rebind(self):
        # blendMode's first positional is blendTex, so `blendMode(c)` must
        # rebind the same way the keyword form does.
        forms = [_compile(SAVED + 'let a = solid\nnoise().blendMode(c).write(o0)\n',
                          self.registry)[1],
                 _compile(SAVED + 'let a = solid\n'
                          'noise().blendMode(blendTex: c).write(o0)\n',
                          self.registry)[1]]
        for passes in forms:
            blend, edge = _blend_edge(passes)
            producer = _edge_pass(passes, edge)
            self.assertEqual('solid', producer['func'])
            self.assertEqual(61, producer['uniforms'].get('seed'))
            self.assertEqual(edge, producer['outputs']['color'])
            self.assertNotEqual(blend['inputs']['inputTex'], edge)

    def test_rebinding_twice_does_not_disturb_the_saved_draw(self):
        _, _, producer = self.blend_producer(
            SAVED + 'let a = noise\n'
            'solid().blendMode(blendTex: c).write(o0)\n'
        )
        self.assertEqual(producer['func'], 'noise')
        self.assertEqual(producer['uniforms'].get('seed'), 32)

    def test_rebound_alias_to_bare_solid_rebinds_the_saved_call(self):
        # `c` was written `a()` while `a` held a multi-step chain, so the
        # symbol stores the unresolved call and follows `a`'s later binding:
        # after `let a = solid` the blendTex edge is the solid, not the noise.
        _, passes = _compile(
            'let a = noise().noise()\n'
            'let c = a()\n'
            'let a = solid\n'
            'noise().blendMode(blendTex: c).write(o0)\n',
            self.registry,
        )
        blend, edge = _blend_edge(passes)
        producer = _edge_pass(passes, edge)
        self.assertIsNot(producer, blend)
        self.assertEqual(producer['func'], 'solid')
        self.assertEqual(producer['effectKey'], 'synth.solid')
        self.assertEqual(len([p for p in passes if p['func'] == 'noise']), 1)
        self.assertNotEqual(blend['inputs']['inputTex'], edge)

    def test_a_copied_saved_call_draws_the_same_element_as_its_source(self):
        # `d = c` copies a call that was itself an invocation (`c = a()`), and
        # `e = d` copies that copy. No hop may allocate a fresh draw for the
        # copied call site: every name must resolve to the element `c` holds.
        base = 'let a = noise()\nlet c = a()\nlet d = c\nlet e = d\n'
        passes = _compile(base + 'noise().blendMode(blendTex: c).write(o0)\n',
                          self.registry)[1]
        blend, edge = _blend_edge(passes)
        element = _edge_pass(passes, edge)
        outer = _edge_pass(passes, blend['inputs']['inputTex'])
        # Non-vacuous: the element is a draw of its own, not the statement's.
        self.assertIsNot(outer, element)
        self.assertEqual(element['func'], 'noise')
        self.assertEqual(element['effectKey'], 'synth.noise')
        self.assertNotEqual(element['uniforms'].get('seed'),
                            outer['uniforms'].get('seed'))
        for use in ('c', 'd', 'd()', 'e', 'e()'):
            with self.subTest(use=use):
                _, _, producer = self.blend_producer(
                    base + 'noise().blendMode(blendTex: %s).write(o0)\n' % use
                )
                # The copy resolves to the element, not to a new allocation ...
                self.assertEqual(
                    (producer['func'], producer['effectKey'],
                     producer['uniforms'].get('seed')),
                    (element['func'], element['effectKey'],
                     element['uniforms'].get('seed')),
                )
                # ... and never to the statement's own draw.
                self.assertNotEqual(producer['uniforms'].get('seed'),
                                    outer['uniforms'].get('seed'))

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
