"""Tests for scripts/export-kit-gate.

The gate decides from `git ls-remote --tags` output whether a commit already
carries a kit-* tag. These tests drive the script through a fake `git` on
PATH, so no network and no real tags are involved. Exit codes: 0 proceed,
1 already released, 2 could not check.

Every fake tool is a shell script, so the scratch directory they live in must
be exec-capable; see `scratch_base` for the noexec-tempdir fallback.
"""

import os
import pathlib
import shlex
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
GATE = ROOT / "scripts" / "export-kit-gate"
RESERVE = ROOT / "scripts" / "export-kit-reserve"

SHA = "a" * 40
OTHER = "b" * 40
TAG_OBJECT = "c" * 40
URL = "https://git.example.test/noisefactorllc/noisemaker-for-touchdesigner.git"

LIGHTWEIGHT_AT_SHA = [f"{SHA}\trefs/tags/kit-touchdesigner-v0.1.37"]
# An annotated tag: the direct entry is the tag object, the peeled entry
# carries the commit.
ANNOTATED_AT_SHA = [
    f"{TAG_OBJECT}\trefs/tags/kit-touchdesigner-v0.1.38",
    f"{SHA}\trefs/tags/kit-touchdesigner-v0.1.38^{{}}",
]
ANNOTATED_AT_OTHER = [
    f"{TAG_OBJECT}\trefs/tags/kit-touchdesigner-v0.1.38",
    f"{OTHER}\trefs/tags/kit-touchdesigner-v0.1.38^{{}}",
]
LIGHTWEIGHT_AT_OTHER = [f"{OTHER}\trefs/tags/kit-touchdesigner-v0.1.37"]
NON_KIT_TAG_AT_SHA = [f"{SHA}\trefs/tags/v1.2.3"]


def exec_capable(directory):
    """True when a script freshly written in `directory` can actually run.

    Sandboxes commonly mount the temp dir (and /dev/shm) `noexec`; every fake
    tool below is a script, so a noexec scratch dir would fail these tests for
    a reason that has nothing to do with the scripts under test.
    """
    probe = pathlib.Path(directory) / "exec-probe.sh"
    probe.write_text("#!/bin/sh\nexit 0\n")
    probe.chmod(0o755)
    try:
        return subprocess.run([str(probe)], capture_output=True).returncode == 0
    except OSError:
        return False
    finally:
        probe.unlink()


def scratch_base():
    """An exec-capable scratch directory: the temp dir when it can run
    scripts, otherwise (noexec) a directory inside the checkout. The caller
    removes it."""
    base = pathlib.Path(tempfile.mkdtemp())
    if exec_capable(base):
        return base
    shutil.rmtree(base, ignore_errors=True)
    fallback = pathlib.Path(tempfile.mkdtemp(prefix=".parity-exec-tmp-", dir=ROOT))
    if exec_capable(fallback):
        return fallback
    shutil.rmtree(fallback, ignore_errors=True)
    raise unittest.SkipTest("no exec-capable directory available for fake tools")


def make_bindir(with_git=True, origin_url=URL):
    """A PATH-front directory whose `git` is fake; without git, only the
    external commands the gate needs before its git check (bash via env,
    dirname, tr) are present. `origin_url=None` makes `git remote get-url`
    fail, modelling a checkout with no origin remote; `origin_url=""` makes it
    succeed with an empty string, modelling a remote configured without a URL."""
    bindir = pathlib.Path(scratch_base()) / "bin"
    bindir.mkdir(parents=True)
    # awk is needed for the tag match; ship it as a symlink-style wrapper too so
    # `hermetic=True` can run the gate with no system PATH at all.
    for tool in ("bash", "dirname", "tr", "awk"):
        target = subprocess.run(
            ["which", tool], capture_output=True, text=True, check=True
        ).stdout.strip()
        (bindir / tool).write_text(f"#!/bin/sh\nexec {shlex.quote(target)} \"$@\"\n")
        (bindir / tool).chmod(0o755)
    if with_git:
        remote = '  printf "%s\\n" "$FAKE_ORIGIN_URL"\n' if origin_url is not None else "  exit 1\n"
        fake_git = bindir / "git"
        # The gate calls `git -C <root> remote get-url origin`, so the
        # subcommand is not $1; match it anywhere in the argument vector.
        fake_git.write_text(
            "#!/bin/sh\n"
            'case " $* " in\n'
            '*" get-url "*)\n'
            + remote +
            "  exit 0\n"
            "  ;;\n"
            "esac\n"
            # Record every non-`remote` invocation so a test can prove which repo
            # URL the gate actually passed to `ls-remote` (argument vs origin).
            'printf "%s\n" "$*" >> "$FAKE_GIT_LOG"\n'
            'printf "%s" "$FAKE_LS_REMOTE"\n'
            'exit "$FAKE_GIT_RC"\n'
        )
        fake_git.chmod(0o755)
    return bindir


