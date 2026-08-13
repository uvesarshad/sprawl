# Audit — `sprawl biography` HTML output

> Scope: `sprawl/exporters/biography.py` (2382 lines) and the two shipped artifacts
> `sprawl-out/biographies/sprawl-biography.html` (127,325 B) and
> `sprawl-out/biographies/fastapi-biography.html` (132,418 B), plus their `.md` siblings.
> Method: source read + rendered inspection in Chrome (desktop 1440×900, mobile 390×844×3,
> forced light scheme), computed-style and contrast measurement, degenerate-state render.
> Read-only: no generator code was changed and no artifact was regenerated.

**Verdict in one line.** The prose, the ranking and the escaping are the good parts and must
survive the redesign. Everything wrapped around them — the document outline, the navigation,
the layout, the empty states, the print path and the Markdown twin — is either broken or
built for a document a quarter of this length.

**Counts.** 26 findings: **4 P0**, **15 P1**, **7 P2**.

---

## What is genuinely good (do not break this)

Listing this first because four of the recommendations below touch the same code paths.

- **Escaping discipline holds.** Every interpolation in `to_html()` goes through `_esc()`
  (`biography.py:219`) — clean, then `html.escape(quote=True)`. I traced every `f`-string in
  `to_html()` (`:1873–2120`): the only raw interpolation is `bio.minimap.svg` (`:1918`), and
  `build_minimap()` escapes its two variable sinks — the tile `<title>` (`:1572`) and the
  `fill` colour (`:1574`). The `_short_date` regression (`:465`, returns raw input when
  unparseable) is correctly re-escaped at every call site, and `_md_date` (`:2128`) exists
  specifically to close it on the Markdown side. Truncation happens in `_clean()` *before*
  `html.escape()`, so a cap can never bisect an entity. No new XSS finding.
- **The ranking logic is the product.** `_story_interest` (`:722`), the
  `_CONSEQUENCE_WORDS`/`_TRIVIA_WORDS` split, the `_ABANDONED_RE` phrase-not-word rule
  (`:159`), the `_is_noise_path` vendored/lockfile filter and the CHANGELOG exclusion in
  `rank_scarred` (`:801–808`) are each answering a real failure the comments document. The
  scar narratives on both repos read like an incident review, not a commit log. This is why
  the owner approved the content; none of the recommendations below touch it.
- **Determinism and self-containment.** No CDN, no webfont, no network. Confirmed: zero
  external references in both files. Keep this property through any redesign — it is what
  makes the artifact pasteable.
- **The `Biography` dataclass split** between `build_biography()` and the two pure renderers
  is the right architecture. Every fix below is a renderer change; none needs the miner.

---

# Findings

## P0

### A1 (P0) — The degenerate HTML page says "Nothing to show here." four times, breaking the module's own stated contract

**What's wrong.** `biography.py:39–41` promises: *"A graph with no excavation at all renders a
complete page whose sections say, specifically, what is missing and which command produces
it."* The HTML renderer does not do this. Only the `oldest` section falls back to
`bio.gaps["history"]` (`:2048`); `scarred`, `graveyard`, `load_bearing` and `timeline` pass
only their own key (`:2058`, `:2068`, `:2078`, `:2087`), so when those keys are absent
`_section()` prints its literal default, `"Nothing to show here."` (`:1862`). Markdown's
`gap()` helper (`:2194`) *does* chain to `history` for every section, so the two formats
diverge exactly where it matters most.

**Evidence.** Rendered `Biography(stats=RepoStats(name="tiny-repo"), gaps={"history": ...})`
through `to_html()`:

```
class="empty">tiny-repo is not a git repository (or has no commits), so every history-derived section is empty.
class="empty">Nothing to show here.
class="empty">Nothing to show here.
class="empty">Nothing to show here.
class="empty">Nothing to show here.
```

The same object through `to_markdown()` prints the informative sentence five times.

Second defect in the same state: the hero emits an orphan caption for a map that was never
rendered — `<div class="map">` is conditional on `bio.minimap.svg` (`:1918`) but the caption
at `:1919` is unconditional, producing the standalone sentence
*"0 regions of the codebase, placed where the graph puts them."*

**Why it matters.** A stranger's first run of `sprawl biography` is most likely a small,
un-excavated repo. That run currently produces a page that shrugs four times. This is the
worst possible first impression and it is the *opposite* of the behaviour the module
documents and the tests assert on the `Biography` object (`tests/test_biography.py:647–664`
check `bio.gaps`, never the rendered HTML).

**Recommendation.** Give `to_html()` the same fallback chain as `to_markdown()`'s `gap()`:
`bio.gaps.get(id) or bio.gaps.get("history") or <a section-specific sentence naming the
command>`. Never ship the bare `"Nothing to show here."` default — make it unreachable, or
delete the parameter default and require a real string. Make the hero caption conditional on
`bio.minimap.svg` alongside the `.map` div. Add a parity test that renders an all-empty
`Biography` through both renderers and asserts neither contains the string
`"Nothing to show here."`.

---

### A2 (P0) — Markdown emits literal backslashes inside code spans; one third of all paths render corrupted

**What's wrong.** `_md_esc()` (`:234`) backslash-escapes `` \`*_[]<>|# ``, which is correct
for running prose. Its output is then interpolated *inside backticks* in six places —
`:2210`, `:2239`, `:2264`, `:2282`, `:2329`, and the `_cite_md` sha at `:2143`. Inside a
CommonMark code span a backslash is a literal character, not an escape, so the escaping
inverts into corruption.

**Evidence.** `sprawl-out/biographies/sprawl-biography.md`:

```
### test\_languages.py

`tests/test\_languages.py`
```

The heading is correct. The code span is not — GitHub renders it as
`tests/test\_languages.py`. Measured: **48 of 137 code spans corrupted in
`sprawl-biography.md`, 36 of 149 in `fastapi-biography.md`** (185 backslashes total in the
sprawl file). Every Python test path is affected, which is most of the sprawl document.

**Why it matters.** The `.md` output is the format that gets pasted into a README, an issue,
or a launch post. It is currently visibly broken in the one place a reader checks for
credibility — the file paths.

