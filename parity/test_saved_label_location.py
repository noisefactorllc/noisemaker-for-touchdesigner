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

    def test_leading_bom_does_not_shift_the_declared_label_column(self):
        # A leading BOM is skipped without consuming a column, so the diagnostic is
        # identical with and without it -- location, span-free payload and all.
        self.assertEqual(self._diags('\ufeff' + CAPTURED),
                         [('S011', {'line': 3, 'column': 20})])
        self.assertEqual(self._validate('\ufeff' + CAPTURED)['diagnostics'],
                         self._validate(CAPTURED)['diagnostics'])

    def test_prefix_spaces_shift_the_offending_column(self):
        indented = CAPTURED.replace('let a =', '  let a =', 1)
        self.assertEqual(self._diags(indented),
                         [('S011', {'line': 3, 'column': 22})])
        self.assertEqual(indented.splitlines()[2][21:24], '"k"')

    def test_a_tab_shifts_the_column_by_one_not_to_the_next_stop(self):
        # Tabs are one column (reference/01 §1) like spaces, but they are not
        # expanded: the literal sits at column 21, not at the next tab stop.
        tabbed = CAPTURED.replace('let a =', '\tlet a =', 1)
        self.assertEqual(self._diags(tabbed),
                         [('S011', {'line': 3, 'column': 21})])
        self.assertEqual(tabbed.splitlines()[2][20:23], '"k"')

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

    def test_column_is_counted_in_utf16_units_after_an_astral_char(self):
        # `text:` holds a non-BMP emoji earlier on the declaration line. Columns start
        # at 1 and are counted in UTF-16 units, so the literal's opening quote sits at
        # column (0-based code-point index + 1) + 1 for the emoji's extra code unit.
        src = ('search synth, filter, mixer\n'
               'let a = noise().text(text: "\U0001F600", _id: "k")\n'
               'let b = a\n'
               'noise().blendMode(blendTex: a).write(o0)\n'
               'noise().blendMode(blendTex: b).write(o1)\n'
               'render(o0)\n')
        self.assertEqual(self._diags(src), [('S011', {'line': 2, 'column': 39})])
        line = src.splitlines()[1]
        quote = line.index('"k"')
        self.assertEqual(line[quote:quote + 3], '"k"')
        self.assertEqual(39, quote + 2)  # 1-based column, emoji costs 2 units

    def test_each_reuse_beyond_the_first_reports_the_declared_literal(self):
        # Two uses -> one S011; three uses -> two; all at the same declared literal,
        # never at a reuse site.
        three = CAPTURED.replace('b().write(o0)', 'b().write(o0)\na().write(o2)', 1)
        self.assertEqual(self._diags(three),
                         [('S011', {'line': 3, 'column': 20})] * 2)

    def test_captured_effect_expands_to_one_labeled_step(self):
        expanded = expand(self._validate(SINGLE), self.registry)
        self.assertEqual(list(expanded['elementKeys']), ['k'])
        noise = [p for p in expanded['passes'] if p.get('func') == 'noise']
        self.assertEqual(len(noise), 1)


if __name__ == '__main__':
    unittest.main()
