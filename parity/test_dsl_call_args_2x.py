#!/usr/bin/env python3
"""Effect-call argument lists: trailing commas, duplicate kwargs, unclosed `(` (2.x DSL).

Pins the canonical `parseCall` argument contract (reference/01 §3 `Call ::=
IDENT '(' (ArgList | KwargList)? ')'` and §4.2 steps 3-5) against the port:

  * a keyword-list trailing comma closes the list (`noise(seed: 1, octaves: 2,)`),
  * a positional-list trailing comma does the same (`noise(1, 2,)`),
  * a repeated keyword keeps one slot and the last value wins
    (`noise(seed: 1, seed: 2)` -> `seed: 2`, order-independent),
  * an unclosed argument list is P002 `Expect ')'` blamed on the token that
    stops the list, not on the last argument (`noise(seed: 1` + newline
    `render(o0)` -> the `render` token at 3:1).

The trailing comma still requires a comma first: a leading comma, a doubled
comma and a bare `noise(,)` stay rejected, so the acceptance above is not the
parser simply swallowing empty items.

  * a block comment between a key and its `:`, after the `:`, after a value,
    and before the `,`/`)` is transparent, so
    `noise(seed /*a*/ : /*b*/ 1 /*c*/, /*d*/ octaves: 2 /*e*/)` parses to
    `seed: 1, octaves: 2` (canonical `parseCall`/`parseKwarg` call
    `collectComments()` around `:` and `,` and before `)`).

Non-vacuity: every acceptance case asserts the parsed values and, in
`CompiledEquivalenceTests`, the compiled `passes` are compared against the
comma-free spelling, so a parser that accepted the source but dropped an
argument or kept the first duplicate fails; the rejection cases assert the
exact code, message and line/col.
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

HEAD = 'search synth\n'
REGISTRY = None


def registry():
    global REGISTRY
    if REGISTRY is None:
        REGISTRY = EffectRegistry.load_from_directory()
    return REGISTRY


def call_of(src):
    """Parse `src` after a `search synth` header and return the first call node."""
    ast = parse(lex(HEAD + src), registry())
    return ast['plans'][0]['chain'][0]


def values(node):
    return [arg.get('value') for arg in node.get('args', [])]


def kw_values(node):
    return {key: val.get('value') for key, val in (node.get('kwargs') or {}).items()}


class KeywordTrailingCommaTests(unittest.TestCase):
    def test_two_keywords_with_trailing_comma(self):
        node = call_of('noise(seed: 1, octaves: 2,).write(o0)')
        self.assertEqual(kw_values(node), {'seed': 1.0, 'octaves': 2.0})
        self.assertEqual(values(node), [])

    def test_single_keyword_with_trailing_comma(self):
        node = call_of('noise(seed: 7,).write(o0)')
        self.assertEqual(kw_values(node), {'seed': 7.0})

    def test_trailing_comma_then_newline_then_paren(self):
        node = call_of('noise(seed: 1, octaves: 2,\n).write(o0)')
        self.assertEqual(kw_values(node), {'seed': 1.0, 'octaves': 2.0})


class PositionalTrailingCommaTests(unittest.TestCase):
    def test_two_positionals_with_trailing_comma(self):
        node = call_of('noise(1, 2,).write(o0)')
        self.assertEqual(values(node), [1.0, 2.0])
        self.assertEqual(kw_values(node), {})

    def test_single_positional_with_trailing_comma(self):
        node = call_of('noise(1,).write(o0)')
        self.assertEqual(values(node), [1.0])

    def test_trailing_comma_after_mixed_keyword_tail(self):
        node = call_of('noise(1, seed: 2,).write(o0)')
        self.assertEqual(values(node), [1.0])
        self.assertEqual(kw_values(node), {'seed': 2.0})
        self.assertTrue(node.get('_mixedArgs'))


class DuplicateKeywordTests(unittest.TestCase):
    def test_last_value_wins(self):
        node = call_of('noise(seed: 1, seed: 2).write(o0)')
        self.assertEqual(kw_values(node), {'seed': 2.0})
        self.assertEqual(node.get('kwargs')['seed'].get('value'), 2.0)

    def test_last_value_wins_is_order_independent(self):
        node = call_of('noise(seed: 2, seed: 1).write(o0)')
        self.assertEqual(kw_values(node), {'seed': 1.0})

    def test_first_occurrence_position_is_not_kept(self):
        node = call_of('noise(seed: 1, octaves: 3, seed: 9).write(o0)')
        self.assertEqual(kw_values(node), {'seed': 9.0, 'octaves': 3.0})
        self.assertEqual(node['loc']['line'], 2)

    def test_three_occurrences_keep_the_third(self):
        node = call_of('noise(seed: 1, seed: 2, seed: 3).write(o0)')
        self.assertEqual(kw_values(node), {'seed': 3.0})


class UnclosedArgumentListTests(unittest.TestCase):
    def assertRejects(self, src, code, message, line, col):
        with self.assertRaises(DslSyntaxError) as caught:
            parse(lex(HEAD + src), registry())
        error = caught.exception
        self.assertEqual(error.diagnostic['code'], code)
        self.assertEqual((error.line, error.col), (line, col))
        self.assertEqual(str(error), '%s at line %d col %d' % (message, line, col))

    def test_missing_paren_blames_the_following_call(self):
        # The `render` on the next line is the token the list stops at, so the
        # diagnostic points at it (3:1) rather than at `1` on line 2.
        self.assertRejects('noise(seed: 1\nrender(o0)', 'P002', "Expect ')'", 3, 1)

    def test_missing_paren_at_end_of_file_blames_eof(self):
        # No trailing newline, so EOF sits just past `2` on the same line.
        self.assertRejects('noise(seed: 1, octaves: 2', 'P002', "Expect ')'", 2, 26)

    def test_missing_paren_after_positional_blames_next_call(self):
        self.assertRejects('noise(1, 2\nblur()', 'P002', "Expect ')'", 3, 1)


class InlineCommentTests(unittest.TestCase):
    """Canonical parseCall collects comments around `:`, `,` and before `)`."""

    def test_all_five_comment_slots(self):
        node = call_of('noise(seed /*a*/ : /*b*/ 1 /*c*/, /*d*/ octaves: 2 /*e*/)'
                       '.write(o0)')
        self.assertEqual(kw_values(node), {'seed': 1.0, 'octaves': 2.0})
        self.assertEqual(values(node), [])

    def test_comment_between_key_and_colon_only(self):
        self.assertEqual(kw_values(call_of('noise(seed /*a*/ : 1).write(o0)')),
                         {'seed': 1.0})

    def test_comment_after_colon_only(self):
        self.assertEqual(kw_values(call_of('noise(seed: /*b*/ 1).write(o0)')),
                         {'seed': 1.0})

    def test_comment_before_comma_and_paren(self):
        node = call_of('noise(1 /*c*/, 2 /*e*/).write(o0)')
        self.assertEqual(values(node), [1.0, 2.0])

    def test_comments_do_not_defeat_last_wins(self):
        node = call_of('noise(seed /*a*/ : 1, /*b*/ seed: /*c*/ 2).write(o0)')
        self.assertEqual(kw_values(node), {'seed': 2.0})

    def test_commented_trailing_comma(self):
        node = call_of('noise(seed: 1 /*a*/, /*b*/).write(o0)')
        self.assertEqual(kw_values(node), {'seed': 1.0})

    def test_comments_compile_like_the_comment_free_spelling(self):
        item = 'noise(seed /*a*/ : /*b*/ 1 /*c*/, /*d*/ octaves: 2 /*e*/).write(o0)\n'
        plain = 'noise(seed: 1, octaves: 2).write(o0)\n'
        expected = json.dumps(compile_graph(HEAD + plain, registry())['passes'],
                              sort_keys=True)
        self.assertIn('"effectKey": "synth.noise"', expected)
        self.assertEqual(json.dumps(compile_graph(HEAD + item, registry())['passes'],
                                    sort_keys=True), expected)


class CompiledEquivalenceTests(unittest.TestCase):
    """The accepted spellings must compile to the comma-free program."""

    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def passes(self, src):
        graph = compile_graph(HEAD + src, self.registry)
        return json.dumps(graph['passes'], sort_keys=True)

    def assertSameProgram(self, body, plain):
        expected = self.passes(plain)
        self.assertIn('synth.noise', expected)  # non-vacuity: a real pass ran
        self.assertEqual(self.passes(body), expected)

    def test_keyword_trailing_comma_compiles_like_no_trailing_comma(self):
        self.assertSameProgram('noise(seed: 1, octaves: 2,).write(o0)\n',
                              'noise(seed: 1, octaves: 2).write(o0)\n')

    def test_positional_trailing_comma_compiles_like_no_trailing_comma(self):
        self.assertSameProgram('noise(1, 2,).write(o0)\n', 'noise(1, 2).write(o0)\n')

    def test_duplicate_keyword_compiles_like_the_last_value_only(self):
        self.assertSameProgram('noise(seed: 1, seed: 2).write(o0)\n',
                              'noise(seed: 2).write(o0)\n')

    def test_duplicate_keyword_does_not_compile_like_the_first_value(self):
        self.assertNotEqual(self.passes('noise(seed: 1, seed: 2).write(o0)\n'),
                            self.passes('noise(seed: 1).write(o0)\n'))


class EmptyItemTests(unittest.TestCase):
    """The trailing-comma acceptance must not also accept empty arguments."""

    def assertRejects(self, src, code, message, line, col):
        with self.assertRaises(DslSyntaxError) as caught:
            parse(lex(HEAD + src), registry())
        error = caught.exception
        self.assertEqual(error.diagnostic['code'], code)
        self.assertEqual((error.line, error.col), (line, col))
        self.assertEqual(str(error), '%s at line %d col %d' % (message, line, col))

    def test_comma_only_argument_list_is_rejected(self):
        self.assertRejects('noise(,).write(o0)', 'P001', 'Unexpected token COMMA', 2, 7)

    def test_leading_comma_is_rejected(self):
        self.assertRejects('noise(,1).write(o0)', 'P001', 'Unexpected token COMMA', 2, 7)

    def test_doubled_comma_between_positionals_is_rejected(self):
        self.assertRejects('noise(1,,2).write(o0)', 'P001', 'Unexpected token COMMA', 2, 9)

    def test_doubled_comma_after_keyword_tail_is_rejected(self):
        self.assertRejects('noise(seed: 1, octaves: 2,,).write(o0)',
                           'P001', 'Unexpected token COMMA', 2, 27)


if __name__ == '__main__':
    unittest.main()
