import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "td"))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

_REG = EffectRegistry.load_from_directory()


def build(chain):
    return compile_graph("search synth, mixer, filter, render\n%s\nrender(o0)" % chain, _REG)


def instances(graph, effect_func, state_prefix):
    """One entry per node whose passes touch a texture under state_prefix, asserting every
    pass of an instance uses the same state texture (reference instances())."""
    nodes = {}
    order = []
    for pass_ in graph['passes']:
        if pass_.get('func') != effect_func:
            continue
        node_id = pass_.get('nodeId')
        if node_id not in nodes:
            nodes[node_id] = {'passes': [], 'textures': set(), 'stepIndex': pass_.get('stepIndex')}
            order.append(node_id)
        node = nodes[node_id]
        node['passes'].append(pass_)
        for texture in list(pass_.get('inputs', {}).values()) + list(pass_.get('outputs', {}).values()):
            if isinstance(texture, str) and texture.startswith(state_prefix):
                node['textures'].add(texture)
    result = []
    for node_id in order:
        node = nodes[node_id]
        assert node['textures'], 'instance must touch %s*' % state_prefix
        assert len(node['textures']) == 1, 'all passes in an instance must use the same state'
        node['texture'] = next(iter(node['textures']))
        result.append(node)
    return result


def state_width_param(graph, texture):
    return graph['textures'][texture]['width'].get('screenDivide')


