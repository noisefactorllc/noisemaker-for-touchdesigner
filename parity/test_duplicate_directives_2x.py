#!/usr/bin/env python3
"""Repeated and misordered top-level directives in 2.x.

Each program-level directive may be given once, and `search` must come first.
A repeated `search`, `seed`, `gamut`, `migration` or `shaders` directive is a
parser error at the second keyword; a directive that follows a statement is
rejected at the keyword too. `render(...)` ends the program (reference/01
§3.1d), so a second `render` and any directive written after it are reported as
trailing input. Every case below is deterministic: the same source yields the
same message, code and location on each compile.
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
TAIL = 'render(o0)\n'


def _diagnostic(src):
    """Parse `src` and return the structured diagnostic of the raised error."""
    registry = EffectRegistry.load_from_directory()
    try:
        parser.parse(lexer.lex(src), registry)
    except DslSyntaxError as err:
        self_diagnostic = err.diagnostic
        if self_diagnostic is None:
            raise AssertionError('error carries no diagnostic for %r' % src)
        self_diagnostic['line'] = err.line
        self_diagnostic['col'] = err.col
        return self_diagnostic
    raise AssertionError('expected a diagnostic for %r' % src)


def _failure(src):
    """Parse `src` and return (message, code, line, col) of the raised error."""
    diagnostic = _diagnostic(src)
    return diagnostic['message'], diagnostic['code'], diagnostic['line'], diagnostic['col']


class DuplicateDirectiveTests(unittest.TestCase):
    def test_duplicate_search_is_rejected_at_the_second_keyword(self):
        cases = [
            ('adjacent', HEAD + 'search synth\n' + BODY + TAIL, 2, 1),
            ('comment between', HEAD + '// note\nsearch filter\n' + BODY + TAIL, 3, 1),
            ('CRLF', 'search synth\r\nsearch filter\r\nnoise().write(o0)\r\nrender(o0)\r\n', 2, 1),
            ('same line', 'search synth search filter\n' + BODY + TAIL, 1, 14),
            ('after a chain', HEAD + BODY + 'search filter\n' + TAIL, 3, 1),
            ('after a let', HEAD + 'let a = 1\nsearch synth\nnoise(a).write(o0)\n' + TAIL, 3, 1),
        ]
        for name, src, line, col in cases:
            with self.subTest(case=name):
                diagnostic = _diagnostic(src)
                self.assertEqual('P004', diagnostic['code'])
                self.assertEqual((line, col), (diagnostic['line'], diagnostic['col']))
                self.assertEqual('error', diagnostic['severity'])
                self.assertEqual('parser', diagnostic['stage'])
                self.assertTrue(diagnostic['message'].endswith(
                    'at line %d col %d' % (line, col)), diagnostic['message'])
                # An immediate repeat is the duplicate rule; one after a
                # statement is the placement rule.
                expected = ('Only one search directive is allowed per program'
                            if name in ('adjacent', 'comment between', 'CRLF', 'same line')
                            else "'search' directive must appear before other statements")
                self.assertIn(expected, diagnostic['message'])

    def test_duplicate_seed_is_rejected_at_the_second_keyword(self):
        cases = [
            ('same value', HEAD + 'seed 7\nseed 7\n' + BODY + TAIL, 3, 1),
            ('different value', HEAD + 'seed 1\nseed 2\n' + BODY + TAIL, 3, 1),
            ('semicolon separator', HEAD + 'seed 1; seed 2\n' + BODY + TAIL, 2, 9),
            ('no separator', HEAD + 'seed 1 seed 2\n' + BODY + TAIL, 2, 8),
            ('blank lines between', HEAD + 'seed 1\n\n\nseed 2\n' + BODY + TAIL, 5, 1),
            ('after a chain', HEAD + 'seed 1\n' + BODY + 'seed 2\n' + TAIL, 4, 1),
        ]
        for name, src, line, col in cases:
            with self.subTest(case=name):
                message, code, got_line, got_col = _failure(src)
                self.assertEqual('P011', code)
                self.assertEqual((line, col), (got_line, got_col))
                self.assertEqual('Only one seed directive is allowed per program '
                                 'at line %d col %d' % (line, col), message)

    def test_other_repeated_directives_keep_their_own_codes(self):
        cases = [
            ('gamut', HEAD + 'gamut p3\ngamut p3\n' + BODY + TAIL, 'P012', 3, 1),
            ('migration', HEAD + 'migration 2\nmigration 3\n' + BODY + TAIL, 'P013', 3, 1),
            ('shaders', HEAD + 'shaders 1.0\nshaders 1.0\n' + BODY + TAIL, 'P014', 3, 1),
        ]
        for name, src, code, line, col in cases:
            with self.subTest(directive=name):
                message, got_code, got_line, got_col = _failure(src)
                self.assertEqual(code, got_code)
                self.assertEqual((line, col), (got_line, got_col))
                self.assertEqual('Only one %s directive is allowed per program '
                                 'at line %d col %d' % (name, line, col), message)

    def test_duplicate_render_leaves_trailing_input(self):
        # render() terminates program parsing, so the second one is not a
        # "Duplicate render() directive" error but unreachable trailing input.
        cases = [
            ('adjacent', HEAD + BODY + 'render(o0)\nrender(o1)\n', 4, 1),
            ('same line', HEAD + BODY + 'render(o0) render(o0)\n', 3, 12),
            ('after semicolon and comment', HEAD + BODY + 'render(o0);\n// x\nrender(o0)\n', 5, 1),
            ('no chain', HEAD + 'render(o0)\nrender(o0)\n', 3, 1),
        ]
        for name, src, line, col in cases:
            with self.subTest(case=name):
                message, code, got_line, got_col = _failure(src)
                self.assertEqual('P001', code)
                self.assertEqual((line, col), (got_line, got_col))
                self.assertEqual('Expected end of input at line %d col %d' % (line, col), message)

    def test_directive_after_render_is_trailing_input(self):
        # render() terminates the program (reference/01 §3.1d): a directive
        # after it lands in the trailing-input check. `shaders` is the one
        # exception -- the post-loop shaders arm still runs and reports P014
        # (pinned by parity/test_parts_compiler.py:53).
        cases = [
            ('seed', 'seed 5'),
            ('gamut', 'gamut p3'),
            ('migration', 'migration 2'),
            ('search', 'search synth'),
            ('render', 'render(o1)'),
        ]
        for name, text in cases:
            src = HEAD + BODY + 'render(o0)\n' + text + '\n'
            with self.subTest(directive=name):
                message, code, line, col = _failure(src)
                self.assertEqual('P001', code)
                self.assertEqual((4, 1), (line, col))
                self.assertEqual('Expected end of input at line 4 col 1', message)
        with self.subTest(directive='shaders'):
            message, code, line, col = _failure(HEAD + BODY + 'render(o0)\nshaders 1.0\n')
            self.assertEqual('P014', code)
            self.assertEqual((4, 1), (line, col))
            self.assertEqual("'shaders' directive must appear before other statements "
                             "at line 4 col 1", message)

    def test_directives_after_chain_statements_are_rejected(self):
        cases = [
            ('seed', HEAD + BODY + 'seed 5\n' + TAIL, 'P011'),
            ('gamut', HEAD + BODY + 'gamut p3\n' + TAIL, 'P012'),
            ('migration', HEAD + BODY + 'migration 2\n' + TAIL, 'P013'),
            ('shaders', HEAD + BODY + 'shaders 1.0\n' + TAIL, 'P014'),
            ('seed after a let', HEAD + 'let a = 1\nseed 5\n' + BODY + TAIL, 'P011'),
            ('search after a chain', HEAD + BODY + 'search synth\n' + TAIL, 'P004'),
        ]
        for name, src, code in cases:
            with self.subTest(directive=name):
                message, got_code, line, col = _failure(src)
                self.assertEqual(code, got_code)
                self.assertEqual((3, 1), (line, col))
                self.assertIn("'%s' directive must" % name.split()[0], message)

    def test_seed_before_search_must_follow_the_search_directive(self):
        message, code, line, col = _failure('seed 1\nsearch synth\n' + BODY + TAIL)
        self.assertEqual('P011', code)
        self.assertEqual((1, 1), (line, col))
        self.assertEqual("'seed' directive must follow the search directive "
                         "at line 1 col 1", message)

    def test_diagnostics_repeat_identically_across_runs(self):
        sources = [
            HEAD + 'search synth\n' + BODY + TAIL,
            HEAD + 'seed 1\nseed 2\n' + BODY + TAIL,
            HEAD + BODY + 'render(o0)\nrender(o1)\n',
            HEAD + BODY + 'seed 5\n' + TAIL,
        ]
        for src in sources:
            with self.subTest(src=src):
                first = _failure(src)
                second = _failure(src)
                third = _failure(src)
                self.assertEqual(first, second)
                self.assertEqual(first, third)

    def test_single_directives_and_repeat_namespaces_still_parse(self):
        registry = EffectRegistry.load_from_directory()
        for src in (HEAD + 'seed 7\ngamut p3\nmigration 2\nshaders 1.0\n' + BODY + TAIL,
                    'search synth, synth\n' + BODY + TAIL):
            with self.subTest(src=src):
                program = parser.parse(lexer.lex(src), registry)
                self.assertIsNotNone(program)
                self.assertTrue(program.get('render'))


if __name__ == '__main__':
    unittest.main()
