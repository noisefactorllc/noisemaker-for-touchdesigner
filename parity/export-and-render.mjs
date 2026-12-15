#!/usr/bin/env node
// export-and-render.mjs — GOLDEN renderer for a parity program.
//
// For one DSL program this:
//   1. exports the normalized render-graph JSON (via tools/export-graph.mjs), and
//   2. renders the reference GPU output to a GOLDEN PNG at a FIXED
//      width/height/seed/frame using the vendored shade-mcp Playwright harness
//      (BrowserSession driving the demo viewer at /demo/shaders/).
//
// The seed is encoded in the DSL itself (e.g. `noise(seed=1)`), so determinism is
// owned by the program. Time is a NORMALIZED 0..1 value (reference/04 §6); we PAUSE
// the demo and pin paused-time, so the capture is a single deterministic frame
// independent of wall clock / FPS.
//
// Default capture: 256x256, time 0.25 (matches scripts/image_regression.py).
//
// We do NOT use the high-level runDslProgram()/renderEffectFrame() helpers because
// neither combines (DSL load) + (paused fixed time) + (deterministic float
// readback of o0). Instead we open a BrowserSession and drive session.page
// directly, reusing the exact viewer hooks those helpers use (DEFAULT viewer
// globals are prefixed __noisemaker — see .mcp.json SHADE_GLOBALS_PREFIX).
//
// Usage:
//   node export-and-render.mjs <program.dsl> <outDir> [--time 0.25] [--size 256] \
//        [--backend webgl2|webgpu]
//
// Writes  <outDir>/<programName>.golden.png  and  <outDir>/<programName>.graph.json
//
// Prereqs: Node, Playwright + a system Chrome (the harness launches chromium),
// and the upstream Noisemaker engine reachable via NM_REFERENCE_ROOT (its shaders/, demo/).
// See parity/README.md.

