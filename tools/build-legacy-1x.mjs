#!/usr/bin/env node
// build-legacy-1x.mjs — Build or verify immutable content-addressed legacy 1.x
// effect definitions and transpiled TouchDesigner shaders for `shaders 1*`.
//
// Extracts pinned 1.x release trees from a noisemaker reference git repository
// and writes deduplicated JSON under td/noisemaker/legacy_1x/.
//
// Usage:
//   node tools/build-legacy-1x.mjs [--ref-repo <path>] [--check]

import { createHash } from 'node:crypto'
import { execFileSync } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = resolve(__dirname, '..')
const OUT_DIR = join(REPO_ROOT, 'td', 'noisemaker', 'legacy_1x')

const EDITIONS = [
  { version: '1.5.48', tag: 'v1.5.48', revision: '8fe30fe6729f520fbb06951d0df7c2b86c2583c2' },
  { version: '1.0.359', tag: 'v1.0.359', revision: 'bd38cd7f91caab0914711022da72b24526640a16' },
  { version: '1.0.353', tag: 'v1.0.353', revision: '7c1ec2270057f89981b336aebad505fad351bc63' },
]

const LINE_MAP = {
  '1': '1.5.48',
  '1.5': '1.5.48',
  '1.5.48': '1.5.48',
  '1.0': '1.0.359',
  '1.0.359': '1.0.359',
  '1.0.353': '1.0.353',
}

const NAMESPACES = [
  'classicNoisedeck', 'filter', 'filter3d',
  'mixer', 'points', 'render', 'synth', 'synth3d',
]

function sha256Hex (data) {
  return createHash('sha256').update(data).digest('hex')
}

function projectGlobal (spec) {
  const out = {}
  if (spec.type !== undefined) out.type = spec.type
  if (spec.default !== undefined) out.default = spec.default
  if (spec.uniform !== undefined) out.uniform = spec.uniform
  if (spec.enum !== undefined) out.enum = spec.enum
  if (spec.enumPath !== undefined) out.enumPath = spec.enumPath
  if (spec.define !== undefined) out.define = spec.define
  if (spec.min !== undefined) out.min = spec.min
  if (spec.max !== undefined) out.max = spec.max
  if (spec.zero !== undefined) out.zero = spec.zero
  if (spec.choices !== undefined) out.choices = spec.choices
  if (spec.colorModeUniform !== undefined) out.colorModeUniform = spec.colorModeUniform
  return out
}

function projectGlobals (globals) {
  if (!globals) return {}
  const out = {}
  for (const [k, v] of Object.entries(globals)) out[k] = projectGlobal(v)
  return out
}

function projectPass (pass) {
  const out = { name: pass.name, program: pass.program }
  out.inputs = pass.inputs || {}
  if (pass.uniforms !== undefined) out.uniforms = pass.uniforms
  out.outputs = pass.outputs || {}
  if (pass.drawMode !== undefined) out.drawMode = pass.drawMode
  if (pass.drawBuffers !== undefined) out.drawBuffers = pass.drawBuffers
  if (pass.count !== undefined) out.count = pass.count
  if (pass.countUniform !== undefined) out.countUniform = pass.countUniform
  if (pass.repeat !== undefined) out.repeat = pass.repeat
  if (pass.blend !== undefined) out.blend = pass.blend
  if (pass.clear !== undefined) out.clear = pass.clear
  if (pass.type !== undefined) out.type = pass.type
  if (pass.entryPoint !== undefined) out.entryPoint = pass.entryPoint
  if (pass.conditions !== undefined) out.conditions = pass.conditions
  if (pass.defines !== undefined) out.defines = pass.defines
  return out
}

function projectTextures (textures, is3D) {
  if (!textures) return undefined
  const out = {}
  for (const [id, spec] of Object.entries(textures)) {
    const t = {}
    const volume = Boolean(is3D || spec.is3D)
    if (spec.width !== undefined) t.width = spec.width
    if (spec.height !== undefined) t.height = spec.height
    if (spec.depth !== undefined) t.depth = spec.depth
    if (volume) t.is3D = true
    t.format = spec.format || 'rgba16f'
    if (volume) {
      if (spec.filter !== undefined) t.filter = spec.filter
    } else {
      if (spec.mipmaps !== undefined) t.mipmaps = spec.mipmaps
      if (spec.persistent !== undefined) t.persistent = spec.persistent
    }
    out[id] = t
  }
  return out
}

