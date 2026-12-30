"""Object literal shape of the 2.x keyword-argument object in the DSL frontend:
empty objects, nested objects, value kinds, trailing commas, duplicate keys and
the P001 diagnostics for a malformed property list.

Offline parity checks for the ported parser
(`td/noisemaker/compiler/lang/parser.py`, `_parse_call` / `_parse_kwarg`)
against `reference/01-dsl-frontend.md`:

  * §4.2 — `parseKwarg(obj)` does `obj[key] = parseArg()`. A keyword argument
    list is therefore an ordered object of `IDENT : <expr>` properties with no
    wrapper key: the braces belong to the call, so `solid()` carries no
    `kwargs` and every `key: value` lands directly on the call's `kwargs`.
  * §4.2 step 4 — after `COMMA` the loop breaks on `RPAREN`, so a trailing
    comma before a closing delimiter is accepted. This is per call: an inner
    object may close with a trailing comma while the outer one does not.
  * §4.2 — the value slot is `parseArg()` → `parseAdditive()`, so arithmetic
    folds, array literals nest, string/hex/boolean values stay nodes, and a
    parenthesised group collapses to a single `Number`.
  * §2.1 — `exprStartTokens` omits `LBRACE`: `{}` never opens an object value,
    so `let a = {}` and `solid(a: {})` are `P001` at the `{`.
  * §4.2 — the property loop only enters on `IDENT` followed by `COLON`, so a
    name that is not an `IDENT` is never silently repaired into a property: a
    stray `:` where a name is expected is `P001` "Unexpected token COLON", a
    `NUMBER`/`STRING` name parses as a positional and dies on the leftover `:`
    as `P002` "Expect ')'", and a missing `:` after a lone `IDENT` is `P002`
    too. An unclosed call or nested object ends at EOF with `P002`.
  * Duplicate keys are a plain assignment: last value wins, no diagnostic, and
    the first insertion position is kept. Proto and dunder names are ordinary
    string keys of a Python `dict`, so `__proto__`, `constructor` and
    `toString` stay safe own properties instead of touching the prototype.

Python stdlib unittest only: no pytest, no TouchDesigner, no NM_REFERENCE_ROOT.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.parser import parse  # noqa: E402
from noisemaker.compiler.lang.validator import validate  # noqa: E402

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def parse_program(body):
    """Parse `body` as the statements of a `search synth` program."""
    return parse(lex('search synth\n%s\n' % body), registry())


def call_node(body):
    return parse_program(body)['plans'][0]['chain'][0]


def parse_error(body):
    """Return (code, line, column) for the first error, or None if accepted."""
    try:
        parse_program(body)
    except DslSyntaxError as err:
        diag = err.diagnostic
        loc = diag['location']
        return (diag['code'], loc['line'], loc['column'])
    return None


def error_message(body):
    try:
        parse_program(body)
    except DslSyntaxError as err:
        return err.message
    return ''


class EmptyObjectTest(unittest.TestCase):

    def test_call_without_properties_has_no_object(self):
        self.assertNotIn('kwargs', call_node('solid().write(o0)'))

    def test_empty_braces_are_not_a_value_after_equals(self):
        # `let a = ` is 8 characters, so the `{` sits at column 9.
        self.assertEqual(('P001', 2, 9), parse_error('let a = {}'))
        self.assertTrue(
            error_message('let a = {}').startswith("Expected expression after '='"))

    def test_empty_braces_are_not_a_property_value(self):
        # `solid(a: ` is 9 characters, so the `{` sits at column 10.
        self.assertEqual(('P001', 2, 10), parse_error('solid(a: {}).write(o0)'))

    def test_empty_braces_are_not_a_nested_property_value(self):
        self.assertEqual(('P001', 2, 17),
                         parse_error('solid(a: hsl(b: {})).write(o0)'))

    def test_empty_block_is_a_statement_body_not_an_object(self):
        self.assertEqual([], parse_program('if (1) {}')['plans'][0]['then'])


class PropertyListTest(unittest.TestCase):

    def test_single_property(self):
        node = call_node('solid(alpha: 0.5).write(o0)')
        self.assertEqual(['alpha'], list(node['kwargs']))
        self.assertEqual([], node['args'])
        self.assertEqual(0.5, node['kwargs']['alpha']['value'])

    def test_multi_property_order_follows_source(self):
        node = call_node('solid(alpha: 0.5, color: #fff, blend: 1).write(o0)')
        self.assertEqual(['alpha', 'color', 'blend'], list(node['kwargs']))

    def test_property_object_is_not_wrapped_in_an_extra_key(self):
        node = call_node('solid(alpha: 0.5).write(o0)')
        self.assertNotIn('object', node)
        self.assertNotIn('properties', node)
        self.assertIsInstance(node['kwargs'], dict)

    def test_nested_object_stays_under_its_property(self):
        node = call_node('solid(color: hsl(h: 0.1, s: 1, l: 0.5)).write(o0)')
        self.assertEqual(['color'], list(node['kwargs']))
        inner = node['kwargs']['color']['kwargs']
        self.assertEqual(['h', 's', 'l'], list(inner))
        self.assertEqual(0.1, inner['h']['value'])
        self.assertEqual(0.5, inner['l']['value'])

    def test_nested_object_in_let_expression(self):
        expr = parse_program('let a = hsla(h: 0.5, a: 1)')['vars'][0]['expr']
        self.assertEqual('hsla', expr['name'])
        self.assertEqual(['h', 'a'], list(expr['kwargs']))

    def test_three_levels_of_nested_objects(self):
        outer = call_node(
            'solid(color: one(a: two(b: three(c: 1)))).write(o0)')['kwargs']['color']
        self.assertEqual(['a'], list(outer['kwargs']))
        self.assertEqual(['b'], list(outer['kwargs']['a']['kwargs']))
        inner = outer['kwargs']['a']['kwargs']['b']['kwargs']
        self.assertEqual(['c'], list(inner))
        self.assertEqual(1.0, inner['c']['value'])

    def test_nested_object_does_not_leak_keys_upward(self):
        node = call_node('solid(color: hsl(h: 0.1, s: 1)).write(o0)')
        self.assertEqual(['color'], list(node['kwargs']))
        self.assertNotIn('s', node['kwargs'])


class PropertyValueTest(unittest.TestCase):

    def test_arithmetic_value_folds_at_parse_time(self):
        node = call_node('solid(alpha: 1 + 2 * 3).write(o0)')
        self.assertEqual(7.0, node['kwargs']['alpha']['value'])

    def test_negated_value(self):
        node = call_node('solid(alpha: -1).write(o0)')
        self.assertEqual(-1.0, node['kwargs']['alpha']['value'])

    def test_grouped_value_collapses_to_a_number(self):
        node = call_node('solid(alpha: (1 + 2)).write(o0)')
        self.assertEqual('Number', node['kwargs']['alpha']['type'])
        self.assertEqual(3.0, node['kwargs']['alpha']['value'])

    def test_array_value_keeps_its_elements(self):
        node = call_node('solid(vec: [1, 2, [3]]).write(o0)')
        arr = node['kwargs']['vec']
        self.assertEqual('ArrayLiteral', arr['type'])
        self.assertEqual(3, len(arr['elements']))
        self.assertEqual('ArrayLiteral', arr['elements'][2]['type'])
        self.assertEqual(3.0, arr['elements'][2]['elements'][0]['value'])

    def test_string_value(self):
        node = call_node('solid(name: "probe").write(o0)')
        self.assertEqual('String', node['kwargs']['name']['type'])
        self.assertEqual('probe', node['kwargs']['name']['value'])

    def test_hex_color_value(self):
        node = call_node('solid(color: #ff0000).write(o0)')
        self.assertEqual('Color', node['kwargs']['color']['type'])
        self.assertEqual([1.0, 0.0, 0.0, 1.0], node['kwargs']['color']['value'])

    def test_call_value_stays_a_call(self):
        node = call_node('solid(color: mixt(mix: 0.25)).write(o0)')
        color = node['kwargs']['color']
        self.assertEqual('Call', color['type'])
        self.assertEqual('mixt', color['name'])
        self.assertEqual(0.25, color['kwargs']['mix']['value'])

    def test_value_kinds_coexist_in_one_object(self):
        node = call_node(
            'solid(a: 1, b: "s", c: [1], d: #fff, e: hsl(h: 0.5)).write(o0)')
        kinds = [node['kwargs'][k]['type'] for k in ['a', 'b', 'c', 'd', 'e']]
        self.assertEqual(['Number', 'String', 'ArrayLiteral', 'Color', 'Call'], kinds)


class TrailingCommaTest(unittest.TestCase):

    def test_trailing_comma_before_rparen_is_accepted(self):
        self.assertIsNone(parse_error('solid(alpha: 0.5,)'))
        self.assertEqual(['alpha'], list(call_node('solid(alpha: 0.5,).write(o0)')['kwargs']))

    def test_trailing_comma_after_several_properties(self):
        node = call_node('solid(a: 1, b: 2,).write(o0)')
        self.assertEqual(['a', 'b'], list(node['kwargs']))

    def test_trailing_comma_after_a_nested_object(self):
        node = call_node('solid(color: hsl(h: 0.1,),).write(o0)')
        self.assertEqual(['h'], list(node['kwargs']['color']['kwargs']))

    def test_trailing_comma_inside_only_the_nested_object(self):
        node = call_node('solid(color: hsl(h: 0.1,)).write(o0)')
        self.assertEqual(['color'], list(node['kwargs']))
        self.assertEqual(['h'], list(node['kwargs']['color']['kwargs']))

    def test_trailing_comma_changes_no_value(self):
        plain = call_node('solid(a: 1, b: [2]).write(o0)')['kwargs']
        trailing = call_node('solid(a: 1, b: [2],).write(o0)')['kwargs']
        self.assertEqual(plain, trailing)

    def test_no_comma_between_properties_is_not_accepted(self):
        # `solid(a: 1 b` — the second `b` cannot extend the first value.
        self.assertEqual(('P002', 2, 12), parse_error('solid(a: 1 b: 2)'))

    def test_double_comma_is_rejected(self):
        self.assertEqual(('P001', 2, 12), parse_error('solid(a: 1,, b: 2)'))


class DuplicateKeyTest(unittest.TestCase):

    def test_duplicate_key_takes_last_value(self):
        node = call_node('solid(a: 1, a: 2).write(o0)')
        self.assertEqual(['a'], list(node['kwargs']))
        self.assertEqual(2.0, node['kwargs']['a']['value'])

    def test_duplicate_key_keeps_first_position(self):
        node = call_node('solid(a: 1, b: 2, a: 3).write(o0)')
        self.assertEqual(['a', 'b'], list(node['kwargs']))
        self.assertEqual(3.0, node['kwargs']['a']['value'])
        self.assertEqual(2.0, node['kwargs']['b']['value'])

    def test_duplicate_key_takes_last_location(self):
        node = call_node('solid(a: 1, a: 2).write(o0)')
        self.assertEqual({'line': 2, 'col': 16}, node['kwargs']['a']['loc'])

    def test_three_duplicates_collapse_to_one_key(self):
        node = call_node('solid(a: 1, a: 2, a: 3).write(o0)')
        self.assertEqual(['a'], list(node['kwargs']))
        self.assertEqual(3.0, node['kwargs']['a']['value'])

    def test_duplicate_key_overwrites_a_different_value_kind(self):
        node = call_node('solid(a: hsl(h: 0.1), a: 2).write(o0)')
        self.assertEqual('Number', node['kwargs']['a']['type'])
        self.assertEqual(2.0, node['kwargs']['a']['value'])

    def test_duplicate_key_is_not_a_parse_error(self):
        self.assertIsNone(parse_error('solid(a: 1, a: 2)'))

    def test_duplicate_key_emits_no_syntax_diagnostic(self):
        program = parse_program('solid(alpha: 1, alpha: 2).write(o0)')
        codes = [d['code'] for d in validate(program, registry())['diagnostics']]
        self.assertEqual(['S002'], codes)

    def test_duplicate_inside_a_nested_object_is_last_wins(self):
        inner = call_node('solid(color: hsl(h: 0.1, s: 1, h: 0.9)).write(o0)')
        keys = inner['kwargs']['color']['kwargs']
        self.assertEqual(['h', 's'], list(keys))
        self.assertEqual(0.9, keys['h']['value'])

    def test_duplicate_in_one_sibling_does_not_touch_the_other(self):
        node = call_node('solid(a: hsl(h: 0.1, h: 0.2), b: hsl(h: 0.3)).write(o0)')
        self.assertEqual(0.2, node['kwargs']['a']['kwargs']['h']['value'])
        self.assertEqual(0.3, node['kwargs']['b']['kwargs']['h']['value'])


class ProtoKeySafetyTest(unittest.TestCase):

    def test_proto_key_is_an_own_property(self):
        kwargs = call_node('solid(__proto__: 1).write(o0)')['kwargs']
        self.assertIn('__proto__', kwargs)
        self.assertEqual(1.0, kwargs['__proto__']['value'])

    def test_proto_key_does_not_corrupt_the_object(self):
        kwargs = call_node('solid(__proto__: 1, a: 2).write(o0)')['kwargs']
        self.assertEqual(['__proto__', 'a'], list(kwargs))
        self.assertEqual(2.0, kwargs['a']['value'])
        self.assertIs(dict, type(kwargs))

    def test_dunder_object_keys_are_stored_under_their_own_names(self):
        kwargs = call_node(
            'solid(constructor: 1, toString: 2, hasOwnProperty: 3).write(o0)')['kwargs']
        self.assertEqual(['constructor', 'toString', 'hasOwnProperty'], list(kwargs))
        self.assertEqual([1.0, 2.0, 3.0],
                         [kwargs[k]['value'] for k in kwargs])

    def test_dunder_key_is_not_a_callable_after_parsing(self):
        kwargs = call_node('solid(valueOf: 1).write(o0)')['kwargs']
        self.assertFalse(callable(kwargs['valueOf']))

    def test_duplicate_proto_key_takes_last_value(self):
        kwargs = call_node('solid(__proto__: hsl(h: 0.1), __proto__: 2).write(o0)')['kwargs']
        self.assertEqual(['__proto__'], list(kwargs))
        self.assertEqual(2.0, kwargs['__proto__']['value'])

    def test_proto_named_call_is_a_value_not_a_key(self):
        color = call_node('solid(color: __proto__(x: 1)).write(o0)')['kwargs']['color']
        self.assertEqual('Call', color['type'])
        self.assertEqual('__proto__', color['name'])


class PropertyDiagnosticTest(unittest.TestCase):

    def test_non_ident_number_name_is_not_a_property(self):
        # `solid(` is 6 characters, so the `1` sits at column 7. It parses as a
        # positional and the leftover `:` at column 8 stops the list: P002.
        self.assertEqual(('P002', 2, 8), parse_error('solid(1: 2).write(o0)'))
        self.assertTrue(error_message('solid(1: 2)').startswith("Expect ')'"))

    def test_string_property_name_is_rejected(self):
        self.assertEqual(('P002', 2, 10), parse_error('solid("k": 1).write(o0)'))

    def test_keyword_property_name_is_rejected(self):
        # Keywords are not IDENT, and `true` is an expression start: P002 at the
        # leftover `:`. Statement keywords cannot start an argument at all.
        self.assertEqual(('P002', 2, 11), parse_error('solid(true: 1).write(o0)'))
        self.assertEqual(('P001', 2, 7), parse_error('solid(let: 1).write(o0)'))
        self.assertEqual(('P001', 2, 7), parse_error('solid(if: 1).write(o0)'))
        self.assertEqual(('P001', 2, 7), parse_error('solid(write: 1).write(o0)'))

    def test_bare_colon_where_a_name_is_expected_is_p001(self):
        self.assertEqual(('P001', 2, 7), parse_error('solid(: 1).write(o0)'))
        self.assertTrue(
            error_message('solid(: 1)').startswith('Unexpected token COLON'))
        self.assertEqual(('P001', 2, 13), parse_error('solid(a: 1, : 2).write(o0)'))

    def test_missing_colon_is_rejected(self):
        # `solid(a 1)` — the `1` at column 9 cannot continue the property list.
        self.assertEqual(('P002', 2, 9), parse_error('solid(a 1).write(o0)'))

    def test_missing_colon_after_a_comma_is_a_mixed_list(self):
        # `b` after the comma is not `IDENT :`, so it becomes a positional and
        # the call is flagged as mixed rather than parsed as a property.
        node = call_node('solid(a: 1, b).write(o0)')
        self.assertEqual(['a'], list(node['kwargs']))
        self.assertEqual('Ident', node['args'][0]['type'])
        self.assertTrue(node.get('_mixedArgs'))

    def test_missing_value_after_colon_is_p001_at_the_delimiter(self):
        # `solid(a: 1, b:)` — the `)` at column 15 is not an expression start.
        self.assertEqual(('P001', 2, 15), parse_error('solid(a: 1, b:).write(o0)'))
        self.assertTrue(
            error_message('solid(a: 1, b:)').startswith("Expected expression after '='"))

    def test_unclosed_property_list_is_p002(self):
        # EOF is reported on line 3, column 1.
        self.assertEqual(('P002', 3, 1), parse_error('solid(a: 1'))
        self.assertEqual(('P002', 3, 1), parse_error('solid(a: 1, b: 2'))

    def test_unclosed_nested_object_is_p002(self):
        self.assertEqual(('P002', 3, 1), parse_error('solid(a: hsl(h: 0.1)'))

    def test_diagnostics_are_deterministic(self):
        seen = set()
        for _ in range(2):
            seen.add(parse_error('solid(: 1).write(o0)'))
        self.assertEqual({('P001', 2, 7)}, seen)


class PropertyCommentTest(unittest.TestCase):
    """Inline `/*...*/` never blocks the property list (reference/01 §4.2)."""

    def test_comment_between_name_and_colon(self):
        node = call_node('solid(a /*c*/ : 1).write(o0)')
        self.assertEqual(['a'], list(node['kwargs']))
        self.assertEqual(1.0, node['kwargs']['a']['value'])

    def test_comment_after_the_colon_is_skipped(self):
        node = call_node('solid(a: /*c*/ 1).write(o0)')
        self.assertEqual(1.0, node['kwargs']['a']['value'])

    def test_comment_before_the_comma_keeps_the_next_property(self):
        node = call_node('solid(a: 1 /*c*/, b: 2).write(o0)')
        self.assertEqual(['a', 'b'], list(node['kwargs']))
        self.assertEqual(2.0, node['kwargs']['b']['value'])

    def test_comment_after_the_comma_keeps_the_next_property(self):
        node = call_node('solid(a: 1, /*c*/ b: 2).write(o0)')
        self.assertEqual(['a', 'b'], list(node['kwargs']))

    def test_comment_before_rparen_after_a_trailing_comma(self):
        node = call_node('solid(a: 1, /*c*/).write(o0)')
        self.assertEqual(['a'], list(node['kwargs']))

    def test_comment_only_list_is_still_an_empty_object(self):
        # A comment is not a property, so the call carries no `kwargs` at all.
        self.assertNotIn('kwargs', call_node('solid(/*a*/ /*b*/).write(o0)'))

    def test_comment_inside_a_nested_object_value(self):
        inner = call_node('solid(a: hsl(h: /*c*/ 0.1)).write(o0)')
        self.assertEqual(['h'], list(inner['kwargs']['a']['kwargs']))
        self.assertEqual(0.1, inner['kwargs']['a']['kwargs']['h']['value'])

    def test_comment_between_duplicate_keys_still_collapses(self):
        node = call_node('solid(a: 1, /*c*/ a: 2).write(o0)')
        self.assertEqual(['a'], list(node['kwargs']))
        self.assertEqual(2.0, node['kwargs']['a']['value'])


class EmptyNestedObjectTest(unittest.TestCase):

    def test_nested_call_without_properties_is_a_bare_call(self):
        color = call_node('solid(color: hsl()).write(o0)')['kwargs']['color']
        self.assertEqual('Call', color['type'])
        self.assertEqual('hsl', color['name'])
        self.assertEqual([], color['args'])
        self.assertNotIn('kwargs', color)

    def test_nested_call_with_only_a_comment_is_a_bare_call(self):
        color = call_node('solid(color: hsl(/*c*/)).write(o0)')['kwargs']['color']
        self.assertNotIn('kwargs', color)


class MixedArgumentTest(unittest.TestCase):

    def test_positional_after_a_property_is_kept_out_of_kwargs(self):
        node = call_node('solid(a: 1, 2).write(o0)')
        self.assertEqual(['a'], list(node['kwargs']))
        self.assertEqual(1, len(node['args']))
        self.assertEqual(2.0, node['args'][0]['value'])
        self.assertTrue(node.get('_mixedArgs'))

    def test_positional_before_a_property_marks_the_same_mixed_form(self):
        node = call_node('solid(1, a: 2).write(o0)')
        self.assertEqual(['a'], list(node['kwargs']))
        self.assertEqual(1.0, node['args'][0]['value'])
        self.assertTrue(node.get('_mixedArgs'))

    def test_kwargs_only_call_is_not_marked_mixed(self):
        self.assertIsNone(call_node('solid(a: 2).write(o0)').get('_mixedArgs'))


class ReservedNameTest(unittest.TestCase):

    def test_output_ref_is_not_a_property_name(self):
        # `solid(` is 6 characters, so `o0` starts at column 7 and the leftover
        # `:` at column 9 is not part of a property list: P002.
        self.assertEqual(('P002', 2, 9), parse_error('solid(o0: 1).write(o0)'))
        self.assertTrue(error_message('solid(o0: 1)').startswith("Expect ')'"))

    def test_statement_keyword_name_is_p001_at_the_keyword(self):
        self.assertEqual(('P001', 2, 7), parse_error('solid(render: 1).write(o0)'))
        self.assertTrue(
            error_message('solid(render: 1)').startswith('Unexpected token RENDER'))


class KwargSpecialFormTest(unittest.TestCase):
    """`read` / `osc` / `from` read their arguments out of the same object."""

    def test_read_skip_is_only_set_for_a_true_boolean(self):
        self.assertTrue(call_node('read(tex: o0, _skip: true).write(o0)')['_skip'])

    def test_read_skip_ignores_a_false_boolean(self):
        self.assertNotIn('_skip', call_node('read(tex: o0, _skip: false).write(o0)'))

    def test_read_skip_ignores_a_number(self):
        self.assertNotIn('_skip', call_node('read(tex: o0, _skip: 1).write(o0)'))

    def test_osc_type_kwarg_selects_the_oscillator_transform(self):
        node = call_node('osc(type: 2, min: 0.5).write(o0)')
        self.assertEqual('Oscillator', node['type'])
        self.assertEqual(2.0, node['oscType']['value'])
        self.assertEqual(0.5, node['min']['value'])

    def test_osc_unknown_parameter_is_a_diagnostic(self):
        self.assertEqual(('P003', 2, 1), parse_error('osc(type: 2, bogus: 1).write(o0)'))

    def test_from_rejects_named_arguments(self):
        self.assertEqual(('P007', 2, 1), parse_error('from(synth, solid(), a: 1)'))
        self.assertTrue(
            error_message('from(synth, solid(), a: 1)')
            .startswith("'from' does not support named arguments"))


class PropertyNestingBudgetTest(unittest.TestCase):
    """An open argument list is one of the 512 nesting steps."""

    def test_511_signs_inside_a_kwarg_are_accepted(self):
        node = call_node('solid(a: %s1).write(o0)' % ('-' * 511))
        self.assertEqual(-1.0, node['kwargs']['a']['value'])

    def test_512_signs_inside_a_kwarg_hit_the_cap(self):
        # The 512th sign is the step past the budget: P001 at column 521.
        self.assertEqual(('P001', 2, 521),
                         parse_error('solid(a: %s1).write(o0)' % ('-' * 512)))
        self.assertTrue(
            error_message('solid(a: %s1)' % ('-' * 512))
            .startswith('Maximum nesting of 512 exceeded'))


class PropertyLocationTest(unittest.TestCase):

    def test_multiline_object_keeps_each_value_location(self):
        node = call_node('solid(\n  a: 1,\n  color: hsl(\n    h: 0.1)\n).write(o0)')
        self.assertEqual({'line': 3, 'col': 6}, node['kwargs']['a']['loc'])
        self.assertEqual({'line': 4, 'col': 10}, node['kwargs']['color']['loc'])
        self.assertEqual({'line': 5, 'col': 8},
                         node['kwargs']['color']['kwargs']['h']['loc'])


if __name__ == '__main__':
    unittest.main()
