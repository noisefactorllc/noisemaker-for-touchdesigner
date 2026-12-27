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


if __name__ == '__main__':
    unittest.main()
