# DRAFT: T3.5 eval-set proposal for `graphify ask`

> **This is a DRAFT for Uves's review, not a completed eval.** T3.5 in
> `26-08-04-tasks-sprawl-build.md` requires Uves to author (or approve) the
> 10-question eval set and to judge pass/fail himself — that judgment is
> explicitly out of scope for an agent. **Do not tick T3.5 off the strength of
> this file.** Nothing here has been marked pass or fail. Edit, replace, or
> discard any of the 10 questions freely; the goal is only to save you from a
> blank page.

## What this is

- 10 candidate questions (5 I believe are doc-covered, 5 I believe are not),
  drafted by reading this repo's real docs and real code — not the montrai
  project T3.5's acceptance text names. Substituted because montrai isn't
  available in this environment; the graph queried below is this repo
  (`graphify`/`sprawl` itself), built via `graphify extract .` in a prior
  session (`graphify-out/graph.json`, 10,543 nodes / 22,805 edges, already
  excavated). If Uves wants the eval to run against montrai specifically, this
  file is a template for that, not a substitute.
- For each question: the question text, my best-guess doc-covered/not
  classification and which doc I expected, and the **actual, unedited**
  output of `uv run graphify ask "<question>" --graph graphify-out/graph.json`
  run just now against this repo's real graph. Nothing below is trimmed for
  effect except removing the repeated `warning: skill is from graphify
  0.9.26, package is 0.9.32` CLI banner line.
- Default backend was used (auto-detected `claude-cli`, no API key set in
  this environment) — not `--no-llm`. All 10 answers are LLM-synthesized.

## Honest caveats before you read these

1. **This repo is unusually self-documenting.** `docs/plan/*.md` (the 5W
   doc, the PRD handoff, and especially the build task-list itself) narrate
   graphify's own internal tuning constants, bug stories, and design
   decisions in hand-written prose. Several things I expected to be
   code-only "gotchas" turned out to already be doc-covered by that
   engineering log (see Q9 and Q10 notes below) — a plausible outcome on
   *this* repo that would not occur on a typical target project with no
   internal build diary. Worth knowing before drawing conclusions about
   `ask`'s docs-verbatim-first behavior from this run alone.
