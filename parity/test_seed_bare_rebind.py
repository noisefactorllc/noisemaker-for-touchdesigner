#!/usr/bin/env python3
"""A saved call that resolves to a bare generator keeps the original draw (2.x).

`let a = noise().noise()` then `let c = a()` holds one element at the call site
in `c`. A later `let a = noise` rebinds `a` to the effect *name*, not to a call,
and the following `let d = c` / `d()` still draws the element held in `c`.
Because that element was written inside `c`'s let, it keeps `c`'s draw marks:
the seed it inherits comes from the `let:c` key (32 for noise, 43 for perlin),
not from `let:d` (60 / 87).

The rebind to a bare name must therefore copy the held call's `_letKey`,
`_letOccurrence`, `_letScope`, `_letBody`, `_letName` and `_letCounted` onto the
call it builds. Copying a second time (`let e = d`, `e()`) resolves through the
same saved element and draws at the same seed.

A replacement that calls the effect instead (`let a = noise()`) builds a new
element, so `d()` draws at `let:d` and the element inherits seed 60.

Handing the saved element to a surface slot (`blendTex: d`) draws it once as a
nested input at seed 32, while the outer `noise()` draws at its own seed 61.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph, CompileError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

HEAD = 'search synth, mixer\nseed 7\nlet a = {op}().{op}()\nlet c = a()\n'
BARE = 'let a = {op}\nlet d = c\n'
CALLED = 'let a = {op}()\nlet d = c\n'


def _seed(graph):
    return [p['uniforms'].get('seed') for p in graph['passes']
            if 'seed' in (p.get('uniforms') or {})]


class SeedBareRebindTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reg = EffectRegistry.load_from_directory()

    def compile(self, src):
        return compile_graph(src, self.reg)

    def test_bare_name_replacement_keeps_original_draw_noise(self):
        graph = self.compile(
            HEAD.format(op='noise') + BARE.format(op='noise')
            + 'd().write(o0)\nrender(o0)\n')
        self.assertEqual(_seed(graph), [32])

    def test_bare_name_replacement_keeps_original_draw_perlin(self):
        graph = self.compile(
            HEAD.format(op='perlin') + BARE.format(op='perlin')
            + 'd().write(o0)\nrender(o0)\n')
        self.assertEqual(_seed(graph), [43])

    def test_called_replacement_still_draws_at_its_own_let(self):
        graph = self.compile(
            HEAD.format(op='noise') + CALLED.format(op='noise')
            + 'd().write(o0)\nrender(o0)\n')
        self.assertEqual(_seed(graph), [60])

    def test_second_copy_reuses_the_saved_element(self):
        graph = self.compile(
            HEAD.format(op='noise') + BARE.format(op='noise')
            + 'let e = d\ne().write(o0)\nrender(o0)\n')
        self.assertEqual(_seed(graph), [32])

    def test_saved_element_in_a_surface_slot_draws_nested(self):
        graph = self.compile(
            HEAD.format(op='noise') + BARE.format(op='noise')
            + 'let e = d\nnoise().blendMode(blendTex: d).write(o0)\nrender(o0)\n')
        seeds = _seed(graph)
        self.assertEqual(seeds[:2], [61, 32])


if __name__ == '__main__':
    unittest.main()
