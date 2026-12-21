"""validator.py — semantic analysis: AST -> flattened plans. Port of hlsl Compiler/Lang/Validator.cs
(shaders/src/lang/validator.js, reference/02).

Produces `{plans, diagnostics, render, searchNamespaces}` where each plan is
`{chain:[step], write, write3d, final, states}` and each step is
`{op, args, from, temp[, builtin]}`. Step args are NATIVE values (number / bool / [r,g,b] /
{kind,name} surface / oscillator config) — the C# ArgValue/StepArgs/JsonValue ceremony collapses
to Python dicts; Clone is `_clone`, the reference's structural `clone` (validator.js), which
preserves non-finite numbers and undefined-valued members; `_json_roundtrip` applies the
reference dump tool's outer `JSON.stringify` mapping, which maps a non-finite number to null.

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

from . import enum_paths
from . import enums
from .ast import NodeKind as K


def _is_finite_number(value):
    """Match the reference's `Number.isFinite`: a number, not a boolean, and finite."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _literal_text(value):
    """Match JavaScript's literal display in automation diagnostics."""
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, float):
        if math.isnan(value):
            return 'NaN'
        if math.isinf(value):
            return 'Infinity' if value > 0 else '-Infinity'
        if value.is_integer():
            return str(int(value))
    return str(value)


