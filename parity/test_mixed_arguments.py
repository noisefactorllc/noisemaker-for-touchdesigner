#!/usr/bin/env python3
"""GAP-052 issue 46: supported mixed positional+keyword arguments.

`solid(#ff0000, alpha: 0.5)` and `solid(alpha: 0.5, #ff0000)` must bind the same
parameters as `solid(color: #ff0000, alpha: 0.5)`. Genuine errors (unknown kwarg,
excess positional, duplicate keys) keep their behavior. A mixed call on an unknown
callee is not a syntax error: the call parses and the validator reports it.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402


def program(statement):
    return 'search synth, mixer\n' + statement + '\nrender(o0)\n'


class TestMixedArguments(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def compile(self, statement):
        return compile_graph(program(statement), self.registry)

    def uniforms(self, statement, func='solid'):
        graph = self.compile(statement)
        steps = [p for p in graph['passes'] if p.get('func') == func]
        self.assertTrue(steps, 'no %s() pass in graph' % func)
        return steps[0]['uniforms']

    def test_named_form_baseline(self):
        u = self.uniforms('solid(color: #ff0000, alpha: 0.5).write(o0)')
        self.assertEqual(u['color'], [1.0, 0.0, 0.0, 1.0])
        self.assertEqual(u['alpha'], 0.5)

    def test_positional_then_keyword_matches_named(self):
        named = self.uniforms('solid(color: #ff0000, alpha: 0.5).write(o0)')
        mixed = self.uniforms('solid(#ff0000, alpha: 0.5).write(o0)')
        self.assertEqual(mixed['color'], named['color'])
        self.assertEqual(mixed['color'], [1.0, 0.0, 0.0, 1.0])
        self.assertEqual(mixed['alpha'], 0.5)

    def test_keyword_then_positional_matches_named(self):
        named = self.uniforms('solid(color: #ff0000, alpha: 0.5).write(o0)')
        mixed = self.uniforms('solid(alpha: 0.5, #ff0000).write(o0)')
        self.assertEqual(mixed['color'], named['color'])
        self.assertEqual(mixed['alpha'], named['alpha'])

    def test_mixed_solid_without_alpha_keeps_default(self):
        u = self.uniforms('solid(#00ff00).write(o0)')
        self.assertEqual(u['color'], [0.0, 1.0, 0.0, 1.0])
        self.assertEqual(u['alpha'], 1)

    def test_nested_mixed_osc_inside_noise(self):
        u = self.uniforms('noise(octaves: osc(oscKind.sine, 0.25, max: 0.75)).write(o0)',
                          func='noise')
        octaves = u['octaves']
        self.assertEqual(octaves['type'], 'Oscillator')
        self.assertEqual(octaves['oscType'], 0)
        self.assertEqual(octaves['min'], 0.25)
        self.assertEqual(octaves['max'], 0.75)

    def test_effect_positional_then_keyword_on_second_param(self):
        # The trailing positional is the next slot no keyword filled: type is
        # filled positionally by `simplex`, so 45 lands on scaleX.
        u = self.uniforms('noise(simplex, octaves: 4, 45).write(o0)', func='noise')
        self.assertEqual(u['octaves'], 4)
        self.assertEqual(u['scaleX'], 45)

    def test_duplicate_key_last_value_wins(self):
        u = self.uniforms('solid(#ff0000, color: #00ff00).write(o0)')
        self.assertEqual(u['color'], [0.0, 1.0, 0.0, 1.0])

    def test_duplicate_keyword_last_value_wins(self):
        u = self.uniforms('solid(alpha: 0.5, alpha: 0.9).write(o0)')
        self.assertEqual(u['alpha'], 0.9)

    def test_unknown_kwarg_on_effect_still_fails(self):
        with self.assertRaises(CompileError):
            self.compile('solid(bogus: 1).write(o0)')

    def test_excess_positional_on_effect_still_fails(self):
        with self.assertRaises(CompileError):
            self.compile('solid(#ff0000, 1, 2).write(o0)')

    def test_mixed_stray_positional_after_splat_still_fails(self):
        # A mixed call is over the limit when positionals outnumber the slots
        # the cursor reached, not the parameter count: the colour splat takes
        # one positional for r/g/b, so the second one already has no slot.
        with self.assertRaises(CompileError) as ctx:
            self.compile('solid(#ff0000, 0, alpha: 0).write(o0)')
        codes = [d.get('code') for d in (ctx.exception.diagnostics or [])]
        self.assertIn('S009', codes)
        # Control: the same splat with the alpha slot still unfilled binds it.
        self.assertEqual(self.uniforms('solid(#ff0000, 0.5).write(o0)')['alpha'], 0.5)

    def test_unknown_callee_mixed_compiles_as_let(self):
        # The engine compiles the mixed call itself; only the unknown effect is
        # reported, and only once the value is written.
        self.compile('let x = probe(#ff0000, a: 1)')

    def test_unknown_callee_mixed_write_reports_unknown_effect(self):
        with self.assertRaises(CompileError) as ctx:
            self.compile('probe(#ff0000, a: 1).write(o0)')
        codes = [d.get('code') for d in (ctx.exception.diagnostics or [])]
        self.assertIn('S001', codes)
        self.assertIn("Unknown effect: 'probe'",
                      [d.get('message') for d in ctx.exception.diagnostics or []])

    def test_mixed_midi_arguments_unaffected(self):
        graph = compile_graph(
            'search synth\nsolid(alpha: midi(1, mode: midiMode.velocity, min: 0)).write(o0)\n'
            'render(o0)\n',
            self.registry,
        )
        self.assertTrue(graph['passes'])


    def test_from_keeps_mixed_mark_on_inner_call(self):
        # from() rebuilds the inner call; the mixed mark has to survive so a
        # trailing positional lands on the next unfilled slot. Without the mark
        # the 45 would bind by index and leave scaleX at its default.
        graph = self.compile(
            'from(synth, noise(simplex, octaves: 4, 45)).write(o0)')
        noise = [p for p in graph['passes'] if p.get('func') == 'noise'][0]
        self.assertEqual(noise['uniforms']['octaves'], 4)
        self.assertEqual(noise['uniforms']['scaleX'], 45)

    def test_from_keeps_mixed_colour_splat_on_inner_call(self):
        graph = self.compile(
            'from(synth, solid(#ff0000, color: #804020)).write(o0)')
        solid = [p for p in graph['passes'] if p.get('func') == 'solid'][0]
        self.assertEqual(solid['uniforms']['color'],
                         [128 / 255, 64 / 255, 32 / 255, 1.0])

    def test_saved_qualified_noise_keeps_mixed_positions(self):
        # Both lets below are noise draws at seed 7. The trailing 45 has to
        # reach scaleX in the direct call, in a plain saved let, and in a
        # saved from(synth, ...) let alike; index binding would leave scaleX
        # at its default and put 45 on the next spec slot instead.
        src = 'search synth\nseed 7\n%s\nrender(o0)\n'
        cases = {
            'direct': 'noise(simplex, octaves: 4, 45).write(o0)',
            'saved': 'let n = noise(simplex, octaves: 4, 45)\nn().write(o0)',
            'saved_qualified':
                'let n = from(synth, noise(simplex, octaves: 4, 45))\nn().write(o0)',
        }
        bindings = {}
        for label, body in cases.items():
            graph = compile_graph(src % body, self.registry)
            noise = [p for p in graph['passes'] if p.get('func') == 'noise'][0]
            bindings[label] = (noise['uniforms']['scaleX'],
                               noise['uniforms']['octaves'])
        self.assertEqual(bindings['direct'], (45.0, 4))
        self.assertEqual(bindings['saved'], bindings['direct'])
        self.assertEqual(bindings['saved_qualified'], bindings['direct'])

    def test_saved_qualified_mixed_call_keeps_diagnostics(self):
        # A same-name let and an excess trailing positional keep their
        # diagnostics whether the call is inline, saved, or saved-qualified.
        src = 'search synth\nseed 7\n%s\nrender(o0)\n'
        bodies = [
            'solid(#ff0000, 1, 2).write(o0)',
            'let n = solid(#ff0000, 1, 2)\nn().write(o0)',
            'let n = from(synth, solid(#ff0000, 1, 2))\nn().write(o0)',
            'let solid = from(synth, solid(#ff0000, 1, 2))\nsolid().write(o0)',
        ]
        for body in bodies:
            with self.assertRaises(CompileError) as ctx:
                compile_graph(src % body, self.registry)
            codes = [d.get('code') for d in (ctx.exception.diagnostics or [])]
            self.assertIn('S009', codes)

    def plan_steps(self, statement):
        src = 'search synth\nseed 7\n' + statement + '\nrender(o0)\n'
        validated = validate(parse(lex(src), self.registry), self.registry)
        return validated['plans'][0]['chain']

    def test_mixed_seed_slot_counts_only_unfilled_slots(self):
        # scaleY and scaleX are named, so the four
        # positionals fill type, octaves, seed, wrap in spec order: seed is 12,
        # not 8. `simplex` is not a numeric slot value, so the call also
        # reports S003; validate() still binds the slots under test.
        steps = self.plan_steps(
            'noise(scaleY: simplex, scaleX: simplex, 4, simplex, 12, 4).write(o0)')
        noise = steps[0]
        self.assertEqual(noise['op'], 'synth.noise')
        self.assertEqual(noise['args']['seed'], 12)
        self.assertEqual(noise['args']['type'], 4)
        self.assertEqual(noise['args']['wrap'], True)
        self.assertEqual(noise['authoredSeeds'], ['seed'])
        self.assertNotIn('inheritedSeeds', noise)

    def test_mixed_without_seed_slot_still_inherits_program_seed(self):
        # Control: the same mixed shape with the seed slot left empty, so the
        # program seed 7 is inherited (noise draws 8). The unmixed forms keep
        # their index binding: 12 at index 3 is scaleY, not seed.
        steps = self.plan_steps('noise(scaleY: 20, scaleX: 30, 4, 4).write(o0)')
        noise = steps[0]
        self.assertEqual(noise['args']['seed'], 8)
        self.assertEqual(noise['args']['octaves'], 4)
        self.assertEqual(noise['args']['scaleY'], 20)
        self.assertEqual(noise['args']['scaleX'], 30)
        self.assertNotIn('authoredSeeds', noise)
        self.assertEqual(noise['inheritedSeeds'], {'seed': True})

        unmixed = self.plan_steps('noise(4, 4, 12, 4).write(o0)')
        noise = unmixed[0]
        self.assertEqual(noise['args']['scaleX'], 12)
        self.assertEqual(noise['args']['seed'], 8)
        self.assertEqual(noise['inheritedSeeds'], {'seed': True})

        authored = self.plan_steps('noise(4, 4, 4, 4, 12).write(o0)')
        noise = authored[0]
        self.assertEqual(noise['args']['seed'], 12)
        self.assertEqual(noise['authoredSeeds'], ['seed'])

    def test_mixed_seed_slot_reaches_uniforms(self):
        # End to end: the authored seed 12 is the pass seed, and the control
        # without a seed slot renders the inherited 8.
        seeded = 'search synth\nseed 7\n%s\nrender(o0)\n'
        authored = compile_graph(
            seeded % 'noise(scaleY: 20, scaleX: 30, simplex, 4, 12, 4).write(o0)',
            self.registry)
        pass_ = [p for p in authored['passes'] if p.get('func') == 'noise'][0]
        self.assertEqual(pass_['uniforms']['seed'], 12)
        control = compile_graph(
            seeded % 'noise(scaleY: 20, scaleX: 30, 4, 4).write(o0)', self.registry)
        pass_ = [p for p in control['passes'] if p.get('func') == 'noise'][0]
        self.assertEqual(pass_['uniforms']['seed'], 8)


if __name__ == '__main__':
    unittest.main()
