// NM_INPUTS: inputTex=0
// NM_OUTPUT: fragColor
#define inputTex sTD2DInputs[0]
/*
 * Lens Warp - Noise-driven radial lens distortion
 * Follows filter/warp pattern: Perlin noise displacement with singularity mask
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
uniform vec2 fullResolution;
uniform float time;
uniform float displacement;
uniform float speed;
uniform bool antialias;

out vec4 fragColor;

#define PI 3.14159265359
#define TAU 6.28318530718

// Integer PCG PRNG via shared/hash.glsl
vec3 prng_i32(ivec3 p) {
    uvec3 folded = uvec3(
        p.x >= 0 ? uint(p.x) * 2u : uint(-p.x) * 2u + 1u,
        p.y >= 0 ? uint(p.y) * 2u : uint(-p.y) * 2u + 1u,
        p.z >= 0 ? uint(p.z) * 2u : uint(-p.z) * 2u + 1u
    );
    uvec3 h = nm_pcg3d(folded);
    return vec3(nm_hash_to_unorm(h.x), nm_hash_to_unorm(h.y), nm_hash_to_unorm(h.z));
}

float smootherstep(float x) {
    return x * x * x * (x * (x * 6.0 - 15.0) + 10.0);
}

float smoothlerp(float x, float a, float b) {
    return a + smootherstep(x) * (b - a);
}

float grid(vec2 st, ivec2 cell, float loopT) {
    float angle = prng_i32(ivec3(cell, 1)).r * TAU;
    angle += loopT * TAU * speed;
    vec2 gradient = vec2(cos(angle), sin(angle));
    vec2 dist = st - vec2(cell);
    return dot(gradient, dist);
}

float perlinNoise(vec2 st, vec2 noiseScale, float loopT) {
    st *= noiseScale;
    vec2 cell = floor(st);
    ivec2 cellI = ivec2(cell);
    float tl = grid(st, cellI, loopT);
    float tr = grid(st, cellI + ivec2(1, 0), loopT);
    float bl = grid(st, cellI + ivec2(0, 1), loopT);
    float br = grid(st, cellI + ivec2(1, 1), loopT);
    float upper = smoothlerp(st.x - cell.x, tl, tr);
    float lower = smoothlerp(st.x - cell.x, bl, br);
    float val = smoothlerp(st.y - cell.y, upper, lower);
    return val * 0.5 + 0.5;
}

void nm_main() {
    vec2 fullRes = fullResolution.x > 0.0 ? fullResolution : resolution;
    float aspectRatio = fullRes.x / fullRes.y;
    vec2 uv = (gl_FragCoord.xy + tileOffset) / fullRes;
    float loopT = fract(time);

    // Clamp displacement to stay within overlap and avoid seams
    float maxDisplacementUV = 256.0 / fullRes.x;
    float clampedDisplacement = clamp(displacement, -maxDisplacementUV, maxDisplacementUV);

    // Singularity mask: distance from center, pow(5)
    // Concentrates warp at edges, center stays stable
    vec2 delta = abs(uv - vec2(0.5));
    vec2 scaled = vec2(delta.x * aspectRatio, delta.y);
    float maxRadius = length(vec2(aspectRatio * 0.5, 0.5));
    float mask = pow(clamp(length(scaled) / maxRadius, 0.0, 1.0), 5.0);

    // Two independent Perlin noise fields for X and Y displacement
    vec2 noiseCoord = uv * vec2(aspectRatio, 1.0);
    float noiseX = perlinNoise(noiseCoord + 42.0, vec2(2.0), loopT);
    float noiseY = perlinNoise(noiseCoord + 97.0, vec2(2.0), loopT);

    // Apply displacement, masked to edges
    uv.x += (noiseX - 0.5) * clampedDisplacement * mask;
    uv.y += (noiseY - 0.5) * clampedDisplacement * mask;

    // Wrap (mirror)
    uv = abs(mod(uv + 1.0, 2.0) - 1.0);

    // Convert to local UV for tile-aware sampling
    vec2 localUV = (uv * fullRes - tileOffset) / resolution;
    localUV = clamp(localUV, 0.0, 1.0);

    if (antialias) {
        vec2 dx = dFdx(uv);
        vec2 dy = dFdy(uv);
        vec4 col = vec4(0.0);
        
        vec2 sUV = ((uv + dx * -0.375 + dy * -0.125) * fullRes - tileOffset) / resolution;
        col += texture(inputTex, clamp(sUV, 0.0, 1.0));
        
        sUV = ((uv + dx *  0.125 + dy * -0.375) * fullRes - tileOffset) / resolution;
        col += texture(inputTex, clamp(sUV, 0.0, 1.0));
        
        sUV = ((uv + dx *  0.375 + dy *  0.125) * fullRes - tileOffset) / resolution;
        col += texture(inputTex, clamp(sUV, 0.0, 1.0));
        
        sUV = ((uv + dx * -0.125 + dy *  0.375) * fullRes - tileOffset) / resolution;
        col += texture(inputTex, clamp(sUV, 0.0, 1.0));
        
        fragColor = col * 0.25;
    } else {
        fragColor = texture(inputTex, localUV);
    }
}
void main() {
    nm_main();
    fragColor = TDOutputSwizzle(fragColor);
}
