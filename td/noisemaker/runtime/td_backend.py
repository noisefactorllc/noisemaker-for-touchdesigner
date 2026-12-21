"""The network builder — RenderGraph -> a TouchDesigner TOP network.

This is the TD analogue of the imperative `NMRenderBackend`/`rd_backend` of the Unity/Godot
ports, but simpler: TouchDesigner has a pull-based cook graph, so we BUILD a static network
of operators ONCE and the engine re-cooks it each frame. Each render-graph pass becomes a
GLSL TOP (effect) or Null TOP (blit); `inputs` become TOP connections; `uniforms` become
Vectors-page entries; `defines` become injected `#define` lines; global surfaces o0..o7 /
state become Feedback TOPs (via `surface_manager`).

Touches the TouchDesigner Python API — only runs inside a TD process.

Coverage:
  * Single-pass path: effect passes (single output), blit passes, pooled-texture wiring,
    per-pass define overrides, named-input -> sTD2DInputs ordering, custom resolution/format,
    uniform binding, `repeat` unrolled into chained GLSL TOPs (automated counts pre-unroll their
    bounded maximum and select a stage without rebuilding; TD's Passes param has unreliable
    previous-pass feedback semantics and is deliberately not used).
  * MRT / agents / 3D: MRT outputs (draw_buffers>1) get a Render Select TOP per extra buffer;
    `drawMode:"points"` scatter via a Geometry COMP + GLSL MAT + Render TOP; std140 UBO effects
    (remap) via the Arrays page; cross-frame surface feedback via surface_manager.
"""
import os
import re

def _td(name):
    """Resolve a TouchDesigner operator-type / API global (glslTOP, baseCOMP, textDAT, …).

    TD injects these into DAT scopes via `from td import *`, but NOT into imported .py modules,
    so inside this package we must fetch them from the `td` module (importable anywhere in a TD
    process) — with a builtins fallback. Off-platform (stock python3) it raises, by design."""
    import td as _tdmod
    if hasattr(_tdmod, name):
        return getattr(_tdmod, name)
    import builtins
    if hasattr(builtins, name):
        return getattr(builtins, name)
    raise NameError('TouchDesigner global %r not found' % name)


def _in_td():
    try:
        import td  # noqa: F401
        return True
    except Exception:
        return False


from . import dim as _dim
from . import automation
from . import uniform_binder
from .engine_uniforms import engine_uniforms

# rgba* -> GLSL TOP `format` menu value. Linear, never sRGB (reference/04 §8).
FORMAT_MAP = {
    'rgba8': 'rgba8fixed', 'rgba8unorm': 'rgba8fixed',
    'rgba16f': 'rgba16float', 'rgba16float': 'rgba16float',
    'rgba32f': 'rgba32float', 'rgba32float': 'rgba32float',
}

_FORMAT_BYTES = {
    'rgba8': 4, 'rgba8unorm': 4, 'rgba8fixed': 4,
    'rgba16f': 8, 'rgba16float': 8,
    'rgba32f': 16, 'rgba32float': 16,
}
_FORMAT_FOR_BYTES = {4: 'rgba8fixed', 8: 'rgba16float', 16: 'rgba32float'}


def _mrt_storage_format(pass_, graph, max_color_bytes_per_sample=None):
    """Choose one common MRT format that fits TouchDesigner's attachment budget.

    A GLSL TOP requires every color buffer to use the same format. Preserve the
    widest graph-declared attachment format when it fits; otherwise step down to
    the widest common RGBA format whose aggregate byte cost fits the device.
    """
    budget = (_MAX_COLOR_BYTES_PER_SAMPLE if max_color_bytes_per_sample is None
              else max_color_bytes_per_sample)
    output_count = max(len(pass_.outputs), int(getattr(pass_, 'draw_buffers', 0) or 0), 1)
    requested_bytes = max(
        (_FORMAT_BYTES.get(getattr(graph.spec_for(tex_id), 'fmt', None), 8)
         for tex_id in pass_.outputs.values()),
        default=8,
    )
    for bytes_per_attachment in (16, 8, 4):
        if (bytes_per_attachment <= requested_bytes and
                bytes_per_attachment * output_count <= budget):
            return _FORMAT_FOR_BYTES[bytes_per_attachment]
    return 'rgba8fixed'

# Reference GL blend-factor names -> TouchDesigner GLSL MAT src/destblend menu values.
# Only the factors the deposit passes use (additive ONE/ONE + premultiplied OVER) are needed.
_BLEND_FACTOR_MAP = {
    'ONE': 'one',
    'ZERO': 'zero',
    'SRC_ALPHA': 'sa',
    'ONE_MINUS_SRC_ALPHA': 'omsa',
}

_NM_INPUTS_RE = re.compile(r'^//\s*NM_INPUTS:\s*(.*)$', re.M)


def _safe_name(s):
    return re.sub(r'[^A-Za-z0-9_]', '_', str(s))


def _parse_input_order(frag_text):
    """Read the `// NM_INPUTS: name=0 other=1` header the transpiler emits.
    Returns an ordered list of sampler names (index = list position)."""
    m = _NM_INPUTS_RE.search(frag_text)
    if not m:
        return []
    body = m.group(1).strip()
    if body in ('', '(none)'):
        return []
    pairs = []
    for tok in body.split():
        if '=' in tok:
            name, idx = tok.split('=', 1)
            try:
                pairs.append((int(idx), name))
            except ValueError:
                pairs.append((len(pairs), name))
    pairs.sort()
    return [name for _, name in pairs]


def _viewport_shader(frag, prior_indices, fold_out=None):
    """Restrict an effect draw to its authored box without resizing its target TOP."""
    outputs = re.findall(r'\bout\s+vec4\s+([A-Za-z_]\w*)\s*;', frag)
    if not outputs:
        raise ValueError('viewport pass has no vec4 fragment output')
    outside = []
    for index, name in enumerate(outputs):
        prior = prior_indices.get(index)
        value = ('texelFetch(sTD2DInputs[%d], ivec2(gl_FragCoord.xy), 0)' % prior
                 if prior is not None else 'vec4(0.0)')
        outside.append('        %s = TDOutputSwizzle(%s);' % (name, value))
    coordinate = ('nmViewportLogicalPixel(gl_FragCoord.xy)' if fold_out is not None
                  else 'gl_FragCoord.xy')
    prototype = ('vec2 nmViewportLogicalPixel(vec2 physical);\n'
                 if fold_out is not None else '')
    logical_pixel = (
        'vec2 nmViewportLogicalPixel(vec2 physical) {\n'
        '    ivec2 nm_p = ivec2(physical);\n'
        '    int nm_band = nm_p.x / NM_FOLD_VS;\n'
        '    if (nm_band >= NM_FOLD_BANDS) return vec2(1e30);\n'
        '    int nm_z = nm_band * NM_FOLD_M + nm_p.y / NM_FOLD_VS;\n'
        '    return vec2(float(nm_p.x - nm_band * NM_FOLD_VS) + 0.5,\n'
        '                float(nm_p.y % NM_FOLD_VS + nm_z * NM_FOLD_VS) + 0.5);\n'
        '}\n'
        if fold_out is not None else ''
    )
    return (
        'uniform vec4 nmViewportBox;\n'
        + prototype +
        '#define vUV vec3((' + coordinate + ' - nmViewportBox.xy) / nmViewportBox.zw, 0.0)\n'
        '#define main nmViewportMain\n' + frag + '\n'
        '#undef main\n'
        '#undef texelFetch\n' + logical_pixel +
        'void main() {\n'
        '    vec2 pixel = ' + coordinate + ';\n'
        '    if (pixel.x < nmViewportBox.x || pixel.y < nmViewportBox.y ||\n'
        '        pixel.x >= nmViewportBox.x + nmViewportBox.z ||\n'
        '        pixel.y >= nmViewportBox.y + nmViewportBox.w) {\n' +
        '\n'.join(outside) + '\n'
        '        return;\n'
        '    }\n'
        '    nmViewportMain();\n'
        '}\n'
    )


def _viewport_vertex_shader(vertex):
    """Map a deposit's clip positions into the authored viewport rectangle."""
    return (
        'uniform vec4 nmViewportBox;\n'
        'uniform vec2 nmTargetSize;\n'
        '#define main nmViewportMain\n' + vertex + '\n'
        '#undef main\n'
        'void main() {\n'
        '    nmViewportMain();\n'
        '    if (gl_Position.x == 2.0 && gl_Position.y == 2.0) return;\n'
        '    vec2 scale = nmViewportBox.zw / nmTargetSize;\n'
        '    vec2 offset = 2.0 * (nmViewportBox.xy + 0.5 * nmViewportBox.zw) '
        '/ nmTargetSize - 1.0;\n'
        '    gl_Position.xy = gl_Position.xy * scale + offset * gl_Position.w;\n'
        '}\n'
    )


def _viewport_deposit_shader(fragment):
    """Clip point and billboard fragments at the viewport's scissor bounds."""
    return (
        'uniform vec4 nmViewportBox;\n'
        '#define main nmViewportMain\n' + fragment + '\n'
        '#undef main\n'
        'void main() {\n'
        '    vec2 pixel = gl_FragCoord.xy;\n'
        '    if (pixel.x < nmViewportBox.x || pixel.y < nmViewportBox.y ||\n'
        '        pixel.x >= nmViewportBox.x + nmViewportBox.z ||\n'
        '        pixel.y >= nmViewportBox.y + nmViewportBox.w) discard;\n'
        '    nmViewportMain();\n'
        '}\n'
    )


