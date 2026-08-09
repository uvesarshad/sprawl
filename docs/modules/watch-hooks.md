# Watch & Git Hooks

> Scope: Keeping graph.json current automatically — the file-watcher and the git post-commit/post-checkout hook integration. Rendering context: N/A (long-running local process / git hook script) Project tier: 3 Last updated: 2026-08-10

## Overview

sprawl offers two ways to keep sprawl-out/graph.json in sync with a changing codebase without a manual sprawl extract: a foreground file watcher (sprawl watch) and git hooks that rebuild on commit/checkout (sprawl hook install). Both funnel into the same incremental rebuild path so the graph stays current for whichever agent or MCP client is reading it.

## Entry points

- sprawl watch <path> — foreground process, debounced (default 3s) rebuild-on-change.
- sprawl hook install / uninstall / status — installs/removes/checks post-commit and post-checkout git hooks across all detected platforms.
- sprawl check-update <path> — a cron-safe, one-shot check of the needs_update flag (no rebuild), for notification-only integrations.
- sprawl merge-driver <base> <current> <other> — registered as a git merge driver by hook install, union-merges two graph.json files during a git merge/rebase instead of producing an unresolvable conflict on the generated JSON.

## Key files

- sprawl/watch.py — watch(watch_path, debounce) is the main loop; _rebuild_code(...) does the actual incremental re-extraction, sharing logic with sprawl update. _queue_pending/_drain_pending buffer filesystem-change events across the debounce window. _rebuild_lock(...) prevents overlapping rebuilds (a second change arriving mid-rebuild queues rather than races). _reconcile_existing_graph(...) and the _canonical_graph_for_compare/_canonical_topology_for_compare/_check_shrink family implement the same "don't silently shrink the graph" guard as the CLI's --force check, applied automatically during a watch-triggered rebuild. _apply_resource_limits() caps memory/CPU for the rebuild subprocess (SPRAWL_REBUILD_MEMORY_LIMIT_MB, SPRAWL_REBUILD_TIMEOUT). check_update(watch_path) backs sprawl check-update.
- sprawl/hooks.py — install(path)/uninstall(path)/status(path) manage the actual git hook scripts under .git/hooks/ (via _install_hook/_uninstall_hook, marker-comment based so sprawl's block can be added/removed without disturbing a pre-existing hook script written by something else). _register_merge_driver(...)/_unregister_merge_driver(...) wire up the .gitattributes merge=sprawl-graph entry and .git/config driver definition for the merge-driver command above. _detached_launch(...) runs the rebuild in the background so a commit/checkout isn't blocked waiting on extraction.

## State

sprawl-out/.sprawl_build.json and sprawl-out/.sprawl_root store watch/build configuration (excludes, gitignore-honoring flag) so a hook-triggered rebuild uses the same settings as an explicit sprawl extract invocation. No other process-level state; sprawl watch itself holds pending-change state only in memory for the debounce window.

## Known edge cases / constraints

AGENT NOTE: SPRAWL_HOOK_STRICT (with SPRAWL_HOOK_STRICT_TTL) controls whether a hook-triggered rebuild failure blocks the git operation (strict) or just warns (default) — a strict hook that fails will block commits/checkouts until the underlying extraction problem is fixed.

AGENT NOTE: the same "graph must not shrink without --force" guard from the CLI (docs/modules/graph-pipeline.md) applies to hook/watch-triggered rebuilds via _check_shrink — SPRAWL_FORCE=1 is the env-var escape hatch for automated contexts where passing --force isn't possible.

AGENT AVOID: don't assume sprawl hook install alone keeps the graph current for changes made outside git's normal commit/checkout flow (e.g. an agent editing files without committing) — that's what sprawl watch's foreground debounce loop is for; hooks only fire at commit/checkout boundaries.

## Update Triggers

Update this file when the rebuild-triggering mechanism changes (new hook type, new watch trigger), when the shrink-guard logic changes, or when a new resource-limit environment variable is added.

## Related Docs

- docs/modules/graph-pipeline.md — the incremental rebuild path this module triggers
- docs/infra/environment.md — SPRAWL_HOOK_STRICT, SPRAWL_REBUILD_* and related tuning variables
