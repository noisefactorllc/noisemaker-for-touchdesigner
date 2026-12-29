"""2.x: `write3d` copies keep the atlas size they were copied at.

`write3d(vol1, geo1)` after a `read3d(vol0, geo0)` exports an alias of the read
surface, so the export's `textureSpecs` entry is captured from the source at
copy time. When the original source volume is later overwritten by a producer
with a different `volumeSize`, the copy must keep its own dimensions: the
overwrite owns `global_vol0` only, never the copied `global_vol1`.

Expectations are the compiler's actual output; the copied-atlas cases are the
regression guard for the frozen copy spec.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

HEADER = 'search synth3d, filter3d, render\n'

# vol0 copy -> vol1 at x16, then vol0 is rewritten by an x32 producer.
COPY_THEN_OVERWRITE = (
    HEADER
    + 'heightmap3d(volumeSize: x16).write3d(vol0, geo0)\n'
    + 'read3d(vol0, geo0).write3d(vol1, geo1)\n'
    + 'heightmap3d(volumeSize: x32).write3d(vol0, geo0)\n'
    + 'read3d(vol1, geo1).renderLandscape3d().write(o0)\n'
    + 'read3d(vol0, geo0).renderLandscape3d().write(o1)\n'
    + 'render(o0)\n'
)

# The same shape without the overwrite: the control for the copied atlas.
COPY_ONLY = (
    HEADER
    + 'heightmap3d(volumeSize: x16).write3d(vol0, geo0)\n'
    + 'read3d(vol0, geo0).write3d(vol1, geo1)\n'
    + 'read3d(vol1, geo1).renderLandscape3d().write(o0)\n'
    + 'read3d(vol0, geo0).renderLandscape3d().write(o1)\n'
    + 'render(o0)\n'
)

# Two independent named copies, then both sources are overwritten (x128/x64).
TWO_COPIES_OVERWRITTEN = (
    HEADER
    + 'heightmap3d(volumeSize: x16).write3d(vol0, geo0)\n'
    + 'heightmap3d(volumeSize: x32).write3d(vol1, geo1)\n'
    + 'read3d(vol0, geo0).write3d(vol2, geo2)\n'
    + 'read3d(vol1, geo1).write3d(vol3, geo3)\n'
    + 'heightmap3d(volumeSize: x128).write3d(vol0, geo0)\n'
    + 'heightmap3d(volumeSize: x64).write3d(vol1, geo1)\n'
    + 'read3d(vol2, geo2).renderLandscape3d().write(o0)\n'
    + 'read3d(vol3, geo3).renderLandscape3d().write(o1)\n'
    + 'render(o0)\n'
)

COPY = ('global_vol1', 'global_geo1')
SOURCE = ('global_vol0', 'global_geo0')


def _blits(graph):
    return [(p['inputs'].get('src'), p['outputs'].get('color'))
            for p in graph['passes'] if p.get('func') == 'blit']


def _renderers(graph):
    return [p for p in graph['passes'] if p.get('func') == 'renderLandscape3d']


def _sizes(graph):
    """renderer -> (volume cache, volumeSize, the size param its atlas resolves through)"""
    textures = graph['textures']
    out = []
    for r in _renderers(graph):
        cache = r['inputs']['volumeCache']
        param = textures[cache]['width']['param']
        out.append((cache, r['uniforms']['volumeSize'], param,
                    r['uniforms'].get(param)))
    return out


class VolumeCopyAtlasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        registry = EffectRegistry.load_from_directory()
        cls.overwrite = compile_graph(COPY_THEN_OVERWRITE, registry)
        cls.copy_only = compile_graph(COPY_ONLY, registry)
        cls.isolated = compile_graph(TWO_COPIES_OVERWRITTEN, registry)

    def test_copy_exports_the_read_surface(self):
        for graph in (self.overwrite, self.copy_only):
            blits = _blits(graph)
            # The vol1/geo1 exports are copies of what read3d(vol0, geo0) handed on.
            self.assertIn(('global_vol0', 'global_vol1'), blits)
            self.assertIn(('global_geo0', 'global_geo1'), blits)

    def test_overwrite_of_the_source_keeps_the_copied_atlas_size(self):
        copied = self.overwrite['textures']
        control = self.copy_only['textures']
        for name in COPY:
            self.assertEqual(copied[name]['width'], control[name]['width'], name)
            self.assertEqual(copied[name]['height'], control[name]['height'], name)
            self.assertEqual(copied[name]['width']['param'], 'volumeSize_chain_0', name)
        # The overwritten source does move to its new producer's size.
        for name in SOURCE:
            self.assertEqual(copied[name]['width']['param'], 'volumeSize_chain_2', name)

    def test_reader_of_the_copy_still_sees_the_copied_size(self):
        # The copy branch reads global_vol1 at the size it was copied at (x16);
        # the branch reading the rewritten source sees the overwrite (x32).
        self.assertEqual(_sizes(self.overwrite),
                         [('global_vol1', 16, 'volumeSize_chain_0', 16),
                          ('global_vol0', 32, 'volumeSize_chain_2', 32)])

    def test_copied_atlas_is_not_clobbered_by_its_source_size(self):
        textures = self.overwrite['textures']
        self.assertNotEqual(textures[COPY[0]]['width']['param'],
                            textures[SOURCE[0]]['width']['param'])
        self.assertNotEqual(textures[COPY[1]]['width']['param'],
                            textures[SOURCE[1]]['width']['param'])

    def test_distinct_copies_stay_isolated_from_each_other(self):
        textures = self.isolated['textures']
        self.assertEqual(textures['global_vol2']['width']['param'], 'volumeSize_chain_0')
        self.assertEqual(textures['global_geo2']['width']['param'], 'volumeSize_chain_0')
        self.assertEqual(textures['global_vol3']['width']['param'], 'volumeSize_chain_1')
        self.assertEqual(textures['global_geo3']['width']['param'], 'volumeSize_chain_1')
        # Both sources were overwritten at new sizes, neither copy follows them.
        self.assertEqual(textures['global_vol0']['width']['param'], 'volumeSize_chain_4')
        self.assertEqual(textures['global_vol1']['width']['param'], 'volumeSize_chain_5')
        self.assertEqual([(s[0], s[1], s[2]) for s in _sizes(self.isolated)],
                         [('global_vol2', 16, 'volumeSize_chain_0'),
                          ('global_vol3', 32, 'volumeSize_chain_1')])
        blits = _blits(self.isolated)
        # Each copied volume is written by exactly one blit: its own copy blit.
        # The later producers write their own sources and never reach the copies.
        for copy, source in (('global_vol2', 'global_vol0'), ('global_geo2', 'global_geo0'),
                             ('global_vol3', 'global_vol1'), ('global_geo3', 'global_geo1')):
            self.assertEqual([src for src, dst in blits if dst == copy], [source], copy)


if __name__ == '__main__':
    unittest.main()
