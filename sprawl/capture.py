"""Commit-time forward capture of agent-session context (PRD M6, T6.1/T6.2).

Everything else in sprawl looks backwards: `excavate` mines the intent that git
history already recorded, `biography` narrates it. This module is the only path
that writes *new* intent, and it writes it at the one moment the intent is still
in the room — the commit.

What it captures is deliberately narrow, because the alternative is a lie. A
commit knows three things about the session that produced it: what the author
was asked to do, what they decided, and what constrained the decision. Those are
the three fields, and they come from two deterministic sources:

* **A session note** at ``sprawl-out/.sprawl_session.md`` — the outbox an agent
  (or a person) writes during the session, in whatever order the work happened.
  It is *consumed* by the capture: its content moves into the memory doc, and
  the outbox is emptied so the next commit does not re-file the same context.
* **The commit message** — its subject, and any ``Asked:``/``Decided:``/
  ``Constraint:``/``Why:`` trailer or ``## Asked``-style section in its body.

Both are parsed with regexes and nothing else. Forward capture is on the no-LLM
side of the PRD's hard rule: a git hook that phoned an API on every commit would
be an unacceptable thing to install, and there is nothing here a model is needed
for — the human already wrote the prose.

**Nothing reaches disk unredacted** (PRD M6 "AVOID: capturing secrets"). Every
captured field goes through :func:`sprawl.security.redact_secrets` and then
:func:`sprawl.security.sanitize_label`, per line, under a size cap. Commit
messages and scratch notes are exactly where a pasted token ends up, and a
memory doc is committed, shared and later read back into answers, so a leak here
propagates further than the one in the terminal scrollback it came from.

**Storage: memory-dir only (DECIDE-3).** The note is written to
``sprawl-out/memory/`` in the same doc format :mod:`sprawl.reflect` already
reads, tagged ``generated_by: "captured"`` so mined and captured provenance stay
distinguishable (5W D7). Mirroring to ``git notes`` is portable and
team-shareable, and it is *off by default*: it writes into the repository's
object database, which is not a side effect a post-commit hook should have
without being asked. Turn it on per-repo with ``sprawl capture --git-notes on``.

The whole pass is opt-in, the same shape as M4's drift pass: hook-driven capture
runs only when ``sprawl-out/.sprawl_capture`` exists (``sprawl capture --hook
on``) or ``SPRAWL_CAPTURE=1`` is set.
"""

from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

from sprawl.ingest import _yaml_str
from sprawl.security import find_secrets, redact_secrets, sanitize_label

#: The agent's outbox: free-form session context, read and emptied at capture.
#: Lives inside the output directory because that is the only place sprawl is
#: allowed to have side effects.
SESSION_FILE_NAME = ".sprawl_session.md"

#: Marker file that turns hook-driven capture on for a repo, mirroring M4's
#: ``.sprawl_drift``. A git hook has no command line, so a file is the only
#: durable per-repo opt-in.
CAPTURE_HOOK_MARKER = ".sprawl_capture"

#: DECIDE-3: the git-notes mirror is opt-in, and its own marker file is what
#: turns it on for hook-driven captures.
GIT_NOTES_MARKER = ".sprawl_capture_notes"

#: The ref the mirror writes to. Namespaced so it cannot collide with the
#: default ``refs/notes/commits`` that `git notes` uses without a --ref.
GIT_NOTES_REF = "refs/notes/sprawl"

#: Provenance tag (5W D7). ``mined`` is what excavation writes; this is the
#: other half of the same distinction.
GENERATED_BY_CAPTURED = "captured"

# ── size caps ────────────────────────────────────────────────────────────────
# Captured text is external input. Every one of these is a hard bound, not a
# heuristic: a runaway session note or a commit message with a pasted stack
# trace must not turn into a megabyte in sprawl-out/memory/, where it would be
# committed and then re-read by every `ask`.

MAX_FIELD_CHARS = 4000       #: per field (asked / decided)
MAX_CONSTRAINTS = 20         #: constraint bullets kept
MAX_CONSTRAINT_CHARS = 400   #: per constraint bullet
MAX_SOURCE_NODES = 25        #: changed files recorded as source_nodes
MAX_SESSION_BYTES = 256 * 1024  #: session file read cap
MAX_QUESTION_CHARS = 240     #: the frontmatter `question:` scalar

