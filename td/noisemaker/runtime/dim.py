"""Dimension resolution — port of reference/04 §9 `resolveDimension`, exact.

A texture dimension (`width`/`height`/`depth`) in the Render Graph JSON is a `Dim`:
a number, the string `"screen"`/`"auto"`, a percent string (`"6.25%"`), or an object
`{param,…}` | `{screenDivide,…}` | `{scale,…}`. The rounding rules are parity-critical
(floor for param/percent/scale, round for screenDivide, normally `max(1, …)`).
Viewport origins use a zero minimum.

Python's `int(math.floor(x))` matches JS `Math.floor`; `round_half` below matches JS
`Math.round` (round-half-UP, NOT Python's banker's rounding).
"""
import math


def _js_round(x):
    # JS Math.round: round half toward +Infinity (NOT Python round-half-even).
    return int(math.floor(x + 0.5))


def _nullish(value, fallback):
    # JS `??` — only None substitutes (0 / "" / False are kept). Python None == JS null/undefined.
    return fallback if value is None else value


def _is_odd_integer(value):
    return (math.isfinite(value) and value == math.floor(value)
            and math.fmod(abs(value), 2.0) == 1.0)


def _js_pow(base, exponent):
    """JS `Math.pow` — same value as Python's `math.pow` wherever Python returns
    a number, and the JS non-finite result where Python raises. `math.pow`
    raises `ValueError` for a negative base with a fractional exponent and for
    a zero base with a negative exponent, and `OverflowError` when the result
    leaves the double range. The reference runtime gets NaN/Infinity for these
    inputs, so the caller's non-finite fallback must run instead of the raise.
    """
    base = _js_number(base)
    exponent = _js_number(exponent)
    # Math.pow gives NaN for a unit base with an infinite exponent
    # (Math.pow(±1, ±Infinity)), where Python returns 1, and for any NaN
    # exponent, where Python returns 1 for a base of 1.
    if exponent != exponent:
        return float('nan')
    if abs(base) == 1.0 and math.isinf(exponent):
        return float('nan')
    try:
        return math.pow(base, exponent)
    except OverflowError:
        # |base| > 1 with a positive exponent, or |base| < 1 with a negative
        # one. The sign is negative only for a negative base and an odd
        # integer exponent (Math.pow keeps -0.0 for that case).
        return float('-inf') if base < 0.0 and _is_odd_integer(exponent) else float('inf')
    except ValueError:
        if base == 0.0 and exponent < 0.0:
            # Math.pow(±0, negative) is ±Infinity; the sign follows -0 only
            # for an odd integer exponent.
            negative_zero = math.copysign(1.0, base) < 0.0
            if negative_zero and _is_odd_integer(exponent):
                return float('-inf')
            return float('inf')
        if math.isinf(exponent):
            # A negative base with an infinite exponent: Math.pow gives 0 or
            # Infinity by |base| and the exponent's sign, not NaN.
            if abs(base) > 1.0:
                return float('inf') if exponent > 0.0 else 0.0
            return 0.0 if exponent > 0.0 else float('inf')
        return float('nan')


def _js_number(value):
    """JS `Number(value)` — the numeric coercion `resolveDimension`'s nonnumeric
    guard and floor apply to every value it computes with. Objects (Func
    wrappers, AST nodes) and unparseable strings coerce to NaN; `null`/'' to 0.
    """
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return 0.0
        try:
            return float(stripped)
        except ValueError:
            return float('nan')
    return float('nan')


