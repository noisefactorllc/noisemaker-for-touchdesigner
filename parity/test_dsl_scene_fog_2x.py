#!/usr/bin/env python3
"""W26 W13/W14: `fog(...)` modes and `camera(projection: "orthographic")`.

Canonical W26 P1-4 forms verified here (lexing/parsing only, no rendering):

    scene(fog(mode: "linear", distance: "radial", near: 2, far: 12,
              density: 0.15, color: [0.1, 0.2, 0.3]))
    scene(camera(projection: "orthographic", height: 4))

`td/noisemaker/compiler/lang/` has no `fog` / `camera` special case: neither
name is in `RESERVED_KEYWORDS` (lexer.py `_KEYWORDS`) and neither appears in
parser.py, validator.py or the effect JSON under `td/noisemaker/effects/`.
Both are therefore ordinary `Call` expression nodes and the contract that
matters is the generic one (reference/01-dsl-frontend.md §4.2 kwargs are
`IDENT` heads, §4.5 a single call used as a value stays a bare `Call`, and a
string payload is a raw, never-unescaped `String` node):

  * the enum-bearing kwargs `mode` and `distance` arrive as `String` nodes
    holding the author's exact text, so `exp2` and `planeAbs` keep their
    capitals and are never lower-cased, trimmed or mapped to numbers;
  * an unquoted enum (`mode: exp2`) is a plain `Ident` and is never coerced
    into a string;
  * `near`/`far`/`density`/`height` are `Number` nodes (`2` -> 2.0) and
    `color: [...]` is an `ArrayLiteral` of three `Number`s;
  * spacing (tight, padded, tabs, single quotes, leading-dot numbers) and
    line wrapping do not change the node structure, and numeric kwargs keep
    their source line;
  * `scene(fog(...), camera(...))` keeps both calls as ordered positional
    args and stays one chain element, so `scene(...).write(o0)` yields a
    two-element chain `[scene Call, Write]`.

Registry fact pinned below so a grammar regression cannot hide behind it:
this checkout ships no `scene`/`fog`/`camera` effect JSON, so the validator
reports S001 on the head and S005 on the now-first `write` (§7 registry).
The `|` in the card notation (`"linear"|"exp"`) is a choice list, NOT DSL
syntax: the lexer rejects `|` as L001.

Python stdlib unittest only: no TouchDesigner, no node, no browser.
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

SEARCH = 'search synth\n'

FOG = ('scene(fog(mode: "linear", distance: "radial", near: 2, far: 12, '
       'density: 0.15, color: [0.1, 0.2, 0.3]))')
CAMERA = 'scene(camera(projection: "orthographic", height: 4))'

_REGISTRY = None


def registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EffectRegistry.load_from_directory()
    return _REGISTRY


def program(body):
    return parse(lex(SEARCH + body + '\n'), registry())


def scene_head(body):
    plan = program(body)['plans'][0]
    call = plan['chain'][0]
    assert call['name'] == 'scene', call
    return call


def scene_arg(body, index=0):
    """The `index`-th positional arg node of the `scene(...)` head."""
    return scene_head(body)['args'][index]


def kwargs_of(call):
    """Node kwargs, or `{}`: a `Call` with no kwargs omits the key entirely."""
    return call.get('kwargs') or {}


def kwarg_values(call):
    """(name, value) pairs for string/number kwargs, sorted by name - loc-free."""
    return sorted((k, v['value']) for k, v in kwargs_of(call).items()
                  if v.get('type') in ('String', 'Number'))


def array_values(node):
    return [e['value'] for e in node['elements']]


def sig(node):
    """Structure-only signature: drops `loc` so spacing variants compare."""
    out = dict((k, v) for k, v in node.items() if k != 'loc')
    for key in ('args', 'elements'):
        if isinstance(out.get(key), list):
            out[key] = [sig(x) for x in out[key]]
    if isinstance(out.get('kwargs'), dict):
        out['kwargs'] = dict((k, sig(v)) for k, v in out['kwargs'].items())
    return out


def parse_code(body):
    try:
        program(body)
    except DslSyntaxError as err:
        return err.diagnostic['code']
    return None


def diagnostic_codes(body):
    return [d['code'] for d in validate(program(body), registry())['diagnostics']]


class FogKwargTest(unittest.TestCase):

    def test_canonical_linear_radial_fog(self):
        fog = scene_arg(FOG)
        self.assertEqual('Call', fog['type'])
        self.assertEqual('fog', fog['name'])
        self.assertEqual([], fog['args'])
        self.assertEqual(['color', 'density', 'distance', 'far', 'mode', 'near'],
                         sorted(fog['kwargs']))
        self.assertEqual({'type': 'String', 'value': 'linear'}, fog['kwargs']['mode'])
        self.assertEqual({'type': 'String', 'value': 'radial'}, fog['kwargs']['distance'])
        self.assertEqual([('density', 0.15), ('distance', 'radial'), ('far', 12.0),
                          ('mode', 'linear'), ('near', 2.0)],
                         kwarg_values(fog))
        color = fog['kwargs']['color']
        self.assertEqual('ArrayLiteral', color['type'])
        self.assertEqual([0.1, 0.2, 0.3], array_values(color))

    def test_all_nine_mode_distance_pairs_keep_their_text(self):
        for mode in ('linear', 'exp', 'exp2'):
            for distance in ('radial', 'plane', 'planeAbs'):
                body = 'scene(fog(mode: "%s", distance: "%s"))' % (mode, distance)
                with self.subTest(mode=mode, distance=distance):
                    fog = scene_arg(body)
                    self.assertEqual({'type': 'String', 'value': mode},
                                     fog['kwargs']['mode'])
                    self.assertEqual({'type': 'String', 'value': distance},
                                     fog['kwargs']['distance'])

    def test_enum_words_are_not_reserved_keywords(self):
        words = 'fog camera mode distance exp exp2 radial plane planeAbs orthographic'
        self.assertEqual(['IDENT'] * 10, [t.type for t in lex(words)][:-1])

    def test_unquoted_mode_is_an_ident_and_is_not_coerced(self):
        fog = scene_arg('scene(fog(mode: exp2, distance: planeAbs))')
        self.assertEqual({'type': 'Ident', 'name': 'exp2'}, fog['kwargs']['mode'])
        self.assertEqual({'type': 'Ident', 'name': 'planeAbs'}, fog['kwargs']['distance'])
        self.assertNotIn('value', fog['kwargs']['mode'])

    def test_number_kwargs_keep_exact_values(self):
        fog = scene_arg('scene(fog(near: 2, far: 12, density: 0.15))')
        self.assertEqual([('density', 0.15), ('far', 12.0), ('near', 2.0)],
                         kwarg_values(fog))
        self.assertEqual('Number', fog['kwargs']['near']['type'])
        # Exponent and integer spellings normalise to the same float.
        expo = scene_arg('scene(fog(near: 1e1, far: 3.0))')
        self.assertEqual([('far', 3.0), ('near', 10.0)], kwarg_values(expo))

    def test_fog_loc_is_the_call_head(self):
        # `search` is line 1, so `scene` is line 2 col 1 and `fog` col 7.
        self.assertEqual({'line': 2, 'col': 1}, scene_head(FOG)['loc'])
        self.assertEqual({'line': 2, 'col': 7}, scene_arg(FOG)['loc'])

    def test_spacing_variants_are_structurally_equivalent(self):
        variants = [
            FOG,
            ('scene(fog(mode:"linear",distance:"radial",near:2,far:12,'
             'density:0.15,color:[0.1,0.2,0.3]))'),
            ('scene(fog(mode : "linear", distance : "radial", near : 2, far : 12, '
             'density : 0.15, color : [0.1, 0.2, 0.3]))'),
            ('scene(fog(mode:\t"linear",\tdistance:\t"radial",\tnear:\t2,\tfar:\t12,'
             '\tdensity:\t0.15,\tcolor:\t[0.1, 0.2, 0.3]))'),
            ("scene(fog(mode: 'linear', distance: 'radial', near: 2, far: 12, "
             "density: 0.15, color: [.1, .2, .3]))"),
            'scene(fog (mode: "linear", distance: "radial", near: 2, far: 12, '
            'density: 0.15, color: [0.1, 0.2, 0.3]))',
        ]
        baseline = sig(scene_arg(variants[0]))
        for body in variants[1:]:
            with self.subTest(body=body):
                self.assertEqual(baseline, sig(scene_arg(body)))

    def test_wrapped_kwargs_keep_their_lines(self):
        body = ('scene(fog(mode: "exp2",\n'
                '          distance: "planeAbs",\n'
                '          near: 2,\n'
                '          far: 12,\n'
                '          density: 0.15,\n'
                '          color: [0.1, 0.2, 0.3])).write(o0)')
        fog = scene_arg(body)
        self.assertEqual({'line': 2, 'col': 7}, fog['loc'])
        self.assertEqual(4, fog['kwargs']['near']['loc']['line'])
        self.assertEqual(5, fog['kwargs']['far']['loc']['line'])
        self.assertEqual(6, fog['kwargs']['density']['loc']['line'])
        self.assertEqual('exp2', fog['kwargs']['mode']['value'])
        self.assertEqual('planeAbs', fog['kwargs']['distance']['value'])
        # The color array stays on its own line, three elements wide.
        color = fog['kwargs']['color']
        self.assertEqual([7, 7, 7], [e['loc']['line'] for e in color['elements']])
        self.assertEqual([0.1, 0.2, 0.3], array_values(color))

    def test_positional_value_and_kwargs_mix(self):
        fog = scene_arg('scene(fog(2, mode: "exp"))')
        self.assertEqual([2.0], [a['value'] for a in fog['args']])
        self.assertEqual('exp', fog['kwargs']['mode']['value'])


class CameraKwargTest(unittest.TestCase):

    def test_canonical_orthographic_camera(self):
        cam = scene_arg(CAMERA)
        self.assertEqual('Call', cam['type'])
        self.assertEqual('camera', cam['name'])
        self.assertEqual([], cam['args'])
        self.assertEqual({'type': 'String', 'value': 'orthographic'},
                         cam['kwargs']['projection'])
        self.assertEqual({'type': 'Number', 'value': 4.0, 'loc': {'line': 2, 'col': 50}},
                         cam['kwargs']['height'])
        self.assertEqual({'line': 2, 'col': 7}, cam['loc'])

    def test_projection_alone_is_accepted(self):
        cam = scene_arg('scene(camera(projection: "orthographic"))')
        self.assertEqual({'projection': {'type': 'String', 'value': 'orthographic'}},
                         cam['kwargs'])

    def test_other_projection_names_are_not_validated_away(self):
        # The frontend carries the author's text; unknown enum members are a
        # downstream (validator/registry) concern, never a parse error.
        cam = scene_arg('scene(camera(projection: "perspective", height: 4))')
        self.assertEqual('perspective', cam['kwargs']['projection']['value'])

    def test_spacing_variants_are_structurally_equivalent(self):
        variants = [
            CAMERA,
            'scene(camera(projection:"orthographic",height:4))',
            'scene(camera(projection : "orthographic", height : 4))',
            'scene(camera(projection:\t"orthographic",\theight:\t4))',
            "scene(camera(projection: 'orthographic', height: 4e0))",
        ]
        baseline = sig(scene_arg(variants[0]))
        for body in variants[1:]:
            with self.subTest(body=body):
                self.assertEqual(baseline, sig(scene_arg(body)))

    def test_wrapped_camera_keeps_its_lines(self):
        cam = scene_arg('scene(camera(projection: "orthographic",\n'
                        '              height: 4))')
        self.assertEqual({'line': 2, 'col': 7}, cam['loc'])
        self.assertEqual(3, cam['kwargs']['height']['loc']['line'])


class SceneNestingTest(unittest.TestCase):

    def test_fog_and_camera_are_sibling_positional_args(self):
        call = scene_head('scene(fog(mode: "exp", color: [0, 0, 0]), '
                          'camera(projection: "orthographic", height: 4))')
        self.assertEqual(['fog', 'camera'], [a['name'] for a in call['args']])
        self.assertEqual({}, kwargs_of(call))

    def test_nested_calls_stay_bare_calls_not_chains(self):
        for body in (FOG, CAMERA):
            with self.subTest(body=body):
                arg = scene_arg(body)
                self.assertEqual('Call', arg['type'])
                # A one-element chain is `[scene Call]`; the write target lives
                # in the plan's own `write` slot, not in `chain`.
                plan = program(body)['plans'][0]
                self.assertEqual(['Call'], [s['type'] for s in plan['chain']])
                self.assertEqual(['scene'], [s.get('name') for s in plan['chain']])
                self.assertEqual({'type': 'OutputRef', 'name': 'o0'},
                                 program(body + '.write(o0)')['plans'][0]['write'])

    def test_write_target_is_an_output_ref(self):
        plan = program(FOG + '.write(o0)')['plans'][0]
        self.assertEqual({'type': 'OutputRef', 'name': 'o0'}, plan['write'])

    def test_registry_has_no_scene_fog_or_camera_effect(self):
        # Registry fact of this checkout: no effect JSON for any of the three,
        # so the validator reports S001 on the head and S005 on the first write.
        reg = registry()
        for name in ('scene', 'fog', 'camera'):
            with self.subTest(name=name):
                self.assertIsNone(reg.get_effect(name))
        self.assertEqual(['S001', 'S005'], diagnostic_codes(FOG + '.write(o0)'))
        self.assertEqual(['S001', 'S005'], diagnostic_codes(CAMERA + '.write(o0)'))

    def test_nine_mode_pairs_parse_inside_a_full_program(self):
        # Nine statements, but only o0-o7 exist, so they share one surface;
        # a repeated write target is legal (9 plans, 9 writes).
        pairs = [(m, d) for m in ('linear', 'exp', 'exp2')
                 for d in ('radial', 'plane', 'planeAbs')]
        body = ''.join('scene(fog(mode: "%s", distance: "%s")).write(o%d)\n'
                       % (m, d, i % 8) for i, (m, d) in enumerate(pairs))
        parsed = program(body)
        self.assertEqual(9, len(parsed['plans']))
        self.assertEqual(['o0', 'o1', 'o2', 'o3', 'o4', 'o5', 'o6', 'o7', 'o0'],
                         [p['write']['name'] for p in parsed['plans']])
        fogs = [p['chain'][0]['args'][0] for p in parsed['plans']]
        self.assertEqual(['linear', 'linear', 'linear', 'exp', 'exp', 'exp',
                          'exp2', 'exp2', 'exp2'],
                         [f['kwargs']['mode']['value'] for f in fogs])
        self.assertEqual(['radial', 'plane', 'planeAbs'] * 3,
                         [f['kwargs']['distance']['value'] for f in fogs])

    def test_out_of_range_surface_is_rejected(self):
        # Boundary: o8 does not exist in a 2.x program (o0-o7 only).
        self.assertEqual('L004', parse_code('scene(fog(mode: "exp")).write(o8)'))


class FogBoundaryTest(unittest.TestCase):

    def test_pipe_choice_notation_is_not_dsl(self):
        # The card's `"linear"|"exp"` is a choice list; `|` is L001.
        self.assertEqual('L001', parse_code('scene(fog(mode: "linear"|"exp").write(o0)'))
        self.assertEqual('L001', parse_code('scene(fog(mode: "exp2"|"exp").write(o0)'))

    def test_missing_colon_is_a_parse_error(self):
        self.assertEqual('P002', parse_code('scene(fog(mode "exp")).write(o0)'))

    def test_missing_comma_between_kwargs_is_a_parse_error(self):
        self.assertEqual('P002', parse_code('scene(fog(mode: "exp" distance: "plane"))'
                                           '.write(o0)'))

    def test_unclosed_call_is_a_parse_error(self):
        self.assertEqual('P002', parse_code('scene(fog(mode: "exp"'))
        self.assertEqual('P002', parse_code('scene(camera(projection: "orthographic"'))

    def test_empty_fog_and_trailing_comma_are_accepted(self):
        self.assertIsNone(parse_code('scene(fog()).write(o0)'))
        self.assertIsNone(parse_code('scene(fog(mode: "exp",)).write(o0)'))
        self.assertEqual({}, kwargs_of(scene_arg('scene(fog()).write(o0)')))
        self.assertEqual('exp',
                         scene_arg('scene(fog(mode: "exp",)).write(o0)'
                                   )['kwargs']['mode']['value'])

    def test_literal_choice_words_are_case_sensitive_text(self):
        fog = scene_arg('scene(fog(mode: "planeAbs", distance: "PlaneAbs"))')
        self.assertEqual('planeAbs', fog['kwargs']['mode']['value'])
        self.assertEqual('PlaneAbs', fog['kwargs']['distance']['value'])
        self.assertNotEqual(fog['kwargs']['mode']['value'],
                            fog['kwargs']['distance']['value'])


if __name__ == '__main__':
    unittest.main()
