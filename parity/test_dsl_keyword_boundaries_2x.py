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
from noisemaker.compiler.lang.lexer import DslSyntaxError, lex  # noqa: E402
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


class KeywordBoundaryRegressionTests(unittest.TestCase):
    """Boundaries the earlier groups do not pin: refusal, member position, non-ASCII."""

    def test_keyword_is_refused_as_a_let_name_at_the_keyword_column(self):
        # A reserved word cannot be a binding name; the refusal points at the word
        # itself (column 5 of `let X`), not at the following '=' or newline.
        for word, _ in KEYWORDS:
            with self.assertRaises(DslSyntaxError) as ctx:
                parse_source(SEARCH + 'let %s = 1\nrender(o1)\n' % word)
            diag = ctx.exception.diagnostic or {}
            self.assertEqual('P001', diag.get('code'), word)
            self.assertEqual({'line': 2, 'column': 5}, diag.get('location'), word)

    def test_keyword_is_refused_as_a_kwarg_key(self):
        # A kwarg head must be an IDENT, so a reserved word never opens keyword
        # mode. Words outside exprStartTokens cannot begin an argument at all and
        # are rejected as an unexpected token AT the keyword (column 7 of
        # `noise(X: 1)`), not at the ':' or the ')'.
        not_expressions = [w for w, _ in KEYWORDS if w not in ('true', 'false')]
        for word in not_expressions:
            with self.assertRaises(DslSyntaxError) as ctx:
                parse_source(SEARCH + 'noise(%s: 1).write(o1)\nrender(o1)\n' % word)
            diag = ctx.exception.diagnostic or {}
            self.assertEqual('P001', diag.get('code'), word)
            self.assertEqual({'line': 2, 'column': 7}, diag.get('location'), word)

    def test_boolean_keyword_kwarg_head_fails_at_the_colon_not_the_keyword(self):
        # TRUE/FALSE are in exprStartTokens but not IDENT, so `noise(true: 1)`
        # takes the positional path: a Boolean argument, then a stray ':' that
        # no rule consumes, so the argument list reports P002 at the colon.
        for word, colon in (('true', 11), ('false', 12)):
            with self.assertRaises(DslSyntaxError) as ctx:
                parse_source(SEARCH + 'noise(%s: 1).write(o1)\nrender(o1)\n' % word)
            diag = ctx.exception.diagnostic or {}
            self.assertEqual('P002', diag.get('code'), word)
            self.assertEqual({'line': 2, 'column': colon}, diag.get('location'), word)
            # Same node shape as the bare-value form: a positional Boolean, no kwargs.
            ast = parse_source(SEARCH + 'noise(%s).write(o1)\nrender(o1)\n' % word)
            call = ast['plans'][0]['chain'][0]
            self.assertNotIn('kwargs', call, word)
            self.assertEqual([{'type': 'Boolean', 'value': word == 'true',
                               'loc': {'line': 2, 'col': 7}}], call['args'], word)

    def test_keyword_in_namespace_position_is_decided_by_the_token_set(self):
        # _NAMESPACE_TOKENS admits some keywords as a namespace SPELLING; the
        # registry then rejects them. `render` is both admissible and a real
        # namespace, so it is the only keyword that survives here.
        for word, _ in KEYWORDS:
            if word == 'render':
                continue  # both admissible and a real namespace (asserted below)
            with self.assertRaises(DslSyntaxError) as ctx:
                parse_source('search %s\nnoise().write(o1)\nrender(o1)\n' % word)
            diag = ctx.exception.diagnostic or {}
            self.assertEqual('P004', diag.get('code'), word)
            self.assertEqual({'line': 1, 'column': 8}, diag.get('location'), word)
        # Only `render` is both an admissible spelling and a real namespace, so it
        # reaches the program namespace with its search provenance intact.
        ast = parse_source('search render\nnoise().write(o1)\nrender(o1)\n')
        self.assertEqual(['render'], ast['namespace']['searchOrder'])
        self.assertEqual([{'name': 'render', 'source': 'search', 'explicit': True}],
                         ast['namespace']['imports'])
        self.assertEqual({'name': 'render', 'source': 'search', 'explicit': True},
                         ast['namespace']['default'])

    def test_keyword_is_accepted_as_a_dotted_member_segment(self):
        # memberTokenTypes includes keyword tokens, so an enum segment may be a
        # keyword even though the same word is refused as a bare name. `search`
        # is the one exception: it is namespace-only and absent from the set.
        for word, _ in KEYWORDS:
            if word == 'search':
                with self.assertRaises(DslSyntaxError) as ctx:
                    parse_source(SEARCH + 'let a = p.search\nnoise(scaleX: a).write(o1)\n'
                                          'render(o1)\n')
                diag = ctx.exception.diagnostic or {}
                self.assertEqual('P001', diag.get('code'))
                self.assertEqual("Expected identifier after '.' at line 2 col 11",
                                 diag.get('message'))
                continue
            got = parse_source(SEARCH + 'let a = p.%s\nnoise(scaleX: a).write(o1)\n'
                                       'render(o1)\n' % word)
            self.assertEqual(['p', word], got['vars'][0]['expr']['path'], word)

    def test_keyword_prefix_stops_at_non_ascii(self):
        # Identifiers are ASCII-only, so the keyword run ends and the non-ASCII
        # character is the L001 offender at the column right after the keyword.
        for word, _ in KEYWORDS:
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(word + '\u00e9')
            diag = ctx.exception.diagnostic or {}
            self.assertEqual('L001', diag.get('code'), word)
            self.assertEqual({'line': 1, 'column': len(word) + 1},
                             diag.get('location'), word)

    def test_keyword_table_has_no_extra_entries_at_the_edges(self):
        # `_true` and `true_` are identifier-shaped, not keyword-prefixed spellings.
        for word, _ in KEYWORDS:
            self.assertEqual('IDENT', stream('_' + word)[0][0], word)
            self.assertEqual('IDENT', stream(word + '_')[0][0], word)


