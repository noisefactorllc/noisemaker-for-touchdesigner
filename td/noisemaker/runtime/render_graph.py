# render_graph.py — the in-memory model of the normalized Render Graph JSON.
#
# Pure Python (no TouchDesigner API) so it can be unit-tested with stock python3.
# Shape contract: ../../../docs/GRAPH-JSON-SCHEMA.md (mirrors reference/03 + 04).
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class TextureSpec:
    width: Any = "screen"          # Dim: number | "screen"/"auto" | "6.25%" | {param|screenDivide|scale}
    height: Any = "screen"
    depth: Any = None
    is3D: bool = False
    fmt: str = "rgba16f"           # rgba16f | rgba32f | rgba8
    usage: list[str] = field(default_factory=list)
    # GAP-004 texture policies (opt-in; absent on plain specs). `filter` is
    # authorable on 3D textures only; `mipmaps`/`persistent` on 2D only (the
    # definition validator enforces the container split). TD semantics are
    # documented in the TDBackend docstring (GAP-004 round).
    filter: Optional[str] = None   # 'nearest' | 'linear'
    mipmaps: Optional[bool] = None
    persistent: Optional[bool] = None

    @staticmethod
    def from_dict(d: dict) -> "TextureSpec":
        return TextureSpec(
            width=d.get("width", "screen"),
            height=d.get("height", "screen"),
            depth=d.get("depth"),
            is3D=bool(d.get("is3D", False)),
            fmt=d.get("format", "rgba16f"),
            usage=list(d.get("usage", [])),
            filter=d.get("filter"),
            mipmaps=d.get("mipmaps"),
            persistent=d.get("persistent"),
        )


@dataclass
class Pass:
    id: str
    pass_type: str                 # "effect" | "blit"
    namespace: Optional[str]
    func: Optional[str]            # effect function -> selects the .frag program dir
    prog_name: Optional[str]       # program basename -> the specific <prog>.frag
    program: Optional[str]         # graph program id (e.g. "node_0_noise")
    defines: dict[str, Any] = field(default_factory=dict)   # compile-time #define overrides
    inputs: dict[str, str] = field(default_factory=dict)    # samplerName -> texId | "none"
    outputs: dict[str, str] = field(default_factory=dict)   # attachment -> texId (MRT: color,color1,…)
    uniforms: dict[str, Any] = field(default_factory=dict)  # name -> literal value
    uniform_specs: dict[str, Any] = field(default_factory=dict)
    # execution modifiers
    draw_mode: Optional[str] = None         # "points" -> scatter (Phase 5.5)
    count: Any = None
    count_uniform: Optional[str] = None
    draw_buffers: int = 1                    # MRT attachment count
    # Raw blend spec: True (additive Blend One One), a factor pair like
    # ['ONE','ONE_MINUS_SRC_ALPHA'] (premultiplied OVER), or None (no blend declared).
    blend: Any = None
    repeat: Any = None                       # int | uniform-name
    clear: Any = None
    # Per-pass runIf/skipIf gating as declared on the effect DEFINITION. NOT present in the
    # serialized graph (the reference expander omits it when building passes), and the TD backend
    # does NOT act on it: like the reference, every pass always runs (Pipeline.shouldSkipPass is a
    # no-op because pass.conditions is undefined). Parsed here only so a stray `conditions` key in
    # a graph JSON loads harmlessly; nothing gates on it. {runIf|skipIf: [{uniform, equals}]}.
    conditions: Optional[dict] = None
    # metadata
    effect_key: Optional[str] = None
    node_id: Optional[str] = None
    step_index: int = 0

    @property
    def is_blit(self) -> bool:
        return self.pass_type == "blit"

    @property
    def is_effect(self) -> bool:
        return self.pass_type == "effect"

    @property
    def is_points(self) -> bool:
        return self.draw_mode == "points"

    @property
    def is_scatter(self) -> bool:
        """A geometry scatter draw (agents -> trail): points (1px) or billboards (sized sprites)."""
        return self.draw_mode in ("points", "billboards")

    @property
    def is_mrt(self) -> bool:
        return (self.draw_buffers or 0) > 1 or len(self.outputs) > 1

    @property
    def blend_factors(self):
        """Resolve the raw blend spec to a (src, dst) factor-name pair, or None for no blend.
        `True` -> additive ONE/ONE; a 2-element list -> that explicit pair (case-insensitive)."""
        b = self.blend
        if b is True:
            return ("ONE", "ONE")
        if isinstance(b, (list, tuple)) and len(b) == 2:
            return (str(b[0]).upper(), str(b[1]).upper())
        return None

    @staticmethod
    def from_dict(d: dict) -> "Pass":
        return Pass(
            id=d["id"],
            pass_type=d.get("passType", "effect"),
            namespace=d.get("namespace"),
            func=d.get("func"),
            prog_name=d.get("progName"),
            program=d.get("program"),
            defines=dict(d.get("defines", {})),
            inputs=dict(d.get("inputs", {})),
            outputs=dict(d.get("outputs", {})),
            uniforms=dict(d.get("uniforms", {})),
            uniform_specs=dict(d.get("uniformSpecs", {})),
            draw_mode=d.get("drawMode"),
            count=d.get("count"),
            count_uniform=d.get("countUniform"),
            draw_buffers=int(d.get("drawBuffers", 1) or 1),
            blend=d.get("blend"),
            repeat=d.get("repeat"),
            clear=d.get("clear"),
            conditions=d.get("conditions"),
            effect_key=d.get("effectKey"),
            node_id=d.get("nodeId"),
            step_index=int(d.get("stepIndex", 0) or 0),
        )


