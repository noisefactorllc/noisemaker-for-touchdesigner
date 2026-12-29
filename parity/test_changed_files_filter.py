"""Unit tests for the NM_CHANGED_FILES selection logic.

scripts/test filters the engine-free checks to the tests and DSL programs that
exercise the changed paths. The selection lives in parity/nm_changed_files.py so
these unit tests can hold the mapping itself to its contract, including the rule
that routes a changed shader program to the shader-contract suite.

Probe paths are built from joined components so neither the full paths nor
their parent-directory tokens appear as literals in this file: a literal token
in test source would make this module select itself through the very content
rule it is testing.
"""
import glob
import os
import unittest

# Run as a file (`python3 -m unittest parity/test_changed_files_filter.py`) the
# suite directory is not on sys.path, so the sibling module must be reachable
# without relying on the caller's working directory (scripts/test inserts
# 'parity' itself before discovering).
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in os.sys.path:
    os.sys.path.insert(0, _HERE)

import nm_changed_files  # noqa: E402

SHADER_PROGRAM = '/'.join(['td', 'noisemaker', 'shaders', 'effects',
                           'synth', 'shape']) + '/shape' + '.frag'
PROBE_PROGRAM = '/'.join(['td', 'noisemaker', 'shaders', 'effects',
                          'probe']) + '/none' + '.frag'
UNMATCHED = '/'.join(['docs', 'x']) + '/unmatched' + '.xyz'


class TestRelevantTestModules(unittest.TestCase):
    def test_changed_shader_selects_the_shader_contract_suite(self):
        self.assertEqual(
            nm_changed_files.find_relevant_test_modules([SHADER_PROGRAM]),
            ['test_shader_contract'])

    def test_changed_test_module_selects_itself(self):
        self.assertEqual(
            nm_changed_files.find_relevant_test_modules(['parity/test_td_' + 'backend.py']),
            ['test_td_backend'])

    def test_changed_script_selects_the_suite_that_reads_it(self):
        script = '/'.join(['parity']) + '/' + 'run' + '.sh'
        selected = nm_changed_files.find_relevant_test_modules([script]) or []
        self.assertIn('test_harness_contract', selected)

    def test_unmatched_paths_select_nothing(self):
        self.assertIsNone(
            nm_changed_files.find_relevant_test_modules([UNMATCHED]))

    def test_shader_and_unmatched_change_select_the_shader_suite(self):
        self.assertEqual(
            nm_changed_files.find_relevant_test_modules([SHADER_PROGRAM, UNMATCHED]),
            ['test_shader_contract'])

    def test_shader_root_path_outside_the_converted_tree_selects_the_suite(self):
        # Any converted-program path routes to the contract suite; a path under
        # the shader root that names no real program still selects it, and
        # nothing else can name it.
        self.assertEqual(
            nm_changed_files.find_relevant_test_modules([PROBE_PROGRAM]),
            ['test_shader_contract'])


class TestGatePrograms(unittest.TestCase):
    def test_no_changed_paths_select_the_whole_corpus(self):
        self.assertGreater(
            len(nm_changed_files.select_gate_programs([])), 0)

    def test_changed_shader_selects_no_dsl_program(self):
        self.assertEqual(
            nm_changed_files.select_gate_programs([SHADER_PROGRAM]),
            [])

    def test_changed_gate_runner_selects_every_program(self):
        self.assertEqual(
            nm_changed_files.select_gate_programs(['scripts/' + 'test']),
            nm_changed_files.select_gate_programs([]))

    def test_changed_dsl_program_runs_on_itself(self):
        self.assertEqual(
            nm_changed_files.select_gate_programs(['parity/programs/adjust' + '.dsl']),
            ['parity/programs/adjust' + '.dsl'])

    def test_effect_definition_selects_only_its_own_call_sites(self):
        # `roll` and `sine` are prefixes of `scroll` and `tetraCosine`: a bare
        # substring test would run `scroll.dsl` for a changed `roll.json` and
        # every `tetraCosine` corpus program for a changed `sine.json`.
        roll = '/'.join(['td', 'noisemaker', 'effects', 'synth', 'roll']) + '.json'
        self.assertEqual(nm_changed_files.select_gate_programs([roll]), [])
        sine = '/'.join(['td', 'noisemaker', 'effects', 'filter', 'sine']) + '.json'
        self.assertEqual(
            nm_changed_files.select_gate_programs([sine]),
            ['parity/programs/sine' + '.dsl'])

    def test_effect_definition_matches_a_call_but_not_a_suffix(self):
        # A program that calls the effect in a chain selects it even when the
        # effect is not the last step; a longer identifier ending in the same
        # letters does not.
        effect = '/'.join(['td', 'noisemaker', 'effects', 'filter', 'halftone']) + '.json'
        selected = nm_changed_files.select_gate_programs([effect])
        self.assertIn('parity/programs/halftone' + '.dsl', selected)
        self.assertNotIn('parity/programs/sine' + '.dsl', selected)

    def test_non_json_under_effects_selects_no_dsl_program(self):
        doc = '/'.join(['td', 'noisemaker', 'effects', 'filter', 'halftone']) + '.md'
        self.assertEqual(nm_changed_files.select_gate_programs([doc]), [])

    def test_effect_definition_routes_to_the_definition_validators(self):
        effect = '/'.join(['td', 'noisemaker', 'effects', 'filter', 'halftone']) + '.json'
        selected = nm_changed_files.find_relevant_test_modules([effect])
        self.assertIn('test_effect_validator', selected)
        self.assertNotIn('test_changed_files_filter', selected)

    def test_blank_changed_entry_selects_nothing(self):
        # The empty string is a substring of every file, so an unchecked blank
        # entry (a trailing newline in NM_CHANGED_FILES) selected all modules.
        # A blank entry names no path, and dropping it must not hide the real
        # ones beside it.
        self.assertIsNone(nm_changed_files.find_relevant_test_modules(['']))
        self.assertEqual(
            nm_changed_files.find_relevant_test_modules(['', SHADER_PROGRAM]),
            ['test_shader_contract'])


if __name__ == '__main__':
    unittest.main()