def run_gate(tags, sha=SHA, git_rc=0, origin_url=URL, with_git=True, argv=None,
             pass_sha=True, hermetic=False, log=None):
    """Run the gate against fake tags. `argv` overrides the argument vector;
    `pass_sha=False` exercises the GITHUB_SHA / origin fallbacks.

    `hermetic=True` puts ONLY the fake bindir on PATH, so no real `git` (nor any
    ambient `origin` remote of the checkout) can leak into the run.

    `log`, when a list, receives the fake git's record of every non-`remote`
    invocation, proving which repo URL reached `ls-remote`."""
    bindir = make_bindir(with_git, origin_url)
    git_log = bindir.parent / "git.log"
    env = dict(os.environ)
    env["PATH"] = str(bindir) if hermetic else f"{bindir}{os.pathsep}{env.get('PATH', '')}"
    env["FAKE_LS_REMOTE"] = "".join(line + "\n" for line in tags)
    env["FAKE_GIT_RC"] = str(git_rc)
    env["FAKE_ORIGIN_URL"] = origin_url or ""
    env["FAKE_GIT_LOG"] = str(git_log)
    env.pop("GITHUB_SHA", None)
    if sha is not None:
        env["GITHUB_SHA"] = sha
    if argv is None:
        argv = [str(GATE)] + ([sha] if (pass_sha and sha is not None) else [])
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
    finally:
        if log is not None:
            log.append(git_log.read_text() if git_log.exists() else "")
        shutil.rmtree(bindir.parent, ignore_errors=True)


class ExportKitGateTests(unittest.TestCase):
    def test_script_is_executable_with_shebang(self):
        self.assertTrue(os.access(GATE, os.X_OK), "scripts/export-kit-gate must be executable")
        self.assertTrue(GATE.read_text().startswith("#!"))

    def test_no_tags_proceeds(self):
        self.assertEqual(run_gate([]).returncode, 0)

    def test_lightweight_tag_at_sha_is_released(self):
        self.assertEqual(run_gate(LIGHTWEIGHT_AT_SHA).returncode, 1)

    def test_annotated_tag_at_sha_is_released(self):
        self.assertEqual(run_gate(ANNOTATED_AT_SHA).returncode, 1)

    def test_annotated_tag_at_other_commit_proceeds(self):
        self.assertEqual(run_gate(ANNOTATED_AT_OTHER).returncode, 0)

    def test_lightweight_tag_at_other_commit_proceeds(self):
        self.assertEqual(run_gate(LIGHTWEIGHT_AT_OTHER).returncode, 0)

    def test_non_kit_tag_at_sha_proceeds(self):
        self.assertEqual(run_gate(NON_KIT_TAG_AT_SHA).returncode, 0)

    def test_uppercase_sha_is_normalized(self):
        self.assertEqual(run_gate(LIGHTWEIGHT_AT_SHA, sha=SHA.upper()).returncode, 1)

    def test_short_sha_is_refused(self):
        self.assertEqual(run_gate([], sha=SHA[:12]).returncode, 2)

    def test_explicit_empty_sha_is_refused(self):
        result = run_gate(LIGHTWEIGHT_AT_SHA, sha="")
        self.assertEqual(result.returncode, 2)

    def test_origin_fallback_supplies_the_url(self):
        # The fake git answers `remote get-url origin`; reaching exit 1 (and
        # not the no-origin exit 2) proves the fallback URL was used.
        self.assertEqual(run_gate(LIGHTWEIGHT_AT_SHA, pass_sha=False).returncode, 1)

    def test_url_only_argument_uses_github_sha(self):
        # The usage line documents `scripts/export-kit-gate [sha] [repo-url]`,
        # and the workflow calls it with no arguments at all, so a lone URL
        # argument must not be mistaken for a SHA.
        argv = [str(GATE), URL]
        self.assertEqual(run_gate(LIGHTWEIGHT_AT_SHA, argv=argv).returncode, 1)
        self.assertEqual(run_gate([], argv=argv).returncode, 0)

    def test_url_only_argument_is_what_ls_remote_probes(self):
        # Exit 1 alone cannot distinguish "the argument URL was used" from "the
        # origin fallback was used", because the fake origin answers with the
        # same tags. Point origin at a *different* URL and check the recorded
        # ls-remote invocation: the documented form must win over the remote.
        log = []
        other = "https://github.com/noisefactorllc/other.git"
        result = run_gate(LIGHTWEIGHT_AT_SHA, argv=[str(GATE), URL],
                          origin_url=other, pass_sha=False, log=log)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(URL, "".join(log))
        self.assertNotIn(other, "".join(log))

    def test_two_arguments_pass_the_url_through(self):
        # `[sha] [repo-url]`: the explicit URL must reach ls-remote even when an
        # origin remote exists and points elsewhere.
        log = []
        other = "https://github.com/noisefactorllc/other.git"
        result = run_gate(LIGHTWEIGHT_AT_SHA, argv=[str(GATE), SHA, URL],
                          origin_url=other, pass_sha=False, log=log)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(URL, "".join(log))
        self.assertNotIn(other, "".join(log))

    def test_lone_argument_that_is_neither_sha_nor_url_is_refused(self):
        # Neither 40-hex nor URL-shaped: it must be treated as a SHA and
        # refused, not silently fall back to GITHUB_SHA or the origin remote.
        log = []
        result = run_gate(LIGHTWEIGHT_AT_SHA, argv=[str(GATE), "deadbeef"], log=log)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("not a full 40-hex SHA", result.stderr)
        self.assertEqual("".join(log), "", "no ls-remote may run for a bad SHA")

    def test_no_origin_and_no_url_fails_closed(self):
        result = run_gate([], sha=SHA, origin_url=None, pass_sha=False)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("origin", result.stderr)

    def test_missing_git_fails_closed(self):
        # `hermetic` keeps the real git off PATH: otherwise the ambient origin
        # remote of a normal clone satisfies the URL lookup, real `git ls-remote`
        # runs, and the "missing git" case is never exercised.
        result = run_gate(LIGHTWEIGHT_AT_SHA, with_git=False, hermetic=True)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("git is required", result.stderr)

    def test_origin_with_empty_url_fails_closed(self):
        # `git remote get-url origin` exits 0 and prints nothing when the remote
        # exists without a URL; `ls-remote ""` would then probe the filesystem.
        result = run_gate(LIGHTWEIGHT_AT_SHA, origin_url="", pass_sha=False)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("origin remote has no URL", result.stderr)

    def test_ls_remote_failure_fails_closed(self):
        self.assertEqual(run_gate(LIGHTWEIGHT_AT_SHA, git_rc=128).returncode, 2)


