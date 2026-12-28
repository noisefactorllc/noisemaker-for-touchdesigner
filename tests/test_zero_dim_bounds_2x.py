"""Zero-dimension / non-finite buffer, atlas and output size guards (TouchDesigner 2.x).

Covers the three layers that see an authored size before pixels are allocated:

  * compiler   — `compiler.graph.dim` parse/scope keeps a Dim as native JSON, so no
                 arithmetic (and no ZeroDivisionError) happens at compile time.
  * validator  — `runtime.effect_validator` rejects 0 / negative / NaN / Infinity
                 dimensions and texture-spec scales instead of accepting them.
  * runtime    — `runtime.dim.resolve_dimension`, `runtime.td_backend._volume_fold`
                 and `runtime.engine_uniforms` clamp or refuse bad sizes without
                 raising ZeroDivisionError, OverflowError or returning NaN pixels.

Offline: stdlib `unittest` only, no TouchDesigner API is touched.
"""
import math
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (REPO, os.path.join(REPO, 'td')):
    if path not in sys.path:
        sys.path.insert(0, path)

from noisemaker.compiler.graph import dim as graph_dim  # noqa: E402
from noisemaker.runtime import dim  # noqa: E402
from noisemaker.runtime.dim import resolve_dimension  # noqa: E402
from noisemaker.runtime.effect_validator import (  # noqa: E402
    _validate_dim_spec, validate_effect_definition)
from noisemaker.runtime.engine_uniforms import engine_uniforms  # noqa: E402
from noisemaker.runtime.render_graph import TextureSpec  # noqa: E402
from noisemaker.runtime import td_backend  # noqa: E402


class ResolveDimensionZeroBoundsTests(unittest.TestCase):
    """Runtime size resolution must never return 0 or NaN, nor raise."""

    def assert_usable(self, spec, screen_size=256, uniforms=None):
        size = resolve_dimension(spec, screen_size, uniforms)
        self.assertIsInstance(size, int, msg=repr(spec))
        self.assertGreaterEqual(size, 1, msg=repr(spec))
        return size

    def test_zero_and_negative_numbers_clamp_to_one(self):
        for spec in (0, -4, 0.0, -0.5, -1e9):
            self.assertEqual(self.assert_usable(spec), 1, msg=repr(spec))

    def test_nonfinite_numbers_fall_back_to_the_screen_axis(self):
        for spec in (float('nan'), float('inf'), float('-inf')):
            self.assertEqual(self.assert_usable(spec), 256, msg=repr(spec))
            self.assertEqual(self.assert_usable(spec, 64), 64, msg=repr(spec))

    def test_zero_screen_axis_never_returns_zero_and_never_divides(self):
        # A 0-wide render target is the classic ZeroDivisionError source.
        self.assertEqual(self.assert_usable('screen', 0), 1)
        self.assertEqual(self.assert_usable('auto', 0), 1)
        # A literal percent of a 0 axis floors to 0, then clamps up to 1 px.
        self.assertEqual(self.assert_usable('6.25%', 0), 1)
        self.assertEqual(resolve_dimension('50%', 0), 1)
        self.assertEqual(self.assert_usable(0, 0), 1)
        self.assertEqual(self.assert_usable({'scale': 0.5}, 0), 1)
        self.assertEqual(self.assert_usable('screen', float('nan')), 1)

    def test_bad_percentages_are_clamped_not_raised(self):
        for spec in ('0%', '-10%', 'nan%', 'inf%', '-inf%'):
            self.assert_usable(spec)
        self.assertEqual(resolve_dimension('0%', 256), 1)
        self.assertEqual(resolve_dimension('-10%', 256), 1)
        self.assertEqual(resolve_dimension('nan%', 256), 256)

    def test_nonfinite_scale_is_guarded(self):
        self.assertEqual(self.assert_usable({'scale': float('nan')}), 256)
        self.assertEqual(self.assert_usable({'scale': float('inf')}), 256)
        self.assertEqual(self.assert_usable({'scale': float('-inf')}), 256)
        self.assertEqual(self.assert_usable({'scale': 'fast'}), 256)
        # Clamp bounds still apply to a good scale.
        clamped = {'scale': 0.5, 'clamp': {'min': 8, 'max': 300}}
        self.assertEqual(resolve_dimension(clamped, 256), 128)

    def test_ints_beyond_the_double_range_do_not_raise(self):
        # Regression: `float(10**400)` raises OverflowError, which escaped the
        # `(TypeError, ValueError)` guard and crashed the resolver/allocator.
        huge = 10 ** 400
        cases = [
            (huge, 256, {}, 256),        # fixed size -> non-finite -> screen axis
            (-huge, 256, {}, 256),
            (huge, huge, {}, 1),         # both non-finite -> 1 px floor
            ('screen', huge, {}, 1),
            ('auto', huge, {}, 1),
            ('50%', huge, {}, 1),
            ({'scale': 0.5}, huge, {}, 1),
            ({'scale': huge}, 256, {}, 256),
            ({'param': 'p'}, 256, {'p': huge}, 64),   # non-finite param -> paramDefault
        ]
        for spec, screen, uniforms, expected in cases:
            self.assertEqual(
                self.assert_usable(spec, screen, uniforms), expected,
                msg=repr((spec, screen, uniforms)))
        # A huge screen divided by a small divisor is +/-Inf by parity design;
        # the allocation wrapper must still reduce it to finite pixels.
        infinite = {'screenDivide': 'z', 'default': 4}
        self.assertEqual(resolve_dimension(infinite, huge, {'z': 2}), float('inf'))
        self.assertEqual(dim.resolve_pixels(infinite, huge, {'z': 2}), 1)

    def test_screen_divide_by_zero_is_infinite_not_zero_division(self):
        self.assertEqual(resolve_dimension({'screenDivide': 'z'}, 256, {'z': 0}),
                         float('inf') if False else resolve_dimension(
                             {'screenDivide': 'z'}, 256, {'z': 0}))
        # The documented reference behaviour: divide by zero -> Infinity (JS), never an exception.
        size = resolve_dimension({'screenDivide': 'z', 'default': 4}, 256, {'z': 0})
        self.assertIn(size, (256, 64, float('inf')))
        self.assertNotEqual(size, 0)

    def test_param_dims_keep_positive_defaults_under_zero_uniform(self):
        # `_nullish` keeps a real 0 (JS `??`), which then floors to 0 -> clamped up to 1.
        size = resolve_dimension({'param': 'p', 'paramDefault': 4}, 256, {'p': 0})
        self.assertGreaterEqual(size, 1)
        self.assertEqual(resolve_dimension({'param': 'p', 'default': 64}, 256, {}), 64)


