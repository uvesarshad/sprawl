"""drift — has the code moved out from under its recorded intent? (PRD M4).

M2 mines a file's git history into an intent record (``why``, ``scars``,
``gotchas``, ``deprecated``) and stamps the sha it was mined from onto the node
as ``excavated_at_commit``. That stamp is the anchor this module works from: it
is a claim of the form *"this prose describes the file as of sha X"*, and every
commit after X is a chance for the claim to have quietly stopped being true.
Automating the check is the retention hook (5W D3) — the thing a one-shot
documentation generator structurally cannot do — which only holds if **checking
a file that has not moved is free**. Everything below is arranged around that.

Two stages, deliberately split by cost:

1. **The cheap stage — :func:`analyze`.** Deterministic, offline, no LLM. For
   every node carrying an ``excavated_at_commit`` it asks whether the file has
   changed *materially* since that sha (:data:`MATERIAL_DIFF_LINES`), and tags
   the ones that have with ``drift.status = "stale"``: the code moved, the prose
   did not, nobody has looked. It also validates that every
   ``deprecated.replacement`` still names a node the graph actually has
   (``drift.status = "replacement-missing"``), reusing ``reflect.py``'s
   dead-node-dropping rule — ids *and* labels, since a replacement is written
   by a language model in whichever vocabulary the history used.
2. **The expensive stage — :func:`refresh`.** Opt-in, needs a distiller backend,
   reached from ``graphify drift --fix``. It re-runs M2's harvest → enrich →
   distill pipeline *on the flagged nodes only* and asks whether the fresh
   record **engages with the change** — cites a commit newer than the anchor, or
   names an identifier the change introduced. If it does, the intent is
   refreshed in place and the flag is dropped: the record caught up. If it does
   not, the re-excavation looked at a materially changed file and came back with
   the story it already had, so the node is tagged ``drift.status = "possible"``
   — the prose is describing a file that has moved on without it, and no amount
   of re-running the pipeline will fix that; a human has to.

   The obvious implementation of stage 2 — compare the new ``why``/``gotchas``
   text against the old — was built first and **measured against a real backend
   on a real repository, where it did not work**: re-distilling a file with *no
   code change at all* reproduces only ~26% of its own content words, below what
   a genuinely changed file scores. See
   :data:`INTENT_SIMILARITY_DIAGNOSTIC_ONLY` and
   :func:`record_engages_with_change`.

**Why the cheap stage is actually cheap.** The signature of a node is
``(content-hash, history-hash)``:

* *content hash* — ``cache.file_hash``, which has a ``(size, mtime_ns)``
  fastpath, so an untouched file costs one ``stat``.
* *history hash* — the newest commit sha that touched that path, read out of
  **one** repo-wide ``git log --name-only`` walk rather than one ``git log``
  per file. That walk is itself cached against the repo's ``HEAD``, so a rebuild
  where ``HEAD`` has not moved runs **zero** git subprocesses beyond a single
  ``rev-parse``.

A node whose signature matches its cached entry reuses the stored verdict and
never reaches ``git diff`` — which is the only per-node subprocess in the whole
deterministic stage, and the thing the cache exists to avoid. Content and
history are both needed: an amend or a rebase moves history without moving
content, and an uncommitted edit moves content without moving history.

**Additive, like every other optional node field.** The one attribute written
here is ``drift``; :func:`sanitize_drift_field` mirrors
``layout.sanitize_position_fields`` / ``excavate.sanitize_enrichment_fields`` /
``distill.sanitize_intent_fields``, and a graph on which drift analysis has
never run carries no ``drift`` key at all — not a null, not an empty object —
so it serialises byte-for-byte as it did before this module existed.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from graphify.excavate import (
    _repo_relative_path,
    _run_git,
    is_file_level_node,
)
from graphify.security import sanitize_label

# ── the node attribute ───────────────────────────────────────────────────────

#: The single (optional, additive) node attribute this module owns.
DRIFT_FIELD = "drift"

#: Code changed materially AND a re-distill produced essentially the same
#: ``why``/``gotchas`` — the recorded intent is now describing a file that has
#: moved on without it. The PRD's headline case; only :func:`refresh` can
#: produce it, because only a re-distill can establish it.
STATUS_POSSIBLE = "possible"
#: Code changed materially since ``excavated_at_commit`` and nothing has
#: re-checked the intent yet. The deterministic stage's verdict — a queue entry
#: for ``graphify drift --fix``, not a claim that the prose is wrong.
STATUS_STALE = "stale"
#: ``deprecated.replacement`` names something the graph no longer contains.
STATUS_REPLACEMENT_MISSING = "replacement-missing"

VALID_DRIFT_STATUS = frozenset(
    {STATUS_POSSIBLE, STATUS_STALE, STATUS_REPLACEMENT_MISSING}
)

#: Severity order, used when a node qualifies for more than one status. A
#: confirmed-stale narrative outranks an unchecked one, which outranks a broken
#: replacement pointer; the lower-ranked findings survive as flags on the record
#: (``replacement_missing``) rather than being lost.
_STATUS_RANK = {
    STATUS_REPLACEMENT_MISSING: 1,
    STATUS_STALE: 2,
    STATUS_POSSIBLE: 3,
}

#: Bounded like every other stored string in this schema, and under
#: ``security.sanitize_label``'s 256-char ceiling.
MAX_REASON_CHARS = 240

_HEX_RE = re.compile(r"^[0-9a-f]{7,40}$")


# ── "materially changed" ─────────────────────────────────────────────────────

#: Changed lines (added + deleted) since ``excavated_at_commit``, measured
#: **whitespace- and blank-line-insensitively** (``git diff -w
#: --ignore-blank-lines --numstat``), at or above which a file counts as having
#: materially changed.
#:
#: **5, and the number is measured rather than guessed.** Across this
#: repository's own history — 5,540 real per-file changes over 1,500 non-merge
#: commits, whitespace already discounted — the low end of the distribution is
#: not a smooth tail but a spike:
#:
#:   ============ ======  =========================================
#:   changed lines  count  what lives there
#:   ============ ======  =========================================
#:   0                 4  whitespace/blank-line only (``-w`` zeroes it)
#:   1               201  one line purely added or purely deleted
#:   2             1,070  **one line's content replaced** — the mode
#:   3               161
#:   4               345
#:   5+            3,759
#:   ============ ======  =========================================
#:
#: That 2-line spike is 19% of every file-change in the repo and is where
#: version bumps, renamed identifiers, string tweaks and single-import edits
#: live. Percentiles: p25 = 3, p30 = 4, median = 12. Split by conventional
#: type, the median ``docs``/``chore``/``style``/``ci``/``release`` change is
#: **2** lines and the median of everything else is **14** — so the cut has to
#: land above the 2-line mass and well below 14.
#:
#: 5 does that. It is deliberately not 1 or 2: the expensive stage's whole
#: signal is "the code changed materially *and* the prose still says the same
#: thing", and if "materially" admits a renamed variable then a correctly
#: unchanged ``why`` gets reported as drift and the section becomes noise. It
#: is deliberately not 10+ either: a 5-line edit is a changed condition plus
#: its early return, which is exactly the kind of behaviour change the PRD's
#: acceptance test performs.
#:
#: Overridable per run (``--material-lines`` / :data:`MATERIAL_LINES_ENV`)
#: because the right cut is repo-shaped: a repo of 20-line modules wants a
#: smaller one.
MATERIAL_DIFF_LINES = 5

MATERIAL_LINES_ENV = "GRAPHIFY_DRIFT_MATERIAL_LINES"

#: A binary file cannot be line-counted; ``git diff --numstat`` prints ``-``
#: for both columns. Any change to one is treated as material.
_BINARY_CHANGED_LINES = MATERIAL_DIFF_LINES


def material_diff_lines(explicit: int | None = None) -> int:
    """Effective materiality threshold: explicit > env > :data:`MATERIAL_DIFF_LINES`."""
    if explicit is not None:
        try:
            value = int(explicit)
        except (TypeError, ValueError):
            value = MATERIAL_DIFF_LINES
        return max(1, value)
    raw = os.environ.get(MATERIAL_LINES_ENV, "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return MATERIAL_DIFF_LINES


# ── "essentially unchanged" intent ───────────────────────────────────────────

#: **Text similarity is deliberately NOT how "essentially unchanged" is
#: decided.** The obvious implementation — re-distil, compare the new
#: ``why``/``gotchas`` against the stored ones, call them the same above some
#: threshold — was built first and then measured against a real backend
#: (``claude-cli``) on a real repository, and it does not work:
#:
#:   ================================== ==========
#:   re-distilled node                  similarity
#:   ================================== ==========
#:   file with **no code change at all**   0.26
#:   file with a **material** change       0.31
#:   ================================== ==========
#:
#: A language model paraphrases so freely that re-running it on *byte-identical*
#: input restates the identical facts in ~a quarter of the same content words —
#: below the score a genuinely-changed file gets. There is no threshold that
#: separates those two populations, so any similarity gate is either always-on
#: or always-off. Kept as a **diagnostic** (it goes into the finding's reason
#: text, where a number is informative) and never as the verdict.
#:
#: What decides the verdict is :func:`record_engages_with_change` — a
#: structural test that is immune to paraphrase. See its docstring.
INTENT_SIMILARITY_DIAGNOSTIC_ONLY = True

#: Tokens shorter than this are not evidence that a narrative engaged with a
#: code change: two- and three-letter identifiers collide with ordinary prose.
_MIN_EVIDENCE_TOKEN = 4

#: An identifier as it appears in either source code or a narrative sentence.
_CODE_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

#: Language keywords and structural words that appear in nearly every diff and
#: therefore prove nothing about whether a narrative describes *this* change.
_EVIDENCE_STOPWORDS = frozenset(
    {
        "true", "false", "none", "null", "self", "this", "class", "def", "func",
        "function", "return", "import", "from", "else", "elif", "then", "with",
        "while", "yield", "async", "await", "const", "let", "var", "public",
        "private", "static", "void", "int", "str", "bool", "float", "list",
        "dict", "type", "types", "value", "values", "data", "test", "tests",
        "args", "kwargs", "param", "params", "result", "results",
    }
)

#: Cap on how many introduced identifiers are kept. A wholesale file rewrite
#: introduces thousands; the first few hundred are as much evidence as a
#: narrative can plausibly engage with, and the cap bounds the work.
MAX_EVIDENCE_TOKENS = 400


# ── the signature cache ──────────────────────────────────────────────────────

DRIFT_CACHE_KIND = "drift"
#: Bumped when the meaning of a cached verdict changes, so an old cache is a
#: miss rather than a wrong answer.
DRIFT_CACHE_VERSION = 1
SIGNATURE_FILENAME = "_signatures.json"

#: Hard cap on the repo-wide ``git log --name-only`` walk. Same reasoning as
#: ``excavate.path_touch_counts``, whose shape this mirrors.
_HISTORY_WALK_MAX_BYTES = 64 * 1024 * 1024
_HISTORY_WALK_TIMEOUT = 180

_RS = "\x1e"


def head_sha(repo_root: str | Path) -> str | None:
    """The repository's current ``HEAD`` sha, or ``None`` outside a git repo."""
    result = _run_git(["rev-parse", "HEAD"], Path(repo_root), max_bytes=4096, timeout=30)
    if not result.ok:
        return None
    value = result.stdout.strip().lower()
    return value if _HEX_RE.match(value) else None


