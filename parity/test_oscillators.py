#!/usr/bin/env python3
"""Runtime and validator parity for the DSL osc() oscillator kinds.

Pins the pre-existing kinds (0-5), and the oscKind.noise2d addition
(upstream eabb537e + 5e68552a): kind 6 is the osc2d effect's two-stage
periodic noise with both stages sampled at a fixed seed-derived position,
speed applied exactly once after the first periodic wrap.
"""

import math
import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "td"))

from noisemaker.compiler.lang import enums  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402
from noisemaker.runtime import automation as automation_runtime  # noqa: E402
from noisemaker.runtime.automation import resolve_uniform_value  # noqa: E402

REGISTRY = EffectRegistry.load_from_directory()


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


def sample(config, times):
    return [resolve_uniform_value(config, time) for time in times]


def max_abs_diff(left, right):
    return max(abs(left[i] - right[i]) for i in range(len(left)))


class OscKindValidationTests(unittest.TestCase):
    """oscKind members resolve to their kind numbers without diagnostics."""

    def compile_scale_x(self, expression):
        source = (
            "search synth\nnoise(scaleX: %s).write(o0)\nrender(o0)" % expression
        )
        result = validate(parse(lex(source), REGISTRY), REGISTRY)
        self.assertEqual([], result["diagnostics"])
        return result["plans"][0]["chain"][0]["args"]["scaleX"]

    def test_member_names_resolve_to_their_kind_numbers(self):
        members = [
            ("sine", 0),
            ("tri", 1),
            ("saw", 2),
            ("sawInv", 3),
            ("square", 4),
            ("noise", 5),
        ]
        for name, number in members:
            with self.subTest(kind=name):
                descriptor = self.compile_scale_x("osc(type: oscKind.%s)" % name)
                self.assertEqual(number, descriptor["oscType"])

    def test_noise2d_member_compiles_without_diagnostics(self):
        # Kind 6 used to fall through to the S002 fallback and animated as a
        # sine; the member (and the literal) must now be accepted as noise2d.
        descriptor = self.compile_scale_x("osc(type: oscKind.noise2d, seed: 42)")
        self.assertEqual(6, descriptor["oscType"])
        self.assertEqual(42, descriptor["seed"])

    def test_numeric_kind_6_is_accepted(self):
        descriptor = self.compile_scale_x("osc(type: 6, seed: 7)")
        self.assertEqual(6, descriptor["oscType"])

    def test_oscillator_defaults_are_applied(self):
        descriptor = self.compile_scale_x("osc(type: oscKind.sine)")
        self.assertEqual(0, descriptor["min"])
        self.assertEqual(1, descriptor["max"])
        self.assertEqual(1, descriptor["speed"])
        self.assertEqual(0, descriptor["offset"])
        self.assertEqual(1, descriptor["seed"])


