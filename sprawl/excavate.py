"""excavate — deterministic git-history harvester + no-LLM enrichment (PRD M2.1/M2.2).

The join key of the whole excavation pass: a graph node carries ``source_file``
(+ ``source_location``), which is exactly what ``git log`` needs to hand back
the commits that produced those lines. :func:`harvest` walks that join and
returns a :class:`HistoryBundle` — the raw material every later M2 stage
(deterministic churn/scar scoring in T2.5, GitHub enrichment in T2.3, the
opt-in LLM distiller in T2.6) is layered on top of.

**This module is deterministic and offline.** No LLM, no network, no GitHub
API — only ``git`` subprocesses against a local repo. That keeps `--no-llm`
useful on its own and keeps the default pipeline free of LLM calls (PRD global
rule). The one exception is explicit and opt-in: :func:`harvest_with_github`
(T2.3), a separate function that lazily imports ``sprawl.github_enrich`` and
attaches its result to ``HistoryBundle.github``. :func:`harvest` itself never
touches the network, and importing this module cannot pull in an HTTP client.

**v1 scope is file-level nodes only** (PRD R5, cost control). The AST extractor
emits one file-hub node per source file plus one node per symbol inside it; a
hub is recognised by :func:`is_file_level_node`. Symbol-level excavation is
explicitly out of scope, but the ``git log -L`` line-range path is implemented
and used whenever a node does carry a real range, so a later symbol-level pass
does not need a second code path.

Safety discipline (mirrors ``sprawl.security``):

* Every git invocation is an **argument list**, never a shell string — a
  ``source_file`` containing ``; rm -rf /`` or backticks is passed to git as a
  filename and nothing else.
* Paths are resolved and required to stay **inside** ``repo_root``, the same
  containment check ``security.validate_graph_path`` applies to graph files.
* ``--literal-pathspecs`` disables git's pathspec magic, so a ``source_file``
  beginning with ``:`` cannot become ``:(exclude)``/``:(glob)`` directives, and
  ``--`` separates options from paths so a leading ``-`` cannot become a flag.
* ``--no-ext-diff --no-textconv`` refuse to run a repo-supplied external diff
  or textconv driver — harvesting an untrusted clone must not execute code
  from its ``.git/config``.
* Output is read through a hard byte cap and a kill-timer, so a pathological
  history cannot exhaust memory or hang the caller.

**Deterministic pre-pass (T2.5).** :func:`harvest` produces raw history;
:func:`enrich_node` turns it into the three node attributes `--no-llm` mode
ships — :func:`churn_score`, :func:`scar_count` and a docstring/export-derived
:func:`summarize_source`. None of them calls an LLM, so the M1 heat overlay
(which reads ``scar_count``/``churn_score``) has real data offline and the LLM
distiller (T2.6) is a strict upgrade over a working floor, not a prerequisite.
:func:`enrich_graph` is the batch entry point a CLI (T2.9) wraps, and
:func:`sanitize_enrichment_fields` is the ``to_json`` hook that keeps the three
fields **additive** — a graph that was never excavated serialises byte-for-byte
as before, exactly as ``layout.sanitize_position_fields`` does for ``x``/``y``.
"""

from __future__ import annotations

import ast
import math
import re
import subprocess
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sprawl.security import sanitize_label

# ── size caps ────────────────────────────────────────────────────────────────
#
# MAX_DIFF_BYTES: 4 KiB of patch text per commit. Chosen deliberately, not
# arbitrarily: 4 KiB is roughly 1k LLM tokens, so a full 200-commit bundle
# stays inside a ~200k-token budget even before the distiller trims it, and a
# 4 KiB window comfortably holds the 1-3 hunks that carry a typical fix commit
# (the signal we are mining). The pathological case this exists for is real —
# an initial-commit patch of a vendored lockfile is megabytes, and this repo's
# own `uv.lock` has single-commit diffs over 40 KB.
MAX_DIFF_BYTES = 4096

# Commits kept per node. Deep-history files (thousands of commits) contribute
# rapidly diminishing signal; the newest 200 dominate churn and scar counts.
MAX_COMMITS = 200

# Commit messages are the primary git-only signal, so this is generous — but
# still bounded, since a message can embed an entire pasted stack trace.
MAX_MESSAGE_CHARS = 8000

# Hard ceiling on captured git stdout per invocation. `git log -p` on a large
# file re-emits the whole file as an add-diff for its initial commit, so raw
# output is far larger than what we keep. 8 MiB bounds peak memory while
# leaving ample headroom above the ~1 MiB a 200-commit bundle retains.
MAX_RAW_OUTPUT_BYTES = 8 * 1024 * 1024

GIT_TIMEOUT_SECONDS = 120

# Line numbers above this are treated as a malformed source_location rather
# than a real range (no source file has 10M lines).
_MAX_LINE_NUMBER = 10_000_000

# ── log wire format ──────────────────────────────────────────────────────────
#
# ASCII control characters as delimiters: RS starts each commit record, US
# separates the fixed fields, GS terminates the (multi-line, free-form) commit
# body so the patch that follows can be split off unambiguously. Commit
# messages effectively never contain these bytes, and any that did are stripped
# by _clean_text before storage.
_RS = "\x1e"
_US = "\x1f"
_GS = "\x1d"
_LOG_FORMAT = "%x1e%H%x1f%an <%ae>%x1f%aI%x1f%B%x1d"

_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")

# "L42" | "42" | "L10-L40" | "L10-40" | "10,40" | "L10:L40"
_RANGE_RE = re.compile(r"^\s*[Ll]?(\d+)\s*(?:[-,:]\s*[Ll]?(\d+)\s*)?$")

# Everything except tab and newline. Commit bodies are multi-line by nature, so
# security.sanitize_label (which strips \n and caps at 256 chars) is the wrong
# tool here — it is applied to the single-line author field, and T2.8 applies it
# again at graph.json write time, where HTML-injection safety actually matters.
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

# Strategy labels recorded on the bundle.
STRATEGY_LINE_RANGE = "line-range"
STRATEGY_WHOLE_FILE = "whole-file"
STRATEGY_NONE = "none"


# ── data structures ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class CommitInfo:
    """One commit that touched the harvested node's lines."""

    sha: str
    message: str
    author: str
    date: str
    diff_excerpt: str
    diff_truncated: bool = False

    def to_dict(self) -> dict:
        return {
            "sha": self.sha,
            "message": self.message,
            "author": self.author,
            "date": self.date,
            "diff_excerpt": self.diff_excerpt,
            "diff_truncated": self.diff_truncated,
        }


@dataclass
class HistoryBundle:
    """Everything git knows about one graph node's source lines.

    ``truncated`` is True when the node has *more* history than the bundle
    holds — the commit list hit ``max_commits``, or git's output hit the raw
    byte cap. Per-commit diff clipping is reported by ``CommitInfo.diff_truncated``
    instead, so a bundle of fully-listed commits with clipped patches does not
    misreport itself as an incomplete history.

    ``error`` is set (and ``commits`` left empty) whenever no history could be
    read at all: not a git repo, an unusable ``source_file``, a path that never
    existed. Harvesting is best-effort — :func:`harvest` never raises for these.
    """

    node_id: str
    source_file: str
    commits: list[CommitInfo] = field(default_factory=list)
    truncated: bool = False
    strategy: str = STRATEGY_NONE
    error: str | None = None
    #: Optional ``github_enrich.GitHubBundle`` attached by
    #: :func:`harvest_with_github` (T2.3). Typed loosely on purpose: this module
    #: must stay importable without ``github_enrich`` and must never acquire a
    #: network-capable import at module scope. ``None`` — the default, and the
    #: value on every git-only bundle — leaves the bundle byte-identical to a
    #: pre-T2.3 one, including through :meth:`to_dict`.
    github: object | None = None

    @property
    def commit_count(self) -> int:
        return len(self.commits)

    def to_dict(self) -> dict:
        payload = {
            "node_id": self.node_id,
            "source_file": self.source_file,
            "commits": [c.to_dict() for c in self.commits],
            "truncated": self.truncated,
            "strategy": self.strategy,
            "error": self.error,
        }
        if self.github is not None:
            to_dict = getattr(self.github, "to_dict", None)
            payload["github"] = to_dict() if callable(to_dict) else self.github
        return payload


