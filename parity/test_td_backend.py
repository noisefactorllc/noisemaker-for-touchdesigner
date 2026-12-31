#!/usr/bin/env python3
"""App-free regressions for TouchDesigner runtime helpers."""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "td"))

from noisemaker.runtime import td_backend  # noqa: E402


class FixtureCaptureTests(unittest.TestCase):
    def test_capture_rounds_raw_channels_and_flips_bottom_up_rows(self):
        import numpy as np
        from PIL import Image
        from parity_inputs import save_fixture

        pixels = np.array([[[0.1, 0.5, 0.9, 0.25]], [[-0.1, 1.1, 0.0, 1.0]]], dtype=np.float32)
        out = SimpleNamespace(width=1, height=2, numpyArray=lambda: pixels)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "frame.png"
            save_fixture(out, path)
            with Image.open(path) as img:
                self.assertEqual(img.mode, "RGBA")
                self.assertEqual(img.getpixel((0, 0)), (0, 255, 0, 255))
                self.assertEqual(img.getpixel((0, 1)), (26, 128, 229, 64))
            for invalid in (pixels[:, :, :3], np.full_like(pixels, np.nan)):
                out.numpyArray = lambda: invalid
                with self.assertRaises(ValueError):
                    save_fixture(out, path)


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

    def _build(self, pass_dict, prior=False, dimensions=(16, 16)):
        from noisemaker.runtime.render_graph import Pass

        created = {}

        def fake_op(name):
            op = DepositRefreshEngineUniformsTests._fake_op(name)
            created[name] = op
            return op

        class FakeParent:
            def op(self, name):
                return created.get(name)

            def create(self, _operator_type, name):
                op = fake_op(name)
                op.parent = lambda: self
                op.rows = []
                op.clear = op.rows.clear
                op.appendRow = op.rows.append
                return op

        backend = td_backend.TDBackend(FakeParent(), str(REPO / "td" / "noisemaker" / "shaders" / "effects"),
                                       width=256, height=256, time=0)
        backend.tex_top = {"xyz": fake_op("xyz_top"), "rgba": fake_op("rgba_top")}
        if prior:
            backend.tex_top["trail"] = fake_op("trail_prior")
        backend._tex_res["xyz"] = dimensions
        graph = SimpleNamespace(spec_for=lambda tex_id: None)
        with mock.patch.object(td_backend, "_td", return_value="op"), \
                mock.patch.dict(sys.modules, td=SimpleNamespace(tableDAT="tableDAT")):
            backend._build_points(Pass.from_dict(pass_dict), graph)
        return created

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

    def test_bufferless_draws_use_their_own_material_and_sampler_set(self):
        cases = [
            ("filter", "wormhole", "deposit", ["inputTex"]),
            ("points", "lenia", "deposit", ["xyzTex"]),
            ("points", "physarum", "deposit", ["xyzTex", "rgbaTex"]),
            ("points", "dla", "depositGrid", ["xyzTex", "velTex", "rgbaTex"]),
            ("render", "pointsRender", "deposit", ["xyzTex", "rgbaTex"]),
        ]
        for ns, func, program, samplers in cases:
            with self.subTest(func=func):
                created = self._build({
                    "id": func, "drawMode": "points", "namespace": ns, "func": func,
                    "progName": program, "inputs": {k: "xyz" for k in samplers},
                    "outputs": {"fragColor": "trail"}, "defines": {"VIEW_MODE": 0},
                }, dimensions=(32, 16))
                mat = self._one(created, "_mat")
                self.assertEqual([getattr(mat.par, f"sampler{i}name") for i in range(len(samplers))],
                                 samplers)
                self.assertIn("TDPos().xy", mat.par.vdat.text)
                self.assertNotIn("gl_VertexID", mat.par.vdat.text)
                self.assertIn("TDOutputSwizzle(", mat.par.pdat.text)
                geo = self._one(created, "_geo")
                self.assertEqual((geo.children[0].par.cols, geo.children[0].par.rows), (32, 16))

    def test_mesh_draw_uses_packed_triangle_indices_and_depth(self):
        spec = {"id": "mesh", "namespace": "render", "func": "meshRender",
                "progName": "render", "drawMode": "triangles",
                "inputs": {"meshPositions": "xyz", "meshNormals": "rgba"},
                "outputs": {"fragColor": "trail"}}
        created = self._build(spec, prior=True, dimensions=(36, 1))
        mat = self._one(created, "_mat")
        self.assertEqual((mat.par.sampler0name, mat.par.sampler1name), ("meshPositions", "meshNormals"))
        self.assertEqual(self._one(created, "_geo").par.numinstances, 12)
        self.assertIn("3 * TDInstanceID() + int(TDPos().x)", mat.par.vdat.text)
        self.assertIn("vec4(tileXY.xy, (0.5 * zGL + 0.5) * tileXY.w, tileXY.w)", mat.par.vdat.text)
        self.assertEqual({mat.par.matrix0name, mat.par.matrix1name}, {"viewMatrix", "projectionMatrix"})
        self.assertEqual(len(mat.par.matrix0value.rows), 4)
        self.assertTrue(mat.par.depthtest and mat.par.depthwriting)
        self.assertEqual(mat.par.cullface, "backfaces")
        self.assertEqual(mat.par.depthfunc, "less")
        self.assertFalse(mat.par.blending)
        with self.assertRaisesRegex(ValueError, "vertex count"):
            self._build(spec, dimensions=(35, 1))

    def test_billboard_material_gets_the_clone_defines(self):
        spec = self._billboard("bb", True, 1, 0)
        spec.update(namespace="render", func="pointsBillboardRender")
        mat = self._one(self._build(spec), "_mat")
        for source in (mat.par.vdat.text, mat.par.pdat.text):
            for define in ("BLEND_MODE 0", "BLUR_LAYER 1", "VIEW_MODE 2"):
                self.assertIn("#define " + define, source)
        self.assertIn('TDInstanceID()', mat.par.vdat.text)
        self.assertIn('TDPos().xy', mat.par.vdat.text)

    def test_default_view_and_rotation_submission(self):
        from math import pi
        view = td_backend.engine_uniforms(320, 160, 0)
        self.assertEqual(view["viewPosition"], [0, 0, 5])
        self.assertEqual(view["viewMatrix"][14], -5)
        self.assertAlmostEqual(view["projectionMatrix"][0], 0.5 / view["viewTanHalfFov"])
        self.assertEqual((view["viewNear"], view["viewFar"], view["viewOrthoHeight"]), (0.1, 1000, 2))
        backend = td_backend.TDBackend(None, "/unused")
        values = {"rotation": [90, 180, 0]}
        for func in ("pointsRender", "pointsBillboardRender", "renderLandscape3d"):
            p = SimpleNamespace(namespace="render", func=func)
            self.assertEqual(backend._submission_uniforms(p, values)["rotation"], [pi / 2, pi, 0])
            self.assertEqual(values["rotation"], [90, 180, 0])
        p = SimpleNamespace(namespace="render", func="meshRender")
        self.assertIs(backend._submission_uniforms(p, values), values)
        backend._legacy_1x = True
        p.func = "pointsRender"
        self.assertIs(backend._submission_uniforms(p, values), values)

    def test_blend_factor_map_uses_installed_menu_names(self):
        for value in td_backend._BLEND_FACTOR_MAP.values():
            self.assertIn(value, self.TD_BLEND_MENU)

    def test_alpha_deposit_sets_premultiplied_over_factors(self):
        created = self._build(self._billboard("alpha", ["ONE", "ONE_MINUS_SRC_ALPHA"], 0, 1))
        mat = self._one(created, "_mat")
        self.assertEqual((mat.par.srcblend, mat.par.destblend), ("one", "omsa"))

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


