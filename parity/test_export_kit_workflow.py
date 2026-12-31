"""The weekly export-kit run also runs the in-host TouchDesigner probes.

.github/workflows/export-kit.yml's parity job runs on the self-hosted GPU
group with the qualified TouchDesigner build. It runs parity/td_probes.py,
alone and through the parity venv, only on the schedule or a manual dispatch,
after the pinned reference is in place and with its environment, and both kit
dispatches wait for the job. The workflow is read as text, because the
engine-free suite has no YAML parser. These checks guard against accidental
regressions (a deleted step, a widened trigger, a soft fail, a dropped or
added argument, a dropped host gate, an opened permission, a cancelled run,
a lost job timeout); they do not pin the job's text, so a reviewed edit such
as an action pin bump still passes. The mutants below are kept beside the
checks.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github' / 'workflows' / 'export-kit.yml'
CONDITION = "if: github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
COMMAND = 'run: parity/.venv/bin/python parity/td_probes.py'

# (text the guard line holds, value that line must pin). TouchDesigner has no
# headless mode, so a job that renders on another build is not the qualified
# one, and a render on an unqualified host would be recorded as parity.
HOST_GUARDS = (
    ('machdep.cpu.brand_string', 'Apple M4'),
    ('hw.model', 'Mac16,12'),
    ('CFBundleShortVersionString', '2025.32820'),
)
JOB_HEADER = re.compile(r'^ {2}([A-Za-z0-9_-]+):\s*(?:#.*)?$')
TRIGGER_KEY = re.compile(r'^ {2}([A-Za-z0-9_-]+):(?:[ \t][^#]*)?(?:#.*)?$')
STEP_ITEM = re.compile(r'^ {6}- ')
NEEDS = re.compile(r'^needs:(.*)$')
CANCEL_FALSE = re.compile(r'^cancel-in-progress:\s*(?:false|False|FALSE)$')
# `test`/`[`/`[[` is the accepted failing form: a line that mentions the host
# (`echo "$(sysctl ...)"`, `: "... Apple M4"`) only reports it, so the gate
# would pass on an unqualified host.
ASSERT_CMD = re.compile(r'^\s*(?:test\s|\[\s|\[\[\s)')
# `|| true`, `|| :` and `|| exit 0` turn a failing assertion into a report.
SOFTENED = re.compile(r'\|\|\s*(?:true|:|exit\s+0|return\s+0)\s*$')
# `set +e` and `set +o errexit` stop the run block failing on the next line.
ERREXIT_OFF = re.compile(r'^\s*set\s+\+(?:[A-Za-z]*e[A-Za-z]*|o\s+errexit)\s*(?:#.*)?$')
EARLY_EXIT = re.compile(r'^\s*(?:exit|return)\b')


def ends_block(line):
    """Whether a line leaves the `jobs:` mapping or the job it is in."""
    return bool(JOB_HEADER.match(line)) or bool(line.strip() and not line.startswith(' '))


def job_names(text):
    """The job names of the `jobs:` mapping, in file order."""
    lines = text.splitlines()
    if 'jobs:' not in lines:
        return []
    names = []
    for line in lines[lines.index('jobs:') + 1:]:
        if line.strip() and not line.startswith(' '):
            break
        match = JOB_HEADER.match(line)
        if match:
            names.append(match.group(1))
    return names


def job(text, name):
    """The lines of a job, up to the next job header or top-level key, or None."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        header = JOB_HEADER.match(line)
        if header and header.group(1) == name:
            block = []
            for rest in lines[index + 1:]:
                if ends_block(rest):
                    break
                block.append(rest)
            return block
    return None


def steps(block):
    """Each `      - ` step of a job as its own text."""
    found = []
    for line in block or []:
        if STEP_ITEM.match(line):
            found.append([line])
        elif found and (not line.strip() or len(line) - len(line.lstrip()) > 6):
            found[-1].append(line)
    return ['\n'.join(step) for step in found]


