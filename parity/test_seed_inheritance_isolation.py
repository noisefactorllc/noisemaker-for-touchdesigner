#!/usr/bin/env python3
"""Program `seed N` inheritance and sibling `_seed: K` isolation (2.x).

Pure stdlib: no pytest, no TouchDesigner runtime. Every expectation is derived
independently of compiler output: each inherited `seed` is recomputed as
min + draw_u32(seed, key) % (max-min+1) from compiler/lang/draws.py and the
param bounds in the effect registry, using the two documented key shapes
(element-indexed for program `seed N`, absolute for `_seed: K`).

Two distinct mechanisms are covered:
  * program `seed N` -> every effect's `seed` uniform is the inherited draw;
  * `_seed: K` on an element restarts that element's key scope only, so a
    sibling (before or after it) keeps its own deterministic values.
"""
import json
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang import draws  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

HEAD = 'search synth, filter\n'


def source(body, seed='seed 777\n'):
    return HEAD + (seed or '') + body + 'render(o1)\n'


def walk_items(value, path='$'):
    """Yield (path, key, value) for every mapping entry anywhere under `value`."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield path, k, v
            for item in walk_items(v, path + '.' + str(k)):
                yield item
    elif isinstance(value, list):
        for i, v in enumerate(value):
            for item in walk_items(v, '%s[%d]' % (path, i)):
                yield item


def seed_bounds(registry, op_name):
    """(min, max) of the `seed` param, as the Validator reads it."""
    for d in registry.get_op(op_name).args:
        if d.name == 'seed':
            return int(d.min), int(d.max)
    raise AssertionError('no seed param on ' + op_name)


def inherited(seed, op_name, index, lo, hi):
    """Program `seed N` draw for element `index`: element-indexed key."""
    key = 'synth.%s@%s_%d/seed/inherit' % (op_name, op_name, index)
    return lo + draws.draw_u32(seed, key) % (hi - lo + 1)


def override(seed, op_name, lo, hi):
    """`_seed: K` draw: absolute key, no element index."""
    key = 'synth.%s/seed/inherit' % op_name
    return lo + draws.draw_u32(seed, key) % (hi - lo + 1)


class TestSeedInheritanceIsolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def graph(self, body, seed='seed 777\n'):
        return compile_graph(source(body, seed), self.registry)

    def passes(self, body, seed='seed 777\n'):
        """[(func, seed uniform, local draw)] per effect pass, in order."""
        rows = []
        for p in self.graph(body, seed)['passes']:
            if p['passType'] != 'effect':
                continue
            u = p['uniforms']
            rows.append((p['func'], u.get('seed'),
                         u.get('radiusX') if p['func'] == 'blur' else u.get('scaleX')))
        return rows

    def seeds(self, body, seed='seed 777\n'):
        return [s for _fn, s, _local in self.passes(body, seed)]

    # --- program-level `seed N` inheritance ---------------------------

    def test_program_seed_feeds_each_effect_uniform(self):
        self.assertEqual([('noise', 74, 75), ('cell', 87, None)],
                         self.passes('noise().write(o0)\ncell().write(o1)\n'))

    def test_program_seed_changes_inherited_draws(self):
        body = 'noise().write(o0)\nnoise().write(o1)\n'
        self.assertEqual([84, 30], self.seeds(body, 'seed 1234\n'))
        self.assertEqual([74, 48], self.seeds(body, 'seed 777\n'))

    def test_absent_seed_directive_draws_at_seed_zero(self):
        # What is verified here: with no `seed` directive the random parameter
        # (a local draw) equals the draw produced by an explicit `seed 0`, and
        # differs from the `seed 1` draw. The `seed` uniform is a separate
        # surface: with no directive it keeps the effect parameter default (1),
        # which is neither the authored seed nor the seed-0 draw (88).
        body = 'noise(scaleX:rand(1,50)).write(o0)\n'
        absent, zero, one = (self.passes(body, s) for s in (None, 'seed 0\n', 'seed 1\n'))
        self.assertAlmostEqual(43.628642141819, absent[0][2], places=9)
        self.assertEqual(absent[0][2], zero[0][2])       # seed 0 == no directive
        self.assertEqual(1, absent[0][1])                # uniform default, not 88
        self.assertEqual(88, zero[0][1])                 # explicit seed 0 draw
        self.assertNotEqual(absent[0][2], one[0][2])     # and not the seed 1 draw

    def test_authored_seed_argument_wins_over_program_seed(self):
        # `_seed:12` restarts this element's key scope from literal 12, so its
        # `seed` uniform is the draw taken at 12 (79), not the number 12.
        # `seed:12` is the ordinary effect argument: the uniform is the written
        # 12 and the local draw still comes from the program seed (777 -> 75).
        # `seed:800` authors the uniform only (draw 100 at 777).
        draws = self.passes('noise(_seed:12).write(o0)\n'
                            'noise(seed:12).write(o1)\n'
                            'noise(seed:800).write(o2)\n')
        self.assertEqual([('noise', 79, 75), ('noise', 12, 75), ('noise', 100, 75)], draws)
        self.assertNotEqual(12, draws[0][1])             # 79 is a draw, not the literal

    # --- sibling `_seed: K` local override isolation ------------------

    def test_sibling_seed_override_leaves_later_sibling_untouched(self):
        self.assertEqual([74, 48], self.seeds('noise().write(o0)\nnoise().write(o1)\n'))
        self.assertEqual([61, 48], self.seeds('noise(_seed:5).write(o0)\nnoise().write(o1)\n'))
        self.assertEqual([92, 48], self.seeds('noise(_seed:9).write(o0)\nnoise().write(o1)\n'))

    def test_sibling_seed_override_leaves_earlier_sibling_untouched(self):
        self.assertEqual([74, 48], self.seeds('noise().write(o0)\nnoise().write(o1)\n'))
        self.assertEqual([74, 61], self.seeds('noise().write(o0)\nnoise(_seed:5).write(o1)\n'))
        self.assertEqual([74, 92], self.seeds('noise().write(o0)\nnoise(_seed:9).write(o1)\n'))

    def test_adding_a_sibling_draw_keeps_earlier_sibling(self):
        one = self.passes('noise().write(o0)\n')
        two = self.passes('noise().write(o0)\nnoise().write(o1)\n')
        self.assertEqual(one[0], two[0])
        self.assertEqual(48, two[1][1])

    def test_sibling_seed_zero_is_an_override(self):
        # `_seed:0` is authored, so it re-keys that sibling only; it must not
        # read as "no seed given" and must not touch the sibling after it.
        plain, zero = (self.seeds('noise().write(o0)\nnoise().write(o1)\n'),
                       self.seeds('noise(_seed:0).write(o0)\nnoise().write(o1)\n'))
        self.assertNotEqual(plain[0], zero[0])
        self.assertEqual(plain[1], zero[1])
        self.assertEqual(48, zero[1])

    # --- `_seed` under a seeded `use(...)` ---------------------------

    def test_chain_link_seed_through_seeded_use_stays_local(self):
        # The part chain is reached through `use(p, _seed: 9)`, so the part's
        # own link inherits the draw 79. A `_seed:5` on the following link
        # re-keys only that link's local draw (15 -> 13). The link's `seed`
        # uniform must stay the inheritance from the use (79), not fall back to
        # the program seed draw (74); the starter keeps 74.
        part = 'part p{.noise()}\n'
        r = 'radiusX:rand(1,20)'
        self.assertEqual([('noise', 74, 75), ('noise', 79, 75), ('blur', 79, 15), ('blur', 79, 15)],
                         self.passes(part + 'noise().use(p,_seed:9).blur(%s).write(o0)\n' % r))
        self.assertEqual([('noise', 74, 75), ('noise', 79, 75), ('blur', 79, 13), ('blur', 79, 13)],
                         self.passes(part + 'noise().use(p,_seed:9).blur(_seed:5, %s).write(o0)\n' % r))

    def test_link_seed_under_seeded_use_does_not_leak_program_seed(self):
        # Under `seed 0` the program-seed draw for the starter is 88; the use
        # seed 9 draw is 79, and a `_seed:5` on the link after the use must keep
        # 79 (not 88) while re-keying the draw to the seed-5 value 13. The
        # sibling written afterwards also keeps its own value (48 at 777).
        r = 'radiusX:rand(1,20)'
        chain = 'part p{.noise()}\nnoise().use(p,_seed:9).blur(_seed:5, %s)' % r
        self.assertEqual([('noise', 88, 75), ('noise', 79, 75), ('blur', 79, 13), ('blur', 79, 13)],
                         self.passes(chain + '.write(o0)\n', 'seed 0\n'))
        self.assertEqual([('noise', 74, 75), ('noise', 79, 75), ('blur', 79, 13), ('blur', 79, 13),
                          ('noise', 48, 75)],
                         self.passes(chain + '.write(o0)\nnoise().write(o1)\n'))
        # Without a use seed the link after the use inherits the use occurrence
        # key instead (91), never the program seed draw (74): so the 79 above
        # really comes from `use(p, _seed:9)`.
        self.assertEqual([74, 91, 91, 91],
                         self.seeds('part p{.noise()}\n'
                                    'noise().use(p).blur(_seed:5, %s).write(o0)\n' % r))

    def test_part_body_seed_survives_a_seeded_use(self):
        # The part's own link carries `_seed:5`; entering through a seeded use
        # must not replace it with the use seed: the draw stays the seed-5 one
        # (13), and the seed it inherits for its uniform stays 79.
        r = 'radiusX:rand(1,20)'
        body = 'part p{.noise().blur(_seed:5, %s)}\nnoise().use(p,_seed:9).write(o0)\n' % r
        self.assertEqual([('noise', 74, 75), ('noise', 79, 75), ('blur', 79, 13), ('blur', 79, 13)],
                         self.passes(body))

    # --- `_seed` never reaches the graph ------------------------------

    def test_no_seed_key_anywhere_in_graph(self):
        # Every effect pass key set is inspected as compiled (nothing stripped),
        # and every mapping key anywhere in the payload is searched, so a
        # `_seed` surviving in a part body, a pass, a uniform map or a
        # uniformSpec would be caught. The part really expands into passes, so
        # the search is not vacuous.
        body = ('part p{.blur(_seed:9, radiusX:rand(1,20))}\n'
                'noise(_seed:5, scaleX:rand(1,50)).use(p,_seed:3).write(o0)\n'
                'cell(_seed:0).write(o1)\n')
        graph = self.graph(body)
        funcs = [p['func'] for p in graph['passes']]
        self.assertEqual(['noise', 'blur', 'blur', 'blit', 'cell', 'blit'], funcs)
        self.assertEqual(2, funcs.count('blur'))         # the part body did expand
        leaked = [(path, k) for path, k, _v in walk_items(graph) if k == '_seed']
        self.assertEqual([], leaked)
        self.assertNotIn('"_seed"', json.dumps(graph))
        # The compiled keys are the real ones: no pass carries an `args` map,
        # and no uniform map or spec mentions a seed override key.
        for p in graph['passes']:
            self.assertNotIn('args', p)
            self.assertEqual([], [k for k in p['uniforms'] if k.startswith('_')])
            self.assertEqual([], [k for k in p['uniformSpecs'] if k.startswith('_')])
        self.assertEqual([], [k for k in graph if k.startswith('_')])

    # --- expectations derived from the documented draw key scheme -----

    def test_inherited_values_match_the_draw_function(self):
        # reference/01 §7 / draws.join_key: a program-seeded effect inherits
        # min + draw_u32(seed, 'synth.<op>@<op>_<n>/seed/inherit') % (max-min+1).
        # This re-derives every literal used above instead of trusting output.
        lo, hi = seed_bounds(self.registry, 'synth.noise')
        self.assertEqual((1, 100), (lo, hi))
        for seed, index, want in [(777, 1, 74), (777, 2, 48), (777, 3, 80),
                                   (1234, 1, 84), (1234, 2, 30), (0, 1, 88)]:
            self.assertEqual(want, inherited(seed, 'noise', index, lo, hi))
        lo_c, hi_c = seed_bounds(self.registry, 'synth.cell')
        self.assertEqual(87, inherited(777, 'cell', 1, lo_c, hi_c))

    def test_override_values_match_the_draw_function(self):
        # `_seed: K` re-keys the element scope to an absolute key with no
        # element index, so sibling numbering cannot shift it.
        lo, hi = seed_bounds(self.registry, 'synth.noise')
        for k, want in [(12, 79), (5, 61), (9, 92), (0, 86), (3, 93)]:
            self.assertEqual(want, override(k, 'noise', lo, hi))

    def test_other_inheritsSeed_param_uses_its_own_bounds(self):
        # life.matrixSeed is the only param in the registry with
        # inheritsSeed:true, and its bounds (0..1000) differ from seed's
        # (1..100): the modulus is per-param, not hardcoded.
        reg = EffectRegistry.load_from_directory()
        bounds = {d.name: (int(d.min), int(d.max))
                  for d in reg.get_op('points.life').args if d.has_min and d.has_max}
        lo, hi = bounds['matrixSeed']
        self.assertEqual((0, 1000), (lo, hi))
        src = ('search synth, points, render\nseed 777\n'
               'noise().pointsEmit().life().pointsRender().write(o0)\nrender(o0)\n')
        graph = compile_graph(src, reg)
        got = [p['uniforms']['matrixSeed'] for p in graph['passes']
               if 'matrixSeed' in p['uniforms']]
        self.assertTrue(got)
        self.assertEqual({lo + draws.draw_u32(777, 'points.life@life_1/matrixSeed/inherit')
                          % (hi - lo + 1)}, set(got))

    def test_override_out_of_range_is_rejected_not_truncated(self):
        # A `_seed` beyond uint32 must not be folded modulo 2**32 silently.
        for bad in ('4294967296', '4294967297', '-1', '1.5', 'true', '"5"'):
            with self.assertRaises(CompileError) as caught:
                self.graph('noise(_seed:%s).write(o0)\n' % bad)
            diags = caught.exception.diagnostics or []
            self.assertEqual(['S012'], [d.get('code') for d in diags])
        ok = self.seeds('noise(_seed:4294967295).write(o0)\n')
        lo, hi = seed_bounds(self.registry, 'synth.noise')
        self.assertEqual([override(2 ** 32 - 1, 'noise', lo, hi)], ok)

    # --- repeatability ------------------------------------------------
    def test_recompiles_are_byte_identical(self):
        body = ('part p{.noise().blur(_seed:5, radiusX:rand(1,20))}\n'
                'noise().use(p,_seed:9).write(o0)\nnoise(_seed:5).write(o1)\n')
        dumped = {json.dumps(self.graph(body)) for _ in range(3)}
        self.assertEqual(1, len(dumped))


if __name__ == '__main__':
    unittest.main()
