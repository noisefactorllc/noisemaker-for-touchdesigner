#!/usr/bin/env node
// batch-golden.mjs — render MANY golden frames in ONE browser session.
//
// Like export-and-render.mjs but loops over a manifest, reusing a single
// BrowserSession (avoids a ~10s Chromium launch per program). For each program it
// exports the normalized graph.json (via tools/export-graph.mjs) and renders the
// reference GPU output to <name>.golden.png at a fixed size/time.
//
// Usage:
//   node batch-golden.mjs <manifest> <outDir> [--size 256] [--time 0.25] [--backend webgl2]
// manifest: each non-empty line is "<name>\t<dslPath>" (\t or whitespace).
//
// See parity/export-and-render.mjs for the per-program driving rationale.

import { readFileSync, writeFileSync, mkdirSync, existsSync, readdirSync, statSync } from 'node:fs'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { dirname, resolve, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { referenceRoot } from '../tools/reference-root.mjs'
import { deflateSync } from 'node:zlib'

const __dirname = dirname(fileURLToPath(import.meta.url))
// Reference (golden) engine root from NM_REFERENCE_ROOT (no default — no sibling assumed on clone).
const REFERENCE_ROOT = referenceRoot()
const HARNESS = join(REFERENCE_ROOT, 'vendor', 'shade-mcp', 'harness', 'index.js')
const EXPORT_GRAPH = join(__dirname, '..', 'tools', 'export-graph.mjs')
const STATUS_TIMEOUT = 300000

function crc32 (buf) { let c = 0xffffffff; for (let i = 0; i < buf.length; i++) { c ^= buf[i]; for (let k = 0; k < 8; k++) c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1) } return (c ^ 0xffffffff) >>> 0 }
function pngChunk (type, data) { const len = Buffer.alloc(4); len.writeUInt32BE(data.length, 0); const body = Buffer.concat([Buffer.from(type, 'ascii'), data]); const crc = Buffer.alloc(4); crc.writeUInt32BE(crc32(body), 0); return Buffer.concat([len, body, crc]) }
function encodePng (w, h, rgba) { const sig = Buffer.from([0x89,0x50,0x4e,0x47,0x0d,0x0a,0x1a,0x0a]); const ihdr = Buffer.alloc(13); ihdr.writeUInt32BE(w,0); ihdr.writeUInt32BE(h,4); ihdr[8]=8; ihdr[9]=6; const raw = Buffer.alloc(h*(1+w*4)); for (let y=0;y<h;y++){ const di=y*(1+w*4); raw[di]=0; rgba.copy(raw, di+1, y*w*4, (y+1)*w*4) } return Buffer.concat([sig, pngChunk('IHDR', ihdr), pngChunk('IDAT', deflateSync(raw)), pngChunk('IEND', Buffer.alloc(0))]) }

// Golden provenance: a compare that fails should name the staging environment
// that rendered the golden it compared against. The reference commit and the
// exact browser build explain a deterministic golden divergence between two
// hosts faster than any metric table.
function referenceSha () {
  // A plain extracted reference tree has no .git of its own; rev-parse then
  // walks up and reports the PORT's commit, which is not provenance. Prefer
  // the explicit pin, and only trust rev-parse inside a reference that owns
  // its own repository.
  const pinned = process.env.NM_REFERENCE_SHA
  if (pinned && /^[0-9a-f]{40}$/.test(pinned)) return pinned
  if (existsSync(join(REFERENCE_ROOT, '.git'))) {
    const probe = spawnSync('git', ['-C', REFERENCE_ROOT, 'rev-parse', 'HEAD'], { encoding: 'utf8' })
    if (probe.status === 0 && /^[0-9a-f]{40}$/.test(probe.stdout.trim())) return probe.stdout.trim()
  }
  return null
}

function browserProvenance () {
  const harness = dirname(HARNESS)
  const script =
    "const p=require(require.resolve('playwright',{paths:[process.argv[1]]}));" +
    "try{console.log(p.chromium.executablePath())}catch(e){console.log('')}" +
    "(async()=>{try{const b=await p.chromium.launch({headless:true,args:['--disable-gpu-sandbox']});" +
    "console.log(await b.version());await b.close()}catch(e){console.log('unavailable')}})()"
  const probe = spawnSync(process.execPath, ['-e', script, harness], { encoding: 'utf8', timeout: 120000 })
  const lines = String(probe.stdout || '').trim().split('\n')
  return { executable: lines[0] || null, version: lines[1] || null }
}

