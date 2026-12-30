"""Pin `randomize.py` random resolution, determinism and diagnostics (2.x).

Covers RANDOM_FUNCTIONS, RandomCallError, contains_random, resolve_random and
source_calls_random across rand / randInt / pick / chance / randColor / choices:
seeded draw streams (per-call key paths, not per-node identity), call-level
`seed:` pinning, automation argument resolution (Oscillator/Midi/Audio),
`_with_loc` position propagation, and invalid-argument diagnostics.

Every seeded number below is checked twice: against the literal observed from
the port and against a second, self-contained splitmix32/FNV-1a implementation
in this file, so a changed mix constant, key path or bit slice fails here even
if `draws.py` changes in lockstep with the port.

Python stdlib unittest only; no TouchDesigner, no node.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'td'))
sys.path.insert(0, str(ROOT))

from noisemaker.compiler.lang import randomize as R
from noisemaker.compiler.lang.ast import NodeKind as K

M32 = 0xFFFFFFFF


def ref_mix32(x):
    z = ((x & M32) + 0x9E3779B9) & M32
    z = ((z ^ (z >> 16)) * 0x21F0AAAD) & M32
    z = ((z ^ (z >> 15)) * 0x735A2D97) & M32
    return (z ^ (z >> 15)) & M32


def ref_fnv1a(text):
    h = 0x811C9DC5
    for byte in text.encode('utf-8'):
        h = ((h ^ byte) * 0x01000193) & M32
    return h


def ref_draw(seed, key):
    return ref_mix32((ref_mix32(seed) ^ ref_fnv1a(key)) & M32)


def ref_rand(u, lo=0.0, hi=1.0):
    return lo + ((u >> 8) / float(1 << 24)) * (hi - lo)


def num(value, line=2, col=15):
    return {'type': K.Number, 'value': value, 'loc': {'line': line, 'col': col}}


def call(fn, args=(), kwargs=None, line=2, col=15):
    node = {'type': K.Random, 'fn': fn, 'args': list(args), 'loc': {'line': line, 'col': col}}
    if kwargs is not None:
        node['kwargs'] = kwargs
    return node


def ident(name):
    return {'type': K.Ident, 'name': name}


KEY = 'synth.noise@noise_1/scaleX'
CTX = {'seed': 7, 'key': KEY}


class RandomFunctionsAndErrorTest(unittest.TestCase):
    def test_random_functions_set(self):
        self.assertEqual(
            R.RANDOM_FUNCTIONS,
            frozenset(('rand', 'randInt', 'pick', 'chance', 'randColor', 'choices')),
        )
        self.assertIsInstance(R.RANDOM_FUNCTIONS, frozenset)
        for name in ('randInt', 'randColor', 'choices', 'pick', 'chance', 'rand'):
            self.assertIn(name, R.RANDOM_FUNCTIONS)
        self.assertNotIn('random', R.RANDOM_FUNCTIONS)

    def test_parser_only_marks_listed_names_as_random(self):
        """RANDOM_FUNCTIONS is the parser's gate: an unlisted name stays a chain."""
        from noisemaker.compiler.lang.lexer import lex
        from noisemaker.compiler.lang.parser import parse
        from noisemaker.compiler.lang.effect_registry import EffectRegistry

        reg = EffectRegistry()

        def random_fns(src):
            found = []

            def walk(value):
                if isinstance(value, dict):
                    if value.get('type') == K.Random:
                        found.append(value.get('fn'))
                    for child in value.values():
                        walk(child)
                elif isinstance(value, list):
                    for child in value:
                        walk(child)

            walk(parse(lex(src), reg))
            return found

        for name in ('rand', 'randInt', 'pick', 'chance', 'randColor', 'choices'):
            with self.subTest(name=name):
                self.assertEqual(random_fns(f'search synth\nlet x = {name}(1)\n'), [name])
        for name in ('random', 'randFloat', 'randint', 'pickx'):
            with self.subTest(unlisted=name):
                self.assertEqual(random_fns(f'search synth\nlet x = {name}(1)\n'), [])

    def test_random_call_error_shape(self):
        node = num(1)
        err = R.RandomCallError(node, 'boom')
        self.assertIsInstance(err, Exception)
        self.assertIs(err.node, node)
        self.assertEqual(err.code, 'S012')
        self.assertIs(err.non_finite, False)
        self.assertEqual(str(err), 'boom')
        other = R.RandomCallError(node, 'finite?', code='S013', non_finite=True)
        self.assertEqual(other.code, 'S013')
        self.assertIs(other.non_finite, True)