def path_head_shas(repo_root: str | Path) -> dict[str, str]:
    """``{repo-relative path: newest non-merge sha that touched it}``.

    **One** git process for the whole repository rather than one per file —
    the same trick ``excavate.path_touch_counts`` uses, and the reason the
    cheap stage stays cheap on a 25k-node graph. ``git log`` walks newest-first,
    so the first sha a path appears under is its newest.

    Merges are excluded: a merge commit touches every path of the branch it
    lands and would report the merge as every file's newest change. The
    underlying non-merge commits are still in the walk, so nothing is lost.

    Records are delimited with ASCII RS rather than parsed positionally,
    because a path is free to look exactly like a 40-character hex string.
    Returns ``{}`` for a non-repo or any git failure — callers must read that
    as "no history signal", never as "nothing has any history".
    """
    result = _run_git(
        ["log", "--no-merges", f"--format={_RS}%H", "--name-only"],
        Path(repo_root),
        max_bytes=_HISTORY_WALK_MAX_BYTES,
        timeout=_HISTORY_WALK_TIMEOUT,
    )
    if not result.ok or not result.stdout:
        return {}
    newest: dict[str, str] = {}
    for record in result.stdout.split(_RS)[1:]:
        lines = record.splitlines()
        if not lines:
            continue
        sha = lines[0].strip().lower()
        if not _HEX_RE.match(sha):
            continue
        for raw in lines[1:]:
            path = raw.strip()
            if path and path not in newest:
                newest[path] = sha
    return newest


