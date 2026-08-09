---
trigger: always_on
description: Consult the sprawl knowledge graph at sprawl-out/ for codebase and architecture questions.
---

## sprawl

This project has a sprawl knowledge graph at sprawl-out/.

Rules:
- For codebase or architecture questions, when `sprawl-out/graph.json` exists, first run `sprawl query "<question>"` (CLI) or `query_graph` (MCP). Use `sprawl path "<A>" "<B>"` / `shortest_path` for relationships and `sprawl explain "<concept>"` / `get_node` for focused concepts. These return a scoped subgraph, usually much smaller than `GRAPH_REPORT.md` or raw grep output.
- If sprawl-out/wiki/index.md exists, navigate it instead of reading raw files
- Read sprawl-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context
- After modifying code files in this session, run `sprawl update .` to keep the graph current (AST-only, no API cost)
