# Intent Mining: Excavate, Distill, Drift

> Scope: Recovering "why" from git history and detecting when recorded intent no longer matches the code. Rendering context: N/A Project tier: 3 Last updated: 2026-08-13

## Overview

This is the flow behind sprawl excavate, sprawl drift, and (indirectly) every command that reads "excavated intent" — sprawl export module-docs, sprawl biography, and the ranking boost in sprawl ask. It has a deterministic half (pure git-log mining, no network) and an LLM-backed half (turning that history into prose why/gotchas/scars fields).

## Entry points

- sprawl excavate [path] — walks git history for file-level nodes already in graph.json; --no-llm runs only the deterministic pass, --github additionally pulls PR/review/issue context, --backend picks the LLM distiller.
- sprawl drift [path] — compares each node's recorded intent against its current code shape; --fix re-excavates only the flagged nodes.

## Key files

- sprawl/excavate.py — harvest(...)/harvest_with_github(...) build a HistoryBundle (commits touching a node's line range) via git log (_run_git). churn_score(...)/raw_churn(...)/churn_decay(...) compute a recency-weighted change-frequency score; is_scar_commit(...)/scar_count(...) detect commit messages that look like bug fixes/reverts/defensive changes ("scars"). This deterministic pass needs no LLM and makes zero network calls (sprawl excavate --no-llm).
- sprawl/distill.py — the LLM half. resolve_backend(...)/available_backends()/cli_agent_available(...) pick a distiller backend (any sprawl/llm.py backend name, or claude-cli/codex-cli to shell out to an installed CLI with no API key). build_prompt(node, bundle, ...) assembles the distillation prompt from the HistoryBundle; call_backend(...) invokes it; _parse_response(...) extracts structured fields; _apply_citation_filter(...) rejects claims the commit history doesn't actually support (see AGENT NOTE below) before they're written onto the node as why/gotchas/scars/deprecated. The same function also rejects any version-like token (e.g. a release number) in summary/why/scar/gotcha/deprecated text that doesn't appear anywhere in the bundle's commits, diffs, or GitHub PR/issue text — a real sha citation no longer excuses an invented version number. _clean(...) truncates any of those fields that exceed their MAX_*_CHARS cap at a sentence boundary when one falls within the closing third of the budget, falling back to a word boundary and then a hard cut. _claim_confidence(...) is the sole authority on a claim's stored EXTRACTED/INFERRED label, in both directions: it downgrades a self-reported EXTRACTED the cited commit message doesn't back up, and (as of the publish-readiness audit's A18) upgrades a self-reported INFERRED when that same message genuinely states the claim (measured by content-word overlap against `EXTRACTED_OVERLAP_THRESHOLD`, not by the citation existing) — a model playing it modest on a claim its own cited evidence spells out verbatim no longer gets taken at its word either way.
- sprawl/github_enrich.py — optional layer: pulls PR/review-thread/issue data keyed off commit SHAs already in a node's HistoryBundle, gated on --github and GITHUB_TOKEN/GH_TOKEN.
- sprawl/drift.py — analyze(...) is the drift pass: changed_lines_since(...) diffs a node's current code against the commit its intent was last excavated at (head_sha/path_head_shas track per-file HEAD SHAs), material_diff_lines(...) sets the "materially changed" line threshold (default 5, overridable via --material-lines), and a DriftFinding/DriftReport/DriftStats trio classifies each node as unchanged, drifted, or "drift: possible" (code changed but re-excavation came back with the same text — ambiguous, flagged rather than silently cleared). DriftCache caches per-file content hashes so unaffected files are skipped on repeat runs.

## State

The excavated fields (churn_score, scar_count, summary, why, gotchas, scars, deprecated) and the drift field are written directly onto graph nodes in sprawl-out/graph.json — this module has no separate storage; it mutates the same graph everything else reads. sprawl-out/.sprawl_analysis.json backs up the pre-excavation graph state.

AGENT SEE: docs/modules/graph-pipeline.md's AGENT NOTE on sprawl/build.py's excavated-field carry-forward. These fields survive here (sprawl excavate itself only ever adds keys via `node.update(...)`, never blanks them), but they used to be silently lost one layer up: `sprawl extract`/`sprawl update` re-extracting a file's AST/semantic tier replaced that file's whole node with a fresh, excavation-blind one from build_merge/merge_raw_extraction, and a subsequent `--no-llm` excavate pass would then backfill only churn_score/scar_count/summary — looking exactly like "excavation ran but every narrative vanished" (the incident recorded in commit 3b62713). build.py now transplants why/scars/gotchas/deprecated/generated_by/summary_version/source_confidence/excavated_at_commit/churn_score/scar_count forward from the old node onto the new one, matched by node id, whenever a re-extraction replaces a file's tier.

## Known edge cases / constraints

AGENT NOTE: --no-llm excavation populates churn_score/scar_count/summary only. The prose fields (why, gotchas, scars, deprecated) that sprawl export module-docs and sprawl biography render as "Why these files exist" / "Gotchas" / "Incident history" sections require an LLM backend — a --no-llm-only excavation produces module-docs pages with just a one-line docstring-derived summary and no incident history. This project's own docs (this file included) were generated after a --no-llm excavation pass; the richer prose sections were not populated for this run.

AGENT AVOID: don't trust an LLM-distilled why/gotcha claim at face value without checking its citation — sprawl/distill.py's _apply_citation_filter exists specifically because an unconstrained LLM pass will invent plausible-sounding rationale not actually supported by the commit history; the filter downgrades or drops unsupported claims, but only for what the citation logic catches.

AGENT NOTE: a valid sha citation does not by itself make a claim's content trustworthy — a real commit can still be paired with an invented detail inside the claim text, and a version number is the failure mode this module has hit in practice (a fastapi narrative cited a genuine commit but claimed a crash existed "after 0.181.2", a release number that never existed in that project's history). _apply_citation_filter's version-token check (_evidence_versions/_unverifiable_versions) catches this specific case; it is not a general fact-checker, so an invented count, percentage, or non-dotted-number claim can still slip through uncaught.

AGENT NOTE: sprawl drift's "drift: possible" tag (as opposed to a clean drift/no-drift verdict) means the code changed materially but re-excavation produced text unchanged from before — treat this as "needs a human look," not as an automatic pass.

## Update Triggers

Update this file when the excavation schema (which fields harvest/distill write onto a node) changes, when a new distiller backend path is added, when the drift material-change heuristic changes, or when GitHub enrichment adds new fields.

## Related Docs

- docs/architecture/data-flow.md — the excavation flow's place between the build and read flows
- docs/api/external-services.md — the LLM backends and GitHub auth this module depends on
- docs/modules/export.md — how excavated intent is rendered into module-docs/biography output
