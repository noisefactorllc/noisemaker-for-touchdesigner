#!/usr/bin/env python3
"""2.x feedback/multi-surface texture isolation in allocate_resources + expansion.

Cross-references reference/04-resources-pipeline.md §1.2/§1.3 (liveness + linear-scan
pooling) and canonical shaders/src/runtime/resources.js:212,230-245. The canonical rule
releases every last use of a pass — resolved `pass.inputs` and `pass.outputs` alike
(`touched = inputs U outputs`) — and reuses a free slot whenever it was released
(`availableAfter`) strictly before the pass that allocates it, and nothing else: a feedback
history surface (`node_1__selfTex`) is read at pass i, before it is written at pass i+1, so
it may legitimately be handed the slot its producer released at pass i.
`allocate_resources` must implement exactly that rule, with no extra guard against the
allocating texture's lifetime start; `parity/corpus/-7d-cA.dsl` pins the canonical results
(`node_12__selfTex -> phys_1`, `node_14_out -> phys_1`).

These tests pin, on real compiled graphs:

1. `read(o0)` self-read (blur back into o0) versus `read(o0)` cross-chain (blur into o1):
   the expansion differs only in the blit target, and neither writes a third surface.
2. distinct named intermediate surfaces plus `_id`-labelled chain state, living alongside
   o0..o7 feedback, keep separate texIds and separate blits. The DSL only names surfaces
   through the `o|xyz|vel|rgba|vol|geo|mesh` `N` forms (parser P005 rejects a bare
   identifier), so the non-o named intermediates tested here are `xyz0` and `rgba0`.
3. a pooled slot is only reused for a texture that is first written after the previous
   holder's last use, and no pass ever writes over a texture that is still used after that
   pass. Last-use release covers inputs and outputs (resources.js:230-245), so an unread
   output hands its slot on at its writing pass; because a slot only becomes reusable for a
   strictly later pass, an output last used as an in-place read (`hN` shifted into `h(N+1)`)
   is rewritten at the same pass index and safely keeps its own slot.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "td"))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.graph import resources as R  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

SEARCH = 'search synth, filter, mixer\n'

NAMED_PLUS_FEEDBACK = (
    'noise(seed: 11, _id: "pa").blur().write(o2)\n'
    'noise(seed: 12, _id: "pb").blur().write(o3)\n'
    'read(o2).blendMode(blendTex: read(o3)).write(o1)\n'
    'noise(seed: 5).feedback().write(o0)\n'
    'read(o1).blur().write(o4)\n'
    'render(o1)\n')

TWO_FEEDBACK = (
    'noise(seed: 5).feedback().write(o0)\n'
    'noise(seed: 6).feedback().write(o1)\n'
    'read(o1).blur().write(o2)\n'
    'render(o1)\n')


def blits(graph):
    """{surface: set(pass indices)} for every pass writing a global surface."""
    out = {}
    for index, p in enumerate(graph['passes']):
        for tex in (p.get('outputs') or {}).values():
            if isinstance(tex, str) and tex.startswith('global_'):
                out.setdefault(tex, set()).add(index)
    return out


def first_write(passes):
    """texId -> index of the pass that first writes it."""
    out = {}
    for index, p in enumerate(passes):
        for tex in R._outputs(p):
            out.setdefault(tex, index)
    return out


def self_texes(graph):
    """[(reader pass index, selfTex texId, writer pass index)] for feedback readers."""
    passes = graph['passes']
    write_at = first_write(passes)
    out = []
    for index, p in enumerate(passes):
        tex = (p.get('inputs') or {}).get('selfTex')
        if isinstance(tex, str):
            out.append((index, tex, write_at[tex]))
    return out


class FeedbackSurfaceIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def compile(self, body):
        return compile_graph(SEARCH + body, self.registry)

    def slots(self, graph):
        """(allocation map, compiler liveness span) for a compiled graph."""
        passes = graph['passes']
        return graph['allocations'], R._analyze_liveness(passes, R._input_aliases(passes))

    def assertSlotReuseIsCanonical(self, graph):
        """Every slot sharing is canonical: handed over after the previous holder's last use.

        Per reference/04 §1.2 a slot is reusable at pass `i` iff `availableAfter < i`, so the
        previous holder of a slot must be dead strictly before the first pass that writes the
        next holder. Also asserts the graph exercises pooling, so the check is not vacuous.
        """
        allocations, lifetime = self.slots(graph)
        self.assertTrue(allocations)
        write_at = first_write(graph['passes'])
        by_slot = {}
        for tex, slot in allocations.items():
            by_slot.setdefault(slot, []).append(tex)
        self.assertTrue([s for s, texes in by_slot.items() if len(texes) > 1],
                        'expected the pool to reuse at least one slot')
        for slot, texes in by_slot.items():
            ordered = sorted(texes, key=lambda t: write_at[t])
            for previous, current in zip(ordered, ordered[1:]):
                self.assertLess(
                    lifetime[previous][1], write_at[current],
                    'slot %s hands %s%s to %s first written at pass %d'
                    % (slot, previous, tuple(lifetime[previous]), current, write_at[current]))

    def assertNoWriteHazard(self, graph):
        """No pass may write a slot holding a texture that is read again later.

        This is the binding invariant canonical pooling preserves (resources.js:212,230-245).
        A texture may be overwritten at its own last-use pass with a different texId
        (linear-scan coalescing: the ring shift reads `h(N)` for the last time while writing
        `h(N+1)`), but a texture still read after pass `i` must never be clobbered at `i`.
        """
        passes = graph['passes']
        aliases = R._input_aliases(passes)
        allocations = graph['allocations']
        last_read = {}
        for index, p in enumerate(passes):
            for tex in R._textures(p, 'inputs'):
                last_read[aliases.get(tex, tex)] = index
        claimed = 0
        for index, p in enumerate(passes):
            reads = {aliases.get(t, t) for t in R._textures(p, 'inputs')}
            reads = {t for t in reads if not t.startswith('global_')}
            writes = {t for t in R._outputs(p) if not t.startswith('global_')}
            for tex in sorted(reads | writes):
                if tex != 'none':
                    self.assertIn(tex, allocations,
                                  'pass %d texture %s unallocated' % (index, tex))
                claimed += 1
            slot_owner = {allocations[t]: t for t in reads if t != 'none'}
            for tex in sorted(writes):
                slot = allocations[tex]
                other = slot_owner.get(slot)
                if other is None or other == tex:
                    continue
                self.assertLessEqual(last_read.get(other, -1), index,
                                     'pass %d writes %s into %s while %s is read again at '
                                     'pass %d' % (index, tex, slot, other,
                                                  last_read.get(other)))
        self.assertGreater(claimed, 0)

    def assertSlotSharedOnlyWithReleased(self, graph, tex):
        """No other texture sharing `tex`'s slot is live at the pass that writes `tex`.

        Canonical pooling (resources.js:212) hands over a released slot, so a sharer must be
        dead before that write; a sharer whose lifetime starts only after the write is also
        safe (it took the slot from `tex` later).
        """
        allocations, lifetime = self.slots(graph)
        write_at = first_write(graph['passes'])
        for other, slot in allocations.items():
            if other == tex or slot != allocations[tex]:
                continue
            span = lifetime[other]
            self.assertFalse(span[0] <= write_at[tex] <= span[1],
                             'slot %s of %s also holds live %s%s' %
                             (slot, tex, other, tuple(span)))

    # ---- 1. read(o0) self-read versus read(o0) cross-chain -----------------

    def test_same_chain_self_read_writes_only_o0(self):
        graph = self.compile('noise(seed: 1).write(o0)\n'
                             'read(o0).blur().write(o0)\n'
                             'render(o0)\n')
        writes = blits(graph)
        self.assertEqual(sorted(writes), ['global_o0'])
        self.assertEqual(writes['global_o0'], {1, 4})
        blur = [p for p in graph['passes'] if p.get('func') == 'blur']
        self.assertTrue(blur)
        self.assertEqual(blur[0]['inputs']['inputTex'], 'global_o0')
        self.assertEqual(graph['renderSurface'], 'o0')

    def test_cross_chain_read_of_o0_writes_only_o1(self):
        graph = self.compile('noise(seed: 1).write(o0)\n'
                             'read(o0).blur().write(o1)\n'
                             'render(o1)\n')
        writes = blits(graph)
        self.assertEqual(sorted(writes), ['global_o0', 'global_o1'])
        self.assertEqual(writes['global_o0'], {1})
        self.assertEqual(writes['global_o1'], {4})
        self.assertEqual(graph['renderSurface'], 'o1')

    def test_self_read_and_cross_read_differ_only_in_blit_target(self):
        self_graph = self.compile('read(o0).blur().write(o0)\nrender(o0)\n')
        cross_graph = self.compile('read(o0).blur().write(o1)\nrender(o1)\n')
        self.assertEqual(len(self_graph['passes']), len(cross_graph['passes']))
        for a, b in zip(self_graph['passes'], cross_graph['passes']):
            self.assertEqual((a.get('func'), a.get('inputs')), (b.get('func'), b.get('inputs')))
        self.assertEqual(sorted(blits(self_graph)), ['global_o0'])
        self.assertEqual(sorted(blits(cross_graph)), ['global_o1'])

    # ---- 2. named intermediates alongside o0..o7 feedback ------------------

    def test_xyz_and_rgba_intermediates_isolated_from_o0_feedback(self):
        """Non-o named surfaces (xyz0/rgba0) plus an o0 feedback chain in one graph.

        `write(xyz0)`/`read(xyz0)` and `write(rgba0)`/`read(rgba0)` must keep their own
        blits and texIds, and o0's feedback selfTex may only share a slot with a named
        intermediate that is already dead when the history surface is written.
        """
        graph = self.compile('noise(seed: 3).write(xyz0)\n'
                             'noise(seed: 4).write(rgba0)\n'
                             'noise(seed: 5).feedback().write(o0)\n'
                             'read(o0).blendMode(blendTex: read(xyz0)).write(o1)\n'
                             'noise(seed: 6).blur().blendMode(blendTex: read(rgba0)).write(o2)\n'
                             'render(o1)\n')
        writes = blits(graph)
        self.assertEqual(sorted(writes),
                         ['global_o0', 'global_o1', 'global_o2',
                          'global_rgba0', 'global_xyz0'])
        # These are the o-lane outputs: exactly one write pass each, so o0's history read
        # cannot have been folded into o1's or o2's write.
        for surface in ('global_o0', 'global_o1', 'global_o2'):
            self.assertEqual(len(writes[surface]), 1, surface)
        # Each named surface is fed by exactly one producer texId. The xyz/rgba lanes emit
        # two blits per write (same src, pre-existing expander behaviour); they must not
        # differ in source, which would mean one lane clobbering the other.
        for surface in ('global_xyz0', 'global_rgba0'):
            self.assertTrue(writes[surface], surface)
            sources = {(graph['passes'][i].get('inputs') or {}).get('src')
                       for i in writes[surface]}
            self.assertEqual(len(sources), 1, '%s fed by %s' % (surface, sources))
        self.assertNotEqual(
            {(graph['passes'][i].get('inputs') or {}).get('src') for i in writes['global_xyz0']},
            {(graph['passes'][i].get('inputs') or {}).get('src') for i in writes['global_rgba0']})
        blend = [p for p in graph['passes'] if p.get('func') == 'blendMode']
        self.assertEqual([sorted(p['inputs']) for p in blend],
                         [['inputTex', 'tex'], ['inputTex', 'tex']])
        self.assertEqual(sorted(p['inputs'].get('tex') for p in blend),
                         ['global_rgba0', 'global_xyz0'])
        # rgba0 is sampled by exactly one pass, the o2 blend. Its consumer is the blend
        # texture, not a blit source, so the two named lanes stay independent bindings.
        rgba_users = [i for i, p in enumerate(graph['passes'])
                      if 'global_rgba0' in (p.get('inputs') or {}).values()]
        self.assertEqual(len(rgba_users), 1, rgba_users)
        self.assertEqual(graph['passes'][rgba_users[0]].get('func'), 'blendMode')
        self.assertEqual(graph['passes'][rgba_users[0]]['inputs'].get('tex'),
                         'global_rgba0')
        self.assertNotIn('global_rgba0',
                         [t for p in graph['passes'] for t in R._outputs(p)
                          if p.get('func') == 'blur'])
        readers = self_texes(graph)
        self.assertEqual(len(readers), 1)
        _, self_tex, write_at = readers[0]
        allocations, _ = self.slots(graph)
        for named in ('node_0_out', 'node_2_out'):
            self.assertIn(named, allocations)
            # Canonical pooling (resources.js:212) hands the history surface the slot its
            # producer released; that producer must be dead by the history write.
            self.assertSlotSharedOnlyWithReleased(graph, self_tex)
        self.assertSlotReuseIsCanonical(graph)
        self.assertNoWriteHazard(graph)

    def test_named_intermediates_stay_distinct_alongside_feedback(self):
        graph = self.compile(NAMED_PLUS_FEEDBACK)
        writes = blits(graph)
        self.assertEqual(sorted(writes),
                         ['global_o0', 'global_o1', 'global_o2',
                          'global_o3', 'global_o4'])
        for surface, indices in writes.items():
            self.assertEqual(len(indices), 1, surface)
        self.assertEqual(len({next(iter(v)) for v in writes.values()}), 5,
                         'each named surface is written by its own pass')
        # The two labelled chains keep separate element identity (no state merge).
        self.assertEqual(sorted(graph['elementKeys']), ['pa', 'pb'])
        self.assertNotEqual(graph['elementKeys']['pa']['key'],
                            graph['elementKeys']['pb']['key'])
        blend = [p for p in graph['passes'] if p.get('func') == 'blendMode']
        self.assertEqual(len(blend), 1)
        self.assertEqual(blend[0]['inputs'], {'inputTex': 'global_o2', 'tex': 'global_o3'})
        # Distinct virtual texIds per surface chain: no shared producer texture.
        producers = {tex for p in graph['passes'] for tex in R._outputs(p)
                     if not tex.startswith('global_')}
        self.assertEqual(len(producers), 12, sorted(producers))
        self.assertEqual(producers, set(graph['allocations']))
        self.assertSlotReuseIsCanonical(graph)
        self.assertNoWriteHazard(graph)

    def test_named_intermediates_survive_a_feedback_read_of_o0(self):
        graph = self.compile(NAMED_PLUS_FEEDBACK)
        readers = self_texes(graph)
        self.assertEqual(len(readers), 1)
        _, self_tex, write_at = readers[0]
        allocations, lifetime = self.slots(graph)
        self.assertIn(self_tex, allocations)
        start, end = lifetime[self_tex]
        self.assertGreater(write_at, start, 'selfTex is read before it is written (history)')
        live = {t for t, span in lifetime.items()
                if t != self_tex and span[0] <= end and start <= span[1]}
        self.assertTrue(live, 'expected concurrent textures to contest the slot')
        # Canonical pooling (resources.js:212) lets a texture already dead at the pass that
        # first writes `self_tex` hand over its slot; nothing sharing the slot may still be
        # live at that pass.
        self.assertSlotSharedOnlyWithReleased(graph, self_tex)
        self.assertNoWriteHazard(graph)

    # ---- 3. feedback reads never alias other surfaces' output -------------

    def test_two_feedback_chains_never_share_a_live_slot(self):
        graph = self.compile(TWO_FEEDBACK)
        readers = self_texes(graph)
        self.assertEqual([tex for _, tex, _ in readers],
                         ['node_1__selfTex', 'node_4__selfTex'])
        allocations, _ = self.slots(graph)
        for _, tex, _ in readers:
            self.assertIn(tex, allocations)
        # The two chains are live in disjoint pass ranges, so pooling MAY reuse a slot;
        # what must never happen is a pass writing a slot it reads another texture from.
        self.assertSlotReuseIsCanonical(graph)
        self.assertNoWriteHazard(graph)

    def test_o7_history_read_does_not_take_the_o0_chain_slot(self):
        graph = self.compile('noise(seed: 1).write(o7)\n'
                             'read(o7).feedback().write(o0)\n'
                             'render(o0)\n')
        allocations, _ = self.slots(graph)
        self.assertNotEqual(allocations['node_3__selfTex'], allocations['node_0_out'])
        self.assertSlotReuseIsCanonical(graph)
        self.assertNoWriteHazard(graph)

    def test_temporal_aberration_history_ring_rotates_distinct_slots(self):
        """Named 8-tap history intermediates (h1..h8), all read by one pass, keep their texIds.

        Canonical pooling (shaders/src/runtime/resources.js:230-245) releases inputs and
        outputs at their last use, and only strictly later passes may
        reuse a slot. The ring therefore coalesces: at pass i the shift reads `h(N)` for the
        last time and writes `h(N+1)`, so `h(N+1)` takes exactly the slot `h(N)` released at
        that pass. No tap is clobbered while a later pass still needs it.
        """
        graph = self.compile('noise(seed: 1)\n'
                             '  .blur()\n'
                             '  .temporalAberration()\n'
                             '  .write(o0)\nrender(o0)\n')
        ring = sorted(t for t in graph['allocations'] if '__h' in t)
        self.assertEqual(len(ring), 8, ring)
        self.assertEqual(len({graph['allocations'][t] for t in ring}), 1,
                         'the ring shifts in place: every tap reuses one released slot')
        # Each tap is written exactly once, by the pass that shifts the ring by one.
        write_at = first_write(graph['passes'])
        self.assertEqual(len({write_at[t] for t in ring}), 8, write_at)
        for tap in ring:
            readers = [i for i, p in enumerate(graph['passes'])
                       if tap in (p.get('inputs') or {}).values()]
            self.assertTrue(readers, tap)
        self.assertSlotReuseIsCanonical(graph)
        self.assertNoWriteHazard(graph)

    def test_single_feedback_chain_pins_canonical_history_slot(self):
        graph = self.compile('noise(seed: 1, scaleX: 50, scaleY: 50).feedback().write(o0)\n'
                             'render(o0)\n')
        # Canonical allocation (resources.js:212 matches reference/04 §1.2): `node_0_out` is
        # released at pass 1 and `node_1__selfTex` is allocated at pass 2, so the history
        # surface takes that released slot instead of a fresh `phys_2`.
        self.assertEqual(graph['allocations'], {
            'node_0_out': 'phys_0',
            'node_1_out': 'phys_1',
            'node_1__selfTex': 'phys_0',
        })
        self.assertNoWriteHazard(graph)

    def test_routed_graph_corpus_self_tex_keeps_canonical_slot(self):
        """`-7d-cA` (CI job 161795891148) pins the canonical routed-graph allocations."""
        corpus = Path(__file__).resolve().parent / 'corpus' / '-7d-cA.dsl'
        graph = compile_graph(corpus.read_text(), self.registry)
        allocations = graph['allocations']
        self.assertEqual(allocations['node_12__selfTex'], 'phys_1')
        # Output last-use release (resources.js:230-245): `node_12__selfTex` is written at
        # pass 22 and never read again, so it hands phys_1 on and `node_14_out` (pass 23)
        # takes it instead of a fresh phys_2.
        self.assertEqual(allocations['node_14_out'], 'phys_1')
        self.assertEqual(allocations['node_15__bloomTex'], 'phys_2')
        self.assertEqual(allocations['node_16_out'], 'phys_1')
        self.assertEqual(allocations['node_17_out'], 'phys_2')
        self.assertEqual({allocations[t] for t in allocations if '__h' in t}, {'phys_2'})
        self.assertSlotReuseIsCanonical(graph)
        self.assertNoWriteHazard(graph)

    def test_allocate_resources_releases_output_last_use(self):
        """Direct unit check: canonical release frees inputs and outputs at their last use.

        An unread output hands its slot on at its writing pass; an output that is still read
        later keeps it. An in-place read+write at the same pass keeps its own slot, because
        release enqueues `availableAfter = i` and only `< i` is reusable.
        """
        allocations = R.allocate_resources([
            {'outputs': {'color': 'A'}},
            {'inputs': {'inputTex': 'A'}, 'outputs': {'color': 'B'}},
            {'inputs': {'inputTex': 'B'}, 'outputs': {'color': 'C'}},
        ])
        self.assertEqual(allocations, {'A': 'phys_0', 'B': 'phys_1', 'C': 'phys_0'})
        # `tmp` is never read: its writing pass is its last use, so `final` reuses the slot.
        write_only = R.allocate_resources([
            {'outputs': {'color': 'tmp'}},
            {'outputs': {'color': 'final'}},
        ])
        self.assertEqual(write_only, {'tmp': 'phys_0', 'final': 'phys_0'})
        # `X` is read last at pass 1 (in place) and must not alias a *later* texture early.
        in_place = R.allocate_resources([
            {'outputs': {'color': 'X'}},
            {'inputs': {'t': 'X'}, 'outputs': {'color': 'X'}},
            {'outputs': {'color': 'Y'}},
        ])
        self.assertEqual(in_place, {'X': 'phys_0', 'Y': 'phys_0'})

    def test_corpus_self_tex_slot_matches_allocate_resources_directly(self):
        """The compiled fixture's slots come from §1.2 itself, not a compiled-graph quirk."""
        corpus = Path(__file__).resolve().parent / 'corpus' / '-7d-cA.dsl'
        passes = compile_graph(corpus.read_text(), self.registry)['passes']
        direct = R.allocate_resources(passes)
        self.assertEqual(direct['node_12__selfTex'], 'phys_1')
        self.assertEqual(direct['node_14_out'], 'phys_1')
        self.assertEqual(direct, compile_graph(corpus.read_text(),
                                               self.registry)['allocations'])


if __name__ == '__main__':
    unittest.main()
