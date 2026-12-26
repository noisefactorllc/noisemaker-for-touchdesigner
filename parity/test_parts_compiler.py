#!/usr/bin/env python3
"""Compiler parity for part declarations and expansion at use sites."""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.ast import NodeKind as K  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.expander import expand  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402


def source(body):
    return 'search synth, filter, mixer\n' + body + '\nrender(o0)\n'


class TestPartsCompiler(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def _parse(self, body):
        return parse(lex(source(body)), self.registry)

    def _validate(self, body, codes=()):
        val = validate(self._parse(body), self.registry)
        self.assertEqual([d['code'] for d in val['diagnostics']], list(codes), val['diagnostics'])
        return val

    def test_part_let_ends_at_outer_newline_and_overrides_are_local(self):
        body = ('let m = 0\npart tone { let m = 1\n.invert(mode:m) }\n'
                'noise().use(tone,m:2).use(tone).invert(mode:m).write(o0)')
        ast = self._parse(body)
        decl = ast['parts'][0]
        self.assertEqual(decl['type'], K.PartDecl)
        self.assertEqual([s['type'] for s in decl['body']], [K.VarAssign, K.ChainTail])
        use = ast['plans'][0]['chain'][1]
        self.assertEqual((use['type'], use['target']['name']), (K.Use, 'tone'))
        chain = self._validate(body)['plans'][0]['chain']
        self.assertEqual([s['args']['mode']['value'] for s in chain[1:4]], [2, 1, 0])

    def test_starter_and_tail_share_the_chain(self):
        body = ('part base { noise() }\npart fx { .invert() }\n'
                'use(base).use(fx).write(o0)')
        chain = self._validate(body)['plans'][0]['chain']
        self.assertEqual([s['op'] for s in chain[:2]], ['synth.noise', 'filter.invert'])
        self.assertEqual(chain[1]['from'], chain[0]['temp'])

    def test_statement_pick_and_control_flow(self):
        body = 'part a {noise().write(o0)}\npart b {solid().write(o1)}\nuse(pick(a,b))'
        result = self._validate(body)
        self.assertTrue(result['draws'])
        branch = result['plans'][0]
        self.assertEqual(branch['type'], 'Branch')
        self.assertIs(branch['cond'], True)
        self.assertEqual(branch['then'][0]['chain'][0]['op'], 'synth.noise')
        self.assertIn("The runtime does not yet execute control flow ('if')",
                      expand(result, self.registry)['errors'])

    def test_use_ids_scope_graph_keys_and_untaken_tails(self):
        body = ('part fx { .invert(_id:"fx") }\npart outer { .use(fx,_id:"inner") }\n'
                'noise().maybe(0){.use(outer,_id:"gone")}.use(outer,_id:"a").use(outer,_id:"b").write(o0)')
        steps = self._validate(body)['plans'][0]['chain']
        self.assertEqual(steps[1]['usePath'], ['a', 'inner'])
        self.assertEqual(steps[2]['idScope'], 'b/inner')
        graph = compile_graph(source(body), self.registry)
        self.assertEqual(set(graph['elementKeys']), {'a/inner/fx', 'b/inner/fx'})
        self.assertEqual(graph['elementKeys']['a/inner/fx']['key'], 'id_a/inner/fx@filter.invert')

    def test_seed_restarts_scoped_occurrences(self):
        body = ('seed 3\npart a { maybe(1){.invert(mode:pick(0,1))} }\n'
                'noise().use(a,_seed:22).use(a,_seed:22).write(o0)')
        chain = self._validate(body)['plans'][0]['chain']
        self.assertEqual([(s['args']['mode'], s['occurrence']) for s in chain[1:3]],
                         [(1, 'invert_1'), (1, 'invert_1')])

    def test_use_diagnostics(self):
        for body, codes in [
            ('use(missing)', ['S012']),
            ('use(a)\npart a {noise().write(o0)}', ['S012']),
            ('part a {} part a {}', ['S012']),
            ('part a {let _p=1}', ['S012']),
            ('part a {.use(b)} part b {.use(a)} noise().use(a).write(o0)', ['S012']),
            ('part a {.invert()} use(a)', ['S005']),
            ('part a {noise().write(o0)} noise().use(a).write(o0)', ['S005']),
            ('part a {.invert()} noise().use(a,_seed:rand()).write(o0)', ['S013']),
            ('part a {.invert()} noise().use(a,_seed:-1).write(o0)', ['S012']),
            ('part a {.invert()} noise().use(a,_id:"!").write(o0)', ['S001']),
            ('part a {.invert(_id:"x")} noise().use(a).write(o0)', ['S001']),
            ('part a {.invert(_id:"x").invert(_id:"x")} noise().use(a,_id:"a").write(o0)', ['S010']),
            ('part a {let f=invert(_id:"x")\n.f().f()} noise().use(a,_id:"a").write(o0)', ['S011']),
            ('part a {.invert()} noise().use(pick(a,a),unknown:1).write(o0)', ['S012'] * 3),
            ('part a {.invert()} noise().use(pick(a,2)).write(o0)', ['S012']),
        ]:
            with self.subTest(body=body):
                self._validate(body, codes)
        for text in ['use()', 'use(a,b)', 'noise().use(a,b).write(o0)']:
            with self.assertRaisesRegex(DslSyntaxError, 'use\\(\\) takes one part'):
                self._parse(text)


if __name__ == '__main__':
    unittest.main()
