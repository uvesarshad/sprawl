# Graph Pipeline

> Scope: File discovery, extraction, graph assembly, clustering, and analysis — the modules behind sprawl extract/update/cluster-only. Rendering context: N/A (offline batch pipeline) Project tier: 3 Last updated: 2026-08-13

## Overview

This is sprawl's core, non-optional feature: turning a directory into sprawl-out/graph.json. Every other module (ask, export, excavate, biography, serve) reads the output this pipeline produces. It is entirely local for code (tree-sitter AST parsing); an LLM backend is only invoked for non-code files (docs/papers/images) unless --code-only is passed.

## Entry points

- sprawl extract <path> — full pipeline, first run or --force full re-scan.
- sprawl update <path> — incremental re-extraction of changed files only (no LLM needed), the command the post-commit/post-checkout git hooks call.
- sprawl cluster-only <path> — rerun clustering + report generation on an existing graph.json without re-extracting.

## Key files

- sprawl/detect.py — classify_file(path) buckets every file into a FileType (code/doc/paper/image/unsupported) honoring .gitignore and .sprawlignore. Also does the Office/PDF-to-Markdown conversion (docx_to_markdown, xlsx_to_markdown, extract_pdf_text) for non-code files that reach the LLM pass.
- sprawl/extract.py — one extract_<lang>(path) function per language handled directly via tree-sitter: extract_python, extract_js, extract_java, extract_groovy, extract_c, extract_cpp, extract_ruby, extract_csharp, extract_kotlin, extract_scala, extract_php, extract_lua, extract_swift, extract_svelte, extract_astro, extract_vue, plus Delphi/VS-project formats (extract_lazarus_package, extract_slnx, extract_csproj, extract_xaml). Each returns a {nodes, edges} dict; _safe_extract(extractor, path) wraps every call so one bad file doesn't abort the run.
- sprawl/extractors/ — extractors for languages/formats not handled inline in extract.py (Rust, Go, Dart, Elixir, Pascal, SQL, Terraform, Blade, Razor, Apex, DM, Verilog, Fortran, Julia, Bash, Markdown, JSON config, sln). sprawl/extractors/engine.py holds the shared tree-sitter query-execution helpers these use.
- sprawl/ids.py — normalize_id/make_id: the single source of truth for turning a raw label into a stable graph node ID. AGENT OWNER: any code that constructs a node ID by hand instead of calling through here risks ID drift across reruns.
- sprawl/build.py — merges per-file extraction dicts into one nx.Graph: dedupe_nodes/dedupe_edges, _disambiguate_file_node_labels (resolves same-basename files across directories), edge_data/edge_datas (attribute lookup helpers other modules import). build_merge(...)/merge_raw_extraction(...) (the --no-cluster mirror) are the incremental entry points sprawl extract/update actually call: a source_file re-extracted this run REPLACES its prior tier's (AST vs semantic) nodes/edges wholesale rather than accumulating alongside them — see AGENT NOTE below for what that replace step now protects.
- sprawl/validate.py — validate_extraction(data)/assert_valid(data) enforce the extraction schema (required node/edge fields, well-formed intent/drift/excavation/position sub-objects) before a merged graph is trusted.
- sprawl/cluster.py — cluster(G) runs community detection: Leiden via graspologic when installed, Louvain (networkx) fallback, with _split_community breaking oversized communities apart; cohesion_score/score_all rate community quality.
- sprawl/analyze.py — read-only derived statistics: god_nodes (most-connected), surprising_connections/find scoring for cross-community edges, suggest_questions, graph_diff (structural diff between two graph snapshots), find_import_cycles.
- sprawl/report.py — generate(...) renders GRAPH_REPORT.md, folding in optional drift (load_drift_for_report) and work-memory learning (load_learning_for_report) sections when present.
- sprawl/manifest.py / sprawl/manifest_ingest.py — manifest.json tracks file hashes for incremental extraction (detect_incremental) and ingests package-manifest files (package.json, Cargo.toml, etc.) as first-class graph nodes.
- sprawl/cache.py — the semantic-extraction cache: cached_word_count/load_cached/save_cached key on file content hash + prompt fingerprint, so an unchanged doc/paper file skips a repeat LLM call on rebuild.
- sprawl/symbol_resolution.py, sprawl/pascal_resolution.py, sprawl/ruby_resolution.py — post-extraction, language-specific cross-file call resolution passes registered through sprawl/resolver_registry.py, upgrading same-file AMBIGUOUS calls to cross-file EXTRACTED/INFERRED edges where the target can be resolved deterministically.

## State: none persisted between invocations

There is no long-running process or in-memory cache across CLI calls; every invocation re-reads sprawl-out/graph.json (or the source tree) from disk. sprawl-out/manifest.json and sprawl-out/cache/ are the only cross-run state, both keyed by content hash.

## Known edge cases

AGENT NOTE: a rebuild that produces fewer nodes than the graph it's replacing is refused unless --force (or SPRAWL_FORCE=1) is passed — this guards against a bad rebuild (e.g. run from the wrong directory) silently deleting history. sprawl/export.py's backup_if_protected snapshots graph.json/GRAPH_REPORT.md/.sprawl_analysis.json/manifest.json/.sprawl_semantic_marker/cost.json to a dated subfolder before every overwrite regardless.

AGENT NOTE: node IDs built before a legacy scheme (pre path-qualified IDs) trigger a stderr warning on load (sprawl/serve.py's _load_graph checks graph_has_legacy_ids) rather than failing — old graphs still load, but sprawl extract --force is recommended to pick up path-qualified IDs.

AGENT NOTE: publish-readiness audit A19 — build_merge/merge_raw_extraction's "re-extracted files replace their prior tier" rule (needed so a changed file's stale nodes/edges don't accumulate) used to silently drop sprawl excavate/sprawl distill's fields (why, scars, gotchas, deprecated, generated_by, summary_version, source_confidence, excavated_at_commit, churn_score, scar_count, summary) the instant a file's node got re-extracted for ANY reason: a real edit, `--force`, or simply a missing manifest.json forcing "everything is new". A later `sprawl excavate --no-llm` pass would then only backfill what it can compute without an LLM, which looked exactly like "excavation ran but the narrative disappeared" — the incident recorded in commit 3b62713 (excavated narratives lost; fastapi's clone needed a full rebuild). Both merge functions now call `_carry_forward_excavated_fields` before dropping a replaced node, transplanting those fields onto the same-id node in the fresh extraction (file-level node ids are a deterministic function of the file's relative path, per `extract._file_node_id`, not of its content, so the id still matches after an edit). A genuinely deleted file (pruned via prune_sources) is excluded from this — there is no new node to carry onto, and there shouldn't be one. A structurally drifted file's now-possibly-stale narrative is `sprawl drift`'s job to flag, not this merge step's to judge.

## Update Triggers

Update this file when a language extractor is added/removed, when the extraction schema changes (requires a matching sprawl/validate.py update), when a new pipeline stage is inserted, or when the incremental/caching strategy changes.

## Related Docs

- docs/architecture/data-flow.md — this pipeline in the context of the full build/read/excavation flow
- docs/architecture/folder-structure.md — where sprawl/extractors/ and sprawl/exporters/ sit relative to this pipeline
- docs/modules/query-ask.md — how the graph this pipeline produces gets queried
