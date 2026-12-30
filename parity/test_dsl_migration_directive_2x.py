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

from noisemaker.compiler.lang import lexer, parser, validator      # noqa: E402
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


class MigrationRevisionLexicalTests(unittest.TestCase):
    def test_leading_zeros_preserve_the_value_and_the_bound(self):
        cases = [
            ('padded small revision', '0000000007', 7),
            ('padded upper bound', '0' * 40 + '4294967295', 4294967295),
        ]
        for name, text, value in cases:
            with self.subTest(case=name):
                directive = _migration(HEAD + 'migration ' + text + '\n' + BODY)
                self.assertEqual(value, directive['value'])
                self.assertIs(int, type(directive['value']))

    def test_padding_does_not_widen_the_accepted_range(self):
        cases = [
            ('bare zeros', '00'),
            ('padded past upper bound', '0' * 40 + '4294967296'),
            ('400 digits', '9' * 400),
        ]
        for name, text in cases:
            with self.subTest(case=name):
                message, code, line, col = _failure(
                    HEAD + 'migration ' + text + '\n' + BODY)
                self.assertEqual('P013', code)
                self.assertEqual((2, 11), (line, col))
                self.assertEqual('%s at line 2 col 11' % BOUNDS, message)

    def test_non_decimal_literal_forms_are_rejected_at_the_value(self):
        # Only a plain decimal whole-number token is a revision: an exponent,
        # hex, a fraction, a sign or a leading dot all fail at column 11.
        for text in ('1e3', '0x10', '2.0', '.5', '+2', '-0'):
            with self.subTest(value=text):
                message, code, line, col = _failure(
                    HEAD + 'migration ' + text + '\n' + BODY)
                self.assertEqual('P013', code)
                self.assertEqual((2, 11), (line, col))
                self.assertEqual('%s at line 2 col 11' % BOUNDS, message)

    def test_a_semicolon_before_the_revision_is_not_skipped(self):
        # Trailing semicolons are allowed; a semicolon *before* the revision is
        # not skipped and becomes the offending token itself.
        cases = [
            ('plain', 'migration ;3\n', 11),
            ('several', 'migration ;;;\n', 11),
            ('after a block comment', 'migration /*c*/ ;3\n', 17),
        ]
        for name, text, col in cases:
            with self.subTest(case=name):
                message, code, line, got_col = _failure(HEAD + text + BODY)
                self.assertEqual('P013', code)
                self.assertEqual((2, col), (line, got_col))
                self.assertEqual('%s at line 2 col %d' % (BOUNDS, col), message)

    def test_a_comment_at_end_of_input_locates_the_missing_revision(self):
        cases = [
            ('line comment', HEAD + 'migration //c', 14),
            ('block comment', HEAD + 'migration /*x*/', 16),
        ]
        for name, src, col in cases:
            with self.subTest(case=name):
                message, code, line, got_col = _failure(src)
                self.assertEqual('P013', code)
                self.assertEqual((2, col), (line, got_col))
                self.assertEqual('%s at line 2 col %d' % (BOUNDS, col), message)


class MigrationMultilineCommentTests(unittest.TestCase):
    def test_a_block_comment_spanning_lines_moves_the_error_location_only(self):
        directive = _migration(HEAD + 'migration /*\n\n*/ 2\n' + BODY)
        self.assertEqual(2, directive['value'])
        self.assertEqual({'line': 2, 'col': 1}, directive['loc'])
        message, code, line, col = _failure(HEAD + 'migration /*\n\n*/ 0\n' + BODY)
        self.assertEqual('P013', code)
        self.assertEqual((4, 4), (line, col))
        self.assertEqual('%s at line 4 col 4' % BOUNDS, message)

    def test_an_unterminated_block_comment_stays_a_lexer_error(self):
        message, code, line, col = _failure(HEAD + 'migration /*')
        self.assertEqual('L003', code)
        self.assertEqual((2, 11), (line, col))


class MigrationGuardScopeTests(unittest.TestCase):
    def test_a_repeat_is_reported_before_its_own_revision_is_read(self):
        cases = [
            ('no revision', HEAD + 'migration 2\nmigration\n' + BODY),
            ('comment only', HEAD + 'migration 2\nmigration /*x*/\n' + BODY),
            ('semicolon then value', HEAD + 'migration 2\nmigration ;3\n' + BODY),
            ('out of range repeat', HEAD + 'migration 2\nmigration 4294967296\n' + BODY),
        ]
        for name, src in cases:
            with self.subTest(case=name):
                message, code, line, col = _failure(src)
                self.assertEqual('P013', code)
                self.assertEqual((3, 1), (line, col))
                self.assertEqual('Only one migration directive is allowed per program '
                                 'at line 3 col 1', message)

    def test_the_call_form_after_a_directive_is_not_a_repeat(self):
        src = HEAD + 'migration 2\nmigration()\n' + BODY
        self.assertEqual(2, _migration(src)['value'])
        self.assertEqual(2, len(parser.parse(lexer.lex(src), _registry())['plans']))

    def test_a_directive_inside_a_part_body_is_a_placement_error(self):
        message, code, line, col = _failure(
            HEAD + 'part a {\nmigration 2\n}\n' + BODY)
        self.assertEqual('P013', code)
        self.assertEqual((3, 1), (line, col))
        self.assertEqual("'migration' directive must appear before other "
                         'statements at line 3 col 1', message)
        self.assertIsNone(_migration(HEAD + 'part a {\nmigration()\n}\n' + BODY))

    def test_render_ends_the_program_before_the_directive_is_seen(self):
        message, code, line, col = _failure(HEAD + 'render(o0)\nmigration 2\n')
        self.assertEqual('P001', code)
        self.assertEqual((3, 1), (line, col))
        self.assertEqual('Expected end of input at line 3 col 1', message)


class MigrationLocationAndValueTests(unittest.TestCase):
    def test_the_keyword_column_follows_indentation_and_semicolons(self):
        self.assertEqual({'line': 1, 'col': 15},
                         _migration('search synth; migration 2\n' + BODY)['loc'])
        self.assertEqual({'line': 2, 'col': 4},
                         _migration(HEAD + '   migration 2\n' + BODY)['loc'])
        message, code, line, col = _failure(HEAD + '   migration 0\n' + BODY)
        self.assertEqual(('P013', 2, 14), (code, line, col))
        self.assertEqual('%s at line 2 col 14' % BOUNDS, message)

    def test_a_parenthesis_on_the_next_line_disqualifies_the_directive(self):
        self.assertIsNone(_migration(HEAD + 'migration\n()\n' + BODY))

    def test_revisions_above_two_to_the_twenty_four_survive_validation(self):
        for value in (16777217, 4294967295):
            with self.subTest(value=value):
                src = HEAD + 'migration %d\n' % value + BODY
                self.assertEqual(value, _migration(src)['value'])
                validated = validator.validate(
                    parser.parse(lexer.lex(src), _registry()), _registry())
                self.assertEqual(value, validated['migration'])
                self.assertIs(int, type(validated['migration']))


if __name__ == '__main__':
    unittest.main()
