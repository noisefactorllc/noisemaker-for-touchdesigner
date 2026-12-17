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

// Wobble effect - offsets the entire frame using noise-driven jitter


uniform float time;
uniform float speed;
uniform float range;
uniform float wrap;

#define v_texCoord vUV.st
out vec4 fragColor;

const float TAU = 6.28318530717959;
const vec3 X_NOISE_SEED = vec3(17.0, 29.0, 11.0);
const vec3 Y_NOISE_SEED = vec3(41.0, 23.0, 7.0);

// Lattice hash: PCG3D over the integer corner, so WebGL2 and WebGPU agree
// bit-for-bit; the fold keeps negative corners unique.
float hash31(ivec3 cell) {
    uvec3 folded = uvec3(
        uint(cell.x >= 0 ? cell.x * 2 : -cell.x * 2 + 1),
        uint(cell.y >= 0 ? cell.y * 2 : -cell.y * 2 + 1),
        uint(cell.z >= 0 ? cell.z * 2 : -cell.z * 2 + 1)
    );
    return float(nm_pcg3d(folded).x) / float(0xffffffffu);
}

float noise3d(vec3 p) {
    ivec3 i = ivec3(floor(p));
    vec3 f = fract(p);
    f = f * f * (3.0 - 2.0 * f);

    float n000 = hash31(i);
    float n100 = hash31(i + ivec3(1, 0, 0));
    float n010 = hash31(i + ivec3(0, 1, 0));
    float n110 = hash31(i + ivec3(1, 1, 0));
    float n001 = hash31(i + ivec3(0, 0, 1));
    float n101 = hash31(i + ivec3(1, 0, 1));
    float n011 = hash31(i + ivec3(0, 1, 1));
    float n111 = hash31(i + ivec3(1, 1, 1));

    float x0 = mix(n000, n100, f.x);
    float x1 = mix(n010, n110, f.x);
    float x2 = mix(n001, n101, f.x);
    float x3 = mix(n011, n111, f.x);

    float y0 = mix(x0, x1, f.y);
    float y1 = mix(x2, x3, f.y);

    return mix(y0, y1, f.z);
}

float simplexValue(float t, float spd, vec3 seed) {
    float angle = t * TAU;
    // Include speed in the noise coordinates so output varies with speed even at time=0
    float z = cos(angle) * spd + seed.x + spd * 0.317;
    float w = sin(angle) * spd + seed.y + spd * 0.519;
    float n = noise3d(vec3(z, w, seed.z + spd * 0.1));
    return clamp(n, 0.0, 1.0);
}

vec2 applyWrap(vec2 uv) {
    int mode = int(wrap);
    if (mode == 0) {
        return abs(mod(uv + 1.0, 2.0) - 1.0);  // mirror
    } else if (mode == 1) {
        return fract(uv);  // repeat
    }
    return clamp(uv, 0.0, 1.0);  // clamp
}

void nm_main() {
    // Speed directly affects the noise sampling position
    // This ensures changing speed produces different noise values
    float spd = max(speed, 0.001);
    float r = max(range, 0.0);

    // Compute jitter offsets - speed affects both the noise input and output scale
    float xRandom = simplexValue(time + speed * 0.1, spd, X_NOISE_SEED);
    float yRandom = simplexValue(time + speed * 0.1, spd, Y_NOISE_SEED);

    // Scale offset by range - controls displacement amount
    float offsetScale = r * (0.01 + speed * 0.02);
    vec2 offset = (vec2(xRandom, yRandom) - 0.5) * offsetScale;

    // Apply offset to texture coordinate
    vec2 sampleCoord = v_texCoord + offset;
    sampleCoord = applyWrap(sampleCoord);

    vec4 sampled = texture(inputTex, sampleCoord);

    fragColor = sampled;
}
void main() {
    nm_main();
    fragColor = TDOutputSwizzle(fragColor);
}
