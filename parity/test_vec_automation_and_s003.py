"""Unit tests for vec3 automation components and undefined vec/color identifiers."""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402


class VecAutomationAndUndefinedIdentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def _validate(self, source, registry=None):
        reg = registry or self.registry
        return validate(parse(lex(source), reg), reg)

    def test_vec3_replaces_automation_components_with_zero_and_warns_s002(self):
        for expr in (
            'osc()',
            'midi(channel: 1)',
            'audio(band: low)',
        ):
            with self.subTest(expr=expr):
                src = (
                    'search synth, render\n'
                    f'noise().renderLandscape3d(lightDirection: vec3({expr}, 0.25, 0.5)).write(o0)\n'
                    'render(o0)\n'
                )
                out = self._validate(src)
                self.assertEqual(
                    [(d['code'], d['severity']) for d in out['diagnostics']],
                    [('S002', 'warning')],
                )
                self.assertEqual(
                    out['plans'][0]['chain'][1]['args']['lightDirection'], [0, 0.25, 0.5])

                graph = compile_graph(src, self.registry)
                values = [
                    p['uniforms']['lightDirection'] for p in graph['passes']
                    if 'lightDirection' in (p.get('uniforms') or {})
                ]
                self.assertTrue(values)
                for value in values:
                    self.assertEqual(value, [0, 0.25, 0.5])

    def test_vec3_replaces_let_bound_automation_component_with_zero_and_warns_s002(self):
        src = (
            'search synth, render\n'
            'let r = osc(min: 0.2, max: 0.8)\n'
            'noise().renderLandscape3d(lightDirection: vec3(r, 0.25, 0.5)).write(o0)\n'
            'render(o0)\n'
        )
        out = self._validate(src)
        self.assertEqual(
            [(d['code'], d['severity']) for d in out['diagnostics']], [('S002', 'warning')])
        self.assertEqual(out['plans'][0]['chain'][1]['args']['lightDirection'], [0, 0.25, 0.5])

    def test_vec3_and_vec4_reject_nonfinite_components_with_s002(self):
        vec3_src = (
            'search synth, render\n'
            'noise().renderLandscape3d(lightDirection: vec3(1 / 0, 0, 0)).write(o0)\n'
            'render(o0)\n'
        )
        out3 = self._validate(vec3_src)
        self.assertEqual(len(out3['diagnostics']), 1)
        self.assertEqual(out3['diagnostics'][0]['code'], 'S002')
        self.assertIn('(got Infinity, requires a finite number)', out3['diagnostics'][0]['message'])
        self.assertEqual(out3['plans'][0]['chain'][1]['args']['lightDirection'], [-0.4, 0.85, 0.6])

        reg = EffectRegistry.load_from_directory()
        reg.register({
            'format': 'noisemaker-portable-effect',
            'version': 2,
            'name': 'Vec4Probe',
            'namespace': 'user',
            'func': 'vec4Probe',
            'globals': {
                'v4': {'type': 'vec4', 'default': [0.25, 0.5, 0.75, 1.0], 'uniform': 'v4'},
            },
            'passes': [{'name': 'main', 'program': 'main', 'inputs': {}, 'outputs': {'fragColor': 'outputTex'}}],
        })
        reg._ops['user.vec4Probe'].args[0].type = 'vec4'
        vec4_src = 'search user\nvec4Probe(v4: vec4(1 / 0, 0, 0, 1)).write(o0)\nrender(o0)\n'
        out4 = self._validate(vec4_src, reg)
        self.assertEqual(len(out4['diagnostics']), 1)
        self.assertEqual(out4['diagnostics'][0]['code'], 'S002')
        self.assertIn('(got Infinity, requires a finite number)', out4['diagnostics'][0]['message'])
        self.assertEqual(out4['plans'][0]['chain'][0]['args']['v4'], [0.25, 0.5, 0.75, 1.0])

    def test_undefined_identifiers_use_the_default_on_vec3_vec4_and_color(self):
        vec3_src = (
            'search synth, render\n'
            'noise().renderLandscape3d(lightDirection: nopeVar).write(o0)\n'
            'render(o0)\n'
        )
        out3 = self._validate(vec3_src)
        self.assertEqual(out3['diagnostics'], [])
        self.assertEqual(
            out3['plans'][0]['chain'][1]['args']['lightDirection'], [-0.4, 0.85, 0.6])
        compile_graph(vec3_src, self.registry)

        color_src = 'search synth\nsolid(color: %s).write(o0)\nrender(o0)\n'
        out_color = self._validate(color_src % 'nopeColor')
        self.assertEqual(out_color['diagnostics'], [])
        default_color = self._validate('search synth\nsolid().write(o0)\nrender(o0)\n')
        self.assertEqual(
            out_color['plans'][0]['chain'][0]['args']['color'],
            default_color['plans'][0]['chain'][0]['args']['color'])
        compile_graph(color_src % 'nopeColor', self.registry)

        reg = EffectRegistry.load_from_directory()
        reg.register({
            'format': 'noisemaker-portable-effect',
            'version': 2,
            'name': 'Vec4Probe',
            'namespace': 'user',
            'func': 'vec4Probe',
            'globals': {
                'v4': {'type': 'vec4', 'default': [0.25, 0.5, 0.75, 1.0], 'uniform': 'v4'},
            },
            'passes': [{'name': 'main', 'program': 'main', 'inputs': {}, 'outputs': {'fragColor': 'outputTex'}}],
        })
        reg._ops['user.vec4Probe'].args[0].type = 'vec4'
        vec4_src = 'search user\nvec4Probe(v4: nopeVec4).write(o0)\nrender(o0)\n'
        out4 = self._validate(vec4_src, reg)
        self.assertEqual(out4['diagnostics'], [])
        self.assertEqual(out4['plans'][0]['chain'][0]['args']['v4'], [0.25, 0.5, 0.75, 1.0])
        compile_graph(vec4_src, reg)

    def test_state_value_identifiers_use_the_default_on_vec3_and_color(self):
        vec3_state = self._validate(
            'search synth, render\nnoise().renderLandscape3d(lightDirection: time).write(o0)\nrender(o0)\n'
        )
        self.assertEqual(vec3_state['diagnostics'], [])
        self.assertEqual(
            vec3_state['plans'][0]['chain'][1]['args']['lightDirection'], [-0.4, 0.85, 0.6])
        color_state = self._validate('search synth\nsolid(color: time).write(o0)\nrender(o0)\n')
        self.assertEqual(color_state['diagnostics'], [])


if __name__ == '__main__':
    unittest.main()
