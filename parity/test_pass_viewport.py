"""Authored viewport specifications must survive the compiler/runtime boundary."""

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "td"))

from noisemaker.compiler.dsl_compiler import compile_graph
from noisemaker.compiler.lang.effect_registry import EffectRegistry
from noisemaker.compiler.lang.expander import expand
from noisemaker.compiler.lang.lexer import lex
from noisemaker.compiler.lang.parser import parse
from noisemaker.compiler.lang.validator import validate
from noisemaker.runtime.render_graph import Pass, RenderGraph


VIEWPORTS = {
    "numeric": {"x": 0, "y": 0, "w": 3, "h": 2},
    "omittedOrigins": {
        "width": {"param": "volumeSize"},
        "height": {"param": "volumeSize", "power": 2},
    },
    "nullOrigins": {
        "x": None,
        "y": None,
        "w": {"param": "volumeSize"},
        "h": {"param": "volumeSize", "power": 2},
    },
}
SOURCE = "search synth\nviewportProbe(volumeSize: 8).write(o0)\nrender(o0)"


def definition():
    return {
        "name": "viewportProbe",
        "namespace": "synth",
        "func": "viewportProbe",
        "starter": True,
        "globals": {
            "volumeSize": {"type": "int", "default": 4, "uniform": "volumeSize"},
        },
        "passes": [
            {
                "name": name,
                "program": name,
                "inputs": {},
                "outputs": {"fragColor": "outputTex"},
                "viewport": copy.deepcopy(viewport),
            }
            for name, viewport in VIEWPORTS.items()
        ],
        "textures": {},
    }


def registry(effect):
    result = EffectRegistry()
    result.register(effect)
    return result


class TestPassViewport(unittest.TestCase):
    def test_definition_conversion_preserves_authored_viewports(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            effects = root / "shaders" / "effects"
            fixture = effects / "synth" / "viewportProbe"
            fixture.mkdir(parents=True)
            (root / "package.json").write_text('{"type":"module"}\n')
            (effects / "manifest.json").write_text(json.dumps({
                "synth/viewportProbe": {"starter": True},
            }))
            (fixture / "definition.js").write_text(
                "export default " + json.dumps(definition()) + ";\n")
            output = root / "converted"
            result = subprocess.run(
                ["node", str(REPO / "tools" / "convert-definitions.mjs"),
                 "synth/viewportProbe"],
                env=dict(os.environ, NM_REFERENCE_ROOT=str(root), NM_OUT_DIR=str(output)),
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            converted = json.loads((output / "synth" / "viewportProbe.json").read_text())
            self.assertEqual({p["program"] for p in converted["passes"]}, set(VIEWPORTS))
            for pass_ in converted["passes"]:
                with self.subTest(program=pass_["program"]):
                    self.assertEqual(pass_.get("viewport"), VIEWPORTS[pass_["program"]])

    def test_raw_expansion_preserves_authored_viewports(self):
        reg = registry(definition())
        validated = validate(parse(lex(SOURCE), reg), reg)
        self.assertFalse(validated["diagnostics"])
        expanded = expand(validated, reg)
        self.assertFalse(expanded["errors"])
        for name, viewport in VIEWPORTS.items():
            with self.subTest(program=name):
                pass_ = next(p for p in expanded["passes"] if p["progName"] == name)
                self.assertEqual(pass_.get("viewport"), viewport)

    def test_compiled_graph_delivers_authored_viewports_to_runtime(self):
        graph = compile_graph(SOURCE, registry(definition()))
        runtime = RenderGraph.from_dict(graph)
        for name, viewport in VIEWPORTS.items():
            with self.subTest(program=name, boundary="compiled graph"):
                pass_ = next(p for p in graph["passes"] if p["progName"] == name)
                self.assertEqual(pass_.get("viewport"), viewport)
            with self.subTest(program=name, boundary="runtime graph"):
                pass_ = next(p for p in runtime.passes if p.prog_name == name)
                self.assertEqual(getattr(pass_, "viewport", None), viewport)

    def test_runtime_loader_preserves_viewports_in_imported_graph_passes(self):
        for name, viewport in VIEWPORTS.items():
            with self.subTest(program=name):
                pass_ = Pass.from_dict({"id": name, "viewport": copy.deepcopy(viewport)})
                self.assertEqual(getattr(pass_, "viewport", None), viewport)

    def test_absent_viewport_does_not_invent_a_rectangle(self):
        effect = definition()
        for pass_ in effect["passes"]:
            del pass_["viewport"]
        graph = compile_graph(SOURCE, registry(effect))
        for pass_ in graph["passes"]:
            self.assertNotIn("viewport", pass_)
        for pass_ in RenderGraph.from_dict(graph).passes:
            self.assertIsNone(getattr(pass_, "viewport", None))


if __name__ == "__main__":
    unittest.main()