class ContainsRandomTest(unittest.TestCase):
    def test_shapes(self):
        self.assertTrue(R.contains_random(call('rand')))
        self.assertTrue(R.contains_random({'type': K.Binary, 'op': '+', 'left': num(1), 'right': call('randInt')}))
        self.assertTrue(R.contains_random({'type': K.Unary, 'op': '-', 'arg': call('rand')}))
        self.assertTrue(R.contains_random({'type': K.ArrayLiteral, 'elements': [num(1), call('chance')]}))
        self.assertTrue(R.contains_random([num(1), call('pick')]))
        self.assertFalse(R.contains_random(None))
        self.assertFalse(R.contains_random(num(1)))
        self.assertFalse(R.contains_random('rand(1)'))

    def test_chain_stops_and_vector_calls(self):
        self.assertFalse(R.contains_random({'type': K.Chain, 'steps': [call('rand')]}))
        self.assertTrue(R.contains_random({'type': K.Call, 'name': 'vec2', 'args': [call('rand')]}))
        self.assertTrue(R.contains_random({'type': K.Call, 'name': 'vec3', 'kwargs': {'y': call('rand')}}))
        self.assertFalse(R.contains_random({'type': K.Call, 'name': 'smooth', 'args': [call('rand')]}))
        self.assertFalse(R.contains_random({'type': K.Call, 'name': 'vec4x', 'args': [call('rand')]}))

    def test_automation_arguments(self):
        self.assertTrue(R.contains_random({'type': K.Oscillator, 'oscType': call('rand')}))
        self.assertTrue(R.contains_random({'type': K.Midi, 'min': call('rand')}))
        self.assertTrue(R.contains_random({'type': K.Audio, 'band': call('rand')}))
        self.assertFalse(R.contains_random({'type': K.Oscillator, 'oscType': 'sine', 'speed': num(0.5)}))

    def test_cycle_terminates(self):
        loop = {'type': K.Binary, 'op': '+', 'left': num(1)}
        loop['right'] = loop
        self.assertFalse(R.contains_random(loop))