# ── node classification ──────────────────────────────────────────────────────


def is_file_level_node(node: dict) -> bool:
    """Whether *node* stands for a whole file rather than a symbol inside one.

    Two accepted signals, unioned, because the codebase already uses both:

    * its label is the file-hub label for its ``source_file`` — the bare
      basename or the directory-qualified suffix produced by the #2032
      disambiguation pass, per ``build._is_file_node_label``. This is the AST
      extractor's one-hub-per-file convention (the same predicate the WebGL
      exporter's semantic-zoom levels are built on).
    * its ``source_location`` is exactly ``"L1"`` — the whole-file marker
      ``build.graph_has_legacy_ids``, ``affected._prefer_file_node`` and
      ``serve`` already key off.

    A node with no ``source_file`` is never file-level: there is nothing to
    harvest.
    """
    if not isinstance(node, dict):
        return False
    source_file = node.get("source_file")
    if not source_file:
        return False
    if str(node.get("source_location") or "") == "L1":
        return True
    from sprawl.build import _is_file_node_label

    return _is_file_node_label(str(node.get("label") or ""), str(source_file))


def _parse_line_range(source_location: object) -> tuple[int, int] | None:
    """``source_location`` → an inclusive ``(start, end)`` line range.

    Extractors emit ``"L<line>"`` (see ``extract.py``), but ingest paths and
    hand-written graphs supply other shapes, so bare numbers and explicit
    ranges written with ``-``, ``,`` or ``:`` are all accepted. Reversed ranges
    are swapped. Anything unparseable — absent, ``None``, a symbol name, a
    negative or absurd line number — returns ``None``, which routes the caller
    to the whole-file fallback rather than failing.
    """
    if source_location is None:
        return None
    match = _RANGE_RE.match(str(source_location))
    if not match:
        return None
    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) is not None else start
    if start < 1 or end < 1 or start > _MAX_LINE_NUMBER or end > _MAX_LINE_NUMBER:
        return None
    return (min(start, end), max(start, end))


# ── path safety ──────────────────────────────────────────────────────────────


def _repo_relative_path(repo_root: Path, source_file: object) -> str | None:
    """Repo-relative posix path for *source_file*, or ``None`` if unusable.

    Rejects empty values, NUL bytes, and — critically — any path that resolves
    outside *repo_root*. That containment check is the same one
    ``security.validate_graph_path`` performs for graph files: a node whose
    ``source_file`` is ``../../etc/passwd`` must not become a git pathspec.
    The file need not exist (it may have been deleted); only its resolved
    location is checked.
    """
    if not source_file:
        return None
    raw = str(source_file)
    if "\x00" in raw:
        return None
    candidate = Path(raw.replace("\\", "/"))
    try:
        root = repo_root.resolve()
        resolved = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
        rel = resolved.relative_to(root)
    except (OSError, ValueError, RuntimeError):
        return None
    rel_posix = rel.as_posix()
    if not rel_posix or rel_posix == ".":
        return None
    return rel_posix


# ── git plumbing ─────────────────────────────────────────────────────────────


@dataclass
class _GitResult:
    returncode: int
    stdout: str
    stderr: str
    capped: bool

    @property
    def ok(self) -> bool:
        # A capped read kills git mid-stream, so its exit status is meaningless
        # (-SIGKILL); what we captured before the cap is still valid output.
        return self.capped or self.returncode == 0


def _run_git(
    args: list[str],
    repo_root: Path,
    *,
    max_bytes: int | None = None,
    timeout: int = GIT_TIMEOUT_SECONDS,
) -> _GitResult:
    """Run ``git *args`` in *repo_root*, capturing at most *max_bytes* of stdout.

    Follows the codebase's git-subprocess convention (``prs.py``, ``hooks.py``,
    ``watch.py``): an argument list, an explicit repo via ``-C``, a timeout, and
    UTF-8 decoding with replacement rather than the platform locale codec
    (#1505). It reads incrementally instead of ``subprocess.run`` because
    ``git log -p`` output is unbounded by nature and this module must never
    buffer a whole repo's patches into memory.

    ``max_bytes`` defaults to :data:`MAX_RAW_OUTPUT_BYTES`, resolved per call so
    the constant can be lowered at runtime (tests, and a future memory-budget
    flag) rather than frozen at import.
    """
    max_bytes = MAX_RAW_OUTPUT_BYTES if max_bytes is None else max_bytes
    cmd = [
        "git",
        "--no-pager",
        # No pathspec magic: a source_file starting with ':' stays a filename.
        "--literal-pathspecs",
        "-C",
        str(repo_root),
        *args,
    ]
    try:
        proc = subprocess.Popen(  # noqa: S603 — argument list, never shell=True
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(repo_root),
        )
    except (OSError, ValueError) as exc:
        return _GitResult(returncode=127, stdout="", stderr=str(exc), capped=False)

    chunks: list[bytes] = []
    total = 0
    capped = False
    killer = threading.Timer(timeout, proc.kill)
    killer.start()
    try:
        stream = proc.stdout
        assert stream is not None
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            if total + len(chunk) >= max_bytes:
                chunks.append(chunk[: max_bytes - total])
                capped = True
                proc.kill()
                break
            chunks.append(chunk)
            total += len(chunk)
        err = b""
        if proc.stderr is not None:
            try:
                err = proc.stderr.read(65536) or b""
            except (OSError, ValueError):
                err = b""
        proc.wait()
    except (OSError, ValueError) as exc:
        proc.kill()
        proc.wait()
        return _GitResult(returncode=127, stdout="", stderr=str(exc), capped=False)
    finally:
        killer.cancel()
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass

    return _GitResult(
        returncode=proc.returncode,
        stdout=b"".join(chunks).decode("utf-8", errors="replace"),
        stderr=err.decode("utf-8", errors="replace").strip(),
        capped=capped,
    )


def _log_base_args(max_commits: int) -> list[str]:
    return [
        "log",
        "--no-color",
        # Never run a repo-supplied external diff / textconv driver.
        "--no-ext-diff",
        "--no-textconv",
        # One extra so the caller can tell "exactly at the cap" from "more".
        f"--max-count={max_commits + 1}",
        f"--format={_LOG_FORMAT}",
    ]


# ── parsing ──────────────────────────────────────────────────────────────────


def _clean_text(text: str, max_chars: int) -> tuple[str, bool]:
    """Strip control characters (keeping tabs/newlines) and cap length."""
    cleaned = _CONTROL_CHARS_RE.sub("", text)
    if len(cleaned) > max_chars:
        return cleaned[:max_chars], True
    return cleaned, False


def _cap_bytes(text: str, max_bytes: int) -> tuple[str, bool]:
    """Clip *text* to at most *max_bytes* UTF-8 bytes, never mid-codepoint."""
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return text, False
    return encoded[:max_bytes].decode("utf-8", errors="ignore"), True


