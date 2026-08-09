# Data Flow

> Scope: How source code becomes a queryable knowledge graph, and how that graph is queried and re-enriched. Rendering context: N/A (batch/CLI pipeline, not request/response) Project tier: 3 Last updated: 2026-08-10

## Overview

sprawl has two data flows, not one: a build flow that turns a directory of files into sprawl-out/graph.json, and a read flow where sprawl ask, sprawl query, the MCP tools in sprawl/serve.py, and sprawl export module-docs read that graph back out. A third, optional flow — excavation — walks git history to attach "why did this code change" intent onto existing graph nodes, and depends on the graph already existing.

## Build flow: directory -> graph.json

1. sprawl/detect.py's classify_file(path) walks the target directory and buckets every file into a FileType (code, doc, paper, image, or unsupported), applying .gitignore/.sprawlignore exclusions and size caps.
2. sprawl/extract.py dispatches each code file to a per-language extract_<lang>(path) function (tree-sitter AST parse for code; sprawl/extractors/<lang>.py for languages not handled inline) or, for docs/papers/images, an LLM-backed semantic pass through sprawl/llm.py. Each extractor returns a plain dict of nodes and edges — no shared state between files.
3. sprawl/build.py's dedupe_nodes/dedupe_edges and the disambiguation helpers merge per-file extraction dicts into a single nx.Graph, resolving duplicate/renamed file labels and normalizing node IDs via sprawl/ids.py (the single source of truth for ID normalization).
4. sprawl/validate.py's validate_extraction(data) enforces the extraction schema (every node needs id/label/source_file; every edge needs source/target/relation/confidence) before the merged graph is trusted.
5. sprawl/cluster.py's cluster(G) runs community detection (Leiden via graspologic if installed, Louvain fallback) and splits oversized communities, writing a community attribute onto each node.
6. sprawl/analyze.py's god_nodes, surprising_connections and suggest_questions compute derived, read-only statistics over the finished graph (most-connected nodes, cross-community edges, suggested questions) — these are not persisted onto nodes, only rendered.
7. sprawl/report.py's generate(...) renders GRAPH_REPORT.md from the graph + analysis + (if present) drift and work-memory learning sections.
8. sprawl/export.py's to_json(...) writes sprawl-out/graph.json itself (the durable artifact everything downstream reads); sprawl/export.py and sprawl/exporters/*.py additionally write graph.html/graph.svg/graph.graphml/Obsidian vault/Neo4j-FalkorDB Cypher on request.

AGENT NOTE: steps 1-4 need no network access or API key (sprawl extract --code-only skips the LLM pass entirely). Steps 2 (for docs/papers/images) and the optional excavation flow below are the only points that call out to an LLM backend.

## Excavation flow: git history -> intent on existing nodes

sprawl/excavate.py's deterministic pass (sprawl excavate --no-llm) walks git log per file-level node already in graph.json and attaches churn_score, scar_count and a factual summary with zero network calls. With an LLM backend configured (sprawl/distill.py), the same pass additionally writes why, gotchas, scars and deprecated fields per node — this is the "excavated intent" that sprawl export module-docs and sprawl biography read. sprawl/github_enrich.py optionally layers GitHub PR/review/issue data on top when --github is passed and GITHUB_TOKEN/GH_TOKEN is set. sprawl/drift.py then compares that recorded intent against the code's current shape and flags mismatches (sprawl drift), writing a drift field back onto affected nodes.

## Read flow: graph.json -> answers

- sprawl query and sprawl affected (sprawl/ingest.py-adjacent traversal code) do direct BFS/DFS/reverse-edge graph traversal with a token budget cap — no LLM involved.
- sprawl ask (sprawl/ask.py) retrieves and ranks candidate nodes by traversal depth + relevance, assembles a context window under a token budget, and (unless --no-llm) sends that context to an LLM backend for a cited, answer-first synthesis; sprawl/report.py-adjacent code and sprawl/querylog.py log the interaction.
- sprawl/serve.py loads graph.json once per process (_GraphContextCache) and exposes path/explain/query/ask/affected/god-nodes/diagnose as MCP tools over stdio or HTTP, so an AI agent gets the same read flow without shelling out to the CLI per call.
- sprawl export module-docs and sprawl export callflow-html (sprawl/wiki.py, sprawl/callflow_html.py) render the graph's excavated-intent fields into markdown/HTML for human/agent consumption; sprawl biography (sprawl/exporters/biography.py) does the same at repo-history scale.

## Session-memory loop (a third, feedback flow)

sprawl capture (sprawl/capture.py) writes what an agent session asked/decided/hit as constraints into sprawl-out/memory/ at commit time (via a git hook). sprawl reflect (sprawl/reflect.py) aggregates those notes deterministically into sprawl-out/reflections/LESSONS.md, weighting outcomes by recency (half-life) and corroboration count. sprawl/serve.py's save-result path and sprawl ask both read/write this loop so future queries are ranked using what previously worked.

## Data boundaries (serialization points)

- Filesystem -> Python dict: each extractor reads raw bytes/text and returns a plain nodes/edges dict; this is the first and most-tested boundary (per-language fixtures in tests/fixtures/).
- Python dict -> nx.Graph: sprawl/build.py's merge step; sprawl/validate.py gates this boundary.
- nx.Graph -> sprawl-out/graph.json: sprawl/export.py's to_json, using networkx's node_link_graph JSON shape (nodes/links, directed:true).
- sprawl-out/graph.json -> nx.Graph (read side): every read-flow entry point (serve.py, ask.py, cli.py's query/path/affected handlers) re-loads and re-parses this same JSON file; there is no shared in-process graph across CLI invocations.
- sprawl-out/graph.json -> rendered docs: sprawl/wiki.py and sprawl/exporters/biography.py read node attributes (summary, why, gotchas, scars) and render markdown/HTML strings — a one-way boundary, nothing is written back to the graph from this step.

## Error propagation

Extraction errors are per-file and non-fatal: a file that raises during extract_<lang> is skipped and reported by count, not by crashing the whole extract run (sprawl/extract.py's _safe_extract wrapper). sprawl/validate.py raises on a malformed extraction dict, which aborts that build before graph.json is overwritten (sprawl/export.py's backup_if_protected snapshots the previous graph.json/GRAPH_REPORT.md/.sprawl_analysis.json/manifest.json first, and the --force flag is required to write a graph with fewer nodes than the one it replaces, guarding against a bad rebuild silently deleting history). LLM-backend errors (timeout, rate limit, bad key) are caught per-chunk in sprawl/llm.py and degrade to skipping that chunk's semantic extraction rather than failing the whole run; sprawl/security.py's SSRF/redirect guards reject unsafe fetch targets outright (safe_fetch/safe_fetch_text raise instead of following an untrusted redirect).

## Update Triggers

Update this file when a new pipeline stage is added or removed, when the extraction schema (node/edge required fields) changes, when a new data source (excavation, GitHub enrichment, Google Workspace) is added, or when a new read-flow entry point is added alongside serve.py/ask.py/query.

## Related Docs

- docs/modules/graph-pipeline.md — the build-flow modules in file-by-file detail
- docs/modules/intent-mining.md — the excavation/distillation/drift flow in detail
- docs/modules/memory.md — the capture/reflect session-memory loop in detail
- docs/api/mcp-tools.md — the MCP tool contracts serve.py exposes over the read flow
