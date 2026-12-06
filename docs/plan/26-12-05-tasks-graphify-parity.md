> Source audit: [26-12-05-audit-graphify-parity](./26-12-05-audit-graphify-parity.md)
> Updated: 26-12-05 · 0/96 done

> - **Do not push** this file or the audit to the public repo until the security items are fixed.
> - Decisions D1-D12 are taken as the audit recommends, unless the owner says otherwise.
> - **Extraction engine:** apart from A7, fix no extraction code by hand before the sync (first A8 item). That includes A15 and A16, which land on top of it. It also keeps the sync a clean fast-forward.
> - Every fix lands with a regression test, plus the doc updates the repo's maintenance rules require.
> - `[owner]` = only the owner can do it. `[live]` = needs a live external check.

## P0

- [ ] **(A1, P0)** Interim fix: on any change, re-extract all code files in the hook, watch and incremental `extract` paths, so cross-file calls and imports are never lost.
- [ ] **(A1, P0)** Proper fix: re-resolve changed files with full-repo context, including same-stem files; add an "incremental result equals full rebuild" test.
- [ ] **(A2, P0)** Restore edge direction on every graph load, and write true endpoints from the merge driver, `global add` and all exports (port upstream 5eeb0379).
- [ ] **(A2, P0)** Keep hyperedges and build metadata through the merge driver, stop it resurrecting deleted nodes, and reference-count shared external nodes in the global graph.
- [ ] **(A3, P0)** Make MCP `query_graph` (and CLI `query` on directed builds) see callers as well as callees, with each edge's true direction shown.
- [ ] **(A4, P0)** Print real direction in the facts `ask` sends to the model, and make "who calls X" walk callers.
- [ ] **(A5, P0)** Make `uninstall --purge` refuse the project root, any ancestor, home or a filesystem root, require a sprawl marker inside the target, and report errors.
- [ ] **(A6, P0)** OpenCode and Kilo install: accept comments and trailing commas, refuse rather than overwrite what cannot be parsed, and back up before writing.
- [ ] **(A7, P0)** Make the Python tree walk iterative and contain any single-file extractor failure, so one file cannot empty the graph.
- [ ] **(A8, P0)** Sync the extraction engine from upstream (extractors, resolvers, ids, cache, detect) with a scripted rename; map upstream's package name to `sprawl-graph` first and keep sprawl's intent carry-forward.
- [ ] **(A8, P0)** Take what the sync requires: Python 3.11+ floor (D5), new dependencies, `.yaml` treated as code (D11), a version bump to clear the cache, and a NOTICE/changelog credit.
- [ ] **(A8, P0)** Verify the sync: full suite, upstream's extraction tests (read before running), node and edge counts before and after, new relation types added to `affected`.
- [ ] **(A8, P0)** Confirm `list.append()`, `dict.get()`, external-import and shadowed-name cases no longer create certain edges.
- [ ] **(A9, P0)** Replace every bare `sprawl` package install, upgrade and uninstall instruction with `sprawl-graph` (code, skill fragment, README, worked examples, translations) and add a test that fails on the bare name.
- [ ] **(A9, P0)** `[live]` Check who owns `sprawl` and `sprawl-graph` on PyPI.
- [ ] **(A10, P0)** Delete the inherited benchmark file, README table and "71.5x" claim, including translated copies (D2).

## P1

