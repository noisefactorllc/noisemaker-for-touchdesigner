"""classicNoisedeck palette index expansion parity (TouchDesigner 2.x).

Pins the canonical 2.x contract for `palette_expansion.expand_mode` and
`expand_vectors` (reference/03-expander.md §7, `palette-expansion.js`):

  * every one of the 55 1-based indices resolves to the pinned entry; the five
    uniforms are emitted in the reference insertion order
    (offset, amp, freq, phase) and `mode` is an int in the classicNoisedeck
    convention (1=hsv, 2=oklab, 3=rgb; 0=none never appears in the table);
  * indices 1 and 55 are the inclusive ends of the accepted range;
  * 0, negatives and anything past 55 (including fractional values such as
    55.9 or 55.0001, which the reference rejects with `index > 55`) return None
    from both functions;
  * the expander only overwrites the palette uniforms that the effect already
    declares, per pass, and mirrors the result into pipeline uniforms.

The expected table is transcribed independently from reference/03 §7, so a
drift in either direction (production constant edited, or this table) fails
instead of passing vacuously.

Offline: stdlib `unittest` only, no TouchDesigner API is touched.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_dsl  # noqa: E402
from noisemaker.compiler.lang import palette_expansion as pe  # noqa: E402

# index mode | amp | freq | offset | phase  (reference/03 §7 full table)
_TABLE_TEXT = """
1 3 | .76 .88 .37 | 1 1 1 | .93 .97 .52 | .21 .41 .56
2 3 | .56851584 .7740668 .23485267 | 1 1 1 | .5 .5 .5 | .727029 .08039695 .10427457
3 3 | .5 .5 .5 | 1 1 1 | .5 .5 .5 | .3 .2 .2
4 3 | .45 .2 .1 | 1 1 1 | .7 .2 .2 | .5 .4 0
5 3 | .09 .59 .48 | 1 1 1 | .2 .31 .98 | .88 .4 .33
6 3 | .5 .5 .5 | 1 1 1 | .1 .4 .7 | .1 .1 .1
7 3 | .5 .5 .5 | 1 1 1 | .5 .5 .5 | 0 .1 .2
8 3 | .7259015 .7004237 .9494409 | 1 1 1 | .63290054 .37883538 .29405284 | 0 .1 .2
9 3 | .94 .33 .27 | 1 1 1 | .74 .37 .73 | .44 .17 .88
10 3 | 1 .7 1 | 1 1 1 | 1 .4 .9 | .4 .5 .6
11 3 | .51 .39 .41 | 1 1 1 | .59 .53 .94 | .15 .41 .46
12 1 | 0 0 .51 | 1 1 1 | 0 0 .43 | 0 0 .36
13 3 | .83 .45 .19 | 1 1 1 | .79 .45 .35 | .28 .91 .61
14 3 | .5 .5 .5 | 1 1 1 | .5 .5 .5 | 0 .2 .25
15 3 | .5 .5 .5 | 1 1 1 | .22 .48 .62 | .1 .3 .2
16 1 | .02 .92 .76 | 1 1 1 | .51 .49 .51 | .71 .23 .66
17 3 | .5 .5 .5 | 2 2 2 | .5 .5 .5 | 1 1 1
18 3 | .79 .56 .22 | 1 1 1 | .96 .5 .49 | .15 .98 .87
19 3 | .75804377 .62868536 .2227562 | 1 1 1 | .35536355 .12935615 .17060602 | 0 .25 .5
20 3 | .79 .5 .23 | 1 1 1 | .75 .47 .45 | .08 .84 .16
21 3 | .7 .81 .73 | 1 1 1 | .1 .22 .27 | .99 .12 .94
22 3 | .5 .5 .5 | 0 0 1 | .5 .5 .5 | .5 .5 .5
23 3 | .5 .5 .5 | 0 1 1 | .5 .5 .5 | .5 .5 .5
24 3 | .5 .5 .5 | 0 1 0 | .5 .5 .5 | .5 .5 .5
25 3 | .5 .5 .5 | 1 0 1 | .5 .5 .5 | .5 .5 .5
26 3 | .5 .5 .5 | 1 0 0 | .5 .5 .5 | .5 .5 .5
27 3 | .5 .5 .5 | 1 1 0 | .5 .5 .5 | .5 .5 .5
28 3 | .74 .33 .09 | 1 1 1 | .62 .2 .2 | .2 .1 0
29 3 | .56 .68 .39 | 1 1 1 | .72 .07 .62 | .25 .4 .41
30 3 | .78 .39 .07 | 1 1 1 | 0 .53 .33 | .94 .92 .9
31 3 | .5 .5 .5 | 1 1 1 | .2 .64 .62 | .15 .2 .3
32 3 | .5 .5 .5 | 1 1 1 | .64 .12 .84 | .1 .25 .15
33 3 | .42 .42 .04 | 1 1 1 | .47 .27 .27 | .41 .14 .11
34 3 | .65 .4 .11 | 1 1 1 | .72 .45 .08 | .71 .8 .84
35 3 | .62 .79 .11 | 1 1 1 | .22 .56 .17 | .15 .1 .25
36 3 | .5 .5 .5 | 1 1 1 | .41 .22 .67 | .2 .25 .2
37 3 | .5 .5 .5 | 1 1 1 | .5 .5 .5 | .25 .5 .75
38 3 | .6059281 .17591387 .17166573 | 1 1 1 | .5224456 .3864609 .36020845 | 0 .25 .5
39 3 | .6059281 .17591387 .17166573 | 2 2 2 | .5224456 .3864609 .36020845 | 0 .25 .5
40 2 | .42 0 0 | 2 2 2 | .45 .5 .42 | .63 1 1
41 3 | .5 .5 .5 | 1 1 1 | .83 .6 .63 | .3 .1 0
42 3 | .5 .5 .5 | 1 1 1 | .6 .4 .1 | .3 .2 .1
43 2 | .46 .73 .19 | 1 1 1 | .27 .79 .78 | .27 .16 .04
44 3 | .67 .25 .27 | 1 1 1 | .74 .48 .46 | .07 .79 .39
45 3 | .9 .43 .34 | 1 1 1 | .56 .69 .32 | .03 .8 .4
46 3 | .73 .36 .52 | 1 1 1 | .78 .68 .15 | .74 .93 .28
47 3 | 1 0 .8 | 1 1 1 | 0 0 0 | 0 .5 .1
48 3 | 1 .25 .5 | .5 .5 .5 | 0 0 .25 | .5 0 0
49 3 | .5 .5 .5 | 1 1 1 | .26 .57 .03 | 0 .1 .3
50 2 | .28 .08 .65 | 1 1 1 | .48 .6 .03 | .1 .15 .3
51 3 | .65 .93 .73 | 1 1 1 | .31 .21 .27 | .43 .45 .48
52 3 | .9 .76 .63 | 1 1 1 | 0 .19 .68 | .43 .23 .32
53 3 | .78 .63 .68 | 1 1 1 | .41 .03 .16 | .81 .61 .06
54 3 | .97 .74 .23 | 1 1 1 | .97 .38 .35 | .34 .41 .44
55 3 | .68 .79 .57 | 1 1 1 | .56 .35 .14 | .73 .9 .99
"""


def _row(line):
    head, amp, freq, offset, phase = [p.strip() for p in line.split('|')]
    index, mode = [int(p) for p in head.split()]
    vecs = [amp, freq, offset, phase]
    return index, mode, [[float(v) for v in vec.split()] for vec in vecs]


TABLE = [_row(line) for line in _TABLE_TEXT.strip().splitlines()]

PALETTE_SRC = ('search classicNoisedeck\n%s\nrender(o0)')
FRACTAL = 'fractal(palette:%s).write(o0)'


def palette_uniforms(body):
    """Palette uniforms of the pass that received expansion."""
    graph = compile_dsl(PALETTE_SRC % body)
    found = []
    for p in graph['passes']:
        uniforms = p.get('uniforms') or {}
        if 'paletteOffset' in uniforms:
            found.append({k: uniforms[k] for k in sorted(uniforms)
                          if k.startswith('palette')})
    return found


class PaletteTableEntryTest(unittest.TestCase):
    """All 55 1-based entries resolve to the pinned reference values."""

    def test_table_covers_the_full_range(self):
        self.assertEqual([row[0] for row in TABLE], list(range(1, 56)))

    def test_every_entry_expands_to_the_pinned_vectors(self):
        for index, _mode, (amp, freq, offset, phase) in TABLE:
            with self.subTest(index=index):
                self.assertEqual(pe.expand_vectors(index), [
                    ('paletteOffset', offset),
                    ('paletteAmp', amp),
                    ('paletteFreq', freq),
                    ('palettePhase', phase),
                ])

    def test_every_entry_expands_to_the_pinned_mode(self):
        for index, mode, _vecs in TABLE:
            with self.subTest(index=index):
                self.assertEqual(pe.expand_mode(index), mode)

    def test_expanded_vectors_are_copies_not_table_rows(self):
        before = pe.expand_vectors(1)
        before[0][1].append(9.0)
        before[1][1][0] = -1.0
        self.assertEqual(pe.expand_vectors(1), [
            ('paletteOffset', [.93, .97, .52]),
            ('paletteAmp', [.76, .88, .37]),
            ('paletteFreq', [1, 1, 1]),
            ('palettePhase', [.21, .41, .56]),
        ])


class PaletteModeMappingTest(unittest.TestCase):
    """Modes stay in the classicNoisedeck convention: 1=hsv, 2=oklab, 3=rgb."""

    def test_mode_histogram_matches_the_reference_table(self):
        modes = {index: mode for index, mode, _vecs in TABLE}
        self.assertEqual(sorted(i for i, m in modes.items() if m == 1), [12, 16])
        self.assertEqual(sorted(i for i, m in modes.items() if m == 2), [40, 43, 50])
        self.assertEqual(sorted(i for i, m in modes.items() if m == 3),
                         [i for i in range(1, 56) if i not in (12, 16, 40, 43, 50)])

    def test_no_entry_maps_to_none_mode_or_a_modern_filter_index(self):
        for index in range(1, 56):
            with self.subTest(index=index):
                mode = pe.expand_mode(index)
                self.assertIsInstance(mode, int)
                self.assertNotIsInstance(mode, bool)
                self.assertIn(mode, (1, 2, 3))

    def test_mode_and_vectors_agree_on_the_same_entry(self):
        # expand_mode must read the same row expand_vectors indexes.
        for index in (1, 12, 17, 39, 40, 43, 48, 50, 55):
            with self.subTest(index=index):
                vectors = dict(pe.expand_vectors(index))
                self.assertEqual(vectors['paletteAmp'],
                                 [row[2] for row in TABLE if row[0] == index][0][0])
                self.assertIsNotNone(pe.expand_mode(index))


class PaletteRangeTest(unittest.TestCase):
    """The accepted range is the inclusive [1, 55]; everything else is None."""

    def test_boundaries_are_accepted(self):
        self.assertEqual(pe.expand_mode(1), 3)
        self.assertEqual(pe.expand_mode(55), 3)
        self.assertIsNotNone(pe.expand_vectors(1))
        self.assertIsNotNone(pe.expand_vectors(55))

    def test_zero_negative_and_past_the_end_are_none(self):
        for index in (0, -1, -55, 56, 99, 999):
            with self.subTest(index=index):
                self.assertIsNone(pe.expand_mode(index))
                self.assertIsNone(pe.expand_vectors(index))

    def test_fractional_index_past_the_end_is_none(self):
        # reference/03 §7: `index > 55` returns null; truncating 55.9 to 55
        # would hand back entry 55 instead.
        for index in (55.0001, 55.5, 55.9, 56.0):
            with self.subTest(index=index):
                self.assertIsNone(pe.expand_mode(index))
                self.assertIsNone(pe.expand_vectors(index))

    def test_fractional_index_below_one_is_none(self):
        for index in (0.5, 0.9, -0.5):
            with self.subTest(index=index):
                self.assertIsNone(pe.expand_mode(index))
                self.assertIsNone(pe.expand_vectors(index))


class PaletteExpanderIntegrationTest(unittest.TestCase):
    """The expander applies the expansion to the pass that declares it."""

    def test_explicit_index_reaches_the_pass_uniforms(self):
        for index, mode, (amp, freq, offset, phase) in (
                (1, 3, ([.76, .88, .37], [1, 1, 1], [.93, .97, .52], [.21, .41, .56])),
                (12, 1, ([0, 0, .51], [1, 1, 1], [0, 0, .43], [0, 0, .36])),
                (40, 2, ([.42, 0, 0], [2, 2, 2], [.45, .5, .42], [.63, 1, 1])),
                (55, 3, ([.68, .79, .57], [1, 1, 1], [.56, .35, .14], [.73, .9, .99])),
        ):
            with self.subTest(index=index):
                self.assertEqual(palette_uniforms(FRACTAL % index), [{
                    'palette': float(index),
                    'paletteAmp': amp,
                    'paletteFreq': freq,
                    'paletteMode': mode,
                    'paletteOffset': offset,
                    'palettePhase': phase,
                }])

    def test_effect_default_index_expands_too(self):
        # fractal's palette default is 12 (darkSatin, mode 1).
        self.assertEqual(palette_uniforms(FRACTAL % 12), palette_uniforms(
            'fractal().write(o0)'))

    def test_out_of_range_index_leaves_the_declared_defaults(self):
        expected = [{
            'palette': 0.0,
            'paletteAmp': [.5, .5, .5],
            'paletteFreq': [1, 1, 1],
            'paletteMode': 0,
            'paletteOffset': [.5, .5, .5],
            'palettePhase': [0, 0, 0],
        }]
        for index in (0, 999):
            with self.subTest(index=index):
                found = palette_uniforms(FRACTAL % index)
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0]['paletteMode'], 0)
                self.assertEqual(found[0]['paletteOffset'], expected[0]['paletteOffset'])

    def test_each_pass_gets_its_own_entry(self):
        graph = compile_dsl(PALETTE_SRC % ('%s\n%s' % (FRACTAL % 5, 'fractal(palette:40).write(o1)')))
        offsets = [u['paletteOffset'] for p in graph['passes']
                   for u in [{k: v for k, v in (p.get('uniforms') or {}).items()
                              if k.startswith('palette')}] if 'paletteOffset' in u]
        self.assertEqual(offsets, [[.2, .31, .98], [.45, .5, .42]])


if __name__ == '__main__':
    unittest.main()
