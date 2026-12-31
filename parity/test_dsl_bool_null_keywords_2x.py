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
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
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


def error_at(src):
    """Return (code, line, col) for a whole program, or None if it parses."""
    try:
        parse_source(src)
    except DslSyntaxError as err:
        diag = err.diagnostic
        loc = diag.get('location') or {}
        return (diag['code'], loc.get('line'), loc.get('column'))
    return None


def error_message_at(src):
    """Return the diagnostic message for a whole program, or None if it parses."""
    try:
        parse_source(src)
    except DslSyntaxError as err:
        return err.diagnostic['message']
    return None


class KeywordBoundaryTableTests(unittest.TestCase):
    """§1.4 rule 18 at both ends of the maximal munch.

    The keyword table is only consulted on the whole lexeme, so a boolean or
    null-ish word is a keyword *only* when the identifier run ends there.  Every
    row pins the token kind, the retained lexeme and the EOF column, so a lexer
    that trimmed a prefix/suffix or matched on a prefix fails on that row.
    """

    # (source word, token kind, retained lexeme)
    ROWS = [('true', 'TRUE', 'true'), ('false', 'FALSE', 'false'),
            ('true1', 'IDENT', 'true1'), ('true0', 'IDENT', 'true0'),
            ('true_', 'IDENT', 'true_'), ('trueA', 'IDENT', 'trueA'),
            ('trueFlag', 'IDENT', 'trueFlag'), ('xtrue', 'IDENT', 'xtrue'),
            ('_true', 'IDENT', '_true'), ('TRUE1', 'IDENT', 'TRUE1'),
            ('True_', 'IDENT', 'True_'), ('falsetrue', 'IDENT', 'falsetrue'),
            ('null', 'IDENT', 'null'), ('none', 'IDENT', 'none'),
            ('nullx', 'IDENT', 'nullx'), ('null_', 'IDENT', 'null_'),
            ('none0', 'IDENT', 'none0'), ('none_none', 'IDENT', 'none_none'),
            ('onull', 'IDENT', 'onull'), ('_null', 'IDENT', '_null'),
            ('NULLx', 'IDENT', 'NULLx'), ('None1', 'IDENT', 'None1')]

    def test_each_row_keeps_its_kind_and_whole_lexeme(self):
        for word, kind, lexeme in self.ROWS:
            with self.subTest(word=word):
                got = stream(word)
                self.assertEqual(2, len(got), word)  # no split, no extra token
                self.assertEqual((kind, lexeme, 1, 1), got[0], word)
                self.assertEqual(len(lexeme) + 1, got[1][3], word)

    def test_boundary_is_the_identifier_run_so_a_space_ends_it(self):
        # The same characters split into two tokens once the run ends, which
        # proves the glued rows above are one IDENT and not a coincidence of
        # the expected value.
        self.assertEqual([('TRUE', 'true', 1, 1), ('NUMBER', '1', 1, 6),
                          ('EOF', '', 1, 7)], stream('true 1'))
        self.assertEqual([('FALSE', 'false', 1, 1), ('IDENT', 'null', 1, 7),
                          ('EOF', '', 1, 11)], stream('false null'))
        self.assertEqual([('IDENT', 'true1', 1, 1), ('TRUE', 'true', 1, 7),
                          ('EOF', '', 1, 11)], stream('true1 true'))

    def test_write3d_is_the_one_keyword_with_a_digit_inside(self):
        # WRITE3D is the only reserved word containing a digit, so its glued
        # neighbourhood is the sharpest maximal-munch probe in the table.
        for word, kind in [('write3d', 'WRITE3D'), ('write3dx', 'IDENT'),
                           ('write3d1', 'IDENT'), ('write3d_', 'IDENT'),
                           ('write3', 'IDENT'), ('Write3d', 'IDENT')]:
            with self.subTest(word=word):
                self.assertEqual((kind, word, 1, 1), stream(word)[0], word)

    def test_a_leading_bom_does_not_shrink_the_identifier_run(self):
        # The BOM is dropped before position tracking, so both words still start
        # at 1:1 and the glued spelling is still the whole IDENT.
        self.assertEqual([('TRUE', 'true', 1, 1), ('EOF', '', 1, 5)],
                         stream('\ufefftrue'))
        self.assertEqual([('IDENT', 'true1', 1, 1), ('EOF', '', 1, 6)],
                         stream('\ufefftrue1'))


