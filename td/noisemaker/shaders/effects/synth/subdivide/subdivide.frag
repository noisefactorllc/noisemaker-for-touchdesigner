// NM_INPUTS: inputTex=0
// NM_OUTPUT: fragColor
#define inputTex sTD2DInputs[0]
/*
 * Recursive grid subdivision with shapes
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
uniform float renderScale;
uniform float mode;
uniform float depth;
uniform float density;
uniform float seed;
uniform float fill;
uniform float outline;
uniform float inputMix;
uniform float wrap;
uniform float time;
uniform float speed;

out vec4 fragColor;

// Golden ratio for staggering level transitions
const float PHI = 1.618033988749895;

uint cellHash(ivec2 cell, int level, int channel, int animStep, int seedI) {
    return nm_hash_uvec4(uvec4(
        uint(cell.x + level * 7),
        uint(cell.y + level * 13),
        uint(seedI + channel),
        uint(animStep)
    ));
}

float cellRand(ivec2 cell, int level, int channel, int animStep, int seedI) {
    return nm_hash_to_unorm(cellHash(cell, level, channel, animStep, seedI));
}

// Shape functions (1.0 inside, 0.0 outside)
// All work in 1:1 aspect-corrected centered coords
float circleShape(vec2 centered) {
    return step(length(centered), 0.32);
}

float diamondShape(vec2 centered) {
    return step(abs(centered.x) + abs(centered.y), 0.32);
}

float squareShape(vec2 centered) {
    return step(max(abs(centered.x), abs(centered.y)), 0.28);
}

float arcShape(vec2 centered, float halfW, float halfH, uint h) {
    uint corner = h % 4u;
    vec2 origin;
    if (corner == 0u) origin = vec2(-halfW, -halfH);
    else if (corner == 1u) origin = vec2(halfW, -halfH);
    else if (corner == 2u) origin = vec2(-halfW, halfH);
    else origin = vec2(halfW, halfH);
    float dist = length(centered - origin);
    return step(dist, 0.7) * (1.0 - step(dist, 0.5));
}

float drawShape(int shapeType, vec2 centered, float halfW, float halfH, uint h) {
    if (shapeType == 0) return 1.0;  // solid
    if (shapeType == 1) return circleShape(centered);
    if (shapeType == 2) return diamondShape(centered);
    if (shapeType == 3) return squareShape(centered);
    if (shapeType == 4) return arcShape(centered, halfW, halfH, h);
    return 1.0;
}

float shadeFromHash(uint h) {
    uint idx = h % 5u;
    if (idx == 0u) return 0.15;
    if (idx == 1u) return 0.35;
    if (idx == 2u) return 0.55;
    if (idx == 3u) return 0.75;
    return 1.0;
}

void nm_main() {
    vec2 globalCoord = gl_FragCoord.xy + tileOffset;
    vec2 st = globalCoord / fullResolution;

    int maxDepth = int(round(depth));
    float dens = density / 100.0;
    int fillType = int(round(fill));
    int modeType = int(round(mode));
    int seedI = int(round(seed));
    int spdI = max(int(round(speed)), 0);
    int period = spdI * 2;
    float loopT = fract(time);
    float outlineWidthX = outline * renderScale / fullResolution.x;
    float outlineWidthY = outline * renderScale / fullResolution.y;

    // Subdivision loop
    vec2 cellMin = vec2(0.0);
    vec2 cellMax = vec2(1.0);
    bool isOutline = false;

    for (int level = 0; level < 6; level++) {
        if (level >= maxDepth) break;

        // Stagger each level's periodic transitions across the unit time loop,
        // anchored to floor(float(level) * PHI) at time = 0 for all speeds.
        float baseLevelOffset = float(level) * PHI;
        int baseLevelInt = int(floor(baseLevelOffset));
        int levelStep = baseLevelInt;
        if (period > 0) {
            int rawStep = int(floor(loopT * float(period) + fract(baseLevelOffset)));
            levelStep = baseLevelInt + (((rawStep % period) + period) % period);
        }
        ivec2 levelCell = nm_lattice_ivec2(cellMin * 1000.0);
        float h = cellRand(levelCell, level, 0, levelStep, seedI);

        if (h < dens) {
            // Skip splits that would create too-narrow cells (max 5:1 aspect)
            float cellW = (cellMax.x - cellMin.x) * fullResolution.x;
            float cellH = (cellMax.y - cellMin.y) * fullResolution.y;
            bool canSplitH = min(cellW, cellH * 0.5) / max(cellW, cellH * 0.5) >= 0.2;
            bool canSplitV = min(cellW * 0.5, cellH) / max(cellW * 0.5, cellH) >= 0.2;

            if (modeType == 0) {
                float dir = cellRand(levelCell, level, 1, levelStep, seedI);
                int splitDir = -1;
                if (dir < 0.5) {
                    if (canSplitH) splitDir = 0;
                    else if (canSplitV) splitDir = 1;
                } else {
                    if (canSplitV) splitDir = 1;
                    else if (canSplitH) splitDir = 0;
                }
                if (splitDir == 0) {
                    float mid = (cellMin.y + cellMax.y) * 0.5;
                    if (abs(st.y - mid) < outlineWidthY) isOutline = true;
                    if (st.y < mid) cellMax.y = mid;
                    else cellMin.y = mid;
                } else if (splitDir == 1) {
                    float mid = (cellMin.x + cellMax.x) * 0.5;
                    if (abs(st.x - mid) < outlineWidthX) isOutline = true;
                    if (st.x < mid) cellMax.x = mid;
                    else cellMin.x = mid;
                }
            } else {
                if (canSplitH && canSplitV) {
                    vec2 mid = (cellMin + cellMax) * 0.5;
                    if (abs(st.x - mid.x) < outlineWidthX || abs(st.y - mid.y) < outlineWidthY) {
                        isOutline = true;
                    }
                    if (st.x < mid.x) cellMax.x = mid.x;
                    else cellMin.x = mid.x;
                    if (st.y < mid.y) cellMax.y = mid.y;
                    else cellMin.y = mid.y;
                }
            }
        }
    }

    // Cell properties
    vec2 cellSize = cellMax - cellMin;
    vec2 cellUv = (st - cellMin) / cellSize;

    // 1:1 aspect-corrected coords, scaled to fit shorter side
    float cellPixelW = cellSize.x * fullResolution.x;
    float cellPixelH = cellSize.y * fullResolution.y;
    float minDim = min(cellPixelW, cellPixelH);
    vec2 centered = cellUv - 0.5;
    centered.x *= cellPixelW / minDim;
    centered.y *= cellPixelH / minDim;
    float halfW = cellPixelW / minDim * 0.5;
    float halfH = cellPixelH / minDim * 0.5;

    // Visual properties crossfade periodically between current and next state,
    // anchored to floor(PHI * 7.0) and smoothstep(fract(PHI * 7.0)) at time = 0.
    float baseVisualOffset = PHI * 7.0;
    int baseVisualInt = int(floor(baseVisualOffset));
    float baseVisualFrac = fract(baseVisualOffset);
    int curVisualStep = baseVisualInt;
    int nextVisualStep = baseVisualInt + 1;
    float visualBlend = smoothstep(0.0, 1.0, baseVisualFrac);
    if (period > 0) {
        float visualPhase = loopT * float(period) + baseVisualFrac;
        int rawVis = int(floor(visualPhase));
        int stepOff = ((rawVis % period) + period) % period;
        int nextOff = (stepOff + 1) % period;
        curVisualStep = baseVisualInt + stepOff;
        nextVisualStep = baseVisualInt + nextOff;
        visualBlend = smoothstep(0.0, 1.0, fract(visualPhase));
    }

    ivec2 finalCell = nm_lattice_ivec2(cellMin * 1000.0);

    // Crossfade shades
    float shade = mix(
        shadeFromHash(cellHash(finalCell, 0, 2, curVisualStep, seedI)),
        shadeFromHash(cellHash(finalCell, 0, 2, nextVisualStep, seedI)),
        visualBlend);
    float bgShade = mix(
        shadeFromHash(cellHash(finalCell, 0, 8, curVisualStep, seedI)),
        shadeFromHash(cellHash(finalCell, 0, 8, nextVisualStep, seedI)),
        visualBlend);

    // Crossfade shapes (dissolve between current and next)
    int curShapeType = fillType;
    int nextShapeType = fillType;
    if (modeType == 0) {
        curShapeType = 0;
        nextShapeType = 0;
    } else if (fillType == 5) {
        curShapeType = int(cellHash(finalCell, 0, 3, curVisualStep, seedI) % 5u);
        nextShapeType = int(cellHash(finalCell, 0, 3, nextVisualStep, seedI) % 5u);
    }
    uint curCorner = cellHash(finalCell, 0, 4, curVisualStep, seedI);
    uint nextCorner = cellHash(finalCell, 0, 4, nextVisualStep, seedI);
    float curMask = drawShape(curShapeType, centered, halfW, halfH, curCorner);
    float nextMask = drawShape(nextShapeType, centered, halfW, halfH, nextCorner);
    float shapeMask = mix(curMask, nextMask, visualBlend);

    float color = mix(bgShade, shade, shapeMask);
    vec3 result = vec3(color);

    // Input texture blend (scaled to wider side, aspect-preserving)
    float blend = inputMix / 100.0;
    if (blend > 0.0) {
        float curTexScale = 0.3 + cellRand(finalCell, 0, 5, curVisualStep, seedI) * 0.7;
        float nextTexScale = 0.3 + cellRand(finalCell, 0, 5, nextVisualStep, seedI) * 0.7;
        float texScale = mix(curTexScale, nextTexScale, visualBlend);

        vec2 texUv = cellUv;
        // Correct for aspect ratio difference between cell and texture
        float cellAspect = (cellSize.x * fullResolution.x) / (cellSize.y * fullResolution.y);
        float texAspect = fullResolution.x / fullResolution.y;
        float ratio = cellAspect / texAspect;
        if (ratio > 1.0) {
            texUv.x = 0.5 + (texUv.x - 0.5) * ratio;
        } else {
            texUv.y = 0.5 + (texUv.y - 0.5) / ratio;
        }
        texUv = texUv * texScale;
        texUv.x += mix(
            cellRand(finalCell, 0, 6, curVisualStep, seedI),
            cellRand(finalCell, 0, 6, nextVisualStep, seedI),
            visualBlend) * (1.0 - texScale);
        texUv.y += mix(
            cellRand(finalCell, 0, 7, curVisualStep, seedI),
            cellRand(finalCell, 0, 7, nextVisualStep, seedI),
            visualBlend) * (1.0 - texScale);
        // Apply wrap mode
        int wrapMode = int(round(wrap));
        if (wrapMode == 0) {
            texUv = abs(mod(texUv + 1.0, 2.0) - 1.0);
        } else if (wrapMode == 1) {
            texUv = mod(texUv, 1.0);
        } else {
            texUv = clamp(texUv, 0.0, 1.0);
        }
        vec3 inputColor = texture(inputTex, texUv).rgb;
        result = mix(result, inputColor, blend);
    }

    // Outline (black, drawn after texture so it stays visible)
    if (isOutline && outline > 0.0) {
        result = vec3(0.0);
    }

    fragColor = vec4(result, 1.0);
}
void main() {
    nm_main();
    fragColor = TDOutputSwizzle(fragColor);
}