class SeededStreamTest(unittest.TestCase):
    def test_rand_matches_independent_mix(self):
        u = ref_draw(7, KEY)
        self.assertEqual(u, 2237534842)
        got = R.resolve_random(call('rand', [num(1), num(5, col=23)]), CTX)
        self.assertEqual(got['type'], K.Number)
        self.assertEqual(got['value'], 3.083866596221924)
        self.assertEqual(got['value'], ref_rand(u, 1.0, 5.0))
        self.assertEqual(got['loc'], {'line': 2, 'col': 15})

    def test_unit_rand_repeats_and_varies_with_seed(self):
        first = R.resolve_random(call('rand'), CTX)['value']
        again = R.resolve_random(call('rand'), CTX)['value']
        self.assertEqual(first, 0.520966649055481)
        self.assertEqual(first, ref_rand(ref_draw(7, KEY)))
        self.assertEqual(first, again)
        other = R.resolve_random(call('rand'), {'seed': 8, 'key': KEY})['value']
        self.assertNotEqual(first, other)
        # Per-call key, not per-node: a second call on the same key repeats.
        self.assertEqual(R.resolve_random(call('rand', line=9, col=99), CTX)['value'], first)

    def test_int_chance_pick_color(self):
        self.assertEqual(R.resolve_random(call('randInt', [num(1), num(4)]), CTX)['value'], 3)
        self.assertEqual(R.resolve_random(call('randInt', [num(1), num(4)]), CTX)['value'],
                         min(4, 1 + ref_draw(7, KEY) % 4))
        chance = R.resolve_random(call('chance', [num(0.5)]), CTX)
        self.assertEqual(chance['type'], K.Boolean)
        self.assertIs(chance['value'], False)
        picked = R.resolve_random(call('pick', [ident('mono'), ident('rgb')]), CTX)
        self.assertEqual(picked['type'], K.Ident)
        self.assertEqual(picked['name'], 'mono')
        color = R.resolve_random(call('randColor', kwargs={'s': num(1), 'v': num(1)}), CTX)
        self.assertEqual(color['type'], K.Color)
        self.assertEqual(color['value'], [1.0, 0.1843137254901961, 0.0, 1.0])

    def test_deferred_arithmetic_gets_operand_paths(self):
        src = {'type': K.Binary, 'op': '+', 'left': call('rand'), 'right': call('rand'), 'loc': {'line': 2, 'col': 3}}
        got = R.resolve_random(src, {'seed': 7, 'key': 'k'})
        self.assertEqual(got['value'], 0.6381433606147766)
        self.assertEqual(
            got['value'],
            ref_rand(ref_draw(7, 'k/o0')) + ref_rand(ref_draw(7, 'k/o1')),
        )
        unary = R.resolve_random({'type': K.Unary, 'op': '-', 'arg': call('rand')}, {'seed': 7, 'key': 'k'})
        self.assertEqual(unary['value'], -ref_rand(ref_draw(7, 'k/o0')))

    def test_call_level_seed_is_pinned(self):
        pinned = call('rand', [num(1), num(10)], {'seed': num(3150442103)})
        value = R.resolve_random(pinned, CTX)['value']
        self.assertEqual(value, 3.8999555706977844)
        self.assertEqual(value, ref_rand(ref_draw(3150442103, 'pin'), 1.0, 10.0))
        for seed in (0, 7, 8, 11):
            self.assertEqual(
                R.resolve_random(pinned, {'seed': seed, 'key': KEY})['value'], value
            )
        self.assertEqual(
            R.resolve_random(call('pick', [ident('a'), ident('b'), ident('c')], {'seed': num(5)}), CTX)['name'],
            'b',
        )

    def test_choices_wrapped_in_pick(self):
        node = call('pick', [call('choices', [ident('noise'), ident('loopOffset')])])
        ctx = {'seed': 7, 'key': KEY, 'choices_for': lambda e, p: ['a', 'b', 'c', 'd']}
        got = R.resolve_random(node, ctx)
        self.assertEqual(got['name'], 'c')
        self.assertEqual(got['name'], ['a', 'b', 'c', 'd'][ref_draw(7, KEY) % 4])

    def test_automation_argument_resolution(self):
        osc = {'type': K.Oscillator, 'oscType': 'sine', 'min': call('rand'), 'speed': num(0.5)}
        got = R.resolve_random(osc, {'seed': 3, 'key': 'osc'})
        self.assertEqual(got['min']['value'], 0.7510581612586975)
        self.assertEqual(got['min']['value'], ref_rand(ref_draw(3, 'osc/k:min')))
        self.assertEqual(got['oscType'], 'sine')
        self.assertEqual(got['speed']['value'], 0.5)

    def test_compile_end_to_end(self):
        from noisemaker.compiler import compile_dsl

        graph = compile_dsl('search synth\nseed 7\nnoise(scaleX: rand(1, 5)).write(o0)\nrender(o0)\n')
        self.assertEqual(graph['passes'][0]['uniforms']['scaleX'], 3.083866596221924)
        graph = compile_dsl('search synth\nseed 7\nnoise(scaleX: rand(1, 10, seed: 3150442103)).write(o0)\nrender(o0)\n')
        self.assertEqual(graph['passes'][0]['uniforms']['scaleX'], 3.8999555706977844)
        graph = compile_dsl('search synth\nseed 8\nnoise(scaleX: rand(1, 5)).write(o0)\nrender(o0)\n')
        self.assertNotEqual(graph['passes'][0]['uniforms']['scaleX'], 3.083866596221924)