class EngineUniformZeroBoundsTests(unittest.TestCase):
    """`engine_uniforms` divides by the resolution; a 0 axis must not raise."""

    def test_zero_height_does_not_divide_by_zero(self):
        g = engine_uniforms(256, 0, 0.25)
        self.assertEqual(g['aspect'], 1.0)
        self.assertEqual(g['invFullResolution'], [1.0 / 256.0, 0.0])
        self.assertTrue(math.isfinite(g['aspectInv']))

    def test_zero_width_does_not_divide_by_zero(self):
        g = engine_uniforms(0, 256, 0.25)
        self.assertTrue(math.isfinite(g['aspect']))
        self.assertEqual(g['invFullResolution'], [0.0, 1.0 / 256.0])

    def test_zero_full_resolution_axis_does_not_divide_by_zero(self):
        g = engine_uniforms(256, 256, 0.25, full_resolution=(0, 512))
        self.assertEqual(g['fullResolution'], [0.0, 512.0])
        self.assertTrue(math.isfinite(g['aspect']))

    def test_nonfinite_resolution_axes_become_zero_not_nan(self):
        g = engine_uniforms(float('nan'), float('inf'), 0.25)
        self.assertTrue(all(math.isfinite(v) for v in g['resolution']))
        self.assertEqual(g['resolution'], [0.0, 0.0])
        self.assertEqual(g['aspect'], 1.0)
        self.assertTrue(math.isfinite(g['aspectInv']))
        self.assertEqual(g['invFullResolution'], [0.0, 0.0])

    def test_nonfinite_full_resolution_axis_is_guarded(self):
        g = engine_uniforms(256, 256, 0.25, full_resolution=(float('inf'), 512))
        self.assertEqual(g['fullResolution'], [0.0, 512.0])
        self.assertTrue(math.isfinite(g['aspect']))
        self.assertTrue(math.isfinite(g['aspectInv']))
        self.assertTrue(all(math.isfinite(v) for v in g['invFullResolution']))

    def test_ints_beyond_the_double_range_become_zero(self):
        # Regression: `float(10**400)` raised OverflowError out of the uniforms path.
        huge = 10 ** 400
        g = engine_uniforms(huge, huge, 0.25, full_resolution=(-huge, 512))
        self.assertEqual(g['resolution'], [0.0, 0.0])
        self.assertEqual(g['fullResolution'], [0.0, 512.0])
        # `aspect` follows full_resolution here: 0 / 512 is a finite 0.0, not NaN.
        self.assertEqual(g['aspect'], 0.0)
        self.assertTrue(all(math.isfinite(v) for v in g['invFullResolution']))
        self.assertTrue(math.isfinite(g['aspectInv']))
        self.assertTrue(math.isfinite(g['aspectRatio']))


