import { createHash } from 'node:crypto'
import { mkdirSync, readdirSync, readFileSync, writeFileSync } from 'node:fs'
import { basename, join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { strict as assert } from 'node:assert'
import { bootstrapReference, normalizeGraph } from './export-graph.mjs'

const hash = data => createHash('sha256').update(data).digest('hex')
const read = path => readFileSync(path, 'utf8')
const cameraLine = /^camera\(.*\)$/gm

function cameraStatement (camera) {
  const vector = values => '[' + values.join(', ') + ']'
  return `camera(pos: ${vector(camera.pos)}, target: ${vector(camera.target)}, up: ${vector(camera.up)}, fov: ${camera.fov ?? 60}, height: ${camera.height})`
}

export async function routeFixtures (root, originalDir, destination, mode) {
  assert.ok(['compiler', 'native'].includes(mode))
  const { migrate, MIGRATED_CAMERA, MESH_MIGRATED_CAMERA } =
    await import(pathToFileURL(join(root, 'shaders/src/lang/migration.js')))
  const allowed = new Set([MIGRATED_CAMERA, MESH_MIGRATED_CAMERA].map(cameraStatement))
  const records = {}
  const outputs = mode === 'compiler' ? join(destination, 'ir') : destination
  mkdirSync(outputs, { recursive: true })
  for (const filename of readdirSync(originalDir).filter(f => f.endsWith('.dsl')).sort()) {
    const original = read(join(originalDir, filename))
    const migration = migrate(original)
    const cameras = migration.source.match(cameraLine) ?? []
    let input = migration.source
    let lane = 'stable'
    if (cameras.length) {
      assert.equal(cameras.length, 1, filename)
      assert.doesNotMatch(original, cameraLine)
      if (mode === 'compiler') {
        assert.ok(allowed.has(cameras[0]), `unexpected migration camera in ${filename}`)
        lane = 'compiler-only'
        input = input.replace(cameras[0] + '\n', '')
        assert.doesNotMatch(input, cameraLine)
      } else {
        lane = 'excluded-experimental'
      }
    } else if (/^shaders\s+1(?:\.|$)/m.test(input)) {
      assert.equal(mode, 'native', filename)
      lane = 'legacy'
    }
    const name = basename(filename, '.dsl')
    if (name === 'solid' && mode === 'native') {
      assert.match(original, /solid\(0\.2, 0\.6, 0\.9\)/)
      lane = 'matched-refusal'
    }
    const id = lane === 'compiler-only' ? name + '-witness' : name
    assert.ok(!records[id] && !records[name])
    if (id !== name) {
      records[name] = { original, originalSha256: hash(original), migration, lane: 'excluded-experimental' }
      records[id] = { originalId: name, lane, inputSha256: hash(input) }
    } else {
      records[name] = { original, originalSha256: hash(original), migration, lane, inputSha256: hash(input) }
    }
    if (lane !== 'excluded-experimental' && lane !== 'matched-refusal') {
      writeFileSync(join(outputs, id + '.dsl'), input)
    }
  }
  assert.ok(Object.keys(records).length > 0)
  writeFileSync(join(destination, 'routes.json'), JSON.stringify(records) + '\n')
  return records
}

export async function checkCompilerInputs (root, originalDir, destination) {
  const { migrate, MIGRATED_CAMERA, MESH_MIGRATED_CAMERA } =
    await import(pathToFileURL(join(root, 'shaders/src/lang/migration.js')))
  const files = directory => readdirSync(directory).filter(name => name.endsWith('.dsl')).sort()
  const records = JSON.parse(read(join(destination, 'routes.json')))
  const outputs = join(destination, 'ir')
  const expected = []
  const excluded = []
  for (const filename of files(originalDir)) {
    const name = basename(filename, '.dsl')
    const record = records[name]
    const original = read(join(originalDir, name + '.dsl'))
    assert.equal(record.original, original)
    assert.equal(record.originalSha256, hash(original))
    const migration = migrate(original)
    assert.deepEqual(record.migration, JSON.parse(JSON.stringify(migration)))
    const lines = migration.source.match(cameraLine) ?? []
    const id = lines.length ? name + '-witness' : name
    expected.push(id)
    const input = read(join(outputs, id + '.dsl'))
    assert.equal(records[id].inputSha256, hash(input))
    if (!lines.length) {
      assert.equal(record.lane, 'stable')
      assert.equal(input, migration.source)
      continue
    }
    excluded.push(name)
    assert.equal(record.lane, 'excluded-experimental')
    assert.equal(records[id].lane, 'compiler-only')
    assert.equal(records[id].originalId, name)
    assert.equal(lines.length, 1)
    assert.ok([MIGRATED_CAMERA, MESH_MIGRATED_CAMERA].some(c => cameraStatement(c) === lines[0]))
    assert.equal(input, migration.source.replace(lines[0] + '\n', ''))
    assert.doesNotMatch(input, cameraLine)
  }
  assert.deepEqual(Object.keys(records).sort(), [...excluded, ...expected].sort())
  assert.deepEqual(files(outputs), expected.map(id => id + '.dsl').sort())
  console.log('COMPILER EXCLUDED-EXPERIMENTAL ' + JSON.stringify(excluded))
  console.log('COMPILER IR-ONLY ' + JSON.stringify(excluded.map(name => name + '-witness')))
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const [mode, from, to] = process.argv.slice(2)
  const root = resolve(process.env.NM_REFERENCE_ROOT)
  const records = await routeFixtures(root, from, to, mode)
  if (mode === 'compiler') await checkCompilerInputs(root, from, to)
  if (mode === 'native') {
    const coverage = await coverageFixtures(root)
    for (const [name, fixture] of Object.entries(coverage)) {
      assert.ok(!records[name])
      writeFileSync(join(to, name + '.dsl'), fixture.dsl)
    }
    writeFileSync(join(to, 'coverage.json'), JSON.stringify(coverage) + '\n')
  }
  const { compileGraph, defineMap } = await bootstrapReference()
  const dir = mode === 'compiler' ? join(to, 'ir') : to
  const graphs = {}
  for (const filename of readdirSync(dir).filter(f => f.endsWith('.dsl')).sort()) {
    const id = basename(filename, '.dsl')
    if (records[id]?.lane === 'legacy') continue
    const input = read(join(dir, filename))
    try {
      graphs[id] = normalizeGraph(compileGraph(input), defineMap)
    } catch (error) {
      if (mode !== 'compiler' || id !== 'B5oBsA') throw error
      assert.ok(error.diagnostics.some(d => d.code === 'S001' && d.severity === 'error'))
      graphs[id] = { refusal: 'S001' }
    }
  }
  if (records.solid?.lane === 'matched-refusal') {
    assert.throws(() => compileGraph(records.solid.migration.source),
      e => e.diagnostics?.some(d => d.code === 'S009' && d.severity === 'error'))
    graphs.solid = { refusal: 'S009' }
  }
  writeFileSync(join(to, 'oracle.json'), JSON.stringify(graphs) + '\n')
  const totals = {}
  for (const { lane } of Object.values(records)) totals[lane] = (totals[lane] ?? 0) + 1
  console.log('Fixture routes', totals)
}

export async function coverageFixtures (root) {
  const fixtures = {}
  const add = (name, source, dsl, bindings = {}) => {
    assert.doesNotMatch(dsl, cameraLine)
    assert.ok(!fixtures[name] && dsl.length)
    fixtures[name] = { source, dsl, bindings, inputSha256: hash(dsl), bindingsSha256: hash(JSON.stringify(bindings)) }
  }
  for (const id of ['filter/temporalAberration', 'filter/text', 'filter/wormhole', 'mixer/mashup',
    'render/loopBegin', 'synth/media', 'synth/mnca', 'synth/navierStokes', 'synth/roll', 'synth/solid',
    'points/attractor', 'points/buddhabrot', 'points/dla', 'points/flock',
    'points/flow', 'points/hydraulic', 'points/lenia', 'points/life', 'points/physarum',
    'points/physical', 'render/pointsEmit', 'render/renderLit3d', 'synth/scope', 'synth/spectrum']) {
    const file = 'shaders/effects/' + id + '/parity-case.json'
    const json = read(join(root, file))
    const { dsl, effects, textureInputs, midiMessages } = JSON.parse(json)
    assert.ok(effects.includes(id))
    const line = json.split('"dsl"')[0].split('\n').length
    const bindings = {}
    for (const { uniform, width, height, data } of textureInputs ?? []) {
      const key = { imageTex: 'imageTex_step_0', textTex: 'textTex_step_1' }[uniform]
      assert.ok(key && data.length === width * height * 4)
      bindings[key] = { width, height, pixels: data.map(v => v / 255) }
    }
    if (midiMessages) {
      const pixels = Array(128 * 16 * 4).fill(0)
      for (const { afterFrame, data: [status, note, velocity] } of midiMessages) {
        if (afterFrame !== 0) continue
        assert.equal(status >> 4, 9)
        const i = ((status & 15) * 128 + note) * 4
        pixels[i] = velocity / 127
        pixels[i + 1] = 1
      }
      bindings.midiNoteGrid = { width: 128, height: 16, pixels }
    }
    add('authority-test-' + id.split('/')[1], file + ':' + line, dsl, bindings)
  }

  const tests = 'shaders/tests/'
  const heightTest = tests + 'test_heightmap_landscape.mjs'
  const height = read(join(root, heightTest))
  const texels = key => {
    const block = height.split('const ' + key + ' = {')[1].split('}')[0]
    return {
      width: Number(block.match(/width: (\d+)/)[1]),
      height: Number(block.match(/height: (\d+)/)[1]),
      pixels: JSON.parse(block.match(/data: (\[[^\]]+\])/)[1]).map(v => v / 255)
    }
  }
  add('authority-test-landscape', heightTest + ':15-24', height.split('const dsl = `')[1].split('`')[0],
    { global_o1: texels('height'), global_o2: texels('texel') })

  const meshTest = tests + 'test_w25_starters_render.mjs'
  const mesh = read(join(root, meshTest)).split("const meshBase = '")[1].split("'")[0].replaceAll('\\n', '\n')
  const { parseOBJ } = await import(pathToFileURL(join(root, 'shaders/src/runtime/obj-parser.js')))
  const obj = read(join(root, 'share/meshes/cube.obj'))
  const geometry = parseOBJ(obj)
  const width = geometry.deindex().vertexCount
  const packed = geometry.toPackedTextures(width, 1)
  const data = values => ({ width, height: 1, vertex_count: packed.vertexCount, pixels: Array.from(values) })
  add('authority-test-meshRender', meshTest + ':150', mesh, {
    'global_mesh0_positions_id_ml@render.meshLoader': data(packed.positionData),
    'global_mesh0_normals_id_ml@render.meshLoader': data(packed.normalData)
  })
  fixtures['authority-test-meshRender'].mesh = { source: 'share/meshes/cube.obj', sha256: hash(obj) }

  const billboardTest = tests + 'test_billboard_depth.mjs'
  const billboard = read(join(root, billboardTest)).split('const independentSizes =')[1].split('await r.compile(`')[1].split('`')[0]
  add('authority-test-billboard', billboardTest + ':204-209', billboard)
  add('coverage-authored-heightGrid', 'authored', `search synth, points, render
testPattern(pattern: gradient).write(o1)
testPattern(pattern: colorBars).write(o2)
noise(seed: 1).pointsEmit(stateSize: x64)
  .heightGrid(heightTex: read(o1), diffuseTex: read(o2), gridScale: 80, heightScale: 25)
  .pointsBillboardRender(viewMode: perspective, pointSize: 2, density: 100).write(o0)
render(o0)`)
  return fixtures
}
