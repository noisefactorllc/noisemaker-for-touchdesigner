"""draws.py — Seeded draws for the DSL's random constructs.

1:1 port of upstream `shaders/src/lang/draws.js`.

A draw is a function of a uint32 seed and a UTF-8 string key. Every hash and
draw is computed in 32-bit unsigned integers, and every float mapping matches
the exact IEEE-754 float64 operations of the reference implementation.
"""
import math

TWO_32 = 4294967296
TWO_24 = 16777216.0
INT32_MIN = -2147483648
INT32_MAX = 2147483647
MASK32 = 0xFFFFFFFF

PIN_KEY = 'pin'


def _format_value(value):
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return str(int(value))
    return str(value)


def _assert_uint32(value, what):
    if (isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not float(value).is_integer()
            or value < 0
            or value >= TWO_32):
        raise ValueError(
            f'{what} must be an integer from 0 to 4294967295, got {_format_value(value)}'
        )
    return int(value)


def _assert_int32_bound(value, what):
    if (isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not float(value).is_integer()):
        raise ValueError(
            f'randInt(min, max) requires whole-number bounds, got {what} {_format_value(value)}'
        )
    if value < INT32_MIN or value > INT32_MAX:
        raise ValueError(
            f'randInt(min, max) bounds must be from -2147483648 to 2147483647, got {what} {_format_value(value)}'
        )
    return int(value)


def mix32(x):
    """Splitmix32-style bijective finalizer on uint32."""
    z = ((int(x) & MASK32) + 0x9E3779B9) & MASK32
    z = ((z ^ (z >> 16)) * 0x21F0AAAD) & MASK32
    z = ((z ^ (z >> 15)) * 0x735A2D97) & MASK32
    return (z ^ (z >> 15)) & MASK32


def _invert_xor_shift(y, shift):
    x = y & MASK32
    for _ in range(0, 32, shift):
        x = (y ^ (x >> shift)) & MASK32
    return x


def _inverse_odd(a):
    x = a & MASK32
    for _ in range(5):
        x = (x * ((2 - ((a * x) & MASK32)) & MASK32)) & MASK32
    return x


_INV_21F0AAAD = _inverse_odd(0x21F0AAAD)
_INV_735A2D97 = _inverse_odd(0x735A2D97)


def unmix32(h):
    """Inverse of mix32 on uint32."""
    z = _invert_xor_shift(int(h) & MASK32, 15)
    z = (z * _INV_735A2D97) & MASK32
    z = _invert_xor_shift(z, 15)
    z = (z * _INV_21F0AAAD) & MASK32
    z = _invert_xor_shift(z, 16)
    return (z - 0x9E3779B9) & MASK32


def fnv1a32(text):
    """FNV-1a 32-bit hash over UTF-8 bytes."""
    h = 0x811C9DC5
    for byte in text.encode('utf-8'):
        h ^= byte
        h = (h * 0x01000193) & MASK32
    return h


def draw_u32(seed, key):
    """Unsigned 32-bit draw for a seed and string key."""
    seed_int = _assert_uint32(seed, 'seed')
    if not isinstance(key, str):
        raise TypeError('a draw key must be a string')
    return mix32((mix32(seed_int) ^ fnv1a32(key)) & MASK32)


def pin_seed(u):
    """Seed that makes a call keyed by PIN_KEY draw u again."""
    u_int = _assert_uint32(u, 'draw')
    return unmix32((unmix32(u_int) ^ fnv1a32(PIN_KEY)) & MASK32)


def rand_int_from(u, min_v, max_v):
    """randInt(min, max): integer from min to max inclusive (swapped bounds sorted)."""
    u_int = _assert_uint32(u, 'draw')
    lo = _assert_int32_bound(min_v, 'min')
    hi = _assert_int32_bound(max_v, 'max')
    if hi < lo:
        lo, hi = hi, lo
    span = hi - lo + 1
    return lo + (u_int % span)


def rand_from(u, min_v=0.0, max_v=1.0):
    """rand(min, max): top 24 bits as fraction, then exact reference f64 ops."""
    u_int = _assert_uint32(u, 'draw')
    if (isinstance(min_v, bool) or isinstance(max_v, bool)
            or not isinstance(min_v, (int, float)) or not isinstance(max_v, (int, float))
            or not math.isfinite(min_v) or not math.isfinite(max_v)):
        raise ValueError('rand(min, max) requires numeric arguments')
    lo = float(min_v)
    hi = float(max_v)
    f = (u_int >> 8) / TWO_24
    d = hi - lo
    if not math.isfinite(d):
        return lo * (1.0 - f) + hi * f
    m = f * d
    return lo + m


def pick_index(u, length):
    """pick: index of the chosen item."""
    u_int = _assert_uint32(u, 'draw')
    if isinstance(length, bool) or not isinstance(length, int) or length < 1:
        raise ValueError('pick needs at least one value')
    return u_int % length


def _assert_probability(p, what):
    if isinstance(p, bool) or not isinstance(p, (int, float)) or math.isnan(p):
        raise ValueError(f'{what} requires a numeric probability')
    if p < 0 or p > 1:
        raise ValueError(f'{what}: the probability must be between 0 and 1')


def chance_from(u, p, what='chance(p)'):
    """chance(p) and maybe(p): compare u against floor(p * 2^32)."""
    u_int = _assert_uint32(u, 'draw')
    _assert_probability(p, what)
    return u_int < math.floor(float(p) * float(TWO_32))


def color_component_draw(u, name):
    """Draw of one randColor component derived from the call's draw."""
    u_int = _assert_uint32(u, 'draw')
    if not isinstance(name, str):
        raise TypeError('a color component name must be a string')
    return mix32((u_int ^ fnv1a32(name)) & MASK32)


def _to_hex_byte(c):
    byte = min(255, max(0, math.floor(255.0 * c + 0.5)))
    return f'{byte:02x}'


def rand_color_from(u, options=None):
    """randColor(h:, s:, v:): hex color string '#rrggbb'."""
    u_int = _assert_uint32(u, 'draw')
    opts = options if isinstance(options, dict) else {}
    h = opts.get('h')
    s = opts.get('s')
    v = opts.get('v')
    if h is None:
        h = rand_from(color_component_draw(u_int, 'h'))
    if s is None:
        s = rand_from(color_component_draw(u_int, 's'))
    if v is None:
        v = rand_from(color_component_draw(u_int, 'v'))
    if isinstance(h, bool) or not isinstance(h, (int, float)) or not math.isfinite(h):
        raise ValueError('randColor(): h must be a number')
    for name, val in (('s', s), ('v', v)):
        if (isinstance(val, bool) or not isinstance(val, (int, float))
                or not math.isfinite(val) or val < 0 or val > 1):
            raise ValueError(f'randColor(): {name} must be between 0 and 1')
    hf = float(h)
    sf = float(s)
    vf = float(v)
    hw = hf - math.floor(hf)

    def channel(n):
        k = n + 6.0 * hw
        if k >= 6.0:
            k -= 6.0
        m = max(0.0, min(k, 4.0 - k, 1.0))
        return _to_hex_byte(vf - (vf * sf) * m)

    return f'#{channel(5)}{channel(3)}{channel(1)}'


def path_named(name):
    return f'k:{name}'


def path_arg(index):
    return f'a{index}'


def path_component(index):
    return f'c{index}'


def path_operand(index):
    return f'o{index}'


def join_key(*segments):
    return '/'.join(s for s in segments if s is not None and s != '')
