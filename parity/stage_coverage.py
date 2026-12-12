#!/usr/bin/env python3
"""stage_coverage.py — classify the in-repo parity programs and render their reference goldens.

sweep.sh creates an isolated NM_TD_INPUTS directory for each run. The source
manifest preserves the original bytes and migration results. The active DSLs
are stable programs, explicit edition selections and independent coverage cases.
Each effect must have its TOP shader or both GLSL MAT stages. The multi-frame
and cubemap harnesses grade their own captures. Missing evidence fails the sweep.

Env:
  NM_REFERENCE_ROOT  upstream Noisemaker engine root (REQUIRED; no default — no sibling assumed)
  NM_SIZE/NM_TIME    golden render size / base time (default 256 / 0.25)

Usage:
  parity/stage_coverage.py                 # classify + render goldens; print a report
  parity/stage_coverage.py --emit render   # print only the space-separated RENDER list
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
ORIGINALS = Path(HERE) / 'programs'
INPUTS = os.environ.get('NM_TD_INPUTS')
PROGRAMS = INPUTS or str(ORIGINALS)
# SimulationClock advances at 60 Hz on the renderer's default ten-second loop.
SIMULATION_STEP = 1 / 600


def manifest(name):
    return json.loads((Path(INPUTS) / (name + '.json')).read_text()) if INPUTS else {}


ROUTES = manifest('routes')
COVERAGE = manifest('coverage')
ORACLE = manifest('oracle')
LEGACY = {k for k, v in ROUTES.items() if v['lane'] == 'legacy'}

OUT = os.path.join(REPO, 'parity', 'out')
FRAGS = os.path.join(REPO, 'td', 'noisemaker', 'shaders', 'effects')
EXPORT = os.path.join(REPO, 'tools', 'export-graph.mjs')
BATCH = os.path.join(REPO, 'parity', 'batch-golden.mjs')

# Multi-frame stateful cases — driven and graded by parity/accumulate.sh (the single-frame sweep
# can't evolve their state). Must equal ACCUMULATION_CASES in parity/write-ledger.py, which holds
# their per-frame bounds.
ACCUM_EFFECTS = {'cellularAutomata', 'reactionDiffusion', 'motionBlur', 'convolutionFeedback',
                 'synth3d_cellularAutomata3d', 'synth3d_reactionDiffusion3d', 'present_hero',
                 'buddhabrot', 'physical', 'filter3d_flow3d', 'heightGrid_billboard',
                 'heightGrid_billboard_alpha', 'heightGrid_pointsRender_perspective'}
STATIC_3D_EFFECTS = {
    '_vs32probe', 'filter3d_palette3d', 'synth3d_cell3d', 'synth3d_flythrough3d',
    'synth3d_fractal3d', 'synth3d_noise', 'synth3d_renderLit3d', 'synth3d_shape3d',
    'heightmap3d_landscape', 'renderLandscape3d_cliff_center', 'renderLandscape3d_cliff_diagonal',
    'renderLandscape3d_voxel', 'renderLandscape3d_perspective',
}
CUBEMAP_EFFECTS = {'synth3d_renderCubemap3d', 'synth3d_renderCubemapSurface'}
# Routed exclusions are recorded in the input manifest. No staged program can defer.
DEFERRED_EFFECTS = set()


def reference_root():
    """Upstream engine root from NM_REFERENCE_ROOT (required; no '..' default)."""
    ref = os.environ.get('NM_REFERENCE_ROOT')
    if not ref or not os.path.isdir(os.path.join(ref, 'shaders')):
        sys.stderr.write(
            'NM_REFERENCE_ROOT is not set to a Noisemaker engine root (a tree containing shaders/).\n'
            'This repo assumes no sibling project on clone — set NM_REFERENCE_ROOT to the upstream\n'
            'engine to render reference goldens.\n')
        sys.exit(3)
    return ref


def program_names():
    """Every in-repo parity program (parity/programs/*.dsl), sorted."""
    names = sorted(f[:-4] for f in os.listdir(PROGRAMS) if f.endswith('.dsl'))
    if INPUTS:
        if set(ROUTES) != {p.stem for p in ORIGINALS.glob('*.dsl')} or ROUTES.keys() & COVERAGE.keys():
            raise ValueError('incomplete or overlapping fixture manifests')
        expected = {k for k, v in ROUTES.items() if v['lane'] == 'stable'} | LEGACY | COVERAGE.keys()
        if expected != set(names) or set(ORACLE) != (expected - LEGACY) | {'solid'}:
            raise ValueError('incomplete or unexpected routed fixture set')
        for name, record in ROUTES.items():
            original = (ORIGINALS / (name + '.dsl')).read_bytes()
            if (hashlib.sha256(original).hexdigest() != record['originalSha256']
                    or original != record['original'].encode()):
                raise ValueError(f'{name}: original bytes changed')
        for name in names:
            data = (Path(INPUTS) / (name + '.dsl')).read_bytes()
            record = COVERAGE.get(name) or ROUTES[name]
            source = record['dsl'] if name in COVERAGE else record['migration']['source']
            if data != source.encode() or hashlib.sha256(data).hexdigest() != record['inputSha256']:
                raise ValueError(f'{name}: DSL bytes changed')
            if name in COVERAGE:
                bindings = json.dumps(record['bindings'], separators=(',', ':')).encode()
                if hashlib.sha256(bindings).hexdigest() != record['bindingsSha256']:
                    raise ValueError(f'{name}: texture bytes changed')
            if name in ACCUM_EFFECTS | CUBEMAP_EFFECTS | LEGACY:
                directive = 'shaders 1' if name in LEGACY else 'migration 9'
                if source.replace(directive + '\n', '', 1) != record['original']:
                    raise ValueError(f'{name}: original render would differ from migration')
    return names


def expected_sweep_names():
    """Every program required in the single-frame or accumulation sweep."""
    return [name for name in program_names() if name not in DEFERRED_EFFECTS]


def validate_render_set(path):
    """Reject missing, unexpected, or duplicate staged sweep names."""
    with open(path) as fh:
        actual = fh.read().split()
    expected = set(expected_sweep_names())
    actual_set = set(actual)
    missing = sorted(expected - actual_set)
    unexpected = sorted(actual_set - expected)
    duplicates = sorted(name for name in actual_set if actual.count(name) > 1)
    if missing or unexpected or duplicates:
        if missing:
            sys.stderr.write('missing staged cases: %s\n' % ' '.join(missing))
        if unexpected:
            sys.stderr.write('unexpected staged cases: %s\n' % ' '.join(unexpected))
        if duplicates:
            sys.stderr.write('duplicate staged cases: %s\n' % ' '.join(duplicates))
        return False
    return True


def export_graph(name):
    """Reference compileGraph → parity/out/<name>.graph.json. Returns (path|None, err).

    Inherits NM_REFERENCE_ROOT from the environment (export-graph.mjs errors if it is unset)."""
    dst = os.path.join(OUT, name + '.graph.json')
    if INPUTS:
        if name in LEGACY:
            from noisemaker.compiler import compile_dsl
            graph = compile_dsl((Path(INPUTS) / (name + '.dsl')).read_text())
            if graph.get('shaders') != '1':
                raise ValueError(f'{name}: unexpected legacy edition')
        else:
            graph = ORACLE[name]
        Path(dst).write_text(json.dumps(graph) + '\n')
        return dst, None
    r = subprocess.run(
        ['node', EXPORT, '--file', os.path.join(PROGRAMS, name + '.dsl'), dst],
        capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(dst):
        msg = (r.stderr or r.stdout or 'unknown error').strip()
        return None, (msg.splitlines()[-1] if msg else 'unknown error')
    return dst, None


def frag_status(graph_path, *, allow_mrt=False):
    """Require every effect fragment. Defer MRT unless the static case was measured."""
    with open(graph_path) as fh:
        graph = json.load(fh)
    missing, mrt = [], []
    for p in graph.get('passes', []):
        if p.get('passType') != 'effect':
            continue  # blit/copy passes are built by the backend, no .frag
        key = '%s/%s/%s' % (p.get('namespace'), p.get('func'), p.get('progName'))
        if graph.get('shaders') == '1':
            from noisemaker.compiler.legacy_1x import get_legacy_shader
            if not get_legacy_shader('1', p['namespace'], p['func'], p['progName']):
                missing.append(key)
            continue
        if p.get('drawMode') in ('points', 'billboards', 'triangles'):
            # Each geometry pass needs both GLSL MAT stages.
            for stage in ('.vert.glsl', '.frag.glsl'):
                if not os.path.isfile(os.path.join(FRAGS, key + stage)):
                    missing.append(key + stage)
            continue
        frag = os.path.join(FRAGS, p.get('namespace'), p.get('func'), p.get('progName') + '.frag')
        if not os.path.exists(frag):
            missing.append(key)
            continue
        with open(frag) as fh:
            if 'NM_OUTPUT: MRT' in fh.read(400) and not allow_mrt:
                mrt.append(key)
    reasons = []
    if missing:
        reasons.append('missing frag: ' + ', '.join(sorted(set(missing))))
    if mrt:
        reasons.append('MRT/3D: ' + ', '.join(sorted(set(mrt))))
    return (not reasons), reasons


@contextmanager
def legacy_reference():
    from reference_archive import verify_archive
    store = Path(REPO) / 'td/noisemaker/legacy_1x/editions.json'
    editions = json.loads(store.read_text())
    version = editions['lines']['1']
    pin = editions['editions'][version]['revision']
    with tempfile.TemporaryDirectory() as workspace:
        root = os.environ.get('NM_LEGACY_ROOT')
        objects = os.environ.get('NM_LEGACY_OBJECT_STORE')
        if root or objects:
            if not root or not objects:
                raise ValueError('both legacy archive and object store are required')
            identity = verify_archive(root, objects, pin)
        else:
            root = Path(workspace) / 'reference'
            root.mkdir()
            objects = Path(workspace) / 'objects.git'
            subprocess.run(['git', 'init', '--bare', '--quiet', objects], check=True)
            subprocess.run(['git', '--git-dir', objects, 'fetch', '--depth=1', '--no-tags',
                            'https://github.com/noisefactorllc/noisemaker.git', pin], check=True)
            identity = verify_archive(root, objects, pin, materialize=True)
        renderer = os.environ.get('NM_REFERENCE_SHA') or subprocess.check_output(
            ['git', '-C', os.environ['NM_REFERENCE_ROOT'], 'rev-parse', 'HEAD'], text=True).strip()
        (Path(INPUTS) / 'legacy.json').write_text(
            json.dumps(dict(identity, version=version, renderer=renderer)) + '\n')
        yield str(root)


def render_goldens(names, legacy=None, *, timestep=0):
    """Render reference goldens for `names` via batch-golden.mjs (one browser session).

    Stateless single-pass effects are frame-invariant, so the default 8-frames-from-zero /
    timestep-0 protocol is idempotent for them and matches a single render."""
    if not names:
        return
    man = os.path.join(OUT, '_legacy_manifest.txt' if legacy else '_stage_manifest.txt')
    with open(man, 'w') as fh:
        for n in names:
            fh.write('%s %s\n' % (n, os.path.join(PROGRAMS, n + '.dsl')))
    for name in names:
        try:
            os.remove(os.path.join(OUT, name + '.golden.png'))
        except FileNotFoundError:
            pass
    subprocess.run(
        ['node', BATCH, man, OUT, '--size', os.environ.get('NM_SIZE', '256'),
         '--frames', '8', '--timestep', str(timestep), '--time', os.environ.get('NM_TIME', '0.25')],
        cwd=REPO, check=True, env=dict(os.environ, NM_TD_LEGACY_EDITION=legacy) if legacy else None)


def needs_playback(name):
    """The same read-before-write test as TDBackend._detect_feedback."""
    passes = ORACLE[name]['passes']
    produced = {key for p in passes for key in p['outputs'].values()}
    written = set()
    for p in passes:
        if any(key in produced and key not in written for key in p['inputs'].values()):
            return True
        written.update(p['outputs'].values())
    return False


def verify_captures(path):
    """Require informative captures for every stable effect and supplemental case."""
    from PIL import Image

    selected = Path(path).read_text().split()
    expected = set(program_names())
    if not selected or len(selected) != len(set(selected)) or set(selected) - expected:
        raise ValueError('unknown, duplicate or missing render cases')
    scope = set(os.environ.get('NM_CASES', '').split())
    if set(selected) != (scope or expected):
        raise ValueError('incomplete sweep')
    effects = set(json.loads((Path(reference_root()) / 'shaders/effects/manifest.json').read_text()))
    evidenced = set()
    records = {}
    blank = []
    for name in selected:
        suffix = '.f0008' if name in ACCUM_EFFECTS else '.cross' if name in CUBEMAP_EFFECTS else ''
        fixture = COVERAGE.get(name) or ROUTES[name]
        ids = set()
        if name not in LEGACY:
            ids = {p['namespace'] + '/' + p['func'] for p in ORACLE[name]['passes']
                   if p.get('namespace') and p.get('func')}
        record = {'inputSha256': fixture['inputSha256'], 'effects': sorted(ids),
                  'lane': fixture.get('lane', 'coverage'), 'informative': True}
        if name in LEGACY:
            record['edition'] = manifest('legacy')
        for kind in ('golden', 'candidate'):
            capture = Path(OUT) / f'{name}{suffix}.{kind}.png'
            record[kind + 'Sha256'] = hashlib.sha256(capture.read_bytes()).hexdigest()
            with Image.open(capture) as image:
                red, green, blue, alpha = image.convert('RGBA').getextrema()
                if not alpha[1] or not any(lo != hi for lo, hi in (red, green, blue)):
                    record['informative'] = False
        if record['informative']:
            evidenced.update(ids)
        else:
            blank.append(name)
        records[name] = record
    missing = sorted(effects - evidenced)
    print('EXCLUDED-EXPERIMENTAL', sorted(n for n, r in ROUTES.items() if r['lane'] == 'excluded-experimental'))
    print('LEGACY', sorted(LEGACY.intersection(selected)))
    print('SUPPLEMENTAL', sorted(COVERAGE.keys() & set(selected)))
    print('UNINFORMATIVE', blank)
    print('effects_evidenced %d/%d' % (len(evidenced & effects), len(effects)))
    (Path(INPUTS) / 'captures.json').write_text(json.dumps(records, sort_keys=True) + '\n')
    if set(blank) & COVERAGE.keys():
        raise ValueError('uninformative supplemental fixture: ' + str(sorted(set(blank) & COVERAGE.keys())))
    if not scope and missing:
        raise ValueError('missing informative captures: ' + str(missing))


def main():
    emit = sys.argv[sys.argv.index('--emit') + 1] if '--emit' in sys.argv else None
    if '--verify' in sys.argv:
        verify_captures(sys.argv[sys.argv.index('--verify') + 1])
        return
    if emit == 'timestep':
        print(SIMULATION_STEP)
        return
    if emit == 'playback':
        print(' '.join(name for name in sorted(COVERAGE) if needs_playback(name)))
        return
    if emit == 'expected':
        print(' '.join(expected_sweep_names()))
        return
    if '--validate-set' in sys.argv:
        path = sys.argv[sys.argv.index('--validate-set') + 1]
        if not validate_render_set(path):
            sys.exit(2)
        return
    reference_root()
    sys.path.insert(0, os.path.join(REPO, 'td'))
    os.makedirs(OUT, exist_ok=True)
    render, defer, accum, cubemap = [], [], [], []
    for name in program_names():
        if name in ACCUM_EFFECTS:
            accum.append(name)
            continue
        if name in CUBEMAP_EFFECTS:
            cubemap.append(name)
            continue
        graph, err = export_graph(name)
        if not graph:
            defer.append((name, 'export-graph failed: %s' % err))
            continue
        ok, reasons = frag_status(graph, allow_mrt=name in STATIC_3D_EFFECTS or name in COVERAGE)
        if ok:
            render.append(name)
        else:
            defer.append((name, '; '.join(reasons)))

    actual = set(render + accum + cubemap)
    expected = set(expected_sweep_names())
    if actual != expected:
        missing = sorted(expected - actual)
        unexpected = sorted(actual - expected)
        for name, reason in defer:
            print(name, reason, file=sys.stderr)
        if missing:
            sys.stderr.write('unclassified gateable cases: %s\n' % ' '.join(missing))
        if unexpected:
            sys.stderr.write('unexpected gateable cases: %s\n' % ' '.join(unexpected))
        sys.exit(2)

    if emit == 'render':
        print(' '.join(render))
        return

    # Render the reference goldens for the gateable set (skipped in --emit mode to keep it cheap).
    # A scoped run (NM_CASES) renders goldens only for the named single-frame cases; accumulate.sh
    # and cubemap.sh render their own goldens for their cases.
    cases = [c for c in os.environ.get('NM_CASES', '').split() if c]
    selected = [n for n in render if not cases or n in cases]
    playback = [n for n in selected if n in COVERAGE and needs_playback(n)]
    render_goldens([n for n in selected if n not in LEGACY and n not in playback])
    if playback:
        render_goldens(playback, timestep=SIMULATION_STEP)
    if LEGACY.intersection(selected):
        with legacy_reference() as legacy:
            render_goldens([n for n in selected if n in LEGACY], legacy)

    # _render_set.txt drives sweep.sh; include ACCUM names so it reports them ([ACCUM] -> accumulate.sh).
    with open(os.path.join(OUT, '_render_set.txt'), 'w') as fh:
        fh.write(' '.join(render + accum + cubemap) + '\n')
    print('=== classified %d in-repo programs (goldens from NM_REFERENCE_ROOT) ===' % (
        len(render) + len(defer) + len(accum) + len(cubemap)))
    print('RENDER (%d):\n  %s' % (len(render), ' '.join(render)))
    print('ACCUM  (%d):  %s   (-> parity/accumulate.sh)' % (len(accum), ' '.join(accum)))
    print('CUBEMAP (%d):  %s   (-> parity/cubemap.sh)' % (len(cubemap), ' '.join(cubemap)))
    print('DEFER  (%d):' % len(defer))
    for name, reason in defer:
        print('  %-22s %s' % (name, reason))


if __name__ == '__main__':
    main()
