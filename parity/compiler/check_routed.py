"""Compare the migrated programs and compiler witnesses to the pinned compiler."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from check_graph import CompileError, REPO, compile_graph, diff, reg


def route(mode, original, out):
    subprocess.run(['node', str(Path(REPO) / 'tools/fixture-routing.mjs'), mode, original, out],
                   check=True, stdout=sys.stderr)
    records = json.loads((out / 'routes.json').read_text())
    expected = {p.stem for p in original.glob('*.dsl')}
    if expected != {name for name, r in records.items() if 'original' in r}:
        raise ValueError('incomplete fixture routing')
    inputs = out / 'ir' if mode == 'compiler' else out
    graphs = json.loads((out / 'oracle.json').read_text())
    expected_graphs = {p.stem for p in inputs.glob('*.dsl')
                       if records.get(p.stem, {}).get('lane') != 'legacy'}
    expected_graphs.update(name for name, row in records.items() if row['lane'] == 'matched-refusal')
    if not expected_graphs or set(graphs) != expected_graphs:
        raise ValueError('incomplete reference graph set')
    for name, reference in graphs.items():
        if 'refusal' in reference:
            text = records[name]['migration']['source']
        else:
            text = (inputs / (name + '.dsl')).read_text()
        try:
            actual = compile_graph(text, reg())
        except CompileError as error:
            if 'refusal' not in reference or not any(
                    d.get('code') == reference['refusal'] and d.get('severity') == 'error'
                    for d in error.diagnostics):
                raise
            print('MATCHED REFUSAL', name, reference['refusal'], file=sys.stderr)
            continue
        for graph in (reference, actual):
            graph.pop('source', None)
            graph.pop('id', None)
        mismatch = diff(reference, actual)
        if mismatch:
            raise ValueError(f'{name}: {mismatch}')
    print(f'{mode} graph comparisons and refusals: {len(graphs)}', file=sys.stderr)
    return records


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--native':
        route('native', Path(REPO) / 'parity/programs', Path(sys.argv[2]))
        sys.exit(0)
    with tempfile.TemporaryDirectory() as work:
        for lane, group in [('compiler', 'corpus'), ('native', 'programs')]:
            route(lane, Path(REPO) / 'parity' / group, Path(work) / group)
