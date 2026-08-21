"""github_enrich — GitHub PR/review/issue enrichment for the excavation pass.

PRD M2.1's second half, task T2.3 (+ T2.4's caching/resumability, which is the
same code path). ``excavate.harvest`` answers *which commits produced these
lines*; this module answers **why those commits were made**, which is the whole
reason M2 exists:

    "Git history is a record of keystrokes, not intent" — 5W Finding C.

Commit subjects in the wild are ``fix bug`` and ``WIP``. The PR that carried
them has a body written for a reviewer, a review thread arguing about the
approach, and a linked issue stating the problem in the reporter's own words.
That is the primary signal; the commit message is the fallback. So the chain
this module walks is:

    commit sha → /commits/{sha}/pulls → PR body + reviews + review comments
               → ``#N`` / ``closes #N`` references → issue title, body, labels

**Why this is a sibling module rather than more of ``excavate.py``.** That
file's docstring promises "deterministic and offline. No LLM, no network, no
GitHub API", and the promise is load-bearing for ``--no-llm``. Same reasoning
that put the LLM distiller in ``distill.py``. ``excavate.harvest_with_github``
is the one-line seam that joins them, and it imports this module lazily so
merely importing ``excavate`` still cannot reach the network.

Transport (two, in this order):

1. **``security.safe_fetch``** against ``api.github.com`` with a bearer token
   from ``GITHUB_TOKEN``/``GH_TOKEN``. This is the PRD's literal instruction
   ("all fetches through ``security.safe_fetch``") and it keeps the SSRF guard,
   the redirect re-validation and the response size cap on the API path.
   ``safe_fetch`` gained an optional ``headers`` argument for this — additive,
   default-off, with credential headers stripped on cross-origin redirect.
2. **``gh api``** subprocess, the fallback, following ``prs.py``'s existing
   ``_gh()`` pattern. It is what makes the feature work out of the box: ``gh``
   holds its token in the OS keyring, so an interactively-authenticated
   developer needs no environment variable at all. ``gh api -i`` is used so the
   HTTP status and the rate-limit headers are readable, which a bare ``gh api``
   does not expose.

Everything a repo's GitHub account can see is third-party text. Discipline
applied before any of it is written to ``sprawl-out/`` or reaches an HTML
exporter, mirroring ``security._sanitize_metadata_string``:

* single-line values (titles, logins, labels, states, URLs) go through
  ``security.sanitize_label`` — control characters stripped, 256-char cap;
* multi-line values (PR bodies, review comments, issue bodies) keep newlines,
  because collapsing a PR body to one 256-char line would destroy exactly the
  signal this module exists to collect (the argument ``excavate`` makes for
  commit bodies), but are control-character-stripped, HTML-escaped and capped;
* every list is capped, every request is capped, and the whole run is capped by
  a request budget so "unbounded API usage" is impossible by construction.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
from dataclasses import dataclass, field
from pathlib import Path

from sprawl.security import sanitize_label

# ── endpoint / transport constants ───────────────────────────────────────────

GITHUB_API_ROOT = "https://api.github.com"
GITHUB_HOSTS = ("github.com", "www.github.com")

#: Sent on every REST call. The version pin is GitHub's documented way of
#: opting out of surprise response-shape changes.
GITHUB_API_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}

#: Hard cap on one API response body. The largest thing fetched here is a PR
#: conversation; 4 MiB is orders of magnitude above that and exists only so a
#: pathological response cannot be read into memory unbounded.
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

HTTP_TIMEOUT_SECONDS = 30
GH_CLI_TIMEOUT_SECONDS = 45

# ── budget caps ──────────────────────────────────────────────────────────────
#
# A bundle can hold 200 commits (excavate.MAX_COMMITS) and one commit→PR lookup
# is one request, so mapping a whole bundle would cost 200 calls for one node.
# The newest 40 are where the live story is — the same window the distiller's
# prompt uses (distill.MAX_PROMPT_COMMITS) — so mapping past that buys context
# the model never sees.
MAX_COMMITS_MAPPED = 40

#: PRs kept per node. Past a handful the marginal PR is a drive-by dependency
#: bump, not the file's story.
MAX_PRS_PER_BUNDLE = 10

#: Issues resolved per node, across every PR body and commit message.
MAX_ISSUES_PER_BUNDLE = 20

#: Issue references parsed out of one piece of text. Release/changelog commits
#: in real repos cite a dozen issues in one subject; that is a listing, not a
#: story, and following all of it would blow the request budget on noise.
MAX_ISSUE_REFS_PER_TEXT = 10

#: Comments kept per PR (review bodies + inline review comments + conversation
#: comments, each list capped separately).
MAX_COMMENTS_PER_PR = 20

#: Per-request page size. Kept below the cap above so a single page suffices —
#: this module never paginates, by design: page 2 of a 300-comment thread is
#: not where a file's why lives, and pagination is unbounded API usage.
API_PER_PAGE = 30

#: Whole-run request budget. Reached → enrichment degrades to "what is already
#: cached", flags itself ``truncated``, and never silently keeps spending.
DEFAULT_MAX_REQUESTS = 1000

# ── text caps ────────────────────────────────────────────────────────────────

MAX_TITLE_CHARS = 240
MAX_BODY_CHARS = 4000
MAX_COMMENT_CHARS = 2000
MAX_LABELS_PER_ISSUE = 12

# ── rate limiting ────────────────────────────────────────────────────────────

#: Attempts per request, including the first.
MAX_ATTEMPTS = 4

#: Exponential backoff base, in seconds: 1, 2, 4 between the four attempts.
BACKOFF_BASE_SECONDS = 1.0

#: Never sleep longer than this for one retry, even when GitHub's
#: ``x-ratelimit-reset`` is an hour away. A primary-rate-limit exhaustion is a
#: "come back later" answer, not something to block a build on; the enricher
#: gives up, marks the bundle truncated, and the next run resumes from cache.
MAX_BACKOFF_SECONDS = 60.0

#: Remaining-request floor. GitHub reports the budget on every response; when
#: it gets this low the enricher stops rather than racing the wall, so the
#: user's `gh` session is not left rate-limited for unrelated work.
RATE_LIMIT_RESERVE = 20

_RETRY_STATUSES = frozenset({403, 429, 500, 502, 503, 504})

#: Statuses GitHub returns for an identifier that will never resolve: 404/410
#: are the generic "not found"/"gone", and 422 is what
#: ``/commits/{sha}/pulls`` (and other commit-addressed endpoints) return for
#: a well-formed sha GitHub has simply never seen — most commonly a local
#: commit not yet pushed to the remote being queried. All three are permanent
#: answers for an immutable resource, so :meth:`GitHubClient.get` caches them
#: exactly like a 404 rather than re-asking on every run.
_DURABLE_ABSENCE_STATUSES = frozenset({404, 410, 422})

# ── parsing ──────────────────────────────────────────────────────────────────

#: ``owner/name`` components GitHub actually permits. Strict, because these are
#: interpolated into an API path.
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9_-])?$")

_REMOTE_LINE_RE = re.compile(r"^remote\.([^.]+)\.url\s+(.*)$")

#: GitHub's own closing keywords, case-insensitive, exactly as documented.
CLOSING_KEYWORDS = (
    "close", "closes", "closed",
    "fix", "fixes", "fixed",
    "resolve", "resolves", "resolved",
)

_CLOSING_RE = re.compile(
    r"\b(?:" + "|".join(CLOSING_KEYWORDS) + r")\b[:\s]+(?:#|GH-)(\d{1,7})\b",
    re.IGNORECASE,
)
#: A bare reference: ``#123`` or ``GH-123``. Required not to be preceded by a
#: word character so ``abc#1`` and a colour literal ``#123abc`` do not match.
_BARE_REF_RE = re.compile(r"(?<![\w&])(?:#|GH-)(\d{1,7})(?![\w-])", re.IGNORECASE)
#: A full issue/PR URL, which is how cross-referenced work usually appears in a
#: PR body. Only same-repo URLs are followed (checked by the caller).
_URL_REF_RE = re.compile(
    r"https?://(?:www\.)?github\.com/([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)/(?:issues|pull)/(\d{1,7})",
    re.IGNORECASE,
)

#: Everything except tab and newline. Bodies are multi-line by nature (the same
#: argument ``excavate._CONTROL_CHARS_RE`` makes for commit bodies).
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_BLANK_RUN_RE = re.compile(r"\n{3,}")


class GitHubUnavailable(RuntimeError):
    """No usable transport: no token and no authenticated ``gh`` CLI."""


# ── sanitisation ─────────────────────────────────────────────────────────────


def _one_line(value: object, limit: int = MAX_TITLE_CHARS) -> str:
    """Sanitize a single-line GitHub value (title, login, label, state, URL).

    Whitespace is collapsed *before* ``sanitize_label`` rather than after: that
    function treats a newline as a control character and deletes it, which
    silently welds ``"fix crash\\nin the parser"`` into ``"fix crashin the
    parser"``. Collapsing first turns the newline into the space a reader
    expects.

    The result is HTML-escaped for the same reason bodies are (see
    :func:`_body_text`). A PR *title* reaches further than a body does — it
    becomes a ``scars[].desc`` in ``graph.json`` and from there the exporters'
    embedded JSON — so leaving ``<script>`` intact in a title while escaping it
    in a body would defeat the exercise.
    """
    import html as _html

    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = _html.escape(sanitize_label(text), quote=False)
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _body_text(value: object, limit: int) -> str:
    """Sanitize a multi-line GitHub value (PR body, comment, issue body).

    Three things happen, in order, and the order matters:

    1. control characters other than tab/newline are stripped — the same rule
       ``excavate`` applies to commit bodies, and for the same reason: newlines
       are content here, so ``sanitize_label`` (which strips them and caps at
       256) would destroy the primary signal;
    2. the result is HTML-escaped, following ``security._sanitize_metadata_string``
       — this is externally-authored text bound for ``sprawl-out/`` and, via
       the M1 exporters and M5's biography, for a browser. Escaping here rather
       than at render time means a hostile ``<script>`` in a PR body is inert in
       *every* consumer, including ones written later that forget to escape.
       Quotes are left alone (``quote=False``): this text never lands in an HTML
       attribute, and escaping them makes the LLM prompt noticeably worse;
    3. it is capped, with an explicit marker so the reader (human or model)
       knows the text was cut rather than that the author stopped there.
    """
    import html as _html

    text = _CONTROL_CHARS_RE.sub("", str(value or ""))
    text = _BLANK_RUN_RE.sub("\n\n", text).strip()
    if not text:
        return ""
    text = _html.escape(text, quote=False)
    if len(text) > limit:
        text = text[:limit].rstrip() + "\n…[truncated]"
    return text


# ── remote resolution ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class GitHubRepo:
    """A ``owner/name`` pair resolved from a git remote."""

    owner: str
    name: str
    remote: str = ""

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.full_name


def parse_github_remote_url(url: object) -> tuple[str, str] | None:
    """``owner, name`` for a GitHub remote URL, or ``None``.

    Handles every shape git writes: ``https://github.com/o/n(.git)``,
    ``git@github.com:o/n.git``, ``ssh://git@github.com/o/n``,
    ``git://github.com/o/n.git`` and the scheme-less ``github.com/o/n``. Both
    segments are validated against :data:`_SEGMENT_RE` before being returned,
    because they are about to be interpolated into an API path — a remote URL
    is repo-supplied data, not a constant.

    Non-github.com hosts return ``None``: GitHub Enterprise has a different API
    root and its own auth story, and silently pointing enterprise traffic at
    api.github.com would be worse than declining.
    """
    raw = str(url or "").strip()
    if not raw:
        return None
    text = raw
    # scp-like syntax has no scheme; normalise it into one so a single parser
    # handles every form.
    scp = re.match(r"^(?:[\w.-]+@)?([\w.-]+):(?!//)(.+)$", text)
    if scp:
        text = f"https://{scp.group(1)}/{scp.group(2)}"
    elif "://" not in text:
        text = f"https://{text}"
    try:
        import urllib.parse

        parsed = urllib.parse.urlparse(text)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host not in GITHUB_HOSTS:
        return None
    parts = [p for p in (parsed.path or "").split("/") if p]
    if len(parts) < 2:
        return None
    owner, name = parts[0], parts[1]
    if name.lower().endswith(".git"):
        name = name[:-4]
    if not _SEGMENT_RE.match(owner) or not _SEGMENT_RE.match(name):
        return None
    return owner, name


def list_git_remotes(repo_root: str | Path) -> dict[str, str]:
    """``{remote_name: url}`` for *repo_root*, or ``{}``.

    Reads ``git config --get-regexp`` rather than ``git remote -v`` because the
    latter's output doubles every remote (fetch + push) and its fields are
    whitespace-separated, which a URL may contain.
    """
    try:
        proc = subprocess.run(  # noqa: S603 — argument list, never shell=True
            ["git", "-C", str(repo_root), "config", "--get-regexp", r"^remote\..*\.url$"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}
    remotes: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        match = _REMOTE_LINE_RE.match(line.strip())
        if match:
            remotes.setdefault(match.group(1), match.group(2).strip())
    return remotes


#: Remote names tried in order before falling back to "any remote that parses".
#: ``origin`` first because that is the convention; ``upstream`` next because a
#: fork-based workflow (this very repo — T0.1 imported the fork's history under
#: an ``upstream`` remote and never created an ``origin``) puts the canonical
#: repo there.
REMOTE_PREFERENCE = ("origin", "upstream", "github")


def resolve_github_repo(
    repo_root: str | Path, *, remote: str | None = None
) -> GitHubRepo | None:
    """The GitHub repo *repo_root* belongs to, or ``None``.

    ``None`` is a normal, expected answer — a local-only repo, a GitLab remote,
    a tarball checkout — and every caller degrades to git-only mode on it
    rather than failing. That is the PRD's "git-only mode is the degraded
    fallback".
    """
    remotes = list_git_remotes(repo_root)
    if not remotes:
        return None
    if remote:
        parsed = parse_github_remote_url(remotes.get(remote))
        return GitHubRepo(parsed[0], parsed[1], remote) if parsed else None
    for name in REMOTE_PREFERENCE:
        parsed = parse_github_remote_url(remotes.get(name))
        if parsed:
            return GitHubRepo(parsed[0], parsed[1], name)
    for name in sorted(remotes):
        parsed = parse_github_remote_url(remotes[name])
        if parsed:
            return GitHubRepo(parsed[0], parsed[1], name)
    return None


# ── issue-reference parsing ──────────────────────────────────────────────────


@dataclass(frozen=True)
class IssueRef:
    """One ``#N`` reference found in a PR body or commit message."""

    number: int
    closes: bool = False
    repo: str | None = None  # set only for cross-repo URL references

    def to_dict(self) -> dict:
        return {"number": self.number, "closes": self.closes, "repo": self.repo}