function projectDefinition (instance, namespace, dirName, manifest) {
  const func = instance.func || dirName
  const def = {
    name: instance.name || func,
    namespace: instance.namespace || namespace,
    func,
  }
  const mentry = manifest ? manifest[`${namespace}/${dirName}`] : undefined
  def.starter = mentry !== undefined ? Boolean(mentry && mentry.starter) : Boolean(instance.starter)
  if (instance.tags) def.tags = instance.tags
  if (instance.description) def.description = instance.description
  if (instance.uniformLayout) def.uniformLayout = instance.uniformLayout
  if (instance.uniformLayouts) def.uniformLayouts = instance.uniformLayouts
  def.globals = projectGlobals(instance.globals)
  def.passes = (instance.passes || []).map(projectPass)
  def.textures = projectTextures(instance.textures, false) || {}
  if (instance.textures3d) {
    Object.assign(def.textures, projectTextures(instance.textures3d, true))
  }
  if (instance.defaultProgram !== undefined) def.defaultProgram = instance.defaultProgram
  if (instance.outputTex !== undefined) def.outputTex = instance.outputTex
  if (instance.outputTex3d !== undefined) def.outputTex3d = instance.outputTex3d
  if (instance.outputGeo !== undefined) def.outputGeo = instance.outputGeo
  if (instance.outputXyz !== undefined) def.outputXyz = instance.outputXyz
  if (instance.outputVel !== undefined) def.outputVel = instance.outputVel
  if (instance.outputRgba !== undefined) def.outputRgba = instance.outputRgba
  if (instance.hidden) def.hidden = true
  if (instance.deprecatedBy) def.deprecatedBy = instance.deprecatedBy
  if (instance.paramAliases !== undefined) def.paramAliases = instance.paramAliases
  if (instance.externalTexture !== undefined) def.externalTexture = instance.externalTexture
  if (instance.externalMesh !== undefined) def.externalMesh = instance.externalMesh
  return def
}

