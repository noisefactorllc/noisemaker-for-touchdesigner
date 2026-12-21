#!/usr/bin/env python3
"""App-free regressions for TouchDesigner runtime helpers."""

import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "td"))

from noisemaker.runtime import td_backend  # noqa: E402


class BoolDefineScanTests(unittest.TestCase):
    def test_block_comment_boolean_patterns_do_not_classify_numeric_define(self):
        source = (
            "/* legacy: #define COUNT true\n"
            "void old_main() { if (COUNT) {} } */\n"
            "#define COUNT 5\n"
            "void main() { int n = COUNT; }\n"
        )

        self.assertEqual(td_backend._bool_define_keys(source), set())

    def test_line_comment_boolean_patterns_do_not_classify_numeric_define(self):
        source = (
            "// legacy: #define COUNT false\n"
            "// void old_main() { if (COUNT) {} }\n"
            "#define COUNT 5\n"
            "void main() { int n = COUNT; }\n"
        )

        self.assertEqual(td_backend._bool_define_keys(source), set())

    def test_live_fallback_and_bare_if_are_still_detected(self):
        source = (
            "#ifndef RIDGES\n"
            "#define RIDGES true\n"
            "#endif\n"
            "void main() { if (RIDGES) {} if (!INVERT) {} }\n"
        )

        self.assertEqual(td_backend._bool_define_keys(source), {"RIDGES", "INVERT"})

    def test_arithmetic_comparison_and_loop_bound_uses_stay_numeric(self):
        source = (
            "#define COUNT 5\n"
            "void main() {\n"
            "  int doubled = COUNT * 2;\n"
            "  if (COUNT == 1) {}\n"
            "  for (int i = 0; i < COUNT; ++i) {}\n"
            "}\n"
        )

        self.assertEqual(td_backend._bool_define_keys(source), set())

    def test_effect_assembly_preserves_commented_source_byte_for_byte(self):
        source = "/* #define COUNT true */\n#define COUNT 5\nvoid main() {}\n"

        assembled = td_backend._assemble_effect_source(source, {"COUNT": 5})

        self.assertTrue(assembled.endswith(source))
        self.assertEqual("#define COUNT 5\n" + source, assembled)


class MrtStorageFormatTests(unittest.TestCase):
    @staticmethod
    def graph(formats):
        specs = {name: SimpleNamespace(fmt=fmt) for name, fmt in formats.items()}
        return SimpleNamespace(spec_for=lambda tex_id: specs.get(tex_id))

    def test_three_buffer_particle_state_uses_half_float_under_32_byte_budget(self):
        pass_ = SimpleNamespace(outputs={
            "outXYZ": "xyz", "outVel": "vel", "outRGBA": "rgba",
        })
        graph = self.graph({"xyz": "rgba32f", "vel": "rgba32f", "rgba": "rgba8"})

        self.assertEqual(td_backend._mrt_storage_format(pass_, graph, 32), "rgba16float")

    def test_default_native_budget_preserves_full_float_particle_state(self):
        pass_ = SimpleNamespace(outputs={
            "outXYZ": "xyz", "outVel": "vel", "outRGBA": "rgba",
        })
        graph = self.graph({"xyz": "rgba32f", "vel": "rgba32f", "rgba": "rgba8"})

        self.assertEqual(td_backend._mrt_storage_format(pass_, graph), "rgba32float")

    def test_two_full_float_buffers_fit_the_same_budget(self):
        pass_ = SimpleNamespace(outputs={"outA": "a", "outB": "b"})
        graph = self.graph({"a": "rgba32f", "b": "rgba32float"})

        self.assertEqual(td_backend._mrt_storage_format(pass_, graph, 32), "rgba32float")

    def test_larger_budget_preserves_three_full_float_buffers(self):
        pass_ = SimpleNamespace(outputs={"outA": "a", "outB": "b", "outC": "c"})
        graph = self.graph({"a": "rgba32f", "b": "rgba32f", "c": "rgba8"})

        self.assertEqual(td_backend._mrt_storage_format(pass_, graph, 64), "rgba32float")

    def test_four_buffer_life_state_fits_exactly_at_half_float(self):
        pass_ = SimpleNamespace(outputs={
            "outXYZ": "xyz", "outVel": "vel", "outRGBA": "rgba", "outState": "state",
        }, draw_buffers=4)
        graph = self.graph({
            "xyz": "rgba32f", "vel": "rgba32f", "rgba": "rgba8", "state": "rgba16f",
        })

        self.assertEqual(td_backend._mrt_storage_format(pass_, graph, 32), "rgba16float")

    def test_render_select_converts_storage_back_to_logical_attachment_format(self):
        class FakeParent:
            def create(self, _operator_type, name):
                return SimpleNamespace(name=name, par=SimpleNamespace())

        backend = td_backend.TDBackend(FakeParent(), "/unused")
        spec = SimpleNamespace(fmt="rgba8")
        with mock.patch.object(td_backend, "_td", return_value="renderselectTOP"):
            select = backend._register_mrt_buffer(object(), 2, "rgba", "points", spec)

        self.assertEqual(select.par.format, "rgba8fixed")