class ExportKitReservationTests(unittest.TestCase):
    def setUp(self):
        self.base = scratch_base()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.directory = self.base
        self.state = self.directory / "reservation"
        self.calls = self.directory / "calls"
        fake_gh = self.directory / "gh"
        # POST modes: fail (exit 1, no ref), write_then_fail (ref created, then
        # exit 1), silent_success (ref created, exit 0, empty body, as the API
        # does when `-f ref=` is rejected as "Validation Failed"), otherwise a
        # normal create that echoes the SHA.
        fake_gh.write_text("""#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_CALLS"
case "$*" in
  *'-X POST'*)
    if [ "$FAKE_POST_MODE" = fail ]; then exit 1; fi
    if [ -f "$FAKE_STATE" ]; then exit 1; fi
    printf '%s' "$FAKE_SHA" > "$FAKE_STATE"
    if [ "$FAKE_POST_MODE" = write_then_fail ]; then exit 1; fi
    if [ "$FAKE_POST_MODE" = silent_success ]; then exit 0; fi
    printf '%s\\n' "$FAKE_SHA"
    ;;
  *)
    if [ -f "$FAKE_STATE" ]; then cat "$FAKE_STATE"; else exit 1; fi
    ;;
esac
""")
        fake_gh.chmod(0o755)

    def run_reserve(self, *, sha=SHA, repo="noisefactorllc/noisemaker-for-touchdesigner",
                    post_mode="normal"):
        env = {**os.environ,
               "PATH": str(self.directory) + os.pathsep + os.environ["PATH"],
               "GITHUB_SHA": sha, "GITHUB_REPOSITORY": repo,
               "FAKE_SHA": sha, "FAKE_STATE": str(self.state),
               "FAKE_CALLS": str(self.calls), "FAKE_POST_MODE": post_mode}
        return subprocess.run([str(RESERVE)], capture_output=True, text=True,
                              env=env)

    def test_new_sha_is_reserved_once(self):
        result = self.run_reserve()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.state.read_text(), SHA)
        self.assertIn(f"refs/tags/export-kit-pending-{SHA}", self.calls.read_text())
        self.assertEqual(self.run_reserve().returncode, 1)

    def test_ambiguous_create_with_existing_exact_ref_skips_dispatch(self):
        result = self.run_reserve(post_mode="write_then_fail")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

    def test_lost_create_response_with_exact_ref_skips_dispatch(self):
        # gh exits 0 but prints nothing; only the verification read can prove
        # the ref exists, and a second dispatch must still be suppressed.
        result = self.run_reserve(post_mode="silent_success")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"already reserves {SHA}", result.stdout)

    def test_create_failure_without_ref_fails_closed(self):
        result = self.run_reserve(post_mode="fail")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

    def test_existing_ref_at_wrong_sha_fails_closed(self):
        self.state.write_text(OTHER)
        result = self.run_reserve()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

    def test_uppercase_sha_is_refused(self):
        result = self.run_reserve(sha=SHA.upper())
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse(self.calls.exists())

    def test_invalid_source_context_never_calls_api(self):
        for sha, repo in (("abc", "noisefactorllc/noisemaker-for-touchdesigner"),
                          (SHA, "other/repo")):
            with self.subTest(sha=sha, repo=repo):
                result = self.run_reserve(sha=sha, repo=repo)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertFalse(self.calls.exists())


if __name__ == "__main__":
    unittest.main()
