#!/usr/bin/env python3
"""A nested partial call keeps the seed identity of the partial it names.

`let b = a` makes `b` the partial itself, so `b()` and the partial's own element
draw the same seeds as `a()` would. `b = a()` holds the element instead, and
`b = a(_id: "q")` names that element. Regression for the host compiler
rejecting a nested partial call or drawing it from the wrong position.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

BODY = '''search synth
seed 7
let a = noise()
let b = {held}
b().write(o0)
render(o0)
'''


def source(held):
    return BODY.format(held=held)


class TestSeedPartialCall(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def noise_seeds(self, held):
        graph = compile_graph(source(held), self.registry)
        return [passed['uniforms'].get('seed') for passed in graph['passes']
                if passed['func'] == 'noise']

    def test_partial_held_by_name_seeds_as_the_partial(self):
        self.assertEqual([96], self.noise_seeds('a'))

    def test_partial_call_holds_an_element_seeded_by_its_call_site(self):
        self.assertEqual([22], self.noise_seeds('a()'))

    def test_partial_call_with_id_seeds_by_that_id(self):
        self.assertEqual([88], self.noise_seeds('a(_id: "q")'))


if __name__ == '__main__':
    unittest.main()
