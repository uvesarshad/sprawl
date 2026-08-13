# Biography HTML — Task List

> Source audit: [26-08-10-audit-biography-html](./26-08-10-audit-biography-html.md)
> Updated: 26-08-13 · 35/35 done — rebuild pass **landed**, plus two follow-up rounds on owner feedback (see the audit's two "Follow-up — 26-08-13" sections): the region map became the hero once its 468 regions had real names instead of "Community N", the commit-activity chart moved into the Eras section, and the excavation that the flagship scar section depends on was restored (sprawl 0 → 265 narratives; fastapi regenerated from scratch at 278). Review of those rounds found three defects the brief had not asked about — a pre-existing `_dir_counts` nondeterminism, a field-parity test blind to every numeric field, and a singular/plural bug at exactly one narrated incident — all fixed and pinned. No checkbox below changed state; these were bugfix and data-restoration passes on landed work, not new findings. Every finding and every enhancement is addressed; three carry a documented deviation rather than a straight implementation (A9's `still_present`, A19's `og:image`, F6's scar-density column) and each says why inline. Coverage table with before/after measurements: see the audit's "Resolved in this pass — 26-08-12" section. The ranking/selection logic under "Do not break" was not edited. A live-browser pass on 26-08-13 found and fixed three regressions inside already-ticked items — a nested scrollbar in A12's rail, a leftover-reading kicker from A3, and unstripped Markdown syntax in mined prose that A9's field-surfacing work newly exposed — see the audit's "Follow-up — 26-08-13" section. No checkbox below changed state; this was a bugfix pass on landed work, not new findings.

## Do not break (carried from audit §"What is genuinely good")

The ranking/selection logic is the product and is out of scope for every task below: `_story_interest`, `_ABANDONED_RE`, the CHANGELOG exclusion, `rank_scarred`, `find_load_bearing`, `build_graveyard`, era splitting. Content quality is owner-approved. Escaping discipline in `to_html()` is currently clean — keep it that way.

## P0

- [x] **(A1, P0)** Degenerate/small-repo HTML page prints "Nothing to show here." four times, breaking the module's own stated contract — Markdown already does this correctly, match it.
- [x] **(A2, P0)** `_md_esc` output interpolated inside backticks in six places: 48/137 code spans in `sprawl-biography.md` (36/149 in fastapi) render literal backslashes.
- [x] **(A3, P0)** Heading semantics broken end to end — `<h2>`s read "Section one".."Section five", `<h1>` swallows the sub-line into its accessible name, graveyard entries have no headings, no `<main>`. Blocks the requested index.
- [x] **(A4, P0)** No `@media print` — page is near-white-on-white (~1.1:1) when printed or saved as PDF.

## P1

- [x] **(A5, P1)** Two-thirds of the file is a static SVG that is decorative on desktop and illegible on mobile.
- [x] **(A6, P1)** Zero outbound links — ~90 SHAs and 14 PR numbers are dead text on a document whose thesis is verifiability. (Same change as F1.)
- [x] **(A7, P1)** Nav exists but is invisible: below the fold, 13 px, 3.7:1 contrast, not sticky, 15 px tap targets.
- [x] **(A8, P1)** Every content cap is visibly binding and the page never admits it — all 10 scarred cards hit `MAX_STORIES_PER_NODE = 4` against badges claiming 42/41/30 (236 claimed vs 40 rendered), plus 22 mid-word truncations with no expand affordance.
- [x] **(A9, P1)** Mined data is computed then discarded by both renderers (eight fields).
- [x] **(A10, P1)** HTML/Markdown parity asserted but not achieved; leaks in both directions.
- [x] **(A11, P1)** Contrast fails WCAG AA on every citation, badge, path chip and caption.
- [x] **(A12, P1)** Single 860 px column in a 1440 px viewport — 40% dead space, 16.7 screens, no orientation. (The 2-column/right-sidebar ask.)
- [x] **(A13, P1)** No collapsibles anywhere; one section alone is 7.8 screens of near-identical cards. (The collapsible-sections ask.)
- [x] **(A14, P1)** Directories stripped from every heading, so `tests/test_extract.py` reads as `test_extract.py`.
- [x] **(A15, P1)** Four different line lengths, two past the readable ceiling.
- [x] **(A16, P1)** Keyboard and assistive-technology support essentially absent.
- [x] **(A17, P1)** On sprawl's own biography, three of five sections are about the same handful of test files.
- [x] **(A18, P1)** Timeline is the thinnest section on the page and its only chart is a 4 px sliver. (Superseded by F2.)
- [x] **(A19, P1)** No social preview — a pasted link renders as a bare URL.

