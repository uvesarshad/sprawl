# sprawl — Overview

> Scope: The single entry point for any AI agent working in this repository. Rendering context: N/A Project tier: 3 Last updated: 2026-08-10

## What sprawl is

sprawl turns a folder of code, docs, papers, images, or video into a queryable knowledge graph, then makes that graph available to AI coding agents (Claude Code, Codex, Gemini CLI, Cursor, OpenCode, Kilo, and a dozen others) as an installable skill, an MCP server, and a set of CLI commands. It ships as a single Python package on PyPI (name: sprawl) — a CLI plus a library, no separate frontend or backend service required for its core use.

## Tier classification and rationale

TIER 3 (adapted). docs/plan/my-documentation-prompt.md's tier rubric is written for web frontend/full-stack apps (SSR/SPA rendering strategy, client/server state, route handlers). sprawl is neither — it is a Python CLI/library with an optional self-hosted MCP server, so the rubric's UI-specific tiers (rendering-strategy.md, ui/layout-system.md, ui/theming.md, state/client-state.md, state/server-state.md) genuinely do not apply and are skipped rather than generated empty, per the prompt's own global rule 8. What does apply, matching Tier 3's underlying intent ("server actions, route handlers, or a separate API layer"): sprawl/serve.py exposes a real API surface (MCP tools over stdio and an optional HTTP transport with API-key auth — docs/api/mcp-tools.md), the project integrates multiple external services (LLM provider APIs, GitHub, Google Workspace, optional graph databases — docs/api/external-services.md), and there is a substantial, multi-stage data flow (docs/architecture/data-flow.md). It falls short of Tier 4 (SaaS): no user accounts, no roles/permissions, no database of its own, no payments, no background job queue, no multi-environment (dev/staging/prod) deployment — auth/authorization.md-style files were skipped as inapplicable for the same reason.

## Tech stack summary

Python >=3.10 (CI matrices 3.10 and 3.12), uv-managed (pyproject.toml + committed uv.lock). Core dependencies: networkx (the graph itself), python-igraph + graspologic (Leiden community detection, Louvain fallback), tree-sitter plus one grammar package per supported language (~25 languages), rapidfuzz (fuzzy dedup). Optional extras: mcp + starlette + uvicorn (the [mcp] extra, for the MCP HTTP transport), faster-whisper (video/audio transcription), boto3 (AWS Bedrock backend). No frontend framework, no database, no ORM.

## Environment context

- Runtime: Python >=3.10; package version tracked in pyproject.toml (0.9.32 at this generation).
- No rendering strategy in the web-app sense — sprawl produces static HTML/Markdown/SVG artifacts on demand (docs/modules/export.md), it does not serve rendered pages.
- Deployment target: PyPI package (pip/uv install), installed as a CLI; optionally a Docker image running sprawl serve --transport http as a shared network service (docs/infra/deployment.md).

## Directory map

