"""Member-path normalization and prefixing for the 2.x enum resolver.

Pins reference/01-dsl-frontend.md §8.3 (`enumPaths.js`) and the restatement in
reference/02-validator.md §6.6, as ported into
`td/noisemaker/compiler/lang/enum_paths.py` — the three helpers the validator
uses to turn `Member`/`Ident`/default text into an enum path and to qualify a
short member with its enum name:

  * `normalize_member_path`: `None`/empty -> `None`; sequence -> non-empty
    segments, *not* trimmed; string -> split on `.`, trim, drop empties;
    number -> `[JS String(n)]`; any other type -> `None`.
  * `path_starts_with`: empty prefix -> `True`, length guard element compare.
  * `apply_enum_prefix`: already-prefixed -> copy; else the *earliest* proper
    suffix of `prefix` (largest overlap) is prepended; else full prepend.

Non-vacuity, each mutation measured against this file: a `range(2, ...)` start
(drops the largest overlap), a reversing `range(len(prefix)-1, 0, -1)` start
(a deeper overlap wins on a multi-overlap prefix), a list branch that trims, a
string branch that keeps empty segments, a dropped length guard, and returning
the caller's own list instead of a copy. A `len(prefix)+1` loop bound is *not*
observable here: an empty suffix always matches and prepends the whole prefix,
which is behaviourally the full-prepend fallback.

Python stdlib unittest only; no TouchDesigner, no node.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang import enum_paths  # noqa: E402


class NormalizeMemberPathTest(unittest.TestCase):
    def test_none_and_empty_string_are_none(self):
        self.assertIsNone(enum_paths.normalize_member_path(None))
        self.assertIsNone(enum_paths.normalize_member_path(''))
        self.assertIsNone(enum_paths.normalize_member_path('   '))
        self.assertIsNone(enum_paths.normalize_member_path('...'))

    def test_string_splits_and_trims(self):
        self.assertEqual(enum_paths.normalize_member_path('a'), ['a'])
        self.assertEqual(enum_paths.normalize_member_path('a.b.c'), ['a', 'b', 'c'])
        self.assertEqual(enum_paths.normalize_member_path(' a . b '), ['a', 'b'])
        self.assertEqual(enum_paths.normalize_member_path('a..b'), ['a', 'b'])
        self.assertEqual(enum_paths.normalize_member_path('.a.'), ['a'])

    def test_sequence_keeps_segments_untrimmed(self):
        self.assertEqual(enum_paths.normalize_member_path([' a ', 'b']), [' a ', 'b'])
        self.assertEqual(enum_paths.normalize_member_path(['a', '', 'b']), ['a', 'b'])
        self.assertEqual(enum_paths.normalize_member_path(('a', 'b')), ['a', 'b'])

    def test_empty_sequence_is_none(self):
        self.assertIsNone(enum_paths.normalize_member_path([]))
        self.assertIsNone(enum_paths.normalize_member_path(['', '']))
        self.assertIsNone(enum_paths.normalize_member_path(()))

    def test_number_becomes_one_string_segment(self):
        # reference/01 §8.3 and reference/02 §6.6: number -> [String(n)].
        self.assertEqual(enum_paths.normalize_member_path(5), ['5'])
        self.assertEqual(enum_paths.normalize_member_path(0), ['0'])
        self.assertEqual(enum_paths.normalize_member_path(-2), ['-2'])
        self.assertEqual(enum_paths.normalize_member_path(5.0), ['5'])
        self.assertEqual(enum_paths.normalize_member_path(1.5), ['1.5'])

    def test_other_types_are_none(self):
        self.assertIsNone(enum_paths.normalize_member_path({'a': 1}))
        self.assertIsNone(enum_paths.normalize_member_path(True))
        self.assertIsNone(enum_paths.normalize_member_path(object()))


class PathStartsWithTest(unittest.TestCase):
    def test_empty_prefix_matches_everything(self):
        self.assertTrue(enum_paths.path_starts_with(['a'], []))
        self.assertTrue(enum_paths.path_starts_with([], []))
        self.assertTrue(enum_paths.path_starts_with(None, []))

    def test_length_guard(self):
        self.assertFalse(enum_paths.path_starts_with(['o'], ['o', 'foo']))
        self.assertFalse(enum_paths.path_starts_with([], ['o']))
        self.assertFalse(enum_paths.path_starts_with(None, ['o']))

    def test_element_compare(self):
        self.assertTrue(enum_paths.path_starts_with(['o', 'foo'], ['o']))
        self.assertTrue(enum_paths.path_starts_with(['o', 'foo'], ['o', 'foo']))
        self.assertFalse(enum_paths.path_starts_with(['x', 'foo'], ['o']))
        self.assertFalse(enum_paths.path_starts_with(['o', 'bar'], ['o', 'foo']))


class ApplyEnumPrefixTest(unittest.TestCase):
    def test_already_prefixed_returns_copy(self):
        path = ['oscKind', 'sine']
        out = enum_paths.apply_enum_prefix(path, ['oscKind'])
        self.assertEqual(out, ['oscKind', 'sine'])
        self.assertIsNot(out, path)
        out.append('mutated')
        self.assertEqual(path, ['oscKind', 'sine'])

    def test_full_prepend_when_no_overlap(self):
        self.assertEqual(
            enum_paths.apply_enum_prefix(['o', 'foo'], ['oscKind']),
            ['oscKind', 'o', 'foo'])

    def test_proper_suffix_overlap_splices(self):
        self.assertEqual(
            enum_paths.apply_enum_prefix(['rgb', 'space', 'srgb'], ['color', 'rgb', 'space']),
            ['color', 'rgb', 'space', 'srgb'])

    def test_earliest_suffix_wins(self):
        # i=1 (largest overlap) must win over the i=2 suffix ['bar'].
        self.assertEqual(
            enum_paths.apply_enum_prefix(['rgb', 'space'], ['color', 'rgb', 'space']),
            ['color', 'rgb', 'space'])

    def test_earliest_suffix_wins_on_multi_overlap_prefix(self):
        # Both proper suffixes match: i=1 suffix ['a','a'] (overlap 2), i=2
        # suffix ['a'] (overlap 1). Iterating i=1.. splices prefix[0:1] and
        # yields ['x','a','a','c']; iterating i=len(prefix)-1.. splices
        # prefix[0:2] and yields ['x','a','a','a','c'].
        self.assertEqual(
            enum_paths.apply_enum_prefix(['a', 'a', 'c'], ['x', 'a', 'a']),
            ['x', 'a', 'a', 'c'])

    def test_suffix_equal_to_whole_path(self):
        self.assertEqual(
            enum_paths.apply_enum_prefix(['c'], ['a', 'b', 'c']),
            ['a', 'b', 'c'])

    def test_prefix_longer_than_path_without_overlap(self):
        self.assertEqual(
            enum_paths.apply_enum_prefix(['a', 'b'], ['x', 'y', 'z']),
            ['x', 'y', 'z', 'a', 'b'])

    def test_empties(self):
        self.assertEqual(enum_paths.apply_enum_prefix([], ['x']), [])
        self.assertIsNone(enum_paths.apply_enum_prefix(None, ['x']))
        self.assertEqual(enum_paths.apply_enum_prefix(['a'], []), ['a'])
        self.assertEqual(enum_paths.apply_enum_prefix(['a'], None), ['a'])

    def test_prefix_not_mutated(self):
        prefix = ['color', 'rgb', 'space']
        out = enum_paths.apply_enum_prefix(['rgb', 'space'], prefix)
        out.append('x')
        self.assertEqual(prefix, ['color', 'rgb', 'space'])
        self.assertEqual(out, ['color', 'rgb', 'space', 'x'])


if __name__ == '__main__':
    unittest.main()
