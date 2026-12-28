"""UTF-8 BOM (`\\ufeff`) parity in the 2.x DSL front end (lexer, parser, compiler).

Three obligations, all offline and stdlib-only:

  1. A BOM at offset 0 is dropped before position tracking, so a program whose head
     carries one lexes, parses and compiles exactly like the BOM-free program: same
     token types/lexemes, same 1-based line/col on every token (the first real token
     stays at 1:1), same AST, same compiled graph. Comments and the `seed` directive
     head are covered, not just `search`.
  2. A BOM inside a single-, double- or triple-quoted string is string text: one
     STRING token holding the BOM verbatim, and the tokens that follow keep their
     unshifted positions.
  3. A non-leading BOM outside a string is an unexpected character: diagnostic L001
     raised as DslSyntaxError, located at its own line/col with a UTF-16 span, on a
     deterministic path (repeated runs give the identical message, no other exception
     type, no hang on a long run of BOMs).

Non-vacuity: every leading-BOM case is compared against the plain source it was
derived from, so a lexer that emitted a token for the BOM, shifted a column, or
stripped a BOM anywhere but offset 0 fails. The compiled-graph case asserts the
exact set of keys that may differ (`id`, `source` hash/echo the raw bytes) rather
than skipping the comparison.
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

BOM = '\ufeff'

SEARCH = 'search synth, filter\n'
COMMENTED = '// head\n' + SEARCH + 'noise(scaleX: 2).write(o0)\n'
DIRECTIVE = SEARCH + 'seed 7\nnoise(scaleX: 2).write(o0)\n'
PART_TAIL = (REPO / 'parity' / 'programs' / 'partTail.dsl').read_text(encoding='utf-8')
# `subchain(name: ...)` takes free text, so it is the one place a BOM can ride
# through compilation untouched as string payload.
HERO = (REPO / 'parity' / 'programs' / 'present_hero.dsl').read_text(encoding='utf-8')


def stream(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def parse_source(src):
    return parse(lex(src), EffectRegistry.load_from_directory())


def without_identity(graph):
    return {k: v for k, v in graph.items() if k not in ('id', 'source')}


class LeadingBomTests(unittest.TestCase):
    def assert_same_parse(self, src):
        self.assertEqual(parse_source(src), parse_source(BOM + src))

    def test_bom_before_search_is_token_identical(self):
        self.assertEqual(('SEARCH', 'search', 1, 1), stream(BOM + SEARCH)[0])
        self.assertEqual(stream(SEARCH), stream(BOM + SEARCH))

    def test_bom_before_a_comment_is_stripped_from_the_lexeme_and_positions(self):
        self.assertEqual(
            [('COMMENT', '// head', 1, 1), ('SEARCH', 'search', 2, 1),
             ('IDENT', 'synth', 2, 8), ('COMMA', ',', 2, 13),
             ('IDENT', 'filter', 2, 15)],
            stream(BOM + COMMENTED)[:5],
        )
        self.assertEqual(stream(COMMENTED), stream(BOM + COMMENTED))
        self.assert_same_parse(COMMENTED)

    def test_bom_before_a_directive_keeps_directive_positions(self):
        got = stream(BOM + DIRECTIVE)
        self.assertEqual(stream(DIRECTIVE), got)
        self.assertIn(('IDENT', 'seed', 2, 1), got)
        self.assertIn(('NUMBER', '7', 2, 6), got)
        self.assert_same_parse(DIRECTIVE)

    def test_columns_after_the_bom_are_unshifted_on_later_lines(self):
        src = 'search synth\nlet alpha = 1\n'
        self.assertEqual(stream(src), stream(BOM + src))
        self.assertIn(('IDENT', 'alpha', 2, 5), stream(BOM + src))
        self.assertIn(('NUMBER', '1', 2, 13), stream(BOM + src))

    def test_bom_alone_and_bom_before_layout_yield_no_token(self):
        self.assertEqual([('EOF', '', 1, 1)], stream(BOM))
        self.assertEqual([('EOF', '', 2, 1)], stream(BOM + '\n'))
        self.assertEqual([('IDENT', 'x', 3, 1), ('EOF', '', 3, 2)],
                         stream(BOM + '\n\nx'))

    def test_bom_program_parses_to_the_same_ast(self):
        self.assertEqual(parse_source(PART_TAIL), parse_source(BOM + PART_TAIL))

    def test_bom_program_compiles_to_the_same_graph(self):
        plain = compile_dsl(PART_TAIL)
        bomb = compile_dsl(BOM + PART_TAIL)
        self.assertTrue(plain['passes'])
        self.assertEqual(without_identity(plain), without_identity(bomb))
        # `id`/`source` hash and echo the raw source text, so a BOM changes them.
        self.assertEqual({'id', 'source'},
                         {k for k in plain if plain[k] != bomb.get(k)})


class BomInsideStringTests(unittest.TestCase):
    def test_bom_in_double_quoted_string_is_preserved_verbatim(self):
        toks = lex('search synth\nread("a%sb")\n' % BOM)
        strings = [(t.lexeme, t.line, t.col) for t in toks if t.type == 'STRING']
        self.assertEqual([('a%sb' % BOM, 2, 6)], strings)
        self.assertEqual(('RPAREN', ')', 2, 11), (toks[-2].type, toks[-2].lexeme,
                                                  toks[-2].line, toks[-2].col))

    def test_bom_in_single_and_triple_quoted_strings_is_preserved(self):
        self.assertEqual(['%s' % BOM],
                         [t.lexeme for t in lex("read('%s')" % BOM) if t.type == 'STRING'])
        toks = lex('search synth\nlet t = """x%sy"""\nlet u = 2\n' % BOM)
        self.assertEqual([('x%sy' % BOM, 2, 9)],
                         [(t.lexeme, t.line, t.col) for t in toks if t.type == 'STRING'])
        self.assertEqual(('NUMBER', '2', 3, 9),
                         (toks[-2].type, toks[-2].lexeme, toks[-2].line, toks[-2].col))

    def test_bom_string_program_compiles_like_its_plain_twin(self):
        src = HERO.replace('"flow field particles"', '"f%sy"' % BOM)
        self.assertIn('f%sy' % BOM, src)
        plain = compile_dsl(src.replace(BOM, ''))
        bomb = compile_dsl(src)
        self.assertTrue(plain['passes'])
        self.assertEqual(without_identity(plain), without_identity(bomb))
        self.assertIn({'id', 'source'},
                      [{k for k in plain if plain[k] != bomb.get(k)}])


class NonLeadingBomTests(unittest.TestCase):
    def assert_l001(self, src, line, col):
        with self.assertRaises(DslSyntaxError) as ctx:
            lex(src)
        exc = ctx.exception
        self.assertEqual('L001', exc.diagnostic['code'])
        self.assertEqual('lexer', exc.diagnostic['stage'])
        self.assertEqual('error', exc.diagnostic['severity'])
        self.assertEqual((line, col), (exc.line, exc.col))
        self.assertEqual({'line': line, 'column': col}, exc.diagnostic['location'])
        self.assertEqual("Unexpected character '%s' at line %d col %d" % (BOM, line, col),
                         exc.message)
        span = exc.diagnostic['span']
        self.assertEqual(1, span['end'] - span['start'])
        return exc

    def test_bom_after_leading_whitespace_is_located_at_its_own_column(self):
        self.assert_l001(' ' + BOM + 'x', 1, 2)

    def test_bom_after_search_on_the_next_line_is_located_there(self):
        exc = self.assert_l001(SEARCH + BOM + 'x', 2, 1)
        self.assertEqual({'start': len(SEARCH), 'end': len(SEARCH) + 1},
                         exc.diagnostic['span'])

    def test_bom_inside_an_identifier_and_a_second_leading_bom_are_errors(self):
        self.assert_l001('let a' + BOM + 'b = 1', 1, 6)
        self.assert_l001(BOM + BOM + 'x', 1, 1)

    def test_stray_bom_is_deterministic_and_never_hangs(self):
        src = SEARCH + 'let a = 1\n' + BOM + 'noise()\n'
        first = None
        for _ in range(50):
            with self.assertRaises(DslSyntaxError) as ctx:
                lex(src)
            exc = ctx.exception
            key = (exc.message, exc.line, exc.col, exc.diagnostic['code'],
                   tuple(sorted(exc.diagnostic['span'].items())))
            if first is None:
                first = key
            self.assertEqual(first, key)
        self.assertEqual((3, 1), (exc.line, exc.col))
        with self.assertRaises(DslSyntaxError) as ctx:
            lex(SEARCH + BOM * 500)
        self.assertEqual('L001', ctx.exception.diagnostic['code'])
        self.assertEqual((2, 1), (ctx.exception.line, ctx.exception.col))

    def test_stray_bom_is_rejected_by_the_parser_stage_too(self):
        with self.assertRaises(DslSyntaxError) as ctx:
            parse_source(SEARCH + 'let a = 1\n' + BOM + '\n')
        self.assertEqual('L001', ctx.exception.diagnostic['code'])
        self.assertEqual((3, 1), (ctx.exception.line, ctx.exception.col))


if __name__ == '__main__':
    unittest.main()
