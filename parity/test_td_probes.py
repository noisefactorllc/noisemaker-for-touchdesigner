"""Contract tests for parity/td_probes.py, the in-host probe launcher.

TouchDesigner is not needed: stand-in executables play its part. They check
that the launcher stops only the processes it started, by exact PID, and
leaves none behind, even when the launcher itself is interrupted; that the
report checks pass the reports recorded on a licensed host and fail on the
fields they guard; and that the phases run in order, stop at the first failure
and never pass on a stale report.
"""
import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import td_probes  # noqa: E402


def alive(pid):
    state = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith('Z')


def live_members(pgid):
    return [pid for pid in td_probes.group_members(pgid) if alive(pid)]


def executable(directory, name, body):
    path = Path(directory) / name
    path.write_text('#!%s\n%s' % (sys.executable, body))
    path.chmod(0o755)
    return path


def can_execute(directory):
    """Whether a file in directory can be run: some hosts mount temp dirs noexec."""
    probe = Path(directory) / 'executable-probe'
    probe.write_text('#!%s\nimport sys\nsys.exit(0)\n' % sys.executable)
    probe.chmod(0o755)
    try:
        # A noexec mount refuses to run the probe at all.
        return subprocess.run([str(probe)], capture_output=True).returncode == 0
    except OSError:
        return False
    finally:
        with contextlib.suppress(OSError):
            probe.unlink()


def temp_dir():
    """A temporary directory the stand-in executables can be run from.

    The system temp directory is mounted noexec on some hosts, so a directory
    beside this checkout is tried next; without one the tests report that they
    could not run rather than passing on a probe that never ran.
    """
    for candidate in (None, str(td_probes.REPO)):
        try:
            directory = tempfile.TemporaryDirectory(dir=candidate)
        except OSError:
            continue
        if can_execute(directory.name):
            return directory
        directory.cleanup()
    raise unittest.SkipTest('no temporary directory here can run the stand-in executables')


# --- reports as the probes record them on a licensed host -------------------

DOC_STATS = {'all_black': False, 'unique_bytes': -1, 'mean': 0.674927}


def render(**extra):
    row = {'png': 'x.png', 'sha256': 'ab', 'stats': {'all_black': False, 'unique_bytes': -1},
           'top_errors': None, 'meaningful': True}
    row.update(extra)
    return row


def installed_kit_steps(phase, folder):
    return [
        {'step': 'project-opened', 'project.folder': folder, 'phase': phase},
        {'step': 'kit-onstart-build-present', 'host_comp': '/project1/noisemaker',
         'output_top': '/project1/noisemaker/node_8_write_blit_17'},
        {'step': 'kit-tree', 'checks': {
            'program.dsl': {'present': True}, 'integrate.py': {'present': True},
            'engine/noisemaker/runtime/nm_renderer.py': {'present': True},
            'engine/noisemaker/shaders': {'present': True, 'frag_count': 3}}},
        {'step': 'probe-started', 'host_present_at_probe_start': True},
        # TouchDesigner 2025.32820 silently refuses the documented connect.
        {'step': 'rebuild-and-connect', 'rebuild_returned': True, 'out_inputs': [], 'wired': False,
         'connect_attempt': {'silently_refused': True, 'consistent_with_gap_002_finding': True}},
        dict(render(), step='render'),
    ]


def kit_report(phase, folder):
    if phase in ('build', 'relocate', 'reinstall'):
        steps = installed_kit_steps(phase, folder)
        if phase == 'relocate':
            steps.append({'step': 'relocation-byte-compare', 'byte_identical': True})
        if phase == 'reinstall':
            steps.append({'step': 'reinstall-byte-compare', 'byte_identical_vs_build': True})
    elif phase == 'recover':
        steps = [
            {'step': 'project-opened', 'project.folder': folder, 'program_sha256': 'p1'},
            {'step': 'rebuild-failure', 'failure': {'raised': True, 'type': 'DslSyntaxError'},
             'host_present': True, 'renderer_after_failure': True},
            {'step': 'program-restored', 'sha256': 'p1'},
            dict(render(rebuild_returned=True), step='recovery-render'),
            {'step': 'recovery-byte-compare', 'byte_identical': True},
        ]
    elif phase == 'parameters':
        steps = [
            {'step': 'project-opened', 'project.folder': folder},
            {'step': 'enumeration', 'customPars': []},
            dict(render(), step='baseline-render'),
            {'step': 'custom-parameters-driven', 'count': 0, 'driven': []},
            dict(render(byte_identical_to_baseline=True), step='rebuild-control-render'),
            {'step': 'rebuild-control', 'rebuild_returned': True},
            {'step': 'dsl-change', 'applied': True, 'from': 'heightScale: 25', 'to': 'heightScale: 45'},
            dict(render(byte_identical_to_baseline=False), step='dsl-changed-render'),
            dict(render(byte_identical_to_baseline=True), step='restored-render'),
        ]
    elif phase == 'license':
        steps = [{'step': 'project-opened', 'project.folder': folder},
                 {'step': 'license-state', 'activation_needed': False,
                  'activation_needed_basis': 'measured: installed licenses present'}]
    else:
        steps = [{'step': 'kit-onstart-build-present', 'host_comp': '/project1/noisemaker'},
                 {'step': 'uninstall', 'destroyed': ['noisemaker', 'out'], 'remaining_ops': [], 'clean': True}]
    return {'phase': phase, 'td': {}, 'steps': steps, 'log': ['probe line']}


def workflow_report(phase):
    if phase == 'build':
        return {'phase': 'build', 'verdict': 'complete', 'steps': [
            {'step': 'host-environment', 'phase': 'build'},
            {'step': 'create-isolated-base-comp', 'consumer': '/nm_workflow_consumer'},
            {'step': 'documented-example-set-dsl', 'output_top': '/nm_workflow_consumer/out1'},
            {'step': 'connect-top', 'connected': True, 'readme_cross_network_form_connected': False,
             'display_top': '/nm_workflow_consumer/out'},
            dict(render(shader_errors=None, stats=DOC_STATS), step='cook-1280'),
            dict(render(width=320, height=240, stats=DOC_STATS), step='resize-320x240'),
            {'step': 'invalid-dsl', 'raised': 'DslSyntaxError', 'message': 'Unexpected character'},
            {'step': 'recover-valid-dsl', 'recovered': True, 'sha256': 'ab', 'stats': DOC_STATS, 'top_errors': None},
            {'step': 'save-project', 'size': 4096, 'sha256': 's1'},
        ]}
    return {'phase': 'reopen', 'steps': [
        {'step': 'host-environment', 'phase': 'reopen'},
        {'step': 'reopen-project', 'consumer_present': True, 'saved_toe_sha256': 's1', 'build_saved_sha256': 's1'},
        {'step': 'top-connected', 'display_top': '/nm_workflow_consumer/out', 'consumer_output_present': True},
        {'step': 'recook-after-reopen', 'bytes_match_build_render': True},
        {'step': 'cleanup', 'destroyed': True, 'remaining_ops': [], 'clean': True},
    ]}


