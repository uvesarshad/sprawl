# External Services

> Scope: Every third-party API, SDK, or external CLI sprawl integrates with, and what happens when each is unavailable. Rendering context: N/A Project tier: 3 Last updated: 2026-08-10

## Overview

sprawl's core AST extraction, graph build, clustering, and traversal work fully offline (sprawl extract --code-only, sprawl query, sprawl affected). Everything in this file is opt-in enrichment: LLM-backed semantic extraction/synthesis, GitHub PR/issue data, Google Workspace document export, and optional graph-database push targets. All are owned by sprawl/llm.py, sprawl/github_enrich.py, sprawl/google_workspace.py, and sprawl/exporters/graphdb.py respectively.

## LLM backends (sprawl/llm.py)

sprawl/llm.py's BACKENDS registry defines one entry per backend; sprawl/llm.py's detect_backend() auto-picks the first backend in (gemini, kimi, claude, openai, deepseek) with a matching API key set, unless --backend is passed explicitly. Every extract/ask/label/excavate/drift/biography command that touches an LLM goes through this module.

- claude — Anthropic's API. Credential: ANTHROPIC_API_KEY. ANTHROPIC_BASE_URL/ANTHROPIC_MODEL redirect to an Anthropic-compatible gateway (LiteLLM, etc.) or override the default model.
- kimi — Moonshot's Kimi models via an OpenAI-compatible endpoint. Credential: MOONSHOT_API_KEY. KIMI_BASE_URL overrides the endpoint.
- gemini — Google's Gemini via its OpenAI-compatible endpoint. Credential: GEMINI_API_KEY or GOOGLE_API_KEY. GEMINI_BASE_URL overrides the endpoint.
- openai — OpenAI's API, or any OpenAI-compatible self-hosted server (llama.cpp, vLLM, LM Studio) via OPENAI_BASE_URL + OPENAI_MODEL.
- deepseek — DeepSeek's API via an OpenAI-compatible endpoint; DEEPSEEK_BASE_URL overrides.
- azure — Azure OpenAI. Configured via AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_DEPLOYMENT, AZURE_OPENAI_API_VERSION, SPRAWL_AZURE_MODEL.
- bedrock — AWS Bedrock. Uses standard AWS credential resolution (AWS_ACCESS_KEY_ID, AWS_PROFILE, AWS_REGION/AWS_DEFAULT_REGION) via boto3, not an API-key env var; requires the boto3 extra.
- ollama — a local Ollama server, no API key. OLLAMA_HOST/OLLAMA_BASE_URL point at a non-default host; OLLAMA_MODEL overrides the model; SPRAWL_OLLAMA_* tune context length/keep-alive/parallelism/vision support. Zero cost (BACKENDS["ollama"]["pricing"] is 0/0).
- claude-cli / codex-cli — shell out to an already-installed claude or codex CLI on the machine instead of calling an API directly, so no key is needed if the developer is already authenticated with that CLI. SPRAWL_CLAUDE_CLI_MODEL/SPRAWL_CLAUDE_CLI_PARALLEL tune this path; --backend claude-cli forces single-flight concurrency by default since most CLI wrappers don't support concurrent invocations safely.

AGENT NOTE: SPRAWL_ALLOW_LOCAL_PROVIDERS gates whether ollama/local-server backends are usable at all in a given install (a safety rail so a misconfigured OPENAI_BASE_URL can't silently redirect production extraction to an unintended local endpoint). Fallback behavior: with no backend configured and no --no-llm, LLM-dependent commands (doc/paper/image extraction, sprawl label, sprawl ask --synthesize) fail fast with an actionable error rather than silently degrading; AST-only extraction, sprawl query/affected, and sprawl excavate --no-llm never require a backend at all.

## GitHub (sprawl/github_enrich.py, sprawl/prs.py)

Enriches excavated nodes with commit -> PR -> review-thread -> issue data (sprawl excavate --github) and powers the list_prs/get_pr_impact/triage_prs MCP tools plus sprawl prs. Auth: GITHUB_TOKEN first, then GH_TOKEN (mirrors what gh itself honours), read from the environment — no OAuth flow, no stored session. SPRAWL_GITHUB_CACHE_TTL controls how long fetched PR/issue data is cached locally. Fallback: without a token, GitHub-enrichment commands report the missing-auth condition and skip that enrichment rather than failing the whole excavation/extraction run.

## Google Workspace shortcuts (sprawl/google_workspace.py)

Google Drive for desktop stores native Docs/Sheets/Slides as small .gdoc/.gsheet/.gslides pointer files, not the actual content. When SPRAWL_GOOGLE_WORKSPACE is enabled (or --google-workspace passed to sprawl extract), sprawl shells out to the separately-installed gws CLI to export each shortcut to a Markdown sidecar before extraction, so the real document content is indexed rather than the pointer JSON. SPRAWL_GOOGLE_WORKSPACE_TIMEOUT bounds that subprocess call. Fallback: if gws is not installed or a shortcut fails to convert, extraction proceeds without that file's content — no crash.

## Graph-database push targets (sprawl/exporters/graphdb.py)

sprawl export neo4j --push and sprawl export falkordb --push write the graph directly into a running Neo4j or FalkorDB instance instead of producing a local cypher.txt file. Credentials are passed on the CLI (--password) or via FALKORDB_PASSWORD for FalkorDB; there is no stored default. These are pure export targets with no read path back into sprawl — losing connectivity mid-push simply fails that one export command.

## Local ML dependency (not a network service)

sprawl/transcribe.py uses faster-whisper for video/audio transcription (sprawl add on a video URL). The model runs locally after its weights are downloaded once; SPRAWL_WHISPER_MODEL selects the model size and SPRAWL_WHISPER_PROMPT/build_whisper_prompt seed it with a domain hint derived from the graph's god nodes. No per-call network dependency once the model is cached.

## Update Triggers

Update this file when a backend is added to sprawl/llm.py's BACKENDS registry, when a new external CLI/API integration is added, or when an existing integration's credential env var or fallback behavior changes.

## Related Docs

- docs/infra/environment.md — the full environment-variable reference, including every credential named above
- docs/modules/intent-mining.md — how the GitHub enrichment and LLM distillation passes fit into excavation
- docs/modules/query-ask.md — where the LLM synthesis path is used in sprawl ask
