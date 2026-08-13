# Biography

> Scope: sprawl biography — the long-form, repo-history narrative exporter. Rendering context: N/A Project tier: 3 Last updated: 2026-08-13

## Overview

sprawl biography (PRD M5) produces a single long-form document about a codebase's history: its oldest surviving code, its most-scarred files and the incidents behind them, a "graveyard" of deleted code, the load-bearing hack nobody's removed, and era labels across the repo's lifetime. It builds on the same git-history harvesting as sprawl excavate (sprawl/excavate.py's HistoryBundle machinery) but at whole-repo scale rather than per-node.

## Entry point

sprawl biography [path|url] — accepts a local path or a GitHub URL (clones it first via the same mechanism as sprawl clone). --render-only skips extraction/excavation and renders from an existing graph.json; --full-extract runs full semantic (LLM) extraction rather than AST-only; --limit bounds the excavation budget in files (default 40); --no-github skips PR/issue enrichment; --no-llm produces a deterministic-only biography (no era labels, no intent distillation); --md outputs Markdown instead of the default self-contained HTML; --out overrides the output path (default <path>/sprawl-out/BIOGRAPHY.html); --theme light|dark|auto pins the colour scheme (default auto — the page follows prefers-color-scheme and is dark when the reader has no preference); --interactive-map swaps the static SVG region map for a live Sigma.js canvas (adds ~262 KB of inlined JS; never the default, and the static SVG stays on the page as the coupling target and no-JS fallback).

## Key file

- sprawl/exporters/biography.py — read_history(repo_root)/tracked_files(...) pull the full commit log and tracked-file set directly via git, independent of graph.json. first_touch_index(...) finds each file's first commit (the "oldest surviving code" section). path_commit_counts(...)/revert_commits(...) feed the scar/churn analysis (reusing the is_scar_commit heuristic family from sprawl/excavate.py). deleted_paths(...) builds the "graveyard" of removed files with the commit that removed them. dedupe_nodes_by_source(G) reconciles multiple graph nodes per source file down to one representative for narrative purposes. The Biography/RepoStats/MiniMap/Era/ScarredNode/OldestEntry/GraveEntry/LoadBearing dataclasses are the document's structured model before rendering to HTML/Markdown; Citation ties every narrative claim back to a specific Commit.

## The presentation layer

The document is one column of prose plus a sticky right rail (TOC with scroll-spy and per-section counts, an at-a-glance stat block, the region mini-map, a provenance block) at >= 1080 px, collapsing to a single column below. Every section body sits in a native `<details open>`; the tail of each scarred card's narratives, the graveyard's per-kind groups and each era's sample commit subjects sit in nested ones. MAX_STORIES_PER_NODE (4) is now the *visible* cap and MAX_STORIES_COLLAPSED (14) the kept cap, so raising what is surfaced never lengthens the default page. Each section's kicker eyebrow is a short category label (Provenance, Risk, Attrition, Single point of failure, History, Benchmarks), not an ordinal — "Section one".."Section five" read as leftover placeholder copy once the owner saw it live, and the real position is already carried by the TOC's own numbering.

AGENT NOTE: the sticky `.rail` has no `max-height`/`overflow-y` of its own — that combination is what gave the page a second, nested scrollbar (the rail's own content pinned inside the page's scroll). It just sticks and un-sticks like any other sticky sidebar; nothing on the page scrolls but `<html>`. The region map (`.map-wrap`) renders `closed` by default, not `open`, specifically so the rail's default height (TOC + at-a-glance + provenance, map collapsed) comfortably fits a ~700 px viewport without needing an inner scroll region — a reader who wants the map opens it.

The hero carries a commit-activity area chart built by build_activity() from the same read_history() pass everything else uses — weekly (or wider, see ACTIVITY_MAX_BUCKETS) commit volume, the fix/revert share of it through excavate.is_scar_commit, era bands, boundary rules and the lulls the eras were cut at. It is static SVG; the crosshair readout, the band<->era-list highlighting and the prose<->map coupling are ~6 KB of progressive enhancement over it.

AGENT NOTE: build_minimap is the ONLY function in this module allowed to emit raw markup — to_html() interpolates bio.minimap.svg unescaped and everything else through _esc. Any new variable sink inside that SVG must cross _esc at the boundary (the tile <title>, the fill colour and the region ordinals are the current three), and tests/test_biography.py::test_a_hostile_community_label_cannot_reach_the_page_as_markup is the guard.

AGENT NOTE: citation links come from Biography.repo_url, which is only ever set through normalise_remote() — an allowlist of forge hosts plus an owner/repo pair of ordinary path characters. `origin` is attacker-influenced input on any repo a stranger hands you and its normalised form lands in an href; do not relax that function into a passthrough.

AGENT NOTE: _md_esc backslash-escapes markdown metacharacters and is correct for prose and WRONG inside backticks (CommonMark treats a backslash in a code span as a literal). Code spans go through _md_code, which fences instead of escaping — and falls back to _md_esc when the value contains an angle bracket, because no real path does and the module's no-unescaped-`<` guarantee is older than the code-span fix.

AGENT NOTE: mined free text (`.why`/`.summary`/story `.desc`/graveyard `.detail`/`.gotchas`/`era.blurb`) is itself often written in Markdown — a README paragraph, a docstring, an LLM-written blurb — so `_esc()`/`_md_esc()` alone leaves literal `` `backticks` `` and `**asterisks**` visible in the rendered prose. Every one of those render sites calls `_prose()` (shorten-SHAs + `_strip_md()`) before escaping, not `_shorten_shas()` alone. `_strip_md()` is deliberately narrow — no underscore emphasis and no single-asterisk italics, because this module's own subject matter is full of `__init__`/`test_a_b.py`/`2*3*4`-shaped text a naive unwrap would corrupt — so a new prose field should go through `_prose()` too rather than growing its own ad hoc stripping.

## Data flow

Unlike most sprawl commands, biography's primary source is git log itself (read_history), not graph.json — graph.json (built via the normal extract pipeline unless --render-only) supplies the node/symbol layer the narrative cross-references, but the historical narrative (oldest code, graveyard, eras) is computed straight from commit history regardless of what's in the graph.

## Known edge cases / constraints

AGENT NOTE: biography's --limit (default 40 files) bounds excavation cost, not narrative completeness — a large repo's biography reflects the 40 (or --limit) files the smart-limit-style selection judged most historically significant, not every file that changed.

AGENT NOTE: every claim in the rendered biography carries a Citation back to a commit SHA — this mirrors sprawl/distill.py's citation-filtering discipline for excavated intent (docs/modules/intent-mining.md), applied at document-narrative scale rather than per-node.

## Update Triggers

Update this file when a new biography section (beyond oldest/scarred/graveyard/load-bearing/eras/compares) is added, when the --limit selection heuristic changes, when the HTML/Markdown rendering split changes, when a new CLI flag lands on the command, or when the set of functions allowed to emit raw markup changes.

## Related Docs

- docs/modules/intent-mining.md — the scar/churn heuristics biography shares with excavate
- docs/architecture/data-flow.md — biography's git-log-first data source, distinct from the graph-first flow every other command uses
