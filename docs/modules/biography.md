# Biography

> Scope: sprawl biography — the long-form, repo-history narrative exporter. Rendering context: N/A Project tier: 3 Last updated: 2026-08-14

## Overview

sprawl biography (PRD M5) produces a single long-form document about a codebase's history: its oldest surviving code, its most-scarred files and the incidents behind them, a "graveyard" of deleted code, the load-bearing hack nobody's removed, and era labels across the repo's lifetime. It builds on the same git-history harvesting as sprawl excavate (sprawl/excavate.py's HistoryBundle machinery) but at whole-repo scale rather than per-node.

## Entry point

sprawl biography [path|url] — accepts a local path or a GitHub URL (clones it first via the same mechanism as sprawl clone). --render-only skips extraction/excavation and renders from an existing graph.json; --full-extract runs full semantic (LLM) extraction rather than AST-only; --limit bounds the excavation budget in files (default 40); --no-github skips PR/issue enrichment; --no-llm produces a deterministic-only biography (no era labels, no intent distillation); --md outputs Markdown instead of the default self-contained HTML; --out overrides the output path (default <path>/sprawl-out/BIOGRAPHY.html); --theme light|dark|auto pins the colour scheme (default auto — the page follows prefers-color-scheme and is dark when the reader has no preference); --interactive-map swaps the static SVG region map for a live Sigma.js canvas (adds ~262 KB of inlined JS; never the default, and the static SVG stays on the page as the coupling target and no-JS fallback).

## Key file

- sprawl/exporters/biography.py — read_history(repo_root)/tracked_files(...) pull the full commit log and tracked-file set directly via git, independent of graph.json. first_touch_index(...) finds each file's first commit (the "oldest surviving code" section). path_commit_counts(...)/revert_commits(...) feed the scar/churn analysis (reusing the is_scar_commit heuristic family from sprawl/excavate.py). deleted_paths(...) builds the "graveyard" of removed files with the commit that removed them. dedupe_nodes_by_source(G) reconciles multiple graph nodes per source file down to one representative for narrative purposes. The Biography/RepoStats/MiniMap/Era/ScarredNode/OldestEntry/GraveEntry/LoadBearing dataclasses are the document's structured model before rendering to HTML/Markdown; Citation ties every narrative claim back to a specific Commit.

## Region naming

derive_community_labels(G, communities, existing) gives every region a name without an LLM and without a network call. `.sprawl_labels.json` only exists once a naming pass has run, so on a merely-extracted repo every tile used to caption itself "Community 0".."Community 467". The fallback, in order: one source_file holding at least COMMUNITY_LABEL_MAJORITY (50%) of a community's members names it; else one directory holding 50% names it; else sprawl.cluster.label_communities_by_hub; else "Community {cid}". Ties break on the name itself so two runs over one graph produce byte-identical labels. It runs inside build_biography (and again in write_biography for the --interactive-map payload, so the Sigma canvas cannot disagree with the SVG beside it).

AGENT NOTE: an explicit label always wins. derive_community_labels only fills blanks — an entry in `.sprawl_labels.json`, or an LLM naming pass's output, is a deliberate act and is never overridden.

## The presentation layer

The document is one column of prose plus a sticky right rail (TOC with scroll-spy and per-section counts, an at-a-glance stat block, a provenance block) at >= 1080 px, collapsing to a single column below. Every section body sits in a native `<details open>`; the tail of each scarred card's narratives, the graveyard's per-kind groups, each era's sample commit subjects and the same-commit siblings of an oldest-code entry sit in nested ones. MAX_STORIES_PER_NODE (4) is now the *visible* cap and MAX_STORIES_COLLAPSED (14) the kept cap, so raising what is surfaced never lengthens the default page. Each section's kicker eyebrow is a short category label (Provenance, Risk, Attrition, Single point of failure, History, Benchmarks), not an ordinal — "Section one".."Section five" read as leftover placeholder copy once the owner saw it live, and the real position is already carried by the TOC's own numbering.

AGENT NOTE: the sticky `.rail` has no `max-height`/`overflow-y` of its own — that combination is what gave the page a second, nested scrollbar (the rail's own content pinned inside the page's scroll). It just sticks and un-sticks like any other sticky sidebar; nothing on the page scrolls but `<html>`. The rail no longer carries the region map at all, which is what kept it short enough for a ~700 px viewport once the map left.

The hero's primary visual is the region map (_hero_map_html), full width and always expanded, not the commit-activity chart. The chart leads the Eras section instead — it is a chart *of* the eras (same boundaries, same lulls, same tinted bands, and the band<->era-row highlighting only reads with both on screen), and in the hero it competed with the map for the one slot that tells a reader what the page is about. Both formats moved it: to_markdown prints the unicode sparkline under "## 5. Eras" for the same reason.

The map earns the hero slot through three things that ship with it. build_minimap names the MINIMAP_LABELLED_TILES (6) largest regions on the map itself in a `<g class="mm-labels">` — only possible since derive_community_labels, because an ordinal is not a name. A legend states in words what a circle is, what its size means, what its colour means and what a line means. And the F3 prose<->map coupling is made visible: the script adds a `.has` class to every disc the prose can jump to (nine of a hundred and forty on this repo), which is what turns the cursor into a pointer, so a click is only ever promised where one leads somewhere.

AGENT NOTE: the coupling uses two different attributes and they must not be merged. `data-region` marks prose (the scroll *targets*); `data-regionkey` marks the hero legend rows (highlight only). Building the jump index from `[data-region]` without the `main` scope would let a click on the map scroll to the legend sitting directly above it instead of to the article.

