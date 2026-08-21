# Testing

> Scope: Test strategy, structure, and how to run the suite locally. Rendering context: N/A Project tier: 3 Last updated: 2026-08-10

## Overview

sprawl's test suite is pure unit/integration tests over the library — no network calls, no filesystem side effects outside pytest's tmp_path, and (per tests/conftest.py's autouse _sandbox_home fixture) no reliance on the developer's real home directory or credentials. As of this generation the suite is roughly 188 test files under tests/ (one per sprawl/<module>.py by convention, not framework-enforced) plus fixtures.

## Test strategy

- Unit tests, one file per module: tests/test_<module>.py exercises sprawl/<module>.py's public functions directly (e.g. tests/test_drift.py against sprawl/drift.py, tests/test_ask.py against sprawl/ask.py).
- Language-extraction fixtures: tests/fixtures/ holds real sample source files in every supported language/format (C++, C#, Pascal, Rust crates, XAML, Swift cross-file references, etc.) that extraction tests parse and assert against, rather than testing extractors with synthetic strings alone.
- Property-based tests: a small number of modules (tests/test_detect.py, tests/test_id_normalization_contract.py) use Hypothesis for property-based testing of file-classification and ID-normalization invariants, alongside the example-based tests everywhere else.
- Benchmarks (not part of the pytest suite): tests/bench_extract.py and tests/bench_query_scoring.py are standalone performance-measurement scripts, run manually, not collected by pytest.

## Test directories and scope

- tests/ (root) — the ~188 module-mirroring test files plus tests/conftest.py's shared fixtures.
- tests/fixtures/ — sample source files (68 files across many language subfolders) used as extraction inputs by the language/extractor tests; not itself tests.
- tests/Domain/, tests/Infrastructure/ — a small C#-style fixture layout (one file each) used by a specific cross-file-resolution test scenario, not a parallel test-suite structure.

## Test frameworks

pytest (>=9.0.3) is the runner; pytest-cov is available for coverage. Hypothesis is used selectively for property-based tests (see above). tool.pytest.ini_options in pyproject.toml sets testpaths = ["tests"] and excludes several non-test directories (sprawl-benchmark, worked, scripts, build, dist, etc.) from collection via norecursedirs.

## How to run tests locally

uv run pytest tests/ -q --tb=short is the standard local/CI invocation (CI additionally matrices across Python 3.10 and 3.12, and runs uv sync --all-extras --frozen first). A single module's tests: uv run pytest tests/test_<module>.py -q. The end-to-end smoke check CI also runs after the suite: sprawl --help and sprawl install, confirming the packaged CLI actually starts.

## CI enforcement

.github/workflows/ci.yml's test job runs the full suite on every push/PR to main and the versioned v1-v8 branches. A separate skillgen-check job (not pytest-based) validates the generated sprawl/skills/ and sprawl/always_on/ artifacts are in sync with their tools/skillgen/fragments/ sources — effectively a second, generator-specific test layer alongside pytest. A security-scan job runs bandit and pip-audit (currently non-blocking, continue-on-error, pending a cleanup pass on pre-existing findings).

AGENT NOTE: as of this generation the suite baseline is roughly 4953 passed, 4 skipped, 2 pre-existing (known, not newly introduced) failures — the two FalkorDB cases in tests/test_falkordb_integration.py that need a local Redis carrying the graph module — a contributor touching test-adjacent code should compare against this baseline rather than assuming 100% green is the expected steady state. The live-GitHub caching case (tests/test_github_enrichment.py::test_live_a_second_pass_over_the_same_node_makes_no_requests) that used to fail here was a real bug, not an environment gap: sprawl/github_enrich.py's GitHubClient.get() only treated 404/410 as durable, cacheable answers, so a 422 from `/commits/{sha}/pulls` (GitHub's response for a locally-committed sha not yet pushed to the remote) was re-requested on every run instead of being cached. Fixed by adding 422 to the durable-absence status set (_DURABLE_ABSENCE_STATUSES) alongside 404/410; the test is skipped only when no GitHub remote/credentials are available, same as the other `@live` cases.

## Update Triggers

Update this file when the test-running command changes, when a new test category (e.g. an e2e suite) is added, when the pytest configuration (testpaths, norecursedirs, markers) changes, or when the known-baseline pass/skip/fail counts shift meaningfully.

## Related Docs

- docs/infra/deployment.md — where the test job fits in CI overall
- docs/modules/platform-install.md — the skillgen-check drift guards that run alongside pytest in CI
