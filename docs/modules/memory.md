# Session Memory: Capture & Reflect

> Scope: The forward-capture + reflection loop that turns agent-session context and query outcomes into a durable, ranked lessons file. Rendering context: N/A Project tier: 3 Last updated: 2026-08-10

## Overview

This is sprawl's feedback loop (PRD M6): rather than only building a static graph, sprawl records what an AI agent asked, decided, and hit as constraints during a coding session, then aggregates those notes into sprawl-out/reflections/LESSONS.md and folds the signal back into sprawl ask's ranking. It is opt-in and off by default for the commit-hook path (--hook off unless enabled).

## Entry points

- sprawl capture — files the current session's context (asked/decided/constraints, or free-text via --note) into sprawl-out/memory/; normally triggered by a git commit hook (--hook on|off controls whether it runs automatically) rather than invoked by hand.
- sprawl reflect — aggregates everything in sprawl-out/memory/ into sprawl-out/reflections/LESSONS.md.
- sprawl save-result — records a single Q&A outcome (useful | dead_end | corrected) for one query, the finer-grained sibling of full-session capture.
- sprawl usage — local usage counter aggregated from the query log below: lookups logged, and a rough chars/4 estimate of tokens sprawl returned vs. tokens it would have cost to read the touched files directly. Off/empty whenever the query log itself is off/empty (the default) — see AGENT NOTE.

## Key files

- sprawl/capture.py — parse_context(text)/parse_commit_message(message) extract structured asked/decided/constraint fields from free text and commit messages; sanitize_captured/_sanitize_one_line strip and cap captured text (redaction — see AGENT NOTE); build_capture_note(...) assembles the markdown note; capture_commit(...) is the hook entry point that runs at commit time, writing via write_session_note(...) and optionally mirroring to git notes (mirror_to_git_notes, gated by git_notes_enabled/SPRAWL_CAPTURE_GIT_NOTES) so the note travels with the commit even outside sprawl-out/.
- sprawl/reflect.py — parse_memory_doc(text)/load_memory_docs(memory_dir) read every note back in; _load_node_community/_doc_community optionally group notes by the graph community they relate to (when --graph is passed) rather than treating memory as flat. The aggregation weights each outcome by recency (--half-life-days, default 30 — see churn_decay-style exponential decay, same pattern as sprawl/excavate.py's churn scoring) and requires --min-corroboration (default 2) distinct useful results before preferring a node.
- sprawl/querylog.py — log_query(...) is a separate, always-cheap append-only JSONL log of query interactions (not the structured memory notes above); fail-silent by design (a logging failure must never break a query). SPRAWL_QUERY_LOG/SPRAWL_QUERY_LOG_DISABLE/SPRAWL_QUERY_LOG_ENABLE/SPRAWL_QUERY_LOG_RESPONSES control what's logged. For `ask`/`mcp_ask` lookups, `log_query` also accepts `source_files`/`repo_root`; when given, it derives and stores `full_file_tokens_estimate` (via `estimate_full_file_tokens`, on-disk file size / 4, containment-checked against repo_root the same way `sprawl.ask._resolve_doc_path` is) plus `source_files_touched`, so those two figures are captured once, at log time, rather than recomputed later. `usage_summary(log_path=None, *, since=None) -> UsageSummary` is the aggregator: total lookup count, `by_kind`, and the two token estimates (tokens sprawl returned vs. tokens the touched files would have cost to read, plus the apples-to-apples "saved" figure over just the lookups that have both numbers) — this is the function `sprawl usage` and `ask`'s CLI footer both call, and the one a future index-page generator should import directly rather than shelling out. `format_usage_footer(...)` and `estimate_tokens_from_chars(...)` are the shared formatting/estimate helpers behind the `ask` footer, kept in this module so the footer and the aggregate counter always compute tokens the same way.
- sprawl/ask.py's learning_factor(score)/_learning_entry(...) — the consumer side: rank_candidates reads sprawl-out/memory/'s aggregated signal (via sprawl/reflect.py's loading helpers) to boost/demote candidate nodes based on past outcomes for similar questions.

## State

sprawl-out/memory/ — one note file per captured session/result (git-hook-driven or manual). sprawl-out/reflections/LESSONS.md — the deterministic, human-and-agent-readable aggregate reflect produces; regenerated from memory/ each run, not incrementally updated. Optionally mirrored to refs/notes/sprawl (git notes) when SPRAWL_CAPTURE_GIT_NOTES is on. The query log itself (default path `~/.cache/sprawl-queries.log`, or SPRAWL_QUERY_LOG) is the only state `sprawl usage`/`usage_summary` read; nothing new is written beyond the two additive JSONL fields above.

## Known edge cases / constraints

AGENT NOTE: capture redaction (sanitize_captured/_sanitize_one_line, MAX_FIELD_CHARS) exists because captured text can include free-form agent output that might contain secrets or overly long dumps; a fix landed in this build session (M6 T6.2) specifically to close redaction leaks and a silent session-note loss bug — treat capture's sanitization path as security-sensitive, not just cosmetic truncation.

AGENT NOTE: reflect's aggregation is fully deterministic (no LLM call) — the same memory/ contents always reflect() to the same LESSONS.md, which is what makes it safe to run in CI or a hook without cost/nondeterminism concerns.

AGENT AVOID: don't assume sprawl capture ran for a given commit just because sprawl-out/memory/ exists — --hook defaults to off, so capture only fires automatically once explicitly enabled (sprawl hook install plus --hook on), otherwise it's a manual, per-session action.

AGENT NOTE: sprawl usage is only ever as populated as the query log it reads — the log is opt-in and off by default (see SPRAWL_QUERY_LOG* above), so a fresh install correctly reports 0 lookups rather than an error. Every number `usage_summary`/`sprawl usage`/the `ask` footer report is explicitly labeled an estimate (on-disk file size / 4, not a real tokenizer count) — do not present these as exact figures in any consumer, including a future index page.

## Update Triggers

Update this file when the captured-note schema (asked/decided/constraint fields) changes, when the reflection weighting formula (half-life, corroboration threshold) changes, or when a new consumer of the memory signal is added beyond sprawl/ask.py's ranking.

## Related Docs

- docs/modules/query-ask.md — how reflect's aggregated signal feeds sprawl ask's ranking
- docs/architecture/data-flow.md — this loop's place as the third, feedback-oriented data flow
- docs/infra/environment.md — SPRAWL_CAPTURE / SPRAWL_QUERY_LOG* environment variables
