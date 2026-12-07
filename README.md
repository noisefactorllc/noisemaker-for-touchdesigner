<!-- repo-hero -->
<a href="https://noisemaker.graphics/"><img src="docs/hero.jpg" alt="Noisemaker for TouchDesigner" width="100%"></a>

<sub>Open source from <a href="https://noisefactor.io">Noise Factor</a> &middot; <a href="https://github.com/noisefactorllc">more projects</a></sub>

# Noisemaker for TouchDesigner

Measured support is recorded on the [compatibility report](https://github.com/noisefactorllc/noisemaker-for-touchdesigner/issues/5);
open gaps are the [issues labelled `gap`](https://github.com/noisefactorllc/noisemaker-for-touchdesigner/issues?q=is%3Aissue+label%3Agap).

> Run **Noisemaker**'s procedural visuals inside **Derivative TouchDesigner**.

> This package supports the "Export Shader Pipeline" feature in Noisedeck.app. The
> feature runs shader compositions on other platforms. Noise Factor derives this package
> from the upstream Noisemaker Engine project and tests it for pixel-level parity.

## What is this?

**Noisemaker** is a procedural visual engine. You write tiny text programs — chains of
effects — and it renders live, animated GPU textures:

```
search synth, filter
noise(scaleX: 60).bloom().write(o0)
render(o0)
```

That little language is Noisemaker's **DSL** (a domain-specific language for visuals). The original
engine runs in the browser at [noisedeck.app](https://noisedeck.app).

**Noisemaker for TouchDesigner** runs that same engine *inside TouchDesigner*: the same programs and
the same 210 effect definitions, built as a live network of TouchDesigner's own GLSL operators. The
export kit lists every effect except `media`, `scope` and `spectrum`, which read external inputs. Use it to generate textures,
backgrounds, and animated source material from code, with no image files.

It is **self-contained**: the runtime compiles the DSL and renders it entirely inside TouchDesigner —
no internet, no Node.js, no separate engine to install.

## What you can do with it

- **Generate animated textures** from a short program — noise, gradients, patterns, color grades,
  blurs, warps.
- **Run simulations on the GPU** — particle/agent systems (flocking, slime/physarum,
  reaction-diffusion) and fluid (navier–stokes).
- **Render 3D, too** — volume raymarching, lit volumes, and six-face cubemaps, not just flat images.
- **Wire the result into any network** — the output is an ordinary **TOP**, so it feeds anything a TOP
  feeds: composites, materials, projection, output.

## Requirements

- **TouchDesigner 2025.32820** or later (arm64-native, macOS). The free **Non-Commercial** tier is
  enough.
- A **logged-in, GPU-capable desktop session**. TouchDesigner is **not headless** — there is no
  dedicated-server / CI rendering.
- Verified on **Apple Silicon / Metal**.

## Install

1. `brew install --cask touchdesigner`
2. One time only: create a **Derivative account**. **Activate the license through the GUI**.
   A fresh install stops at the activation modal until activation is complete.

That is everything needed to render. The effect data (210 JSON definitions) and shaders (301
translated `.frag` files) are **committed**, and the runtime imports only Python's standard library
and TouchDesigner's built-in `td` module. Node and a reference-engine checkout are needed *only* to
regenerate assets or run the parity tests (see Contributing).

## Your first render

The quickest way to see it work — build the flagship demo (`present_hero.dsl`: particles →
navier–stokes → palette → lighting → lens) as a live TouchDesigner network, evolve it 30 s, and write
a PNG to `parity/out/`:

```bash
parity/present_screenshot.sh            # a few minutes at 1024²; set NM_FRAMES=300 NM_SAMPLES=300 for a faster look
```

It compiles the DSL with the in-engine compiler (no reference engine required), writes the rendered
frame to `parity/out/<prog>.f1800.candidate.png`, and saves a screenshot to
`parity/out/<prog>.tdshot.png`. On a successful capture it closes TouchDesigner.
If the screenshot is blank (see the Screen-Recording note below), it leaves TouchDesigner open so you can view the result.

> **Note:** The on-screen screenshot needs macOS Screen Recording permission for your terminal
> (System Settings → Privacy & Security → Screen Recording) and numpy + Pillow
> (`python3 -m venv parity/.venv && parity/.venv/bin/pip install -r requirements.txt`). Without them, the
> render still saves to `parity/out/<prog>.f1800.candidate.png`, but the screenshot step reports BLACK.

**Every DSL program has the same shape:**

- Name the namespaces it uses (`search synth, filter`).
- Chain the effects.
- Write the result to an output surface (`.write(o0)`).
- Select a surface to show (`render(o0)`).

## Use it in your own TouchDesigner project

The runtime is one Python class, `NMRenderer`, that builds the network under a **Base COMP** from a
DSL string. Drop this in an **Execute DAT** (`onStart`) inside your COMP:

```python
import sys
sys.path.insert(0, '/path/to/noisemaker-for-touchdesigner/td')        # the package dir (package name: noisemaker)
from noisemaker.runtime.nm_renderer import NMRenderer

def onStart():
    comp = parent()                                     # a Base COMP to build the network under
    nm = NMRenderer(comp, width=1280, height=1280)
    comp.store('nm', nm)                                # keep a reference alive
    nm.set_dsl('search synth\nsolid(color: [0.9, 0.3, 0.5]).write(o0)\nrender(o0)')
    # The display TOP must live in the same network as the built nodes: TD wires connect
    # siblings only, so a cross-network connect (COMP-internal nm.Output -> an external
    # 'out') is silently refused. Create 'out' inside your COMP, next to the nm network:
    out = comp.create(nullTOP, 'out')                   # your display/export TOP
    if nm.Output is None:
        print('[noisemaker] build failed — nm.Output is None; check the Textport '
              'for the compile error before wiring a display TOP.')
    else:
        out.inputConnectors[0].connect(nm.Output)       # nm.Output is an ordinary TOP
        out.cook()                                      # out now shows the rendered frame
```

| Member | Purpose |
|---|---|
| `NMRenderer(owner_comp, *, shaders_root=None, width=256, height=256, time=0.25)` | Build under `owner_comp` (a Base COMP). `shaders_root` relocates the committed effect assets. |
| `set_dsl(src)` | Compile a DSL string live in-engine and build the network. |
| `set_graph(path)` / `set_graph_dict(d)` / `set_graph_str(text)` | Build from a pre-compiled render graph (file / dict / JSON string). |
| `Output` | The terminal TOP of the built network — wire it into your own network. |
| `resize(width, height)` | Re-cook at a new resolution. |
| `render_to(path, time=0.25)` | Cook one frame and save a PNG. |
| `set_midi_state(state)` / `set_audio_state(state)` | Pass your host's MIDI or audio state to `midi()` and `audio()` parameter automation. |
| `get_audio_input_requirements()` | Report the audio captures the built graph requires (`needsLegacy`, `needsLegacyRaw`, `selected`). |

Integration constraints:

- **Inputs.** Your host owns MIDI and audio capture. Pass a dict, or an object with the same
  attributes, to `set_midi_state` and `set_audio_state`, before or after a build; the renderer keeps
  it across `set_dsl`, `set_graph` and `resize`.
  - MIDI state holds `channels`, keyed by channel number or as a list in channel order, each with
    `key`, `velocity`, `gate`, `time` (note-on time in Unix epoch milliseconds, as
    `time.time() * 1000`), `cc`, `cc14`, `nrpn`, `pitchBend`, `pressure` and `polyPressure`. A channel the state lacks falls back to channel 1,
    or to the first entry of a list. A program that selects a port reads `ports`, keyed by port id,
    each entry with `name`, `connected` and its MIDI state in `state`. An MPE zone reads only
    through a `get_zone_voice(config)` method.
  - Audio state holds `low`, `mid`, `high` and `vol` from 0 to 1, and `raw` from -1 to 1, read only
    when `rawReady` is true. A program that selects an audio channel reads `defaultChannels` (keyed by
    channel number or as a list in channel order, each entry with these fields), or `devices` (keyed by device id, each entry with `name`, `connected` and `channels`) when it names
    a device.
  - With no state, or without the port, zone, device or audio channel a program selects, the
    parameter takes the `min` of its `midi()` or `audio()` call, scaled from 0 to 1 onto the
    parameter's range.
  - The image of `media`, the text overlay of `text`, the note grid of `roll` and the mesh of
    `meshLoader` have no host binding: each reads a 1×1 transparent black TOP, and the build records
    a warning. Nothing binds the waveform of `scope` or the spectrum of `spectrum`.
- **3D-volume effects** are clamped by `NM_MAX_VOLUME_SIZE` (default **64**). A volume atlas taller
  than the free tier's 1280×1280 cook limit is stored folded into bands, which reaches 64. Graphs
  that read a volume with `texture()` or `textureSize()` (flow3d, palette3d) stay clamped to 32 on every license. The clamp is applied when the network is built.
  On a Commercial/Educational license, raise it for the other graphs.
- **`.toe` / `.tox` files are binary** and can't be authored offline. Run `td/make_bootstrap.py` once
  inside an activated TouchDesigner to materialize and save a reusable host `td/noisemaker.toe`.

## What works today

- **Compiler.** The in-TouchDesigner Python compiler produces the same render graph as the reference
  compiler for the programs in `parity/corpus/` and `parity/programs/` (`parity/compiler/check_*.py`
  at the revision pinned in `scripts/test`). The one program it skips, `parity/corpus/B5oBsA.dsl`, is
  invalid and both compilers reject it.
- **Rendering.** `parity/sweep.sh` renders every program in `parity/programs/` in TouchDesigner and
  grades it against the reference engine's own render at the pinned revision (same GPU class, Metal
  on macOS) with the per-effect tolerance listed in the script. Feedback effects are graded over
  8 frames by `parity/accumulate.sh`. The latest results are on the compatibility report; this
  README carries no copy of them.
- **3D.** Volume raymarching, lit volumes and six-face cubemaps render, with volumes clamped to
  `NM_MAX_VOLUME_SIZE` (see Integration constraints).
- **Chaotic programs.** Chaotic particle-and-fluid programs and continuous solvers render
  deterministically and stay bounded, but they are a different instance of the same chaos, not a
  pixel match ([docs/CHAOS-GATE.md](docs/CHAOS-GATE.md)).

Platform notes: **[docs/TD-PLATFORM-NOTES.md](docs/TD-PLATFORM-NOTES.md)**.

## How it works

Noisemaker turns a DSL program into a **render graph** — a normalized list of GPU passes. That graph
is the shared seam every Noisemaker port targets. Noisemaker for TouchDesigner ports the whole compiler to **Python**
(so it runs inside TouchDesigner) and builds the graph as a live network of **GLSL TOP** operators
that TD cooks.

Because TouchDesigner's GLSL TOP is OpenGL GLSL with the **same raster origin** as the reference's
WebGL2 backend, the per-effect shaders are translated **directly from the reference GLSL** — no
Y-flip, no math edits.

→ **[ARCHITECTURE.md](ARCHITECTURE.md)** (how it maps onto TouchDesigner) ·
**[PORTING-GUIDE.md](PORTING-GUIDE.md)** (translating a shader) ·
**[docs/GRAPH-JSON-SCHEMA.md](docs/GRAPH-JSON-SCHEMA.md)** (the render-graph format).

## Contributing

Contributions follow the Noise Factor [contributing policy](https://github.com/noisefactorllc/.github/blob/main/CONTRIBUTING.md) and
[Code of Conduct](https://github.com/noisefactorllc/.github/blob/main/CODE_OF_CONDUCT.md). The notes below cover this repository's own tooling.

Rendering needs nothing external. The **parity tooling**, however, compares TouchDesigner's output
against the reference engine, so it needs `NM_REFERENCE_ROOT` set to a `noisemaker` checkout at the
revision pinned in `scripts/test` (`NM_REFERENCE_SHA_PINNED`):

```bash
scripts/test                                                   # unit tests + compiler gates (no TD, no GPU)
NM_REFERENCE_ROOT=/path/to/noisemaker parity/sweep.sh          # per-effect catalog in TD
NM_REFERENCE_ROOT=/path/to/noisemaker scripts/parity-summary   # the sweep, summarized as PARITY-SUMMARY
NM_REFERENCE_ROOT=/path/to/noisemaker parity/corpus_sweep.sh   # live DSL → graph → render the corpus in TD
```

→ **[ARCHITECTURE.md](ARCHITECTURE.md)** (how parity runs without a headless TD) ·
**[PORTING-GUIDE.md](PORTING-GUIDE.md)** (translating a shader) · `reference/01–10` (engine specs
shared across all Noisemaker ports).

## Repo layout

```
td/noisemaker/   the package — runtime (network builder) + live compiler + committed effects & shaders
parity/          golden-image test harness + DSL programs (per-effect catalog + blaster corpus)
tools/           Node dev tooling (reference graph export, definition + shader codegen)
reference/       engine specs shared across all Noisemaker ports
scripts/test     the engine-free test entry point
docs/  ARCHITECTURE.md  PORTING-GUIDE.md   design, porting rules, platform notes, chaos gate
```

## License

MIT (see [LICENSE](LICENSE)). Use of the Noisemaker and Noise Factor names in derivative products is
subject to the [Trademark Policy](TRADEMARK.md).

Copyright © 2026 Noise Factor LLC
