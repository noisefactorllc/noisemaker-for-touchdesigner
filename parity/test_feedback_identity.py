"""Feedback history identity through TouchDesigner compilation (2.x)."""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

SEARCH = 'search synth, filter\n'
HERO = 'noise().feedback(_id: "hero").write(o1)\n'
OTHER = 'noise().feedback(_id: "other").write(o2)\n'
SPARE = 'noise().write(o0)\n'


def history_edges(graph, ident):
    """(read surface, writeback surface, read pass node) for one named chain."""
    read = [p for p in graph['passes'] if p.get('func') == 'feedback'
            and p['inputs'].get('selfTex', '').startswith('id_%s@' % ident)]
    assert len(read) == 1, (ident, read)
    r = read[0]
    write = [p for p in graph['passes'] if p.get('nodeId') == r['nodeId']
             and any(v.startswith('id_%s@' % ident) for v in p['outputs'].values())]
    assert len(write) == 1, (ident, write)
    return r['inputs']['selfTex'], list(write[0]['outputs'].values())[0], r['nodeId']


class FeedbackIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def compile(self, body):
        return compile_graph(SEARCH + body, self.registry)

    def test_named_history_survives_output_reordering(self):
        programs = {
            'spare_first': self.compile(SPARE + HERO + OTHER),
            'spare_middle': self.compile(HERO + SPARE + OTHER),
            'spare_last': self.compile(HERO + OTHER + SPARE),
        }
        expected = {}
        for label, graph in programs.items():
            for ident in ('hero', 'other'):
                read, write, _ = history_edges(graph, ident)
                expected.setdefault(ident, (read, write))
                self.assertEqual((read, write), expected[ident], (label, ident))
                # No assertions on physical slots: only the named surface.
                self.assertEqual(read, 'id_%s@filter.feedback__selfTex' % ident)
                self.assertEqual(write, read)
            hero = history_edges(graph, 'hero')
            other = history_edges(graph, 'other')
            # Distinct history resources and distinct producing chains.
            self.assertNotEqual(hero[0], other[0])
            self.assertNotEqual(hero[1], other[1])
            self.assertNotEqual(hero[2], other[2])

    def test_key_reuse_in_one_program_is_reported(self):
        reused = SEARCH + HERO + 'noise().feedback(_id: "hero").write(o2)\n'
        diagnostics = validate(parse(lex(reused), self.registry), self.registry)['diagnostics']
        self.assertIn('S010', [d['code'] for d in diagnostics])
        graph = self.compile(HERO + 'noise().feedback(_id: "hero").write(o2)\n')
        self.assertEqual(list(graph['elementKeys']), ['hero'])
        chained = [p for p in graph['passes'] if 'selfTex' in p.get('inputs', {})]
        self.assertEqual(len(chained), 2)
        for reader in chained:
            source = reader['inputs']['selfTex']
            writers = [p for p in graph['passes'] if p.get('nodeId') == reader['nodeId']
                       and p is not reader and source in p['outputs'].values()]
            # Reuse is flagged (S010), and every writeback targets its own chain's
            # read surface: one writer per reader, no cross-chain destination.
            self.assertEqual(len(writers), 1, reader['id'])
            self.assertEqual(writers[0]['outputs'], {'fragColor': source})
        self.assertNotEqual(chained[0]['inputs']['selfTex'], chained[1]['inputs']['selfTex'])

    def test_reuse_across_different_ops_is_reported(self):
        """S010 does not depend on the effect: a blur may not take a feedback's _id."""
        src = (SEARCH + 'noise().feedback(_id: "hero").write(o1)\n'
               'noise().blur(_id: "hero").write(o2)\n')
        diagnostics = validate(parse(lex(src), self.registry), self.registry)['diagnostics']
        self.assertEqual([d['code'] for d in diagnostics], ['S010'])

    def test_duplicate_diagnostic_points_at_each_later_occurrence(self):
        """Every occurrence after the first is flagged, located on its own `_id: "..."`.

        The reported column is the opening quote of the label, so a fix can be applied
        without re-parsing the chain; the first (owning) element is never flagged.
        """
        src = (SEARCH + 'noise().feedback(_id: "h").write(o1)\n'
               'noise().feedback(_id: "h").write(o2)\n'
               'noise().feedback(_id: "h").write(o3)\n')
        diagnostics = validate(parse(lex(src), self.registry), self.registry)['diagnostics']
        located = [(d['code'], d['line'], d['identifier']) for d in diagnostics]
        self.assertEqual(located, [('S010', 3, 'h'), ('S010', 4, 'h')])
        lines = src.splitlines()
        for d in diagnostics:
            self.assertEqual(lines[d['line'] - 1][d['column'] - 1:d['column'] + 2],
                             '"h"', d)

    def test_gated_duplicate_is_not_reported_and_keeps_the_id(self):
        """`maybe(0)` drops a step before identity is claimed, so no S010 is raised.

        Only the surviving chain names `hero`, and it still owns the shared history
        surface: the gated occurrence must not pre-claim the key.
        """
        body = ('noise().maybe(0){.feedback(_id: "hero")}'
                '.feedback(_id: "hero").write(o0)\n')
        src = SEARCH + body
        diagnostics = validate(parse(lex(src), self.registry), self.registry)['diagnostics']
        self.assertNotIn('S010', [d['code'] for d in diagnostics])
        graph = self.compile(body)
        self.assertEqual(list(graph['elementKeys']), ['hero'])
        self.assertEqual(graph['elementKeys']['hero']['key'], 'id_hero@filter.feedback')
        self.assertEqual(sorted(t for t in graph['textures'] if '__selfTex' in t),
                         ['id_hero@filter.feedback__selfTex'])


if __name__ == '__main__':
    unittest.main()
