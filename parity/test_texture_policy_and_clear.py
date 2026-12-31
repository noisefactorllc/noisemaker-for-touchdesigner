"""Unit tests for texture policy fields (filter, mipmaps, persistent) and pass.clear."""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.runtime.render_graph import RenderGraph  # noqa: E402


class TexturePolicyAndClearTests(unittest.TestCase):
    def test_compile_graph_and_render_graph_preserve_texture_policies_and_clear(self):
        reg = EffectRegistry.load_from_directory()
        reg.register({
            'format': 'noisemaker-portable-effect',
            'version': 2,
            'name': 'PolicyProbe',
            'namespace': 'user',
            'func': 'policyProbe',
            'textures': {
                'mipTex': {
                    'width': 'screen',
                    'height': 'screen',
                    'format': 'rgba8unorm',
                    'mipmaps': True,
                    'persistent': True,
                },
                'explicitFalseTex': {
                    'width': 'screen',
                    'height': 'screen',
                    'format': 'rgba16f',
                    'mipmaps': False,
                    'persistent': False,
                },
                'plainTex': {
                    'width': 'screen',
                    'height': 'screen',
                    'format': 'rgba16f',
                },
            },
            'textures3d': {
                'volTex': {
                    'width': 16,
                    'height': 16,
                    'depth': 16,
                    'format': 'rgba16f',
                    'filter': 'nearest',
                },
                'volPlain': {
                    'width': 16,
                    'height': 16,
                    'depth': 16,
                    'format': 'rgba16f',
                },
            },
            'passes': [
                {
                    'name': 'clearOn',
                    'program': 'clearOn',
                    'clear': True,
                    'inputs': {},
                    'outputs': {'fragColor': 'mipTex'},
                },
                {
                    'name': 'clearOff',
                    'program': 'clearOff',
                    'clear': False,
                    'inputs': {'mipTex': 'mipTex', 'volTex': 'volTex'},
                    'outputs': {'fragColor': 'plainTex'},
                },
                {
                    'name': 'clearOmitted',
                    'program': 'clearOmitted',
                    'inputs': {'plainTex': 'plainTex'},
                    'outputs': {'fragColor': 'outputTex'},
                },
            ],
        })

        graph = compile_graph('search user\npolicyProbe().write(o0)\nrender(o0)\n', reg)
        textures = graph['textures']

        mip_tex = textures['node_0_mipTex']
        self.assertIs(mip_tex.get('mipmaps'), True)
        self.assertIs(mip_tex.get('persistent'), True)
        self.assertNotIn('filter', mip_tex)

        false_tex = textures['node_0_explicitFalseTex']
        self.assertIs(false_tex.get('mipmaps'), False)
        self.assertIs(false_tex.get('persistent'), False)
        self.assertNotIn('filter', false_tex)

        plain_tex = textures['node_0_plainTex']
        self.assertNotIn('filter', plain_tex)
        self.assertNotIn('mipmaps', plain_tex)
        self.assertNotIn('persistent', plain_tex)

        vol_tex = textures['node_0_volTex']
        self.assertIs(vol_tex.get('is3D'), True)
        self.assertEqual(vol_tex.get('filter'), 'nearest')
        self.assertNotIn('mipmaps', vol_tex)
        self.assertNotIn('persistent', vol_tex)

        vol_plain = textures['node_0_volPlain']
        self.assertIs(vol_plain.get('is3D'), True)
        self.assertNotIn('filter', vol_plain)
        self.assertNotIn('mipmaps', vol_plain)
        self.assertNotIn('persistent', vol_plain)

        effect_passes = [p for p in graph['passes'] if p.get('func') == 'policyProbe']
        self.assertEqual(len(effect_passes), 3)
        self.assertIn('clear', effect_passes[0])
        self.assertIs(effect_passes[0]['clear'], True)
        self.assertIn('clear', effect_passes[1])
        self.assertIs(effect_passes[1]['clear'], False)
        self.assertNotIn('clear', effect_passes[2])

        rg = RenderGraph.from_dict(graph)
        self.assertIs(rg.textures['node_0_mipTex'].mipmaps, True)
        self.assertIs(rg.textures['node_0_mipTex'].persistent, True)
        self.assertIsNone(rg.textures['node_0_mipTex'].filter)

        self.assertIs(rg.textures['node_0_explicitFalseTex'].mipmaps, False)
        self.assertIs(rg.textures['node_0_explicitFalseTex'].persistent, False)
        self.assertIsNone(rg.textures['node_0_explicitFalseTex'].filter)

        self.assertIsNone(rg.textures['node_0_plainTex'].mipmaps)
        self.assertIsNone(rg.textures['node_0_plainTex'].persistent)
        self.assertIsNone(rg.textures['node_0_plainTex'].filter)

        self.assertEqual(rg.textures['node_0_volTex'].filter, 'nearest')
        self.assertIsNone(rg.textures['node_0_volTex'].mipmaps)
        self.assertIsNone(rg.textures['node_0_volTex'].persistent)

        self.assertIsNone(rg.textures['node_0_volPlain'].filter)
        self.assertIsNone(rg.textures['node_0_volPlain'].mipmaps)
        self.assertIsNone(rg.textures['node_0_volPlain'].persistent)

        rg_passes = [p for p in rg.passes if p.func == 'policyProbe']
        self.assertEqual(len(rg_passes), 3)
        self.assertIs(rg_passes[0].clear, True)
        self.assertIs(rg_passes[1].clear, False)
        self.assertIsNone(rg_passes[2].clear)

    def test_omitted_fields_stay_absent_on_builtin_effects(self):
        reg = EffectRegistry.load_from_directory()
        graph = compile_graph('search synth\nnoise().write(o0)\nrender(o0)\n', reg)
        for spec in graph['textures'].values():
            self.assertNotIn('filter', spec)
            self.assertNotIn('mipmaps', spec)
            self.assertNotIn('persistent', spec)
        for p in graph['passes']:
            self.assertNotIn('clear', p)

    def test_container_mismatched_policy_fields_are_dropped_on_the_compile_path(self):
        """A definition that puts a policy in the WRONG container must not leak it.

        `_parse_texture_spec` copies filter/mipmaps/persistent verbatim, so the
        container split is enforced only by `_normalize_texture`. Probe both
        directions through the real compile_graph path (not the helper):
          * 3D texture (incl. a spec physically declared under "textures" with
            is3D:true) -> filter kept, mipmaps/persistent dropped;
          * 2D texture -> filter dropped, mipmaps/persistent kept.
        """
        reg = EffectRegistry.load_from_directory()
        reg.register({
            'format': 'noisemaker-portable-effect',
            'version': 2,
            'name': 'SplitProbe',
            'namespace': 'user',
            'func': 'splitProbe',
            'textures': {
                'twoD': {
                    'width': 'screen',
                    'height': 'screen',
                    'format': 'rgba16f',
                    'is3D': False,
                    'filter': 'nearest',
                    'mipmaps': False,
                    'persistent': True,
                },
                'threeDUnder2D': {
                    'width': 8,
                    'height': 8,
                    'depth': 8,
                    'format': 'rgba16f',
                    'is3D': True,
                    'filter': 'linear',
                    'mipmaps': True,
                    'persistent': True,
                },
            },
            'passes': [
                {
                    'name': 'probe',
                    'program': 'probe',
                    'inputs': {'twoD': 'twoD', 'threeDUnder2D': 'threeDUnder2D'},
                    'outputs': {'fragColor': 'splitOut'},
                },
            ],
        })

        graph = compile_graph('search user\nsplitProbe().write(o0)\nrender(o0)\n', reg)
        textures = graph['textures']

        two_d = textures['node_0_twoD']
        self.assertNotIn('filter', two_d)
        self.assertIs(two_d.get('mipmaps'), False)
        self.assertIs(two_d.get('persistent'), True)

        three_d = textures['node_0_threeDUnder2D']
        self.assertIs(three_d.get('is3D'), True)
        self.assertEqual(three_d.get('filter'), 'linear')
        self.assertNotIn('mipmaps', three_d)
        self.assertNotIn('persistent', three_d)

    def test_empty_filter_omitted_and_container_split_enforced(self):
        from noisemaker.compiler.dsl_compiler import _normalize_texture

        tex2d = _normalize_texture({
            'width': 'screen',
            'height': 'screen',
            'format': 'rgba16f',
            'is3D': False,
            'filter': 'nearest',
            'mipmaps': True,
        })
        self.assertNotIn('filter', tex2d)
        self.assertIs(tex2d.get('mipmaps'), True)

        tex3d = _normalize_texture({
            'width': 8,
            'height': 8,
            'depth': 8,
            'format': 'rgba16f',
            'is3D': True,
            'filter': '',
            'mipmaps': True,
            'persistent': True,
        })
        self.assertNotIn('filter', tex3d)
        self.assertNotIn('mipmaps', tex3d)
        self.assertNotIn('persistent', tex3d)


if __name__ == '__main__':
    unittest.main()
