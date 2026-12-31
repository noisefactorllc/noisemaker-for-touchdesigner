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
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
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

    def test_seed_bounds_are_inclusive(self):
        for value in ('0', '4294967295', '0.0', '4096.0'):
            with self.subTest(value=value):
                body = 'noise(_seed: %s).write(o0)' % value
                self.assertEqual([], _codes(body))
                self.assertTrue(compile_graph(_source(body), REGISTRY)['passes'])

    def test_seed_past_the_upper_bound_is_S012_at_every_site(self):
        for body in ('noise(_seed: 4294967296).write(o0)',
                     'noise(_seed: 4294967295).invert(_seed: 4294967296).write(o0)',
                     'noise().maybe(1){.blur(_seed: 4294967296)}.write(o0)',
                     'part p {.invert(_seed: 4294967296)}\nnoise().use(p).write(o0)',
                     'part p {.invert()}\nnoise().use(p, _seed: 4294967296).write(o0)'):
            with self.subTest(body=body):
                self.assertIn('S012', _codes(body))
                with self.assertRaises(CompileError):
                    compile_graph(_source(body), REGISTRY)

    def test_seed_boundary_spellings_agree(self):
        # The same in-range double spelled three ways must reach the same seed; folding
        # at parse time is what keeps `0`, `-0` and `1 - 1` together.
        for group in (('0', '-0', '0.0', '1 - 1'),
                      ('4294967295', '4.294967295e9'),
                      ('2147483648', '2.147483648e9')):
            with self.subTest(group=group):
                seeds = []
                for value in group:
                    body = 'noise(_seed: %s).write(o0)' % value
                    self.assertEqual([], _codes(body), body)
                    seeds.append(compile_graph(_source(body), REGISTRY)
                                 ['passes'][0]['uniforms'].get('seed'))
                self.assertEqual(1, len(set(seeds)), 'seed diverged across %r' % (group,))

    def test_seed_hex_literal_is_rejected_by_the_lexer(self):
        # `0xFF` is a colour literal, not a number, so the seed slot sees P002.
        with self.assertRaises(DslSyntaxError) as caught:
            parse(lex(_source('noise(_seed: 0xFF).write(o0)')), REGISTRY)
        self.assertEqual('P002', caught.exception.diagnostic['code'])

    def test_whole_number_spellings_survive_the_member_range_check(self):
        # A whole number written as a float or in exponent form must pass the same
        # range check as its plain spelling: each spelling of one value has to reach
        # the same slot value, not merely avoid a diagnostic.
        for group in (('1', '1.0', '1e0', '0.1e1'),
                      ('16', '16.0', '1.6e1'),
                      ('32', '32.0', '3.2e1')):
            with self.subTest(group=group):
                values = []
                for value in group:
                    diags, alpha, _ = _uniform(
                        'solid(alpha: audio(band: raw, channel: %s)).write(o0)' % value,
                        'channel')
                    self.assertEqual([], diags, value)
                    self.assertFalse(alpha.get('_invalid', False), value)
                    values.append(float(alpha['channel']))
                self.assertEqual(1, len(set(values)), 'channel diverged across %r' % (group,))
        for value, expected in (('4.0', 'raw'), ('0e0', 'low')):
            with self.subTest(value=value):
                diags, alpha, _ = _uniform(
                    'solid(alpha: audio(band: %s)).write(o0)' % value, 'band')
                self.assertEqual([], diags)
                self.assertEqual(float(STD['audioBand'][expected]['value']),
                                 float(alpha['band']))

    def test_non_member_let_is_S002_even_when_the_value_looks_like_a_member_number(self):
        # A let that is out of range must still be diagnosed; a same-name member wins.
        for body in ('let m = 11\nsolid(alpha: midi(1, mode: m)).write(o0)',
                     'let note = 9\nsolid(alpha: audio(note)).write(o0)'):
            with self.subTest(body=body):
                self.assertEqual(['S002'], _codes(body))

    def test_in_range_let_loses_to_a_same_named_member(self):
        # `let low = 2` is itself a valid band number, yet the member still wins,
        # so a passing test cannot be explained by the let value coinciding.
        graph, diags = _alpha('let low = 2\nsolid(alpha: audio(low)).write(o0)')
        self.assertEqual([], diags)
        self.assertEqual(float(STD['audioBand']['low']['value']),
                         float(graph['passes'][0]['uniforms']['alpha']['band']))

    def test_in_range_non_member_let_still_supplies_the_slot(self):
        # A name that is not a member keeps ordinary let substitution, even nested.
        # `_uniform` locates the solid pass, so a noise pass ahead of it cannot shift the
        # index the value is read from.
        for body in ('let level = 2\nsolid(alpha: audio(level)).write(o0)',
                     'let level = 2\nnoise().maybe(1){.solid(alpha: audio(level))}'
                     '.write(o0)'):
            with self.subTest(body=body):
                diags, _alpha_uniform, band = _uniform(body, 'band')
                self.assertEqual([], diags)
                self.assertEqual(2.0, float(band))

    def test_nested_bodies_keep_the_same_shadow_rule(self):
        # Same rule inside a maybe body and a part body as at the top level.
        for body, slot, expected in (
                ('let low = 9\nnoise().maybe(1){.solid(alpha: audio(low))}.write(o0)',
                 'band', STD['audioBand']['low']['value']),
                ('let cc = 9\nnoise().maybe(1){.solid(alpha: midi(1, cc))}.write(o0)',
                 'mode', STD['midiMode']['cc']['value']),
                ('let velocity = 0\npart p {.solid(alpha: midi(1, velocity))}\n'
                 'noise().use(p).write(o0)', 'mode', STD['midiMode']['velocity']['value'])):
            with self.subTest(body=body):
                diags, alpha, value = _uniform(body, slot)
                self.assertEqual([], diags)
                self.assertEqual(float(expected), float(value))

    def test_audio_and_midi_min_max_are_clamped_without_a_diagnostic(self):
        # min/max are clamp01 slots: a literal outside [0,1] is clamped silently,
        # so the clamp alone must not raise S002 or mark the descriptor invalid.
        for body, slot, expected in (
                ('solid(alpha: audio(band: raw, min: -0.5)).write(o0)', 'min', 0.0),
                ('solid(alpha: audio(band: raw, max: 2)).write(o0)', 'max', 1.0),
                ('solid(alpha: midi(1, velocity, min: 2)).write(o0)', 'min', 1.0),
                ('solid(alpha: midi(1, velocity, max: -1)).write(o0)', 'max', 0.0)):
            with self.subTest(body=body):
                diags, alpha, value = _uniform(body, slot)
                self.assertEqual([], diags)
                self.assertFalse(alpha.get('_invalid', False))
                self.assertEqual(expected, float(value))

    def test_nrpn_bounds_and_members_int_checks(self):
        for value in ('16383', '0.5', 'true'):
            with self.subTest(nrpn=value):
                diags, alpha, _ = _uniform(
                    'solid(alpha: midi(1, mode: nrpn, nrpn: %s)).write(o0)' % value,
                    'nrpn')
                self.assertEqual(['S002'], diags)
                self.assertTrue(alpha['_invalid'])
                self.assertNotIn('nrpn', alpha)
        for nrpn in ('0', '16382'):
            with self.subTest(nrpn=nrpn):
                diags, alpha, _ = _uniform(
                    'solid(alpha: midi(1, mode: nrpn, nrpn: %s)).write(o0)' % nrpn,
                    'nrpn')
                self.assertEqual([], diags)
                self.assertEqual(float(nrpn), float(alpha['nrpn']))

    def test_midi_keyword_only_arguments_stay_keyword_only(self):
        for body in ('solid(alpha: midi(1, voice: 2)).write(o0)',
                     'solid(alpha: midi(zone: upper, members: 3, channel: 2)).write(o0)'):
            with self.subTest(body=body):
                with self.assertRaises(DslSyntaxError) as caught:
                    parse(lex(_source(body)), REGISTRY)
                self.assertEqual('P003', caught.exception.diagnostic['code'])

    def test_non_numeric_seed_is_S012_not_S013(self):
        for value in ('true', '"4"'):
            with self.subTest(value=value):
                codes = _codes('noise(_seed: %s).write(o0)' % value)
                self.assertIn('S012', codes)
                self.assertNotIn('S013', codes)

    def test_mixed_invalid_and_random_seed_chain_keeps_one_code_per_site(self):
        # One invalid-literal site plus one random site in the same chain must not
        # collapse into a single diagnostic or duplicate either code.
        for body, expected in (
                ('noise().invert(_seed: 4294967296).invert(_seed: rand()).write(o0)',
                 [('S012', 23), ('S013', 35)]),
                ('noise().invert(_seed: rand()).invert(_seed: 4294967296).write(o0)',
                 [('S013', 9), ('S012', 45)]),
                ('noise().invert(_seed: randInt(1, 5)).invert(_seed: 4294967296)'
                 '.invert(_seed: chance(0.5)).write(o0)',
                 [('S013', 9), ('S012', 52), ('S013', 64)])):
            with self.subTest(body=body):
                diags = validate(parse(lex(_source(body)), REGISTRY), REGISTRY)['diagnostics']
                self.assertEqual(expected, [(d['code'], d['column']) for d in diags])
                self.assertEqual(['error'] * len(expected),
                                 [d['severity'] for d in diags])
                with self.assertRaises(CompileError) as caught:
                    compile_graph(_source(body), REGISTRY)
                self.assertEqual([code for code, _ in expected],
                                 [d['code'] for d in caught.exception.diagnostics
                                  if d['code'] in ('S012', 'S013')])

    def test_reversed_seed_order_flips_the_diagnostic_order(self):
        # Reversing the two bad sites reverses S012/S013; order tracks source position,
        # not a fixed code ranking, so a sort by code would fail one of these.
        bad_first = _codes('noise().invert(_seed: 4294967296)'
                           '.invert(_seed: rand()).write(o0)')
        bad_second = _codes('noise().invert(_seed: rand())'
                            '.invert(_seed: 4294967296).write(o0)')
        self.assertEqual(['S012', 'S013'], bad_first)
        self.assertEqual(['S013', 'S012'], bad_second)
        self.assertNotEqual(bad_first, bad_second)

    def test_clean_compile_after_a_mixed_seed_chain_failure(self):
        # A rejected chain must not leave validator state behind: the same registry
        # compiles a literal-seed graph straight afterwards with a stable id.
        for body in ('noise().invert(_seed: 4294967296).invert(_seed: rand()).write(o0)',
                     'noise().invert(_seed: rand()).invert(_seed: 4294967296).write(o0)'):
            with self.subTest(body=body):
                with self.assertRaises(CompileError):
                    compile_graph(_source(body), REGISTRY)
                clean = 'noise(_seed: 7).invert(_seed: 9).write(o0)'
                self.assertEqual([], _codes(clean))
                first = compile_graph(_source(clean), REGISTRY)
                second = compile_graph(_source(clean), REGISTRY)
                self.assertTrue(first['passes'])
                self.assertEqual([], [d for d in _codes(clean)])
                # noise + invert + the implicit blit that render(o0) adds.
                self.assertEqual(['noise', 'invert', 'blit'],
                                 [p['func'] for p in first['passes']])
                self.assertEqual(first['passes'], second['passes'])
                self.assertEqual(first['id'], second['id'])

    def test_duplicate_seed_keyword_keeps_only_the_last_slot(self):
        # The parser keeps one _seed slot with last-value-wins, so only the retained
        # (rightmost) value is validated: an invalid or random seed hidden in the
        # shadowed earlier occurrence is never diagnosed.
        cases = (
            ('noise(_seed: 4294967296, _seed: 4).write(o0)', [], 79),
            ('noise(_seed: 4, _seed: 4294967296).write(o0)', ['S012'], None),
            ('noise(_seed: randInt(1, 5), _seed: 4).write(o0)', [], 79),
            ('noise(_seed: 4, _seed: rand()).write(o0)', ['S013'], None),
        )
        for body, expected, seed in cases:
            with self.subTest(body=body):
                self.assertEqual(expected, _codes(body))
                if expected:
                    with self.assertRaises(CompileError):
                        compile_graph(_source(body), REGISTRY)
                else:
                    graph = compile_graph(_source(body), REGISTRY)
                    self.assertEqual(seed, graph['passes'][0]['uniforms']['seed'])

    def test_arithmetic_that_lands_in_range_is_not_rejected(self):
        # Range checking happens after constant folding: `4294967296 % 2` is a plain
        # literal 0 and must compile to the same seed as `0`, while arithmetic that
        # stays out of range is S012 just like the bare overflowing literal.
        folded = 'noise(_seed: 4294967296 % 2).write(o0)'
        self.assertEqual([], _codes(folded))
        folded_seed = compile_graph(_source(folded), REGISTRY)['passes'][0]['uniforms']['seed']
        zero_seed = compile_graph(_source('noise(_seed: 0).write(o0)'), REGISTRY)
        self.assertEqual(zero_seed['passes'][0]['uniforms']['seed'], folded_seed)
        for body in ('noise(_seed: 4294967295 + 1).write(o0)',
                     'noise(_seed: 8589934592 / 2).write(o0)'):
            with self.subTest(body=body):
                self.assertEqual(['S012'], _codes(body))
                with self.assertRaises(CompileError):
                    compile_graph(_source(body), REGISTRY)

    def test_invalid_seed_in_a_part_body_reports_with_the_use_site(self):
        # A part body's seed error is reported at its own declaration column, and the
        # use() site is diagnosed independently, in source order at the chain.
        self.assertEqual([('S013', 3, 9), ('S012', 2, 24)],
                         [(d['code'], d['line'], d['column']) for d in validate(
                             parse(lex(_source('part p {.invert(_seed: 4294967296)}\n'
                                             'noise().use(p, _seed: rand()).write(o0)')),
                             REGISTRY), REGISTRY)['diagnostics']])
        self.assertEqual([('S012', 3, 9), ('S013', 2, 10)],
                         [(d['code'], d['line'], d['column']) for d in validate(
                             parse(lex(_source('part p {.invert(_seed: rand())}\n'
                                             'noise().use(p, _seed: 4294967296).write(o0)')),
                             REGISTRY), REGISTRY)['diagnostics']])
        self.assertEqual(['S012', 'S012'], _codes(
            'part p {.invert(_seed: 4294967296)}\n'
            'noise().use(p, _seed: 4294967296).write(o0)'))


