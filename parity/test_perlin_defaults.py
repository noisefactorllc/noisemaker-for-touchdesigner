"""2.x Perlin starter must fall back to the effect's own declared defaults."""

import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

PERLIN_DEF = REPO / 'td' / 'noisemaker' / 'effects' / 'synth' / 'perlin.json'


def _perlin_graph(registry, call):
    src = f'search synth\n{call}.write(o0)\nrender(o0)\n'
    graph = compile_graph(src, registry)
    return next(p for p in graph['passes'] if p['func'] == 'perlin')['uniforms']


def _perlin_pass(registry, call):
    src = f'search synth\n{call}.write(o0)\nrender(o0)\n'
    graph = compile_graph(src, registry)
    return next(p for p in graph['passes'] if p['func'] == 'perlin')


def _diagnostics(registry, call):
    """Validate without compiling: compile_graph only raises on errors."""
    from noisemaker.compiler.lang.lexer import lex
    from noisemaker.compiler.lang.parser import parse
    from noisemaker.compiler.lang.validator import validate
    src = f'search synth\n{call}.write(o0)\nrender(o0)\n'
    return validate(parse(lex(src), registry), registry)['diagnostics']


class PerlinDefaultsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()
        definition = json.loads(PERLIN_DEF.read_text(encoding='utf-8'))
        cls.scale = definition['globals']['scale']['default']
        cls.octaves = definition['globals']['octaves']['default']

    def test_omitted_arguments_use_active_effect_defaults(self):
        omitted = _perlin_graph(self.registry, 'perlin()')
        explicit = _perlin_graph(
            self.registry, f'perlin(scale: {self.scale}, octaves: {self.octaves})')
        self.assertEqual(omitted['scale'], self.scale)
        self.assertEqual(omitted['octaves'], self.octaves)
        self.assertEqual(omitted, explicit)

    def test_nondefault_overrides_win_and_remain_distinct(self):
        override = _perlin_graph(self.registry, 'perlin(scale: 80, octaves: 5)')
        omitted = _perlin_graph(self.registry, 'perlin()')
        self.assertEqual((override['scale'], override['octaves']), (80, 5))
        self.assertNotEqual(override['scale'], self.scale)
        self.assertNotEqual(override['octaves'], self.octaves)
        self.assertNotEqual(override, omitted)

        partial = _perlin_graph(self.registry, 'perlin(octaves: 5)')
        self.assertEqual(partial['octaves'], 5)
        self.assertEqual(partial['scale'], self.scale)

    def test_labelled_scale_leaves_octaves_at_the_registry_default(self):
        labelled = _perlin_graph(self.registry, 'perlin(_id: "hero", scale: 80)')
        self.assertNotEqual(80, self.scale)
        self.assertEqual(labelled['scale'], 80)
        self.assertEqual(labelled['octaves'], self.octaves)

    def test_fractional_octaves_round_to_three_while_scale_is_omitted(self):
        rounded = _perlin_graph(self.registry, 'perlin(_id: "hero", octaves: 2.5)')
        three = _perlin_graph(self.registry, 'perlin(_id: "hero", octaves: 3)')
        two = _perlin_graph(self.registry, 'perlin(_id: "hero", octaves: 2)')
        self.assertEqual(rounded['scale'], self.scale)
        self.assertEqual(rounded['octaves'], 3)
        self.assertEqual(rounded, three)
        self.assertNotEqual(rounded['octaves'], two['octaves'])
        self.assertEqual([], _diagnostics(self.registry, 'perlin(octaves: 2.5)'))

    def test_clamped_defaults_report_s002_at_the_argument(self):
        # Out-of-range values clamp after rounding, and the S002 location is
        # the argument literal, not the call.
        for call, key, got, want, column in (
                ('perlin(octaves: 9)', 'octaves', 9, 6, 17),
                ('perlin(octaves: 0)', 'octaves', 0, 1, 17),
                ('perlin(scale: 250)', 'scale', 250, 100, 15),
                ('perlin(_id: "hero", octaves: 9)', 'octaves', 9, 6, 30)):
            with self.subTest(call=call):
                uniforms = _perlin_pass(self.registry, call)['uniforms']
                self.assertEqual(uniforms[key], want)
                diagnostics = _diagnostics(self.registry, call)
                self.assertEqual(['S002'], [d['code'] for d in diagnostics])
                self.assertEqual((2, column),
                                 (diagnostics[0]['line'], diagnostics[0]['column']))
                self.assertIn('clamped to %d' % want, diagnostics[0]['message'])
                self.assertIn('got %s' % got, diagnostics[0]['message'])


if __name__ == '__main__':
    unittest.main()
