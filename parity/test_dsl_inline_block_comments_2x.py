"""Inline `/* ... */` block comments in the TouchDesigner 2.x DSL front end.

Pins the canonical Noisemaker 2.x contract (reference/01 §1.4 rules 2-3, §2,
§3.1-§3.3, §4.1-§4.2 — the canonical `shaders/src/lang/lexer.js` /
`parser.js` are described there and their sources are not vendored here):

  1. A block comment is emitted as one COMMENT token and is a *separator*,
     never a joiner: the tokens around it are the same tokens a single space
     would produce (`search/*c*/synth`, `let/*c*/a/*c*/=/*c*/1`,
     `noise(/*c*/scale/*c*/:/*c*/2/*c*/)`, `1/*c*/2`, `o0/*c*/1`).
  2. Comments at the two positions the grammar visits with `collectComments()`
     — before a chain `.` and after it (§4.1 steps 2a/2c) — compile to the
     same program as the whitespace spelling, including around the `.` of
     `noise()/*c*/./*c*/write(o0)`.
  3. Comments do not nest: `/* a /* b */` closes at the first `*/`. A stray
     `*/` with no opener is not a comment; it stays `*` `/` and fails
     deterministically in the parser.

Positions the grammar reads with no separator allowed at all (the namespace
after `search`, `IDENT EQUAL`) have no `collectComments()` call in the
reference, so the comment form is pinned as rejected with the exact canonical
code and position rather than silently accepted. Inside a call argument list
the canonical `parseCall`/`parseKwarg` do collect comments around `:` and `,`,
so `noise(scaleX/*c*/: 2)` and `noise(scaleX:/*c*/2)` parse to `scaleX: 2`.
"""

import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402

C = '/*c*/'
HEAD = 'search synth\n'


def tokens(src):
    return [(t.type, t.lexeme) for t in lex(src)]


def blanked(src):
    """Same source with every block comment replaced by same-width spaces."""
    out = []
    i = 0
    while i < len(src):
        if src.startswith('/*', i):
            j = src.index('*/', i + 2) + 2
            out.append(' ' * (j - i))
            i = j
        else:
            out.append(src[i])
            i += 1
    return ''.join(out)


class SeparationTokenTests(unittest.TestCase):
    """Claim 1: the comment separates neighbours instead of merging them."""

    def assert_separator(self, src):
        got = tokens(src)
        self.assertIn(('COMMENT', C), got)
        # Non-vacuity: blanking the comment must leave every other token
        # unchanged, so a lexer that glued neighbours or dropped one fails.
        self.assertEqual([t for t in got if t[0] != 'COMMENT'],
                         [t for t in tokens(blanked(src)) if t[0] != 'COMMENT'])
        return got

    def test_search_keyword_and_namespace_stay_apart(self):
        self.assertEqual(self.assert_separator('search' + C + 'synth'),
                         [('SEARCH', 'search'), ('COMMENT', C),
                          ('IDENT', 'synth'), ('EOF', '')])

    def test_let_binding_equals_and_number_stay_apart(self):
        self.assertEqual(self.assert_separator('let' + C + 'a' + C + '=' + C + '1'), [
            ('LET', 'let'), ('COMMENT', C), ('IDENT', 'a'), ('COMMENT', C),
            ('EQUAL', '='), ('COMMENT', C), ('NUMBER', '1'), ('EOF', ''),
        ])

    def test_named_argument_head_colon_and_value_stay_apart(self):
        self.assertEqual(
            self.assert_separator('noise(' + C + 'scale' + C + ':' + C + '2' + C + ')'), [
                ('IDENT', 'noise'), ('LPAREN', '('), ('COMMENT', C),
                ('IDENT', 'scale'), ('COMMENT', C), ('COLON', ':'),
                ('COMMENT', C), ('NUMBER', '2'), ('COMMENT', C),
                ('RPAREN', ')'), ('EOF', ''),
            ])

    def test_two_numbers_do_not_become_one_literal(self):
        self.assertEqual(self.assert_separator('1' + C + '2'),
                         [('NUMBER', '1'), ('COMMENT', C), ('NUMBER', '2'), ('EOF', '')])

    def test_identifier_and_operator_stay_apart(self):
        self.assertEqual(self.assert_separator('a' + C + '+'),
                         [('IDENT', 'a'), ('COMMENT', C), ('PLUS', '+'), ('EOF', '')])

    def test_surface_reference_does_not_absorb_a_digit(self):
        self.assertEqual(self.assert_separator('o0' + C + '1'),
                         [('OUTPUT_REF', 'o0'), ('COMMENT', C), ('NUMBER', '1'), ('EOF', '')])

    def test_chain_dot_keeps_both_neighbours(self):
        self.assertEqual(
            self.assert_separator('noise()' + C + '.' + C + 'write(o0)'), [
                ('IDENT', 'noise'), ('LPAREN', '('), ('RPAREN', ')'),
                ('COMMENT', C), ('DOT', '.'), ('COMMENT', C),
                ('WRITE', 'write'), ('LPAREN', '('), ('OUTPUT_REF', 'o0'),
                ('RPAREN', ')'), ('EOF', ''),
            ])

    def test_whole_program_token_stream_matches_the_space_spelling(self):
        spaced = 'search synth\nlet a = 1\nnoise( scale : 2 ).write(o0)\n'
        commented = ('search' + C + 'synth\nlet' + C + 'a' + C + '=' + C + '1\n'
                     'noise(' + C + 'scale' + C + ':' + C + '2' + C + ').write(o0)\n')
        strip = lambda ts: [t for t in ts if t[0] != 'COMMENT']  # noqa: E731
        self.assertEqual(strip(tokens(commented)), strip(tokens(spaced)))