def needs_values(block):
    """The jobs a `needs:` line names, however the sequence is spelled."""
    values, collecting = [], False
    for line in block or []:
        stripped = line.strip()
        if collecting:
            if stripped.startswith('- '):
                value = re.sub(r'(^|\s)#.*$', '', stripped[2:]).strip().strip('\'"')
                if value:
                    values.append(value)
                continue
            collecting = False
        match = NEEDS.match(stripped)
        if not match:
            continue
        raw = re.sub(r'(^|\s)#.*$', '', match.group(1)).strip()
        if raw.startswith('['):
            raw = raw[1:].split(']')[0]
        elif not raw:
            collecting = True
            continue
        values.extend(name.strip().strip('\'"') for name in raw.split(',') if name.strip())
    return values


def assertion_index(step, needle, value):
    """Index of the line that fails the step when the host check is wrong, or None.

    `test`/`[`/`[[` on the same line as the probe and the pinned value is the
    only form that gates: a line that reports the value (`echo`) or compares it
    somewhere else never fails, so a render on an unqualified host would pass
    and be recorded as parity.
    """
    pinned = re.compile(r'''(?:'|")%s(?:'|")''' % re.escape(value))
    for index, line in enumerate(step.splitlines()):
        if ASSERT_CMD.match(line) and needle in line and pinned.search(line):
            return index
    return None


def host_guard_failures(found):
    """Why the parity job does not gate the host it renders on, before it renders."""
    guarded = [index for index, step in enumerate(found)
               if all(needle in step for needle, _ in HOST_GUARDS)]
    if not guarded:
        return ['the parity job no longer gates the host on the qualified build']
    if len(guarded) > 1:
        return ['the parity job gates the host in %d steps, not one' % len(guarded)]
    guard = found[guarded[0]]
    lines = guard.splitlines()
    failures, assertions = [], []
    for needle, value in HOST_GUARDS:
        index = assertion_index(guard, needle, value)
        if index is None:
            failures.append('the parity job no longer asserts %r (it only mentions it)' % value)
            continue
        assertions.append(index)
        if SOFTENED.search(lines[index]):
            failures.append('the host gate on %r cannot fail the step' % value)
    # The gate is dead if the step stops failing, or has already exited, before
    # the last assertion runs.
    last = max(assertions) if assertions else 0
    if any(ERREXIT_OFF.match(line) for line in lines[:last]):
        failures.append('the host gate turns off errexit, so a bad host does not fail the step')
    if any(EARLY_EXIT.match(line) for line in lines[:last]):
        failures.append('the host gate exits before its last assertion runs')
    renders = [index for index, step in enumerate(found)
               if 'parity/.venv/bin/python' in step and index != guarded[0]]
    if renders and guarded[0] > renders[0]:
        failures.append('the host gate runs after the first parity command')
    return failures


def permission_lines(block):
    """The text of each job-level `permissions:` declaration, block form included.

    A job can widen its token either inline (`permissions: {contents: write}`)
    or as a nested mapping, where the write scope sits on a line that does not
    itself name `permissions`. Both spellings are returned whole.
    """
    found, collecting, indent = [], False, 0
    for line in block or []:
        if collecting:
            deeper = line.strip() and len(line) - len(line.lstrip()) > indent
            if deeper:
                found[-1].append(line)
                continue
            collecting = False
        match = re.match(r'^( {4})permissions:(.*)$', line)
        if match:
            found.append([line])
            rest = re.sub(r'(^|\s)#.*$', '', match.group(2)).strip()
            collecting, indent = not rest, len(match.group(1))
    return ['\n'.join(lines) for lines in found]


def permission_failures(text, parity):
    """Why the workflow could act with a default or a widened token."""
    top = [line.strip() for line in text.splitlines() if line.startswith('permissions:')]
    if not top:
        return ['export-kit.yml has no top-level permissions']
    if not all(re.match(r'^permissions:\s*\{\s*\}$', line) for line in top):
        return ['the workflow does not hold an empty default permission set: %r' % top]
    writes = permission_lines(parity)
    # A job may restate the empty set; anything else (a write scope, those
    # spelled out as a mapping, or read-all) widens what the render can touch.
    widened = [line for line in writes if not re.match(r'^permissions:\s*\{\s*\}$', line.strip())]
    if widened:
        return ['the parity job asks for a wider permission than an empty set: %r' % widened]
    return []


