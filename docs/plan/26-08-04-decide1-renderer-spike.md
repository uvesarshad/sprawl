# DECIDE-1 — WebGL graph renderer spike (T1.4)

> Task: [26-08-04-tasks-sprawl-build](./26-08-04-tasks-sprawl-build.md) T1.4 · PRD: [PRD-HANDOFF](./PRD-HANDOFF.md) M1.2
> Date: 26-08-04 · Status: **decided**

## Decision

**Sigma.js v3 + graphology.** Both candidates cleanly satisfy the hard constraint (single self-contained
`.html`, no build step, opens from `file://` with zero network) and both hit the M1 acceptance bar with
enormous headroom. cosmos.gl is faster to first frame (91 ms vs 271 ms) but that margin is invisible
against a 3 s budget, and it is **not** "materially better" in the sense PRD M1.2 requires. Sigma wins on
the things that actually cost us implementation time later: built-in label rendering (cosmos.gl has none
at all), a 2.6× smaller bundle, unambiguous MIT packaging, and no unwanted in-browser force simulation.

**One mandatory carry-forward for T1.5: never leave the Sigma camera at `ratio: 1` — its own default.**
See "The Sigma landmine" below. This single setting is the difference between a 45 ms and a >100 s first
frame, and it is exactly the trap that produced this spike's first (wrong) set of numbers.

---

## What was tested

| | |
|---|---|
| Graph | `/Users/uvesk/Documents/Projects/montrai/graphify-out/graph.json` (read-only, never copied into the repo) |
| Scale | **25,296 nodes / 71,983 unique undirected edges** — the full fixture, no subsampling |
| Layout | throwaway igraph DrL, computed once offline (41.8 s), positions normalised to ±1000 and inlined |
| Payload | 3.16 MB JSON inlined in a `<script type="application/json">` block, identical for both prototypes |
| Machine | Apple M5, macOS 25.5, Chrome (`ANGLE Metal Renderer: Apple M5`), 1440×900 viewport, headed (real GPU, not SwiftShader) |
| Harness | puppeteer-core driving the system Chrome; each prototype loaded from a `file://` URL |

Both prototypes rendered nodes coloured by `community` and sized by degree, with mouse pan/zoom.
Positions came from a throwaway layout — position quality was explicitly out of scope; only render
performance and interactivity were measured.

## Results

Medians of 3 warm runs, alternating A/B/A/B over 4 rounds in one browser session (round 0 discarded as
warm-up). Full per-round output is in the appendix.

| Metric | Sigma.js v3 + graphology | cosmos.gl 3.4.0 |
|---|---|---|
| page load → first frame painted (warm) | **271 ms** | **91 ms** |
| page load → first frame painted (cold profile, fresh Chrome user-data-dir) | 382 ms | 183 ms |
| library work only (construct → first frame) | 84 ms | 48 ms |
| `JSON.parse` of the 3.16 MB payload | 7–9 ms | 4–5 ms |
| graph/buffer construction | 53–110 ms (graphology) | 2–5 ms (typed arrays) |
| pan/zoom, programmatic camera sweep | **59.7 fps**, worst frame 17.8 ms | **59.7 fps**, worst frame 17.8 ms |
| pan/zoom, real mouse drag + wheel | **60.1 fps**, worst frame 17.7 ms | **60.5 fps**, worst frame 17.7 ms |
| frame cost across zoom ratios 1.05 → 0.01 | 16.7 ms at every level | 16.7 ms at every level |
| JS heap after render | 42 MB | 42 MB |
| console errors from `file://` | 0 | 0 |
| external network requests from `file://` | 0 | 0 |

**Both are vsync-bound, not GPU- or CPU-bound, at this scale.** Neither dropped a single frame at any
zoom level from fully-fit to 100× zoomed in. Pan and zoom felt immediate and glass-smooth in both;
dragging the mouse across the canvas produced no perceptible lag, no tearing, and no stutter on release.
Compare to the incumbent vis-network exporter, which caps out at `MAX_NODES_FOR_VIZ = 5_000` and hangs
for 10+ minutes above it. Either candidate ends that problem outright.

Screenshots (both at fit-zoom, all 25,296 nodes and 71,983 edges live):
[`spikes/decide1-sigma-25k.jpg`](./spikes/decide1-sigma-25k.jpg) ·
[`spikes/decide1-cosmos-25k.jpg`](./spikes/decide1-cosmos-25k.jpg)

## Embeddability / bundle size

Neither library needs a bundler. Both ship a prebuilt UMD/IIFE file in their npm tarball that can be
pasted straight between `<script>` tags. **The PRD's "if neither is embeddable, Sigma wins by default"
tiebreak never had to be invoked — both work.**

