# PRD — Code Archaeology Engine on Graphify (HANDOFF TO CLAUDE CODE)

**Read first:** `GRAPHIFY-FORK-5W.md` (same directory) — the WHY behind every decision here. Do not re-litigate settled decisions (5W §5) without new evidence; do surface new evidence.

**Repo:** fork of graphify at `uvesarshad/graphify`, v0.9.29, Python, `uv`-managed (`pyproject.toml`, `uv.lock`).

> **Status update (26-08-09) — the product is named `sprawl` (DECIDE-0, executed in TL.2).** Package `sprawl/`, CLI `sprawl <command>`, output dir `sprawl-out/`, env vars `SPRAWL_*`. **This PRD is left as written on 2026-07-28**, so every `graphify/<file>.py` path below is today `sprawl/<file>.py`, every `graphify <command>` is `sprawl <command>`, and `graphify-out/` is `sprawl-out/`. Upstream attribution to the graphify project is unchanged and still lives in README Credits, NOTICE and LICENSE.
**Working baseline verified 2026-07-28:** pipeline `detect → extract → build_graph → cluster → analyze → report → export`; nodes carry `source_file` + `source_location`; extraction validated by `validate.py`; tests one-file-per-module under `tests/`.

**AGENT NOTE (global):** This PRD is module-sequenced by ship value: M1 is standalone and ships first. Each module has its own acceptance criteria — do not start M(n+1) until M(n)'s criteria pass. Follow upstream's existing patterns (plain dicts between stages, no shared state, side effects only in `graphify-out/`). One test file per new module under `tests/`, per `ARCHITECTURE.md`.

**AVOID (global):**
- Do not run LLM calls in the default pipeline path. Everything LLM-backed is opt-in behind a flag, per the node-summaries RFC's constraint ("preserve offline, deterministic behavior by default").
- Do not break `graph.json` backward compatibility — additive fields only.
- Do not touch `security.py` invariants: all external input (URLs, paths, labels) passes through existing validators; new GitHub-API content must go through `sanitize_label()` / size caps before storage or HTML injection.
- Do not bypass `validate.py` — extend its schema for new fields instead.

**DECIDE-0 (before launch, not before code):** product name + rename mechanics (see 5W §7). Code under the fork name until then; keep all new modules import-path-clean so a rename is a find/replace.

---

## M1 — LARGE-GRAPH VIZ (ship first; standalone win)

**Problem (verified):** `graphify/exporters/html.py` uses vis-network + `forceAtlas2Based` physics client-side; `MAX_NODES_FOR_VIZ = 5_000` hard cap; above it → ValueError or aggregated-blob fallback. At 25k nodes: 10+ min hang, frozen pan/zoom. See 5W §2.3.

### M1.1 Server-side layout precompute
- New module `graphify/layout.py`: `compute_layout(G, prev_positions: dict | None) -> dict[node_id, (x, y)]`.
- Backend: `igraph` DrL for >2k nodes (add `python-igraph` to `pyproject.toml`); NetworkX spring layout acceptable below 2k. Target: 25k nodes laid out in <30s on a laptop.
- **Incremental stability:** accept `prev_positions` from the existing `graph.json`; pin unchanged nodes, re-layout only nodes in the changed neighborhood (reuse `affected.py` to compute it). Store positions as `x`, `y` node attributes in `graph.json` via the existing `to_json` path.
- **AGENT NOTE:** stability across rebuilds is a feature requirement, not nice-to-have — spatial memory is half the product (5W D5). Add a test asserting that re-running layout with 1 changed file moves <5% of pinned nodes.
- **AVOID:** any layout computation in the browser. The HTML receives final coordinates only.

