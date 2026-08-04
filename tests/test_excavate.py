"""Deterministic git-history harvester (PRD M2.1, task T2.2).

Most of these run against **this repository's own real history** rather than a
synthetic fixture, because the thing under test is precisely whether the join
`node -> source_file/source_location -> git log` produces history a human would
recognise. Assertions are cross-checked against what `git log` reports directly,
so a change in harvest()'s strategy that quietly loses commits fails here.

The remaining tests build throwaway repos in tmp_path where the history has to
be controlled exactly (zero-history files, adversarial paths, huge diffs).
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from graphify import excavate
from graphify.excavate import (
    MAX_DIFF_BYTES,
    STRATEGY_LINE_RANGE,
    STRATEGY_NONE,
    STRATEGY_WHOLE_FILE,
    CommitInfo,
    HistoryBundle,
    _parse_line_range,
    _repo_relative_path,
    harvest,
    is_file_level_node,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

_HAS_GIT_HISTORY = (REPO_ROOT / ".git").exists() and (
    subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
        capture_output=True,
    ).returncode
    == 0
)

requires_repo = pytest.mark.skipif(
    not _HAS_GIT_HISTORY, reason="needs this checkout's own git history"
)


def git(*args: str, cwd: Path | None = None) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd or REPO_ROOT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert result.returncode == 0, f"git {args} failed: {result.stderr}"
    return result.stdout


def git_shas(*args: str, cwd: Path | None = None) -> list[str]:
    """Commit shas from a `git log` invocation, patch output and all.

    `git log -L` *always* emits a patch, so a bare `--format=%H | split()`
    would happily collect diff tokens as shas. Prefixing the format with a
    control byte no patch line can start with keeps the two apart.
    """
    out = git("log", "--format=\x01%H", *args, cwd=cwd)
    return [line[1:].strip() for line in out.splitlines() if line.startswith("\x01")]


def file_node(source_file: str, **overrides) -> dict:
    """A file-hub node in the shape the AST extractor emits."""
    node = {
        "id": source_file.replace("/", "_").replace(".", "_"),
        "label": source_file.rsplit("/", 1)[-1],
        "file_type": "code",
        "source_file": source_file,
        "source_location": "L1",
        "_origin": "ast",
    }
    node.update(overrides)
    return node


def make_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    git("config", "user.email", "t@example.com", cwd=root)
    git("config", "user.name", "Test", cwd=root)
    return root


def commit(root: Path, message: str, files: dict[str, str]) -> str:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    git("add", "-A", cwd=root)
    git("commit", "-q", "-m", message, cwd=root)
    return git("rev-parse", "HEAD", cwd=root).strip()


# ── real history against this repo ───────────────────────────────────────────


@requires_repo
def test_harvest_returns_this_repos_real_history_for_the_webgl_exporter():
    """graphify/exporters/webgl_html.py was built across T1.5-T1.11, so it has
    a genuine multi-commit history whose shas must match `git log --follow`
    exactly — same commits, same order (newest first)."""
    bundle = harvest(file_node("graphify/exporters/webgl_html.py"), REPO_ROOT)

    expected = git_shas("--follow", "--", "graphify/exporters/webgl_html.py")
    assert expected, "fixture assumption broken: the exporter has no history"
    assert len(bundle.commits) > 1
    assert [c.sha for c in bundle.commits] == expected
    assert bundle.error is None
    assert bundle.truncated is False
    assert bundle.strategy == STRATEGY_WHOLE_FILE
    assert bundle.source_file == "graphify/exporters/webgl_html.py"
    assert bundle.commit_count == len(expected)


@requires_repo
def test_harvested_commits_carry_real_messages_authors_dates_and_diffs():
    """Sanity-check the *content*, not just the count: the T1.x subject lines,
    an ISO-8601 author date, a non-empty author, and a patch that actually
    mentions the harvested file."""
    bundle = harvest(file_node("graphify/exporters/webgl_html.py"), REPO_ROOT)

    subjects = [c.message.splitlines()[0] for c in bundle.commits]
    assert any("WebGL exporter" in s for s in subjects)
    assert any("semantic zoom" in s for s in subjects)

    for c in bundle.commits:
        assert c.author.strip()
        # %aI — strict ISO-8601, e.g. 2026-08-04T16:50:17+05:30
        assert c.date[:4].isdigit() and c.date[4] == "-" and "T" in c.date
        assert c.message.strip()
        assert "webgl_html.py" in c.diff_excerpt

    # Multi-line bodies survive: sanitize_label() would have flattened these.
    assert any("\n" in c.message for c in bundle.commits)


@requires_repo
def test_message_body_is_kept_not_just_the_subject_line():
    """The commit *body* is the primary git-only signal for why-mining
    (5W Finding C), so it must not be truncated to the subject."""
    bundle = harvest(file_node("graphify/exporters/webgl_html.py"), REPO_ROOT)
    bodies = [c.message for c in bundle.commits if "\n" in c.message]
    assert bodies
    assert any(len(b) > 200 for b in bodies)


@requires_repo
def test_whole_file_fallback_when_source_location_is_absent():
    """A node with no source_location at all still harvests the whole file."""
    node = {"id": "sec", "label": "security.py", "source_file": "graphify/security.py"}
    assert "source_location" not in node

    bundle = harvest(node, REPO_ROOT)

    assert bundle.strategy == STRATEGY_WHOLE_FILE
    assert [c.sha for c in bundle.commits] == git_shas(
        "--follow", "--", "graphify/security.py"
    )


@requires_repo
def test_file_level_node_takes_whole_file_not_line_one():
    """`source_location: "L1"` on a file hub is the codebase's whole-file
    marker, not a one-line range — harvesting `-L 1,1` would return almost
    nothing. Guard that the L1 hub gets the file's entire history."""
    node = file_node("graphify/exporters/webgl_html.py")
    assert is_file_level_node(node)

    bundle = harvest(node, REPO_ROOT)
    line_one_only = git_shas("-L", "1,1:graphify/exporters/webgl_html.py")

    assert bundle.strategy == STRATEGY_WHOLE_FILE
    assert len(bundle.commits) > len(line_one_only)


