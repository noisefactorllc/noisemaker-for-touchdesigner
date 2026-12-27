#!/usr/bin/env python3
"""A first-declaration bare-alias cycle fires at the closing let (2.x).

`let a = noise` stores the effect *name*; `let noise = a` re-enters `noise`
while substituting its own declaration, so the pair is a cycle closed at the
second `let`, not at any later call through it. With a mixer and seed 7
present, `search synth, mixer` programs are refused with S001 before
`noise()` is reached, and the same holds when nothing is drawn through the
alias at all or when the name is rebound afterwards.

The rebinding control (`let b = noise`, `let c = b`, `let b = c`) closes no
cycle on itself, so `b()` draws one noise element.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

HEAD = 'search synth, mixer\nseed 7\n'
CYCLE = 'let a = noise\nlet noise = a\n'
CONTROL = 'let b = noise\nlet c = b\nlet b = c\n'
MESSAGE = 'Automation cycle detected: noise -> a -> noise'


class FirstDeclarationCycleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reg = EffectRegistry.load_from_directory()

    def compile(self, body):
        return compile_graph(HEAD + body, self.reg)

    def assert_cycle(self, body):
        with self.assertRaises(CompileError) as caught:
            self.compile(body)
        errors = [d for d in caught.exception.diagnostics
                  if d['severity'] == 'error']
        self.assertEqual(['S001'], [d['code'] for d in errors])
        self.assertEqual(MESSAGE, errors[0]['message'])
        self.assertEqual('noise', errors[0]['identifier'])

    def test_the_card_program_is_refused_at_the_closing_let(self):
        self.assert_cycle(CYCLE + 'noise().write(o0)\nrender(o0)')

    def test_the_cycle_fires_with_no_call_after_the_declarations(self):
        self.assert_cycle(CYCLE)

    def test_the_cycle_does_not_need_a_call_through_the_alias(self):
        self.assert_cycle(CYCLE + 'solid().write(o0)\nrender(o0)')

    def test_the_cycle_survives_a_later_rebinding_of_the_alias(self):
        self.assert_cycle(CYCLE + 'let noise = solid\nnoise().write(o0)\nrender(o0)')

    def test_rebinding_through_distinct_names_draws_one_element(self):
        graph = self.compile(CONTROL + 'b().write(o0)\nrender(o0)')
        funcs = [p['func'] for p in graph['passes']]
        self.assertEqual(['noise'], [f for f in funcs if f == 'noise'])
        seeds = [(p.get('uniforms') or {}).get('seed')
                 for p in graph['passes'] if p['func'] == 'noise']
        self.assertEqual([8], seeds)


if __name__ == '__main__':
    unittest.main()