- [ ] **(A11, P1)** Stop the skill pasting the scan path into shell or Python code; pass it through a root file written once, then regenerate skills.
- [ ] **(A12, P1)** Never run an interpreter path taken from the repo's own `sprawl-out/`; keep it in user scope or verify it is a real Python outside the repo.
- [ ] **(A13, P1)** Require the saved scan root to stay inside the repo, and refuse writes through symlinks that leave the project or the chosen output folder.
- [ ] **(A14, P1)** Use safe temporary files and refuse symlinked destinations in skill install and `sprawl add`.
- [ ] **(A15, P1)** Run the secret redactor on all extracted text and on all history text before it is sent to a model.
- [ ] **(A16, P1)** Stop Fortran preprocessing inlining host files, and keep bash `source` and git-metadata probes inside the scan root (refuse UNC paths); confirm on Linux.
- [ ] **(A17, P1)** Neutralise all chat-control tokens and the history fence, and escape the source-path attribute.
- [ ] **(A18, P1)** Raise the anyio, pillow, pypdf and urllib3 floors and refresh the lockfile.
- [ ] **(A18, P1)** Make the CI dependency and code security audits able to fail the build.
- [ ] **(A19, P1)** Keep the last good records for any file that fails to extract, and do not mark it done.
- [ ] **(A20, P1)** Match git's ignore behaviour: negations, tracked files, global gitignore, UTF-16 and macOS filename forms.
- [ ] **(A20, P1)** Skip `build`/`out`/`target`/`dist` only when they are really build output, and stop treating token-named design and doc files as secrets.
- [ ] **(A20, P1)** Remove newly ignored files from the graph on `update`.
- [ ] **(A21, P1)** Add post-merge and post-rewrite hooks, handle non-ASCII filenames, and make a busy rebuild really queue the changes.
- [ ] **(A21, P1)** Fix the lock and queue races, contain `core.hooksPath`, and stop the appended script cutting off later hooks.
- [ ] **(A22, P1)** Keep both directions of mutual relations and containment edges in the default build.
- [ ] **(A23, P1)** Confirm symbols differing only by case, underscores or overload stay separate after the sync.
- [ ] **(A23, P1)** Add a one-time old-to-new node id map so mined history survives the id changes (D7).
- [ ] **(A24, P1)** After the sync, test React component use, wrapped functions, stores, Svelte and Vue templates; fix what is still missing.
- [ ] **(A25, P1)** After the sync, re-run the failed Python, Go, Java, Rust, C#, PHP and TS cases and the phantom-import cases; fix what is still missing.
- [ ] **(A26, P1)** After the sync, verify SQL trigger target, CTE names, write edges and materialized views; fix what is still missing.
- [ ] **(A27, P1)** Stop fuzzy dedup merging opposite meanings, and keep all edges when the semantic cache replays.
- [ ] **(A28, P1)** Speed up the per-commit path: ignore matching, Leiden import cost, path handling and label disambiguation; confirm community output stays stable.
- [ ] **(A29, P1)** Use one exact-then-ambiguous symbol resolver for `get_node` and `path`; refuse and list candidates.
- [ ] **(A29, P1)** Accept `--flag=value`, reject unknown flags, and fix the smaller `affected`, `path` and `god_nodes` input handling.
- [ ] **(A30, P1)** Make `affected` follow all dependency relations and file-level members, normalise paths, and exit non-zero on no match.
- [ ] **(A31, P1)** Reserve output budget for edges, report what was cut, and fall back when a guessed filter empties the result.
- [ ] **(A32, P1)** Fix the crash on thinking-first Claude replies, then update default models and omit unsupported parameters.
- [ ] **(A32, P1)** Require explicit opt-in for Bedrock (D9) and correct the documented backend detection order.
- [ ] **(A32, P1)** Fix the Ollama context size, DeepSeek output cap, null token counts and cost estimate; `[live]` check model ids against providers.
- [ ] **(A33, P1)** Report failing and waiting CI correctly, run `gh`/`git` in the selected project with closed stdin, and keep full branch names.
- [ ] **(A34, P1)** Installers remove only sprawl's own hooks and text, back up edited skills, and `uninstall` survives a hooks file with no hooks.
- [ ] **(A34, P1)** Stop `export module-docs` overwriting hand-written files, and stop `claude install` creating a CLAUDE.md that hides an existing AGENTS.md.
- [ ] **(A35, P1)** Move `python-igraph` (GPL) to an optional extra (D3).
- [ ] **(A36, P1)** Remove Graphify's logo and branded demos, add a modification notice to NOTICE, link the real upstream and drop the book promotion (D8).
- [ ] **(A36, P1)** `[owner]` Get the trademark and notice wording reviewed if wanted.
- [ ] **(A37, P1)** Take `docs/plan/` out of the public repo and ignore it, keeping the local copies (D4).
- [ ] **(A37, P1)** Scrub the private project name and home-folder paths from code, tests and fixtures.
- [ ] **(A37, P1)** `[owner]` Decide whether to rewrite git history: only if those files hold someone else's confidential material.
- [ ] **(A38, P1)** Correct the README's query-logging claim (logging stays off by default, D12) and the `/dev/null` behaviour.
- [ ] **(A38, P1)** Fix the biography's churn wording and connection counts, and module-docs claiming history it does not have.
- [ ] **(A38, P1)** Regenerate the self-demo biography with the right title and links.
- [ ] **(A39, P1)** Keep mined history through `extract --force`.
- [ ] **(A39, P1)** Make the three skipped skill guards run, and fail in CI when they cannot.
- [ ] **(A39, P1)** Rewrite SECURITY.md with the supported version and a working reporting route.
- [ ] **(A39, P1)** `[owner]` Turn on GitHub private vulnerability reporting.

