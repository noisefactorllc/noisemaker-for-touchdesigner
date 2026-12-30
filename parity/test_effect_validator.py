"""Contract tests for noisemaker.runtime.effect_validator (GAP-003 port).

Mirrors the reference suite `shaders/tests/test_effect_definition_validation.js`
(noise@9d3474dfdc6c): structure-only validation over the definition schema,
deterministic, side-effect-free, insertion-ordered errors. The Effect-instance
branches are JS-only (see the port's module docstring); the corpus test runs
against the converted `td/noisemaker/effects/**/*.json` inventory.
"""

import copy
import glob
import json
import os
import sys
import unittest

sys.path.insert(0, 'td')

from noisemaker.compiler.lang.effect_registry import (  # noqa: E402
    ALIAS_EOL_DATE,
    EffectRegistry,
)
from noisemaker.runtime.effect_validator import (  # noqa: E402
    resolve_std_enum,
    validate_effect_definition,
)

EFFECTS_ROOT = 'td/noisemaker/effects'


def valid_definition():
    """A complete, valid plain-object definition exercising the schema surface."""
    return {
        'name': 'Validator Probe',
        'namespace': 'synth',
        'func': 'validatorProbe',
        'description': 'Used by the definition-validator tests',
        'tags': ['noise', 'util'],
        'openCategories': ['general'],
        'defaultProgram': 'search synth\nvalidatorProbe().write(o0)',
        'hidden': False,
        'uniformLayout': {
            'resolution': {'slot': 0, 'components': 'xy'},
            'time': {'slot': 0, 'components': 'z'},
        },
        'uniformLayouts': {
            'alt': {'amount': {'slot': 0, 'components': 'x'}}
        },
        'textures': {
            'scratch': {'width': 64, 'height': '100%', 'format': 'rgba16f'},
            'scaled': {
                'width': {'param': 'volumeSize', 'power': 2, 'default': 1024},
                'height': {'screenDivide': 'zoom', 'default': 8},
            },
        },
        'globals': {
            'amount': {
                'type': 'float', 'default': 0.5, 'uniform': 'amount',
                'min': 0, 'max': 1, 'step': 0.01, 'zero': 0,
                'ui': {'label': 'amount', 'control': 'slider', 'category': 'effect'},
            },
            'mode': {
                'type': 'int', 'default': 1, 'uniform': 'mode', 'define': 'PROBE_MODE',
                'choices': {'off': 0, 'on': 1, 'Group:': None},
                'ui': {'label': 'mode', 'control': 'dropdown', 'enabledBy': 'amount'},
            },
            'flag': {
                'type': 'boolean', 'default': True, 'uniform': 'flag',
                'ui': {'label': 'flag', 'control': 'checkbox',
                       'enabledBy': {'param': 'mode', 'eq': 1}},
            },
            'tint': {
                'type': 'color', 'default': [1, 0, 0], 'uniform': 'tint',
                'ui': {'label': 'tint', 'control': 'color'},
            },
            'point': {
                'type': 'vec3', 'default': [0, 0, 0], 'uniform': 'point',
                'min': [-1, -1, -1], 'max': [1, 1, 1],
                'ui': {'label': 'point', 'control': 'vector3', 'format': 'x/y/z'},
            },
            'table': {
                'type': 'int', 'default': 7, 'choices': {'a': 7, 'b': 9},
                'ui': {'label': 'table', 'control': 'dropdown', 'hidden': True},
            },
            'surfaceIn': {
                'type': 'surface', 'default': 'none', 'colorModeUniform': 'surfaceActive',
                'ui': {'label': 'surface', 'control': False},
            },
        },
        'passes': [{
            'name': 'render',
            'program': 'probe',
            'type': 'compute',
            'drawMode': 'points',
            'count': 'input',
            'countUniform': 'mode',
            'repeat': 2,
            'blend': ['ONE', 'ONE_MINUS_SRC_ALPHA'],
            'drawBuffers': 2,
            'workgroups': [8, 8, 1],
            'viewport': {'width': {'param': 'volumeSize', 'paramDefault': 64}, 'height': 32},
            'conditions': {
                'runIf': [{'uniform': 'mode', 'equals': 1}],
                'skipIf': [{'uniform': 'flag', 'equals': False}],
            },
            'uniforms': {'amount': 'amount', 'literal': 3},
            'inputs': {'srcTex': 'inputTex', 'scratchTex': 'scratch',
                       'paramTex': 'surfaceIn'},
            'outputs': {'fragColor': 'outputTex'},
        }],
    }


