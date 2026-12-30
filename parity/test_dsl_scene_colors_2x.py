"""W26 verification: hsl()/colorMix() color expressions inside scene(...).

Lexing/parsing only (no rendering). The canonical W26 forms

    scene(hsl(h: 0.5, s: 0.8, l: 0.55))
    scene(colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl"))

must lex and parse the same whether written tight, padded with spaces/tabs,
or wrapped across lines, and the color-space string ("linear"/"srgb"/"hsl")
must arrive as a raw `String` node (reference/01-dsl-frontend.md §1.4/§4.5:
strings are never unescaped, and a single call used as a value is a bare
`Call`, not a `Chain`).

`scene` has no 2.x effect JSON in this checkout, so the validator reports
S001 on the head (and S005 on the now-first `write`) — parity/
test_dsl_scene_phase2_2x.py pins the same registry fact. The nested color
calls are expression nodes and must never be reported as unknown effects.

Python stdlib unittest only: no TouchDesigner, no node, no browser.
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
from noisemaker.compiler.lang.validator import validate  # noqa: E402

SEARCH = 'search synth\n'

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def parse_body(body):
    return parse(lex(SEARCH + body + '\n'), registry())


def head(body):
    """The first (only) chain head of a one-statement program."""
    plan = parse_body(body)['plans'][0]
    assert len(plan['chain']) in (1, 2), plan['chain']
    assert plan['chain'][0]['name'] == 'scene', plan['chain']
    return plan['chain'][0]


def color_arg(body, index=0):
    return head(body)['args'][index]


def kwarg_values(call):
    """(name, value) pairs of a call's kwargs, sorted by name — loc-free."""
    return sorted((k, v['value']) for k, v in call['kwargs'].items())


def array_values(node):
    return [e['value'] for e in node['elements']]


def sig(node):
    """Structure-only signature: drops `loc` so spacing variants compare."""
    out = dict((k, v) for k, v in node.items() if k != 'loc')
    for key in ('args', 'elements'):
        if isinstance(out.get(key), list):
            out[key] = [sig(x) for x in out[key]]
    if isinstance(out.get('kwargs'), dict):
        out['kwargs'] = dict((k, sig(v)) for k, v in out['kwargs'].items())
    return out


class HslCallTest(unittest.TestCase):

    def test_canonical_hsl_kwargs(self):
        hsl = color_arg('scene(hsl(h: 0.5, s: 0.8, l: 0.55))')
        self.assertEqual('Call', hsl['type'])
        self.assertEqual('hsl', hsl['name'])
        self.assertEqual([('h', 0.5), ('l', 0.55), ('s', 0.8)], kwarg_values(hsl))
        # h/s/l are plain IDENT kwarg heads, parsed as numbers, not strings.
        self.assertEqual('Number', hsl['kwargs']['h']['type'])
        self.assertEqual([], hsl['args'])
        self.assertEqual({'line': 2, 'col': 7}, hsl['loc'])

    def test_hsl_spacing_variants_are_structurally_equivalent(self):
        variants = [
            'scene(hsl(h: 0.5, s: 0.8, l: 0.55))',
            'scene(hsl(h:0.5,s:0.8,l:0.55))',
            'scene(hsl(h : 0.5, s : 0.8, l : 0.55))',
            'scene(hsl(h:\t0.5,\ts:\t0.8,\tl:\t0.55))',
            'scene(hsl(h: 0.5,  s: 0.8,  l: 0.55))',
            'scene(hsl (h: 0.5, s: 0.8, l: 0.55))',
            'scene(hsl(h: .5, s: .8, l: .55))',
        ]
        baseline = sig(color_arg(variants[0]))
        for body in variants[1:]:
            with self.subTest(body=body):
                self.assertEqual(baseline, sig(color_arg(body)))

    def test_hsl_wrapped_across_lines(self):
        body = ('scene(hsl(h: 0.5,\n'
                '          s: 0.8,\n'
                '          l: 0.55))')
        hsl = color_arg(body)
        self.assertEqual('hsl', hsl['name'])
        self.assertEqual([('h', 0.5), ('l', 0.55), ('s', 0.8)], kwarg_values(hsl))
        self.assertEqual({'line': 2, 'col': 7}, hsl['loc'])
        self.assertEqual(4, hsl['kwargs']['l']['loc']['line'])

    def test_hsl_negative_and_out_of_gamut_numbers_are_kept(self):
        hsl = color_arg('scene(hsl(h: -0.5, s: 1.5, l: 2))')
        self.assertEqual([('h', -0.5), ('l', 2.0), ('s', 1.5)], kwarg_values(hsl))

    def test_hsl_exponent_and_integer_numbers(self):
        hsl = color_arg('scene(hsl(h: 1e0, s: 1, l: 0))')
        self.assertEqual([('h', 1.0), ('l', 0.0), ('s', 1.0)], kwarg_values(hsl))