## P2

- [x] **(A20, P2)** Dead CSS custom properties.
- [x] **(A21, P2)** `prefers-color-scheme` not handled; page hard-locked dark.
- [x] **(A22, P2)** `scroll-behavior: smooth` forced with no reduced-motion guard.
- [x] **(A23, P2)** Graveyard typography inverts its own hierarchy; one entry prints a raw 40-char SHA.
- [x] **(A24, P2)** 8-cell stat grid eats a full mobile screen and defines none of its terms.
- [x] **(A25, P2)** `role="img"` makes the minimap's 140 tooltips unreachable.
- [x] **(A26, P2)** The one unescaped interpolation (`bio.minimap.svg`) is undefended by any test.

## Suggested enhancements

- [x] **F1** — Make citations clickable: thread `repo_url` through so every SHA and PR number links out. Highest ROI change in the audit.
- [x] **F2** — A real commit-activity timeline: full-width area chart of weekly commit volume, era boundaries as labelled vertical rules, lulls shaded, era bands tinted, hover/click coupling to the era list. ~3 KB inline SVG, no dependencies. Stretch: a second row showing scar commits over time.
- [x] **F3** — Interactive graph: phase 1 is prose↔map coupling on the existing SVG (`id`/`data-community` on the 140 circles + ~2 KB JS; hover a file → its region pulses, click a region → scroll to mentioning sections) plus a prominent "Open the full interactive graph →" link. Phase 2, opt-in `--interactive-map` flag swapping in a level-0 Sigma canvas — never the default.
- [x] **F4** — "Read this in 60 seconds": a 3–5 bullet generated précis directly under the `<h1>`, from facts already in the `Biography` object.
- [x] **F5** — Shareable "scar card" per file: permalink anchor (`#scar-tests-test_extract-py`) + copy-link affordance, turning one artifact into ten.
- [x] **F6** — Comparative framing: a small static percentile table baked into the exporter using the reference graphs in `worked/` ("scar density: 0.18 per file — higher than 3 of the 4 reference repos").
- [x] **F7** — `--theme light|dark|auto` flag, keeping dark as default, so the artifact embeds in light-themed docs sites and blog posts.
- [x] **F8** — Markdown that stands on its own: minimap as a top-10-regions table with unicode bars, timeline as a monthly unicode-block sparkline, `<details>` blocks for collapsed content.
- [x] **F9** — Test the rendered output, not just the model: all-empty render asserting no "Nothing to show here."; Markdown code-span backslash assertion; heading-outline assertion; reflection-driven parity test over `dataclasses.fields(Biography)` that fails when a populated field reaches neither renderer.

## Deviations, recorded rather than silently skipped

Three items landed as something other than the literal recommendation. Each was a
judgement call and each is reversible.

- **(A9)** `OldestEntry.still_present` was **not deleted**. The audit's option was
  "delete or use"; the brief for this pass was additive-schema-only, so it stays
  unused. Every other field in A9's table now renders in both formats.
- **(A19)** `og:image` is **deferred**. It requires an absolute, hosted URL and
  most scrapers reject `data:` URIs — a `file://` artifact has nothing to point
  at. The audit's own recommendation was an opt-in `--og-image URL` flag rather
  than a guess; that flag is not built. Every other meta tag ships.
- **(F6)** The comparison table **does not carry a scar-density column**. All four
  `worked/` corpora report `total_scars == 0` — they are extraction benchmarks
  that were never excavated — so the "higher than 3 of the 4 reference repos"
  line the audit sketched could only have been fabricated. On a document whose
  entire thesis is verifiability that was the wrong trade. The table compares
  graph shape (nodes/file, edges/node) against the four real corpora, the caption
  states plainly why there is no scar column, and the scar figure is framed
  against this repository's own distribution instead. Excavating the reference
  corpora would make the original version buildable and is the obvious follow-up.

Two further notes on how items were interpreted:

- **(A24)** The mobile stat grid keeps eight cells (compact) rather than four plus
  a `<details>`; the four jargon labels gained `<abbr>` definitions. Measured
  outcome: mobile scroll fell from 27.1 to 23.2 screens *while carrying 2.4× the
  content*, so the screen the audit wanted back was recovered a different way.
- **(A25)** `role="img"` is kept on the map rather than removed. Exposing 140
  circles as list items would make a decorative thumbnail the noisiest thing in a
  screen reader's rotor; the audit's alternative — a visually-hidden list of
  region names as the accessible equivalent — is what shipped.