class KeywordAdjacencyEdgeCaseTests(unittest.TestCase):
    """Adjacency, BOM and search-directive boundaries the groups above leave open."""

    def lex_error(self, src):
        with self.assertRaises(DslSyntaxError) as ctx:
            lex(src)
        return ctx.exception.diagnostic or {}

    def test_back_to_back_keywords_are_munched_as_one_ident(self):
        # Two keyword spellings with no separator form ONE identifier: the
        # identifier rule runs before the keyword table, so the pair never
        # splits into two keyword tokens.
        for word in ('truefalse', 'iffy', 'elsewhere', 'write3dX', 'letlet'):
            self.assertEqual([('IDENT', word, 1, 1), ('EOF', '', 1, len(word) + 1)],
                             stream(word), word)
        # The split happens only at punctuation, where the run cannot continue.
        self.assertEqual(('WRITE3D', 'write3d', 1, 1), stream('write3d(')[0])

    def test_trailing_digit_joins_every_keyword_spelling(self):
        # The maximal munch is not keyword-specific: a digit after ANY of the
        # fourteen spellings continues the identifier run, so none of them may
        # emit a keyword token plus a separate NUMBER.
        for word, _ in KEYWORDS:
            for digit in ('0', '9'):
                name = word + digit
                self.assertEqual([('IDENT', name, 1, 1), ('EOF', '', 1, len(name) + 1)],
                                 stream(name), name)

    def test_near_miss_truncations_of_the_long_keywords_are_idents(self):
        # `write3`, `write3D` and `subchai` are the truncations a prefix-only
        # keyword match would accept; the table is keyed on the whole lexeme, so
        # each is an IDENT and never WRITE3D/SUBCHAIN.
        for name, kind in (('write3', 'WRITE3D'), ('write3D', 'WRITE3D'),
                           ('write3dx', 'WRITE3D'), ('subchai', 'SUBCHAIN'),
                           ('continuez', 'CONTINUE')):
            self.assertEqual([('IDENT', name, 1, 1), ('EOF', '', 1, len(name) + 1)],
                             stream(name), name)
            self.assertNotEqual(kind, stream(name)[0][0], name)

    def test_suffix_munch_absorbs_a_following_keyword(self):
        for word in ('letlet', 'returnreturn', 'elseelse', 'continuetrue'):
            self.assertEqual([('IDENT', word, 1, 1), ('EOF', '', 1, len(word) + 1)],
                             stream(word), word)

    def test_leading_bom_is_dropped_but_a_second_bom_is_not(self):
        # The BOM is skipped only at offset 0 and costs no column, so a keyword
        # after it still starts at 1:1.
        self.assertEqual([('TRUE', 'true', 1, 1), ('EOF', '', 1, 5)], stream('\ufefftrue'))
        self.assertEqual([('TRUE', 'true', 1, 3), ('EOF', '', 1, 7)],
                         stream('\ufeff  true'))
        # A BOM anywhere else is the L001 offender, including a doubled BOM:
        # the second one sits at 1:1 with a span that starts after the first.
        for src, line, col, start, end in (('\ufeff\ufefftrue', 1, 1, 1, 2),
                                           ('true\n\ufefftrue', 2, 1, 5, 6)):
            diag = self.lex_error(src)
            self.assertEqual('L001', diag.get('code'), src)
            self.assertEqual({'line': line, 'column': col}, diag.get('location'), src)
            self.assertEqual({'start': start, 'end': end}, diag.get('span'), src)

    def test_keyword_run_ends_at_an_astral_scalar_with_utf16_span(self):
        # A keyword is followed by a non-ASCII scalar: the lexeme is still the
        # whole keyword and the offender is reported one column later, with the
        # astral character counting two UTF-16 units in the span.
        diag = self.lex_error('true\U0001F600')
        self.assertEqual('L001', diag.get('code'))
        self.assertEqual({'line': 1, 'column': 5}, diag.get('location'))
        self.assertEqual({'start': 4, 'end': 6}, diag.get('span'))

    def test_repeated_search_directive_is_refused_at_each_position(self):
        # A second `search` is refused with the same code but a position and a
        # message that depend on what has already been parsed.
        cases = [
            ('search synth\nsearch synth\nrender(o1)\n', 2, 1,
             'Only one search directive is allowed per program'),
            ('search synth\nlet a = 1\nsearch synth\nrender(o1)\n', 3, 1,
             "'search' directive must appear before other statements"),
            ('search synth\nif (true) { search synth; }\nrender(o1)\n', 2, 13,
             "'search' directive is only allowed at the start of the program"),
        ]
        for src, line, col, core in cases:
            with self.assertRaises(DslSyntaxError) as ctx:
                parse_source(src)
            diag = ctx.exception.diagnostic or {}
            self.assertEqual('P004', diag.get('code'), src)
            self.assertEqual({'line': line, 'column': col}, diag.get('location'), src)
            self.assertTrue(diag.get('message', '').startswith(core), diag.get('message'))

    def test_search_directive_after_the_render_directive_is_not_a_second_one(self):
        # Past `render`, the trailing `search` is not reached by the directive
        # rule at all: the program ends at the render directive, so the word is
        # a stray token and the end-of-input check reports it.
        with self.assertRaises(DslSyntaxError) as ctx:
            parse_source(SEARCH + 'noise().write(o1)\nrender(o1)\nsearch synth\n')
        diag = ctx.exception.diagnostic or {}
        self.assertEqual('P001', diag.get('code'))
        self.assertEqual({'line': 4, 'column': 1}, diag.get('location'))
        self.assertTrue(diag.get('message', '').startswith('Expected end of input'),
                        diag.get('message'))

    def test_keyword_member_segment_differs_from_keyword_call_head(self):
        # `p.write` is a legal dotted member (memberTokenTypes holds WRITE), but
        # adding a call makes the parser read the member as a chain head, which
        # has to be followed by '(' — the refusal lands on the dot itself.
        ast = parse_source(SEARCH + 'let a = p.write\nnoise(scaleX: a).write(o1)\n'
                                   'render(o1)\n')
        self.assertEqual(['p', 'write'], ast['vars'][0]['expr']['path'])
        with self.assertRaises(DslSyntaxError) as ctx:
            parse_source(SEARCH + 'let a = p.write(1)\nnoise(scaleX: a).write(o1)\n'
                                  'render(o1)\n')
        diag = ctx.exception.diagnostic or {}
        self.assertEqual('P001', diag.get('code'))
        self.assertEqual({'line': 2, 'column': 10}, diag.get('location'))
        self.assertTrue(diag.get('message', '').startswith("Expect '('"), diag.get('message'))

    def test_trailing_bare_keyword_after_a_statement_is_not_a_call(self):
        # `write` / `write3d` are chain-element keywords only after a dot or as
        # the head of `write(o1)`; a bare trailing one cannot start a statement.
        for word in ('write', 'write3d', 'subchain'):
            with self.assertRaises(DslSyntaxError) as ctx:
                parse_source(SEARCH + 'noise().write(o1)\n%s\n' % word)
            diag = ctx.exception.diagnostic or {}
            self.assertEqual('P001', diag.get('code'), word)
            self.assertEqual({'line': 3, 'column': 1}, diag.get('location'), word)
            self.assertTrue(diag.get('message', '').startswith('Expected identifier'),
                            diag.get('message'))
        # `search` is the exception: the directive rule still sees it, so the
        # refusal is P004 (directive after statements) rather than a bad head.
        with self.assertRaises(DslSyntaxError) as ctx:
            parse_source(SEARCH + 'noise().write(o1)\nsearch\n')
        diag = ctx.exception.diagnostic or {}
        self.assertEqual('P004', diag.get('code'))
        self.assertEqual({'line': 3, 'column': 1}, diag.get('location'))


