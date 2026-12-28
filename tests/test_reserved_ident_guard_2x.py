"""Reserved/dunder identifier isolation in the TouchDesigner 2.x DSL frontend.

Names that are meaningful to a JS host (``__proto__``, ``constructor``, ``toString``) or a
Python host (``__class__``, ``__dict__``) must behave exactly like any other user
identifier: they lex as IDENT, bind as ``let`` names, and — when undeclared or unknown — fail
with an ordinary diagnostic instead of resolving through a builtin dict or attribute.
"""
import json
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _path in (_ROOT, os.path.join(_ROOT, 'td')):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

RESERVED = ['__proto__', 'constructor', 'toString', '__class__', '__dict__']
SEARCH = 'search synth, filter, mixer\n'
LEAK_MARKERS = ('<class ', '<built-in', 'object at 0x', 'method-wrapper', '<function ')


def build(src):
    """Compile SEARCH + src, returning the graph or raising CompileError."""
    return compile_graph(SEARCH + src, REGISTRY)


def normalized(src):
    """Graph dict minus the source-derived id/source fields, comparable across names."""
    graph = dict(build(src))
    graph.pop('id', None)
    graph.pop('source', None)
    return graph


def diagnostic_codes(exc):
    return [d.get('code') for d in (exc.diagnostics or [])]


def fill(template, name):
    return template.replace('@NAME@', name)


def check_no_host_repr(case, graph, name):
    text = json.dumps(graph, sort_keys=True, default=str)
    for marker in LEAK_MARKERS:
        case.assertNotIn(marker, text, name)


def setUpModule():
    global REGISTRY
    REGISTRY = EffectRegistry.load_from_directory()


class LexerStageTest(unittest.TestCase):
    def test_reserved_names_lex_as_plain_identifiers(self):
        for name in RESERVED:
            tokens = lex(name)
            self.assertEqual([t.type for t in tokens], ['IDENT', 'EOF'], name)
            self.assertEqual(tokens[0].lexeme, name)

    def test_reserved_names_are_not_keywords_in_member_paths(self):
        for name in RESERVED:
            tokens = lex('x.%s.y' % name)
            self.assertEqual([t.type for t in tokens], ['IDENT', 'DOT', 'IDENT', 'DOT', 'IDENT', 'EOF'], name)


class ParserStageTest(unittest.TestCase):
    def test_reserved_names_bind_as_let_names(self):
        for name in RESERVED:
            ast = parse(lex(SEARCH + 'let %s = 0.5\n' % name), REGISTRY)
            self.assertEqual([v['name'] for v in ast['vars']], [name])
            self.assertEqual(ast['vars'][0]['type'], 'VarAssign')

    def test_reserved_names_parse_as_kwarg_keys(self):
        for name in RESERVED:
            ast = parse(lex(SEARCH + 'noise(%s: 1).write(o1)\nrender(o1)\n' % name), REGISTRY)
            call = ast['plans'][0]['chain'][0]
            self.assertEqual(list(call['kwargs']), [name])

    def test_reserved_namespace_is_rejected_without_host_error(self):
        for name in RESERVED:
            with self.assertRaises(DslSyntaxError) as ctx:
                parse(lex('search %s\nnoise().write(o1)\nrender(o1)\n' % name), REGISTRY)
            self.assertIn("Invalid namespace '%s'" % name, str(ctx.exception))


class RegistryStageTest(unittest.TestCase):
    def test_reserved_names_do_not_resolve_through_registry_tables(self):
        for name in RESERVED:
            self.assertIsNone(REGISTRY.get_op(name), name)
            self.assertIsNone(REGISTRY.get_effect(name), name)
            self.assertIsNone(REGISTRY.check_effect_alias(name), name)

    def test_op_table_has_no_dunder_or_object_prototype_keys(self):
        prototype = {'__proto__', 'constructor', 'toString', 'valueOf', 'hasOwnProperty'}
        for name in RESERVED:
            self.assertNotIn(name, REGISTRY._ops)
            self.assertNotIn(name, REGISTRY._effects)
            self.assertNotIn(name, REGISTRY._starter_ops)
        self.assertEqual([k for k in REGISTRY._ops if k.startswith('__')], [])
        self.assertEqual([k for k in REGISTRY._ops if k in prototype], [])