2. **The docs-verbatim-first hit is sometimes surprising.** On Q2 and Q7 I
   expected a specific doc (`docs/how-it-works.md`'s "Confidence tagging"
   section; something specifically about `graphify affected`) and got a
   different, more tangential doc excerpt instead (or, on Q7, an honest "the
   evidence does not state a default"). That's real retrieval behavior on
   this graph, not something I edited around — flagged per-question below.
3. I did not grade any answer for correctness against the source code. A few
   read as very confident and detailed; that confidence has not been
   independently verified against `graphify/*.py` line-by-line. That
   verification is also part of what T3.5 is for.

---

## Doc-covered questions (5)

### Q1. "How does `graphify ask` avoid the false-positive node problem (like `button.tsx`) that `graphify query` suffers from?"

**Expected doc coverage:** README.md, `### ask vs query` section (~L475-489) — describes this exact scenario almost verbatim, including `button.tsx` by name.

**Actual `graphify ask` output:**
> Graphify's `ask` command handles this by scoring and ranking its full candidate pool before returning results, rather than doing a raw graph traversal. `ask.py` builds a candidate pool and then explicitly scores and orders it, and that scoring/ordering step is described as the point where a generically named node like `button.tsx` "dies" — it gets pushed out of contention rather than returned as a match (graphify/ask.py:L558).
>
> This contrasts with `query`, whose underlying traversal is comparatively indiscriminate: the `query` subcommand deliberately keeps its working graph undirected so that `G.neighbors()` returns both callers and callees for a seed node, rather than only successors (graphify/cli.py:L1). Because `query` is a BFS-style neighbor expansion over an undirected graph, a node with a common, generic name (such as `button.tsx`) that happens to sit near many other nodes can surface in results purely by graph proximity, without any relevance ranking applied. `ask`'s scoring step is the mechanism that is missing from that traversal — by evaluating and ordering candidates instead of just returning everything reachable within a hop radius, it can demote or drop low-relevance, genericly-named files like `button.tsx` that would otherwise pollute BFS-based results.
>
> The evidence does not describe the specific scoring function or features used to rank candidates in `ask.py`, only that such a scoring/ordering pass exists and that it is where this particular false-positive case is eliminated (graphify/ask.py:L558).
>
> Sources: graphify/ask.py:L558, graphify/cli.py:L1

**Note:** README's own "ask vs query" section, which names `button.tsx` and this exact scenario, was **not** the doc-verbatim hit here — the answer was synthesized entirely from code/tests instead, and reads as somewhat hedged ("the evidence does not describe the specific scoring function") next to the very concrete numbers the build log records (rank 2381 of 2462, score 0.0063). Worth a second look at why README didn't surface first for this phrasing.

---

### Q2. "What are the three confidence tags graphify puts on graph edges, and what do the INFERRED confidence scores mean?"

**Expected doc coverage:** `docs/how-it-works.md` → "Confidence tagging" section (also duplicated in `ARCHITECTURE.md` → "Confidence labels").

**Actual `graphify ask` output:**
> Graphify tags graph edges with one of three confidence values: EXTRACTED, INFERRED, and AMBIGUOUS (graphify/diagnostics.py:L1). This vocabulary is edge-only — node-level trust is tracked separately via a `verification` field, and an earlier attempt to write an "UNVERIFIED" flag onto a node's `confidence` field was silently dead because nothing read node confidence and that value wasn't part of the validated edge vocabulary (graphify/diagnostics.py:L1).
>
> EXTRACTED edges carry a confidence_score of 1.0 and represent relationships tree-sitter resolves directly from source, such as call edges, whose target is unambiguous (tests/test_multilang.py:L1). INFERRED edges, by contrast, carry a confidence_score that must fall between 0.0 and 1.0 (tests/test_confidence.py:L51, tests/test_confidence.py:L50), reflecting a gradient of certainty rather than a fixed value — for example, cross-file class-level "uses" edges are deliberately kept INFERRED rather than treated as fully resolved (tests/test_multilang.py:L1). Call-edge confidence was originally mislabeled INFERRED/0.8 even though tree-sitter resolves call targets directly, and was later corrected to EXTRACTED/1.0, underscoring that INFERRED is meant for edges without direct resolution (tests/test_multilang.py:L1). Tooling built on top of this scoring includes a report summary line showing the average confidence across INFERRED edges (tests/test_confidence.py:L137, tests/test_confidence.py:L136), and a "surprising connections" section that displays the confidence score alongside individual INFERRED edges (tests/test_confidence.py:L155). AMBIGUOUS is named as a valid confidence tag but its scoring behavior isn't detailed in the evidence (graphify/diagnostics.py:L1).
>
> Sources: graphify/diagnostics.py:L1, tests/test_multilang.py:L1, tests/test_confidence.py:L51, tests/test_confidence.py:L50, tests/test_confidence.py:L137, tests/test_confidence.py:L136, tests/test_confidence.py:L155

**Note:** This is the answer that most surprised me. Both `docs/how-it-works.md` and `ARCHITECTURE.md` state this exact three-tag scheme (with the same discrete INFERRED rubric: 0.95/0.85/0.75/0.65/0.55) in plain hand-written prose, but neither was the docs-verbatim-first hit or even cited — the answer is entirely code/test-derived and never mentions the 0.95–0.55 discrete rubric at all. This looks like a real miss worth checking (did the doc-file probe consider `how-it-works.md`/`ARCHITECTURE.md` candidates for this phrasing and lose to the code path, or were they filtered out before scoring?).

---

### Q3. "How do `.gitignore` and `.graphifyignore` interact when both are present in a project?"

**Expected doc coverage:** README.md → "Ignoring files" section (~L407-421).

**Actual `graphify ask` output:**
> From README.md:L409 — Ignoring files
>
> Create a `.graphifyignore` in your project root — same syntax as `.gitignore`, including `!` negation.
>
> **`.gitignore` is respected automatically.** graphify reads the `.gitignore` in each directory. If a `.graphifyignore` is also present, the two are **merged** — `.graphifyignore` patterns are evaluated last, so they win on conflicts (including `!` negations). Adding a `.graphifyignore` only ever excludes more; it never re-includes a file your `.gitignore` already excluded. Subdirectory scoping works the same way as git — an ignore file only affects its own subtree.
>
> Pass `--no-gitignore` to `graphify extract` when git-ignored generated or transpiled code belongs in the graph. This disables `.gitignore` and `.git/info/exclude`; `.graphifyignore` still applies.
>
> [.graphifyignore example fence omitted here for brevity — present in the full output]
>
> Supplementary (from the graph):
>
> When both files exist in a directory, graphify merges them rather than treating .graphifyignore as a replacement (README.md:L409). .gitignore patterns are loaded first, and .graphifyignore patterns are applied last, per directory (graphify/detect.py:L1, graphify/detect.py:L1010). Because .graphifyignore is evaluated after .gitignore, a `!` negation inside it can re-include a path that .gitignore excluded (tests/test_detect.py:L1508, tests/test_detect.py:L1507) — but the reverse is not true: .graphifyignore can only add exclusions, it never re-includes something .gitignore already dropped (README.md:L409, graphify/detect.py:L1). This merge behavior is validated directly by a test confirming the two files combine rather than one overriding the other outright (tests/test_detect.py:L1488). If no .graphifyignore is present, .gitignore patterns alone are honored, so graphify falls back cleanly to standard git-ignore semantics (tests/test_detect.py:L1471, tests/test_detect.py:L1472). Ignore files are scoped to their own subtree: a .gitignore or .graphifyignore in a given directory governs only that directory's descendants, matched relative to where it was declared, not the scan root (graphify/detect.py:L1). Line parsing of .graphifyignore follows the same gitignore pattern spec, including comment/blank handling and negation prefixes (graphify/detect.py:L931). Passing `--no-gitignore` to `graphify extract` disables .gitignore and .git/info/exclude entirely, while .graphifyignore continues to apply, making it the mechanism for reincluding git-ignored generated or transpiled code without also pulling in files graphify would otherwise want filtered (README.md:L409).
>
> Sources: README.md:L409, graphify/detect.py:L1, graphify/detect.py:L1010, tests/test_detect.py:L1508, tests/test_detect.py:L1507, tests/test_detect.py:L1488, tests/test_detect.py:L1471, tests/test_detect.py:L1472, graphify/detect.py:L931

**Note:** This one worked exactly as designed — README excerpt verbatim first, code/test-grounded supplement second, no contradictions.

---

### Q4. "Why does graphify's layout algorithm use igraph instead of pure NetworkX?"

**Expected doc coverage:** `docs/plan/PRD-HANDOFF.md` (M1.1, "igraph DrL for >2k nodes … NetworkX spring layout acceptable below 2k") and/or `docs/plan/GRAPHIFY-FORK-5W.md` (decision D5). This is also the exact question already used as the flagship validated example in the T3.1–T3.4 build-session write-up, so it is expected to work well.

**Actual `graphify ask` output:**
> From docs/plan/GRAPHIFY-FORK-5W.md:L121 — 5. WHY (decisions and their backing)
>
> **D4 — Ship large-graph viz first (M1).** [...]
>
> **D5 — Layout precomputed server-side; browser never runs physics.**
> Backing: the 10-minute hang IS browser physics. Python already holds the NetworkX graph; igraph DrL / native FA2 lay out 25k nodes in seconds. Also enables stable positions across rebuilds (pin unchanged nodes, re-layout only `affected.py` neighborhoods) → spatial memory, which is half the value of a map.
>
> **D6 — Docs stay source of truth where they exist...** [...]
>
> Supplementary (from the graph):
>
> The layout is precomputed server-side rather than run as browser physics [...] This precompute step is implemented in `graphify/layout.py`, which contains `_igraph_coords()` and `_igraph_fr_coords()` (graphify/layout.py:L1) [...] Tests confirm the backend selection is deliberate: above a spring-layout threshold, the system defaults to the igraph backend (tests/test_layout.py:L105), implying pure NetworkX/spring layout remains an option only below that threshold [...]
>
> Sources: docs/plan/GRAPHIFY-FORK-5W.md:L121, graphify/layout.py:L1, graphify/layout.py:L198, graphify/layout.py:L192, graphify/layout.py:L287, graphify/layout.py:L95, tests/test_layout.py:L105

**Note:** Landed on `GRAPHIFY-FORK-5W.md`'s decision D5 rather than `PRD-HANDOFF.md`'s M1.1 line — a different doc than I expected but arguably a *better* one (it's the actual "why", not just the numeric threshold), and the citation-backed supplement is solid. This is the closest of the 10 to the already-validated flagship case in the build log.

---

### Q5. "What happens if two developers commit `graph.json` changes at the same time — do I get merge conflicts?"

**Expected doc coverage:** README.md → "Team setup" + Troubleshooting entry "`graph.json` has conflict markers after two devs commit at once" (~L638-639).

**Actual `graphify ask` output:**
> From CHANGELOG.md:L1132 — 0.7.0 (2026-05-03)
>
> Multi-dev busy-repo support: four gaps that caused merge conflicts, stale graphs, and silent cache misses in team workflows.
>
> - Feat: `graphify hook install` now also configures a git merge driver for `graphify-out/graph.json` — union-merges two graph.json files so git never produces conflict markers in the knowledge graph [...]
> - Feat: `graphify merge-driver <base> <current> <other>` subcommand [...]
> - Feat: Leiden community detection now seeded (`seed=42` when supported) [...]
>
> Supplementary (from the graph):
>
> Yes, if you rely on plain git diffing you'll get conflicts — that's exactly the problem graphify's 0.7.0 release addresses. [...] So once this hook is installed, two developers committing graph.json at the same time should merge automatically via the union-merge driver rather than producing conflict markers (CHANGELOG.md:L1132).
>
> Sources: CHANGELOG.md:L1132

**Note:** Landed on `CHANGELOG.md` rather than README — a different but equally legitimate hand-written doc, and the answer is direct and correctly hedged ("if you rely on plain git diffing you'll get conflicts... once this hook is installed... should merge automatically").

---

## Not-doc-covered questions (5)

These target implementation details I could not find stated in prose in
README.md, ARCHITECTURE.md, `docs/how-it-works.md`, `docs/node-summaries-rfc.md`,
`docs/docker-mcp-sqlite.md`, or (as best I could tell without exhaustively
reading the two build-log files line by line) `docs/plan/GRAPHIFY-FORK-5W.md`
or `docs/plan/PRD-HANDOFF.md` — only recoverable from `graphify/*.py`,
`tests/*.py`, or CHANGELOG.md entries.

### Q6. "If I run `graphify affected` on a file, what is the default traversal depth and which edge relations does it follow?"

**Why I believe it's not doc-covered:** `graphify affected` is not mentioned anywhere in README.md's command reference. The default (`depth=2`, `DEFAULT_AFFECTED_RELATIONS` = calls/indirect_call/references/imports/imports_from/re_exports/inherits/extends/implements/uses/...) lives only in `graphify/affected.py`.

**Actual `graphify ask` output:**
> From graphify/skill-aider.md:L916 — For /graphify query
>
> [...excerpt about `/graphify query`'s BFS/DFS traversal modes, a different command...]
>
> Supplementary (from the graph):
>
> The evidence does not state a specific default traversal depth or enumerate a fixed default list of edge relations for `graphify affected`. What it does establish is that `affected.py` implements the `affected` subcommand by resolving a seed node from a name or path query and then walking the code graph over a configurable set of relations to compute the blast radius of a change (graphify/affected.py:L1). [...] A test module confirms the relation set is filterable [...] Beyond confirming configurability and reverse-direction, direction-forcing on undirected graphs, and relation filtering exist, the evidence gives no concrete default depth or default relation names.
>
> Sources: graphify/skill-aider.md:L916, graphify/affected.py:L1, tests/test_affected_cli.py:L1, tests/test_affected_cli.py:L46

**Note:** Two findings here. (1) The doc-verbatim hit picked `graphify/skill-aider.md`'s section on the *different* `/graphify query` command (BFS vs DFS flags) rather than anything about `affected` — a plausible near-miss on "traversal"/"depth" keywords pulling in an adjacent-but-wrong doc. (2) The synthesis path explicitly declined to state the actual default depth (2) or relation list, even though both are literally present as `depth: int = 2` and the `DEFAULT_AFFECTED_RELATIONS` tuple in `graphify/affected.py` — this looks like a genuine retrieval/citation gap worth checking (whether the top-K context window included those exact lines).

---

### Q7. "What half-life does graphify use to decay a `useful`/`dead_end` signal from `graphify save-result` when `graphify reflect` aggregates lessons?"

**Why I believe it's not doc-covered:** The 30-day half-life for reflect's signal decay lives only in `graphify/reflect.py`'s `_DEFAULT_HALF_LIFE_DAYS = 30.0` and its docstring/tests. (The *churn_score* 90-day half-life is a different, unrelated constant that — unlike this one — is narrated at length in the build task-list's T2.5 write-up; a plausible trap if the ranker conflates the two "half-life" mentions in the graph.)

**Actual `graphify ask` output:**
> From docs/plan/GRAPHIFY-FORK-5W.md:L68 — 3.1 Repo recon [...] table listing `graphify/reflect.py`: "Deterministic work-memory: `save-result` files Q&A outcomes; `reflect` aggregates useful/dead_end/corrected into time-decayed, corroboration-gated lessons" [...]
>
> Supplementary (from the graph):
>
> graphify decays useful/dead_end signals with a 30-day half-life (tests/test_reflect.py:L196), meaning the weight of a given outcome halves every 30 days (graphify/reflect.py:L276). [...] So the default half-life used in save-result/reflect aggregation is 30 days (tests/test_reflect.py:L196), with decay following a halving-per-half-life-days formula (graphify/reflect.py:L276), and that default can be overridden to approximate no decay or fully disable it [...]
>
> Sources: docs/plan/GRAPHIFY-FORK-5W.md:L68, tests/test_reflect.py:L196, graphify/reflect.py:L276, tests/test_reflect.py:L239, tests/test_reflect.py:L238, tests/test_reflect.py:L263, tests/test_reflect.py:L262, tests/test_reflect.py:L254

**Note:** Correctly landed on 30 days (not the unrelated 90-day churn constant) — the trap did not fire, which is itself a useful data point. The doc-verbatim hit (`GRAPHIFY-FORK-5W.md`'s repo-recon table) only names `reflect.py`'s existence and purpose, not the 30-day figure, so the actual number came entirely from code/tests, correctly credited.

---

### Q8. "How does graphify detect and merge 'ghost duplicate' nodes — the same symbol found twice by AST and semantic extraction — and what similarity threshold triggers a merge?"

**Why I believe it's not doc-covered:** README's Troubleshooting section only documents the *symptom and fix instruction* ("Ghost duplicates... are now automatically merged at build time... run a full re-extract") without explaining the mechanism. I expected the mechanism to be `graphify/dedup.py` / `graphify/_minhash.py`'s MinHash-LSH + Jaro-Winkler fuzzy matching (`_MERGE_THRESHOLD = 92.0`).

**Actual `graphify ask` output:**
> From CHANGELOG.md:L694 — 0.8.33 (2026-06-06) [...]
>
> Supplementary (from the graph):
>
> Ghost duplicates arise because the same symbol is independently produced by two extraction streams — deterministic AST parsing and LLM semantic extraction [...] graphify/build.py reconciles these into one graph, tracking an AST-vs-semantic 'tier' per node/edge [...] A ghost is specifically a semantic node with no source_location collapsing into its AST twin (tests/test_build.py:L1). The merge key is not the bare basename but the full normalized source_file plus the node's label (tests/test_build.py:L1) [...] The evidence does not state a numeric similarity threshold for ghost merging; matching is exact on (source_file, label), not a scored/fuzzy similarity score. [...]
>
> Sources: CHANGELOG.md:L694, graphify/build.py:L1, tests/test_build.py:L1

**Note:** This surfaced a *different* mechanism than the one I expected — `graphify/build.py`'s exact `(source_file, label)`-keyed ghost-collapse, not `dedup.py`'s fuzzy MinHash/Jaro-Winkler entity-merge (which the answer says doesn't apply here: "matching is exact... not a scored/fuzzy similarity score"). Whether that's because "ghost duplicate" specifically refers to the AST/semantic-tier collapse in `build.py` and `dedup.py` handles a genuinely separate case (fuzzy label variants, e.g. `createUser` vs `create_user`), or because the ranker under-weighted `dedup.py`, I did not verify — worth a source-code check before treating this answer as complete.

---

### Q9. "When two files each define a function with the same name, how does graphify decide which definition a cross-file call resolves to?"

**Why I believe it's not doc-covered:** Symbol resolution across same-named candidates lives in `graphify/symbol_resolution.py` / `graphify/resolver_registry.py` / `graphify/extract.py`'s per-language handlers, none of which are named in README/ARCHITECTURE/how-it-works.

**Actual `graphify ask` output:**
> From CHANGELOG.md:L424 — 0.9.4 (2026-07-01) [...]
>
> Supplementary (from the graph):
>
> Cross-file call resolution in graphify follows a strict "never fabricate an edge" rule enforced across the extraction pipeline (graphify/extract.py:L1). When multiple files define a function with the same name, the outcome depends on language family: for JavaScript/TypeScript, a cross-file `calls` edge is only attributed when there is actual import evidence tying the call site to a specific module [...] For other language families — C/C++ headers and Ruby autoload — resolution instead relies on there being a single same-named candidate [...] the barrel re-export chain resolver, when a name maps to more than one target, deliberately refuses to guess and leaves the edge dangling rather than resolving it last-write-wins (graphify/extract.py:L1). [...] graphify does not have a general "pick the closest/most likely" heuristic for same-named cross-file functions; it either requires positive evidence (an import) to pick a specific definition, or requires the name to be unambiguous in the first place, and otherwise leaves the call unresolved rather than guessing.
>
> Sources: CHANGELOG.md:L424, graphify/extract.py:L1, tests/test_extract.py:L1

**Note:** Rich, specific, per-language-family answer, correctly credited to code/tests/CHANGELOG rather than any narrative doc. This is the strongest of the five "not covered" answers on read-through.

---

### Q10. "What does the `--cargo` flag on `graphify extract` do?"

**Why I believe it's not doc-covered:** `--cargo` appears only in `graphify/cli.py`'s usage string, never in README's prose, tables, or examples (unlike the sibling `--postgres` flag, which has both a table row and an example command).

**Actual `graphify ask` output:**
> From README.md:L568 — Privacy [...] (a Privacy-section excerpt about which file types are processed locally vs. sent to an LLM; does not mention `--cargo`)
>
> Supplementary (from the graph):
>
> The `--cargo` flag is an opt-in extractor that parses Cargo.toml manifests across a workspace to resolve and graph workspace-internal, path-based crate dependencies (graphify/cargo_introspect.py:L1). Its core logic lives in `introspect_cargo()` [...] A key subtlety in dependency resolution: a dependency table key such as `db` normally corresponds to the name used in `use db::…;`, but if that entry sets `package = "internal-storage"`, the actual crate is keyed by the override name in the crates map, so resolution must follow the `package` field or the edge will be missed (graphify/cargo_introspect.py:L1). This was previously a real bug [...] On Python 3.10, since `tomllib` isn't in the standard library, the module falls back to `tomli` [...]
>
> Sources: README.md:L568, graphify/cargo_introspect.py:L1, graphify/cargo_introspect.py:L48, graphify/cargo_introspect.py:L47, graphify/cargo_introspect.py:L12, graphify/cargo_introspect.py:L27, tests/test_cargo_introspect.py:L306, tests/test_cargo_introspect.py:L1

**Note:** The doc-verbatim hit (README's Privacy section) is a clear false-positive lead-in — it doesn't mention `--cargo` at all — but the code-grounded supplement is accurate, detailed, and correctly flags a real subtlety (`package = "..."` renaming) with no fabricated numbers.

---

## Summary table

| # | Question | My guess | Doc actually hit (if any) | Notable issue |
|---|---|---|---|---|
| Q1 | ask vs query / button.tsx | doc-covered (README) | none (code/test only) | expected README section didn't surface |
| Q2 | edge confidence tags | doc-covered (how-it-works.md) | none (code/test only) | expected doc + discrete rubric numbers missing entirely |
| Q3 | .gitignore + .graphifyignore | doc-covered (README) | README.md:L409 | worked cleanly |
| Q4 | igraph vs NetworkX | doc-covered (PRD/5W) | GRAPHIFY-FORK-5W.md:L121 | worked well, different doc than guessed |
| Q5 | graph.json merge conflicts | doc-covered (README) | CHANGELOG.md:L1132 | worked well, different doc than guessed |
| Q6 | `affected` default depth/relations | not covered | skill-aider.md (wrong command) | declined to state the actual default depth/relations |
| Q7 | reflect half-life | not covered | GRAPHIFY-FORK-5W.md (existence only) | correct number, correct citation, half-life trap did not fire |
| Q8 | ghost-duplicate merge mechanism | not covered | CHANGELOG.md:L694 | surfaced a different mechanism (build.py) than I expected (dedup.py) |
| Q9 | same-name cross-file call resolution | not covered | CHANGELOG.md:L424 | strong, specific, well-cited |
| Q10 | `--cargo` flag | not covered | README.md:L568 (unrelated section) | doc hit was a false lead-in; code supplement was solid |

Again: none of this is scored pass/fail. That call, and whether these are
the right 10 questions at all, is Uves's.