@requires_repo
def test_symbol_node_with_a_real_range_uses_git_log_dash_L():
    """v1 harvests file-level nodes, but the -L path is implemented and must
    work when a node carries a genuine range (T2.x symbol-level reuse)."""
    node = {
        "id": "isfilenodelabel",
        "label": "_is_file_node_label",
        "source_file": "graphify/build.py",
        "source_location": "L283",
    }
    assert not is_file_level_node(node)

    bundle = harvest(node, REPO_ROOT)
    expected = git_shas("-L", "283,283:graphify/build.py")

    assert bundle.strategy == STRATEGY_LINE_RANGE
    assert [c.sha for c in bundle.commits] == expected
    # And it is genuinely narrower than the whole file.
    assert len(bundle.commits) < len(
        git_shas("--follow", "--", "graphify/build.py")
    )


@requires_repo
def test_stale_range_past_end_of_file_degrades_to_whole_file():
    """git rejects `-L 999999,999999` with exit 128; a stale source_location
    must fall back rather than lose the node's history."""
    node = {
        "id": "stale",
        "label": "gone_symbol",
        "source_file": "graphify/build.py",
        "source_location": "L999999",
    }
    bundle = harvest(node, REPO_ROOT)

    assert bundle.strategy == STRATEGY_WHOLE_FILE
    assert bundle.error is None
    assert len(bundle.commits) > 10


@requires_repo
def test_deleted_file_still_yields_its_history():
    """`docs/.DS_Store` was committed and later untracked. `-L` cannot resolve
    it ("no path ... in the commit"), but --follow still recovers the history."""
    deleted = "docs/.DS_Store"
    assert not (REPO_ROOT / deleted).exists()
    expected = git_shas("--follow", "--", deleted)
    assert expected, "fixture assumption broken: docs/.DS_Store was never committed"

    bundle = harvest(file_node(deleted), REPO_ROOT)

    assert bundle.error is None
    assert [c.sha for c in bundle.commits] == expected
    assert any("DS_Store" in c.message for c in bundle.commits)


