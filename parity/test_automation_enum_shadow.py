"""Bare audio/midi enum names shadowed by a same-name let stay the enum (2.x).

The reference engine resolves a bare identifier in `audio()`'s band slot and in
`midi()`'s mode and zone slots to the standard enum member of that name, ahead
of any surrounding `let` with the same name.  This is the rule the engine
already applies to `osc()`'s kind (b80b75d3 pins the oscillator kinds only).

`let raw = 2` must not turn `audio(raw)` into band 2; the member `audioBand.raw`
is 4.  Every expectation is read from the pinned standard enum tree, and the
same qualified form is compiled alongside the shadowed form so a leak of the
let value cannot pass for the member.  A `let` whose name is not a member of
the bound head still supplies its value.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang import enums  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

REGISTRY = EffectRegistry.load_from_directory()
STD = enums.std()


def _source(body):
    return 'search synth\n%s\nrender(o0)\n' % body


def _alpha(body):
    """Compiled graph uniform for solid(alpha: ...) plus the diagnostics."""
    graph = compile_graph(_source(body), REGISTRY)
    validated = validate(parse(lex(_source(body)), REGISTRY), REGISTRY)
    for p in graph['passes']:
        if p.get('func') == 'solid':
            return (p['uniforms']['alpha'],
                    [d.get('code') for d in validated['diagnostics']])
    raise AssertionError('no solid pass in %r' % body)


def _number(value):
    """Enum slots compare as numbers whether the compiler kept int or float."""
    return float(value)


class AutomationEnumShadowTests(unittest.TestCase):
    CASES = [
        # descriptor, head, slot, member, let value, qualified call, bare call
        ('audio', 'audioBand', 'band', 'raw', 2,
         'audio(band: audioBand.raw)', 'audio(raw)'),
        ('audio', 'audioBand', 'band', 'vol', 0,
         'audio(band: audioBand.vol)', 'audio(vol)'),
        ('midi', 'midiMode', 'mode', 'velocity', 0,
         'midi(1, mode: midiMode.velocity)', 'midi(1, velocity)'),
        ('midi', 'midiMode', 'mode', 'pitchBend', 1,
         'midi(1, mode: midiMode.pitchBend)', 'midi(1, pitchBend)'),
        ('midi', 'midiZone', 'zone', 'upper', 0,
         'midi(zone: midiZone.upper, members: 3)',
         'midi(zone: upper, members: 3)'),
    ]

    def test_bare_enum_names_beat_a_same_named_let(self):
        for descriptor, head, slot, member, let_value, qualified, bare in self.CASES:
            with self.subTest(head=head, member=member):
                expected = STD[head][member]['value']
                # A let of this value would be a different, plausible number.
                self.assertNotEqual(expected, let_value)

                plain, plain_diags = _alpha('solid(alpha: %s).write(o0)' % qualified)
                self.assertEqual([], plain_diags)
                self.assertEqual(expected, _number(plain[slot]),
                                 'the qualified form lost its enum number')

                shadowed_body = 'let %s = %d\nsolid(alpha: %s).write(o0)' % (
                    member, let_value, bare)
                shadowed, shadowed_diags = _alpha(shadowed_body)
                self.assertEqual([], shadowed_diags)
                self.assertEqual(expected, _number(shadowed[slot]),
                                 'bare %s under `let %s = %d` read the let '
                                 'instead of %s.%s (%d)'
                                 % (member, member, let_value, head, member, expected))

    QUALIFIED = [
        # head, member, slot, call (companion args as the parser requires them)
        ('audioBand', 'low', 'band', 'audio(band: audioBand.low)'),
        ('audioBand', 'raw', 'band', 'audio(band: audioBand.raw)'),
        ('midiMode', 'noteChange', 'mode', 'midi(1, mode: midiMode.noteChange)'),
        ('midiMode', 'cc14', 'mode', 'midi(1, mode: midiMode.cc14, cc: 20)'),
        ('midiMode', 'polyPressure', 'mode',
         'midi(1, mode: midiMode.polyPressure)'),
        ('midiMode', 'pressure', 'mode', 'midi(1, mode: midiMode.pressure)'),
        ('midiZone', 'lower', 'zone', 'midi(zone: midiZone.lower, members: 3)'),
    ]

    def test_qualified_forms_keep_their_pinned_numbers(self):
        for head, member, slot, call in self.QUALIFIED:
            with self.subTest(head=head, member=member):
                expected = STD[head][member]['value']
                value, diagnostics = _alpha('solid(alpha: %s).write(o0)' % call)
                self.assertEqual([], diagnostics, call)
                self.assertEqual(expected, _number(value[slot]))

    def test_non_member_let_still_supplies_an_audio_bound(self):
        # `level` is not an audioBand member, so the let is the only reading.
        value, diagnostics = _alpha(
            'let level = 0.25\n'
            'solid(alpha: audio(band: audioBand.low, min: level, max: 0.75)).write(o0)')
        self.assertEqual([], diagnostics)
        self.assertEqual(STD['audioBand']['low']['value'], value['band'])
        self.assertEqual(0.25, value['min'])
        self.assertEqual(0.75, value['max'])
        self.assertFalse(value['_invalid'])

    def test_non_member_let_still_supplies_a_midi_bound(self):
        value, diagnostics = _alpha(
            'let sensitivity = 3\n'
            'solid(alpha: midi(channel: 2, mode: midiMode.velocity, '
            'sensitivity: sensitivity)).write(o0)')
        self.assertEqual([], diagnostics)
        self.assertEqual(STD['midiMode']['velocity']['value'], value['mode'])
        self.assertEqual(2, value['channel'])
        self.assertEqual(3, value['sensitivity'])

    # --- boundaries ----------------------------------------------------
    #
    # Each case below pins a branch the sampled cases above do not reach: a
    # member reached through another head, a slot fed by a value the slot
    # then rejects, a same-name let that also feeds a numeric bound, and a
    # nested descriptor that has to reach the same verdict on its own.

    def test_member_of_another_head_is_rejected_by_the_slot_range(self):
        # A member path resolves by number, so `midiMode.polyPressure` is 10
        # while `audioBand` only spans 0..4.  A same-named let must not
        # rescue the out-of-range member.
        for member, call in [
            ('polyPressure', 'audio(band: midiMode.polyPressure)'),
            ('cc', 'audio(band: midiMode.cc)'),
            ('raw', 'midi(zone: audioBand.raw, members: 3)'),
        ]:
            with self.subTest(call=call):
                validated = validate(parse(lex(_source(
                    'solid(alpha: %s).write(o0)' % call)), REGISTRY), REGISTRY)
                self.assertEqual(['S002'],
                                 [d.get('code') for d in validated['diagnostics']])

                validated = validate(parse(lex(_source(
                    'let %s = 0\nsolid(alpha: %s).write(o0)' % (member, call))),
                    REGISTRY), REGISTRY)
                self.assertEqual(['S002'],
                                 [d.get('code') for d in validated['diagnostics']])

    def test_member_of_another_head_inside_the_slot_range_is_accepted(self):
        # The number decides, not the head name: `midiZone.upper` is 1, which
        # the band slot accepts, and the same-named let still loses.
        value, diagnostics = _alpha(
            'let raw = 2\nsolid(alpha: audio(band: midiZone.upper)).write(o0)')
        self.assertEqual([], diagnostics)
        self.assertEqual(STD['midiZone']['upper']['value'], _number(value['band']))

        value, diagnostics = _alpha(
            'let upper = 0\n'
            'solid(alpha: midi(zone: audioBand.mid, members: 3)).write(o0)')
        self.assertEqual([], diagnostics)
        self.assertEqual(STD['audioBand']['mid']['value'], _number(value['zone']))

    def test_string_literal_slot_is_an_error_even_under_a_same_named_let(self):
        # The enum branch never accepts a string, so the shadow rule must not
        # turn `audio(band: "raw")` into the member.
        for body in [
            'solid(alpha: audio(band: "raw")).write(o0)',
            'solid(alpha: midi(zone: "upper", members: 3)).write(o0)',
        ]:
            with self.subTest(body=body):
                validated = validate(parse(lex(_source(body)), REGISTRY), REGISTRY)
                self.assertEqual(['S001'],
                                 [d.get('code') for d in validated['diagnostics']])

    def test_same_name_let_still_feeds_a_numeric_bound_in_the_same_call(self):
        # `band` reads the member and `min` reads the let: one identifier,
        # two slots, two answers, in a single call.
        value, diagnostics = _alpha(
            'let raw = 0.25\n'
            'solid(alpha: audio(band: raw, min: raw)).write(o0)')
        self.assertEqual([], diagnostics)
        self.assertEqual(STD['audioBand']['raw']['value'], _number(value['band']))
        self.assertEqual(0.25, value['min'])

        # The out-of-range let is not what `band` read, so no S002.
        value, diagnostics = _alpha('let raw = 9\nsolid(alpha: audio(raw)).write(o0)')
        self.assertEqual([], diagnostics)
        self.assertEqual(STD['audioBand']['raw']['value'], _number(value['band']))

    def test_nested_descriptor_reaches_the_same_verdict_as_the_outer_slot(self):
        # The nested descriptor compiles under the same rule, so a shadowed
        # slot has to survive one level down.
        value, diagnostics = _alpha(
            'let raw = 2\n'
            'solid(alpha: audio(band: raw, min: audio(raw))).write(o0)')
        self.assertEqual([], diagnostics)
        self.assertEqual(STD['audioBand']['raw']['value'], _number(value['band']))
        inner = value['min']
        self.assertEqual('Audio', inner['type'])
        self.assertEqual(STD['audioBand']['raw']['value'], _number(inner['band']))

        value, diagnostics = _alpha(
            'let upper = 0\n'
            'solid(alpha: midi(zone: upper, members: 3, '
            'min: midi(zone: upper, members: 3))).write(o0)')
        self.assertEqual([], diagnostics)
        self.assertEqual(STD['midiZone']['upper']['value'], _number(value['zone']))
        self.assertEqual(STD['midiZone']['upper']['value'],
                         _number(value['min']['zone']))

    def test_let_typed_bool_or_string_of_a_member_name_still_loses(self):
        # The shadow rule keys on the identifier, not on the let's type.
        for body, slot in [
            ('let raw = true\nsolid(alpha: audio(raw)).write(o0)',
             'band'),
            ('let raw = 2.5\nsolid(alpha: audio(raw)).write(o0)',
             'band'),
            ('let raw = "high"\nsolid(alpha: audio(raw)).write(o0)',
             'band'),
            ('let upper = false\n'
             'solid(alpha: midi(zone: upper, members: 3)).write(o0)',
             'zone'),
        ]:
            with self.subTest(body=body):
                member = 'upper' if slot == 'zone' else 'raw'
                head = 'midiZone' if slot == 'zone' else 'audioBand'
                value, diagnostics = _alpha(body)
                self.assertEqual([], diagnostics)
                self.assertEqual(STD[head][member]['value'], _number(value[slot]))

    def test_shadow_applies_through_parentheses_and_a_let_held_descriptor(self):
        # A wrapping parenthesised expression keeps the slot an `Ident`, and
        # holding the descriptor in a let changes nothing.
        expected = STD['audioBand']['raw']['value']
        for body in [
            'let raw = 2\nsolid(alpha: audio((raw))).write(o0)',
            'let raw = 2\nlet a = audio((raw))\nsolid(alpha: a).write(o0)',
        ]:
            with self.subTest(body=body):
                value, diagnostics = _alpha(body)
                self.assertEqual([], diagnostics)
                self.assertEqual(expected, _number(value['band']))

    def test_range_check_follows_the_slot_head_not_the_let(self):
        # A non-member let is an ordinary number and is range checked against
        # the slot's own head: 4 is a valid band but not a valid zone.
        value, diagnostics = _alpha(
            'let level = 4\nsolid(alpha: audio(level)).write(o0)')
        self.assertEqual([], diagnostics)
        self.assertEqual(4, _number(value['band']))

        validated = validate(parse(lex(_source(
            'let level = 4\nsolid(alpha: midi(zone: level, members: 3)).write(o0)')),
            REGISTRY), REGISTRY)
        self.assertEqual(['S002'],
                         [d.get('code') for d in validated['diagnostics']])

        validated = validate(parse(lex(_source(
            'let level = 5\nsolid(alpha: audio(level)).write(o0)')), REGISTRY), REGISTRY)
        self.assertEqual(['S002'],
                         [d.get('code') for d in validated['diagnostics']])

if __name__ == '__main__':
    unittest.main()
