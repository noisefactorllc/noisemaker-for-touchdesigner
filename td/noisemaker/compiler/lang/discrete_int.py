"""Discrete integer parameter coercion matching ECMAScript Math.round in binary64,
round-before-clamp, and S016 refusal for non-finite values or |rounded| >= 2^24.
"""
import math

EXACT_INT_LIMIT = 16777216  # 2^24
_TWO52 = 4503599627370496.0  # 2^52


def js_round(x):
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    if not math.isfinite(x):
        return None
    if x == 0:
        return 0
    if isinstance(x, int):
        return x
    if x >= _TWO52 or x <= -_TWO52:
        return int(x)
    f = math.floor(x)
    r = (f + 1) if (x - f) >= 0.5 else f
    return 0 if r == 0 else int(r)


def coerce_discrete_int(value, min_val=None, max_val=None):
    """Coerce a numeric value for a discrete int parameter.

    Returns (ok, coerced_value, rounded_value, clamped, reason).
    """
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return (False, None, None, False, 'non_finite')
    if not math.isfinite(value):
        return (False, None, None, False, 'non_finite')
    rounded = js_round(value)
    if rounded is None:
        return (False, None, None, False, 'non_finite')
    if rounded <= -EXACT_INT_LIMIT or rounded >= EXACT_INT_LIMIT:
        return (False, None, rounded, False, 'out_of_exact_range')
    clamped_val = rounded
    if min_val is not None and clamped_val < min_val:
        clamped_val = int(min_val) if float(min_val).is_integer() else min_val
    if max_val is not None and clamped_val > max_val:
        clamped_val = int(max_val) if float(max_val).is_integer() else max_val
    if clamped_val <= -EXACT_INT_LIMIT or clamped_val >= EXACT_INT_LIMIT:
        return (False, None, rounded, False, 'out_of_exact_range')
    if clamped_val == 0:
        clamped_val = 0
    return (True, clamped_val, rounded, clamped_val != rounded, None)
