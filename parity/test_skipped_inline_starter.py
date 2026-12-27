"""2.x: a skipped inline starter chain matches the omitted-starter control.

`noise().noise3d(volumeSize: x16, _skip: true).write(o0)` must compile to the same
pass shape as `noise().write(o0)`, and
`noise3d(volumeSize: x16).solid(_skip: true).render3d().write(o0)` to the same shape
as `noise3d(volumeSize: x16).render3d().write(o0)`. The same starters written with
`_skip: false` must not be transparent: they leave their own producer in the graph.
"""

import re
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

SEARCH = 'search synth, synth3d, mixer, render\n'
BODY = '.write(o0)\nrender(o0)\n'

IMAGE_SKIP = SEARCH + 'noise().noise3d(volumeSize: x16, _skip: true)' + BODY
IMAGE_OMIT = SEARCH + 'noise()' + BODY
IMAGE_KEEP = SEARCH + 'noise().noise3d(volumeSize: x16, _skip: false)' + BODY

VOLUME_SKIP = SEARCH + 'noise3d(volumeSize: x16).solid(_skip: true).render3d()' + BODY
VOLUME_OMIT = SEARCH + 'noise3d(volumeSize: x16).render3d()' + BODY
VOLUME_KEEP = SEARCH + 'noise3d(volumeSize: x16).solid(_skip: false).render3d()' + BODY

_DIGITS = re.compile(r'node_\d+')


def _shape(graph):
    """Pass shapes with node indices erased, so a skipped starter compares to no starter."""
    out = []
    for p in graph['passes']:
        out.append((
            p['passType'],
            _DIGITS.sub('node_N', p['id']),
            p.get('progName'),
            sorted((k, _DIGITS.sub('node_N', v)) for k, v in (p.get('inputs') or {}).items()),
            sorted((_DIGITS.sub('node_N', k), _DIGITS.sub('node_N', v))
                   for k, v in (p.get('outputs') or {}).items()),
        ))
    return out


def _programs(graph):
    """Program names with the leading node index erased: a skipped starter still
    consumes a node id, which must not count as a graph difference."""
    return [_DIGITS.sub('node_N', p['program']) for p in graph['passes']]


def _only(graph, prog):
    found = [p for p in graph['passes'] if p.get('progName') == prog]
    if len(found) != 1:
        raise AssertionError('expected one %r pass, got %d' % (prog, len(found)))
    return found[0]


def _writers(graph):
    return [p for p in graph['passes'] if p.get('passType') == 'blit']


class SkippedInlineStarterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reg = EffectRegistry.load_from_directory()

    def compile(self, src):
        return compile_graph(src, self.reg)

    def test_skipped_image_starter_matches_omitted_control(self):
        skip = self.compile(IMAGE_SKIP)
        omit = self.compile(IMAGE_OMIT)
        self.assertEqual(_shape(skip), _shape(omit))
        self.assertEqual(_programs(skip), _programs(omit))
        self.assertEqual(skip['renderSurface'], 'o0')

    def test_skipped_image_starter_leaves_upstream_cursor(self):
        skip = self.compile(IMAGE_SKIP)
        writer = _only(skip, 'blit')
        self.assertEqual(writer['inputs'], {'src': 'node_0_out'})
        self.assertEqual(writer['outputs'], {'color': 'global_o0'})
        self.assertEqual(_only(skip, 'noise')['outputs']['fragColor'], 'node_0_out')

    def test_skipped_image_starter_emits_no_volume_precompute(self):
        skip = self.compile(IMAGE_SKIP)
        self.assertEqual([p for p in skip['passes'] if p.get('progName') == 'precompute'], [])
        self.assertNotIn('noise3d', [p.get('func') for p in skip['passes']])
        referenced = [v for p in skip['passes'] for v in (p.get('inputs') or {}).values()]
        self.assertEqual([v for v in referenced if v.startswith('node_1')], [])

    def test_unskipped_image_starter_is_not_transparent(self):
        keep = self.compile(IMAGE_KEEP)
        omit = self.compile(IMAGE_OMIT)
        self.assertNotEqual(_shape(keep), _shape(omit))
        self.assertNotEqual(_programs(keep), _programs(omit))
        precompute = _only(keep, 'precompute')
        self.assertEqual(precompute['func'], 'noise3d')
        self.assertEqual(precompute['inputs'], {})
        self.assertEqual(precompute['outputs']['color'], 'node_1_volumeCache')
        self.assertEqual(_only(keep, 'noise')['outputs']['fragColor'], 'node_0_out')

    def test_skipped_volume_starter_matches_omitted_control(self):
        skip = self.compile(VOLUME_SKIP)
        omit = self.compile(VOLUME_OMIT)
        self.assertEqual(_shape(skip), _shape(omit))
        self.assertEqual(_programs(skip), _programs(omit))
        self.assertEqual(skip['renderSurface'], 'o0')

    def test_skipped_volume_starter_keeps_volume_producer(self):
        skip = self.compile(VOLUME_SKIP)
        self.assertEqual([p for p in skip['passes'] if p.get('func') == 'solid'], [])
        precompute = _only(skip, 'precompute')
        self.assertEqual(precompute['outputs'],
                         {'color': 'node_0_volumeCache', 'geoOut': 'node_0_geoBuffer'})
        render3d = _only(skip, 'render3d')
        self.assertEqual(render3d['inputs'], {'volumeCache': 'node_0_volumeCache'})
        self.assertEqual(_only(skip, 'blit')['inputs'], {'src': render3d['outputs']['color']})

    def test_unskipped_volume_starter_clears_incoming_volume(self):
        keep = self.compile(VOLUME_KEEP)
        solid = _only(keep, 'solid')
        self.assertEqual(solid['inputs'], {})
        self.assertEqual(solid['outputs'], {'color': 'node_1_out'})
        self.assertEqual(_only(keep, 'render3d')['inputs'], {'volumeCache': 'inputTex3d'})
        self.assertEqual(_only(keep, 'blit')['inputs'], {'src': _only(keep, 'render3d')['outputs']['color']})
        self.assertEqual(_only(keep, 'precompute')['outputs']['color'], 'node_0_volumeCache')

    def test_unskipped_volume_starter_differs_from_omitted_control(self):
        keep = self.compile(VOLUME_KEEP)
        omit = self.compile(VOLUME_OMIT)
        self.assertNotEqual(_shape(keep), _shape(omit))
        self.assertNotEqual(_programs(keep), _programs(omit))
        self.assertEqual(_only(keep, 'precompute'), _only(omit, 'precompute'))


if __name__ == '__main__':
    unittest.main()
