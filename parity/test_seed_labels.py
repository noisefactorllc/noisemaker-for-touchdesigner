#!/usr/bin/env python3
"""Seeded declaration labels stay local to the partial that declares them."""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402


def source(body):
    return 'search synth\nseed 7\n' + body + '\n'


class TestSeedLabels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def seeds(self, body):
        graph = compile_graph(source(body), self.registry)
        return [passed['uniforms']['seed'] for passed in graph['passes']
                if passed['func'] == 'noise']

    def test_let_declaration_label_partitions_authored_id_from_reuse(self):
        # A seeded declaration label belongs to the partial that declares it,
        # so the `let` element and the later `_id: "k"` element stay distinct.
        body = 'let a = noise(_id: "k")\na().noise(_id: "k").write(o0)'
        self.assertEqual([28, 77], self.seeds(body))

    def test_single_authored_id_on_a_let_occurrence_draws_alone(self):
        body = 'let a = noise(_id: "k")\na(_id: "k").write(o0)'
        self.assertEqual([87], self.seeds(body))


if __name__ == '__main__':
    unittest.main()
