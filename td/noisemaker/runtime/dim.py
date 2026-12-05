"""Dimension resolution — port of reference/04 §9 `resolveDimension`, exact.

A texture dimension (`width`/`height`/`depth`) in the Render Graph JSON is a `Dim`:
a number, the string `"screen"`/`"auto"`, a percent string (`"6.25%"`), or an object
`{param,…}` | `{screenDivide,…}` | `{scale,…}`. The rounding rules are parity-critical
(floor for param/percent/scale, round for screenDivide, always `max(1, …)`).

Python's `int(math.floor(x))` matches JS `Math.floor`; `round_half` below matches JS
`Math.round` (round-half-UP, NOT Python's banker's rounding).
"""
import math


def _js_round(x):
    # JS Math.round: round half toward +Infinity (NOT Python round-half-even).
    # NaN and +/-Infinity pass through (Python floor would raise instead).
    if math.isnan(x):
        return float('nan')
    if math.isinf(x):
        return x
    return int(math.floor(x + 0.5))


def _js_max(a, b):
    # JS Math.max: NaN propagates (Python max() returns the other operand).
    if math.isnan(a) or math.isnan(b):
        return float('nan')
    return max(a, b)


def _js_div(numerator, denominator):
    """JS `/` on Number()-coerced operands, without Python ZeroDivisionError."""
    n = _js_number(numerator)
    d = _js_number(denominator)
    if math.isnan(n) or math.isnan(d):
        return float('nan')
    if d == 0.0:
        if n == 0.0:
            return float('nan')
        return math.copysign(float('inf'), math.copysign(1.0, n) * math.copysign(1.0, d))
    return n / d


def _nullish(value, fallback):
    # JS `??` — only None substitutes (0 / "" / False are kept). Python None == JS null/undefined.
    return fallback if value is None else value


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


def _js_pow(base, exp):
    """JS `Math.pow(Number(base), Number(exp))` without Python ValueError/OverflowError."""
    b = _js_number(base)
    e = _js_number(exp)
    if e == 0.0:
        return 1.0
    if math.isnan(b) or math.isnan(e):
        return float('nan')
    if abs(b) == 1.0 and math.isinf(e):
        return float('nan')
    if b == 0.0 and e < 0.0:
        return float('inf')
    try:
        return math.pow(b, e)
    except ValueError:
        return float('nan')
    except OverflowError:
        if b < 0.0 and math.isfinite(e) and e.is_integer() and int(e) % 2 != 0:
            return float('-inf')
        return float('inf')


def resolve_dimension(spec, screen_size, uniforms=None):
    """Resolve a Dim spec to a concrete int pixel size. `screen_size` is the axis
    size (width for width, height for height). `uniforms` supplies `{param}` lookups.
    Degenerate `{screenDivide}` specs return the reference's JS number instead of
    an int: +/-Infinity for a zero divisor, NaN for an uncoercible one."""
    uniforms = uniforms or {}

    # 1. number -> max(1, floor)
    if isinstance(spec, (int, float)) and not isinstance(spec, bool):
        return max(1, int(math.floor(spec)))

    # 2/3. strings
    if isinstance(spec, str):
        if spec in ('screen', 'auto'):
            return int(screen_size)
        if spec.endswith('%'):
            return max(1, int(math.floor(screen_size * float(spec[:-1]) / 100.0)))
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
            final_val = _js_number(value)
            if not math.isfinite(final_val):
                return max(1, int(screen_size))
            return max(1, int(math.floor(final_val)))

        if spec.get('screenDivide') is not None:
            divisor = _nullish(_nullish(uniforms.get(spec['screenDivide']), spec.get('default')), 1)
            if not math.isfinite(_js_number(divisor)):
                divisor = _nullish(spec.get('default'), 1)
            # The fallback keeps the spec default RAW (JS `?? 1`), so a
            # non-numeric default divides as NaN and a zero divisor divides
            # as +/-Infinity — exactly like `Math.round(screenSize / divisor)`.
            return _js_max(1, _js_round(_js_div(screen_size, divisor)))  # NOTE: round, not floor

        if spec.get('scale') is not None:
            computed = int(math.floor(screen_size * spec['scale']))
            clamp = spec.get('clamp')
            if clamp:
                if clamp.get('min') is not None:
                    computed = max(computed, int(clamp['min']))
                if clamp.get('max') is not None:
                    computed = min(computed, int(clamp['max']))
            return max(1, computed)

    # 5. fallback
    return int(screen_size)


def is_dynamic_dimension(spec):
    """reference/04 §9 `isDynamicDimension`: number -> fixed (False); string/object -> dynamic."""
    if isinstance(spec, (int, float)) and not isinstance(spec, bool):
        return False
    return True