class ViewportRenderTests(unittest.TestCase):
    def _build(self, *, clear, prior=False):
        from noisemaker.runtime.render_graph import Pass, TextureSpec

        created = {}

        class Connector:
            def __init__(self):
                self.source = None

            def connect(self, source):
                self.source = source

        class Parent:
            def create(self, _operator_type, name):
                op = SimpleNamespace(name=name, par=SimpleNamespace(), text='',
                                     inputConnectors=[Connector() for _ in range(4)])
                created[name] = op
                return op

        with tempfile.TemporaryDirectory() as temp:
            frag = Path(temp) / 'test' / 'viewport' / 'paint.frag'
            frag.parent.mkdir(parents=True)
            frag.write_text('// NM_INPUTS: (none)\nout vec4 fragColor;\n'
                            'void main() { fragColor = TDOutputSwizzle(vec4(1)); }\n')
            backend = td_backend.TDBackend(Parent(), temp, width=4, height=4)
            if prior:
                backend.tex_top['target'] = SimpleNamespace(name='prior')
            p = Pass.from_dict({
                'id': 'viewport_pass', 'namespace': 'test', 'func': 'viewport',
                'progName': 'paint', 'outputs': {'color': 'target'},
                'uniforms': {'left': 1},
                'viewport': {'x': {'param': 'left'}, 'y': 0, 'width': 2, 'height': 2},
                'clear': clear,
            })
            graph = SimpleNamespace(spec_for=lambda _tex: TextureSpec(width=4, height=4))
            with mock.patch.object(td_backend, '_td', return_value='op'):
                backend._build_effect(p, graph)
            return backend, created

    def test_partial_viewport_keeps_full_target_and_binds_pixel_box(self):
        _, created = self._build(clear=True)
        top = created['viewport_pass_1']
        self.assertEqual((top.par.resolutionw, top.par.resolutionh), (4, 4))
        values = {getattr(top.par, f'vec{i}name'): [
            getattr(top.par, f'vec{i}value{axis}', 0)
            for axis in 'xyzw'] for i in range(top.par.vec)}
        self.assertEqual(values['nmViewportBox'], [1.0, 0.0, 2.0, 2.0])
        self.assertIn('nmViewportMain();', top.par.pixeldat.text)
        self.assertIn('gl_FragCoord.xy', top.par.pixeldat.text)

    def test_uncleared_partial_viewport_preserves_prior_pixels(self):
        _, created = self._build(clear=False, prior=True)
        top = created['viewport_pass_1']
        self.assertEqual(top.inputConnectors[0].source.name, 'prior')
        self.assertIn('texelFetch(sTD2DInputs[0]', top.par.pixeldat.text)

    def test_viewport_box_rebinds_when_a_parameter_changes(self):
        backend, created = self._build(clear=True)
        record = backend._dynamic_uniforms[-1]
        record['pass'].uniforms['left'] = 2
        with mock.patch.object(td_backend, '_td', return_value='op'):
            backend.refresh_uniforms(0.5)
        top = created['viewport_pass_1']
        values = {getattr(top.par, f'vec{i}name'): [
            getattr(top.par, f'vec{i}value{axis}', 0)
            for axis in 'xyzw'] for i in range(top.par.vec)}
        self.assertEqual(values['nmViewportBox'], [2.0, 0.0, 2.0, 2.0])

    def test_folded_volume_clips_in_logical_atlas_coordinates(self):
        fold = {'vs': 64, 'm': 16, 'bands': 4, 'w': 257, 'h': 1024}
        with mock.patch.object(td_backend.TDBackend, '_volume_fold_for', return_value=fold):
            _, created = self._build(clear=True)
        source = created['viewport_pass_1'].par.pixeldat.text
        self.assertIn('vec2 pixel = nmViewportLogicalPixel(gl_FragCoord.xy);', source)


class DepositRefreshEngineUniformsTests(unittest.TestCase):
    """set_time must keep the engine globals a deposit MAT's shader declares.

    _build_points merges engine uniforms into the deposit binding (the deposit
    vertex shader declares `resolution`), so its refresh record must resolve
    against the same engine+pass source at refresh time; otherwise the
    re-binding silently drops `resolution` and truncates the last Vectors slot.
    """

    @staticmethod
    def _fake_op(name):
        class FakeConnector:
            def connect(self, _op):
                pass

            def disconnect(self):
                pass

        op = SimpleNamespace(name=name, par=SimpleNamespace(), children=[],
                             inputConnectors=[FakeConnector()])

        def create(_operator_type, child_name):
            child = DepositRefreshEngineUniformsTests._fake_op(child_name)
            op.children.append(child)
            return child

        op.create = create
        return op

    def test_set_time_keeps_declared_engine_resolution_on_deposit_mat(self):
        from noisemaker.runtime.render_graph import Pass

        class FakeParent:
            def create(self, _operator_type, name):
                return self._fake_op(name)

            @staticmethod
            def _fake_op(name):
                return DepositRefreshEngineUniformsTests._fake_op(name)

        backend = td_backend.TDBackend(FakeParent(), "/unused", width=256, height=256, time=0)
        backend.tex_top = {
            "xyz": self._fake_op("xyz_top"),
            "rgba": self._fake_op("rgba_top"),
        }
        backend._tex_res["xyz"] = (16, 16)
        render_pass = Pass.from_dict({
            "id": "agents_deposit", "drawMode": "points",
            "inputs": {"xyzTex": "xyz", "rgbaTex": "rgba"},
            "outputs": {"fragColor": "trail"},
        })
        graph = SimpleNamespace(spec_for=lambda tex_id: None)

        with mock.patch.object(td_backend, "_td", return_value="op"):
            backend._build_points(render_pass, graph)

        record = backend._dynamic_uniforms[-1]
        # Build-time precondition: the deposit shader declares `resolution` and
        # it was bound from the engine merge.
        self.assertIn("resolution", record["bound"])
        self.assertEqual(record["bound"]["resolution"], [256.0, 256.0])

        with mock.patch.object(td_backend, "_td", return_value="op"):
            backend.refresh_uniforms(0.5)

        self.assertIn("resolution", record["bound"])
        self.assertEqual(record["bound"]["resolution"], [256.0, 256.0])