@dataclass
class RenderGraph:
    id: str
    source: str
    render_surface: Optional[str]
    passes: list[Pass]
    allocations: dict[str, str]                 # virtual texId -> phys_N
    textures: dict[str, TextureSpec]            # texId -> spec
    programs: dict[str, Any]                    # program id -> {uniformLayout, defines}
    shaders: Optional[str] = None
    gamut: Optional[str] = None
    element_keys: dict[str, Any] = field(default_factory=dict)
    step_state_keys: dict[str, Any] = field(default_factory=dict)

    @property
    def is_legacy_1x(self) -> bool:
        from ..compiler.legacy_1x import is_legacy_1x_pragma
        return is_legacy_1x_pragma(self.shaders)

    def key_of(self, element_id: str, name: str) -> Optional[str]:
        entry = self.element_keys.get(element_id)
        if not isinstance(entry, dict):
            return None
        state = entry.get("state")
        if not isinstance(state, dict):
            return None
        return state.get(name)

    def state_keys_of(self, step_index: Any) -> Optional[dict[str, str]]:
        entry = self.step_state_keys.get(step_index)
        if entry is None:
            entry = self.step_state_keys.get(str(step_index))
        if entry is None and isinstance(step_index, str) and step_index.isdigit():
            entry = self.step_state_keys.get(int(step_index))
        if not isinstance(entry, dict):
            return None
        state = entry.get("state")
        return dict(state) if isinstance(state, dict) else None

    @staticmethod
    def from_dict(d: dict) -> "RenderGraph":
        return RenderGraph(
            id=d.get("id", ""),
            source=d.get("source", ""),
            render_surface=d.get("renderSurface"),
            passes=[Pass.from_dict(p) for p in d.get("passes", [])],
            allocations=dict(d.get("allocations", {})),
            textures={k: TextureSpec.from_dict(v) for k, v in d.get("textures", {}).items()},
            programs=dict(d.get("programs", {})),
            shaders=d.get("shaders"),
            gamut=d.get("gamut"),
            element_keys=dict(d.get("elementKeys") or {}),
            step_state_keys=dict(d.get("stepStateKeys") or {}),
        )

    def spec_for(self, tex_id: str) -> Optional[TextureSpec]:
        """Resolve a texId to its TextureSpec, following the allocations indirection."""
        if tex_id in self.textures:
            return self.textures[tex_id]
        phys = self.allocations.get(tex_id)
        if phys and phys in self.textures:
            return self.textures[phys]
        return None
