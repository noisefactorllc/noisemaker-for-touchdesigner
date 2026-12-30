"""2.x: an inline starter that forwards XYZ keeps the emitter's particle state.

A solid registered in memory with `outputXyz: inputXyz` re-emits the upstream xyz lane,
so the particle owner is not replaced: the first deposit after
`noise().pointsEmit(stateSize: x64).solid().pointsRender()` still samples the emitter's
`global_xyz_node_1`. An unmodified solid (no outputXyz) replaces the chain surface, so its
deposit falls back to its own `global_xyz_chain_0`. Observed counterexample to
unconditional particle reset.

A declaration that names no resource (blank, whitespace, `none`, a non-string) must leave
the particle cursor alone, so the graph is identical to the undeclared control. A padded
declaration still names its resource: `" inputXyz"` resolves exactly like `"inputXyz"` and
`" global_xyz"` exactly like `"global_xyz"`. Unnormalized padding reaches a following pass
verbatim as `node_<id>_ inputXyz` (observed before the fix), which no pass allocates.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

SOURCE = (
    'search synth, points, render\n'
    'noise().pointsEmit(stateSize: x64).solid().pointsRender().write(o0)\n'
    'render(o0)\n'
)

# A particle pass behind the starter consumes all three cursors, so the ids the
# declarations resolve to are visible in the graph (the sample deposit's xyz/rgba come
# from chain scope whether or not the cursor was set).
PROBE_SOURCE = (
    'search synth, points, render\n'
    'noise().pointsEmit(stateSize: x64).solid().stepProbe().pointsRender().write(o0)\n'
    'render(o0)\n'
)

PROBE_EFFECT = {
    'name': 'StepProbe',
    'namespace': 'points',
    'func': 'stepProbe',
    'starter': False,
    'cooperatingGroups': [{'group': 'particles', 'role': 'reader-writer',
                           'resources': {'global_xyz': 'read-write'}}],
    'globals': {},
    'textures': {},
    'passes': [{'name': 'step', 'program': 'step',
                'inputs': {'xyz': 'inputXyz', 'rgba': 'inputRgba', 'vel': 'inputVel'},
                'outputs': {'fragColor': 'outputTex'}}],
    'shaders': {'step': {'frag': 'void main(){}'}},
}

EMITTER_XYZ = 'global_xyz_node_1'
OWN_XYZ = 'global_xyz_chain_0'


def _graph_with(probe=False, source=None, **declarations):
    """Compile a source with `solid` re-registered carrying the given declarations."""
    registry = EffectRegistry.load_from_directory()
    definition = dict(registry.get_effect('solid').raw)
    definition.update(declarations)
    registry.register(definition)
    if probe:
        registry.register(dict(PROBE_EFFECT))
    if source is None:
        source = PROBE_SOURCE if probe else SOURCE
    return compile_graph(source, registry)


def _probe_inputs(graph):
    return next(p['inputs'] for p in graph['passes'] if p.get('func') == 'stepProbe')


class InlineParticlePassthroughTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = EffectRegistry.load_from_directory()
        definition = dict(base.get_effect('solid').raw)
        definition['outputXyz'] = 'inputXyz'
        cls.reg = EffectRegistry.load_from_directory()
        cls.reg.register(definition)
        cls.passthrough_graph = compile_graph(SOURCE, cls.reg)
        cls.control_graph = compile_graph(SOURCE, base)

    @staticmethod
    def _first_deposit(graph):
        deposits = [p for p in graph['passes']
                    if p.get('func') == 'pointsRender' and 'xyzTex' in p.get('inputs', {})]
        if not deposits:
            raise AssertionError('expected a pointsRender deposit sampling xyz')
        return deposits[0]

    def test_registry_definition_is_the_only_change(self):
        self.assertEqual(self.reg.get_effect('solid').output_xyz, 'inputXyz')
        self.assertIsNone(EffectRegistry.load_from_directory().get_effect('solid').output_xyz)

    def test_first_deposit_keeps_emitter_state(self):
        deposit = self._first_deposit(self.passthrough_graph)
        self.assertEqual(deposit['inputs']['xyzTex'], EMITTER_XYZ)
        self.assertEqual(deposit['uniforms'].get('stateSize'), 64)

    def test_control_deposit_falls_back_to_its_own_scope(self):
        deposit = self._first_deposit(self.control_graph)
        self.assertEqual(deposit['inputs']['xyzTex'], OWN_XYZ)

    def test_passthrough_survives_a_second_inline_starter(self):
        # Forwarding is re-applied per step: two forwarding starters in a row must
        # still leave the cursor on the emitter, not on an intermediate node.
        graph = compile_graph(
            'search synth, points, render\nseed 7\n'
            'noise().pointsEmit(stateSize: x64).solid().solid().pointsRender().write(o0)\n'
            'render(o0)\n', self.reg)
        deposit = self._first_deposit(graph)
        self.assertEqual(deposit['inputs']['xyzTex'], EMITTER_XYZ)
        self.assertEqual(deposit['uniforms'].get('stateSize'), 64)
        self.assertIn(EMITTER_XYZ, graph['textures'])

    def test_passthrough_without_emitter_does_not_invent_a_node_scope(self):
        # No upstream particle owner, so there is nothing to forward: the cursor stays
        # unset and a following particle pass keeps its literal `inputXyz`/`inputVel`/
        # `inputRgba` refs instead of gaining a `node_<id>_` lane. Both the plain and the
        # padded declaration must reach that state; the padded one only does so because
        # the declaration is stripped before it is treated as a cursor target.
        source = ('search synth, points, render\nseed 7\n'
                  'noise().solid().stepProbe().pointsRender().write(o0)\nrender(o0)\n')
        plain = _graph_with(probe=True, source=source, outputXyz='inputXyz')
        for decl in ('inputXyz', ' inputXyz', 'inputXyz ', '\tinputXyz'):
            graph = _graph_with(probe=True, source=source, outputXyz=decl)
            self.assertEqual(graph, plain, repr(decl))
            self.assertEqual(_probe_inputs(graph)['xyz'], 'inputXyz', repr(decl))
            self.assertEqual(_probe_inputs(graph)['vel'], 'inputVel', repr(decl))
            self.assertEqual(_probe_inputs(graph)['rgba'], 'inputRgba', repr(decl))
            sampled = [p['inputs']['xyzTex'] for p in graph['passes']
                       if p.get('func') == 'pointsRender'
                       and 'xyzTex' in p.get('inputs', {})]
            self.assertTrue(sampled)
            for xyz in sampled:
                self.assertFalse(xyz.startswith('node_'), xyz)
                self.assertTrue(xyz.startswith('global_xyz'), xyz)

    def test_no_emitted_lane_id_carries_declaration_padding(self):
        # The declaration is trimmed, so no lane id that reaches a pass may contain the
        # declaration's whitespace. Before the fix a padded declaration leaked through as
        # `node_2_ inputXyz` / `node_2_ global_xyz` / `node_2_` (blank) / `node_2_none`.
        decls = ('', '   ', 'none', 'none ', '\tnone', 'inputXyz', ' inputXyz',
                 'inputXyz ', '\tinputXyz', 'inputXyz  ', 'global_xyz', ' global_xyz',
                 'global_xyz ', '\tglobal_xyz')
        lane_keys = ('xyz', 'vel', 'rgba', 'xyzTex', 'velTex', 'rgbaTex')
        for decl in decls:
            graph = _graph_with(probe=True, outputXyz=decl)
            for p in graph['passes']:
                for key in lane_keys:
                    value = (p.get('inputs') or {}).get(key)
                    if not isinstance(value, str):
                        continue
                    self.assertEqual(value, value.strip(),
                                     (repr(decl), p.get('func'), key, value))

    def test_forwarded_lane_keeps_the_emitter_spec(self):
        # The forwarded id must stay the emitter's declared lane, so the draw inherits its
        # float format and stateSize-driven dims instead of an unspecified fallback.
        xyz = self._first_deposit(self.passthrough_graph)['inputs']['xyzTex']
        spec = self.passthrough_graph['textures'].get(xyz)
        self.assertIsNotNone(spec, xyz)
        self.assertEqual(spec['format'], 'rgba32f')
        self.assertEqual(spec['width']['param'], 'stateSize_node_1')
        self.assertEqual(spec['height']['param'], 'stateSize_node_1')

    def test_every_forwarded_deposit_samples_the_same_lane(self):
        deposits = [p for p in self.passthrough_graph['passes']
                    if p.get('func') == 'pointsRender' and 'xyzTex' in p.get('inputs', {})]
        self.assertEqual(len(deposits), 3)
        self.assertEqual({p['inputs']['xyzTex'] for p in deposits}, {EMITTER_XYZ})
        self.assertEqual({p['uniforms'].get('stateSize') for p in deposits}, {64})

    def test_blank_and_none_match_the_control_graph_exactly(self):
        # A declaration that names no resource must leave no trace in the graph at
        # all: same passes, same texture table, same uniforms as the control. A
        # non-string declaration (the registry reports it as None) is the same case.
        for decl in ('', '   ', '\t\n', 'none', 'none ', ' none', '\tnone', None, 0, True):
            self.assertEqual(_graph_with(outputXyz=decl), self.control_graph, repr(decl))

    def test_blank_declaration_passes_the_lane_refs_through_unchanged(self):
        # With no declaration the starter still replaces the chain surface, so there is
        # no xyz lane to keep — but a following pass must see its own literal
        # `inputXyz`/`inputVel`/`inputRgba` refs, never a `node_<id>_` id.
        for decl in ('', '   ', 'none', None):
            inputs = _probe_inputs(_graph_with(probe=True, outputXyz=decl))
            self.assertEqual(inputs['xyz'], 'inputXyz', repr(decl))
            self.assertEqual(inputs['vel'], 'inputVel', repr(decl))
            self.assertEqual(inputs['rgba'], 'inputRgba', repr(decl))

    def test_padded_declaration_resolves_like_the_unpadded_name(self):
        # A padded declaration names the same resource as the unpadded one, so the whole
        # graph must match — the probe pass included, which is what makes the assertion
        # bite: unstripped padding reaches it as `node_2_ inputXyz` / `node_2_ global_xyz`.
        plain = _graph_with(probe=True, outputXyz='inputXyz')
        self.assertEqual(_probe_inputs(plain)['xyz'], EMITTER_XYZ)
        self.assertEqual(_probe_inputs(plain)['vel'], 'global_vel_node_1')
        self.assertEqual(_probe_inputs(plain)['rgba'], 'global_rgba_node_1')
        for decl in (' inputXyz', 'inputXyz ', ' inputXyz ', '\tinputXyz', 'inputXyz  '):
            graph = _graph_with(probe=True, outputXyz=decl)
            self.assertEqual(graph, plain, repr(decl))
            self.assertEqual(_probe_inputs(graph)['xyz'], EMITTER_XYZ, repr(decl))
        # A padded `global_` name must still reach the chain scope: unmatched padding
        # would fall through to the node-scope branch and mint `node_<id>_ global_xyz`.
        shared = _graph_with(probe=True, outputXyz='global_xyz')
        self.assertEqual(_probe_inputs(shared)['xyz'], OWN_XYZ)
        for decl in (' global_xyz', 'global_xyz ', '\tglobal_xyz', ' global_xyz '):
            graph = _graph_with(probe=True, outputXyz=decl)
            self.assertEqual(graph, shared, repr(decl))
            self.assertEqual(_probe_inputs(graph)['xyz'], OWN_XYZ, repr(decl))

    def test_blank_or_none_vel_and_rgba_keep_the_forwarded_lane(self):
        # vel/rgba declarations are normalized the same way: when xyz forwards, a blank
        # or `none` vel/rgba must not replace the cursor with a `node_<id>_` lane.
        plain = _graph_with(probe=True, outputXyz='inputXyz')
        for key in ('outputVel', 'outputRgba'):
            for decl in ('', '   ', 'none', 'none '):
                graph = _graph_with(probe=True, outputXyz='inputXyz', **{key: decl})
                self.assertEqual(graph, plain, (key, repr(decl)))
                self.assertEqual(_probe_inputs(graph)['vel'], 'global_vel_node_1',
                                 (key, repr(decl)))
                self.assertEqual(_probe_inputs(graph)['rgba'], 'global_rgba_node_1',
                                 (key, repr(decl)))
            padded = _graph_with(probe=True, outputXyz='inputXyz',
                                 **{key: ' input' + key[len('output'):]})
            self.assertEqual(padded, plain, (key, 'padded'))

    def test_passthrough_and_control_differ(self):
        self.assertNotEqual(self._first_deposit(self.passthrough_graph)['inputs'],
                            self._first_deposit(self.control_graph)['inputs'])


if __name__ == '__main__':
    unittest.main()
