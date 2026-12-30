#!/usr/bin/env python3
"""A texture call that names the let it is written in is refused (2.x).

`let c = blendMode(blendTex: c())` calls `c` inside its own declaration, so the
argument can only be the blend it feeds: a cycle, not a captured texture. The
reference (pre.27 and pre.47, pin 0bd35aa1, reference/02 §2.10 + §5.3) refuses
that call with S005 at the call site; it does not draw the blend twice and it
does not ban the name.

The counter-cases keep a blanket ban from creeping in. An unused `c` never
draws, so `noise().write(o0)` compiles and the noise draws seed 8.
A let c = noise() before the blend is what the c() argument captures, so the call stays legal.
Repeated names and nested effect chains stay legal on their own, and their
arguments bind the pass that really produced them.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

HEAD = 'search synth, mixer\nseed 7\n'

SELF_CALL = HEAD + (
    'let c = blendMode(blendTex: c())\n'
    'noise().c().write(o0)\n'
    'render(o0)\n'
)

UNUSED = HEAD + (
    'let c = blendMode(blendTex: c())\n'
    'noise().write(o0)\n'
    'render(o0)\n'
)

EARLIER = HEAD + (
    'let c = noise()\n'
    'let c = blendMode(blendTex: c())\n'
    'noise().c().write(o0)\n'
    'render(o0)\n'
)

# Two `q` bindings, then a nested effect chain over the latest one. The first
# q is never drawn. The chain input is the noise() in front of .c() (node_0,
# seed 61). The argument reads the second q (node_1, seed 3) through
# focusBlur (node_2).
REPEATED = HEAD + (
    'let q = noise()\n'
    'let q = noise()\n'
    'let c = blendMode(blendTex: q().focusBlur())\n'
    'noise().c().write(o0)\n'
    'render(o0)\n'
)

# A single earlier noise captured through a nested effect chain.
NESTED = HEAD + (
    'let a = noise()\n'
    'let b = blendMode(blendTex: a().focusBlur())\n'
    'noise().b().write(o0)\n'
    'render(o0)\n'
)


# A let whose own argument reaches it through a chain input:
# `noise().c()` inside the blend that `c` stores feeds that blend itself.
NESTED_SELF_CALL = HEAD + (
    'let c = blendMode(blendTex: noise().c())\n'
    'noise().c().write(o0)\n'
    'render(o0)\n'
)

# Mutual capture: `a` reads `b`, `b` reads `a`, and `a` is drawn.
MUTUAL = HEAD + (
    'let a = blendMode(blendTex: noise().b())\n'
    'let b = blendMode(blendTex: noise().a())\n'
    'noise().a().write(o0)\n'
    'render(o0)\n'
)


def _graph(src):
    return compile_graph(src, EffectRegistry.load_from_directory())


def _errors(src):
    try:
        _graph(src)
    except CompileError as exc:
        return [d for d in (exc.diagnostics or []) if d.get('severity') == 'error']
    return []


def _by_id(graph):
    return {p['nodeId']: p for p in graph['passes']}


def _blends(graph):
    return [p for p in graph['passes'] if p['func'] == 'blendMode']


def _seeds(graph):
    return [p['uniforms'].get('seed') for p in graph['passes']
            if p['func'] == 'noise']


class RecursiveTextureCallTest(unittest.TestCase):
    def test_active_self_call_is_refused_with_s005_at_the_call_site(self):
        errors = _errors(SELF_CALL)
        self.assertEqual(['S005'], [d['code'] for d in errors])
        # The refused node is the `c()` in the let's argument, on line 3 at
        # column 29, and the identifier reported is the blend it feeds.
        self.assertEqual(3, errors[0]['line'])
        self.assertEqual(29, errors[0]['column'])
        self.assertEqual('blendMode', errors[0]['identifier'])
        self.assertIn('Illegal chain structure', errors[0]['message'])

    def test_nested_active_self_call_is_refused_with_s005(self):
        # `noise().c()` inside the blend that `c` stores feeds that blend, so
        # the nested call re-reads the very expansion being drawn.
        errors = _errors(NESTED_SELF_CALL)
        self.assertEqual(['S005'], [d['code'] for d in errors])
        self.assertEqual(3, errors[0]['line'])
        self.assertEqual('blendMode', errors[0]['identifier'])
        self.assertIn('Illegal chain structure', errors[0]['message'])
        # The site is the `c()` inside `noise().c()`, not the chain input.
        self.assertEqual(37, errors[0]['column'])

    def test_mutual_saved_calls_are_refused_with_s005(self):
        # `a` reads `b`, `b` reads `a`: the cycle is caught at the call site
        # and the earlier-capture path stays untouched.
        errors = _errors(MUTUAL)
        self.assertEqual(['S005'], [d['code'] for d in errors])
        self.assertIn('Illegal chain structure', errors[0]['message'])

    def test_unused_self_call_still_compiles(self):
        graph = _graph(UNUSED)
        self.assertEqual(['noise', 'blit'], [p['func'] for p in graph['passes']])
        self.assertEqual([8], _seeds(graph))

    def test_earlier_captured_noise_keeps_the_argument_legal(self):
        self.assertEqual([], _errors(EARLIER))
        graph = _graph(EARLIER)
        by_id = _by_id(graph)
        blend, = _blends(graph)

        # The chain input is the noise() in front of .c() (node_0, seed 22).
        # The argument is the earlier let c (node_1, seed 83).
        self.assertEqual('node_0_out', blend['inputs']['inputTex'])
        self.assertEqual(by_id['node_0']['outputs']['fragColor'],
                         blend['inputs']['inputTex'])
        self.assertEqual(by_id['node_1']['outputs']['fragColor'],
                         blend['inputs']['tex'])
        self.assertNotEqual(blend['inputs']['inputTex'],
                            blend['inputs']['tex'])

        self.assertEqual([22, 83], _seeds(graph))
        self.assertEqual(22, by_id['node_0']['uniforms']['seed'])
        self.assertEqual(83, by_id['node_1']['uniforms']['seed'])

        # One draw only: the blit takes the blend, not the captured noise.
        blits = [p for p in graph['passes'] if p['func'] == 'blit']
        self.assertEqual(['node_2_out'], [p['inputs']['src'] for p in blits])

    def test_repeated_names_and_nested_effects_are_not_banned(self):
        cases = (
            # src, producer feeding the blend, its own input, chain input.
            (REPEATED, 'node_2', 'node_1', 'node_0'),
            (NESTED, 'node_2', 'node_1', 'node_0'),
        )
        for src, producer, upstream, chain in cases:
            with self.subTest(src=src.splitlines()[3]):
                graph = _graph(src)
                by_id = _by_id(graph)
                blend, = _blends(graph)

                # No pass consumes its own output: nothing collapses into a
                # self-reference and no name is refused.
                for passed in graph['passes']:
                    self.assertNotIn(passed['outputs'].get('fragColor'),
                                     passed['inputs'].values())

                # The capture binds the pass that really produced it, and that
                # pass is reachable in the graph.
                self.assertEqual(by_id[producer]['outputs']['fragColor'],
                                 blend['inputs']['tex'])
                self.assertIn(producer, by_id)
                self.assertEqual(by_id[chain]['outputs']['fragColor'],
                                 blend['inputs']['inputTex'])
                self.assertNotEqual(blend['inputs']['inputTex'],
                                    blend['inputs']['tex'])
                self.assertEqual(by_id[upstream]['outputs']['fragColor'],
                                 by_id[producer]['inputs']['inputTex'])

        # The two noises are the chain input (61) and the second q (3). The
        # first q draws nothing.
        repeated = _graph(REPEATED)
        by_id = _by_id(repeated)
        self.assertEqual([61, 3], _seeds(repeated))
        self.assertEqual([22, 96], _seeds(_graph(NESTED)))
        self.assertEqual(['node_3_out'],
                         [p['inputs']['src'] for p in repeated['passes']
                          if p['func'] == 'blit'])


if __name__ == '__main__':
    unittest.main()
