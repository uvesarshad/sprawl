"""Tests for `sprawl capture` — forward capture of agent-session context (PRD M6).

Three things have to hold, and they are the three the PRD names:

* **T6.1** — a commit's session context lands in sprawl-out/memory/ in the doc
  format `sprawl reflect` already reads, tagged ``generated_by: "captured"``,
  and DECIDE-3's default holds: memory dir only, git notes off unless asked for.
* **T6.2** — nothing reaches disk unredacted. The secret tests here plant real
  credential *shapes* in every input a capture reads and assert the value is
  **absent from the written file**, not merely flagged.
* **determinism** — no LLM anywhere on this path, and identical inputs with a
  fixed clock produce an identical note.
"""
from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from sprawl import capture as cap
from sprawl.reflect import load_memory_docs, parse_memory_doc

PYTHON = sys.executable
REPO_ROOT = Path(__file__).resolve().parents[1]

_NOW = datetime(2026, 8, 9, 12, 0, 0, tzinfo=timezone.utc)

# Fake credentials. Every one is syntactically a real token shape and none is a
# real secret; the point is that the redactor keys on shape, not on validity.
FAKE_GITHUB_TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
FAKE_ANTHROPIC_KEY = "sk-ant-api03-" + "ZzYyXxWwVvUuTtSsRrQqPpOo1234567890"
FAKE_AWS_KEY_ID = "AKIAIOSFODNN7EXAMPLE"
FAKE_BEARER = "Bearer " + "eyJhbGciOiJub25lIn0abcdefghijklmno"
FAKE_PASSWORD = "hunter2hunter2hunter2"
FAKE_PEM = (
    "-----BEGIN RSA PRIVATE KEY-----\n"
    "MIIEowIBAAKCAQEAxGgQ0f1n2m3k4j5h6g7f8d9s0a1z2x3c4v5b6n7m8\n"
    "-----END RSA PRIVATE KEY-----"
)


# ─────────────────────────────────────────────────────────────────────────────
# parsing
# ─────────────────────────────────────────────────────────────────────────────


def test_parses_sections_from_a_session_note():
    ctx = cap.parse_context(
        "## Asked\n"
        "Make the drift pass run before the topology gate.\n"
        "\n"
        "## Decided\n"
        "Moved the pass above the gate and kept the veto as belt-and-braces.\n"
        "\n"
        "## Constraints\n"
        "- no LLM in the hook path\n"
        "- graph.json changes stay additive\n"
    )
    assert ctx["asked"].startswith("Make the drift pass")
    assert "belt-and-braces" in ctx["decided"]
    assert ctx["constraints"] == [
        "no LLM in the hook path",
        "graph.json changes stay additive",
    ]


def test_parses_git_style_trailers():
    ctx = cap.parse_context(
        "Asked: why does ask ignore the memory dir\n"
        "Decided: wire reflect's decayed scores into rank_candidates\n"
        "Constraint: the boost must not rescue an off-topic node\n"
    )
    assert ctx["asked"] == "why does ask ignore the memory dir"
    assert ctx["decided"].startswith("wire reflect")
    assert ctx["constraints"] == ["the boost must not rescue an off-topic node"]


def test_unlabelled_session_prose_is_kept_as_decided():
    """A note written as plain prose is the common case and must not be dropped."""
    ctx = cap.parse_context("Switched the exporter to the WebGL path; the old one froze.")
    assert "WebGL" in ctx["decided"]
    assert cap.has_context(ctx)


def test_unlabelled_commit_body_is_NOT_session_context():
    """The gate that stops one content-free note per commit.

    A commit body is already in git and already mined by `excavate`; only
    explicit trailers/sections count as session context.
    """
    parsed = cap.parse_commit_message(
        "fix(drift): run the drift pass past the topology gate\n"
        "\n"
        "The pass was computed after the gate, so the report dropped it.\n"
    )
    assert parsed["subject"].startswith("fix(drift):")
    assert not cap.has_context(parsed)


def test_conventional_commit_subject_is_not_read_as_a_trailer():
    parsed = cap.parse_commit_message("feat(ask): rank with work memory\n\nDecided: bounded tanh\n")
    assert parsed["subject"] == "feat(ask): rank with work memory"
    assert parsed["decided"] == "bounded tanh"