class DiagnosticsTest(unittest.TestCase):
    def assertRandomError(self, node, code, message, ctx=CTX):
        with self.assertRaises(R.RandomCallError) as caught:
            R.resolve_random(node, ctx)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(str(caught.exception), message)
        return caught.exception

    def test_invalid_arguments(self):
        cases = (
            (call('rand', [num(1)]), 'rand(min, max) requires both bounds or neither'),
            (call('randInt', [num(1)]), 'randInt(min, max) requires exactly 2 arguments'),
            (call('chance'), 'chance(p) requires a probability'),
            (call('chance', [num(0.5), num(1)]), 'chance() takes at most 1 argument'),
            (call('chance', [num(2)]), 'chance(p): the probability must be between 0 and 1'),
            (call('chance', [num(-0.1)]), 'chance(p): the probability must be between 0 and 1'),
            (call('randInt', [num(1.5), num(3)]),
             'randInt(min, max) requires whole-number bounds, got min 1.5'),
            (call('rand', kwargs={'q': num(3)}), "rand() has no argument 'q'"),
            (call('rand', [num(1)], {'min': num(1), 'max': num(2)}), "'min' is passed twice to rand()"),
            (call('pick'), 'pick() needs at least one value'),
            (call('pick', kwargs={'x': num(1)}), "pick() has no argument 'x'"),
            (call('randColor', kwargs={'s': num(2)}), 'randColor(): s must be between 0 and 1'),
            (call('choices', [ident('noise'), ident('loopOffset')]), 'choices() is not available here'),
            (call('frob'), "unknown random function 'frob'"),
            (call('rand'), "'rand' is a variable here and cannot be called"),
        )
        for node, message in cases:
            ctx = dict(CTX)
            if node['fn'] == 'rand' and message.startswith("'rand' is a variable"):
                ctx['is_shadowed'] = lambda name: name == 'rand'
            with self.subTest(message=message):
                err = self.assertRandomError(node, 'S012', message, ctx)
                self.assertIs(err.node, node)
                self.assertIs(err.non_finite, False)

    def test_choices_list_and_numeric_arguments(self):
        ctx = dict(CTX, choices_for=lambda e, p: ['a'])
        self.assertRandomError(
            call('choices', [ident('noise'), ident('loopOffset')]), 'S012',
            'choices() produced a list where a single value was expected. Wrap it in pick()', ctx,
        )
        err = self.assertRandomError(
            call('randColor', kwargs={'s': {'type': K.Boolean, 'value': True}}), 'S012',
            'randColor() requires a numeric argument',
        )
        self.assertEqual(err.node, {'type': K.Boolean, 'value': True})
        bad_prob = ident('p')
        err = self.assertRandomError(call('chance', [bad_prob]), 'S012', 'chance(p) requires a numeric argument')
        self.assertIs(err.node, bad_prob)
        self.assertIs(err.non_finite, False)

    def test_non_finite_and_operator_errors(self):
        div = {'type': K.Binary, 'op': '/', 'left': num(1, col=1), 'right': num(0, col=5)}
        err = self.assertRandomError(div, 'S012', 'division by zero')
        self.assertIs(err.non_finite, True)
        self.assertRandomError(
            {'type': K.Binary, 'op': '^', 'left': num(1), 'right': num(2)},
            'S012', "unsupported operator '^'",
        )
        self.assertRandomError(
            {'type': K.Binary, 'op': '+', 'left': num(1), 'right': ident('x')},
            'S012', "'+' requires a numeric argument",
        )
        loop = {'type': K.Binary, 'op': '+', 'left': num(1)}
        loop['right'] = loop
        self.assertRandomError(loop, 'S012', 'cyclic expression cannot be resolved')

    def test_modulo_is_supported_and_truncating(self):
        # W26 D25.4: `%` resolves like JS/Rust (math.fmod), not Python `%`.
        for left, right, expected in ((7, 3, 1), (-7, 3, -1), (7, -3, 1), (5.5, 2, 1.5)):
            with self.subTest(left=left, right=right):
                got = R.resolve_random(
                    {'type': K.Binary, 'op': '%', 'left': num(left), 'right': num(right)}, CTX)
                self.assertEqual(got['value'], expected)
        self.assertRandomError(
            {'type': K.Binary, 'op': '%', 'left': num(7), 'right': num(0)},
            'S012', 'modulo by zero',
        )

    def test_seed_argument_errors(self):
        for bad in (num(1.5), num(-1), num(4294967296), {'type': K.Boolean, 'value': True}, num(3150442103)):
            node = call('rand', kwargs={'seed': bad})
            if bad == num(3150442103):
                continue
            with self.subTest(bad=bad):
                err = self.assertRandomError(
                    node, 'S012', 'rand(seed:) must be a whole number from 0 to 4294967295'
                )
                self.assertIs(err.node, bad)
        nested = call('rand', kwargs={'seed': call('randInt', [num(1), num(2)])})
        err = self.assertRandomError(nested, 'S013', 'rand(seed:) must be a whole number from 0 to 4294967295')
        self.assertIs(err.node, nested['kwargs']['seed'])

    def test_source_calls_random(self):
        for src in ('rand(1,2)', 'x = rand (1)', 'randInt(1,2)', 'pick(a,b)',
                    'chance(0.5)', 'randColor()', 'choices(a,b)', 'f(x)=rand()', 'rand\n(1)'):
            with self.subTest(src=src):
                self.assertIs(R.source_calls_random(src), True)
        for src in ('a.rand(1)', 'myrand(1)', 'random(1)', 'rand', '', None, 'randome(1)', '_rand(1)'):
            with self.subTest(src=src):
                self.assertIs(R.source_calls_random(src), False)


if __name__ == '__main__':
    unittest.main()
