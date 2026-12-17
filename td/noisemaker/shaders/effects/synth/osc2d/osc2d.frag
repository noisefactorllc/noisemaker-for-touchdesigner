// NM_INPUTS: (none)
// NM_OUTPUT: fragColor
uniform vec2 resolution;
uniform vec2 tileOffset;
uniform vec2 fullResolution;
uniform float aspect;
uniform float time;
uniform int oscType;
uniform int frequency;
uniform float speed;
uniform float rotation;
uniform int seed;

out vec4 fragColor;

const float PI = 3.141592653589793;
const float TAU = 6.283185307179586;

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

// Simple 1D hash for noise
float hash11(int p, int s) {
    return nm_hash_to_unorm(nm_hash_uvec2(uvec2(uint(p), uint(s))));
}

// Value noise 1D - tiles at integer frequency boundaries
float tilingNoise1D(float x, float freq, int s) {
    // x is in [0, 1] range, scale by frequency
    float p = x * freq;
    float i = floor(p);
    float f = fract(p);
    f = f * f * (3.0 - 2.0 * f);  // smoothstep
    
    // Wrap indices for seamless tiling
    float i0 = mod(i, freq);
    float i1 = mod(i + 1.0, freq);
    
    float a = hash11(int(i0), s);
    float b = hash11(int(i1), s);
    
    return mix(a, b, f);
}

// Periodic value function: h/t Etienne Jacob
// https://bleuje.github.io/tutorial2/
// Python: periodic_value(time, value) = normalized_sine((time - value) * tau)
float periodicValue(float t, float v) {
    return (sin((t - v) * TAU) + 1.0) * 0.5;
}

// Rotate 2D coordinates
vec2 rotate2D(vec2 p, float angle) {
    float s = sin(angle);
    float c = cos(angle);
    return vec2(p.x * c - p.y * s, p.x * s + p.y * c);
}

// All oscillator functions return 0->1->0 over t=0..1
float oscSine(float t) {
    // Use half-cycle sine: 0->1->0 over t=0..1
    return sin(fract(t) * PI);
}

float oscLinear(float t) {
    // Triangle wave: 0->1->0 over t=0..1
    t = fract(t);
    return 1.0 - abs(t * 2.0 - 1.0);
}

float oscSawtooth(float t) {
    // Sawtooth: 0->1 over t=0..1
    return fract(t);
}

float oscSawtoothInv(float t) {
    // Inverted sawtooth: 1->0 over t=0..1
    return 1.0 - fract(t);
}

float oscSquare(float t) {
    // Square wave: 0 or 1
    return step(0.5, fract(t));
}

void nm_main() {
    vec2 globalCoord = gl_FragCoord.xy + tileOffset;
    vec2 res = fullResolution;
    if (res.x < 1.0) res = vec2(1024.0, 1024.0);

    // Normalized coordinates
    vec2 st = (gl_FragCoord.xy + tileOffset) / res;
    
    // Center for rotation
    st -= 0.5;
    st.x *= aspect;
    
    // Apply rotation
    float rotRad = rotation * PI / 180.0;
    st = rotate2D(st, rotRad);
    
    // Spatial position in [0, 1] for noise sampling
    float spatialPos = st.y + 0.5;
    float freq = float(frequency);
    
    // The oscillator value is based on position along y-axis
    // frequency controls how many bands appear across the image
    // speed controls how fast the animation runs
    float spatialPhase = st.y * freq;
    float timePhase = time * speed;
    float t = spatialPhase + timePhase;
    
    float val;
    if (oscType == 0) {
        // Sine
        val = oscSine(t);
    } else if (oscType == 1) {
        // Linear (triangle)
        val = oscLinear(t);
    } else if (oscType == 2) {
        // Sawtooth
        val = oscSawtooth(t);
    } else if (oscType == 3) {
        // Sawtooth inverted
        val = oscSawtoothInv(t);
    } else if (oscType == 4) {
        // Square
        val = oscSquare(t);
    } else if (oscType == 5) {
        // noise1d - scrolling version of noise2d
        // At t=0, must match noise2d exactly
        // Then scrolls the pattern over time
        float scrollOffset = fract(time * speed);
        float scrolledPos = fract(spatialPos + scrollOffset);
        
        // Same computation as noise2d at t=0
        float timeNoise = tilingNoise1D(scrolledPos, freq, seed + 12345);
        float valueNoise = tilingNoise1D(scrolledPos, freq, seed);
        float scaledTime = periodicValue(0.0, timeNoise) * speed;
        val = periodicValue(scaledTime, valueNoise);
    } else {
        // noise2d (oscType == 6) - two-stage periodic
        // Python: scaled_time = periodic_value(time, time_noise) * speed
        //         result = periodic_value(scaled_time, value_noise)
        
        // Get noise values at this spatial position (same sampling as noise1d)
        float timeNoise = tilingNoise1D(spatialPos, freq, seed + 12345);
        float valueNoise = tilingNoise1D(spatialPos, freq, seed);
        
        // Two-stage periodic: time -> periodic -> scale -> periodic
        float scaledTime = periodicValue(time, timeNoise) * speed;
        val = periodicValue(scaledTime, valueNoise);
    }
    
    fragColor = vec4(vec3(val), 1.0);
}
void main() {
    nm_main();
    fragColor = TDOutputSwizzle(fragColor);
}
