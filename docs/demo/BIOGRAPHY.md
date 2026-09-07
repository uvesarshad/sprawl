# agent-a0e1a70b3d3cab780 — a biography

> 1,362 commits · 199 authors · 5.2 months old · 12,755 nodes · 27,818 edges · 622 regions · 637 scar commits
> 2026-04-03 → 2026-09-07
> https://github.com/uvesarshad/graphify

*Commits above are counted with `git log --no-merges` — a merge commit itself is never counted, only the commits merged into it.*

*This repository's top-level directory was renamed from graphify/ to sprawl/ on 2026-08-09 (commit cb9704bca) — any graphify/ path or name in the history below predates that rename and is not a typo.*

*This checkout's own origin remote could not be resolved, so commit and PR links below point at its upstream remote instead — a different repository. Commits made in this checkout since it last diverged from that remote may not be reachable there; a citation whose commit is not found on it renders as plain text rather than a broken link.*

*This biography is one part of a larger generated doc set — see [the sprawl-out front door](index.html) for every artifact `sprawl-out/` holds.*

Start here: this document is a generated, narrated tour of this repository's git history — its riskiest files, the eras its work fell into, and the one file everything else depends on — assembled automatically by sprawl, not written by hand. Short on time? Skim the "Eras" section for the shape of the project's history, then jump to "the most scarred code" and "the load-bearing hack" for where the risk concentrates; "the graveyard" section covers what was tried and did not survive. Every claim below cites the commit it came from, so treat it as a starting point for your own reading, not a verdict.

sprawl is a tool that mines a codebase's git history and a graph of its code, then writes up what it finds. This is sprawl's biography of agent-a0e1a70b3d3cab780. A repository biography is what a codebase's git history says about itself when someone reads all of it at once. Every claim below was derived from two things and nothing else: the full commit log, and a graph of the code built by parsing the source — no opinions, no interviews. Every claim carries its source and how confident sprawl is in it, and where it rests on a specific commit, the commit is cited next to it so you can check the work.

sprawl read 330 of its files back through git. Across the repository's whole commit history, there are 637 commits whose message reads like a fix, a revert or a regression. 40 of those files also carry a written incident: what actually went wrong, and the commit that proves it.

199 distinct names appear as commit authors in this history, but 133 of them appear on exactly one commit. A tail like that is ordinary in an open-source project, and it is also what a history imported, forked or squashed in from somewhere else looks like — either way, the headline number counts names in the log, not people working on this today. This page counts authors, not credit — the busiest name in a log is not reliably who started the project, so none is singled out here.

## In 60 seconds

- **Oldest surviving code:** `tests/test_extract.py` — first touched 2026-04-03, 5.2 months ago.
- **Most scarred:** `sprawl/cli.py` — 119 of its commits read as a fix or a revert, and 8 of them are written up below.
- **The file to be careful with:** `sprawl/exporters/biography.py`. It changes more often than almost anything else here (a churn score of 0.61, where 1.00 is the most-changed file in the repository), 1,771 other parts of the graph connect to it, so a change here reaches a long way, and the excavation recorded 6 traps to watch for in it.
- **Buried:** 11 approaches tried and gone — 6 deleted, 4 abandoned approaches, 1 revert.
- **9 eras** of sustained work, 2026-04-03 to 2026-09-07, across 1,362 commits.

## The map

A *region* is a cluster of files and symbols that reference each other far more than they reference the rest of the codebase — sprawl found them in the graph, nobody drew them by hand. The HTML biography draws 140 of them as circles sized by how much code they hold, shaded red where the churn and scars are worst. The ten largest:

| Region | Nodes | |
| --- | ---: | --- |
| tests | 609 | `████████████████████` |
| tests/test\_biography.py | 359 | `████████████` |
| tests/test\_languages.py | 312 | `██████████` |
| tests/test\_detect.py | 292 | `██████████` |
| sprawl/exporters/biography.py | 260 | `█████████` |
| tests/test\_webgl\_html.py | 254 | `████████` |
| tests/test\_extract.py | 217 | `███████` |
| sprawl/extractors | 151 | `█████` |
| tests/test\_export.py | 143 | `█████` |
| sprawl/install.py | 142 | `█████` |

*Showing the 140 largest of 622 regions. 6 vendored/generated regions are on the map but excluded from the largest-regions ranking below.*

## 1. The oldest code still standing

