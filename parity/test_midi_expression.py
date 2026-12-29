"""Queued MIDI-expression and default-audio-channel contract regressions."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'td'))
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError
from noisemaker.compiler.lang.effect_registry import EffectRegistry
from noisemaker.compiler.lang.lexer import lex
from noisemaker.compiler.lang.parser import parse
from noisemaker.compiler.lang.validator import validate
from noisemaker.runtime.automation import resolve_uniform_value, get_audio_input_requirements


def compile_expression(expression):
    registry = EffectRegistry.load_from_directory()
    source = 'search synth\nsolid(alpha: ' + expression + ').write(o0)\nrender(o0)'
    result = validate(parse(lex(source), registry), registry)
    return result['plans'][0]['chain'][0]['args']['alpha'], result['diagnostics']


class MidiExpressionTests(unittest.TestCase):
    def test_named_modes_compile(self):
        for mode, name in enumerate(('cc', 'cc14', 'nrpn', 'pitchBend', 'pressure', 'polyPressure'), 5):
            with self.subTest(name=name):
                value, diagnostics = compile_expression('midi(2, midiMode.%s, nrpn: 42)' % name)
                self.assertEqual([], diagnostics)
                self.assertEqual(mode, value['mode'])

    def test_zone_and_static_selector_guards(self):
        value, diagnostics = compile_expression('midi(zone: midiZone.upper, members: 3, mode: midiMode.pressure)')
        self.assertEqual([], diagnostics)
        self.assertEqual(1, value['zone'])
        self.assertNotIn('channel', value)
        for expression in ('midi(17, midiMode.cc)', 'midi(1, midiMode.cc14, cc: 32)',
                           'midi(1, midiMode.nrpn)', 'midi(zone: midiZone.lower, members: 0)'):
            with self.subTest(expression=expression):
                value, diagnostics = compile_expression(expression)
                self.assertTrue(value['_invalid'])
                self.assertTrue(diagnostics)

    def test_legacy_midi_note_mode_channels_must_be_static_integers(self):
        modes = ('noteChange', 'gateNote', 'gateVelocity', 'triggerNote', 'velocity')
        for mode in modes:
            for channel in ('0', '17', '1.5', 'true', '"1"', 'osc()'):
                with self.subTest(mode=mode, channel=channel):
                    value, diagnostics = compile_expression(
                        'midi(channel: %s, mode: midiMode.%s)' % (channel, mode)
                    )
                    self.assertTrue(
                        any(d.get('code') in ('S001', 'S002') for d in diagnostics),
                        '%s channel %s should produce a validation diagnostic' % (mode, channel),
                    )
                    self.assertTrue(
                        value.get('_invalid'),
                        '%s channel %s should keep the descriptor inert' % (mode, channel),
                    )
            for channel in (1, 16):
                with self.subTest(mode=mode, channel=channel):
                    value, diagnostics = compile_expression(
                        'midi(channel: %d, mode: midiMode.%s)' % (channel, mode)
                    )
                    self.assertEqual([], diagnostics)
                    self.assertEqual(channel, value.get('channel'))
                    self.assertFalse(value.get('_invalid', False))

    def test_expression_runtime_and_mpe(self):
        channel = dict(key=60, gate=1, cc={1:64}, cc14={1:8193}, nrpn={42:12000},
                       pitchBend=4096, pressure=90, polyPressure={60:80})
        midi = SimpleNamespace(get_channel=lambda number: channel,
                               get_zone_voice=lambda config: dict(key=60, channel=channel))
        expected = (64/127, 8193/16383, 12000/16383, 4096/16383, 90/127, 80/127)
        for mode, raw in enumerate(expected, 5):
            value = dict(type='Midi', channel=2, mode=mode, min=0.2, max=0.8, nrpn=42)
            self.assertAlmostEqual(0.2+raw*0.6, resolve_uniform_value(value, 0, external_state={'midi':midi}))
            value.pop('channel'); value['zone'] = 0
            self.assertAlmostEqual(0.2+raw*0.6, resolve_uniform_value(value, 0, external_state={'midi':midi}))
            value['members'] = 0
            self.assertEqual(0.2, resolve_uniform_value(value, 0, external_state={'midi':midi}))

    def test_compiled_selectors_read_string_keyed_snapshots(self):
        for mode, selector, field, maximum in (('cc', 'cc:31', 'cc', 127),
                                                ('cc14', 'cc:31', 'cc14', 16383),
                                                ('nrpn', 'nrpn:31', 'nrpn', 16383)):
            value, diagnostics = compile_expression('midi(2, midiMode.%s, %s)' % (mode, selector))
            self.assertEqual([], diagnostics)
            state = {'channels': {'2': {field: {'31': maximum}}}}
            self.assertEqual(1, resolve_uniform_value(value, 0, external_state={'midi': state}))

    def test_default_audio_channel_and_requirements(self):
        audio, diagnostics = compile_expression('audio(audioBand.raw, channel: 32)')
        self.assertEqual([], diagnostics)
        state = SimpleNamespace(get_device_channel_state=lambda config: dict(raw=-0.5, rawReady=True))
        self.assertEqual(0.25, resolve_uniform_value(audio, 0, external_state={'audio':state}))
        graph = SimpleNamespace(passes=[SimpleNamespace(uniforms={'alpha':audio}, effect_key='synth.solid')])
        requirements = get_audio_input_requirements(graph, Path(__file__).resolve().parents[1]/'td/noisemaker/effects')
        self.assertFalse(requirements['needsLegacy'])
        self.assertEqual([dict(id=None,name=None,channel=32,needsRaw=True)], requirements['selected'])
        audio, diagnostics = compile_expression('audio(audioBand.raw, channel: 33)')
        self.assertTrue(audio['_invalid'])
        self.assertEqual(0, resolve_uniform_value(audio, 0, external_state={'audio':state}))

    def test_nonfinite_selectors_are_rejected_not_coerced(self):
        # `1 / 0` folds to an infinite double in the parser, so the selector
        # guard (not the lexer) must reject it and mark the descriptor inert.
        for expression in ('midi(2, midiMode.cc, cc: 1 / 0)',
                           'midi(2, midiMode.cc14, cc: 1 / 0)'):
            with self.subTest(expression=expression):
                value, diagnostics = compile_expression(expression)
                self.assertEqual(['S002'], [d['code'] for d in diagnostics])
                self.assertIn('must resolve to a finite number', diagnostics[0]['message'])
                self.assertTrue(value['_invalid'])

    def test_audio_band_and_channel_boundaries(self):
        for band in (0, 4):
            with self.subTest(band=band):
                value, diagnostics = compile_expression('audio(band: %d)' % band)
                self.assertEqual([], diagnostics)
                self.assertEqual(band, value['band'])
                self.assertFalse(value.get('_invalid'))
        for band in ('5', '4.5', 'true', '-1'):
            with self.subTest(band=band):
                value, diagnostics = compile_expression('audio(band: %s)' % band)
                self.assertTrue(value['_invalid'])
                self.assertEqual(['S002'], [d['code'] for d in diagnostics])
                self.assertIn('audio() band must resolve to an integer from 0 to 4',
                              diagnostics[0]['message'])
                self.assertNotIn('band', value)
        for channel in ('0', '33', '-1', '1.5', 'true'):
            with self.subTest(channel=channel):
                value, diagnostics = compile_expression(
                    'audio(audioBand.low, channel: %s)' % channel)
                self.assertTrue(value['_invalid'])
                self.assertEqual(['S002'], [d['code'] for d in diagnostics])
                self.assertIn('audio() channel must be a positive integer from 1 to 32',
                              diagnostics[0]['message'])
                self.assertNotIn('channel', value)
        for channel in (1, 32):
            with self.subTest(channel=channel):
                value, diagnostics = compile_expression(
                    'audio(audioBand.low, channel: %d)' % channel)
                self.assertEqual([], diagnostics)
                self.assertEqual(channel, value['channel'])

    def test_midi_selector_and_channel_boundaries(self):
        cases = (
            ('midi(2, midiMode.cc, cc: 0)', []),
            ('midi(2, midiMode.cc, cc: 127)', []),
            ('midi(2, midiMode.cc14, cc: 31)', []),
            ('midi(2, midiMode.cc14, cc: 32)', ['S002']),
            ('midi(2, midiMode.cc, cc: -1)', ['S002']),
            ('midi(2, midiMode.cc, cc: 128)', ['S002']),
            ('midi(2, midiMode.cc, cc: 1.5)', ['S002']),
            ('midi(2, midiMode.nrpn, nrpn: 0)', []),
            ('midi(2, midiMode.nrpn, nrpn: 16382)', []),
            ('midi(2, midiMode.nrpn, nrpn: 16383)', ['S002']),
            ('midi(2, midiMode.nrpn, nrpn: -1)', ['S002']),
            ('midi(zone: midiZone.upper, members: 1)', []),
            ('midi(zone: midiZone.upper, members: 15)', []),
            ('midi(zone: midiZone.upper, members: 16)', ['S002']),
            ('midi(channel: 1)', []),
            ('midi(channel: 16)', []),
            ('midi(1.5)', ['S002']),
        )
        for expression, codes in cases:
            with self.subTest(expression=expression):
                value, diagnostics = compile_expression(expression)
                self.assertEqual(codes, [d['code'] for d in diagnostics])
                if codes:
                    self.assertTrue(value['_invalid'])

    def test_selector_diagnostics_name_non_integer_boundaries(self):
        cases = (
            ('midi(2, midiMode.cc, cc: 127.5)', ['S002'], 'midi() cc must be an integer'),
            ('midi(2, midiMode.cc, cc: 128)', ['S002'], 'midi() cc must be at most 127 (got 128)'),
            ('midi(2, midiMode.cc, cc: -0.5)', ['S002'], 'midi() cc must be an integer'),
            ('midi(2, midiMode.cc, cc: -1)', ['S002'], 'midi() cc must be at least 0 (got -1)'),
            ('midi(2, midiMode.cc14, cc: 31.5)', ['S002'], 'midi() cc must be an integer'),
            ('midi(2, midiMode.cc14, cc: 32)', ['S002'], 'midi() cc must be at most 31 (got 32)'),
            ('midi(2, midiMode.nrpn, nrpn: 16382.5)', ['S002'],
             'midi() nrpn must be an integer'),
            ('midi(2, midiMode.nrpn, nrpn: 16383)', ['S002'],
             'midi() nrpn must be at most 16382 (got 16383)'),
            ('midi(2, midiMode.cc, cc: "1")', ['S001'], 'String literal not allowed for midi() cc'),
        )
        for expression, codes, message in cases:
            with self.subTest(expression=expression):
                value, diagnostics = compile_expression(expression)
                self.assertEqual(codes, [d['code'] for d in diagnostics])
                self.assertIn(message, diagnostics[0]['message'])
                self.assertTrue(value['_invalid'])
                # A diagnosed descriptor is floored at `min` at runtime even
                # when the carried-over default selector would read hot.
                hot = dict(key=60, gate=1, cc={1: 127}, cc14={1: 16383}, nrpn={1: 16383},
                           velocity=0)
                state = SimpleNamespace(get_channel=lambda number: hot,
                                        get_zone_voice=lambda config: dict(key=60, channel=hot))
                self.assertEqual(0.0, resolve_uniform_value(
                    value, 0, external_state={'midi': state}))

    def test_integral_float_selectors_compile_and_runtime_index(self):
        # `2.0` is an integer to both the validator and the runtime index, so it
        # must neither warn nor silently drop from the descriptor.
        channel = dict(key=60, gate=1, cc={2: 127}, cc14={2: 16383}, nrpn={42: 16383},
                       velocity=0)
        midi_state = SimpleNamespace(get_channel=lambda number: channel,
                                     get_zone_voice=lambda config: dict(key=60, channel=channel))
        for expression, field, value in (('midi(2, midiMode.cc, cc: 2.0)', 'cc', 2.0),
                                         ('midi(2, midiMode.cc14, cc: 2.0)', 'cc', 2.0),
                                         ('midi(2, midiMode.nrpn, nrpn: 42.0)', 'nrpn', 42.0)):
            with self.subTest(expression=expression):
                compiled, diagnostics = compile_expression(expression)
                self.assertEqual([], diagnostics)
                self.assertEqual(value, compiled[field])
                self.assertAlmostEqual(1.0, resolve_uniform_value(
                    compiled, 0, external_state={'midi': midi_state}))

    def test_selector_boundaries_floor_at_runtime(self):
        channel = dict(key=60, gate=1, cc={30: 127, 127: 127}, cc14={31: 16383},
                       nrpn={42: 16383}, velocity=0)
        midi_state = SimpleNamespace(get_channel=lambda number: channel,
                                     get_zone_voice=lambda config: dict(key=60, channel=channel))
        for config in (dict(type='Midi', channel=2, mode=5, cc=128),
                       dict(type='Midi', channel=2, mode=5, cc=-1),
                       dict(type='Midi', channel=2, mode=5, cc=127.5),
                       dict(type='Midi', channel=2, mode=6, cc=32),
                       dict(type='Midi', channel=2, mode=7, nrpn=16383),
                       dict(type='Midi', channel=2, mode=7)):
            with self.subTest(config=config):
                config.update(min=0.2, max=0.8)
                self.assertAlmostEqual(0.2, resolve_uniform_value(
                    config, 0, external_state={'midi': midi_state}))
        self.assertAlmostEqual(0.8, resolve_uniform_value(
            dict(type='Midi', channel=2, mode=5, cc=127, min=0.2, max=0.8),
            0, external_state={'midi': midi_state}))

    def test_band_and_mode_boundaries_after_arithmetic(self):
        for expression, band in (('audio(band: 2 * 2)', 4.0), ('audio(band: 5 - 5)', 0.0),
                                 ('audio(band: (1 + 1) * 2)', 4.0)):
            with self.subTest(expression=expression):
                value, diagnostics = compile_expression(expression)
                self.assertEqual([], diagnostics)
                self.assertEqual(band, value['band'])
                self.assertFalse(value['_invalid'])
        for expression in ('audio(band: 2 + 3)', 'audio(band: 2 * 2 + 1)'):
            with self.subTest(expression=expression):
                value, diagnostics = compile_expression(expression)
                self.assertEqual(['S002'], [d['code'] for d in diagnostics])
                self.assertIn('audio() band must resolve to an integer from 0 to 4',
                              diagnostics[0]['message'])
                self.assertTrue(value['_invalid'])
                self.assertNotIn('band', value)

    def test_nested_descriptor_arguments(self):
        value, diagnostics = compile_expression(
            'midi(2, min: midi(3, min: audio(audioBand.mid)))')
        self.assertEqual([], diagnostics)
        self.assertEqual('Midi', value['min']['type'])
        self.assertEqual('Audio', value['min']['min']['type'])
        self.assertEqual(1, value['min']['min']['band'])
        audio, diagnostics = compile_expression('audio(audioBand.low, min: audio(audioBand.mid))')
        self.assertEqual([], diagnostics)
        self.assertEqual('Audio', audio['min']['type'])
        audio_state = SimpleNamespace(low=0.5, mid=0.4, high=0.0, vol=0.5)
        # The nested audio() spans [0, 1] and reads 0.4 for band `mid`; the
        # outer descriptor then maps low=0.5 across [0.4, 1] to 0.7.
        self.assertAlmostEqual(0.7, resolve_uniform_value(
            audio, 0, external_state={'audio': audio_state}))

    def test_unresolvable_mode_diagnoses_and_keeps_velocity_fallback(self):
        # 2.x contract: an unresolvable `mode` reports S001/S002 and falls back
        # to the velocity default (4), but -- unlike the band, zone, members and
        # nrpn selectors -- it does NOT mark the descriptor inert. The
        # descriptor keeps reading live velocity, so a hot channel still maps
        # through instead of flooring at `min`.
        hot = dict(key=60, gate=1, cc={1: 127}, cc14={1: 16383}, nrpn={1: 16383},
                   velocity=127, pressure=127, pitchBend=16383)
        state = SimpleNamespace(get_channel=lambda number: hot,
                                get_zone_voice=lambda config: dict(key=60, channel=hot))
        cases = (
            ('midi(2, mode: bogus)', ['S002']),
            ('midi(2, mode: 99)', ['S002']),
            ('midi(2, mode: 4.5)', ['S002']),
            ('midi(2, mode: true)', ['S002']),
            ('midi(2, mode: "cc")', ['S001']),
            ('midi(2, 2.5)', ['S002']),
        )
        for expression, codes in cases:
            with self.subTest(expression=expression):
                value, diagnostics = compile_expression(expression)
                self.assertEqual(codes, [d['code'] for d in diagnostics])
                self.assertEqual(4, value['mode'])
                self.assertNotIn('_invalid', value)
                self.assertAlmostEqual(1.0, resolve_uniform_value(
                    value, 0, external_state={'midi': state}))
        # The selectors that DO clear the descriptor keep their inert contract.
        for expression in ('midi(zone: 9, members: 2)', 'audio(band: 9)'):
            with self.subTest(expression=expression):
                value, diagnostics = compile_expression(expression)
                self.assertEqual(['S002'], [d['code'] for d in diagnostics])
                self.assertTrue(value['_invalid'])
                self.assertEqual(0.0, resolve_uniform_value(
                    value, 0, external_state={'midi': state, 'audio': {}}))
        # The documented enum values keep the descriptor live and hot.
        for mode in (0, 10):
            with self.subTest(mode=mode):
                value, diagnostics = compile_expression('midi(2, mode: %d)' % mode)
                self.assertEqual([], diagnostics)
                self.assertFalse(value.get('_invalid', False))

    def test_duplicate_keywords_keep_last_value_and_nested_shadowing(self):
        # Repeated keywords resolve last-wins in source order, and the winner
        # alone decides which selector branches the validator opens.
        value, diagnostics = compile_expression(
            'midi(2, mode: midiMode.cc, mode: midiMode.nrpn, nrpn: 3)')
        self.assertEqual([], diagnostics)
        self.assertEqual(7, value['mode'])
        self.assertEqual(3, value['nrpn'])
        self.assertNotIn('cc', value)
        self.assertFalse(value.get('_invalid', False))
        value, diagnostics = compile_expression(
            'midi(2, mode: midiMode.nrpn, mode: midiMode.cc, cc: 3)')
        self.assertEqual([], diagnostics)
        self.assertEqual(5, value['mode'])
        self.assertNotIn('nrpn', value)
        audio, diagnostics = compile_expression('audio(band: 4, band: 1, min: 0.5)')
        self.assertEqual([], diagnostics)
        self.assertEqual(1, audio['band'])
        self.assertFalse(audio.get('_invalid', False))

    def test_nested_midi_audio_cross_selector_rejection(self):
        # A descriptor is not a number: it cannot select a band or a cc. The
        # failure marks the enclosing descriptor inert, so it floors instead of
        # reading the fallback slot it still carries.
        hot = dict(key=60, gate=1, cc={1: 127}, velocity=1)
        state = SimpleNamespace(get_channel=lambda number: hot,
                                get_zone_voice=lambda config: dict(key=60, channel=hot))
        for expression, code, fragment in (
                ('audio(band: midi(3))', 'S002',
                 'audio() band must resolve to an integer from 0 to 4 (got None)'),
                ('audio(band: audio(audioBand.low))', 'S002',
                 'audio() band must resolve to an integer from 0 to 4 (got None)'),
                ('midi(2, midiMode.cc, cc: audio(audioBand.high))', 'S002',
                 "midi() cc must be a number: '[Audio]'"),
                ('midi(2, midiMode.nrpn, nrpn: midi(3))', 'S002',
                 "midi() nrpn must be a number: '[Midi]'"),
        ):
            with self.subTest(expression=expression):
                value, diagnostics = compile_expression(expression)
                self.assertEqual([code], [d['code'] for d in diagnostics])
                self.assertIn(fragment, diagnostics[0]['message'])
                self.assertTrue(value['_invalid'])
                self.assertEqual(value['min'], resolve_uniform_value(
                    value, 0, external_state={'midi': state, 'audio': {}}))
        # Descriptors never participate in selector arithmetic: that is a parse
        # error, not a validator diagnostic.
        with self.assertRaisesRegex(DslSyntaxError, 'Expected number'):
            compile_expression('midi(2, midiMode.cc, cc: audio(audioBand.low) + 1)')
        # An errored inner audio() band still surfaces as S002 in the outer plan
        # even though the outer descriptor itself is structurally sound.
        outer, diagnostics = compile_expression(
            'audio(audioBand.low, min: audio(band: 9))')
        self.assertEqual(['S002'], [d['code'] for d in diagnostics])
        self.assertIn('must resolve to an integer from 0 to 4',
                      diagnostics[0]['message'])
        self.assertTrue(outer['min']['_invalid'])

    def test_compound_selector_precedence_in_enum_and_integer_slots(self):
        # `*` and `/` bind tighter than `+`/`-`, unary minus folds last, and the
        # folded value is what the range check sees.
        for expression, expected in (
                ('midi(2, midiMode.cc, cc: 1 + 2 * 3 - 4)', 3),
                ('midi(2, midiMode.cc, cc: (1 + 2) * (3 - 1))', 6),
                ('midi(2, midiMode.cc, cc: 2 * 3 / 2)', 3),
                ('midi(2, midiMode.cc, cc: -(-3))', 3),
                ('midi(2, midiMode.cc, cc: 0 - 1 + 2)', 1),
        ):
            with self.subTest(expression=expression):
                value, diagnostics = compile_expression(expression)
                self.assertEqual([], diagnostics)
                self.assertEqual(expected, value['cc'])
        for expression, band in (('audio(band: 4 - 2 * 2)', 0),
                                 ('audio(band: (4 - 2) * 2 / 2)', 2),
                                 ('audio(band: 4 - 4 + 4)', 4)):
            with self.subTest(expression=expression):
                value, diagnostics = compile_expression(expression)
                self.assertEqual([], diagnostics)
                self.assertEqual(band, value['band'])
        # A fractional intermediate is a range diagnostic, never truncated.
        value, diagnostics = compile_expression('audio(band: 5 / 2)')
        self.assertEqual(['S002'], [d['code'] for d in diagnostics])
        self.assertIn('(got 2.5)', diagnostics[0]['message'])
        self.assertTrue(value['_invalid'])
        self.assertNotIn('band', value)

    def test_selector_string_literals_are_rejected_for_every_enum_slot(self):
        # A quoted string in any enum slot is S001 and the slot falls back.
        # mode falls back without clearing the descriptor (velocity default, as
        # in 2.x); zone/members/nrpn/band also mark it inert.
        for expression, field in (
                ('midi(2, mode: "cc")', 'midi() mode'),
                ('midi(zone: "upper", members: 2)', 'midi() zone'),
                ('midi(zone: midiZone.upper, members: "2")', 'midi() members'),
                ('midi(2, midiMode.nrpn, nrpn: "3")', 'midi() nrpn'),
                ('audio(band: "low")', 'audio() band'),
        ):
            with self.subTest(expression=expression):
                value, diagnostics = compile_expression(expression)
                self.assertEqual(['S001'], [d['code'] for d in diagnostics])
                self.assertIn('String literal not allowed for ' + field,
                              diagnostics[0]['message'])
                if field == 'midi() mode':
                    self.assertEqual(4, value['mode'])
                    self.assertNotIn('_invalid', value)
                else:
                    self.assertTrue(value['_invalid'])

    def test_nested_midi_min_feeds_outer_descriptor(self):
        value, diagnostics = compile_expression(
            'midi(2, midiMode.cc, cc: 1, min: midi(3, midiMode.cc, cc: 2, min: 0.25))')
        self.assertEqual([], diagnostics)
        self.assertEqual('Midi', value['min']['type'])
        self.assertEqual(3, value['min']['channel'])
        channel = dict(key=64, gate=0, cc={1: 0, 2: 0}, velocity=0)
        midi_state = SimpleNamespace(
            get_channel=lambda number: channel,
            get_zone_voice=lambda config: dict(key=64, channel=channel))
        # A silent cc 1 on channel 2 floors the outer descriptor at the nested
        # midi()'s own minimum instead of the 0 default.
        self.assertAlmostEqual(0.25, resolve_uniform_value(
            value, 0, external_state={'midi': midi_state}))

    def test_absent_high_resolution_values_floor_instead_of_crashing(self):
        # A channel that reports no pitchBend/pressure/polyPressure entry must
        # floor at `min`, not raise: getattr/dict fallbacks hand back None, so
        # the runtime has to treat a non-numeric reading as the documented
        # resting value (8192 for pitchBend, 0 for the rest).
        sparse = dict(key=60, gate=1, cc={1: 64}, cc14={1: 8193}, nrpn={42: 12000},
                      pitchBend=None, pressure=None, polyPressure={60: None})
        state = SimpleNamespace(get_channel=lambda number: sparse,
                                get_zone_voice=lambda config: dict(key=60, channel=sparse))
        for mode in (9, 10):
            with self.subTest(mode=mode):
                value = dict(type='Midi', channel=2, mode=mode, min=0.2, max=0.8)
                self.assertAlmostEqual(0.2, resolve_uniform_value(
                    value, 0, external_state={'midi': state}))
        # pitchBend rests at its centre (8192), not at `min`, so it maps to just
        # past the midpoint of [0.2, 0.8] instead of raising.
        centre = dict(type='Midi', channel=2, mode=8, min=0.2, max=0.8)
        self.assertAlmostEqual(0.2 + 8192 / 16383 * 0.6, resolve_uniform_value(
            centre, 0, external_state={'midi': state}))
        # An explicit numeric reading still maps through unchanged.
        loud = dict(key=60, gate=1, pitchBend=16383, pressure=127, polyPressure={60: 127})
        loud_state = SimpleNamespace(get_channel=lambda number: loud,
                                     get_zone_voice=lambda config: dict(key=60, channel=loud))
        for mode in (8, 9, 10):
            with self.subTest(mode=mode):
                value = dict(type='Midi', channel=2, mode=mode, min=0.2, max=0.8)
                self.assertAlmostEqual(0.8, resolve_uniform_value(
                    value, 0, external_state={'midi': loud_state}))

    def test_legacy_note_modes_treat_non_numeric_readings_as_rest(self):
        # Modes 0-4 read key/velocity straight from the snapshot, so a channel
        # that reports None, NaN or +/-Inf for an unheld key or a silent
        # velocity must floor at `min` like an absent field: the legacy path
        # may neither raise on None nor pass a non-finite value to the uniform.
        bad = (float('inf'), float('-inf'), float('nan'), None)

        def resolve(mode, channel):
            state = SimpleNamespace(
                get_channel=lambda number: channel,
                get_zone_voice=lambda config: dict(key=60, channel=channel))
            value = dict(type='Midi', channel=2, mode=mode, min=0.2, max=0.8)
            return resolve_uniform_value(value, 0, external_state={'midi': state})

        for mode in (0, 1, 2, 3, 4):
            for reading in bad:
                with self.subTest(mode=mode, reading=reading):
                    self.assertEqual(0.2, resolve(
                        mode, dict(gate=1, key=reading, velocity=reading)))
        # A closed gate, a missing gate field and a missing key field are all
        # rests, not lookups that fall through to the raw snapshot value.
        self.assertEqual(0.2, resolve(2, dict(gate=0, velocity=127)))
        self.assertEqual(0.2, resolve(0, dict(gate=None)))
        self.assertEqual(0.2, resolve(4, dict(key=60)))
        # Finite readings keep the documented raw/127 mapping (reference/04).
        self.assertEqual(0.8, resolve(0, dict(key=127)))
        self.assertEqual(0.8, resolve(2, dict(gate=1, velocity=127)))
        self.assertAlmostEqual(0.2 + 64 / 127 * 0.6, resolve(1, dict(gate=1, key=64)))
        # A finite trigger still falls off towards `min` once decay saturates.
        self.assertEqual(0.2, resolve(4, dict(gate=1, velocity=127, time=-1e9)))


if __name__ == '__main__':
    unittest.main()
