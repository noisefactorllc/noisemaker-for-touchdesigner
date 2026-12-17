// NM_INPUTS: inputTex=0
// NM_OUTPUT: fragColor
#define inputTex sTD2DInputs[0]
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

// Snow effect: blends animated static noise into the source image.

const uint CHANNEL_COUNT = 4u;
const float TAU = 6.283185307179586;
const vec3 TIME_SEED_OFFSETS = vec3(97.0, 57.0, 131.0);
const vec3 STATIC_SEED = vec3(37.0, 17.0, 53.0);
const vec3 LIMITER_SEED = vec3(113.0, 71.0, 193.0);



uniform vec2 resolution;
uniform vec2 tileOffset;
uniform vec2 fullResolution;
uniform float alpha;
uniform float time;
uniform float pause;
uniform float density;

out vec4 fragColor;

uint as_u32(float value) {
    return uint(max(round(value), 0.0));
}

float clamp_01(float value) {
    return clamp(value, 0.0, 1.0);
}

float normalized_sine(float value) {
    return (sin(value) + 1.0) * 0.5;
}

float periodic_value(float time, float value) {
    return normalized_sine((time - value) * TAU);
}

// Static-noise hash: PCG3D over the integer global pixel cell with the
// float phase (the z coordinate) folded in as exact f32 bits, so WebGL2
// and WebGPU agree bit-for-bit; the fold keeps negative cells unique.
float snow_hash(ivec2 cell, uint phase_bits) {
    uvec3 folded = uvec3(
        uint(cell.x >= 0 ? cell.x * 2 : -cell.x * 2 + 1),
        uint(cell.y >= 0 ? cell.y * 2 : -cell.y * 2 + 1),
        phase_bits
    );
    return nm_hash_to_unorm(nm_pcg3d(folded).x);
}

float snow_noise(vec2 coord, float time, float speed, vec3 seed) {
    float phase = fract(time);
    float angle = phase * TAU;
    float z_base = cos(angle) * speed;
    ivec2 base_cell = ivec2(coord + seed.xy);
    float base_value = snow_hash(base_cell, floatBitsToUint(z_base + seed.z));

    if (speed == 0.0 || phase == 0.0) {
        return base_value;
    }

    vec3 time_seed = seed + TIME_SEED_OFFSETS;
    ivec2 time_cell = ivec2(coord + time_seed.xy);
    float time_value = snow_hash(time_cell, floatBitsToUint(1.0 + time_seed.z));
    float scaled_time = periodic_value(phase, time_value) * speed;
    float periodic = periodic_value(scaled_time, base_value);
    return clamp(periodic, 0.0, 1.0);
}

void nm_main() {
    vec2 globalCoord = gl_FragCoord.xy + tileOffset;
    ivec2 coords = ivec2(int(gl_FragCoord.x), int(gl_FragCoord.y));
    vec4 texel = texelFetch(inputTex, coords, 0);

    float alphaVal = clamp(alpha, 0.0, 1.0);
    if (alphaVal == 0.0) {
        fragColor = texel;
        return;
    }

    vec2 pixelCoord = vec2(gl_FragCoord.x + tileOffset.x, gl_FragCoord.y + tileOffset.y);
    float timeVal = pause > 0.5 ? 0.0 : time;
    float speedVal = 100.0;

    float static_value = snow_noise(pixelCoord, timeVal, speedVal, STATIC_SEED);
    float limiter_value = snow_noise(pixelCoord, timeVal, speedVal, LIMITER_SEED);
    float d = max(density * 0.01, 0.0001);
    float exponent = (1.0 - d) / d;
    float limiter_mask = pow(min(limiter_value, 0.99), exponent) * alphaVal;

    vec3 static_color = vec3(static_value);
    vec3 mixed_rgb = mix(texel.xyz, static_color, vec3(limiter_mask));

    fragColor = vec4(mixed_rgb, texel.w);
}
void main() {
    nm_main();
    fragColor = TDOutputSwizzle(fragColor);
}