**Recommendation.** Add a `_md_code(value, limit)` helper that `_clean`s, strips backticks
(or pads the fence to `` `` `…` `` when the content contains one) and does **not**
backslash-escape, and use it at all six code-span sites. Keep `_md_esc` for prose. Add a test
asserting no `\` appears between a matched pair of backticks in either fixture.

---

### A3 (P0) — Heading semantics are broken end to end, which blocks the requested index

**What's wrong.** Three separate defects that compound:

1. `<h1>` swallows the sub-line. `:1915` emits
   `<h1>{name}<span class="sub">{subline}</span></h1>`. The h1's accessible name is measured
   as `"sprawl388 of its files have had their history excavated. This is what that histo…"`.
2. Every `<h2>` is an ordinal, not a title. `:2042`, `:2052`, `:2062`, `:2072`, `:2082` pass
   `"Section one"`…`"Section five"` as the `kicker`, which `_section()` renders as the `<h2>`
   (`:1865`); the actual title ("The oldest code still standing") is a `<p class="lede">`.
   Measured `h2` text content on the rendered page: `["Section one","Section two","Section
   three","Section four","Section five"]`.
3. Graveyard entries carry no heading at all (`:1979–1987` emits `<li>` with two `<span>`s).
   Measured: `#graveyard h3` count = **0**, while `#oldest`, `#scarred` and `#timeline` all
   use `<h3>`.

**Evidence.** Full measured outline of the rendered sprawl page:
`H1:"sprawl388 of its files…"` → `H2:"Section one"` → `H3:README.md`, `H3:test_languages.py`,
… → `H2:"Section two"` → … → `H2:"Section three"` (no children) → `H2:"Section four"` →
`H2:"Section five"`. Also: no `<main>` landmark, `document.querySelector('main')` = `null`.

**Why it matters.** This is the direct blocker for the owner's request #1. Any TOC — one you
generate, one a browser extension generates, one a screen reader's rotor generates, one
GitHub generates from the `.md` — reads "Section one, Section two, Section three". The
Markdown twin is *correct* here (`## 1. The oldest code still standing`, `:2198`), so the
HTML is strictly worse than its own sibling.

**Recommendation.** Change `_section()` to emit `<p class="kicker">{ordinal}</p>` +
`<h2 class="lede">{title}</h2>`, keeping the exact current visual (the kicker styling moves
from `h2` to `p`, the lede styling moves from `p` to `h2` — pixel-identical, semantically
correct). Move the hero sub-line out of `<h1>` into a sibling `<p class="sub">`. Give each
graveyard entry an `<h3>` carrying its path. Wrap the sections in `<main>`. Do this **before**
building the TOC — the TOC then falls out of the h2/h3 tree for free.

---

### A4 (P0) — The page is unreadable when printed or saved as PDF

**What's wrong.** No `@media print` block exists (`grep '@media print'` = 0 in both files).
The palette is hard-dark: `--bg: #0f0f1a`, `--ink: #e8e8f0` (`:1721–1723`). Chrome's print
default is *"Background graphics: off"*, which drops the `body` background to white and keeps
`color: #e8e8f0` — a contrast ratio of roughly **1.1:1**, i.e. effectively blank paper.

**Why it matters.** "Save as PDF" is how a launch artifact gets attached to an email, dropped
in a Notion doc, or sent to someone who will not click a link. Right now that produces 15,020
px of near-invisible text plus a 560×560 dark square.

**Recommendation.** Add a `@media print` block that inverts the tokens to an ink-on-paper set,
sets `section { break-inside: avoid-page }`, expands any collapsed `<details>` (`details {
display: block } details > *:not(summary) { display: revert }`), prints link targets via
`a[href^="http"]::after { content: " (" attr(href) ")" }`, and drops the minimap to a
page-width block. Roughly 25 lines of CSS.

---

## P1

### A5 (P1) — Two-thirds of the file is a static SVG that is decorative on desktop and illegible on mobile

**What's wrong.** The hero minimap dominates the artifact on every axis:

| | sprawl | fastapi |
|---|---|---|
| total bytes | 126,851 | 131,920 |
| SVG bytes | 86,766 (**68%**) | 91,797 (**70%**) |
| `<circle>` / `<line>` elements | 140 / 667 | 140 / 718 |
| CSS | 5,441 | 5,441 |
| everything else (all five sections + hero + footer) | 34,644 | 34,682 |

Measured in the DOM: **950 of 1,458 total elements (65%) live inside the SVG.** Gzipped the
SVG is only 8.4 KB of a 21.8 KB page, so this is a DOM-and-raw-file problem, not a bandwidth
problem — but the raw file size is what matters for the "paste it in an email" use case.

At 390 px the SVG renders at **358×358 px** for 140 discs and 667 edges (measured). It is
confetti. `MINIMAP_MAX_TILES = 140` (`:106`) was tuned against a 560 px viewBox; nobody tuned
it for a phone. `role="img"` (`:1545`) additionally makes the 140 `<title>` tooltips — the
map's only interaction — unreachable by keyboard and screen reader (see A25).

**Why it matters.** The single heaviest, most prominent element on the flagship artifact is
inert on desktop and unreadable on mobile, and it is what a reader sees for the first 2.5
screens on a phone before any prose.

**Recommendation.** Two moves, in order. (1) Make the tile count responsive: emit the tiles
sorted largest-first with a `data-rank`, and hide ranks > ~40 under `@media (max-width: 640px)`
so the phone gets a readable 40-disc map from the same markup. (2) Make it interactive — see
**A26/F3** and the feature section for the full assessment of the Sigma.js option; the cheap
version is 2 KB of JS over the SVG you already have.

---

### A6 (P1) — Zero outbound links: the citations that carry the artifact's credibility are dead text

**What's wrong.** `document.querySelectorAll('a')` returns **5** on a 15,020 px page, all of
them the in-page nav. There is not one link to a commit, a PR, the repository, the real graph
viz, or sprawl itself. `_cite_html()` (`:1830`) emits `PR #10253 · 571c7a7ab · 2023-09-15` as
a `<span class="cite">`. The fastapi biography contains **14 PR numbers** and ~90 SHAs, none
clickable.

**Why it matters.** The entire positioning line is *"git blame tells you who. This tells you
why"* — and every "why" is backed by a citation the reader cannot verify in one click. The
remote URL is already known at generation time: `cli.py` resolves `looks_remote` from a
GitHub URL or `owner/repo` before cloning (`cli.py:4770`), and a local repo's `origin` is one
`git remote get-url` away. This is the cheapest credibility upgrade available and it is
currently zero.

**Recommendation.** Thread an optional `repo_url` through `build_biography()` → `Biography`
→ both renderers. When present, render `_cite_html` bits as
`<a href="{repo_url}/commit/{sha}">` and `<a href="{repo_url}/pull/{n}">`; when absent, keep
today's plain text verbatim. Escape the URL through `_esc` and refuse anything that is not
`https://` + a known host, so a poisoned remote cannot inject a `javascript:` href. While
there: link the hero to `graph.html` (the real viz), and put a single "Generated by sprawl"
link in the footer.

---

### A7 (P1) — The nav exists but is invisible: below the fold, 13 px, 3.7:1, not sticky, 15 px tap targets

**What's wrong.** There *is* a nav (`:2091–2096`) — the owner's "add index" request is really
a report that it does not work. Measured on the rendered page at 1440×900:

- Position: `top: 1415 px`. The fold is 900 px. **The reader never sees it** unless they
  scroll past the entire hero and the 560 px minimap first.
- `font-size: 13px`, `color: rgb(107,107,133)` on `rgb(15,15,26)` = **3.69:1** (fails WCAG AA
  1.4.3, which needs 4.5:1). Link colour `--accent` #4E79A7 = **4.18:1**, also failing.
- Not sticky, no scroll-spy, no section numbers, no progress indicator.
- Mobile tap targets measured at `73×15`, `80×15`, `62×15`, `329×36`, `26×15` px. WCAG 2.5.8
  wants 24×24 minimum; Apple and Google want 44–48. Four of five fail.
- It sits *between* the hero and section one with a top margin of 26 px and no visual
  separation — it reads as a caption, which is literally what its class says
  (`class="caption"`).

**Why it matters.** 16.7 screens of desktop scroll (27.1 on mobile) with no persistent
wayfinding. A stranger who lands mid-document has no idea where they are or what else exists.

**Recommendation.** This is owner request #1 and it merges with request #4. Promote the nav
out of the flow into a persistent rail (see A12) with: real section titles from A3, a
scroll-spy active state, an item count per section (`Most scarred · 10`), and a reading
progress bar. Raise `--faint` to at least #8b8ba8 (4.6:1) for anything used as body-adjacent
text. Give the links `padding: 8px 4px` so the tap target clears 24 px even in the mobile
inline fallback.

---

### A8 (P1) — Every content cap is visibly binding, and the page never admits it

**What's wrong.** `MAX_STORIES_PER_NODE = 4` (`:79`). Measured across the rendered scarred
sections — the cap is hit **10 out of 10 times on both repos**:

```
sprawl                              fastapi
test_extract.py    badge=42  shown=4     dependencies/utils.py badge=53  shown=4
test_detect.py     badge=41  shown=4     routing.py            badge=46  shown=4
README.md          badge=30  shown=4     openapi/utils.py      badge=22  shown=4
test_watch.py      badge=27  shown=4     fastapi/utils.py      badge=18  shown=4
… (all ten at 4)                          … (all ten at 4)
TOTAL badge=236  narratives rendered=40  TOTAL badge=218  narratives rendered=40
```

Separately, `_clean()` truncates at `MAX_TEXT_CHARS = 1200` and upstream `distill.py`
truncates further, producing **22 visible mid-word ellipses on the sprawl page and 15 on
fastapi**, e.g. *"which recur across many languages and resol…"* and *"differing between
mac…"*. There is no way to see the rest of any of them.

**Why it matters.** The page advertises "42 scar commits", shows four, and never says so. A
reader who counts feels short-changed; a reader who doesn't count is silently under-informed.
And a mid-word `resol…` in the hero section of a launch artifact reads as a bug, not a
design choice.

**Recommendation.** This is exactly what owner request #2 solves. Keep 4 stories *visible*,
put the remainder behind `<details><summary>+38 more incidents</summary>` and raise
`MAX_STORIES_PER_NODE` to ~12 for the hidden set. Same treatment for truncated prose: render
the clamped text with a `<details>` carrying the full string when
`len(raw) > displayed`. Never truncate mid-word — break on the last space before the limit.
Raise `MAX_OLDEST` (8) and `MAX_SCARRED_NODES` (10) only if the extras go behind a collapse;
the visible defaults are correctly conservative.

---

### A9 (P1) — Mined data is computed and then discarded by both renderers

**What's wrong.** Fields populated by `build_biography()` and never reaching either output:

| Field | Populated at | Rendered? | Cost of the loss |
|---|---|---|---|
| `OldestEntry.why` | `:976` | **never, either format** | The "why does this file exist" answer for the eight oldest files — the project's entire positioning line, mined and dropped |
| `Era.sample_subjects` | `:1272` | only fed to the LLM prompt (`:1307`) | 14 real commit subjects per era; the single richest untapped source of "more elaborative" |
| `Era.labelled_by` | `:1398` | never | Reader cannot tell an LLM-written era label from a date-range fallback, on a document that cites everything else |
| `GraveEntry.subject` | `:1083`, `:1126` | never | The commit subject behind each headstone |
| `LoadBearing.scar_count` | `:905` | never | The one metric missing from the load-bearing badge row |
| `ScarredNode.summary` | `:307` | never (only `why` renders) | Dead field |
| `OldestEntry.still_present` | `:324` | never set, never read | Dead field |
| `Era.top_paths` counts | `:1029` | path only, count dropped (`:2029`) | "mostly `docs/en`" instead of "`docs/en` (312)" |

**Why it matters.** The owner asked for "more elaborative". Before adding any new mining,
there are eight fields already in memory. `Era.sample_subjects` alone is 6 eras × 14 subjects
= 84 real commit lines that would turn the thinnest section on the page (timeline, 2,701
bytes — 8% of the content) into the richest.

**Recommendation.** Render `OldestEntry.why` under the summary in both formats. Put
`sample_subjects` behind a per-era `<details><summary>What was actually being committed
</summary>` — this is the highest-value single change in the audit for "elaborative", and it
needs zero new mining. Add `labelled_by` as a small provenance chip on each era. Add
`scar_count` to the load-bearing badges. Delete `still_present` and `ScarredNode.summary`, or
use them.

---

### A10 (P1) — HTML/Markdown parity is asserted but not achieved, and it leaks in both directions

**What's wrong.** `to_markdown`'s docstring (`:2152–2156`) claims the two renderers are kept
in lockstep so "a section added to one and not the other shows up as a parity test failure".
Section *presence* is in parity; content is not.

Markdown has and HTML lacks:
- `lb.score` — `:2287` prints `score **0.4271**`; the HTML badge row (`:1999–2004`) omits it.
- `stats.nodes_with_scars` — `:2177`; absent from the HTML hero subline.
- **The remediation command.** MD's un-excavated subline says *"Run `sprawl excavate <path>
  --github` to fill them"* (`:2183`). HTML's says only *"the intent sections below are
  empty"* (`:1909`) — the actionable half is dropped in the format a stranger actually opens.
- Per-section gap fallbacks (see A1).

HTML has and Markdown lacks:
- The minimap itself — MD says *"See the HTML variant for the rendered map"* (`:2190`).
- `MiniMap.note` (the "Showing the 140 largest of 490 regions" caveat, `:1924`).
- The commit-date span in the hero (`:1926`) is in both, fine.

**Why it matters.** A stranger opening the HTML gets less actionable guidance than a stranger
opening the Markdown, which is backwards.

**Recommendation.** Port the four MD-only items into `to_html()`. For the minimap, emit a
Markdown fallback that is not a shrug: an ASCII/emoji region table (top 10 communities by
member count with a bar) plus the note string. Then strengthen the parity test from
"sections match" to "every non-empty `Biography` field appears in both outputs" — a
reflection-driven test over `dataclasses.fields()` catches every row of the A9 table too.

---

### A11 (P1) — Contrast fails WCAG AA on every citation, badge, path chip and caption

**What's wrong.** Measured ratios against the actual rendered palette:

| Token / use | Ratio | Verdict |
|---|---|---|
| `--faint` #6b6b85 on `--bg` (nav, `.cite`, `.caption`, `.kicker`, `.path`) | **3.69:1** | fails AA (4.5) |
| `--faint` on `--panel` (`.badge`, `.path` inside cards) | **3.43:1** | fails AA |
| `--accent` #4E79A7 links on `--bg` | **4.18:1** | fails AA |
| `--dim` #a0a0b8 on `--panel` (all body prose) | 6.92:1 | passes |
| `--warm` #f0a04b h2 on `--bg` | 8.91:1 | passes |
| `--ink` on `--bg` | 15.62:1 | passes |

All three failures are also at small sizes — `.badge` is 11 px, `.cite` is 12 px, `.path` is
12.5 px, nav is 13 px — so none qualifies for the 3:1 large-text exemption.

**Why it matters.** The failing colour is applied to exactly the content that proves the
claims: the SHAs, the PR numbers, the dates, the confidence labels. On a laptop at an angle,
in daylight, they disappear.

**Recommendation.** Lift `--faint` to ≈ #8f8fae (4.6:1 on `--bg`, 4.3:1 on `--panel` — then
lift `--panel` slightly or accept 4.5 by nudging to #9494b2). Lift `--accent` to ≈ #7aa5d2
(7.4:1). Both are one-line token changes with no layout impact. Bump `.badge` and `.cite` to
12 px minimum.

---

### A12 (P1) — Single 860 px column in a 1440 px viewport: 40% dead space and 16.7 screens with no orientation

**What's wrong.** `.wrap { max-width: 860px }` (`:1731`), measured at 860 px in a 1440 px
viewport — **580 px, 40% of the window, is empty gutter**. Document height 15,020 px =
**16.7 screens** desktop, 22,876 px = **27.1 screens** at 390 px mobile. Nothing is pinned;
after the first screen the reader has no persistent reference to where they are, how much is
left, or what the repo's headline numbers were.

**Why it matters.** This is owner request #4, and it is the request with the most obvious
payoff: the space is already there and already wasted.

**Recommendation.** Two-column at ≥ 1100 px: `grid-template-columns: 1fr 280px` with a
`position: sticky; top: 24px` right rail. Contents of the rail, in priority order:

1. **The TOC from A3/A7** with scroll-spy and per-section counts. This is the persistent index.
2. **A condensed stat strip** — age, commits, authors, scar commits — so the headline numbers
   never leave the screen (they currently vanish after screen 1 of 17).
3. **The minimap, shrunk to ~260 px and made sticky**, with the active section's files
   highlighted on it as you scroll. This is where the map earns its 87 KB (see F3).
4. **A "cite this" / provenance block** — generated date, commit range, `sprawl` version,
   and the exact command that produced the page. Free credibility, currently buried in the
   footer.

Below 1100 px the rail collapses to a sticky single-line top bar; below 640 px it becomes a
collapsed `<details>` TOC. Keep the prose column at 720–760 px (see A15), not 860.

---

### A13 (P1) — No collapsibles anywhere; one section alone is 7.8 screens of near-identical cards

**What's wrong.** `<details>` count = **0**. Measured section heights (desktop):

```
#oldest        1,900 px   (2.1 screens)
#scarred       6,985 px   (7.8 screens)  ← 10 cards, structurally identical
#graveyard     2,115 px   (2.4 screens)  ← 15 flat items
#load-bearing  1,144 px
#timeline      1,256 px
```

`#scarred` is 46% of the document. Its ten cards have the same shape — heading, two badges,
one `why` paragraph, four bordered stories — so after card three the reader is scrolling
through pattern, not information.

**Why it matters.** Owner request #2. This is also the mechanism that unlocks A8 and A9: once
sections collapse, the caps can be raised and the dropped fields can be surfaced without
making the page longer.

**Recommendation.** Native `<details>`/`<summary>`, not JS — it keeps the "works without
JavaScript" property, is keyboard-accessible for free, is `Ctrl+F`-findable in Chrome 120+,
and prints correctly once A4's `@media print` force-opens it. Apply at two levels: the top
three scarred cards open by default and the remaining seven collapsed with a one-line summary
(`test_serve.py — 19 scar commits`); every card's stories 5+ collapsed behind "+N more".
Graveyard collapses per kind. Style `summary` with `cursor: pointer`, a rotating `▸`, a real
`:focus-visible` ring (A16), and `list-style: none` on the default marker. Add
`@media (prefers-reduced-motion: reduce)` around any open/close transition (A22).

---

### A14 (P1) — Directories are stripped from every heading, so `tests/test_extract.py` reads as `test_extract.py`

**What's wrong.** `_path_html()` (`:1817`) suppresses the path chip when
`source_file.rsplit("/", 1)[-1] == label`. On the sprawl biography this fires for **every
single heading**: `h3 .path` count = **0** across all 25 `<h3>`s. `test_detect.py` appears in
sections 1, 2 and 4 and the reader is never told it is `tests/test_detect.py`.

**Evidence.** The fastapi biography does not have this problem — its node labels already
carry a directory (`dependencies/utils.py`, `openapi/models.py`) — which is exactly why the
suppression rule looks harmless in one artifact and destroys the other.

**Why it matters.** The comment at `:1818–1821` says the rule exists to avoid rendering
"detect.py detect.py". The fix over-corrects: it drops the directory too. In any repo with
`src/a/util.py` and `src/b/util.py` the page becomes ambiguous, and in sprawl's own biography
the reader cannot tell source from tests — which materially changes how the whole "most
scarred code" section reads.

**Recommendation.** Suppress only the exact-duplicate case: render the chip whenever
`source_file != label`, and when `source_file.endswith("/" + label)` render just the
directory prefix (`tests/`) rather than the whole path. One-line change to `_path_html`, and
it applies to the Markdown headings too.

---

### A15 (P1) — Four different line lengths, two of them past the readable ceiling

**What's wrong.** Measured characters-per-line on the rendered page at 1440 px:

| Element | CSS | measured cpl | verdict |
|---|---|---|---|
| `.card .why` (all scarred prose) | no max-width | **106** | far past the 75-char ceiling |
| `ul.stories li` (every incident narrative) | no max-width | **100** | past the ceiling |
| `.note` (section intros) | `max-width: 62ch` (`:1760`) | 76 | acceptable |
| `.lede` (section titles) | no max-width | 61 | fine (large type) |

So the *least* important text on the page (the section intro) is the best-set, and the *most*
important (the incident narratives, the payload of the entire artifact) is the worst.

**Why it matters.** 100–106 cpl is where readers start losing their place returning to the
next line. This section is 46% of the document and is what the owner wants people to read.

**Recommendation.** Set a single measure token — `--measure: 68ch` — and apply it to `.why`,
`ul.stories li`, `.note`, `ol.gotchas li` and `.era p`. Combined with A12's narrower prose
column (720–760 px) this lands everything in the 60–72 cpl band without touching font sizes.
Also fix the vertical rhythm while there: `section { padding: 52px 0 8px }` (`:1754`) gives
52 px above and 8 px below, so section boundaries read asymmetrically against the 1px rule.

---

### A16 (P1) — Keyboard and assistive-technology support is essentially absent

**What's wrong.**
- **No focus styles.** No `:focus` or `:focus-visible` rule exists anywhere in `_STYLES`
  (verified by iterating `document.styleSheets[0].cssRules`). The nav falls back to Chrome's
  1 px `rgb(0,95,204)` outline — invisible on `#0f0f1a`.
- **5 focusable elements** in a 15,020 px document, all in the nav.
- **No `<main>`**, no skip link, no `aria-current` on the nav.
- The `<h1>` accessible-name pollution and the ordinal `<h2>`s from A3 make the screen-reader
  heading rotor — the primary AT navigation tool for a long document — useless.
- `role="img"` on the minimap (`:1545`) collapses 140 `<title>` tooltips into one label (A25).

**Why it matters.** Every one of these becomes load-bearing the moment collapsibles land:
`<summary>` elements are focusable, so a page with ten of them and no visible focus ring is
unusable by keyboard.

**Recommendation.** Add
`:focus-visible { outline: 2px solid var(--warm); outline-offset: 3px; border-radius: 4px }`
globally. Add `<main>`, a visually-hidden skip link as the first body child, and
`aria-current="true"` on the scroll-spy active nav item. Pair with A3.

---

### A17 (P1) — On sprawl's own biography, three of five sections are about the same handful of test files

**What's wrong.** Measured section membership on `sprawl-biography.html`:

- **Oldest (8):** README.md, test_languages.py, test_extract.py, test_detect.py,
  test_watch.py, test_build.py, test_serve.py, test_export.py
- **Most scarred (10):** test_extract.py, test_detect.py, README.md, test_watch.py,
  test_build.py, test_serve.py, test_install.py, test_hooks.py, test_export.py,
  test_js_import_resolution.py
- **Load-bearing hack (1):** test_detect.py

**7 of 8 oldest entries reappear in most-scarred**, and the load-bearing hack is a third
appearance of an entry from both. For contrast, fastapi's overlap is **3 of 8**
(`applications.py`, `oauth2.py`, `routing.py`) — a healthy amount that reads as
corroboration rather than repetition.

**Why it matters.** The sprawl artifact is the one the owner will show first, and it reads as
if the tool found one cluster of files and wrote about it three times. The underlying ranking
is correct — these genuinely are the oldest and the most scarred — but the *presentation*
never acknowledges the overlap, so it reads as a bug.

**Recommendation.** Do not change the ranking. Change the presentation: when an entry has
already appeared in an earlier section, render a small cross-reference chip
(`also the 3rd most scarred ↑`) linking to the earlier appearance, and use the freed vertical
space for a not-yet-seen entry. This turns the repetition into a signal ("this file is old
*and* scarred *and* central") which is a genuinely more interesting claim than either alone.
Cheap to implement: the renderers already have all five lists in one `Biography` object.

---

### A18 (P1) — The timeline is the thinnest section on the page and its only chart is a 4 px sliver

**What's wrong.** `#timeline` is 2,701 bytes — **8% of the content** — for the section that
carries the whole "eras" concept. Its only visual is `.bar` (`:1797`, `:2034`): a 4 px,
55%-opacity rectangle whose width is `commit_count / max_era`. It is left-aligned inside the
right grid column (x ≈ 604 px), so the bars share no common axis with anything and comparing
them means eyeballing lengths that start at an arbitrary offset.

Three further losses:
- **Era duration is not encoded at all.** fastapi's final era spans 2022-08 → 2026-08 (four
  years) and renders at exactly the same height as sprawl's 15-day era.
- **The lulls are invisible.** The section's own note says the stream is "cut at its own
  longest lulls" — and the lulls, the thing that defines every boundary, are never drawn.
- **`Era.sample_subjects` is dropped** (A9): 14 real commit subjects per era, already in
  memory, never shown.

**Why it matters.** `read_history()` (`:540`) already returns every commit with a date and
paths. A real commit-activity chart is pure rendering over data the module has held in RAM
the whole time. It is the single most obviously "wow" chart available and it costs ~3 KB of
inline SVG.

**Recommendation.** Replace `.bar` with a full-width commit-activity area chart across the
whole history: weekly (or monthly) commit counts, era boundaries drawn as vertical rules with
labels, the lull gaps shaded, and each era's band tinted. Anchor the era list to it so
hovering an era highlights its band. Add per-era `<details>` with `sample_subjects` and the
`top_paths` counts. See F2.

---

### A19 (P1) — No social preview: a pasted link renders as a bare URL

**What's wrong.** The document `<head>` contains exactly two meta tags:

```html
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
```

No `<meta name="description">`, no `og:title`/`og:description`/`og:type`/`og:image`, no
`twitter:card`, no `theme-color`, no `<link rel="canonical">`.

**Why it matters.** The stated purpose of this artifact is to be shared. Pasted into Slack,
Discord, X, LinkedIn or an RSS reader today it unfurls as a naked URL. `og:description`
alone — *"1,314 commits, 199 authors, 4.2 months. The oldest code, the deepest scars, and
what was buried."* — would do more for reach than any layout change in this audit.

**Recommendation.** Emit `description`, `og:title`, `og:description`, `og:type=article`,
`twitter:card=summary_large_image`, `theme-color=#0f0f1a`, and `<meta name="generator"
content="sprawl biography">`, all built from `RepoStats` and all `_esc`'d. `og:image` needs a
hosted URL and cannot be a `data:` URI for most scrapers — expose it as an optional
`--og-image URL` flag rather than guessing, and consider shipping the minimap as a separate
`*-biography.og.svg` next to the HTML so hosting it is a one-line copy.

---

## P2

### A20 (P2) — Dead CSS custom properties

`--panel2: #1d1d31` and `--good: #59A14F` are declared at `:1722–1723` and used **zero**
times in the emitted CSS (verified by grep against both artifacts). `--hot: #ff3b30` is also
unused — the hot borders are hard-coded `#59243a`/`#ff8f86` at `:1765`, `:1774`. Meanwhile
several real colours are hard-coded outside the token system (`#0b0b14`, `#22223c`,
`#0e0e1b`, `#5a4520`, `#59243a`, `#ff8f86`). **Recommendation:** delete the unused tokens or
wire them up; promote the six hard-coded hexes into tokens. This is prerequisite housekeeping
for A4 (print) and A21 (light mode), both of which need a complete token set to invert.

### A21 (P2) — `prefers-color-scheme` is not handled; the page is hard-locked dark

Confirmed by emulating `colorScheme: light` in Chrome — the page renders identically dark.
`grep prefers-color-scheme` = 0. This is defensible as a brand choice for a launch artifact
and I would *not* rush a light theme. But it interacts with A4: if you build the print
palette, you are 80% of the way to a light theme for free. **Recommendation:** ship print
first (P0), then reuse those tokens behind `@media (prefers-color-scheme: light)` if you want
it. Keep dark as the default either way.

### A22 (P2) — `scroll-behavior: smooth` is forced with no reduced-motion guard

The page's only script (`:2109–2111`) sets `document.documentElement.style.scrollBehavior =
'smooth'` unconditionally. `prefers-reduced-motion` appears 0 times. For a vestibular-sensitive
reader, a smooth-scroll jump across 15,000 px is exactly the trigger the media query exists
for. **Recommendation:** delete the script entirely and use CSS —
`@media (prefers-reduced-motion: no-preference) { html { scroll-behavior: smooth } }` — plus
`scroll-margin-top` on `section` so anchored sections clear the sticky nav from A7/A12.

### A23 (P2) — Graveyard typography inverts its own hierarchy, and one entry prints a raw 40-char SHA

Three defects in `:1979–1987`. (1) The `kind` chip — the single most useful sorting signal —
is the smallest and faintest thing in the entry: 10.5 px, `--faint`, uppercase (`:1799`).
(2) The entry's subject (the path) renders in `.path` at 12.5 px faint mono while its
description renders at 15 px `--dim`, so the description outranks the thing it describes; the
sibling sections give the path an 18 px `<h3>` (see also A3). (3) Kinds are not colour-coded
and not grouped under sub-headings, so `deprecated`/`abandoned`/`revert`/`deleted` interleave
in one 15-item flat list. Separately, observed in the rendered sprawl page: *"Replaced by
sprawl. Since cb9704bcac0c8912a54eefbf62bf4cc06d25f470."* — a full 40-character SHA inline in
prose, where every other citation on the page is truncated to 9 (`Citation.label`, `:286`).
That string is passed through verbatim from the excavated `deprecated` field.
**Recommendation:** give each entry an `<h3>` with the path, promote `kind` to a coloured
chip (grey/amber/red/slate), group by kind under `<details>` per A13, and run
`deprecated`/`detail` text through a regex that shortens any bare 40-hex run to 9 chars.

### A24 (P2) — The 8-cell stat grid eats a full mobile screen and defines none of its terms

At 390 px the `repeat(2, 1fr)` fallback (`:1805`) turns eight cells into four rows spanning a
whole viewport, so a phone reader scrolls hero → stats screen → 358 px map before reaching a
sentence of content. Separately, four of the eight labels — `nodes`, `edges`, `regions`,
`scar commits` — are sprawl jargon with no definition anywhere on the page. A stranger does
not know what a "region" is, and "region" is the unit the entire minimap is denominated in.
**Recommendation:** on mobile show four cells (age, commits, authors, scar commits) and move
the graph-structure four behind a `<details>`; add a `title`/`<abbr>` or a one-line footnote
defining region = detected community, node = file or symbol.

### A25 (P2) — `role="img"` makes the minimap's 140 tooltips unreachable

`build_minimap` sets `role="img" aria-label="Community map of the codebase"` (`:1545`) and
then emits 140 `<circle><title>…</title></circle>` children (`:1572–1576`). `role="img"`
prunes the subtree from the accessibility tree, so those titles — the map's only
information-bearing interaction — reach neither screen readers nor keyboard users, and native
tooltips fire on mouse hover only. **Recommendation:** if the map stays static, drop
`role="img"`, add `role="list"` + `role="listitem"` + `aria-label` per circle and
`tabindex="0"` on the top ~12 tiles. If the map becomes interactive (F3), pair it with a
visually-hidden `<ul>` of region names as the accessible equivalent.

### A26 (P2) — The one unescaped interpolation is undefended by any test

`bio.minimap.svg` is interpolated raw at `:1918` — correctly, since it is generated markup.
It is safe *today*: the only variable sinks inside it are `_esc`'d (`:1572`, `:1574`) and the
numeric geometry is `round()`ed. But nothing enforces that. A future contributor adding an
`<text>` label to the map has no test telling them the string must cross `_esc` first, and
this module has already shipped two XSS regressions of exactly this shape. **Recommendation:**
add a test that builds a minimap from a graph whose community label is
`</title><script>alert(1)</script>` and asserts the substring does not appear literally in
`to_html()` output; and add an `AGENT NOTE:` in `docs/modules/biography.md` naming
`build_minimap` as the one function allowed to emit raw markup.

---

# Mapping the owner's four requests onto these findings

| Owner's request | Blocked by (fix first) | Delivered by | Notes |
|---|---|---|---|
| **1. Add index / TOC** | **A3** (h2s say "Section one"; h1 pollution; no `<main>`) | **A7** (nav is below-fold, 13 px, 3.7:1, non-sticky), **A12** (sidebar host) | A nav already exists at `:2091`. This is a "fix it", not a "build it". Fix A3 first — the TOC then generates itself from the h2/h3 tree, and the Markdown outline is already correct. |
| **2. Collapsible sections** | **A16** (no focus styles — `<summary>` is focusable), **A4** (print must force-open them) | **A13** (primary), unlocks **A8** (raise caps behind a collapse) and **A9** (surface dropped fields without lengthening the page) | Use native `<details>`, not JS — preserves the no-JS property, keyboard-accessible for free, `Ctrl+F`-findable. |
| **3. More interactive graph** | **A25** (`role="img"` hides the tiles from AT) | **A5** (map is 68% of the file and inert), **F3** (assessment below) | See the verdict in F3: yes, but the interactivity that matters is *coupling the map to the prose*, not swapping the renderer. Sigma is phase 2. |
| **4. Two columns / right sidebar** | **A15** (prose is already 106 cpl — narrow the main column *while* adding the rail, don't just squeeze) | **A12** (primary), carries **A7**'s TOC + **A5**'s shrunken map + a provenance block | 580 px (40%) of a 1440 px window is currently empty gutter. |

**Suggested implementation order** (each step unblocks the next):
A3 → A16 → A13 → A12/A7 → A8/A9 → A4 → A2/A1 → A6 → F2 → A11/A15 → F3.

---

## Feature suggestions, enhancements & upgrades

### F1 — Make citations clickable (the highest ROI change in this document)

Covered as A6, restated here because it is the one change that most raises the artifact's
perceived quality per line of code. ~90 SHAs and 14 PR numbers per page, all currently dead
text, on a document whose entire thesis is verifiability. Thread `repo_url` through and every
citation becomes a link. Half a day of work.

### F2 — A real commit-activity timeline (the best "wow" per byte)

The strongest visual upgrade available, and it needs no new mining: `read_history()` already
holds every commit's date and paths in memory. Render a full-width area chart of weekly
commit volume across the entire history, with era boundaries as labelled vertical rules, the
lulls that created those boundaries shaded, and each era band tinted. Hovering an era in the
list highlights its band; clicking a band scrolls to the era. Roughly 3 KB of inline SVG,
zero dependencies, works with JS disabled (the chart is static; only the highlight is JS).
This is what "the story of a codebase" is supposed to look like, and it replaces the weakest
element on the page (A18's 4 px sliver).

Stretch, still free from data already in hand: a second row of the same chart showing *scar*
commits over time, so the reader can see the periods when the project was bleeding.

### F3 — The interactive graph: assessment and verdict

**The setup.** The project ships Sigma.js 3.0.3 (187,876 B) + graphology 0.26.0 (73,629 B) as
vendored UMD bundles under `sprawl/exporters/vendor/` — 261,505 B raw, 61,327 B gzipped, MIT,
inlined as script bodies with no CDN. `webgl_html.py` (2,786 lines) drives them with semantic
zoom, search, click-to-inspect, community tiles, chunked loading and a heat overlay. The
biography uses none of it, and instead reimplements the level-0 tile view as static SVG via
`build_minimap()` (`:1434`), which correctly reuses `_community_tiles()` so the geometry
cannot fork.

**Feasibility: yes, with one caveat.** `_wire_payload(payload, chunked=False)`
(`webgl_html.py:1157–1208`) keeps everything inline, so a single-file build is already
supported — the chunked `viz/chunk_*.js` sidecar path is opt-in (`chunked=None` follows
`zoom_enabled`). The biography only needs **level 0**: 140 community tiles plus the budgeted
tile edges, which is a few KB of payload, not the full 11,157-node graph. So a self-contained
interactive map is buildable from existing parts and would still open from `file://`.

**Cost, measured honestly:**

| | raw | gzipped |
|---|---|---|
| today's page | 127 KB | 21.8 KB |
| today's static SVG alone | 87 KB | 8.4 KB |
| page with SVG removed | 40 KB | 12.6 KB |
| Sigma + graphology inlined | +262 KB | +61 KB |
| **estimated page with a level-0 Sigma map** | **~310 KB** | **~78 KB** |

So: ~2.4× the raw file, ~3.6× gzipped. For a launch artifact that is affordable but not free,
and it costs the "one file you can email" feel a little.

**Verdict: yes — but it is not the wow, and it should not be phase 1.**

Reasons, in order of weight:

1. **A pannable graph that does not know what the article says is a toy.** The reader can
   already pan and zoom the *real* viz in `graph.html`. Reproducing it inside the biography
   adds 262 KB to duplicate something one link away. The interactivity that would actually
   land is *coupling*: hovering `test_extract.py` in the scarred section pulses its region on
   the map; clicking a region scrolls to the sections that mention files inside it; the
   active section's files light up as you scroll. **That coupling is achievable on the SVG
   you already have** — add `id`/`data-community` to the 140 circles and ~2 KB of JS. It
   costs nothing, degrades to today's behaviour with JS off, and delivers 80% of the felt
   interactivity.
2. **The biography's substance is prose and citations, not topology.** The owner approved the
   content. The reader's "wow" comes from *"this tool read four years of history and told me
   which file will bite me"* — F1 (clickable proof) and F2 (a real timeline) serve that
   thesis directly; a WebGL canvas serves a different, weaker one.
3. **Mobile.** 27 screens of scroll and a WebGL canvas is a bad combination; a canvas that
   captures touch inside a long scroll page is a known usability trap (scroll-jacking) and
   needs an explicit "tap to activate" gate.

**Recommended sequencing.** Phase 1: interactive SVG with prose↔map coupling (2 KB, ships
with the redesign, fixes A5 and A25 at the same time), plus a prominent
*"Open the full interactive graph →"* link to `graph.html` (fixes half of A6). Phase 2, only
if phase 1 proves people play with the map: swap the SVG for a level-0 Sigma canvas behind an
opt-in `--interactive-map` flag, so the default artifact stays 127 KB and the heavyweight
version is a deliberate choice. Do **not** make Sigma the default.

### F4 — "Read this in 60 seconds" — an executive summary above the fold

The page currently opens with a name, eight numbers and a 560 px map, and the first actual
sentence of the story is 1,437 px down. Add a 3–5 bullet generated précis right under the h1:
*"Oldest surviving code: `README.md`, 4.2 months. Most scarred: `tests/test_extract.py`, 42
fix commits. The file to be careful with: `tests/test_detect.py`. Buried: 15 approaches,
including the sanitize_label HTML-escaping experiment."* Every one of those facts is already
in the `Biography` object. This is the single change that most improves the stranger's first
ten seconds, and it composes with the sidebar rather than competing with it.

### F5 — A shareable "scar card" per file

Give each scarred card a permalink anchor (`#scar-tests-test_extract-py`) and a small "copy
link" affordance. The atomic unit people actually want to share is one incident narrative,
not the whole 17-screen page. Free once A3's heading work lands, and it turns one artifact
into ten.

### F6 — Comparative framing

The hero states 1,314 commits, 199 authors, 490 regions with nothing to compare against.
`worked/` already holds graphs for httpx, karpathy-repos and rsl-siege-manager. Ship a small
static percentile table baked into the exporter (*"scar density: 0.18 per file — higher than
3 of the 4 reference repos"*) so the numbers mean something to a stranger. Cheap, and it is
the kind of line that gets screenshotted.

### F7 — `--theme` and a light palette

Once A4's print tokens exist, a `--theme light|dark|auto` flag is nearly free and makes the
artifact embeddable in light-themed docs sites and blog posts. Keep dark as the default.

### F8 — Markdown that stands on its own

Beyond fixing A2 and A10: emit the minimap as a top-10-regions table with unicode bars, emit
the timeline as a monthly commit sparkline in unicode blocks (`▁▂▃▅▇`), and add a
GitHub-style `<details>` block for the collapsed content (GitHub renders raw `<details>` in
Markdown). The `.md` then carries the same shape as the HTML instead of pointing at it.

### F9 — Test the rendered output, not just the model

Every P0 in this audit is invisible to the current test suite because
`tests/test_biography.py` asserts on the `Biography` dataclass (`bio.gaps[...]`) rather than
on rendered strings. Add: (a) an all-empty render asserting no `"Nothing to show here."`;
(b) a code-span backslash assertion on the Markdown; (c) a heading-outline assertion
(`h2` text must equal the section titles, `h1` must have exactly one text child);
(d) a reflection-driven parity test over `dataclasses.fields(Biography)` that fails when a
populated field reaches neither renderer — which would have caught all eight rows of A9.

---

# Resolved in this pass — 26-08-12

Rebuild of `sprawl/exporters/biography.py`'s presentation layer against this audit
plus the owner's four requests. The ranking and selection logic named under
"What is genuinely good" is byte-for-byte untouched: `_story_interest`,
`_ABANDONED_RE`, `rank_scarred` (including the CHANGELOG exclusion),
`find_load_bearing`, `build_graveyard` and `split_eras` were not edited.

| ID | Status | What landed |
|---|---|---|
| A1 | **fixed** | `to_html()` gets `to_markdown()`'s fallback chain; `_section()`'s `gap` argument is required, so the `"Nothing to show here."` default is unreachable — it no longer exists. Hero map caption is conditional on `bio.minimap.svg`. Guarded by `test_an_all_empty_render_never_shrugs`. |
| A2 | **fixed** | New `_md_code()` fences instead of backslash-escaping, used at all six code-span sites. Measured 0 of 168 spans corrupted (was 48 of 137). Guarded by `test_markdown_code_spans_carry_no_backslashes`. |
| A3 | **fixed** | `<h2>` carries the section title, the ordinal moved to `<p class="kicker">`; hero sub-line is a sibling `<p class="sub">`; graveyard entries get `<h3>`; `<main>` landmark added. Guarded by `test_the_heading_outline_is_navigable`. |
| A4 | **fixed** | `@media print` on the light token set, force-opening every `<details>`, printing link targets, capping the map at 380 px. Verified in Chrome. |
| A5 | **fixed** | Map moved to the sticky rail; tiles past rank 44 (and their edges) carry `data-thin` and are hidden below 720 px; SVG share of the file fell from 68% to 42%. Interactivity per F3 phase 1. |
| A6 | **fixed** | See F1. 96 commit links on this repo's own page, 0 before. |
| A7 | **fixed** | Nav promoted to a sticky rail TOC with real titles, scroll-spy (`aria-current`), per-section counts, a reading-progress bar and ≥24 px tap targets. |
| A8 | **fixed** | `MAX_STORIES_PER_NODE` (4) is now the *visible* cap; `MAX_STORIES_COLLAPSED` (14) is the kept cap, with the tail behind `<details>`. A "N narrated incidents" badge sits next to the scar-commit badge so the page states the gap. Truncation breaks on a word boundary and already-truncated upstream text is tidied back to one. |
| A9 | **fixed** (one exception) | `OldestEntry.why`, `Era.sample_subjects`, `Era.labelled_by`, `GraveEntry.subject`, `LoadBearing.scar_count`, `Era.top_paths` counts, `ScarredNode.summary` (as the `why` fallback) all render in both formats. **`OldestEntry.still_present` was left in place** rather than deleted — the schema is additive-only this pass. Guarded by `test_every_populated_field_reaches_both_renderers`. |
| A10 | **fixed** | `lb.score`, `stats.nodes_with_scars` and the remediation command ported into the HTML; the minimap ported into Markdown as a top-10 region table (F8). Parity is now asserted by reflection over `dataclasses.fields(Biography)`, not by section names. |
| A11 | **fixed** | Every token re-picked and measured. Worst ratio is now 6.01:1 (`--faint` on `--panel`, was 3.43); `--accent` 8.43:1 (was 4.18). `.badge`/`.cite` raised to 12 px. Light palette measured too (worst 5.81:1). |
| A12 | **fixed** | `minmax(0,1fr) 288px` at ≥1080 px with a sticky rail; single column below. |
| A13 | **fixed** | Native `<details>` at five levels: section body, scarred cards 5+, story tails, graveyard kind groups, era commit subjects. |
| A14 | **fixed** | `_path_html` suppresses only the exact duplicate and renders the directory prefix otherwise — `tests/` now shows on every sprawl heading. |
| A15 | **fixed** | One `--measure: 68ch` token applied to `.why`, `ul.stories li`, `.note`, `ol.gotchas li`, `.era p`, `p.sub`, `.caption`. Section padding symmetric. |
| A16 | **fixed** | Global `:focus-visible`, skip link, `<main>`, `aria-current` on the active TOC item. Focusable count went from 5 to 175. Verified keyboard-only in Chrome. |
| A17 | **fixed** | A repeat appearance renders a cross-reference chip (`also the 3rd most scarred ↑`) linking to the earlier one. Ranking untouched. |
| A18 | **superseded** | Replaced wholesale by F2. |
| A19 | **fixed** (partial) | `description`, `og:title`/`og:description`/`og:type`, `twitter:card`/`title`/`description`, `theme-color` per scheme, `color-scheme`, `generator`. **`og:image` deferred** — it needs a hosted absolute URL, which a `file://` artifact cannot supply; the audit's own recommendation was a separate `--og-image` flag. |
| A20 | **fixed** | Token set rebuilt; `--good`/`--panel2`/`--hot` resolved (`--good` deleted, the other two wired up); every previously hard-coded hex promoted to a token, including in the print block. Verified: zero declared-but-unused, zero used-but-undeclared. |
| A21 | **fixed** | Full light palette under `prefers-color-scheme: light`, plus `--theme` (F7) to pin either way. Dark remains the no-preference default. |
| A22 | **fixed** | The script no longer touches `scrollBehavior`; CSS does it inside `@media (prefers-reduced-motion: no-preference)`, and the map pulse is guarded the same way. `scroll-margin-top` on sections, cards and era rows. |
| A23 | **fixed** | Each entry gets an `<h3>`, the `kind` is a colour-coded chip, entries group under a `<details>` per kind, and `_shorten_shas()` cuts any bare 40-hex run in prose to nine. |
| A24 | **fixed** (adapted) | The four graph-structure labels carry `<abbr title>` definitions. The grid stays eight cells but the mobile cells are compact (9 px padding, 18 px figures) rather than four-plus-a-`<details>` — measured, the whole hero including the précis and the chart is now ~2 mobile screens and total mobile scroll fell from 27.1 to 23.2 screens *with 2.4× the content*. |
| A25 | **fixed** (differently) | `role="img"` is **kept** — pruning 140 circles from the a11y tree is right for a thumbnail — and the information it hid is now emitted as a visually-hidden `<ul>` of the 24 largest regions with their member counts, which is the audit's own "accessible equivalent" option. |
| A26 | **fixed** | `test_a_hostile_community_label_cannot_reach_the_page_as_markup` builds a minimap from a `</title><script>alert(1)</script>` label and asserts it never appears literally. `AGENT NOTE:` added to `docs/modules/biography.md` naming `build_minimap` as the one function allowed to emit raw markup. |
| F1 | **done** | `Biography.repo_url`, threaded from the CLI's clone URL or from git's own remotes, normalised through an allowlist (`normalise_remote`). Every SHA and PR number links out when it is known, and renders as today's plain text when it is not. |
| F2 | **done** | Full-width commit-activity area chart: weekly (auto-widening) volume, the fix/revert share as a second series on the same scale, tinted era bands, dashed boundary rules, hatched lulls, a crosshair readout, and band↔era-list highlighting. Static SVG; the interaction is enhancement. Palette validated for lightness band, chroma, CVD separation and contrast in both themes. |
| F3 | **done, both phases** | Phase 1: `id="rgN"`/`data-region` on the tiles, ~2 KB of coupling JS (hover prose → region pulses, click region → scroll to what mentions it), plus an "Open the full interactive graph →" link. Phase 2: `--interactive-map` inlines Sigma + graphology behind an explicit flag, never the default. |
| F4 | **done** | A five-bullet précis directly under the `<h1>`, built from facts already in the object, in both formats. |
| F5 | **done** | Every card, oldest entry, headstone and era carries a stable slug anchor and a `#` permalink that copies the absolute URL. |
| F6 | **done, with one honest deviation** | The comparison section ships. **It does not compare scar density**, because all four `worked/` corpora have `total_scars == 0` — they are extraction benchmarks that were never excavated (verified by reading their `graph.json`s). Inventing a peer scar density on a document whose thesis is verifiability was not acceptable, so the table compares graph shape (nodes/file, edges/node) against the four real corpora, the caption says exactly why there is no scar column, and the scar number is framed against this repository's own distribution instead. |
| F7 | **done** | `--theme light\|dark\|auto`, default `auto`. |
| F8 | **done** | Markdown gets the region table with unicode bars, a two-row unicode-block commit/scar sparkline, raw `<details>` for the story tails and era subjects, per-kind graveyard groups, the précis and the comparison table. It went from 26 KB to 53 KB and no longer points at the HTML for anything. |
| F9 | **done** | Five rendered-output contracts added, including the reflection-driven parity sweep that would have caught all eight rows of A9. |

**Measured before/after** (sprawl's own biography, same graph snapshot):

| | before | after |
|---|---|---|
| HTML raw | 127,325 B | 198,944 B |
| HTML gzipped | ~21.8 KB | 39.3 KB |
| of which the minimap SVG | 68% | 42% |
| body content (everything but SVG/CSS/JS) | 34,644 B | 82,267 B |
| Markdown raw | 26,470 B | 52,980 B (18.4 KB gz) |
| incident narratives rendered | 40 (cap bound 10/10 cards) | 79 (cap bound 0/10) |
| outbound links | 0 | 137 (96 of them commit URLs) |
| `<details>` | 0 | 32 |
| focusable elements | 5 | 175 |
| desktop scroll | 16.7 screens | 14.6 screens |
| mobile scroll (390 px) | 27.1 screens | 23.2 screens |
| worst text contrast | 3.43:1 (fails AA) | 6.01:1 |
| `--interactive-map` variant | n/a | 615,709 B / 117.6 KB gz |

---

# Follow-up — 26-08-13

A live-browser read of the regenerated page (desktop, ~2000 px, dark theme) by the
owner found three regressions the automated verification above did not catch,
all inside items this table already marked fixed. Fixed in the same pass that
closed out T5.5's final verification.

| Landed item | Gap found live | Fix |
|---|---|---|
| A12 | The sticky `.rail` was given `max-height: calc(100vh - 40px); overflow-y: auto` so the right rail could be browsed without scrolling the whole page to reach the provenance block. In practice that put a **second scrollbar** ~190 px inside the page's own one, running the full sticky-rail height — reproduced at any viewport height, worst on a short ~700 px laptop screen where the rail's stacked content (TOC + at-a-glance + region map + provenance) is tallest relative to the viewport. Fixed by dropping `max-height`/`overflow-y` entirely — the rail now sticks and un-sticks like an ordinary sticky sidebar, and the region map (`.map-wrap`) defaults **closed** rather than open so the rail's default height fits a ~700 px viewport without an inner scroll region regardless. Verified with chrome-devtools-mcp at 700 px and 1200 px viewport heights, at scroll-top, mid-scroll and scroll-bottom: `document.querySelectorAll('*')` filtered for an active (`overflow-y: auto\|scroll`) element whose `scrollHeight > clientHeight` returns empty at every point checked. |
| A3 | The kicker eyebrow above each `<h2>` was a hardcoded ordinal ("Section one" … "Section six"). A3's fix made the numbering *correct* (it replaced literal `<h2>Section three</h2>` with a real title), but the owner read the surviving ordinal live and called it out as reading like leftover placeholder copy — the position is already carried by the TOC's own `counter(toc)` numbering, so the kicker was saying nothing the reader didn't already have. Replaced with a short category label per section (Provenance / Risk / Attrition / Single point of failure / History / Benchmarks) — same `<p class="kicker">` sibling of the `<h2>`, A3's actual fix (title moved to a real, unpolluted `<h2>`) untouched. |
| A9 | A9 landed `OldestEntry.why` (and `.summary`, `ScarredNode.why/.summary`, story `.desc`, graveyard `.detail`, `LoadBearing.gotchas`, `Era.blurb`) reaching the rendered page for the first time — correctly escaped, per the audit's own "escaping discipline holds" note. What A9 didn't anticipate: several of those fields are mined from source text that is itself written in Markdown (a README paragraph, a docstring, an LLM-written blurb), so `_esc()` left literal `` `backticks` `` and `**asterisks**` visible in the rendered prose — reproduced live on this repo's own README oldest-entry `why`: `` Type `/graphify` in your AI coding assistant ... into a **knowledge graph** you can **query instead of grepping** `` rendered with every backtick and asterisk on screen. Fixed with a new `_strip_md()` pass (unwraps `` `code spans` ``, `**bold**` and `[links](url)`, deliberately *not* underscore emphasis or single-asterisk italics — this module's own text is full of `__init__`/`test_a_b.py`/`2*3*4`-shaped strings a naive unwrap would corrupt) composed with the existing SHA-shortening into one `_prose()` helper, applied at all render sites for these fields in **both** renderers. Guarded by `test_strip_md_flattens_code_spans_and_bold_but_leaves_identifiers_alone`, `test_prose_composes_sha_shortening_with_markdown_stripping` and `test_markdown_syntax_in_mined_text_does_not_leak_into_the_rendered_page` in `tests/test_biography.py`. |

None of the three change what A3/A9/A12 accomplished — the headings are still real, the fields still render, the rail is still a sticky two-column layout. Each closes a gap the live page exposed that the source-read-plus-rendered-inspection method this audit used did not.

---

# Follow-up — 26-08-13 · the hero swap

Two sentences of owner feedback on the regenerated page, and the work they
turned into. The ranking and selection logic named under "What is genuinely
good" is still byte-for-byte untouched.

> "`sprawl-out/biographies/sprawl-biography.html` is good, but the graphs
> should be hero not the git chart."
> "the new layout is good but as a stranger I can understand what's going on
> but still a bit unclear."

| Landed item | Gap found live | Fix |
|---|---|---|
| A5 / F3 | A5's remedy was to demote the map into a collapsed `<details>` in the rail, on the grounds that it was decorative. That was the right call for a map whose 468 regions were captioned **"Community 0" … "Community 467"** — the root cause was that `cli.py` loads `.sprawl_labels.json` and that file only exists after a naming pass, so `build_minimap` fell through to the ordinal for every tile. A decorative blob promoted back up the page would have been a regression, not a fix. | New `derive_community_labels()` (deterministic, no LLM, no network): a `source_file` holding >= 50% of a community's members names it, else a directory holding >= 50%, else `label_communities_by_hub`, else the ordinal. On this repo that resolves **468 of 468** regions to a real path — `tests/test_extract.py` (94% of its members), `sprawl/extractors/engine.py` (86%), `sprawl/install.py` (92%), `sprawl/extractors` via the directory branch (81%). Explicit labels always win. Ties break on the name, so two runs are byte-identical. With names to write, the map moved into the hero full-width and expanded, with the six largest regions **labelled on the map itself**, a legend that states what a circle is / what its size means / what its colour means / what a line means, and a visible twelve-region list. F3's coupling became discoverable rather than hidden: the script rings the discs the prose can jump to (9 of 140 here) and only those get a pointer cursor, hovering a disc lights its legend row and vice versa, and clicking either jumps. The rail's duplicate region list was folded into the legend rather than kept in two places. |
| F2 | The commit-activity chart owned the hero. It is a chart *of the eras* — same boundaries, same lulls, same tinted bands, and the band↔era-row highlighting only reads with both on screen — so it was both in the wrong place and competing with the map for the slot that tells a reader what the page is about. | Moved into `#timeline` as that section's lead visual, in both renderers (Markdown's unicode sparkline moved under "## 5. Eras" for the same reason). Everything F2 landed is unchanged; only its position moved. |
| A1 / A10 (copy) | Three surfaces answered one question three ways: the hero said *"384 of its files have had their history excavated and 0 carry incident narratives"*, the stat grid said *"1,669 scar commits"*, the rail said *"Files with scars 0"*. Nothing on the page said a scar commit and a narrated incident were different things. | One `_scar_sentence()` defines both where the reader first meets them, and reads correctly at zero narratives and at non-zero. The rail row is now "Files with a written incident". Guarded by `test_scar_language_is_consistent_across_every_surface`, which asserts both states. |
| F4 | The page's only framing was the kicker "A repository biography", which assumes the reader knows what one is; and the précis line read *"The file to be careful with: sprawl/extract.py — churn 0.93 × 1,658 connections × 0 documented traps"*, which is a formula, not a sentence. | `_ORIENTATION` (three sentences under the h1, both formats): what a repository biography is, that every claim is derived from the commit log plus a parsed code graph rather than from an opinion, and that the commit is cited next to the claim. `_load_bearing_sentence()` says the same numbers in English. The churn / centrality / score badges carry `<abbr>` definitions, and the "regions" and "authors" stat cells carry real ones rather than restating the jargon. |
| A24 | "199 authors" on a four-month-old repository is true, unexplained, and reads as false. | `RepoStats.single_commit_authors`: **133 of the 199 names appear on exactly one commit**. `_author_sentence()` reports both numbers and says that a tail like that is ordinary in an open-source project *and* is what an imported, forked or squashed-in history looks like — it does not guess which. Repo-agnostic: nothing in it knows or asks which repository it is describing. A first attempt measured authors active in the last 90 days instead and was discarded — 162 of the 199 committed inside that window here, because the import re-dated the commits, so the measurement was true and useless. |
| A17 | Seven of the eight oldest-code entries rendered the sentence *"Arrived in the same commit as the entry above."* — one true fact, printed seven times, filling the space an informative entry could have used. | Entries sharing a birth commit collapse into one entry carrying a "+7 in the same commit" badge, the birth subject and citation once, and the siblings behind a `<details>` that keeps each one's own heading, permalink, region attribute and per-file commit count. Markdown collapses the repeated citation the same way. |

**Measured** (sprawl's own biography, one graph snapshot, `--no-llm` on both sides so the comparison is fair):

| | before | after |
|---|---|---|
| regions named "Community N" | 468 of 468 | **0 of 468** |
| hero's primary visual | commit-activity chart | the region map |
| mobile scroll (390 px, emulated) | 17.5 screens | 17.6 screens |
| desktop scroll (1440 px) | — | 11.2 screens |
| HTML raw | 175,226 B | 189,745 B |
| nested scrollbars (the ee7981b regression) | 0 | 0 |
| suite | 4,944 passed / 4 skipped / 3 known-environmental | 4,953 passed / 4 skipped / same 3 |

**Deviation of record.** The task named `sprawl/exporters/vendor` (the directory) as the expected label for C10. On the current graph that region is 100% one file, `sprawl/exporters/vendor/sigma.min.js`, so the file branch fires first and names it after the file — which is the rule as specified, and strictly more precise. The directory branch is exercised by C8 (`sprawl/extractors`, 81%), where no single file reaches half.

# Follow-up — 26-08-13 · restoring the excavation, and fastapi

The hero swap above fixed the layout. It did not fix the third piece of owner
feedback — *"as a stranger I can understand what's going on but still a bit
unclear"* — because the largest cause of that was not presentation at all.

**The flagship section was rendering empty.** "The most scarred code in the
repo" is the section that carries the document's whole argument, and on
26-08-13 it said *"no node carries an incident narrative yet."* The page had
been regenerated from `sprawl-out/graph.json`, which by then held **0 scar
narratives** — an earlier `--no-llm` pass had overwritten the excavated graph,
keeping `scar_count` (a deterministic measure) and dropping every `scars[]`
story (the LLM-distilled ones). The exporter handled it honestly and named the
command that fixes it, which is why no test caught it: the empty state is a
supported state. Nothing was broken. The artifact was just hollow.

`fastapi-biography.html` was worse: dated 26-08-09, generated before every
rebuild in this audit, and its source clone had been in a temp directory that
no longer existed. There was nothing left to re-render *from*.

| Item | Gap | Fix |
|---|---|---|
| data (sprawl) | `sprawl-out/graph.json` held 451 nodes with `scar_count > 0` and **0** narratives. | Re-excavated via `excavate . --limit 40 --smart-limit --github --backend claude-cli`: **265 narratives across 39 files**, 39 carrying `why`. Richest snapshot to date (the previous best, 26-08-05, held 142). The scarred section went from 875 chars to ~55,700, with 106 clickable commit/PR citations. |
| data (fastapi) | No clone, no graph, no way to re-render. | Re-cloned with full history, `extract --code-only`, then the same excavation: **278 narratives across 39 files**, 8,338 nodes. `detect_repo_url()` picks the clone's `origin` up unaided, so all 123 citations resolve to real `github.com/fastapi/fastapi/commit/...` URLs. This is now the honest test of the artifact — a repository the tool did not write. |
| A3 / F4 (copy) | The `<h1>` was a bare `sprawl` followed straight by *"sprawl read 384 of its files…"*. Nothing said whether "sprawl" named the tool or the subject. It is both, on purpose, and that was never stated. | `_ORIENTATION` became `_orientation(name)` and moved above the scar subline in HTML (Markdown already had that order): *"sprawl is a tool that mines a codebase's git history and a graph of its code, then writes up what it finds. This is sprawl's biography of `<name>`."* Name-driven, no special-casing — it renders "of fastapi" on the fastapi page. |
| A9 (copy) | `EXTRACTED` / `INFERRED` sat beside ~82 citations with no definition anywhere on the page, while `churn` / `centrality` / `score` all carried `<abbr>`. | Definitions traced to `sprawl/distill.py:471-475` (EXTRACTED = the commit message or diff says it; INFERRED = deduced from what the diffs do, nobody wrote it down) and surfaced as `<abbr>` on every tag plus one plain-language sentence in the scarred section's intro. Both renderers. |
| A9 (copy) | Every era `<h3>` carried a bare uppercase `CLAUDE-CLI` pill with no `title` and no context. Markdown's equivalent already read *"labelled by claude-cli"*. | `_prov_chip_html()` defines it in place. Written as a function, not a lookup table: `Era.labelled_by` can be any `llm.BACKENDS` key, either `distill.CLI_AGENT_BACKENDS` entry, or a custom name from `~/.sprawl/providers.json` — and defaults to `"deterministic"`, which now renders as "date range" with its own explanation, so a no-LLM run reads correctly too. |

**Defects found by review, not by the brief.** An independent pass over the
hero-swap commit turned up three things worth recording:

- **`_dir_counts` was nondeterministic.** `for path in set(commit.paths)` —
  Python randomises `set` iteration order for strings per process, so a
  `Counter`'s insertion order varied and `_top_areas`' sort had an unstable
  tie-break. Two renders of the same unchanged graph produced different Era
  `top_paths` (`tests/fixtures/crate_a` vs `crate_b`, tied at 1). Pre-existing,
  not introduced by the hero swap, and a direct violation of the property
  `derive_community_labels` was written to guarantee. Fixed with an explicit
  final tiebreak and pinned by a byte-identical double-render test.
- **The field-parity test could not see numbers.** `probes()` in
  `tests/test_biography.py` emitted a probe only for `str` values longer than
  6 chars; `int`/`float` fell through every branch to `return []`. So
  `test_every_populated_field_reaches_both_renderers` — the module's only
  parity guard — was blind to `single_commit_authors`, `total_scars`,
  `commit_count` and every other numeric field, and would have stayed green if
  one were dropped from a renderer. Ints >= 100 now probe via `f"{v:,}"`
  (matching how they are actually rendered); floats are excluded by name with
  the reason recorded.
- **`_scar_sentence` had no singular branch**, so exactly one narrated incident
  rendered *"1 of those files also carry a written incident"*. Every sibling
  clause in the same commit got this right. Now covered at `narrated == 1`.

**Found only by rendering an external repo.** `ol.regionlist`'s grid column had
no `min-width: 0`, so a single long unbroken path
(`tests/test_response_model_as_return_annotation.py`) sized the column past the
rail and produced real horizontal scroll at 390 px — `scrollWidth` 444 against
a 390 viewport. Invisible on sprawl's own page and on every test fixture. The
same class of bug the file already guards against for `ul.keylist`; the grid
case was simply missed.

**Measured**

| | before | after |
|---|---|---|
| sprawl — narratives in `graph.json` | 0 | **265** across 39 files |
| sprawl — scarred section | 875 chars ("no node carries…") | ~55,700 chars |
| sprawl — clickable citations | 96 | 106 |
| fastapi — artifact date | 26-08-09, pre-rebuild | regenerated, **278** narratives |
| fastapi — citations resolving to GitHub | n/a | 123 |
| "Community N" placeholders (both pages) | 468 / 468 | **0** |
| horizontal scroll at 390 px (fastapi) | 444 px vs 390 | none |
| suite | 4,953 passed / 4 skipped / 3 known-environmental | 4,960 passed / 4 skipped / same 3 |

**Policy note.** An agent force-added the rendered artifacts into git. That was
reverted: `sprawl-out/` is gitignored deliberately (`.gitignore:16`) and the
biographies live on disk as deliverables. Tracking them is an owner decision,
not one to make silently in passing.
