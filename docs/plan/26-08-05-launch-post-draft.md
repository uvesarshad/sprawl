# Launch post draft — FastAPI as the showcase

> Status: DRAFT for Uves's review. Not published anywhere.
>
> **26-08-22 rewrite.** Per `docs/plan/26-08-22-audit-biography-regen2.md` F9 and the
> ship-prep decision that followed it, this draft now leads with the **FastAPI**
> biography, not sprawl's own. Two reasons, both load-bearing:
>
> 1. F9: FastAPI's mining was independently verified 15/15 claims; sprawl's own
>    biography still carries the imported-history caveat A1/A2 hedged but could not
>    remove (this repo's history was imported wholesale from the `graphify` fork it
>    was renamed from, per `TL.2`/`DECIDE-0`, `cb9704bca`, 2026-08-09).
> 2. Checked while rewriting this draft: of the 7 "weirdest pieces of code in *our
>    own* codebase" items in the previous draft, only **1 of 7** (`cb9704bca`, the
>    rename itself) was actually authored inside this fork. The other six —
>    `db410d0d0`, `5f57c46b9`, `2323ce193`, `bee384981`, `363f036e5`, `6d42c48f4` —
>    are all authored by `safishamsi`, `WSHAPER`, or `Bob Spryn` on the imported
>    upstream `graphify` history, predating this repo's own existence as a GitHub
>    entity (`gh repo view uvesarshad/graphify` → created 2026-07-28; five of the
>    six commits predate that date). Framing those as "our own codebase's history"
>    in a public post would have reproduced exactly the credibility problem A1/A2
>    fixed inside the biography itself — just moved into the marketing copy instead
>    of the product. Cut rather than patched: see "Notes for Uves" at the bottom.
>
> Source for the FastAPI stories below: `sprawl-out/biographies-regen2/fastapi-biography.md`
> (regen2 run, post A1-A25/F1-F8 fixes to the generator — see note at the bottom about
> re-running this before publishing, since the on-disk regen2 artifact predates
> today's P1/P2 fix wave). Every citation is a real commit hash / PR number pulled
> from that file — none invented for this post.

---

## Title options (pick one)

1. **We pointed our own tool at FastAPI's entire history. Here's what fell out.**
2. Your repo already contains its own biography. We just made it readable.
3. `git blame` tells you who. This tells you why.

(Draft below uses #1 as the working title.)

---

## Draft body

# We pointed our own tool at FastAPI's entire history. Here's what fell out.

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

To see whether this actually generalizes — not just works on a codebase we already
know by heart — we pointed it at FastAPI: 7.7 years of history, 7,644 commits, 911
authors, no manual curation. It read the whole thing back through git and the code
graph and wrote this up on its own.

## 1. The April Fool's decorator that had to be surgically removed

Someone merged an `@app.vibe()` decorator onto the `FastAPI` class as an April Fool's
joke. It stayed live for two weeks, until a user flagged that it could reach
production and warned the maintainers not to "go breaking everyone's production
apps." It was torn back out.

[PR #15363](https://github.com/tiangolo/fastapi/pull/15363) ·
[`ae4e45c5c`](https://github.com/tiangolo/fastapi/commit/ae4e45c5cc20a1e1503fbcab2369821d188feb09)
· 2026-04-16

## 2. The bug where a model encoded differently depending on where you put it

`exclude_defaults` was forwarded correctly when `jsonable_encoder` recursed into a
list, tuple, or set — but silently dropped when it recursed into a dict's keys and
values. The exact same Pydantic model encoded two different ways depending on whether
it sat inside a list or a dict.

[PR #16043](https://github.com/tiangolo/fastapi/pull/16043) ·
[`aadfcce76`](https://github.com/tiangolo/fastapi/commit/aadfcce76380ab169fe172d5cda21722e53c4924)
· 2026-07-28

## 3. The load-bearing file nobody wants to touch

sprawl scores every file on churn × how much of the codebase depends on it × how many
documented traps it carries, and prints the single highest scorer as "the load-bearing
hack." For FastAPI, that's `routing.py`: 1,773 other parts of the graph connect to it,
and the excavation recorded six traps future contributors tripped over, including a
perf-motivated rewrite that avoids flattening dependencies purely to compute body
fields (a roughly 4x win) and an SSE-streaming fix that decouples generator iteration
from the keepalive timer specifically to stop a `CancelledError` from finalizing the
generator mid-stream.

Every citation on the full page resolves to a real commit — we spot-checked by hand
before writing any of this down.

**[Read the full FastAPI biography →](../../sprawl-out/biographies-regen2/fastapi-biography.html)**
*(link target for Uves: swap for a hosted URL once this ships — see the checklist)*

---

## We also run it on ourselves

sprawl's own repo is young under this name — it was forked and renamed from an
earlier project a few months ago — so most of its own history isn't really "ours" to
tell war stories about yet. FastAPI, with 7.7 years of somebody else's independent
history, was the fairer test of whether this generalizes. As sprawl's own history
grows past what it inherited, its own biography will get more interesting to read too.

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

- **What changed from the 26-08-05 draft:** the old draft led with "the 7 weirdest
  pieces of code in sprawl" (our own repo) and treated FastAPI as a secondary "we also
  ran it on FastAPI" coda. This rewrite flips that: FastAPI leads, and the sprawl
  self-referential section is cut down to one honest paragraph instead of a 7-item
  list, because 6 of those 7 items turned out to be imported upstream history authored
  by other people (`safishamsi`, `WSHAPER`, `Bob Spryn`), not this fork's own work —
  see the verification at the top of this file. Presenting them as "our own codebase"
  war stories would have undercut the exact credibility problem this ship-prep pass
  was trying to fix.
- **Before publishing:** the FastAPI stories above are sourced from
  `sprawl-out/biographies-regen2/fastapi-biography.md`, which was generated *before*
  today's (26-08-22) P1/P2 fix wave to `sprawl/exporters/biography.py` (truncation,
  `labelled by claude-cli` leaking into prose, the "Buried: 13" arithmetic mismatch,
  etc. — see `docs/plan/26-08-22-tasks-biography-regen2.md`). The three cited stories
  above were spot-checked against the current file and are accurate as quoted, but the
  full linked page still has some of the now-fixed cosmetic issues elsewhere on it.
  Re-run `sprawl biography https://github.com/tiangolo/fastapi` fresh before
  publishing so the linked artifact matches the polish level the fixes describe, then
  swap the link target above (an `sprawl-out/` path won't resolve for anyone but you —
  host the HTML file somewhere public, e.g. a GitHub Pages branch, a gist, or attached
  to the GitHub release, and link that URL instead).
- Title, framing, and item selection are a first pass — swap items or replace the
  whole thing if a different framing reads better once you've read the fresh render.
  The fastapi-biography.md file has more citable material than used here (see its
  "most scarred" and "graveyard" sections).
- Per D1: nothing here states or implies a virality/growth motive. The public framing
  throughout is the Decision Shadow problem (deep context living in commit
  history/PR threads/hallway talk, invisible to AI agents reading the code today).
- The PyPI package name blocker found during this ship-prep pass (see
  `docs/plan/26-08-22-ship-checklist.md`) blocks the `sprawl biography` install
  instruction above if the distribution name changes — the CLI command itself
  (`sprawl`) is expected to stay the same either way, only the `pip install <name>`
  target would change. Confirm the final name before publishing this post.
