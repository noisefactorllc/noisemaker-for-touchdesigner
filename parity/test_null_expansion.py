"""Explicit null arguments must survive graph expansion."""

import json
import math
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'td'))

from noisemaker.compiler import compile_dsl
from noisemaker.compiler.dsl_compiler import CompileError
from noisemaker.compiler.lang.effect_registry import EffectRegistry
from noisemaker.compiler.lang.expander import expand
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
                ('noise().adjust(brightness: x)', 'adjust', 'brightness'),
                ('noise().adjust(rotation: x)', 'adjust', 'rotation'),
            ):
                with self.subTest(expression=expression, parameter=parameter):
                    graph = self.compile(call, 'let x = %s\n' % expression)
                    uniforms = self.effect_pass(graph, effect)['uniforms']
                    self.assertIn(parameter, uniforms)
                    self.assertIsNone(uniforms[parameter])
            # Discrete int parameter rejects non-finite let binding with S016.
            with self.subTest(expression=expression, parameter='speed'):
                with self.assertRaises(CompileError) as ctx:
                    self.compile('noise(speed: x)', 'let x = %s\n' % expression)
                self.assertEqual(['S016'], [d['code'] for d in ctx.exception.diagnostics])

    def test_null_define_omits_program_suffix_and_normalizes_pass_value(self):
        # 2.x validator rejects non-finite int loopOffset with S016.
        for expression in ('1 / 0', '-1 / 0', '0 / 0'):
            with self.subTest(expression=expression):
                with self.assertRaises(CompileError) as ctx:
                    self.compile('noise(loopOffset: x)', 'let x = %s\n' % expression)
                self.assertEqual(['S016'], [d['code'] for d in ctx.exception.diagnostics])
        # Expander still omits suffix and normalizes an explicit null define to 0.
        reg = EffectRegistry.load_from_directory()
        plan = {
            'plans': [{'chain': [{'op': 'synth.noise', 'args': {'loopOffset': None}, 'from': None, 'temp': 0}],
                       'write': {'kind': 'output', 'name': 'o0'}, 'write3d': None, 'final': 0, 'states': []}],
            'render': 'o0',
        }
        render_pass = expand(plan, reg)['passes'][0]
        self.assertNotIn('__LOOP_OFFSET_', render_pass['program'])
        self.assertEqual(0, render_pass['defines']['LOOP_OFFSET'])
        self.assertNotIn('loopOffset', render_pass['uniforms'])

    def test_negative_zero_clone_survives_expansion_without_a_diagnostic(self):
        # -0 is finite, so the clone keeps its sign (no S002/S016) and the graph
        # must carry -0.0 into the uniform and into the packed vec4 payload.
        graph = self.compile('noise().adjust(rotation: x, brightness: x)', 'let x = -0\n')
        adjust = self.effect_pass(graph, 'adjust')
        for parameter in ('rotation', 'brightness'):
            value = adjust['uniforms'][parameter]
            self.assertEqual(0, value)
            self.assertEqual(-1, math.copysign(1, value))
        packed = uniform_binder.pack_uniforms_with_layout(
            {'rotation': adjust['uniforms']['rotation']},
            {'rotation': {'slot': 0, 'components': 'x'}})
        self.assertEqual(0.0, packed[0])
        self.assertEqual(-1, math.copysign(1, packed[0]))
        self.assertEqual(4, len(packed))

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
        graph = self.compile('noise().adjust(brightness: x)', 'let x = 1 / 0\n')
        value = self.effect_pass(graph, 'adjust')['uniforms']['brightness']
        target = SimpleNamespace(par=SimpleNamespace())
        self.assertEqual(1, uniform_binder.bind_uniforms(target, {'brightness': value}))
        self.assertEqual('brightness', target.par.vec0name)
        self.assertEqual(0, target.par.vec0valuex)

    def test_nested_call_keeps_null_uniform_and_none_surface_default(self):
        # A call used as a surface argument is expanded through the same body as
        # a top-level call, so its null-cloned uniform must stay null on both
        # passes, and an explicit `none` surface must match the omitted default.
        graph = self.compile('remap(zoneCount: 1, zone0Tex: noise().adjust(brightness: x),'
                             ' zone0_bounds: [0,0,1,1]).write(o0)', 'let x = 0 / 0\n')
        self.assertIsNone(self.effect_pass(graph, 'adjust')['uniforms']['brightness'])
        self.assertIsNone(self.effect_pass(graph, 'remap')['uniforms']['brightness'])
        explicit = self.compile('remap(zoneCount: 1, zone0Tex: none,'
                                ' zone0_bounds: [0,0,1,1]).write(o0)')
        omitted = self.compile('remap(zoneCount: 1, zone0_bounds: [0,0,1,1]).write(o0)')
        self.assertEqual(self.effect_pass(omitted, 'remap')['inputs'],
                         self.effect_pass(explicit, 'remap')['inputs'])
        self.assertEqual('none', self.effect_pass(explicit, 'remap')['inputs']['zone0_tex'])

    def test_layout_pack_leaves_a_null_scalar_lane_at_zero_without_shifting_neighbours(self):
        # A null scalar uniform (the clone of a non-finite value) leaves its
        # lane at the 0.0 the buffer was initialised with, so a later finite
        # value in the same vec4 keeps its own lane. Slot/lane math is
        # slot*4 + xyzw (reference/06 packUniformsWithLayout).
        layout = {'a': {'slot': 0, 'components': 'x'},
                  'b': {'slot': 1, 'components': 'xyzw'},
                  'c': {'slot': 2, 'components': 'y'}}
        packed = uniform_binder.pack_uniforms_with_layout(
            {'a': None, 'b': [1, 2, 3, 4], 'c': 5}, layout)
        self.assertEqual([0.0, 0.0, 0.0, 0.0, 1.0, 2.0, 3.0, 4.0, 0.0, 5.0, 0.0, 0.0], packed)
        self.assertEqual(12, len(packed))
        # Vector components go through _float_component, so a null element is
        # written as 0.0 in place instead of shortening the vector.
        self.assertEqual(0.0, uniform_binder._float_component(None))
        self.assertEqual([0.0, 2.0, 0.0, 0.0],
                         uniform_binder.pack_uniforms_with_layout(
                             {'b': [None, 2]}, {'b': {'slot': 0, 'components': 'xyzw'}}))

    def test_cloned_null_array_component_packs_as_zero_without_shifting(self):
        # A null-cloned element (inline `1 / 0` inside a `let` array) is not a
        # diagnostic: it reaches the pass as null and packs as 0.0 in its own
        # lane, so the finite neighbour keeps its position.
        graph = self.compile('media(imageSize: x)', 'let x = [1 / 0, 2]\n')
        self.assertEqual([None, 2], self.effect_pass(graph, 'media')['uniforms']['imageSize'])
        packed = uniform_binder.pack_uniforms_with_layout(
            {'imageSize': [None, 2]}, {'imageSize': {'slot': 0, 'components': 'xy'}})
        self.assertEqual([0.0, 2.0, 0.0, 0.0], packed)

    def test_matrix_components_convert_null_without_changing_finite_values(self):
        target = SimpleNamespace(par=SimpleNamespace())
        values = [None, 0, 0, 0, 1, 0, 0, 0, 1]
        with mock.patch.object(uniform_binder, '_bind_matrices') as matrices:
            uniform_binder.bind_uniforms(target, {'cubeBasis': values})
        matrices.assert_called_once_with(target, [('cubeBasis', 3, [0, 0, 0, 0, 1, 0, 0, 0, 1])])


if __name__ == '__main__':
    unittest.main()
