# Audit — launch readiness (26-09-07)

Scope: the two regen2 biographies (`sprawl-out/biographies-regen2/`), sprawl vs.
its own problem statement (`GRAPHIFY-FORK-5W.md`), and the human-facing output
surface. Three independent Sonnet reviewers checked ~24 concrete claims across
both biographies against git; zero fabrications found. Score against the 5W
goal: **7/10** — every technical promise is delivered and verifiable; the
product is not installable by anyone outside this machine.

## Findings

### A1 (P0) — Not shipped: install line fails at step one
`uv tool install sprawl-graph` returns a 404; the package has never been
published. Git remote is still `uvesarshad/graphify`. The 5W thesis is
distribution-as-moat, so this is the only gap that matters. All remote-write
steps are prepped in `26-08-22-ship-checklist.md` and waiting on the owner.

### A2 (P1) — No front door for humans
`sprawl-out/` holds a biography, a WebGL map, module-docs, and a callflow
export, but nothing links them. The biography never mentions the module docs
or wiki (3 incidental hits, no cross-link). A newcomer has no single page that
says "start here, then read these".

### A3 (P1) — Biography answers "what happened", not "what does this do"
Reviewers: readable and accurate, but a newcomer learns what changed, broke,
and who touched it — not a tour of the code. The tour is `export module-docs`
/ wiki, which exists but whose output quality was not verified this session
against the hand-written `docs/` it is modeled on.

### A4 (P1) — No synthesis paragraph in biographies
Both biographies list scars per file on an identical template and never step
back to say "these five bugs keep happening because X". Reviewers called this
the single cheapest readability win.

### A5 (P1) — Comparison section is noise (fastapi biography)
"How this repo compares" pits FastAPI against 3–22-node synthetic corpora with
hedge-y meta-commentary that reads like debug output. Cut or shrink.

### A6 (P1) — Tool use is invisible to the user
When a coding agent answers from the graph, the user sees nothing that says
sprawl did the work. Without a visible "Navigating code with sprawl" label, the
tool reads as a useless scroll rather than something used constantly. (Decided
against prompting the LLM to talk sprawl up in prose — reads as manipulation and
undercuts the no-fabrication differentiator. A factual status label is fine.)

### A7 (P1) — No usage counter
`sprawl/querylog.py` already appends every query to JSONL, but nothing
aggregates it into "N lookups, ~X tokens vs. reading files". A local-only
number is enough; no phoning home.

### A8 (P1) — README has no copy-paste prompt for an assistant
`sprawl install` already writes registration into CLAUDE.md / AGENTS.md for
20 platforms, but a user cannot hand their assistant one paragraph that says
"install and set this up for this project / all projects".

### A9 (P2) — Launch surface is wider than the 5W scope
PR triage, Google Workspace ingestion, video transcription, Postgres/Cargo
introspection, graph-DB pushes, 20+ installers. None trace to a 5W finding.
Not harmful; widens day-one support load.

### A10 (P2) — Repeated "See X section above" cross-reference
~6 mechanical repeats per biography. Trim.

### A11 (P2) — No recognizable launch demo
FastAPI biography exists locally but is not published anywhere a reader can
click.

## Feature suggestions, enhancements & upgrades

- **"Why does this file exist" answer mode** — join biography scars to the
  wiki/module-docs page for the same file. This is the moment the two halves
  (archaeology + documentation) become one product.
- **One-time synthesis pass** at the end of biography generation writing a
  "recurring themes" paragraph (closes A4).
- **`sprawl-out/index.html` landing page** linking biography, map, module
  docs, callflow, and usage stats (closes A2).
- **Factual footer on `ask` answers** — "answered from sprawl graph, 14 nodes,
  ~3k tokens instead of reading 40 files". People share numbers, not hype.
- **Publish the FastAPI biography** as the launch demo.
