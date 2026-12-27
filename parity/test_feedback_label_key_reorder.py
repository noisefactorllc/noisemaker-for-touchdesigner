"""Labelled feedback self-texture keys across insertions before the chain (2.x).

A labelled element (`_id: "hero"`) owns its history surface through the label, so
inserting an extra `blur()`/`noise()` output ahead of it must not move or merge
that key. An unlabelled `feedback()` owns nothing but its node index, so the same
insertion is expected to shift its surface. Both labels in one program keep
independent state keys.

`blur()` refuses to start a chain (S005: it needs an upstream input), so the
inserted blur output is spelled `noise().blur().write(o1)`.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

SEARCH = 'search synth, filter\n'
HERO = 'noise().feedback(_id: "hero").write(o1)\n'
OTHER = 'noise().feedback(_id: "other").write(o2)\n'
BARE = 'noise().feedback().write(o2)\n'
# Inserted outputs ahead of the feedback chain, each ending in its own write(o1).
BLUR_OUT = 'noise().blur().write(o1)\n'
NOISE_OUT = 'noise().write(o1)\n'


def history(graph, ident=None):
    """(selfTex surface, writeback surface, nodeId) for a labelled or bare chain.

    `ident=None` selects the single unlabelled feedback chain.
    """
    prefix = 'id_%s@' % ident if ident is not None else None
    readers = []
    for p in graph['passes']:
        if p.get('func') != 'feedback' or 'selfTex' not in p.get('inputs', {}):
            continue
        surface = p['inputs']['selfTex']
        if prefix is not None:
            if not surface.startswith(prefix):
                continue
        elif surface.startswith('id_'):
            continue
        readers.append(p)
    assert len(readers) == 1, (ident, readers)
    reader = readers[0]
    writers = [p for p in graph['passes']
               if p.get('nodeId') == reader['nodeId'] and p is not reader
               and reader['inputs']['selfTex'] in p.get('outputs', {}).values()]
    assert len(writers) == 1, (ident, writers)
    return reader['inputs']['selfTex'], list(writers[0]['outputs'].values())[0], reader['nodeId']


class FeedbackLabelKeyReorderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def compile(self, body):
        return compile_graph(SEARCH + body, self.registry)

    def test_labelled_key_is_pinned_across_inserted_outputs(self):
        base = self.compile(HERO + OTHER)
        expected = {ident: history(base, ident) for ident in ('hero', 'other')}
        for ident in ('hero', 'other'):
            self.assertEqual(expected[ident][0], 'id_%s@filter.feedback__selfTex' % ident)
            self.assertEqual(expected[ident][1], expected[ident][0])
        for label, prefix in (('blur_out', BLUR_OUT), ('noise_out', NOISE_OUT),
                              ('both_out', BLUR_OUT + NOISE_OUT)):
            graph = self.compile(prefix + HERO + OTHER)
            for ident in ('hero', 'other'):
                read, write, node_id = history(graph, ident)
                # Surfaces are pinned to the label; only the pass node index moves.
                self.assertEqual((read, write), expected[ident][:2], (label, ident))
                self.assertNotEqual(node_id, expected[ident][2], (label, ident))
            hero = history(graph, 'hero')[2]
            other = history(graph, 'other')[2]
            self.assertNotEqual(hero, other, label)

    def test_labelled_state_record_holds_its_own_surface(self):
        base = self.compile(HERO + OTHER)['elementKeys']
        self.assertEqual(base['hero']['key'], 'id_hero@filter.feedback')
        self.assertEqual(base['other']['key'], 'id_other@filter.feedback')
        self.assertEqual(base['hero']['state']['_selfTex'], history(
            self.compile(HERO + OTHER), 'hero')[0])
        for prefix in (BLUR_OUT, NOISE_OUT):
            keys = self.compile(prefix + HERO + OTHER)['elementKeys']
            self.assertEqual(sorted(keys), ['hero', 'other'])
            for ident in ('hero', 'other'):
                self.assertEqual(keys[ident]['key'], base[ident]['key'], (prefix, ident))
                self.assertEqual(keys[ident]['state'], base[ident]['state'], (prefix, ident))
                self.assertNotEqual(keys['hero']['state'], keys['other']['state'])

    def test_unlabelled_key_follows_the_node_index(self):
        seen = []
        for prefix in ('', BLUR_OUT, NOISE_OUT, BLUR_OUT + NOISE_OUT):
            read, write, node_id = history(self.compile(prefix + BARE + HERO))
            # Unlabelled history is keyed by node index, not by any label.
            self.assertEqual(read, node_id + '__selfTex', prefix)
            self.assertEqual(write, read, prefix)
            self.assertTrue(read.startswith('node_'), read)
            self.assertNotIn('id_', read)
            seen.append(read)
        self.assertEqual(len(set(seen)), len(seen), seen)
        # The label in the same program is untouched by the shifting bare chain.
        for prefix in (BLUR_OUT, NOISE_OUT):
            self.assertEqual(history(self.compile(prefix + BARE + HERO), 'hero')[0],
                             'id_hero@filter.feedback__selfTex', prefix)

    def test_two_labels_never_collide_with_each_other_or_the_bare_chain(self):
        graph = self.compile(BLUR_OUT + HERO + BARE + OTHER)
        hero = history(graph, 'hero')[0]
        other = history(graph, 'other')[0]
        bare = history(graph)[0]
        self.assertEqual(len({hero, other, bare}), 3)
        self.assertTrue(hero.startswith('id_hero@'))
        self.assertTrue(other.startswith('id_other@'))
        self.assertFalse(bare.startswith('id_'))

    def test_insertion_between_labels_pins_both_keys(self):
        base = self.compile(HERO + OTHER)
        expected = {ident: history(base, ident) for ident in ('hero', 'other')}
        graph = self.compile(HERO + BLUR_OUT + NOISE_OUT + OTHER)
        for ident in ('hero', 'other'):
            read, write, _ = history(graph, ident)
            self.assertEqual((read, write), expected[ident][:2], ident)
        # hero is already first, so only the trailing label moves index.
        hero, other = history(graph, 'hero')[2], history(graph, 'other')[2]
        self.assertNotEqual(other, expected['other'][2])
        self.assertNotEqual(hero, other)
        # A bare chain inserted mid-program still follows its own node index.
        bare = history(self.compile(HERO + BLUR_OUT + BARE))
        self.assertEqual(bare[0], bare[2] + '__selfTex')
        self.assertNotIn('id_', bare[0])

    def test_label_key_does_not_depend_on_being_first_in_the_program(self):
        alone = history(self.compile(HERO), 'hero')[0]
        for prefix in ('', BLUR_OUT, NOISE_OUT):
            self.assertEqual(history(self.compile(prefix + HERO), 'hero')[0], alone, prefix)

    def test_surfaces_are_stable_across_recompilation(self):
        """Reordering is only meaningful if the keys are deterministic."""
        body = BLUR_OUT + HERO + OTHER
        first, second = self.compile(body), self.compile(body)
        self.assertEqual(
            {i: history(first, i)[:2] for i in ('hero', 'other')},
            {i: history(second, i)[:2] for i in ('hero', 'other')})
        self.assertEqual(first['elementKeys'], second['elementKeys'])


if __name__ == '__main__':
    unittest.main()