_FIELD_KEYS = ("asked", "decided", "constraints")


# ─────────────────────────────────────────────────────────────────────────────
# sanitisation (T6.2)
# ─────────────────────────────────────────────────────────────────────────────


def sanitize_captured(text: str | None, *, max_chars: int = MAX_FIELD_CHARS) -> str:
    """Redact, sanitise and bound one block of captured text.

    Order matters and is not interchangeable. Redaction runs **first**, on the
    raw text: ``sanitize_label`` strips control characters, and a token split
    across a soft line break would be reassembled into something the secret
    rules no longer recognise if it ran the other way round.

    ``sanitize_label`` is then applied **per line** rather than to the whole
    block. It exists to sanitise a node label — it deletes every control
    character (newlines included) and caps at 256 characters — so applying it to
    a paragraph would collapse it to a single 256-character run. Per line it
    does exactly what is wanted here: tabs, NULs and escape sequences go, the
    author's paragraph breaks stay, and no single line can be used as an
    unbounded sink.
    """
    if not text:
        return ""
    redacted = redact_secrets(str(text))
    lines = [sanitize_label(line) for line in redacted.splitlines()]
    # Collapse runs of blank lines; a captured note is prose, not a spacer.
    out: list[str] = []
    for line in lines:
        if not line.strip() and (not out or not out[-1].strip()):
            continue
        out.append(line.rstrip())
    body = "\n".join(out).strip()
    if len(body) > max_chars:
        body = body[:max_chars].rstrip() + "\n[...]"
    return body


def _sanitize_one_line(text: str | None, *, max_chars: int) -> str:
    """A single-line variant for scalars that land in YAML frontmatter."""
    cleaned = sanitize_captured(text, max_chars=max_chars)
    collapsed = re.sub(r"\s+", " ", cleaned).strip()
    return collapsed[:max_chars]


# ─────────────────────────────────────────────────────────────────────────────
# parsing session context / commit messages
# ─────────────────────────────────────────────────────────────────────────────

#: ``## Decided`` and friends. Accepts the synonyms a person actually writes,
#: because a capture that only understands one spelling captures nothing.
_SECTION_ALIASES: dict[str, str] = {
    "asked": "asked",
    "ask": "asked",
    "question": "asked",
    "task": "asked",
    "goal": "asked",
    "decided": "decided",
    "decision": "decided",
    "decisions": "decided",
    "did": "decided",
    "why": "decided",
    "rationale": "decided",
    "constraint": "constraints",
    "constraints": "constraints",
    "limits": "constraints",
    "gotcha": "constraints",
    "gotchas": "constraints",
}

_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
_TRAILER_RE = re.compile(r"^\s{0,3}([A-Za-z][A-Za-z -]{1,30}?)\s*:\s*(.*)$")
_BULLET_RE = re.compile(r"^\s*[-*+]\s+(.*)$")


def _alias(word: str) -> str | None:
    return _SECTION_ALIASES.get(re.sub(r"[^a-z]", "", word.lower()))


