#!/usr/bin/env python3
"""check_graph.py — gate the Python compiler's normalized graph against the export-graph.mjs
oracle (the authoritative compiler-parity gate; mirrors hlsl parity/graph-diff.py).

For each DSL file: produce the reference graph via tools/export-graph.mjs (oracle) and compile
the same source with noisemaker.compiler.dsl_compiler (port), then structural deep-diff ignoring
top-level `id`/`source` (a hash + the input text). Numbers compare by value (5 == 5.0).

Classification:
  PASS   graph matches the oracle (0 deltas)
  DIFF   graph mismatch (prints the first delta path)
  REFUSAL  both compilers emitted the same error codes and severities
  STAGE  the port raised UnsupportedDsl (fails the gate)
  ERR    other port error / oracle failure

Usage:
  parity/compiler/check_graph.py                 # all corpus + programs
  parity/compiler/check_graph.py path/to.dsl ... # specific files
"""
import glob
import json
import os
import subprocess
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph, CompileError      # noqa: E402
from noisemaker.compiler.lang.validator import UnsupportedDsl                 # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry           # noqa: E402

EXPORT = os.path.join(REPO, 'tools', 'export-graph.mjs')
_IGNORE_TOP = {'id', 'source'}
_REG = None


def reg():
    global _REG
    if _REG is None:
        _REG = EffectRegistry.load_from_directory()
    return _REG


def oracle(files):
    result = subprocess.run(['node', EXPORT, '--batch', *files], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr or 'reference graph export failed')
    records = json.loads(result.stdout)
    if [row['path'] for row in records] != files:
        raise ValueError('missing or reordered reference graph results')
    return records


def diagnostic_codes(diagnostics):
    return [(d['code'], d['severity']) for d in diagnostics]


def diff(a, b, path='$'):
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a) != set(b):
            extra = sorted(set(b) - set(a))
            missing = sorted(set(a) - set(b))
            return path, 'keys missing=%s extra=%s' % (missing, extra)
        for k in a:
            d = diff(a[k], b[k], path + '.' + k)
            if d:
                return d
        return None
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return path, 'list len ref=%d mine=%d' % (len(a), len(b))
        for idx in range(len(a)):
            d = diff(a[idx], b[idx], '%s[%d]' % (path, idx))
            if d:
                return d
        return None
    if isinstance(a, bool) != isinstance(b, bool):
        return path, 'ref=%r mine=%r' % (a, b)
    if a == b:
        return None
    return path, 'ref=%r mine=%r' % (a, b)


def compare(path, reference):
    ref = reference.get('graph')
    try:
        with open(path) as f:
            got = compile_graph(f.read(), reg())
    except UnsupportedDsl as e:
        return 'STAGE', str(e).splitlines()[0][:80]
    except CompileError as e:
        if ref is None and reference.get('diagnostics') and e.diagnostics:
            expected = diagnostic_codes(reference['diagnostics'])
            actual = diagnostic_codes(e.diagnostics)
            if actual == expected and any(severity == 'error' for code, severity in actual):
                return 'REFUSAL', str(actual)
            return 'DIFF', f'refusal: expected {expected}, got {actual}'
        return 'ERR', 'CompileError: %s' % e
    except Exception:
        return 'ERR', traceback.format_exc().strip().splitlines()[-1]
    if ref is None:
        return 'DIFF', 'reference refused but port compiled it'
    exp = {k: v for k, v in ref.items() if k not in _IGNORE_TOP}
    act = {k: v for k, v in got.items() if k not in _IGNORE_TOP}
    d = diff(exp, act)
    if d is None:
        return 'PASS', ''
    return 'DIFF', '%s  %s' % (d[0], d[1])


def main():
    files = sys.argv[1:]
    if not files:
        files = (sorted(glob.glob(os.path.join(REPO, 'parity', 'corpus', '*.dsl')))
                 + sorted(glob.glob(os.path.join(REPO, 'parity', 'programs', '*.dsl'))))
    if not files:
        raise ValueError('empty graph suite')
    passed = 0
    for path, reference in zip(files, oracle(files)):
        status, info = compare(path, reference)
        if status != 'PASS':
            print('%-32s %-8s %s' % (os.path.relpath(path, REPO), status, info))
        if status in ('PASS', 'REFUSAL'):
            passed += 1
    print('=== graph parity: %d/%d PASS ===' % (passed, len(files)))
    sys.exit(0 if passed == len(files) else 1)


if __name__ == '__main__':
    main()