class MidiAudioBoundaryTests(unittest.TestCase):
    def test_audio_band_bounds(self):
        for value, expected in (('0', 0), ('4', 4), ('4.0', 4)):
            with self.subTest(value=value):
                diags, alpha, band = _uniform(
                    'solid(alpha: audio(band: %s)).write(o0)' % value, 'band')
                self.assertEqual([], diags)
                self.assertEqual(float(expected), float(band))
        for value in ('5', '-1', '0.5'):
            with self.subTest(value=value):
                diags, alpha, band = _uniform(
                    'solid(alpha: audio(band: %s)).write(o0)' % value, 'band')
                self.assertEqual(['S002'], diags)
                self.assertTrue(alpha['_invalid'])
                self.assertIsNone(band)

    def test_midi_channel_bounds(self):
        for value, expected in (('1', 1), ('16', 16)):
            with self.subTest(value=value):
                diags, alpha, _ = _uniform(
                    'solid(alpha: midi(%s, velocity)).write(o0)' % value, 'channel')
                self.assertEqual([], diags)
                self.assertEqual(float(expected), float(alpha['channel']))
        diags, alpha, _ = _uniform(
            'solid(alpha: midi(17, velocity)).write(o0)', 'channel')
        self.assertEqual(['S002'], diags)
        self.assertTrue(alpha['_invalid'])
        self.assertEqual(1.0, float(alpha['channel']))

    def test_midi_members_and_cc_bounds(self):
        for members, expected in ((1, 1.0), (15, 15.0)):
            with self.subTest(members=members):
                diags, alpha, _ = _uniform(
                    'solid(alpha: midi(zone: upper, members: %d)).write(o0)' % members,
                    'members')
                self.assertEqual([], diags)
                self.assertEqual(expected, float(alpha['members']))
        for members in ('0', '16'):
            with self.subTest(members=members):
                diags, alpha, _ = _uniform(
                    'solid(alpha: midi(zone: upper, members: %s)).write(o0)' % members,
                    'members')
                self.assertEqual(['S002'], diags)
                self.assertTrue(alpha['_invalid'])
        for cc, code in (('127', 5), ('128', 5), ('31', 6), ('32', 6)):
            with self.subTest(cc=cc, code=code):
                mode_name = 'cc' if code == 5 else 'cc14'
                body = 'solid(alpha: midi(1, mode: %s, cc: %s)).write(o0)' % (mode_name, cc)
                diags, alpha, _ = _uniform(body, 'cc')
                self.assertEqual(float(code), float(alpha['mode']))
                if int(cc) == 127 or int(cc) == 31:
                    self.assertEqual([], diags)
                    self.assertEqual(float(cc), float(alpha['cc']))
                else:
                    self.assertEqual(['S002'], diags)
                    self.assertTrue(alpha['_invalid'])

    def test_audio_channel_bounds(self):
        for channel in ('1', '32'):
            with self.subTest(channel=channel):
                diags, alpha, _ = _uniform(
                    'solid(alpha: audio(band: raw, channel: %s)).write(o0)' % channel,
                    'channel')
                self.assertEqual([], diags)
                self.assertEqual(float(channel), float(alpha['channel']))
        for channel in ('0', '33'):
            with self.subTest(channel=channel):
                diags, alpha, _ = _uniform(
                    'solid(alpha: audio(band: raw, channel: %s)).write(o0)' % channel,
                    'channel')
                self.assertEqual(['S002'], diags)
                self.assertTrue(alpha['_invalid'])
                self.assertNotIn('channel', alpha)
                self.assertEqual(STD['audioBand']['raw']['value'], float(alpha['band']),
                                 'a rejected channel also dropped the valid band')


if __name__ == '__main__':
    unittest.main()
