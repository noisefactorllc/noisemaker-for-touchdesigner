#!/usr/bin/env python3
"""App-free parity tests for recursive runtime automation."""

import math
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "td"))

from noisemaker.runtime.automation import (  # noqa: E402
    get_audio_input_requirements,
    resolve_uniform_value,
)
from noisemaker.runtime.td_backend import TDBackend  # noqa: E402


def oscillator(osc_type=0, **overrides):
    value = {
        "type": "Oscillator",
        "oscType": osc_type,
        "min": 0,
        "max": 1,
        "speed": 1,
        "offset": 0,
        "seed": 1,
    }
    value.update(overrides)
    return value


class AutomationRuntimeTests(unittest.TestCase):
    def test_nested_oscillator_rate_is_seekable_and_deterministic(self):
        carrier = oscillator(2, speed=oscillator(0))

        first = resolve_uniform_value(carrier, 0.25)
        repeated = resolve_uniform_value(carrier, 0.25)

        self.assertAlmostEqual((-20 / (math.pi * 2)) % 1, first, places=9)
        self.assertEqual(first, repeated)

    def test_plain_selected_midi_and_audio_snapshots_resolve_exact_identity(self):
        external_state = {
            "midi": {
                "ports": {
                    "port-a": {
                        "name": "Controller",
                        "channels": {"1": {"gate": 1, "key": 0, "velocity": 127}},
                    },
                },
            },
            "audio": {
                "devices": {
                    "device-a": {
                        "name": "Interface",
                        "channels": {"2": {"raw": 1, "rawReady": True}},
                    },
                },
            },
        }
        midi = {
            "type": "Midi", "channel": 1.0, "mode": 2, "min": 0, "max": 1,
            "sensitivity": 1, "name": "Controller", "id": "port-a",
        }
        audio = {
            "type": "Audio", "band": 4, "min": 0.25, "max": 0.75,
            "channel": 2.0, "name": "Interface", "id": "device-a",
        }

        self.assertEqual(1, resolve_uniform_value(midi, 0.5, external_state=external_state))
        self.assertEqual(0.75, resolve_uniform_value(audio, 0.5, external_state=external_state))
        midi["id"] = "missing"
        audio["id"] = "missing"
        self.assertEqual(0, resolve_uniform_value(midi, 0.5, external_state=external_state))
        self.assertEqual(0.25, resolve_uniform_value(audio, 0.5, external_state=external_state))

    def test_midi_and_audio_automation_take_their_minimum_without_host_state(self):
        midi = {"type": "Midi", "channel": 1, "mode": 2, "min": 0.25, "max": 1, "sensitivity": 1}
        audio = {"type": "Audio", "band": 3, "min": 0.25, "max": 0.75}

        for external_state in (None, {}, {"midi": None, "audio": None}):
            self.assertEqual(0.25, resolve_uniform_value(midi, 0.5, external_state=external_state))
            self.assertEqual(0.25, resolve_uniform_value(audio, 0.5, external_state=external_state))
        self.assertEqual(0.25, resolve_uniform_value(
            dict(midi, name="Missing"), 0.5, external_state={"midi": {"ports": {}}}))
        self.assertEqual(0.25, resolve_uniform_value(
            dict(audio, name="Missing", channel=1), 0.5, external_state={"audio": {"devices": {}}}))
        self.assertEqual(0.25, resolve_uniform_value(
            dict(audio, channel=2), 0.5,
            external_state={"audio": {"defaultChannels": {"1": {"vol": 1}}}}))

    def test_a_midi_channel_the_state_lacks_falls_back_to_channel_1(self):
        midi = {"type": "Midi", "channel": 5, "mode": 0, "min": 0, "max": 1}
        state = {"midi": {"channels": {"1": {"key": 127}}}}
        self.assertEqual(1, resolve_uniform_value(midi, 0.5, external_state=state))

    def test_runtime_cycle_guard_fails_closed(self):
        cyclic = oscillator(2)
        cyclic["speed"] = cyclic

        self.assertEqual(0, resolve_uniform_value(cyclic, 0.5))

    def test_repeat_uses_automated_uniform_at_the_current_time(self):
        backend = TDBackend(None, "/unused", time=0.25)
        backend.external_state = {}
        render_pass = SimpleNamespace(
            repeat="iterations",
            uniforms={"iterations": oscillator(2, min=0, max=1)},
            uniform_specs={"iterations": {"min": 1, "max": 9}},
        )

        self.assertEqual(3, backend._resolve_repeat(render_pass))
        self.assertEqual(9, backend._repeat_stage_count(render_pass))

    def test_repeat_selector_changes_stage_without_rebuilding_the_graph(self):
        backend = TDBackend(None, "/unused", time=0.25)
        selector = SimpleNamespace(par=SimpleNamespace(index=None))
        render_pass = SimpleNamespace(
            repeat="iterations",
            uniforms={"iterations": oscillator(2, min=0, max=1)},
            uniform_specs={"iterations": {"min": 1, "max": 9}},
        )
        backend._repeat_selectors.append({
            "op": selector, "pass": render_pass, "stage_count": 9,
        })

        backend.refresh_uniforms(0.75)

        self.assertEqual(6, selector.par.index)

    def test_backend_refresh_rebinds_resolved_values_without_losing_static_uniforms(self):
        backend = TDBackend(None, "/unused", width=64, height=32, time=0)
        operator = object()
        bound = {"amount": 0, "gain": 2, "time": 0}
        render_pass = object()
        backend._dynamic_uniforms.append({
            "op": operator,
            "bound": bound,
            "pass": render_pass,
            "source": {"amount": oscillator(), "gain": 2},
            "specs": {"amount": {"min": 10, "max": 20}},
            "declared": {"amount", "gain", "time"},
            "engine": True,
        })

        with mock.patch(
            "noisemaker.runtime.automation.clock.time", return_value=1
        ), mock.patch(
            "noisemaker.runtime.td_backend.uniform_binder.bind_uniforms"
        ) as bind:
            backend.refresh_uniforms(0.25)

        self.assertEqual({"amount": 15, "gain": 2, "time": 0.25}, bound)
        bind.assert_called_once_with(operator, bound)

    def test_repeated_stages_and_selector_share_one_external_input_snapshot(self):
        backend = TDBackend(None, "/unused", time=0.5)
        render_pass = SimpleNamespace(
            repeat="iterations",
            uniforms={"amount": {"type": "Midi"}, "iterations": {"type": "Midi"}},
            uniform_specs={"amount": {}, "iterations": {"min": 1, "max": 4}},
        )
        first_bound = {}
        second_bound = {}
        for operator, bound in ((object(), first_bound), (object(), second_bound)):
            backend._dynamic_uniforms.append({
                "op": operator, "bound": bound, "pass": render_pass,
                "source": render_pass.uniforms, "specs": render_pass.uniform_specs,
                "declared": {"amount", "iterations"}, "engine": False,
            })
        selector = SimpleNamespace(par=SimpleNamespace(index=None))
        backend._repeat_selectors.append({
            "op": selector, "pass": render_pass, "stage_count": 4,
        })

        with mock.patch(
            "noisemaker.runtime.td_backend.automation.resolve_uniforms",
            side_effect=[{"amount": 0.49, "iterations": 2},
                         {"amount": 0.51, "iterations": 3}],
        ) as resolve, mock.patch(
            "noisemaker.runtime.td_backend.automation.resolve_uniform_value"
        ) as resolve_one, mock.patch(
            "noisemaker.runtime.td_backend.uniform_binder.bind_uniforms"
        ):
            backend.refresh_uniforms(0.5)

        resolve.assert_called_once_with(
            render_pass.uniforms, render_pass.uniform_specs, 0.5, backend.external_state,
            legacy_1x=False,
        )
        resolve_one.assert_not_called()
        self.assertEqual(first_bound, second_bound)
        self.assertEqual({"amount": 0.49, "iterations": 2}, first_bound)
        self.assertEqual(1, selector.par.index)

    def test_audio_capture_requirements_include_nested_and_tagged_sources(self):
        inner = {
            "type": "Audio", "band": 4, "min": 0, "max": 1,
            "channel": 2, "name": "Inner Interface", "id": "inner-id",
        }
        outer = {
            "type": "Audio", "band": 0, "min": inner, "max": 1,
            "channel": 1, "name": "Outer Interface", "id": "outer-id",
        }
        graph = SimpleNamespace(passes=[
            SimpleNamespace(namespace="synth", func="scope", uniforms={"amount": outer}),
        ])
        effects_root = REPO / "td" / "noisemaker" / "effects"

        requirements = get_audio_input_requirements(graph, effects_root)

        self.assertTrue(requirements["needsLegacy"])
        self.assertEqual(["inner-id", "outer-id"], [
            item["id"] for item in requirements["selected"]
        ])
        self.assertTrue(requirements["selected"][0]["needsRaw"])

        outer["_invalid"] = True
        requirements = get_audio_input_requirements(graph, effects_root)
        self.assertEqual([], requirements["selected"])

    def test_midi_trigger_decay_clamps_non_negative_and_guards_non_finite(self):
        from noisemaker.runtime.automation import _evaluate_midi

        for mode, field in ((3, "key"), (4, "velocity")):
            cfg = {"type": "Midi", "channel": 1, "mode": mode}

            def eval_at(note_time, wall_ms, sens):
                midi = {"channels": {"1": {"gate": 1, field: 127, "time": note_time}}}
                return _evaluate_midi(cfg, midi, wall_ms, 0.0, 1.0, sens)

            # Normal midpoint and saturation
            self.assertAlmostEqual(0.5, eval_at(500.0, 1000.0, 1.0), places=9)
            self.assertEqual(0.0, eval_at(0.0, 2000.0, 1.0))

            # Future note time (elapsed < 0) clamps elapsed to 0 -> no overshoot above max
            self.assertEqual(1.0, eval_at(2000.0, 1000.0, 1.0))

            # Negative sensitivity clamps rate to 0 -> no overshoot above max
            self.assertEqual(1.0, eval_at(0.0, 1000.0, -2.0))

            # Non-finite note.time or wall_time_ms -> elapsed = 0 -> decay = 0 -> max
            for bad_time in (float("nan"), float("-inf"), float("inf"), None):
                self.assertEqual(1.0, eval_at(bad_time, 1000.0, 1.0))
            for bad_wall in (float("nan"), float("-inf"), float("inf")):
                self.assertEqual(1.0, eval_at(500.0, bad_wall, 1.0))

            # Non-finite sensitivity -> rate = 0 -> decay = 0 -> max
            for bad_sens in (float("nan"), float("inf"), float("-inf")):
                self.assertEqual(1.0, eval_at(0.0, 1000.0, bad_sens))

            # Finite inputs whose product overflows to +inf -> decay = 1 -> min
            self.assertEqual(0.0, eval_at(-1e308, 1e308, 1e10))

        # End-to-end through resolve_uniform_value (wall_time_ms = 1000.0)
        with mock.patch("noisemaker.runtime.automation.clock.time", return_value=1.0):
            for note_time, sens in ((2000.0, 1.0), (0.0, -2.0), (float("nan"), 1.0)):
                desc = {"type": "Midi", "channel": 1, "mode": 4, "min": 0, "max": 1, "sensitivity": sens}
                ext = {"midi": {"channels": {"1": {"gate": 1, "velocity": 127, "time": note_time}}}}
                self.assertEqual(1.0, resolve_uniform_value(desc, 0.0, None, ext))

    def test_midi_mode_outside_0_to_10_holds_the_minimum(self):
        # A descriptor from outside the validator can carry a non-integer,
        # textual, or out-of-range mode. Comparing it used to raise TypeError
        # (None/"2") or fall through to an unnormalised note read; the
        # selector must hold the descriptor minimum instead.
        config = {"type": "Midi", "channel": 1, "min": 0.25, "max": 1}
        state = {"midi": {"channels": {"1": {"gate": 1, "key": 127, "velocity": 127}}}}
        for mode in (None, "2", True, False, 4.5, 11, -1, float("nan"),
                     float("inf"), [], {}):
            with self.subTest(mode=mode):
                config["mode"] = mode
                self.assertEqual(0.25, resolve_uniform_value(config, 0.0, None, state))
        config["mode"] = 4
        self.assertEqual(1.0, resolve_uniform_value(config, 0.0, None, state))

    def test_selected_midi_reads_reject_non_finite_and_out_of_range_values(self):
        nan, inf = float("nan"), float("-inf")
        config = {"type": "Midi", "channel": 1, "min": 0.2, "max": 0.9}
        cases = (
            ({"mode": 0}, {"key": nan}, 0.2),
            ({"mode": 5, "cc": 1}, {"cc": {1: nan}}, 0.2),
            ({"mode": 6, "cc": 1}, {"cc14": {1: inf}}, 0.2),
            ({"mode": 7, "nrpn": 5}, {"nrpn": {5: nan}}, 0.2),
            ({"mode": 8}, {"pitchBend": inf}, 0.2),
            ({"mode": 9}, {"pressure": nan}, 0.2),
            ({"mode": 10}, {"polyPressure": {60: nan}}, 0.2),
            ({"mode": 0}, {"key": 128}, 0.2),
            ({"mode": 0}, {"key": -3}, 0.2),
            ({"mode": 2}, {"velocity": 200}, 0.2),
            ({"mode": 8}, {"pitchBend": 16384}, 0.2),
            ({"mode": 8}, {"pitchBend": -1}, 0.2),
            ({"mode": 5, "cc": 1}, {"cc": {1: 128}}, 0.2),
            ({"mode": 6, "cc": 1}, {"cc14": {1: 16384}}, 0.2),
            ({"mode": 7, "nrpn": 5}, {"nrpn": {5: 16384}}, 0.2),
            ({"mode": 10}, {"polyPressure": {60: 128}}, 0.2),
            ({"mode": 10}, {"polyPressure": {60: -1}}, 0.2),
        )
        for extra, channel, expected in cases:
            read = dict(config, **extra)
            channel["gate"] = 1
            channel.setdefault("key", 60)
            with self.subTest(mode=extra["mode"], channel=channel):
                self.assertEqual(expected, resolve_uniform_value(
                    read, 0.0, None, {"midi": {"channels": {"1": channel}}}))

    def test_in_range_midi_reads_keep_their_exact_span_mapping(self):
        config = {"type": "Midi", "channel": 1, "min": 0.2, "max": 0.9}
        expected = (
            ({"mode": 0}, {"key": 5}, 5 / 127),
            ({"mode": 0}, {"key": 0}, 0.0),
            ({"mode": 0}, {"key": 127}, 1.0),
            ({"mode": 2}, {"velocity": 64}, 64 / 127),
            ({"mode": 5, "cc": 1}, {"cc": {1: 64}}, 64 / 127),
            ({"mode": 6, "cc": 1}, {"cc14": {1: 8193}}, 8193 / 16383),
            ({"mode": 7, "nrpn": 5}, {"nrpn": {5: 12000}}, 12000 / 16383),
            ({"mode": 8}, {"pitchBend": 16383}, 1.0),
            ({"mode": 8}, {}, 8192 / 16383),
            ({"mode": 9}, {"pressure": 63}, 63 / 127),
            ({"mode": 10}, {"polyPressure": {60: 64}}, 64 / 127),
        )
        for extra, channel, raw in expected:
            descriptor = dict(config, **extra)
            channel = dict({"gate": 1, "key": 60}, **channel)
            with self.subTest(mode=extra["mode"], channel=channel):
                self.assertAlmostEqual(0.2 + raw * 0.7,
                                       resolve_uniform_value(
                                           descriptor, 0.0, None,
                                           {"midi": {"channels": {"1": channel}}}),
                                       places=12)

    def test_unhashable_midi_selector_or_index_holds_the_minimum(self):
        # `id`, `channel`, and a polyPressure `key` were used as raw dict keys,
        # so a list/dict/set/bytearray raised TypeError out of
        # resolve_uniform_value and aborted the frame.
        unhashable = ([], {}, set(), bytearray(b"x"), ["port-a"], {"a": 1})
        state = {"midi": {"channels": {"1": {"gate": 1, "key": 60}},
                          "ports": {"port-a": {"name": "Controller"}}}}
        for field, mode in (("id", 4), ("name", 4), ("channel", 4),
                            ("cc", 5), ("cc", 6), ("nrpn", 7)):
            for value in unhashable:
                with self.subTest(field=field, mode=mode,
                                  value=type(value).__name__):
                    config = {"type": "Midi", "channel": 1, "mode": mode,
                              "min": 0.25, "max": 1}
                    config[field] = value
                    self.assertEqual(0.25, resolve_uniform_value(
                        config, 0.0, None, state))
        # The host-captured note number indexes polyPressure before any shape
        # check, so an unhashable key reached dict.get as a raw key.
        for key in unhashable:
            with self.subTest(mode=10, value=type(key).__name__):
                self.assertEqual(0.25, resolve_uniform_value(
                    {"type": "Midi", "channel": 1, "mode": 10, "min": 0.25, "max": 1},
                    0.0, None,
                    {"midi": {"channels": {"1": {"gate": 1, "key": key,
                                                 "polyPressure": {60: 1}}}}}))

    def test_unusable_audio_band_reads_no_capture_like_the_requirements_pass(self):
        # get_audio_input_requirements already treats a non-integer band (bool
        # included) as inert; the evaluator used to read low/mid for True/False.
        audio = {"low": 1.0, "mid": 1.0, "high": 1.0, "vol": 1.0}
        for band in (True, False, 1.5, "2", None, float("nan"), [], {}):
            with self.subTest(band=band):
                descriptor = {"type": "Audio", "band": band, "min": 0.4, "max": 1}
                graph = SimpleNamespace(passes=[SimpleNamespace(
                    namespace="synth", func="noise", uniforms={"amount": descriptor})])
                requirements = get_audio_input_requirements(
                    graph, REPO / "td" / "noisemaker" / "effects")
                self.assertFalse(requirements["needsLegacy"])
                self.assertEqual([], requirements["selected"])
                self.assertEqual(0.4, resolve_uniform_value(
                    descriptor, 0.0, None, {"audio": audio}))

    def test_audio_bands_with_non_finite_capture_hold_the_minimum(self):
        # Bands 0..3 clamp with max(0, min(1, raw)), which propagates NaN;
        # band 4's own -1..1 clamp already absorbs it.
        for band in range(4):
            for raw in (float("nan"), float("inf"), float("-inf")):
                with self.subTest(band=band, raw=raw):
                    self.assertEqual(0.4, resolve_uniform_value(
                        {"type": "Audio", "band": band, "min": 0.4, "max": 1},
                        0.0, None,
                        {"audio": {"low": raw, "mid": raw, "high": raw,
                                   "vol": raw, "raw": raw, "rawReady": True}}))

    def test_unhashable_audio_selector_holds_the_minimum(self):
        state = {"audio": {"devices": {"device-a": {
            "name": "Interface", "channels": {"1": {"raw": 1, "rawReady": True}}}},
            "defaultChannels": {"1": {"vol": 1}}}}
        for field in ("id", "name", "channel"):
            for value in ([], {}, bytearray(b"x")):
                with self.subTest(field=field, value=type(value).__name__):
                    config = {"type": "Audio", "band": 4, "channel": 1,
                              "min": 0.25, "max": 1}
                    config[field] = value
                    self.assertEqual(0.25, resolve_uniform_value(
                        config, 0.0, None, state))

    def test_raw_band_capture_is_clamped_without_raising_or_saturating(self):
        # Band 4's -1..1 clamp ran min()/max() over the capture directly, so a
        # textual/container `raw` raised TypeError out of
        # resolve_uniform_value and aborted the frame, while NaN/inf silently
        # saturated to full scale instead of holding the minimum like bands 0..3.
        descriptor = {"type": "Audio", "band": 4, "min": 0.4, "max": 1}
        for bad in ("loud", [1], {"a": 1}, bytearray(b"x"),
                    float("nan"), float("inf"), float("-inf"), object()):
            with self.subTest(raw=type(bad).__name__, value=bad):
                self.assertEqual(0.4, resolve_uniform_value(
                    descriptor, 0.0, None,
                    {"audio": {"raw": bad, "rawReady": True}}))
        # The usable span still maps exactly: -1 -> 0, 0 -> 0.5, 1 -> 1.
        for raw, unit in ((-1, 0.0), (-0.5, 0.25), (0, 0.5), (0.5, 0.75), (1, 1.0)):
            with self.subTest(raw=raw):
                self.assertAlmostEqual(0.4 + unit * 0.6, resolve_uniform_value(
                    descriptor, 0.0, None,
                    {"audio": {"raw": raw, "rawReady": True}}), places=12)
        # Out-of-span captures clamp to the band edge rather than escaping min/max.
        self.assertEqual(0.4, resolve_uniform_value(
            descriptor, 0.0, None, {"audio": {"raw": -4, "rawReady": True}}))
        self.assertEqual(1.0, resolve_uniform_value(
            descriptor, 0.0, None, {"audio": {"raw": 9, "rawReady": True}}))
        # A missing capture keeps its documented centre reading.
        self.assertAlmostEqual(0.7, resolve_uniform_value(
            descriptor, 0.0, None, {"audio": {"raw": None, "rawReady": True}}),
            places=12)

    def test_cc_and_nrpn_sub_cases_read_their_own_capture(self):
        # The selector subTests above ran mode 5/6/7 configs against a snapshot
        # with no cc/cc14/nrpn maps, so the indexed lookups never ran. Drive the
        # real maps so the cc/nrpn paths are exercised end to end.
        descriptor = {"type": "Midi", "channel": 1, "min": 0.2, "max": 0.9}
        cases = (
            ({"mode": 5, "cc": 3}, {"cc": {3: 100}}, 100 / 127),
            ({"mode": 6, "cc": 3}, {"cc14": {3: 8000}}, 8000 / 16383),
            ({"mode": 7, "nrpn": 9}, {"nrpn": {9: 4000}}, 4000 / 16383),
        )
        for extra, maps, unit in cases:
            channel = dict({"gate": 1, "key": 60}, **maps)
            with self.subTest(mode=extra["mode"]):
                self.assertAlmostEqual(0.2 + unit * 0.7, resolve_uniform_value(
                    dict(descriptor, **extra), 0.0, None,
                    {"midi": {"channels": {"1": channel}}}), places=12)
                # A selector outside the map holds the minimum, not a default.
                absent = dict(extra, cc=7, nrpn=7)
                self.assertEqual(0.2, resolve_uniform_value(
                    dict(descriptor, **absent), 0.0, None,
                    {"midi": {"channels": {"1": channel}}}))



if __name__ == "__main__":
    unittest.main()