def _parse_log(
    stdout: str,
    *,
    max_commits: int,
    max_diff_bytes: int,
) -> tuple[list[CommitInfo], bool]:
    """Parse the ``_LOG_FORMAT`` stream into commits. Returns (commits, truncated)."""
    commits: list[CommitInfo] = []
    truncated = False
    # records[0] is whatever preceded the first RS — always empty for real
    # output, non-empty only for garbage input, and dropped either way.
    for record in stdout.split(_RS)[1:]:
        if len(commits) >= max_commits:
            truncated = True
            break
        head, sep, diff = record.partition(_GS)
        if sep != _GS:
            # No body terminator: the byte cap clipped this record mid-stream.
            truncated = True
            break
        fields = head.split(_US)
        if len(fields) < 4:
            continue
        sha = fields[0].strip()
        if not _SHA_RE.match(sha):
            continue
        author = sanitize_label(fields[1].strip())
        date = sanitize_label(fields[2].strip())
        message, _ = _clean_text(_US.join(fields[3:]).strip(), MAX_MESSAGE_CHARS)
        excerpt, clipped = _cap_bytes(_clean_text(diff.strip("\n"), max_diff_bytes * 4)[0], max_diff_bytes)
        commits.append(
            CommitInfo(
                sha=sha,
                message=message,
                author=author,
                date=date,
                diff_excerpt=excerpt,
                diff_truncated=clipped,
            )
        )
    return commits, truncated


# ── the harvester ────────────────────────────────────────────────────────────


def harvest(
    node: dict,
    repo_root: str | Path,
    *,
    max_commits: int = MAX_COMMITS,
    max_diff_bytes: int = MAX_DIFF_BYTES,
) -> HistoryBundle:
    """Harvest git history for one graph node.

    *node* is a sprawl node dict (``id``, ``label``, ``source_file``,
    ``source_location``, …). *repo_root* is the git working tree the node's
    ``source_file`` is relative to.

    Strategy, in order:

    1. **Whole-file** ``git log --follow -p -- <file>`` when the node is
       file-level (v1 scope) or its ``source_location`` yields no usable line
       range. ``--follow`` keeps history across renames, and it is the only
       mode that works for a file deleted from the working tree.
    2. **Line range** ``git log -L <start>,<end>:<file>`` when the node carries
       a real range. If git rejects it — the path is absent from HEAD, or the
       range runs past end-of-file — the whole-file mode is retried, so a
       stale ``source_location`` degrades instead of failing.

    Never raises: unreadable history yields an empty bundle with ``error`` set.
    """
    node = node if isinstance(node, dict) else {}
    node_id = str(node.get("id") or "")
    raw_source_file = node.get("source_file")
    bundle = HistoryBundle(node_id=node_id, source_file=str(raw_source_file or ""))

    root = Path(repo_root)
    if not root.is_dir():
        bundle.error = f"repo_root is not a directory: {root}"
        return bundle

    rel_path = _repo_relative_path(root, raw_source_file)
    if rel_path is None:
        bundle.error = (
            "node has no usable source_file"
            if not raw_source_file
            else f"source_file resolves outside repo_root: {raw_source_file!r}"
        )
        return bundle

    max_commits = max(1, int(max_commits))
    max_diff_bytes = max(1, int(max_diff_bytes))
    base = _log_base_args(max_commits)

    line_range = None
    if not is_file_level_node(node):
        line_range = _parse_line_range(node.get("source_location"))

    result: _GitResult | None = None
    strategy = STRATEGY_NONE
    if line_range is not None:
        start, end = line_range
        # `-L` takes the path inside its own argument (no pathspec), so a
        # leading '-' or ':' in the filename cannot be read as a flag.
        result = _run_git([*base, f"-L{start},{end}:{rel_path}"], root)
        strategy = STRATEGY_LINE_RANGE
        if not result.ok:
            result = None  # stale/invalid range — fall through to whole-file

    if result is None:
        # `--` fences the pathspec off from the option list.
        result = _run_git([*base, "--follow", "-p", "--", rel_path], root)
        strategy = STRATEGY_WHOLE_FILE

    if not result.ok:
        bundle.strategy = STRATEGY_NONE
        bundle.error = result.stderr or f"git log failed (exit {result.returncode})"
        return bundle

    commits, truncated = _parse_log(
        result.stdout, max_commits=max_commits, max_diff_bytes=max_diff_bytes
    )
    bundle.commits = commits
    bundle.truncated = truncated or result.capped
    bundle.strategy = strategy if commits else STRATEGY_NONE
    if not commits:
        bundle.error = f"no git history for {rel_path}"
    return bundle


def harvest_with_github(
    node: dict,
    repo_root: str | Path,
    *,
    enricher=None,
    bundle: HistoryBundle | None = None,
    max_commits: int = MAX_COMMITS,
    max_diff_bytes: int = MAX_DIFF_BYTES,
) -> HistoryBundle:
    """:func:`harvest`, plus the GitHub layer PRD M2.1 calls the primary signal.

    The one seam between this module and ``github_enrich`` (T2.3). It is a
    *separate function*, not a flag on :func:`harvest`, for a reason worth
    stating: ``harvest`` is documented as offline and deterministic, several
    callers rely on that (``enrich_graph`` runs it thousands of times in
    ``--no-llm`` mode), and a keyword argument that can silently make it hit the
    network would put a network call one typo away from the default pipeline.
    The import is inside the function body for the same reason — importing
    ``sprawl.excavate`` still cannot pull in an HTTP client.

    *enricher* is a ``github_enrich.GitHubEnricher``. Passing one is the normal
    case: it carries the run-wide request budget, cache and memo tables, so
    constructing a fresh one per node would defeat all three. Omit it and one
    is built from *repo_root*'s git remote, which is convenient for a one-off
    and wasteful in a loop.

    Degrades, never fails: no GitHub remote, no credentials, or a network error
    leaves a perfectly good git-only bundle with ``bundle.github.error`` set (or
    ``bundle.github`` left ``None`` when there is no repo to ask about at all).
    """
    if bundle is None:
        bundle = harvest(node, repo_root, max_commits=max_commits, max_diff_bytes=max_diff_bytes)
    if not bundle.commits:
        return bundle

    try:
        from sprawl import github_enrich as gh
    except ImportError:  # pragma: no cover - defensive
        return bundle

    if enricher is None:
        repo = gh.resolve_github_repo(repo_root)
        if repo is None:
            bundle.github = gh.GitHubBundle(error="no GitHub remote for this repository")
            return bundle
        try:
            enricher = gh.GitHubEnricher(repo, root=repo_root)
        except (gh.GitHubUnavailable, ValueError) as exc:
            bundle.github = gh.GitHubBundle(repo=repo.full_name, error=str(exc))
            return bundle

    bundle.github = enricher.enrich(bundle)
    return bundle


# ─────────────────────────────────────────────────────────────────────────────
# Deterministic pre-pass (PRD M2.2 "Deterministic pre-pass (no LLM)", task T2.5)
#
# Everything below consumes a HistoryBundle (or the file it points at) and
# produces the three node attributes `--no-llm` mode ships. No LLM, no network.
# ─────────────────────────────────────────────────────────────────────────────


# ── churn ────────────────────────────────────────────────────────────────────

#: Half-life of one commit's contribution to churn, in days. **90 days = one
#: quarter**, picked because that is the natural unit of "currently being worked
#: on" in a codebase: a file touched this quarter is live, one untouched for a
#: year has settled, one untouched for three years is frozen. The resulting
#: weights, which are the actual justification:
#:
#:   ====== ======  ==================================================
#:   age    weight  reading
#:   ====== ======  ==================================================
#:   today  1.00    full credit
#:   7 d    0.95    "last week" is indistinguishable from "today"
#:   30 d   0.79    last month still counts for most of a commit
#:   90 d   0.50    one quarter = half credit, by definition
#:   1 y    0.061   a year-old commit is worth 1/16 of a fresh one
#:   3 y    0.0002  effectively zero — the PRD's explicit requirement
#:   ====== ======  ==================================================
#:
#: Shorter half-lives (30 d) make the score twitchy — a quiet fortnight halves a
#: file's heat — and longer ones (1 y) stop separating "actively churning" from
#: "was rewritten once, ages ago", which is the distinction the heat overlay
#: exists to draw.
CHURN_HALF_LIFE_DAYS = 90.0

