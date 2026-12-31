#!/usr/bin/env python3
"""A first declaration cycle through a bare effect alias is S001 (2.x).

`let a = noise` stores the effect *name*, and `let noise = a` then resolves
through it, so the pair is a cycle declared at the second `let`, not at a later
call. Engine pre.23, pre.24, pre.27 and current 2.x all refuse that program with
`Automation cycle detected: noise -> a -> noise`, even when no call follows: the
substitution of the second let is what re-enters `noise`.

A `let` that calls the effect (`let a = noise()`) holds an element, so
`let noise = a` copies that element and stays valid; the later `noise()` is the
effect, drawn with the seed of the let that holds it. Distinct names
(`let a = noise` then `let b = a`) never form a cycle.

The same bare-alias substitution is what lets `let q = scroll` bind arguments
like `scroll` itself.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

BARE_CYCLE = 'let a = noise\nlet noise = a\n'
MESSAGE = 'Automation cycle detected: noise -> a -> noise'


def _seed(graph, func):
    return [p['uniforms']['seed'] for p in graph['passes'] if p['func'] == func]


class IndirectAliasCycleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def _compile(self, body, head='search synth, mixer\nseed 7\n'):
        return compile_graph(head + body + '.write(o0)\nrender(o0)', self.registry)

    def _assert_cycle(self, body):
        with self.assertRaises(CompileError) as raised:
            self._compile(body)
        errors = [d for d in raised.exception.diagnostics if d['severity'] == 'error']
        self.assertEqual(['S001'], [d['code'] for d in errors])
        self.assertEqual(MESSAGE, errors[0]['message'])
        self.assertEqual('noise', errors[0]['identifier'])

    def test_first_declaration_reports_the_alias_cycle_even_when_unused(self):
        for starter in ('noise()', 'solid()'):
            with self.subTest(starter=starter):
                self._assert_cycle(BARE_CYCLE + starter)

    def test_the_alias_cycle_is_reported_before_the_call_through_it(self):
        self._assert_cycle(BARE_CYCLE + 'noise()')

    def test_an_effect_call_copy_and_the_effect_both_draw(self):
        body = 'let a = noise()\nlet noise = a\nnoise()'
        self.assertEqual([96], _seed(self._compile(body), 'noise'))
        self.assertEqual([8], _seed(self._compile('let a = noise\nlet b = a\nb()'), 'noise'))

    def test_a_three_hop_alias_cycle_starts_at_the_reentry(self):
        # `a -> b -> noise` closes on `noise` itself, so the reported cycle
        # begins there; the hop that merely relays the alias is not repeated.
        body = 'let a = noise\nlet b = a\nlet noise = b\nnoise()'
        with self.assertRaises(CompileError) as raised:
            self._compile(body)
        errors = [d for d in raised.exception.diagnostics if d['severity'] == 'error']
        self.assertEqual(['S001'], [d['code'] for d in errors])
        self.assertEqual('Automation cycle detected: noise -> b -> noise',
                         errors[0]['message'])
        self.assertEqual('noise', errors[0]['identifier'])

    def test_two_independent_alias_cycles_are_each_reported_once(self):
        body = ('let a = noise\nlet noise = a\n'
                'let b = solid\nlet solid = b\nnoise()')
        with self.assertRaises(CompileError) as raised:
            self._compile(body)
        errors = [d for d in raised.exception.diagnostics if d['severity'] == 'error']
        self.assertEqual(2, len(errors))
        self.assertEqual(['S001', 'S001'], [d['code'] for d in errors])
        self.assertEqual({'Automation cycle detected: noise -> a -> noise',
                          'Automation cycle detected: solid -> b -> solid'},
                         {d['message'] for d in errors})
        self.assertEqual({'noise', 'solid'}, {d['identifier'] for d in errors})

    def test_a_self_reference_in_an_uncalled_argument_is_still_a_cycle(self):
        # Substitution happens at the `let`, so an argument that re-reads the
        # name being declared cycles even though no statement ever calls `a`.
        for starter in ('noise()', 'solid()'):
            with self.subTest(starter=starter):
                with self.assertRaises(CompileError) as raised:
                    self._compile('let a = noise(seed: a)\n' + starter)
                errors = [d for d in raised.exception.diagnostics
                          if d['severity'] == 'error']
                self.assertEqual(['S001'], [d['code'] for d in errors])
                self.assertEqual('Automation cycle detected: a -> a',
                                 errors[0]['message'])
                self.assertEqual('a', errors[0]['identifier'])

    def test_a_cycle_path_read_twice_in_one_call_is_reported_once(self):
        # Two arguments of the same call re-read the let being declared, so
        # the same path is walked twice. It is one cycle, reported once, and
        # an unrelated cycle in the same program is still reported separately.
        for body in ('let a = noise(seed: a, x: a)\nnoise()',
                     'let a = noise(seed: a).scroll(a, a)\nnoise()',
                     'let a = noise(seed: a, x: a)\n'
                     'let b = noise(seed: b)\nnoise()'):
            with self.subTest(body=body):
                with self.assertRaises(CompileError) as raised:
                    self._compile(body)
                errors = [d for d in raised.exception.diagnostics
                          if d['severity'] == 'error']
                self.assertEqual(['S001'] * len(errors),
                                 [d['code'] for d in errors])
                self.assertEqual(['Automation cycle detected: a -> a'],
                                 [d['message'] for d in errors
                                  if d['identifier'] == 'a'])
                self.assertEqual(len(errors), 2 if 'let b' in body else 1)
                self.assertEqual(['b'] if 'let b' in body else [],
                                 [d['identifier'] for d in errors
                                  if d['identifier'] != 'a'])

    def test_a_solid_alias_cycle_names_solid_not_noise(self):
        with self.assertRaises(CompileError) as raised:
            self._compile('let a = solid\nlet solid = a\nnoise()')
        errors = [d for d in raised.exception.diagnostics if d['severity'] == 'error']
        self.assertEqual('Automation cycle detected: solid -> a -> solid',
                         errors[0]['message'])
        self.assertEqual('solid', errors[0]['identifier'])

    def test_a_cycle_entered_through_a_saved_call_argument_names_the_reentry(self):
        # The saved call `a` carries an argument that reads `b`, and `b` is the
        # let that inlines `a` again. Substitution starts at `b`, so the cycle
        # is reported as `b -> a -> b` rather than closing on the effect name.
        body = 'let a = noise(seed: b)\nlet b = a\nnoise()'
        with self.assertRaises(CompileError) as raised:
            self._compile(body)
        errors = [d for d in raised.exception.diagnostics if d['severity'] == 'error']
        self.assertEqual(['S001'], [d['code'] for d in errors])
        self.assertEqual('Automation cycle detected: b -> a -> b', errors[0]['message'])
        self.assertEqual('b', errors[0]['identifier'])

    def test_a_name_bound_to_itself_cycles_without_any_effect_alias(self):
        # No effect is named on either side: the symbol table alone re-enters.
        for starter in ('noise()', 'solid()'):
            with self.subTest(starter=starter):
                with self.assertRaises(CompileError) as raised:
                    self._compile('let a = a\n' + starter)
                errors = [d for d in raised.exception.diagnostics
                          if d['severity'] == 'error']
                self.assertEqual(['S001'], [d['code'] for d in errors])
                self.assertEqual('Automation cycle detected: a -> a',
                                 errors[0]['message'])
                self.assertEqual('a', errors[0]['identifier'])

    def test_a_bare_effect_alias_binds_arguments_like_the_effect(self):
        alias = self._compile('let q = scroll\nnoise().q(y: 1, 1, 1, 0)',
                              head='search synth, filter\nseed 7\n')
        direct = self._compile('noise().scroll(y: 1, 1, 1, 0)',
                               head='search synth, filter\nseed 7\n')
        alias_scroll = [p['uniforms'] for p in alias['passes'] if p['func'] == 'scroll']
        direct_scroll = [p['uniforms'] for p in direct['passes'] if p['func'] == 'scroll']
        self.assertEqual([1], [u['wrap'] for u in alias_scroll])
        self.assertEqual([1.0], [u['x'] for u in alias_scroll])
        self.assertEqual([0.0], [u['speedY'] for u in alias_scroll])
        self.assertEqual(direct_scroll, alias_scroll)


if __name__ == '__main__':
    unittest.main()