def test_merge_prefers_the_earlier_source_and_unions_constraints():
    merged = cap.merge_context(
        {"asked": "", "decided": "from the session note", "constraints": ["a"]},
        {"asked": "the session question", "decided": "ignored", "constraints": ["a", "b"]},
        {"asked": "later", "decided": "later", "constraints": ["c"]},
    )
    assert merged["decided"] == "from the session note"
    assert merged["asked"] == "the session question"
    assert merged["constraints"] == ["a", "b", "c"]


# ─────────────────────────────────────────────────────────────────────────────
# the note (T6.1)
# ─────────────────────────────────────────────────────────────────────────────


def test_note_is_a_valid_memory_doc_tagged_as_captured():
    note, kinds = cap.build_capture_note(
        context={"asked": "how does the hook rebuild work",
                 "decided": "detached launcher, cross-platform",
                 "constraints": ["never block the commit"]},
        subject="feat(hooks): detach the rebuild",
        commit="abc1234def5678",
        changed_files=["sprawl/hooks.py", "tests/test_hooks.py"],
        now=_NOW,
    )
    assert kinds == []
    parsed = parse_memory_doc(note)
    assert parsed is not None
    assert parsed["type"] == "session"
    assert parsed["generated_by"] == "captured"
    assert parsed["commit"] == "abc1234def5678"
    assert parsed["question"] == "how does the hook rebuild work"
    assert parsed["source_nodes"] == ["sprawl/hooks.py", "tests/test_hooks.py"]
    # No outcome: capture records what happened, not whether it worked.
    assert "outcome" not in parsed
    assert "## Constraints" in note and "never block the commit" in note


def test_note_falls_back_to_the_subject_for_the_question():
    note, _ = cap.build_capture_note(
        context={"asked": "", "decided": "kept the union merge driver", "constraints": []},
        subject="chore: keep the union merge driver",
        now=_NOW,
    )
    parsed = parse_memory_doc(note)
    assert parsed["question"] == "chore: keep the union merge driver"


def test_note_is_deterministic_for_a_fixed_clock():
    args = dict(
        context={"asked": "a", "decided": "b", "constraints": ["c"]},
        subject="s", commit="deadbeef", changed_files=["x.py"], now=_NOW,
    )
    assert cap.build_capture_note(**args)[0] == cap.build_capture_note(**args)[0]


def test_fields_are_size_capped():
    huge = "x" * (cap.MAX_FIELD_CHARS * 3)
    note, _ = cap.build_capture_note(
        context={"asked": "", "decided": huge,
                 "constraints": [f"c{i}" for i in range(cap.MAX_CONSTRAINTS * 3)]},
        subject="s", now=_NOW,
    )
    assert len(note) < cap.MAX_FIELD_CHARS * 2
    assert note.count("\n- c") <= cap.MAX_CONSTRAINTS


def test_control_characters_do_not_escape_the_frontmatter():
    """sanitize_label runs per line, so a NUL or an injected YAML key cannot
    survive into a scalar the reflect parser would then read as its own field."""
    note, _ = cap.build_capture_note(
        context={"asked": 'x"\n outcome: "useful', "decided": "d\x00e\tf", "constraints": []},
        subject="s", now=_NOW,
    )
    parsed = parse_memory_doc(note)
    assert parsed is not None
    assert parsed.get("outcome") is None
    assert "\x00" not in note


# ─────────────────────────────────────────────────────────────────────────────
# redaction (T6.2) — planted secrets must be ABSENT from the written file
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "secret,kind",
    [
        (FAKE_GITHUB_TOKEN, "github-token"),
        (FAKE_ANTHROPIC_KEY, "api-key"),
        (FAKE_AWS_KEY_ID, "aws-access-key-id"),
        (FAKE_BEARER, "bearer-token"),
        (FAKE_PEM, "private-key"),
    ],
)
def test_planted_secret_never_reaches_the_note(secret, kind):
    note, kinds = cap.build_capture_note(
        context={"asked": f"why is {secret} failing",
                 "decided": f"rotated it: {secret}",
                 "constraints": [f"do not log {secret}"]},
        subject=f"fix: rotate {secret}",
        now=_NOW,
    )
    # The strong assertion: the value is gone, from every field it was planted in.
    assert secret not in note
    for line in secret.splitlines():
        if len(line) > 12:
            assert line not in note
    assert kind in kinds
    assert "[REDACTED:" in note
    # And the note says something was removed, without saying what.
    assert "## Redactions" in note


