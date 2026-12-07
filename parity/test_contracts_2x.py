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

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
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

    def test_element_id_validation_duplicates_and_expander_keying(self):
        # Valid _id on effect, read, write, and duplicate detection in traversal order
        src = (
            'search synth, filter, mixer\n'
            'reactionDiffusion(_id: "rdA", zoom: x4)'
            '.blendMode(tex: reactionDiffusion(_id: "rdA", zoom: x16))'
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
            'search synth, mixer\nnoise().write(o1)\nnoise().blendMode(tex: read(o1, _id: "val")).write(o0)\n',
        ):
            with self.subTest(bad_src=bad_src):
                r = validate(parse(lex(bad_src), self.registry), self.registry)
                self.assertTrue(any(d['code'] == 'S001' for d in r['diagnostics']))

        # _id inside a let used twice -> S011
        let_dup = (
            'search synth, mixer\n'
            'let n = noise(_id: "sharedLet")\n'
            'n().blendMode(tex: n()).write(o0)\n'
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
                'cooperatingGroups': [{'group': 'particles', 'role': 'participant', 'resources': {'global_xyz': 'read-write'}}],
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
                'cooperatingGroups': [{'group': 'particles', 'role': 'participant', 'resources': {'global_xyz': 'read-write'}}],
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
            'tiling': 'periodic',
            'tilingReason': 'periodic lattice',
            'samplingRadius': 0,
            'loopLevel': 'exact',
            'displayOrder': 1,
            'cooperatingGroups': [{'group': 'demo', 'role': 'owner', 'resources': {'global_s': 'read-write'}}],
            'globals': {},
            'passes': {
                'main': {'program': 'main', 'inputs': {}, 'outputs': {'fragColor': 'outputTex'}},
            },
        }
        self.assertEqual([], effect_validator.validate_effect_definition(valid_v2))

        # Object-keyed passes normalize cleanly in EffectRegistry
        reg = _make_custom_registry({'synth.demo': valid_v2})
        eff = reg.get_effect('synth.demo')
        self.assertIsNotNone(eff)
        self.assertIsInstance(eff.passes, list)
        self.assertEqual(len(eff.passes), 1)
        self.assertEqual(eff.passes[0]['name'], 'main')

        # Fail closed on bad format, unsupported version, malformed cooperatingGroups
        bad_ver = dict(valid_v2, version=3)
        self.assertTrue(effect_validator.validate_effect_definition(bad_ver))
        bad_fmt = dict(valid_v2, format='other.effect')
        self.assertTrue(effect_validator.validate_effect_definition(bad_fmt))
        bad_cg = dict(valid_v2, cooperatingGroups='not-a-list')
        self.assertTrue(effect_validator.validate_effect_definition(bad_cg))

        # 2.x global metadata fields: displayOrder, inheritsSeed, unset
        with_global_meta = dict(valid_v2, globals={
            'mode': {'type': 'int', 'default': 0, 'choices': {'a': 0, 'b': 1}, 'displayOrder': ['a', 'b'], 'uniform': 'mode'},
            'seed': {'type': 'int', 'default': 1, 'min': 1, 'max': 100, 'inheritsSeed': True, 'uniform': 'seed'},
            'tex': {'type': 'surface', 'default': 'none', 'unset': 'black'},
        })
        self.assertEqual([], effect_validator.validate_effect_definition(with_global_meta))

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


if __name__ == '__main__':
    unittest.main()