class KeywordIdentityReachesConsumersTests(unittest.TestCase):
    """Token kind, not spelling, decides every downstream binding site."""

    PRELUDE = 'search synth\n'

    def kwargs_of(self, body):
        ast = parse_source(self.PRELUDE + body + '\nrender(o1)\n')
        return ast['plans'][0]['chain'][0]['kwargs']

    def test_a_keyword_lexeme_cannot_be_a_kwarg_key_but_its_glued_form_can(self):
        # `parseKwarg` expects IDENT (reference/01 §4.2), so TRUE/FALSE is a
        # P002 there; the glued spelling keeps the whole name and the value.
        self.assertEqual(('P002', 2, 11),
                         error_at(self.PRELUDE + 'noise(true: 1).write(o1)\n'
                                  'render(o1)\n'))
        kwargs = self.kwargs_of('noise(true1: 1, null: 1, none0: 2.5).write(o1)')
        self.assertEqual(['true1', 'null', 'none0'], list(kwargs))
        self.assertEqual({'type': 'Number', 'value': 1.0},
                         {k: v for k, v in kwargs['true1'].items() if k != 'loc'})
        self.assertEqual(2.5, kwargs['none0']['value'])

    def test_keyword_tokens_are_valid_dotted_segments_and_keep_their_lexeme(self):
        # `memberTokenTypes` admits TRUE/FALSE (reference/01 §2.1), so a keyword
        # spelling is a legitimate enum/member segment — as a plain string.
        kwargs = self.kwargs_of(
            'noise(scaleX: palette.true, scaleY: palette.true1).write(o1)')
        self.assertEqual({'type': 'Member', 'path': ['palette', 'true']},
                         kwargs['scaleX'])
        self.assertEqual({'type': 'Member', 'path': ['palette', 'true1']},
                         kwargs['scaleY'])

    def test_search_namespace_reports_the_whole_lexeme(self):
        # Both are P004 at the namespace token, but the message must echo the
        # full word: a truncated lexeme would name `true`, not `true1`.
        for word in ['true', 'true1', 'null']:
            with self.subTest(word=word):
                self.assertEqual(('P004', 1, 8),
                                 error_at('search %s\nnoise().write(o1)\n'
                                          'render(o1)\n' % word))
                self.assertIn("Invalid namespace '%s'" % word,
                              str(error_message_at('search %s\nnoise().write(o1)\n'
                                                   'render(o1)\n' % word)))

    def test_only_a_real_boolean_sets_the_read_skip_flag(self):
        # `read` promotes `_skip` solely when the value is a Boolean(true) node,
        # so glued/null-ish/numeric spellings must leave the key absent.
        for value, expected in [('true', True), ('false', None),
                                ('true1', None), ('null', None), ('1', None)]:
            with self.subTest(value=value):
                node = parse_source(self.PRELUDE + 'read(o0, _skip: %s).write(o1)\n'
                                    'render(o1)\n' % value)['plans'][0]['chain'][0]
                self.assertEqual('Read', node['type'])
                if expected is None:
                    self.assertNotIn('_skip', node)
                else:
                    self.assertIs(True, node['_skip'])

    def test_keyword_and_glued_name_in_one_dotted_path_keep_both_lexemes(self):
        # `memberTokenTypes` (reference/01 §2.1) admits TRUE/FALSE, so a keyword
        # spelling survives as a path segment while its glued sibling stays an
        # IDENT segment.  A parser that re-keyed the node from the lexeme's
        # keyword prefix would collapse one of the two into the other.
        kwargs = self.kwargs_of(
            'noise(scaleX: true1.true, scaleY: nullx.false).write(o1)')
        self.assertEqual({'type': 'Member', 'path': ['true1', 'true']},
                         kwargs['scaleX'])
        self.assertEqual({'type': 'Member', 'path': ['nullx', 'false']},
                         kwargs['scaleY'])
        # Whitespace before the dot changes nothing but must not merge the run.
        self.assertEqual({'type': 'Member', 'path': ['true1', 'true']},
                         self.kwargs_of(
                             'noise(scaleX: true1 .true).write(o1)')['scaleX'])

    def test_boolean_and_ident_nodes_never_share_a_shape(self):
        # Contract invariant: a Boolean carries exactly type/value/loc and an
        # Ident exactly type/name.  A lexer or parser that reused one node for
        # both spellings would have to leak a `name` or a `value` key.
        kwargs = self.kwargs_of(
            'noise(wrap: true, ridges: false, scaleX: nullx).write(o1)')
        for key, value in [('wrap', True), ('ridges', False)]:
            self.assertEqual(['loc', 'type', 'value'], sorted(kwargs[key]))
            self.assertEqual('Boolean', kwargs[key]['type'])
            self.assertIs(value, kwargs[key]['value'])
        self.assertEqual(['name', 'type'], sorted(kwargs['scaleX']))
        self.assertEqual({'type': 'Ident', 'name': 'nullx'}, kwargs['scaleX'])

    def test_two_parses_of_one_source_share_no_boolean_node(self):
        # A cached/memoised literal would alias across parses and let one AST's
        # mutation change another's.
        src = self.PRELUDE + 'noise(wrap: true, ridges: false).write(o1)\nrender(o1)\n'
        first, second = parse_source(src), parse_source(src)
        a = first['plans'][0]['chain'][0]['kwargs']['wrap']
        b = second['plans'][0]['chain'][0]['kwargs']['wrap']
        self.assertIsNot(a, b)
        self.assertIsNot(a['loc'], b['loc'])
        a['value'] = 'MUTATED'
        self.assertIs(True, second['plans'][0]['chain'][0]['kwargs']['wrap']['value'])


