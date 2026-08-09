# Biography

> Scope: sprawl biography — the long-form, repo-history narrative exporter. Rendering context: N/A Project tier: 3 Last updated: 2026-08-10

## Overview

sprawl biography (PRD M5) produces a single long-form document about a codebase's history: its oldest surviving code, its most-scarred files and the incidents behind them, a "graveyard" of deleted code, the load-bearing hack nobody's removed, and era labels across the repo's lifetime. It builds on the same git-history harvesting as sprawl excavate (sprawl/excavate.py's HistoryBundle machinery) but at whole-repo scale rather than per-node.

## Entry point

sprawl biography [path|url] — accepts a local path or a GitHub URL (clones it first via the same mechanism as sprawl clone). --render-only skips extraction/excavation and renders from an existing graph.json; --full-extract runs full semantic (LLM) extraction rather than AST-only; --limit bounds the excavation budget in files (default 40); --no-github skips PR/issue enrichment; --no-llm produces a deterministic-only biography (no era labels, no intent distillation); --md outputs Markdown instead of the default self-contained HTML; --out overrides the output path (default <path>/sprawl-out/BIOGRAPHY.html).

## Key file

- sprawl/exporters/biography.py — read_history(repo_root)/tracked_files(...) pull the full commit log and tracked-file set directly via git, independent of graph.json. first_touch_index(...) finds each file's first commit (the "oldest surviving code" section). path_commit_counts(...)/revert_commits(...) feed the scar/churn analysis (reusing the is_scar_commit heuristic family from sprawl/excavate.py). deleted_paths(...) builds the "graveyard" of removed files with the commit that removed them. dedupe_nodes_by_source(G) reconciles multiple graph nodes per source file down to one representative for narrative purposes. The Biography/RepoStats/MiniMap/Era/ScarredNode/OldestEntry/GraveEntry/LoadBearing dataclasses are the document's structured model before rendering to HTML/Markdown; Citation ties every narrative claim back to a specific Commit.

## Data flow

Unlike most sprawl commands, biography's primary source is git log itself (read_history), not graph.json — graph.json (built via the normal extract pipeline unless --render-only) supplies the node/symbol layer the narrative cross-references, but the historical narrative (oldest code, graveyard, eras) is computed straight from commit history regardless of what's in the graph.

## Known edge cases / constraints

AGENT NOTE: biography's --limit (default 40 files) bounds excavation cost, not narrative completeness — a large repo's biography reflects the 40 (or --limit) files the smart-limit-style selection judged most historically significant, not every file that changed.

AGENT NOTE: every claim in the rendered biography carries a Citation back to a commit SHA — this mirrors sprawl/distill.py's citation-filtering discipline for excavated intent (docs/modules/intent-mining.md), applied at document-narrative scale rather than per-node.

## Update Triggers

Update this file when a new biography section (beyond oldest/scarred/graveyard/load-bearing/eras) is added, when the --limit selection heuristic changes, or when the HTML/Markdown rendering split changes.

## Related Docs

- docs/modules/intent-mining.md — the scar/churn heuristics biography shares with excavate
- docs/architecture/data-flow.md — biography's git-log-first data source, distinct from the graph-first flow every other command uses