class ColorMixCallTest(unittest.TestCase):

    def test_canonical_color_mix(self):
        mix = color_arg('scene(colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl"))')
        self.assertEqual('Call', mix['type'])
        self.assertEqual('colorMix', mix['name'])
        self.assertEqual([], mix['args'][0:0] and [])
        self.assertEqual('ArrayLiteral', mix['args'][0]['type'])
        self.assertEqual([1.0, 0.0, 0.0], array_values(mix['args'][0]))
        self.assertEqual('ArrayLiteral', mix['args'][1]['type'])
        self.assertEqual([0.0, 0.0, 1.0], array_values(mix['args'][1]))
        self.assertEqual('Number', mix['args'][2]['type'])
        self.assertEqual(0.5, mix['args'][2]['value'])
        # The trailing color space is a raw, un-unescaped String node.
        self.assertEqual({'type': 'String', 'value': 'hsl'}, mix['args'][3])
        self.assertEqual({}, mix.get('kwargs') or {})

    def test_all_three_color_spaces(self):
        for space in ('linear', 'srgb', 'hsl'):
            with self.subTest(space=space):
                mix = color_arg('scene(colorMix([1, 0, 0], [0, 0, 1], 0.5, "%s"))' % space)
                self.assertEqual({'type': 'String', 'value': space}, mix['args'][3])

    def test_single_and_double_quotes_agree(self):
        single = color_arg("scene(colorMix([1, 0, 0], [0, 0, 1], 0.5, 'hsl'))")
        double = color_arg('scene(colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl"))')
        self.assertEqual(sig(single), sig(double))

    def test_color_mix_tight_and_wrapped_keep_arg_order(self):
        tight = color_arg('scene(colorMix([1,0,0],[0,0,1],.5,"hsl"))')
        wrapped = color_arg('scene(colorMix([1, 0, 0],\n'
                            '               [0, 0, 1],\n'
                            '               0.5, "hsl"))')
        self.assertEqual([1.0, 0.0, 0.0], array_values(tight['args'][0]))
        self.assertEqual(0.5, tight['args'][2]['value'])
        self.assertEqual('hsl', tight['args'][3]['value'])
        self.assertEqual('hsl', wrapped['args'][3]['value'])
        self.assertEqual(4, wrapped['args'][2]['loc']['line'])

    def test_nested_color_mix(self):
        mix = color_arg('scene(colorMix(colorMix([1,0,0],[0,0,0],0.5,"srgb"), [0,0,1], 1, "linear"))')
        self.assertEqual('colorMix', mix['args'][0]['name'])
        self.assertEqual('srgb', mix['args'][0]['args'][3]['value'])
        self.assertEqual('linear', mix['args'][3]['value'])

    def test_hex_color_literals_are_accepted_as_inputs(self):
        mix = color_arg('scene(colorMix(#ff0000, #0000ff, 0.5, "hsl"))')
        self.assertEqual('Color', mix['args'][0]['type'])
        self.assertEqual('Color', mix['args'][1]['type'])
        self.assertEqual('hsl', mix['args'][3]['value'])

    def test_unquoted_ident_is_not_coerced_to_a_space_string(self):
        mix = color_arg('scene(colorMix([1, 0, 0], [0, 0, 1], 0.5, hsl))')
        self.assertEqual('Ident', mix['args'][3]['type'])
        self.assertNotIn('value', mix['args'][3])

    def test_string_payload_is_kept_raw(self):
        mix = color_arg('scene(colorMix([1, 0, 0], [0, 0, 1], 0.5, "h sl"))')
        self.assertEqual('h sl', mix['args'][3]['value'])


class SceneIntegrationTest(unittest.TestCase):

    def test_all_color_forms_in_one_scene_call(self):
        call = head('scene(hsl(h: 0.5, s: 0.8, l: 0.55), '
                    'colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl"), '
                    'bg: colorMix(#ff0000, #0000ff, 0.5, "linear"))')
        self.assertEqual('hsl', call['args'][0]['name'])
        self.assertEqual('colorMix', call['args'][1]['name'])
        self.assertEqual('colorMix', call['kwargs']['bg']['name'])
        self.assertEqual('linear', call['kwargs']['bg']['args'][3]['value'])

    def test_scene_chain_write_target(self):
        plan = parse_body('scene(hsl(h: 0.5, s: 0.8, l: 0.55)).write(o0)')['plans'][0]
        self.assertEqual(2, len(plan['chain']))
        self.assertEqual('Write', plan['chain'][1]['type'])
        self.assertEqual({'type': 'OutputRef', 'name': 'o0'}, plan['write'])

    def test_validator_leaves_nested_color_calls_alone(self):
        body = ('scene(hsl(h: 0.5, s: 0.8, l: 0.55), '
                'colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl")).write(o0)')
        graph = parse_body(body)
        report = validate(graph, registry())
        codes = [(d['code'], d.get('identifier')) for d in report['diagnostics']]
        # Registry facts in this checkout: no `scene` effect JSON -> S001 on the
        # head, and the now-first `write` loses its input -> S005. Colour
        # expressions are values, so nothing may be reported for them.
        self.assertEqual([('S001', 'scene'), ('S005', '[Write]')], codes)
        identifiers = [ident for _, ident in codes]
        self.assertNotIn('hsl', identifiers)
        self.assertNotIn('colorMix', identifiers)
        # The unknown head empties the validated chain, so re-read the AST to
        # prove the color space survived the round trip untouched.
        scene = graph['plans'][0]['chain'][0]
        self.assertEqual(['hsl', 'colorMix'], [a['name'] for a in scene['args']])
        self.assertEqual({'type': 'String', 'value': 'hsl'}, scene['args'][1]['args'][3])


