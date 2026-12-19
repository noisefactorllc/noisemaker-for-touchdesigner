#!/usr/bin/env python3
"""Contract tests for noisemaker.compiler.lang.palette_expansion.

Mirrors the reference suite `shaders/tests/test_palette_expansion.js`
(shaders/src/runtime/palette-expansion.js): a 1-based palette index maps to the
palette uniforms, and any other value returns None.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "td"))

from noisemaker.compiler.lang.palette_expansion import (  # noqa: E402
    expand_mode,
    expand_vectors,
)


def vectors_dict(index):
    expanded = expand_vectors(index)
    return None if expanded is None else dict(expanded)


class PaletteExpansionTests(unittest.TestCase):
    def test_returns_none_for_out_of_range_index(self):
        for index in (0, -1, 56, 999):
            self.assertIsNone(expand_vectors(index), index)
            self.assertIsNone(expand_mode(index), index)

    def test_returns_none_for_non_integer_non_finite_and_non_numeric_inputs(self):
        for value in (float('nan'), None, 1.5, float('inf'), float('-inf'), 'foo', '1',
                      {}, [], True, False):
            self.assertIsNone(expand_vectors(value), repr(value))
            self.assertIsNone(expand_mode(value), repr(value))

    def test_index_3_returns_correct_rgb_data(self):
        result = vectors_dict(3)
        self.assertIsNotNone(result)
        self.assertEqual([0.5, 0.5, 0.5], result['paletteAmp'])
        self.assertEqual([0.5, 0.5, 0.5], result['paletteOffset'])
        self.assertEqual([0.3, 0.2, 0.2], result['palettePhase'])
        self.assertEqual(3, expand_mode(3))

    def test_index_12_returns_hsv_mode(self):
        self.assertEqual(1, expand_mode(12))

    def test_index_40_returns_oklab_mode(self):
        result = vectors_dict(40)
        self.assertIsNotNone(result)
        self.assertEqual(2, expand_mode(40))
        self.assertEqual([0.42, 0.0, 0.0], result['paletteAmp'])
        self.assertEqual([2.0, 2.0, 2.0], result['paletteFreq'])

    def test_index_55_last_entry(self):
        self.assertEqual(0.68, vectors_dict(55)['paletteAmp'][0])

    def test_returned_arrays_are_copies(self):
        a = vectors_dict(3)
        b = vectors_dict(3)
        a['paletteAmp'][0] = 999.0
        a['paletteOffset'][1] = 888.0
        a['paletteFreq'][2] = 777.0
        a['palettePhase'][0] = 666.0
        self.assertEqual(0.5, b['paletteAmp'][0])
        self.assertEqual(0.5, b['paletteOffset'][1])
        self.assertEqual(1.0, b['paletteFreq'][2])
        self.assertEqual(0.3, b['palettePhase'][0])


if __name__ == "__main__":
    unittest.main()
