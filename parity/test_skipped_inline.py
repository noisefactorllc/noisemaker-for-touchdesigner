"""2.x: a skipped inline starter stays transparent to image and volume consumers.

`noise().noise3d(volumeSize: x16, _skip: true)` must leave the upstream image cursor
intact, and `noise3d(volumeSize: x16).solid(_skip: true)` must leave the upstream
volume/geo cursors intact, so following `write(o0)` / `render3d()` consumers bind the
same producer the no-step control binds. A non-skipped replacement still clears the
previous, incompatible input.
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
IMAGE_NOSTEP = SEARCH + 'noise()' + BODY
IMAGE_REPLACE = SEARCH + 'noise().noise3d(volumeSize: x16)' + BODY

BLEND_SKIP = SEARCH + 'noise().noise3d(volumeSize: x16, _skip: true).blendMode(blendTex: noise())' + BODY
BLEND_NOSTEP = SEARCH + 'noise().blendMode(blendTex: noise())' + BODY

VOLUME_SKIP = SEARCH + 'noise3d(volumeSize: x16).solid(_skip: true).render3d()' + BODY
VOLUME_NOSTEP = SEARCH + 'noise3d(volumeSize: x16).render3d()' + BODY
VOLUME_REPLACE = SEARCH + 'noise3d(volumeSize: x16).solid().render3d()' + BODY

_DIGITS = re.compile(r'node_\d+')


def _shape(graph):
    """Pass shapes with node indices erased, so a skipped step is comparable to no step."""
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


def _only(graph, prog):
    found = [p for p in graph['passes'] if p.get('progName') == prog]
    if len(found) != 1:
        raise AssertionError('expected one %r pass, got %d' % (prog, len(found)))
    return found[0]


class SkippedInlineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reg = EffectRegistry.load_from_directory()

    def compile(self, src):
        return compile_graph(src, self.reg)

    def test_skipped_step_is_transparent_to_image_consumer(self):
        skip = self.compile(IMAGE_SKIP)
        control = self.compile(IMAGE_NOSTEP)
        self.assertEqual(_shape(skip), _shape(control))
        self.assertEqual(skip['renderSurface'], 'o0')
        blit = skip['passes'][-1]
        self.assertEqual(blit['passType'], 'blit')
        self.assertEqual(blit['inputs'], {'src': 'node_0_out'})

    def test_skipped_step_emits_no_program(self):
        skip = self.compile(IMAGE_SKIP)
        self.assertEqual(sorted(p['program'] for p in skip['passes']),
                         sorted(p['program'] for p in self.compile(IMAGE_NOSTEP)['passes']))

    def test_skipped_blend_reads_upstream_image(self):
        skip = self.compile(BLEND_SKIP)
        control = self.compile(BLEND_NOSTEP)
        self.assertEqual(_shape(skip), _shape(control))
        blend = _only(skip, 'blendMode')
        self.assertEqual(blend['inputs']['inputTex'], 'node_0_out')

    def test_skipped_solid_is_transparent_to_volume_consumer(self):
        skip = self.compile(VOLUME_SKIP)
        control = self.compile(VOLUME_NOSTEP)
        self.assertEqual(_shape(skip), _shape(control))
        self.assertEqual(skip['passes'][-1]['inputs'], {'src': _only(skip, 'render3d')['outputs']['color']})

    def test_skipped_solid_keeps_volume_producer(self):
        skip = self.compile(VOLUME_SKIP)
        self.assertEqual([p for p in skip['passes'] if p.get('func') == 'solid'], [])
        self.assertEqual(_only(skip, 'precompute')['outputs'],
                         {'color': 'node_0_volumeCache', 'geoOut': 'node_0_geoBuffer'})
        self.assertEqual(_only(skip, 'render3d')['inputs'], {'volumeCache': 'node_0_volumeCache'})

    def test_non_skipped_solid_clears_incoming_volume(self):
        graph = self.compile(VOLUME_REPLACE)
        self.assertEqual(_only(graph, 'solid')['inputs'], {})
        self.assertEqual(_only(graph, 'render3d')['inputs'], {'volumeCache': 'inputTex3d'})

    def test_non_skipped_generator_replaces_image(self):
        graph = self.compile(IMAGE_REPLACE)
        self.assertEqual(_only(graph, 'precompute')['outputs']['color'], 'node_1_volumeCache')
        self.assertNotIn('node_0_out', [i for p in graph['passes'] for i in (p.get('inputs') or {}).values()])

    def test_skipped_step_with_inline_surface_arg_emits_no_program(self):
        """A skip is a skip: the skipped call itself never becomes a pass, even
        when one of its surface arguments is an inline chain (which the
        validator hoists into its own step ahead of the caller)."""
        src = SEARCH + 'noise().blendMode(blendTex: noise(), _skip: true)' + BODY
        graph = self.compile(src)
        self.assertEqual([p for p in graph['passes'] if p.get('progName') == 'blendMode'], [])
        progs = [p.get('progName') for p in graph['passes'] if p['passType'] == 'effect']
        self.assertIn('noise', progs)
        self.assertEqual(graph['renderSurface'], 'o0')
        self.assertEqual(graph['passes'][-1]['passType'], 'blit')

    def test_skipped_step_between_writes_is_transparent(self):
        """A skip sits between two writes to the same surface without changing the
        emitted pass shape (it resets the inline-write dedupe but must not add or
        drop a blit relative to the no-step control)."""
        skip = self.compile(SEARCH + 'noise().write(o0).solid(_skip: true).write(o0)\nrender(o0)\n')
        control = self.compile(SEARCH + 'noise().write(o0).write(o0)\nrender(o0)\n')
        self.assertEqual(_shape(skip), _shape(control))
        self.assertEqual(skip['renderSurface'], 'o0')

if __name__ == '__main__':
    unittest.main()
