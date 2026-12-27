"""The export kit's program path compiles: kit.config.json -> program.dsl -> graph.

An export injects the user's DSL as `inject.target` (program.dsl) beside the
kit's own integrate.py loader, which reads exactly that file from the kit root.
This test runs that real handoff in a TemporaryDirectory, with the loader taken
from the kit itself rather than re-implemented, and compiles the text it returns
through compile_graph, the same entry point parity/test_contracts_2x.py uses.

The program is the 2.x migration case: a 1.x program (migration 12) that writes
a noise synth to o0 and renders it. `octaves: 2.5` is a discrete int argument, so
the emitted uniform proves the compile happened rather than a text reread, and
the hero `_id` must keep one stable element key.

CPU only: nothing here builds a TouchDesigner network or imports a GPU backend.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402

KIT = REPO / 'export-kit'
INTEGRATE = KIT / 'kit' / 'integrate.py'

PROGRAM = '''search synth, render
migration 12
noise(octaves: 2.5, _id: "hero").write(o0)
render(o0)
'''

# A 1.x shader edition is the only kind 2.x accepts; 99 must be refused at parse.
BAD_PROGRAM = '''search synth, render
shaders 99
noise(_id: "hero").write(o0)
render(o0)
'''


def inject_target():
    """The kit's configured injection target, e.g. 'program.dsl'."""
    config = json.loads((KIT / 'kit.config.json').read_text())
    inject = config['inject']
    assert inject['type'] == 'dsl-file', inject
    return inject['target']


def load_read_program():
    """The kit's own read_program(), from the real integrate.py module.

    integrate.py is a TouchDesigner DAT script, but its module body only names
    its imports, constants, and functions: nothing runs at import time, and
    `project`/`op` are touched only inside the network-building functions this
    test never calls. Executing the file therefore yields the loader itself,
    with its real PROGRAM_FILE constant, rather than a copy of it.
    """
    namespace = {'__name__': 'nm_kit_integrate', '__file__': str(INTEGRATE)}
    exec(compile(INTEGRATE.read_text(), str(INTEGRATE), 'exec'), namespace)  # noqa: S102
    return namespace['read_program']


class KitProgramTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()
        # staticmethod: a plain function attribute would bind `self` as root.
        cls.read_program = staticmethod(load_read_program())

    def stage(self, text):
        """Write an export like Noisedeck does, then read it back through the kit."""
        target = inject_target()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / target).write_text(text)
        return self.read_program(root)

    def test_configured_injection_target_is_program_dsl(self):
        self.assertEqual('program.dsl', inject_target())

    def test_migrated_program_compiles_with_hero_id(self):
        source = self.stage(PROGRAM)
        # The loader hands back the injected file, not a re-derived string.
        self.assertEqual(PROGRAM, source)

        graph = compile_graph(source, self.registry)

        noise = [p for p in graph['passes'] if p['func'] == 'noise']
        self.assertEqual(1, len(noise), graph['passes'])
        # octaves 2.5 is a discrete int: 3, as an integer.
        self.assertIsInstance(noise[0]['uniforms']['octaves'], int)
        self.assertEqual(3, noise[0]['uniforms']['octaves'])

        # The authored id keeps one element key across the whole graph.
        self.assertEqual(['hero'], list(graph['elementKeys']))
        entry = graph['elementKeys']['hero']
        self.assertEqual('synth.noise', entry['op'])
        self.assertEqual('id_hero@synth.noise', entry['key'])
        self.assertEqual(1, len([p for p in graph['passes']
                                 if p['nodeId'] == noise[0]['nodeId']]))

        self.assertEqual('o0', graph['renderSurface'])

    def test_unsupported_shaders_edition_fails_before_execution(self):
        source = self.stage(BAD_PROGRAM)
        with self.assertRaises(DslSyntaxError) as caught:
            compile_graph(source, self.registry)
        self.assertEqual('P014', caught.exception.diagnostic['code'])
        # No graph, so nothing was allocated for a renderer to execute.
        self.assertNotIsInstance(caught.exception, CompileError)


if __name__ == '__main__':
    unittest.main()