// The git sha alone cannot identify an extracted reference tree (no .git).
// The digest covers the render-relevant surface: engine code, demo assets the
// harness serves, and the harness itself. Two staging environments that agree
// on this digest render the same golden; disagreement localizes the divergence.
function treeDigest (dirs) {
  const entries = []
  const walk = (dir, base) => {
    if (!existsSync(dir)) return
    for (const name of readdirSync(dir).sort()) {
      const full = join(dir, name)
      const rel = base ? base + '/' + name : name
      let st
      try { st = statSync(full) } catch { continue }
      if (st.isDirectory()) { walk(full, rel); continue }
      const h = createHash('sha256'); h.update(readFileSync(full))
      entries.push(rel + ' ' + h.digest('hex'))
    }
  }
  for (const d of dirs) walk(join(REFERENCE_ROOT, d), d)
  const h = createHash('sha256'); h.update(entries.join('\n'))
  return { digest: h.digest('hex'), files: entries.length }
}

function goldenProvenance (o) {
  return {
    reference_sha: referenceSha(),
    reference_content: treeDigest(['shaders', 'demo', 'vendor/shade-mcp/harness']),
    reference_dirs: treeDigests(['shaders/src/runtime', 'shaders/src', 'shaders/effects', 'demo', 'vendor/shade-mcp/harness']),
    browser: browserProvenance(),
    size: o.size, time: o.time, frames: o.frames, timestep: o.timestep,
  }
}

// Per-directory digests: one native attempt then names WHICH subtree of the
// reference tree differs, instead of only proving that some file does.
function treeDigests (dirs) {
  const out = {}
  for (const d of dirs) {
    const entries = []
    const walk = (dir, base) => {
      if (!existsSync(dir)) return
      for (const name of readdirSync(dir).sort()) {
        const full = join(dir, name)
        const rel = base ? base + '/' + name : name
        let st
        try { st = statSync(full) } catch { continue }
        if (st.isDirectory()) { walk(full, rel); continue }
        const h = createHash('sha256'); h.update(readFileSync(full))
        entries.push(rel + ' ' + h.digest('hex'))
      }
    }
    walk(join(REFERENCE_ROOT, d), d)
    const h = createHash('sha256'); h.update(entries.join('\n'))
    out[d] = { digest: h.digest('hex'), files: entries.length }
  }
  return out
}

function parseArgs (argv) {
  const o = { size: 256, time: 0.25, backend: 'webgl2', frames: 8, timestep: 0 }; const pos = []
  for (let i = 0; i < argv.length; i++) { const a = argv[i]
    if (a === '--size') o.size = parseInt(argv[++i], 10)
    else if (a === '--time') o.time = parseFloat(argv[++i])
    else if (a === '--backend') o.backend = argv[++i]
    else if (a === '--frames') o.frames = parseInt(argv[++i], 10)
    else if (a === '--timestep') o.timestep = parseFloat(argv[++i])
    else if (a === '--veltex') o.veltex = argv[++i]   // read this surface's raw float32 (velocity .rg) instead of comparing the display
    else if (a === '--veldump') o.veldump = argv[++i] // path to write the raw float32 rgba
    else pos.push(a) }
  o.manifest = pos[0]; o.outDir = pos[1]; return o
}

