"""A value `let` named after a catalog effect must not shadow that effect (2.x).

Let resolution (shipped noisemaker 2.x b7183c17) keys on what the let *holds*,
not on its name: only a let bound to a chain/call is callable, so `let noise =
0.5` followed by `noise().blur(...)` still draws synth.noise and filter.blur.

Both directions are pinned against the real compiler and both are checked for
non-vacuity by distinct uniforms: the shadowing probes set scaleX/radiusX, so a
masked or renamed effect would change the pass list or the uniform values, and
each value-let case is also compared to the plain graph, pass for pass. The
opposite direction proves the compiler genuinely does substitute effect-bound
lets, so the value-let cases cannot pass by never resolving a let at all.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

SEARCH = 'search synth, mixer, filter, render\n'

# Distinct values: a masked noise would lose scaleX, a masked blur radiusX.
CHAIN = 'noise(scaleX: 7).blur(radiusX: 2).write(o0)\n'
CHAIN_KEYS = ['synth.noise', 'filter.blur', 'filter.blur']
# Only the parameter each effect owns: noise's scaleX, blur's radiusX.
OWNED = {'synth.noise': ('scaleX',), 'filter.blur': ('radiusX',)}
CHAIN_UNIFORMS = [{'scaleX': 7.0}, {'radiusX': 2}, {'radiusX': 2}]

# Numeric, boolean, array/color and osc values: none of them is callable.
VALUE_LETS = ('0.5', 'true', '[0.5, 0.25]', "'red'",
              'osc(type: oscKind.sine, speed: 2)')

EFFECT_NAMES = ('noise', 'blur', 'solid')


def normalized(graph):
    """Graph without the per-compile id/source fields."""
    return {k: v for k, v in graph.items() if k not in ('id', 'source')}


def effect_keys(graph):
    return [p.get('effectKey') for p in graph['passes'] if p.get('effectKey')]


def effect_uniforms(graph):
    """The parameter each pass's own effect declares, in pass order."""
    return [{k: v for k, v in p['uniforms'].items() if k in OWNED[p['effectKey']]}
            for p in graph['passes'] if p.get('effectKey') in OWNED]


def codes(source, registry):
    tree = parse(lex(source), registry)
    return [d['code'] for d in validate(tree, registry)['diagnostics']]


class LetNonEffectShadowingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def compile(self, body):
        return compile_graph(SEARCH + body, self.registry)

    def assert_same_graph(self, source, plain):
        self.assertEqual(normalized(self.compile(source)),
                         normalized(self.compile(plain)))

    def test_chain_baseline_is_not_vacuous(self):
        graph = self.compile(CHAIN)
        self.assertEqual(effect_keys(graph), CHAIN_KEYS)
        self.assertEqual(effect_uniforms(graph), CHAIN_UNIFORMS)

    def test_value_lets_named_noise_keep_the_chain_head_call(self):
        for value in VALUE_LETS:
            with self.subTest(value=value):
                src = 'let noise = %s\n' % value + CHAIN
                self.assertEqual(codes(SEARCH + src, self.registry), [])
                graph = self.compile(src)
                self.assertEqual(effect_keys(graph), CHAIN_KEYS)
                self.assertEqual(effect_uniforms(graph), CHAIN_UNIFORMS)
                self.assert_same_graph(src, CHAIN)

    def test_value_lets_named_blur_keep_the_dotted_call(self):
        for value in VALUE_LETS:
            with self.subTest(value=value):
                src = 'let blur = %s\n' % value + CHAIN
                self.assertEqual(codes(SEARCH + src, self.registry), [])
                graph = self.compile(src)
                self.assertEqual(effect_keys(graph), CHAIN_KEYS)
                self.assertEqual(effect_uniforms(graph), CHAIN_UNIFORMS)
                self.assert_same_graph(src, CHAIN)

    def test_value_lets_named_for_other_effects_keep_both_calls(self):
        for name in EFFECT_NAMES:
            with self.subTest(name=name):
                src = 'let %s = 0.25\n' % name + CHAIN
                self.assertEqual(codes(SEARCH + src, self.registry), [])
                self.assert_same_graph(src, CHAIN)

    def test_value_let_named_noise_keeps_a_plain_head_call(self):
        src = 'let noise = 0.5\nnoise(scaleX: 7).write(o0)\n'
        self.assertEqual(codes(SEARCH + src, self.registry), [])
        graph = self.compile(src)
        self.assertEqual(effect_keys(graph), ['synth.noise'])
        self.assertEqual(effect_uniforms(graph), [{'scaleX': 7.0}])

    def test_value_let_still_binds_as_a_parameter(self):
        # The name keeps its value meaning inside an argument slot; only the
        # call position ignores it. 0.25 clamps to scaleX's minimum of 1.
        src = 'let blur = 0.25\nnoise(scaleX: blur).write(o0)\n'
        self.assertEqual(codes(SEARCH + src, self.registry), ['S002'])
        noise = [p for p in self.compile(src)['passes']
                 if p['effectKey'] == 'synth.noise']
        self.assertEqual(len(noise), 1)
        self.assertEqual(noise[0]['uniforms']['scaleX'], 1)

    def test_effect_let_expands_as_the_chain_head(self):
        src = 'let t = noise(scaleX: 7)\nt().write(o0)\n'
        self.assertEqual(codes(SEARCH + src, self.registry), [])
        self.assert_same_graph(src, 'noise(scaleX: 7).write(o0)\n')
        self.assertEqual(effect_keys(self.compile(src)), ['synth.noise'])

    def test_effect_let_expands_chained_after_a_dot(self):
        src = 'let t = blur(radiusX: 2)\nnoise(scaleX: 7).t().write(o0)\n'
        self.assertEqual(codes(SEARCH + src, self.registry), [])
        graph = self.compile(src)
        self.assertEqual(effect_keys(graph), CHAIN_KEYS)
        self.assertEqual(effect_uniforms(graph), CHAIN_UNIFORMS)
        self.assert_same_graph(src, CHAIN)

    def test_effect_let_takes_call_site_arguments(self):
        # The bound call itself expands, so call-site args merge over the let's.
        src = ('let t = blur(radiusX: 2)\n'
               'noise(scaleX: 7).t(radiusX: 4).write(o0)\n')
        self.assertEqual(codes(SEARCH + src, self.registry), [])
        self.assertEqual(effect_uniforms(self.compile(src)),
                         [{'scaleX': 7.0}, {'radiusX': 4}, {'radiusX': 4}])

    def test_effect_let_expands_inside_an_argument_slot(self):
        src = ('let s = solid(color: vec3(0.5, 0, 0))\n'
               'noise().blendMode(blendTex: s()).write(o0)\n')
        self.assertEqual(codes(SEARCH + src, self.registry), [])
        self.assertEqual(effect_keys(self.compile(src)),
                         ['synth.noise', 'synth.solid', 'mixer.blendMode'])

    def test_value_let_is_not_callable_as_an_effect(self):
        # Contrast: a value let is not an effect, so the positive cases above
        # cannot pass by treating every let as an op.
        src = 'let t = 0.5\nnoise().t().write(o0)\n'
        self.assertEqual(codes(SEARCH + src, self.registry), ['S001'])
        with self.assertRaises(CompileError):
            self.compile(src)


if __name__ == '__main__':
    unittest.main()