#: Decayed-commit total that maps to a churn score of exactly 0.5, via the
#: saturating transform ``raw / (raw + CHURN_SATURATION)``. 10 is calibrated
#: against this repository's own 661 tracked text files: it puts the median file
#: at 0.14, the p90 at 0.51 and the busiest file (CHANGELOG.md, 200 commits) at
#: 0.94 — a spread that uses the whole range without pinning most of the graph
#: at either end. A saturating map (rather than dividing by the graph's max) is
#: what makes the score comparable *between* repos and stable when one outlier
#: file is added or removed; the heat overlay re-normalises per graph anyway, so
#: this only has to be monotone and well-spread, which it is.
CHURN_SATURATION = 10.0

#: `git log %aI` is strict ISO-8601 with a numeric offset; `%ai` (a shape a
#: hand-built HistoryBundle might carry) is space-separated. Both are accepted.
_GIT_ISO_DATE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.\d+)?\s*"
    r"(Z|[+-]\d{2}:?\d{2})?$"
)


def _parse_commit_date(value: object) -> datetime | None:
    """A commit ``date`` string → an aware UTC datetime, or ``None``.

    Timezone handling is load-bearing: `git log %aI` stamps each commit in its
    *author's* local offset, so a commit written at 09:00 in +05:30 and one
    written at 09:00 in -08:00 are 13.5 hours apart. Dropping the offset (or
    comparing an aware "now" against a naive parse) would silently skew every
    age by up to a day, which at a 90-day half-life is a ~0.8% error per commit
    — small, but wrong for free. Offsets are therefore parsed and normalised to
    UTC. A date with no offset at all is *assumed* UTC rather than rejected,
    since the alternative (local time) is machine-dependent and would make the
    score non-reproducible across laptops.
    """
    if isinstance(value, datetime):
        stamped = value
    else:
        if not value:
            return None
        match = _GIT_ISO_DATE_RE.match(str(value).strip())
        if not match:
            return None
        day, clock, offset = match.groups()
        if offset in (None, "Z", "z"):
            offset = "+00:00"
        elif ":" not in offset:
            offset = f"{offset[:3]}:{offset[3:]}"
        try:
            stamped = datetime.fromisoformat(f"{day}T{clock}{offset}")
        except ValueError:
            return None
    if stamped.tzinfo is None:
        return stamped.replace(tzinfo=timezone.utc)
    return stamped.astimezone(timezone.utc)


def churn_decay(age_days: float, half_life_days: float = CHURN_HALF_LIFE_DAYS) -> float:
    """One commit's weight given its age. ``0.5 ** (age / half_life)``, in ``(0, 1]``.

    Future-dated commits (clock skew, a rewritten history, a fabricated date)
    are clamped to full weight rather than allowed to exceed it.
    """
    if not math.isfinite(age_days) or age_days <= 0:
        return 1.0
    half_life = half_life_days if half_life_days and half_life_days > 0 else CHURN_HALF_LIFE_DAYS
    return 2.0 ** (-age_days / half_life)


def raw_churn(
    bundle: HistoryBundle,
    *,
    now: datetime | None = None,
    half_life_days: float = CHURN_HALF_LIFE_DAYS,
) -> float:
    """Unbounded decayed commit count — "how many recent commits is this worth?".

    Exposed alongside :func:`churn_score` because the raw number is the one that
    is *interpretable* (2.0 means "two commits ago today, or four from a quarter
    ago"), while the squashed score is the one that is *comparable*. A bundle
    with unparseable dates contributes nothing rather than raising.
    """
    total = 0.0
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    for commit in bundle.commits if bundle else ():
        stamped = _parse_commit_date(getattr(commit, "date", None))
        if stamped is None:
            continue
        age_days = (reference - stamped).total_seconds() / 86400.0
        total += churn_decay(age_days, half_life_days)
    return total


def churn_score(
    bundle: HistoryBundle,
    *,
    now: datetime | None = None,
    half_life_days: float = CHURN_HALF_LIFE_DAYS,
    saturation: float = CHURN_SATURATION,
) -> float:
    """Commit frequency x recency decay, squashed to ``[0, 1)``.

    ``raw / (raw + saturation)`` where ``raw`` is :func:`raw_churn`. Two
    properties this shape buys, both of which a bare sum or a max-normalisation
    would lose:

    * **Monotone and unbounded-input-safe.** More commits always score higher,
      but a 2000-commit file cannot swamp the scale — it approaches 1 instead of
      redefining what "hot" means for every other node in the graph.
    * **Comparable across graphs.** 0.5 means the same thing (~10 commits'
      worth of recent activity) in every repo, so a `sprawl biography` (M5)
      can say "this file is hot" without a per-repo baseline. The M1 heat
      overlay still min-max normalises per graph on top of this, which is why
      the exact constant only has to spread the data well, not be canonical.

    Returns 0.0 for an empty/errored bundle — "no history known", which reads as
    cold, and is the same value a genuinely untouched file would get.
    """
    raw = raw_churn(bundle, now=now, half_life_days=half_life_days)
    if raw <= 0:
        return 0.0
    ceiling = saturation if saturation and saturation > 0 else CHURN_SATURATION
    return raw / (raw + ceiling)


# ── scars ────────────────────────────────────────────────────────────────────

#: Conventional-commit types that mark the whole commit as corrective, whatever
#: else the subject says: ``fix(scope)!: ...``, ``hotfix: ...``, ``revert: ...``.
SCAR_COMMIT_TYPES = frozenset({"fix", "fixes", "bugfix", "hotfix", "revert"})

#: Conventional-commit types that *veto* an otherwise-matching keyword. These
#: subjects talk about fixes without being one — "docs(changelog): note the
#: #1617/#1607 fixes", "release: v0.5.0 - clone, merge-graphs, ..., bug fixes".
#: Calibrated, not guessed: on this repo's 1359 commits the veto removes exactly
#: 27 subjects and every one of them is a changelog/README/release-notes entry
#: *describing* someone else's fix. It deliberately does not include ``test`` or
#: ``perf`` — "test(build): add regression tests for corrupt graph.json" is
#: genuine scar evidence, and it lands on the test file, which is the file it
#: is evidence about.
SCAR_VETO_TYPES = frozenset({"docs", "doc", "changelog", "readme", "chore", "style", "ci", "release"})

#: Corrective vocabulary, matched **whole-word, case-insensitively** anywhere in
#: the subject. The word boundaries are what make this safe without a hand-built
#: exclusion list: ``\bfix\b`` does not fire on "prefix"/"suffix"/"fixture", and
#: ``\bbug\b`` does not fire on "debug"/"debugger" — the two classic false-
#: positive families for this kind of classifier. Sampled against this repo's
#: real history before being frozen (see the module tests).
#:
#: One entry is not a bare word: ``fixed(?!-)``. "Fixed the crash" is a scar;
#: "use a fixed-width column layout" / "a fixed-size buffer" is the adjective,
#: and the hyphen is what tells them apart. It is the only fix-family word that
#: has a common adjectival sense, so it is the only one that needs the guard.
_SCAR_KEYWORDS = (
    "fix", "fixes", r"fixed(?!-)", "fixing", "fixup", "fixups",
    "bugfix", "bugfixes", "hotfix", "hotfixes",
    "bug", "bugs", "buggy",
    "revert", "reverts", "reverted", "reverting", "rollback",
    "regression", "regressions",
    "crash", "crashes", "crashing",
    "broke", "broken", "breakage",
    "workaround", "workarounds",
    "harden", "hardens", "hardened", "hardening",
)
_SCAR_KEYWORD_RE = re.compile(r"\b(?:" + "|".join(_SCAR_KEYWORDS) + r")\b", re.IGNORECASE)