// Drive the demo to load one DSL and read back o0 as linear-quantised RGBA8 top-down.
async function renderOne (page, dsl, size, time, lastId, frames, timestep, veltex, graph, bindings, bundle) {
  const baselineId = lastId
  const effects = graph.passes.filter(p => p.namespace && p.func).map(p => p.namespace + '/' + p.func)
  // Use the demo's dependency resolver without asking for live microphone or MIDI devices.
  await page.evaluate(async ({ dsl, effects, bundle, size }) => {
    let r = window.__noisemakerCanvasRenderer
    window.__noisemakerSetPaused(true)
    r.stop()
    if (bundle) {
      // The page receives plain data. Restore the renderer's lifecycle methods.
      const { Effect } = await import('/shaders/src/runtime/effect.js')
      const canvas = document.createElement('canvas')
      canvas.width = canvas.height = size
      const CanvasRenderer = r.constructor
      r = new CanvasRenderer({
        canvas, width: size, height: size, basePath: '/shaders', preferWebGPU: false,
        legacyShadersProvider: { '1': {
          manifest: bundle.manifest,
          loadEffect (id) {
            if (!Object.hasOwn(bundle.effects, id)) throw new Error('Missing host effect: ' + id)
            return new Effect(bundle.effects[id])
          }
        } }
      })
      await r.loadManifest()
      window.__noisemakerCanvasRenderer = r
    } else {
      const { extractEffectNamesFromDsl } = await import('./lib/demo-ui.js')
      const names = extractEffectNamesFromDsl(dsl, r.manifest).map(e => e.effectId)
      const ids = [...new Set([...names, ...effects])].filter(id => r.manifest[id] && !r.loadedEffects.has(id))
      if (ids.length) await r.loadEffects(ids)
    }
    await r.compile(dsl)
    if (!r.pipeline?.graph || r.pipeline.isCompiling) throw new Error('DSL did not compile')
    if (bundle && r.pipeline.graph.shaders !== '1') throw new Error('Renderer did not select shaders 1')
    window.__noisemakerRenderingPipeline = r.pipeline
    window.__nmExpectedGraph = r.pipeline.graph
  }, { dsl, effects, bundle, size })
  await page.waitForFunction((base) => {
    const p = window.__noisemakerRenderingPipeline
    if (!(p && p.graph === window.__nmExpectedGraph && p.graph.id !== base && p.isCompiling === false)) return false
    if (window.__nmStableId === p.graph.id) return true
    window.__nmStableId = p.graph.id
    return false
  }, baselineId, { timeout: STATUS_TIMEOUT })
  // DETERMINISM STEP 1 — STOP the free-running RAF loop. The demo starts an
  // animation loop on load and on every recompile; while it runs it advances the
  // pipeline (frameIndex/lastTime + every state/feedback surface) an unknown
  // number of times before we get control. setPaused(true) calls renderer.stop(),
  // cancelling the RAF so nothing can advance the sim behind our back.
  await page.evaluate(() => { if (window.__noisemakerSetPaused) window.__noisemakerSetPaused(true) })
  await page.evaluate((sz) => {
    const r = window.__noisemakerCanvasRenderer; const p = window.__noisemakerRenderingPipeline
    if (r && r.canvas) { r.canvas.width = sz; r.canvas.height = sz; if (r.canvas.style){ r.canvas.style.width = sz+'px'; r.canvas.style.height = sz+'px' } }
    if (p && typeof p.resize === 'function') p.resize(sz, sz)
  }, size)
  // DETERMINISM STEP 2 — render EXACTLY `frames` from a CLEAN, ZEROED state,
  // matching the Unity side (NMParityRunner.BuildAndRender: fresh NMPipeline,
  // Init, then exactly 8 Render(0.25) from a zeroed pipeline). We cannot create a
  // fresh JS pipeline per effect cheaply, so we reproduce the same starting
  // conditions on the existing pipeline:
  //   (a) zero EVERY surface (read AND write) — o0-o7, feedback, and the state/
  //       trail surfaces sims & agents persist across frames (navierStokes,
  //       reactionDiffusion, convolutionFeedback, feedback, points/flow trails).
  //       After resize the demo may already have rendered the new graph once
  //       (recompile path reuses the pipeline and its surfaces), so the surfaces
  //       are NOT guaranteed zero — clear them explicitly.
  //   (b) reset frameIndex/lastTime so `frame` and deltaTime start identical
  //       to a freshly-Init'd pipeline (frame N is then reproducible).
  // Together these make the golden the SAME clean N-frames-from-zero render the
  // Unity side does, and removes the warm-up pollution + cross-effect leakage that
  // made stateful goldens bimodal.
  await page.evaluate(async ({ t, frames, ts, bindings, stepped }) => {
    const p = window.__noisemakerRenderingPipeline
    if (window.__noisemakerSetPausedTime) window.__noisemakerSetPausedTime(t)
    if (p) {
      // Zero EVERY GPU texture, not just the double-buffered surfaces. Iterative
      // sims keep their state in a graph texture that is NOT a pipeline surface:
      // reactionDiffusion's field lives in `global_rd_state` / `node_*` textures
      // (created by recreateTextures, absent from p.surfaces). The free-running
      // RAF warms that texture ~40 frames before we get control, and clearing
      // only p.surfaces left it polluted — so the "clean" render actually
      // continued from a partially-converged field whose exact frame count
      // varied run-to-run, bifurcating the chaotic Gray-Scott pattern (the
      // bimodal golden). A freshly-Init'd Unity pipeline starts with every
      // texture zeroed; reproduce that by clearing the whole backend registry.
      const backend = p.backend
      await p.whenAsyncInitsSettled?.()
      const overlays = new Set(p.graph.passes.flatMap(pass => pass.inputs?.overlayTex ? [pass.inputs.overlayTex] : []))
      if (backend?.textures && typeof backend.clearTexture === 'function') {
        for (const texId of backend.textures.keys()) if (!overlays.has(texId)) backend.clearTexture(texId)
      }
      // Restore the canonical ping-pong orientation for double-buffered surfaces.
      // clearSurface/clearTexture zero the physical buffers, but the read/write
      // POINTERS may be swapped from prior rendering. A freshly-Init'd pipeline
      // always has read=global_<name>_read / write=global_<name>_write; restore
      // that exact orientation so frame 0 is byte-reproducible.
      if (p.surfaces) {
        for (const [name, surface] of p.surfaces.entries()) {
          const readId = `global_${name}_read`
          const writeId = `global_${name}_write`
          // Only normalize double-buffered surfaces (o0-o7, state, feedback).
          // Mesh surfaces have no read/write pair; leave them untouched.
          if (backend?.textures?.get?.(readId) && backend?.textures?.get?.(writeId)) {
            surface.read = readId
            surface.write = writeId
          }
        }
      }
      // Reset the frame/time accumulators to a freshly-Init'd state. A fresh
      // pipeline has frameIndex=0 and lastTime=0; with lastTime=0 the first
      // render() computes deltaTime=0 (the `lastTime>0` guard), and every later
      // frame is at the same fixed `time`, so deltaTime stays 0 throughout —
      // identical to the Unity 8×Render(0.25)-from-zero contract.
      p.resetSimulation?.()
      p.frameIndex = 0
      p.lastTime = 0
      const declared = new Set(p.graph.passes.flatMap(pass => Object.values(pass.inputs || {})))
      for (const [binding, spec] of Object.entries(bindings)) {
        if (!declared.has(binding)) throw new Error('undeclared fixture input: ' + binding)
        const pixels = new Float32Array(spec.pixels)
        if (pixels.length !== 4 * spec.width * spec.height || !pixels.every(Number.isFinite)) throw new Error('bad input: ' + binding)
        const surface = /^global_(o[0-9]+)$/.exec(binding)
        if (surface) {
          const { read, write } = p.surfaces.get(surface[1])
          for (const id of [read, write]) backend.uploadDataTexture(id, pixels, spec.width, spec.height)
        } else {
          backend.uploadDataTexture(binding, pixels, spec.width, spec.height)
        }
        const media = /^imageTex_step_([0-9]+)$/.exec(binding)
        if (media) window.__noisemakerCanvasRenderer.applyStepParameterValues({
          ['step_' + media[1]]: { imageSize: [spec.width, spec.height] }
        })
        if (binding === 'midiNoteGrid') p.externalState.midi = { noteGrid: pixels, updateNoteGrid () {} }
      }
    }
    const r = window.__noisemakerCanvasRenderer
    // ts>0 ADVANCES time per frame (animated input — reproduces the live demo's
    // normalized=(Time.time/dur)%1); ts=0 keeps the fixed-time deterministic render.
    for (let i = 0; i < frames; i++) {
      const tt = ts > 0 ? (t + i * ts) % 1 : t
      if (p && p.render) p.render(tt)
      else if (r && r.render) r.render(tt)
      if (stepped && (!p.hasSimulation || p.clock.stepSize !== ts ||
          p.lastClockResult?.steps.length !== 1 || p.clock.stepsSinceStart !== i + 1)) {
        throw new Error('Expected one simulation step at render ' + (i + 1))
      }
    }
  }, { t: time, frames, ts: timestep, bindings, stepped: Boolean(process.env.NM_TD_INPUTS) && timestep > 0 })
  const result = await page.evaluate(() => {
    const pipeline = window.__noisemakerRenderingPipeline
    const gl = pipeline?.backend?.gl
    const surface = pipeline?.surfaces?.get(pipeline?.graph?.renderSurface || 'o0')
    if (!gl || !surface) return { error: 'no GL surface' }
    const info = pipeline.backend.textures?.get(surface.read)
    if (!info?.handle) return { error: 'no texture handle' }
    const { handle, width, height, glFormat } = info
    const fbo = gl.createFramebuffer(); gl.bindFramebuffer(gl.FRAMEBUFFER, fbo)
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, handle, 0)
    if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) { gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.deleteFramebuffer(fbo); return { error: 'FBO incomplete' } }
    const canFloat = !!(gl.getExtension('EXT_color_buffer_float') || gl.getExtension('WEBGL_color_buffer_float'))
    const isFloat = glFormat?.type === gl.HALF_FLOAT || glFormat?.type === gl.FLOAT
    gl.finish(); let rgba8
    if (isFloat && canFloat) { const buf = new Float32Array(width*height*4); gl.readPixels(0,0,width,height,gl.RGBA,gl.FLOAT,buf); rgba8 = new Array(width*height*4); for (let i=0;i<buf.length;i++) rgba8[i]=Math.max(0,Math.min(255,Math.round(buf[i]*255))) }
    else { const buf = new Uint8Array(width*height*4); gl.readPixels(0,0,width,height,gl.RGBA,gl.UNSIGNED_BYTE,buf); rgba8 = Array.from(buf) }
    gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.deleteFramebuffer(fbo)
    return { width, height, pixels: rgba8, graphId: pipeline.graph.id }
  })
  if (result.error) throw new Error('readback: ' + result.error)
  const { width, height, pixels } = result
  const topDown = Buffer.alloc(width*height*4)
  for (let y=0;y<height;y++) for (let x=0;x<width;x++) { const s=((height-1-y)*width+x)*4, d=(y*width+x)*4; topDown[d]=pixels[s]; topDown[d+1]=pixels[s+1]; topDown[d+2]=pixels[s+2]; topDown[d+3]=pixels[s+3] }

  // VELOCITY READBACK: read a named state surface's RAW float32 (.rg = velocity) for
  // frame-by-frame comparison vs the C# port (the dye display hides the velocity field).
  let vel = null
  if (veltex) {
    vel = await page.evaluate((name) => {
      const pipeline = window.__noisemakerRenderingPipeline
      const gl = pipeline?.backend?.gl
      const surface = pipeline?.surfaces?.get(name)
      if (!gl || !surface) return { error: 'no surface ' + name }
      const info = pipeline.backend.textures?.get(surface.read)
      if (!info?.handle) return { error: 'no handle for ' + surface.read }
      const { handle, width, height } = info
      const fbo = gl.createFramebuffer(); gl.bindFramebuffer(gl.FRAMEBUFFER, fbo)
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, handle, 0)
      if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) { gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.deleteFramebuffer(fbo); return { error: 'FBO incomplete' } }
      const buf = new Float32Array(width*height*4)
      gl.finish(); gl.readPixels(0,0,width,height,gl.RGBA,gl.FLOAT,buf)
      gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.deleteFramebuffer(fbo)
      let maxMag=0, sumMag=0
      for (let i=0;i<width*height;i++){ const m=Math.hypot(buf[i*4],buf[i*4+1]); if(m>maxMag)maxMag=m; sumMag+=m }
      return { width, height, floats: Array.from(buf), maxMag, meanMag: sumMag/(width*height) }
    }, veltex)
  }
  return { png: encodePng(width, height, topDown), graphId: result.graphId, vel }
}

