"""Choice names shadow same-named lets: a parameter's own choice wins.

The reference engine resolves an identifier that names one of the parameter's
choices to that choice, even when a `let` of the same name is in scope. A bare
`repeat` in `scroll(wrap: repeat)` selects the effect's `repeat` choice (1), not
the value of `let repeat = 0`. Identifiers that are not choices of the parameter
they are bound to still resolve through the surrounding lets.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402


def _param(op_name, param_name, registry):
    spec = registry.get_op(op_name)
    assert spec is not None, op_name
    return next(d for d in spec.args if d.name == param_name)


class TestChoiceShadow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def _uniform(self, graph, func, key):
        for p in graph['passes']:
            if p.get('func') == func:
                return p['uniforms'][key]
        self.fail('no %s pass in %r' % (func, [p.get('func') for p in graph['passes']]))

    def test_scroll_wrap_choice_beats_same_named_let(self):
        d = _param('filter.scroll', 'wrap', self.registry)
        name = None
        for key in sorted(d.choices):
            if not key.endswith(':'):
                name = key
                break
        self.assertIsNotNone(name, 'filter.scroll.wrap has no choices')
        choice_value = d.choices[name]
        let_value = choice_value + 1
        if d.has_max and let_value > d.max:
            let_value = choice_value - 1
        src = (
            'search synth, filter\n'
            'let %s = %d\n'
            'solid().scroll(wrap: %s).write(o0)\n'
            'render(o0)\n' % (name, let_value, name)
        )
        graph = compile_graph(src, self.registry)
        self.assertEqual(self._uniform(graph, 'scroll', 'wrap'), choice_value)

    def test_text_font_and_justify_choices_beat_same_named_lets(self):
        for param_name, uniform_key in (('font', 'font'), ('justify', 'justify')):
            with self.subTest(param=param_name):
                d = _param('filter.text', param_name, self.registry)
                name = sorted(k for k in d.choices if not k.endswith(':'))[0]
                choice_value = d.choices[name]
                src = (
                    'search synth, filter\n'
                    'let %s = "__let_shadow__"\n'
                    'solid().text(text: "hi", %s: %s).write(o0)\n'
                    'render(o0)\n' % (name, param_name, name)
                )
                graph = compile_graph(src, self.registry)
                self.assertEqual(self._uniform(graph, 'text', uniform_key), choice_value)

    def test_non_choice_ident_still_reads_the_let_in_a_mixed_call(self):
        d = _param('filter.scroll', 'wrap', self.registry)
        name = sorted(k for k in d.choices if not k.endswith(':'))[0]
        src = (
            'search synth, filter\n'
            'let %s = 0\n'
            'let x = 0.25\n'
            'solid().scroll(x: x, wrap: %s).write(o0)\n'
            'render(o0)\n' % (name, name)
        )
        graph = compile_graph(src, self.registry)
        self.assertEqual(self._uniform(graph, 'scroll', 'x'), 0.25)
        self.assertEqual(self._uniform(graph, 'scroll', 'wrap'), d.choices[name])

    def test_let_of_a_non_choice_name_still_resolves_in_choice_parameter(self):
        d = _param('filter.scroll', 'wrap', self.registry)
        self.assertNotIn('w', d.choices)
        src = (
            'search synth, filter\n'
            'let w = 1\n'
            'solid().scroll(wrap: w).write(o0)\n'
            'render(o0)\n'
        )
        graph = compile_graph(src, self.registry)
        self.assertEqual(self._uniform(graph, 'scroll', 'wrap'), 1)

    def test_mixed_call_held_in_a_let_keeps_the_choice(self):
        # A keyword fills the first parameter, so the positional lands on `font`:
        # binding must follow the mixed rule, not the parameter index.
        src = (
            'search synth, filter\n'
            'let serif = "__let_shadow__"\n'
            'let s = text(text: "hi", serif)\n'
            'solid().s().write(o0)\n'
            'render(o0)\n'
        )
        graph = compile_graph(src, self.registry)
        self.assertEqual(self._uniform(graph, 'text', 'font'), 'serif')

    def test_mixed_call_substitutes_a_non_choice_positional(self):
        src = (
            'search synth, filter\n'
            'let repeat = 0\n'
            'let v = 0.25\n'
            'solid().scroll(v, wrap: repeat).write(o0)\n'
            'render(o0)\n'
        )
        graph = compile_graph(src, self.registry)
        self.assertEqual(self._uniform(graph, 'scroll', 'x'), 0.25)
        self.assertEqual(self._uniform(graph, 'scroll', 'wrap'), 1)

    def test_choice_name_does_not_shadow_outside_choice_parameters(self):
        # `repeat` is a scroll wrap choice, but `x` takes a number, so the same
        # name still reads the let there. One call, both meanings: 2 is the
        # clamp choice, so a leaked choice value could not pass for the let.
        src = (
            'search synth, filter\n'
            'let repeat = 2\n'
            'solid().scroll(x: repeat, wrap: repeat).write(o0)\n'
            'render(o0)\n'
        )
        graph = compile_graph(src, self.registry)
        self.assertEqual(self._uniform(graph, 'scroll', 'x'), 2)
        self.assertEqual(self._uniform(graph, 'scroll', 'wrap'), 1)

    def test_choice_name_in_a_non_choice_only_call_reads_the_let(self):
        # solid() has no `repeat` choice at all; the let must still apply.
        src = (
            'search synth, filter\n'
            'let alpha = 0.25\n'
            'solid(alpha: alpha).write(o0)\n'
            'render(o0)\n'
        )
        graph = compile_graph(src, self.registry)
        self.assertEqual(self._uniform(graph, 'solid', 'alpha'), 0.25)

    def test_saved_call_used_under_another_let_reads_the_let_not_a_choice(self):
        # `q` was saved as a scroll call, but the engine marks only a call
        # written with the effect's own name: `q(wrap: repeat)` is not a
        # scroll call site, so `repeat` reads the let (0), not the choice (1).
        src = (
            'search synth, filter\n'
            'let repeat = 0\n'
            'let q = scroll(0.5)\n'
            'let z = q(wrap: repeat)\n'
            'noise().z().write(o0)\n'
            'render(o0)\n'
        )
        graph = compile_graph(src, self.registry)
        self.assertEqual(self._uniform(graph, 'scroll', 'wrap'), 0)
        self.assertEqual(self._uniform(graph, 'scroll', 'x'), 0.5)

    def test_alias_of_an_effect_binds_mixed_arguments_like_the_effect(self):
        # `let q = scroll` keeps scroll's own mixed flag, so the positionals
        # after the `y:` keyword continue at the next unfilled parameter
        # (speedX), and `repeat` still selects scroll's wrap choice where
        # that parameter reaches it -- the let only feeds the number slots.
        src = (
            'search synth, filter\n'
            'let repeat = 0\n'
            'let q = scroll\n'
            'noise().q(y: 1, 1, 1, repeat).write(o0)\n'
            'render(o0)\n'
        )
        graph = compile_graph(src, self.registry)
        self.assertEqual(self._uniform(graph, 'scroll', 'x'), 1)
        self.assertEqual(self._uniform(graph, 'scroll', 'speedX'), 1)
        self.assertEqual(self._uniform(graph, 'scroll', 'speedY'), 0)

    def test_undefined_name_in_choice_parameter_stays_a_diagnostic(self):
        src = (
            'search synth, filter\n'
            'solid().scroll(wrap: __no_such_choice__).write(o0)\n'
            'render(o0)\n'
        )
        with self.assertRaises(CompileError) as ctx:
            compile_graph(src, self.registry)
        codes = [d.get('code') for d in (ctx.exception.diagnostics or [])]
        self.assertIn('S003', codes)

    def test_choice_name_used_before_its_let_is_declared_is_not_a_choice(self):
        # `repeat` is a scroll wrap choice and a later statement declares it.
        # The call site runs before any binding exists, so it must stay the
        # engine's S003 read-too-early error instead of silently becoming the
        # `repeat` choice (1); reading a not-yet-assigned name is an error even
        # when the name also appears in the parameter's choice map.
        src = (
            'search synth, filter\n'
            'solid().scroll(wrap: repeat).write(o0)\n'
            'let repeat = 0\n'
            'render(o0)\n'
        )
        with self.assertRaises(CompileError) as ctx:
            compile_graph(src, self.registry)
        diags = ctx.exception.diagnostics or []
        self.assertEqual([d.get('code') for d in diags], ['S003'])
        self.assertEqual(diags[0]['message'], "Variable used before assignment: 'repeat'")

    def test_string_choice_used_before_its_let_is_declared_is_not_a_choice(self):
        # Same rule on a string-typed choice: `serif` maps to 'serif' for
        # text()'s font, but only a declared let makes the name readable, so
        # the forward read stays S003 rather than binding the choice.
        src = (
            'search synth, filter\n'
            'solid().text(font: serif, text: "a").write(o0)\n'
            'let serif = 3\n'
            'render(o0)\n'
        )
        with self.assertRaises(CompileError) as ctx:
            compile_graph(src, self.registry)
        diags = ctx.exception.diagnostics or []
        self.assertEqual([d.get('code') for d in diags], ['S003'])
        self.assertEqual(diags[0]['message'], "Variable used before assignment: 'serif'")

    def test_choice_still_beats_a_let_declared_more_than_once(self):
        # A name declared before the call keeps the choice even when a second
        # `let` re-declares it after the call: the in-scope binding is what
        # makes the read legal, and the selector is still the choice (1), not
        # the earlier let (0) or the later one (2).
        src = (
            'search synth, filter\n'
            'let repeat = 0\n'
            'solid().scroll(wrap: repeat).write(o0)\n'
            'let repeat = 2\n'
            'render(o0)\n'
        )
        graph = compile_graph(src, self.registry)
        self.assertEqual(self._uniform(graph, 'scroll', 'wrap'), 1)


if __name__ == '__main__':
    unittest.main()