#: ``type(scope)!:`` prefix. Scopes are non-greedy and optional.
_CONVENTIONAL_TYPE_RE = re.compile(r"^\s*([A-Za-z]+)\s*(?:\([^)]*\))?\s*!?\s*:", re.ASCII)

#: git's own revert subject, ``Revert "the original subject"``.
_GIT_REVERT_SUBJECT_RE = re.compile(r'^\s*revert\s+"', re.IGNORECASE)

#: git's own revert *body*, appended by ``git revert``. Zero false-positive risk
#: (nothing else writes this sentence) and it catches a revert whose subject was
#: hand-edited into something unrecognisable, which the subject rules cannot.
_GIT_REVERT_BODY_RE = re.compile(r"^\s*This reverts commit [0-9a-f]{7,40}", re.IGNORECASE | re.MULTILINE)


def is_scar_commit(message: object) -> bool:
    """Whether a commit message reads as a fix / revert / hotfix.

    **Subject line only**, with one deliberate exception (git's ``This reverts
    commit <sha>`` body marker). Bodies are excluded on purpose and the reason
    is measurable in this repository: its commit bodies routinely *narrate* the
    bugs a feature commit ran into — the T1.11 body alone describes a bug found,
    diagnosed and fixed under a ``test(viz):`` subject — so body matching would
    classify most of the graph as scarred and destroy the signal. The subject is
    where the convention lives; the body is where the prose lives.

    Four rules, in order:

    1. git's revert subject ``Revert "..."``, or its ``This reverts commit ...``
       body marker.
    2. a conventional-commit type in :data:`SCAR_COMMIT_TYPES`.
    3. otherwise, a whole-word :data:`_SCAR_KEYWORDS` hit in the subject...
    4. ...unless the conventional type is in :data:`SCAR_VETO_TYPES`.

    Calibration against this repo's 1359 real commits: 634 classified (46.7%).
    Rule 2 alone accounts for 413 of them; rule 3 adds 221 more, which is the
    pre-conventional-commits half of the history ("fix #862 #861 #857: ...",
    "Fix 6 bugs: ID collisions, ...") that a prefix-only classifier would miss
    entirely. Spot-checking a seeded random sample of 60 subjects found no
    misclassification a human reviewer would overturn; the residual misses are
    fixes phrased without any corrective word at all ("Stop fuzzy dedup
    over-merging numbered siblings"), which no keyword classifier can reach —
    that gap is precisely what the T2.6 LLM distiller is for.
    """
    if not message:
        return False
    text = str(message)
    subject = text.split("\n", 1)[0].strip()
    if _GIT_REVERT_SUBJECT_RE.match(subject) or _GIT_REVERT_BODY_RE.search(text):
        return True
    type_match = _CONVENTIONAL_TYPE_RE.match(subject)
    commit_type = type_match.group(1).lower() if type_match else None
    if commit_type in SCAR_COMMIT_TYPES:
        return True
    if not _SCAR_KEYWORD_RE.search(subject):
        return False
    return commit_type not in SCAR_VETO_TYPES


def scar_count(bundle: HistoryBundle) -> int:
    """How many of the bundle's commits read as fixes/reverts/hotfixes.

    A count, not a rate: the M5 biography's "most scarred files" section and the
    M1 heat overlay both want "how many times has this hurt", and dividing by
    total commits would rank a 2-commit file with 1 fix above a 200-commit file
    with 80. Note the count is bounded by ``MAX_COMMITS`` for the same reason
    ``harvest`` is — a file with 5000 commits is already maximally scarred.
    """
    return sum(1 for commit in (bundle.commits if bundle else ()) if is_scar_commit(commit.message))


# ── deterministic summary ────────────────────────────────────────────────────

#: Node summaries are single-line and land in HTML/JSON, so they are bounded
#: well below `security.sanitize_label`'s 256-char cap.
MAX_SUMMARY_CHARS = 240

#: Refuse to read a file larger than this for summarisation. A minified bundle
#: or a vendored blob has no summary worth the parse (the WebGL exporter's own
#: vendored Sigma bundle is 262 KB of one line).
MAX_SUMMARY_SOURCE_BYTES = 512 * 1024

#: How many names a structural summary lists before saying "and N more".
_SUMMARY_MAX_NAMES = 6

_PYTHON_SUFFIXES = {".py", ".pyi", ".pyw"}
_MARKDOWN_SUFFIXES = {".md", ".markdown", ".mdx"}
_JS_FAMILY_SUFFIXES = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}

