"""Unary sign and nested-argument handling in the TouchDesigner 2.x DSL frontend.

Covers the reference contract in reference/01-dsl-frontend.md §4.4/§4.5:
numbers carry no leading sign in the lexeme and a well-formed exponent stays
inside it (rule 17), the parser folds unary ``-``/``+`` into the number, double
negation cancels, and parenthesized or nested-call arguments fold the same way.
"""
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _path in (_ROOT, os.path.join(_ROOT, 'td')):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from noisemaker.compiler.dsl_compiler import compile_graph  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402

SEARCH = 'search synth, filter, mixer\n'


def setUpModule():
    global REGISTRY
    REGISTRY = EffectRegistry.load_from_directory()


def types_and_lexemes(src):
    return [(t.type, t.lexeme) for t in lex(src)]


def uniform(src, key):
    """Compile SEARCH + src and return the first uniform value named `key`."""
    graph = compile_graph(SEARCH + src, REGISTRY)
    for plan in graph['passes']:
        values = plan.get('uniforms') or {}
        if key in values:
            return values[key]
    raise AssertionError('uniform %r not found' % key)


def rotation(expr):
    return uniform('gradient(rotation: %s).write(o1)\nrender(o1)\n' % expr, 'rotation')


def image_size(expr):
    return uniform('media(imageSize: %s).write(o1)\nrender(o1)\n' % expr, 'imageSize')


class LexerSignTest(unittest.TestCase):
    def test_signs_are_separate_tokens_from_the_number_lexeme(self):
        cases = {
            '-0.5': [('MINUS', '-'), ('NUMBER', '0.5'), ('EOF', '')],
            '+2.0': [('PLUS', '+'), ('NUMBER', '2.0'), ('EOF', '')],
            '--1': [('MINUS', '-'), ('MINUS', '-'), ('NUMBER', '1'), ('EOF', '')],
            '-.5': [('MINUS', '-'), ('NUMBER', '.5'), ('EOF', '')],
            '2- -0.5': [('NUMBER', '2'), ('MINUS', '-'), ('MINUS', '-'),
                        ('NUMBER', '0.5'), ('EOF', '')],
        }
        for src, expected in cases.items():
            self.assertEqual(types_and_lexemes(src), expected, src)

    def test_no_number_lexeme_carries_a_sign(self):
        for src in ('-0.5', '+2.0', '--1', '-1'):
            for token_type, lexeme in types_and_lexemes(src):
                if token_type == 'NUMBER':
                    self.assertFalse(lexeme[:1] in '+-', (src, lexeme))

    def test_adjacent_signs_do_not_merge_or_raise(self):
        for src in ('noise(scale: -)', 'noise(scale: --)', 'noise(scale: +2.0',
                    'noise(scale: -0.5'):
            self.assertEqual(types_and_lexemes(src)[-1][0], 'EOF', src)


class UnaryFoldingTest(unittest.TestCase):
    def test_negative_and_positive_literals_fold(self):
        self.assertEqual(rotation('-0.5'), -0.5)
        self.assertEqual(rotation('+2.0'), 2.0)

    def test_double_negation_cancels(self):
        self.assertEqual(rotation('--1'), 1.0)
        self.assertEqual(rotation('- -0.5'), 0.5)
        self.assertEqual(rotation('--0.25'), 0.25)

    def test_triple_negation_is_negative(self):
        self.assertEqual(rotation('-(-(-0.5))'), -0.5)

    def test_mixed_sign_runs_fold_left_to_right(self):
        self.assertEqual(rotation('+-1'), -1.0)
        self.assertEqual(rotation('-+1'), -1.0)
        self.assertEqual(rotation('++1'), 1.0)
        self.assertEqual(rotation('- - - - 1'), 1.0)
        self.assertEqual(rotation('-(-1)*-(-2)'), 2.0)

    def test_unary_binds_tighter_than_multiplicative_and_additive(self):
        self.assertEqual(rotation('-1 * 2'), -2.0)
        self.assertEqual(rotation('-0.5*2+1'), 0.0)
        self.assertEqual(rotation('-0.5 + 0.25'), -0.25)
        self.assertEqual(rotation('-(1/2)'), -0.5)
        self.assertEqual(rotation('-1/-2'), 0.5)

    def test_unary_minus_over_parenthesised_expression(self):
        self.assertEqual(rotation('-(-0.5)'), 0.5)
        self.assertEqual(rotation('-(0.5)'), -0.5)
        self.assertEqual(rotation('-((-(0.5)))'), 0.5)
        self.assertEqual(rotation('-Math.PI'), -3.141592653589793)

    def test_negative_zero_survives_a_single_negation(self):
        value = rotation('-0')
        self.assertEqual(value, 0.0)
        self.assertEqual(str(value), '-0.0')

    def test_signs_inside_let_initialisers_fold(self):
        ast = parse(lex(SEARCH + 'let k = --0.5\n'), REGISTRY)
        self.assertEqual(ast['vars'][0]['expr']['value'], 0.5)
        ast = parse(lex(SEARCH + 'let k = -0.5\n'), REGISTRY)
        self.assertEqual(ast['vars'][0]['expr']['value'], -0.5)