# Reports recorded on a licensed host (TouchDesigner 2025.32820, macOS on an Apple M4).
RECORDED = json.loads('{"kit-recover": {"log": [], "phase": "recover", "steps": [{"phase": "recover", "program_sha256": "b09d2ea89baf79a3e1f45eecff588fb027c9d4098f4edefd39914ac2b308326c", "project.folder": "<work>/kit-moved", "step": "project-opened"}, {"failure": {"message": "Unexpected character \'!\' at line 2 col 29", "raised": true, "type": "DslSyntaxError"}, "host_present": true, "renderer_after_failure": true, "step": "rebuild-failure"}, {"sha256": "b09d2ea89baf79a3e1f45eecff588fb027c9d4098f4edefd39914ac2b308326c", "step": "program-restored"}, {"meaningful": true, "png": "kit.recover.png", "rebuild_returned": true, "rendered_top": "/project1/noisemaker/node_8_write_blit_17", "sha256": "3214fac46d107e9d6cfc3f1eed2658abab08503fafa252ee274d3a9baab2ba38", "stats": {"all_black": false, "mean": 0.020253, "shape": [1280, 1280, 4], "std": 0.061809, "unique_bytes": -1}, "step": "recovery-render", "top_errors": null}, {"build_png_sha256": "3214fac46d107e9d6cfc3f1eed2658abab08503fafa252ee274d3a9baab2ba38", "byte_identical": true, "recovered_png_sha256": "3214fac46d107e9d6cfc3f1eed2658abab08503fafa252ee274d3a9baab2ba38", "step": "recovery-byte-compare"}]}, "workflow-build": {"output_path": "/nm_workflow_consumer/node_1_write_blit_2", "phase": "build", "steps": [{"phase": "build", "repo": "td", "step": "host-environment", "td": {"build": "2025.32820", "osName": "macOS", "osVersion": "26.5"}}, {"consumer": "/nm_workflow_consumer", "pre_existing_children": ["ui", "sys", "local", "perform", "project1"], "step": "create-isolated-base-comp"}, {"dsl": "search synth\\nsolid(color: [0.9, 0.3, 0.5]).write(o0)\\nrender(o0)", "height": 1280, "output_top": "/nm_workflow_consumer/node_1_write_blit_2", "step": "documented-example-set-dsl", "width": 1280}, {"connected": true, "consumer_out": "null", "consumer_output": "/nm_workflow_consumer/node_1_write_blit_2", "display_top": "/nm_workflow_consumer/out", "display_top_inputs": ["/nm_workflow_consumer/node_1_write_blit_2"], "form": "in-comp out (cross-network form silently refused): inputConnectors[0].connect(nm.Output)", "readme_cross_network_form_connected": false, "step": "connect-top"}, {"meaningful": true, "png": "workflow.example-1280.png", "sha256": "93af6b3c70088499e863c01bfd3d22072eba9327ba73c5286ca7ce479067543a", "shader_errors": null, "stats": {"all_black": false, "mean": 0.674927, "shape": [1280, 1280, 4], "std": 0.286184, "unique_bytes": -1}, "step": "cook-1280", "top_errors": null}, {"height": 240, "meaningful": true, "png": "workflow.resized-320x240.png", "sha256": "88d7c715d241a7a089e7895bf9ed2112e6556678e55c5d18e59256e16cc8792a", "stats": {"all_black": false, "mean": 0.674927, "shape": [240, 320, 4], "std": 0.286183, "unique_bytes": 7}, "step": "resize-320x240", "width": 320}, {"diagnostic": {"code": "L001", "message": "Unexpected character \'!\' at line 1 col 42", "severity": "error", "stage": "lexer"}, "message": "Unexpected character \'!\' at line 1 col 42", "raised": "DslSyntaxError", "step": "invalid-dsl"}, {"png": "workflow.recovered.png", "recovered": true, "sha256": "88d7c715d241a7a089e7895bf9ed2112e6556678e55c5d18e59256e16cc8792a", "stats": {"all_black": false, "mean": 0.674927, "shape": [240, 320, 4], "std": 0.286183, "unique_bytes": 7}, "step": "recover-valid-dsl", "top_errors": null}, {"path": "parity/out/workflow/nm_workflow_saved.toe", "sha256": "f6019083c8f0ea66df3427eb63a0d0c95b16459a8f60e7b5e04586e583fd915b", "size": 6898, "step": "save-project"}], "td": {"build": "2025.32820", "osName": "macOS", "osVersion": "26.5"}, "verdict": "complete"}, "workflow-reopen": {"phase": "reopen", "steps": [{"phase": "reopen", "project_file": null, "step": "host-environment", "td": {"build": "2025.32820", "osName": "macOS", "osVersion": "26.5"}}, {"build_saved_sha256": "f6019083c8f0ea66df3427eb63a0d0c95b16459a8f60e7b5e04586e583fd915b", "consumer_present": true, "saved_toe_sha256": "f6019083c8f0ea66df3427eb63a0d0c95b16459a8f60e7b5e04586e583fd915b", "step": "reopen-project"}, {"consumer_output": "/nm_workflow_consumer/node_1_write_blit_2", "consumer_output_present": true, "display_top": "/nm_workflow_consumer/out", "step": "top-connected"}, {"bytes_match_build_render": true, "png": "workflow.reopened.png", "sha256": "88d7c715d241a7a089e7895bf9ed2112e6556678e55c5d18e59256e16cc8792a", "stats": {"all_black": false, "mean": 0.674927, "shape": [240, 320, 4], "std": 0.286183, "unique_bytes": 7}, "step": "recook-after-reopen"}, {"clean": true, "destroyed": true, "remaining_ops": [], "step": "cleanup"}], "td": {"build": "2025.32820", "osName": "macOS", "osVersion": "26.5"}}}')


def step(report, name):
    return next(row for row in report['steps'] if row['step'] == name)