def parse_context(text: str, *, include_preamble: bool = True) -> dict[str, Any]:
    """Pull ``asked`` / ``decided`` / ``constraints`` out of free-form markdown.

    Two syntaxes, both common in the wild and both cheap to recognise:

    * **Sections** — ``## Decided`` … until the next heading.
    * **Trailers** — ``Decided: kept the union merge driver``, git's own
      convention for structured commit metadata, one line each.

    Everything under a ``constraints`` heading becomes one entry per bullet (or
    per line, when the author did not use bullets).

    ``include_preamble`` decides what happens to text that matches neither
    syntax, and the two callers genuinely want different answers. In a **session
    note** the whole file was written to be captured, so unlabelled prose is
    real content and becomes ``decided`` — dropping it would discard the only
    thing most notes contain. In a **commit message** it is not: the body is
    already in git, `sprawl excavate` already mines it, and treating every
    bodied commit as session context would file one content-free note per
    commit, which is precisely what :func:`has_context` exists to prevent.

    Returns a dict with the three keys; missing ones are ``""`` / ``[]``.
    """
    asked: list[str] = []
    decided: list[str] = []
    constraints: list[str] = []
    preamble: list[str] = []

    current: str | None = None
    for raw in (text or "").splitlines():
        heading = _HEADING_RE.match(raw)
        if heading:
            current = _alias(heading.group(1))
            continue
        if current is None:
            trailer = _TRAILER_RE.match(raw)
            if trailer:
                key = _alias(trailer.group(1))
                value = trailer.group(2).strip()
                if key and value:
                    if key == "constraints":
                        constraints.append(value)
                    elif key == "asked":
                        asked.append(value)
                    else:
                        decided.append(value)
                    continue
            if raw.strip():
                preamble.append(raw.rstrip())
            elif preamble:
                preamble.append("")
            continue
        if current == "constraints":
            bullet = _BULLET_RE.match(raw)
            if bullet and bullet.group(1).strip():
                constraints.append(bullet.group(1).strip())
            elif raw.strip():
                constraints.append(raw.strip())
        elif current == "asked":
            asked.append(raw.rstrip())
        elif current == "decided":
            decided.append(raw.rstrip())

    if not include_preamble:
        preamble = []
    if preamble and not decided:
        decided = preamble
    elif preamble:
        # A note with both a preamble and a Decided section keeps both, the
        # preamble first — it is the earlier, more general statement.
        decided = [*preamble, "", *decided]

    return {
        "asked": "\n".join(asked).strip(),
        "decided": "\n".join(decided).strip(),
        "constraints": [c for c in (c.strip() for c in constraints) if c],
    }


