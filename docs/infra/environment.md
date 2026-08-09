# Environment Variables

> Scope: Every environment variable sprawl reads, grouped by purpose. Rendering context: N/A (CLI/library process env) Project tier: 3 Last updated: 2026-08-10

## Overview

sprawl is a local CLI/library plus an optional self-hosted MCP HTTP service — there is no client/server split, so nothing here is ever "exposed to the client" in the NEXT_PUBLIC_ sense. Every variable below is read server-side (i.e. wherever the sprawl process runs) via sprawl/llm.py, sprawl/github_enrich.py, sprawl/serve.py, or the module named per row. None are required for the offline core (sprawl extract --code-only, sprawl query, sprawl affected) — everything here is opt-in enrichment, tuning, or credentials for a specific LLM backend.

## LLM backend credentials (sprawl/llm.py)

- ANTHROPIC_API_KEY — required for --backend claude. ANTHROPIC_BASE_URL/ANTHROPIC_MODEL optionally redirect to an Anthropic-compatible gateway or override the model.
- MOONSHOT_API_KEY — required for --backend kimi. KIMI_BASE_URL optionally overrides the endpoint.
- GEMINI_API_KEY or GOOGLE_API_KEY — required for --backend gemini (also read by sprawl/google_workspace.py-adjacent tooling in some flows). GEMINI_BASE_URL optionally overrides the endpoint.
- DEEPSEEK_API_KEY — required for --backend deepseek. DEEPSEEK_BASE_URL optionally overrides the endpoint.
- OPENAI_BASE_URL / OPENAI_MODEL — required together for --backend openai when pointing at a self-hosted OpenAI-compatible server (llama.cpp, vLLM, LM Studio); OpenAI's own hosted API is reached via the same backend name.
- AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_DEPLOYMENT, AZURE_OPENAI_API_VERSION, SPRAWL_AZURE_MODEL — required together for --backend azure.
- AWS_ACCESS_KEY_ID, AWS_PROFILE, AWS_REGION, AWS_DEFAULT_REGION — standard AWS credential resolution for --backend bedrock (via boto3); optional individually depending on which AWS credential source is already configured on the machine.
- OLLAMA_HOST / OLLAMA_BASE_URL, OLLAMA_MODEL, OLLAMA_API_KEY — for --backend ollama (a local server; OLLAMA_API_KEY is rarely needed since Ollama itself doesn't require one by default). SPRAWL_OLLAMA_KEEP_ALIVE, SPRAWL_OLLAMA_NUM_CTX, SPRAWL_OLLAMA_PARALLEL, SPRAWL_OLLAMA_VISION tune the local server's behavior.
- SPRAWL_CLAUDE_CLI_MODEL, SPRAWL_CLAUDE_CLI_PARALLEL — tune the claude-cli distiller backend (shells out to an installed claude CLI instead of calling the API directly; no key needed if that CLI is already authenticated).
- SPRAWL_ALLOW_LOCAL_PROVIDERS — must be set to allow ollama/local-server backends at all; a safety rail against an unintended local-endpoint redirect.
- SPRAWL_LLM_TEMPERATURE, SPRAWL_MAX_OUTPUT_TOKENS, SPRAWL_MAX_RETRIES, SPRAWL_API_TIMEOUT, SPRAWL_DISABLE_THINKING — cross-backend request tuning.
- SPRAWL_TRIAGE_BACKEND, SPRAWL_TRIAGE_MODEL — override the backend/model specifically for the PR-triage LLM calls (sprawl/prs.py), independent of the extraction/ask backend choice.

## GitHub integration (sprawl/github_enrich.py, sprawl/prs.py)

- GITHUB_TOKEN (checked first), GH_TOKEN (fallback, matches gh's own convention) — auth for --github excavation enrichment and the list_prs/get_pr_impact/triage_prs MCP tools / sprawl prs.
- SPRAWL_GITHUB_CACHE_TTL — how long fetched PR/issue data is cached locally before a re-fetch.

## Google Workspace (sprawl/google_workspace.py)

- SPRAWL_GOOGLE_WORKSPACE — enables .gdoc/.gsheet/.gslides shortcut export via the separately-installed gws CLI (equivalent to passing --google-workspace to sprawl extract).
- SPRAWL_GOOGLE_WORKSPACE_TIMEOUT — bounds the gws subprocess call.

## Graph-database push (sprawl/exporters/graphdb.py)

- FALKORDB_PASSWORD — credential for sprawl export falkordb --push. Neo4j's equivalent is passed on the CLI (--password) rather than via env var.

## Core behavior toggles (sprawl/*, mostly SPRAWL_-prefixed)

- SPRAWL_OUT — overrides the output directory name/location (sprawl/paths.py's single source of truth; default sprawl-out).
- SPRAWL_FORCE — bypasses the "rebuild produced fewer nodes than before" guard (equivalent to --force).
- SPRAWL_DRIFT — forces the intent-drift pass on/off during a hook-driven rebuild (equivalent to --drift/--no-drift).
- SPRAWL_HOOK_STRICT, SPRAWL_HOOK_STRICT_TTL — whether a hook-triggered rebuild failure blocks the git operation, and for how long the strict window applies.
- SPRAWL_NO_INCREMENTAL_CACHE — forces a full re-scan, skipping the manifest-based incremental gate.
- SPRAWL_NO_BACKUP — skips backup_if_protected's pre-overwrite snapshot (not recommended outside CI/throwaway runs).
- SPRAWL_MAX_WORKERS — AST-extraction subprocess concurrency (default: CPU count).
- SPRAWL_MAX_CONTEXTS, SPRAWL_MAX_GRAPH_BYTES, SPRAWL_VIZ_NODE_LIMIT — size/budget caps for context assembly, the graph-file size cap (sprawl/security.py's check_graph_file_size_cap), and viewer node counts.
- SPRAWL_REBUILD_LOG, SPRAWL_REBUILD_MEMORY_LIMIT_MB, SPRAWL_REBUILD_TIMEOUT — resource limits and logging for watch/hook-triggered rebuilds (sprawl/watch.py's _apply_resource_limits).
- SPRAWL_CAPTURE, SPRAWL_CAPTURE_GIT_NOTES — enable commit-hook-driven session capture and its git-notes mirror (sprawl/capture.py).
- SPRAWL_QUERY_LOG, SPRAWL_QUERY_LOG_ENABLE, SPRAWL_QUERY_LOG_DISABLE, SPRAWL_QUERY_LOG_RESPONSES — control the fail-silent query-interaction log (sprawl/querylog.py).
- SPRAWL_REPO_ROOT — the root sprawl ask resolves node source_file paths against, when it differs from the working directory.
- SPRAWL_CHANGED — used by CI/tooling to pass an explicit changed-file list rather than relying on git diff detection.
- SPRAWL_WHISPER_MODEL, SPRAWL_WHISPER_PROMPT — configure faster-whisper transcription (sprawl/transcribe.py).
- SPRAWL_DEBUG, SPRAWL_NO_TIPS — verbose logging and CLI-tip suppression.
- SPRAWL_API_KEY — the bearer key gating the MCP HTTP transport (docs/api/mcp-tools.md); equivalent to --api-key.

## Editor/platform integration

- CLAUDE_CONFIG_DIR, CLAUDE_PROJECT_DIR — read by the Claude Code install path (sprawl/install.py) to locate the right hook/skill destination.
- LOCALAPPDATA — Windows-specific config-directory resolution for platforms that store config under AppData.
- NO_COLOR — standard convention; disables ANSI color in CLI output.

## Update Triggers

Update this file when an environment variable is added, renamed, removed, or its exposure/requirement changes.

## Related Docs

- docs/api/external-services.md — the services these credentials authenticate against, with fallback behavior when a key is missing
- docs/infra/deployment.md — which of these matter for the Docker/CI deployment path specifically