def parse_issue_refs(text: object, *, repo: str | None = None) -> list[IssueRef]:
    """Every issue/PR reference in *text*, closing references first.

    Three syntaxes, all of which appear in real history: the closing keywords
    GitHub itself acts on (``fixes #12``), a bare ``#12``/``GH-12``, and a full
    ``https://github.com/owner/name/issues/12`` URL. Ordering matters — a
    reference that appears both ways is reported once, as *closing*, because
    "this PR fixes it" is a strictly stronger statement than "this PR mentions
    it" and the closing set is what an archaeologist wants first.

    When *repo* is given, a URL reference to a different repository is kept but
    tagged with its own ``repo``; the fetcher declines to follow those, since
    an arbitrary third-party repo is not this repo's history.
    """
    body = str(text or "")
    if not body:
        return []
    refs: dict[int, IssueRef] = {}

    def add(number: int, closes: bool, ref_repo: str | None) -> None:
        if number <= 0:
            return
        existing = refs.get(number)
        if existing is None:
            if len(refs) >= MAX_ISSUE_REFS_PER_TEXT:
                return
            refs[number] = IssueRef(number, closes, ref_repo)
        elif closes and not existing.closes:
            refs[number] = IssueRef(number, True, existing.repo or ref_repo)

    for match in _CLOSING_RE.finditer(body):
        add(int(match.group(1)), True, None)
    for match in _URL_REF_RE.finditer(body):
        ref_repo = f"{match.group(1)}/{match.group(2)}"
        add(int(match.group(3)), False, None if repo and ref_repo == repo else ref_repo)
    for match in _BARE_REF_RE.finditer(body):
        add(int(match.group(1)), False, None)

    ordered = sorted(refs.values(), key=lambda r: (not r.closes, r.number))
    return ordered[:MAX_ISSUE_REFS_PER_TEXT]