Paths whose first commit is the furthest back and that are still in the tree today. A rename (git's own -M detection, run once for the whole history) is followed back to the file's original creation rather than dated from its latest name; a rename below git's own similarity threshold is the one case this can still miss.

### test\_extract.py

`tests/test_extract.py`

- First touched **2026-04-03** (5.2 months ago), 64 commits since
- Test suite for the extraction pipeline (collect\_files, extract, and the per-language extractors like extract\_python/extract\_bash/extract\_json), covering node-id generation, cross-file call/import resolution, and…
- *Why it exists:* Grew alongside extract.py as a regression net for a pipeline that repeatedly leaked absolute/machine-specific paths and fabricated or dropped cross-file edges; each fix shipped with a dedicated test pinning the exact failure mode.
- That first commit: *feat: core pipeline* — [`77966a762`](https://github.com/uvesarshad/graphify/commit/77966a76225725c1b492c9ac9ad77949f656c504) · 2026-04-03

### test\_detect.py

`tests/test_detect.py`

- First touched **2026-04-03** (5.2 months ago), 56 commits since
- Regression-test suite for the file-discovery module (detect.py): file classification, ignore-file resolution (.gitignore/.graphifyignore/.git/info/exclude), sensitive-file filtering, directory…
- *Why it exists:* The discovery layer repeatedly caused files to vanish or ballooned graphs with zero trace in the output, so tests were added to surface every skip/prune decision and pin the fix so it can't silently regress.
- Arrived in the same commit as `tests/test_extract.py` — [`77966a762`](https://github.com/uvesarshad/graphify/commit/77966a76225725c1b492c9ac9ad77949f656c504) · 2026-04-03

### test\_build.py

`tests/test_build.py`

- First touched **2026-04-03** (5.2 months ago), 36 commits since
- Regression-test suite for the extraction-JSON-to-networkx-graph build pipeline (build\_from\_json/build/build\_merge and related helpers), pinning node/edge canonicalization, id/alias resolution, ghost-node merging…
- *Why it exists:* Almost every commit in this file's history adds a targeted regression test alongside a fix to build.py, so the suite functions as the pinned record of every merge/id/canonicalization edge case that once broke in production.
- Arrived in the same commit as `tests/test_extract.py` — [`77966a762`](https://github.com/uvesarshad/graphify/commit/77966a76225725c1b492c9ac9ad77949f656c504) · 2026-04-03

### test\_export.py

`tests/test_export.py`

- First touched **2026-04-03** (5.2 months ago), 26 commits since
- Test suite exercising every graph export format (json, cypher, graphml, html, canvas, obsidian) plus the export module's write-safety guards (shrink protection, vault-backup, filename dedup).
- *Why it exists:* Created alongside the export module to lock in file-writing behavior; grew a large regression-test layer as exporters were found to crash, corrupt, or unsafely overwrite user data in the wild.
- Arrived in the same commit as `tests/test_extract.py` — [`77966a762`](https://github.com/uvesarshad/graphify/commit/77966a76225725c1b492c9ac9ad77949f656c504) · 2026-04-03

### sprawl/cluster.py

`sprawl/cluster.py`

- First touched **2026-04-03** (5.2 months ago), 18 commits since
- Community detection on NetworkX graphs. Uses Leiden (graspologic) if available, falls back to Louvain (networkx). Splits oversized communities. Returns cohesion scores.
- Arrived in the same commit as `tests/test_extract.py` — [`77966a762`](https://github.com/uvesarshad/graphify/commit/77966a76225725c1b492c9ac9ad77949f656c504) · 2026-04-03

### test\_analyze.py

`tests/test_analyze.py`

- First touched **2026-04-03** (5.2 months ago), 13 commits since
- Test suite for analyze.py, covering god-node ranking, surprising-connection scoring, JSON-key noise filtering, import-cycle detection, and suggested-question gap counting.
- *Why it exists:* Created alongside the core extraction/build/cluster/analyze/report pipeline to give the analysis layer (god nodes, surprising connections, concept detection) automated coverage.
- Arrived in the same commit as `tests/test_extract.py` — [`77966a762`](https://github.com/uvesarshad/graphify/commit/77966a76225725c1b492c9ac9ad77949f656c504) · 2026-04-03

### README.md

`README.md`

- First touched **2026-04-03** (5.2 months ago), 259 commits since
- No narrative excavated for this file yet.
- Arrived in the same commit as `tests/test_extract.py` — [`77966a762`](https://github.com/uvesarshad/graphify/commit/77966a76225725c1b492c9ac9ad77949f656c504) · 2026-04-03

### sprawl/build.py

`sprawl/build.py`

- First touched **2026-04-03** (5.2 months ago), 86 commits since
- No module docstring; defines 14 functions.
- Arrived in the same commit as `tests/test_extract.py` — [`77966a762`](https://github.com/uvesarshad/graphify/commit/77966a76225725c1b492c9ac9ad77949f656c504) · 2026-04-03

## 2. The most scarred code in the repo

Ranked by how many of a file's commits were fixes, reverts or regressions — then by whether its recorded incidents are actually worth reading. Every narrative below carries the commit that proves it. The scar-commit count counts commits; the narrated count is how many of them the excavation could describe. Excavation keeps at most 8 narrated incidents per file no matter how many scar commits it has, so "8 of N" is common and the 8 is that fixed ceiling, not a rendering choice — a file with fewer than 8 scar commits shows its real, smaller count instead. Each one also carries a confidence tag: EXTRACTED means the commit message or diff says so directly; INFERRED means it is a reasonable read of what the diff does, with nothing written down.

### cli.py

`sprawl/cli.py` — **119 scar commits** · 8 of 119 narrated incidents · churn 0.92

Split out of \_\_main\_\_.main() specifically to shrink that entry module; kept as a separate file so the install/platform dispatch in \_\_main\_\_ stays small while every non-install subcommand lives here.

- a flag-less extract after a prior --no-gitignore run silently reset the persisted setting back to True, making git-ignored code reappear/disappear inconsistently — a recurrence of the exact bug the flag was added to fix.  
  [`caa6f9edb`](https://github.com/uvesarshad/graphify/commit/caa6f9edb93938abb3841dd2239c1ada6c2915a4) · 2026-07-18 · EXTRACTED
- build\_merge pruning matched deleted-file paths in only one form (absolute vs relative), so when no root was passed a deleted file's absolute-path nodes slipped past the prune set and its graph data survived silently.  
  [`6a5676305`](https://github.com/uvesarshad/graphify/commit/6a56763051b7b3a7b95358b92fe19e227bdb8bbd) · 2026-07-20 · EXTRACTED
- caller/relation listings printed the callee's own def line as if it were the precise call-site citation, and query results were degree-ordered so the seed symbol itself could be silently truncated out of its own answer.  
  [`1fbc62327`](https://github.com/uvesarshad/graphify/commit/1fbc623271937d7753ea3b6b80e559bd3a473668) · 2026-07-21 · EXTRACTED
- a --no-label run's placeholder "Community N" labels were persisted to the labels sidecar and then treated as fresh on every later run, permanently blocking real label generation until a self-heal fix.  
  [`87c870495`](https://github.com/uvesarshad/graphify/commit/87c870495fad4743484349de78d3de52ef9dd49b) · 2026-07-21 · EXTRACTED

<details><summary>4 more recorded incidents</summary>

- stale-source pruning compared macOS NFD filenames to graph source\_file entries with a raw string test, so accented live files were misclassified as deleted and pruned from the graph.  
  [`2f78439ff`](https://github.com/uvesarshad/graphify/commit/2f78439ffd526bb05dd3d3c58eb237e8f916a527) · 2026-07-27 · EXTRACTED
- path ran shortest\_path over a hash-seeded undirected view so equal-length routes varied nondeterministically between runs, and rendered a relation collapsed from parallel edges that the traversed pair didn't actually carry.  
  [`b194301c0`](https://github.com/uvesarshad/graphify/commit/b194301c05f4528aa0ba11140deb59d55546b482) · 2026-07-21 · EXTRACTED
- extract --out anchored source\_file relativization to the output dir instead of the scan root, collapsing ~120k nodes' source\_file to bare filenames (0% resolvable back to disk) and hitting a Windows cross-drive path…  
  [`be80ee82d`](https://github.com/uvesarshad/graphify/commit/be80ee82d5e83e9bfe8e3f19eb146e214a142b45) · 2026-07-16 · EXTRACTED
- extract --out wrote semantic-cache recovery checkpoints under the source corpus while reads consulted the --out dir, creating a stray graphify-out/ in the analyzed tree and forcing interrupted extractions to re-run…  
  [`08166306b`](https://github.com/uvesarshad/graphify/commit/08166306bab783634c251dc2c252afff89fcdfd8) · 2026-07-18 · EXTRACTED

</details>

### serve.py

`sprawl/serve.py` — **44 scar commits** · 8 of 44 narrated incidents · churn 0.79

Exists to let a coding agent query a prebuilt code graph (find nodes, traverse relationships, ask questions) over the MCP protocol instead of reading graph.json directly, later extended to Streamable HTTP so one process can serve…

- An ambiguous symbol name (e.g. two workspaces each defining the same identifier) silently resolved to whichever file happened to come first in graph iteration order, presenting one arbitrary answer with no indication a tie was broken.  
  [`2ca565ac1`](https://github.com/uvesarshad/graphify/commit/2ca565ac1ad21d6647939943bfd7b1d186f6e0ee) · 2026-07-29 · EXTRACTED
- Version lookups used the module name instead of the actual installed PyPI distribution name, which would have silently fallen back to 'unknown'/'0' and broken --version, the upgrade nudge, cache namespacing, and the MCP…  
  `25d35b90b` · 2026-08-22 · EXTRACTED
- Forcing a directed graph on query to fix reversed edge rendering was tried and reverted: it made G.neighbors() return successors only, causing a recall regression where seeding on a leaf/sink node found zero neighbors.  
  [`4ace95182`](https://github.com/uvesarshad/graphify/commit/4ace95182bdecd65961df876643bf81e57a24cc2) · 2026-07-21 · EXTRACTED
- An unpinned mcp dependency resolving to the 2.0 release, which removed the low-level decorator API the server was built on, crashed the server outright at startup.  
  [`50008cdf3`](https://github.com/uvesarshad/graphify/commit/50008cdf361ecd813aacde2bf479f93ea6b53d9a) · 2026-07-29 · EXTRACTED

<details><summary>4 more recorded incidents</summary>

- Both BFS and DFS traversals only recorded an edge when it discovered a new node, so query rendered a traversal tree and silently dropped real edges between two seeds or two hubs.  
  [`875c7df8f`](https://github.com/uvesarshad/graphify/commit/875c7df8f6593a5d4fea654a7ff801b9f71e2ffc) · 2026-07-31 · EXTRACTED
- An exactly-typed punctuated label (e.g. 'blockStream.ts') failed to resolve via explain/get\_neighbors even though path and query found the same string, because the query was tokenized differently than the stored norm\_label.  
  [`d1d1f412b`](https://github.com/uvesarshad/graphify/commit/d1d1f412b2826fbce216fb957c417049dd61fde7) · 2026-07-06 · EXTRACTED
- graphify path's shortest\_path ran over a hash-seeded undirected view, so among equal-length paths the chosen route varied by process, and hop labels showed an arbitrarily-collapsed edge relation instead of the real one.  
  [`b194301c0`](https://github.com/uvesarshad/graphify/commit/b194301c05f4528aa0ba11140deb59d55546b482) · 2026-07-21 · EXTRACTED
- Exception clauses were ordered broader-before-narrower, so json.JSONDecodeError (a ValueError subclass) always matched the generic handler first, making the intended 'graph.json is corrupted, re-run to rebuild' message dead code.  
  [`b890ca659`](https://github.com/uvesarshad/graphify/commit/b890ca659011587ecbe22c8ed1c83571b2a85b18) · 2026-07-19 · EXTRACTED

</details>

### test\_extract.py

`tests/test_extract.py` — **42 scar commits** · 7 of 42 narrated incidents · churn 0.77

See the oldest surviving code section above — "Grew alongside extract.py as a regression net for a pipeline that repeatedly leaked absolute/machine-specific paths and fabricated or…"

*1 commit behind this file's scar count is already narrated in full above, under sprawl/cli.py — shown here as a count, not reprinted.*

- A second leak class: node ids in edge endpoints (raw\_calls caller ids, bash source/entry edges) still carried absolute-path slugs even after prior fixes, requiring a general backstop that learns and rewrites every leaked id.  
  [`f67113361`](https://github.com/uvesarshad/graphify/commit/f67113361b99500f2cbd36e36ea6e7a60ba74da3) · 2026-07-28 · EXTRACTED
- The 0.9.0 node-id scheme keyed on immediate-parent-dir + filename, so same-named files in different directories (e.g. two README.md) collided into one last-writer-wins node and silently dropped graph content; required a…  
  [`b46634ef7`](https://github.com/uvesarshad/graphify/commit/b46634ef7aeb1668af68e10a1b0f658051bf5ac2) · 2026-06-28 · EXTRACTED
- Out-of-root import/include edge targets (e.g. C \#include reaching outside the scan root) baked the absolute scan path, including the OS username, into edge target ids because only nodes, not edges, had a canonicalization fallback.  
  [`4d9d64b22`](https://github.com/uvesarshad/graphify/commit/4d9d64b2288fed6612ce7393d289b5f96d45a433) · 2026-07-28 · EXTRACTED
- source "${VAR}/lib/x.sh" baked the literal unexpanded ${VAR} text into the resolved node id, so shared shell libraries looked orphaned/dangling and were dropped or misplaced into separate communities by the graph builder.  
  [`0019fc4d9`](https://github.com/uvesarshad/graphify/commit/0019fc4d902f4ba8d1df441ca16f51ba293aba93) · 2026-07-23 · EXTRACTED

<details><summary>3 more recorded incidents</summary>

- .m files were force-parsed through the Objective-C tree-sitter grammar unconditionally; feeding real MATLAB source to it produced parse errors and garbage nodes/edges rather than being skipped.  
  [`733ad0885`](https://github.com/uvesarshad/graphify/commit/733ad08852267c02a08ffadc82f6de31d09096f1) · 2026-07-07 · EXTRACTED
- The cross-file call resolver's ambiguous-name guard bailed on ANY 2+ same-named definitions, so a single same-named test mock could erase the real call graph entirely (a reported 76-stub Pester suite wiped all calls).  
  [`bee384981`](https://github.com/uvesarshad/graphify/commit/bee3849810fb10853ac736f772cc15f8efaf580e) · 2026-06-30 · EXTRACTED
- JS/TS cross-file calls resolved to any same-named symbol repo-wide even with no import between caller and callee, fabricating phantom cross-package dependencies in a 14-package monorepo.  
  [`62b8eb141`](https://github.com/uvesarshad/graphify/commit/62b8eb14162133ebe5b5338694570e3ca3d37677) · 2026-07-04 · EXTRACTED

</details>

### test\_detect.py

`tests/test_detect.py` — **41 scar commits** · 8 of 41 narrated incidents · churn 0.75

Already shown above — "The discovery layer repeatedly caused files to vanish or ballooned graphs with zero trace in the output, so tests were added to surface…"

- Directories literally named env/.env/\*\_env were pruned as Python virtualenvs with zero trace, silently deleting real source trees (e.g. verification-tool projects) that happened to share those names.  
  [`db410d0d0`](https://github.com/uvesarshad/graphify/commit/db410d0d09ff804f3b1d955f0436a45de9b6831a) · 2026-07-20 · EXTRACTED
- The sensitive-file heuristic over-matched, silently dropping legitimate prose docs and real source like google/oauth2/service\_account.py, while simultaneously missing actual secret files such as .npmrc and .pypirc.  
  [`36b5e770e`](https://github.com/uvesarshad/graphify/commit/36b5e770eb565c22c76483065a259bd2bbcb2279) · 2026-07-22 · EXTRACTED
- detect() never read .git/info/exclude, so it walked into nested git-worktree copies and one real repo's graph exploded from 9.4k nodes/10MB to 210k nodes/311MB, ~77% duplicate.  
  [`5f57c46b9`](https://github.com/uvesarshad/graphify/commit/5f57c46b92336ffc03792831bbc72542ca3b27e3) · 2026-07-12 · EXTRACTED
- A bare snapshots/ dir was pruned as a Jest/Vitest artifact and killed a legitimate Rails app/services/snapshots/ code namespace; the sensitive-file filter also silently dropped source files like device\_token.rb on a bare keyword hit.  
  [`912d832a6`](https://github.com/uvesarshad/graphify/commit/912d832a6036c37d9b22687648fa7ff291912552) · 2026-07-06 · EXTRACTED

<details><summary>4 more recorded incidents</summary>

- os.walk had no onerror handler, so a transient PermissionError or a directory deleted mid-walk silently dropped that whole subtree with no log or error, producing a silently partial graph.json.  
  [`d2d1f68ff`](https://github.com/uvesarshad/graphify/commit/d2d1f68ff9dc405bf31f65fa2ded17afc71b5a10) · 2026-07-09 · EXTRACTED
- Nested .gitignore patterns were matched against root-relative paths instead of their own subtree, so a bare \* auto-written by the hypothesis library into .hypothesis/.gitignore made detect() return 0 files for an entire real repo.  
  [`fb4d45226`](https://github.com/uvesarshad/graphify/commit/fb4d45226e9ac3e7103c5f413d31b71c0f7de741) · 2026-07-14 · EXTRACTED
- A single unrelated ! negation rule in .graphifyignore set a blanket flag that disabled directory pruning for every ignored directory, making the walk descend the entire tree on large repos.  
  [PR #1276](https://github.com/Graphify-Labs/graphify/pull/1276) · [`e8ab8f417`](https://github.com/uvesarshad/graphify/commit/e8ab8f417296ea989527e4eeb39ec41b9d554cda) · 2026-06-11 · EXTRACTED
- coverage/ was an unconditional skip-dir, so any repo where "coverage" was a legitimate package name lost the whole package from the graph with no warning and no entry in the report.  
  [`1cdbf48c5`](https://github.com/uvesarshad/graphify/commit/1cdbf48c577703862040d41cc83f37511cae6116) · 2026-07-31 · EXTRACTED

</details>

### test\_languages.py

`tests/test_languages.py` — **41 scar commits** · 8 of 41 narrated incidents · churn 0.78

Nearly every commit pairs a fix for a specific silently-dropped node/edge in one extractor with a new regression test guarding that exact case, suggesting the suite exists primarily to catch extractors that parse without…

- Swift import edges pointed at bare module ids with no backing node, so build.py's pruning step silently dropped 100% of Swift imports until module anchor nodes were synthesized.  
  [`adb52a1ea`](https://github.com/uvesarshad/graphify/commit/adb52a1ea0b65854158e49f9788b91ef4c8d97fc) · 2026-06-16 · EXTRACTED
- Java generic parent types (extends Base\<T\>) were silently skipped by the inheritance extractor because it only matched bare type identifiers, not generic\_type nodes.  
  [`1f3f1c1ca`](https://github.com/uvesarshad/graphify/commit/1f3f1c1ca68f5dd15befbae247fc07552c592be4) · 2026-06-28 · EXTRACTED
- A detailed bug report found the Objective-C extractor silently dropping roughly 60% of code-level relationships (calls, dot-syntax property access, generic property types, class-method labeling) due to grammar-shape mismatches.  
  [`8994b5500`](https://github.com/uvesarshad/graphify/commit/8994b5500c9ff1e4d2314cb78abfce56f524a215) · 2026-06-26 · EXTRACTED
- NS\_ASSUME\_NONNULL\_BEGIN placed before an @interface caused tree-sitter-objc to fail parsing the interface entirely (swallowed into ERROR nodes), so annotated ObjC headers produced no class node at all.  
  [`1652dadd6`](https://github.com/uvesarshad/graphify/commit/1652dadd60809e9d8505bdcc39d949acf031e664) · 2026-06-29 · EXTRACTED

<details><summary>4 more recorded incidents</summary>

- Java enum and @interface (annotation) declarations were never modeled as type nodes, so fields typed as an enum or classes annotated with a project annotation referenced dangling, node-less targets.  
  [`940cb53f4`](https://github.com/uvesarshad/graphify/commit/940cb53f4d69bd42be9e499f4f3c3216825d5b62) · 2026-06-28 · EXTRACTED
- Nested classes/objects/traits across ~19 languages had their contains edge hard-coded to source from the file node instead of the enclosing type, breaking the containment tree for any nested type.  
  [`f1405dd7c`](https://github.com/uvesarshad/graphify/commit/f1405dd7c113c452c0ca16c6bf1debda33a967aa) · 2026-07-20 · EXTRACTED
- A class declared in a header and defined in its implementation file fragmented into two separate graph nodes, tripping single-definition guards and cascading into missing header/impl and cross-file linkage.  
  [`3bc3feed5`](https://github.com/uvesarshad/graphify/commit/3bc3feed545d635a8eec0472109966b05a955636) · 2026-06-30 · EXTRACTED
- Kotlin's reference extractor had no builtin/stdlib type filter, so ubiquitous types like String/Int were emitted as real graph nodes/edges, merging unrelated files into the same cluster community.  
  [`5c0a04c99`](https://github.com/uvesarshad/graphify/commit/5c0a04c9917406d09468fcdb87d9ec15ef6b04d7) · 2026-07-14 · EXTRACTED

</details>

### test\_build.py

`tests/test_build.py` — **28 scar commits** · 6 of 28 narrated incidents · churn 0.66

Already shown above — "Almost every commit in this file's history adds a targeted regression test alongside a fix to build.py, so the suite functions as the…"

*2 commits behind this file's scar count are already narrated in full above, under sprawl/exporters/biography.py, tests/test\_extract.py — shown here as a count, not reprinted.*

- build\_merge defaulted to undirected regardless of the graph it had just loaded, so every incremental update through the merge path silently downgraded a directed graph to undirected.  
  [`e8436b411`](https://github.com/uvesarshad/graphify/commit/e8436b411e9d8ba6ba003e6508b67ca9da9c8c65) · 2026-08-01 · EXTRACTED
- Ghost-node merge iterated a Python set, so the 'canonical' survivor for a colliding node key was chosen by per-process hash-randomization order — rebuilding identical extraction JSON in a fresh process could silently pick a…  
  [`29a6954f9`](https://github.com/uvesarshad/graphify/commit/29a6954f91560352f9f89a0c98f868b3e8631b6b) · 2026-07-09 · EXTRACTED
- The ghost-duplicate merge keyed on bare basename plus label instead of the full source\_file, so unrelated nodes from different directories sharing a common filename (index.md, README.md) were silently merged onto one survivor…  
  [`cdeba1dcb`](https://github.com/uvesarshad/graphify/commit/cdeba1dcb7837a7478fc891a185ae073acc15daf) · 2026-07-21 · EXTRACTED
- validate\_extraction raised an uncaught TypeError on a non-hashable node id or edge endpoint (e.g. malformed LLM JSON emitting a list-valued id), aborting the entire build and losing an otherwise-complete extraction of a large corpus.  
  [`2c7cbb653`](https://github.com/uvesarshad/graphify/commit/2c7cbb653051ad11637ebfb0719c3d11ae92a1ac) · 2026-06-24 · EXTRACTED

<details><summary>2 more recorded incidents</summary>

- Node/edge ownership keyed on source\_file alone meant a semantic-only re-extract deleted a document's AST headings, and a full code rebuild deleted document AST nodes, because the two extraction tiers weren't tracked separately.  
  [`97656fae2`](https://github.com/uvesarshad/graphify/commit/97656fae2d3ba04eddbd29d5432c18f7eabb5772) · 2026-08-01 · EXTRACTED
- An unresolved Python import resolved by bare stem onto an unrelated same-named TypeScript file, welding a polyglot repo's two language halves together and making that file the \#1 reported god node (~90x inflated betweenness) in…  
  [`bdc6e531a`](https://github.com/uvesarshad/graphify/commit/bdc6e531a6063750be9e02e7d7dd56007bed7625) · 2026-07-10 · EXTRACTED

</details>

### test\_watch.py

`tests/test_watch.py` — **27 scar commits** · 8 of 27 narrated incidents · churn 0.68

Exists to pin regression tests against watch.py's incremental rebuild path, which has repeatedly been the source of silent node/edge/hyperedge data loss (deleted-vs-excluded confusion, tier ownership, stale labels).

- The post-commit hook's rebuild silently failed to persist node pruning after delete-only commits because the shrink-guard refused to overwrite a larger existing graph.json with the correctly-smaller one, requiring manual --force to recover.  
  [PR #1000](https://github.com/Graphify-Labs/graphify/pull/1000) · [`6fba4e459`](https://github.com/uvesarshad/graphify/commit/6fba4e4594f25c1d408d0f039a1fb97656f27217) · 2026-05-24 · EXTRACTED
- A full graphify update evicted every edge belonging to a re-extracted source, including LLM semantic edges the AST pass cannot regenerate, silently losing them while their concept nodes survived.  
  [`4ac5f07e8`](https://github.com/uvesarshad/graphify/commit/4ac5f07e88334d0b9f040fa7ac745e3e0bb117bb) · 2026-07-14 · EXTRACTED
- Doc-sourced hyperedges were permanently lost on the first graphify update after a full build, even on a no-op run, because full updates treated every corpus file as rebuilt and evicted hyperedges the AST pass could never regenerate.  
  [`51b15a9ff`](https://github.com/uvesarshad/graphify/commit/51b15a9ff1833abee9506f96611aea956d3adc0b) · 2026-07-10 · EXTRACTED
- \_rebuild\_code stripped community\_name labels back out of graph.json on every incremental rebuild because it never forwarded community\_labels to to\_json, regressing labels a prior cluster-only pass had written.  
  [`961b78e57`](https://github.com/uvesarshad/graphify/commit/961b78e57a10e9c5bb98421ff3e45b40be73542b) · 2026-07-13 · INFERRED

<details><summary>4 more recorded incidents</summary>

- Upgrading to merged-.gitignore scan semantics silently evicted 655 nodes from a deliberately-built, gitignored docs directory whose files had been present the whole time, and the rebuild reported success.  
  [`591da764a`](https://github.com/uvesarshad/graphify/commit/591da764a18db9c558de627accd61a61b32bc23e) · 2026-07-12 · EXTRACTED
- Reusing community labels across re-clustering mislabeled 162 communities in a real graph after adding ~3.5k nodes (e.g. an auth namespace labeled with unrelated SQL text); node/edge data stayed correct so nothing failed loudly…  
  [`6d42c48f4`](https://github.com/uvesarshad/graphify/commit/6d42c48f4de6773970982b332c1acbc92016ff6a) · 2026-07-26 · EXTRACTED
- A no-op incremental --no-cluster update could overwrite graph.json with an empty changed-file subset, wiping the graph.  
  [PR #1350](https://github.com/Graphify-Labs/graphify/pull/1350) · [`a16b3e1b4`](https://github.com/uvesarshad/graphify/commit/a16b3e1b452c0d24c3032037a223ef032b1c2196) · 2026-06-17 · EXTRACTED
- Path normalization collapsed gdoc://x to gdoc:/x on write, so the literal "://" remote-source guard missed it on the second graphify update, evicting the node as if its source had disappeared from disk.  
  [`f6974eae7`](https://github.com/uvesarshad/graphify/commit/f6974eae7c0d92bad21d103334e61c6a11f263f6) · 2026-07-20 · EXTRACTED

</details>

### test\_js\_import\_resolution.py

`tests/test_js_import_resolution.py` — **12 scar commits** · 8 of 12 narrated incidents · churn 0.51

Added alongside the initial v8 'affected' and import-resolution feature to lock in correct behavior for JS/TS import-graph edges as that resolver was built out.

- TypeScript 5.0 array-form tsconfig 'extends' raised AttributeError inside alias resolution, and the catch-all error handler silently skipped every file in the repo that used a path-aliased import, yielding an empty/degraded graph.  
  [PR #1017](https://github.com/Graphify-Labs/graphify/pull/1017) · [`336652779`](https://github.com/uvesarshad/graphify/commit/336652779b61abe8ea922622422bbcd0dfbc6aac) · 2026-05-26 · EXTRACTED
- pnpm-workspace.yaml with 'packages: - .' crashed extraction on every JS/TS file with IndexError on Python 3.10, producing zero nodes; fixed and regression-tested.  
  [`d4e1d4b55`](https://github.com/uvesarshad/graphify/commit/d4e1d4b55305414a18ba0a8ab0ffdc07d5149b4b) · 2026-05-30 · EXTRACTED
- tsconfig path aliases were resolved relative to the tsconfig's directory instead of baseUrl, silently dropping aliased import edges; on a real ~960-file NestJS repo this recovered only 1 of 18 real importers of a class before the fix.  
  [PR #1269](https://github.com/Graphify-Labs/graphify/pull/1269) · [`ec04152a9`](https://github.com/uvesarshad/graphify/commit/ec04152a90a0d7ffd2f6cdfd6e0781eba28d2fb2) · 2026-06-11 · EXTRACTED
- The barrel re-export chain resolver used last-write-wins keying, so a barrel re-exporting the same local name from two modules fabricated a wrong edge onto whichever module was learned last.  
  [`e7ad693b5`](https://github.com/uvesarshad/graphify/commit/e7ad693b5b14be58e2cf176b76a9dc8b1347a428) · 2026-07-20 · EXTRACTED

<details><summary>4 more recorded incidents</summary>

- AST file-level node IDs used the full relative path plus extension while semantic subagents used a {parent\_dir}\_{stem} spec, so the same physical file split into two disconnected ghost nodes in the graph; two earlier per-site…  
  [`c898dc62c`](https://github.com/uvesarshad/graphify/commit/c898dc62cd904f334629b17530b289e7adbaaabb) · 2026-05-31 · EXTRACTED
- Workspace subpath package.json 'exports' map values were not validated, so a malicious exports entry like './x': '../../../etc/...' could resolve a target outside the package directory; a containment check was added.  
  [`e8dabadeb`](https://github.com/uvesarshad/graphify/commit/e8dabadeb070c822f1e1794cc09e7573678706c0) · 2026-06-29 · EXTRACTED
- A deferred dynamic import() was emitted as a plain static imports\_from edge, so two files linked by one static and one dynamic import were reported as a phantom circular dependency.  
  [`94392de64`](https://github.com/uvesarshad/graphify/commit/94392de6405aabfc08b660ef8bc8cfdbfb0eda3b) · 2026-07-05 · EXTRACTED
- Alias import edges could dangle with an absolute filesystem path baked into the target id instead of resolving to the real graph node; fixed to remove/repoint the dangling edges.  
  [`dea6ec0c2`](https://github.com/uvesarshad/graphify/commit/dea6ec0c24c34bf780763794135a75373e6b326d) · 2026-07-17 · INFERRED

</details>

### gen.py

`tools/skillgen/gen.py` — **12 scar commits** · 7 of 12 narrated incidents · churn 0.55

Created to split each platform's large monolithic skill file into a lean core plus on-demand references, cutting per-invocation context load; motivated by a report that the tool wasn't improving token efficiency in agent sessions.

- Unconditional import tomllib crashed the Python 3.10 CI job with ModuleNotFoundError since tomllib is 3.11+ stdlib only, forcing a tomli fallback.  
  [`adfe8f079`](https://github.com/uvesarshad/graphify/commit/adfe8f079445981381270a2f2d3b0e7fc05db9db) · 2026-06-02 · EXTRACTED
- The PyPI distribution rename left version-lookup calls resolving by distribution name, which would have silently fallen back to 'unknown'/'0' on a real install and broken --version and cache namespacing.  
  `25d35b90b` · 2026-08-22 · EXTRACTED
- The POSIX interpreter-detection probe called the package by its wrong executable name, and a swallowed stderr let uv silently fall back to a python without the tool installed.  
  [`ea8b804b7`](https://github.com/uvesarshad/graphify/commit/ea8b804b7f98e19346b110e5cb42014f07eaa753) · 2026-07-08 · EXTRACTED
- The 6 always-on instruction blocks were loaded into module-level constants at import time, so one missing/corrupt packaged file crashed the entire CLI, not just install.  
  [`6137cdba4`](https://github.com/uvesarshad/graphify/commit/6137cdba43fcb6ff9afde6fdb4c98079b52f3aa2) · 2026-06-02 · EXTRACTED

<details><summary>3 more recorded incidents</summary>

- The always-on round-trip guard deliberately freezes a pinned baseline, which meant a legitimate wording correction would fail CI until an explicit sanctioned-edits registry was added.  
  [`e3e419803`](https://github.com/uvesarshad/graphify/commit/e3e4198038088820d4b560052b63d989917d59ca) · 2026-06-29 · EXTRACTED
- A rigid positional-zip round-trip guard excluded the hand-maintained monolith skills from a batch of bug fixes, requiring the diff algorithm to be rewritten as a multiset classifier before those fixes could land.  
  [`579ba1da3`](https://github.com/uvesarshad/graphify/commit/579ba1da3cf34bcf0aab2e2fce2bf6723efd370d) · 2026-07-13 · INFERRED
- The shebang allowlist rejected Homebrew's versioned python@3.13 interpreter path, causing detection to fall through to a bare python3 lacking the package.  
  [`b70a6d712`](https://github.com/uvesarshad/graphify/commit/b70a6d7126793ae77352cc9c2a4ec0fb69b977c4) · 2026-07-02 · EXTRACTED

</details>

### biography.py

`sprawl/exporters/biography.py` — **9 scar commits** · 8 of 9 narrated incidents · churn 0.61

Built as the M5 flagship exporter to turn excavated why/scars/gotchas data plus git history into a narrative artifact — "git blame tells you who, this tells you why" — rather than a raw data dump.

- A P0 bug caused excavated narratives (why/scars/gotchas) to be silently dropped on re-extraction because build.py's merge logic didn't carry intent fields forward; fixed alongside several other publish-readiness defects.  
  `a521dd7f6` · 2026-08-13 · EXTRACTED
- Tests asserted only on the Biography dataclass, not rendered output, so P0 issues from an earlier audit were invisible to the test suite; five contract tests were added afterward including an XSS probe.  
  `b3b15bc91` · 2026-08-12 · EXTRACTED
- A long unbroken path name (from a real external repo test) overflowed the region-list grid column at 390px, defeating the intended text-overflow ellipsis and causing a horizontal scrollbar.  
  `9d68cb435` · 2026-08-13 · EXTRACTED
- Upstream truncation elsewhere in the pipeline landed mid-word (e.g. "differing between mac..."), reading as a rendering bug in shipped output; text ending in an ellipsis is now backed up to a word boundary.  
  `b3b15bc91` · 2026-08-12 · EXTRACTED

<details><summary>4 more recorded incidents</summary>

- Date arithmetic mixed a repo's own last-commit anchor with wall-clock now(), producing a mismatch between the header's "4.5 months ago" and the oldest-code ranking's "4.3 months old" for the same data.  
  `f742bfa68` · 2026-08-22 · EXTRACTED
- A citation helper referenced a non-existent \_json\_dump function instead of the real \_js\_safe, only caught when actually rendering the --interactive-map artifact for the first time.  
  `d532a9702` · 2026-08-12 · EXTRACTED
- The "how this repo compares" benchmark table crowned real repositories "last" on file count against tiny private/synthetic 6-file benchmark repos, so the section was removed entirely rather than patched.  
  `ef818a002` · 2026-09-07 · EXTRACTED
- The sticky rail table-of-contents had its own max-height/overflow-y, creating a nested scrollbar inside the page's own scrollbar, found via live-browser follow-up testing.  
  `ee7981b66` · 2026-08-13 · EXTRACTED

</details>

*574 scar-commit touches across 330 excavated files — 1.74 per file on average, against 119 on sprawl/cli.py, 68× the average.*

**Stepping back from the individual files: 3 files among the most scarred — sprawl/serve.py, tests/test\_js\_import\_resolution.py, tests/test\_watch.py — broke on a dependency or version upgrade breaking behaviour, going by their own recorded scar descriptions. That is a count of matching incident text, not a diagnosis of why the pattern keeps recurring.**

## 3. The graveyard

Approaches that were tried and are gone: reverted commits, files that lived a real life before being deleted, and the abandonments the excavated history narrates in its own words.

### Abandoned approaches (4)

- `tests/test_hooks.py` — Hooks used nohup ... & to background the rebuild, which Git for Windows' bundled MSYS shell lacks, so the rebuild silently never ran; replaced with cross-platform Python process detachment and tests asserting nohup/setsid… — [`a8dbbe59c`](https://github.com/uvesarshad/graphify/commit/a8dbbe59cfa7bb87d124fb85297b475d8d3fdb91) · 2026-06-07
  *This file is still in the tree — the approach described above is what did not survive, not the file itself.*
- `tests/test_import_extension_resolution.py` — Resolver checked directory before file: when both auth.ts and an auth/ directory existed, the directory branch was tried first and fell through unchanged when it had no index, silently dropping imports like from './auth'. — [PR #717](https://github.com/Graphify-Labs/graphify/pull/717) · [`0dfc26e57`](https://github.com/uvesarshad/graphify/commit/0dfc26e57f7479f52ecef58b560722461d0b3e09) · 2026-05-04
  *This file is still in the tree — the approach described above is what did not survive, not the file itself.*
- `tests/test_extract_cli.py` — The manifest-stamping filter compared root-relative fresh source\_file paths against absolute detect() paths, so every freshly-extracted semantic doc was dropped from the manifest and re-queued as 'changed' forever. — [`b1e313cc5`](https://github.com/uvesarshad/graphify/commit/b1e313cc5f2879b664765d4626cfb423baaa5512) · 2026-07-15
  *This file is still in the tree — the approach described above is what did not survive, not the file itself.*
- `tests/test_skillgen.py` — Frontmatter shipped a non-spec trigger: field that spec-following hosts silently ignored and Agent Skills validators flagged; replaced with a single test asserting no host emits trigger:. — [`8a04560bf`](https://github.com/uvesarshad/graphify/commit/8a04560bf5d5eaeef8e466bce084270b7f68faae) · 2026-06-07
  *This file is still in the tree — the approach described above is what did not survive, not the file itself.*

### Revert (1)

- `tests/test_terraform.py` — Reverted: remove importorskip now that uv.lock includes tree-sitter-hcl — [`b368c0eb2`](https://github.com/uvesarshad/graphify/commit/b368c0eb25843a5ec6e391b0bdff8a83b87fa05a) · 2026-06-05
  *revert: remove importorskip now that uv.lock includes tree-sitter-hcl*

### Deleted (6)

*A multi-file entry below sums each file's own commit-touch count — not a measure of history the files share.*

- `tools/skillgen/expected/graphify__skill-claw.md, tools/skillgen/expected/graphify__skill-copilot.md, tools/skillgen/expected/graphify__skill.md (+216 more)` — 219 files removed together, 983 commit touches between them in total: refactor!: rename the tool graphify -\> sprawl (TL.2 / DECIDE-0) — `cb9704bca` · 2026-08-09
- `skills/graphify/skill.md, docs/superpowers/plans/2026-04-06-v3-platform-compatibility.md, docs/superpowers/specs/2026-04-06-v3-platform-compatibility-design.md` — 3 files removed together, 24 commit touches between them in total: feat: always-on hooks and README updates for all platforms — [`1a54f16b8`](https://github.com/uvesarshad/graphify/commit/1a54f16b8028892300bfdaa63fcfe4c4a03af05d) · 2026-04-06
- `requirements.txt, setup.py, src/graphify/__init__.py (+7 more)` — 10 files removed together, 20 commit touches between them in total: feat: Claude Code skill, Obsidian vault, install, tests — [`ce47198be`](https://github.com/uvesarshad/graphify/commit/ce47198be149da8ae0b33b6e5d6ea0e7a2fe8b9c) · 2026-04-03
- `product-site/.gitignore, product-site/CNAME, product-site/README.md (+4 more)` — 7 files removed together, 14 commit touches between them in total: remove product-site from graphify repo — [`326c03e13`](https://github.com/uvesarshad/graphify/commit/326c03e1326af4a970792620426a59197da7a935) · 2026-04-29
- `tests/EVAL_httpx.md, tests/EVAL_mixed_corpus.md, tests/GRAPH_REPORT_httpx.md (+1 more)` — 4 files removed together, 12 commit touches between them in total: feat: vis.js HTML graph, token reduction benchmark, repo cleanup — [`d4b24d860`](https://github.com/uvesarshad/graphify/commit/d4b24d86093f30446927b5f259c6016274987e8c) · 2026-04-05
- `docs/superpowers/specs/2026-04-16-v5-rustworkx-github-design.md, docs/superpowers/specs/2026-04-16-v5.0-design.md, docs/superpowers/specs/2026-04-16-v5.1-design.md` — 3 files removed together, 7 commit touches between them in total: remove superpowers specs from repo (should be local only) — [`826fd0ece`](https://github.com/uvesarshad/graphify/commit/826fd0ece1019f87886492bff4ff1148c630b986) · 2026-04-17

## 4. The load-bearing hack

The one file scoring highest on churn × centrality × (1 + documented traps) — changed constantly, connected to everything, and carrying the most documented traps. The +1 keeps a trap-free file eligible instead of scoring exactly zero.

### biography.py

`sprawl/exporters/biography.py`

- churn **0.61** · 1,771 connections (centrality 1.000) · 6 recorded gotchas · 9 scar commits · score **4.2465**
- See the most scarred code section above — "Built as the M5 flagship exporter to turn excavated why/scars/gotchas data plus git history into a narrative artifact — "git blame tells…"

**The traps it carries:**

1. Commit counts shown in the page always pass --no-merges, so a merge commit itself is never counted — only the commits merged into it — which can look like undercounting versus git rev-list --count HEAD.
1. Iterating a bare Python set of paths is not deterministic across runs (hash randomization), so directory/era tallies and their tie-breaks must sort the set first or ties will render differently run to run on unchanged history.
1. The era provenance label ("claude-cli" etc.) is not a fixed string but whatever distill.resolve\_backend resolves to (any configured backend or a custom providers.json name), with "deterministic" as the sentinel for no LLM run.
1. Markdown-escaping deliberately does not unwrap underscore-based or single-asterisk emphasis in mined free text, because identifiers like \_\_init\_\_ or numbers like 2\*3\*4 would otherwise be corrupted.
1. Markdown code-span escaping previously backslash-escaped content inside code spans, corrupting 48 of 137 spans; fixed to stop escaping inside code spans while keeping an angle-bracket fallback for safety.
1. index\_link/module\_docs\_link and similar cross-artifact links are booleans the caller must set after checking the filesystem — the render functions are pure and never guess whether a sibling artifact (index.html, module…


*Runners-up: tests/test\_languages.py (4.999), sprawl/serve.py (1.716), tests/test\_biography.py (2.878), tests/test\_detect.py (2.740)*

## 5. Eras

The commit stream cut at its own longest lulls, so each era is a stretch of sustained work rather than a calendar quarter. Commit subjects below are quoted verbatim — a shift from gitmoji shortcodes like `:sparkles:` to rendered emoji across eras is real history, not a rendering bug.

**Commit activity**, one column per week, 2026-04-03 → 2026-09-07, peak 134:

```
█▃▃▃▇▄▄▄▄▅▄▄█▆▆▅▆▃▂ ▂ ▂
▅▂▃▃▅▃▃▄▃▅▂▃█▆█▆▇▂▂ ▁ ▁
```

*Top row: all commits. Bottom row: the 637 that read as fixes or reverts.*

### Security hardening and hydra begins (2026-04-03 → 2026-04-18)

Small core team fixes SSRF/XSS/injection bugs, adds CI and docs, and refactors extractors while multi-language support grows.

169 commits · 6 authors · mostly `graphify` (368 file touches), `(root)` (234), `skills/graphify` (20), `src/graphify` (18) · title generated by an LLM †

*This era predates the graphify/ → sprawl/ rename (2026-08-09, commit cb9704bca) — graphify/ is what the top-level directory was called at the time, and any growth or brand claims quoted below describe that project as it stood then, not an independently verified fact about this repository today.*

<details><summary>What was actually being committed</summary>

- security: SSRF protection, HTML escaping, path guards, encoding hardening - graphify/security.py (new): centralised security module - validate\_url(): blocks file://, ftp://, data:, any non-http/https scheme - \_NoFileRedirectHandler: re-validates redirect targets, blocks file://…
- docs: CI, architecture guide, worked examples, README fixes - Add GitHub Actions CI workflow (Python 3.10 and 3.12) - Add CI badge to README - Add ARCHITECTURE.md: pipeline overview, module table, schema, how to add a language extractor, security summary - Move eval reports from tests/…
- Fix 8 bugs: SSRF in tweet fetch, Cypher injection, XSS in community labels, graph\_diff edge ordering, cache key collision, hook uninstall correctness, watch mode set, rebuild word count
- v0.4.11: fix query crash on MultiGraph, NoneType in serve.py, MCP CWD path bug, .graphifyignore subfolder patterns; v0.4.10: Dart, Hermes, 6 CLI commands, PHP improvements
- Fix 9 issues: kiro package data, betweenness perf, wiki step, opencode plugin, cache root, PHP missing edges, Windows stability, cross-file calls
- Fix \#188: collect\_files() now respects .graphifyignore; fix \#195: skill.md requires general-purpose subagent type for extraction dispatch
- Fix 6 bugs: hook exit code, token budget, file node detection, duplicate function, atomic cache writes, deleted file tracking
- release 0.3.25: Aider + Copilot CLI, directed graphs, frontmatter cache, graphifyignore parent discovery, MCP fixes
- docs: revise v5 spec after senior engineering review -- GraphBundle, correct rustworkx APIs, git fetch strategy
- refactor extract.py: LanguageConfig + \_extract\_generic replaces 10 copy-pasted extractors (2527 → 1588 lines)

</details>

### Open-source flood (2026-04-20 → 2026-05-09)

Contributor count spikes to 31; heavy bugfix churn across installers, caching, and extraction alongside product-site and translation work.

213 commits · 31 authors · mostly `graphify` (302 file touches), `(root)` (202), `translations` (27), `product-site` (10) · title generated by an LLM †

*This era predates the graphify/ → sprawl/ rename (2026-08-09, commit cb9704bca) — graphify/ is what the top-level directory was called at the time, and any growth or brand claims quoted below describe that project as it stood then, not an independently verified fact about this repository today.*

<details><summary>What was actually being committed</summary>

- fix 7 bugs: cluster-only --graph, \_is\_sensitive boundaries, max\_tokens 16384, prune message clarity, svelte stub source\_file, svelte static imports, manifest on full rebuild + pi skill YAML fix
- fix \#453 antigravity install uses .agents not .agent, fix \#436 \_is\_sensitive false positives on directory names, fix \#433 update command writes absolute paths in artifacts
- fix \#623 \#621 \#605 \#638 \#589 \#586 \#593: kimi thinking, manifest, inline comments, query boost, cache race, markdownify, content hash
- fix(report): complete empty-community fix — hubs, summary count, thin-community gaps; add graph-query CLI rules to install sections
- implement \#488 \#482 \#472 \#490: legacy schema canonicalization, Java inheritance, aggregated HTML viz, check-update subcommand
- update product site: fix pip install package name to graphifyy, update stats to 38k stars / 400k+ downloads / 1900+ waitlist
- fix \#455 \#448 IsADirectoryError in file\_hash and save\_semantic\_cache, fix \#454 sanitize\_label crash on None source\_file
- fix \#590 \#628 \#629 \#630 \#619 \#617: directed graph, negation patterns, Windows paths, cross-lang noise, shebang, R
- Fix 6 bugs: ID collisions, path portability, alias resolution, HTML controls, desync guard, rationale prompt
- v0.6.6: Windows skill bash rewrite, wiki fixes, rationale-node fix, hidden allowlist, --no-viz cluster-only

</details>

### Cross-language edge chasing (2026-05-11 → 2026-05-18)

Short, focused stretch fixing Rust/C++ cross-file edges, node ID collisions, and manifest/cache correctness.

92 commits · 14 authors · mostly `graphify` (112 file touches), `worked/rsl-siege-manager` (6), `tests/fixtures/crate_a` (1), `tests/fixtures/crate_a/src` (1) · title generated by an LLM †

*This era predates the graphify/ → sprawl/ rename (2026-08-09, commit cb9704bca) — graphify/ is what the top-level directory was called at the time, and any growth or brand claims quoted below describe that project as it stood then, not an independently verified fact about this repository today.*

<details><summary>What was actually being committed</summary>

- fix hooks phantom dir on git \< 2.31, save\_manifest incremental data loss, cohesion rounding, C++ inheritance; add --resolution and --exclude-hubs
- fix Rust cross-crate spurious INFERRED edges: skip scoped\_identifier and trait-method blocklist from raw\_calls (\#908)
- fix node ID format in skill.md: parent\_dir+stem, not filename-only (fixes ghost-duplicate root cause from \#807)
- fix \#862 \#861 \#857: skill-windows.md path prefix, sidecar graphifyignore bypass, manifest ast/semantic split
- docs: comprehensive README overhaul with prerequisites, extras, env vars, troubleshooting, dev setup
- fix node ID collisions, cache fastpath, absolute source\_file paths, and failed-chunk manifest freeze
- fix watch.py labels churn, edges/links schema, shrink-check duplication, and skill.md ID edge cases
- fix(llm): force UTF-8 encoding on \_call\_claude\_cli subprocess + loud failure on chunk errors (\#906)
- treat graphify \<path\> as graphify extract \<path\> — fix unknown command for direct path invocation
- fix \#832 \#831 \#828 \#826 \#827: encoding, uv fallback, path scoring, cache, OpenCode trigger

</details>

### Platform sprawl (2026-05-20 → 2026-06-13)

Largest contributor base yet; fixes span nearly every AI-agent platform integration, skill installers, and extractor edge cases.

214 commits · 48 authors · mostly `graphify` (316 file touches), `graphify/skills/amp/references` (11), `graphify/skills/claude/references` (11), `graphify/skills/claw/references` (11) · title generated by an LLM †

*This era predates the graphify/ → sprawl/ rename (2026-08-09, commit cb9704bca) — graphify/ is what the top-level directory was called at the time, and any growth or brand claims quoted below describe that project as it stood then, not an independently verified fact about this repository today.*

<details><summary>What was actually being committed</summary>

- fix: OpenCode project path, hook loop guard, deterministic output, Amp platform, punctuation search, builtin god-node filter, .svh Verilog (\#1040, \#1018, \#1037, \#948, \#994, \#916, \#1042)
- fix(extract\_dart): use \_file\_stem instead of str(path) for child node IDs to prevent machine-specific absolute paths in graph.json (\#999)
- fix: memory-dir gitignore leak, Pass 2 dedup cross-file identical merge, decorated method node ID mismatch (\#1047, \#1046, \#1050)
- fix stale wiki nodes (\#936), gitignore fallback and --exclude flag (\#945/\#947), NAT64 SSRF false-positive
- fix: four bugs — affected direction, hook root, glob fish/zsh, manifest drift (\#1174 \#1173 \#1172 \#1163)
- fix JS/TS phantom god-nodes from arrow-fn locals and drop markdown code-block orphan nodes (\#1077)
- feat(skills): progressive-disclosure split for all platforms (generator + drift fence) (\#1121)
- fix antigravity global install path to ~/.gemini/config/skills/ and uninstall symmetry (\#1079)
- fix(codebuddy): install SKILL.md in codebuddy install subcommand + fix README hook description
- fix(extract): collect files in a single pruned walk instead of one rglob per extension (\#1261)

</details>

### Dedup and extraction refinement (2026-06-16 → 2026-06-26)

Focus shifts to fixing over-aggressive dedup, cross-file resolution for JS/Swift/Python, and new language/config extractors.

89 commits · 25 authors · mostly `graphify` (218 file touches), `graphify/skills/amp/references` (15), `graphify/skills/claude/references` (15), `graphify/skills/claw/references` (15) · title generated by an LLM †

*This era predates the graphify/ → sprawl/ rename (2026-08-09, commit cb9704bca) — graphify/ is what the top-level directory was called at the time, and any growth or brand claims quoted below describe that project as it stood then, not an independently verified fact about this repository today.*

<details><summary>What was actually being committed</summary>

- Fix remaining \#1392 skill bugs: --directed propagation, content-only semantic scope, cache staleness, video update, transcribe robustness
- Stop fuzzy dedup over-merging numbered siblings, cross-file boilerplate, and prefix-divergent labels (\#1284, \#1243)
- feat: custom endpoints via OPENAI\_BASE\_URL/OPENAI\_MODEL and ANTHROPIC\_BASE\_URL/ANTHROPIC\_MODEL (\#1273)
- feat: extract JS/TS this.X=, exports.X=, prototype, class arrow fields, function expressions (\#1323)
- feat: PowerShell .psd1 manifest parsing & Import-Module / dot-source edge emission (\#1331) (\#1341)
- fix(opencode): strip backticks from plugin reminder to prevent silent command substitution (\#1413)
- fix(skill): state up front that no API key is required, with a non-subagent fallback (\#1461)
- Resolve cross-file type-annotation refs to a single node, not phantom duplicates (\#1402)
- fix(build\_merge): replace re-extracted files instead of accumulating stale edges (\#1344)
- Resolve cross-file Swift class relationships from member calls and constructors (\#1356)

</details>

### Extractor and pipeline hardening (2026-06-27 → 2026-07-19)

Biggest era by commit count; deep fixes across extractors, exporters, and detection/caching correctness with heavy new test coverage.

350 commits · 78 authors · mostly `graphify` (419 file touches), `tests` (315), `graphify/extractors` (48), `graphify/exporters` (5) · title generated by an LLM †

*This era predates the graphify/ → sprawl/ rename (2026-08-09, commit cb9704bca) — graphify/ is what the top-level directory was called at the time, and any growth or brand claims quoted below describe that project as it stood then, not an independently verified fact about this repository today.*

<details><summary>What was actually being committed</summary>

- fix(pg\_introspect): emit FK DDL before function stubs so unparseable routines can't drop references edges (\#1854)
- feat(ruby/affected): mixes\_in edges for include/extend/prepend + method-bound callers in affected (\#1668, \#1669)
- fix(detect): incremental correctness for Office sources + long paths, cache word counts (\#1649, \#1655, \#1656)
- fix(detect,cli): excluded files are pruned from graph and manifest, not misreported as deleted (\#1908 \#1909)
- fix: preserve semantic layer, stamp hyperedges, PHP namespaces, ignore diagnostic (\#1925 \#1920 \#1923 \#1922)
- fix(extract): gate JS/TS cross-file calls on import evidence to kill phantom cross-package edges (\#1659)
- fix(ruby): extract module/Struct/Class.new containers and resolve constant-receiver calls (\#1640, \#1634)
- Fix: exact-match section heading in \_replace\_or\_append\_section to prevent CLAUDE.md data loss (\#1688)
- Fix case-sensitive file suffix filtering silently skipping capitalized/mixed-case extensions (\#1671)
- docs: rebrand the built-on-graphify section to graphify Enterprise + add graphify.com website badge

</details>

### Skillgen and detection cleanup (2026-07-20 → 2026-07-25)

Small team tightens skill generation traceability, fixes silent data loss in detection/dedup, and improves query/path reporting.

70 commits · 7 authors · mostly `graphify` (87 file touches), `tools/skillgen/expected` (46), `graphify/extractors` (11), `tools/skillgen/fragments/core` (6) · title generated by an LLM †

*This era predates the graphify/ → sprawl/ rename (2026-08-09, commit cb9704bca) — graphify/ is what the top-level directory was called at the time, and any growth or brand claims quoted below describe that project as it stood then, not an independently verified fact about this repository today.*

<details><summary>What was actually being committed</summary>

- fix(extract,analyze): filter Swift/Foundation/SwiftUI builtins from resolution and god-node ranking (\#2147)
- feat(serve): announce get\_neighbors/get\_community truncation at the top + tests (follow-up to \#2069)
- fix(dedup): order-independent gap-fill, source\_file gate, \_origin/None handling (follow-up to \#2102)
- fix(skillgen): commit rendered skill artifacts for the \#2106 traceability line (missed in 65b81bf)
- fix(detect): stop silent data loss from env-dir pruning and absolute-path sidecars (\#2058, \#2059)
- fix(llm): parse claude-cli structured\_output, not the prose result field (follow-up to \#2095)
- fix(detect): stop the sensitive-file filter from dropping topic docs and real source (\#2106)
- test(extract): external-alias negative + warm-cache coverage for \#2082 (follow-up to \#2093)
- fix(label): --no-label placeholders no longer permanently suppress real labels (\#2073)
- fix(watch): don't evict remote-source nodes after URL slash-collapse (\#2051 follow-up)

</details>

### Per-language correctness pass (2026-07-25 → 2026-08-01)

Targeted fixes for C\#, Kotlin, TSX, SQL, and Python extraction plus build/install and versioned release chores.

84 commits · 18 authors · mostly `tests` (69 file touches), `graphify` (62), `(root)` (29), `graphify/extractors` (22) · title generated by an LLM †

*This era predates the graphify/ → sprawl/ rename (2026-08-09, commit cb9704bca) — graphify/ is what the top-level directory was called at the time, and any growth or brand claims quoted below describe that project as it stood then, not an independently verified fact about this repository today.*

<details><summary>What was actually being committed</summary>

- fix(llm): correct bedrock max\_attempts semantics + stub botocore.config in the reasoning test (follow-up to \#2283/\#2288)
- fix(extract): stamp target\_file on Python imports and markdown refs so incremental targets canonicalize (\#2211, \#2213)
- chore: bump to 0.9.32; changelog for \#2333/\#2334/\#2336/\#2342/\#2326/\#2323/\#2316/\#2339/\#2273/\#2346/\#2332/\#2347/\#2328
- fix(extract): C\# inline-declared + partial-class receivers, Kotlin anonymous-object members (\#2346, \#2332, \#2347)
- fix(export)+test: all-dots Obsidian label falls back to unnamed; .env.example regression test (\#2205, \#2184)
- fix(csharp): per-method receiver typing so cross-method name reuse stops dropping true calls edges (\#2299)
- fix(extract): parse .tsx with the TSX grammar so symbol-resolution stops leaking absolute-slug ids (\#2262)
- chore: fold the batch into a single 0.9.30 release; changelog for \#2262/\#2257/\#2287/\#2284/\#2261/\#2268
- fix(build): fold legacy node/edge aliases and re-key absolute-derived semantic ids (\#2194, \#2197)
- fix(extract): suppress builtin/stdlib Python decorators from reference edges (follow-up to \#2154)

</details>

### Solo pivot to sprawl (2026-08-04 → 2026-09-07)

Single-author push renaming and expanding the project into sprawl, building biography/wiki exports, docs, viz, and drift features.

81 commits · 1 author · mostly `tools/skillgen/expected` (302 file touches), `docs/plan` (81), `docs/modules` (34), `sprawl/exporters` (32) · title generated by an LLM †

<details><summary>What was actually being committed</summary>

- feat: add test-file detection, remote reachability checks, and renamed-path tracking to biography exporter
- fix(ask): score the doc excerpt that is actually returned; cite docs that miss the lead threshold (T3.5)
- fix(biography): synthesize recurring scar themes, cut synthetic comparisons, collapse repeated xrefs
- fix(biography): nested rail scrollbar, placeholder section kickers, leaking Markdown in mined prose
- fix(drift): run the drift pass past the topology gate; stop the report dropping it (T4.5 F1/F2)
- docs(plan): M6 complete — T6.1-T6.4 ticked, T6.4 gate PASSED on independent verification
- docs(license): TL.3 license/NOTICE review + fix leftover upstream overclaiming (R6/D2)
- feat(T1.9): render budget — viewport culling doc, label threshold, unified edge budget
- feat(viz): chunked payload — lazy per-community chunks + positional wire format (T1.8)
- docs(readme): add copy-paste assistant prompts, trim launch surface into More section

</details>

† Title and summary generated by an LLM (`claude-cli`) reading the commits inside that era, not extracted from the history directly. Eras without the dagger keep their deterministic date-range title — no LLM ran.

---

*Generated 2026-09-07 by `sprawl biography` from 1,362 commits and a 12,755-node knowledge graph. git blame tells you who. This tells you why.*