import { readFileSync, writeFileSync, mkdirSync, existsSync, readdirSync, statSync, renameSync, chmodSync, realpathSync } from 'node:fs'
import { dirname, resolve, basename, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { spawnSync } from 'node:child_process'
import { homedir } from 'node:os'
import { createHash } from 'node:crypto'
import { referenceRoot } from '../tools/reference-root.mjs'

const __dirname = dirname(fileURLToPath(import.meta.url))
// Reference (golden) engine root from NM_REFERENCE_ROOT (no default — no sibling assumed on clone).
const REFERENCE_ROOT = referenceRoot()

const HARNESS = join(REFERENCE_ROOT, 'vendor', 'shade-mcp', 'harness', 'index.js')
const EXPORT_GRAPH = join(__dirname, '..', 'tools', 'export-graph.mjs')

// The reference's harness needs the browser build its own Playwright version
// pins. A native runner can resolve a different Playwright (a stale tree above
// the reference) or hold a browser cache entry whose real binary is missing, so
// the golden render dies at launch with an opaque exec error. A checkout reference
// launches from a checkout-local cache this script verified itself: probe a launch from the
// managed cache, install the reference's browser into it when needed, and point
// Playwright at it before the harness imports Playwright (the cache resolves at
// import time). Verification stays strict: this only provisions the same pinned
// browser, and a probe or install that still cannot launch fails the render.
// A verified archive does not use this cache (see ensureReferenceBrowser).
const BROWSER_CACHE = join(__dirname, 'out', 'browsers-' + process.platform)

function probeChromium (browsersPath) {
  const harness = join(REFERENCE_ROOT, 'vendor', 'shade-mcp', 'harness')
  const env = browsersPath
    ? { ...process.env, PLAYWRIGHT_BROWSERS_PATH: browsersPath }
    : process.env
  const probe = spawnSync(process.execPath, ['-e',
    "const p=require(require.resolve('playwright',{paths:[process.argv[1]]}));" +
    "(async()=>{try{const b=await p.chromium.launch({headless:true," +
    "args:['--disable-gpu-sandbox']});await b.close();" +
    "process.stdout.write('true')}catch(e){process.stdout.write('false')}})()",
    harness], { env, encoding: 'utf8', timeout: 300000 })
  return probe.status === 0 && String(probe.stdout).trim() === 'true'
}

function runInstaller (argv, env) {
  // A filtering proxy can re-sign the connection; retry once with the operating
  // system's own trust anchors, the same retry scripts/parity-summary applies.
  const caBundles = ['/etc/ssl/cert.pem', '/etc/ssl/certs/ca-certificates.crt']
  for (let attempt = 0; attempt < 2; attempt++) {
    const merged = { ...env }
    if (attempt === 1) {
      const bundle = caBundles.find(f => existsSync(f))
      if (!bundle) break
      merged.NODE_EXTRA_CA_CERTS = bundle
    }
    const result = spawnSync(argv[0], argv.slice(1), { env: merged, stdio: 'inherit' })
    if (result.status === 0) return true
  }
  return false
}

// The Playwright CLI that installs a checkout reference's browser.
function referencePlaywrightCli () {
  let cli = join(REFERENCE_ROOT, 'node_modules', 'playwright-core', 'cli.js')
  if (!existsSync(cli)) {
    // The reference's dependencies are missing; the harness cannot resolve its
    // playwright import either. Install them exactly like scripts/parity-summary.
    if (!runInstaller(['npm', 'ci', '--prefix', REFERENCE_ROOT, '--ignore-scripts', '--no-audit', '--no-fund'], process.env)) {
      throw new Error('npm ci in the reference failed; the reference checkout has no playwright to install its browser (' + REFERENCE_ROOT + ')')
    }
    cli = join(REFERENCE_ROOT, 'node_modules', 'playwright-core', 'cli.js')
    if (!existsSync(cli)) {
      throw new Error('the reference checkout has no playwright CLI to install its browser (' + REFERENCE_ROOT + ')')
    }
  }
  return cli
}

function installReferenceBrowser (cache) {
  const cli = referencePlaywrightCli()
  mkdirSync(cache, { recursive: true })
  if (!runInstaller([process.execPath, cli, 'install', 'chromium'], { ...process.env, PLAYWRIGHT_BROWSERS_PATH: cache })) {
    throw new Error('the reference browser install failed (cache ' + cache + ')')
  }
  wrapBrowserForProxy(cache)
  if (!probeChromium(cache)) {
    throw new Error('the reference browser did not launch from the managed cache (cache ' + cache + ')')
  }
  process.env.PLAYWRIGHT_BROWSERS_PATH = cache
}

// A sandboxed browser cache launches its browsers through the filtering proxy
// with a --proxy-server argument carried by small wrapper scripts around the
// real binaries. A fresh download into the managed cache launches bare, and the
// demo viewer's stylesheet and UI module fetches then fail on the proxy's
// re-signed TLS chain. Copy the proxy argument from an existing wrapper in the
// shared caches and wrap the downloaded binaries the same way, so the managed
// cache launches exactly like the shared one. With no wrapper to copy from
// (an unsandboxed host) the download launches bare, as before.
const BROWSER_BINARIES = ['chrome-headless-shell', 'Google Chrome for Testing', 'chrome']

function proxyArgumentFromShims () {
  const home = homedir()
  const bases = [process.env.PLAYWRIGHT_BROWSERS_PATH,
    join(home, 'Library', 'Caches', 'ms-playwright'),
    join(home, '.cache', 'ms-playwright')].filter(Boolean)
  for (const base of bases) {
    let entries
    try { entries = readdirSync(base) } catch { continue }
    for (const entry of entries) {
      if (!entry.startsWith('chromium')) continue
      for (const name of BROWSER_BINARIES) {
        const candidate = findFile(join(base, entry), name, 3)
        if (!candidate) continue
        try {
          const text = readFileSync(candidate, 'utf8')
          if (text.length < 4096 && text.startsWith('#!')) {
            const match = text.match(/--proxy-server=(\S+)/)
            if (match) return match[1]
          }
        } catch { /* not readable; keep looking */ }
      }
    }
  }
  return null
}

function findFile (dir, name, depth) {
  if (depth < 0) return null
  let entries
  try { entries = readdirSync(dir, { withFileTypes: true }) } catch { return null }
  for (const entry of entries) {
    const full = join(dir, entry.name)
    if (entry.isFile() && entry.name === name) return full
    if (entry.isDirectory()) {
      const found = findFile(full, name, depth - 1)
      if (found) return found
    }
  }
  return null
}

function wrapBrowserForProxy (cache) {
  const proxy = proxyArgumentFromShims()
  if (!proxy) return
  let entries
  try { entries = readdirSync(cache, { withFileTypes: true }) } catch { return }
  for (const entry of entries) {
    if (!entry.isDirectory() || !entry.name.startsWith('chromium')) continue
    for (const name of BROWSER_BINARIES) {
      const binary = findFile(join(cache, entry.name), name, 3)
      if (!binary) continue
      const stats = statSync(binary)
      if (stats.size < 4096) continue // already a wrapper
      const real = binary + '.real'
      renameSync(binary, real)
      writeFileSync(binary, '#!/bin/sh\nexec ' + JSON.stringify(real) +
        ' --proxy-server=' + proxy + ' "$@"\n')
      chmodSync(binary, 0o755)
    }
  }
}

// A verified archive (NM_REFERENCE_OBJECT_STORE) is checked again after the render,
// so nothing may be installed into it, and nothing is downloaded into the checkout:
// its dependencies and browser must already be available outside both, as
// scripts/parity-summary requires. Launch that browser from the cache the
// environment names (the default cache when PLAYWRIGHT_BROWSERS_PATH is unset),
// and fail before any download when it does not launch.
export function ensureReferenceBrowser (cache = BROWSER_CACHE) {
  if (process.env.NM_REFERENCE_OBJECT_STORE) {
    if (!probeChromium(process.env.PLAYWRIGHT_BROWSERS_PATH)) {
      throw new Error('verified archives require ready external dependencies and browser: the reference browser does not launch, and nothing is downloaded for a verified archive')
    }
    return
  }
  if (probeChromium(cache)) {
    process.env.PLAYWRIGHT_BROWSERS_PATH = cache
    return
  }
  installReferenceBrowser(cache)
}

// Self-contained PNG encoder (Node built-in zlib only) so the harness has NO
// external npm dependency (pngjs is a reference devDep that may not be installed).
// Encodes a top-down RGBA8 buffer (row 0 = top) as a non-interlaced PNG.
import { deflateSync } from 'node:zlib'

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
  const harness = dirname(join(REFERENCE_ROOT, 'vendor', 'shade-mcp', 'harness', 'index.js'))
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

function goldenProvenance (opts) {
  return {
    reference_sha: referenceSha(),
    reference_content: treeDigest(['shaders', 'demo', 'vendor/shade-mcp/harness']),
    reference_dirs: treeDigests(['shaders/src/runtime', 'shaders/src', 'shaders/effects', 'demo', 'vendor/shade-mcp/harness']),
    browser: browserProvenance(),
    size: opts.width, time: opts.time, backend: opts.backend,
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

function crc32 (buf) {
  let c = 0xffffffff
  for (let i = 0; i < buf.length; i++) {
    c ^= buf[i]
    for (let k = 0; k < 8; k++) c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1)
  }
  return (c ^ 0xffffffff) >>> 0
}

function pngChunk (type, data) {
  const len = Buffer.alloc(4); len.writeUInt32BE(data.length, 0)
  const typeBuf = Buffer.from(type, 'ascii')
  const body = Buffer.concat([typeBuf, data])
  const crc = Buffer.alloc(4); crc.writeUInt32BE(crc32(body), 0)
  return Buffer.concat([len, body, crc])
}

// rgbaTopDown: Uint8 length width*height*4, row 0 = top.
function encodePng (width, height, rgbaTopDown) {
  const sig = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])
  const ihdr = Buffer.alloc(13)
  ihdr.writeUInt32BE(width, 0)
  ihdr.writeUInt32BE(height, 4)
  ihdr[8] = 8   // bit depth
  ihdr[9] = 6   // color type RGBA
  ihdr[10] = 0  // compression
  ihdr[11] = 0  // filter
  ihdr[12] = 0  // interlace
  // Filtered scanlines: each row prefixed with filter byte 0 (None).
  const raw = Buffer.alloc(height * (1 + width * 4))
  for (let y = 0; y < height; y++) {
    const di = y * (1 + width * 4)
    raw[di] = 0
    rgbaTopDown.copy(raw, di + 1, y * width * 4, (y + 1) * width * 4)
  }
  const idat = deflateSync(raw)
  return Buffer.concat([
    sig,
    pngChunk('IHDR', ihdr),
    pngChunk('IDAT', idat),
    pngChunk('IEND', Buffer.alloc(0))
  ])
}

