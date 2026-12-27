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


if __name__ == '__main__':
    unittest.main()