class BareOscKindShadowTests(unittest.TestCase):
    """A standard bare osc kind name wins over a same-name `let` (1936d7e3).

    `tri`/`square`/`noise2d` are std oscKind names, so `osc(type: tri)` must
    produce the same descriptor as `osc(type: oscKind.tri)` even with
    `let tri = 0.5` in scope: no S002, no fallback to kind 0. This is the
    authorized exception to the symbols-first enum precedence (reference/02
    §2.5 H3) for the osc `type` slot only; every other argument still
    substitutes through `symbols`, which the unrelated `gain` let checks.
    Custom lets whose name is not a standard member keep reaching the symbol
    table, as before.

    The exception covers exactly the eight established oscKind member names
    below, not every name in the oscType head: `sawtooth`/`linear` are oscType
    members with no oscKind spelling and stay ordinary symbols.
    """

    ESTABLISHED = ['sine', 'tri', 'saw', 'sawInv', 'square', 'noise',
                   'noise1d', 'noise2d']

    def compile_with_lets(self, kind, expression):
        source = (
            "search synth\n"
            "let %s = 0.5\n"
            "let gain = 0.25\n"
            "noise(scaleX: %s).write(o0)\n"
            "render(o0)" % (kind, expression)
        )
        result = validate(parse(lex(source), REGISTRY), REGISTRY)
        codes = [diag.get("code") for diag in result["diagnostics"]]
        return codes, result["plans"][0]["chain"][0]["args"]["scaleX"]

    def assert_kind(self, kind, number):
        qualified_codes, qualified = self.compile_with_lets(
            kind, "osc(type: oscKind.%s, offset: gain)" % kind)
        self.assertEqual([], qualified_codes)
        self.assertEqual(number, qualified["oscType"])
        self.assertEqual(0.25, qualified["offset"])

        bare_codes, bare = self.compile_with_lets(
            kind, "osc(type: %s, offset: gain)" % kind)
        self.assertEqual([], bare_codes)
        self.assertEqual(number, bare["oscType"])
        self.assertEqual(qualified["oscType"], bare["oscType"])
        # The same-name let must still bind everywhere except the kind slot.
        self.assertEqual(0.25, bare["offset"])

    def test_bare_tri_matches_qualified_tri(self):
        self.assert_kind("tri", 1)

    def test_bare_square_matches_qualified_square(self):
        self.assert_kind("square", 4)

    def test_bare_noise2d_matches_qualified_noise2d(self):
        self.assert_kind("noise2d", 6)

    def test_every_established_member_name_matches_its_qualified_form(self):
        # All eight oscKind names, not just the three spot-checked above: each
        # bare spelling must compile to the member's own number (no S002, no
        # kind-0 fallback) while the same-name let keeps binding `offset`.
        for kind in self.ESTABLISHED:
            with self.subTest(kind=kind):
                number = enums.try_get_head('oscKind')[kind]['value']
                self.assert_kind(kind, number)

    def test_osc_type_head_names_without_an_osc_kind_spelling_stay_symbols(self):
        # `sawtooth` and `linear` are members of the oscType head but not of
        # oscKind, so they are not part of the eight-name set: a same-name let
        # still supplies the kind slot through `symbols`. The let is bound to a
        # valid kind number here, so a symbol miss would show up as S002.
        for kind, number in (('sawtooth', 2), ('linear', 1)):
            with self.subTest(kind=kind):
                self.assertNotIn(kind, enums.try_get_head('oscKind'))
                source = (
                    "search synth\n"
                    "let %s = %d\n"
                    "let gain = 0.25\n"
                    "noise(scaleX: osc(type: %s, offset: gain)).write(o0)\n"
                    "render(o0)" % (kind, number, kind)
                )
                result = validate(parse(lex(source), REGISTRY), REGISTRY)
                codes = [diag.get("code") for diag in result["diagnostics"]]
                descriptor = result["plans"][0]["chain"][0]["args"]["scaleX"]
                self.assertEqual([], codes)
                self.assertEqual(float(number), float(descriptor["oscType"]))
                self.assertEqual(0.25, descriptor["offset"])

    def test_custom_let_name_still_resolves_through_symbols(self):
        # Not an oscKind member, so this is an ordinary variable: the fix must
        # not widen into a general "bare Ident beats let" rule.
        source = (
            "search synth\n"
            "let myKind = 3\n"
            "noise(scaleX: osc(type: myKind)).write(o0)\n"
            "render(o0)"
        )
        result = validate(parse(lex(source), REGISTRY), REGISTRY)
        self.assertEqual([], [diag.get("code") for diag in result["diagnostics"]])
        self.assertEqual(3, result["plans"][0]["chain"][0]["args"]["scaleX"]["oscType"])

    def test_shadowing_let_never_reaches_the_kind_slot(self):
        # The authorized precedence for the type slot, pinned explicitly: a
        # let bound to a number or to a different kind is not consulted there,
        # and no diagnostic is raised (1936d7e3). Both spellings agree with the
        # qualified form, so the precedent is visible rather than silent.
        for binding in ("3", "oscKind.square", "0.5"):
            with self.subTest(binding=binding):
                source = (
                    "search synth\n"
                    "let tri = %s\n"
                    "noise(scaleX: osc(type: tri)).write(o0)\n"
                    "render(o0)" % binding
                )
                result = validate(parse(lex(source), REGISTRY), REGISTRY)
                self.assertEqual([], [diag.get("code")
                                      for diag in result["diagnostics"]])
                self.assertEqual(
                    1, result["plans"][0]["chain"][0]["args"]["scaleX"]["oscType"])


