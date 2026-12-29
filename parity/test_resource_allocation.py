#!/usr/bin/env python3
"""allocate_resources releases a texture read under two names in one pass once.

Ported from reference `shaders/tests/test_resource_pooling.js` (upstream 8e583593). lighting
reads the same texture as inputTex and heightMap; releasing it once per name put its slot on the
free list twice, so two textures live at the same time were both given that slot.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "td"))

from noisemaker.compiler.graph.resources import allocate_resources  # noqa: E402


class AllocateResourcesTests(unittest.TestCase):
    def test_write_only_slots_and_pipeline_aliases(self):
        allocations = allocate_resources([
            {'outputs': {'color': 'node_1_out', 'unused': 'scratch'}},
            {'outputs': {'color': 'node_2_tmp'}, 'storageTextures': {'a': 'storage'}},
            {'nodeId': 'node_2', 'stateId': 'id_x', 'inputs': {'color': 'id_x_inputTex'},
             'outputs': {'color': 'node_2_out'}},
            {'inputs': {'storage': 'storage'}, 'outputs': {'color': 'node_3_out'}},
        ])
        # reference/04 §1.2 Step 2 / canonical resources.js:230-245 release every last use,
        # outputs included: `scratch` is written once and never read, so its writing pass is
        # its last use and `node_2_tmp` (next pass) reuses that slot.
        self.assertEqual(allocations['node_2_tmp'], allocations['scratch'])
        self.assertNotEqual(allocations['node_2_out'], allocations['node_1_out'])
        self.assertNotEqual(allocations['node_3_out'], allocations['storage'])
        # `node_2_out` (pass 2) then also reuses that slot, released in the same pass.
        self.assertEqual(allocations['node_2_out'], allocations['scratch'])
        # Reuse also comes from a released read: pass 3 reads `storage` (its last use) and
        # pass 3 writes `node_3_out`, which takes the slot `node_1_out` released at its last
        # read in pass 2.
        self.assertEqual(allocations['node_3_out'], allocations['node_1_out'])

    def test_a_texture_read_under_two_names_in_one_pass_is_released_once(self):
        allocations = allocate_resources([
            {"outputs": {"out": "A"}},
            {"inputs": {"inputTex": "A", "heightMap": "A"}, "outputs": {"out": "B"}},
            {"inputs": {"inputTex": "B"}, "outputs": {"out": "C"}},
            {"inputs": {"inputTex": "B"}, "outputs": {"out": "D"}},
            {"inputs": {"a": "C", "b": "D"}, "outputs": {"out": "E"}},
        ])
        self.assertEqual(allocations["C"], allocations["A"], "C reuses the slot A released")
        self.assertNotEqual(allocations["D"], allocations["C"],
                            "C and D are live together and must not share a slot")


if __name__ == "__main__":
    unittest.main()
