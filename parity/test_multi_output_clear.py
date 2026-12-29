"""Multi-output clear(o0)/clear(o1) execution-path isolation (TouchDesigner 2.x).

Zero pytest / TouchDesigner imports: compiles DSL programs with the stock Python
compiler and inspects the normalized graph (pass order, global_oN writers,
phys_N allocations). Mirrors the noisemaker 2.x multi-output clear contract:
a clear pass writes exactly one surface, is ordered at its declaration point,
and never rewires or drops sibling output chains; chains that feed a cleared
surface are handled as ordinary last-writer ordering.
"""
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_TD = os.path.join(os.path.dirname(_HERE), 'td')
if _TD not in sys.path:
    sys.path.insert(0, _TD)

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

CLEAR_EFFECT = {
    'format': 'noisemaker-portable-effect',
    'version': 2,
    'name': 'ClearProbe',
    'namespace': 'user',
    'func': 'clearProbe',
    'passes': [{
        'name': 'clr',
        'program': 'clearProbe',
        'clear': True,
        'inputs': {},
        'outputs': {'fragColor': 'outputTex'},
    }],
}


def _registry():
    registry = EffectRegistry.load_from_directory()
    registry.register(CLEAR_EFFECT)
    return registry


class MultiOutputClearTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = _registry()

    def compile(self, src):
        return compile_graph(src, self.registry)

    # -- helpers ---------------------------------------------------------
    @staticmethod
    def surface_writers(graph):
        """global_oN -> list of (pass index, func, src texId) in execution order."""
        writers = {}
        for index, passed in enumerate(graph['passes']):
            color = passed['outputs'].get('color')
            if isinstance(color, str) and color.startswith('global_o'):
                writers.setdefault(color, []).append(
                    (index, passed['func'], passed['inputs'].get('src'))
                )
        return writers

    def assert_no_read_write_hazard(self, graph):
        """No pass may read a pooled texture whose physical slot it also writes."""
        allocations = graph['allocations']
        for passed in graph['passes']:
            written = {allocations.get(tex) for tex in passed['outputs'].values()}
            for name, tex in passed['inputs'].items():
                slot = allocations.get(tex)
                if slot is None:
                    continue
                self.assertNotIn(
                    slot, written,
                    '%s reads %s (%s) while writing it: %s'
                    % (passed['func'], name, tex, passed),
                )

    # -- tests -----------------------------------------------------------
    def test_clear_marks_only_its_own_surface_and_is_ordered(self):
        graph = self.compile(
            'search synth, user\n'
            'noise(seed: 1).write(o0)\n'
            'clearProbe().write(o1)\n'
            'noise(seed: 2).write(o2)\n'
            'render(o0)\n'
        )
        passes = graph['passes']
        clearing = [i for i, p in enumerate(passes) if p.get('clear')]
        self.assertEqual(len(clearing), 1, passes)
        clear_pass = passes[clearing[0]]
        self.assertEqual('clearProbe', clear_pass['func'])
        self.assertTrue(clear_pass['clear'])
        self.assertEqual({'fragColor': 'node_2_out'}, clear_pass['outputs'])
        self.assertEqual({}, clear_pass['inputs'])
        # Exactly one clearing pass; every other pass stays non-clearing.
        for index, passed in enumerate(passes):
            if index != clearing[0]:
                self.assertIsNone(passed.get('clear'), passed)
        # clear(o1) blits its own product to o1 and nowhere else.
        writers = self.surface_writers(graph)
        self.assertEqual(['global_o0', 'global_o1', 'global_o2'], sorted(writers))
        clear_blit = writers['global_o1'][-1]
        self.assertEqual(clear_pass['outputs']['fragColor'], clear_blit[2])
        # Sibling chains keep their original producers.
        self.assertNotEqual(clear_pass['outputs']['fragColor'],
                            writers['global_o0'][-1][2])
        self.assertNotEqual(clear_pass['outputs']['fragColor'],
                            writers['global_o2'][-1][2])
        self.assertEqual('o0', graph['renderSurface'])
        self.assert_no_read_write_hazard(graph)

    def test_each_of_o0_through_o7_clears_in_place(self):
        for target in range(8):
            src = 'search synth, user\n' + ''.join(
                ('clearProbe().write(o%d)\n' % i) if i == target
                else ('noise(seed: %d).write(o%d)\n' % (i, i))
                for i in range(8)
            ) + 'render(o%d)\n' % target
            graph = self.compile(src)
            writers = self.surface_writers(graph)
            self.assertEqual(['global_o%d' % i for i in range(8)], sorted(writers),
                             'clear(o%d) dropped a surface' % target)
            clearing = [p for p in graph['passes'] if p.get('clear')]
            self.assertEqual(1, len(clearing))
            cleared_tex = clearing[0]['outputs']['fragColor']
            self.assertEqual(cleared_tex, writers['global_o%d' % target][-1][2])
            # Declaration order is preserved: the clear sits at its own index.
            self.assertEqual(target * 2, graph['passes'].index(clearing[0]))
            for other in range(8):
                if other == target:
                    continue
                self.assertNotEqual(
                    cleared_tex, writers['global_o%d' % other][-1][2],
                    'clear(o%d) hijacked o%d' % (target, other),
                )
            self.assert_no_read_write_hazard(graph)

    def test_clear_before_and_after_a_sibling_read_keeps_order(self):
        before = self.compile(
            'search synth, mixer, user\n'
            'clearProbe().write(o1)\n'
            'noise(seed: 2).blendMode(blendTex: read(o1)).write(o0)\n'
            'render(o0)\n'
        )
        after = self.compile(
            'search synth, mixer, user\n'
            'noise(seed: 1).write(o1)\n'
            'noise(seed: 2).blendMode(blendTex: read(o1)).write(o0)\n'
            'clearProbe().write(o1)\n'
            'render(o0)\n'
        )
        for graph in (before, after):
            blend = next(p for p in graph['passes'] if p['func'] == 'blendMode')
            # The reader always binds the live o1 surface, never a scratch slot.
            self.assertEqual('global_o1', blend['inputs']['tex'])
            o1_blits = [p for p in graph['passes']
                        if p['func'] == 'blit' and p['outputs'].get('color') == 'global_o1']
            self.assertTrue(o1_blits)
            self.assert_no_read_write_hazard(graph)
            self.assertEqual('o0', graph['renderSurface'])
        # Ordering is positional: clear(o1) precedes the read in `before`...
        before_passes = before['passes']
        first_blend = next(i for i, p in enumerate(before_passes)
                           if p['func'] == 'blendMode')
        first_clear = next(i for i, p in enumerate(before_passes) if p.get('clear'))
        self.assertLess(first_clear, first_blend)
        # ...and follows it in `after`, which is why it becomes the last o1 writer.
        after_writers = self.surface_writers(after)['global_o1']
        self.assertEqual(['blit', 'blit'], [w[1] for w in after_writers])
        last_clear = max(i for i, p in enumerate(after['passes']) if p.get('clear'))
        self.assertEqual(last_clear + 1, after_writers[-1][0])

    def test_cleared_surface_of_a_dead_chain_does_not_leak_or_raise(self):
        live = self.compile(
            'search synth, user\n'
            'noise(seed: 9).write(o0)\n'
            'noise(seed: 11).write(o1)\n'
            'render(o0)\n'
        )
        dead = self.compile(
            'search synth, user\n'
            'noise(seed: 9).write(o0)\n'
            'let ghost = noise(seed: 21)\n'
            'clearProbe().write(o1)\n'
            'let stray = ghost().warp(amount: 0.5)\n'
            'render(o0)\n'
        )
        self.assertEqual('o0', dead['renderSurface'])
        self.assertEqual(['global_o0', 'global_o1'], sorted(self.surface_writers(dead)))
        seeds = [p['uniforms'].get('seed') for p in dead['passes']
                 if p['func'] == 'noise']
        self.assertEqual([9], seeds, 'dead chain reached the compiled passes')
        self.assertEqual(['clearProbe'], [p['func'] for p in dead['passes']
                                          if p.get('clear')])
        # The live o0 chain is unaffected by the dead chain and the clear.
        self.assertEqual(self.surface_writers(live)['global_o0'][0],
                         self.surface_writers(dead)['global_o0'][0])
        # The cleared surface is a dead end (nothing renders o1) but the clear survives.
        self.assertEqual('o0', dead['renderSurface'])
        self.assert_no_read_write_hazard(dead)

    def test_clear_twice_on_one_surface_keeps_both_in_order(self):
        graph = self.compile(
            'search synth, user\n'
            'clearProbe().write(o1)\n'
            'noise(seed: 4).write(o2)\n'
            'clearProbe().write(o1)\n'
            'render(o1)\n'
        )
        writers = self.surface_writers(graph)
        self.assertEqual(['global_o1', 'global_o2'], sorted(writers))
        self.assertEqual(['blit', 'blit'], [w[1] for w in writers['global_o1']])
        clear_indices = [i for i, p in enumerate(graph['passes']) if p.get('clear')]
        self.assertEqual(2, len(clear_indices))
        self.assertLess(clear_indices[0], clear_indices[1])
        sources = [w[2] for w in writers['global_o1']]
        self.assertEqual(len(set(sources)), 2, sources)
        self.assert_no_read_write_hazard(graph)

    def test_out_of_range_output_still_rejected_around_clears(self):
        with self.assertRaises(DslSyntaxError) as caught:
            self.compile('search synth, user\n'
                         'clearProbe().write(o1)\nnoise().write(o8)\n')
        self.assertIn("'o8' is out of range", str(caught.exception))


if __name__ == '__main__':
    unittest.main()