class TestEffectValidator(unittest.TestCase):

    def validate(self, d):
        return validate_effect_definition(d)

    def test_null_array_and_primitive_containers_produce_errors_without_throwing(self):
        self.assertEqual(validate_effect_definition(None),
                         ['Effect definition is null or undefined'])
        for bad in ([], ['x'], 'string', 42, True):
            errors = validate_effect_definition(bad)
            self.assertIsInstance(errors, list)
            self.assertTrue(errors)
            for e in errors:
                self.assertIsInstance(e, str)

    def test_valid_plain_object_definition_returns_no_errors(self):
        self.assertEqual(validate_effect_definition(valid_definition()), [])

    def test_converted_draw_keys_identify_original_names(self):
        d = valid_definition()
        d['drawKeys'] = {'op': 'synth.oldProbe', 'params': {'surfaceIn': 'tex'}}
        self.assertEqual(validate_effect_definition(d), [])
        for invalid in (None, {}, {'op': 'synth.oldProbe', 'params': {}, 'extra': 1},
                        {'op': 'oldProbe', 'params': {}},
                        {'op': 'synth.oldProbe', 'params': []},
                        {'op': 'synth.oldProbe', 'params': {'missing': 'tex'}},
                        {'op': 'synth.oldProbe', 'params': {'surfaceIn': ''}}):
            with self.subTest(draw_keys=invalid):
                d['drawKeys'] = invalid
                self.assertTrue(any('drawKeys' in e for e in validate_effect_definition(d)))

    def test_unknown_top_level_field_is_diagnosed(self):
        d = valid_definition()
        d['globalz'] = d['globals']
        self.assertEqual(
            len([e for e in validate_effect_definition(d) if 'globalz' in e]), 1)

    def test_unknown_spec_ui_pass_and_texture_fields_are_diagnosed(self):
        d = valid_definition()
        d['globals']['amount']['unkown'] = 1
        d['globals']['mode']['ui']['colour'] = 'red'
        d['passes'][0]['progam'] = 'typo'
        d['textures']['scratch']['widht'] = 8
        errors = validate_effect_definition(d)
        for needle in ('unkown', 'colour', 'progam', 'widht'):
            self.assertEqual(len([e for e in errors if needle in e]), 1, needle)

    def test_malformed_containers_are_reported_without_throwing(self):
        mutations = [
            lambda d: d.update(globals=['nope']),
            lambda d: d.update(globals='nope'),
            lambda d: d.update(globals={'g': None}),
            lambda d: d.update(globals={'g': []}),
            lambda d: d.update(globals={'g': {'type': 'float', 'default': 0.5, 'ui': 'slider'}}),
            lambda d: d.update(passes={'program': 'x'}),
            lambda d: d.update(passes=[None]),
            lambda d: d.update(passes=[{'program': 'p', 'inputs': 'x'}]),
            lambda d: d.update(passes=[{'program': 'p', 'outputs': 3}]),
            lambda d: d.update(passes=[{'program': 'p', 'uniforms': 'x'}]),
            lambda d: d.update(passes=[{'program': 'p', 'conditions': 'always'}]),
            lambda d: d.update(passes=[{'program': 'p', 'conditions': {'runIf': [None]}}]),
            lambda d: d.update(passes=[{'program': 'p',
                                        'conditions': {'runIf': [{'uniform': 7}]}}]),
            lambda d: d.update(passes=[{'program': 'p',
                                        'conditions': {'runIf': [{'uniform': 'mode'}]}}]),
            lambda d: d.update(passes=[{'program': 'p', 'conditions': {
                'runIf': [{'uniform': 'mode'}]}}]),
            lambda d: d.update(textures=['x']),
            lambda d: d.update(textures={'t': 'big'}),
            lambda d: d.update(textures={'t': {'width': 'banana'}}),
            lambda d: d.update(textures={'t': {'width': {'param': 42}}}),
            lambda d: d.update(textures={'t': {'width': {'wrong': 1}}}),
            lambda d: d.update(textures={'t': {'width': -4}}),
            lambda d: d.update(textures={'t': {'format': 'rgba999'}}),
            lambda d: d.update(uniformLayout={'u': {'slot': 'x', 'components': 'x'}}),
            lambda d: d.update(uniformLayout={'u': {'slot': 0, 'components': 'xyzwq'}}),
            lambda d: d.update(uniformLayout={'u': {'slot': 0, 'components': 'zy'}}),
            lambda d: d.update(uniformLayout={'u': {'slot': 0.5, 'components': 'x'}}),
            lambda d: d.update(uniformLayout={'u': {'slot': 0, 'components': 'x'},
                                              'v': {'slot': 0, 'components': 'y'},
                                              'w': {'slot': 0, 'components': 'x'}}),
            lambda d: d.update(uniformLayouts={'p': 'layout'}),
            lambda d: d.update(paramAliases='aliases'),
            lambda d: d.update(paramAliases={'amt': 'nosuchglobal'}),
            lambda d: d.update(tags='noise'),
            lambda d: d.update(tags=['not-a-tag']),
            lambda d: d.update(tags=[42]),
            lambda d: d.update(openCategories=[7]),
            lambda d: d.update(onInit='nope'),
            lambda d: d.update(onUpdate=42),
            lambda d: d.update(onDestroy={}),
            lambda d: d.update(asyncInit=True),
            lambda d: d.update(shaders='inline'),
            lambda d: d.update(shaders={'main': 'source'}),
            lambda d: d.update(deprecatedBy=5),
            lambda d: d.update(externalTexture=7),
        ]
        for i, mutate in enumerate(mutations):
            with self.subTest(i=i):
                d = valid_definition()
                mutate(d)
                errors = validate_effect_definition(d)
                self.assertTrue(errors)
                for e in errors:
                    self.assertIsInstance(e, str)

    def test_global_type_and_primitive_constraints_are_enforced(self):
        mutations = [
            lambda g: g['amount'].update(type='vec9'),
            lambda g: g['amount'].update(type=3),
            lambda g: g['amount'].update(default='high'),
            lambda g: g['amount'].update(default=float('nan')),
            lambda g: g['amount'].update(default=float('inf')),
            lambda g: g['mode'].update(default=1.5),
            lambda g: g['mode'].update(default='one'),
            lambda g: g['flag'].update(default=1),
            lambda g: g['tint'].update(default=[1, 0]),
            lambda g: g['tint'].update(default=[1, 0, 'a']),
            lambda g: g['point'].update(default=[0, 0]),
            lambda g: g['point'].update(min=[-1, -1]),
            lambda g: g['point'].update(max=1),
            lambda g: g['point'].update(default=[0, 0, 2]),
            lambda g: g['amount'].update(min='low'),
            lambda g: g['amount'].update(max=float('nan')),
            lambda g: g['amount'].update(min=0.9),
            lambda g: g['amount'].update(max=0.4),
            lambda g: g['amount'].update(step='x'),
            lambda g: g['amount'].update(zero=float('nan')),
            lambda g: g['mode'].update(choices=[0, 1]),
            lambda g: g['mode'].update(choices={'bad': 'x'}),
            lambda g: g['mode'].update(default=5),
            lambda g: g['table'].update(default=8),
            lambda g: g['surfaceIn'].update(colorModeUniform=3),
            lambda g: g['amount'].update(uniform=9),
            lambda g: g['mode'].update(define=5),
        ]
        for i, mutate in enumerate(mutations):
            with self.subTest(i=i):
                d = valid_definition()
                mutate(d['globals'])
                self.assertTrue(validate_effect_definition(d))

    def test_member_typed_globals_resolve_through_the_std_enum_tables(self):
        d = valid_definition()
        d['globals']['memberProbe'] = {
            'type': 'member', 'default': 'noSuchTable.member', 'enum': 'noSuchTable',
            'ui': {'label': 'member', 'control': 'dropdown'},
        }
        self.assertTrue(any('noSuchTable' in e for e in validate_effect_definition(d)))

        d2 = valid_definition()
        d2['globals']['memberProbe'] = {
            'type': 'member', 'default': 'oscType.sine', 'enum': 'oscType',
            'ui': {'label': 'member', 'control': 'dropdown'},
        }
        self.assertEqual(validate_effect_definition(d2), [])
        self.assertEqual(resolve_std_enum('oscType.sine'), ('leaf', 0))

    def test_duplicate_and_conflicting_bindings_and_layouts_are_diagnosed(self):
        d = valid_definition()
        d['globals']['other'] = {'type': 'float', 'default': 0, 'uniform': 'amount'}
        errors = validate_effect_definition(d)
        self.assertTrue(any('amount' in e for e in errors))

        d2 = valid_definition()
        d2['uniformLayout'] = {'a': {'slot': 1, 'components': 'x'},
                               'b': {'slot': 1, 'components': 'xy'}}
        self.assertTrue(any('slot 1' in e for e in validate_effect_definition(d2)))

        d3 = valid_definition()
        d3['uniformLayout'] = {'a': {'slot': 1, 'components': 'x'},
                               'b': {'slot': 1, 'components': 'x'}}
        self.assertTrue(validate_effect_definition(d3))

    def test_unsupported_binding_references_are_diagnosed(self):
        mutations = [
            lambda p: p['inputs'].update(bad=7),
            lambda p: p['inputs'].update(bad='notDeclaredAnywhere'),
            lambda p: p['outputs'].update(bad='notDeclaredAnywhere'),
            lambda p: p['uniforms'].update(bad=[]),
            lambda p: p['uniforms'].update(bad={'ref': 1}),
            lambda p: p['conditions']['runIf'].__setitem__(
                0, {'uniform': 'nosuch', 'equals': 1}),
            lambda p: p.update(countUniform='nosuch'),
            lambda p: p.update(count='banana'),
            lambda p: p.update(count=-1),
            lambda p: p.update(repeat=[]),
            lambda p: p.update(drawMode='hexagons'),
            lambda p: p.update(type='vertex'),
            lambda p: p.update(drawBuffers=0),
            lambda p: p.update(blend='on'),
            lambda p: p.update(blend=['ONE']),
            lambda p: p.update(workgroups='8'),
            lambda p: p.update(viewport=32),
            lambda p: p.update(entryPoint=7),
        ]
        for i, mutate in enumerate(mutations):
            with self.subTest(i=i):
                d = valid_definition()
                mutate(d['passes'][0])
                self.assertTrue(validate_effect_definition(d))

    def test_ui_enabledby_references_are_diagnosed(self):
        cases = [
            lambda ui: ui.update(enabledBy={'param': 'nosuch', 'eq': 1}),
            lambda ui: ui.update(enabledBy='nosuch'),
            lambda ui: ui.update(enabledBy={'param': 'mode'}),
            lambda ui: ui.update(enabledBy={'and': 'x'}),
            lambda ui: ui.update(control='dropdownx'),
            lambda ui: ui.update(label=7),
        ]
        for i, mutate in enumerate(cases):
            with self.subTest(i=i):
                d = valid_definition()
                mutate(d['globals']['flag']['ui'])
                self.assertTrue(validate_effect_definition(d))

    def test_ui_reset_on_change_is_accepted_as_a_boolean_and_diagnosed_otherwise(self):
        d = valid_definition()
        d['globals']['mode']['ui']['resetOnChange'] = True
        self.assertEqual(validate_effect_definition(d), [])
        d['globals']['mode']['ui']['resetOnChange'] = 'yes'
        self.assertEqual(
            len([e for e in validate_effect_definition(d) if 'resetOnChange' in e]), 1)

    def test_an_inherited_texture_dimension_is_accepted_as_a_boolean_and_diagnosed_otherwise(self):
        d = valid_definition()
        d['textures']['state'] = {'width': {'param': 'amount', 'inherit': True},
                                  'height': {'param': 'amount', 'inherit': True}}
        self.assertEqual(validate_effect_definition(d), [])
        d['textures']['state']['width']['inherit'] = 'yes'
        self.assertEqual(
            len([e for e in validate_effect_definition(d) if 'inherit' in e]), 1)

    def test_param_aliases_mapping_to_declared_globals_are_accepted(self):
        d = valid_definition()
        d['paramAliases'] = {'amt': 'amount'}
        self.assertEqual(validate_effect_definition(d), [])

    # ------------------------------------------------------------------
    # S007 / S008 deprecation surface: the definition-level alias table and
    # the registry checks the semantic validator turns into warnings.
    # ------------------------------------------------------------------

    def test_param_alias_shadowing_a_declared_global_is_rejected(self):
        for aliases in ({'amount': 'tint'}, {'amount': 'amount'}):
            with self.subTest(param_aliases=aliases):
                d = valid_definition()
                d['paramAliases'] = aliases
                errors = validate_effect_definition(d)
                self.assertEqual(
                    [f"paramAliases['amount'] collides with declared global 'amount'"],
                    errors)

    def test_canonical_names_and_clean_alias_tables_stay_silent(self):
        d = valid_definition()
        d['paramAliases'] = {'amt': 'amount', 'hueShift': 'tint'}
        d['hidden'] = True
        d['deprecatedBy'] = 'validatorProbeNext'
        self.assertEqual(validate_effect_definition(d), [])
        d['paramAliases'] = {}
        self.assertEqual(validate_effect_definition(d), [])

    @staticmethod
    def _deprecation_registry():
        base = {
            'namespace': 'synth',
            'globals': {'amount': {'type': 'float', 'default': 0.5}},
            'passes': [{'name': 'render', 'program': 'probe'}],
        }
        registry = EffectRegistry()
        registry.register(dict(base, name='Deprecated Probe', func='deprecatedProbe',
                               hidden=True, deprecatedBy='validatorProbeNext',
                               paramAliases={'amt': 'amount'}))
        registry.register(dict(base, name='Visible Probe', func='visibleProbe',
                               deprecatedBy='validatorProbeNext',
                               paramAliases={'amt': 'amount'}))
        registry.register(dict(base, name='Canonical Probe', func='canonicalProbe'))
        return registry

    def test_param_alias_resolution_emits_the_s007_warning_and_renames_in_place(self):
        registry = self._deprecation_registry()
        kwargs = {'amt': 0.75}
        self.assertEqual(
            ["param 'amt' is deprecated, use 'amount' instead. "
             "Aliases will be removed on %s." % ALIAS_EOL_DATE],
            registry.resolve_param_aliases('synth.deprecatedProbe', kwargs))
        self.assertEqual({'amount': 0.75}, kwargs)
        # Canonical spelling and effects without an alias table warn about nothing.
        self.assertEqual([], registry.resolve_param_aliases(
            'synth.deprecatedProbe', {'amount': 0.75}))
        self.assertEqual([], registry.resolve_param_aliases(
            'synth.canonicalProbe', {'amount': 0.75}))
        # Alias and canonical both present: canonical value wins, alias key is dropped.
        kwargs = {'amt': 0.25, 'amount': 0.75}
        self.assertEqual(1, len(registry.resolve_param_aliases(
            'synth.deprecatedProbe', kwargs)))
        self.assertEqual({'amount': 0.75}, kwargs)

    def test_semantic_validator_wires_alias_and_deprecation_warnings(self):
        from noisemaker.compiler.lang.lexer import lex
        from noisemaker.compiler.lang.parser import parse
        from noisemaker.compiler.lang.validator import validate

        registry = self._deprecation_registry()
        cases = {
            'search synth\ndeprecatedProbe(amt: 0.5).write(o0)': [
                ('S008', "effect 'deprecatedProbe' is deprecated, "
                         "use 'validatorProbeNext' instead."),
                ('S007', "param 'amt' is deprecated, use 'amount' instead. "
                         "Aliases will be removed on %s." % ALIAS_EOL_DATE),
            ],
            'search synth\nvisibleProbe(amt: 0.5).write(o0)': [
                ('S007', "param 'amt' is deprecated, use 'amount' instead. "
                         "Aliases will be removed on %s." % ALIAS_EOL_DATE),
            ],
            'search synth\ncanonicalProbe(amount: 0.5).write(o0)': [],
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                result = validate(parse(lex(source), registry), registry)
                self.assertEqual(expected,
                                 [(d['code'], d['message']) for d in result['diagnostics']])
                self.assertEqual({'amount': 0.5},
                                 result['plans'][0]['chain'][0]['args'])

    def test_effect_alias_emits_the_s008_warning_only_for_hidden_replacements(self):
        registry = self._deprecation_registry()
        self.assertEqual(
            "effect 'deprecatedProbe' is deprecated, "
            "use 'validatorProbeNext' instead.",
            registry.check_effect_alias('synth.deprecatedProbe'))
        self.assertIsNone(registry.check_effect_alias('synth.visibleProbe'))
        self.assertIsNone(registry.check_effect_alias('synth.canonicalProbe'))

    def test_pass_clear_and_sampler_types_consumed_by_the_runtime_are_validated(self):
        d = valid_definition()
        d['passes'][0]['clear'] = True
        d['passes'][0]['samplerTypes'] = {'srcTex': 'nearest', 'scratchTex': 'mipmap'}
        self.assertEqual(validate_effect_definition(d), [])
        d['passes'][0]['clear'] = 'yes'
        d['passes'][0]['samplerTypes'] = {'srcTex': 'bilinear'}
        errors = validate_effect_definition(d)
        self.assertEqual(len([e for e in errors if '"clear" must be a boolean' in e]), 1)
        self.assertEqual(len([e for e in errors if "samplerTypes 'srcTex'" in e]), 1)

    def test_enabled_by_accepts_a_not_condition_and_validates_what_it_wraps(self):
        d = valid_definition()
        d['globals']['mode']['ui']['enabledBy'] = {'not': {'param': 'amount', 'gt': 0.5}}
        self.assertEqual(validate_effect_definition(d), [])
        d['globals']['mode']['ui']['enabledBy'] = {'not': {'param': 'nope', 'gt': 0.5}}
        self.assertEqual(
            len([e for e in validate_effect_definition(d) if "unknown global 'nope'" in e]), 1)
        d['globals']['mode']['ui']['enabledBy'] = {'not': 'amount', 'param': 'amount'}
        self.assertEqual(
            len([e for e in validate_effect_definition(d)
                 if "unknown enabledBy field 'param'" in e]), 1)

    def test_single_channel_formats_both_backends_resolve_are_accepted(self):
        for fmt in ('r8', 'r8unorm', 'r16f', 'r16float', 'r32f', 'r32float'):
            with self.subTest(format=fmt):
                d = valid_definition()
                d['textures']['scratch']['format'] = fmt
                self.assertEqual(validate_effect_definition(d), [])
        d = valid_definition()
        d['textures']['scratch']['format'] = 'rg8'
        self.assertEqual(
            len([e for e in validate_effect_definition(d) if "unknown format 'rg8'" in e]), 1)

    def test_numeric_pass_uniform_literals_and_dimension_expressions_are_preserved(self):
        d = valid_definition()
        self.assertEqual(validate_effect_definition(d), [])
        d['passes'][0]['uniforms']['literal'] = 0
        d['passes'][0]['uniforms']['another'] = 12.5
        self.assertEqual(validate_effect_definition(d), [])
        d['textures']['expressions'] = {
            'width': {'scale': 0.5, 'clamp': {'min': 8, 'max': 256}},
            'height': {'param': 'volumeSize', 'multiply': 2, 'paramDefault': 64},
        }
        self.assertEqual(validate_effect_definition(d), [])

    def test_external_texture_and_mesh_declarations_resolve_declared_pass_inputs(self):
        for effect, field in (('filter/text', 'externalTexture'),
                              ('synth/media', 'externalTexture'),
                              ('render/meshLoader', 'externalMesh')):
            with self.subTest(effect=effect):
                with open(f'{EFFECTS_ROOT}/{effect}.json') as fh:
                    d = json.load(fh)
                self.assertEqual(validate_effect_definition(d), [])
                declared = d[field]
                self.assertTrue(declared)

    def test_validator_does_not_invoke_lifecycle_hooks(self):
        calls = []

        def hook():
            calls.append(1)

        d = valid_definition()
        d['onInit'] = hook
        d['onUpdate'] = hook
        d['onDestroy'] = hook
        d['asyncInit'] = hook
        self.assertEqual(validate_effect_definition(d), [])
        self.assertEqual(calls, [])

    def test_validator_never_mutates_the_definition(self):
        d = valid_definition()
        before = copy.deepcopy(d)
        self.assertEqual(validate_effect_definition(d), [])
        self.assertEqual(d, before)

    def test_validation_errors_follow_declaration_insertion_order(self):
        d = valid_definition()
        d['globals'] = {
            'zzz': {'type': 'float', 'default': 'bad'},
            'aaa': {'type': 'float', 'default': 'bad'},
        }
        errors = validate_effect_definition(d)
        z = next(i for i, e in enumerate(errors) if "'zzz'" in e)
        a = next(i for i, e in enumerate(errors) if "'aaa'" in e)
        self.assertLess(z, a)

    def test_dynamic_definition_corpus_every_tracked_effect_validates(self):
        files = sorted(glob.glob(f'{EFFECTS_ROOT}/**/*.json', recursive=True))
        self.assertTrue(files, 'expected a nonempty tracked definition inventory')
        failures = []
        for path in files:
            try:
                with open(path) as fh:
                    d = json.load(fh)
            except Exception as exc:  # import errors are failures, not skips
                failures.append(f'{path}: load failed: {exc}')
                continue
            try:
                errors = validate_effect_definition(d)
            except Exception as exc:
                failures.append(f'{path}: validator threw: {exc}')
                continue
            if errors:
                failures.append(f'{path}: {len(errors)} error(s): {errors[:3]}')
        self.assertEqual(failures, [], f'{len(files) - len(failures)}/{len(files)} clean; '
                                       f'failures: {failures[:5]}')
        print(f'[effect-validator corpus] files={len(files)} pass={len(files) - len(failures)} '
              f'failure={len(failures)} skip=0 unexecuted=0')

    # ------------------------------------------------------------------
    # GAP-004 texture-policy fields (mirrors shaders/tests/test_mip_controls.js
    # @2f47612c29045c1b91af94887a8ff20106e980ef, Part 1: 5 cases)
    # ------------------------------------------------------------------

    @staticmethod
    def _mip_probe_definition(textures, textures3d):
        """The reference suite's baseDefinition (message-identical shape)."""
        return {
            'name': 'Mip Probe',
            'namespace': 'synth',
            'func': 'mipProbe',
            'description': 'Texture policy probe used by tests',
            'tags': ['noise', 'util'],
            'textures': textures,
            'textures3d': textures3d,
            'passes': [
                {
                    'program': 'probe',
                    'inputs': {},
                    'outputs': {'color': 'acc'},
                },
            ],
        }

    def test_validator_accepts_policy_fields_on_their_declared_containers(self):
        errors = validate_effect_definition(self._mip_probe_definition(
            {'acc': {'width': 64, 'height': 64, 'format': 'rgba16f',
                     'mipmaps': True, 'persistent': True}},
            {'vol': {'width': 8, 'height': 8, 'depth': 8, 'format': 'rgba16f',
                     'filter': 'nearest'}},
        ))
        self.assertEqual(errors, [], f'expected no errors, got: {errors}')

    def test_validator_rejects_unknown_texture_spec_fields_typo_protection(self):
        errors = validate_effect_definition(self._mip_probe_definition(
            {'acc': {'width': 64, 'height': 64, 'mipps': True}},
            None,
        ))
        self.assertTrue(any("unknown field 'mipps'" in e for e in errors),
                         f'missing unknown-field report: {errors}')

    def test_validator_rejects_filter_outside_textures3d(self):
        errors = validate_effect_definition(self._mip_probe_definition(
            {'acc': {'width': 64, 'height': 64, 'filter': 'nearest'}},
            None,
        ))
        self.assertTrue(any('"filter" is only supported on 3D' in e for e in errors),
                         f'missing filter-container report: {errors}')

    def test_validator_rejects_unknown_filter_values(self):
        errors = validate_effect_definition(self._mip_probe_definition(
            None,
            {'vol': {'width': 8, 'height': 8, 'depth': 8, 'filter': 'bilinear'}},
        ))
        self.assertTrue(any("unknown filter 'bilinear'" in e for e in errors),
                         f'missing filter-value report: {errors}')

    # ------------------------------------------------------------------
    # Range-bound totality: a malformed default must be diagnosed, never
    # raise, when vector bounds are present.
    # ------------------------------------------------------------------

    def test_wrong_length_vector_defaults_against_vector_bounds_are_diagnosed(self):
        # Each case has a default whose length disagrees with the declared
        # type width while vector min/max of the correct width are present.
        # The validator must report the default and stay silent about the
        # range (the range itself is well formed) instead of raising.
        cases = [
            ('vec2', [1, 2, 3], [0, 0], [9, 9],
             '"default" must be an array of 2 finite numbers'),
            ('vec3', [1, 2, 3, 4], [0, 0, 0], [9, 9, 9],
             '"default" must be an array of 3 finite numbers'),
            ('vec4', [1, 2, 3, 4, 5], [0] * 4, [9] * 4,
             '"default" must be an array of 4 finite numbers'),
            ('mat3', [1] * 10, [0] * 9, [9] * 9,
             '"default" must be an array of 9 finite numbers'),
            ('color', [1, 2, 3, 4], [0] * 3, [9] * 3,
             '"default" must be a 3-component color array'),
        ]
        for spec_type, default, min_, max_, expected in cases:
            with self.subTest(type=spec_type, default=default):
                d = valid_definition()
                d['globals'] = {'probe': {'type': spec_type, 'default': default,
                                          'min': min_, 'max': max_}}
                errors = validate_effect_definition(d)  # must not raise
                self.assertEqual(
                    len([e for e in errors if 'probe' in e and expected in e]), 1,
                    f'expected exactly one {expected!r} report, got: {errors}')
                self.assertEqual(
                    [e for e in errors if 'outside the declared range' in e], [],
                    f'a wrong-length default must not be range-checked: {errors}')

    def test_mismatched_bound_shapes_and_default_lengths_never_raise(self):
        d = valid_definition()
        # Scalar min with array max, and a default long enough to overrun the
        # array bound once the shapes disagree.
        d['globals'] = {'probe': {'type': 'vec2', 'default': [1, 2, 3],
                                  'min': 0, 'max': [9, 9]}}
        errors = validate_effect_definition(d)
        self.assertEqual(
            len([e for e in errors if 'must both be scalars or both be arrays' in e]), 1)
        # A default that fits the type but not a shorter array bound.
        d['globals'] = {'probe': {'type': 'vec3', 'default': [1, 2, 3],
                                  'min': [0, 0], 'max': [9, 9]}}
        errors = validate_effect_definition(d)
        self.assertEqual(
            len([e for e in errors if '"min" must be an array of 3' in e]), 1)
        self.assertEqual(
            len([e for e in errors if '"max" must be an array of 3' in e]), 1)

    def test_malformed_containers_never_raise_across_declaration_sections(self):
        # Every section accepts an arbitrary JSON value without throwing.
        sections = ('globals', 'passes', 'textures', 'textures3d', 'uniformLayout',
                    'uniformLayouts', 'paramAliases', 'tiling', 'samplingRadius',
                    'cooperatingGroups', 'drawKeys', 'includes', 'state', 'uniforms')
        containers = (None, 0, 1.5, 'x', True, [], [None], {}, {'k': None})
        for section in sections:
            for container in containers:
                with self.subTest(section=section, container=repr(container)):
                    d = valid_definition()
                    d[section] = container
                    errors = validate_effect_definition(d)
                    self.assertIsInstance(errors, list)

    def test_validator_rejects_mipmaps_persistent_on_3d_specs_and_non_booleans(self):
        errors = validate_effect_definition(self._mip_probe_definition(
            {'acc': {'width': 64, 'height': 64, 'mipmaps': 'yes', 'persistent': 1}},
            {'vol': {'width': 8, 'height': 8, 'depth': 8, 'mipmaps': True,
                     'persistent': True}},
        ))
        for fragment in (
            '"mipmaps" must be a boolean',
            '"persistent" must be a boolean',
            '"mipmaps" is only supported on 2D',
            '"persistent" is only supported on 2D',
        ):
            self.assertTrue(any(fragment in e for e in errors),
                            f'missing report for {fragment}: {errors}')


if __name__ == '__main__':
    unittest.main()