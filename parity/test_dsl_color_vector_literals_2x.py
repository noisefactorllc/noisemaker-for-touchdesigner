"""Hex color + vec2/vec3/vec4 literal parity, 2.x DSL frontend.

Offline checks against canonical Noisemaker 2.x rules:

  * `reference/01-dsl-frontend.md` §1.4 rule 11 — `#` consumes `[0-9a-fA-F]` and
    emits `HEX` ONLY for a total length of 4/7/9 (3/6/8 digits); every other
    length falls through to the catch-all and fails with `L001` at the `#`.
  * §5 — `#RGB` expands by char duplication, every channel is
    `int(pair, 16) / 255.0` in double, and alpha defaults to 1.0.
  * `reference/02-validator.md` §6.3/§6.4 — `vec3(x, y, z)` / `vec4(x, y, z, w)`
    of exact arity copies each finite NUMBER verbatim; anything else keeps the
    parameter default and reports one `S002`.

Determinism, exact IEEE-754 values, exact start line/column of each literal and
each diagnostic span are asserted, so a lexer that accepts a 5-digit hex run,
quantizes a vector component to the 8-bit lattice, or blames the wrong
position fails.

Python stdlib unittest only: no TouchDesigner, no node, no browser.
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
from noisemaker.compiler.lang.validator import validate  # noqa: E402

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def tokens(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def let_expr(literal, prefix=''):
    """Parse `let a = <literal>` (optionally after `prefix`) and return the expr."""
    program = parse(lex('search synth\n' + prefix + 'let a = ' + literal + '\n'), registry())
    return program['vars'][0]['expr']


def lex_error(src):
    with unittest.TestCase().assertRaises(DslSyntaxError) as caught:
        lex(src)
    return caught.exception


def parse_error(src):
    with unittest.TestCase().assertRaises(DslSyntaxError) as caught:
        parse(lex(src), registry())
    return caught.exception


def solid_color(expr):
    src = ('search synth, render\n'
           'solid(color: %s).write(o0)\n'
           'render(o0)\n' % expr)
    graph = compile_graph(src, registry())
    return [p['uniforms'].get('color') for p in graph['passes']
            if p['effectKey'] == 'synth.solid']


class HexAcceptedTests(unittest.TestCase):
    def test_three_six_and_eight_digit_forms_lex_as_one_hex_token(self):
        cases = {
            '#abc': '#abc',
            '#ABC': '#ABC',
            '#aBc': '#aBc',
            '#aabbcc': '#aabbcc',
            '#AABBCC': '#AABBCC',
            '#aAbBcC': '#aAbBcC',
            '#aabbccdd': '#aabbccdd',
            '#AABBCCDD': '#AABBCCDD',
            '#aAbBcCdD': '#aAbBcCdD',
            '#000': '#000',
            '#fff': '#fff',
            '#000000': '#000000',
            '#ffffff': '#ffffff',
            '#00000000': '#00000000',
            '#ffffffff': '#ffffffff',
        }
        for literal, lexeme in cases.items():
            with self.subTest(literal=literal):
                self.assertEqual(tokens(literal),
                                 [('HEX', lexeme, 1, 1), ('EOF', '', 1, len(literal) + 1)])

    def test_hex_start_line_and_column(self):
        prefix = 'blur(radiusX: 1)\n'
        self.assertEqual(let_expr('#abc', prefix),
                         {'type': 'Color',
                          'value': [0xAA / 255.0, 0xBB / 255.0, 0xCC / 255.0, 1.0],
                          'loc': {'line': 3, 'col': 9}})
        self.assertEqual(let_expr('#12345678', prefix)['loc'], {'line': 3, 'col': 9})
        # Columns after a leading tab count one per character.
        self.assertEqual(tokens('\t#abc')[0], ('HEX', '#abc', 1, 2))

    def test_three_digit_form_duplicates_characters_not_multiply(self):
        # `#a0b` -> aa 00 bb; `*17` and duplication agree only for the pair
        # `aa`, so compare against the duplicated-pair arithmetic directly.
        self.assertEqual(let_expr('#a0b')['value'],
                         [0xAA / 255.0, 0x00 / 255.0, 0xBB / 255.0, 1.0])
        self.assertEqual(let_expr('#abc')['value'], let_expr('#aabbcc')['value'])
        self.assertEqual(let_expr('#ABC')['value'], let_expr('#abc')['value'])
        # 0x0f duplicated is 0xff; 0x0f * 17 would also be 0xff only by luck,
        # so pin a digit whose duplication differs from a single byte scale.
        self.assertEqual(let_expr('#1f0')['value'][0], 0x11 / 255.0)
        self.assertNotEqual(let_expr('#1f0')['value'][0], (0x1F / 255.0))
        self.assertEqual(let_expr('#1f0')['value'][1], 0xFF / 255.0)

    def test_six_and_eight_digit_channel_math(self):
        self.assertEqual(let_expr('#123456')['value'],
                         [0x12 / 255.0, 0x34 / 255.0, 0x56 / 255.0, 1.0])
        self.assertEqual(let_expr('#12345678')['value'],
                         [0x12 / 255.0, 0x34 / 255.0, 0x56 / 255.0, 0x78 / 255.0])
        self.assertEqual(let_expr('#808080')['value'][0], 0x80 / 255.0)
        self.assertEqual(let_expr('#ffffff')['value'], [1.0, 1.0, 1.0, 1.0])
        self.assertEqual(let_expr('#00000000')['value'], [0.0, 0.0, 0.0, 0.0])
        self.assertEqual(let_expr('#ffffffff')['value'], [1.0, 1.0, 1.0, 1.0])

    def test_hex_reaches_compiled_graph_uniform_unchanged(self):
        self.assertEqual(solid_color('#80ff0011'),
                         [[0x80 / 255.0, 0xFF / 255.0, 0x00 / 255.0, 0x11 / 255.0]])


class HexMalformedTests(unittest.TestCase):
    def assert_l001(self, src, literal, line, col):
        err = lex_error(src)
        diag = err.diagnostic
        self.assertEqual(diag['code'], 'L001')
        self.assertEqual(diag['stage'], 'lexer')
        self.assertEqual(diag['severity'], 'error')
        self.assertEqual((err.line, err.col), (line, col))
        self.assertEqual(diag['location'], {'line': line, 'column': col})
        self.assertEqual(err.message, "Unexpected character '#' at line %d col %d" % (line, col))
        start = len(src[:src.index('#' + literal[1:])].encode('utf-16-le')) // 2
        self.assertEqual(diag['span'], {'start': start, 'end': start + 1})
        return err

    def test_every_bad_length_fails_at_the_hash(self):
        for literal in ('#', '#1', '#12', '#1234', '#12345', '#1234567', '#123456789'):
            with self.subTest(literal=literal):
                self.assert_l001(literal, literal, 1, 1)
                self.assert_l001('#%s' % literal[1:], literal, 1, 1)

    def test_non_hex_digits_fail_at_the_hash(self):
        for literal in ('#ggg', '#gggggg', '#GGGGGGGG', '#12g', '#zzz'):
            with self.subTest(literal=literal):
                self.assert_l001(literal, literal, 1, 1)

    def test_short_and_long_runs_fail_even_when_a_valid_prefix_exists(self):
        # `#12345` has no valid prefix inside the gate, but `#1234567` does; the
        # rule may not stop early at `#123456`.
        self.assertEqual(lex_error('#1234567').line, 1)
        for literal in ('#12345', '#1234567', '#123456789'):
            with self.subTest(literal=literal):
                self.assertEqual(lex_error(literal).col, 1)

    def test_diagnostic_is_deterministic(self):
        for literal in ('#', '#1', '#12', '#1234', '#12345', '#1234567',
                        '#123456789', '#ggg'):
            with self.subTest(literal=literal):
                seen = set()
                for _ in range(3):
                    err = lex_error(literal)
                    seen.add((err.message, err.line, err.col,
                              tuple(sorted(err.diagnostic['span'].items()))))
                self.assertEqual(len(seen), 1)

    def test_position_on_a_later_line_and_column(self):
        src = 'search synth\nblur(radiusX: 1)\nlet c =\t#12\n'
        err = self.assert_l001(src, '#12', 3, 9)
        self.assertEqual(err.diagnostic['span']['start'], src.index('#12'))

    def test_invalid_hex_never_reaches_the_parser(self):
        for literal in ('#', '#1234', '#ggg'):
            with self.subTest(literal=literal):
                with self.assertRaises(DslSyntaxError):
                    parse(lex('search synth\nlet a = %s\n' % literal), registry())

    def test_trailing_garbage_after_a_valid_hex_raises_l001(self):
        # Canonical rule: a HEX run may not be followed by an identifier
        # character, so `#abcdefg` is not HEX + IDENT — the '#' falls through
        # to L001 at the literal start (see parity/test_hex_color_literals_2x.py).
        with self.assertRaises(DslSyntaxError) as caught:
            lex('#abcdefg')
        self.assertEqual(caught.exception.diagnostic['code'], 'L001')
        self.assertEqual(caught.exception.message,
                         "Unexpected character '#' at line 1 col 1")


class VectorLiteralTests(unittest.TestCase):
    def components(self, literal):
        expr = let_expr(literal)
        self.assertEqual(expr['type'], 'Call')
        self.assertEqual(expr['name'], literal[:literal.index('(')])
        return [a['value'] for a in expr['args']]

    def test_exact_float_negative_and_scientific_precision(self):
        self.assertEqual(self.components('vec2(0.1, -0.25)'), [0.1, -0.25])
        self.assertEqual(self.components('vec3(-2.5e-3, 1e5, 0.75)'), [-0.0025, 100000.0, 0.75])
        self.assertEqual(self.components('vec4(.5, 2.5e+2, -1.25E-2, 1e0)'),
                         [0.5, 250.0, -0.0125, 1.0])
        self.assertEqual(self.components('vec3(1e-7, 1.7976931348623157e308, -0e0)'),
                         [1e-07, 1.7976931348623157e308, -0.0])
        self.assertEqual(str(self.components('vec2(1e-7, 5e-324)')), str([1e-07, 5e-324]))

    def test_negative_zero_keeps_its_sign(self):
        values = self.components('vec4(-0, 0, -0.0, 1)')
        self.assertEqual(values, [-0.0, 0.0, -0.0, 1.0])
        self.assertEqual([__import__('math').copysign(1.0, v) for v in values],
                         [-1.0, 1.0, -1.0, 1.0])

    def test_each_component_location_is_exact(self):
        expr = let_expr('vec3(0.1, -2.5e-3, 1e5)')
        self.assertEqual(expr['loc'], {'line': 2, 'col': 9})
        self.assertEqual([a['loc'] for a in expr['args']],
                         [{'line': 2, 'col': 14}, {'line': 2, 'col': 20},
                          {'line': 2, 'col': 28}])
        self.assertEqual([t.col for t in lex('vec4(1, 22, 333, 4444)') if t.type == 'NUMBER'],
                         [6, 9, 13, 18])

    def test_components_are_not_quantized_to_the_8_bit_lattice(self):
        self.assertEqual(solid_color('vec3(0.1, 0.25, 0.75)'), [[0.1, 0.25, 0.75]])
        self.assertEqual(solid_color('vec4(0.1, 0.25, 0.75, 0.5)'), [[0.1, 0.25, 0.75, 0.5]])
        self.assertEqual(solid_color('vec3(-0.1, 1e-7, 2.5)'), [[-0.1, 1e-07, 2.5]])
        self.assertNotEqual(solid_color('vec3(0.1, 0.25, 0.75)'), [[0x1A / 255.0, 0.25, 0.75]])

    def test_vec2_on_a_vec2_parameter_keeps_precision(self):
        src = ('search synth, render\n'
               'media(imageSize: vec2(512, -1.5e3)).write(o0)\n'
               'render(o0)\n')
        plan = validate(parse(lex(src), registry()), registry())
        self.assertEqual(plan.get('diagnostics'), [])
        graph = compile_graph(src, registry())
        self.assertEqual([p['uniforms'].get('imageSize') for p in graph['passes']
                          if p['effectKey'] == 'synth.media'], [[512, -1500.0]])


class VectorMalformedTests(unittest.TestCase):
    def diagnostics(self, expr):
        src = ('search synth, render\n'
               'solid(color: %s).write(o0)\n'
               'render(o0)\n' % expr)
        plan = validate(parse(lex(src), registry()), registry())
        return plan.get('diagnostics') or []

    def test_wrong_arity_keeps_the_parameter_default(self):
        for expr, identifier in (('vec2(1, 0)', 'vec2'), ('vec3(1, 2)', 'vec3'),
                                 ('vec4(1, 2, 3)', 'vec4'),
                                 ('vec4(1, 2, 3, 4, 5)', 'vec4'),
                                 ('vec3()', 'vec3')):
            with self.subTest(expr=expr):
                diags = self.diagnostics(expr)
                self.assertEqual([d['code'] for d in diags], ['S002'])
                self.assertEqual(diags[0]['severity'], 'warning')
                self.assertEqual(diags[0]['identifier'], identifier)
                self.assertIn("Argument out of range for 'color' in solid()",
                              diags[0]['message'])
                self.assertEqual((diags[0]['line'], diags[0]['column']), (2, 14))
        self.assertEqual(solid_color('vec3(1, 2)'), [[0.5, 0.5, 0.5]])
        self.assertEqual(solid_color('vec4(1, 2, 3)'), [[0.5, 0.5, 0.5]])

    def test_malformed_vector_literals_fail_in_the_parser(self):
        cases = {
            'vec3(1,,2)': (2, 16),
            'vec2(1 2)': (2, 16),
            'vec3(1,2': (3, 1),
            'vec4(1,2,3': (3, 1),
            'vec3(,1,2)': (2, 14),
        }
        for literal, (line, col) in cases.items():
            with self.subTest(literal=literal):
                err = parse_error('search synth\nlet a = %s\n' % literal)
                self.assertIn(err.diagnostic['code'], ('P001', 'P002'))
                self.assertEqual((err.line, err.col), (line, col))
                self.assertEqual(err.diagnostic['location'],
                                 {'line': line, 'column': col})

    def test_malformed_literals_are_deterministic(self):
        for literal in ('vec3(1,,2)', 'vec3(1,2', 'vec2(1 2)'):
            with self.subTest(literal=literal):
                seen = set()
                for _ in range(3):
                    err = parse_error('search synth\nlet a = %s\n' % literal)
                    seen.add((err.diagnostic['code'], err.line, err.col, err.message))
                self.assertEqual(len(seen), 1)

    def test_missing_argument_inside_hex_argument_call_fails_at_the_hash(self):
        err = lex_error('search synth\nsolid(color: vec3(1, #12, 3))\n')
        self.assertEqual(err.diagnostic['code'], 'L001')
        self.assertEqual((err.line, err.col), (2, 22))


if __name__ == '__main__':
    unittest.main()
