> Source audit: [26-08-22-audit-biography-regen2](./26-08-22-audit-biography-regen2.md)
> Updated: 26-08-22 · 3/35 done

- [ ] **(A1, P0)** Sprawl bio: strip or contextualise the "38k stars / 400k+ downloads / 1900+ waitlist" commit quote and the "78 contributors" / "Enterprise rebrand" narration in §5 Era 2; carry the intro's imported-history hedge into every era.
- [ ] **(A2, P0)** Sprawl bio: resolve the graphify/sprawl naming collapse — render the top-level rename (`cb9704bca`, 2026-08-09) explicitly before header line 3, and stop renaming `graphify/` → `sprawl/` forward in eras where `sprawl/` did not exist.
- [ ] **(A3, P0)** FastAPI bio: remove `rsl-siege-manager` and `karpathy-repos` from §6 "How this repo compares" (both .md and .html); drop or reframe the nodes/file ranking that puts FastAPI last behind a 6-file synthetic.
- [ ] **(A4, P0)** Generator: make .md and .html share one era-labelling pass so chapter titles and summaries are identical across formats for the same run.
- [ ] **(A5, P0)** Sprawl bio: fix the six dead `[PR #…]` links (#1276, #1344, #1000, #1125, #1253, #1260) — point them at the org the run log used for detail (`Graphify-Labs/graphify`) or drop them.
- [ ] **(A6, P0)** Product: ship — create the public `origin` repo, tag, release to PyPI, publish the launch post (carries forward 26-08-13 A9).
- [ ] **(A7, P1)** Generator: remove `labelled by claude-cli` from visible prose (18× fastapi HTML / 9× md / 9× sprawl); keep it in a tooltip, `<details>`, or methodology footer.
- [ ] **(A8, P1)** Generator: replace the "See the oldest surviving code section above for why this file exists." fallback (6× sprawl / 5× fastapi) with a real one-liner, or merge/delete the entry.
- [ ] **(A9, P1)** Generator: stop truncating sentences mid-word with `…` (12× fastapi, plus one SVG tooltip) — raise the per-bullet budget or cut at sentence boundary.
- [ ] **(A10, P1)** FastAPI bio: fix "Buried: 13 — 6 deleted, 4 reverts, 2 abandoned" to include the 1 deprecated entry so the breakdown sums to the headline.
- [ ] **(A11, P1)** Sprawl bio: fix the `d2d1f68ff` misattribution under `test_export.py` (guard was made fail-safe, not added; commit concerns `detect()`/`to_json`) and stop citing one commit for two unrelated incidents.
- [ ] **(A12, P1)** Sprawl bio: stop §2 and §4 being ~45% test files — weight production files up or cap test files per section; §4 must not crown a winner it then disqualifies.
- [ ] **(A13, P1)** FastAPI bio: dedupe `tests/test_jsonable_encoder.py` against `encoders.py` — the five repeated commits (`aadfcce76`, `2dc769b12`, `d4608a00c`, `eb2e18336`, `20f40b29c`).
- [ ] **(A14, P1)** Generator: stop filing files-still-in-tree under "Abandoned" with the identical apology (3× sprawl, 2× fastapi) — rename the category or move them to scars.
- [ ] **(A15, P1)** FastAPI bio: split `Steady-State Maintenance` (4,297 commits / 56% of history / 2.5 years) into 2–3 real eras.
- [x] **(A16, P1)** Product: fix `test_github_enrichment.py::test_live_a_second_pass_over_the_same_node_makes_no_requests` (`assert 1 == 0` — one uncached request on a warm pass).
- [x] **(A17, P1)** Product: re-lead README with the why-mining wedge and "`git blame` tells you who. This tells you why."; move archaeology above line 540.
- [ ] **(A18, P1)** Product: re-run the `ask` gate (T3.5) against the 3,464-file project the criterion names, and get one outside maintainer to confirm at least one fastapi scar story before calling R1 passed.
- [ ] **(A19, P2)** Generator: footnote the `--no-merges` commit-count rule (fastapi 7,644 vs 7,657; sprawl 1,335 vs 1,396).
- [ ] **(A20, P2)** Generator: use author date rendered in the author's offset to stop UTC off-by-one (`0cf596aa8`, `c5fd75a32`).
- [ ] **(A21, P2)** Generator: add `<a class="anchor">` permalinks to collapsed scar entries (fastapi: last 6 of 10 missing).
- [ ] **(A22, P2)** Generator: clean map-legend disambiguator suffixes (`(2)`, `(4)`, `(near …)`), merge case-duplicate regions (`FastAPI` / `fastapi`), and stop bare symbols (`UploadFile`, `Depends`, `Query`) becoming regions.
- [ ] **(A23, P2)** Generator: remove the "(summed per file, not shared history)" parenthetical (6×) and hide the "8 of N" cap counter.
- [ ] **(A24, P2)** Sprawl bio: reconcile "4.3 months old" (header) with "4.5 months ago" (§60 seconds) for 2026-04-03.
- [ ] **(A25, P2)** FastAPI bio: name the top author when they hold >50% of commits instead of "none is singled out here".
- [ ] **(A26, P2)** Product: rebalance attention — next engineering cycle goes to drift + reflect (the moat), not `exporters/biography.py` (6,663 lines).

## Suggested enhancements

- [ ] F1 — Provenance banner: detect top-level rename / imported history (author-count discontinuity, `--github` org ≠ `detail from` org) and emit a one-paragraph note above the header, propagating the hedge into every era.
- [ ] F2 — Private-corpus guard for the comparison table: compare only against public GitHub repos or a vetted allowlist; otherwise render "N private repos" anonymised.
- [ ] F3 — Single era-labelling pass shared by all exporters: compute era titles/summaries once in the biography model; every format renders the same object.
- [ ] F4 — Cross-file incident dedupe: key incidents by commit hash, appear at most once in scars, prefer the production file over its test.
- [ ] F5 — Sentence-boundary truncation with a visible "(more)" that expands in HTML instead of `…` mid-word.
- [ ] F6 — Era splitting on detectable events (major dependency bumps, docs-toolchain migrations, top-author handover) with a max-share cap per era.
- [ ] F7 — External validation pass: send the fastapi biography's top 5 scar stories to one outside maintainer (or post as a discussion) before calling R1 passed.
- [x] F8 — README re-lead: why-mining wedge and the "git blame tells you who…" line at the top; installer matrix and translations below the fold.
- [ ] F9 — Use fastapi, not sprawl, as the launch showcase: its mining verified 15/15; the sprawl biography's imported-history problem (A1, A2) is not fixable by polish.