class GluedNameAndKeywordInOneProgramTests(unittest.TestCase):
    """Both token kinds in one unit, from lexeme to compiled uniform."""

    SRC = ('search synth\n'
           'let true1 = 3.5\n'
           'let nullx = 2.5\n'
           'let none0 = 1.5\n'
           'noise(wrap: true, ridges: false, scaleX: true1, scaleY: nullx)\n'
           '  .write(o1)\n'
           'render(o1)\n')

    def test_lexed_stream_keeps_the_keywords_and_the_glued_names_apart(self):
        # Exactly two keyword tokens exist in the unit (`true` and `false`), each
        # spelled with the whole word; every glued spelling is its own single
        # IDENT whose lexeme is not truncated at the keyword prefix.
        booleans = [(t.type, t.lexeme) for t in lex(self.SRC)
                    if t.type in ('TRUE', 'FALSE')]
        self.assertEqual([('TRUE', 'true'), ('FALSE', 'false')], booleans)
        idents = [t.lexeme for t in lex(self.SRC) if t.type == 'IDENT']
        self.assertEqual(['synth', 'true1', 'nullx', 'none0', 'noise', 'wrap',
                          'ridges', 'scaleX', 'true1', 'scaleY', 'nullx'],
                         idents)

    def test_glued_names_bind_as_numbers_while_keywords_stay_booleans(self):
        uniforms = compile_dsl(self.SRC)['passes'][0]['uniforms']
        self.assertIs(True, uniforms['wrap'])
        self.assertIs(False, uniforms['ridges'])
        self.assertEqual(3.5, uniforms['scaleX'])
        self.assertEqual(2.5, uniforms['scaleY'])



class KeywordPrefixIsNotTheWholeLexemeTests(unittest.TestCase):
    """Maximal munch in the other direction: a keyword prefix inside a run.

    The rows in the earlier tables put the keyword first; these put it anywhere
    inside the identifier run, including runs that merely *contain* a boolean
    word twice, and check that no interior keyword spelling ever produces a
    token boundary.  Lexeme lengths are asserted against the grammar's
    `[A-Za-z0-9_]*` run, not against a literal copied from the lexer.
    """

    RUNS = [('truetrue', 'IDENT'), ('truetrue1', 'IDENT'),
            ('falsefalse', 'IDENT'), ('true_true', 'IDENT'),
            ('nulltrue', 'IDENT'), ('truenull', 'IDENT'),
            ('nonefalse', 'IDENT'), ('false_true', 'IDENT')]

    def test_interior_keyword_spellings_never_split_the_run(self):
        for word, kind in self.RUNS:
            with self.subTest(word=word):
                got = stream(word)
                self.assertEqual(2, len(got), word)
                self.assertEqual((kind, word, 1, 1), got[0], word)
                # EOF column == run length + 1 is the whole-run assertion.
                self.assertEqual(len(word) + 1, got[1][3], word)

    def test_a_keyword_run_must_still_be_all_identifier_chars(self):
        # The run stops at the first non-identifier char, so a keyword followed
        # by `-` or `_` rendering as one IDENT would be a munch bug.
        self.assertEqual([('TRUE', 'true', 1, 1), ('MINUS', '-', 1, 5),
                          ('IDENT', '_', 1, 6), ('EOF', '', 1, 7)],
                         stream('true-_'))
        self.assertEqual([('IDENT', 'none', 1, 1), ('DOT', '.', 1, 5),
                          ('FALSE', 'false', 1, 6), ('EOF', '', 1, 11)],
                         stream('none.false'))

    def test_keyword_kind_survives_a_crlf_and_a_tab_boundary(self):
        self.assertEqual([('TRUE', 'true', 1, 1), ('IDENT', 'null', 2, 1),
                          ('EOF', '', 2, 5)], stream('true\r\nnull'))
        self.assertEqual([('TRUE', 'true', 1, 1), ('FALSE', 'false', 1, 6),
                          ('EOF', '', 1, 11)], stream('true\tfalse'))

    def test_quoted_spellings_are_strings_not_keywords(self):
        # String scanning precedes identifier scanning (reference/01 §1.4), so a
        # quoted keyword keeps its raw lexeme and STRING kind; this is the
        # discrimination that a "match on the word" lexer gets wrong.
        self.assertEqual([('STRING', 'true', 1, 1), ('COMMA', ',', 1, 7),
                          ('STRING', 'null', 1, 9), ('EOF', '', 1, 15)],
                         stream('"true", "null"'))


class EmptyProgramKeywordTests(unittest.TestCase):
    def test_an_empty_source_is_only_eof(self):
        # Baseline the boundary tests lean on: no phantom keyword token.
        self.assertEqual([('EOF', '', 1, 1)], stream(''))


if __name__ == '__main__':
    unittest.main()