class ConditionalSkipAndFeedbackTests(unittest.TestCase):
    """Conditional pass skipping resolves automation, uses strict equality, and filters feedback."""

    def test_detect_feedback_ignores_skipped_self_loop_and_skipped_early_writer(self):
        from noisemaker.runtime.render_graph import Pass, RenderGraph

        backend = td_backend.TDBackend(None, "/unused")

        # Skipped self-loop pass must not populate _feedback or set has_feedback.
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

        # Skipped early writer must not hide cross-frame feedback read on a later active pass.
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

        # Strict equality: False != 0 and True != 1, while bool == bool and float == int match.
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

        # Automated aperture: osc(min: 0, max: 0) skips all aperture-gated passes identically to literal 0.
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

        # Automated discrete viewMode: osc(min: 0, max: 0) selects only deposit__VIEW_MODE_0.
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
                # All 3 perspective-mode aperture-gated passes remain built even though the
                # oscillator evaluates to 0 at t=0.25.
                self.assertEqual(len(kept), 3)


class MeshRenderNoMeshTests(unittest.TestCase):
    """When no mesh is bound, meshRender warns, draws no triangle, and keeps its clear pass."""

    @staticmethod
    def _build_dsl(source, *, prebind_mesh=False):
        from noisemaker.compiler import compile_dsl
        from noisemaker.runtime.render_graph import RenderGraph

        created = {}

        class FakeConnector:
            def __init__(self):
                self.connected = None

            def connect(self, op):
                self.connected = op

            def disconnect(self):
                self.connected = None

        def make_op(op_type, name):
            op = SimpleNamespace(
                name=name,
                op_type=op_type,
                par=SimpleNamespace(),
                children=[],
                inputConnectors=[FakeConnector() for _ in range(4)],
            )

            def create(child_type, child_name):
                child = make_op(child_type, child_name)
                op.children.append(child)
                return child

            op.create = create
            created[name] = op
            return op

        class FakeParent:
            def op(self, name):
                return created.get(name)

            def create(self, op_type, name):
                op = make_op(op_type, name)
                op.parent = lambda: self
                op.rows = []
                op.clear = op.rows.clear
                op.appendRow = op.rows.append
                return op

        graph = RenderGraph.from_dict(compile_dsl(source))
        backend = td_backend.TDBackend(
            FakeParent(),
            str(REPO / "td" / "noisemaker" / "shaders" / "effects"),
            width=256,
            height=256,
            time=0,
        )
        if prebind_mesh:
            mesh_pass = next(p for p in graph.passes if p.draw_mode == "triangles")
            pos_id = mesh_pass.inputs["meshPositions"]
            norm_id = mesh_pass.inputs["meshNormals"]
            backend.tex_top[pos_id] = make_op("scriptTOP", "bound_mesh_pos")
            backend.tex_top[norm_id] = make_op("scriptTOP", "bound_mesh_norm")
            backend._tex_res[pos_id] = (36, 1)
            backend._tex_res[norm_id] = (36, 1)

        with mock.patch.object(td_backend, "_in_td", return_value=True), \
                mock.patch.object(td_backend, "_td", side_effect=lambda name: name), \
                mock.patch.dict(sys.modules, td=SimpleNamespace(tableDAT="tableDAT")):
            presented = backend.build(graph)
        return backend, created, presented

    def test_noise_mesh_render_without_mesh_warns_skips_triangles_and_keeps_clear(self):
        source = "search synth, render\nnoise().meshRender().write(o0)\nrender(o0)\n"
        backend, created, presented = self._build_dsl(source)
        self.assertEqual(presented.op_type, "nullTOP")
        clear_tops = backend._prog_tops.get("clear", [])
        self.assertEqual(len(clear_tops), 1)
        self.assertIs(presented.inputConnectors[0].connected, clear_tops[0])
        self.assertEqual([op for op in created.values() if op.op_type in ("geometryCOMP", "glslMAT", "renderTOP")], [])
        self.assertTrue(
            any("meshPositions" in w and "node_1_pass_1" in w for w in backend.warnings),
            backend.warnings,
        )

    def test_mesh_loader_mesh_render_without_mesh_warns_skips_triangles_and_keeps_clear(self):
        source = "search render\nmeshLoader().meshRender().write(o0)\nrender(o0)\n"
        backend, created, presented = self._build_dsl(source)
        self.assertEqual(presented.op_type, "nullTOP")
        clear_tops = backend._prog_tops.get("clear", [])
        self.assertEqual(len(clear_tops), 1)
        self.assertIs(presented.inputConnectors[0].connected, clear_tops[0])
        preview_tops = backend._prog_tops.get("preview", [])
        self.assertEqual(len(preview_tops), 1)
        default_in = backend._default_in
        self.assertIsNotNone(default_in)
        self.assertIs(preview_tops[0].inputConnectors[0].connected, default_in)
        self.assertIs(preview_tops[0].inputConnectors[1].connected, default_in)
        self.assertEqual([op for op in created.values() if op.op_type in ("geometryCOMP", "glslMAT", "renderTOP")], [])
        self.assertTrue(
            any("meshPositions" in w and "node_1_pass_1" in w for w in backend.warnings),
            backend.warnings,
        )

    def test_shaders_1_mesh_render_without_mesh_warns_skips_triangles_and_keeps_clear(self):
        for label, source in (
            ("noise.meshRender", "search synth, render\nshaders 1\nnoise().meshRender().write(o0)\nrender(o0)\n"),
            ("meshLoader.meshRender", "search render\nshaders 1\nmeshLoader().meshRender().write(o0)\nrender(o0)\n"),
        ):
            with self.subTest(case=label):
                backend, created, presented = self._build_dsl(source)
                self.assertEqual(presented.op_type, "nullTOP")
                clear_tops = backend._prog_tops.get("clear", [])
                self.assertEqual(len(clear_tops), 1)
                self.assertIs(presented.inputConnectors[0].connected, clear_tops[0])
                self.assertEqual(
                    [op for op in created.values() if op.op_type in ("geometryCOMP", "glslMAT", "renderTOP")],
                    [],
                )
                self.assertTrue(
                    any("meshPositions" in w and "node_1_pass_1" in w for w in backend.warnings),
                    backend.warnings,
                )

    def test_shaders_1_mesh_render_with_bound_mesh_fails_closed(self):
        source = "search synth, render\nshaders 1\nnoise().meshRender().write(o0)\nrender(o0)\n"
        with self.assertRaisesRegex(ValueError, "unsupported triangle pass"):
            self._build_dsl(source, prebind_mesh=True)

    def test_non_mesh_render_triangles_pass_without_mesh_fails_closed(self):
        from noisemaker.runtime.render_graph import Pass

        backend = td_backend.TDBackend(
            SimpleNamespace(),
            str(REPO / "td" / "noisemaker" / "shaders" / "effects"),
            width=256,
            height=256,
            time=0,
        )
        p = Pass.from_dict({
            "id": "custom_tri",
            "namespace": "user",
            "func": "customMesh",
            "progName": "render",
            "drawMode": "triangles",
            "inputs": {"meshPositions": "global_mesh0_positions"},
            "outputs": {"fragColor": "out"},
        })
        graph = SimpleNamespace(spec_for=lambda _tid: None)
        with self.assertRaisesRegex(ValueError, "unsupported triangle pass"):
            backend._build_points(p, graph)

    def test_bound_mesh_render_still_draws_triangles_over_clear(self):
        source = "search synth, render\nnoise().meshRender().write(o0)\nrender(o0)\n"
        backend, created, presented = self._build_dsl(source, prebind_mesh=True)
        geos = [op for op in created.values() if op.op_type == "geometryCOMP"]
        mats = [op for op in created.values() if op.op_type == "glslMAT"]
        renders = [op for op in created.values() if op.op_type == "renderTOP"]
        self.assertEqual((len(geos), len(mats), len(renders)), (1, 1, 1))
        self.assertEqual(geos[0].par.numinstances, 12)
        acc = presented.inputConnectors[0].connected
        self.assertIsNotNone(acc)
        self.assertTrue(acc.name.endswith("_acc"))