// Viewer wiring — matches .mcp.json (SHADE_VIEWER_ROOT='.', VIEWER_PATH,
// GLOBALS_PREFIX). The harness reads SHADE_* env, so we set them here.
const VIEWER_ROOT = REFERENCE_ROOT
const VIEWER_PATH = '/demo/shaders/'
const EFFECTS_DIR = join(REFERENCE_ROOT, 'shaders', 'effects')
const GLOBALS_PREFIX = '__noisemaker'
const STATUS_TIMEOUT = 300000

function parseArgs (argv) {
  const opts = { time: 0.25, width: 256, height: 256, backend: 'webgl2', cubemap: false }
  const pos = []
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i]
    if (a === '--time') opts.time = parseFloat(argv[++i])
    else if (a === '--size') {
      const m = /^(\d+)x(\d+)$/.exec(argv[++i])
      if (m) { opts.width = parseInt(m[1], 10); opts.height = parseInt(m[2], 10) }
      else opts.width = opts.height = parseInt(argv[i], 10)
    } else if (a === '--backend') opts.backend = argv[++i]
    else if (a === '--cubemap') opts.cubemap = true   // bake 6 cube faces via pipeline.renderCubemap
    else pos.push(a)
  }
  opts.size = opts.width
  opts.programPath = pos[0]
  opts.outDir = pos[1]
  return opts
}

