#!/usr/bin/env python3
"""`subchain()` arguments, body dot-prefix and P006/P008/P009/P010 (2.x DSL).

Pins the canonical `parseSubchainCall` contract (parser.js:1510-1628):
positional name vs `name:`/`id:` kwargs, a trailing comma allowed for keyword
arguments only (positional `subchain("n",)` -> P002), a non-string positional
form (`subchain(1)`, `subchain(name: "a", "b")`) rejected on the closing-paren
P002 path rather than the named-value P006 path, comments around
`:`/`,`/body elements, chaining after the body; P006 hard errors for a
non-string value, an empty body, a body call without a leading `.` and an
unclosed `{`; P008 (unknown key discarded), P009 (duplicate, last wins) and
P010 (missing comma) as warning diagnostics; and P002 for an unclosed `(`,
P001 for a missing `{`.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

HEAD = 'search synth\n'
REGISTRY = None


def registry():
    global REGISTRY
    if REGISTRY is None:
        REGISTRY = EffectRegistry.load_from_directory()
    return REGISTRY


def subchain_of(src):
    ast = parse(lex(HEAD + src), registry())
    return ast, ast['plans'][0]['chain'][1]


def failed_diagnostic(src):
    """(code, message) of the DslSyntaxError raised while parsing `src`."""
    try:
        parse(lex(HEAD + src), registry())
    except DslSyntaxError as err:
        return err.diagnostic['code'], str(err)
    raise AssertionError('expected a DslSyntaxError for ' + src)


class ArgumentFormTests(unittest.TestCase):
    def test_positional_name(self):
        _, sub = subchain_of('read(o0).subchain("n") { .diagProbe() }')
        self.assertEqual((sub['type'], sub['name'], sub['id']), ('Subchain', 'n', None))
        self.assertEqual([c['name'] for c in sub['body']], ['diagProbe'])

    def test_keyword_name_and_id_with_two_body_calls(self):
        _, sub = subchain_of(
            'read(o0).subchain(name: "n", id: "i") { .diagProbe() .diagProbe() }')
        self.assertEqual((sub['name'], sub['id']), ('n', 'i'))
        self.assertEqual([c['name'] for c in sub['body']], ['diagProbe', 'diagProbe'])

    def test_keyword_trailing_comma_allowed(self):
        _, sub = subchain_of('read(o0).subchain(name: "n", id: "i",) { .diagProbe() }')
        self.assertEqual((sub['name'], sub['id']), ('n', 'i'))

    def test_single_keyword_trailing_comma_allowed(self):
        _, sub = subchain_of('read(o0).subchain(name: "n",) { .diagProbe() }')
        self.assertEqual(sub['name'], 'n')

    def test_keyword_trailing_comma_before_comment_then_paren(self):
        _, sub = subchain_of('read(o0).subchain(name: "n", /*c*/) { .diagProbe() }')
        self.assertEqual(sub['name'], 'n')

    def test_keyword_trailing_comma_after_comment(self):
        _, sub = subchain_of('read(o0).subchain(name: "n" /*c*/,) { .diagProbe() }')
        self.assertEqual(sub['name'], 'n')

    def test_comments_around_colon_comma_and_body_elements(self):
        src = ('read(o0).subchain(name /*a*/ : /*b*/ "n" /*c*/ , /*d*/ id: "i" /*e*/)'
               ' { /*f*/ .diagProbe() /*g*/ .diagProbe() }')
        _, sub = subchain_of(src)
        self.assertEqual((sub['name'], sub['id']), ('n', 'i'))
        self.assertEqual(len(sub['body']), 2)

    def test_comment_between_key_and_colon_only(self):
        _, sub = subchain_of('read(o0).subchain(name /*c*/: "n") { .diagProbe() }')
        self.assertEqual(sub['name'], 'n')

    def test_comment_before_value(self):
        _, sub = subchain_of('read(o0).subchain(name: /*c*/ "n") { .diagProbe() }')
        self.assertEqual(sub['name'], 'n')

    def test_comment_between_comma_and_next_key(self):
        _, sub = subchain_of('read(o0).subchain(name: "a", /*c*/ id: "b") { .diagProbe() }')
        self.assertEqual((sub['name'], sub['id']), ('a', 'b'))

    def test_comment_before_closing_paren(self):
        _, sub = subchain_of('read(o0).subchain("n" /*c*/) { .diagProbe() }')
        self.assertEqual(sub['name'], 'n')

    def test_comment_before_positional_name(self):
        _, sub = subchain_of('read(o0).subchain(/*c*/ "n") { .diagProbe() }')
        self.assertEqual((sub['name'], sub['id']), ('n', None))

    def test_keyword_trailing_comma_with_space_then_paren(self):
        _, sub = subchain_of('read(o0).subchain(name: "n", id: "i", ) { .diagProbe() }')
        self.assertEqual((sub['name'], sub['id']), ('n', 'i'))

    def test_comment_between_dot_and_body_call(self):
        _, sub = subchain_of('read(o0).subchain("n") { . /*c*/ diagProbe() }')
        self.assertEqual([c['name'] for c in sub['body']], ['diagProbe'])
        self.assertEqual(len(sub['body'][0]['leadingComments']), 1)

    def test_chaining_after_body(self):
        ast, _ = subchain_of('read(o0).subchain("n") { .diagProbe() }.write(o1)')
        self.assertEqual([c['type'] for c in ast['plans'][0]['chain']],
                         ['Read', 'Subchain', 'Write'])


class P006HardErrorTests(unittest.TestCase):
    def assert_p006(self, src, message):
        with self.assertRaises(DslSyntaxError) as caught:
            parse(lex(HEAD + src), registry())
        err = caught.exception
        self.assertEqual(err.diagnostic['code'], 'P006')
        self.assertEqual(err.diagnostic['stage'], 'parser')
        self.assertEqual(err.diagnostic['severity'], 'error')
        self.assertEqual(str(err), message)

    def test_non_string_value(self):
        self.assert_p006('read(o0).subchain(name: 123) { .diagProbe() }',
                         'Expected string value for subchain name at line 2 col 25')

    def test_empty_body(self):
        self.assert_p006('read(o0).subchain(name: "n") {}',
                         'Subchain body cannot be empty at line 2 col 10')

    def test_comment_only_body_is_empty(self):
        self.assert_p006('read(o0).subchain(name: "n") { /* empty */ }',
                         'Subchain body cannot be empty at line 2 col 10')

    def test_non_string_id_value(self):
        self.assert_p006('read(o0).subchain(id: 5) { .diagProbe() }',
                         'Expected string value for subchain id at line 2 col 23')

    def test_non_string_value_after_comment(self):
        self.assert_p006('read(o0).subchain(name: /*c*/) { .diagProbe() }',
                         'Expected string value for subchain name at line 2 col 30')

    def test_empty_value_at_eof(self):
        self.assert_p006('read(o0).subchain(name: "n", id:',
                         'Expected string value for subchain id at line 2 col 33')

    def test_body_call_with_arguments(self):
        _, sub = subchain_of('read(o0).subchain("n") { .diagProbe(scaleX: 2) }')
        call = sub['body'][0]
        self.assertEqual((call['name'], call['args'], call['kwargs']['scaleX']['value']),
                         ('diagProbe', [], 2.0))

    def test_body_call_without_dot_locations(self):
        # '.' is at col 26; P006 points at the offending element start (col 26).
        self.assert_p006('read(o0).subchain("n") { bloom() }',
                         "Expected '.' before chain element in subchain body at line 2 col 26")
        self.assert_p006('read(o0).subchain("n") { .diagProbe() diagProbe() }',
                         "Expected '.' before chain element in subchain body at line 2 col 39")

    def test_body_call_without_dot(self):
        self.assert_p006('read(o0).subchain(name: "n") { bloom() }',
                         "Expected '.' before chain element in subchain body at line 2 col 32")

    def test_body_call_without_dot_after_body_call(self):
        self.assert_p006('read(o0).subchain(name: "n") { .diagProbe() boom() }',
                         "Expected '.' before chain element in subchain body at line 2 col 45")

    def test_unclosed_body_reports_p006_dot_error(self):
        self.assert_p006('read(o0).subchain(name: "n") { .diagProbe()',
                         "Expected '.' before chain element in subchain body at line 2 col 44")

    def test_bare_open_brace_at_eof(self):
        self.assert_p006('read(o0).subchain(name: "n") {',
                         "Expected '.' before chain element in subchain body at line 2 col 31")

    def test_comment_then_eof_after_open_brace(self):
        self.assert_p006('read(o0).subchain(name: "n") { /*c*/',
                         "Expected '.' before chain element in subchain body at line 2 col 37")

    def test_trailing_comment_then_eof_after_body_call(self):
        self.assert_p006('read(o0).subchain(name: "n") { .diagProbe() /*c*/',
                         "Expected '.' before chain element in subchain body at line 2 col 50")


class StructuralErrorTests(unittest.TestCase):
    def assert_error(self, src, code, message):
        with self.assertRaises(DslSyntaxError) as caught:
            parse(lex(HEAD + src), registry())
        err = caught.exception
        self.assertEqual(err.diagnostic['code'], code)
        self.assertEqual(str(err), message)

    def test_missing_paren_after_subchain(self):
        self.assert_error('read(o0).subchain', 'P001',
                          "Expect '(' after subchain at line 2 col 18")

    def test_unclosed_argument_list(self):
        self.assert_error('read(o0).subchain(name: "n"', 'P002',
                          "Expect ')' after subchain arguments at line 2 col 28")

    def test_open_paren_at_eof(self):
        self.assert_error('read(o0).subchain(', 'P002',
                          "Expect ')' after subchain arguments at line 2 col 19")

    def test_keyword_trailing_comma_then_eof(self):
        self.assert_error('read(o0).subchain(name: "n",', 'P002',
                          "Expect ')' after subchain arguments at line 2 col 29")

    def test_comment_only_argument_list_then_eof(self):
        self.assert_error('read(o0).subchain(/*c*/', 'P002',
                          "Expect ')' after subchain arguments at line 2 col 24")

    def test_kwargs_then_eof_reports_after_last_value(self):
        # No comment: the error sits on the EOF token, after `id: "b"`.
        self.assert_error('read(o0).subchain(name: "a", id: "b"', 'P002',
                          "Expect ')' after subchain arguments at line 2 col 37")

    def test_line_comment_before_missing_paren_reports_at_comment(self):
        # The unclosed ')' is reported at the first skipped comment (col 38),
        # not at the EOF token past the comment run.
        self.assert_error('read(o0).subchain(name: "a", id: "b" // tail',
                          'P002',
                          "Expect ')' after subchain arguments at line 2 col 38")
        self.assert_error('read(o0).subchain(name: "a", id: "b" // tail) { .blur() }.write(o1)',
                          'P002',
                          "Expect ')' after subchain arguments at line 2 col 38")

    def test_block_and_line_comment_before_missing_paren(self):
        self.assert_error('read(o0).subchain(name: "a", id: "b" /*x*/ // tail',
                          'P002',
                          "Expect ')' after subchain arguments at line 2 col 38")

    def test_block_comment_before_missing_paren(self):
        self.assert_error('read(o0).subchain(name: "a", id: "b" /*x*/', 'P002',
                          "Expect ')' after subchain arguments at line 2 col 38")

    def test_comment_then_token_before_missing_paren_reports_at_token(self):
        # Only a comment run that reaches EOF is the diagnostic site. When a real
        # token still follows, P002 lands on that token, not on the comment.
        self.assert_error('read(o0).subchain(name: "a", id: "b" // tail\n{ .blur() }',
                          'P002',
                          "Expect ')' after subchain arguments at line 3 col 1")
        self.assert_error('read(o0).subchain(name: "a", id: "b" /*x*/ { .blur() }',
                          'P002',
                          "Expect ')' after subchain arguments at line 2 col 44")

    def test_line_comment_then_paren_on_next_line_is_valid(self):
        ast, sub = subchain_of(
            'read(o0).subchain(name: "a", id: "b" // tail\n) { .blur() }.write(o1)')
        self.assertEqual((sub['name'], sub['id']), ('a', 'b'))
        self.assertEqual([c['name'] for c in sub['body']], ['blur'])
        self.assertEqual([c['type'] for c in ast['plans'][0]['chain']],
                         ['Read', 'Subchain', 'Write'])

    def test_block_comment_then_paren_is_valid(self):
        ast, sub = subchain_of(
            'read(o0).subchain(name: "a", id: "b" /*x*/ ) { .blur() }.write(o1)')
        self.assertEqual((sub['name'], sub['id']), ('a', 'b'))
        self.assertEqual([c['name'] for c in sub['body']], ['blur'])
        self.assertEqual([c['type'] for c in ast['plans'][0]['chain']],
                         ['Read', 'Subchain', 'Write'])

    def test_positional_trailing_comma_is_rejected(self):
        self.assert_error('read(o0).subchain("n",) { .diagProbe() }', 'P002',
                          "Expect ')' after subchain arguments at line 2 col 22")

    def test_positional_trailing_comma_with_space_is_rejected(self):
        self.assert_error('read(o0).subchain("n", ) { .diagProbe() }', 'P002',
                          "Expect ')' after subchain arguments at line 2 col 22")

    def test_positional_trailing_comma_after_comment_is_rejected(self):
        self.assert_error('read(o0).subchain("n" /*c*/,) { .diagProbe() }', 'P002',
                          "Expect ')' after subchain arguments at line 2 col 28")

    def test_positional_trailing_comma_before_comment_is_rejected(self):
        self.assert_error('read(o0).subchain("n", /*c*/) { .diagProbe() }', 'P002',
                          "Expect ')' after subchain arguments at line 2 col 22")

    def test_comment_only_argument_list(self):
        _, sub = subchain_of('read(o0).subchain(/*c*/) { .diagProbe() }')
        self.assertEqual((sub['name'], sub['id'], len(sub['body'])), (None, None, 1))

    def test_empty_argument_list(self):
        _, sub = subchain_of('read(o0).subchain() { .diagProbe() }')
        self.assertEqual((sub['name'], sub['id']), (None, None))

    def test_positional_name_then_kwarg_is_rejected(self):
        self.assert_error('read(o0).subchain("n", name: "m") { .diagProbe() }', 'P002',
                          "Expect ')' after subchain arguments at line 2 col 22")

    def test_numeric_positional_is_rejected_at_closing_paren(self):
        # A bare NUMBER is neither a positional name nor a kwarg head, so the
        # first argument branch is skipped and the ')' expectation fails at the
        # NUMBER token (col 19), not on the P006 named-value path.
        self.assert_error('read(o0).subchain(1) { .blur() }.write(o1)', 'P002',
                          "Expect ')' after subchain arguments at line 2 col 19")

    def test_positional_string_after_kwargs_is_rejected_at_closing_paren(self):
        # Kwarg loop leaves `, "b"` unconsumed; P002 lands on the stray STRING
        # (col 30) rather than P006 complaining about the earlier name value.
        self.assert_error('read(o0).subchain(name: "a", "b") { .blur() }.write(o1)',
                          'P002',
                          "Expect ')' after subchain arguments at line 2 col 30")

    def test_positional_and_named_failures_stay_distinct(self):
        # Discrimination guard: the two closing-paren cases must not be reported
        # on the named-value P006 path that governs `name:`/`id:` values.
        for src in ('read(o0).subchain(1) { .blur() }.write(o1)',
                    'read(o0).subchain(name: "a", "b") { .blur() }.write(o1)'):
            code, message = failed_diagnostic(src)
            self.assertEqual(code, 'P002', src)
            self.assertIn("Expect ')' after subchain arguments", message, src)
            self.assertNotIn('Expected string value', message, src)
        # Existing named-value controls still report P006, proving the guard can
        # tell the two paths apart.
        for src, column in (('read(o0).subchain(name: 1) { .blur() }.write(o1)', 25),
                            ('read(o0).subchain(id: 5) { .blur() }.write(o1)', 23)):
            code, message = failed_diagnostic(src)
            self.assertEqual(code, 'P006', src)
            self.assertIn('Expected string value for subchain ', message, src)
            self.assertTrue(message.endswith('at line 2 col %d' % column), message)

    def test_missing_body_brace(self):
        self.assert_error('read(o0).subchain("n") .diagProbe()', 'P001',
                          "Expect '{' to start subchain body at line 2 col 24")


class ArgumentDiagnosticTests(unittest.TestCase):
    def diags(self, src, code):
        ast, sub = subchain_of(src)
        found = [d for d in validate(ast, registry())['diagnostics'] if d['code'] == code]
        return sub, found

    def test_p008_unknown_key_is_discarded(self):
        sub, found = self.diags(
            'read(o0).subchain(unknownKey: "v", name: "n") { .diagProbe() }.write(o1)', 'P008')
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['severity'], 'warning')
        self.assertEqual(found[0]['location'], {'line': 2, 'column': 19})
        self.assertEqual(
            found[0]['message'],
            "Unknown subchain argument 'unknownKey' at line 2 col 19. "
            "Valid keys: name, id. The value is discarded.")
        self.assertEqual(sub['name'], 'n')
        self.assertNotIn('unknownKey', sub)

    def test_p009_duplicate_name_last_wins(self):
        sub, found = self.diags(
            'read(o0).subchain(name: "a", name: "b") { .diagProbe() }.write(o1)', 'P009')
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['severity'], 'warning')
        self.assertEqual(found[0]['location'], {'line': 2, 'column': 30})
        self.assertEqual(found[0]['message'],
                         "Duplicate subchain argument 'name' at line 2 col 30. "
                         "The last value wins.")
        self.assertEqual(sub['name'], 'b')

    def test_p009_duplicate_id_last_wins(self):
        sub, found = self.diags(
            'read(o0).subchain(id: "x", id: "y") { .diagProbe() }.write(o1)', 'P009')
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['location'], {'line': 2, 'column': 28})
        self.assertEqual(sub['id'], 'y')

    def test_p010_missing_comma_still_parses_next_arg(self):
        sub, found = self.diags(
            'read(o0).subchain(name: "a" id: "b") { .diagProbe() }.write(o1)', 'P010')
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['severity'], 'warning')
        self.assertEqual(found[0]['location'], {'line': 2, 'column': 29})
        self.assertEqual(found[0]['message'],
                         "Missing ',' between subchain arguments at line 2 col 29")
        self.assertEqual((sub['name'], sub['id']), ('a', 'b'))

    def test_p010_location_skips_intervening_comment(self):
        sub, found = self.diags(
            'read(o0).subchain(name: "a" /*c*/ id: "b") { .diagProbe() }.write(o1)', 'P010')
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['location'], {'line': 2, 'column': 35})
        self.assertEqual((sub['name'], sub['id']), ('a', 'b'))

    def test_commented_comma_yields_no_p010(self):
        sub, found = self.diags(
            'read(o0).subchain(name: "a", /*c*/ id: "b") { .diagProbe() }.write(o1)', 'P010')
        self.assertEqual(found, [])
        self.assertEqual((sub['name'], sub['id']), ('a', 'b'))


if __name__ == '__main__':
    unittest.main()