class DepositRenderSettingsTests(unittest.TestCase):
    """The deposit operators must receive values TouchDesigner 2025.32820 accepts.

    The backend sets operator parameters through `_try`, which hides a rejected menu name. The
    expected values are the installed menu names: GLSL MAT src/destblend use `sa`/`omsa`, and
    Render TOP `antialias` uses `aa1` (a bare `'1'` selects menu index 1, 2x multisampling).
    """

    TD_BLEND_MENU = ("zero", "dcol", "omdcol", "sa", "omsa", "da", "omda", "sas", "one",
                     "constantcol", "omconstantcol", "constanta", "omconstanta")

    def _build(self, pass_dict, prior=False):
        from noisemaker.runtime.render_graph import Pass

        created = {}

        def fake_op(name):
            op = DepositRefreshEngineUniformsTests._fake_op(name)
            created[name] = op
            return op

        class FakeParent:
            def create(self, _operator_type, name):
                return fake_op(name)

        backend = td_backend.TDBackend(FakeParent(), "/unused", width=256, height=256, time=0)
        backend.tex_top = {"xyz": fake_op("xyz_top"), "rgba": fake_op("rgba_top")}
        if prior:
            backend.tex_top["trail"] = fake_op("trail_prior")
        backend._tex_res["xyz"] = (16, 16)
        graph = SimpleNamespace(spec_for=lambda tex_id: None)
        with mock.patch.object(td_backend, "_td", return_value="op"):
            backend._build_points(Pass.from_dict(pass_dict), graph)
        return created

    def test_points_viewport_maps_vertices_into_authored_box(self):
        created = self._build({
            'id': 'points_viewport', 'drawMode': 'points',
            'inputs': {'xyzTex': 'xyz', 'rgbaTex': 'rgba'},
            'outputs': {'fragColor': 'trail'},
            'viewport': {'x': 16, 'y': 0, 'width': 128, 'height': 64},
        })
        vsrc = created['points_viewport_1_vert'].text
        fsrc = created['points_viewport_1_pix'].text
        mat = created['points_viewport_1_mat']
        self.assertIn('nmViewportMain();', vsrc)
        self.assertIn('gl_Position.xy', vsrc)
        self.assertIn('gl_FragCoord.xy', fsrc)
        self.assertIn('discard;', fsrc)
        values = {getattr(mat.par, f'vec{i}name'): [
            getattr(mat.par, f'vec{i}value{axis}', 0)
            for axis in 'xyzw'] for i in range(mat.par.vec)}
        self.assertEqual(values['nmViewportBox'], [16.0, 0.0, 128.0, 64.0])
        self.assertEqual(values['nmTargetSize'][:2], [256.0, 256.0])

    @staticmethod
    def _billboard(name, blend, blur_layer, blend_mode):
        return {
            "id": name, "drawMode": "billboards", "blend": blend,
            "nodeId": "node_7", "progName": "deposit",
            "program": "node_7_deposit__BLEND_MODE_%d__BLUR_LAYER_%d__VIEW_MODE_2" % (
                blend_mode, blur_layer),
            "inputs": {"xyzTex": "xyz", "rgbaTex": "rgba", "spriteMeanTex": "mean"},
            "outputs": {"fragColor": "trail"},
        }

    @staticmethod
    def _one(created, suffix):
        matches = [op for name, op in created.items() if name.endswith(suffix)]
        assert len(matches) == 1, (suffix, sorted(created))
        return matches[0]

    def test_blend_factor_map_uses_installed_menu_names(self):
        for value in td_backend._BLEND_FACTOR_MAP.values():
            self.assertIn(value, self.TD_BLEND_MENU)

    def test_alpha_deposit_sets_premultiplied_over_factors(self):
        created = self._build(self._billboard("alpha", ["ONE", "ONE_MINUS_SRC_ALPHA"], 0, 1))
        mat = self._one(created, "_mat")
        self.assertEqual((mat.par.srcblend, mat.par.destblend), ("one", "omsa"))

    def test_zero_deposit_blend_factor_preserves_zero_in_either_slot(self):
        for zero in ('ZERO', 'zero'):
            for factors, expected in (([zero, 'ONE'], ('zero', 'one')),
                                      (['ONE', zero], ('one', 'zero'))):
                with self.subTest(factors=factors):
                    created = self._build(self._billboard('zero', factors, 0, 1))
                    mat = self._one(created, '_mat')
                    self.assertEqual((mat.par.srcblend, mat.par.destblend), expected)

    def test_deposit_render_disables_multisampling(self):
        created = self._build({
            "id": "points", "drawMode": "points", "blend": True,
            "inputs": {"xyzTex": "xyz", "rgbaTex": "rgba"}, "outputs": {"fragColor": "trail"},
        })
        self.assertEqual(self._one(created, "_render").par.antialias, "aa1")

    def test_billboard_clones_compile_their_blur_layer(self):
        for layer in (0, 1):
            created = self._build(self._billboard("bb", True, layer, 0))
            self.assertTrue(self._one(created, "_vert").text.startswith(
                "#define BLUR_LAYER %d\n" % layer))

    def test_billboard_instances_one_quad_per_agent(self):
        created = self._build(self._billboard("bb", True, 0, 0))
        geo = self._one(created, "_geo")
        self.assertEqual([child.name.rsplit("_", 1)[-1] for child in geo.children], ["quad"])
        quad = geo.children[0]
        self.assertEqual((quad.par.sizex, quad.par.sizey), (2, 2))
        self.assertEqual((geo.par.instancing, geo.par.instancecountmode, geo.par.numinstances),
                         (True, "manual", 16 * 16))

    def test_narrow_mrt_attachment_is_copied_in_its_logical_format(self):
        class FakeParent:
            def create(self, _operator_type, name):
                return DepositRefreshEngineUniformsTests._fake_op(name)

        backend = td_backend.TDBackend(FakeParent(), "/unused")
        with mock.patch.object(td_backend, "_td", return_value="op"):
            rgba = backend._register_mrt_buffer(object(), 2, "rgba", "agent",
                                                SimpleNamespace(fmt="rgba8"), "rgba32float")
            xyz = backend._register_mrt_buffer(object(), 0, "xyz", "agent",
                                               SimpleNamespace(fmt="rgba32f"), "rgba32float")
        self.assertEqual((rgba.name, rgba.par.format), ("agent_b2_fmt", "rgba8fixed"))
        self.assertEqual(xyz.name, "agent_b0")

    def test_billboard_binds_sprite_mean_texture(self):
        created = self._build(self._billboard("bb", True, 1, 0))
        self.assertEqual(self._one(created, "_mat").par.sampler4name, "spriteMeanTex")

    def test_alpha_deposit_composites_over_prior_trail(self):
        created = self._build(self._billboard("alpha", ["ONE", "ONE_MINUS_SRC_ALPHA"], 0, 1),
                              prior=True)
        self.assertIn("(1.0 - texture(sTD2DInputs[1], vUV.st).a)",
                      self._one(created, "_acc_src").text)

    def test_additive_deposit_adds_onto_prior_trail(self):
        created = self._build(self._billboard("bb", True, 0, 0), prior=True)
        text = self._one(created, "_acc_src").text
        self.assertIn("texture(sTD2DInputs[0], vUV.st) + texture(sTD2DInputs[1], vUV.st)", text)
        self.assertNotIn(".a)", text)