#: Leading line-comment markers, covering the //, #, --, ; and % families. The
#: block form (/* ... */, """ ... """) is handled separately.
_LINE_COMMENT_RE = re.compile(r"^\s*(?://+|#+|--+|;+|%+|'{1,2})\s?")
_BLOCK_COMMENT_RE = re.compile(r"^\s*/\*+(.*?)\*/", re.DOTALL)
#: `export [default] [async] [abstract] <kind> <Name>` — the JS/TS family's
#: public surface, which is the closest thing those files have to a docstring.
_EXPORT_RE = re.compile(
    r"^[ \t]*export[ \t]+(?:default[ \t]+)?(?:declare[ \t]+)?(?:abstract[ \t]+)?"
    r"(?:async[ \t]+)?(?:function\*?|class|const|let|var|interface|type|enum)[ \t]+"
    r"([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)
_WHITESPACE_RE = re.compile(r"\s+")


def _tidy_summary(text: str) -> str:
    """Collapse to one whitespace-normalised, control-char-free, capped line."""
    collapsed = _WHITESPACE_RE.sub(" ", str(text)).strip()
    if len(collapsed) > MAX_SUMMARY_CHARS:
        collapsed = collapsed[: MAX_SUMMARY_CHARS - 1].rstrip() + "…"
    return sanitize_label(collapsed)


def _first_paragraph(text: str) -> str:
    """The docstring's opening paragraph — its summary, by every style guide."""
    paragraph: list[str] = []
    for line in str(text).strip().splitlines():
        if not line.strip():
            if paragraph:
                break
            continue
        paragraph.append(line.strip())
    return " ".join(paragraph)


def _structural_python_summary(tree: ast.Module) -> str:
    """"No docstring" fallback: what the module actually defines.

    Public (non-underscore) top-level names only, and ``__all__`` wins when the
    module declares one — that is the author's own statement of what the file is
    for, which beats anything derived.
    """
    classes = [n.name for n in tree.body if isinstance(n, ast.ClassDef)]
    functions = [
        n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    exported: list[str] = []
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if not any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
            continue
        value = node.value
        if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
            exported = [
                e.value for e in value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)
            ]

    def phrase(names: list[str], singular: str) -> str:
        """``"3 classes (A, B, C)"`` — counting exactly the names it lists.

        Private (``_``-prefixed) names are dropped first, because "what does
        this module offer" is a question about its public surface; a module that
        is *entirely* private keeps its names rather than reporting nothing.
        The count and the listing are derived from the same filtered list on
        purpose: reporting "32 functions (a, b, c and 8 more)" — a total from
        one list and an overflow from another — is a arithmetic lie a reader
        will notice.
        """
        public = [n for n in names if not n.startswith("_")] or names
        head = ", ".join(public[:_SUMMARY_MAX_NAMES])
        extra = len(public) - _SUMMARY_MAX_NAMES
        listing = f"{head} and {extra} more" if extra > 0 else head
        noun = singular if len(public) == 1 else (singular + "es" if singular.endswith("s") else singular + "s")
        return f"{len(public)} {noun} ({listing})"

    if exported:
        return f"No module docstring; exports {phrase(exported, 'name')}."
    parts = []
    if classes:
        parts.append(phrase(classes, "class"))
    if functions:
        parts.append(phrase(functions, "function"))
    if not parts:
        return "No module docstring and no top-level definitions."
    return "No module docstring; defines " + " and ".join(parts) + "."


#: A markdown line that carries no prose: raw HTML (`<p align="center">`, the
#: `<a href>`-only language-picker row a big README opens with), an image/badge,
#: a horizontal rule, a table row, or a front-matter fence. Skipping these is
#: what separates "sprawl maps your project into a knowledge graph you can
#: query" from a paragraph of `<img src="…shields.io…">` — measured on this
#: repo's own README, whose first 29 lines are entirely badges and logos.
_MD_NOISE_RE = re.compile(
    r"""^(?:
          <[a-zA-Z/!]           # a raw-HTML line
        | !\[ | \[!\[           # an image / a linked badge
        | (?:-{3,}|\*{3,}|_{3,})\s*$   # a horizontal rule / front-matter fence
        | \|                    # a table row
        )""",
    re.VERBOSE,
)
#: An inline HTML tag anywhere in the line. Used only to reject lines that are
#: markup dressed as prose (the flag-emoji language row inside a `<details>`),
#: which block-level tracking misses because a blank line ends the HTML block
#: before those lines are reached.
_MD_INLINE_HTML_RE = re.compile(r"<[a-zA-Z/][^>]*>")


def _markdown_summary(text: str) -> str:
    """First heading and/or first prose paragraph of a markdown document.

    Whichever comes first wins: `docs/plan/*.md` leads with its `# Title`, while
    a badge-heavy README's first `#` is often something like "See it in action"
    buried past the real one-line pitch, so a heading-only rule would quote the
    wrong thing. Noise lines (:data:`_MD_NOISE_RE`) are skipped, not treated as
    the end of the document.
    """
    heading = ""
    body: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            if body:
                break
            continue
        if stripped.startswith("#"):
            if body or heading:
                break
            heading = stripped.lstrip("#").strip()
            continue
        if _MD_NOISE_RE.match(stripped) or _MD_INLINE_HTML_RE.search(stripped):
            continue
        body.append(stripped)
    prose = " ".join(body)
    if heading and prose:
        return f"{heading.rstrip('.')}. {prose}"
    return heading or prose


def _leading_comment_summary(text: str) -> str:
    """The file's header comment block, in whatever comment syntax it uses.

    Deliberately only the block that *starts* the file (a shebang, BOM or blank
    lines may precede it): a comment further down describes one function, not
    the module, and quoting it as a file summary would be actively misleading.
    """
    block = _BLOCK_COMMENT_RE.match(text.lstrip("﻿"))
    if block:
        body = re.sub(r"^\s*\*+ ?", "", block.group(1), flags=re.MULTILINE)
        return _first_paragraph(body)
    lines: list[str] = []
    for line in text.lstrip("﻿").splitlines():
        if not lines and (not line.strip() or line.startswith("#!") or line.startswith("<?")):
            continue
        if _LINE_COMMENT_RE.match(line):
            stripped = _LINE_COMMENT_RE.sub("", line).strip()
            if not stripped and lines:
                break
            if stripped:
                lines.append(stripped)
            continue
        break
    return " ".join(lines)


def _read_source(path: Path) -> str | None:
    """Read a file for summarisation, or ``None`` if it is unreadable/too big."""
    try:
        if not path.is_file() or path.stat().st_size > MAX_SUMMARY_SOURCE_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None


def summarize_source(source_file: object, repo_root: str | Path) -> str | None:
    """A deterministic, LLM-free one-line summary of *source_file*.

    This is a **floor, not a ceiling** — the LLM distiller (T2.6) replaces it
    with something better when it runs. Its job is to make `--no-llm` mode and
    an unexcavated-but-built graph say *something* true about every file, using
    only what the file states about itself:

    * **Python** — the module docstring's first paragraph via :mod:`ast`. With
      no docstring, the module's own ``__all__`` if it declares one, else a
      structural count of its public classes and functions. (``ast`` rather than
      a regex because a regex cannot tell a module docstring from the first
      string literal inside the first function, and getting that wrong quotes a
      random inner docstring as the file's purpose.) A file that does not parse
      falls through to the comment-block reader, so Python 2 sources and
      templated ``.py`` files still summarise.
    * **Markdown** — the first heading, plus the paragraph under it.
    * **JS/TS family** — the header comment if there is one, else the exported
      surface (``export function foo`` / ``export class Bar`` / ...), which is
      the closest thing those files have to a self-description. This matters
      because the real-scale fixture this project is developed against is
      entirely TypeScript.
    * **Anything else** — the header comment block, in any of the ``//``,
      ``#``, ``--``, ``;``, ``%`` or ``/* */`` syntaxes.

    Returns ``None`` when the file says nothing about itself, is unreadable,
    resolves outside *repo_root*, or is gone from the working tree. ``None``
    means the ``summary`` attribute is simply not written — an invented summary
    ("412 lines of TypeScript") is worse than no summary at all.

    Never raises.
    """
    root = Path(repo_root)
    rel = _repo_relative_path(root, source_file)
    if rel is None:
        return None
    text = _read_source(root / rel)
    if text is None:
        return None

    suffix = Path(rel).suffix.lower()
    summary = ""

    if suffix in _PYTHON_SUFFIXES:
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            tree = None
        if tree is not None:
            docstring = ast.get_docstring(tree)
            summary = _first_paragraph(docstring) if docstring else _structural_python_summary(tree)
    elif suffix in _MARKDOWN_SUFFIXES:
        summary = _markdown_summary(text)

    if not summary:
        summary = _leading_comment_summary(text)

    if not summary and suffix in _JS_FAMILY_SUFFIXES:
        names: list[str] = []
        for match in _EXPORT_RE.finditer(text):
            if match.group(1) not in names:
                names.append(match.group(1))
        if names:
            head = ", ".join(names[:_SUMMARY_MAX_NAMES])
            extra = len(names) - _SUMMARY_MAX_NAMES
            summary = f"No header comment; exports {head}" + (
                f" and {extra} more." if extra > 0 else "."
            )

    tidied = _tidy_summary(summary) if summary else ""
    return tidied or None


# ── graph.json wiring (additive, mirrors layout.sanitize_position_fields) ─────

#: The three node attributes this module writes. Every one is **optional**: a
#: graph that has never been excavated carries none of them and serialises
#: exactly as it did before T2.5 — not even null placeholders (PRD's
#: additive-only graph.json rule).
ENRICHMENT_FIELDS = ("churn_score", "scar_count", "summary")

#: Provenance value the PRD M2.2 schema assigns to this path. Not written as a
#: node attribute here — `generated_by` arrives with the rest of the IntentRecord
#: in T2.6/T2.8 — but named so the distiller and this module agree on the string.
GENERATED_BY_DETERMINISTIC = "excavation-deterministic"


def sanitize_enrichment_fields(node: dict) -> None:
    """Normalise a serialized node's enrichment attrs in place (used by ``to_json``).

    The ``x``/``y`` contract from :func:`layout.sanitize_position_fields`, with
    one difference: the three fields are **independent**, not a package. A node
    can legitimately have a ``summary`` from a build that never touched git, or
    churn/scar from history for a file that was since deleted (nothing left to
    summarise), so a missing sibling is not a reason to drop a valid field.

    Coerces numpy scalars to plain floats/ints, clamps ``churn_score`` into
    ``[0, 1]``, and drops anything non-finite or nonsensical rather than letting
    ``json.dump`` emit bare ``NaN``/``Infinity`` (which no browser parses).
    """
    if not any(f in node for f in ENRICHMENT_FIELDS):
        return

    if "churn_score" in node:
        value = node["churn_score"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            node.pop("churn_score", None)
        else:
            number = float(value)
            if not math.isfinite(number):
                node.pop("churn_score", None)
            else:
                node["churn_score"] = min(1.0, max(0.0, number))

    if "scar_count" in node:
        value = node["scar_count"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            node.pop("scar_count", None)
        elif isinstance(value, float) and not math.isfinite(value):
            node.pop("scar_count", None)
        else:
            node["scar_count"] = max(0, int(value))

    if "summary" in node:
        text = _tidy_summary(node["summary"]) if node["summary"] is not None else ""
        if text:
            node["summary"] = text
        else:
            node.pop("summary", None)


# ── entry points ─────────────────────────────────────────────────────────────


def enrich_node(
    node: dict,
    repo_root: str | Path,
    *,
    bundle: HistoryBundle | None = None,
    now: datetime | None = None,
) -> dict:
    """Deterministic enrichment attrs for one node: ``{field: value}``.

    Returns only the fields it could actually derive, so the caller can
    ``node.update(...)`` without ever writing a placeholder. Pass *bundle* to
    reuse a harvest you already have (T2.3/T2.6 will); omit it and one is taken.

    ``churn_score``/``scar_count`` are written **only when git returned at least
    one commit**. A file with no history — brand new, untracked, or outside the
    repo — gets neither, rather than a 0.0/0 that would render as a genuinely
    cold node in the heat overlay and be indistinguishable from a real reading.
    ``summary`` is independent of git entirely: it works on a file that has
    never been committed.

    Never raises.
    """
    node = node if isinstance(node, dict) else {}
    if bundle is None:
        bundle = harvest(node, repo_root)
    enrichment: dict = {}
    if bundle.commits:
        enrichment["churn_score"] = churn_score(bundle, now=now)
        enrichment["scar_count"] = scar_count(bundle)
    summary = summarize_source(node.get("source_file"), repo_root)
    if summary:
        enrichment["summary"] = summary
    return enrichment


@dataclass
class EnrichmentStats:
    """What one :func:`enrich_graph` pass did. Returned, not printed."""

    considered: int = 0
    enriched: int = 0
    skipped: int = 0
    no_history: int = 0
    #: Nodes that fell outside the (churn/scar-limited) candidate set above but
    #: still picked up a ``summary`` from the unlimited backfill pass — see the
    #: AGENT NOTE on that pass in :func:`enrich_graph`. Not folded into
    #: ``enriched``/``considered``: those two describe the limited pass only,
    #: which is what `--limit`'s reproducibility contract (T2.10) is about.
    summary_only: int = 0

    def to_dict(self) -> dict:
        return {
            "considered": self.considered,
            "enriched": self.enriched,
            "skipped": self.skipped,
            "no_history": self.no_history,
            "summary_only": self.summary_only,
        }


#: Paths a ``--limit`` budget must never be spent on: vendored trees, minified
#: bundles, lockfiles. See :func:`rank_candidates`.
_UNINTERESTING_DIR_RE = re.compile(
    r"(^|/)(vendor|vendored|third_party|thirdparty|node_modules|dist|build|"
    r"site-packages|\.venv|venv|external|externals|sprawl-out|\.git)(/|$)",
    re.IGNORECASE,
)
_UNINTERESTING_FILE_RE = re.compile(
    r"(\.min\.(js|css)|\.bundle\.js|[-.]lock(\.json|\.yaml|\.yml|\.toml)?$|"
    r"^(package-lock\.json|yarn\.lock|uv\.lock|poetry\.lock|Cargo\.lock|"
    r"pnpm-lock\.yaml|composer\.lock|go\.sum)$)",
    re.IGNORECASE,
)

#: Bookkeeping files whose git history is a release log rather than a story.
#: These rank *very* high on raw history depth — a CHANGELOG is touched by
#: every release and `pyproject.toml` by every dependency bump — which is
#: exactly why they have to be named: on this repo they took the top two slots
#: of a depth-ranked run and neither has any intent to recover.
_BOOKKEEPING_FILES = frozenset({
    "changelog.md", "changelog.rst", "changelog", "changes.md", "history.md",
    "pyproject.toml", "setup.py", "setup.cfg", "package.json", "manifest.in",
    "requirements.txt", "cargo.toml", "go.mod", "gemfile", "podfile",
    ".gitignore", ".gitattributes", ".dockerignore", ".editorconfig",
    "codeowners", ".mailmap", "authors", "contributors",
})


def is_uninteresting_path(source_file: object) -> bool:
    """Whether *source_file* is vendored, generated, a lockfile or bookkeeping."""
    path = str(source_file or "").replace("\\", "/")
    if not path:
        return True
    base = path.rsplit("/", 1)[-1]
    return bool(
        _UNINTERESTING_DIR_RE.search(path)
        or _UNINTERESTING_FILE_RE.search(path)
        or _UNINTERESTING_FILE_RE.search(base)
        or base.lower() in _BOOKKEEPING_FILES
    )


def path_touch_counts(repo_root: str | Path) -> dict[str, int]:
    """``{repo-relative path: commits that touched it}``, from one ``git log``.

    ``--name-only`` with an empty format prints nothing but pathnames, so this
    is one cheap process for the whole repo rather than one ``git log`` per
    file. Merges are excluded: a merge touches every path of the branch it
    lands and would flatten the ranking this feeds.

    Returns ``{}`` for a non-repo or any git failure — callers must treat an
    empty result as "no ranking signal", not as "every file has zero history".
    """
    result = _run_git(
        ["log", "--no-merges", "--format=", "--name-only"],
        Path(repo_root),
        max_bytes=64 * 1024 * 1024,
        timeout=180,
    )
    if not result.ok or not result.stdout:
        return {}
    counts: dict[str, int] = {}
    for line in result.stdout.splitlines():
        path = line.strip()
        if path:
            counts[path] = counts.get(path, 0) + 1
    return counts


def rank_candidates(
    nodes: list,
    repo_root: str | Path,
    *,
    limit: int | None = None,
    file_level_only: bool = True,
) -> list[dict]:
    """Order excavation candidates so a ``--limit`` budget buys real content.

    Graph order — what a plain ``--limit N`` takes — is measurably bad, and
    T2.10 measured exactly how on this repo: ``sprawl excavate . --limit 60``
    spent **~13 of its 60 slots** on one vendored, minified
    ``graphology.umd.min.js`` and never reached ``webgl_html.py``, while the
    graph's **two file-level nodes per ``source_file``** meant many of the
    remaining slots re-distilled a file the run had already paid for.

    Three corrections, in order:

    1. **De-duplicate by ``source_file``.** One node per file, keeping the one
       with the most existing signal (then the shortest id, which is the hub
       rather than its ``_rationale_N`` twin) so the choice is stable run to run.
    2. **Drop vendored / minified / lockfile / bookkeeping paths** —
       :func:`is_uninteresting_path`. Nothing an LLM says about a minified
       bundle is worth a slot, and a CHANGELOG's history is a release log.
    3. **Rank by history depth × structural mass**, specifically
       ``commits * sqrt(nodes the graph holds for that file)``.

    That third term is not decoration, and getting there took two wrong
    answers worth recording:

    * **Depth alone** puts whatever a repo mass-edits at the top. On fastapi a
      depth-ranked ``--limit 40`` spent **35 of 40 slots inside ``tests/``**
      (its tutorial tests are touched by every release) and never reached
      ``routing.py``. On this repo it opened with ``CHANGELOG.md`` and
      ``pyproject.toml``.
    * **Interleaving across top-level directories** fixed the symptom and broke
      the ordering: it gives a 3-file directory the same early slot as a
      300-file one, so ``.github/FUNDING.yml`` landed in the top five, and on
      fastapi it *still* buried the library under ``docs_src/`` because that
      directory holds hundreds of ten-line tutorial snippets.

    The node count per ``source_file`` is already in the graph — it is how many
    symbols the extractor found in the file — so it costs nothing to read and
    it is exactly the missing signal: a ten-line tutorial snippet touched by
    every release is high-depth and near-zero mass, while ``fastapi/routing.py``
    (185 commits, 162 nodes) is both. ``sqrt`` damps the mass term so a large
    file cannot win on size alone. Measured on fastapi this promotes
    ``routing.py``, ``dependencies/utils.py``, ``applications.py``,
    ``openapi/utils.py``, ``security/oauth2.py`` and ``encoders.py`` into the
    top ten; on this repo, ``extract.py``, ``detect.py``, ``llm.py``,
    ``build.py`` and ``serve.py``.

    Falls back to the de-duplicated, filtered graph order when git gives no
    counts (a non-repo, or a shallow clone), which is still strictly better
    than raw graph order. Never raises.
    """
    root = Path(repo_root)
    all_nodes = list(nodes or [])

    # Structural mass: how many nodes the graph holds per source_file. Counted
    # over *every* node, not just the eligible ones, because the symbols inside
    # a file are exactly what is being measured and they are not themselves
    # file-level candidates.
    mass: dict[str, int] = {}
    for node in all_nodes:
        if isinstance(node, dict) and node.get("source_file"):
            key = str(node["source_file"])
            mass[key] = mass.get(key, 0) + 1

    eligible = [
        n
        for n in all_nodes
        if isinstance(n, dict)
        and n.get("source_file")
        and (not file_level_only or is_file_level_node(n))
        and not is_uninteresting_path(n.get("source_file"))
    ]

    best: dict[str, tuple[tuple, dict]] = {}
    for order, node in enumerate(eligible):
        source = str(node.get("source_file"))
        signal = sum(
            1
            for key in ("summary", "why", "scars", "gotchas", "churn_score", "scar_count")
            if node.get(key)
        )
        rank = (signal, -len(str(node.get("id") or "")), -order)
        current = best.get(source)
        if current is None or rank > current[0]:
            best[source] = (rank, node)

    try:
        counts = path_touch_counts(root)
    except Exception:  # noqa: BLE001 — ranking must never break the pass
        counts = {}

    def sort_key(item: tuple[str, dict]) -> tuple:
        source, _node = item
        depth = counts.get(source.replace("\\", "/"), 0)
        score = depth * math.sqrt(max(1, mass.get(source, 1)))
        # The path is the final tie-break, so an unchanged repo ranks
        # identically on every run (5W D5: no run-to-run churn in output).
        return (-score, -depth, source)

    ordered = [
        node
        for _source, node in sorted(
            ((source, node) for source, (_r, node) in best.items()), key=sort_key
        )
    ]
    if limit is not None and limit >= 0:
        ordered = ordered[:limit]
    return ordered


def enrich_graph(
    graph_data: dict,
    repo_root: str | Path,
    *,
    limit: int | None = None,
    file_level_only: bool = True,
    smart_limit: bool = False,
    now: datetime | None = None,
    progress=None,
) -> EnrichmentStats:
    """Enrich every eligible node of a loaded ``graph.json`` **in place**.

    *graph_data* is the node-link dict as it sits on disk (``{"nodes": [...],
    "links": [...]}``); nodes are mutated directly and the caller decides
    whether to write the file back. This is the seam the ``sprawl excavate``
    CLI (T2.9) wraps: it adds argument parsing, the ``--github``/``--no-llm``
    switches and the file write, and needs no change here to do it.

    *file_level_only* keeps v1 to file-hub nodes (PRD R5 cost control); *limit*
    caps how many nodes are harvested, matching the CLI's planned ``--limit``.
    Nodes are processed in graph order so a ``--limit`` run is reproducible.
    *progress*, if given, is called as ``progress(index, total, node_id)``.

    Never raises for a single bad node. ``no_history`` counts nodes git had
    nothing for; such a node still gets a ``summary`` if its file is readable
    (so it can appear in both ``no_history`` and ``enriched``), and gets nothing
    at all if it is not.
    """
    stats = EnrichmentStats()
    nodes = graph_data.get("nodes") if isinstance(graph_data, dict) else None
    if not isinstance(nodes, list):
        return stats

    if smart_limit:
        # T2.10 follow-up: one node per source_file, no vendored/minified
        # paths, deepest history first. See rank_candidates for the measured
        # reason graph order is the wrong order to spend a --limit on.
        candidates = rank_candidates(
            nodes, repo_root, limit=limit, file_level_only=file_level_only
        )
        stats.skipped = len(nodes) - len(candidates)
    else:
        candidates = [
            n
            for n in nodes
            if isinstance(n, dict)
            and n.get("source_file")
            and (not file_level_only or is_file_level_node(n))
        ]
        stats.skipped = len(nodes) - len(candidates)
        if limit is not None and limit >= 0:
            stats.skipped += max(0, len(candidates) - limit)
            candidates = candidates[:limit]

    # One harvest per distinct source_file, not per node: a file's history is a
    # property of the file, so a symbol-level pass (post-v1) over 20 symbols in
    # one file must not run `git log -p` 20 times. Same reason summaries are
    # memoised — reading and parsing a module once per node would be quadratic
    # on hub-heavy graphs.
    bundles: dict[str, HistoryBundle] = {}
    total = len(candidates)
    for index, node in enumerate(candidates):
        stats.considered += 1
        if progress is not None:
            try:
                progress(index, total, str(node.get("id") or ""))
            except Exception:  # noqa: BLE001 — a reporting callback must never break the pass
                pass
        key = str(node.get("source_file"))
        bundle = bundles.get(key)
        if bundle is None:
            bundle = harvest(node, repo_root)
            bundles[key] = bundle
        enrichment = enrich_node(node, repo_root, bundle=bundle, now=now)
        if not enrichment:
            stats.no_history += 1
            continue
        if not bundle.commits:
            stats.no_history += 1
        node.update(enrichment)
        sanitize_enrichment_fields(node)
        stats.enriched += 1

    # AGENT NOTE (node-summaries RFC gap): `limit`/`smart_limit` above exist to
    # bound the *expensive* per-node work this pass also does — one `git log`
    # subprocess per source_file for churn/scar. `summarize_source` is not that
    # kind of expensive: it is a single file read plus a regex/`ast` pass, with
    # no subprocess and no network call, so gating it behind the same budget
    # denies a cheap, git-independent signal to every node a `--limit` run
    # didn't reach — exactly the gap the RFC's "summary is independent of git
    # entirely" line (see enrich_node's docstring) says should not exist. Any
    # eligible file-level node the candidate pass above skipped purely for
    # budget reasons still gets a summary-only backfill here, unlimited. This
    # only fires when `limit` actually truncated the candidate set — plain
    # `smart_limit` dedup (one node per source_file, chosen for churn/scar
    # purposes) is untouched, and so is a node that already has a summary.
    if limit is not None:
        limited_ids = {id(n) for n in candidates}
        backfill = [
            n
            for n in nodes
            if isinstance(n, dict)
            and n.get("source_file")
            and (not file_level_only or is_file_level_node(n))
            and id(n) not in limited_ids
            and not n.get("summary")
            and not is_uninteresting_path(n.get("source_file"))
        ]
        for node in backfill:
            summary = summarize_source(node.get("source_file"), repo_root)
            if not summary:
                continue
            node["summary"] = summary
            sanitize_enrichment_fields(node)
            stats.summary_only += 1

    return stats
