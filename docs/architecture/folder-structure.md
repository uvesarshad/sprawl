# Folder Structure

> Scope: Maps every top-level and major second-level folder to its purpose. Rendering context: N/A Project tier: 3 Last updated: 2026-08-10

## Overview

sprawl is a single Python package (sprawl/) plus a test suite that mirrors it one-to-one (tests/), a code-generation tool for AI-agent skill files (tools/skillgen/), and a docs/ tree that mixes this AI-agent documentation with human-facing product docs. There is no frontend build, no monorepo, no service split — everything ships in one PyPI package.

## Top-level folders

- sprawl/ — the library and CLI. Every sprawl <command> dispatches from sprawl/cli.py into a same-named module (sprawl/extract.py, sprawl/ask.py, sprawl/drift.py, etc.). One file per pipeline stage or feature; see docs/modules/ for the grouping.
- sprawl/exporters/ — output-format writers factored out of sprawl/export.py: sprawl/exporters/html.py, sprawl/exporters/webgl_html.py, sprawl/exporters/graphdb.py (Neo4j/FalkorDB), sprawl/exporters/biography.py, sprawl/exporters/base.py (shared constants/helpers).
- sprawl/exporters/vendor/ — third-party exporter code vendored in-tree rather than pulled as a dependency (2 files, no recovered git-history intent — treat as untouched upstream code).
- sprawl/extractors/ — per-language and per-format extractors that sprawl/extract.py's dispatch table calls into: sprawl/extractors/rust.py, sprawl/extractors/go.py, sprawl/extractors/csharp.py, sprawl/extractors/dart.py, sprawl/extractors/elixir.py, sprawl/extractors/pascal.py, sprawl/extractors/pascal_forms.py, sprawl/extractors/sql.py, sprawl/extractors/terraform.py, sprawl/extractors/blade.py, sprawl/extractors/razor.py, sprawl/extractors/apex.py, sprawl/extractors/dm.py, sprawl/extractors/verilog.py, sprawl/extractors/fortran.py, sprawl/extractors/julia.py, sprawl/extractors/bash.py, sprawl/extractors/markdown.py, sprawl/extractors/json_config.py, sprawl/extractors/sln.py (Visual Studio solution files), sprawl/extractors/objc.py, plus sprawl/extractors/engine.py (shared tree-sitter query engine), sprawl/extractors/models.py (shared dataclasses), sprawl/extractors/resolution.py (shared cross-file resolution helpers), sprawl/extractors/base.py.
  AGENT NOTE: languages handled directly in sprawl/extract.py via tree-sitter (Python, JS/TS, Java, C/C++, Ruby, Kotlin, Scala, PHP, Swift, Lua, Zig, PowerShell) are NOT duplicated here; sprawl/extractors/ is for languages/formats extracted through a separate code path.
