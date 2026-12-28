"""Non-finite inline array literals in 2.x mat3 and color parameters (S002).

2.x reference behaviour (pre.27 S002): an inline array literal with a
non-finite NUMBER component is rejected with one `requires a finite number`
diagnostic per bad component, and the parameter falls back to its own default
as a whole; a finite component is never rewritten. This pins the two array
parameters that reach larger payloads than a vec3: renderCubemap3d()'s
cubeBasis (mat3, 9 floats, default the identity matrix per
td/noisemaker/effects/render/renderCubemap3d.json) and solid()'s color
(4-channel rgba-capable color, default the neutral grey [0.5, 0.5, 0.5] per
td/noisemaker/effects/synth/solid.json). A wholly finite array keeps every
supplied value, including negative zero and a channel outside 0..1, and a
sibling parameter on the same call is untouched by another argument's
fallback.
"""
import math
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

IDENTITY = [1, 0, 0, 0, 1, 0, 0, 0, 1]
SCALED = [2, 0, 0, 0, 2, 0, 0, 0, 2]
NEUTRAL = [0.5, 0.5, 0.5]


class TestNonFiniteInlineArrays(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def cube_source(self, argument, extra=''):
        return ('search synth, synth3d, render\n'
                'noise3d(volumeSize: x32).renderCubemap3d('
                + extra + 'cubeBasis: ' + argument + ').write(o0)\n'
                + 'render(o0)\n')

    def solid_source(self, argument):
        return ('search synth, render\n'
                + 'solid(color: ' + argument + ').write(o0)\n'
                + 'render(o0)\n')

    def diagnostics_of(self, source):
        validated = validate(parse(lex(source), self.registry), self.registry)
        return [(d['code'], d['message'], d['identifier'])
                for d in validated['diagnostics']]

    def pass_uniforms(self, source, func, key):
        graph = compile_graph(source, self.registry)
        values = [p['uniforms'][key] for p in graph['passes']
                  if p.get('func') == func]
        self.assertTrue(values, 'no %s() pass in %r'
                        % (func, [p.get('func') for p in graph['passes']]))
        return values

    def assert_cube_fallback(self, argument, got, identifier):
        values = self.pass_uniforms(self.cube_source(argument),
                                    'renderCubemap3d', 'cubeBasis')
        # renderCubemap3d emits a single render pass; the fallback replaces the
        # whole matrix, not just the offending component.
        self.assertEqual(1, len(values), 'renderCubemap3d() passes: %r' % values)
        self.assertEqual(IDENTITY, values[0])
        self.assertEqual(
            [('S002', "Argument out of range for 'cubeBasis' in renderCubemap3d()"
                      ' (got %s, requires a finite number)' % got, identifier)],
            self.diagnostics_of(self.cube_source(argument)))

    def assert_solid_fallback(self, argument, got, identifier):
        values = self.pass_uniforms(self.solid_source(argument), 'solid', 'color')
        self.assertEqual(1, len(values), 'solid() passes: %r' % values)
        self.assertEqual(NEUTRAL, values[0])
        self.assertEqual(
            [('S002', "Argument out of range for 'color' in solid()"
                      ' (got %s, requires a finite number)' % got, identifier)],
            self.diagnostics_of(self.solid_source(argument)))

    # -- renderCubemap3d().cubeBasis (mat3) -------------------------------

    def test_cube_basis_nan_first_component_falls_back_to_identity(self):
        # 0 / 0 is NaN, and NaN has no text to quote, so the identifier is the
        # port's `[Number]` type tag.
        self.assert_cube_fallback('[0 / 0, 0, 0, 0, 1, 0, 0, 0, 1]',
                                  'NaN', '[Number]')

    def test_cube_basis_infinity_in_the_middle_falls_back_to_identity(self):
        # The matrix is column-major inside the literal: component 4 is the
        # middle of the array, and a finite prefix must not let it through.
        self.assert_cube_fallback('[1, 0, 0, 0, 1 / 0, 0, 0, 0, 1]',
                                  'Infinity', 'Infinity')

    def test_cube_basis_negative_infinity_last_component_falls_back(self):
        self.assert_cube_fallback('[1, 0, 0, 0, 1, 0, 0, 0, -1 / 0]',
                                  '-Infinity', '-Infinity')

    def test_every_cube_basis_position_is_checked(self):
        for index in range(9):
            with self.subTest(index=index):
                elements = [str(v) for v in IDENTITY]
                elements[index] = '1 / 0'
                self.assert_cube_fallback('[%s]' % ', '.join(elements),
                                          'Infinity', 'Infinity')

    def test_two_nonfinite_cube_basis_components_report_two_diagnostics(self):
        argument = '[1 / 0, 0, 0, 0, 0 / 0, 0, 0, 0, 1]'
        values = self.pass_uniforms(self.cube_source(argument),
                                    'renderCubemap3d', 'cubeBasis')
        self.assertEqual([IDENTITY], values)
        self.assertEqual(
            [('S002', "Argument out of range for 'cubeBasis' in renderCubemap3d()"
                      ' (got Infinity, requires a finite number)', 'Infinity'),
             ('S002', "Argument out of range for 'cubeBasis' in renderCubemap3d()"
                      ' (got NaN, requires a finite number)', '[Number]')],
            self.diagnostics_of(self.cube_source(argument)))

    def test_finite_cube_basis_identity_keeps_supplied_values(self):
        values = self.pass_uniforms(self.cube_source('[1, 0, 0, 0, 1, 0, 0, 0, 1]'),
                                    'renderCubemap3d', 'cubeBasis')
        self.assertEqual([IDENTITY], values)
        self.assertEqual([], self.diagnostics_of(
            self.cube_source('[1, 0, 0, 0, 1, 0, 0, 0, 1]')))

    def test_finite_non_identity_cube_basis_is_not_flattened_to_identity(self):
        # A finite rotation/scale must survive: falling back here would turn a
        # valid custom basis into the default and quietly change the render.
        values = self.pass_uniforms(self.cube_source('[2, 0, 0, 0, 2, 0, 0, 0, 2]'),
                                    'renderCubemap3d', 'cubeBasis')
        self.assertEqual([SCALED], values)
        self.assertEqual([], self.diagnostics_of(
            self.cube_source('[2, 0, 0, 0, 2, 0, 0, 0, 2]')))

    def test_finite_negative_zero_cube_basis_component_is_kept(self):
        # -0 is finite, so it is not a rejection and must not be normalised.
        values = self.pass_uniforms(
            self.cube_source('[1, -0, 0, 0, 1, 0, 0, 0, 1]'),
            'renderCubemap3d', 'cubeBasis')
        self.assertEqual(1, len(values))
        self.assertEqual([1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
                         [abs(v) for v in values[0]])
        self.assertEqual(-1.0, math.copysign(1.0, values[0][1]))
        self.assertEqual([], self.diagnostics_of(
            self.cube_source('[1, -0, 0, 0, 1, 0, 0, 0, 1]')))

    def test_invalid_cube_basis_leaves_a_sibling_argument_alone(self):
        argument = '[0 / 0, 0, 0, 0, 1, 0, 0, 0, 1]'
        source = self.cube_source(argument, extra='bgColor: [0.1, 0.2, 0.3], ')
        passes = [p['uniforms'] for p in compile_graph(source, self.registry)['passes']
                  if p.get('func') == 'renderCubemap3d']
        self.assertEqual(1, len(passes))
        self.assertEqual(IDENTITY, passes[0]['cubeBasis'])
        self.assertEqual([0.1, 0.2, 0.3], passes[0]['bgColor'])
        self.assertEqual(
            [('S002', "Argument out of range for 'cubeBasis' in renderCubemap3d()"
                      ' (got NaN, requires a finite number)', '[Number]')],
            self.diagnostics_of(source))

    # -- solid().color ----------------------------------------------------

    def test_solid_color_nan_falls_back_to_neutral(self):
        self.assert_solid_fallback('[0 / 0, 0.5, 0.75]', 'NaN', '[Number]')

    def test_solid_color_infinity_falls_back_to_neutral(self):
        self.assert_solid_fallback('[0.25, 1 / 0, 0.75]', 'Infinity', 'Infinity')

    def test_solid_color_negative_infinity_falls_back_to_neutral(self):
        self.assert_solid_fallback('[0.25, 0.5, -1 / 0]', '-Infinity', '-Infinity')

    def test_solid_color_rgba_alpha_position_is_checked(self):
        self.assert_solid_fallback('[0, 0, 3, 1 / 0]', 'Infinity', 'Infinity')

    def test_finite_solid_color_keeps_supplied_values(self):
        values = self.pass_uniforms(self.solid_source('[0.25, 0.5, 0.75]'),
                                    'solid', 'color')
        self.assertEqual([[0.25, 0.5, 0.75]], values)
        self.assertEqual([], self.diagnostics_of(
            self.solid_source('[0.25, 0.5, 0.75]')))

    def test_finite_solid_color_out_of_range_and_rgba_values_are_kept(self):
        # The finite check is finiteness only: an rgba literal whose channel
        # sits above 1 is still carried through untouched.
        values = self.pass_uniforms(self.solid_source('[0, 0, 3, 1]'),
                                    'solid', 'color')
        self.assertEqual([[0, 0, 3, 1]], values)
        self.assertEqual([], self.diagnostics_of(self.solid_source('[0, 0, 3, 1]')))


if __name__ == '__main__':
    unittest.main()
