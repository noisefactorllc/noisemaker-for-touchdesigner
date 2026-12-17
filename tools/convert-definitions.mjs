#!/usr/bin/env node
// convert-definitions.mjs — AUTOMATED effect-definition regenerator.
//
// Walks shaders/effects/<ns>/<name>/definition.js, imports each reference Effect
// instance, and emits a runtime-shape JSON to
//   td/noisemaker/effects/<ns>/<func>.json
//
// The emitted shape matches the hand-written Tier-1 files (Effects/synth/*.json):
//   { name, namespace, func, tags, description,
//     globals{ <key>: { type, default, uniform, define, min, max, choices } },
//     passes[ { name, program, inputs, outputs, uniforms } ],
//     textures{ <id>: { width, height, [depth], [is3D], format } } }
//
// This tool SUPERSEDES the hand-written Tier-1 JSON for all ~175 effects: running
// it regenerates them deterministically from the single source of truth (the JS
// definitions). The C# runtime's definition loader consumes these files; shader
// SOURCE still lives in Shaders/Effects/<ns>/<Func>.{hlsl,shader} (authored/ported
// separately — see PORTING-GUIDE.md). This tool only ports the DATA.
//
// Usage:
//   node convert-definitions.mjs                # convert all effects
//   node convert-definitions.mjs synth/noise    # convert one (ns/name)
//   node convert-definitions.mjs --dry-run      # print summary, write nothing
//
// Env:
//   NM_REFERENCE_ROOT  reference engine root (required; no default — no sibling assumed)
//   NM_OUT_DIR         override output dir (default: ../td/noisemaker/effects)

import { readdirSync, statSync, mkdirSync, writeFileSync, readFileSync, existsSync } from 'node:fs'
import { join, dirname, resolve, basename } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { referenceRoot } from './reference-root.mjs'

const __dirname = dirname(fileURLToPath(import.meta.url))

// Namespaces, mirrored from shaders/scripts/generate-shader-manifest.mjs.
const NAMESPACES = [
  'classicNoisedeck', 'filter', 'filter3d',
  'mixer', 'points', 'render', 'synth', 'synth3d',
  'vj',
  'tiles'
]

function parseCliArgs (argv) {
  let dryRun = false
  const positional = []
  for (const arg of argv) {
    if (arg === '--dry-run') {
      dryRun = true
    } else if (arg.startsWith('-')) {
      process.stderr.write(`[convert] unknown option: ${arg}\n`)
      process.exit(2)
    } else {
      positional.push(arg)
    }
  }
  if (positional.length > 1) {
    process.stderr.write(`[convert] unexpected extra argument: ${positional[1]}\n`)
    process.exit(2)
  }
  return { dryRun, filter: positional[0] || null }
}

// ---------------------------------------------------------------------------
// Field projection. We copy only the fields the C# definition loader reads, in a
// stable order, so the output is byte-stable across runs and minimally diffs.
// ---------------------------------------------------------------------------

// Project one global/param spec. Drops UI-only metadata (ui, category, label,
// enabledBy) which the renderer never reads; keeps everything that influences
// uniforms, defines, defaults, ranges and enum mappings.
function projectGlobal (spec) {
  const out = {}
  if (spec.type !== undefined) out.type = spec.type
  if (spec.default !== undefined) out.default = spec.default
  if (spec.uniform !== undefined) out.uniform = spec.uniform
  // enum/enumPath reference an EXTERNAL enum table (e.g. index -> "palette",
  // smoothing -> "smoothing"). Without these the validator cannot resolve a
  // named arg (palette(index: solaris)) and silently falls back to the default
  // (reference/02 §6.10 member-param resolution). Inline `choices` are separate.
  if (spec.enum !== undefined) out.enum = spec.enum
  if (spec.enumPath !== undefined) out.enumPath = spec.enumPath
  if (spec.define !== undefined) out.define = spec.define
  if (spec.min !== undefined) out.min = spec.min
  if (spec.max !== undefined) out.max = spec.max
  if (spec.zero !== undefined) out.zero = spec.zero
  if (spec.choices !== undefined) out.choices = spec.choices
  if (spec.colorModeUniform !== undefined) out.colorModeUniform = spec.colorModeUniform
  if (spec.displayOrder !== undefined) out.displayOrder = spec.displayOrder
  if (spec.inheritsSeed !== undefined) out.inheritsSeed = spec.inheritsSeed
  if (spec.unset !== undefined) out.unset = spec.unset
  return out
}