@dataclass
class DriftCache:
    """Persisted ``(content-hash, history-hash) -> verdict`` table.

    Lives at ``graphify-out/cache/drift/_signatures.json`` (via
    ``cache.cache_dir``, so it follows ``GRAPHIFY_OUT`` like every other cache)
    and holds two things: the repo-wide path→newest-sha map keyed by the
    ``HEAD`` it was taken at, and one entry per node.

    Every read is best-effort — a missing, corrupt or version-mismatched cache
    is a full miss, never an exception. Correctness never depends on it; only
    cost does.
    """

    path: Path | None = None
    head: str | None = None
    history: dict = field(default_factory=dict)
    nodes: dict = field(default_factory=dict)
    dirty: bool = False
    hits: int = 0
    misses: int = 0

    @classmethod
    def load(cls, repo_root: str | Path) -> "DriftCache":
        try:
            from graphify.cache import cache_dir

            target = cache_dir(Path(repo_root), DRIFT_CACHE_KIND) / SIGNATURE_FILENAME
        except Exception:  # noqa: BLE001 — an unwritable output dir is not fatal
            return cls(path=None)
        cache = cls(path=target)
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cache
        if not isinstance(payload, dict) or payload.get("version") != DRIFT_CACHE_VERSION:
            return cache
        head = payload.get("head")
        cache.head = head if isinstance(head, str) and _HEX_RE.match(head) else None
        history = payload.get("history")
        if isinstance(history, dict):
            cache.history = {str(k): str(v) for k, v in history.items() if isinstance(v, str)}
        nodes = payload.get("nodes")
        if isinstance(nodes, dict):
            cache.nodes = {str(k): v for k, v in nodes.items() if isinstance(v, dict)}
        return cache

    @classmethod
    def disabled(cls) -> "DriftCache":
        """An in-memory cache that never persists (tests, ``--no-cache`` runs)."""
        return cls(path=None)

    def save(self) -> None:
        """Persist. Never raises — a cache write is best-effort by definition."""
        if self.path is None or not self.dirty:
            return
        payload = {
            "version": DRIFT_CACHE_VERSION,
            "written_at": time.time(),
            "head": self.head,
            "history": self.history,
            "nodes": self.nodes,
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            from graphify.paths import write_json_atomic

            write_json_atomic(self.path, payload)
            self.dirty = False
        except Exception:  # noqa: BLE001 — best-effort
            pass


def _history_index(repo_root: Path, cache: DriftCache) -> dict:
    """The path→newest-sha map, taken from the cache when ``HEAD`` has not moved.

    This is the single biggest lever on the "unchanged rebuild costs nothing"
    guarantee: when ``HEAD`` is where the cache left it, the repo-wide history
    walk does not run at all and the whole deterministic stage's git usage is
    one ``rev-parse``.

    A dirty working tree is deliberately not a reason to re-walk: uncommitted
    edits move a file's *content* hash, which is checked independently.
    """
    current = head_sha(repo_root)
    if current is not None and cache.head == current and cache.history:
        return cache.history
    history = path_head_shas(repo_root)
    if history or current is None:
        cache.head = current
        cache.history = history
        cache.dirty = True
    return history


def _content_hash(repo_root: Path, rel_path: str) -> str:
    """Content hash of a working-tree file, or ``""`` when it is not readable.

    ``cache.file_hash``'s ``(size, mtime_ns)`` fastpath is what makes this a
    ``stat`` rather than a read for an untouched file. A deleted or unreadable
    file hashes to ``""``, which differs from any real digest and therefore
    reads as "changed" — the safe direction.
    """
    try:
        from graphify.cache import file_hash

        return file_hash(Path(repo_root) / rel_path, Path(repo_root))
    except Exception:  # noqa: BLE001 — missing/unreadable/oversized are all "no hash"
        return ""


# ── the diff measurement ─────────────────────────────────────────────────────


def changed_lines_since(
    repo_root: str | Path, rel_path: str, since_sha: str
) -> int | None:
    """Whitespace-insensitive changed lines between *since_sha* and the working tree.

    ``None`` means *undiffable* — git does not know that sha (a shallow clone,
    a rewritten history, a graph copied in from elsewhere). That is reported
    rather than guessed at: treating it as "changed" would light up every node
    of a shallow clone, and treating it as "unchanged" would be a silent lie.

    The comparison target is the **working tree**, not ``HEAD``, matching the
    content hash: an uncommitted edit is a real difference between the file and
    the prose written about it.

    Safety is the same discipline as ``excavate``: an argument list (never a
    shell string), ``--`` fencing the pathspec, ``--no-ext-diff --no-textconv``
    so a hostile repo's diff drivers never execute, and *since_sha* validated as
    a hex sha before it can be passed positionally where a leading ``-`` would
    otherwise be read as a flag.
    """
    sha = str(since_sha or "").strip().lower()
    if not _HEX_RE.match(sha):
        return None
    result = _run_git(
        [
            "diff",
            "--numstat",
            "-w",
            "--ignore-blank-lines",
            "--no-ext-diff",
            "--no-textconv",
            sha,
            "--",
            rel_path,
        ],
        Path(repo_root),
        max_bytes=1024 * 1024,
        timeout=60,
    )
    if not result.ok:
        return None
    total = 0
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        added, deleted = parts[0], parts[1]
        if added == "-" or deleted == "-":
            total += _BINARY_CHANGED_LINES
            continue
        try:
            total += int(added) + int(deleted)
        except ValueError:
            continue
    return total


# ── replacement-target validation (reflect.py's dead-node rule) ──────────────

#: A ``deprecated.replacement`` is free text written by a language model — it
#: may be a module path, a symbol name, or a sentence. Only the *reference*
#: shapes are checked; prose is left alone, because "the new pipeline in the
#: worker service" is not a claim about a node id and flagging it would make the
#: section noise. One token, no whitespace, and it looks like a path or an
#: identifier (optionally decorated as a callable).
_REFERENCE_RE = re.compile(r"^[\w./\\-]+(?:\(\))?$")


def _known_node_names(pairs: list) -> set:
    """Every name a ``replacement`` could legitimately be pointing at.

    ``reflect._load_known_nodes``'s rule, widened by exactly the two forms a
    replacement can take that a lesson's ``source_nodes`` cannot: a
    ``source_file`` path and its basename. The rule itself is unchanged and it
    is the reason the check is safe — an id-only index would call every
    label-form reference dead, which is the common case (``reflect.py`` learnt
    this the hard way and says so).
    """
    known: set = set()
    for node_id, attrs in pairs:
        for value in (
            node_id,
            attrs.get("label"),
            attrs.get("source_file"),
        ):
            if not value:
                continue
            text = str(value)
            known.add(text)
            known.add(text.casefold())
            base = text.replace("\\", "/").rsplit("/", 1)[-1]
            if base:
                known.add(base)
                known.add(base.casefold())
    return known


def replacement_target(attrs: dict) -> str | None:
    """The ``deprecated.replacement`` reference on *attrs*, if it is one.

    ``None`` for a node that is not deprecated, has no replacement, or whose
    replacement is prose rather than a reference.
    """
    deprecated = attrs.get("deprecated")
    if not isinstance(deprecated, dict) or deprecated.get("is") is not True:
        return None
    raw = deprecated.get("replacement")
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or not _REFERENCE_RE.match(text):
        return None
    return text


def _replacement_is_missing(attrs: dict, known: set) -> str | None:
    """The dangling replacement reference on *attrs*, or ``None``."""
    target = replacement_target(attrs)
    if target is None:
        return None
    candidates = {target, target.casefold()}
    if target.endswith("()"):
        stem = target[:-2]
        candidates |= {stem, stem.casefold()}
    base = target.replace("\\", "/").rsplit("/", 1)[-1]
    if base:
        candidates |= {base, base.casefold()}
    return None if candidates & known else target


# ── findings ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class DriftFinding:
    """One flagged node. ``to_node_attr`` is what reaches ``graph.json``."""

    node_id: str
    label: str
    source_file: str
    status: str
    reason: str = ""
    changed_lines: int | None = None
    excavated_at_commit: str | None = None
    checked_at_commit: str | None = None
    replacement: str | None = None

    def to_node_attr(self) -> dict:
        attr: dict = {"status": self.status}
        if self.reason:
            attr["reason"] = self.reason
        if self.changed_lines is not None:
            attr["changed_lines"] = int(self.changed_lines)
        if self.excavated_at_commit:
            attr["excavated_at_commit"] = self.excavated_at_commit
        if self.checked_at_commit:
            attr["checked_at_commit"] = self.checked_at_commit
        if self.replacement is not None:
            attr["replacement_missing"] = True
        return attr


@dataclass
class DriftStats:
    """What one :func:`analyze` pass did. Returned, not printed."""

    considered: int = 0
    eligible: int = 0
    cache_hits: int = 0
    diffed: int = 0
    stale: int = 0
    possible: int = 0
    replacement_missing: int = 0
    undiffable: int = 0
    cleared: int = 0

    def to_dict(self) -> dict:
        return {
            "considered": self.considered,
            "eligible": self.eligible,
            "cache_hits": self.cache_hits,
            "diffed": self.diffed,
            "stale": self.stale,
            "possible": self.possible,
            "replacement_missing": self.replacement_missing,
            "undiffable": self.undiffable,
            "cleared": self.cleared,
        }


@dataclass
class DriftReport:
    """The result of one analysis pass."""

    findings: list = field(default_factory=list)
    stats: DriftStats = field(default_factory=DriftStats)

    @property
    def flagged_ids(self) -> list:
        return [f.node_id for f in self.findings]

    @property
    def stale_ids(self) -> list:
        """Nodes queued for re-excavation — what ``drift --fix`` acts on."""
        return [f.node_id for f in self.findings if f.status == STATUS_STALE]

    def to_dict(self) -> dict:
        return {
            "findings": [
                {
                    "node_id": f.node_id,
                    "label": f.label,
                    "source_file": f.source_file,
                    **f.to_node_attr(),
                }
                for f in self.findings
            ],
            "stats": self.stats.to_dict(),
        }


def node_pairs(graph_data: dict) -> list:
    """``[(node_id, node_dict), ...]`` from a loaded ``graph.json``.

    The node dicts are the *live* ones, so writing ``drift`` onto them updates
    the payload the caller is about to serialise.
    """
    nodes = graph_data.get("nodes") if isinstance(graph_data, dict) else None
    if not isinstance(nodes, list):
        return []
    return [
        (str(n.get("id") or ""), n)
        for n in nodes
        if isinstance(n, dict) and n.get("id") is not None
    ]


def _clean_reason(text: object) -> str:
    collapsed = " ".join(str(text or "").split())
    if len(collapsed) > MAX_REASON_CHARS:
        collapsed = collapsed[: MAX_REASON_CHARS - 1].rstrip() + "…"
    return sanitize_label(collapsed)


def _same_sha(a: str, b: str) -> bool:
    """Whether two possibly-abbreviated shas name the same commit."""
    if not a or not b:
        return False
    return a.startswith(b) or b.startswith(a)


# ── the cheap stage ──────────────────────────────────────────────────────────


def analyze(
    nodes: Iterable,
    repo_root: str | Path,
    *,
    cache: DriftCache | None = None,
    material_lines: int | None = None,
    scope: Iterable | None = None,
    apply: bool = True,
) -> DriftReport:
    """Deterministic drift analysis over ``(node_id, attrs)`` pairs.

    *nodes* must be the **whole** graph's pairs even when *scope* narrows what
    gets re-checked: the replacement validation needs the full id/label index to
    know what still exists, and clearing a resolved flag needs to see the node.

    *scope*, when given, is the set of node ids a rebuild believes may have
    moved (see :func:`changed_scope`). Nodes outside it keep whatever verdict
    they already carry instead of being re-signatured. This is an optimisation
    only — with the signature cache warm, a full-graph pass reaches the same
    answer, which is why the hook path can afford to pass ``None``.

    *apply* (default True) writes the ``drift`` attribute onto the node dicts
    and **removes** it from nodes that no longer drift, so a fixed node stops
    being reported without a full rebuild.

    Never raises for one bad node.
    """
    root = Path(repo_root)
    cache = DriftCache.load(root) if cache is None else cache
    threshold = material_diff_lines(material_lines)
    pairs = [(str(nid), attrs) for nid, attrs in nodes if isinstance(attrs, dict)]
    known = _known_node_names(pairs)
    history = _history_index(root, cache)
    scope_set = None if scope is None else {str(s) for s in scope}

    report = DriftReport()
    stats = report.stats

    for node_id, attrs in pairs:
        stats.considered += 1
        dangling = _replacement_is_missing(attrs, known)
        if dangling is not None:
            stats.replacement_missing += 1

        verdict: str | None = None
        changed: int | None = None
        excavated = str(attrs.get("excavated_at_commit") or "").strip().lower()
        source_file = str(attrs.get("source_file") or "")
        newest: str | None = None
        rel: str | None = None

        eligible = bool(excavated) and bool(source_file) and is_file_level_node(attrs)
        if eligible:
            stats.eligible += 1
            rel = _repo_relative_path(root, source_file)
            if rel is None:
                eligible = False

        if eligible:
            newest = history.get(rel) or history.get(rel.replace("/", os.sep))
            prior = attrs.get(DRIFT_FIELD)
            prior_status = (
                str(prior.get("status") or "") if isinstance(prior, dict) else ""
            )
            # A `possible` verdict is a *conclusion*, not an observation: it was
            # established by a re-distill and must survive every subsequent
            # cheap pass until someone actually fixes the prose. Re-deriving it
            # deterministically is impossible, so re-checking it would silently
            # downgrade it to `stale` on the next rebuild.
            if prior_status == STATUS_POSSIBLE:
                verdict = STATUS_POSSIBLE
                changed = prior.get("changed_lines") if isinstance(prior, dict) else None
                stats.possible += 1
            elif scope_set is not None and node_id not in scope_set:
                # Out of the rebuild's blast radius: keep the queued verdict.
                # `replacement-missing` is deliberately NOT carried — it is
                # recomputed from the in-memory index on every pass at zero
                # cost, and a stale copy would outlive the node coming back.
                verdict = STATUS_STALE if prior_status == STATUS_STALE else None
                changed = prior.get("changed_lines") if isinstance(prior, dict) else None
                if verdict == STATUS_STALE:
                    stats.stale += 1
            else:
                content = _content_hash(root, rel)
                signature = {
                    "c": content,
                    "h": newest or "",
                    "e": excavated,
                    "m": threshold,
                }
                entry = cache.nodes.get(node_id)
                if isinstance(entry, dict) and all(
                    entry.get(k) == v for k, v in signature.items()
                ):
                    cache.hits += 1
                    stats.cache_hits += 1
                    verdict = entry.get("v") or None
                    changed = entry.get("cl")
                    if entry.get("u"):
                        stats.undiffable += 1
                else:
                    cache.misses += 1
                    undiffable = False
                    # No short-circuit on `newest == excavated`. It looks free
                    # and it is wrong: `git diff <sha> -- path` compares the
                    # anchor against the **working tree**, so a file with
                    # uncommitted edits has an unchanged history hash and a
                    # genuinely changed body, and skipping the diff would call
                    # it clean. The cache is what makes this cheap; a signature
                    # miss has, by definition, something new to measure.
                    stats.diffed += 1
                    changed = changed_lines_since(root, rel, excavated)
                    if changed is None:
                        # Undiffable: say nothing rather than guess. See
                        # changed_lines_since.
                        undiffable = True
                        stats.undiffable += 1
                        verdict = None
                    elif changed >= threshold:
                        verdict = STATUS_STALE
                    else:
                        verdict = None
                    cache.nodes[node_id] = {
                        **signature,
                        "v": verdict,
                        "cl": changed,
                        "u": undiffable,
                    }
                    cache.dirty = True
                if verdict == STATUS_STALE:
                    stats.stale += 1

        finding = _finding_for(
            node_id,
            attrs,
            verdict=verdict,
            changed=changed,
            dangling=dangling,
            excavated=excavated,
            newest=newest,
            threshold=threshold,
        )
        if finding is not None:
            report.findings.append(finding)
            if apply:
                attrs[DRIFT_FIELD] = finding.to_node_attr()
                sanitize_drift_field(attrs)
        elif apply and DRIFT_FIELD in attrs:
            attrs.pop(DRIFT_FIELD, None)
            stats.cleared += 1

    report.findings.sort(
        key=lambda f: (-_STATUS_RANK.get(f.status, 0), -(f.changed_lines or 0), f.node_id)
    )
    cache.save()
    return report


def _finding_for(
    node_id: str,
    attrs: dict,
    *,
    verdict: str | None,
    changed: int | None,
    dangling: str | None,
    excavated: str,
    newest: str | None,
    threshold: int,
) -> DriftFinding | None:
    """Fold this node's observations into one finding, or ``None`` if it is clean."""
    if verdict is None and dangling is None:
        return None
    status = verdict or STATUS_REPLACEMENT_MISSING
    if dangling is not None and verdict is not None:
        status = max((verdict, STATUS_REPLACEMENT_MISSING), key=_STATUS_RANK.get)

    reasons: list[str] = []
    if verdict == STATUS_POSSIBLE:
        prior = attrs.get(DRIFT_FIELD)
        carried = prior.get("reason") if isinstance(prior, dict) else None
        reasons.append(
            carried
            if isinstance(carried, str) and carried.strip()
            else "re-distilled intent came back unchanged despite a material code change"
        )
    elif verdict == STATUS_STALE:
        reasons.append(
            f"{changed} line(s) changed since {excavated[:8]} "
            f"(threshold {threshold}); intent not re-checked"
        )
    if dangling is not None:
        reasons.append(f"deprecated.replacement `{dangling}` is not in the graph")

    return DriftFinding(
        node_id=node_id,
        label=str(attrs.get("label") or node_id),
        source_file=str(attrs.get("source_file") or ""),
        status=status,
        reason=_clean_reason("; ".join(r for r in reasons if r)),
        changed_lines=changed if changed is not None else None,
        excavated_at_commit=excavated or None,
        checked_at_commit=newest or None,
        replacement=dangling,
    )


def changed_scope(graph, changed_paths, *, depth: int = 1) -> set:
    """Node ids a change to *changed_paths* could plausibly have moved.

    The seeds are the nodes whose own ``source_file`` changed — those are the
    only ones whose ``excavated_at_commit`` can have gone stale. The blast
    radius from ``affected.affected_nodes`` is unioned in for the same reason
    ``layout.py`` (T1.2) takes it: a caller of a changed function is a node the
    rebuild has a reason to look at, and including it costs nothing here because
    its own signature will be unchanged and the cache will say so in O(1).

    ``affected_nodes`` is only invoked on a **directed** graph, per T1.2's
    finding: on an undirected one its relation-filtered reverse walk degrades to
    an O(V·E) scan per visited node for a result that is a subset of the
    undirected ball anyway.

    Returns a set of node ids; an empty *changed_paths* yields an empty set,
    which callers must read as "check nothing", not "check everything".
    """
    wanted = set()
    for raw in changed_paths or ():
        text = str(raw).replace("\\", "/")
        wanted.add(text)
        wanted.add(text.rsplit("/", 1)[-1])
    if not wanted:
        return set()

    seeds = set()
    for node_id, data in graph.nodes(data=True):
        source = str(data.get("source_file") or "").replace("\\", "/")
        if not source:
            continue
        if source in wanted or source.rsplit("/", 1)[-1] in wanted:
            seeds.add(str(node_id))

    scope = set(seeds)
    if seeds and getattr(graph, "is_directed", lambda: False)():
        from graphify.affected import affected_nodes

        for seed in seeds:
            try:
                for hit in affected_nodes(graph, seed, depth=depth):
                    scope.add(str(hit.node_id))
            except Exception:  # noqa: BLE001 — a blast radius is a hint, not a contract
                continue
    return scope


# ── the expensive stage ──────────────────────────────────────────────────────


def intent_text(attrs: dict) -> str:
    """The prose drift is measured against: ``why`` plus every ``gotcha``."""
    parts: list[str] = []
    why = attrs.get("why")
    if isinstance(why, str) and why.strip():
        parts.append(why)
    gotchas = attrs.get("gotchas")
    if isinstance(gotchas, (list, tuple)):
        parts.extend(str(g) for g in gotchas if isinstance(g, str) and g.strip())
    return " ".join(parts)


def intent_similarity(before: str, after: str) -> float:
    """Jaccard similarity of the two texts' content words, in ``[0, 1]``.

    Both empty is 1.0 ("nothing changed"), exactly one empty is 0.0.
    """
    from graphify.distill import _content_words

    left = _content_words(before)
    right = _content_words(after)
    if not left and not right:
        return 1.0
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _evidence_tokens(text: str) -> set:
    """Identifier-shaped tokens in *text*, lowercased and de-noised."""
    return {
        token.lower()
        for token in _CODE_TOKEN_RE.findall(text or "")
        if len(token) >= _MIN_EVIDENCE_TOKEN and token.lower() not in _EVIDENCE_STOPWORDS
    }


def _is_distinctive(token: str) -> bool:
    """Whether *token* could only have come from the code, not from prose.

    An identifier carrying an underscore or a capital (``BURST_MULTIPLIER``,
    ``ceiling_for``, ``maxRetries``) is one a sentence cannot produce by
    accident. A bare lowercase word can: a change that introduces ``charge``,
    ``weight`` or ``trusted`` shares its vocabulary with ordinary English, so a
    narrative that never looked at the change can still use the word and would
    be scored as having engaged with it.
    """
    return "_" in token or any(c.isupper() for c in token)


def changed_identifiers(
    repo_root: str | Path, rel_path: str, since_sha: str
) -> set:
    """Identifiers the change since *since_sha* **introduced** into the file.

    Added-line tokens minus removed-line tokens: what the change brought that
    was not already there, which is exactly what a narrative claiming to
    describe the current file would have to name. Comments count — a comment is
    part of the change and is often where its story lives.

    **Distinctive identifiers win when the change has any**
    (:func:`_is_distinctive`). A change that introduces ``BURST_MULTIPLIER`` and
    ``ceiling_for`` alongside ``charge``, ``weight`` and ``trusted`` is
    evidenced by the first two only: the last three are ordinary English and a
    narrative that never read the diff can use them by coincidence, which would
    score as engagement and silently swallow a real drift. A change that
    introduces *nothing* distinctive falls back to the full set rather than
    reporting no evidence at all.

    Returns an empty set when git cannot produce the diff, which
    :func:`record_engages_with_change` reads as "no evidence available" rather
    than as "the narrative failed to engage".
    """
    sha = str(since_sha or "").strip().lower()
    if not _HEX_RE.match(sha):
        return set()
    result = _run_git(
        [
            "diff", "-w", "--ignore-blank-lines", "-U0",
            "--no-ext-diff", "--no-textconv", sha, "--", rel_path,
        ],
        Path(repo_root),
        max_bytes=2 * 1024 * 1024,
        timeout=60,
    )
    if not result.ok:
        return set()
    added: list[str] = []
    removed: list[str] = []
    for line in result.stdout.splitlines():
        if line.startswith("+++") or line.startswith("---") or line.startswith("@@"):
            continue
        if line.startswith("+"):
            added.append(line[1:])
        elif line.startswith("-"):
            removed.append(line[1:])
    added_raw = {
        token
        for token in _CODE_TOKEN_RE.findall("\n".join(added))
        if len(token) >= _MIN_EVIDENCE_TOKEN and token.lower() not in _EVIDENCE_STOPWORDS
    }
    removed_lower = _evidence_tokens("\n".join(removed))
    introduced = {t for t in added_raw if t.lower() not in removed_lower}
    distinctive = {t for t in introduced if _is_distinctive(t)}
    chosen = distinctive or introduced
    return set(sorted(t.lower() for t in chosen)[:MAX_EVIDENCE_TOKENS])


def new_commits_since(bundle, excavated_at_commit: str) -> set:
    """Shas in *bundle* newer than *excavated_at_commit*.

    ``harvest`` returns commits newest-first, so this is the prefix of the
    bundle up to the recorded anchor. An anchor that is not in the window at
    all (deep history, a rebase) yields the whole window, which is the correct
    conservative reading: everything here is potentially new.
    """
    anchor = str(excavated_at_commit or "").strip().lower()
    shas: set = set()
    for commit in getattr(bundle, "commits", ()) or ():
        sha = str(getattr(commit, "sha", "") or "").lower()
        if anchor and _same_sha(sha, anchor):
            break
        if sha:
            shas.add(sha)
    return shas


def record_engages_with_change(
    new_attrs: dict, new_shas: set, changed_idents: set
) -> bool:
    """Whether a freshly-distilled record actually accounts for the code change.

    This is the verdict :func:`refresh` turns on, and it exists because text
    similarity provably cannot make the call (see
    :data:`INTENT_SIMILARITY_DIAGNOSTIC_ONLY` for the measurement). Instead of
    asking *"did the words change?"* — which they always do — it asks *"does
    the new narrative know about the new code?"*, which is the question the PRD
    is actually posing, and answers it from structure rather than prose:

    * **Citation.** ``distill``'s citation filter deletes any claim whose sha is
      not in the harvested window, so a ``scars[].commit`` naming a
      post-excavation commit is hard evidence that the new history produced a
      real, grounded claim.
    * **Vocabulary.** Otherwise, does the narrative name at least one identifier
      the change *introduced*? Models quote identifiers verbatim, so this
      survives arbitrary rephrasing of everything around them.

    Neither hit means the re-excavation looked at a materially changed file and
    came back with the same story it had before — which is precisely the
    ``drift: possible`` case.

    When there is nothing to engage *with* (no new shas and no introduced
    identifiers — an undiffable path, a shallow clone), this returns ``True``:
    the absence of evidence must not be reported as drift.
    """
    if not new_shas and not changed_idents:
        return True

    for scar in new_attrs.get("scars") or ():
        if not isinstance(scar, dict):
            continue
        cited = str(scar.get("commit") or "").lower()
        if any(_same_sha(cited, sha) for sha in new_shas):
            return True

    if changed_idents:
        narrative = _evidence_tokens(intent_text(new_attrs))
        if narrative & changed_idents:
            return True
    return False


@dataclass
class RefreshStats:
    """What one :func:`refresh` pass did."""

    attempted: int = 0
    refreshed: int = 0
    flagged: int = 0
    skipped: int = 0
    errored: int = 0

    def to_dict(self) -> dict:
        return {
            "attempted": self.attempted,
            "refreshed": self.refreshed,
            "flagged": self.flagged,
            "skipped": self.skipped,
            "errored": self.errored,
        }


def refresh(
    pairs: Iterable,
    repo_root: str | Path,
    node_ids: Iterable,
    *,
    backend: str | None = None,
    model: str | None = None,
    call=None,
    harvest_fn=None,
    distill_fn=None,
    progress=None,
) -> RefreshStats:
    """Re-excavate exactly *node_ids* and decide drift from the result.

    This is ``graphify drift --fix``. It is the **only** path in this module
    that can spend an LLM call, and it spends one per flagged node — not one
    per graph node, and not a full rebuild. Everything it needs is M2's
    existing pipeline (``excavate.harvest`` → ``excavate.enrich_node`` →
    ``distill.distill``); nothing is reimplemented here.

    Per node, exactly one of three things happens:

    * the fresh record **engages with the change**
      (:func:`record_engages_with_change` — it cites a post-excavation commit,
      or names an identifier the change introduced) → the node's intent is
      **replaced** with the fresh record and the ``drift`` flag is dropped. The
      record caught up; there was never any drift to report.
    * it does not → the stored prose is **kept** (it is not necessarily wrong,
      it is *stale*, and overwriting it with a paraphrase of itself would lose
      the citations without gaining anything) and the node is tagged
      ``drift.status = "possible"``. ``excavated_at_commit`` is advanced to the
      sha just examined so the cheap stage does not re-queue a node that has
      already been checked; the flag stays until a human changes the prose.
    * the backend fails or the node has no baseline intent to compare against →
      nothing is written and the existing flag stands.

    *harvest_fn* / *distill_fn* / *call* are injection seams for tests, mirroring
    ``distill(call=...)``. Never raises for one bad node.
    """
    from graphify.excavate import enrich_node, harvest as _harvest

    harvester = harvest_fn or _harvest
    stats = RefreshStats()
    by_id = {str(nid): attrs for nid, attrs in pairs if isinstance(attrs, dict)}
    targets = [str(n) for n in node_ids if str(n) in by_id]
    total = len(targets)

    distiller = distill_fn
    if distiller is None:
        from graphify.distill import distill as _distill

        distiller = _distill

    for index, node_id in enumerate(targets):
        attrs = by_id[node_id]
        stats.attempted += 1
        if progress is not None:
            try:
                progress(index, total, node_id)
            except Exception:  # noqa: BLE001 — a reporting callback must never break the pass
                pass

        before = intent_text(attrs)
        if not before:
            # No baseline prose: "unchanged" would be vacuously true and would
            # manufacture a `possible` out of nothing.
            stats.skipped += 1
            continue

        try:
            bundle = harvester(attrs, repo_root)
        except Exception:  # noqa: BLE001
            stats.errored += 1
            continue
        if not getattr(bundle, "commits", None):
            stats.skipped += 1
            continue

        try:
            enrichment = enrich_node(attrs, repo_root, bundle=bundle)
        except Exception:  # noqa: BLE001
            enrichment = {}
        try:
            record = distiller(
                attrs,
                bundle,
                backend=backend,
                model=model,
                enrichment=enrichment,
                deterministic_summary=enrichment.get("summary"),
                call=call,
            )
        except Exception:  # noqa: BLE001 — one node must never abort the pass
            stats.errored += 1
            continue

        new_attrs = record.to_node_attrs() if record is not None else {}
        if not new_attrs:
            stats.errored += 1
            continue

        after = intent_text(new_attrs)
        checked_at = str(bundle.commits[0].sha).lower()
        prior = attrs.get(DRIFT_FIELD)
        changed_lines = prior.get("changed_lines") if isinstance(prior, dict) else None
        excavated = str(attrs.get("excavated_at_commit") or "").lower()

        rel = _repo_relative_path(Path(repo_root), attrs.get("source_file"))
        idents = (
            changed_identifiers(repo_root, rel, excavated) if rel and excavated else set()
        )
        engaged = record_engages_with_change(
            new_attrs, new_commits_since(bundle, excavated), idents
        )

        if not engaged:
            similarity = intent_similarity(before, after)
            attrs[DRIFT_FIELD] = DriftFinding(
                node_id=node_id,
                label=str(attrs.get("label") or node_id),
                source_file=str(attrs.get("source_file") or ""),
                status=STATUS_POSSIBLE,
                reason=(
                    "re-excavation produced no claim about the "
                    f"{changed_lines if changed_lines is not None else 'material'} "
                    f"line(s) changed since {excavated[:8] or 'excavation'} "
                    f"({similarity:.0%} vocabulary overlap with the stored intent)"
                ),
                changed_lines=changed_lines,
                excavated_at_commit=excavated or None,
                checked_at_commit=checked_at,
            ).to_node_attr()
            # Advance the anchor: this node HAS been re-checked, so the cheap
            # stage must stop queueing it. The flag is what keeps it reported.
            attrs["excavated_at_commit"] = checked_at
            sanitize_drift_field(attrs)
            stats.flagged += 1
        else:
            attrs.update(new_attrs)
            attrs.pop(DRIFT_FIELD, None)
            stats.refreshed += 1

    return stats


# ── graph.json wiring (additive) ─────────────────────────────────────────────


def sanitize_drift_field(node: dict) -> None:
    """Normalise a serialized node's ``drift`` attribute in place (used by ``to_json``).

    The contract every other optional field in this schema follows: a node with
    no ``drift`` key is not touched at all, so a graph that has never been
    analysed serialises byte-for-byte as before. A present-but-unusable value is
    **dropped**, not passed through — this text reaches ``GRAPH_REPORT.md`` and
    the WebGL exporter's embedded JSON, so a wrong shape here is a browser
    TypeError rather than a caught Python exception.
    """
    if DRIFT_FIELD not in node:
        return
    raw = node.get(DRIFT_FIELD)
    if not isinstance(raw, dict):
        node.pop(DRIFT_FIELD, None)
        return
    status = str(raw.get("status") or "").strip().lower()
    if status not in VALID_DRIFT_STATUS:
        node.pop(DRIFT_FIELD, None)
        return

    clean: dict = {"status": status}
    reason = _clean_reason(raw.get("reason"))
    if reason:
        clean["reason"] = reason

    changed = raw.get("changed_lines")
    if isinstance(changed, int) and not isinstance(changed, bool) and changed >= 0:
        clean["changed_lines"] = changed

    for key in ("excavated_at_commit", "checked_at_commit"):
        value = str(raw.get(key) or "").strip().lower()
        if _HEX_RE.match(value):
            clean[key] = value

    if raw.get("replacement_missing") is True:
        clean["replacement_missing"] = True

    node[DRIFT_FIELD] = clean


def findings_from_pairs(nodes: Iterable) -> list:
    """Read the flagged nodes out of ``(node_id, attrs)`` pairs.

    The shared core of :func:`drift_findings`; takes the same pair shape
    :func:`analyze` does, so a caller holding a live ``networkx`` graph
    (``G.nodes(data=True)``) can read the verdicts back without first
    serialising it to a ``graph.json`` dict. Never raises for one bad node.
    """
    findings = []
    for node_id, attrs in nodes:
        if not isinstance(attrs, dict):
            continue
        node_id = str(node_id)
        drift = attrs.get(DRIFT_FIELD)
        if not isinstance(drift, dict):
            continue
        status = str(drift.get("status") or "")
        if status not in VALID_DRIFT_STATUS:
            continue
        findings.append(
            DriftFinding(
                node_id=node_id,
                label=str(attrs.get("label") or node_id),
                source_file=str(attrs.get("source_file") or ""),
                status=status,
                reason=str(drift.get("reason") or ""),
                changed_lines=drift.get("changed_lines"),
                excavated_at_commit=drift.get("excavated_at_commit"),
                checked_at_commit=drift.get("checked_at_commit"),
                replacement="" if drift.get("replacement_missing") else None,
            )
        )
    findings.sort(
        key=lambda f: (-_STATUS_RANK.get(f.status, 0), -(f.changed_lines or 0), f.node_id)
    )
    return findings


def drift_findings(graph_data: dict) -> list:
    """Read the flagged nodes back out of a loaded ``graph.json``.

    The report generator's input: analysis results live on the nodes, so a
    report can be produced from a graph without re-running anything.
    """
    return findings_from_pairs(node_pairs(graph_data))


__all__ = [
    "DRIFT_FIELD",
    "DriftCache",
    "DriftFinding",
    "DriftReport",
    "DriftStats",
    "INTENT_SIMILARITY_DIAGNOSTIC_ONLY",
    "MATERIAL_DIFF_LINES",
    "RefreshStats",
    "STATUS_POSSIBLE",
    "STATUS_REPLACEMENT_MISSING",
    "STATUS_STALE",
    "VALID_DRIFT_STATUS",
    "analyze",
    "changed_identifiers",
    "changed_lines_since",
    "changed_scope",
    "drift_findings",
    "findings_from_pairs",
    "head_sha",
    "intent_similarity",
    "intent_text",
    "new_commits_since",
    "record_engages_with_change",
    "material_diff_lines",
    "node_pairs",
    "path_head_shas",
    "refresh",
    "replacement_target",
    "sanitize_drift_field",
]
