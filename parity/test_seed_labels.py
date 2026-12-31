#!/usr/bin/env python3
"""Seeded declaration labels stay local to the partial that declares them."""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402


def source(body):
    return 'search synth\nseed 7\n' + body + '\n'


class TestSeedLabels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def seeds(self, body):
        return self.seeds_of(source(body))

    def seeds_of(self, dsl):
        graph = compile_graph(dsl, self.registry)
        return [passed['uniforms']['seed'] for passed in graph['passes']
                if passed['func'] == 'noise']

    def codes(self, body):
        with self.assertRaises(CompileError) as caught:
            compile_graph(source(body), self.registry)
        return [d['code'] for d in caught.exception.diagnostics]

    def test_let_declaration_label_partitions_authored_id_from_reuse(self):
        # A seeded declaration label belongs to the partial that declares it,
        # so the `let` element and the later `_id: "k"` element stay distinct.
        body = 'let a = noise(_id: "k")\na().noise(_id: "k").write(o0)'
        self.assertEqual([28, 77], self.seeds(body))

    def test_single_authored_id_on_a_let_occurrence_draws_alone(self):
        body = 'let a = noise(_id: "k")\na(_id: "k").write(o0)'
        self.assertEqual([87], self.seeds(body))

    def test_authored_id_does_not_move_the_occurrence_counter(self):
        # An `_id:` labels an element without consuming an occurrence, so the
        # following generated element still draws from its own chain position:
        # `noise_1` here is the unfolded `noise()` that draws the plain 8.
        body = 'noise(_id: "noise_1").write(o0)\nnoise().write(o1)'
        self.assertEqual([8, 22], self.seeds(body))

    def test_repeated_authored_id_leaves_the_later_element_its_occurrence(self):
        # Only the element that claims `_id: "k"` first draws as that label;
        # the duplicate keeps its generated occurrence, so it draws 22 rather
        # than repeating the label's 77.
        body = 'noise(_id: "k").write(o0)\nnoise(_id: "k").write(o1)'
        self.assertEqual([77, 22], self.seeds(body))

    def test_uint32_seed_limits_still_draw_authored_elements(self):
        # Both ends of the 32-bit seed range are program seeds, not fallbacks
        # to the default, and both stay distinct from the seed-7 draw of 77.
        body = '\nnoise(_id: "k").write(o0)'
        zero = self.seeds_of('search synth\nseed 0' + body)
        top = self.seeds_of('search synth\nseed 4294967295' + body)
        self.assertEqual([74], zero)
        self.assertEqual([31], top)

    def test_id_must_match_an_element_name_in_full(self):
        # Every `_id:` site matches `^[A-Za-z][A-Za-z0-9_]*$` with fullmatch, so
        # a value that merely starts with a legal name is still S001. The
        # trailing-newline case is the one `$` alone would let through.
        for bad in ('"k\\n"', '"""k\n"""', '"""\nk"""', '"k k"', '"k-t"', '""',
                    '"9k"', '"_k"', '5', 'k'):
            with self.subTest(identifier=bad):
                self.assertEqual(['S001'], self.codes('noise(_id: %s).write(o0)' % bad))
        for good, seed in (('"k"', 77), ('"""K9_9"""', 72)):
            self.assertEqual([seed], self.seeds('noise(_id: %s).write(o0)' % good))

    def test_rejected_id_never_labels_or_reserves_the_name(self):
        # A trailing-newline id is rejected, and it must not claim the `k`
        # label: the legal `_id: "k"` in the same program still draws 77.
        body = ('noise(_id: """k\n""").write(o0)\n'
                'noise(_id: "k").write(o1)')
        self.assertEqual(['S001'], self.codes(body))


if __name__ == '__main__':
    unittest.main()
