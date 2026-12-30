"""randomize.py — Resolution of the DSL's random constructs.

1:1 port of upstream `shaders/src/lang/randomize.js`.
"""
import math
import re

from . import draws
from .ast import NodeKind as K

RANDOM_FUNCTIONS = frozenset(('rand', 'randInt', 'pick', 'chance', 'randColor', 'choices'))

_SIGNATURES = {
    'rand': ('min', 'max'),
    'randInt': ('min', 'max'),
    'chance': ('p',),
    'randColor': ('h', 's', 'v'),
}

_AUTOMATION_ARGUMENTS = {
    K.Oscillator: {
        'oscType': 'type',
        'min': 'min',
        'max': 'max',
        'speed': 'speed',
        'offset': 'offset',
        'seed': 'seed',
    },
    K.Midi: {
        'channel': 'channel',
        'mode': 'mode',
        'cc': 'cc',
        'nrpn': 'nrpn',
        'zone': 'zone',
        'members': 'members',
        'min': 'min',
        'max': 'max',
        'sensitivity': 'sensitivity',
    },
    K.Audio: {
        'band': 'band',
        'min': 'min',
        'max': 'max',
        'channel': 'channel',
    },
}

_VEC_CALL_RE = re.compile(r'^vec[234]$')
_SOURCE_RANDOM_RE = re.compile(r'(^|[^A-Za-z0-9_.])(rand|randInt|pick|chance|randColor|choices)\s*\(')


class RandomCallError(Exception):
    """Error in a random call, carrying the offending node and diagnostic code."""

    def __init__(self, node, message, code='S012', non_finite=False):
        super().__init__(message)
        self.node = node
        self.code = code
        self.non_finite = non_finite


def _is_vector_call(node):
    return (isinstance(node, dict)
            and node.get('type') == K.Call
            and isinstance(node.get('name'), str)
            and _VEC_CALL_RE.match(node['name']) is not None)


def contains_random(node, active=None):
    """Whether a value expression contains a random call. Stops at Chain."""
    if node is None or not isinstance(node, (dict, list)):
        return False
    if active is None:
        active = set()
    nid = id(node)
    if nid in active:
        return False
    active.add(nid)
    try:
        if isinstance(node, list):
            return any(contains_random(item, active) for item in node)
        t = node.get('type')
        if t == K.Random:
            return True
        if t == K.Binary:
            return contains_random(node.get('left'), active) or contains_random(node.get('right'), active)
        if t == K.Unary:
            return contains_random(node.get('arg'), active)
        if t == K.ArrayLiteral:
            return contains_random(node.get('elements'), active)
        if t == K.Chain:
            return False
        if t == K.Call:
            if not _is_vector_call(node):
                return False
            if contains_random(node.get('args'), active):
                return True
            kw = node.get('kwargs')
            return isinstance(kw, dict) and any(contains_random(v, active) for v in kw.values())
        if isinstance(t, str) and t in _AUTOMATION_ARGUMENTS:
            return any(contains_random(node.get(field), active) for field in _AUTOMATION_ARGUMENTS[t])
        return False
    finally:
        active.discard(nid)


def source_calls_random(src):
    """Whether an arrow-function body text calls a random function."""
    if not isinstance(src, str):
        return False
    return _SOURCE_RANDOM_RE.search(src) is not None


def _number_of(node, what):
    if isinstance(node, dict) and node.get('type') == K.Number:
        return node['value']
    raise RandomCallError(node, f'{what} requires a numeric argument')


def _with_loc(node, source):
    if isinstance(source, dict) and isinstance(source.get('loc'), dict) and isinstance(node, dict) and 'loc' not in node:
        node['loc'] = source['loc']
    return node


def _hex_to_color(hex_str, source):
    value = [
        int(hex_str[1:3], 16) / 255.0,
        int(hex_str[3:5], 16) / 255.0,
        int(hex_str[5:7], 16) / 255.0,
        1.0,
    ]
    return _with_loc({'type': K.Color, 'value': value}, source)