| | Sigma stack | cosmos.gl |
|---|---|---|
| files inlined | `sigma/dist/sigma.min.js` (UMD → `window.Sigma`) + `graphology/dist/graphology.umd.min.js` (UMD → `window.graphology`) | `@cosmos.gl/graph/dist/index.min.js` (UMD → `window.Cosmos`) |
| build step required | none | none |
| raw / gzipped | **262 KB / 60 KB** | 693 KB / 176 KB |
| runtime deps to vendor | none (self-contained) | none (luma.gl, d3-*, gl-matrix all pre-bundled) |
| spike HTML total (incl. 3.16 MB payload) | 3.43 MB (706 KB gz) | 3.86 MB (825 KB gz) |
| external requests observed from `file://` | **0** | **0** |

cosmos.gl's bundle contains two hardcoded CDN URLs (`spector.bundle.js`, `webgl-debug`) inherited from
luma.gl. They are behind debug flags and were **never fetched** in any run — verified by intercepting
every request in a cold profile. Not a blocker, but it is 693 KB of third-party surface area vs 262 KB.

The 262 KB vs 693 KB gap matters directly against T1.8's "<2 MB initial payload for a 100k-node graph"
target: 431 KB of that budget is 21% of it, spent before a single node is described.

## Feature fit (this is what decided it)

| Requirement | Sigma.js v3 | cosmos.gl 3.4.0 |
|---|---|---|
| **Text labels** (T1.9: "labels only above a zoom threshold") | **Built in.** Label grid + `labelDensity` + `labelGridCellSize` + `labelRenderedSizeThreshold`. Verified rendering readable node labels on zoom-in at 25k nodes. | **None.** Zero label API — `grep -ic label` over `config.d.ts` returns 0. Only `trackPointPositionsByIndices()` / `getTrackedPointPositionsMap()`, i.e. you build your own DOM overlay, project coordinates yourself, and solve label collision yourself. |
| Hover + click hit-testing (T1.12 click-to-inspect) | Yes — `clickNode` / `enterNode` give the node key, attributes resolve directly. Verified with real mouse events. | Yes — `onClick(index)` / `onPointMouseOver(index)` give a numeric point index you map back yourself. Verified with real mouse events. |
| Per-item styling for heat overlay (T1.10) | `nodeReducer` / `edgeReducer` — declarative, per-frame, no data mutation | `setPointColors(Float32Array)` — rebuild and re-upload the whole array |
| Viewport culling (T1.9) | Built in, CPU-side | Not needed (brute-force GPU) — but also not available as a knob |
| Server-side layout only (PRD M1.1: "AVOID any layout computation in the browser") | Layout is a separate optional package; core renderer does none | **Force simulation is the product.** Must be actively disabled (`enableSimulation: false`). We ship 693 KB whose headline feature we forbid. |
| Graph algorithms for search / neighbours (T1.6) | graphology + `graphology-library` (traversal, metrics, communities) | none — you keep your own adjacency structures |
| License | MIT (sigma) / MIT (graphology) | MIT — **but see below** |

### Licensing trap worth recording

The package is published under **two names with two different licenses**:

- `@cosmos.gl/graph@3.4.0` — **MIT** (OpenJS Foundation project, this is the one to use)
- `@cosmograph/cosmos@3.4.1` — **CC-BY-NC-4.0**, non-commercial only — same codebase, same version line,
  and the name that most documentation, blog posts and CDN links still point at

Anyone reaching for "cosmos.gl" via the obvious npm name lands on a non-commercial license. For a repo
shipping under MIT that is a real footgun. Not disqualifying on its own, but it is friction Sigma does
not have.

## The Sigma landmine (must be handled in T1.5)

This spike's first measurement said Sigma took **36 seconds** to first frame. That number was real, and
it was not a Sigma-vs-cosmos difference — it was a config trap, reproduced and isolated:

```
{"cameraRatio":1}        first_render_ms = >100000    <-- Sigma's DEFAULT camera state
{"cameraRatio":1.0001}   first_render_ms = 43
{"cameraRatio":0.999}    first_render_ms = 46
{"cameraRatio":2}        first_render_ms = 46
{"noCameraReset":true}   first_render_ms = >100000    <-- i.e. leaving the default in place
```

**With the camera at ratio exactly `1.0` — which is Sigma v3.0.3's out-of-the-box default — the first
frame at 25k nodes takes over 100 seconds. Nudge the ratio to 1.0001 and it takes 43 ms.** A 2000×+
cliff on an exact float value. It requires edges to be present (a graph with `clearEdges()` renders in
177 ms at ratio 1) but is otherwise independent of edge count — 2,000 edges hangs just as hard as 71,983.

Ruled out along the way, so nobody re-chases them: it is **not** the colour format (`hsl()` vs hex made
no measurable difference once the camera was fixed), **not** label rendering (`renderLabels: false` still
hangs), and **not** overdraw at high zoom (both libraries hold 16.7 ms/frame at every ratio from 1.05
down to 0.01).

