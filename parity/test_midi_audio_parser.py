#!/usr/bin/env python3
"""App-free regressions for MIDI/audio selector syntax mirrored from upstream."""

import sys
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "td"))

from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.enums import std  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402


def parse_expr(source):
    program = parse(lex("search synth\nlet input = " + source + "\n"), EffectRegistry())
    return program["vars"][0]["expr"]


class MidiAudioParserTests(unittest.TestCase):
    def test_midi_mixed_arguments_are_dense_and_preserve_identity(self):
        midi = parse_expr(
            'midi(channel: 2, midiMode.triggerNote, 0.25, 0.75, 0.5, '
            'name: "Controller", id: "port-a")'
        )

        self.assertEqual(midi["mode"]["path"], ["midiMode", "triggerNote"])
        self.assertEqual(midi["min"]["value"], 0.25)
        self.assertEqual(midi["max"]["value"], 0.75)
        self.assertEqual(midi["sensitivity"]["value"], 0.5)
        self.assertEqual(midi["name"]["value"], "Controller")
        self.assertEqual(midi["id"]["value"], "port-a")

    def test_audio_mixed_arguments_are_dense_and_preserve_selector(self):
        audio = parse_expr(
            'audio(band: audioBand.raw, 0.25, 0.75, channel: 2, '
            'name: "Interface", id: "device-b")'
        )

        self.assertEqual(audio["band"]["path"], ["audioBand", "raw"])
        self.assertEqual(audio["min"]["value"], 0.25)
        self.assertEqual(audio["max"]["value"], 0.75)
        self.assertEqual(audio["channel"]["value"], 2)
        self.assertEqual(audio["name"]["value"], "Interface")
        self.assertEqual(audio["id"]["value"], "device-b")

    def test_selector_invariants_reject_invalid_calls(self):
        invalid = (
            'midi(1, id: "port-a")',
            'midi(1, midiMode.velocity, 0, 1, 1, "Controller")',
            'midi(1, bogus: 1)',
            'midi(1, name: Controller)',
            'midi(1, name: "")',
            'audio(audioBand.low, name: "Interface")',
            'audio(audioBand.low, id: "device-b")',
            'audio(audioBand.low, 0, 1, 2)',
            'audio(audioBand.low, bogus: 1)',
            'audio(audioBand.low, channel: 1, name: Interface)',
            'audio(audioBand.low, channel: 1, name: "")',
        )

        for source in invalid:
            with self.subTest(source=source), self.assertRaises(DslSyntaxError):
                parse_expr(source)

    def test_unknown_keyword_diagnostic_uses_source_order(self):
        cases = (
            (
                'midi(1, zzz: 1, aaa: 2)',
                "midi() unknown parameter 'zzz' at line 2 col 13. Valid: "
                "channel, mode, min, max, sensitivity, name, id, cc, nrpn, zone, members",
            ),
            (
                'audio(audioBand.low, zzz: 1, aaa: 2)',
                "audio() unknown parameter 'zzz' at line 2 col 13. Valid: "
                "band, min, max, channel, name, id",
            ),
        )

        for source, expected in cases:
            with self.subTest(source=source), self.assertRaisesRegex(
                DslSyntaxError, "^" + expected.replace("(", r"\(").replace(")", r"\)") + "$"
            ):
                parse_expr(source)

    def test_audio_raw_enum_is_four(self):
        self.assertEqual(std()["audioBand"]["raw"]["value"], 4)

    def test_duplicate_and_positional_keyword_binding_order(self):
        # A keyword keeps its own slot and wins over a positional aimed at it;
        # the positionals still fill the remaining slots densely.
        midi = parse_expr('midi(2, midiMode.cc, 0.2, 0.8, min: 0.9)')
        self.assertEqual(midi["min"]["value"], 0.9)
        self.assertEqual(midi["max"]["value"], 0.2)
        self.assertEqual(midi["sensitivity"]["value"], 0.8)
        self.assertEqual(midi["channel"]["value"], 2)
        # Duplicate keywords keep the documented last-wins shape.
        midi = parse_expr('midi(2, min: 0.3, min: 0.7)')
        self.assertEqual(midi["min"]["value"], 0.7)
        audio = parse_expr('audio(audioBand.low, 0.1, max: 0.6, max: 0.4)')
        self.assertEqual(audio["min"]["value"], 0.1)
        self.assertEqual(audio["max"]["value"], 0.4)

    def test_overflowing_positionals_are_rejected_as_keyword_only(self):
        cases = (
            ('midi(2, 0.3, 0.4, 0.5, 0.6, 0.7)',
             "midi() name, id, cc, nrpn, zone and members are keyword-only at line 2 col 13"),
            ('audio(audioBand.low, 0.1, 0.2, 0.3, 0.4)',
             "audio() channel, name and id are keyword-only at line 2 col 13"),
        )
        for source, expected in cases:
            with self.subTest(source=source), self.assertRaisesRegex(
                DslSyntaxError,
                "^" + expected.replace("(", r"\(").replace(")", r"\)") + "$",
            ):
                parse_expr(source)

    def test_selector_arithmetic_is_folded_with_multiplication_precedence(self):
        midi = parse_expr('midi(2, midiMode.cc, cc: 1 + 2 * 3)')
        self.assertEqual(midi["cc"]["value"], 7)
        audio = parse_expr('audio(audioBand.low, min: 0.25 * 2 + 0.5)')
        self.assertEqual(audio["min"]["value"], 1.0)

    def test_keyword_slot_shift_consumes_positional_while_filled(self):
        # A keyword occupying an earlier slot does not free that slot: the
        # positional stream keeps advancing. In audio() the `band:` keyword wins
        # and the leading positional slides into `min`.
        audio = parse_expr('audio(audioBand.low, 0.1, band: audioBand.high)')
        self.assertEqual(audio["band"]["path"], ["audioBand", "high"])
        self.assertEqual(audio["min"]["path"], ["audioBand", "low"])
        self.assertEqual(audio["max"]["value"], 0.1)
        # In midi() the `min:` keyword wins and the trailing positional lands in
        # `max`, never in `sensitivity`.
        midi = parse_expr('midi(2, midiMode.cc, 0.2, min: 0.9)')
        self.assertEqual(midi["min"]["value"], 0.9)
        self.assertEqual(midi["max"]["value"], 0.2)
        self.assertEqual(midi["sensitivity"]["value"], 1)
        self.assertEqual(midi["channel"]["value"], 2)

    def test_duplicate_keyword_last_wins_and_keyword_source_position(self):
        # Repeating a keyword keeps the last value; the positional stream then
        # fills the remaining slots in order and the keyword LHS is the mode.
        midi = parse_expr('midi(2, channel: 3, min: 0.4, min: 0.6, 0.5)')
        self.assertEqual(midi["channel"]["value"], 3)
        self.assertEqual(midi["min"]["value"], 0.6)
        self.assertEqual(midi["max"]["value"], 0.5)
        self.assertEqual(midi["sensitivity"]["value"], 1)
        self.assertEqual(midi["mode"]["value"], 2)
        audio = parse_expr('audio(band: audioBand.mid, min: 0.2, 0.3)')
        self.assertEqual(audio["band"]["path"], ["audioBand", "mid"])
        self.assertEqual(audio["min"]["value"], 0.2)
        self.assertEqual(audio["max"]["value"], 0.3)

    def test_compound_selector_arithmetic_precedence_and_grouping(self):
        cases = (
            ('midi(2, midiMode.cc, cc: 2 * 3 + 1)', 7),
            ('midi(2, midiMode.cc, cc: 1 + 2 * 3)', 7),
            ('midi(2, midiMode.cc, cc: (1 + 2) * 3)', 9),
            ('midi(2, midiMode.cc, cc: 10 - 2 - 3)', 5),
        )
        for source, expected in cases:
            with self.subTest(source=source):
                self.assertEqual(parse_expr(source)["cc"]["value"], expected)
        audio = parse_expr('audio(audioBand.low, min: 1 - 0.25 * 2)')
        self.assertEqual(audio["min"]["value"], 0.5)

    def test_positional_and_keyword_conflicts_resolve_to_the_keyword(self):
        # A positional in an earlier slot never displaces a keyword in the same
        # slot; the keyword wins and the positional stream still advances.
        midi = parse_expr('midi(2, midiMode.cc, 0.5, max: 0.9)')
        self.assertEqual(midi["max"]["value"], 0.9)
        self.assertEqual(midi["min"]["value"], 0.5)
        self.assertEqual(midi["sensitivity"]["value"], 1)
        midi = parse_expr('midi(channel: 7, midiMode.noteChange, 0.25)')
        self.assertEqual(midi["channel"]["value"], 7)
        self.assertEqual(midi["mode"]["path"], ["midiMode", "noteChange"])
        self.assertEqual(midi["min"]["value"], 0.25)
        audio = parse_expr('audio(0.5, min: 0.75)')
        self.assertEqual(audio["band"]["value"], 0.5)
        self.assertEqual(audio["min"]["value"], 0.75)
        self.assertEqual(audio["max"]["value"], 1)

    def test_bare_identifier_positional_binds_to_the_mode_slot(self):
        # The `mode` slot is a plain positional: an identifier (not only a
        # midiMode.member path) lands there, and a `channel:` keyword in front
        # of it must not shift the positional stream.
        midi = parse_expr('midi(2, 2)')
        self.assertEqual(midi["channel"]["value"], 2)
        self.assertEqual(midi["mode"]["value"], 2)
        self.assertEqual(midi["min"]["value"], 0)
        self.assertEqual(midi["max"]["value"], 1)
        self.assertEqual(midi["sensitivity"]["value"], 1)
        midi = parse_expr('midi(2, channel: 3)')
        self.assertEqual(midi["channel"]["value"], 3)
        self.assertEqual(midi["mode"]["value"], 2)
        # A leading keyword still consumes nothing from the positional stream, so
        # the single positional stays in `mode` and `channel` keeps its keyword.
        midi = parse_expr('midi(channel: 2, 3)')
        self.assertEqual(midi["channel"]["value"], 2)
        self.assertEqual(midi["mode"]["value"], 3)
        self.assertEqual(midi["min"]["value"], 0)

    def test_repeated_keyword_mode_is_last_wins_and_displaces_positional(self):
        midi = parse_expr('midi(2, midiMode.cc, mode: midiMode.nrpn)')
        self.assertEqual(midi["mode"]["path"], ["midiMode", "nrpn"])
        self.assertEqual(midi["channel"]["value"], 2)
        midi = parse_expr('midi(2, mode: midiMode.cc, midiMode.nrpn)')
        self.assertEqual(midi["mode"]["path"], ["midiMode", "cc"])
        self.assertEqual(midi["min"]["path"], ["midiMode", "nrpn"])
        midi = parse_expr('midi(2, mode: midiMode.cc, mode: midiMode.nrpn)')
        self.assertEqual(midi["mode"]["path"], ["midiMode", "nrpn"])
        # Only the winning keyword decides what the node carries: the loser is
        # dropped, so the validator opens the nrpn branch and demands nrpn.
        self.assertNotIn("cc", midi)
        self.assertNotIn("nrpn", midi)

    def test_selector_keyword_wins_over_same_slot_positional_for_audio(self):
        # audio() band is the first slot: a `band:` keyword claims it and the
        # leading positional slides to `min` instead of colliding.
        audio = parse_expr('audio(audioBand.low, band: audioBand.high)')
        self.assertEqual(audio["band"]["path"], ["audioBand", "high"])
        self.assertEqual(audio["min"]["path"], ["audioBand", "low"])
        self.assertEqual(audio["max"]["value"], 1)
        audio = parse_expr('audio(band: 1, audioBand.low)')
        self.assertEqual(audio["band"]["value"], 1)
        self.assertEqual(audio["min"]["path"], ["audioBand", "low"])
        # A repeated band keyword keeps the last value and leaves slots alone.
        audio = parse_expr('audio(band: audioBand.low, band: audioBand.raw, 0.5)')
        self.assertEqual(audio["band"]["path"], ["audioBand", "raw"])
        self.assertEqual(audio["min"]["value"], 0.5)
        self.assertEqual(audio["max"]["value"], 1)

    def test_audio_requires_a_band_even_with_a_selector(self):
        # `band` is the one non-optional audio() slot: a keyword-only call that
        # supplies min/name/id still fails at parse time, not in the validator.
        for source in ('audio(min: 0.5)', 'audio(name: "dev", channel: 2)',
                       'audio(id: "dev")'):
            with self.subTest(source=source):
                with self.assertRaisesRegex(DslSyntaxError,
                                            "audio\\(\\) requires 'band' argument"):
                    parse_expr(source)

    def test_integral_float_members_bind_and_stay_verbatim(self):
        # `members` is integer-typed but the parser must not truncate the
        # literal: 2.0 keeps its own float type through to the node.
        midi = parse_expr('midi(zone: midiZone.upper, members: 2.0)')
        self.assertEqual(midi["members"]["value"], 2.0)
        self.assertIsInstance(midi["members"]["value"], float)
        self.assertEqual(midi["zone"]["path"], ["midiZone", "upper"])

    def test_conflicting_channel_and_zone_are_rejected(self):
        for source, expected in (
            ('midi(2, zone: midiZone.upper, members: 2)',
             "midi\\(\\) 'channel' and 'zone' are mutually exclusive"),
            ('midi(2, members: 2)', "midi\\(\\) 'members' requires 'zone'"),
            ('audio(audioBand.low, id: "dev")',
             "audio\\(\\) 'id' requires readable 'name'"),
            ('audio(audioBand.low, name: "dev")',
             "audio\\(\\) selected device requires both 'name' and 'channel'"),
            ('audio(audioBand.low, channel: 2, name: "dev", id: "")',
             "audio\\(\\) 'id' must not be empty"),
        ):
            with self.subTest(source=source):
                with self.assertRaisesRegex(DslSyntaxError, expected):
                    parse_expr(source)

    def test_selector_arithmetic_never_escapes_its_slot(self):
        # Arithmetic is folded before the range check, so a compound value that
        # leaves the documented window is a validator diagnostic, never a parse
        # error and never silently coerced.
        inner = parse_expr('midi(2, midiMode.cc, cc: 2 * 3 + 1)')
        self.assertEqual(inner["cc"]["value"], 7)
        audio = parse_expr('audio(band: 2 * 2)')
        self.assertEqual(audio["band"]["value"], 4)
        # Unary minus is folded last: (1 - 2) * -1 is 1, not -1.
        flipped = parse_expr('midi(2, midiMode.cc, cc: (1 - 2) * -1)')
        self.assertEqual(flipped["cc"]["value"], 1)
        # A descriptor is not a number: it cannot participate in selector math.
        with self.assertRaisesRegex(DslSyntaxError, "Expected number"):
            parse_expr('audio(band: midi(2, midiMode.cc) + 1)')

    def test_fractional_division_folds_without_truncation(self):
        # `/` is folded exactly: a fractional quotient survives parsing so the
        # validator (not the parser) reports the non-integer selector.
        self.assertEqual(parse_expr('midi(2, midiMode.cc, cc: 7 / 2)')["cc"]["value"], 3.5)
        self.assertEqual(parse_expr('midi(2, midiMode.cc, cc: -7 / 2)')["cc"]["value"], -3.5)
        self.assertEqual(parse_expr('audio(band: 5 / 2)')["band"]["value"], 2.5)
        self.assertEqual(parse_expr('midi(2, midiMode.cc, cc: 6 / 2)')["cc"]["value"], 3)

    def test_three_positionals_fill_every_optional_slot(self):
        # Exactly the arity of the positional `order` list is accepted; nothing
        # leaks into the keyword-only slots.
        midi = parse_expr('midi(2, midiMode.cc, 0.3, 0.4, 0.5)')
        self.assertEqual(midi["min"]["value"], 0.3)
        self.assertEqual(midi["max"]["value"], 0.4)
        self.assertEqual(midi["sensitivity"]["value"], 0.5)
        audio = parse_expr('audio(0.1, 0.2, 0.3, channel: 1)')
        self.assertEqual(audio["band"]["value"], 0.1)
        self.assertEqual(audio["min"]["value"], 0.2)
        self.assertEqual(audio["max"]["value"], 0.3)
        self.assertEqual(audio["channel"]["value"], 1)
        # A fourth positional is one too many, keyword-only or not.
        for source in ('midi(2, midiMode.cc, 0.3, 0.4, 0.5, 0.6)',
                       'audio(0.1, 0.2, 0.3, 0.4)'):
            with self.subTest(source=source), self.assertRaises(DslSyntaxError):
                parse_expr(source)

    def test_duplicate_keyword_selector_keeps_last_value_verbatim(self):
        # The parser stores the winning keyword without range-clamping it, so an
        # out-of-range duplicate reaches the validator untouched.
        midi = parse_expr('midi(2, midiMode.cc, cc: 3, cc: 200)')
        self.assertEqual(midi["cc"]["value"], 200)
        midi = parse_expr('midi(2, midiMode.cc, cc: 200, cc: 3)')
        self.assertEqual(midi["cc"]["value"], 3)
        audio = parse_expr('audio(band: 9, band: 2)')
        self.assertEqual(audio["band"]["value"], 2)


if __name__ == "__main__":
    unittest.main()
