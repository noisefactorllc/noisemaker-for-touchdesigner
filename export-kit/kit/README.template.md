# {{NM_PROGRAM_NAME}}

Your program, exported from Noisedeck for **Derivative TouchDesigner**. `integrate.py` builds it as
a live network of TouchDesigner's own GLSL TOPs, so the result is an ordinary TOP: composite it,
texture with it, project it, record it. It fetches nothing at runtime.

## Requirements

- **TouchDesigner 2025.32820** (Official). The free **Non-Commercial** tier is enough — it renders
  this with no watermark.
- A logged-in, GPU-capable desktop session. TouchDesigner is not headless, and a fresh install
  stops at the license activation modal until you sign in once through the GUI.
- Verified on Apple Silicon / Metal, arm64-native macOS.

Nothing else. The runtime imports only the Python standard library and TouchDesigner's built-in `td`
module. No Node, no pip.

## Run it

1. Unzip this folder somewhere you can find again.
2. Open TouchDesigner. Create a **new project**.
3. **Save the `.toe` into this folder**, beside `program.dsl`. Everything resolves relative to
   `project.folder`, so this step is what makes the paths work.
4. Add an **Execute DAT** (`Tab` → DAT → Execute).
5. Point the DAT at `integrate.py`. Set the DAT's **File** parameter to `integrate.py`.
   Click **Sync to File**. Alternatively, open `integrate.py`. Replace the DAT's default text with the file contents.
6. Enable the DAT's **Start** toggle. Select **File ▸ Save**. Reopen the project.
   `onStart` runs on load and builds the network.

You get a Base COMP named `noisemaker` holding the built network. Its output TOP is `nm.Output`;
`integrate.py` creates a **Null TOP** named `out` **inside** the `noisemaker` COMP and wires it up for
you. TouchDesigner wires connect siblings only, so an `out` placed *beside* the COMP cannot be linked
to the network inside it — keep `out` inside the `noisemaker` COMP.

## Rebuilding after an edit

Open the **Textport** (`Alt`+`T`, or *Dialogs ▸ Textport and DATs*) and call:

```python
op('execute1').module.rebuild()
```

using the name of your Execute DAT. `rebuild()` reads `program.dsl` again, removes the old network, and builds a new one.

Right-click ▸ **Run Script** on the DAT is not a rebuild. It re-executes the module body, which only
defines these functions — nothing is built and nothing changes on screen. Use it after editing
`integrate.py` itself, to load the new definitions, then call `rebuild()`.

## Inputs

`integrate.py` connects no inputs. Until you pass state, a parameter automated with `midi()` or
`audio()` takes the `min` of that call, scaled from 0 to 1 onto the parameter's range. Pass your
own MIDI or audio state to the renderer from Python:

```python
nm = op('execute1').parent().op('noisemaker').fetch('nm')
nm.set_midi_state(midi_state)
nm.set_audio_state(audio_state)
```

Each build makes a new renderer, so pass the state again after every `rebuild()`. The state shapes
are described in the port's
[README](https://github.com/noisefactorllc/noisemaker-for-touchdesigner#use-it-in-your-own-touchdesigner-project).
The text overlay of `text`, the note grid of `roll` and the mesh of `meshLoader` have no way in: each reads a 1×1
transparent black TOP, and the build records a warning.

## What's inside

| Path | What it is |
| --- | --- |
| `integrate.py` | The Execute DAT script. Resolution and names are constants at the top. |
| `program.dsl` | Your program's source, exactly as Noisedeck had it. |
| `noisedeck-export.json` | What was exported, when, against which engine build. |
| `engine/noisemaker/` | The TouchDesigner port — compiler, runtime, effect definitions. Present if you kept **include engine code** checked. |
| `shaders/` | The translated per-effect GLSL (single-stage `.frag` files and paired `.vert.glsl` and `.frag.glsl` files). Present if you kept **include shader code** checked. The engine reads its own copy from `engine/`; this tree is for reading and editing. |
| `LICENSES/` | Licenses for everything shipped here. |

## Resolution and the free-tier cap

`integrate.py` renders at **1280×1280**. That is not a style choice: the free Non-Commercial license
caps cook resolution at **1280×1280**, and going over does not raise an error — TouchDesigner
quietly cooks smaller. Non-square textures suffer worst, because they scale down along their long
edge, which is what breaks the 3D volume atlas.

For the same reason, `integrate.py` passes `MAX_VOLUME_SIZE`, default **32**, to the port as
`NM_MAX_VOLUME_SIZE` unless that variable is already set, and the port clamps 3D-volume effects to
it. A `synth3d` volume is a `size × size²` atlas, so
32 gives 32×1024, inside the cap. The port's own default is 64: it stores a larger atlas folded into
bands under the cook cap, and keeps a graph that reads a volume with `texture()` or `textureSize()`
at 32.

On a Commercial or Educational license there is no cook cap: raise `RENDER_WIDTH` /
`RENDER_HEIGHT` and `MAX_VOLUME_SIZE`, all three at the top of `integrate.py`. A graph that the port
keeps at 32 stays at 32 or below on every license, however high `MAX_VOLUME_SIZE` is set.

One catch on `MAX_VOLUME_SIZE`: the engine reads it out of the environment (`NM_MAX_VOLUME_SIZE`)
the first time its backend is imported, and Python caches that import for the life of the process.
`integrate.py` sets the variable before importing, so the value is picked up on the first build of a
session — but **changing it needs a TouchDesigner restart**, not just a `rebuild()`. The script says
so in the Textport when it notices.

## The engine

If you kept **include engine code** checked, the port is at `engine/noisemaker/`. `integrate.py`
finds it and builds offline.

If the port is already installed, you only need `program.dsl`, plus `shaders/` if you kept
**include shader code** checked. Point `ENGINE_DIR_NAME` in `integrate.py` at your copy's `td/`
directory.

If you do not have the port, get it from
<https://github.com/noisefactorllc/noisemaker-for-touchdesigner>. Point `ENGINE_DIR_NAME` at its `td/` directory.

This export targets Noisemaker `{{NM_ENGINE_VERSION}}`. Pinning is deliberate: the network keeps
building the same way after the engine moves on.

## Editing the program

`program.dsl` is plain text. Every program has the same shape — name the namespaces it uses, chain
effects, write to a surface, pick one to show:

```
search synth, filter
noise(scaleX: 60).bloom().write(o0)
render(o0)
```

**The first line must be a `search` directive.** Without it the effects never resolve and the
compiler reports an unknown op. Noisedeck always writes one. Keep it when you edit.

## Effects used by this program

{{NM_EFFECT_LIST}}

## Fidelity

Most effects match the web reference exactly, within 8-bit rounding. Chaotic programs — particles
and fluid feeding back on themselves — render as a *different instance* of the same chaos: the same
look and behavior, not the same pixels. Tiny GPU rounding differences get amplified by feedback,
which is inherent to the simulation rather than a porting defect.

## License

The Noisemaker engine and its TouchDesigner port are MIT licensed. See `LICENSES/`. Your program and
the imagery it renders are yours.
