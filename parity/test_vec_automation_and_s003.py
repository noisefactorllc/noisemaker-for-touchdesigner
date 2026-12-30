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

    def _vec4_probe_registry(self):
        reg = EffectRegistry.load_from_directory()
        reg.register({
            'format': 'noisemaker-portable-effect',
            'version': 2,
            'name': 'Vec4Probe',
            'namespace': 'user',
            'func': 'vec4Probe',
            'globals': {'v4': {'type': 'vec4', 'default': [0.25, 0.5, 0.75, 1.0], 'uniform': 'v4'}},
            'passes': [{'name': 'main', 'program': 'main', 'inputs': {},
                        'outputs': {'fragColor': 'outputTex'}}],
        })
        for arg in reg._ops['user.vec4Probe'].args:
            if arg.name == 'v4':
                arg.type = 'vec4'
        return reg

    def test_vec3_automation_is_accepted_in_every_component_position(self):
        # The arity-3 branch walks slots in order and appends each automation
        # descriptor; a slot-skipping bug would leave len(rot) != 3 or move the
        # descriptor, and a finite sibling must stay a bare number.
        for slot, expr, expected_type in ((0, 'midi(channel: 3)', 'Midi'),
                                          (1, 'audio(band: low)', 'Audio'),
                                          (2, 'osc(speed: 2)', 'Oscillator')):
            with self.subTest(slot=slot):
                components = ['0', '0', '0']
                components[slot] = expr
                src = ('search synth, render\n'
                       'noise().renderLandscape3d(rotation: vec3(%s)).write(o0)\n'
                       'render(o0)\n' % ', '.join(components))
                out = self._validate(src)
                self.assertEqual([], out['diagnostics'])
                rot = out['plans'][0]['chain'][1]['args']['rotation']
                self.assertEqual(len(rot), 3)
                self.assertIsInstance(rot[slot], dict)
                self.assertEqual(rot[slot]['type'], expected_type)
                for index in range(3):
                    if index != slot:
                        self.assertNotIsInstance(rot[index], dict)
                        self.assertEqual(rot[index], 0)

    def test_vec3_with_two_nonfinite_components_reports_one_diagnostic_each(self):
        # A non-finite number in a later slot must not be swallowed after an
        # earlier one already invalidated the parameter.
        src = ('search synth, render\n'
               'noise().renderLandscape3d(rotation: vec3(1 / 0, 0, 0 / 0)).write(o0)\n'
               'render(o0)\n')
        out = self._validate(src)
        self.assertEqual([('S002', 'Infinity'), ('S002', '[Number]')],
                         [(d['code'], d['identifier']) for d in out['diagnostics']])
        for diag in out['diagnostics']:
            self.assertIn('requires a finite number', diag['message'])
        self.assertEqual([45, 324.73561, 330],
                         out['plans'][0]['chain'][1]['args']['rotation'])

    def test_vec3_automation_component_does_not_mask_nonfinite_sibling(self):
        # An automation descriptor is not a number, so it must not satisfy the
        # finite check for its neighbours: the whole parameter still falls back.
        src = ('search synth, render\n'
               'noise().renderLandscape3d(rotation: vec3(osc(), 1 / 0, 0)).write(o0)\n'
               'render(o0)\n')
        out = self._validate(src)
        self.assertEqual([('S002', 'Infinity')],
                         [(d['code'], d['identifier']) for d in out['diagnostics']])
        self.assertIn("Argument out of range for 'rotation' in renderLandscape3d()",
                      out['diagnostics'][0]['message'])
        self.assertEqual([45, 324.73561, 330],
                         out['plans'][0]['chain'][1]['args']['rotation'])

    def test_vec4_rejects_nonfinite_in_non_first_slots(self):
        # _resolve_vec_arg(..., 4) checks every slot, not just slot 0.
        reg = self._vec4_probe_registry()
        for argument in ('vec4(0.1, 1 / 0, 0.3, 1)', 'vec4(0.1, 0.2, 0.3, 0 / 0)'):
            with self.subTest(argument=argument):
                src = ('search user\nvec4Probe(v4: %s).write(o0)\nrender(o0)\n' % argument)
                out = self._validate(src, reg)
                self.assertEqual(1, len(out['diagnostics']))
                self.assertEqual('S002', out['diagnostics'][0]['code'])
                self.assertIn('(got ', out['diagnostics'][0]['message'])
                self.assertIn('requires a finite number', out['diagnostics'][0]['message'])
                self.assertEqual([0.25, 0.5, 0.75, 1.0],
                                 out['plans'][0]['chain'][0]['args']['v4'])

    def test_vec3_nonfinite_only_in_last_slot_still_falls_back(self):
        # Slot 0 is not privileged: the last slot alone must invalidate the
        # parameter, so the walk cannot stop after the first finite component.
        for components, identifier in ((('0', '0', '1 / 0'), 'Infinity'),
                                       (('0', '0', '0 / 0'), '[Number]')):
            with self.subTest(identifier=identifier):
                src = ('search synth, render\n'
                       'noise().renderLandscape3d(rotation: vec3(%s)).write(o0)\n'
                       'render(o0)\n' % ', '.join(components))
                out = self._validate(src)
                self.assertEqual([('S002', identifier)],
                                 [(d['code'], d['identifier']) for d in out['diagnostics']])
                self.assertEqual([45, 324.73561, 330],
                                 out['plans'][0]['chain'][1]['args']['rotation'])

    def test_vec4_accepts_a_color_node_as_all_four_components(self):
        # reference/02 §6.4: a Color node feeds vec4 from node.value.slice().
        reg = self._vec4_probe_registry()
        src = 'search user\nvec4Probe(v4: #ff0000).write(o0)\nrender(o0)\n'
        out = self._validate(src, reg)
        self.assertEqual([], out['diagnostics'])
        self.assertEqual([1.0, 0.0, 0.0, 1.0], out['plans'][0]['chain'][0]['args']['v4'])

    def test_vec3_automation_with_nonfinite_field_keeps_the_descriptor(self):
        # A non-finite value inside the descriptor is not a component, so the
        # descriptor survives with its field defaulted instead of the whole
        # parameter falling back to the default rotation.
        src = ('search synth, render\n'
               'noise().renderLandscape3d(rotation: vec3(osc(speed: 1 / 0), 0, 0)).write(o0)\n'
               'render(o0)\n')
        out = self._validate(src)
        self.assertEqual([('S002', 'Infinity')],
                         [(d['code'], d['identifier']) for d in out['diagnostics']])
        rot = out['plans'][0]['chain'][1]['args']['rotation']
        self.assertEqual(rot[0]['type'], 'Oscillator')
        self.assertEqual(rot[0]['speed'], 1)
        self.assertEqual(rot[1:], [0, 0])


if __name__ == '__main__':
    unittest.main()
