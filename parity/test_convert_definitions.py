"""Regression tests for tools/convert-definitions.mjs texture policy, CLI validation, and atomicity."""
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


class TestConvertDefinitionsCli(unittest.TestCase):
    def _make_ref(self, root, include_broken=False):
        ref_root = root / 'ref'
        effects_dir = ref_root / 'shaders' / 'effects'
        good_dir = effects_dir / 'synth' / 'goodEffect'
        good_dir.mkdir(parents=True)
        manifest = {'synth/goodEffect': {'starter': True}}
        (good_dir / 'definition.js').write_text(
            'export default class GoodEffect {\n'
            '  name = "GoodEffect"\n'
            '  namespace = "synth"\n'
            '  func = "goodEffect"\n'
            '  globals = {}\n'
            '  passes = []\n'
            '  textures = {}\n'
            '}\n',
            encoding='utf-8',
        )
        if include_broken:
            broken_dir = effects_dir / 'synth' / 'brokenEffect'
            broken_dir.mkdir(parents=True)
            manifest['synth/brokenEffect'] = {'starter': False}
            (broken_dir / 'definition.js').write_text(
                'throw new Error("synthetic syntax/import failure")\n',
                encoding='utf-8',
            )
        (effects_dir / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        return ref_root

    def test_unknown_flag_exits_nonzero_and_writes_no_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref_root = self._make_ref(root)
            out_dir = root / 'out'
            env = {
                **os.environ,
                'NM_REFERENCE_ROOT': str(ref_root),
                'NM_OUT_DIR': str(out_dir),
            }
            for flag in ('--help', '-h', '--unknown'):
                with self.subTest(flag=flag):
                    res = subprocess.run(
                        ['node', str(CONVERTER), flag],
                        cwd=str(REPO),
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    self.assertNotEqual(res.returncode, 0, f'stderr={res.stderr!r}')
                    self.assertFalse(out_dir.exists(), f'output dir must not be written for {flag}')

    def test_partial_import_failure_exits_nonzero_and_writes_no_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref_root = self._make_ref(root, include_broken=True)
            out_dir = root / 'out'
            env = {
                **os.environ,
                'NM_REFERENCE_ROOT': str(ref_root),
                'NM_OUT_DIR': str(out_dir),
            }
            res = subprocess.run(
                ['node', str(CONVERTER)],
                cwd=str(REPO),
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(res.returncode, 0, f'stderr={res.stderr!r}')
            self.assertIn('brokenEffect', res.stderr)
            self.assertFalse((out_dir / 'synth' / 'goodEffect.json').exists())


if __name__ == '__main__':
    unittest.main()
