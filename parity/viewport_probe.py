#!/usr/bin/env python3
"""Build and run the native viewport pixel regression in TouchDesigner.

This is an opt-in native check: ``python3 parity/viewport_probe.py``.  The
generated project and report live in a temporary directory.  The TouchDesigner
process runs in the bounded group managed by ``td_probes``.
"""
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

from td_probes import install_signal_handlers, run_touchdesigner


ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / 'td' / 'viewport_probe.py'


def build_toe(directory):
    """Use the existing parity bootstrap author with the viewport script."""
    source = ROOT / 'td' / 'build_parity_toe.py'
    spec = importlib.util.spec_from_file_location('nm_viewport_toe_builder', source)
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    builder.CALLBACK = builder.CALLBACK.replace(builder.RENDER, str(PROBE))
    builder.RENDER = str(PROBE)
    builder.OUT_TOE = str(directory / 'viewport_probe.toe')
    builder.WORK = str(directory / 'toe_build')
    builder.main()
    return Path(builder.OUT_TOE), Path(builder.TD_BIN_DIR) / ('TouchDesigner.exe' if os.name == 'nt' else 'TouchDesigner')


def verify(report):
    if 'error' in report:
        raise AssertionError('in-host probe failed: %s' % report['error'])
    control = report['control']
    if len(control) != 4 or any(len(row) != 4 for row in control):
        raise AssertionError('coordinate control is not 4x4')

    for case_name in ('clear', 'preserve'):
        case = report['cases'][case_name]
        if case['shape'] != [4, 4, 4] or case['errors'] not in ('', '[]') or case['warnings']:
            raise AssertionError('%s: shape=%s errors=%s warnings=%s' %
                                 (case_name, case['shape'], case['errors'], case['warnings']))
        for row in range(4):
            # numpyArray() orientation is host-dependent; the control shader
            # records gl_FragCoord.y so the expected viewport row is explicit.
            bottom_y = round(control[row][0][0] * 4 - 0.5)
            if bottom_y not in range(4):
                raise AssertionError('bad coordinate control at row %d: %s' % (row, control[row][0]))
            for col in range(4):
                if col in (1, 2) and bottom_y in (0, 1):
                    expected = ((col - 1 + 0.5) / 2, (bottom_y + 0.5) / 2, 0.0, 1.0)
                elif case_name == 'preserve':
                    expected = (0.125, 0.375, 0.625, 1.0)
                else:
                    expected = (0.0, 0.0, 0.0, 0.0)
                actual = case['pixels'][row][col]
                if not all(abs(a - b) < 1e-5 for a, b in zip(actual, expected)):
                    raise AssertionError('%s pixel (%d,%d): %s != %s' %
                                         (case_name, col, bottom_y, actual, expected))

    folded = report['cases']['folded']
    if folded['shape'] != [32, 17, 4] or folded['errors'] not in ('', '[]') or folded['warnings']:
        raise AssertionError('folded: shape=%s errors=%s warnings=%s' %
                             (folded['shape'], folded['errors'], folded['warnings']))
    for row in range(32):
        for col in (2, 10):
            actual = folded['pixels'][row][col]
            expected = (1.0, 0.0, 0.0, 1.0)
            if not all(abs(a - b) < 1e-5 for a, b in zip(actual, expected)):
                raise AssertionError('folded pixel (%d,%d): %s != %s' %
                                     (col, row, actual, expected))


def main():
    install_signal_handlers()
    with tempfile.TemporaryDirectory(prefix='nm-viewport-probe-') as temp:
        directory = Path(temp)
        toe, default_bin = build_toe(directory)
        report_path = directory / 'report.json'
        log_path = directory / 'touchdesigner.log'
        env = dict(os.environ, NM_VIEWPORT_REPORT=str(report_path))
        result = run_touchdesigner(os.environ.get('TD_BIN', default_bin), toe, env, log_path,
                                   timeout=45, grace=5)
        print('TouchDesigner exit=%s timeout=%s leftover-processes=%s' %
              (result.returncode, result.timed_out, result.leftovers))
        if result.returncode != 0 or result.timed_out or not report_path.exists():
            print(log_path.read_text(errors='replace')[-4000:])
            raise SystemExit('viewport probe did not finish')
        report = json.loads(report_path.read_text())
        try:
            verify(report)
        except (AssertionError, KeyError, TypeError):
            print('probe details: %s' % {name: {
                'shape': value.get('shape'), 'errors': value.get('errors'),
                'warnings': value.get('warnings')}
                for name, value in report.get('cases', {}).items()})
            print(log_path.read_text(errors='replace')[-4000:])
            raise
    print('viewport pixels: clear and preserve 16/16 each; folded atlas 64/64')


if __name__ == '__main__':
    main()
