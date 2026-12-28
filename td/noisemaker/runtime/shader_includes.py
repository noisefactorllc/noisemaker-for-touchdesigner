"""Fail-closed, comment-aware #include "shared/<module>.glsl" expander and canonical digester for GLSL sources."""
import hashlib
import os
import re
import struct

MAX_INCLUDE_DEPTH = 8
INCLUDE_DIGEST_PREFIX = b'nm-include-v1\x00'

_SHARED_TARGET_RE = re.compile(r'^shared/([A-Za-z0-9_-]+\.glsl)$')
_INCLUDE_DIRECTIVE_RE = re.compile(r'^#\s*include(?![A-Za-z0-9_])')
_INCLUDE_QUOTED_RE = re.compile(r'^#\s*include\s+"([^"\r\n]+)"[ \t\r]*$')
_VERSION_RE = re.compile(r'(?:^|\r\n|\r|\n)[ \t]*#\s*version(?![A-Za-z0-9_])')

BUILTINS = {
    'shared/hash.glsl': (
        "// Bit-exact 32-bit unsigned integer hash, random, and lattice helpers (GLSL ES 3.00).\n"
        "// Shared module shared/hash.glsl. Contains no version directive.\n"
        "\n"
        "uint nm_hash_u32(uint u) {\n"
        "    uint state = u * 747796405u + 2891336453u;\n"
        "    uint word = ((state >> ((state >> 28u) + 4u)) ^ state) * 277803737u;\n"
        "    return (word >> 22u) ^ word;\n"
        "}\n"
        "\n"
        "uint nm_hash_uvec2(uvec2 v) {\n"
        "    return nm_hash_u32(v.x ^ nm_hash_u32(v.y));\n"
        "}\n"
        "\n"
        "uint nm_hash_uvec3(uvec3 v) {\n"
        "    return nm_hash_u32(v.x ^ nm_hash_u32(v.y ^ nm_hash_u32(v.z)));\n"
        "}\n"
        "\n"
        "uint nm_hash_uvec4(uvec4 v) {\n"
        "    return nm_hash_u32(v.x ^ nm_hash_u32(v.y ^ nm_hash_u32(v.z ^ nm_hash_u32(v.w))));\n"
        "}\n"
        "\n"
        "uvec3 nm_pcg3d(uvec3 v) {\n"
        "    v = v * 1664525u + 1013904223u;\n"
        "    v.x += v.y * v.z;\n"
        "    v.y += v.z * v.x;\n"
        "    v.z += v.x * v.y;\n"
        "    v ^= v >> 16u;\n"
        "    v.x += v.y * v.z;\n"
        "    v.y += v.z * v.x;\n"
        "    v.z += v.x * v.y;\n"
        "    return v;\n"
        "}\n"
        "\n"
        "float nm_hash_to_unorm(uint h) {\n"
        "    return float(h >> 8u) * (1.0 / 16777216.0);\n"
        "}\n"
        "\n"
        "uint nm_seed_u32(int seed) {\n"
        "    return uint(seed);\n"
        "}\n"
        "\n"
        "uint nm_rand_u32(uint seed, uint index) {\n"
        "    return nm_hash_uvec2(uvec2(seed, index));\n"
        "}\n"
        "\n"
        "float nm_rand_f32(uint seed, uint index) {\n"
        "    return nm_hash_to_unorm(nm_rand_u32(seed, index));\n"
        "}\n"
        "\n"
        "int nm_lattice_i32(float x) {\n"
        "    return int(floor(x));\n"
        "}\n"
        "\n"
        "ivec2 nm_lattice_ivec2(vec2 p) {\n"
        "    return ivec2(floor(p));\n"
        "}\n"
        "\n"
        "ivec3 nm_lattice_ivec3(vec3 p) {\n"
        "    return ivec3(floor(p));\n"
        "}\n"
        "\n"
        "uint nm_cell_hash2(ivec2 cell, uint seed) {\n"
        "    return nm_hash_uvec3(uvec3(uint(cell.x), uint(cell.y), seed));\n"
        "}\n"
        "\n"
        "uint nm_cell_hash3(ivec3 cell, uint seed) {\n"
        "    return nm_hash_uvec4(uvec4(uint(cell.x), uint(cell.y), uint(cell.z), seed));\n"
        "}\n"
    ),
}


class ShaderIncludeError(ValueError):
    pass


def _default_shared_root():
    return os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'shaders', 'shared'))


def _default_resolver(target, shared_root=None):
    m = _SHARED_TARGET_RE.match(target)
    if not m:
        return None
    root = shared_root or _default_shared_root()
    candidate = os.path.join(root, m.group(1))
    if os.path.isfile(candidate):
        with open(candidate, 'r', encoding='utf-8') as fh:
            return fh.read()
    return BUILTINS.get(target)


def _line_break_at(source, start):
    """Index of the next LF or lone CR at/after `start`, or -1. A CRLF is reported at its CR."""
    for index in range(start, len(source)):
        if source[index] in ('\r', '\n'):
            return index
    return -1


def _after_line_break(source, index):
    """Index just past the line break at `index`, consuming a CRLF pair as one break."""
    if source[index] == '\r' and index + 1 < len(source) and source[index + 1] == '\n':
        return index + 2
    return index + 1


