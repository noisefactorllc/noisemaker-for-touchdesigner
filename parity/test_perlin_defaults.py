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


if __name__ == '__main__':
    unittest.main()
