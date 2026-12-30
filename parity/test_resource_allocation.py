#!/usr/bin/env python3
"""allocate_resources releases a texture read under two names in one pass once.

Ported from reference `shaders/tests/test_resource_pooling.js` (upstream 8e583593). lighting
reads the same texture as inputTex and heightMap; releasing it once per name put its slot on the
free list twice, so two textures live at the same time were both given that slot.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "td"))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.graph import resources as R  # noqa: E402
from noisemaker.compiler.graph.resources import allocate_resources  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402


class AllocateResourcesTests(unittest.TestCase):
    def test_write_only_slots_and_pipeline_aliases(self):
        allocations = allocate_resources([
            {'outputs': {'color': 'node_1_out', 'unused': 'scratch'}},
            {'outputs': {'color': 'node_2_tmp'}, 'storageTextures': {'a': 'storage'}},
            {'nodeId': 'node_2', 'stateId': 'id_x', 'inputs': {'color': 'id_x_inputTex'},
             'outputs': {'color': 'node_2_out'}},
            {'inputs': {'storage': 'storage'}, 'outputs': {'color': 'node_3_out'}},
        ])
        # reference/04 §1.2 Step 2 / canonical resources.js:230-245 release every last use,
        # outputs included: `scratch` is written once and never read, so its writing pass is
        # its last use and `node_2_tmp` (next pass) reuses that slot.
        self.assertEqual(allocations['node_2_tmp'], allocations['scratch'])
        self.assertNotEqual(allocations['node_2_out'], allocations['node_1_out'])
        self.assertNotEqual(allocations['node_3_out'], allocations['storage'])
        # `node_2_out` (pass 2) then also reuses that slot, released in the same pass.
        self.assertEqual(allocations['node_2_out'], allocations['scratch'])
        # Reuse also comes from a released read: pass 3 reads `storage` (its last use) and
        # pass 3 writes `node_3_out`, which takes the slot `node_1_out` released at its last
        # read in pass 2.
        self.assertEqual(allocations['node_3_out'], allocations['node_1_out'])

    def test_a_texture_read_under_two_names_in_one_pass_is_released_once(self):
        allocations = allocate_resources([
            {"outputs": {"out": "A"}},
            {"inputs": {"inputTex": "A", "heightMap": "A"}, "outputs": {"out": "B"}},
            {"inputs": {"inputTex": "B"}, "outputs": {"out": "C"}},
            {"inputs": {"inputTex": "B"}, "outputs": {"out": "D"}},
            {"inputs": {"a": "C", "b": "D"}, "outputs": {"out": "E"}},
        ])
        self.assertEqual(allocations["C"], allocations["A"], "C reuses the slot A released")
        self.assertNotEqual(allocations["D"], allocations["C"],
                            "C and D are live together and must not share a slot")

    def test_slot_released_at_pass_i_is_not_reused_at_pass_i(self):
        """Boundary: `availableAfter < i`, not `<= i`.

        A texture whose last use is pass 1 must stay in its slot through pass 1 while pass 1
        writes a different texture; only the pass after may take the freed slot.
        """
        allocations = allocate_resources([
            {'outputs': {'out': 'A'}},
            {'inputs': {'t': 'A'}, 'outputs': {'out': 'B'}},
            {'inputs': {'t': 'B'}, 'outputs': {'out': 'C'}},
        ])
        self.assertEqual(allocations['A'], 'phys_0')
        self.assertNotEqual(allocations['B'], allocations['A'],
                            'A is still read at the pass that writes B')
        self.assertLessEqual(len(set(allocations.values())), 2)
        self.assertEqual(allocations['C'], 'phys_0', 'C may take the slot A released')

    def test_free_slot_is_the_first_released_not_the_lowest_slot(self):
        """The search takes the earliest released slot, not the lowest slot id."""
        allocations = allocate_resources([
            {'outputs': {'out': 'A'}},
            {'outputs': {'out': 'B'}},
            {'inputs': {'first': 'B', 'second': 'A'}, 'outputs': {'out': 'C'}},
            {'outputs': {'out': 'D'}},
        ])
        self.assertEqual((allocations['A'], allocations['B']), ('phys_0', 'phys_1'))
        self.assertEqual(allocations['C'], 'phys_2')
        self.assertEqual(allocations['D'], 'phys_1',
                         'B was released into the free list first, so D takes phys_1')

    def test_in_place_read_write_keeps_its_slot_and_the_next_pass_does_not(self):
        """A pass that reads and rewrites A releases A once; B (pass 2) must not sit on it."""
        allocations = allocate_resources([
            {'outputs': {'out': 'A'}},
            {'inputs': {'t': 'A'}, 'outputs': {'out': 'A'}},
            {'inputs': {'t': 'A'}, 'outputs': {'out': 'B'}},
        ])
        self.assertEqual(allocations, {'A': 'phys_0', 'B': 'phys_1'})

    def test_redefining_an_allocated_texid_is_a_noop_for_the_pool(self):
        """A texId already in `allocations` is skipped, so its span is not restarted.

        Liveness is one [first write, last touch] span per texId: `A` is written at
        passes 0, 1 and 3 and read at 2 and 4, i.e. [0, 4], released only at its last
        touch (pass 4). Writing `A` again at pass 3 therefore takes no slot and `A`
        stays on phys_0 throughout. The only pooled slot comes from `B`, whose single
        span [2, 2] releases it at pass 2, so `D` (pass 4) takes phys_1, not `A`.
        """
        allocations = allocate_resources([
            {'outputs': {'out': 'A'}},
            {'outputs': {'out': 'A'}},
            {'inputs': {'t': 'A'}, 'outputs': {'out': 'B'}},
            {'outputs': {'out': 'A'}},
            {'inputs': {'t': 'A'}, 'outputs': {'out': 'D'}},
        ])
        self.assertEqual(allocations, {'A': 'phys_0', 'B': 'phys_1', 'D': 'phys_1'})


class CompiledGraphSlotsTests(unittest.TestCase):
    """Slot reuse and allocation invariants on graphs produced by compile_graph."""

    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def compile(self, body):
        return compile_graph("search synth, mixer, filter, render\n%s\nrender(o0)" % body,
                             self.registry)

    def first_writes(self, passes):
        out = {}
        for index, pass_ in enumerate(passes):
            for tex in R._outputs(pass_):
                out.setdefault(tex, index)
        return out

    def test_blur_scratch_slots_are_reused_across_chained_filters(self):
        """Two chained blurs share the same two slots, never more (temp ping-pong)."""
        graph = self.compile('noise(seed: 2).blur().blur().write(o0)')
        passes = graph['passes']
        allocations = graph['allocations']
        self.assertEqual(allocations['node_0_out'], allocations['node_1_out'])
        self.assertEqual(allocations['node_1__blurTemp'], allocations['node_2__blurTemp'])
        self.assertNotEqual(allocations['node_0_out'], allocations['node_1__blurTemp'])
        # Pooling is exhausted: no more than two physical slots for five node textures.
        node_textures = [t for t in allocations if t.startswith('node_')]
        self.assertGreaterEqual(len(node_textures), 4)
        self.assertEqual(len({allocations[t] for t in node_textures}), 2)

    def test_no_pass_clobbers_a_slot_that_is_still_read_later(self):
        """The canonical no-write-hazard invariant, on real compiled passes."""
        graph = self.compile('noise(seed: 7).blur().write(o0)'
                             '\nread(o0).blendMode(blendTex: noise(seed: 9).blur()).write(o1)')
        passes = graph['passes']
        allocations = graph['allocations']
        aliases = R._input_aliases(passes)
        last_read = {}
        for index, pass_ in enumerate(passes):
            for tex in R._textures(pass_, 'inputs'):
                tex = aliases.get(tex, tex)
                if not tex.startswith('global_'):
                    last_read[tex] = index
        hazards = []
        for index, pass_ in enumerate(passes):
            live = {allocations[t]: t for t in
                    {aliases.get(x, x) for x in R._textures(pass_, 'inputs')}
                    if not t.startswith('global_') and t in allocations}
            for tex in R._outputs(pass_):
                if tex.startswith('global_') or allocations.get(tex) not in live:
                    continue
                other = live[allocations[tex]]
                if other == tex:
                    continue
                if last_read.get(other, -1) > index:
                    hazards.append('pass %d writes %s over live %s' % (index, tex, other))
        self.assertEqual([], hazards)
        self.assertEqual([], [t for t in allocations if t.startswith('global_')],
                         'chain/state globals must never be pooled into slots')
        # The fixture must actually exercise pooling, or the check above is vacuous.
        by_slot = {}
        for tex, slot in allocations.items():
            by_slot.setdefault(slot, []).append(tex)
        self.assertTrue([s for s, texes in by_slot.items() if len(texes) > 1],
                        'expected the compiled fixture to reuse at least one slot')

    def test_ring_buffer_rewrites_its_own_slot_each_pass(self):
        """A ping-pong ring rewrites the slot it samples on the same pass, and that is legal.

        `temporalAberration` writes h8 at pass 2 while reading h7 on the same slot, and each
        later pass does the same one step further along, through pass 8. Release enqueues
        `availableAfter = i` and only `< i` is reusable, so the writer may take the slot it
        just read. Pass 9 re-seeds h1 from `node_0_out`, but it no longer reads that slot,
        so the ring's re-seed is an ordinary rewrite, not a same-slot hazard.
        """
        graph = self.compile('noise(seed: 5).temporalAberration().write(o0)')
        passes = graph['passes']
        allocations = graph['allocations']
        aliases = R._input_aliases(passes)
        ring = [t for t in allocations if '__h' in t]
        self.assertEqual(len(ring), 8)
        self.assertEqual(len({allocations[t] for t in ring}), 1,
                         'the history ring must rotate inside one physical slot')
        last_read = {}
        for index, pass_ in enumerate(passes):
            for tex in R._textures(pass_, 'inputs'):
                tex = aliases.get(tex, tex)
                if not tex.startswith('global_'):
                    last_read[tex] = index
        rewrites = []
        for index, pass_ in enumerate(passes):
            read = {aliases.get(x, x) for x in R._textures(pass_, 'inputs')}
            for tex in R._outputs(pass_):
                same_slot = [r for r in read
                             if not r.startswith('global_') and allocations.get(r) == allocations.get(tex)]
                if same_slot and tex != same_slot[0]:
                    rewrites.append(index)
                    self.assertEqual(last_read[same_slot[0]], index,
                                     'slot reused while %s is still read later' % same_slot[0])
        self.assertEqual(rewrites, [2, 3, 4, 5, 6, 7, 8],
                         'each ring pass 2-8 must rewrite the slot it sampled; pass 9 only re-seeds')
        # Pass 9 is the boundary: it writes h1 again but reads node_0_out (another slot).
        self.assertEqual(allocations['node_1__h1'], allocations['node_1__h8'])
        self.assertNotEqual(allocations['node_0_out'], allocations['node_1__h1'],
                            'the re-seed pass must not sit on the slot it reads')

    def test_slot_sharing_always_follows_the_release_order(self):
        """Every sharer of a slot is dead strictly before the next holder is first written."""
        graph = self.compile('noise(seed: 3).blur().write(o0)\n'
                             'read(o0).blendMode(tex: noise(seed: 4).blur()).write(o1)')
        passes = graph['passes']
        allocations = graph['allocations']
        lifetime = R._analyze_liveness(passes, R._input_aliases(passes))
        write_at = self.first_writes(passes)
        by_slot = {}
        for tex, slot in allocations.items():
            by_slot.setdefault(slot, []).append(tex)
        self.assertTrue([s for s, texes in by_slot.items() if len(texes) > 1],
                        'expected the pool to reuse at least one slot')
        for slot, texes in by_slot.items():
            ordered = sorted(texes, key=lambda t: write_at[t])
            for previous, current in zip(ordered, ordered[1:]):
                self.assertLess(lifetime[previous][1], write_at[current],
                                'slot %s: %s live through pass %d, reused at pass %d'
                                % (slot, previous, lifetime[previous][1], write_at[current]))


if __name__ == "__main__":
    unittest.main()