class PassClearRuntimeTests(unittest.TestCase):
    def _check_accumulation(self, clear):
        from noisemaker.runtime.render_graph import Pass

        for draw_mode in ("points", "billboards"):
            with self.subTest(draw_mode=draw_mode, clear=clear):
                fake_op = DepositRefreshEngineUniformsTests._fake_op
                parent = SimpleNamespace(create=lambda _type, name: fake_op(name))
                backend = td_backend.TDBackend(parent, "/unused", width=256, height=256)
                prior = fake_op("prior_trail")
                backend.tex_top = {
                    "xyz": fake_op("xyz"), "rgba": fake_op("rgba"), "trail": prior,
                }
                backend._tex_res["xyz"] = (16, 16)
                render_pass = Pass.from_dict({
                    "id": "deposit", "drawMode": draw_mode, "clear": clear,
                    "inputs": {"xyzTex": "xyz", "rgbaTex": "rgba"},
                    "outputs": {"fragColor": "trail"},
                })
                graph = SimpleNamespace(spec_for=lambda _tex_id: None)
                with mock.patch.object(td_backend, "_td", return_value="op"), \
                        mock.patch.object(backend, "_add_top", wraps=backend._add_top) as add:
                    output = backend._build_points(render_pass, graph)

                self.assertIs(backend.tex_top["trail"], output)
                if clear:
                    add.assert_not_called()
                    self.assertTrue(output.name.endswith("_render"))
                else:
                    add.assert_called_once()
                    self.assertIs(add.call_args.args[0], prior)
                    self.assertTrue(add.call_args.args[1].name.endswith("_render"))
                    self.assertTrue(output.name.endswith("_acc"))

    def test_clear_true_drops_prior_accumulation(self):
        self._check_accumulation(True)

    def test_clear_false_preserves_prior_accumulation(self):
        self._check_accumulation(False)