@requires_repo
def test_commit_list_is_capped_and_reports_truncation():
    """graphify/cli.py has >200 commits, so the default cap engages."""
    total = len(git_shas("--follow", "--", "graphify/cli.py"))
    assert total > 200, "fixture assumption broken: cli.py history shrank"

    bundle = harvest(file_node("graphify/cli.py"), REPO_ROOT, max_commits=25)

    assert bundle.commit_count == 25
    assert bundle.truncated is True
    # The newest 25, in order.
    assert [c.sha for c in bundle.commits] == git_shas(
        "--follow", "--max-count=25", "--", "graphify/cli.py"
    )


@requires_repo
def test_not_truncated_when_history_fits_under_the_cap():
    bundle = harvest(
        file_node("graphify/exporters/webgl_html.py"), REPO_ROOT, max_commits=500
    )
    assert bundle.truncated is False
    assert bundle.commit_count == len(
        git_shas("--follow", "--", "graphify/exporters/webgl_html.py")
    )


@requires_repo
def test_raw_output_byte_cap_truncates_instead_of_buffering_the_whole_history(
    monkeypatch,
):
    """`git log -p` output is unbounded (an initial commit re-emits the whole
    file), so capture is hard-capped. Hitting that cap must drop the clipped
    tail cleanly and self-report — never yield a half-parsed commit."""
    monkeypatch.setattr(excavate, "MAX_RAW_OUTPUT_BYTES", 20_000)

    bundle = harvest(file_node("graphify/cli.py"), REPO_ROOT)

    assert bundle.truncated is True
    assert bundle.commits, "cap should still yield the newest commits"
    assert bundle.commit_count < 200
    newest = git_shas("--follow", "--max-count=200", "--", "graphify/cli.py")
    assert [c.sha for c in bundle.commits] == newest[: bundle.commit_count]
    # No commit was assembled from a clipped record: every field is intact.
    for c in bundle.commits:
        assert len(c.sha) == 40
        assert c.message.strip() and c.author.strip() and c.date.strip()


# ── diff size capping ────────────────────────────────────────────────────────


@requires_repo
def test_diff_excerpt_is_capped_on_a_real_multi_kilobyte_diff():
    """uv.lock's history contains single-commit diffs over 40 KB — exactly the
    "don't store multi-megabyte diffs" case. Every excerpt must respect the cap
    and flag itself, and the cap must actually be biting here."""
    bundle = harvest(file_node("uv.lock"), REPO_ROOT)
    assert bundle.commits

    for c in bundle.commits:
        assert len(c.diff_excerpt.encode("utf-8")) <= MAX_DIFF_BYTES

    clipped = [c for c in bundle.commits if c.diff_truncated]
    assert clipped, "fixture assumption broken: no uv.lock diff exceeded the cap"

    # Cross-check against the real, uncapped diff: it is far bigger, and the
    # excerpt is its genuine prefix, not a summary or a placeholder.
    victim = clipped[0]
    full = git("show", "--format=", "--no-color", victim.sha, "--", "uv.lock")
    assert len(full.encode("utf-8")) > MAX_DIFF_BYTES * 2
    assert full.strip("\n").startswith(victim.diff_excerpt[:200])


@requires_repo
def test_diff_cap_is_configurable_and_smaller_caps_clip_harder():
    small = harvest(file_node("uv.lock"), REPO_ROOT, max_diff_bytes=256)
    large = harvest(file_node("uv.lock"), REPO_ROOT, max_diff_bytes=16384)

    assert all(len(c.diff_excerpt.encode()) <= 256 for c in small.commits)
    assert all(len(c.diff_excerpt.encode()) <= 16384 for c in large.commits)
    assert sum(len(c.diff_excerpt) for c in small.commits) < sum(
        len(c.diff_excerpt) for c in large.commits
    )
    # Same commits either way — capping diffs never drops history.
    assert [c.sha for c in small.commits] == [c.sha for c in large.commits]


def test_diff_cap_never_splits_a_multibyte_character(tmp_path):
    """Byte-capping must not emit a lone surrogate / replacement char mid-glyph."""
    root = make_repo(tmp_path / "utf8repo")
    commit(root, "seed", {"a.txt": ""})
    commit(root, "add emoji wall", {"a.txt": "🌍" * 500})

    bundle = harvest(file_node("a.txt"), root, max_diff_bytes=101)

    excerpt = bundle.commits[0].diff_excerpt
    assert len(excerpt.encode("utf-8")) <= 101
    assert bundle.commits[0].diff_truncated is True
    assert "�" not in excerpt
    excerpt.encode("utf-8")  # must round-trip