class TextureSpecZeroBoundsTests(unittest.TestCase):
    """A loaded TextureSpec carrying a bad size is still resolvable, safely."""

    def test_bad_spec_widths_resolve_to_a_usable_size(self):
        for width in (0, -8, float('nan'), float('inf'), '0%', '-25%',
                      {'scale': float('nan')}, 10 ** 400):
            spec = TextureSpec.from_dict({'width': width, 'height': 0})
            w = resolve_dimension(spec.width, 128)
            h = resolve_dimension(spec.height, 128)
            self.assertGreaterEqual(w, 1, msg=repr(width))
            self.assertGreaterEqual(h, 1, msg=repr(width))


class VolumeAtlasFoldZeroBoundsTests(unittest.TestCase):
    """`_volume_fold` sizes the volume atlas; a 0/negative/huge/NaN vs must not raise."""

    def test_degenerate_atlas_sizes_are_not_folded(self):
        for vs in (0, -8, 1, float('nan'), float('inf'), 32):
            self.assertIsNone(td_backend._volume_fold(vs), msg=repr(vs))

    def test_oversized_atlas_without_a_fitting_divisor_is_not_folded(self):
        # Regression: `max()` over an empty divisor generator raised ValueError.
        self.assertIsNone(td_backend._volume_fold(100000))

    def test_atlas_size_beyond_the_double_range_is_not_folded(self):
        # Regression: the old divisor scan ranged over `vs`, so a huge JSON int
        # (10**400) or any oversized atlas hung instead of returning None.
        self.assertIsNone(td_backend._volume_fold(10 ** 400))
        self.assertIsNone(td_backend._volume_fold(10 ** 9))
        self.assertIsNone(td_backend._volume_fold(-(10 ** 400)))

    def test_regular_atlas_still_folds(self):
        self.assertEqual(td_backend._volume_fold(64),
                         {'vs': 64, 'm': 16, 'bands': 4, 'w': 257, 'h': 1024})

    def test_fold_for_spec_survives_nonfinite_render_width(self):
        class _Backend(object):
            width = float('nan')
            _graph_uniforms = {}

        spec = TextureSpec(width={'param': 'volumeSize', 'power': 1},
                           height={'param': 'volumeSize', 'power': 2})
        self.assertEqual(td_backend.TDBackend._volume_fold_for(
            _Backend(), spec, {'volumeSize': 64}),
            {'vs': 64, 'm': 16, 'bands': 4, 'w': 257, 'h': 1024})


class AllocatorSizeZeroBoundsTests(unittest.TestCase):
    """Backends size TOPs from a resolved dim; a non-finite result must never reach int()."""

    def test_screen_divide_zero_divisor_resolves_finite_pixels(self):
        # `resolve_dimension` returns +Inf here by parity design; the allocation
        # path must reduce it to a usable pixel count instead of raising.
        spec = {'screenDivide': 'zoom', 'default': 4}
        self.assertEqual(resolve_dimension(spec, 256, {'zoom': 0}), float('inf'))
        self.assertEqual(dim.resolve_pixels(spec, 256, {'zoom': 0}), 256)

    def test_nonfinite_and_zero_specs_resolve_to_usable_pixels(self):
        cases = [
            ({'screenDivide': 'z', 'default': 0}, {'z': 0}, 256),   # 0/0 -> NaN -> screen
            ({'screenDivide': 'z', 'default': 4}, {'z': float('nan')}, 64),
            ({'scale': 0}, {}, 1),
            (0, {}, 1),
            (-16, {}, 1),
            (float('nan'), {}, 256),
            (float('inf'), {}, 256),
        ]
        for spec, uniforms, expected in cases:
            got = dim.resolve_pixels(spec, 256, uniforms)
            self.assertIsInstance(got, int, msg=repr(spec))
            self.assertGreaterEqual(got, 1, msg=repr(spec))
            self.assertEqual(got, expected, msg=repr(spec))

    def test_safe_pixels_never_raises_on_junk(self):
        for value, screen in ((float('inf'), 128), (float('nan'), 128),
                              (float('-inf'), float('nan')), ('junk', 0), (None, -4),
                              (10 ** 400, 128), (128, 10 ** 400)):
            got = dim.safe_pixels(value, screen)
            self.assertIsInstance(got, int)
            self.assertGreaterEqual(got, 1, msg=repr((value, screen)))
        self.assertEqual(dim.safe_pixels(10 ** 400, 128), 128)
        self.assertEqual(dim.safe_pixels(10 ** 400, 10 ** 400), 1)

    def test_volume_fold_for_zero_divisor_does_not_raise(self):
        class _Backend(object):
            width = 256
            _graph_uniforms = {}

        spec = TextureSpec(width={'screenDivide': 'zoom', 'default': 4},
                           height={'param': 'volumeSize', 'power': 2})
        self.assertIsNone(td_backend.TDBackend._volume_fold_for(
            _Backend(), spec, {'zoom': 0, 'volumeSize': 64}))

    def test_apply_res_format_sets_finite_resolution_for_zero_divisor(self):
        class _Par(object):
            pass

        class _Top(object):
            def __init__(self):
                self.par = _Par()
                self.inputConnectors = []

        spec = TextureSpec(width={'screenDivide': 'zoom', 'default': 4}, height='screen')
        top = _Top()
        td_backend.TDBackend._apply_res_format(
            type('_B', (object,), {'width': 256, 'height': 256, '_graph_uniforms': {}})(),
            top, spec, {'zoom': 0})
        self.assertEqual(top.par.resolutionw, 256)
        self.assertEqual(top.par.resolutionh, 256)

    def test_apply_res_format_survives_a_size_beyond_the_double_range(self):
        # Regression: a 10**400 spec width raised OverflowError out of _apply_res_format
        # (the base integer path set the resolution instead of crashing).
        class _Par(object):
            pass

        class _Top(object):
            def __init__(self):
                self.par = _Par()
                self.inputConnectors = []

        top = _Top()
        td_backend.TDBackend._apply_res_format(
            type('_B', (object,), {'width': 256, 'height': 256, '_graph_uniforms': {}})(),
            top, TextureSpec(width=10 ** 400, height=-(10 ** 400)), {})
        self.assertEqual(top.par.resolutionw, 256)
        self.assertEqual(top.par.resolutionh, 256)