function projectGlobals (globals) {
  if (!globals) return {}
  const out = {}
  // Object.entries preserves declaration order — parity-critical for palette
  // index = positional key order (reference/03), so DO NOT sort.
  for (const [key, spec] of Object.entries(globals)) {
    out[key] = projectGlobal(spec)
  }
  return out
}

function projectPass (pass) {
  const out = { name: pass.name, program: pass.program }
  out.inputs = pass.inputs || {}
  if (pass.uniforms !== undefined) out.uniforms = pass.uniforms
  if (pass.outputs !== undefined) out.outputs = pass.outputs
  // Execution modifiers (mostly used by agent/compute effects).
  if (pass.drawMode !== undefined) out.drawMode = pass.drawMode
  if (pass.drawBuffers !== undefined) out.drawBuffers = pass.drawBuffers
  if (pass.count !== undefined) out.count = pass.count
  if (pass.countUniform !== undefined) out.countUniform = pass.countUniform
  if (pass.repeat !== undefined) out.repeat = pass.repeat
  if (pass.blend !== undefined) out.blend = pass.blend
  if (pass.clear !== undefined) out.clear = pass.clear
  if (pass.type !== undefined) out.type = pass.type
  if (pass.entryPoint !== undefined) out.entryPoint = pass.entryPoint
  if (pass.viewport !== undefined) out.viewport = pass.viewport
  if (pass.workgroups !== undefined) out.workgroups = pass.workgroups
  if (pass.storageBuffers !== undefined) out.storageBuffers = pass.storageBuffers
  if (pass.storageTextures !== undefined) out.storageTextures = pass.storageTextures
  // Per-pass runIf/skipIf gating (reference Pipeline.shouldSkipPass). Reference 0ed489ec now
  // DOES serialize this onto the compiled graph pass (expander.js's `conditions: passDef.conditions`),
  // so it flows through both the graph diff AND the TD backend's build-time pass-emission gate.
  if (pass.conditions !== undefined) out.conditions = pass.conditions
  // Per-pass compile-time defines (reference 0ed489ec's `.flatMap()` per-viewMode-clone pattern,
  // e.g. pointsRender/pointsBillboardRender's deposit passes): baked into the program name suffix
  // by the expander, same as an effect-level define, but scoped to just this ONE pass.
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

function convertEffect (instance, namespace, name, manifest, migration) {
  const func = instance.func || name
  const def = {
    name: instance.name || func,
    namespace: instance.namespace || namespace,
    func
  }
  // Authoritative starter flag from the manifest (NOT re-derived). The manifest is
  // keyed "<namespace>/<dirname>"; default false (an effect absent from the manifest
  // is not a registered starter, matching canvas.js loadManifest).
  const mkey = `${namespace}/${name}`
  const mentry = manifest[mkey]
  if (mentry === undefined) {
    process.stderr.write(`[convert] WARN: ${mkey} not in manifest — starter defaults to false\n`)
  }
  def.starter = !!(mentry && mentry.starter)
  if (instance.tags) def.tags = instance.tags
  if (instance.description) def.description = instance.description
  // std140 uniform-block layout: {uniformName: {slot, components}} (and per-program uniformLayouts).
  // The reference packs flat uniforms into a `vec4 data[N]` array via this; the Python compiler reads
  // it (effect_registry → expander → graph programs map) and the TD backend binds it as a uniform
  // array (the std140 UBO equivalent). Only synth/remap declares one today.
  if (instance.uniformLayout) def.uniformLayout = instance.uniformLayout
  if (instance.uniformLayouts) def.uniformLayouts = instance.uniformLayouts
  def.globals = projectGlobals(instance.globals)
  // Seeded inputs retain their first names across effect and parameter renames.
  if (migration) {
    const op = namespace + '.' + func
    const drawOp = migration.drawKeyEffectName(op)
    const params = {}
    for (const [key, spec] of Object.entries(def.globals)) {
      if (spec.type !== 'surface' && key !== 'seed' && !spec.inheritsSeed) continue
      const original = migration.drawKeyParamName(op, key)
      if (original !== key) params[key] = original
    }
    if (drawOp !== op || Object.keys(params).length) def.drawKeys = { op: drawOp, params }
  }
  const rawPasses = Array.isArray(instance.passes)
    ? instance.passes
    : (instance.passes && typeof instance.passes === 'object'
        ? Object.entries(instance.passes).map(([name, pass]) => (pass && typeof pass === 'object' && pass.name === undefined ? { name, ...pass } : pass))
        : [])
  def.passes = rawPasses.map(projectPass)
  def.textures = projectTextures(instance.textures, false) || {}

  // 3D volume textures, when present, carry is3D.
  if (instance.textures3d) {
    const t3d = projectTextures(instance.textures3d, true)
    Object.assign(def.textures, t3d)
  }

  // Carry forward optional declarative flags the runtime may key on.
  if (instance.defaultProgram !== undefined) def.defaultProgram = instance.defaultProgram
  // Output-surface passthrough declarations (reference/03 §4.10). The expander uses
  // these to update the 2D/agent-state cursors so downstream effects read the right
  // surface. The particle pipeline (pointsEmit/flow/physical/lenia/pointsRender) relies
  // on outputXyz/Vel/Rgba — dropping them broke agent-state propagation.
  if (instance.outputTex !== undefined) def.outputTex = instance.outputTex
  if (instance.outputTex3d !== undefined) def.outputTex3d = instance.outputTex3d
  if (instance.outputGeo !== undefined) def.outputGeo = instance.outputGeo
  if (instance.outputXyz !== undefined) def.outputXyz = instance.outputXyz
  if (instance.outputVel !== undefined) def.outputVel = instance.outputVel
  if (instance.outputRgba !== undefined) def.outputRgba = instance.outputRgba
  if (instance.hidden) def.hidden = true
  if (instance.deprecatedBy) def.deprecatedBy = instance.deprecatedBy
  // Deprecated parameter aliases (reference canvas.js registerParamAliases): carried so the
  // Python registry can rewrite old param names at validation time (S007 warning).
  if (instance.paramAliases !== undefined) def.paramAliases = instance.paramAliases
  // External media declarations (reference Effect instance fields consumed by
  // the UI/runtime: filter/text + synth/media declare externalTexture, render/
  // meshLoader declares externalMesh). Carried so the port's definition-validator
  // (GAP-003) can resolve the declared pass input, matching the reference
  // validator's source.externalTexture / source.externalMesh lookup.
  if (instance.externalTexture !== undefined) def.externalTexture = instance.externalTexture
  if (instance.externalMesh !== undefined) def.externalMesh = instance.externalMesh
  if (Array.isArray(instance.cooperatingGroups)) def.cooperatingGroups = instance.cooperatingGroups
  if (instance.tiling !== undefined) def.tiling = instance.tiling
  if (instance.tilingReason !== undefined) def.tilingReason = instance.tilingReason
  if (instance.samplingRadius !== undefined) def.samplingRadius = instance.samplingRadius
  if (instance.loopLevel !== undefined) def.loopLevel = instance.loopLevel
  if (instance.displayOrder !== undefined) def.displayOrder = instance.displayOrder

  return def
}

function assertSupportedPortableEnvelope (instance, label) {
  if (!instance || typeof instance !== 'object') return
  if (instance.format === undefined) return
  if (instance.format !== 'noisemaker-portable-effect') {
    throw new Error(`${label}: unsupported portable effect format ${JSON.stringify(instance.format)} (expected "noisemaker-portable-effect")`)
  }
  if (!Number.isInteger(instance.version) || instance.version !== 2) {
    throw new Error(`${label}: unsupported portable effect version ${JSON.stringify(instance.version)} (supported: [2])`)
  }
}

async function loadInstance (defPath) {
  if (defPath.endsWith('.json')) {
    const parsed = JSON.parse(readFileSync(defPath, 'utf8'))
    assertSupportedPortableEnvelope(parsed, defPath)
    return parsed
  }
  const mod = await import(pathToFileURL(defPath).href)
  const d = mod.default
  const instance = (typeof d === 'function') ? new d() : d
  assertSupportedPortableEnvelope(instance, defPath)
  return instance
}

function* enumerateEffects (effectsDir, filter) {
  for (const namespace of NAMESPACES) {
    const nsDir = join(effectsDir, namespace)
    if (!existsSync(nsDir)) continue
    for (const entry of readdirSync(nsDir).sort()) {
      const effectDir = join(nsDir, entry)
      if (!statSync(effectDir).isDirectory()) continue
      const jsonPath = join(effectDir, 'definition.json')
      const jsPath = join(effectDir, 'definition.js')
      const defPath = existsSync(jsonPath) ? jsonPath : jsPath
      if (!existsSync(defPath)) continue
      if (filter && `${namespace}/${entry}` !== filter) continue
      yield { namespace, name: entry, defPath }
    }
  }
}

async function main () {
  const { dryRun, filter } = parseCliArgs(process.argv.slice(2))

  // Reference engine root from NM_REFERENCE_ROOT (no default — no sibling assumed on clone).
  const referenceDir = referenceRoot()
  const effectsDir = join(referenceDir, 'shaders', 'effects')
  const entries = join(referenceDir, 'shaders/src/lang/migration-entries.js')
  const migration = existsSync(entries) ? await import(pathToFileURL(entries)) : null
  let validateEffectDefinition = null
  const validatorPath = join(referenceDir, 'shaders', 'src', 'runtime', 'effect-validator.js')
  if (existsSync(validatorPath)) {
    try {
      const validatorMod = await import(pathToFileURL(validatorPath).href)
      validateEffectDefinition = validatorMod.validateEffectDefinition || null
    } catch (err) {
      process.stderr.write(`[convert] WARNING: failed to load effect-validator.js: ${err?.message || err}\n`)
    }
  }
  const outDir = process.env.NM_OUT_DIR
    ? resolve(process.env.NM_OUT_DIR)
    : resolve(__dirname, '..', 'td', 'noisemaker', 'effects')

  // Bootstrap metadata — the `starter` flag is computed by the reference manifest
  // generator (shaders/scripts/generate-shader-manifest.mjs isStarterEffect) and is
  // the SINGLE SOURCE OF TRUTH (reference/02 §1.3 STARTER_OPS <- registerStarterOps).
  // We DO NOT re-derive it; we project it straight from shaders/effects/manifest.json,
  // keyed "<namespace>/<dirname>". The C# loader keys on the explicit `starter` field.
  const manifestPath = join(effectsDir, 'manifest.json')
  let manifest
  try {
    manifest = JSON.parse(readFileSync(manifestPath, 'utf8'))
  } catch (err) {
    process.stderr.write(`[convert] FATAL: cannot read manifest ${manifestPath} — ${err?.message || err}\n`)
    process.exit(1)
  }

  let failed = 0
  const errors = []
  const pending = []

  for (const { namespace, name, defPath } of enumerateEffects(effectsDir, filter)) {
    let instance
    try {
      instance = await loadInstance(defPath)
    } catch (err) {
      failed++
      errors.push(`${namespace}/${name}: import failed — ${err?.message || err}`)
      continue
    }
    if (!instance) {
      failed++
      errors.push(`${namespace}/${name}: no default export`)
      continue
    }
    if (validateEffectDefinition) {
      if (!instance.namespace) instance.namespace = namespace
      let target = instance
      if (instance.format === 'noisemaker-portable-effect') {
        const { format: _f, version: _v, starter: _s, capabilities: _c, includes: _i, ...rest } = instance
        if (rest.passes && !Array.isArray(rest.passes) && typeof rest.passes === 'object') {
          rest.passes = Object.entries(rest.passes).map(([pName, pass]) =>
            (pass && typeof pass === 'object' && pass.name === undefined ? { name: pName, ...pass } : pass)
          )
        }
        target = rest
      }
      const valErrors = validateEffectDefinition(target)
      if (valErrors.length > 0) {
        failed++
        errors.push(`${namespace}/${name}: validation failure — ${valErrors.join('; ')}`)
        continue
      }
    }
    const func = instance.func || name
    const def = convertEffect(instance, namespace, name, manifest, migration)
    const outNsDir = join(outDir, namespace)
    const outPath = join(outNsDir, `${func}.json`)
    pending.push({ namespace, name, func, outNsDir, outPath, content: JSON.stringify(def, null, 2) + '\n' })
  }

  if (failed > 0) {
    process.stderr.write(`\n[convert] converted ${pending.length} effect(s), ${failed} failed; aborting without writing.\n`)
    for (const e of errors) process.stderr.write(`  ! ${e}\n`)
    process.exit(1)
  }

  for (const item of pending) {
    if (!dryRun) {
      mkdirSync(item.outNsDir, { recursive: true })
      writeFileSync(item.outPath, item.content)
    }
    process.stderr.write(`[convert] ${item.namespace}/${item.name} -> Effects/${item.namespace}/${item.func}.json${dryRun ? ' (dry-run)' : ''}\n`)
  }

  process.stderr.write(`\n[convert] ${dryRun ? 'would write' : 'wrote'} ${pending.length} effect(s), 0 failed.\n`)
}

if (basename(process.argv[1] || '') === 'convert-definitions.mjs') {
  main().catch(err => {
    process.stderr.write(`[convert] FAILED: ${err?.stack || err?.message || JSON.stringify(err)}\n`)
    process.exit(1)
  })
}
