"""UTF-8 BOM handling at the head of a 2.x DSL source (lexer + parser).

A BOM written by a Windows editor must not become a token: `search`, `let` and a bare
chain statement all have to lex exactly as they do without one, so the first real token
stays at line 1 col 1 and every later line/col is unshifted. The BOM is dropped before
position tracking, therefore it cannot eat a column either.

Scope of the fix is the first character only: a BOM anywhere else in the stream is still
an unexpected character (L001) reported at its own line/col, and error diagnostics after
a leading BOM keep their unshifted line/col. Non-vacuity: each case pairs the BOM source
with the plain source and compares the full token/position stream, so a lexer that
silently consumed a BOM mid-file, or that shifted columns by one, fails.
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
LET_SRC = SEARCH + 'let scale = 0.5\n'
CHAIN_SRC = SEARCH + 'noise(scaleX: 3).blur(radiusX: 2).write(o0)\n'
# `@` matches no lexer rule: line 3 below in both spellings.
BAD_SRC = SEARCH + 'let a = 1\n@ noise()\n'


def stream(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def parse_source(src):
    return parse(lex(src), EffectRegistry.load_from_directory())


class LeadingBomLexTests(unittest.TestCase):
    def test_bom_before_search_keeps_first_token_at_1_1(self):
        got = stream(BOM + SEARCH)
        self.assertEqual(('SEARCH', 'search', 1, 1), got[0])
        self.assertEqual(stream(SEARCH), got)

    def test_bom_before_let_statement_is_token_identical(self):
        self.assertEqual(stream(LET_SRC), stream(BOM + LET_SRC))

    def test_bom_before_chain_statement_is_token_identical(self):
        got = stream(BOM + CHAIN_SRC)
        self.assertEqual(stream(CHAIN_SRC), got)
        idents = [(t.lexeme, t.line, t.col) for t in lex(BOM + CHAIN_SRC) if t.type == 'IDENT']
        self.assertEqual([('synth', 1, 8), ('filter', 1, 15)], idents[:2])

    def test_bom_alone_yields_only_eof_at_1_1(self):
        self.assertEqual([('EOF', '', 1, 1)], stream(BOM))

    def test_bom_then_newline_does_not_advance_the_line(self):
        self.assertEqual([('EOF', '', 2, 1)], stream(BOM + '\n'))

    def test_bom_does_not_leak_into_a_following_comment_lexeme(self):
        src = BOM + '// plain\n'
        self.assertEqual([('COMMENT', '// plain', 1, 1), ('EOF', '', 2, 1)], stream(src))


class NonLeadingBomTests(unittest.TestCase):
    def test_bom_after_whitespace_is_still_an_error_at_its_own_column(self):
        with self.assertRaises(DslSyntaxError) as ctx:
            lex(' ' + BOM + 'x')
        self.assertIn('L001', str(ctx.exception.diagnostic['code']))
        self.assertEqual((1, 2), (ctx.exception.line, ctx.exception.col))
        self.assertEqual("Unexpected character '%s' at line 1 col 2" % BOM,
                         ctx.exception.message)

    def test_second_bom_after_a_leading_bom_is_an_error(self):
        with self.assertRaises(DslSyntaxError) as ctx:
            lex(BOM + BOM + 'x')
        self.assertEqual((1, 1), (ctx.exception.line, ctx.exception.col))

    def test_bom_inside_code_is_not_stripped(self):
        with self.assertRaises(DslSyntaxError) as ctx:
            lex(SEARCH + 'let a' + BOM + ' = 1\n')
        self.assertEqual((2, 6), (ctx.exception.line, ctx.exception.col))

    def test_bom_inside_a_string_is_preserved_verbatim(self):
        toks = lex(SEARCH + 'read("%sx")\n' % BOM)
        self.assertIn(BOM + 'x', [t.lexeme for t in toks])


class LeadingBomParseTests(unittest.TestCase):
    def test_bom_program_parses_to_the_same_ast(self):
        plain = parse_source(LET_SRC)
        self.assertEqual(plain, parse_source(BOM + LET_SRC))
        self.assertEqual(['type', 'plans', 'render', 'namespace', 'vars'], list(plain)[:5])

    def test_bom_chain_program_parses_to_the_same_ast(self):
        self.assertEqual(parse_source(CHAIN_SRC), parse_source(BOM + CHAIN_SRC))

    def test_bom_does_not_change_compiled_passes(self):
        src = (REPO / 'parity' / 'programs' / 'adjust.dsl').read_text(encoding='utf-8')
        plain = compile_dsl(src)
        bomb = compile_dsl(BOM + src)
        self.assertTrue(plain['passes'])
        for key in ('renderSurface', 'passes', 'allocations', 'textures'):
            self.assertEqual(plain[key], bomb[key], key)


class LeadingBomErrorDiagnosticTests(unittest.TestCase):
    def test_invalid_syntax_after_bom_reports_unshifted_position(self):
        with self.assertRaises(DslSyntaxError) as plain:
            parse_source(BAD_SRC)
        with self.assertRaises(DslSyntaxError) as bomb:
            parse_source(BOM + BAD_SRC)
        self.assertEqual(plain.exception.message, bomb.exception.message)
        self.assertEqual((3, 1), (bomb.exception.line, bomb.exception.col))
        self.assertEqual("Unexpected character '@' at line 3 col 1", bomb.exception.message)
        self.assertEqual(plain.exception.diagnostic['location'],
                         bomb.exception.diagnostic['location'])
        self.assertEqual(plain.exception.diagnostic['code'], bomb.exception.diagnostic['code'])

    def test_first_line_error_after_bom_reports_column_one(self):
        # The BOM is dropped before column tracking, including on the failure path.
        with self.assertRaises(DslSyntaxError) as bomb:
            lex(BOM + '@x')
        self.assertEqual((1, 1), (bomb.exception.line, bomb.exception.col))
        self.assertEqual("Unexpected character '@' at line 1 col 1", bomb.exception.message)
        with self.assertRaises(DslSyntaxError) as later:
            lex(BOM + ' a @\n')
        self.assertEqual((1, 4), (later.exception.line, later.exception.col))

    def test_unterminated_string_after_bom_keeps_its_message_position(self):
        src = SEARCH + 'read("abc\n'
        with self.assertRaises(DslSyntaxError) as plain:
            parse_source(src)
        with self.assertRaises(DslSyntaxError) as bomb:
            parse_source(BOM + src)
        self.assertEqual(plain.exception.message, bomb.exception.message)
        self.assertEqual((2, 6), (bomb.exception.line, bomb.exception.col))


if __name__ == '__main__':
    unittest.main()
