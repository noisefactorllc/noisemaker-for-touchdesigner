"""Number-literal edge cases at the lexer/parser boundary, 2.x DSL frontend.

Pins the reference-lexer behaviours of `td/noisemaker/compiler/lang/lexer.py`
(rules 13/14/17; `reference/01-dsl-frontend.md` §1.4) that the JavaScript
reference fixes by construction in `shaders/src/lang/lexer.js` (leading-dot
rule, single-char `.` rule, decimal-number rule):

  * `.5`, `.25` -> one `NUMBER` with value 0.5 / 0.25;
  * `1.` / `1.)` -> `NUMBER '1'` + `DOT '.'`, never the float `1.`;
  * `1.2.3` -> `NUMBER '1.2'` + `NUMBER '.3'` (relied on by shaders version
    directives), and `0.5.foo` -> `NUMBER` + `DOT` + `IDENT`;
  * `007`, `00.5` -> decimal `NUMBER`, no octal reading and no lex error.

`1e5` is NOT reference parity: the reference lexer has no exponent rule, so
the reference yields `NUMBER '1'` + `IDENT 'e5'`. This port adds exponents to
rule 17 as an explicitly documented divergence (`reference/01-dsl-frontend.md`
§1.4 rule 17, "additive, this port"). The port-only contract lives in
`parity/test_dsl_number_literals_2x.py` and `tests/test_number_literals_2x.py`;
the class below only records it so the divergence stays labelled. The
reference-side `e` behaviour that does hold here is that a dot never absorbs
an exponent letter: `1.e5` is `NUMBER` + `DOT` + `IDENT`.

Python stdlib unittest only: no TouchDesigner, no node, no third-party packages.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def tokens(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def number_value(literal):
    """Fold `let a = <literal>` and return the Number value."""
    program = parse(lex('search synth\nlet a = %s\n' % literal), registry())
    expr = program['vars'][0]['expr']
    assert expr['type'] == 'Number', expr
    return expr['value']


class LeadingDotTests(unittest.TestCase):
    def test_leading_dot_literal_is_one_number_token(self):
        for literal, expected in (('.5', 0.5), ('.25', 0.25), ('.0625', 0.0625)):
            with self.subTest(literal=literal):
                self.assertEqual(tokens(literal), [
                    ('NUMBER', literal, 1, 1),
                    ('EOF', '', 1, len(literal) + 1),
                ])
                self.assertEqual(number_value(literal), expected)

    def test_leading_dot_literal_column_after_indentation(self):
        found = [(t.type, t.lexeme, t.line, t.col)
                 for t in lex('\t.5+ .25') if t.type != 'EOF']
        self.assertEqual(found, [
            ('NUMBER', '.5', 1, 2),
            ('PLUS', '+', 1, 4),
            ('NUMBER', '.25', 1, 6),
        ])


class TrailingDotTests(unittest.TestCase):
    def test_trailing_dot_is_number_then_dot(self):
        for src in ('1.', '1.)', '00.'):
            with self.subTest(src=src):
                digits = src.split('.')[0]
                self.assertEqual(tokens(src)[:2], [
                    ('NUMBER', digits, 1, 1),
                    ('DOT', '.', 1, len(digits) + 1),
                ])
        self.assertEqual(tokens('1.)')[2], ('RPAREN', ')', 1, 3))

    def test_trailing_dot_lexeme_keeps_no_dot(self):
        # The lexeme itself (not a recomputed integer) proves no absorption.
        self.assertEqual([t.lexeme for t in lex('1.') if t.type == 'NUMBER'], ['1'])

    def test_trailing_dot_is_rejected_by_the_parser_as_member_access(self):
        from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError
        for src in ('let a = 1.\n', 'let a = 1.)\n'):
            with self.subTest(src=src):
                with self.assertRaises(DslSyntaxError) as caught:
                    parse(lex('search synth\n' + src), registry())
                self.assertEqual(caught.exception.diagnostic['code'], 'P001')
                self.assertEqual((caught.exception.line, caught.exception.col), (2, 10))

    def test_trailing_dot_does_not_absorb_a_following_exponent_letter(self):
        self.assertEqual(tokens('1.e5'), [
            ('NUMBER', '1', 1, 1),
            ('DOT', '.', 1, 2),
            ('IDENT', 'e5', 1, 3),
            ('EOF', '', 1, 5),
        ])
        self.assertEqual(tokens('1.E5')[1:3], [
            ('DOT', '.', 1, 2),
            ('IDENT', 'E5', 1, 3),
        ])

    def test_bare_dot_before_an_exponent_letter_is_a_dot(self):
        self.assertEqual(tokens('.e5'), [
            ('DOT', '.', 1, 1),
            ('IDENT', 'e5', 1, 2),
            ('EOF', '', 1, 4),
        ])


class MultiDotTests(unittest.TestCase):
    def test_multi_dot_sequence_splits_after_the_first_fraction(self):
        self.assertEqual(tokens('1.2.3'), [
            ('NUMBER', '1.2', 1, 1),
            ('NUMBER', '.3', 1, 4),
            ('EOF', '', 1, 6),
        ])

    def test_leading_dot_multi_dot_sequence_splits_too(self):
        self.assertEqual(tokens('.5.5'), [
            ('NUMBER', '.5', 1, 1),
            ('NUMBER', '.5', 1, 3),
            ('EOF', '', 1, 5),
        ])

    def test_shaders_version_directive_still_assembles(self):
        src = 'search synth\nshaders 1.0.353\nnoise().out(o0)\n'
        program = parse(lex(src), registry())
        self.assertEqual(program['shaders']['value'], '1.0.353')

    def test_decimal_then_member_chain(self):
        self.assertEqual(tokens('0.5.foo'), [
            ('NUMBER', '0.5', 1, 1),
            ('DOT', '.', 1, 4),
            ('IDENT', 'foo', 1, 5),
            ('EOF', '', 1, 8),
        ])

    def test_member_chain_after_integer_stays_number_dot_ident(self):
        self.assertEqual(tokens('2.)')[:3], [
            ('NUMBER', '2', 1, 1),
            ('DOT', '.', 1, 2),
            ('RPAREN', ')', 1, 3),
        ])

    def test_glued_multi_dot_expression_is_rejected_by_the_parser(self):
        from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError
        with self.assertRaises(DslSyntaxError) as caught:
            parse(lex('search synth\nlet a = 1.2.3\n'), registry())
        self.assertEqual(caught.exception.diagnostic['code'], 'P001')
        self.assertEqual((caught.exception.line, caught.exception.col), (2, 9))


class LeadingZeroTests(unittest.TestCase):
    def test_leading_zero_integer_is_decimal_without_error(self):
        for literal, expected in (('007', 7.0), ('00', 0.0), ('0', 0.0)):
            with self.subTest(literal=literal):
                self.assertEqual(tokens(literal)[0], ('NUMBER', literal, 1, 1))
                self.assertEqual(number_value(literal), expected)

    def test_leading_zero_decimal_is_decimal_without_error(self):
        for literal, expected in (('00.5', 0.5), ('007.5', 7.5), ('0.5', 0.5)):
            with self.subTest(literal=literal):
                self.assertEqual(tokens(literal)[0], ('NUMBER', literal, 1, 1))
                self.assertEqual(number_value(literal), expected)

    def test_leading_zero_literal_lexes_whole(self):
        self.assertEqual(tokens('00.5+007'), [
            ('NUMBER', '00.5', 1, 1),
            ('PLUS', '+', 1, 5),
            ('NUMBER', '007', 1, 6),
            ('EOF', '', 1, 9),
        ])


class DocumentedPortDivergenceTests(unittest.TestCase):
    """Port-only, NOT reference parity: rule 17's additive exponent.

    The reference lexer would emit `NUMBER '1'` + `IDENT 'e5'` here; see
    `reference/01-dsl-frontend.md` §1.4 rule 17 and the two exponent suites.
    """

    def test_exponent_is_absorbed_by_the_port_only(self):
        self.assertEqual(tokens('1e5'), [
            ('NUMBER', '1e5', 1, 1),
            ('EOF', '', 1, 4),
        ])
        self.assertEqual(number_value('1e5'), 100000.0)


if __name__ == '__main__':
    unittest.main()
