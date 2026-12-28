"""`_seed:` argument validation in the 2.x compiler.

Two contracts are pinned here. `_seed:` takes a whole number literal in
0..4294967295, so a fractional literal, an out-of-range or non-finite value, or
a variable is rejected with S012 ("Invalid random call"). A random call in the
seed slot is refused with S013 ("Random call not allowed here") because a draw
must not choose the seed that drives draws. Valid integer literals compile
without diagnostics and produce repeatable, seed-distinct draw output.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

SEED_RANGE = '_seed must be a whole number from 0 to 4294967295'
RANDOM_SEED = 'A random call cannot set _seed: it must be a literal'


class SeedArgumentValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def graph(self, statement, declarations='', search='synth'):
        return compile_graph('search %s\nseed 7\n%s%s.write(o0)\nrender(o0)\n'
                             % (search, declarations, statement), self.registry)

    def codes(self, statement, declarations='', search='synth'):
        try:
            self.graph(statement, declarations, search)
        except Exception as error:  # CompileError carries the collected diagnostics
            return error.diagnostics
        self.fail('expected a compile error for %r' % statement)

    def noise_seeds(self, statement, declarations='', search='synth'):
        graph = self.graph(statement, declarations, search)
        return [p['uniforms']['seed'] for p in graph['passes'] if p['func'] == 'noise']

    def test_non_integer_and_non_finite_seeds_are_s012(self):
        for argument in ('1.5', '1 / 0', '0 / 0', '-1', '4294967296', 'true', '"3"'):
            with self.subTest(seed=argument):
                diagnostics = self.codes('noise(_seed: %s)' % argument)
                self.assertEqual(['S012'], [d['code'] for d in diagnostics])
                self.assertEqual(['error'], [d['severity'] for d in diagnostics])
                self.assertTrue(diagnostics[0]['message'].startswith(SEED_RANGE),
                                diagnostics[0]['message'])

    def test_non_random_call_in_seed_slot_is_s012_not_s013(self):
        # randFloat is not a DSL random function, so the slot fails the numeric
        # check rather than the random-call rule.
        diagnostics = self.codes('noise(_seed: randFloat(0, 1))')
        self.assertEqual(['S012'], [d['code'] for d in diagnostics])
        self.assertEqual(['randFloat'], [d['identifier'] for d in diagnostics])

    def test_random_calls_in_seed_slot_are_s013(self):
        for argument in ('randInt(1, 5)', 'pick(1, 2, 3)', 'rand(1, 2)', 'chance(0.5)'):
            with self.subTest(seed=argument):
                diagnostics = self.codes('noise(_seed: %s)' % argument)
                self.assertEqual(['S013'], [d['code'] for d in diagnostics])
                self.assertEqual(['error'], [d['severity'] for d in diagnostics])
                self.assertTrue(diagnostics[0]['message'].startswith(RANDOM_SEED),
                                diagnostics[0]['message'])

    def test_let_bound_identifier_in_seed_slot_is_s012(self):
        # `_seed:` takes a literal, so a variable is refused even when the let
        # holds a whole number; the diagnostic names the identifier.
        for declarations in ('let s = 2\n', 'let s = 1.5\n', 'let s = randInt(1, 5)\n'):
            with self.subTest(declarations=declarations):
                diagnostics = self.codes('noise(_seed: s)', declarations)
                self.assertEqual(['S012'], [d['code'] for d in diagnostics])
                self.assertEqual(['s'], [d['identifier'] for d in diagnostics])
        # The same identifier is fine in a parameter slot, so the rejection is
        # specific to the seed slot.
        graph = self.graph('noise(scaleX: s)', 'let s = 2\n')
        self.assertEqual(2, graph['passes'][0]['uniforms']['scaleX'])

    def test_use_seed_slot_keeps_the_same_contracts(self):
        # `use(a, _seed: N)` re-keys the draws made inside `a`; the part's own
        # inherited `seed` uniform is untouched, so the draw is what proves the
        # literal took effect.
        part = 'part a {.invert(mode: pick(0, 1, 2, 3))} '
        search = 'synth, filter'
        random = self.codes('noise().use(a, _seed: randInt(1, 5))', part, search)
        self.assertEqual(['S013'], [d['code'] for d in random])
        self.assertEqual(['[Use]'], [d['identifier'] for d in random])
        fractional = self.codes('noise().use(a, _seed: 1.5)', part, search)
        self.assertEqual(['S012'], [d['code'] for d in fractional])
        self.assertEqual(['[Use]'], [d['identifier'] for d in fractional])

        def modes(seed):
            graph = self.graph('noise().use(a, _seed: %d)' % seed, part, search)
            return [p['uniforms']['mode'] for p in graph['passes'] if p['func'] == 'invert']

        self.assertEqual(modes(3), modes(3))
        self.assertEqual([1], modes(3))
        self.assertEqual([3], modes(22))

    def test_valid_integer_literals_compile_cleanly_and_repeatably(self):
        for seed in (0, 9):
            with self.subTest(seed=seed):
                statement = 'noise(_seed: %d)' % seed
                first = self.noise_seeds(statement)
                second = self.noise_seeds(statement)
                self.assertEqual(1, len(first))
                self.assertEqual(first, second)
                self.assertIsInstance(first[0], int)
                self.assertTrue(0 <= first[0] <= 0xffffffff)
                uniforms = self.graph(statement)['passes'][0]['uniforms']
                self.assertNotIn('_seed', uniforms)

    def test_distinct_seed_literals_draw_distinct_seeds(self):
        zero = self.noise_seeds('noise(_seed: 0)')
        nine = self.noise_seeds('noise(_seed: 9)')
        self.assertEqual([86], zero)
        self.assertEqual([92], nine)
        self.assertNotEqual(zero, nine)

    def test_seed_literal_overrides_the_program_seed(self):
        # `seed 7` alone draws 8; the element's own literal restarts the draw,
        # and the same literal without a program seed draws the same value.
        self.assertEqual([8], self.noise_seeds('noise()'))
        self.assertEqual([86], self.noise_seeds('noise(_seed: 0)'))
        seedless = compile_graph('search synth\nnoise(_seed: 0).write(o0)\nrender(o0)\n',
                                 self.registry)
        self.assertEqual(86, seedless['passes'][0]['uniforms']['seed'])

    def test_inline_surface_seed_slot_validation(self):
        blend = 'noise().blendMode(_seed: 11, blendTex: noise())'
        self.assertEqual([8, 13], self.noise_seeds(blend, search='synth, mixer'))
        diagnostics = self.codes('noise().blendMode(_seed: 2.5, blendTex: noise())',
                                 search='synth, mixer')
        self.assertEqual(['S012'], [d['code'] for d in diagnostics])
        chips = self.codes('noise().blendMode(_seed: randInt(1, 5), blendTex: noise())',
                           search='synth, mixer')
        self.assertEqual(['S013'], [d['code'] for d in chips])

    def test_seed_check_runs_for_a_chain_tail_element(self):
        diagnostics = self.codes('noise().blur(_seed: 2.5)', search='synth, filter')
        self.assertEqual(['S012'], [d['code'] for d in diagnostics])
        self.assertEqual(['2.5'], [d['identifier'] for d in diagnostics])


if __name__ == '__main__':
    unittest.main()