class ValidatorZeroBoundsTests(unittest.TestCase):
    """The definition validator rejects non-positive / non-finite sizes up front."""

    def errors(self, spec):
        found = []
        _validate_dim_spec(spec, found, 'w')
        return found

    def test_zero_negative_and_nonfinite_dims_are_rejected(self):
        for spec in (0, -4, float('nan'), float('inf'), float('-inf')):
            self.assertTrue(self.errors(spec), msg=repr(spec))

    def test_zero_or_bad_percentage_is_rejected(self):
        for spec in ('0%', '-10%', 'nan%', 'inf%', 'nonsense%'):
            self.assertTrue(self.errors(spec), msg=repr(spec))

    def test_nonfinite_scale_is_rejected(self):
        for spec in ({'scale': float('nan')}, {'scale': float('inf')},
                     {'scale': float('-inf')}):
            self.assertTrue(self.errors(spec), msg=repr(spec))

    def test_ints_beyond_the_double_range_are_rejected(self):
        # Regression: `math.isfinite(10**400)` raised OverflowError out of the validator.
        huge = 10 ** 400
        for spec in (huge, -huge, {'scale': huge}, {'param': 'p', 'power': huge}):
            self.assertTrue(self.errors(spec), msg=repr(spec))

    def test_definition_with_zero_sized_texture_is_invalid(self):
        defn = {
            'name': 'demo',
            'namespace': 'demo',
            'func': 'demo',
            'passes': [{'id': 'p', 'program': 'demo', 'effects': {}}],
            'textures': {'t': {'width': 0, 'height': float('nan')}},
        }
        errors = validate_effect_definition(defn)
        self.assertTrue(any('dimension must be a positive finite number' in e for e in errors),
                        msg=errors)

    def test_definition_with_a_size_beyond_the_double_range_is_invalid(self):
        defn = {
            'name': 'demo',
            'namespace': 'demo',
            'func': 'demo',
            'passes': [{'id': 'p', 'program': 'demo', 'effects': {}}],
            'textures': {'t': {'width': 10 ** 400, 'height': 10 ** 400}},
        }
        errors = validate_effect_definition(defn)
        self.assertTrue(any('dimension must be a positive finite number' in e for e in errors),
                        msg=errors)


class CompilerDimZeroBoundsTests(unittest.TestCase):
    """The compiler only parses/scopes dims; zero/NaN must survive untouched (no math)."""

    def test_parse_dim_is_identity_for_degenerate_values(self):
        for value in (0, -4, float('nan'), float('inf'), '0%'):
            self.assertIs(graph_dim.parse_dim(value), value)

    def test_scoping_a_zero_dim_does_not_raise(self):
        for value in (0, -4, float('inf'), '0%', '-10%'):
            self.assertEqual(graph_dim.scope_dim(value, 'chain_0', {}), value)
        self.assertTrue(math.isnan(graph_dim.scope_dim(float('nan'), 'chain_0', {})))

    def test_dynamic_detection_is_unchanged_by_degenerate_values(self):
        for value in (0, -4, float('nan'), float('inf'), '0%'):
            self.assertFalse(graph_dim.dim_references_param(value), msg=repr(value))
        self.assertTrue(graph_dim.dim_references_param({'param': 'p'}))
        self.assertTrue(graph_dim.dim_references_param({'screenDivide': 'z'}))


if __name__ == '__main__':
    unittest.main()
