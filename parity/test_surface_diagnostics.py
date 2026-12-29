"""2.x surface diagnostics: undefined named-surface reads and duplicate writes.

Stdlib unittest only; no pytest, no TouchDesigner runtime.

Contract checked here (reference/02-validator.md 6.1, reference/09 6.3/6.4):

* `read(name)` where `name` names no surface, state value or let is an error.
  It must not silently fall through to the parameter default (`none`), which
  would compile a graph that blends against the wrong surface.
* `read(oN)` of a written-but-not-yet-current surface is legal: the 2.x
  double-buffer contract lets a read before a write see the previous frame,
  and a read after a `write(oN)` in the same frame sees fresh content.
* Writing one output surface from several chains is deterministic: the
  passes appear in source order and the last blit to a surface wins.
"""

import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.join(REPO_ROOT, 'td') not in sys.path:
    sys.path.insert(0, os.path.join(REPO_ROOT, 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

SEARCH = 'search synth, mixer, filter\n'


class SurfaceDiagnosticsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def compile(self, src):
        return compile_graph(SEARCH + src, self.registry)

    def codes(self, src):
        try:
            self.compile(src)
        except Exception as exc:  # CompileError / DslSyntaxError
            return [d['code'] for d in getattr(exc, 'diagnostics', None) or []]
        return []

    def blits(self, graph):
        return [p for p in graph['passes'] if p.get('func') == 'blit']

    # -- undefined named-surface reads -----------------------------------

    def test_read_missing_named_surface_is_an_s003_error(self):
        src = 'noise().blendMode(blendTex: read(missing)).write(o0)\nrender(o0)\n'
        self.assertEqual(self.codes(src), ['S003'])
        with self.assertRaises(Exception) as caught:
            self.compile(src)
        diag = caught.exception.diagnostics[0]
        self.assertEqual(diag['code'], 'S003')
        self.assertIn("'missing'", diag['message'])
        # Location is the `read(` token itself, not the inner identifier
        # (the parser keeps `loc` only on Read; the Ident has none). The
        # identifier is the undefined name, not the node type.
        self.assertEqual(diag['location'], {'line': 2, 'column': 29})
        self.assertEqual('missing', diag['identifier'])

    def test_read_of_a_later_let_reports_one_s003(self):
        src = ('noise().blendMode(blendTex: read(prev)).write(o0)\n'
               'let prev = o0\nrender(o0)\n')
        self.assertEqual(self.codes(src), ['S003'])

    def test_read_missing_surface_does_not_compile_a_silent_default(self):
        # No exception path available: the bad program must never produce a
        # blend pass bound to the fallback surface.
        graph = None
        try:
            graph = self.compile(
                'noise().blendMode(blendTex: read(missing)).write(o0)\nrender(o0)\n')
        except Exception:
            pass
        self.assertIsNone(graph)

    def test_read_of_a_non_identifier_is_an_s001_error(self):
        src = 'noise().blendMode(blendTex: read(123)).write(o0)\nrender(o0)\n'
        self.assertEqual(self.codes(src), ['S001'])
        with self.assertRaises(Exception) as caught:
            self.compile(src)
        diag = caught.exception.diagnostics[0]
        self.assertEqual(diag['code'], 'S001')
        self.assertEqual(diag['identifier'], '123')
        self.assertIn('Invalid surface reference', diag['message'])
        self.assertEqual(diag['location'], {'line': 2, 'column': 29})

    def test_read_of_a_let_bound_surface_resolves_to_that_surface(self):
        src = ('let a = o1\n'
               'noise().blendMode(blendTex: read(a)).write(o0)\n'
               'noise(seed: 3).write(o1)\nrender(o0)\n')
        self.assertEqual(self.codes(src), [])
        graph = self.compile(src)
        blend = [p for p in graph['passes'] if p.get('func') == 'blendMode']
        self.assertEqual(len(blend), 1)
        self.assertEqual(blend[0]['inputs']['tex'], 'global_o1')
        self.assertNotIn('global_a', repr(graph))

    def test_read_of_a_let_bound_non_surface_is_an_s001_error(self):
        src = ('let a = 5\n'
               'noise().blendMode(blendTex: read(a)).write(o0)\nrender(o0)\n')
        self.assertEqual(self.codes(src), ['S001'])
        with self.assertRaises(Exception) as caught:
            self.compile(src)
        diag = caught.exception.diagnostics[0]
        self.assertEqual(diag['code'], 'S001')
        self.assertEqual(diag['identifier'], 'a')

    def test_valid_feedback_read_of_written_surface_compiles_clean(self):
        graph = self.compile('noise().feedback().write(o0)\nrender(o0)\n')
        self.assertEqual(self.codes('noise().feedback().write(o0)\nrender(o0)\n'), [])
        self.assertEqual(len(self.blits(graph)), 1)
        self.assertEqual(self.blits(graph)[0]['outputs']['color'], 'global_o0')

    def test_read_of_a_surface_written_later_stays_clean_feedback(self):
        src = ('noise().blendMode(blendTex: read(o1)).write(o0)\n'
               'noise(seed: 3).write(o1)\nrender(o0)\n')
        self.assertEqual(self.codes(src), [])
        graph = self.compile(src)
        self.assertEqual(
            sorted(p['outputs']['color'] for p in self.blits(graph)),
            ['global_o0', 'global_o1'],
        )

    # -- duplicate output writes -----------------------------------------

    def test_duplicate_write_of_o0_keeps_source_order_and_last_writer(self):
        src = 'noise(seed: 1).write(o0)\nnoise(seed: 2).write(o0)\nrender(o0)\n'
        self.assertEqual(self.codes(src), [])
        graph = self.compile(src)
        blits = self.blits(graph)
        self.assertEqual([p['outputs']['color'] for p in blits],
                         ['global_o0', 'global_o0'])
        # Deterministic: the second blit is fed by the second noise pass.
        producers = [p['inputs']['src'] for p in blits]
        self.assertNotEqual(producers[0], producers[1])
        self.assertEqual(producers[1], graph['passes'][2]['outputs']['fragColor'])

    def test_duplicate_write_within_one_chain_is_deterministic(self):
        src = 'noise(seed: 1).write(o0).blur().write(o0)\nrender(o0)\n'
        self.assertEqual(self.codes(src), [])
        graph = self.compile(src)
        blits = self.blits(graph)
        self.assertEqual([p['outputs']['color'] for p in blits],
                         ['global_o0', 'global_o0'])
        self.assertEqual(blits[0]['inputs']['src'], graph['passes'][0]['outputs']['fragColor'])
        self.assertEqual(blits[1]['inputs']['src'], graph['passes'][3]['outputs']['fragColor'])

    def test_duplicate_write_of_o7_behaves_like_o0(self):
        src = 'noise(seed: 1).write(o7)\nnoise(seed: 2).write(o7)\nrender(o7)\n'
        self.assertEqual(self.codes(src), [])
        graph = self.compile(src)
        self.assertEqual([p['outputs']['color'] for p in self.blits(graph)],
                         ['global_o7', 'global_o7'])

    # -- pass isolation ---------------------------------------------------

    def test_bad_surface_read_does_not_leak_into_a_clean_program(self):
        bad = 'noise().blendMode(blendTex: read(missing)).write(o0)\nrender(o0)\n'
        self.assertEqual(self.codes(bad), ['S003'])
        good = 'noise(seed: 1).write(o0)\nnoise(seed: 2).write(o0)\nrender(o0)\n'
        self.assertEqual(self.codes(good), [])
        graph = self.compile(good)
        self.assertEqual(len(self.blits(graph)), 2)
        self.assertEqual(len(graph['passes']), 4)

    def test_repeated_compiles_are_identical(self):
        src = 'noise(seed: 1).write(o0)\nnoise(seed: 2).write(o0)\nrender(o0)\n'
        first = self.compile(src)
        second = self.compile(src)
        self.assertEqual(first, second)
        self.assertIsNot(first, second)

    # -- unspecified surface names stay lexical errors --------------------

    def test_named_surface_write_target_is_a_syntax_error(self):
        # `write(name)` is not a surface form: the parser refuses it instead of
        # accepting an arbitrary identifier as a write target.
        with self.assertRaises(DslSyntaxError) as caught:
            self.compile('noise(seed: 1).write(buf)\nrender(o0)\n')
        self.assertIn('write() requires an explicit surface reference',
                      caught.exception.message)
        self.assertEqual((2, 22), (caught.exception.line, caught.exception.col))


if __name__ == '__main__':
    unittest.main()
