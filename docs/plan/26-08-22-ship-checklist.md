# Ship checklist — sprawl v1 (A6)

> Prepped 26-08-22 for `docs/plan/26-08-22-tasks-biography-regen2.md`'s A6 (P0),
> carried from `26-08-13-tasks-publish-readiness.md`'s A9. This is prep only — every
> command below is for **you** to run. Nothing in this file was executed against a
> real remote, PyPI, or GitHub release by the agent that wrote it.

## Step 0 — DONE: renamed the PyPI distribution to `sprawl-graph`

Checked live against `pypi.org/pypi/sprawl/json`: **`sprawl` was an existing,
unrelated package** — a log-formatting utility by Levi Notik
(`projects@levinotik.com`), version 0.1.2 at the time. `twine upload` / trusted
publishing would simply have failed under that name.

**Decision taken: option 1** — pip distribution name and console-script name are
independent, so the fix was to rename only the *PyPI distribution* to
`sprawl-graph` and keep the `sprawl` CLI command, the `sprawl` importable module,
and the `[project.scripts] sprawl = ...` entry point exactly as they were. `pip
install sprawl-graph` (or `uv tool install sprawl-graph` / `pipx install
sprawl-graph`) still gives you a `sprawl` command on PATH. The full rename landed:
- `pyproject.toml` — `[project] name = "sprawl-graph"`; `[project.scripts]`
  untouched
- `uv.lock` — regenerated (`uv lock`)
- `README.md` — every `pip install sprawl` / `uv tool install sprawl` / `pipx
  install sprawl` / `uvx --from sprawl` install-target reference updated to
  `sprawl-graph` (CLI command references like `sprawl install`, `sprawl query`,
  etc. were left untouched); the "Official package" note (was line 238) now states
  the distribution is `sprawl-graph`
- `tools/skillgen/fragments/**/*.md` — every install-command reference updated the
  same way, then regenerated via `python -m tools.skillgen` and re-blessed via
  `python -m tools.skillgen --bless`; `tools/skillgen/gen.py` gained a new
  sanctioned-diff predicate (`_is_pypi_distribution_rename_line`) so the
  aider/devin monolith round-trip guard accepts the renamed install lines;
  `uv run pytest tests/test_skillgen.py -q` passes
- `.github/workflows/publish.yml` — `environment.url` updated to
  `https://pypi.org/project/sprawl-graph/`, plus a `PyPI project name` line added
  to the one-time trusted-publisher setup comment
- `docs/overview.md` line 7 — now states the PyPI distribution name is
  `sprawl-graph`, distinct from the `sprawl` CLI/module
- `sprawl/cache.py`, `sprawl/__main__.py`, `sprawl/install.py`, `sprawl/serve.py`
  — a real bug the rename would otherwise have shipped: all four call
  `importlib.metadata.version("sprawl")` to read the installed package's own
  version, and `importlib.metadata` resolves by *distribution* name, not module
  name, so on a real `sprawl-graph` install every one of those calls would have
  silently failed soft (`__version__ = "unknown"`, breaking `sprawl --version`
  and the upgrade-nudge warning; `_EXTRACTOR_VERSION = "unknown"`, collapsing the
  AST cache's per-release namespacing; the MCP server reporting version `"0"`).
  Caught by clearing a stale `sprawl.egg-info` left in `.venv` from before the
  rename and re-checking: `version("sprawl")` raised `PackageNotFoundError`,
  `version("sprawl-graph")` correctly resolved `0.9.32`. Fixed by pointing all
  four at `"sprawl-graph"`; `uv run sprawl --version` now correctly prints
  `sprawl 0.9.32` again.

Not touched (out of scope for this pass, flagged for a follow-up if it matters):
`docs/translations/*.md` (~30 translated READMEs carry the same stale `pip install
sprawl` style install lines) and `worked/*/README.md` (demo-corpus READMEs with a
`pip install sprawl` line) — neither is part of this repo's generated-doc set per
`docs/overview.md`, and the task that drove this rename scoped the search to
README.md / tools/skillgen/fragments / pyproject.toml / docs/ / .github/workflows.

## Step 1 — Version: no bump strictly required

`pyproject.toml` is at `0.9.32`; `CHANGELOG.md` already has a populated
`## 0.9.32 (unreleased)` section (real, substantial changes — not empty). This
package/CLI has never been published under any name before, so there is no prior
PyPI release to collide with regardless of version number. Recommendation: **keep
0.9.32**, don't bump to 1.0.0 for the sake of it — the version number is a real
continuation of this fork's engineering history (per D2/R6, history was imported
intentionally, not squashed), and jumping to 1.0.0 with no architectural inflection
point to justify it would be more confusing than reassuring. Your call if you'd
rather signal "first real release" with a bump.

Either way, right before tagging: change `CHANGELOG.md`'s
`## 0.9.32 (unreleased)` header to `## 0.9.32 (<actual release date>)`, matching
every prior entry's format.

## Step 2 — Build verified locally under the renamed distribution (already done, informational)

```
uv build --sdist --wheel
```
Rebuilt after Step 0's rename landed. Ran clean: `dist/sprawl_graph-0.9.32-py3-none-any.whl`
(1.6MB) and `dist/sprawl_graph-0.9.32.tar.gz` (2.3MB), both produced with no errors
or warnings.

`uvx twine check dist/*` → **PASSED** on both artifacts.

