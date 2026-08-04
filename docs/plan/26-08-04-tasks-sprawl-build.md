# Sprawl — Build Task List (agent handoff)

> Source: [PRD-HANDOFF](./PRD-HANDOFF.md) · [GRAPHIFY-FORK-5W](./GRAPHIFY-FORK-5W.md)
> Updated: 26-08-04 · 12/52 done

## Instructions for the executing agent (read before any task)

1. Read `docs/plan/PRD-HANDOFF.md` fully, then skim `docs/plan/GRAPHIFY-FORK-5W.md` §5 (decisions) and §6 (risks). Do not re-litigate settled decisions without new evidence.
2. Work tasks **in order**. Do not start a module until the previous module's VERIFY task passes. Two hard gates stop the line entirely: **T2.10 (R1 gate)** and each module's VERIFY task.
3. Tick tasks off here (`- [x]`) and bump the status header as you land them. When the PRD turns out wrong about the codebase, fix the PRD in the same commit and note the correction.
4. Model routing tags: **[S]** = Sonnet-suitable (mechanical, porting, tests, well-specified). **[O]** = Opus-suitable (architecture, algorithms, prompt design, debugging). VERIFY tasks must be run by a **fresh agent** that did not write the code it verifies.
5. Commit per task or small task group, conventional messages, on `main` (pre-release repo, no PR ceremony needed unless a task says otherwise).

**Global hard rules (from PRD — violations fail verification):**
- No LLM calls in the default pipeline path. Everything LLM-backed is opt-in behind a flag.
- `graph.json` changes are additive-only — never break backward compatibility.
- All external input (URLs, paths, labels, GitHub API content) passes `security.py` validators / `sanitize_label()` / size caps before storage or HTML injection.
- Extend `validate.py` for every new node field — never bypass it.
- Follow upstream patterns: plain dicts between stages, no shared state, side effects only in `graphify-out/`. One test file per new module under `tests/`.

**Environment facts (verified 26-08-04):**
- This repo (`sprawl`) has no code yet — only `docs/plan/` and `.gitignore`. No commits.
- The graphify fork lives at `https://github.com/uvesarshad/graphify.git`, single branch `v8`, v0.9.29. Not cloned locally.
- Real-scale test fixture: `/Users/uvesk/Documents/Projects/montrai/graphify-out/graph.json` — 38 MB, 25,296 nodes, 71,983 edges, 918 communities. Node-link JSON (`nodes` + `links` + `hyperedges`), nodes carry `source_file`, `source_location`, `community`, `community_name`, `file_type`; **no** `x`/`y`. Links carry `relation`, `confidence`, `weight`. Never commit this file; reference it by absolute path in local-only tests (skip if absent).
- `gh` CLI is **not installed** on this machine (needed from M2 onward).
- Product name is undecided (DECIDE-0); repo name `sprawl` is the working name. Keep all new code import-path-clean so a rename is a find/replace.

---

## M0 — Bootstrap