Mitigation for `webgl_html.py`: explicitly set the camera state after constructing the renderer — which
the exporter must do anyway to fit the graph to the viewport — and never let ratio land on exactly 1.
Add a regression assertion in T1.11 that the emitted HTML sets an explicit camera ratio ≠ 1.

## Why not cosmos.gl

To be explicit, since it measured faster:

1. **Speed is not the deciding axis.** Both are 60 fps and both are ~10–30× under the 3 s open budget.
   180 ms of load-time advantage is below human perception here.
2. **No labels, at all.** A code map without file names is not a code map. T1.9 requires zoom-thresholded
   labels and T1.6 requires porting the label-bearing sidebar UX. With Sigma this is configuration; with
   cosmos.gl it is a DOM overlay subsystem we would design, build, and maintain ourselves.
3. **We would pay 693 KB for a GPU force simulator the PRD forbids us from using.**
4. **Packaging ambiguity** between the MIT and CC-BY-NC names.
5. **Ecosystem.** graphology gives T1.6's search/neighbours/community work a library instead of hand-rolled
   adjacency maps.

cosmos.gl is genuinely excellent and the right tool for a *live-simulation* graph explorer. Our graph is
laid out server-side and static at render time, which is precisely the case where its advantage evaporates.

**Revisit if:** T1.5 uncovers a second Sigma pathology of the ratio-1 kind, or M1.7 semantic zoom pushes
past ~150k simultaneously-rendered elements, where cosmos.gl's typed-array upload path would start to pull
ahead of graphology's object graph.

## Spike artifacts

The two prototype `.html` files were **deleted, not committed.** They were 3.4 MB / 3.9 MB each and each
embedded the full private montrai graph, which must never enter this repo. Only the two fit-zoom
screenshots (which contain no readable file names) are kept, under `docs/plan/spikes/`.

To reproduce: dump `{ids, labels, comm, x, y, deg, edges}` from `graph.json` plus any layout to a JSON
blob; inline it in an HTML file alongside the UMD bundles named in the table above; build a
`graphology.Graph` (hex colours, `x`/`y`/`size`/`label` attrs) for Sigma, or `Float32Array`s for
`setPointPositions` / `setPointColors` / `setPointSizes` / `setLinks` for cosmos.gl. Both need roughly
40 lines of glue. Remember the camera ratio.

## Appendix — raw benchmark output

Alternating A/B, 4 rounds, one browser session, `file://` URLs:

```
round0 sigma   first=73ms page->frame=208ms wall=3260ms fps=59.6 worst=17.8ms heap=42MB
round0 cosmos  first=57ms page->frame=109ms wall=3141ms fps=59.7 worst=17.8ms heap=42MB
round1 sigma   first=71ms page->frame=213ms wall=3245ms fps=59.7 worst=17.8ms heap=42MB
round1 cosmos  first=44ms page->frame=83ms  wall=3126ms fps=59.7 worst=17.8ms heap=42MB
round2 sigma   first=85ms page->frame=281ms wall=3291ms fps=59.6 worst=17.7ms heap=42MB
round2 cosmos  first=48ms page->frame=91ms  wall=3118ms fps=59.7 worst=17.8ms heap=42MB
round3 sigma   first=84ms page->frame=271ms wall=3283ms fps=59.7 worst=17.8ms heap=42MB
round3 cosmos  first=49ms page->frame=93ms  wall=3118ms fps=59.7 worst=17.7ms heap=42MB

--- medians of 3 warm runs ---
sigma   first_render=84ms page->first_frame=271ms panzoom_fps=59.7 jsHeap=42MB
cosmos  first_render=48ms page->first_frame=91ms  panzoom_fps=59.7 jsHeap=42MB
```

Cold start, fresh Chrome user-data-dir per library, discarded afterwards:

```
COLD sigma:  page->first_frame=382ms wall=430ms externalReqs=0 errors=[]
COLD cosmos: page->first_frame=183ms wall=357ms externalReqs=0 errors=[]
```

Frame cost vs zoom (20 forced frames per level; 16.7 ms = vsync ceiling at 60 Hz):

```
sigma    ratio 1.05 / 0.5 / 0.2 / 0.1 / 0.05 / 0.02 / 0.01  ->  16.7 / 16.7 / 16.6 / 16.7 / 16.7 / 16.7 / 16.7 ms
cosmos   ratio 1.0  / 0.5 / 0.2 / 0.1 / 0.05 / 0.02 / 0.01  ->  16.7 / 16.6 / 16.6 / 16.7 / 16.7 / 16.7 / 16.7 ms
```

Hit-testing under real mouse events at 25k nodes:

```
SIGMA hits:  ["hover:<node label>","<node label>","hover:form.ts","form.ts"]
COSMOS hits: ["hover:22799","hover:16203","click:16203","hover:16149","click:14002"]
```
