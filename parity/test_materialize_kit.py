"""Contract tests for tools/materialize_kit.py (--git-source kit mode).

The suites are offline: they build a throwaway repository in a temp directory
and read it by commit, so they need no network, no reference checkout and no
upstream history. The fixture is a miniature of the real tree (compat effect
definitions under td/noisemaker/effects, shaders, a LICENSE, the kit template
and integrate.py), plus the awkward names the real tree can grow: a
non-ASCII path, a name ending in ".json.json", and a definition directly
under effects/.
"""
import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                'tools'))
import materialize_kit  # noqa: E402

CONFIG = {'compat': {'mode': 'list', 'excludeNames': ['media', 'scope', 'spectrum']}}

# export path -> bytes, for the kit-mode files a served export has.
FIXTURE_FILES = {
    'td/noisemaker/runtime/nm_renderer.py': b'# renderer\n',
    'td/noisemaker/effects/synth/solid.json': b'{"name": "solid"}',
    'td/noisemaker/effects/synth/media.json': b'{"name": "media"}',
    'td/noisemaker/effects/vj/caf\xe9.json': b'{"name": "cafe"}',
    'td/noisemaker/effects/vj/json.json': b'{"name": "json"}',
    'td/noisemaker/effects/vj/scope.json': b'{"name": "scope"}',
    'td/noisemaker/effects/unnamespaced.json': b'{"name": "unnamespaced"}',
    'td/noisemaker/effects/README.md': b'not an effect\n',
    'td/noisemaker/shaders/effects/synth/solid.frag': b'void main() {}\n',
    'td/noisemaker/shaders/include/common.frag': b'// common\n',
    'export-kit/kit.config.json': json.dumps(CONFIG).encode(),
    'export-kit/kit/README.template.md':
        b'td {{NM_PROGRAM_NAME}} {{NM_ENGINE_VERSION}} {{NM_EFFECT_LIST}}\n',
    'export-kit/kit/integrate.py': b'# integrate\n',
    'LICENSE': b'MIT notice\n',
}
PROGRAM = b'program: {}\n'   # kept as bytes so a CRLF program survives the round trip


def build_fixture(root, overrides=None):
    """Commit FIXTURE_FILES into a new repository at root; return its sha."""
    root = pathlib.Path(root)
    root.mkdir(parents=True, exist_ok=True)
    for rel, data in dict(FIXTURE_FILES, **(overrides or {})).items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com',
               GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.com')
    run = lambda *args: subprocess.run(['git'] + list(args), cwd=str(root), env=env,
                                       capture_output=True, check=True)
    run('init', '--quiet')
    run('add', '--all')
    run('commit', '--quiet', '--message', 'fixture')
    return run('rev-parse', 'HEAD').stdout.decode().strip()