- sprawl/skills/ — the generated AI-agent skill files sprawl install writes into a consuming project, one subfolder per platform: sprawl/skills/claude/, sprawl/skills/codex/, sprawl/skills/opencode/, sprawl/skills/kilo/, sprawl/skills/kiro/, sprawl/skills/pi/, sprawl/skills/trae/, sprawl/skills/droid/, sprawl/skills/claw/, sprawl/skills/copilot/, sprawl/skills/vscode/, sprawl/skills/amp/, sprawl/skills/agents/, sprawl/skills/windows/. 112 markdown files total. These are build outputs of tools/skillgen/, not hand-edited — see AGENT AVOID below.
  AGENT AVOID: never hand-edit a file under sprawl/skills/. Edit the source fragment in tools/skillgen/fragments/ and run python -m tools.skillgen (CI's skillgen-check job fails a PR that hand-edits a generated file and forgets to re-run the generator).
- sprawl/always_on/ — the shorter "always loaded" instruction fragments (sprawl/always_on/claude-md.md, sprawl/always_on/gemini-md.md, sprawl/always_on/agents-md.md, sprawl/always_on/vscode-instructions.md, sprawl/always_on/kiro-steering.md, sprawl/always_on/antigravity-rules.md) injected into a project's own CLAUDE.md/AGENTS.md/etc. by the install subcommands, distinct from the full skill files above.
- tools/skillgen/ — the code generator that produces sprawl/skills/ and sprawl/always_on/ from source fragments. tools/skillgen/fragments/ holds the per-section source text; tools/skillgen/platforms.toml declares per-platform output shape; tools/skillgen/gen.py is the generator entry point; tools/skillgen/expected/ holds the committed golden output CI diffs against.
- tests/ — one test_<module>.py per sprawl/<module>.py, plus tests/fixtures/ (sample source files in every supported language, used as extraction fixtures) and tests/conftest.py (shared pytest fixtures). 192 files under tests/, mirroring sprawl/'s naming 1:1 by convention (not framework-enforced).
- docs/ — this documentation tree. docs/architecture/, docs/api/, docs/modules/, docs/infra/, docs/overview.md and docs/maintenance.md (this generation) are AI-agent-facing. docs/how-it-works.md, docs/docker-mcp-sqlite.md, docs/node-summaries-rfc.md, docs/translations/ (README translated into ~20 locales), docs/superpowers/ (internal design specs) and docs/assets/ predate this generation and remain human/product-facing; see docs/overview.md's directory map for the split.
  AGENT NOTE: docs/plan/ is a separate, older tree — the engineering build log (PRD handoffs, per-task VERIFY notes, decision records). It is not part of this generated doc set and is not meant for "how do I use/extend sprawl" questions; docs/overview.md is.
- scripts/ — one-off maintenance scripts (scripts/gen_demo_path.py generates a README demo asset); not part of the installed package.
- .github/workflows/ — CI: .github/workflows/ci.yml (skillgen check, matrix pytest on 3.10/3.12, bandit/pip-audit), .github/workflows/publish.yml (PyPI trusted publishing on GitHub Release), .github/workflows/release-graph.yml (attaches a self-graph asset to each release).
- build/, sprawl.egg-info/, .venv/, .pytest_cache/, .ruff_cache/, .hypothesis/ — tool-generated, gitignored (build/ and caches) or local-only; not source.
- sprawl-out/ — the tool's own output directory when run against a target repo (graph.json, GRAPH_REPORT.md, module-docs/, memory/, etc.). Gitignored. sprawl/paths.py is the single source of truth for this directory name.
- worked/ — tracked example outputs from running sprawl against other real repositories (worked/mixed-corpus/, worked/karpathy-repos/, worked/httpx/, worked/rsl-siege-manager/, worked/example/), used as demos/fixtures for manual review, not consumed by tests or the package.

## Naming conventions

- Python modules: snake_case, one concern per file, named after the CLI verb it backs where one exists (sprawl/drift.py backs sprawl drift, sprawl/capture.py backs sprawl capture).
- Test files: tests/test_<module>.py mirrors sprawl/<module>.py. A second convention layered on top: tests/test_<module>_rationale_1... nodes appear in the graph (not the filesystem) when sprawl excavate recovers a "why" annotation for a test file — this is graph-node naming, not a filesystem convention.
- CLI subcommands: single lowercase words or hyphenated verb phrases (cluster-only, merge-graphs, check-update), matching the sprawl <command> usage text in sprawl/cli.py.
- Environment variables: SPRAWL_ prefix for tool-specific toggles (SPRAWL_FORCE, SPRAWL_DEBUG, SPRAWL_OUT); unprefixed names are third-party API conventions sprawl reads as-is (ANTHROPIC_API_KEY, GEMINI_API_KEY, GITHUB_TOKEN).
- Skill/always-on fragments: sprawl/skills/<platform>/ and sprawl/always_on/<platform>-*.md use the consuming tool's own name (claude, codex, opencode, kiro, vscode, ...) as the folder/file discriminator.

## Co-located vs. shared

- Co-located: each tests/test_<module>.py lives directly under tests/, not nested to mirror sprawl/'s (flat) package layout, because sprawl/ itself has no subpackages besides exporters/, extractors/ and skills/.
- Shared: sprawl/extractors/base.py, sprawl/extractors/engine.py, sprawl/extractors/models.py and sprawl/exporters/base.py hold cross-cutting helpers/constants their sibling files import; sprawl/security.py and sprawl/paths.py are shared across nearly every module (URL/path validation, the sprawl-out/ path constant).

## Framework-specific requirements

None in the web-framework sense (no pages/, no app/, no route-file convention) — sprawl is a CLI + library, not a rendered application. The one structural rule enforced by tooling is the sprawl/skills/ and sprawl/always_on/ generated-file convention above, checked by tools/skillgen --check in CI.

## Update Triggers

Update this file when a top-level folder is added, renamed, or removed; when a new per-language extractor or per-format exporter file is added; or when a naming convention changes (e.g. a new environment-variable prefix, a new skill-platform folder).

## Related Docs

- docs/overview.md — full directory map of docs/ itself and the project's tech stack
- docs/architecture/data-flow.md — how a file moves through detect -> extract -> build -> cluster -> analyze -> report -> export
- docs/modules/platform-install.md — what sprawl/skills/ and sprawl/always_on/ are for and how tools/skillgen/ generates them
