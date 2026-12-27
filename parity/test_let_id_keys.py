"""Distinct `_id:` labels inside `let`-bound chains (2.x).

A `let` value that carries an `_id:` label is only safe to reuse when the label
stays unique, so the compiler must (a) keep two differently labelled let-bound
chains on separate state keys and (b) reject a second use of the *same*
let-bound labelled effect with S011. Both directions are pinned here on the
real compiler: feedback history surfaces via `compile_graph`, particle emitter
state via the `pointsEmit` port set, and rejection via `validate` plus
`compile_graph` raising.

`blendMode` lives in the mixer namespace, so the programs search synth, mixer
and filter. Every read is taken from compiler output; no definition text is
inspected.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

SEARCH = 'search synth, mixer, filter\n'
POINTS = 'search synth, mixer, points, filter, render\n'

TWO_FEEDBACK_LETS = (
    'let a = noise().feedback(_id: "hero")\n'
    'let b = noise().feedback(_id: "other")\n'
    'noise().blendMode(blendTex: a).write(o1)\n'
    'noise().blendMode(blendTex: b).write(o2)\n'
    'render(o1)\n'
)

TWO_EMITTER_LETS = (
    'seed 7\n'
    'let a = noise().pointsEmit(_id: "emitA").life().pointsRender()\n'
    'let b = noise().pointsEmit(_id: "emitB").life().pointsRender()\n'
    'noise().blendMode(blendTex: a).write(o0)\n'
    'noise().blendMode(blendTex: b).write(o1)\n'
    'render(o0)\n'
)

PARTICLE = ('global_xyz', 'global_vel', 'global_rgba')


def history(graph, key):
    """(read pass, writeback pass) for one labelled feedback surface."""
    surface = key + '__selfTex'
    readers = [p for p in graph['passes']
               if p.get('func') == 'feedback' and p['inputs'].get('selfTex') == surface]
    assert len(readers) == 1, (key, readers)
    reader = readers[0]
    writers = [p for p in graph['passes']
               if p.get('nodeId') == reader['nodeId'] and p is not reader
               and surface in p['outputs'].values()]
    assert len(writers) == 1, (key, writers)
    return reader, writers[0]


def emitter(graph, suffix):
    emitters = [p for p in graph['passes']
                if p.get('func') == 'pointsEmit' and p.get('progName') == 'init'
                and p['inputs'].get('xyzTex') == 'global_xyz_' + suffix]
    assert len(emitters) == 1, (suffix, emitters)
    return emitters[0]


def codes(source, registry):
    return [d['code'] for d in validate(parse(lex(source), registry), registry)['diagnostics']]


class LetIdKeyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def compile(self, source):
        return compile_graph(source, self.registry)

    def keys_of(self, graph):
        return {name: decl['key'] for name, decl in graph['elementKeys'].items()}

    def test_two_let_labels_keep_two_feedback_histories(self):
        graph = self.compile(SEARCH + TWO_FEEDBACK_LETS)
        self.assertEqual(self.keys_of(graph), {
            'hero': 'id_hero@filter.feedback',
            'other': 'id_other@filter.feedback',
        })
        seen = {}
        for ident, key in (('hero', 'id_hero@filter.feedback'),
                           ('other', 'id_other@filter.feedback')):
            reader, writer = history(graph, key)
            self.assertEqual(graph['elementKeys'][ident]['key'], key)
            self.assertEqual(reader['inputs']['selfTex'], key + '__selfTex')
            self.assertEqual(writer['outputs'], {'fragColor': key + '__selfTex'})
            seen[ident] = (reader, writer)
        hero, other = seen['hero'], seen['other']
        # Distinct surfaces, distinct producing chains, no cross-chain writeback.
        self.assertNotEqual(hero[0]['inputs']['selfTex'], other[0]['inputs']['selfTex'])
        self.assertNotEqual(hero[1]['outputs'], other[1]['outputs'])
        self.assertNotEqual(hero[0]['nodeId'], other[0]['nodeId'])
        # Every history surface is named by a label; none is node-indexed.
        surfaces = {p['inputs']['selfTex'] for p in graph['passes']
                    if p.get('func') == 'feedback' and 'selfTex' in p['inputs']}
        self.assertEqual(surfaces, {'id_hero@filter.feedback__selfTex',
                                    'id_other@filter.feedback__selfTex'})

    def test_two_let_labels_keep_two_emitter_states(self):
        graph = self.compile(POINTS + TWO_EMITTER_LETS)
        self.assertEqual(self.keys_of(graph), {
            'emitA': 'id_emitA@render.pointsEmit',
            'emitB': 'id_emitB@render.pointsEmit',
        })
        for suffix in ('id_emitA@render.pointsEmit', 'id_emitB@render.pointsEmit'):
            emit = emitter(graph, suffix)
            for field, port in (('global_xyz', 'xyzTex'), ('global_vel', 'velTex'),
                                ('global_rgba', 'rgbaTex')):
                self.assertEqual(emit['inputs'][port], field + '_' + suffix)
                self.assertIn(field + '_' + suffix, graph['textures'])
            life = [p for p in graph['passes']
                    if p.get('func') == 'life' and p.get('progName') == 'agent'
                    and p['inputs'].get('xyzTex') == 'global_xyz_' + suffix]
            self.assertEqual(len(life), 1, suffix)
            self.assertEqual(life[0]['inputs']['velTex'], 'global_vel_' + suffix)
            self.assertEqual(life[0]['outputs']['outVel'], 'global_vel_' + suffix)
        particle = {name for name in graph['textures']
                    if name.startswith(PARTICLE)}
        self.assertEqual(particle, {field + '_id_%s@render.pointsEmit' % ident
                                    for ident in ('emitA', 'emitB') for field in PARTICLE})
        self.assertEqual(len(particle), 6)

    def test_let_bound_label_matches_the_flat_spelling(self):
        let_graph = self.compile(SEARCH + 'let a = noise().feedback(_id: "hero")\n'
                                          'noise().blendMode(blendTex: a).write(o1)\n')
        flat_graph = self.compile(SEARCH + 'noise().feedback(_id: "hero").write(o1)\n')
        self.assertEqual(self.keys_of(let_graph), self.keys_of(flat_graph))
        self.assertEqual(self.keys_of(flat_graph), {'hero': 'id_hero@filter.feedback'})
        self.assertEqual(history(let_graph, 'id_hero@filter.feedback')[0]['inputs']['selfTex'],
                         history(flat_graph, 'id_hero@filter.feedback')[0]['inputs']['selfTex'])

    def test_distinct_let_labels_are_not_rejected(self):
        for source in (SEARCH + TWO_FEEDBACK_LETS, POINTS + TWO_EMITTER_LETS):
            self.assertEqual(codes(source, self.registry), [])
        single = SEARCH + 'let a = noise().feedback(_id: "hero")\n' \
                          'noise().blendMode(blendTex: a).write(o1)\n'
        self.assertEqual(codes(single, self.registry), [])

    def test_repeated_let_use_reports_s011(self):
        sources = (
            SEARCH + 'let a = noise().feedback(_id: "hero")\n'
                     'noise().blendMode(blendTex: a).write(o1)\n'
                     'noise().blendMode(blendTex: a).write(o2)\n',
            POINTS + 'let a = noise().pointsEmit(_id: "emit").life().pointsRender()\n'
                     'noise().blendMode(blendTex: a).write(o0)\n'
                     'noise().blendMode(blendTex: a).write(o1)\n',
        )
        for source in sources:
            with self.subTest(source=source.splitlines()[0]):
                found = [(d['code'], d['severity'], d['message'])
                         for d in validate(parse(lex(source), self.registry),
                                           self.registry)['diagnostics']]
                self.assertEqual([code for code, _, _ in found], ['S011'])
                self.assertEqual(found[0][1], 'error')
                self.assertIn('used more than once', found[0][2])
                self.assertIn('_id:', found[0][2])
                with self.assertRaises(CompileError) as caught:
                    self.compile(source)
                self.assertEqual(caught.exception.args[0], 'ERR_COMPILATION_FAILED')
                self.assertEqual([d['code'] for d in caught.exception.diagnostics], ['S011'])

    def test_repeated_use_of_an_unlabelled_let_is_not_s011(self):
        source = SEARCH + 'let a = noise().feedback()\n' \
                          'noise().blendMode(blendTex: a).write(o1)\n' \
                          'noise().blendMode(blendTex: a).write(o2)\n'
        self.assertEqual(codes(source, self.registry), [])
        graph = self.compile(source)
        self.assertIsNone(graph.get('elementKeys'))
        surfaces = [p['inputs']['selfTex'] for p in graph['passes']
                    if p.get('func') == 'feedback' and 'selfTex' in p['inputs']]
        self.assertEqual(len(surfaces), 2)
        self.assertNotEqual(surfaces[0], surfaces[1])


if __name__ == '__main__':
    unittest.main()