def test_planted_secrets_survive_neither_the_session_file_nor_the_commit_message(tmp_path):
    out = tmp_path / "sprawl-out"
    out.mkdir()
    (out / cap.SESSION_FILE_NAME).write_text(
        "## Decided\n"
        f"Wired the token in: api_key = \"{FAKE_PASSWORD}\"\n"
        f"and pushed with {FAKE_GITHUB_TOKEN}\n",
        encoding="utf-8",
    )
    result = cap.capture_commit(
        root=tmp_path,
        out_dir=out,
        commit_sha="0123456789abcdef",
        commit_message=f"feat: ship it\n\nConstraint: keep {FAKE_ANTHROPIC_KEY} out of the logs\n",
        changed_files=["a.py"],
        now=_NOW,
    )
    assert result.path is not None
    written = result.path.read_text(encoding="utf-8")
    for secret in (FAKE_PASSWORD, FAKE_GITHUB_TOKEN, FAKE_ANTHROPIC_KEY):
        assert secret not in written
    assert set(result.redacted) >= {"secret", "github-token", "api-key"}
    # Nothing anywhere in the memory dir leaked either.
    for path in (out / "memory").glob("*.md"):
        assert FAKE_GITHUB_TOKEN not in path.read_text(encoding="utf-8")


def test_ordinary_prose_that_mentions_tokens_is_not_mangled():
    """Over-redaction is the safe direction but not a free one: a tokeniser's
    own vocabulary must survive, or every note about parsing becomes noise."""
    text = ("The tokenizer emits one token per identifier; token = compute_next_token "
            "and the token budget is 2000.")
    note, kinds = cap.build_capture_note(
        context={"asked": "", "decided": text, "constraints": []},
        subject="s", now=_NOW,
    )
    assert kinds == []
    assert "compute_next_token" in note
    assert "REDACTED" not in note


# ─────────────────────────────────────────────────────────────────────────────
# capture_commit orchestration
# ─────────────────────────────────────────────────────────────────────────────


def test_capture_writes_into_the_memory_dir_and_reflect_can_read_it(tmp_path):
    out = tmp_path / "sprawl-out"
    out.mkdir()
    (out / cap.SESSION_FILE_NAME).write_text(
        "## Asked\nwire the reflect scores into ask\n\n"
        "## Constraints\n- bounded, decaying\n",
        encoding="utf-8",
    )
    result = cap.capture_commit(
        root=tmp_path, out_dir=out,
        commit_sha="a" * 40, commit_message="feat(ask): work memory\n",
        changed_files=["sprawl/ask.py"], now=_NOW,
    )
    assert result.path is not None
    assert result.path.parent == out / "memory"
    assert result.path.name.startswith("capture_20260809_120000_aaaaaaa")
    docs = load_memory_docs(out / "memory")
    assert len(docs) == 1
    assert docs[0]["generated_by"] == "captured"
    assert docs[0]["source_nodes"] == ["sprawl/ask.py"]


def test_session_file_is_consumed_so_the_next_commit_does_not_refile_it(tmp_path):
    out = tmp_path / "sprawl-out"
    out.mkdir()
    session = out / cap.SESSION_FILE_NAME
    session.write_text("Decided: something worth keeping\n", encoding="utf-8")
    first = cap.capture_commit(root=tmp_path, out_dir=out, commit_sha="b" * 40,
                              commit_message="one\n", changed_files=[], now=_NOW)
    assert first.path is not None
    assert not session.exists()
    second = cap.capture_commit(root=tmp_path, out_dir=out, commit_sha="c" * 40,
                                commit_message="two\n", changed_files=[], now=_NOW)
    assert second.path is None
    assert "no session context" in second.skipped


def test_keep_session_leaves_the_outbox_alone(tmp_path):
    out = tmp_path / "sprawl-out"
    out.mkdir()
    session = out / cap.SESSION_FILE_NAME
    session.write_text("Decided: keep me\n", encoding="utf-8")
    cap.capture_commit(root=tmp_path, out_dir=out, commit_sha="d" * 40,
                       commit_message="x\n", changed_files=[], now=_NOW,
                       keep_session_file=True)
    assert session.exists()


