#!/usr/bin/env python3
"""Header directive parity: `seed`, `gamut` and `shaders` (2.x).

Pinned against the canonical noisemaker 2.x front end (shaders/src/lang/parser.js
at 569f3f93dc):

* `seed` takes one whole number 0..4294967295 and may appear once, after
  `search`. Rejections are P011 at the offending value.
* `gamut` takes exactly `p3` and may appear once. Rejections are P012.
* `shaders` takes a 1.x version (`1`, `1.0`, `1.0.353`) and may appear once.
  Rejections are P014.

Codes, severity, stage and locations are asserted for every case. Message text
is asserted for the cases the canonical front end specifies (P011 seed range,
seed duplicate, seed misordered, P012 gamut value, gamut duplicate, P014
non-1.x version, shaders duplicate); where the oracle names no wording only the
code and location are pinned. The port appends " at line L col C" to messages,
so text is matched as a prefix. The `shaders` text is matched only up to
"must be a 1.x version" because the front end continues with the accepted
forms, which are not part of the pinned oracle.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.lang import lexer, parser                  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry    # noqa: E402

HEAD = 'search synth\n'
BODY = 'noise().write(o0)\n'
TAIL = 'render(o0)\n'

SEED_MSG = 'The seed must be a whole number from 0 to 4294967295'
GAMUT_MSG = 'The gamut must be p3'

_REGISTRY = None


def _registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def _parse(src):
    return parser.parse(lexer.lex(src), _registry())


def _accepts(src):
    """Return the parsed program, failing with the diagnostic if rejected."""
    try:
        return _parse(src)
    except DslSyntaxError as err:
        diag = err.diagnostic or {}
        raise AssertionError('expected %r to parse, got %s at line %s col %s: %s'
                             % (src, diag.get('code'), err.line, err.col,
                                diag.get('message')))


def _rejects(src, code, message=None):
    """Assert `src` is rejected with `code` and return (line, col, diagnostic)."""
    try:
        _parse(src)
    except DslSyntaxError as err:
        diag = err.diagnostic
        if diag is None:
            raise AssertionError('error carries no diagnostic for %r' % src)
        if diag['code'] != code:
            raise AssertionError('expected %s for %r, got %s: %s'
                                 % (code, src, diag['code'], diag['message']))
        if diag['severity'] != 'error' or diag['stage'] != 'parser':
            raise AssertionError('expected a parser error for %r, got %s/%s'
                                 % (src, diag['severity'], diag['stage']))
        if message is not None and not diag['message'].startswith(message):
            raise AssertionError('expected message %r for %r, got %r'
                                 % (message, src, diag['message']))
        return err.line, err.col, diag
    raise AssertionError('expected a %s diagnostic for %r' % (code, src))


def _with_body(directive):
    return HEAD + directive + '\n' + BODY + TAIL


class SeedDirectiveTests(unittest.TestCase):
    def test_valid_seeds_parse_and_keep_their_value(self):
        for text, value in (('seed 0', 0), ('seed 42', 42),
                            ('seed 4294967295', 4294967295)):
            with self.subTest(directive=text):
                program = _accepts(_with_body(text))
                self.assertEqual(value, program['seed']['value'])
                self.assertIsInstance(program['seed']['value'], int)
                self.assertEqual(2, program['seed']['loc']['line'])
                self.assertEqual(1, program['seed']['loc']['col'])

    def test_invalid_seeds_are_p011_at_the_value(self):
        for text in ('seed -1', 'seed 4294967296', 'seed 1.5'):
            with self.subTest(directive=text):
                line, col, diag = _rejects(_with_body(text), 'P011',
                                           SEED_MSG)
                self.assertEqual((2, 6), (line, col))
                self.assertEqual({'line': 2, 'column': 6}, diag['location'])

    def test_duplicate_seed_is_p011_at_the_second_keyword(self):
        line, col, diag = _rejects(HEAD + 'seed 1\nseed 2\n' + BODY + TAIL, 'P011',
                                   'Only one seed directive is allowed per program')
        self.assertEqual((3, 1), (line, col))
        self.assertEqual({'line': 3, 'column': 1}, diag['location'])

    def test_seed_after_a_chain_is_p011(self):
        line, col, diag = _rejects(HEAD + BODY + 'seed 1\n' + TAIL, 'P011',
                                   "'seed' directive must appear before other statements")
        self.assertEqual((3, 1), (line, col))

    def test_seed_before_search_is_p011(self):
        line, col, _ = _rejects('seed 1\n' + HEAD + BODY + TAIL, 'P011')
        self.assertEqual((1, 1), (line, col))


class GamutDirectiveTests(unittest.TestCase):
    def test_gamut_p3_parses(self):
        program = _accepts(_with_body('gamut p3'))
        self.assertEqual('p3', program['gamut']['value'])
        self.assertEqual({'line': 2, 'col': 1}, program['gamut']['loc'])

    def test_invalid_gamuts_are_p012_at_the_value(self):
        for text in ('gamut srgb', 'gamut bad'):
            with self.subTest(directive=text):
                line, col, diag = _rejects(_with_body(text), 'P012', GAMUT_MSG)
                self.assertEqual((2, 7), (line, col))
                self.assertEqual({'line': 2, 'column': 7}, diag['location'])

    def test_duplicate_gamut_is_p012_at_the_second_keyword(self):
        line, col, diag = _rejects(HEAD + 'gamut p3\ngamut p3\n' + BODY + TAIL, 'P012',
                                   'Only one gamut directive is allowed per program')
        self.assertEqual((3, 1), (line, col))
        self.assertEqual({'line': 3, 'column': 1}, diag['location'])

    def test_gamut_after_a_chain_is_p012(self):
        line, col, _ = _rejects(HEAD + BODY + 'gamut p3\n' + TAIL, 'P012',
                                "'gamut' directive must appear before other statements")
        self.assertEqual((3, 1), (line, col))


class ShadersDirectiveTests(unittest.TestCase):
    def test_valid_shaders_versions_parse_verbatim(self):
        for version in ('1', '1.0', '1.0.353'):
            with self.subTest(version=version):
                program = _accepts(_with_body('shaders ' + version))
                self.assertEqual(version, program['shaders']['value'])
                self.assertEqual({'line': 2, 'col': 1}, program['shaders']['loc'])

    def test_non_1x_shaders_version_is_p014(self):
        line, col, diag = _rejects(_with_body('shaders 2'), 'P014',
                                   "The shaders version '2' must be a 1.x version")
        self.assertEqual((2, 9), (line, col))
        self.assertEqual({'line': 2, 'column': 9}, diag['location'])

    def test_malformed_shaders_versions_are_p014(self):
        for version in ('0.9', '1.0.353.1', '01', '1.00'):
            with self.subTest(version=version):
                line, col, _ = _rejects(_with_body('shaders ' + version), 'P014',
                                        "The shaders version '%s' must be a 1.x version"
                                        % version)
                self.assertEqual((2, 9), (line, col))

    def test_duplicate_shaders_is_p014_at_the_second_keyword(self):
        line, col, diag = _rejects(HEAD + 'shaders 1\nshaders 1.0\n' + BODY + TAIL,
                                   'P014',
                                   'Only one shaders directive is allowed per program')
        self.assertEqual((3, 1), (line, col))
        self.assertEqual({'line': 3, 'column': 1}, diag['location'])

    def test_shaders_after_a_chain_is_p014(self):
        line, col, _ = _rejects(HEAD + BODY + 'shaders 1.0\n' + TAIL, 'P014',
                                "'shaders' directive must appear before other statements")
        self.assertEqual((3, 1), (line, col))

    def test_shaders_before_search_is_p014(self):
        line, col, _ = _rejects('shaders 1.0\n' + HEAD + BODY + TAIL, 'P014')
        self.assertEqual((1, 1), (line, col))

    def test_shaders_major_alone_is_not_a_1x_prefix(self):
        # 10 and 1x must not be read as "1" plus trailing digits.
        for version in ('10', '1x'):
            with self.subTest(version=version):
                _rejects(_with_body('shaders ' + version), 'P014')


class HeaderDirectiveCombinationTests(unittest.TestCase):
    def test_all_header_directives_together_parse(self):
        program = _accepts(HEAD + 'seed 7\ngamut p3\nshaders 1.0.353\n' + BODY + TAIL)
        self.assertEqual(7, program['seed']['value'])
        self.assertEqual('p3', program['gamut']['value'])
        self.assertEqual('1.0.353', program['shaders']['value'])
        self.assertTrue(program['render'])

    def test_absent_directives_are_absent_not_defaulted(self):
        program = _accepts(HEAD + BODY + TAIL)
        for name in ('seed', 'gamut', 'shaders'):
            with self.subTest(directive=name):
                self.assertNotIn(name, program)

    def test_directives_report_their_own_code_independently(self):
        cases = [
            ('seed 1\nseed 2\n', 'P011'),
            ('gamut p3\ngamut p3\n', 'P012'),
            ('shaders 1\nshaders 1.0\n', 'P014'),
        ]
        for directive, code in cases:
            with self.subTest(code=code):
                line, col, _ = _rejects(HEAD + directive + BODY + TAIL, code)
                self.assertEqual((3, 1), (line, col))

    def test_diagnostics_repeat_identically(self):
        for src, code in ((HEAD + 'seed 1.5\n' + BODY + TAIL, 'P011'),
                          (HEAD + 'gamut srgb\n' + BODY + TAIL, 'P012'),
                          (HEAD + 'shaders 2\n' + BODY + TAIL, 'P014')):
            with self.subTest(code=code):
                first = _rejects(src, code)
                second = _rejects(src, code)
                self.assertEqual(first, second)


if __name__ == '__main__':
    unittest.main()
