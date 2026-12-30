"""Regression tests for tools/convert-definitions.mjs texture policy, CLI validation, and atomicity."""
import contextlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CONVERTER = REPO / 'tools' / 'convert-definitions.mjs'
SHADER_CONVERTER = REPO / 'tools' / 'convert-shaders.mjs'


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

    def test_project_pass_preserves_viewport_and_compute_fields_and_omits_absent_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref_root = root / 'ref'
            effects_dir = ref_root / 'shaders' / 'effects'
            synth_dir = effects_dir / 'synth' / 'computeProbe'
            synth_dir.mkdir(parents=True)
            (effects_dir / 'manifest.json').write_text(
                json.dumps({'synth/computeProbe': {'starter': True}}),
                encoding='utf-8',
            )
            (synth_dir / 'definition.js').write_text(
                'export default class ComputeProbe {\n'
                '  name = "ComputeProbe"\n'
                '  namespace = "synth"\n'
                '  func = "computeProbe"\n'
                '  globals = {}\n'
                '  passes = [\n'
                '    {\n'
                '      name: "compute",\n'
                '      program: "p",\n'
                '      type: "compute",\n'
                '      inputs: {},\n'
                '      viewport: { x: 0, y: 0, w: "50%", h: "50%" },\n'
                '      workgroups: [8, 8, 1],\n'
                '      storageBuffers: { buf: { binding: 0 } },\n'
                '      storageTextures: { vol: "volTex" }\n'
                '    }\n'
                '  ]\n'
                '  textures = {}\n'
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
                ['node', str(CONVERTER), 'synth/computeProbe'],
                cwd=str(REPO),
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            emitted = json.loads((out_dir / 'synth' / 'computeProbe.json').read_text(encoding='utf-8'))
            self.assertEqual(len(emitted['passes']), 1)
            p = emitted['passes'][0]
            self.assertNotIn('outputs', p)
            self.assertEqual(p['viewport'], {'x': 0, 'y': 0, 'w': '50%', 'h': '50%'})
            self.assertEqual(p['workgroups'], [8, 8, 1])
            self.assertEqual(p['storageBuffers'], {'buf': {'binding': 0}})
            self.assertEqual(p['storageTextures'], {'vol': 'volTex'})

    def test_validation_failure_exits_nonzero_and_writes_no_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref_root = root / 'ref'
            effects_dir = ref_root / 'shaders' / 'effects'
            runtime_dir = ref_root / 'shaders' / 'src' / 'runtime'
            runtime_dir.mkdir(parents=True)
            (runtime_dir / 'effect-validator.js').write_text(
                'export function validateEffectDefinition (def) {\n'
                '  const errors = []\n'
                '  if (!Array.isArray(def.passes) || def.passes.length === 0) {\n'
                '    errors.push("passes must be a non-empty array")\n'
                '  }\n'
                '  for (const [k, spec] of Object.entries(def.globals || {})) {\n'
                '    if (spec.type === "nope") errors.push(`globals.${k}: unknown type nope`)\n'
                '  }\n'
                '  return errors\n'
                '}\n',
                encoding='utf-8',
            )
            good_dir = effects_dir / 'synth' / 'aaaGood'
            bad_dir = effects_dir / 'synth' / 'zzzBad'
            good_dir.mkdir(parents=True)
            bad_dir.mkdir(parents=True)
            (good_dir / 'definition.js').write_text(
                'export default class AaaGood {\n'
                '  name = "AaaGood"\n'
                '  namespace = "synth"\n'
                '  func = "aaaGood"\n'
                '  globals = {}\n'
                '  passes = [{ name: "main", program: "main", inputs: {}, outputs: { fragColor: "outputTex" } }]\n'
                '}\n',
                encoding='utf-8',
            )
            (bad_dir / 'definition.js').write_text(
                'export default class ZzzBad {\n'
                '  name = "ZzzBad"\n'
                '  namespace = "synth"\n'
                '  func = "zzzBad"\n'
                '  globals = { bad: { type: "nope", default: 0 } }\n'
                '  passes = []\n'
                '}\n',
                encoding='utf-8',
            )
            (effects_dir / 'manifest.json').write_text(
                json.dumps({'synth/aaaGood': {'starter': True}, 'synth/zzzBad': {'starter': True}}),
                encoding='utf-8',
            )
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
            self.assertIn('zzzBad', res.stderr)
            self.assertIn('validation failure', res.stderr)
            self.assertFalse(out_dir.exists(), 'no files may be written on validation failure')

    def test_convert_shaders_unknown_flags_and_extra_args_exit_nonzero_without_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref_root = self._make_ref(root)
            glsl_dir = ref_root / 'shaders' / 'effects' / 'synth' / 'goodEffect' / 'glsl'
            glsl_dir.mkdir(parents=True)
            (glsl_dir / 'goodEffect.glsl').write_text(
                '#version 300 es\nprecision highp float;\nout vec4 fragColor;\nvoid main(){ fragColor = vec4(1.0); }\n',
                encoding='utf-8',
            )
            out_dir = root / 'out'
            env = {
                **os.environ,
                'NM_REFERENCE_ROOT': str(ref_root),
                'NM_OUT_DIR': str(out_dir),
            }
            for argv in (['--help'], ['-h'], ['--unknown'], ['synth/a', 'synth/b']):
                with self.subTest(argv=argv):
                    res = subprocess.run(
                        ['node', str(SHADER_CONVERTER), *argv],
                        cwd=str(REPO),
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(res.returncode, 2, f'stderr={res.stderr!r}')
                    self.assertFalse(out_dir.exists(), f'output dir must not be written for {argv}')


class TestConvertDefinitionsPortableEnvelope(unittest.TestCase):
    """A portable-effect envelope the tool cannot honour must abort the run.

    assertSupportedPortableEnvelope rejects an unknown format or version before
    any projection; the contract is fail-closed: exit 1 and nothing written.
    """

    @contextlib.contextmanager
    def _run_with(self, envelope):
        """Run the converter on one probe effect. Yields inside the scratch
        directory, so `out_dir` is still on disk when the caller inspects it:
        returning after the block exits would make `assertFalse(out_dir.exists())`
        pass no matter what the tool wrote.

        Usage: `with self._run_with(env) as (res, out_dir): ...`
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref_root = root / 'ref'
            effects_dir = ref_root / 'shaders' / 'effects'
            probe_dir = effects_dir / 'synth' / 'envelopeProbe'
            probe_dir.mkdir(parents=True)
            (effects_dir / 'manifest.json').write_text(
                json.dumps({'synth/envelopeProbe': {'starter': False}}),
                encoding='utf-8',
            )
            (probe_dir / 'definition.json').write_text(
                json.dumps({'name': 'EnvelopeProbe', 'namespace': 'synth',
                            'func': 'envelopeProbe', 'globals': {}, 'passes': [],
                            **envelope}),
                encoding='utf-8',
            )
            out_dir = root / 'out'
            env = {
                **os.environ,
                'NM_REFERENCE_ROOT': str(ref_root),
                'NM_OUT_DIR': str(out_dir),
            }
            res = subprocess.run(
                ['node', str(CONVERTER), 'synth/envelopeProbe'],
                cwd=str(REPO), env=env, capture_output=True, text=True,
            )
            yield res, out_dir

    def test_unsupported_format_fails_closed(self):
        with self._run_with(
                {'format': 'noisemaker-portable-effect-v3', 'version': 2}) as (res, out_dir):
            self.assertEqual(res.returncode, 1, res.stderr)
            self.assertIn('unsupported portable effect format', res.stderr)
            self.assertIn('definition.json', res.stderr)
            self.assertFalse(out_dir.exists())

    def test_unsupported_version_fails_closed(self):
        with self._run_with(
                {'format': 'noisemaker-portable-effect', 'version': 3}) as (res, out_dir):
            self.assertEqual(res.returncode, 1, res.stderr)
            self.assertIn('unsupported portable effect version', res.stderr)
            self.assertFalse(out_dir.exists())

    def test_non_integer_version_fails_closed(self):
        # A quoted "2" is not Number.isInteger, so it must be rejected too.
        with self._run_with(
                {'format': 'noisemaker-portable-effect', 'version': '2'}) as (res, out_dir):
            self.assertEqual(res.returncode, 1, res.stderr)
            self.assertIn('unsupported portable effect version', res.stderr)
            self.assertFalse(out_dir.exists())

    def test_supported_v2_envelope_is_projected_without_envelope_keys(self):
        # The guard must not over-reject: a supported envelope still converts,
        # and its own `format`/`version` keys stay out of the emitted JSON.
        with self._run_with(
                {'format': 'noisemaker-portable-effect', 'version': 2}) as (res, out_dir):
            self.assertEqual(res.returncode, 0, res.stderr)
            emitted = json.loads((out_dir / 'synth' / 'envelopeProbe.json').read_text(encoding='utf-8'))
            self.assertEqual(emitted['func'], 'envelopeProbe')
            self.assertNotIn('format', emitted)
            self.assertNotIn('version', emitted)

    def test_json_definition_without_envelope_is_accepted(self):
        # `format` is optional; a plain definition.json with no envelope (the
        # pre-portable shape) must keep converting rather than trip the guard.
        with self._run_with({}) as (res, out_dir):
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue((out_dir / 'synth' / 'envelopeProbe.json').is_file())

    def test_unsupported_envelope_reports_the_offending_file(self):
        # The diagnostic must locate the file: an envelope error inside a
        # definition.js names that path, not just the effect.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref_root = root / 'ref'
            effects_dir = ref_root / 'shaders' / 'effects'
            probe_dir = effects_dir / 'synth' / 'jsEnvelopeProbe'
            probe_dir.mkdir(parents=True)
            (effects_dir / 'manifest.json').write_text(
                json.dumps({'synth/jsEnvelopeProbe': {'starter': False}}),
                encoding='utf-8',
            )
            def_path = probe_dir / 'definition.js'
            def_path.write_text(
                'export default class JsEnvelopeProbe {\n'
                '  name = "JsEnvelopeProbe"\n'
                '  namespace = "synth"\n'
                '  func = "jsEnvelopeProbe"\n'
                '  format = "noisemaker-portable-effect"\n'
                '  version = 1\n'
                '  globals = {}\n'
                '  passes = []\n'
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
                ['node', str(CONVERTER), 'synth/jsEnvelopeProbe'],
                cwd=str(REPO), env=env, capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 1, res.stderr)
            self.assertIn('unsupported portable effect version', res.stderr)
            self.assertIn(str(def_path), res.stderr)
            self.assertFalse(out_dir.exists())


if __name__ == '__main__':
    unittest.main()
