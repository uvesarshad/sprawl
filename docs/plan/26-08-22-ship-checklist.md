# Ship checklist — sprawl v1 (A6)

> Prepped 26-08-22 for `docs/plan/26-08-22-tasks-biography-regen2.md`'s A6 (P0),
> carried from `26-08-13-tasks-publish-readiness.md`'s A9. This is prep only — every
> command below is for **you** to run. Nothing in this file was executed against a
> real remote, PyPI, or GitHub release by the agent that wrote it.

## Step 0 — BLOCKER: the PyPI name `sprawl` is already taken

Checked live against `pypi.org/pypi/sprawl/json`: **`sprawl` is an existing, unrelated
package** — a log-formatting utility by Levi Notik (`projects@levinotik.com`), current
version 0.1.2. `twine upload` / trusted publishing will simply fail (or worse, if you
ever somehow had upload rights, would ship your package under someone else's listing)
under this name. This has to be resolved before any of the steps below.

README.md line 238 currently asserts *"The PyPI package is `sprawl`. Other `sprawl*`
packages on PyPI are not affiliated."* — that line is now confirmed false and needs to
change along with whatever you decide here.

**Your options, roughly in order of least disruption:**

1. **Pick a different PyPI *distribution* name, keep the `sprawl` CLI command.** pip
   package name and console-script name are independent — you can `pip install
   sprawl-graph` and still get a `sprawl` command on PATH (the `[project.scripts]`
   entry point name is what's typed, not the package name). Checked available on PyPI
   right now: `sprawl-graph`, `sprawl-kg`, `sprawl-code`, `sprawl-mine`, `get-sprawl`,
   `codesprawl`. (`sprawl-cli` is also taken, by an unrelated "Zero-Trust Agentic
   Fabric" package — avoid it.) This is the option most consistent with everything
   else already built (skill files, docs, `sprawl` command name everywhere).
2. **Try to acquire the `sprawl` name** from the current owner (PyPI's dormant-package
   process) or ask if they'd release it — 0.1.2, small utility, may be abandoned, but
   this is not guaranteed or fast and shouldn't block the rest of shipping.
3. **Full rename** (CLI command too) — much larger blast radius, not recommended
   given everything else is already built around `sprawl`.

**If you go with option 1 (recommended), the actual rename touches:**
- `pyproject.toml` — `[project] name = "..."` (keep `[project.scripts] sprawl = ...`
  as-is)
- `uv.lock` — regenerate (`uv lock`) after the pyproject change
- `README.md` — ~10 references to `pip install sprawl` / `uv tool install sprawl` /
  the "Official package" note (line 238) / the pypi.org badge if any
- `tools/skillgen/fragments/**/*.md` — 25+ install-command references; per
  `CLAUDE.md`'s hard rule, edit the **fragments**, not the generated
  `sprawl/skills/`/`sprawl/always_on/` files, then `python -m tools.skillgen` to
  regenerate and re-bless, or CI's `skillgen-check` job fails the PR
- `.github/workflows/publish.yml` — the `environment.url` (currently
  `https://pypi.org/project/sprawl/`)
- `docs/overview.md` line 7 — "It ships as a single Python package on PyPI (name:
  sprawl)"

This is real work, not a one-line fix — budget it as its own pass before the rest of
this checklist, or accept doing steps 1-4 below in parallel with it and only running
step 6 (the actual PyPI upload) once the new name is fully wired through and
`python -m tools.skillgen --check` passes clean.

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

## Step 2 — Build verified locally (already done, informational)

```
uv build --sdist --wheel
```
Ran clean: `dist/sprawl-0.9.32-py3-none-any.whl` (1.6MB) and
`dist/sprawl-0.9.32.tar.gz` (2.3MB), both produced with no errors or warnings.

`uvx twine check dist/*` → **PASSED** on both artifacts.

Verified in the built wheel's metadata: `LICENSE`, `LICENSE-MIT`, `NOTICE` are all
bundled (`sprawl-0.9.32.dist-info/licenses/`); entry points are correct
(`sprawl = sprawl.__main__:main`, `sprawl-mcp = sprawl.serve:_main`); no local-path
dependencies that would break an external install. README.md renders as clean
markdown (no unclosed fences/tables spot-checked in the first 400 lines and the
sections used for this launch post).

If you rename the package (Step 0), rebuild after the rename lands and re-run both
checks — the artifact above still says `sprawl-0.9.32`.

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
2. PyPI Project name: `<final package name from Step 0>`
3. Owner: `<you>` (the GitHub org/user from Step 4)
4. Repository name: `<repo-name from Step 4>`
5. Workflow name: `publish.yml`
6. Environment name: `pypi`

If the final package name differs from `sprawl` (Step 0), also update
`publish.yml`'s `environment.url` (`https://pypi.org/project/sprawl/` →
`https://pypi.org/project/<final-name>/`).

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
uv tool install <final-name>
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
- Update the `sprawl biography <path>` install line if Step 0 changed the install
  command
- Post it wherever you'd planned (own blog / HN / wherever D1 pointed)

---

## Quick status recap

| Step | State |
| --- | --- |
| 0. Resolve PyPI name collision | **Not started — blocks step 6** |
| 1. Version decision | Recommendation given, no action required unless you want a bump |
| 2. Local build + twine check | **Done** — passed clean |
| 3. `pyproject.toml` URLs | Waiting on step 4's real repo URL |
| 4. Create repo, add origin, push | Not started (you) |
| 5. PyPI trusted-publisher setup | Not started (you) |
| 6. Tag + GitHub release (auto-publishes) | Not started (you) |
| 7. Verify install | Not started (you) |
| 8. Publish launch post | Draft ready, needs fresh FastAPI render + hosted link |
