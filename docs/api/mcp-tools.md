# MCP Tools (Route-Handler Equivalent)

> Scope: Every tool sprawl/serve.py exposes over the Model Context Protocol, and the two transports it ships. Rendering context: Server (isomorphic process for stdio; separately hostable service for HTTP) Project tier: 3 Last updated: 2026-08-10

## Overview

sprawl has no REST/GraphQL API. Its equivalent "API layer" is sprawl/serve.py: an MCP (Model Context Protocol) server that exposes read access to sprawl-out/graph.json as a fixed set of named tools, each with a JSON input schema, callable by any MCP client (Claude Code, Claude Desktop, Cursor, etc.). This is the file the Tier 3 "route handlers" convention maps onto in this project.

AGENT NOTE: sprawl serve is read-only. No tool below writes to graph.json; the only write path into the graph is the CLI (sprawl extract/update/excavate/drift), run separately.

AGENT NOTE: every tool in the list below carries a display title, "Navigating code with sprawl", set via both `title` (types.Tool, the MCP 2025-06-18+ spec field) and `annotations.title` (types.ToolAnnotations, the older, still-recommended display hint) — a factual status label a host can surface while the tool runs, distinct from `description` (sent to the LLM for tool selection, not shown live). Added for launch-audit finding A6 ("tool use is invisible to the user"); the label is fixed and identical across every tool, built by _build_server's `_display_title()` helper in sprawl/serve.py, with a getattr guard so an `mcp` release too old to define ToolAnnotations still gets `title` alone rather than raising.

## Transports

- stdio (default): sprawl serve [graph_path] starts the server over stdio, the per-developer transport an MCP client launches as a subprocess. No auth — trust is scoped to "whoever can launch this process."
- HTTP (opt-in): sprawl/serve.py's serve_http(...) builds a Starlette ASGI app for the Streamable HTTP transport, for running sprawl as a shared network service (the Dockerfile's default entrypoint). Requires the [mcp] extra (pulls mcp + starlette + uvicorn).

## Auth requirement

The HTTP transport is gated by _ApiKeyMiddleware (sprawl/serve.py), a pure-ASGI bearer-check: pass --api-key on the CLI or set SPRAWL_API_KEY, and every HTTP request must present that key. There is no per-tool or per-user permission model — one shared key gates the whole server, or the server runs unauthenticated if no key is configured (the Dockerfile's example run command sets --api-key explicitly). The stdio transport has no equivalent gate; it is not network-reachable.

## Multi-project support

Every tool schema additively gets an optional project_path property (an absolute path to a directory containing its own sprawl-out/graph.json). Omitting it uses the graph the server was started with — this is backward-compatible with callers written before multi-project support existed.

## Tools

- query_graph — BFS/DFS traversal search. Request: question (required), mode (bfs default | dfs), depth (default 3), token_budget (default 2000), context_filter (edge-relation allowlist). Response: relevant nodes/edges rendered as text context, capped at token_budget.
- ask — answer-first retrieval. Request: question (required), verbose (append ranked node list, default false), top_k (default 8), token_budget (default 2000), synthesize (run an LLM backend for prose, default false — off by default because the MCP caller is already a model). Response: a short cited answer; the doc string calls this the preferred tool over query_graph for "how/why does X work" questions, reserving query_graph for when the raw subgraph is wanted.
- get_node — Request: label (required, node label or ID). Response: full attributes for one node, including a `Summary:` line (with its LLM-derived/deterministic/hand-authored/captured provenance) when the node carries an excavated `summary` — see docs/modules/intent-mining.md's node-summaries RFC note.
- why — "why does this file exist": joins the node's excavated why/gotchas/incident-history/deprecated fields (sprawl excavate/distill — same underlying data get_node's Summary line reads from, no new extraction) with a pointer into its already-generated `sprawl export module-docs` page for the containing directory, when one exists. Request: path (required, file path or node label/ID, resolved via sprawl.affected.resolve_seed — the same resolver `affected` uses). Response: sprawl.why.format_why's text — a "No excavated history for this file yet" / "No module-docs page generated yet" line in place of either half when that data doesn't exist yet, never an error. See docs/modules/query-ask.md.
- get_neighbors — Request: label (required), relation_filter (optional relation-type filter), token_budget (default 2000). Response: direct neighbors and their edge details.
- get_community — Request: community_id (required, 0-indexed by size), token_budget (default 2000). Response: every node in that community.
- god_nodes — Request: top_n (default 10). Response: the most-connected nodes (the graph's core abstractions).
- graph_stats — Request: none. Response: node/edge counts, community count, confidence-label breakdown.
- shortest_path — Request: source (required), target (required), max_hops (default 8). Response: the shortest path between two concepts.
- list_prs — Request: base (branch, auto-detected if omitted), repo (owner/repo, defaults to current). Response: open GitHub PRs with CI status, review state, and which graph communities each touches (blast radius) — reads via sprawl/prs.py, needs a GitHub remote and GITHUB_TOKEN/GH_TOKEN or gh auth.
- get_pr_impact — Request: pr_number (required), repo (optional). Response: files changed, communities affected, node-touch count for one PR.
- triage_prs — Request: base (optional), repo (optional). Response: every actionable open PR (correct base branch, not stale) with full graph-impact data, for review-priority/merge-order reasoning.

## Error responses

Malformed input (missing a required field, an out-of-range community_id, a label that resolves ambiguously via find_node_ambiguity) is returned as a text error inside the tool's TextContent result, not as an MCP protocol-level failure — callers should treat any tool response as data to inspect rather than assuming success from a non-throwing call. A graph_path that fails validation (wrong extension, missing file, over the size cap enforced by sprawl/security.py's check_graph_file_size_cap) raises before any tool call is served.

## Update Triggers

Update this file when a tool is added, removed, renamed, or its inputSchema changes; when the HTTP transport's auth mechanism changes; or when a new transport is added.

## Related Docs

- docs/architecture/data-flow.md — where these tools sit in the overall read flow
- docs/modules/query-ask.md — the query/ask/affected retrieval logic these tools wrap
- docs/infra/deployment.md — running the HTTP transport via Docker
