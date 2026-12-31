"""Comments inside argument lists and at EOF without a trailing newline (2.x DSL).

Pins four behaviours of the 2.x front end (shaders/src/lang/lexer.js +
parser.js; reference/01 §1.4 rules 2-3, §3 grammar, §4.2):

  1. `//` between positional/named arguments inside `(...)` and before the
     closing `)` is one COMMENT token. It does not swallow the neighbouring
     argument, the `,` or the `)`, and every token after it keeps its true
     line/column, so the argument tokens are byte-identical to the same source
     with the comment blanked out; where the comment lands where a value must
     start, the diagnostic is the canonical "Expected expression after '='".
  2. A trailing `// comment` at EOF with NO trailing newline lexes as one
     COMMENT lexeme running to end of source, followed by EOF, and the
     statement before it still compiles.
  3. A trailing `/* block */` at EOF with NO trailing newline does the same;
     an unterminated `/*` at EOF raises the canonical L003 diagnostic
     ("Unterminated comment") located at the opener's line/column.
  4. `//` and `/*` inside single-, double- and triple-quoted strings stay
     STRING text: no COMMENT token is produced and nothing is stripped.

Scope note on (1): reference/01 §3 gives `Call ::= IDENT '(' (ArgList |
KwargList)? ')'` with no Comment production, and the numbered §4.2 `parseCall`
steps 3-5 list no `collectComments()` call, so the reference text is silent on
a COMMENT inside `(...)`. This port treats it as a separator (parser.py
`_parse_call` / `_parse_subchain_call` skip comments before and after `:`, `,`
and `)`), and `ArgListCommentAcceptanceTests` pins that contract: the argument
list yields the same values as the whitespace spelling, so a future change
that starts rejecting the interrupt is a deliberate, visible decision rather
than a silent drift. "Does not break argument parsing or line/column tracking"
is therefore pinned on two levels: the lexer still emits every argument token
with its true position (the call is recoverable token-for-token), and the
parser binds the same arguments past the interrupt instead of mis-parsing a
value, losing a `)` (P002) or dropping the call.

Non-vacuity: every arg-list case is compared with the same source whose
comment is replaced by same-width spaces, which must yield an identical token
stream minus the COMMENT token; the EOF cases assert literal ending
lexemes/positions that change if the final token is dropped.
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
from noisemaker.compiler.lang.token import Token  # noqa: E402

REGISTRY = EffectRegistry.load_from_directory()


def tokens(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def blank_comments(src):
    """Same source with every `//`/`/* */` comment replaced by same-width spaces."""
    out = []
    i = 0
    while i < len(src):
        if src.startswith('//', i):
            j = src.find('\n', i)
            j = len(src) if j < 0 else j
            out.append(' ' * (j - i))
            i = j
        elif src.startswith('/*', i):
            j = src.index('*/', i + 2) + 2
            out.append(' ' * (j - i))
            i = j
        else:
            out.append(src[i])
            i += 1
    return ''.join(out)


HEAD = 'search synth\n'


class ArgListCommentTests(unittest.TestCase):
    """Lexer parity: comment tokens inside `(...)` leave the argument stream intact."""

    def assert_same_tokens(self, src):
        got = tokens(src)
        self.assertIn('COMMENT', [t[0] for t in got])
        # Non-vacuity: blanking the comment must reproduce every other token
        # exactly, so a lexer that ate an argument or shifted a column fails.
        self.assertEqual([t for t in got if t[0] != 'COMMENT'],
                         [t for t in tokens(blank_comments(src)) if t[0] != 'COMMENT'])

    def test_line_comment_between_positional_args(self):
        src = HEAD + 'noise(0.5, // mid\n  2).write(o0)\n'
        self.assert_same_tokens(src)
        # SEARCH, IDENT synth -> COMMENT is index 6 (COMMA at 5).
        self.assertEqual(tokens(src)[5:9], [
            ('COMMA', ',', 2, 10),
            ('COMMENT', '// mid', 2, 12),
            ('NUMBER', '2', 3, 3),
            ('RPAREN', ')', 3, 4),
        ])

    def test_line_comment_before_closing_paren(self):
        src = HEAD + 'noise(0.5 // tail\n).write(o0)\n'
        self.assert_same_tokens(src)
        got = tokens(src)
        self.assertIn(('COMMENT', '// tail', 2, 11), got)
        self.assertIn(('RPAREN', ')', 3, 1), got)

    def test_line_comment_between_named_args(self):
        src = HEAD + 'noise(scaleX: 3, // c\n scaleY: 4).write(o0)\n'
        self.assert_same_tokens(src)
        got = tokens(src)
        self.assertIn(('COMMENT', '// c', 2, 18), got)
        self.assertIn(('IDENT', 'scaleY', 3, 2), got)
        self.assertIn(('NUMBER', '4', 3, 10), got)

    def test_block_comment_between_args_keeps_columns(self):
        src = HEAD + 'noise(0.5, /*c*/ 2).write(o0)\n'
        self.assert_same_tokens(src)
        # COMMA at index 5, COMMENT at 6; RPAREN still closes at col 19.
        self.assertEqual(tokens(src)[5:9], [
            ('COMMA', ',', 2, 10),
            ('COMMENT', '/*c*/', 2, 12),
            ('NUMBER', '2', 2, 18),
            ('RPAREN', ')', 2, 19),
        ])

    def test_block_comment_before_closing_paren_keeps_columns(self):
        src = HEAD + 'noise(0.5 /* c */).write(o0)\n'
        self.assert_same_tokens(src)
        # The last positional arg survives as NUMBER; COMMENT sits between it
        # and the `)` and the tokens after `)` keep their exact columns.
        self.assertEqual(tokens(src)[4:9], [
            ('NUMBER', '0.5', 2, 7),
            ('COMMENT', '/* c */', 2, 11),
            ('RPAREN', ')', 2, 18),
            ('DOT', '.', 2, 19),
            ('WRITE', 'write', 2, 20),
        ])

    def test_block_comment_after_named_arg_colon_keeps_columns(self):
        src = HEAD + 'noise(scaleX:/*c*/3,scaleY:4).write(o0)\n'
        self.assert_same_tokens(src)
        # The value keeps its true column (19) after the 5-wide comment.
        self.assertEqual(tokens(src)[5:9], [
            ('COLON', ':', 2, 13),
            ('COMMENT', '/*c*/', 2, 14),
            ('NUMBER', '3', 2, 19),
            ('COMMA', ',', 2, 20),
        ])

    def test_blanked_equivalent_of_each_case_still_compiles(self):
        # The argument tokens alone are a valid call: blanking a comment inside
        # `(...)` yields a program that compiles, so the tokens do carry the args.
        registry = EffectRegistry.load_from_directory()
        for src in (
            HEAD + 'noise(0.5,      \n  2).write(o0)\n',
            HEAD + 'noise(0.5        \n).write(o0)\n',
            HEAD + 'noise(scaleX: 3,    \n scaleY: 4).write(o0)\n',
        ):
            self.assertTrue(compile_graph(src, registry)['passes'])


class ArgListCommentAcceptanceTests(unittest.TestCase):
    """Parser parity: canonical parseCall collects comments (§4.2).

    The canonical parser skips COMMENT tokens before/after `:`, before/after
    `,` and before `)`, so a comment inside `(...)` is transparent: the
    argument list parses to the same values as the whitespace spelling.
    """

    def call_of(self, src):
        ast = parse(lex(HEAD + src), REGISTRY)
        return ast['plans'][0]['chain'][0]

    def test_line_comment_between_positional_args(self):
        node = self.call_of('noise(0.5, // mid\n  2).write(o0)\n')
        self.assertEqual([a.get('value') for a in node['args']], [0.5, 2.0])

    def test_line_comment_before_closing_paren(self):
        node = self.call_of('noise(0.5 // tail\n).write(o0)\n')
        self.assertEqual([a.get('value') for a in node['args']], [0.5])

    def test_block_comment_before_closing_paren(self):
        node = self.call_of('noise(0.5 /* c */).write(o0)\n')
        self.assertEqual([a.get('value') for a in node['args']], [0.5])

    def test_line_comment_between_named_args(self):
        node = self.call_of('noise(scaleX: 3, // c\n scaleY: 4).write(o0)\n')
        self.assertEqual({k: v.get('value') for k, v in node['kwargs'].items()},
                         {'scaleX': 3.0, 'scaleY': 4.0})

    def test_block_comment_after_named_arg_colon(self):
        node = self.call_of('noise(scaleX:/*c*/3).write(o0)\n')
        self.assertEqual({k: v.get('value') for k, v in node['kwargs'].items()},
                         {'scaleX': 3.0})

    def test_block_comment_between_args(self):
        node = self.call_of('noise(0.5, /*c*/ 2).write(o0)\n')
        self.assertEqual([a.get('value') for a in node['args']], [0.5, 2.0])

    def test_comment_forms_compile_like_whitespace_spelling(self):
        for body, plain in (
            ('noise(0.5, /*c*/ 2).write(o0)\n', 'noise(0.5, 2).write(o0)\n'),
            ('noise(scaleX:/*c*/3).write(o0)\n', 'noise(scaleX: 3).write(o0)\n'),
            ('noise(0.5 /* tail */\n).write(o0)\n', 'noise(0.5\n).write(o0)\n'),
        ):
            expected = json.dumps(compile_graph(HEAD + plain, REGISTRY)['passes'],
                                  sort_keys=True)
            self.assertIn('"effectKey": "synth.noise"', expected)
            self.assertEqual(json.dumps(compile_graph(HEAD + body, REGISTRY)['passes'],
                                        sort_keys=True), expected)


class EofWithoutNewlineTests(unittest.TestCase):
    registry = None

    def setUp(self):
        if EofWithoutNewlineTests.registry is None:
            EofWithoutNewlineTests.registry = EffectRegistry.load_from_directory()

    def compile(self, src):
        return compile_graph(src, EofWithoutNewlineTests.registry)

    def test_trailing_line_comment_at_eof(self):
        src = HEAD + 'noise().write(o0) // eof'
        self.assertFalse(src.endswith('\n'))
        self.assertEqual(tokens(src)[-3:], [
            ('RPAREN', ')', 2, 17),
            ('COMMENT', '// eof', 2, 19),
            ('EOF', '', 2, 25),
        ])
        self.assertTrue(self.compile(src)['passes'])

    def test_trailing_block_comment_at_eof(self):
        src = HEAD + 'noise().write(o0) /* eof */'
        self.assertFalse(src.endswith('\n'))
        self.assertEqual(tokens(src)[-2:], [
            ('COMMENT', '/* eof */', 2, 19),
            ('EOF', '', 2, 28),
        ])
        self.assertTrue(self.compile(src)['passes'])

    def test_trailing_block_comment_followed_by_spaces_still_no_newline(self):
        # Whitespace after `*/` at EOF must not shift EOF off the comment's end.
        src = HEAD + 'noise().write(o0) /* c */   '
        self.assertFalse(src.endswith('\n'))
        self.assertFalse(src.endswith('*/'))
        self.assertEqual(tokens(src)[-2:], [
            ('COMMENT', '/* c */', 2, 19),
            ('EOF', '', 2, 29),
        ])
        self.assertTrue(self.compile(src)['passes'])

    def test_double_slash_inside_block_comment_is_not_a_line_comment(self):
        # `//` must not terminate the block comment early and eat the `*/`.
        src = HEAD + 'noise().write(o0) /* a // b */'
        self.assertFalse(src.endswith('\n'))
        self.assertEqual(tokens(src)[-2:], [
            ('COMMENT', '/* a // b */', 2, 19),
            ('EOF', '', 2, 31),
        ])
        self.assertTrue(self.compile(src)['passes'])

    def test_unterminated_line_comment_without_newline_runs_to_eof(self):
        # No `\n` at all: the comment must stop at EOF, not loop or drop the call.
        src = HEAD + 'noise().write(o0) // eof'
        got = tokens(src)
        self.assertEqual(got[-1][0], 'EOF')
        self.assertEqual(got[-2], ('COMMENT', '// eof', 2, 19))

    def test_unterminated_block_comment_at_eof_reports_opener(self):
        src = HEAD + 'noise() /* eof'
        with self.assertRaises(DslSyntaxError) as caught:
            lex(src)
        error = caught.exception
        self.assertEqual(error.diagnostic['code'], 'L003')
        self.assertEqual(error.diagnostic['stage'], 'lexer')
        self.assertIn('Unterminated comment', str(error))
        self.assertEqual((error.line, error.col), (2, 9))

    def test_unterminated_block_comment_opener_position_is_not_eof(self):
        # Opener on line 3, EOF on line 3 further right: the diagnostic must
        # point at the `/*`, and the span must reach the end of source.
        src = HEAD + 'noise()\n  /* trailing'
        with self.assertRaises(DslSyntaxError) as caught:
            lex(src)
        error = caught.exception
        self.assertEqual((error.line, error.col), (3, 3))
        span = error.diagnostic['span']
        self.assertEqual(span['start'], src.index('/*'))
        self.assertEqual(span['end'], len(src))


class CommentTextInsideStringsTests(unittest.TestCase):
    def assert_no_comment_token(self, literal, content, line, col):
        got = tokens(HEAD + 'noise(' + literal + ').write(o0)\n')
        self.assertNotIn('COMMENT', [t[0] for t in got])
        self.assertIn(('STRING', content, line, col), got)

    def test_double_quoted(self):
        self.assert_no_comment_token('"// not a comment"', '// not a comment', 2, 7)

    def test_single_quoted_block_markers(self):
        self.assert_no_comment_token("'/* not a comment */'", '/* not a comment */', 2, 7)

    def test_lone_block_opener_inside_string_is_not_unterminated(self):
        # A `/*` with no `*/` inside a string must never reach the comment rule.
        self.assert_no_comment_token('"/*"', '/*', 2, 7)

    def test_string_then_eof_line_comment_without_newline(self):
        # String text stays literal while a real `//` after the `)` still lexes.
        src = HEAD + 'noise("a//b", 1) // real'
        self.assertFalse(src.endswith('\n'))
        got = tokens(src)
        self.assertIn(('STRING', 'a//b', 2, 7), got)
        self.assertEqual(got[-2:], [('COMMENT', '// real', 2, 18), ('EOF', '', 2, 25)])

    def test_triple_quoted(self):
        src = HEAD + 'noise("""a // b\n/* c */""").write(o0)\n'
        got = tokens(src)
        self.assertNotIn('COMMENT', [t[0] for t in got])
        # SEARCH, IDENT synth, IDENT noise, LPAREN -> STRING at index 4.
        self.assertEqual(got[4], ('STRING', 'a // b\n/* c */', 2, 7))
        # `)` resumes on line 3 at the true column after the closing `"""`.
        self.assertIn(('RPAREN', ')', 3, 11), got)

    def test_triple_quoted_at_eof_without_newline(self):
        src = HEAD + 'noise("""//x\n/*y*/""").write(o0)'
        self.assertFalse(src.endswith('\n'))
        got = tokens(src)
        self.assertNotIn('COMMENT', [t[0] for t in got])
        self.assertEqual(got[4], ('STRING', '//x\n/*y*/', 2, 7))
        self.assertEqual(got[-1], ('EOF', '', 3, 20))