Verified in the built wheel's metadata: `Name: sprawl-graph`, `Version: 0.9.32`;
`LICENSE`, `LICENSE-MIT`, `NOTICE` are all bundled
(`sprawl_graph-0.9.32.dist-info/licenses/`); entry points are correct and
unaffected by the rename (`sprawl = sprawl.__main__:main`,
`sprawl-mcp = sprawl.serve:_main`, `top_level.txt` still says `sprawl` — the
importable module kept its name); no local-path dependencies that would break an
external install. README.md renders as clean markdown (no unclosed
fences/tables spot-checked in the first 400 lines and the sections used for this
launch post).

## Step 3 — `pyproject.toml` project URLs (currently a known placeholder gap)

`pyproject.toml`'s `[project.urls]` only has `Upstream` pointed at the graphify fork
— there's a comment there (line 51-55) explicitly flagging this: *"Point
Homepage/Repository/Issues at the sprawl repo before the first PyPI release."* Do
this after Step 4 (once you know the real repo URL). Example (adjust org/repo name to
what you actually create):

```toml
[project.urls]
Homepage = "https://github.com/<you>/<repo>"
Repository = "https://github.com/<you>/<repo>"
Issues = "https://github.com/<you>/<repo>/issues"
Upstream = "https://github.com/uvesarshad/graphify"
```

## Step 4 — Create the public GitHub repo and push

```bash
# from this working tree
gh repo create <you>/<repo-name> --public --source=. --description "<short description>"
# gh repo create with --source=. adds it as `origin` automatically when run from
# inside the repo; if you create it via the github.com UI instead, add the remote
# yourself:
git remote add origin https://github.com/<you>/<repo-name>.git

git push -u origin main
```

`upstream` (→ `uvesarshad/graphify`) stays as-is; this only adds `origin`.

## Step 5 — One-time PyPI trusted-publisher setup

`.github/workflows/publish.yml` already implements OIDC trusted publishing (no
token/password needed) — it just needs PyPI told to trust it, once, per the
comment already in that file:

1. On pypi.org: **Your account → Publishing → Add a new pending publisher**
   (this works even before the project has ever been published)
2. PyPI Project name: `sprawl-graph`
3. Owner: `<you>` (the GitHub org/user from Step 4)
4. Repository name: `<repo-name from Step 4>`
5. Workflow name: `publish.yml`
6. Environment name: `pypi`

`publish.yml`'s `environment.url` is already updated to
`https://pypi.org/project/sprawl-graph/` (Step 0's rename).

## Step 6 — Tag and release (this triggers the real PyPI publish)

```bash
git tag v0.9.32          # or whatever version you land on in Step 1
git push origin v0.9.32

gh release create v0.9.32 --title "v0.9.32" --generate-notes --latest
```

Publishing the GitHub Release fires `publish.yml` automatically (`on: release:
types: [published]`): it builds sdist+wheel, checks the version matches the tag,
runs `twine check`, then uploads via OIDC. Watch it: `gh run watch` or
`gh run list --workflow=publish.yml`.

**Manual fallback** (only if you want to upload without going through a GitHub
Release, e.g. to test): `uv build --sdist --wheel && uvx twine upload dist/*` — this
needs a real PyPI API token (`~/.pypirc` or `TWINE_PASSWORD`) since it bypasses OIDC
trusted publishing, which only activates on the workflow run above.

`release-graph.yml` also fires on the same release event and attaches a
self-graph tarball (`sprawl-self-graph.tar.gz`) to the release automatically — no
action needed, just confirm it succeeded.

## Step 7 — Verify the published package installs

```bash
uv tool install sprawl-graph
sprawl --help
```
from a clean shell/machine if possible, to catch anything Step 0's rename missed.

## Step 8 — Publish the launch post

Draft is at `docs/plan/26-08-05-launch-post-draft.md` (rewritten 26-08-22 to lead
with the FastAPI biography per F9 — see that file's header for why). Before
publishing:
- Re-run `sprawl biography https://github.com/tiangolo/fastapi` fresh so the linked
  artifact reflects today's P1/P2 generator fixes (the on-disk
  `sprawl-out/biographies-regen2/fastapi-biography.md` predates them)
- Host the resulting HTML somewhere public (GitHub Pages, a gist, or attach it to the
  Step 6 release) and swap the placeholder link in the draft
- Update the launch post's install line to `pip install sprawl-graph` / `uv tool
  install sprawl-graph` (Step 0's rename) ahead of `sprawl biography <path>`
- Post it wherever you'd planned (own blog / HN / wherever D1 pointed)

---

## Quick status recap

| Step | State |
| --- | --- |
| 0. Resolve PyPI name collision | **Done** — renamed distribution to `sprawl-graph`, CLI stays `sprawl` |
| 1. Version decision | Recommendation given, no action required unless you want a bump |
| 2. Local build + twine check | **Done** — rebuilt as `sprawl_graph-0.9.32`, passed clean |
| 3. `pyproject.toml` URLs | Waiting on step 4's real repo URL |
| 4. Create repo, add origin, push | Not started (you) |
| 5. PyPI trusted-publisher setup | Not started (you) |
| 6. Tag + GitHub release (auto-publishes) | Not started (you) |
| 7. Verify install | Not started (you) |
| 8. Publish launch post | Draft ready, needs fresh FastAPI render + hosted link |
