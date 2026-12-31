#!/usr/bin/env python3
"""Compiler parity for part declarations and expansion at use sites."""
import json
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

    def test_part_ends_the_directive_header(self):
        part = 'part fx {.invert()}'
        call = 'noise().use(fx).write(o0)'
        for directive, code in [('seed 3', 'P011'), ('gamut p3', 'P012'),
                                ('migration 1', 'P013'), ('shaders 2', 'P014'),
                                ('search synth', 'P004')]:
            with self.subTest(directive=directive):
                name = directive.split()[0]
                with self.assertRaises(DslSyntaxError) as caught:
                    self._parse(f'{part}\n{directive}\n{call}')
                self.assertEqual(caught.exception.diagnostic['code'], code)
                self.assertEqual(str(caught.exception),
                                 f"'{name}' directive must appear before other statements at line 3 col 1")
        body = 'seed 3\ngamut p3\nmigration 1\n' + part + '\n' + call
        self.assertEqual(self._parse(body)['parts'][0]['name'], 'fx')

    def test_directives_after_render_follow_the_reference_end_check(self):
        body = 'part fx {.invert()}\nnoise().use(fx).write(o0)\nrender(o0)\n'
        for directive in ['seed 3', 'gamut p3', 'migration 1', 'search synth', 'render(o0)', 'shaders 2']:
            with self.subTest(directive=directive):
                with self.assertRaises(DslSyntaxError) as caught:
                    self._parse(body + directive)
                if directive == 'shaders 2':
                    self.assertEqual(caught.exception.diagnostic['code'], 'P014')
                    self.assertEqual(str(caught.exception),
                                     "'shaders' directive must appear before other statements at line 5 col 1")
                else:
                    self.assertEqual(caught.exception.diagnostic['code'], 'P001')
                    self.assertEqual(str(caught.exception), 'Expected end of input at line 5 col 1')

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

    def test_part_expanded_twice_under_maybe_matches_independent_expansions(self):
        # A part used twice in a taken maybe body must expand once per call: each
        # call draws its own arguments (override `m:2`, part default `m:1`), and a
        # direct call after the branch still reads the outer `let m = 0`.
        decl = 'let m = 0\npart tone { let m = 1\n.invert(mode:m) }\n'
        chain = self._validate(
            decl + 'noise().maybe(1) { .use(tone,m:2).use(tone) }.invert(mode:m).write(o0)'
        )['plans'][0]['chain']
        self.assertEqual(
            [(s['op'], s['usePath'], s['args']['mode']['value']) for s in chain[1:3]],
            [('filter.invert', ['use_1'], 2), ('filter.invert', ['use_2'], 1)])
        # The call following the taken branch keeps the outer scope (`m = 0`).
        self.assertEqual((chain[3].get('usePath'), chain[3]['args']['mode']['value']), (None, 0))

        def modes(body):
            graph = compile_graph(source(body), self.registry)
            return [p['uniforms']['mode'] for p in graph['passes'] if p['func'] == 'invert']

        # Ordered per-call values of the repeated part, then the following direct call.
        repeated = modes(decl + 'noise().maybe(1) { .use(tone,m:2).use(tone) }'
                                '.invert(mode:m).write(o0)')
        self.assertEqual(repeated, [2, 1, 0])
        # Same values, in order, as expanding each call independently outside maybe.
        independent = [modes(decl + f'noise().use(tone{arg}).write(o0)')[0]
                       for arg in (',m:2', '')] + [modes(decl + 'noise().invert(mode:m).write(o0)')[0]]
        self.assertEqual(repeated, independent)
        # The following call is unaffected by the branch: no part `let m = 1` leak.
        self.assertEqual(repeated[2], modes(decl + 'noise().invert(mode:m).write(o0)')[0])

    def test_untaken_maybe_does_not_expand_part_or_leak_scope(self):
        # `maybe(0)` drops the branch, so the part use never expands and the call
        # after it still reads the outer `let m = 0` instead of the part's `m = 1`.
        decl = 'let m = 0\npart tone { let m = 1\n.invert(mode:m) }\n'
        chain = self._validate(
            decl + 'noise().maybe(0) { .use(tone,m:2) }.invert(mode:m).write(o0)'
        )['plans'][0]['chain']
        self.assertEqual([s['op'] for s in chain], ['synth.noise', 'filter.invert', '_write'])
        self.assertEqual([s.get('usePath') for s in chain], [None, None, None])
        self.assertEqual(chain[1]['args']['mode']['value'], 0)

    def test_circular_part_nesting_reports_the_expansion_path(self):
        # The expansion limit refuses a part that reaches itself and names the cycle.
        for body, path in [
            ('part a { .use(a) }\nnoise().use(a).write(o0)', 'a -> a'),
            ('part a { .use(b) }\npart b { .use(a) }\nnoise().use(a).write(o0)', 'a -> b -> a'),
        ]:
            with self.subTest(body=body):
                diags = self._validate(body, ['S012'])['diagnostics']
                self.assertIn(f'part nesting is circular: {path}', diags[0]['message'])

    def test_numeric_override_feeds_define_of_part_bound_call(self):
        # A part-bound number keeps its binding name in `{_varRef, value}` so local
        # overrides survive; the expander must read `value` out of that wrapper when
        # it derives a define. Reading the wrapper as an opaque dict silently fell back
        # to the part's own let (300) and dropped the override (2) from the program.
        direct = compile_graph(source('noise(loopOffset: 2).write(o0)'), self.registry)
        bound = compile_graph(
            source('part p { let k = 300\n noise(loopOffset: k) }\n'
                   'noise().use(p, k: 2).write(o0)'), self.registry)
        self.assertEqual(direct['passes'][0]['defines']['LOOP_OFFSET'], 2)
        self.assertEqual(direct['passes'][0]['program'].split('__')[1:],
                         bound['passes'][1]['program'].split('__')[1:])
        self.assertEqual(bound['passes'][1]['defines'],
                         {'COLOR_MODE': 1, 'LOOP_OFFSET': 2, 'NOISE_TYPE': 10})
        self.assertNotIn('_varRef', json.dumps(bound['passes']))

    def test_boolean_override_feeds_define_of_part_bound_call(self):
        # Same wrapper, boolean define: the part binds `ridges` to a let, the override
        # decides the RIDGES define, so program suffix and defines must match the direct call.
        direct = compile_graph(source('curl(ridges: true).write(o0)'), self.registry)
        bound = compile_graph(
            source('part p { let r = false\n curl(ridges: r) }\n'
                   'noise().use(p, r: 1).write(o0)'), self.registry)
        self.assertEqual(bound['passes'][1]['program'].split('__')[1:],
                         direct['passes'][0]['program'].split('__')[1:])
        self.assertEqual(bound['passes'][1]['defines'].get('RIDGES'), 1)
        off = compile_graph(
            source('part p { let r = true\n curl(ridges: r) }\n'
                   'noise().use(p, r: 0).write(o0)'), self.registry)
        self.assertEqual(off['passes'][1]['defines'].get('RIDGES'), 0)
        self.assertIn('__RIDGES_false', off['passes'][1]['program'])
        self.assertNotIn('_varRef', json.dumps(bound['passes'] + off['passes']))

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