def _expand_impl(source, resolver, stack, seen, deps, depth):
    if depth > MAX_INCLUDE_DEPTH:
        raise ShaderIncludeError("maximum #include nesting depth exceeded")
    out = []
    i = 0
    n = len(source)
    at_line_start = True
    in_block_comment = False
    chunk_start = 0

    while i < n:
        c = source[i]
        d = source[i + 1] if i + 1 < n else ''
        if in_block_comment:
            if c == '*' and d == '/':
                in_block_comment = False
                i += 2
            else:
                if c in ('\r', '\n'):
                    at_line_start = True
                i += 1
        elif c == '/' and d == '*':
            in_block_comment = True
            at_line_start = False
            i += 2
        elif c == '/' and d == '/':
            nl = _line_break_at(source, i + 2)
            if nl >= 0:
                at_line_start = True
                i = _after_line_break(source, nl)
            else:
                i = n
        elif c == '\n':
            at_line_start = True
            i += 1
        elif c == '\r':
            at_line_start = True
            i += 1
        elif c in (' ', '\t'):
            i += 1
        elif c == '#' and at_line_start:
            nl = _line_break_at(source, i)
            directive_end = nl if nl >= 0 else n
            raw_directive = source[i:directive_end]
            if _INCLUDE_DIRECTIVE_RE.match(raw_directive):
                m = _INCLUDE_QUOTED_RE.match(raw_directive)
                if not m:
                    raise ShaderIncludeError(f"malformed #include directive: {raw_directive}")
                target = m.group(1)
                if '..' in target or '\\' in target or not _SHARED_TARGET_RE.match(target):
                    raise ShaderIncludeError(
                        f"forbidden #include target '{target}' (only shared/<name>.glsl is allowed)"
                    )
                if target in stack:
                    raise ShaderIncludeError(f"cyclic #include detected for '{target}'")
                if target in seen:
                    raise ShaderIncludeError(f"duplicate-include: '{target}' included more than once")
                content = resolver(target)
                if not isinstance(content, str):
                    raise ShaderIncludeError(f"missing #include target '{target}'")
                if _VERSION_RE.search(content):
                    raise ShaderIncludeError(f"shared header '{target}' must not contain #version")
                seen.add(target)
                deps[target] = content
                stack.add(target)
                try:
                    expanded = _expand_impl(content, resolver, stack, seen, deps, depth + 1)
                finally:
                    stack.remove(target)
                if i > chunk_start:
                    out.append(source[chunk_start:i])
                out.append(expanded)
                if expanded and not expanded.endswith('\n') and nl >= 0:
                    out.append('\n')
                chunk_start = _after_line_break(source, nl) if nl >= 0 else n
                if nl >= 0:
                    at_line_start = True
                    i = _after_line_break(source, nl)
                else:
                    i = n
            else:
                at_line_start = False
                i += 1
        else:
            at_line_start = False
            i += 1

    if chunk_start < n:
        out.append(source[chunk_start:])
    return ''.join(out)


def _frame_bytes(h, payload):
    h.update(struct.pack('>Q', len(payload)))
    h.update(payload)


def compute_include_digest(stage_path, stage_source, dependencies):
    """Canonical `nm-include-v1` SHA-256 digest over stage + UTF-8 byte-sorted dependencies."""
    if not isinstance(stage_path, str):
        raise ShaderIncludeError("stage_path must be a string")
    if not isinstance(stage_source, str):
        raise ShaderIncludeError("stage_source must be a string")
    h = hashlib.sha256()
    h.update(INCLUDE_DIGEST_PREFIX)
    _frame_bytes(h, stage_path.encode('utf-8'))
    _frame_bytes(h, stage_source.encode('utf-8'))
    encoded_deps = sorted(
        ((k.encode('utf-8'), v.encode('utf-8')) for k, v in (dependencies or {}).items()),
        key=lambda item: item[0],
    )
    for dep_path_bytes, dep_src_bytes in encoded_deps:
        _frame_bytes(h, dep_path_bytes)
        _frame_bytes(h, dep_src_bytes)
    return h.hexdigest()


def expand_and_digest_shader_includes(stage_path, source, resolver=None, shared_root=None):
    """Expand shared #includes and return `(expanded_source, digest_hex, dependencies)`."""
    if not isinstance(source, str):
        raise ShaderIncludeError("shader source must be a string")
    res = resolver if resolver is not None else (lambda t: _default_resolver(t, shared_root))
    deps = {}
    if '#' in source and 'include' in source:
        expanded = _expand_impl(source, res, set(), set(), deps, 0)
    else:
        expanded = source
    digest = compute_include_digest(stage_path, source, deps)
    return expanded, digest, deps


def expand_shader_includes(source, resolver=None, shared_root=None):
    if not isinstance(source, str):
        raise ShaderIncludeError("shader source must be a string")
    if '#' not in source or 'include' not in source:
        return source
    res = resolver if resolver is not None else (lambda t: _default_resolver(t, shared_root))
    return _expand_impl(source, res, set(), set(), {}, 0)
