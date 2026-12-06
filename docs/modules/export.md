# Export

> Scope: Every sprawl export <format> subcommand and the writers behind them, including sprawl export module-docs which generated this documentation set. Rendering context: N/A (writes static files) Project tier: 3 Last updated: 2026-12-05

## Overview

sprawl export takes the in-memory nx.Graph (loaded from sprawl-out/graph.json) and writes it out in whatever shape the consumer needs: an interactive HTML viewer, an Obsidian vault, per-directory markdown docs, a graph-database import, or a static SVG/GraphML file. All formats read the same graph; none require a fresh extraction.

## Entry points (sprawl export <format>)

- html — sprawl/exporters/html.py's to_html(...): the default vis-network-based interactive viewer (5000-node cap; --legacy-viz forces this path).
- (default WebGL) — sprawl/exporters/webgl_html.py's to_webgl_html(...): the default renderer for graph.html generation, Sigma.js v3 + graphology based, no node cap. Visual design: see "WebGL viewer look" below.
- callflow-html — sprawl/callflow_html.py's write_callflow_html(...): a Mermaid-based architecture/call-flow diagram, reading graph.json plus optional GRAPH_REPORT.md/.sprawl_labels.json for richer labeling.
- obsidian — sprawl/export.py's to_obsidian(...): one markdown file per node, wikilink-style cross-references, dropped into an Obsidian-compatible vault folder.
- module-docs — sprawl/wiki.py's to_module_docs(...): one markdown overview per source directory, built from excavated intent (not community/clustering data, unlike every other format here) — see "How module-docs differs" below. --all includes directories with nothing excavated yet (directory shape only); --dir overrides the output location (default sprawl-out/module-docs/).
- svg / graphml — sprawl/export.py's to_svg(...)/to_graphml(...): static, tool-agnostic formats for Gephi/yEd/GitHub README embedding.
- neo4j / falkordb — sprawl/export.py's to_cypher(...) (writes a cypher.txt script) or, with --push, sprawl/exporters/graphdb.py's push_to_neo4j(...)/push_to_falkordb(...) (writes directly into a running instance).
- wiki — sprawl/wiki.py's to_wiki(...): a fuller cross-linked wiki, community-aware (unlike module-docs), requires .sprawl_analysis.json to exist (refuses to export otherwise, to avoid silent data loss from a missing community layer).
- Not an export subcommand but related: sprawl tree (sprawl/tree_html.py's write_tree_html(...)) — a D3 v7 collapsible-tree HTML view, complementary to graph.html's force-directed layout.
- Not an export subcommand but related: sprawl index (sprawl/exporters/index_html.py's write_index_html(...)) — writes sprawl-out/index.html, a front door linking whichever of the artifacts above (plus BIOGRAPHY.html/.md and sprawl usage's numbers) actually exist on disk right now. See "The front door (sprawl index)" below.

## How module-docs differs

Every other exporter above is graph-structure-driven (nodes, edges, communities). module-docs is intent-driven: sprawl/wiki.py's _module_page(...) groups nodes by their source_file's parent directory (_module_key), keeps only the richest node per file (_best_node_per_file, picking the node carrying the most excavated-intent fields), and renders sections conditionally — "Overview" (always present), "What's in here" from each file's summary, "Why these files exist" from why, "Gotchas" from gotchas, "Incident history" from scars, "Deprecated" from the deprecated field, plus two always-present sections, "Update Triggers" and "Related Docs" — omitting any conditional section with nothing to say. A directory excavated with --no-llm only ever populates "What's in here"; the prose sections need an LLM distillation pass (see docs/modules/intent-mining.md). This doc set (docs/) was produced by curating that raw module-docs output, not by shipping it as-is — see docs/maintenance.md's note on that process.

### F4: my-documentation-prompt.md conventions (2026-08-14)

module-docs pages adopted docs/plan/my-documentation-prompt.md's output format and annotation conventions, without requiring an LLM or network call anywhere in the (still fully deterministic) path:

- **Header line** — every page opens with `> Scope: ... Rendering context: ... Project tier: ... Last updated: ...`, matching the spec's file-format template. `Scope` is a one-sentence derivation of the existing file-count summary (`_module_scope_sentence`). `Rendering context` is `Client`/`Server`/`Isomorphic`/`N/A` from directory/filename shape alone (`_module_rendering_context`) — `N/A` is the honest default for the common case (sprawl itself included) where a directory has no client/server split at all, not a placeholder standing in for missing effort. `Last updated` is the render's own date, via a `now: datetime | None = None` parameter on `to_module_docs` mirroring `sprawl.exporters.biography.build_biography`'s own `now` convention.
- **Project tier** — a whole-project, not per-module, concept. `_assess_tier(G)` runs once per `to_module_docs()` call (never per page) and returns a `TierAssessment` (tier 1-4, a rationale, and up to 5 "driving" module keys). It is a deterministic path-pattern heuristic over every node's `source_file` (test/fixture/vendored/example-data paths excluded via `_is_test_or_fixture_path`, so a test suite's own `auth.py`/`models.py` exemplar fixtures can't make the host project misclassify itself) — auth/database-ORM/payments/background-jobs/multi-environment-config path shapes drive tier 4 (requiring **two or more** of those five categories, not one, to avoid a single generic filename like `models.py` false-positiving — confirmed live against this repo's own `sprawl/extractors/models.py`, a plain dataclass module, not an ORM model), an API/route-handler shape alone drives tier 3, a frontend-framework config file alone drives tier 2, otherwise tier 1. The full rationale is reported once, in `index.md`; every module page just carries the bare tier number in its header line. Explicitly documented as a heuristic, not authoritative — false negatives (under-classifying a real SaaS app) are expected and accepted; the design goal is avoiding false positives, not perfect recall.
- **AGENT NOTE:** — every gotcha and every `deprecated` entry now renders as `AGENT NOTE: **`file`** — <text>` instead of a bare bullet, using the exact tag prefix so it is grep-able the way docs/ tree files already are.
- **AGENT SEE: / Related Docs** — computed once for the whole graph (`_all_module_cross_links`, an O(nodes + edges) pass counting real edges between nodes whose `source_file`s fall in different modules), then rendered per page as a capped (`_MAX_AGENT_SEE` = 5), ranked `## Related Docs` section whose bullets carry the literal `AGENT SEE:` tag and a real link to the sibling module's page. `index.md`'s tier line also carries `AGENT SEE:` back-references to whichever modules drove a non-tier-1 classification, when any did.
- **AGENT UPDATE: / Update Triggers** — every page's `## Update Triggers` section states plainly that the page is generated, not hand-maintained, and names the exact command (`sprawl export module-docs`) to re-run — this doc's own "decision tree" is trivial by design, unlike docs/maintenance.md's rules for the project's own hand-maintained docs/ tree. `index.md` states the same thing once, project-wide, under "How these pages stay current".
- **200-line splits** — a page whose content would exceed 200 lines (my-documentation-prompt.md's global cap) splits into `<slug>-part1.md`, `<slug>-part2.md`, ... at a section/item boundary (never mid-bullet, mid-why-blurb, or mid-heading — see `_flatten_chunks`/`_paginate`), each part repeating the title/header block and, at every split point but the last, an `AGENT SEE: <slug>-partN.md — continued` marker. `index.md` always links to `-part1.md` as the entry point. Because a cross-module `AGENT SEE` link's *target filename* can itself depend on whether the target module split (`slug.md` vs `slug-part1.md`), `to_module_docs` renders every module twice — a line-count-only dry run to learn each module's true entry slug, then the real render using those resolved entry slugs — since a Related Docs bullet's *link text* never changes its own *line count*, the two passes are guaranteed to agree on where every module's content actually splits.

### A3 (2026-09-07): output-quality gaps found comparing generated docs against docs/

A launch-readiness audit (docs/plan/26-09-07-audit-launch.md's A3) ran `sprawl export module-docs` against this repo's own graph for the first time since F4 shipped and compared it side by side with this hand-curated `docs/` tree. Two real gaps surfaced and were fixed, both in `sprawl/wiki.py`:

- **Loose bullet lists** — every plain one-line-per-item section (`## What's in here`, `## Gotchas`, `## Incident history`, `## Deprecated`, `## Related Docs`) rendered with a blank line between every bullet (a markdown "loose list"), unlike this hand-written `docs/` tree's tight bullet-list convention. `_Section` gained a `tight: bool` flag (default `False`, matching prior behaviour); `_flatten_chunks` now only appends the blank-line pagination separator after a tight section's *last* item, not every item. `## Why these files exist`'s multi-line `### `file`` blocks are intentionally left loose (`tight=False`) — those read better spaced apart. Pagination is unaffected: splits still only ever land between chunks, never mid-item.
- **Tier-4 false positive via `worked/`** — running the exporter against this exact repo's current graph (with `sprawl excavate --no-llm` first) classified sprawl as **TIER 4 - SAAS / PRODUCTION APP**, contradicting this same file's "verified live: tier comes out 1" claim above. Root cause: `worked/httpx/raw/` (this project's own tracked example output — see docs/architecture/folder-structure.md) is a raw, unprocessed copy of httpx's source, and happens to contain both `auth.py` and `models.py` in one directory — enough on its own to satisfy the "two or more categories" corroboration threshold, independent of and in addition to the pre-existing `sprawl/extractors/models.py` false-positive case the threshold was built to guard against. `_TEST_DIR_NAMES` (`_is_test_or_fixture_path`'s exclusion set) now also excludes `vendor`, `vendored`, `third_party`, `thirdparty`, `node_modules` (vendored/third-party dependency trees, a cross-ecosystem convention) and `raw` (unprocessed/generated data dumps, the segment that actually fixes this repo's own case — `worked` itself was deliberately not hardcoded in, since it is a sprawl-specific directory name that would not generalize to any other target repo).

Verified live against this repo's own graph (`sprawl excavate --no-llm` then `sprawl export module-docs`, both re-run after the fix): tier now comes out 1 (TIER 1 - STATIC / SIMPLE) as originally claimed, and every list-based section renders as a tight bullet list with no blank lines between items. The `tests/` directory (192 files) still splits into multiple parts, each at or under 200 lines.

### WebGL viewer look (2026-12-05)

graph.html was readable but visually flat: 16-44 px tiles with every one force-labelled turned a many-community overview (this repo: 468 regions) into a wall of overlapping discs and unreadable stacked names, and unnamed communities showed as "Community N". The restyle in sprawl/exporters/webgl_html.py, no data/wire-format change:

- **Sizes** — `MIN_NODE_SIZE`/`MAX_NODE_SIZE` 1.5-7 (was 2-14), `TILE_MIN_SIZE`/`TILE_MAX_SIZE` 4-22 (was 16-44). Tiles are now told apart from nodes by shape (bright ring around a dark tinted fill, via Sigma's bundled `createNodeBorderProgram`), not by every tile out-sizing every node.
- **Palette** — `VIEWER_PALETTE` (12 dark-tuned hues, no reds so the heat overlay's red stays unambiguous, no greys/browns) drives every viewer colour via `meta.palette`. `base.COMMUNITY_COLORS` is unchanged and still feeds the light-background outputs (SVG, canvas, the biography's static map — `_community_tiles` takes a `palette` kwarg defaulting to it), so the same community can differ in colour between graph.html and those outputs.
- **Labels** — only the `TILE_FORCED_LABELS` (12) largest tiles force a label; the rest go through Sigma's label grid. Custom `drawLabel` (background-coloured halo) and `drawHover` (dark pill ringed in the node's colour, replacing Sigma's white box).
- **Edges** — curved (`EdgeCurveProgram`), tinted by source community.
- **Hover focus** — hovering a node keeps it and its neighbours lit (and labelled when there are <= 24), fades everything else.
- **Names** — communities missing from `community_labels` are named after their hub (`cluster.label_communities_by_hub`, same rule `sprawl extract` uses) in the name table and tiles; `legend` still lists only caller-supplied labels.

AGENT NOTE: never give the viewer a translucent colour (rgba / 8-digit hex). Sigma v3 blends non-premultiplied alpha additively, so overlapping translucent items wash out to white. Every faded colour is an opaque mix toward `VIEWER_BACKGROUND` (the glue script's memoised `mixBg`).

## The front door (sprawl index)

A2 (docs/plan/26-09-07-audit-launch.md): `sprawl-out/` can hold a biography, a WebGL map, module-docs, a wiki, and a callflow export with nothing linking them together — a newcomer had no single page saying "start here, then read these". `sprawl index [path] [--dir PATH]` (sprawl/exporters/index_html.py) fixes that: `discover_artifacts(out_dir)` checks disk for each of biography (`BIOGRAPHY.html`/`.md`, either or both), the WebGL map (`graph.html`), module-docs (`module-docs/index.md`), wiki (`wiki/index.md`), and callflow (`*-callflow.html`, globbed — `sprawl/callflow_html.py`'s output filename is derived from the project name, not fixed) and returns an `Artifact` per format with real `(label, href)` links for whatever it found. `build_index(...)` renders one self-contained HTML page (inline CSS, prefers-color-scheme aware, no external resource) from that: a real link for a found artifact, a "Not generated yet — run `<command>`" hint for a missing one. It also renders `sprawl.querylog.usage_summary()`'s numbers (lookups, tokens returned/saved) directly on the page, labeled as estimates per A7's convention — `usage` is injectable (mainly for tests) so the page's own logic never has to special-case the disabled/empty/populated states itself. `write_index_html(out_dir, ...)` writes `<out_dir>/index.html`.

`sprawl biography` also refreshes the front door as a side effect (best-effort, wrapped so a refresh failure can never fail the biography render): it calls `write_index_html` once *before* rendering (so a first-ever biography can already link back to an index.html that now exists) and once *after* (so the front door picks up the biography that was just written) — see the AGENT NOTE on `write_biography`'s `index_link`/`module_docs_link` gating in docs/modules/biography.md.

## Key files

- sprawl/export.py — shared writers (to_json — the graph.json writer every other command depends on; to_svg; to_graphml; to_cypher; to_obsidian; to_canvas) plus backup_if_protected(...) (pre-overwrite snapshotting) and existing_graph_node_count(...) (the --force node-count-drop guard).
- sprawl/exporters/base.py — constants/helpers shared across the exporters/ package.
- sprawl/exporters/html.py, sprawl/exporters/webgl_html.py — the two interactive-viewer renderers.
- sprawl/exporters/graphdb.py — Neo4j/FalkorDB push, moved verbatim out of export.py per its own header comment.
- sprawl/exporters/vendor/ — vendored third-party exporter code, not sprawl-authored.
- sprawl/wiki.py — to_module_docs(...) and to_wiki(...), the two intent-driven exporters. to_module_docs's F4 machinery (`_assess_tier`, `TierAssessment`, `_is_test_or_fixture_path`, `_module_rendering_context`, `_all_module_cross_links`, `_Section`/`_flatten_chunks`/`_paginate`) all live here, alongside the original section-rendering logic.
- sprawl/callflow_html.py, sprawl/tree_html.py — the two diagram-style HTML views outside the export subcommand namespace.
- sprawl/exporters/index_html.py — the sprawl-out/ front door: discover_artifacts(...)/build_index(...)/write_index_html(...). Reads sprawl/querylog.py's usage_summary() but writes no exported format of its own beyond index.html.

## Known edge cases / constraints

AGENT NOTE: module-docs and wiki both depend on data sprawl excavate writes, not on graph.json alone — running export module-docs against a freshly sprawl extract-only graph (no excavation) yields directory-shape-only pages unless --all is passed, and even then with empty "What's in here" sections.

AGENT NOTE: `_assess_tier`'s tier-4 detection deliberately requires signals from at least two of its five categories, not one — see the F4 section above for why a single generic filename (`models.py`, `schema.sql`) is not enough alone. Do not lower that threshold, and do not narrow `_TEST_DIR_NAMES`, without re-checking against this repo's own graph (two known false-positive traps: `sprawl/extractors/models.py`, and `worked/httpx/raw/{auth,models}.py` — a vendored/example corpus, not this project's own architecture).

AGENT AVOID: don't hand-edit generated output under sprawl-out/module-docs/ or sprawl-out/obsidian/ expecting it to persist — a rerun of the export command overwrites the directory (backup_if_protected only protects the core graph artifacts listed in sprawl/export.py's _BACKUP_ARTIFACTS, not export output folders). This now also applies per-part to a split module-docs page (`<slug>-part2.md` etc.) — the whole set is regenerated, not merged, on every run.

## Update Triggers

Update this file when an export format is added/removed, when to_module_docs's section-rendering logic changes, when the F4 tier heuristic's signal categories or threshold change, when an exporter's data dependency (graph-structure vs. excavated-intent) changes, or when discover_artifacts' set of recognised sprawl-out/ artifacts changes.

## Related Docs

- docs/modules/intent-mining.md — how the excavated intent module-docs/wiki render is produced
- docs/architecture/data-flow.md — export's place as the terminal step of the build flow
- docs/maintenance.md — the process used to turn raw module-docs output into this curated doc set
- docs/modules/biography.md — the doc-set note biography's header renders once it can confirm index.html/module-docs exist
- docs/modules/memory.md — sprawl usage / UsageSummary, the numbers the front door renders