// Decode the demo's data:image/png;base64 URI to a Buffer.
function dataUriToBuffer (uri) {
  const comma = uri.indexOf(',')
  return Buffer.from(uri.slice(comma + 1), 'base64')
}

async function main () {
  const opts = parseArgs(process.argv.slice(2))
  if (!opts.programPath || !opts.outDir) {
    process.stderr.write('usage: node export-and-render.mjs <program.dsl> <outDir> ' +
      '[--time 0.25] [--size 256] [--backend webgl2|webgpu]\n')
    process.exit(2)
  }

  const dsl = readFileSync(opts.programPath, 'utf8')
  const programName = basename(opts.programPath).replace(/\.dsl$/, '')
  mkdirSync(opts.outDir, { recursive: true })

  // ---- 1. Export the normalized graph JSON (no browser needed) -------------
  const { exportGraph } = await import(pathToFileURL(EXPORT_GRAPH).href)
  const graph = await exportGraph(dsl)
  const graphPath = join(opts.outDir, `${programName}.graph.json`)
  writeFileSync(graphPath, JSON.stringify(graph, null, 2) + '\n')
  process.stderr.write(`[parity] wrote ${graphPath}\n`)

  // ---- 2. Render the golden frame via the Playwright harness ---------------
  // Configure the harness via SHADE_* env (read by BrowserSession.getConfig()).
  process.env.SHADE_VIEWER_ROOT = VIEWER_ROOT
  process.env.SHADE_VIEWER_PATH = VIEWER_PATH
  process.env.SHADE_EFFECTS_DIR = EFFECTS_DIR
  process.env.SHADE_GLOBALS_PREFIX = GLOBALS_PREFIX
  process.env.SHADE_HEADLESS = process.env.SHADE_HEADLESS ?? '1'

  // Provision the reference's browser before the harness imports Playwright:
  // Playwright resolves its browser cache at import time, so a cache repaired
  // after the import would not reach the launch.
  ensureReferenceBrowser()
  const harness = await (async () => {
    const { ensureFreeHarnessPort } = await import(new URL('./harness-port.mjs', import.meta.url).href)
    await ensureFreeHarnessPort()
    return import(pathToFileURL(HARNESS).href)
  })()
  const { BrowserSession } = harness

  const session = new BrowserSession({ backend: opts.backend })
  let pngBuffer
  try {
    await session.setup()
    const page = session.page
    await session.setBackend(opts.backend)
    const globals = session.globals

    await page.setViewportSize({ width: opts.width, height: opts.height })

    // Wait for the demo's initial pipeline + DSL editor to be ready (the demo
    // boots with a default effect; __noisemakerRenderingPipeline is set then).
    await page.waitForFunction(() => !!window.__noisemakerRenderingPipeline &&
      !!document.getElementById('dsl-editor') && !!document.getElementById('dsl-run-btn'),
    { timeout: STATUS_TIMEOUT })

    // Load OUR DSL via the editor + run button, then wait for the pipeline's
    // graph to actually SWAP to our program (graph.id change). Polling only the
    // status text races the default-effect "compiled" message and reads the
    // wrong surface (the bug that produced identical default goldens).
    const baselineId = await page.evaluate(() =>
      window.__noisemakerRenderingPipeline?.graph?.id ?? null)
    await page.evaluate((src) => {
      const editor = document.getElementById('dsl-editor')
      const runBtn = document.getElementById('dsl-run-btn')
      editor.value = src
      editor.dispatchEvent(new Event('input', { bubbles: true }))
      runBtn.click()
    }, dsl)
    await page.waitForFunction((base) => {
      const s = (document.getElementById('status')?.textContent || '').toLowerCase()
      if (s.includes('error') || s.includes('failed')) {
        throw new Error('DSL compile failed: ' + document.getElementById('status')?.textContent)
      }
      const p = window.__noisemakerRenderingPipeline
      if (!(p && p.graph && p.graph.id !== base && p.isCompiling === false)) return false
      if (!s.includes('compiled')) return false
      if (window.__nmStableId === p.graph.id) {
        window.__nmStableCount = (window.__nmStableCount || 0) + 1
      } else {
        window.__nmStableId = p.graph.id
        window.__nmStableCount = 0
      }
      return window.__nmStableCount >= 1
    }, baselineId, { timeout: STATUS_TIMEOUT })

    // PAUSE FIRST so the demo's requestAnimationFrame loop stops re-syncing the
    // canvas to its (small, letterboxed) layout size — that auto-resize is what
    // intermittently reverted our resize to ~90px.
    await page.evaluate(() => {
      if (window.__noisemakerSetPaused) window.__noisemakerSetPaused(true)
    })
    // Resize the render surface to the requested square (canvas backing + CSS + the
    // pipeline's own surfaces) so the readback is deterministic and matches Unity.
    //
    // The demo recomputes a (small, letterboxed) square canvas size from the
    // container layout inside a `resize`-event handler (demo/shaders/index.html
    // computeCanvasSize/handleResize). page.setViewportSize() dispatches that
    // `resize` event asynchronously, so its handler can fire AFTER this block and
    // revert canvas.width/height (and thus the pipeline surfaces) back to ~90px —
    // a race that intermittently produced 90x90 goldens. To make the resize
    // deterministic we PIN the canvas width/height setters to our target before
    // resizing, so any late layout-driven write is a no-op, then we poll until the
    // o0 surface texture is stably at the requested size before rendering.
    await page.evaluate(({ w, h }) => {
      const r = window.__noisemakerCanvasRenderer
      const p = window.__noisemakerRenderingPipeline
      const canvas = r && r.canvas
      if (canvas) {
        // Pin width/height: the real backing store is set to `size`; any later
        // assignment (e.g. the demo's handleResize) is swallowed. configurable so
        // this is reversible and overrides the renderer's own interceptor.
        const pin = (prop, v) => {
          Object.defineProperty(canvas, prop, {
            configurable: true,
            enumerable: true,
            get () { return v },
            set () { /* locked to `size` for deterministic capture */ }
          })
        }
        // Set the true backing store first via the prototype setter, then lock.
        const proto = Object.getPrototypeOf(canvas)
        const wd = Object.getOwnPropertyDescriptor(HTMLCanvasElement.prototype, 'width')
        const hd = Object.getOwnPropertyDescriptor(HTMLCanvasElement.prototype, 'height')
        if (wd && wd.set) wd.set.call(canvas, w)
        if (hd && hd.set) hd.set.call(canvas, h)
        void proto
        pin('width', w); pin('height', h)
        if (canvas.style) { canvas.style.width = w + 'px'; canvas.style.height = h + 'px' }
      }
      if (p && typeof p.resize === 'function') p.resize(w, h)
    }, { w: opts.width, h: opts.height })

    // Poll until the presented o0 surface texture is stably at the requested size.
    // This drains any pending layout `resize` event and re-asserts the pipeline
    // size, guaranteeing the readback below sees a `size`x`size` surface.
    // NOTE: Playwright's signature is waitForFunction(fn, arg, options) — the
    // single page-function ARG comes BEFORE the options object.
    await page.waitForFunction(({ w, h }) => {
      const p = window.__noisemakerRenderingPipeline
      if (!p || typeof p.resize !== 'function') return false
      const surf = p.surfaces && p.surfaces.get(p.graph?.renderSurface || 'o0')
      const info = surf && p.backend?.textures?.get(surf.read)
      if (!info) return false
      if (info.width !== w || info.height !== h) {
        // Re-assert (cheap no-op when already correct) and keep waiting.
        p.resize(w, h)
        return false
      }
      return true
    }, { w: opts.width, h: opts.height }, { timeout: STATUS_TIMEOUT })

    // ROOT-CAUSE FIX: the demo's CanvasRenderer owns an always-on
    // requestAnimationFrame loop (shaders/src/renderer/canvas.js _renderLoop),
    // and a normal DSL swap does not stop it. pipeline.render() no-ops while
    // `isCompiling`, but resumes as soon as compilation finishes; therefore an
    // inherently load-dependent number of real renders can land between the
    // graph swap above and __noisemakerSetPaused(true). Those uncounted frames
    // are invisible for stateless graphs but pollute agent simulations and
    // feedback-through-display graphs before this harness's official eight
    // direct render() calls. The reference's deterministic tests avoid the race
    // by never starting CanvasRenderer's RAF loop. resize() is not a reset:
    // createSurfaces() short-circuits when dimensions already match.
    //
    // Restore a freshly initialized pipeline state: zero every backend texture,
    // including iterative graph textures absent from p.surfaces, normalize every
    // double-buffered surface, and reset the frame clock.
    await page.evaluate((time) => {
      if (window.__noisemakerSetPausedTime) window.__noisemakerSetPausedTime(time)
    }, opts.time)

    const reset = await page.evaluate(() => {
      const p = window.__noisemakerRenderingPipeline
      const backend = p?.backend
      if (!p) return { error: 'no pipeline' }
      if (!backend?.textures || typeof backend.clearTexture !== 'function') {
        return { error: 'backend cannot clear textures' }
      }
      const textureIds = [...backend.textures.keys()]
      for (const texId of backend.textures.keys()) backend.clearTexture(texId)
      const normalizedSurfaces = []
      if (p.surfaces) {
        for (const [name, surface] of p.surfaces.entries()) {
          const readId = `global_${name}_read`
          const writeId = `global_${name}_write`
          if (backend.textures.get(readId) && backend.textures.get(writeId)) {
            surface.read = readId
            surface.write = writeId
            normalizedSurfaces.push(name)
          }
        }
      }
      p.frameIndex = 0
      p.lastTime = 0
      return { textureCount: textureIds.length, normalizedSurfaces }
    })
    if (reset.error) throw new Error(`state reset failed: ${reset.error}`)
    process.stderr.write(`[parity] reset ${reset.textureCount} textures and ${reset.normalizedSurfaces.length} ping-pong surfaces before the 8-frame protocol\n`)

    // --cubemap: bake the 6 cube faces. pipeline.renderCubemap loops the GL face order
    // (+X,-X,+Y,-Y,+Z,-Z), setting cubeBasis per face and reading back each output surface
    // TOP-DOWN as float->round(*255) 8-bit (backend.readPixels) — the SAME encoding as the
    // single-frame golden below and as TD's out.save(), so faces compare directly. The render
    // loop is already paused (above), so the driver owns cubeBasis.
    if (opts.cubemap) {
      const res = await page.evaluate(async ({ size, time }) => {
        const p = window.__noisemakerRenderingPipeline
        const r = window.__noisemakerCanvasRenderer
        if (r && r.stop) r.stop()                 // ensure the RAF loop can't overwrite cubeBasis
        if (!p || !p.renderCubemap) return { error: 'pipeline has no renderCubemap()' }
        const fs = await p.renderCubemap({ size, time })
        return { faces: fs.map(f => ({ width: f.width, height: f.height, data: Array.from(f.data) })) }
      }, { size: opts.size, time: opts.time })
      if (res.error) throw new Error(res.error)
      res.faces.forEach((f, k) => {
        // faces are already top-down 8-bit — encode directly (no Y-flip).
        const png = encodePng(f.width, f.height, Buffer.from(f.data))
        writeFileSync(join(opts.outDir, `${programName}.face${k}.golden.png`), png)
      })
      process.stderr.write(`[parity] wrote ${res.faces.length} cube faces (${opts.size}px) for ${programName}\n`)
      return  // skip the single-frame path (finally{} still tears the session down)
    }

    // Render deterministic frames at the pinned time by driving the
    // PIPELINE directly (the CanvasRenderer re-syncs canvas size per frame and can
    // revert the resize; pipeline.render does the GPU work the readback reads).
    await page.evaluate(({ time, frames, size }) => {
      const p = window.__noisemakerRenderingPipeline
      const r = window.__noisemakerCanvasRenderer
      for (let i = 0; i < frames; i++) {
        if (p && p.render) p.render(time)
        else if (r && r.render) r.render(time)
      }
    }, { time: opts.time, frames: 8, size: opts.size })

    // Read back the presented o0 surface as LINEAR FLOAT (the reference RTs are
    // ARGBHalf linear). This matches the WebGL2 float readback in the repo's
    // playwright spec. We capture the surface texture, NOT the composited canvas
    // (which would be blended over the page background and gamma-encoded).
    const result = await page.evaluate(({ g }) => {
      const pipeline = window[g.renderingPipeline]
      if (!pipeline) return { status: 'error', error: 'no pipeline' }
      const backend = pipeline.backend
      const gl = backend?.gl
      const surface = pipeline.surfaces?.get(pipeline.graph?.renderSurface || 'o0')
      if (!gl || !surface) return { status: 'error', error: 'no GL surface' }
      const info = backend.textures?.get(surface.read)
      if (!info?.handle) return { status: 'error', error: 'no texture handle' }
      const { handle, width, height, glFormat } = info
      const fbo = gl.createFramebuffer()
      gl.bindFramebuffer(gl.FRAMEBUFFER, fbo)
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, handle, 0)
      if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
        gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.deleteFramebuffer(fbo)
        return { status: 'error', error: 'FBO incomplete' }
      }
      const canFloat = !!(gl.getExtension('EXT_color_buffer_float') || gl.getExtension('WEBGL_color_buffer_float'))
      const isFloat = glFormat?.type === gl.HALF_FLOAT || glFormat?.type === gl.FLOAT
      gl.finish()
      let rgba8
      if (isFloat && canFloat) {
        const buf = new Float32Array(width * height * 4)
        gl.readPixels(0, 0, width, height, gl.RGBA, gl.FLOAT, buf)
        // Quantise linear float -> 8-bit for a comparable PNG. The Unity runner
        // must write the SAME linear-encoded 8-bit (no sRGB) for compare.py.
        rgba8 = new Array(width * height * 4)
        for (let i = 0; i < buf.length; i++) {
          rgba8[i] = Math.max(0, Math.min(255, Math.round(buf[i] * 255)))
        }
      } else {
        const buf = new Uint8Array(width * height * 4)
        gl.readPixels(0, 0, width, height, gl.RGBA, gl.UNSIGNED_BYTE, buf)
        rgba8 = Array.from(buf)
      }
      gl.bindFramebuffer(gl.FRAMEBUFFER, null)
      gl.deleteFramebuffer(fbo)
      return { status: 'ok', width, height, pixels: rgba8 }
    }, { g: globals })

    if (result.status === 'error') throw new Error(`readback failed: ${result.error}`)

    // Encode PNG with bottom-left origin flipped to top-down (PNG row 0 = top).
    // GL textures are bottom-left origin; we flip vertically here so the golden
    // PNG is top-down. The Unity runner applies the SAME final orientation —
    // this is the single Y-flip reconciliation point (reference/04 §coords,
    // NMBlit.shader). // TODO(verify): confirm orientation against a known
    // gradient program once both PNGs exist.
    const { width, height, pixels } = result
    const topDown = Buffer.alloc(width * height * 4)
    for (let y = 0; y < height; y++) {
      for (let x = 0; x < width; x++) {
        const src = ((height - 1 - y) * width + x) * 4
        const dst = (y * width + x) * 4
        topDown[dst] = pixels[src]
        topDown[dst + 1] = pixels[src + 1]
        topDown[dst + 2] = pixels[src + 2]
        topDown[dst + 3] = pixels[src + 3]
      }
    }
    pngBuffer = encodePng(width, height, topDown)

    const consoleErrors = session.getConsoleMessages().map(m => m.text)
    if (consoleErrors.length) {
      process.stderr.write(`[parity] console messages during render:\n  ${consoleErrors.join('\n  ')}\n`)
    }
  } finally {
    await session.teardown()
  }

  const pngPath = join(opts.outDir, `${programName}.golden.png`)
  writeFileSync(pngPath, pngBuffer)
  const dslSha = createHash('sha256').update(dsl).digest('hex')
  writeFileSync(join(opts.outDir, `${programName}.golden.json`), JSON.stringify({ ...goldenProvenance(opts), dsl_sha256: dslSha }, null, 2) + '\n')
  process.stderr.write(`[parity] wrote ${pngPath} (${opts.width}x${opts.height}, time=${opts.time}, backend=${opts.backend})\n`)
}

// Render only when run as a script: the unit tests import this module for ensureReferenceBrowser.
function runAsScript () {
  try { return realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url)) } catch { return false }
}
if (runAsScript()) {
  main().catch(err => {
    process.stderr.write(`[parity] FAILED: ${err?.stack || err?.message || JSON.stringify(err)}\n`)
    process.exit(1)
  })
}
