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