def test_a_commit_with_no_session_context_writes_nothing(tmp_path):
    out = tmp_path / "sprawl-out"
    out.mkdir()
    result = cap.capture_commit(
        root=tmp_path, out_dir=out, commit_sha="e" * 40,
        commit_message="chore: bump deps\n\nRoutine dependency bump.\n",
        changed_files=["pyproject.toml"], now=_NOW,
    )
    assert result.path is None
    assert not (out / "memory").exists()


def test_force_captures_even_without_context(tmp_path):
    out = tmp_path / "sprawl-out"
    out.mkdir()
    result = cap.capture_commit(
        root=tmp_path, out_dir=out, commit_sha="f" * 40,
        commit_message="chore: bump deps\n", changed_files=["pyproject.toml"],
        now=_NOW, require_context=False,
    )
    assert result.path is not None
    assert "chore: bump deps" in result.path.read_text(encoding="utf-8")


def test_the_same_commit_is_never_captured_twice(tmp_path):
    out = tmp_path / "sprawl-out"
    out.mkdir()
    kwargs = dict(root=tmp_path, out_dir=out, commit_sha="1" * 40,
                  commit_message="x\n\nDecided: y\n", changed_files=[], now=_NOW)
    first = cap.capture_commit(**kwargs)
    second = cap.capture_commit(**kwargs)
    assert first.path is not None
    assert second.path is None
    assert "already captured" in second.skipped
    assert len(list((out / "memory").glob("*.md"))) == 1


def test_sprawl_own_output_is_not_recorded_as_a_changed_file(tmp_path):
    out = tmp_path / "sprawl-out"
    out.mkdir()
    result = cap.capture_commit(
        root=tmp_path, out_dir=out, commit_sha="2" * 40,
        commit_message="x\n\nDecided: y\n",
        changed_files=["sprawl-out/graph.json", "src/app.py"], now=_NOW,
    )
    parsed = parse_memory_doc(result.path.read_text(encoding="utf-8"))
    assert parsed["source_nodes"] == ["src/app.py"]


def test_capture_enabled_is_off_by_default_and_opt_in_by_marker(tmp_path, monkeypatch):
    out = tmp_path / "sprawl-out"
    out.mkdir()
    monkeypatch.delenv("SPRAWL_CAPTURE", raising=False)
    assert cap.capture_enabled(out) is False
    (out / cap.CAPTURE_HOOK_MARKER).write_text("", encoding="utf-8")
    assert cap.capture_enabled(out) is True


def test_git_notes_mirroring_is_off_by_default(tmp_path, monkeypatch):
    """DECIDE-3: memory dir is the default and only store; git notes is opt-in."""
    out = tmp_path / "sprawl-out"
    out.mkdir()
    monkeypatch.delenv("SPRAWL_CAPTURE_GIT_NOTES", raising=False)
    assert cap.git_notes_enabled(out) is False
    result = cap.capture_commit(root=tmp_path, out_dir=out, commit_sha="3" * 40,
                                commit_message="x\n\nDecided: y\n", changed_files=[],
                                now=_NOW)
    assert result.mirrored is False
    (out / cap.GIT_NOTES_MARKER).write_text("", encoding="utf-8")
    assert cap.git_notes_enabled(out) is True


def test_session_note_appends(tmp_path):
    out = tmp_path / "sprawl-out"
    cap.write_session_note(out, "Decided: first")
    path = cap.write_session_note(out, "Decided: second")
    text = path.read_text(encoding="utf-8")
    assert "first" in text and "second" in text


def test_capture_never_calls_an_llm(tmp_path, monkeypatch):
    """The hard PRD rule for the default pipeline, asserted rather than assumed."""
    import sprawl.llm as llm_mod

    def _boom(*a, **k):  # pragma: no cover - only runs on failure
        raise AssertionError("capture must not call an LLM")

    monkeypatch.setattr(llm_mod, "_call_llm", _boom)
    out = tmp_path / "sprawl-out"
    out.mkdir()
    (out / cap.SESSION_FILE_NAME).write_text("Decided: no model was harmed\n", encoding="utf-8")
    assert cap.capture_commit(root=tmp_path, out_dir=out, commit_sha="4" * 40,
                              commit_message="x\n", changed_files=[], now=_NOW).path


