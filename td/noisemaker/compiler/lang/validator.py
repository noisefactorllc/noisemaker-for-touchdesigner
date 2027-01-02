"""validator.py — semantic analysis: AST -> flattened plans. Port of hlsl Compiler/Lang/Validator.cs
(shaders/src/lang/validator.js, reference/02).

Produces `{plans, diagnostics, render, searchNamespaces}` where each plan is
`{chain:[step], write, write3d, final, states}` and each step is
`{op, args, from, temp[, builtin]}`. Step args are NATIVE values (number / bool / [r,g,b] /
{kind,name} surface / oscillator config) — the C# ArgValue/StepArgs/JsonValue ceremony collapses
to Python dicts; cloning follows the reference's JSON deep-clone.

PARITY-CRITICAL behaviors replicated (reference/02):
  - GLOBAL monotonic tempIndex across all plans; the effect step's temp is allocated AFTER arg
    resolution (which may recurse into process_chain for inline surface subchains) — H1.
  - Op-name resolution is FIRST-MATCH over [explicit-resolved, ...searchOrder] — §5.2 H8.
  - clamp via double comparisons; S002 warns; out-of-range silently clamped — §2.1 H13.
  - member resolution falls back to 0 — §6.6 H14.
  - args keyed by def.name (DSL name), NOT uniform — H9.
  - errors are collected, not thrown, except missing-search — §1.2 H11.

Unimplemented paths raise UnsupportedDsl (mirrors hlsl NotImplementedException) — FAIL LOUDLY:
  if/elif/else, break/continue/return, Func, state-value args.
"""
import json
import math
import re

from . import discrete_int
from . import draws
from . import enum_paths
from . import enums
from . import randomize
from .ast import NodeKind as K

_ELEMENT_ID_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_]*$')
_LEGACY_1X_SHADERS_RE = re.compile(r'^1(?:\.(?:0|[1-9][0-9]*)){0,2}$')


def _literal_text(value):
    """Match JavaScript's literal display in automation diagnostics."""
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        # Same `String(n)` contract as the S002/S016 text: `str(int(1e21))` is a
        # 22-digit run where JS prints `1e+21`, and `str(1.5e-07)` keeps a
        # two-digit exponent JS never emits.
        return _jsnum(value)
    return str(value)


