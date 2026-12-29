#!/usr/bin/env python3
"""`migration <revision>` header directive in the 2.x port.

The reference front end (shaders/src/lang/parser.js:829-860) recognizes
`migration` as a header directive only when the next token -- after any
comments -- is neither `(` nor `.`, accepts a whole revision from 1 to
4294967295, allows trailing semicolons and comments between the keyword and the
value, and reports every failure as P013 in a fixed guard order: duplicate,
then placement after a body statement, then position relative to `search`, and
only then the revision value.

Every expected message, code and location below was read back from a probe run
of the port itself, so these tests pin observed behaviour rather than guessing
columns.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.lang import lexer, parser                 # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry   # noqa: E402

HEAD = 'search synth\n'
BODY = 'noise().write(o0)\n'
BOUNDS = 'The migration revision must be a whole number from 1 to 4294967295'


def _registry():
    return EffectRegistry.load_from_directory()


def _failure(src):
    """Parse `src` and return (message, code, line, col) of the raised error."""
    try:
        parser.parse(lexer.lex(src), _registry())
    except DslSyntaxError as err:
        diagnostic = err.diagnostic
        if diagnostic is None:
            raise AssertionError('error carries no diagnostic for %r' % src)
        return (diagnostic['message'], diagnostic['code'], err.line, err.col)
    raise AssertionError('expected a diagnostic for %r' % src)


def _migration(src):
    """Parse `src` and return the `migration` directive node (or None)."""
    program = parser.parse(lexer.lex(src), _registry())
    return program.get('migration')


class MigrationRevisionBoundsTests(unittest.TestCase):
    def test_whole_revisions_inside_the_bounds_parse(self):
        cases = [
            ('lower bound', 'migration 1', 1),
            ('typical', 'migration 42', 42),
            ('upper bound', 'migration 4294967295', 4294967295),
            ('two semicolons', 'migration 2;;', 2),
            ('semicolon on its own line', 'migration 2\n;', 2),
            ('CRLF', 'migration 3\r', 3),
        ]
        for name, text, value in cases:
            src = HEAD + text if text.endswith('\r') else HEAD + text + '\n'
            with self.subTest(case=name):
                directive = _migration(src + BODY)
                self.assertEqual(value, directive['value'])
                # The loc points at the keyword, not the revision.
                self.assertEqual({'line': 2, 'col': 1}, directive['loc'])

    def test_comments_between_keyword_and_revision(self):
        cases = [
            ('line comment', 'migration // note\n3\n', 3),
            ('block comment', 'migration /* note */ 3\n', 3),
            ('block then line', 'migration /*a*/ //b\n7\n', 7),
        ]
        for name, text, value in cases:
            with self.subTest(case=name):
                directive = _migration(HEAD + text + BODY)
                self.assertEqual(value, directive['value'])
                self.assertEqual({'line': 2, 'col': 1}, directive['loc'])

    def test_out_of_bounds_revisions_report_p013_at_the_value(self):
        # `0`, a negative, one past the bound, a fraction and a non-number all
        # report at the offending token, which starts in column 11 of line 2.
        cases = [
            ('zero', 'migration 0\n'),
            ('negative', 'migration -1\n'),
            ('past upper bound', 'migration 4294967296\n'),
            ('fraction', 'migration 1.5\n'),
            ('identifier', 'migration abc\n'),
        ]
        for name, text in cases:
            with self.subTest(case=name):
                message, code, line, col = _failure(HEAD + text + BODY)
                self.assertEqual('P013', code)
                self.assertEqual((2, 11), (line, col))
                self.assertEqual('%s at line 2 col 11' % BOUNDS, message)

    def test_missing_revision_reports_p013_wherever_the_next_token_is(self):
        cases = [
            ('next line', HEAD + 'migration\n' + BODY, 3, 1),
            ('end of input', HEAD + 'migration', 2, 10),
        ]
        for name, src, line, col in cases:
            with self.subTest(case=name):
                message, code, got_line, got_col = _failure(src)
                self.assertEqual('P013', code)
                self.assertEqual((line, col), (got_line, got_col))
                self.assertEqual('%s at line %d col %d' % (BOUNDS, line, col), message)


class MigrationDirectiveShapeTests(unittest.TestCase):
    def test_call_and_member_forms_are_not_directives(self):
        # `migration()` is an ordinary call; `migration.foo` is not a directive.
        self.assertIsNone(_migration(HEAD + 'migration()\n' + BODY))
        # Once comments are skipped a following '(' also disqualifies it.
        message, code, line, col = _failure(HEAD + 'migration /*x*/ ()\n' + BODY)
        self.assertEqual('P001', code)
        self.assertEqual((2, 11), (line, col))
        self.assertEqual("Expect '(' at line 2 col 11", message)
        message, code, line, col = _failure(HEAD + 'migration.foo\n' + BODY)
        self.assertEqual('P001', code)
        self.assertEqual((2, 10), (line, col))
        self.assertEqual("Expect '(' at line 2 col 10", message)

    def test_migration_is_still_an_ordinary_identifier(self):
        directives = [
            HEAD + 'let migration = 1\nnoise(migration).write(o0)\n',
            HEAD + 'migration()\n' + BODY,
        ]
        for src in directives:
            with self.subTest(src=src):
                self.assertIsNone(_migration(src))

    def test_directive_coexists_with_the_other_header_directives(self):
        directive = _migration(HEAD + 'seed 7\ngamut p3\nmigration 2\nshaders 1.0\n' + BODY)
        self.assertEqual(2, directive['value'])
        self.assertEqual({'line': 4, 'col': 1}, directive['loc'])


class MigrationGuardOrderTests(unittest.TestCase):
    def test_duplicate_wins_over_every_later_guard(self):
        cases = [
            ('valid second value', HEAD + 'migration 2\nmigration 3\n' + BODY, 3, 1),
            ('invalid second value', HEAD + 'migration 2\nmigration 0\n' + BODY, 3, 1),
            ('comment before the repeat', HEAD + 'migration 2\n// x\nmigration 3\n' + BODY, 4, 1),
            ('after a body statement', HEAD + 'migration 2\n' + BODY + 'migration 3\n', 4, 1),
        ]
        for name, src, line, col in cases:
            with self.subTest(case=name):
                message, code, got_line, got_col = _failure(src)
                self.assertEqual('P013', code)
                self.assertEqual((line, col), (got_line, got_col))
                self.assertEqual('Only one migration directive is allowed per program '
                                 'at line %d col %d' % (line, col), message)

    def test_placement_wins_over_search_order_and_revision(self):
        # A body statement with no `search` at all, and an invalid revision:
        # both are the placement error, at the keyword.
        cases = [
            ('body, no search, invalid value', 'noise().write(o0)\nmigration 0\n', 2),
            ('body, no search, valid value', 'noise().write(o0)\nmigration 2\n', 2),
            ('body after search, invalid value', HEAD + BODY + 'migration 0\n', 3),
        ]
        for name, src, line in cases:
            with self.subTest(case=name):
                message, code, got_line, got_col = _failure(src)
                self.assertEqual('P013', code)
                self.assertEqual((line, 1), (got_line, got_col))
                self.assertEqual("'migration' directive must appear before other "
                                 'statements at line %d col 1' % line, message)

    def test_search_order_wins_over_revision(self):
        cases = [
            ('before search, invalid value', 'migration 0\nsearch synth\n' + BODY),
            ('before search, valid value', 'migration 2\nsearch synth\n' + BODY),
            ('comment between', 'migration /*x*/ 0\nsearch synth\n' + BODY),
        ]
        for name, src in cases:
            with self.subTest(case=name):
                message, code, line, col = _failure(src)
                self.assertEqual('P013', code)
                self.assertEqual((1, 1), (line, col))
                self.assertEqual("'migration' directive must follow the search "
                                 'directive at line 1 col 1', message)

    def test_seed_and_migration_order_are_independent(self):
        # `migration` may precede `seed`; each keeps its own code.
        directive = _migration(HEAD + 'migration 2\nseed 1\n' + BODY)
        self.assertEqual(2, directive['value'])

    def test_diagnostics_repeat_identically_across_runs(self):
        sources = [
            HEAD + 'migration 0\n' + BODY,
            HEAD + 'migration 2\nmigration 3\n' + BODY,
            'migration 2\nsearch synth\n' + BODY,
            HEAD + BODY + 'migration 2\n',
            HEAD + 'migration\n' + BODY,
        ]
        for src in sources:
            with self.subTest(src=src):
                first = _failure(src)
                self.assertEqual(first, _failure(src))
                self.assertEqual(first, _failure(src))


if __name__ == '__main__':
    unittest.main()
