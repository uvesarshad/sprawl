# Graphify Fork — The 5W Document

**Purpose of this file:** the complete record of WHY this project exists, WHAT we decided, WHO it's for, WHERE the evidence came from, and WHEN/in what order conclusions were reached. The companion file `PRD-HANDOFF.md` covers HOW. If a future session (human or agent) questions a decision, the backing is here — do not re-litigate without new evidence.

**Date:** 2026-07-28
**Owner:** Uves (Montr AI Labs / CloudFold Studio)
**Status:** Design locked, pre-implementation
**Distribution decision:** Open source, distinct product name (not "graphify fork"), viral launch strategy. Commercial angle deferred to post-traction.

> **Status update (26-08-09) — D2 / DECIDE-0 is executed.** The distinct product name is **`sprawl`**, and the rename landed in TL.2: the package is `sprawl/`, the CLI is `sprawl` (`sprawl-mcp` for the MCP server), output goes to `sprawl-out/`, and the env vars are `SPRAWL_*`. **The body of this document is the design record as written on 2026-07-28 and is left verbatim** — where it says "graphify", read it either as the upstream project (which it usually is, and which is still credited in README Credits / NOTICE / LICENSE) or as the pre-rename name of this codebase. Module paths quoted below as `graphify/<file>.py` are today `sprawl/<file>.py`.

---

## 1. WHO

- **Builder:** Uves — solo direction, implementation delegated to AI coding agents (Claude Code) via detailed PRD.
- **First users:** Uves's own repos (CloudFold's 26 projects, Montr AI platform — real 25k-node scale exists in-house) + open-source developers who run it on famous repos from the launch content.
- **The persona the product serves:** any developer or AI coding agent working in a codebase whose "why" lives in dead people's heads — commit history, closed PRs, resolved issues, departed teammates, or last month's agent session. The arxiv "Lore" paper (2603.15566) names this the **Decision Shadow**: deep context was transmitted orally (standups, PR review, hallway talk) and that assumption collapses when AI agents become primary code consumers.
- **Explicitly NOT the initial target:** enterprises buying a docs SaaS. That was considered (Montr/CloudFold commercial tooling) and deprioritized in favor of open-source viral distribution first. Rationale in §5, Decision D1.

## 2. WHAT (the core observation → the product)

### 2.1 Uves's original observation (verbatim intent)

Graphify (97.6k★, upstream: uvesarshad fork of the original) tells you **where** code is and its **blast radius**, but not **what the code does** or **why it exists in the first place** — "the true intelligence layer." A structural graph without intent is a map without street names.

### 2.2 The empirical test that framed everything (Opus 5 head-to-head, run by Uves)

Compared graphify against Uves's hand-maintained `docs/` system on a real 3,464-file project:

| | `docs/` (5.0 MB, hand-authored) | `graphify-out/` (33 MB, auto-generated) |
|---|---|---|
| "How does workflow execution work?" | One ~200-word paragraph in `overview.md`: exact file, node registry, trigger dispatcher, deprecated legacy engine, resume-pointer behavior. Complete and correct. | 224 BFS nodes, truncated at 2000-token budget, noisy — real hits mixed with graph-adjacent-but-irrelevant UI nodes (`button.tsx`, `dialog.tsx`, `badge.tsx`). Needed a second narrowed query. |
| Captures "why", deprecations, gotchas | Yes ("auth rate-limit fails closed, AI rate-limit fails open"), dated changelog, self-maintenance process (`how-to-docs-update.md`) | Structurally cannot — snapshots of current code carry no history/intent |
| Where the graph wins | — | Structural questions with no doc coverage: "what calls this," community membership, discovery in unfamiliar corners when you don't know the filename to grep |

**Notable finding:** graphify had ingested `docs/overview.md` itself as semantic nodes — the graph is partly *built from* the docs, not competing with them.

**Conclusions we drew (these are load-bearing):**
1. The win condition for any query feature is concrete: return the ~200-word `overview.md`-quality answer, not a node dump. This became the acceptance test for `ask` (PRD M3).
2. A well-maintained docs folder beats the graph on why-questions — so a product that just "generates docs" competes with free markdown + discipline. The defensible product must do what hand-maintenance cannot: stay true automatically at scale, and recover why from sources humans never mine.
3. Docs remain source of truth where they exist; the graph fills gaps and provides the join structure. Fusion, not replacement.

