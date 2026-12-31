#!/usr/bin/env python3
"""W26 D25.4: real scalar division and nested iterate/replicate binder fields.

Two 2.x frontend contracts, both constant-folded/symbolic at parse time
(reference/01-dsl-frontend.md §4.4, §4.5):

  * `/` is JS IEEE-754 double division, never truncating integer division, and a
    zero divisor folds to Infinity/NaN instead of raising ZeroDivisionError.
    Operands must still be Number literals, so `i.index / 10` stays a syntax
    error ("Expected number") -- division must not become a symbolic Binary.
  * `iterate(i: 4, ...)` / `replicate(copies: 3, ...)` take one positional body
    plus one binder kwarg; binder fields reach the body as `Member` nodes
    (`i.index`, `i.pos`, `i.count`) and `time` stays a bare `Ident`. Nested
    binders keep their own names, and a single binder name is a plain Number.

This repo's registry has no `iterate`/`replicate`/`gen` effect, so compilation
stops at S001; the AST shape and the validator diagnostics are what is pinned.
"""

import math
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import compile_dsl  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import DslSyntaxError, parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

SEARCH = 'search filter, synth, render, points\n'
REGISTRY = EffectRegistry.load_from_directory()


def parse_body(body):
    return parse(lex(SEARCH + body), REGISTRY)


def diags(body):
    return [(d.get('code'), d.get('severity')) for d in
            validate(parse_body(body), REGISTRY)['diagnostics']]


def folded(expr):
    """Value of `expr` as the single positional arg of a folded synth call."""
    chain = parse_body('gradient().adjust(contrast: %s).write(o0)\n' % expr)['plans'][0]['chain']
    node = chain[1]['kwargs']['contrast']
    assert node['type'] == 'Number', node
    return node['value']


def binder_call(body):
    return parse_body(body)['plans'][0]['chain'][0]


class RealScalarDivision(unittest.TestCase):
    def test_quarter_is_point_two_five(self):
        self.assertEqual(folded('1 / 4'), 0.25)
        self.assertEqual(folded('1/4'), 0.25)          # whitespace-insensitive
        self.assertNotIsInstance(folded('1 / 4'), int)

    def test_negative_operand_keeps_fraction(self):
        self.assertEqual(folded('-3 / 2'), -1.5)
        self.assertEqual(folded('-1 / 2'), -0.5)

    def test_no_truncation_and_left_associative(self):
        self.assertEqual(folded('7 / 2'), 3.5)
        self.assertEqual(folded('1 / 3'), 1 / 3)
        self.assertEqual(folded('8 / 2 / 2'), 2.0)     # (8/2)/2, not 8/(2/2)
        self.assertEqual(folded('(1 / 4) * 2'), 0.5)
        self.assertEqual(folded('1e3 / 4'), 250.0)
        self.assertEqual(folded('Math.PI / 4'), math.pi / 4)

    def test_zero_divisor_is_infinite_not_an_exception(self):
        self.assertEqual(folded('1 / 0'), math.inf)
        self.assertEqual(folded('-1 / 0'), -math.inf)
        self.assertEqual(folded('1 / -0.0'), -math.inf)
        self.assertTrue(math.isnan(folded('0 / 0')))
        self.assertEqual(math.copysign(1, folded('-0.0 / 1')), -1.0)

    def test_zero_divisor_survives_the_whole_compiler(self):
        graph = compile_dsl(SEARCH + 'gradient().adjust(contrast: 1 / 4).write(o0)\n')
        self.assertEqual(graph['passes'][1]['uniforms']['contrast'], 0.25)
        graph = compile_dsl(SEARCH + 'gradient().adjust(contrast: 1 / 0).write(o0)\n')
        self.assertEqual(graph['passes'][1]['uniforms']['contrast'], 1)  # clamped
        # int param: Infinity is refused with S016 rather than reaching an int slot
        self.assertEqual(diags('gradient().adjust(mode: 1 / 0).write(o0)\n'),
                         [('S016', 'error')])

    def test_division_over_members_stays_symbolic(self):
        # W26 Phase 1 writes `1.7 * cos(i.index / i.count)`, so a member operand
        # must stay a Binary node instead of folding to a Number.
        call = binder_call('iterate(i: 4, gradient().adjust(contrast: i.index / 10)).write(o0)\n')
        node = call['args'][0]['chain'][1]['kwargs']['contrast']
        self.assertEqual(node['type'], 'Binary')
        self.assertEqual(node['op'], '/')
        self.assertEqual(node['left'], {'type': 'Member', 'path': ['i', 'index']})
        self.assertEqual(node['right']['value'], 10.0)


