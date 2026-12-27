#!/usr/bin/env python3
"""2.x multi-output isolation and unused saved-chain regressions.

Two contracts are pinned here against the shipped compiler:

1. Multi-output isolation. `write(o0)` .. `write(o7)` each get their own
   `global_oN` surface and their own source texture. A chain that reads
   `read(o1)` while writing `o0` binds the o1 surface, not its own pending
   output, and no oN write is overwritten by a later oM write.
2. Unused saved chain. A `let` that is never called (even when it carries an
   earlier `seed` or a whole chain) adds no pass, no texture and no allocation,
   and the live o0/o1 bindings stay byte-identical to the same program without
   the unused let.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

# One starter per output: seed i distinguishes the o(i) producer from every
# other output's producer, so a cross-channel clobber shows up as a wrong seed.
EIGHT_OUTPUTS = 'search synth\n' + ''.join(
    'noise(seed: %d).write(o%d)\n' % (i, i) for i in range(8)
)

# o1 is filled first, then a chain that samples o1 writes o0, then a third
# independent output o2. If o0 and o1 shared a physical slot the blend pass
# would read the clobbered surface, and o2 must not disturb either.
READBACK = (
    'search synth, mixer\n'
    'noise(seed: 1).write(o1)\n'
    'noise(seed: 2).blendMode(blendTex: read(o1)).write(o0)\n'
    'noise(seed: 4).write(o2)\n'
    'render(o0)\n'
)

LIVE = (
    'search synth\n'
    'noise(seed: 9).write(o0)\n'
    'noise(seed: 11).write(o1)\n'
    'render(o0)\n'
)

# An unused saved chain with an earlier value: `early` is bound to seed 21 and
# `unused` chains a blur off it, but neither is ever called.
UNUSED_CHAIN = (
    'search synth\n'
    'let early = noise(seed: 21)\n'
    'let unused = early().blur(radius: 3)\n'
    'noise(seed: 9).write(o0)\n'
    'noise(seed: 11).write(o1)\n'
    'render(o0)\n'
)

UNUSED_PLAIN = (
    'search synth\n'
    'let ghost = noise(seed: 21)\n'
    'noise(seed: 9).write(o0)\n'
    'noise(seed: 11).write(o1)\n'
    'render(o0)\n'
)


class MultiOutputIsolationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def compile(self, src):
        return compile_graph(src, self.registry)

    def test_each_output_write_lands_on_its_own_global_surface(self):
        graph = self.compile(EIGHT_OUTPUTS + 'render(o0)\n')
        writes = {}
        for passed in graph['passes']:
            color = passed['outputs'].get('color')
            if isinstance(color, str) and color.startswith('global_o'):
                self.assertNotIn(color, writes, 'duplicate write to %s' % color)
                writes[color] = passed
        self.assertEqual(
            sorted(writes), ['global_o%d' % i for i in range(8)], sorted(writes)
        )
        # Each surface is fed by a distinct producer, never by another surface.
        sources = [p['inputs']['src'] for p in writes.values()]
        self.assertEqual(len(set(sources)), 8, sources)
        for source in sources:
            self.assertRegex(source, r'^node_[0-9]+_out$')
        # No producer consumes its own render target.
        for passed in graph['passes']:
            own = str(passed.get('nodeId')) + '_out'
            self.assertNotIn(own, (passed['inputs'] or {}).values(), passed)

    def test_a_blit_never_reads_the_surface_it_writes(self):
        graph = self.compile(EIGHT_OUTPUTS + 'render(o0)\n')
        for passed in graph['passes']:
            if passed.get('func') != 'blit':
                continue
            target = passed['outputs'].get('color')
            self.assertNotEqual(passed['inputs'].get('src'), target, passed)

    def test_readback_of_a_sibling_output_is_not_clobbered(self):
        graph = self.compile(READBACK)
        order = [(p['func'], p['nodeId'], p['outputs'], p['inputs'])
                 for p in graph['passes']]
        # o1 is written before the blend that reads it.
        o1_index = next(i for i, entry in enumerate(order)
                        if entry[0] == 'blit' and entry[2].get('color') == 'global_o1')
        blend_index = next(i for i, entry in enumerate(order) if entry[0] == 'blendMode')
        o0_index = next(i for i, entry in enumerate(order)
                        if entry[0] == 'blit' and entry[2].get('color') == 'global_o0')
        self.assertLess(o1_index, blend_index)
        self.assertLess(blend_index, o0_index)
        blend = graph['passes'][blend_index]
        self.assertEqual('global_o1', blend['inputs']['tex'])
        self.assertNotEqual('global_o0', blend['inputs']['tex'])
        # The o0 blit takes the blend output, and o2 keeps its own producer.
        o0_blit = graph['passes'][o0_index]
        self.assertEqual(blend['outputs']['fragColor'], o0_blit['inputs']['src'])
        o2 = next(p for p in graph['passes']
                  if p['func'] == 'blit' and p['outputs'].get('color') == 'global_o2')
        self.assertNotEqual(o0_blit['inputs']['src'], o2['inputs']['src'])
        # Seeds survive in declaration order, unmixed.
        self.assertEqual([1, 2, 2, 4], [p['uniforms'].get('seed')
                                        for p in graph['passes'] if p['func'] in ('noise', 'blendMode')])
        self.assertEqual('o0', graph['renderSurface'])
        # A pass must never be handed the physical slot it is still reading.
        allocations = graph['allocations']
        self.assertNotEqual(allocations[blend['inputs']['inputTex']],
                            allocations[blend['outputs']['fragColor']])

    def test_render_surface_falls_back_to_the_last_write_only(self):
        graph = self.compile('search synth\nnoise(seed: 3).write(o0)\n'
                             'noise(seed: 5).write(o1)\n')
        self.assertEqual('o1', graph['renderSurface'])

    def test_output_surface_range_is_o0_through_o7(self):
        with self.assertRaises(DslSyntaxError) as caught:
            self.compile('search synth\nnoise().write(o8)\nrender(o0)\n')
        self.assertIn("'o8' is out of range", str(caught.exception))


class UnusedSavedChainTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def compile(self, src):
        return compile_graph(src, self.registry)

    def test_unused_chain_adds_no_pass_texture_or_allocation(self):
        live = self.compile(LIVE)
        unused = self.compile(UNUSED_CHAIN)
        self.assertEqual(live['passes'], unused['passes'])
        self.assertEqual(live['allocations'], unused['allocations'])
        self.assertEqual(live['textures'], unused['textures'])
        self.assertEqual('o0', unused['renderSurface'])
        # The earlier value 21 never reaches a compiled pass.
        seeds = [p['uniforms'].get('seed') for p in unused['passes']
                 if p['func'] == 'noise']
        self.assertEqual([9, 11], seeds)

    def test_unused_saved_value_of_an_earlier_seed_still_compiles_cleanly(self):
        unused = self.compile(UNUSED_PLAIN)
        self.assertEqual([9, 11], [p['uniforms'].get('seed') for p in unused['passes']
                                   if p['func'] == 'noise'])
        self.assertEqual(['global_o0', 'global_o1'],
                         [p['outputs']['color'] for p in unused['passes']
                          if p['func'] == 'blit' and 'color' in p['outputs']])
        self.assertIsNone(unused.get('elementKeys'))

    def test_live_bindings_are_identical_with_and_without_the_unused_let(self):
        live = self.compile(LIVE)
        unused = self.compile(UNUSED_CHAIN)
        def bindings(graph):
            return [(p['outputs'].get('color'), (p['inputs'] or {}).get('src'))
                    for p in graph['passes'] if p['func'] == 'blit']
        self.assertEqual([('global_o0', 'node_0_out'), ('global_o1', 'node_2_out')],
                         bindings(unused))
        self.assertEqual(bindings(live), bindings(unused))

    def test_unused_chain_declared_after_the_live_writes_is_ignored(self):
        after = (
            'search synth\n'
            'noise(seed: 9).write(o0)\n'
            'noise(seed: 11).write(o1)\n'
            'let early = noise(seed: 21)\n'
            'let unused = early().blur(radius: 3)\n'
            'render(o0)\n'
        )
        live = self.compile(LIVE)
        graph = self.compile(after)
        self.assertEqual(live['passes'], graph['passes'])
        self.assertEqual(live['allocations'], graph['allocations'])
        self.assertEqual('o0', graph['renderSurface'])


if __name__ == '__main__':
    unittest.main()