# ── data structures ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ReviewComment:
    """One human utterance on a PR: a review body, an inline note, or a reply.

    ``kind`` distinguishes them because they carry different weight — a
    ``review`` with state ``CHANGES_REQUESTED`` is an argument about the whole
    change, an inline ``review-comment`` is about one hunk, and a
    ``conversation`` comment is everything else in the thread.
    """

    author: str
    body: str
    kind: str
    state: str = ""
    path: str = ""

    def to_dict(self) -> dict:
        return {
            "author": self.author,
            "body": self.body,
            "kind": self.kind,
            "state": self.state,
            "path": self.path,
        }


@dataclass
class LinkedIssue:
    """A referenced issue, as fetched."""

    number: int
    title: str = ""
    body: str = ""
    state: str = ""
    labels: list[str] = field(default_factory=list)
    url: str = ""
    closes: bool = False
    is_pull_request: bool = False

    def to_dict(self) -> dict:
        return {
            "number": self.number,
            "title": self.title,
            "body": self.body,
            "state": self.state,
            "labels": list(self.labels),
            "url": self.url,
            "closes": self.closes,
            "is_pull_request": self.is_pull_request,
        }


@dataclass
class PullRequest:
    """One PR associated with at least one commit in the bundle."""

    number: int
    repo: str = ""
    title: str = ""
    body: str = ""
    state: str = ""
    merged: bool = False
    author: str = ""
    url: str = ""
    merged_at: str = ""
    labels: list[str] = field(default_factory=list)
    comments: list[ReviewComment] = field(default_factory=list)
    issues: list[LinkedIssue] = field(default_factory=list)
    commits: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "number": self.number,
            "repo": self.repo,
            "title": self.title,
            "body": self.body,
            "state": self.state,
            "merged": self.merged,
            "author": self.author,
            "url": self.url,
            "merged_at": self.merged_at,
            "labels": list(self.labels),
            "comments": [c.to_dict() for c in self.comments],
            "issues": [i.to_dict() for i in self.issues],
            "commits": list(self.commits),
        }


