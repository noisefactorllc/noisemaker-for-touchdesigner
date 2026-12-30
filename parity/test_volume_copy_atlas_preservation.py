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

# vol1 is copied twice: first from vol0 (x16), then from vol2, which is only
# produced afterwards at x32. The later copy owns the atlas, so vol1 follows x32.
RECOPY_THEN_OVERWRITE = (
    HEADER
    + 'heightmap3d(volumeSize: x16).write3d(vol0, geo0)\n'
    + 'read3d(vol0, geo0).write3d(vol1, geo1)\n'
    + 'read3d(vol2, geo2).write3d(vol1, geo1)\n'
    + 'heightmap3d(volumeSize: x32).write3d(vol2, geo2)\n'
    + 'read3d(vol1, geo1).renderLandscape3d().write(o0)\n'
    + 'render(o0)\n'
)

# The same copy issued twice from the same source: still one frozen capture.
RECOPY_SAME_SOURCE = (
    HEADER
    + 'heightmap3d(volumeSize: x16).write3d(vol0, geo0)\n'
    + 'read3d(vol0, geo0).write3d(vol1, geo1)\n'
    + 'read3d(vol0, geo0).write3d(vol1, geo1)\n'
    + 'heightmap3d(volumeSize: x32).write3d(vol0, geo0)\n'
    + 'read3d(vol1, geo1).renderLandscape3d().write(o0)\n'
    + 'render(o0)\n'
)

# A copy of a copy: the second capture inherits the first copy's frozen size.
COPY_OF_COPY = (
    HEADER
    + 'heightmap3d(volumeSize: x16).write3d(vol0, geo0)\n'
    + 'read3d(vol0, geo0).write3d(vol1, geo1)\n'
    + 'read3d(vol1, geo1).write3d(vol2, geo2)\n'
    + 'heightmap3d(volumeSize: x32).write3d(vol0, geo0)\n'
    + 'read3d(vol2, geo2).renderLandscape3d().write(o0)\n'
    + 'render(o0)\n'
)

# A producer overwrites the copy itself: that write owns the copy's atlas size.
PRODUCER_OVERWRITES_COPY = (
    HEADER
    + 'heightmap3d(volumeSize: x16).write3d(vol0, geo0)\n'
    + 'read3d(vol0, geo0).write3d(vol1, geo1)\n'
    + 'heightmap3d(volumeSize: x32).write3d(vol1, geo1)\n'
    + 'read3d(vol1, geo1).renderLandscape3d().write(o0)\n'
    + 'render(o0)\n'
)

# A copy made before any producer exists: nothing captured, nothing frozen.
COPY_WITHOUT_PRODUCER = (
    HEADER
    + 'read3d(vol0, geo0).write3d(vol1, geo1)\n'
    + 'read3d(vol1, geo1).renderLandscape3d().write(o0)\n'
    + 'render(o0)\n'
)

# Eight copies in one chain: the vol0..vol7 / geo0..geo7 lane boundary.
COPY_LANE_LIMIT = (
    HEADER
    + 'heightmap3d(volumeSize: x16).write3d(vol0, geo0)\n'
    + ''.join('read3d(vol0, geo0).write3d(vol{0}, geo{0})\n'.format(i) for i in range(1, 8))
    + 'heightmap3d(volumeSize: x32).write3d(vol0, geo0)\n'
    + 'read3d(vol7, geo7).renderLandscape3d().write(o0)\n'
    + 'render(o0)\n'
)