class NestedArgumentTest(unittest.TestCase):
    def test_negative_vector_components_in_a_call(self):
        self.assertEqual(image_size('vec2(-1, -0.5)'), [-1.0, -0.5])

    def test_negative_components_in_an_array_literal(self):
        self.assertEqual(image_size('[-1, -0.5]'), [-1.0, -0.5])

    def test_folded_components_inside_nested_calls(self):
        self.assertEqual(image_size('vec2(-(1), --0.5)'), [-1.0, 0.5])
        self.assertEqual(image_size('vec2(-0.5 * -2, -(0.5))'), [1.0, -0.5])
        self.assertEqual(image_size('[-(-1), - -0.5]'), [1.0, 0.5])

    def test_nested_parenthesised_arguments(self):
        self.assertEqual(rotation('(((0.25)))'), 0.25)
        self.assertEqual(rotation('((0.25 * (2)))'), 0.5)
        self.assertEqual(rotation('-(((-(0.125))))'), 0.125)

    def test_deeply_nested_parentheses_still_fold(self):
        depth = 100
        expr = '(' * depth + '-0.5' + ')' * depth
        self.assertEqual(rotation(expr), -0.5)

    def test_deeply_nested_unary_signs_still_fold(self):
        depth = 100
        self.assertEqual(rotation('-' * depth + '0.5'), 0.5)


class RejectionTest(unittest.TestCase):
    def test_dangling_sign_is_a_syntax_error_not_a_crash(self):
        for src in ('noise(scale: -).write(o1)\nrender(o1)\n',
                    'noise(scale: +).write(o1)\nrender(o1)\n'):
            with self.assertRaises(DslSyntaxError):
                compile_graph(SEARCH + src, REGISTRY)

    def test_unbalanced_parenthesis_is_a_syntax_error(self):
        for src in ('noise(scale: -(-0.5).write(o1)\nrender(o1)\n',
                    'noise(scale: (-0.5).write(o1)\nrender(o1)\n'):
            with self.assertRaises(DslSyntaxError):
                compile_graph(SEARCH + src, REGISTRY)

    def test_deep_nesting_fails_as_a_controlled_error_not_a_crash(self):
        # A pathological depth exceeds Python's recursion budget; the frontend
        # must surface a RecursionError, never an IndexError/AttributeError and
        # never a partial graph.
        expr = '(' * 300 + '-0.5' + ')' * 300
        with self.assertRaises(RecursionError):
            compile_graph(SEARCH + 'noise(scale: %s).write(o1)\nrender(o1)\n' % expr,
                          REGISTRY)

    def test_sign_is_explicitly_unary_not_part_of_the_literal(self):
        # Rule 17's additive exponent: a well-formed exponent lexes whole as one
        # NUMBER, so only the leading sign is a separate token. The `-` inside
        # `1e-3` belongs to the exponent lexeme, never to a unary fold.
        self.assertEqual(
            types_and_lexemes('1e-3'),
            [('NUMBER', '1e-3'), ('EOF', '')])
        self.assertEqual(
            types_and_lexemes('-1e-3'),
            [('MINUS', '-'), ('NUMBER', '1e-3'), ('EOF', '')])
        self.assertEqual(rotation('1e-3'), 0.001)
        self.assertEqual(rotation('-1e-3'), -0.001)

    def test_malformed_exponent_is_still_rejected(self):
        # A glued exponent with no digits never lexes; it is an L005 syntax error.
        for src in ('1e', '1e+', '1e-'):
            with self.subTest(src=src):
                with self.assertRaises(DslSyntaxError):
                    rotation(src)


if __name__ == '__main__':
    unittest.main()
