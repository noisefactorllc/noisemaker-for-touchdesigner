"""expander.py — Logical Graph (plans) -> Render Graph (passes). 1:1 port of hlsl
Compiler/Lang/Expander.cs (shaders/src/runtime/expander.js, reference/03), emitting the
normalized schema (passType/namespace/func/progName/defines/...).

SCOPE: builtin _read/_write/_read3d/_write3d, 2D + 3D effect passes, programs, texture specs
(is3D), two-pass arg/uniform processing (volumeSize inheritance), inputs/outputs mapping
(2D/3D/geo/agent lanes), palette expansion, scoped params, last-pass-to-surface fusion,
inline-write dedupe, final blit, render-surface resolution. Subchain markers + DSL loops.
Compute/MRT pass fields (entryPoint/workgroups/storage*) raise UnsupportedDsl — staged, as in hlsl.

PARITY-CRITICAL (reference/03):
  - compile-time defines: globals SORTED by name; suffix is sorted entries `__K_V`; value
    stringified like JS String(v) (§4.5).
  - colorMode first-pass / non-surface second-pass arg ordering (§4.8).
  - inputs resolution order (§5.1); outputs incl. last-pass fusion (§5.3).
  - 0 vs missing distinction; insertion order preserved (§9 hazards 4/5).

Pass values are native: uniforms are number/bool/string/list/{type:'Oscillator',...}; surfaces
are {kind,name}/{kind:'temp',index}. The C# UniformValue/ArgValue/JsonValue collapse to these.
"""
import math
import re

from . import enums
from . import palette_expansion
from .validator import UnsupportedDsl
from ..graph import dim as dimmod

_SURFACE_REF_PATTERN = re.compile(r"^(?:o|vol|geo|xyz|vel|rgba)[0-7]$")
_LEGACY_1X_SHADERS_RE = re.compile(r'^1(?:\.(?:0|[1-9][0-9]*)){0,2}$')
_GROUP_OWNER_ROLES = frozenset(['owner', 'writer', 'host-filled'])

# Legacy 1.x particle-pipeline textures (only used under `shaders 1*`).
_PARTICLE_TEX_RE = re.compile(r'^global_(xyz|vel|rgba|points_trail|life_data|[a-z]+_base_color)$')
# 2.x legacy fallback for unmigrated 1.x points/render bundles: ONLY the three
# shared particle state globals cooperate; trail, life_data, and *_base_color are private.
_LEGACY_PARTICLE_SHARED_GLOBALS = frozenset(['global_xyz', 'global_vel', 'global_rgba'])
_LEGACY_MESH_GLOBAL_RE = re.compile(r'^global_mesh\d+_(positions|normals)$')
_COLORMODE_SURFACE_KINDS = frozenset([
    'temp', 'output', 'source', 'feedback', 'vol', 'geo', 'xyz', 'vel', 'rgba', 'pipeline',
])
_CONTROL_FLOW_KEYWORDS = {
    'Branch': 'if',
    'Break': 'break',
    'Continue': 'continue',
    'Return': 'return',
}


def _element_identity(step):
    raw_id = step['args'].get('_id')
    if not isinstance(raw_id, str) or step.get('idDuplicate'):
        return None
    scope = step.get('idScope')
    return scope + '/' + raw_id if scope else raw_id


def element_state_key(identity, op):
    return 'id_' + identity + '@' + op


def _is_legacy_1x_edition(validated):
    if not isinstance(validated, dict):
        return False
    val = validated.get('shaders')
    if isinstance(val, dict):
        val = val.get('value')
    return isinstance(val, str) and _LEGACY_1X_SHADERS_RE.match(val) is not None


def _cooperating_groups_for_effect(effect_def):
    """Resolve explicit or legacy-synthesized cooperatingGroups for an effect (expander.js:126-199)."""
    if effect_def is None:
        return None
    groups = getattr(effect_def, 'cooperating_groups', None)
    if isinstance(groups, list):
        return groups
    raw = getattr(effect_def, 'raw', None) or {}
    if (
        getattr(effect_def, 'tiling', None) is not None
        or getattr(effect_def, 'loop_level', None) is not None
        or getattr(effect_def, 'format', None) is not None
        or 'tiling' in raw
        or 'loopLevel' in raw
        or 'format' in raw
        or getattr(effect_def, 'namespace', None) not in ('points', 'render')
    ):
        return None

    read_globals = set()
    write_globals = set()
    if isinstance(effect_def.textures, dict):
        for tex_name in effect_def.textures:
            if isinstance(tex_name, str) and tex_name.startswith('global_'):
                write_globals.add(tex_name)
    for out_name in (effect_def.output_xyz, effect_def.output_vel, effect_def.output_rgba):
        if isinstance(out_name, str) and out_name.startswith('global_'):
            write_globals.add(out_name)
    if isinstance(effect_def.passes, list):
        for pass_def in effect_def.passes:
            inputs = pass_def.get('inputs')
            if isinstance(inputs, dict):
                for ref in inputs.values():
                    if isinstance(ref, str) and ref.startswith('global_'):
                        read_globals.add(ref)
            outputs = pass_def.get('outputs')
            if isinstance(outputs, dict):
                for ref in outputs.values():
                    if isinstance(ref, str) and ref.startswith('global_'):
                        write_globals.add(ref)
    all_globals = read_globals | write_globals
    out_groups = []

    particle_resources = {}
    particle_has_write = False
    for name in _LEGACY_PARTICLE_SHARED_GLOBALS:
        if name not in all_globals:
            continue
        r = name in read_globals
        w = name in write_globals
        if w:
            particle_has_write = True
        particle_resources[name] = 'read-write' if (r and w) else ('write' if w else 'read')
    if particle_resources:
        is_owner = isinstance(effect_def.textures, dict) and 'global_xyz' in effect_def.textures
        out_groups.append({
            'group': 'particles',
            'role': 'owner' if is_owner else ('reader-writer' if particle_has_write else 'reader'),
            'resources': particle_resources,
        })

    if 'global_accum' in all_globals:
        r = 'global_accum' in read_globals
        w = 'global_accum' in write_globals
        out_groups.append({
            'group': 'loop',
            'role': ('reader-writer' if r else 'writer') if w else 'reader',
            'resources': {'global_accum': 'read-write' if (r and w) else ('write' if w else 'read')},
        })

    mesh_resources = {}
    is_mesh_owner = bool(getattr(effect_def, 'external_mesh', None) or raw.get('externalMesh'))
    for name in all_globals:
        if not _LEGACY_MESH_GLOBAL_RE.match(name):
            continue
        mesh_resources[name] = 'host-filled' if is_mesh_owner else 'read'
    if mesh_resources:
        out_groups.append({
            'group': 'mesh',
            'role': 'host-filled' if is_mesh_owner else 'reader',
            'resources': mesh_resources,
        })

    return out_groups if out_groups else None


def _find_cooperating_group_resource(effect_def, tex_name):
    if effect_def is None or not isinstance(tex_name, str):
        return None
    groups = _cooperating_groups_for_effect(effect_def)
    if not isinstance(groups, list):
        return None
    for entry in groups:
        if not isinstance(entry, dict):
            continue
        resources = entry.get('resources')
        if isinstance(resources, dict) and tex_name in resources:
            return {
                'group': entry.get('group'),
                'role': entry.get('role'),
                'resourceRole': resources[tex_name],
            }
    return None


def expand(validated, reg):
    return _Expander(validated['plans'], validated.get('render'), reg,
                     legacy_1x=_is_legacy_1x_edition(validated))._run()


# --- native value predicates / helpers ----------------------------------

def _is_surface(v):
    return isinstance(v, dict) and 'kind' in v


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _str_of(obj, key):
    if not isinstance(obj, dict):
        return None
    v = obj.get(key)
    return v if isinstance(v, str) else None


def _decl_name(decl):
    """Normalize a passthrough declaration: blank and 'none' name no resource.

    Mirrors the outputGeo normalization in the chain loop so a bare `outputXyz: ""`
    cannot mint a `node_<id>_` lane id that is never allocated. A declaration that does
    name a resource is returned without its surrounding whitespace, so a padded
    `outputXyz: " inputXyz"` resolves exactly like `inputXyz` instead of minting a
    `node_<id>_ inputXyz` id that no pass allocates.
    """
    if not isinstance(decl, str):
        return None
    stripped = decl.strip()
    if not stripped or stripped == 'none':
        return None
    return stripped


def _num_or(obj, key, fallback):
    v = obj.get(key) if isinstance(obj, dict) else None
    return v if (isinstance(v, (int, float)) and not isinstance(v, bool)) else fallback


def _num_default(def_):
    d = def_.get('default') if isinstance(def_, dict) else None
    if isinstance(d, bool):
        return 1 if d else 0
    if isinstance(d, (int, float)):
        return d
    return None


def _js_number_string(v):
    """JS String(number): integer-valued doubles print without '.0'."""
    if isinstance(v, float):
        if math.isnan(v):
            return "NaN"
        if math.isinf(v):
            return "-Infinity" if v < 0 else "Infinity"
        if v.is_integer():
            return str(int(v))
    if isinstance(v, int):
        return str(v)
    return repr(v)


def _arg_to_uniform(arg):
    """Native arg value -> uniform value (reference/03 ArgToUniform). Mirrors the reference
    expander's `arg.value ?? arg`: the texture-arg surface kinds (temp/output/source/feedback/
    vol/geo/xyz/vel/rgba/pipeline — texture inputs handled via pass.inputs, not pass.uniforms) are
    dropped; mesh/state surface-refs are the only ones that ARE uniforms and pass through as the
    {kind,name} object unchanged. `vol`/`geo` (e.g. a 3D generator's `source`/`geoSource` globals →
    `{kind:'vol',name:'vol0'}`) and `pipeline` were added to this drop-set together by reference
    commit ad984822 (`isTextureArg`/TEXTURE_ARG_KINDS, superseding the older per-call-site
    temp/output/source/feedback/xyz/vel/rgba OR-chains) — confirmed needed here too:
    parity/compiler/check_graph.py against synth3d_cellularAutomata3d/synth3d_reactionDiffusion3d
    DIFFed with `source`/`geoSource` leaking into `pass.uniforms` before vol/geo were added.
    `pipeline` covers a surface global whose `default` isn't itself a resolvable surface literal
    (e.g. filter/lighting's/filter/parallax's `heightMap: {type:'surface', default:'inputTex'}` —
    validator._resolve_surface_arg synthesizes `{kind:'pipeline', name:'inputTex'}` when the arg is
    omitted); handled instead in _map_inputs, same as any other texture-input surface kind. Both
    call sites already pre-skip these kinds, so the guard here is belt-and-suspenders.
    Oscillator/object dicts and number/bool/string/array pass through unchanged."""
    if arg is None:
        return None
    if _is_surface(arg) and _is_colormode_surface_kind(arg['kind']):
        return None
    if isinstance(arg, dict) and '_varRef' in arg and 'value' in arg:
        return arg['value']
    return arg


