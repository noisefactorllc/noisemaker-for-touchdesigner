"""Parity tests: empty/whitespace-only programs and `;` statement separators.

Contract source: `reference/01-dsl-frontend.md` §3.1 numbered `parseProgram`
control flow (line 165 onwards), transcribed below; `shaders/src/lang/*.js` is
not vendored in this checkout (submodule dirs are empty), so the reference doc
is the only canonical text available here.

  2a. `if peek === SEMICOLON` -> advance, continue (stray semicolons skipped).
  2b. `leadingComments = collectComments()`; if EOF, move them to
      trailingComments and break.
  2c. `if SEARCH` -> parseSearchDirective(); continue.
  2d. `if RENDER` -> consumeRender(); trailing comments; break (terminates).
  2e. `stmt = parseStatement()`; attach leadingComments; appendStatement();
      `while peek === SEMICOLON advance`.
  3.  `expect EOF` (a token left after `render()` is a parser error).
  4.  `!programSearchOrder` -> "Missing required 'search' directive".

Step order is observable and is what these tests pin, not an inference about
intent: 2a is checked *before* 2b on each iteration, so a `;` sitting
immediately after a COMMENT token is not skipped by 2a on that iteration. 2b
consumes the comment, the body falls through to 2e with `SEMICOLON` on the
stack, and `parseStatement` (`expect IDENT`) rejects it with P001 "Expected
identifier". A `;` *before* the comment is skipped by 2a on the next iteration.
Both directions are pinned in `CommentThenSemicolonTests` with exact
line/column. Whether canonical `parser.js` behaves the same is *not* verified
here; this file locks the port's behaviour so any reordering of 2a/2b is a
visible test failure rather than a silent divergence.

`parseBlock()` (same document, §3 note following `parseStatement`) consumes
semicolons only *after* a statement, so a leading `;` inside `{ ... }` likewise
reaches `parseStatement`. Block-level cases go through `parse()` only, since
the validator rejects `if` outright (reference/02 §4.1).

Offline stdlib `unittest` only; no TouchDesigner, no network, no node.
"""