class NonNestingTests(unittest.TestCase):
    """Claim 3: no nesting; a lone closer is not a comment."""

    def test_inner_opener_does_not_extend_the_comment(self):
        self.assertEqual(tokens('/* a /* b */'),
                         [('COMMENT', '/* a /* b */'), ('EOF', '')])

    def test_text_after_the_first_closer_lexes_again(self):
        self.assertEqual(tokens('/*a/*b*/x'),
                         [('COMMENT', '/*a/*b*/'), ('IDENT', 'x'), ('EOF', '')])

    def test_empty_body_is_still_one_comment(self):
        self.assertEqual(tokens('/**/'), [('COMMENT', '/**/'), ('EOF', '')])

    def test_stray_closer_is_star_then_slash(self):
        self.assertEqual(tokens('x */ y'), [
            ('IDENT', 'x'), ('STAR', '*'), ('SLASH', '/'), ('IDENT', 'y'), ('EOF', ''),
        ])

    def test_stray_closer_fails_deterministically_in_the_parser(self):
        registry = EffectRegistry.load_from_directory()
        for src in (HEAD + 'noise().write(o0)\n*/\n',
                    HEAD + 'noise().write(o0)\n*/ /* ok */\n'):
            with self.assertRaises(DslSyntaxError) as caught:
                compile_graph(src, registry)
            error = caught.exception
            self.assertEqual(error.diagnostic['code'], 'P001')
            self.assertEqual(error.diagnostic['stage'], 'parser')
            self.assertEqual((error.line, error.col), (3, 1))
            self.assertEqual(str(error), 'Expected identifier at line 3 col 1')


class CompileParityTests(unittest.TestCase):
    """Claim 2: comments at chain boundaries compile to the same program."""

    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def program(self, src):
        return json.dumps(compile_graph(HEAD + src, self.registry)['passes'], sort_keys=True)

    def assertSameProgram(self, plain, commented):
        expected = self.program(plain)
        self.assertIn('synth.', expected)  # non-vacuity: a real effect compiled
        self.assertEqual(self.program(commented), expected)

    def test_comment_before_and_after_the_chain_dot(self):
        self.assertSameProgram('noise().write(o0)\n',
                              'noise()' + C + '.' + C + 'write(o0)\n')

    def test_comment_around_the_dot_with_keyword_arguments(self):
        self.assertSameProgram('noise(scaleX: 2).write(o0)\n',
                              'noise(scaleX: 2)' + C + '.' + C + 'write(o0)\n')

    def test_comments_between_two_statements(self):
        self.assertSameProgram('let a = 1\nnoise().write(o0)\n',
                              'let a = 1\n' + C + '\n' + C + 'noise().write(o0)\n')

    def test_non_nested_comment_at_a_chain_boundary_still_compiles(self):
        self.assertSameProgram('noise().write(o0)\n',
                              'noise()/* a /* b */.write(o0)\n')


class NoSeparatorSlotTests(unittest.TestCase):
    """Slots the reference grammar reads back-to-back reject the comment form."""

    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def assertRejects(self, src, code, message, line, col):
        with self.assertRaises(DslSyntaxError) as caught:
            compile_graph(src, self.registry)
        error = caught.exception
        self.assertEqual(error.diagnostic['code'], code)
        self.assertEqual((error.line, error.col), (line, col))
        self.assertEqual(str(error), '%s at line %d col %d' % (message, line, col))

    def test_namespace_after_search(self):
        self.assertRejects('search' + C + 'synth\nnoise().write(o0)\n',
                           'P004', 'Expected namespace identifier after search', 1, 7)

    def test_name_and_assignment_in_a_let(self):
        self.assertRejects(HEAD + 'let' + C + 'a = 1\n',
                           'P001', 'Expected identifier', 2, 4)
        self.assertRejects(HEAD + 'let a' + C + '= 1\n',
                           'P001', "Expect '='", 2, 6)
        self.assertRejects(HEAD + 'let a =' + C + '1\n',
                           'P001', "Expected expression after '='", 2, 8)

    def assert_kwarg_is(self, src, expected):
        ast = parse(lex(HEAD + src), self.registry)
        node = ast['plans'][0]['chain'][0]
        self.assertEqual({k: v.get('value') for k, v in node['kwargs'].items()},
                         expected)

    def test_keyword_argument_head_collects_comments(self):
        # parseCall's kwarg head skips COMMENT before ':'.
        self.assert_kwarg_is('noise(scaleX' + C + ': 2).write(o0)\n', {'scaleX': 2.0})

    def test_keyword_argument_value_collects_comments(self):
        # parseKwarg skips COMMENT after ':' before the value expression.
        self.assert_kwarg_is('noise(scaleX:' + C + '2).write(o0)\n', {'scaleX': 2.0})


if __name__ == '__main__':
    unittest.main()
