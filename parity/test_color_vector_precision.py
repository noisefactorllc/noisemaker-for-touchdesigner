"""vec3/vec4 color arguments keep full numeric precision (2.x).

The shipped 2.x color contract (noisemaker 2.x 29a16c15 / b1972b6f) resolves a
positional `vec3()`/`vec4()` on a `color` parameter through
`_resolve_color_arg` (reference validator.js:2820-2844), which copies each
finite NUMBER component verbatim. Only a `#rrggbb` HEX literal goes through
`int(pair, 16) / 255` (parser.py:1446-1462), the one path that lands on an
8-bit lattice: `#1a1a1a` is 0.10196078431372549, not 0.1.

These tests pin that split: vec color arguments must reach both the validated
plan args and the compiled graph uniforms unchanged, including HDR values above
1.0, and must not be quantized to the 8-bit hex lattice.
"""

import copy
import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

# int(0x1a, 16) / 255: the 8-bit value 0.1 would collapse to.
HEX_0_1A = 0x1A / 255.0
assert HEX_0_1A == 0.10196078431372549


def _solid_src(expr):
    return ('search synth, render\n'
            f'solid(color: {expr}).write(o0)\n'
            'render(o0)\n')


def _text_src(expr):
    return ('search synth, filter, render\n'
            f'solid().text(color: {expr}).write(o0)\n'
            'render(o0)\n')


class ColorVectorPrecisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    # --- helpers ---------------------------------------------------------

    def _graph_uniform(self, src, effect_key, arg='color'):
        graph = compile_graph(src, self.registry)
        return [p['uniforms'].get(arg) for p in graph['passes']
                if p['effectKey'] == effect_key]

    def _plan_arg(self, src, arg='color', call_name=None):
        out = validate(parse(lex(src), self.registry), self.registry)
        chain = out['plans'][0]['chain']
        if call_name is None:
            return chain[0]['args'].get(arg)
        matches = [c['args'].get(arg) for c in chain if c.get('op', '').split('.')[-1] == call_name]
        self.assertEqual(len(matches), 1, chain)
        return matches[0]

    def _assert_exact(self, expr, expected, effect_key='synth.solid', src_fn=_solid_src,
                      call_name=None):
        src = src_fn(expr)
        with self.subTest(expr=expr, layer='plan'):
            self.assertEqual(self._plan_arg(src, call_name=call_name), expected)
        with self.subTest(expr=expr, layer='uniforms'):
            self.assertEqual(self._graph_uniform(src, effect_key), [expected])
        with self.subTest(expr=expr, layer='json'):
            graph = compile_graph(src, self.registry)
            round_tripped = json.loads(json.dumps(copy.deepcopy(graph)))
            self.assertEqual([p['uniforms'].get('color') for p in round_tripped['passes']
                              if p['effectKey'] == effect_key], [expected])

    # --- the contract: vec args are copied verbatim -----------------------

    def test_vec3_color_values_preserve_precision(self):
        self._assert_exact('vec3(0.1, 0.25, 0.75)', [0.1, 0.25, 0.75])

    def test_vec4_color_values_preserve_precision(self):
        self._assert_exact('vec4(0.1, 0.25, 0.75, 0.5)', [0.1, 0.25, 0.75, 0.5])

    def test_vec3_hdr_color_values_preserve_precision(self):
        self._assert_exact('vec3(2.5, 1.75, 9.5)', [2.5, 1.75, 9.5])

    def test_vec4_hdr_color_values_preserve_precision(self):
        self._assert_exact('vec4(3.25, 1.5, 0.125, 0.5)', [3.25, 1.5, 0.125, 0.5])

    def test_vec_color_on_hex_default_parameter_preserves_precision(self):
        # filter.text's own default is '#ffffff'; the vec arg still wins and is
        # carried verbatim, not re-encoded through the hex path.
        self._assert_exact('vec3(0.1, 0.25, 0.75)', [0.1, 0.25, 0.75],
                           effect_key='filter.text', src_fn=_text_src, call_name='text')
        self._assert_exact('vec4(0.1, 0.25, 0.75, 0.5)', [0.1, 0.25, 0.75, 0.5],
                           effect_key='filter.text', src_fn=_text_src, call_name='text')

    def test_vec4_color_on_four_component_default_preserves_precision(self):
        # zone0_bounds is a color parameter whose default has four components,
        # so it exercises the vec4-of-arity-4 branch against a vec4 default.
        src = ('search synth, render\n'
               'solid().remap(zone0_bounds: vec4(0.1, 1.25, 0.25, 0.75)).write(o0)\n'
               'render(o0)\n')
        self.assertEqual(self._plan_arg(src, 'zone0_bounds', call_name='remap'),
                         [0.1, 1.25, 0.25, 0.75])
        self.assertEqual(self._graph_uniform(src, 'synth.remap', 'zone0_bounds'),
                         [[0.1, 1.25, 0.25, 0.75]])

    def test_vec_color_components_are_not_8bit_quantized(self):
        # 0.1 must stay 0.1; the 8-bit lattice neighbour is 0x1a/255.
        graph = compile_graph(_solid_src('vec3(0.1, 0.25, 0.75)'), self.registry)
        color = [p['uniforms']['color'] for p in graph['passes']
                 if p['effectKey'] == 'synth.solid'][0]
        self.assertEqual(color, [0.1, 0.25, 0.75])
        self.assertNotEqual(color[0], HEX_0_1A)
        for channel in color:
            self.assertNotEqual(channel, round(channel * 255) / 255.0)

    def test_hdr_components_are_not_clamped_or_quantized(self):
        graph = compile_graph(_solid_src('vec3(4.5, 2.25, 1.125)'), self.registry)
        color = [p['uniforms']['color'] for p in graph['passes']
                 if p['effectKey'] == 'synth.solid'][0]
        self.assertEqual(color, [4.5, 2.25, 1.125])
        self.assertTrue(all(c > 1.0 for c in color))

    # --- non-vacuity: the hex path really does quantize --------------------

    def test_hex_path_quantizes_so_the_vec_assertions_are_not_vacuous(self):
        hex_color = [p['uniforms']['color'] for p in
                     compile_graph(_solid_src('#1a1a1a'), self.registry)['passes']
                     if p['effectKey'] == 'synth.solid'][0]
        self.assertEqual(hex_color[0], HEX_0_1A)
        self.assertNotEqual(hex_color[0], 0.1)

        vec_color = [p['uniforms']['color'] for p in
                     compile_graph(_solid_src('vec4(0.1, 0.25, 0.75, 0.5)'), self.registry)['passes']
                     if p['effectKey'] == 'synth.solid'][0]
        self.assertEqual(vec_color[:3], [0.1, 0.25, 0.75])
        self.assertNotEqual(vec_color[0], hex_color[0])

    def test_distinct_inputs_stay_distinct(self):
        # A quantizing path would collapse these two; verbatim copy cannot.
        fine = [p['uniforms']['color'] for p in
                compile_graph(_solid_src('vec3(0.1, 0.2, 0.3)'), self.registry)['passes']
                if p['effectKey'] == 'synth.solid'][0]
        coarser = [p['uniforms']['color'] for p in
                   compile_graph(_solid_src('vec3(0.1, 0.2001, 0.3)'), self.registry)['passes']
                   if p['effectKey'] == 'synth.solid'][0]
        self.assertEqual(fine, [0.1, 0.2, 0.3])
        self.assertEqual(coarser, [0.1, 0.2001, 0.3])
        self.assertNotEqual(fine, coarser)
        self.assertNotEqual(round(0.2001 * 255) / 255.0, 0.2001)

    def test_no_diagnostics_are_emitted_for_valid_vec_colors(self):
        for expr in ('vec3(0.1, 0.25, 0.75)', 'vec4(0.1, 0.25, 0.75, 0.5)',
                     'vec3(2.5, 1.75, 9.5)'):
            with self.subTest(expr=expr):
                out = validate(parse(lex(_solid_src(expr)), self.registry), self.registry)
                self.assertEqual(out['diagnostics'], [])


if __name__ == '__main__':
    unittest.main()
