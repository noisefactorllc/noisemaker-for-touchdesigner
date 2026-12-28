#!/usr/bin/env python3
"""2.x mixed positional + keyword argument contract (offline, stdlib only).

A call that mixes positionals and keywords binds each positional to the next
parameter no keyword fills (declaration order), while an explicit keyword keeps
its own slot and wins over a positional aimed at the same parameter. The rule
must hold for a call at the chain head and for a call after a dot. Duplicate
keywords keep the documented last-wins shape and bind once; unknown keywords
and leftover positionals are rejected with compiler diagnostics, not a crash.

No TouchDesigner runtime and no pytest: `python3 -m unittest` only.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402


def program(statement):
    return 'search synth, filter\n' + statement + '\nrender(o0)\n'


class TestMixedPositionalKeywordArgs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def graph(self, statement):
        return compile_graph(program(statement), self.registry)

    def uniforms(self, statement, func):
        graph = self.graph(statement)
        steps = [p for p in graph['passes'] if p.get('func') == func]
        self.assertTrue(steps, 'no %s() pass in graph' % func)
        return steps[0]['uniforms']

    def diagnostics(self, statement):
        with self.assertRaises(CompileError) as ctx:
            self.graph(statement)
        return [(d.get('code'), d.get('message'))
                for d in (ctx.exception.diagnostics or [])]

    def codes(self, statement):
        return [code for code, _msg in self.diagnostics(statement)]

    # --- non-vacuity: the chosen values differ from the registered defaults ---

    def test_mixed_bindings_are_observable_against_defaults(self):
        defaults = self.uniforms('noise().chroma().write(o0)', 'chroma')
        bound = self.uniforms(
            'noise().chroma(0.1, 0.2, feather: 0.15).write(o0)', 'chroma')
        for name, value in (('targetHue', 0.1), ('range', 0.2),
                            ('feather', 0.15)):
            self.assertEqual(bound[name], value)
            self.assertNotEqual(value, defaults[name],
                                '%s equals its default; the test would be vacuous'
                                % name)

    # --- chain head: positionals skip keyword-filled parameters ---

    def test_head_positionals_fill_next_unfilled_slots(self):
        # roll declares color(0), gain(1), speed(2). The keyword fills gain, a
        # slot past the first positional, so positionals 1 and 2 skip ahead to
        # color then speed and the trailing 0.5 reaches speed. Index binding
        # would instead land positional #2 (0.5) on gain, where the keyword
        # already wins, leaving speed at its default 1.
        u = self.uniforms('roll(gain: 0.9, #ff0000, 0.5).write(o0)', 'roll')
        self.assertEqual(u['lineColor'], [1.0, 0.0, 0.0, 1.0])
        self.assertEqual(u['gain'], 0.9)   # keyword preserved
        self.assertEqual(u['speed'], 0.5)  # positional skipped the filled slot
        default = self.uniforms('roll().write(o0)', 'roll')
        self.assertNotEqual(default['gain'], 0.9)
        self.assertNotEqual(default['speed'], 0.5)

    def test_head_keyword_then_positionals_match_named_form(self):
        named = self.uniforms(
            'roll(color: #ff0000, gain: 0.9, speed: 0.5).write(o0)', 'roll')
        mixed = self.uniforms('roll(gain: 0.9, #ff0000, 0.5).write(o0)', 'roll')
        for name in ('lineColor', 'gain', 'speed'):
            self.assertEqual(mixed[name], named[name], name)
        self.assertEqual(mixed['lineColor'], [1.0, 0.0, 0.0, 1.0])
        self.assertEqual(mixed['gain'], 0.9)
        self.assertEqual(mixed['speed'], 0.5)

    # --- after a dot: same sequential rule on a filter in a chain ---

    def test_after_dot_positionals_fill_next_unfilled_slots(self):
        u = self.uniforms(
            'noise().chroma(0.1, range: 0.3, 0.15).write(o0)', 'chroma')
        self.assertEqual(u['targetHue'], 0.1)
        self.assertEqual(u['range'], 0.3)   # keyword preserved
        self.assertEqual(u['feather'], 0.15)  # positional skipped the filled slot

    def test_after_dot_matches_named_form(self):
        named = self.uniforms(
            'noise().chroma(targetHue: 0.1, range: 0.2, feather: 0.15).write(o0)',
            'chroma')
        mixed = self.uniforms(
            'noise().chroma(0.1, 0.2, feather: 0.15).write(o0)', 'chroma')
        for name in ('targetHue', 'range', 'feather'):
            self.assertEqual(mixed[name], named[name], name)

    # --- explicit keyword override wins over a positional on the same slot ---

    def test_keyword_before_positional_keeps_override(self):
        u = self.uniforms(
            'noise().chroma(0.1, targetHue: 0.9).write(o0)', 'chroma')
        self.assertEqual(u['targetHue'], 0.9)
        self.assertEqual(u['range'], 0.1)  # positional moved to next unfilled slot

    def test_duplicate_keyword_is_last_wins_and_binds_once(self):
        u = self.uniforms(
            'noise().chroma(0.1, targetHue: 0.9, targetHue: 0.7).write(o0)',
            'chroma')
        self.assertEqual(u['targetHue'], 0.7)
        self.assertEqual(u['range'], 0.1)
        self.assertIsInstance(u['targetHue'], float)

    # --- rejections stay clean diagnostics ---

    def test_unknown_keyword_is_rejected_with_s001(self):
        diags = self.diagnostics('noise().chroma(0.1, bogus: 2).write(o0)')
        self.assertIn('S001', [code for code, _ in diags])
        self.assertIn("Unknown argument 'bogus' for chroma()",
                      [msg for _code, msg in diags])

    def test_excess_positional_after_mix_is_rejected_with_s009(self):
        codes = self.codes(
            'noise().chroma(0.1, 0.2, feather: 0.15, 0.05).write(o0)')
        self.assertIn('S009', codes)

    def test_excess_positional_on_head_is_rejected_with_s009(self):
        # solid takes color and alpha; a third positional is a stray even with
        # the alpha keyword already filling its slot.
        self.assertIn('S009',
                      self.codes('solid(#ff0000, alpha: 0.5, 0.25).write(o0)'))


if __name__ == '__main__':
    unittest.main()