# Copying through a name that collides with a JS Object prototype member.
COPY_PROTOTYPE_NAME = (
    HEADER
    + 'heightmap3d(volumeSize: x16).write3d(vol0, geo0)\n'
    + 'read3d(vol0, geo0).write3d(__proto__, geo1)\n'
    + 'read3d(__proto__, geo1).renderLandscape3d().write(o0)\n'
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
        cls.registry = registry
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

    def test_a_recopy_supersedes_the_earlier_capture(self):
        graph = compile_graph(RECOPY_THEN_OVERWRITE, self.registry)
        textures = graph['textures']
        # The last copy owns the atlas, so it follows its own source's size
        # (vol2 at x32) instead of the first copy's x16 capture of vol0.
        for name in COPY:
            self.assertEqual(textures[name]['width'], graph['textures']['global_vol1']['width'], name)
        self.assertEqual(_sizes(graph), [('global_vol1', 32, 'volumeSize_chain_3', 32)])

    def test_recopying_the_same_source_keeps_one_frozen_capture(self):
        graph = compile_graph(RECOPY_SAME_SOURCE, self.registry)
        # Both copies are the same capture of vol0 at x16; the later x32
        # rewrite of vol0 must not resize or re-source the copy.
        self.assertEqual(_sizes(graph), [('global_vol1', 16, 'volumeSize_chain_0', 16)])
        blits = _blits(graph)
        self.assertEqual([src for src, dst in blits if dst == 'global_vol1'],
                         ['global_vol0', 'global_vol0'])

    def test_a_copy_of_a_copy_inherits_the_frozen_size(self):
        graph = compile_graph(COPY_OF_COPY, self.registry)
        textures = graph['textures']
        for name in ('global_vol1', 'global_geo1', 'global_vol2', 'global_geo2'):
            self.assertEqual(textures[name]['width']['param'], 'volumeSize_chain_0', name)
        self.assertEqual(_sizes(graph), [('global_vol2', 16, 'volumeSize_chain_0', 16)])

    def test_a_producer_overwriting_a_copy_still_wins(self):
        graph = compile_graph(PRODUCER_OVERWRITES_COPY, self.registry)
        # The copy lands first, then the x32 producer rewrites the copy itself:
        # the producer's write owns the atlas, so the frozen capture is dropped.
        self.assertEqual(_sizes(graph), [('global_vol1', 32, 'volumeSize_chain_2', 32)])
        self.assertEqual([src for src, dst in _blits(graph) if dst == 'global_vol1'],
                         ['global_vol0', 'node_4_volumeCache'])
        self.assertEqual(graph['textures']['global_vol1']['width']['param'],
                         graph['textures']['node_4_volumeCache']['width']['param'])

    def test_a_copy_without_a_producer_freezes_nothing(self):
        registry = self.registry
        graph = compile_graph(COPY_WITHOUT_PRODUCER, registry)
        # No captured spec, so the copy is not exported at all: the renderer
        # reads the name at the volumeSize default, with no size uniform.
        renders = [(r['inputs']['volumeCache'], r['uniforms']['volumeSize'])
                   for r in _renderers(graph)]
        self.assertEqual(renders, [('global_vol1', 64)])
        self.assertNotIn('global_vol1', graph['textures'])
        self.assertIn(('global_vol0', 'global_vol1'), _blits(graph))
        # Compiling it again gives the identical graph: no state leaks across runs.
        self.assertEqual(compile_graph(COPY_WITHOUT_PRODUCER, registry), graph)

    def test_copy_lane_boundary_vol7_keeps_one_capture(self):
        graph = compile_graph(COPY_LANE_LIMIT, self.registry)
        textures = graph['textures']
        for i in range(1, 8):
            self.assertEqual(textures['global_vol%d' % i]['width']['param'],
                             'volumeSize_chain_0', i)
            self.assertEqual(textures['global_geo%d' % i]['width']['param'],
                             'volumeSize_chain_0', i)
        self.assertEqual(_sizes(graph), [('global_vol7', 16, 'volumeSize_chain_0', 16)])
        # The overwritten source moves on alone; every copy keeps its own blit.
        self.assertEqual(textures['global_vol0']['width']['param'], 'volumeSize_chain_8')
        blits = _blits(graph)
        for i in range(1, 8):
            self.assertEqual([src for src, dst in blits if dst == 'global_vol%d' % i],
                             ['global_vol0'], i)

    def test_prototype_member_names_are_plain_surfaces(self):
        graph = compile_graph(COPY_PROTOTYPE_NAME, self.registry)
        names = [k for k in graph['textures'] if 'proto' in k]
        self.assertEqual(names, ['global___proto__'])
        # A non-VolRef name is carried literally (no global_ prefix) and keeps
        # the shared volumeSize default; it never resolves to an Object member.
        renders = [(r['inputs']['volumeCache'], r['uniforms']['volumeSize'])
                   for r in _renderers(graph)]
        self.assertEqual(renders, [('__proto__', 64)])
        # An ordinary compile is unaffected by the prototype-named surface.
        self.assertEqual(compile_graph(COPY_ONLY, self.registry)['textures']['global_vol1'],
                         self.copy_only['textures']['global_vol1'])


if __name__ == '__main__':
    unittest.main()
