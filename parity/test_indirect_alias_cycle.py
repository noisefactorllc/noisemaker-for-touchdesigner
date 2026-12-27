import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402


class IndirectAliasCycleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def _compile(self, body):
        source = 'search synth, mixer\nseed 7\n' + body + '.write(o0)\nrender(o0)'
        return compile_graph(source, self.registry)

    def test_first_declaration_reports_the_alias_cycle_even_when_unused(self):
        for starter in ('noise()', 'solid()'):
            with self.subTest(starter=starter):
                with self.assertRaises(CompileError) as raised:
                    self._compile('let a = noise\nlet noise = a\n' + starter)
                errors = [d for d in raised.exception.diagnostics if d['severity'] == 'error']
                self.assertEqual(['S001'], [d['code'] for d in errors])
                self.assertEqual('Automation cycle detected: noise -> a -> noise', errors[0]['message'])

    def test_an_effect_call_and_a_distinct_alias_keep_their_draws(self):
        for body, seed in (
            ('let a = noise()\nlet noise = a\nnoise()', 96),
            ('let a = noise\nlet b = a\nb()', 8),
        ):
            with self.subTest(body=body):
                graph = self._compile(body)
                self.assertEqual([seed], [p['uniforms']['seed'] for p in graph['passes']
                                         if p['func'] == 'noise'])