def _json_clone(value):
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
    if isinstance(value, dict):
        return {key: _json_clone(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_clone(item) for item in value]
    return value


class UnsupportedDsl(Exception):
    """A DSL feature not implemented in this first-cut frontend. Never silently wrong."""


_STATE_SURFACES = frozenset(['time', 'frame', 'mouse', 'resolution', 'seed', 'a'])

# Compiler-/backend-owned texture names. A 3D target built from a bare
# identifier reaches the expander as a literal surface name (reference/03 §5
# `resolveGlobalSurfaceRef` leaves non o/vol/geo/xyz/vel/rgba 0-7 strings
# alone), so any of these would misbind a feedback or internal texture.
_RESERVED_3D_SURFACE_NAMES = frozenset([
    'feedback', 'selfTex', 'inputTex', 'inputTex3d', 'inputGeo', 'inputXyz',
    'inputVel', 'inputRgba', 'outputTex', 'outputTex3d', 'outputXyz',
    'outputVel', 'outputRgba', 'output', 'source', 'read', 'write', 'write3d',
    'read3d', 'pipeline', 'compute', 'null', 'undefined',
])
# Prefixes whose `prefix + digit` lexemes are surface references; a non 0-7
# variant (`vol8`, `o9`, `xyz12`) is out of range, never a literal name.
_SURFACE_REF_PREFIXES = ('vol', 'geo', 'xyz', 'vel', 'rgba', 'mesh', 'o', 's')
_STATE_VALUES = frozenset([
    'time', 'frame', 'mouse', 'resolution', 'seed', 'a', 'u1', 'u2', 'u3', 'u4',
    's1', 's2', 'b1', 'b2', 'a1', 'a2', 'deltaTime',
])
_AUTOMATION_FIELDS = {
    K.Oscillator: ('oscType', 'min', 'max', 'speed', 'offset', 'seed'),
    K.Midi: ('channel', 'mode', 'min', 'max', 'sensitivity', 'name', 'id', 'cc', 'nrpn', 'zone', 'members'),
    K.Audio: ('band', 'min', 'max', 'channel', 'name', 'id'),
}
# Enum slots of the automation descriptors whose bare identifier is resolved
# against the standard enum of that head ahead of `symbols` (reference/02
# §2.5, §6.11-6.13). Every other field is an ordinary numeric/string control
# and keeps ordinary let substitution.
_AUTOMATION_ENUM_FIELDS = {
    K.Oscillator: {'oscType': 'oscKind'},
    K.Midi: {'mode': 'midiMode', 'zone': 'midiZone'},
    K.Audio: {'band': 'audioBand'},
}
_MAX_AUTOMATION_DEPTH = 8
_UNDEF = object()
_ALLOWED_STRING_PARAMS = frozenset([
    'text.text', 'text.font', 'text.justify', 'text.style',
    'midi.name', 'midi.id', 'audio.name', 'audio.id',
])
_SURFACE_PASSTHROUGH_CALLS = frozenset(['read'])

from . import diagnostics as _diag  # noqa: E402


def _call_name(call):
    """`call.name`, or the string `'undefined'` when the node has no name.

    `osc`, `audio` and `midi` are overloaded: `osc(oscKind.tri)` and
    `audio(band: vol)` parse to `Oscillator`/`Audio`/`Midi` descriptor nodes,
    not to `Call` nodes (reference/01 §4.2), so they carry no `name` key. The
    reference reads `call.name` on those nodes too, which yields the JS value
    `undefined`; template-literal concatenation then spells it `"undefined"`,
    so a descriptor in chain position reports `S001` "Unknown effect:
    'undefined'" instead of crashing (reference/02 §5.2 step 3-4).
    """
    name = call.get('name')
    return 'undefined' if name is None else name


def _decode_json_string_literal_content(raw):
    try:
        return json.loads('"' + raw + '"')
    except (TypeError, ValueError):
        escapes = {
            "'": "'", '"': '"', '\\': '\\', 'n': '\n', 'r': '\r',
            't': '\t', 'b': '\b', 'f': '\f', 'v': '\v', '0': '\0',
        }
        decoded = []
        index = 0
        while index < len(raw):
            if raw[index] != '\\' or index + 1 >= len(raw):
                decoded.append(raw[index])
                index += 1
                continue
            index += 1
            next_char = raw[index]
            decoded.append(escapes.get(next_char, '\\' + next_char))
            index += 1
        return ''.join(decoded)


def _calls_have_random(node):
    """Whether an effect call or chain contains a random call in its arguments."""
    if not isinstance(node, dict):
        return False
    t = node.get('type')
    if t == K.Chain:
        return any(_calls_have_random(entry) for entry in (node.get('chain') or []))
    if t == K.Call:
        items = list(node.get('args') or [])
        kw = node.get('kwargs')
        if isinstance(kw, dict):
            items.extend(kw.values())
        return any(randomize.contains_random(arg) or _calls_have_random(arg) for arg in items)
    return False


def validate(ast, registry, *, source_registry=None):
    return _Validator(registry, source_registry)._run(ast)


class _Validator:
    def __init__(self, reg, source_registry=None):
        self._reg = reg
        self._source_registry = source_registry
        self._diagnostics = []
        self._symbols = {}
        self._search_order = None
        self._temp_index = 0
        self._reported_automation_cycles = set()
        # Identifier nodes that already have their S003 for a read before the
        # let (reference keeps a WeakSet; node identity via id() is stable
        # because the AST outlives this run).
        self._reads_before_let = set()
        # Statement-order declaration state (reference/02 §3).
        self._top_level_vars = []
        self._next_var = 0
        self._pending_lets = set()
        # 2.x shaders pragma edition and element identity (`_id:`) tracking.
        self._is_legacy_1x = False
        self._element_id_records = {}
        self._let_id_uses = set()
        self._let_id_origins = 0
        self._occurrences = {}
        self._authored_ids = set()
        self._claimed_ids = set()
        self._given_names = set()
        self._let_names = {}
        self._reported_let_names = set()
        self._let_declarations = {}
        self._key_scope = []
        self._value_scope = None
        self._draws = False
        self._parts = {}
        self._part_stack = []
        self._use_path = []
        self._part_scope = ''
        self._statement_index = 0
        # Identities (id()) of stored let values whose call is being expanded
        # right now. A saved texture that reaches itself again is a cycle: the
        # effect-call guard refuses it at the call site instead of recursing.
        self._active_saved = []

    def _run(self, ast):
        render = ast['render']['name'] if ast.get('render') else None
        self._program_seed = ast['seed']['value'] if 'seed' in ast else None
        self._draws = 'seed' in ast
        shaders_meta = ast.get('shaders')
        shaders_value = (shaders_meta.get('value') if isinstance(shaders_meta, dict)
                         else (shaders_meta if isinstance(shaders_meta, str) else None))
        self._is_legacy_1x = (isinstance(shaders_value, str)
                              and _LEGACY_1X_SHADERS_RE.match(shaders_value) is not None)
        ns_meta = ast.get('namespace')
        self._search_order = ns_meta.get('searchOrder') if ns_meta else None
        if not self._search_order:
            raise Exception("Missing required 'search' directive. Every program must start with "
                            "'search <namespace>, ...' to specify namespace search order.")

        self._register_parts(ast.get('parts', []))
        self._collect_ids(ast)
        plans = []
        # Statements compile in order. Each one sees the lets written before
        # it, and the latest assignment of a name wins. Lets that come after
        # the last statement are still declared, so their own checks run.
        self._top_level_vars = ast.get('vars') or []
        self._next_var = 0
        self._pending_lets = set()
        statements = ast.get('plans') or []
        for index in range(len(statements)):
            self._statement_index = index
            self._declare_vars_before(index)
            p = self._compile_stmt(statements[index])
            if p is not None:
                plans.append(p)
        self._declare_vars_before(float('inf'))
        self._settle_element_ids(plans)

        result = {
            'plans': plans,
            'diagnostics': self._diagnostics,
            'render': render,
            'searchNamespaces': list(self._search_order),
        }
        for name in ('migration', 'seed', 'gamut'):
            if name in ast:
                result[name] = ast[name]['value']
        if shaders_value is not None:
            result['shaders'] = shaders_value
        if ast.get('parts'):
            result['parts'] = ast['parts']
        if self._draws:
            result['draws'] = True
        return result

    def _collect_ids(self, node):
        if isinstance(node, list):
            for item in node:
                self._collect_ids(item)
        elif isinstance(node, dict):
            if node.get('type') == K.PartDecl:
                return
            identifier = node.get('_id')
            if (isinstance(identifier, dict) and identifier.get('type') == K.String
                    and _ELEMENT_ID_RE.fullmatch(identifier.get('value') or '')):
                self._authored_ids.add(identifier['value'])
            for value in node.values():
                self._collect_ids(value)

    def _occurrence(self, name):
        count = self._occurrences.get(name, 0) + 1
        self._occurrences[name] = count
        return f'{name}_{count}'

    def _element_key(self, occurrence, call, original):
        node = (call.get('kwargs') or {}).get('_id')
        if (isinstance(node, dict) and node.get('type') == K.String and '_varRef' not in node
                and _ELEMENT_ID_RE.fullmatch(node.get('value') or '')
                and node['value'] not in self._claimed_ids):
            self._claimed_ids.add(node['value'])
            return node['value']
        key = occurrence
        while key in self._authored_ids or key in self._given_names:
            key += "'"
        self._given_names.add(key)
        if key != occurrence:
            self._push_diag('S014', original, f"'{occurrence}' is another element's _id:, so this element draws as '{key}'")
        return key

    def _let_key_name(self, call, id_node, at):
        own = call.get('_letName') or call.get('_letOccurrence')
        if (not isinstance(id_node, dict)
                or id_node.get('type') != K.String
                or '_varRef' in id_node
                or not _ELEMENT_ID_RE.fullmatch(id_node.get('value') or '')
                or id_node.get('_letIdOrigin') is not None):
            return own
        id_val = id_node['value']
        if id_val in self._claimed_ids:
            return own
        self._claimed_ids.add(id_val)
        names = self._let_names.get(draws.join_key(call.get('_letScope'), call.get('_letKey'))) or set()
        name = id_val
        while name in names:
            name += "'"
        if name != id_val:
            self._report_let_name(
                at,
                name,
                f"'{id_val}' is the let's own name for an element, so this element draws as '{name}'",
            )
        return name

    def _op_name_of(self, call):
        ns = call.get('namespace')
        search_order = ns['searchOrder'] if (ns is not None and ns.get('searchOrder')) else self._search_order
        candidates = []
        name = _call_name(call)
        if ns is not None and ns.get('resolved') is not None:
            candidates.append(ns['resolved'] + '.' + name)
        for nsx in (search_order or []):
            candidates.append(nsx + '.' + name)
        for cand in candidates:
            if self._reg.get_op(cand) is not None:
                return cand
        return None

    def _is_effect_value(self, value):
        if not isinstance(value, dict) or value.get('type') not in (K.Chain, K.Call):
            return False
        if self._call_to_surface(value) is not None:
            return False
        head = (value.get('chain') or [None])[0] if value.get('type') == K.Chain else value
        return bool(isinstance(head, dict) and head.get('type') == K.Call and head.get('name'))

    def _resolve_param_aliases(self, op_name, spec, kw):
        # An isolated edition can predate an input rename. Use the
        # source definition's aliases without changing either registry.
        source = self._source_registry
        if source is not None and source is not self._reg:
            effect = source.get_effect(op_name)
            aliases = (effect.raw.get('paramAliases') or {}) if effect else {}
            names = {arg.name for arg in spec.args}
            for old, current in aliases.items():
                if current in kw and old in names and current not in names:
                    kw[old] = kw.pop(current)
        return self._reg.resolve_param_aliases(op_name, kw)

    def _effect_values_of(self, call):
        op_name = self._op_name_of(call)
        spec = self._reg.get_op(op_name) if op_name else None
        if spec is None:
            return []
        kw = dict(call['kwargs']) if isinstance(call.get('kwargs'), dict) else None
        if kw:
            self._resolve_param_aliases(op_name, spec, kw)
        values = []
        pos_args = call.get('args') or []
        for idx, d in enumerate(spec.args):
            if d.type != 'surface':
                continue
            if kw is not None and d.name in kw:
                node = kw[d.name]
            elif idx < len(pos_args):
                node = pos_args[idx]
            else:
                node = None
            if self._is_effect_value(node):
                values.append(node)
        return values

    @staticmethod
    def _chain_calls(node):
        items = (node.get('chain') or []) if node.get('type') == K.Chain else [node]
        return [c for c in items if isinstance(c, dict) and c.get('type') == K.Call and c.get('name')]

    def _mark_let_elements(self, node, let_key, let_scope=''):
        own = []
        for c in self._chain_calls(node):
            if '_letKey' not in c:
                c['_letKey'] = let_key
                c['_letScope'] = let_scope
                c['_letBody'] = self._part_scope
                c['_letOccurrence'] = self._occurrence(c['name'])
                own.append(c)
            elif c.get('_letCallName'):
                c['_letKey'] = let_key
                c['_letScope'] = let_scope
                c['_letBody'] = self._part_scope
                c.pop('_letName', None)
                own.append(c)
            for value in self._effect_values_of(c):
                self._mark_let_value(value)
        self._name_let_elements(own, let_key, let_scope)

    def _name_let_elements(self, own, let_key, let_scope=''):
        names = set()
        for c in own:
            id_node = (c.get('kwargs') or {}).get('_id')
            if (isinstance(id_node, dict) and id_node.get('type') == K.String
                    and '_varRef' not in id_node
                    and _ELEMENT_ID_RE.fullmatch(id_node.get('value') or '')
                    and id_node['value'] not in names):
                c['_letName'] = id_node['value']
                names.add(id_node['value'])
        for c in own:
            if '_letName' in c:
                continue
            occ = c['_letOccurrence']
            name = occ
            while name in names:
                name += "'"
            if name != occ:
                self._report_let_name(
                    c,
                    name,
                    f"'{occ}' is another element's _id: in this let, so this element draws as '{name}'",
                )
            c['_letName'] = name
            names.add(name)
        self._let_names[draws.join_key(let_scope, let_key)] = names

    def _report_let_name(self, at, name, message):
        loc = at.get('loc') if isinstance(at, dict) else None
        if isinstance(loc, dict):
            col = loc.get('column') if loc.get('column') is not None else loc.get('col')
            report = (loc.get('line'), col, name)
            if report in self._reported_let_names:
                return
            self._reported_let_names.add(report)
        self._push_diag('S014', at, message)

    def _mark_let_value(self, node):
        for c in self._chain_calls(node):
            if not c.get('_letCounted') and '_letKey' not in c:
                c['_letCounted'] = True
                self._occurrence(c['name'])
            for value in self._effect_values_of(c):
                self._mark_let_value(value)

    def _mark_let_ids(self, node):
        if isinstance(node, list):
            for item in node:
                self._mark_let_ids(item)
            return
        if not isinstance(node, dict):
            return
        for holder in (node, node.get('kwargs')):
            if isinstance(holder, dict):
                id_node = holder.get('_id')
                if isinstance(id_node, dict) and id_node.get('_letIdOrigin') is None:
                    self._let_id_origins += 1
                    id_node['_letIdOrigin'] = self._let_id_origins
        for value in node.values():
            self._mark_let_ids(value)

    def _let_key_of(self, name, kind):
        key = ('/'.join(self._key_scope), name, kind)
        count = self._let_declarations.get(key, 0) + 1
        self._let_declarations[key] = count
        return f'let:{name}' + (f'#{count}' if count > 1 else '')

    def _scope_seed(self):
        return self._program_seed if self._program_seed is not None else 0

    def _register_parts(self, parts):
        for decl in parts:
            name = decl['name']
            if name in self._parts:
                self._push_diag('S012', decl, f"part '{name}' is declared twice")
            else:
                self._parts[name] = decl
            for item in decl['body']:
                if item.get('type') == K.VarAssign and item['name'].startswith('_'):
                    self._push_diag('S012', decl, f"part '{name}': a let name may not start with '_': '{item['name']}'")

    def _resolve_part(self, use, key):
        def lookup(ident):
            name = ident['name']
            decl = self._parts.get(name)
            if decl is None:
                names = ', '.join(self._parts) or 'none'
                self._push_diag('S012', use, f"No part named '{name}'. Parts: {names}")
                return None
            if getattr(decl, 'plan_index', 0) > self._statement_index:
                self._push_diag('S012', use, f"part '{name}' is used before it is declared")
                return None
            lets = {item['name'] for item in decl['body'] if item.get('type') == K.VarAssign}
            for arg in use.get('kwargs', {}):
                if not arg.startswith('_') and arg not in lets:
                    self._push_diag('S012', use, f"part '{name}' has no let '{arg}'")
            return decl

        target = use['target']
        if target.get('type') == K.Random:
            if target['fn'] != 'pick':
                self._push_diag('S012', use, 'use() takes a part name, or pick() of part names')
                return None
            for arg in target['args']:
                if arg.get('type') != K.Ident:
                    self._push_diag('S012', use, 'use(pick(...)) takes part names')
                    return None
                lookup(arg)
            target = self._resolve_random_at(target, draws.join_key(key, 'part'), self._scope_seed())
            if target is None:
                return None
        if target.get('type') != K.Ident:
            self._push_diag('S012', use, 'use() takes a part name, or pick() of part names')
            return None
        decl = lookup(target)
        if decl and decl['name'] in self._part_stack:
            path = ' -> '.join(self._part_stack + [decl['name']])
            self._push_diag('S012', use, f'part nesting is circular: {path}')
            return None
        return decl

    def _declare_part_var(self, item, overrides):
        # An override replaces the value, not validation of the original let.
        name = item['name']
        self._declare_var(item)
        if name not in overrides:
            return
        value = _json_clone(overrides[name])
        if value.get('type') in (K.Call, K.Chain):
            previous = self._symbols.get(name) or {}
            head = self._first_chain_call(previous) or {}
            key = head.get('_letKey') or self._let_key_of(name, 'effect')
            scope = '/'.join(self._key_scope)
            counts = {}
            own = []
            for c in self._chain_calls(value):
                if '_letKey' in c:
                    continue
                op = c['name']
                counts[op] = counts.get(op, 0) + 1
                c.update(_letKey=key, _letScope=scope, _letBody=self._part_scope,
                         _letOccurrence=f'{op}_{counts[op]}')
                own.append(c)
            self._mark_let_ids(value)
            self._name_let_elements(own, key, scope)
        self._symbols[name] = value

    def _expand_use(self, use, chain=None, current=None, allow_starterless=False, write_name=None):
        kwargs = use.get('kwargs', {})
        id_node = kwargs.get('_id')
        if id_node is not None and (id_node.get('type') != K.String
                                    or not _ELEMENT_ID_RE.fullmatch(id_node.get('value') or '')):
            self._push_diag('S001', id_node if id_node.get('loc') else use,
                            "_id: takes a string literal of letters, digits and '_' that starts with a letter")
        name = self._element_key(self._occurrence('use'), use, use)
        key = 'use@' + name
        decl = self._resolve_part(use, key)
        body = []
        if decl is None:
            return body if chain is None else current

        # Draw arguments in the caller's scope before entering the part.
        own_seed = self._element_seed(kwargs.get('_seed'), use, use)
        overrides = {}
        for arg, value in kwargs.items():
            if arg.startswith('_'):
                continue
            resolved = self._substitute(_json_clone(value))
            if randomize.contains_random(resolved):
                resolved = self._resolve_random_at(resolved, draws.join_key(key, 'arg:' + arg), self._scope_seed())
            if resolved is not None:
                overrides[arg] = resolved

        saved = (self._symbols, self._key_scope, self._program_seed, self._value_scope,
                 self._occurrences, self._let_declarations, self._part_scope,
                 self._authored_ids, self._claimed_ids, self._given_names)
        self._symbols = self._symbols.copy()
        if own_seed is not None:
            self._key_scope = ['part:' + decl['name']]
            self._program_seed = own_seed
            self._value_scope = None
        else:
            self._key_scope = self._key_scope + [key]
        self._part_scope = '/'.join(self._key_scope)
        self._occurrences = {}
        self._let_declarations = {}
        self._authored_ids, self._claimed_ids, self._given_names = set(), set(), set()
        self._collect_ids(decl['body'])
        self._use_path.append((name, id_node is not None))
        self._part_stack.append(decl['name'])
        try:
            for item in decl['body']:
                if item.get('type') == K.VarAssign:
                    self._declare_part_var(item, overrides)
                elif chain is None:
                    if item.get('type') in (K.MaybeStmt, K.IfStmt) or item.get('write') or item.get('write3d'):
                        plan = self._compile_stmt(item)
                        if plan is not None:
                            body.append(plan)
                    else:
                        self._push_diag('S005', use, f"part '{decl['name']}' continues a chain; use it in a chain")
                elif 'chain' in item and not item.get('write') and not item.get('write3d'):
                    current = self._process_chain(chain, item['chain'], current, allow_starterless, write_name)
                else:
                    self._push_diag('S005', use,
                                    f"part '{decl['name']}' holds whole chains; use it as a statement, not in a chain")
        finally:
            self._part_stack.pop()
            self._use_path.pop()
            (self._symbols, self._key_scope, self._program_seed, self._value_scope,
             self._occurrences, self._let_declarations, self._part_scope,
             self._authored_ids, self._claimed_ids, self._given_names) = saved
        return body if chain is None else current

    def _element_seed(self, node, original, invalid_at):
        if node is None:
            return None
        if randomize.contains_random(node):
            self._push_diag('S013', original, 'A random call cannot set _seed: it must be a literal')
            return None
        value = node.get('value')
        if (node.get('type') != K.Number or isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or not 0 <= value <= 0xffffffff or int(value) != value):
            self._push_diag('S012', invalid_at, '_seed must be a whole number from 0 to 4294967295')
            return None
        return int(value)

    def _maybe_decision(self, node, maybe_key):
        p = self._substitute(_json_clone(node['probability']))
        if p is not None and randomize.contains_random(p):
            p = self._resolve_random_at(p, draws.join_key(maybe_key, 'p'), self._scope_seed())
        if (p is None or p.get('type') != K.Number
                or isinstance(p.get('value'), bool)
                or not isinstance(p.get('value'), (int, float))
                or not (0 <= p['value'] <= 1)):
            if p is not None:
                self._push_diag('S012', node, 'maybe(p): the probability must be a number between 0 and 1')
            return False
        self._draws = True
        return draws.chance_from(
            draws.draw_u32(self._scope_seed(), draws.join_key(*self._key_scope, maybe_key, 'decide')),
            p['value'],
            'maybe(p)',
        )

    def _choices_for(self, effect, param):
        candidates = []
        if isinstance(effect, dict) and effect.get('type') == K.Member and len(effect.get('path') or []) == 2:
            candidates = [f"{effect['path'][0]}.{effect['path'][1]}"]
            effect_name = '.'.join(effect['path'])
        elif isinstance(effect, dict) and effect.get('type') == K.Ident:
            effect_name = effect['name']
            candidates = [
                f'{ns}.{effect_name}'
                for ns in (self._search_order or [])
                if self._reg.get_op(f'{ns}.{effect_name}') is not None
            ]
            if len(candidates) > 1:
                raise randomize.RandomCallError(
                    effect,
                    f"choices(): effect name '{effect_name}' is ambiguous: {', '.join(candidates)}",
                )
        else:
            raise randomize.RandomCallError(effect, 'choices() requires an effect name')
        spec = self._reg.get_op(candidates[0]) if candidates else None
        if spec is None:
            raise randomize.RandomCallError(effect, f"choices(): unknown effect '{effect_name}'")
        if not isinstance(param, dict) or param.get('type') != K.Ident:
            raise randomize.RandomCallError(param, 'choices() requires a parameter name')
        param_name = param['name']
        param_def = next((d for d in spec.args if d.name == param_name), None)
        if param_def is None:
            raise randomize.RandomCallError(
                param,
                f"choices(): effect '{effect_name}' has no parameter named '{param_name}'",
            )
        names = [k for k in (param_def.choices or {}) if not k.endswith(':')]
        if not names:
            raise randomize.RandomCallError(
                param,
                f"choices(): parameter '{param_name}' of '{effect_name}' has no choices",
            )
        return names

    def _resolve_random_at(self, node, key, seed, non_finite_code=None, absolute=False):
        self._draws = True
        ctx = {
            'seed': seed,
            'key': key if absolute else draws.join_key(*self._key_scope, key),
            'is_shadowed': lambda name: name in self._symbols,
            'choices_for': self._choices_for,
        }
        try:
            return randomize.resolve_random(node, ctx)
        except randomize.RandomCallError as err:
            code = non_finite_code if (non_finite_code and err.non_finite) else err.code
            self._push_diag(code, err.node if err.node is not None else node, str(err))
            return None

    def _record_element_id(self, id_node, element, args):
        if id_node is None:
            return
        at = id_node if (isinstance(id_node, dict) and isinstance(id_node.get('loc'), dict)) else element
        if (not isinstance(id_node, dict)
                or id_node.get('type') != K.String
                or id_node.get('_varRef') is not None
                or not isinstance(id_node.get('value'), str)
                or _ELEMENT_ID_RE.fullmatch(id_node['value']) is None):
            self._push_diag("S001", at, "_id: takes a string literal of letters, digits and '_' that starts with a letter")
            return
        id_val = id_node['value']
        args['_id'] = id_val
        origin = id_node.get('_letIdOrigin')
        if origin is not None:
            if origin in self._let_id_uses:
                self._push_diag("S011", at, '_id: "%s" is in a \'let\' value used more than once, so its uses would share one id' % id_val)
                return
            self._let_id_uses.add(origin)
        # Keep a reference to `args` so a dropped untaken maybe body cannot
        # free its dict and have Python reuse the address for a later step.
        scope = '/'.join(name for name, _ in self._use_path)
        self._element_id_records[id(args)] = {'id': id_val, 'at': at, 'args': args, 'scope': scope}

    def _reject_value_id(self, node):
        if isinstance(node, dict) and node.get('_id') is not None:
            id_node = node['_id']
            at = id_node if (isinstance(id_node, dict) and isinstance(id_node.get('loc'), dict)) else node
            self._push_diag("S001", at, "_id: names a chain element, and a 'read()' or 'read3d()' passed as a value is not one")

    def _settle_element_ids(self, plans):
        steps = []

        def visit(node):
            if isinstance(node, list):
                for item in node:
                    visit(item)
                return
            if not isinstance(node, dict):
                return
            if isinstance(node.get('chain'), list):
                for step in node['chain']:
                    if isinstance(step, dict) and id(step.get('args')) in self._element_id_records:
                        steps.append(step)
            for key in ('then', 'elif', 'else', 'body'):
                if key in node:
                    visit(node[key])

        visit(plans)
        by_id = {}
        for step in steps:
            rec = dict(self._element_id_records[id(step['args'])])
            rec['step'] = step
            if rec['scope']:
                step['idScope'] = rec['scope']
            by_id.setdefault((rec['scope'], rec['id']), []).append(rec)
        for (_, id_val), records in by_id.items():
            records.sort(key=lambda r: r['step']['temp'])
            for rec in records[1:]:
                rec['step']['idDuplicate'] = True
                self._push_diag("S010", rec['at'],
                                'Duplicate _id: "%s": another element, compiled before this one, keeps it' % id_val)

    # --- diagnostics ----------------------------------------------------

    def _push_diag(self, code, node, message=None):
        if node is not None and isinstance(node, dict) and id(node) in self._reads_before_let:
            return
        if message is None:
            message = _diag.default_message(code)
        ident_name = self._extract_identifier_name(node)
        enriched = message
        if ident_name is not None and ident_name not in message and "'" not in message:
            enriched = message + ": '" + ident_name + "'"
        d = {'code': code, 'message': enriched, 'severity': _diag.severity(code),
             'identifier': ident_name}
        if node is not None and isinstance(node, dict) and isinstance(node.get('loc'), dict):
            loc = node['loc']
            line = loc.get('line')
            col = loc.get('column') if loc.get('column') is not None else loc.get('col')
            if line is not None:
                d['line'] = line
            if col is not None:
                d['column'] = col
            if line is not None and col is not None:
                d['location'] = {'line': line, 'column': col}
        self._diagnostics.append(d)

    @staticmethod
    def _extract_identifier_name(node):
        if node is None or not isinstance(node, dict):
            return None
        t = node.get('type')
        if t == K.Ident:
            return node['name']
        if t == K.Member:
            return ".".join(node['path'])
        if t == K.Call:
            return node['name']
        if t == K.Func and node.get('src') is not None:
            s = node['src']
            return "{" + s[:30] + ("..." if len(s) > 30 else "") + "}"
        if node.get('name'):
            return node['name']
        if 'value' not in node:
            return "[" + str(t) + "]"
        value = node['value']
        # `String(0)` is "0" and `String(false)` is "false", so a falsy value is
        # still a printable identifier; only a value that has no text at all --
        # NaN (which the JSON clone drops, H4) or "" -- takes the `[<type>]` tag.
        if value is not None and value != "" and not (isinstance(value, float) and math.isnan(value)):
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return _jsnum(value)
            return _literal_text(value)
        return "[" + str(t) + "]"

    # --- vars / symbols (reference/02 §3) -------------------------------

    def _declare_var(self, v):
        # Carried on the parser's non-enumerable `position` field, so it has to
        # be read off the original node before the clone drops it.
        value_position = getattr(v.get('expr'), 'position', None)
        cloned_expr = _json_clone(v['expr'])
        name = v['name']
        expr = self._substitute(cloned_expr, [name])
        is_effect_let = (
            expr is not None
            and (expr.get('type') == K.Chain
                 or (expr.get('type') == K.Call
                     and not (isinstance(expr.get('name'), str)
                              and expr['name'] in ('vec2', 'vec3', 'vec4'))))
        )
        if is_effect_let:
            if _calls_have_random(expr):
                self._push_diag('S013', v, f"Random calls in an effect held by a let are not supported yet: '{name}'")
            self._mark_let_elements(expr, self._let_key_of(name, 'effect'), '/'.join(self._key_scope))
        elif randomize.contains_random(expr):
            resolved = self._resolve_random_at(expr, self._let_key_of(name, 'value'), self._scope_seed())
            if resolved is None:
                return
            expr = resolved
        self._mark_let_ids(expr)
        if expr is None or (expr.get('type') == K.Ident and expr['name'] in ('null', 'undefined')):
            # Location follows the value token (the null/undefined literal),
            # matching the 2.x reference contract: node.loc is the assigned
            # expression's own position, not the 'let' keyword.
            diag_node = {'type': K.VarAssign, 'name': name}
            if isinstance(value_position, dict):
                diag_node['loc'] = {'line': value_position.get('line'),
                                    'column': value_position.get('column')}
            self._push_diag("S004", diag_node)
            return
        if (expr.get('type') == K.Ident and expr['name'] not in self._symbols
                and expr['name'] not in _STATE_VALUES
                and self._reg.get_op(expr['name']) is None
                and not self._can_resolve_op_name(expr['name'])):
            self._push_diag("S003", expr)
            return
        if expr.get('type') == K.Chain and len(expr['chain']) == 1:
            self._symbols[v['name']] = expr['chain'][0]
        elif expr.get('type') == K.Member:
            resolved = self._resolve_enum_number(expr['path'])
            if resolved is not None:
                self._symbols[v['name']] = enums.leaf(resolved)  # {type:'Number',value}
            else:
                self._symbols[v['name']] = expr
        else:
            self._symbols[v['name']] = expr

    def _declare_vars_before(self, plan_index):
        # Top-level lets are declared in statement order. `pendingLets` holds
        # the names of the lets that come after the current statement.
        while (self._next_var < len(self._top_level_vars)
               and getattr(self._top_level_vars[self._next_var], 'plan_index', 0) <= plan_index):
            self._declare_var(self._top_level_vars[self._next_var])
            self._next_var += 1
        self._pending_lets = {v['name'] for v in self._top_level_vars[self._next_var:]}

    def _report_reads_before_let(self, node):
        # A statement that reads a variable before any let assigns it gets
        # S003 "Variable used before assignment" at the identifier. Other
        # diagnostics for that identifier node are not added.
        if not self._pending_lets:
            return
        if isinstance(node, list):
            for item in node:
                self._report_reads_before_let(item)
            return
        if not isinstance(node, dict):
            return
        if (node.get('type') == K.Ident and node['name'] in self._pending_lets
                and node['name'] not in self._symbols):
            if id(node) not in self._reads_before_let:
                position = getattr(node, 'position', None)
                if position:
                    diag_node = {'type': K.Ident, 'name': node['name'],
                                 'loc': {'line': position.get('line'),
                                         'column': position.get('column')}}
                else:
                    diag_node = {'type': K.Ident, 'name': node['name']}
                self._push_diag("S003", diag_node)
                self._reads_before_let.add(id(node))
            return
        for value in node.values():
            self._report_reads_before_let(value)

    # --- enum resolution (reference/02 §2.5) ----------------------------

    def _resolve_enum_number(self, path):
        """Numeric value of a path, or None. Precedence: symbols > project > std (H3)."""
        if not path:
            return None
        head = path[0]
        if head in self._symbols:
            sym = self._symbols[head]
            if len(path) == 1:
                if sym.get('type') == K.Number:
                    return sym['value']
                if sym.get('type') == K.Boolean:
                    return 1 if sym['value'] else 0
                return None
            return None
        node = enums.try_get_head(head)
        if node is None:
            return None
        for i in range(1, len(path)):
            if node is None or enums.is_leaf(node):
                return None
            node = node.get(path[i])
            if node is None:
                return None
        return node['value'] if (node is not None and enums.is_leaf(node)) else None

    def _can_resolve_op_name(self, name):
        for ns in self._search_order:
            if self._reg.get_op(ns + "." + name) is not None:
                return True
        return False

    # --- substitute (reference/02 §2.10) --------------------------------

    def _substitute(self, node, resolving=None):
        if resolving is None:
            resolving = []
        if node is None:
            return None
        t = node.get('type')
        if t == K.Ident and node['name'] in resolving:
            cycle_start = resolving.index(node['name'])
            cycle = resolving[cycle_start:] + [node['name']]
            cycle_key = ' -> '.join(cycle)
            if cycle_key not in self._reported_automation_cycles:
                self._reported_automation_cycles.add(cycle_key)
                self._push_diag('S001', node, 'Automation cycle detected: ' + cycle_key)
            return {'type': K.Number, 'value': 0, '_automationInvalid': True}
        if t == K.Ident and node['name'] in self._symbols:
            clone = _json_clone(self._symbols[node['name']])
            # `_letCallName` is the engine's nonenumerable marker for a call
            # site that merged into a stored call. A copy of the let is not a
            # call site: keeping it would make _mark_let_elements re-key the
            # copied element (and its inline arguments) as new draws.
            for call in self._chain_calls(clone):
                call.pop('_letCallName', None)
            result = self._substitute(clone, resolving + [node['name']])
            if result is not None:
                self._set_var_ref(result, node['name'])
            return result
        if t == K.Random:
            mapped = dict(node)
            mapped['args'] = [self._substitute(a, resolving) for a in (node.get('args') or [])]
            if node.get('kwargs') is not None:
                mapped['kwargs'] = {
                    k: self._substitute(val, resolving) for k, val in node['kwargs'].items()
                }
            return mapped
        if t == K.Binary:
            mapped = dict(node)
            mapped['left'] = self._substitute(node.get('left'), resolving)
            mapped['right'] = self._substitute(node.get('right'), resolving)
            return mapped
        if t == K.Unary:
            mapped = dict(node)
            mapped['arg'] = self._substitute(node.get('arg'), resolving)
            return mapped
        if t in _AUTOMATION_FIELDS:
            mapped = dict(node)
            enum_fields = _AUTOMATION_ENUM_FIELDS.get(t, {})
            for field_name in _AUTOMATION_FIELDS[t]:
                if field_name in node:
                    field = node[field_name]
                    enum_head = enum_fields.get(field_name)
                    if enum_head is not None and self._is_bare_std_enum_member(field, enum_head):
                        # An enum slot resolves a std member name ahead of the
                        # symbol table (1936d7e3), so keep the bare Ident
                        # intact for _compile_automation_descriptor -- the same
                        # path a qualified `oscKind.tri` already takes.
                        mapped[field_name] = field
                    else:
                        mapped[field_name] = self._substitute(field, resolving)
            return mapped
        if t == K.Chain:
            new_chain = []
            for e in node['chain']:
                if e.get('type') == K.Call:
                    new_chain.append(self._substitute(e, resolving))
                else:
                    new_chain.append(e)
            return {'type': K.Chain, 'chain': new_chain}
        if t == K.Call:
            mapped = dict(node)
            choice_marks = self._choice_marks(node)
            mapped['args'] = [
                (a if idx in choice_marks else self._substitute(a, resolving))
                for idx, a in enumerate(node['args'])
            ]
            if node.get('kwargs') is not None:
                mapped['kwargs'] = {
                    k: (val if k in choice_marks else self._substitute(val, resolving))
                    for k, val in node['kwargs'].items()
                }
            if resolving:
                mapped['_heldByLet'] = True
            return self._resolve_call(mapped)
        return node

    def _lookup_op_spec(self, call):
        name = (call or {}).get('name')
        if not isinstance(name, str):
            return None
        ns = call.get('namespace')
        search_order = ns['searchOrder'] if (ns is not None and ns.get('searchOrder')) else self._search_order
        candidates = []
        if ns is not None and ns.get('resolved') is not None:
            candidates.append(ns['resolved'] + "." + name)
        for nsx in search_order or []:
            candidates.append(nsx + "." + name)
        for cand in candidates:
            spec = self._reg.get_op(cand)
            if spec is not None:
                return spec
        return None

    def _choice_marks(self, call):
        """Argument slots of `call` whose bare identifier names a param choice.

        The engine resolves a name like `repeat` against the parameter's own
        `choices` before any same-named `let` is inlined, so a choice name is
        never substituted. Marks map kwarg names to themselves and positional
        slots to their index in `call['args']`. Only names present in the
        registry's choice map for that parameter are held back; everything else
        substitutes as usual.
        """
        # Look the call up by the name it was written with, not by what a let
        # resolves it to: the engine only marks a call written with the
        # effect's own name, so `let q = scroll(0.5)` then `q(wrap: repeat)`
        # reads the let, not scroll's `repeat` choice.
        spec = self._lookup_op_spec(call)
        if spec is None:
            return {}
        # Bind argument slots exactly as _resolve_args does: a keyword fills its
        # own parameter, a mixed call hands positionals to the next parameter no
        # keyword filled, and a single-kind call keeps the parameter index.
        positional = call.get('args') or []
        kw = call.get('kwargs')
        mixed = bool(call.get('_mixedArgs')) and kw is not None
        marks = {}
        cursor = 0
        for i, d in enumerate(spec.args):
            if kw is not None and d.name in kw:
                slot, arg = d.name, kw[d.name]
            elif mixed:
                if cursor >= len(positional):
                    continue
                slot, arg = cursor, positional[cursor]
                cursor += 1
            elif i < len(positional):
                slot, arg = i, positional[i]
            else:
                continue
            # The positional key is the slot the cursor reached, which is not
            # the parameter index in a mixed call once a keyword has skipped
            # ahead; the two only coincide for single-kind calls.
            if d.choices and isinstance(arg, dict) and arg.get('type') == K.Ident \
                    and arg.get('name') in d.choices:
                marks[slot] = arg['name']
        return marks

    @staticmethod
    def _set_var_ref(n, name):
        if n.get('type') in (K.Number, K.String, K.Ident, K.Member, K.Oscillator, K.Midi, K.Audio):
            n['_varRef'] = name

    def _resolve_call(self, call):
        name = _call_name(call)
        if name in self._symbols:
            val = self._symbols[name]
            vt = val.get('type')
            if vt == K.Ident:
                out = {'type': K.Call, 'name': val['name'], 'args': call['args']}
                if call.get('kwargs') is not None:
                    out['kwargs'] = call['kwargs']
                # The alias stands for this effect but its own call was written
                # with the effect's name, so its arguments bind by the mixed
                # rule the effect itself uses; the alias call site keeps it.
                if val.get('_mixedArgs') or call.get('_mixedArgs'):
                    out['_mixedArgs'] = True
                if call.get('namespace') is not None:
                    out['namespace'] = call['namespace']
                if call.get('_heldByLet'):
                    out['_heldByLet'] = True
                # When the replacement let names an effect (`let a = noise`),
                # the call site's held marks still describe where this element
                # was written: keep its occurrence, let key/scope and label, so
                # the element draws at its call site rather than as a fresh one.
                for mark in ('_letOccurrence', '_letKey', '_letScope', '_letBody',
                             '_letName', '_letCounted'):
                    if mark in call:
                        out[mark] = call[mark]
                if call.get('loc') is not None:
                    out['loc'] = call['loc']
                return out
            if vt == K.Call:
                merged_args = list(val.get('args') or [])
                if call.get('args'):
                    merged_args.extend(call['args'])  # APPEND (H5)
                merged_kw = None
                if val.get('kwargs') is not None:
                    merged_kw = dict(val['kwargs'])
                if call.get('kwargs') is not None:
                    if merged_kw is None:
                        merged_kw = {}
                    merged_kw.update(call['kwargs'])  # call-site wins
                merged = {'type': K.Call, 'name': val['name'], 'args': merged_args}
                # Merged positionals bind by index unless one of the two parts
                # was written mixed; then the counter rule applies (engine
                # positionalsByIndex vs bindArguments).
                if val.get('_mixedArgs') or call.get('_mixedArgs'):
                    merged['_mixedArgs'] = True
                for mark in ('_letOccurrence', '_letKey', '_letScope', '_letBody', '_letName', '_letCounted'):
                    if mark in val:
                        merged[mark] = val[mark]
                merged['_heldByLet'] = True
                merged['_letCallName'] = name
                loc = call.get('loc') if call.get('loc') is not None else val.get('loc')
                if loc is not None:
                    merged['loc'] = loc
                if merged_kw is not None:
                    merged['kwargs'] = merged_kw
                nsv = call.get('namespace') or val.get('namespace')
                if nsv is not None:
                    merged['namespace'] = nsv
                return merged
        return call

    # --- starter helpers (reference/02 §2.9) ----------------------------

    @staticmethod
    def _first_chain_call(node):
        if node.get('type') == K.Call:
            return node
        if node.get('type') == K.Chain and node['chain'] and node['chain'][0].get('type') == K.Call:
            return node['chain'][0]
        return None

    def _is_starter_chain(self, node):
        if node.get('type') != K.Chain:
            return False
        info = self._get_starter_info(node)
        return info is not None and info[1] == 0

    def _get_starter_info(self, node):
        """(call, index) of the first starter op in the chain, or None."""
        t = node.get('type')
        if t == K.Call:
            name = node['name']
            ns = node.get('namespace')
            if ns is not None and ns.get('resolved') is not None:
                name = ns['resolved'] + "." + node['name']
            return (node, 0) if self._reg.is_starter_op(name) else None
        if t == K.Chain:
            for i, entry in enumerate(node['chain']):
                if entry.get('type') == K.Call:
                    name = entry['name']
                    ns = entry.get('namespace')
                    if ns is not None and ns.get('resolved') is not None:
                        name = ns['resolved'] + "." + entry['name']
                    if self._reg.is_starter_op(name):
                        return (entry, i)
        return None

    # --- statement compilation (reference/02 §4) ------------------------

    def _compile_block(self, body):
        result = []
        shadowed = {}
        for s in (body or []):
            if s.get('type') == K.VarAssign:
                name = s['name']
                if name not in shadowed:
                    shadowed[name] = (name in self._symbols, self._symbols.get(name))
                self._declare_var(s)
                result.append(s)
                continue
            compiled = self._compile_stmt(s)
            if compiled is not None:
                result.append(compiled)
        for name, (had_symbol, prev_symbol) in shadowed.items():
            if had_symbol:
                self._symbols[name] = prev_symbol
            else:
                self._symbols.pop(name, None)
        return result

    def _compile_stmt(self, stmt):
        t = stmt.get('type')
        if t == K.MaybeStmt:
            maybe_key = self._occurrence('maybe')
            taken = self._maybe_decision(stmt, maybe_key)
            saved_temp = self._temp_index
            self._key_scope.append(maybe_key)
            try:
                body = self._compile_block(stmt.get('body'))
            finally:
                self._key_scope.pop()
            if not taken:
                self._temp_index = saved_temp
            return {'type': 'Branch', 'cond': bool(taken), 'then': body if taken else [],
                    'elif': [], 'else': []}
        if t == K.IfStmt:
            raise UnsupportedDsl("if/elif/else branches are not implemented in the first-cut DSL "
                                 "frontend (reference/02 §4.1).")
        if t in (K.Break, K.Continue, K.Return):
            raise UnsupportedDsl("break/continue/return are not implemented in the first-cut DSL "
                                 "frontend (reference/02 §4).")
        if t is None and 'chain' in stmt:  # chain-statement wrapper (no `type`)
            if (len(stmt['chain']) == 1 and stmt['chain'][0].get('type') == K.Use
                    and not stmt.get('write') and not stmt.get('write3d')):
                body = self._expand_use(stmt['chain'][0])
                return {'type': 'Branch', 'cond': True, 'then': body, 'elif': [], 'else': []}
            return self._compile_chain_statement(stmt)
        return None

    def _compile_chain_statement(self, stmt):
        chain = []
        self._report_reads_before_let(stmt['chain'])
        chain_node = {'type': K.Chain, 'chain': stmt['chain']}
        has_write = stmt.get('write') is not None or stmt.get('write3d') is not None

        if not has_write and self._is_starter_chain(chain_node):
            self._push_diag("S006", stmt['chain'][0] if stmt['chain'] else stmt)
        if not has_write:
            self._push_diag("S001", stmt['chain'][0] if stmt['chain'] else stmt,
                            "Chain must have explicit write() or write3d() target")
            return None

        write3d_tex3d = None
        write3d_geo = None
        if stmt.get('write3d') is not None:
            write3d_tex3d = {'kind': 'vol', 'name': self._surface_name(stmt['write3d']['tex3d'])}
            write3d_geo = {'kind': 'geo', 'name': self._surface_name(stmt['write3d']['geo'])}

        w = stmt.get('write')
        write_name = w['name'] if w is not None else None

        final_index = self._process_chain(chain, stmt['chain'], None, False, write_name)

        write_surf = None
        if w is not None:
            write_surf = {'kind': 'output', 'name': w['name']}

        return {'chain': chain, 'write': write_surf,
                'write3d': ({'tex3d': write3d_tex3d, 'geo': write3d_geo}
                            if stmt.get('write3d') is not None else None),
                'final': final_index, 'states': []}

    # --- chain flattening (reference/02 §5) -----------------------------

    def _with_active_saved(self, saved_mark, fn):
        """Run `fn` while `saved_mark` counts as an active saved expansion.

        A saved texture that renders its own argument list (e.g. `let c =
        blendMode(blendTex: noise().c())`) re-enters itself here; the guards
        below see that reentry by identity.
        """
        if saved_mark is None:
            return fn()
        self._active_saved.append(saved_mark)
        try:
            return fn()
        finally:
            self._active_saved.pop()

    def _saved_cycle_ref(self, node):
        """First call in a raw argument node that re-reads an active saved texture."""
        if isinstance(node, list):
            for item in node:
                hit = self._saved_cycle_ref(item)
                if hit is not None:
                    return hit
            return None
        if not isinstance(node, dict):
            return None
        if node.get('type') == K.Call:
            for key in ('_letCallName', 'name'):
                saved = self._symbols.get(node.get(key))
                if isinstance(saved, dict) and id(saved) in self._active_saved:
                    return node
        for key in ('chain', 'args', 'kwargs', 'surface', 'body'):
            hit = self._saved_cycle_ref(node.get(key))
            if hit is not None:
                return hit
        return None

    def _process_chain(self, chain, calls, input_, allow_starterless, write_name):
        current = input_
        for original in calls:
            t = original.get('type')

            if t == K.Use:
                current = self._expand_use(original, chain, current, allow_starterless, write_name)
                continue

            if t == K.MaybeTail:
                maybe_key = self._occurrence('maybe')
                taken = self._maybe_decision(original, maybe_key)
                self._key_scope.append(maybe_key)
                try:
                    if taken:
                        current = self._process_chain(chain, original['body'], current, allow_starterless, write_name)
                    else:
                        saved_chain_len = len(chain)
                        saved_temp = self._temp_index
                        self._process_chain(chain, original['body'], current, allow_starterless, write_name)
                        del chain[saved_chain_len:]
                        self._temp_index = saved_temp
                finally:
                    self._key_scope.pop()
                continue

            # read() builtin (reference/02 §5.1)
            if t == K.Read:
                if current is not None:
                    self._push_diag("S001", original, "read() is a starter node and cannot be chained "
                                    "inline. Use standalone read() to start a new chain.")
                    continue
                if randomize.contains_random(original.get('surface')):
                    self._push_diag("S013", original, "A random call cannot choose a surface")
                    continue
                surface = self._to_surface(original.get('surface'))
                if surface is None:
                    self._push_diag("S001", original, "read() requires a valid surface reference")
                    continue
                rd_idx = self._temp_index
                self._temp_index += 1
                rd_args = {'tex': surface}
                if original.get('_skip'):
                    rd_args['_skip'] = True
                if original.get('_id') is not None:
                    self._record_element_id(self._substitute(original.get('_id')), original, rd_args)
                chain.append(self._step('_read', rd_args, None, rd_idx, builtin=True,
                                        comments=original.get('leadingComments')))
                current = rd_idx
                continue

            # read3d two-arg starter (reference/02 §5.1)
            if t == K.Read3D and original.get('geo') is not None:
                if current is not None:
                    self._push_diag("S001", original, "read3d() is a starter node and cannot be chained "
                                    "inline. Use standalone read3d() to start a new chain.")
                    continue
                tex3d = self._make_3d_ref(original.get('tex3d'), 'vol', K.VolRef)
                geo = self._make_3d_ref(original.get('geo'), 'geo', K.GeoRef)
                if tex3d is None or geo is None:
                    self._push_diag("S001", original, "read3d() as starter requires tex3d and geo references")
                    continue
                rd3_idx = self._temp_index
                self._temp_index += 1
                rd3_args = {'tex3d': tex3d, 'geo': geo}
                if original.get('_skip'):
                    rd3_args['_skip'] = True
                if original.get('_id') is not None:
                    self._record_element_id(self._substitute(original.get('_id')), original, rd3_args)
                chain.append(self._step('_read3d', rd3_args, None, rd3_idx, builtin=True,
                                        comments=original.get('leadingComments')))
                current = rd3_idx
                continue

            # write() builtin (reference/02 §5.1)
            if t == K.Write:
                surface = self._to_surface(original['surface'])
                if surface is None:
                    self._push_diag("S001", original, "write() requires a valid surface reference")
                    continue
                if current is None:
                    self._push_diag("S005", original, "write() requires an input - cannot be first in chain")
                    continue
                wr_idx = self._temp_index
                self._temp_index += 1
                wr_args = {'tex': surface}
                if original.get('_id') is not None:
                    self._record_element_id(self._substitute(original.get('_id')), original, wr_args)
                chain.append(self._step('_write', wr_args, current, wr_idx, builtin=True,
                                        comments=original.get('leadingComments')))
                current = wr_idx
                continue

            # write3d() chain node (reference/02 §5.1)
            if t == K.Write3D:
                tex3d = self._make_3d_ref(original['tex3d'], 'vol', K.VolRef)
                geo = self._make_3d_ref(original['geo'], 'geo', K.GeoRef)
                if tex3d is None or geo is None:
                    self._push_diag("S001", original, "write3d() requires tex3d and geo references")
                    continue
                if current is None:
                    self._push_diag("S005", original, "write3d() requires an input - cannot be first in chain")
                    continue
                wr3_idx = self._temp_index
                self._temp_index += 1
                wr3_args = {'tex3d': tex3d, 'geo': geo}
                if original.get('_id') is not None:
                    self._record_element_id(self._substitute(original.get('_id')), original, wr3_args)
                chain.append(self._step('_write3d', wr3_args, current, wr3_idx,
                                        builtin=True, comments=original.get('leadingComments')))
                current = wr3_idx
                continue

            # read3d() without a geometry reference is not a valid starter;
            # without this guard the Read3D node falls through to the effect
            # call branch, which crashes on a node that has no 'name'.
            if t == K.Read3D:
                self._push_diag("S001", original,
                                "read3d() requires tex3d and geo references")
                continue

            # subchain / DSL loop bracket (reference/02 §5.1)
            if t == K.Subchain:
                # Surface parser-attached subchain-argument reports (GAP-027)
                arg_diags = original.get('subchainArgumentDiagnostics')
                if arg_diags:
                    for report in arg_diags:
                        diag = {
                            'code': report['code'],
                            'message': report['message'],
                            'severity': report['severity'],
                            'nodeId': original.get('id'),
                        }
                        if 'location' in report and report['location'] is not None:
                            diag['location'] = report['location']
                            diag['line'] = report['location'].get('line')
                            diag['column'] = report['location'].get('column')
                        self._diagnostics.append(diag)

                if current is None:
                    self._push_diag("S005", original, "subchain() requires an input - cannot be first in chain")
                    continue
                iters = original.get('iterations') or 1

                begin_idx = self._temp_index
                self._temp_index += 1
                begin_args = {}
                if original.get('name') is not None:
                    begin_args['name'] = original['name']
                if original.get('id') is not None:
                    begin_args['id'] = original['id']
                if iters > 1:
                    begin_args['iterations'] = float(iters)
                chain.append(self._step('_subchain_begin', begin_args, current, begin_idx,
                                        builtin=True, comments=original.get('leadingComments')))
                current = begin_idx

                current = self._process_chain(chain, original['body'], current, False, write_name)

                end_idx = self._temp_index
                self._temp_index += 1
                end_args = {}
                if original.get('name') is not None:
                    end_args['name'] = original['name']
                if original.get('id') is not None:
                    end_args['id'] = original['id']
                if iters > 1:
                    end_args['iterations'] = float(iters)
                chain.append(self._step('_subchain_end', end_args, current, end_idx, builtin=True))
                current = end_idx
                continue

            # effect call (reference/02 §5.2)
            # A let whose stored call is already being expanded here would
            # inline itself forever (`let c = blendMode(blendTex:
            # noise().c())`): that call can only read the blend it feeds, so
            # refuse it at the call site. Identity of the stored value, not the
            # name, so earlier captures and sibling uses stay legal.
            saved = self._symbols.get(original.get('name'))
            saved_mark = id(saved) if isinstance(saved, dict) else None
            call = self._resolve_call(dict(original))
            if saved_mark is not None and saved_mark in self._active_saved:
                # Report at the call site (the merged call keeps its loc and
                # names the effect it feeds), then refuse it.
                self._push_diag("S005", call)
                continue

            ns = call.get('namespace')
            search_order = ns['searchOrder'] if (ns is not None and ns.get('searchOrder')) else self._search_order
            candidates = []
            call_name = _call_name(call)
            if ns is not None and ns.get('resolved') is not None:
                candidates.append(ns['resolved'] + "." + call_name)
            for nsx in search_order:
                candidates.append(nsx + "." + call_name)
            op_name = None
            spec = None
            for cand in candidates:
                s = self._reg.get_op(cand)
                if s is not None:
                    op_name = cand
                    spec = s
                    break
            if spec is None:
                self._push_diag("S001", original, "Unknown effect: '" + call_name + "'")
                continue

            alias_warning = self._reg.check_effect_alias(op_name)
            if alias_warning is not None:
                self._push_diag("S008", original, alias_warning)

            if op_name == "prev":
                idxp = self._temp_index
                self._temp_index += 1
                argsp = {'tex': {'kind': 'output', 'name': write_name}}
                chain.append(self._step(op_name, argsp, current, idxp,
                                        comments=original.get('leadingComments')))
                current = idxp
                continue

            args = {}
            held_by_let = bool(original.get('_heldByLet') or call.get('_heldByLet') or '_letOccurrence' in call)
            if not held_by_let:
                occurrence = self._occurrence(call['name'])
                key_name = self._element_key(occurrence, call, original)
            kw = call.get('kwargs')
            if held_by_let:
                id_node = (kw or {}).get('_id')
                if '_letKey' in call:
                    key_name = self._let_key_name(call, id_node, original)
                else:
                    key_name = call.get('_letOccurrence') or call['name']
            if kw and '_id' in kw and any(not has_id for _, has_id in self._use_path):
                self._push_diag('S001', original, 'an _id: inside a part needs an _id: on every use of that part')
            scope = self._draw_scope(call, spec, op_name, key_name, original)

            is_starter = self._reg.is_starter_op(op_name)
            starterless_root = current is None
            allow_passthrough_root = allow_starterless and op_name in _SURFACE_PASSTHROUGH_CALLS
            if starterless_root and not is_starter and not allow_passthrough_root:
                self._push_diag("S005", original)
                continue
            starter_has_input = is_starter and current is not None
            if starter_has_input and self._is_legacy_1x:
                self._push_diag("S005", original)
            from_input = None if (starter_has_input and self._is_legacy_1x) else current
            authored_inputs = [] if (starter_has_input and not self._is_legacy_1x) else None

            # Resolve deprecated param aliases (reference validator.js: S007) before
            # arg processing so an aliased kwarg validates against its current name.
            if kw:
                # `call` is a shallow copy of the parsed call, so its kwargs
                # dict is still the parser's own. Renaming aliases in it would
                # rewrite the input AST: a second validate() of the same AST
                # would then find no alias left and silently drop S007, making
                # diagnostics depend on how often the AST was visited.
                kw = dict(kw)
                call['kwargs'] = kw
                for alias_warning in self._resolve_param_aliases(op_name, spec, kw):
                    self._push_diag("S007", call, alias_warning)
            arg_sources, random_sources = self._with_active_saved(
                saved_mark,
                lambda: self._resolve_args(
                    chain, spec, call, op_name, original, args, write_name,
                    scope=scope, authored_inputs=authored_inputs,
                ),
            )

            idx = self._temp_index
            self._temp_index += 1
            step = self._step(op_name, args, from_input, idx,
                              comments=original.get('leadingComments'))
            if ns:
                snapshot = {k: ns.get(k) for k in ('name', 'resolved', 'explicit', 'source')}
                if isinstance(ns.get('searchOrder'), list):
                    snapshot['searchOrder'] = list(ns['searchOrder'])
                if ns.get('fromOverride'):
                    snapshot['fromOverride'] = True
                step['namespace'] = {'call': snapshot}
                if ns.get('resolved'):
                    step['namespace']['resolved'] = ns['resolved']
            if not held_by_let:
                step['occurrence'] = occurrence
                step['keyName'] = key_name
                if self._use_path:
                    step['usePath'] = [name for name, _ in self._use_path]
            if scope['inherits']:
                self._inherit_seeds(step, spec, call, scope)
            elif scope['element_seed'] is not None:
                step['args']['_seed'] = scope['element_seed']
            if arg_sources is not None:
                step['argSources'] = arg_sources
            if random_sources is not None:
                step['randomSources'] = random_sources
            if starter_has_input and not self._is_legacy_1x:
                step['inlineStarter'] = True
                if authored_inputs:
                    step['authoredInputs'] = authored_inputs
            if kw is not None:
                explicit_none_surfaces = {}
                for k in ('heightTex', 'diffuseTex'):
                    if k in kw:
                        av = args.get(k)
                        if av == 'none' or (isinstance(av, dict) and av.get('name') == 'none'):
                            explicit_none_surfaces[k] = True
                if explicit_none_surfaces:
                    step['rawKwargs'] = explicit_none_surfaces
            chain.append(step)
            current = idx
        return current

    @staticmethod
    def _step(op, args, from_, temp, builtin=False, comments=None):
        s = {'op': op, 'args': args, 'from': from_, 'temp': temp}
        if builtin:
            s['builtin'] = True
        return s

    # --- argument resolution (reference/02 §6) --------------------------

    @staticmethod
    def _written_in_let(value):
        if not isinstance(value, dict):
            return False
        head = (value.get('chain') or [None])[0] if value.get('type') == K.Chain else value
        return bool(isinstance(head, dict) and (head.get('_heldByLet') or '_letOccurrence' in head))

    def _draw_scope(self, call, spec, op_name, key, original=None):
        """Seed and stable key of this element and its argument chains."""
        kw = call.get('kwargs') or {}
        seed, parent, parent_absolute, parent_own_seed = (
            self._value_scope or (self._program_seed, None, False, False)
        )
        keys = spec.effect.raw.get('drawKeys', {}) if spec.effect else {}
        op = keys.get('op', op_name)
        node = kw.get('_seed')
        element_seed = self._element_seed(node, original if original is not None else node, node)
        if element_seed is not None:
            seed = element_seed
        restarts_keys = element_seed is not None
        held_by_let = bool((original or {}).get('_heldByLet') or call.get('_heldByLet') or '_letOccurrence' in call)
        let_key = None
        if '_letKey' in call:
            let_key = draws.join_key(call.get('_letScope'), call['_letKey'])
            if call.get('_letBody', '') != self._part_scope:
                let_key = draws.join_key(self._part_scope, 'outer', let_key)
        absolute_key = (
            (not restarts_keys)
            and (let_key is not None or parent_absolute == 'seed' or (held_by_let and parent_absolute == 'let'))
        )
        absolute_kind = 'seed' if (restarts_keys or parent_absolute == 'seed') else ('let' if absolute_key else False)
        if restarts_keys:
            element = op
        elif let_key is not None:
            element = draws.join_key(let_key, f'{op}@{key}')
        elif parent:
            element = parent + '/e:' + op
        else:
            element = f'{op}@{key}'
        element_here = element if let_key is None else draws.join_key(call['_letKey'], f'{op}@{key}')
        own_seed = restarts_keys or parent_own_seed
        inherits = (self._program_seed is not None) or own_seed
        return {
            'seed': seed,
            'element_seed': element_seed,
            'element': element,
            'element_here': element_here,
            'params': keys.get('params', {}),
            'is_absolute': restarts_keys or absolute_key,
            'absolute_kind': absolute_kind,
            'own_seed': own_seed,
            'inherits': inherits,
        }

    def _inherit_seeds(self, step, spec, call, scope):
        seed = scope['seed']
        element = scope['element']
        params = scope['params']
        is_absolute = scope['is_absolute']
        kw = call.get('kwargs') or {}
        positionals = len(call.get('args') or [])
        # A mixed call binds each positional to the next parameter that no
        # keyword fills (validator.js bindArguments), so the authored set is
        # the first N names of that unfilled order, not the first N parameters
        # by index. A call written with one kind only keeps the index rule.
        positional_slots = None
        if call.get('_mixedArgs'):
            unfilled = [d.name for d in spec.args if d.name not in kw]
            positional_slots = set(unfilled[:positionals])
        if scope['element_seed'] is not None:
            step['args']['_seed'] = scope['element_seed']
        for i, d in enumerate(spec.args):
            if d.name != 'seed' and not d.inherits_seed:
                continue
            if positional_slots is None:
                authored = d.name in kw or i < positionals
            else:
                authored = d.name in kw or d.name in positional_slots
            if authored:
                step.setdefault('authoredSeeds', []).append(d.name)
            elif d.has_min and d.has_max:
                low, high = sorted((math.ceil(d.min), math.floor(d.max)))
                param_key = params.get(d.name, d.name)
                draw_key = (
                    draws.join_key(element, param_key, 'inherit')
                    if is_absolute
                    else draws.join_key(*self._key_scope, element, param_key, 'inherit')
                )
                self._draws = True
                draw = draws.draw_u32(seed, draw_key)
                step['args'][d.name] = low + draw % (high - low + 1)
                step.setdefault('inheritedSeeds', {})[d.name] = True

    @staticmethod
    def _choice_literal(d, raw_node):
        """A bare identifier naming one of the parameter's own choices stays a choice.

        The engine resolves a choice name before let substitution, so
        `scroll(wrap: repeat)` selects the effect's `repeat` choice even when
        `let repeat = ...` is in scope. Return a literal node for that name so
        the type-specific resolvers see a constant; None means "use the
        ordinary substitution path".
        """
        if not isinstance(raw_node, dict) or raw_node.get('type') != K.Ident:
            return None
        choices = d.choices
        if not choices:
            return None
        name = raw_node.get('name')
        if name not in choices:
            return None
        value = choices[name]
        if isinstance(value, bool):
            return {'type': K.Boolean, 'value': value}
        if isinstance(value, str):
            return {'type': K.String, 'value': value}
        return {'type': K.Number, 'value': value}

    @staticmethod
    def _is_bare_std_enum_member(raw_node, enum_head):
        """True for a bare identifier naming a member of `enum_head`.

        An enum slot of an automation descriptor resolves a bare Ident through
        resolveEnum([enum_head, name]) (reference/02 §6.11-6.13) with the std
        enum consulted before `symbols`, so `tri`/`raw`/`upper` name the member
        even when `let tri = ...` is in scope. Restricted to standard member
        names: a custom let keeps the ordinary substitution path.
        """
        if not isinstance(raw_node, dict) or raw_node.get('type') != K.Ident:
            return False
        std_head = enums.try_get_head(enum_head)
        return isinstance(std_head, dict) and raw_node.get('name') in std_head

    def _resolve_args(self, chain, spec, call, op_name, original, args, write_name, scope, authored_inputs=None):
        kw = call.get('kwargs')
        seen = set()
        spec_args = spec.args
        # Sidecar map remembering the source form of each arg (e.g. 'array' when the source was a
        # literal `[…]`). Stays None until something sets a form, so existing programs add no new
        # step keys (reference/02 §6; validator.js argSources). The reference unparser uses it to
        # round-trip `[…]` literals.
        arg_sources = None
        random_sources = None

        i = 0
        # Mixed calls (positional and keyword in one call) read the next unused
        # positional for each parameter no keyword fills; a call written with one
        # kind only keeps the parameter index (validator.js bindArguments).
        mixed = bool(call.get('_mixedArgs')) and kw is not None
        cursor = 0
        while i < len(spec_args):
            d = spec_args[i]
            if kw is not None and d.name in kw:
                raw_node = kw[d.name]
                from_kw = True
            elif mixed:
                from_kw = False
                if cursor < len(call['args']):
                    raw_node = call['args'][cursor]
                    cursor += 1
                else:
                    raw_node = None
            elif i < len(call['args']):
                from_kw = False
                raw_node = call['args'][i]
            else:
                from_kw = False
                raw_node = None
            if (authored_inputs is not None and raw_node is not None
                    and d.type in ('surface', 'volume', 'geometry')):
                authored_inputs.append(d.name)
            cycle = (self._saved_cycle_ref(raw_node)
                     if raw_node is not None and raw_node.get('type') != K.Call else None)
            if cycle is not None:
                # `blendTex: noise().c()` inside the blend `c` stores: the
                # argument can only read the blend being drawn. Report it as
                # the effect the site resolves to, at this call site.
                self._push_diag("S005", self._resolve_call(dict(cycle)))
                args[d.name] = None
                if kw is not None and d.name in kw:
                    seen.add(d.name)
                i += 1
                continue
            node = self._choice_literal(d, raw_node)
            if node is None:
                node = self._substitute(raw_node)
            arg_key = d.name
            if kw is not None and d.name in kw:
                seen.add(d.name)
            if (node is not None and node.get('type') == K.Chain
                    and any(entry.get('type') != K.Call for entry in (node.get('chain') or []))):
                self._push_diag(
                    'S001',
                    node['chain'][0],
                    f"Chain for argument '{d.name}' in {call['name']}() may contain only effect calls",
                )
                args[arg_key] = None
                i += 1
                continue

            if node is not None and node.get('type') == K.Func and randomize.source_calls_random(node.get('src')):
                self._push_diag(
                    'S013',
                    original,
                    f"A random call cannot be evaluated at run time, in '{d.name}' of {call['name']}()",
                )
                node = None
            if node is not None and randomize.contains_random(node):
                source = node
                call_seed = scope['seed'] if scope['seed'] is not None else 0
                draw_key = draws.join_key(scope['element'], scope['params'].get(d.name, d.name))
                node = self._resolve_random_at(
                    node,
                    draw_key,
                    call_seed,
                    non_finite_code='S016' if d.type == 'int' else None,
                    absolute=scope['is_absolute'],
                )
                if node is not None:
                    if random_sources is None:
                        random_sources = {}
                    random_sources[arg_key] = source

            # color-splat special case (reference/02 §6). A positional hex
            # colour fills r, g, b with a single positional; a keyword on one
            # of those parts already wrote it, so the splat skips that part.
            if ((kw is None or mixed) and not from_kw and node is not None
                    and node.get('type') == K.Color
                    and d.type != "color" and d.name == "r" and i + 2 < len(spec_args)
                    and spec_args[i + 1].name == "g" and spec_args[i + 2].name == "b"):
                for offset, part in enumerate(("r", "g", "b")):
                    if kw is None or part not in kw:
                        args[part] = node['value'][offset]
                i += 3
                continue
            if kw is not None and d.name in kw:
                seen.add(d.name)

            # array literal (reference/02 §6)
            if node is not None and node.get('type') == K.ArrayLiteral:
                # A non-finite NUMBER element is rejected the same way vecN()
                # rejects one: an S002 per bad element naming the value, and
                # the parameter's own default for the whole array. This covers
                # every array parameter, not just vec3/vec4 (a vec2 or color
                # array is checked at each position). A non-number element
                # keeps its old single "must be a number" error and is not
                # counted again here; a null-cloned element (a `let` bound to
                # 1/0, whose JSON clone drops the value) stays untouched so
                # the null-expansion contract still sees it.
                value = []
                non_finite = False
                for el in node['elements']:
                    if el.get('type') == K.Number:
                        v = el.get('value')
                        if isinstance(v, (int, float)) and not isinstance(v, bool):
                            if math.isfinite(v):
                                value.append(v)
                            else:
                                self._push_diag(
                                    "S002", el, "Argument out of range for '" + d.name + "' in "
                                    + call['name'] + "() (got " + _jsnum(v)
                                    + ", requires a finite number)")
                                non_finite = True
                                value.append(0)
                        else:
                            value.append(v)
                    else:
                        self._push_diag("S002", el, "Array element must be a number for '" + d.name
                                        + "' in " + call['name'] + "()")
                        value.append(0)
                if non_finite:
                    args[arg_key] = self._default_arg(d)
                    i += 1
                    continue
                args[arg_key] = value
                if arg_sources is None:
                    arg_sources = {}
                arg_sources[arg_key] = 'array'
                i += 1
                continue

            ty = d.type
            if ty == "surface":
                previous = self._value_scope
                in_let = self._written_in_let(node)
                base_element = scope['element'] if in_let else scope['element_here']
                value_key = draws.join_key(base_element, scope['params'].get(arg_key, arg_key))
                value_abs = (
                    'seed'
                    if scope['absolute_kind'] == 'seed'
                    else (scope['absolute_kind'] if in_let else False)
                )
                self._value_scope = (scope['seed'], value_key, value_abs, scope['own_seed'])
                try:
                    self._resolve_surface_arg(chain, d, node, call, args, arg_key, write_name)
                finally:
                    self._value_scope = previous
            elif (node is not None and node.get('type') == K.Call
                  and node.get('name') == 'vec2'
                  and len(node.get('args') or []) == 2
                  and ty == "vec2"):
                # vec2(x, y) on a vec2 parameter. The loader registers vec4
                # parameters as `color`, so colors (whatever their default
                # length) resolve through _resolve_color_arg below, which owns
                # the per-component S002 rules (reference validator.js
                # 2820-2844). Any other form, including a wrong component
                # count, takes the branches below.
                self._resolve_vec_components_arg(d, node, call, args, arg_key)
            elif ty == "color":
                self._resolve_color_arg(d, node, call, args, arg_key)
            elif ty == "vec3":
                self._resolve_vec_arg(d, node, call, args, arg_key, 3)
            elif ty == "vec4":
                self._resolve_vec_arg(d, node, call, args, arg_key, 4)
            elif ty == "boolean":
                self._resolve_boolean_arg(d, node, call, args, arg_key)
            elif ty == "member":
                self._resolve_member_arg(d, node, call, args, arg_key)
            elif ty == "volume":
                self._resolve_volume_arg(d, node, call, args, arg_key, "vol", "vol")
            elif ty == "geometry":
                self._resolve_volume_arg(d, node, call, args, arg_key, "geo", "geo")
            elif ty == "string":
                self._resolve_string_arg(d, node, op_name, original, call, args, arg_key)
            else:
                self._resolve_numeric_arg(d, node, call, args, arg_key)
            i += 1

        if kw and '_seed' in kw:
            seen.add('_seed')
        # _id meta-arg (2.x element identity)
        if kw is not None and "_id" in kw:
            self._record_element_id(self._substitute(kw["_id"]), call, args)
            seen.add("_id")
        # _skip meta-arg (reference/02 §6.14)
        if kw is not None and "_skip" in kw:
            skip_node = kw["_skip"]
            if randomize.contains_random(skip_node):
                self._push_diag("S013", original, "A random call cannot set _skip")
            args["_skip"] = (skip_node.get('type') == K.Boolean and skip_node.get('value') is True)
            seen.add("_skip")
        # S009 reports positionals left over after binding, not merely "more
        # than parameters": a mixed call may leave strays even when the count
        # fits (solid(#ff0000, 0, alpha: 0) -- the colour splat takes one).
        consumed = cursor if mixed else len(spec_args)
        if len(call['args']) > consumed:
            self._push_diag("S009", call['args'][consumed],
                            f"Too many positional arguments for {call['name']}(): '{call['name']}' takes {len(spec_args)}")
        # unknown-kwarg sweep (reference/02 §6.14)
        if kw is not None:
            for key in kw:
                if key not in seen:
                    self._push_diag("S001", kw[key], "Unknown argument '" + key + "' for " + call['name'] + "()")
        return arg_sources, random_sources

    # 6.1 surface
    def _resolve_surface_arg(self, chain, d, node, call, args, arg_key, write_name):
        if node is not None and node.get('type') in (K.Read, K.Read3D):
            self._reject_value_id(node)
        if node is not None and node.get('type') == K.String:
            self._push_diag("S001", node, "String literal not allowed for surface parameter '" + d.name + "'")
            dflt = self._to_surface({'type': K.Ident, 'name': d.default}) if isinstance(d.default, str) else None
            args[arg_key] = dflt
            return
        surf = None
        invalid_starter_chain = False
        starter = self._get_starter_info(node) if node is not None else None

        if node is not None and node.get('type') == K.Read and node.get('surface') is not None:
            target = node['surface']
            if target.get('type') == K.Ident and target['name'] in self._symbols:
                # A `let` shadows a state surface of the same name (reference/02
                # §2.5: symbols win over state), so resolve it to the binding.
                target = self._substitute(target)
            surf = self._to_surface(target)
        inline = surf if surf is not None else self._call_to_surface(node)
        if inline is not None:
            surf = inline
        elif node is not None and node.get('type') == K.Chain:
            idx = self._process_chain(chain, node['chain'], None, True, write_name)
            if idx is not None:
                surf = {'kind': 'temp', 'index': idx}
        elif node is not None and node.get('type') == K.Call:
            idx = self._process_chain(chain, [node], None, True, write_name)
            if idx is not None:
                surf = {'kind': 'temp', 'index': idx}
        elif starter is not None:
            self._push_diag("S005", starter[0])
            invalid_starter_chain = True
        else:
            surf = self._to_surface(node)

        if surf is None and node is not None and node.get('type') == K.Read:
            inner = node.get('surface')
            ident = inner if inner is not None and inner.get('type') == K.Ident else None
            if (ident is not None and ident['name'] not in self._symbols
                    and ident['name'] not in self._pending_lets):
                # read(name) where name is not a surface, state value or let:
                # never fall through to the parameter default, which would
                # silently bind an unrelated surface. A later `let` already
                # got its S003 from _report_reads_before_let.
                loc = node.get('loc') if isinstance(node.get('loc'), dict) else {}
                self._push_diag("S003", {'type': K.Ident, 'name': inner['name'],
                                         'loc': {'line': loc.get('line'),
                                                 'column': loc.get('column', loc.get('col'))}},
                                "Undefined variable '" + inner['name'] + "' for '"
                                + d.name + "' in " + call['name'] + "()")
                args[arg_key] = None
                return
            # read(<non-Ident>), or a let-bound value that is not a surface:
            # report it rather than falling through to the parameter default,
            # which would silently bind an unrelated surface. A later `let`
            # already got its S003 from _report_reads_before_let and keeps the
            # pre-existing fall-through.
            if ident is None or ident['name'] not in self._pending_lets:
                node_loc = node.get('loc') if isinstance(node.get('loc'), dict) else {}
                bad = dict(inner) if isinstance(inner, dict) else {'type': K.Read}
                if node_loc:
                    bad['loc'] = {'line': node_loc.get('line'),
                                  'column': node_loc.get('column', node_loc.get('col'))}
                self._push_diag("S001", bad, "Invalid surface reference for '" + d.name
                                + "' in " + call['name'] + "(): read() requires a surface"
                                " reference")
                args[arg_key] = None
                return

        if surf is None:
            if invalid_starter_chain:
                args[arg_key] = None
                return
            has_default = isinstance(d.default, str)
            if not has_default:
                if node is None:
                    self._push_diag("S001", call, "Missing required surface argument '" + d.name
                                    + "' for " + call['name'] + "()")
                elif node.get('type') == K.Ident and node['name'] not in self._symbols:
                    self._push_diag("S003", node, "Undefined variable '" + node['name'] + "' for '"
                                    + d.name + "' in " + call['name'] + "()")
                else:
                    self._push_diag("S001", node, "Invalid surface reference for '" + d.name + "' in "
                                    + call['name'] + "()")
            else:
                surf = (self._to_surface({'type': K.Ident, 'name': d.default})
                        or {'kind': 'pipeline', 'name': d.default})
        args[arg_key] = surf

    # 6.2 color (vec2/vec4 component form handled by _resolve_vec_components_arg)
    def _resolve_vec_components_arg(self, d, node, call, args, arg_key):
        # `vec2(x, y)` on a vec2 parameter is a component array like any other:
        # every position is checked, so a non-finite NUMBER in either slot is
        # an S002 naming that value and the whole parameter takes its own
        # default. A non-number component keeps its single "Argument out of
        # range" S002 and is not counted again here; a Number whose value the
        # JSON clone dropped (a `let` bound to 1/0) passes through untouched
        # so the null-expansion contract still sees it.
        value = []
        non_finite = False
        for a in node['args']:
            if a.get('type') == K.Number:
                v = a.get('value')
                if (isinstance(v, (int, float)) and not isinstance(v, bool)
                        and not math.isfinite(v)):
                    self._push_diag(
                        "S002", a, "Argument out of range for '" + d.name + "' in "
                        + call['name'] + "() (got " + _jsnum(v)
                        + ", requires a finite number)")
                    non_finite = True
                    value.append(0)
                else:
                    value.append(v)
            else:
                self._push_diag("S002", a, "Argument out of range for '" + d.name + "' in "
                                + call['name'] + "()")
                value.append(0)
        args[arg_key] = self._default_arg(d) if non_finite else value

    def _resolve_color_arg(self, d, node, call, args, arg_key):
        if node is not None and node.get('type') == K.String:
            self._push_diag("S001", node, "String literal not allowed for color parameter '" + d.name + "'")
            args[arg_key] = self._default_arg(d)
            return
        if node is not None and node.get('type') == K.Color:
            args[arg_key] = list(node['value'])
            return
        # Positional vec3()/vec4() of matching arity is a color value,
        # whatever the length of the parameter's own default (a 3-component
        # default like solid()'s grey must still take vec4 and vice versa).
        # A non-number component (including true) becomes 0 with its own S002;
        # only a non-finite NUMBER invalidates the whole color, which then
        # falls back to the parameter default (reference validator.js 2820-2844).
        # A Number node with no usable value (e.g. a `let` bound to 1/0, whose
        # JSON clone drops the non-finite value) counts as non-finite, so the
        # message reads "(got null, requires a finite number)" like the engine.
        if node is not None and node.get('type') == K.Call and node.get('name') in ('vec3', 'vec4'):
            arity = 3 if node['name'] == 'vec3' else 4
            components = node.get('args') or []
            if len(components) == arity:
                value = []
                non_finite = False
                for a in components:
                    if a.get('type') == K.Number:
                        v = a.get('value')
                        if (isinstance(v, (int, float)) and not isinstance(v, bool)
                                and math.isfinite(v)):
                            value.append(v)
                        else:
                            self._push_diag(
                                "S002", a, "Argument out of range for '" + d.name + "' in "
                                + call['name'] + "() (got " + _jsnum(v)
                                + ", requires a finite number)")
                            non_finite = True
                    else:
                        self._push_diag("S002", a, "Argument out of range for '" + d.name
                                        + "' in " + call['name'] + "()")
                        value.append(0)
                args[arg_key] = self._default_arg(d) if non_finite else value
                return
        if node is not None and node.get('type') == K.Ident and node.get('name') not in _STATE_VALUES:
            self._push_diag("S003", node)
        elif node is not None and node.get('type'):
            self._push_diag("S002", node, "Argument out of range for '" + d.name + "' in " + call['name'] + "()")
        args[arg_key] = self._default_arg(d)

    # 6.3 / 6.4 vec3 / vec4
    def _resolve_vec_arg(self, d, node, call, args, arg_key, n):
        vec_name = "vec3" if n == 3 else "vec4"
        fallback = [0, 0, 0] if n == 3 else [0, 0, 0, 1]
        if node is not None and node.get('type') == K.String:
            self._push_diag("S001", node, "String literal not allowed for " + vec_name + " parameter '" + d.name + "'")
            args[arg_key] = self._default_arg(d, fallback)
            return
        if node is not None and node.get('type') == K.Call and node['name'] == vec_name and len(node['args']) == n:
            has_non_finite = False
            value = []
            for a in node['args']:
                at = a.get('type')
                if at == K.Number:
                    v = a.get('value')
                    if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
                        self._push_diag(
                            "S002", a,
                            "Argument out of range for '" + d.name + "' in " + call['name']
                            + "() (got " + _jsnum(v) + ", requires a finite number)"
                        )
                        has_non_finite = True
                    else:
                        value.append(v)
                elif n == 3 and isinstance(at, str) and at in _AUTOMATION_FIELDS:
                    value.append(self._compile_automation_descriptor(a))
                else:
                    self._push_diag("S002", a, "Argument out of range for '" + d.name + "' in " + call['name'] + "()")
                    value.append(0)
            args[arg_key] = self._default_arg(d, fallback) if has_non_finite else value
            return
        if node is not None and node.get('type') == K.Color:
            args[arg_key] = [node['value'][k] for k in range(n)]
            return
        if node is not None and node.get('type') == K.Ident and node.get('name') not in _STATE_VALUES:
            self._push_diag("S003", node)
        elif node is not None and node.get('type'):
            self._push_diag("S002", node, "Argument out of range for '" + d.name + "' in " + call['name'] + "()")
        args[arg_key] = self._default_arg(d, fallback)

    # 6.5 boolean
    def _resolve_boolean_arg(self, d, node, call, args, arg_key):
        if node is None:
            args[arg_key] = self._default_bool(d)
            return
        t = node.get('type')
        if t == K.String:
            self._push_diag("S001", node, "String literal not allowed for boolean parameter '" + d.name + "'")
            args[arg_key] = self._default_bool(d)
            return
        if t == K.Boolean:
            args[arg_key] = node['value']
            return
        if t == K.Number:
            args[arg_key] = node['value'] != 0
            return
        if t == K.Func:
            raise UnsupportedDsl("Func boolean params ((state)=>...) are not implemented in the first-cut "
                                 "DSL frontend (reference/02 §6.5).")
        if t == K.Ident and node['name'] in _STATE_VALUES:
            raise UnsupportedDsl("state-value boolean params are not implemented in the first-cut DSL "
                                 "frontend (reference/02 §6.5).")
        if t == K.Ident and node['name'] not in _STATE_VALUES:
            self._push_diag("S003", node)
        elif t != K.Ident:
            self._push_diag("S002", node, "Argument out of range for '" + d.name + "' in " + call['name'] + "()")
        args[arg_key] = self._default_bool(d)

    # 6.6 member (enum-typed) -> NUMBER; falls back to 0 (H14)
    def _resolve_member_arg(self, d, node, call, args, arg_key):
        if node is not None and node.get('type') == K.String:
            self._push_diag("S001", node, "String literal not allowed for member/enum parameter '" + d.name + "'")
            args[arg_key] = self._default_arg(d)
            return
        prefix = enum_paths.normalize_member_path(d.enum_path or d.enum)
        path = None
        if node is not None:
            t = node.get('type')
            if t == K.Member:
                path = enum_paths.normalize_member_path(node['path'])
            elif t == K.Number:
                args[arg_key] = node['value']
                return
            elif t == K.Boolean:
                args[arg_key] = 1 if node['value'] else 0
                return
            elif t == K.Ident and node['name'] in _STATE_VALUES:
                raise UnsupportedDsl("state-value member params are not implemented in the first-cut DSL "
                                     "frontend (reference/02 §6.6).")
            elif t == K.Ident:
                path = [node['name']]

        if path is None:
            path = enum_paths.normalize_member_path(self._default_string(d))

        resolved = self._resolve_enum_number(path) if path is not None else None
        if resolved is None:
            path = enum_paths.apply_enum_prefix(path or [], prefix)
            if prefix is not None and path is not None and not enum_paths.path_starts_with(path, prefix):
                self._push_diag("S001", node or call, "Invalid enum value for '" + d.name
                                + "': expected path starting with '" + ".".join(prefix) + "'")
                path = list(prefix)
            resolved = self._resolve_enum_number(path) if path is not None else None
        if resolved is None:
            fb = enum_paths.normalize_member_path(self._default_string(d))
            fbv = self._resolve_enum_number(fb) if fb is not None else None
            resolved = fbv if fbv is not None else 0
        args[arg_key] = resolved

    # 6.7 / 6.8 volume / geometry
    def _resolve_volume_arg(self, d, node, call, args, arg_key, kind, pat):
        ref_kind = K.VolRef if kind == "vol" else K.GeoRef
        if node is not None and node.get('type') == K.String:
            self._push_diag("S001", node, "String literal not allowed for " + kind + " parameter '" + d.name + "'")
            args[arg_key] = ({'kind': kind, 'name': d.default} if isinstance(d.default, str) else None)
            return
        value = None
        if node is not None and node.get('type') in (K.Read, K.Read3D):
            self._reject_value_id(node)
        if node is not None and node.get('type') == K.Read3D and node.get('tex3d') is not None and node.get('geo') is None:
            nm = self._surface_name(node['tex3d'])
            if nm is not None and self._matches_pattern(nm, pat):
                value = {'kind': kind, 'name': nm}
            else:
                self._push_diag("S001", node, "Invalid " + kind + " reference in read3d() for '" + d.name + "'")
                value = self._default_surface(d, kind)
        elif node is not None and node.get('type') == ref_kind:
            value = {'kind': kind, 'name': node['name']}
        elif node is not None and node.get('type') == K.Ident:
            nm = node['name']
            if nm == "none":
                value = {'kind': kind, 'name': "none"}
            elif self._matches_pattern(nm, pat):
                value = {'kind': kind, 'name': nm}
            else:
                self._push_diag("S001", node, "Invalid " + kind + " reference '" + nm + "' for '" + d.name + "'")
                value = self._default_surface(d, kind)
        elif node is None and isinstance(d.default, str):
            value = {'kind': kind, 'name': d.default}
        args[arg_key] = value

    # 6.9 string (STRICT allowlist)
    def _resolve_string_arg(self, d, node, op_name, original, call, args, arg_key):
        func_name = op_name[op_name.rfind('.') + 1:] if '.' in op_name else op_name
        allowlist_key = func_name + "." + d.name
        if allowlist_key not in _ALLOWED_STRING_PARAMS:
            self._push_diag("S001", node or original, "String parameter '" + d.name + "' on effect '"
                            + func_name + "' is NOT in the allowed string params list. String params are "
                            "strictly controlled - use enums or choices instead.")
            args[arg_key] = self._default_arg(d)
            return
        if node is not None and node.get('type') == K.String:
            args[arg_key] = node['value']
            return
        if node is not None and node.get('type') == K.Ident and d.choices is not None:
            if node['name'] in d.choices:
                args[arg_key] = d.choices[node['name']]
            else:
                self._push_diag("S001", node, "Invalid choice '" + node['name'] + "' for string parameter '" + d.name + "'")
                args[arg_key] = self._default_arg(d)
            return
        if node is not None:
            self._push_diag("S001", node, "String parameter '" + d.name + "' requires a quoted string literal, got "
                            + str(node.get('type')))
            args[arg_key] = self._default_arg(d)
            return
        args[arg_key] = self._default_arg(d)

    # 6.10 numeric
    def _coerce_discrete_int_arg(self, raw, d, node, call):
        min_v = d.min if d.has_min else None
        max_v = d.max if d.has_max else None
        ok, coerced, rounded, clamped, reason = discrete_int.coerce_discrete_int(raw, min_v, max_v)
        if not ok:
            if reason == 'non_finite':
                detail = ("Integer parameter '%s' in %s() requires a finite number (got %s)"
                          % (d.name, call['name'], _jsnum(raw)))
            else:
                detail = ("Integer parameter '%s' in %s() must round to an exact integer within |value| < %d (got %s)"
                          % (d.name, call['name'], discrete_int.EXACT_INT_LIMIT, _jsnum(raw)))
            self._push_diag("S016", node, detail)
            return self._default_arg(d)
        if clamped:
            self._push_diag("S002", node, "Argument out of range for '" + d.name + "' in " + call['name']
                            + "() (got " + _jsnum(rounded) + ", clamped to " + _jsnum(coerced) + ")")
        return self._part_value(node, coerced)

    def _part_value(self, node, value):
        # Part programs preserve the binding name across local overrides and
        # shadowing. Ordinary TD plans keep their existing numeric contract.
        if self._parts and node.get('_varRef') and node.get('type') == K.Number:
            return {'_varRef': node['_varRef'], 'value': value}
        return value

    def _resolve_numeric_arg(self, d, node, call, args, arg_key):
        if node is None:
            self._numeric_default(d, args, arg_key)
            return
        t = node.get('type')
        if t == K.String:
            self._push_diag("S001", node, "String literal not allowed for numeric parameter '" + d.name
                            + "' - strings are only valid for type: \"string\" parameters")
            args[arg_key] = self._default_arg(d)
            return
        if t == K.Number or t == K.Boolean:
            value = (1 if node['value'] else 0) if t == K.Boolean else node['value']
            if d.type == 'int':
                args[arg_key] = self._coerce_discrete_int_arg(value, d, node, call)
                return
            clamped = self._clamp(value, d)
            if clamped != value:
                self._push_diag("S002", node, "Argument out of range for '" + d.name + "' in " + call['name']
                                + "() (got " + _jsnum(value) + ", clamped to " + _jsnum(clamped) + ")")
            args[arg_key] = self._part_value(node, clamped)
            return
        if t == K.Func:
            raise UnsupportedDsl("Func numeric params ((state)=>...) are not implemented in the first-cut "
                                 "DSL frontend (reference/02 §6.10).")
        if t == K.Random:
            # This resolver has no `resolving` parameter; start a fresh let
            # chain instead of referencing an undefined name (NameError used
            # to abort compile_dsl for any Random in a scalar numeric slot).
            mapped = dict(node)
            mapped['args'] = [self._substitute(a, None) for a in (node.get('args') or [])]
            if node.get('kwargs') is not None:
                mapped['kwargs'] = {
                    k: self._substitute(val, None) for k, val in node['kwargs'].items()
                }
            return mapped
        # A deferred K.Binary / K.Unary with no random call left in it reaches
        # here (e.g. the parser's unfolded `x % 0`, W26 D25.4): it has no
        # numeric value, so it falls through to the generic S002 + numeric
        # default below, the same contract as any other non-number.
        if t in _AUTOMATION_FIELDS:
            args[arg_key] = self._compile_automation_descriptor(node)
            return
        if t == K.Member:
            cur = self._resolve_enum_number(node['path'])
            if cur is not None:
                if d.type == 'int':
                    args[arg_key] = self._coerce_discrete_int_arg(cur, d, node, call)
                    return
                v = self._clamp(cur, d)
                if v != cur:
                    self._push_diag("S002", node, "Argument out of range for '" + d.name + "' in " + call['name']
                                    + "() (got " + _jsnum(cur) + ", clamped to " + _jsnum(v) + ")")
                args[arg_key] = v
            else:
                self._push_diag("S001", node, "Cannot resolve enum value for '" + d.name + "': '"
                                + ".".join(node['path']) + "'")
                args[arg_key] = self._default_arg(d)
            return
        if t == K.Ident and node['name'] in _STATE_VALUES:
            raise UnsupportedDsl("state-value numeric params (time/frame/...) are not implemented in the "
                                 "first-cut DSL frontend (reference/02 §6.10).")
        if t == K.Ident and d.enum is not None:
            prefix = enum_paths.normalize_member_path(d.enum)
            path = (list(prefix) + [node['name']]) if prefix is not None else [node['name']]
            resolved = self._resolve_enum_number(path)
            if resolved is not None:
                args[arg_key] = (self._coerce_discrete_int_arg(resolved, d, node, call)
                                 if d.type == 'int' else self._clamp(resolved, d))
            else:
                self._push_diag("S003", node)
                args[arg_key] = self._default_arg(d)
            return
        if t == K.Ident and d.choices is not None:
            if node['name'] in d.choices:
                choice_val = d.choices[node['name']]
                args[arg_key] = (self._coerce_discrete_int_arg(choice_val, d, node, call)
                                 if d.type == 'int' else self._clamp(choice_val, d))
            else:
                self._push_diag("S003", node)
                args[arg_key] = self._default_arg(d)
            return
        # else: defaultFrom or default
        if t == K.Ident and node['name'] not in _STATE_VALUES:
            self._push_diag("S003", node)
        elif t != K.Ident:
            self._push_diag("S002", node, "Argument out of range for '" + d.name + "' in " + call['name'] + "()")
        self._numeric_default(d, args, arg_key)

    def _numeric_default(self, d, args, arg_key):
        if d.default_from is not None and d.default_from in args:
            args[arg_key] = args[d.default_from]
        else:
            args[arg_key] = self._default_arg(d)

    # 6.11-6.13 recursive osc()/midi()/audio() runtime descriptors.
    def _resolve_automation_enum(self, node, enum_name, fallback, valid_values,
                                 descriptor_name, field_name):
        resolved = None
        if node is not None and node.get('type') == K.Number:
            resolved = node.get('value')
        elif node is not None and node.get('type') == K.Member:
            resolved = self._resolve_enum_number(node.get('path'))
        elif node is not None and node.get('type') == K.Ident:
            resolved = self._resolve_enum_number([enum_name, node.get('name')])
        if (isinstance(resolved, (int, float)) and not isinstance(resolved, bool)
                and math.isfinite(resolved) and float(resolved).is_integer()
                and resolved in valid_values):
            return resolved
        if node is not None and node.get('type') == K.String:
            self._push_diag('S001', node, 'String literal not allowed for %s() %s' % (
                descriptor_name, field_name))
        else:
            message = ('audio() band must resolve to an integer from 0 to 4 (got %s)' % resolved
                       if descriptor_name == 'audio' and field_name == 'band'
                       else '%s() %s must resolve to a supported enum value' % (
                           descriptor_name, field_name))
            self._push_diag('S002', node, message)
        return fallback

    def _resolve_automation_string(self, node, descriptor_name, field_name):
        if node is None:
            return _UNDEF
        allowlist_key = '%s.%s' % (descriptor_name, field_name)
        if allowlist_key not in _ALLOWED_STRING_PARAMS:
            self._push_diag('S001', node, "String parameter '%s' is not allowlisted" % allowlist_key)
            return _UNDEF
        if node.get('type') != K.String:
            self._push_diag('S001', node, '%s() %s requires a quoted string' % (
                descriptor_name, field_name))
            return _UNDEF
        if len(node.get('value', '')) == 0:
            self._push_diag('S001', node, '%s() %s must not be empty' % (
                descriptor_name, field_name))
            return _UNDEF
        return _decode_json_string_literal_content(node['value'])

    def _resolve_automation_number(self, node, descriptor_name, field_name, fallback,
                                   *, allow_boolean=False, allow_automation=False,
                                   allow_member=True, clamp01=False, integer=False,
                                   minimum=None, maximum=None, depth=0, invalid_flag=None):
        def reject(code, message):
            if invalid_flag is not None:
                invalid_flag[0] = True
            self._push_diag(code, node, message)
            return fallback

        if node is None:
            return fallback
        node_type = node.get('type')
        if node_type == K.Number:
            value = node.get('value')
        elif allow_boolean and node_type == K.Boolean:
            value = 1 if node.get('value') else 0
        elif allow_member and node_type == K.Member:
            value = self._resolve_enum_number(node.get('path'))
        elif allow_automation and node_type in _AUTOMATION_FIELDS:
            value = self._compile_automation_descriptor(node, depth + 1)
            if isinstance(value, dict) and value.get('_invalid') and invalid_flag is not None:
                invalid_flag[0] = True
            return value
        elif node_type == K.String:
            return reject('S001', 'String literal not allowed for %s() %s' % (
                descriptor_name, field_name))
        elif node_type == K.Ident:
            return reject('S003', "Undefined automation source '%s' for %s() %s" % (
                node.get('name'), descriptor_name, field_name))
        else:
            suffix = ' or automation source' if allow_automation else ''
            return reject('S002', '%s() %s must be a number%s' % (
                descriptor_name, field_name, suffix))
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value)):
            return reject('S002', '%s() %s must resolve to a finite number' % (
                descriptor_name, field_name))
        if integer and not float(value).is_integer():
            return reject('S002', '%s() %s must be an integer' % (
                descriptor_name, field_name))
        if minimum is not None and value < minimum:
            return reject('S002', '%s() %s must be at least %s (got %s)' % (
                descriptor_name, field_name, _literal_text(minimum), _literal_text(value)))
        if maximum is not None and value > maximum:
            return reject('S002', '%s() %s must be at most %s (got %s)' % (
                descriptor_name, field_name, _literal_text(maximum), _literal_text(value)))
        return _clamp01(value) if clamp01 else value

    def _compile_automation_descriptor(self, node, depth=0):
        if depth > _MAX_AUTOMATION_DEPTH:
            self._push_diag('S001', node, 'Automation nesting exceeds the maximum depth of %d'
                            % _MAX_AUTOMATION_DEPTH)
            return 0
        node_type = node.get('type')
        if node_type == K.Oscillator:
            value = {
                'type': 'Oscillator',
                'oscType': self._resolve_automation_enum(
                    node.get('oscType'), 'oscKind', 0, set(range(7)), 'osc', 'type'),
                'min': self._resolve_automation_number(
                    node.get('min'), 'osc', 'min', 0, allow_boolean=True,
                    allow_automation=True, clamp01=True, depth=depth),
                'max': self._resolve_automation_number(
                    node.get('max'), 'osc', 'max', 1, allow_boolean=True,
                    allow_automation=True, clamp01=True, depth=depth),
                'speed': self._resolve_automation_number(
                    node.get('speed'), 'osc', 'speed', 1, allow_boolean=True,
                    allow_automation=True, depth=depth),
                'offset': self._resolve_automation_number(
                    node.get('offset'), 'osc', 'offset', 0, allow_boolean=True,
                    allow_automation=True, depth=depth),
                'seed': self._resolve_automation_number(
                    node.get('seed'), 'osc', 'seed', 1, allow_boolean=True,
                    allow_automation=True, depth=depth),
                '_ast': node,
            }
        elif node_type == "Midi":
            mode = self._resolve_automation_enum(
                node.get("mode"), "midiMode", 4, set(range(11)), "midi", "mode",
            )
            has_zone = node.get("zone") is not None
            zone = self._resolve_automation_enum(
                node.get("zone"), "midiZone", _UNDEF, {0, 1}, "midi", "zone",
            ) if has_zone else _UNDEF
            selection_invalid = [has_zone and zone is _UNDEF]
            members = _UNDEF
            if node.get("members") is not None:
                members = self._resolve_automation_number(
                    node["members"], "midi", "members", _UNDEF,
                    integer=True, minimum=1, maximum=15, allow_member=False,
                    invalid_flag=selection_invalid, depth=depth,
                )
                if not has_zone:
                    selection_invalid[0] = True
            if has_zone and node.get("channel") is not None:
                selection_invalid[0] = True
            channel_invalid = [False]
            channel = _UNDEF if has_zone else self._resolve_automation_number(
                node.get("channel"), "midi", "channel", 1,
                integer=True, minimum=1, maximum=16,
                allow_member=False, invalid_flag=channel_invalid, depth=depth,
            )
            cc_invalid = [False]
            cc = _UNDEF
            if node.get("cc") is not None or mode in (5, 6):
                cc = self._resolve_automation_number(
                    node.get("cc"), "midi", "cc", 1,
                    integer=True, minimum=0, maximum=31 if mode == 6 else 127,
                    allow_member=False, invalid_flag=cc_invalid, depth=depth,
                )
            nrpn = _UNDEF
            if node.get("nrpn") is not None or mode == 7:
                if node.get("nrpn") is None:
                    self._push_diag("S002", node, "midi() nrpn mode requires a parameter number")
                    selection_invalid[0] = True
                nrpn = self._resolve_automation_number(
                    node.get("nrpn"), "midi", "nrpn", _UNDEF,
                    integer=True, minimum=0, maximum=16382, allow_member=False,
                    invalid_flag=selection_invalid, depth=depth,
                )
            value = {
                "type": "Midi",
                "mode": mode,
                "min": self._resolve_automation_number(
                    node.get("min"), "midi", "min", 0,
                    allow_boolean=True, allow_automation=True, clamp01=True, depth=depth,
                ),
                "max": self._resolve_automation_number(
                    node.get("max"), "midi", "max", 1,
                    allow_boolean=True, allow_automation=True, clamp01=True, depth=depth,
                ),
                "sensitivity": self._resolve_automation_number(
                    node.get("sensitivity"), "midi", "sensitivity", 1,
                    allow_boolean=True, allow_automation=True,
                    depth=depth,
                ),
                "_ast": node,
            }
            for field_name, field_value in (("channel", channel), ("cc", cc),
                                            ("nrpn", nrpn), ("zone", zone),
                                            ("members", members)):
                if field_value is not _UNDEF:
                    value[field_name] = field_value
            if selection_invalid[0] or channel_invalid[0] or cc_invalid[0]:
                value["_invalid"] = True
            for field_name in ("name", "id"):
                string_value = self._resolve_automation_string(
                    node.get(field_name), "midi", field_name
                )
                if string_value is not _UNDEF:
                    value[field_name] = string_value
        elif node_type == K.Audio:
            min_invalid = [False]
            max_invalid = [False]
            channel_invalid = [False]
            band = self._resolve_automation_enum(
                node.get('band'), 'audioBand', _UNDEF, set(range(5)), 'audio', 'band')
            minimum_value = self._resolve_automation_number(
                node.get('min'), 'audio', 'min', 0, allow_automation=True,
                allow_member=False, clamp01=True, depth=depth, invalid_flag=min_invalid)
            maximum_value = self._resolve_automation_number(
                node.get('max'), 'audio', 'max', 1, allow_automation=True,
                allow_member=False, clamp01=True, depth=depth, invalid_flag=max_invalid)
            channel = _UNDEF
            channel_node = node.get('channel')
            if channel_node is not None:
                channel_value = channel_node.get('value')
                if (channel_node.get('type') == K.Number
                        and isinstance(channel_value, (int, float))
                        and not isinstance(channel_value, bool)
                        and math.isfinite(channel_value)
                        and float(channel_value).is_integer() and 1 <= channel_value <= 32):
                    channel = channel_value
                else:
                    channel_invalid[0] = True
                    if channel_node.get('type') == K.String:
                        self._push_diag('S001', channel_node,
                                        'String literal not allowed for audio() channel')
                    else:
                        got = channel_node.get(
                            'value', channel_node.get('name', channel_node.get('type')))
                        if isinstance(got, bool):
                            got = 'true' if got else 'false'
                        self._push_diag('S002', channel_node,
                                        'audio() channel must be a positive integer from 1 to 32 (got %s)' % _literal_text(got))
            name = self._resolve_automation_string(node.get('name'), 'audio', 'name')
            identity = self._resolve_automation_string(node.get('id'), 'audio', 'id')
            value = {
                'type': 'Audio',
                'min': minimum_value,
                'max': maximum_value,
                '_invalid': (band is _UNDEF or min_invalid[0] or max_invalid[0]
                             or channel_invalid[0]
                             or (node.get('name') is not None and name is _UNDEF)
                             or (node.get('id') is not None and identity is _UNDEF)),
                '_ast': node,
            }
            if band is not _UNDEF:
                value['band'] = band
            if channel is not _UNDEF:
                value['channel'] = channel
            if name is not _UNDEF:
                value['name'] = name
            if identity is not _UNDEF:
                value['id'] = identity
        else:
            return 0
        if node.get('_varRef'):
            value['_varRef'] = node['_varRef']
        return value

    # --- helpers --------------------------------------------------------

    @staticmethod
    def _clamp(value, d):
        comparable = 0 if value is None else value
        if d.has_min and comparable < d.min:
            return d.min
        if d.has_max and comparable > d.max:
            return d.max
        return value

    @staticmethod
    def _default_arg(d, fallback_array=None):
        dv = d.default
        if dv is None:
            return list(fallback_array) if fallback_array is not None else None
        if isinstance(dv, bool):
            return dv
        if isinstance(dv, (int, float)):
            return dv
        if isinstance(dv, str):
            return dv
        if isinstance(dv, list):
            return [e if (isinstance(e, (int, float)) and not isinstance(e, bool)) else 0 for e in dv]
        return None

    @staticmethod
    def _default_bool(d):
        dv = d.default
        if isinstance(dv, bool):
            return dv
        if isinstance(dv, (int, float)):
            return dv != 0
        return False

    @staticmethod
    def _default_string(d):
        return d.default if isinstance(d.default, str) else None

    @staticmethod
    def _default_surface(d, kind):
        return {'kind': kind, 'name': d.default} if isinstance(d.default, str) else None

    @staticmethod
    def _to_surface(node):
        if node is None or not isinstance(node, dict):
            return None
        t = node.get('type')
        if t == K.OutputRef:
            return {'kind': 'output', 'name': node['name']}
        if t == K.SourceRef:
            return {'kind': 'source', 'name': node['name']}
        if t == K.XyzRef:
            return {'kind': 'xyz', 'name': node['name']}
        if t == K.VelRef:
            return {'kind': 'vel', 'name': node['name']}
        if t == K.RgbaRef:
            return {'kind': 'rgba', 'name': node['name']}
        if t == K.MeshRef:
            return {'kind': 'mesh', 'name': node['name']}
        if t == K.Ident and node['name'] == "none":
            return {'kind': 'output', 'name': 'none'}
        if t == K.Ident and node['name'] in _STATE_SURFACES:
            return {'kind': 'state', 'name': node['name']}
        return None

    def _call_to_surface(self, node):
        if node is None:
            return None
        if node.get('type') == K.Chain and len(node['chain']) == 1:
            return self._call_to_surface(node['chain'][0])
        if node.get('type') != K.Call or node['name'] not in _SURFACE_PASSTHROUGH_CALLS:
            return None
        target = node['args'][0] if node['args'] else None
        if target is None and node.get('kwargs') is not None:
            target = node['kwargs'].get('tex')
        return self._to_surface(target) if target is not None else None

    @staticmethod
    def _surface_name(n):
        if n is None:
            return None
        t = n.get('type')
        if t in (K.SourceRef, K.VolRef, K.GeoRef, K.XyzRef, K.VelRef, K.RgbaRef, K.MeshRef, K.OutputRef):
            return n['name']
        if t == K.Ident:
            return n['name']
        return None

    @staticmethod
    def _make_3d_ref(n, default_kind, ref_kind):
        name = _Validator._surface_name(n)
        if name is None:
            return None
        if _Validator._is_reserved_3d_name(name, default_kind):
            return None
        if default_kind == "vol":
            kind = "vol" if (n.get('type') == ref_kind) else "tex3d"
        else:
            kind = "geo"
        return {'kind': kind, 'name': name}

    @staticmethod
    def _is_reserved_3d_name(name, lane):
        """Reject names that must not become a raw (non-VolRef) 3D target.

        reference/03 §5 `resolveGlobalSurfaceRef` only rewrites
        o/vol/geo/xyz/vel/rgba 0-7 (plus `none`/`global_*`); any other string
        stays literal, and reference/02 §5.1 builds `{kind:'tex3d', name}` for a
        non-VolRef tex3d. A literal that collides with a compiler-owned surface
        (`feedback`, `selfTex`, `inputTex3d`, an out-of-range `vol8`, a 2D
        `o0`, a state surface, ...) would silently rebind a feedback/global
        texture, so those names are rejected instead of bound. An ordinary
        identifier (`myVol`) is NOT reserved: reference/02 §5.1 leaves it
        `kind:'tex3d'` and reference/03 §4.1 uses `tex3d.name` directly.
        """
        if name == "none":
            return False
        if _Validator._matches_pattern(name, lane):
            return False
        if name in _STATE_SURFACES or name in _RESERVED_3D_SURFACE_NAMES:
            return True
        if name.startswith("global_"):
            return True
        if (name.startswith("temp") and len(name) > 4 and name[4:].isdigit()):
            return True
        for prefix in _SURFACE_REF_PREFIXES:
            if (name.startswith(prefix) and len(name) > len(prefix)
                    and name[len(prefix)].isdigit()):
                return True
        return False

    @staticmethod
    def _matches_pattern(name, prefix):
        if name is None or len(name) != len(prefix) + 1:
            return False
        if not name.startswith(prefix):
            return False
        dd = name[len(prefix)]
        return '0' <= dd <= '7'