class ValidatorStageTest(unittest.TestCase):
    def test_unknown_param_named_reserved_is_only_an_unknown_argument(self):
        for name in RESERVED:
            ast = parse(lex(SEARCH + 'noise(%s: 1).write(o1)\nrender(o1)\n' % name), REGISTRY)
            diagnostics = validate(ast, REGISTRY)['diagnostics']
            codes = [d['code'] for d in diagnostics]
            self.assertEqual(codes, ['S001'], (name, diagnostics))
            self.assertIn("Unknown argument '%s'" % name, diagnostics[0]['message'])

    def test_value_named_reserved_is_unbound_not_builtin(self):
        for name in RESERVED:
            ast = parse(lex(SEARCH + 'noise(seed: %s).write(o1)\nrender(o1)\n' % name), REGISTRY)
            diagnostics = validate(ast, REGISTRY)['diagnostics']
            self.assertEqual([d['code'] for d in diagnostics], ['S003'], (name, diagnostics))
            self.assertIn("Variable used before assignment: '%s'" % name, diagnostics[0]['message'])


class CompilerStageTest(unittest.TestCase):
    def test_let_aliased_effect_compiles_to_identical_graph(self):
        template = (
            'let @NAME@ = noise()\n'
            'noise().blendMode(blendTex: @NAME@).write(o1)\n'
            'render(o1)\n')
        expected = normalized(fill(template, 'zz_benign_ident'))
        self.assertEqual([p['func'] for p in expected['passes']], ['noise', 'noise', 'blendMode', 'blit'])
        for name in RESERVED:
            graph = normalized(fill(template, name))
            self.assertEqual(graph, expected, name)
            check_no_host_repr(self, graph, name)

    def test_numeric_let_named_reserved_feeds_param_like_any_name(self):
        template = (
            'let @NAME@ = 0.5\n'
            'noise(seed: @NAME@).write(o1)\n'
            'render(o1)\n')
        expected = normalized(fill(template, 'zz_benign_ident'))
        for name in RESERVED:
            self.assertEqual(normalized(fill(template, name)), expected, name)

    def test_reserved_call_of_let_alias_is_plain_codegen(self):
        template = (
            'let @NAME@ = noise()\n'
            '@NAME@(_id: "ok1").write(o1)\n'
            'render(o1)\n')
        expected = normalized(fill(template, 'zz_benign_ident'))
        self.assertEqual(expected['elementKeys']['ok1']['op'], 'synth.noise')
        for name in RESERVED:
            self.assertEqual(normalized(fill(template, name)), expected, name)

    def test_unknown_effect_named_reserved_is_reported_not_resolved(self):
        for name in RESERVED:
            with self.assertRaises(CompileError) as ctx:
                build('%s(_id: "k1").write(o1)\nrender(o1)\n' % name)
            diagnostics = ctx.exception.diagnostics or []
            codes = [d['code'] for d in diagnostics]
            self.assertIn('S001', codes, name)
            self.assertIn("Unknown effect: '%s'" % name,
                          [d['message'] for d in diagnostics])

    def test_reserved_name_is_never_a_surface_or_render_target(self):
        for name in RESERVED:
            for src in ('noise().write(%s)\nrender(o1)\n' % name, 'render(%s)\n' % name):
                with self.assertRaises(DslSyntaxError):
                    build(src)

    def test_string_id_label_is_opaque_data(self):
        # `_id:` accepts only letter-initial labels, so `constructor`/`toString` are
        # stored verbatim as element keys while dunder forms stay rejected by that rule.
        graph = build('gradient(_id: "constructor").write(o1)\nrender(o1)\n')
        self.assertEqual(graph['elementKeys']['constructor']['op'], 'synth.gradient')
        check_no_host_repr(self, graph, 'constructor')
        for name in ('__proto__', '__class__', '__dict__'):
            with self.assertRaises(CompileError) as ctx:
                build('gradient(_id: "%s").write(o1)\nrender(o1)\n' % name)
            self.assertEqual(diagnostic_codes(ctx.exception), ['S001'], name)

    def test_subchain_label_is_opaque_data(self):
        for name in RESERVED:
            graph = normalized(
                'noise().subchain(name: "%s") {\n .blur()\n}.write(o1)\nrender(o1)\n' % name)
            self.assertEqual([p['func'] for p in graph['passes']], ['noise', 'blur', 'blur', 'blit'], name)

    def test_graph_stays_json_serializable_for_reserved_names(self):
        for name in RESERVED:
            graph = build('let %s = 0.5\ngradient(rotation: %s).write(o1)\nrender(o1)\n' % (name, name))
            json.dumps(graph, sort_keys=True)
            self.assertEqual(sorted(graph['passes'][0]['uniforms'].keys())[0:0], [])


if __name__ == '__main__':
    unittest.main()
