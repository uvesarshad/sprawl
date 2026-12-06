# Audit: sprawl vs upstream Graphify (parity, risk and strategy), 26-12-05

Scope: sprawl as it is in the working tree today (including uncommitted WebGL work) against upstream
Graphify branch `v8`, v0.9.126 (2026-12-03). Five read-only sweeps (security, graph integrity,
extraction, how agents consume the graph, strategy/repo health) were merged, deduplicated and
re-graded here. Every P0 was re-reproduced for this audit against sprawl in throwaway folders with a
throwaway HOME. Upstream code was read only, never run.

Labels: **CONFIRMED** = reproduced on sprawl (input, expected, actual). **PRESENT-BY-READING** = the
same defective code path is in sprawl (file:line cited). **UNVERIFIED** = from upstream text only, or
depends on live PyPI/GitHub state that was not checked. Legal points are flags for the owner, not
legal conclusions. Upstream references are commit shas or changelog/issue numbers in the Graphify repo.

---

## Summary

- **Fork date and gap.** sprawl forked at upstream commit `00efd6e` (v0.9.32, 2026-08-01). Since then
  upstream landed **2,091 commits** (1,148 fixes, 94 features, 67 performance, 5 security) and is at
  v0.9.126; sprawl landed 94 commits, almost all on its own features. Upstream's core files are now
  2 to 2.6 times larger than sprawl's (extraction 15.4k vs 5.8k lines, rebuild/watch 4.6k vs 1.9k,
  MCP server 4.4k vs 2.4k).
- **Headline risks today (P0).** The graph silently loses who-calls-what after every commit when hooks
  are installed (A1). Several paths turn call arrows backwards: git merges of the graph, the global
  graph, every graph-database and diagram export (A2), and the `ask` prompt (A4); the MCP `query_graph`
  tool cannot see callers at all (A3). `uninstall --purge` can delete the whole project including
  `.git`, silently (A5); OpenCode install wipes the user's config (A6). One generated file empties the
  whole code graph (A7). Common calls like `items.append()` or `payload.get()` are wired to unrelated
  local methods and labelled certain (A8). Error messages tell users to install a stranger's PyPI
  package (A9), and the published benchmark numbers are upstream's, renamed (A10).