class VolumeFoldTests(unittest.TestCase):
    """Volume atlases taller than TD's 1280 cook cap are stored folded into bands."""

    PRODUCER = (
        "uniform int volumeSize;\n"
        "layout(location = 0) out vec4 fragColor;\n"
        "void main() {\n"
        "    ivec2 atlas = ivec2(gl_FragCoord.xy);\n"
        "    fragColor = vec4(atlas, 0.0, 1.0);\n"
        "}\n"
    )

    def test_atlases_under_the_cap_are_not_folded(self):
        self.assertIsNone(td_backend._volume_fold(32))
        self.assertEqual(td_backend._apply_volume_fold(self.PRODUCER, None, None), self.PRODUCER)

    def test_volume_size_64_folds_into_four_bands(self):
        self.assertEqual(td_backend._volume_fold(64),
                         {"vs": 64, "m": 16, "bands": 4, "w": 257, "h": 1024})

    def test_fold_layout_round_trips_every_voxel(self):
        fold = td_backend._volume_fold(64)
        vs, m = fold["vs"], fold["m"]
        seen = set()
        for z in range(vs):
            for y in range(0, vs, 7):
                for x in range(0, vs, 9):
                    r = y + z * vs                                  # reference atlas row
                    zz = r // vs                                    # nm_volumeFetch
                    px, py = x + (zz // m) * vs, r - zz * vs + (zz % m) * vs
                    self.assertTrue(px < fold["w"] - 1 and py < fold["h"])
                    band = px // vs                                 # folded main()
                    uz = band * m + py // vs
                    self.assertEqual((px - band * vs, py % vs + uz * vs), (x, r))
                    seen.add((px, py))
        self.assertEqual(len(seen), vs * len(range(0, vs, 7)) * len(range(0, vs, 9)))

    def test_writer_runs_original_main_on_unfolded_coordinates(self):
        fold = td_backend._volume_fold(64)
        source = td_backend._apply_volume_fold(self.PRODUCER, fold, None)
        self.assertIn("void nm_volumeMain() {", source)
        self.assertIn("ivec2 atlas = ivec2(nm_FragCoord.xy);", source)
        self.assertEqual(source.count("void main()"), 1)
        self.assertIn("#define NM_FOLD_W 257\n", source)
        self.assertNotIn("#define texelFetch", source)

    def test_reader_routes_texel_fetch_through_the_fold(self):
        fold = td_backend._volume_fold(64)
        reader = "void main() { vec4 v = texelFetch(volumeCache, ivec2(1, 2 + 3 * 64), 0); }\n"
        source = td_backend._apply_volume_fold(reader, None, fold)
        self.assertIn("#define texelFetch(s, c, l) nm_volumeFetch(s, c, l)", source)
        self.assertTrue(source.endswith(reader))

    @staticmethod
    def _volume_graph(passes):
        from noisemaker.runtime.render_graph import TextureSpec

        volume = TextureSpec(width={"param": "volumeSize_node_1", "default": 64},
                             height={"param": "volumeSize_node_1", "power": 2, "default": 4096})
        return SimpleNamespace(passes=passes,
                               spec_for=lambda tex_id: volume if tex_id.startswith("vol") else None)

    def test_reader_built_before_its_writer_still_folds(self):
        backend = td_backend.TDBackend(SimpleNamespace(), "/unused")
        backend._graph_uniforms = {"volumeSize_node_1": 64}
        graph = self._volume_graph([])
        self.assertEqual(backend._input_fold("vol_cache", graph), td_backend._volume_fold(64))
        self.assertIsNone(backend._input_fold("screen_tex", graph))

    def test_texture_sampled_volume_reader_keeps_the_unfolded_cap(self):
        from noisemaker.runtime.render_graph import Pass

        with tempfile.TemporaryDirectory() as root:
            for func, body in (("sampled", "vec4 v = texture(inputTex3d, uv);"),
                               ("fetched", "vec4 v = texelFetch(volumeCache, ivec2(0), 0);")):
                frag = Path(root) / "render" / func / "main.frag"
                frag.parent.mkdir(parents=True)
                frag.write_text("void main() { %s }\n" % body)
            backend = td_backend.TDBackend(SimpleNamespace(), root)
            for func, expected in (("sampled", 32), ("fetched", 64)):
                reader = Pass.from_dict({"id": func, "namespace": "render", "func": func,
                                         "progName": "main", "uniforms": {"volumeSize": 64},
                                         "inputs": {"inputTex3d": "vol_cache"},
                                         "outputs": {"fragColor": "screen"}})
                backend._cap_volume_size(self._volume_graph([reader]))
                self.assertEqual(reader.uniforms["volumeSize"], expected, func)

    def test_flow3d_graph_keeps_the_unfolded_cap(self):
        from noisemaker.runtime.render_graph import Pass

        deposit = Pass.from_dict({"id": "dep", "drawMode": "points", "uniforms": {"volumeSize": 64},
                                  "inputs": {"stateTex1": "s1", "stateTex2": "s2"},
                                  "outputs": {"fragColor": "trail"}})
        effect = Pass.from_dict({"id": "fx", "uniforms": {"volumeSize": 64}, "outputs": {}})
        backend = td_backend.TDBackend(SimpleNamespace(), "/unused")
        backend._cap_volume_size(SimpleNamespace(passes=[deposit, effect]))
        self.assertEqual(effect.uniforms["volumeSize"], 32)
        effect.uniforms["volumeSize"] = 64
        backend._cap_volume_size(SimpleNamespace(passes=[effect]))
        self.assertEqual(effect.uniforms["volumeSize"], 64)


class VolumeCapWarningTests(unittest.TestCase):
    LICENSE = ("3D volume atlas clamped to volumeSize<=%d (TD cook-resolution cap; raise "
               "NM_MAX_VOLUME_SIZE on a Commercial license)")
    FIXED = ("3D volume atlas clamped to volumeSize<=32 (this graph reads or draws a volume in a "
             "way the fold cannot remap, so it stays at 32 on every license)")

    @staticmethod
    def _passes(size, unfoldable):
        from noisemaker.runtime.render_graph import Pass

        effect = Pass.from_dict({"id": "fx", "uniforms": {"volumeSize": size}, "outputs": {}})
        if not unfoldable:
            return effect, [effect]
        deposit = Pass.from_dict({"id": "dep", "drawMode": "points", "uniforms": {},
                                  "inputs": {"stateTex1": "s1", "stateTex2": "s2"},
                                  "outputs": {"fragColor": "trail"}})
        return effect, [deposit, effect]

    def _warnings(self, limit, size, unfoldable):
        effect, passes = self._passes(size, unfoldable)
        backend = td_backend.TDBackend(SimpleNamespace(), "/unused")
        with mock.patch.object(td_backend, "_MAX_VOLUME_SIZE", limit):
            backend._cap_volume_size(SimpleNamespace(passes=passes))
        return effect.uniforms["volumeSize"], backend.warnings

    def test_license_cap_keeps_the_raise_advice(self):
        self.assertEqual(self._warnings(64, 128, False), (64, [self.LICENSE % 64]))

    def test_fixed_cap_says_the_graph_stays_at_32_on_every_license(self):
        size, warnings = self._warnings(64, 64, True)
        self.assertEqual((size, warnings), (32, [self.FIXED]))
        self.assertNotIn("raise", warnings[0])

    def test_unfoldable_graph_under_a_lower_variable_gets_the_license_text(self):
        self.assertEqual(self._warnings(16, 64, True), (16, [self.LICENSE % 16]))

    def test_unfoldable_graph_with_the_variable_at_32_gets_the_fixed_text(self):
        self.assertEqual(self._warnings(32, 64, True), (32, [self.FIXED]))

    def test_no_warning_without_a_clamp(self):
        self.assertEqual(self._warnings(64, 32, True), (32, []))


class DepositShaderSourceTests(unittest.TestCase):
    """The hand-written deposit shaders keep the reference's expressions."""

    def setUp(self):
        from noisemaker.runtime import deposit_shaders
        self.shaders = deposit_shaders

    def test_density_cull_uses_reference_float32_expression(self):
        self.assertIn("return fract(float(vid) * 0.618033988749895);", self.shaders._VERT_PROLOGUE)
        self.assertIn("fract(float(particleID) * 0.618033988749895)", self.shaders.BILLBOARD_VERT)

    def test_billboard_draws_reference_quads_per_instance(self):
        vert = self.shaders.BILLBOARD_VERT
        self.assertIn("int particleID = TDInstanceID();", vert)
        self.assertIn("vec2 offset = TDPos().xy;", vert)
        self.assertIn("vSpriteUV = offset * (0.5 + blurPadding + supportRadius) + 0.5;", vert)
        self.assertNotIn("gl_PointSize", vert)
        self.assertNotIn("TDPointCoord", self.shaders.BILLBOARD_FRAG)

    def test_billboard_splits_energy_between_blur_layers(self):
        vert = self.shaders.BILLBOARD_VERT
        self.assertIn("float layerWeight = BLUR_LAYER == 1 ? lowWeight : 1.0 - lowWeight;", vert)
        self.assertIn("vColor = col * brightnessFade * layerWeight;", vert)
        self.assertIn("blurWeight(vSpriteUV, center, expansion)", self.shaders.BILLBOARD_FRAG)

    def test_billboard_rounds_the_deposit_to_the_reference_mantissa(self):
        frag = self.shaders.BILLBOARD_FRAG
        self.assertIn("uintBitsToFloat((floatBitsToUint(color.x) + 0x400u) & 0xFFFFF800u)", frag)
        self.assertIn("uintBitsToFloat((floatBitsToUint(color.w) + 0x400u) & 0xFFFFF800u)", frag)
        self.assertIn("fragColor = TDOutputSwizzle(roundMantissa(color));", frag)


class TexturePolicyFieldsTests(unittest.TestCase):
    """GAP-004: mipmaps/persistent/filter ride through the graph data model."""

    def test_texture_spec_carries_policy_fields(self):
        from noisemaker.runtime.render_graph import TextureSpec

        spec = TextureSpec.from_dict({
            "width": 64, "height": 64, "format": "rgba16f",
            "mipmaps": True, "persistent": True,
        })

        self.assertTrue(spec.mipmaps)
        self.assertTrue(spec.persistent)
        self.assertIsNone(spec.filter)

    def test_texture_spec_carries_3d_filter(self):
        from noisemaker.runtime.render_graph import TextureSpec

        spec = TextureSpec.from_dict({
            "width": 8, "height": 8, "depth": 8, "is3D": True,
            "format": "rgba16f", "filter": "nearest",
        })

        self.assertEqual(spec.filter, "nearest")
        self.assertIsNone(spec.mipmaps)
        self.assertIsNone(spec.persistent)

    def test_plain_specs_keep_policy_fields_absent(self):
        from noisemaker.runtime.render_graph import TextureSpec

        spec = TextureSpec.from_dict({"width": 64, "height": 64})

        self.assertIsNone(spec.mipmaps)
        self.assertIsNone(spec.persistent)
        self.assertIsNone(spec.filter)


class _FakeParVal:
    """A TouchDesigner Par stand-in whose .eval() reads back the assigned value."""

    def __init__(self, value):
        self._value = value

    def eval(self):
        return self._value


class _FakePar:
    """Records parameter assignments like a TD operator's par page."""

    def __init__(self, **initial):
        object.__setattr__(self, "_values", dict(initial))

    def __getattr__(self, name):
        try:
            return object.__getattribute__(self, "_values")[name]
        except KeyError:
            raise AttributeError(name)

    def __setattr__(self, name, value):
        self._values[name] = value


class _FakeConnector:
    def __init__(self):
        self.targets = []

    def connect(self, op):
        self.targets.append(op)


class _FakeOp:
    """A TD operator stand-in: par page, input connectors, and COMP children."""

    def __init__(self, kind, name, **par_initial):
        self.kind = kind
        self.name = name
        self.par = _FakePar(**par_initial)
        self.children = []
        self.inputConnectors = [_FakeConnector() for _ in range(8)]

    def create(self, kind, name):
        op = _FakeOp(kind, name)
        self.children.append(op)
        return op

    def destroy(self):
        pass


class _FakeParent:
    def __init__(self):
        self.created = []

    def create(self, kind, name):
        op = _FakeOp(kind, name)
        self.created.append(op)
        return op


class _FakeTd(types.ModuleType):
    """`import td` must succeed off-platform for the builder under test; every
    TouchDesigner global resolves to its own name."""

    def __getattr__(self, name):
        return name


class MeshRenderTrianglesBuildTests(unittest.TestCase):
    """GAP-022: meshRender's drawMode-triangles pass builds its Geo/MAT/Render chain.

    The reference draws render/meshRender's `render` program as a bufferless
    gl.drawArrays(gl.TRIANGLES, 0, meshPositions.w*h) with a depth test, depth writes, and
    back-face culling (webgl2.js triangles branch). The port must build an operator for that
    pass with no "missing frag" warning, draw one vertex per meshPositions texel through the
    authority's vertex/fragment math, and composite the opaque mesh color over the `clear`
    background."""

    @classmethod
    def setUpClass(cls):
        import json
        from noisemaker.compiler import compile_dsl
        from noisemaker.runtime.render_graph import RenderGraph

        program = json.load(open(REPO / "td" / "noisemaker" / "effects" / "render" / "meshRender.json"))
        cls.graph_source = program["defaultProgram"]
        cls.render_pass = next(p for p in RenderGraph.from_dict(compile_dsl(cls.graph_source)).passes
                               if p.draw_mode == "triangles")

    def _build(self, seed_tex_top=None):
        import sys
        from noisemaker.compiler import compile_dsl
        from noisemaker.runtime.render_graph import RenderGraph
        from noisemaker.runtime import td_backend

        graph = RenderGraph.from_dict(compile_dsl(self.graph_source))
        parent = _FakeParent()
        backend = td_backend.TDBackend(
            parent, str(REPO / "td" / "noisemaker" / "shaders" / "effects"))
        if seed_tex_top:
            backend.tex_top.update(seed_tex_top)
        with mock.patch.dict(sys.modules, {"td": _FakeTd("td")}):
            backend.build(graph)
        return backend

    def _ops(self, backend):
        return {op.name: op for op in backend.ops}

    def _pass_op(self, backend, suffix):
        tag = self.render_pass.id
        matches = [op for name, op in self._ops(backend).items()
                   if name.startswith(tag) and name.endswith(suffix)]
        self.assertEqual(len(matches), 1, [op.name for op in backend.ops])
        return matches[0]

    def test_triangles_pass_builds_operator_chain_without_missing_frag_warning(self):
        backend = self._build()

        self.assertFalse(any("missing frag" in w for w in backend.warnings), backend.warnings)
        geo = self._pass_op(backend, "_geo")
        mat = self._pass_op(backend, "_mat")
        rnd = self._pass_op(backend, "_render")
        self.assertEqual((geo.kind, mat.kind, rnd.kind),
                         ("geometryCOMP", "glslMAT", "renderTOP"))

    def test_mat_carries_reference_draw_state_and_mesh_samplers(self):
        backend = self._build()
        mat = self._pass_op(backend, "_mat")
        geo = self._pass_op(backend, "_geo")

        # webgl2.js triangles branch: DEPTH_TEST with the strict LESS compare, depthMask(true),
        # cullFace(BACK) with frontFace CCW, blending disabled. TD's MAT depthfunc defaults to
        # 'lessorequal', so the strict compare is set explicitly; culling is the MAT cullface
        # menu ('backfaces') — this TD build has no cullbackfaces par.
        self.assertTrue(mat.par.depthtest)
        self.assertEqual(mat.par.depthfunc, "less")
        self.assertTrue(mat.par.depthwriting)
        self.assertEqual(mat.par.cullface, "backfaces")
        self.assertFalse(mat.par.blending)
        self.assertEqual(mat.par.sampler0name, "meshPositions")
        self.assertEqual(mat.par.sampler1name, "meshNormals")
        # The MAT computes gl_Position from the mesh textures; the geo only supplies vertices.
        self.assertIs(geo.par.material, mat)
        self.assertEqual(geo.children[0].kind, "circleSOP")
        # A closed 3-gon: one 3-vertex triangle primitive per instance (this TD build has no
        # Triangle SOP; the Circle SOP polygon with 3 divisions is host-probed equivalent).
        self.assertEqual(geo.children[0].par.type, "poly")
        self.assertEqual(geo.children[0].par.divs, 3)
        self.assertEqual(geo.children[0].par.arc, "closed")

    def test_missing_depth_par_stops_the_build_loudly(self):
        # TD's glslMAT carries the depthfunc menu in the builds this port targets, but a
        # silently skipped assignment would leave the TD default ('lessorequal') drawing —
        # the reference pins strict LESS. A rejected parameter must stop the build.
        import sys
        from noisemaker.compiler import compile_dsl
        from noisemaker.runtime import td_backend
        from noisemaker.runtime.render_graph import RenderGraph

        class _RejectingPar(_FakePar):
            def __setattr__(self, name, value):
                if name == "depthfunc":
                    raise AttributeError("depthfunc")
                super().__setattr__(name, value)

        class _StrictParent(_FakeParent):
            def create(self, kind, name):
                op = _FakeOp(kind, name)
                if kind == "glslMAT":
                    op.par = _RejectingPar()
                self.created.append(op)
                return op

        graph = RenderGraph.from_dict(compile_dsl(self.graph_source))
        backend = td_backend.TDBackend(
            _StrictParent(), str(REPO / "td" / "noisemaker" / "shaders" / "effects"))
        with self.assertRaises(AttributeError):
            with mock.patch.dict(sys.modules, {"td": _FakeTd("td")}):
                backend.build(graph)

    def test_one_instance_per_three_position_texels(self):
        # A 2x4 positions texture = 8 texels = 2 complete triangles. The reference's draw count
        # leaves a 2-vertex partial triangle, which rasterizes nothing; the instanced draw parks
        # its padding vertices off-screen in-shader.
        positions = _FakeOp("glslTOP", "seeded_positions",
                            resolutionw=_FakeParVal(2), resolutionh=_FakeParVal(4))
        normals = _FakeOp("glslTOP", "seeded_normals")
        backend = self._build(seed_tex_top={
            "global_mesh0_positions_chain_0": positions,
            "global_mesh0_normals_chain_0": normals,
        })
        geo = self._pass_op(backend, "_geo")
        mat = self._pass_op(backend, "_mat")

        self.assertEqual(geo.par.numinstances, 2)
        self.assertTrue(geo.par.instancing)
        self.assertEqual(geo.par.instancecountmode, "manual")
        self.assertIs(mat.par.sampler0top, positions)
        self.assertIs(mat.par.sampler1top, normals)

    def test_unbound_mesh_falls_back_to_default_black_with_one_instance(self):
        backend = self._build()
        geo = self._pass_op(backend, "_geo")
        mat = self._pass_op(backend, "_mat")
        default_black = self._ops(backend)["nm_default_in"]

        # 1x1 default black = 1 texel = a single vertex in the reference's draw: nothing
        # rasterizes, so the port's one instance parks two of its three vertices off-screen.
        self.assertEqual(geo.par.numinstances, 1)
        self.assertIs(mat.par.sampler0top, default_black)
        self.assertIs(mat.par.sampler1top, default_black)

    # Mechanical TD edits to the authority shaders, checked statement-for-statement below.
    # The test checks coverage in one direction: every authority statement must appear in
    # the built MAT, either verbatim or through one of these substitutions. It does not
    # forbid extra TD-mechanics statements: the test itself requires two beyond the
    # authority set (the instanced vertex id and the off-screen parking line). It still
    # fails on an authority statement that is missing or silently rewritten.
    _FRAG_SUBSTITUTIONS = {
        "uniform int wireframe;":
            "uniform float wireframe; // float (TD Vectors page is float-only); the reference declares int",
        "if (wireframe == 1) {":
            "if (int(wireframe + 0.5) == 1) {",
        "out vec4 fragColor;":
            "layout(location = 0) out vec4 fragColor;",
        "fragColor = vec4(color, 1.0);":
            "fragColor = TDOutputSwizzle(vec4(color, 1.0));",
    }
    _VERT_SUBSTITUTIONS = {
        "uniform vec2 resolution;": None,  # dropped: declared-but-unused in the authority
        "int x = gl_VertexID % texWidth;": "int x = vid % texWidth;",
        "int y = gl_VertexID / texWidth;": "int y = vid / texWidth;",
    }

    def test_shaders_carry_the_complete_authority_math(self):
        # Criterion 3 checks the criterion-2 math in full: every non-comment statement of the
        # pinned authority render.vert/render.frag must appear in the built MAT's shaders,
        # allowing only the enumerated mechanical TD edits above. The vendored fixtures are
        # bound to the pin by their blob hashes (upstream fbe0ff3f41dc78cb8956fb2003f870f50a083fa9,
        # tree b3531cb8b70019d5c1c3a8281a312b5d7b635f01, path shaders/effects/render/meshRender/glsl/).
        import hashlib

        for name, digest in (("render.vert",
                              "a4baf8432c78f411ba28782c3f1276aa08c7448a4e748ce864a1c9178d34ddb9"),
                             ("render.frag",
                              "b39386c2cb0877e2381fd04c8fc9cb6e51f7126801f91faac11fb75e54d6c873")):
            path = REPO / "parity" / "authority" / "meshRender" / name
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)

        backend = self._build()
        vert = self._pass_op(backend, "_vert").text
        pix = self._pass_op(backend, "_pix").text
        # The reference's linear vertex id becomes the instanced id; the padding vertices the
        # draw-count difference leaves must park off-screen, and the TD output convention wraps
        # the fragment's final assignment (checked through the substitutions below).
        self.assertIn("int vid = TDInstanceID() * 3 + gl_VertexID;", vert)
        self.assertIn("gl_Position = vec4(2.0, 2.0, 0.0, 1.0);", vert)

        def statements(text):
            out = []
            for raw in text.splitlines():
                line = " ".join(raw.strip().split())
                if not line or line.startswith("//") or line.startswith("#") \
                        or line.startswith("precision "):
                    continue
                out.append(line)
            return out

        for stage, src, substitutions in (
                ("vertex", vert, self._VERT_SUBSTITUTIONS),
                ("fragment", pix, self._FRAG_SUBSTITUTIONS)):
            built = set(statements(src))
            for line in statements((REPO / "parity" / "authority" / "meshRender" /
                                    ("render.%s" % ("vert" if stage == "vertex" else "frag")))
                                   .read_text()):
                replacement = substitutions.get(line, line)
                if replacement is None:
                    self.assertNotIn(line, built,
                                     "%s shader kept the dropped authority statement %r" % (stage, line))
                elif replacement != line:
                    self.assertNotIn(line, built,
                                     "%s shader kept the unsubstituted %r" % (stage, line))
                    self.assertIn(replacement, built,
                                  "%s shader lost the substituted %r" % (stage, line))
                else:
                    self.assertIn(line, built,
                                  "%s shader is missing authority statement %r" % (stage, line))

    def test_mesh_render_composites_over_the_clear_background(self):
        backend = self._build()
        ops = self._ops(backend)
        rnd = self._pass_op(backend, "_render")
        clear_top = next(op for name, op in ops.items()
                         if name.startswith("node_1_pass_0") and name.endswith(tuple(str(i) for i in range(10)))
                         and op.kind == "glslTOP")
        comp = backend.tex_top["node_1_out"]

        # Render TOP: transparent background, graph resolution.
        for par in ("bgcolorr", "bgcolorg", "bgcolorb", "bgcolora"):
            self.assertEqual(getattr(rnd.par, par), 0)
        self.assertEqual((rnd.par.resolutionw, rnd.par.resolutionh), (256, 256))
        # The final output composites the mesh render OVER the clear pass: covered pixels are
        # the frag's opaque vec4(color, 1.0); uncovered pixels keep the background.
        self.assertEqual(comp.kind, "glslTOP")
        self.assertIn("texture(sTD2DInputs[1], vUV.st)", comp.par.pixeldat.text)
        self.assertIn("(1.0 - texture(sTD2DInputs[1], vUV.st).a)", comp.par.pixeldat.text)
        self.assertIs(comp.inputConnectors[0].targets[0], clear_top)
        self.assertIs(comp.inputConnectors[1].targets[0], rnd)