- [x] **(T0.1)** [S] Import the fork with history intact: `git fetch https://github.com/uvesarshad/graphify.git v8`, make it the base of `main` (this repo has zero commits, so fast-forward/reset onto the fetched head), then commit `docs/plan/` + `.gitignore` on top. Result: `git log` shows full upstream history with our docs commit at the tip. Do NOT squash — history preservation is decision D2/R6.
- [x] **(T0.2)** [S] Get the baseline green: `uv sync`, run the full test suite, run the pipeline end-to-end on a small sample repo (e.g. graphify's own source) producing `graphify-out/`. Record baseline runtime + test count in a note at the bottom of this file.
- [x] **(T0.3)** [S] Build fixture tooling: a script `tests/fixtures/make_subsample.py` that loads the 25k montrai graph.json and emits deterministic subsamples (200-node, 2k-node) preserving community structure, committed as test fixtures (<1 MB each). The 25k file itself stays local-only.
- [x] **(T0.4)** [S] License hygiene check (early, not just pre-launch): confirm LICENSE / LICENSE-MIT / NOTICE exist in the imported tree, and add an attribution section to README noting the graphify engine. (R6)

**VERIFY M0**
- [x] **(T0.5)** [S] Fresh agent: clean-clone the repo elsewhere, `uv sync`, tests pass, pipeline runs, subsample fixtures load. Confirm upstream history is present (`git log --oneline | wc -l` > 100).

---

## M1 — Large-graph viz (ship first; standalone win)

- [x] **(T1.1)** [O] `graphify/layout.py`: `compute_layout(G, prev_positions=None) -> dict[node_id, (x, y)]`. igraph DrL for >2k nodes (add `python-igraph` to `pyproject.toml`), NetworkX spring below 2k. Write positions as `x`,`y` node attrs through the existing `to_json` path (additive). Target: 25k fixture laid out **<30s** on a laptop.
- [x] **(T1.2)** [O] Incremental stability in `layout.py`: with `prev_positions` given, pin unchanged nodes and re-layout only the changed neighborhood (compute it via `affected.py`). This is a feature requirement, not polish (D5 — spatial memory).
- [x] **(T1.3)** [S] Tests for layout: determinism (same input → same positions within tolerance), the PRD-required stability test (re-layout with 1 changed file moves <5% of pinned nodes), performance smoke test on the 2k subsample.

**T1.1–T1.3 results (26-08-04):** 25k montrai fixture (25,296 nodes / 71,983 edges) lays out in **11.0s** on an idle laptop and 22.3s on a loaded/thermally-throttled one — both inside the <30s target — and is deterministic across runs. Incremental re-layout after one changed file takes **0.58s** and moves **0.78%** of pinned nodes (target <5%); a no-change rebuild is exact and costs 8ms. Three implementation decisions the PRD does not cover, all recorded in `layout.py` comments: (1) stock igraph DrL needs ~37s at 25k, so above 15k nodes the per-phase iteration counts scale by `15000/n` (22s at 25k, neighborhood-preservation 0.21 → 0.17); note python-igraph silently ignores DrL options passed as a dict — they must be attributes on an object. (2) The blast radius drops from depth 2 to depth 1 when depth 2 would free more than 5% of the graph (depth-2 balls are median 1.3% of the 2k fixture but p90 21% via hub nodes). (3) `affected.affected_nodes` is only invoked on directed graphs — on an undirected one its relation-filtered reverse walk is a subset of the undirected ball we already take, and it degrades to an O(V·E) scan per visited node.
- [x] **(T1.4)** [O] DECIDE-1 spike: two throwaway HTML prototypes rendering the laid-out 25k fixture — one Sigma.js v3 + graphology, one cosmos.gl. Both must work as a single self-contained file opened from disk (vendored minified bundles inlined, no CDN). Measure: time-to-first-render, pan/zoom framerate, bundle size. Write a short decision note in `docs/plan/` and pick the winner. If neither is embeddable self-contained, Sigma wins by default (PRD constraint). **Decided: Sigma.js v3 + graphology** — see [26-08-04-decide1-renderer-spike](./26-08-04-decide1-renderer-spike.md). Both were embeddable with no build step; Sigma won on labels (cosmos.gl has none), bundle size (262 KB vs 693 KB) and licensing clarity. **Trap for T1.5: Sigma's default camera `ratio: 1` causes a >100 s first frame at 25k nodes — always set an explicit ratio ≠ 1.**
- [x] **(T1.5)** [O] New exporter `graphify/exporters/webgl_html.py` using the T1.4 winner. Old vis-network exporter stays intact behind `--legacy-viz` (do not delete it — reviewability). Remove the `MAX_NODES_FOR_VIZ` cap on the new path.

**T1.5 results (26-08-04):** `to_webgl_html()` ships Sigma.js 3.0.3 + graphology 0.26.0 as vendored UMD bundles under `graphify/exporters/vendor/` (262 KB, MIT, inlined as `<script>` bodies — `html.py`'s unpkg `<script src>` is gone on this path). Measured on the 25k montrai fixture (25,296 nodes / 71,983 edges), Chrome on an M5, `file://`, cold isolated profile: **page load → first painted frame 596 ms** (5x under the PRD's 3 s bar), 14–23 ms frames across zoom ratios 1.05 → 0.02, **0 external requests, 0 console errors**. The 2k fixture opens in 139 ms. Layout is computed at export time when `graph.json` has no `x`/`y` (22 s at 25k, 5 s at 2k) and reused verbatim when it does. Three things a later task should know: (1) **The T1.4 camera-ratio landmine was reproduced on this exact build and the mitigation is load-bearing** — forcing the emitted ratio to exactly 1.0 with the JS guard removed never reached a first frame in 45 s; with the guard the same file renders in 590 ms. The guard is doubled (Python `_safe_camera_ratio()` + a JS `camera.on('updated')` re-guard) so no interaction can drift back onto it, and `tests/test_webgl_html.py` asserts both. (2) **The 25k payload is 20 MB**, of which edges are 12.5 MB — ~6 MB of that is the repeated `"source":`/`"target":` JSON key names, not data. T1.8 gets the biggest single win by emitting edges as positional tuples with a `edge_fields` header; node ids stay strings so per-community chunking is unaffected. Node `community` is already a first-class int field, which is the partition key T1.8 needs. (3) `watch.py`'s rebuild path still calls the legacy `to_html` and therefore still hits the 5000-node cap — deliberately out of scope here to keep the diff reviewable; wire it when T1.6 lands.
- [x] **(T1.6)** [S] Port the existing sidebar UX from `exporters/html.py` into the new exporter: search, node info panel, neighbor list, community legend, stats. Swap only the canvas layer. Keep the XSS discipline exactly (HTML-escape before injection; escape `</script>` in embedded JSON).

**T1.6 results (26-08-04):** Search, node info + neighbor list, and a checkbox community legend are wired into `webgl_html.py`'s glue script, adapted to Sigma/graphology's API rather than vis-network's: `renderer.getNodeDisplayData()` (Sigma's framed coordinates, not the raw graph `x`/`y`, which live in layout space — using raw coords would send the camera nowhere near the node) + `camera.animate()` for jump-to-node; `nodeReducer`/`edgeReducer` (not per-node dataset mutation) for community hide/filter and search dim/highlight, toggled by calling `renderer.refresh()`. Node payload gained a `source_location` field (file:line, not just file path) for the info panel. XSS discipline holds: every new DOM write goes through `createElement`/`textContent`, zero `innerHTML` anywhere in the emitted document (asserted by a dedicated regression test) — stricter than `html.py`'s escape-then-`innerHTML` approach, not a regression from it. `tests/test_webgl_html.py` grew from 25 to 35 cases (full suite: 4037 → 4047 passed, same 2 pre-existing FalkorDB failures, 0 new failures). Verified live in a browser (claude-in-chrome against a local HTTP server — the extension refuses `file://` navigation, so `file://` end-to-end opening is covered by the existing automated tests instead) on the 2k fixture: typing in search live-filters/dims the canvas and jumping to a result animates the camera and populates the panel; clicking a neighbor link click-through jumps and repopulates; unchecking a legend entry hides that community's ~556 nodes and their edges. One dead-end during verification: `window.SPRAWL.ready` took tens of seconds to flip in the automation harness, initially looking like a perf regression; reproduced identically on the untouched pre-T1.6 build via `git stash`, confirming it's `requestAnimationFrame` throttling on an unfocused automated Chrome window, not a code issue — visual rendering and every interaction were fast in every screenshot regardless. **Deviation from scope:** T1.5's note "wire it when T1.6 lands" refers to `watch.py`'s rebuild path still calling the legacy `to_html` (5000-node cap); that wiring was not part of this task's brief (sidebar UX only) and remains open — flagging for whichever task covers `watch.py` integration.
- [x] **(T1.7)** [O] Semantic zoom: level 0 = communities as sized region nodes (reuse `cluster.py` community data — the current aggregated fallback promoted to level-0 tiles); level 1 = community's file nodes on click/zoom-in; level 2 = symbol nodes where they exist. See `exporters/base.py` `COMMUNITY_COLORS` and `analyze.py` `_node_community_map`.

