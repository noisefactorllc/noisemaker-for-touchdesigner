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

import math
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "td"))

from noisemaker.runtime.dim import (  # noqa: E402
    is_dynamic_dimension, resolve_dimension, resolve_pixels,
)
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

    def test_nonfinite_powers_and_screen_divide_edge_cases(self):
        wrapper = FuncWrapper()
        # JS Math.pow(NaN, 0) === 1 must be preserved for both nonnumeric uniform and paramDefault.
        self.assertEqual(
            resolve_dimension({'param': 'n', 'power': 0, 'default': 64}, 256, {'n': wrapper}),
            1,
        )
        self.assertEqual(
            resolve_dimension({'param': 'n', 'paramDefault': wrapper, 'power': 0}, 256, {}),
            1,
        )
        # Negative base with fractional exponent -> NaN -> falls back to default / paramDefault.
        self.assertEqual(
            resolve_dimension({'param': 'n', 'power': 0.5, 'default': 64}, 256, {'n': -4}),
            64,
        )
        self.assertEqual(
            resolve_dimension({'param': 'n', 'paramDefault': 9, 'power': 0.5}, 256, {'n': -4}),
            3,
        )
        # Overflowing power -> Infinity -> falls back to default / paramDefault.
        self.assertEqual(
            resolve_dimension({'param': 'n', 'power': 1000, 'default': 128}, 256, {'n': 10}),
            128,
        )
        self.assertEqual(
            resolve_dimension({'param': 'n', 'paramDefault': 2, 'power': 3}, 256, {'n': 1e308}),
            8,
        )
        # Numeric-string screenDivide coerces via JS Number().
        self.assertEqual(
            resolve_dimension({'screenDivide': 'zoom', 'default': 4}, 256, {'zoom': '2'}),
            128,
        )
        # Zero screenDivide divides to Infinity like the reference, without ZeroDivisionError.
        self.assertEqual(
            resolve_dimension({'screenDivide': 'zoom', 'default': 4}, 256, {'zoom': 0}),
            float('inf'),
        )
        self.assertEqual(
            resolve_dimension({'screenDivide': 'zoom', 'default': 0}, 256, {'zoom': 0}),
            float('inf'),
        )
        # The fallback keeps the spec default raw: a non-numeric default divides as NaN.
        self.assertTrue(
            math.isnan(resolve_dimension({'screenDivide': 'zoom', 'default': 'slow'}, 256, {})),
        )