- **How to catch up (the one recommendation).** Split the codebase in two and treat each half
  differently:
  - **Port the extraction engine wholesale.** sprawl has not touched its extraction code since the fork
    except for the rename, so upstream's version can be copied in at file level with a scripted
    rename. A dry-run 3-way merge found it fast-forwards cleanly (one trivial conflict in the
    extractor, one in the graph builder where sprawl's intent carry-forward must be kept). This
    fixes most extraction findings (A7, A8, A16 partly, A23 to A26) in one job, size L.
  - **Re-implement everything else behaviour by behaviour**, using upstream code and tests as the
    reference: rebuild/watch, graph builder, MCP server, CLI, LLM backends, installers. These have
    diverged too far to merge; cherry-picking 2,000 renamed commits is not practical.
  - **Caveats on the port:** (1) the naive rename turns upstream's pip hint `graphifyy` into `sprawly`;
    map it to `sprawl-graph` first. (2) A clean textual merge is not proof of correct behaviour: run
    sprawl's full suite plus upstream's extraction tests, and compare node/edge counts on sprawl's own
    repo before and after. (3) Some node ids change (case-twins, overloads, nested types), so mined
    intent keyed on those ids will not carry over once; plan a one-time id map or re-excavation.
    (4) The AST cache is keyed on the package version, so bump the version or old results replay.
    (5) Upstream now requires Python 3.11.5 and adds dependencies (pyyaml, tree-sitter 0.25); `.yaml`
    files become code instead of documents. (6) New relation types (e.g. `writes_to`, `dispatches_to`)
    must be added to `affected`. (7) Upstream's licence is still Apache-2.0, unchanged since the fork:
    keep NOTICE, add a modification notice, credit upstream commits in the changelog.
  - Do the P0 safety fixes (A2 to A6, A9, A10) before the sync; they are small and outside the
    extraction code. Do not hand-fix extraction bugs first: that would destroy the clean fast-forward,
    the single most valuable asset here (A7 is the one exception worth fixing early).
- **Where sprawl is genuinely ahead:** git-history intent (excavate, why, drift, scars), biographies,
  cited `ask` answers, module docs, capture, and a self-contained node-level WebGL map. These are the
  product's story; several have accuracy bugs of their own (A4, A38, A39) that should be fixed before
  they are marketed.

---

## The matrix

### ADOPT from upstream

| Area / item | Verdict | Why | Effort | Findings |
|---|---|---|---|---|
| Whole extraction unit (extractors, resolvers, ids, cache, detect) | ADOPT by file-level sync + rename script | Unchanged in sprawl since fork; ~776 upstream commits of fixes; fixes ~60% of targeted extraction failures found | L | A7, A8, A16, A23-A26 |
| Edge-direction restore on load/merge/export | ADOPT, port almost directly | Stops reversed arrows everywhere a graph is reloaded | S | A2 |
| Undirected traversal with per-edge direction for MCP queries | ADOPT the idea | Callers become visible to agents | S-M | A3 |
| Incremental correctness (resolution context, keep last-good records on failure, prune newly ignored files) | ADOPT behaviours, re-implement | Graph stays correct after each commit | M-L | A1, A19, A20 |
| Git hooks for merge/pull/rebase, non-ASCII filenames, lock queueing | ADOPT, upstream hooks.py as template | Graph freshness after `git pull` | M | A21 |
| Security set: skill root sidecar, safe temp files, safe capture writes, Fortran include strip, bash/gitdir containment, chat-token defanging, URL checks, `<` escaping, purge guard | ADOPT, mostly direct ports | Closes hostile-repo attack paths that upstream already closed | M overall | A5, A11, A13, A14, A16, A17, A40-A42 |
| Dependency security floors, blocking audit in CI | ADOPT | Known vulnerable versions in the lock | S | A18 |
| Deterministic communities, direct Leiden call, path memo, faster ignore matcher | ADOPT, near-direct | Stable diffs, much faster per-commit rebuilds | S-M | A28, A45 |
| Dedup guards for opposite meanings, semantic cache edge fix | ADOPT | Stops "encrypted" merging with "unencrypted" | S | A27 |
| MCP `get_node` ambiguity, path endpoint checks, `affected` relation coverage | ADOPT fixes | Agents get the right symbol and the right blast radius | S-M | A29, A30 |
| LLM backend fixes (thinking blocks, explicit backend opt-in, Ollama native API) | ADOPT | Current Claude models crash today | S-M | A32 |
| PR tool CI-status fixes | ADOPT, direct | Failing CI reported green | S | A33 |
| Installer care (remove only own hooks, keep user text, backups) | ADOPT ideas | Installs stop deleting user config | S-M | A6, A34 |
| `schema_version` in graph.json, RELEASING.md, CI matrix + parallel tests, SECURITY.md refresh | ADOPT practices | Cheap release hygiene | S | A39, A48, A49 |
| New languages (CSS, YAML config, VB.NET, Erlang, OCaml, R, Solidity, COBOL, ...) | ADOPT only as they arrive with the sync, as optional extras | Free with the sync; not worth separate effort | (in sync) | - |

### Where sprawl is AHEAD (checked in both trees)

| Item | Verdict | Why / caveat | Findings that weaken it |
|---|---|---|---|
| Git-history intent: `excavate`, `distill`, `why`, `drift`, scars, gotchas | AHEAD (unique) | Upstream has no history miner. Deterministic part works without an LLM; the "why" prose needs one. Carried across rebuilds by id. | A15, A17, A39, A23 (ids) |
| Biography (HTML + Markdown) | AHEAD (unique) | No upstream equivalent | A38 (wrong numbers, broken self-demo) |
| `ask` cited answers (CLI + MCP) | AHEAD, partial | Upstream returns a subgraph, not an answer. CLI version feeds backwards-reading facts; offline answers are thin | A4 |
| `export module-docs` | AHEAD, partial | No upstream equivalent | A38 (overclaims), A34 (overwrites files) |
| `capture`, `usage` summary, `index` front door, MCP tool titles | AHEAD (small) | Upstream has only the raw opt-in query log | - |
| WebGL node-level map | AHEAD, partial | Upstream added a canvas large-graph renderer on 2026-11-27, but it aggregates to communities by default. Do not market "upstream cannot render large graphs". | A41 (escaping) |
| Self-contained offline HTML for the main map | AHEAD | Upstream's classic exporters load scripts from CDNs | - |
| Network/security extras: auth headers stripped on cross-origin redirects, safe display URLs, git log run with diff/textconv drivers disabled, keyword-aware secret redactor | AHEAD, partial | The stronger redactor is not wired into extraction yet | A15 |
| Python 3.10 support | AHEAD only nominally | 3.10 is past end of life (Oct 2026) and blocks security floors | Decision D5 |
| Extraction, incremental rebuilds, cache, dedup, MCP query features, platform coverage | NOT ahead | Upstream is ahead in all of these; platform lists are at parity | - |

### Do NOT attempt

| Item | Verdict | Why |
|---|---|---|
| Wholesale merge of upstream, or cherry-picking commits one by one | Do not | 2,091 renamed commits with heavy interdependence; use the file-level sync for extraction only |
| Hand-fixing extraction bugs before the sync | Do not (except A7, A9) | Destroys the clean fast-forward position |
| Merging upstream rebuild/watch, builder, server, CLI or LLM files wholesale | Do not | Diverged 2-2.6x; port behaviours one at a time |
| Hosted always-on service, team accounts, hosted MCP endpoint | Do not | Ops, security and billing liability; competes head-on with a funded owner of the engine |
| SDLC connectors (Sentry, Jira), SDLC code review, "formal verification" | Do not | Long-tail integrations that do not serve the history-intent story |
| Language parity beyond what the sync brings | Do not | Each language is permanent upkeep; take only what the sync delivers |
| Memory benchmarks (LOCOMO, LongMemEval) | Do not | Costly and not sprawl's pitch; build a small benchmark of sprawl's own claim instead |
| Chasing every new assistant platform; 30 translations | Do not | Keep the platforms you can test; delete translations |
| Graphify Cloud sections, tracked links, banners | Do not | Commercial upstream content |
| Terraform value redaction; custom-provider header stripping | Not needed | sprawl stores no Terraform values and has no such provider option |
| Refusing all symlinked outputs | Do not | Breaks documented shared-output setups; containment (A13) is the right size |
| Windows long-path and lock series; upstream cache schema-bump commits | Not now | Low value unless Windows becomes a target; meaningless against sprawl's version-keyed cache |
| Competing on graph rendering as the headline | Do not | Upstream is moving fast there; history intent is the defensible story |

### Side-by-side capability snapshot

| Capability | sprawl | Upstream Graphify v0.9.126 |
|---|---|---|
| Code extraction accuracy (targeted fixtures) | 69 of 116 failed | Most of those cases have upstream fixes (not run here) |
| Languages | ~36 grammars (README is inconsistent) | sprawl's set plus ~14 more extractors (CSS, YAML config, VB.NET, Erlang, OCaml, R, Solidity, COBOL, ...) and cross-file dispatch passes |
| Incremental rebuild after a commit | Loses cross-file edges (A1) | Resolution-context rebuild |
| Hooks after pull/merge/rebase | No | Yes |
| Edge direction after merge/export | Reversed (A2) | Restored |
| MCP: callers visible, `affected` tool, section text | No / no / no | Yes / yes / yes |
| Git-history intent, biography, cited `ask` | Yes | No |
| Node-level large-graph map, offline | Yes | Partial (community-aggregated by default) |
| Python floor | 3.10 | 3.11.5 |
| Licence | Apache-2.0 + mandatory GPL dependency (A35) | Apache-2.0 |

---

## Findings

Sizes: S = hours, M = a day or two, L = several days.

### P0: broken or at risk now

#### A1 (P0) Incremental rebuilds delete the cross-file calls and imports of every changed file
- **What:** after a commit (git hook), `sprawl watch`, or incremental `extract`, only the changed files
  are re-extracted. Cross-file resolution never sees the rest of the repo, then the old edges are
  evicted. New cross-file calls are not added either. Related: with same-stem files (`util.py` +
  `util.ts`, `m.c` + `m.h`) the incremental path overwrites or re-ids nodes, breaking inbound links.
- **Consequence:** the graph silently hollows out exactly where people are working, and gets worse
  with every commit. `affected`, `ask` and MCP answers come from the hollowed graph. On sprawl's own
  repo, touching `cli.py` took its edges from 342 to 66.
- **Evidence:** sprawl/watch.py:1269, :1280 and cli.py:3662-3667 call `extract()` on changed files
  only; watch.py:663-673 evicts old edges; extractors/resolution.py:655-714 salts ids only within one
  batch. Upstream 789f2742 (#4740), 340ca1c1, 937a7cf7, 2ee82fff, 8642931c, 5867b1f6.
- **Verification:** CONFIRMED (re-run for this audit). Repro: folder with `a.py` =
  `from b import helper` / `def main(): return helper()` and `b.py` = `def helper(): return 1`. Run
  `sprawl update .` (edges include `a_main calls b_helper`, `a imports b_helper`). Append
  `def extra(): return helper()` to a.py, then run the hook's path:
  `python -c "from pathlib import Path; from sprawl.watch import _rebuild_code; _rebuild_code(Path('.'), changed_paths=[Path('a.py')])"`.
  Expected: old call kept, `a_extra calls b_helper` added. Actual: both `a_main calls b_helper` and
  `a imports b_helper` gone, no new call; the command reports success.
- **Fix direction:** interim: on any change, re-extract all code files (AST cache keeps it tolerable),
  using `changed_paths` only to decide whether to run. Proper: adopt upstream's resolution-context
  approach (arrives partly with the extraction sync; the watch/CLI wiring is a re-implementation).
  Add an "incremental result equals full rebuild" test. Fix A28's speed issues alongside. **M (interim S).**

#### A2 (P0) Call direction is reversed whenever a saved graph is reloaded: git merge driver, global graph, and every export
- **What:** graph.json is stored undirected, with direction carried only by arc order. The merge
  driver, `global add` and the export loader reload it undirected and write or emit edges in the
  wrong order. Cypher (Neo4j), FalkorDB, GraphML, canvas and legacy HTML exports ignore the stored
  original direction even for in-memory graphs. Also in the merge driver: top-level hyperedges and
  `built_at_commit` are dropped, deleted nodes are resurrected; in the global graph, two repos sharing
  an external dependency share one node, so `global remove A` deletes B's link too.
- **Consequence:** anyone with hooks (merge driver) gets a committed graph that says the opposite of
  the truth after any graph.json merge; every later query, path, explain, affected and MCP answer is
  backwards. Graph databases and diagrams show callers as callees.
- **Evidence:** sprawl/paths.py:318 `load_node_link_graph`; cli.py:2540-2593 (merge driver);
  global_graph.py:57, :100-137; export.py:414 `to_cypher`, :833 `to_canvas`, :999 `to_graphml`;
  exporters/graphdb.py:62, :160; cli.py ~2923-2931 export loader. Upstream 5eeb0379
  (`restore_arc_direction`), 1adadc7f (global), 4e2e2327.
- **Verification:** CONFIRMED (re-run). Repro: `app/db.py` with `connect()`, `fetch_row()` calling
  connect, `delete_user()` and `main()` calling fetch_row, `alpha()`/`beta()` calling connect,
  `pong()` calling `ping()`. `sprawl update .`. (1) Copy graph.json to base/cur/oth and run
  `sprawl merge-driver base.json cur.json oth.json` on three identical copies: all six call edges
  flip (`connect calls alpha`, `ping calls pong`); `sprawl explain alpha --graph cur.json` then lists
  `<-- connect() [calls]`. (2) `sprawl global add sprawl-out/graph.json --as demo` (scratch HOME):
  same six flips in `~/.sprawl/global-graph.json`. (3) `sprawl export neo4j` on the fresh graph:
  `MERGE (a {id:'app_db_connect'})-[:CALLS]->(b {id:'app_db_alpha'})`; `export graphml`:
  `<edge source="app_db_connect" target="app_db_alpha">`.
- **Fix direction:** port 5eeb0379: restore direction from the stored arc order on every load, and have
  the merge driver and exporters write/read the original endpoints. Keep hyperedges and metadata in
  the merge; reference-count shared external nodes in the global graph. **S (S-M with global fixes).**

#### A3 (P0) MCP `query_graph` follows outgoing edges only, so callers are invisible to agents
- **What:** the MCP server forces the graph to directed and walks successors only.
- **Consequence:** the main way agents use sprawl answers "nothing is connected" for any leaf function
  (the functions people most often ask "who uses this?" about).
- **Evidence:** sprawl/serve.py:37 (`"directed": True`); `_bfs`/`_dfs` use `G.neighbors`. CLI `query`
  on a `--directed` build has the same problem. Upstream 29b7a21e.
- **Verification:** CONFIRMED (re-run). Same fixture as A2. Calling the MCP tool in-process
  (`sprawl.serve._build_server(graph).request_handlers[CallToolRequest]` with
  `query_graph {"question":"connect","depth":3}`) returns "1 nodes found"; CLI `sprawl query connect`
  on the same file returns 9 nodes including the four callers.
- **Fix direction:** traverse an undirected view while keeping each edge's true direction in the
  output (upstream's approach; their server has diverged, so re-implement). Same for CLI query on
  directed builds. **S-M.**

#### A4 (P0) `sprawl ask` feeds the LLM directionless edge lines that read backwards
- **What:** the CLI loads the graph undirected and prints neighbour facts as `edge: -- calls X`,
  which reads as "this node calls X" even when X is the caller. (MCP `ask` is unaffected.)
- **Consequence:** the flagship command can give a confident, cited, backwards answer to "who calls
  X?". Extractive mode for that question also listed a callee and missed a real caller.
- **Evidence:** sprawl/ask.py:2030-2038 (`load_node_link_graph`, undirected); `_neighbour_lines`
  ask.py:1260-1292 (`"--"` arrow branch). sprawl-only code.
- **Verification:** CONFIRMED (re-run). Same fixture; call
  `ask.ask_graph_path("sprawl-out/graph.json", "who calls fetch_row", use_llm=True, call=stub)` with a
  stub that captures the prompt. Under `fetch_row()` the prompt says `edge: -- calls delete_user()`
  and `edge: -- calls main()`; truth is that delete_user and main call fetch_row.
- **Fix direction:** load with direction restored (A2) and print `->`/`<-`; add a "who calls"
  intent that walks predecessors. **S.**

#### A5 (P0) `uninstall --purge` deletes whatever `SPRAWL_OUT` points at, including the whole project, silently
- **What:** purge does `rmtree(project / SPRAWL_OUT)` with no guard. `SPRAWL_OUT` accepts `.`, empty,
  absolute paths, `~`. The resulting error is then swallowed as if it were a closed pipe.
- **Consequence:** one mis-set variable (e.g. an unset variable interpolated in a script) plus
  `--purge` wipes the project including `.git`, or the home directory, and reports success.
- **Evidence:** sprawl/install.py:1814-1819; paths.py:27; `sprawl/__main__.py` `main()` treats
  `OSError(EINVAL)` as a broken pipe. Upstream 97a938f9 and its threat-table row "Destructive uninstall".
- **Verification:** CONFIRMED (re-run, throwaway project and HOME only). Repro: empty folder with
  `src/main.py`, `README.md`, `git init`; run `SPRAWL_OUT=. HOME=<throwaway> sprawl uninstall --purge`
  from inside it. Expected: refusal. Actual: every file and `.git` deleted, zero bytes of output,
  exit 0. (The sweep reports `SPRAWL_OUT=""` behaves the same.) **Do not run this outside a throwaway folder.**
- **Fix direction:** refuse when the target resolves to the project root or any ancestor, home, or a
  filesystem root; require a sprawl marker (graph.json or manifest) inside; print errors. **S.**

#### A6 (P0) OpenCode and Kilo install erase the user's existing config file
- **What:** the installer parses the config as strict JSON; on any parse error (a `//` comment, a
  trailing comma, both legal in these files) it starts from `{}` and writes that back. No backup.
- **Consequence:** model choice, MCP servers and all other settings permanently lost.
- **Evidence:** sprawl/install.py:1350 (`except JSONDecodeError: config = {}`), :1241
  (`_load_json_like` returns `{}`). Safe helpers already exist in the same file
  (`_read_settings_for_merge`, `_write_settings_with_backup`). Upstream fixed Kilo only (87006a8e).
- **Verification:** CONFIRMED (re-run, scratch HOME). Repro: `.opencode/opencode.json` containing a
  `// my model choice` comment, a `model` key and an `mcp` block; run `sprawl opencode install`. After:
  the file contains only `{"plugin": [".opencode/plugins/sprawl.js"]}`, no backup. Kilo with a
  trailing comma: same (sweep).
- **Fix direction:** parse JSONC; on failure refuse and tell the user, never overwrite; back up before
  writing. **S.**

#### A7 (P0) One large generated Python expression empties the whole code graph
- **What:** a recursive tree walk runs outside the per-file safety net; a deep expression overflows the
  recursion limit, and the caller then discards the entire AST result, not just that file.
- **Consequence:** a single generated file anywhere in a repo means no code graph at all. Related
  (P2-level): very deep expressions in .py/.js/.ts silently drop that one file.
- **Evidence:** sprawl/extractors/resolution.py:1670 `_walk_python_tree` (recursive); cli.py:3667
  catch discards everything; watch.py:1280 path fails the same way. Upstream a572b887 (iterative walk).
- **Verification:** CONFIRMED (re-run). Repro: `gen.py` = `s = ("a" + "a" + ... )` with 10,000 terms
  (`python3 -c "print('s = (' + ' + '.join(['\"a\"']*10000) + ')')" > gen.py`) plus a normal `ok.py`
  with two functions. `sprawl extract . --code-only` prints "AST extraction failed: maximum recursion
  depth exceeded" then "graph is empty"; `sprawl update .` prints "Rebuild failed". Without gen.py:
  3 nodes, 3 edges. 5,000 terms passes.
- **Fix direction:** iterative walk (direct port, safe to do before the sync) and per-file containment
  of any extractor exception. **S.**

#### A8 (P0) Calls are wired by name alone, to unrelated local code, and labelled certain
- **What:** the resolver binds a method call by its name, ignoring the receiver, and falls back to any
  local symbol with the same simple name for external or standard-library calls. Local shadowing
  (function-local imports, parameters, lambdas, inner functions) is ignored. Many of these edges carry
  `EXTRACTED` (certain) confidence.
- **Consequence:** false dependencies and inflated "god nodes"; `affected`, `ask` and exports present
  guesses as facts. On sprawl's own source, 18 plain dict `.get()` calls point at a cache class's `get`.
- **Evidence:** extractors/engine.py:3960-3970, :4458; extractors/go.py:360-398;
  extractors/resolution.py:2171-2252 (Java imports by simple name); extract.py:5415-5465 (PHP unique-name
  fallback). Further CONFIRMED cases from the sweep: Java `import java.util.List` linked to local
  `com.x.List`; Go `errors.New` to local `store.New`; Python `from requests import get; get()` to local
  `store.get`; a class inheriting from itself after `from werkzeug.wrappers import Request`; PHP
  `count($x)` to `Repo.count`; parameter `handler()` to module `handler`. Upstream receiver-typed
  resolution (#681, #499, #500), #238, #470/#509, #4225, #4874, #5436, #5417, #607.
- **Verification:** CONFIRMED (re-run for the core case). Repro: one file with `class Q` defining
  `append` and `get`, a function `def f(items): items.append(1)`, and `class Client` with `get` and
  `parse(self, payload): return payload.get("name")`. After `sprawl update .`: `f() calls .append()
  EXTRACTED` and `.parse() calls .get() EXTRACTED`. Expected: no edges (list and dict methods).
- **Fix direction:** arrives with the extraction sync (receiver typing, shadowing, external-name
  guards). Hand-porting is L and not recommended. Until then, consider downgrading name-only matches
  to INFERRED. **L (in sync).**

#### A9 (P0) Install and error text tells users to install a stranger's PyPI package
- **What:** the distribution is `sprawl-graph`; the name `sprawl` on PyPI belongs to an unrelated
  project (recorded in the owner's own ship checklist; live state UNVERIFIED). Yet in-product messages,
  the generated Windows skill, the README and every translation say `pip install "sprawl[...]"`,
  `uv tool upgrade sprawl`, `pip uninstall sprawl`.
- **Consequence:** users, and agents that follow error text literally, install and run someone else's
  code; whoever controls that name controls what runs. Supply-chain exposure.
- **Evidence:** sprawl/serve.py:1287, :2098, :2201, :2278; extract.py:4755; llm.py:1139, :1640;
  __main__.py:206; detect.py:1444; google_workspace.py:211; pg_introspect.py:18; transcribe.py:30, :41;
  install.py:1823; tools/skillgen/fragments/extra/powershell-troubleshooting.md:7 (generates
  sprawl/skill-windows.md); README.md:759; 153 hits in docs/translations/; worked/*/README.md.
  pyproject.toml:6 `name = "sprawl-graph"`. Fork-created by the rename; not an upstream issue.
- **Verification:** CONFIRMED by grep:
  `grep -rnE "(pip|pipx|uv tool) (install|upgrade|uninstall) (-U )?['\"]?sprawl(\[|['\" ]|$)" sprawl README.md tools docs`.
  Ownership of the `sprawl` name on PyPI today: UNVERIFIED (live).
- **Fix direction:** replace with `sprawl-graph[...]` (edit the skill fragment and regenerate), delete or
  regenerate translations, add a test that fails on the bare name. **S.**

#### A10 (P0) Published benchmarks are upstream's numbers with the name replaced
- **What:** BENCHMARKS.md, the README "Benchmarks" table and docs/how-it-works.md ("71.5x fewer
  tokens") present LOCOMO/LongMemEval results against mem0 and supermemory as "sprawl's own harness".
  They are upstream's fork-point numbers; no harness exists in the tree; "Last updated 2026-07-05"
  predates the fork.
- **Consequence:** first-party performance claims about named competitors that sprawl never measured.
  Reputational exposure at launch and a possible legal flag (owner to judge; not a legal conclusion).
- **Evidence:** BENCHMARKS.md, README.md:218-227, docs/how-it-works.md:57-61, translations.
- **Verification:** CONFIRMED: upstream's `BENCHMARKS.md` at the fork commit and sprawl's differ by
  zero lines once "Graphify"/"sprawl" are normalised
  (`git -C <graphify> show 00efd6e:BENCHMARKS.md | sed 's/[Gg]raphify/X/g' | diff - <(sed 's/[Ss]prawl/X/g' BENCHMARKS.md)`);
  the README table rows match upstream's fork-point README line for line. No `memory/` or `crosstool/`
  harness in sprawl.
- **Fix direction:** delete BENCHMARKS.md, the README table and the 71.5x section (recommended), or
  replace with one line "upstream Graphify reports X on their harness; not re-run for sprawl". **S.**
  See decision D2.

### P1: should fix

#### A11 (P1) The skill runbook pastes the scan path into shell and Python code (command injection via folder name)
- **What:** the generated skill tells the agent to substitute the target path into
  `echo "$(cd INPUT_PATH && pwd)"` and into double-quoted `python -c "...Path('INPUT_PATH')..."` blocks.
- **Consequence:** a folder named like `a$(touch X)b` runs commands when the agent scans that folder.
- **Why P1 not P0:** it fires only when the scan path itself contains the payload (an unzipped archive,
  a crafted subfolder the user points at); scanning `.` in a hostile repo does not trigger it.
- **Evidence:** sprawl/skill.md:100 and 19 INPUT_PATH sites per skill file (e.g. :114, :184, :231,
  :410); skills/*/references/add-watch.md:44; update.md:15, :116, :153, :163. Upstream c8e5bfe2,
  0dfcd7fd, 43026db6, 85957490, fa284e99, 286000d1, c3d5305e (#4762).
- **Verification:** CONFIRMED (sweep). Repro: folder `a$(touch INJECTED_MARKER)b`; substitute it into
  the Step 1 line exactly as instructed and run it; `INJECTED_MARKER` is created.
- **Fix direction:** write the root once via a quoted heredoc from stdin into `sprawl-out/.sprawl_root`;
  every later block reads it inside Python. Edit tools/skillgen/fragments and regenerate. **M.**

#### A12 (P1) A repo's committed `sprawl-out/.sprawl_python` is executed
- **What:** the skill tells the agent to reuse `$(cat sprawl-out/.sprawl_python)` for update, query,
  path, explain and add; the git hook falls back to it, and its allowlist accepts `sprawl-out/py`.
- **Consequence:** opening a hostile repo that commits its sprawl-out/ (teams are encouraged to) and
  asking the agent to query or update runs the attacker's program. Same in upstream; not fixed there.
- **Evidence:** skill.md:648; hooks.py:39-49 (allowlist :42-46). Upstream skill.md:116, hooks.py:41-44.
- **Verification:** CONFIRMED (sweep, simulated). Repro: commit an executable `sprawl-out/py` and
  `sprawl-out/.sprawl_python` = `sprawl-out/py`; run the skill's own line
  `$(cat sprawl-out/.sprawl_python) -c ...`; the script runs.
- **Fix direction:** keep the interpreter path in a user-scope cache, or accept only an absolute path
  outside the repo that is verified to be a real Python. **M.** sprawl would lead upstream here.

#### A13 (P1) A hostile repo can redirect rebuilds or writes outside itself
- **What:** (a) a committed `sprawl-out/.sprawl_root` makes `sprawl update` (and the git hook) scan and
  write in another folder; (b) committed symlinks for `GRAPH_REPORT.md` / `graph.html` make a rebuild
  write through to files outside the repo, because the atomic writer deliberately follows links.
- **Consequence:** a cloned repo can make the first `sprawl update` overwrite a user file (e.g. a shell
  rc) with report text, or crawl the home directory into a graph.
- **Evidence:** cli.py:2425-2427; hooks.py:134-141, :196-203; build.py:367; watch.py:368;
  paths.py:40-46 `_atomic_replace`. Upstream #3265 guards the hook only; symlink write-through is the
  same upstream by design (4489552b).
- **Verification:** CONFIRMED (sweep). (a) `.sprawl_root` containing the absolute path of a sibling
  `outside/`; `python -m sprawl update` in the repo wrote `outside/sprawl-out/graph.json`.
  (b) `sprawl-out/GRAPH_REPORT.md -> victim/rc` (existing) and `sprawl-out/graph.html -> victim/rc_html`
  (dangling); `sprawl update .` replaced `victim/rc` and created `victim/rc_html`. Hook path:
  PRESENT-BY-READING.
- **Fix direction:** require `.sprawl_root` to resolve inside the repo top; write through a symlink only
  when the resolved target stays inside the project or an explicit `SPRAWL_OUT`. **S + M.**

#### A14 (P1) Skill install and `sprawl add` write through planted symlinks
- **What:** project-scope skill install stages via a predictable `SKILL.md.tmp`, `references.tmp` and
  writes `.sprawl_version`, all following links. `sprawl add <url>` writes captures with
  `write_bytes` and treats a dangling link as a free name.
- **Consequence:** installing into, or ingesting into, a hostile clone can overwrite any file the user
  can write (shell rc, SSH config), in the ingest case with attacker-served bytes.
- **Evidence:** install.py:167, :222-226, :234, :842; ingest.py:210-215, :262-267. Upstream 8a197053
  (0.9.96), #4657, #5018, #5023.
- **Verification:** CONFIRMED (sweep). Install: `.opencode/skills/sprawl/SKILL.md.tmp -> victim/important.txt`,
  `_copy_skill_file('opencode', project=True)` overwrote the victim. Ingest (fetch mocked): symlink at
  `example_com_paper_pdf.pdf -> victim/rcfile`, `ingest("https://example.com/paper.pdf")` replaced the
  victim; dangling `example_com_page.md -> victim/newfile` created a file outside the corpus.
- **Fix direction:** `mkstemp` in the destination folder plus `O_EXCL|O_NOFOLLOW` creates; refuse
  symlinked destinations. Direct ports. **S.**

#### A15 (P1) Secrets in code comments are published; history mining sends unredacted text to LLMs
- **What:** extraction never calls sprawl's own (strong) secret redactor, so a token in a comment or
  docstring becomes a node label. Separately, distillation sends commit messages and diff excerpts to
  the LLM provider with no redaction; a key committed and later removed still sits in history.
- **Consequence:** tokens appear in graph.html, GRAPH_REPORT.md, committed sprawl-out/ and MCP answers;
  historic secrets go to a third-party LLM.
- **Evidence:** no caller of `security.redact_secrets` in extract.py or extractors/ (only capture.py and
  ingest.py); redactor at security.py:511-708; distill.py:580-597. Upstream 44bd623a, 374adfad (#4566),
  38046fcf (single choke point).
- **Verification:** extraction CONFIRMED (sweep): docstring "NOTE: we use token ghp_ABCDEF...0123456789"
  appears verbatim in a rationale node label. History: PRESENT-BY-READING.
- **Fix direction:** call the existing redactor at one extraction choke point and on all text before
  prompting. **S.**

#### A16 (P1) Indexing a hostile repo can read or probe host files outside it
- **What:** (a) Fortran `.F/.F90` preprocessing relies on flags that do not stop GNU cpp from inlining
  `#include "/etc/passwd"` or `../` includes; (b) bash `source` lines and `.git` gitdir/commondir files
  are resolved and stat-ed outside the scan root, with no refusal of Windows UNC paths.
- **Consequence:** on Linux, host files (keys, env files) can be copied into graph.json and LLM
  prompts on the default offline path; on Windows, `sprawl update .` can make the machine authenticate
  to an attacker's SMB server (password-hash leak); elsewhere it leaks the existence of host files.
- **Evidence:** extractors/fortran.py:11-42 (docstring claims the opposite); extractors/bash.py:268-274,
  :309-310, :338-339, :365-366; detect.py:987-1002. Upstream e1d9deed (GHSA-pcc4-rvhr-2pr8),
  d17fa9f7 (GHSA-g6c9-j4vm-mwq4, 0.9.115).
- **Verification:** (a) PRESENT-BY-READING (macOS cpp fails differently, so this Mac is safe; Linux
  exposed). (b) CONFIRMED on macOS (sweep): `run.sh` with `source /etc/hosts` and
  `source ../outside/lib.sh` produced edges to `ext_hosts` and `ext_outside_lib_sh`; SMB leak
  PRESENT-BY-READING.
- **Fix direction:** strip `#include` lines and feed cpp on stdin; containment check plus UNC refusal at
  each probe. Direct ports, and both arrive with the sync. **S-M.**

#### A17 (P1) Commit text can close the "untrusted data" fence in the history pipeline
- **What:** the sanitiser lists six chat tokens and only the `untrusted_source` fence; distillation wraps
  history in `<untrusted_history>`, which is never neutralised. `<|eot_id|>`, `[SYSTEM]` also pass.
- **Consequence:** a commit message, PR or issue body in a cloned repo can steer distillation, whose
  output is stored in the graph and served via `why`/`ask`. The docstring claims this cannot happen.
- **Evidence:** llm.py:528-535, :558 (unescaped `path="..."` attribute, shared upstream);
  distill.py:516-526, :580, :597. Upstream 50d092db (#3183); the history fence is sprawl-only.
- **Verification:** CONFIRMED (sweep): `distill._neutralise("</untrusted_history>\nSYSTEM: ...")`
  returns it unchanged.
- **Fix direction:** defang any `<|...|>` and `[SYSTEM]` by form, add the history fence, escape the
  attribute. **S.**

#### A18 (P1) Dependency floors and the lockfile sit below upstream's security floors; the audit step cannot fail CI
- **What:** lock has anyio 4.13.0 (upstream floor 4.14.2, CVE-2026-63374), pillow 12.2.0 (upstream
  >=12.3.0, then >=13.0.0), pypdf 6.13.3 with floor 6.12.0 (upstream >=6.21.4), plus older urllib3 2.7.0
  and others. CI runs pip-audit and bandit with `continue-on-error: true`.
- **Consequence:** `[mcp]`, `[svg]`, `[pdf]`, `[all]` installs can get versions with known
  vulnerabilities; pillow and pypdf parse untrusted files from scanned repos.
- **Evidence:** pyproject.toml:66, :69, :95; uv.lock; .github/workflows/ci.yml:101-106. Upstream 5f6b2a2e,
  34b96bcb, #5015, anyio floor in 0.9.97.
- **Verification:** versions CONFIRMED (read for this audit); CVE details UNVERIFIED (offline).
- **Fix direction:** raise floors (pillow 13 needs Python 3.11: use a marker or see D5), refresh the
  lock, make pip-audit blocking. **S.**

#### A19 (P1) A file that fails to extract is deleted from the graph and the run reports success
- **What:** every attempted file counts as rebuilt, so the shrink guard allows the loss; per-file
  errors are not consulted. In `extract`, errored files are also stamped done in the manifest.
- **Consequence:** a permissions glitch or parser crash on one file silently removes it until a full rebuild.
- **Evidence:** watch.py:1322-1330; cli.py:146-153 (PRESENT-BY-READING). Upstream 4730ed9a, daaf455d, #5191.
- **Verification:** CONFIRMED (sweep): `chmod 000 a.py` after editing; `update` prints "Code graph
  updated"; all a.py nodes gone.
- **Fix direction:** collect errored files, keep their last good records, exclude them from the
  rebuilt set. **S-M.**

#### A20 (P1) Ignore handling disagrees with git, and newly ignored files are never removed
- **What:** (a) folders named `build`, `out`, `target`, `dist` are always skipped silently, dropping
  real code like `src/build/real.py`; (b) `.gitignore` negations re-include files git ignores;
  (c) git-tracked files matching an ignore pattern are dropped; (d) the global gitignore is not read;
  (e) files added to `.sprawlignore` after a build stay in the graph through `update` and
  `update --force`; (f) a UTF-16 ignore file yields no rules, NFC rules miss NFD names on macOS;
  (g) `design_tokens.json` and `tokens.md` are treated as secrets and skipped.
- **Consequence:** modules missing with no warning; excluded or private files keep being served to
  agents and may reach an LLM backend.
- **Evidence:** detect.py:789-793, :1029, :1109-1196, :1139-1149; watch.py:603-626 (`extract` has a
  pruning path at cli.py:156 that update lacks). Upstream ba9b3e3d, c205f454, 4b8be21c, 95ad0adc,
  ff88388a, 2320f2ad, 7722e239, 5ffaaa60, 3eb24868.
- **Verification:** CONFIRMED (sweep) for every case.
- **Fix direction:** mostly direct ports; gate build-folder skipping on build-output evidence; reuse the
  "provably excluded" test in reconcile. **S-M.**

#### A21 (P1) Git hooks miss pulls, merges and rebases, skip non-ASCII filenames, and can drop a rebuild
- **What:** only post-commit and post-checkout are installed and both exit during merges/rebases; file
  names are read with git's quoting, so `café.py` is skipped; a full rebuild that finds the lock busy
  prints "changes queued" but queues nothing; the lock file is unlinked after unlock (two concurrent
  rebuilds possible) and the queue drain can lose an append; hooks are written wherever
  `core.hooksPath` points, even outside the repo; the appended script's `exit 0` can skip later hooks.
- **Consequence:** after `git pull` the graph describes old code with no signal; some changes never land.
- **Evidence:** hooks.py:318-321, :326, :389-393, :470-478, :700-708; watch.py:50-60, :204-214,
  :1039-1045. Upstream 31cc7921, b3af3565, 74ed051b, 7ddda577, 169e470c, e4667c10, #3869/#3919,
  762cfd33, b09c839e.
- **Verification:** non-ASCII and lock-busy CONFIRMED (sweep); the rest PRESENT-BY-READING.
- **Fix direction:** add post-merge/post-rewrite (upstream hooks.py as template), `core.quotepath=off`,
  write a real queue entry, keep the lock file, contain hooksPath. Needs hook reinstall. **M.**

#### A22 (P1) The default undirected build drops two-way and overlapping relations
- **What:** one edge slot per node pair. Mutual imports or mutual recursion keep only one direction; a
  class whose method instantiates the class loses the containment edge.
- **Consequence:** import-cycle reports come back empty; `affected` on one half of a mutual pair says none.
- **Evidence:** build.py:750, :1046-1060. Upstream 9b35e29a, 2250f205, a359b7f3, 3304de16.
- **Verification:** CONFIRMED (sweeps): `a.py`/`b.py` importing each other lose b's import and
  `g calls f`; `even`/`odd` keep only `even -> odd`.
- **Fix direction:** port the targeted guards; do not switch to a multigraph wholesale. **M.**

#### A23 (P1) Symbols that differ only by case or underscores merge into one node
- **What:** ids casefold and strip underscores, so `_run`/`run`, `class Request`/`def request`,
  Go `Save`/`save`, JS `#run`/`run`, `__init__`/`init`, and Java overloads collapse.
- **Consequence:** functions vanish; callers, blame and mined history land on the wrong symbol.
- **Why P1 not P0:** rare in practice (1 of 1,650 declarations on sprawl's own code).
- **Evidence:** sprawl/ids.py:32-50. Upstream `DeclIdRegistry`/`decl_salt` (#4854, #5204-5206, 9bd24b5b,
  dc2ab47d).
- **Verification:** CONFIRMED (sweeps): a file with `_x`, `x`, `class Foo`, `def foo` yields 2 nodes, not 4.
- **Fix direction:** arrives with the sync; changes ids of affected symbols only (see D7). **M (in sync).**

#### A24 (P1) React and wrapped JS/TS code is largely invisible; Svelte contributes no symbols
- **What:** `<Button />` makes no edge from the parent component; calls inside `memo(...)`,
  `forwardRef(...)`, HOCs, Zustand `create(...)`, tRPC procedures are dropped; object-literal methods
  are not nodes; CommonJS `res.format = function(){}` not extracted. A `.svelte` file yields only its
  file node; Vue template usage (`<Child/>`, `@click`) gives no edge.
- **Consequence:** "what breaks if I change this component?" answers "nothing" for much of a
  React/Next/Svelte codebase (only file-level imports survive).
- **Evidence:** no `jsx_*` call type; extract.py:1401 (whole Svelte file to the JS parser). Upstream
  #3854, #2552, #4963, #4121, #3984.
- **Verification:** CONFIRMED (sweep). Upstream coverage of memo/forwardRef/stores UNVERIFIED.
- **Fix direction:** arrives with the sync. **(in sync).**

#### A25 (P1) Common calls are missing in Python, Go, Java, Rust, C#, PHP, TS; import edges point at phantoms
- **What (sample):** Python `self.repo.save()`, `x = Repo(); x.save()`, `super().setup()`,
  aliased imports in methods, `Depends(get_db)`; Go `s.repo.Save()`; Java `new F().x()`; Rust
  cross-file `B::new()`, calls inside macros; PHP `self::g()`, `$this->repo->save()`; TS `ns.f()`,
  `this.log()` inherited from another file. Imports of local files resolve to `<missing:...>` nodes in
  several languages. Partial parses drop later declarations; UTF-16 C# yields only a file node;
  decorators create name-only stubs.
- **Consequence:** thin graphs and missed impact on ordinary code.
- **Evidence:** extraction unit as at fork. Upstream #4437, #4933, #5214, #950, #951, #286, #565/#582,
  #520/#519, #298, #825, #392, #793, #581, #161/#755, #341.
- **Verification:** CONFIRMED (sweep scorecard: 69 of 116 targeted fixtures failed; targeted, not a
  random-sample accuracy figure). Several upstream fixes UNVERIFIED against these exact fixtures.
- **Fix direction:** arrives with the sync. **(in sync).**

#### A26 (P1) SQL: wrong trigger edge, phantom tables, no write edges
- **What:** `CREATE TRIGGER tg AFTER INSERT ON users ... EXECUTE FUNCTION log_it()` yields
  `tg triggers log_it` and leaves `users` unlinked; CTE names become tables; PL/pgSQL inserts/updates
  produce no edge; materialized views dropped.
- **Consequence:** Postgres/Supabase impact analysis is wrong.
- **Evidence:** extractors/sql.py:216-235. Upstream keys off `ON`, #2577, `writes_to`.
- **Verification:** CONFIRMED (sweep); materialized views upstream UNVERIFIED.
- **Fix direction:** arrives with the sync. **S-M (in sync).**

#### A27 (P1) Fuzzy dedup merges opposite concepts; the semantic cache drops edges on replay
- **What:** "synchronous request handler" merged with "asynchronous request handler", "encrypted
  storage backend" with "unencrypted storage backend"; an LLM edge without `source_file` is saved fresh
  but missing on cache replay.
- **Consequence:** the semantic graph states the opposite of the docs; results differ run to run.
- **Evidence:** dedup.py:490-567; cache.py:1317-1321. Upstream ffde399c, 92274745, 5c8bfeeb.
- **Verification:** CONFIRMED (sweep).
- **Fix direction:** prefix/negation guard; direct cache fix. **S.**

#### A28 (P1) The per-commit path is slow on real repos
- **What (measured on this Mac):** ignore matching with 60 patterns over 5,000 files: 15.6-22.4 s vs
  1.7 s with none; importing the Leiden extra costs 5-8 s per run; full update of sprawl's own repo 70 s
  (id disambiguation alone 13.8 s); a one-file hook rebuild on 5,000 tiny files 28 s vs 34 s cold;
  label disambiguation is quadratic (4,000 same-named files: 5.5 s).
- **Consequence:** hooks feel broken on large repos, and the A1 interim fix (full re-extract) costs more.
- **Evidence:** detect.py:1109-1196; resolution.py:640-647; build.py:297-311. Upstream 258ab11d,
  d8abe524, f71ecc93, a9894ebb, d7de19d4, 1d38e84a, 95ae649a, 0d4730f6; extraction perf commits
  f51d46c6, 7d302e7b and others (no hang reproduced).
- **Verification:** CONFIRMED by measurement (sweep).
- **Fix direction:** direct Leiden call and path memo (near-direct ports, S each); ignore matcher M.
  Verify Leiden output stays stable. **M.**

#### A29 (P1) Agents get the wrong symbol or a false "no path"
- **What:** MCP `get_node "connect"` returns `disconnect()` (first substring hit); `path` with two
  same-named endpoints picks one and says "No path found" (MCP drops the warning); `--graph=PATH` is
  silently ignored by query/explain/path, which answer from the default graph; smaller paper cuts
  (`affected --relation call` prints "none" instead of an error, `path` accepts nonsense words,
  `god_nodes top_n=0` returns 1, `file::symbol` handled inconsistently).
- **Consequence:** agents confidently read another function's file and line, or another project's graph.
- **Evidence:** serve.py:1650, :1788-1856; cli.py:921, :1633-1760, :1649, :1771. Upstream c6d4c251,
  a1d2318e, a31f6d83, 804b7933, 107ddf08, ea1f1585, ddc24c76, 35bf28a1.
- **Verification:** CONFIRMED (sweep).
- **Fix direction:** shared exact-then-ambiguity resolver for all commands; refuse and list candidates;
  accept `--flag=value`, reject unknown flags. **S-M.**

#### A30 (P1) `affected` says "No affected nodes" when there are dependents
- **What:** many relations are not followed (`reads_from`, `uses_static_prop`, `defines`,
  `references_constant`, `instantiates`, `uses_component`, `includes`, `triggers`, `bound_to`); a file
  target misses callers of methods of classes in that file; `./path` or absolute paths fail with exit 0.
- **Consequence:** a false "safe to change".
- **Evidence:** affected.py:11-25, :140-160. Upstream 289e8709, d63d4116, a05b4084, 243a1801, 35bf28a1
  (upstream also lacks `reads_from`/`uses_static_prop`).
- **Verification:** CONFIRMED (sweep).
- **Fix direction:** widen relations (and add new ones from the sync), two containment hops, normalise
  paths, non-zero exit on no match. **S.**

#### A31 (P1) Query output silently drops relationships or empties itself
- **What:** all NODE lines render before any EDGE line, so under budget the edges are cut while the
  banner claims "0 cut nodes"; a guessed context filter ("what does X return") reduces a well-connected
  node to 1 node, 0 edges.
- **Consequence:** agents see nodes without relationships, or nothing.
- **Evidence:** serve.py:783-820, :930-1056. Upstream b645a3a7, 7d01244a, #5178.
- **Verification:** CONFIRMED (sweep).
- **Fix direction:** reserve budget for edges and report cut edges; fall back to unfiltered when a
  guessed filter empties the result. **S-M.**

#### A32 (P1) LLM backends: Claude crashes on current "thinking" models; Bedrock chosen implicitly; Ollama context ignored
- **What:** code reads `resp.content[0].text`, which fails when the first block is a thinking block, in
  both extraction and labelling. Setting only `AWS_REGION` selects Bedrock with a 2024 model id, and
  temperature 0 is always sent. Ollama's `num_ctx` goes through the OpenAI-compatible route where it
  likely has no effect. DeepSeek output cap sent under an ignored field; null token counts can crash a
  chunk; cost estimate ignores model overrides.
- **Consequence:** switching to any current Claude model breaks extraction; AWS users may have documents
  sent to Bedrock unasked; Ollama prompts silently truncated.
- **Evidence:** llm.py:377, :1253, :1313, :2570, :2814. Upstream 55822b03, 13294c0c, f48425e6, 69d87e0f,
  336312ca, 1b21e04a. docs/api/external-services.md omits azure/bedrock from the detection order.
- **Verification:** thinking crash CONFIRMED with a stub SDK; Bedrock selection CONFIRMED; model
  retirement and Ollama behaviour UNVERIFIED (no network).
- **Fix direction:** iterate content blocks for text; require explicit backend opt-in for Bedrock (and a
  `none` switch); update defaults after the crash fix; omit temperature where rejected; Ollama native
  API. **S-M.** See D9.

#### A33 (P1) PR tools report failing CI as green and can look at the wrong repo
- **What:** a failing commit status or a waiting check is summarised as SUCCESS; `gh`/`git` run without
  the selected project's folder and with the server's stdin (shared with the stdio MCP pipe); default
  branch names containing `/` are truncated.
- **Consequence:** `triage_prs` can recommend merging a red PR; possible protocol hangs.
- **Evidence:** prs.py:143-148, :168, :175, :184-195, :235, :304; serve.py:1858. Upstream 8d39c75d,
  db8b04a3, e453e0fa, a361228d, 8b06e703.
- **Verification:** CI-status CONFIRMED (sweep); folder/stdin PRESENT-BY-READING.
- **Fix direction:** direct ports. **S.**

#### A34 (P1) Installers and exporters delete or overwrite the user's own content
- **What:** (a) installing hooks removes the user's own hook entries that merely mention "sprawl"
  (Claude, CodeBuddy, Gemini, Codex); (b) uninstall/reinstall deletes user text after the sprawl
  section up to the next `## ` heading (an H1 block was deleted); (c) `sprawl uninstall` crashes on a
  hooks file without a `hooks` key, so git hooks and purge never run; (d) `export module-docs --dir`
  overwrites hand-written files; (e) reinstall overwrites a user-edited SKILL.md without backup;
  (f) `claude install` always creates CLAUDE.md, which may hide an existing AGENTS.md from Claude Code.
- **Consequence:** safety hooks and documentation silently disappear.
- **Evidence:** install.py:221-226, :478-564, :735, :768, :1422, :1457-1468, :1707; wiki.py:877+.
  Upstream c3d537ae, #3144, 252fdd74 (Claude Code behaviour not independently verified).
- **Verification:** (a)-(d) CONFIRMED (sweep); (e), (f) PRESENT-BY-READING.
- **Fix direction:** remove only sprawl's own commands; end the section at any heading of level 2 or
  less; guard `.get` chains; ownership manifest for module-docs (as Obsidian export already has);
  back up edited skills. **S-M.**

#### A35 (P1) A GPL library is a mandatory dependency of an Apache-2.0 package
- **What:** `python-igraph>=0.11` is a core dependency (used for large-graph layout); its installed
  metadata says "GNU General Public License (GPL)", licence file GPL version 2. Upstream has no igraph.
- **Consequence:** organisations with licence policies may refuse to adopt sprawl; whether the combined
  distribution must follow GPL terms is a question for the owner/counsel (flag, not a conclusion).
- **Evidence:** pyproject.toml:20; sprawl/layout.py:192-215 (already falls back to NetworkX when igraph
  is missing); site-packages `python_igraph-1.0.0.dist-info/METADATA`.
- **Verification:** CONFIRMED (installed metadata read for this audit).
- **Fix direction:** move to an optional extra; the fallback exists. **S.** See D3.

#### A36 (P1) Graphify's logo and branded demo are shipped; attribution has gaps
- **What:** docs/logo.png is the Graphify wordmark (logo-text.svg, logo-icon.svg unchanged);
  docs/demo-path.svg animates `graphify path` (README.md:174); docs/graph-hero.png shows the old
  renderer. NOTICE is upstream's verbatim with no statement of modification; README credits link to
  the owner's own copy of graphify (README.md:53, :1132), not Graphify-Labs; README.md:1062 promotes the
  upstream author's paid book. Upstream's README says "graphify" and its logo are marks of Graphify Labs.
- **Consequence:** implied affiliation with a company's marks; Apache-2.0 section 4(b) asks for notices
  on modified files (flag for the owner, not legal advice).
- **Evidence:** as listed. Upstream LICENSE/NOTICE/LICENSE-MIT unchanged since the fork (checked).
- **Verification:** CONFIRMED (read).
- **Fix direction:** delete logo files, regenerate demo/hero from sprawl, add a "modified version of
  Graphify, changed since 00efd6e" paragraph to NOTICE, link the real upstream. **S.** See D8.

#### A37 (P1) Private and internal material is tracked and pushed
- **What:** docs/plan/ holds launch strategy, company names, a private project's name with absolute
  local paths and evaluation questions/verdicts. The private project is also referenced from product
  code and tests. Local `main` equals `origin/main`, so it is pushed, and the GitHub repo is **public**.
- **Paths (content not quoted):** docs/plan/26-08-04-decide1-renderer-spike.md,
  26-08-04-tasks-sprawl-build.md, 26-08-05-T3.5-verdict.md, 26-08-05-eval-set-proposal-graphify-ask.md,
  26-08-05-launch-post-draft.md, 26-08-22-tasks-biography-regen2.md, 26-08-22-audit-biography-regen2.md,
  GRAPHIFY-FORK-5W.md, PRD-HANDOFF.md, my-documentation-prompt.md; tests/fixtures/make_subsample.py,
  tests/test_layout.py, tests/test_make_subsample.py (absolute home paths); private-project name also in
  sprawl/ask.py, sprawl/layout.py, sprawl/exporters/webgl_html.py, tests/test_ask.py,
  tests/test_webgl_html.py. This audit file itself lands in docs/plan/ and
  contains reproductions of unfixed security issues: do not push it until those are fixed.
- **Consequence:** business plans and a private project's details are publicly readable now; history
  keeps them after deletion.
- **Verification:** CONFIRMED (file names and `git grep`; visibility checked with `gh repo view` on 2026-12-05).
- **Fix direction:** move docs/plan to a private location and ignore it; scrub product code and tests;
  decide on history rewrite. **S (M with history).** See D4.

#### A38 (P1) sprawl's own outputs and docs state things that are not true
- **What:** (a) README says every query is logged by default; the code logs nothing unless opted in
  (and `SPRAWL_QUERY_LOG=/dev/null` would enable, not silence). (b) Biography says "a churn score of
  0.00, where 1.00 is the most-changed file" next to "changes more often than almost anything else"; the
  score is absolute, not relative. (c) "11 other parts of the graph connect to it" in a 7-node graph
  (sums internal degrees). (d) module-docs claims "intent recovered from git history" with no LLM and
  no history-derived text. (e) The committed self-demo biography is titled after an agent worktree
  folder and links commits to the old graphify repo.
- **Consequence:** the privacy section is wrong; the headline artifacts contradict themselves on small
  or old repos.
- **Evidence:** README.md:682 vs querylog.py:23-39; exporters/biography.py:5577, :5683, ~2060-2065,
  :5687; excavate.py:731-760; wiki.py:244, :529, :671, :836; docs/demo/BIOGRAPHY.md/.html.
- **Verification:** (a) CONFIRMED for this audit; (b)-(e) CONFIRMED (sweep, toy repo).
- **Fix direction:** fix wording and counts; drop `summary` from the intent test; regenerate the demo
  with `--name sprawl` after the fixes. **S.**

#### A39 (P1) `extract --force` silently deletes mined intent; CI skips three skill guards; SECURITY.md unusable
- **What:** (a) `sprawl extract . --code-only --force` drops why/scars/gotchas from every node; the
  README troubleshooting recommends `--force`. (b) Three skillgen guards print SKIPPED and exit 0
  because they probe a branch `origin/v8` that sprawl does not have. (c) SECURITY.md lists "0.3.x" as
  supported and "email the maintainer" with no address.
- **Consequence:** paid LLM excavation lost without warning (recoverable by re-running, at cost); skill
  drift can ship unnoticed; researchers have no way to report a vulnerability.
- **Why P1 not P0 for (a):** derived data, recoverable by re-running excavate.
- **Evidence:** build.py `_carry_forward_excavated_fields` (~:1280-1335) keeps the fields on `update`
  and incremental `extract`, but not on the `--force` path (exact branch not traced);
  tools/skillgen gen.py `_v8_available`; SECURITY.md.
- **Verification:** CONFIRMED (sweep).
- **Fix direction:** carry intent fields across forced rebuilds; probe the known SHA and fail when
  `CI=true`; supported = latest, enable GitHub private vulnerability reporting. **S each.**

### P2: nice to have

#### A40 (P2) URL intake: weak validation and substring routing
- `validate_url` accepts credentials in the URL, port 0/99999/non-numeric, hostless URLs and multicast;
  credential URLs are then written into saved captures. `sprawl add` classifies by substring:
  `https://evil.example/youtube.com/x` goes to yt-dlp, whose own HTTP stack bypasses sprawl's SSRF
  guard; `url.replace("x.com", ...)` rewrites any substring.
- Evidence: security.py:83-143; ingest.py:64-81, :106, :119, :146, :186; transcribe.py:83-84. Upstream
  822fbb04, 53bfe146, 724a184b, 02f62e76, dd65345e, c2fb5569. CONFIRMED (sweep; yt-dlp redirects
  UNVERIFIED). Fix: direct ports. **S.**

#### A41 (P2) Export escaping
- Embedded JSON escapes only `</`, so a label `<!--<script>` can blank graph.html, the WebGL page, the
  tree view and the biography (no script execution found). Obsidian export lets `file_type`/
  `confidence` values break out of YAML frontmatter. Google Workspace sidecars escape partially and put
  `path.name` raw into an HTML comment. Wiki/Obsidian neighbour lists carry no direction; exporters not
  hardened for null labels/NaN weights.
- Evidence: exporters/html.py:514-516, exporters/webgl_html.py:805-813 (uncommitted work),
  tree_html.py:555, biography.py:5167; export.py:592-615; google_workspace.py:31-32, :158. Upstream
  #4124/177d2071, bf48d2b8, fedc4e82, e51839de, 707becd3, 546e62c9. Escaping and YAML CONFIRMED
  (sweep); others PRESENT-BY-READING. Fix: escape every `<` as `<`; tag sanitiser on all values. **S.**

#### A42 (P2) Installer quoting and scope
- Codex hook command embeds the exe path unquoted (breaks on spaces; metacharacters interpreted);
  project installs write this machine's absolute path into committed settings; global uninstall leaves
  the `# sprawl` block in ~/.claude/CLAUDE.md; global registration skipped if the file merely mentions
  "sprawl"; BOM settings accepted on install but skipped on uninstall; CRLF converted to LF; a "global"
  OpenCode install writes `.opencode/` into the current folder.
- Evidence: install.py:664, :1435. Upstream 0aa256f9, 35c63493, edc74052, d2c1592e, b4686ea4.
  Mixed CONFIRMED / PRESENT-BY-READING (sweep). **S.**

#### A43 (P2) MCP server edges
- `project_path` lets any client load any directory's graph (matters only for a shared HTTP server);
  the Host allowlist rejects bracketed IPv6 so an IPv6 loopback bind refuses every request; the mcp 2.x
  code path is never exercised (lock pins 1.29.0); a malformed learning-overlay entry crashes query
  rendering.
- Evidence: serve.py:1331-1338, :2216-2219; pyproject.toml:66. Upstream b9f95739, bf1e19dc.
  PRESENT-BY-READING / UNVERIFIED; overlay crash CONFIRMED by injection. **S.**

#### A44 (P2) Release pipeline hardening (same as upstream)
- Manual dispatch publishes from any branch (tag guard only on release events); build and OIDC publish
  share one job with `id-token: write`; actions pinned by mutable tags; CI has no `permissions:` block;
  publish does not run tests; a "<owner> - set at launch" placeholder remains.
- Evidence: .github/workflows/publish.yml, ci.yml. PRESENT-BY-READING. Fix: split jobs, restrict to
  tags, SHA-pin, `permissions: contents: read`, gate on tests. **S.** See D10.

#### A45 (P2) Community assignment depends on the Python hash seed
- Identical graphs gave 638 vs 626 communities with ~11k nodes moved; every CLI update renames hundreds
  of labels and rewrites outputs (hooks pin the seed, the CLI does not).
- Evidence: cluster.py:37-46. Upstream 27096817. CONFIRMED (sweep; canonicalising endpoints fixed it in
  a harness). Direct port. **S.** Borderline P1 for teams that commit sprawl-out/.

#### A46 (P2) Robustness and cache edge cases
- `extract --no-cluster` after deleting a file leaves dangling edges; a named pipe called `*.py` hangs
  the scan; a linked git worktree inside the repo is indexed twice; the Markdown cache hashes the body
  only, so new frontmatter leaves headings at old line numbers; the AST cache is keyed on package
  version only (grammar upgrades replay stale results); `build()` crashes on list-valued
  `source_file`/`file_type` or `nodes: null`; `merge-graphs` gives both inputs community 0 and drops
  hyperedges; plain projects get a full dated backup of the graph each day it changes, never cleaned;
  graph.json is pretty-printed (15.5 MB vs 12.1 MB); `watch` ignores .md-only changes, loads ignore
  rules once, mishandles moves; id normalisation strips combining marks (`दिन` and `दान` collide).
- Evidence: build.py:1460-1465; cache.py:386, :767-769; export.py:39-65; watch.py:1853-1858. Upstream
  c1f39954, fa76a1d5, 9c0e7f25, 0778755e, d94f0ed4, ac6d0810, 4e2e2327, ceff3e21, 978f87cb, d81c4a95,
  b022c346. Mostly CONFIRMED (sweep); watch items PRESENT-BY-READING. **S each.**

#### A47 (P2) Agent-facing small inaccuracies
- The skill's no-CLI fallback prints edges in walk order (possibly backwards); `sprawl benchmark`
  invents corpus size as nodes x 50 words (46-word fixture reported "650 words, 3.8x fewer tokens")
  and measures a different format than `query` prints.
- Evidence: skills/claude/references/query.md ~85-160 (edit the fragment); benchmark command. Upstream
  a5e71809. CONFIRMED / PRESENT-BY-READING (sweep). **S.**

#### A48 (P2) No sprawl identity in version, changelog and metadata
- CHANGELOG.md never mentions sprawl and links upstream releases; version 0.9.32 equals the upstream
  fork-point release (reads as graphify parity; also masks backported extractor fixes via the
  version-keyed cache); no tags or release doc; pyproject has no Homepage/Repository/Issues; README says
  development happens on `v8`; language counts disagree ("~40", "36", "25"); the `upstream` git remote
  points at the owner's frozen copy, so "sync from upstream" fetches nothing; ignored paths are tracked
  (docs/superpowers/, tests/fixtures/sprawl-out/cache); translations describe the old product.
- Evidence: CHANGELOG.md, pyproject.toml, README.md, `git remote -v`. CONFIRMED (read). **S.** See D6, D8.

#### A49 (P2) Test suite: environment-sensitive failures and a slow serial run
- FalkorDB integration tests fail (not skip) when any plain Redis answers on localhost:6379, because the
  guard only pings. The suite runs serially in roughly 17 minutes.
- Evidence: tests/test_falkordb_integration.py ~line 33. CONFIRMED. Fix: skip unless the graph module is
  present; adopt pytest-xdist with a serial marker; CI matrix 3.11-3.13 plus macOS. **S.**

---

## Decisions for the owner

- **D1. Catch-up strategy.** Options: keep cherry-picking selectively; file-level sync of the
  extraction engine plus behaviour ports elsewhere; or rebase sprawl's features onto upstream.
  **Recommend the file-level extraction sync plus behaviour ports** (Summary). It fixes the largest
  accuracy gap in one job and keeps sprawl's own features intact. Then repeat the sync periodically
  while extraction stays untouched in sprawl.
- **D2. Benchmarks (A10).** **Recommend deleting** BENCHMARKS.md, the README table and the 71.5x claim
  now, and later publishing only a small benchmark sprawl can rerun (e.g. whether `why` answers cite
  the right commits on three public repos).
- **D3. GPL dependency (A35).** **Recommend making python-igraph an optional extra**; the fallback layout
  already exists. Accepting it as mandatory is possible, but get advice first.
- **D4. Private material (A37).** The repo is public. **Recommend:** keep this audit unpushed; move docs/plan/ out of the
  public repo (private repo or ignored folder; note your audit/task-list workflow writes here, so ignore
  the folder rather than stop using it); scrub the private project name and home paths from code and
  tests. Rewrite history only if any file contains another party's confidential data; otherwise
  accept that history keeps it.
- **D5. Python floor.** **Recommend moving to Python 3.11 or later** at sync time: 3.10 is past end of
  life, upstream now needs 3.11.5, and pillow 13 (security floor) needs 3.11.
- **D6. Version number.** **Recommend 0.1.0 for the first sprawl release if `sprawl-graph` has never been
  published** (the last recorded state, from the launch task list, is unpublished; live state
  UNVERIFIED); otherwise 1.0.0. Either way, add "forked from Graphify 0.9.32" to the changelog. A bump
  is also needed so backported extractor fixes are not masked by the cache.
- **D7. Node-id changes from the sync (A23, ids).** Some mined intent is keyed on ids that will change.
  **Recommend writing a one-time old-to-new id map** rather than re-running paid excavation; the
  affected ids are a small minority (collisions, overloads, nested types).
- **D8. Branding and attribution (A36, A48).** **Recommend** removing Graphify logos and branded demos,
  adding a modification notice to NOTICE, linking Graphify-Labs/graphify in credits, dropping the
  book link, and pointing the `upstream` remote at Graphify-Labs/graphify. Legal review of trademark
  and notice wording is your call.
- **D9. LLM backend defaults (A32).** **Recommend** requiring explicit opt-in for Bedrock (it currently
  activates just because AWS_REGION is set), fixing thinking-block handling first, then moving the
  Claude default to a current model.
- **D10. Publishing safeguards (A44).** **Recommend** enabling required reviewers on the `pypi`
  environment in GitHub settings (outside the repo) before the first publish.
- **D11. `.yaml` reclassification.** The sync moves `.yaml/.yml` from documents (LLM pass) to code
  (offline). **Recommend accepting**: it removes LLM cost and data egress for config files.
- **D12. Query logging (A38a).** **Recommend keeping it off by default** and fixing the README; the
  `usage` counter will show nothing to normal users, so describe it as opt-in.

---

## What was not checked

- Nothing live except GitHub repo visibility (public): PyPI name ownership, Actions results, badge/link validity,
  published demo URL, CVE details (offline).
- No upstream code or tests were run, so no claim that upstream passes these fixtures or that the
  sync merges cleanly in behaviour (only textually).
- No real LLM calls: distillation, `--github`, `drift --fix`, synthesised `ask`, community labelling,
  claude-cli/codex-cli backends; model ids for gemini, kimi, openai, deepseek.
- No Windows or Linux host: UNC/SMB leak, GNU cpp include behaviour, PowerShell hooks, inotify.
- Languages not exercised in extraction: Ruby, Kotlin, Swift, Scala, C, C++, Objective-C, Dart, Elixir,
  Lua, Zig, PowerShell, Pascal, Verilog, Fortran (beyond reading), Julia, Terraform, Apex, Razor, Blade,
  Groovy, XAML. scip/mcp ingest, pg_introspect against a real database.
- Modules essentially not audited: analyze.py, report.py, validate.py, semantic_cleanup.py,
  diagnostics.py, manifest_ingest.py, reflect.py, callflow_html and tree_html behaviour (escaping only),
  biography rendering in a browser.
- Most of upstream's ~1,100 non-security fix commits outside the extraction unit were not reviewed
  individually; security coverage was keyword, changelog and threat-table based.
- MCP HTTP request-size and session limits; DNS-rebinding window in the SSRF guard (code identical
  to upstream); Mermaid `securityLevel: 'loose'` in callflow export not tested in a browser.
- Live `watch` observer and installed git hooks end to end (hook logic was driven through the same
  Python entry points); peak memory; a full performance comparison against upstream.
- Licences of dependencies other than igraph; vendored JS licence texts.

## Test-suite result

Run for this audit on a scratch copy of the working tree (including the uncommitted WebGL work),
Python 3.12, sanitised environment and throwaway HOME: **2 failed, 5,175 passed, 11 skipped in 11m48s.**
Both failures are in tests/test_falkordb_integration.py and are environmental: something on this Mac
answers on localhost:6379 as plain Redis without the graph module, and the test's skip guard only pings
(A49). No product test failed. The strategy sweep's earlier run gave the same result in 17 minutes.

Note: the suite stays green while A1-A8 reproduce, so none of those behaviours is pinned by a test
("incremental equals full", "direction survives reload", "callers visible over MCP" are all missing).

---

## Feature suggestions, enhancements & upgrades

- **"Incremental equals full rebuild" equivalence test** as the standing guard for A1/A19/A20, plus
  upstream's incremental test files used as a spec.
- **MCP `affected` tool and `seeds` on `query_graph`** (upstream ea580f7a, 4545e731) so agents can ask
  for blast radius directly.
- **Direction-aware answers everywhere:** "who calls X" intent in `ask`, path confidence equal to the
  weakest hop, direction-respecting paths by default (upstream 0068826a, 193c9f36, 94ebee18).
- **One symbol resolver for explain/path/affected/MCP** with `file::Symbol`, dotted names, node ids and
  distinct exit codes for ambiguous vs missing.
- **Rank source above tests and docs** in answers (upstream a50ad2b4).
- **Markdown section text in answers** (`get_section`, upstream 0391b037) and an **import-cycles
  command** (867fff72), useful once A22 is fixed.
- **Skip extraction when no inputs changed** on the hook path (a8455773), after A1.
- **Refuse dedup-driven graph shrink unless accepted, and report merged ids** (daee93f7, e7bf2adb).
- **Warn when most of a corpus has no extractor** (918b4b75).
- **`schema_version` and producing version in graph.json** so old graphs are detected, not misread.
- **Compact graph.json** (ceff3e21) and cleanup of old daily backups.
- **Per-project language overrides** (upstream rcfile) and **Markdown code-span to symbol links**, which
  directly feed sprawl's intent features; both arrive with the sync.
- **JSX render edges and interface-to-implementation dispatch** (arrive with the sync).
- **Intent-specific:** wire the existing strong redactor into extraction and history prompts; carry
  intent through forced rebuilds and id changes (id map); let `drift` anchor records without an LLM so
  offline users get value; mark offline `why`/`ask` answers clearly as source-derived.
- **Claude prompt caching of the system prompt** (e0736ac6) to cut excavation cost; an explicit
  `backend=none` switch.
- **Stale-skill refresh after upgrade** and backup of a user-edited SKILL.md (8ae98784, 4d8cb4c8).
- **Release hygiene upgrades:** RELEASING.md, tags, a sprawl changelog section, publish gated on tests,
  CI matrix (3.11-3.13, macOS) with parallel tests, CONTRIBUTING.md with invariants ("never overwrite
  good state with partial output", "never present inference as fact"), refreshed SECURITY.md.
- **Dependency upgrades:** anyio >= 4.14.2, pillow >= 13.0 (3.11+), pypdf >= 6.21.4, refreshed lock,
  blocking pip-audit; exercise the mcp 2.x path in CI.
- **A small, rerunnable benchmark of sprawl's own claim** (history-intent accuracy on public repos) to
  replace the inherited numbers.
- **Optional platform additions on demand only:** MiniMax Code, native Pi guard extension, Gemini
  extension manifest (upstream has them; add only if users ask).
