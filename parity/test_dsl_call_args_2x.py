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


class CommentBoundaryTests(unittest.TestCase):
    """Where a comment may sit without adding, dropping or merging an item."""

    def test_comment_only_argument_list_is_empty(self):
        node = call_of('noise(/*a*/).write(o0)')
        self.assertEqual(values(node), [])
        self.assertEqual(kw_values(node), {})
        self.assertNotIn('_mixedArgs', node)

    def test_comment_between_positionals_keeps_both_and_mixed_flag(self):
        node = call_of('noise(1 /*c*/, /*d*/ seed: 2, 3 /*e*/).write(o0)')
        self.assertEqual(values(node), [1.0, 3.0])
        self.assertEqual(kw_values(node), {'seed': 2.0})
        self.assertTrue(node.get('_mixedArgs'))

    def test_duplicate_keyword_across_comment_slots_keeps_last(self):
        node = call_of('noise(seed /*a*/ : 1, seed: /*b*/ 2).write(o0)')
        self.assertEqual(kw_values(node), {'seed': 2.0})
        # The retained node is the second value literal, after its comment.
        self.assertEqual(node['kwargs']['seed']['loc'], {'line': 2, 'col': 35})

    def test_multiline_key_and_colon_still_form_a_kwarg(self):
        node = call_of('noise(seed\n:\n1).write(o0)')
        self.assertEqual(kw_values(node), {'seed': 1.0})
        self.assertEqual(values(node), [])


class CommentSwallowsCommaTests(unittest.TestCase):
    """A comment before `)` must not turn `, ,` into a single trailing comma."""

    def assertRejects(self, src, code, message, line, col):
        with self.assertRaises(DslSyntaxError) as caught:
            parse(lex(HEAD + src), registry())
        error = caught.exception
        self.assertEqual(error.diagnostic['code'], code)
        self.assertEqual((error.line, error.col), (line, col))
        self.assertEqual(str(error), '%s at line %d col %d' % (message, line, col))

    def test_commented_doubled_comma_is_rejected(self):
        self.assertRejects('noise(1, /*c*/ ,).write(o0)',
                           'P001', 'Unexpected token COMMA', 2, 16)

    def test_commented_leading_comma_is_rejected(self):
        self.assertRejects('noise(/*c*/, 1).write(o0)',
                           'P001', 'Unexpected token COMMA', 2, 12)

    def test_comment_then_eof_after_comma_is_eof_not_expect_paren(self):
        # The comment is consumed before `)`, so the list is still open and the
        # lexer's EOF (blamed at the comment's end) is what stops it.
        self.assertRejects('noise(1, /*c*/', 'P001', 'Unexpected token EOF', 2, 15)

    def test_nested_array_trailing_comma_is_scoped_to_the_literal(self):
        node = call_of('noise([1,], 2,).write(o0)')
        self.assertEqual(node['args'][0]['type'], 'ArrayLiteral')
        self.assertEqual(node['args'][0]['elements'][0]['value'], 1.0)
        self.assertEqual(values(node)[1:], [2.0])

    def test_commented_trailing_comma_compiles_like_no_comma(self):
        expected = json.dumps(compile_graph(HEAD + 'noise(1, 2).write(o0)\n',
                                            registry())['passes'], sort_keys=True)
        self.assertIn('synth.noise', expected)
        self.assertEqual(json.dumps(compile_graph(
            HEAD + 'noise(1 /*a*/, /*b*/ 2 /*c*/, /*d*/).write(o0)\n',
            registry())['passes'], sort_keys=True), expected)


