"""Render small viewport pixel witnesses inside TouchDesigner.

Run through ``parity/viewport_probe.py``.  The generated bootstrap project
executes this file in TouchDesigner's Python environment and always quits.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'td'))
from noisemaker.runtime.render_graph import Pass, RenderGraph
from noisemaker.runtime.td_backend import TDBackend, _td
import noisemaker.runtime.td_backend as td_backend

report = {'cases': {}}
try:
    proj = op('/project1')
    with tempfile.TemporaryDirectory(prefix='td25-viewport-') as shader_dir:
        frag = Path(shader_dir) / 'test' / 'viewport' / 'paint.frag'
        frag.parent.mkdir(parents=True)
        frag.write_text('// NM_INPUTS: (none)\nout vec4 fragColor;\n'
                        'void main() { fragColor = TDOutputSwizzle(vec4(vUV.st, 0.0, 1.0)); }\n')
        for clear in (True, False):
            case = 'clear' if clear else 'preserve'
            comp = proj.create(baseCOMP, 'viewport_' + case)
            backend = TDBackend(comp, shader_dir, width=4, height=4)
            if not clear:
                prior = comp.create(_td('constantTOP'), 'prior')
                prior.par.outputresolution = 'custom'
                prior.par.resolutionw = 4
                prior.par.resolutionh = 4
                prior.par.format = 'rgba32float'
                prior.par.colorr = 0.125
                prior.par.colorg = 0.375
                prior.par.colorb = 0.625
                prior.par.alpha = 1
                backend.tex_top['target'] = prior
            graph = RenderGraph.from_dict({
                'textures': {'target': {'width': 4, 'height': 4, 'format': 'rgba32f'}},
            })
            pass_ = Pass.from_dict({
                'id': 'paint', 'namespace': 'test', 'func': 'viewport',
                'progName': 'paint', 'outputs': {'color': 'target'},
                'viewport': {'x': 1, 'y': 0, 'width': 2, 'height': 2},
                'clear': clear,
            })
            top = backend._build_effect(pass_, graph)
            top.cook(force=True)
            array = top.numpyArray()
            report['cases'][case] = {
                'shape': list(array.shape),
                'pixels': array.tolist(),
                'errors': str(getattr(top, 'errors', '')),
                'warnings': list(backend.warnings),
            }
        control_frag = frag.parent / 'coords.frag'
        control_frag.write_text('// NM_INPUTS: (none)\nout vec4 fragColor;\n'
                                'void main() { fragColor = TDOutputSwizzle('
                                'vec4(gl_FragCoord.y / 4.0, 0.0, 0.0, 1.0)); }\n')
        control_comp = proj.create(baseCOMP, 'viewport_control')
        control_backend = TDBackend(control_comp, shader_dir, width=4, height=4)
        control_pass = Pass.from_dict({
            'id': 'coords', 'namespace': 'test', 'func': 'viewport',
            'progName': 'coords', 'outputs': {'color': 'target'},
        })
        control_top = control_backend._build_effect(control_pass, graph)
        control_top.cook(force=True)
        report['control'] = control_top.numpyArray().tolist()
        folded_frag = frag.parent / 'folded.frag'
        folded_frag.write_text('// NM_INPUTS: (none)\nout vec4 fragColor;\n'
                               'void main() { fragColor = TDOutputSwizzle(vec4(1.0, 0.0, 0.0, 1.0)); }\n')
        folded_graph = RenderGraph.from_dict({
            'textures': {'targetFold': {
                'width': {'param': 'volumeSize', 'default': 8},
                'height': {'param': 'volumeSize', 'power': 2, 'default': 64},
                'format': 'rgba32f',
            }},
        })
        folded_pass = Pass.from_dict({
            'id': 'folded', 'namespace': 'test', 'func': 'viewport',
            'progName': 'folded', 'outputs': {'color': 'targetFold'},
            'uniforms': {'volumeSize': 8},
            'viewport': {
                'width': {'param': 'volumeSize', 'default': 8},
                'height': {'param': 'volumeSize', 'power': 2, 'default': 64},
            },
            'clear': True,
        })
        folded_comp = proj.create(baseCOMP, 'viewport_folded')
        folded_backend = TDBackend(folded_comp, shader_dir, width=4, height=4)
        original_cap = td_backend._COOK_RESOLUTION_CAP
        td_backend._COOK_RESOLUTION_CAP = 32
        try:
            folded_top = folded_backend._build_effect(folded_pass, folded_graph)
        finally:
            td_backend._COOK_RESOLUTION_CAP = original_cap
        folded_top.cook(force=True)
        folded_array = folded_top.numpyArray()
        report['cases']['folded'] = {
            'shape': list(folded_array.shape),
            'pixels': folded_array.tolist(),
            'errors': str(getattr(folded_top, 'errors', '')),
            'warnings': list(folded_backend.warnings),
        }
except Exception as exc:
    report['error'] = repr(exc)
    raise
finally:
    Path(os.environ['NM_VIEWPORT_REPORT']).write_text(json.dumps(report, sort_keys=True))