def _clone(value):
    """The reference's deep clone: validator.js `clone(node)`.

    A structural copy: dicts/lists clone recursively and every leaf passes
    through unchanged, so a non-finite float keeps -0, NaN or Infinity and a
    None member keeps its key — nothing is coerced to null and no member is
    dropped. The values the reference dump maps to null are canonicalized
    separately by `_json_roundtrip` on the returned plans.
    """
    if isinstance(value, dict):
        return {k: _clone(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clone(v) for v in value]
    return value


def _json_roundtrip(value):
    """The reference dump tool's outer `JSON.stringify` on the compile result.

    Diffs against the reference goldens are JSON comparisons, so the values
    JSON.stringify maps to null must map to None here: a non-finite
    float becomes None, a tuple (not a JSON type) becomes a list, and
    dicts/lists/str/int/bool/None clone recursively with their identity
    replaced. The let/symbol clone that feeds substitution is `_clone`,
    which preserves non-finite values instead.
    """
    if isinstance(value, dict):
        return {k: _json_roundtrip(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_roundtrip(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


class UnsupportedDsl(Exception):
    """A DSL feature not implemented in this first-cut frontend. Never silently wrong."""


_STATE_SURFACES = frozenset(['time', 'frame', 'mouse', 'resolution', 'seed', 'a'])
_STATE_VALUES = frozenset([
    'time', 'frame', 'mouse', 'resolution', 'seed', 'a', 'u1', 'u2', 'u3', 'u4',
    's1', 's2', 'b1', 'b2', 'a1', 'a2', 'deltaTime',
])
_AUTOMATION_FIELDS = {
    K.Oscillator: ('oscType', 'min', 'max', 'speed', 'offset', 'seed'),
    K.Midi: ('channel', 'mode', 'min', 'max', 'sensitivity', 'name', 'id', 'cc', 'nrpn', 'zone', 'members'),
    K.Audio: ('band', 'min', 'max', 'channel', 'name', 'id'),
}
_MAX_AUTOMATION_DEPTH = 8
_UNDEF = object()
_ALLOWED_STRING_PARAMS = frozenset([
    'text.text', 'text.font', 'text.justify', 'text.style',
    'midi.name', 'midi.id', 'audio.name', 'audio.id',
])
_SURFACE_PASSTHROUGH_CALLS = frozenset(['read'])

from . import diagnostics as _diag  # noqa: E402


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


def validate(ast, registry):
    return _Validator(registry)._run(ast)


class _Validator:
    def __init__(self, reg):
        self._reg = reg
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

    def _run(self, ast):
        render = ast['render']['name'] if ast.get('render') else None
        ns_meta = ast.get('namespace')
        self._search_order = ns_meta.get('searchOrder') if ns_meta else None
        if not self._search_order:
            raise Exception("Missing required 'search' directive. Every program must start with "
                            "'search <namespace>, ...' to specify namespace search order.")

        plans = []
        # Statements compile in order. Each one sees the lets written before
        # it, and the latest assignment of a name wins. Lets that come after
        # the last statement are still declared, so their own checks run.
        self._top_level_vars = ast.get('vars') or []
        self._next_var = 0
        self._pending_lets = set()
        statements = ast.get('plans') or []
        for index in range(len(statements)):
            self._declare_vars_before(index)
            p = self._compile_stmt(statements[index])
            if p is not None:
                plans.append(p)
        self._declare_vars_before(float('inf'))

        return {
            'plans': plans,
            'diagnostics': self._diagnostics,
            'render': render,
            'searchNamespaces': list(self._search_order),
        }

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
        value = node.get('value')
        # JavaScript falsiness: NaN is falsy, so a Number node holding NaN
        # has no identifier and falls through to the type bracket below.
        if value and not (isinstance(value, float) and math.isnan(value)):
            return _literal_text(value)
        return "[" + str(t) + "]"

    # --- vars / symbols (reference/02 §3) -------------------------------

    def _declare_var(self, v):
        expr = self._substitute(_clone(v['expr']), [v['name']])
        if expr is not None and self._is_starter_chain(expr):
            head = self._first_chain_call(expr)
            if head is not None:
                self._push_diag("S006", head)
        if expr is None or (expr.get('type') == K.Ident and expr['name'] in ('null', 'undefined')):
            self._push_diag("S004", v)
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
            result = self._substitute(
                _clone(self._symbols[node['name']]), resolving + [node['name']]
            )
            if result is not None:
                self._set_var_ref(result, node['name'])
            return result
        if t in _AUTOMATION_FIELDS:
            mapped = dict(node)
            for field_name in _AUTOMATION_FIELDS[t]:
                if field_name in node:
                    mapped[field_name] = self._substitute(node[field_name], resolving)
            return mapped
        if t == K.Chain:
            return {'type': K.Chain, 'chain': [
                self._substitute(entry, resolving) for entry in node['chain']]}
        if t == K.Call:
            mapped = {'type': K.Call, 'name': node['name'],
                      'args': [self._substitute(a, resolving) for a in node['args']]}
            if node.get('loc') is not None:
                mapped['loc'] = node['loc']
            if node.get('positionalsByIndex') is not None:
                mapped['positionalsByIndex'] = node['positionalsByIndex']
            if node.get('namespace') is not None:
                mapped['namespace'] = node['namespace']
            if node.get('kwargs') is not None:
                mapped['kwargs'] = {
                    k: self._substitute(val, resolving) for k, val in node['kwargs'].items()
                }
            return self._resolve_call(mapped)
        return node

    @staticmethod
    def _set_var_ref(n, name):
        n['_varRef'] = name

    def _resolve_call(self, call):
        name = call['name']
        if name in self._symbols:
            val = self._symbols[name]
            vt = val.get('type')
            if vt == K.Ident:
                return dict(call, name=val['name'])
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
                if merged_kw is not None and merged_args:
                    has_bound_keyword = any(key not in ('_skip', '_id')
                                            for key in (val.get('kwargs') or {}))
                    merged['positionalsByIndex'] = {
                        'colorSplatLimit': (val.get('positionalsByIndex', {}).get(
                            'colorSplatLimit', len(val['args']))
                            if has_bound_keyword else len(merged_args))}
                location = call.get('loc') or val.get('loc')
                if location is not None:
                    merged['loc'] = location
                if merged_kw is not None:
                    merged['kwargs'] = merged_kw
                nsv = call.get('namespace') or val.get('namespace')
                if nsv is not None:
                    merged['namespace'] = nsv
                return merged
        return call

    @staticmethod
    def _keep_element_id(node, args):
        if (isinstance(node, dict) and node.get('type') == K.String
                and '_varRef' not in node
                and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', node['value'])):
            args['_id'] = node['value']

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

    def _compile_stmt(self, stmt):
        t = stmt.get('type')
        if t == K.IfStmt:
            raise UnsupportedDsl("if/elif/else branches are not implemented in the first-cut DSL "
                                 "frontend (reference/02 §4.1).")
        if t in (K.Break, K.Continue, K.Return):
            raise UnsupportedDsl("break/continue/return are not implemented in the first-cut DSL "
                                 "frontend (reference/02 §4).")
        if t is None and 'chain' in stmt:  # chain-statement wrapper (no `type`)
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

    def _process_chain(self, chain, calls, input_, allow_starterless, write_name):
        current = input_
        for original in calls:
            t = original.get('type')

            # read() builtin (reference/02 §5.1)
            if t == K.Read:
                if current is not None:
                    self._push_diag("S001", original, "read() is a starter node and cannot be chained "
                                    "inline. Use standalone read() to start a new chain.")
                    continue
                surface = self._to_surface(original.get('surface'))
                if surface is None:
                    self._push_diag("S001", original, "read() requires a valid surface reference")
                    continue
                rd_idx = self._temp_index
                self._temp_index += 1
                rd_args = {'tex': surface}
                self._keep_element_id(original.get('_id'), rd_args)
                if original.get('_skip'):
                    rd_args['_skip'] = True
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
                self._keep_element_id(original.get('_id'), rd3_args)
                if original.get('_skip'):
                    rd3_args['_skip'] = True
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
                self._keep_element_id(original.get('_id'), wr_args)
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
                self._keep_element_id(original.get('_id'), wr3_args)
                chain.append(self._step('_write3d', wr3_args, current, wr3_idx,
                                        builtin=True, comments=original.get('leadingComments')))
                current = wr3_idx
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
            call = self._resolve_call(dict(original))

            ns = call.get('namespace')
            search_order = ns['searchOrder'] if (ns is not None and ns.get('searchOrder')) else self._search_order
            candidates = []
            if ns is not None and ns.get('resolved') is not None:
                candidates.append(ns['resolved'] + "." + call['name'])
            for nsx in search_order:
                candidates.append(nsx + "." + call['name'])
            op_name = None
            spec = None
            for cand in candidates:
                s = self._reg.get_op(cand)
                if s is not None:
                    op_name = cand
                    spec = s
                    break
            if spec is None:
                self._push_diag("S001", original, "Unknown effect: '" + call['name'] + "'")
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

            is_starter = self._reg.is_starter_op(op_name)
            starterless_root = current is None
            allow_passthrough_root = allow_starterless and op_name in _SURFACE_PASSTHROUGH_CALLS
            if starterless_root and not is_starter and not allow_passthrough_root:
                self._push_diag("S005", original)
                continue
            starter_has_input = is_starter and current is not None
            from_input = None if starter_has_input else current
            if starter_has_input:
                self._push_diag("S005", original)

            args = {}
            # Resolve deprecated param aliases (reference validator.js: S007) before
            # arg processing so an aliased kwarg validates against its current name.
            kw = call.get('kwargs')
            if kw:
                for alias_warning in self._reg.resolve_param_aliases(op_name, kw):
                    self._push_diag("S007", call, alias_warning)
            arg_sources = self._resolve_args(chain, spec, call, op_name, original, args, write_name)

            idx = self._temp_index
            self._temp_index += 1
            step = self._step(op_name, args, from_input, idx,
                              comments=original.get('leadingComments'))
            if arg_sources is not None:
                step['argSources'] = arg_sources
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

    def _resolve_args(self, chain, spec, call, op_name, original, args, write_name):
        kw = call.get('kwargs')
        seen = set()
        spec_args = spec.args
        # Sidecar map remembering the source form of each arg (e.g. 'array' when the source was a
        # literal `[…]`). Stays None until something sets a form, so existing programs add no new
        # step keys (reference/02 §6; validator.js argSources). The reference unparser uses it to
        # round-trip `[…]` literals.
        arg_sources = None

        color_splat_limit = call.get('positionalsByIndex', {}).get('colorSplatLimit', math.inf)
        splat_values = {}
        i = 0
        while i < len(spec_args):
            d = spec_args[i]
            if (i < color_splat_limit and d.type != 'color' and d.name == 'r'
                    and i + 2 < len(spec_args) and spec_args[i + 1].name == 'g'
                    and spec_args[i + 2].name == 'b'):
                positional = self._substitute(call['args'][i]) if i < len(call['args']) else None
                if positional is not None and positional.get('type') == K.Color:
                    splat_values = dict(zip(('r', 'g', 'b'), positional['value'][:3]))
            if kw is not None and d.name in kw:
                node = kw[d.name]
            elif d.name in splat_values:
                args[d.name] = splat_values[d.name]
                i += 1
                continue
            elif i < len(call['args']):
                node = call['args'][i]
            else:
                node = None
            node = self._substitute(node)
            arg_key = d.name

            if kw is not None and d.name in kw:
                seen.add(d.name)

            if (node is not None and node.get('type') == K.Chain
                    and any(entry.get('type') != K.Call for entry in node['chain'])):
                self._push_diag('S001', node['chain'][0],
                                "Chain for argument '%s' in %s() may contain only effect calls" % (
                                    d.name, call['name']))
                args[arg_key] = None
                i += 1
                continue

            # array literal (reference/02 §6)
            if node is not None and node.get('type') == K.ArrayLiteral:
                value = []
                non_finite = False
                for el in node['elements']:
                    if el.get('type') == K.Number:
                        if not _is_finite_number(el['value']):
                            self._push_diag("S002", el, "Argument out of range for '" + d.name
                                            + "' in " + call['name'] + "() (got " + _jsnum(el['value'])
                                            + ", requires a finite number)")
                            non_finite = True
                        else:
                            value.append(el['value'])
                    else:
                        self._push_diag("S002", el, "Array element must be a number for '" + d.name
                                        + "' in " + call['name'] + "()")
                        value.append(0)
                if non_finite:
                    args[arg_key] = list(d.default) if isinstance(d.default, list) else d.default
                else:
                    args[arg_key] = value
                    if arg_sources is None:
                        arg_sources = {}
                    arg_sources[arg_key] = 'array'
                i += 1
                continue

            ty = d.type
            if ty == "surface":
                self._resolve_surface_arg(chain, d, node, call, args, arg_key, write_name)
            elif (node is not None and node.get('type') == K.Call
                  and len(node.get('args') or []) == (3 if node.get('name') == 'vec3' else 4)
                  and ty == "color" and not node.get('kwargs')
                  and node.get('name') in ("vec3", "vec4")):
                # Color constructors preserve the supplied components,
                # independently of the parameter's default length.
                # Invalid constructor arity takes the branches below.
                self._resolve_vec_components_arg(d, node, call, args, arg_key)
            elif ty == "color":
                self._resolve_color_arg(d, node, call, args, arg_key)
            elif ty == "vec2":
                self._resolve_vec2_arg(d, node, call, args, arg_key)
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

        if kw is not None and '_id' in kw:
            self._keep_element_id(kw['_id'], args)
            seen.add('_id')

        # _skip meta-arg (reference/02 §6.14)
        if kw is not None and "_skip" in kw:
            skip_node = kw["_skip"]
            args["_skip"] = (skip_node.get('type') == K.Boolean and skip_node.get('value') is True)
            seen.add("_skip")
        # unknown-kwarg sweep (reference/02 §6.14)
        if kw is not None:
            for key in kw:
                if key not in seen:
                    self._push_diag("S001", kw[key], "Unknown argument '" + key + "' for " + call['name'] + "()")
        if len(call['args']) > len(spec_args):
            self._push_diag('S009', call['args'][len(spec_args)],
                            "Too many positional arguments for %s(): '%s' takes %d" % (
                                call['name'], call['name'], len(spec_args)))
        return arg_sources

    # 6.1 surface
    def _resolve_surface_arg(self, chain, d, node, call, args, arg_key, write_name):
        if node is not None and node.get('type') == K.String:
            self._push_diag("S001", node, "String literal not allowed for surface parameter '" + d.name + "'")
            dflt = self._to_surface({'type': K.Ident, 'name': d.default}) if isinstance(d.default, str) else None
            args[arg_key] = dflt
            return
        surf = None
        invalid_starter_chain = False
        starter = self._get_starter_info(node) if node is not None else None

        if node is not None and node.get('type') == K.Read and node.get('surface') is not None:
            surf = self._to_surface(node['surface'])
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
        value = []
        non_finite = False
        for a in node['args']:
            if a.get('type') == K.Number:
                if not _is_finite_number(a['value']):
                    self._push_diag("S002", a, "Argument out of range for '" + d.name + "' in "
                                    + call['name'] + "() (got " + _jsnum(a['value'])
                                    + ", requires a finite number)")
                    non_finite = True
                    value.append(0)
                else:
                    value.append(a['value'])
            else:
                self._push_diag("S002", a, "Argument out of range for '" + d.name + "' in "
                                + call['name'] + "()")
                value.append(0)
        args[arg_key] = (list(d.default) if isinstance(d.default, list) else d.default) if non_finite else value

    def _resolve_color_arg(self, d, node, call, args, arg_key):
        if node is not None and node.get('type') == K.String:
            self._push_diag("S001", node, "String literal not allowed for color parameter '" + d.name + "'")
            args[arg_key] = self._default_arg(d)
            return
        if node is not None and node.get('type') == K.Color:
            args[arg_key] = list(node['value'])
            return
        if node is not None and node.get('type') == K.Ident and node['name'] not in _STATE_VALUES:
            self._push_diag("S003", node)
        elif node is not None and node.get('type'):
            self._push_diag("S002", node, "Argument out of range for '" + d.name + "' in " + call['name'] + "()")
        args[arg_key] = self._default_arg(d)

    # 6.2 vec2
    def _resolve_vec2_arg(self, d, node, call, args, arg_key):
        if node is not None and node.get('type') == K.String:
            self._push_diag("S001", node, "String literal not allowed for vec2 parameter '" + d.name + "'")
            args[arg_key] = self._default_arg(d, [0, 0])
            return
        if (node is not None and node.get('type') == K.Call and node['name'] == 'vec2'
                and not node.get('kwargs') and len(node['args']) == 2):
            value = []
            has_non_finite = False
            for a in node['args']:
                if a.get('type') == K.Number:
                    if not _is_finite_number(a['value']):
                        self._push_diag("S002", a, "Argument out of range for '" + d.name + "' in "
                                        + call['name'] + "() (got " + _jsnum(a['value'])
                                        + ", requires a finite number)")
                        has_non_finite = True
                    else:
                        value.append(a['value'])
                else:
                    self._push_diag("S002", a, "Argument out of range for '" + d.name + "' in "
                                    + call['name'] + "()")
                    value.append(0)
            if has_non_finite:
                value = self._default_arg(d, [0, 0])
            args[arg_key] = value
            return
        if node is not None and node.get('type') == K.Ident and node['name'] not in _STATE_VALUES:
            self._push_diag("S003", node)
        elif node is not None and node.get('type'):
            self._push_diag("S002", node, "Argument out of range for '" + d.name + "' in " + call['name'] + "()")
        args[arg_key] = self._default_arg(d, [0, 0])

    # 6.3 / 6.4 vec3 / vec4
    def _resolve_vec_arg(self, d, node, call, args, arg_key, n):
        vec_name = "vec3" if n == 3 else "vec4"
        fallback = [0, 0, 0] if n == 3 else [0, 0, 0, 1]
        if node is not None and node.get('type') == K.String:
            self._push_diag("S001", node, "String literal not allowed for " + vec_name + " parameter '" + d.name + "'")
            args[arg_key] = self._default_arg(d, fallback)
            return
        if node is not None and node.get('type') == K.Call and node['name'] == vec_name and len(node['args']) == n:
            value = []
            non_finite = False
            for a in node['args']:
                if a.get('type') == K.Number:
                    if not _is_finite_number(a['value']):
                        self._push_diag("S002", a, "Argument out of range for '" + d.name + "' in "
                                        + call['name'] + "() (got " + _jsnum(a['value'])
                                        + ", requires a finite number)")
                        non_finite = True
                    else:
                        value.append(a['value'])
                elif n == 3 and a.get('type') in _AUTOMATION_FIELDS:
                    value.append(self._compile_automation_descriptor(a))
                else:
                    self._push_diag("S002", a, "Argument out of range for '" + d.name + "' in " + call['name'] + "()")
                    value.append(0)
            if non_finite:
                value = self._default_arg(d, fallback)
            args[arg_key] = value
            return
        if node is not None and node.get('type') == K.Color:
            args[arg_key] = [node['value'][k] for k in range(n)]
            return
        if node is not None and node.get('type') == K.Ident and node['name'] not in _STATE_VALUES:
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
            if not _is_finite_number(value):
                self._push_diag("S002", node, "Argument out of range for '" + d.name + "' in " + call['name']
                                + "() (got " + _jsnum(value) + ", requires a finite number)")
                if d.default_from is not None and args.get(d.default_from) is not None:
                    value = args[d.default_from]
                else:
                    value = self._default_arg(d)
            else:
                clamped = self._clamp(value, d)
                if clamped != value:
                    self._push_diag("S002", node, "Argument out of range for '" + d.name + "' in " + call['name']
                                    + "() (got " + _jsnum(value) + ", clamped to " + _jsnum(clamped) + ")")
                value = clamped
            # The reference keeps a let-bound read's variable reference on the
            # resolved value ({_varRef, value}) for unparser round-trip.
            if node.get('_varRef'):
                value = {'_varRef': node['_varRef'], 'value': value}
            args[arg_key] = value
            return
        if t == K.Func:
            raise UnsupportedDsl("Func numeric params ((state)=>...) are not implemented in the first-cut "
                                 "DSL frontend (reference/02 §6.10).")
        if t in _AUTOMATION_FIELDS:
            args[arg_key] = self._compile_automation_descriptor(node)
            return
        if t == K.Member:
            cur = self._resolve_enum_number(node['path'])
            if cur is not None:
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
                args[arg_key] = self._clamp(resolved, d)
            else:
                self._push_diag("S003", node)
                args[arg_key] = self._default_arg(d)
            return
        if t == K.Ident and d.choices is not None:
            if node['name'] in d.choices:
                args[arg_key] = self._clamp(d.choices[node['name']], d)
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
        if value is None:
            # The reference's `clamp(value, min, max)` on null: the `<`/`>`
            # comparisons coerce null to 0; an unclamped null stays null.
            if d.has_min and d.min is not None and 0 < d.min:
                return d.min
            if d.has_max and d.max is not None and 0 > d.max:
                return d.max
            return None
        if d.has_min and value < d.min:
            return d.min
        if d.has_max and value > d.max:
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
        if default_kind == "vol":
            kind = "vol" if (n.get('type') == ref_kind) else "tex3d"
        else:
            kind = "geo"
        return {'kind': kind, 'name': name}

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
    """Format a number like JS String(n) for diagnostic messages (12.0 -> '12')."""
    if v is None:
        return 'null'
    if isinstance(v, float):
        if math.isnan(v):
            return 'NaN'
        if math.isinf(v):
            return 'Infinity' if v > 0 else '-Infinity'
        if v.is_integer():
            return str(int(v))
    return str(v)
