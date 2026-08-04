"""excavate — deterministic git-history harvester (PRD M2.1).

The join key of the whole excavation pass: a graph node carries ``source_file``
(+ ``source_location``), which is exactly what ``git log`` needs to hand back
the commits that produced those lines. :func:`harvest` walks that join and
returns a :class:`HistoryBundle` — the raw material every later M2 stage
(deterministic churn/scar scoring in T2.5, GitHub enrichment in T2.3, the
opt-in LLM distiller in T2.6) is layered on top of.

**This module is deterministic and offline.** No LLM, no network, no GitHub
API — only ``git`` subprocesses against a local repo. That keeps `--no-llm`
useful on its own and keeps the default pipeline free of LLM calls (PRD global
rule).

**v1 scope is file-level nodes only** (PRD R5, cost control). The AST extractor
emits one file-hub node per source file plus one node per symbol inside it; a
hub is recognised by :func:`is_file_level_node`. Symbol-level excavation is
explicitly out of scope, but the ``git log -L`` line-range path is implemented
and used whenever a node does carry a real range, so a later symbol-level pass
does not need a second code path.

Safety discipline (mirrors ``graphify.security``):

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
"""

from __future__ import annotations

import re
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

from graphify.security import sanitize_label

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

    @property
    def commit_count(self) -> int:
        return len(self.commits)

    def to_dict(self) -> dict:
        return {
            "node_id": self.node_id,
            "source_file": self.source_file,
            "commits": [c.to_dict() for c in self.commits],
            "truncated": self.truncated,
            "strategy": self.strategy,
            "error": self.error,
        }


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
    from graphify.build import _is_file_node_label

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

    *node* is a graphify node dict (``id``, ``label``, ``source_file``,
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
