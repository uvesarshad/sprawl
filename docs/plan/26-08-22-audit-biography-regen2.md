# Audit — biography regen2 publish-readiness & 5W fit

> Date: 26-08-22 · Inputs: `sprawl-out/biographies-regen2/{sprawl,fastapi}-biography.{md,html}`, run logs, `docs/plan/GRAPHIFY-FORK-5W.md`, live `git`/`gh` checks.
> Question 1: "would I publish these unedited?" — **No, neither.**
> Question 2: "does sprawl satisfy the 5W problem statement?" — **As engineering, yes (14/19 satisfied, 3 partial, 2 not). As a product, not yet — it has not shipped.**

Findings are grouped by where the fix lives: **generator** (fixes both biographies), **sprawl biography**, **fastapi biography**, **product/5W**. Severity: P0 = blocks publishing / at risk, P1 = should fix, P2 = nice-to-have.

---

## P0

### A1 (P0, sprawl bio) — Narrates a history the public repo cannot corroborate
§5 Era 2 quotes verbatim a commit: *"update product site: fix pip install package name to graphifyy, update stats to 38k stars / 400k+ downloads / 1900+ waitlist"*. §5 also states "78 contributors" and an "Enterprise rebrand". `gh repo view uvesarshad/graphify` → created 2026-07-28, 0 stars, 0 forks, 0 PRs. The intro hedges ("what a history imported, forked or squashed in from somewhere else looks like"); §5 drops the hedge and narrates as fact. Published against a 0-star repo this reads as fabrication.

### A2 (P0, sprawl bio) — Naming collapse: the biography is about "graphify"
`graphify` appears 136× in the .md vs `sprawl` 40× (HTML: 143× / `uvesarshad` 101×). Header line 3 links `https://github.com/uvesarshad/graphify`; body text says `.graphifyignore`, "A full graphify update evicted every edge…". Era 1 mixes both in one line (`` mostly `sprawl` (367 file touches) … `skills/graphify` (20), `src/graphify` (14) ``) — the top-level dir is renamed forward to `sprawl` while sibling paths keep the old name; `git ls-tree ce47198be` shows no `sprawl/` existed in April. The rename commit (`cb9704bca`, 2026-08-09) is never mentioned.

### A3 (P0, fastapi bio) — Private benchmark corpus published by name
§6 "How this repo compares" prints `rsl-siege-manager` and `karpathy-repos` rows, in both .md and .html. The table's only conclusion is that FastAPI ranks last on nodes/file (2.7) behind a 6-file synthetic (24.0) — a metric artifact presented as a comparison.

### A4 (P0, generator) — .md and .html from the same run disagree on every chapter
FastAPI, same timestamp: all nine era titles and summaries differ (`Founding Feature Sprint` vs `Early rapid feature growth`, `Community Explosion` vs `Contributor explosion and refinement`, `Steady-State Maintenance` vs `Long-tail maintenance and translations`). Era labelling is evidently run twice; the two formats must share one labelling pass.

### A5 (P0, sprawl bio) — Six dead PR links
`[PR #1276]`, `#1344`, `#1000`, `#1125`, `#1253`, `#1260` all 404 on `uvesarshad/graphify`. Commit links resolve. Either the PR numbers belong to the upstream org (`Graphify-Labs/graphify`, which the run log shows as the detail source) and need that base URL, or they should be dropped.

### A6 (P0, product) — Not shipped; every install path points at a package nobody can fetch
No `origin` remote (only `upstream` → graphify), nothing on PyPI, no launch post. D1 (open-source, viral distribution) was the load-bearing decision of the 5W and is the one thing untested. Carries forward from `26-08-13-tasks-publish-readiness.md` A9.

## P1

### A7 (P1, generator) — `labelled by claude-cli` leaks into reader-facing prose
18× in fastapi HTML / 9× md; 9× in sprawl. Backend plumbing in body text. Belongs in a tooltip, `<details>`, or methodology footer.

### A8 (P1, generator) — "See the oldest surviving code section above for why this file exists." stub
6× in sprawl, 5× in fastapi — including under the fastapi marquee "load-bearing hack". Six of ten scarred-file entries in sprawl say literally nothing. Fallback should merge, delete, or produce a real one-liner.

### A9 (P1, generator) — Sentences truncated mid-word with `…`
12 instances in fastapi, including a trap that dies on its punchline: *"avoiding flattening dependencies purely to compute body fields — a ~4.1x…"*. Also one SVG tooltip truncates mid-token (`replace_code_includes_with_placeholders…`). Raise the per-bullet budget or truncate at sentence boundary.

### A10 (P1, fastapi bio) — Front-page arithmetic error
"Buried: 13 approaches tried and gone — 6 deleted, 4 reverts, 2 abandoned" = 12; graveyard also has `### Deprecated (1)` omitted from the breakdown. Both formats.