**T1.7 results (26-08-04):** Semantic zoom is on above **500 nodes** with **≥2 communities** (`SEMANTIC_ZOOM_MIN_NODES`; forceable either way via `to_webgl_html(semantic_zoom=...)`). 500 is a legibility number, not a performance one — fit-to-viewport at 1440x900 with Sigma's `labelGridCellSize: 90` / `labelDensity: 0.5` admits ~80 labels, so past a few hundred nodes the overview is a label-less dot cloud and the tiles carry strictly more information than what they replace. Camera-ratio thresholds, picked by watching the 2k fixture in Chrome rather than guessed: **level 0 above ratio 0.40, level 1 between 0.40 and 0.10, level 2 below 0.10**, with an **8% hysteresis dead band** on each boundary (a wheel notch is ~40% of a ratio, so a boundary landing without the band flickers). 0.40 is where ~13 of 34 communities fill the viewport and file labels stop colliding; 0.10 is where a single community fills it. `semantic_zoom_level()` in Python is the reference implementation the tests pin; the JS mirrors the five-line comparison but reads every constant from `meta.semantic_zoom`, so tuning lives in one place. Level-0 tiles are the old `html.py` aggregated meta-graph promoted as the PRD asks, plus two things it never had: a position (member centroid, for D5 spatial memory) and a size (sqrt of member count, floor 16 > `MAX_NODE_SIZE` 14 so a tile never reads as a node). They live in the *same* graphology graph as the real nodes, flagged `isTile` — a second graph would get its own coordinate framing and drift off the nodes it stands for. **Symbol nodes turned out to exist in this codebase's real extraction output**, but not as a `file_type`: `validate.py`'s `VALID_FILE_TYPES` are all file-level descriptors, so level 2 is derived structurally from the AST extractor's one-hub-per-file convention (`build._is_file_node_label`) — a node is level 2 when its `source_file` also holds a file-hub node and it isn't that hub. 2k fixture: 34 tiles → 423 files → 1650 total. Graphs with no symbols get `max_level: 1` and level 2 degrades to a pass-through, never a blank canvas. Three things a later task should know: (1) **Clustering routinely splits a file's hub node from its own symbols across communities** (found by a test that asserted otherwise) — a symbol's edges point at what it *calls*, not at the file it lives in, so "every file keeps a level-1 representative" is a whole-graph invariant, never a per-community one. T1.8's per-community chunking must not assume a chunk is self-contained per file. (2) Click and wheel deliberately do different things: the wheel changes the level globally (Google Maps), a tile click expands *that* community while holding the camera just above the level-0 boundary, so its neighbours stay tiles for context — verified rendering as 33 tiles + 159 file nodes at ratio 0.44. (3) Search is unchanged and still spans every node at every level: matches and the selected node force themselves visible past the level rule, and a search jump expands the target's community on the way in and lands at level 2. Verified live (puppeteer + real Chrome, `file://`, 1440x900): loads at level 0 with 34 named tiles, real mouse-wheel zoom walks 0 → 1 → 2 with no flicker across 14 notches, tile click gives the focus+context view, legend still filters tiles, **0 console errors** at every step. Screenshots of all three levels are in the T1.7 verification run. `tests/test_webgl_html.py` grew from 35 to 70 cases (full suite 4047 → 4082 passed, same 2 pre-existing FalkorDB failures).
- [ ] **(T1.8)** [O] Chunked payload: level-0 data inline; per-community chunks lazy-loaded from `graphify-out/viz/`. Initial payload <2 MB for a 100k-node graph. **Known trap:** `fetch()` of sibling files fails under `file://` in Chrome (CORS). Solution: emit chunks as `.js` files loaded via injected `<script src>` tags that call a registration function (JSONP-style) — script tags work from disk. Test the built HTML by double-clicking it, not via a dev server.
- [ ] **(T1.9)** [S] Render budget features: viewport culling; labels only above a zoom threshold; per-level edge budget (top-N edges by weight, configurable, default 2000 visible).
- [ ] **(T1.10)** [S] Heat overlay hook: renderer reads optional node attrs `scar_count` / `churn_score` and shades node/region intensity. Absent attrs → no overlay, zero errors. (Data arrives in M2.)
- [ ] **(T1.11)** [S] Tests for the exporter: output is valid standalone HTML, embedded JSON properly escaped, chunk files generated per community, legacy exporter still works, node/edge counts in output match graph.

