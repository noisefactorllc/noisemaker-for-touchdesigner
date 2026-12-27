"""Non-finite components in numeric array parameters (2.x S002).

2.x reference behaviour (pre.27 S002): a numeric parameter rejects a non-finite
component with `requires a finite number` and falls back to the parameter's own
default. celShading().lightDirection defaults to [0.5, 0.5, 1]; media()'s
imageSize (vec2) defaults to [1024, 1024]. The rule covers a component in any
position, of any numeric array parameter, and an array held in a `let` (the JSON
clone turns the non-finite number into null, so it reads `got null`). One
diagnostic is reported per non-finite component; a non-numeric element is a
single separate error and is not reported twice. A wholly finite array keeps
every supplied value.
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

DEFAULT = [0.5, 0.5, 1]
MEDIA_DEFAULT = [1024, 1024]
COLOR_DEFAULT = [0, 0, 0]


class TestNonFiniteVector(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def source(self, argument, declarations=''):
        return ('search synth, filter\n'
                + declarations
                + 'noise().celShading(lightDirection: ' + argument + ').write(o0)\n'
                + 'render(o0)\n')

    def media_source(self, argument):
        return ('search synth, filter\n'
                + 'media(imageSize: ' + argument + ').write(o0)\n'
                + 'render(o0)\n')

    def color_source(self, argument):
        return ('search synth, filter\n'
                + 'noise().celShading(edgeColor: ' + argument + ').write(o0)\n'
                + 'render(o0)\n')

    def pass_uniforms(self, source, func, key):
        graph = compile_graph(source, self.registry)
        values = [p['uniforms'][key] for p in graph['passes'] if p.get('func') == func]
        self.assertTrue(values, 'no %s() pass in %r'
                        % (func, [p.get('func') for p in graph['passes']]))
        return values

    def uniforms(self, argument, declarations=''):
        # celShading emits color, edges and blend passes; every pass carries the
        # same lightDirection, so a whole-parameter fallback has to reach all
        # three, not just the first.
        values = self.pass_uniforms(self.source(argument, declarations),
                                    'celShading', 'lightDirection')
        self.assertEqual(3, len(values), 'celShading() passes: %r' % values)
        return values

    def diagnostics_of(self, source):
        validated = validate(parse(lex(source), self.registry), self.registry)
        return [(d['code'], d['message'], d['identifier']) for d in validated['diagnostics']]

    def diagnostics(self, argument, declarations=''):
        return self.diagnostics_of(self.source(argument, declarations))

    def assert_fallback(self, values, default):
        for value in values:
            self.assertEqual(default, value)
            self.assertEqual(len(default), len(value))

    def assert_rejected(self, argument, got, identifier, declarations=''):
        self.assert_fallback(self.uniforms(argument, declarations), DEFAULT)
        # One diagnostic per non-finite numeric component; its message carries
        # the numeric text, and its identifier follows the port's own
        # convention (a NaN or null-cloned number has no text to quote, so the
        # identifier is the `[Number]` type tag).
        self.assertEqual(
            [('S002', "Argument out of range for 'lightDirection' in celShading()"
                      ' (got %s, requires a finite number)' % got, identifier)],
            self.diagnostics(argument, declarations))

    def test_nonfinite_first_component_falls_back_to_default(self):
        self.assert_rejected('vec3(1 / 0, 0, 0)', 'Infinity', 'Infinity')

    def test_nonfinite_component_after_the_first_position_is_rejected(self):
        # The diagnostic is per component: a finite position 0 must not let a
        # non-finite middle component through.
        self.assert_rejected('vec3(0.1, 1 / 0, 0.3)', 'Infinity', 'Infinity')

    def test_nonfinite_last_component_is_rejected(self):
        self.assert_rejected('vec3(0.1, 0.2, 0 / 0)', 'NaN', '[Number]')

    def test_array_literal_with_nonfinite_component_is_rejected(self):
        self.assert_rejected('[1 / 0, 0, 0]', 'Infinity', 'Infinity')

    def test_array_literal_with_nonfinite_middle_component_is_rejected(self):
        self.assert_rejected('[0.1, 1 / 0, 0.3]', 'Infinity', 'Infinity')

    def test_vec2_with_nonfinite_later_component_is_rejected(self):
        # A vec2 array parameter is covered too: the rank does not gate the
        # check.
        source = self.media_source('[512, 1 / 0]')
        self.assert_fallback(self.pass_uniforms(source, 'media', 'imageSize'), MEDIA_DEFAULT)
        self.assertEqual(
            [('S002', "Argument out of range for 'imageSize' in media()"
                      ' (got Infinity, requires a finite number)', 'Infinity')],
            self.diagnostics_of(source))

    def test_vec2_call_with_nonfinite_later_component_is_rejected(self):
        # `vec2(x, y)` on a vec2 parameter is the same component array as the
        # literal form, so a non-finite second component is rejected there too.
        source = self.media_source('vec2(512, 1 / 0)')
        self.assert_fallback(self.pass_uniforms(source, 'media', 'imageSize'), MEDIA_DEFAULT)
        self.assertEqual(
            [('S002', "Argument out of range for 'imageSize' in media()"
                      ' (got Infinity, requires a finite number)', 'Infinity')],
            self.diagnostics_of(source))

    def test_vec2_call_with_two_nonfinite_components_reports_two_diagnostics(self):
        source = self.media_source('vec2(1 / 0, 0 / 0)')
        self.assert_fallback(self.pass_uniforms(source, 'media', 'imageSize'), MEDIA_DEFAULT)
        self.assertEqual(
            [('S002', "Argument out of range for 'imageSize' in media()"
                      ' (got Infinity, requires a finite number)', 'Infinity'),
             ('S002', "Argument out of range for 'imageSize' in media()"
                      ' (got NaN, requires a finite number)', '[Number]')],
            self.diagnostics_of(source))

    def test_color_array_with_nonfinite_later_component_is_rejected(self):
        source = self.color_source('[0, 1 / 0, 0]')
        self.assert_fallback(self.pass_uniforms(source, 'celShading', 'edgeColor'),
                             COLOR_DEFAULT)
        self.assertEqual(
            [('S002', "Argument out of range for 'edgeColor' in celShading()"
                      ' (got Infinity, requires a finite number)', 'Infinity')],
            self.diagnostics_of(source))

    def test_two_nonfinite_components_report_two_diagnostics(self):
        self.assert_fallback(self.uniforms('[1 / 0, 0, 0 / 0]'), DEFAULT)
        self.assertEqual(
            [('S002', "Argument out of range for 'lightDirection' in celShading()"
                      ' (got Infinity, requires a finite number)', 'Infinity'),
             ('S002', "Argument out of range for 'lightDirection' in celShading()"
                      ' (got NaN, requires a finite number)', '[Number]')],
            self.diagnostics('[1 / 0, 0, 0 / 0]'))

    def test_non_numeric_element_is_reported_once(self):
        # A non-number element has its own message and must not also raise the
        # non-finite diagnostic; it does not force the parameter default.
        for value in self.uniforms('[true, 0, 0]'):
            self.assertEqual([0, 0.0, 0.0], value)
        self.assertEqual(
            [('S002', "Array element must be a number for 'lightDirection' in celShading()",
              'true')],
            self.diagnostics('[true, 0, 0]'))

    def test_let_bound_array_keeps_the_cloned_null_component(self):
        # The let clone drops the non-finite value to null before this check
        # runs, so the element is no longer a non-finite number: no S002, and
        # the null survives to the binder as test_null_expansion.py requires.
        self.assert_fallback(self.uniforms('x', 'let x = [1 / 0, 0, 0]\n'),
                             [None, 0, 0])
        self.assertEqual([], self.diagnostics('x', 'let x = [1 / 0, 0, 0]\n'))

    def test_let_bound_vector_call_reports_the_cloned_null(self):
        self.assert_rejected('x', 'null', '[Number]', 'let x = vec3(1 / 0, 0, 0)\n')

    def test_finite_vector_keeps_supplied_values(self):
        for value in self.uniforms('vec3(0.1, 0.2, 0.3)'):
            self.assertEqual([0.1, 0.2, 0.3], value)
            for got, want in zip(value, (0.1, 0.2, 0.3)):
                self.assertTrue(math.isfinite(got))
                self.assertEqual(want, got)
        self.assertEqual([], self.diagnostics('vec3(0.1, 0.2, 0.3)'))

    def test_finite_array_literal_keeps_supplied_values(self):
        for value in self.uniforms('[0.1, 0.2, 0.3]'):
            self.assertEqual([0.1, 0.2, 0.3], value)
        self.assertEqual([], self.diagnostics('[0.1, 0.2, 0.3]'))


if __name__ == '__main__':
    unittest.main()