// Structural GLSL-ES-300 -> TouchDesigner GLSL TOP transpile matching convert-shaders.mjs
// without rolling-bundle canonical adaptations.
function transpileTdGlsl (src) {
  const lines = src.split('\n')
  const out = []
  for (let i = 0; i < lines.length; i++) {
    const ln = lines[i]
    const t = ln.trim()
    if (/^#version\b/.test(t)) continue
    if (/^precision\s+(highp|mediump|lowp)\b/.test(t)) continue
    if (/^#ifdef\s+GL_ES\b/.test(t)) {
      let j = i + 1
      const inner = []
      while (j < lines.length && !/^\s*#endif\b/.test(lines[j])) { inner.push(lines[j]); j++ }
      const onlyPrecision = inner.every(l => l.trim() === '' || /^precision\b/.test(l.trim()))
      if (onlyPrecision && j < lines.length) { i = j; continue }
    }
    out.push(ln)
  }
  let body = out.join('\n')

  const samplerRe = /^[ \t]*uniform[ \t]+sampler2D[ \t]+([A-Za-z_][A-Za-z0-9_]*)[ \t]*;[ \t]*(?:\/\/.*)?$/gm
  const inputs = []
  let m
  while ((m = samplerRe.exec(body)) !== null) inputs.push(m[1])
  body = body.replace(samplerRe, '')
  const inputDefines = inputs.map((n, i) => `#define ${n} sTD2DInputs[${i}]`).join('\n')

  body = body.replace(/^[ \t]*in[ \t]+vec2[ \t]+v_texCoord[ \t]*;[ \t]*(?:\/\/.*)?$/gm,
    '#define v_texCoord vUV.st')

  body = body.replace(/layout\s*\(\s*std140\s*\)\s*uniform\s+(\w+)\s*\{([\s\S]*?)\}\s*;/g,
    (_m, _blockName, inner) => {
      const decls = inner.split(';').map(s => s.trim()).filter(Boolean)
      return decls.map(d => `uniform ${d};`).join('\n')
    })

  const outRe = /^[ \t]*(?:layout\s*\([^)]*\)\s*)?out[ \t]+vec4[ \t]+([A-Za-z_][A-Za-z0-9_]*)[ \t]*;[ \t]*(?:\/\/.*)?$/gm
  const outs = []
  let om
  while ((om = outRe.exec(body)) !== null) outs.push(om[1])
  const isMRT = outs.length > 1
  const outName = outs[0] || 'fragColor'

  const inputsHeader = `// NM_INPUTS: ${inputs.length ? inputs.map((n, i) => `${n}=${i}`).join(' ') : '(none)'}`
  const outHeader = `// NM_OUTPUT: ${isMRT ? `MRT ${outs.join(',')}` : outName}`
  let result = [inputsHeader, outHeader, inputDefines, body.trim(), ''].filter(s => s !== '').join('\n')

  if (!isMRT && outs.length === 1) {
    let renamed = false
    result = result.replace(/\bvoid[ \t]+main[ \t]*\(/, () => { renamed = true; return 'void nm_main(' })
    if (renamed) {
      result += `\nvoid main() {\n    nm_main();\n    ${outName} = TDOutputSwizzle(${outName});\n}\n`
    }
  }
  return result
}

function walkFiles (root) {
  const files = []
  function rec (dir) {
    for (const entry of readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
      const full = join(dir, entry.name)
      if (entry.isDirectory()) rec(full)
      else if (entry.isFile()) files.push(full)
    }
  }
  rec(root)
  return files
}

async function extractEdition (refRepo, revision) {
  const work = mkdtempSync(join(tmpdir(), 'nm-td-1x-'))
  try {
    const tarBuf = execFileSync(
      'git',
      ['-C', refRepo, 'archive', '--format=tar', revision, '--', 'shaders/effects', 'shaders/src', 'share/palettes.json'],
      { maxBuffer: 256 * 1024 * 1024 }
    )
    execFileSync('tar', ['-xf', '-', '-C', work], { input: tarBuf })
    writeFileSync(join(work, 'package.json'), '{"type":"module"}\n', 'utf8')

    const effectsRoot = join(work, 'shaders', 'effects')
    const manifestPath = join(effectsRoot, 'manifest.json')
    const manifest = existsSync(manifestPath) ? JSON.parse(readFileSync(manifestPath, 'utf8')) : null

    const digestHash = createHash('sha256')
    for (const full of walkFiles(effectsRoot)) {
      const rel = relative(effectsRoot, full).replace(/\\/g, '/')
      const raw = readFileSync(full)
      digestHash.update(`${rel}\0${raw.length}\0${sha256Hex(raw)}\n`)
    }
    const contentDigest = digestHash.digest('hex')

    const effects = {}
    const shaders = {}
    for (const ns of NAMESPACES) {
      const nsDir = join(effectsRoot, ns)
      if (!existsSync(nsDir)) continue
      for (const dirName of readdirSync(nsDir).sort()) {
        const effectDir = join(nsDir, dirName)
        if (!statSync(effectDir).isDirectory()) continue
        const defJs = join(effectDir, 'definition.js')
        if (!existsSync(defJs)) continue
        const mod = await import(`${pathToFileURL(defJs).href}?rev=${revision}`)
        const d = mod.default
        const instance = typeof d === 'function' ? new d() : d
        if (!instance) continue
        const def = projectDefinition(instance, ns, dirName, manifest)
        const effKey = `${def.namespace}/${def.func}`
        effects[effKey] = def

        const glslDir = join(effectDir, 'glsl')
        if (existsSync(glslDir)) {
          for (const fname of readdirSync(glslDir).sort()) {
            if (!fname.endsWith('.glsl')) continue
            const prog = fname.slice(0, -5)
            const rawGlsl = readFileSync(join(glslDir, fname), 'utf8')
            shaders[`${effKey}/${prog}`] = transpileTdGlsl(rawGlsl)
          }
        }
      }
    }
    return { contentDigest, effects, shaders }
  } finally {
    rmSync(work, { recursive: true, force: true })
  }
}

function canonicalJson (obj) {
  return JSON.stringify(obj, null, 2) + '\n'
}

function canonicalCompact (obj) {
  return JSON.stringify(obj) + '\n'
}

function resolveRefRepo (argPath) {
  const candidates = [
    argPath,
    process.env.NM_REFERENCE_ROOT,
    resolve(REPO_ROOT, '..', 'noisemaker-2.x'),
    resolve(REPO_ROOT, '..', 'noisemaker'),
  ].filter(Boolean)
  for (const c of candidates) {
    if (existsSync(join(c, '.git'))) return resolve(c)
  }
  throw new Error('Could not locate noisemaker git repository; pass --ref-repo <path> or set NM_REFERENCE_ROOT')
}

async function main () {
  const args = process.argv.slice(2)
  let check = false
  let refRepoArg = null
  for (let i = 0; i < args.length; i++) {
    if (args[i] === '--check') check = true
    else if (args[i] === '--ref-repo' && args[i + 1]) refRepoArg = args[++i]
    else throw new Error(`Unknown argument: ${args[i]}`)
  }

  if (check) {
    const editions = JSON.parse(readFileSync(join(OUT_DIR, 'editions.json'), 'utf8'))
    const catalog = JSON.parse(readFileSync(join(OUT_DIR, 'catalog.json'), 'utf8'))
    const shaders = JSON.parse(readFileSync(join(OUT_DIR, 'shaders.json'), 'utf8'))
    for (const [alias, target] of Object.entries(LINE_MAP)) {
      if (editions.lines[alias] !== target) {
        throw new Error(`Line map mismatch for ${alias}: ${editions.lines[alias]} != ${target}`)
      }
    }
    const seenDigests = new Set()
    for (const spec of EDITIONS) {
      const ed = editions.editions[spec.version]
      if (!ed) throw new Error(`Missing edition ${spec.version}`)
      if (ed.revision !== spec.revision) throw new Error(`Revision mismatch for ${spec.version}`)
      if (seenDigests.has(ed.contentDigest)) throw new Error(`Duplicate contentDigest for ${spec.version}`)
      seenDigests.add(ed.contentDigest)
      for (const [effKey, hash] of Object.entries(ed.effects)) {
        if (!catalog[hash]) throw new Error(`Missing catalog entry ${hash} for ${spec.version} ${effKey}`)
      }
      for (const [shKey, hash] of Object.entries(ed.shaders)) {
        if (!shaders[hash]) throw new Error(`Missing shader entry ${hash} for ${spec.version} ${shKey}`)
      }
    }
    if (editions.editions['1.0.359'].shaders['render/renderLandscape3d/landscape'] ===
        editions.editions['1.0.353'].shaders['render/renderLandscape3d/landscape']) {
      throw new Error('Expected distinct renderLandscape3d shader between 1.0.359 and 1.0.353')
    }
    console.log(`Verified ${Object.keys(editions.editions).length} immutable legacy 1.x editions (${Object.keys(catalog).length} unique definitions, ${Object.keys(shaders).length} unique shaders)`)
    return
  }

  const refRepo = resolveRefRepo(refRepoArg)
  const catalogStore = {}
  const shaderStore = {}
  const editionsOut = {}

  for (const spec of EDITIONS) {
    const extracted = await extractEdition(refRepo, spec.revision)
    const effectHashes = {}
    for (const key of Object.keys(extracted.effects).sort()) {
      const text = JSON.stringify(extracted.effects[key])
      const h = sha256Hex(text).slice(0, 16)
      catalogStore[h] = extracted.effects[key]
      effectHashes[key] = h
    }
    const shaderHashes = {}
    for (const key of Object.keys(extracted.shaders).sort()) {
      const src = extracted.shaders[key]
      const h = sha256Hex(src).slice(0, 16)
      shaderStore[h] = src
      shaderHashes[key] = h
    }
    editionsOut[spec.version] = {
      version: spec.version,
      tag: spec.tag,
      revision: spec.revision,
      contentDigest: extracted.contentDigest,
      effects: effectHashes,
      shaders: shaderHashes,
    }
  }

  const sortedCatalog = {}
  for (const k of Object.keys(catalogStore).sort()) sortedCatalog[k] = catalogStore[k]
  const sortedShaders = {}
  for (const k of Object.keys(shaderStore).sort()) sortedShaders[k] = shaderStore[k]

  mkdirSync(OUT_DIR, { recursive: true })
  writeFileSync(join(OUT_DIR, 'editions.json'), canonicalJson({ lines: LINE_MAP, editions: editionsOut }), 'utf8')
  writeFileSync(join(OUT_DIR, 'catalog.json'), canonicalCompact(sortedCatalog), 'utf8')
  writeFileSync(join(OUT_DIR, 'shaders.json'), canonicalCompact(sortedShaders), 'utf8')
  console.log(`Wrote ${Object.keys(editionsOut).length} immutable legacy 1.x editions (${Object.keys(sortedCatalog).length} unique definitions, ${Object.keys(sortedShaders).length} unique shaders) to ${OUT_DIR}`)
}

main().catch(err => {
  console.error(err)
  process.exit(1)
})