class DimensionEdgeCaseTests(unittest.TestCase):
    """Rounding, coercion and clamp boundaries of `resolveDimension` (reference/04 §9)."""

    def test_screen_divide_rounds_half_up_and_floors_at_one(self):
        self.assertEqual(resolve_dimension({'screenDivide': 'z', 'default': 2}, 5), 3)
        self.assertEqual(resolve_dimension({'screenDivide': 'z', 'default': 2}, 9), 5)
        self.assertEqual(resolve_dimension({'screenDivide': 'z', 'default': 2}, 1), 1)
        # screenSize 0 divides to 0 -> clamped up to 1, never 0.
        self.assertEqual(resolve_dimension({'screenDivide': 'z', 'default': 2}, 0), 1)

    def test_param_uses_floor_and_nullish_defaults(self):
        spec = {'param': 'p', 'paramDefault': 8}
        self.assertEqual(resolve_dimension(spec, 256, {'p': 63.9}), 63)
        self.assertEqual(resolve_dimension(spec, 256, {'p': '32'}), 32)
        # null is nullish -> paramDefault; 0 is NOT nullish -> floors to 1.
        self.assertEqual(resolve_dimension(spec, 256, {'p': None}), 8)
        self.assertEqual(resolve_dimension(spec, 256, {'p': 0}), 1)
        self.assertEqual(resolve_dimension({'param': 'p'}, 256), 64)

    def test_param_overflow_prefers_spec_default_over_param_default(self):
        # Infinity from an overflowed power: `spec.default` wins when authored,
        # otherwise the paramDefault transform (2**3) is re-applied.
        self.assertEqual(
            resolve_dimension({'param': 'n', 'paramDefault': 2, 'power': 3}, 256, {'n': 1e308}), 8)
        self.assertEqual(
            resolve_dimension({'param': 'n', 'paramDefault': 2, 'power': 3, 'default': 128},
                              256, {'n': 1e308}), 128)

    def test_scale_clamps_apply_after_floor(self):
        self.assertEqual(resolve_dimension({'scale': 2, 'clamp': {'max': 300}}, 256), 300)
        self.assertEqual(resolve_dimension({'scale': 0.001, 'clamp': {'min': 4}}, 256), 4)
        self.assertEqual(resolve_dimension({'scale': '0.5'}, 256), 128)

    def test_unknown_specs_fall_back_to_the_screen_axis(self):
        self.assertEqual(resolve_dimension(True, 256), 256)
        self.assertEqual(resolve_dimension(None, 256), 256)
        self.assertEqual(resolve_dimension('abc%', 256), 256)

    def test_present_but_null_param_keeps_the_transform_not_the_spec_default(self):
        # A null uniform is nullish, so it falls back to paramDefault *before*
        # the transforms; `spec.default` is reserved for an ABSENT param
        # (`uniforms[spec.param] === undefined`, reference/04 §9).
        spec = {'param': 'n', 'paramDefault': 8, 'power': 2, 'default': 1024}
        self.assertEqual(resolve_dimension(spec, 256, {'n': None}), 64)
        self.assertEqual(resolve_dimension(spec, 256, {'n': 8}), 64)
        self.assertEqual(resolve_dimension(spec, 256, {}), 1024)
        self.assertEqual(resolve_dimension(spec, 256), 1024)

        spec_mul = {'param': 'n', 'paramDefault': 16, 'multiply': 2, 'default': 7}
        self.assertEqual(resolve_dimension(spec_mul, 256, {'n': None}), 32)
        # 0 is not nullish, so it survives and the >=1 clamp applies to 0 * 2.
        self.assertEqual(resolve_dimension(spec_mul, 256, {'n': 0}), 1)
        self.assertEqual(resolve_dimension(spec_mul, 256, {}), 7)

        # Without a transform the override never applies at all, null or absent.
        plain = {'param': 'n', 'paramDefault': 8, 'default': 1024}
        self.assertEqual(resolve_dimension(plain, 256, {'n': None}), 8)
        self.assertEqual(resolve_dimension(plain, 256, {}), 8)

    def test_is_dynamic_dimension_only_treats_numbers_as_fixed(self):
        self.assertFalse(is_dynamic_dimension(64))
        self.assertFalse(is_dynamic_dimension(0.5))
        self.assertTrue(is_dynamic_dimension(True))
        self.assertTrue(is_dynamic_dimension('screen'))
        self.assertTrue(is_dynamic_dimension({'scale': 1}))
        self.assertTrue(is_dynamic_dimension(None))

    def test_resolve_pixels_never_returns_nonfinite_for_allocation(self):
        # Non-finite `screenDivide` results must be reduced to a usable size.
        self.assertEqual(resolve_pixels({'screenDivide': 'z', 'default': 0}, 256, {'z': 0}), 256)
        self.assertEqual(resolve_pixels({'screenDivide': 'z', 'default': 'slow'}, 256, {}), 256)
        self.assertEqual(resolve_pixels(10 ** 400, 256), 256)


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

    def test_render_scale_uses_js_falsy_fallback(self):
        # reference/04 §10.1: `renderScale = _renderScale || 1.0`. JS `||` is
        # falsy for NaN as well as 0/''/None, so none of these may leak through
        # as a NaN/zero multiplier into a shader.
        for falsy in (0, 0.0, None, '', float('nan')):
            g = engine_uniforms(256, 192, 0.25, render_scale=falsy)
            self.assertEqual(g['renderScale'], 1.0, msg=repr(falsy))
        self.assertEqual(engine_uniforms(256, 192, 0.25, render_scale=0.5)['renderScale'], 0.5)

    def test_names_register_the_reciprocals_as_engine_supplied(self):
        from noisemaker.runtime.engine_uniforms import ENGINE_UNIFORM_NAMES
        self.assertIn('aspectInv', ENGINE_UNIFORM_NAMES)
        self.assertIn('invFullResolution', ENGINE_UNIFORM_NAMES)


if __name__ == '__main__':
    unittest.main()