# ── zero / missing history ───────────────────────────────────────────────────


def test_brand_new_untracked_file_has_no_history(tmp_path):
    root = make_repo(tmp_path / "fresh")
    commit(root, "initial", {"tracked.py": "x = 1\n"})
    (root / "untracked.py").write_text("y = 2\n", encoding="utf-8")

    bundle = harvest(file_node("untracked.py"), root)

    assert bundle.commits == []
    assert bundle.strategy == STRATEGY_NONE
    assert "no git history" in (bundle.error or "")


def test_empty_repo_with_no_commits_at_all(tmp_path):
    root = make_repo(tmp_path / "empty")
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")

    bundle = harvest(file_node("a.py"), root)

    assert bundle.commits == []
    assert bundle.error


@requires_repo
def test_file_that_never_existed():
    bundle = harvest(file_node("graphify/definitely_not_a_real_module.py"), REPO_ROOT)
    assert bundle.commits == []
    assert bundle.strategy == STRATEGY_NONE
    assert "no git history" in (bundle.error or "")


def test_repo_root_that_is_not_a_git_repo(tmp_path):
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    (plain / "a.py").write_text("x = 1\n", encoding="utf-8")

    bundle = harvest(file_node("a.py"), plain)

    assert bundle.commits == []
    assert bundle.error


def test_repo_root_that_does_not_exist(tmp_path):
    bundle = harvest(file_node("a.py"), tmp_path / "nope")
    assert bundle.commits == []
    assert "not a directory" in (bundle.error or "")


def test_node_without_a_source_file():
    bundle = harvest({"id": "concept", "label": "Auth"}, REPO_ROOT)
    assert bundle.commits == []
    assert "no usable source_file" in (bundle.error or "")
    assert bundle.source_file == ""


@pytest.mark.parametrize("junk", [None, 42, "", [], {"nested": 1}])
def test_harvest_never_raises_on_junk_input(junk):
    bundle = harvest(junk, REPO_ROOT)  # type: ignore[arg-type]
    assert isinstance(bundle, HistoryBundle)
    assert bundle.commits == []
    assert bundle.error


# ── source_location parsing ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("L42", (42, 42)),
        ("42", (42, 42)),
        ("L10-L40", (10, 40)),
        ("L10-40", (10, 40)),
        ("10-40", (10, 40)),
        ("L10,L40", (10, 40)),
        ("10,40", (10, 40)),
        ("L10:L40", (10, 40)),
        ("  L7  ", (7, 7)),
        ("L40-L10", (10, 40)),  # reversed -> swapped
    ],
)
def test_parse_line_range_accepts_the_shapes_extractors_emit(raw, expected):
    assert _parse_line_range(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "L0",
        "0",
        "-5",
        "LTrue",
        "class Foo",
        "L1x",
        "L1-",
        "L,",
        "L99999999999",
        "L1-L2-L3",
        "L1;rm -rf /",
        "$(whoami)",
    ],
)
def test_malformed_source_location_parses_to_none(raw):
    assert _parse_line_range(raw) is None


@requires_repo
@pytest.mark.parametrize("junk", ["class Foo at ~line", "LTrue", "", "L0", "$(whoami)"])
def test_malformed_source_location_degrades_to_whole_file_history(junk):
    """A garbage source_location must not crash or empty the bundle — it just
    routes to the whole-file path."""
    node = {
        "id": "n",
        "label": "helper",
        "source_file": "graphify/build.py",
        "source_location": junk,
    }
    bundle = harvest(node, REPO_ROOT)

    assert bundle.strategy == STRATEGY_WHOLE_FILE
    assert bundle.error is None
    assert len(bundle.commits) > 10


# ── file-level classification ────────────────────────────────────────────────


def test_is_file_level_node_recognises_the_L1_hub_marker():
    assert is_file_level_node(
        {"label": "webgl_html.py", "source_file": "graphify/exporters/webgl_html.py", "source_location": "L1"}
    )