class OscillatorPinTests(unittest.TestCase):
    """Kinds 0-5 keep their pinned outputs (recorded from the implementation
    before noise2d support was added, upstream test_oscillators.js)."""

    PIN_TIMES = [0, 0.25, 0.5, 0.75]
    PINS = [
        (7, 0, [0, 0.5, 1, 0.5]),
        (7, 1, [0, 0.5, 1, 0.5]),
        (7, 2, [0, 0.25, 0.5, 0.75]),
        (7, 3, [1, 0.75, 0.5, 0.25]),
        (7, 4, [0, 0, 1, 1]),
        (7, 5, [0.378248872499931, 0.7515301125166395,
                0.269999372498686, 0.549302812511977]),
        (42, 5, [0.06935776014230743, 0.5376382001337624,
                 0.40049026022115086, 0.6929954000587877]),
    ]

    def test_kinds_0_to_5_keep_their_pinned_outputs(self):
        for seed, kind, values in self.PINS:
            with self.subTest(kind=kind, seed=seed):
                curve = sample(oscillator(kind, seed=seed), self.PIN_TIMES)
                for i, expected in enumerate(values):
                    self.assertLessEqual(abs(curve[i] - expected), 1e-9,
                                         "t=%r: %r != %r" % (self.PIN_TIMES[i], curve[i], expected))


class Noise2dRuntimeTests(unittest.TestCase):
    def test_noise2d_stays_in_0_to_1_and_is_deterministic(self):
        times = [i / 64 for i in range(65)]
        for seed in (7, 42, 123):
            for speed in (1, 2, 3):
                with self.subTest(seed=seed, speed=speed):
                    probe = oscillator(6, seed=seed, speed=speed)
                    curve = sample(probe, times)
                    for i, value in enumerate(curve):
                        self.assertGreaterEqual(value, 0, "t=%r" % times[i])
                        self.assertLessEqual(value, 1, "t=%r" % times[i])
                    self.assertEqual(curve, sample(probe, times))

    def test_noise2d_differs_from_sine_and_noise1d(self):
        times = [i / 32 for i in range(33)]
        noise2d = sample(oscillator(6, seed=42), times)
        sine = sample(oscillator(0, seed=42), times)
        noise1d = sample(oscillator(5, seed=42), times)
        self.assertGreater(max_abs_diff(noise2d, sine), 0.01)
        self.assertGreater(max_abs_diff(noise2d, noise1d), 0.01)

    def test_noise2d_varies_with_seed(self):
        times = [i / 32 for i in range(33)]
        curve_a = sample(oscillator(6, seed=42), times)
        curve_b = sample(oscillator(6, seed=7), times)
        self.assertGreater(max_abs_diff(curve_a, curve_b), 0.01)

    def test_noise2d_loops_seamlessly_at_whole_number_speeds(self):
        for speed in (1, 2, 3):
            for offset in (0, 0.25):
                for seed in (7, 42):
                    with self.subTest(speed=speed, offset=offset, seed=seed):
                        config = oscillator(6, speed=speed, offset=offset, seed=seed)
                        start = resolve_uniform_value(config, 0)
                        end = resolve_uniform_value(config, 1)
                        self.assertLessEqual(abs(end - start), 1e-9)

    def test_noise2d_matches_the_osc2d_reference_formula_at_non_unit_speeds(self):
        # Independent re-implementation of the osc2d effect's formula,
        # including the runtime's fixed seed-derived sampling position, so the
        # expected values pin that speed is applied exactly once (after the
        # first periodic wrap), not again on top of the phase.
        period = math.tau

        def periodic_value(x, v):
            return (math.sin((x - v) * period) + 1) * 0.5

        def js_remainder(value, divisor):
            remainder = math.fmod(value, divisor)
            return remainder

        def hash21(px, py, s):
            x = js_remainder(px * 234.34 + s, 1)
            y = js_remainder(py * 435.345 + s, 1)
            if x < 0:
                x += 1
            if y < 0:
                y += 1
            p = x + y + (x + y) * 34.23
            return js_remainder(x * y * p, 1)

        def noise_2d(px, py, s):
            ix = math.floor(px)
            iy = math.floor(py)
            fx = px - ix
            fy = py - iy
            fx = fx * fx * (3 - 2 * fx)
            fy = fy * fy * (3 - 2 * fy)
            a = hash21(ix, iy, s)
            b = hash21(ix + 1, iy, s)
            c = hash21(ix, iy + 1, s)
            d = hash21(ix + 1, iy + 1, s)
            return (a * (1 - fx) * (1 - fy) + b * fx * (1 - fy)
                    + c * (1 - fx) * fy + d * fx * fy)

        for seed, speed in ((42, 2), (7, 3.5), (123, 1)):
            px = (abs(js_remainder(seed, 16)) + 0.5) / 16
            py = (abs(js_remainder(math.floor(seed / 16), 16)) + 0.5) / 16
            time_noise = noise_2d(px, py, seed + 12345)
            value_noise = noise_2d(px, py, seed)
            config = oscillator(6, speed=speed, offset=0.25, seed=seed)
            for normalized_time in (0, 0.3, 0.5, 0.77, 1):
                with self.subTest(seed=seed, speed=speed, time=normalized_time):
                    expected = periodic_value(
                        periodic_value(normalized_time + 0.25, time_noise) * speed,
                        value_noise,
                    )
                    actual = resolve_uniform_value(config, normalized_time)
                    self.assertLessEqual(abs(actual - expected), 1e-12)


