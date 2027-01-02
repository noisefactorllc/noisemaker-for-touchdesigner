"""2.x: inline textures reaching colormode-gated surface params compile and route.

`remap(zone0Tex: noise())` and `mashup(layer0Tex: noise())` bind an inline noise
chain to a surface global that carries a `colorModeUniform`. The validator
resolves that inline chain to an unnamed `{kind:'temp', index:N}` surface, so the
expander's colormode pass must not index `arg['name']` on it (previously a raw
KeyError 'name' from _args_first_pass). Inline generators on a points input and
consumers of the same param keep resolving their producer. Named surfaces, the
`none`/unset default, and unknown-effect errors keep their existing behavior.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

SEARCH = 'search synth\n'
SEARCH_POINTS = 'search synth, render, points\n'
SEARCH_MIXER = 'search synth, mixer\n'
RENDER = 'render(o0)\n'
INLINE = SEARCH + 'remap(zone0Tex: noise()).write(o0)\n' + RENDER
NAMED = SEARCH + 'noise().write(o1)\nremap(zone0Tex: read(o1)).write(o0)\n' + RENDER
UNSET = SEARCH + 'remap().write(o0)\n' + RENDER
UNKNOWN = SEARCH + 'noise().nosucheffect().write(o0)\n' + RENDER
MASHUP_INLINE = SEARCH_MIXER + 'noise().mashup(layer0Tex: noise()).write(o0)\n' + RENDER
MASHUP_UNSET = SEARCH_MIXER + 'noise().mashup().write(o0)\n' + RENDER
MASHUP_NAMED = SEARCH_MIXER + 'noise().write(o1)\nnoise().mashup(layer0Tex: read(o1)).write(o0)\n' + RENDER
POINTS_INLINE = (SEARCH_POINTS
                 + 'noise().pointsEmit(stateSize: x64, diffuseTex: noise())'
                   '.pointsRender().write(o0)\n' + RENDER)
POINTS_UNSET = (SEARCH_POINTS + 'noise().pointsEmit(stateSize: x64)'
                '.pointsRender().write(o0)\n' + RENDER)
# remap is a starter chain here, so the chain's own surface must land in zone0.
MIDCHAIN_UNSET = SEARCH + 'noise().remap().write(o0)\n' + RENDER
ZONES = ', '.join('zone%dTex: noise()' % i for i in range(8))
ALL_ZONES = SEARCH + 'remap(%s).write(o0)\n' % ZONES + RENDER
ZONE_OUT_OF_RANGE = SEARCH + 'remap(zone8Tex: noise()).write(o0)\n' + RENDER
# A saved call (`d` copies the declaration of `c`, drawn after `b` is rebound)
# remapped beside an unrelated neighbour `d0`, whose name shares its prefix.
SAVED_HEAD = SEARCH_MIXER + 'seed 7\n'
SAVED_DECL = SAVED_HEAD + (
    'let b = noise().noise()\n'
    'let a = b()\n'
    'let c = a()\n'
    'let b = noise\n'
    'let d = c\n')
PREFIX_NEIGHBOR = SAVED_DECL + (
    'let d0 = noise()\n'
    'remap(zone0Tex: d(), zone1Tex: d0()).write(o0)\n' + RENDER)


class TestRemapTexture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def _compile(self, src):
        return compile_graph(src, self.registry)

    def _passes(self, graph, prog_name):
        return [p for p in graph['passes'] if p.get('progName') == prog_name]

    def test_inline_texture_compiles(self):
        graph = self._compile(INLINE)
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(remap), 1, graph['passes'])
        # zone0_active: 1 marks the zone as carrying a texture.
        self.assertEqual(remap[0]['uniforms'].get('zone0_active'), 1)

    def test_inline_texture_consumes_noise_producer(self):
        graph = self._compile(INLINE)
        noise = self._passes(graph, 'noise')
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(noise), 1)
        self.assertEqual(len(remap), 1)
        bound = remap[0]['inputs'].get('zone0_tex')
        self.assertEqual(bound, noise[0]['outputs'].get('fragColor'))
        self.assertIn(bound, graph['textures'])
        # Untouched zones stay explicitly unbound.
        self.assertEqual(remap[0]['inputs'].get('zone1_tex'), 'none')

    def test_named_texture_reference_preserved(self):
        graph = self._compile(NAMED)
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(remap), 1)
        self.assertEqual(remap[0]['inputs'].get('zone0_tex'), 'global_o1')
        self.assertEqual(remap[0]['uniforms'].get('zone0_active'), 1)

    def test_unset_texture_stays_inactive(self):
        graph = self._compile(UNSET)
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(remap), 1)
        self.assertEqual(remap[0]['inputs'].get('zone0_tex'), 'none')
        self.assertEqual(remap[0]['uniforms'].get('zone0_active'), 0)

    def test_unknown_effect_still_errors(self):
        with self.assertRaises(CompileError) as ctx:
            self._compile(UNKNOWN)
        messages = [d.get('message') for d in (ctx.exception.diagnostics or [])]
        self.assertTrue(any("Unknown effect: 'nosucheffect'" in (m or '') for m in messages),
                        messages)

    def test_unknown_effect_inside_inline_texture_points_at_the_call(self):
        # The error must name the inline chain, not the remap() that feeds on it.
        with self.assertRaises(CompileError) as ctx:
            self._compile(SEARCH + 'remap(zone0Tex: noise().nosucheffect()).write(o0)\n' + RENDER)
        diags = [d for d in (ctx.exception.diagnostics or [])
                 if "Unknown effect: 'nosucheffect'" in (d.get('message') or '')]
        self.assertEqual(len(diags), 1, ctx.exception.diagnostics)
        self.assertEqual('S001', diags[0].get('code'))
        # `nosucheffect` starts at column 25 of the remap line.
        self.assertEqual({'line': 2, 'column': 25}, diags[0].get('location'))

    def test_untouched_zones_stay_unbound_between_two_inline_textures(self):
        # Only the authored zones turn active; the neighbours keep the unset
        # default, and each inline chain gets its own producer surface.
        graph = self._compile(SEARCH + 'remap(zone0Tex: noise(), zone2Tex: noise()).write(o0)\n'
                              + RENDER)
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(remap), 1)
        active = {k: v for k, v in remap[0]['uniforms'].items()
                  if k.endswith('_active') and v}
        self.assertEqual({'zone0_active': 1, 'zone2_active': 1}, active)
        self.assertEqual('node_0_out', remap[0]['inputs'].get('zone0_tex'))
        self.assertEqual('node_1_out', remap[0]['inputs'].get('zone2_tex'))
        for zone in ('zone1_tex', 'zone3_tex', 'zone7_tex'):
            self.assertEqual('none', remap[0]['inputs'].get(zone), zone)
        self.assertEqual(2, len(self._passes(graph, 'noise')))

    def test_last_zone_binds_its_inline_texture(self):
        graph = self._compile(SEARCH + 'remap(zone7Tex: noise()).write(o0)\n' + RENDER)
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(remap), 1)
        self.assertEqual('node_0_out', remap[0]['inputs'].get('zone7_tex'))
        self.assertEqual(1, remap[0]['uniforms'].get('zone7_active'))
        self.assertEqual(0, remap[0]['uniforms'].get('zone0_active'))

    def test_starter_chain_owns_zone0_when_no_zone_is_authored(self):
        # `noise().remap()` makes remap a mid-chain starter: the chain's own
        # surface must be routed into the first free zone, not dropped.
        graph = self._compile(MIDCHAIN_UNSET)
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(remap), 1)
        self.assertEqual('node_0_out', remap[0]['inputs'].get('zone0_tex'))
        self.assertEqual(1, remap[0]['uniforms'].get('zone0_active'))
        self.assertEqual(0, remap[0]['uniforms'].get('zone1_active'))
        self.assertEqual(1, len(self._passes(graph, 'noise')))

    def test_authored_zone0_pushes_the_starter_chain_to_zone1(self):
        graph = self._compile(SEARCH + 'noise().remap(zone0Tex: noise()).write(o0)\n' + RENDER)
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(remap), 1)
        # The authored inline chain keeps zone0; the starter chain avoids it.
        self.assertEqual('node_1_out', remap[0]['inputs'].get('zone0_tex'))
        self.assertEqual('node_0_out', remap[0]['inputs'].get('zone1_tex'))
        self.assertEqual(1, remap[0]['uniforms'].get('zone0_active'))
        self.assertEqual(1, remap[0]['uniforms'].get('zone1_active'))

    def test_starter_chain_is_not_bound_when_every_zone_is_authored(self):
        # Eight authored zones exhaust the surface slots, so the chain's own
        # surface must stay unbound instead of displacing an authored zone.
        graph = self._compile(SEARCH + 'noise().remap(%s).write(o0)\n' % ZONES + RENDER)
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(remap), 1)
        bound = {remap[0]['inputs'].get('zone%d_tex' % i) for i in range(8)}
        self.assertEqual({'node_%d_out' % n for n in range(1, 9)}, bound)
        self.assertNotIn('node_0_out', remap[0]['inputs'].values())
        self.assertEqual(9, len(self._passes(graph, 'noise')))
        self.assertTrue(all(remap[0]['uniforms'].get('zone%d_active' % i) == 1
                            for i in range(8)))

    def test_active_uniform_agrees_with_binding_for_every_source(self):
        # One invariant over all four surface sources: a zone is active iff it
        # binds something, and everything bound resolves to a declared texture.
        sources = (UNSET,
                   INLINE,
                   SEARCH + 'noise().write(o1)\n'
                            'remap(zone3Tex: read(o1), zone6Tex: none).write(o0)\n' + RENDER,
                   SEARCH + 'noise().remap(zone2Tex: noise(), zone5Tex: noise()).write(o0)\n'
                            + RENDER)
        for src in sources:
            graph = self._compile(src)
            remap = self._passes(graph, 'remap')
            self.assertEqual(len(remap), 1, src)
            for zone in range(8):
                bound = remap[0]['inputs'].get('zone%d_tex' % zone)
                active = remap[0]['uniforms'].get('zone%d_active' % zone)
                self.assertEqual(active == 1, bound != 'none', (src, zone, bound, active))
                if active == 1:
                    self.assertTrue(bound in graph['textures'] or bound.startswith('global_'),
                                    (src, zone, bound))

    def test_zone_out_of_range_reports_s001_at_the_key(self):
        with self.assertRaises(CompileError) as ctx:
            self._compile(ZONE_OUT_OF_RANGE)
        diags = [(d.get('code'), d.get('message'), d.get('location'))
                 for d in (ctx.exception.diagnostics or [])]
        self.assertEqual([('S001', "Unknown argument 'zone8Tex' for remap()",
                           {'line': 2, 'column': 17})], diags)

    def test_starter_chain_skips_a_zone_authored_as_none(self):
        # An explicit `none` still claims zone0: the starter chain must fall
        # through to the next free zone instead of overwriting the author's
        # "this zone is empty" and re-activating it.
        graph = self._compile(SEARCH + 'noise().remap(zone0Tex: none).write(o0)\n' + RENDER)
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(remap), 1)
        self.assertEqual('none', remap[0]['inputs'].get('zone0_tex'))
        self.assertEqual(0, remap[0]['uniforms'].get('zone0_active'))
        self.assertEqual('node_0_out', remap[0]['inputs'].get('zone1_tex'))
        self.assertEqual(1, remap[0]['uniforms'].get('zone1_active'))

    def test_zone_may_bind_a_global_surface(self):
        # `read(oX)` needs no producer pass; the zone is active and resolves to
        # the global, and unbound neighbours stay unbound.
        graph = self._compile(SEARCH + 'remap(zone0Tex: read(o0)).write(o0)\n' + RENDER)
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(remap), 1)
        self.assertEqual('global_o0', remap[0]['inputs'].get('zone0_tex'))
        self.assertEqual(1, remap[0]['uniforms'].get('zone0_active'))
        for zone in ('zone1_tex', 'zone7_tex'):
            self.assertEqual('none', remap[0]['inputs'].get(zone), zone)
        self.assertEqual([], self._passes(graph, 'noise'))

    def test_repeated_zone_key_binds_one_producer(self):
        # A repeated key collapses to a single binding; it must not emit a
        # second inline chain or leave the zone half-bound.
        graph = self._compile(SEARCH + 'remap(zone0Tex: noise(), zone0Tex: noise()).write(o0)\n'
                              + RENDER)
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(remap), 1)
        self.assertEqual('node_0_out', remap[0]['inputs'].get('zone0_tex'))
        self.assertEqual(1, remap[0]['uniforms'].get('zone0_active'))
        self.assertEqual(1, len(self._passes(graph, 'noise')))

    def test_saved_declaration_zone_ignores_a_prefix_sharing_neighbour(self):
        # A saved call remapped into zone0 keeps the seed of the let it was
        # written in (7) while the unrelated neighbour `d0` -- declared with
        # `d` as a name prefix -- binds its own producer with its own seed.
        graph = self._compile(PREFIX_NEIGHBOR)
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(remap), 1, graph['passes'])
        self.assertEqual(2, len(self._passes(graph, 'noise')))
        target = self._producer(graph, remap[0]['inputs'].get('zone0_tex'))
        neighbor = self._producer(graph, remap[0]['inputs'].get('zone1_tex'))
        self.assertEqual(7, target['uniforms'].get('seed'), target)
        self.assertEqual(42, neighbor['uniforms'].get('seed'), neighbor)
        self.assertNotEqual(target['nodeId'], neighbor['nodeId'])
        self.assertEqual({'zone0_active': 1, 'zone1_active': 1},
                         {k: v for k, v in remap[0]['uniforms'].items()
                          if k.endswith('_active') and v})

    def test_prefix_sharing_neighbour_stays_inactive_until_it_is_remapped(self):
        # The same saved call alone: declaring `d0` must not activate zone1 nor
        # add a second producer, so the neighbour only binds when it is used.
        graph = self._compile(SAVED_DECL + 'let d0 = noise()\n'
                              'remap(zone0Tex: d()).write(o0)\n' + RENDER)
        remap = self._passes(graph, 'remap')
        self.assertEqual(len(remap), 1)
        self.assertEqual(1, len(self._passes(graph, 'noise')))
        self.assertEqual(7, self._producer(graph, remap[0]['inputs'].get('zone0_tex'))
                         ['uniforms'].get('seed'))
        self.assertEqual('none', remap[0]['inputs'].get('zone1_tex'))
        self.assertEqual(0, remap[0]['uniforms'].get('zone1_active'))

    # mashup: layer0Tex carries `colorModeUniform: layer0_active`.

    @staticmethod
    def _producer(graph, surface):
        for p in graph['passes']:
            if surface in (p.get('outputs') or {}).values():
                return p
        raise AssertionError('no pass produces %r' % (surface,))

    def test_mashup_inline_layer_routes_from_noise(self):
        graph = self._compile(MASHUP_INLINE)
        mashup = self._passes(graph, 'mashup')
        self.assertEqual(len(mashup), 1, graph['passes'])
        self.assertEqual(mashup[0]['inputs'].get('source'), 'node_0_out')
        self.assertEqual(mashup[0]['inputs'].get('layer0_tex'), 'node_1_out')
        self.assertEqual(mashup[0]['uniforms'].get('layer0_active'), 1)
        self.assertIn('node_0_out', graph['textures'])
        self.assertIn('node_1_out', graph['textures'])
        for surface in ('node_0_out', 'node_1_out'):
            producer = self._producer(graph, surface)
            self.assertEqual(producer.get('func'), 'noise', producer)
            self.assertEqual(producer.get('inputs'), {}, producer)

    def test_mashup_unset_layer_stays_inactive(self):
        graph = self._compile(MASHUP_UNSET)
        mashup = self._passes(graph, 'mashup')
        self.assertEqual(len(mashup), 1)
        self.assertEqual(mashup[0]['inputs'].get('layer0_tex'), 'none')
        self.assertEqual(mashup[0]['uniforms'].get('layer0_active'), 0)

    def test_mashup_named_layer_preserved(self):
        graph = self._compile(MASHUP_NAMED)
        mashup = self._passes(graph, 'mashup')
        self.assertEqual(len(mashup), 1)
        self.assertEqual(mashup[0]['inputs'].get('layer0_tex'), 'global_o1')
        self.assertEqual(mashup[0]['uniforms'].get('layer0_active'), 1)

    # points: pointsEmit's diffuseTex is a registered surface param on a points effect.

    @staticmethod
    def _points_emit_init(graph):
        init = [p for p in graph['passes']
                if p.get('func') == 'pointsEmit' and p.get('progName') == 'init']
        if len(init) != 1:
            raise AssertionError(init)
        return init[0]

    def test_points_inline_texture_routes_from_noise(self):
        graph = self._compile(POINTS_INLINE)
        init = self._points_emit_init(graph)
        bound = init['inputs'].get('diffuseTex')
        self.assertEqual(bound, 'node_1_out')
        self.assertEqual(init['inputs'].get('inputTex'), 'node_0_out')
        self.assertIn(bound, graph['textures'])
        producer = self._producer(graph, bound)
        self.assertEqual(producer.get('func'), 'noise', producer)
        self.assertEqual(producer.get('inputs'), {}, producer)
        # The inline layer producer is distinct from the chain's own surface.
        self.assertNotEqual(producer, self._producer(graph, 'node_0_out'))

    def test_points_unset_texture_stays_unset(self):
        graph = self._compile(POINTS_UNSET)
        init = self._points_emit_init(graph)
        self.assertEqual(init['inputs'].get('diffuseTex'), 'none')
        self.assertEqual(init['inputs'].get('inputTex'), 'node_0_out')


if __name__ == '__main__':
    unittest.main()