import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _p in (_ROOT, os.path.join(_ROOT, "td")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def passes(src):
    return [p["func"] for p in compile_graph(src, registry())["passes"]]


def tokens(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


MISSING_SEARCH = "Missing required 'search' directive"


class DslErrorCase(unittest.TestCase):
    def assertDslError(self, src, code, line, col, message, stage="parser"):
        with self.assertRaises(DslSyntaxError) as ctx:
            compile_graph(src, registry())
        error = ctx.exception
        self.assertEqual(
            (error.diagnostic["code"], error.diagnostic["stage"]),
            (code, stage),
            str(error),
        )
        self.assertEqual((error.line, error.col), (line, col), str(error))
        self.assertIn(message, str(error))
        return error


class EmptyProgramTests(DslErrorCase):
    """Item 1: empty, whitespace-only and comment-only programs."""

    def test_empty_string(self):
        self.assertEqual(tokens(""), [("EOF", "", 1, 1)])
        self.assertDslError("", "P004", 1, 1, MISSING_SEARCH)

    def test_whitespace_only(self):
        src = "   \t\n\r\n  "
        # No spurious tokens: blanks only advance line/col (§1.2).
        self.assertEqual(tokens(src), [("EOF", "", 3, 3)])
        self.assertDslError(src, "P004", 3, 3, MISSING_SEARCH)

    def test_blank_forms_beyond_space_tab_newline(self):
        # §1.4 rule 1 skips only ' ', '\t', '\r', '\n'. A bare '\r' is a blank
        # that advances col; '\f'/'\v'/NBSP hit rule 19 and are lexer errors,
        # never silently ignored whitespace.
        self.assertEqual(tokens("\r"), [("EOF", "", 1, 2)])
        # Two '\r' advance col but not line; the trailing '\n's do.
        self.assertEqual(tokens("\r\r\n\t\t\n"), [("EOF", "", 3, 1)])
        for src in ("\f", "\v", "\u00a0", "search synth\n\v"):
            with self.subTest(src=src):
                with self.assertRaises(DslSyntaxError) as ctx:
                    compile_graph(src, registry())
                err = ctx.exception
                self.assertEqual((err.diagnostic["code"], err.diagnostic["stage"]),
                                 ("L001", "lexer"), str(err))
                self.assertIn("Unexpected character", str(err))

    def test_comment_only(self):
        src = "// line\n/* block\n   still block */\n"
        self.assertEqual(
            [t[0] for t in tokens(src)],
            ["COMMENT", "COMMENT", "EOF"],
        )
        self.assertEqual(tokens(src)[-1], ("EOF", "", 4, 1))
        self.assertDslError(src, "P004", 4, 1, MISSING_SEARCH)

    def test_semicolon_only_is_missing_search_not_crash(self):
        for src in (";", ";;;", "; ; ;\n", "\n;\n\n;\n"):
            with self.subTest(src=src):
                self.assertEqual(
                    [t[0] for t in tokens(src)],
                    ["SEMICOLON"] * src.count(";") + ["EOF"],
                )
                eof = tokens(src)[-1]
                # §3.1 step 4 reports on the last token (EOF).
                self.assertDslError(src, "P004", eof[2], eof[3], MISSING_SEARCH)

    def test_search_only_body_with_semicolons_parses_empty(self):
        # A body of nothing but stray `;` (2a) is a legal empty program.
        for src in ("search synth;", "search synth;;;\n",
                    "\n\n\nsearch synth\n;;\n"):
            with self.subTest(src=src):
                ast = parse(lex(src), registry())
                self.assertEqual(ast["plans"], [])
                self.assertIsNone(ast["render"])
                self.assertEqual(ast["namespace"]["searchOrder"], ["synth"])


class SemicolonSeparatorTests(unittest.TestCase):
    """Item 2: `;` separators match newline separation."""

    def test_newline_separated_baseline(self):
        self.assertEqual(
            passes("search synth\nnoise(0.5).write(o0)\nnoise(0.9).write(o1)\n"),
            ["noise", "blit", "noise", "blit"],
        )

    def test_semicolon_separated_matches_newline(self):
        self.assertEqual(
            passes("search synth;noise(0.5).write(o0);noise(0.9).write(o1);"),
            passes("search synth\nnoise(0.5).write(o0)\nnoise(0.9).write(o1)\n"),
        )

    def test_leading_trailing_consecutive_semicolons(self):
        canonical = "search synth\nnoise(0.5).write(o0)\nnoise(0.9).write(o1)\n"
        variants = [
            ";search synth;noise(0.5).write(o0);noise(0.9).write(o1)",
            ";;search synth;;noise(0.5).write(o0);;;noise(0.9).write(o1);;;",
            "\n;\nsearch synth\n;noise(0.5).write(o0);\n;\nnoise(0.9).write(o1);\n;\n",
            "search synth\nnoise(0.5).write(o0);noise(0.9).write(o1);",
        ]
        for src in variants:
            with self.subTest(src=src):
                self.assertEqual(passes(src), passes(canonical))

    def test_semicolons_do_not_join_statements(self):
        # A semicolon in the middle of one chain breaks it: the tail after the
        # `;` is not a statement start, so this must stay an error.
        with self.assertRaises(DslSyntaxError):
            compile_graph("search synth\nnoise(0.5);\n.write(o0)\n", registry())


def _without_loc(node):
    """Structural projection: drop `loc` so only shape/values are compared."""
    if isinstance(node, dict):
        return {k: _without_loc(v) for k, v in node.items() if k != "loc"}
    if isinstance(node, list):
        return [_without_loc(v) for v in node]
    return node


class CanonicalContractLiteralsTests(DslErrorCase):
    """The four failure / two success literals quoted verbatim in the contract."""

    CANONICAL = "search synth\nnoise().write(o0)\nrender(o0)\n"

    def test_empty_forms_exact_literals(self):
        # (source, reported line, reported col) - column is the EOF position,
        # i.e. one past the last consumed character (§3.1 step 4).
        cases = [
            ("", 1, 1),
            ("   \n\t ", 2, 3),                      # 1 blank line, 2 spaces, tab
            ("// only comment\n/* block */", 2, 12),  # block comment ends col 12
            (";;;", 1, 4),
        ]
        for src, line, col in cases:
            with self.subTest(src=src):
                self.assertDslError(src, "P004", line, col, MISSING_SEARCH)

    def test_empty_forms_have_no_plans_when_search_present(self):
        # Guards the failure assertions above against a parser that instead
        # silently returns an empty program: only the missing directive is
        # being rejected, not the (legal) empty body.
        for src in ("   \n\t ", "// only comment\n/* block */", ";;;"):
            with self.subTest(src=src):
                ast = parse(lex("search synth\n" + src), registry())
                self.assertEqual(ast["plans"], [])
                self.assertIsNone(ast["render"])

    def test_repeated_and_trailing_semicolons_match_newline_ast(self):
        base = parse(lex(self.CANONICAL), registry())
        src = "search synth\nnoise().write(o0);;;\nrender(o0);"
        got = parse(lex(src), registry())
        # Non-vacuity: the assertion below must compare a real program.
        self.assertEqual(len(base["plans"]), 1)
        self.assertEqual(base["render"], {"type": "OutputRef", "name": "o0"})
        self.assertEqual(got, base)

    def test_single_line_spaced_semicolons_match_newline_ast(self):
        base = parse(lex(self.CANONICAL), registry())
        src = "search synth; noise().write(o0); render(o0)"
        got = parse(lex(src), registry())
        self.assertEqual(len(got["plans"]), 1)
        self.assertEqual(got["render"], {"type": "OutputRef", "name": "o0"})
        # Same statement on one line shifts columns, so compare without `loc`.
        # `loc` is pinned separately by the SpanTests above.
        self.assertEqual(_without_loc(got), _without_loc(base))

    def test_crlf_program_matches_lf_ast(self):
        lf = self.CANONICAL
        crlf = lf.replace("\n", "\r\n")
        self.assertIn("\r\n", crlf)
        got, base = parse(lex(crlf), registry()), parse(lex(lf), registry())
        self.assertEqual(len(got["plans"]), 1)
        self.assertEqual(got["render"], {"type": "OutputRef", "name": "o0"})
        # Line/column are preserved exactly: '\r' is a blank, not a token.
        self.assertEqual(got, base)

    def test_crlf_with_semicolon_separators_matches_lf(self):
        lf = "search synth;noise(0.5).write(o0);;;render(o0);\n"
        crlf = lf.replace("\n", "\r\n")
        got, base = parse(lex(crlf), registry()), parse(lex(lf), registry())
        self.assertEqual(len(got["plans"]), 1)
        self.assertEqual(got, base)
        self.assertEqual([t[0] for t in tokens(crlf) if t[1] == "\r"], [])


class SemicolonInStringTests(unittest.TestCase):
    """Item 3: `;` inside string literals is literal text."""

    PREFIX = "search filter, synth;\n"

    def test_double_single_and_triple_quoted(self):
        for lit in ('"a;b"', "'a;b'", '"""a;b\n;c"""'):
            src = (
                self.PREFIX
                + "noise(0.5).text(text: %s).write(o0);noise(0.9).write(o1)\n" % lit
            )
            with self.subTest(lit=lit):
                self.assertEqual(
                    passes(src),
                    ["noise", "text", "blit", "noise", "blit"],
                    "semicolon in %s wrongly split the statement" % lit,
                )

    def test_lexer_keeps_semicolons_inside_one_string_token(self):
        got = tokens('noise(0.5).text(text: "a;b;;c").write(o0)')
        self.assertEqual([t[0] for t in got].count("SEMICOLON"), 0)
        self.assertIn(("STRING", "a;b;;c", 1, 23), got)

    def test_empty_string_literal(self):
        got = tokens('noise(0.5).text(text: "").write(o0)')
        self.assertIn(("STRING", "", 1, 23), got)
        self.assertEqual([t[0] for t in got].count("SEMICOLON"), 0)


class SpanTests(unittest.TestCase):
    """Item 4: line/col stay accurate after blanks, comments and semicolons."""

    def test_blank_and_comment_lines(self):
        self.assertEqual(
            tokens("// c1\n\n  ;\n\nsearch synth\n"),
            [
                ("COMMENT", "// c1", 1, 1),
                ("SEMICOLON", ";", 3, 3),
                ("SEARCH", "search", 5, 1),
                ("IDENT", "synth", 5, 8),
                ("EOF", "", 6, 1),
            ],
        )

    def test_semicolon_runs_do_not_shift_lines(self):
        self.assertEqual(
            tokens(";;;\r\n\r\nnoise(0.5)\n  .write(o0)\n"),
            [
                ("SEMICOLON", ";", 1, 1),
                ("SEMICOLON", ";", 1, 2),
                ("SEMICOLON", ";", 1, 3),
                ("IDENT", "noise", 3, 1),
                ("LPAREN", "(", 3, 6),
                ("NUMBER", "0.5", 3, 7),
                ("RPAREN", ")", 3, 10),
                ("DOT", ".", 4, 3),
                ("WRITE", "write", 4, 4),
                ("LPAREN", "(", 4, 9),
                ("OUTPUT_REF", "o0", 4, 10),
                ("RPAREN", ")", 4, 12),
                ("EOF", "", 5, 1),
            ],
        )

    def test_span_after_trailing_comment_then_semicolon(self):
        # The rejected `;` is reported at its true (line 4, col 1) position.
        self.assertEqual(
            tokens("search synth\nnoise(0.5).write(o0)\n// c\n;\n")[-2:],
            [("SEMICOLON", ";", 4, 1), ("EOF", "", 5, 1)],
        )


class CommentThenSemicolonTests(DslErrorCase):
    """§3.1 step order: `;` after a COMMENT is not skipped; `;` before is."""

    def test_line_comment_then_semicolon_is_rejected(self):
        self.assertDslError(
            "search synth\nnoise(0.5).write(o0)\n// c\n;",
            "P001",
            4,
            1,
            "Expected identifier at line 4 col 1",
        )

    def test_block_comment_then_semicolon_is_rejected(self):
        self.assertDslError(
            "search synth\nnoise(0.5).write(o0)\n/*c*/;",
            "P001",
            3,
            6,
            "Expected identifier at line 3 col 6",
        )

    def test_comment_only_body_then_semicolon_is_rejected(self):
        self.assertDslError(
            "search synth\n// c\n;",
            "P001",
            3,
            1,
            "Expected identifier at line 3 col 1",
        )

    def test_interleaved_comment_and_semicolon_runs_are_rejected(self):
        src = "search synth\nnoise(0.5).write(o0)\n// a\n;\n// b\n;"
        self.assertDslError(src, "P001", 4, 1, "Expected identifier at line 4 col 1")

    def test_semicolon_before_comment_is_accepted(self):
        # 2a runs before 2b, so this ordering is legal and keeps the comment.
        self.assertEqual(
            passes("search synth\nnoise(0.5).write(o0)\n;\n// c"),
            ["noise", "blit"],
        )
        ast = parse(lex("search synth\nnoise(0.5).write(o0)\n;\n// c"), registry())
        self.assertEqual(ast["trailingComments"], ["// c"])
        ast = parse(lex("search synth\n; // c\nnoise(0.5).write(o0)"), registry())
        self.assertEqual(ast["plans"][0]["leadingComments"], ["// c"])

    def test_semicolon_run_then_comment_at_eof_is_accepted(self):
        ast = parse(lex("search synth\nnoise(0.5).write(o0);;\n// t\n"), registry())
        self.assertEqual(ast["trailingComments"], ["// t"])
        self.assertEqual(len(ast["plans"]), 1)

    def test_render_then_semicolons_then_comment_is_accepted(self):
        # 2d breaks the loop; `;`s there are consumed by parseRenderDirective.
        self.assertEqual(
            passes("search synth\nnoise(0.5).write(o0)\nrender(o0);;\n// t\n"),
            ["noise", "blit"],
        )

    def test_render_then_comment_then_semicolon_hits_expect_eof(self):
        # 2d breaks before the `;`; step 3 `expect EOF` then rejects it.
        self.assertDslError(
            "search synth\nnoise(0.5).write(o0)\nrender(o0)\n// t\n;",
            "P001",
            5,
            1,
            "Expected end of input at line 5 col 1",
        )


class BlockLevelSemicolonTests(DslErrorCase):
    """§3 parseBlock: semicolons consumed after a statement, not before it."""

    def test_leading_semicolon_in_block_is_rejected(self):
        self.assertDslError(
            "search synth\nif (1) { ; noise(0.5).write(o0); }",
            "P001",
            2,
            10,
            "Expected identifier at line 2 col 10",
        )

    def test_comment_then_semicolon_in_block_is_rejected(self):
        self.assertDslError(
            "search synth\nif (1) { noise(0.5).write(o0);\n// c\n;\n}",
            "P001",
            4,
            1,
            "Expected identifier at line 4 col 1",
        )

    def test_trailing_semicolon_runs_in_block_are_consumed(self):
        ast = parse(lex("search synth\nif (1) { noise(0.5).write(o0);;\n; }\n"), registry())
        self.assertEqual(len(ast["plans"][0]["then"]), 1)


if __name__ == "__main__":
    unittest.main()
