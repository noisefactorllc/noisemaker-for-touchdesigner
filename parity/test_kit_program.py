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

A second case is the real Deck 2.5 particle program (seed 7, a labelled
pointsEmit feeding life and pointsRender): its text and seed survive the same
kit read, and the life and draw passes bind the state that emitter owns.

CPU only: nothing here builds a TouchDesigner network or imports a GPU backend.
"""
import contextlib
import io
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

# Prefixes of the particle resources a named emitter must never allocate anonymously.
# Anonymous allocations append a suffix (global_xyz_node_1), so names are matched
# by prefix, not by exact unqualified equality.
PARTICLE = ('global_xyz', 'global_vel', 'global_rgba')

PROGRAM = '''search synth, render
migration 12
noise(octaves: 2.5, _id: "hero").write(o0)
render(o0)
'''

# The real Deck 2.5 program: a labelled emitter feeding life and pointsRender.
PARTICLE_PROGRAM = '''search synth, points, render
seed 7
noise().pointsEmit(_id: "emit").life().pointsRender().write(o0)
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

    def test_deck_particle_program_keeps_its_seed_and_labelled_emitter(self):
        source = self.stage(PARTICLE_PROGRAM)
        # Text and the authored seed directive survive the kit round trip.
        self.assertEqual(PARTICLE_PROGRAM, source)
        self.assertIn('seed 7', source)

        graph = compile_graph(source, self.registry)

        # `seed 7` is the authored base seed; the compiler derives a seed per
        # pass from it, and the uniforms record the value actually used.
        noise = [p for p in graph['passes'] if p['func'] == 'noise']
        self.assertEqual(1, len(noise), graph['passes'])
        self.assertEqual(8, noise[0]['uniforms']['seed'])
        self.assertIsInstance(noise[0]['uniforms']['seed'], int)
        emit_passes = [p for p in graph['passes'] if p['func'] == 'pointsEmit']
        self.assertTrue(emit_passes)
        for candidate in emit_passes:
            self.assertEqual(39, candidate['uniforms']['seed'])

        # One element key, owned by the emitter label the program wrote.
        self.assertEqual(['emit'], sorted(graph.get('elementKeys') or {}))
        owner = graph['elementKeys']['emit']
        self.assertEqual('render.pointsEmit', owner['op'])
        self.assertEqual('id_emit@render.pointsEmit', owner['key'])
        # Field names are read off the compiled graph, not spelled in the test.
        # `state` also carries the stateSize param, which is not a texture.
        fields = {name: key for name, key in owner['state'].items() if name.startswith('global_')}
        self.assertEqual(['global_rgba', 'global_vel', 'global_xyz'], sorted(fields))
        xyz, vel, rgba = fields['global_xyz'], fields['global_vel'], fields['global_rgba']
        for field in fields.values():
            self.assertIn(field, graph['textures'])

        # Every particle texture in the whole graph, matched by prefix so an
        # anonymous allocation such as global_xyz_node_1 is counted too, is
        # exactly the three names the labelled emitter owns.
        particle_textures = sorted(name for name in graph['textures']
                                   if name.startswith(PARTICLE))
        self.assertEqual(sorted(fields.values()), particle_textures)

        # The emitter writes the labelled state, refusing the anonymous names.
        emitters = [p for p in graph['passes'] if p['func'] == 'pointsEmit'
                    and 'outXYZ' in p['outputs']]
        self.assertEqual(1, len(emitters))
        emit = emitters[0]
        self.assertEqual((emit['outputs']['outXYZ'], emit['outputs']['outVel'],
                          emit['outputs']['outRGBA']), (xyz, vel, rgba))

        # The life pass reads and rewrites that same emitter state.
        life = [p for p in graph['passes'] if p['func'] == 'life'
                and p['progName'] == 'agent']
        self.assertEqual(1, len(life))
        self.assertEqual((life[0]['inputs']['xyzTex'], life[0]['inputs']['velTex'],
                          life[0]['outputs']['outXYZ'], life[0]['outputs']['outVel']),
                         (xyz, vel, xyz, vel))
        shared = graph['stepStateKeys'][str(life[0]['stepIndex'])]['shared']
        # The particle fields the life step binds, named off the graph itself.
        resources = {name: key for name, key in owner['state'].items() if name in shared}
        self.assertEqual(3, len(resources), resources)
        for resource, field in resources.items():
            record = shared[resource]
            self.assertEqual(field, record['key'])
            self.assertEqual(('emit', 'id_emit@render.pointsEmit'),
                             (record['ownerIdentity'], record['ownerKey']))
            self.assertEqual(emit['stepIndex'], record['ownerStep'])
            self.assertEqual('render.pointsEmit', record['ownerOp'])

        # Every pointsRender deposit samples the labelled emitter, not an
        # anonymous owner.
        deposits = [p for p in graph['passes'] if p['func'] == 'pointsRender'
                    and 'xyzTex' in p['inputs']]
        self.assertTrue(deposits)
        for deposit in deposits:
            self.assertEqual((deposit['inputs']['xyzTex'],
                              deposit['inputs']['rgbaTex']), (xyz, rgba))

        self.assertEqual('o0', graph['renderSurface'])

    def test_unsupported_shaders_edition_fails_before_execution(self):
        source = self.stage(BAD_PROGRAM)
        with self.assertRaises(DslSyntaxError) as caught:
            compile_graph(source, self.registry)
        self.assertEqual('P014', caught.exception.diagnostic['code'])
        # The rejection points at the offending line/column, not the top of the file:
        # `shaders 99` is line 2, and col 9 is the version token.
        self.assertEqual({'line': 2, 'column': 9},
                         caught.exception.diagnostic['location'])
        self.assertEqual('parser', caught.exception.diagnostic['stage'])
        # No graph, so nothing was allocated for a renderer to execute.
        self.assertNotIsInstance(caught.exception, CompileError)

    def test_loader_reports_a_missing_program_with_the_kit_root(self):
        # A .toe saved outside the unzipped export leaves no program.dsl beside it; the
        # loader must name the path it looked for instead of raising FileNotFoundError.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(RuntimeError) as caught:
                self.read_program(root)
            self.assertIn(str(root / 'program.dsl'), str(caught.exception))
            self.assertNotIsInstance(caught.exception, FileNotFoundError)

    def test_loader_warns_but_returns_a_program_without_a_search_directive(self):
        # The warning is advisory: read_program still returns the text verbatim, and a
        # leading comment line does not count as the first meaningful line.
        text = '# hand-edited\n\nnoise().write(o0)\n'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'program.dsl').write_text(text)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                source = self.read_program(root)
        self.assertEqual(text, source)
        self.assertIn('does not start with a `search`', out.getvalue())
        self.assertIn('program.dsl', out.getvalue())

    def test_loader_stays_silent_for_a_search_first_program(self):
        text = '# comment\n' + PROGRAM
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'program.dsl').write_text(text)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                source = self.read_program(root)
        self.assertEqual(text, source)
        self.assertEqual('', out.getvalue())


if __name__ == '__main__':
    unittest.main()