class TrailingCommaInterplayTests(unittest.TestCase):
    """A trailing comma must not disturb any other argument-list rule.

    Each case pairs the accepted spelling with the comma-free one so a
    regression cannot pass by rejecting both.
    """

    def passes(self, src):
        return json.dumps(compile_graph(HEAD + src, registry())['passes'],
                          sort_keys=True)

    def assertSameProgram(self, body, plain):
        expected = self.passes(plain)
        self.assertIn('synth.noise', expected)  # non-vacuity
        self.assertEqual(self.passes(body), expected)

    def test_mixed_call_keeps_cursor_binding_with_trailing_comma(self):
        node = call_of('noise(seed: 2, 4,).write(o0)')
        self.assertIs(node.get('_mixedArgs'), True)
        self.assertEqual(values(node), [4.0])
        self.assertEqual(kw_values(node), {'seed': 2.0})
        # The positional keeps its own source position: it is the second slot,
        # not the first parameter's slot.
        self.assertEqual(node['args'][0]['loc'], {'line': 2, 'col': 16})
        self.assertEqual(node['kwargs']['seed']['loc'], {'line': 2, 'col': 13})

    def test_mixed_call_with_trailing_comma_compiles_like_no_comma(self):
        self.assertSameProgram('noise(seed: 2, 4,).write(o0)\n',
                               'noise(seed: 2, 4).write(o0)\n')

    def test_duplicate_keyword_with_trailing_comma_keeps_the_last(self):
        node = call_of('noise(seed: 1, octaves: 3, seed: 9,).write(o0)')
        self.assertEqual(kw_values(node), {'seed': 9.0, 'octaves': 3.0})
        self.assertEqual(list(node['kwargs']), ['seed', 'octaves'])

    def test_duplicate_keyword_with_trailing_comma_compiles_like_last_only(self):
        self.assertSameProgram('noise(seed: 1, octaves: 3, seed: 9,).write(o0)\n',
                               'noise(seed: 9, octaves: 3).write(o0)\n')

    def test_whitespace_before_the_trailing_comma_is_irrelevant(self):
        for src, want in (('noise(1, 2 , ).write(o0)', [1.0, 2.0]),
                          ('noise( 1 , 2 , ) .write(o0)', [1.0, 2.0])):
            node = call_of(src)
            self.assertEqual(values(node), want)
            self.assertEqual(kw_values(node), {})
            self.assertNotIn('_mixedArgs', node)

    def test_comment_after_the_trailing_comma_of_a_mixed_call(self):
        node = call_of('noise(1, seed: 2, /*tail*/).write(o0)')
        self.assertEqual(values(node), [1.0])
        self.assertEqual(kw_values(node), {'seed': 2.0})
        self.assertIs(node.get('_mixedArgs'), True)

    def test_nested_call_keeps_its_own_trailing_comma(self):
        node = call_of('noise(noise(1,), 2,).write(o0)')
        inner, second = node['args']
        self.assertEqual(inner['type'], 'Call')
        self.assertEqual([a.get('value') for a in inner['args']], [1.0])
        self.assertEqual(second.get('value'), 2.0)
        self.assertEqual(second['loc'], {'line': 2, 'col': 18})
        self.assertNotIn('_mixedArgs', node)
        self.assertNotIn('_mixedArgs', inner)

    def test_nested_call_inside_a_kwarg_keeps_its_trailing_comma(self):
        node = call_of('noise(seed: noise(2,),).write(o0)')
        seed = node['kwargs']['seed']
        self.assertEqual(seed['type'], 'Call')
        self.assertEqual([a.get('value') for a in seed['args']], [2.0])
        self.assertEqual(values(node), [])


class UnclosedListBoundaryTests(unittest.TestCase):
    """Unclosed `(...)` diagnostics differ by what the list was waiting for,
    and the difference is the whole point: a dangling `,` makes the parser ask
    for an argument (P001 at EOF), while a complete item makes it ask only for
    `)` (P002 at the token or trailing comment that ends the input).
    """

    def error_of(self, src):
        with self.assertRaises(DslSyntaxError) as caught:
            parse(lex(HEAD + src), registry())
        return caught.exception

    def test_dangling_comma_at_eof_asks_for_an_argument(self):
        error = self.error_of('noise(1,')
        self.assertEqual(error.diagnostic['code'], 'P001')
        self.assertEqual((error.line, error.col), (2, 9))
        self.assertEqual(str(error), 'Unexpected token EOF at line 2 col 9')

    def test_dangling_comma_then_comment_at_eof_still_asks_for_an_argument(self):
        error = self.error_of('noise(1, /*c*/')
        self.assertEqual(error.diagnostic['code'], 'P001')
        self.assertEqual((error.line, error.col), (2, 15))

    def test_complete_item_then_comment_at_eof_asks_only_for_paren(self):
        for src, col in (('noise(1 /*c*/', 14), ('noise(seed: 1 /*c*/', 20)):
            error = self.error_of(src)
            self.assertEqual(error.diagnostic['code'], 'P002')
            self.assertEqual((error.line, error.col), (2, col))
            self.assertEqual(str(error), "Expect ')' at line 2 col %d" % col)

    def test_missing_comma_between_items_is_not_read_as_a_trailing_comma(self):
        error = self.error_of('noise(1 2).write(o0)')
        self.assertEqual(error.diagnostic['code'], 'P002')
        self.assertEqual((error.line, error.col), (2, 9))