@dataclass
class GitHubBundle:
    """Everything GitHub knows about one node's commits.

    ``commit_prs`` is the join the distiller uses: a sha the model cited
    resolves to a PR number without the model ever being asked to guess one
    (``scars[].pr`` in the PRD M2.2 schema).

    ``error`` is set — and the rest left empty — whenever enrichment could not
    run at all (no GitHub remote, no auth, network down). That is a degraded
    result, never an exception: git-only mode is the documented fallback.
    """

    repo: str = ""
    pulls: list[PullRequest] = field(default_factory=list)
    issues: list[LinkedIssue] = field(default_factory=list)
    commit_prs: dict[str, list[int]] = field(default_factory=dict)
    commits_mapped: int = 0
    truncated: bool = False
    requests: int = 0
    cache_hits: int = 0
    error: str | None = None

    @property
    def pr_count(self) -> int:
        return len(self.pulls)

    def pr_for_sha(self, sha: object) -> int | None:
        """The first PR number associated with *sha*, or ``None``.

        Prefix-tolerant in the same way ``distill._Citations`` is: a model that
        echoed a 7-character sha still resolves, but only when the prefix is
        unambiguous.
        """
        candidate = str(sha or "").strip().lower()
        if not candidate:
            return None
        exact = self.commit_prs.get(candidate)
        if exact:
            return exact[0]
        matches = [v for k, v in self.commit_prs.items() if k.startswith(candidate) and v]
        return matches[0][0] if len(matches) == 1 else None

    def pr_repo_for_sha(self, sha: object) -> str:
        """The repo :meth:`pr_for_sha`'s PR actually lives in, or ``""``.

        A5 (26-08-22 regen2 audit): a fork's own PR numbering is not the
        repo an excavated ``scars[].pr`` should link against when
        ``canonical_repo()`` resolved a parent — ``pull.repo`` (from
        :func:`_pull_from_payload`'s ``base.repo.full_name``) already carries
        the PR's real owning repo, this just looks it up by the same number
        :meth:`pr_for_sha` resolved, from ``self.pulls``.
        """
        number = self.pr_for_sha(sha)
        if number is None:
            return ""
        for pull in self.pulls:
            if pull.number == number:
                return pull.repo
        return ""

    def to_dict(self) -> dict:
        return {
            "repo": self.repo,
            "pulls": [p.to_dict() for p in self.pulls],
            "issues": [i.to_dict() for i in self.issues],
            "commit_prs": {k: list(v) for k, v in self.commit_prs.items()},
            "commits_mapped": self.commits_mapped,
            "truncated": self.truncated,
            "requests": self.requests,
            "cache_hits": self.cache_hits,
            "error": self.error,
        }


# ── transports ───────────────────────────────────────────────────────────────


@dataclass
class ApiResponse:
    """One raw HTTP answer, whichever transport produced it."""

    status: int
    data: object = None
    headers: dict[str, str] = field(default_factory=dict)
    error: str = ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def header(self, name: str) -> str:
        return self.headers.get(name.lower(), "")


def github_token() -> str:
    """A token from the environment, or ``""``.

    ``GITHUB_TOKEN`` first (the PRD's wording, and what CI sets), then
    ``GH_TOKEN`` (what ``gh`` itself honours). ``gh auth token`` is deliberately
    *not* shelled out to here: when ``gh`` is present the ``gh api`` transport
    already uses its credentials without ever materialising the token in this
    process's memory or in a subprocess argument list.
    """
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


#: Memoised ``gh auth status`` verdict. The check reads the OS keyring, which
#: on macOS is occasionally slow enough to matter (observed at ~15 s under
#: load); running it once per node instead of once per process would turn that
#: into minutes.
_GH_AVAILABLE: bool | None = None