class TDBackend:
    """Builds the static TouchDesigner TOP network for a Render Graph.

    GAP-004 texture-policy fields carried on TextureSpec (`filter` on 3D,
    `mipmaps`/`persistent` on 2D) are validated contract-parity (the port's
    effect_validator mirrors the reference) and are round-tripped through the
    graph loader, but TD's static-TOP pipeline has no per-texture allocation
    policy to apply them to: TOPs never allocate mip chains (TD sampling is
    single-level; the reference's WebGL2/WebGPU mip machinery is
    browser-backend-only), textures are recreated only by a full network
    rebuild on `set_resolution` (there is no incremental recreation path to
    preserve contents across), and 3D "textures" are volume ATLASes sampled
    manually in-shader (`atlasTexel`), so no sampler filter applies. The
    fields ride along inert until a TD-native equivalent exists.
    """

    def __init__(self, parent_comp, shaders_root, *, width=256, height=256, time=0.25,
                 surface_manager=None, external_state=None):
        self.parent = parent_comp
        self.shaders_root = shaders_root           # .../td/noisemaker/shaders/effects
        self.width = width
        self.height = height
        self.time = time                           # normalized 0..1 baked into engine uniforms
        self.delta_time = 0.0
        self.external_state = external_state or {}
        self.surfaces = surface_manager            # optional SurfaceManager for feedback
        self.tex_top = {}                          # texId -> producing TOP (LAST writer so far)
        self.ops = []                              # everything we created (for teardown)
        self.warnings = []
        self._default_in = None                    # lazily-built 1x1 black TOP for 'none' inputs
        self._seq = 0                              # monotonic op-name counter (unrolled passes reuse p.id)
        self._feedback = {}                        # cross-frame texId -> Feedback TOP (lazy)
        self._effect_uniforms = []                 # [(glslTOP, {declared uniform: value})] for set_time
        self._effect_arrays = []                   # [(glslTOP, layout, merged, {arr: info})] for set_time
        self._dynamic_uniforms = []                # source descriptors retained for per-frame binding
        self._dynamic_arrays = []                  # source descriptors retained for packed arrays
        self._repeat_selectors = []                # stable Switch TOPs for automated iteration counts
        self._layout_cache = {}                    # (namespace, func) -> std140 uniformLayout | None
        self._prog_tops = {}                       # progName -> [TOPs] (debug: dump a specific pass)
        self._mrt_diag_done = False                 # one-time Render Select param introspection log
        self._mrt_format_warned = set()             # pass ids warned about common-format demotion
        self._tex_res = {}                          # texId -> (w,h) resolved (for feedback sizing)
        self._folded_tex = {}                       # texId -> volume atlas fold (see _volume_fold)
        self.has_feedback = False                  # graph has a cross-frame cycle (drive N frames)
        self._points_cam = None                    # shared dummy ortho Camera COMP for deposit renders

    # -- public ------------------------------------------------------------
    def build(self, graph):
        """Build the whole network for `graph`; return the TOP to present (renderSurface)."""
        if not _in_td():
            raise RuntimeError('TDBackend.build() must run inside TouchDesigner (no op API found).')
        self._detect_feedback(graph)
        self._cap_volume_size(graph)
        self._graph_uniforms = {}                   # every pass's uniforms (volume specs resolve here)
        for p in graph.passes:
            self._graph_uniforms.update(p.uniforms)
        for p in graph.passes:
            if self._should_skip_pass(p):
                continue
            if p.is_blit:
                self._build_blit(p, graph)
            elif p.is_scatter:
                self._build_points(p, graph)
            else:
                # Iteration k reads iteration k-1 through tex_top. Automated counts pre-build the
                # bounded maximum and use stable Switch TOPs for the selected stage, preserving
                # feedback state and downstream connections as the requested count changes.
                if self._has_dynamic_repeat(p):
                    resolved_uniforms = automation.resolve_uniforms(
                        p.uniforms, p.uniform_specs, self.time, self.external_state)
                    stage_outputs = {tex_id: [] for tex_id in p.outputs.values()}
                    for _ in range(self._repeat_stage_count(p, resolved_uniforms)):
                        self._build_effect(p, graph, resolved_uniforms)
                        for tex_id in stage_outputs:
                            stage_outputs[tex_id].append(self.tex_top.get(tex_id))
                    self._build_repeat_selectors(p, stage_outputs, resolved_uniforms)
                else:
                    resolved_uniforms = automation.resolve_uniforms(
                        p.uniforms, p.uniform_specs, self.time, self.external_state)
                    for _ in range(self._resolve_repeat(p)):
                        self._build_effect(p, graph, resolved_uniforms)
        # Wire each Feedback TOP's Target to the LAST writer of its texId (built after the first
        # reader, so only resolvable now). Output = that producer's PREVIOUS frame, which breaks
        # the cross-frame cycle and gives the reference's frame-to-frame state persistence.
        for tid, fb in self._feedback.items():
            if fb is None:
                continue
            writer = self.tex_top.get(tid)
            if writer is not None:
                _try(lambda fb=fb, writer=writer: setattr(fb.par, 'top', writer))
                # The feedback MUST match the source surface's RESOLUTION and FORMAT. A bare Feedback
                # TOP defaults to a small fixed resolution (128) and 8-bit fixed format — both fatal:
                #   * wrong resolution -> the consumer's textureSize(bufTex) disagrees with its own
                #     render size, so every fragCoord/texSize UV is off (seeds tile into a quadrant);
                #   * 8-bit fixed -> clamps float state (velocity ±12, positions) to [0,1].
                # Mirror the writer (already sized/formatted from the surface spec).
                spec = graph.spec_for(tid)
                fmt = FORMAT_MAP.get(spec.fmt, 'rgba16float') if spec is not None else 'rgba16float'
                try:
                    rw, rh = self._tex_res.get(tid, (None, None))
                    if rw is None:
                        rw = int(writer.par.resolutionw.eval())
                        rh = int(writer.par.resolutionh.eval())
                    # A bare Feedback TOP (no input) ignores its custom-resolution param and cooks at
                    # a 128 default — so the FIRST-frame state (and textureSize seen by the consumer)
                    # is the wrong size, corrupting any seed/init that keys off textureSize(bufTex).
                    # Wire a correctly-sized ZERO Constant as the feedback input: it anchors the
                    # resolution AND provides the empty (a=0) initial state the reference relies on.
                    init = self.parent.create(_td('constantTOP'), fb.name + '_init')
                    self.ops.append(init)
                    init.par.outputresolution = 'custom'
                    init.par.resolutionw = rw
                    init.par.resolutionh = rh
                    init.par.format = fmt
                    for _p, _v in (('colorr', 0), ('colorg', 0), ('colorb', 0), ('alpha', 0)):
                        setattr(init.par, _p, _v)
                    fb.inputConnectors[0].connect(init)
                    fb.par.format = fmt
                    self._warn('feedback %s -> %dx%d fmt=%s' % (tid, rw, rh, fmt))
                except Exception as e:
                    self._warn('feedback %s init/format FAILED: %s' % (tid, e))
            else:
                self._warn('feedback %s has no producer to target' % tid)
        return self._present_top(graph)

    def _detect_feedback(self, graph):
        """Find texIds that need a cross-frame Feedback TOP (1-frame delay).

        A pass input is a CROSS-FRAME read when its texId's first WRITE is at a pass index >= the
        reading pass — i.e. the value is read before it is produced THIS frame, so it must come
        from last frame. This is purely structural and covers all three shapes:
          * j > i  — classic back-edge (`feedback`'s selfTex: read by blend, written later by copy);
          * j == i — same-pass read+write state self-loop (navierStokes velocity: nsSplat reads AND
                     writes ns_velocity; particle xyz/vel/rgba; trail surfaces);
        Reads where an EARLIER pass already wrote the texId (j < i) are WITHIN-frame and resolve
        through the last-writer `tex_top` chain instead (the natural ping-pong of a multi-pass
        solver). The Feedback target is the texId's LAST writer (its persisted end-of-frame state)."""
        active_passes = [p for p in graph.passes if not self._should_skip_pass(p)]
        first_write = {}
        for i, p in enumerate(active_passes):
            for tid in p.outputs.values():
                first_write.setdefault(tid, i)
        self._feedback = {}                    # texId -> Feedback TOP (created lazily on first read)
        for i, p in enumerate(active_passes):
            for tid in p.inputs.values():
                if not tid or tid == 'none':
                    continue
                j = first_write.get(tid)
                if j is not None and j >= i:
                    self._feedback.setdefault(tid, None)
        self.has_feedback = bool(self._feedback)

    def _resolve_repeat(self, p, resolved_uniforms=None):
        """Concrete iteration count for an unrolled pass. `repeat` is an int or a uniform NAME
        (e.g. 'iterations' -> p.uniforms['iterations'] == 40 for navierStokes pressure)."""
        r = getattr(p, 'repeat', None)
        if r is None or isinstance(r, bool):
            return 1
        if isinstance(r, str):
            if resolved_uniforms is not None and r in resolved_uniforms:
                r = resolved_uniforms[r]
            else:
                r = automation.resolve_uniform_value(
                    p.uniforms.get(r), self.time, p.uniform_specs.get(r), self.external_state)
        try:
            return max(1, int(r))
        except (TypeError, ValueError):
            return 1

    @staticmethod
    def _has_dynamic_repeat(p):
        return (isinstance(getattr(p, 'repeat', None), str)
                and automation.automation_type(p.uniforms.get(p.repeat)) is not None)

    def _repeat_stage_count(self, p, resolved_uniforms=None):
        """Maximum pre-unrolled stage count for a bounded automated repeat."""
        if not self._has_dynamic_repeat(p):
            return self._resolve_repeat(p)
        spec = p.uniform_specs.get(p.repeat) or {}
        maximum = spec.get('max')
        if isinstance(maximum, (int, float)) and not isinstance(maximum, bool):
            try:
                return max(1, int(maximum))
            except (OverflowError, ValueError):
                pass
        return self._resolve_repeat(p, resolved_uniforms)

    def _build_repeat_selectors(self, p, stage_outputs, resolved_uniforms):
        selected_index = self._resolve_repeat(p, resolved_uniforms) - 1
        for tex_id, stages in stage_outputs.items():
            stages = [stage for stage in stages if stage is not None]
            if not stages:
                continue
            selector = self.parent.create(
                _td('switchTOP'), self._unique_name(p.id + '_repeat'))
            self.ops.append(selector)
            for index, stage in enumerate(stages):
                _try(lambda index=index, stage=stage:
                     selector.inputConnectors[index].connect(stage))
            _try(lambda: setattr(selector.par, 'index', min(selected_index, len(stages) - 1)))
            self.tex_top[tex_id] = selector
            if self.surfaces is not None:
                self.surfaces.note_write(tex_id, selector)
            self._repeat_selectors.append({
                'op': selector, 'pass': p, 'stage_count': len(stages),
            })

    def refresh_uniforms(self, normalized_time, external_state=None, *, delta_time=None):
        """Re-evaluate descriptor uniforms and bind the complete declared uniform sets."""
        self.time = float(normalized_time)
        if external_state is not None:
            self.external_state = external_state
        if delta_time is not None:
            self.delta_time = float(delta_time)
        engine = engine_uniforms(self.width, self.height, self.time,
                                 delta_time=self.delta_time)
        resolved_cache = {}

        def resolved_for(record):
            source_pass = record['pass']
            key = id(source_pass)
            if key not in resolved_cache:
                source = record['source'] if 'source' in record else source_pass.uniforms
                specs = record['specs'] if 'specs' in record else source_pass.uniform_specs
                resolved_cache[key] = automation.resolve_uniforms(
                    source, specs, self.time, self.external_state)
            return resolved_cache[key]

        for record in self._dynamic_uniforms:
            resolved = resolved_for(record)
            merged = dict(engine) if record['engine'] else {}
            merged.update(resolved)
            if record.get('viewport') is not None:
                box = _dim.resolve_viewport(record['viewport'], self.width, self.height, resolved)
                merged['nmViewportBox'] = [box[k] for k in ('x', 'y', 'w', 'h')]
                if record.get('viewport_size') is not None:
                    merged['nmTargetSize'] = record['viewport_size']
            bound = record['bound']
            bound.clear()
            bound.update({key: value for key, value in merged.items()
                          if key in record['declared']})
            uniform_binder.bind_uniforms(record['op'], bound)
        for record in self._dynamic_arrays:
            resolved = resolved_for(record)
            merged = dict(engine)
            merged.update(resolved)
            record['merged'].clear()
            record['merged'].update(merged)
            packed = uniform_binder.pack_uniforms_with_layout(merged, record['layout'])
            for array_name, info in record['arrays'].items():
                length = info['length'] * 4
                uniform_binder.bind_uniform_array(
                    record['op'], array_name, (packed + [0.0] * length)[:length])
        for record in self._repeat_selectors:
            index = min(
                self._resolve_repeat(record['pass'], resolved_for(record)),
                record['stage_count']) - 1
            _try(lambda record=record, index=index:
                 setattr(record['op'].par, 'index', index))

    def teardown(self):
        for o in self.ops:
            try:
                o.destroy()
            except Exception:
                pass
        self.ops = []
        self.tex_top = {}

    def create_frame_export_queue(self, *, slots=3, on_error=None):
        """Create a bounded queue using TouchDesigner's delayed ``TOP.numpyArray`` readback."""
        from .frame_export import FrameExportQueue
        from .td_frame_export import TouchDesignerFrameExportAdapter

        return FrameExportQueue(
            TouchDesignerFrameExportAdapter(self.parent), slots=slots, on_error=on_error
        )

    def _effect_uniform_layout(self, namespace, func):
        """The effect's std140 `uniformLayout` ({name:{slot,components}}) from its JSON, cached.

        The reference attaches this to the pass spec at pipeline-build time from the effect def; the
        SERIALIZED graph drops it (both JS and Python carry only the 'blit' program), so the backend
        reads it straight from td/noisemaker/effects/<ns>/<func>.json here. Only synth/remap has one."""
        if not namespace or not func:
            return None
        key = (namespace, func)
        if key not in self._layout_cache:
            import json
            import os
            path = os.path.join(os.path.dirname(__file__), '..', 'effects', namespace, func + '.json')
            try:
                with open(path) as fh:
                    self._layout_cache[key] = json.load(fh).get('uniformLayout')
            except Exception:
                self._layout_cache[key] = None
        return self._layout_cache[key]

    @staticmethod
    def _strict_equals(a, b):
        """Mirror JavaScript strict equality (===) so booleans never match numbers."""
        if isinstance(a, bool) or isinstance(b, bool):
            return type(a) is type(b) and a == b
        return a == b

    def _is_constant_automation(self, value, depth=0, seen=None):
        """Return True iff `value` resolves to a constant value across all frames/inputs."""
        if not automation.automation_type(value):
            return True
        if depth > automation._MAX_AUTOMATION_DEPTH:
            return True
        if seen is None:
            seen = set()
        ident = id(value)
        if ident in seen:
            return True
        if value.get('_invalid'):
            return True
        seen.add(ident)
        try:
            low = value.get('min')
            high = value.get('max')
            low_const = self._is_constant_automation(low, depth + 1, seen)
            high_const = self._is_constant_automation(high, depth + 1, seen)
            if low_const and high_const:
                low_val = (
                    automation.resolve_uniform_value(
                        low, self.time, automation._AUTOMATION_FIELD_RANGES['unit'],
                        self.external_state
                    )
                    if automation.automation_type(low)
                    else (low if automation._finite_number(low) else 0)
                )
                high_val = (
                    automation.resolve_uniform_value(
                        high, self.time, automation._AUTOMATION_FIELD_RANGES['unit'],
                        self.external_state
                    )
                    if automation.automation_type(high)
                    else (high if automation._finite_number(high) else 1)
                )
                if automation._finite_number(low_val) and automation._finite_number(high_val) and low_val == high_val:
                    return True
            if value.get('type') == 'Oscillator' and value.get('oscType') in (0, 1, 2, 3, 4, 5):
                speed = value.get('speed')
                if (
                    low_const
                    and high_const
                    and self._is_constant_automation(speed, depth + 1, seen)
                    and self._is_constant_automation(value.get('offset'), depth + 1, seen)
                    and self._is_constant_automation(value.get('seed'), depth + 1, seen)
                ):
                    speed_val = (
                        automation.resolve_uniform_value(
                            speed, self.time, automation._AUTOMATION_FIELD_RANGES['oscillatorSpeed'],
                            self.external_state
                        )
                        if automation.automation_type(speed)
                        else (speed if automation._finite_number(speed) else 1)
                    )
                    if automation._finite_number(speed_val) and speed_val == 0:
                        return True
            return False
        finally:
            seen.remove(ident)

    def _should_skip_pass(self, p):
        """Evaluate pass `conditions` (`skipIf`/`runIf`) against resolved pass uniforms.

        Resolves automation descriptors (osc/midi/audio) at build time using `self.time`,
        `p.uniform_specs`, and `self.external_state`, then compares with strict type-aware
        equality matching JavaScript `===` / `!==`.

        Because TouchDesigner builds its TOP network once for the full run, `skipIf` only
        skips an automated uniform when the automation is provably constant across time
        and inputs; time-varying `skipIf` automations keep the pass built so it executes
        on frames where the condition does not match.
        """
        conditions = p.conditions
        if not conditions:
            return False
        uniforms = p.uniforms or {}
        uniform_specs = getattr(p, 'uniform_specs', None) or {}

        def _read(name):
            if name not in uniforms:
                return None
            raw = uniforms[name]
            if raw is None:
                return None
            return automation.resolve_uniform_value(
                raw, self.time, uniform_specs.get(name), self.external_state)

        skip_if = conditions.get('skipIf') or []
        for cond in skip_if:
            if not isinstance(cond, dict):
                continue
            name = cond.get('uniform')
            if name in uniforms and not self._is_constant_automation(uniforms[name]):
                continue
            if self._strict_equals(_read(name), cond.get('equals')):
                return True
        run_if = conditions.get('runIf') or []
        if run_if:
            for cond in run_if:
                if not isinstance(cond, dict):
                    continue
                if not self._strict_equals(_read(cond.get('uniform')), cond.get('equals')):
                    return True
        return False

    def _input_fold(self, tex_id, graph):
        """The fold of an input texture, from its graph spec (so a read built before its writer,
        e.g. through a Feedback TOP, still folds) or from the blit that copied a folded texture."""
        if not tex_id or tex_id == 'none':
            return None
        if tex_id in self._folded_tex:
            return self._folded_tex[tex_id]
        return self._volume_fold_for(graph.spec_for(tex_id), {})

    def _volume_fold_for(self, spec, uniforms):
        """The fold for a pass output that is a 3D volume atlas (`volumeSize x volumeSize^2`) taller
        than TD's cook-resolution cap, else None."""
        if not _is_volume_spec(spec):
            return None
        merged = dict(getattr(self, '_graph_uniforms', {}))
        merged.update(uniforms or {})
        vs = int(_dim.resolve_dimension(spec.width, self.width, merged))
        return _volume_fold(vs)

    def _reads_volume_unfoldably(self, p, graph):
        """True when an effect pass reads a volume-atlas input with a call the fold cannot remap."""
        if p.is_blit or p.is_scatter or not p.namespace or not p.func or not p.prog_name:
            return False
        volume_samplers = [name for name, tex_id in p.inputs.items()
                           if _is_volume_spec(graph.spec_for(tex_id))]
        if not volume_samplers:
            return False
        frag_path = os.path.join(self.shaders_root, p.namespace, p.func, '%s.frag' % p.prog_name)
        try:
            with open(frag_path) as f:
                frag = f.read()
        except OSError:
            return False
        return bool(_UNFOLDABLE_READ_RE.search(frag))

    def _cap_volume_size(self, graph):
        """Clamp the 3D-volume atlas size to fit TD's cook-resolution limit.

        synth3d volumes are 2D atlases of `volumeSize x volumeSize^2` (default 64 -> 64x4096). The TD
        Non-Commercial license caps cook resolution at 1280, which silently downscales a 64x4096 TOP
        to 20x1280 and breaks `atlasTexel` indexing. Effect passes store such an atlas folded into
        bands under the cap (see _volume_fold), which reaches volumeSize 64. Every `volumeSize*`
        uniform is clamped to NM_MAX_VOLUME_SIZE (default 64). The fold remaps only `texelFetch` and
        `gl_FragCoord`, so a graph stays clamped to 32 (a 32x1024 atlas, under the cap) when a pass
        reads a volume another way: the flow3d trail is drawn by a point deposit, and e.g.
        palette3d samples its volume with `texture()` / `textureSize()`."""
        cap = _MAX_VOLUME_SIZE
        fixed = False
        if any(p.is_scatter and 'stateTex1' in p.inputs for p in graph.passes) or any(
                self._reads_volume_unfoldably(p, graph) for p in graph.passes):
            cap = min(cap, _UNFOLDED_VOLUME_SIZE)
            fixed = _MAX_VOLUME_SIZE >= _UNFOLDED_VOLUME_SIZE
        capped = False
        for p in graph.passes:
            for k, v in list(p.uniforms.items()):
                if 'volumeSize' in k and isinstance(v, (int, float)) and not isinstance(v, bool) and v > cap:
                    p.uniforms[k] = cap
                    capped = True
        if capped and fixed:
            self._warn('3D volume atlas clamped to volumeSize<=%d (this graph reads or draws a volume '
                       'in a way the fold cannot remap, so it stays at %d on every license)'
                       % (cap, cap))
        elif capped:
            self._warn('3D volume atlas clamped to volumeSize<=%d (TD cook-resolution cap; raise '
                       'NM_MAX_VOLUME_SIZE on a Commercial license)' % cap)

    # -- effect pass -------------------------------------------------------
    def _build_effect(self, p, graph, resolved_uniforms=None):
        if p.draw_mode == 'triangles':
            # render/meshRender's mesh pass: a Geo COMP + GLSL MAT + Render TOP draw (like the
            # deposit scatter), not a fullscreen GLSL TOP quad. Dispatched here so the repeat
            # unrolling above keeps applying and the missing-frag TOP path is never reached.
            return self._build_triangles(p, graph, resolved_uniforms)
        frag_path = os.path.join(self.shaders_root, p.namespace, p.func, '%s.frag' % p.prog_name)
        if not os.path.exists(frag_path):
            self._warn('missing frag %s for pass %s' % (frag_path, p.id))
            return
        with open(frag_path, 'r') as f:
            frag = f.read()
        input_order = _parse_input_order(frag)

        # define overrides injected ABOVE the source; the frag's `#ifndef` fallbacks defer to them.
        # Boolean-typed defines (fallback `#define K true|false`) MUST be injected as true/false:
        # the reference emits `1`/`0` and leans on WebGL2/ANGLE accepting `if (1)`, but TD's strict
        # #version 460 core rejects a non-bool `if` condition (the curl `if (RIDGES)` compile error).
        tag = self._unique_name(p.id)
        spec = self._primary_output_spec(p, graph)
        fold_out = self._volume_fold_for(spec, p.uniforms)
        fold_in = next((fold for fold in (self._input_fold(t, graph) for t in p.inputs.values())
                        if fold is not None), None)
        prior_inputs = []
        prior_indices = {}
        if p.viewport is not None and p.clear is not True:
            for output_index, tex_id in enumerate(p.outputs.values()):
                prior = self.tex_top.get(tex_id)
                if prior is not None:
                    prior_indices[output_index] = len(input_order) + len(prior_inputs)
                    prior_inputs.append(prior)
        dat = self.parent.create(_td('textDAT'), tag + '_src')
        source = _apply_volume_fold(_assemble_effect_source(frag, _defines_for_pass(p)),
                                    fold_out, fold_in)
        if p.viewport is not None:
            source = _viewport_shader(source, prior_indices, fold_out)
        dat.text = source
        self.ops.append(dat)

        n_inputs = len(input_order) + len(prior_inputs)
        top_type = _td('glslmultiTOP') if n_inputs > 3 else _td('glslTOP')   # Multi lifts the 3-input cap
        g = self.parent.create(top_type, tag)
        self.ops.append(g)
        self._prog_tops.setdefault(p.prog_name, []).append(g)
        g.par.pixeldat = dat
        _try(lambda: setattr(g.par, 'glslversion', '4.60'))
        # `clear` (reference 26a49581: clear bound colour attachments to transparent black
        # before the draw): a TD GLSL TOP cooks its full-coverage output fresh with no blend
        # backdrop, which IS that cleared state, so the flag needs no operator here; the
        # deposit render path (below) drops its prior accumulation when the pass clears.

        # A GLSL TOP's MRT attachments must all share one format. Pick the widest common format
        # that fits Metal's aggregate attachment budget; Render Select TOPs below convert each
        # attachment back to its graph-declared logical format.
        mrt_format = _mrt_storage_format(p, graph) if p.is_mrt else None
        self._apply_res_format(g, spec, p.uniforms, format_override=mrt_format, fold=fold_out)
        if p.is_mrt:
            requested_bytes = max(
                (_FORMAT_BYTES.get(getattr(graph.spec_for(tex_id), 'fmt', None), 8)
                 for tex_id in p.outputs.values()),
                default=8,
            )
            if (_FORMAT_BYTES[mrt_format] < requested_bytes and
                    p.id not in self._mrt_format_warned):
                self._mrt_format_warned.add(p.id)
                self._warn('MRT pass %s uses common %s storage so %d color buffers fit the '
                           '%d-byte attachment budget' % (
                               p.id, mrt_format,
                               max(len(p.outputs), int(p.draw_buffers or 0), 1),
                               _MAX_COLOR_BYTES_PER_SAMPLE))

        # MRT: render to N color buffers (the shader's layout(location=k)); each is read back via
        # its own Render Select TOP (registered in the output step below).
        if p.is_mrt:
            _try(lambda: setattr(g.par, 'numcolorbufs', p.draw_buffers or len(p.outputs)))

        # NB: `repeat` is handled by UNROLLING in build() (N chained TOPs), not the Passes param.

        # uniforms: bind ONLY what the shader declares (engine globals ∪ pass uniforms), in one
        # pass — the binder sets the Vectors slot count. Binding undeclared names wastes slots
        # and (pre-fix) silently truncated many-uniform effects.
        if resolved_uniforms is None:
            resolved_uniforms = automation.resolve_uniforms(
                p.uniforms, p.uniform_specs, self.time, self.external_state)
        merged = dict(engine_uniforms(self.width, self.height, self.time))
        merged.update(resolved_uniforms)
        declared = uniform_binder.declared_uniform_names(frag)
        if p.viewport is not None:
            declared.add('nmViewportBox')
            box = _dim.resolve_viewport(p.viewport, self.width, self.height, resolved_uniforms)
            merged['nmViewportBox'] = [box[k] for k in ('x', 'y', 'w', 'h')]
        bound = {k: v for k, v in merged.items() if k in declared}
        uniform_binder.bind_uniforms(g, bound)
        # Remember the FULL declared binding so set_time() can re-bind with the new engine `time`
        # WITHOUT dropping the per-effect uniforms (re-binding engine-only would reset the Vectors
        # slot count and silently wipe speed/dyeDecay/zoom/... — black/garbage output).
        self._effect_uniforms.append((g, bound))
        self._dynamic_uniforms.append({
            'op': g, 'bound': bound, 'pass': p,
            'source': p.uniforms, 'specs': p.uniform_specs,
            'declared': declared, 'engine': True,
            'viewport': p.viewport,
        })

        # std140 UNIFORM ARRAY (synth/remap `vec4 data[275]`): the frag declares a uniform array and
        # the program carries a uniformLayout — pack the FULL flat uniforms (zone config etc., which
        # are NOT declared scalars in the frag) into the array via the layout, bind via the Arrays
        # page. Packs from `merged` (engine ∪ pass uniforms), not the declared-filtered `bound`.
        arrays = uniform_binder.declared_array_uniforms(frag)
        layout = self._effect_uniform_layout(p.namespace, p.func) if arrays else None
        if arrays and layout:
            packed = uniform_binder.pack_uniforms_with_layout(merged, layout)
            for arr_name, info in arrays.items():
                n4 = info['length'] * 4
                buf = (packed + [0.0] * n4)[:n4]
                uniform_binder.bind_uniform_array(g, arr_name, buf)
            stored_merged = dict(merged)
            self._effect_arrays.append((g, layout, stored_merged, arrays))
            self._dynamic_arrays.append({
                'op': g, 'layout': layout, 'merged': stored_merged, 'arrays': arrays,
                'pass': p,
                'source': p.uniforms, 'specs': p.uniform_specs,
            })

        # wire inputs in NM_INPUTS order. A declared sampler with no/`none` texId binds the default
        # 1x1 black TOP — reference parity (unbound samplers read [0,0,0,0]) AND it makes TD declare
        # the sTD2DInputs array, which a filter-as-generator (e.g. subdivide, used with no input)
        # still references -> otherwise 'sTD2DInputs : undeclared identifier'.
        for idx, sampler in enumerate(input_order):
            tex_id = p.inputs.get(sampler)
            if not tex_id or tex_id == 'none':
                src = self._default_input_top()
            else:
                src = self._resolve_read(tex_id)
                if src is None:
                    self._warn('pass %s input %s -> unresolved texId %s (bound default black)' % (
                        p.id, sampler, tex_id))
                    src = self._default_input_top()
            _try(lambda src=src, idx=idx: g.inputConnectors[idx].connect(src))
        for idx, prior in enumerate(prior_inputs, start=len(input_order)):
            _try(lambda prior=prior, idx=idx: g.inputConnectors[idx].connect(prior))

        # record the (resolved) render resolution per output texId — the producing GLSL TOP carries
        # it; a Render Select / feedback can't always report it, so we cache it for feedback sizing.
        try:
            _res = (int(g.par.resolutionw.eval()), int(g.par.resolutionh.eval()))
        except Exception:
            _res = (self.width, self.height)
        for _tid in p.outputs.values():
            self._tex_res[_tid] = _res
            if fold_out is not None:
                self._folded_tex[_tid] = fold_out

        # register outputs. MRT: each attachment is a distinct color buffer reached through a Render
        # Select TOP — the Select (not the GLSL TOP) is the readable producer for that texId.
        if p.is_mrt and len(p.outputs) > 1:
            for idx, (attach, tex_id) in enumerate(p.outputs.items()):
                self.tex_top[tex_id] = self._register_mrt_buffer(
                    g, idx, tex_id, tag, graph.spec_for(tex_id), storage_format=mrt_format)
                if self.surfaces is not None:
                    self.surfaces.note_write(tex_id, self.tex_top[tex_id])
        else:
            for attach, tex_id in p.outputs.items():
                self.tex_top[tex_id] = g
                if self.surfaces is not None:
                    self.surfaces.note_write(tex_id, g)
        return g

    def _register_mrt_buffer(self, glsl_top, idx, tex_id, tag, spec=None, storage_format=None):
        """A Render Select TOP that exposes color-buffer `idx` of an MRT GLSL TOP as a readable TOP.
        TD's Render Select reads its source from the `top` PARAM (not an input wire) and picks the
        attachment with `bufferindex`.

        Render Select ignores its own `format` (TouchDesigner 2025.32820 keeps the source
        attachment's storage format), so an attachment whose logical format is narrower than the
        common MRT storage is copied through a GLSL TOP in the logical format. The reference stores
        e.g. agent colour in rgba8, and passes later in the same frame read the quantized value."""
        sel = self.parent.create(_td('renderselectTOP'), '%s_b%d' % (tag, idx))
        self.ops.append(sel)
        _try(lambda: setattr(sel.par, 'top', glsl_top))
        _try(lambda: setattr(sel.par, 'bufferindex', idx))
        if spec is None:
            return sel
        logical = FORMAT_MAP.get(spec.fmt, 'rgba16float')
        _try(lambda: setattr(sel.par, 'format', logical))
        if storage_format is None or _FORMAT_BYTES[logical] >= _FORMAT_BYTES[storage_format]:
            return sel
        dat = self.parent.create(_td('textDAT'), '%s_b%d_fmt_src' % (tag, idx))
        dat.text = ('layout(location = 0) out vec4 fragColor;\n'
                    'void main(){ fragColor = TDOutputSwizzle('
                    'texelFetch(sTD2DInputs[0], ivec2(gl_FragCoord.xy), 0)); }\n')
        cvt = self.parent.create(_td('glslTOP'), '%s_b%d_fmt' % (tag, idx))
        self.ops.extend([dat, cvt])
        cvt.par.pixeldat = dat
        _try(lambda: setattr(cvt.par, 'glslversion', '4.60'))
        _try(lambda: setattr(cvt.par, 'outputresolution', 'useinput'))
        _try(lambda: setattr(cvt.par, 'format', logical))
        _try(lambda: cvt.inputConnectors[0].connect(sel))
        _match_reference_sampling(cvt)
        return cvt

    def _default_input_top(self):
        """A 1x1 transparent-black (0,0,0,0) Constant TOP, matching the reference's default texture
        for unbound/'none' inputs (webgl2.js binds a 1x1 RGBA [0,0,0,0]). Built once, shared."""
        if self._default_in is None:
            c = self.parent.create(_td('constantTOP'), 'nm_default_in')
            self.ops.append(c)
            _try(lambda: setattr(c.par, 'outputresolution', 'custom'))
            for par, val in (('resolutionw', 1), ('resolutionh', 1),
                             ('colorr', 0), ('colorg', 0), ('colorb', 0), ('alpha', 0)):
                _try(lambda p=par, v=val: setattr(c.par, p, v))
            self._default_in = c
        return self._default_in

    # -- blit pass ---------------------------------------------------------
    def _unique_name(self, pass_id):
        """A network-unique op base name. Unrolled iterative passes (nsPressure x40) reuse one
        pass id, so suffix a monotonic counter to avoid TD create() name collisions."""
        self._seq += 1
        return '%s_%d' % (_safe_name(pass_id), self._seq)

    def _build_blit(self, p, graph):
        src_id = p.inputs.get('src') or next(iter(p.inputs.values()), None)
        n = self.parent.create(_td('nullTOP'), self._unique_name(p.id))
        self.ops.append(n)
        src = self._resolve_read(src_id) if src_id else None
        if src is not None:
            _try(lambda: n.inputConnectors[0].connect(src))
        else:
            self._warn('blit %s has no resolvable src (%s)' % (p.id, src_id))
        for attach, tex_id in p.outputs.items():
            self.tex_top[tex_id] = n
            if src_id in self._folded_tex:
                self._folded_tex[tex_id] = self._folded_tex[src_id]
            if self.surfaces is not None:
                self.surfaces.note_write(tex_id, n)
        return n

    # -- points / billboards deposit (agent scatter) -----------------------
    def _build_points(self, p, graph):
        """drawMode points/billboards: agents SCATTER into the trail surface. TD has no bufferless
        draw, so this is a Geo COMP (Grid SOP -> Convert "point sprites") + GLSL MAT + Render TOP
        with additive blend, then accumulated onto the trail's prior (copy-pass) content. The MAT
        recovers each agent's state texel from the Grid point position (validated by points_probe).
        See docs/TD-PLATFORM-NOTES.md 'GPU point scatter'."""
        from . import deposit_shaders
        # 2D deposits name the agent-state inputs xyzTex/rgbaTex; filter3d/flow3d's volume deposit
        # names them stateTex1/stateTex2 (position carries a 3D voxel, scattered into the trail
        # ATLAS) — same Geo/MAT/Render mechanism, different vertex math (deposit_shaders 'points3d').
        resolved_uniforms = automation.resolve_uniforms(
            p.uniforms, p.uniform_specs, self.time, self.external_state)
        is_volume = 'stateTex1' in p.inputs
        xyz_id = p.inputs.get('xyzTex') or p.inputs.get('stateTex1')
        rgba_id = p.inputs.get('rgbaTex') or p.inputs.get('stateTex2')
        xyz = self._resolve_read(xyz_id) if xyz_id else None
        rgba = self._resolve_read(rgba_id) if rgba_id else None
        if xyz is None or rgba is None:
            self._warn('points %s: unresolved agent state (xyz=%s rgba=%s) — skipped' % (
                p.id, xyz_id, rgba_id))
            return
        # stateSize = the agent grid width (xyz texture width).
        ss = None
        rw = self._tex_res.get(xyz_id)
        if rw and rw[0]:
            ss = int(rw[0])
        if not ss:
            try:
                ss = int(xyz.par.resolutionw.eval())
            except Exception:
                ss = None
        if not ss:
            for k, v in resolved_uniforms.items():
                if k.startswith('stateSize') and v:
                    ss = int(v)
                    break
        if not ss:
            self._warn('points %s: could not resolve stateSize — skipped' % p.id)
            return

        trail_id = p.outputs.get('fragColor') or next(iter(p.outputs.values()), None)
        spec = graph.spec_for(trail_id)
        if spec is not None:
            tw = int(_dim.resolve_dimension(spec.width, self.width, resolved_uniforms))
            th = int(_dim.resolve_dimension(spec.height, self.height, resolved_uniforms))
            fmt = FORMAT_MAP.get(spec.fmt, 'rgba16float')
        else:
            tw, th, fmt = self.width, self.height, 'rgba16float'
        # `clear: true` (reference 26a49581: WebGL2 clears bound colour attachments to
        # transparent black before the draw) zeroes the trail attachment, so the deposit
        # blends onto transparent black instead of the copy-pass content — in this port
        # that is the scatter rendered with no prior accumulation. A TD GLSL TOP pass
        # (full-coverage quad) cooks its output fresh with no blend backdrop, which is
        # already that cleared state; nothing to change there.
        prior = self.tex_top.get(trail_id)        # copy-pass output we accumulate onto (or None)
        if p.clear:
            prior = None

        tag = self._unique_name(p.id)
        # -- geometry: ss x ss grid -> point sprites (one GL_POINT per agent) --
        geo = self.parent.create(_td('geometryCOMP'), tag + '_geo')
        self.ops.append(geo)
        for _c in list(geo.children):             # a fresh Geo COMP ships a default torus1 SOP
            _try(lambda _c=_c: _c.destroy())
        if p.draw_mode == 'billboards':
            # The reference draws one screen-space QUAD (two triangles) per agent. Instance a
            # corner-at-+-1 rectangle once per agent; TDInstanceID() is the reference's
            # gl_VertexID / 6 and TDPos() the quad corner, so coverage and sprite UVs match exactly.
            quad = geo.create(_td('rectangleSOP'), tag + '_quad')
            for _p, _v in (('sizex', 2), ('sizey', 2), ('orient', 'xy')):
                _try(lambda _p=_p, _v=_v: setattr(quad.par, _p, _v))
            for _p, _v in (('instancing', True), ('instancecountmode', 'manual'),
                           ('numinstances', ss * ss)):
                _try(lambda _p=_p, _v=_v: setattr(geo.par, _p, _v))
            renderables = ((quad, True),)
        else:
            grid = geo.create(_td('gridSOP'), tag + '_grid')
            for _p, _v in (('rows', ss), ('cols', ss), ('sizex', 2), ('sizey', 2), ('orient', 'xy')):
                _try(lambda _p=_p, _v=_v: setattr(grid.par, _p, _v))
            conv = geo.create(_td('convertSOP'), tag + '_conv')
            conv.inputConnectors[0].connect(grid)
            for _p, _v in (('totype', 'part'), ('prtype', 'pointsprites')):
                _try(lambda _p=_p, _v=_v: setattr(conv.par, _p, _v))
            renderables = ((grid, False), (conv, True))
        for _o, _r in renderables:
            for _f in ('render', 'display'):
                _try(lambda _o=_o, _f=_f, _r=_r: setattr(_o, _f, _r))

        # -- material: the deposit vertex/pixel shader (flow3d -> 3D volume-atlas variant) --
        vsrc, fsrc = deposit_shaders.shaders_for('points3d' if is_volume else p.draw_mode)
        if p.draw_mode == 'billboards':
            # depositDefocus clones compile with BLUR_LAYER 1, every other deposit with 0.
            vsrc = '#define BLUR_LAYER %d\n' % int(_defines_for_pass(p).get('BLUR_LAYER', 0)) + vsrc
        if p.viewport is not None:
            vsrc = _viewport_vertex_shader(vsrc)
            fsrc = _viewport_deposit_shader(fsrc)
        mat = self.parent.create(_td('glslMAT'), tag + '_mat')
        self.ops.append(mat)
        vdat = self.parent.create(_td('textDAT'), tag + '_vert')
        vdat.text = vsrc
        pdat = self.parent.create(_td('textDAT'), tag + '_pix')
        pdat.text = fsrc
        self.ops.extend([vdat, pdat])
        _try(lambda: setattr(mat.par, 'glslversion', '4.60'))
        mat.par.vdat = vdat
        mat.par.pdat = pdat
        _try(lambda: setattr(mat.par, 'sampler0name', 'xyzTex'))
        _try(lambda: setattr(mat.par, 'sampler0top', xyz))
        _try(lambda: setattr(mat.par, 'sampler1name', 'rgbaTex'))
        _try(lambda: setattr(mat.par, 'sampler1top', rgba))
        if p.draw_mode == 'billboards':            # spriteTex must be bound even if shapeMode != 0
            sprite = self._resolve_read(p.inputs.get('spriteTex')) or self._default_input_top()
            _try(lambda: setattr(mat.par, 'sampler2name', 'spriteTex'))
            _try(lambda s=sprite: setattr(mat.par, 'sampler2top', s))
            # orderTex (reference 0ed489ec): depthKeys+depthMerge's back-to-front agent order,
            # read by the BLEND_MODE==1 reindex in BILLBOARD_VERT. Bound even for additive-mode
            # clones (harmless — that branch never executes when blendMode!=1).
            order = self._resolve_read(p.inputs.get('orderTex')) or self._default_input_top()
            _try(lambda: setattr(mat.par, 'sampler3name', 'orderTex'))
            _try(lambda s=order: setattr(mat.par, 'sampler3top', s))
            # spriteMeanTex: the aperture-defocus kernel's mean sprite coverage (5x5 rgba32f).
            sprite_mean = (self._resolve_read(p.inputs.get('spriteMeanTex'))
                           or self._default_input_top())
            _try(lambda: setattr(mat.par, 'sampler4name', 'spriteMeanTex'))
            _try(lambda s=sprite_mean: setattr(mat.par, 'sampler4top', s))
        # Deposit blend from the pass spec: True -> additive ONE/ONE (default), or an explicit
        # factor pair like ['ONE','ONE_MINUS_SRC_ALPHA'] (premultiplied OVER, pointsBillboardRender
        # alpha mode). Map reference GL factor names -> TD MAT blend enum values. blendop stays 'add'
        # (FUNC_ADD): OVER is src*srcF + dst*dstF with dstF = ONE_MINUS_SRC_ALPHA.
        factors = p.blend_factors or ("ONE", "ONE")
        srcf = _BLEND_FACTOR_MAP.get(factors[0], 'one')
        dstf = _BLEND_FACTOR_MAP.get(factors[1], 'one')
        for _p, _v in (('blending', True), ('srcblend', srcf), ('destblend', dstf),
                       ('blendop', 'add'), ('depthtest', False), ('depthwriting', False)):
            _try(lambda _p=_p, _v=_v: setattr(mat.par, _p, _v))
        declared = uniform_binder.declared_uniform_names(vsrc + '\n' + fsrc)
        # Reference 0ed489ec's perspective viewMode needs the engine-global `resolution` (aspect
        # correction) — no prior deposit shader declared an engine global, so this merge (already
        # standard for every other GLSL TOP pass, see engine_uniforms() call above) was never
        # needed here before.
        merged = dict(engine_uniforms(self.width, self.height, self.time))
        merged.update(resolved_uniforms)
        if p.viewport is not None:
            box = _dim.resolve_viewport(p.viewport, self.width, self.height, resolved_uniforms)
            merged['nmViewportBox'] = [box[k] for k in ('x', 'y', 'w', 'h')]
            merged['nmTargetSize'] = [tw, th]
        bound = {k: v for k, v in merged.items() if k in declared}
        uniform_binder.bind_uniforms(mat, bound)
        self._effect_uniforms.append((mat, bound))
        # 'engine': True — this record's build-time source is the SAME engine ∪
        # pass merge (see above), and the deposit shaders declare engine globals
        # (`resolution`). A False here would make refresh_uniforms re-bind from
        # pass uniforms only, dropping `resolution` and truncating the last
        # Vectors slot on every set_time/external-state refresh.
        self._dynamic_uniforms.append({
            'op': mat, 'bound': bound, 'pass': p,
            'source': p.uniforms, 'specs': p.uniform_specs,
            'declared': declared, 'engine': True,
            'viewport': p.viewport, 'viewport_size': [tw, th] if p.viewport is not None else None,
        })
        _try(lambda: setattr(geo.par, 'material', mat))

        # -- render the scatter (transparent bg; clears, then accumulates onto prior) --
        rnd = self.parent.create(_td('renderTOP'), tag + '_render')
        self.ops.append(rnd)
        rnd.par.geometry = geo
        rnd.par.camera = self._points_camera()
        rnd.par.outputresolution = 'custom'
        rnd.par.resolutionw = tw
        rnd.par.resolutionh = th
        rnd.par.format = fmt
        for _p, _v in (('bgcolorr', 0), ('bgcolorg', 0), ('bgcolorb', 0), ('bgcolora', 0)):
            _try(lambda _p=_p, _v=_v: setattr(rnd.par, _p, _v))
        _try(lambda: setattr(rnd.par, 'antialias', 'aa1'))   # aa1 = 1x (off); '1' selects index 1 = aa2

        over = tuple(factors) == ('ONE', 'ONE_MINUS_SRC_ALPHA')
        out = rnd if prior is None else self._add_top(prior, rnd, tag + '_acc', tw, th, fmt, over=over)
        self._prog_tops.setdefault(p.prog_name, []).append(rnd)
        self._tex_res[trail_id] = (tw, th)
        self.tex_top[trail_id] = out
        if self.surfaces is not None:
            self.surfaces.note_write(trail_id, out)
        self._warn('points %s: %s ss=%d -> trail %s %dx%d %s%s' % (
            p.id, p.draw_mode, ss, trail_id, tw, th, fmt, '' if prior is None else ' (+prior)'))
        return out

    def _points_camera(self):
        """A shared dummy orthographic Camera COMP — a Render TOP requires a camera even though the
        deposit vertex shader writes gl_Position directly in NDC (so the camera matrices are unused)."""
        if self._points_cam is None:
            cam = self.parent.create(_td('cameraCOMP'), 'nm_points_cam')
            self.ops.append(cam)
            for _p, _v in (('projection', 'ortho'), ('orthowidth', 2.0), ('tz', 2.0),
                           ('near', 0.1), ('far', 10.0)):
                _try(lambda _p=_p, _v=_v: setattr(cam.par, _p, _v))
            self._points_cam = cam
        return self._points_cam

    def _build_triangles(self, p, graph, resolved_uniforms=None):
        """drawMode triangles (render/meshRender): draw the mesh textures as real triangles.

        The reference is a bufferless gl.drawArrays(gl.TRIANGLES, 0, meshPositions.w*h) whose
        vertex shader texel-fetches meshPositions/meshNormals by gl_VertexID, with a depth test
        (LESS, depth writes on), back-face culling (frontFace CCW, cullFace BACK), and blending
        disabled (webgl2.js triangles branch). TD has no bufferless draw, so this is a Geo COMP
        (one closed 3-gon Circle SOP instanced once per 3-vertex group) + GLSL MAT + Render TOP:
        instance i corner c recovers the linear vertex id as TDInstanceID()*3 + gl_VertexID
        (mesh_shaders.py), so each meshPositions texel becomes exactly one vertex and a trailing
        partial triangle rasterizes nothing, matching the reference's draw truncation. Uncovered
        pixels composite the pass's prior (the `clear` background); covered pixels are the frag's
        opaque vec4(color, 1.0) overwrite."""
        from . import mesh_shaders
        if resolved_uniforms is None:
            resolved_uniforms = automation.resolve_uniforms(
                p.uniforms, p.uniform_specs, self.time, self.external_state)
        pos_id = p.inputs.get('meshPositions')
        nrm_id = p.inputs.get('meshNormals')
        pos = self._resolve_read(pos_id) if pos_id else None
        nrm = self._resolve_read(nrm_id) if nrm_id else None
        if pos is None:
            if pos_id:
                self._warn('pass %s input meshPositions -> unresolved texId %s (bound default black)' % (
                    p.id, pos_id))
            pos = self._default_input_top()
        if nrm is None:
            if nrm_id:
                self._warn('pass %s input meshNormals -> unresolved texId %s (bound default black)' % (
                    p.id, nrm_id))
            nrm = self._default_input_top()
        # instance count = complete triangles in the positions texture (w*h texels / 3 vertices).
        # An unbound mesh (the shared 1x1 default black TOP) yields one instance whose extra
        # vertices the shader parks off-screen — the reference's draw of a 1-texel texture is
        # 1 vertex, which also rasterizes nothing.
        pw = ph = None
        rw = self._tex_res.get(pos_id)
        if rw and rw[0]:
            pw, ph = int(rw[0]), int(rw[1] or 1)
        if pw is None:
            try:
                pw = int(pos.par.resolutionw.eval())
                ph = int(pos.par.resolutionh.eval())
            except Exception:
                pw = ph = 1
        n_tri = max(1, (pw * ph) // 3)

        out_id = p.outputs.get('fragColor') or next(iter(p.outputs.values()), None)
        spec = graph.spec_for(out_id)
        if spec is not None:
            tw = int(_dim.resolve_dimension(spec.width, self.width, resolved_uniforms))
            th = int(_dim.resolve_dimension(spec.height, self.height, resolved_uniforms))
            fmt = FORMAT_MAP.get(spec.fmt, 'rgba16float')
        else:
            tw, th, fmt = self.width, self.height, 'rgba16float'
        prior = self.tex_top.get(out_id)      # the `clear` background we draw over (or None)
        if p.clear:
            prior = None

        tag = self._unique_name(p.id)
        # -- geometry: one closed 3-gon (a triangle primitive), instanced once per complete
        # triangle. This TD build has no Triangle SOP; the Circle SOP's polygon with 3 divisions
        # is one closed 3-vertex polygon (host-probed), i.e. exactly the reference's per-triangle
        # vertex triple, in one primitive each so the draw covers 3 unique vertices per triangle.
        geo = self.parent.create(_td('geometryCOMP'), tag + '_geo')
        self.ops.append(geo)
        for _c in list(geo.children):             # a fresh Geo COMP ships a default torus1 SOP
            _try(lambda _c=_c: _c.destroy())
        tri = geo.create(_td('circleSOP'), tag + '_tri')
        for _p, _v in (('type', 'poly'), ('divs', 3), ('arc', 'closed')):
            _try(lambda _p=_p, _v=_v: setattr(tri.par, _p, _v))
        for _f in ('render', 'display'):          # SOP positions are unused (the MAT writes
            _try(lambda _f=_f: setattr(tri, _f, True))   # gl_Position from the mesh textures)
        for _p, _v in (('instancing', True), ('instancecountmode', 'manual'),
                       ('numinstances', n_tri)):
            _try(lambda _p=_p, _v=_v: setattr(geo.par, _p, _v))

        # -- material: the authority render.vert/render.frag math (mesh_shaders) --
        vsrc, fsrc = mesh_shaders.shaders()
        if p.viewport is not None:
            vsrc = _viewport_vertex_shader(vsrc)
            fsrc = _viewport_deposit_shader(fsrc)
        mat = self.parent.create(_td('glslMAT'), tag + '_mat')
        self.ops.append(mat)
        vdat = self.parent.create(_td('textDAT'), tag + '_vert')
        vdat.text = vsrc
        pdat = self.parent.create(_td('textDAT'), tag + '_pix')
        pdat.text = fsrc
        self.ops.extend([vdat, pdat])
        _try(lambda: setattr(mat.par, 'glslversion', '4.60'))
        mat.par.vdat = vdat
        mat.par.pdat = pdat
        _try(lambda: setattr(mat.par, 'sampler0name', 'meshPositions'))
        _try(lambda: setattr(mat.par, 'sampler0top', pos))
        _try(lambda: setattr(mat.par, 'sampler1name', 'meshNormals'))
        _try(lambda: setattr(mat.par, 'sampler1top', nrm))
        # The reference triangles-branch GL state: DEPTH_TEST on with the strict LESS compare
        # (TD's MAT default is 'lessorequal'), depth writes on, and back-face culling (the MAT
        # cullface menu; frontFace stays CCW). Blending stays off. Assigned strictly — a missing
        # or rejected parameter must stop the build, not silently leave the TD default — and
        # verified by reading each parameter back from the operator.
        for _p, _v in (('depthtest', True), ('depthfunc', 'less'), ('depthwriting', True),
                       ('cullface', 'backfaces'), ('blending', False)):
            setattr(mat.par, _p, _v)
            _got = getattr(mat.par, _p)
            if hasattr(_got, 'eval') and callable(_got.eval):
                _got = _got.eval()
            if _got != _v:
                raise RuntimeError('%s: par %s is %r, expected %r' % (tag, _p, _got, _v))
        declared = uniform_binder.declared_uniform_names(vsrc + '\n' + fsrc)
        merged = dict(engine_uniforms(self.width, self.height, self.time))
        merged.update(resolved_uniforms)
        if p.viewport is not None:
            box = _dim.resolve_viewport(p.viewport, self.width, self.height, resolved_uniforms)
            merged['nmViewportBox'] = [box[k] for k in ('x', 'y', 'w', 'h')]
            merged['nmTargetSize'] = [tw, th]
        bound = {k: v for k, v in merged.items() if k in declared}
        uniform_binder.bind_uniforms(mat, bound)
        self._effect_uniforms.append((mat, bound))
        # 'engine': True — the mesh shaders declare the engine global `aspect`; a False here would
        # make refresh_uniforms re-bind from pass uniforms only and drop it (see _build_points).
        self._dynamic_uniforms.append({
            'op': mat, 'bound': bound, 'pass': p,
            'source': p.uniforms, 'specs': p.uniform_specs,
            'declared': declared, 'engine': True,
            'viewport': p.viewport, 'viewport_size': [tw, th] if p.viewport is not None else None,
        })
        _try(lambda: setattr(geo.par, 'material', mat))

        # -- render the mesh (transparent bg; covers the prior only where a triangle lands) --
        rnd = self.parent.create(_td('renderTOP'), tag + '_render')
        self.ops.append(rnd)
        rnd.par.geometry = geo
        rnd.par.camera = self._points_camera()
        rnd.par.outputresolution = 'custom'
        rnd.par.resolutionw = tw
        rnd.par.resolutionh = th
        rnd.par.format = fmt
        for _p, _v in (('bgcolorr', 0), ('bgcolorg', 0), ('bgcolorb', 0), ('bgcolora', 0)):
            _try(lambda _p=_p, _v=_v: setattr(rnd.par, _p, _v))
        _try(lambda: setattr(rnd.par, 'antialias', 'aa1'))   # aa1 = 1x (off); '1' selects index 1 = aa2

        # Covered pixels carry alpha 1, so the OVER composite is the reference's opaque overwrite
        # there and the untouched clear background everywhere else.
        out = rnd if prior is None else self._add_top(prior, rnd, tag + '_comp', tw, th, fmt, over=True)
        self._prog_tops.setdefault(p.prog_name, []).append(rnd)
        self._tex_res[out_id] = (tw, th)
        self.tex_top[out_id] = out
        if self.surfaces is not None:
            self.surfaces.note_write(out_id, out)
        self._warn('triangles %s: %dx%d positions tex -> %d instances -> %s %dx%d %s%s' % (
            p.id, pw, ph, n_tri, out_id, tw, th, fmt, '' if prior is None else ' (+prior)'))
        return out

    def _add_top(self, a, b, name, w, h, fmt, over=False):
        """A 2-input GLSL TOP that outputs a+b — the additive accumulation of the scattered points
        onto the trail's prior content (== the reference deposit drawing onto the trail FBO without
        clearing; addition is associative). With `over`, it outputs b + a*(1-b.a) instead: the
        premultiplied OVER deposit (ONE, ONE_MINUS_SRC_ALPHA) is associative too, so compositing
        the separately rendered scatter over the prior equals drawing it onto the prior."""
        combine = ('texture(sTD2DInputs[1], vUV.st) + texture(sTD2DInputs[0], vUV.st) * '
                   '(1.0 - texture(sTD2DInputs[1], vUV.st).a)' if over else
                   'texture(sTD2DInputs[0], vUV.st) + texture(sTD2DInputs[1], vUV.st)')
        dat = self.parent.create(_td('textDAT'), name + '_src')
        # Saturate the accumulator to the float16 range. The reference's WebGL2/ANGLE float16 trail
        # FBO SATURATES additive overflow to 65504; TD's Metal float16 yields +Inf instead, which the
        # downstream alpha-composite blend (`/outAlpha`) turns into NaN that the blur then smears to a
        # black frame. clamp(...,0,65504) reproduces WebGL2's saturation (clamp(+Inf,...) == 65504),
        # bounding the deposit/diffuse/blend feedback loop exactly as the reference is bounded.
        dat.text = ('layout(location = 0) out vec4 fragColor;\n'
                    'void main(){ fragColor = TDOutputSwizzle(clamp('
                    + combine + ', 0.0, 65504.0)); }\n')
        g = self.parent.create(_td('glslTOP'), name)
        self.ops.extend([dat, g])
        g.par.pixeldat = dat
        _try(lambda: setattr(g.par, 'glslversion', '4.60'))
        g.par.outputresolution = 'custom'
        g.par.resolutionw = w
        g.par.resolutionh = h
        g.par.format = fmt
        _try(lambda: g.inputConnectors[0].connect(a))
        _try(lambda: g.inputConnectors[1].connect(b))
        _match_reference_sampling(g)
        return g

    # -- helpers -----------------------------------------------------------
    def _resolve_read(self, tex_id):
        """texId -> the TOP to read it from.

        WITHIN-frame first: if an earlier pass already wrote this texId this build, read that
        producer (the last-writer ping-pong chain). Otherwise, if the texId needs a cross-frame
        value (read-before-write), resolve to a lazily-created Feedback TOP (1-frame delay)."""
        if tex_id in self.tex_top:
            return self.tex_top[tex_id]
        if tex_id in self._feedback:
            fb = self._feedback[tex_id]
            if fb is None:
                fb = self.parent.create(_td('feedbackTOP'), _safe_name(tex_id) + '_fb')
                self.ops.append(fb)
                self._feedback[tex_id] = fb
            return fb
        if self.surfaces is not None:
            t = self.surfaces.read_top(tex_id)
            if t is not None:
                return t
        return None

    def _primary_output_spec(self, p, graph):
        # primary attachment is `color` (or the first output); resolve its texId spec.
        tex_id = p.outputs.get('color') or next(iter(p.outputs.values()), None)
        return graph.spec_for(tex_id) if tex_id else None

    def _apply_res_format(self, g, spec, uniforms=None, format_override=None, fold=None):
        w = self.width
        h = self.height
        fmt = format_override or 'rgba16float'
        if spec is not None:
            # Pass the pass's uniforms so dynamic dims resolve to the ACTUAL value, not the spec
            # default: ns_velocity is {screenDivide: zoom_chain_1} — without uniforms it falls back
            # to default 4 (64x64 instead of screen/zoom), running the whole sim at the wrong grid.
            w = _dim.resolve_dimension(spec.width, self.width, uniforms)
            h = _dim.resolve_dimension(spec.height, self.height, uniforms)
            if format_override is None:
                fmt = FORMAT_MAP.get(spec.fmt, 'rgba16float')
        if fold is not None:
            w, h = fold['w'], fold['h']
        _try(lambda: setattr(g.par, 'outputresolution', 'custom'))
        _try(lambda: setattr(g.par, 'resolutionw', int(w)))
        _try(lambda: setattr(g.par, 'resolutionh', int(h)))
        _try(lambda: setattr(g.par, 'format', fmt))
        _match_reference_sampling(g)

    def _present_top(self, graph):
        if graph.render_surface:
            for cand in ('global_%s' % graph.render_surface, graph.render_surface):
                if cand in self.tex_top:
                    return self.tex_top[cand]
        # fallback: the last pass's primary output.
        if graph.passes:
            last = graph.passes[-1]
            tex_id = last.outputs.get('color') or next(iter(last.outputs.values()), None)
            return self.tex_top.get(tex_id)
        return None

    def _warn(self, msg):
        self.warnings.append(msg)
        try:
            debug('[td_backend] ' + msg)  # noqa: F821 — TD global
        except Exception:
            pass


def _glsl_lit(v):
    if isinstance(v, bool):
        return '1' if v else '0'
    return str(v)


# 3D volume atlas size cap (see TDBackend._cap_volume_size). Default 64: a folded 64-voxel atlas fits
# TD's Non-Commercial 1280 cook-resolution cap; raise on a Commercial/Educational license.
_MAX_VOLUME_SIZE = int(os.environ.get('NM_MAX_VOLUME_SIZE', '64'))
_UNFOLDED_VOLUME_SIZE = 32          # largest volumeSize whose unfolded atlas (32x1024) fits the cap
_COOK_RESOLUTION_CAP = 1280         # TD Non-Commercial maximum TOP width and height


# Sampling calls the volume fold does not remap (texelFetch is remapped; gl_FragCoord is unfolded
# only in writers). Matched anywhere in a volume reader, since a sampler may arrive as a parameter.
_UNFOLDABLE_READ_RE = re.compile(r'\b(?:texture|textureLod|textureGrad|textureOffset|textureGather|'
                                 r'textureProj|textureSize|texelFetchOffset)\s*\(')


def _is_volume_spec(spec):
    """A `volumeSize x volumeSize^2` atlas texture spec."""
    if spec is None or not isinstance(spec.width, dict) or not isinstance(spec.height, dict):
        return False
    param = spec.width.get('param')
    return bool(param) and spec.height.get('param') == param and spec.height.get('power') == 2


def _volume_fold(vs):
    """Fold a `vs x vs^2` volume atlas into bands that fit the cook-resolution cap, or None when the
    unfolded atlas already fits (or no fold fits).

    The reference atlas stores voxel (x, y, z) at (x, y + z*vs). The fold keeps `m` slices per band
    (the largest divisor of vs with vs*m <= cap) and lays the `vs/m` bands side by side:
    (x + (z / m)*vs, y + (z % m)*vs). One extra marker column makes the folded size distinct, so a
    reading shader recognises a folded input from its textureSize alone."""
    if vs * vs <= _COOK_RESOLUTION_CAP:
        return None
    slices = max(d for d in range(1, vs + 1) if vs % d == 0 and vs * d <= _COOK_RESOLUTION_CAP)
    bands = vs // slices
    if vs * bands + 1 > _COOK_RESOLUTION_CAP:
        return None
    return {'vs': vs, 'm': slices, 'bands': bands, 'w': vs * bands + 1, 'h': vs * slices}


_FOLD_READ = '''vec4 nm_volumeFetch(sampler2D s, ivec2 c, int l) {
    if (textureSize(s, 0) == ivec2(NM_FOLD_W, NM_FOLD_H)) {
        int z = c.y / NM_FOLD_VS;
        c = ivec2(c.x + (z / NM_FOLD_M) * NM_FOLD_VS, c.y - z * NM_FOLD_VS + (z % NM_FOLD_M) * NM_FOLD_VS);
    }
    return texelFetch(s, c, l);
}
#define texelFetch(s, c, l) nm_volumeFetch(s, c, l)
'''

_FOLD_WRITE_MAIN = '''
void main() {
    ivec2 nm_p = ivec2(gl_FragCoord.xy);
    int nm_band = nm_p.x / NM_FOLD_VS;
    if (nm_band >= NM_FOLD_BANDS) return;
    int nm_z = nm_band * NM_FOLD_M + nm_p.y / NM_FOLD_VS;
    nm_FragCoord = vec4(float(nm_p.x - nm_band * NM_FOLD_VS) + 0.5,
                        float(nm_p.y % NM_FOLD_VS + nm_z * NM_FOLD_VS) + 0.5, gl_FragCoord.zw);
    nm_volumeMain();
}
'''


def _apply_volume_fold(source, fold_out, fold_in):
    """Make an effect pass read and/or write folded volume atlases (see _volume_fold).

    A pass writing a folded atlas runs its original `main` as `nm_volumeMain` with `gl_FragCoord`
    replaced by the unfolded reference atlas coordinate. A pass reading one routes `texelFetch`
    through `nm_volumeFetch`, which folds the coordinate for inputs of the folded size."""
    fold = fold_out or fold_in
    if fold is None:
        return source
    header = ''.join('#define %s %d\n' % (k, fold[v]) for k, v in (
        ('NM_FOLD_VS', 'vs'), ('NM_FOLD_M', 'm'), ('NM_FOLD_BANDS', 'bands'),
        ('NM_FOLD_W', 'w'), ('NM_FOLD_H', 'h')))
    if fold_in is not None:
        header += _FOLD_READ
    if fold_out is None:
        return header + source
    body = re.sub(r'\bgl_FragCoord\b', 'nm_FragCoord', source)
    body, renamed = re.subn(r'\bvoid\s+main\s*\(\s*(?:void\s*)?\)', 'void nm_volumeMain()', body)
    if renamed != 1:
        raise ValueError('volume fold needs exactly one main(), found %d' % renamed)
    return header + 'vec4 nm_FragCoord;\n' + body + _FOLD_WRITE_MAIN

# Native macOS Apple-Silicon GPUs support at least 64 aggregate color-attachment bytes per sample.
# TouchDesigner's GLSL TOP exposes no per-attachment formats, so MRT passes need one common format
# within that budget. Keep an override for empirically stricter devices (for example, 32-byte paths).
_MAX_COLOR_BYTES_PER_SAMPLE = int(os.environ.get('NM_MAX_COLOR_BYTES_PER_SAMPLE', '64'))

_BOOL_DEFINE_RE = re.compile(r'#define\s+(\w+)\s+(?:true|false)\b')
# A define used as a BARE boolean condition — `if (NAME)` / `if (!NAME)` — is a GLSL bool even when
# the shader carries no `#define NAME true|false` fallback (the reference's render3d/synth3d shaders
# rely on the expander always injecting it; WebGL2/ANGLE accepts `if (0)`, strict #version 460 does
# NOT). `if (FILTERING == 1)` is NOT matched (the `== 1` keeps FILTERING an int).
_BOOL_IF_RE = re.compile(r'\bif\s*\(\s*!?\s*([A-Za-z_]\w*)\s*\)')


def _strip_comments_for_scan(source):
    """Remove GLSL comments from detector input while preserving the assembled source.

    Comment spans become whitespace, with block-comment newlines retained. A small stateful scan
    handles both comment forms and unterminated block comments without the ambiguity of a regex.
    """
    out = []
    i = 0
    while i < len(source):
        if source.startswith('//', i):
            i += 2
            while i < len(source) and source[i] != '\n':
                i += 1
            out.append(' ')
        elif source.startswith('/*', i):
            i += 2
            while i < len(source) and not source.startswith('*/', i):
                if source[i] == '\n':
                    out.append('\n')
                i += 1
            i = min(i + 2, len(source))
            out.append(' ')
        else:
            out.append(source[i])
            i += 1
    return ''.join(out)


def _bool_define_keys(frag_text):
    """Keys that are GLSL bools — declared via an in-shader `#define K true|false` fallback OR used
    as a bare `if (K)` / `if (!K)` condition. These must be injected as true/false (not 1/0) so a
    strict-core boolean condition stays a bool (else TD rejects `if (0)`)."""
    scan_text = _strip_comments_for_scan(frag_text)
    return set(_BOOL_DEFINE_RE.findall(scan_text)) | set(_BOOL_IF_RE.findall(scan_text))


def _truthy(v):
    if isinstance(v, str):
        return v.strip().lower() not in ('0', 'false', '', 'none')
    return bool(v)


def _defines_for_pass(p):
    """Recover a pass-clone's compile-time defines (VIEW_MODE/BLEND_MODE/BLUR_LAYER) from the
    `__KEY_VALUE` suffix baked into `p.program` (expander.py / reference export-graph.mjs, both
    0ed489ec's per-viewMode/blendMode deposit clones). The reference deliberately never puts
    these on the serialized `pass.defines` itself — it stays effect-level only — so a consumer
    that needs the actual per-clone value has to parse it back out of the program name, same as
    the program-name lookup itself (see expander.py's own comment on this). Without this, a
    clone whose shader references e.g. `VIEW_MODE` compiles with it undeclared."""
    out = dict(p.defines)
    if not p.program or not p.node_id or not p.prog_name:
        return out
    prefix = '%s_%s' % (p.node_id, p.prog_name)
    if not p.program.startswith(prefix):
        return out
    for chunk in p.program[len(prefix):].split('__'):
        if not chunk:
            continue
        key, sep, value = chunk.rpartition('_')
        if not sep:
            continue
        try:
            out[key] = int(value)
        except ValueError:
            try:
                out[key] = float(value)
            except ValueError:
                out[key] = value
    return out


def _assemble_effect_source(frag_text, defines):
    """Prepend define overrides without modifying the original fragment source."""
    bool_keys = _bool_define_keys(frag_text)
    header = ''.join(
        '#define %s %s\n' % (
            key,
            ('true' if _truthy(value) else 'false')
            if key in bool_keys else _glsl_lit(value),
        )
        for key, value in defines.items()
    )
    return header + frag_text


def _try(fn):
    try:
        fn()
    except Exception:
        pass


def _match_reference_sampling(top):
    """Make a GLSL TOP sample its inputs exactly like the reference WebGL2 backend, which creates
    every intermediate *surface* render target with NEAREST min/mag + CLAMP_TO_EDGE
    (`webgl2.js` texParameteri; the WebGPU backend mirrors it: "surface inputs sample NEAREST").

    Two TD defaults are wrong for this:
      - `inputextenduv` defaults to "zero" (transparent edge) -> set "hold" (= CLAMP_TO_EDGE).
        Menu: hold|zero|repeat|mirror. (Was the blur border-ring bug.)
      - `inputfiltertype` ("Input Smoothness") defaults to "linear" (Interpolate Pixels) -> set
        "nearest" (= NEAREST). 1:1 effects are unaffected (nearest == linear at texel centers),
        but anything that resamples at warped/fractional coords (polar, pinch, distortion, uvRemap,
        chromaticAberration, bloom upsample, ...) needs NEAREST to match the golden.
    """
    _try(lambda: setattr(top.par, 'inputextenduv', 'hold'))
    _try(lambda: setattr(top.par, 'inputfiltertype', 'nearest'))
