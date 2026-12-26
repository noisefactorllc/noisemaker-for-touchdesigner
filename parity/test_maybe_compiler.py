#!/usr/bin/env python3
"""Unit tests for `maybe(p) { ... }` statements and chain tails in the DSL compiler."""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang import draws  # noqa: E402
from noisemaker.compiler.lang.ast import NodeKind as K  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.expander import expand  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402


class TestMaybeCompiler(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def _parse(self, src):
        return parse(lex(src), self.registry)

    def _validate(self, src):
        return validate(self._parse(src), self.registry)

    def _compile(self, src):
        return compile_graph(src, self.registry)

    def test_parse_maybe_statement_and_tail_ast_shapes(self):
        stmt_ast = self._parse(
            'search synth\n'
            'maybe(0.5) {\n'
            '  noise().write(o0)\n'
            '}\n'
            'render(o0)\n'
        )
        self.assertEqual(len(stmt_ast['plans']), 1)
        stmt = stmt_ast['plans'][0]
        self.assertEqual(stmt['type'], K.MaybeStmt)
        self.assertEqual(stmt['probability']['type'], K.Number)
        self.assertEqual(stmt['probability']['value'], 0.5)
        self.assertEqual(len(stmt['body']), 1)
        self.assertEqual(stmt['body'][0]['chain'][0]['name'], 'noise')

        dotted_ast = self._parse(
            'search synth, filter\n'
            'noise().maybe(0.5) { .blur() }.write(o0)\n'
            'render(o0)\n'
        )
        chain = dotted_ast['plans'][0]['chain']
        self.assertEqual([node['type'] for node in chain], [K.Call, K.MaybeTail, K.Write])
        self.assertEqual(chain[1]['probability']['value'], 0.5)
        self.assertEqual(len(chain[1]['body']), 1)
        self.assertEqual(chain[1]['body'][0]['name'], 'blur')

        dotless_ast = self._parse(
            'search synth, filter\n'
            'noise()\n'
            '  maybe(0.5) { .blur() maybe(1) { .tint() } }\n'
            '  .write(o0)\n'
            'render(o0)\n'
        )
        chain = dotless_ast['plans'][0]['chain']
        self.assertEqual([node['type'] for node in chain], [K.Call, K.MaybeTail, K.Write])
        self.assertEqual([node['type'] for node in chain[1]['body']], [K.Call, K.MaybeTail])
        self.assertEqual(chain[1]['body'][1]['body'][0]['name'], 'tint')

        # Comments inside a maybe tail block still classify it as a tail.
        comment_tail_ast = self._parse(
            'search synth, filter\n'
            'noise() maybe(1) {\n'
            '  // optional step\n'
            '  .blur()\n'
            '}.write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual(comment_tail_ast['plans'][0]['chain'][1]['type'], K.MaybeTail)
        self.assertEqual(
            comment_tail_ast['plans'][0]['chain'][1]['body'][0].get('leadingComments'),
            ['// optional step'],
        )

    def test_maybe_tail_decisions_deterministic_and_seeded(self):
        # Deterministic boundary probabilities 0 and 1.
        always_graph = self._compile(
            'search synth, filter\nseed 7\n'
            'noise().maybe(1) { .blur() }.write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual(
            [p['func'] for p in always_graph['passes']],
            ['noise', 'blur', 'blur', 'blit'],
        )

        never_graph = self._compile(
            'search synth, filter\nseed 7\n'
            'noise().maybe(0) { .blur() }.write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual([p['func'] for p in never_graph['passes']], ['noise', 'blit'])

        # Seeded 0.5 decisions follow draws.chance_from(draw_u32(seed, 'maybe_1/decide'), 0.5).
        seen = set()
        for seed in range(1, 20):
            expected = draws.chance_from(draws.draw_u32(seed, 'maybe_1/decide'), 0.5, 'maybe(p)')
            seen.add(expected)
            graph = self._compile(
                f'search synth, filter\nseed {seed}\n'
                'noise().maybe(0.5) { .blur() }.write(o0)\n'
                'render(o0)\n'
            )
            has_blur = any(p['func'] == 'blur' for p in graph['passes'])
            self.assertEqual(has_blur, expected, f'seed={seed}')
        self.assertEqual(seen, {True, False})

        # Unseeded program draws against seed 0 and marks `draws: True`.
        unseeded_src = 'search synth, filter\nnoise().maybe(0.5) { .blur() }.write(o0)\nrender(o0)\n'
        unseeded_val = self._validate(unseeded_src)
        self.assertTrue(unseeded_val.get('draws'))
        expected_unseeded = draws.chance_from(draws.draw_u32(0, 'maybe_1/decide'), 0.5, 'maybe(p)')
        unseeded_ops = [s['op'] for s in unseeded_val['plans'][0]['chain']]
        self.assertEqual('filter.blur' in unseeded_ops, expected_unseeded)

    def test_maybe_tail_random_probability_and_nested_key_scopes(self):
        # Random probability draws at `<scope>/maybe_1/p`, decision at `<scope>/maybe_1/decide`.
        for seed in (1, 3, 5, 11):
            p = draws.rand_from(draws.draw_u32(seed, 'maybe_1/p'), 0.2, 0.8)
            expected = draws.chance_from(draws.draw_u32(seed, 'maybe_1/decide'), p, 'maybe(p)')
            val = self._validate(
                f'search synth, filter\nseed {seed}\n'
                'noise().maybe(rand(0.2, 0.8)) { .blur() }.write(o0)\n'
                'render(o0)\n'
            )
            self.assertEqual(val['diagnostics'], [])
            ops = [s['op'] for s in val['plans'][0]['chain']]
            self.assertEqual('filter.blur' in ops, expected, f'seed={seed}')

        # Nested maybe tails scope keys as `maybe_1/maybe_2/...`.
        nested_src = (
            'search synth, filter\nseed 7\n'
            'noise().maybe(1) {\n'
            '  .tint(color: randColor(s: 1, v: 1))\n'
            '  .maybe(1) { .tint(color: randColor(s: 1, v: 1)) }\n'
            '}.write(o0)\nrender(o0)\n'
        )
        nested_graph = self._compile(nested_src)
        tint_passes = [p for p in nested_graph['passes'] if p['func'] == 'tint']
        self.assertEqual(len(tint_passes), 2)
        for pass_obj, key in (
            (tint_passes[0], 'maybe_1/filter.tint@tint_1/color'),
            (tint_passes[1], 'maybe_1/maybe_2/filter.tint@tint_2/color'),
        ):
            hex_color = draws.rand_color_from(draws.draw_u32(7, key), {'s': 1, 'v': 1})
            expected_rgb = [int(hex_color[i:i + 2], 16) / 255.0 for i in (1, 3, 5)]
            self.assertEqual(pass_obj['uniforms']['color'][:3], expected_rgb)

    def test_maybe_tail_inline_surface_own_seed_and_outer_let(self):
        # Inline surface argument inside maybe tail inherits the maybe key scope.
        inline_graph = self._compile(
            'search synth, mixer\nseed 3\n'
            'noise().maybe(1) { .blendMode(blendTex: noise()) }.write(o0)\n'
            'render(o0)\n'
        )
        noise_seeds = [p['uniforms']['seed'] for p in inline_graph['passes'] if p['func'] == 'noise']
        self.assertEqual(noise_seeds, [
            1 + draws.draw_u32(3, 'synth.noise@noise_1/seed/inherit') % 100,
            1 + draws.draw_u32(3, 'maybe_1/mixer.blendMode@blendMode_1/tex/e:synth.noise/seed/inherit') % 100,
        ])

        # `_seed:` inside a maybe tail restarts keys without the maybe scope prefix.
        own_seed_graph = self._compile(
            'search synth, filter\nseed 3\n'
            'noise().maybe(1) { .tint(_seed: 5, color: randColor()).blur() }.write(o0)\n'
            'render(o0)\n'
        )
        tint_pass = next(p for p in own_seed_graph['passes'] if p['func'] == 'tint')
        hex_color = draws.rand_color_from(draws.draw_u32(5, 'filter.tint/color'))
        expected_rgb = [int(hex_color[i:i + 2], 16) / 255.0 for i in (1, 3, 5)]
        self.assertEqual(tint_pass['uniforms']['color'][:3], expected_rgb)

        # `_seed:` on an element inside maybe also restarts keys for its inline surface arguments.
        own_seed_surf = self._compile(
            'search synth, mixer\nseed 3\n'
            'noise().maybe(1) { .blendMode(_seed: 9, blendTex: noise()) }.write(o0)\n'
            'render(o0)\n'
        )
        surf_seeds = [p['uniforms']['seed'] for p in own_seed_surf['passes'] if p['func'] == 'noise']
        self.assertEqual(surf_seeds, [
            1 + draws.draw_u32(3, 'synth.noise@noise_1/seed/inherit') % 100,
            1 + draws.draw_u32(9, 'mixer.blendMode/tex/e:synth.noise/seed/inherit') % 100,
        ])

        # A top-level effect `let` used inside a maybe tail keeps its outer let key scope.
        outer_let_graph = self._compile(
            'search synth, mixer\nseed 3\n'
            'let a = noise()\n'
            'noise().maybe(1) { .blendMode(blendTex: a) }.write(o0)\n'
            'render(o0)\n'
        )
        outer_seeds = [p['uniforms']['seed'] for p in outer_let_graph['passes'] if p['func'] == 'noise']
        self.assertEqual(outer_seeds, [
            1 + draws.draw_u32(3, 'synth.noise@noise_2/seed/inherit') % 100,
            1 + draws.draw_u32(3, 'let:a/synth.noise@noise_1/seed/inherit') % 100,
        ])

    def test_maybe_statement_branch_plan_scoping_and_expander_refusal(self):
        # Taken statement compiles to a Branch plan; block-local let is scoped and does not leak.
        src = (
            'search synth\nseed 3\n'
            'let x = 2\n'
            'maybe(1) {\n'
            '  let x = rand(1, 10)\n'
            '  noise(scaleX: x).write(o0)\n'
            '}\n'
            'noise(scaleX: x).write(o1)\n'
            'render(o1)\n'
        )
        val = self._validate(src)
        self.assertEqual(val['diagnostics'], [])
        self.assertTrue(val.get('draws'))
        self.assertEqual(len(val['plans']), 2)
        branch = val['plans'][0]
        self.assertEqual(branch['type'], 'Branch')
        self.assertIs(branch['cond'], True)
        self.assertEqual(branch['elif'], [])
        self.assertEqual(branch['else'], [])
        self.assertEqual(len(branch['then']), 2)
        self.assertEqual(branch['then'][0]['type'], K.VarAssign)
        inner_noise = branch['then'][1]['chain'][0]
        self.assertEqual(
            inner_noise['args']['scaleX'],
            draws.rand_from(draws.draw_u32(3, 'maybe_1/let:x'), 1, 10),
        )
        self.assertEqual(
            inner_noise['args']['seed'],
            1 + draws.draw_u32(3, 'maybe_1/synth.noise@noise_1/seed/inherit') % 100,
        )
        outer_noise = val['plans'][1]['chain'][0]
        self.assertEqual(outer_noise['args']['scaleX'], 2)
        self.assertEqual(
            outer_noise['args']['seed'],
            1 + draws.draw_u32(3, 'synth.noise@noise_2/seed/inherit') % 100,
        )

        # Effect let declared inside a maybe statement carries the maybe scope prefix.
        let_eff_val = self._validate(
            'search synth\nseed 3\n'
            'maybe(1) {\n'
            '  let a = noise()\n'
            '  a().write(o0)\n'
            '}\n'
            'render(o0)\n'
        )
        self.assertEqual(let_eff_val['diagnostics'], [])
        let_eff_step = let_eff_val['plans'][0]['then'][1]['chain'][0]
        self.assertEqual(
            let_eff_step['args']['seed'],
            1 + draws.draw_u32(3, 'maybe_1/let:a/synth.noise@noise_1/seed/inherit') % 100,
        )

        # Expander rejects control-flow Branch plans with the reference error instead of KeyError.
        expanded = expand(val, self.registry)
        self.assertIn("The runtime does not yet execute control flow ('if')", expanded['errors'])
        with self.assertRaises(CompileError) as caught:
            self._compile(src)
        self.assertIn(
            "The runtime does not yet execute control flow ('if')",
            caught.exception.expand_errors or [],
        )

    def test_seed_checked_before_rejecting_starterless_chain(self):
        src = 'search synth, filter\nblur(_seed:randInt(1,5)).write(o0)\nrender(o0)\n'
        diagnostics = self._validate(src)['diagnostics']
        self.assertEqual([d['code'] for d in diagnostics], ['S013', 'S005', 'S005'])
        self.assertEqual(diagnostics[0]['location'], {'line': 2, 'column': 1})

    def test_call_after_chain_let_consumes_its_occurrence(self):
        src = ('search synth, filter\nlet x=noise().blur()\n'
               'x().invert().write(o0)\nnoise().invert().write(o1)\nrender(o0)\n')
        result = self._validate(src)
        self.assertEqual([d['code'] for d in result['diagnostics']], ['S001', 'S005', 'S005'])
        self.assertEqual(result['plans'][1]['chain'][1]['occurrence'], 'invert_2')
        self.assertEqual(result['plans'][1]['chain'][1]['keyName'], 'invert_2')

    def test_duplicate_id_diagnostics_point_to_the_string(self):
        for body, code, line, column in [
            ('noise().blur(_id:"dup").blur(_id:"dup").write(o0)', 'S010', 2, 34),
            ('let n=blur(_id:"dup")\nnoise().maybe(0){ .n() }.n().write(o0)', 'S011', 2, 16),
        ]:
            with self.subTest(code=code):
                result = self._validate('search synth, filter\n' + body + '\nrender(o0)\n')
                self.assertEqual([d['code'] for d in result['diagnostics']], [code])
                self.assertEqual(result['diagnostics'][0]['location'], {'line': line, 'column': column})

    def test_blend_input_resolves_in_isolated_edition(self):
        for pragma, inputs in [
            ('shaders 1.0\n', 'blendTex: cell()'),
            ('shaders 1.0\n', 'tex: cell()'),
            ('shaders 1.0\n', 'blendTex: cell(), tex: read(o1)'),
            ('shaders 1.0\n', 'tex: read(o1), blendTex: cell()'),
            ('', 'blendTex: cell()'),
        ]:
            with self.subTest(pragma=pragma, inputs=inputs):
                graph = self._compile(f'search synth, mixer\n{pragma}cell().blendMode({inputs}, mix: 3).write(o0)\nrender(o0)\n')
                blend = graph['passes'][2]
                self.assertEqual(blend['inputs'], {'inputTex': 'node_0_out', 'tex': 'node_1_out'})

    def test_renamed_inputs_connect_in_isolated_edition(self):
        for effect, current, old in [
            ('alphaMask', 'blendTex', 'tex'),
            ('lighting', 'heightTex', 'heightMap'),
        ]:
            with self.subTest(effect=effect):
                graph = self._compile(
                    'search synth, filter, mixer\nshaders 1.0\n'
                    f'noise().{effect}({current}: cell()).write(o0)\nrender(o0)\n'
                )
                self.assertEqual(graph['passes'][2]['inputs'][old], 'node_1_out')

    def test_untaken_maybe_validates_body_rolls_back_temps_and_settles_ids(self):
        # Untaken maybe statement drops body and restores temp indices for subsequent plans.
        untaken_stmt = self._validate(
            'search synth, filter\nseed 3\n'
            'maybe(0) { noise().blur().write(o0) }\n'
            'noise().write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual(untaken_stmt['diagnostics'], [])
        self.assertEqual(untaken_stmt['plans'][0], {'type': 'Branch', 'cond': False, 'then': [], 'elif': [], 'else': []})
        self.assertEqual(untaken_stmt['plans'][1]['chain'][0]['temp'], 0)
        self.assertEqual(untaken_stmt['plans'][1]['chain'][0]['occurrence'], 'noise_2')

        # Untaken maybe tail still validates diagnostics and rolls back temp index & steps.
        untaken_diag = self._validate(
            'search synth, filter\nseed 3\n'
            'noise().maybe(0) { .blur(bogus: 1) }.write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual([d['code'] for d in untaken_diag['diagnostics']], ['S001'])
        self.assertEqual([s['op'] for s in untaken_diag['plans'][0]['chain']], ['synth.noise', '_write'])
        self.assertEqual([s['temp'] for s in untaken_diag['plans'][0]['chain']], [0, 1])

        # Untaken maybe tail with _id: claims naming slot but does not emit S010 against live step.
        untaken_id = self._validate(
            'search synth, filter\nseed 3\n'
            'noise().maybe(0) { .blur(_id: "dup") }.blur(_id: "dup").write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual(untaken_id['diagnostics'], [])
        blur_step = untaken_id['plans'][0]['chain'][1]
        self.assertEqual(blur_step['occurrence'], 'blur_2')
        self.assertEqual(blur_step['keyName'], 'blur_2')
        self.assertNotIn('idDuplicate', blur_step)

        # Taken maybe statement and tail both participate in S010 duplicate _id: settling.
        taken_stmt_dup = self._validate(
            'search synth\nseed 3\n'
            'maybe(1) { noise(_id: "a").write(o0) }\n'
            'noise(_id: "a").write(o1)\n'
            'render(o1)\n'
        )
        self.assertEqual([d['code'] for d in taken_stmt_dup['diagnostics']], ['S010'])
        self.assertTrue(taken_stmt_dup['plans'][1]['chain'][0].get('idDuplicate'))

        taken_tail_dup = self._validate(
            'search synth, filter\nseed 3\n'
            'noise(_id: "a").maybe(1) { .blur(_id: "a") }.write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual([d['code'] for d in taken_tail_dup['diagnostics']], ['S010'])
        self.assertTrue(taken_tail_dup['plans'][0]['chain'][1].get('idDuplicate'))

        # Untaken maybe tail reusing a let with _id: still reports S011.
        untaken_let_id = self._validate(
            'search synth, filter\nseed 3\n'
            'let b = blur(_id: "x")\n'
            'noise().maybe(0) { .b() }.b().write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual([d['code'] for d in untaken_let_id['diagnostics']], ['S011'])

        # Untaken maybe(0) body must not leak stale id(args) records onto a later step's args dict.
        untaken_gc_same_chain = self._validate(
            'search synth, filter, mixer\n'
            'noise(_id: "a").maybe(0) { .blur(_id: "a") }.write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual(untaken_gc_same_chain['diagnostics'], [])
        for step in untaken_gc_same_chain['plans'][0]['chain']:
            self.assertNotIn('idDuplicate', step)

        untaken_gc_later_chain_src = (
            'search synth, filter, mixer\n'
            'noise().maybe(0) { .blur(_id: "a") }.write(o0)\n'
            'noise(_id: "a").write(o1)\n'
            'render(o0)\n'
        )
        untaken_gc_later = self._validate(untaken_gc_later_chain_src)
        self.assertEqual(untaken_gc_later['diagnostics'], [])
        later_noise = untaken_gc_later['plans'][1]['chain'][0]
        self.assertNotIn('idDuplicate', later_noise)
        later_graph = self._compile(untaken_gc_later_chain_src)
        self.assertEqual(
            later_graph.get('elementKeys'),
            {'a': {'op': 'synth.noise', 'key': 'id_a@synth.noise', 'state': {}}},
        )

    def test_maybe_probability_validation_and_invalid_chain_argument(self):
        for src in (
            'search synth, filter\nnoise().maybe(-0.1) { .blur() }.write(o0)\nrender(o0)\n',
            'search synth, filter\nnoise().maybe(1.5) { .blur() }.write(o0)\nrender(o0)\n',
            'search synth, filter\nnoise().maybe("half") { .blur() }.write(o0)\nrender(o0)\n',
            'search synth, filter\nnoise().maybe(true) { .blur() }.write(o0)\nrender(o0)\n',
            'search synth\nmaybe(2) { noise().write(o0) }\nrender(o0)\n',
            'search synth\nmaybe(p) { noise().write(o0) }\nlet p = 1\nrender(o0)\n',
        ):
            with self.subTest(src=src):
                val = self._validate(src)
                self.assertEqual([d['code'] for d in val['diagnostics']], ['S012'])
                self.assertIn('maybe(p): the probability must be a number between 0 and 1', val['diagnostics'][0]['message'])

        # Random error in probability emits the random call's S012 once, without a duplicate maybe S012.
        bad_rand_prob = self._validate(
            'search synth, filter\nnoise().maybe(rand(1)) { .blur() }.write(o0)\nrender(o0)\n'
        )
        self.assertEqual([d['code'] for d in bad_rand_prob['diagnostics']], ['S012'])

        # A chain containing a maybe tail cannot be passed as an effect argument (inline or via let).
        for src in (
            'search synth, filter, mixer\nnoise().blendMode(blendTex: noise().maybe(1) { .blur() }).write(o0)\nrender(o0)\n',
            'search synth, filter, mixer\nlet a = noise().maybe(1) { .blur() }\nnoise().blendMode(blendTex: a).write(o0)\nrender(o0)\n',
        ):
            with self.subTest(src=src):
                val = self._validate(src)
                self.assertEqual(
                    [(d['code'], d['message']) for d in val['diagnostics']],
                    [('S001', "Chain for argument 'blendTex' in blendMode() may contain only effect calls")],
                )


if __name__ == '__main__':
    unittest.main()
