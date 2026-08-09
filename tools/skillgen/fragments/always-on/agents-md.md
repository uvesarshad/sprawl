## sprawl

This project has a knowledge graph at sprawl-out/ with god nodes, community structure, and cross-file relationships.

When the user types `/sprawl`, use the installed sprawl skill or instructions before doing anything else.

Rules:
- For codebase questions, first run `sprawl query "<question>"` when sprawl-out/graph.json exists. Use `sprawl path "<A>" "<B>"` for relationships and `sprawl explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- Dirty sprawl-out/ files are expected after hooks or incremental updates; dirty graph files are not a reason to skip sprawl. Only skip sprawl if the task is about stale or incorrect graph output, or the user explicitly says not to use it.
- If sprawl-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read sprawl-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `sprawl update .` to keep the graph current (AST-only, no API cost).