### 2.3 The second observation: large-graph visualization failure (Uves's field report)

On Uves's project, graphify created **25k nodes**. The HTML viz first failed to generate, then when generated took **10+ minutes to render** and was **unusable** (couldn't pan/zoom).

**Root cause, verified by reading the fork's source (`graphify/exporters/html.py`):**
- Renderer is **vis-network** with `forceAtlas2Based` **physics running client-side in the browser** — Canvas 2D + per-frame JS physics simulation. Fine to ~3k nodes, hopeless at 25k.
- Upstream knows: hardcoded `MAX_NODES_FOR_VIZ = 5_000` (line 13). Above it, export either raises ValueError (→ "HTML file was not created") or falls back to an aggregated community-blob view. `GRAPHIFY_VIZ_NODE_LIMIT` env var can raise the cap — which is what produced the 10-minute frozen canvas: browser physics trying to settle 25k nodes.
- **Upstream's answer to large codebases is "don't render them."** That is a product gap, not a bug — an architecture swap (precomputed layout + WebGL + semantic zoom) fixes it and nobody in the adjacent tool space renders large code graphs well. Full design in PRD M1.

### 2.4 What the product IS (final synthesis)

**Code archaeology on a knowledge graph, with a map you can actually use.** Three fused layers:

1. **Structure** (graphify's existing graph: nodes, edges, communities, blast radius) — the join key.
2. **Intent** ("why" mined from git history, PR threads, review comments, linked issues, per graph node; plus forward capture of agent-session context) — the layer no wiki-generator has.
3. **Rendering** (precomputed layout, WebGL, semantic zoom, scar/churn heat overlay) — usable at 25k–100k+ nodes, which upstream and competitors cannot do.

Positioning line: **"`git blame` tells you who. This tells you why."**
Visual line: **"Google Maps for your codebase, with battle scars."**

## 3. WHERE (evidence sources)

### 3.1 Repo recon (fork cloned and read, 2026-07-28, v0.9.29)

Upstream already left mounting points — this materially de-risked the build:

| Asset in tree | What it is | How we use it |
|---|---|---|
| `docs/node-summaries-rfc.md` | Open, unimplemented RFC for per-file `summary` fields on nodes; deterministic-first; explicitly leaves "opt-in LLM backend" open; defines `generated_by` + `summary_version` fields | Our intent schema extends this RFC's shape (compatibility + upstream-PR optionality). RFC explicitly punted on why/gotchas/deprecation — that's our lane. |
| `graphify/wiki.py` | Generates Wikipedia-style article per community + god-node articles | Extend to emit `docs/`-style module overviews from the intent layer (PRD M5 output path) |
| `graphify/reflect.py` | Deterministic work-memory: `save-result` files Q&A outcomes; `reflect` aggregates useful/dead_end/corrected into time-decayed, corroboration-gated lessons | Feed scores into `ask` ranking (PRD M6) — the in-repo data flywheel |
| `graphify/llm.py` | Direct API path (Claude/Gemini/OpenAI) with file slicing, parallel executor; default pipeline uses Claude Code subagents via skill.md | Backend for excavation-pass distillation; BYO-key + Ollama support builds on this |
| `graphify/affected.py`, `watch.py`, `hooks.py`, `cache.py` | Blast radius, file watching, hooks, semantic cache | Incremental re-excavation + drift detection (PRD M4), incremental re-layout (PRD M1) |
| `graphify/exporters/html.py` | vis-network Canvas 2D + browser physics, 5k cap | The thing PRD M1 replaces |
| Extraction schema (`ARCHITECTURE.md`) | nodes carry `source_file` + `source_location`; edges carry `confidence: EXTRACTED/INFERRED/AMBIGUOUS` | `source_location` is the join key to `git log -L`; confidence taxonomy extends naturally to mined intent |

### 3.2 Landscape research (web, 2026-07-28)

**Finding A — the auto-wiki space is saturated. Do not enter it.**
DeepWiki (Cognition/Devin — talk-to-your-repo docs, free for OSS), CodeWiki (ACL 2026, open-source, multi-agent repo documentation), repowise (self-hosted DeepWiki alt), Google's Gemini-powered repo wiki/diagram/chat tool, Zread, Vibedocs, DeepDocs (auto-syncs docs with code changes on GitHub). A "graphify that generates docs" is the ~9th entrant against Cognition and Google. Zero viral potential, zero moat.
Sources: toolify.ai/alternative/deepwiki-by-congnition; producthunt.com/products/deepwiki-by-congnition/alternatives; champsignal.com/competitors/deepwiki.org; repowise.dev/blog/comparisons/repowise-vs-deepwiki; github.com/FSoft-AI4Code/CodeWiki; aikaptan.com/alternatives/deepwiki

**Finding B — the "why" layer is demanded, named in research, and only attacked by fragments. Enter here.**
- Demand signal: practitioners report agents suggest deprecated patterns, miss architectural constraints, contradict recent refactors — "agents see code as it exists now, not as it evolved" (theaistack.dev/p/git-memory). Papers show commit-history-as-context improves accuracy in large codebases.
- Research naming: arxiv 2603.15566 ("Lore") — the **Decision Shadow**; proposes commit messages as structured knowledge protocol with an `/ask` skill for original intent.
- Existing tools are all point solutions:
  - **git-why** (github.com/muin-company/git-why): AI-explains git blame for ONE code location on demand. Output quality proof: "the commented-out strict-mode regex was an attempted fix that broke legitimate addresses in production — kept as documentation of what NOT to do." Proves the narrative quality ceiling is high. Does not do repo scale, structure, or persistence.
  - **Agent Note** (dev.to/wasabeef): git-notes capture of AI-session context per commit. Forward-only; no mining of the past; no graph.
  - **Git AI** (git-ai-project): AI attribution per line via git notes. Provenance, not intent.
  - **Cursor Conversations MCP**: links Cursor chats to commits. Single-editor, forward-only.
- **The gap nobody fills:** repo-wide why-mining (commits + PRs + review threads + issues) **joined to a structural graph** (the join: node → `source_location` → `git log -L` → commits → PRs → issues), persisted, queryable, drift-corrected, with forward capture. Graphify is uniquely positioned because it already owns the join key.

**Finding C — commit messages alone may be too weak; PR/issue threads are the gold.**
"Git history is a record of keystrokes, not intent" — 'fix bug', 'WIP' (agenticskillset.org). Therefore GitHub API integration (PR bodies, review comments, linked issues) is **core, not polish**. This produced Risk R1 and the Week-1 validation gate (§6).

**Finding D — viral mechanics precedent.**
GitDiagram went viral on "any repo URL → instant shareable artifact" with far less substance. DeepWiki's free-for-OSS play drove adoption. Lesson: the artifact is the marketing; one command, zero config, works on public repo URLs.

## 4. WHEN (timeline of the reasoning — how conclusions were reached, in order)

1. Uves: graphify lacks the intelligence layer (what/why). Evidence: Opus 5 docs-vs-graph test.
2. First design pass (assistant): fuse docs system into graphify — intent schema per RFC, incremental drift correction, answer-first `ask`, reflect-loop, docs emission. Flagged: upstream RFC means upstream will eventually ship summaries themselves → moat is drift-correction + outcome learning, not summaries.
3. Goal clarified: own product, commercial (Montr/CloudFold). Startup-mode challenge raised: Opus test is evidence AGAINST the naive product (free markdown + discipline beats it). Demand question posed; Uves declined the diagnostic — accepted, noted as open risk R4.
4. Uves redirected: think more out-of-the-box, search the landscape, optimize for open-source virality.
5. Landscape research (§3.2) → pivot from "docs fusion" (saturated) to "code archaeology" (open gap). The docs-fusion mechanics (drift detection, ask, reflect) survive as modules; the *identity* of the product changes to why-mining.
6. Uves reported the 25k-node viz failure → source-level diagnosis → M1 (large-graph viz) added, and recognized as (a) the fastest shippable win, (b) launch content by itself (before/after GIF), (c) the canvas that makes the archaeology visible (heat overlay).
7. This document + PRD produced.

## 5. WHY (decisions and their backing)

**D1 — Open source, viral-first; commercial later.**
Backing: distribution is the bottleneck, not the idea. The adjacent space shows OSS/free artifacts (DeepWiki free-for-OSS, GitDiagram) win attention; a paid SaaS from an unknown brand enters the saturated Finding-A market. Open source + famous-repo artifacts buys distribution that money can't. Commercial layers (hosted service, private-repo cloud, team features, CloudFold client deployments) remain available post-traction. Note: Uves intends virality; do not state this motive in public materials — the public story is the Decision Shadow problem.

**D2 — Distinct product name, not "graphify fork."**
Backing: forks of 97k★ repos don't go viral; new tools do. Comply with upstream license + NOTICE, credit graphify as the engine. Also preserves optionality to upstream individual pieces (e.g., the layout fix) as PRs for goodwill/visibility.

**D3 — The wedge is archaeology (why-mining), not doc generation.**
Backing: Finding A (saturation) + Finding B (open gap) + the join-key insight (only a code graph can walk node→lines→commits→PRs→issues at scale). Rejected alternative: "better DeepWiki with a graph" — rejected because summaries of current code are commoditized and upstream's own RFC covers them.

**D4 — Ship large-graph viz first (M1).**
Backing: verified upstream failure at Uves's own scale; weekend-sized fix (precompute layout in Python, WebGL renderer, semantic zoom); produces the launch GIF; required substrate for the heat-overlay artifact. Rejected alternative: lead with excavation — rejected because excavation has R1 validation risk and viz is a guaranteed, demonstrable win.

**D5 — Layout precomputed server-side; browser never runs physics.**
Backing: the 10-minute hang IS browser physics. Python already holds the NetworkX graph; igraph DrL / native FA2 lay out 25k nodes in seconds. Also enables stable positions across rebuilds (pin unchanged nodes, re-layout only `affected.py` neighborhoods) → spatial memory, which is half the value of a map.

**D6 — Docs stay source of truth where they exist; `ask` returns them verbatim-first.**
Backing: Opus test conclusion 2.2(3); the graph ingests docs already. Prevents the product from fighting the one thing proven to beat it.

**D7 — Intent fields extend the upstream RFC schema (`generated_by`, `summary_version`) rather than inventing a parallel one.**
Backing: compatibility, smaller review surface, keeps upstream-PR door open, and the RFC's deterministic/LLM distinction maps cleanly onto mined-vs-captured provenance.

**D8 — Zero-friction default: one command, BYO API key or local model (Ollama), works on a public GitHub URL.**
Backing: Finding D. Every friction step kills the try-it-on-my-repo loop that the launch content is designed to trigger.

**D9 — Forward capture (agent-session context at commit time) included, but after archaeology ships.**
Backing: Agent Note proves the mechanic; graphify's hooks/reflect give it a home; but the launch story is the past ("your repo already contains its own biography"), and forward capture only pays off with sustained use.

## 6. RISKS / OPEN QUESTIONS (carried forward deliberately)

- **R1 (top risk): signal quality of real-world history.** Commit messages are often "keystrokes, not intent." Mitigation: PR/issue threads as primary source; **Week-1 gate:** run excavation on one CloudFold repo + one famous OSS repo; PASS = ≥5 genuinely good scar-stories per repo (git-why-quality). FAIL = re-scope excavation to PR-rich repos only, or lean harder on forward capture.
- **R2: GitHub API rate limits / private-repo auth** for PR/issue mining at scale. Mitigation: aggressive caching (extend `cache.py`), resumable excavation, `gh` CLI auth reuse, graceful degradation to git-only mode.
- **R3: upstream ships their RFC** (summaries) — expected eventually. Our moat is explicitly NOT summaries: it's excavation + drift + reflect-ranking + the map. Monitor upstream releases.
- **R4 (acknowledged, unvalidated): commercial demand.** Startup-mode diagnostic was skipped at Uves's call. The open-source route defers but does not answer it. Revisit after launch metrics exist (stars are not demand; watch for: repeated weekly `ask` usage, drift-flag engagement, private-repo requests).
- **R5: LLM cost of full-repo excavation.** Mitigation: file-level nodes first (not every symbol), semantic cache keyed on (node content hash + history hash), incremental-only after first pass, local-model option.
- **R6: license hygiene.** Graphify is dual-licensed (LICENSE + LICENSE-MIT + NOTICE in tree). Before rename/launch: verify obligations, keep NOTICE, add attribution section to README.

## 7. NAMING (open — decide before launch, not before code)

Constraints: evokes history/why/story; short; `uvx`-able; .io/.dev available. Directions discussed: biography/lore/scars/archaeology family. "Lore" is taken as a concept by the arxiv paper — fine as inspiration, risky as a name. Decision deferred; tracked in PRD DECIDE-0.
