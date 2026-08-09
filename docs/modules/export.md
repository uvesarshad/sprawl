# Export

> Scope: Every sprawl export <format> subcommand and the writers behind them, including sprawl export module-docs which generated this documentation set. Rendering context: N/A (writes static files) Project tier: 3 Last updated: 2026-08-10

## Overview

sprawl export takes the in-memory nx.Graph (loaded from sprawl-out/graph.json) and writes it out in whatever shape the consumer needs: an interactive HTML viewer, an Obsidian vault, per-directory markdown docs, a graph-database import, or a static SVG/GraphML file. All formats read the same graph; none require a fresh extraction.

## Entry points (sprawl export <format>)

- html — sprawl/exporters/html.py's to_html(...): the default vis-network-based interactive viewer (5000-node cap; --legacy-viz forces this path).
- (default WebGL) — sprawl/exporters/webgl_html.py's to_webgl_html(...): the default renderer for graph.html generation, Sigma.js v3 + graphology based, no node cap.
- callflow-html — sprawl/callflow_html.py's write_callflow_html(...): a Mermaid-based architecture/call-flow diagram, reading graph.json plus optional GRAPH_REPORT.md/.sprawl_labels.json for richer labeling.
- obsidian — sprawl/export.py's to_obsidian(...): one markdown file per node, wikilink-style cross-references, dropped into an Obsidian-compatible vault folder.
- module-docs — sprawl/wiki.py's to_module_docs(...): one markdown overview per source directory, built from excavated intent (not community/clustering data, unlike every other format here) — see "How module-docs differs" below. --all includes directories with nothing excavated yet (directory shape only); --dir overrides the output location (default sprawl-out/module-docs/).
- svg / graphml — sprawl/export.py's to_svg(...)/to_graphml(...): static, tool-agnostic formats for Gephi/yEd/GitHub README embedding.
- neo4j / falkordb — sprawl/export.py's to_cypher(...) (writes a cypher.txt script) or, with --push, sprawl/exporters/graphdb.py's push_to_neo4j(...)/push_to_falkordb(...) (writes directly into a running instance).
- wiki — sprawl/wiki.py's to_wiki(...): a fuller cross-linked wiki, community-aware (unlike module-docs), requires .sprawl_analysis.json to exist (refuses to export otherwise, to avoid silent data loss from a missing community layer).
- Not an export subcommand but related: sprawl tree (sprawl/tree_html.py's write_tree_html(...)) — a D3 v7 collapsible-tree HTML view, complementary to graph.html's force-directed layout.

## How module-docs differs

Every other exporter above is graph-structure-driven (nodes, edges, communities). module-docs is intent-driven: sprawl/wiki.py's _module_page(...) groups nodes by their source_file's parent directory (_module_key), keeps only the richest node per file (_best_node_per_file, picking the node carrying the most excavated-intent fields), and renders sections conditionally — "What's in here" from each file's summary, "Why these files exist" from why, "Gotchas" from gotchas, "Incident history" from scars, "Deprecated" from the deprecated field — omitting any section with nothing to say. A directory excavated with --no-llm only ever populates "What's in here"; the prose sections need an LLM distillation pass (see docs/modules/intent-mining.md). This doc set (docs/) was produced by curating that raw module-docs output, not by shipping it as-is — see docs/maintenance.md's note on that process.

## Key files

- sprawl/export.py — shared writers (to_json — the graph.json writer every other command depends on; to_svg; to_graphml; to_cypher; to_obsidian; to_canvas) plus backup_if_protected(...) (pre-overwrite snapshotting) and existing_graph_node_count(...) (the --force node-count-drop guard).
- sprawl/exporters/base.py — constants/helpers shared across the exporters/ package.
- sprawl/exporters/html.py, sprawl/exporters/webgl_html.py — the two interactive-viewer renderers.
- sprawl/exporters/graphdb.py — Neo4j/FalkorDB push, moved verbatim out of export.py per its own header comment.
- sprawl/exporters/vendor/ — vendored third-party exporter code, not sprawl-authored.
- sprawl/wiki.py — to_module_docs(...) and to_wiki(...), the two intent-driven exporters.
- sprawl/callflow_html.py, sprawl/tree_html.py — the two diagram-style HTML views outside the export subcommand namespace.

## Known edge cases / constraints

AGENT NOTE: module-docs and wiki both depend on data sprawl excavate writes, not on graph.json alone — running export module-docs against a freshly sprawl extract-only graph (no excavation) yields directory-shape-only pages unless --all is passed, and even then with empty "What's in here" sections.

AGENT AVOID: don't hand-edit generated output under sprawl-out/module-docs/ or sprawl-out/obsidian/ expecting it to persist — a rerun of the export command overwrites the directory (backup_if_protected only protects the core graph artifacts listed in sprawl/export.py's _BACKUP_ARTIFACTS, not export output folders).

## Update Triggers

Update this file when an export format is added/removed, when to_module_docs's section-rendering logic changes, or when an exporter's data dependency (graph-structure vs. excavated-intent) changes.

## Related Docs

- docs/modules/intent-mining.md — how the excavated intent module-docs/wiki render is produced
- docs/architecture/data-flow.md — export's place as the terminal step of the build flow
- docs/maintenance.md — the process used to turn raw module-docs output into this curated doc set