class ConditionalSkipAndFeedbackTests(unittest.TestCase):
    """Conditional pass skipping resolves automation, uses strict equality, and filters feedback."""

    def test_detect_feedback_ignores_skipped_self_loop_and_skipped_early_writer(self):
        from noisemaker.runtime.render_graph import Pass, RenderGraph

        backend = td_backend.TDBackend(None, "/unused")

        skipped_self_loop = RenderGraph(
            id="g1", source="", render_surface="o0",
            passes=[
                Pass(
                    id="p_skipped", pass_type="effect", namespace="synth", func="f",
                    prog_name="f", program="f",
                    inputs={"selfTex": "ghostTex"},
                    outputs={"fragColor": "ghostTex"},
                    uniforms={"enabled": 0},
                    conditions={"runIf": [{"uniform": "enabled", "equals": 1}]},
                ),
                Pass(
                    id="p_active", pass_type="effect", namespace="synth", func="g",
                    prog_name="g", program="g",
                    inputs={},
                    outputs={"fragColor": "global_o0"},
                ),
            ],
            allocations={}, textures={}, programs={},
        )
        backend._detect_feedback(skipped_self_loop)
        self.assertEqual({}, backend._feedback)
        self.assertFalse(backend.has_feedback)

        masked_feedback = RenderGraph(
            id="g2", source="", render_surface="o0",
            passes=[
                Pass(
                    id="p_skipped_writer", pass_type="effect", namespace="synth", func="init",
                    prog_name="init", program="init",
                    inputs={},
                    outputs={"fragColor": "stateTex"},
                    uniforms={"mode": 0},
                    conditions={"runIf": [{"uniform": "mode", "equals": 1}]},
                ),
                Pass(
                    id="p_reader", pass_type="effect", namespace="synth", func="read",
                    prog_name="read", program="read",
                    inputs={"prev": "stateTex"},
                    outputs={"fragColor": "global_o0"},
                ),
                Pass(
                    id="p_writer", pass_type="effect", namespace="synth", func="write",
                    prog_name="write", program="write",
                    inputs={"src": "global_o0"},
                    outputs={"fragColor": "stateTex"},
                ),
            ],
            allocations={}, textures={}, programs={},
        )
        backend._detect_feedback(masked_feedback)
        self.assertIn("stateTex", backend._feedback)
        self.assertTrue(backend.has_feedback)

    def test_should_skip_pass_evaluates_automated_conditions_and_strict_bool_equality(self):
        from noisemaker.compiler.dsl_compiler import compile_graph
        from noisemaker.compiler.lang.effect_registry import EffectRegistry
        from noisemaker.runtime.render_graph import Pass, RenderGraph

        backend = td_backend.TDBackend(None, "/unused", time=0.25)

        skip_zero = Pass(
            id="p0", pass_type="effect", namespace="synth", func="f",
            prog_name="f", program="f",
            uniforms={"flag": False},
            conditions={"skipIf": [{"uniform": "flag", "equals": 0}]},
        )
        self.assertFalse(backend._should_skip_pass(skip_zero))

        run_one = Pass(
            id="p1", pass_type="effect", namespace="synth", func="f",
            prog_name="f", program="f",
            uniforms={"flag": True},
            conditions={"runIf": [{"uniform": "flag", "equals": 1}]},
        )
        self.assertTrue(backend._should_skip_pass(run_one))

        skip_false = Pass(
            id="p2", pass_type="effect", namespace="synth", func="f",
            prog_name="f", program="f",
            uniforms={"flag": False},
            conditions={"skipIf": [{"uniform": "flag", "equals": False}]},
        )
        self.assertTrue(backend._should_skip_pass(skip_false))

        reg = EffectRegistry.load_from_directory()
        lit_graph = RenderGraph.from_dict(compile_graph(
            "search synth, render\n"
            "solid().pointsEmit().pointsBillboardRender(viewMode: perspective, aperture: 0).write(o0)\n"
            "render(o0)\n",
            reg,
        ))
        osc_graph = RenderGraph.from_dict(compile_graph(
            "search synth, render\n"
            "solid().pointsEmit().pointsBillboardRender(viewMode: perspective, aperture: osc(min: 0, max: 0)).write(o0)\n"
            "render(o0)\n",
            reg,
        ))
        lit_ap = [p for p in lit_graph.passes if p.conditions and any(
            c.get("uniform") == "aperture" for c in (p.conditions.get("skipIf") or [])
        )]
        osc_ap = [p for p in osc_graph.passes if p.conditions and any(
            c.get("uniform") == "aperture" for c in (p.conditions.get("skipIf") or [])
        )]
        self.assertGreaterEqual(len(osc_ap), 5)
        self.assertEqual([p.id for p in lit_ap if not backend._should_skip_pass(p)], [])
        self.assertEqual([p.id for p in osc_ap if not backend._should_skip_pass(p)], [])

        vm_graph = RenderGraph.from_dict(compile_graph(
            "search synth, render\n"
            "solid().pointsEmit().pointsRender(viewMode: osc(min: 0, max: 0)).write(o0)\n"
            "render(o0)\n",
            reg,
        ))
        active_deposits = [
            p.program for p in vm_graph.passes
            if p.program and "deposit" in p.program and not backend._should_skip_pass(p)
        ]
        self.assertEqual(len(active_deposits), 1)
        self.assertTrue(active_deposits[0].endswith("deposit__VIEW_MODE_0"))

    def test_time_varying_skip_if_automation_keeps_pass_built_even_when_zero_at_build_time(self):
        from noisemaker.compiler.dsl_compiler import compile_graph
        from noisemaker.compiler.lang.effect_registry import EffectRegistry
        from noisemaker.runtime.render_graph import RenderGraph

        reg = EffectRegistry.load_from_directory()
        backend = td_backend.TDBackend(None, "/unused", time=0.25)

        for expr in (
            "osc(type: oscKind.square, min: 0, max: 5)",
            "osc(type: oscKind.sine, min: 0, max: 5, offset: 0.75)",
            "midi(channel: 1, min: 0, max: 5)",
        ):
            with self.subTest(aperture=expr):
                graph = RenderGraph.from_dict(compile_graph(
                    "search synth, render\n"
                    f"solid().pointsEmit().pointsBillboardRender(viewMode: perspective, aperture: {expr}).write(o0)\n"
                    "render(o0)\n",
                    reg,
                ))
                ap_passes = [p for p in graph.passes if p.conditions and any(
                    c.get("uniform") == "aperture" for c in (p.conditions.get("skipIf") or [])
                )]
                kept = [p.id for p in ap_passes if not backend._should_skip_pass(p)]
                self.assertEqual(len(kept), 3)


if __name__ == "__main__":
    unittest.main()