def concurrency_failures(text, parity):
    """Why a rendered run could be cancelled or overlapped on the one runner."""
    failures = []
    if not any(line.startswith('concurrency:') for line in text.splitlines()):
        failures.append('export-kit.yml has no run concurrency group')
    if not any(re.match(r'^ {4}concurrency:', line) for line in parity):
        failures.append('the parity job does not serialise itself on the one GPU runner')
    cancel = [line.strip() for line in text.splitlines() if line.strip().startswith('cancel-in-progress:')]
    if len(cancel) != 2 or not all(CANCEL_FALSE.match(line) for line in cancel):
        failures.append('a cancelled or overlapping export-kit run can pre-empt a render: %r' % cancel)
    return failures


def timeout_failures(parity):
    """Why a stuck TouchDesigner process could hold the self-hosted runner."""
    values = [line.strip() for line in parity if re.match(r'^ {4}timeout-minutes:', line)]
    if len(values) != 1:
        return ['the parity job has %d job timeouts, not one' % len(values)]
    minutes = re.match(r'^timeout-minutes:\s*(\d+)\s*(?:#.*)?$', values[0])
    if not minutes or not 1 <= int(minutes.group(1)) <= 120:
        return ['the parity job timeout is not a bounded minute count: %r' % values[0]]
    return []