def _resolve_default_uniform(def_, dflt):
    """A global's default -> uniform value; member-string defaults resolve to their enum int."""
    type_ = _str_of(def_, 'type')
    if isinstance(dflt, bool):
        return dflt
    if isinstance(dflt, (int, float)):
        return dflt
    if isinstance(dflt, list):
        if all(isinstance(e, (int, float)) and not isinstance(e, bool) for e in dflt):
            return list(dflt)
        return dflt  # preserved as object
    if isinstance(dflt, str):
        if type_ == 'member':
            resolved = _resolve_enum_static(dflt.split('.'))
            if resolved is not None:
                return resolved
        return dflt
    return None


def _resolve_enum_static(path):
    """resolveEnum over the std/project enum tree only (no symbols), reference/03 §1."""
    if not path:
        return None
    node = enums.try_get_head(path[0])
    if node is None:
        return None
    for i in range(1, len(path)):
        if node is None or enums.is_leaf(node):
            return None
        node = node.get(path[i])
        if node is None:
            return None
    return node['value'] if (node is not None and enums.is_leaf(node)) else None


def _is_particle_tex(name):
    return isinstance(name, str) and _PARTICLE_TEX_RE.match(name) is not None


def _is_colormode_surface_kind(kind):
    return kind in _COLORMODE_SURFACE_KINDS


def _resolve_global_surface_ref(name):
    if name == 'none':
        return 'none'
    if name.startswith('global_'):
        return name
    if _SURFACE_REF_PATTERN.match(name):
        return 'global_' + name
    return name


def _parse_texture_spec(s):
    spec = {
        'width': dimmod.parse_dim(s.get('width')),
        'height': dimmod.parse_dim(s.get('height')),
        'is3D': s.get('is3D') is True,
        'format': _str_of(s, 'format'),
        'depth': None,
    }
    depth = s.get('depth')
    if depth is not None:
        spec['depth'] = dimmod.parse_dim(depth)
    if spec['width'] is None:
        spec['width'] = 'screen'
    if spec['height'] is None:
        spec['height'] = 'screen'
    filter_val = _str_of(s, 'filter')
    if filter_val:
        spec['filter'] = filter_val
    if isinstance(s.get('mipmaps'), bool):
        spec['mipmaps'] = s['mipmaps']
    if isinstance(s.get('persistent'), bool):
        spec['persistent'] = s['persistent']
    return spec


