"""Pass `clear` flag plumbing (upstream 26a49581).

The reference copies `clear` into the expanded pass (expander.js), emits it in
the normalized graph when present (export-graph normalizePass), validates it as
a boolean (effect-validator), and clears bound colour attachments to transparent
black before the draw on both backends (webgl2.js). The TouchDesigner port
carries the same flag: the effect-pass dict keeps it, the normalized graph emits
it when present, the Pass object reads it, and the deposit render path drops its
prior accumulation when the pass clears (a cleared attachment blends onto
transparent black, not the copy-pass content). A full-coverage TD GLSL TOP pass
cooks its output fresh with no blend backdrop, which is already the cleared
state, so that path needs no operator.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "td"))

from noisemaker.compiler.dsl_compiler import _normalize_pass  # noqa: E402
from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.runtime.render_graph import Pass  # noqa: E402

_REG = EffectRegistry.load_from_directory()


def _pass(**overrides):
    p = {
        'id': 'n_pass_0', 'passType': 'effect', 'namespace': 'synth', 'func': 'solid',
        'progName': 'solid', 'program': 'synth_solid', 'defines': {},
        'inputs': {}, 'outputs': {}, 'uniforms': {}, 'uniformSpecs': {},
        'drawMode': None, 'count': None, 'countMode': None, 'countUniform': None,
        'drawBuffers': None, 'blend': None, 'clear': None, 'repeat': None,
        'conditions': None, 'effectKey': None, 'nodeId': 'n', 'stepIndex': 0,
        'inheritsVolumeSize': False, 'scopedParams': None, 'loopGroupId': 0,
        'loopIterations': 0,
    }
    p.update(overrides)
    return p


class TestPassClear(unittest.TestCase):
    def test_normalize_emits_clear_when_present(self):
        self.assertTrue('clear' not in _normalize_pass(_pass()))
        self.assertEqual(_normalize_pass(_pass(clear=True))['clear'], True)
        # Explicit false is present -> emitted, so "absent vs false" stays distinguishable.
        self.assertEqual(_normalize_pass(_pass(clear=False))['clear'], False)

    def test_pass_from_dict_carries_clear(self):
        self.assertIsNone(Pass.from_dict(_pass()).clear)
        self.assertIs(Pass.from_dict(_pass(clear=True)).clear, True)

    def test_compiled_corpus_passes_gain_no_clear_key(self):
        graph = compile_graph("search synth, mixer, filter, render\nsolid().write(o0)\nrender(o0)", _REG)
        for p in graph['passes']:
            self.assertNotIn('clear', p)


if __name__ == '__main__':
    unittest.main()