def trigger_failures(text):
    """Why the workflow's own triggers are not only a weekly run and a dispatch."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if not line.startswith('on:'):
            continue
        rest = re.sub(r'(^|\s)#.*$', '', line[len('on:'):]).strip()
        if rest.startswith('{'):
            # A flow mapping carries its keys on the `on:` line itself, so a
            # block-only reader would report "no triggers" for both the
            # allowed spelling and a widened one.
            inner = rest[1:].split('}')[0]
            keys = [key.split(':')[0].strip().strip('\'"')
                    for key in inner.split(',') if key.strip()]
        else:
            block = []
            for skip in lines[index + 1:]:
                if not skip.startswith(' ') and skip.strip():
                    break
                block.append(skip)
            keys = [match.group(1) for match in map(TRIGGER_KEY.match, block) if match]
        if sorted(keys) != ['schedule', 'workflow_dispatch']:
            return ['export-kit.yml runs on %r, not a schedule and a dispatch only' % keys]
        return []
    return ['export-kit.yml has no triggers']


def dispatch_failures(block, label):
    """Why a kit dispatch could ship without the rendered parity run."""
    values = needs_values(block)
    if values.count('parity') != 1:
        return ['the %s does not wait for the parity job: %r' % (label, values)]
    return []


def probe_step_failures(text):
    """Why the workflow does not run the probes as reviewed; empty when it does."""
    parity, dispatch, dispatch_2x = job(text, 'parity'), job(text, 'dispatch'), job(text, 'dispatch-2x')
    if parity is None:
        return ['export-kit.yml has no parity job']
    found = steps(parity)
    probes = [step for step in found if 'parity/td_probes.py' in step]
    if len(probes) != 1:
        return ['the parity job runs parity/td_probes.py %d times, not once' % len(probes)]
    probe, failures = probes[0], []
    runs = [line.strip() for line in probe.splitlines() if line.strip().startswith('run:')]
    if runs != [COMMAND]:
        failures.append('the probe step runs %r, not the launcher alone through the parity venv' % runs)
    conditions = [line.strip() for line in probe.splitlines() if line.strip().startswith('if:')]
    if conditions != [CONDITION]:
        failures.append('the probe step runs on %r, not the schedule or a dispatch only' % conditions)
    # Any `env:` on the probe step counts, in block form or inline: the step
    # must inherit the environment the pinned reference wrote.
    if any(re.match(r'^ {8}env:(?:\s|$)', line) for line in probe.splitlines()):
        failures.append('the probe step overrides the environment the pinned reference set')
    reference = [index for index, step in enumerate(found) if 'name: Check out the pinned reference' in step]
    if not reference or found.index(probe) < reference[0]:
        failures.append('the probe step runs before the pinned reference is in place')
    if 'continue-on-error' in '\n'.join(parity):
        failures.append('a step or the parity job soft-fails')
    failures.extend(trigger_failures(text))
    failures.extend(host_guard_failures(found))
    failures.extend(permission_failures(text, parity))
    failures.extend(concurrency_failures(text, parity))
    failures.extend(timeout_failures(parity))
    failures.extend(dispatch_failures(dispatch, 'kit dispatch'))
    failures.extend(dispatch_failures(dispatch_2x, '2.x kit dispatch'))
    return failures


class ProbeStepTests(unittest.TestCase):

    def setUp(self):
        self.text = WORKFLOW.read_text(encoding='utf-8')
        self.parity = job(self.text, 'parity')
        self.found = steps(self.parity)
        self.guard = [step for step in self.found if 'machdep.cpu.brand_string' in step][0]
        self.probe = [step for step in self.found if 'parity/td_probes.py' in step][0]

    def mutate(self, old, new):
        self.assertIn(old, self.text, 'the mutant no longer applies: %r' % old)
        return self.text.replace(old, new, 1)

    def test_the_workflow_runs_the_probes_as_reviewed(self):
        self.assertEqual(probe_step_failures(self.text), [])

    def test_the_text_parsers_see_the_reviewed_workflow(self):
        self.assertEqual(job_names(self.text), ['parity', 'dispatch', 'dispatch-2x'])
        # The real file declares no job-level permissions at all; the guard must
        # read that as "nothing widened" rather than missing a declaration.
        self.assertEqual(permission_lines(self.parity), [])
        self.assertIsNone(job(self.text, 'no-such-job'))
        self.assertEqual(needs_values(self.parity), [])
        self.assertEqual(needs_values(job(self.text, 'dispatch')), ['parity'])
        self.assertEqual(needs_values(job(self.text, 'dispatch-2x')), ['parity'])
        self.assertEqual(set(step.splitlines()[0] for step in self.found),
                         {'      - ' + line for line in
                          ('name: Require qualified M4 host and TouchDesigner',
                           'uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1',
                           'uses: actions/setup-node@820762786026740c76f36085b0efc47a31fe5020 # v7.0.0',
                           'name: Install parity dependencies',
                           'name: Check out the pinned reference',
                           'name: Run full rendered parity',
                           'name: Run the in-host probes')})
        self.assertLess(self.found.index(self.guard), self.found.index(self.probe))
        self.assertIsNone(job(self.text, 'no-such-job'))
        self.assertEqual(needs_values(None), [])

    def test_a_reviewed_edit_such_as_an_action_pin_bump_still_passes(self):
        bumped = re.sub(r'(uses: actions/[a-z-]+@)[0-9a-f]{40}', lambda m: m.group(1) + '0' * 40, self.text)
        self.assertNotEqual(bumped, self.text)
        self.assertEqual(probe_step_failures(bumped), [])

    def test_equivalent_spellings_pass_the_parsers(self):
        equivalents = {
            'needs flow sequence': self.mutate('  dispatch:\n    needs: parity\n',
                                               '  dispatch:\n    needs: [parity]\n'),
            'needs block sequence': self.mutate('  dispatch:\n    needs: parity\n',
                                                '  dispatch:\n    needs:\n      - parity\n'),
            'needs after another job': self.mutate('  dispatch-2x:\n    needs: parity\n',
                                                   '  dispatch-2x:\n    needs: [build, parity]\n'),
            'needs trailing comment': self.mutate('  dispatch:\n    needs: parity\n',
                                                  '  dispatch:\n    needs: parity  # renders first\n'),
            'commented job key': self.mutate('  dispatch-2x:\n    needs: parity\n',
                                             '  dispatch-2x:  # 2.x release\n    needs: parity\n'),
            'step id key': self.mutate('        ' + CONDITION + '\n',
                                       '        id: probes\n        ' + CONDITION + '\n'),
            'spaced empty permissions': self.mutate('permissions: {}\n', 'permissions: { }\n'),
            'cancel-in-progress capitalised': self.mutate('  cancel-in-progress: false\n',
                                                          '  cancel-in-progress: FALSE\n'),
            'renamed and quoted host gate': self.mutate(
                self.guard, self.guard.replace('name: Require qualified M4 host and TouchDesigner',
                                               'name: Require the qualified host')
                .replace("'Apple M4'", '"Apple M4"')),
            'doubled-bracket host gate': self.mutate(
                self.guard,
                self.guard.replace('test "$(sysctl -n hw.model)" = \'Mac16,12\'',
                                   '[[ "$(sysctl -n hw.model)" == \'Mac16,12\' ]]')),
            'bracket host gate': self.mutate(
                self.guard,
                self.guard.replace('test "$(sysctl -n hw.model)" = \'Mac16,12\'',
                                   '[ "$(sysctl -n hw.model)" = \'Mac16,12\' ]')),
            'split needs and timeout comment': self.mutate('    timeout-minutes: 90\n',
                                                           '    timeout-minutes: 90  # one render\n'),
        }
        for name, text in equivalents.items():
            with self.subTest(name):
                self.assertEqual(probe_step_failures(text), [])

    def test_the_host_gate_must_assert_not_mention(self):
        # The gate pins three host facts. Each must be asserted by a `test`/
        # `[`/`[[` line in that same step, or a render on an unqualified host
        # would pass the job and be recorded as parity.
        for index, (needle, value) in enumerate(HOST_GUARDS):
            self.assertIsNotNone(assertion_index(self.guard, needle, value))
        line = "          test \"$(sysctl -n hw.model)\" = 'Mac16,12'"
        self.assertIsNotNone(assertion_index(line, 'hw.model', 'Mac16,12'))
        self.assertIsNotNone(assertion_index(line.replace('test ', '[[ ', 1) + ' ]]',
                                             'hw.model', 'Mac16,12'))
        for report_only in ("          echo \"$(sysctl -n hw.model) Mac16,12\"",
                            "          : \"$(sysctl -n hw.model) Mac16,12\"",
                            "          echo \"test \\\"$(sysctl -n hw.model)\\\" = 'Mac16,12'\"",
                            "          test \"$(sysctl -n hw.model)\" = 'Mac16,11'"):
            self.assertIsNone(assertion_index(report_only, 'hw.model', 'Mac16,12'),
                              report_only)
        # A step whose gate cannot fail, or has already exited, is not a gate.
        for broken in (self.guard.replace("= '2025.32820'", "= '2025.32820' || true"),
                       self.guard.replace('set -euo pipefail\n          test "$(sysctl -n machdep',
                                          'set +e\n          test "$(sysctl -n machdep'),
                       self.guard.replace('set -euo pipefail\n          test "$(sysctl -n machdep',
                                          'set -euo pipefail\n          exit 0\n          test "$(sysctl -n machdep')):
            self.assertNotEqual(broken, self.guard)
            self.assertNotEqual(host_guard_failures([broken] + self.found[1:]), [])

    def test_a_flow_trigger_mapping_is_read_either_way(self):
        # `on:` may be spelled as a flow mapping, which has no indented block
        # and no `  key:` lines at all. A block-only reader sees "no triggers"
        # here, so it reports the allowed spelling as broken and the widened
        # one as clean.
        self.assertEqual(trigger_failures(
            'on: {schedule: null, workflow_dispatch: null}\n'), [])
        self.assertNotEqual(trigger_failures(
            'on: {workflow_dispatch: null, push: null}\n'), [])

    def test_every_regression_fails(self):
        step = '      - name: Run the in-host probes\n'
        moved = self.text.replace(self.guard + '\n', '', 1)
        moved = moved.replace(self.probe, self.probe + '\n' + self.guard, 1)
        mutants = {
            'step removed': self.mutate(step + '        ' + CONDITION + '\n        ' + COMMAND + '\n', ''),
            'condition widened': self.mutate('        ' + CONDITION + '\n', '        if: always()\n'),
            'condition negated': self.mutate('        ' + CONDITION + '\n', "        if: github.event_name != 'push'\n"),
            'condition dropped': self.mutate('        ' + CONDITION + '\n', ''),
            'soft fail on the step': self.mutate(step, step + '        continue-on-error: true\n'),
            'soft fail on the job': self.mutate('  parity:\n', '  parity:\n    continue-on-error: true\n'),
            'ignored exit status': self.mutate(COMMAND + '\n', COMMAND + ' || true\n'),
            'a narrowing argument': self.mutate(COMMAND + '\n', COMMAND + ' --only workflow\n'),
            'the system python': self.mutate(COMMAND, 'run: python3 parity/td_probes.py'),
            'an environment override': self.mutate(step, step + '        env:\n          NM_REFERENCE_ROOT: /tmp/other\n'),
            'an environment override as a flow mapping': self.mutate(
                step, step + '        env: {NM_REFERENCE_ROOT: /tmp/other}\n'),
            'an environment override as a flow string': self.mutate(
                step, step + '        env: NM_REFERENCE_ROOT=/tmp/other\n'),
            'dispatch no longer waits': self.mutate('  dispatch:\n    needs: parity\n', '  dispatch:\n'),
            'dispatch-2x no longer waits': self.mutate('  dispatch-2x:\n    needs: parity\n', '  dispatch-2x:\n'),
            'dispatch waits on another job': self.mutate('  dispatch:\n    needs: parity\n',
                                                         '  dispatch:\n    needs: [build]\n'),
            'host gate dropped': self.mutate(self.guard, ''),
            'host gate after the probe': moved,
            'host gate pins another cpu': self.mutate("machdep.cpu.brand_string)\" = 'Apple M4'",
                                                      "machdep.cpu.brand_string)\" = 'Apple M3'"),
            'host gate pins another model': self.mutate("= 'Mac16,12'", "= 'Mac16,11'"),
            'host gate pins another touchdesigner': self.mutate("'2025.32820'", "'2024.1000'"),
            'host gate split across steps': self.mutate(
                "          test \"$(sysctl -n hw.model)\" = 'Mac16,12'\n", ''),
            # A gate that mentions the pinned value but never fails on it lets
            # an unqualified host render and be recorded as parity.
            'host gate only reports the cpu': self.mutate(
                "test \"$(sysctl -n machdep.cpu.brand_string)\" = 'Apple M4'",
                "echo \"cpu: $(sysctl -n machdep.cpu.brand_string) Apple M4\""),
            'host gate only reports the model': self.mutate(
                "test \"$(sysctl -n hw.model)\" = 'Mac16,12'",
                ": \"$(sysctl -n hw.model) Mac16,12\""),
            'host gate as an echo with the assertion text': self.mutate(
                "test \"$(sysctl -n machdep.cpu.brand_string)\" = 'Apple M4'",
                "echo \"test \\\"$(sysctl -n machdep.cpu.brand_string)\\\" = 'Apple M4'\""),
            'host gate exits before asserting': self.mutate(
                "          set -euo pipefail\n          test \"$(sysctl -n machdep.cpu",
                "          set -euo pipefail\n          exit 0\n          test \"$(sysctl -n machdep.cpu"),
            'host gate ignores the failure': self.mutate(
                "= '2025.32820'\n", "= '2025.32820' || true\n"),
            'host gate turns off errexit': self.mutate(
                "          set -euo pipefail\n          test \"$(sysctl -n machdep.cpu",
                "          set +e\n          test \"$(sysctl -n machdep.cpu"),
            'permission opened': self.mutate('permissions: {}\n', 'permissions: write-all\n'),
            'job permission opened inline': self.mutate(
                '  parity:\n', '  parity:\n    permissions: {contents: write}\n'),
            'job permission opened as a block': self.mutate(
                '  parity:\n', '  parity:\n    permissions:\n      contents: write\n'),
            'job permission opened read-all': self.mutate(
                '  parity:\n', '  parity:\n    permissions: read-all\n'),
            'cancel-in-progress opened': self.mutate('  cancel-in-progress: false\n', '  cancel-in-progress: true\n'),
            'job timeout dropped': self.mutate('    timeout-minutes: 90\n', ''),
            'job timeout raised': self.mutate('    timeout-minutes: 90\n', '    timeout-minutes: 600\n'),
            'push trigger added': self.mutate('on:\n', 'on:\n  push:\n    branches: [2.x]\n'),
            'push trigger added as a flow sequence': self.mutate('on:\n', 'on:\n  push: [2.x]\n'),
            'push trigger added as a flow mapping': self.mutate(
                'on:\n', 'on: {workflow_dispatch: null, push: null}\n'),
            'schedule dropped': self.mutate('  schedule:\n    - cron: "47 9 * * 1"\n', ''),
        }
        for name, text in mutants.items():
            with self.subTest(name):
                self.assertNotEqual(probe_step_failures(text), [], name)


if __name__ == '__main__':
    unittest.main()
