"""A nested partial's seed key survives the copy of its binding (2.x).

"let b = a()" is a let of its own and draws its own seed. "let c = b"
copies b, so c() has the seed of b. An effect inside an argument of a let
is counted once, where the let is written.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

_REGISTRY = None


def _registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def _passes(src):
    return [(p['func'], p['uniforms'].get('seed'))
            for p in compile_graph(src, _registry())['passes']]


def _noise_seeds(tail):
    src = ('search synth, mixer\n'
           'seed 7\n'
           'let a = noise()\n'
           'let b = a()\n'
           'let c = b\n'
           + tail +
           'render(o0)\n')
    return [seed for func, seed in _passes(src) if func == 'noise']


def _blend_source(tail):
    return ('search synth, mixer\n'
            'seed 7\n'
            'let a = blendMode(blendTex: noise())\n'
            'let b = a()\n'
            'let c = b\n'
            + tail +
            'render(o0)\n')


def _blend_noise_seeds(tail):
    return [seed for func, seed in _passes(_blend_source(tail)) if func == 'noise']


def _blendtex_bindings(graph):
    """Resolve each blendMode's blendTex input to its producer pass by output key."""
    producers = {p['outputs'].get('fragColor'): p for p in graph['passes']}
    bindings = []
    for p in graph['passes']:
        if p['func'] != 'blendMode':
            continue
        key = p['inputs'].get('tex')
        producer = producers.get(key, {})
        bindings.append((key, producer.get('func'),
                         producer.get('uniforms', {}).get('seed')))
    return bindings


class SeedCopyTest(unittest.TestCase):
    def test_let_copied_through_two_names_keeps_declaration_seed(self):
        # The copy is still b's element, so `c()` renders with b's seed:
        # 22, not the 83 a fresh draw at the copy site produced.
        self.assertEqual(_noise_seeds('c().write(o0)\n'), [22])

    def test_direct_copy_control(self):
        # Control: each call of a has the seed that a drew where it was
        # declared (96). Only the stored-copy path keeps the let's seed.
        self.assertEqual(_noise_seeds('a().write(o0)\n'), [96])

    def test_blend_let_inline_argument_keeps_its_key(self):
        # The blendTex noise is counted once, at the let: 22 outer, 50
        # stored argument, 61 closing noise.
        self.assertEqual(_blend_noise_seeds('noise().c().noise().write(o0)\n'),
                         [22, 50, 61])

    def test_second_b_repeats_without_a_new_draw(self):
        # A second `b` repeats 50 without a new draw: both blendTex
        # lookups land on the same stored producer, and only the closing
        # noise draws again (61). Neither blendMode pass is inspected for
        # a seed; each blendTex key is resolved to its producer pass.
        tail = 'noise().b().b().noise().write(o0)\n'
        self.assertEqual(_blend_noise_seeds(tail), [22, 50, 50, 61])
        graph = compile_graph(_blend_source(tail), _registry())
        bindings = _blendtex_bindings(graph)
        self.assertEqual(len(bindings), 2)
        for key, func, seed in bindings:
            self.assertEqual(func, 'noise')
            self.assertEqual(seed, 50)
        # Both blendTex inputs point at a stored producer, not the outer
        # or closing noise; the repeat copies the stored argument again.
        self.assertEqual(bindings[0][0], 'node_1_out')
        self.assertEqual(bindings[1][0], 'node_3_out')
        self.assertEqual(_blend_noise_seeds('noise().b().noise().write(o0)\n'),
                         [22, 50, 61])


if __name__ == '__main__':
    unittest.main()