class ProcessTests(unittest.TestCase):

    def setUp(self):
        self.tmp = temp_dir()
        self.dir = Path(self.tmp.name)
        self.log = self.dir / 'td.log'

    def tearDown(self):
        self.tmp.cleanup()

    def run_td(self, body, timeout=20, grace=2):
        td = executable(self.dir, 'touchdesigner', body)
        return td_probes.run_touchdesigner(td, self.dir / 'probe.toe', dict(os.environ), self.log,
                                           timeout=timeout, grace=grace)

    def test_a_touchdesigner_that_quits_by_itself_is_left_alone(self):
        run = self.run_td('import sys\nprint(sys.argv[1])\nsys.exit(0)\n')
        self.assertEqual((run.returncode, run.timed_out, run.leftovers), (0, False, []))
        self.assertIn('probe.toe', self.log.read_text())
        self.assertEqual(live_members(run.pgid), [])

    def test_its_exit_code_is_reported(self):
        self.assertEqual(self.run_td('import sys\nsys.exit(3)\n').returncode, 3)

    def test_a_touchdesigner_that_never_quits_is_stopped_by_its_pid(self):
        started = time.monotonic()
        run = self.run_td('import time\ntime.sleep(600)\n', timeout=1)
        self.assertTrue(run.timed_out)
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual(live_members(run.pgid), [])

    def test_one_that_does_not_quit_in_time_is_first_asked_to_quit(self):
        marker = self.dir / 'asked'
        run = self.run_td('import signal, sys, time\n'
                          'def quit(*_):\n    open(%r, "w").write("term")\n    sys.exit(0)\n'
                          'signal.signal(signal.SIGTERM, quit)\ntime.sleep(600)\n' % str(marker), timeout=3)
        self.assertTrue(run.timed_out)
        self.assertEqual(marker.read_text(), 'term')
        self.assertEqual(run.returncode, 0)

    def test_it_signals_processes_only_by_their_exact_pid(self):
        source = Path(td_probes.__file__).read_text()
        self.assertIn('install_signal_handlers()\n    sys.exit(main(', source, 'the command line installs the signal handlers')
        self.assertNotRegex(source, r"killpg|os\.kill\(\s*-|_signal\(\s*-")
        self.assertNotIn('pkill', source)
        self.assertNotIn('killall', source)

    def test_one_that_ignores_the_stop_request_is_killed(self):
        run = self.run_td('import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
                          'time.sleep(600)\n', timeout=1, grace=1)
        self.assertTrue(run.timed_out)
        self.assertEqual(run.returncode, -signal.SIGKILL)
        self.assertEqual(live_members(run.pgid), [])

    def test_a_process_it_leaves_behind_is_stopped_by_its_pid(self):
        pid_file = self.dir / 'child.pid'
        run = self.run_td('import subprocess, sys\n'
                          'child = subprocess.Popen(["sleep", "600"])\n'
                          'open(%r, "w").write(str(child.pid))\n' % str(pid_file))
        child = int(pid_file.read_text())
        self.assertEqual(run.leftovers, [child])
        self.assertFalse(alive(child))
        self.assertEqual(live_members(run.pgid), [])

    def test_a_process_outside_its_group_is_never_signalled(self):
        outsider = subprocess.Popen(['sleep', '600'])
        try:
            run = self.run_td('import time\ntime.sleep(600)\n', timeout=1)
            self.assertTrue(run.timed_out)
            self.assertNotIn(outsider.pid, run.leftovers)
            self.assertIsNone(outsider.poll())
        finally:
            outsider.kill()
            outsider.wait()


LAUNCHER = '''import sys
sys.path.insert(0, sys.argv[1])
import td_probes
td_probes.install_signal_handlers()
td_probes.run_touchdesigner(sys.argv[2], sys.argv[3], None, sys.argv[4], timeout=300, grace=2)
'''

# A stand-in TouchDesigner that starts a child of its own, records the PIDs of
# itself, its group's holder and that child, and waits; IGNORE_TERM makes it
# ignore the launcher's stop request.
INTERRUPTIBLE = '''import os, signal, subprocess, sys, time
if os.environ.get('IGNORE_TERM'):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
child = subprocess.Popen(['sleep', '600'])
open(%r, 'w').write('%%d %%d %%d' %% (os.getpid(), os.getpgrp(), child.pid))
time.sleep(600)
'''