## P2

- [ ] **(A40, P2)** Tighten URL validation and route `sprawl add` by real hostname, not substring.
- [ ] **(A41, P2)** Escape embedded data and metadata in HTML, Obsidian and Workspace outputs; show direction in wiki and Obsidian neighbour lists; handle null labels and bad weights.
- [ ] **(A42, P2)** Quote installer commands and fix project/global scope, uninstall leftovers, BOM and line-ending handling.
- [ ] **(A43, P2)** Restrict `project_path` on shared servers, allow IPv6 loopback, test the mcp 2.x path and survive a malformed overlay entry.
- [ ] **(A44, P2)** Harden publishing: tags only, separate build and publish, pinned actions, least permissions, tests required, placeholder removed.
- [ ] **(A44, P2)** `[owner]` Require reviewers on the `pypi` environment before the first publish (D10).
- [ ] **(A45, P2)** Make community assignment independent of the Python hash seed.
- [ ] **(A46, P2)** Graph and scan edge cases: dangling edges after delete, named-pipe hang, nested worktree double-indexing, malformed input crashes, `merge-graphs` communities and hyperedges, accent-stripping id collisions.
- [ ] **(A46, P2)** Cache, backup and watch edge cases: stale Markdown and grammar-upgrade cache, unbounded daily backups, graph.json size, `watch` missing .md changes, moves and ignore-rule edits.
- [ ] **(A47, P2)** Fix reversed edges in the skill's no-CLI fallback and the invented corpus size in `sprawl benchmark`.
- [ ] **(A48, P2)** Give sprawl its own version (D6: 0.1.0 if never published, else 1.0.0) and changelog, stating it forked from Graphify 0.9.32.
- [ ] **(A48, P2)** Fix package links, branch name, language counts, tracked ignored paths and stale translations.
- [ ] **(A48, P2)** `[owner]` Point the `upstream` git remote at Graphify-Labs/graphify.
- [ ] **(A49, P2)** Skip graph-database tests unless the right server is present, run tests in parallel, and widen the CI Python and OS matrix.

## Suggested enhancements

- [ ] "Incremental equals full rebuild" test as the standing guard for A1, A19 and A20, using upstream's incremental tests as a spec.
- [ ] MCP `affected` tool and `seeds` on `query_graph`.
- [ ] Direction-aware answers everywhere: "who calls X" in `ask`, path confidence equal to the weakest hop, direction-respecting paths by default.
- [ ] One symbol resolver for explain, path, affected and MCP, with `file::Symbol`, dotted names, node ids and distinct exit codes.
- [ ] Rank source above tests and docs in answers.
- [ ] Markdown section text in answers and an import-cycles command (after A22).
- [ ] Skip extraction on the hook path when no inputs changed (after A1).
- [ ] Refuse a dedup-driven graph shrink unless accepted, and report merged ids.
- [ ] Warn when most of a corpus has no extractor.
- [ ] Record `schema_version` and producing version in graph.json.
- [ ] Compact graph.json and clean up old daily backups.
- [ ] Per-project language overrides and Markdown code-span to symbol links (arrive with the sync).
- [ ] JSX render edges and interface-to-implementation dispatch (arrive with the sync).
- [ ] History-intent upgrades: intent survives forced rebuilds and id changes, `drift` anchors records without a model, offline `why`/`ask` answers marked as source-derived.
- [ ] Claude prompt caching to cut excavation cost, and an explicit "no backend" switch.
- [ ] Refresh stale skills after an upgrade, backing up user-edited ones.
- [ ] Release hygiene: RELEASING.md, tags, changelog section, publish gated on tests, CI matrix, CONTRIBUTING.md with invariants.
- [ ] Dependency upgrades and mcp 2.x exercised in CI (overlaps A18 and A43).
- [ ] A small, rerunnable benchmark of sprawl's own history-intent claim.
- [ ] Extra assistant platforms (MiniMax Code, Pi guard extension, Gemini extension manifest), only if users ask.