def gh_cli_available(*, refresh: bool = False) -> bool:
    """Whether an authenticated ``gh`` CLI is on ``$PATH`` (memoised).

    A *timeout* is deliberately treated as available rather than unavailable.
    The keyring read can be slow, and "we could not determine it in 30 s" is
    not evidence of a missing login — declining on it would silently drop a
    working user into git-only mode, whereas proceeding costs one request that
    fails with GitHub's own 401 message if the login really is absent.
    """
    global _GH_AVAILABLE
    if _GH_AVAILABLE is not None and not refresh:
        return _GH_AVAILABLE
    if shutil.which("gh") is None:
        _GH_AVAILABLE = False
        return False
    try:
        proc = subprocess.run(  # noqa: S603
            ["gh", "auth", "status"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
    except subprocess.TimeoutExpired:
        _GH_AVAILABLE = True
        return True
    except (OSError, subprocess.SubprocessError):
        _GH_AVAILABLE = False
        return False
    _GH_AVAILABLE = proc.returncode == 0
    return _GH_AVAILABLE


class TokenTransport:
    """REST over :func:`security.safe_fetch` with a bearer token.

    The PRD's named path. Every protection ``safe_fetch`` provides applies
    unchanged — scheme validation, the SSRF-guarded resolver, redirect
    re-validation, the streaming size cap — and the token rides in a header
    that is stripped if a redirect ever crosses origins.
    """

    name = "token"

    def __init__(self, token: str, *, timeout: int = HTTP_TIMEOUT_SECONDS):
        self._token = token
        self._timeout = timeout

    def request(self, path: str) -> ApiResponse:
        from sprawl.security import safe_fetch

        url = f"{GITHUB_API_ROOT}/{path.lstrip('/')}"
        headers = dict(GITHUB_API_HEADERS)
        headers["Authorization"] = f"Bearer {self._token}"
        try:
            raw = safe_fetch(
                url, max_bytes=MAX_RESPONSE_BYTES, timeout=self._timeout, headers=headers
            )
        except urllib.error.HTTPError as exc:
            # An HTTPError *is* the response: its headers carry the rate-limit
            # budget, which is the whole reason the backoff loop needs them.
            response_headers = {}
            try:
                response_headers = {k.lower(): v for k, v in dict(exc.headers or {}).items()}
            except Exception:  # noqa: BLE001
                response_headers = {}
            return ApiResponse(
                status=int(getattr(exc, "code", 0) or 0),
                headers=response_headers,
                error=str(exc),
            )
        except (urllib.error.URLError, ValueError, OSError) as exc:
            return ApiResponse(status=0, error=str(exc))
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, ValueError) as exc:
            return ApiResponse(status=0, error=f"malformed JSON: {exc}")
        return ApiResponse(status=200, data=data)


class GhCliTransport:
    """REST via ``gh api -i``, following ``prs.py``'s ``_gh()`` pattern.

    ``-i`` (include response headers) is the difference from ``prs.py``: a bare
    ``gh api`` prints only the body and signals failure through an exit code
    and a human-readable stderr line, which is not enough to tell a 404 (stop,
    cache the absence) from a 403 rate limit (back off and retry) or to read
    ``x-ratelimit-remaining``. ``gh api`` has **no built-in backoff** — verified
    against its behaviour, and the reason the retry loop below exists.
    """

    name = "gh-cli"

    _STATUS_RE = re.compile(r"^HTTP/[\d.]+\s+(\d{3})")

    def __init__(self, *, timeout: int = GH_CLI_TIMEOUT_SECONDS):
        self._timeout = timeout

    def request(self, path: str) -> ApiResponse:
        command = shutil.which("gh") or "gh"
        try:
            proc = subprocess.run(  # noqa: S603 — argument list, never shell=True
                [command, "api", "-i", path.lstrip("/")],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=self._timeout,
            )
        except subprocess.TimeoutExpired:
            return ApiResponse(status=0, error="gh api timed out")
        except (OSError, subprocess.SubprocessError) as exc:
            return ApiResponse(status=0, error=str(exc))

        # Normalise CRLF first: gh emits the raw HTTP header block, so the
        # blank-line separator is "\r\n\r\n" on the wire and splitting on
        # "\n\n" alone leaves a stray "\r" that swallows the first body line
        # into the header map.
        stdout = (proc.stdout or "").replace("\r\n", "\n")
        head, _, body = stdout.partition("\n\n")
        status = 0
        headers: dict[str, str] = {}
        for index, line in enumerate(head.splitlines()):
            if index == 0:
                match = self._STATUS_RE.match(line.strip())
                if match:
                    status = int(match.group(1))
                continue
            key, sep, value = line.partition(":")
            if sep:
                headers[key.strip().lower()] = value.strip()
        if not status:
            return ApiResponse(
                status=0,
                error=(proc.stderr or "gh api produced no HTTP status").strip()[:300],
            )
        if len(body) > MAX_RESPONSE_BYTES:
            body = body[:MAX_RESPONSE_BYTES]
        if not (200 <= status < 300):
            return ApiResponse(status=status, headers=headers, error=(proc.stderr or "").strip()[:300])
        try:
            data = json.loads(body) if body.strip() else None
        except (json.JSONDecodeError, ValueError) as exc:
            return ApiResponse(status=0, headers=headers, error=f"malformed JSON: {exc}")
        return ApiResponse(status=status, data=data, headers=headers)


def default_transport():
    """The best available transport, or raise :class:`GitHubUnavailable`."""
    token = github_token()
    if token:
        return TokenTransport(token)
    if gh_cli_available():
        return GhCliTransport()
    raise GitHubUnavailable(
        "No GitHub credentials. Set GITHUB_TOKEN (or GH_TOKEN), or run "
        "`gh auth login` once — the `gh` CLI's stored token is used automatically."
    )


# ── client (caching + backoff) ───────────────────────────────────────────────


class GitHubClient:
    """Cached, rate-limit-aware, budget-capped REST reader.

    Three things happen on every :meth:`get`, in this order:

    1. **Cache.** ``cache.load_github_cache`` keyed by (repo, endpoint), which
       is the PRD's key. A hit costs nothing and is what makes a re-run free —
       and it is per *endpoint*, not per node, so the twenty nodes that share a
       commit share its one lookup too.
    2. **Budget.** A whole-run request cap. Exhausted → ``None`` and a
       ``budget_exhausted`` flag the caller turns into ``truncated``. This is
       the structural answer to "AVOID: unbounded API usage".
    3. **Backoff.** 403/429/5xx are retried with exponential backoff, honouring
       ``retry-after`` and ``x-ratelimit-reset`` when present and clamping the
       wait to :data:`MAX_BACKOFF_SECONDS`. A 404, 410 or 422 is *not*
       retried — each is a durable answer and is cached as one.

    ``sleep`` is injectable so the retry path is testable without wall-clock
    time; ``transport`` is injectable so it is testable without a network.
    """

    def __init__(
        self,
        *,
        root: str | Path = ".",
        transport=None,
        use_cache: bool = True,
        max_requests: int = DEFAULT_MAX_REQUESTS,
        sleep=time.sleep,
        max_attempts: int = MAX_ATTEMPTS,
    ):
        self.root = Path(root)
        self.transport = transport if transport is not None else default_transport()
        self.use_cache = use_cache
        self.max_requests = max(0, int(max_requests))
        self.max_attempts = max(1, int(max_attempts))
        self._sleep = sleep
        self.requests = 0
        self.cache_hits = 0
        self.budget_exhausted = False
        self.rate_limited = False
        self.rate_remaining: int | None = None

    # -- budget -------------------------------------------------------------

    @property
    def budget_left(self) -> int:
        return max(0, self.max_requests - self.requests)

    def _record_rate_headers(self, response: ApiResponse) -> None:
        raw = response.header("x-ratelimit-remaining")
        if raw.isdigit():
            self.rate_remaining = int(raw)

    def _retry_delay(self, response: ApiResponse, attempt: int) -> float:
        """Seconds to wait before the next attempt, clamped."""
        retry_after = response.header("retry-after")
        if retry_after.strip().isdigit():
            return min(float(retry_after.strip()), MAX_BACKOFF_SECONDS)
        remaining = response.header("x-ratelimit-remaining")
        reset = response.header("x-ratelimit-reset")
        if remaining.strip() == "0" and reset.strip().isdigit():
            wait = float(reset.strip()) - time.time()
            if wait > MAX_BACKOFF_SECONDS:
                # A primary-limit exhaustion is minutes-to-an-hour away. Do not
                # block; give up, let the run finish degraded, and resume from
                # cache next time.
                return -1.0
            return max(0.0, min(wait, MAX_BACKOFF_SECONDS))
        return min(BACKOFF_BASE_SECONDS * (2 ** attempt), MAX_BACKOFF_SECONDS)

    # -- the one entry point ------------------------------------------------

    def get(self, repo: str, endpoint: str) -> object | None:
        """GET ``/repos/{repo}/{endpoint}``-shaped *endpoint*; ``None`` on failure.

        *endpoint* is the full API path (``repos/o/n/pulls/1/reviews``). It is
        assembled by this module from validated segments and integers only —
        never from user text — which is why there is no escaping step here.
        """
        if self.use_cache:
            cached = self._cache_load(repo, endpoint)
            if cached is not None:
                self.cache_hits += 1
                status = int(cached.get("status") or 0)
                return cached.get("data") if 200 <= status < 300 else None

        if self.budget_left <= 0:
            self.budget_exhausted = True
            return None
        if self.rate_remaining is not None and self.rate_remaining <= RATE_LIMIT_RESERVE:
            self.rate_limited = True
            return None

        response = ApiResponse(status=0, error="not attempted")
        for attempt in range(self.max_attempts):
            if self.budget_left <= 0:
                self.budget_exhausted = True
                break
            self.requests += 1
            response = self.transport.request(endpoint)
            self._record_rate_headers(response)
            if response.ok:
                self._cache_save(repo, endpoint, response.status, response.data)
                return response.data
            if response.status in _DURABLE_ABSENCE_STATUSES:
                # A durable absence: a private/deleted issue, a fork with
                # issues disabled, or (422) a commit sha GitHub has never seen
                # — e.g. ``/commits/{sha}/pulls`` for a commit that exists
                # locally but has not been pushed to this remote yet. The sha
                # is immutable and the identifier will never resolve on a
                # retry, so this is cached exactly like a 404: asked once,
                # ever, rather than reissued on every future run.
                self._cache_save(repo, endpoint, response.status, None)
                return None
            if response.status not in _RETRY_STATUSES and response.status != 0:
                return None
            if attempt == self.max_attempts - 1:
                break
            delay = self._retry_delay(response, attempt)
            if delay < 0:
                self.rate_limited = True
                return None
            if delay:
                self._sleep(delay)
        if response.status in (403, 429):
            self.rate_limited = True
        return None

    # -- cache plumbing -----------------------------------------------------

    def _cache_load(self, repo: str, endpoint: str) -> dict | None:
        try:
            from sprawl.cache import load_github_cache

            return load_github_cache(repo, endpoint, self.root)
        except Exception:  # noqa: BLE001 — a cache miss must never be fatal
            return None

    def _cache_save(self, repo: str, endpoint: str, status: int, data: object) -> None:
        if not self.use_cache:
            return
        try:
            from sprawl.cache import save_github_cache

            save_github_cache(repo, endpoint, status, data, self.root)
        except Exception:  # noqa: BLE001 — a cache write must never be fatal
            pass


# ── progress manifest (resumability, T2.4) ───────────────────────────────────


class ProgressManifest:
    """Which nodes have already been GitHub-enriched, and at which commit.

    Lives beside the cache it complements
    (``sprawl-out/cache/github/_progress.json``). The two do different jobs
    and both are needed: the cache makes a repeated *request* free, the
    manifest makes a repeated *node* free — with a warm cache a re-run still
    walks every commit, opens every entry and re-parses every body, which on a
    25k-node graph is minutes of work to rediscover that nothing changed.

    The completion key is (node_id, newest sha in the bundle). Keying on the
    node alone would make a file that has since been committed to look done;
    including the head sha means new history re-excavates and unchanged history
    does not — the same content-addressed idea as the AST cache, and the hook
    M4's drift detection wants.
    """

    FILENAME = "_progress.json"
    VERSION = 1

    def __init__(self, root: str | Path = ".", *, repo: str = ""):
        self.root = Path(root)
        self.repo = repo
        self._entries: dict[str, dict] = {}
        self._dirty = False
        self._loaded = False

    @property
    def path(self) -> Path:
        from sprawl.cache import github_cache_dir

        return github_cache_dir(self.root) / self.FILENAME

    def load(self) -> "ProgressManifest":
        self._loaded = True
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            return self
        if not isinstance(payload, dict) or payload.get("version") != self.VERSION:
            return self
        # A manifest written against a different repo describes different PRs;
        # treat it as absent rather than trusting it.
        if self.repo and payload.get("repo") and payload["repo"] != self.repo:
            return self
        entries = payload.get("nodes")
        if isinstance(entries, dict):
            self._entries = {str(k): v for k, v in entries.items() if isinstance(v, dict)}
        return self

    def entry(self, node_id: object) -> dict | None:
        """The stored record for *node_id*, or ``None``."""
        if not self._loaded:
            self.load()
        found = self._entries.get(str(node_id or ""))
        return dict(found) if isinstance(found, dict) else None

    def is_done(self, node_id: object, head_sha: object = None) -> bool:
        if not self._loaded:
            self.load()
        entry = self._entries.get(str(node_id or ""))
        if not entry:
            return False
        if head_sha is None:
            return True
        return str(entry.get("head_sha") or "") == str(head_sha).lower()

    def mark_done(self, node_id: object, head_sha: object = None, **extra) -> None:
        if not self._loaded:
            self.load()
        entry = {"at": time.time(), "head_sha": str(head_sha or "").lower()}
        for key, value in extra.items():
            if isinstance(value, (int, float, str, bool)) or value is None:
                entry[key] = value
        self._entries[str(node_id or "")] = entry
        self._dirty = True

    def save(self, *, force: bool = False) -> None:
        """Write the manifest. Never raises — losing it only costs a re-walk."""
        if not (self._dirty or force):
            return
        try:
            from sprawl.paths import write_json_atomic

            write_json_atomic(
                self.path,
                {"version": self.VERSION, "repo": self.repo, "nodes": self._entries},
                indent=1,
            )
            self._dirty = False
        except Exception:  # noqa: BLE001 — best-effort progress marker
            pass

    def __len__(self) -> int:  # pragma: no cover - trivial
        if not self._loaded:
            self.load()
        return len(self._entries)


# ── payload → dataclass ──────────────────────────────────────────────────────


def _labels(payload: object) -> list[str]:
    names: list[str] = []
    if isinstance(payload, list):
        for item in payload[:MAX_LABELS_PER_ISSUE]:
            if isinstance(item, dict):
                name = _one_line(item.get("name"), 60)
            else:
                name = _one_line(item, 60)
            if name:
                names.append(name)
    return names


def _login(payload: object) -> str:
    if isinstance(payload, dict):
        return _one_line(payload.get("login"), 80)
    return ""


def _pull_from_payload(payload: dict, default_repo: str) -> PullRequest | None:
    if not isinstance(payload, dict):
        return None
    try:
        number = int(payload.get("number"))
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    base = payload.get("base") if isinstance(payload.get("base"), dict) else {}
    base_repo = base.get("repo") if isinstance(base.get("repo"), dict) else {}
    repo = _one_line(base_repo.get("full_name"), 220) or default_repo
    return PullRequest(
        number=number,
        repo=repo,
        title=_one_line(payload.get("title")),
        body=_body_text(payload.get("body"), MAX_BODY_CHARS),
        state=_one_line(payload.get("state"), 24),
        merged=bool(payload.get("merged_at")) or bool(payload.get("merged")),
        author=_login(payload.get("user")),
        url=_one_line(payload.get("html_url"), 300),
        merged_at=_one_line(payload.get("merged_at"), 40),
        labels=_labels(payload.get("labels")),
    )


def _issue_from_payload(payload: dict, number: int, closes: bool) -> LinkedIssue | None:
    if not isinstance(payload, dict):
        return None
    return LinkedIssue(
        number=int(payload.get("number") or number),
        title=_one_line(payload.get("title")),
        body=_body_text(payload.get("body"), MAX_BODY_CHARS),
        state=_one_line(payload.get("state"), 24),
        labels=_labels(payload.get("labels")),
        url=_one_line(payload.get("html_url"), 300),
        closes=closes,
        is_pull_request=isinstance(payload.get("pull_request"), dict),
    )


# ── the enricher ─────────────────────────────────────────────────────────────


class GitHubEnricher:
    """Turns a :class:`~sprawl.excavate.HistoryBundle` into a :class:`GitHubBundle`.

    One instance per run, shared across every node: the client's cache, request
    budget and rate-limit state are all per-run concerns, and the commit→PR map
    is heavily shared between nodes in the same directory.
    """

    def __init__(
        self,
        repo: GitHubRepo | str,
        *,
        root: str | Path = ".",
        client: GitHubClient | None = None,
        max_commits: int = MAX_COMMITS_MAPPED,
        max_prs: int = MAX_PRS_PER_BUNDLE,
        max_issues: int = MAX_ISSUES_PER_BUNDLE,
        fetch_comments: bool = True,
        fetch_issues: bool = True,
    ):
        if isinstance(repo, GitHubRepo):
            self.repo = repo
        else:
            owner, _, name = str(repo).partition("/")
            if not _SEGMENT_RE.match(owner) or not _SEGMENT_RE.match(name):
                raise ValueError(f"not a valid owner/name repo: {repo!r}")
            self.repo = GitHubRepo(owner, name)
        self.root = Path(root)
        self.client = client if client is not None else GitHubClient(root=self.root)
        self.max_commits = max(0, int(max_commits))
        self.max_prs = max(0, int(max_prs))
        self.max_issues = max(0, int(max_issues))
        self.fetch_comments = fetch_comments
        self.fetch_issues = fetch_issues
        # Per-run memo tables. The cache already makes a repeat request free;
        # these make it free *and* parse-free, which matters at graph scale.
        self._pull_details: dict[tuple[str, int], PullRequest] = {}
        self._issues: dict[tuple[str, int], LinkedIssue | None] = {}
        self._canonical_repo: str | None = None

    # -- repo resolution ----------------------------------------------------

    def canonical_repo(self) -> str:
        """Where PR/issue *detail* lives for this remote.

        Forks are the case that forces this, and it is not hypothetical: this
        very repository's only remote points at a fork whose ``/issues/{n}``
        and ``/pulls/{n}/...`` endpoints all return 404 (a fork has issues
        disabled and does not serve the parent's PRs), while
        ``/commits/{sha}/pulls`` *does* answer for it, because that endpoint
        searches the whole fork network. Resolving the parent once — one cached
        request — is what turns "this repo has no GitHub signal" into the real
        answer.
        """
        if self._canonical_repo is not None:
            return self._canonical_repo
        self._canonical_repo = self.repo.full_name
        payload = self.client.get(self.repo.full_name, f"repos/{self.repo.full_name}")
        if isinstance(payload, dict) and payload.get("fork"):
            parent = payload.get("parent")
            if isinstance(parent, dict):
                full = str(parent.get("full_name") or "")
                owner, _, name = full.partition("/")
                if _SEGMENT_RE.match(owner) and _SEGMENT_RE.match(name):
                    self._canonical_repo = full
        return self._canonical_repo

    # -- steps --------------------------------------------------------------

    def pulls_for_sha(self, sha: str) -> list[PullRequest]:
        """PRs associated with *sha* — the REST endpoint the PRD names."""
        clean = str(sha or "").strip().lower()
        if not re.match(r"^[0-9a-f]{7,40}$", clean):
            return []
        payload = self.client.get(
            self.repo.full_name,
            f"repos/{self.repo.full_name}/commits/{clean}/pulls?per_page={API_PER_PAGE}",
        )
        if not isinstance(payload, list):
            return []
        pulls: list[PullRequest] = []
        for item in payload[:API_PER_PAGE]:
            pull = _pull_from_payload(item, self.repo.full_name)
            if pull is not None:
                pulls.append(pull)
        return pulls

    def pr_comments(self, repo: str, number: int) -> list[ReviewComment]:
        """Review verdicts, inline review notes and conversation comments.

        Three endpoints because GitHub genuinely stores them in three places,
        and dropping any one loses a distinct kind of signal: ``/reviews`` has
        the approve/request-changes verdict and its summary prose,
        ``/pulls/{n}/comments`` has the line-anchored objections, and
        ``/issues/{n}/comments`` has the conversation (this repo's merge notes
        live there and nowhere else).
        """
        comments: list[ReviewComment] = []
        query = f"per_page={API_PER_PAGE}"

        reviews = self.client.get(repo, f"repos/{repo}/pulls/{number}/reviews?{query}")
        if isinstance(reviews, list):
            for item in reviews:
                if not isinstance(item, dict):
                    continue
                body = _body_text(item.get("body"), MAX_COMMENT_CHARS)
                state = _one_line(item.get("state"), 32)
                # A bare APPROVED with no prose is a rubber stamp; it says
                # nothing about why the code is the way it is.
                if not body and state.upper() in ("APPROVED", "COMMENTED", ""):
                    continue
                comments.append(
                    ReviewComment(_login(item.get("user")), body, "review", state=state)
                )

        inline = self.client.get(repo, f"repos/{repo}/pulls/{number}/comments?{query}")
        if isinstance(inline, list):
            for item in inline:
                if not isinstance(item, dict):
                    continue
                body = _body_text(item.get("body"), MAX_COMMENT_CHARS)
                if not body:
                    continue
                comments.append(
                    ReviewComment(
                        _login(item.get("user")),
                        body,
                        "review-comment",
                        path=_one_line(item.get("path"), 200),
                    )
                )

        thread = self.client.get(repo, f"repos/{repo}/issues/{number}/comments?{query}")
        if isinstance(thread, list):
            for item in thread:
                if not isinstance(item, dict):
                    continue
                body = _body_text(item.get("body"), MAX_COMMENT_CHARS)
                if not body:
                    continue
                comments.append(
                    ReviewComment(_login(item.get("user")), body, "conversation")
                )

        return comments[:MAX_COMMENTS_PER_PR]

    def issue(self, repo: str, number: int, *, closes: bool = False) -> LinkedIssue | None:
        """One referenced issue, or ``None`` if it does not resolve.

        GitHub serves pull requests from ``/issues/{n}`` too, and that is
        useful rather than a nuisance: a commit that says ``follow-up to #1668``
        is pointing at whatever 1668 is, and either answer is real history.
        """
        key = (repo, int(number))
        if key in self._issues:
            found = self._issues[key]
            if found is not None and closes and not found.closes:
                found.closes = True
            return found
        payload = self.client.get(repo, f"repos/{repo}/issues/{int(number)}")
        issue = _issue_from_payload(payload, int(number), closes) if isinstance(payload, dict) else None
        self._issues[key] = issue
        return issue

    def pull_detail(self, pull: PullRequest) -> PullRequest:
        """*pull* with its comments and linked issues attached (memoised)."""
        repo = pull.repo or self.canonical_repo()
        key = (repo, pull.number)
        cached = self._pull_details.get(key)
        if cached is not None:
            return cached
        detailed = PullRequest(
            number=pull.number, repo=repo, title=pull.title, body=pull.body,
            state=pull.state, merged=pull.merged, author=pull.author, url=pull.url,
            merged_at=pull.merged_at, labels=list(pull.labels),
        )
        if self.fetch_comments:
            detailed.comments = self.pr_comments(repo, pull.number)
        if self.fetch_issues:
            for ref in parse_issue_refs(f"{pull.title}\n{pull.body}", repo=repo):
                if ref.repo:  # a different repository — not this repo's history
                    continue
                if ref.number == pull.number:
                    continue
                issue = self.issue(repo, ref.number, closes=ref.closes)
                if issue is not None:
                    detailed.issues.append(issue)
        self._pull_details[key] = detailed
        return detailed

    # -- the entry point ----------------------------------------------------

    def enrich(self, bundle) -> GitHubBundle:
        """Walk *bundle*'s commits into a :class:`GitHubBundle`. Never raises."""
        result = GitHubBundle(repo=self.repo.full_name)
        commits = list(getattr(bundle, "commits", None) or ())[: self.max_commits]
        if not commits:
            result.error = "no commits to map"
            return result

        try:
            self._enrich(commits, result)
        except Exception as exc:  # noqa: BLE001 — enrichment is best-effort
            result.error = f"{type(exc).__name__}: {exc}"
        result.requests = self.client.requests
        result.cache_hits = self.client.cache_hits
        if self.client.budget_exhausted or self.client.rate_limited:
            result.truncated = True
        return result

    def _enrich(self, commits, result: GitHubBundle) -> None:
        by_number: dict[tuple[str, int], PullRequest] = {}
        canonical = self.canonical_repo()

        for commit in commits:
            sha = str(getattr(commit, "sha", "") or "").lower()
            if not sha:
                continue
            result.commits_mapped += 1
            numbers: list[int] = []
            for pull in self.pulls_for_sha(sha):
                key = (pull.repo or canonical, pull.number)
                existing = by_number.get(key)
                if existing is None:
                    if len(by_number) >= self.max_prs:
                        result.truncated = True
                        continue
                    by_number[key] = pull
                    existing = pull
                if sha not in existing.commits:
                    existing.commits.append(sha)
                numbers.append(pull.number)
            if numbers:
                result.commit_prs[sha] = numbers
            if self.client.budget_exhausted or self.client.rate_limited:
                result.truncated = True
                break

        for pull in by_number.values():
            detailed = self.pull_detail(pull)
            detailed.commits = list(pull.commits)
            result.pulls.append(detailed)

        # Issues referenced straight from commit messages, which is how a repo
        # with no PR culture still carries a problem statement — and how this
        # repo's own history does it ("fix(build): ... (#2032)").
        seen: dict[int, LinkedIssue] = {}
        for pull in result.pulls:
            for issue in pull.issues:
                seen.setdefault(issue.number, issue)
        if self.fetch_issues:
            # A commit subject ends in "(#1357)" far more often than not, and
            # 1357 is the PR that merged it — already fetched, in full, above.
            # Re-listing it as a "linked issue" would double every PR in the
            # bundle and burn a request doing it.
            already = {p.number for p in result.pulls}
            for commit in commits:
                if len(seen) >= self.max_issues:
                    result.truncated = True
                    break
                for ref in parse_issue_refs(getattr(commit, "message", ""), repo=canonical):
                    if ref.repo or ref.number in seen or ref.number in already:
                        continue
                    if len(seen) >= self.max_issues:
                        break
                    issue = self.issue(canonical, ref.number, closes=ref.closes)
                    if issue is not None:
                        seen[issue.number] = issue
                if self.client.budget_exhausted or self.client.rate_limited:
                    result.truncated = True
                    break
        result.issues = [seen[n] for n in sorted(seen)]


# ── deterministic node attributes (the `--github --no-llm` path) ─────────────


def github_intent_attrs(bundle) -> dict:
    """PRD M2.2 node attributes derivable from GitHub data with **no LLM**.

    This is what makes ``--github --no-llm`` produce something rather than
    warming a cache: for every commit the deterministic scar classifier already
    flags (``excavate.is_scar_commit``) that maps to a PR, the PR's own title —
    or, better, the title of the issue that PR closes — becomes a ``scars[]``
    entry carrying its real ``pr`` number.

    Why the closing issue's title wins when there is one: a PR title says what
    was *changed* ("per-method receiver typing"), an issue title says what was
    *wrong* ("cross-method name reuse drops true call edges"), and the second is
    the scar. Both are quoted verbatim from a human-written field, so the
    confidence is ``EXTRACTED`` by the PRD's own definition — this path never
    paraphrases and therefore cannot hallucinate.

    Returns ``{}`` when nothing qualifies, so the caller can ``node.update()``
    unconditionally and additivity holds.
    """
    from sprawl.excavate import GENERATED_BY_DETERMINISTIC, is_scar_commit

    github = getattr(bundle, "github", None)
    commits = list(getattr(bundle, "commits", None) or ())
    if github is None or not commits or not getattr(github, "pulls", None):
        return {}

    pulls_by_number = {p.number: p for p in github.pulls}
    scars: list[dict] = []
    seen_prs: set[int] = set()
    for commit in commits:
        sha = str(getattr(commit, "sha", "") or "").lower()
        message = str(getattr(commit, "message", "") or "")
        numbers = github.commit_prs.get(sha) or []
        if not numbers:
            continue
        pull = pulls_by_number.get(numbers[0])
        if pull is None or pull.number in seen_prs:
            continue
        # The PR title is evidence too: a commit subject of "wip" under a PR
        # titled "fix crash on empty graph" is a scar, and the commit-only
        # classifier cannot see that. Finding C, mechanised.
        if not (is_scar_commit(message) or is_scar_commit(pull.title)):
            continue
        closing = next((i for i in pull.issues if i.closes and i.title), None)
        source = closing or next((i for i in pull.issues if i.title), None)
        desc = (source.title if source else "") or pull.title
        if not desc:
            continue
        seen_prs.add(pull.number)
        scars.append(
            {
                "desc": desc,
                "commit": sha,
                "pr": pull.number,
                # A2/A5 (26-08-22 regen2 audit): the fork this repo's own
                # remote points at is not where `pull` actually lives when
                # `canonical_repo()` resolved a parent — `_pull_from_payload`
                # already reads the PR's real base repo off the API payload
                # (falling back to the target's own full_name only when the
                # payload lacks one), so `pull.repo` is the correct base for
                # a PR link even when it differs from the repo under
                # narration. Carried through so a rendered "PR #N" link is
                # never built against the wrong org.
                "pr_repo": pull.repo,
                "date": sanitize_label(str(getattr(commit, "date", "") or "")) or None,
                "confidence": "EXTRACTED",
            }
        )

    if not scars:
        return {}
    from sprawl.distill import MAX_SCARS, SUMMARY_VERSION

    return {
        "scars": scars[:MAX_SCARS],
        "generated_by": GENERATED_BY_DETERMINISTIC,
        "summary_version": SUMMARY_VERSION,
        "source_confidence": "EXTRACTED",
        "excavated_at_commit": str(getattr(commits[0], "sha", "") or "").lower() or None,
    }
