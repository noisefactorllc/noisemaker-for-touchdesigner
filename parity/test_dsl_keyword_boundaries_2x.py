"""Reserved keyword, boolean and keyword-prefix boundaries in the 2.x DSL lexer.

Three obligations from reference/01-dsl-frontend.md §1.3–1.4, all offline and stdlib-only:

  1. Each of the fourteen frozen ``RESERVED_KEYWORDS`` lexes, when standalone, to exactly its
     documented keyword token with the whole word as lexeme and 1:1 start; the token kind is
     never ``IDENT``. Adjacent punctuation and keywords stay separate tokens with unsplit
     lexemes and unshifted columns, so a keyword is not consumed as a prefix of its neighbour.
  2. Identifier-shaped lexemes that merely start with a keyword (``trueValue``, ``falsehood``,
     ``searchPath``, ``let_1``, ``renderTarget``, ``writeMode``, ``if_cond``, ``returnVal``)
     lex as a single ``IDENT`` carrying the full lexeme in every context: bare, after a dot,
     as a call/kwarg key, and before a digit. Shape ``[A-Za-z_]`` then ``[A-Za-z0-9_]*`` is a
     maximal munch, so the keyword table cannot split them at the prefix.
  3. The keyword table is matched against the exact lexeme, so ``TRUE``, ``FALSE``, ``True``,
     ``Search`` and ``Let`` lex as ``IDENT`` — no case folding in either direction.

Non-vacuity: every expected stream is spelled out token-for-token (type, lexeme, line, col)
rather than filtered, so a lexer that emitted a keyword plus a trailing ``IDENT``, dropped a
character, or folded case fails. Item 2 also runs end to end: a keyword-prefix name bound by
``let`` and read as a parameter reaches the compiled graph exactly like a neutral name.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler import compile_dsl  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402

KEYWORDS = [
    ('search', 'SEARCH'), ('let', 'LET'), ('render', 'RENDER'), ('write', 'WRITE'),
    ('write3d', 'WRITE3D'), ('true', 'TRUE'), ('false', 'FALSE'), ('subchain', 'SUBCHAIN'),
    ('if', 'IF'), ('elif', 'ELIF'), ('else', 'ELSE'), ('break', 'BREAK'),
    ('continue', 'CONTINUE'), ('return', 'RETURN'),
]
PREFIXED = ['trueValue', 'falsehood', 'searchPath', 'let_1', 'renderTarget', 'writeMode',
            'if_cond', 'returnVal']
MIXED_CASE = ['TRUE', 'FALSE', 'True', 'Search', 'Let']
SEARCH = 'search synth\n'
REGISTRY = None


def setUpModule():
    global REGISTRY
    REGISTRY = EffectRegistry.load_from_directory()


def stream(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def parse_source(src):
    return parse(lex(src), REGISTRY)


class StandaloneKeywordTests(unittest.TestCase):
    def test_each_reserved_word_lexes_to_its_keyword_token(self):
        for word, kind in KEYWORDS:
            self.assertEqual([(kind, word, 1, 1), ('EOF', '', 1, len(word) + 1)],
                             stream(word), word)

    def test_keyword_kind_is_never_ident(self):
        kinds = [stream(word)[0][0] for word, _ in KEYWORDS]
        self.assertEqual([k for k in kinds if k == 'IDENT'], [])

    def test_keywords_around_punctuation_stay_separate_and_unshifted(self):
        self.assertEqual(
            [('LET', 'let', 1, 1), ('TRUE', 'true', 1, 5), ('EQUAL', '=', 1, 10),
             ('FALSE', 'false', 1, 12), ('EOF', '', 1, 17)],
            stream('let true = false'))
        self.assertEqual(
            [('SEARCH', 'search', 1, 1), ('IDENT', 'synth', 1, 8),
             ('IF', 'if', 2, 1), ('LPAREN', '(', 2, 4), ('TRUE', 'true', 2, 5),
             ('RPAREN', ')', 2, 9), ('LBRACE', '{', 2, 11), ('BREAK', 'break', 2, 13),
             ('SEMICOLON', ';', 2, 18), ('RBRACE', '}', 2, 20), ('ELSE', 'else', 2, 22),
             ('LBRACE', '{', 2, 27), ('CONTINUE', 'continue', 2, 29),
             ('SEMICOLON', ';', 2, 37), ('RBRACE', '}', 2, 39), ('EOF', '', 2, 40)],
            stream(SEARCH + 'if (true) { break; } else { continue; }'))

    def test_write3d_is_not_reached_from_the_write_rule(self):
        self.assertEqual(('WRITE3D', 'write3d', 1, 1), stream('write3d')[0])
        self.assertEqual(('WRITE', 'write', 1, 1), stream('write')[0])


class KeywordPrefixIdentifierTests(unittest.TestCase):
    def test_prefix_names_lex_as_one_ident(self):
        for name in PREFIXED:
            self.assertEqual([('IDENT', name, 1, 1), ('EOF', '', 1, len(name) + 1)],
                             stream(name), name)

    def test_prefix_names_stay_whole_before_digits_symbols_and_member_dots(self):
        # `[A-Za-z0-9_]*` continues the same lexeme, so a trailing digit joins the name
        # instead of starting a NUMBER — the keyword table never sees a truncated prefix.
        for name in PREFIXED:
            self.assertEqual([('IDENT', name + '1', 1, 1), ('EOF', '', 1, len(name) + 2)],
                             stream(name + '1'), name)
            self.assertEqual([('IDENT', name, 1, 1), ('EQUAL', '=', 1, len(name) + 1),
                              ('EOF', '', 1, len(name) + 2)], stream(name + '='), name)
            self.assertEqual([('IDENT', 'x', 1, 1), ('DOT', '.', 1, 2),
                              ('IDENT', name, 1, 3), ('EOF', '', 1, len(name) + 3)],
                             stream('x.' + name), name)

    def test_prefix_names_are_ident_keywords_are_not_interchangeable(self):
        # Same suffix, different leading lexeme: `true` is a keyword, `trueValue` is not.
        for name, kind in (('trueValue', 'TRUE'), ('falsehood', 'FALSE'),
                           ('searchPath', 'SEARCH'), ('if_cond', 'IF')):
            self.assertEqual([('IDENT', name, 1, 1), ('EOF', '', 1, len(name) + 1)],
                             stream(name))
            self.assertNotEqual(kind, 'IDENT')

    def test_prefix_name_binds_as_let_name_and_kwarg_key(self):
        ast = parse_source(SEARCH + 'let trueValue = 3.5\n'
                                   'noise(trueValue: 1, scaleX: trueValue).write(o1)\n'
                                   'render(o1)\n')
        self.assertEqual(['trueValue'], [v['name'] for v in ast['vars']])
        call = ast['plans'][0]['chain'][0]
        self.assertEqual(['trueValue', 'scaleX'], list(call['kwargs']))
        self.assertEqual({'type': 'Ident', 'name': 'trueValue'}, call['kwargs']['scaleX'])

    def test_prefix_name_reaches_the_graph_like_a_neutral_name(self):
        def graph(name):
            return compile_dsl(SEARCH + 'let %s = 3.5\nnoise(scaleX: %s).write(o1)\n'
                               'render(o1)\n' % (name, name))
        expected = graph('zz_boundary_probe')
        self.assertEqual(3.5, expected['passes'][0]['uniforms']['scaleX'])
        for name in PREFIXED:
            got = graph(name)
            self.assertEqual(3.5, got['passes'][0]['uniforms']['scaleX'], name)
            self.assertEqual(expected['passes'], got['passes'], name)


class CaseSensitivityTests(unittest.TestCase):
    def test_mixed_and_upper_case_words_are_ident_not_keywords(self):
        for word in MIXED_CASE:
            self.assertEqual([('IDENT', word, 1, 1), ('EOF', '', 1, len(word) + 1)],
                             stream(word), word)

    def test_case_variants_are_not_folded_onto_keyword_kinds(self):
        spellings = {word: stream(word)[0][0] for word, _ in KEYWORDS}
        for word in MIXED_CASE:
            self.assertNotIn(stream(word)[0][0], set(spellings.values()), word)

    def test_upper_case_name_binds_as_let_name(self):
        ast = parse_source(SEARCH + 'let Search = 3.5\nnoise(scaleX: Search).write(o1)\n'
                                   'render(o1)\n')
        self.assertEqual(['Search'], [v['name'] for v in ast['vars']])
        self.assertEqual({'type': 'Ident', 'name': 'Search'},
                         ast['plans'][0]['chain'][0]['kwargs']['scaleX'])


if __name__ == '__main__':
    unittest.main()