**VERIFY M1 (acceptance = PRD M1)**
- [ ] **(T1.12)** [O] Fresh agent: run the full new export on the 25k montrai fixture. Pass = HTML generated with no cap, opens **<3s**, pan/zoom interactive, search + click-to-inspect work, semantic zoom navigates community → file. Use browser automation to measure open time and interaction; screenshot each zoom level.
- [ ] **(T1.13)** [S] Record the before/after GIF (upstream 10-min hang / cap error vs. new renderer) — launch content. Store under `docs/assets/`.

---

## M2 — Excavation pass (why-mining core)

- [ ] **(T2.1)** [S] Install + auth `gh` CLI (`brew install gh`, `gh auth login` — pause and ask Uves for the interactive auth step). Confirm `gh auth token` returns a token.
- [ ] **(T2.2)** [O] `graphify/excavate.py` deterministic harvester: `harvest(node, repo_root) -> HistoryBundle` via `git log -L <range>:<file>` per file-level node (fallback whole-file `git log --follow` when `source_location` absent). Collect shas, messages, authors, dates, size-capped diffs. **File-level nodes only** in v1 (R5 cost control).
- [ ] **(T2.3)** [O] GitHub enrichment behind `--github`: commits → PRs (`/commits/{sha}/pulls`), PR body, review comments, linked issues (`#N` + closes/fixes keywords → issue title/body/labels/state). Auth: `GITHUB_TOKEN` env or `gh auth token`. All fetches through `security.safe_fetch`; check `graphify/prs.py` and `ingest.py` for reusable plumbing **before** writing new HTTP code. PR/issue threads are the primary signal; git-only mode is the degraded fallback (Finding C).
- [ ] **(T2.4)** [O] Caching + resumability: every API response cached keyed by (repo, sha/PR#/issue#) extending `cache.py`'s pattern; progress manifest so re-runs skip completed nodes; rate-limit backoff. No unbounded API usage.
- [ ] **(T2.5)** [S] Deterministic pre-pass (no LLM): `churn_score` (commit frequency × recency decay), `scar_count` (fix/revert/hotfix-classified commit count), docstring/export-based `summary`. This makes `--no-llm` useful and powers the M1 heat overlay offline.
- [ ] **(T2.6)** [O] LLM distiller (opt-in): `distill(node, HistoryBundle) -> IntentRecord` via `llm.py` backends; add Ollama/OpenAI-compatible base-URL option (verify whether `llm.py` already supports base-URL override before adding). Intent schema exactly as PRD M2.2 (extends node-summaries RFC: `summary`, `why`, `scars[]`, `gotchas[]`, `deprecated`, `churn_score`, `scar_count`, `generated_by`, `summary_version`, `source_confidence`, `excavated_at_commit`).
- [ ] **(T2.7)** [O] Anti-hallucination discipline in the distiller prompt: every `why`/`scars` claim must cite commit/PR refs; claims without refs are dropped in post-processing, not just discouraged. `source_confidence: EXTRACTED` only when quoting/paraphrasing an explicit statement (store supporting refs); `INFERRED` for diff-pattern deductions.
- [ ] **(T2.8)** [S] Extend `validate.py` for all new node fields; extend tests. GitHub-sourced text passes `sanitize_label()` + size caps before storage.
- [ ] **(T2.9)** [S] CLI: `graphify excavate [path] [--github] [--no-llm] [--backend X] [--limit N]` + docs in README.

**VERIFY M2 — R1 GATE (stops the line)**
- [ ] **(T2.10)** [O] Run excavation on one CloudFold repo + one PR-culture-rich famous OSS repo (fastapi or excalidraw). **PASS** = ≥5 scar-stories per repo a maintainer would call true and interesting, each with valid commit/PR citations (spot-check citations resolve to real commits/PRs that support the claim). **FAIL = STOP: do not build M3/M5. Write findings to `docs/plan/` and report to Uves for re-scoping per 5W R1.**

---

## M3 — `graphify ask` (answer-first query)

- [ ] **(T3.1)** [O] `graphify/ask.py` + CLI `graphify ask "<question>"` + MCP tool in `serve.py`. Pipeline: candidate retrieval (existing query machinery + lexical match over intent fields) → ranking → ≤250-word synthesized answer with file:line citations.
- [ ] **(T3.2)** [O] Ranking per DECIDE-2 recommendation: BM25 + intent-field boosts first (zero new deps). Demote graph-adjacent-but-topically-unrelated nodes (score topical similarity between question and node summary; never trust adjacency alone — the `button.tsx` failure mode). Add embeddings only if T3.5 fails.
- [ ] **(T3.3)** [O] Docs-verbatim-first (D6): if a hand-written doc node covers the question above a similarity threshold, return its excerpt first, graph synthesis second.
- [ ] **(T3.4)** [S] Token budget: assembled context ≤2000 tokens; extend `benchmark.py` to score `ask` vs old `query`. Node lists only behind `--verbose`.
- [ ] **(T3.5)** [O] **VERIFY M3:** ask Uves for the 10-question eval set (half doc-covered, half not) on the montrai project. Pass = the workflow-execution question matches `overview.md` content (files, registry, dispatcher, deprecation, resume pointers) ≤250 words with citations, and ≥8/10 usable answers. **Requires Uves input — pause here if the eval set doesn't exist yet.**

---

## M5 — `graphify biography` (viral artifact; PRD order runs M5 before M4)

- [ ] **(T5.1)** [O] `graphify biography` exporter: single self-contained HTML (M1 styling discipline) + `--md` variant, with sections: hero (repo stats + level-0 mini-map with heat overlay), oldest surviving code, top-10 most scarred (with incident narratives + citations), the graveyard (deleted/replaced approaches from `deprecated` + revert/removal commits), the load-bearing hack (max churn × centrality × gotcha-count), timeline eras (cluster commit activity, label via distiller).
- [ ] **(T5.2)** [O] Public-URL end-to-end: `graphify biography <github-url>` — shallow-clone → build → excavate (`--limit` default for cost sanity) → render. One command, zero config beyond API key or local model (D8).
- [ ] **(T5.3)** [S] Extend `wiki.py` (or a parallel module) to emit `docs/`-style module overviews from intent fields — the "generated docs folder" output.
- [ ] **(T5.4)** [S] Tests: biography renders with partial data (nodes lacking intent fields), empty-section handling, markdown variant parity.

**VERIFY M5**
- [ ] **(T5.5)** [O] Generate biographies for 2 famous OSS repos. Pass = Uves would publish the stories unedited (layout tweaks allowed). Present both to Uves for judgment — this acceptance is his call, not the agent's.

---

## M4 — Drift detection (retention hook)

- [ ] **(T4.1)** [O] Wire into `hooks.py` + `watch.py` flag path: on rebuild/commit, changed nodes via `affected.py` → queue incremental re-excavation (cache-cheap); if code changed materially (diff-size threshold) but `why`/`gotchas` unchanged after re-distill → tag `drift: possible`.
- [ ] **(T4.2)** [S] Surface drift: "Intent drift" section in `GRAPH_REPORT.md` + viz badge in the M1 renderer. Validate `deprecated.replacement` targets still exist (reuse `reflect.py`'s dead-node-dropping pattern).
- [ ] **(T4.3)** [S] CLI `graphify drift`: list flagged nodes, `--fix` forces re-excavation.
- [ ] **(T4.4)** [S] Cache keyed on (content-hash + history-hash) so unchanged nodes cost zero — the moat is near-zero incremental cost (D3).

**VERIFY M4**
- [ ] **(T4.5)** [S] Fresh agent, per PRD acceptance: edit one function's behavior in a test repo, rebuild → exactly that node re-excavated, siblings untouched (assert via cache hit counts), drift section appears in report.

---

## M6 — Forward capture + reflect loop (post-launch)

- [ ] **(T6.1)** [O] Commit-time capture via `hooks.py`: agent-session context note (what was asked, decided, constraints) into `graphify-out/memory/` in `reflect.py`'s doc format, `generated_by: "captured"`. DECIDE-3 default: memory-dir only; `git notes` mirroring behind a flag.
- [ ] **(T6.2)** [S] Redaction before write: `security.sanitize_label` + key/token regex pass. Add tests with planted fake secrets.
- [ ] **(T6.3)** [O] Wire `reflect.py` time-decayed useful/dead_end/corrected scores into M3 ranking.
- [ ] **(T6.4)** [S] **VERIFY M6:** after 10 saved results with mixed outcomes, `ask` demonstrably re-ranks (known dead-end drops below corroborated useful on the same question).

---

## Launch checklist (after M5 verify, before public release)

- [ ] **(TL.1)** [S] Generate the project's own `docs/` using `docs/plan/my-documentation-prompt.md` (tier-assess first; it will be Tier 2–3). Sprawl should eat its own dog food.
- [ ] **(TL.2)** [O] DECIDE-0 with Uves: confirm product name (working name: sprawl), then rename package/CLI/import paths + README.
- [ ] **(TL.3)** [S] License/NOTICE final review + graphify attribution in README (R6/D2).
- [ ] **(TL.4)** [S] Clean-machine install test: `uvx <tool> biography <url>` works on a fresh environment; README quickstart ≤3 lines.
- [ ] **(TL.5)** [S] Launch assets: M1 before/after GIF, 2 famous-repo biographies, draft launch post ("The N weirdest pieces of code in <repo> — and the incidents that created them"). Public story is the Decision Shadow problem — do not mention virality intent in materials (D1).

---

## Baseline notes (fill in at T0.2)

- Test count: 3978 total — 3975 passed, 2 failed, 1 skipped (`uv run pytest tests/ -q --tb=short`, 6:45 wall). The 2 failures are both in `tests/test_falkordb_integration.py` (`test_push_to_falkordb_creates_expected_graph`, `test_push_to_falkordb_is_idempotent`) — environment issue, not a code bug: this machine's local Redis at `localhost:6379` answers `PING` but doesn't have the FalkorDB/RedisGraph module loaded, so `GRAPH.QUERY` is an unknown command. Not a regression to fix here. `uv sync --all-extras` (91s) resolved cleanly, zero dependency failures — reverted the resulting `uv.lock` marker churn (non-`--frozen` resolution on this machine/Python combo) to keep this a read-only verification pass.
- Pipeline runtime on sample repo: `uv run graphify extract graphify --code-only` (headless AST-only extraction, no LLM/API key) on graphify's own source tree (80 code files) completed in **~30s**, producing `graphify-out/{graph.json (2168 nodes, 4351 edges, 128 communities), .graphify_analysis.json, manifest.json, cache/}`. `graph.json` is valid node-link JSON with `source_file`/`source_location`/`community` on nodes, matching the PRD's "working baseline" description.
- Anything the PRD got wrong about the codebase: (1) Version mismatch — PRD/5W "Environment facts" say the fork is v0.9.29; the imported tree is actually **v0.9.32** (`pyproject.toml` `version = "0.9.32"`, package name `graphifyy`). (2) `graphify/layout.py` does **not** exist yet — correctly so, since PRD M1.1 describes it as a new module to be created in T1.1, not an existing one; confirmed absent, no discrepancy. (3) `MAX_NODES_FOR_VIZ` **does** exist in `graphify/exporters/html.py` (line 13, value `5_000`) exactly as the PRD's M1 "Problem (verified)" section claims — confirmed, no discrepancy. (4) No Makefile exists; the test/build commands live in `.github/workflows/ci.yml` and README's "Development setup"/"Running tests" sections (`uv sync --all-extras --frozen` in CI, `uv run pytest tests/ -q` per README) — worth noting since the task list doesn't point to either explicitly.
