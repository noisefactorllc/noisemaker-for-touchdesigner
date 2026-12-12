"""Bind fixture textures and capture the presented surface like the WebGL reference."""
import json
import os
import struct
import zlib
from pathlib import Path

from noisemaker.compiler import compile_dsl
from noisemaker.runtime.pipeline import Pipeline
from noisemaker.runtime.render_graph import RenderGraph
from noisemaker.runtime.td_backend import _td


def save_fixture(out, path):
    """Match batch-golden.mjs before encoding. Pillow drops the low byte of TD's RGBA16 PNG."""
    import numpy as np

    pixels = np.asarray(out.numpyArray(), dtype=np.float64)
    if pixels.shape != (out.height, out.width, 4) or not np.isfinite(pixels).all():
        raise ValueError('invalid fixture readback')
    # TOP rows start at the bottom. JS Math.round operates on doubles, including at half steps.
    rgba = np.floor(np.clip(pixels[::-1], 0, 1) * 255 + 0.5).astype(np.uint8)

    def chunk(kind, data):
        return (struct.pack('>I', len(data)) + kind + data
                + struct.pack('>I', zlib.crc32(kind + data)))

    header = struct.pack('>IIBBBBB', out.width, out.height, 8, 6, 0, 0, 0)
    rows = b''.join(b'\x00' + row.tobytes() for row in rgba)
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header)
                           + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))
    return path


def build_fixture(renderer, name, source):
    root = os.environ.get('NM_TD_INPUTS')
    fixtures = json.loads((Path(root) / 'coverage.json').read_text()) if root else {}
    bindings = fixtures.get(name, {}).get('bindings', {})
    if not bindings:
        return renderer.set_dsl(source)

    import numpy as np
    graph = RenderGraph.from_dict(compile_dsl(source))
    parent = renderer.owner
    renderer._graph = graph
    renderer.pipeline = Pipeline(parent, renderer.shaders_root, width=renderer.width,
                                 height=renderer.height, time=renderer.time)
    backend = renderer.pipeline.backend
    for index, (key, spec) in enumerate(bindings.items()):
        readers = [p for p in graph.passes if key in p.inputs.values()]
        if not readers:
            raise ValueError('undeclared fixture input: ' + key)
        width, height = spec['width'], spec['height']
        values = np.asarray(spec['pixels'], dtype=np.float32).reshape((height, width, 4))
        if not np.isfinite(values).all():
            raise ValueError('non-finite input: ' + key)
        callbacks = parent.create(_td('textDAT'), 'fixture_callbacks_%d' % index)
        callbacks.text = "def onCook(op):\n    op.copyNumpyArray(op.fetch('pixels'))\n"
        top = parent.create(_td('scriptTOP'), 'fixture_%d' % index)
        top.store('pixels', values)
        top.par.callbacks = callbacks
        top.par.format = 'rgba32float'
        top.cook(force=True)
        if (top.width, top.height) != (width, height):
            raise ValueError('fixture texture dimension mismatch: ' + key)
        backend.tex_top[key] = top
        backend._tex_res[key] = (width, height)
        if 'vertex_count' in spec:
            backend.mesh_vertex_counts[key] = spec['vertex_count']
        for reader in readers:
            if reader.inputs.get('imageTex') == key:
                reader.uniforms['imageSize'] = [width, height]
    return renderer.pipeline.build(graph)
