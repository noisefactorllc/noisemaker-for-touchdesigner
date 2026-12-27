#!/usr/bin/env python3
"""A saved chain is passed by name; calling it is an invocation, not a value.

`let a = noise().noise()` stores two elements under one name. `let b = a` passes
that chain itself, so `blendTex: b` supplies its last element as a texture and
the program compiles with three noise passes. `let b = a()` is an invocation
with no single element to bind, so it is refused: `CompileError` S001
"Unknown effect: 'a'" at the `let b = a()` line, before the chain is used.

A call that declares arguments (`a(seed: 5)`) is accepted where the plain chain
is not. When the name is redefined before use, the later `let` wins and its own
call site draws the seed.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

HEAD = 'search synth, mixer\nseed 7\n'


def chain_arg(held):
    return HEAD + (
        'let a = noise().noise()\n'
        'let b = {held}\n'
        'noise().blendMode(blendTex: b).write(o0)\n'
        'render(o0)\n'.format(held=held))


class TestSeedChainArgument(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def compile(self, src):
        return compile_graph(src, self.registry)

    def test_plain_chain_argument_is_accepted(self):
        graph = self.compile(chain_arg('a'))
        blends = [p for p in graph['passes'] if p['func'] == 'blendMode']
        self.assertEqual(1, len(blends))
        noises = [p for p in graph['passes'] if p['func'] == 'noise']
        self.assertEqual(3, len(noises))
        first = noises[0]['id'].split('_pass')[0] + '_out'
        last = noises[-1]['id'].split('_pass')[0] + '_out'
        self.assertEqual(first, blends[0]['inputs']['inputTex'])
        self.assertEqual(last, blends[0]['inputs']['tex'])

    def test_called_chain_argument_is_refused(self):
        with self.assertRaises(CompileError) as caught:
            self.compile(chain_arg('a()'))
        errors = [d for d in caught.exception.diagnostics if d.get('code') == 'S001']
        self.assertEqual(1, len(errors))
        self.assertEqual('a', errors[0].get('identifier'))
        # The refusal points at the invocation, one line above `blendTex: b`.
        self.assertEqual(4, errors[0].get('line'))
        self.assertEqual(9, errors[0].get('column'))

    def test_called_chain_with_arguments_then_redefined_uses_new_call_site(self):
        graph = self.compile(HEAD + (
            'let a = noise().noise()\n'
            'let b = a(seed: 5)\n'
            'let b = noise()\n'
            'b().write(o0)\n'
            'render(o0)\n'))
        seeds = [p['uniforms'].get('seed') for p in graph['passes']
                 if p['func'] == 'noise']
        self.assertEqual([82], seeds)


if __name__ == '__main__':
    unittest.main()
