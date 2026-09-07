# Query & Ask (Retrieval)

> Scope: The read-side modules that turn a question into an answer or subgraph: sprawl query, sprawl ask, sprawl affected, sprawl why, sprawl god-nodes, sprawl benchmark. Rendering context: N/A Project tier: 3 Last updated: 2026-09-07

## Overview

sprawl ships two retrieval styles over the same graph.json: sprawl query is graph-adjacency traversal (BFS/DFS from keyword-matched seed nodes, a token-budget-capped node dump); sprawl ask is topical retrieval with an answer-first output (a short cited answer, optionally LLM-synthesized). serve.py's ask MCP tool description states the intended split explicitly: prefer ask for "how/why does X work" questions, prefer query_graph when the raw subgraph is wanted. sprawl why is narrower than either: it answers "why does this one file exist" for a resolved node by joining data both sides of the codebase already produce, with no ranking and no LLM call of its own.

## Key files

- sprawl/ask.py — the retrieval-and-ranking core. corpus_for(G)/topical_similarity build a lightweight text-similarity index over node content (no embeddings/vector DB — pure token-overlap scoring, see AGENT NOTE below); gather_candidates(...) collects nodes within traversal depth of keyword-matched seeds; rank_candidates(...) scores each Candidate into a ScoredNode using topical similarity, an intent boost (_intent_boost — nodes with excavated why/summary text rank higher) and a learning_factor derived from past sprawl capture/reflect outcomes (_learning_entry). find_doc_answer/best_section/doc_sections separately search hand-written docs (README, docs/) for a paragraph that already answers the question, returned first when found — this is the "doc excerpt" the MCP tool description references, sourced from actual repo documentation rather than graph nodes. The CLI's `sprawl ask` (non-JSON, non-verbose output only) prints one extra footer line after the answer — nodes used and a rough tokens-returned-vs-tokens-to-read-the-touched-files-in-full estimate, via sprawl/querylog.py's format_usage_footer(...); the same touched-files list is passed to log_query(...) so the query log's own aggregate (sprawl usage, docs/modules/memory.md) is built from the identical numbers, not a separately-computed guess.
- sprawl/affected.py — reverse traversal: resolve_seed(graph, query) finds a starting node, affected_nodes(...) walks edges backward up to --depth hops (optionally filtered to specific --relation types) to answer "what breaks if I change X", format_affected(...) renders the AffectedHit list.
- sprawl/why.py — launch-audit suggested enhancement ("the moment archaeology and documentation become one product"): `why(G, query, out_dir=...)` resolves *query* to a node via the same `sprawl.affected.resolve_seed` `affected` uses, then assembles a `WhyAnswer` purely from fields already on that node — `why`/`gotchas`/`scars`/`deprecated`/`churn_score`/`scar_count` (sprawl excavate/distill.py — docs/modules/intent-mining.md), plus a `ModuleDocsPointer` when `sprawl export module-docs` has already generated a page for the file's directory. The module-docs lookup reads the already-rendered `module-docs/index.md` table (sprawl/wiki.py's `_module_index`) to find the real, possibly collision-disambiguated slug rather than re-deriving one, then best-effort-excerpts either the file's own heading under "Why these files exist" or its "What's in here" bullet (sprawl/wiki.py's `_extract_file_excerpt`, tolerant of the page not existing or the file's entry having moved). No new extraction and no LLM call anywhere in this module — everything it reads was written by sprawl excavate or sprawl export module-docs. `format_why(...)` (CLI/MCP text) and `why_to_dict(...)` (`--json`) are the two renderings; both degrade to a plain "not generated yet" line, never an error, when excavated history or a module-docs page is missing. `sprawl why "<path>"` (CLI, `--dir` to point at a different sprawl-out/) and the `why` MCP tool (sprawl/serve.py) both call this module directly.
- sprawl/analyze.py's god_nodes(G, top_n) — backs sprawl god-nodes: the most-connected nodes by degree, treated as the graph's core abstractions.
- sprawl/benchmark.py — run_benchmark(graph_path) measures sprawl's context-window savings vs. a naive full-corpus baseline; compare_ask_vs_query(...) (sprawl benchmark --ask) scores ask against the older query approach on the same question set — this is a development/regression tool, not something an end user runs routinely.
- sprawl query itself (BFS/DFS traversal dispatch) lives in sprawl/cli.py rather than its own module; it shares graph-loading and token-budget logic with sprawl/ask.py and sprawl/affected.py.

## State: local scoring only, no external index

There is no vector database or embedding service — topical_similarity is deterministic token-overlap scoring computed fresh from graph.json on every call. The one piece of durable state that feeds ranking is sprawl-out/memory/ (see docs/modules/memory.md): outcomes recorded via sprawl save-result/capture shift future rank_candidates scores via learning_factor.

AGENT NOTE: sprawl query, sprawl ask, sprawl affected, and sprawl why each print a one-line factual status, "Navigating code with sprawl (<kind>: <question>)", to stderr before running (sprawl/cli.py's `_status_line`) — launch-audit finding A6, so tool use is visible in a transcript instead of reading as a silent scroll. Stderr only, never stdout, so it cannot pollute output an agent parses as the answer.

## Known edge cases / constraints

AGENT NOTE: ask has no vector/embedding index by design — topical_similarity is pure token-overlap plus the intent/learning boosts above. A question phrased with vocabulary the codebase doesn't use (no shared tokens with any node's intent_text/node_text) will rank poorly regardless of true relevance; rephrasing toward the codebase's own terminology (function/class/file names, docstring language) generally improves results.

AGENT NOTE: sprawl ask's doc-excerpt path (find_doc_answer) only searches files sprawl already extracted as doc nodes reachable from source_file paths under --repo-root; it will not surface an answer from a document sprawl hasn't indexed.

AGENT AVOID: don't treat sprawl query's node dump as a citation-quality source for an LLM-generated answer — it has no relevance ranking beyond graph adjacency and no citation guarantees the way sprawl ask's extractive mode does.

## Update Triggers

Update this file when the ranking formula in rank_candidates changes, when a new candidate-gathering strategy is added, when the doc-excerpt search logic changes, or when a new retrieval command is added alongside query/ask/affected/why.

## Related Docs

- docs/api/mcp-tools.md — the query_graph/ask/get_neighbors/shortest_path/god_nodes/why MCP tool contracts wrapping this module
- docs/modules/memory.md — how sprawl capture/reflect outcomes feed rank_candidates' learning_factor
- docs/architecture/data-flow.md — where retrieval sits in the overall read flow
- docs/modules/intent-mining.md — the why/gotchas/scars/deprecated fields sprawl why reads
- docs/modules/export.md — the module-docs page sprawl why points into