class StatefulInstancesTest(unittest.TestCase):
    def _assert_independent_rd_instances(self, chain, zooms):
        graph = build(chain + '.write(o0)')
        nodes = instances(graph, 'reactionDiffusion', 'global_rd_state')
        self.assertEqual(len(nodes), 2)
        self.assertNotEqual(nodes[0]['texture'], nodes[1]['texture'],
                            'state textures must be distinct')
        for index, node in enumerate(nodes):
            sizing_param = state_width_param(graph, node['texture'])
            for pass_ in node['passes']:
                self.assertEqual((pass_.get('scopedParams') or {}).get('zoom'), sizing_param)
                self.assertEqual(pass_['uniforms'][sizing_param], zooms[index])
        # The zooms must own independent parameters: renaming one must not move the other.
        self.assertNotEqual(state_width_param(graph, nodes[0]['texture']),
                            state_width_param(graph, nodes[1]['texture']),
                            'size parameters must be distinct')
        return graph, nodes

    def test_repeated_reaction_diffusion_instances_independent(self):
        self._assert_independent_rd_instances(
            'reactionDiffusion(zoom: x4).blendMode(tex: reactionDiffusion(zoom: x16))',
            [4, 16])

    def test_repeated_reaction_diffusion_instances_with_middleware(self):
        self._assert_independent_rd_instances(
            'perlin().blendMode(tex: reactionDiffusion(zoom: x4))'
            '.blendMode(tex: reactionDiffusion(zoom: x16))',
            [4, 16])

    def test_repeated_state_preserves_each_explicit_or_default_zoom(self):
        graph = build('reactionDiffusion(zoom: x4).blendMode(tex: reactionDiffusion())'
                      '.blendMode(tex: reactionDiffusion(zoom: x16)).write(o0)')
        nodes = instances(graph, 'reactionDiffusion', 'global_rd_state')
        self.assertEqual(len({node['texture'] for node in nodes}), 3)
        for index, (node, zoom) in enumerate(zip(nodes, [4, 8, 16])):
            sizing_param = state_width_param(graph, node['texture'])
            self.assertEqual([node['passes'][0]['uniforms'][sizing_param]], [zoom],
                             'instance %d must keep its own zoom' % index)

    def test_different_stateful_effects_size_from_their_own_zoom(self):
        for chain in ('reactionDiffusion(zoom: x4).blendMode(tex: cellularAutomata(zoom: x16)).write(o0)',
                      'perlin().blendMode(tex: reactionDiffusion(zoom: x4))'
                      '.blendMode(tex: cellularAutomata(zoom: x16)).write(o0)'):
            graph = build(chain)
            rd, = instances(graph, 'reactionDiffusion', 'global_rd_state')
            ca, = instances(graph, 'cellularAutomata', 'global_ca_state')
            self.assertEqual(rd['texture'], 'global_rd_state_chain_0')
            self.assertEqual(ca['texture'], 'global_ca_state_chain_0')
            rd_param = state_width_param(graph, rd['texture'])
            ca_param = state_width_param(graph, ca['texture'])
            self.assertNotEqual(rd_param, ca_param, 'size parameters must be distinct')
            self.assertEqual(graph['textures'][rd['texture']]['width'].get('screenDivide'), rd_param)
            self.assertEqual(graph['textures'][ca['texture']]['width'].get('screenDivide'), ca_param)

    def test_repeated_watercolor_instances_ping_pong_independently(self):
        graph = build('perlin().watercolor().watercolor().write(o0)')
        nodes = instances(graph, 'watercolor', 'global_wc_state')
        self.assertEqual(len(nodes), 2)
        self.assertNotEqual(nodes[0]['texture'], nodes[1]['texture'],
                            'state textures must be distinct')
        self.assertEqual(nodes[0]['texture'], 'global_wc_state_chain_0')
        self.assertEqual(nodes[1]['texture'], 'global_wc_state_chain_0_node_2')

    def test_three_watercolor_instances_stay_distinct_and_declared(self):
        """The chain-scoped legacy name belongs to the first instance only; every
        later instance gets a node-scoped suffix and a declared texture (no aliasing)."""
        graph = build('perlin().watercolor().watercolor().watercolor().write(o0)')
        nodes = instances(graph, 'watercolor', 'global_wc_state')
        self.assertEqual(['global_wc_state_chain_0',
                          'global_wc_state_chain_0_node_2',
                          'global_wc_state_chain_0_node_3'],
                         [node['texture'] for node in nodes])
        for node in nodes:
            self.assertIn(node['texture'], graph['textures'])
            # Watercolor state mirrors the input size; three instances must not
            # collapse onto one declaration.
            self.assertEqual('input', graph['textures'][node['texture']]['width'])

    def test_loop_begin_and_loop_end_retain_their_shared_accumulator(self):
        for chain in ('perlin().loopBegin().loopEnd().write(o0)',
                      'perlin().loopBegin().loopEnd().loopBegin().loopEnd().write(o0)'):
            graph = build(chain)
            for pass_ in graph['passes']:
                if pass_.get('effectKey') == 'loopBegin':
                    self.assertEqual(pass_['inputs'].get('accumTex'), 'global_accum_chain_0')
                if pass_.get('effectKey') == 'loopEnd':
                    frag_color = pass_['outputs'].get('fragColor', '')
                    if frag_color.startswith('global_'):
                        self.assertEqual(frag_color, 'global_accum_chain_0')

    def test_mesh_loader_and_mesh_render_retain_their_shared_mesh_buffers(self):
        graph = build('meshLoader().meshRender().meshRender().write(o0)')
        loader = next(p for p in graph['passes'] if p.get('func') == 'meshLoader')
        renderers = [p for p in graph['passes']
                     if p.get('func') == 'meshRender' and 'meshPositions' in p['inputs']]
        self.assertEqual(len(renderers), 2)
        self.assertEqual(loader['inputs']['positionsTex'], 'global_mesh0_positions_chain_0')
        self.assertEqual(loader['inputs']['normalsTex'], 'global_mesh0_normals_chain_0')
        for renderer in renderers:
            self.assertEqual(renderer['inputs']['meshPositions'], loader['inputs']['positionsTex'])
            self.assertEqual(renderer['inputs']['meshNormals'], loader['inputs']['normalsTex'])

    def test_repeated_mesh_renderers_keep_external_buffers_across_chains(self):
        graph = compile_graph(
            "search synth, render\nmeshLoader().write(o0)\nread(o0).meshRender().meshRender().write(o1)\nrender(o0)",
            _REG)
        renderers = [p for p in graph['passes']
                     if p.get('func') == 'meshRender' and 'meshPositions' in p['inputs']]
        self.assertEqual(len(renderers), 2)
        for renderer in renderers:
            self.assertEqual(renderer['inputs']['meshPositions'], 'global_mesh0_positions_chain_1')
            self.assertEqual(renderer['inputs']['meshNormals'], 'global_mesh0_normals_chain_1')

    def test_labelled_instance_state_is_keyed_by_identity_not_chain(self):
        """An `_id:`-labelled stateful instance keys its state on the element identity.

        The same effect compiled twice in one chain, one labelled and one bare, must not
        share state textures or sizing params; the labelled one names them after its
        identity (`id_<id>@<op>`), the bare one keeps the chain-scoped legacy name.
        """
        graph = build('reactionDiffusion(_id: "rdA", zoom: x4)'
                      '.blendMode(tex: reactionDiffusion(zoom: x16)).write(o0)')
        labelled, bare = instances(graph, 'reactionDiffusion', 'global_rd_state')
        self.assertEqual(labelled['texture'], 'global_rd_state_id_rdA@synth.reactionDiffusion')
        self.assertEqual(bare['texture'], 'global_rd_state_chain_0')
        self.assertEqual(graph['elementKeys']['rdA']['key'], 'id_rdA@synth.reactionDiffusion')
        self.assertEqual(state_width_param(graph, labelled['texture']),
                         'zoom_id_rdA@synth.reactionDiffusion')
        self.assertEqual(state_width_param(graph, bare['texture']), 'zoom_chain_0')
        self.assertEqual(labelled['passes'][0]['uniforms']['zoom_id_rdA@synth.reactionDiffusion'], 4)
        self.assertEqual(bare['passes'][0]['uniforms']['zoom_chain_0'], 16)

    def test_duplicate_element_id_does_not_share_the_first_instances_state(self):
        """A repeated `_id:` is rejected (S010) and must not alias the live instance.

        Only the first element keeps the identity key; the duplicate falls back to its
        node/chain state, so the two reaction-diffusion buffers stay separate.
        """
        graph = build('reactionDiffusion(_id: "dup", zoom: x4)'
                      '.blendMode(tex: reactionDiffusion(_id: "dup", zoom: x16)).write(o0)')
        nodes = instances(graph, 'reactionDiffusion', 'global_rd_state')
        self.assertEqual(len(nodes), 2)
        self.assertEqual(nodes[0]['texture'], 'global_rd_state_id_dup@synth.reactionDiffusion')
        self.assertNotEqual(nodes[1]['texture'], nodes[0]['texture'])
        self.assertEqual(nodes[1]['texture'], 'global_rd_state_chain_0')
        self.assertEqual(graph['elementKeys']['dup']['key'], 'id_dup@synth.reactionDiffusion')

    def test_duplicate_element_id_across_chains_falls_back_to_chain_state(self):
        """A second `_id:` in a later chain must not raise the holder's key to chain scope.

        The first holder keeps `id_<id>@<op>`; the later duplicate drops the identity and
        sizes its own `chain_1` buffer, so neither instance can write the other's state.
        """
        graph = compile_graph(
            "search synth, mixer, filter, render\n"
            "reactionDiffusion(_id: \"shared\", zoom: x4).write(o0)\n"
            "read(o0).reactionDiffusion(_id: \"shared\", zoom: x16).write(o1)\n"
            "render(o0)", _REG)
        nodes = instances(graph, 'reactionDiffusion', 'global_rd_state')
        self.assertEqual(len(nodes), 2)
        self.assertEqual(nodes[0]['texture'], 'global_rd_state_id_shared@synth.reactionDiffusion')
        self.assertEqual(nodes[1]['texture'], 'global_rd_state_chain_1')
        self.assertEqual(state_width_param(graph, nodes[0]['texture']),
                         'zoom_id_shared@synth.reactionDiffusion')
        self.assertEqual(state_width_param(graph, nodes[1]['texture']), 'zoom_chain_1')
        # Only the holder is recorded under the identity; the duplicate is not keyed at all.
        self.assertEqual({k: v['key'] for k, v in graph['elementKeys'].items()},
                         {'shared': 'id_shared@synth.reactionDiffusion'})
        self.assertEqual([t for t in graph['allocations'] if t.startswith('global_')], [])

    def test_part_scoped_ids_keep_each_use_separate(self):
        """One part instantiated twice gives each use its own scoped state texture."""
        graph = compile_graph(
            "search synth, filter, mixer, render\n"
            "part p {.reactionDiffusion(_id: \"rd\", zoom: x4)}\n"
            "noise().use(p, _id: \"one\").write(o0)\n"
            "noise().use(p, _id: \"two\").write(o1)\nrender(o0)", _REG)
        nodes = instances(graph, 'reactionDiffusion', 'global_rd_state')
        self.assertEqual([node['texture'] for node in nodes],
                         ['global_rd_state_id_one/rd@synth.reactionDiffusion',
                          'global_rd_state_id_two/rd@synth.reactionDiffusion'])
        self.assertEqual(graph['elementKeys']['one/rd']['key'],
                         'id_one/rd@synth.reactionDiffusion')
        self.assertEqual(graph['elementKeys']['two/rd']['key'],
                         'id_two/rd@synth.reactionDiffusion')
        params = [state_width_param(graph, node['texture']) for node in nodes]
        self.assertNotEqual(params[0], params[1])

    def test_cross_effect_duplicate_id_does_not_share_state_with_the_holder(self):
        """S010 is a warning: the duplicate effect sizes its own state, not the holder's."""
        graph = build('reactionDiffusion(_id: "k", zoom: x4)'
                      '.blendMode(blendTex: cellularAutomata(_id: "k", zoom: x16)).write(o0)')
        rd, = instances(graph, 'reactionDiffusion', 'global_rd_state')
        ca, = instances(graph, 'cellularAutomata', 'global_ca_state')
        self.assertEqual(rd['texture'], 'global_rd_state_id_k@synth.reactionDiffusion')
        self.assertEqual(ca['texture'], 'global_ca_state_chain_0')
        self.assertEqual(state_width_param(graph, rd['texture']),
                         'zoom_id_k@synth.reactionDiffusion')
        self.assertEqual(state_width_param(graph, ca['texture']), 'zoom_chain_0')
        self.assertEqual(rd['passes'][0]['uniforms']['zoom_id_k@synth.reactionDiffusion'], 4)
        self.assertEqual(ca['passes'][0]['uniforms']['zoom_chain_0'], 16)

    def test_labelled_instance_state_does_not_move_with_chain_order(self):
        """A named instance keeps its state texture when it is written on a later chain."""
        first = build('reactionDiffusion(_id: "keep", zoom: x4).write(o0)')
        second = compile_graph("search synth, filter, render\nnoise().write(o0)\n"
                               "read(o0).reactionDiffusion(_id: \"keep\", zoom: x4).write(o1)\n"
                               "render(o0)", _REG)
        for graph in (first, second):
            node, = instances(graph, 'reactionDiffusion', 'global_rd_state')
            self.assertEqual(node['texture'], 'global_rd_state_id_keep@synth.reactionDiffusion')
            self.assertEqual(state_width_param(graph, node['texture']),
                             'zoom_id_keep@synth.reactionDiffusion')
            self.assertEqual(
                [t for t in graph['allocations'] if t.startswith('global_')], [],
                'state globals are never pooled into physical slots')

    def test_single_instances_retain_their_existing_texture_ids(self):
        graph = compile_graph(
            "search synth, filter, render\nperlin().write(o0)\n"
            "reactionDiffusion(zoom: x4).watercolor().write(o1)\nrender(o0)",
            _REG)
        rd, = instances(graph, 'reactionDiffusion', 'global_rd_state')
        wc, = instances(graph, 'watercolor', 'global_wc_state')
        self.assertEqual(rd['texture'], 'global_rd_state_chain_1')
        self.assertEqual(wc['texture'], 'global_wc_state_chain_1')
        self.assertIn('global_rd_state_chain_1', graph['textures'])
        self.assertIn('global_wc_state_chain_1', graph['textures'])


if __name__ == '__main__':
    unittest.main()