## Copy that a stranger can read

Three surfaces used to give three different answers about the same subject — the hero said "0 carry incident narratives", the stat grid said "1,669 scar commits", the rail said "Files with scars 0". _scar_sentence is the single place that defines a scar commit (a commit whose message reads like a fix, a revert or a regression) against a narrated incident (one the excavation could actually write up), and it reads correctly at zero, one and many (the singular/plural verb is chosen explicitly, not hardcoded to the plural); the rail row is named "Files with a written incident" to match. _orientation(name) answers "what am I looking at" under the h1 in both formats — it names sprawl as the tool and `name` as what got read, explicitly, because on a repo that happens to be named sprawl itself (this one) the two were previously indistinguishable; in HTML it renders before the scar-count sub-line so a reader meets the disambiguation before the sentence that needs it. _load_bearing_sentence replaces the précis line that read as a formula ("churn 0.93 x 1,658 connections x 0 documented traps") with the same numbers in English, and the churn/centrality/score badges carry `<abbr>` definitions. Every citation's EXTRACTED/INFERRED confidence tag is defined once in the "most scarred" section's intro (both formats) and, in HTML, each occurrence also carries its own `<abbr>` (`_CONFIDENCE_ABBR_TITLES`) — the same two labels sprawl/distill.py's CONFIDENCE_EXTRACTED/CONFIDENCE_INFERRED use, worded identically. The era `<h3>`'s provenance pill (`era.labelled_by`) went through the same fix: it used to render as a bare uppercase word ("CLAUDE-CLI", "DATE RANGE") with no definition; `_prov_chip_html` now wraps it in `<abbr>` too, but as a function rather than a lookup table, because `labelled_by` is not always "claude-cli" — it is whatever `distill.resolve_backend` returned (any `llm.BACKENDS`/`distill.CLI_AGENT_BACKENDS` key, or a name from a user's own `~/.sprawl/providers.json`), and the one fixed sentinel, `"deterministic"`, means no LLM ran at all. Markdown already read this correctly ("labelled by claude-cli") and needed no change. _author_sentence explains a headline author count by measuring RepoStats.single_commit_authors against it — a shape measurement, never a repository-specific rule.

AGENT NOTE: build_minimap is the ONLY function in this module allowed to emit raw markup — to_html() interpolates bio.minimap.svg unescaped and everything else through _esc. Any new variable sink inside that SVG must cross _esc at the boundary (the tile <title>, the fill colour, the region ordinals and the on-map region labels are the current four), and tests/test_biography.py::test_a_hostile_community_label_cannot_reach_the_page_as_markup is the guard. The hero legend's swatch is the one place a mined-adjacent value reaches a `style` attribute; _swatch drops anything that is not a bare hex literal rather than escaping it.

AGENT NOTE: citation links come from Biography.repo_url, which is only ever set through normalise_remote() — an allowlist of forge hosts plus an owner/repo pair of ordinary path characters. `origin` is attacker-influenced input on any repo a stranger hands you and its normalised form lands in an href; do not relax that function into a passthrough.

AGENT NOTE: _md_esc backslash-escapes markdown metacharacters and is correct for prose and WRONG inside backticks (CommonMark treats a backslash in a code span as a literal). Code spans go through _md_code, which fences instead of escaping — and falls back to _md_esc when the value contains an angle bracket, because no real path does and the module's no-unescaped-`<` guarantee is older than the code-span fix.

AGENT NOTE: mined free text (`.why`/`.summary`/story `.desc`/graveyard `.detail`/`.gotchas`/`era.blurb`) is itself often written in Markdown — a README paragraph, a docstring, an LLM-written blurb — so `_esc()`/`_md_esc()` alone leaves literal `` `backticks` `` and `**asterisks**` visible in the rendered prose. Every one of those render sites calls `_prose()` (shorten-SHAs + `_strip_md()`) before escaping, not `_shorten_shas()` alone. `_strip_md()` is deliberately narrow — no underscore emphasis and no single-asterisk italics, because this module's own subject matter is full of `__init__`/`test_a_b.py`/`2*3*4`-shaped text a naive unwrap would corrupt — so a new prose field should go through `_prose()` too rather than growing its own ad hoc stripping.

## Data flow

Unlike most sprawl commands, biography's primary source is git log itself (read_history), not graph.json — graph.json (built via the normal extract pipeline unless --render-only) supplies the node/symbol layer the narrative cross-references, but the historical narrative (oldest code, graveyard, eras) is computed straight from commit history regardless of what's in the graph.

## Known edge cases / constraints

AGENT NOTE: biography's --limit (default 40 files) bounds excavation cost, not narrative completeness — a large repo's biography reflects the 40 (or --limit) files the smart-limit-style selection judged most historically significant, not every file that changed.

AGENT NOTE: every claim in the rendered biography carries a Citation back to a commit SHA — this mirrors sprawl/distill.py's citation-filtering discipline for excavated intent (docs/modules/intent-mining.md), applied at document-narrative scale rather than per-node.

## Update Triggers

Update this file when a new biography section (beyond oldest/scarred/graveyard/load-bearing/eras/compares) is added, when the --limit selection heuristic changes, when the HTML/Markdown rendering split changes, when a new CLI flag lands on the command, when the region-naming fallback or the hero's primary visual changes, or when the set of functions allowed to emit raw markup changes.

## Related Docs

- docs/modules/intent-mining.md — the scar/churn heuristics biography shares with excavate
- docs/architecture/data-flow.md — biography's git-log-first data source, distinct from the graph-first flow every other command uses
