"""Bit-exact 32-bit unsigned integer hash, random, and lattice helpers.

Matches shaders/shared/hash.glsl and hash-bitexact.json reference vectors bit-for-bit.
"""
import math

_MASK32 = 0xFFFFFFFF
_INV_24 = 1.0 / 16777216.0


def u32(x):
    return int(x) & _MASK32


def hash_u32(u):
    u = int(u) & _MASK32
    state = (u * 747796405 + 2891336453) & _MASK32
    word = (((state >> ((state >> 28) + 4)) ^ state) * 277803737) & _MASK32
    return ((word >> 22) ^ word) & _MASK32


def hash_uvec2(x, y):
    return hash_u32((int(x) & _MASK32) ^ hash_u32(y))


def hash_uvec3(x, y, z):
    return hash_u32((int(x) & _MASK32) ^ hash_u32((int(y) & _MASK32) ^ hash_u32(z)))


def hash_uvec4(x, y, z, w):
    return hash_u32(
        (int(x) & _MASK32)
        ^ hash_u32((int(y) & _MASK32) ^ hash_u32((int(z) & _MASK32) ^ hash_u32(w)))
    )


def pcg3d(vx, vy, vz):
    x = (int(vx) * 1664525 + 1013904223) & _MASK32
    y = (int(vy) * 1664525 + 1013904223) & _MASK32
    z = (int(vz) * 1664525 + 1013904223) & _MASK32
    x = (x + ((y * z) & _MASK32)) & _MASK32
    y = (y + ((z * x) & _MASK32)) & _MASK32
    z = (z + ((x * y) & _MASK32)) & _MASK32
    x = (x ^ (x >> 16)) & _MASK32
    y = (y ^ (y >> 16)) & _MASK32
    z = (z ^ (z >> 16)) & _MASK32
    x = (x + ((y * z) & _MASK32)) & _MASK32
    y = (y + ((z * x) & _MASK32)) & _MASK32
    z = (z + ((x * y) & _MASK32)) & _MASK32
    return (x, y, z)


def hash_to_unorm(h):
    return float((int(h) & _MASK32) >> 8) * _INV_24


def seed_u32(seed):
    return int(seed) & _MASK32


def rand_u32(seed, index):
    return hash_uvec2(seed, index)


def rand_f32(seed, index):
    return hash_to_unorm(rand_u32(seed, index))


def lattice_i32(x):
    v = int(math.floor(x)) & _MASK32
    return v - 0x100000000 if v >= 0x80000000 else v


def cell_hash2(cx, cy, seed):
    return hash_uvec3(cx, cy, seed)


def cell_hash3(cx, cy, cz, seed):
    return hash_uvec4(cx, cy, cz, seed)
