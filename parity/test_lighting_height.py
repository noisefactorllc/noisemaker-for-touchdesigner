#!/usr/bin/env python3
"""2.x: lighting keeps an explicit heightTex independent of its color sampler.

`noise().lighting(heightTex: read(o1))` must bind the lighting pass's heightMap
input to the texture written to o1, while inputTex keeps sampling the chain that
feeds the lighting step. Omitting heightTex leaves both inputs on that chain.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402


class LightingHeightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def _compile(self, height_arg):
        src = (
            'search synth, filter\n'
            'noise().write(o1)\n'
            'noise().write(o2)\n'
            'noise().lighting(' + height_arg + ').write(o0)\n'
            'render(o0)\n'
        )
        return compile_graph(src, self.registry)

    @staticmethod
    def _lighting_pass(graph):
        found = [p for p in graph['passes'] if p.get('effectKey') == 'filter.lighting']
        assert len(found) == 1, 'expected one lighting pass, got %d' % len(found)
        return found[0], next(i for i, p in enumerate(graph['passes']) if p is found[0])

    def test_height_map_binds_o1_while_input_tex_stays_on_the_chain(self):
        graph = self._compile('heightTex: read(o1)')
        lit, index = self._lighting_pass(graph)
        inputs = lit['inputs']
        self.assertEqual(inputs['heightMap'], 'global_o1')
        self.assertTrue(inputs['inputTex'].startswith('node_'), inputs['inputTex'])
        self.assertNotEqual(inputs['heightMap'], inputs['inputTex'])
        # inputTex is the pass that immediately precedes lighting on the main chain.
        self.assertEqual(inputs['inputTex'], graph['passes'][index - 1]['outputs']['fragColor'])
        blits = {p['outputs'].get('color'): i for i, p in enumerate(graph['passes'])
                 if p.get('passType') == 'blit'}
        self.assertLess(blits['global_o1'], index)
        self.assertLess(index, blits['global_o0'])

    def test_height_switches_to_o2_without_moving_the_color_sampler(self):
        lit_o1, _ = self._lighting_pass(self._compile('heightTex: read(o1)'))
        lit_o2, _ = self._lighting_pass(self._compile('heightTex: read(o2)'))
        self.assertEqual(lit_o1['inputs']['heightMap'], 'global_o1')
        self.assertEqual(lit_o2['inputs']['heightMap'], 'global_o2')
        # Only the height input moves; the color sampler is identical either way.
        self.assertEqual(lit_o1['inputs']['inputTex'], lit_o2['inputs']['inputTex'])
        self.assertNotEqual(lit_o1['inputs']['heightMap'], lit_o2['inputs']['heightMap'])

    def test_omitted_height_tex_self_samples_the_chain(self):
        lit, _ = self._lighting_pass(self._compile(''))
        inputs = lit['inputs']
        self.assertEqual(inputs['heightMap'], inputs['inputTex'])
        self.assertTrue(inputs['inputTex'].startswith('node_'), inputs['inputTex'])
        self.assertNotEqual(inputs['heightMap'], 'global_o1')

    def test_height_tex_none_unbinds_only_the_height_sampler(self):
        # `none` keeps the color sampler on the chain and leaves heightMap unbound
        # (the backend binds a 1x1 black TOP there, reference parity).
        graph = self._compile('heightTex: none')
        lit, _ = self._lighting_pass(graph)
        self.assertEqual(lit['inputs']['heightMap'], 'none')
        self.assertTrue(lit['inputs']['inputTex'].startswith('node_'),
                        lit['inputs']['inputTex'])

    def test_height_map_alias_binds_the_same_source_as_height_tex(self):
        # filter/lighting declares paramAliases {'heightMap': 'heightTex'}; both
        # spellings must reach the pass input named heightMap.
        via_alias = self._lighting_pass(self._compile('heightMap: read(o1)'))[0]
        via_canonical = self._lighting_pass(self._compile('heightTex: read(o1)'))[0]
        self.assertEqual(via_alias['inputs']['heightMap'], 'global_o1')
        self.assertEqual(via_alias['inputs'], via_canonical['inputs'])

    def test_height_tex_input_tex_self_samples_without_touching_globals(self):
        lit, _ = self._lighting_pass(self._compile('heightTex: inputTex'))
        self.assertEqual(lit['inputs']['heightMap'], lit['inputs']['inputTex'])

    def test_chained_lighting_keeps_the_explicit_height_after_a_plain_one(self):
        # The first (explicit) lighting step binds o1; the second, omitting
        # heightTex, must self-sample its own chain input rather than inherit o1.
        graph = compile_graph(
            'search synth, filter\n'
            'noise().lighting(heightTex: read(o1)).lighting().write(o0)\n'
            'noise().write(o1)\n'
            'render(o0)\n', self.registry)
        steps = [p for p in graph['passes'] if p.get('effectKey') == 'filter.lighting']
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0]['inputs']['heightMap'], 'global_o1')
        self.assertEqual(steps[1]['inputs']['heightMap'], steps[1]['inputs']['inputTex'])
        self.assertNotEqual(steps[1]['inputs']['heightMap'], 'global_o1')

    def test_alias_and_canonical_together_keep_the_canonical_source(self):
        # Declaration order must not matter: the canonical `heightTex` wins over
        # the `heightMap` alias in either spelling order, so a stray alias cannot
        # silently retarget the height sampler.
        for kwargs in ('heightTex: read(o1), heightMap: read(o2)',
                       'heightMap: read(o2), heightTex: read(o1)'):
            lit, _ = self._lighting_pass(self._compile(kwargs))
            self.assertEqual(lit['inputs']['heightMap'], 'global_o1', kwargs)

    def test_unknown_height_effect_reports_the_argument_location(self):
        # A bad heightTex effect is a compile error located on the offending
        # call inside the lighting argument list, not on the lighting step.
        src = ('search synth, filter\n'
               'noise().lighting(heightTex: nosuch()).write(o0)\n'
               'render(o0)\n')
        lines = src.splitlines()
        with self.assertRaises(CompileError) as caught:
            compile_graph(src, self.registry)
        diagnostics = caught.exception.diagnostics
        self.assertEqual([d['code'] for d in diagnostics], ['S001'])
        diag = diagnostics[0]
        self.assertEqual((diag['line'], diag['column']), (2, 29))
        self.assertEqual(diag['identifier'], 'nosuch')
        self.assertEqual(lines[diag['line'] - 1][diag['column'] - 1:][:6], 'nosuch')

    def test_lighting_pass_declares_height_map_from_height_tex_global(self):
        effect = self.registry.get_effect('filter.lighting')
        self.assertTrue(any(p['inputs'].get('heightMap') == 'heightTex' for p in effect.passes))


if __name__ == '__main__':
    unittest.main()
