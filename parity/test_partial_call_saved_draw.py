"""2.x: a partial-call saved draw still binds blendMode's blendTex input.

`let a = noise().noise()`, `let c = a()`, `let a = noise` — `c` holds the
element drawn at its call site (seed 32) and, once `a` is rebound to the bare
`noise` op, `blendMode(blendTex: c)` must still wire that saved element's
producer into the mixer's `tex` input. An unresolved blendTex compiles to the
`none` surface, so the binding is also asserted to be a real edge.

The direct use is compared against the `let t = c` control, which names the
same saved draw by hand: both must resolve to one producer, same effect and
same seed. The `let a = noise` rebinding draws at its own seed and must not be
the one wired in; neither must the statement's own solid on inputTex.

nodeIds are allocated per graph, so producers are compared across graphs by
effect (effectKey) and seed only.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

HEAD = 'search synth, mixer\nseed 7\n'

# The saved draw: `c` is the invocation of the partial taken before `a` is
# rebound to the bare `noise` op.
SAVED = (
    'let a = noise().noise()\n'
    'let c = a()\n'
    'let a = noise\n'
)

# The statement under test: the saved call goes straight into blendTex.
DIRECT = 'let d = blendMode(blendTex: c)\nsolid().d().write(o0)\n'

# The control: the saved call is named by hand first, then supplied.
CONTROL = (
    'let t = c\n'
    'let d = blendMode(blendTex: t)\n'
    'solid().d().write(o0)\n'
)


def _compile(source, registry):
    graph = compile_graph(HEAD + source + 'render(o0)\n', registry)
    return graph, graph['passes']


def _edge_pass(passes, edge):
    """The one pass of this graph whose output texture the edge names."""
    matches = [p for p in passes if edge in p['outputs'].values()]
    assert len(matches) == 1, (edge, matches)
    return matches[0]


def _identity(passed):
    return (passed['func'], passed['effectKey'],
            passed['uniforms'].get('seed'))


class PartialCallSavedDrawTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def blend_producer(self, statement):
        _, passes = _compile(SAVED + statement, self.registry)
        blends = [p for p in passes if p['func'] == 'blendMode']
        self.assertEqual(len(blends), 1, blends)
        blend = blends[0]
        edge = blend['inputs']['tex']
        # An unresolved or inactive blendTex compiles to the `none` surface.
        # The saved draw must still name a real edge of this graph.
        self.assertNotEqual(edge, 'none', blend['inputs'])
        producer = _edge_pass(passes, edge)
        self.assertEqual(producer['outputs']['fragColor'], edge)
        self.assertIsNot(producer, blend)
        self.assertNotEqual(blend['inputs']['inputTex'], edge)
        self.assertEqual(passes[0]['func'], 'solid')
        return passes, blend, producer

    def test_direct_saved_call_binds_saved_draw(self):
        passes, blend, producer = self.blend_producer(DIRECT)
        self.assertEqual(blend['effectKey'], 'mixer.blendMode')
        self.assertEqual(producer['func'], 'noise')
        self.assertEqual(producer['effectKey'], 'synth.noise')
        # The saved draw is the element `c` named at its call site.
        self.assertEqual(producer['uniforms'].get('seed'), 32)
        # The statement's own draw is the solid; blendTex is something else.
        outer = _edge_pass(passes, blend['inputs']['inputTex'])
        self.assertEqual(outer['func'], 'solid')
        self.assertIsNot(outer, producer)

    def test_direct_saved_call_matches_saved_control(self):
        _, _, direct = self.blend_producer(DIRECT)
        _, _, control = self.blend_producer(CONTROL)
        self.assertEqual(_identity(direct), _identity(control))
        self.assertEqual(direct['uniforms'].get('seed'), 32)

    def test_saved_draw_matches_the_saved_call_alone(self):
        # Drawn on its own, `c` is the inner noise element at seed 32; the
        # blendTex binding must name that same producer.
        _, _, producer = self.blend_producer(DIRECT)
        _, saved_only = _compile(SAVED + 'let d = c\nd().write(o0)\n',
                                 self.registry)
        blits = [p for p in saved_only if p['func'] == 'blit']
        self.assertEqual(len(blits), 1, saved_only)
        saved_edge = blits[0]['inputs']['src']
        saved = _edge_pass(saved_only, saved_edge)
        self.assertEqual(saved['outputs']['fragColor'], saved_edge)
        self.assertEqual(_identity(producer), _identity(saved))

    def test_rebinding_noise_is_not_the_blend_tex_producer(self):
        # The `let a = noise` rebinding draws at its own seed; the saved call
        # must not fall back to it.
        _, _, producer = self.blend_producer(DIRECT)
        _, rebind_only = _compile(SAVED + 'noise().write(o0)\n', self.registry)
        noise = [p for p in rebind_only if p['func'] == 'noise']
        self.assertEqual(len(noise), 1, rebind_only)
        rebind = noise[0]
        self.assertEqual(rebind['effectKey'], 'synth.noise')
        self.assertNotEqual(rebind['uniforms'].get('seed'), 32)
        self.assertNotEqual(producer['uniforms'].get('seed'),
                            rebind['uniforms'].get('seed'))


if __name__ == '__main__':
    unittest.main()
