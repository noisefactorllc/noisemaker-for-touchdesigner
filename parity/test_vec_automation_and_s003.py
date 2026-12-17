"""Unit tests for vec3 automation components, non-finite vec3/vec4 diagnostics, and S003 on undefined identifiers."""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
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

    def test_vec3_accepts_osc_midi_audio_components_without_diagnostics(self):
        for expr, expected_type in (
            ('osc()', 'Oscillator'),
            ('midi(channel: 1)', 'Midi'),
            ('audio(band: low)', 'Audio'),
        ):
            with self.subTest(expr=expr):
                src = (
                    'search synth, render\n'
                    f'noise().renderLandscape3d(rotation: vec3({expr}, 0, 0)).write(o0)\n'
                    'render(o0)\n'
                )
                out = self._validate(src)
                self.assertEqual([], out['diagnostics'])
                step = out['plans'][0]['chain'][1]
                rot = step['args']['rotation']
                self.assertEqual(len(rot), 3)
                self.assertIsInstance(rot[0], dict)
                self.assertEqual(rot[0]['type'], expected_type)
                self.assertEqual(rot[1], 0)
                self.assertEqual(rot[2], 0)

                # Also verify compile_graph succeeds cleanly.
                graph = compile_graph(src, self.registry)
                self.assertTrue(any(
                    isinstance((p.get('uniforms') or {}).get('rotation'), list)
                    and isinstance(p['uniforms']['rotation'][0], dict)
                    and p['uniforms']['rotation'][0].get('type') == expected_type
                    for p in graph['passes']
                ))

    def test_vec3_accepts_let_bound_automation_component(self):
        src = (
            'search synth, render\n'
            'let r = osc(min: 0.2, max: 0.8)\n'
            'noise().renderLandscape3d(rotation: vec3(r, 0, 0)).write(o0)\n'
            'render(o0)\n'
        )
        out = self._validate(src)
        self.assertEqual([], out['diagnostics'])
        rot = out['plans'][0]['chain'][1]['args']['rotation']
        self.assertEqual(rot[0]['type'], 'Oscillator')
        self.assertEqual(rot[0]['min'], 0.2)
        self.assertEqual(rot[0]['max'], 0.8)

    def test_vec3_and_vec4_reject_nonfinite_components_with_s002(self):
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
        # Note: registry maps vec4 globals to 'color' in ops unless explicitly registered as vec4;
        # test both vec3 directly and an explicit vec4 op arg spec.
        vec3_src = 'search synth, render\nnoise().renderLandscape3d(rotation: vec3(1 / 0, 0, 0)).write(o0)\nrender(o0)\n'
        out3 = self._validate(vec3_src)
        self.assertEqual(len(out3['diagnostics']), 1)
        self.assertEqual(out3['diagnostics'][0]['code'], 'S002')
        self.assertIn('(got Infinity, requires a finite number)', out3['diagnostics'][0]['message'])
        self.assertEqual(out3['plans'][0]['chain'][1]['args']['rotation'], [45, 324.73561, 330])

        # Explicitly set op arg type to 'vec4' to exercise _resolve_vec_arg(..., 4).
        reg._ops['user.vec4Probe'].args[0].type = 'vec4'
        vec4_src = 'search user\nvec4Probe(v4: vec4(1 / 0, 0, 0, 1)).write(o0)\nrender(o0)\n'
        out4 = self._validate(vec4_src, reg)
        self.assertEqual(len(out4['diagnostics']), 1)
        self.assertEqual(out4['diagnostics'][0]['code'], 'S002')
        self.assertIn('(got Infinity, requires a finite number)', out4['diagnostics'][0]['message'])
        self.assertEqual(out4['plans'][0]['chain'][0]['args']['v4'], [0.25, 0.5, 0.75, 1.0])

    def test_undefined_identifiers_emit_s003_on_vec3_vec4_and_color(self):
        vec3_src = 'search synth, render\nnoise().renderLandscape3d(rotation: nopeVar).write(o0)\nrender(o0)\n'
        out3 = self._validate(vec3_src)
        self.assertEqual(
            [(d['code'], d['severity'], d['identifier']) for d in out3['diagnostics']],
            [('S003', 'error', 'nopeVar')],
        )
        with self.assertRaises(CompileError):
            compile_graph(vec3_src, self.registry)

        color_src = 'search synth\nsolid(color: nopeColor).write(o0)\nrender(o0)\n'
        out_color = self._validate(color_src)
        self.assertEqual(
            [(d['code'], d['severity'], d['identifier']) for d in out_color['diagnostics']],
            [('S003', 'error', 'nopeColor')],
        )
        with self.assertRaises(CompileError):
            compile_graph(color_src, self.registry)

        reg = EffectRegistry.load_from_directory()
        reg.register({
            'format': 'noisemaker-portable-effect',
            'version': 2,
            'name': 'Vec4Probe',
            'namespace': 'user',
            'func': 'vec4Probe',
            'globals': {
                'v4': {'type': 'vec4', 'default': [0, 0, 0, 1], 'uniform': 'v4'},
            },
            'passes': [{'name': 'main', 'program': 'main', 'inputs': {}, 'outputs': {'fragColor': 'outputTex'}}],
        })
        reg._ops['user.vec4Probe'].args[0].type = 'vec4'
        vec4_src = 'search user\nvec4Probe(v4: nopeVec4).write(o0)\nrender(o0)\n'
        out4 = self._validate(vec4_src, reg)
        self.assertEqual(
            [(d['code'], d['severity'], d['identifier']) for d in out4['diagnostics']],
            [('S003', 'error', 'nopeVec4')],
        )
        with self.assertRaises(CompileError):
            compile_graph(vec4_src, reg)

    def test_state_value_identifier_emits_s002_not_s003_on_vec3_and_color(self):
        vec3_state = self._validate('search synth, render\nnoise().renderLandscape3d(rotation: time).write(o0)\nrender(o0)\n')
        self.assertEqual([d['code'] for d in vec3_state['diagnostics']], ['S002'])
        color_state = self._validate('search synth\nsolid(color: time).write(o0)\nrender(o0)\n')
        self.assertEqual([d['code'] for d in color_state['diagnostics']], ['S002'])


if __name__ == '__main__':
    unittest.main()