class OscillatorTimeDomainEdgeTests(unittest.TestCase):
    """Phase wraparound, freezing, mirroring, and degenerate range edges."""

    KINDS = range(7)
    TIMES = [0.1, 0.35, 0.5, 0.9]

    def test_negative_time_and_past_one_wrap_onto_the_unit_interval(self):
        for kind in self.KINDS:
            config = oscillator(kind)
            for time, expected in ((-0.25, 0.75), (-1.75, 0.25),
                                   (1.25, 0.25), (2.75, 0.75), (5.5, 0.5)):
                with self.subTest(kind=kind, time=time):
                    self.assertLessEqual(
                        abs(resolve_uniform_value(config, time)
                            - resolve_uniform_value(config, expected)), 1e-9)

    def test_zero_speed_freezes_every_kind_at_its_offset_anchor(self):
        # Speed 0 must not merely repeat a value: it must equal the raw shape
        # sampled at the offset, which is the anchor the phase is frozen on.
        for kind in self.KINDS:
            with self.subTest(kind=kind):
                frozen = oscillator(kind, speed=0)
                values = [resolve_uniform_value(frozen, time)
                          for time in (0, 0.17, 0.5, 0.93, 1)]
                self.assertLessEqual(max(values) - min(values), 1e-12)
                # Kind 6 multiplies the phase by speed after its first periodic
                # wrap, so a zero rate collapses any offset onto one fixed
                # seed-derived reading rather than the offset anchor.
                if kind == 6:
                    for offset in (0, 0.25, -1.5):
                        self.assertLessEqual(
                            abs(resolve_uniform_value(
                                oscillator(kind, speed=0, offset=offset), 0.4)
                                - values[0]), 1e-12)
                else:
                    # The anchor is the raw shape at the frozen phase: it must
                    # read the same as the unit-speed curve at t=0, which is
                    # the phase the offset pins. Comparing another speed-0 read
                    # would be trivially equal.
                    for offset in (0, 0.25, -1.5):
                        with self.subTest(kind=kind, offset=offset):
                            self.assertLessEqual(
                                abs(resolve_uniform_value(
                                    oscillator(kind, speed=0, offset=offset), 0)
                                    - resolve_uniform_value(
                                        oscillator(kind, speed=1, offset=offset), 0)),
                                1e-9)

    def test_zero_speed_freeze_is_independent_of_the_offset_phase(self):
        for kind in self.KINDS:
            for offset in (0, 0.25, -1.5):
                with self.subTest(kind=kind, offset=offset):
                    config = oscillator(kind, speed=0, offset=offset)
                    frozen = resolve_uniform_value(config, 0)
                    for time in (0.2, 0.6, 1):
                        self.assertLessEqual(
                            abs(resolve_uniform_value(config, time) - frozen), 1e-12)

    def test_negative_speed_mirrors_symmetric_kinds(self):
        for kind in (0, 1):
            for speed in (1, 2):
                with self.subTest(kind=kind, speed=speed):
                    forward = oscillator(kind, speed=speed)
                    backward = oscillator(kind, speed=-speed)
                    for time in self.TIMES:
                        self.assertLessEqual(
                            abs(resolve_uniform_value(backward, time)
                                - resolve_uniform_value(forward, 1 - time)), 1e-9)

    def test_negative_speed_complements_directional_kinds(self):
        # At the exact half-phase tie the square reads 1 in both directions,
        # so the complement holds only off the tie.
        for kind in (2, 3):
            with self.subTest(kind=kind):
                forward = oscillator(kind, speed=1)
                backward = oscillator(kind, speed=-1)
                for time in self.TIMES:
                    self.assertLessEqual(
                        abs(resolve_uniform_value(backward, time)
                            - (1 - resolve_uniform_value(forward, time))), 1e-9)

    def test_negative_speed_square_is_one_at_the_half_phase_tie_in_both_directions(self):
        self.assertEqual(resolve_uniform_value(oscillator(4, speed=1), 0.5), 1)
        self.assertEqual(resolve_uniform_value(oscillator(4, speed=-1), 0.5), 1)
        for time in (0.1, 0.35, 0.9):
            self.assertLessEqual(
                abs(resolve_uniform_value(oscillator(4, speed=-1), time)
                    - (1 - resolve_uniform_value(oscillator(4), time))), 1e-9)

    def test_inverted_range_is_the_mirror_of_the_normal_range(self):
        for kind in self.KINDS:
            with self.subTest(kind=kind):
                normal = oscillator(kind)
                inverted = oscillator(kind, min=1, max=0)
                for time in (0, 0.2, 0.5, 0.9, 1):
                    self.assertLessEqual(
                        abs(resolve_uniform_value(inverted, time)
                            - (1 - resolve_uniform_value(normal, time))), 1e-9)

    def test_inverted_range_reverses_a_non_unit_span(self):
        # An inverted range is the mirror about the span midpoint, so the two
        # evaluations sum to exactly min + max of the normal range.
        for kind in self.KINDS:
            with self.subTest(kind=kind):
                normal = oscillator(kind, min=-0.25, max=2.75)
                inverted = oscillator(kind, min=2.75, max=-0.25)
                for time in (0.15, 0.45, 0.85):
                    a = resolve_uniform_value(normal, time)
                    b = resolve_uniform_value(inverted, time)
                    self.assertLessEqual(abs(a + b - 2.5), 1e-9)

    def test_equal_min_and_max_is_a_constant_for_every_kind(self):
        for kind in self.KINDS:
            for level in (0.4, -0.25, 0, 1):
                with self.subTest(kind=kind, level=level):
                    config = oscillator(kind, min=level, max=level)
                    for time in (0, 0.3, 0.7, 1):
                        self.assertLessEqual(
                            abs(resolve_uniform_value(config, time) - level), 1e-12)

    def test_offset_wraps_modulo_one(self):
        for kind in self.KINDS:
            for offset in (-1.5, 2.25):
                with self.subTest(kind=kind, offset=offset):
                    wrapped = oscillator(kind, offset=offset)
                    reduced = oscillator(kind, offset=offset % 1)
                    for time in (0, 0.35, 0.8, 1):
                        self.assertLessEqual(
                            abs(resolve_uniform_value(wrapped, time)
                                - resolve_uniform_value(reduced, time)), 1e-9)

    def test_extreme_finite_speeds_stay_in_range_and_finite(self):
        for speed in (1e6, 1e9, -1e9, 1e300, -1e300):
            for kind in self.KINDS:
                with self.subTest(speed=speed, kind=kind):
                    config = oscillator(kind, speed=speed)
                    for time in (0.1, 0.5, 0.9):
                        value = resolve_uniform_value(config, time)
                        self.assertTrue(math.isfinite(value))
                        self.assertGreaterEqual(value, -1e-9)
                        self.assertLessEqual(value, 1 + 1e-9)

    def test_non_finite_speed_falls_back_to_unit_speed(self):
        # The validator rejects infinite literals; the runtime fallback is
        # pinned here so a descriptor built by other means cannot NaN out.
        for speed in (float("inf"), float("-inf"), float("nan")):
            for kind in self.KINDS:
                with self.subTest(speed=speed, kind=kind):
                    with_fallback = oscillator(kind, speed=speed)
                    unit = oscillator(kind)
                    for time in (0.1, 0.5, 0.9):
                        self.assertEqual(resolve_uniform_value(with_fallback, time),
                                         resolve_uniform_value(unit, time))