class MalformedColorExpressionTest(unittest.TestCase):

    def assert_syntax_error(self, body, code=None):
        with self.assertRaises(DslSyntaxError) as caught:
            parse_body(body)
        if code is not None:
            self.assertEqual(code, caught.exception.diagnostic.get('code'))
        return caught.exception

    def test_hsl_missing_colon(self):
        self.assert_syntax_error('scene(hsl(h 0.5))')

    def test_hsl_unterminated_kwarg_list(self):
        self.assert_syntax_error('scene(hsl(h: 0.5, s: 0.8')

    def test_hsl_unclosed_argument_list(self):
        err = self.assert_syntax_error('scene(hsl(h: 0.5, s: 0.8, l: 0.55)')
        self.assertIn("Expect ')'", err.message)

    def test_color_mix_missing_comma_between_arrays(self):
        self.assert_syntax_error('scene(colorMix([1, 0, 0] [0, 0, 1]))')

    def test_color_mix_missing_close_paren(self):
        self.assert_syntax_error('scene(colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl"')

    def test_mixed_positional_and_kwarg_arguments_are_flagged(self):
        # `_mixedArgs` is the parser's marker for `Call(pos, kw: v)`; it must be
        # set so the validator can reject the hybrid rather than guess.
        hsl = color_arg('scene(hsl(0.5, s: 0.8))')
        self.assertTrue(hsl.get('_mixedArgs'))
        self.assertEqual(1, len(hsl['args']))
        self.assertEqual(0.8, hsl['kwargs']['s']['value'])

    def test_trailing_comma_allowed_in_color_mix(self):
        mix = color_arg('scene(colorMix([1, 0, 0],))')
        self.assertEqual(1, len(mix['args']))

    def test_comment_between_call_head_and_paren_is_rejected(self):
        # Grammar fact (§3): `Call ::= IDENT '(' ...`, no comment slot there.
        self.assert_syntax_error('scene(hsl/**/(h: 0.5))', 'P002')

    def test_postfix_dot_on_a_nested_color_call_is_rejected(self):
        self.assert_syntax_error('scene(colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl").foo)')


class LineTerminatorAndFoldingTest(unittest.TestCase):
    """CRLF/lone-CR line breaks and numeric folding around the color args."""

    def test_color_args_survive_crlf_and_lone_cr(self):
        # §1.2: `\r` is plain whitespace (col++), only `\n` starts a new line.
        for eol, line in (('\r\n', 3), ('\r', 2)):
            with self.subTest(eol=repr(eol)):
                hsl = color_arg('scene(hsl(h: 0.5,' + eol + ' s: 0.8, l: 0.55))')
                self.assertEqual([('h', 0.5), ('l', 0.55), ('s', 0.8)], kwarg_values(hsl))
                self.assertEqual(line, hsl['kwargs']['s']['loc']['line'])
                mix = color_arg('scene(colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl"))' + eol)
                self.assertEqual('hsl', mix['args'][3]['value'])

    def test_constant_amount_expression_is_folded(self):
        # Additive/Multiplicative fold literal-only math at parse time (§3).
        for expr in ('1 - 0.5', '0.25 * 2', '(0.5)'):
            with self.subTest(expr=expr):
                mix = color_arg('scene(colorMix([1, 0, 0], [0, 0, 1], %s, "hsl"))' % expr)
                self.assertEqual(0.5, mix['args'][2]['value'])
                self.assertEqual('hsl', mix['args'][3]['value'])

    def test_unterminated_color_space_string_is_lex_error(self):
        err = self.assert_error('scene(colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl))')
        self.assertEqual('L002', err.diagnostic.get('code'))
        self.assertIn('Unterminated string', err.message)

    def assert_error(self, body):
        with self.assertRaises(DslSyntaxError) as caught:
            parse_body(body)
        return caught.exception


if __name__ == '__main__':
    unittest.main()
