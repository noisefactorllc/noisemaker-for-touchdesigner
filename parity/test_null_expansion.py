"""Explicit null arguments must survive graph expansion."""

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'td'))

from noisemaker.compiler import compile_dsl
from noisemaker.runtime import uniform_binder


class NullExpansionTests(unittest.TestCase):
    def compile(self, call, declarations=''):
        return compile_dsl('search synth, filter\n%s%s.write(o0)\nrender(o0)\n'
                           % (declarations, call))

    def effect_pass(self, graph, effect):
        return next(p for p in graph['passes'] if p.get('func') == effect)

    def test_null_uniforms_survive_nonfinite_let_bindings(self):
        for expression in ('1 / 0', '-1 / 0', '0 / 0'):
            for call, effect, parameter in (
                ('noise(speed: x)', 'noise', 'speed'),
                ('noise().adjust(brightness: x)', 'adjust', 'brightness'),
                ('noise().adjust(rotation: x)', 'adjust', 'rotation'),
            ):
                with self.subTest(expression=expression, parameter=parameter):
                    graph = self.compile(call, 'let x = %s\n' % expression)
                    uniforms = self.effect_pass(graph, effect)['uniforms']
                    self.assertIn(parameter, uniforms)
                    self.assertIsNone(uniforms[parameter])

    def test_null_define_omits_program_suffix_and_normalizes_pass_value(self):
        for expression in ('1 / 0', '-1 / 0', '0 / 0'):
            with self.subTest(expression=expression):
                graph = self.compile('noise(loopOffset: x)', 'let x = %s\n' % expression)
                render_pass = self.effect_pass(graph, 'noise')
                self.assertNotIn('__LOOP_OFFSET_', render_pass['program'])
                self.assertEqual(0, render_pass['defines']['LOOP_OFFSET'])
                self.assertNotIn('loopOffset', render_pass['uniforms'])

    def test_absent_and_finite_arguments_keep_defaults_and_values(self):
        for call, effect, parameter, expected in (
            ('noise()', 'noise', 'speed', 25),
            ('noise(speed: 5)', 'noise', 'speed', 5),
            ('noise().adjust()', 'adjust', 'brightness', 1),
            ('noise().adjust(brightness: 0)', 'adjust', 'brightness', 0),
            ('noise().adjust(rotation: -5)', 'adjust', 'rotation', -5),
        ):
            with self.subTest(call=call):
                graph = self.compile(call)
                self.assertEqual(expected, self.effect_pass(graph, effect)['uniforms'][parameter])
        for call, expected in (('noise()', 300), ('noise(loopOffset: 0)', 0)):
            with self.subTest(call=call):
                graph = self.compile(call)
                render_pass = self.effect_pass(graph, 'noise')
                self.assertEqual(expected, render_pass['defines']['LOOP_OFFSET'])
                self.assertIn('__LOOP_OFFSET_%s' % expected, render_pass['program'])

    def test_real_remap_layout_packs_cloned_null_components(self):
        huge = '1' + '0' * 400
        graph = self.compile('remap(zoneCount: 1, zone0_bounds: bounds)',
                             'let bounds = [%s, -0, 3, 4]\n' % huge)
        render_pass = self.effect_pass(graph, 'remap')
        root = Path(__file__).resolve().parents[1] / 'td' / 'noisemaker'
        definition = json.loads((root / 'effects/synth/remap.json').read_text())
        shader = (root / 'shaders/effects/synth/remap/remap.frag').read_text()
        self.assertIn('data', uniform_binder.declared_array_uniforms(shader))
        layout = definition['uniformLayout']
        packed = uniform_binder.pack_uniforms_with_layout(render_pass['uniforms'], layout)
        offset = layout['zone0_bounds']['slot'] * 4
        self.assertEqual([0, 0, 3, 4], packed[offset:offset + 4])
        self.assertEqual(uniform_binder.declared_array_uniforms(shader)['data']['length'] * 4,
                         len(packed))

    def test_vector_binding_uses_reference_null_component_defaults(self):
        graph = self.compile('solid(color: color)', 'let color = [1 / 0, 0.5, 0.25, 1 / 0]\n')
        value = self.effect_pass(graph, 'solid')['uniforms']['color']
        target = SimpleNamespace(par=SimpleNamespace())
        self.assertEqual(1, uniform_binder.bind_uniforms(target, {'color': value}))
        self.assertEqual('color', target.par.vec0name)
        self.assertEqual([0, 0.5, 0.25, 1],
                         [getattr(target.par, 'vec0' + c) for c in uniform_binder.VEC_COMPONENTS])

    def test_scalar_binding_preserves_explicit_null_as_zero(self):
        graph = self.compile('noise(speed: x)', 'let x = 1 / 0\n')
        value = self.effect_pass(graph, 'noise')['uniforms']['speed']
        target = SimpleNamespace(par=SimpleNamespace())
        self.assertEqual(1, uniform_binder.bind_uniforms(target, {'speed': value}))
        self.assertEqual('speed', target.par.vec0name)
        self.assertEqual(0, target.par.vec0valuex)

    def test_matrix_components_convert_null_without_changing_finite_values(self):
        target = SimpleNamespace(par=SimpleNamespace())
        values = [None, 0, 0, 0, 1, 0, 0, 0, 1]
        with mock.patch.object(uniform_binder, '_bind_matrices') as matrices:
            uniform_binder.bind_uniforms(target, {'cubeBasis': values})
        matrices.assert_called_once_with(target, [('cubeBasis', 3, [0, 0, 0, 0, 1, 0, 0, 0, 1])])


if __name__ == '__main__':
    unittest.main()