class PunctuationVersusSuffixBoundaryTests(unittest.TestCase):
    """A keyword ends exactly at punctuation, but a digit/underscore suffix continues it.

    The three spellings of each reserved word -- bare, ``word_``, ``word1`` -- are
    lexed with a trailing ``(`` so both the keyword token AND the following token's
    column are pinned: a lexer that stopped the keyword one character early (or
    absorbed the punctuation into the lexeme) would move ``(`` off ``len(word)+1``.
    """

    # Long and short words, plus the two that collide with a prefix of another
    # rule (`write3d`/`write`, and `if`/`elif`'s suffix).
    WORDS = ['true', 'false', 'if', 'else', 'let', 'write', 'write3d', 'subchain']
    KINDS = dict(KEYWORDS)

    def test_keyword_stops_at_punctuation_and_suffix_forms_are_idents(self):
        for word in self.WORDS:
            end = len(word) + 1
            # Bare keyword, then '(' immediately after it: the keyword's own
            # lexeme is unsplit and the paren keeps the next column.
            self.assertEqual([(self.KINDS[word], word, 1, 1), ('LPAREN', '(', 1, end),
                              ('EOF', '', 1, end + 1)],
                             stream(word + '('), word)
            # An underscore or a digit continues the identifier run, so there is
            # no keyword token at all and '(' lands two columns later.
            for suffix in ('_', '1', '9'):
                name = word + suffix
                self.assertEqual([('IDENT', name, 1, 1), ('LPAREN', '(', 1, len(name) + 1),
                                  ('EOF', '', 1, len(name) + 2)],
                                 stream(name + '('), name)
                self.assertNotEqual(self.KINDS[word], stream(name + '(')[0][0], name)

    def test_keyword_boundary_holds_after_a_punctuation_token_too(self):
        # The same words after a leading '(' keep the keyword at col 2 and the
        # closing paren at 2 + len(word) + 1, so the boundary is not an artifact
        # of starting at column 1.
        for word in self.WORDS:
            self.assertEqual([('LPAREN', '(', 1, 1), (self.KINDS[word], word, 1, 2),
                              ('LPAREN', '(', 1, len(word) + 2),
                              ('EOF', '', 1, len(word) + 3)],
                             stream('(' + word + '('), word)

    def test_comment_or_hex_after_a_keyword_does_not_join_its_lexeme(self):
        # Punctuation-adjacent runs that are themselves multi-character must not
        # be swallowed by the keyword: the lexeme stops before them and each
        # following token keeps its own start column.
        self.assertEqual([('TRUE', 'true', 1, 1), ('COMMENT', '/*c*/', 1, 5),
                          ('LPAREN', '(', 1, 10), ('EOF', '', 1, 11)],
                         stream('true/*c*/('))
        self.assertEqual([('TRUE', 'true', 1, 1), ('HEX', '#fff', 1, 5),
                          ('LPAREN', '(', 1, 9), ('EOF', '', 1, 10)],
                         stream('true#fff('))
        # A leading-dot number after `write3d` is one NUMBER token at col 8.
        self.assertEqual([('WRITE3D', 'write3d', 1, 1), ('NUMBER', '.5', 1, 8),
                          ('EOF', '', 1, 10)], stream('write3d.5'))