### A11 (P1, sprawl bio) — Misattributed scar, commit cited twice for two unrelated bugs
`d2d1f68ff` is cited under two different files for two different incidents. The `test_export.py` claim ("…until a shrink guard was added") contradicts the commit body: the guard existed (#479) and was fail-open; this commit made it fail-safe, and it concerns `detect()`/`to_json`, not exporters.

### A12 (P1, sprawl bio) — ~45% of the document is about test files
§2 (scarred) and §4 (load-bearing) are almost entirely test files; the doc admits it twice ("Every file below is a test file", "`tests/test_languages.py` is a test file, not production code…"). §4 crowns a winner and then disqualifies it. Either weight production files up or cap test files per section.

### A13 (P1, fastapi bio) — Scar chapter is ~50% a reprint
`tests/test_jsonable_encoder.py` reuses five incidents verbatim from `encoders.py` (`aadfcce76`, `2dc769b12`, `d4608a00c`, `eb2e18336`, `20f40b29c`). Dedupe incidents across files; a test file and the module it tests share commits by construction.

### A14 (P1, generator) — Graveyard "Abandoned" headstones are for files still in the tree
sprawl: 3 of 10 entries carry the identical apology *"This file is still in the tree — the approach described above is what did not survive, not the file itself."* (2× in fastapi). A graveyard whose dead are all alive; either rename the category or move these to scars.

### A15 (P1, fastapi bio) — One era holds 56% of all history
`Steady-State Maintenance … 4,297 commits` spans 2024-01 → 2026-08 in one bland paragraph vs 635 commits for the founding era. Era segmentation should cap commit share or split on detectable events (Pydantic v2 migration, Zensical docs move).

### A16 (P1, product) — Real caching bug against PRD R2
`tests/test_github_enrichment.py::test_live_a_second_pass_over_the_same_node_makes_no_requests` fails: `assert 1 == 0` — one uncached GitHub request on a warm second pass. (The other two suite failures, `test_falkordb_integration.py` ×2, are environmental: local Redis without the graph module.) Suite: 3 failed / 5079 passed / 4 skipped.

### A17 (P1, product) — README still leads with graphify's headline
"turn any folder of code, docs, papers, images, or videos into a queryable knowledge graph". Archaeology first appears at line 540 of 1009; the 5W positioning line ("`git blame` tells you who. This tells you why.") appears nowhere. A graphify user's second reaction is "is this just graphify with extra commands?" — because the README says so.

### A18 (P1, product) — `ask` gate and R1 gate were self-graded on the author's own repos
T3.5 passed 9/10 against sprawl's own unusually well-documented repo, not the 3,464-file project the criterion names (the verdict file admits this). R1 (≥5 maintainer-credible scar stories) was graded by agents on repos the author owns or picked; no outside maintainer has confirmed a scar story.

## P2

### A19 (P2, generator) — Commit-count header undocumented
fastapi header "7,644 commits" vs `git rev-list --count HEAD` = 7,657; sprawl "1,335" vs 1,396. Both are `--no-merges`; footnote the rule.

### A20 (P2, generator) — Date off-by-one from UTC rounding
sprawl graveyard `0cf596aa8 · 2026-05-30` (author date `2026-05-31 00:10 +0100`); fastapi `c5fd75a32 · 2026-02-05` (committer date; GitHub shows 2026-02-06). Pick author date, render in the author's offset.

### A21 (P2, generator) — Missing permalink anchors on collapsed scar entries
fastapi: last 6 of 10 scar entries (`applications.py`, `encoders.py`, `oauth2.py`, `openapi/models.py`, `v2.py`, `test_jsonable_encoder.py`) lack the `<a class="anchor">` the first four have.

### A22 (P2, generator) — Map legend leaks disambiguator suffixes and case-duplicate regions
`fastapi/routing.py (2) — 62 nodes`, `tests (4) — 38 nodes`, `tests (near fastapi/security/) — 42`; regions named both `FastAPI` (113) and `fastapi` (90); bare symbols `UploadFile`, `Depends`, `Query` as regions.

### A23 (P2, generator) — Spec-speak in prose
"N files removed together, N commit touches between them in total (summed per file, not shared history)" 6× in sprawl; "8 of 41 / 8 of 28 / 8 of 27 / 8 of 19 / 8 of 13 / 8 of 13 / 8 of 12" shows the cap as a stuck counter.

### A24 (P2, sprawl bio) — Age stated two ways for the same date
Header "4.3 months old" vs §60 seconds "4.5 months ago", both for 2026-04-03.

### A25 (P2, fastapi bio) — No human is ever named
60KB biography of FastAPI never mentions Sebastián Ramírez; instead "This page counts authors, not credit … so none is singled out here." Defensible policy, strange biography. Consider naming the top-1 author when they hold >50% of commits.

### A26 (P2, product) — Attention drift toward the launch artifact
`exporters/biography.py` is 6,663 lines — larger than `excavate.py` + `distill.py` + `drift.py` combined — and both post-build audit cycles (26-08-10, 26-08-13) went almost entirely to biography polish. The artifact has had more engineering than the moat (drift + reflect) it exists to advertise.

---

## Feature suggestions, enhancements & upgrades

- **F1 — Provenance banner.** When `git log` shows a top-level rename or an imported history (author-count discontinuity, org mismatch between `--github` and `detail from`), emit a one-paragraph "this repo was renamed from X on DATE / history imported from Y" note above the header and propagate the hedge into every era.
- **F2 — Private-corpus guard for the comparison table.** Only compare against repos that are public on GitHub (or a vetted allowlist); otherwise render "N private repos" anonymised.
- **F3 — Single era-labelling pass shared by all exporters.** Compute era titles/summaries once in the biography model; .md/.html/any future format render the same object (fixes A4 structurally).
- **F4 — Cross-file incident dedupe.** Key incidents by commit hash; a commit appears at most once in scars, preferring the production file over its test.
- **F5 — Sentence-boundary truncation** with a visible "(more)" that expands in HTML rather than `…` mid-word.
- **F6 — Era splitting on detectable events** (major dependency bumps, docs-toolchain migrations, top-author handover) with a max-share cap per era.
- **F7 — External validation pass.** Send the fastapi biography's top 5 scar stories to one outside maintainer (or post the biography as an issue/discussion) before calling R1 passed.
- **F8 — README re-lead.** Move the why-mining wedge and the "git blame tells you who…" line to the top; push the inherited installer matrix and translations below the fold.
- **F9 — Use fastapi, not sprawl, as the launch showcase.** The fastapi mining verified 15/15 claims; the sprawl biography carries the imported-history credibility problem (A1, A2) that no amount of polish fixes.
