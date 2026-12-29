"""S004 null/undefined let diagnostics with source location (TouchDesigner 2.x).

Pins the 2.x reference contract (``reference/02-validator.md`` §3 step 3 and §7):

  * ``let x = null`` and ``let x = undefined`` push ``S004`` with the canonical
    message ``Cannot assign null or undefined: 'x'``;
  * the diagnostic carries the *value token's* 1-based line and column, both as
    flat ``line``/``column`` keys and as ``location = {line, column}``, so the
    error formatter can point its caret at the offending literal;
  * the same holds when the ``let`` sits inside a ``part {}`` body;
  * ``S003`` (unknown identifier in a let) is unaffected and still fires alone,
    and valid lets emit no diagnostics at all.

Offline: stdlib ``unittest`` only, no TouchDesigner API is touched.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

REGISTRY = EffectRegistry.load_from_directory()
SEARCH = 'search synth\n'
TAIL = 'noise().write(o0)\nrender(o0)\n'
S004_MESSAGE = 'Cannot assign null or undefined'


def diagnostics(src):
    return validate(parse(lex(src), REGISTRY), REGISTRY)['diagnostics']


def only(code, src):
    found = [d for d in diagnostics(src) if d['code'] == code]
    return found


class TopLevelS004Test(unittest.TestCase):
    def test_null_let_reports_value_position(self):
        src = SEARCH + 'let x = null\n' + TAIL
        diags = diagnostics(src)
        self.assertEqual([d['code'] for d in diags], ['S004'])
        diag = diags[0]
        self.assertEqual(diag['message'], S004_MESSAGE + ": 'x'")
        self.assertEqual(diag['severity'], 'error')
        self.assertEqual(diag['identifier'], 'x')
        self.assertEqual((diag['line'], diag['column']), (2, 9))
        self.assertEqual(diag['location'], {'line': 2, 'column': 9})

    def test_undefined_let_reports_value_position(self):
        src = SEARCH + 'let x = undefined\n' + TAIL
        diags = diagnostics(src)
        self.assertEqual([d['code'] for d in diags], ['S004'])
        diag = diags[0]
        self.assertEqual(diag['message'], S004_MESSAGE + ": 'x'")
        self.assertEqual((diag['line'], diag['column']), (2, 9))
        self.assertEqual(diag['location'], {'line': 2, 'column': 9})

    def test_indented_let_points_at_the_literal_not_the_keyword(self):
        src = SEARCH + '  let x   =    null\n' + TAIL
        diag = only('S004', src)[0]
        self.assertEqual(diag['location'], {'line': 2, 'column': 16})
        # Column 3 is the 'let' keyword; the location must be past it.
        self.assertNotEqual(diag['column'], 3)

    def test_parenthesized_null_points_inside_the_grouping(self):
        src = SEARCH + 'let x = (null)\n' + TAIL
        diag = only('S004', src)[0]
        # Column 9 is the '('; the location must be the literal after it.
        self.assertEqual(diag['location'], {'line': 2, 'column': 10})
        self.assertEqual(diag['message'], S004_MESSAGE + ": 'x'")

    def test_second_statement_keeps_its_own_line(self):
        src = SEARCH + 'let ok = 0.5\nlet bad = null\n' + TAIL
        self.assertEqual([d['code'] for d in diagnostics(src)], ['S004'])
        diag = only('S004', src)[0]
        self.assertEqual(diag['message'], S004_MESSAGE + ": 'bad'")
        self.assertEqual(diag['location'], {'line': 3, 'column': 11})


class PartScopedS004Test(unittest.TestCase):
    def test_part_let_null_reports_scoped_position(self):
        src = (SEARCH + 'part p {\n  let x = null\n  noise().write(o0)\n}\n'
               'noise().use(p).write(o0)\nrender(o0)\n')
        diag = only('S004', src)[0]
        self.assertEqual(diag['message'], S004_MESSAGE + ": 'x'")
        self.assertEqual(diag['location'], {'line': 3, 'column': 11})

    def test_part_let_undefined_reports_scoped_position(self):
        src = (SEARCH + 'part p {\n  let x = undefined\n  noise().write(o0)\n}\n'
               'noise().use(p).write(o0)\nrender(o0)\n')
        diag = only('S004', src)[0]
        self.assertEqual(diag['message'], S004_MESSAGE + ": 'x'")
        self.assertEqual(diag['location'], {'line': 3, 'column': 11})

    def test_part_let_does_not_leak_into_independent_parts(self):
        src = (SEARCH + 'part p {\n  let x = null\n  noise().write(o0)\n}\n'
               'part q {\n  let y = 0.25\n  noise().write(o1)\n}\n'
               'use(p)\nuse(q)\nrender(o0)\n')
        codes = [d['code'] for d in diagnostics(src)]
        self.assertEqual(codes, ['S004'])
        self.assertEqual(only('S004', src)[0]['identifier'], 'x')


class S003AndValidControlsTest(unittest.TestCase):
    def test_unknown_identifier_in_let_is_s003_only(self):
        src = SEARCH + 'let x = missingOp\n' + TAIL
        diags = diagnostics(src)
        self.assertEqual([d['code'] for d in diags], ['S003'])
        self.assertEqual(diags[0]['message'],
                         "Variable used before assignment: 'missingOp'")

    def test_null_and_unknown_identifiers_are_distinct_codes(self):
        null_codes = [d['code'] for d in diagnostics(SEARCH + 'let a = null\n' + TAIL)]
        missing_codes = [d['code'] for d in diagnostics(SEARCH + 'let a = missingOp\n' + TAIL)]
        self.assertEqual(null_codes, ['S004'])
        self.assertEqual(missing_codes, ['S003'])

    def test_number_and_state_lets_are_clean(self):
        for expr in ('0.5', '-1', 'true', 'Math.PI', 'time', 'mixer.hsv'):
            with self.subTest(expr=expr):
                src = SEARCH + 'let v = %s\nnoise(scaleX: 1).write(o0)\nrender(o0)\n' % expr
                self.assertEqual(diagnostics(src), [])

    def test_effect_alias_let_is_clean(self):
        src = SEARCH + 'let fx = noise()\nfx().write(o1)\nrender(o1)\n'
        self.assertEqual(diagnostics(src), [])


if __name__ == '__main__':
    unittest.main()
