// NM_INPUTS: inputTex=0 simplifiedTex=1
// NM_OUTPUT: fragColor
#define inputTex sTD2DInputs[0]
#define simplifiedTex sTD2DInputs[1]
/*
 * Watercolor - composite pass: pigment pooling, paper granulation, warm
 * paper tint, and a flat-wash lift applied on top of the median-simplified
 * color washes (global_wc_state, produced by the seed + wcSimplify passes).
 *
 * edge = Sobel gradient luminance-gradient magnitude computed ON THE SIMPLIFIED texture
 * (not the original input), so pigment darkens along the boundaries of the
 * SIMPLIFIED regions -- the same region edges a real wash would pool
 * against -- rather than every high-frequency detail in the source.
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
uniform float shadowIntensity;
uniform float paperTexture;

out vec4 fragColor;

// Paper-granulation hash: PCG3D over the integer lattice cell, so WebGL2
// and WebGPU agree bit-for-bit; the fold keeps negative cells unique.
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

float lum(vec3 c) { return dot(c, vec3(0.2126, 0.7152, 0.0722)); }

// Sobel gradient gradient, applied to the SIMPLIFIED texture (pigment pooling edges).
vec2 lumGradientSimplified(vec2 uv) {
    vec2 px = 1.0 / resolution;
    float tl = lum(texture(simplifiedTex, uv + px * vec2(-1.0,  1.0)).rgb);
    float  l = lum(texture(simplifiedTex, uv + px * vec2(-1.0,  0.0)).rgb);
    float bl = lum(texture(simplifiedTex, uv + px * vec2(-1.0, -1.0)).rgb);
    float tr = lum(texture(simplifiedTex, uv + px * vec2( 1.0,  1.0)).rgb);
    float  r = lum(texture(simplifiedTex, uv + px * vec2( 1.0,  0.0)).rgb);
    float br = lum(texture(simplifiedTex, uv + px * vec2( 1.0, -1.0)).rgb);
    float  t = lum(texture(simplifiedTex, uv + px * vec2( 0.0,  1.0)).rgb);
    float  b = lum(texture(simplifiedTex, uv + px * vec2( 0.0, -1.0)).rgb);
    return vec2(tr + 2.0 * r + br - tl - 2.0 * l - bl,
                tl + 2.0 * t + tr - bl - 2.0 * b - br);
}

void nm_main() {
    vec2 uv = gl_FragCoord.xy / resolution;
    vec4 src = texture(inputTex, uv);
    vec3 simplified = texture(simplifiedTex, uv).rgb;

    float edge = length(lumGradientSimplified(uv));

    // Pigment pooling: darken along simplified-region boundaries, the way
    // watercolor pigment collects and dries darker at the edge of a wet wash.
    float pool = shadowIntensity / 100.0 * 0.7 * smoothstep(0.05, 0.4, edge);
    vec3 c = simplified * (1.0 - pool);

    // Paper granulation: hash/noise coordinate is the integer, tile-aware
    // global pixel index so the grain
    // aligns across GL/WGPU and across render tiles. Both the grain
    // strength and the warm paper tint are gated by paperTexture, so
    // paperTexture=0 yields a smooth, untinted wash and paperTexture=100
    // is full grain plus full tint.
    vec2 gc = floor(gl_FragCoord.xy) + tileOffset;
    c *= mix(1.0, 0.92 + 0.08 * vnoise(gc / 3.5), clamp(paperTexture, 0.0, 100.0) / 100.0);
    c = mix(c, c * vec3(1.02, 1.0, 0.95), paperTexture / 100.0);

    // Wash lift: on flat washes (edge near 0, i.e. far from any
    // pigment-pooled boundary) lift the color very slightly toward its own
    // luminance (desaturate) and brighten a touch, as if the pigment thinned
    // out there and let the white paper glow through -- the complement of
    // the pooling darkening above, strongest exactly where pooling is
    // weakest (same `edge` field, inverted falloff).
    float flatness = 1.0 - smoothstep(0.0, 0.15, edge);
    c = mix(c, vec3(lum(c)), flatness * 0.12);
    c *= 1.0 + flatness * 0.05;

    fragColor = vec4(clamp(c, 0.0, 1.0), src.a);
}
void main() {
    nm_main();
    fragColor = TDOutputSwizzle(fragColor);
}