def _bind_arguments(node, names):
    bound = {}
    args = node.get('args') or []
    if len(args) > len(names):
        plural = '' if len(names) == 1 else 's'
        raise RandomCallError(node, f"{node['fn']}() takes at most {len(names)} argument{plural}")
    for i, arg in enumerate(args):
        bound[names[i]] = arg
    for key, value in (node.get('kwargs') or {}).items():
        if key == 'seed':
            continue
        if key not in names:
            raise RandomCallError(node, f"{node['fn']}() has no argument '{key}'")
        if key in bound:
            raise RandomCallError(node, f"'{key}' is passed twice to {node['fn']}()")
        bound[key] = value
    return bound


def _draw_for(node, ctx, path):
    kw = node.get('kwargs')
    if isinstance(kw, dict) and 'seed' in kw:
        own = kw['seed']
        val = own.get('value') if isinstance(own, dict) else None
        if (not isinstance(own, dict)
                or own.get('type') != K.Number
                or isinstance(val, bool)
                or not isinstance(val, (int, float))
                or not math.isfinite(val)
                or not float(val).is_integer()
                or val < 0
                or val > 4294967295):
            code = 'S013' if (isinstance(own, dict) and own.get('type') == K.Random) else 'S012'
            raise RandomCallError(
                own,
                f"{node['fn']}(seed:) must be a whole number from 0 to 4294967295",
                code=code,
            )
        return draws.draw_u32(int(val), draws.PIN_KEY)
    try:
        return draws.draw_u32(ctx['seed'], draws.join_key(ctx.get('key', ''), *path))
    except ValueError as err:
        raise RandomCallError(node, str(err)) from err


def _resolve_choices(node, ctx):
    choices_for = ctx.get('choices_for')
    if choices_for is None:
        raise RandomCallError(node, 'choices() is not available here')
    args = node.get('args') or []
    if len(args) != 2 or node.get('kwargs'):
        raise RandomCallError(node, 'choices(effect, parameter) requires an effect and a parameter')
    names = choices_for(args[0], args[1])
    return [_with_loc({'type': K.Ident, 'name': name}, node) for name in names]


def resolve_random(node, ctx, path=(), active=None):
    """Resolve every random call and deferred arithmetic in a value AST."""
    if node is None or not isinstance(node, dict):
        return node
    if active is None:
        active = set()
    nid = id(node)
    if nid in active:
        raise RandomCallError(node, 'cyclic expression cannot be resolved')
    active.add(nid)
    try:
        t = node.get('type')
        if t == K.Random:
            return _resolve_call(node, ctx, path, active)
        if t == K.Binary:
            op = node.get('op')
            op_label = str(op)
            left = _number_of(
                resolve_random(node.get('left'), ctx, path + (draws.path_operand(0),), active),
                f"'{op_label}'",
            )
            right = _number_of(
                resolve_random(node.get('right'), ctx, path + (draws.path_operand(1),), active),
                f"'{op_label}'",
            )
            if op == '+':
                value = left + right
            elif op == '-':
                value = left - right
            elif op == '*':
                value = left * right
            elif op == '/':
                if right == 0:
                    raise RandomCallError(node, 'division by zero', non_finite=True)
                value = left / right
            elif op == '%':
                # Truncating remainder like JS/Rust `%`, not Python floored `%`.
                # math.fmod() raises ValueError('math domain error') for an
                # infinite dividend, so reject non-finite operands the way the
                # '*' and '/' paths do: a diagnostic, never an escape.
                if right == 0:
                    raise RandomCallError(node, 'modulo by zero', non_finite=True)
                if not math.isfinite(left):
                    raise RandomCallError(node, f"'{op_label}' produced a non-finite number",
                                          non_finite=True)
                value = math.fmod(left, right)
                # fmod() returns NaN for an infinite divisor instead of raising,
                # so keep the shared finite check meaningful: NaN is rejected by
                # the math.isfinite(value) guard below, like '*' and '/'.
            else:
                raise RandomCallError(node, f"unsupported operator '{op_label}'")
            if not math.isfinite(value):
                raise RandomCallError(node, f"'{op_label}' produced a non-finite number", non_finite=True)
            return _with_loc({'type': K.Number, 'value': value}, node)
        if t == K.Unary:
            val = _number_of(
                resolve_random(node.get('arg'), ctx, path + (draws.path_operand(0),), active),
                "'-'",
            )
            return _with_loc({'type': K.Number, 'value': -val}, node)
        if t == K.ArrayLiteral:
            resolved = dict(node)
            resolved['elements'] = [
                resolve_random(e, ctx, path + (draws.path_component(i),), active)
                for i, e in enumerate(node.get('elements') or [])
            ]
            return resolved
        if t == K.Call:
            if not _is_vector_call(node):
                return node
            resolved = dict(node)
            resolved['args'] = [
                resolve_random(a, ctx, path + (draws.path_component(i),), active)
                for i, a in enumerate(node.get('args') or [])
            ]
            if node.get('kwargs') is not None:
                resolved['kwargs'] = {
                    k: resolve_random(v, ctx, path + (draws.path_named(k),), active)
                    for k, v in node['kwargs'].items()
                }
            return resolved
        if isinstance(t, str) and t in _AUTOMATION_ARGUMENTS:
            fields = _AUTOMATION_ARGUMENTS[t]
            resolved = dict(node)
            for field, name in fields.items():
                if field in node and node[field] is not None:
                    resolved[field] = resolve_random(node[field], ctx, path + (draws.path_named(name),), active)
            return resolved
        return node
    finally:
        active.discard(nid)