async function main () {
  const o = parseArgs(process.argv.slice(2))
  if (!o.manifest || !o.outDir) { process.stderr.write('usage: node batch-golden.mjs <manifest> <outDir> [--size N] [--time T]\n'); process.exit(2) }
  mkdirSync(o.outDir, { recursive: true })
  const items = readFileSync(o.manifest, 'utf8').split('\n').map(l => l.trim()).filter(l => l && !l.startsWith('#'))
    .map(l => { const p = l.split(/\s+/); return { name: p[0], dslPath: p[1] } })

  const inputRoot = process.env.NM_TD_INPUTS
  const coverage = inputRoot ? JSON.parse(readFileSync(join(inputRoot, 'coverage.json'), 'utf8')) : {}
  const { exportGraph, exportLegacyGraph } = await import(pathToFileURL(EXPORT_GRAPH).href)
  const archive = process.env.NM_TD_LEGACY_EDITION

  process.env.SHADE_VIEWER_ROOT = REFERENCE_ROOT
  process.env.SHADE_VIEWER_PATH = '/demo/shaders/'
  process.env.SHADE_EFFECTS_DIR = join(REFERENCE_ROOT, 'shaders', 'effects')
  process.env.SHADE_GLOBALS_PREFIX = '__noisemaker'
  process.env.SHADE_HEADLESS = process.env.SHADE_HEADLESS ?? '1'
  const { ensureFreeHarnessPort } = await import(new URL('./harness-port.mjs', import.meta.url).href)
  await ensureFreeHarnessPort()
  const { BrowserSession } = await import(pathToFileURL(HARNESS).href)
  const provenance = goldenProvenance(o)
  const session = new BrowserSession({ backend: o.backend })
  let ok = 0, fail = 0
  try {
    await session.setup(); const page = session.page; await session.setBackend(o.backend)
    await page.setViewportSize({ width: o.size, height: o.size })
    await page.waitForFunction(() => !!window.__noisemakerRenderingPipeline && !!document.getElementById('dsl-editor'), { timeout: STATUS_TIMEOUT })
    let lastId = await page.evaluate(() => window.__noisemakerRenderingPipeline?.graph?.id ?? null)
    let firstItem = true
    for (const it of items) {
      try {
        // DETERMINISM: a reused browser session leaks uninitialized GPU texture
        // content from the previous effect into the next. Stateless effects that
        // sample an uncleared internal/feedback buffer (e.g. moodscape, fractal,
        // shape, kaleido) then render ORDER-DEPENDENT output — the golden depends
        // on what was drawn before it, not just the effect. Reloading the page
        // between effects drops the WebGL context so every effect renders from a
        // clean (zero-initialized) texture state, matching the port's per-effect
        // isolation (NMParityRunner renders each graph fresh). The first effect
        // already starts clean from session.setup, so only reload thereafter.
        if (!firstItem) {
          await page.reload({ waitUntil: 'load' })
          await page.waitForFunction(() => !!window.__noisemakerRenderingPipeline && !!document.getElementById('dsl-editor'), { timeout: STATUS_TIMEOUT })
          await page.setViewportSize({ width: o.size, height: o.size })
          lastId = await page.evaluate(() => window.__noisemakerRenderingPipeline?.graph?.id ?? null)
        }
        firstItem = false
        const dsl = readFileSync(it.dslPath, 'utf8')
        // graph.json (no browser needed; uses the reference compiler).
        let graph, bundle
        try {
          if (archive) ({ graph, bundle } = await exportLegacyGraph(dsl, archive))
          else graph = await exportGraph(dsl)
          writeFileSync(join(o.outDir, `${it.name}.graph.json`), JSON.stringify(graph, null, 2) + '\n')
        } catch (e) { process.stderr.write(`[batch] ${it.name} GRAPH-FAIL ${e?.message || e}\n`); fail++; continue }
        const { png, graphId, vel } = await renderOne(page, dsl, o.size, o.time, lastId, o.frames, o.timestep, o.veltex, graph, coverage[it.name]?.bindings ?? {}, bundle)
        lastId = graphId
        writeFileSync(join(o.outDir, `${it.name}.golden.png`), png)
        const dslSha = createHash('sha256').update(dsl).digest('hex')
        writeFileSync(join(o.outDir, `${it.name}.golden.json`), JSON.stringify({ ...provenance, dsl_sha256: dslSha }, null, 2) + '\n')
        if (vel) {
          if (vel.error) process.stderr.write(`[batch] ${it.name} VEL-FAIL ${vel.error}\n`)
          else {
            process.stdout.write(`[vel] ${it.name} ${vel.width}x${vel.height} maxVelMag=${vel.maxMag.toPrecision(6)} meanVelMag=${vel.meanMag.toPrecision(6)}\n`)
            if (o.veldump) { const f = new Float32Array(vel.floats); writeFileSync(o.veldump, Buffer.from(f.buffer)) }
          }
        }
        process.stdout.write(`OK ${it.name}\n`); ok++
      } catch (e) { process.stderr.write(`[batch] ${it.name} GOLDEN-FAIL ${e?.message || e}\n`); fail++ }
    }
  } finally { await session.teardown() }
  process.stdout.write(`[batch-golden] ${ok} ok, ${fail} fail\n`)
  if (fail > 0) process.exitCode = 1
}
main().catch(e => { process.stderr.write(`[batch-golden] FATAL ${e?.stack || e}\n`); process.exit(1) })