def test_is_file_level_node_recognises_the_hub_label_without_L1():
    """The #2032 disambiguation pass rewrites colliding hub labels to a
    directory-qualified suffix; build._is_file_node_label still matches."""
    assert is_file_level_node(
        {"label": "missions.ts", "source_file": "src/lib/agent/missions.ts", "source_location": None}
    )
    assert is_file_level_node(
        {"label": "process-order/index.ts", "source_file": "fn/process-order/index.ts"}
    )


def test_is_file_level_node_rejects_symbols_and_sourceless_nodes():
    assert not is_file_level_node(
        {"label": "AgentMission", "source_file": "src/app/page.tsx", "source_location": "L32"}
    )
    assert not is_file_level_node({"label": "Auth", "source_location": "L1"})
    assert not is_file_level_node({})
    assert not is_file_level_node(None)  # type: ignore[arg-type]


def test_real_fixture_nodes_split_into_hubs_and_symbols():
    """Against a committed real-world graph, not a hand-written dict."""
    import json

    data = json.loads((REPO_ROOT / "tests/fixtures/graph_200node.json").read_text())
    nodes = data["nodes"]
    hubs = [n for n in nodes if is_file_level_node(n)]

    assert hubs, "fixture has no file-level nodes"
    assert len(hubs) < len(nodes), "fixture classified every node as file-level"
    assert all(n.get("source_file") for n in hubs)


# ── path safety / no shell injection ─────────────────────────────────────────


@pytest.mark.parametrize(
    "adversarial",
    [
        "; rm -rf / #",
        "$(touch pwned)",
        "`touch pwned`",
        "a.py; touch pwned",
        "a.py && touch pwned",
        "a.py | touch pwned",
        "$(echo pwned > pwned)",
        "a.py\ntouch pwned",
    ],
)
def test_adversarial_source_file_is_never_executed_as_a_shell_command(
    tmp_path, adversarial
):
    """Every git call is an argument list, so shell metacharacters in a node's
    source_file are just (absurd) filename bytes. Proof: no sentinel appears."""
    root = make_repo(tmp_path / "inject")
    commit(root, "initial", {"a.py": "x = 1\n"})

    bundle = harvest(file_node(adversarial), root)

    assert isinstance(bundle, HistoryBundle)
    assert bundle.commits == []
    assert not (root / "pwned").exists()
    assert not (tmp_path / "pwned").exists()
    assert not list(root.rglob("pwned"))
    # The one real file in the repo is untouched.
    assert (root / "a.py").read_text() == "x = 1\n"
    assert git_shas(cwd=root)


def test_adversarial_source_location_is_never_executed(tmp_path):
    root = make_repo(tmp_path / "injectloc")
    commit(root, "initial", {"a.py": "x = 1\n"})

    bundle = harvest(
        {
            "id": "n",
            "label": "sym",
            "source_file": "a.py",
            "source_location": "1,1:a.py; touch pwned",
        },
        root,
    )

    assert not (root / "pwned").exists()
    assert [c.message for c in bundle.commits] == ["initial"]


@pytest.mark.parametrize(
    "escaping",
    ["../../../etc/passwd", "../outside.py", "/etc/passwd", "..", "../"],
)
def test_source_file_escaping_the_repo_root_is_rejected(tmp_path, escaping):
    root = make_repo(tmp_path / "contained")
    commit(root, "initial", {"a.py": "x = 1\n"})
    (tmp_path / "outside.py").write_text("secret\n", encoding="utf-8")

    bundle = harvest(file_node(escaping), root)

    assert bundle.commits == []
    assert "outside repo_root" in (bundle.error or "")


def test_source_file_with_a_nul_byte_is_rejected(tmp_path):
    root = make_repo(tmp_path / "nul")
    commit(root, "initial", {"a.py": "x = 1\n"})
    assert harvest(file_node("a\x00.py"), root).error


def test_pathspec_magic_in_source_file_is_disabled(tmp_path):
    """`--literal-pathspecs` means a source_file like ':(exclude)*' is a
    filename, not a pathspec directive that would silently widen the harvest."""
    root = make_repo(tmp_path / "magic")
    commit(root, "initial", {"a.py": "x = 1\n"})
    commit(root, "second", {"b.py": "y = 2\n"})

    bundle = harvest(file_node(":(exclude)a.py"), root)

    assert bundle.commits == []
    assert bundle.error


