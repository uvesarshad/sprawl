## sprawl

This project has a sprawl knowledge graph at sprawl-out/.

Rules:
- Before answering architecture or codebase questions, read sprawl-out/GRAPH_REPORT.md for god nodes and community structure
- If sprawl-out/wiki/index.md exists, navigate it instead of reading raw files
- After modifying code files in this session, run `sprawl update .` to keep the graph current (AST-only, no API cost)

## Documentation bootstrap

This project uses CLAUDE.md as the canonical agent bootstrap file. Read CLAUDE.md first, then docs/overview.md.

For documentation update tasks, read docs/maintenance.md.

Hard rules, the before-every-task workflow, and the docs update tags all live in CLAUDE.md. Do not duplicate them here — that creates two sources of truth that drift.

AGENT NOTE: keep this section as a pointer only. The "sprawl" section above is a separate, pre-existing block (sprawl using itself as a dogfooded knowledge-graph skill) and is not part of the CLAUDE.md sync rule.
