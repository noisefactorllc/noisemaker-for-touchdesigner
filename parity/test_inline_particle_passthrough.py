"""2.x: an inline starter that forwards XYZ keeps the emitter's particle state.

A solid registered in memory with `outputXyz: inputXyz` re-emits the upstream xyz lane,
so the particle owner is not replaced: the first deposit after
`noise().pointsEmit(stateSize: x64).solid().pointsRender()` still samples the emitter's
`global_xyz_node_1`. An unmodified solid (no outputXyz) replaces the chain surface, so its
deposit falls back to its own `global_xyz_chain_0`. Observed counterexample to
unconditional particle reset.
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

EMITTER_XYZ = 'global_xyz_node_1'
OWN_XYZ = 'global_xyz_chain_0'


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

    def test_passthrough_and_control_differ(self):
        self.assertNotEqual(self._first_deposit(self.passthrough_graph)['inputs'],
                            self._first_deposit(self.control_graph)['inputs'])


if __name__ == '__main__':
    unittest.main()
