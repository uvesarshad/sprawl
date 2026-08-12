# Biography HTML — Task List

> Source audit: [26-08-10-audit-biography-html](./26-08-10-audit-biography-html.md)
> Updated: 26-08-10 · 0/35 done — rebuild pass **in flight** (agent working `sprawl/exporters/biography.py`); items marked ⏳ are in that pass's scope and will be ticked as it confirms them. Owner decision on 26-08-10: **apply all of `## Feature suggestions, enhancements & upgrades`** (F1–F9), and preserve everything listed under the audit's "What is genuinely good (do not break this)".

## Do not break (carried from audit §"What is genuinely good")

The ranking/selection logic is the product and is out of scope for every task below: `_story_interest`, `_ABANDONED_RE`, the CHANGELOG exclusion, `rank_scarred`, `find_load_bearing`, `build_graveyard`, era splitting. Content quality is owner-approved. Escaping discipline in `to_html()` is currently clean — keep it that way.

## P0

- [ ] **(A1, P0)** ⏳ Degenerate/small-repo HTML page prints "Nothing to show here." four times, breaking the module's own stated contract — Markdown already does this correctly, match it.
- [ ] **(A2, P0)** ⏳ `_md_esc` output interpolated inside backticks in six places: 48/137 code spans in `sprawl-biography.md` (36/149 in fastapi) render literal backslashes.
- [ ] **(A3, P0)** ⏳ Heading semantics broken end to end — `<h2>`s read "Section one".."Section five", `<h1>` swallows the sub-line into its accessible name, graveyard entries have no headings, no `<main>`. Blocks the requested index.
- [ ] **(A4, P0)** ⏳ No `@media print` — page is near-white-on-white (~1.1:1) when printed or saved as PDF.

## P1

- [ ] **(A5, P1)** ⏳ Two-thirds of the file is a static SVG that is decorative on desktop and illegible on mobile.
- [ ] **(A6, P1)** ⏳ Zero outbound links — ~90 SHAs and 14 PR numbers are dead text on a document whose thesis is verifiability. (Same change as F1.)
- [ ] **(A7, P1)** ⏳ Nav exists but is invisible: below the fold, 13 px, 3.7:1 contrast, not sticky, 15 px tap targets.
- [ ] **(A8, P1)** ⏳ Every content cap is visibly binding and the page never admits it — all 10 scarred cards hit `MAX_STORIES_PER_NODE = 4` against badges claiming 42/41/30 (236 claimed vs 40 rendered), plus 22 mid-word truncations with no expand affordance.
- [ ] **(A9, P1)** ⏳ Mined data is computed then discarded by both renderers (eight fields).
- [ ] **(A10, P1)** ⏳ HTML/Markdown parity asserted but not achieved; leaks in both directions.
- [ ] **(A11, P1)** ⏳ Contrast fails WCAG AA on every citation, badge, path chip and caption.
- [ ] **(A12, P1)** ⏳ Single 860 px column in a 1440 px viewport — 40% dead space, 16.7 screens, no orientation. (The 2-column/right-sidebar ask.)
- [ ] **(A13, P1)** ⏳ No collapsibles anywhere; one section alone is 7.8 screens of near-identical cards. (The collapsible-sections ask.)
- [ ] **(A14, P1)** ⏳ Directories stripped from every heading, so `tests/test_extract.py` reads as `test_extract.py`.
- [ ] **(A15, P1)** ⏳ Four different line lengths, two past the readable ceiling.
- [ ] **(A16, P1)** ⏳ Keyboard and assistive-technology support essentially absent.
- [ ] **(A17, P1)** On sprawl's own biography, three of five sections are about the same handful of test files.
- [ ] **(A18, P1)** ⏳ Timeline is the thinnest section on the page and its only chart is a 4 px sliver. (Superseded by F2.)
- [ ] **(A19, P1)** No social preview — a pasted link renders as a bare URL.

## P2

- [ ] **(A20, P2)** Dead CSS custom properties.
- [ ] **(A21, P2)** ⏳ `prefers-color-scheme` not handled; page hard-locked dark.
- [ ] **(A22, P2)** ⏳ `scroll-behavior: smooth` forced with no reduced-motion guard.
- [ ] **(A23, P2)** Graveyard typography inverts its own hierarchy; one entry prints a raw 40-char SHA.
- [ ] **(A24, P2)** 8-cell stat grid eats a full mobile screen and defines none of its terms.
- [ ] **(A25, P2)** ⏳ `role="img"` makes the minimap's 140 tooltips unreachable.
- [ ] **(A26, P2)** The one unescaped interpolation (`bio.minimap.svg`) is undefended by any test.

## Suggested enhancements

- [ ] ⏳ **F1** — Make citations clickable: thread `repo_url` through so every SHA and PR number links out. Highest ROI change in the audit.
- [ ] ⏳ **F2** — A real commit-activity timeline: full-width area chart of weekly commit volume, era boundaries as labelled vertical rules, lulls shaded, era bands tinted, hover/click coupling to the era list. ~3 KB inline SVG, no dependencies. Stretch: a second row showing scar commits over time.
- [ ] ⏳ **F3** — Interactive graph: phase 1 is prose↔map coupling on the existing SVG (`id`/`data-community` on the 140 circles + ~2 KB JS; hover a file → its region pulses, click a region → scroll to mentioning sections) plus a prominent "Open the full interactive graph →" link. Phase 2, opt-in `--interactive-map` flag swapping in a level-0 Sigma canvas — never the default.
- [ ] ⏳ **F4** — "Read this in 60 seconds": a 3–5 bullet generated précis directly under the `<h1>`, from facts already in the `Biography` object.
- [ ] **F5** — Shareable "scar card" per file: permalink anchor (`#scar-tests-test_extract-py`) + copy-link affordance, turning one artifact into ten.
- [ ] **F6** — Comparative framing: a small static percentile table baked into the exporter using the reference graphs in `worked/` ("scar density: 0.18 per file — higher than 3 of the 4 reference repos").
- [ ] **F7** — `--theme light|dark|auto` flag, keeping dark as default, so the artifact embeds in light-themed docs sites and blog posts.
- [ ] **F8** — Markdown that stands on its own: minimap as a top-10-regions table with unicode bars, timeline as a monthly unicode-block sparkline, `<details>` blocks for collapsed content.
- [ ] **F9** — Test the rendered output, not just the model: all-empty render asserting no "Nothing to show here."; Markdown code-span backslash assertion; heading-outline assertion; reflection-driven parity test over `dataclasses.fields(Biography)` that fails when a populated field reaches neither renderer.
