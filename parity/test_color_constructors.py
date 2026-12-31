"""GAP-051 issue 45: positional vec3/vec4 constructors for color parameters (2.x).

`solid(color: vec3(1, 0, 0))` used to fall through `_resolve_color_arg` to the
parameter default (grey) because the old path only accepted `vec4(...)` when the
parameter's own default happened to be four components. A positional vec3 or
vec4 of matching arity is now a color value regardless of default length.

Component handling follows the reference (validator.js:2820-2844): each
non-number component (including `true`) contributes 0 and pushes its own S002;
only a non-finite NUMBER invalidates the whole color, which then falls back to
the parameter default with a single S002. Wrong arity keeps the old fallback.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402


def _uniforms(graph, effect_key):
    return [p['uniforms'].get('color') for p in graph['passes'] if p['effectKey'] == effect_key]


class ColorConstructorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def test_solid_keyword_vec3_ignores_three_component_default(self):
        src = 'search synth, render\nsolid(color: vec3(1, 0, 0)).write(o0)\nrender(o0)\n'
        self.assertEqual(_uniforms(compile_graph(src, self.registry), 'synth.solid'), [[1, 0, 0]])

    def test_solid_keyword_vec4_on_three_component_default(self):
        src = 'search synth, render\nsolid(color: vec4(0, 1, 0, 0.5)).write(o0)\nrender(o0)\n'
        self.assertEqual(_uniforms(compile_graph(src, self.registry), 'synth.solid'),
                         [[0, 1, 0, 0.5]])

    def test_solid_positional_vec3(self):
        src = 'search synth, render\nsolid(vec3(0, 0, 1)).write(o0)\nrender(o0)\n'
        self.assertEqual(_uniforms(compile_graph(src, self.registry), 'synth.solid'), [[0, 0, 1]])

    def test_solid_positional_vec4(self):
        src = 'search synth, render\nsolid(vec4(0.25, 0.5, 0.75, 1)).write(o0)\nrender(o0)\n'
        self.assertEqual(_uniforms(compile_graph(src, self.registry), 'synth.solid'),
                         [[0.25, 0.5, 0.75, 1]])

    def test_solid_let_bound_vec3(self):
        src = ('search synth, render\n'
               'let red = vec3(1, 0, 0)\n'
               'solid(color: red).write(o0)\n'
               'render(o0)\n')
        self.assertEqual(_uniforms(compile_graph(src, self.registry), 'synth.solid'), [[1, 0, 0]])

    def test_text_color_accepts_vec3_and_vec4_hex_default(self):
        # filter.text's color default is '#ffffff', i.e. not a length-4 list.
        for expr, expected in (('vec3(1, 0, 0)', [1, 0, 0]),
                               ('vec4(1, 0, 0, 1)', [1, 0, 0, 1])):
            with self.subTest(expr=expr):
                src = ('search synth, filter, render\n'
                       f'solid().text(color: {expr}).write(o0)\n'
                       'render(o0)\n')
                self.assertEqual(_uniforms(compile_graph(src, self.registry), 'filter.text'),
                                 [expected])

    def test_non_number_component_becomes_zero_with_own_s002(self):
        # Each non-number (including `true`) contributes 0 plus one S002; the
        # valid components keep their values.
        from noisemaker.compiler.lang.lexer import lex
        from noisemaker.compiler.lang.parser import parse
        from noisemaker.compiler.lang.validator import validate

        for expr, expected, count in (
            ('vec3(nope, 0, 0)', [0, 0, 0], 1),
            ('vec3(1, nope, 0.25)', [1, 0, 0.25], 1),
            ('vec3(nope, nope, 0.25)', [0, 0, 0.25], 2),
            ('vec4(1, 2, 3, nope)', [1, 2, 3, 0], 1),
            ('vec3(true, 0, 0)', [0, 0, 0], 1),
            ('vec3(1, false, 0.25)', [1, 0, 0.25], 1),
        ):
            with self.subTest(expr=expr):
                src = ('search synth, render\n'
                       f'solid(color: {expr}).write(o0)\n'
                       'render(o0)\n')
                out = validate(parse(lex(src), self.registry), self.registry)
                self.assertEqual([d['code'] for d in out['diagnostics']], ['S002'] * count)
                self.assertEqual(_uniforms(compile_graph(src, self.registry), 'synth.solid'),
                                 [expected])

    def test_non_finite_number_defaults_whole_color(self):
        # A non-finite NUMBER invalidates the whole color: grey default, one S002.
        from noisemaker.compiler.lang.lexer import lex
        from noisemaker.compiler.lang.parser import parse
        from noisemaker.compiler.lang.validator import validate

        for expr in ('vec3(1, 1/0, 0.25)', 'vec3(1, 0/0, 0.25)', 'vec4(1, 2, -1/0, 0)'):
            with self.subTest(expr=expr):
                src = ('search synth, render\n'
                       f'solid(color: {expr}).write(o0)\n'
                       'render(o0)\n')
                out = validate(parse(lex(src), self.registry), self.registry)
                self.assertEqual([d['code'] for d in out['diagnostics']], ['S002'])
                self.assertEqual(out['plans'][0]['chain'][0]['args']['color'], [0.5, 0.5, 0.5])
                self.assertEqual(_uniforms(compile_graph(src, self.registry), 'synth.solid'),
                                 [[0.5, 0.5, 0.5]])

    def test_color_arg_vec4_takes_precedence_over_four_component_default(self):
        # zone0_bounds is a color parameter whose default has four components.
        # The old _compile_args branch took it as a vec4() before the color
        # resolver ran, so a non-finite component kept NaN; the reference
        # resolves it through the color path: [0, 0, 1, 1] plus one S002.
        from noisemaker.compiler.lang.lexer import lex
        from noisemaker.compiler.lang.parser import parse
        from noisemaker.compiler.lang.validator import validate

        src = ('search synth, render\n'
               'solid().remap(zone0_bounds: vec4(1, 0 / 0, 0, 1)).write(o0)\n'
               'render(o0)\n')
        out = validate(parse(lex(src), self.registry), self.registry)
        self.assertEqual([d['code'] for d in out['diagnostics']], ['S002'])
        self.assertEqual(out['diagnostics'][0]['message'],
                         "Argument out of range for 'zone0_bounds' in remap() "
                         "(got NaN, requires a finite number)")
        graph = compile_graph(src, self.registry)
        self.assertEqual([p['uniforms']['zone0_bounds'] for p in graph['passes']
                          if p['effectKey'] == 'synth.remap'], [[0, 0, 1, 1]])

    def test_let_bound_non_finite_component_reports_null(self):
        # A `let` bound to 1 / 0 keeps no value on its Number node, so the
        # component is non-finite: whole color defaults and the engine's text
        # reads "(got null, requires a finite number)".
        from noisemaker.compiler.lang.lexer import lex
        from noisemaker.compiler.lang.parser import parse
        from noisemaker.compiler.lang.validator import validate

        src = ('search synth, render\n'
               'let k = 1 / 0\n'
               'solid(color: vec3(k, 0, 0)).write(o0)\n'
               'render(o0)\n')
        out = validate(parse(lex(src), self.registry), self.registry)
        self.assertEqual([d['code'] for d in out['diagnostics']], ['S002'])
        self.assertEqual(out['diagnostics'][0]['message'],
                         "Argument out of range for 'color' in solid() "
                         "(got null, requires a finite number)")
        self.assertEqual(out['plans'][0]['chain'][0]['args']['color'], [0.5, 0.5, 0.5])
        self.assertEqual(_uniforms(compile_graph(src, self.registry), 'synth.solid'),
                         [[0.5, 0.5, 0.5]])

    def test_wrong_arity_keeps_default_fallback(self):
        from noisemaker.compiler.lang.lexer import lex
        from noisemaker.compiler.lang.parser import parse
        from noisemaker.compiler.lang.validator import validate

        for expr in ('vec3(1, 0)', 'vec3(1, 0, 0, 0)', 'vec4(1, 0, 0)',
                     'vec4(1, 2, 3, 4, 5)', 'vec3()', 'vec4()'):
            with self.subTest(expr=expr):
                src = f'search synth\nsolid(color: {expr}).write(o0)\nrender(o0)\n'
                out = validate(parse(lex(src), self.registry), self.registry)
                self.assertEqual([(d['code'], d['severity']) for d in out['diagnostics']],
                                 [('S002', 'warning')])
                self.assertIn("Argument out of range for 'color' in solid()",
                              out['diagnostics'][0]['message'])
                self.assertEqual(out['plans'][0]['chain'][0]['args']['color'], [0.5, 0.5, 0.5])
                graph = compile_graph(src, self.registry)
                self.assertEqual(_uniforms(graph, 'synth.solid'), [[0.5, 0.5, 0.5]])


    def test_four_component_color_accepts_short_vec3_constructor(self):
        # remap()'s zone0_bounds is a four-component color. A matching-arity
        # check would reject the three-component form; the constructor
        # normalizes it to the components written and adds no diagnostic.
        src = ('search synth, filter, render\n'
               'solid().remap(zone0_bounds: vec3(1, 0.5, 0.25)).write(o0)\n'
               'render(o0)\n')
        from noisemaker.compiler.lang.lexer import lex
        from noisemaker.compiler.lang.parser import parse
        from noisemaker.compiler.lang.validator import validate

        out = validate(parse(lex(src), self.registry), self.registry)
        self.assertEqual(out['diagnostics'], [])
        graph = compile_graph(src, self.registry)
        self.assertEqual([p['uniforms']['zone0_bounds'] for p in graph['passes']
                          if p['effectKey'] == 'synth.remap'], [[1.0, 0.5, 0.25]])

    def test_non_finite_component_in_four_component_color_defaults_whole_argument(self):
        src = ('search synth, filter, render\n'
               'solid().remap(zone0_bounds: vec4(1, 0 / 0, 0.25, 1)).write(o0)\n'
               'render(o0)\n')
        from noisemaker.compiler.lang.lexer import lex
        from noisemaker.compiler.lang.parser import parse
        from noisemaker.compiler.lang.validator import validate

        out = validate(parse(lex(src), self.registry), self.registry)
        self.assertEqual([d['code'] for d in out['diagnostics']], ['S002'])
        self.assertEqual(out['diagnostics'][0]['message'],
                         "Argument out of range for 'zone0_bounds' in remap() "
                         "(got NaN, requires a finite number)")
        graph = compile_graph(src, self.registry)
        self.assertEqual([p['uniforms']['zone0_bounds'] for p in graph['passes']
                          if p['effectKey'] == 'synth.remap'], [[0, 0, 1, 1]])

    def test_array_literal_color_rejects_non_finite_element_with_single_s002(self):
        # An array literal for a color takes the array path: one non-finite
        # element names the value once and the parameter's own default replaces
        # the whole array (no per-component "got 0" noise).
        src = 'search synth, render\nsolid(color: [1, 0 / 0, 0]).write(o0)\nrender(o0)\n'
        from noisemaker.compiler.lang.lexer import lex
        from noisemaker.compiler.lang.parser import parse
        from noisemaker.compiler.lang.validator import validate

        out = validate(parse(lex(src), self.registry), self.registry)
        self.assertEqual([d['code'] for d in out['diagnostics']], ['S002'])
        self.assertEqual(out['diagnostics'][0]['message'],
                         "Argument out of range for 'color' in solid() "
                         "(got NaN, requires a finite number)")
        self.assertEqual(_uniforms(compile_graph(src, self.registry), 'synth.solid'),
                         [[0.5, 0.5, 0.5]])

    def test_array_literal_color_non_number_element_becomes_zero(self):
        src = 'search synth, render\nsolid(color: [1, "x", 0]).write(o0)\nrender(o0)\n'
        from noisemaker.compiler.lang.lexer import lex
        from noisemaker.compiler.lang.parser import parse
        from noisemaker.compiler.lang.validator import validate

        out = validate(parse(lex(src), self.registry), self.registry)
        self.assertEqual([d['code'] for d in out['diagnostics']], ['S002'])
        self.assertEqual(out['diagnostics'][0]['message'],
                         "Array element must be a number for 'color' in solid()")
        self.assertEqual(_uniforms(compile_graph(src, self.registry), 'synth.solid'),
                         [[1.0, 0, 0.0]])

    def test_hex_constructor_inside_vec3_is_a_non_number_component(self):
        # A HEX literal parses to a Color, not a Number, so as a vec3 component
        # it is a non-number: it contributes 0 with its own S002 instead of
        # contributing a packed hex value.
        src = 'search synth, render\nsolid(color: vec3(#ff0000, 0, 0)).write(o0)\nrender(o0)\n'
        from noisemaker.compiler.lang.lexer import lex
        from noisemaker.compiler.lang.parser import parse
        from noisemaker.compiler.lang.validator import validate

        out = validate(parse(lex(src), self.registry), self.registry)
        self.assertEqual([d['code'] for d in out['diagnostics']], ['S002'])
        self.assertIn("Argument out of range for 'color' in solid()",
                      out['diagnostics'][0]['message'])
        self.assertEqual(_uniforms(compile_graph(src, self.registry), 'synth.solid'),
                         [[0, 0.0, 0.0]])


if __name__ == '__main__':
    unittest.main()
