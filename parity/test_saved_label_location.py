"""Saved `_id` label location on a captured effect after let expansion (2.x)."""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.expander import expand  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

CAPTURED = (
    'search synth\n'
    'seed 7\n'
    'let a = noise(_id: "k")\n'
    'let b = a\n'
    'a().write(o1)\n'
    'b().write(o0)\n'
    'render(o0)\n'
)

DIRECT = (
    'search synth\n'
    'seed 7\n'
    'let a = noise(_id: "k")\n'
    'a().write(o1)\n'
    'a().write(o0)\n'
    'render(o0)\n'
)

SINGLE = (
    'search synth\n'
    'seed 7\n'
    'let a = noise(_id: "k")\n'
    'a().write(o0)\n'
    'render(o0)\n'
)


class SavedLabelLocationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def _validate(self, src):
        return validate(parse(lex(src), self.registry), self.registry)

    def _diags(self, src):
        return [(d['code'], d['location']) for d in self._validate(src)['diagnostics']]

    def test_captured_effect_reports_s011_at_the_declared_label(self):
        self.assertEqual(self._diags(CAPTURED),
                         [('S011', {'line': 3, 'column': 20})])
        # 3:20 is the opening quote of the declared literal in `let a`, so the
        # diagnostic identifies the written label, not the engine and not the
        # reusing call site.
        line = CAPTURED.splitlines()[2]
        self.assertEqual(line[19:22], '"k"')

    def test_blank_line_before_declaration_moves_s011_down_one_line(self):
        shifted = CAPTURED.replace('let a =', '\nlet a =', 1)
        self.assertEqual(self._diags(shifted),
                         [('S011', {'line': 4, 'column': 20})])
        self.assertEqual(shifted.splitlines()[3][19:22], '"k"')

    def test_prefix_spaces_shift_the_offending_column(self):
        indented = CAPTURED.replace('let a =', '  let a =', 1)
        self.assertEqual(self._diags(indented),
                         [('S011', {'line': 3, 'column': 22})])
        self.assertEqual(indented.splitlines()[2][21:24], '"k"')

    def test_direct_reuse_matches_the_captured_location(self):
        self.assertEqual(self._diags(DIRECT),
                         [('S011', {'line': 3, 'column': 20})])
        with self.assertRaises(CompileError) as caught:
            compile_graph(DIRECT, self.registry)
        self.assertEqual([d['code'] for d in caught.exception.diagnostics], ['S011'])

    def test_single_use_keeps_seed_28_and_one_label(self):
        self.assertEqual(self._diags(SINGLE), [])
        graph = compile_graph(SINGLE, self.registry)
        self.assertEqual(list(graph['elementKeys']), ['k'])
        noise = [p for p in graph['passes'] if p.get('func') == 'noise']
        self.assertEqual(len(noise), 1)
        self.assertEqual(noise[0]['uniforms']['seed'], 28)

    def test_captured_effect_expands_to_one_labeled_step(self):
        expanded = expand(self._validate(SINGLE), self.registry)
        self.assertEqual(list(expanded['elementKeys']), ['k'])
        noise = [p for p in expanded['passes'] if p.get('func') == 'noise']
        self.assertEqual(len(noise), 1)


if __name__ == '__main__':
    unittest.main()