class PointsRenderNoEmitTests(unittest.TestCase):
    """When no pointsEmit() precedes pointsRender/pointsBillboardRender, deposit passes warn and skip."""

    def test_noise_points_render_without_emit_warns_skips_deposit_and_blends_input(self):
        source = "search synth, render\nnoise().pointsRender().write(o0)\nrender(o0)\n"
        backend, created, presented = MeshRenderNoMeshTests._build_dsl(source)
        self.assertEqual(presented.op_type, "nullTOP")
        self.assertEqual(
            [op for op in created.values() if op.op_type in ("geometryCOMP", "glslMAT", "renderTOP")],
            [],
        )
        self.assertEqual(len(backend._prog_tops.get("blend", [])), 1)
        self.assertTrue(
            any("xyzTex" in w and "node_1_pass_2" in w for w in backend.warnings),
            backend.warnings,
        )

    def test_noise_points_billboard_render_without_emit_warns_skips_deposit_and_blends_input(self):
        cases = (
            ("default", "search synth, render\nnoise().pointsBillboardRender().write(o0)\nrender(o0)\n", 0),
            (
                "perspective_aperture",
                "search synth, render\nnoise().pointsBillboardRender(viewMode: perspective, aperture: 2).write(o0)\nrender(o0)\n",
                1,
            ),
            (
                "alpha",
                "search synth, render\nnoise().pointsBillboardRender(blendMode: alpha).write(o0)\nrender(o0)\n",
                0,
            ),
        )
        for label, source, expect_clear_defocus in cases:
            with self.subTest(case=label):
                backend, created, presented = MeshRenderNoMeshTests._build_dsl(source)
                self.assertEqual(presented.op_type, "nullTOP")
                self.assertEqual(
                    [op for op in created.values() if op.op_type in ("geometryCOMP", "glslMAT", "renderTOP")],
                    [],
                )
                self.assertEqual(len(backend._prog_tops.get("copy", [])), 1)
                self.assertEqual(len(backend._prog_tops.get("blend", [])), 1)
                self.assertEqual(len(backend._prog_tops.get("clearDefocus", [])), expect_clear_defocus)
                self.assertTrue(
                    any("xyzTex" in w and "skipped" in w for w in backend.warnings),
                    backend.warnings,
                )

    def test_shaders_1_points_render_and_billboard_without_emit_succeed(self):
        for label, source in (
            ("pointsRender", "search synth, render\nshaders 1\nnoise().pointsRender().write(o0)\nrender(o0)\n"),
            ("pointsBillboardRender", "search synth, render\nshaders 1\nnoise().pointsBillboardRender().write(o0)\nrender(o0)\n"),
        ):
            with self.subTest(case=label):
                backend, created, presented = MeshRenderNoMeshTests._build_dsl(source)
                self.assertEqual(presented.op_type, "nullTOP")
                self.assertEqual(
                    [op for op in created.values() if op.op_type in ("geometryCOMP", "glslMAT", "renderTOP")],
                    [],
                )
                self.assertTrue(
                    any("unresolved" in w and "skipped" in w for w in backend.warnings),
                    backend.warnings,
                )

    def test_points_emit_points_render_and_billboard_still_build_scatter_ops(self):
        pr_source = "search synth, render\nnoise().pointsEmit().pointsRender().write(o0)\nrender(o0)\n"
        _backend, created, presented = MeshRenderNoMeshTests._build_dsl(pr_source)
        self.assertEqual(presented.op_type, "nullTOP")
        self.assertEqual(len([op for op in created.values() if op.op_type == "geometryCOMP"]), 1)
        self.assertEqual(len([op for op in created.values() if op.op_type == "glslMAT"]), 1)
        self.assertEqual(len([op for op in created.values() if op.op_type == "renderTOP"]), 1)

        bb_source = (
            "search synth, render\n"
            "noise().pointsEmit().pointsBillboardRender(viewMode: perspective, aperture: 2).write(o0)\n"
            "render(o0)\n"
        )
        _backend, created, presented = MeshRenderNoMeshTests._build_dsl(bb_source)
        self.assertEqual(presented.op_type, "nullTOP")
        self.assertGreaterEqual(len([op for op in created.values() if op.op_type == "geometryCOMP"]), 2)
        self.assertGreaterEqual(len([op for op in created.values() if op.op_type == "glslMAT"]), 2)
        self.assertGreaterEqual(len([op for op in created.values() if op.op_type == "renderTOP"]), 2)

    def test_points_pass_with_resolved_xyz_and_missing_rgba_warns_and_skips(self):
        from noisemaker.runtime.render_graph import Pass

        created = {}

        class FakeParent:
            def op(self, name):
                return created.get(name)

            def create(self, op_type, name):
                op = SimpleNamespace(name=name, op_type=op_type, par=SimpleNamespace(), children=[])
                created[name] = op
                return op

        backend = td_backend.TDBackend(
            FakeParent(),
            str(REPO / "td" / "noisemaker" / "shaders" / "effects"),
            width=256,
            height=256,
            time=0,
        )
        backend.tex_top["global_xyz_chain_0"] = SimpleNamespace(name="xyz_top")
        backend._tex_res["global_xyz_chain_0"] = (16, 16)
        p = Pass.from_dict({
            "id": "node_1_pass_2",
            "namespace": "render",
            "func": "pointsRender",
            "progName": "deposit",
            "drawMode": "points",
            "defines": {"VIEW_MODE": 0},
            "inputs": {"xyzTex": "global_xyz_chain_0", "rgbaTex": "global_rgba_chain_0"},
            "outputs": {"fragColor": "global_points_trail_chain_0"},
        })
        graph = SimpleNamespace(spec_for=lambda _tid: None)
        backend._build_points(p, graph)
        self.assertEqual(created, {})
        self.assertTrue(
            any("rgbaTex" in w and "node_1_pass_2" in w and "skipped" in w for w in backend.warnings),
            backend.warnings,
        )

    def test_half_bound_mesh_render_still_fails_closed(self):
        from noisemaker.runtime.render_graph import Pass

        backend = td_backend.TDBackend(
            SimpleNamespace(),
            str(REPO / "td" / "noisemaker" / "shaders" / "effects"),
            width=256,
            height=256,
            time=0,
        )
        backend.tex_top["global_mesh0_positions"] = SimpleNamespace(name="bound_pos")
        backend._tex_res["global_mesh0_positions"] = (36, 1)
        p = Pass.from_dict({
            "id": "node_1_pass_1",
            "namespace": "render",
            "func": "meshRender",
            "progName": "render",
            "drawMode": "triangles",
            "inputs": {
                "meshPositions": "global_mesh0_positions",
                "meshNormals": "global_mesh0_normals",
            },
            "outputs": {"fragColor": "node_1_out"},
        })
        graph = SimpleNamespace(spec_for=lambda _tid: None)
        with self.assertRaisesRegex(ValueError, "missing meshNormals input"):
            backend._build_points(p, graph)


