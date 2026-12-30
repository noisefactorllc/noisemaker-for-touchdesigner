import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

class RegularGateEnvironmentTests(unittest.TestCase):
    def run_environment(self, mode):
        source = (REPO / 'scripts/test').read_text()
        block = source.split('echo "== python environment', 1)[1]
        block = block[block.index('\n') + 1:block.index('VPY="$VENV/bin/python"')]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script = r'''set -euo pipefail
VENV="$ROOT/venv"; LOGS="$ROOT/logs"; NUMPY_VERSION=2.4.6; PYTHON=mock_python
mkdir -p "$LOGS"
fail() { echo "$*" >&2; exit 1; }
mock_python() {
  [[ "$1 $2" == '-m venv' ]] || return 91
  [[ " $* " == *' --copies '* ]] || return 92
  [[ -d "$VENV/lib64" && ! -L "$VENV/lib64" ]] || return 93
  printf '%s\n' "$*" >> "$ROOT/calls"
  if [[ "$MODE" == unavailable ]]; then return 94; fi
  if [[ "$MODE" == fallback && " $* " != *' --without-pip '* ]]; then return 95; fi
  mkdir -p "$VENV/bin"
  printf '#!/bin/sh\nexit 0\n' > "$VENV/bin/python"
  chmod +x "$VENV/bin/python"
}
uv() {
  printf '%s\n' "$*" >> "$ROOT/uv-calls"
  [[ "$1 $2" == 'pip install' ]] || return 96
  [[ " $* " == *' --link-mode copy '* ]] || return 97
  [[ -f "$VENV/bin/python" && ! -L "$VENV/bin/python" ]] || return 98
}
'''+block
            result = subprocess.run(['bash', '-c', script], env={**os.environ, 'ROOT':str(root), 'MODE':mode}, capture_output=True, text=True)
            calls = (root/'calls').read_text() if (root/'calls').exists() else ''
            uv_calls = (root/'uv-calls').read_text() if (root/'uv-calls').exists() else ''
            self.assertFalse(any(p.is_symlink() for p in root.rglob('*')))
            return result, calls, uv_calls

    def test_primary_uses_regular_copies(self):
        result, calls, uv_calls = self.run_environment('primary')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--copies', calls)
        self.assertNotIn('--without-pip', calls)
        self.assertEqual(uv_calls, '')

    def test_fallback_copies_before_uv_installs(self):
        result, calls, uv_calls = self.run_environment('fallback')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--without-pip', calls)
        self.assertEqual(len(calls.splitlines()), 2)
        self.assertIn('pip install', uv_calls)
        self.assertIn('--link-mode copy', uv_calls)
        self.assertNotIn('venv', uv_calls.split(' --python')[0])

    def test_absent_venv_module_fails_without_uv_environment(self):
        result, calls, uv_calls = self.run_environment('unavailable')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(uv_calls, '')
        self.assertIn('regular', result.stderr)

    def test_unit_phase_isolates_authority_without_changing_parent(self):
        source = (REPO / 'scripts/test').read_text()
        launch = next(line for line in source.splitlines() if '"$VPY" - <<' in line)
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / 'python'
            executable.write_text('#!/bin/sh\n'
                                  'test -z "${NM_REFERENCE_SHA+x}" && '
                                  'test -z "${NM_REFERENCE_OBJECT_STORE+x}"\n')
            executable.chmod(0o755)
            script = ('set -e\n' + launch + '\nignored\nPY\n'
                      'test "$NM_REFERENCE_SHA" = requested\n'
                      'test "$NM_REFERENCE_OBJECT_STORE" = objects\n')
            result = subprocess.run(['bash', '-c', script], capture_output=True, text=True,
                                    env={**os.environ, 'VPY': str(executable),
                                         'NM_REFERENCE_SHA': 'requested',
                                         'NM_REFERENCE_OBJECT_STORE': 'objects'})
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_reference_checkout_disables_links(self):
        source = (REPO / 'scripts/test').read_text()
        self.assertIn('git -C "$REF" -c core.symlinks=false -c advice.detachedHead=false checkout', source)

    def _run_unit_phase_block(self, extra_env):
        source = (REPO / 'scripts/test').read_text()
        start = source.index('"$VPY" - <<\'PY\'\n') + len('"$VPY" - <<\'PY\'\n')
        end = source.index('\nPY\n', start)
        code = source[start:end]
        env = {k: v for k, v in os.environ.items()
               if k not in ('NM_SHARD_INDEX', 'NM_SHARD_COUNT', 'NM_CHANGED_FILES')}
        env.update(extra_env)
        return subprocess.run(
            [sys.executable, '-c', code],
            cwd=str(REPO),
            env=env,
            capture_output=True,
            text=True,
        )

    def test_gate_shard_arithmetic_does_not_read_leading_zero_as_octal(self):
        source = (REPO / 'scripts/test').read_text()
        start = source.index('ALL_GATES=(check_lex')
        end = source.index('gate_label() {')
        block = source[start:end]
        # gate_label() and run_gate sit outside this slice, so the selected gates have to be
        # printed here: an empty selection must fail the assertion instead of passing it.
        script = ('set -euo pipefail\nGATES_SKIPPED=0\n' + block
                  + 'printf "GATE_RUN=%s\\n" "${GATE_RUN[*]:-}"\n')
        cases = (
            ({}, 'check_lex check_parse check_validate check_graph'),
            ({'NM_SHARD_INDEX': '0', 'NM_SHARD_COUNT': '08'}, 'check_lex'),
            ({'NM_SHARD_INDEX': '00', 'NM_SHARD_COUNT': '08'}, 'check_lex'),
            ({'NM_SHARD_INDEX': '01', 'NM_SHARD_COUNT': '08'}, 'check_parse'),
            ({'NM_SHARD_INDEX': '0', 'NM_SHARD_COUNT': '010'}, 'check_lex'),
            ({'NM_SHARD_INDEX': '1', 'NM_SHARD_COUNT': '8'}, 'check_parse'),
            ({'NM_SHARD_INDEX': '3', 'NM_SHARD_COUNT': '4'}, 'check_graph'),
        )
        for shard_env, expected in cases:
            with self.subTest(shard_env=shard_env):
                env = {k: v for k, v in os.environ.items()
                       if k not in ('NM_SHARD_INDEX', 'NM_SHARD_COUNT')}
                env.update(shard_env)
                res = subprocess.run(['bash', '-c', script], capture_output=True, text=True,
                                     env=env)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stderr, '')
                self.assertEqual(res.stdout.strip(), 'GATE_RUN=' + expected)

    def test_single_shard_env_var_exits_2_without_traceback(self):
        target = 'parity/test_changed_files_' + 'filter.py'
        for partial in ({'NM_SHARD_INDEX': '0'}, {'NM_SHARD_COUNT': '2'}):
            with self.subTest(partial=partial):
                res = self._run_unit_phase_block({
                    'NM_CHANGED_FILES': target,
                    **partial,
                })
                self.assertEqual(res.returncode, 2, f'stdout={res.stdout!r} stderr={res.stderr!r}')
                self.assertIn('shard: NM_SHARD_INDEX and NM_SHARD_COUNT must be integers', res.stdout)
                self.assertNotIn('AttributeError', res.stderr)
                self.assertNotIn('Traceback', res.stderr)

    def test_outer_scripts_test_rejects_partial_and_invalid_shards_with_exit_2(self):
        cases = (
            ({'NM_SHARD_INDEX': '0'}, 'must be integers'),
            ({'NM_SHARD_COUNT': '2'}, 'must be integers'),
            ({'NM_SHARD_INDEX': '', 'NM_SHARD_COUNT': '2'}, 'must be integers'),
            ({'NM_SHARD_INDEX': '²', 'NM_SHARD_COUNT': '2'}, 'must be integers'),
            ({'NM_SHARD_INDEX': '2', 'NM_SHARD_COUNT': '2'}, 'out of range'),
            ({'NM_SHARD_INDEX': '0', 'NM_SHARD_COUNT': '1'}, 'out of range'),
        )
        for shard_env, expected in cases:
            with self.subTest(shard_env=shard_env):
                env = {k: v for k, v in os.environ.items()
                       if k not in ('NM_SHARD_INDEX', 'NM_SHARD_COUNT', 'NM_CHANGED_FILES')}
                env['PYTHON'] = sys.executable
                env.update(shard_env)
                res = subprocess.run(
                    ['bash', str(REPO / 'scripts/test')],
                    cwd=str(REPO),
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 2, f'stdout={res.stdout!r} stderr={res.stderr!r}')
                self.assertIn(expected, res.stderr)
                self.assertNotIn('AttributeError', res.stderr)
                self.assertNotIn('Traceback', res.stderr)

    def test_outer_wrapper_preserves_unit_rc_exit_2(self):
        source = (REPO / 'scripts/test').read_text()
        block = source.split('echo "== unit tests: parity/test_*.py"\n', 1)[1]
        block = block[:block.index('\nfor gate in ')]
        with tempfile.TemporaryDirectory() as directory:
            logs = Path(directory)
            (logs / 'unit.log').write_text('shard: bad\n')
            (logs / 'unit.rc').write_text('2\n')
            script = 'set -euo pipefail\nLOGS="$1"\nfail() { printf "scripts/test: %s\\n" "$*" >&2; exit 1; }\n' + block
            res = subprocess.run(['bash', '-c', script, '_', str(logs)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 2, f'stdout={res.stdout!r} stderr={res.stderr!r}')

    def test_valid_shard_pair_runs_selected_shard(self):
        target = 'parity/test_changed_files_' + 'filter.py'
        res = self._run_unit_phase_block({
            'NM_CHANGED_FILES': target,
            'NM_SHARD_INDEX': '0',
            'NM_SHARD_COUNT': '2',
        })
        self.assertEqual(res.returncode, 0, f'stdout={res.stdout!r} stderr={res.stderr!r}')
        self.assertIn('shard: running test shard 0 of 2', res.stdout)

if __name__ == '__main__':
    unittest.main()