class _Expander:
    def __init__(self, plans, render, reg, legacy_1x=False):
        self._plans = plans
        self._render = render
        self._reg = reg
        self._legacy_1x = bool(legacy_1x)
        self._passes = []
        self._errors = []
        self._programs = {}        # id -> {uniformLayout, defines}
        self._texture_specs = {}   # id -> spec dict
        self._render_surface = None
        self._texture_map = {}
        self._last_written_surface = None
        self._blit_registered = False
        self._loop_group_counter = 0
        self._active_loop_group_id = 0
        self._active_loop_iterations = 0
        self._current_particle_pipeline_id = None
        self._particle_owner = None
        self._current_particle_height_tex = None
        self._current_particle_diffuse_tex = None
        self._current_particle_field_active = 0
        self._current_particle_diffuse_active = 0
        self._current_input_xyz = None
        self._current_input_vel = None
        self._current_input_rgba = None
        self._current_input_3d = None
        self._current_input_geo = None
        self._written_volumes = {}    # exported volume -> source sizing uniform
        self._read_volumes = {}       # reader sizing scope -> volume and preceding writer
        self._exported_textures = {}  # exported atlas -> source texture
        # Exported atlases whose spec was captured from the source at copy time: their
        # dimensions are frozen, a later rewrite of the source must not re-size them.
        self._copied_texture_specs = {}   # copy target -> source it was copied from
        # Per-plan / per-step state for per-instance scoping (reference cf95f49c + 2.x expander.js)
        self._global_texture_users = {}
        self._seen_effects = set()
        self._seen_private_globals = {}
        self._node_private_scopes = {}
        self._chain_cooperating_groups = {}
        self._size_param_owners = {}
        self._instance_scope_id = None
        self._state_key = None
        self._state_id = None
        self._current_effect_def = None
        self._creates_particle_textures = False
        self._inline_bound_inputs = {}
        self._step_color_mode_uniforms = {}
        self._inherits_upstream_volume_size = False
        self._owns_volume_size = False
        self._inherits_upstream_state_size = False
        self._owned_textures = set()
        self._current_node_id = None
        self._element_keys = {}
        self._step_state_keys = {}
        self._current_element_state = None
        self._current_own_state = None

    def _record_shared(self, name, key, group, owner):
        record = self._step_state_keys[str(self._current_step)]
        shared = record.setdefault('shared', {})
        if name in shared:
            return
        shared[name] = {
            'step': self._current_step, 'op': record['op'], 'identity': self._current_identity,
            'resource': name, 'key': key, **group,
            **{k: owner.get(k) for k in ('ownerStep', 'ownerOp', 'ownerIdentity', 'ownerKey')},
        }

    def _record_state(self, name, keyed, own):
        if own and self._current_own_state is not None:
            self._current_own_state[name] = keyed
        if (self._current_element_state is not None
                and self._state_key is not None
                and self._state_key in keyed):
            self._current_element_state[name] = keyed

    def _run(self):
        for plan_index, plan in enumerate(self._plans):
            if not isinstance(plan, dict):
                self._errors.append('Invalid plan entry: expected an object')
                continue
            if not isinstance(plan.get('chain'), list):
                plan_type = plan.get('type')
                keyword = _CONTROL_FLOW_KEYWORDS.get(plan_type, str(plan_type))
                self._errors.append(f"The runtime does not yet execute control flow ('{keyword}')")
                continue
            self._expand_plan(plan, plan_index)
        self._resolve_volume_handoffs()
        if self._render is not None:
            self._render_surface = self._render
        elif self._last_written_surface is not None:
            self._render_surface = self._last_written_surface
        else:
            self._errors.append("No render surface specified and no write() found - add render(oN) or write(oN)")
            self._render_surface = None
        return {
            'passes': self._passes,
            'errors': self._errors,
            'programs': self._programs,
            'textureSpecs': self._texture_specs,
            'renderSurface': self._render_surface,
            'elementKeys': self._element_keys,
            'stepStateKeys': self._step_state_keys,
        }

    def _resolve_volume_handoffs(self):
        """Follow volume handoffs after expansion so ordering and re-export do not
        change atlas dimensions. Cycles without a producer retain their defaults."""
        def resolve_volume(param, visited):
            if param in visited:
                return None
            visited.add(param)
            read = self._read_volumes.get(param)
            writer = None
            if read is not None:
                writer = read.get('writer')
                if writer is None:
                    writer = self._written_volumes.get(read.get('surface'))
            if writer is None or writer['param'] == param:
                return None
            resolved = resolve_volume(writer['param'], visited)
            return writer if resolved is None else resolved

        resolved_volumes = {}
        for param in self._read_volumes:
            source = resolve_volume(param, set())
            if source is not None:
                resolved_volumes[param] = source

        def resolve_export(tex_id, visited):
            if tex_id in visited:
                return self._texture_specs.get(tex_id)
            visited.add(tex_id)
            # A copy captured its source spec at copy time; a later rewrite of that
            # source must not re-size (or drop) the copied atlas. Only the capture
            # that is still this atlas's export source stays frozen: a re-copy
            # from a different source supersedes it.
            if self._copied_texture_specs.get(tex_id) == self._exported_textures.get(tex_id):
                return self._texture_specs.get(tex_id)
            source = self._exported_textures.get(tex_id)
            if not source or source == tex_id:
                return self._texture_specs.get(tex_id)
            spec = resolve_export(source, visited)
            if spec is not None:
                self._texture_specs[tex_id] = dict(spec)
            return self._texture_specs.get(tex_id)

        for tex_id in list(self._exported_textures):
            resolve_export(tex_id, set())
        for spec in self._texture_specs.values():
            for axis in ('width', 'height', 'depth'):
                dim = spec.get(axis)
                source = resolved_volumes.get(dim.get('param')) if isinstance(dim, dict) else None
                if source is not None:
                    new_dim = dict(dim)
                    new_dim['param'] = source['param']
                    spec[axis] = new_dim
        for p in self._passes:
            uniforms = p.get('uniforms')
            if not isinstance(uniforms, dict):
                continue
            for param, source in resolved_volumes.items():
                if param not in uniforms:
                    continue
                del uniforms[param]
                uniforms[source['param']] = source['value']
                uniforms['volumeSize'] = source['value']
                scoped = p.get('scopedParams')
                if isinstance(scoped, dict) and scoped.get('volumeSize') == param:
                    scoped['volumeSize'] = source['param']

    def _expand_plan(self, plan, plan_index):
        current_input = None
        last_inline_write_target = None
        pipe = {}  # pipelineUniforms: name -> value
        chain_scope_id = "chain_" + str(plan_index)
        self._current_particle_pipeline_id = None
        self._particle_owner = None
        self._current_particle_height_tex = None
        self._current_particle_diffuse_tex = None
        self._current_particle_field_active = 0
        self._current_particle_diffuse_active = 0
        self._current_input_xyz = self._current_input_vel = self._current_input_rgba = None
        self._current_input_3d = self._current_input_geo = None

        chain = plan['chain']
        # Per-plan state: explicit cooperatingGroups + isolated private globals on 2.x;
        # shared-global user scan under `shaders 1*` legacy editions.
        self._chain_cooperating_groups = ({} if self._legacy_1x
                                          else self._collect_chain_cooperating_groups(chain, chain_scope_id))
        self._global_texture_users = self._collect_global_texture_users(chain) if self._legacy_1x else {}
        self._seen_effects = set()
        self._seen_private_globals = {}
        self._size_param_owners = {}
        volume_size_param = "volumeSize_" + chain_scope_id
        self._current_volume_size_param = volume_size_param
        self._step_volume_size_param = volume_size_param
        for step_pos, step in enumerate(chain):
            op = step['op']
            builtin = step.get('builtin', False)
            args = step['args']
            temp = step['temp']

            if builtin and op == "_read":
                tex = args.get('tex')
                if _is_surface(tex) and tex['kind'] == 'output':
                    current_input = "global_" + tex['name']
                node_id_r = "node_" + str(temp)
                if current_input is not None:
                    self._texture_map[node_id_r + "_out"] = current_input
                continue

            if builtin and op == "_read3d":
                tex3d = args.get('tex3d')
                geo = args.get('geo')
                if _is_surface(tex3d):
                    self._current_input_3d = ("global_" + tex3d['name']) if tex3d['kind'] == 'vol' else tex3d['name']
                if _is_surface(geo):
                    self._current_input_geo = ("global_" + geo['name']) if geo['kind'] == 'geo' else geo['name']
                # Resolve the producer scope after all plans have been expanded:
                # readers may precede writers to consume the previous frame.
                volume = self._written_volumes.get(self._current_input_3d)
                if self._current_input_3d is not None:
                    # Preserve the writer visible at this read. A later filter
                    # may rewrite the same surface without becoming its size owner.
                    self._current_volume_size_param = volume_size_param
                    self._read_volumes[volume_size_param] = {'surface': self._current_input_3d, 'writer': volume}
                    value = volume.get('value') if volume is not None else None
                    pipe['volumeSize'] = 64 if value is None else value
                    pipe[volume_size_param] = pipe['volumeSize']
                node_id3 = "node_" + str(temp)
                if self._current_input_3d is not None:
                    self._texture_map[node_id3 + "_out3d"] = self._current_input_3d
                if self._current_input_geo is not None:
                    self._texture_map[node_id3 + "_outGeo"] = self._current_input_geo
                continue

            if builtin and op == "_write3d":
                tex3d = args.get('tex3d')
                geo = args.get('geo')
                node_id_w3 = "node_" + str(temp)
                if _is_surface(tex3d) and tex3d['name'] != "none" and self._current_input_3d is not None:
                    target_vol = "global_" + tex3d['name']
                    self._exported_textures[target_vol] = self._current_input_3d
                    if self._texture_specs.get(self._current_input_3d) is not None:
                        self._texture_specs[target_vol] = dict(self._texture_specs[self._current_input_3d])
                        self._copied_texture_specs[target_vol] = self._current_input_3d
                    if 'volumeSize' in pipe:
                        self._written_volumes[target_vol] = {'param': self._current_volume_size_param,
                                                             'value': pipe['volumeSize']}
                    if self._current_input_3d != target_vol:
                        self._passes.append(self._new_blit(node_id_w3 + "_write3d_vol_blit",
                                                           self._current_input_3d, target_vol, node_id_w3, temp))
                        self._ensure_blit_program()
                if _is_surface(geo) and geo['name'] != "none" and self._current_input_geo is not None:
                    target_geo = "global_" + geo['name']
                    self._exported_textures[target_geo] = self._current_input_geo
                    if self._texture_specs.get(self._current_input_geo) is not None:
                        self._texture_specs[target_geo] = dict(self._texture_specs[self._current_input_geo])
                        self._copied_texture_specs[target_geo] = self._current_input_geo
                    if self._current_input_geo != target_geo:
                        self._passes.append(self._new_blit(node_id_w3 + "_write3d_geo_blit",
                                                           self._current_input_geo, target_geo, node_id_w3, temp))
                if current_input is not None:
                    self._texture_map[node_id_w3 + "_out"] = current_input
                if self._current_input_3d is not None:
                    self._texture_map[node_id_w3 + "_out3d"] = self._current_input_3d
                if self._current_input_geo is not None:
                    self._texture_map[node_id_w3 + "_outGeo"] = self._current_input_geo
                continue

            if builtin and op == "_write":
                tex = args.get('tex')
                if _is_surface(tex) and current_input is not None:
                    if tex['name'] != "none":
                        target = "global_" + tex['name']
                        if current_input != target:
                            node_id_w = "node_" + str(temp)
                            self._passes.append(self._new_blit(node_id_w + "_write_blit",
                                                               current_input, target, node_id_w, temp))
                            self._ensure_blit_program()
                            self._last_written_surface = tex['name']
                            last_inline_write_target = {'kind': tex['kind'], 'name': tex['name']}
                    self._texture_map["node_" + str(temp) + "_out"] = current_input
                continue

            if builtin and op == "_subchain_begin":
                if current_input is not None:
                    self._texture_map["node_" + str(temp) + "_out"] = current_input
                iters = args.get('iterations')
                if _is_number(iters) and iters > 1:
                    self._loop_group_counter += 1
                    self._active_loop_group_id = self._loop_group_counter
                    self._active_loop_iterations = int(math.floor(iters))
                continue

            if builtin and op == "_subchain_end":
                if current_input is not None:
                    self._texture_map["node_" + str(temp) + "_out"] = current_input
                iters = args.get('iterations')
                if _is_number(iters) and iters > 1:
                    self._active_loop_group_id = 0
                    self._active_loop_iterations = 0
                continue

            last_inline_write_target = None

            if args.get('_skip') is True:
                node_id_s = "node_" + str(temp)
                if current_input is not None:
                    self._texture_map[node_id_s + "_out"] = current_input
                continue

            effect_name = op
            effect_def = self._reg.get_effect(effect_name)
            if effect_def is None:
                self._errors.append("Effect '" + effect_name + "' not found")
                continue

            node_id = "node_" + str(temp)
            identity = _element_identity(step)
            state_key = element_state_key(identity, effect_name) if identity is not None else None
            state_id = state_key if state_key is not None else node_id
            self._state_key = state_key
            self._state_id = state_id
            self._current_effect_def = effect_def
            self._node_private_scopes = {}
            if state_key is not None:
                entry = {'op': effect_name, 'key': state_key, 'state': {}}
                self._element_keys[identity] = entry
                self._current_element_state = entry['state']
            else:
                self._current_element_state = None
            step_record = {'op': effect_name, 'state': {}}
            self._step_state_keys[str(temp)] = step_record
            self._current_step = temp
            self._current_identity = identity
            self._current_own_state = step_record['state']
            # Preserve legacy IDs for the first instance under shaders 1*.
            if self._legacy_1x:
                if state_key is not None:
                    self._instance_scope_id = state_key
                elif id(effect_def) in self._seen_effects:
                    self._instance_scope_id = chain_scope_id + "_" + node_id
                else:
                    self._instance_scope_id = chain_scope_id
                self._seen_effects.add(id(effect_def))
            else:
                self._instance_scope_id = state_key if state_key is not None else chain_scope_id
            # Read-only globals can be external uploads, whose bindings retain chain IDs.
            owned_textures = set()
            if isinstance(effect_def.textures, dict):
                owned_textures.update(effect_def.textures.keys())
            if isinstance(effect_def.textures3d, dict):
                owned_textures.update(effect_def.textures3d.keys())
            if isinstance(effect_def.passes, list):
                for pass_def in effect_def.passes:
                    outputs = pass_def.get('outputs')
                    if isinstance(outputs, dict):
                        owned_textures.update(outputs.values())
            self._owned_textures = owned_textures
            self._current_node_id = node_id
            scoped_param_map = {}

            textures = effect_def.textures
            creates_particle_textures = isinstance(textures, dict) and 'global_xyz' in textures
            self._creates_particle_textures = creates_particle_textures
            if creates_particle_textures:
                self._current_particle_pipeline_id = state_id
                self._particle_owner = {'ownerStep': temp, 'ownerOp': effect_name,
                                        'ownerIdentity': identity, 'ownerKey': state_key}
                self._current_input_xyz = self._current_input_vel = self._current_input_rgba = None

            # 2.x inline starter input binding: bind upstream texture to first unset matching input.
            inline_bound_inputs = {}
            bound_3d = False
            if not self._legacy_1x and step.get('inlineStarter') and step.get('from') is not None:
                prev_node_id = "node_" + str(step['from'])
                upstream_2d = self._texture_map.get(prev_node_id + "_out") or current_input
                upstream_3d = self._texture_map.get(prev_node_id + "_out3d") or self._current_input_3d
                upstream_geo = self._texture_map.get(prev_node_id + "_outGeo") or self._current_input_geo
                authored_set = set(step.get('authoredInputs') or [])
                bound_2d = False
                bound_geo = False
                if isinstance(effect_def.globals, dict):
                    for gname, gdef in effect_def.globals.items():
                        if not isinstance(gdef, dict) or gname in authored_set:
                            continue
                        gtype = gdef.get('type')
                        if gtype == 'surface' and not bound_2d and upstream_2d is not None:
                            inline_bound_inputs[gname] = upstream_2d
                            bound_2d = True
                        elif gtype == 'volume' and not bound_3d and upstream_3d is not None:
                            inline_bound_inputs[gname] = upstream_3d
                            bound_3d = True
                        elif gtype == 'geometry' and not bound_geo and upstream_geo is not None:
                            inline_bound_inputs[gname] = upstream_geo
                            bound_geo = True
            self._inline_bound_inputs = inline_bound_inputs

            declares_volume_size = isinstance(effect_def.globals, dict) and 'volumeSize' in effect_def.globals
            self._inherits_upstream_volume_size = bool(
                declares_volume_size
                and self._current_input_3d is not None
                and not step.get('inlineStarter')
                and 'volumeSize' in pipe
            )
            self._owns_volume_size = bool(declares_volume_size and not self._inherits_upstream_volume_size)
            self._step_volume_size_param = self._current_volume_size_param
            if self._owns_volume_size:
                if self._state_key is not None:
                    self._step_volume_size_param = "volumeSize_" + self._state_key
                else:
                    self._step_volume_size_param = self._claim_size_param(volume_size_param, True)
                self._current_volume_size_param = self._step_volume_size_param
            self._inherits_upstream_state_size = bool(
                not self._legacy_1x
                and self._current_particle_pipeline_id is not None
                and not creates_particle_textures
                and 'stateSize' in pipe
            )

            if creates_particle_textures:
                self._current_particle_height_tex = None
                self._current_particle_diffuse_tex = None
                self._current_particle_field_active = 0
                self._current_particle_diffuse_active = 0
                pipe.pop('fieldActive', None)
                pipe.pop('diffuseActive', None)
                height_resolved = (inline_bound_inputs.get('heightTex')
                                   or (self._resolve_surface_arg(args.get('heightTex'), current_input)
                                       if 'heightTex' in args else None))
                if height_resolved is not None:
                    self._current_particle_height_tex = height_resolved
                    self._current_particle_field_active = 1
                diffuse_resolved = (inline_bound_inputs.get('diffuseTex')
                                    or (self._resolve_surface_arg(args.get('diffuseTex'), current_input)
                                        if 'diffuseTex' in args else None))
                if diffuse_resolved is not None:
                    self._current_particle_diffuse_tex = diffuse_resolved
                    self._current_particle_diffuse_active = 1

            defines, raw_define_values, define_suffix = self._build_defines(effect_def, step)
            self._collect_programs(effect_def, node_id, define_suffix, defines)
            self._collect_textures(effect_def, node_id, chain_scope_id, scoped_param_map)
            self._collect_textures3d(effect_def, node_id, chain_scope_id)

            if step.get('from') is not None:
                key = "node_" + str(step['from']) + "_out"
                current_input = self._texture_map.get(key)

            self._step_color_mode_uniforms = {}
            colormode_controlled = set()
            self._apply_global_defaults(effect_def, step, pipe, colormode_controlled)
            self._args_first_pass(effect_def, step, pipe, colormode_controlled)
            self._args_second_pass(effect_def, step, pipe, colormode_controlled)

            self._expand_passes(effect_def, step, node_id, define_suffix, defines, plan, pipe,
                                scoped_param_map, step_pos, current_input, chain_scope_id)

            # A blank or 'none' outputGeo names no resource: neither a geometry producer for
            # the reset gate below nor a resolvable texture for the geo cursor update.
            geo_decl = effect_def.output_geo
            if isinstance(geo_decl, str) and (not geo_decl.strip() or geo_decl.strip() == "none"):
                geo_decl = None

            # Same for a blank or 'none' outputTex3d: it names no volume, so the starter must not
            # mint an `${nodeId}_none` texture that no pass ever produces.
            tex3d_decl = effect_def.output_tex3d
            if isinstance(tex3d_decl, str) and (not tex3d_decl.strip() or tex3d_decl.strip() == "none"):
                tex3d_decl = None

            # 2.x inline starter with no geometry of its own (no bound geometry input, no
            # outputGeo) leaves the upstream geo cursor stale; clear it so later ops resolve
            # 'inputGeo' to their default sampler. 2D/3D cursors stay untouched.
            if not self._legacy_1x and step.get('inlineStarter') and geo_decl is None:
                globals_ = effect_def.globals if isinstance(effect_def.globals, dict) else {}
                bound_geo = any(globals_.get(name, {}).get('type') == 'geometry'
                                for name in inline_bound_inputs)
                if not bound_geo:
                    self._current_input_geo = None

            # 2.x inline starter that produced no volume of its own (no bound volume input, no
            # outputTex3d, no mapped _out3d) leaves the upstream 3D cursor stale; clear it right
            # before the cursor update so a following render3d() reads its own volume. Volume
            # producers (bound lane or outputTex3d) are preserved. Geometry has its own fix above.
            if (not self._legacy_1x and step.get('inlineStarter')
                    and tex3d_decl is None
                    and (node_id + "_out3d") not in self._texture_map
                    and not bound_3d):
                self._current_input_3d = None

            # 2.x inline starter that owns no particle state and produces no xyz lane still
            # replaces the upstream chain's surface: a following particle consumer must not
            # keep sampling the superseded emitter's xyz/vel/rgba state or its pipeline
            # scope. Texture entries stay registered; only the cursors are dropped.
            if (not self._legacy_1x and step.get('inlineStarter')
                    and not self._creates_particle_textures
                    and not _decl_name(effect_def.output_xyz)
                    and not self._texture_map.get(node_id + '_outXyz')
                    and _find_cooperating_group_resource(effect_def, 'global_xyz') is None):
                self._current_input_xyz = None
                self._current_input_vel = None
                self._current_input_rgba = None
                self._current_particle_pipeline_id = None
                self._particle_owner = None

            # cursor update (reference/03 §4.10, 2D)
            current_input = self._texture_map.get(node_id + "_out")
            if effect_def.output_tex is not None and current_input is None:
                internal_tex = effect_def.output_tex
                if internal_tex == "inputTex":
                    if step.get('from') is not None:
                        prev = "node_" + str(step['from']) + "_out"
                        if prev in self._texture_map:
                            self._texture_map[node_id + "_out"] = self._texture_map[prev]
                            current_input = self._texture_map[prev]
                else:
                    vtid = (self._scope_chain_tex(internal_tex, chain_scope_id)
                            if internal_tex.startswith("global_") else state_id + "_" + internal_tex)
                    self._texture_map[node_id + "_out"] = vtid
                    current_input = vtid
            if (node_id + "_out3d") in self._texture_map:
                self._current_input_3d = self._texture_map[node_id + "_out3d"]
            if (node_id + "_outXyz") in self._texture_map:
                self._current_input_xyz = self._texture_map[node_id + "_outXyz"]
            if (node_id + "_outVel") in self._texture_map:
                self._current_input_vel = self._texture_map[node_id + "_outVel"]
            if (node_id + "_outRgba") in self._texture_map:
                self._current_input_rgba = self._texture_map[node_id + "_outRgba"]
            self._current_input_xyz = self._apply_agent_passthrough(effect_def.output_xyz, node_id + "_outXyz", state_id, chain_scope_id, "inputXyz", self._current_input_xyz)
            self._current_input_vel = self._apply_agent_passthrough(effect_def.output_vel, node_id + "_outVel", state_id, chain_scope_id, "inputVel", self._current_input_vel)
            self._current_input_rgba = self._apply_agent_passthrough(effect_def.output_rgba, node_id + "_outRgba", state_id, chain_scope_id, "inputRgba", self._current_input_rgba)
            if tex3d_decl is not None and (node_id + "_out3d") not in self._texture_map:
                internal_tex = tex3d_decl
                if internal_tex == "inputTex3d":
                    if self._current_input_3d is not None:
                        self._texture_map[node_id + "_out3d"] = self._current_input_3d
                else:
                    vtid = (self._scope_chain_tex(internal_tex, chain_scope_id)
                            if internal_tex.startswith("global_") else state_id + "_" + internal_tex)
                    self._texture_map[node_id + "_out3d"] = vtid
                    self._current_input_3d = vtid
            if geo_decl is not None:
                geo_tex = geo_decl
                if geo_tex == "inputGeo":
                    if self._current_input_geo is not None:
                        self._texture_map[node_id + "_outGeo"] = self._current_input_geo
                else:
                    vgid = state_id + "_" + geo_tex
                    self._texture_map[node_id + "_outGeo"] = vgid
                    self._current_input_geo = vgid

        # final chain output (reference/03 §4.11)
        if plan.get('write') is not None and current_input is not None:
            out_name = plan['write']['name']
            self._last_written_surface = out_name
            already_written = (last_inline_write_target is not None
                               and last_inline_write_target['kind'] == "output"
                               and last_inline_write_target['name'] == out_name)
            if already_written:
                return
            target = "global_" + out_name
            if current_input != target:
                self._passes.append(self._new_blit("final_blit_" + out_name, current_input, target, None, None))
                self._ensure_blit_program()

    # --- defines (reference/03 §4.5) ------------------------------------

    def _build_defines(self, effect_def, step):
        defines = {}          # defineName -> int
        raw_values = {}
        pairs = []
        bool_defines = set()
        globals_ = effect_def.globals
        if isinstance(globals_, dict):
            for global_name in sorted(globals_.keys()):
                def_ = globals_[global_name]
                define_name = _str_of(def_, 'define')
                if define_name is None:
                    continue
                if _str_of(def_, 'type') == 'boolean':
                    bool_defines.add(define_name)
                value = _num_default(def_)
                if global_name in step['args']:
                    av = step['args'][global_name]
                    # Part-bound numeric args arrive as the validator's
                    # `{_varRef, value}` round-trip wrapper (reference/02 §6.10);
                    # reference/03 §4.5 reads `argVal.value` out of it.
                    if isinstance(av, dict) and '_varRef' in av and 'value' in av:
                        av = av['value']
                    if av is None:
                        value = None
                    elif isinstance(av, bool):
                        value = 1 if av else 0
                    elif _is_number(av):
                        value = av
                if value is not None:
                    pairs.append((define_name, value))
                    raw_values[define_name] = value
        # Suffix order follows the sorted-GLOBAL-KEY iteration above (reference/03 §4.5) — do NOT
        # re-sort by define name. The camelCase global key and its SNAKE_CASE define can sort
        # differently (refractMode<type but REFRACT_MODE>NOISE_TYPE); the reference keys off the
        # global. (hlsl re-sorts by define name — a latent bug invisible to its 12-program corpus.)
        suffix = []
        for k, v in pairs:
            # `math.isfinite` (and `float`) raise OverflowError for an int too large to
            # convert to a float (e.g. a 401-digit JSON integer). JS `Number(x)` yields
            # +/-Infinity for the same literal, so such an int must take the non-finite
            # path instead of aborting expansion. NaN keeps its own spelling, so the
            # non-finite branch must go through `_js_number_string` rather than a sign test.
            try:
                finite = math.isfinite(v)
                fv = float(v) if finite else v
            except OverflowError:
                finite = False
                fv = math.inf if v > 0 else -math.inf
            defines[k] = int(v) if finite else None
            if k in bool_defines:
                sv = "true" if v != 0.0 else "false"
            else:
                sv = _js_number_string(fv)
            suffix.append("__" + k + "_" + sv)
        return defines, raw_values, "".join(suffix)

    # --- programs (reference/03 §4.6) -----------------------------------

    def _collect_programs(self, effect_def, node_id, define_suffix, defines):
        shaders = effect_def.shaders
        if not isinstance(shaders, dict):
            return
        for prog_name in shaders:
            unique = node_id + "_" + prog_name + define_suffix
            if unique in self._programs:
                continue
            layout = None
            if isinstance(effect_def.uniform_layouts, dict):
                layout = effect_def.uniform_layouts.get(prog_name)
            if layout is None:
                layout = effect_def.uniform_layout
            ul = {}
            if isinstance(layout, dict):
                for lk, lv in layout.items():
                    if isinstance(lv, dict):
                        ul[lk] = {'slot': int(_num_or(lv, 'slot', 0)), 'components': _str_of(lv, 'components')}
            self._programs[unique] = {'uniformLayout': ul, 'defines': dict(defines)}

    # --- texture specs (reference/03 §6) --------------------------------

    def _collect_textures(self, effect_def, node_id, chain_scope_id, scoped_param_map):
        textures = effect_def.textures
        if not isinstance(textures, dict):
            return
        for tex_name, spec_json in textures.items():
            group_decl = None if self._legacy_1x else _find_cooperating_group_resource(effect_def, tex_name)
            is_particle = (_is_particle_tex(tex_name) if self._legacy_1x
                           else (group_decl is not None and group_decl['group'] == 'particles'))
            particle_scoped = is_particle and self._current_particle_pipeline_id is not None
            if tex_name.startswith("global_"):
                virtual_tex_id = self._scope_chain_tex(tex_name, chain_scope_id)
                if self._legacy_1x:
                    self._record_state(
                        tex_name,
                        virtual_tex_id,
                        bool(self._creates_particle_textures) if is_particle else self._is_private_global(tex_name),
                    )
            else:
                virtual_tex_id = self._state_id + "_" + tex_name
                self._record_state(tex_name, virtual_tex_id, True)
            spec = _parse_texture_spec(spec_json)
            has_param_ref = dimmod.dim_references_param(spec['width']) or dimmod.dim_references_param(spec['height'])
            should_scope = (particle_scoped
                            or (not particle_scoped and tex_name.startswith("global_"))
                            or (self._current_particle_pipeline_id is not None and not tex_name.startswith("global_"))
                            or has_param_ref)
            scope_suffix = self._current_particle_pipeline_id if particle_scoped else chain_scope_id
            if should_scope:
                # The sizing params of private state get per-instance (or `_id:`) scopes;
                # shared chain state keeps the legacy chain-scoped name.
                is_private_tex = not tex_name.startswith("global_") or self._is_private_global(tex_name)

                def _claim(scoped_param, inherit):
                    if particle_scoped or inherit:
                        return scoped_param
                    if self._state_key is not None and is_private_tex:
                        prefix = scoped_param[:-(len(scope_suffix) + 1)] if scoped_param.endswith("_" + scope_suffix) else scoped_param
                        return prefix + "_" + self._state_key
                    return self._claim_size_param(scoped_param, is_private_tex)

                def _dim_scope(d):
                    # Every volumeSize dimension scopes to this step's volumeSize param
                    # (`volumeSize_<stateKey>` when keyed by `_id:`, else claimed per-owner).
                    if isinstance(d, dict) and d.get('param') == 'volumeSize':
                        return chain_scope_id, None, True, self._step_volume_size_param
                    inherits_emitter_state = (
                        isinstance(d, dict)
                        and d.get('param') == 'stateSize'
                        and self._current_particle_pipeline_id is not None
                        and not self._creates_particle_textures
                        and (not tex_name.startswith("global_") if self._legacy_1x else True)
                    )
                    if inherits_emitter_state:
                        return self._current_particle_pipeline_id, None, self._legacy_1x, None
                    return scope_suffix, _claim, True, None
                spec['width'] = self._scope_dim(spec['width'], scoped_param_map, _dim_scope)
                spec['height'] = self._scope_dim(spec['height'], scoped_param_map, _dim_scope)
                for orig_param, scoped_param in scoped_param_map.items():
                    if orig_param == 'volumeSize':
                        owns_param = self._owns_volume_size
                    elif particle_scoped:
                        owns_param = bool(self._creates_particle_textures)
                    else:
                        owns_param = is_private_tex
                    self._record_state(orig_param, scoped_param, owns_param)
            self._texture_specs[virtual_tex_id] = spec

    @staticmethod
    def _scope_dim(dim, scoped_param_map, dim_scope):
        scope, claim, record, volume_size_param = dim_scope(dim)
        return dimmod.scope_dim(dim, scope, scoped_param_map, claim, record=record, volume_size_param=volume_size_param)

    def _collect_textures3d(self, effect_def, node_id, chain_scope_id):
        textures3d = effect_def.textures3d
        if not isinstance(textures3d, dict):
            return
        for tex_name, spec_json in textures3d.items():
            if tex_name.startswith("global_"):
                virtual_tex_id = self._scope_chain_tex(tex_name, chain_scope_id)
                if self._legacy_1x:
                    self._record_state(tex_name, virtual_tex_id, self._is_private_global(tex_name))
            else:
                virtual_tex_id = self._state_id + "_" + tex_name
                self._record_state(tex_name, virtual_tex_id, True)
            spec = _parse_texture_spec(spec_json)
            spec['is3D'] = True
            self._texture_specs[virtual_tex_id] = spec

    # --- globals defaults + colorMode (reference/03 §4.7) ---------------

    def _apply_global_defaults(self, effect_def, step, pipe, colormode_controlled):
        globals_ = effect_def.globals
        if not isinstance(globals_, dict):
            return
        for global_name, def_ in globals_.items():
            uniform = _str_of(def_, 'uniform')
            dflt = def_.get('default')
            if uniform is not None and dflt is not None:
                reset_own_volume = (uniform == 'volumeSize' and self._owns_volume_size)
                reset_own_state = (not self._legacy_1x and uniform == 'stateSize' and self._creates_particle_textures)
                if reset_own_volume or reset_own_state or uniform not in pipe:
                    val = _resolve_default_uniform(def_, dflt)
                    if val is not None:
                        pipe[uniform] = val
            type_ = _str_of(def_, 'type')
            colormode_uniform = _str_of(def_, 'colorModeUniform')
            if type_ == "surface" and colormode_uniform is not None:
                if global_name in self._inline_bound_inputs:
                    self._step_color_mode_uniforms[colormode_uniform] = 1
                    if not self._is_particle_forwarded_flag(global_name, colormode_uniform):
                        pipe[colormode_uniform] = 1
                    colormode_controlled.add(colormode_uniform)
                elif self._should_inherit_particle_surface(effect_def, step, global_name):
                    if global_name == 'heightTex' and colormode_uniform == 'fieldActive':
                        self._step_color_mode_uniforms['fieldActive'] = self._current_particle_field_active
                    elif global_name == 'diffuseTex' and colormode_uniform == 'diffuseActive':
                        self._step_color_mode_uniforms['diffuseActive'] = self._current_particle_diffuse_active
                elif global_name not in step['args']:
                    is_none = isinstance(dflt, str) and dflt == "none"
                    active_val = 0 if is_none else 1
                    self._step_color_mode_uniforms[colormode_uniform] = active_val
                    if not self._is_particle_forwarded_flag(global_name, colormode_uniform):
                        pipe[colormode_uniform] = active_val

    # --- args two passes (reference/03 §4.8) ----------------------------

    def _args_first_pass(self, effect_def, step, pipe, colormode_controlled):
        for arg_name, arg in step['args'].items():
            if self._should_inherit_particle_surface(effect_def, step, arg_name):
                colormode_uniform = self._global_colormode_uniform(effect_def, arg_name)
                if colormode_uniform is not None:
                    colormode_controlled.add(colormode_uniform)
                continue
            is_surface_val = (_is_surface(arg) and _is_colormode_surface_kind(arg['kind'])) or (
                isinstance(arg, str) and isinstance(effect_def.globals, dict)
                and isinstance(effect_def.globals.get(arg_name), dict)
                and effect_def.globals[arg_name].get('type') == 'surface'
            )
            if is_surface_val:
                colormode_uniform = self._global_colormode_uniform(effect_def, arg_name)
                if colormode_uniform is not None:
                    # Surfaces arrive both named ({kind:'output',name:'o0'},
                    # {kind:'pipeline',name:'inputTex'}) and unnamed ({kind:'temp',index:N} for an
                    # inline `remap(zone0Tex: noise())` texture chain, validator
                    # _resolve_surface_arg). Only a named 'none' surface is inactive; an unnamed
                    # temp/index surface is a real producer, so read 'name' defensively.
                    is_none = (arg_name not in self._inline_bound_inputs) and (
                        arg == "none" or (_is_surface(arg) and arg.get('name') == "none")
                    )
                    active_val = 0 if is_none else 1
                    self._step_color_mode_uniforms[colormode_uniform] = active_val
                    if not self._is_particle_forwarded_flag(arg_name, colormode_uniform):
                        pipe[colormode_uniform] = active_val
                    colormode_controlled.add(colormode_uniform)

    def _args_second_pass(self, effect_def, step, pipe, colormode_controlled):
        for arg_name, arg in step['args'].items():
            if _is_surface(arg) and _is_colormode_surface_kind(arg['kind']):
                continue
            if arg_name in ("_skip", "_id", "_seed"):
                continue
            uniform_name = self._global_uniform_name(effect_def, arg_name) or arg_name
            if uniform_name in colormode_controlled:
                continue
            if uniform_name == "volumeSize" and self._inherits_upstream_volume_size:
                continue
            if uniform_name == "stateSize" and self._inherits_upstream_state_size:
                continue
            v = _arg_to_uniform(arg)
            if v is not None or arg is None:
                pipe[uniform_name] = v

    # --- per-pass expansion (reference/03 §4.9) -------------------------

    def _expand_passes(self, effect_def, step, node_id, define_suffix, defines, plan, pipe,
                       scoped_param_map, step_pos, current_input, chain_scope_id):
        pass_defs = effect_def.passes
        if not isinstance(pass_defs, list):
            return

        define_keys = set()
        null_defines = {}
        globals_ = effect_def.globals
        if isinstance(globals_, dict):
            for gk, gv in globals_.items():
                if _str_of(gv, 'define') is None:
                    continue
                define_keys.add(gk)
                if gk in step['args'] and step['args'][gk] is None:
                    # The reference normalizer promotes a null define uniform to zero,
                    # while the program's defines and suffix omit it.
                    null_defines[_str_of(gv, 'define')] = 0
                un = _str_of(gv, 'uniform')
                if un is not None:
                    define_keys.add(un)

        # A conditional selector (reference/03: reference 0ed489ec) is any uniform referenced by
        # a pass's `conditions.runIf`/`skipIf` — collected across ALL of this effect's passes so
        # every pass gets a consistent uniformSpecs entry regardless of which pass declared the
        # condition (mirrors expander.js's per-effect `conditionalUniforms` Set).
        conditional_uniforms = set()
        for cond_pass_def in pass_defs:
            conditions = cond_pass_def.get('conditions')
            if not isinstance(conditions, dict):
                continue
            for cond in list(conditions.get('runIf') or []) + list(conditions.get('skipIf') or []):
                if isinstance(cond, dict) and 'uniform' in cond:
                    conditional_uniforms.add(cond['uniform'])

        for i, pass_def in enumerate(pass_defs):
            program_name = node_id + "_" + _str_of(pass_def, 'program') + define_suffix
            pass_defines = pass_def.get('defines')
            if isinstance(pass_defines, dict) and pass_defines:
                # Conditional passes (pointsRender/pointsBillboardRender's per-viewMode deposit
                # clones, reference 0ed489ec) select precompiled variants without freezing an
                # animated selector into a global define. Reference expander.js bakes this ONLY
                # into the program-name suffix — NOT into pass.defines, which stays effect-level
                # (graph-parity-verified against export-graph.mjs). A consumer that needs the
                # actual per-clone define value (e.g. td_backend's shader-compile injection)
                # recovers it from the `__KEY_val` suffix, same as the program-name lookup itself.
                pass_suffix = "".join(
                    "__" + str(k) + "_" + str(pass_defines[k])
                    for k in sorted(pass_defines.keys())
                )
                program_name += pass_suffix
            p = {
                'id': node_id + "_pass_" + str(i),
                'passType': 'effect',
                'program': program_name,
                'progName': _str_of(pass_def, 'program'),
                'drawMode': _str_of(pass_def, 'drawMode'),
                'countUniform': _str_of(pass_def, 'countUniform'),
                'effectKey': step['op'],
                'func': effect_def.func or step['op'],
                'namespace': effect_def.namespace,
                'nodeId': node_id,
                'stepIndex': step['temp'],
                'loopGroupId': self._active_loop_group_id,
                'loopIterations': self._active_loop_iterations if self._active_loop_group_id != 0 else 0,
                'inheritsVolumeSize': False,
                'inheritsStateSize': False,
                'drawBuffers': None,
                'count': None,
                'countMode': None,
                'blend': None,
                'repeat': None,
                'clear': None,
                'defines': {**defines, **null_defines},
                'conditions': pass_def.get('conditions'),
                'uniforms': {},
                'uniformSpecs': {},
                'inputs': {},
                'outputs': {},
                'scopedParams': None,
            }
            if self._state_key is not None:
                p['stateId'] = self._state_key
            if self._inherits_upstream_volume_size:
                p['inheritsVolumeSize'] = True
            if self._inherits_upstream_state_size:
                p['inheritsStateSize'] = True
            db = pass_def.get('drawBuffers')
            if _is_number(db):
                p['drawBuffers'] = int(db)
            count_val = pass_def.get('count')
            if _is_number(count_val):
                p['count'] = int(count_val)
            elif isinstance(count_val, str):
                p['countMode'] = count_val
            # Preserve the RAW blend value (reference expander.js: `blend: passDef.blend`).
            # `True` (additive ONE/ONE), an explicit factor pair like ['ONE','ONE_MINUS_SRC_ALPHA']
            # (pointsBillboardRender deposit_alpha), or None when the pass declares no blend field.
            # Coercing the array to a bool here dropped it from the graph and broke graph parity.
            p['blend'] = pass_def.get('blend')
            if 'clear' in pass_def and pass_def['clear'] is not None:
                p['clear'] = pass_def['clear']
            repeat = pass_def.get('repeat')
            if _is_number(repeat):
                p['repeat'] = int(repeat)
            elif isinstance(repeat, str):
                p['repeat'] = repeat

            if (_str_of(pass_def, 'entryPoint') is not None or 'workgroups' in pass_def
                    or 'storageBuffers' in pass_def or 'storageTextures' in pass_def):
                raise UnsupportedDsl("compute/MRT pass fields (entryPoint/workgroups/storage*) are not "
                                     "implemented in the first-cut Expander (reference/03 §2.1).")

            # pass.uniforms = pipeline + per-step colorMode overrides minus this effect's define-globals
            for uk, uv in pipe.items():
                if uk not in define_keys:
                    p['uniforms'][uk] = uv
            for uk, uv in self._step_color_mode_uniforms.items():
                if uk not in define_keys:
                    p['uniforms'][uk] = uv

            # defaults fill (step 5)
            if isinstance(globals_, dict):
                for _gk, def_ in globals_.items():
                    uniform = _str_of(def_, 'uniform')
                    dflt = def_.get('default')
                    if (uniform is not None and dflt is not None
                            and uniform not in p['uniforms'] and uniform not in define_keys):
                        val = _resolve_default_uniform(def_, dflt)
                        if val is not None:
                            p['uniforms'][uniform] = val
                            pipe[uniform] = val

            # uniformSpecs (step 6)
            if isinstance(globals_, dict):
                for gk, def_ in globals_.items():
                    uniform = _str_of(def_, 'uniform') or gk
                    type_ = _str_of(def_, 'type')
                    has_choices = isinstance(def_.get('choices'), dict)
                    if (type_ == "float" or type_ == "int") and not has_choices:
                        p['uniformSpecs'][uniform] = {
                            'type': type_,
                            'min': _num_or(def_, 'min', 0),
                            'max': _num_or(def_, 'max', 100),
                        }
                    elif type_ == "int" and has_choices:
                        is_conditional = uniform in conditional_uniforms
                        if not self._legacy_1x or is_conditional:
                            # Integer selectors resolve to whole numbers in every shader pass
                            # and in CPU-side pass selection. Under 1.x editions, only selectors
                            # read by pass conditions carry a uniformSpec, matching expander.js.
                            spec = {'type': 'int'}
                            if is_conditional:
                                spec['legacyRound'] = True
                            min_v, max_v = def_.get('min'), def_.get('max')
                            if _is_number(min_v) and _is_number(max_v):
                                spec['min'] = min_v
                                spec['max'] = max_v
                            p['uniformSpecs'][uniform] = spec
                    elif type_ == 'vec3':
                        bounds = {}
                        for bound in ('min', 'max'):
                            value = def_.get(bound)
                            vector = value if isinstance(value, list) else [value] * 3
                            if len(vector) == 3 and all(_is_number(v) and math.isfinite(v) for v in vector):
                                bounds[bound] = list(vector)
                        if len(bounds) == 2:
                            p['uniformSpecs'][uniform] = {'type': 'vec3', **bounds}

            # args -> uniforms (step 7)
            for arg_name, arg in step['args'].items():
                if _is_surface(arg) and _is_colormode_surface_kind(arg['kind']):
                    continue
                if arg_name in ("_skip", "_id", "_seed"):
                    continue
                uniform_name = self._global_uniform_name(effect_def, arg_name) or arg_name
                if self._is_colormode_controlled(effect_def, uniform_name):
                    continue
                if arg_name in define_keys or uniform_name in define_keys:
                    continue
                if uniform_name == "volumeSize" and self._inherits_upstream_volume_size:
                    continue
                if uniform_name == "stateSize" and self._inherits_upstream_state_size:
                    continue
                v = _arg_to_uniform(arg)
                if v is not None or arg is None:
                    p['uniforms'][uniform_name] = v
                    pipe[uniform_name] = v

            # pass-level uniform wiring (step 8)
            pass_uniforms = pass_def.get('uniforms')
            if isinstance(pass_uniforms, dict):
                for uniform_name, ref_val in pass_uniforms.items():
                    # A literal number (e.g. depthMerge's per-clone `runLength`, deposit's
                    # `blurLayer`) specializes a draw that shares a program, without exposing
                    # internal pass selection as a DSL arg — reference 0ed489ec.
                    if _is_number(ref_val):
                        p['uniforms'][uniform_name] = ref_val
                        continue
                    global_ref = ref_val if isinstance(ref_val, str) else None
                    if global_ref is not None and global_ref != uniform_name and isinstance(globals_, dict):
                        gdef_alias = globals_.get(global_ref)
                        if isinstance(gdef_alias, dict) and gdef_alias.get('type') == 'int':
                            existing_spec = p['uniformSpecs'].get(_str_of(gdef_alias, 'uniform') or global_ref)
                            if existing_spec is not None and uniform_name not in p['uniformSpecs']:
                                p['uniformSpecs'][uniform_name] = existing_spec
                    if uniform_name in pipe:
                        p['uniforms'][uniform_name] = pipe[uniform_name]
                    elif global_ref is not None and global_ref in pipe:
                        p['uniforms'][uniform_name] = pipe[global_ref]
                    elif global_ref is not None and isinstance(globals_, dict):
                        gdef = globals_.get(global_ref)
                        if gdef is not None:
                            gd = gdef.get('default')
                            if gd is not None:
                                val = _resolve_default_uniform(gdef, gd)
                                if val is not None:
                                    p['uniforms'][uniform_name] = val

            # palette expansion (step 9)
            self._expand_palettes(effect_def, p, pipe)

            # inputs / outputs
            self._map_inputs(effect_def, pass_def, step, node_id, plan, current_input, p, chain_scope_id)
            self._map_outputs(pass_def, step, node_id, plan, i, len(pass_defs), step_pos, p, chain_scope_id)

            # scoped-param propagation (step 12)
            for sp_key, sp_val in scoped_param_map.items():
                if sp_key in p['uniforms']:
                    p['uniforms'][sp_val] = p['uniforms'][sp_key]
                    pipe[sp_val] = p['uniforms'][sp_key]
            if scoped_param_map:
                p['scopedParams'] = dict(scoped_param_map)

            self._passes.append(p)

    # --- inputs / outputs (reference/03 §5) -----------------------------

    def _map_inputs(self, effect_def, pass_def, step, node_id, plan, current_input, p, chain_scope_id):
        inputs = pass_def.get('inputs')
        if not isinstance(inputs, dict):
            return
        cur = current_input
        for uniform_name, tex_val in inputs.items():
            tex_ref = tex_val if isinstance(tex_val, str) else None
            if tex_ref is None:
                continue
            is_pipeline_input = tex_ref == "inputTex" or (tex_ref.startswith("o") and _int_prefix_ok(tex_ref))
            if is_pipeline_input:
                p['inputs'][uniform_name] = cur if cur is not None else tex_ref
            elif tex_ref == "inputXyz":
                p['inputs'][uniform_name] = self._current_input_xyz if self._current_input_xyz is not None else tex_ref
            elif tex_ref == "inputVel":
                p['inputs'][uniform_name] = self._current_input_vel if self._current_input_vel is not None else tex_ref
            elif tex_ref == "inputRgba":
                p['inputs'][uniform_name] = self._current_input_rgba if self._current_input_rgba is not None else tex_ref
            elif tex_ref == "inputTex3d":
                p['inputs'][uniform_name] = self._current_input_3d if self._current_input_3d is not None else tex_ref
            elif tex_ref == "inputGeo":
                p['inputs'][uniform_name] = self._current_input_geo if self._current_input_geo is not None else tex_ref
            elif tex_ref == "noise":
                p['inputs'][uniform_name] = "global_noise"
            elif tex_ref == "midiNoteGrid":
                p['inputs'][uniform_name] = "midiNoteGrid"
            elif tex_ref == "feedback" or tex_ref == "selfTex":
                if plan.get('write') is not None:
                    out_name = plan['write']['name']
                    prefix = "feedback" if plan['write']['kind'] == "feedback" else "global"
                    p['inputs'][uniform_name] = prefix + "_" + out_name
                else:
                    p['inputs'][uniform_name] = cur if cur is not None else "global_inputTex"
            elif effect_def.external_texture is not None and tex_ref == effect_def.external_texture:
                ext_tex_id = (
                    (self._state_key + "_" + tex_ref) if self._state_key is not None
                    else (tex_ref + "_step_" + str(step['temp']))
                )
                self._record_state(tex_ref, ext_tex_id, True)
                p['inputs'][uniform_name] = ext_tex_id
            elif tex_ref in self._inline_bound_inputs:
                p['inputs'][uniform_name] = self._inline_bound_inputs[tex_ref]
            elif (self._should_inherit_particle_surface(effect_def, step, tex_ref)
                  and ((tex_ref == 'heightTex' and self._current_particle_height_tex is not None)
                       or (tex_ref == 'diffuseTex' and self._current_particle_diffuse_tex is not None))):
                p['inputs'][uniform_name] = (self._current_particle_height_tex
                                             if tex_ref == 'heightTex'
                                             else self._current_particle_diffuse_tex)
            elif tex_ref in step['args']:
                arg = step['args'][tex_ref]
                if arg is None:
                    continue
                if _is_surface(arg):
                    if arg['kind'] == "temp":
                        key = "node_" + str(arg['index']) + "_out"
                        p['inputs'][uniform_name] = self._texture_map.get(key)
                    elif arg['kind'] == "pipeline" and arg['name'] in ("inputTex", "inputColor"):
                        # A surface global whose default isn't a resolvable surface literal (e.g.
                        # heightMap: {type:'surface', default:'inputTex'} on filter/lighting and
                        # filter/parallax) synthesizes {kind:'pipeline', name:'inputTex'} when the
                        # DSL call omits it (validator._resolve_surface_arg). Self-sample the
                        # chain's current texture, same as the unspecified-arg default path below
                        # (reference commit ad984822 expander.js: `currentInput || arg.name`).
                        p['inputs'][uniform_name] = cur if cur is not None else arg['name']
                    else:
                        p['inputs'][uniform_name] = "none" if arg['name'] == "none" else "global_" + arg['name']
                elif isinstance(arg, str):
                    p['inputs'][uniform_name] = _resolve_global_surface_ref(arg)
            elif isinstance(effect_def.globals, dict) and _global_has_default(effect_def, tex_ref) is not None:
                default_val = _global_has_default(effect_def, tex_ref)
                if default_val == "none":
                    p['inputs'][uniform_name] = "none"
                elif default_val == "inputTex" or default_val == "inputColor":
                    p['inputs'][uniform_name] = cur if cur is not None else default_val
                elif _SURFACE_REF_PATTERN.match(default_val):
                    p['inputs'][uniform_name] = "global_" + default_val
                elif default_val.startswith("global_"):
                    p['inputs'][uniform_name] = self._scope_chain_tex(default_val, chain_scope_id)
                else:
                    p['inputs'][uniform_name] = default_val
            elif tex_ref.startswith("global_"):
                p['inputs'][uniform_name] = self._scope_chain_tex(tex_ref, chain_scope_id)
            elif tex_ref == "outputTex":
                p['inputs'][uniform_name] = node_id + "_out"
            else:
                p['inputs'][uniform_name] = self._state_id + "_" + tex_ref

    def _map_outputs(self, pass_def, step, node_id, plan, i, pass_count, step_pos, p, chain_scope_id):
        outputs = pass_def.get('outputs')
        if not isinstance(outputs, dict):
            return
        for attachment, tex_val in outputs.items():
            tex_ref = tex_val if isinstance(tex_val, str) else None
            if tex_ref is None:
                continue
            if tex_ref == "outputTex":
                is_last_step = step_pos == len(plan['chain']) - 1
                is_last_pass = i == pass_count - 1
                if is_last_step and is_last_pass and plan.get('write') is not None:
                    out_name = plan['write']['name']
                    prefix = "feedback" if plan['write']['kind'] == "feedback" else "global"
                    virtual_tex = prefix + "_" + out_name
                    self._last_written_surface = out_name
                else:
                    virtual_tex = node_id + "_out"
                self._texture_map[virtual_tex] = virtual_tex
                self._texture_map[node_id + "_out"] = virtual_tex
            elif tex_ref == "outputXyz":
                virtual_tex = node_id + "_outXyz"
                self._texture_map[node_id + "_outXyz"] = virtual_tex
            elif tex_ref == "outputVel":
                virtual_tex = node_id + "_outVel"
                self._texture_map[node_id + "_outVel"] = virtual_tex
            elif tex_ref == "outputRgba":
                virtual_tex = node_id + "_outRgba"
                self._texture_map[node_id + "_outRgba"] = virtual_tex
            elif tex_ref == "inputXyz":
                virtual_tex = self._current_input_xyz if self._current_input_xyz is not None else (node_id + "_inputXyz")
            elif tex_ref == "inputVel":
                virtual_tex = self._current_input_vel if self._current_input_vel is not None else (node_id + "_inputVel")
            elif tex_ref == "inputRgba":
                virtual_tex = self._current_input_rgba if self._current_input_rgba is not None else (node_id + "_inputRgba")
            elif tex_ref == "outputTex3d":
                virtual_tex = node_id + "_out3d"
                self._texture_map[node_id + "_out3d"] = virtual_tex
            elif tex_ref == "inputTex3d":
                virtual_tex = self._current_input_3d if self._current_input_3d is not None else (node_id + "_inputTex3d")
            elif tex_ref == "inputGeo":
                virtual_tex = self._current_input_geo if self._current_input_geo is not None else (node_id + "_inputGeo")
            elif tex_ref.startswith("global_"):
                virtual_tex = self._scope_chain_tex(tex_ref, chain_scope_id)
            elif tex_ref.startswith("feedback_"):
                virtual_tex = tex_ref
            else:
                virtual_tex = self._state_id + "_" + tex_ref
            p['outputs'][attachment] = virtual_tex

    # --- palette expansion (reference/03 §4.9 step 9 / §7) --------------

    def _expand_palettes(self, effect_def, p, pipe):
        globals_ = effect_def.globals
        if not isinstance(globals_, dict):
            return
        for gk, def_ in globals_.items():
            if _str_of(def_, 'type') != "palette":
                continue
            uniform_name = _str_of(def_, 'uniform') or gk
            if uniform_name not in p['uniforms']:
                continue
            uv = p['uniforms'][uniform_name]
            if not _is_number(uv):
                continue
            vecs = palette_expansion.expand_vectors(uv)
            if vecs is None:
                continue
            for vk, vv in vecs:
                if vk in p['uniforms']:
                    p['uniforms'][vk] = list(vv)
                    pipe[vk] = list(vv)
            mode = palette_expansion.expand_mode(uv)
            if mode is not None and "paletteMode" in p['uniforms']:
                p['uniforms']["paletteMode"] = mode
                pipe["paletteMode"] = mode

    # --- helpers --------------------------------------------------------

    def _new_blit(self, id_, src, dst, node_id, step_index):
        return {
            'id': id_,
            'passType': 'blit',
            'program': 'blit',
            'progName': 'blit',
            'func': 'blit',
            'namespace': None,
            'nodeId': node_id,
            'effectKey': None,
            'stepIndex': step_index,
            'loopGroupId': self._active_loop_group_id,
            'loopIterations': self._active_loop_iterations if self._active_loop_group_id != 0 else 0,
            'inheritsVolumeSize': False,
            'drawMode': None,
            'countUniform': None,
            'drawBuffers': None,
            'count': None,
            'countMode': None,
            'blend': None,
            'repeat': None,
            'defines': {},
            'uniforms': {},
            'uniformSpecs': {},
            'inputs': {'src': src},
            'outputs': {'color': dst},
            'scopedParams': None,
        }

    def _ensure_blit_program(self):
        if self._blit_registered:
            return
        if 'blit' not in self._programs:
            self._programs['blit'] = {'uniformLayout': {}, 'defines': {}}
        self._blit_registered = True

    @staticmethod
    def _global_uniform_name(effect_def, arg_name):
        g = effect_def.globals.get(arg_name) if isinstance(effect_def.globals, dict) else None
        return _str_of(g, 'uniform') if g is not None else None

    @staticmethod
    def _global_colormode_uniform(effect_def, arg_name):
        g = effect_def.globals.get(arg_name) if isinstance(effect_def.globals, dict) else None
        return _str_of(g, 'colorModeUniform') if g is not None else None

    @staticmethod
    def _is_colormode_controlled(effect_def, uniform_name):
        if not isinstance(effect_def.globals, dict):
            return False
        for gv in effect_def.globals.values():
            if _str_of(gv, 'colorModeUniform') == uniform_name:
                return True
        return False

    def _resolve_surface_arg(self, arg, current_input):
        if arg is None:
            return None
        if _is_surface(arg):
            kind = arg.get('kind')
            name = arg.get('name')
            if kind == 'temp':
                return self._texture_map.get("node_" + str(arg['index']) + "_out")
            if kind == 'pipeline' and name in ('inputTex', 'inputColor'):
                return current_input if current_input is not None else name
            if kind in ('output', 'source', 'vol', 'geo', 'xyz', 'vel', 'rgba'):
                return None if name == 'none' else ("global_" + name)
            return None
        if isinstance(arg, str):
            return None if arg == 'none' else _resolve_global_surface_ref(arg)
        return None

    def _is_particle_forwarded_flag(self, global_name, uniform_name):
        return bool(self._current_particle_pipeline_id) and (
            (global_name == 'heightTex' and uniform_name == 'fieldActive')
            or (global_name == 'diffuseTex' and uniform_name == 'diffuseActive')
        )

    def _is_explicit_surface_arg(self, effect_def, step, param_name):
        if param_name in self._inline_bound_inputs:
            return True
        if param_name not in step['args']:
            return False
        raw_kw = step.get('rawKwargs')
        if isinstance(raw_kw, dict):
            if param_name in raw_kw:
                return True
            aliases = (effect_def.raw or {}).get('paramAliases') if effect_def is not None else None
            if isinstance(aliases, dict):
                for alias_name, target_name in aliases.items():
                    if target_name == param_name and alias_name in raw_kw:
                        return True
        global_def = effect_def.globals.get(param_name) if isinstance(effect_def.globals, dict) else None
        arg = step['args'][param_name]
        def_val = global_def.get('default') if isinstance(global_def, dict) else None
        if def_val == 'none':
            return not (arg == 'none' or (_is_surface(arg) and arg.get('name') == 'none'))
        if def_val in ('inputTex', 'inputColor'):
            return not (arg == def_val or (_is_surface(arg) and arg.get('kind') == 'pipeline' and arg.get('name') == def_val))
        return True

    def _should_inherit_particle_surface(self, effect_def, step, param_name):
        return (
            bool(self._current_particle_pipeline_id)
            and not self._creates_particle_textures
            and param_name in ('heightTex', 'diffuseTex')
            and isinstance(effect_def.globals, dict)
            and isinstance(effect_def.globals.get(param_name), dict)
            and effect_def.globals[param_name].get('type') == 'surface'
            and not self._is_explicit_surface_arg(effect_def, step, param_name)
        )

    def _collect_chain_cooperating_groups(self, chain, chain_scope_id):
        groups = {}
        for step in chain:
            if step.get('builtin', False) or step['args'].get('_skip') is True:
                continue
            eff = self._reg.get_effect(step['op'])
            if eff is None:
                continue
            identity = _element_identity(step)
            state_key = element_state_key(identity, step['op']) if identity is not None else None
            entries = _cooperating_groups_for_effect(eff) or []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                grp = entry.get('group')
                if not grp or grp == 'particles':
                    continue
                is_owner = entry.get('role') in _GROUP_OWNER_ROLES
                existing = groups.get(grp)
                if existing is None:
                    groups[grp] = {
                        'group': grp,
                        'scopeId': state_key if (is_owner and state_key) else chain_scope_id,
                        'ownerStep': step['temp'] if is_owner else None,
                        'ownerOp': step['op'] if is_owner else None,
                        'ownerIdentity': identity if is_owner else None,
                        'ownerKey': state_key if is_owner else None,
                    }
                elif is_owner and existing['ownerStep'] is None:
                    if state_key:
                        existing['scopeId'] = state_key
                    existing.update(ownerStep=step['temp'], ownerOp=step['op'],
                                    ownerIdentity=identity, ownerKey=state_key)
        return groups

    def _private_global_scope(self, tex_name, chain_scope_id):
        if self._state_key is not None:
            return self._state_key
        if tex_name in self._node_private_scopes:
            return self._node_private_scopes[tex_name]
        claimant = self._seen_private_globals.get(tex_name)
        if claimant is None or claimant == self._current_node_id:
            self._seen_private_globals[tex_name] = self._current_node_id
            scope = chain_scope_id
        else:
            scope = chain_scope_id + "_" + self._current_node_id
        self._node_private_scopes[tex_name] = scope
        return scope

    def _scope_particle_tex(self, name):
        if self._current_particle_pipeline_id is not None and _is_particle_tex(name):
            return name + "_" + self._current_particle_pipeline_id
        return name

    def _scope_chain_tex(self, tex_name, chain_scope_id):
        if self._legacy_1x:
            if _is_particle_tex(tex_name):
                return self._scope_particle_tex(tex_name)
            if tex_name.startswith("global_"):
                return tex_name + "_" + self._global_scope(tex_name, chain_scope_id)
            return tex_name
        if not tex_name.startswith("global_"):
            return tex_name
        group_decl = _find_cooperating_group_resource(self._current_effect_def, tex_name)
        if group_decl is not None:
            if group_decl['group'] == 'particles':
                scope = self._current_particle_pipeline_id or self._private_global_scope(tex_name, chain_scope_id)
                virtual_tex_id = tex_name + "_" + scope
                is_owner = (group_decl.get('role') == 'owner'
                            or bool(self._creates_particle_textures)
                            or not self._current_particle_pipeline_id)
                self._record_state(tex_name, virtual_tex_id, is_owner)
                if not is_owner and self._particle_owner:
                    self._record_shared(tex_name, virtual_tex_id, group_decl, self._particle_owner)
                return virtual_tex_id
            group_info = self._chain_cooperating_groups.get(group_decl['group'])
            scope = group_info['scopeId'] if group_info is not None else chain_scope_id
            virtual_tex_id = tex_name + "_" + scope
            is_owner = group_decl.get('role') in _GROUP_OWNER_ROLES
            self._record_state(tex_name, virtual_tex_id, is_owner)
            if not is_owner:
                self._record_shared(tex_name, virtual_tex_id, group_decl, group_info or {})
            return virtual_tex_id
        virtual_tex_id = tex_name + "_" + self._private_global_scope(tex_name, chain_scope_id)
        self._record_state(tex_name, virtual_tex_id, True)
        return virtual_tex_id

    def _collect_global_texture_users(self, chain):
        """Find globals deliberately shared by different effects in a chain
        (reference cf95f49c expander.js collectGlobalTextureUsers)."""
        users = {}
        seen = set()
        for step in chain:
            if step.get('builtin', False):
                continue
            if step['args'].get('_skip') is True:
                continue
            eff = self._reg.get_effect(step['op'])
            if eff is None or id(eff) in seen:
                continue
            seen.add(id(eff))
            refs = []
            if isinstance(eff.textures, dict):
                refs.extend(eff.textures.keys())
            if isinstance(eff.textures3d, dict):
                refs.extend(eff.textures3d.keys())
            if isinstance(eff.globals, dict):
                for spec in eff.globals.values():
                    dflt = spec.get('default') if isinstance(spec, dict) else None
                    if dflt is not None:
                        refs.append(dflt)
            for attr in ('output_tex', 'output_tex3d', 'output_geo',
                         'output_xyz', 'output_vel', 'output_rgba'):
                value = getattr(eff, attr, None)
                if value is not None:
                    refs.append(value)
            if isinstance(eff.passes, list):
                for pass_def in eff.passes:
                    for key in ('inputs', 'outputs'):
                        mapping = pass_def.get(key)
                        if isinstance(mapping, dict):
                            refs.extend(mapping.values())
            for ref in refs:
                if not isinstance(ref, str) or not ref.startswith('global_'):
                    continue
                users.setdefault(ref, set()).add(id(eff))
        return users

    def _is_private_global(self, tex_name):
        """A global texture this effect owns and does not share via cooperatingGroups (or 1.x users)."""
        if self._legacy_1x:
            if tex_name not in self._owned_textures:
                return False
            users = self._global_texture_users.get(tex_name)
            return users is not None and len(users) == 1
        return _find_cooperating_group_resource(self._current_effect_def, tex_name) is None

    def _global_scope(self, tex_name, chain_scope_id):
        if self._is_private_global(tex_name):
            return self._instance_scope_id
        return chain_scope_id

    def _claim_size_param(self, scoped_param, is_private):
        """The first node to size private state from a param keeps the legacy
        chain-scoped name; any other node, of the same or another effect, gets its own."""
        owner = self._size_param_owners.get(scoped_param)
        if owner is None:
            self._size_param_owners[scoped_param] = self._current_node_id
        if is_private and owner is not None and owner != self._current_node_id:
            return scoped_param + "_" + self._current_node_id
        return scoped_param

    def _apply_agent_passthrough(self, decl, out_key, node_id, chain_scope_id, reuse_keyword, cursor):
        # A blank or 'none' declaration names no resource, exactly like the outputGeo
        # path above (reference/03 §4.10): it must not mint a `node_x_` lane id.
        decl = _decl_name(decl)
        if decl is None or out_key in self._texture_map:
            return cursor
        if decl == reuse_keyword:
            vtid = cursor
        elif decl.startswith("global_"):
            vtid = self._scope_chain_tex(decl, chain_scope_id)
        else:
            vtid = node_id + "_" + decl
        if vtid is None:
            return cursor
        self._texture_map[out_key] = vtid
        return vtid


def _int_prefix_ok(tex_ref):
    if len(tex_ref) < 2:
        return False
    c = tex_ref[1]
    return '0' <= c <= '9'


def _global_has_default(effect_def, name):
    """Returns the string default of a global, or None (reference GlobalHasDefault)."""
    if not isinstance(effect_def.globals, dict):
        return None
    g = effect_def.globals.get(name)
    if g is None:
        return None
    d = g.get('default')
    if d is None:
        return None
    return d if isinstance(d, str) else None
