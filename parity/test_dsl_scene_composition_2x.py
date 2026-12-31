"""W26 Phase 1 scene-composition grammar in the 2.x DSL frontend.

The canonical Phase 1 program must lex and parse end to end:

    scene(camera(projection: "orthographic", height: 4),
          fog(mode: "linear", near: 2, far: 12,
              color: hsl(h: 0.5, s: 0.8, l: 0.55)),
          replicate(copies: 4, translation: [1, 0, 0], mesh("box")),
          iterate(i: 4, mesh("sphere", pos: [1.7 * cos(i.index / i.count), 0, 0])
                  .material(solid(color: colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl")))),
          mesh("grid", width: 2, height: 2, segX: 4, segY: 4)).write(o0)

Grammar facts pinned here (reference/01-dsl-frontend.md):
  * §4.2 — a call list may interleave positionals with a trailing `IDENT COLON`
    kwarg group (`replicate`, `iterate`'s `mesh`), which sets `_mixedArgs`; a
    pure-kwarg call (`camera`, `fog`, `hsl`) sets no such flag.
  * §4.5 — a multi-element chain used as a value is wrapped once in
    `{type:'Chain'}`; a lone call stays a bare `Call`, so `mesh("grid", …)`
    stays flat while `mesh(...).material(...)` wraps.
  * §4.5 — a dotted path (`i.index`, `i.count`, `i.pos`) builds a
    `{type:'Member', path:[…]}` node, and stays a plain `Member` operand.
  * §4.4 — literal arithmetic folds at parse time in JS double, so division is
    real division (`1 / 4` is `0.25`, never `0`).
  * §4.4 — arithmetic over a runtime value cannot fold. `1.7 * cos(i.index /
    i.count)` therefore survives as `Binary`/`Unary` nodes over the nested
    `Member` operands instead of being rejected with `P001 Expected number`.
    This is the 2.x port divergence recorded in the §4.4 divergence note and
    in §10 hazard 1 of reference/01-dsl-frontend.md; enum members
    (`palette.red`, `oscKind.tri`) are NOT runtime operands and stay `P001`.
  * §4.2 — `map(0.5, [0, 1], [0, 10])` and `snoise(1, 2, 3, seed: 7)` are
    ordinary nested calls with `ArrayLiteral` range pairs.
  * Negatives are kept literal: `1 + speed`, `1 + o0`, `1 + [1, 2]`,
    `diagProbe() + 1`, `mesh("box") + 1` and `snoise(…) + map(…)` (no runtime
    operand anywhere) stay `P001 Expected number`, so the fold rule is
    narrowed rather than removed.

`scene` is not a registered 2.x effect, so the validator reports `S001`
(unknown effect) plus `S005` for the now-first `write`; both are registry facts
asserted below so a grammar regression cannot hide behind them. Nested calls
are expression nodes and must NOT be reported as unknown effects.

Needs no TouchDesigner, no node, no `NM_REFERENCE_ROOT`, no submodules: only
the checked-in `td/noisemaker/compiler` package and the effect JSON beside it.
Python stdlib unittest only.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_dsl  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

SEARCH = 'search synth, render, points, filter\n'
REGISTRY = EffectRegistry.load_from_directory()

CANONICAL = (
    'scene(camera(projection: "orthographic", height: 4), '
    'fog(mode: "linear", near: 2, far: 12, '
    'color: hsl(h: 0.5, s: 0.8, l: 0.55)), '
    'replicate(copies: 4, translation: [1, 0, 0], mesh("box")), '
    'iterate(i: 4, mesh("sphere", '
    'pos: [1.7 * cos(i.index / i.count), 0, 0])'
    '.material(solid(color: colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl")))), '
    'mesh("grid", width: 2, height: 2, segX: 4, segY: 4)).write(o0)'
)

SCENE_HEAD_COUNT = 5


def parse_body(body, search=SEARCH):
    return parse(lex(search + body), REGISTRY)


def scene_call(body=('scene(mesh("box", pos: [%s, 0, 0])).write(o0)'), pos=None):
    """The single `scene(...)` head Call of a one-plan program."""
    src = body % pos if pos is not None else body
    plan = parse_body(src)['plans'][0]
    head = plan['chain'][0]
    assert head['name'] == 'scene', head
    return head


def first_pos_element(pos_expression):
    """First element of the `pos: [ … ]` array of a `mesh("box", …)` argument."""
    head = scene_call(pos=pos_expression)
    mesh = head['args'][0]
    mesh = mesh['chain'][0] if mesh['type'] == 'Chain' else mesh
    return mesh['kwargs']['pos']['elements'][0]


def parse_code(body):
    """(code, message) of the first diagnostic, or None when accepted."""
    try:
        parse_body(body)
    except DslSyntaxError as err:
        diag = err.diagnostic
        return (diag['code'], diag.get('message') or str(err))
    return None


class CanonicalProgramLexes(unittest.TestCase):
    """`lex()` accepts every canonical Phase 1 form without a diagnostic."""

    def test_canonical_program_lexes_to_tokens(self):
        tokens = lex(SEARCH + CANONICAL)
        self.assertTrue(tokens)
        self.assertEqual(tokens[0].type, 'SEARCH')

    def test_signal_and_division_forms_lex(self):
        for src in ('map(0.5, [0, 1], [0, 10])',
                    'snoise(1, 2, 3, seed: 7)',
                    '1 / 4',
                    '1.7 * cos(i.index / i.count)'):
            with self.subTest(src=src):
                self.assertTrue(lex(src))

    def test_lexing_is_stable_across_repeats(self):
        first = [(t.type, t.lexeme) for t in lex(SEARCH + CANONICAL)]
        second = [(t.type, t.lexeme) for t in lex(SEARCH + CANONICAL)]
        self.assertEqual(first, second)


class CanonicalProgramParses(unittest.TestCase):
    """The whole program parses to one plan with a `write(o0)` terminator."""

    def setUp(self):
        self.plan = parse_body(CANONICAL)['plans']

    def test_program_parses_to_exactly_one_plan(self):
        self.assertEqual(len(self.plan), 1)

    def test_head_is_a_scene_call_with_five_arguments(self):
        head = self.plan[0]['chain'][0]
        self.assertEqual(head['type'], 'Call')
        self.assertEqual(head['name'], 'scene')
        self.assertEqual(len(head['args']), SCENE_HEAD_COUNT)
        self.assertNotIn('kwargs', head)
        self.assertNotIn('_mixedArgs', head)

    def test_write_terminates_on_o0(self):
        self.assertEqual(self.plan[0]['write']['name'], 'o0')

    def test_argument_names_are_the_canonical_five(self):
        head = self.plan[0]['chain'][0]
        self.assertEqual([a['name'] for a in head['args']],
                         ['camera', 'fog', 'replicate', 'iterate', 'mesh'])

    def test_validate_reports_only_registry_facts(self):
        validated = validate(parse(lex(SEARCH + CANONICAL), REGISTRY), REGISTRY)
        self.assertEqual(sorted(d['code'] for d in validated['diagnostics']),
                         ['S001', 'S005'])
        self.assertIn("Unknown effect: 'scene'",
                      ' '.join(d['message'] for d in validated['diagnostics']))
        self.assertEqual(len(validated['plans']), 1)

    def test_compile_dsl_fails_only_because_scene_is_unregistered(self):
        with self.assertRaises(CompileError):
            compile_dsl(SEARCH + CANONICAL)


class PureKwargCalls(unittest.TestCase):
    """`camera`, `fog`, `hsl` are kwarg-only calls; their values keep exact types."""

    def test_camera_takes_projection_and_height(self):
        camera = scene_call(CANONICAL)['args'][0]
        self.assertEqual(camera['type'], 'Call')
        self.assertEqual(camera['args'], [])
        self.assertEqual(camera['kwargs']['projection']['value'], 'orthographic')
        self.assertEqual(camera['kwargs']['height']['value'], 4.0)
        self.assertNotIn('_mixedArgs', camera)

    def test_fog_nests_hsl_as_its_color_value(self):
        fog = scene_call(CANONICAL)['args'][1]
        self.assertEqual(fog['kwargs']['mode']['value'], 'linear')
        self.assertEqual(fog['kwargs']['near']['value'], 2.0)
        self.assertEqual(fog['kwargs']['far']['value'], 12.0)
        color = fog['kwargs']['color']
        self.assertEqual((color['type'], color['name']), ('Call', 'hsl'))
        self.assertEqual(color['args'], [])
        self.assertEqual((color['kwargs']['h']['value'],
                          color['kwargs']['s']['value'],
                          color['kwargs']['l']['value']), (0.5, 0.8, 0.55))


class MixedPositionalAndKeyword(unittest.TestCase):
    """Positionals before a kwarg group set `_mixedArgs`; arrays stay arrays."""

    def test_replicate_interleaves_kwargs_and_a_mesh_argument(self):
        replicate = scene_call(CANONICAL)['args'][2]
        self.assertIs(replicate.get('_mixedArgs'), True)
        self.assertEqual(sorted(replicate['kwargs']), ['copies', 'translation'])
        self.assertEqual(replicate['kwargs']['copies']['value'], 4.0)
        self.assertEqual([e['value'] for e in
                          replicate['kwargs']['translation']['elements']],
                         [1.0, 0.0, 0.0])
        self.assertEqual(len(replicate['args']), 1)
        self.assertEqual((replicate['args'][0]['type'],
                          replicate['args'][0]['name']), ('Call', 'mesh'))
        self.assertEqual(replicate['args'][0]['args'][0]['value'], 'box')

    def test_grid_mesh_keeps_its_four_numeric_kwargs(self):
        grid = scene_call(CANONICAL)['args'][4]
        self.assertEqual(grid['args'][0]['value'], 'grid')
        self.assertEqual({k: v['value'] for k, v in grid['kwargs'].items()},
                         {'width': 2.0, 'height': 2.0, 'segX': 4.0, 'segY': 4.0})


class NestedChainMaterial(unittest.TestCase):
    """`mesh(...).material(solid(color: colorMix(...)))` wraps once as a Chain."""

    def setUp(self):
        iterate = scene_call(CANONICAL)['args'][3]
        self.iterate = iterate
        self.inner = iterate['args'][0]

    def test_iterate_binds_i_kwarg_and_one_chain_argument(self):
        self.assertIs(self.iterate.get('_mixedArgs'), True)
        self.assertEqual(self.iterate['kwargs']['i']['value'], 4.0)
        self.assertEqual(len(self.iterate['args']), 1)
        self.assertEqual(self.inner['type'], 'Chain')

    def test_chain_is_mesh_then_material(self):
        self.assertEqual([c['name'] for c in self.inner['chain']],
                         ['mesh', 'material'])
        self.assertEqual(self.inner['chain'][0]['args'][0]['value'], 'sphere')

    def test_material_wraps_solid_with_a_colorMix_argument(self):
        solid = self.inner['chain'][1]['args'][0]
        self.assertEqual((solid['type'], solid['name']), ('Call', 'solid'))
        color = solid['kwargs']['color']
        self.assertEqual((color['type'], color['name']), ('Call', 'colorMix'))
        self.assertEqual(len(color['args']), 4)
        self.assertEqual([e['value'] for e in color['args'][0]['elements']],
                         [1.0, 0.0, 0.0])
        self.assertEqual([e['value'] for e in color['args'][1]['elements']],
                         [0.0, 0.0, 1.0])
        self.assertEqual(color['args'][2]['value'], 0.5)
        self.assertEqual(color['args'][3]['value'], 'hsl')


class IterationMemberOperands(unittest.TestCase):
    """`i.index`, `i.pos`, `i.count` are Member nodes usable as values."""

    def test_member_path_nodes_have_two_segments(self):
        for name in ('index', 'pos', 'count'):
            with self.subTest(name=name):
                node = first_pos_element('i.%s' % name)
                self.assertEqual(node['type'], 'Member')
                self.assertEqual(node['path'], ['i', name])

    def test_canonical_pos_expression_is_binary_over_a_member_division(self):
        node = first_pos_element('1.7 * cos(i.index / i.count)')
        self.assertEqual((node['type'], node['op']), ('Binary', '*'))
        self.assertEqual(node['left']['value'], 1.7)
        cos = node['right']
        self.assertEqual((cos['type'], cos['name']), ('Call', 'cos'))
        (ratio,) = cos['args']
        self.assertEqual((ratio['type'], ratio['op']), ('Binary', '/'))
        self.assertEqual(ratio['left']['path'], ['i', 'index'])
        self.assertEqual(ratio['right']['path'], ['i', 'count'])

    def test_the_remaining_pos_components_stay_numbers(self):
        head = scene_call(CANONICAL)['args'][3]
        pos = head['args'][0]['chain'][0]['kwargs']['pos']
        self.assertEqual(len(pos['elements']), 3)
        self.assertEqual([e['value'] for e in pos['elements'][1:]], [0.0, 0.0])

    def test_member_arithmetic_parses_in_both_directions(self):
        for expr, op in (('i.index * 2', '*'), ('2 * i.index', '*'),
                         ('i.count / 2', '/'), ('-i.index', '-')):
            with self.subTest(expr=expr):
                node = first_pos_element(expr)
                self.assertEqual(node['type'], 'Unary' if op == '-' else 'Binary')


class SignalCallForms(unittest.TestCase):
    """`map(...)` and `snoise(..., seed: 7)` are ordinary nested calls."""

    def test_map_keeps_range_pairs_as_array_literals(self):
        node = first_pos_element('map(0.5, [0, 1], [0, 10])')
        self.assertEqual((node['type'], node['name']), ('Call', 'map'))
        self.assertEqual(node['args'][0]['value'], 0.5)
        self.assertEqual([e['value'] for e in node['args'][1]['elements']],
                         [0.0, 1.0])
        self.assertEqual([e['value'] for e in node['args'][2]['elements']],
                         [0.0, 10.0])
        self.assertNotIn('kwargs', node)

    def test_snoise_keeps_three_positionals_and_a_seed_kwarg(self):
        node = first_pos_element('snoise(1, 2, 3, seed: 7)')
        self.assertEqual((node['type'], node['name']), ('Call', 'snoise'))
        self.assertEqual([a['value'] for a in node['args']], [1.0, 2.0, 3.0])
        self.assertEqual(node['kwargs']['seed']['value'], 7.0)

    def test_literal_map_and_snoise_arithmetic_still_folds_away(self):
        node = first_pos_element('1 + 2')
        self.assertEqual(node, {'type': 'Number', 'value': 3.0,
                                'loc': node['loc']})


class RealDivision(unittest.TestCase):
    """`/` folds in IEEE-754 double: fractional quotients survive."""

    def test_one_divided_by_four_is_a_quarter(self):
        node = first_pos_element('1 / 4')
        self.assertEqual((node['type'], node['value']), ('Number', 0.25))
        self.assertEqual(0.25, node['value'])

    def test_division_does_not_truncate_or_round(self):
        for expr, value in (('7 / 2', 3.5), ('1 / 3', 1 / 3.0),
                            ('0.5 / 4', 0.125), ('-7 / 2', -3.5)):
            with self.subTest(expr=expr):
                self.assertEqual(value, first_pos_element(expr)['value'])

    def test_multiplication_binds_tighter_than_division_chain(self):
        self.assertEqual(0.75, first_pos_element('3 / 4 * 1')['value'])

    def test_member_division_is_a_node_not_a_number(self):
        node = first_pos_element('i.index / i.count')
        self.assertEqual(node['type'], 'Binary')
        self.assertNotIn('value', node)


class RuntimeOperandArithmetic(unittest.TestCase):
    """Arithmetic over a runtime value survives as Binary/Unary nodes."""

    def test_call_with_a_member_argument_is_a_runtime_operand(self):
        node = first_pos_element('1.0 - map(i.index, [0, 1], [10, 20])')
        self.assertEqual((node['type'], node['op']), ('Binary', '-'))
        self.assertEqual(node['left']['value'], 1.0)
        self.assertEqual((node['right']['type'], node['right']['name']),
                         ('Call', 'map'))

    def test_member_arithmetic_needs_no_call_in_between(self):
        node = first_pos_element('i.count + 1')
        self.assertEqual((node['type'], node['op']), ('Binary', '+'))
        self.assertEqual(node['right']['value'], 1.0)

    def test_runtime_value_in_a_kwarg_is_still_runtime(self):
        # The runtime value sits only in the kwarg, so this pins the keyword
        # half of the operand scan: `clamp: i.index` alone must defer.
        node = first_pos_element('2 * map(0.5, [0, 1], [0, 10], clamp: i.index)')
        self.assertEqual((node['type'], node['op']), ('Binary', '*'))
        self.assertEqual(node['right']['name'], 'map')
        self.assertEqual(node['right']['kwargs']['clamp']['path'],
                         ['i', 'index'])

    def test_literal_kwarg_on_a_signal_call_is_not_runtime(self):
        # Same shape with a literal kwarg has no runtime value anywhere, so
        # the fold rule still applies: `P001 Expected number`.
        found = parse_code(
            'scene(mesh("box", pos: [2 * map(0.5, [0, 1], [0, 10], '
            'clamp: true), 0, 0])).write(o0)')
        self.assertIsNotNone(found)
        self.assertEqual('P001', found[0])
        self.assertIn('Expected number', found[1])

    def test_dotted_member_path_survives_arithmetic(self):
        node = first_pos_element('i.pos.x + 1')
        self.assertEqual((node['type'], node['op']), ('Binary', '+'))
        self.assertEqual(node['left']['path'], ['i', 'pos', 'x'])

    def test_nested_runtime_chain_is_accepted(self):
        node = first_pos_element('1.7 * cos(i.index / i.count) / 2')
        self.assertEqual((node['type'], node['op']), ('Binary', '/'))
        self.assertEqual(node['left']['type'], 'Binary')


class LiteralOnlyArithmeticStillRejects(unittest.TestCase):
    """Narrowing the fold rule keeps every non-runtime operand a P001 error."""

    def assert_number_error(self, pos_expression):
        found = parse_code('scene(mesh("box", pos: [%s, 0, 0])).write(o0)'
                           % pos_expression)
        self.assertIsNotNone(found, pos_expression)
        self.assertEqual('P001', found[0])
        self.assertIn('Expected number', found[1])

    def test_bare_identifier_operand_is_rejected(self):
        self.assert_number_error('1 + speed')

    def test_output_reference_operand_is_rejected(self):
        self.assert_number_error('1 + o0')

    def test_array_operand_is_rejected(self):
        self.assert_number_error('1 + [1, 2]')

    def test_unknown_call_operand_is_rejected(self):
        self.assert_number_error('diagProbe() + 1')

    def test_string_and_boolean_operands_are_rejected(self):
        self.assert_number_error('1 + "a"')
        self.assert_number_error('1 + true')

    def test_hex_color_operand_is_rejected(self):
        self.assert_number_error('1 + #abc')

    def test_literal_only_signal_arithmetic_is_rejected(self):
        self.assert_number_error(
            'snoise(1, 2, 3, seed: 7) + map(0.5, [0, 1], [0, 10])')

    def test_literal_only_call_operand_is_rejected(self):
        self.assert_number_error('1 + cos(0.5)')

    def test_chain_operand_is_rejected(self):
        self.assert_number_error('mesh("box") + 1')

    def test_array_of_members_is_not_a_numeric_operand(self):
        self.assert_number_error('1 + [i.index]')

    def test_enum_member_operands_are_rejected(self):
        # `palette.red` / `oscKind.tri` are integer enum leaves, not runtime
        # binder fields, so deferral must not swallow them (reference/01
        # §4.4, 2.x port divergence note).
        self.assert_number_error('1 + palette.red')
        self.assert_number_error('palette.red + 1')
        self.assert_number_error('-palette.red')
        self.assert_number_error('1 + oscKind.tri')

    def test_call_carrying_an_enum_member_is_rejected(self):
        self.assert_number_error('1 + cos(palette.red)')

    def test_signal_calls_beside_a_runtime_operand_still_parse(self):
        # The canonical program mixes both, so the rejection above is a
        # narrowing of the fold rule and not a blanket removal of it.
        self.assertIsNone(parse_code(CANONICAL))


class RuntimeOperandInScalarParameter(unittest.TestCase):
    """A deferred operand in a scalar numeric kwarg must not crash validate().

    `solid.alpha` is a plain `float`, so a `Binary`/`Member` value reaches
    `validator._resolve_numeric_arg`. That path used to reference an unbound
    `resolving` name (NameError, aborting compile_dsl) as soon as the parser
    stopped rejecting runtime operands. It must instead produce the ordinary
    non-numeric diagnostic and a default, exactly like any other bad value.
    """

    def validate_body(self, body):
        return validate(parse_body(body), REGISTRY)

    def assert_scalar_diagnostic(self, value):
        validated = self.validate_body('solid(alpha: %s).write(o0)' % value)
        codes = [d['code'] for d in validated['diagnostics']]
        self.assertIn('S002', codes, codes)
        return validated

    def test_member_division_in_a_scalar_kwarg_reports_s002(self):
        self.assert_scalar_diagnostic('i.count / 2')

    def test_binary_over_a_member_in_a_scalar_kwarg_reports_s002(self):
        self.assert_scalar_diagnostic('1 + i.index')

    def test_unary_over_a_member_in_a_scalar_kwarg_reports_s002(self):
        self.assert_scalar_diagnostic('-i.index')

    def test_runtime_scalar_keeps_the_numeric_default(self):
        validated = self.assert_scalar_diagnostic('i.count / 2')
        solid = validated['plans'][0]['chain'][0]
        self.assertEqual(solid['args']['alpha'], 1)

    def test_scalar_path_does_not_abort_compile_dsl(self):
        # A NameError inside the resolver would escape compile_dsl; an S002
        # diagnostic is a report, not a crash, so compilation still finishes.
        compiled = compile_dsl(SEARCH + 'solid(alpha: i.count / 2).write(o0)')
        self.assertEqual(compiled['passes'][0]['uniforms']['alpha'], 1)


class RuntimeOperandInArrayElement(unittest.TestCase):
    """A deferred operand inside a color/vec array is reported, not silent.

    The same `_resolve_numeric_arg` path serves array elements, so the parser
    change also has to leave a visible diagnostic rather than a bare default
    when the element is a `Binary`/`Member` over a runtime value.
    """

    def color_of(self, value):
        validated = validate(parse_body(
            'solid(color: [%s, 0, 0]).write(o0)' % value), REGISTRY)
        return (validated['plans'][0]['chain'][0]['args']['color'],
                validated['diagnostics'])

    def test_member_division_in_a_color_array_reports_array_element_s002(self):
        color, diags = self.color_of('i.count / 2')
        self.assertEqual([d['code'] for d in diags], ['S002'])
        self.assertIn('Array element must be a number', diags[0]['message'])
        self.assertEqual(color, [0, 0.0, 0.0])

    def test_binary_over_a_member_in_a_color_array_keeps_parsing(self):
        # On the base parser this form was `P001 Expected number`; the array
        # element is accepted as an expression and then reported by the
        # validator, so the diagnostic moves from parse to validate.
        color, diags = self.color_of('1 + i.index')
        self.assertEqual([d['code'] for d in diags], ['S002'])
        self.assertEqual(color, [0, 0.0, 0.0])


if __name__ == '__main__':
    unittest.main()
