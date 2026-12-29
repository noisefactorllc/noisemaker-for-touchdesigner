"""Boolean/null literals and case-sensitive keyword lexing in the 2.x DSL.

Canonical 2.x contract (noisemaker-2.x ``shaders/src/lang/lexer.js``; mirrored by
reference/01-dsl-frontend.md §1.3-1.4):

  1. Lowercase ``true`` / ``false`` lex as ``TRUE`` / ``FALSE`` and parse to
     ``Boolean`` nodes wherever an expression is accepted — positional call
     arguments, kwarg values, ``let`` initialisers and ``subchain`` bodies.
  2. ``null`` and ``none`` are NOT literals: they lex as ``IDENT`` and stay
     ``Ident`` nodes, in every position.
  3. The keyword table is matched against the exact lexeme with no case folding,
     so ``True``, ``FALSE``, ``TRUE``, ``False``, ``NULL``, ``None`` lex as
     ``IDENT``.
  4. Identifier lexing is a maximal munch over ``[A-Za-z0-9_]*``, so a keyword
     prefix glued to more name characters is one ``IDENT``: ``true1``,
     ``false_``, ``nullx``, ``none0``.
  5. Reserved DSL keywords (``search``, ``render``, ``let``, ``subchain``,
     ``write``, ``read``) are strictly lowercase: ``SEARCH``, ``RENDER``,
     ``LET``, ``SUBCHAIN``, ``Search``, ``let_x``, ``render_out``,
     ``subchain_a`` lex as plain ``IDENT``.

Every expected stream is spelled out token-for-token (type, lexeme, line, col),
so a lexer that case-folded, split a lexeme at a keyword prefix, or emitted an
extra trailing token fails here. The boolean and cased-identifier cases also run
end to end through the parser (and, for booleans, the compiler), so a token-level
fix that changes AST shape cannot pass unnoticed.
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

BOOLEANS = [('true', 'TRUE', True), ('false', 'FALSE', False)]

# Null-ish words: absent from RESERVED_KEYWORDS in every case spelling.
NULL_WORDS = ['null', 'none', 'NULL', 'None']

# Keyword prefixes glued to further name characters.
GLUED = ['true1', 'false_', 'nullx', 'none0']

# Reserved DSL keywords that must stay lowercase-only.
LOWERCASE_KEYWORDS = [('search', 'SEARCH'), ('render', 'RENDER'), ('let', 'LET'),
                      ('subchain', 'SUBCHAIN'), ('write', 'WRITE')]

# Wrong-case / glued spellings of reserved keywords: all plain IDENT.
NON_KEYWORDS = ['SEARCH', 'RENDER', 'LET', 'SUBCHAIN', 'Search',
                'let_x', 'render_out', 'subchain_a']

REGISTRY = None


def setUpModule():
    global REGISTRY
    REGISTRY = EffectRegistry.load_from_directory()


def stream(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def parse_source(src):
    return parse(lex(src), REGISTRY)


class BooleanLiteralLexingTests(unittest.TestCase):
    def test_true_and_false_lex_to_boolean_tokens(self):
        for word, kind, _ in BOOLEANS:
            self.assertEqual([(kind, word, 1, 1), ('EOF', '', 1, len(word) + 1)],
                             stream(word), word)

    def test_booleans_inside_a_call_keep_exact_positions(self):
        self.assertEqual(
            [('IDENT', 'noise', 1, 1), ('LPAREN', '(', 1, 6),
             ('IDENT', 'a', 1, 7), ('COLON', ':', 1, 8),
             ('TRUE', 'true', 1, 10), ('COMMA', ',', 1, 14),
             ('IDENT', 'b', 1, 16), ('COLON', ':', 1, 17),
             ('FALSE', 'false', 1, 19), ('RPAREN', ')', 1, 24),
             ('EOF', '', 1, 25)],
            stream('noise(a: true, b: false)'))

    def test_boolean_kind_is_never_ident(self):
        self.assertEqual([], [stream(w)[0][0] for w, _, _ in BOOLEANS if
                              stream(w)[0][0] == 'IDENT'])


class BooleanParsingTests(unittest.TestCase):
    def test_booleans_parse_to_boolean_nodes_in_positional_and_kwarg_args(self):
        ast = parse_source('search synth\n'
                           'noise(true, false, scaleX: true).write(o1)\n'
                           'render(o1)\n')
        call = ast['plans'][0]['chain'][0]
        self.assertEqual([('Boolean', True), ('Boolean', False)],
                         [(a['type'], a['value']) for a in call['args']])
        kwarg = call['kwargs']['scaleX']
        self.assertEqual(('Boolean', True), (kwarg['type'], kwarg['value']))

    def test_booleans_parse_inside_a_let_initialiser(self):
        ast = parse_source('search synth\nlet flag = false\n'
                           'noise(wrap: flag).write(o1)\nrender(o1)\n')
        expr = ast['vars'][0]['expr']
        self.assertEqual(('Boolean', False), (expr['type'], expr['value']))

    def test_booleans_parse_inside_a_subchain_body(self):
        ast = parse_source('search synth\n'
                           'read(o0).subchain(name: "n") '
                           '{ .noise(wrap: true, ridges: false) }.write(o1)\n'
                           'render(o1)\n')
        sub = ast['plans'][0]['chain'][1]
        self.assertEqual('Subchain', sub['type'])
        kwargs = sub['body'][0]['kwargs']
        self.assertEqual(True, kwargs['wrap']['value'])
        self.assertEqual(False, kwargs['ridges']['value'])

    def test_booleans_reach_the_compiled_graph_as_boolean_uniforms(self):
        def graph(src):
            return compile_dsl(src)['passes'][0]['uniforms']
        self.assertIs(False, graph('search synth\nnoise(wrap: false).write(o1)\n'
                                  'render(o1)\n')['wrap'])
        self.assertIs(True, graph('search synth\nnoise(ridges: true).write(o1)\n'
                                  'render(o1)\n')['ridges'])


class NullIsNotALiteralTests(unittest.TestCase):
    def test_null_and_none_lex_as_ident_in_every_case_spelling(self):
        for word in NULL_WORDS:
            self.assertEqual([('IDENT', word, 1, 1), ('EOF', '', 1, len(word) + 1)],
                             stream(word), word)

    def test_null_like_words_in_argument_position_stay_ident_nodes(self):
        ast = parse_source('search synth\n'
                           'noise(scaleX: null, scaleY: none).write(o1)\n'
                           'render(o1)\n')
        kwargs = ast['plans'][0]['chain'][0]['kwargs']
        self.assertEqual({'type': 'Ident', 'name': 'null'}, kwargs['scaleX'])
        self.assertEqual({'type': 'Ident', 'name': 'none'}, kwargs['scaleY'])

    def test_cased_variants_never_borrow_a_boolean_kind(self):
        boolean_kinds = {kind for _, kind, _ in BOOLEANS}
        for word in ['True', 'FALSE', 'TRUE', 'False', 'NULL', 'None']:
            self.assertEqual([('IDENT', word, 1, 1), ('EOF', '', 1, len(word) + 1)],
                             stream(word), word)
            self.assertNotIn(stream(word)[0][0], boolean_kinds, word)


class GluedIdentifierTests(unittest.TestCase):
    def test_keyword_prefix_glued_to_name_chars_is_one_ident(self):
        for word in GLUED:
            self.assertEqual([('IDENT', word, 1, 1), ('EOF', '', 1, len(word) + 1)],
                             stream(word), word)


class LowercaseReservedKeywordTests(unittest.TestCase):
    def test_reserved_keywords_lex_lowercase_only(self):
        for word, kind in LOWERCASE_KEYWORDS:
            self.assertEqual([(kind, word, 1, 1), ('EOF', '', 1, len(word) + 1)],
                             stream(word), word)
        # `read` is not in RESERVED_KEYWORDS; its node is built from an IDENT lexeme.
        self.assertEqual([('IDENT', 'read', 1, 1), ('EOF', '', 1, 5)], stream('read'))

    def test_cased_and_glued_keyword_spellings_are_ident(self):
        keyword_kinds = {kind for _, kind in LOWERCASE_KEYWORDS} | {'IDENT', 'EOF'}
        for word in NON_KEYWORDS:
            self.assertEqual([('IDENT', word, 1, 1), ('EOF', '', 1, len(word) + 1)],
                             stream(word), word)
            self.assertNotIn(stream(word)[0][0], keyword_kinds - {'IDENT', 'EOF'}, word)

    def test_glued_keyword_spelling_binds_as_let_name_and_kwarg_key(self):
        ast = parse_source('search synth\nlet render_out = 3.5\n'
                           'noise(render_out: 1, scaleX: render_out).write(o1)\n'
                           'render(o1)\n')
        self.assertEqual(['render_out'], [v['name'] for v in ast['vars']])
        call = ast['plans'][0]['chain'][0]
        self.assertEqual(['render_out', 'scaleX'], list(call['kwargs']))
        self.assertEqual({'type': 'Ident', 'name': 'render_out'},
                         call['kwargs']['scaleX'])

    def test_cased_keyword_spelling_reaches_the_graph_like_a_neutral_name(self):
        def graph(name):
            return compile_dsl('search synth\nlet %s = 3.5\n'
                               'noise(scaleX: %s).write(o1)\nrender(o1)\n'
                               % (name, name))
        expected = graph('zz_keyword_probe')
        self.assertEqual(3.5, expected['passes'][0]['uniforms']['scaleX'])
        for name in NON_KEYWORDS:
            got = graph(name)
            self.assertEqual(3.5, got['passes'][0]['uniforms']['scaleX'], name)
            self.assertEqual(expected['passes'], got['passes'], name)


if __name__ == '__main__':
    unittest.main()