### M1.2 WebGL renderer
- Replace vis-network in a NEW exporter `graphify/exporters/webgl_html.py` (leave the old exporter intact behind `--legacy-viz` for one release; **AVOID** deleting it in the same PR — reviewability).
- Renderer: **Sigma.js v3 + graphology** (mature, MIT, handles 50k+). **DECIDE-1:** if during implementation cosmos.gl proves materially better for our node counts and is embeddable as a single self-contained HTML (no build step, CDN or inlined), prefer it; otherwise Sigma. Constraint either way: output must remain ONE self-contained .html file that opens from disk (upstream's current UX — do not require a dev server).
- Preserve existing sidebar features (search, node info, neighbors, community legend, stats) — port the DOM/UX from `html.py`, swap only the canvas layer.
- Keep the XSS discipline already present in `html.py` (HTML-escape before injection; escape `</script>` in embedded JSON).

### M1.3 Semantic zoom (Google-Maps model)
- Zoom level 0: communities as sized region nodes (data already computed by `cluster.py`; the current "aggregated fallback" becomes this level, promoted from consolation prize to level-0 tiles).
- Zoom level 1: click/zoom into a community → its file nodes.
- Zoom level 2: file → symbol nodes (only if symbol nodes exist in the graph).
- **Chunked payload:** split node/edge data per community; embed level-0 inline; lazy-load community chunks (from sibling JSON files in `graphify-out/viz/`) on expand. Initial payload target <2 MB for a 100k-node graph.
- Viewport culling; labels only above a zoom threshold; per-level edge budget (render top-N edges by weight, N configurable, default 2000 visible).
- **SEE:** `exporters/base.py` for `COMMUNITY_COLORS`; `analyze.py` `_node_community_map`.

### M1.4 Heat overlay (stub now, data later)
- Renderer reads optional node attrs `scar_count`, `churn_score` and shades node/region color intensity. Ship the rendering hook in M1; the data arrives in M2. Zero coupling: absent attrs → no overlay.

**Acceptance (M1):** Uves's 25k-node project → HTML generated with no cap, opens <3s, pans/zooms at interactive framerate, search + click-to-inspect work, semantic zoom navigates community → file. Record the before/after GIF (upstream 10-min hang vs. fork) — this is launch content (5W D4).

---

## M2 — EXCAVATION PASS (the unique core: why-mining)

**Thesis:** the graph node's `source_file` + `source_location` is the join key: node → `git log -L` line-range history → commit set → PRs → review comments → linked issues. Distill per node into structured intent. See 5W §2.4, Finding B.

### M2.1 History harvester — `graphify/excavate.py` (deterministic, no LLM)
- `harvest(node, repo_root) -> HistoryBundle`: for each file-level node, collect via `git log -L <range>:<file>` (fallback: whole-file `git log --follow` when `source_location` is absent/whole-file): commit shas, messages, authors, dates, diffs (size-capped).
- **Clarified in T2.2 (26-08-04):** in this codebase a file-level node's `source_location` is literally `"L1"` — the whole-file marker `build.graph_has_legacy_ids`, `affected._prefer_file_node` and `serve` already key off, *not* a one-line range. So the "whole-file/`--follow`" branch above is the **normal** path for v1's file-level scope, and `-L` is the branch reserved for nodes carrying a genuine range (symbol-level, post-v1). Both are implemented; `-L` degrades to `--follow` when git rejects the range.
- GitHub enrichment (opt-in flag `--github`): map commits → PRs (REST: `/commits/{sha}/pulls`), pull PR body, review comments, linked issues (parse `#N` + `closes/fixes` keywords, fetch issue title/body/labels/state). Auth via `GITHUB_TOKEN` env or `gh auth token`.
- **AGENT NOTE:** PR/issue threads are the primary signal, commit messages secondary — "keystrokes, not intent" (5W Finding C, R1). Build the GitHub path as core, not optional polish; git-only mode is the degraded fallback.
- **AVOID:** unbounded API usage. Cache every response keyed by (repo, sha/PR#/issue#) — extend `cache.py`'s semantic-cache pattern; excavation must be resumable (write progress manifest; re-run skips completed nodes). Respect rate limits with backoff.
- **SEE:** `graphify/prs.py` and `graphify/ingest.py` — check for reusable GitHub/HTTP plumbing before writing new; all fetches through `security.safe_fetch`.
- **Corrected in T2.3 (26-08-04)**, all verified against the live API:
  - **Forks need a parent fallback.** `/commits/{sha}/pulls` answers for a fork (it searches the whole fork network), but `/pulls/{n}`, `/pulls/{n}/reviews`, `/pulls/{n}/comments` and `/issues/{n}` all **404** on one. This repo's own remote is a fork, so without resolving `parent.full_name` (one cached `GET /repos/{owner}/{repo}`) excavating it would return nothing. Per-PR detail actually prefers the PR payload's own `base.repo.full_name`, which is exact rather than inferred.
  - **`/commits/{sha}/pulls` already returns the full PR object** (title, body, state, `merged_at`, `user`, `labels`, `base.repo.full_name`), so no separate `GET /pulls/{n}` is needed.
  - **"Review comments" is three endpoints, not one**, and each carries a distinct signal: `/pulls/{n}/reviews` (verdict + summary prose), `/pulls/{n}/comments` (line-anchored notes), `/issues/{n}/comments` (the conversation thread).
  - **`gh api` has no built-in rate-limit backoff**, and plain `gh api` exposes neither the HTTP status nor the rate-limit headers — use `gh api -i` and parse the status line yourself (its output is CRLF).
  - **Auth ordering as built:** `GITHUB_TOKEN`/`GH_TOKEN` → `security.safe_fetch` (which gained an optional, default-off `headers=` argument for this, plus cross-origin credential stripping in its redirect handler); otherwise the `gh` CLI, whose keyring token needs no env var and is what makes the flag work out of the box.

### M2.2 Intent distiller (LLM, opt-in)
- `distill(node, HistoryBundle) -> IntentRecord` via `llm.py` backends (Claude/Gemini/OpenAI) + add an Ollama/OpenAI-compatible local endpoint option (base-URL override likely already possible in `llm.py` — verify before adding).
- **Verified in T2.6 (26-08-04), and the answer is "already there" — nothing was added.** `llm._resolve_ollama_base_url` honours `OLLAMA_BASE_URL` verbatim and normalises Ollama's own `OLLAMA_HOST` (bare port, `:port`, scheme-less host, missing `/v1`), and `llm.BACKENDS["ollama"]` is a plain OpenAI-compatible entry, so llama.cpp / vLLM / LM Studio are reachable by pointing that variable at them. The only new local-model code is a loopback liveness probe in `distill.py` so a *running* Ollama can be auto-selected when no variable is set at all.
- **Also corrected in T2.6:** the PRD's "zero config beyond an API key or local model" (D8) understates what the tree supports. `llm.BACKENDS` already carried a `claude-cli` backend that shells out to an authenticated Claude Code CLI, needing **no key and no local model**; T2.6 adds a matching `codex-cli` and makes both auto-detectable. The distiller is therefore usable out of the box by anyone who already has one of those CLIs, which is the friction-free path D8 actually wants.
- **Schema (extends node-summaries RFC — 5W D7):** written as node attrs in `graph.json`:
  ```json
  {
    "summary": "one bounded sentence — what this file is responsible for",
    "why": "why it exists / the problem it was introduced to solve",
    "scars": [{"desc": "defensive check added after prod incident", "commit": "sha", "pr": 482, "date": "..."}],
    "gotchas": ["auth rate-limit fails closed; AI rate-limit fails open"],
    "deprecated": {"is": false, "replacement": null, "since": null},
    "churn_score": 0.0,
    "scar_count": 0,
    "generated_by": "excavation-llm|excavation-deterministic|hand-doc|captured",
    "summary_version": 1,
    "source_confidence": "EXTRACTED|INFERRED",
    "excavated_at_commit": "sha"
  }
  ```
- `source_confidence`: EXTRACTED when the claim quotes/paraphrases an explicit PR/issue/commit statement (store the supporting sha/PR# refs); INFERRED when deduced from diff patterns. Mirrors upstream's edge-confidence taxonomy.
- Deterministic pre-pass (no LLM): `churn_score` (commit frequency × recency decay), `scar_count` (count of fix/revert/hotfix-classified commits), docstring/export-based `summary` — so `--no-llm` still yields value and the heat overlay works offline.
- **AVOID:** hallucinated history. The distiller prompt must require citing commit/PR refs for every `why`/`scars` claim; drop claims without refs. Quality bar = git-why's narrative level (5W Finding B example).
- **AVOID:** symbol-level excavation in v1 — file-level nodes only (RFC constraint, cost control R5).
- Extend `validate.py` for the new fields.
- CLI: `graphify excavate [path] [--github] [--no-llm] [--backend X] [--limit N]`.

**Acceptance (M2) — this is the Week-1 R1 gate:** run on one CloudFold repo + one famous OSS repo (suggest: fastapi or excalidraw — PR-culture-rich). PASS = ≥5 scar-stories per repo that a maintainer would call true and interesting, each with valid commit/PR citations. FAIL = stop, report findings, re-scope per 5W R1 before building M3/M5 on top.

---

## M3 — `graphify ask` (answer-first query)

**Failure to kill (verified by Opus test):** current `query` returned 224 BFS nodes with `button.tsx`-class noise for "how does workflow execution work". Win condition: a ~200-word cited answer (5W §2.2).

- New `graphify/ask.py` + CLI `graphify ask "<question>"` + MCP tool in `serve.py`.
- Pipeline: (1) candidate retrieval — existing query machinery + lexical match over intent fields; (2) rank: intent-text relevance × community coherence (demote graph-adjacent-but-topically-unrelated nodes — score topical similarity between question and node summary, don't trust adjacency alone) × `reflect` lesson scores when present (M6); (3) synthesize ≤250-word answer from top-k nodes' intent fields + edges, with file:line citations; (4) **docs-verbatim-first (5W D6):** if a hand-written doc node (graph already ingests `docs/*.md`) covers the question above a similarity threshold, return its excerpt first, graph synthesis second.
- Token budget: full answer path ≤2000 tokens context assembled — measure with `benchmark.py`'s corpus-vs-subgraph comparison, extend it to score `ask` vs old `query`.
- **AVOID:** returning node lists as the primary output. Nodes go in a `--verbose` appendix.
- **DECIDE-2:** embedding model for ranking — local (sentence-transformers, adds a heavy dep) vs API vs pure-lexical BM25 first. Recommendation: ship BM25 + intent-field boosts first (zero deps), add embeddings only if the acceptance eval fails.

**Acceptance (M3):** on Uves's 3,464-file project, the workflow-execution question returns an answer matching `overview.md`'s content (file names, registry, dispatcher, deprecation, resume pointers) in ≤250 words with citations, and a 10-question eval set (Uves writes it, half doc-covered half not) scores ≥8/10 usable answers.

---

## M4 — DRIFT DETECTION (the retention hook; automates `how-to-docs-update.md`)

- On rebuild/commit (wire into `hooks.py` + `watch.py` flag path): compute changed nodes via `affected.py`; for each, compare `excavated_at_commit` vs current → queue incremental re-excavation (M2, cache-cheap); if code changed materially (diff size threshold) but `why`/`gotchas` unchanged after re-distill, tag node `drift: possible` — surfaced in `GRAPH_REPORT.md` section "Intent drift" and as a viz badge.
- Also validate `deprecated.replacement` targets still exist in the graph (reuse `reflect.py`'s dead-node-dropping pattern).
- `graphify drift` CLI: list flagged nodes, `--fix` to force re-excavation.
- **AGENT NOTE:** this module is the moat vs. one-shot generators (5W D3) — incremental cost must stay near-zero (cache keyed on content-hash + history-hash so unchanged nodes are free).

**Acceptance (M4):** edit one function's behavior in a test repo, rebuild → exactly that node's intent re-generated; sibling nodes untouched (assert via cache hit counts); drift section appears in report.

---

## M5 — `graphify biography` (the viral artifact)

- Single self-contained HTML (styling discipline of the M1 exporter; also `--md` for a markdown version) assembled from M2 data:
  1. Hero: repo name, age, node/edge/community counts, mini-map thumbnail (M1 level-0 with heat overlay).
  2. **Oldest surviving code** (earliest-commit nodes still present).
  3. **The most scarred** (top-10 by `scar_count`): each with its incident narrative + citations.
  4. **The graveyard**: significant deleted/replaced approaches (mine `deprecated` + revert/removal commits).
  5. **The load-bearing hack**: highest (churn × centrality × gotcha-count) node.
  6. **Timeline**: eras of the codebase (cluster commit activity into periods, label via distiller).
- `graphify biography <github-url>` must work on a public URL end-to-end: shallow-clone → build graph → excavate (`--limit` for cost sanity) → render. One command, zero config beyond an API key or local model (5W D8).
- **AVOID:** shipping M5 before the M2 acceptance gate passes — the biography is only as good as the excavation.
- Extend `wiki.py` (or parallel module) to also emit `docs/`-style module overviews from intent fields — the "hand your client a generated docs folder" output (5W §2.2 fusion thesis).

**Acceptance (M5):** biographies generated for 2 famous OSS repos are good enough that Uves would publish them as the launch post without manual editing of the stories (layout tweaks allowed).

---

## M6 — FORWARD CAPTURE + REFLECT LOOP (after launch)

- Commit-time capture: extend `hooks.py` to file an agent-session context note (what was asked, what was decided, constraints) into `graphify-out/memory/` in `reflect.py`'s existing doc format; provenance `generated_by: "captured"`. Mechanic per Agent Note precedent (5W D9); **DECIDE-3:** store in `graphify-out/memory/` only (simple, current pattern) vs also mirror to `git notes` (portable, team-shareable). Default: memory-dir first; git-notes behind a flag.
- Wire `reflect.py`'s time-decayed useful/dead_end/corrected node scores into M3 ranking (the flywheel: the tool gets better with use).
- **AVOID:** capturing secrets — pass captured text through redaction (at minimum: `security.sanitize_label` + a key/token regex pass) before writing.

**Acceptance (M6):** after 10 saved results with mixed outcomes, `ask` demonstrably re-ranks (a known dead-end source drops below a corroborated useful one on the same question).

---

## BUILD ORDER & LAUNCH CHECKLIST

1. **M1** (weekend-scale) → record before/after GIF.
2. **M2** → run the R1 acceptance gate. STOP and report if it fails.
3. **M3** → run the 10-question eval.
4. **M5** → generate famous-repo biographies → launch post ("The N weirdest pieces of code in <repo> — and the incidents that created them") + GIF + `uvx <tool> biography <url>` one-liner.
5. **M4**, then **M6** for retention.

Pre-launch (from 5W R6/D2/DECIDE-0): license/NOTICE compliance review, attribution to graphify in README, product rename, `uvx`/pipx install path tested on a clean machine, README quickstart ≤3 lines.

**AGENT NOTE (final):** when you discover something this PRD got wrong about the codebase (a module that doesn't exist as described, a better upstream hook), fix the PRD file in the same PR as the code and note the correction — these two documents are living artifacts, and drift in them is the same disease this product exists to cure.
