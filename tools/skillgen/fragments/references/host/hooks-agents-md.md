# sprawl reference: commit hook and native AGENTS.md integration

Load this when the user asked to install the post-commit hook or wire sprawl into a project's AGENTS.md.

## For git commit hook

Install a post-commit hook that auto-rebuilds the graph after every commit. No background process needed - triggers once per commit, works with any editor.

```bash
sprawl hook install    # install
sprawl hook uninstall  # remove
sprawl hook status     # check
```

After every `git commit`, the hook detects which code files changed (via `git diff HEAD~1`), re-runs AST extraction on those files, and rebuilds `graph.json` and `GRAPH_REPORT.md`. Doc/image changes are ignored by the hook - run `/sprawl --update` manually for those.

If a post-commit hook already exists, sprawl appends to it rather than replacing it.

---

## For native AGENTS.md integration@@AGENTS_HEADING_SUFFIX@@

Run once per project to make sprawl always-on in @@HOST_DISPLAY@@ sessions:

```bash
@@AGENTS_INSTALL_BLOCK@@
```

This writes a `## sprawl` section to the local `AGENTS.md` that instructs @@HOST_DISPLAY@@ to check the graph before answering codebase questions and rebuild it after code changes. No manual `/sprawl` needed in future sessions.
@@AGENTS_PRETOOLUSE_NOTE@@
```bash
@@AGENTS_UNINSTALL_BLOCK@@
```