class ArgumentParseIsolationTests(unittest.TestCase):
    """One rejected program must leave no residue for the next parse."""

    def passes(self, src):
        return json.dumps(compile_graph(HEAD + src, registry())['passes'],
                          sort_keys=True)

    def test_rejected_call_does_not_poison_a_later_compile(self):
        good = 'noise(seed: 1, octaves: 2,).write(o0)\n'
        expected = self.passes(good)
        self.assertIn('synth.noise', expected)
        for bad in ('noise(seed: ).write(o0)\n', 'noise(,).write(o0)\n',
                    'noise(1,,2).write(o0)\n'):
            with self.assertRaises(DslSyntaxError):
                compile_graph(HEAD + bad, registry())
            self.assertEqual(self.passes(good), expected)

    def test_nesting_cap_rejection_does_not_lower_the_budget(self):
        # 512 signs is the rejected step; the next parse must still accept 511.
        with self.assertRaises(DslSyntaxError) as caught:
            parse(lex(HEAD + ('noise(%s1).write(o0)' % ('-' * 512))), registry())
        self.assertEqual(caught.exception.diagnostic['code'], 'P001')
        node = call_of('noise(%s1).write(o0)' % ('-' * 511))
        self.assertEqual(node['args'][0]['value'], -1.0)

    def test_each_parse_returns_independent_kwarg_nodes(self):
        src = 'noise(seed: 1, octaves: 2).write(o0)'
        first = call_of(src)
        first['kwargs']['seed']['value'] = 99.0
        second = call_of(src)
        self.assertEqual(second['kwargs']['seed']['value'], 1.0)

    def test_reparsing_the_same_token_list_is_stable(self):
        tokens = lex(HEAD + 'noise(seed: 1,).write(o0)')
        first = json.dumps(parse(list(tokens), registry())['plans'][0]['chain'][0],
                           sort_keys=True)
        second = json.dumps(parse(list(tokens), registry())['plans'][0]['chain'][0],
                            sort_keys=True)
        self.assertEqual(first, second)


class SpecialFormArgumentListTests(unittest.TestCase):
    """`from`/`osc`/`read`/`read3d` parse their own argument list, not `noise`'s.

    reference/01 §4.2 gives each transform its own positional precedence
    (`read`: `args[0] || kwargs.tex`; `read3d`: `tex3d: args[0] || kwargs.tex3d`,
    `geo: args[1] || kwargs.geo`), so a trailing comma must yield the same node
    as the comma-free spelling and must not shift which slot wins. `osc` only
    rewrites to a descriptor when it is bare or all-kwargs, so the trailing
    comma must not change that branch.
    """

    def test_read_trailing_comma_matches_the_comma_free_spelling(self):
        for body, plain in (('read(o0,).write(o0)', 'read(o0).write(o0)'),
                            ('read(tex: o0,).write(o0)', 'read(tex: o0).write(o0)')):
            self.assertEqual(json.dumps(call_of(body), sort_keys=True),
                             json.dumps(call_of(plain), sort_keys=True))

    def test_read_positional_outranks_the_tex_kwarg(self):
        # §4.2: `args[0] || kwargs.tex`, so the positional wins in either order
        # and the trailing comma does not promote the kwarg.
        for src in ('read(o0, tex: o1,).write(o0)',
                    'read(tex: o1, o0,).write(o0)'):
            node = call_of(src)
            self.assertEqual(node['type'], 'Read')
            self.assertEqual(node['surface']['name'], 'o0')

    def test_read3d_keeps_slot_precedence_with_a_trailing_comma(self):
        node = call_of('read3d(o0, geo: mesh,).write(o0)')
        self.assertEqual(node['type'], 'Read3D')
        self.assertEqual(node['tex3d']['name'], 'o0')
        self.assertEqual(node['geo']['name'], 'mesh')

    def test_read3d_kwarg_does_not_promote_a_lone_positional(self):
        # One positional is `tex3d`; the explicit `tex3d:` never moves it into
        # the `geo` slot, so `geo` stays unset (§4.2).
        node = call_of('read3d(mesh, tex3d: o0,).write(o0)')
        self.assertEqual(node['type'], 'Read3D')
        self.assertEqual(node['tex3d']['name'], 'mesh')
        self.assertIsNone(node.get('geo'))

    def test_osc_trailing_comma_does_not_change_descriptor_detection(self):
        for body, plain in (('osc(1,).write(o0)', 'osc(1).write(o0)'),
                            ('osc(type: sin,).write(o0)', 'osc(type: sin).write(o0)')):
            self.assertEqual(json.dumps(call_of(body), sort_keys=True),
                             json.dumps(call_of(plain), sort_keys=True))
        # Non-vacuity: the all-kwargs spelling really does rewrite, and the
        # positional one really does not.
        self.assertEqual(call_of('osc(type: sin,).write(o0)')['oscType']['name'], 'sin')
        self.assertNotIn('oscType', call_of('osc(1,).write(o0)'))

    def test_from_trailing_comma_reaches_the_inner_call_arguments(self):
        for body in ('from(synth, noise(seed: 1,),)',
                     'from(synth, noise(seed: 1),)'):
            node = call_of(body)
            self.assertEqual(node['name'], 'noise')
            self.assertEqual(node['kwargs']['seed']['value'], 1.0)
            self.assertEqual(node['args'], [])


if __name__ == '__main__':
    unittest.main()