class NestedSpeedIntegrationTests(unittest.TestCase):
    """An oscillator used as `speed` integrates; the closed form is exact."""

    KINDS = range(7)

    def test_integrate_simple_matches_a_direct_antiderivative(self):
        def saw_primitive(value):
            whole = math.floor(value)
            fraction = value - whole
            return whole * 0.5 + fraction * fraction * 0.5

        for speed, offset, time in ((0.6, 0.1, 0.5), (-1.3, 0, 0.75),
                                    (2.5, 0, 1), (-2, 0.5, 0.4)):
            for low, high in ((0, 1), (2, -3)):
                with self.subTest(speed=speed, offset=offset, low=low, high=high):
                    config = oscillator(2, min=low, max=high,
                                        speed=speed, offset=offset)
                    expected = (low * time + (high - low)
                                * (saw_primitive(offset + speed * time)
                                   - saw_primitive(offset)) / speed)
                    self.assertLessEqual(
                        abs(automation_runtime._integrate_simple(config, time)
                            - expected), 1e-9)

    def test_integrate_simple_at_zero_speed_is_the_frozen_anchor_times_time(self):
        # Zero speed freezes the phase at the offset, so the integral is the
        # frozen reading times elapsed time. The shape values at phase 0.25 are
        # written out here independently of the runtime rather than sampled
        # from it: sine 0.5, triangle 0.5, saw 0.25, inverted saw 0.75, square 0.
        raw_at_offset = {0: 0.5, 1: 0.5, 2: 0.25, 3: 0.75, 4: 0.0}
        for kind, raw in raw_at_offset.items():
            with self.subTest(kind=kind):
                config = oscillator(kind, speed=0, offset=0.25,
                                    min=-0.5, max=2.5)
                anchor = -0.5 + raw * 3.0
                self.assertEqual(automation_runtime._integrate_simple(config, 0), 0)
                for time in (0.37, 1):
                    with self.subTest(kind=kind, time=time):
                        self.assertLessEqual(
                            abs(automation_runtime._integrate_simple(config, time)
                                - anchor * time), 1e-12)

    def test_nested_saw_speed_matches_the_accumulated_phase(self):
        # The outer phase is the signed integral of the inner oscillator, and
        # the inner value range rescales that integral: the accumulated phase
        # is -20t + 40 * integral(inner) for the outer speed range [-20, 20].
        # The antiderivative is written out here rather than reused, including
        # whole cycles past the first wrap, so a shortcut that only covers the
        # first cycle (20t^2/2 - 20t) would not pass.
        def saw_primitive(value):
            whole = math.floor(value)
            fraction = value - whole
            return whole * 0.5 + fraction * fraction * 0.5

        def accumulated_phase(low, high, speed, offset, time):
            integral = (low * time
                        + (high - low)
                        * (saw_primitive(offset + speed * time)
                           - saw_primitive(offset)) / speed)
            return -20.0 * time + 40.0 * integral

        for low, high, speed, offset in ((0, 1, 20, 0), (0.25, 0.5, -3, 0),
                                        (0, 1, 0.5, 0.25), (2, -3, 1.5, 0)):
            outer = oscillator(2, speed=oscillator(
                2, min=low, max=high, speed=speed, offset=offset))
            for time in (0, 0.05, 0.1, 0.125, 0.25, 0.5, 0.75, 0.9, 1):
                with self.subTest(low=low, high=high, speed=speed,
                                  offset=offset, time=time):
                    expected = accumulated_phase(low, high, speed, offset, time) % 1
                    self.assertLessEqual(
                        abs(resolve_uniform_value(outer, time) - expected), 1e-9)

    def test_nested_zero_speed_phase_is_stationary(self):
        # The inner oscillator is frozen mid-shape at 0.5, so over the outer
        # speed range [-20, 20] its integral cancels the constant term exactly:
        # -20t + 40 * 0.5t == 0. Freezing it at the saw's zero crossing instead
        # would give 0.0 and scale to an outer speed of -20, which only looks
        # stationary at integer multiples of the period; the times below are
        # deliberately not integer multiples.
        inner = oscillator(2, speed=0, offset=0.5)
        self.assertEqual(resolve_uniform_value(inner, 0.37), 0.5)
        outer = oscillator(2, speed=inner)
        for time in (0, 0.025, 0.13, 0.37, 0.77, 1):
            with self.subTest(time=time):
                self.assertLessEqual(abs(resolve_uniform_value(outer, time)), 1e-12)
        # A frozen phase of zero still reads the outer offset, so this is a
        # freeze rather than a collapse onto the saw's zero crossing.
        shifted = oscillator(2, speed=inner, offset=0.25)
        self.assertLessEqual(
            abs(resolve_uniform_value(shifted, 0.77) - 0.25), 1e-12)

    def test_nested_constant_speed_range_holds_the_outer_phase(self):
        # With min == max the inner oscillator is a constant of 0.5 across the
        # speed domain, so the outer phase stays pinned at zero.
        inner = oscillator(2, min=0.5, max=0.5)
        for kind in (0, 2, 4):
            with self.subTest(kind=kind):
                outer = oscillator(kind, speed=inner)
                for time in (0, 0.2, 0.5, 0.77, 1):
                    self.assertLessEqual(
                        abs(resolve_uniform_value(outer, time)), 1e-12)

    def test_nested_non_integrable_speed_stays_bounded_and_deterministic(self):
        for inner_kind in (5, 6):
            outer = oscillator(2, speed=oscillator(inner_kind))
            with self.subTest(kind=inner_kind):
                values = [resolve_uniform_value(outer, i / 20) for i in range(21)]
                for value in values:
                    self.assertGreaterEqual(value, -1e-9)
                    self.assertLessEqual(value, 1 + 1e-9)
                self.assertEqual(values, [resolve_uniform_value(outer, i / 20)
                                          for i in range(21)])

    def test_non_finite_normalized_time_holds_the_zero_reading(self):
        # normalized_time is documented as 0..1, but a host integration bug can
        # hand over NaN/inf. floor()/fmod() raised ValueError/OverflowError for
        # kinds 1..5 and kind 0/6 leaked NaN, aborting the frame mid-graph.
        for bad_time in (float("nan"), float("inf"), float("-inf")):
            for kind in range(7):
                for speed, offset in ((1, 0), (4.25, 0.375), (-2.5, 3.5)):
                    with self.subTest(time=bad_time, kind=kind, speed=speed):
                        config = oscillator(kind, speed=speed, offset=offset)
                        resolved = resolve_uniform_value(config, bad_time)
                        self.assertEqual(resolve_uniform_value(config, 0), resolved)
                        self.assertTrue(math.isfinite(resolved))

    def test_non_finite_time_holds_t_zero_for_nested_fields(self):
        # The guard must apply before nested min/max/offset/seed descriptors
        # resolve, so a nested automation sees a usable time too.
        for bad_time in (float("nan"), float("inf")):
            for kind in range(7):
                for field in ("min", "max", "offset", "seed"):
                    with self.subTest(time=bad_time, kind=kind, field=field):
                        nested = oscillator(2, min=0, max=1)
                        config = oscillator(kind)
                        config[field] = nested
                        self.assertTrue(math.isfinite(
                            resolve_uniform_value(config, bad_time)))
                        self.assertEqual(resolve_uniform_value(config, 0),
                                         resolve_uniform_value(config, bad_time))

    def test_unhashable_osc_kind_holds_the_minimum_instead_of_raising(self):
        # `oscType` indexed a raw dict; a list/dict/set/bytearray raised
        # TypeError out of resolve_uniform_value and aborted the frame.
        for kind in ([], {}, set(), bytearray(b"x"), ["a"], {"a": 1}):
            with self.subTest(value=type(kind).__name__):
                config = oscillator(0, min=0.25, max=1)
                config["oscType"] = kind
                self.assertEqual(0.25, resolve_uniform_value(config, 0.0))
        self.assertEqual(1, resolve_uniform_value(oscillator(0, min=0, max=1), 0.5))

    def test_extreme_finite_phase_terms_stay_finite_instead_of_raising(self):
        # speed/offset/seed are finite and individually accepted, but
        # time * 1e308 overflows to inf, and inf reaches floor()/fmod()/sin().
        # Every kind must hold a reading instead of raising out of the frame.
        for field, value in (("speed", 1e308), ("speed", -1e308),
                             ("offset", 1e308), ("offset", -1e308),
                             ("seed", 1e308), ("seed", -1e308)):
            for kind in self.KINDS:
                with self.subTest(field=field, value=value, kind=kind):
                    config = oscillator(kind)
                    config[field] = value
                    for time in (0.1, 2.0, 1e6):
                        resolved = resolve_uniform_value(config, time)
                        self.assertTrue(math.isfinite(resolved))
                        self.assertGreaterEqual(resolved, -1e-9)
                        self.assertLessEqual(resolved, 1 + 1e-9)

    def test_nested_overflowing_field_holds_a_finite_reading_for_every_kind(self):
        # `seed`/`min`/`max`/`offset`/`speed` accept a nested automation, and a
        # nested descriptor with a finite but overflowing min/max span resolves
        # to nan/inf. Kind 6 then died in math.fmod/floor on the seed
        # (ValueError), and the other kinds leaked that nan/inf into the outer
        # sample. Each field must fall back to its literal default instead.
        overflow = oscillator(0, min=-1e308, max=1e308)
        defaults = {"min": 0, "max": 1, "offset": 0, "seed": 1, "speed": 1}
        self.assertTrue(math.isinf(resolve_uniform_value(overflow, 0.5)))
        for kind in self.KINDS:
            for field in ("min", "max", "offset", "seed", "speed"):
                with self.subTest(kind=kind, field=field):
                    nested = oscillator(kind)
                    nested[field] = dict(overflow)
                    literal = oscillator(kind)
                    literal[field] = defaults[field]
                    for time in (0.0, 0.5, 1.0):
                        resolved = resolve_uniform_value(nested, time)
                        self.assertTrue(math.isfinite(resolved))
                        self.assertGreaterEqual(resolved, -1e-9)
                        self.assertLessEqual(resolved, 1 + 1e-9)
                        if field != "speed":
                            # speed selects the integration path, so only the
                            # value fields must reproduce the literal reading.
                            self.assertEqual(resolve_uniform_value(literal, time),
                                             resolved)

    def test_integer_beyond_float_range_holds_the_fallback(self):
        # _finite_number called math.isfinite() directly, which raises
        # OverflowError for an integer literal past ~1.8e308, so a hostile
        # descriptor aborted the frame from inside the finiteness check itself.
        oversize = 10 ** 400
        defaults = {"min": 0, "max": 1, "offset": 0, "seed": 1, "speed": 1}
        for kind in self.KINDS:
            for field in ("min", "max", "offset", "seed", "speed"):
                with self.subTest(kind=kind, field=field):
                    config = oscillator(kind)
                    config[field] = oversize
                    literal = oscillator(kind)
                    literal[field] = defaults[field]
                    for time in (0.0, 0.25, 0.5, 1.0):
                        self.assertEqual(resolve_uniform_value(literal, time),
                                         resolve_uniform_value(config, time))

    def test_overflowing_min_max_span_is_refused_by_the_int_guard(self):
        # min/max are finite, but minimum + raw * (maximum - minimum) overflows
        # to inf. The discrete-int guard is the backstop that keeps a
        # non-finite reading out of an integer parameter.
        for kind in self.KINDS:
            for span in ((-1e308, 1e308), (-1.5e308, 1.5e308)):
                with self.subTest(kind=kind, span=span):
                    config = oscillator(kind, min=span[0], max=span[1])
                    with self.assertRaises(ValueError):
                        resolve_uniform_value(config, 0.5, {"type": "int"})


if __name__ == "__main__":
    unittest.main()
