#!/usr/bin/env python3
"""A saved call keeps its declaration key across a bare rebind and a copy (2.x).

A saved call copied after bare rebind keeps its original declaration key.
`let b = noise().noise()`, `let a = b()`, `let c = a()`, then `let b = noise`
still draws the element saved in `c` through the copy `let d = c`. `let:c` and
`b_1` yield 7. `let:c` and `a_1` yield 32, even for a copy before the rebind.
A written `_id: "q"` gives 93. With `let a = noise()` instead, `let e = d`
draws 77 under `let:e`.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

HEAD = 'search synth, mixer\nseed 7\n'
TAIL = 'd().write(o0)\nrender(o0)\n'

DIRECT = HEAD + (
    'let b = noise().noise()\n'
    'let a = b()\n'
    'let c = a()\n'
    'let b = noise\n'
    'let d = c\n'
    + TAIL
)

COPIED = HEAD + (
    'let a = noise().noise()\n'
    'let c = a()\n'
    'let d = c\n'
    'let a = noise\n'
    'let e = d\n'
    'e().write(o0)\n'
    'render(o0)\n'
)

LABELED = HEAD + (
    'let a = noise().noise()\n'
    'let c = a(_id: "q")\n'
    'let a = noise\n'
    'let d = c\n'
    + TAIL
)

RECALLED = HEAD + (
    'let a = noise().noise()\n'
    'let c = a()\n'
    'let d = c\n'
    'let a = noise()\n'
    'let e = d\n'
    'e().write(o0)\n'
    'render(o0)\n'
)

# A labelled call in a let consumes one occurrence of its op, so the following
# plain `a()` is the second occurrence and draws 66, not 32.
LABELLED_FIRST = HEAD + (
    'let a = noise().noise()\n'
    'let b = a(_id: "q")\n'
    'let c = a()\n'
    'let a = noise\n'
    'let d = c\n'
    + TAIL
)

UNLABELLED_FIRST = HEAD + (
    'let a = noise().noise()\n'
    'let c = a()\n'
    'let a = noise\n'
    'let d = c\n'
    + TAIL
)


def _graph(src):
    return compile_graph(src, EffectRegistry.load_from_directory())


def _noise(graph):
    rows = [p for p in graph['passes'] if p['func'] == 'noise']
    assert len(rows) == 1, rows
    return rows[0]


class SavedDeclarationTest(unittest.TestCase):
    def test_saved_element_keeps_the_seed_of_the_let_it_was_written_in(self):
        graph = _graph(DIRECT)
        noise = _noise(graph)
        self.assertEqual('synth.noise', noise['effectKey'])
        self.assertEqual(7, noise['uniforms']['seed'])
        # The copy adds no element: one noise, wired into the o0 write.
        self.assertEqual(['node_0_out'], list(graph['allocations']))
        writes = [p for p in graph['passes'] if p['outputs'].get('color') == 'global_o0']
        self.assertEqual(1, len(writes), writes)
        self.assertEqual('node_0_out', writes[0]['inputs']['src'])
        self.assertEqual('o0', graph['renderSurface'])

    def test_copy_before_the_rebind_draws_the_saved_element(self):
        graph = _graph(COPIED)
        self.assertEqual(32, _noise(graph)['uniforms']['seed'])
        self.assertEqual(['node_0_out'], list(graph['allocations']))

    def test_written_label_names_the_saved_call(self):
        graph = _graph(LABELED)
        self.assertEqual(93, _noise(graph)['uniforms']['seed'])
        self.assertEqual(['node_0_out'], list(graph['allocations']))

    def test_called_rebind_builds_a_new_element_at_let_e(self):
        graph = _graph(RECALLED)
        self.assertEqual(77, _noise(graph)['uniforms']['seed'])

    def test_labelled_call_consumes_one_occurrence(self):
        labelled = _noise(_graph(LABELLED_FIRST))
        self.assertEqual(66, labelled['uniforms']['seed'])
        unlabelled = _noise(_graph(UNLABELLED_FIRST))
        self.assertEqual(32, unlabelled['uniforms']['seed'])
        # Neither let adds an element beyond the one the copy draws.
        self.assertEqual(['node_0_out'], list(_graph(LABELLED_FIRST)['allocations']))
        self.assertEqual(['node_0_out'], list(_graph(UNLABELLED_FIRST)['allocations']))

    def test_no_pass_consumes_its_own_render_target(self):
        for src in (DIRECT, COPIED, LABELED, LABELLED_FIRST, UNLABELLED_FIRST):
            for passed in _graph(src)['passes']:
                own = passed['nodeId'] + '_out'
                self.assertNotIn(own, (passed['inputs'] or {}).values(), passed)


if __name__ == '__main__':
    unittest.main()
