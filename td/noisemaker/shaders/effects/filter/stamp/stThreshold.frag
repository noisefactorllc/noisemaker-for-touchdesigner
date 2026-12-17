// NM_INPUTS: inputTex=0 blurTex=1
// NM_OUTPUT: fragColor
#define inputTex sTD2DInputs[0]
#define blurTex sTD2DInputs[1]
/*
 * Stamp - threshold pass.
 *
 * Reads the blurred image (_stBlur, written by stBlurH/stBlurV) as a
 * luminance height field (luminance lum) and thresholds it into two flat ink/
 * paper tones (ink/paper tonemapping tonemap2), the way a rubber stamp impression flattens an
 * image to two colors.
 *
 * t = lum(blur) + (fbm(globalCoord/3.0) - 0.5) * roughness/100 * 0.35: the
 * blurred luminance is the base height field; roughness > 0 perturbs it
 * with tile-aware value noise (value noise fbm over hash hash, integer global pixel
 * coordinate) so the threshold contour gets ragged (Torn
 * Edges) instead of staying a clean iso-line (roughness = 0, Stamp).
 *
 * b = balance/100 is the threshold. aa = max(fwidth(t), 0.01) +
 * roughness/100 * 0.05 is the smoothstep half-width: fwidth(t) keeps the
 * contour's AA screen-resolution-independent at roughness = 0, and the
 * roughness term widens it further so torn edges read as slightly soft/
 * grainy rather than crisply aliased. aa is always > 0 (the 0.01 floor),
 * so b - aa < b + aa always holds and smoothstep's arguments are always in
 * forward order.
 *
 * m = smoothstep(b - aa, b + aa, t), then tonemap2(m, inkColor,
 * paperColor): m = 1 (bright source) -> paper, m = 0 (dark source) -> ink -
 * classic rubber-stamp polarity (bright regions leave blank paper, dark
 * regions stamp ink). Alpha is taken from the source, not the blur.
 *
 * fbm/hash noise here is isotropic per-pixel value noise - no directional
 * light, no rotation, nothing fragment-coordinate-derived beyond the noise
 * coordinate itself - so this pass needs no backend-specific Y compensation;
 * GLSL and WGSL are textually identical
 * throughout (matches photocopy's DoG precedent).
 */


// Bit-exact 32-bit unsigned integer hash, random, and lattice helpers (GLSL ES 3.00).
// Shared module shared/hash.glsl. Contains no version directive.

uint nm_hash_u32(uint u) {
    uint state = u * 747796405u + 2891336453u;
    uint word = ((state >> ((state >> 28u) + 4u)) ^ state) * 277803737u;
    return (word >> 22u) ^ word;
}

uint nm_hash_uvec2(uvec2 v) {
    return nm_hash_u32(v.x ^ nm_hash_u32(v.y));
}

uint nm_hash_uvec3(uvec3 v) {
    return nm_hash_u32(v.x ^ nm_hash_u32(v.y ^ nm_hash_u32(v.z)));
}

uint nm_hash_uvec4(uvec4 v) {
    return nm_hash_u32(v.x ^ nm_hash_u32(v.y ^ nm_hash_u32(v.z ^ nm_hash_u32(v.w))));
}

uvec3 nm_pcg3d(uvec3 v) {
    v = v * 1664525u + 1013904223u;
    v.x += v.y * v.z;
    v.y += v.z * v.x;
    v.z += v.x * v.y;
    v ^= v >> 16u;
    v.x += v.y * v.z;
    v.y += v.z * v.x;
    v.z += v.x * v.y;
    return v;
}

float nm_hash_to_unorm(uint h) {
    return float(h >> 8u) * (1.0 / 16777216.0);
}

uint nm_seed_u32(int seed) {
    return uint(seed);
}

uint nm_rand_u32(uint seed, uint index) {
    return nm_hash_uvec2(uvec2(seed, index));
}

float nm_rand_f32(uint seed, uint index) {
    return nm_hash_to_unorm(nm_rand_u32(seed, index));
}

int nm_lattice_i32(float x) {
    return int(floor(x));
}

ivec2 nm_lattice_ivec2(vec2 p) {
    return ivec2(floor(p));
}

ivec3 nm_lattice_ivec3(vec3 p) {
    return ivec3(floor(p));
}

uint nm_cell_hash2(ivec2 cell, uint seed) {
    return nm_hash_uvec3(uvec3(uint(cell.x), uint(cell.y), seed));
}

uint nm_cell_hash3(ivec3 cell, uint seed) {
    return nm_hash_uvec4(uvec4(uint(cell.x), uint(cell.y), uint(cell.z), seed));
}



uniform vec2 resolution;
uniform vec2 tileOffset;
uniform float balance;
uniform float roughness;
uniform vec3 inkColor;
uniform vec3 paperColor;

out vec4 fragColor;

float lum(vec3 c) { return dot(c, vec3(0.2126, 0.7152, 0.0722)); }

// Grain hash: PCG3D over the integer lattice cell, so WebGL2 and WebGPU
// agree bit-for-bit; the fold keeps negative cells unique.
float hash12(ivec2 cell) {
    uvec3 folded = uvec3(
        uint(cell.x >= 0 ? cell.x * 2 : -cell.x * 2 + 1),
        uint(cell.y >= 0 ? cell.y * 2 : -cell.y * 2 + 1),
        0u
    );
    return nm_hash_to_unorm(nm_pcg3d(folded).x);
}

float vnoise(vec2 p) {
    ivec2 i = ivec2(floor(p));
    vec2 f = fract(p);
    vec2 u = f * f * (3.0 - 2.0 * f);
    return mix(mix(hash12(i), hash12(i + ivec2(1, 0)), u.x),
               mix(hash12(i + ivec2(0, 1)), hash12(i + ivec2(1, 1)), u.x), u.y);
}

float fbm(vec2 p) {
    float v = 0.0;
    float a = 0.5;
    for (int i = 0; i < 5; i++) {
        v += a * vnoise(p);
        p *= 2.03;
        a *= 0.5;
    }
    return v;
}

vec3 tonemap2(float t, vec3 ink, vec3 paper) {
    return mix(ink, paper, clamp(t, 0.0, 1.0));
}

void nm_main() {
    vec2 uv = gl_FragCoord.xy / resolution;
    vec4 src = texture(inputTex, uv);
    vec4 blur = texture(blurTex, uv);

    // Tile-aware integer global pixel coordinate for the noise input, per
    // the grain lesson (oilPaint's oilPost precedent).
    vec2 globalCoord = floor(gl_FragCoord.xy) + tileOffset;

    float lumBlur = lum(blur.rgb);
    float grain = (fbm(globalCoord / 3.0) - 0.5) * (roughness / 100.0) * 0.35;
    float t = lumBlur + grain;

    float b = balance / 100.0;
    float aa = max(fwidth(t), 0.01) + (roughness / 100.0) * 0.05;
    float m = smoothstep(b - aa, b + aa, t);

    vec3 outColor = tonemap2(m, inkColor, paperColor);
    fragColor = vec4(outColor, src.a);
}
void main() {
    nm_main();
    fragColor = TDOutputSwizzle(fragColor);
}
