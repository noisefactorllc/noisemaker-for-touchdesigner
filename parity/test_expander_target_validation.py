"""2.x: expander/compiler surface-target validation parity.

Malformed, non-string and reserved surface target names must be rejected with a
diagnostic instead of silently binding a feedback/global surface or raising an
uncaught crash. Valid o0..o7 and named volN/geoN targets must stay intact.

`reference/03-expander.md` §5 resolves targets through
`SURFACE_REF_PATTERN = /^(?:o|vol|geo|xyz|vel|rgba)[0-7]$/` and
`resolveGlobalSurfaceRef`, which maps only those names to `global_<name>`.
A target of `feedback`, `output`, `read`, `global_feedback` or `vol8` therefore
has no legal texture and must not reach a `blit` output.

Stdlib only: no pytest, no TouchDesigner runtime.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

HEADER = 'search synth, mixer, filter, synth3d, render\n'

REGISTRY = EffectRegistry.load_from_directory()


def compile_ok(source):
    head = '' if source.lstrip().startswith('search ') else HEADER
    return compile_graph(head + source + '\nrender(o0)\n', REGISTRY)


def diag_codes(exc):
    return [d.get('code') for d in (getattr(exc, 'diagnostics', None) or [])]


def blit_outputs(graph):
    out = []
    for pas in graph.get('passes') or []:
        if pas.get('func') == 'blit':
            out.append(pas.get('outputs') or {})
    return out


class SurfaceTargetValidationTest(unittest.TestCase):
    """Invalid targets are diagnosed; valid targets keep their global binding."""

    def assert_rejected(self, source):
        """Reject means a *diagnosed* error, never a silent bind or a bare crash.

        A lexer/parser-level rejection (e.g. ``render(feedback)``) is a
        diagnostic with line/col; a validator-level rejection carries S001.
        Anything else raising -- KeyError, AttributeError, TypeError -- is an
        uncaught crash and fails the test.
        """
        try:
            graph = compile_ok(source)
        except DslSyntaxError:
            return
        except CompileError as exc:
            self.assertIn('S001', diag_codes(exc),
                          '%s: %r' % (source, diag_codes(exc)))
            return
        self.fail('invalid target accepted by %s -> blits %r'
                  % (source, blit_outputs(graph)))

    def test_2d_write_rejects_reserved_and_non_reference_targets(self):
        for target in ('feedback', 'output', 'read', 'write', 'global_o0',
                       'source', 'selfTex', 'temp0', '3', 'o8', '"o0"'):
            with self.subTest(target=target):
                self.assert_rejected('noise(seed: 2).write(%s)' % target)

    def test_2d_write_non_string_literals_are_rejected(self):
        for target in ('null', 'true', 'false'):
            with self.subTest(target=target):
                self.assert_rejected('noise(seed: 2).write(%s)' % target)

    def test_2d_write_none_binds_no_global_surface(self):
        # reference/03 §4.1: the `_write` builtin blits only when
        # `tex.name !== 'none'`, so write(none) emits no _write blit. The
        # trailing §4.11 final_blit for a chain ending in write(none) is
        # separately pinned by parity/test_named_surface_isolation.py.
        graph = compile_ok('noise(seed: 2).write(none).write(o0)')
        self.assertNotIn({'color': 'global_none'}, blit_outputs(graph))
        self.assertEqual(blit_outputs(graph), [{'color': 'global_o0'}])

    def test_2d_read_rejects_reserved_and_non_reference_surfaces(self):
        for source in ('read(feedback)', 'read(output)', 'read(read)',
                       'read(global_feedback)', 'read(source)', 'read(3)',
                       'read(o8)', 'read(selfTex)', 'read(null)', 'read(true)'):
            with self.subTest(source=source):
                self.assert_rejected(source + '.write(o0)')

    def test_read3d_single_arg_in_chain_position_is_diagnosed(self):
        for arg in ('vol0', 'vol7', 'feedback', 'output', 'o0', 'vol8',
                    'global_vol0', 'none', 'source'):
            with self.subTest(arg=arg):
                self.assert_rejected('read3d(%s).write(o0)' % arg)

    def test_write3d_rejects_reserved_and_out_of_range_targets(self):
        for tex, geo in (('feedback', 'geo0'), ('output', 'geo0'),
                         ('read', 'geo0'), ('global_vol0', 'geo0'),
                         ('vol8', 'geo0'), ('source', 'geo0'),
                         ('vol0', 'feedback'), ('vol0', 'output'),
                         ('vol0', 'global_geo0'), ('vol0', 'geo8'),
                         ('3', 'geo0'), ('"vol0"', 'geo0'),
                         ('null', 'geo0'), ('vol0', 'null')):
            with self.subTest(tex=tex, geo=geo):
                self.assert_rejected(
                    'read3d(vol0, geo0).write3d(%s, %s)' % (tex, geo))

    def test_valid_output_targets_stay_bound(self):
        for i in range(8):
            with self.subTest(target='o%d' % i):
                graph = compile_ok('noise(seed: 2).write(o%d)' % i)
                self.assertIn({'color': 'global_o%d' % i}, blit_outputs(graph))

    def test_valid_named_2d_surfaces_stay_bound(self):
        for name in ('o0', 'xyz3', 'vel5', 'rgba7'):
            with self.subTest(name=name):
                graph = compile_ok(
                    'noise(seed: 2).blendMode(blendTex: read(%s)).write(o0)' % name)
                step = [p for p in graph['passes']
                        if p.get('func') == 'blendMode'][0]
                self.assertEqual(step['inputs']['tex'], 'global_' + name)

    def test_valid_named_volume_and_geometry_targets_stay_bound(self):
        for i in range(8):
            with self.subTest(volume='vol%d' % i):
                graph = compile_ok('noise3d(seed: 1).write3d(vol%d, geo%d)' % (i, i))
                outs = blit_outputs(graph)
                self.assertIn({'color': 'global_vol%d' % i}, outs)
                self.assertIn({'color': 'global_geo%d' % i}, outs)

    def test_valid_write3d_none_binds_no_surface(self):
        # write3d(none, geo0) is the legal "write nowhere" volume target.
        graph = compile_ok('noise3d(seed: 1).write3d(none, geo0)')
        self.assertNotIn({'color': 'global_none'}, blit_outputs(graph))

    def test_identifier_bound_read3d_write3d_targets_still_bind(self):
        # reference/02 §5.1 + reference/03 §5 (`kind:'tex3d'`): a tex3d that is
        # not a VolRef is carried by name, not rejected.
        graph = compile_ok('search synth, mixer, filter, synth3d, filter3d, render\n'
                           'read3d(myVol, geo0).palette3d().write3d(myVol, myGeo)')
        blits = blit_outputs(graph)
        self.assertIn({'color': 'global_myVol'}, blits)
        self.assertIn({'color': 'global_myGeo'}, blits)
        self.assertNotIn({'color': 'global_null'}, blits)

    def test_identifier_bound_write3d_without_read3d_starter_still_binds(self):
        graph = compile_ok('noise3d(seed: 1).write3d(myVol, myGeo)')
        blits = blit_outputs(graph)
        self.assertIn({'color': 'global_myVol'}, blits)
        self.assertIn({'color': 'global_myGeo'}, blits)

    def test_valid_read3d_starter_still_binds_its_surfaces(self):
        graph = compile_ok('search synth, mixer, filter, synth3d, filter3d, render\n'
                           'read3d(vol3, geo3).palette3d().write3d(vol4, geo5)')
        blits = blit_outputs(graph)
        self.assertIn({'color': 'global_vol4'}, blits)
        self.assertIn({'color': 'global_geo5'}, blits)
        # The starter's own surfaces must still resolve to their globals
        # (they may be folded into the first pass rather than a _read3d step).
        reads = [p for p in graph['passes'] if p.get('func') == '_read3d']
        bound = [r['args'] for r in reads] + [p.get('inputs') for p in graph['passes']]
        flat = repr(bound)
        self.assertIn('global_vol3', flat)
        self.assertIn('global_geo3', flat)


if __name__ == '__main__':
    unittest.main()
