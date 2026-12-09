#!/usr/bin/env python3
"""Dimension resolution and engine-global regressions.

Mirrors the reference engine's own `Pipeline - Func texture dimensions` test
(introduced with the nonnumeric-dimension guard, upstream 8ad2bf56): Func
wrappers and other nonnumeric authored values in texture-spec dimensions must
never execute a callback or allocate a NaN size — the runtime falls back to the
spec's numeric default (or paramDefault with its transforms).

The engine-global checks pin `aspectInv`/`invFullResolution` (reference/04
§10.1), the CPU-computed reciprocals shaders multiply by instead of dividing.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "td"))

from noisemaker.runtime.dim import resolve_dimension, resolve_viewport  # noqa: E402
from noisemaker.runtime.engine_uniforms import engine_uniforms  # noqa: E402


class FuncWrapper:
    """A Func value like the reference's `{fn, min, max}` UI wrapper."""

    def __init__(self):
        self.fn = lambda: (_ for _ in ()).throw(
            AssertionError("Texture allocation must not execute Func callbacks"))
        self.min = 1
        self.max = 64


class ResolveDimensionTests(unittest.TestCase):
    def test_func_values_fall_back_to_authored_numeric_defaults(self):
        wrapper = FuncWrapper()
        cases = [
            ({'screenDivide': 'zoom_chain_0', 'default': 32},
             {'zoom_chain_0': wrapper}, 8),
            ({'param': 'stateSize_node_1', 'default': 256},
             {'stateSize_node_1': wrapper}, 256),
            ({'param': 'volumeSize_chain_0', 'default': 64},
             {'volumeSize_chain_0': wrapper}, 64),
            ({'param': 'volumeSize_chain_0', 'power': 2, 'default': 4096},
             {'volumeSize_chain_0': wrapper}, 4096),
            ({'param': 'size', 'paramDefault': 3, 'multiply': 2, 'power': 2},
             {'size': wrapper}, 36),
            ({'screenDivide': 'zoom_chain_0', 'default': 32},
             {'zoom_chain_0': 16}, 16),
            ({'param': 'stateSize_node_1', 'default': 256},
             {'stateSize_node_1': 128}, 128),
            ({'param': 'volumeSize_chain_0', 'power': 2, 'default': 4096},
             {'volumeSize_chain_0': 16}, 256),
        ]
        for spec, uniforms, expected in cases:
            self.assertEqual(resolve_dimension(spec, 256, uniforms), expected,
                             msg=f"spec={spec}")

    def test_numeric_values_still_resolve_exactly(self):
        self.assertEqual(resolve_dimension(64, 256), 64)
        self.assertEqual(resolve_dimension('screen', 256), 256)
        self.assertEqual(resolve_dimension('6.25%', 256), 16)
        self.assertEqual(resolve_dimension({'scale': 0.5}, 256), 128)

    def test_nonfinite_powers_fall_back_instead_of_raising(self):
        # `Math.pow` yields NaN for a negative base with a fractional exponent
        # and Infinity on overflow. The runtime applies the same coercion and
        # uses the authored default (or the transformed paramDefault) instead
        # of raising ValueError or OverflowError.
        self.assertEqual(
            resolve_dimension({'param': 'w', 'power': -0.5}, 1280, {'w': -2.0}), 1)
        self.assertEqual(
            resolve_dimension({'param': 'w', 'power': -0.5, 'default': 100}, 1280, {'w': -2.0}), 100)
        self.assertEqual(
            resolve_dimension({'param': 'w', 'power': 400}, 1280, {'w': 10.0}), 64)
        self.assertEqual(
            resolve_dimension({'param': 'w', 'power': 400, 'default': 100}, 1280, {'w': 10.0}), 100)
        self.assertEqual(
            resolve_dimension({'param': 'w', 'power': 2, 'paramDefault': 8}, 1280), 64)
        self.assertEqual(
            resolve_dimension({'param': 'w', 'power': -0.5}, 1280, {'w': '-4'}), 1)
        # Math.pow(±1, ±Infinity) and any NaN exponent are NaN, where Python's
        # math.pow returns 1; the unit-base and nonnumeric-exponent cases must
        # reach the same fallback.
        self.assertEqual(
            resolve_dimension({'param': 'w', 'power': float('inf'), 'default': 100},
                              1280, {'w': 1.0}), 100)
        self.assertEqual(
            resolve_dimension({'param': 'w', 'power': float('-inf'), 'default': 100},
                              1280, {'w': -1.0}), 100)
        self.assertEqual(
            resolve_dimension({'param': 'w', 'power': 'abc', 'default': 100},
                              1280, {'w': 1.0}), 100)
        self.assertEqual(
            resolve_dimension({'param': 'w', 'power': float('inf')}, 1280, {'w': 1.0}), 64)

    def test_screen_divide_coerces_numeric_strings_and_guards_zero(self):
        # `Number()` coercion makes a numeric-string divisor divide like a
        # number; a zero or nonnumeric divisor falls back to the authored
        # default (or 1) instead of raising TypeError or ZeroDivisionError.
        self.assertEqual(resolve_dimension({'screenDivide': 'sd'}, 1280, {'sd': '2'}), 640)
        self.assertEqual(resolve_dimension({'screenDivide': 'sd'}, 1280, {'sd': '3'}), 427)
        self.assertEqual(resolve_dimension({'screenDivide': 'sd'}, 1280, {'sd': 0}), 1280)
        self.assertEqual(resolve_dimension({'screenDivide': 'sd'}, 1280, {'sd': 0.0}), 1280)
        self.assertEqual(
            resolve_dimension({'screenDivide': 'sd', 'default': 4}, 1280, {'sd': 0}), 320)
        self.assertEqual(resolve_dimension({'screenDivide': 'sd'}, 1280, {'sd': 'abc'}), 1280)

    def test_viewport_origins_can_resolve_to_zero(self):
        self.assertEqual(resolve_dimension(0, 256, minimum=0), 0)
        self.assertEqual(resolve_dimension('0%', 256, minimum=0), 0)
        self.assertEqual(resolve_dimension({'param': 'origin'}, 256, {'origin': 0}, minimum=0), 0)
        self.assertEqual(resolve_dimension(-3, 256, minimum=0), 0)
        self.assertEqual(resolve_dimension(0, 256), 1)

    def test_scale_clamp_max_still_resolves_with_viewport_minimum(self):
        spec = {'scale': 0.5, 'clamp': {'max': 30}}
        self.assertEqual(resolve_dimension(spec, 256), 30)
        self.assertEqual(resolve_dimension(spec, 256, minimum=0), 30)

    def test_viewport_uses_current_uniforms_and_zero_default_origin(self):
        spec = {
            'x': {'param': 'left', 'default': 0},
            'y': None,
            'width': {'param': 'volumeSize', 'default': 64},
            'height': {'param': 'volumeSize', 'power': 2, 'default': 4096},
        }
        self.assertEqual(resolve_viewport(spec, 256, 128, {'left': 0, 'volumeSize': 16}),
                         {'x': 0, 'y': 0, 'w': 16, 'h': 256})

    def test_numeric_viewport_box_keeps_legacy_float_coordinates(self):
        box = {'x': 0.5, 'y': -0.5, 'w': 7.25, 'h': 3.5}
        self.assertEqual(resolve_viewport(box, 256, 128), box)


class EngineUniformReciprocalsTests(unittest.TestCase):
    def test_reciprocals_default_to_the_resolution(self):
        g = engine_uniforms(256, 192, 0.25)
        self.assertEqual(g['aspect'], 256 / 192)
        self.assertEqual(g['aspectInv'], 192 / 256)
        self.assertEqual(g['invFullResolution'], [1.0 / 256.0, 1.0 / 192.0])

    def test_reciprocals_follow_full_resolution_when_tiling(self):
        g = engine_uniforms(256, 256, 0.25, full_resolution=(1024, 512))
        self.assertEqual(g['fullResolution'], [1024.0, 512.0])
        self.assertEqual(g['aspect'], 2.0)
        self.assertEqual(g['aspectInv'], 0.5)
        self.assertEqual(g['invFullResolution'], [1.0 / 1024.0, 1.0 / 512.0])

    def test_names_register_the_reciprocals_as_engine_supplied(self):
        from noisemaker.runtime.engine_uniforms import ENGINE_UNIFORM_NAMES
        self.assertIn('aspectInv', ENGINE_UNIFORM_NAMES)
        self.assertIn('invFullResolution', ENGINE_UNIFORM_NAMES)


if __name__ == '__main__':
    unittest.main()
