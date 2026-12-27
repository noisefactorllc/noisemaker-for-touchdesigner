#!/usr/bin/env python3
"""A held call keeps its call-site marks when the replacement names an effect (2.x).

`let a = noise().noise()` then `let c = a()` holds one element at the call site
in `c`. A replacing `let a = noise` rebinds `a` to the effect *name*, and the
later `let d = c` / `d()` still draws that element. Because the call site was
written inside `c`'s let, the element keeps `c`'s marks: the seed it inherits
is drawn from the `let:c` key (32), not from `let:d` (60). A replacement that
calls the effect instead (`let a = noise()`) is a new element, so `d()` draws at
`let:d` and the element inherits seed 60.

Calling the rebound name directly (`c()`) is still its own error: S001 keeps the
original label `a` from the held call.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph, CompileError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

HEAD = 'search synth\nseed 7\nlet a = noise().noise()\nlet c = a()\n'
TAIL = 'let d = c\nd().write(o0)\nrender(o0)\n'


def _seed(graph):
    return [p['uniforms'].get('seed') for p in graph['passes']
            if 'seed' in (p.get('uniforms') or {})]


class SeedRebindNameTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reg = EffectRegistry.load_from_directory()

    def compile(self, src):
        return compile_graph(src, self.reg)

    def test_named_effect_replacement_keeps_call_site_marks(self):
        graph = self.compile(HEAD + 'let a = noise\n' + TAIL)
        self.assertEqual(_seed(graph), [32])

    def test_called_effect_replacement_draws_at_its_own_let(self):
        graph = self.compile(HEAD + 'let a = noise()\n' + TAIL)
        self.assertEqual(_seed(graph), [60])

    def test_held_marks_keep_original_label_on_direct_call(self):
        with self.assertRaises(CompileError) as caught:
            self.compile(HEAD + 'let a = noise\nc().write(o0)\nrender(o0)\n')
        diagnostics = caught.exception.diagnostics or []
        self.assertIn('S001', [d.get('code') for d in diagnostics])
        s001 = [d for d in diagnostics if d.get('code') == 'S001']
        self.assertEqual(len(s001), 1)
        self.assertIn("'a'", s001[0]['message'])


if __name__ == '__main__':
    unittest.main()
