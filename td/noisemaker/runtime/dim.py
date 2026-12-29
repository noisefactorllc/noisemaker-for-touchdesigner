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


def _float_or_inf(value):
    """`float(value)` that maps an int too large for a double to +/-Infinity
    instead of raising OverflowError.

    A JSON size of `10**400` is an int with no finite double; JS `Number()`
    saturates it to +/-Infinity rather than failing, so the guards downstream
    treat it as non-finite instead of the resolver crashing on it.
    """
    try:
        return float(value)
    except OverflowError:
        return float('-inf') if value < 0 else float('inf')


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
        return _float_or_inf(value)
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


def _safe_pixels(value, screen_size):
    """Coerce a computed size to `int >= 1`. A non-finite (NaN/Inf) result or a
    non-numeric/NaN screen axis falls back to the screen size (never 0, never raises)."""
    try:
        number = _float_or_inf(value)
    except (TypeError, ValueError):
        number = float('nan')
    if not math.isfinite(number):
        try:
            fallback = _float_or_inf(screen_size)
        except (TypeError, ValueError):
            fallback = float('nan')
        number = fallback if math.isfinite(fallback) else 1.0
    if not math.isfinite(number):
        number = 1.0
    return max(1, int(math.floor(number)))


def safe_pixels(value, screen_size):
    """Public alias of `_safe_pixels`: a resolved size reduced to finite `int >= 1`.

    `resolve_dimension` returns a non-finite value on purpose for
    `{screenDivide}` (0 divisor -> +/-Infinity, 0/0 -> NaN, matching the
    reference). Backends must not hand that to `int()` (OverflowError /
    ValueError), so they route allocation sizes through here.
    """
    return _safe_pixels(value, screen_size)


def resolve_pixels(spec, screen_size, uniforms=None):
    """`resolve_dimension` reduced to a finite `int >= 1` ready for allocation."""
    return safe_pixels(resolve_dimension(spec, screen_size, uniforms), screen_size)


def resolve_dimension(spec, screen_size, uniforms=None):
    """Resolve a Dim spec to a concrete int pixel size. `screen_size` is the axis
    size (width for width, height for height). `uniforms` supplies `{param}` lookups."""
    uniforms = uniforms or {}

    # 1. number -> max(1, floor)
    if isinstance(spec, (int, float)) and not isinstance(spec, bool):
        return _safe_pixels(spec, screen_size)

    # 2/3. strings
    if isinstance(spec, str):
        if spec in ('screen', 'auto'):
            return _safe_pixels(screen_size, screen_size)
        if spec.endswith('%'):
            try:
                percent = float(spec[:-1])
            except ValueError:
                percent = float('nan')
            return _safe_pixels(_js_number(screen_size) * percent / 100.0, screen_size)
        # unknown string -> fall through to screen
        return _safe_pixels(screen_size, screen_size)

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
            # `spec.default` overrides the transformed value only when the param
            # is ABSENT (`=== undefined`), not when it is present-but-null: the
            # reference tests `uniforms[spec.param] === undefined`, and null is
            # already consumed by the `??` lookup above, not by this override.
            if has_transform and param not in uniforms and spec.get('default') is not None:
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
                return _safe_pixels(screen_size, screen_size)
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
            # A non-numeric / non-finite scale (NaN, Infinity, authored string)
            # falls back to the screen axis instead of raising on floor().
            computed = _safe_pixels(_js_number(screen_size) * _js_number(spec['scale']), screen_size)
            clamp = spec.get('clamp')
            if clamp:
                if clamp.get('min') is not None:
                    computed = max(computed, _safe_pixels(clamp['min'], computed))
                if clamp.get('max') is not None:
                    computed = min(computed, _safe_pixels(clamp['max'], computed))
            return max(1, computed)

    # 5. fallback
    return _safe_pixels(screen_size, 1)


def is_dynamic_dimension(spec):
    """reference/04 §9 `isDynamicDimension`: number -> fixed (False); string/object -> dynamic."""
    if isinstance(spec, (int, float)) and not isinstance(spec, bool):
        return False
    return True