class RunIfAutomationConstancyTests(unittest.TestCase):
    """`runIf` with a time-varying selector must keep its pass built, like `skipIf`."""

    @staticmethod
    def _pass(uniforms, conditions):
        from noisemaker.runtime.render_graph import Pass
        return Pass(
            id="r0", pass_type="effect", namespace="synth", func="f",
            prog_name="f", program="f", uniforms=uniforms, conditions=conditions,
        )

    def test_time_varying_run_if_selector_keeps_pass_built(self):
        from noisemaker.compiler.dsl_compiler import compile_graph
        from noisemaker.compiler.lang.effect_registry import EffectRegistry
        from noisemaker.runtime.render_graph import RenderGraph

        reg = EffectRegistry.load_from_directory()
        graph = RenderGraph.from_dict(compile_graph(
            "search synth, render\n"
            "solid().pointsEmit().pointsBillboardRender(viewMode: perspective, aperture: osc(min: 0, max: 5)).write(o0)\n"
            "render(o0)\n",
            reg,
        ))
        osc_aperture = next(
            p.uniforms['aperture'] for p in graph.passes
            if (p.uniforms or {}).get('aperture', {}).get('type') == 'Oscillator'
        )
        backend = td_backend.TDBackend(None, "/unused", time=0.0)
        run_if = self._pass({'aperture': osc_aperture},
                            {'runIf': [{'uniform': 'aperture', 'equals': 5}]})
        self.assertFalse(backend._should_skip_pass(run_if))

        # A constant selector still gates normally, in both directions.
        const_yes = self._pass({'gate': 1}, {'runIf': [{'uniform': 'gate', 'equals': 1}]})
        const_no = self._pass({'gate': 1}, {'runIf': [{'uniform': 'gate', 'equals': 2}]})
        self.assertFalse(backend._should_skip_pass(const_yes))
        self.assertTrue(backend._should_skip_pass(const_no))

        # Every condition in a multi-entry runIf is honoured, not just the first.
        multi = self._pass(
            {'a': 1, 'b': 3},
            {'runIf': [{'uniform': 'a', 'equals': 1}, {'uniform': 'b', 'equals': 2}]},
        )
        self.assertTrue(backend._should_skip_pass(multi))


if __name__ == '__main__':
    unittest.main()
