# Agent Instructions — sprawl

## Start here

Read docs/overview.md before doing anything else. It contains the full mental model: stack, architecture, data flow, module map, and glossary.

## Documentation index

docs/overview.md lists every doc file and what it covers. Navigate from there. Do not rely on memory or assumptions.

## For documentation updates

If this task is to update or maintain documentation (after a refactor or coding session), read docs/maintenance.md and follow it. Do not re-run first-time generation.

## Before every task

1. Read docs/overview.md
2. Read the relevant module doc in docs/modules/ if one exists
3. Make the change
4. Follow docs/maintenance.md and the AGENT UPDATE: tags in the affected doc files
5. Output a DOCS UPDATED summary before marking the task complete

## Hard rules

- Never invent file paths, function names, or CLI flags. Always verify against the actual codebase (sprawl/, tests/).
- Never hand-edit a file under sprawl/skills/ or sprawl/always_on/ — edit the source fragment in tools/skillgen/fragments/ and regenerate (python -m tools.skillgen), or CI's skillgen-check job will fail the PR.
- Never add a language extractor without updating docs/modules/graph-pipeline.md and adding a fixture under tests/fixtures/.
- Never add an environment variable without updating docs/infra/environment.md.
- If a docs/ file would exceed 200 lines after your update, split it and update docs/overview.md to list both parts.

## Docs update tags

Throughout the /docs files you will find: AGENT NOTE: — constraint you must follow. AGENT SEE: — cross-reference to read. AGENT AVOID: — anti-pattern to skip. AGENT UPDATE: — doc files to update when this area changes.

## Bootstrap file sync

CLAUDE.md and AGENTS.md must stay in sync on the Stack summary / Key paths below. AGENTS.md also carries its own pre-existing sprawl-dogfooding block (unrelated to this sync rule) — see docs/maintenance.md's "Bootstrap file sync" section for the split.

## Stack summary

Python >=3.10, uv-managed CLI + library, no frontend/database; networkx + tree-sitter for graph extraction, optional MCP (starlette/uvicorn) for the HTTP transport. See docs/overview.md for the full stack.

## Key paths

- sprawl/cli.py — command dispatch for every `sprawl <command>`
- sprawl/extract.py, sprawl/build.py, sprawl/cluster.py — the extraction/graph-build pipeline
- sprawl/ask.py, sprawl/affected.py — retrieval
- sprawl/excavate.py, sprawl/distill.py, sprawl/drift.py — git-history intent mining
- sprawl/serve.py — the MCP server (stdio + HTTP transports)
- sprawl/export.py, sprawl/wiki.py, sprawl/exporters/ — output formats
- tests/ — one test_<module>.py per sprawl/<module>.py
- docs/overview.md — full documentation entry point

AGENT NOTE: CLAUDE.md must stay under 80 lines. It is a bootstrap file, not a full reference. All detail lives in /docs. Keep it short and hard.
