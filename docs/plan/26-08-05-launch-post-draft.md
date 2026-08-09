# Launch post draft — "The 7 weirdest pieces of code in sprawl"

> Status: DRAFT for Uves's review. Not published anywhere. Sourced entirely from the
> regenerated `sprawl-out/biographies/sprawl-biography.html` and `fastapi-biography.html`
> (26-08-09, post-rename). Every citation below is a real commit hash pulled from those
> files — none invented for this post. Public framing follows GRAPHIFY-FORK-5W.md D1: the
> story is the Decision Shadow problem; virality intent is not mentioned anywhere below.

---

## Title options (pick one)

1. **The 7 weirdest pieces of code in sprawl — and the incidents that created them**
2. Your repo already contains its own biography. We just made it readable.
3. We pointed our own tool at itself. Here's what fell out.

(Draft below uses #1 as the working title; swap the H1 if Uves prefers #2/#3.)

---

## Draft body

# The 7 weirdest pieces of code in sprawl — and the incidents that created them

`git blame` tells you who touched a line. It doesn't tell you why — that lives in a
commit message somebody rushed, a PR review comment, a Slack thread that's since
scrolled away, or last month's AI coding session. As more code gets read and written
by agents instead of humans, that gap matters more, not less: an agent sees the code
as it is today, not as it evolved, and it will cheerfully re-introduce a bug your team
already paid for once.

sprawl is a tool that mines that history back out — commit messages, revert chains,
PR discussions — and joins it to a structural code graph, so the "why" is sitting
right next to the "what." We built a `biography` command to prove it: point it at a
repo and it writes up the oldest surviving code, the most-scarred files, the graveyard
of abandoned approaches, and the one file everything depends on that nobody wants to
touch.

We ran it on our own repo first. Here's what our own codebase's history said about
itself.

## 1. The test suite that couldn't tell two `env/` directories apart

`detect.py` decides what counts as source code. At some point it started treating any
directory named `env`, `.env`, or `*_env` as a Python virtualenv and skipping it
outright — reasonable, until you're indexing a hardware-verification repo where
`env/` is a real, tracked source directory (this is a genuinely common layout in
UVM/ASIC codebases). Those files vanished from the graph with zero trace, no warning,
nothing in the logs.

`db410d0d0` · 2026-07-20

## 2. The bug that made one repo's graph 21x too big

`detect()` never read `.git/info/exclude`. On a repo using `git worktree add`, that
meant every nested worktree got walked and indexed as if it were original content.
One real repo's graph went from **9.4k nodes / 10MB to 210k nodes / 311MB** — about
77% of it duplicate data from worktrees the tool should have ignored.

`5f57c46b9` · 2026-07-12

## 3. The bug where our own tool grep'd itself into every command

The opencode install template had a reminder string with backticks in it. In bash,
backticks aren't quotes — they're command substitution. So every `grep`, `rg`, or
`find` a user ran silently executed our own CLI in the background and leaked its
output into the tool results it was supposed to be searching. The tool that exists to
surface hidden behavior was, for a while, quietly running itself.

`2323ce193` · 2026-06-21

## 4. The guard that erased its own case for existing

We added a safeguard so one ambiguous, same-named function definition wouldn't wreck
the whole call graph. The guard worked too well: it bailed out on *any* name with two
or more definitions — so a single same-named test mock (in one real case, a 76-stub
Pester test suite) wiped out the entire real cross-file call graph it was supposed to
protect.

`bee384981` · 2026-06-30

## 5. The badge that DDoS'd itself off the README

An inline star-history.com SVG badge worked fine — until the repo got big enough that
the badge's own service rate-limited it and started serving a permanent 503. Nobody
fixed the badge. It just got deleted.

`363f036e5` · 2026-07-22

## 6. The rebuild that silently renamed a fifth of its own communities

Incremental rebuilds cached community labels keyed by community ID. The problem: our
own re-clustering step reassigns those IDs on every run. On a real graph this
mislabeled **162 of 515 communities** — an authentication namespace ended up labeled
with unrelated SQL code, and nobody would have known without a byte-level diff.

`6d42c48f4` · 2026-07-26

## 7. The commit that deleted 219 files and renamed the whole project in one sitting

The biggest single upheaval in this repo's history isn't a bug fix — it's the day we
renamed the tool. `refactor!: rename the tool graphify -> sprawl` touched 983 commits'
worth of accumulated history across 219 files in one pass: the package directory, the
CLI entry points, every doc, every generated skill file. Sprawl's own biography
excavator watched itself get renamed and wrote it up as a graveyard entry, like any
other dead code path.

`cb9704bca` · 2026-08-09

---

## We ran it on FastAPI too

Our own repo is four months old. To see whether this actually generalizes, we pointed
`sprawl biography` at FastAPI — 7.7 years of history, 7,604 commits, 909 authors — and
let it excavate on its own, no manual curation.

**The April Fools joke that had to be surgically removed.** Someone merged an
`@app.vibe()` decorator onto the `FastAPI` class as an April Fool's joke. It stayed for
two weeks, until a user flagged that it could reach production and warned the
maintainers not to "go breaking everyone's production apps." It was torn back out.

`ae4e45c5c` · 2026-04-16 · PR #15363

**The security fix hiding in a routing file.** `strict_content_type` defaults to
`True` and can silently reject requests whose `Content-Type` header doesn't match —
that's not a bug, it's a deliberate hardening: browsers can send a body with no
`Content-Type` at all, which lets it slip past CORS preflight. FastAPI closed that
hole by making the strict check the default.

`22354a253` · 2026-02-23 · PR #14978

Every citation on both lists resolves to a real commit — we spot-checked by hand
before writing any of this down.

---

## Try it on your own repo

```
sprawl biography <path-or-github-url>
```

One command: clone (if it's a URL), extract, excavate, render. Self-contained HTML,
no server required to view it, works with a local model or your own API key.

*git blame tells you who. This tells you why.*

---

## Notes for Uves (not part of the post)

- Every incident above is cited with a real commit hash from the regenerated
  `sprawl-biography.md` / `fastapi-biography.md` (26-08-09, post-rename, zero
  leftover "graphify" strings as this tool's own name anywhere in the generated
  output — the handful of "graphify" mentions still inside those files are the
  genuinely historical ones: this repo's package really was named `graphify/` until
  the TL.2 rename, and the biography's whole job is to narrate exactly that kind of
  history honestly, so those were left in on purpose, not scrubbed).
- Title, framing, and item selection are a first pass — swap items, trim to a
  different N, or replace the whole thing with FastAPI-first framing if that reads
  better. The two source biographies have more good stories than are used here
  (`test_serve.py`, `test_js_import_resolution.py`, and FastAPI's `routing.py`
  load-bearing-hack section all have citable material not included above).
- Per D1: nothing here states or implies a virality/growth motive. The public framing
  throughout is the Decision Shadow problem (deep context living in commit history/PR
  threads/hallway talk, invisible to AI agents reading the code today).
