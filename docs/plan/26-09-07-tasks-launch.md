> Source audit: [26-09-07-audit-launch](./26-09-07-audit-launch.md)
> Updated: 26-09-08 · 14/16 done (A1 deferred to owner — see note below; A11 in progress, FastAPI biography regenerating)

> A1 requires creating a public GitHub repo, PyPI trusted-publisher setup (interactive pypi.org login), and tagging a real release — all irreversible, externally-visible actions under the owner's own accounts. Owner decision (26-09-07): skip A1 for this session; coordinator proceeds with A2-A11 and the suggested enhancements.

- [ ] **(A1, P0)** Ship: create the public `sprawl` GitHub repo, point the remote at it, set up PyPI trusted publishing for `sprawl-graph`, tag and release. Follow `26-08-22-ship-checklist.md`; verify `uv tool install sprawl-graph && sprawl --version` works from a clean machine. — **deferred to owner**, not attempted this session.
- [x] **(A2, P1)** Generate a `sprawl-out/index.html` front door that links the biography, WebGL map, module-docs, callflow export, and usage stats; make the biography header link to it and to module-docs.
- [x] **(A3, P1)** Run `sprawl export module-docs` on this repo and compare side-by-side with hand-written `docs/`; fix the largest gaps before advertising it as the documentation generator.
- [x] **(A4, P1)** Add a one-time synthesis pass at the end of biography generation that writes a "recurring themes" paragraph across the scar narratives.
- [x] **(A5, P1)** Cut or shrink the "How this repo compares" section in the biography template; drop synthetic-corpus rows entirely.
- [x] **(A6, P1)** Make tool use visible: set the skill / MCP tool descriptions and any status text so harnesses display "Navigating code with sprawl" (or similar) whenever the agent queries the graph. No prose self-promotion.
- [x] **(A7, P1)** Aggregate `querylog.py` into a local usage counter: lookups count, estimated tokens returned vs. estimated tokens for reading the touched files. Expose via `sprawl stats` and the index page. Label as an estimate; local only.
- [x] **(A8, P1)** Add a copy-paste "give this to your assistant" paragraph to the README for (a) this project and (b) all projects; it should run `sprawl install` and explain what sprawl is and when to use it.
- [x] **(A9, P2)** Trim the launch README to the core story (history mining + large-graph map); move PR triage, Workspace, transcription, DB introspection, graph-DB pushes to a "More" section.
- [x] **(A10, P2)** Reduce the repeated "See X section above" cross-references in the biography template to one per section.
- [ ] **(A11, P2)** Publish the FastAPI biography (regen2, after A4/A5/A10) somewhere clickable and link it from the README as the demo.

## Suggested enhancements

- [x] Add a "why does this file exist" answer mode that joins the biography scars to the wiki/module-docs page for the same file.
- [x] Add a short "start here" orientation paragraph at the top of every biography for human readers.
- [x] Append a factual footer to `ask` answers: nodes used and estimated tokens vs. reading the files. — delivered as part of A7 (`format_usage_footer` in sprawl/querylog.py).
- [x] Wire the usage counter into the `ask` footer so the number the user sees is the same one on the index page. — confirmed: both `format_usage_footer` (ask) and `sprawl-out/index.html` (A2) call the same `sprawl.querylog.usage_summary()`.
- [x] Re-run the sprawl biography after A4/A5/A10 land and keep it in the repo as the self-demo. — committed at docs/demo/BIOGRAPHY.{html,md}.