class GitFixture(unittest.TestCase):
    """A committed fixture repository and the reference root the kit vendors from."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.repo = pathlib.Path(cls.tmp.name) / 'repo'
        cls.sha = build_fixture(cls.repo)
        cls.reference = pathlib.Path(cls.tmp.name) / 'reference'
        cls.reference.mkdir()
        (cls.reference / 'LICENSE').write_bytes(b'MIT notice\n')

    def inventory(self, sha=None):
        # The tool reads this repository with git, from the working directory.
        with contextlib.chdir(self.repo):
            return materialize_kit.build_git_inventory(sha or self.sha, str(self.reference))

    def run_main(self, dest, program, sha, effects='synth/solid', repo=None):
        program_path = pathlib.Path(self.tmp.name) / 'program.dsl'
        program_path.write_bytes(program)
        argv = sys.argv
        sys.argv = ['materialize_kit.py', str(dest), '--program', str(program_path),
                    '--program-name', 'Fixture', '--engine-version', '2.0.0',
                    '--effects', effects, '--git-source', sha,
                    '--reference-root', str(self.reference)]
        try:
            with contextlib.chdir(repo or self.repo), \
                    contextlib.redirect_stdout(io.StringIO()):
                materialize_kit.main()
        finally:
            sys.argv = argv


class TestGitInventory(GitFixture):

    def test_compat_ids_are_namespace_slash_func(self):
        _, ids = self.inventory()
        self.assertEqual(ids, ['synth/solid', 'vj/caf\xe9', 'vj/json'])
        self.assertEqual(len(set(ids)), len(ids))

    def test_only_a_trailing_json_is_an_extension(self):
        # 'json.json' keeps its stem 'json'; 'a.b.json' would be 'a.b', not 'a'.
        _, ids = self.inventory()
        self.assertIn('vj/json', ids)
        self.assertNotIn('vj/', ids)
        self.assertNotIn('vj/json/', ids)

    def test_excluded_names_are_bare_funcs(self):
        _, ids = self.inventory()
        for name in ('media', 'scope', 'spectrum'):
            self.assertNotIn('synth/%s' % name, ids)
            self.assertNotIn('vj/%s' % name, ids)
            self.assertNotIn(name, ids)

    def test_a_definition_without_a_namespace_is_not_an_id(self):
        _, ids = self.inventory()
        self.assertNotIn('unnamespaced', ids)
        self.assertNotIn('/', ids)
        self.assertNotIn('', ids)
        self.assertNotIn('unnamespaced/', ids)

    def test_non_ascii_paths_are_read_as_utf8(self):
        files, ids = self.inventory()
        self.assertIn('vj/caf\xe9', ids)
        self.assertIn('engine/noisemaker/effects/vj/caf\xe9.json', files)
        with contextlib.chdir(self.repo):
            self.assertEqual(
                materialize_kit.git_bytes(self.sha, 'td/noisemaker/effects/vj/caf\xe9.json'),
                FIXTURE_FILES['td/noisemaker/effects/vj/caf\xe9.json'])

    def test_path_mappings_match_the_served_shape(self):
        files, _ = self.inventory()
        for path in ('engine/noisemaker/runtime/nm_renderer.py',
                     'shaders/effects/synth/solid.frag',
                     'shaders/include/common.frag',
                     'LICENSES/noisemaker-for-touchdesigner-LICENSE.txt',
                     'README.template.md', 'integrate.py'):
            self.assertIn(path, files)
        # The engine subtree carries its own copy of the shaders too.
        self.assertIn('engine/noisemaker/shaders/effects/synth/solid.frag', files)
        # compat.json is synthesized in main(), not a repository file; the MIT
        # notice is vendored from the reference checkout, not this repository.
        self.assertIsNone(files['compat.json'])
        self.assertEqual(files['README.template.md'], 'git:export-kit/kit/README.template.md')
        self.assertEqual(files['integrate.py'], 'git:export-kit/kit/integrate.py')
        self.assertTrue(files['LICENSES/noisemaker-MIT.txt'].startswith('@reference:'))
        self.assertTrue(files['LICENSES/noisemaker-for-touchdesigner-LICENSE.txt'].startswith('git:'))

    def test_a_path_that_is_not_utf8_is_refused_by_name(self):
        # git_ls decodes UTF-8 strictly. A tree with a non-UTF-8 path would
        # otherwise raise a bare UnicodeDecodeError from deep in the inventory
        # pass, so the tool names the offending path instead.
        repo = pathlib.Path(self.tmp.name) / 'repo-bytes'
        path = repo / os.fsdecode(b'td/noisemaker/effects/vj/lat\xe9in1.json')
        path.parent.mkdir(parents=True)
        path.write_bytes(b'{}')
        (repo / 'export-kit').mkdir()
        (repo / 'export-kit' / 'kit.config.json').write_bytes(b'{"compat": {"excludeNames": []}}')
        (repo / 'LICENSE').write_bytes(b'MIT notice\n')
        env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com',
                   GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.com')
        run = lambda *args: subprocess.run(['git'] + list(args), cwd=str(repo), env=env,
                                           capture_output=True, check=True)
        run('init', '--quiet')
        run('add', '--all')
        run('commit', '--quiet', '--message', 'fixture')
        sha = run('rev-parse', 'HEAD').stdout.decode().strip()
        with contextlib.chdir(repo):
            with self.assertRaises(SystemExit) as raised:
                materialize_kit.build_git_inventory(sha, str(self.reference))
        self.assertIn('not valid UTF-8', str(raised.exception))

    def test_a_definition_named_only_json_is_not_an_id(self):
        # 'vj/.json' has a stem of '' once the extension is removed, so it has
        # a namespace but no func: it must not become the id 'vj/' or 'vj'.
        repo = pathlib.Path(self.tmp.name) / 'repo-dot'
        sha = build_fixture(repo, {'td/noisemaker/effects/vj/.json': b'{"name": "dot"}'})
        with contextlib.chdir(repo):
            _, ids = materialize_kit.build_git_inventory(sha, str(self.reference))
        self.assertNotIn('vj/', ids)
        self.assertNotIn('vj', ids)
        self.assertNotIn('', ids)
        self.assertEqual(ids, ['synth/solid', 'vj/caf\xe9', 'vj/json'])
        self.assertEqual(len(set(ids)), len(ids))

    def test_compat_json_is_the_served_shape(self):
        _, ids = self.inventory()
        blob = materialize_kit.compat_json_bytes({'mode': 'list', 'effects': ids})
        self.assertEqual(json.loads(blob), {'mode': 'list', 'effects': ids})
        self.assertTrue(blob.endswith(b'\n}\n'))


class TestGitSourceKit(GitFixture):
    """main() in --git-source mode, end to end, offline."""

    def test_git_source_materializes_every_inventory_entry(self):
        dest = pathlib.Path(self.tmp.name) / 'kit'
        self.run_main(dest, PROGRAM, self.sha)
        summary = json.loads((dest / 'materialize-summary.json').read_text())
        self.assertEqual(summary['mode'], 'git-source')
        self.assertEqual(summary['kit_version'], 'source-history:%s' % self.sha)
        self.assertEqual(summary['matches'], summary['materialized'])
        self.assertEqual(summary['skipped'], [])
        self.assertEqual(summary['mismatches'], [])
        self.assertGreater(summary['materialized'], 0)
        self.assertTrue((dest / 'engine' / 'noisemaker' / 'effects' / 'vj' / 'caf\xe9.json').is_file())
        compat = json.loads((dest / 'compat.json').read_text())
        self.assertEqual(compat['effects'], ['synth/solid', 'vj/caf\xe9', 'vj/json'])

    def test_program_dsl_round_trips_its_bytes(self):
        crlf = b'program: {}\r\n// caf\xc3\xa9\r\n'
        dest = pathlib.Path(self.tmp.name) / 'kit-crlf'
        self.run_main(dest, crlf, self.sha)
        self.assertEqual((dest / 'program.dsl').read_bytes(), crlf)
        row = json.loads((dest / 'materialize-summary.json').read_text())['injected_not_served']['program.dsl']
        self.assertEqual(row['bytes'], len(crlf))
        self.assertEqual(row['sha256'], materialize_kit.sha256(crlf))

    def test_a_non_utf8_program_is_not_re_encoded(self):
        # A DSL saved in a legacy encoding must not be decoded as UTF-8 (which
        # would raise) or silently rewritten; it is user bytes end to end.
        latin1 = b'// caf\xe9 latin1\n'
        dest = pathlib.Path(self.tmp.name) / 'kit-latin1'
        self.run_main(dest, latin1, self.sha)
        self.assertEqual((dest / 'program.dsl').read_bytes(), latin1)
        row = json.loads((dest / 'materialize-summary.json').read_text())['injected_not_served']['program.dsl']
        self.assertEqual(row['sha256'], materialize_kit.sha256(latin1))
        self.assertEqual(row['bytes'], len(latin1))

    def test_readme_and_export_json_are_rendered_not_served(self):
        dest = pathlib.Path(self.tmp.name) / 'kit-readme'
        self.run_main(dest, PROGRAM, self.sha, effects='synth/solid, vj/json')
        readme = (dest / 'README.md').read_text()
        self.assertEqual(readme, 'td Fixture 2.0.0 synth/solid, vj/json\n')
        self.assertNotIn('{{', readme)
        self.assertEqual(json.loads((dest / 'noisedeck-export.json').read_text()),
                         {'program': 'Fixture', 'exported_at': 'not-served',
                          'engine': '2.0.0', 'source': self.sha})
        summary = json.loads((dest / 'materialize-summary.json').read_text())
        injected = summary['injected_not_served']
        self.assertEqual(sorted(injected), ['README.md', 'noisedeck-export.json', 'program.dsl'])
        self.assertEqual(injected['README.md']['bytes'], len(readme.encode('utf-8')))
        for row in injected.values():
            self.assertGreater(row['bytes'], 0)

    def test_an_unresolved_placeholder_is_refused(self):
        repo = pathlib.Path(self.tmp.name) / 'repo-bad'
        sha = build_fixture(repo, {'export-kit/kit/README.template.md':
                                   b'{{NM_PROGRAM_NAME}} {{NM_UNKNOWN}}\n'})
        dest = pathlib.Path(self.tmp.name) / 'kit-bad'
        with self.assertRaises(SystemExit):
            self.run_main(dest, PROGRAM, sha, repo=repo)
        self.assertFalse((dest / 'README.md').exists())


if __name__ == '__main__':
    unittest.main()