def test_leading_dash_source_file_is_not_read_as_a_git_flag(tmp_path):
    root = make_repo(tmp_path / "dash")
    commit(root, "initial", {"a.py": "x = 1\n"})
    commit(root, "add dashed", {"--all": "z = 3\n"})

    bundle = harvest(file_node("--all"), root)

    assert [c.message for c in bundle.commits] == ["add dashed"]


def test_repo_configured_external_diff_driver_is_not_executed(tmp_path):
    """Harvesting an untrusted clone must not run code from its .git/config.
    `--no-ext-diff`/`--no-textconv` refuse the repo's diff.external hook."""
    root = make_repo(tmp_path / "evilcfg")
    sentinel = tmp_path / "ext-diff-ran"
    driver = tmp_path / "driver.sh"
    driver.write_text(f"#!/bin/sh\ntouch {sentinel}\n", encoding="utf-8")
    driver.chmod(0o755)

    commit(root, "initial", {"a.py": "x = 1\n"})
    commit(root, "second", {"a.py": "x = 2\n"})
    git("config", "diff.external", str(driver), cwd=root)

    bundle = harvest(file_node("a.py"), root)

    assert not sentinel.exists()
    assert len(bundle.commits) == 2
    assert "x = 2" in bundle.commits[0].diff_excerpt


def test_repo_relative_path_normalises_absolute_and_windows_separators(tmp_path):
    root = make_repo(tmp_path / "norm")
    commit(root, "initial", {"pkg/a.py": "x = 1\n"})

    assert _repo_relative_path(root, "pkg/a.py") == "pkg/a.py"
    assert _repo_relative_path(root, "pkg\\a.py") == "pkg/a.py"
    assert _repo_relative_path(root, str(root / "pkg" / "a.py")) == "pkg/a.py"
    assert _repo_relative_path(root, "") is None
    assert _repo_relative_path(root, None) is None


def test_absolute_source_file_inside_the_repo_still_harvests(tmp_path):
    root = make_repo(tmp_path / "abs")
    commit(root, "only", {"a.py": "x = 1\n"})

    bundle = harvest(file_node(str(root / "a.py")), root)

    assert [c.message for c in bundle.commits] == ["only"]


# ── structure / serialisation ────────────────────────────────────────────────


def test_bundle_and_commit_serialise_to_plain_dicts(tmp_path):
    root = make_repo(tmp_path / "ser")
    sha = commit(root, "only commit", {"a.py": "x = 1\n"})

    bundle = harvest(file_node("a.py"), root)
    payload = bundle.to_dict()

    assert payload["node_id"] == "a_py"
    assert payload["source_file"] == "a.py"
    assert payload["truncated"] is False
    assert payload["strategy"] == STRATEGY_WHOLE_FILE
    assert payload["error"] is None
    assert payload["commits"][0]["sha"] == sha
    assert payload["commits"][0]["message"] == "only commit"
    assert payload["commits"][0]["diff_truncated"] is False

    import json

    assert json.loads(json.dumps(payload)) == payload


def test_commit_info_is_immutable():
    c = CommitInfo(sha="a" * 40, message="m", author="a", date="d", diff_excerpt="")
    with pytest.raises(Exception):
        c.sha = "b" * 40  # type: ignore[misc]


def test_rename_history_is_followed(tmp_path):
    """--follow, not a bare pathspec: a renamed file keeps its pre-rename
    commits, which is where the "why" usually lives."""
    root = make_repo(tmp_path / "rename")
    commit(root, "create as old name", {"old.py": "x = 1\n" * 20})
    git("mv", "old.py", "new.py", cwd=root)
    git("commit", "-q", "-m", "rename to new", cwd=root)
    commit(root, "edit after rename", {"new.py": "x = 2\n" * 20})

    bundle = harvest(file_node("new.py"), root)

    messages = [c.message for c in bundle.commits]
    assert "create as old name" in messages
    assert "edit after rename" in messages
