"""Duplicate / misordered top-level directives in the 2.x DSL.

Pins the front-end contract transcribed from the reference parser
(reference/01-dsl-frontend.md §3.1, §3.2, §10.8/§10.9):

  * `search` is mandatory, may appear once, and only before other statements
    (P004).
  * `seed` may appear once and only after `search` (P011).
  * `render(...)` terminates the program, so a second `render` is trailing
    input rather than a duplicate-directive error (P001).

Each rejection asserts code, message shape and the exact line/col of the
offending token, so a parser that failed elsewhere or accepted the input fails.
The accept cases assert the parsed AST / compiled graph, not just "no raise".
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_dsl          # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry   # noqa: E402
from noisemaker.compiler.lang.lexer import lex                    # noqa: E402
from noisemaker.compiler.lang.parser import parse                 # noqa: E402

REGISTRY = EffectRegistry.load_from_directory()
HEAD = 'search synth\n'
BODY = 'noise().write(o0)\n'
TAIL = 'render(o0)\n'


def failure(src):
    """Parse `src`, returning (code, message, line, col) of the raised error."""
    try:
        parsed = parse(lex(src), REGISTRY)
    except DslSyntaxError as exc:
        diag = exc.diagnostic
        if diag is None:
            raise AssertionError('error carries no diagnostic for %r' % (src,))
        return diag['code'], exc.message, exc.line, exc.col
    except (IndexError, AttributeError, KeyError) as exc:
        raise AssertionError('%r escaped as %s: %s' % (src, type(exc).__name__, exc))
    raise AssertionError('%r parsed instead of raising: %r' % (src, parsed))


class DuplicateDirectiveTest(unittest.TestCase):
    def test_duplicate_search_rejects_with_p004(self):
        cases = [
            ('adjacent', HEAD + 'search filter\n' + BODY + TAIL, 2, 1),
            ('same line', 'search synth search filter\n' + BODY + TAIL, 1, 14),
            ('comment between', HEAD + '// note\nsearch filter\n' + BODY + TAIL, 3, 1),
            ('CRLF', 'search synth\r\nsearch filter\r\nnoise().write(o0)\r\nrender(o0)\r\n', 2, 1),
        ]
        for name, src, line, col in cases:
            with self.subTest(case=name):
                code, message, got_line, got_col = failure(src)
                self.assertEqual('P004', code, message)
                self.assertEqual((line, col), (got_line, got_col), message)
                self.assertTrue(message.startswith(
                    'Only one search directive is allowed per program'), message)

    def test_search_after_body_statements_rejects_with_p004(self):
        cases = [
            ('after a chain', HEAD + BODY + 'search filter\n' + TAIL, 3, 1),
            ('after a let', HEAD + 'let a = 1\nsearch synth\nnoise(a).write(o0)\n' + TAIL, 3, 1),
            ('after a part', HEAD + 'part fx { .invert() }\nsearch filter\n'
             'noise().use(fx).write(o0)\n' + TAIL, 3, 1),
        ]
        for name, src, line, col in cases:
            with self.subTest(case=name):
                code, message, got_line, got_col = failure(src)
                self.assertEqual('P004', code, message)
                self.assertEqual((line, col), (got_line, got_col), message)
                self.assertTrue(message.startswith(
                    "'search' directive must appear before other statements"), message)

    def test_missing_search_rejects_with_p004(self):
        cases = [
            ('empty', ''),
            ('whitespace only', '  \n'),
            ('comment only', '// only a comment\n'),
            ('body only', 'noise().write(o0)\n' + TAIL),
            ('render only', TAIL),
        ]
        for name, src in cases:
            with self.subTest(case=name):
                code, message, _, _ = failure(src)
                self.assertEqual('P004', code, message)
                self.assertTrue(message.startswith(
                    "Missing required 'search' directive."), message)

    def test_duplicate_seed_rejects_with_p011(self):
        cases = [
            ('same value', HEAD + 'seed 7\nseed 7\n' + BODY + TAIL, 3, 1),
            ('different value', HEAD + 'seed 1\nseed 2\n' + BODY + TAIL, 3, 1),
            ('semicolon separator', HEAD + 'seed 1; seed 2\n' + BODY + TAIL, 2, 9),
        ]
        for name, src, line, col in cases:
            with self.subTest(case=name):
                code, message, got_line, got_col = failure(src)
                self.assertEqual('P011', code, message)
                self.assertEqual((line, col), (got_line, got_col), message)
                self.assertTrue(message.startswith(
                    'Only one seed directive is allowed per program'), message)

    def test_seed_before_search_rejects_with_p011(self):
        cases = [
            ('only seed', 'seed 1\n'),
            ('seed then search', 'seed 1\n' + HEAD + BODY + TAIL),
        ]
        for name, src in cases:
            with self.subTest(case=name):
                code, message, line, col = failure(src)
                self.assertEqual('P011', code, message)
                self.assertEqual((1, 1), (line, col), message)
                self.assertTrue(message.startswith(
                    "'seed' directive must follow the search directive"), message)

    def test_seed_after_body_statements_rejects_with_p011(self):
        cases = [
            ('after a chain', HEAD + BODY + 'seed 5\n' + TAIL, 3, 1),
            ('after a part', HEAD + 'part p { noise() }\nseed 4\n'
             'noise().use(p).write(o0)\n' + TAIL, 3, 1),
        ]
        for name, src, line, col in cases:
            with self.subTest(case=name):
                code, message, got_line, got_col = failure(src)
                self.assertEqual('P011', code, message)
                self.assertEqual((line, col), (got_line, got_col), message)
                self.assertTrue(message.startswith(
                    "'seed' directive must appear before other statements"), message)

    def test_duplicate_render_rejects(self):
        # render(...) ends the program (reference/01 §3.1d); the second render is
        # therefore unreachable trailing input, reported at its own keyword.
        cases = [
            ('adjacent', HEAD + BODY + 'render(o0)\nrender(o1)\n', 4, 1),
            ('same line', HEAD + BODY + 'render(o0) render(o0)\n', 3, 12),
            ('no chain', HEAD + 'render(o0)\nrender(o0)\n', 3, 1),
            ('after comment', HEAD + BODY + 'render(o0);\n// x\nrender(o0)\n', 5, 1),
        ]
        for name, src, line, col in cases:
            with self.subTest(case=name):
                code, message, got_line, got_col = failure(src)
                self.assertEqual('P001', code, message)
                self.assertEqual((line, col), (got_line, got_col), message)
                self.assertTrue(message.startswith('Expected end of input'), message)

    def test_single_directives_parse_and_compile(self):
        src = 'search synth\nseed 7\nnoise().write(o0)\nrender(o0)\n'
        program = parse(lex(src), REGISTRY)
        self.assertEqual(['synth'], program['namespace']['searchOrder'])
        self.assertEqual('synth', program['namespace']['default']['name'])
        self.assertEqual(7, program['seed']['value'])
        self.assertEqual({'line': 2, 'col': 1}, program['seed']['loc'])
        self.assertEqual('OutputRef', program['render']['type'])
        self.assertEqual('o0', program['render']['name'])
        self.assertEqual(1, len(program['plans']))

        graph = compile_dsl(src, REGISTRY)
        self.assertEqual('o0', graph['renderSurface'])
        self.assertEqual(1, len(graph['programs']))

    def test_multi_namespace_search_and_seed_zero_still_parse(self):
        src = 'search synth, filter\nseed 0\nnoise().write(o0)\nrender(o0)\n'
        program = parse(lex(src), REGISTRY)
        self.assertEqual(['synth', 'filter'], program['namespace']['searchOrder'])
        self.assertEqual(0, program['seed']['value'])
        graph = compile_dsl(src, REGISTRY)
        self.assertEqual('o0', graph['renderSurface'])

    def test_rejections_are_deterministic(self):
        sources = [
            HEAD + 'search synth\n' + BODY + TAIL,
            HEAD + 'seed 1\nseed 2\n' + BODY + TAIL,
            HEAD + BODY + 'render(o0)\nrender(o1)\n',
            HEAD + BODY + 'seed 5\n' + TAIL,
        ]
        for src in sources:
            with self.subTest(src=src):
                self.assertEqual(failure(src), failure(src))


if __name__ == '__main__':
    unittest.main()
