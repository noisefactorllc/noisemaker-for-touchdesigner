#!/usr/bin/env python3
"""2.x feedback/multi-surface texture isolation in allocate_resources + expansion.

Cross-references reference/04-resources-pipeline.md §1.2/§1.3 (liveness + linear-scan
pooling). The reference rule reuses a free slot whenever it was released strictly before
the current pass; that alone hands a feedback history surface (`node_1__selfTex`, read at
pass i before it is written at pass i+1) a slot still holding another texture's output
written earlier in the same frame. Both are live in the same pass, so the runtime aliases
two textures. These tests pin, on real compiled graphs:

1. `read(o0)` self-read (blur back into o0) versus `read(o0)` cross-chain (blur into o1):
   the expansion differs only in the blit target, and neither writes a third surface.
2. distinct named intermediate surfaces plus `_id`-labelled chain state, living alongside
   o0..o7 feedback, keep separate texIds, separate blits and non-overlapping slots. The DSL
   only names surfaces through the `o|xyz|vel|rgba|vol|geo|mesh` `N` forms (parser P005
   rejects a bare identifier), so the non-o named intermediates tested here are `xyz0` and
   `rgba0`.
3. a feedback read on o0 never takes the pool slot of o1's output or of a named
   intermediate that is live at the same pass.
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

    def assertNoLiveAliasing(self, graph):
        """No two textures on one slot have overlapping lifetimes (the runtime alias bug).

        Also asserts the graph exercises pooling, so the check is not vacuous.
        """
        allocations, lifetime = self.slots(graph)
        self.assertTrue(allocations)
        by_slot = {}
        for tex, slot in allocations.items():
            by_slot.setdefault(slot, []).append(tex)
        self.assertTrue([s for s, texes in by_slot.items() if len(texes) > 1],
                        'expected the pool to reuse at least one slot')
        for slot, texes in by_slot.items():
            for x, first in enumerate(texes):
                for second in texes[x + 1:]:
                    a, b = lifetime[first], lifetime[second]
                    self.assertFalse(
                        a[0] <= b[1] and b[0] <= a[1],
                        'slot %s holds %s%s and %s%s, both live in that pass range'
                        % (slot, first, tuple(a), second, tuple(b)))

    def assertNoPassAliasing(self, graph):
        """No pass may touch two different live textures through one physical slot.

        This is the real binding invariant: the slot set of a pass (its input texIds
        after `_input_aliases`, plus its outputs) must be slot-distinct.
        """
        passes = graph['passes']
        aliases = R._input_aliases(passes)
        allocations = graph['allocations']
        claimed = 0
        for index, p in enumerate(passes):
            texes = {aliases.get(t, t) for t in R._textures(p, 'inputs')} | set(R._outputs(p))
            texes = {t for t in texes if not t.startswith('global_')}
            slots = {}
            for tex in sorted(texes):
                self.assertIn(tex, allocations, 'pass %d texture %s unallocated' % (index, tex))
                slot = allocations[tex]
                self.assertNotIn(slot, slots,
                                 'pass %d maps %s and %s onto %s' % (index, slots.get(slot), tex, slot))
                slots[slot] = tex
                claimed += 1
        self.assertGreater(claimed, 0)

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
        blits and texIds, and o0's feedback selfTex must not land on either of their slots.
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
        _, self_tex, _ = readers[0]
        allocations, lifetime = self.slots(graph)
        for named in ('node_0_out', 'node_2_out'):
            self.assertIn(named, allocations)
            self.assertNotEqual(allocations[named], allocations[self_tex],
                                'o0 selfTex shares a slot with named intermediate %s' % named)
        self.assertNoLiveAliasing(graph)
        self.assertNoPassAliasing(graph)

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
        self.assertNoLiveAliasing(graph)
        self.assertNoPassAliasing(graph)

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
        clashing = sorted(t for t in live if allocations[t] == allocations[self_tex])
        self.assertEqual(clashing, [],
                         'slot %s of %s also holds %s' % (allocations[self_tex], self_tex, clashing))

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
        # what must never happen is two live textures sharing one slot in a pass.
        self.assertNoLiveAliasing(graph)
        self.assertNoPassAliasing(graph)

    def test_o7_history_read_does_not_take_the_o0_chain_slot(self):
        graph = self.compile('noise(seed: 1).write(o7)\n'
                             'read(o7).feedback().write(o0)\n'
                             'render(o0)\n')
        allocations, _ = self.slots(graph)
        self.assertNotEqual(allocations['node_3__selfTex'], allocations['node_0_out'])
        self.assertNoLiveAliasing(graph)

    def test_temporal_aberration_history_ring_gets_one_slot_each(self):
        """Named 8-tap history intermediates (h1..h8) are all read by one pass."""
        graph = self.compile('noise(seed: 1)\n'
                             '  .blur()\n'
                             '  .temporalAberration()\n'
                             '  .write(o0)\nrender(o0)\n')
        ring = sorted(t for t in graph['allocations'] if '__h' in t)
        self.assertEqual(len(ring), 8, ring)
        self.assertEqual(len({graph['allocations'][t] for t in ring}), 8,
                         'eight concurrently-read history textures need eight slots')
        self.assertNoLiveAliasing(graph)
        self.assertNoPassAliasing(graph)

    def test_single_feedback_chain_pins_one_slot_per_live_texture(self):
        graph = self.compile('noise(seed: 1, scaleX: 50, scaleY: 50).feedback().write(o0)\n'
                             'render(o0)\n')
        self.assertEqual(graph['allocations'], {
            'node_0_out': 'phys_0',
            'node_1_out': 'phys_1',
            'node_1__selfTex': 'phys_2',
        })


if __name__ == '__main__':
    unittest.main()
