"""Boolean/null spellings and case-sensitive keywords in the 2.x DSL lexer.

Canonical oracle: shaders/src/lang/lexer.js:8-23 (noisemaker 2.x, ebb7d1013c2b)
-- RESERVED_KEYWORDS is exactly ``let, render, write, write3d, true, false,
if, elif, else, break, continue, return, search, subchain``.

  1. ``true`` -> TRUE("true"), ``false`` -> FALSE("false").
  2. Keywords are case-sensitive and lowercase only. ``SEARCH``, ``Search``,
     ``LET``, ``RENDER``, ``READ``, ``WRITE``, ``SUBCHAIN`` are IDENT; no case
     folding in either direction.
  3. ``read`` is NOT in RESERVED_KEYWORDS, so it lexes as IDENT("read"). The
     Read node is built from an IDENT lexeme, and ``read`` stays usable as a
     ``let`` name, a kwarg key, a kwarg value and a member tail. Emitting a
     READ token would diverge from canonical 2.x.
  4. There is no null literal: ``null``, ``none`` and ``shaders`` lex as IDENT,
     as do ``NULL``, ``None`` and ``SHADERS``.
  5. Maximal munch: ``true1``, ``null_x`` are single IDENTs; a keyword prefix is
     never split off an identifier.

Streams are spelled out token-for-token (type, lexeme, line, col) so a lexer
that split, truncated or case-folded a lexeme fails. The boolean and null cases
also run through the parser: IDENT stays an Ident node, TRUE/FALSE become
Boolean nodes.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402

BOOLEANS = [('true', 'TRUE', True), ('false', 'FALSE', False)]

# lexer.js:8-23, verbatim. Nothing outside this list may lex as a keyword.
CANONICAL_KEYWORDS = ['break', 'continue', 'elif', 'else', 'false', 'if', 'let',
                      'render', 'return', 'search', 'subchain', 'true', 'write',
                      'write3d']

# Lowercase words that are deliberately absent from RESERVED_KEYWORDS.
IDENT_WORDS = ['read', 'null', 'none', 'shaders']

# Case variants: canonical keywords in the wrong case, plus wrong-case words that
# look like literals. Every one of these must lex as IDENT.
NON_KEYWORDS = ['SEARCH', 'Search', 'LET', 'RENDER', 'READ', 'WRITE', 'SUBCHAIN',
                'True', 'FALSE', 'NULL', 'None']

PREFIXED = ['true1', 'null_x']

REGISTRY = None


def setUpModule():
    global REGISTRY
    REGISTRY = EffectRegistry.load_from_directory()


def stream(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def only_word(src):
    return stream(src)[0][0]


class BooleanLiteralTests(unittest.TestCase):
    def test_true_and_false_lex_to_boolean_tokens(self):
        for word, kind, _ in BOOLEANS:
            self.assertEqual([(kind, word, 1, 1), ('EOF', '', 1, len(word) + 1)],
                             stream(word), word)

    def test_booleans_in_context_stay_separate_tokens(self):
        self.assertEqual(
            [('LET', 'let', 1, 1), ('IDENT', 'u', 1, 5), ('EQUAL', '=', 1, 7),
             ('TRUE', 'true', 1, 9), ('SEMICOLON', ';', 1, 13),
             ('LET', 'let', 2, 1), ('IDENT', 'v', 2, 5), ('EQUAL', '=', 2, 7),
             ('FALSE', 'false', 2, 9), ('EOF', '', 2, 14)],
            stream('let u = true;\nlet v = false'))

    def test_booleans_keep_exact_positions_inside_a_call(self):
        self.assertEqual(
            [('IDENT', 'noise', 1, 1), ('LPAREN', '(', 1, 6),
             ('IDENT', 'scaleX', 1, 7), ('COLON', ':', 1, 13),
             ('TRUE', 'true', 1, 14), ('RPAREN', ')', 1, 18),
             ('EOF', '', 1, 19)],
            stream('noise(scaleX:true)'))

    def test_booleans_reach_the_parser_as_boolean_nodes(self):
        ast = parse(lex('search synth\nnoise(scaleX: true, scaleY: false).write(o1)\n'),
                    REGISTRY)
        kwargs = ast['plans'][0]['chain'][0]['kwargs']
        self.assertEqual(True, kwargs['scaleX']['value'])
        self.assertEqual('Boolean', kwargs['scaleX']['type'])
        self.assertEqual(False, kwargs['scaleY']['value'])


class ReservedKeywordTableTests(unittest.TestCase):
    def test_reserved_table_is_exactly_the_canonical_fourteen(self):
        # Pins lexer.js:8-23 as a set: every canonical keyword is a keyword and
        # nothing else is, so adding `read`/`null`/`none` to the table fails here.
        kinds = {word: only_word(word) for word in CANONICAL_KEYWORDS}
        self.assertEqual([], sorted(w for w, k in kinds.items() if k == 'IDENT'))
        self.assertEqual(14, len(CANONICAL_KEYWORDS))

    def test_words_outside_the_table_are_ident(self):
        for word in IDENT_WORDS:
            self.assertEqual([('IDENT', word, 1, 1), ('EOF', '', 1, len(word) + 1)],
                             stream(word), word)


class LowercaseKeywordTests(unittest.TestCase):
    def test_lowercase_keywords_lex_to_their_token_kind(self):
        for word in CANONICAL_KEYWORDS:
            if word in ('true', 'false'):
                continue  # covered by BooleanLiteralTests
            self.assertEqual(word.upper(), only_word(word), word)
            self.assertEqual([(only_word(word), word, 1, 1),
                              ('EOF', '', 1, len(word) + 1)], stream(word), word)

    def test_keyword_kind_is_never_ident(self):
        kinds = [only_word(w) for w in CANONICAL_KEYWORDS]
        self.assertEqual([], [k for k in kinds if k == 'IDENT'])

    def test_lowercase_keywords_in_context_stay_separate_tokens(self):
        self.assertEqual(
            [('SEARCH', 'search', 1, 1), ('IDENT', 'synth', 1, 8),
             ('EOF', '', 1, 13)],
            stream('search synth'))
        self.assertEqual(
            [('LET', 'let', 1, 1), ('IDENT', 'a', 1, 5), ('EQUAL', '=', 1, 7),
             ('NUMBER', '1', 1, 9), ('SEMICOLON', ';', 1, 10),
             ('LET', 'let', 2, 1), ('IDENT', 'b', 2, 5), ('EQUAL', '=', 2, 7),
             ('TRUE', 'true', 2, 9), ('EOF', '', 2, 13)],
            stream('let a = 1;\nlet b = true'))

    def test_read_lexes_as_ident_and_still_builds_a_read_node(self):
        # `read` is not in RESERVED_KEYWORDS (lexer.js:8-23); the Read node is
        # built from an IDENT lexeme by lexeme match.
        self.assertEqual([('IDENT', 'read', 1, 1), ('EOF', '', 1, 5)], stream('read'))
        ast = parse(lex('search synth\nread(o0).write(o1)\n'), REGISTRY)
        self.assertEqual('Read', ast['plans'][0]['chain'][0]['type'])
        self.assertEqual({'type': 'OutputRef', 'name': 'o0'},
                         ast['plans'][0]['chain'][0]['surface'])

    def test_read_still_works_as_let_name_kwarg_key_and_member_tail(self):
        ast = parse(lex('search synth\nlet read = 1\n'
                        'noise(read: 1, scaleX: read).write(o1)\n'), REGISTRY)
        self.assertEqual(['read'], [v['name'] for v in ast['vars']])
        kwargs = ast['plans'][0]['chain'][0]['kwargs']
        self.assertEqual(['read', 'scaleX'], list(kwargs))
        self.assertEqual({'type': 'Ident', 'name': 'read'}, kwargs['scaleX'])


class CaseSensitivityTests(unittest.TestCase):
    def test_capitalised_and_upper_spellings_are_ident(self):
        for word in NON_KEYWORDS:
            self.assertEqual([('IDENT', word, 1, 1), ('EOF', '', 1, len(word) + 1)],
                             stream(word), word)

    def test_case_variants_never_borrow_a_keyword_kind(self):
        kinds = {only_word(w) for w in CANONICAL_KEYWORDS}
        for word in NON_KEYWORDS:
            self.assertNotIn(only_word(word), kinds, word)

    def test_upper_spelling_of_a_keyword_is_a_usable_name(self):
        ast = parse(lex('search synth\nlet READ = 3.5\nnoise(scaleX: READ).write(o1)\n'),
                    REGISTRY)
        self.assertEqual(['READ'], [v['name'] for v in ast['vars']])
        self.assertEqual({'type': 'Ident', 'name': 'READ'},
                         ast['plans'][0]['chain'][0]['kwargs']['scaleX'])


class NullAndPrefixBoundaryTests(unittest.TestCase):
    def test_null_none_and_shaders_are_ident_not_literals(self):
        for word in ('null', 'none', 'shaders', 'NULL', 'None', 'SHADERS'):
            self.assertEqual([('IDENT', word, 1, 1), ('EOF', '', 1, len(word) + 1)],
                             stream(word), word)

    def test_null_like_word_in_argument_position_stays_an_ident(self):
        ast = parse(lex('search synth\nnoise(scaleX: null, scaleY: none).write(o1)\n'),
                    REGISTRY)
        kwargs = ast['plans'][0]['chain'][0]['kwargs']
        self.assertEqual({'type': 'Ident', 'name': 'null'}, kwargs['scaleX'])
        self.assertEqual({'type': 'Ident', 'name': 'none'}, kwargs['scaleY'])

    def test_keyword_prefix_is_never_split_off_an_identifier(self):
        for word in PREFIXED:
            self.assertEqual([('IDENT', word, 1, 1), ('EOF', '', 1, len(word) + 1)],
                             stream(word), word)

    def test_longer_identifier_sharing_a_keyword_prefix_stays_one_token(self):
        for word in ('truex', 'falsey', 'write3dx', 'searching', 'let_1', 'read2',
                     'returns'):
            self.assertEqual([('IDENT', word, 1, 1), ('EOF', '', 1, len(word) + 1)],
                             stream(word), word)


if __name__ == '__main__':
    unittest.main()