def resolve_dimension(spec, screen_size, uniforms=None, *, minimum=1):
    """Resolve a Dim spec to a concrete int pixel size. `screen_size` is the axis
    size (width for width, height for height). `uniforms` supplies `{param}` lookups.
    Viewport x/y pass `minimum=0`; texture dimensions keep the default of 1."""
    uniforms = uniforms or {}

    # 1. number -> max(minimum, floor)
    if isinstance(spec, (int, float)) and not isinstance(spec, bool):
        return max(minimum, int(math.floor(spec)))

    # 2/3. strings
    if isinstance(spec, str):
        if spec in ('screen', 'auto'):
            return int(screen_size)
        if spec.endswith('%'):
            return max(minimum, int(math.floor(screen_size * float(spec[:-1]) / 100.0)))
        # unknown string -> fall through to screen
        return int(screen_size)

    # 4. object
    if isinstance(spec, dict):
        if spec.get('param') is not None:
            param = spec['param']
            has_transform = ('power' in spec and spec['power'] is not None) or \
                            ('multiply' in spec and spec['multiply'] is not None)
            param_default = _nullish(spec.get('paramDefault'), 64)
            value = _nullish(uniforms.get(param), param_default)
            # JS applies the transforms through Number() coercion, so a Func
            # wrapper or AST node becomes NaN instead of raising.
            if spec.get('multiply') is not None:
                value = _js_number(value) * _js_number(spec['multiply'])
            if spec.get('power') is not None:
                value = _js_pow(value, spec['power'])
            if has_transform and uniforms.get(param) is None and spec.get('default') is not None:
                value = spec['default']
            # Func wrappers and other nonnumeric authored values are not
            # evaluated by the runtime. Use the texture spec's existing
            # numeric default so backends never allocate a NaN size
            # (reference/04 §9; upstream 8ad2bf56).
            if not math.isfinite(_js_number(value)):
                if spec.get('default') is not None:
                    value = spec['default']
                else:
                    value = param_default
                    if spec.get('multiply') is not None:
                        value = _js_number(value) * _js_number(spec['multiply'])
                    if spec.get('power') is not None:
                        value = _js_pow(value, spec['power'])
            if not math.isfinite(_js_number(value)):
                # The default or its transform is non-finite too (an
                # overflowing power, or a nonnumeric paramDefault); use the
                # untransformed paramDefault so no NaN size reaches a backend.
                value = param_default if math.isfinite(_js_number(param_default)) else 64
            return max(minimum, int(math.floor(_js_number(value))))

        if spec.get('screenDivide') is not None:
            divisor = _nullish(_nullish(uniforms.get(spec['screenDivide']), spec.get('default')), 1)
            # `Number()` coerces the divisor, so a numeric string divides like a
            # number. A zero or nonnumeric divisor has no usable pixel size;
            # fall back to the authored numeric default (or 1) instead of
            # raising ZeroDivisionError or TypeError.
            divisor = _js_number(divisor)
            if not math.isfinite(divisor) or divisor == 0.0:
                fallback = _js_number(_nullish(spec.get('default'), 1))
                divisor = fallback if math.isfinite(fallback) and fallback != 0.0 else 1.0
            return max(minimum, _js_round(screen_size / divisor))  # NOTE: round, not floor

        if spec.get('scale') is not None:
            computed = int(math.floor(screen_size * spec['scale']))
            clamp = spec.get('clamp')
            if clamp:
                if clamp.get('min') is not None:
                    computed = max(computed, int(clamp['min']))
                if clamp.get('max') is not None:
                    computed = min(computed, int(clamp['max']))
            return max(minimum, computed)

    # 5. fallback
    return int(screen_size)


def is_dynamic_dimension(spec):
    """reference/04 §9 `isDynamicDimension`: number -> fixed (False); string/object -> dynamic."""
    if isinstance(spec, (int, float)) and not isinstance(spec, bool):
        return False
    return True


def resolve_viewport(spec, width, height, uniforms=None):
    """Resolve an authored pass viewport using the upstream pipeline's box rules."""
    if not isinstance(spec, dict):
        return None
    if all(isinstance(spec.get(key), (int, float)) and not isinstance(spec[key], bool)
           for key in ('x', 'y', 'w', 'h')):
        return {key: spec[key] for key in ('x', 'y', 'w', 'h')}
    uniforms = uniforms or {}
    x = _nullish(spec.get('x'), 0)
    y = _nullish(spec.get('y'), 0)
    w = _nullish(spec.get('w'), spec.get('width'))
    h = _nullish(spec.get('h'), spec.get('height'))
    return {
        'x': resolve_dimension(x, width, uniforms, minimum=0),
        'y': resolve_dimension(y, height, uniforms, minimum=0),
        'w': resolve_dimension(w, width, uniforms) if w is not None else width,
        'h': resolve_dimension(h, height, uniforms) if h is not None else height,
    }