AI-agent documentation (this generation, docs/plan/my-documentation-prompt.md's process):

- docs/overview.md — this file.
- docs/maintenance.md — how to update this doc set after a future code change; read this instead of the generation prompt for update sessions.
- docs/architecture/folder-structure.md — every top-level/major folder and naming convention.
- docs/architecture/data-flow.md — the build/read/excavation/memory data flows end to end.
- docs/api/mcp-tools.md — the MCP tool contracts sprawl/serve.py exposes (this project's route-handler equivalent).
- docs/api/external-services.md — every third-party API/CLI integration and its fallback behavior.
- docs/modules/graph-pipeline.md — detect/extract/build/cluster/analyze/report (sprawl extract/update/cluster-only).
- docs/modules/query-ask.md — sprawl query/ask/affected/god-nodes/benchmark.
- docs/modules/intent-mining.md — sprawl excavate/drift and the LLM distillation pass.
- docs/modules/memory.md — sprawl capture/reflect, the session-memory feedback loop.
- docs/modules/export.md — every sprawl export <format>, including module-docs (the exporter used to seed this doc set).
- docs/modules/biography.md — sprawl biography, the repo-history narrative exporter.
- docs/modules/watch-hooks.md — sprawl watch and sprawl hook install (keeping the graph current automatically).
- docs/modules/platform-install.md — sprawl <platform> install and tools/skillgen/, the skill-distribution system.
- docs/infra/environment.md — every environment variable, grouped by purpose.
- docs/infra/deployment.md — PyPI publishing, CI, and the Docker/MCP-HTTP deployment path.
- docs/infra/testing.md — test strategy, structure, and how to run the suite.

Pre-existing product/human docs (not part of this generation; left as-is):

- docs/how-it-works.md — a plain-language explainer of sprawl's three-pass pipeline, for end users.
- docs/docker-mcp-sqlite.md — a runbook for a specific Docker MCP Toolkit + SQLite integration.
- docs/node-summaries-rfc.md — an RFC proposing file-level node summaries (a design proposal, not current behavior).
- docs/translations/ — README.md translated into ~30 locales.
- docs/superpowers/ — internal design plans/specs predating this generation.
- docs/assets/ — images used by README.md and product docs.
- docs/plan/ — the engineering build log: PRD handoffs, per-task decision records and VERIFY notes. This is a different artifact from the docs above — a chronological diary of how sprawl was built, not a current-state reference. docs/plan/my-documentation-prompt.md (the prompt that generated this doc set) also lives here.

## Key architectural decisions (plain language)

- Everything durable lives in one file: sprawl-out/graph.json. Every command re-reads it fresh; there is no shared in-process cache across CLI invocations, which keeps each command simple and stateless at the cost of a JSON parse per call.
- Deterministic-first, LLM-optional throughout: code extraction, graph traversal (query/affected), and the excavation pass's churn/scar detection all work with zero network calls and no API key. An LLM backend is only required for non-code semantic extraction, doc-excerpt synthesis in ask, community naming, and the prose half of excavation (why/gotchas/scars text).
- Confidence-labeled edges: every graph edge is tagged EXTRACTED (stated in source), INFERRED (a reasonable deduction), or AMBIGUOUS (flagged for review) — an explicit trust signal carried through to every consumer rather than presenting all relationships as equally certain.
- Citation discipline on LLM output: both the excavation/distillation pass (sprawl/distill.py's _apply_citation_filter) and the biography exporter tie every LLM-written claim back to a specific commit, rejecting or downgrading claims the git history doesn't actually support.
- Non-destructive rebuilds: a rebuild that would shrink the graph (fewer nodes than before) is refused unless explicitly forced, and the previous graph/report/analysis artifacts are snapshotted before every overwrite.
- One package, many install targets: rather than one canonical "skill" format, sprawl generates and maintains 14+ platform-specific skill file sets from a single fragment source (tools/skillgen/), so the same underlying instructions reach Claude Code, Codex, Cursor, Gemini CLI, and others in each tool's own expected shape.
- Formerly "graphify": this project was renamed from graphify to sprawl (package, CLI, and sprawl-out/ output directory all renamed); upstream credit is preserved in the README's Credits section, LICENSE, and NOTICE rather than in ongoing documentation references.

## Cross-cutting concerns

- Auth strategy: none for the CLI/library (local process, trusts whoever can run it). The one network-facing surface, the MCP HTTP transport, is gated by a single shared bearer API key (SPRAWL_API_KEY / --api-key) — not a user/role system.
- Error handling pattern: fail soft and isolate blast radius wherever possible — a single bad file doesn't abort a whole extraction run, a single failed LLM chunk doesn't abort a whole semantic pass, capture/query logging is fail-silent by design. Destructive-looking operations (a shrinking rebuild) are the deliberate exception: they fail loud and require an explicit override.
- External-call pattern: every LLM/GitHub/Google-Workspace/graph-database call is centralized behind sprawl/llm.py, sprawl/github_enrich.py, sprawl/google_workspace.py, sprawl/exporters/graphdb.py and sprawl/security.py's fetch guards respectively — no ad hoc network calls scattered through the pipeline modules.
- Styling/UI approach: not applicable — sprawl has no rendered application UI; its HTML outputs (graph.html, BIOGRAPHY.html, callflow HTML) are self-contained generated artifacts, not a themed application surface.

## Glossary

- Node / edge — the graph's two primitives; a node is a symbol/file/concept, an edge is a typed relationship (relation) between two nodes.
- Confidence label — EXTRACTED, INFERRED, or AMBIGUOUS; how certain an edge's relationship is.
- Community — a cluster of related nodes found by Leiden/Louvain community detection (sprawl/cluster.py).
- Excavation / excavate — mining git history for a node's change frequency (churn), bug-fix-like commits (scars), and (with an LLM) why the code exists and what to watch out for.
- Distillation / distill — the LLM half of excavation: turning a HistoryBundle into structured why/gotchas/scars/deprecated text.
- Drift — a node whose recorded intent no longer matches its current code, detected by sprawl drift.
- Scar — a commit that looks like a bug fix, revert, or defensive change, attached to the node(s) it touched.
- Churn score — a recency-weighted measure of how often a node's code has changed.
- Capture / reflect — the session-memory loop: capturing what an agent session asked/decided, then aggregating outcomes into sprawl-out/reflections/LESSONS.md.
- MCP — Model Context Protocol; the interface sprawl/serve.py exposes graph access through.
- Skill — the packaged instructions + optional hook sprawl install writes into a platform's config so an AI agent knows to use sprawl.
- Always-on fragment — a shorter instruction block injected into a project's own CLAUDE.md/AGENTS.md/etc., distinct from a full standalone skill file.
- Module docs — the per-directory documentation sprawl export module-docs generates from excavated intent; the exporter used to seed the docs/modules/ files in this set.
- God nodes — the most-connected nodes in the graph, treated as the codebase's core abstractions.
- sprawl-out/ — the tool's output directory (graph.json, GRAPH_REPORT.md, module-docs/, memory/, etc.), gitignored by default.

## Recent Changes

- [2026-08-13] sprawl/exporters/biography.py: three publish-readiness audit fixes (A2, A7, A8) in the ranking/graveyard neighborhood. Rename-awareness closes two related honesty gaps: `deleted_paths` now runs `git log` with `-M` so a `git mv` is reported as a rename, not a delete (verified on this repo's own graphify→sprawl rename commit: 368 false "deletions" under `--no-renames` versus the true 219 under `-M`), and a new `rename_chains` pass feeds `first_touch_index` so "the oldest code still standing" dates a renamed file from its true creation (`sprawl/extract.py` now dates from 2026-04-03, not the 2026-08-09 rename). The graveyard's "abandoned" bucket no longer implies a still-tracked file is dead — every such `GraveEntry` now carries `still_present`, and a live one gets an explicit "this file is still in the tree" caption instead of a "headstone" permalink; the "deleted" bucket's detail line was reworded so a summed per-file commit count no longer reads as shared history between the grouped files. `find_load_bearing`/a new `_scarred_test_skew_note` add an honesty caption when a test file is crowned "load-bearing" or the "most scarred" list is all-tests purely because this repo's excavation only recorded gotchas/narratives on tests, naming the production file with comparable churn that was excluded only for lacking one. See docs/modules/biography.md.
- [2026-08-13] sprawl/exporters/biography.py: publish-readiness audit fix A3 (fork-fallback citation reachability). `detect_repo_url` now wraps a new `detect_repo_remote`, which reports which remote actually resolved a citation-linking URL and whether it was `origin` or a fallback (any other remote, e.g. `upstream`) — a fork's fallback remote is a different repository, not a mirror, so its local-only (post-fork) commits are absent from it and a citation linking to one was a guaranteed 404 (verified live on this repo: `upstream` is `github.com/uvesarshad/graphify`, and the rename commit `cb9704bca` exists only in this local clone). When the resolved remote is a fallback, `build_biography` now computes `reachable_shas` (via `git rev-list` over `refs/remotes/<name>/*`, local refs only, no network) and stores it on the new `Biography.repo_url_reachable`; `_commit_url` renders a citation unlinked whenever its sha is not in that set. The `origin` case (the common one, and every `sprawl biography <url>` clone) is unaffected — no gating, no extra git calls. See docs/modules/biography.md.
- [2026-08-13] sprawl/exporters/biography.py: four publish-readiness audit fixes (A4, A5, A10). `RepoStats.total_scars` is now `sum(bio.activity.scars)` — the true distinct-commit count the activity chart's own legend/aria-label already showed — instead of a per-node sum of excavated `scar_count` that double-counted a commit touching multiple files (measured live: 1,672 vs the chart's 628 on sprawl's own biography, 318 vs 555 on fastapi's); the old per-file semantics survives as `RepoStats.total_scar_touches`, used only by the density sentence in `_scar_distribution` and never labelled "scar commits". Both "Open the full interactive graph →" CTAs (`_hero_map_html`, `to_html`'s footer) no longer hardcode `href="graph.html"`, a file `sprawl biography` never writes — with `--interactive-map` they point at the in-page `#sigmamap` anchor the embedded Sigma canvas already renders into; without it, the CTA is omitted rather than shipped as a dead link. `_orientation`'s credibility line dropped the false "no guesses" claim (the page's own EXTRACTED/INFERRED tags and LLM-era-title chips are guesses, honestly labelled) for "every claim carries its source and how confident sprawl is in it". See docs/modules/biography.md.
- [2026-08-13] sprawl/distill.py: two publish-readiness audit fixes (A1, A6). `_apply_citation_filter` now rejects any version-like token (release number) in summary/why/scar/gotcha/deprecated text that doesn't appear anywhere in the bundle's commits, diffs, or GitHub PR/issue text — a valid sha citation no longer excuses an invented version number, closing the gap that let a distilled fastapi narrative claim a bug existed "after 0.181.2" (a release that never existed) while citing a genuine commit. `_clean`'s truncation (`MAX_WHY_CHARS`/`MAX_SUMMARY_CHARS`/etc.) now backs up to a sentence boundary when one falls within the closing third of the character budget, then a word boundary, then a hard cut, so distilled text no longer lands mid-clause ("...so each fix lands with a test that encodes the exact…"). See docs/modules/intent-mining.md.
- [2026-08-14] sprawl biography: two review passes (one code review, one browser read-through) on the region-map hero landed eight fixes. The hero now explicitly names sprawl as the analysis tool and the read repository as its subject before the sentence that needs it (`_orientation`, generic to any repo, not hardcoded to sprawl) — previously a stranger could not tell the two apart, especially when sprawl analyses itself. Every citation's EXTRACTED/INFERRED confidence tag is now defined in prose and, in HTML, via `<abbr>`; the era `<h3>`'s CLAUDE-CLI/DATE-RANGE provenance pill got the same `<abbr>` treatment (`_prov_chip_html`), built to read correctly for any LLM backend `distill.resolve_backend` can return, not just claude-cli. Browser verification against a real external repo (fastapi) at a 390 px viewport also caught a live bug the fixture-scale tests never would: `ol.regionlist`'s implicit grid column lacked the same `min-width: 0` its sibling `ul.keylist` already carries, so one long enough un-broken path name pushed the whole page into a horizontal scrollbar instead of eliding. Plus a singular/plural grammar fix in `_scar_sentence`, a stable secondary sort key that removes a `set`-iteration-order nondeterminism in era `top_paths` (`_dir_counts`/`_top_areas`), a word-boundary fix for truncated era-chart labels, and a fix moving a cross-reference link out of a collapsed scarred card's `<summary>` (nested interactive elements). See docs/modules/biography.md.
- [2026-08-14] sprawl biography: the region map replaced the commit-activity chart as the hero visual (the chart moved into the Eras section, in both output formats), and a new deterministic region-naming fallback (derive_community_labels) gives every community a real file or directory name with no LLM and no network — previously every tile on a merely-extracted repo captioned itself "Community N". Same-commit siblings in the oldest-code section collapse into one entry, and the scar-commit / narrated-incident distinction is now defined once in plain words instead of contradicting itself across three surfaces. See docs/modules/biography.md.
- [2026-08-10] Initial AI-agent documentation set generated (TL.1): docs/overview.md, docs/maintenance.md, docs/architecture/*, docs/api/*, docs/modules/*, docs/infra/*, plus root CLAUDE.md (new) and appended sections in AGENTS.md and README.md. Seeded from a fresh sprawl extract --code-only + sprawl excavate --no-llm + sprawl export module-docs --all run against this repo, then curated by direct source review rather than shipped as a raw dump.

## Update Triggers

Update this file whenever a doc file is added, removed, or significantly restructured, whenever a key architectural decision changes, or after any code change per docs/maintenance.md's decision tree (append to Recent Changes, newest first, max 10 entries).

## Related Docs

- docs/maintenance.md — the update workflow for this entire doc set
- docs/plan/my-documentation-prompt.md — the generation prompt this doc set followed
- docs/architecture/folder-structure.md, docs/architecture/data-flow.md — start here for "how is this repo organized" / "how does data move through it"
