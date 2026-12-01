"""Regression tests for tools/convert-definitions.mjs texture policy preservation."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CONVERTER = REPO / 'tools' / 'convert-definitions.mjs'


class TestConvertDefinitionsTextures(unittest.TestCase):
    def test_project_textures_preserves_2d_mipmaps_persistent_and_3d_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref_root = root / 'ref'
            effects_dir = ref_root / 'shaders' / 'effects'
            synth_dir = effects_dir / 'synth' / 'policyProbe'
            synth_dir.mkdir(parents=True)
            (effects_dir / 'manifest.json').write_text(
                json.dumps({'synth/policyProbe': {'starter': True}}),
                encoding='utf-8',
            )
            (synth_dir / 'definition.js').write_text(
                'export default class PolicyProbe {\n'
                '  name = "PolicyProbe"\n'
                '  namespace = "synth"\n'
                '  func = "policyProbe"\n'
                '  globals = {}\n'
                '  passes = []\n'
                '  textures = {\n'
                '    buf: { width: 64, height: 64, mipmaps: true, persistent: true, format: "rgba16f" }\n'
                '  }\n'
                '  textures3d = {\n'
                '    vol: { width: 32, height: 1024, depth: 32, filter: "nearest", format: "rgba16f" }\n'
                '  }\n'
                '}\n',
                encoding='utf-8',
            )
            out_dir = root / 'out'
            env = {
                **os.environ,
                'NM_REFERENCE_ROOT': str(ref_root),
                'NM_OUT_DIR': str(out_dir),
            }
            res = subprocess.run(
                ['node', str(CONVERTER), 'synth/policyProbe'],
                cwd=str(REPO),
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            emitted = json.loads((out_dir / 'synth' / 'policyProbe.json').read_text(encoding='utf-8'))
            self.assertEqual(emitted['textures']['buf'], {
                'width': 64,
                'height': 64,
                'format': 'rgba16f',
                'mipmaps': True,
                'persistent': True,
            })
            self.assertEqual(emitted['textures']['vol'], {
                'width': 32,
                'height': 1024,
                'depth': 32,
                'is3D': True,
                'format': 'rgba16f',
                'filter': 'nearest',
            })


if __name__ == '__main__':
    unittest.main()