# ─────────────────────────────────────────────────────────────────────────────
# against a real repository (git plumbing + git notes)
# ─────────────────────────────────────────────────────────────────────────────


def _cli_env(home: Path) -> dict[str, str]:
    """A minimal environment for a CLI subprocess that still has git.

    The rest of the suite pins ``PATH=""`` so no LLM CLI can be discovered.
    Capture needs none of those, but it does shell out to git, so the PATH here
    is exactly git's own directory and nothing else.
    """
    import shutil

    git_bin = shutil.which("git")
    return {
        "PATH": str(Path(git_bin).parent) if git_bin else "",
        "HOME": str(home),
        "PYTHONPATH": str(REPO_ROOT),
    }


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          text=True, check=True)
    return proc.stdout


@pytest.fixture()
def git_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-q", "-m",
         "feat: add a\n\nAsked: make a exist\nDecided: a is one\nConstraint: keep it small\n")
    return repo


def test_commit_info_reads_the_real_commit(git_repo):
    info = cap.commit_info(git_repo)
    assert len(info["sha"]) == 40
    assert "Asked: make a exist" in info["message"]
    assert info["changed_files"] == ["a.py"]


def test_end_to_end_capture_from_a_real_commit(git_repo):
    out = git_repo / "sprawl-out"
    result = cap.capture_commit(root=git_repo, out_dir=out, now=_NOW)
    assert result.path is not None
    parsed = parse_memory_doc(result.path.read_text(encoding="utf-8"))
    assert parsed["question"] == "make a exist"
    assert parsed["generated_by"] == "captured"
    assert parsed["source_nodes"] == ["a.py"]
    assert result.mirrored is False
    # DECIDE-3 default: the memory dir has it, git notes does not.
    assert subprocess.run(
        ["git", "-C", str(git_repo), "notes", "--ref", cap.GIT_NOTES_REF, "list"],
        capture_output=True, text=True,
    ).stdout.strip() == ""


def test_git_notes_mirror_when_explicitly_enabled(git_repo):
    out = git_repo / "sprawl-out"
    result = cap.capture_commit(root=git_repo, out_dir=out, now=_NOW, git_notes=True)
    assert result.mirrored is True
    shown = _git(git_repo, "notes", "--ref", cap.GIT_NOTES_REF, "show", "HEAD")
    assert "generated_by:" in shown and "Decided" in shown


def test_cli_capture_dry_run_writes_nothing(git_repo):
    proc = subprocess.run(
        [PYTHON, "-m", "sprawl", "capture", "--dry-run", "--root", str(git_repo),
         "--out", str(git_repo / "sprawl-out")],
        capture_output=True, text=True, cwd=str(git_repo), env=_cli_env(git_repo),
    )
    assert proc.returncode == 0, proc.stderr
    assert 'generated_by: "captured"' in proc.stdout
    assert not (git_repo / "sprawl-out" / "memory").exists()


def test_cli_capture_writes_and_toggles_the_hook_marker(git_repo):
    out = git_repo / "sprawl-out"
    env = _cli_env(git_repo)
    on = subprocess.run(
        [PYTHON, "-m", "sprawl", "capture", "--hook", "on", "--root", str(git_repo),
         "--out", str(out)], capture_output=True, text=True, env=env, cwd=str(git_repo))
    assert on.returncode == 0, on.stderr
    assert (out / cap.CAPTURE_HOOK_MARKER).exists()

    run = subprocess.run(
        [PYTHON, "-m", "sprawl", "capture", "--root", str(git_repo), "--out", str(out)],
        capture_output=True, text=True, env=env, cwd=str(git_repo))
    assert run.returncode == 0, run.stderr
    assert "Captured ->" in run.stdout
    assert list((out / "memory").glob("capture_*.md"))

    off = subprocess.run(
        [PYTHON, "-m", "sprawl", "capture", "--hook", "off", "--root", str(git_repo),
         "--out", str(out)], capture_output=True, text=True, env=env, cwd=str(git_repo))
    assert off.returncode == 0, off.stderr
    assert not (out / cap.CAPTURE_HOOK_MARKER).exists()


