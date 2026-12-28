"""Malformed argument lists in calls (2.x lexer/parser).

Pins how `noise(...)` calls recover from:
  - a missing value after the kwarg colon: `noise(scaleX:)`, `noise(scaleX:, octaves: 2)`
  - a leading/empty comma: `noise(,)`
  - a double comma: `noise(1,,2)`
  - a trailing comma: `noise(scaleX: 1,)`, `noise(1, 2,)`

Every malformed form must raise the port's `DslSyntaxError` with code P001 at the
offending token (a real diagnostic, not an IndexError/AttributeError and not a
silently shortened argument list). A single trailing comma is allowed by
reference/01 §4.2 step 4 ("break if RPAREN (trailing comma ok)") and must not
invent a positional argument or a kwarg entry — the same reference text shows
that a second comma reaches neither branch and therefore errors.

Non-vacuity: each error assertion checks the exact line/column of the offending
token, so a parser that errored elsewhere (or accepted the input) fails; the
trailing-comma test asserts exact arg/kwarg contents rather than "no raise".
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402

SEARCH = 'search synth, filter, render\n'
REGISTRY = EffectRegistry.load_from_directory()


def source(body):
    return SEARCH + body + '\nrender(o0)\n'


def parse_body(body):
    return parse(lex(source(body)), REGISTRY)


def call_of(program):
    plans = [stmt for stmt in program['plans']
             if stmt.get('chain') and stmt['chain'][0].get('type') == 'Call']
    assert len(plans) == 1, 'expected exactly one call statement, got %r' % (plans,)
    return plans[0]['chain'][0]


class MalformedArgumentTests(unittest.TestCase):
    def assert_parser_error(self, body, line, column, message_prefix):
        src = source(body)
        try:
            parsed = parse_body(body)
        except DslSyntaxError as exc:
            self.assertTrue(exc.message.startswith(message_prefix),
                            '%r: message %r' % (body, exc.message))
            self.assertEqual((exc.line, exc.col), (line, column), '%r: %r' % (body, exc.message))
            self.assertEqual(exc.diagnostic['code'], 'P001')
            self.assertEqual(exc.diagnostic['location'], {'line': line, 'column': column})
            self.assertIn('at line %d col %d' % (line, column), exc.message)
        except (IndexError, AttributeError, KeyError) as exc:
            self.fail('%r escaped as %s: %s' % (body, type(exc).__name__, exc))
        else:
            self.fail('%r parsed instead of raising: %r' % (body, parsed))

    def test_missing_value_after_colon(self):
        # col 14 is the ')' that closes noise(
        self.assert_parser_error('noise(scaleX:)', 2, 14, "Expected expression after '='")

    def test_missing_value_then_more_kwargs(self):
        # col 14 is the ',' after `scaleX:`; parsing must stop there, not skip ahead
        self.assert_parser_error('noise(scaleX:, octaves: 2)', 2, 14,
                                 "Expected expression after '='")

    def test_kwarg_name_does_not_change_the_diagnostic(self):
        # `scale` is not a noise param, but the parser never resolves names here,
        # so the shape error must not depend on which key was written.
        self.assert_parser_error('noise(scale:)', 2, 13, "Expected expression after '='")

    def test_leading_comma_is_rejected(self):
        # col 7 is the ',' right after 'noise('
        self.assert_parser_error('noise(,)', 2, 7, 'Unexpected token COMMA')

    def test_double_comma_is_rejected(self):
        # col 9 is the second ','; args must not silently become [1, 2]
        self.assert_parser_error('noise(1,,2)', 2, 9, 'Unexpected token COMMA')

    def test_double_comma_after_kwarg_is_rejected(self):
        # col 17 is the second ',' in `scaleX: 1,, 2`
        self.assert_parser_error('noise(scaleX: 1,, 2)', 2, 17, 'Unexpected token COMMA')

    def test_error_is_deterministic(self):
        seen = set()
        for _ in range(2):
            try:
                parse_body('noise(scaleX:, octaves: 2)')
            except DslSyntaxError as exc:
                seen.add((exc.message, exc.line, exc.col, exc.diagnostic['code']))
        self.assertEqual(len(seen), 1, seen)

    def test_trailing_comma_after_kwarg_is_accepted(self):
        call = call_of(parse_body('noise(scaleX: 0.5,)'))
        self.assertEqual(list(call['kwargs']), ['scaleX'])
        self.assertEqual(call['args'], [])
        self.assertEqual(call['kwargs']['scaleX']['value'], 0.5)

    def test_trailing_comma_after_positional_is_accepted(self):
        with_comma = call_of(parse_body('noise(100, 200,)'))
        without = call_of(parse_body('noise(100, 200)'))
        self.assertEqual([a['value'] for a in with_comma['args']], [100, 200])
        self.assertEqual(with_comma['args'], without['args'])
        self.assertNotIn('kwargs', with_comma)

    def test_trailing_comma_then_chain_compiles(self):
        body = 'gradient().noise(scaleX: 0.5,).blur(radiusX: 1,).write(o0)'
        graph = compile_graph(source(body), REGISTRY)
        self.assertEqual([p['func'] for p in graph['passes']],
                         ['gradient', 'noise', 'blur', 'blur', 'blit'])


if __name__ == '__main__':
    unittest.main()
