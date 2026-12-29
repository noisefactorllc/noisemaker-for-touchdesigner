"""resources.py — liveness analysis + linear-scan texture pooling. 1:1 port of hlsl
Compiler/Lang/Resources.cs (shaders/src/runtime/resources.js, reference/04 §1).

allocate_resources(passes) maps virtual pooled texIds -> physical slots "phys_N", the producer
of RenderGraph.allocations. PARITY-CRITICAL (reference/04 §1.3): output allocation (insertion
order of pass.outputs values) happens BEFORE last-use release of inputs and outputs within a pass;
the free-slot search picks the FIRST freeList entry with availableAfter < i; only 'global_' ids
are excluded (infinite-lived). Fully deterministic, no float math.

Free-slot reuse follows reference/04 §1.2 and canonical shaders/src/runtime/resources.js:212
exactly: a slot is reusable iff its `availableAfter` (the previous holder's last-use pass) is
strictly less than the current pass index `i`. An extra comparison against the allocating
texture's lifetime start is NOT applied; that divergence shifted canonical `phys_N` assignments
and broke routed-graph parity on fixture `-7d-cA` (node_12__selfTex phys_1 -> phys_2).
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
            # Canonical reuse test: the slot was released strictly before this pass.
            free_idx = -1
            for k in range(len(free_list)):
                if free_list[k][1] < i:
                    free_idx = k
                    break
            if free_idx != -1:
                phys_id = free_list.pop(free_idx)[0]
                allocations[tex_id] = phys_id
            else:
                allocations[tex_id] = 'phys_%d' % physical_count
                physical_count += 1

        # Release every last use of the pass, inputs and outputs alike (canonical
        # shaders/src/runtime/resources.js:230-245: `touched = inputs U outputs`). A texId is
        # enqueued at most once per pass, even when it is read under several names; the slot
        # only becomes reusable for a strictly later pass (`availableAfter < i`), so an
        # in-place read+write never reuses its own slot at pass `i`.
        touched = dict.fromkeys(aliases.get(t, t) for t in _textures(pass_, 'inputs'))
        touched.update(dict.fromkeys(outputs))
        for tex_id in touched:
            if tex_id in allocations and lifetime[tex_id][1] == i:
                free_list.append([allocations[tex_id], i])
    return allocations