class InterruptedLauncherTests(unittest.TestCase):
    """However the launcher ends, it leaves no process of its run behind."""

    def run_and_interrupt(self, *signals, ignore_term=False):
        with temp_dir() as tmp:
            tmp = Path(tmp)
            pids = tmp / 'pids'
            td = executable(tmp, 'touchdesigner', INTERRUPTIBLE % str(pids))
            env = dict(os.environ, IGNORE_TERM='1' if ignore_term else '')
            launcher = subprocess.Popen([sys.executable, '-c', LAUNCHER, str(Path(td_probes.__file__).parent),
                                         str(td), str(tmp / 'probe.toe'), str(tmp / 'td.log')],
                                        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            started = []
            try:
                deadline = time.monotonic() + 30
                while not (pids.exists() and len(pids.read_text().split()) == 3) and time.monotonic() < deadline:
                    time.sleep(0.1)
                started = [int(pid) for pid in pids.read_text().split()]
                for index, sig in enumerate(signals):
                    if index:
                        time.sleep(1)
                    launcher.send_signal(sig)
                launcher.communicate(timeout=60)
                deadline = time.monotonic() + 40
                while any(alive(pid) for pid in started) and time.monotonic() < deadline:
                    time.sleep(0.2)
                for name, pid in zip(('TouchDesigner', 'the holder', "TouchDesigner's own child"), started):
                    self.assertFalse(alive(pid), '%s outlived the launcher' % name)
                self.assertEqual(live_members(started[1]), [])
            finally:
                if launcher.poll() is None:
                    launcher.kill()
                    launcher.communicate()
                for pid in started:
                    if alive(pid):
                        os.kill(pid, signal.SIGKILL)

    def test_ctrl_c(self):
        self.run_and_interrupt(signal.SIGINT)

    def test_sigterm(self):
        self.run_and_interrupt(signal.SIGTERM)

    def test_sighup(self):
        self.run_and_interrupt(signal.SIGHUP)

    def test_a_killed_launcher_leaves_its_holder_to_stop_the_run(self):
        self.run_and_interrupt(signal.SIGKILL)

    def test_a_second_interrupt_during_cleanup_still_stops_the_run(self):
        self.run_and_interrupt(signal.SIGINT, signal.SIGINT, ignore_term=True)


class KitProgramTests(unittest.TestCase):
    def test_probe_program_compiles_before_and_after_the_parameter_edit(self):
        sys.path.insert(0, str(td_probes.REPO / 'td'))
        try:
            from noisemaker.compiler.dsl_compiler import compile_graph
            from noisemaker.compiler.lang.effect_registry import EffectRegistry
        finally:
            sys.path.pop(0)
        registry = EffectRegistry.load_from_directory()
        source = (td_probes.REPO / td_probes.KIT_PROGRAM).read_text(encoding='utf-8')
        self.assertEqual(source.count(td_probes.PARAM_DSL_FROM), 1)
        for literal in (td_probes.PARAM_DSL_FROM, td_probes.PARAM_DSL_TO):
            with self.subTest(literal=literal):
                graph = compile_graph(source.replace(td_probes.PARAM_DSL_FROM, literal), registry)
                passes = graph['passes']
                self.assertIn('render.pointsBillboardRender', {p.get('effectKey') for p in passes})
                heights = {p['uniforms']['heightScale'] for p in passes if p.get('effectKey') == 'points.heightGrid'}
                self.assertEqual(heights, {float(literal.split(':')[1])})


class ReportCheckTests(unittest.TestCase):
    FOLDER = '/kit-moved'

    def assert_fails(self, failures, text):
        self.assertTrue(any(text in failure for failure in failures), '%r not in %r' % (text, failures))

    def test_the_recorded_values_pass(self):
        self.assertEqual(td_probes.check_workflow_build(workflow_report('build')), [])
        self.assertEqual(td_probes.check_workflow_reopen(workflow_report('reopen')), [])
        for phase in td_probes.KIT_PHASES:
            self.assertEqual(td_probes.check_kit(phase, kit_report(phase, self.FOLDER), self.FOLDER), [], phase)

    def test_the_reports_recorded_on_a_licensed_host_pass(self):
        self.assertEqual(td_probes.check_workflow_build(RECORDED['workflow-build']), [])
        self.assertEqual(td_probes.check_workflow_reopen(RECORDED['workflow-reopen']), [])
        self.assertEqual(td_probes.check_kit('recover', RECORDED['kit-recover'], '<work>/kit-moved'), [])

    def test_an_error_field_must_be_recorded_to_count_as_clean(self):
        report = workflow_report('build')
        del step(report, 'cook-1280')['top_errors']
        self.assert_fails(td_probes.check_workflow_build(report), 'expected a recorded None')

    def test_the_driven_parameters_are_the_enumerated_ones(self):
        report = kit_report('parameters', self.FOLDER)
        step(report, 'enumeration')['customPars'] = [{'name': 'Speed'}]
        driven = {'par': 'Speed', 'render': {'meaningful': True}, 'rebuild_returned': True}
        step(report, 'custom-parameters-driven').update(count=1, driven=[driven])
        self.assertEqual(td_probes.check_kit('parameters', report, self.FOLDER), [])
        step(report, 'custom-parameters-driven').update(driven=[dict(driven, par='Other')])
        self.assert_fails(td_probes.check_kit('parameters', report, self.FOLDER), 'not the enumerated ones')

    def test_a_wired_out_passes_as_well_as_a_recorded_refusal(self):
        report = kit_report('build', self.FOLDER)
        step(report, 'rebuild-and-connect').update(wired=True, connect_attempt={})
        self.assertEqual(td_probes.check_kit('build', report, self.FOLDER), [])

    def test_every_kit_check_fails_on_the_field_it_guards(self):
        cases = [
            ('build', 'render', {'meaningful': False}, 'meaningful'),
            ('build', 'render', {'top_errors': 'GLSL error'}, 'top_errors'),
            ('build', 'kit-onstart-build-present', {'output_top': None}, 'output_top'),
            ('build', 'probe-started', {'host_present_at_probe_start': False}, 'host_present_at_probe_start'),
            ('build', 'rebuild-and-connect', {'rebuild_returned': False}, 'rebuild_returned'),
            ('build', 'rebuild-and-connect', {'connect_attempt': {'silently_refused': True, 'exception': 'x'}},
             'no silent refusal'),
            ('build', 'kit-tree', {'checks': {'program.dsl': {'present': False}}}, 'kit-tree: missing'),
            ('build', 'project-opened', {'project.folder': '/kit'}, 'project.folder'),
            ('build', 'kit-tree', {'checks': {'engine/noisemaker/shaders': {'present': True, 'frag_count': 0}}}, 'no shaders'),
            ('recover', 'recovery-render', {'rebuild_returned': False}, 'rebuild_returned'),
            ('parameters', 'enumeration', {'customPars': 'error: enumeration failed'}, 'customPars'),
            ('parameters', 'custom-parameters-driven', {'count': 1, 'driven': []}, 'drove 1 of 0'),
            ('parameters', 'enumeration', {'customPars': [{'name': 'Speed'}]}, 'drove 0 of 1'),
            ('parameters', 'custom-parameters-driven',
             {'count': 1, 'driven': [{'par': 'Speed', 'render': {'meaningful': True}, 'rebuild_returned': False}]},
             'custom parameter Speed: rebuild() did not return'),
            ('relocate', 'relocation-byte-compare', {'byte_identical': False}, 'byte_identical'),
            ('reinstall', 'reinstall-byte-compare', {'byte_identical_vs_build': False}, 'byte_identical_vs_build'),
            ('recover', 'rebuild-failure', {'failure': {'raised': False}}, 'did not raise'),
            ('recover', 'rebuild-failure', {'host_present': False}, 'host_present'),
            ('recover', 'program-restored', {'sha256': 'p2'}, 'program-restored'),
            ('recover', 'recovery-render', {'meaningful': False}, 'meaningful'),
            ('recover', 'recovery-byte-compare', {'byte_identical': False}, 'byte_identical'),
            ('parameters', 'rebuild-control-render', {'byte_identical_to_baseline': False}, 'byte_identical'),
            ('parameters', 'dsl-change', {'applied': False}, 'applied'),
            ('parameters', 'dsl-changed-render', {'byte_identical_to_baseline': True}, 'byte_identical'),
            ('parameters', 'restored-render', {'byte_identical_to_baseline': False}, 'byte_identical'),
            ('parameters', 'rebuild-control', {'rebuild_returned': None}, 'rebuild_returned'),
            ('parameters', 'custom-parameters-driven',
             {'driven': [{'par': 'Speed', 'render': {'meaningful': False}, 'rebuild_returned': True}]},
             'custom parameter Speed'),
            ('license', 'license-state', {'activation_needed': True}, 'activation_needed'),
            ('license', 'license-state', {'activation_needed': None}, 'activation_needed'),
            ('remove', 'uninstall', {'clean': False}, 'clean'),
            ('remove', 'uninstall', {'remaining_ops': ['out']}, 'remaining_ops'),
        ]
        for phase, name, change, text in cases:
            with self.subTest(phase=phase, step=name, change=change):
                report = kit_report(phase, self.FOLDER)
                step(report, name).update(change)
                self.assert_fails(td_probes.check_kit(phase, report, self.FOLDER), text)

    def test_every_workflow_check_fails_on_the_field_it_guards(self):
        cases = [
            ('build', 'connect-top', {'connected': False}, 'connected'),
            ('build', 'cook-1280', {'meaningful': False}, 'meaningful'),
            ('build', 'cook-1280', {'shader_errors': ['x']}, 'shader_errors'),
            ('build', 'resize-320x240', {'width': 1280}, 'width'),
            ('build', 'resize-320x240', {'meaningful': False}, 'meaningful'),
            ('build', 'cook-1280', {'top_errors': 'GLSL error'}, 'top_errors'),
            ('build', 'cook-1280', {'stats': {'all_black': False, 'unique_bytes': -1, 'mean': 1.0}}, 'documented solid colour'),
            ('build', 'resize-320x240', {'stats': {'all_black': False, 'unique_bytes': 7}}, 'documented solid colour'),
            ('build', 'recover-valid-dsl', {'sha256': 'cd'}, 'the resized render again'),
            ('build', 'recover-valid-dsl', {'top_errors': 'GLSL error'}, 'top_errors'),
            ('build', 'cook-1280', {'shader_errors': 'Metal compile error'}, 'shader_errors'),
            ('build', 'invalid-dsl', {'raised': None}, 'raised'),
            ('build', 'recover-valid-dsl', {'recovered': False}, 'recovered'),
            ('build', 'save-project', {'size': 0}, 'size'),
            ('build', 'documented-example-set-dsl', {'output_top': None}, 'output_top'),
            ('reopen', 'reopen-project', {'consumer_present': False}, 'consumer_present'),
            ('reopen', 'reopen-project', {'saved_toe_sha256': 's2'}, 'not the one the build phase saved'),
            ('reopen', 'top-connected', {'consumer_output_present': False}, 'consumer_output_present'),
            ('reopen', 'recook-after-reopen', {'bytes_match_build_render': False}, 'bytes_match_build_render'),
            ('reopen', 'cleanup', {'clean': False}, 'clean'),
            ('reopen', 'cleanup', {'remaining_ops': ['out']}, 'remaining_ops'),
        ]
        for phase, name, change, text in cases:
            with self.subTest(phase=phase, step=name, change=change):
                report = workflow_report(phase)
                step(report, name).update(change)
                check = td_probes.check_workflow_build if phase == 'build' else td_probes.check_workflow_reopen
                self.assert_fails(check(report), text)

    def test_a_report_fails_without_its_steps_its_phase_or_its_verdict(self):
        build = workflow_report('build')
        build['verdict'] = 'incomplete'
        self.assert_fails(td_probes.check_workflow_build(build), 'verdict')
        report = kit_report('build', self.FOLDER)
        report['phase'] = 'relocate'
        self.assert_fails(td_probes.check_kit('build', report, self.FOLDER), 'not \'build\'')
        self.assert_fails(td_probes.check_kit('remove', {'phase': 'remove', 'steps': []}, self.FOLDER),
                          'records no steps')
        report = kit_report('remove', self.FOLDER)
        report['steps'] = [row for row in report['steps'] if row['step'] != 'uninstall']
        self.assert_fails(td_probes.check_kit('remove', report, self.FOLDER), 'uninstall: recorded 0 times')
        report = kit_report('remove', self.FOLDER)
        report['steps'].append(dict(step(report, 'uninstall')))
        self.assert_fails(td_probes.check_kit('remove', report, self.FOLDER), 'uninstall: recorded 2 times')

    def test_a_report_that_is_not_an_object_fails_instead_of_crashing(self):
        for report in ([], {}, 'build', 3, None, [{'step': 'render'}]):
            with self.subTest(report=report):
                failures = td_probes.check_workflow_build(report)
                self.assertTrue(failures)
                self.assertTrue(any('not a JSON object' in failure or 'records no steps' in failure
                                    for failure in failures), failures)

    def test_a_step_whose_fields_are_not_objects_fails_on_that_field(self):
        cases = [
            ('build', 'kit-tree', {'checks': 'every file is there'}, 'checks is'),
            ('build', 'kit-tree', {'checks': {'program.dsl': True}}, 'missing program.dsl'),
            ('build', 'kit-tree', {'checks': {'program.dsl': {'present': True},
                                              'engine/noisemaker/shaders': 'three'}}, 'no shaders'),
            ('build', 'rebuild-and-connect', {'connect_attempt': 'refused'}, 'no silent refusal'),
            ('build', 'project-opened', {'project.folder': 17}, 'the directory this phase opened'),
            ('recover', 'rebuild-failure', {'failure': 'DslSyntaxError'}, 'did not raise'),
            ('recover', 'rebuild-failure', {'failure': {'raised': 'yes'}}, 'did not raise'),
            ('parameters', 'enumeration', {'customPars': [None, 'Speed']}, 'the driven parameters'),
            ('parameters', 'custom-parameters-driven',
             {'driven': ['Speed'], 'count': 1}, 'drove'),
            ('parameters', 'custom-parameters-driven',
             {'driven': [{'par': 'Speed', 'render': 'kit.png', 'rebuild_returned': True}], 'count': 1},
             'custom parameter Speed: no meaningful render'),
        ]
        for phase, name, change, text in cases:
            with self.subTest(phase=phase, step=name, change=change):
                report = kit_report(phase, self.FOLDER)
                step(report, name).update(change)
                self.assert_fails(td_probes.check_kit(phase, report, self.FOLDER), text)

    def test_a_boolean_is_not_a_size_or_a_count(self):
        # True is an int in Python: a real size and a real count are neither.
        report = workflow_report('build')
        step(report, 'save-project')['size'] = True
        self.assert_fails(td_probes.check_workflow_build(report), 'size is True')
        for count in (True, 1.0, '1'):
            with self.subTest(count=count):
                report = kit_report('parameters', self.FOLDER)
                step(report, 'enumeration')['customPars'] = [{'name': 'Speed'}, {'name': 'Gain'}]
                step(report, 'custom-parameters-driven')['driven'] = [
                    {'par': 'Speed', 'render': {'meaningful': True}, 'rebuild_returned': True},
                    {'par': 'Gain', 'render': {'meaningful': True}, 'rebuild_returned': True}]
                step(report, 'custom-parameters-driven')['count'] = count
                self.assert_fails(td_probes.check_kit('parameters', report, self.FOLDER), 'drove')

    def test_a_blank_error_message_is_not_the_error_that_was_raised(self):
        report = workflow_report('build')
        step(report, 'invalid-dsl')['raised'] = '  \n\t'
        self.assert_fails(td_probes.check_workflow_build(report), 'raised')

    def test_steps_and_driven_rows_that_are_not_lists_fail_instead_of_crashing(self):
        # A record written as a number or a boolean used to raise TypeError out of the checks.
        for value in (True, 1, 1.0):
            with self.subTest(steps=value):
                report = workflow_report('build')
                report['steps'] = value
                self.assert_fails(td_probes.check_workflow_build(report), 'records no steps')
            with self.subTest(driven=value):
                report = kit_report('parameters', self.FOLDER)
                step(report, 'enumeration')['customPars'] = [{'name': 'Speed'}]
                step(report, 'custom-parameters-driven').update(count=1, driven=value)
                self.assert_fails(td_probes.check_kit('parameters', report, self.FOLDER), 'drove')

    def test_a_fatal_or_failed_step_fails_the_report(self):
        report = kit_report('recover', self.FOLDER)
        report['steps'].append({'step': 'FATAL-recover', 'error': 'Traceback\nRuntimeError: no renderer'})
        self.assert_fails(td_probes.check_kit('recover', report, self.FOLDER), 'RuntimeError: no renderer')
        report = workflow_report('build')
        step(report, 'save-project')['error'] = 'PermissionError: denied'
        self.assert_fails(td_probes.check_workflow_build(report), 'PermissionError: denied')

    def test_a_step_that_is_named_by_something_else_fails_by_name(self):
        for name in (None, 5, 1.5, True, ['render'], {'step': 'render'}):
            with self.subTest(step=name):
                report = workflow_report('build')
                report['steps'].append({'step': name})
                self.assert_fails(td_probes.check_workflow_build(report),
                                  'a step is named %r, expected a name' % (name,))

    def test_a_phase_without_checks_fails_by_name(self):
        self.assert_fails(td_probes.check_kit('bogus', {'phase': 'bogus', 'steps': [{'step': 'x'}]},
                                              self.FOLDER), "no checks for kit phase 'bogus'")

    def test_the_opened_folder_is_compared_as_a_directory_and_not_as_text(self):
        with temp_dir() as tmp:
            folder = Path(tmp) / 'kit'
            folder.mkdir()
            (Path(tmp) / 'link').symlink_to(folder)
            # A trailing separator and a symlink name the same directory.
            for recorded in (str(folder) + os.sep, str(Path(tmp) / 'link'), str(folder)):
                with self.subTest(recorded=recorded):
                    self.assertEqual(td_probes.check_kit('build', kit_report('build', recorded), folder), [])
            # A directory inside it does not.
            self.assert_fails(td_probes.check_kit('build', kit_report('build', str(folder / 'sub')), folder),
                              'the directory this phase opened')

    def test_a_long_or_blank_value_is_shortened_for_the_message(self):
        # A failure message quotes the value; a long one is cut and an empty one
        # is named, so the message still says what was wrong.
        long_value = 'x' * 5000
        report = workflow_report('build')
        step(report, 'resize-320x240')['width'] = long_value
        failures = td_probes.check_workflow_build(report)
        self.assert_fails(failures, 'width is')
        self.assertTrue(any(len(failure) < 300 for failure in failures if 'width is' in failure), failures)
        report = kit_report('recover', self.FOLDER)
        report['steps'].append({'step': 'FATAL-recover', 'error': ' \n\t'})
        self.assert_fails(td_probes.check_kit('recover', report, self.FOLDER), 'FATAL-recover: no message')

    def test_a_boolean_field_rejects_the_integer_one(self):
        for phase, name, field in (('build', 'connect-top', 'connected'),
                                   ('reopen', 'cleanup', 'clean'),
                                   ('reopen', 'recook-after-reopen', 'bytes_match_build_render')):
            with self.subTest(field=field):
                report = workflow_report(phase)
                step(report, name)[field] = 1
                check = td_probes.check_workflow_build if phase == 'build' else td_probes.check_workflow_reopen
                self.assert_fails(check(report), 'expected True')


class FakeProbes(td_probes.Probes):
    """The launcher with stand-ins for TouchDesigner's toe tools and the kit materializer."""

    def workflow_bootstrap(self):
        return [sys.executable, '-c', 'import pathlib, sys\np = pathlib.Path(sys.argv[1])\n'
                'p.parent.mkdir(parents=True, exist_ok=True)\np.write_text("toe")\n',
                str(self.repo / 'td' / 'nm_workflow.toe')]

    def kit_bootstrap(self, kit):
        return [sys.executable, '-c', 'import pathlib, sys\n(pathlib.Path(sys.argv[1]) / "kit.toe").write_text("toe")\n',
                str(kit)]

    def materialize(self, dest):
        return [sys.executable, '-c', 'import json, os, pathlib, sys\nd = pathlib.Path(sys.argv[1])\n'
                'd.mkdir(parents=True, exist_ok=True)\n(d / "program.dsl").write_text("x")\n'
                'open(os.environ["FAKE_TD_LOG"], "a").write(json.dumps({"materialize": d.name}) + "\\n")\n',
                str(dest)]


FAKE_TD = '''import json, os, sys, time
toe = sys.argv[1]
if not os.path.isfile(toe):
    sys.exit(2)
kit = 'NM_KIT_PHASE' in os.environ
phase = os.environ['NM_KIT_PHASE' if kit else 'NM_WORKFLOW_PHASE']
if os.environ.get('FAKE_TD_SLEEP') == phase:
    time.sleep(600)
with open(os.environ['FAKE_TD_LOG'], 'a') as log:
    log.write(json.dumps({'kind': 'kit' if kit else 'workflow', 'phase': phase, 'toe': toe,
                          'from': os.environ.get('NM_PARAM_DSL_FROM'),
                          'to': os.environ.get('NM_PARAM_DSL_TO')}) + '\\n')
reports = json.load(open(os.environ['FAKE_TD_REPORTS']))
text = json.dumps(reports['kit' if kit else 'workflow'][phase]).replace(
    '@FOLDER@', os.path.dirname(os.path.abspath(toe)))
out = os.environ['NM_KIT_OUT'] if kit else os.path.join(os.environ['NM_TD_REPO'], 'parity', 'out', 'workflow')
os.makedirs(out, exist_ok=True)
if phase not in os.environ.get('FAKE_TD_SILENT', '').split(','):
    text = os.environ['FAKE_TD_GARBAGE_TEXT'] if os.environ.get('FAKE_TD_GARBAGE') == phase else text
    if os.environ.get('FAKE_TD_TRUNCATE') == phase:
        text = text[:len(text) // 2]
    open(os.path.join(out, 'report.%s.json' % phase), 'w').write(text)
if not kit and phase == 'build':
    open(os.path.join(out, 'nm_workflow_saved.toe'), 'w').write('saved')
if os.environ.get('FAKE_TD_CRASH') == phase:
    text = os.environ.get('FAKE_TD_CRASH_TEXT') or json.dumps({'phase': phase, 'fatal': 'Traceback\\nRuntimeError: boom'})
    open(os.path.join(out, 'report.%s.crash.json' % phase), 'w').write(text)
sys.exit(int(os.environ.get('FAKE_TD_EXIT_' + phase.upper(), '0')))
'''


class OrchestrationTests(unittest.TestCase):

    def setUp(self):
        self.tmp = temp_dir()
        root = Path(self.tmp.name)
        self.repo, self.work, self.log = root / 'repo', root / 'work', root / 'calls.jsonl'
        self.repo.mkdir()
        self.work.mkdir()
        self.td = executable(root, 'touchdesigner', FAKE_TD)
        self.reports = {'workflow': {phase: workflow_report(phase) for phase in td_probes.WORKFLOW_PHASES},
                        'kit': {phase: kit_report(phase, '@FOLDER@') for phase in td_probes.KIT_PHASES}}
        self.env = dict(os.environ, FAKE_TD_LOG=str(self.log), FAKE_TD_REPORTS=str(root / 'reports.json'))
        for name in ('NM_KIT_PHASE', 'NM_WORKFLOW_PHASE', 'NM_KIT_OUT'):
            self.env.pop(name, None)

    def tearDown(self):
        self.tmp.cleanup()

    def run_probes(self, timeout=20, **env):
        (Path(self.tmp.name) / 'reports.json').write_text(json.dumps(self.reports))
        probes = FakeProbes(self.repo, self.td, '/reference', '1.0.0', '0' * 40, self.work,
                            dict(self.env, **env), timeout=timeout, grace=2)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = probes.run_all()
        calls = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return code, probes, calls, out.getvalue()

    def test_a_touchdesigner_that_cannot_be_started_fails_by_name(self):
        # A TD_BIN that exists and is executable but has a bad interpreter line, so
        # exec fails with OSError, used to raise out of the launcher.
        with temp_dir() as tmp:
            td = Path(tmp) / 'touchdesigner'
            td.write_text('#!/no/such/interpreter\n')
            td.chmod(0o755)
            self.assertTrue(os.access(td, os.X_OK))
            self.td = str(td)
            code, probes, calls, out = self.run_probes()
            self.assertEqual(code, 1, out)
            self.assertTrue(any('could not be started' in failure
                                for failure in probes.results['workflow build']),
                            probes.results['workflow build'])
            self.assertEqual(probes.results['workflow reopen'], ['not run: the build phase failed'])

    def test_every_phase_runs_in_order_and_the_run_passes(self):
        code, probes, calls, out = self.run_probes()
        self.assertEqual(code, 0, out)
        order = [call.get('materialize') or '%s %s' % (call['kind'], call['phase']) for call in calls]
        self.assertEqual(order, ['workflow build', 'workflow reopen', 'kit', 'kit build', 'kit relocate',
                                 'kit-moved', 'kit reinstall', 'kit recover', 'kit parameters',
                                 'kit license', 'kit remove'])
        toes = {'%s %s' % (call['kind'], call['phase']): call['toe'] for call in calls if 'kind' in call}
        self.assertEqual(toes['workflow build'], str(self.repo / 'td' / 'nm_workflow.toe'))
        self.assertEqual(toes['workflow reopen'],
                         str(self.repo / 'parity' / 'out' / 'workflow' / 'nm_workflow_saved.toe'))
        self.assertEqual(toes['kit build'], str(self.work / 'kit' / 'kit.toe'))
        for phase in td_probes.KIT_PHASES[1:]:
            self.assertEqual(toes['kit %s' % phase], str(self.work / 'kit-moved' / 'kit.toe'), phase)
        parameters = next(call for call in calls if call.get('phase') == 'parameters')
        self.assertEqual((parameters['from'], parameters['to']), ('heightScale: 25', 'heightScale: 45'))
        self.assertEqual(sorted(probes.results), sorted(probes.expected()))
        self.assertIn('every phase passed', out)

    def test_a_failed_phase_fails_the_run_and_the_later_phases_do_not_run(self):
        step(self.reports['kit']['relocate'], 'render')['meaningful'] = False
        code, probes, calls, out = self.run_probes()
        self.assertEqual(code, 1)
        self.assertTrue(probes.results['kit relocate'])
        for phase in ('reinstall', 'recover', 'parameters', 'license', 'remove'):
            self.assertEqual(probes.results['kit %s' % phase], ['not run: the relocate phase failed'])
        self.assertNotIn('reinstall', [call.get('phase') for call in calls])
        self.assertIn('FAILED: kit relocate', out)

    def test_a_phase_that_records_nothing_fails_the_run(self):
        class SkipsTheKit(FakeProbes):
            def run_kit(self):
                pass
        (Path(self.tmp.name) / 'reports.json').write_text(json.dumps(self.reports))
        probes = SkipsTheKit(self.repo, self.td, '/reference', '1.0.0', '0' * 40, self.work, self.env,
                             timeout=20, grace=2)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(probes.run_all(), 1)
        self.assertIn('FAILED: kit build', out.getvalue())

    def test_a_phase_that_does_not_quit_in_time_fails(self):
        code, probes, calls, out = self.run_probes(timeout=2, FAKE_TD_SLEEP='recover')
        self.assertEqual(code, 1)
        self.assertTrue(any('did not quit within 2 s' in failure for failure in probes.results['kit recover']))
        self.assertEqual(probes.results['kit parameters'], ['not run: the recover phase failed'])

    def test_a_crash_report_fails_the_phase(self):
        for phase, label in (('reopen', 'workflow reopen'), ('license', 'kit license')):
            with self.subTest(phase):
                self.work = Path(self.tmp.name) / ('work-%s' % phase)
                self.work.mkdir()
                code, probes, calls, out = self.run_probes(FAKE_TD_CRASH=phase)
                self.assertEqual(code, 1)
                self.assertTrue(any('crash report: RuntimeError: boom' in failure for failure in probes.results[label]))

    def test_a_non_zero_exit_fails_the_phase(self):
        code, probes, calls, out = self.run_probes(FAKE_TD_EXIT_BUILD='1')
        self.assertEqual(code, 1)
        self.assertIn('TouchDesigner exited 1', probes.results['workflow build'])
        self.assertEqual(probes.results['workflow reopen'], ['not run: the build phase failed'])

    def test_a_stale_report_never_passes(self):
        out = self.work / 'kit-qual'
        out.mkdir()
        (out / 'report.build.json').write_text(json.dumps(kit_report('build', str(self.work / 'kit'))))
        code, probes, calls, _ = self.run_probes(FAKE_TD_SILENT='build')
        self.assertEqual(code, 1)
        self.assertIn('the probe wrote no report', probes.results['kit build'])
        self.assertIn('the probe wrote no report', probes.results['workflow build'])

    def test_a_stale_crash_report_does_not_fail_a_clean_phase(self):
        # The launcher clears the paths a previous run left, so an old crash report
        # beside a report this run wrote is not read as this run's crash.
        out = self.work / 'kit-qual'
        out.mkdir(parents=True)
        (out / 'report.build.crash.json').write_text(json.dumps({'phase': 'build', 'fatal': 'old crash'}))
        (out / '_kit_log.build.txt').write_text('old log\n')
        code, probes, calls, out_text = self.run_probes()
        self.assertEqual(code, 0, out_text)
        self.assertEqual(probes.results['kit build'], [])

    def test_a_report_that_is_not_json_fails_the_phase(self):
        code, probes, calls, out = self.run_probes(FAKE_TD_TRUNCATE='build')
        self.assertEqual(code, 1)
        self.assertTrue(any('the report is not JSON' in failure for failure in probes.results['kit build']),
                        probes.results['kit build'])
        self.assertEqual(probes.results['kit relocate'], ['not run: the build phase failed'])

    def test_a_report_that_is_json_but_not_an_object_fails_the_phase(self):
        # Without the guard this stands for check_kit and the launcher crashes with AttributeError.
        for text in ('[]', '"build"', '3'):
            with self.subTest(text=text):
                self.work = Path(self.tmp.name) / ('work-not-object-%s' % text.strip('"[]'))
                self.work.mkdir()
                code, probes, calls, out = self.run_probes(FAKE_TD_GARBAGE='build', FAKE_TD_GARBAGE_TEXT=text)
                self.assertEqual(code, 1, out)
                self.assertTrue(any('not a JSON object' in failure for failure in probes.results['kit build']),
                                probes.results['kit build'])
                self.assertEqual(probes.results['kit relocate'], ['not run: the build phase failed'])

    def test_a_crash_report_that_is_not_an_object_still_fails_the_phase(self):
        # A crash report of the wrong shape is unreadable, not the JSON that used to raise.
        for text in ('[]', '"boom"', '3', 'null'):
            with self.subTest(text=text):
                self.work = Path(self.tmp.name) / ('work-crash-%s' % text.strip('"[]'))
                self.work.mkdir()
                code, probes, calls, out = self.run_probes(FAKE_TD_CRASH='reopen',
                                                           FAKE_TD_CRASH_TEXT=text)
                self.assertEqual(code, 1, out)
                self.assertIn('the probe wrote a crash report: unreadable crash report',
                              probes.results['workflow reopen'])

    def test_a_report_path_that_cannot_be_read_fails_the_phase(self):
        # A directory in the report's place is not a report: the phase fails by
        # name instead of raising out of the launcher.
        out = self.work / 'kit-qual'
        (out / 'report.build.json').mkdir(parents=True)
        code, probes, calls, out_text = self.run_probes(FAKE_TD_SILENT='build')
        self.assertEqual(code, 1)
        self.assertTrue(any('is not readable' in failure for failure in probes.results['kit build']),
                        probes.results['kit build'])
        self.assertEqual(probes.results['kit relocate'], ['not run: the build phase failed'])

    def test_a_crash_report_path_that_cannot_be_read_fails_the_phase(self):
        out = self.work / 'kit-qual'
        (out / 'report.license.crash.json').mkdir(parents=True)
        code, probes, calls, out_text = self.run_probes()
        self.assertEqual(code, 1)
        self.assertIn('the probe wrote a crash report: unreadable crash report',
                      probes.results['kit license'])

    def test_paths_in_the_log_are_shown_relative(self):
        step(self.reports['kit']['build'], 'render')['top_errors'] = 'error in %s/kit/x.frag' % self.work
        code, probes, calls, out = self.run_probes()
        self.assertEqual(code, 1)
        self.assertIn('<work>/kit/x.frag', out)
        self.assertNotIn(str(self.work), out)


class MainTests(unittest.TestCase):

    def run_main(self, env):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = td_probes.main(env)
        return code, err.getvalue()

    def test_arguments_are_refused_rather_than_ignored(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = td_probes.main({}, argv=['--only', 'workflow'])
        self.assertEqual(code, 1)
        self.assertIn('takes no arguments', err.getvalue())

    def test_a_missing_touchdesigner_fails_by_name(self):
        code, err = self.run_main({'TD_BIN': '/no/such/TouchDesigner', 'NM_REFERENCE_ROOT': '/'})
        self.assertEqual(code, 1)
        self.assertIn('no TouchDesigner binary', err)

    def test_a_missing_reference_fails_by_name(self):
        with temp_dir() as tmp:
            td = executable(tmp, 'touchdesigner', 'pass\n')
            code, err = self.run_main({'TD_BIN': str(td)})
            self.assertEqual(code, 1)
            self.assertIn('set NM_REFERENCE_ROOT', err)
            (Path(tmp) / 'shaders').mkdir()
            code, err = self.run_main({'TD_BIN': str(td), 'NM_REFERENCE_ROOT': tmp})
            self.assertEqual(code, 1)
            self.assertIn('no engine version', err)

    def test_a_scratch_directory_that_cannot_be_made_fails_by_name(self):
        # A RUNNER_TEMP that does not exist, or is a file, used to raise out of main().
        with temp_dir() as tmp:
            td = executable(tmp, 'touchdesigner', 'pass\n')
            (Path(tmp) / 'shaders').mkdir()
            (Path(tmp) / 'package.json').write_text('{"version": "1.0.0"}')
            base = {'TD_BIN': str(td), 'NM_REFERENCE_ROOT': tmp, 'HOME': tmp}
            for name, runner_temp in (('missing', Path(tmp) / 'nope'),
                                      ('a file', td)):
                with self.subTest(runner_temp=name):
                    code, err = self.run_main(dict(base, RUNNER_TEMP=str(runner_temp)))
                    self.assertEqual(code, 1, err)
                    self.assertIn('cannot make a scratch directory', err)
                    self.assertIn('set RUNNER_TEMP', err)

    def test_a_malformed_package_json_fails_by_name(self):
        # A list, a string, a number or a non-string version used to crash the launcher.
        for content in ('[]', '"1.0.0"', '3', '{}', 'null', '{"version": 3}',
                        '{"version": {}}', '{"version": "  "}'):
            with self.subTest(content=content):
                with temp_dir() as tmp:
                    td = executable(tmp, 'touchdesigner', 'pass\n')
                    (Path(tmp) / 'shaders').mkdir()
                    (Path(tmp) / 'package.json').write_text(content)
                    code, err = self.run_main({'TD_BIN': str(td), 'NM_REFERENCE_ROOT': tmp})
                    self.assertEqual(code, 1, err)
                    self.assertIn('no engine version', err)


if __name__ == '__main__':
    unittest.main()