def test_cli_capture_note_appends_to_the_session_outbox(git_repo):
    out = git_repo / "sprawl-out"
    proc = subprocess.run(
        [PYTHON, "-m", "sprawl", "capture", "--note", "Decided: use a bounded tanh",
         "--root", str(git_repo), "--out", str(out)],
        capture_output=True, text=True, cwd=str(git_repo), env=_cli_env(git_repo))
    assert proc.returncode == 0, proc.stderr
    assert "bounded tanh" in (out / cap.SESSION_FILE_NAME).read_text(encoding="utf-8")


def test_installed_post_commit_hook_carries_the_capture_step():
    """The hook is the delivery mechanism for T6.1; if the step is not in the
    generated script, nothing above ever runs on a real commit."""
    from sprawl.hooks import _HOOK_SCRIPT

    assert "from sprawl.capture import capture_commit" in _HOOK_SCRIPT
    assert "capture_on" in _HOOK_SCRIPT or "_capture_on" in _HOOK_SCRIPT


# ─────────────────────────────────────────────────────────────────────────────
# regressions from the M6 independent verification
# ─────────────────────────────────────────────────────────────────────────────


def test_the_session_outbox_is_redacted_on_write(tmp_path):
    """Defect D2: the outbox held raw secrets between `--note` and the commit,
    and a `git add -A` in a repo that tracks sprawl-out/ committed them."""
    out = tmp_path / "sprawl-out"
    path = cap.write_session_note(
        out, f"Decided: pushed with {FAKE_GITHUB_TOKEN} and api_key = \"{FAKE_PASSWORD}\"")
    written = path.read_text(encoding="utf-8")
    assert FAKE_GITHUB_TOKEN not in written
    assert FAKE_PASSWORD not in written
    assert "[REDACTED:" in written


def test_explicit_arguments_do_not_silently_destroy_the_session_note(tmp_path):
    """Defect D3: the outbox was emptied whenever it was non-empty, even when
    `merge_context` had just dropped everything in it in favour of --asked /
    --decided — unrecoverable loss of context written down nowhere else."""
    out = tmp_path / "sprawl-out"
    out.mkdir()
    session = out / cap.SESSION_FILE_NAME
    session.write_text("## Asked\nthe session question\n\n## Decided\nthe session decision\n",
                       encoding="utf-8")
    result = cap.capture_commit(
        root=tmp_path, out_dir=out, commit_sha="9" * 40, commit_message="x\n",
        changed_files=[], now=_NOW,
        asked="an explicit question", decided="an explicit decision",
    )
    assert result.path is not None
    assert "an explicit question" in result.path.read_text(encoding="utf-8")
    # The note's own words reached nothing, so the note survives for next time.
    assert session.exists()
    assert "the session decision" in session.read_text(encoding="utf-8")


def test_the_outbox_is_still_consumed_when_it_did_reach_the_note(tmp_path):
    out = tmp_path / "sprawl-out"
    out.mkdir()
    session = out / cap.SESSION_FILE_NAME
    session.write_text("## Constraints\n- one that survives the merge\n", encoding="utf-8")
    result = cap.capture_commit(
        root=tmp_path, out_dir=out, commit_sha="8" * 40, commit_message="x\n",
        changed_files=[], now=_NOW, asked="explicit", decided="explicit",
    )
    assert "one that survives the merge" in result.path.read_text(encoding="utf-8")
    assert not session.exists()


def test_save_result_redacts_too(tmp_path):
    """Defect D6: `save-result` writes to the same memory/ directory `capture`
    hardened, and was left writing free text through unscrubbed."""
    from sprawl.ingest import save_query_result

    path = save_query_result(
        f"did the key {FAKE_GITHUB_TOKEN} work",
        f"no; rotated to api_key = \"{FAKE_PASSWORD}\"",
        tmp_path / "memory",
        source_nodes=["Node"], outcome="corrected",
        correction=f"use {FAKE_ANTHROPIC_KEY} instead",
    )
    written = path.read_text(encoding="utf-8")
    for secret in (FAKE_GITHUB_TOKEN, FAKE_PASSWORD, FAKE_ANTHROPIC_KEY):
        assert secret not in written
    # Still a valid memory doc afterwards.
    parsed = parse_memory_doc(written)
    assert parsed["outcome"] == "corrected"
    assert parsed["source_nodes"] == ["Node"]
