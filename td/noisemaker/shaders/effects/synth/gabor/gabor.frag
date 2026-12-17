// NM_INPUTS: (none)
// NM_OUTPUT: fragColor
/*
 * Gabor noise — sparse convolution of anisotropic Gabor kernels.
 * Each grid cell scatters random impulse points; the final value is the sum
 * of Gabor kernel contributions from the 3×3 cell neighborhood.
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

// Integer PCG PRNG: lattice hashes take ivec3 inputs so WebGL2
// and WebGPU agree bit-for-bit; the fold keeps negative cells unique.
uniform vec2 resolution;
uniform vec2 tileOffset;
uniform vec2 fullResolution;
uniform float time;
uniform float seed;
uniform float scale;
uniform float orientation;
uniform float bandwidth;
uniform float isotropy;
uniform float density;
uniform float octaves;
uniform float speed;
out vec4 fragColor;

#define PI 3.14159265359
#define TAU 6.28318530718

// Integer PCG PRNG: lattice hashes take ivec3 inputs so WebGL2
// and WebGPU agree bit-for-bit; the fold keeps negative cells unique.
vec3 prng_i32(ivec3 p) {
    uvec3 folded = uvec3(
        p.x >= 0 ? uint(p.x) * 2u : uint(-p.x) * 2u + 1u,
        p.y >= 0 ? uint(p.y) * 2u : uint(-p.y) * 2u + 1u,
        p.z >= 0 ? uint(p.z) * 2u : uint(-p.z) * 2u + 1u
    );
    return vec3(nm_pcg3d(folded)) / float(0xffffffffu);
}

float map(float value, float inMin, float inMax, float outMin, float outMax) {
    return outMin + (outMax - outMin) * (value - inMin) / (inMax - inMin);
}

// Sum Gabor kernels from 3×3 cell neighborhood
float gaborNoise(vec2 st, float freq, float sigma, float baseAngle, float iso, int impulses, float t, int seedO) {
    vec2 cell = floor(st);
    vec2 frac = fract(st);
    ivec2 cellI = ivec2(cell);
    float sum = 0.0;

    for (int dy = -1; dy <= 1; dy++) {
        for (int dx = -1; dx <= 1; dx++) {
            vec2 neighbor = vec2(float(dx), float(dy));
            ivec2 cellId = cellI + ivec2(dx, dy);

            for (int k = 0; k < 8; k++) {
                if (k >= impulses) break;

                // Random impulse position and properties
                vec3 r1 = prng_i32(ivec3(cellId, seedO + k * 7));
                vec3 r2 = prng_i32(ivec3(seedO + k * 13, cellId));

                vec2 impulsePos = r1.xy;
                // Animate with time*TAU for clean 0-1 looping
                impulsePos += vec2(sin(t + r2.x * TAU), cos(t + r2.y * TAU)) * 0.15;

                vec2 delta = neighbor + impulsePos - frac;

                // Per-impulse orientation: blend between fixed angle and random
                float angle = mix(baseAngle, r2.z * TAU, iso);
                vec2 dir = vec2(cos(angle), sin(angle));

                // Random weight ±1
                float weight = r1.z < 0.5 ? -1.0 : 1.0;

                float envelope = exp(-dot(delta, delta) / (2.0 * sigma * sigma));
                float phase = TAU * freq * dot(dir, delta);
                sum += weight * envelope * cos(phase);
            }
        }
    }
    return sum;
}

void nm_main() {
    vec2 globalCoord = gl_FragCoord.xy + tileOffset;
    vec2 st = globalCoord / fullResolution.y;

    float freq = map(scale, 1.0, 100.0, 20.0, 1.0);
    float sigma = map(bandwidth, 1.0, 100.0, 0.05, 0.35);
    float baseAngle = orientation * PI / 180.0;
    float iso = isotropy / 100.0;
    int impulses = int(density);
    int oct = int(octaves);
    int seedI = int(seed);
    float spd = floor(speed);
    float t = time * TAU * spd;

    vec2 p = st * freq;

    // Fractal octave summation. Centered per-octave kernels with an RMS weight
    // norm keep the summed distribution's spread constant across octave counts.
    float value = 0.0;
    float weightNormAcc = 0.0;
    float amplitude = 1.0;
    vec2 pOct = p;

    for (int i = 0; i < 5; i++) {
        if (i >= oct) break;
        float octFreq = 1.0 + float(i) * 0.5;
        float octSigma = sigma / (1.0 + float(i) * 0.5);
        float fi = float(i);
        value += amplitude * gaborNoise(pOct, octFreq, octSigma, baseAngle, iso, impulses, t + fi * 3.7, seedI + i * 17);
        weightNormAcc += amplitude * amplitude;
        amplitude *= 0.5;
        pOct *= 2.0;
    }
    value /= sqrt(max(weightNormAcc, 1e-12));

    float n = 1.0 / (1.0 + exp(-value * 3.0));
    fragColor = vec4(vec3(n), 1.0);
}
void main() {
    nm_main();
    fragColor = TDOutputSwizzle(fragColor);
}
