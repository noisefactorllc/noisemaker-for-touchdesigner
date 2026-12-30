"""Per-frame engine globals — port of reference/04 §10.1 `updateGlobalUniforms`.

These are the uniforms every effect shader may read (the reference declares whichever it
needs: `time`, `resolution`, `tileOffset`, `fullResolution`, `aspectRatio`, `renderScale`,
`seed` is per-effect not engine). Pure Python so it is unit-testable with stock python3; the
`uniform_binder` feeds the resulting dict onto each GLSL TOP.

`time` is normalized **0..1** (reference/04 §10), wrapping each animation loop — NOT wall
clock. For deterministic parity renders the pipeline pins it to a fixed value (e.g. 0.25).
TouchDesigner has no built-in time uniform, so we supply our own with the reference's exact
semantics rather than `absTime.seconds`.
"""
import math


def _finite_axis(value):
    """A size as a float, with a non-finite (NaN/Infinity) axis mapped to 0.

    A 0 axis already has defined uniform semantics (aspect 1.0, reciprocal 0.0);
    NaN/Infinity would instead propagate into every shader that reads
    `resolution` / `invFullResolution`, so they take the same safe path."""
    try:
        number = float(value)
    except OverflowError:
        # An int beyond the double range saturates to Infinity (JS Number()), never raises.
        number = float('-inf') if value < 0 else float('inf')
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def engine_uniforms(width, height, time, *, frame=0, delta_time=0.0,
                    tile_offset=None, full_resolution=None, render_scale=1.0):
    """Build the engine-global uniform dict for one frame (reference/04 §10.1)."""
    w = _finite_axis(width)
    h = _finite_axis(height)
    aspect_value = w / h if h else 1.0

    if full_resolution is not None:
        fr = [_finite_axis(full_resolution[0]), _finite_axis(full_resolution[1])]
        full_aspect = fr[0] / fr[1] if fr[1] else aspect_value
    else:
        fr = [w, h]
        full_aspect = aspect_value

    # The stable renderers consume the default view even without a scene.
    near, far = 0.1, 1000.0
    tangent = 0.5773502691896257
    focal = 1 / tangent
    depth = 1 / (near - far)

    # `g.renderScale = _renderScale || 1.0` (reference/04 §10.1): JS `||` treats
    # NaN as falsy just like 0/''/null, so a NaN scale must fall back to 1.0 and
    # never reach a shader as a NaN multiplier.
    if render_scale != render_scale:
        render_scale = 1.0

    # Correctly-rounded reciprocals (reference/04 §10.1): shaders multiply by
    # these instead of dividing so a relaxed-math backend never lowers the
    # division to an approximate reciprocal multiply (aspectInv backs
    # rotate2D's final rescale; invFullResolution backs the uv chain).
    return {
        'viewPosition': [0.0, 0.0, 5.0],
        'viewNear': near, 'viewFar': far,
        'viewTanHalfFov': tangent, 'viewOrthoHeight': 2.0,
        'viewMatrix': [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, -5, 1],
        'projectionMatrix': [
            focal / (full_aspect or 1), 0, 0, 0, 0, focal, 0, 0,
            0, 0, (far + near) * depth, -1, 0, 0, 2 * far * near * depth, 0,
        ],
        'time': float(time),
        'deltaTime': float(delta_time),
        'frame': int(frame),
        'resolution': [w, h],
        'tileOffset': list(tile_offset) if tile_offset is not None else [0.0, 0.0],
        'fullResolution': fr,
        'aspect': full_aspect,
        'aspectRatio': full_aspect,
        'aspectInv': 1.0 / full_aspect if full_aspect else 0.0,
        'invFullResolution': [1.0 / fr[0] if fr[0] else 0.0,
                              1.0 / fr[1] if fr[1] else 0.0],
        'renderScale': float(render_scale) if render_scale else 1.0,
    }


# Names that are engine-supplied (so the binder can tell them apart from effect params,
# and the builder knows not to expect them in pass.uniforms).
ENGINE_UNIFORM_NAMES = frozenset({
    'time', 'deltaTime', 'frame', 'resolution', 'tileOffset',
    'fullResolution', 'aspect', 'aspectRatio', 'aspectInv',
    'invFullResolution', 'renderScale',
    'viewPosition', 'viewNear', 'viewFar', 'viewTanHalfFov', 'viewOrthoHeight',
    'viewMatrix', 'projectionMatrix',
})
