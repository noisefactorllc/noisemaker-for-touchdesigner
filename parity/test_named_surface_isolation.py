#!/usr/bin/env python3
"""2.x named-surface isolation and write()-target contracts.

Pinned against the shipped compiler (reference/09 §1.2, reference/02 §"writeSurf",
reference/03 §4.11):

1. `o0`..`o7` are disjoint output surfaces. Each chain's write lands on its own
   `global_oN` exactly once, a cross-chain `read(oN)` -> `write(oM)` copies the
   reader's own sampled surface, and a written-but-unused surface leaves active
   output passes untouched.
2. `write()` accepts only explicit surface references (`oN`, `xyzN`, `velN`,
   `rgbaN`, `meshN`, `none`) — canonical `parseWriteCall`. Source refs (`sN`),
   texture names (`texN`) and free identifiers (`myBuf`) are rejected with
   P005 "write() requires an explicit surface reference".

Python standard library only: no pytest, no TouchDesigner, no node.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

EIGHT_OUTPUTS = 'search synth\n' + ''.join(
    'noise(seed: %d).write(o%d)\n' % (i, i) for i in range(8)
)

# o0 is filled by the first chain; the second chain must bind that global_o0
# surface rather than its own pending o1 output.
CROSS_CHAIN = (
    'search synth, mixer\n'
    'noise(seed: 1).write(o0)\n'
    'noise(seed: 2).blendMode(blendTex: read(o0)).write(o1)\n'
)

# Two-hop hand-off: each link reads the surface its predecessor wrote.
CHAIN_HANDOFF = (
    'search synth, mixer\n'
    'noise(seed: 1).write(o0)\n'
    'read(o0).write(o1)\n'
    'read(o1).write(o2)\n'
)

# o6 is written but never rendered or read; o0 is the active output pass.
UNUSED_SURFACE = (
    'search synth\n'
    'noise(seed: 5).write(o6)\n'
    'noise(seed: 9).write(o0)\n'
    'render(o0)\n'
)


def blits(graph):
    return [p for p in graph['passes'] if p.get('func') == 'blit']


def written(graph):
    return [p['outputs'].get('color') for p in blits(graph)]


def sources(graph):
    return [p['inputs'].get('src') for p in blits(graph)]


class NamedSurfaceIsolationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def compile(self, src):
        return compile_graph(src, self.registry)

    def assert_rejected(self, target):
        with self.assertRaises(DslSyntaxError) as ctx:
            self.compile('search synth\nnoise(seed: 1).write(%s)\n' % target)
        err = ctx.exception
        self.assertEqual((err.diagnostic or {}).get('code'), 'P005')
        self.assertIn('explicit surface reference', err.message)

    # --- 1. output surface isolation ------------------------------------

    def test_each_output_surface_is_written_exactly_once(self):
        g = self.compile(EIGHT_OUTPUTS)
        targets = written(g)
        self.assertEqual(sorted(targets), ['global_o%d' % i for i in range(8)])
        self.assertEqual(len(targets), 8)
        self.assertEqual(len(set(targets)), 8)
        # every blit samples that chain's own result, not a sibling surface
        self.assertEqual(len(set(sources(g))), 8)
        for src in sources(g):
            self.assertFalse(src.startswith('global_o'))
        self.assertEqual(g['renderSurface'], 'o7')

    def test_cross_chain_read_write_does_not_collide(self):
        g = self.compile(CROSS_CHAIN)
        by_target = {p['outputs']['color']: p for p in blits(g)}
        self.assertEqual(len(blits(g)), 2)
        self.assertEqual(by_target['global_o0']['inputs']['src'], 'node_0_out')
        # one blit onto o1: the sampled o0 pass, not a self- or duplicate write
        self.assertEqual(by_target['global_o1']['inputs']['src'], 'node_3_out')
        self.assertNotEqual(by_target['global_o1']['inputs']['src'], 'global_o1')
        readers = [p for p in g['passes'] if p.get('func') == 'blendMode']
        self.assertEqual(len(readers), 1)
        self.assertEqual(readers[0]['inputs']['tex'], 'global_o0')
        self.assertEqual(g['renderSurface'], 'o1')

    def test_chain_handoff_binds_each_predecessor_surface(self):
        g = self.compile(CHAIN_HANDOFF)
        by_target = {p['outputs']['color']: p for p in blits(g)}
        self.assertEqual(len(blits(g)), 3)
        self.assertEqual(sorted(by_target), ['global_o0', 'global_o1', 'global_o2'])
        self.assertEqual(by_target['global_o1']['inputs']['src'], 'global_o0')
        self.assertEqual(by_target['global_o2']['inputs']['src'], 'global_o1')

    def test_unused_written_surface_does_not_disturb_active_pass(self):
        g = self.compile(UNUSED_SURFACE)
        self.assertEqual(g['renderSurface'], 'o0')
        self.assertEqual(sorted(written(g)), ['global_o0', 'global_o6'])
        # nothing consumes the unused o6 surface
        self.assertNotIn('global_o6', sources(g))
        o0 = [p for p in blits(g) if p['outputs'].get('color') == 'global_o0']
        self.assertEqual(len(o0), 1)
        self.assertEqual(o0[0]['inputs']['src'], 'node_2_out')

    def test_auxiliary_and_none_targets_do_not_touch_output_surfaces(self):
        g = self.compile('search synth\n'
                         'noise(seed: 2).write(xyz0)\n'
                         'noise(seed: 1).write(o0)\n'
                         'render(o0)\n')
        self.assertEqual(g['renderSurface'], 'o0')
        # the aux target is written, yet no o-surface pass samples it
        self.assertIn('global_xyz0', written(g))
        self.assertNotIn('global_xyz0', sources(g))
        o0 = [p for p in blits(g) if p['outputs'].get('color') == 'global_o0']
        self.assertEqual(len(o0), 1)
        self.assertEqual(o0[0]['inputs']['src'], 'node_2_out')

        # 'none' discards; a later o-write is unaffected
        n = self.compile('search synth\n'
                         'noise(seed: 3).write(none)\n'
                         'noise(seed: 9).write(o0)\n'
                         'render(o0)\n')
        self.assertEqual(n['renderSurface'], 'o0')
        o0 = [p for p in blits(n) if p['outputs'].get('color') == 'global_o0']
        self.assertEqual(len(o0), 1)
        self.assertEqual(o0[0]['inputs']['src'], 'node_2_out')

    # --- 2. non-explicit write targets ----------------------------------

    def test_tex_name_is_not_a_write_target(self):
        self.assert_rejected('tex0')

    def test_source_ref_is_not_a_write_target(self):
        self.assert_rejected('s0')

    def test_all_source_refs_rejected(self):
        for i in range(8):
            self.assert_rejected('s%d' % i)

    def test_unknown_identifier_is_not_a_write_target(self):
        self.assert_rejected('myBuf')

    def test_control_name_rejected_too(self):
        self.assert_rejected('vol0')

    def test_explicit_references_still_accepted(self):
        for name in ('o0', 'o7', 'xyz0', 'vel0', 'rgba0', 'mesh0', 'none'):
            g = self.compile('search synth\nnoise(seed: 1).write(%s)\n' % name)
            self.assertIn('global_%s' % name, written(g))


if __name__ == '__main__':
    unittest.main()
