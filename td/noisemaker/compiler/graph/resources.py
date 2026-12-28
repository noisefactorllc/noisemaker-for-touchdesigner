"""resources.py — liveness analysis + linear-scan texture pooling. 1:1 port of hlsl
Compiler/Lang/Resources.cs (shaders/src/runtime/resources.js, reference/04 §1).

allocate_resources(passes) maps virtual pooled texIds -> physical slots "phys_N", the producer
of RenderGraph.allocations. PARITY-CRITICAL (reference/04 §1.3): output allocation (insertion
order of pass.outputs values) happens BEFORE input release (pass.inputs values) within a pass;
the free-slot search picks the FIRST freeList entry with availableAfter < i; only 'global_' ids
are excluded (infinite-lived). Fully deterministic, no float math.

One deliberate divergence from reference/04 §1.2: a slot is reused only when it was also
released before the allocating texture's first touch (lifetime start). reference/04 §1.2 compares
against the current pass alone, so a texture first read before it is first written (a feedback
history surface such as `node_1__selfTex`) can be handed a slot still holding another texture's
same-frame output; `parity/test_feedback_surface_isolation.py` pins the no-alias invariant. On a
graph with no read-before-write texture the extra test is always true, so those allocation maps
are unchanged.
"""


import re


def _textures(pass_, *fields):
    for field in fields:
        for texture in (pass_.get(field) or {}).values():
            if isinstance(texture, str) and texture:
                yield texture


def _outputs(pass_):
    return _textures(pass_, 'outputs', 'storageTextures')


def _input_aliases(passes):
    written = {output for pass_ in passes for output in _outputs(pass_)}
    aliases = {}
    for index, pass_ in enumerate(passes):
        node = pass_.get('nodeId')
        own = pass_.get('stateId') or node
        if not node:
            continue
        for texture in _textures(pass_, 'inputs'):
            if texture in aliases or texture in written:
                continue
            if texture not in (own + '_inputTex', own + '_inputColor'):
                continue
            # A private color input aliases the closest earlier node output.
            for previous in range(index - 1, -1, -1):
                upstream = next((t for t in _outputs(passes[previous])
                                 if t != node + '_out' and re.fullmatch(r'node_[0-9]+_out', t)), None)
                if upstream:
                    aliases[texture] = upstream
                    break
    return aliases


def _analyze_liveness(passes, aliases):
    lifetime = {}  # texId -> [start, end]

    def touch(tex_id, index):
        if not tex_id:
            return
        if tex_id.startswith('global_'):
            return
        l = lifetime.get(tex_id)
        if l is None:
            lifetime[tex_id] = [index, index]
        else:
            if index < l[0]:
                l[0] = index
            if index > l[1]:
                l[1] = index

    for index, pass_ in enumerate(passes):
        for tex in _textures(pass_, 'inputs'):
            touch(aliases.get(tex, tex), index)
        for tex in _outputs(pass_):
            touch(tex, index)
    return lifetime


def allocate_resources(passes):
    aliases = _input_aliases(passes)
    lifetime = _analyze_liveness(passes, aliases)
    allocations = {}            # texId -> "phys_N" (insertion-ordered)
    free_list = []              # list of [phys_id, available_after]
    physical_count = 0

    for i, pass_ in enumerate(passes):
        # 1. allocate outputs (definitions)
        outputs = list(_outputs(pass_))
        for tex_id in outputs:
            if tex_id.startswith('global_'):
                continue
            if tex_id in allocations:
                continue
            # A texture read before it is first written (cross-frame feedback history) is live
            # from lifetime start, so a slot released after that start is still occupied then.
            free_idx = -1
            for k in range(len(free_list)):
                if free_list[k][1] < i and free_list[k][1] < lifetime[tex_id][0]:
                    free_idx = k
                    break
            if free_idx != -1:
                phys_id = free_list.pop(free_idx)[0]
                allocations[tex_id] = phys_id
            else:
                allocations[tex_id] = 'phys_%d' % physical_count
                physical_count += 1

        # Release every last use once, including outputs with no subsequent reader.
        touched = dict.fromkeys(aliases.get(t, t) for t in _textures(pass_, 'inputs'))
        touched.update(dict.fromkeys(outputs))
        for tex_id in touched:
            if tex_id in allocations and lifetime[tex_id][1] == i:
                free_list.append([allocations[tex_id], i])
    return allocations
