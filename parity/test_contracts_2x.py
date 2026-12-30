"""Tests for 2.x compiler, expander, runtime, include, uint-hash, and Portable Effect contracts."""

import math
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang import discrete_int  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.expander import element_state_key, expand  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402
from noisemaker.runtime import effect_validator  # noqa: E402
from noisemaker.runtime import shader_includes  # noqa: E402
from noisemaker.runtime import surface_manager  # noqa: E402
from noisemaker.runtime import td_backend  # noqa: E402
from noisemaker.runtime import uint_math  # noqa: E402


def _f32_bits(value):
    return struct.unpack('<I', struct.pack('<f', float(value)))[0]


def _make_custom_registry(extra_effects):
    reg = EffectRegistry()
    for _key, defn in extra_effects.items():
        d = dict(defn)
        if 'name' not in d and 'func' in d:
            d['name'] = d['func']
        reg.register(d)
    return reg


class Contracts2xTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def test_uint_math_bitexact_vectors(self):
        for inp, out, unorm in (
            (0, 129708002, 0.030199944972991943),
            (1, 2831084092, 0.6591631174087524),
            (42, 1223963391, 0.28497612476348877),
            (1337, 3761346165, 0.8757566213607788),
            (2147483647, 3919530446, 0.9125867486000061),
            (2147483648, 566699590, 0.13194501399993896),
            (3735928559, 1730779506, 0.40297847986221313),
            (4294967295, 3861530882, 0.8990827202796936),
        ):
            self.assertEqual(uint_math.hash_u32(inp), out)
            self.assertEqual(uint_math.hash_to_unorm(out), unorm)

        for (x, y), out in (
            ((0, 0), 817759070),
            ((1, 2), 2112726488),
            ((42, 99), 2495159676),
            ((4294967295, 2147483648), 2323923399),
            ((123456, 789012), 731245721),
        ):
            self.assertEqual(uint_math.hash_uvec2(x, y), out)

        for (x, y, z), out in (
            ((0, 0, 0), 2145236065),
            ((1, 2, 3), 1493219802),
            ((17, 31, 63), 3736070669),
            ((4294967295, 305419896, 2596069104), 2744203245),
        ):
            self.assertEqual(uint_math.hash_uvec3(x, y, z), out)

        for (x, y, z, w), out in (
            ((0, 0, 0, 0), 2368882721),
            ((1, 2, 3, 4), 4257183816),
            ((10, 20, 30, 40), 2443925079),
            ((4294967295, 0, 2147483648, 1), 604163281),
        ):
            self.assertEqual(uint_math.hash_uvec4(x, y, z, w), out)

        for inp, out in (
            ((0, 0, 0), (2611992518, 2833812075, 1058359340)),
            ((1, 2, 3), (4204755366, 1223881804, 1500469937)),
            ((7, 19, 41), (2746097713, 466482052, 1646601669)),
            ((4294967295, 2147483648, 2147483647), (1742533250, 1239973399, 268536087)),
        ):
            self.assertEqual(uint_math.pcg3d(*inp), out)

        for (cx, cy), seed, out in (
            ((0, 0), 0, 2145236065),
            ((-1, -1), 1, 1372802765),
            ((-123, 456), 42, 944083597),
            ((1024, -2048), 3735928559, 3714232730),
        ):
            self.assertEqual(uint_math.cell_hash2(cx, cy, seed), out)

        for (cx, cy, cz), seed, out in (
            ((0, 0, 0), 0, 2368882721),
            ((-1, -2, -3), 7, 2712296320),
            ((15, -31, 63), 99, 1736753617),
        ):
            self.assertEqual(uint_math.cell_hash3(cx, cy, cz, seed), out)

        for coord, cell, seed, out in (
            ((0, 0), (0, 0), 7, 3767225587),
            ((-0.25, 1.75), (-1, 1), 7, 2803433137),
            ((-3.99, -0.01), (-4, -1), 7, 3620266538),
            ((12.5, 0.5), (12, 0), 7, 2006847133),
        ):
            cx, cy = uint_math.lattice_i32(coord[0]), uint_math.lattice_i32(coord[1])
            self.assertEqual((cx, cy), cell)
            self.assertEqual(uint_math.cell_hash2(cx, cy, seed), out)

        for coord, seed, cell, out in (
            ((-1.25, 0.5, -0.01), 99, (-2, 0, -1), 1468301898),
            ((3.75, -2, 4.99), 99, (3, -2, 4), 2497827351),
            ((0, -0.5, 100.25), 99, (0, -1, 100), 747315264),
        ):
            c3 = (uint_math.lattice_i32(coord[0]), uint_math.lattice_i32(coord[1]), uint_math.lattice_i32(coord[2]))
            self.assertEqual(c3, cell)
            self.assertEqual(uint_math.cell_hash3(*c3, seed), out)

        for inp, out in ((-2147483648, 2147483648), (-42, 4294967254), (-1, 4294967295), (0, 0), (1, 1), (12345, 12345)):
            self.assertEqual(uint_math.seed_u32(inp), out)

        for seed, idx, out, f32_out, bits in (
            (0, 0, 817759070, 0.19039934873580933, 1044576268),
            (1, 0, 1583546800, 0.3686981797218323, 1052558850),
            (42, 7, 2386313513, 0.5556069016456604, 1057897537),
            (4294967295, 1337, 1924706804, 0.44813066720962524, 1055224162),
        ):
            self.assertEqual(uint_math.rand_u32(seed, idx), out)
            rf = uint_math.rand_f32(seed, idx)
            self.assertEqual(rf, f32_out)
            self.assertEqual(_f32_bits(rf), bits)

        for inp, out, u32_bits in (
            (-2.1, -3, 4294967293),
            (-1, -1, 4294967295),
            (-0.01, -1, 4294967295),
            (0, 0, 0),
            (3.75, 3, 3),
        ):
            li = uint_math.lattice_i32(inp)
            self.assertEqual(li, out)
            self.assertEqual(uint_math.u32(li), u32_bits)

    def test_uint_math_reduces_coordinates_modulo_two_to_the_32(self):
        # GLSL converts an `int` cell (or any out-of-range literal) to `uint` by
        # taking the low 32 bits: `uint(-1) == 4294967295u`. The Python helpers
        # must reduce the same way, so negative, wrapped and >= 2**32 lattice
        # coordinates hash identically to their unsigned representative.
        self.assertEqual(uint_math.hash_uvec2(-1, 2), uint_math.hash_uvec2(4294967295, 2))
        self.assertEqual(uint_math.hash_uvec2(2 ** 32, 7), uint_math.hash_uvec2(0, 7))
        self.assertEqual(uint_math.hash_uvec3(-1, 5, -2), uint_math.hash_uvec3(4294967295, 5, 4294967294))
        self.assertEqual(
            uint_math.hash_uvec4(2 ** 32 + 3, -4, 0, 1),
            uint_math.hash_uvec4(3, 4294967292, 0, 1),
        )
        self.assertEqual(uint_math.cell_hash2(-1, -1, 0), uint_math.cell_hash2(4294967295, 4294967295, 0))
        self.assertEqual(uint_math.seed_u32(-1), uint_math.seed_u32(2 ** 32 - 1))
        self.assertEqual(uint_math.hash_to_unorm(2 ** 32 + 8), uint_math.hash_to_unorm(8))

        # lattice_i32 is floor-then-wrap into the signed range, so the i32
        # boundaries stay fixed points and one step past them wraps.
        self.assertEqual(uint_math.lattice_i32(2147483647.0), 2147483647)
        self.assertEqual(uint_math.lattice_i32(-2147483648.0), -2147483648)
        self.assertEqual(uint_math.lattice_i32(2147483648.0), -2147483648)
        self.assertEqual(uint_math.lattice_i32(-2147483649.0), 2147483647)
        self.assertEqual(uint_math.u32(uint_math.lattice_i32(-0.5)), 4294967295)

    def test_shader_includes_comment_aware_and_fail_closed(self):
        src = (
            '// #include "shared/nonexistent.glsl"\n'
            '/* #include "shared/also_commented.glsl" */\n'
            '#include "shared/hash.glsl"\n'
            'void main() { uint h = hash_u32(42u); }\n'
        )
        expanded = shader_includes.expand_shader_includes(src)
        self.assertIn('uint nm_hash_u32(uint u)', expanded)
        self.assertIn('// #include "shared/nonexistent.glsl"', expanded)
        self.assertNotIn('\n#include "shared/hash.glsl"', expanded)

        assembled = td_backend._assemble_effect_source(src, {})
        self.assertIn('uint nm_hash_u32(uint u)', assembled)

        with self.assertRaises(shader_includes.ShaderIncludeError):
            shader_includes.expand_shader_includes('#include "shared/does_not_exist.glsl"\n')
        with self.assertRaises(shader_includes.ShaderIncludeError):
            shader_includes.expand_shader_includes('#include "../escape.glsl"\n')
        with self.assertRaises(shader_includes.ShaderIncludeError):
            shader_includes.expand_shader_includes('#include <shared/hash.glsl>\n')

        with tempfile.TemporaryDirectory() as tmp:
            a = os.path.join(tmp, 'a.glsl')
            b = os.path.join(tmp, 'b.glsl')
            with open(a, 'w', encoding='utf-8') as fh:
                fh.write('#include "shared/b.glsl"\n')
            with open(b, 'w', encoding='utf-8') as fh:
                fh.write('#include "shared/a.glsl"\n')
            with self.assertRaises(shader_includes.ShaderIncludeError):
                shader_includes.expand_shader_includes('#include "shared/a.glsl"\n', shared_root=tmp)

    def test_include_depth_boundary_and_line_endings(self):
        def chain(links):
            names = [f'shared/c{index}.glsl' for index in range(links)]

            def resolver(target):
                index = names.index(target)
                if index + 1 < links:
                    return '#include "%s"\n' % names[index + 1]
                return 'int leaf%d;\n' % index

            return resolver

        # Depth counts #include edges: 8 links expand, 9 exceed MAX_INCLUDE_DEPTH.
        for links in (8, shader_includes.MAX_INCLUDE_DEPTH):
            out = shader_includes.expand_shader_includes(
                '#include "%s"\n' % 'shared/c0.glsl', resolver=chain(links)
            )
            self.assertIn('int leaf%d;' % (links - 1), out)
        with self.assertRaises(shader_includes.ShaderIncludeError):
            shader_includes.expand_shader_includes(
                '#include "shared/c0.glsl"\n', resolver=chain(shader_includes.MAX_INCLUDE_DEPTH + 1)
            )

        # A directive ends at CRLF or a lone CR, and must still start a line.
        for newline in ('\r\n', '\r'):
            out = shader_includes.expand_shader_includes('#include "shared/hash.glsl"%svoid main(){}%s' % (newline, newline))
            self.assertIn('uint nm_hash_u32(uint u)', out)
            self.assertIn('void main(){}', out)
        crlf_dup = '#include "shared/hash.glsl"\r\n#include "shared/hash.glsl"\r\n'
        with self.assertRaises(shader_includes.ShaderIncludeError) as ctx:
            shader_includes.expand_shader_includes(crlf_dup)
        self.assertIn('duplicate-include', str(ctx.exception))
        bare_eof = shader_includes.expand_shader_includes('#include "shared/hash.glsl"')
        self.assertIn('uint nm_hash_u32(uint u)', bare_eof)

        # A directive that closes a block comment on the same line is not at line start.
        commented = shader_includes.expand_shader_includes('/* x */#include "shared/hash.glsl"\n')
        self.assertIn('#include "shared/hash.glsl"', commented)
        self.assertNotIn('nm_hash_u32', commented)

    def test_shaders_pragma_three_precision_and_p014(self):
        for pragma, expected in (('shaders 1', '1'), ('shaders 1.5', '1.5'), ('shaders 1.0.353', '1.0.353')):
            ast = parse(lex(f'search synth\n{pragma}\nnoise().write(o0)\nrender(o0)\n'), self.registry)
            self.assertEqual(ast['shaders']['value'], expected)
            res = validate(ast, self.registry)
            self.assertEqual(res.get('shaders'), expected)
            self.assertEqual([], res['diagnostics'])

        # Contextual keyword: usable as a let variable name.
        ast_ctx = parse(lex('search synth\nlet shaders = 2\nnoise(octaves: shaders).write(o0)\nrender(o0)\n'), self.registry)
        self.assertIsNone(ast_ctx.get('shaders'))
        res_ctx = validate(ast_ctx, self.registry)
        self.assertEqual([], res_ctx['diagnostics'])

        for bad in (
            'shaders 1\nsearch synth\nnoise().write(o0)\n',
            'search synth\nshaders 2.0.1\nnoise().write(o0)\n',
            'search synth\nshaders 01\nnoise().write(o0)\n',
            'search synth\nshaders 1.02\nnoise().write(o0)\n',
            'search synth\nshaders 1.2.3.4\nnoise().write(o0)\n',
            'search synth\nshaders 1\nshaders 1.5\nnoise().write(o0)\n',
            'search synth\nnoise().write(o0)\nshaders 1\nrender(o0)\n',
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(DslSyntaxError) as ctx:
                    parse(lex(bad), self.registry)
                self.assertEqual(ctx.exception.diagnostic['code'], 'P014')

    def test_discrete_int_rounding_clamping_and_s016(self):
        self.assertEqual(discrete_int.js_round(0.5), 1)
        self.assertEqual(discrete_int.js_round(-0.5), 0)
        self.assertEqual(discrete_int.js_round(-1.5), -1)
        self.assertEqual(discrete_int.js_round(1.5), 2)
        self.assertEqual(discrete_int.js_round(math.nextafter(0.5, 0.0)), 0)

        def compile_noise(arg_expr):
            src = f'search synth\nnoise({arg_expr}).write(o0)\nrender(o0)\n'
            return validate(parse(lex(src), self.registry), self.registry)

        # Round-before-clamp: octaves range [1, 8]
        r_ok = compile_noise('octaves: 8.4')
        self.assertEqual(r_ok['plans'][0]['chain'][0]['args']['octaves'], 8)
        self.assertEqual([], r_ok['diagnostics'])

        r_clamp = compile_noise('octaves: 8.6')
        self.assertEqual(r_clamp['plans'][0]['chain'][0]['args']['octaves'], 8)
        self.assertEqual([d['code'] for d in r_clamp['diagnostics']], ['S002'])
        self.assertIn('got 9, clamped to 8', r_clamp['diagnostics'][0]['message'])

        r_half = compile_noise('speed: -0.5')
        self.assertEqual(r_half['plans'][0]['chain'][0]['args']['speed'], 0)
        self.assertEqual([], r_half['diagnostics'])

        # Non-finite and |rounded| >= 2^24 fail with S016 and fall back to default.
        for expr in ('loopOffset: 1 / 0', 'loopOffset: -1 / 0', 'loopOffset: 0 / 0',
                     'loopOffset: 16777216', 'loopOffset: -16777216'):
            with self.subTest(expr=expr):
                res = compile_noise(expr)
                self.assertEqual(res['plans'][0]['chain'][0]['args']['loopOffset'], 300)
                self.assertEqual([d['code'] for d in res['diagnostics']], ['S016'])

        r_max_exact = compile_noise('loopOffset: 16777215')
        self.assertEqual(r_max_exact['plans'][0]['chain'][0]['args']['loopOffset'], 16777215)
        self.assertEqual([], r_max_exact['diagnostics'])

        # Adjacent signed half-step ties straddle the exact-int limit. js_round ties
        # toward +infinity, so -16777215.5 becomes -16777215 (legal), while
        # 16777215.5 becomes 16777216 and must report S016 before any clamp.
        r_neg_half = compile_noise('loopOffset: -16777215.5')
        self.assertEqual(r_neg_half['plans'][0]['chain'][0]['args']['loopOffset'], -16777215)
        self.assertEqual([], r_neg_half['diagnostics'])

        r_pos_half = compile_noise('loopOffset: +16777215.5')
        self.assertEqual(r_pos_half['plans'][0]['chain'][0]['args']['loopOffset'], 300)
        self.assertEqual([d['code'] for d in r_pos_half['diagnostics']], ['S016'])

        # A bound at |value| >= 2^24 clamps the value out of the exact f32
        # integer range, so the coercion refuses after clamping.
        for min_val, max_val, value in ((discrete_int.EXACT_INT_LIMIT, None, 0),
                                        (None, -discrete_int.EXACT_INT_LIMIT, 0),
                                        (discrete_int.EXACT_INT_LIMIT, None, -5)):
            with self.subTest(min_val=min_val, max_val=max_val, value=value):
                ok, coerced, rounded, clamped, reason = discrete_int.coerce_discrete_int(
                    value, min_val, max_val)
                self.assertFalse(ok)
                self.assertIsNone(coerced)
                self.assertFalse(clamped)
                self.assertEqual(reason, 'out_of_exact_range')

        ok_in, coerced_in, _, _, _ = discrete_int.coerce_discrete_int(
            0, discrete_int.EXACT_INT_LIMIT - 1, None)
        self.assertTrue(ok_in)
        self.assertEqual(coerced_in, discrete_int.EXACT_INT_LIMIT - 1)

    def test_named_steps_reserve_authored_ids_and_count_let_calls_at_declaration(self):
        src = ('search synth\nmigration 9\nlet a = noise()\n'
               'a().write(o0)\nnoise().write(o1)\nnoise(_id: "noise_2").write(o2)')
        tree = parse(lex(src), self.registry)
        self.assertEqual(tree['migration'], {'value': 9, 'loc': {'line': 2, 'col': 1}})
        validated = validate(tree, self.registry)
        self.assertEqual(validated['migration'], 9)
        names = [(s.get('occurrence'), s.get('keyName')) for p in validated['plans']
                 for s in p['chain'] if not s.get('builtin')]
        self.assertEqual(names, [(None, None), ('noise_2', "noise_2'"), ('noise_3', 'noise_2')])
        self.assertEqual([d['code'] for d in validated['diagnostics']], ['S014'])

    def test_let_bound_negative_zero_keeps_its_sign(self):
        scalar = ('search synth\nlet z = -0\ncurl(intensity: z).write(o0)\nrender(o0)')
        validated = validate(parse(lex(scalar), self.registry), self.registry)
        values = [s['args']['intensity'] for p in validated['plans']
                  for s in p['chain'] if s.get('op') == 'synth.curl']
        self.assertEqual(values, [-0.0])
        self.assertEqual(math.copysign(1.0, values[0]), -1.0)

        vector = ('search synth, mixer, classicNoisedeck\nlet v = [-0, -0.5, -0]\n'
                  'remap(bgColor: v).write(o0)\nrender(o0)')
        validated = validate(parse(lex(vector), self.registry), self.registry)
        colors = [s['args']['bgColor'] for p in validated['plans']
                  for s in p['chain'] if s.get('op') == 'synth.remap']
        self.assertEqual(colors, [[-0.0, -0.5, -0.0]])
        for value in colors[0]:
            if value == 0:
                self.assertEqual(math.copysign(1.0, value), -1.0)

    def test_migration_bounds_and_surplus_arguments(self):
        for value in ('0', '4294967296', '1.5', '2\nmigration 3'):
            with self.subTest(value=value), self.assertRaises(DslSyntaxError) as caught:
                parse(lex('search synth\nmigration ' + value + '\nnoise().write(o0)'), self.registry)
            self.assertIn('migration', str(caught.exception))
        tree = parse(lex('search synth\nsolid(0.2, 0.6, 0.9).write(o0)'), self.registry)
        diagnostic = validate(tree, self.registry)['diagnostics'][-1]
        self.assertEqual((diagnostic['code'], diagnostic['severity']), ('S009', 'error'))
        self.assertEqual(diagnostic['location'], {'line': 2, 'column': 17})

    def test_surplus_positionals_in_bundled_editions(self):
        for version, args in [('1', '5, 1.0, true, 2'), ('1.0', '5, 1.0, true, 2, 3')]:
            src = f'search synth, filter\nshaders {version}\nnoise().posterize({args}).write(o0)'
            with self.subTest(version=version), self.assertRaises(CompileError) as caught:
                compile_graph(src, self.registry)
            self.assertEqual([(d['code'], d['severity']) for d in caught.exception.diagnostics],
                             [('S009', 'error')])

    def test_program_directives_and_seed_inheritance(self):
        for expression, seed in [('noise()', 8), ('noise(_seed: 7)', 61),
                                 ('noise(_id: "foo")', 1), ('noise(seed: 19)', 19),
                                 ('let x = noise()\nx()', 84)]:
            with self.subTest(expression=expression):
                src = 'search synth\nmigration 2\nseed 7\ngamut p3\n' + expression + '.write(o0)'
                tree = parse(lex(src), self.registry)
                self.assertEqual(tree['seed'], {'value': 7, 'loc': {'line': 3, 'col': 1}})
                self.assertEqual(tree['gamut'], {'value': 'p3', 'loc': {'line': 4, 'col': 1}})
                validated = validate(tree, self.registry)
                self.assertEqual((validated['seed'], validated['gamut']), (7, 'p3'))
                step = validated['plans'][0]['chain'][0]
                if 'seed: 19' in expression:
                    self.assertEqual(step['authoredSeeds'], ['seed'])
                else:
                    self.assertEqual(step['inheritedSeeds'], {'seed': True})
                graph = compile_graph(src, self.registry)
                self.assertEqual(graph['gamut'], 'p3')
                self.assertEqual(graph['passes'][0]['uniforms']['seed'], seed)
                self.assertNotIn('_seed', graph['passes'][0]['uniforms'])

    def test_seed_inherits_on_designated_non_seed_parameter(self):
        src = 'search synth, points, render\nseed 7\nnoise().pointsEmit().life().pointsRender().write(o0)'
        validated = validate(parse(lex(src), self.registry), self.registry)
        step = validated['plans'][0]['chain'][2]
        self.assertEqual(step['inheritedSeeds'], {'matrixSeed': True})
        self.assertEqual(step['args']['matrixSeed'], 210)

    def test_emitter_identity_through_particle_modifier_in_deck_exports(self):
        # Emitter state key follows the emitter's _id through the modifier chain, and
        # the downstream chain seed derives from that identity.
        results = {}
        for emit in ('pointsEmit()', 'pointsEmit(_id: "emit")'):
            src = ('search synth, points, render\nseed 7\nnoise().' + emit +
                   '.life().pointsRender().write(o0)\nrender(o0)')
            results[emit] = compile_graph(src, self.registry)
        plain, labelled = results['pointsEmit()'], results['pointsEmit(_id: "emit")']
        for graph in (plain, labelled):
            self.assertEqual(len(graph['passes']), 14)
            self.assertEqual(graph['passes'][0]['uniforms']['seed'], 8)
        self.assertEqual(plain['passes'][1]['uniforms']['seed'], 93)
        self.assertEqual(labelled['passes'][1]['uniforms']['seed'], 39)
        self.assertIn('global_xyz_node_1', plain['textures'])
        self.assertIn('global_xyz_id_emit@render.pointsEmit', labelled['textures'])
        self.assertEqual(labelled['elementKeys']['emit']['key'], 'id_emit@render.pointsEmit')
        # life() data stays chain-scoped: emitter identity never leaks into it.
        for graph in (plain, labelled):
            life_keys = sorted(k for k in graph['textures'] if k.startswith('global_life_data'))
            self.assertEqual(life_keys, ['global_life_data_chain_0'])

    def test_seeded_surface_chains_follow_the_parent_draw_key(self):
        for statement, seeds in [
                ('noise().blendMode(blendTex: noise())', [8, 93]),
                ('noise().blendMode(_seed: 11, blendTex: noise())', [8, 13]),
                ('noise().blendMode(_id: "m", blendTex: noise())', [8, 44]),
                ('noise().blendMode(blendTex: noise().blendMode(blendTex: noise()))', [8, 93, 40]),
                ('noise().applyMode(blendTex: noise())', [8, 18]),
                ('let x = noise()\nnoise().blendMode(blendTex: x())', [22, 84])]:
            with self.subTest(statement=statement):
                graph = compile_graph('search synth, mixer\nseed 7\n' + statement + '.write(o0)', self.registry)
                self.assertEqual([p['uniforms']['seed'] for p in graph['passes']
                                  if p['func'] == 'noise'], seeds)
        graph = compile_graph('search synth, mixer\nnoise().blendMode(_seed: 7, blendTex: noise()).write(o0)',
                              self.registry)
        self.assertEqual([p['uniforms']['seed'] for p in graph['passes'] if p['func'] == 'noise'], [1, 2])

    def test_seed_and_gamut_validation(self):
        for number in (0, 4294967295):
            tree = parse(lex(f'search synth\nseed {number}\nnoise().write(o0)'), self.registry)
            self.assertEqual(tree['seed']['value'], number)
        for directive, code in [('seed 4294967296', 'P011'), ('seed 1.0', 'P011'),
                                ('seed 1\nseed 0', 'P011'), ('gamut srgb', 'P012'),
                                ('gamut p3\ngamut p3', 'P012')]:
            with self.subTest(directive=directive), self.assertRaises(DslSyntaxError) as error:
                parse(lex('search synth\n' + directive + '\nnoise().write(o0)'), self.registry)
            self.assertEqual(error.exception.diagnostic['code'], code)
        with self.assertRaises(CompileError) as caught:
            compile_graph('search synth\nnoise(_seed: 4294967296).write(o0)', self.registry)
        self.assertEqual(caught.exception.diagnostics[0]['code'], 'S012')

    def test_particle_reader_keeps_its_emitter_identity(self):
        graph = compile_graph('search synth, render, points\n'
                              'noise().pointsEmit(_id: "source", stateSize: x64)'
                              '.buddhabrot().pointsRender().write(o0)', self.registry)
        record = graph['stepStateKeys']['2']
        binding = record['shared']['global_xyz']
        self.assertEqual(binding['ownerIdentity'], 'source')
        self.assertEqual(binding['ownerStep'], 1)
        self.assertEqual(binding['ownerKey'], graph['elementKeys']['source']['key'])
        self.assertEqual(binding['key'], graph['stepStateKeys']['1']['state']['global_xyz'])
        self.assertNotIn('global_xyz', record['state'])

    def test_element_id_validation_duplicates_and_expander_keying(self):
        # Valid _id on effect, read, write, and duplicate detection in traversal order
        src = (
            'search synth, filter, mixer\n'
            'reactionDiffusion(_id: "rdA", zoom: x4)'
            '.blendMode(blendTex: reactionDiffusion(_id: "rdA", zoom: x16))'
            '.write(o0, _id: "out0")\n'
            'read(o0, _id: "in0").write(o1)\n'
            'render(o1)\n'
        )
        validated = validate(parse(lex(src), self.registry), self.registry)
        self.assertEqual([d['code'] for d in validated['diagnostics']], ['S010'])
        steps0 = validated['plans'][0]['chain']
        self.assertEqual(steps0[0]['args']['_id'], 'rdA')
        self.assertFalse(steps0[0].get('idDuplicate', False))
        self.assertTrue(steps0[1].get('idDuplicate', False))
        self.assertEqual(steps0[-1]['args']['_id'], 'out0')
        self.assertEqual(validated['plans'][1]['chain'][0]['args']['_id'], 'in0')

        expanded = expand(validated, self.registry)
        key = element_state_key('rdA', 'synth.reactionDiffusion')
        self.assertEqual(key, 'id_rdA@synth.reactionDiffusion')
        self.assertIn('global_rd_state_' + key, expanded['textureSpecs'])
        self.assertEqual(expanded['textureSpecs']['global_rd_state_' + key]['width']['screenDivide'], 'zoom_' + key)
        # First pass carries stateId and does NOT leak _id into uniforms
        rd_pass = expanded['passes'][0]
        self.assertEqual(rd_pass.get('stateId'), key)
        self.assertNotIn('_id', rd_pass['uniforms'])
        # surface_manager recognizes keyed state textures
        self.assertTrue(surface_manager.is_state_surface(
            surface_manager.parse_global_name('global_xyz_id_emitA@render.pointsEmit')
        ))

        # Invalid _id forms + value-position read(_id:) -> S001
        for bad_src in (
            'search synth\nnoise(_id: 123).write(o0)\n',
            'search synth\nnoise(_id: "1bad").write(o0)\n',
            'search synth\nlet tag = "ok"\nnoise(_id: tag).write(o0)\n',
            'search synth, mixer\nnoise().write(o1)\nnoise().blendMode(blendTex: read(o1, _id: "val")).write(o0)\n',
        ):
            with self.subTest(bad_src=bad_src):
                r = validate(parse(lex(bad_src), self.registry), self.registry)
                self.assertTrue(any(d['code'] == 'S001' for d in r['diagnostics']))

        # _id inside a let used twice -> S011
        let_dup = (
            'search synth, mixer\n'
            'let n = noise(_id: "sharedLet")\n'
            'n().blendMode(blendTex: n()).write(o0)\n'
        )
        r_let = validate(parse(lex(let_dup), self.registry), self.registry)
        self.assertTrue(any(d['code'] == 'S011' for d in r_let['diagnostics']))

    def test_cooperating_groups_and_private_global_isolation(self):
        # Two distinct effects touching global_scratch WITHOUT cooperatingGroups isolate on 2.x,
        # share under shaders 1; two distinct effects WITH cooperatingGroups share on 2.x.
        reg = _make_custom_registry({
            'synth.genA': {
                'func': 'genA', 'namespace': 'synth', 'starter': True,
                'globals': {},
                'textures': {'global_scratch': {'width': 'screen', 'height': 'screen'}},
                'passes': [{'name': 'main', 'program': 'main', 'inputs': {}, 'outputs': {'fragColor': 'outputTex'}}],
                'shaders': {'main': {'frag': 'void main(){}'}},
            },
            'filter.filtB': {
                'func': 'filtB', 'namespace': 'filter',
                'globals': {},
                'textures': {'global_scratch': {'width': 'screen', 'height': 'screen'}},
                'passes': [{'name': 'main', 'program': 'main', 'inputs': {'inputTex': 'inputTex', 's': 'global_scratch'}, 'outputs': {'fragColor': 'outputTex'}}],
                'shaders': {'main': {'frag': 'void main(){}'}},
            },
            'filter.coopWriter': {
                'func': 'coopWriter', 'namespace': 'filter',
                'globals': {},
                'cooperatingGroups': [{'group': 'accum', 'role': 'writer', 'resources': {'global_buf': 'write'}}],
                'textures': {'global_buf': {'width': 'screen', 'height': 'screen'}},
                'passes': [{'name': 'main', 'program': 'main', 'inputs': {'inputTex': 'inputTex'}, 'outputs': {'fragColor': 'global_buf'}}],
                'outputTex': 'inputTex',
                'shaders': {'main': {'frag': 'void main(){}'}},
            },
            'filter.coopReader': {
                'func': 'coopReader', 'namespace': 'filter',
                'globals': {},
                'cooperatingGroups': [{'group': 'accum', 'role': 'reader', 'resources': {'global_buf': 'read'}}],
                'passes': [{'name': 'main', 'program': 'main', 'inputs': {'inputTex': 'inputTex', 'buf': 'global_buf'}, 'outputs': {'fragColor': 'outputTex'}}],
                'shaders': {'main': {'frag': 'void main(){}'}},
            },
        })

        # 2.x isolates undeclared global_scratch across distinct effects
        g2 = expand(validate(parse(lex('search synth, filter\ngenA().filtB().write(o0)\nrender(o0)\n'), reg), reg), reg)
        self.assertIn('global_scratch_chain_0', g2['textureSpecs'])
        self.assertIn('global_scratch_chain_0_node_1', g2['textureSpecs'])
        self.assertEqual(g2['passes'][1]['inputs']['s'], 'global_scratch_chain_0_node_1')

        # shaders 1 shares undeclared global_scratch across distinct effects
        g1 = expand(validate(parse(lex('search synth, filter\nshaders 1\ngenA().filtB().write(o0)\nrender(o0)\n'), reg), reg), reg)
        self.assertEqual(g1['passes'][1]['inputs']['s'], 'global_scratch_chain_0')

        # Explicit cooperatingGroups shares on 2.x and follows owner _id:
        gc = expand(validate(parse(lex('search synth, filter\ngenA().coopWriter(_id: "w1").coopReader().write(o0)\nrender(o0)\n'), reg), reg), reg)
        expected_buf = 'global_buf_' + element_state_key('w1', 'filter.coopWriter')
        self.assertEqual(gc['passes'][1]['outputs']['fragColor'], expected_buf)
        self.assertEqual(gc['passes'][2]['inputs']['buf'], expected_buf)

    def test_inline_starter_binding_and_shaders_1_rejection(self):
        # 2.x allows inline starter and binds upstream 2D texture to first unset surface input
        reg = _make_custom_registry({
            'synth.srcGen': {
                'func': 'srcGen', 'namespace': 'synth', 'starter': True,
                'globals': {},
                'passes': [{'name': 'main', 'program': 'main', 'inputs': {}, 'outputs': {'fragColor': 'outputTex'}}],
                'shaders': {'main': {'frag': 'void main(){}'}},
            },
            'render.inlineEmitter': {
                'func': 'inlineEmitter', 'namespace': 'render', 'starter': True,
                'globals': {
                    'heightTex': {'type': 'surface', 'default': 'none', 'colorModeUniform': 'fieldActive'},
                    'diffuseTex': {'type': 'surface', 'default': 'none', 'colorModeUniform': 'diffuseActive'},
                },
                'passes': [{'name': 'main', 'program': 'main', 'inputs': {'h': 'heightTex', 'd': 'diffuseTex'}, 'outputs': {'fragColor': 'outputTex'}}],
                'shaders': {'main': {'frag': 'void main(){}'}},
            },
        })
        src_2x = 'search synth, render\nsrcGen().inlineEmitter().write(o0)\nrender(o0)\n'
        val_2x = validate(parse(lex(src_2x), reg), reg)
        self.assertEqual([], [d for d in val_2x['diagnostics'] if d['code'] == 'S005'])
        emit_step = val_2x['plans'][0]['chain'][1]
        self.assertTrue(emit_step.get('inlineStarter'))
        exp_2x = expand(val_2x, reg)
        emit_pass = next(p for p in exp_2x['passes'] if p['func'] == 'inlineEmitter')
        self.assertEqual(emit_pass['inputs']['h'], 'node_0_out')
        self.assertEqual(emit_pass['uniforms'].get('fieldActive'), 1)
        self.assertEqual(emit_pass['inputs']['d'], 'none')

        # Authoring heightTex leaves upstream binding for the next unset surface (diffuseTex)
        src_2x_auth = 'search synth, render\nsrcGen().write(o1)\nsrcGen().inlineEmitter(heightTex: o1).write(o0)\nrender(o0)\n'
        val_auth = validate(parse(lex(src_2x_auth), reg), reg)
        exp_auth = expand(val_auth, reg)
        emit_auth = next(p for p in exp_auth['passes'] if p['func'] == 'inlineEmitter')
        self.assertEqual(emit_auth['inputs']['h'], 'global_o1')
        self.assertEqual(emit_auth['inputs']['d'], 'node_2_out')

        # shaders 1 rejects inline starter with S005
        src_1x = 'search synth, render\nshaders 1\nsrcGen().inlineEmitter().write(o0)\nrender(o0)\n'
        val_1x = validate(parse(lex(src_1x), reg), reg)
        self.assertTrue(any(d['code'] == 'S005' for d in val_1x['diagnostics']))

    def test_particle_surface_forwarding_and_override_isolation(self):
        reg = _make_custom_registry({
            'synth.gen': {
                'func': 'gen', 'namespace': 'synth', 'starter': True,
                'globals': {},
                'passes': [{'name': 'main', 'program': 'main', 'inputs': {}, 'outputs': {'fragColor': 'outputTex'}}],
                'shaders': {'main': {'frag': 'void main(){}'}},
            },
            'render.emit2x': {
                'func': 'emit2x', 'namespace': 'render', 'starter': True,
                'cooperatingGroups': [{'group': 'particles', 'role': 'owner', 'resources': {'global_xyz': 'write'}}],
                'globals': {
                    'heightTex': {'type': 'surface', 'default': 'none', 'colorModeUniform': 'fieldActive'},
                    'diffuseTex': {'type': 'surface', 'default': 'none', 'colorModeUniform': 'diffuseActive'},
                },
                'textures': {'global_xyz': {'width': 64, 'height': 64}},
                'passes': [{'name': 'emit', 'program': 'emit', 'inputs': {'h': 'heightTex', 'd': 'diffuseTex'}, 'outputs': {'fragColor': 'global_xyz'}}],
                'outputXyz': 'global_xyz',
                'shaders': {'emit': {'frag': 'void main(){}'}},
            },
            'points.behA': {
                'func': 'behA', 'namespace': 'points',
                'cooperatingGroups': [{'group': 'particles', 'role': 'reader-writer', 'resources': {'global_xyz': 'read-write'}}],
                'globals': {
                    'heightTex': {'type': 'surface', 'default': 'none', 'colorModeUniform': 'fieldActive'},
                    'diffuseTex': {'type': 'surface', 'default': 'none', 'colorModeUniform': 'diffuseActive'},
                },
                'passes': [{'name': 'step', 'program': 'step', 'inputs': {'xyz': 'inputXyz', 'heightTex': 'heightTex', 'diffuseTex': 'diffuseTex'}, 'outputs': {'fragColor': 'outputTex'}}],
                'outputXyz': 'inputXyz',
                'shaders': {'step': {'frag': 'void main(){}'}},
            },
            'points.behB': {
                'func': 'behB', 'namespace': 'points',
                'cooperatingGroups': [{'group': 'particles', 'role': 'reader-writer', 'resources': {'global_xyz': 'read-write'}}],
                'globals': {
                    'heightTex': {'type': 'surface', 'default': 'none', 'colorModeUniform': 'fieldActive'},
                    'diffuseTex': {'type': 'surface', 'default': 'none', 'colorModeUniform': 'diffuseActive'},
                },
                'passes': [{'name': 'step', 'program': 'step', 'inputs': {'xyz': 'inputXyz', 'heightTex': 'heightTex', 'diffuseTex': 'diffuseTex'}, 'outputs': {'fragColor': 'outputTex'}}],
                'outputXyz': 'inputXyz',
                'shaders': {'step': {'frag': 'void main(){}'}},
            },
        })
        src = (
            'search synth, render, points\n'
            'gen().write(o1)\n'
            'gen().write(o2)\n'
            'emit2x(heightTex: o1, diffuseTex: o2)'
            '.behA()'
            '.behB(heightTex: none)'
            '.behA()'
            '.write(o0)\n'
            'render(o0)\n'
        )
        graph = compile_graph(src, reg)
        beh_passes = [p for p in graph['passes'] if p['func'] in ('behA', 'behB')]
        self.assertEqual(len(beh_passes), 3)
        # First behA inherits heightTex=global_o1 (fieldActive=1) and diffuseTex=global_o2 (diffuseActive=1)
        self.assertEqual(beh_passes[0]['inputs']['heightTex'], 'global_o1')
        self.assertEqual(beh_passes[0]['inputs']['diffuseTex'], 'global_o2')
        self.assertEqual(beh_passes[0]['uniforms']['fieldActive'], 1)
        self.assertEqual(beh_passes[0]['uniforms']['diffuseActive'], 1)
        # behB explicitly overrides heightTex: none -> fieldActive=0, diffuseTex still inherited
        self.assertEqual(beh_passes[1]['inputs']['heightTex'], 'none')
        self.assertEqual(beh_passes[1]['uniforms']['fieldActive'], 0)
        self.assertEqual(beh_passes[1]['inputs']['diffuseTex'], 'global_o2')
        self.assertEqual(beh_passes[1]['uniforms']['diffuseActive'], 1)
        # Second behA still inherits emitter's heightTex=global_o1 and fieldActive=1 (no override leak!)
        self.assertEqual(beh_passes[2]['inputs']['heightTex'], 'global_o1')
        self.assertEqual(beh_passes[2]['uniforms']['fieldActive'], 1)

        # Second emitter resets forwarded surfaces so earlier emitter cannot leak
        src_reset = (
            'search synth, render, points\n'
            'gen().write(o1)\n'
            'emit2x(heightTex: o1).behA().emit2x(heightTex: none, diffuseTex: none).behB().write(o0)\n'
            'render(o0)\n'
        )
        g_reset = compile_graph(src_reset, reg)
        b_after = next(p for p in g_reset['passes'] if p['func'] == 'behB')
        self.assertEqual(b_after['inputs']['heightTex'], 'none')
        self.assertEqual(b_after['uniforms']['fieldActive'], 0)

    def test_portable_effect_v1_v2_admission(self):
        valid_v2 = {
            'format': 'noisemaker-portable-effect',
            'version': 2,
            'name': 'demo',
            'namespace': 'synth',
            'func': 'demo',
            'tiling': 'exact',
            'samplingRadius': 0,
            'loopLevel': 'exact',
            'includes': ['shared/hash.glsl'],
            'cooperatingGroups': [{'group': 'demo', 'role': 'owner', 'resources': {'global_s': 'read-write'}}],
            'globals': {},
            'passes': {
                'main': {'program': 'main', 'inputs': {}, 'outputs': {'fragColor': 'outputTex'}},
            },
        }
        self.assertEqual([], effect_validator.validate_effect_definition(valid_v2))

        # Authoritative tiling="overlap" (scalar + expression forms), tiling="none",
        # ui.control="surface", unset behaviors, and inputColor pipeline input.
        valid_overlap_expr = {
            'format': 'noisemaker-portable-effect',
            'version': 2,
            'name': 'overlapDemo',
            'namespace': 'user',
            'func': 'overlapDemo',
            'tiling': 'overlap',
            'samplingRadius': {
                'max': [
                    {'px': 4, 'renderScale': True},
                    {'param': 'radius', 'scale': 1.5, 'add': 1, 'min': 0, 'max': 16, 'abs': True, 'renderScale': True},
                    {'sum': [{'px': 1}, {'prod': [{'param': 'radius'}, {'px': 2}]}]},
                ],
            },
            'loopLevel': 'noise',
            'globals': {
                'radius': {'type': 'float', 'default': 2.0, 'uniform': 'radius'},
                'heightTex': {
                    'type': 'surface', 'default': 'none', 'unset': 'black',
                    'ui': {'label': 'height', 'control': 'surface'},
                },
                'chainTex': {
                    'type': 'surface', 'default': 'inputTex', 'unset': 'chain',
                    'ui': {'label': 'chain', 'control': 'surface'},
                },
                'namedTex': {
                    'type': 'surface', 'default': 'noise', 'unset': 'named',
                },
            },
            'passes': {
                'main': {'program': 'main', 'inputs': {'c': 'inputColor', 'h': 'heightTex'}, 'outputs': {'fragColor': 'outputTex'}},
            },
        }
        self.assertEqual([], effect_validator.validate_effect_definition(valid_overlap_expr))

        valid_none = dict(valid_v2, tiling='none', tilingReason='reads frame history')
        valid_none.pop('samplingRadius', None)
        self.assertEqual([], effect_validator.validate_effect_definition(valid_none))

        # Object-keyed passes normalize cleanly in EffectRegistry; starter derivation treats
        # inputGeo and src as non-starters while keeping selfTex/feedback generators as starters.
        reg = _make_custom_registry({
            'synth.demo': valid_v2,
            'user.geoFilter': {
                'format': 'noisemaker-portable-effect', 'version': 2,
                'name': 'geoFilter', 'namespace': 'user', 'func': 'geoFilter',
                'globals': {},
                'passes': {'main': {'program': 'main', 'inputs': {'g': 'inputGeo'}, 'outputs': {'fragColor': 'outputTex'}}},
            },
            'user.srcFilter': {
                'format': 'noisemaker-portable-effect', 'version': 2,
                'name': 'srcFilter', 'namespace': 'user', 'func': 'srcFilter',
                'globals': {},
                'passes': {'main': {'program': 'main', 'inputs': {'s': 'src'}, 'outputs': {'fragColor': 'outputTex'}}},
            },
            'user.fbGen': {
                'format': 'noisemaker-portable-effect', 'version': 2,
                'name': 'fbGen', 'namespace': 'user', 'func': 'fbGen',
                'globals': {},
                'passes': {'main': {'program': 'main', 'inputs': {'prev': 'selfTex', 'fb': 'feedback'}, 'outputs': {'fragColor': 'outputTex'}}},
            },
        })
        eff = reg.get_effect('synth.demo')
        self.assertIsNotNone(eff)
        self.assertIsInstance(eff.passes, list)
        self.assertEqual(len(eff.passes), 1)
        self.assertEqual(eff.passes[0]['name'], 'main')
        self.assertFalse(reg.is_starter_op('user.geoFilter'))
        self.assertFalse(reg.is_starter_op('user.srcFilter'))
        self.assertTrue(reg.is_starter_op('user.fbGen'))

        # Legacy definitions without `format` remain accepted regardless of `version`
        legacy_with_ver = {
            'name': 'legacyDemo',
            'namespace': 'synth',
            'func': 'legacyDemo',
            'version': 1,
            'globals': {},
            'passes': [{'name': 'main', 'program': 'main', 'inputs': {}, 'outputs': {'fragColor': 'outputTex'}}],
        }
        self.assertEqual([], effect_validator.validate_effect_definition(legacy_with_ver))
        reg_legacy = _make_custom_registry({'synth.legacyDemo': legacy_with_ver})
        self.assertIsNotNone(reg_legacy.get_effect('synth.legacyDemo'))

        # Fail closed on bad format, v1, v3, invalid tiling/samplingRadius/loopLevel,
        # malformed cooperatingGroups, invalid unset, and ui.control="surface" on non-texture globals.
        for bad_ver_num in (1, 3):
            bad_ver = dict(valid_v2, version=bad_ver_num)
            self.assertTrue(effect_validator.validate_effect_definition(bad_ver))
            with self.assertRaises(ValueError):
                EffectRegistry().register(bad_ver)
        bad_fmt = dict(valid_v2, format='other.effect')
        self.assertTrue(effect_validator.validate_effect_definition(bad_fmt))
        with self.assertRaises(ValueError):
            EffectRegistry().register(bad_fmt)
        for bad_tiling_def in (
            dict(valid_v2, tiling='periodic'),
            {k: v for k, v in dict(valid_v2, tiling='overlap').items() if k != 'samplingRadius'},
            dict(valid_v2, tiling='overlap', samplingRadius=1, tilingReason='forbidden'),
            dict(valid_v2, tiling='overlap', samplingRadius=-1),
            dict(valid_v2, tiling='overlap', samplingRadius={}),
            dict(valid_v2, tiling='overlap', samplingRadius={'param': 'missing'}),
            dict(valid_v2, tiling='overlap', samplingRadius={'max': []}),
            dict(valid_v2, tiling='exact', samplingRadius=2),
            dict(valid_v2, tiling='exact', tilingReason='forbidden'),
            {k: v for k, v in dict(valid_v2, tiling='none').items() if k != 'samplingRadius'},
            dict(valid_v2, tiling='none', tilingReason='stateful', samplingRadius=1),
        ):
            self.assertTrue(effect_validator.validate_effect_definition(bad_tiling_def))
        self.assertTrue(effect_validator.validate_effect_definition(dict(valid_v2, loopLevel='invalid')))
        for bad_cg in (
            'not-a-list',
            [],
            [{'group': 'demo', 'role': 'owner', 'resources': {}}],
            [{'group': 'demo', 'role': 'owner', 'resources': {'not_global': 'read'}}],
            [{'group': 'demo', 'role': 'owner', 'resources': {'global_s': 'bogus'}}],
            [{'group': 'demo', 'role': 'owner', 'resources': {'global_s': 'write'}},
             {'group': 'demo', 'role': 'reader', 'resources': {'global_s': 'read'}}],
        ):
            self.assertTrue(effect_validator.validate_effect_definition(dict(valid_v2, cooperatingGroups=bad_cg)))
        self.assertTrue(effect_validator.validate_effect_definition(dict(valid_v2, globals={
            'x': {'type': 'float', 'default': 0.5, 'ui': {'control': 'surface'}},
        })))
        self.assertTrue(effect_validator.validate_effect_definition(dict(valid_v2, globals={
            'x': {'type': 'float', 'default': 0.5, 'unset': 'black'},
        })))
        self.assertTrue(effect_validator.validate_effect_definition(dict(valid_v2, globals={
            's': {'type': 'surface', 'default': 'none', 'unset': 'named'},
        })))

        # 2.x global metadata fields: displayOrder, inheritsSeed, unset
        with_global_meta = dict(valid_v2, globals={
            'mode': {'type': 'int', 'default': 0, 'choices': {'a': 0, 'b': 1}, 'displayOrder': ['a', 'b'], 'uniform': 'mode'},
            'seed': {'type': 'int', 'default': 1, 'min': 1, 'max': 100, 'inheritsSeed': True, 'uniform': 'seed'},
            'tex': {'type': 'surface', 'default': 'none', 'unset': 'black'},
        })
        self.assertEqual([], effect_validator.validate_effect_definition(with_global_meta))

        # convert-definitions.mjs refuses Portable v1/v3 without writing output
        import json as _json
        import subprocess as _sp
        for bad_ver_num in (1, 3):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ref_root = root / 'ref'
                eff_dir = ref_root / 'shaders' / 'effects' / 'synth' / 'badPort'
                eff_dir.mkdir(parents=True)
                (ref_root / 'shaders' / 'effects' / 'manifest.json').write_text(
                    _json.dumps({'synth/badPort': {'starter': True}}), encoding='utf-8'
                )
                (eff_dir / 'definition.json').write_text(
                    _json.dumps(dict(valid_v2, name='badPort', func='badPort', version=bad_ver_num)),
                    encoding='utf-8',
                )
                out_dir = root / 'out'
                env = {**os.environ, 'NM_REFERENCE_ROOT': str(ref_root), 'NM_OUT_DIR': str(out_dir)}
                res = _sp.run(
                    ['node', str(REPO / 'tools' / 'convert-definitions.mjs'), 'synth/badPort'],
                    cwd=str(REPO), env=env, capture_output=True, text=True,
                )
                self.assertNotEqual(res.returncode, 0)
                self.assertFalse(out_dir.exists())

    def test_emitter_state_size_preserved_on_2x_and_legacy_under_shaders_1(self):
        emit_def = {
            'name': 'emitSt',
            'namespace': 'render',
            'func': 'emitSt',
            'cooperatingGroups': [{'group': 'particles', 'role': 'owner', 'resources': {'global_xyz': {'kind': 'texture', 'role': 'owner'}}}],
            'textures': {'global_xyz': {'width': {'param': 'stateSize', 'default': 256}, 'height': {'param': 'stateSize', 'default': 256}, 'format': 'rgba32f'}},
            'globals': {'stateSize': {'type': 'int', 'default': 256, 'uniform': 'stateSize'}},
            'passes': [{'program': 'emit', 'inputs': {}, 'outputs': {'color': 'global_xyz'}}],
        }
        beh_def = {
            'name': 'behSt',
            'namespace': 'points',
            'func': 'behSt',
            'cooperatingGroups': [{'group': 'particles', 'role': 'member', 'resources': {'global_xyz': {'kind': 'texture', 'role': 'reader'}}}],
            'textures': {'global_zState': {'width': {'param': 'stateSize', 'default': 512}, 'height': {'param': 'stateSize', 'default': 512}, 'format': 'rgba32f'}},
            'globals': {'stateSize': {'type': 'int', 'default': 512, 'uniform': 'stateSize'}},
            'passes': [{'program': 'step', 'inputs': {'inputTex': 'inputTex', 'xyzTex': 'global_xyz'}, 'outputs': {'color': 'global_zState'}}],
        }
        reg = _make_custom_registry({'render.emitSt': emit_def, 'points.behSt': beh_def})
        g2 = compile_graph('search render, points\nemitSt(stateSize: 64).behSt().emitSt().behSt().write(o0)\nrender(o0)\n', reg)
        self.assertFalse(g2['passes'][0].get('inheritsStateSize', False))
        self.assertEqual(g2['passes'][0]['uniforms']['stateSize'], 64)
        self.assertTrue(g2['passes'][1].get('inheritsStateSize', False))
        self.assertEqual(g2['passes'][1]['uniforms']['stateSize'], 64)
        self.assertEqual(g2['passes'][1]['uniforms']['stateSize_node_0'], 64)
        self.assertFalse(g2['passes'][2].get('inheritsStateSize', False))
        self.assertEqual(g2['passes'][2]['uniforms']['stateSize'], 256)
        self.assertTrue(g2['passes'][3].get('inheritsStateSize', False))
        self.assertEqual(g2['passes'][3]['uniforms']['stateSize'], 256)

        g1 = compile_graph('search render, points\nshaders 1\nemitSt(stateSize: 64).behSt().write(o0)\nrender(o0)\n', reg)
        self.assertFalse(g1['passes'][1].get('inheritsStateSize', False))
        self.assertEqual(g1['passes'][1]['uniforms']['stateSize'], 512)

    def test_keyed_volume_size_handoff_and_int_uniform_specs_automation(self):
        from td.noisemaker.runtime import automation
        vol_src = (
            'search synth3d, render\n'
            'noise3d(_id: "volA", volumeSize: 32, octaves: 1, speed: 0).write3d(vol0, geo0)\n'
            'read3d(vol0, geo0).render3d().write(o0)\n'
            'render(o0)\n'
        )
        g = compile_graph(vol_src, self.registry)
        expected_param = 'volumeSize_id_volA@synth3d.noise3d'
        render_pass = next(p for p in g['passes'] if p.get('func') == 'render3d')
        self.assertEqual(render_pass['uniforms'].get(expected_param), 32)
        self.assertEqual(g['textures']['global_vol0']['width']['param'], expected_param)

        ng = compile_graph('search synth\nnoise(seed: 1).write(o0)\nrender(o0)\n', self.registry)
        seed_spec = ng['passes'][0]['uniformSpecs'].get('seed')
        self.assertIsNotNone(seed_spec)
        self.assertEqual(seed_spec.get('type'), 'int')

        osc = {'type': 'Oscillator', 'oscType': 2, 'speed': 1, 'offset': 0, 'min': 0, 'max': 1}
        self.assertEqual(automation.resolve_uniform_value(osc, 0.25, {'type': 'int', 'min': -5, 'max': 5}), -2)
        self.assertEqual(automation.resolve_uniform_value(osc, 0.75, {'type': 'int', 'min': -5, 'max': 5}), 3)
        self.assertEqual(
            automation.resolve_uniform_value(osc, 0.25, {'type': 'int', 'min': -5, 'max': 5}, legacy_1x=True),
            -2.5,
        )

    def test_repeated_particle_behaviors_and_renderers_isolate_private_state_on_bundled_catalog(self):
        # Use spatially varying noise() (never solid()) to drive flow().
        src = (
            'search synth, points, render\n'
            'noise().write(o1)\n'
            'noise().pointsEmit().flow(heightTex: read(o1)).flow(heightTex: read(o1))'
            '.pointsRender().pointsRender().write(o0)\n'
            'render(o0)\n'
        )
        g = compile_graph(src, self.registry)
        flow_base_keys = [
            p['outputs'].get('outBaseColor')
            for p in g['passes']
            if p.get('func') == 'flow' and str(p['outputs'].get('outBaseColor', '')).startswith('global_flow_base_color')
        ]
        # Distinct per-instance private base-color state for the two flow() steps
        unique_flow_bases = set(flow_base_keys)
        self.assertEqual(len(unique_flow_bases), 2, f'expected 2 isolated flow base-color keys, got {flow_base_keys}')

        trail_keys = [
            k for k in g['textures']
            if k.startswith('global_points_trail')
        ]
        self.assertEqual(len(set(trail_keys)), 2, f'expected 2 isolated points_trail keys, got {trail_keys}')

        # Emitter's shared particle state (global_xyz/vel/rgba) is still shared across the pipeline
        xyz_keys = [k for k in g['textures'] if k.startswith('global_xyz_')]
        self.assertEqual(len(set(xyz_keys)), 1, f'expected 1 shared global_xyz key, got {xyz_keys}')

    def test_bundled_legacy_1x_editions_supply_and_backend_wiring(self):
        from types import SimpleNamespace
        from unittest import mock
        from noisemaker.compiler import compile_dsl, CompileError, legacy_1x
        from noisemaker.runtime.render_graph import RenderGraph

        ed_1 = legacy_1x.get_legacy_edition('1')
        ed_10 = legacy_1x.get_legacy_edition('1.0')
        ed_10353 = legacy_1x.get_legacy_edition('1.0.353')
        self.assertEqual(ed_1['version'], '1.5.48')
        self.assertEqual(ed_10['version'], '1.0.359')
        self.assertEqual(ed_10353['version'], '1.0.353')
        self.assertNotEqual(ed_1['revision'], ed_10['revision'])
        self.assertNotEqual(ed_10['revision'], ed_10353['revision'])
        self.assertNotEqual(ed_1['contentDigest'], ed_10['contentDigest'])
        self.assertNotEqual(ed_10['contentDigest'], ed_10353['contentDigest'])
        self.assertNotEqual(
            legacy_1x.get_legacy_shader_hash('1.0', 'render', 'renderLandscape3d', 'landscape'),
            legacy_1x.get_legacy_shader_hash('1.0.353', 'render', 'renderLandscape3d', 'landscape'),
        )
        self.assertNotEqual(
            legacy_1x.get_legacy_shader('1.0', 'render', 'renderLandscape3d', 'landscape'),
            legacy_1x.get_legacy_shader('1.0.353', 'render', 'renderLandscape3d', 'landscape'),
        )

        # Unbundled 1.x edition fails closed
        with self.assertRaises(CompileError) as ctx:
            compile_dsl('search synth\nshaders 1.0.999\nnoise().write(o0)\nrender(o0)\n')
        self.assertIn('ERR_UNSUPPORTED_SHADERS_EDITION', str(ctx.exception))

        # Compiled 1.x graph preserves `shaders` and switches TDBackend to legacy shader + automation path
        g1 = compile_dsl(
            'search synth\nshaders 1.0\n'
            'noise(octaves: osc(type: saw, min: 0, max: 1, speed: 1, offset: 0)).write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual(g1.get('shaders'), '1.0')
        rg1 = RenderGraph.from_dict(g1)
        self.assertTrue(rg1.is_legacy_1x)
        # Modify the non-legacyRound int spec range to verify 1.x vs 2.x automation wiring in TDBackend
        rg1.passes[0].uniform_specs['octaves'] = {'type': 'int', 'min': -5, 'max': 5}
        rg1.passes[0].uniforms['octaves'] = {'type': 'Oscillator', 'oscType': 2, 'speed': 1, 'offset': 0, 'min': 0, 'max': 1}

        class FakeConn:
            def connect(self, _op):
                pass

        class FakeParent:
            def __init__(self):
                self.ops = []

            def create(self, _op_type, name):
                op = SimpleNamespace(
                    name=name, text='', par=SimpleNamespace(),
                    inputConnectors=[FakeConn() for _ in range(8)],
                )
                self.ops.append(op)
                return op

        parent = FakeParent()
        # Deliberately pass a non-existent rolling shaders_root to prove legacy_1x never reads rolling files
        backend = td_backend.TDBackend(parent, '/nonexistent/rolling/shaders', time=0.25)
        with mock.patch.object(td_backend, '_in_td', return_value=True), \
                mock.patch.object(td_backend, '_td', side_effect=lambda name: name), \
                mock.patch.object(td_backend.uniform_binder, 'bind_uniforms') as mock_bind:
            backend.build(rg1)
            self.assertTrue(backend._legacy_1x)
            bound_vals = mock_bind.call_args_list[-1][0][1]
            # 1.x non-legacyRound int automation preserves raw float (-2.5), unlike 2.x (-2)
            self.assertEqual(bound_vals.get('octaves'), -2.5)
            # Refresh preserves legacy_1x wiring too
            mock_bind.reset_mock()
            backend.refresh_uniforms(0.25)
            refreshed_vals = mock_bind.call_args_list[-1][0][1]
            self.assertEqual(refreshed_vals.get('octaves'), -2.5)
            # Shader source came from immutable 1.0.359 archive
            dat_texts = [op.text for op in parent.ops if op.text]
            self.assertTrue(any('NM_INPUTS' in t for t in dat_texts))

    def test_host_visible_element_keys_step_state_keys_and_collision_free_native_names(self):
        from noisemaker.compiler import compile_dsl
        from noisemaker.runtime.render_graph import RenderGraph

        src = (
            'search synth\n'
            'reactionDiffusion(_id: "rdA", zoom: x4).write(o0)\n'
            'render(o0)\n'
        )
        g = compile_dsl(src)
        self.assertIn('elementKeys', g)
        self.assertIn('stepStateKeys', g)
        expected_key = element_state_key('rdA', 'synth.reactionDiffusion')
        self.assertEqual(g['elementKeys']['rdA']['key'], expected_key)
        self.assertEqual(g['elementKeys']['rdA']['state'].get('global_rd_state'), 'global_rd_state_' + expected_key)
        self.assertEqual(g['elementKeys']['rdA']['state'].get('zoom'), 'zoom_' + expected_key)

        rg = RenderGraph.from_dict(g)
        self.assertEqual(rg.key_of('rdA', 'global_rd_state'), 'global_rd_state_' + expected_key)
        self.assertEqual(rg.key_of('rdA', 'zoom'), 'zoom_' + expected_key)
        self.assertIsNone(rg.key_of('missing', 'zoom'))
        step0_keys = rg.state_keys_of(0)
        self.assertIsNotNone(step0_keys)
        self.assertEqual(step0_keys.get('global_rd_state'), 'global_rd_state_' + expected_key)

        # Collision-free TouchDesigner native operator name mapping
        n_at = surface_manager.native_op_name('id_a@synth.noise')
        n_under = surface_manager.native_op_name('id_a_synth_noise')
        self.assertNotEqual(n_at, n_under)
        self.assertRegex(n_at, r'^[A-Za-z0-9_]+$')
        self.assertEqual(surface_manager.native_op_name('plain_name_0'), 'plain_name_0')

    def test_include_strict_rules_tracked_hash_and_canonical_digest_vector(self):
        import hashlib as _hl
        import subprocess as _sp

        tracked_hash = REPO / 'td' / 'noisemaker' / 'shaders' / 'shared' / 'hash.glsl'
        self.assertTrue(tracked_hash.is_file())
        self.assertEqual(
            _hl.sha256(tracked_hash.read_bytes()).hexdigest(),
            'ff344cac9fb57908e667a62217cdff5ec99dc0643641a5b1cf08877a7a2236a9',
        )

        # Trailing comments on #include directive lines are rejected
        for bad_line in (
            '#include "shared/hash.glsl" // trailing\nvoid main(){}\n',
            '#include "shared/hash.glsl" /* trailing */\nvoid main(){}\n',
        ):
            with self.assertRaises(shader_includes.ShaderIncludeError):
                shader_includes.expand_shader_includes(bad_line)

        # Duplicate includes in one stage fail closed with duplicate-include
        with self.assertRaises(shader_includes.ShaderIncludeError) as dup_ctx:
            shader_includes.expand_shader_includes(
                '#include "shared/hash.glsl"\n#include "shared/hash.glsl"\nvoid main(){}\n'
            )
        self.assertIn('duplicate-include', str(dup_ctx.exception))

        # Fixed cross-engine canonical u64be nm-include-v1 digest vector
        stage_src = '#include "shared/hash.glsl"\nvoid main(){}\n'
        dep_src = 'uint h(){return 1u;}\n'
        _exp, digest, deps = shader_includes.expand_and_digest_shader_includes(
            'glsl/main.glsl',
            stage_src,
            resolver=lambda t: dep_src if t == 'shared/hash.glsl' else None,
        )
        self.assertEqual(
            digest,
            'd70f5102b3651409f6b64e5d6c92c6db88333a75576b16ececebbe3824efb5f0',
        )
        self.assertEqual(deps, {'shared/hash.glsl': dep_src})

        # tools/convert-shaders.mjs enforces the same trailing-comment and duplicate-include rules
        for bad_name, bad_glsl in (
            ('trailing', '#include "shared/hash.glsl" // trailing\nout vec4 fragColor;\nvoid main(){ fragColor = vec4(1.0); }\n'),
            ('dup', '#include "shared/hash.glsl"\n#include "shared/hash.glsl"\nout vec4 fragColor;\nvoid main(){ fragColor = vec4(1.0); }\n'),
        ):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ref_root = root / 'ref'
                shared_dir = ref_root / 'shaders' / 'shared'
                glsl_dir = ref_root / 'shaders' / 'effects' / 'synth' / 'incProbe' / 'glsl'
                shared_dir.mkdir(parents=True)
                glsl_dir.mkdir(parents=True)
                (shared_dir / 'hash.glsl').write_text(dep_src, encoding='utf-8')
                (glsl_dir / 'incProbe.glsl').write_text(bad_glsl, encoding='utf-8')
                out_dir = root / 'out'
                env = {**os.environ, 'NM_REFERENCE_ROOT': str(ref_root), 'NM_OUT_DIR': str(out_dir)}
                res = _sp.run(
                    ['node', str(REPO / 'tools' / 'convert-shaders.mjs'), 'synth/incProbe'],
                    cwd=str(REPO), env=env, capture_output=True, text=True,
                )
                self.assertNotEqual(res.returncode, 0, f'expected failure for {bad_name}')
                if bad_name == 'dup':
                    self.assertIn('duplicate-include', res.stderr + res.stdout)

    def test_legacy_1x_user_overlay_and_choice_int_uniform_specs(self):
        from noisemaker.compiler import legacy_1x

        caller_reg = EffectRegistry.load_from_directory()
        user_def = {
            'format': 'noisemaker-portable-effect',
            'version': 2,
            'name': 'CustomTint',
            'namespace': 'user',
            'func': 'customTint',
            'globals': {
                'mode': {'type': 'int', 'default': 0, 'choices': {'warm': 0, 'cool': 1}, 'uniform': 'mode'},
                'gate': {'type': 'int', 'default': 1, 'choices': {'off': 0, 'on': 1}, 'uniform': 'gate'},
            },
            'passes': [
                {
                    'name': 'tint',
                    'program': 'tint',
                    'conditions': {'runIf': [{'uniform': 'gate', 'equals': 1}]},
                    'inputs': {'inputTex': 'inputTex'},
                    'outputs': {'fragColor': 'outputTex'},
                },
            ],
        }
        caller_reg.register(user_def)

        # On 2.x, both non-conditional and conditional choice-int selectors emit uniformSpecs.
        graph_2x = compile_graph('search synth, user\nnoise().customTint(mode: cool).write(o0)\nrender(o0)\n', caller_reg)
        user_2x = [p for p in graph_2x['passes'] if p.get('namespace') == 'user' and p.get('func') == 'customTint']
        self.assertEqual(len(user_2x), 1)
        self.assertEqual(user_2x[0]['uniformSpecs'].get('mode'), {'type': 'int'})
        self.assertEqual(user_2x[0]['uniformSpecs'].get('gate'), {'type': 'int', 'legacyRound': True})

        for pragma in ('1', '1.0', '1.0.353'):
            dsl = f'search synth, user\nshaders {pragma}\nnoise().customTint(mode: cool).write(o0)\nrender(o0)\n'
            graph = compile_graph(dsl, caller_reg)
            self.assertEqual(graph.get('shaders'), pragma)
            user_passes = [p for p in graph['passes'] if p.get('namespace') == 'user' and p.get('func') == 'customTint']
            self.assertEqual(len(user_passes), 1)
            # Under legacy 1.x editions, only conditional choice-int selectors carry a uniformSpec.
            self.assertNotIn('mode', user_passes[0]['uniformSpecs'])
            self.assertEqual(user_passes[0]['uniformSpecs'].get('gate'), {'type': 'int', 'legacyRound': True})
            self.assertIsNone(legacy_1x.get_legacy_registry(pragma).get_effect('user.customTint'))

        # TDBackend._load_effect_frag routes user.* passes outside legacy_1x
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            user_shader = root / 'user' / 'customTint' / 'tint.frag'
            user_shader.parent.mkdir(parents=True)
            user_shader.write_text('out vec4 fragColor; void main(){ fragColor = vec4(1.0); }\n', encoding='utf-8')
            be = td_backend.TDBackend(None, shaders_root=str(root))

            class _FakePass:
                namespace = 'user'
                func = 'customTint'
                prog_name = 'tint'

            class _FakeGraph:
                shaders = '1'

            loaded = be._load_effect_frag(_FakePass(), _FakeGraph())
            self.assertIn('fragColor = vec4(1.0)', loaded)

    def test_legacy_1x_program_and_selector_metadata(self):
        from noisemaker.compiler import compile_dsl

        expected_programs = {
            'cnd_caustic': ('node_0_caustic__NOISE_TYPE_10', {'NOISE_TYPE': 10}, True, 'interp'),
            'cnd_moodscape': ('node_0_moodscape__COLOR_MODE_2__NOISE_TYPE_10', {'COLOR_MODE': 2, 'NOISE_TYPE': 10}, True, 'interp'),
            'cnd_noise3d': ('node_0_noise3d__NOISE_TYPE_12', {'NOISE_TYPE': 12}, False, 'type'),
            'noise3d': ('node_0_noise3d__NOISE_TYPE_12', {'NOISE_TYPE': 12}, False, 'type'),
            'splat': ('node_1_splat', {}, False, 'loopOffset'),
        }
        programs_dir = Path(__file__).resolve().parent / 'programs'
        for name, (prog_key, defines, has_layout, omitted_selector) in expected_programs.items():
            raw = (programs_dir / f'{name}.dsl').read_text(encoding='utf-8').splitlines()
            dsl = raw[0] + '\nshaders 1\n' + '\n'.join(raw[1:]) + '\n'
            graph = compile_dsl(dsl)
            self.assertEqual(graph.get('shaders'), '1', name)
            self.assertIn('blit', graph['programs'], name)
            self.assertIn(prog_key, graph['programs'], name)
            entry = graph['programs'][prog_key]
            self.assertEqual(entry['defines'], defines, name)
            if has_layout:
                self.assertIn('resolution', entry['uniformLayout'], name)
            else:
                self.assertEqual(entry['uniformLayout'], {}, name)
            self.assertNotIn(omitted_selector, graph['passes'][0]['uniformSpecs'], name)

        # Current 2.x edition keeps choice-int uniformSpecs on non-conditional selectors.
        g2 = compile_dsl('search synth\nnoise(seed: 1).write(o0)\nrender(o0)\n')
        self.assertEqual(g2['passes'][0]['uniformSpecs'].get('type'), {'type': 'int'})

    def test_seeded_random_numeric_and_value_arguments(self):
        from noisemaker.compiler import compile_dsl
        from noisemaker.compiler.lang import draws

        # GAP-036 reproduction: seeded rand() evaluates deterministically per seed,
        # repeats identically for the same seed, and leaves explicit numeric args unchanged.
        expected_scales = [
            (7, 3.083866596221924),
            (8, 4.496565103530884),
            (7, 3.083866596221924),
        ]
        for seed, expected in expected_scales:
            src = f'search synth\nseed {seed}\nnoise(scaleX: rand(1, 5)).write(o0)\nrender(o0)\n'
            graph = compile_dsl(src)
            self.assertEqual(graph['passes'][0]['uniforms']['scaleX'], expected)
            self.assertEqual(
                expected,
                draws.rand_from(draws.draw_u32(seed, 'synth.noise@noise_1/scaleX'), 1, 5),
            )

        control = compile_dsl('search synth\nseed 7\nnoise(scaleX: 42).write(o0)\nrender(o0)\n')
        self.assertEqual(control['passes'][0]['uniforms']['scaleX'], 42)

        unseeded = compile_dsl('search synth\nnoise(scaleX: rand(1, 5)).write(o0)\nrender(o0)\n')
        self.assertEqual(
            unseeded['passes'][0]['uniforms']['scaleX'],
            draws.rand_from(draws.draw_u32(0, 'synth.noise@noise_1/scaleX'), 1, 5),
        )

        # All random constructs: rand, randInt, chance, pick, randColor, choices (excluding ':'),
        # deferred arithmetic, call-level seed:, _seed: / _id: scopes, and let bindings.
        multi = compile_graph(
            'search synth, filter\nseed 7\n'
            'noise(scaleY: rand(1, 10), octaves: randInt(1, 4), ridges: chance(0.5), '
            'colorMode: pick(mono, rgb))\n'
            '  .tint(color: randColor(s: 1, v: 1))\n'
            '  .write(o0)\nrender(o0)\n',
            self.registry,
        )
        nu = multi['passes'][0]['uniforms']
        self.assertEqual(nu['scaleY'], draws.rand_from(draws.draw_u32(7, 'synth.noise@noise_1/scaleY'), 1, 10))
        self.assertEqual(nu['octaves'], draws.rand_int_from(draws.draw_u32(7, 'synth.noise@noise_1/octaves'), 1, 4))
        self.assertEqual(nu['ridges'], draws.chance_from(draws.draw_u32(7, 'synth.noise@noise_1/ridges'), 0.5))
        self.assertEqual(
            multi['passes'][0]['defines']['COLOR_MODE'],
            [0, 1][draws.pick_index(draws.draw_u32(7, 'synth.noise@noise_1/colorMode'), 2)],
        )
        hex_color = draws.rand_color_from(draws.draw_u32(7, 'filter.tint@tint_1/color'), {'s': 1, 'v': 1})
        expected_rgb = [int(hex_color[i:i + 2], 16) / 255.0 for i in (1, 3, 5)]
        self.assertEqual(multi['passes'][1]['uniforms']['color'][:3], expected_rgb)

        arith = compile_graph(
            'search synth\nseed 9\n'
            'noise(scaleX: rand(1, 2) + rand(1, 2), scaleY: 20 + -rand(1, 2)).write(o0)\nrender(o0)\n',
            self.registry,
        )
        au = arith['passes'][0]['uniforms']
        self.assertEqual(
            au['scaleX'],
            draws.rand_from(draws.draw_u32(9, 'synth.noise@noise_1/scaleX/o0'), 1, 2)
            + draws.rand_from(draws.draw_u32(9, 'synth.noise@noise_1/scaleX/o1'), 1, 2),
        )
        self.assertEqual(
            au['scaleY'],
            20 + -draws.rand_from(draws.draw_u32(9, 'synth.noise@noise_1/scaleY/o1/o0'), 1, 2),
        )

        pinned = compile_graph(
            'search synth\nseed 1\nnoise(scaleY: rand(1, 10, seed: 3150442103)).write(o0)\nrender(o0)\n',
            self.registry,
        )
        self.assertEqual(
            pinned['passes'][0]['uniforms']['scaleY'],
            draws.rand_from(draws.draw_u32(3150442103, draws.PIN_KEY), 1, 10),
        )
        self.assertEqual(draws.pin_seed(draws.draw_u32(3150442103, draws.PIN_KEY)), 3150442103)

        shared_let = compile_graph(
            'search synth\nseed 11\nlet size = randInt(2, 6) * 10\n'
            'noise(scaleX: size, scaleY: size).write(o0)\nrender(o0)\n',
            self.registry,
        )
        expected_let = draws.rand_int_from(draws.draw_u32(11, 'let:size/o0'), 2, 6) * 10
        self.assertEqual(shared_let['passes'][0]['uniforms']['scaleX'], expected_let)
        self.assertEqual(shared_let['passes'][0]['uniforms']['scaleY'], expected_let)

        choices_graph = compile_graph(
            'search synth\nseed 6\nnoise(loopOffset: pick(choices(noise, loopOffset))).write(o0)\nrender(o0)\n',
            self.registry,
        )
        noise_spec = self.registry.get_op('synth.noise')
        loop_def = next(d for d in noise_spec.args if d.name == 'loopOffset')
        loop_items = list(loop_def.choices.values())
        self.assertEqual(
            choices_graph['passes'][0]['defines']['LOOP_OFFSET'],
            loop_items[draws.pick_index(draws.draw_u32(6, 'synth.noise@noise_1/loopOffset'), len(loop_items))],
        )

        # Error diagnostics: S012 invalid random call, S013 disallowed random position, S016 non-finite int.
        for src, expected_code in (
            ('search synth\nnoise(octaves: randInt(1.5, 3)).write(o0)\nrender(o0)\n', 'S012'),
            ('search synth\nnoise(ridges: chance(2)).write(o0)\nrender(o0)\n', 'S012'),
            ('search synth\nnoise(scaleY: rand(1)).write(o0)\nrender(o0)\n', 'S012'),
            ('search synth\nlet rand = 1\nnoise(scaleY: rand(1, 2)).write(o0)\nrender(o0)\n', 'S012'),
            ('search synth\nsacredGeometry(geometry: choices(sacredGeometry, geometry)).write(o0)\nrender(o0)\n', 'S012'),
            ('search synth\nread(pick(o0, o1)).write(o2)\nrender(o2)\n', 'S013'),
            ('search synth\nnoise(_skip: chance(0.5)).write(o0)\nrender(o0)\n', 'S013'),
            ('search synth\nlet n = noise(scaleY: rand(1, 2))\nn().write(o0)\nrender(o0)\n', 'S013'),
            ('search synth\nnoise(scaleY: rand(1, 10, seed: randInt(1, 2))).write(o0)\nrender(o0)\n', 'S013'),
            ('search synth\nseed 1\nnoise(octaves: rand(1, 2) / 0).write(o0)\nrender(o0)\n', 'S016'),
        ):
            with self.subTest(src=src), self.assertRaises(CompileError) as caught:
                compile_graph(src, self.registry)
            codes = [d['code'] for d in caught.exception.diagnostics]
            self.assertIn(expected_code, codes)

        with self.assertRaises(CompileError) as read_caught:
            compile_graph(
                'search synth\nread(pick(o0, o1)).write(o2)\nrender(o2)\n',
                self.registry,
            )
        self.assertEqual(
            [(d['code'], d['message']) for d in read_caught.exception.diagnostics],
            [
                ('S013', "A random call cannot choose a surface: '[Read]'"),
                ('S005', "write() requires an input - cannot be first in chain: '[Write]'"),
            ],
        )

    def test_let_element_id_clash_appends_prime_and_warns_s014(self):
        clash_src = (
            'search synth, mixer\n'
            'seed 7\n'
            'let x = noise()\n'
            'noise().blendMode(blendTex: x(_id: "noise_1")).write(o0)\n'
            'render(o0)\n'
        )
        plain_src = (
            'search synth, mixer\n'
            'seed 7\n'
            'let x = noise()\n'
            'noise().blendMode(blendTex: x).write(o0)\n'
            'render(o0)\n'
        )
        clash_val = validate(parse(lex(clash_src), self.registry), self.registry)
        self.assertEqual(
            [(d['code'], d['severity'], d['message']) for d in clash_val['diagnostics']],
            [(
                'S014',
                'warning',
                "'noise_1' is the let's own name for an element, so this element draws as 'noise_1''",
            )],
        )
        clash_graph = compile_graph(clash_src, self.registry)
        self.assertEqual(
            [p['uniforms']['seed'] for p in clash_graph['passes'] if 'seed' in p.get('uniforms', {})],
            [22, 68, 68],
        )

        plain_val = validate(parse(lex(plain_src), self.registry), self.registry)
        self.assertEqual(plain_val['diagnostics'], [])
        plain_graph = compile_graph(plain_src, self.registry)
        self.assertEqual(
            [p['uniforms']['seed'] for p in plain_graph['passes'] if 'seed' in p.get('uniforms', {})],
            [22, 84, 84],
        )

    def test_let_multi_element_starter_chain_compiles_without_s006(self):
        cases = (
            (
                'let2',
                'search synth, filter, mixer\nseed 7\nlet a = noise().cell()\n'
                'noise().blendMode(blendTex: a).write(o0)\nrender(o0)\n',
                [22, 96, 44, 44],
                [],
            ),
            (
                'let2-noseed',
                'search synth, filter, mixer\nlet a = noise().cell()\n'
                'noise().blendMode(blendTex: a).write(o0)\nrender(o0)\n',
                [1, 1, 1, 1],
                [],
            ),
            (
                'let2-id',
                'search synth, filter, mixer\nseed 7\nlet a = noise(_id: "q").cell()\n'
                'noise().blendMode(blendTex: a).write(o0)\nrender(o0)\n',
                [22, 22, 44, 44],
                [],
            ),
            (
                'let2-clash',
                'search synth, filter, mixer\nseed 7\nlet a = noise(_id: "cell_1").cell()\n'
                'noise().blendMode(blendTex: a).write(o0)\nrender(o0)\n',
                [22, 7, 20, 20],
                [(
                    'S014',
                    'warning',
                    "'cell_1' is another element's _id: in this let, so this element draws as 'cell_1''",
                )],
            ),
        )
        for name, src, expected_seeds, expected_diags in cases:
            with self.subTest(case=name):
                val = validate(parse(lex(src), self.registry), self.registry)
                self.assertEqual(
                    [(d['code'], d['severity'], d['message']) for d in val['diagnostics']],
                    expected_diags,
                )
                graph = compile_graph(src, self.registry)
                self.assertEqual(
                    [p['uniforms']['seed'] for p in graph['passes'] if 'seed' in p.get('uniforms', {})],
                    expected_seeds,
                )

        # Starter chain statement without write() still reports S006.
        missing_write = validate(
            parse(lex('search synth, filter\nnoise().cell()\nrender(o0)\n'), self.registry),
            self.registry,
        )
        self.assertIn('S006', [d['code'] for d in missing_write['diagnostics']])

        # Single-element let keeps its existing output.
        single = compile_graph(
            'search synth, mixer\nseed 7\nlet a = noise()\n'
            'noise().blendMode(blendTex: a).write(o0)\nrender(o0)\n',
            self.registry,
        )
        self.assertEqual(
            [p['uniforms']['seed'] for p in single['passes'] if 'seed' in p.get('uniforms', {})],
            [22, 96, 96],
        )


if __name__ == '__main__':
    unittest.main()
