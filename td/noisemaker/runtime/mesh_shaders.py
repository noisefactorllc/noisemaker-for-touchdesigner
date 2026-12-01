"""mesh_shaders.py — TouchDesigner GLSL MAT shaders for the `render/meshRender` triangles pass.

The reference `render/meshRender/glsl/render.{vert,frag}` (authority pin: `scripts/test`) is a
bufferless `gl.drawArrays(gl.TRIANGLES, 0, meshPositions.w*h)` whose vertex shader texel-fetches
the mesh textures by `gl_VertexID` (webgl2.js triangles branch). TD has no bufferless draw, so
td_backend._build_triangles draws one instanced closed 3-gon (a Circle SOP polygon with 3
divisions; this TD build has no Triangle SOP) per complete triangle: the instance id and
per-instance corner recover the reference's linear vertex id as `TDInstanceID() * 3 +
gl_VertexID`, so each texel of the `meshPositions` texture becomes exactly one vertex and a
trailing partial triangle (texel count not a multiple of 3) rasterizes nothing, exactly as the
reference's `gl.drawArrays` truncation. Depth test (TD's fixed LESS compare when enabled), depth
writes, and back-face culling are GLSL MAT parameters set by the builder.

These are MAT vertex/pixel shaders (TDInstanceID / TDOutputSwizzle, direct gl_Position NDC), not
fullscreen TOP frags, so they live here rather than in the auto-transpiled shaders/ tree — the
same reasoning as deposit_shaders.py. Math below mirrors the authority verbatim; the only edits
are TD mechanics:
  * `uniform int wireframe;` -> `uniform float wireframe;` (TD's Vectors page is float-only),
    compared in-shader as `int(wireframe + 0.5) == 1`;
  * the authority's declared-but-unused `uniform vec2 resolution;` is dropped (it would waste a
    Vectors slot on a uniform the TD compiler strips);
  * `fragColor = vec4(color, 1.0)` goes through TDOutputSwizzle, the port's output convention.
"""

MESH_RENDER_VERT = """uniform sampler2D meshPositions;
uniform sampler2D meshNormals;
uniform float aspect;

// Mesh model transform uniforms
uniform float meshScale;
uniform float meshOffsetX;
uniform float meshOffsetY;
uniform float meshOffsetZ;

// View/camera uniforms
uniform float rotateX;
uniform float rotateY;
uniform float rotateZ;
uniform float viewScale;
uniform float posX;
uniform float posY;

// Output to fragment shader
out vec3 vNormal;
out vec2 vUV;
out vec3 vPosition;

// Rotation matrices
mat3 rotationX(float angle) {
    float c = cos(angle);
    float s = sin(angle);
    return mat3(
        1.0, 0.0, 0.0,
        0.0, c, -s,
        0.0, s, c
    );
}

mat3 rotationY(float angle) {
    float c = cos(angle);
    float s = sin(angle);
    return mat3(
        c, 0.0, s,
        0.0, 1.0, 0.0,
        -s, 0.0, c
    );
}

mat3 rotationZ(float angle) {
    float c = cos(angle);
    float s = sin(angle);
    return mat3(
        c, -s, 0.0,
        s, c, 0.0,
        0.0, 0.0, 1.0
    );
}

void main() {
    // The reference's bufferless draw: one vertex per meshPositions texel, gl_VertexID = the
    // texel's linear index. Here instance i corner c is that linear id.
    ivec2 texSize = textureSize(meshPositions, 0);
    int texWidth = texSize.x;
    int vid = TDInstanceID() * 3 + gl_VertexID;
    if (vid >= texSize.x * texSize.y) {
        // The reference draws exactly width*height vertices; its trailing partial triangle
        // rasterizes nothing. Park the padding vertices off-screen (the 2,2 sentinel the
        // viewport wrappers also use).
        gl_Position = vec4(2.0, 2.0, 0.0, 1.0);
        vNormal = vec3(0.0);
        vUV = vec2(0.0);
        vPosition = vec3(0.0);
        return;
    }

    // Compute texel coordinate from vertex ID
    int x = vid % texWidth;
    int y = vid / texWidth;

    // Read vertex data from textures
    vec4 posData = texelFetch(meshPositions, ivec2(x, y), 0);
    vec4 normalData = texelFetch(meshNormals, ivec2(x, y), 0);

    vec3 position = posData.xyz;
    vec3 normal = normalData.xyz;

    // Apply mesh model transforms (scale then offset)
    position = position * meshScale;
    position.x += meshOffsetX;
    position.y += meshOffsetY;
    position.z += meshOffsetZ;

    // Build rotation matrix (uniforms are in degrees)
    float deg2rad = 3.14159265 / 180.0;
    mat3 rotation = rotationZ(rotateZ * deg2rad) * rotationY(rotateY * deg2rad) * rotationX(rotateX * deg2rad);

    // Transform position and normal
    vec3 rotatedPos = rotation * position;
    vec3 rotatedNormal = rotation * normal;

    // Apply camera translation
    rotatedPos.x += posX;
    rotatedPos.y += posY;

    // Simple orthographic projection with scale
    vec2 clipPos = rotatedPos.xy * viewScale;

    // Adjust for aspect ratio
    clipPos.x /= aspect;

    // Orthographic depth: map Z to NDC range [0, 1] for depth buffer
    // Assuming mesh is roughly centered, use a reasonable depth range
    // nearZ = -10, farZ = 10 gives good precision for typical meshes
    float nearZ = -10.0;
    float farZ = 10.0;
    float ndcZ = (rotatedPos.z - nearZ) / (farZ - nearZ);  // Maps to [0, 1]

    // Output
    gl_Position = vec4(clipPos, ndcZ, 1.0);
    vNormal = rotatedNormal;
    vUV = vec2(float(x) / float(texWidth), float(y) / float(texSize.y));
    vPosition = rotatedPos;
}
"""

