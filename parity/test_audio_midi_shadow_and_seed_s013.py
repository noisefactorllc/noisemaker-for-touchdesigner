"""A same-name `let` never outranks an audio()/midi() enum keyword; random _seed: is S013 (2.x).

Two rules pinned here against the 2.x compiler:

1. A bare identifier in `audio()`'s band slot and in `midi()`'s mode/zone slots resolves to
   the standard enum member of that name ahead of any surrounding `let` of the same name,
   matching reference/02-validator.md §6.11-6.13 (the enum is resolved from the bare
   identifier before symbols are consulted). `let low = 9` must not move `audio(low)` off
   band 0. Every non-member name still goes through ordinary let substitution, and a let
   value outside the member range is S002 with the documented fallback.
   H3 ("symbols > enums") governs the general §6.10 Ident branch and does not apply to
   these three slots; the table's let values are each outside the member's own number so a
   leaked let value cannot pass for the member.
2. `_seed:` takes a literal: any random call there is S013 ("A random call cannot set
   _seed") and fails compilation, at an effect call, at a chain step, at `use(...)`, inside
   a `maybe` body and inside a `part` body. A `let` in the slot is not random, so it is
   S012 (not a whole number) instead -- the two codes stay distinct.

Every shadow expectation is compared with the qualified form so a leaked let value cannot
pass for the member.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang import enums  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

REGISTRY = EffectRegistry.load_from_directory()
STD = enums.std()


def _source(body):
    return 'search synth, filter\n%s\nrender(o0)\n' % body


def _codes(body):
    return [d.get('code') for d in
            validate(parse(lex(_source(body)), REGISTRY), REGISTRY)['diagnostics']]


def _alpha(body):
    """(compiled solid alpha uniform, validator codes) for one statement body."""
    return compile_graph(_source(body), REGISTRY), _codes(body)


def _uniform(body, slot):
    graph, diags = _alpha(body)
    for p in graph['passes']:
        if p.get('func') == 'solid':
            return diags, p['uniforms']['alpha'], p['uniforms']['alpha'].get(slot)
    raise AssertionError('no solid pass in %r' % body)


class AudioMidiShadowTests(unittest.TestCase):
    CASES = [
        # head, member, slot, let value, qualified call, bare call
        ('audioBand', 'low', 'band', 9, 'audio(band: audioBand.low)', 'audio(low)'),
        ('audioBand', 'mid', 'band', 9, 'audio(band: audioBand.mid)', 'audio(mid)'),
        ('audioBand', 'high', 'band', 9, 'audio(band: audioBand.high)', 'audio(high)'),
        ('audioBand', 'vol', 'band', 2, 'audio(band: audioBand.vol)', 'audio(vol)'),
        ('audioBand', 'raw', 'band', 3, 'audio(band: audioBand.raw)', 'audio(raw)'),
        ('midiMode', 'noteChange', 'mode', 5, 'midi(1, mode: midiMode.noteChange)',
         'midi(1, noteChange)'),
        ('midiMode', 'velocity', 'mode', 0, 'midi(1, mode: midiMode.velocity)',
         'midi(1, velocity)'),
        ('midiMode', 'pitchBend', 'mode', 1, 'midi(1, mode: midiMode.pitchBend)',
         'midi(1, pitchBend)'),
        ('midiMode', 'cc', 'mode', 2, 'midi(1, mode: midiMode.cc)', 'midi(1, cc)'),
        ('midiMode', 'polyPressure', 'mode', 3, 'midi(1, mode: midiMode.polyPressure)',
         'midi(1, polyPressure)'),
        ('midiZone', 'upper', 'zone', 0, 'midi(zone: midiZone.upper, members: 3)',
         'midi(zone: upper, members: 3)'),
        ('midiZone', 'lower', 'zone', 1, 'midi(zone: midiZone.lower, members: 3)',
         'midi(zone: lower, members: 3)'),
    ]

    def test_keyword_name_beats_a_same_named_let(self):
        for head, member, slot, let_value, qualified, bare in self.CASES:
            with self.subTest(head=head, member=member):
                expected = STD[head][member]['value']
                self.assertNotEqual(expected, let_value)
                plain = _uniform('solid(alpha: %s).write(o0)' % qualified, slot)
                self.assertEqual([], plain[0])
                self.assertEqual(float(expected), float(plain[2]))
                shadowed = _uniform('let %s = %d\nsolid(alpha: %s).write(o0)'
                                    % (member, let_value, bare), slot)
                self.assertEqual([], shadowed[0], bare)
                self.assertEqual(float(expected), float(shadowed[2]),
                                 'bare %r under `let %s = %d` read the let, not %s.%s (%d)'
                                 % (bare, member, let_value, head, member, expected))

    def test_three_lets_together_keep_all_three_keywords(self):
        diags, alpha, band = _uniform(
            'let low = 9\nlet high = 9\nlet note = 9\n'
            'solid(alpha: audio(high)).write(o0)', 'band')
        self.assertEqual([], diags)
        self.assertEqual(STD['audioBand']['high']['value'], band)

        graph, diags = _alpha('let note = 9\n'
                              'solid(alpha: midi(note, velocity)).write(o0)')
        alpha = graph['passes'][0]['uniforms']['alpha']
        self.assertEqual([], diags)
        self.assertEqual(STD['midiMode']['velocity']['value'], alpha['mode'])
        self.assertEqual(9.0, float(alpha['channel']), 'positional channel lost its let')

    def test_non_member_let_still_supplies_the_slot(self):
        graph, diags = _alpha('let level = 2\nsolid(alpha: audio(level)).write(o0)')
        self.assertEqual([], diags)
        self.assertEqual(2.0, float(graph['passes'][0]['uniforms']['alpha']['band']))

    def test_non_keyword_let_supplies_min_max_sensitivity(self):
        diags, alpha, band = _uniform(
            'let low = 0.25\n'
            'solid(alpha: audio(low, min: low, max: 0.5)).write(o0)', 'band')
        self.assertEqual([], diags)
        self.assertEqual(STD['audioBand']['low']['value'], band)
        self.assertEqual(0.25, alpha['min'])
        self.assertEqual(0.5, alpha['max'])

        graph = compile_graph(_source(
            'let sens = 3\nsolid(alpha: midi(1, velocity, sensitivity: sens)).write(o0)'),
            REGISTRY)
        alpha = graph['passes'][0]['uniforms']['alpha']
        self.assertEqual(STD['midiMode']['velocity']['value'], alpha['mode'])
        self.assertEqual(3, alpha['sensitivity'])

    def test_out_of_range_let_is_S002_and_falls_back(self):
        diags, alpha, band = _uniform(
            'let note = 9\nsolid(alpha: audio(note)).write(o0)', 'band')
        self.assertEqual(['S002'], diags)
        self.assertTrue(alpha['_invalid'], 'an out-of-range band was not marked invalid')
        self.assertIsNone(band, 'band 9 leaked into the audio() uniform')

    def test_out_of_range_let_mode_is_S002_and_falls_back(self):
        # A non-member let is the only way to reach the let here: a member name always wins.
        # Observed 2.x contract: S002 and mode falls back to the velocity default (4);
        # unlike the audio band and the midi zone, this fallback does not set _invalid.
        graph, diags = _alpha(
            'let m = 11\nsolid(alpha: midi(1, mode: m)).write(o0)')
        alpha = graph['passes'][0]['uniforms']['alpha']
        self.assertEqual(['S002'], diags)
        self.assertEqual(STD['midiMode']['velocity']['value'], alpha['mode'])

    def test_out_of_range_let_zone_is_S002_and_falls_back(self):
        graph, diags = _alpha(
            'let z = 3\nsolid(alpha: midi(zone: z, members: 3)).write(o0)')
        alpha = graph['passes'][0]['uniforms']['alpha']
        self.assertEqual(['S002'], diags)
        self.assertTrue(alpha['_invalid'], 'an out-of-range zone was not marked invalid')
        self.assertNotIn('zone', alpha, 'zone 3 leaked into the midi() uniform')


class SeedRandomS013Tests(unittest.TestCase):
    BODIES = [
        'noise(_seed: randInt(1, 5)).write(o0)',
        'noise(_seed: rand(0, 1)).write(o0)',
        'noise(_seed: pick(3, 4)).write(o0)',
        'noise(_seed: chance(0.5)).write(o0)',
        'noise(_seed: randInt(1, 5) + 3).write(o0)',
        'noise(_seed: randInt(1, 5), octaves: 2).write(o0)',
        'noise().invert(_seed: randInt(1, 5)).write(o0)',
        'noise().maybe(1){.blur(_seed: randInt(1, 5))}.write(o0)',
        'part p {.invert()}\nnoise().use(p, _seed: randInt(1, 5)).write(o0)',
        'part p {.invert(_seed: randInt(1, 5))}\nnoise().use(p).write(o0)',
        'let f = noise(_seed: randInt(1, 5))\nf().write(o0)',
    ]

    def test_random_seed_is_S013_everywhere(self):
        for body in self.BODIES:
            with self.subTest(body=body):
                self.assertIn('S013', _codes(body))
                with self.assertRaises(CompileError) as caught:
                    compile_graph(_source(body), REGISTRY)
                self.assertIn('S013',
                              [d['code'] for d in (caught.exception.diagnostics or [])])

    def test_literal_seed_compiles(self):
        for body in ('noise(_seed: 4).write(o0)',
                     'noise().invert(_seed: 3).write(o0)',
                     'part p {.invert()}\nnoise().use(p, _seed: 4).write(o0)'):
            with self.subTest(body=body):
                self.assertEqual([], _codes(body))
                graph = compile_graph(_source(body), REGISTRY)
                self.assertTrue(graph['passes'])

    def test_let_bound_seed_is_S012_not_S013(self):
        body = 'let s = randInt(1, 5)\nnoise(_seed: s).write(o0)'
        codes = _codes(body)
        self.assertIn('S012', codes)
        self.assertNotIn('S013', codes)
        with self.assertRaises(CompileError):
            compile_graph(_source(body), REGISTRY)

    def test_two_random_seeds_report_twice(self):
        body = ('noise().invert(_seed: randInt(1, 5))'
                '.invert(_seed: rand()).write(o0)')
        self.assertEqual(['S013', 'S013'], _codes(body))


if __name__ == '__main__':
    unittest.main()