class KeywordOperandRoleTests(unittest.TestCase):
    """What a boolean keyword is, and is not, allowed to be once parsed.

    The groups above fix the lexed spelling of a keyword; these fix the four
    parse-time roles a boolean keyword can land in -- value operand, dotted
    member segment, call head and iteration count -- plus the two blanks the
    lexer leaves at end of input (``true.`` / ``true,``). Each role is pinned
    against the marker ``true``/``trueValue`` pair, so a rule that silently
    started treating a keyword as a name (or a name as a keyword) fails.
    """

    def parse_error(self, src, entry=parse_source):
        with self.assertRaises(DslSyntaxError) as ctx:
            entry(src)
        return ctx.exception.diagnostic or {}

    def test_boolean_keyword_is_not_a_numeric_operand_but_math_pi_still_folds(self):
        # `true` reaches the fold as a Boolean node, so every arithmetic slot
        # refuses it with P001 at the operand, from either side of the operator
        # and under either sign. `Math.PI` is the one dotted head that folds.
        for src, line, col in (
                ('let a = 1 + true\n', 2, 13),
                ('let a = true + 1\n', 2, 9),
                ('let a = true * 2\n', 2, 9),
                ('let a = -true\n', 2, 10),
                ('noise(scaleX: -true).write(o1)\n', 2, 16),
        ):
            diag = self.parse_error(SEARCH + src)
            self.assertEqual('P001', diag.get('code'), src)
            self.assertEqual({'line': line, 'column': col}, diag.get('location'), src)
            self.assertEqual('Expected number', diag.get('message'), src)
        folded = parse_source(SEARCH + 'let a = Math.PI + 1\n')
        self.assertEqual({'type': 'Number', 'value': 4.141592653589793,
                          'loc': {'line': 2, 'col': 9}}, folded['vars'][0]['expr'])

    def test_boolean_keyword_operand_location_depends_on_node_kind(self):
        # A Boolean operand carries a `loc`, so the refusal points at it; an
        # Ident operand carries none and the diagnostic degenerates to an
        # explicit unlocated error. Two operands of the same shape therefore
        # report differently, which downstream caret rendering must expect.
        for operand, location in (('true', {'line': 2, 'column': 13}), ('trueValue', None)):
            src = SEARCH + 'let a = 1 + %s\n' % operand
            for entry in (parse_source, compile_dsl):
                diag = self.parse_error(src, entry)
                self.assertEqual('P001', diag.get('code'), (operand, entry))
                self.assertEqual(location, diag.get('location'), (operand, entry))
                self.assertIsNone(diag.get('span'), (operand, entry))
                self.assertEqual('Expected number', diag.get('message'), (operand, entry))

    def test_boolean_keyword_may_not_begin_a_dotted_expr_but_may_continue_one(self):
        # `true` is a complete primary, so a following dot has no member tail to
        # read and is refused AT the dot; `Math.true` works because only the head
        # of a member chain is restricted. `Math.PI` is frozen into a Number, so
        # it cannot be extended either -- the two dotted heads fail alike.
        for src, col in (('let a = true.\n', 13),
                         ('let a = true.true\n', 13),
                         ('let a = true.true.false\n', 13),
                         ('let a = Math.PI.true\n', 16),
                         ('let a = Math.PI(1)\n', 16)):
            diag = self.parse_error(SEARCH + src)
            self.assertEqual('P001', diag.get('code'), src)
            self.assertEqual({'line': 2, 'column': col}, diag.get('location'), src)
        got = parse_source(SEARCH + 'let a = Math.true\nnoise(scaleX: a).write(o1)\n')
        self.assertEqual(['Math', 'true'], got['vars'][0]['expr']['path'])
        # Several keyword segments in one path keep member-token membership per
        # segment rather than collapsing the run.
        deep = parse_source(SEARCH + 'let a = p.true.false\nnoise(scaleX: a).write(o1)\n')
        self.assertEqual(['p', 'true', 'false'], deep['vars'][0]['expr']['path'])

    def test_boolean_keyword_is_not_a_call_head_or_a_statement_head(self):
        # A bare keyword cannot open a chain element: `noise().true` is refused
        # at the keyword with the head message, never read as a zero-arg call.
        for src, col in (('noise().true\n', 9), ('let a = noise().true\n', 17)):
            diag = self.parse_error(SEARCH + src)
            self.assertEqual('P001', diag.get('code'), src)
            self.assertEqual({'line': 2, 'column': col}, diag.get('location'), src)
            self.assertEqual('Expected identifier at line 2 col %d' % col,
                             diag.get('message'), src)
        # `subchain` is the mirror case: it is a keyword but NOT an IDENT, so it
        # is accepted only after a dot. As a statement head it is a bad head...
        for src, col in (('subchain("n",)\n', 1), ('subchain(name: "n",)\n', 1)):
            diag = self.parse_error(SEARCH + src)
            self.assertEqual('P001', diag.get('code'), src)
            self.assertEqual({'line': 2, 'column': col}, diag.get('location'), src)
        # ...and as an expression it never starts one. The assignment rule names
        # the missing operand after '=' and points at the keyword's own column,
        # so the refusal is on the word rather than on the following '('.
        for src in ('let a = subchain\n', 'let a = subchain("n")\n'):
            diag = self.parse_error(SEARCH + src)
            self.assertEqual('P001', diag.get('code'), src)
            self.assertEqual({'line': 2, 'column': 9}, diag.get('location'), src)
            self.assertEqual("Expected expression after '='",
                             diag.get('message').split(' at ')[0], src)
        # After a dot it parses, and its argument list is keyword-free: a
        # positional boolean is not a name, so the list is refused at the `)`.
        diag = self.parse_error(SEARCH + 'noise().subchain(true)\nrender(o1)\n')
        self.assertEqual('P002', diag.get('code'))
        self.assertEqual({'line': 2, 'column': 18}, diag.get('location'))
        self.assertEqual("Expect ')' after subchain arguments", diag.get('message').split(' at ')[0])

    def test_boolean_keyword_is_refused_as_a_subchain_iteration_count(self):
        # `iterations:` takes a number node, so a Boolean is P006 rather than the
        # range error a number would produce -- the type check precedes the range.
        for value in ('true', 'false'):
            diag = self.parse_error(SEARCH + 'noise().subchain(iterations: %s)\nrender(o1)\n' % value)
            self.assertEqual('P006', diag.get('code'), value)
            self.assertEqual({'line': 2, 'column': 30}, diag.get('location'), value)
            self.assertEqual('Expected number value for subchain iterations',
                             diag.get('message').split(' at ')[0], value)

    def test_boolean_keyword_survives_a_grouping_but_not_a_condition_member(self):
        # Parenthesised, the keyword is still the Boolean node it was, so the
        # variable holds a Boolean rather than a folded number.
        grouped = parse_source(SEARCH + 'let a = (true)\n')
        self.assertEqual({'type': 'Boolean', 'value': True, 'loc': {'line': 2, 'col': 10}},
                         grouped['vars'][0]['expr'])
        # A condition admits the bare keyword but not a member off it: the
        # parser closes the paren after the Boolean and refuses the dot.
        self.assertIsNotNone(parse_source(SEARCH + 'if (true) {}\nrender(o1)\n'))
        diag = self.parse_error(SEARCH + 'if (true.eq) {}\nrender(o1)\n')
        self.assertEqual('P002', diag.get('code'))
        self.assertEqual({'line': 2, 'column': 9}, diag.get('location'))
        self.assertEqual("Expect ')'", diag.get('message').split(' at ')[0])

    def test_boolean_keyword_positional_arg_and_trailing_comma_pair(self):
        # A positional Boolean is a legal arg, and the trailing comma is then
        # dropped; the Boolean keeps the column of the keyword itself.
        ast = parse_source(SEARCH + 'noise(true,).write(o1)\nrender(o1)\n')
        call = ast['plans'][0]['chain'][0]
        self.assertEqual([{'type': 'Boolean', 'value': True, 'loc': {'line': 2, 'col': 7}}],
                         call['args'])
        self.assertNotIn('kwargs', call)
        # `false` is not the same node: the pair must not share a literal value.
        other = parse_source(SEARCH + 'noise(false).write(o1)\nrender(o1)\n')
        self.assertEqual(False, other['plans'][0]['chain'][0]['args'][0]['value'])

    def test_keyword_comment_slots_follow_the_member_and_kwarg_grammar(self):
        # A comment may sit inside a member tail, between a kwarg name and its
        # colon, and before a kwarg value -- and the value keeps its own column.
        member = parse_source(SEARCH + 'let a = p.let.render\nnoise(scaleX: a).write(o1)\n')
        self.assertEqual(['p', 'let', 'render'], member['vars'][0]['expr']['path'])
        call = parse_source(SEARCH + 'noise(scaleX/*c*/: 1).write(o1)\nrender(o1)\n')
        self.assertEqual({'scaleX': {'type': 'Number', 'value': 1.0,
                                     'loc': {'line': 2, 'col': 20}}},
                         call['plans'][0]['chain'][0]['kwargs'])
        # But the keyword itself is not a name: no comment rescues it from the
        # three slots that require an IDENT (let name, after a dot, call head).
        for src, line, col in (('let /*c*/ trueValue = 1\n', 2, 5),
                               ('let a = p.search\n', 2, 11),
                               ('noise().true\n', 2, 9)):
            diag = self.parse_error(SEARCH + src)
            self.assertEqual('P001', diag.get('code'), src)
            self.assertEqual({'line': line, 'column': col}, diag.get('location'), src)

    def test_search_directive_list_boundaries_keep_the_keyword_and_namespace_roles(self):
        # Whitespace of any kind separates the keyword from its namespace, and
        # trailing semicolons are consumed as a group.
        for src in ('search\tsynth\n', 'search\n\nsynth\n', 'search synth; ; ;\nrender(o1)\n',
                    'search synth;;\nnoise().write(o1)\n'):
            self.assertEqual(['synth'], parse_source(src)['namespace']['searchOrder'], src)
        # A comment is a token, not whitespace: the directive takes the very next
        # token, so a comment before the namespace is the offender at its column
        # (reference/01 §3.2 step 3), unlike a kwarg head which skips comments.
        for src in ('search /*c*/ synth\n', 'search /*c*/\nsynth\n'):
            diag = self.parse_error(src)
            self.assertEqual('P004', diag.get('code'), src)
            self.assertEqual({'line': 1, 'column': 8}, diag.get('location'), src)
            self.assertEqual('Expected namespace identifier after search',
                             diag.get('message').split(' at ')[0], src)
        # A trailing comma with nothing after it fails on the comma rule, at the
        # line the newline opened -- not on the duplicate-directive rule.
        for src in ('search synth,\n', 'search synth,\t\n', 'search synth ,\n'):
            diag = self.parse_error(src)
            self.assertEqual('P004', diag.get('code'), src)
            self.assertEqual({'line': 2, 'column': 1}, diag.get('location'), src)
            self.assertEqual('Expected namespace identifier after comma',
                             diag.get('message').split(' at ')[0], src)
        # `render` is an admissible spelling AND a real namespace, so it may
        # stay in the list; a repeated namespace is not deduplicated.
        listed = parse_source('search synth, render\nnoise().write(o1)\n')
        self.assertEqual(['synth', 'render'], listed['namespace']['searchOrder'])
        self.assertIsNone(listed.get('render'))
        self.assertEqual(['synth', 'render', 'synth'],
                         parse_source('search synth, render, synth\n')['namespace']['searchOrder'])
        # Only the FIRST entry becomes the default, so swapping the order swaps it.
        both = parse_source('search render, synth\nnoise().write(o1)\n')
        self.assertEqual({'name': 'render', 'source': 'search', 'explicit': True},
                         both['namespace']['default'])
        # A keyword that is not a namespace is refused by the registry, and a
        # keyword call head in that position is refused by the token set first.
        diag = self.parse_error('search true\n')
        self.assertEqual('P004', diag.get('code'))
        self.assertEqual({'line': 1, 'column': 8}, diag.get('location'))
        self.assertTrue(diag.get('message', '').startswith("Invalid namespace 'true'"))

    def test_newline_forms_separate_keywords_without_shifting_the_column(self):
        # `\r\n` is one line break, a lone `\r` or `\t` is a column, and only the
        # FORWARD slashes of `//` and `/*` are whitespace-free offenders.
        cases = [
            ('true\r\nfalse', [('TRUE', 'true', 1, 1), ('FALSE', 'false', 2, 1),
                               ('EOF', '', 2, 6)]),
            ('true\r\n\r\nfalse', [('TRUE', 'true', 1, 1), ('FALSE', 'false', 3, 1),
                                   ('EOF', '', 3, 6)]),
            ('true\rfalse', [('TRUE', 'true', 1, 1), ('FALSE', 'false', 1, 6),
                             ('EOF', '', 1, 11)]),
            ('true\tfalse', [('TRUE', 'true', 1, 1), ('FALSE', 'false', 1, 6),
                             ('EOF', '', 1, 11)]),
            ('\ufeff\ttrue', [('TRUE', 'true', 1, 2), ('EOF', '', 1, 6)]),
        ]
        for src, expected in cases:
            self.assertEqual(expected, stream(src), repr(src))
        # Vertical tab and form feed are NOT whitespace here: the keyword still
        # lexes whole and the character is the L001 offender right after it.
        for src, col in (('true\v', 5), ('true\f', 5), ('\vtrue', 1), ('\ftrue', 1)):
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            diag = ctx.exception.diagnostic or {}
            self.assertEqual('L001', diag.get('code'), repr(src))
            self.assertEqual({'line': 1, 'column': col}, diag.get('location'), repr(src))


if __name__ == '__main__':
    unittest.main()