def parse_commit_message(message: str) -> dict[str, Any]:
    """``{subject, asked, decided, constraints}`` for a commit message.

    The subject line is never parsed for trailers (a conventional-commit subject
    is ``feat(x): y``, which the trailer regex would happily misread as an
    ``x``-keyed trailer); it is returned separately and used as the note's title
    and as the fallback ``question``.
    """
    text = (message or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    subject = lines[0].strip() if lines else ""
    body = "\n".join(lines[1:])
    parsed = parse_context(body, include_preamble=False)
    parsed["subject"] = subject
    return parsed


def merge_context(*contexts: dict[str, Any]) -> dict[str, Any]:
    """Combine parsed contexts, earlier ones winning on the scalar fields.

    The session note is passed first because it is the richer source: it was
    written while the work happened, whereas the commit message was written
    after it. Constraints are unioned rather than overridden — a constraint
    recorded in either place is still a constraint — and de-duplicated with
    order preserved.
    """
    out: dict[str, Any] = {"asked": "", "decided": "", "constraints": []}
    seen: set[str] = set()
    for ctx in contexts:
        for key in ("asked", "decided"):
            if not out[key] and str(ctx.get(key) or "").strip():
                out[key] = str(ctx[key]).strip()
        for item in ctx.get("constraints") or []:
            if item not in seen:
                seen.add(item)
                out["constraints"].append(item)
    return out


def _session_consumed(session: dict[str, Any], merged: dict[str, Any]) -> bool:
    """Did anything from the session note actually survive into the merged context?

    The outbox is emptied after a capture so the next commit does not re-file
    it, and "it was non-empty" is *not* a safe test for that. When explicit
    ``--asked``/``--decided`` arguments are passed, :func:`merge_context` gives
    them precedence and the session note's own fields are dropped — deleting the
    file at that point would silently destroy session context that was never
    written down anywhere else. So the delete is conditional on at least one of
    the note's fields reaching the note that was written.
    """
    if not session:
        return False
    for key in ("asked", "decided"):
        value = str(session.get(key) or "").strip()
        if value and str(merged.get(key) or "").strip() == value:
            return True
    return bool(set(session.get("constraints") or []) & set(merged.get("constraints") or []))


def has_context(context: dict[str, Any]) -> bool:
    """Whether there is anything worth filing.

    The gate that stops the hook turning every commit into a memory doc. A
    subject line alone is not session context — it is already in git — so a
    capture with no ``asked``, no ``decided`` and no constraints is skipped.
    """
    return bool(
        str(context.get("asked") or "").strip()
        or str(context.get("decided") or "").strip()
        or (context.get("constraints") or [])
    )


# ─────────────────────────────────────────────────────────────────────────────
# the note
# ─────────────────────────────────────────────────────────────────────────────


def build_capture_note(
    *,
    context: dict[str, Any],
    subject: str = "",
    commit: str = "",
    changed_files: Sequence[str] = (),
    now: datetime | None = None,
    query_type: str = "session",
) -> tuple[str, list[str]]:
    """Render the memory doc, and report the credential kinds redacted from it.

    The frontmatter is the subset :func:`sprawl.reflect.parse_memory_doc` reads,
    so a captured note aggregates alongside a saved Q&A result without reflect
    needing to know it exists. It deliberately carries **no ``outcome``**:
    capture records what happened, not whether it worked, and inventing a
    ``useful`` here would put a signal into the ranking loop that nobody voted
    for. The outcome arrives later, from `sprawl save-result`.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    # Redact before anything is measured or written — including the fields that
    # only ever appear in the body.
    raw_parts = [
        str(context.get("asked") or ""),
        str(context.get("decided") or ""),
        *(str(c) for c in (context.get("constraints") or [])),
        subject,
    ]
    kinds: list[str] = []
    for part in raw_parts:
        for kind in find_secrets(part):
            if kind not in kinds:
                kinds.append(kind)

    asked = sanitize_captured(context.get("asked"))
    decided = sanitize_captured(context.get("decided"))
    constraints = [
        sanitize_captured(c, max_chars=MAX_CONSTRAINT_CHARS)
        for c in (context.get("constraints") or [])[:MAX_CONSTRAINTS]
    ]
    constraints = [c for c in constraints if c]
    clean_subject = _sanitize_one_line(subject, max_chars=MAX_QUESTION_CHARS)

    # `question` is what reflect keys dead ends and corrections on, so it has to
    # be one line and it has to be the most question-shaped thing available.
    question = _sanitize_one_line(asked, max_chars=MAX_QUESTION_CHARS) or clean_subject
    files = [
        sanitize_label(str(f)) for f in list(changed_files)[:MAX_SOURCE_NODES] if str(f).strip()
    ]
    commit_id = re.sub(r"[^0-9a-fA-F]", "", str(commit or ""))[:40]

    front = [
        "---",
        f'type: "{query_type}"',
        f'date: "{now.isoformat()}"',
        f'question: "{_yaml_str(question)}"',
        'contributor: "sprawl"',
        f'generated_by: "{GENERATED_BY_CAPTURED}"',
    ]
    if commit_id:
        front.append(f'commit: "{commit_id}"')
    if files:
        front.append("source_nodes: [" + ", ".join(f'"{_yaml_str(f)}"' for f in files) + "]")
    front.append("---")

    body: list[str] = ["", f"# Session: {clean_subject or question or commit_id or 'capture'}", ""]
    if asked:
        body += ["## Asked", "", asked, ""]
    if decided:
        body += ["## Decided", "", decided, ""]
    if constraints:
        body += ["## Constraints", ""] + [f"- {c}" for c in constraints] + [""]
    if files:
        body += ["## Changed files", ""] + [f"- {f}" for f in files] + [""]
    if kinds:
        # Say that something was removed, never what it was. A reader needs to
        # know the note is incomplete; nobody needs the secret back.
        body += [
            "## Redactions",
            "",
            f"- {len(kinds)} credential pattern(s) removed before writing: "
            + ", ".join(sorted(kinds)),
            "",
        ]

    return "\n".join(front + body).rstrip("\n") + "\n", kinds


# ─────────────────────────────────────────────────────────────────────────────
# git plumbing
# ─────────────────────────────────────────────────────────────────────────────


def _git(root: Path, *args: str, stdin: str | None = None) -> str | None:
    """Run git in *root*, returning stdout, or None if it failed at all.

    Best-effort by design: capture is a convenience that rides on a post-commit
    hook, and there is no failure here worth breaking a commit over.
    """
    kwargs: dict[str, Any] = {"input": stdin} if stdin is not None else {
        "stdin": subprocess.DEVNULL}
    try:
        proc = subprocess.run(  # noqa: S603 - argument list, never shell=True
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
            **kwargs,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def commit_info(root: Path, commit: str = "HEAD") -> dict[str, Any]:
    """``{sha, message, changed_files}`` for *commit*, empty on any git failure."""
    sha = (_git(root, "rev-parse", commit) or "").strip()
    if not sha:
        return {"sha": "", "message": "", "changed_files": []}
    message = _git(root, "log", "-1", "--format=%B", sha) or ""
    # `show --name-only` handles the root commit, which has no `sha~1`.
    raw = _git(root, "show", "--pretty=format:", "--name-only", sha) or ""
    changed = [line.strip() for line in raw.splitlines() if line.strip()]
    return {"sha": sha, "message": message, "changed_files": changed}


def mirror_to_git_notes(
    root: Path, sha: str, note_text: str, *, ref: str = GIT_NOTES_REF
) -> bool:
    """Attach *note_text* to *sha* under *ref*. Opt-in half of DECIDE-3.

    ``-f`` so a re-capture of the same commit replaces rather than errors. The
    return value is whether git accepted it; a failure is reported, never
    raised — the memory doc is the durable artifact and the mirror is a copy.
    """
    if not sha or not note_text:
        return False
    return _git(root, "notes", "--ref", ref, "add", "-f", "-F", "-", sha,
                stdin=note_text) is not None


# ─────────────────────────────────────────────────────────────────────────────
# orchestration
# ─────────────────────────────────────────────────────────────────────────────


def capture_enabled(out_dir: Path) -> bool:
    """Whether hook-driven capture is on for this repo (marker file or env)."""
    if os.environ.get("SPRAWL_CAPTURE", "").lower() in ("1", "true", "yes"):
        return True
    return (Path(out_dir) / CAPTURE_HOOK_MARKER).exists()


def git_notes_enabled(out_dir: Path) -> bool:
    """Whether the git-notes mirror is on. Off unless explicitly turned on."""
    if os.environ.get("SPRAWL_CAPTURE_GIT_NOTES", "").lower() in ("1", "true", "yes"):
        return True
    return (Path(out_dir) / GIT_NOTES_MARKER).exists()


def read_session_file(path: Path) -> str:
    """Read the agent's outbox, bounded. Missing/unreadable -> ''."""
    try:
        if not path.is_file() or path.stat().st_size > MAX_SESSION_BYTES:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _existing_note_for_commit(memory_dir: Path, sha: str) -> Path | None:
    """The already-filed capture for *sha*, if any.

    Idempotence matters because the post-commit hook can fire more than once for
    one commit (a re-run, a hook installed in two places), and a duplicated note
    would double that commit's weight in every reflect aggregate downstream.
    """
    if not sha:
        return None
    needle = f'commit: "{sha}"'
    try:
        paths = sorted(Path(memory_dir).glob("capture_*.md"))
    except OSError:
        return None
    for path in paths:
        try:
            head = path.read_text(encoding="utf-8", errors="replace")[:1024]
        except OSError:
            continue
        if needle in head:
            return path
    return None


def _unique_path(memory_dir: Path, stem: str) -> Path:
    path = memory_dir / f"{stem}.md"
    counter = 1
    while path.exists():
        path = memory_dir / f"{stem}_{counter}.md"
        counter += 1
    return path


class CaptureResult:
    """What one capture did — path written, secrets removed, mirror status."""

    __slots__ = ("path", "redacted", "mirrored", "skipped", "text")

    def __init__(self, *, path: Path | None = None, redacted: Iterable[str] = (),
                 mirrored: bool = False, skipped: str = "", text: str = "") -> None:
        self.path = path
        self.redacted = list(redacted)
        self.mirrored = mirrored
        self.skipped = skipped
        self.text = text

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (f"CaptureResult(path={self.path!r}, redacted={self.redacted!r}, "
                f"mirrored={self.mirrored!r}, skipped={self.skipped!r})")

    def __bool__(self) -> bool:
        return self.path is not None


def capture_commit(
    root: Path | str = ".",
    out_dir: Path | str | None = None,
    *,
    commit: str = "HEAD",
    commit_message: str | None = None,
    commit_sha: str | None = None,
    changed_files: Sequence[str] | None = None,
    session_file: Path | str | None = None,
    asked: str | None = None,
    decided: str | None = None,
    constraints: Sequence[str] | None = None,
    require_context: bool = True,
    git_notes: bool | None = None,
    keep_session_file: bool = False,
    now: datetime | None = None,
) -> CaptureResult:
    """File one agent-session context note for a commit (T6.1).

    Sources are merged in decreasing order of directness: explicit arguments,
    then the session outbox, then the commit message. Git is only consulted for
    the parts that were not passed in, so the whole function is testable without
    a repository and identical in behaviour with one.

    ``require_context`` is the hook's guard: with it set (the default) a commit
    that carries no session note and no structured trailers writes nothing, so
    installing capture does not fill ``memory/`` with one content-free doc per
    commit. ``sprawl capture --force`` turns it off for a deliberate run.

    Returns a :class:`CaptureResult`; a skip is a result with ``path=None`` and
    a ``skipped`` reason, never an exception — this runs inside a git hook.
    """
    root = Path(root)
    from sprawl.paths import SPRAWL_OUT

    out_path = Path(out_dir) if out_dir is not None else (root / SPRAWL_OUT)
    if not out_path.is_absolute():
        out_path = root / out_path
    memory_dir = out_path / "memory"

    info: dict[str, Any] = {}
    if commit_message is None or commit_sha is None or changed_files is None:
        info = commit_info(root, commit)
    sha = commit_sha if commit_sha is not None else str(info.get("sha") or "")
    message = commit_message if commit_message is not None else str(info.get("message") or "")
    files = list(changed_files) if changed_files is not None else list(info.get("changed_files") or [])
    # sprawl's own output is not session context; capturing it would make the
    # hook's rebuild look like part of the work.
    files = [f for f in files if not str(f).replace("\\", "/").startswith(f"{SPRAWL_OUT}/")]

    if sha and _existing_note_for_commit(memory_dir, sha) is not None:
        return CaptureResult(skipped=f"already captured commit {sha[:12]}")

    session_path = Path(session_file) if session_file is not None else (
        out_path / SESSION_FILE_NAME)
    session_text = read_session_file(session_path)

    explicit = {
        "asked": (asked or "").strip(),
        "decided": (decided or "").strip(),
        "constraints": list(constraints or []),
    }
    commit_ctx = parse_commit_message(message)
    session_ctx = parse_context(session_text)
    context = merge_context(explicit, session_ctx, commit_ctx)

    if require_context and not has_context(context):
        return CaptureResult(skipped="no session context (no session note, no intent trailers)")

    note, kinds = build_capture_note(
        context=context,
        subject=str(commit_ctx.get("subject") or ""),
        commit=sha,
        changed_files=files,
        now=now,
    )

    memory_dir.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d_%H%M%S")
    stem = f"capture_{stamp}_{sha[:7]}" if sha else f"capture_{stamp}"
    path = _unique_path(memory_dir, stem)
    path.write_text(note, encoding="utf-8")

    # Empty the outbox only after the note is safely on disk, and only when the
    # note actually consumed it — otherwise a skipped capture, or one whose
    # explicit arguments overrode the note, would silently discard context the
    # next commit was going to file.
    if session_text and not keep_session_file and _session_consumed(session_ctx, context):
        try:
            session_path.unlink()
        except OSError:
            pass

    mirror = git_notes_enabled(out_path) if git_notes is None else bool(git_notes)
    mirrored = mirror_to_git_notes(root, sha, note) if (mirror and sha) else False

    return CaptureResult(path=path, redacted=kinds, mirrored=mirrored, text=note)


def write_session_note(out_dir: Path | str, text: str, *, append: bool = True) -> Path:
    """Append *text* to the session outbox (what `sprawl capture --note` writes).

    Appending is the default because a session accumulates: an agent records a
    decision when it makes one, not all of them at the end.

    **Redacted on the way in, and redacted again on the way out.** The first
    version of this deliberately left the outbox raw, on the reasoning that
    redaction belongs at the one boundary that writes the durable artifact.
    Independent verification killed that: the outbox is a real file inside the
    output directory and it survives between the note and the next commit, so a
    `git add -A` in a repository that tracks its ``sprawl-out/`` commits the raw
    secret to history before the capture that would have scrubbed it ever runs.
    A file on disk with a live credential in it is a leak whatever the intended
    lifetime was. :func:`sprawl.security.redact_secrets` is idempotent, so
    scrubbing at both ends costs nothing and removes the window entirely.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / SESSION_FILE_NAME
    body = redact_secrets(str(text or "")).rstrip() + "\n"
    if append and path.is_file():
        existing = read_session_file(path)
        if len(existing) + len(body) > MAX_SESSION_BYTES:
            existing = existing[-(MAX_SESSION_BYTES // 2):]
        body = existing.rstrip() + "\n\n" + body
    path.write_text(body, encoding="utf-8")
    return path