class NestedBinders(unittest.TestCase):
    def test_iterate_binder_kwarg_and_body(self):
        call = binder_call('iterate(i: 4, gradient().gen(i.index)).write(o0)\n')
        self.assertEqual(call['name'], 'iterate')
        self.assertEqual(call['kwargs']['i'], {'type': 'Number', 'value': 4.0,
                                               'loc': call['kwargs']['i']['loc']})
        body = call['args'][0]
        self.assertEqual(body['type'], 'Chain')
        self.assertEqual([c['name'] for c in body['chain']], ['gradient', 'gen'])
        self.assertEqual(body['chain'][1]['args'],
                         [{'type': 'Member', 'path': ['i', 'index']}])

    def test_replicate_copies_binder_fields_and_time(self):
        call = binder_call('replicate(copies: 3, gradient().gen(i.pos, i.count, time)).write(o0)\n')
        self.assertEqual(call['name'], 'replicate')
        self.assertEqual(call['kwargs']['copies']['value'], 3.0)
        args = call['args'][0]['chain'][1]['args']
        self.assertEqual([a.get('path') for a in args[:2]], [['i', 'pos'], ['i', 'count']])
        self.assertEqual(args[2], {'type': 'Ident', 'name': 'time'})

    def test_nested_binders_keep_distinct_names(self):
        call = binder_call('iterate(i: 4, iterate(j: 2, gradient().gen(i.index, j.pos))).write(o0)\n')
        self.assertEqual(call['kwargs']['i']['value'], 4.0)
        inner = call['args'][0]
        self.assertEqual(inner['name'], 'iterate')
        self.assertEqual(inner['kwargs']['j']['value'], 2.0)
        args = inner['args'][0]['chain'][1]['args']
        self.assertEqual([a['path'] for a in args], [['i', 'index'], ['j', 'pos']])

    def test_binder_count_is_also_a_number_expression(self):
        call = binder_call('iterate(i: 4 / 2, gradient()).write(o0)\n')
        self.assertEqual(call['kwargs']['i']['value'], 2.0)
        call = binder_call('iterate(i: 1 / 0, gradient()).write(o0)\n')
        self.assertTrue(math.isinf(call['kwargs']['i']['value']))

    def test_replicate_wrapping_iterate_keeps_both_binders_and_time(self):
        call = binder_call('replicate(copies: 3, iterate(i: 4, '
                           'gradient().gen(i.pos.x, i.count, time))).write(o0)\n')
        self.assertEqual(call['kwargs']['copies']['value'], 3.0)
        inner = call['args'][0]
        self.assertEqual(inner['name'], 'iterate')
        args = inner['args'][0]['chain'][1]['args']
        # A three-segment binder path keeps its full dotted path rather than
        # collapsing to the two-segment head (`i.pos`), which would silently
        # turn `i.pos.x` into a whole-vector field reference.
        self.assertEqual(args[0], {'type': 'Member', 'path': ['i', 'pos', 'x']})
        self.assertEqual(args[1], {'type': 'Member', 'path': ['i', 'count']})
        self.assertEqual(args[2], {'type': 'Ident', 'name': 'time'})

    def test_binder_count_division_sign_and_zero_never_raise(self):
        # `1 / 0` folds to Infinity in the parser; only random-call evaluation
        # (S012) treats a zero divisor as an error, so a binder count must not.
        call = binder_call('replicate(copies: -3 / 2, gradient()).write(o0)\n')
        self.assertEqual(call['kwargs']['copies']['value'], -1.5)
        call = binder_call('replicate(copies: 1 / 0, gradient()).write(o0)\n')
        self.assertTrue(math.isinf(call['kwargs']['copies']['value']))
        self.assertEqual(call['kwargs']['copies']['value'] > 0, True)

    def test_unknown_effects_still_report_s001(self):
        for body in ('iterate(i: 4, gradient()).write(o0)\n',
                     'replicate(copies: 3, gradient().gen(time)).write(o0)\n'):
            codes = [c for c, _ in diags(body)]
            self.assertIn('S001', codes)
            self.assertNotIn('S003', codes)   # binder fields are not failed lookups


if __name__ == '__main__':
    unittest.main()
