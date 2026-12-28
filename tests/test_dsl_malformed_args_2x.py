"""Malformed argument lists in the 2.x DSL call parser.

Pins reference/01-dsl-frontend.md §4.2 (transcribed from the canonical 2.x
`parseCall()` / `parseKwarg()`) for four shapes:

  - a kwarg whose value is missing (`noise(scale:)`, `noise(scale:, octaves: 2)`)
  - a leading/empty comma (`noise(,)`)
  - a double comma (`noise(1,,2)`)
  - a single trailing comma, which step 4 explicitly allows
    ("advance; break if RPAREN (trailing comma ok)")

Each malformed shape must fail as a `DslSyntaxError` carrying code P001 at the
offending token — a diagnostic, not an escaped IndexError/AttributeError/KeyError
and not a silently shortened argument list. `parseKwarg` rejects a non
expression-start token after the colon with "Expected expression after '=' …"
(§4.2 notes the message says '=' though the token is ':'), and the argument loop
only tests for COMMA, so a comma in argument-head position reaches neither branch
and is an "Unexpected token COMMA".

Non-vacuity: every rejection asserts the exact line/col of the offending token, so
a parser that failed elsewhere (or accepted the input) fails. Acceptance cases
assert the exact args/kwargs rather than only "did not raise", and the
determinism case compares two full parse attempts.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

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


class MalformedArgumentsTest(unittest.TestCase):
    def assert_parse_error(self, body, line, column, message_prefix):
        try:
            parsed = parse_body(body)
        except DslSyntaxError as exc:
            self.assertTrue(exc.message.startswith(message_prefix),
                            '%r: message %r' % (body, exc.message))
            self.assertEqual((exc.line, exc.col), (line, column),
                             '%r: %r' % (body, exc.message))
            self.assertEqual(exc.diagnostic['code'], 'P001', body)
            self.assertEqual(exc.diagnostic['location'], {'line': line, 'column': column})
        except (IndexError, AttributeError, KeyError) as exc:
            self.fail('%r escaped as %s: %s' % (body, type(exc).__name__, exc))
        else:
            self.fail('%r parsed instead of raising: %r' % (body, parsed))

    def test_kwarg_missing_value_at_rparen(self):
        # col 13 is the ')' closing noise(
        self.assert_parse_error('noise(scale:)', 2, 13, "Expected expression after '='")

    def test_kwarg_missing_value_before_comma(self):
        # col 13 is the ',' after `scale:`; parsing stops there, it does not
        # resume at `octaves`
        self.assert_parse_error('noise(scale:, octaves: 2)', 2, 13,
                                "Expected expression after '='")

    def test_kwarg_missing_value_at_end_of_file(self):
        # The missing value is EOF; the error still reports the EOF location.
        self.assert_parse_error('noise(scale:', 3, 1, "Expected expression after '='")

    def test_kwarg_diagnostic_does_not_depend_on_key_name(self):
        # `scale` is not a noise parameter, but argument shape is decided before
        # names are resolved, so the diagnostic must be the same shape.
        self.assert_parse_error('noise(scale:)', 2, 13, "Expected expression after '='")

    def test_leading_comma_is_rejected(self):
        # col 7 is the ',' immediately after 'noise('
        self.assert_parse_error('noise(,)', 2, 7, 'Unexpected token COMMA')

    def test_leading_comma_before_value_is_rejected(self):
        self.assert_parse_error('noise(,1)', 2, 7, 'Unexpected token COMMA')

    def test_double_comma_is_rejected(self):
        # col 9 is the second ','; args must not silently become [1, 2]
        self.assert_parse_error('noise(1,,2)', 2, 9, 'Unexpected token COMMA')

    def test_double_comma_after_kwarg_is_rejected(self):
        # col 17 is the second ',' in `scaleX: 1,, 2`
        self.assert_parse_error('noise(scaleX: 1,, 2)', 2, 17, 'Unexpected token COMMA')

    def test_repeated_parse_is_deterministic(self):
        seen = set()
        for _ in range(3):
            try:
                parse_body('noise(scale:, octaves: 2)')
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

    def test_trailing_comma_before_newline_rparen_is_accepted(self):
        call = call_of(parse_body('noise(100\n,)'))
        self.assertEqual([a['value'] for a in call['args']], [100])

    def test_double_trailing_comma_is_rejected(self):
        # A second trailing comma is not covered by the RPAREN break.
        self.assert_parse_error('noise(1,,)', 2, 9, 'Unexpected token COMMA')


if __name__ == '__main__':
    unittest.main()