def _clamp01(x):
    return max(0, min(1, x))


def _jsnum(v):
    """Format a number like JS String(n) for diagnostic messages (12.0 -> '12').

    Python's `str(float)` does NOT agree with `String(n)` on the switch points:
    it stays decimal below 1e-4 and goes exponential from 1e16 up, while JS is
    decimal for 1e-6 <= |v| < 1e21 and exponential outside that. Diagnostic
    text has to match the reference verbatim, so re-render the shortest
    round-trip digits (`repr`) using the ECMAScript Number::toString rules.
    """
    if v is None:
        return 'null'
    if isinstance(v, float) and not math.isfinite(v):
        return 'NaN' if math.isnan(v) else ('Infinity' if v > 0 else '-Infinity')
    if not isinstance(v, float):
        return str(v)
    if v == 0:
        return '0'  # String(-0) is '0'; the sign of zero is not printed
    sign = '-' if v < 0 else ''
    # repr() already yields the shortest string that round-trips, as either
    # `ddd`, `d.ddd` or `d.ddd[e[+-]xx]`.
    mantissa, _, exponent = repr(abs(v)).partition('e')
    exp10 = int(exponent) if exponent else 0
    whole, _, fraction = mantissa.partition('.')
    digits = (whole + fraction).lstrip('0')
    # n is the decimal point position: value == 0.<digits> * 10**n.
    if whole.lstrip('0'):
        n = len(whole) + exp10
    else:
        n = -(len(fraction) - len(fraction.lstrip('0'))) + exp10
    digits = digits.rstrip('0') or '0'
    k = len(digits)
    if k <= n <= 21:
        return sign + digits + '0' * (n - k)
    if 0 < n <= 21:
        return sign + digits[:n] + '.' + digits[n:]
    if -6 < n <= 0:
        return sign + '0.' + '0' * (-n) + digits
    head = digits[0] + ('.' + digits[1:] if k > 1 else '')
    return sign + head + 'e' + ('+' if n - 1 >= 0 else '-') + str(abs(n - 1))