MESH_RENDER_FRAG = """uniform vec3 lightDirection;
uniform vec3 diffuseColor;
uniform float diffuseIntensity;
uniform vec3 specularColor;
uniform float specularIntensity;
uniform float shininess;
uniform vec3 ambientColor;
uniform float rimIntensity;
uniform float rimPower;
uniform vec3 meshColor;
uniform float wireframe;   // float (TD Vectors page is float-only); the reference declares int

in vec3 vNormal;
in vec2 vUV;
in vec3 vPosition;

layout(location = 0) out vec4 fragColor;

void main() {
    // Normalize inputs
    vec3 normal = normalize(vNormal);
    vec3 lightDir = normalize(lightDirection);

    // View direction (camera looking down -Z in orthographic)
    vec3 viewDir = vec3(0.0, 0.0, 1.0);

    // Ambient lighting
    vec3 ambient = ambientColor * meshColor;

    // Diffuse lighting (Lambertian)
    float diffuseFactor = max(dot(normal, lightDir), 0.0);
    vec3 diffuse = diffuseColor * diffuseFactor * meshColor * diffuseIntensity;

    // Specular lighting (Blinn-Phong)
    vec3 halfDir = normalize(lightDir + viewDir);
    float specAngle = max(dot(halfDir, normal), 0.0);
    float specularFactor = pow(specAngle, shininess);
    vec3 specular = specularColor * specularFactor * specularIntensity;

    // Fresnel rim lighting
    float rim = pow(1.0 - max(dot(normal, viewDir), 0.0), rimPower);
    vec3 rimLight = vec3(rim) * rimIntensity;

    // Combine lighting
    vec3 color = ambient + diffuse + specular + rimLight;

    // Wireframe mode: draw edges only (float uniform: the reference compares `wireframe == 1`)
    if (int(wireframe + 0.5) == 1) {
        // Use screen-space derivatives to detect edges
        vec3 ndx = dFdx(vNormal);
        vec3 ndy = dFdy(vNormal);
        float normalEdge = length(ndx) + length(ndy);

        if (normalEdge < 0.1) {
            discard;  // Discard interior pixels
        }
        color = meshColor;  // Wireframe is flat colored
    }

    // Gamma correction
    color = pow(color, vec3(1.0 / 2.2));

    fragColor = TDOutputSwizzle(vec4(color, 1.0));
}
"""


def shaders():
    """(vertex_src, fragment_src) for a `drawMode: triangles` mesh render pass."""
    return MESH_RENDER_VERT, MESH_RENDER_FRAG
