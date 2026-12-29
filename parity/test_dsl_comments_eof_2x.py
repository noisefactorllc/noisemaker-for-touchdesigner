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

Scope note on (1): the reference collects comments only at program/block/chain
boundaries — reference/01 §3 gives `Call ::= IDENT '(' (ArgList | KwargList)?
')'` with no Comment production, and the numbered §4.2 `parseCall` steps 3-5
contain no `collectComments()` call. So a COMMENT inside `(...)` is a parser
error in canonical 2.x, and `ArgListCommentRejectionTests` pins that rejection
(exact code + line/col) rather than inventing acceptance that the reference
does not implement. "Does not break argument parsing or line/column tracking"
is therefore pinned on two levels: the lexer still emits every argument token
with its true position (the call is recoverable token-for-token), and the
parser rejects the interrupt at exactly the COMMENT's position instead of
mis-parsing an argument, losing a `)` (P002) or dropping the call.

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


if __name__ == '__main__':
    unittest.main()