def _resolve_call(node, ctx, path, active):
    fn = node.get('fn')
    is_shadowed = ctx.get('is_shadowed')
    if is_shadowed is not None and is_shadowed(fn):
        raise RandomCallError(node, f"'{fn}' is a variable here and cannot be called")
    if fn == 'choices':
        _resolve_choices(node, ctx)
        raise RandomCallError(node, 'choices() produced a list where a single value was expected. Wrap it in pick()')
    if fn == 'pick':
        return _resolve_pick(node, ctx, path, active)

    names = _SIGNATURES.get(fn)
    if names is None:
        raise RandomCallError(node, f"unknown random function '{fn}'")
    bound = _bind_arguments(node, names)
    values = {}
    for name in names:
        if name in bound:
            values[name] = resolve_random(bound[name], ctx, path + (draws.path_named(name),), active)
    u = _draw_for(node, ctx, path)
    try:
        if fn == 'rand':
            has_min = 'min' in values
            has_max = 'max' in values
            if has_min != has_max:
                raise RandomCallError(node, 'rand(min, max) requires both bounds or neither')
            if not has_min:
                return _with_loc({'type': K.Number, 'value': draws.rand_from(u)}, node)
            return _with_loc(
                {
                    'type': K.Number,
                    'value': draws.rand_from(
                        u,
                        _number_of(values['min'], 'rand(min, max)'),
                        _number_of(values['max'], 'rand(min, max)'),
                    ),
                },
                node,
            )
        if fn == 'randInt':
            if 'min' not in values or 'max' not in values:
                raise RandomCallError(node, 'randInt(min, max) requires exactly 2 arguments')
            return _with_loc(
                {
                    'type': K.Number,
                    'value': draws.rand_int_from(
                        u,
                        _number_of(values['min'], 'randInt(min, max)'),
                        _number_of(values['max'], 'randInt(min, max)'),
                    ),
                },
                node,
            )
        if fn == 'chance':
            if 'p' not in values:
                raise RandomCallError(node, 'chance(p) requires a probability')
            return _with_loc(
                {
                    'type': K.Boolean,
                    'value': draws.chance_from(u, _number_of(values['p'], 'chance(p)')),
                },
                node,
            )
        given = {}
        for name in names:
            if name in values:
                given[name] = _number_of(values[name], 'randColor()')
        return _hex_to_color(draws.rand_color_from(u, given), node)
    except ValueError as err:
        raise RandomCallError(node, str(err)) from err


def _resolve_pick(node, ctx, path, active):
    kw_names = [k for k in (node.get('kwargs') or {}) if k != 'seed']
    if kw_names:
        raise RandomCallError(node, f"pick() has no argument '{kw_names[0]}'")
    is_shadowed = ctx.get('is_shadowed')
    items = []
    for i, arg in enumerate(node.get('args') or []):
        if isinstance(arg, dict) and arg.get('type') == K.Random and arg.get('fn') == 'choices':
            if is_shadowed is not None and is_shadowed('choices'):
                raise RandomCallError(arg, "'choices' is a variable here and cannot be called")
            items.extend(_resolve_choices(arg, ctx))
        else:
            items.append(resolve_random(arg, ctx, path + (draws.path_arg(i),), active))
    if not items:
        raise RandomCallError(node, 'pick() needs at least one value')
    u = _draw_for(node, ctx, path)
    return items[draws.pick_index(u, len(items))]
