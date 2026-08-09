# Deployment

> Scope: How sprawl ships (PyPI package) and how its one network-facing service (the MCP HTTP transport) is deployed. Rendering context: N/A Project tier: 3 Last updated: 2026-08-10

## Overview

sprawl has two distinct "deployment" surfaces: publishing the CLI/library itself to PyPI, and optionally running sprawl serve --transport http as a shared network service (via Docker). There is no dev/staging/prod environment promotion path in the SaaS sense — sprawl is either a locally installed CLI or a self-hosted service the operator runs themselves; there is no sprawl-operated hosted environment.

## Package publishing (.github/workflows/publish.yml)

Fires on a published GitHub Release (or workflow_dispatch as a manual re-run escape hatch). Builds sdist + wheel with uv build, guards that pyproject.toml's version matches the release tag (refusing to publish on mismatch), runs a twine check, then publishes to PyPI via trusted publishing (OIDC — no stored API token or password). Requires a one-time PyPI-side "Add a GitHub publisher" configuration (owner/repo/workflow name/environment name pypi) done outside this repo.

## CI (.github/workflows/ci.yml)

Three jobs on every push/PR to main (and versioned v1-v8 branches): skillgen-check (validates sprawl/skills/ and sprawl/always_on/ are up to date with tools/skillgen/fragments/ — see docs/modules/platform-install.md), test (matrix across Python 3.10 and 3.12, uv sync --all-extras --frozen then pytest tests/ -q --tb=short, plus an end-to-end sprawl --help / sprawl install smoke check), and security-scan (bandit + pip-audit, currently continue-on-error while a pre-existing-findings cleanup is pending). --frozen is used throughout so CI never rewrites the committed uv.lock.

## Release-graph asset (.github/workflows/release-graph.yml)

On every published release, builds a self-graph of sprawl's own sprawl/ source (AST-only — .md/.txt files are temporarily ignored so no LLM/API key is needed in CI), runs cluster-only --no-label, generates graph.html, and attaches a sprawl-self-graph.tar.gz (graph.json + graph.html + GRAPH_REPORT.md) to the GitHub release — a demo artifact, not something the package depends on at install/runtime.

## The MCP HTTP service (Dockerfile)

Builds from source (python:3.12-slim base) with the [mcp] extra (pulls mcp + starlette + uvicorn — required for the Streamable HTTP transport). Runs as a non-root user (uid 10001) since the service is network-exposed. sprawl-out/ (specifically graph.json) is mounted at runtime via -v, never baked into the image — the image is generic; the graph is the operator's data. Entry point is python -m sprawl.serve, defaulting to --transport http --host 0.0.0.0 --port 8080; the documented run command sets --api-key explicitly (docs/api/mcp-tools.md covers the auth gate this protects).

## Build-time vs. runtime config

Build-time: the [mcp] extra selection (Docker image only needs it for the HTTP transport; a plain pip/uv install of sprawl does not). Runtime: every environment variable in docs/infra/environment.md, plus the graph.json volume mount for the Docker path — nothing LLM/GitHub/credential-related is ever baked into the built package or image.

## Infrastructure dependencies

None required for core functionality (no CDN, no managed database, no queue/worker infrastructure, no edge functions). Optional dependencies an operator may add: a running Neo4j or FalkorDB instance (export --push targets, docs/api/external-services.md), an LLM provider API or local Ollama server, a GitHub token for PR enrichment.

## Update Triggers

Update this file when a CI job is added/removed/changed, when the publish mechanism changes (e.g. moving off OIDC trusted publishing), when the Dockerfile's base image, entrypoint, or extras dependency changes, or when a new deployable surface is added beyond the package and the MCP HTTP service.

## Related Docs

- docs/infra/testing.md — what CI's test job actually runs
- docs/infra/environment.md — the environment variables the Docker/HTTP path reads at runtime
- docs/api/mcp-tools.md — the service the Dockerfile deploys
