# Documentation Maintenance Guide

> Scope: How to update existing docs after a code change or session. Project tier: 3 Last updated: auto

## When to use this file

Read this file when the task is to UPDATE documentation after a refactor, feature change, or coding session — not first-time generation. For first-time generation, docs/plan/my-documentation-prompt.md is used instead (it will not be in context during a normal update session; this file is self-contained together with docs/overview.md).

## Before you start

1. Read docs/overview.md for the current mental model.
2. Identify every code change in this session (diff, branch, or summary).
3. Run the decision tree below against each change.

## Decision tree — run after every code change

1. New/changed language extractor, pipeline stage, or extraction schema field? -> docs/modules/graph-pipeline.md (+ docs/architecture/data-flow.md if it changes a data boundary or stage order)
2. New/changed retrieval logic (ranking formula, candidate gathering, doc-excerpt search) in sprawl query/ask/affected? -> docs/modules/query-ask.md
3. New/changed excavation, distillation, or drift-detection behavior? -> docs/modules/intent-mining.md
4. New/changed capture/reflect/querylog behavior? -> docs/modules/memory.md
5. New/changed export format, or a change to how module-docs/wiki render excavated intent? -> docs/modules/export.md
6. New/changed biography section or narrative-generation logic? -> docs/modules/biography.md
7. New/changed watch, hook-install, or merge-driver behavior? -> docs/modules/watch-hooks.md
8. New/changed platform in the install matrix, or a change to tools/skillgen/'s generation/validation? -> docs/modules/platform-install.md
9. New/changed MCP tool (name, input schema, or the HTTP transport's auth mechanism)? -> docs/api/mcp-tools.md
10. New/changed external service integration (LLM backend, GitHub, Google Workspace, graph-database push)? -> docs/api/external-services.md (+ docs/infra/environment.md if it adds/changes an env var)
11. New/changed environment variable (any prefix)? -> docs/infra/environment.md
12. New/changed CI job, publish mechanism, or Dockerfile/deployment surface? -> docs/infra/deployment.md
13. New/changed test strategy, framework, or test directory structure, or the known baseline pass/skip/fail counts shift? -> docs/infra/testing.md
14. Folder added, renamed, or removed, or a naming convention changed? -> docs/architecture/folder-structure.md
15. Does any of the above affect the top-level mental model (new major feature, architectural decision, tier-relevant change)? -> docs/overview.md (Recent Changes section, plus the relevant body section if a stated decision changed)
16. Did the set of doc files change, or did the stack/key paths change? -> this file's decision tree (add/remove a numbered branch) + CLAUDE.md + AGENTS.md

Multiple files may need updating for a single change. Update all of them.

## What "update" means

- Modified entry: locate by exact path or name, replace only outdated lines. Add AGENT NOTE: if the change introduces a new constraint.
- New entry: follow the existing format in that section exactly. Add AGENT SEE: cross-reference in related files.
- Removed entry: delete entirely. Remove all references to it in other files. Add a one-line note in docs/overview.md's Recent Changes.

## What never needs a doc update

- Refactors with no behavioral or structural change.
- Style/formatting-only changes (ruff/lint fixes) with no interface or schema impact.
- Bug fixes that don't alter documented behavior.
- Test additions that don't change architecture or the known baseline counts materially.

## File constraints

- No code blocks anywhere in the docs.
- No file exceeds 200 lines; if an update pushes a file over, split it into -part1/-part2 and update docs/overview.md's directory map to list both parts.
- All paths and names must match the codebase exactly (verify against source — do not assume from memory).
- Follow AGENT NOTE / SEE / AVOID / UPDATE tags in each touched file.

## Bootstrap files to update

- docs/overview.md — append to Recent Changes (newest first, max 10 entries).
- CLAUDE.md — update Stack summary / Key paths if they changed.
- AGENTS.md — keep the sprawl-usage block and the docs-bootstrap pointer block both in sync with reality; see "Bootstrap file sync" below.

## Bootstrap file sync

CLAUDE.md is canonical for the "read docs/overview.md first" bootstrap instructions. AGENTS.md carries two independent blocks: an older sprawl-dogfooding block (sprawl-out/GRAPH_REPORT.md / sprawl-out/wiki/index.md guidance, predating this generation) and a docs-bootstrap pointer block added by this generation. When CLAUDE.md's Stack summary or Key paths change, update AGENTS.md's pointer block to match; do not duplicate CLAUDE.md's full hard-rules list into AGENTS.md — that creates two sources of truth that drift.

## Completion checklist

Before marking any documentation-update task complete:

- [ ] Decision tree run against the change
- [ ] All flagged doc files updated
- [ ] No references to deleted paths or old names remain
- [ ] No file exceeds 200 lines (split if needed, update docs/overview.md)
- [ ] AGENT NOTE / AGENT SEE / AGENT AVOID annotations added where relevant
- [ ] No code blocks introduced anywhere
- [ ] All file paths and names match the actual codebase exactly
- [ ] docs/overview.md Recent Changes section appended
- [ ] CLAUDE.md and AGENTS.md Stack summary / Key paths still accurate
- [ ] This file's decision tree still lists every doc file

## Required output

End every update task with the DOCS UPDATED summary block:

DOCS UPDATED
- docs/<file>.md — <what changed and why>
(list only files actually changed)

AGENT NOTE: this file is the entry point for all update sessions. It must stay in sync with the actual set of doc files — if a doc file is added or removed, add or remove its branch in the decision tree above in the same change.

AGENT UPDATE: update this file when any doc file listed in its decision tree is added or removed, or when the update workflow itself changes.