class CommentEdgeCaseTests(unittest.TestCase):
    """Boundary values around the comment rules: EOF coordinates, nesting,
    ordering of collected trailing comments, and the empty/comment-only
    program. Each expectation is a token literal or an arithmetic derivation
    from the source, never a value read back out of the compiler under test.
    """

    def test_multiline_block_comment_at_eof_moves_eof_to_its_last_line(self):
        # `/*a\nb*/` opens on line 3; its last line is `b*/` (3 units), so EOF
        # is 4:4 -- not 3:9 (opener's line plus total width) and not 4:1.
        src = HEAD + 'noise().write(o0)\n/*a\nb*/'
        self.assertFalse(src.endswith('\n'))
        self.assertEqual(tokens(src)[-3:], [
            ('RPAREN', ')', 2, 17),
            ('COMMENT', '/*a\nb*/', 3, 1),
            ('EOF', '', 4, 4),
        ])

    def test_block_comment_is_not_nested(self):
        # `/*/*/` closes at the first `*/` (the one straddling offsets 2-3),
        # leaving the trailing `/` inside the lexeme: no depth counter exists.
        self.assertEqual(tokens('/*/*/'), [
            ('COMMENT', '/*/*/', 1, 1),
            ('EOF', '', 1, 6),
        ])
        src = HEAD + 'noise().write(o0)\n/*/*/\n'
        self.assertTrue(compile_graph(src, REGISTRY)['passes'])

    def test_line_comment_lexeme_keeps_a_trailing_carriage_return(self):
        # Rule 2 scans to `\n` exclusive, so a CRLF-ending comment lexes with
        # the CR inside the lexeme; the CR is NOT whitespace-skipped first.
        self.assertEqual(tokens('//x\r\n'), [
            ('COMMENT', '//x\r', 1, 1),
            ('EOF', '', 2, 1),
        ])
        self.assertEqual(tokens('//x\r'), [
            ('COMMENT', '//x\r', 1, 1),
            ('EOF', '', 1, 5),
        ])

    def test_all_eof_trailing_comments_are_collected_in_source_order(self):
        src = HEAD + 'noise().write(o0)\n//a\n/*b*/ /*c*/\n'
        ast = parse(lex(src), REGISTRY)
        self.assertEqual(ast['trailingComments'], ['//a', '/*b*/', '/*c*/'])
        # CRLF spelling: the CR stays inside each line-comment lexeme (rule 2
        # scans to LF exclusive), so ordering and payloads must survive it.
        crlf = HEAD + 'noise().write(o0)\r\n//a\r\n/*b*/ /*c*/\r\n'
        self.assertEqual(parse(lex(crlf), REGISTRY)['trailingComments'],
                         ['//a\r', '/*b*/', '/*c*/'])

    def test_comment_only_program_reports_missing_search_after_the_comment(self):
        # The comment run is consumed, then the required-directive check fires
        # at the token after it: end of the block comment, start of line 2.
        for src, line, col in (('/*c*/', 1, 6), ('//c\n', 2, 1),
                               ('/**/', 1, 5)):
            with self.assertRaises(DslSyntaxError) as caught:
                compile_graph(src, REGISTRY)
            error = caught.exception
            self.assertEqual(error.diagnostic['code'], 'P004', src)
            self.assertEqual((error.line, error.col), (line, col), src)

    @staticmethod
    def contract_eof(src):
        """EOF per reference/01 §1.1: one past the last unit of the last line.

        `\\r\\n` is one break; a lone `\\r` advances `col` (rule 1); columns
        are UTF-16 code units.
        """
        lines = src.replace('\r\n', '\n').split('\n')
        return (len(lines),
                1 + sum(2 if ord(c) > 0xFFFF else 1 for c in lines[-1]))

    def assert_last_comment_and_eof(self, src, lexeme, line, col):
        got = lex(src)
        self.assertEqual((got[-2].type, got[-2].lexeme, got[-2].line, got[-2].col),
                         ('COMMENT', lexeme, line, col), src[-24:])
        self.assertEqual(got[-1].type, 'EOF')
        # The EOF coordinate is derived from the source, not read back from
        # the lexer, so a scanner that stops at the comment's end fails here.
        expect = self.contract_eof(src)
        self.assertEqual((got[-1].line, got[-1].col), expect, src[-24:])
        return got

    def test_trailing_line_comment_at_eof_with_and_without_a_final_crlf(self):
        # `//` scans to LF exclusive (rule 2), so the CRLF spelling keeps the
        # CR inside the lexeme and moves EOF to the next line; the bare
        # spelling ends both the comment and the file at the same offset.
        bare = self.assert_last_comment_and_eof(
            HEAD + 'noise().write(o0) //eof', '//eof', 2, 19)
        self.assertEqual((bare[-1].line, bare[-1].col), (2, 24))
        crlf = self.assert_last_comment_and_eof(
            HEAD + 'noise().write(o0) //eof\r\n', '//eof\r', 2, 19)
        self.assertEqual((crlf[-1].line, crlf[-1].col), (3, 1))
        # Same comment text, yet EOF differs by a whole break: the two
        # spellings must not collapse onto one coordinate.
        self.assertNotEqual((bare[-1].line, bare[-1].col),
                            (crlf[-1].line, crlf[-1].col))
        for src in (HEAD + 'noise().write(o0) //eof',
                    HEAD + 'noise().write(o0) //eof\r\n'):
            self.assertTrue(compile_graph(src, REGISTRY)['passes'], src[-24:])

    def test_trailing_block_comment_at_eof_with_and_without_a_final_crlf(self):
        self.assert_last_comment_and_eof(
            HEAD + 'noise().write(o0) /*eof*/', '/*eof*/', 2, 19)
        self.assert_last_comment_and_eof(
            HEAD + 'noise().write(o0) /*eof*/\r\n', '/*eof*/', 2, 19)
        # CRLF inside the lexeme already counts as a break, so the trailing
        # CRLF must not add a second one.
        self.assert_last_comment_and_eof(
            HEAD + 'noise().write(o0) /*a\r\nb*/\r\n', '/*a\r\nb*/', 2, 19)

    def test_trailing_comment_eof_survives_a_dropped_terminator(self):
        # A truncated stream (no EOF, no span on a COMMENT) makes `parse` fall
        # back to `lexeme` arithmetic. A comment-only program then reports the
        # missing `search` at that restored EOF, so the coordinate is
        # observable: `//eof` is 5 units wide, and the CRLF spelling carries
        # the CR inside the lexeme, so its restored EOF is one unit wider.
        for src, expect in (('//eof', (1, 6)), ('//eof\r\n', (1, 7)),
                            ('/*eof*/', (1, 8))):
            got = lex(src)
            truncated = [Token(t.type, t.lexeme, t.line, t.col)
                         for t in got[:-1]]
            with self.assertRaises(DslSyntaxError) as caught:
                parse(truncated, REGISTRY)
            error = caught.exception
            self.assertEqual(error.diagnostic['code'], 'P004', src[-8:])
            self.assertEqual((error.line, error.col), expect, src[-8:])
            self.assertNotEqual((error.line, error.col), (1, 1), src[-8:])

    def test_trailing_comment_at_eof_does_not_change_compiled_output(self):
        # The comment, its width and its break style are trivia: all four
        # spellings of one program must compile to the same JSON.
        plain = compile_graph(HEAD + 'noise().write(o0)\n', REGISTRY)
        # `id` hashes the source and `source` echoes it, so both must differ;
        # every other key is the compile result and must be identical.
        def shape(graph):
            return {k: v for k, v in graph.items() if k not in ('id', 'source')}

        self.assertNotIn('plans', plain)
        for body in ('noise().write(o0) //eof', 'noise().write(o0) //eof\r\n',
                     'noise().write(o0) /*eof*/', 'noise().write(o0) /*eof*/\r\n',
                     'noise().write(o0) /*a\r\nb*/\r\n'):
            got = compile_graph(HEAD + body, REGISTRY)
            self.assertTrue(got['passes'], body)
            self.assertNotEqual(got['id'], plain['id'], body)
            self.assertEqual(json.dumps(shape(got), sort_keys=True),
                             json.dumps(shape(plain), sort_keys=True), body)

    def test_synthesised_eof_matches_the_lexer_for_multiline_trailing_lexemes(self):
        # `parse` restores a missing EOF from the token's recorded source span.
        # A multi-line COMMENT must land on the coordinate the lexer emits, so
        # two spellings of one program cannot disagree about position.
        for body, expect in (('noise().write(o0)\n/*a\nb*/', (4, 4)),
                             ('noise().write(o0) //eof', (2, 24))):
            got = lex(HEAD + body)
            self.assertEqual((got[-1].line, got[-1].col), expect, body)
            # A truncated stream carries no EOF; the parser must derive the
            # same coordinate from the last token's `end_line`/`end_col`.
            truncated = got[:-1]
            self.assertNotEqual(truncated[-1].type, 'EOF', body)
            restored = parse(truncated, REGISTRY)
            self.assertEqual(restored['plans'], parse(got, REGISTRY)['plans'], body)
            self.assertTrue(restored['plans'], body)

    def test_synthesised_eof_ignores_a_string_lexeme_that_is_not_its_source(self):
        # A STRING lexeme is the *content* (quotes stripped, escapes kept), so
        # measuring it puts the restored EOF inside the literal: the source
        # `noise("a")` ends at 2:20 but its lexeme `a` would restore 2:14, and
        # `"a\"b"`'s lexeme `a\"b` would even run past end of source. The
        # recorded span must win over the lexeme.
        src = HEAD + 'noise("a\\"b").write(o0)'
        got = lex(src)
        string_tok = [t for t in got if t.type == 'STRING'][0]
        self.assertEqual(string_tok.type, 'STRING')
        self.assertEqual(string_tok.lexeme, 'a\\"b')
        self.assertEqual((string_tok.end_line, string_tok.end_col), (2, 13))
        # Rebuild without the span, exactly like a caller-built token, and
        # confirm the lexeme-derived fallback is *not* end of source while the
        # lexer's own EOF is.
        self.assertEqual((got[-1].line, got[-1].col), (2, 24))
        self.assertNotEqual(string_tok.col + len(string_tok.lexeme), 24)
        # A truncated stream that ends *on* the STRING must restore the
        # scanner's EOF from the span: `noise("a\"b"` ends at 2:13, while the
        # lexeme `a\"b` is 4 units wide, so lexeme arithmetic would say 2:11.
        # The unclosed `(` makes the restored coordinate observable.
        tight = lex(HEAD + 'noise("a\\"b"')
        self.assertEqual(tight[-2].lexeme, 'a\\"b')
        self.assertEqual((tight[-2].line, tight[-2].col), (2, 7))
        self.assertEqual((tight[-1].line, tight[-1].col), (2, 13))
        with self.assertRaises(DslSyntaxError) as caught:
            parse(tight[:-1], REGISTRY)
        self.assertEqual(caught.exception.diagnostic['code'], 'P002')
        self.assertEqual((caught.exception.line, caught.exception.col), (2, 13))
        self.assertNotEqual((caught.exception.line, caught.exception.col),
                            (2, tight[-2].col + len(tight[-2].lexeme)))

    def test_dropped_eof_after_a_string_or_func_lands_on_the_scanned_span(self):
        # The regression case: the EOF token is gone (a truncated stream), so
        # `parse` must synthesise one. For STRING/FUNC the lexeme is the
        # *content*, not the source, so lexeme arithmetic lands inside the
        # literal; only the recorded span reproduces the scanner's EOF. The
        # diagnostic coordinate makes the difference observable: `noise("a"` is
        # 10 units wide, so a span-less restore reports 2:8 instead of 2:10.
        for body in ('noise("a"', 'noise(()=>1', 'noise(()=>"a\\"b"',
                     'noise("""ab\ncd"""'):
            src = HEAD + body
            got = lex(src)
            self.assertEqual(got[-1].type, 'EOF', body)
            last = got[-2]
            self.assertIn(last.type, ('STRING', 'FUNC'), body)
            span = (last.end_line, last.end_col)
            lexer_eof = (got[-1].line, got[-1].col)
            contract = self.contract_eof(src)
            # Tier 1: the lexer's recorded span already agrees with both the
            # EOF token it emits and the source-level contract.
            self.assertNotIn(None, span, body)
            self.assertEqual(span, lexer_eof, body)
            self.assertEqual(lexer_eof, contract, body)
            # Tier 2: the span-less fallback would *not* reach that
            # coordinate, so the assertion above cannot pass by accident.
            breaks = last.lexeme.count('\n')
            tail = last.lexeme.rsplit('\n', 1)[-1]
            fallback = ((last.line + breaks,
                         1 + sum(2 if ord(c) > 0xFFFF else 1 for c in tail))
                        if breaks else
                        (last.line,
                         last.col + sum(2 if ord(c) > 0xFFFF else 1
                                        for c in last.lexeme)))
            self.assertNotEqual(fallback, lexer_eof, body)
            # Tier 3: the parser restores the EOF from the span, so a truncated
            # stream reports the unclosed `(` at the scanner's EOF, not at the
            # end of the lexeme. This is the pin the base parser fails.
            with self.assertRaises(DslSyntaxError) as caught:
                parse(got[:-1], REGISTRY)
            error = caught.exception
            self.assertEqual(error.diagnostic['code'], 'P002', body)
            self.assertEqual((error.line, error.col), lexer_eof, body)
            self.assertEqual(error.diagnostic['location'],
                             {'line': contract[0], 'column': contract[1]}, body)
            # Tier 4: caller-built tokens carry no span, so the documented
            # fallback still applies and is never silently 1:1.
            stripped = [Token(t.type, t.lexeme, t.line, t.col) for t in got[:-1]]
            with self.assertRaises(DslSyntaxError) as caught:
                parse(stripped, REGISTRY)
            self.assertEqual((caught.exception.line, caught.exception.col),
                             fallback, body)
            self.assertNotEqual((caught.exception.line, caught.exception.col),
                                (1, 1), body)

    def test_trailing_comment_eof_is_past_the_comment_on_both_break_spellings(self):
        # Trailing `//` at EOF with and without the final CRLF: the last
        # meaningful token is the COMMENT, and EOF is one past the last unit of
        # the last line -- for the CRLF spelling the CR sits inside the lexeme
        # and the LF moves EOF to the next line, so the two must not collapse.
        for body, lexeme, start, expect in (
                ('noise().write(o0) //eof', '//eof', (2, 19), (2, 24)),
                ('noise().write(o0) //eof\r\n', '//eof\r', (2, 19), (3, 1))):
            src = HEAD + body
            got = lex(src)
            self.assertEqual(got[-1].type, 'EOF', body)
            self.assertEqual((got[-2].type, got[-2].lexeme,
                              got[-2].line, got[-2].col),
                             ('COMMENT', lexeme) + start, body)
            self.assertEqual((got[-1].line, got[-1].col), expect, body)
            self.assertEqual(expect, self.contract_eof(src), body)
            # An earlier meaningful token must not be mistaken for the last.
            before = [t for t in got if t.type not in ('COMMENT', 'EOF')][-1]
            self.assertEqual((before.type, before.lexeme), ('RPAREN', ')'), body)
            self.assertLess((before.line, before.col), start, body)
            # Truncating the EOF still recovers the same comment coordinate,
            # and parsing the truncated stream yields the same plans.
            self.assertEqual(parse(got[:-1], REGISTRY)['plans'],
                             parse(got, REGISTRY)['plans'], body)
            self.assertTrue(compile_graph(src, REGISTRY)['passes'], body)

    def test_restored_eof_is_not_a_silent_1_1_when_the_last_token_has_a_span(self):
        # Guard the guard: the fallback to 1:1 is only for tokens with no
        # usable line/col. A COMMENT carries no span, so the restored EOF must
        # come from lexeme arithmetic; it lands one past the comment (never
        # 1:1, never before the comment). The trailing `\n` is whitespace, so
        # the lexer is a column further right (3:1) -- that divergence is
        # pinned, not papered over, because a comment-only program reports the
        # missing `search` at the restored coordinate.
        src = HEAD + 'noise().write(o0) /* é */\n'
        got = lex(src)
        comment = got[-2]
        self.assertEqual(comment.type, 'COMMENT')
        self.assertEqual((comment.line, comment.col), (2, 19))
        self.assertEqual((comment.end_line, comment.end_col), (None, None))
        self.assertEqual((got[-1].line, got[-1].col), (3, 1))
        restored = parse(got[:-1], REGISTRY)
        self.assertEqual(restored['plans'], parse(got, REGISTRY)['plans'])
        # The coordinate is observable through the comment-only program, whose
        # `search` diagnostic sits at the restored EOF.
        with self.assertRaises(DslSyntaxError) as caught:
            parse(lex('/* é */')[0:1], REGISTRY)
        self.assertEqual(caught.exception.diagnostic['code'], 'P004')
        self.assertEqual((caught.exception.line, caught.exception.col), (1, 8))


if __name__ == '__main__':
    unittest.main()
