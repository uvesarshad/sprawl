"""Tests for the repo-biography exporter (PRD M5 / T5.1-T5.4).

Four things are worth stating up front, because they are what the file is
really testing:

1. **Graceful degradation is a feature, not a fallback.** A graph with no
   excavation at all must render a *complete* page that names what is missing
   and the command that fills it — not a crash, and not a page with silently
   absent sections. Half the cases here run on un-excavated input.
2. **XSS.** Every excavated string reaching the HTML is third party — M2 pulls
   PR titles and issue bodies off GitHub, and commit messages are written by
   whoever sent the PR. A ``scars[].desc`` containing ``</script><img
   onerror=...>`` must come out inert, following the pattern
   ``tests/test_webgl_html.py`` established for node labels.
3. **HTML/markdown parity.** The two renderers are pure functions of one
   :class:`Biography`; a section added to one and not the other is a bug, so
   the section set is asserted on both.
4. **Real git, not a mock.** The end-to-end cases build an actual repository
   with ``git init`` and real commits, because every ranking in this module is
   a function of commit metadata and a fake would test the fake.
"""

from __future__ import annotations

import dataclasses
import html as _html
import json
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import networkx as nx
import pytest

from sprawl.exporters import biography as bio_mod
from sprawl.exporters.biography import (
    MIN_ERA_FRACTION,
    Biography,
    Citation,
    Commit,
    Era,
    GraveEntry,
    LoadBearing,
    MiniMap,
    OldestEntry,
    RepoStats,
    ScarredNode,
    ScarStory,
    build_biography,
    build_graveyard,
    build_minimap,
    dedupe_nodes_by_source,
    find_load_bearing,
    first_touch_index,
    path_commit_counts,
    rank_oldest,
    rank_scarred,
    read_history,
    revert_commits,
    split_eras,
    to_html,
    to_markdown,
    tracked_files,
    write_biography,
)

# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------

HOSTILE = '</script><img src=x onerror="alert(1)"><b>'


def _git(repo: Path, *args: str, **env) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env={
            "PATH": __import__("os").environ.get("PATH", ""),
            "HOME": str(repo),
            "GIT_AUTHOR_NAME": env.get("author", "Ada"),
            "GIT_AUTHOR_EMAIL": "ada@example.com",
            "GIT_COMMITTER_NAME": env.get("author", "Ada"),
            "GIT_COMMITTER_EMAIL": "ada@example.com",
            "GIT_AUTHOR_DATE": env.get("date", "2024-01-01T00:00:00+00:00"),
            "GIT_COMMITTER_DATE": env.get("date", "2024-01-01T00:00:00+00:00"),
        },
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A real git repository with a small but shaped history.

    Three files with different lifetimes, one deletion, one revert, and a
    deliberate two-month gap in the middle so :func:`split_eras` has a real
    boundary to find rather than an invented one.
    """
    root = tmp_path / "demo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")

    def commit(message: str, day: int, files: dict[str, str], author: str = "Ada") -> None:
        for name, body in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        stamp = (datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(days=day)).isoformat()
        _git(root, "add", "-A", date=stamp, author=author)
        _git(root, "commit", "-q", "-m", message, date=stamp, author=author)

    commit("feat: initial engine", 0, {
        "engine.py": "# engine\nvalue = 0\n",
        "README.md": "# demo\n",
        "util.py": "# util\n",
    })
    for day in range(1, 7):
        commit(f"fix: engine bug {day}", day * 3, {"engine.py": f"# engine\nvalue = {day}\n"})
    commit("chore: scratch file", 21, {"scratch.py": "# temporary\n"})
    commit("fix: scratch again", 24, {"scratch.py": "# temporary v2\n"}, author="Grace")
    # A two-month lull, then a second burst — the era boundary.
    commit("feat: rewrite util", 110, {"util.py": "# util v2\n"}, author="Grace")
    for day in range(1, 7):
        commit(f"fix: util regression {day}", 110 + day * 2,
               {"util.py": f"# util v2.{day}\n"}, author="Grace")
    (root / "scratch.py").unlink()
    _git(root, "add", "-A", date="2024-06-01T00:00:00+00:00")
    _git(root, "commit", "-q", "-m", "chore: drop the scratch file",
         date="2024-06-01T00:00:00+00:00")
    commit('Revert "feat: rewrite util"', 160, {"util.py": "# util v2.6 restored\n"})
    return root


def _graph(excavated: bool = True) -> nx.Graph:
    """A small graph shaped like a real one: hub + rationale twin per file."""
    G = nx.Graph()
    G.add_node("engine", label="engine.py", source_file="engine.py",
               source_location="L1", community=0)
    G.add_node("engine_rationale_1", label="engine.py", source_file="engine.py",
               source_location="L1", community=0)
    G.add_node("util", label="util.py", source_file="util.py",
               source_location="L1", community=1)
    G.add_node("readme", label="README.md", source_file="README.md",
               source_location="L1", community=1)
    G.add_node("engine_run", label="run()", source_file="engine.py",
               source_location="L4", community=0)
    G.add_edge("engine", "engine_run")
    G.add_edge("engine", "util")
    G.add_edge("engine_run", "util")
    G.add_edge("util", "readme")
    if not excavated:
        return G
    G.nodes["engine"].update(
        summary="Runs the engine loop.",
        why="Exists because the original inline loop could not be tested.",
        churn_score=0.91,
        scar_count=6,
        gotchas=[
            "value is read before the config loads, so a default of 1 is load-bearing.",
            "the retry counter is 1-indexed to match the log format.",
        ],
        scars=[
            {
                "desc": "The engine silently dropped every event after the first "
                        "when the queue was empty, corrupting a production run.",
                "commit": "a" * 40,
                "pr": 1357,
                "date": "2024-01-04T00:00:00+00:00",
                "confidence": "EXTRACTED",
            },
            {
                "desc": "A docstring typo shipped and lingered.",
                "commit": "b" * 40,
                "confidence": "INFERRED",
            },
        ],
    )
    G.nodes["engine_rationale_1"].update(summary="Engine, again.", churn_score=0.91)
    G.nodes["util"].update(
        summary="Shared helpers.",
        churn_score=0.55,
        scar_count=3,
        scars=[
            {
                "desc": "Forcing the parser to be strict was tried and reverted "
                        "because it broke every legacy caller.",
                "commit": "c" * 40,
                "date": "2024-04-20T00:00:00+00:00",
                "confidence": "EXTRACTED",
            }
        ],
        deprecated={"is": True, "replacement": "engine.py", "since": "v2",
                    "commits": ["d" * 40]},
    )
    return G


@pytest.fixture
def graph() -> nx.Graph:
    return _graph(excavated=True)


@pytest.fixture
def bare_graph() -> nx.Graph:
    return _graph(excavated=False)


COMMUNITIES = {0: ["engine", "engine_rationale_1", "engine_run"], 1: ["util", "readme"]}


# --------------------------------------------------------------------------
# Git mining
# --------------------------------------------------------------------------


def test_read_history_returns_commits_oldest_first_with_paths(repo: Path):
    commits = read_history(repo)
    assert len(commits) >= 15
    assert commits[0].subject == "feat: initial engine"
    assert set(commits[0].paths) == {"engine.py", "README.md", "util.py"}
    dates = [c.when for c in commits]
    assert dates == sorted(dates), "read_history must yield oldest-first"


def test_read_history_on_a_non_repo_returns_empty(tmp_path: Path):
    assert read_history(tmp_path / "nope") == []
    plain = tmp_path / "plain"
    plain.mkdir()
    assert read_history(plain) == []


def test_first_touch_index_keeps_the_earliest_commit_per_path(repo: Path):
    commits = read_history(repo)
    index = first_touch_index(commits)
    assert index["engine.py"].subject == "feat: initial engine"
    assert index["scratch.py"].subject == "chore: scratch file"


def test_revert_commits_finds_gits_own_revert_subject(repo: Path):
    reverts = revert_commits(read_history(repo))
    assert [c.subject for c in reverts] == ['Revert "feat: rewrite util"']


def test_path_commit_counts_counts_each_commit_once_per_path(repo: Path):
    counts = path_commit_counts(read_history(repo))
    assert counts["engine.py"] == 7  # initial + six fixes
    assert counts["README.md"] == 1


# --------------------------------------------------------------------------
# Section: oldest surviving code
# --------------------------------------------------------------------------


def test_oldest_skips_deleted_metadata_and_single_commit_paths(repo: Path, graph):
    commits = read_history(repo)
    present = {"engine.py", "util.py", "README.md"}
    entries = rank_oldest(graph, first_touch_index(commits), present,
                          path_commit_counts(commits))
    paths = [e.source_file for e in entries]
    assert "engine.py" in paths
    assert "scratch.py" not in paths, "a deleted path is not 'still standing'"
    assert "README.md" not in paths, "one-commit paths say nothing"


def test_oldest_breaks_same_day_ties_by_life_not_by_dict_order(repo: Path, graph):
    """The initial commit creates several paths at once; ordering is ours.

    engine.py, util.py and README.md are all born in commit one, so raw age
    cannot separate them. util.py accumulated the most commits since, so it
    leads; README.md never earned a second commit and is dropped entirely.
    """
    commits = read_history(repo)
    counts = path_commit_counts(commits)
    present = {"engine.py", "util.py", "README.md"}
    entries = rank_oldest(graph, first_touch_index(commits), present, counts)
    assert entries, "expected at least one surviving path"
    assert counts["util.py"] > counts["engine.py"]
    assert [e.source_file for e in entries] == ["util.py", "engine.py"]


def test_oldest_prefers_an_excavated_file_over_a_busier_unknown_one(repo: Path, graph):
    """Intent outranks commit count inside the same day — it is what a reader
    can actually be told something about."""
    commits = read_history(repo)
    counts = dict(path_commit_counts(commits))
    counts["README.md"] = 999  # busiest by far, but the graph knows nothing of it
    entries = rank_oldest(graph, first_touch_index(commits),
                          {"engine.py", "util.py", "README.md"}, counts)
    assert entries[0].source_file != "README.md"
    assert "README.md" in [e.source_file for e in entries]


def test_oldest_is_empty_without_history_but_does_not_raise(graph):
    assert rank_oldest(graph, {}, set(), path_commit_counts([])) == []


def test_oldest_entry_age_and_header_age_share_one_reference_point(repo: Path, graph):
    """A24 (26-08-22 regen2 audit): the header's "age" stat
    (`RepoStats.age_days`) measures first-commit-to-last-commit — deterministic,
    independent of wall-clock generation time. `rank_oldest`'s own per-entry
    "X ago" used to measure from `datetime.now()` instead, so the *same*
    first-commit date could read two different ages depending purely on how
    long after the repo's last commit the biography happened to be
    generated — not because the two sentences described different things.
    `build_biography` now anchors both to the repo's own last commit.
    """
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    assert bio.oldest, "fixture repo must produce an oldest-code entry"
    first = bio.oldest[0]
    # This fixture's own first commit ("feat: initial engine") is what
    # engine.py/README.md/util.py are all first-touched by, and the entry
    # that survives rank_oldest's filters is engine.py (busiest since).
    assert first.first_date == bio.stats.first_commit
    # If both ages shared one reference point (the repo's own last commit),
    # the gap between the header's age and this entry's age is exactly the
    # gap between the repo's first and last commit dates — nothing else,
    # and in particular not "how long ago sprawl happened to run".
    assert first.age_days == pytest.approx(bio.stats.age_days, abs=1e-6)
    assert bio_mod._humanise_days(first.age_days) == bio.stats.age_phrase
    # Regenerating the same, unchanged history a week later must not change
    # this entry's stated age — the whole point of anchoring to the repo's
    # own last commit rather than wall-clock "now".
    bio_later = build_biography(
        graph, COMMUNITIES, repo, llm=False, verbose=False,
        now=datetime.now(timezone.utc) + timedelta(days=7),
    )
    assert bio_later.oldest[0].age_days == pytest.approx(first.age_days, abs=1e-6)


# --------------------------------------------------------------------------
# A14: filler / no-narrative oldest entries
# --------------------------------------------------------------------------


def test_is_filler_summary_recognises_the_deterministic_fallback():
    assert bio_mod._is_filler_summary(
        "No module docstring; defines 3 functions (a, b, c)."
    )
    assert bio_mod._is_filler_summary("No module docstring and no top-level definitions.")
    assert not bio_mod._is_filler_summary("Runs the engine loop.")
    assert not bio_mod._is_filler_summary("")


def test_strip_filler_listing_keeps_the_fact_drops_the_name_dump():
    filler = (
        "No module docstring; defines 15 functions (make_inputs, "
        "test_report_contains_header, test_report_contains_corpus_check, "
        "and 12 more)."
    )
    assert (
        bio_mod._strip_filler_listing(filler)
        == "No module docstring; defines 15 functions."
    )


def test_rank_oldest_strips_the_name_dump_from_a_filler_summary(repo: Path, graph):
    """A14: 'No module docstring; defines 15 functions (a, b, c, ...)' is a
    raw name dump standing in for prose. The fact survives; the dump does
    not."""
    commits = read_history(repo)
    graph.nodes["engine"]["summary"] = (
        "No module docstring; defines 15 functions (make_inputs, "
        "test_report_contains_header, test_report_contains_corpus_check, "
        "and 12 more)."
    )
    graph.nodes["engine"]["why"] = ""
    entries = rank_oldest(
        graph, first_touch_index(commits),
        {"engine.py", "util.py", "README.md"}, path_commit_counts(commits),
    )
    engine = next(e for e in entries if e.source_file == "engine.py")
    assert engine.summary == "No module docstring; defines 15 functions."
    assert "make_inputs" not in engine.summary


def test_rank_oldest_gives_an_honest_fallback_when_there_is_nothing_to_say(
    repo: Path, graph
):
    """A14: fastapi's `security/open_id_connect_url.py` rendered a heading
    and a badge with zero prose beneath it — the only entry in its section
    with nothing to say. An entry with no summary and no why at all gets the
    same one-line, honest note the rest of this module already uses for
    'we don't know'."""
    commits = read_history(repo)
    graph.nodes["util"]["summary"] = ""
    graph.nodes["util"].pop("why", None)
    entries = rank_oldest(
        graph, first_touch_index(commits),
        {"engine.py", "util.py", "README.md"}, path_commit_counts(commits),
    )
    util = next(e for e in entries if e.source_file == "util.py")
    assert util.summary == "No narrative excavated for this file yet."


def test_rank_oldest_prefers_real_narrative_over_a_busier_filler_only_file(
    repo: Path, graph
):
    """A14: before this fix, a filler summary was truthy, so it counted as
    'has narrative' in the same-day tie-break and could outrank a file with
    something real to say purely by having more commits since. It must not."""
    commits = read_history(repo)
    graph.nodes["engine"]["summary"] = (
        "No module docstring; defines 20 functions (a, b, c, d, e, f, g, h)."
    )
    graph.nodes["engine"]["why"] = ""
    counts = path_commit_counts(commits)
    counts["engine.py"] = 999  # busiest by far, but has nothing real to say
    entries = rank_oldest(
        graph, first_touch_index(commits),
        {"engine.py", "util.py", "README.md"}, counts,
    )
    assert entries[0].source_file == "util.py", (
        "a filler-only summary must not outrank real narrative just because "
        "it has more commits since"
    )


# --------------------------------------------------------------------------
# Section: most scarred
# --------------------------------------------------------------------------


def test_rank_scarred_requires_a_narrative_not_just_a_count():
    G = nx.Graph()
    G.add_node("counted", label="a.py", source_file="a.py", source_location="L1",
               scar_count=99)
    G.add_node("told", label="b.py", source_file="b.py", source_location="L1",
               scar_count=2,
               scars=[{"desc": "b.py crashed the build for a week.", "commit": "e" * 40}])
    ranked = rank_scarred(G)
    assert [n.source_file for n in ranked] == ["b.py"]


def test_rank_scarred_dedupes_the_rationale_twin(graph):
    ranked = rank_scarred(graph)
    sources = [n.source_file for n in ranked]
    assert sources.count("engine.py") == 1


def test_scarred_display_order_is_scar_count_descending(graph):
    ranked = rank_scarred(graph)
    counts = [n.scar_count for n in ranked]
    assert counts == sorted(counts, reverse=True), (
        "a section called 'the most scarred' must not show a lower count above "
        "a higher one, whatever the selection ranking did"
    )


def test_interesting_stories_outrank_trivia_within_a_node(graph):
    engine = next(n for n in rank_scarred(graph) if n.source_file == "engine.py")
    assert "silently dropped every event" in engine.stories[0].desc
    assert "typo" in engine.stories[-1].desc


def test_story_interest_penalises_trivia_and_rewards_consequence():
    trivia = bio_mod._story_interest("A docstring typo shipped and lingered.")
    real = bio_mod._story_interest(
        "The cache silently served a truncated response forever, corrupting "
        "every rebuild until --force was used."
    )
    assert real > trivia


def test_citations_survive_into_the_story(graph):
    engine = next(n for n in rank_scarred(graph) if n.source_file == "engine.py")
    top = engine.stories[0]
    assert top.citation.pr == 1357
    assert top.citation.sha.startswith("aaaa")
    assert top.confidence == "EXTRACTED"


# --------------------------------------------------------------------------
# A12: the recognised "incidents get pinned" scaffold sentence
# --------------------------------------------------------------------------


def test_trim_scaffold_sentence_cuts_the_recognised_meta_sentence_but_keeps_the_rest():
    text = (
        "detect.py decides what ever reaches the graph, so every filter bug "
        "is silent data loss. This file is where each such incident is "
        "pinned by issue number so the heuristics can keep being tightened "
        "without re-losing files."
    )
    assert bio_mod._trim_scaffold_sentence(text) == (
        "detect.py decides what ever reaches the graph, so every filter bug "
        "is silent data loss."
    )


def test_trim_scaffold_sentence_leaves_a_different_shape_alone():
    """Only the narrow 'this file is where ... is pinned' shape is cut — the
    module's *other* repeated shapes ('became the place ... gets pinned',
    'the pin board for ...') each name a specific kind of bug and carry real
    information, so they are left alone."""
    text = (
        "Added alongside the watch helpers; it then became the pin board "
        "for every silent-data-loss bug in the update/hook rebuild path."
    )
    assert bio_mod._trim_scaffold_sentence(text) == text


def test_trim_scaffold_sentence_never_empties_a_blurb_that_is_only_the_scaffold():
    text = "This file is where each such incident is pinned by issue number."
    assert bio_mod._trim_scaffold_sentence(text) == text


def test_rank_scarred_trims_the_pin_scaffold_sentence_from_why():
    G = nx.Graph()
    G.add_node(
        "a", label="a.py", source_file="a.py", source_location="L1",
        scar_count=3, churn_score=0.5,
        why=(
            "a.py decides what gets through, so every filter bug is a real "
            "bug. This file is where each such incident is pinned by issue "
            "number so the heuristics can keep improving."
        ),
        scars=[
            {
                "desc": "a real production regression that broke every caller.",
                "commit": "a" * 40,
            }
        ],
    )
    node = rank_scarred(G)[0]
    assert "pinned by issue number" not in node.why
    assert "a.py decides what gets through" in node.why


def test_is_test_path_recognises_common_shapes():
    assert bio_mod._is_test_path("tests/test_biography.py")
    assert bio_mod._is_test_path("pkg/__tests__/thing.js")
    assert bio_mod._is_test_path("pkg/thing_test.go")
    assert bio_mod._is_test_path("pkg/thing.spec.ts")
    assert not bio_mod._is_test_path("sprawl/extract.py")
    assert not bio_mod._is_test_path("")


def test_scarred_test_skew_note_flags_an_all_test_file_result():
    """A7: when 'the most scarred' is entirely test files and a production
    file has a comparable-or-higher churn score but no narrative, the page
    must say why — not silently imply test suites are the riskiest code."""
    G = nx.Graph()
    G.add_node("t", label="test_a.py", source_file="tests/test_a.py",
               source_location="L1", scar_count=5, churn_score=0.5,
               scars=[{"desc": "test_a.py crashed CI for a week straight.",
                       "commit": "a" * 40}])
    G.add_node("p", label="core.py", source_file="core.py", source_location="L1",
               churn_score=0.9)
    ranked = rank_scarred(G)
    assert [n.source_file for n in ranked] == ["tests/test_a.py"]
    note = bio_mod._scarred_test_skew_note(G, ranked)
    assert note
    assert "core.py" in note
    assert "test file" in note


def test_scarred_test_skew_note_is_silent_when_production_code_is_represented():
    """A mixed list already shows production code, so no caveat is owed."""
    G = nx.Graph()
    G.add_node("t", label="test_a.py", source_file="tests/test_a.py",
               source_location="L1", scar_count=5,
               scars=[{"desc": "test_a.py crashed CI for a week straight.",
                       "commit": "a" * 40}])
    G.add_node("p", label="core.py", source_file="core.py", source_location="L1",
               scar_count=3,
               scars=[{"desc": "core.py silently corrupted output for months.",
                       "commit": "b" * 40}])
    ranked = rank_scarred(G)
    assert bio_mod._scarred_test_skew_note(G, ranked) == ""


def test_scarred_test_skew_note_is_silent_without_ranked_entries():
    assert bio_mod._scarred_test_skew_note(nx.Graph(), []) == ""


def test_scarred_section_shows_the_test_skew_caveat_in_both_formats():
    ranked = [
        ScarredNode(
            node_id="t", label="test_a.py", source_file="tests/test_a.py",
            scar_count=5, churn_score=0.5,
            stories=[ScarStory(desc="crashed", citation=Citation(sha="a" * 40))],
        )
    ]
    bio = Biography(
        stats=RepoStats(name="x"),
        scarred=ranked,
        scarred_test_skew_note=(
            "core.py has a churn score of 0.90 but carries no narrative yet."
        ),
    )
    html = to_html(bio)
    assert "core.py has a churn score" in html
    md = to_markdown(bio)
    assert "core.py has a churn score" in md


# --------------------------------------------------------------------------
# Section: graveyard
# --------------------------------------------------------------------------


def test_graveyard_collects_deprecated_abandoned_reverted_and_deleted(repo: Path, graph):
    commits = read_history(repo)
    entries = build_graveyard(
        graph, commits, bio_mod.deleted_paths(repo),
        {"engine.py", "util.py", "README.md"}, path_commit_counts(commits),
    )
    kinds = {e.kind for e in entries}
    assert {"deprecated", "abandoned", "revert", "deleted"} <= kinds
    abandoned = next(e for e in entries if e.kind == "abandoned")
    assert "tried and reverted" in abandoned.detail
    deleted = next(e for e in entries if e.kind == "deleted")
    assert "scratch.py" in deleted.title


def test_graveyard_does_not_treat_a_fixed_bug_as_an_abandonment():
    """The regex is precision-first: 'silently deleted' is a bug, not a grave."""
    G = nx.Graph()
    G.add_node("a", label="a.py", source_file="a.py", source_location="L1", scars=[
        {"desc": "Env-dir pruning silently deleted real source trees.", "commit": "f" * 40},
    ])
    entries = build_graveyard(G, [], [], {"a.py"}, path_commit_counts([]))
    assert not [e for e in entries if e.kind == "abandoned"]


def test_graveyard_groups_a_multi_file_deletion_into_one_headstone(repo: Path):
    commit = Commit(sha="9" * 40, date="2024-06-01T00:00:00+00:00", author="Ada",
                    subject="chore: remove the old engine")
    deletions = [("old/a.py", commit), ("old/b.py", commit), ("old/c.py", commit)]
    counts = {"old/a.py": 5, "old/b.py": 4, "old/c.py": 3}
    entries = build_graveyard(nx.Graph(), [], deletions, set(), counts)
    graves = [e for e in entries if e.kind == "deleted"]
    assert len(graves) == 1
    assert "3 files" in graves[0].detail
    # A2: `life` (12) is a *sum* of each path's own independent commit count
    # (5 + 4 + 3) — not a measure of history *shared between* the files, and
    # the wording must not claim otherwise.
    assert "12" in graves[0].detail
    assert "history between them" not in graves[0].detail
    # A23 (26-08-22 regen2 audit): "(summed per file, not shared history)"
    # used to be repeated inline in every such entry's own detail sentence —
    # spec-speak a reader meets once per grouped deletion. It no longer lives
    # in the per-entry text at all; the same clarification is now stated once,
    # as a caption on the "Deleted" subsection itself (see the render test
    # below), not per entry.
    assert "not shared history" not in graves[0].detail
    bio = Biography(stats=RepoStats(name="x"), graveyard=entries)
    for text in (to_html(bio), to_markdown(bio)):
        assert "not a measure of history the files share" in text


def test_graveyard_abandonment_does_not_claim_a_live_file_is_gone():
    """A2: a scar narrating an abandoned *approach* inside a file that is
    still tracked must not read as a claim that the file itself is gone —
    the section's own framing must never contradict `present` (a stand-in
    for `git cat-file -e HEAD:<path>` succeeding).
    """
    G = nx.Graph()
    G.add_node("a", label="a.py", source_file="a.py", source_location="L1", scars=[
        {"desc": "Forcing the parser to be strict was tried and reverted "
                 "because it broke every legacy caller.",
         "commit": "c" * 40},
    ])
    entries = build_graveyard(G, [], [], {"a.py"}, path_commit_counts([]))
    abandoned = next(e for e in entries if e.kind == "abandoned")
    assert abandoned.title == "a.py"
    assert abandoned.still_present is True, (
        "a.py is in `present` — the entry must record that the file survived"
    )
    html = to_html(Biography(stats=RepoStats(name="x"), graveyard=entries))
    assert "did not survive, not the file itself" in html
    md = to_markdown(Biography(stats=RepoStats(name="x"), graveyard=entries))
    assert "did not survive, not the file itself" in md


def test_graveyard_abandonment_of_a_truly_gone_file_has_no_still_present_caveat():
    """The converse: when the file really is absent from `present`, nothing
    should claim it is still around."""
    G = nx.Graph()
    G.add_node("a", label="a.py", source_file="a.py", source_location="L1", scars=[
        {"desc": "The old cache layer was abandoned in favour of the new one.",
         "commit": "d" * 40},
    ])
    entries = build_graveyard(G, [], [], set(), path_commit_counts([]))
    abandoned = next(e for e in entries if e.kind == "abandoned")
    assert abandoned.still_present is False
    html = to_html(Biography(stats=RepoStats(name="x"), graveyard=entries))
    assert "did not survive, not the file itself" not in html


def test_graveyard_abandoned_section_is_titled_as_approaches_not_files():
    """A14: the "Abandoned" graveyard category used to include files still
    in the tree (confirmed live: 3/10 sprawl entries, 2/10 fastapi), with
    only a per-entry apology caption disclosing it — the category name
    itself still read as "these files are dead". Both renderers now title
    the section/badges "abandoned approach(es)", which is honest regardless
    of whether the file happens to still exist."""
    G = nx.Graph()
    G.add_node("a", label="a.py", source_file="a.py", source_location="L1", scars=[
        {"desc": "Forcing the parser to be strict was tried and reverted "
                 "because it broke every legacy caller.",
         "commit": "c" * 40},
    ])
    entries = build_graveyard(G, [], [], {"a.py"}, path_commit_counts([]))
    bio = Biography(stats=RepoStats(name="x"), graveyard=entries)
    html = to_html(bio)
    md = to_markdown(bio)
    assert "Abandoned approaches" in html
    assert "Abandoned approaches" in md
    assert ">Abandoned<" not in html
    assert "### Abandoned (" not in md
    # The per-entry badge/word also reads as a noun phrase, not the bare
    # adjective "abandoned" that implied the file itself was gone.
    assert "abandoned approach" in html.lower()


def test_deleted_paths_and_graveyard_are_rename_aware(tmp_path: Path):
    """A2: a bulk `git mv` must never be presented as a death.

    Reproduces this repo's own graphify -> sprawl shape at fixture scale: one
    file created, touched once, then moved with `git mv`. Without rename
    detection (``-M``), git reports that move as a delete of the old path
    plus an add of the new one, and the old path would wrongly enter the
    graveyard's "deleted" bucket even though its content is alive under the
    new name.
    """
    root = tmp_path / "renamed"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")

    def commit(message: str, day: int, files: dict[str, str] | None = None,
               moves: list[tuple[str, str]] | None = None) -> None:
        for name, body in (files or {}).items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        stamp = (datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(days=day)).isoformat()
        if moves:
            for src, dst in moves:
                _git(root, "mv", src, dst, date=stamp)
        _git(root, "add", "-A", date=stamp)
        _git(root, "commit", "-q", "-m", message, date=stamp)

    commit("feat: initial module", 0, {"old_name/core.py": "value = 1\n" * 5})
    commit("fix: core bug", 5, {"old_name/core.py": "value = 2\n" * 5})
    commit("refactor!: rename old_name -> new_name", 10,
           moves=[("old_name", "new_name")])

    deletions = bio_mod.deleted_paths(root)
    assert not any(p == "old_name/core.py" for p, _c in deletions), (
        "a rename-aware git log must not report the pre-move path as deleted"
    )

    commits = read_history(root)
    present = tracked_files(root)
    counts = path_commit_counts(commits)
    entries = build_graveyard(nx.Graph(), commits, deletions, present, counts)
    assert not any(
        e.kind == "deleted" and "old_name/core.py" in e.title for e in entries
    )


def test_rename_chains_and_first_touch_index_follow_a_git_mv(tmp_path: Path):
    """A8: "oldest code still standing" must date a renamed file from its
    true creation, not from the day it last acquired its current name."""
    root = tmp_path / "renamed"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")

    def commit(message: str, day: int, files: dict[str, str] | None = None,
               moves: list[tuple[str, str]] | None = None) -> None:
        for name, body in (files or {}).items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        stamp = (datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(days=day)).isoformat()
        if moves:
            for src, dst in moves:
                _git(root, "mv", src, dst, date=stamp)
        _git(root, "add", "-A", date=stamp)
        _git(root, "commit", "-q", "-m", message, date=stamp)

    commit("feat: initial module", 0, {"old_name/core.py": "value = 1\n" * 5})
    commit("fix: core bug", 5, {"old_name/core.py": "value = 2\n" * 5})
    commit("refactor!: rename old_name -> new_name", 10,
           moves=[("old_name", "new_name")])
    commit("fix: new_name touch-up", 15, {"new_name/core.py": "value = 3\n" * 5})

    commits = read_history(root)
    chains = bio_mod.rename_chains(root)
    assert chains.get("new_name/core.py") == "old_name/core.py"

    naive = first_touch_index(commits)
    assert naive["new_name/core.py"].subject != "feat: initial module", (
        "sanity check: without rename-awareness the bug reproduces"
    )

    aware = first_touch_index(commits, chains)
    assert aware["new_name/core.py"].subject == "feat: initial module"

    present = tracked_files(root)
    counts = path_commit_counts(commits)
    oldest = rank_oldest(nx.Graph(), aware, present, counts)
    assert oldest and oldest[0].source_file == "new_name/core.py"
    assert oldest[0].first_subject == "feat: initial module"


def test_path_commit_counts_rolls_renamed_history_onto_the_current_name(tmp_path: Path):
    """A9: a renamed file's *touch count*, not just its age, must survive a
    `git mv` — reproduces this repo's own graphify -> sprawl shape, where the
    renamed file (unlike the fixture above) gets no further commits under its
    new name at all.

    Without ``chains``, ``path_commit_counts`` only ever sees commits filed
    under the exact path asked for. A file with real history under an old
    name but zero commits since the rename then counts as touched exactly
    once (the rename commit itself) — which is indistinguishable from a file
    added and never touched again, and ``rank_oldest``'s own
    ``touches < 2`` filter drops it before its age ever gets compared to
    anything.
    """
    root = tmp_path / "renamed-quiet"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")

    def commit(message: str, day: int, files: dict[str, str] | None = None,
               moves: list[tuple[str, str]] | None = None) -> None:
        for name, body in (files or {}).items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        stamp = (datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(days=day)).isoformat()
        if moves:
            for src, dst in moves:
                _git(root, "mv", src, dst, date=stamp)
        _git(root, "add", "-A", date=stamp)
        _git(root, "commit", "-q", "-m", message, date=stamp)

    commit("feat: initial module", 0, {"old_name/core.py": "value = 1\n" * 5})
    commit("fix: core bug 1", 1, {"old_name/core.py": "value = 2\n" * 5})
    commit("fix: core bug 2", 2, {"old_name/core.py": "value = 3\n" * 5})
    commit("refactor!: rename old_name -> new_name", 3,
           moves=[("old_name", "new_name")])
    # Deliberately no commits after the rename — this is what the fixture in
    # test_rename_chains_and_first_touch_index_follow_a_git_mv did not cover.

    commits = read_history(root)
    chains = bio_mod.rename_chains(root)

    naive = path_commit_counts(commits)
    assert naive["new_name/core.py"] == 1, (
        "sanity check: without rename-awareness the bug reproduces — the "
        "path is credited with only the rename commit itself"
    )

    aware = path_commit_counts(commits, chains)
    assert aware["new_name/core.py"] == 4, (
        "all three pre-rename commits, plus the rename commit itself, must "
        "roll forward onto the current name"
    )


def test_build_biography_surfaces_a_renamed_well_touched_production_file_as_oldest(
    tmp_path: Path,
):
    """A9 integration: the full `build_biography` orchestration, not just
    `rank_oldest` in isolation, must let a renamed, well-touched,
    summary-carrying production file win an "oldest code still standing"
    slot over younger, shorter-lived test-named files.

    This is deliberately shaped like sprawl's own graphify -> sprawl rename:
    the production file is created on day one, accrues real history under
    its old name, is renamed via `git mv`, and — the detail that let both
    the unit-level `rank_oldest` tests and the previous `path_commit_counts`
    fixture above pass while the live CLI still failed — gets *no further
    commits at all* under its new name. A regression here means
    `first_touch_index` and/or `path_commit_counts` are no longer being
    threaded the same `rename_chains(...)` map inside `build_biography`
    itself, even if each function is individually correct in isolation.
    """
    root = tmp_path / "renamed-e2e"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")

    def commit(message: str, day: int, files: dict[str, str] | None = None,
               moves: list[tuple[str, str]] | None = None) -> None:
        for name, body in (files or {}).items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        stamp = (datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(days=day)).isoformat()
        if moves:
            for src, dst in moves:
                _git(root, "mv", src, dst, date=stamp)
        _git(root, "add", "-A", date=stamp)
        _git(root, "commit", "-q", "-m", message, date=stamp)

    # The production file: born day one, real history, renamed early, then
    # left alone — exactly the shape that hid the bug from every fixture
    # that happened to add one more commit after the `git mv`.
    commit("feat: initial module", 0, {"legacy/core.py": "value = 1\n" * 5})
    commit("fix: core bug 1", 1, {"legacy/core.py": "value = 2\n" * 5})
    commit("fix: core bug 2", 2, {"legacy/core.py": "value = 3\n" * 5})
    commit("fix: core bug 3", 3, {"legacy/core.py": "value = 4\n" * 5})
    commit("refactor!: rename legacy -> prod", 4, moves=[("legacy", "prod")])

    # Several younger, shorter-lived test-named files that would otherwise
    # fill every "oldest code" slot.
    commit("feat: add test_a", 20, {"tests/test_a.py": "def test_a(): pass\n"})
    commit("fix: test_a tweak", 21, {"tests/test_a.py": "def test_a(): assert True\n"})
    commit("feat: add test_b", 22, {"tests/test_b.py": "def test_b(): pass\n"})
    commit("fix: test_b tweak", 23, {"tests/test_b.py": "def test_b(): assert True\n"})

    G = nx.Graph()
    G.add_node("prod_core", label="core.py", source_file="prod/core.py",
               source_location="L1", community=0,
               summary="The core module this repo is built around.",
               why="Exists because the original inline version could not be tested.",
               churn_score=0.9, scar_count=3)
    G.add_node("test_a", label="test_a.py", source_file="tests/test_a.py",
               source_location="L1", community=1)
    G.add_node("test_b", label="test_b.py", source_file="tests/test_b.py",
               source_location="L1", community=1)

    bio = build_biography(G, {0: ["prod_core"], 1: ["test_a", "test_b"]}, root,
                          repo_name="renamed-e2e", llm=False, verbose=False)

    paths = [e.source_file for e in bio.oldest]
    assert "prod/core.py" in paths, (
        f"renamed production file should have won an oldest-code slot; got {paths}"
    )
    assert paths[0] == "prod/core.py", (
        "it should also lead the section: oldest first_touch date, real "
        "excavated data, and by far the most accumulated history"
    )


# --------------------------------------------------------------------------
# Section: load-bearing hack
# --------------------------------------------------------------------------


def test_load_bearing_uses_file_level_not_hub_only_centrality(graph):
    entry, reason = find_load_bearing(graph)
    assert reason == ""
    assert entry is not None
    assert entry.source_file == "engine.py"
    # engine.py's hub has degree 2; its symbol adds 2 more. The file-level sum
    # is what the metric must use.
    assert entry.degree >= 4


def test_load_bearing_keeps_a_gotcha_free_node_eligible():
    G = nx.Graph()
    G.add_node("a", label="a.py", source_file="a.py", source_location="L1",
               churn_score=0.9)
    G.add_node("b", label="b.py", source_file="b.py", source_location="L1",
               churn_score=0.1)
    G.add_edge("a", "b")
    entry, reason = find_load_bearing(G)
    assert entry is not None and entry.source_file == "a.py", reason


def test_load_bearing_reports_why_it_is_empty_without_churn(bare_graph):
    entry, reason = find_load_bearing(bare_graph)
    assert entry is None
    assert "excavate" in reason


def test_load_bearing_skips_vendored_paths():
    G = nx.Graph()
    G.add_node("v", label="x.min.js", source_file="vendor/x.min.js",
               source_location="L1", churn_score=1.0, gotchas=["a", "b", "c"])
    G.add_node("r", label="real.py", source_file="real.py", source_location="L1",
               churn_score=0.2)
    G.add_edge("v", "r")
    entry, _reason = find_load_bearing(G)
    assert entry is not None and entry.source_file == "real.py"


def test_load_bearing_a_near_tied_test_file_no_longer_wins_via_gotchas_alone():
    """A12: this used to be exactly the A7 case below — a test file winning
    the single load-bearing slot purely because, on this repo, only test
    nodes carry any gotchas, with a production file scoring as high on churn
    x centrality alone losing only for lacking one — and the page crowned
    that test file and then disqualified it with a caveat in the same
    breath. Selection now discounts a test file's score
    (`TEST_FILE_SELECTION_PENALTY`), so a genuinely comparable production
    file wins the slot outright instead of needing to be disclaimed."""
    G = nx.Graph()
    G.add_node("t", label="test_a.py", source_file="tests/test_a.py",
               source_location="L1", churn_score=0.9, gotchas=["watch this"])
    G.add_node("p", label="core.py", source_file="core.py", source_location="L1",
               churn_score=0.9)
    G.add_edge("t", "p")
    entry, reason = find_load_bearing(G)
    assert entry is not None and entry.source_file == "core.py", reason
    assert entry.test_skew_note == ""


def test_load_bearing_still_flags_a_dominant_test_file_that_survives_the_discount():
    """A12's discount is not a ban: a test file whose measured churn/gotcha
    history genuinely, not marginally, dominates every production candidate
    still wins the slot — and the A7 caveat still explains that on churn x
    centrality alone (the factor every candidate shares) a production file
    was comparable, so a reader is not left thinking test suites are
    unconditionally this codebase's riskiest code."""
    G = nx.Graph()
    G.add_node(
        "t", label="test_a.py", source_file="tests/test_a.py", source_location="L1",
        churn_score=0.9, gotchas=[f"watch this {i}" for i in range(5)],
    )
    G.add_node("p", label="core.py", source_file="core.py", source_location="L1",
               churn_score=0.9)
    G.add_edge("t", "p")
    entry, reason = find_load_bearing(G)
    assert entry is not None and entry.source_file == "tests/test_a.py", reason
    assert entry.test_skew_note
    assert "core.py" in entry.test_skew_note
    assert "test file" in entry.test_skew_note


def test_load_bearing_has_no_test_skew_note_when_the_winner_is_production_code():
    entry, _reason = find_load_bearing(_graph(excavated=True))
    assert entry is not None and entry.source_file == "engine.py"
    assert entry.test_skew_note == ""


def test_load_bearing_section_shows_the_test_skew_caveat_in_both_formats():
    lb = LoadBearing(
        node_id="t", label="test_a.py", source_file="tests/test_a.py",
        score=1.8, churn_score=0.9, centrality=1.0, degree=1,
        test_skew_note="core.py scores as high or higher on churn x centrality.",
    )
    bio = Biography(stats=RepoStats(name="x"), load_bearing=lb)
    html = to_html(bio)
    assert "core.py scores as high or higher" in html
    md = to_markdown(bio)
    assert "core.py scores as high or higher" in md


def test_build_biography_load_bearing_test_skew_note_reaches_the_page(tmp_path: Path):
    """A7 integration: the caption above is unit-tested by handing a
    hand-built `LoadBearing` (with `test_skew_note` already set) straight to
    `to_html`/`to_markdown`, which cannot see whether `build_biography`'s own
    orchestration — `find_load_bearing(G)` -> `bio.load_bearing = winner` —
    actually produces and threads that note in the first place. Runs the
    full pipeline instead, on a small graph shaped so a test file's measured
    gotcha history genuinely (not just marginally — see A12's
    `TEST_FILE_SELECTION_PENALTY`) dominates and it still wins the
    load-bearing slot."""
    root = tmp_path / "skew"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")

    def commit(message: str, day: int, files: dict[str, str]) -> None:
        for name, body in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        stamp = (datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(days=day)).isoformat()
        _git(root, "add", "-A", date=stamp)
        _git(root, "commit", "-q", "-m", message, date=stamp)

    commit("feat: initial", 0, {"core.py": "value = 1\n", "tests/test_core.py": "x = 1\n"})
    commit("fix: core bug", 1, {"core.py": "value = 2\n"})
    commit("fix: test tweak", 2, {"tests/test_core.py": "x = 2\n"})

    G = nx.Graph()
    G.add_node("t", label="test_core.py", source_file="tests/test_core.py",
               source_location="L1", community=0, churn_score=0.9,
               gotchas=[f"watch this {i}" for i in range(5)])
    G.add_node("p", label="core.py", source_file="core.py", source_location="L1",
               community=0, churn_score=0.9)
    G.add_edge("t", "p")

    bio = build_biography(G, {0: ["t", "p"]}, root, repo_name="skew",
                          llm=False, verbose=False)

    assert bio.load_bearing is not None
    assert bio.load_bearing.source_file == "tests/test_core.py"
    assert bio.load_bearing.test_skew_note, (
        "find_load_bearing computed the note but build_biography lost it, "
        "or the winner isn't the test file this fixture is shaped to produce"
    )
    assert "core.py" in bio.load_bearing.test_skew_note

    # Substring rather than the full note: markdown escapes the underscore
    # in `test_core.py` (`test\_core.py`), so the raw note text is not a
    # literal substring of `to_markdown`'s output even though it rendered.
    needle = "scores as high or higher on churn x centrality"
    html = to_html(bio)
    assert needle in html
    md = to_markdown(bio)
    assert needle in md


# --------------------------------------------------------------------------
# A13: cross-file scar-citation deduplication
# --------------------------------------------------------------------------


def test_dedupe_shared_scar_citations_prefers_the_production_file():
    """A13: measured live on a real fastapi run — `tests/test_jsonable_encoder.py`
    reprinted five incidents verbatim that `encoders.py`'s own card already
    told in full, since a test file and the module it tests share commits by
    construction. The production file keeps the story; the test file's
    duplicate is pruned and replaced with a short cross-reference note —
    regardless of which one sorts first in `bio.scarred` (display order is
    by `scar_count`, not production-before-test)."""
    shared = ScarStory(desc="a real regression in encoding", citation=Citation(sha="a" * 40))
    own = ScarStory(desc="a test-only flake fixed", citation=Citation(sha="b" * 40))
    scarred = [
        # The test file sorts *first* here (higher scar_count) — the fix must
        # not depend on page order.
        ScarredNode(
            node_id="t", label="test_jsonable_encoder.py",
            source_file="tests/test_jsonable_encoder.py",
            scar_count=5, churn_score=0.5, stories=[shared, own],
        ),
        ScarredNode(
            node_id="p", label="encoders.py", source_file="encoders.py",
            scar_count=3, churn_score=0.7, stories=[shared],
        ),
    ]
    bio = Biography(stats=RepoStats(name="x"), scarred=scarred)
    bio_mod._dedupe_shared_scar_citations(bio)

    test_node = next(n for n in bio.scarred if n.source_file.startswith("tests/"))
    prod_node = next(n for n in bio.scarred if n.source_file == "encoders.py")
    # The production file's story survives untouched.
    assert prod_node.stories == [shared]
    assert prod_node.shared_scars_note == ""
    # The test file keeps its own non-duplicate story and loses the shared
    # one, with a note explaining where it is told in full.
    assert test_node.stories == [own]
    assert test_node.shared_scars_note
    assert "encoders.py" in test_node.shared_scars_note

    html = to_html(bio)
    assert "already narrated in full above" in html
    md = to_markdown(bio)
    assert "already narrated in full above" in md
    # The deduped commit's full description is not reprinted under the test
    # file in either format.
    assert html.count("a real regression in encoding") == 1
    assert md.count("a real regression in encoding") == 1


def test_dedupe_shared_scar_citations_leaves_two_production_files_alone():
    """Two production files sharing a commit is not the A13 problem (no
    file here is a test), so nothing should be pruned."""
    shared = ScarStory(desc="a shared regression", citation=Citation(sha="c" * 40))
    scarred = [
        ScarredNode(node_id="a", label="a.py", source_file="a.py",
                    scar_count=3, churn_score=0.5, stories=[shared]),
        ScarredNode(node_id="b", label="b.py", source_file="b.py",
                    scar_count=2, churn_score=0.4, stories=[shared]),
    ]
    bio = Biography(stats=RepoStats(name="x"), scarred=scarred)
    bio_mod._dedupe_shared_scar_citations(bio)
    assert bio.scarred[0].stories == [shared]
    assert bio.scarred[1].stories == [shared]
    assert bio.scarred[0].shared_scars_note == bio.scarred[1].shared_scars_note == ""


# --------------------------------------------------------------------------
# A12: cross-section deduplication
# --------------------------------------------------------------------------


def test_dedupe_cross_section_narrative_prunes_a_load_bearing_duplicate_of_a_scarred_card():
    """Measured live on this repo: tests/test_languages.py is both 'the most
    scarred' and 'the load-bearing hack', and both cards carried the same
    `why` sentence and the same lead story citing the same commit."""
    shared_story = ScarStory(desc="a real regression", citation=Citation(sha="a" * 40))
    other_story = ScarStory(desc="a second, different incident", citation=Citation(sha="b" * 40))
    scarred = [
        ScarredNode(
            node_id="n", label="shared.py", source_file="shared.py",
            scar_count=5, churn_score=0.9, why="Why shared.py exists.",
            stories=[shared_story, other_story],
        )
    ]
    load_bearing = LoadBearing(
        node_id="n", label="shared.py", source_file="shared.py",
        score=1.0, churn_score=0.9, centrality=0.5, degree=10,
        why="Why shared.py exists.",
        stories=[shared_story, other_story],
    )
    bio = Biography(stats=RepoStats(name="x"), scarred=scarred, load_bearing=load_bearing)
    bio_mod._dedupe_cross_section_narrative(bio)
    # Markdown has no cross-reference chip the way HTML's note_appearance
    # does, so the duplicate paragraph is replaced with a plain-text pointer
    # rather than just vanishing — correct in both renderers with no
    # format-specific logic.
    assert bio.load_bearing.why == (
        'See the most scarred code section above — "Why shared.py exists."'
    )
    assert bio.load_bearing.stories == [], (
        "both stories were already cited in the most-scarred card above"
    )
    # The card the duplicate was pruned from is untouched.
    assert bio.scarred[0].why == "Why shared.py exists."
    assert bio.scarred[0].stories == [shared_story, other_story]


def test_dedupe_cross_section_narrative_prunes_a_graveyard_duplicate_of_a_scarred_citation():
    citation = Citation(sha="c" * 40)
    story = ScarStory(desc="an approach was tried and reverted", citation=citation)
    scarred = [
        ScarredNode(
            node_id="n", label="x.py", source_file="x.py",
            scar_count=1, churn_score=0.3, stories=[story],
        )
    ]
    graveyard = [
        GraveEntry(
            kind="abandoned", title="x.py",
            detail="an approach was tried and reverted", citation=citation,
        ),
        GraveEntry(
            kind="deleted", title="y.py, z.py",
            detail="2 files removed together", citation=Citation(sha="d" * 40),
        ),
    ]
    bio = Biography(stats=RepoStats(name="x"), scarred=scarred, graveyard=graveyard)
    bio_mod._dedupe_cross_section_narrative(bio)
    assert [e.kind for e in bio.graveyard] == ["deleted"], (
        "the abandoned entry duplicated the most-scarred card's own citation"
    )


def test_dedupe_cross_section_narrative_clears_a_repeated_oldest_blurb_in_a_later_card():
    oldest = [
        OldestEntry(
            source_file="x.py", label="x.py", first_sha="a" * 40,
            first_date="2024-01-01T00:00:00+00:00", first_subject="feat: x",
            age_days=500.0, commits_since=10,
            why="x.py exists to do the one thing nothing else does.",
        )
    ]
    scarred = [
        ScarredNode(
            node_id="n", label="x.py", source_file="x.py",
            scar_count=2, churn_score=0.4,
            why="x.py exists to do the one thing nothing else does.",
            stories=[ScarStory(desc="a real incident", citation=Citation(sha="b" * 40))],
        )
    ]
    bio = Biography(stats=RepoStats(name="x"), oldest=oldest, scarred=scarred)
    bio_mod._dedupe_cross_section_narrative(bio)
    assert bio.oldest[0].why == "x.py exists to do the one thing nothing else does."
    assert bio.scarred[0].why == (
        'See the oldest surviving code section above — '
        '"x.py exists to do the one thing nothing else does."'
    ), "the oldest section above already showed this exact text"


def test_dedupe_cross_section_narrative_leaves_distinct_content_alone():
    scarred = [
        ScarredNode(
            node_id="n", label="x.py", source_file="x.py",
            scar_count=1, churn_score=0.2, why="one story",
            stories=[ScarStory(desc="incident", citation=Citation(sha="a" * 40))],
        )
    ]
    load_bearing = LoadBearing(
        node_id="n2", label="y.py", source_file="y.py",
        score=1.0, churn_score=0.5, centrality=0.5, degree=5,
        why="a completely different file's story",
        stories=[ScarStory(desc="unrelated", citation=Citation(sha="b" * 40))],
    )
    bio = Biography(stats=RepoStats(name="x"), scarred=scarred, load_bearing=load_bearing)
    bio_mod._dedupe_cross_section_narrative(bio)
    assert bio.scarred[0].why == "one story"
    assert bio.load_bearing.why == "a completely different file's story"
    assert len(bio.load_bearing.stories) == 1


def test_build_biography_dedupes_cross_section_narrative_end_to_end(tmp_path: Path):
    """The wiring in build_biography, not just the helper in isolation: a
    node that wins both 'most scarred' and 'the load-bearing hack' must not
    show the same why-text and the same lead citation twice."""
    root = tmp_path / "demo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "a.py").write_text("value = 0\n", encoding="utf-8")
    _git(root, "add", "-A", date="2024-01-01T00:00:00+00:00")
    _git(root, "commit", "-q", "-m", "feat: a", date="2024-01-01T00:00:00+00:00")
    for day in range(1, 4):
        (root / "a.py").write_text(f"value = {day}\n", encoding="utf-8")
        stamp = f"2024-01-0{day + 1}T00:00:00+00:00"
        _git(root, "add", "-A", date=stamp)
        _git(root, "commit", "-q", "-m", f"fix: a bug {day}", date=stamp)
    sha = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()

    G = nx.Graph()
    G.add_node(
        "a", label="a.py", source_file="a.py", source_location="L1", community=0,
        why="a.py is the one place every load-bearing bug lands.",
        churn_score=0.9, scar_count=3, gotchas=["it is easy to get this wrong."],
        scars=[
            {
                "desc": "a.py silently corrupted every downstream read for a week.",
                "commit": sha, "date": "2024-01-04T00:00:00+00:00",
            }
        ],
    )
    # find_load_bearing weighs centrality (summed degree over the file's own
    # nodes) — a single isolated node scores zero regardless of churn, so a
    # neighbour is needed for "a" to be eligible to win the section at all.
    G.add_node("b", label="b.py", source_file="b.py", source_location="L1", community=0)
    G.add_edge("a", "b")
    bio = build_biography(G, {0: ["a", "b"]}, root, llm=False, verbose=False)
    assert bio.scarred and bio.load_bearing
    assert bio.load_bearing.source_file == "a.py"
    # "a.py" is old enough to also lead the oldest-code section (page order:
    # oldest, scarred, load-bearing), so that is the appearance every later
    # section's cross-reference points back to.
    assert bio.oldest and bio.oldest[0].source_file == "a.py"
    # A10: "the most scarred" is the first later section to duplicate the
    # oldest-code blurb, so it — not load-bearing — carries the one full
    # "See <section> above" pointer; load-bearing's own duplicate of the
    # exact same section collapses to the shortened repeat form instead of
    # restating the same sentence a third time.
    assert bio.scarred[0].why.startswith(
        "See the oldest surviving code section above — "
    ), "duplicated an earlier card's own why text instead of pointing back to it"
    assert bio.load_bearing.why.startswith(f"{bio_mod._XREF_REPEAT_PREFIX} — ")
    # A8: the pointer now carries a real excerpt of what was already said,
    # not a bare content-free stub.
    assert bio.oldest[0].why[:20] in bio.scarred[0].why
    assert bio.oldest[0].why[:20] in bio.load_bearing.why
    assert bio.load_bearing.stories == [], "duplicated the most-scarred card's own citation"
    # The page still cross-references the sections (note_appearance) — and,
    # since markdown has no equivalent chip, so does the plain-text note in
    # `why` above, which both renderers print without any special-casing.
    html = to_html(bio)
    assert 'class="badge xref"' in html
    md = to_markdown(bio)
    assert "See the oldest surviving code section above" in md


# --------------------------------------------------------------------------
# Section: timeline
# --------------------------------------------------------------------------


def test_split_eras_cuts_at_the_real_lull(repo: Path):
    commits = read_history(repo)
    eras = split_eras(commits, max_eras=3, min_fraction=0.1)
    assert len(eras) >= 2
    # The engineered 86-day gap must be a boundary: no era may span it.
    for era in eras:
        span = (era[-1].when - era[0].when).days
        assert span < 80, f"an era spans the deliberate lull: {span} days"


def test_split_eras_never_manufactures_a_tiny_era(repo: Path):
    commits = read_history(repo)
    eras = split_eras(commits, max_eras=6, min_fraction=0.2)
    minimum = max(2, int(len(commits) * 0.2))
    assert all(len(e) >= minimum for e in eras)


def test_split_eras_degrades_on_a_trivial_history():
    assert split_eras([]) == []
    one = [Commit(sha="a" * 40, date="2024-01-01T00:00:00+00:00", author="A", subject="x")]
    assert split_eras(one) == [one]


def test_split_eras_subdivides_a_disproportionately_large_era():
    """A22: on fastapi's real biography, one era held 71% of the project's
    7,644 commits in a single undifferentiated block while its five siblings
    covered much shorter spans — the whole-history boundary pass spends its
    fixed budget on the biggest gaps *anywhere*, so five external lulls can
    out-compete a real internal lull inside what should be several eras.

    This builds an analogous shape at unit-test scale: five well-separated
    10-commit eras (60-day gaps) plus one 200-commit block containing its own
    internal lull (20 days — real, but smaller than every external gap, so
    the whole-history pass's 5-boundary budget is entirely spent on the five
    external gaps and none is left for the internal one). Without the A22
    fix this stays one 200-commit era; with it, `_subdivide_oversized` gives
    that block a second, budgeted lull-detection pass using the exact same
    algorithm, respecting the *same* absolute min-size floor throughout.
    """
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)

    def block(start: datetime, n: int, cycle=(4, 5, 6)) -> tuple[list[datetime], datetime]:
        # A varied (not perfectly uniform) step pattern, like real commit
        # timestamps: uniform spacing would tie every gap and make the
        # boundary search's tie-break (not its lull-finding) the only thing
        # under test.
        stamps = []
        t = start
        for i in range(n):
            stamps.append(t)
            t += timedelta(hours=cycle[i % len(cycle)])
        return stamps, t

    when = base
    stamps: list[datetime] = []
    for _ in range(5):
        chunk, when = block(when, 10)
        stamps += chunk
        when += timedelta(days=60)  # external lull: bigger than the internal one below
    chunk, when = block(when, 100)
    stamps += chunk
    when += timedelta(days=20)  # internal lull: real, but smaller than every external one
    chunk, _when = block(when, 100)
    stamps += chunk

    commits = [
        Commit(sha=f"{i:040x}", date=ts.isoformat(), author="a", subject="c")
        for i, ts in enumerate(stamps)
    ]
    eras = split_eras(commits, max_eras=6)
    min_size = max(2, int(len(commits) * MIN_ERA_FRACTION))

    assert sum(len(e) for e in eras) == len(commits), "no commit lost or duplicated"
    assert all(len(e) >= min_size for e in eras), "the tiny-era floor holds everywhere"
    # The 200-commit block must have been broken into more than one era —
    # this is the actual A22 assertion, not just the invariant above.
    assert len(eras) > 6, f"the oversized block was never subdivided: {[len(e) for e in eras]}"
    # And the split happened *inside* the 200-commit block, not by shaving
    # the five small eras (which are exactly at the floor and must survive
    # whole).
    assert [len(e) for e in eras[:5]] == [10, 10, 10, 10, 10]
    assert sum(len(e) for e in eras[5:]) == 200


def test_subdivide_oversized_recurses_until_no_era_dominates_history():
    """A15: on a real fastapi run, the A22 fix above gave a 71%-share era one
    internal split, but the sparsest gap it found was lopsided (most of a
    2.5-year steady-maintenance stretch has no standout lull) — one piece
    of that split, ~4,297 commits, was still 56% of all history, and
    `_subdivide_oversized`'s single flat pass never re-checked it.

    This reproduces the same shape at unit-test scale: five small
    well-separated eras (as in the A22 test above) plus one 350-commit block
    whose only real internal lull sits right near one edge, so a single
    split peels off a small piece and leaves one large (210-commit, 60%)
    remainder. Without recursion that remainder stays one era; with it, the
    remainder is itself oversized and gets split again (and again, as
    needed) until no era exceeds ``OVERSIZE_ERA_FRACTION`` by more than a
    small margin.
    """
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)

    def block(start: datetime, n: int, cycle=(4, 5, 6)) -> tuple[list[datetime], datetime]:
        stamps = []
        t = start
        for i in range(n):
            stamps.append(t)
            t += timedelta(hours=cycle[i % len(cycle)])
        return stamps, t

    when = base
    stamps: list[datetime] = []
    for _ in range(5):
        chunk, when = block(when, 10)
        stamps += chunk
        when += timedelta(days=60)
    # One 30-commit piece, a small internal lull near that edge, then a
    # 270-commit near-uniform stretch with no standout lull of its own —
    # the shape that produced an unbalanced first split live.
    chunk, when = block(when, 30)
    stamps += chunk
    when += timedelta(days=3)
    chunk, _when = block(when, 270)
    stamps += chunk

    commits = [
        Commit(sha=f"{i:040x}", date=ts.isoformat(), author="a", subject="c")
        for i, ts in enumerate(stamps)
    ]
    total = len(commits)
    eras = split_eras(commits, max_eras=6)
    assert sum(len(e) for e in eras) == total, "no commit lost or duplicated"
    max_share = max(len(e) for e in eras) / total
    assert max_share <= bio_mod.OVERSIZE_ERA_FRACTION + 0.05, (
        f"an era still dominates history after subdivision: {max_share:.0%} "
        f"(sizes={[len(e) for e in eras]})"
    )


def test_top_areas_orders_ties_deterministically_without_global_counts():
    """Item 5: equal-count directories used to tie-break on `set(commit.paths)`
    iteration order, which Python randomizes per process (hash randomization)
    — two renders of the same unchanged history could disagree on which
    directory led an era. `_top_areas` must return one fixed order regardless
    of what order the paths were inserted in.
    """
    commits = [
        Commit(sha=f"{i:040x}", date="2024-01-01T00:00:00+00:00", author="a",
               subject="chore", paths=(f"{d}/file.py",))
        for i, d in enumerate(["dir_c", "dir_a", "dir_b", "dir_d"])
    ]
    assert bio_mod._top_areas(commits, limit=4) == [
        ("dir_a", 1), ("dir_b", 1), ("dir_c", 1), ("dir_d", 1),
    ]


def test_top_areas_orders_lift_ties_deterministically():
    """Item 5, the lift-ranked branch used for real era labelling: two
    directories with identical lift (same count, same global baseline) must
    resolve to one fixed order — `path` is the explicit final tiebreak, the
    same technique `derive_community_labels` already uses for region names.
    """
    commits = [
        Commit(sha=f"{i:040x}", date="2024-01-01T00:00:00+00:00", author="a",
               subject="chore", paths=(f"{d}/file.py",))
        for i, d in enumerate(["dir_z", "dir_y"])
    ]
    global_counts = bio_mod._dir_counts(commits)
    assert bio_mod._top_areas(commits, global_counts, limit=2) == [
        ("dir_y", 1), ("dir_z", 1),
    ]


def test_era_areas_render_sorted_by_count_with_a_unit_label():
    """A22: `_top_areas` orders by *lift* (see the test above) so
    `_deterministic_era_label` can read a meaningful `areas[0]` — but that
    order reads as unsorted noise once it reaches prose, e.g. this repo's
    own "skills/graphify (20), src/graphify (18), graphify (368), (root)
    (234)", where 20 and 18 outrank 368 and 234. `_format_era_areas` is the
    renderer's own re-sort of a *copy*, descending by raw count, with the
    unit (file touches, not commits) spelled out once on the busiest entry
    only.
    """
    top_paths = [
        ("skills/graphify", 20),
        ("src/graphify", 18),
        ("graphify", 368),
        ("(root)", 234),
    ]
    assert bio_mod._format_era_areas(top_paths) == (
        "graphify (368 file touches), (root) (234), "
        "skills/graphify (20), src/graphify (18)"
    )
    # `_top_areas`' own lift-first return order is untouched by the renderer
    # — only its display copy is re-sorted.
    assert [p for p, _ in top_paths] == [
        "skills/graphify", "src/graphify", "graphify", "(root)",
    ]


def test_era_top_areas_rolls_up_a_pre_and_post_rename_path_pair():
    """A22: an era straddling a bulk rename (this repo's own graphify ->
    sprawl `git mv` is one) used to count `graphify/x.py` and `sprawl/x.py`
    as two unrelated areas instead of one directory's touches split across
    a rename. `_era_records`' `chains` argument threads the same
    `rename_chains`/`_forward_rename_map` machinery `first_touch_index` and
    `path_commit_counts` already use into `_dir_counts`, so a historical
    touch under the old name rolls up onto the directory's current name.
    """
    commits = [
        Commit(sha=f"{i:040x}", date=f"2024-01-0{i + 1}T00:00:00+00:00",
               author="a", subject="c", paths=("old/mod.py",))
        for i in range(2)
    ] + [
        Commit(sha="c" * 40, date="2024-01-03T00:00:00+00:00", author="a",
               subject="c", paths=("new/mod.py",)),
    ]
    chains = {"new/mod.py": "old/mod.py"}

    without_chains = bio_mod._era_records(commits, max_eras=6)
    assert dict(without_chains[0].top_paths) == {"old": 2, "new": 1}

    with_chains = bio_mod._era_records(commits, max_eras=6, chains=chains)
    areas = dict(with_chains[0].top_paths)
    assert areas == {"new": 3}
    assert "old" not in areas


def test_era_labels_are_distinctive_not_just_the_biggest_directory(repo: Path):
    """A single-package repo must not get the same label six times."""
    commits = read_history(repo)
    eras = bio_mod._era_records(commits, max_eras=3)
    labels = [e.label for e in eras]
    assert len(set(labels)) == len(labels), labels
    assert all(e.labelled_by == "deterministic" for e in eras)


def test_label_eras_is_a_no_op_without_a_backend(monkeypatch, repo: Path):
    from sprawl import distill

    def _no_backend(_explicit=None):
        raise distill.NoBackendAvailable("none")

    monkeypatch.setattr(distill, "resolve_backend", _no_backend)
    eras = bio_mod._era_records(read_history(repo))
    before = [e.label for e in eras]
    after = [e.label for e in bio_mod.label_eras(eras)]
    assert before == after


def test_label_eras_ignores_a_short_or_broken_answer(monkeypatch, repo: Path):
    from sprawl import ask, distill

    monkeypatch.setattr(distill, "resolve_backend", lambda _e=None: "fake")
    monkeypatch.setattr(ask, "call_synthesis_backend",
                        lambda *_a, **_k: "sorry, I could not help with that")
    eras = bio_mod._era_records(read_history(repo))
    before = [e.label for e in eras]
    assert [e.label for e in bio_mod.label_eras(eras)] == before


def test_label_eras_applies_a_well_formed_answer(monkeypatch, repo: Path):
    from sprawl import ask, distill

    eras = bio_mod._era_records(read_history(repo))
    payload = json.dumps([
        {"name": f"Era {i}", "blurb": "did some work"} for i in range(len(eras))
    ])
    monkeypatch.setattr(distill, "resolve_backend", lambda _e=None: "fake")
    monkeypatch.setattr(ask, "call_synthesis_backend",
                        lambda *_a, **_k: f"```json\n{payload}\n```")
    labelled = bio_mod.label_eras(eras)
    assert labelled[0].label == "Era 0"
    assert labelled[0].labelled_by == "fake"


# --------------------------------------------------------------------------
# Mini-map
# --------------------------------------------------------------------------


def test_minimap_is_inline_svg_with_one_circle_per_community(graph):
    minimap = build_minimap(graph, COMMUNITIES, {0: "Engine", 1: "Support"}, verbose=False)
    assert minimap.svg.startswith("<svg")
    assert minimap.svg.count("<circle") == 2
    assert minimap.tile_count == 2
    assert minimap.heat_enabled is True
    assert "http://" not in minimap.svg.replace(
        'xmlns="http://www.w3.org/2000/svg"', ""
    )


def test_minimap_tooltip_includes_the_regions_dominant_node_summary(graph):
    """Node-summaries RFC: the hover tooltip should say what a region *is*, not
    just its name and size, sourced from an excavated member node's own
    `summary` — the community's highest-degree file-level node that has one
    ("engine" for community 0, degree 2 beats "engine_rationale_1"'s 0; "util"
    for community 1, degree 3 beats "readme"'s 1)."""
    minimap = build_minimap(graph, COMMUNITIES, {0: "Engine", 1: "Support"}, verbose=False)
    assert "Runs the engine loop." in minimap.svg
    assert "Shared helpers." in minimap.svg
    assert "Engine, again." not in minimap.svg  # lower-degree twin loses


def test_minimap_tooltip_has_no_summary_text_on_an_unexcavated_graph(bare_graph):
    """A graph that was never excavated has no `summary` anywhere — the tile
    title falls back to the plain "label — N nodes" it always had."""
    minimap = build_minimap(bare_graph, COMMUNITIES, {0: "Engine", 1: "Support"}, verbose=False)
    assert "Runs the engine loop." not in minimap.svg
    assert " nodes</title>" in minimap.svg


def test_minimap_without_heat_data_says_so(bare_graph):
    minimap = build_minimap(bare_graph, COMMUNITIES, verbose=False)
    assert minimap.heat_enabled is False
    assert "heat" in minimap.note.lower()


def test_minimap_on_an_empty_graph_degrades(tmp_path):
    minimap = build_minimap(nx.Graph(), {}, verbose=False)
    assert minimap.svg == ""
    assert "empty" in minimap.note


def test_minimap_blend_matches_the_m1_glue_script():
    from sprawl.exporters.webgl_html import HEAT_BLEND_MAX, HEAT_HOT_COLOR

    assert bio_mod._blend_to_hot("#4E79A7", 0) == "#4E79A7"
    assert bio_mod._blend_to_hot("#4E79A7", None) == "#4E79A7"  # type: ignore[arg-type]
    assert bio_mod._blend_to_hot("not-a-colour", 1.0) == "not-a-colour"
    hot = bio_mod._blend_to_hot("#000000", 1.0)
    expected = round(int(HEAT_HOT_COLOR[1:3], 16) * HEAT_BLEND_MAX)
    assert hot == "#%02x%02x%02x" % (
        expected,
        round(int(HEAT_HOT_COLOR[3:5], 16) * HEAT_BLEND_MAX),
        round(int(HEAT_HOT_COLOR[5:7], 16) * HEAT_BLEND_MAX),
    )


def test_minimap_caps_the_tile_count_on_a_huge_graph(monkeypatch):
    monkeypatch.setattr(bio_mod, "MINIMAP_MAX_TILES", 5)
    G = nx.Graph()
    communities = {}
    for cid in range(20):
        members = []
        for n in range(cid + 1):
            nid = f"n{cid}_{n}"
            G.add_node(nid, label=nid, source_file=f"f{cid}.py", community=cid,
                       x=float(cid), y=float(n))
            members.append(nid)
        communities[cid] = members
    minimap = build_minimap(G, communities, verbose=False)
    assert minimap.tile_count == 5
    assert "largest of 20" in minimap.note


# --------------------------------------------------------------------------
# Full assembly + rendering
# --------------------------------------------------------------------------


def test_build_biography_fills_every_section(repo: Path, graph):
    bio = build_biography(graph, COMMUNITIES, repo, repo_name="demo",
                          llm=False, verbose=False)
    assert bio.excavated is True
    assert bio.stats.commit_count >= 15
    assert bio.stats.author_count == 2
    assert bio.stats.age_days > 100
    assert bio.oldest and bio.scarred and bio.graveyard and bio.eras
    assert bio.load_bearing is not None
    assert bio.minimap.svg
    assert bio.gaps == {}


def test_html_renders_all_five_sections(repo: Path, graph):
    html = to_html(build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False))
    for anchor in ("oldest", "scarred", "graveyard", "load-bearing", "timeline"):
        assert f'id="{anchor}"' in html
    assert html.startswith("<!DOCTYPE html>")
    assert html.rstrip().endswith("</html>")


def test_markdown_has_the_same_sections_as_html(repo: Path, graph):
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    md = to_markdown(bio)
    for heading in (
        "## 1. The oldest code still standing",
        "## 2. The most scarred code in the repo",
        "## 3. The graveyard",
        "## 4. The load-bearing hack",
        "## 5. Eras",
    ):
        assert heading in md
    # Same facts, both ways round.
    assert bio.load_bearing is not None
    assert bio.load_bearing.source_file in md
    assert bio.load_bearing.source_file in to_html(bio)


def test_html_header_links_to_index_and_module_docs_when_confirmed(repo: Path, graph):
    """A2 (docs/plan/26-09-07-audit-launch.md): the header must mention and
    link to sprawl-out's front door and the module-docs output — the audit's
    specific finding was that neither was ever mentioned. Gated the same way
    the graph.html CTA is (see _doc_set_note_html's docstring): only when the
    caller confirms both siblings are real files, via index_link/module_docs_link."""
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    html = to_html(bio, index_link=True, module_docs_link=True)
    assert 'docset-note' in html
    assert '<a href="index.html">the sprawl-out front door</a>' in html
    assert '<a href="module-docs/index.md">the module-by-module docs</a>' in html
    # Placed in the hero header, before the section markers, not buried.
    assert html.index("docset-note") < html.index('id="oldest"')


def test_html_header_omits_doc_set_note_by_default(repo: Path, graph):
    """The default (no flags passed) must render nothing — a pure to_html()
    call has no way to confirm either sibling exists, matching graph.html's
    own omit-rather-than-guess discipline (test_publish_readiness_smoke_no_dead_relative_hrefs)."""
    html = to_html(build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False))
    assert "docset-note" not in html
    assert 'href="index.html"' not in html
    assert 'href="module-docs/index.md"' not in html


def test_html_header_links_only_the_confirmed_sibling(repo: Path, graph):
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    html = to_html(bio, index_link=True, module_docs_link=False)
    assert 'href="index.html"' in html
    assert 'href="module-docs/index.md"' not in html


def test_markdown_header_links_to_index_and_module_docs_when_confirmed(repo: Path, graph):
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    md = to_markdown(bio, index_link=True, module_docs_link=True)
    assert "[the sprawl-out front door](index.html)" in md
    assert "[the module-by-module docs](module-docs/index.md)" in md
    assert md.index("front door") < md.index("## 1. The oldest code still standing")


def test_markdown_header_omits_doc_set_note_by_default(repo: Path, graph):
    md = to_markdown(build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False))
    assert "sprawl-out front door" not in md
    assert "module-by-module docs" not in md


def test_start_here_note_appears_once_in_both_formats(repo: Path, graph):
    """Suggested enhancement (docs/plan/26-09-07-tasks-launch.md): every
    biography should carry a short 'start here' orientation paragraph near
    the top for a human reader landing on the page for the first time — and
    only one, not one per section or one per render path."""
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    html = to_html(bio, index_link=True, module_docs_link=True)
    md = to_markdown(bio, index_link=True, module_docs_link=True)
    assert html.count("Start here:") == 1
    assert html.count('class="caption starthere"') == 1
    assert md.count("Start here:") == 1


def test_start_here_note_discloses_generation_and_points_at_real_sections():
    """The note must (a) tell a reader plainly that nothing on the page was
    written by a person, so they calibrate trust before the first claim
    (docs/overview.md's citation-discipline convention), and (b) only link
    to sections that actually render on every page, never invented ones."""
    bio = Biography(
        stats=RepoStats(name="sprawl", excavated_nodes=1, total_scars=1),
        excavated=True,
    )
    html = to_html(bio)
    md = to_markdown(bio)
    for text in (html, md):
        assert "generated" in text
        assert "not written by hand" in text
    # These four section ids are unconditional (_section prints a gap
    # message rather than being omitted), so the links can never dangle.
    for section_id in ("timeline", "scarred", "load-bearing", "graveyard"):
        assert f'id="{section_id}"' in html
        assert f'href="#{section_id}"' in html


def test_start_here_note_lands_after_the_doc_set_note_and_before_orientation(
    repo: Path, graph
):
    """Placement: after the doc-set note (a reader needs the identity and
    where-to-find-siblings caveats first) and right before the orientation
    paragraph, so together they read as one two-sentence introduction — how
    to read this page, then what it is — landing ahead of the first section."""
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    html = to_html(bio, index_link=True, module_docs_link=True)
    assert (
        html.index("docset-note")
        < html.index("Start here:")
        < html.index("sprawl is a tool that mines")
        < html.index('id="oldest"')
    )
    md = to_markdown(bio, index_link=True, module_docs_link=True)
    assert (
        md.index("sprawl-out front door")
        < md.index("Start here:")
        < md.index("sprawl is a tool that mines")
        < md.index("## 1. The oldest code still standing")
    )


def test_markdown_is_readable_and_carries_citations(repo: Path, graph):
    md = to_markdown(build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False))
    assert md.startswith("# ")
    assert "PR #1357" in md
    assert "`aaaaaaaaa`" in md
    assert "\x00" not in md
    # No unclosed fences, and headings are all real ATX headings.
    assert md.count("```") % 2 == 0
    for line in md.splitlines():
        if line.startswith("#"):
            assert re.match(r"^#{1,6} \S", line), line


def test_html_output_is_self_contained(repo: Path, graph):
    html = to_html(build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False))
    assert not re.search(r"<script[^>]*\bsrc\s*=", html), "external <script src>"
    assert not re.search(r"<link[^>]*\brel\s*=\s*[\"']?stylesheet", html)
    assert "@import" not in html
    # The only absolute URL allowed anywhere is the SVG namespace.
    urls = set(re.findall(r"https?://[^\s\"'<>)]+", html))
    assert urls <= {"http://www.w3.org/2000/svg"}, urls
    assert len(re.findall(r"<script\b", html)) == html.count("</script>")


# --------------------------------------------------------------------------
# Graceful degradation
# --------------------------------------------------------------------------


def test_unexcavated_graph_renders_a_complete_page_with_named_gaps(repo: Path, bare_graph):
    bio = build_biography(bare_graph, COMMUNITIES, repo, llm=False, verbose=False)
    assert bio.excavated is False
    assert bio.scarred == []
    assert bio.load_bearing is None
    assert "excavate" in bio.gaps["scarred"]
    assert "excavate" in bio.gaps["load_bearing"]

    html = to_html(bio)
    for anchor in ("oldest", "scarred", "graveyard", "load-bearing", "timeline"):
        assert f'id="{anchor}"' in html, "a section must never vanish, only explain itself"
    assert "sprawl excavate" in html
    md = to_markdown(bio)
    assert "## 2. The most scarred code in the repo" in md
    assert "sprawl excavate" in md


def test_no_git_history_at_all_still_renders(tmp_path: Path, bare_graph):
    plain = tmp_path / "nogit"
    plain.mkdir()
    bio = build_biography(bare_graph, COMMUNITIES, plain, llm=False, verbose=False)
    assert bio.stats.commit_count == 0
    assert "not a git repository" in bio.gaps["history"]
    html = to_html(bio)
    assert "not a git repository" in html
    md = to_markdown(bio)
    # The five numbered narrative sections are always present, however empty
    # the repo is; "## The map" rides along whenever the graph has regions.
    for heading in (
        "## 1. The oldest code still standing",
        "## 2. The most scarred code in the repo",
        "## 3. The graveyard",
        "## 4. The load-bearing hack",
        "## 5. Eras",
    ):
        assert heading in md


def test_empty_graph_and_empty_repo_do_not_crash(tmp_path: Path):
    plain = tmp_path / "empty"
    plain.mkdir()
    bio = build_biography(nx.Graph(), {}, plain, llm=False, verbose=False)
    assert to_html(bio)
    assert to_markdown(bio)


def test_partial_excavation_renders_the_nodes_that_have_data():
    """Some nodes excavated, some not — the common real state."""
    G = _graph(excavated=True)
    G.add_node("fresh", label="fresh.py", source_file="fresh.py",
               source_location="L1", community=1)
    G.add_edge("fresh", "util")
    ranked = rank_scarred(G)
    assert [n.source_file for n in ranked] == ["engine.py", "util.py"]


# --------------------------------------------------------------------------
# XSS / sanitisation
# --------------------------------------------------------------------------


def _hostile_graph() -> nx.Graph:
    G = nx.Graph()
    G.add_node("a", label=HOSTILE, source_file="a.py", source_location="L1",
               community=0, churn_score=0.9, scar_count=4,
               summary=HOSTILE, why=HOSTILE, gotchas=[HOSTILE],
               scars=[{"desc": HOSTILE, "commit": HOSTILE, "pr": 1,
                       "confidence": HOSTILE, "date": HOSTILE}],
               deprecated={"is": True, "replacement": HOSTILE, "since": HOSTILE,
                           "commits": [HOSTILE]})
    G.add_node("b", label="b.py", source_file=HOSTILE, source_location="L1",
               community=0, churn_score=0.2)
    G.add_edge("a", "b")
    return G


def test_hostile_scar_text_cannot_break_out_of_the_html(tmp_path: Path):
    """The whole XSS story, end to end, for excavated (third-party) text."""
    plain = tmp_path / "x"
    plain.mkdir()
    bio = build_biography(_hostile_graph(), {0: ["a", "b"]}, plain,
                          repo_name=HOSTILE, llm=False, verbose=False)
    html = to_html(bio)

    # The payload survives as *data* — it is real excavated text and must still
    # be readable...
    assert "&lt;/script&gt;" in html
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in html
    # ...and appears nowhere as markup. No <img> element was created, and no
    # element anywhere in the document carries an inline event handler (the
    # emitted HTML has none of its own, so any match is an escape).
    assert re.search(r"<\s*img", html, re.IGNORECASE) is None
    assert re.search(r"""\bon[a-z]+\s*=\s*["']""", html, re.IGNORECASE) is None
    # Only the one progressive-enhancement script exists, and it is balanced.
    assert len(re.findall(r"<script\b", html)) == html.count("</script>") == 1
    # Attribute-context injection. The payload reaches two attributes on
    # purpose — og:description and twitter:description are built from the repo
    # name (A19) — so the rule is not "never appears in a tag" but "never
    # appears in a tag in a form that could close the attribute": every angle
    # bracket and every quote around it must already be an entity.
    for tag in re.findall(r"<[a-zA-Z][^>]*>", html):
        if "alert(1)" not in tag:
            continue
        assert "&quot;alert(1)&quot;" in tag, tag
        assert "onerror=\"" not in tag, tag


def test_hostile_text_is_neutralised_in_markdown_too(tmp_path: Path):
    plain = tmp_path / "x"
    plain.mkdir()
    md = to_markdown(build_biography(_hostile_graph(), {0: ["a", "b"]}, plain,
                                     repo_name=HOSTILE, llm=False, verbose=False))
    # Every angle bracket is backslash-escaped, so no renderer that allows
    # inline HTML can turn the payload back into an <img> element.
    assert re.search(r"(?<!\\)<\s*img", md, re.IGNORECASE) is None
    assert re.search(r"(?<!\\)</?script", md, re.IGNORECASE) is None
    assert "\\<" in md, "markdown must escape < so inline HTML cannot render"


def test_control_characters_and_line_separators_are_stripped():
    assert "\x00" not in bio_mod._clean("a\x00b")
    assert "\x1b" not in bio_mod._clean("a\x1b[31mb")
    assert " " not in bio_mod._clean("a b")
    assert " " not in bio_mod._clean("a b")
    assert bio_mod._clean("a b") == "a b"


def test_long_text_is_bounded():
    out = bio_mod._esc("x" * 5000, limit=100)
    assert len(out) <= 101


def test_repo_name_is_escaped_in_the_title(tmp_path: Path):
    plain = tmp_path / "x"
    plain.mkdir()
    html = to_html(build_biography(nx.Graph(), {}, plain,
                                   repo_name='<script>bad()</script>',
                                   llm=False, verbose=False))
    title = re.search(r"<title>(.*?)</title>", html, re.DOTALL).group(1)
    assert "<script>" not in title
    assert "&lt;script&gt;" in title


# --------------------------------------------------------------------------
# write_biography + the CLI smoke test
# --------------------------------------------------------------------------


def test_write_biography_writes_both_formats(tmp_path: Path, repo: Path, graph):
    html_path = write_biography(graph, COMMUNITIES, repo, tmp_path / "out" / "b.html",
                                llm=False, verbose=False)
    md_path = write_biography(graph, COMMUNITIES, repo, tmp_path / "out" / "b.md",
                              markdown=True, llm=False, verbose=False)
    assert html_path.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")
    assert md_path.read_text(encoding="utf-8").startswith("# ")


def test_cli_biography_end_to_end_on_a_local_path(repo: Path, graph, monkeypatch, capsys):
    """`sprawl biography <path> --render-only --md` with no network at all."""
    out_dir = repo / "sprawl-out"
    out_dir.mkdir(parents=True, exist_ok=True)
    from networkx.readwrite import json_graph

    data = json_graph.node_link_data(graph, edges="links")
    (out_dir / "graph.json").write_text(json.dumps(data), encoding="utf-8")
    (out_dir / ".sprawl_analysis.json").write_text(
        json.dumps({"communities": {str(k): v for k, v in COMMUNITIES.items()}}),
        encoding="utf-8",
    )

    import sys

    from sprawl.cli import dispatch_command

    target = repo / "BIO.md"
    monkeypatch.setattr(sys, "argv", [
        "sprawl", "biography", str(repo), "--render-only", "--md", "--no-llm",
        "--out", str(target), "--name", "demo",
    ])
    dispatch_command("biography")
    text = target.read_text(encoding="utf-8")
    assert text.startswith("# demo — a biography")
    assert "## 2. The most scarred code in the repo" in text
    assert "silently dropped every event" in text


def test_cli_biography_rejects_a_missing_path(monkeypatch, tmp_path):
    import sys

    from sprawl.cli import dispatch_command

    monkeypatch.setattr(sys, "argv", [
        "sprawl", "biography", str(tmp_path / "does-not-exist"), "--render-only",
    ])
    with pytest.raises(SystemExit) as exc:
        dispatch_command("biography")
    assert exc.value.code == 1


# --------------------------------------------------------------------------
# T2.10 follow-up: smarter --limit ordering
# --------------------------------------------------------------------------


def test_rank_candidates_dedupes_skips_vendor_and_ranks_by_history(repo: Path):
    from sprawl.excavate import rank_candidates

    nodes = [
        {"id": "v", "label": "x.min.js", "source_file": "vendor/x.min.js",
         "source_location": "L1"},
        {"id": "readme", "label": "README.md", "source_file": "README.md",
         "source_location": "L1"},
        {"id": "engine", "label": "engine.py", "source_file": "engine.py",
         "source_location": "L1"},
        {"id": "engine_rationale_1", "label": "engine.py", "source_file": "engine.py",
         "source_location": "L1"},
        {"id": "lock", "label": "uv.lock", "source_file": "uv.lock",
         "source_location": "L1"},
    ]
    picked = rank_candidates(nodes, repo)
    sources = [n["source_file"] for n in picked]
    assert "vendor/x.min.js" not in sources
    assert "uv.lock" not in sources
    assert sources.count("engine.py") == 1
    assert sources[0] == "engine.py", "deepest history must come first"


def test_rank_candidates_weighs_structural_mass_not_just_commit_count(repo: Path):
    """A ten-line file touched by every release must not outrank a real module.

    This is the fastapi failure in miniature: `README.md` is the most-committed
    path in most repos and holds one graph node; `engine.py` holds several.
    """
    from sprawl.excavate import rank_candidates

    nodes = [
        {"id": "readme", "label": "README.md", "source_file": "README.md",
         "source_location": "L1"},
        {"id": "engine", "label": "engine.py", "source_file": "engine.py",
         "source_location": "L1"},
    ] + [
        {"id": f"sym{i}", "label": f"f{i}()", "source_file": "engine.py",
         "source_location": f"L{i + 2}"}
        for i in range(40)
    ]
    picked = rank_candidates(nodes, repo)
    assert [n["source_file"] for n in picked][0] == "engine.py"


def test_rank_candidates_skips_bookkeeping_files():
    from sprawl.excavate import is_uninteresting_path

    for path in ("CHANGELOG.md", "pyproject.toml", "pkg/setup.py",
                 "package.json", ".gitignore", "sprawl-out/graph.json"):
        assert is_uninteresting_path(path), path
    for path in ("sprawl/detect.py", "README.md", "docs/overview.md"):
        assert not is_uninteresting_path(path), path


def test_rank_candidates_falls_back_without_git(tmp_path: Path):
    from sprawl.excavate import rank_candidates

    plain = tmp_path / "plain"
    plain.mkdir()
    nodes = [
        {"id": "a", "label": "a.py", "source_file": "a.py", "source_location": "L1"},
        {"id": "b", "label": "b.py", "source_file": "b.py", "source_location": "L1"},
    ]
    picked = rank_candidates(nodes, plain, limit=1)
    assert len(picked) == 1


def test_enrich_graph_smart_limit_prefers_deep_history(repo: Path):
    from sprawl.excavate import enrich_graph

    graph_data = {"nodes": [
        {"id": "readme", "label": "README.md", "source_file": "README.md",
         "source_location": "L1"},
        {"id": "engine", "label": "engine.py", "source_file": "engine.py",
         "source_location": "L1"},
    ]}
    stats = enrich_graph(graph_data, repo, limit=1, smart_limit=True)
    assert stats.considered == 1
    assert "churn_score" in graph_data["nodes"][1]
    assert "churn_score" not in graph_data["nodes"][0]


# --------------------------------------------------------------------------
# T5.3: wiki.py module overviews
# --------------------------------------------------------------------------


def test_module_docs_emit_one_page_per_directory(tmp_path: Path):
    from sprawl.wiki import to_module_docs

    G = nx.Graph()
    G.add_node("a", label="a.py", source_file="pkg/a.py", summary="Does A.",
               why="Because A was needed.", gotchas=["A is 1-indexed."],
               scars=[{"desc": "A dropped events.", "commit": "a" * 40}])
    G.add_node("b", label="b.py", source_file="pkg/b.py", summary="Does B.")
    G.add_node("c", label="c.py", source_file="other/c.py", summary="Does C.",
               deprecated={"is": True, "replacement": "pkg/a.py", "since": "v2"})
    written = to_module_docs(G, tmp_path)
    assert written == 2
    index = (tmp_path / "index.md").read_text(encoding="utf-8")
    assert "| [pkg](pkg.md) | 2 | 2 |" in index

    page = (tmp_path / "pkg.md").read_text(encoding="utf-8")
    assert page.startswith("# pkg")
    assert "**`a.py`** — Does A." in page
    assert "## Why these files exist" in page
    assert "Because A was needed." in page
    assert "## Gotchas" in page
    assert "A is 1-indexed." in page
    assert "## Incident history" in page
    assert "(`aaaaaaaaa`)" in page

    other = (tmp_path / "other.md").read_text(encoding="utf-8")
    assert "## Deprecated" in other
    assert "use pkg/a.py instead" in other
    assert "⚠️" in other


def test_module_docs_skip_undocumented_directories_by_default(tmp_path: Path):
    from sprawl.wiki import to_module_docs

    G = nx.Graph()
    G.add_node("a", label="a.py", source_file="pkg/a.py")
    assert to_module_docs(G, tmp_path) == 0
    assert "0 module" in (tmp_path / "index.md").read_text(encoding="utf-8")
    assert to_module_docs(G, tmp_path, include_undocumented=True) == 1
    page = (tmp_path / "pkg.md").read_text(encoding="utf-8")
    assert "sprawl excavate" in page


def test_module_docs_dedupes_the_rationale_twin(tmp_path: Path):
    from sprawl.wiki import to_module_docs

    G = nx.Graph()
    G.add_node("a", label="a.py", source_file="pkg/a.py", summary="Real summary.")
    G.add_node("a_rationale_1", label="a.py", source_file="pkg/a.py")
    G.add_node("a_run", label="run()", source_file="pkg/a.py")
    to_module_docs(G, tmp_path)
    page = (tmp_path / "pkg.md").read_text(encoding="utf-8")
    assert page.count("**`a.py`**") == 1
    assert "Real summary." in page


def test_module_docs_do_not_delete_neighbouring_files(tmp_path: Path):
    from sprawl.wiki import to_module_docs

    keep = tmp_path / "hand-written.md"
    tmp_path.mkdir(exist_ok=True)
    keep.write_text("mine", encoding="utf-8")
    G = nx.Graph()
    G.add_node("a", label="a.py", source_file="pkg/a.py", summary="Does A.")
    to_module_docs(G, tmp_path)
    assert keep.read_text(encoding="utf-8") == "mine"


def test_module_docs_root_files_get_a_page(tmp_path: Path):
    from sprawl.wiki import to_module_docs

    G = nx.Graph()
    G.add_node("s", label="setup.py", source_file="setup.py", summary="Packaging.")
    to_module_docs(G, tmp_path)
    assert (tmp_path / "(root).md").exists()


def test_to_wiki_is_unchanged_by_the_module_docs_addition(tmp_path: Path):
    """The new function must not have disturbed the existing exporter."""
    from sprawl.wiki import to_wiki

    G = nx.Graph()
    G.add_node("a", label="A", source_file="pkg/a.py")
    G.add_node("b", label="B", source_file="pkg/b.py")
    G.add_edge("a", "b")
    count = to_wiki(G, {0: ["a", "b"]}, tmp_path / "wiki")
    assert count == 1
    assert (tmp_path / "wiki" / "index.md").exists()


# --------------------------------------------------------------------------
# F4: my-documentation-prompt.md conventions in `sprawl export module-docs`
# --------------------------------------------------------------------------


def test_assess_tier_plain_cli_library_is_tier_1():
    """A tier-1-shaped fixture: ordinary source files, no SaaS-shaped naming."""
    from sprawl.wiki import _assess_tier

    G = nx.Graph()
    G.add_node("a", source_file="mypkg/cli.py")
    G.add_node("b", source_file="mypkg/util.py")
    G.add_node("c", source_file="mypkg/extractors/models.py")  # a false-positive trap
    assessment = _assess_tier(G)
    assert assessment.tier == 1
    assert assessment.driving_modules == []


def test_assess_tier_single_generic_filename_does_not_alone_trigger_tier_4():
    """A lone 'models.py'/'schema.sql' is not enough on its own for tier 4 —
    this is the exact false positive sprawl/extractors/models.py would be."""
    from sprawl.wiki import _assess_tier

    G = nx.Graph()
    G.add_node("a", source_file="sprawl/extractors/models.py")
    G.add_node("b", source_file="tests/fixtures/sample_schema.sql")
    assessment = _assess_tier(G)
    assert assessment.tier < 4


def test_assess_tier_saas_shaped_repo_is_tier_4():
    """A tier-4-shaped fixture: auth + database + payments + background jobs
    + multi-environment config, corroborating each other across categories."""
    from sprawl.wiki import _assess_tier

    G = nx.Graph()
    G.add_node("a", source_file="app/auth/login.py")
    G.add_node("b", source_file="app/models/user.py")
    G.add_node("c", source_file="app/billing/stripe_webhook.py")
    G.add_node("d", source_file="app/tasks/worker.py")
    G.add_node("e", source_file="docker-compose.production.yml")
    assessment = _assess_tier(G)
    assert assessment.tier == 4
    assert len(assessment.signals) >= 2
    assert assessment.driving_modules  # at least one module named as a driver


def test_assess_tier_excludes_test_and_fixture_paths():
    """Signals only under tests/fixtures directories must not count — a test
    suite plants synthetic auth.py/models.py/etc. fixtures for every
    ecosystem, and that must not make the host project read as tier 4."""
    from sprawl.wiki import _assess_tier

    G = nx.Graph()
    G.add_node("a", source_file="tests/fixtures/auth/login.py")
    G.add_node("b", source_file="tests/fixtures/models/user.py")
    G.add_node("c", source_file="tests/fixtures/billing/stripe_webhook.py")
    assessment = _assess_tier(G)
    assert assessment.tier == 1


def test_assess_tier_excludes_vendored_and_raw_corpus_paths():
    """A `raw/` (unprocessed/generated data dump) or vendored/third-party
    directory must not corroborate tier 4 either, for the same reason as
    tests/fixtures — this is the exact false positive sprawl's own
    worked/httpx/raw/{auth,models}.py trips: a raw copy of another project's
    source, not this project's own architecture."""
    from sprawl.wiki import _assess_tier

    G = nx.Graph()
    G.add_node("a", source_file="worked/httpx/raw/auth.py")
    G.add_node("b", source_file="worked/httpx/raw/models.py")
    G.add_node("c", source_file="vendor/otherlib/billing/stripe_webhook.py")
    G.add_node("d", source_file="node_modules/otherlib/tasks/worker.js")
    assessment = _assess_tier(G)
    assert assessment.tier == 1


def test_assess_tier_api_routes_without_saas_signals_is_tier_3():
    from sprawl.wiki import _assess_tier

    G = nx.Graph()
    G.add_node("a", source_file="app/routes/health.py")
    G.add_node("b", source_file="app/handlers/ping.py")
    assessment = _assess_tier(G)
    assert assessment.tier == 3


def test_module_docs_header_has_scope_rendering_context_tier_last_updated(tmp_path: Path):
    from sprawl.wiki import to_module_docs

    G = nx.Graph()
    G.add_node("a", source_file="pkg/a.py", summary="Does A.")
    when = datetime(2026, 3, 1, tzinfo=timezone.utc)
    to_module_docs(G, tmp_path, now=when)
    page = (tmp_path / "pkg.md").read_text(encoding="utf-8")
    assert "> Scope:" in page
    assert "Rendering context:" in page
    assert "Project tier:" in page
    assert "Last updated: 2026-03-01" in page


def test_module_docs_gotchas_and_deprecated_carry_agent_note_tag(tmp_path: Path):
    from sprawl.wiki import to_module_docs

    G = nx.Graph()
    G.add_node("a", source_file="pkg/a.py", summary="Does A.", gotchas=["Careful with X."])
    G.add_node("b", source_file="pkg/b.py", summary="Does B.",
               deprecated={"is": True, "replacement": "pkg/a.py"})
    to_module_docs(G, tmp_path, now=datetime(2026, 1, 1, tzinfo=timezone.utc))
    page = (tmp_path / "pkg.md").read_text(encoding="utf-8")
    assert "AGENT NOTE: **`a.py`** — Careful with X." in page
    assert "AGENT NOTE: **`b.py`**" in page and "use pkg/a.py instead" in page


def test_module_docs_update_triggers_and_related_docs_sections_present(tmp_path: Path):
    from sprawl.wiki import to_module_docs

    G = nx.Graph()
    G.add_node("a", source_file="pkg/a.py", summary="Does A.")
    to_module_docs(G, tmp_path, now=datetime(2026, 1, 1, tzinfo=timezone.utc))
    page = (tmp_path / "pkg.md").read_text(encoding="utf-8")
    assert "## Update Triggers" in page
    assert "AGENT UPDATE:" in page
    assert "sprawl export module-docs" in page


def test_module_docs_agent_see_cross_references_real_graph_edges(tmp_path: Path):
    """A cross-module graph edge produces an AGENT SEE / Related Docs
    reference on both sides — not a guess, a real edge count."""
    from sprawl.wiki import to_module_docs

    G = nx.Graph()
    G.add_node("a", source_file="pkg_a/x.py", summary="Does X.")
    G.add_node("b", source_file="pkg_b/y.py", summary="Does Y.")
    G.add_edge("a", "b")
    to_module_docs(G, tmp_path, now=datetime(2026, 1, 1, tzinfo=timezone.utc))
    page_a = (tmp_path / "pkg_a.md").read_text(encoding="utf-8")
    page_b = (tmp_path / "pkg_b.md").read_text(encoding="utf-8")
    assert "## Related Docs" in page_a
    assert "AGENT SEE:" in page_a and "pkg_b.md" in page_a
    assert "## Related Docs" in page_b
    assert "AGENT SEE:" in page_b and "pkg_a.md" in page_b


def test_module_docs_index_reports_tier_once(tmp_path: Path):
    from sprawl.wiki import to_module_docs

    G = nx.Graph()
    G.add_node("a", source_file="pkg/a.py", summary="Does A.")
    to_module_docs(G, tmp_path, now=datetime(2026, 1, 1, tzinfo=timezone.utc))
    index = (tmp_path / "index.md").read_text(encoding="utf-8")
    assert index.count("Project tier:") == 1
    assert "How these pages stay current" in index
    assert "sprawl export module-docs" in index


def test_module_docs_splits_pages_over_200_lines(tmp_path: Path):
    """A directory with enough excavated content to blow past 200 lines must
    split into <slug>-part1.md, -part2.md, ..., each under the cap, with an
    AGENT SEE continuation marker at each split point and index.md linking to
    part1 as the entry point."""
    from sprawl.wiki import to_module_docs

    G = nx.Graph()
    for i in range(150):
        G.add_node(
            f"n{i}",
            source_file=f"bigpkg/file_{i:03d}.py",
            summary=f"File {i} does a moderately long and descriptive thing, number {i}.",
            gotchas=[f"Gotcha number {i} about file {i}: do not call it twice."],
        )
    written = to_module_docs(G, tmp_path, now=datetime(2026, 1, 1, tzinfo=timezone.utc))
    assert written == 1

    part1 = tmp_path / "bigpkg-part1.md"
    part2 = tmp_path / "bigpkg-part2.md"
    assert part1.exists()
    assert part2.exists()
    assert not (tmp_path / "bigpkg.md").exists()

    for part_file in sorted(tmp_path.glob("bigpkg-part*.md")):
        n_lines = len(part_file.read_text(encoding="utf-8").splitlines())
        assert n_lines <= 200, f"{part_file.name} has {n_lines} lines"

    part1_text = part1.read_text(encoding="utf-8")
    assert "AGENT SEE: bigpkg-part2.md" in part1_text
    assert "(part 1 of" in part1_text

    index = (tmp_path / "index.md").read_text(encoding="utf-8")
    assert "bigpkg-part1.md" in index
    assert "](bigpkg.md)" not in index


def test_module_docs_bullet_lists_are_tight(tmp_path: Path):
    """Plain one-line-per-item sections ('What's in here', 'Gotchas',
    'Incident history', 'Deprecated', 'Related Docs') must render as a tight
    markdown list — no blank line between consecutive bullets — matching the
    hand-written docs/ tree's own convention. A blank line between every
    bullet (a loose list) is the single biggest visual gap between this
    exporter's raw output and the hand-curated docs it is modeled on."""
    from sprawl.wiki import to_module_docs

    G = nx.Graph()
    G.add_node("a", source_file="pkg/a.py", summary="Does A.", gotchas=["Watch A."],
               scars=[{"desc": "A broke once.", "commit": "a" * 40}])
    G.add_node("b", source_file="pkg/b.py", summary="Does B.", gotchas=["Watch B."],
               scars=[{"desc": "B broke once.", "commit": "b" * 40}],
               deprecated={"is": True, "replacement": "pkg/a.py"})
    G.add_node("c", source_file="other/c.py", summary="Does C.")
    G.add_edge("a", "c")
    to_module_docs(G, tmp_path, now=datetime(2026, 1, 1, tzinfo=timezone.utc))
    page = (tmp_path / "pkg.md").read_text(encoding="utf-8")

    assert "- **`a.py`** — Does A.\n- **`b.py`** — Does B." in page
    assert "- AGENT NOTE: **`a.py`** — Watch A.\n- AGENT NOTE: **`b.py`** — Watch B." in page
    assert "- **`a.py`** — A broke once. (`aaaaaaaaa`)\n- **`b.py`** — B broke once. (`bbbbbbbbb`)" in page
    # A single-item tight section still ends with the blank-line separator
    # that keeps it from running into the next heading.
    assert "- AGENT NOTE: **`b.py`** — use pkg/a.py instead\n\n## Update Triggers" in page


# --------------------------------------------------------------------------
# Record-level helpers
# --------------------------------------------------------------------------


def test_dedupe_prefers_the_richest_node_per_file(graph):
    deduped = dedupe_nodes_by_source(graph)
    node_id, data = deduped["engine.py"]
    assert node_id == "engine"
    assert data["why"].startswith("Exists because")


def test_display_label_falls_back_to_the_basename_for_sentence_labels():
    data = {"label": "Community detection on NetworkX graphs. Uses Leiden if available."}
    assert bio_mod._display_label(data, "sprawl/cluster.py") == "cluster.py"
    assert bio_mod._display_label({"label": "cluster.py"}, "sprawl/cluster.py") == "cluster.py"


def test_humanise_days_reads_like_english():
    assert bio_mod._humanise_days(0) == "brand new"
    assert bio_mod._humanise_days(1) == "1 day"
    assert bio_mod._humanise_days(10) == "10 days"
    assert "months" in bio_mod._humanise_days(90)
    assert "years" in bio_mod._humanise_days(800)


def test_parse_iso_normalises_every_shape_git_emits():
    utc = timezone.utc
    assert bio_mod._parse_iso("2024-01-01T00:00:00Z") == datetime(2024, 1, 1, tzinfo=utc)
    assert bio_mod._parse_iso("2024-01-01 01:00:00 +0100") == datetime(2024, 1, 1, tzinfo=utc)
    # Offset-less is UTC, never local — the biography must not depend on the laptop.
    assert bio_mod._parse_iso("2024-01-01T00:00:00") == datetime(2024, 1, 1, tzinfo=utc)
    assert bio_mod._parse_iso("") is None
    assert bio_mod._parse_iso("not a date") is None


def test_short_date_renders_in_the_authors_own_offset_not_utc():
    """A20 (26-08-22 regen2 audit): a commit made 2026-05-31 00:10 +0100 is
    2026-05-30 23:10 UTC — `_parse_iso`'s UTC normalisation (correct for
    arithmetic) turned a calendar-date *display* of it into "2026-05-30", a
    day earlier than what both the author and GitHub's UI show. `_short_date`/
    `_month` (and therefore `_md_date`, which is `_short_date` plus escaping)
    must read the commit's own offset instead.
    """
    assert bio_mod._short_date("2026-05-31T00:10:00+01:00") == "2026-05-31"
    assert bio_mod._month("2026-05-31T00:10:00+01:00") == "May 2026"
    # An offset-less stamp still falls back to UTC — unchanged, and still
    # laptop-independent (mirrors _parse_iso's own contract).
    assert bio_mod._short_date("2026-05-31T00:10:00") == "2026-05-31"
    # The other direction: west of UTC, a late local evening lands on the
    # *next* UTC calendar day — the display must still read the earlier,
    # local date, not the later UTC-normalised one.
    assert bio_mod._short_date("2026-05-31T23:30:00-05:00") == "2026-05-31"
    # Arithmetic (`_parse_iso`) is unaffected — it still normalises to UTC,
    # which is what every age/sort/delta computation in this module needs.
    assert bio_mod._parse_iso("2026-05-31T00:10:00+01:00") == datetime(
        2026, 5, 30, 23, 10, tzinfo=timezone.utc
    )


def test_noise_and_metadata_path_classification():
    assert bio_mod._is_noise_path("node_modules/x/index.js")
    assert bio_mod._is_noise_path("sprawl/exporters/vendor/graphology.umd.min.js")
    assert bio_mod._is_noise_path("uv.lock")
    assert bio_mod._is_noise_path("a/.DS_Store")
    assert not bio_mod._is_noise_path("sprawl/detect.py")
    assert bio_mod._is_metadata_path(".gitignore")
    assert bio_mod._is_metadata_path("pyproject.toml")
    assert not bio_mod._is_metadata_path("sprawl/detect.py")


# --------------------------------------------------------------------------
# Rendered-output contracts (F9)
#
# Every P0 in the 26-08-10 audit was invisible to this file because it asserted
# on the `Biography` dataclass rather than on the rendered strings. These four
# tests are the ones that would have caught them, plus the reflection-driven
# parity test that would have caught all eight rows of A9.
# --------------------------------------------------------------------------


def test_an_all_empty_render_never_shrugs(tmp_path: Path):
    """A1: the degenerate page must explain itself, never say "Nothing to show"."""
    plain = tmp_path / "tiny"
    plain.mkdir()
    bio = build_biography(nx.Graph(), {}, plain, repo_name="tiny-repo",
                          llm=False, verbose=False)
    html, md = to_html(bio), to_markdown(bio)
    assert "Nothing to show here" not in html
    assert "Nothing to show here" not in md
    # And each empty section says *something* specific rather than nothing.
    assert html.count('class="empty"') == 5
    assert "not a git repository" in html and "not a git repository" in md
    # The map caption must not survive a map that was never drawn.
    assert "regions of the codebase" not in html


def test_markdown_code_spans_carry_no_backslashes(repo: Path, graph):
    """A2: `_md_esc` inside backticks corrupted 48 of 137 spans."""
    md = to_markdown(build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False))
    # Unescaped backtick pairs only — a `\`` in prose is a legitimate escape.
    spans = re.findall(r"(?<!\\)`([^`\n]*)(?<!\\)`", md)
    assert spans, "the document must contain code spans at all"
    assert [s for s in spans if "\\" in s] == []
    assert "test\\_" not in "".join(spans)


def test_commit_subject_backticks_render_as_code_not_literal_marks():
    """A13: a gitmoji-style subject's backtick-fenced code must not leak as

    literal backtick characters into HTML, and must not be corrupted by
    `_md_esc`'s blanket backslash-escaping in Markdown either. Real example
    from fastapi's own history: 'Add `description` parameter to all the
    security scheme classes, e.g. `APIKeyQuery(name="key", ...)`'.
    """
    subject = 'Add `description` parameter to `APIKeyQuery(name="key")`'
    bio = Biography(
        stats=RepoStats(name="x"),
        graveyard=[
            GraveEntry(
                kind="revert",
                title="src/security.py",
                detail="Reverted: something else entirely",
                citation=Citation(sha="a" * 40, date="2024-01-01T00:00:00+00:00"),
                subject=subject,
            )
        ],
    )
    html = to_html(bio)
    assert "`description`" not in html, "literal backticks must not reach HTML"
    assert "<code>description</code>" in html
    assert '<code>APIKeyQuery(name=&quot;key&quot;)</code>' in html

    md = to_markdown(bio)
    assert "\\`description\\`" not in md, "backslash-escaped backticks are wrong too"
    assert "`description`" in md
    assert "`APIKeyQuery(name=\"key\")`" in md


def test_era_sample_subject_backticks_render_as_code():
    """A13: the era 'what was actually being committed' list is also raw
    ``commit.subject`` text, not mined prose — same defect, same fix."""
    era = Era(
        start="2024-01-01T00:00:00+00:00",
        end="2024-02-01T00:00:00+00:00",
        commit_count=1,
        author_count=1,
        label="Early days",
        sample_subjects=["fix: correct the boundary handling in `_md_code`"],
    )
    bio = Biography(stats=RepoStats(name="x"), eras=[era])
    html = to_html(bio)
    assert "`_md_code`" not in html
    assert "<code>_md_code</code>" in html
    md = to_markdown(bio)
    assert "\\`_md_code\\`" not in md
    assert "`_md_code`" in md


def test_the_heading_outline_is_navigable(repo: Path, graph):
    """A3: every h2 was the string "Section one".."Section five"."""
    html = to_html(build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False))
    h1s = re.findall(r"<h1[^>]*>(.*?)</h1>", html, re.DOTALL)
    assert len(h1s) == 1
    # The h1's accessible name is the repo name and nothing else — the sub-line
    # used to be a <span> inside it.
    assert "<" not in h1s[0]
    h2s = [re.sub(r"<[^>]+>", "", h) for h in re.findall(r"<h2[^>]*>(.*?)</h2>", html, re.DOTALL)]
    assert h2s[:5] == [
        "The oldest code still standing",
        "The most scarred code in the repo",
        "The graveyard",
        "The load-bearing hack",
        "Eras",
    ]
    assert "Section one" not in "".join(h2s)
    # A landmark, a skip link and headings on the graveyard entries.
    assert '<main id="main">' in html
    assert 'class="skip"' in html
    graveyard = html.split('id="graveyard"', 1)[1].split("</section>", 1)[0]
    assert graveyard.count("<h3") >= 1


def probes(value, depth=0):
    """The strings a renderer would have to print to prove it read this.

    Item 4: this used to be structurally blind to every numeric field —
    ``int``/``float`` matched none of the branches below and fell through to
    the final ``return []``, so ``probes(133) == []`` and ``probes(1669) ==
    []`` regardless of where those numbers lived in :class:`Biography`. That
    made this the only field-parity guard in the module unable to see
    ``single_commit_authors``, ``total_scars``, ``nodes_with_scars``,
    ``commit_count`` or any other numeric field: it would stay green even if
    one of those were silently dropped from a renderer.
    """
    if depth > 2 or value in (None, "", [], {}, 0, 0.0, True, False):
        return []
    if dataclasses.is_dataclass(value):
        out = []
        for f in dataclasses.fields(value):
            out += probes(getattr(value, f.name), depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return probes(value[0], depth + 1) if value else []
    if isinstance(value, dict):
        return []
    if isinstance(value, str) and len(value) > 6 and not value.startswith("<"):
        # Both renderers print dates through `_short_date` and shas through
        # `Citation.label`, so probe the rendered form rather than the
        # stored one — otherwise the test demands the raw ISO stamp.
        if re.fullmatch(r"[0-9a-f]{40}", value):
            return [value[:9]]
        if re.match(r"^\d{4}-\d{2}-\d{2}T", value):
            return [value[:10]]
        return [value[:24]]
    if isinstance(value, float):
        # Every float field in this dataclass tree renders either through a
        # humanised phrase (`RepoStats.age_days`/`OldestEntry.age_days`, via
        # `_humanise_days` — never as a bare number) or at a fixed decimal
        # precision that differs per call site (churn `.2f`, centrality
        # `.3f`, score `.4f`, rank_score/interest never rendered at all).
        # There is no single formatted string this helper could reconstruct
        # generically, so floats are excluded on purpose, not by omission.
        return []
    if isinstance(value, int):
        # Every int field reachable here is rendered through `_plural` or an
        # `f"{n:,}"` literal (checked against every call site in
        # biography.py), so the comma-grouped form is what a renderer must
        # contain. Small values are skipped deliberately: a bare 1-2 digit
        # probe is too common in surrounding prose (badge counts, ordinals,
        # dates) to prove anything by matching — see A17/A8 for how crowded
        # this page's small numbers already are.
        return [f"{value:,}"] if abs(value) >= 100 else []
    return []


def test_probes_now_sees_numeric_fields():
    """Item 4, standalone: the exact blindness reported against this helper.

    ``probes(133)`` and ``probes(1669)`` — sprawl's own single-commit-author
    and scar-commit counts, per the comments on ``RepoStats`` — used to
    return ``[]`` regardless of magnitude, purely because ``int``/``float``
    matched no branch. They must now return a distinctive, comma-formatted
    probe, and small/zero/one-ish values must stay excluded (collision risk,
    or already short-circuited above as "no information").
    """
    assert probes(133) == ["133"]
    assert probes(1669) == ["1,669"]
    assert probes(0) == []
    assert probes(1) == []
    assert probes(7) == []  # too small to be a distinctive probe
    assert probes(0.93) == []  # floats render at a per-site fixed precision


def test_every_populated_field_reaches_both_renderers(repo: Path, graph):
    """A9/F9(d): a field the miner fills and no renderer prints is dead weight."""
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    bio.eras[0].blurb = "a blurb the labeller wrote"
    # Realistic large numeric fields (mirroring the comments on RepoStats,
    # measured off sprawl's own history) so the numeric branch of `probes`
    # above is actually exercised end to end, not just in isolation.
    bio.stats.author_count = 199
    bio.stats.single_commit_authors = 133
    bio.stats.total_scars = 1672
    html, md = to_html(bio), to_markdown(bio)

    missing = []
    for field_ in dataclasses.fields(bio):
        if field_.name in ("minimap", "gaps", "activity"):
            continue  # rendered as SVG / as gap copy / as a chart, not as text
        for probe in probes(getattr(bio, field_.name)):
            # A7: `Era.labelled_by`'s literal value is backend plumbing, not
            # reader-facing prose — both renderers now deliberately transform
            # it (HTML: an <abbr> tooltip reading "date range"; markdown: no
            # marker at all for the deterministic default, a "generated by
            # an LLM" dagger note for a real backend) instead of printing the
            # raw string "deterministic"/"kimi" inline. This generic probe
            # can't see through that transform, so it's excluded here the
            # same way minimap/gaps/activity are above.
            if field_.name == "eras" and probe == "deterministic":
                continue
            flat = _html.unescape(re.sub(r"<[^>]+>", "", html))
            if probe not in flat and probe not in md.replace("\\", ""):
                missing.append((field_.name, probe))
    assert missing == [], f"populated fields that reach neither renderer: {missing}"


def test_a_hostile_community_label_cannot_reach_the_page_as_markup():
    """A26: `bio.minimap.svg` is the one raw interpolation and nothing tested it."""
    G = nx.Graph()
    G.add_node("a", label="a.py", source_file="a.py", source_location="L1", community=0)
    G.add_node("b", label="b.py", source_file="b.py", source_location="L1", community=1)
    G.add_edge("a", "b")
    payload = "</title><script>alert(1)</script>"
    mm = build_minimap(G, {0: ["a"], 1: ["b"]}, {0: payload, 1: "ok"})
    assert payload not in mm.svg
    bio = Biography(stats=RepoStats(name="x"), minimap=mm)
    html = to_html(bio)
    assert payload not in html
    assert len(re.findall(r"<script\b", html)) == html.count("</script>") == 1


# --------------------------------------------------------------------------
# New rendering logic
# --------------------------------------------------------------------------


def test_remote_normalisation_is_an_allowlist(tmp_path: Path):
    n = bio_mod.normalise_remote
    assert n("git@github.com:owner/repo.git") == "https://github.com/owner/repo"
    assert n("https://github.com/owner/repo") == "https://github.com/owner/repo"
    assert n("ssh://git@gitlab.com/owner/repo.git") == "https://gitlab.com/owner/repo"
    assert n("https://www.github.com/owner/repo/") == "https://github.com/owner/repo"
    # Everything that is not a known forge plus a plain owner/repo is refused.
    for hostile in (
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "https://evil.example.com/owner/repo",
        "https://github.com.evil.test/owner/repo",
        "https://github.com/owner/repo\" onload=\"alert(1)",
        "https://github.com/../../etc/passwd",
        "",
        None,
    ):
        assert n(hostile) == "", hostile


def test_citations_link_out_when_a_forge_url_is_known(repo: Path, graph):
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False,
                          repo_url="git@github.com:demo/demo.git")
    assert bio.repo_url == "https://github.com/demo/demo"
    html, md = to_html(bio), to_markdown(bio)
    # The href carries the full object name; the visible label stays at nine.
    assert 'href="https://github.com/demo/demo/commit/' + "a" * 40 + '"' in html
    assert 'href="https://github.com/demo/demo/pull/1357"' in html
    assert ">aaaaaaaaa</a>" in html
    assert "https://github.com/demo/demo/commit/" + "a" * 40 in md
    # No URL known -> today's plain text, byte for byte.
    plain = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    assert plain.repo_url == ""
    assert "github.com" not in to_html(plain)


def _fork_and_upstream(tmp_path: Path) -> tuple[Path, str, str]:
    """A fork checkout shaped like this very repository's own: no ``origin``,
    only ``upstream`` — and ``upstream``'s URL rewritten to a forge host
    *after* cloning, so `git remote get-url` reports a real forge (passing
    `normalise_remote`) while `refs/remotes/upstream/*` still reflects
    exactly what was actually fetched (a local path, no network involved).

    Returns ``(fork_root, shared_sha, local_only_sha)`` — one commit that
    exists on both, and one made only in the fork after the "fork point",
    the way this project's own post-rename history is absent from its
    `upstream` (the graphify fork parent).
    """
    upstream_root = tmp_path / "upstream"
    upstream_root.mkdir()
    _git(upstream_root, "init", "-q", "-b", "main")
    (upstream_root / "shared.py").write_text("# shared\n", encoding="utf-8")
    _git(upstream_root, "add", "-A", date="2024-01-01T00:00:00+00:00")
    _git(upstream_root, "commit", "-q", "-m", "feat: shared history",
         date="2024-01-01T00:00:00+00:00")
    shared_sha = subprocess.run(
        ["git", "-C", str(upstream_root), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()

    fork_root = tmp_path / "fork"
    subprocess.run(
        ["git", "clone", "-q", "--origin", "upstream", str(upstream_root), str(fork_root)],
        check=True, capture_output=True, text=True,
    )
    # Rewrite the URL only — the remote-tracking refs the clone already
    # populated are untouched, so they still describe the real (local)
    # fetch, not this fake forge address.
    _git(fork_root, "remote", "set-url", "upstream", "https://github.com/demo/upstream")
    (fork_root / "local_only.py").write_text("# fork-local\n", encoding="utf-8")
    _git(fork_root, "add", "-A", date="2024-02-01T00:00:00+00:00")
    _git(fork_root, "commit", "-q", "-m", "feat: fork-local change",
         date="2024-02-01T00:00:00+00:00")
    local_sha = subprocess.run(
        ["git", "-C", str(fork_root), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    return fork_root, shared_sha, local_sha


def test_detect_repo_remote_reports_the_fallback_and_its_reachable_shas(tmp_path: Path):
    """A3 follow-up. `detect_repo_remote` must say *which* remote won (and
    that it was a fallback, not `origin`) so a caller can decide whether
    per-commit gating is needed; `reachable_shas` must then report exactly
    the fork-shared commit, not the fork-local one.
    """
    fork_root, shared_sha, local_sha = _fork_and_upstream(tmp_path)
    resolution = bio_mod.detect_repo_remote(fork_root)
    assert resolution.url == "https://github.com/demo/upstream"
    assert resolution.name == "upstream"
    assert resolution.is_fallback is True

    shas = bio_mod.reachable_shas(fork_root, resolution.name)
    assert shared_sha in shas
    assert local_sha not in shas
    # detect_repo_url (the plain-URL convenience wrapper) still agrees.
    assert bio_mod.detect_repo_url(fork_root) == resolution.url


def test_fallback_remote_citation_is_unlinked_when_the_commit_is_fork_local(tmp_path: Path):
    """A3: the graveyard-style bug this fixes directly — a citation for a
    commit that only exists in local (post-fork) history rendered as a link
    to the fallback remote regardless, a guaranteed 404 (verified against
    this repo's own `cb9704bca` against `upstream`'s graphify). A citation
    for a commit the fallback remote genuinely has must still link — that is
    the deliberate behaviour `detect_repo_remote`'s docstring justifies, and
    this must not regress it.
    """
    fork_root, shared_sha, local_sha = _fork_and_upstream(tmp_path)
    G = nx.Graph()
    G.add_node(
        "a", label="a.py", source_file="a.py", source_location="L1", community=0,
        scar_count=2,
        scars=[
            {"desc": "A real fix, present on the fallback remote too.",
             "commit": shared_sha, "date": "2024-01-01T00:00:00+00:00",
             "confidence": "EXTRACTED"},
            {"desc": "A fork-local change the fallback remote has never seen.",
             "commit": local_sha, "date": "2024-02-01T00:00:00+00:00",
             "confidence": "EXTRACTED"},
        ],
    )
    bio = build_biography(G, {0: ["a"]}, fork_root, llm=False, verbose=False)
    assert bio.repo_url == "https://github.com/demo/upstream"
    assert bio.repo_url_reachable is not None
    assert shared_sha in bio.repo_url_reachable
    assert local_sha not in bio.repo_url_reachable

    html, md = to_html(bio), to_markdown(bio)
    # Reachable: still a live link (the deliberate fallback behaviour).
    assert f'href="https://github.com/demo/upstream/commit/{shared_sha}"' in html
    assert f"https://github.com/demo/upstream/commit/{shared_sha}" in md
    # Fork-local: cited (the sha text is still on the page) but not linked.
    assert shared_sha[:9] in html
    assert local_sha[:9] in html
    assert f'href="https://github.com/demo/upstream/commit/{local_sha}"' not in html
    assert f"https://github.com/demo/upstream/commit/{local_sha}" not in md


def test_fallback_remote_banner_states_the_discontinuity_once(tmp_path: Path):
    """F1 (26-08-22 regen2 audit suggested enhancement): a distinct
    provenance signal from A1/A2's rename banner — this repo's own `origin`
    did not resolve, so every citation link on the page points at a
    *different* repository (the fallback remote). `repo_url_reachable`
    already gates individual citation links on this silently (see the two
    tests above); this states it once, up front, instead of leaving a
    reader to notice a scatter of unlinked citations and guess why.
    """
    fork_root, _shared_sha, _local_sha = _fork_and_upstream(tmp_path)
    bio = build_biography(nx.Graph(), {}, fork_root, llm=False, verbose=False)
    assert bio.fallback_remote_name == "upstream"
    banner = bio_mod._fallback_remote_banner(bio.fallback_remote_name)
    assert "upstream" in banner
    assert "different repository" in banner
    html, md = to_html(bio), to_markdown(bio)
    assert "different repository" in html
    assert "different repository" in md
    # A repo whose own `origin` resolves needs no such banner.
    assert bio_mod._fallback_remote_banner("") == ""


def test_story_overflow_is_collapsed_not_discarded():
    """A8: the cap used to be enforced by throwing the tail away."""
    G = nx.Graph()
    scars = [
        {"desc": f"a genuine production regression number {i} that broke every caller",
         "commit": f"{i:040x}", "date": "2024-01-01"}
        for i in range(9)
    ]
    G.add_node("a", label="a.py", source_file="a.py", source_location="L1",
               community=0, scar_count=42, scars=scars, churn_score=0.5)
    G.add_node("b", label="b.py", source_file="b.py", source_location="L1", community=0)
    G.add_edge("a", "b")
    ranked = rank_scarred(G)
    assert len(ranked[0].stories) == 9, "narratives past the fourth must survive"
    html = to_html(Biography(stats=RepoStats(name="x"), scarred=ranked))
    assert "42 scar commits" in html
    # A15: the badge must not present the shown count as the true total when
    # the excavation's scar_count (42) exceeds what got narrated (9).
    assert "9 of 42 narrated incidents" in html
    assert "5 more recorded incidents" in html
    for story in ranked[0].stories:
        assert _html.escape(story.desc) in html
    md = to_markdown(Biography(stats=RepoStats(name="x"), scarred=ranked))
    assert "9 of 42 narrated incidents" in md
    assert "<details><summary>5 more recorded incidents</summary>" in md


def test_no_cross_reference_link_lives_inside_a_details_summary():
    """Item 6: a collapsed scarred card put its `<a class="badge xref">`
    inside `<summary>` whenever the file had already appeared earlier on the
    page (test_export.py, test_cache.py on sprawl's own biography) — an
    interactive element nested inside another one, which Chrome flags and
    which is ambiguous to keyboard/screen-reader users. The permalink link
    was already kept out of collapsed summaries; the cross-reference chip
    must be too, without being dropped from the page altogether.
    """
    story = ScarStory(desc="a regression", citation=Citation(sha="a" * 40))
    scarred = [
        ScarredNode(
            node_id=f"n{i}", label=f"f{i}.py", source_file=f"f{i}.py",
            scar_count=3, churn_score=0.4, stories=[story],
        )
        for i in range(4)
    ]
    # The fifth card (position 5, past MAX_STORIES-style cutoff of 4) is
    # collapsed *and* shares a source_file with an oldest entry, so it must
    # carry a cross-reference chip.
    scarred.append(
        ScarredNode(
            node_id="n5", label="shared.py", source_file="shared.py",
            scar_count=2, churn_score=0.2, stories=[story],
        )
    )
    oldest = [
        OldestEntry(
            source_file="shared.py", label="shared.py", first_sha="b" * 40,
            first_date="2024-01-01T00:00:00+00:00", first_subject="feat: shared",
            age_days=10.0, commits_since=1,
        )
    ]
    bio = Biography(stats=RepoStats(name="x"), oldest=oldest, scarred=scarred)
    html = to_html(bio)
    # The chip still exists somewhere on the page...
    assert 'class="badge xref"' in html
    # ...but never inside a <summary>.
    for summary in re.findall(r"<summary>.*?</summary>", html, re.DOTALL):
        assert "<a " not in summary, summary


def test_collapsed_scarred_card_does_not_repeat_its_sumline_in_the_body():
    """A12: every collapsed card on the real page repeated its own `.sumline`
    teaser verbatim as the first line of its expanded body — the same
    sentence, read once collapsed and once again on open. The teaser stays
    (it is what lets a reader scan without opening); the body's own copy of
    the identical text does not."""
    story = ScarStory(desc="a regression that broke every caller", citation=Citation(sha="a" * 40))
    scarred = [
        ScarredNode(
            node_id=f"n{i}", label=f"f{i}.py", source_file=f"f{i}.py",
            scar_count=3, churn_score=0.4, why=f"why f{i}.py exists and matters",
            stories=[story],
        )
        for i in range(5)  # position 5 (index 4) is past MAX_STORIES_PER_NODE-style cutoff: collapsed
    ]
    bio = Biography(stats=RepoStats(name="x"), scarred=scarred)
    html = to_html(bio)
    assert html.count("why f4.py exists and matters") == 1
    # An *open* card (position <= 4) has no teaser, so its why paragraph is
    # the only place the text appears — and must still render.
    assert html.count("why f0.py exists and matters") == 1


def test_era_band_label_truncates_at_a_word_boundary():
    """Item 6 (cosmetic): the chart's era-band labels truncated mid-word even
    though a full word boundary existed inside the available room —
    "Security hardenin…" and "Skillgen and…" on the rendered page. The old
    rule only snapped to the last space when it fell in the second half of
    the cut budget, which missed by one or two characters on real labels.
    """
    # room=18 reproduces the exact reported case: cut = "Security hardenin",
    # whose only space (index 8) sits one short of the old room // 2 == 9
    # threshold, so the old code kept the sheared word.
    assert (
        bio_mod._fit_era_label("Security hardening and access control", 18)
        == "Security…"
    )
    # No space anywhere in the available room: falls back to a hard cut —
    # there is no word boundary to prefer.
    assert bio_mod._fit_era_label("Supercalifragilisticexpialidocious", 10) == "Supercali…"
    # Already fits: untouched.
    assert bio_mod._fit_era_label("Short", 19) == "Short"


def test_activity_buckets_the_whole_history_and_widens_for_long_repos():
    def commits(n, step_days):
        base = datetime(2020, 1, 1, tzinfo=timezone.utc)
        return [
            Commit(sha=f"{i:040x}",
                   date=(base + timedelta(days=i * step_days)).isoformat(),
                   author="a",
                   subject="fix: a regression" if i % 3 == 0 else "feat: a feature")
            for i in range(n)
        ]

    short = bio_mod.build_activity(commits(20, 3))
    assert short.bucket_days == 7
    assert sum(short.commits) == 20
    assert sum(short.scars) == len([i for i in range(20) if i % 3 == 0])
    # A fifteen-year history must not produce 780 weekly columns.
    long = bio_mod.build_activity(commits(400, 14))
    assert long.bucket_days > 7
    assert len(long.commits) <= bio_mod.ACTIVITY_MAX_BUCKETS + 1
    assert sum(long.commits) == 400
    assert bio_mod.build_activity([]).commits == []


def test_the_path_chip_keeps_the_directory(repo: Path, graph):
    """A14: `tests/test_extract.py` used to render as `test_extract.py`."""
    assert bio_mod._path_html("util.py", "src/util.py") == '<span class="path">src/</span>'
    assert bio_mod._path_html("util.py", "util.py") == ""
    assert bio_mod._path_html("Utilities", "src/util.py") == '<span class="path">src/util.py</span>'


def test_theme_flag_pins_the_palette(repo: Path, graph):
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    assert 'data-theme="light"' in to_html(bio, theme="light")
    assert 'data-theme="dark"' in to_html(bio, theme="dark")
    assert re.search(r"<html[^>]*data-theme", to_html(bio)) is None
    # Auto still ships both palettes and a print block.
    auto = to_html(bio)
    assert "prefers-color-scheme: light" in auto
    assert "@media print" in auto


def test_og_image_flag_adds_the_social_preview_meta_tags(repo: Path, graph):
    """F8 (carried deviation from the prior round's A19): opt-in only, because
    a file://-opened artifact has no URL of its own to guess an image from."""
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    html = to_html(bio, og_image="https://example.com/preview.png")
    assert '<meta property="og:image" content="https://example.com/preview.png">' in html
    assert '<meta name="twitter:image" content="https://example.com/preview.png">' in html
    # A real image upgrades the twitter card size, same as any other site.
    assert '<meta name="twitter:card" content="summary_large_image">' in html
    assert '<meta name="twitter:card" content="summary">' not in html


def test_og_image_is_omitted_entirely_without_the_flag(repo: Path, graph):
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    html = to_html(bio)
    assert "og:image" not in html
    assert "twitter:image" not in html
    # The plain card still ships — no image, no large-image card.
    assert '<meta name="twitter:card" content="summary">' in html


def test_og_image_value_is_escaped_through_the_esc_boundary(repo: Path, graph):
    """Same discipline as every other data sink in this module (AGENT NOTE:
    build_minimap is the only function allowed to emit raw markup) — a
    hostile-shaped value must not be able to close the attribute early."""
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    hostile = 'https://example.com/x.png"><script>alert(1)</script>'
    html = to_html(bio, og_image=hostile)
    assert "<script>alert(1)</script>" not in html
    assert "&quot;&gt;&lt;script&gt;" in html


def test_the_map_joins_files_to_regions_for_the_prose_coupling(graph):
    mm = build_minimap(graph, COMMUNITIES)
    assert mm.regions, "every drawn tile must be addressable from a source_file"
    assert all(isinstance(v, int) for v in mm.regions.values())
    assert 'id="rg0"' in mm.svg
    assert mm.region_labels and mm.region_labels[0][0] == 0


def test_bare_forty_hex_shas_are_shortened_in_prose():
    sha = "cb9704bcac0c8912a54eefbf62bf4cc06d25f470"
    assert bio_mod._shorten_shas(f"Replaced by sprawl. Since {sha}.") == (
        "Replaced by sprawl. Since cb9704bca."
    )


def test_truncation_breaks_on_a_word_boundary():
    text = "differing between macos and linux runners in the same job"
    out = bio_mod._clean(text, 30)
    assert out.endswith("…") and not out.endswith("mac…")
    assert " " not in out[-3:]
    # An already-truncated upstream string is tidied, not re-truncated.
    assert bio_mod._clean("a specific consequence which recur across many resol…").endswith(
        "many…"
    )


def test_strip_md_flattens_code_spans_and_bold_but_leaves_identifiers_alone():
    """Mined prose is often README/docstring text written *in* Markdown, and
    `_esc()` only makes backticks and asterisks HTML-safe -- it does not know
    they were meant as formatting. Found live: the README oldest-entry `why`
    rendered as literal "Type `/graphify` ... **knowledge graph** you can
    **query instead of grepping**"."""
    text = (
        "Type `/graphify` in your AI coding assistant and it maps your entire "
        "project into a **knowledge graph** you can **query instead of "
        "grepping** through files."
    )
    out = bio_mod._strip_md(text)
    assert "`" not in out and "**" not in out
    assert "/graphify" in out
    assert "knowledge graph" in out
    assert "query instead of grepping" in out

    # Markdown links unwrap to "text (url)" rather than vanishing.
    assert bio_mod._strip_md("see [the docs](https://example.com/x) for more") == (
        "see the docs (https://example.com/x) for more"
    )

    # Deliberately NOT touched: underscore emphasis and single-asterisk runs
    # would corrupt exactly the identifiers and expressions this module's own
    # mined text is full of.
    assert bio_mod._strip_md("call `__init__` then `test_detect_helper.py`") == (
        "call __init__ then test_detect_helper.py"
    )
    assert bio_mod._strip_md("the __init__ method needs test_a_b_c.py") == (
        "the __init__ method needs test_a_b_c.py"
    )
    assert bio_mod._strip_md("batch size 2*3*4 is exact") == "batch size 2*3*4 is exact"

    # A stray, unmatched delimiter is left as written rather than eaten.
    assert bio_mod._strip_md("the config uses a * wildcard") == "the config uses a * wildcard"
    assert bio_mod._strip_md("an unterminated `code span") == "an unterminated `code span"

    # Empty/falsy input passes through unchanged.
    assert bio_mod._strip_md("") == ""


def test_prose_composes_sha_shortening_with_markdown_stripping():
    sha = "cb9704bcac0c8912a54eefbf62bf4cc06d25f470"
    out = bio_mod._prose(f"Replaced by `sprawl`. Since {sha}. It is **gone**.")
    assert out == "Replaced by sprawl. Since cb9704bca. It is gone."


def _markdown_prose_graph() -> nx.Graph:
    """A node whose every mined-text field is itself written in Markdown --
    the shape of a README excerpt or an LLM-written blurb reaching the page
    verbatim."""
    G = nx.Graph()
    G.add_node(
        "a",
        label="a.py",
        source_file="a.py",
        source_location="L1",
        community=0,
        churn_score=0.9,
        scar_count=4,
        summary="Uses `flag` to toggle the **new engine**.",
        why=(
            "Type `/graphify` in your AI coding assistant and it maps your "
            "project into a **knowledge graph** you can **query instead of "
            "grepping**."
        ),
        gotchas=["Set `retries=3` for the **default** backoff."],
        scars=[
            {
                "desc": "The `parser` silently dropped **all** queued events.",
                "commit": "a" * 40,
                "confidence": "EXTRACTED",
            }
        ],
        deprecated={
            "is": True,
            "replacement": "Use `new.py` instead -- it is the **preferred** module.",
            "since": "v2",
            "commits": ["b" * 40],
        },
    )
    G.add_node("b", label="b.py", source_file="b.py", source_location="L1", community=0)
    G.add_edge("a", "b")
    return G


def test_markdown_syntax_in_mined_text_does_not_leak_into_the_rendered_page(tmp_path: Path):
    """The bug as the owner saw it live: a mined `why`/`summary`/scar-`desc`/
    gotcha/`deprecated` string that is itself Markdown must read as prose in
    both renderers, not show its backtick and asterisk punctuation."""
    plain = tmp_path / "x"
    plain.mkdir()
    bio = build_biography(
        _markdown_prose_graph(), {0: ["a", "b"]}, plain, llm=False, verbose=False
    )
    html = to_html(bio)
    md = to_markdown(bio)

    # The facts survive as readable prose in the HTML...
    assert "knowledge graph" in html
    assert "query instead of grepping" in html
    assert "default" in html and "retries=3" in html
    assert "preferred" in html and "new.py" in html
    # ...with no leftover Markdown delimiters anywhere in the rendered body.
    body = html.split("<body>", 1)[1]
    assert "`" not in body
    assert "**" not in body

    # Markdown output: the same content, unwrapped rather than backslashed
    # into `\*\*knowledge graph\*\*`.
    assert "knowledge graph" in md
    assert "\\*\\*knowledge graph\\*\\*" not in md
    assert "\\`/graphify\\`" not in md


# --------------------------------------------------------------------------
# Region naming, the hero swap, and the stranger-facing copy
# --------------------------------------------------------------------------


def test_regions_are_named_after_the_file_or_directory_that_dominates_them():
    """A map captioned "Community 0".."Community 467" tells a reader nothing.

    `.sprawl_labels.json` only exists after a naming pass has run, so on a
    merely-extracted repo every region used to fall back to its ordinal. The
    fallback has to be deterministic and offline — no LLM, no network.
    """
    derive = bio_mod.derive_community_labels
    G = nx.Graph()
    # c0: one file is 3 of 4 members -> named after the file.
    for i in range(3):
        G.add_node(f"a{i}", label=f"f{i}", source_file="pkg/core.py", community=0)
    G.add_node("a9", label="other", source_file="pkg/other.py", community=0)
    # c1: no single file reaches half, but one directory does (4 of 5).
    for i, name in enumerate(("one", "two", "three", "four")):
        G.add_node(f"b{i}", label=name, source_file=f"vendor/{name}.js", community=1)
    G.add_node("b9", label="stray", source_file="elsewhere.py", community=1)
    # c2: neither a file nor a directory has a majority -> structural hub.
    G.add_node("hub", label="hub_fn()", source_file="x/1.py", community=2)
    G.add_node("c1", label="c1", source_file="y/2.py", community=2)
    G.add_node("c2", label="c2", source_file="z/3.py", community=2)
    G.add_edge("hub", "c1")
    G.add_edge("hub", "c2")
    # c3: members that are not in the graph at all.
    communities = {
        0: ["a0", "a1", "a2", "a9"],
        1: ["b0", "b1", "b2", "b3", "b9"],
        2: ["hub", "c1", "c2"],
        3: ["ghost"],
    }
    labels = derive(G, communities)
    assert labels[0] == "pkg/core.py"
    assert labels[1] == "vendor"
    # A22 (26-08-22 regen2 audit): label_communities_by_hub's own label for
    # this community's hub is the bare symbol "hub_fn" (its "()" stripped) —
    # a real, useful label in a graph report, but not something a reader can
    # place on a map of paths. derive_community_labels now recognises a
    # non-path-shaped hub label and falls back to that same hub's own
    # source_file ("x/1.py") instead of shipping the bare symbol as a region
    # name — see _is_path_shaped/_hub_source_file.
    assert labels[2] == "x/1.py"
    assert labels[3] == "Community 3"
    # Deterministic: the same graph must produce byte-identical names.
    assert derive(G, communities) == labels
    # An explicit label always wins — an LLM naming pass is a deliberate act.
    explicit = derive(G, communities, {0: "The core", 1: ""})
    assert explicit[0] == "The core"
    assert explicit[1] == "vendor", "a blank explicit label must not win"


def test_bare_symbol_hub_label_falls_all_the_way_back_when_no_source_file_exists():
    """A22: the fallback in the test above (a bare symbol hub label ->
    that hub's own source_file) needs a source_file to fall back to. When the
    hub node genuinely has none, the bare symbol must still never reach the
    region name — the last resort ("Community {cid}") applies instead of
    shipping a code symbol as a path.
    """
    derive = bio_mod.derive_community_labels
    G = nx.Graph()
    G.add_node("hub", label="Depends()", community=7)  # no source_file at all
    G.add_node("c1", label="c1", community=7)
    G.add_edge("hub", "c1")
    labels = derive(G, {7: ["hub", "c1"]})
    assert labels[7] == "Community 7"
    assert "Depends" not in labels[7]


def test_colliding_region_labels_are_disambiguated_deterministically():
    """A16: three genuinely distinct communities can each independently earn
    the exact same name — a large file's own function-symbol nodes landing
    in different Leiden communities than its file-hub node is the real case
    this was found on (``sprawl/extract.py`` named three separate regions on
    this repo's own biography). Each name is individually correct; a reader
    just cannot tell the three circles apart. The fix is a suffix, not a
    dedup, and it has to survive the same determinism guarantee every other
    region name gets.
    """
    derive = bio_mod.derive_community_labels
    G = nx.Graph()

    # cid 5 (lowest -> processed first -> keeps the bare name).
    for i in range(3):
        G.add_node(f"e5_{i}", label=f"x{i}", source_file="sprawl/extract.py", community=5)
    G.add_node("e5_stray", label="s", source_file="sprawl/misc.py", community=5)

    # cid 37: also majority-named "sprawl/extract.py", but its *other* two
    # members recur on one specific file ("sprawl/build.py") -> a file-based
    # distinguisher is available and preferred.
    for i in range(3):
        G.add_node(f"e37_{i}", label=f"x{i}", source_file="sprawl/extract.py", community=37)
    for i in range(2):
        G.add_node(f"e37_b{i}", label=f"b{i}", source_file="sprawl/build.py", community=37)

    # cid 107: same majority name again, but its other three members recur on
    # one *directory* ("tests/fixtures/") rather than any single file -> a
    # directory-based distinguisher is available instead.
    for i in range(3):
        G.add_node(f"e107_{i}", label=f"x{i}", source_file="sprawl/extract.py", community=107)
    for name in ("a", "b", "c"):
        G.add_node(
            f"e107_f{name}", label=name,
            source_file=f"tests/fixtures/{name}.py", community=107,
        )

    # cid 200: same majority name again, but nothing else recurs at all (three
    # unrelated single-occurrence files/dirs) -> no meaningful distinguisher
    # exists, so this one falls back to a plain ordinal.
    for i in range(3):
        G.add_node(f"e200_{i}", label=f"x{i}", source_file="sprawl/extract.py", community=200)
    for name, path in (("a", "a/one.py"), ("b", "b/two.py"), ("c", "c/three.py")):
        G.add_node(f"e200_{name}", label=name, source_file=path, community=200)

    communities = {
        5: [f"e5_{i}" for i in range(3)] + ["e5_stray"],
        37: [f"e37_{i}" for i in range(3)] + [f"e37_b{i}" for i in range(2)],
        107: [f"e107_{i}" for i in range(3)] + ["e107_fa", "e107_fb", "e107_fc"],
        200: [f"e200_{i}" for i in range(3)] + ["e200_a", "e200_b", "e200_c"],
    }
    labels = derive(G, communities)

    # The lowest cid keeps the bare, undecorated name.
    assert labels[5] == "sprawl/extract.py"
    # The others are disambiguated, meaningfully when the data allows it...
    assert labels[37] == "sprawl/extract.py (with build.py)"
    assert labels[107] == "sprawl/extract.py (near tests/fixtures/)"
    # ...and with a plain, still-unique ordinal when it does not.
    assert re.fullmatch(r"sprawl/extract\.py \(\d+\)", labels[200])
    # No two communities ever end up reading as the same region.
    assert len({labels[5], labels[37], labels[107], labels[200]}) == 4
    # Determinism: repeated calls over the same graph must be byte-identical,
    # not just internally consistent — this is what lets two runs (and the
    # HTML/Markdown twins of one run) print the same names.
    assert derive(G, communities) == labels
    assert derive(G, communities) == derive(G, communities)


def test_region_display_name_strips_every_disambiguator_shape():
    """A22 (26-08-22 regen2 audit): `_distinguishing_suffix`'s three possible
    shapes are real information about *why* a region's derived name differs
    from a sibling's — useful on the map's own per-circle hover title, spec-
    speak in a legend row. `_region_display_name` (legend-only) must strip
    all three, and leave an undecorated name untouched.
    """
    strip = bio_mod._region_display_name
    assert strip("tests (near fastapi/security/)") == "tests"
    assert strip("sprawl/extract.py (with build.py)") == "sprawl/extract.py"
    assert strip("fastapi/routing.py (2)") == "fastapi/routing.py"
    assert strip("sprawl/extract.py") == "sprawl/extract.py"


def test_legend_region_groups_merges_case_and_suffix_duplicates_with_summed_counts():
    """A22: two real, distinct regions ("FastAPI" majority-named from a class
    a community's structural hub happens to be, "fastapi" majority-named
    from a directory) or a disambiguated pair ("tests" / "tests (near ...)")
    read as the same subject in a legend, even though each is a genuinely
    different map circle. The legend groups them; the underlying per-circle
    map — ordinals, hover titles — is untouched (this function only ever
    reads `region_labels`, a display list).
    """
    group = bio_mod._legend_region_groups
    rows = group([
        (0, "FastAPI", 113),
        (1, "fastapi", 90),
        (2, "tests", 38),
        (3, "tests (near fastapi/security/)", 42),
        (4, "sprawl/wiki.py", 12),
    ])
    by_label = {label: (ordinals, count) for ordinals, label, count in rows}
    assert set(by_label) == {"FastAPI", "tests", "sprawl/wiki.py"}
    fastapi_ordinals, fastapi_count = by_label["FastAPI"]
    assert set(fastapi_ordinals) == {0, 1}
    assert fastapi_count == 113 + 90
    tests_ordinals, tests_count = by_label["tests"]
    assert set(tests_ordinals) == {2, 3}
    assert tests_count == 38 + 42
    # Order is by summed count descending: merged "FastAPI" (203) outranks
    # merged "tests" (80), which outranks "sprawl/wiki.py" (12).
    assert [label for _o, label, _c in rows] == ["FastAPI", "tests", "sprawl/wiki.py"]
    # Deterministic: two calls over the same input produce the same order.
    assert group([
        (0, "FastAPI", 113), (1, "fastapi", 90), (2, "tests", 38),
        (3, "tests (near fastapi/security/)", 42), (4, "sprawl/wiki.py", 12),
    ]) == rows


def test_a_derived_label_colliding_with_an_explicit_one_is_suffixed_not_the_explicit_one():
    """An explicit label — hand-written or from an LLM naming pass — is a
    deliberate act and must never be edited, even to disambiguate it. Only a
    *derived* name that collides with it is the one that gets suffixed.
    """
    derive = bio_mod.derive_community_labels
    G = nx.Graph()
    for i in range(3):
        G.add_node(f"n{i}", label=f"n{i}", source_file="sprawl/extract.py", community=2)
    communities = {1: ["ghost"], 2: ["n0", "n1", "n2"]}
    labels = derive(G, communities, {1: "sprawl/extract.py"})
    assert labels[1] == "sprawl/extract.py", "the explicit label must be untouched"
    assert labels[2] != "sprawl/extract.py"
    assert labels[2].startswith("sprawl/extract.py (")


def test_vendored_regions_stay_on_the_map_but_drop_out_of_the_largest_regions_ranking():
    """A16's second half: `sprawl/exporters/vendor/sigma.min.js` is real graph
    structure and used to rank as high as #10 among "the largest regions" —
    presented as if it were part of the codebase the biography narrates. It
    should stay on the map (a reader can still see and hover it) but not be
    counted among the ranked "largest regions" any more than a lockfile is
    counted among rank_scarred's candidates elsewhere in this module.
    """
    G = nx.Graph()
    for i in range(5):
        G.add_node(f"a{i}", label=f"f{i}", source_file="pkg/core.py", community=0)
    for i in range(3):
        G.add_node(f"b{i}", label=f"g{i}", source_file="pkg/other.py", community=1)
    for i in range(4):
        G.add_node(
            f"c{i}", label=f"h{i}",
            source_file="sprawl/exporters/vendor/sigma.min.js", community=2,
        )
    communities = {
        0: [f"a{i}" for i in range(5)],
        1: [f"b{i}" for i in range(3)],
        2: [f"c{i}" for i in range(4)],
    }
    labels = {
        0: "pkg/core.py",
        1: "pkg/other.py",
        2: "sprawl/exporters/vendor/sigma.min.js",
    }
    minimap = build_minimap(G, communities, labels, verbose=False)
    # Still real, still drawn: one disc per community, vendored or not.
    assert minimap.svg.count("<circle") == 3
    assert minimap.tile_count == 3
    # But it is bigger than pkg/other.py's region (4 members vs 3) and must
    # still not appear in the ranked list the legend/markdown "top" reads.
    ranked_labels = [label for _o, label, _n in minimap.region_labels]
    assert ranked_labels and "sprawl/exporters/vendor/sigma.min.js" not in ranked_labels
    assert set(ranked_labels) == {"pkg/core.py", "pkg/other.py"}
    # Not named on the map's own top-tile labels either.
    on_map_labels = re.findall(r'class="mm-label"[^>]*>([^<]+)</text>', minimap.svg)
    assert not any("sigma" in t or "vendor" in t for t in on_map_labels)
    # The exclusion is disclosed, not silent.
    assert "vendor" in minimap.note.lower() or "generated" in minimap.note.lower()


def test_the_map_is_the_hero_and_the_activity_chart_leads_the_eras(repo: Path, graph):
    """The owner's report: "the graphs should be hero not the git chart"."""
    html = to_html(build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False))
    hero = html.split('<header class="hero">', 1)[1].split("</header>", 1)[0]
    assert 'class="mapfig"' in hero, "the region map must be in the hero"
    assert 'figure class="chart"' not in hero, "the commit chart must not be"
    timeline = html.split('id="timeline"', 1)[1].split("</section>", 1)[0]
    assert 'figure class="chart"' in timeline
    # ...and it leads the section rather than trailing the era rows.
    assert timeline.index('figure class="chart"') < timeline.index('class="era"')
    # The rail keeps its three blocks and does not duplicate the map.
    rail = html.split('<aside class="rail"', 1)[1].split("</aside>", 1)[0]
    assert "minimap" not in rail and "map-wrap" not in rail
    assert rail.count('class="rail-h"') == 3


def test_the_hero_map_explains_itself_to_a_stranger(repo: Path, graph):
    """A5's charge was that the SVG is decorative. A hero has to earn the slot."""
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    html = to_html(bio)
    # A legend that says what a circle is, what its size means, what its
    # colour means, and what a line means.
    key = html.split('<ul class="keylist">', 1)[1].split("</ul>", 1)[0]
    assert "One circle is one region" in key
    assert "Bigger circles hold more code" in key
    assert "A line is a dependency" in key
    # Real names on the map itself, not ordinals.
    labels = re.findall(r'class="mm-label"[^>]*>([^<]+)</text>', bio.minimap.svg)
    assert labels and not any(label.startswith("Community ") for label in labels)
    # A visible region list whose swatches can only ever be a hex literal.
    assert 'class="regionlist"' in html
    for style in re.findall(r'class="rdot" style="background:([^"]*)"', html):
        assert re.fullmatch(r"#[0-9a-fA-F]{3,8}", style), style
    # A5: `sprawl biography` never writes `graph.html` — only the separate
    # `sprawl build`/`sprawl view` pipeline does, into a directory this
    # renderer cannot see or verify. Without an interactive-map payload the
    # CTA must not appear at all (a confidently-wrong link is worse than no
    # link); with one, it points in-page at the embedded Sigma canvas.
    assert "Open the full interactive graph" not in html
    assert 'href="graph.html"' not in html


def test_the_interactive_graph_cta_points_in_page_never_at_graph_html(repo: Path, graph):
    """A5: both CTAs used to hardcode `href="graph.html"`, a file the
    biography command never writes. When `--interactive-map` embeds a Sigma
    canvas in the same document, the link must point at it instead.
    """
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    without = to_html(bio)
    assert "graph.html" not in without
    assert "Open the full interactive graph" not in without

    with_map = to_html(bio, interactive_map='<div id="sigmamap"></div>')
    assert "graph.html" not in with_map
    assert with_map.count('href="#sigmamap">Open the full interactive graph') == 2


def test_the_map_coupling_is_discoverable_and_addressable(repo: Path, graph):
    """F3's coupling is worth far more now the map is always on screen."""
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    html = to_html(bio)
    # Prose carries data-region; the legend carries data-regionkey. They must
    # stay distinct, or a click on the map scrolls to the hero legend instead
    # of to the article.
    assert 'data-region="' in html and 'data-regionkey="' in html
    # Only regions the prose actually mentions offer a jump.
    jumps = set(re.findall(r'data-jump="(\d+)"', html))
    mentioned = {
        str(bio.minimap.regions[node.source_file])
        for node in bio.scarred
        if node.source_file in bio.minimap.regions
    }
    assert jumps and jumps <= mentioned | {
        str(bio.minimap.regions[e.source_file])
        for e in bio.oldest
        if e.source_file in bio.minimap.regions
    }
    # Every jump target exists in the document.
    for region in jumps:
        assert f'data-region="{region}"' in html


def test_total_scars_matches_the_chart_legends_distinct_commit_count(repo: Path, graph):
    """A4: the wording fix (`_scar_sentence`) landed first, but nobody checked
    that ``stats.total_scars``'s *value* actually was "commits whose message
    reads like a fix, a revert or a regression". It was a per-file sum of
    excavated ``scar_count`` instead — a commit touching 5 files counted 5×
    — while the activity chart's own legend and aria-label read the true
    distinct-commit count straight from ``bio.activity.scars``. On sprawl's
    real biography this was 1,672 vs 628 for the same page. `total_scars`
    must now equal `sum(activity.scars)` exactly, and every "scar commits"
    surface (hero tile, rail, précis, markdown) must print that same number
    — not the old per-file sum, which still exists but only as
    `total_scar_touches` and is never labelled "scar commits".
    """
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    true_count = sum(bio.activity.scars)
    assert true_count > 0, "the fixture repo must contain real fix/revert commits"
    assert bio.stats.total_scars == true_count
    # The old per-node-sum semantics (engine scar_count=6 + util scar_count=3
    # in this fixture's graph) must survive as a distinctly-named field, not
    # silently vanish or masquerade as `total_scars`.
    assert bio.stats.total_scar_touches == 9
    assert bio.stats.total_scars != bio.stats.total_scar_touches

    html, md = to_html(bio), to_markdown(bio)
    formatted = f"{true_count:,}"
    # The chart legend and aria-label (the ground truth this bug was verified
    # against) print the same figure the headline surfaces now must match.
    assert f"({formatted})" in html  # chart legend: "of which fixes & reverts (N)"
    assert f"{formatted} read as fixes or reverts" in html
    # Hero stat tile.
    assert f'<b>{formatted}</b><span><abbr title="commits whose message reads' in html
    # Rail "at a glance" row.
    assert f"<dt>Scar commits</dt><dd>{formatted}</dd>" in html
    # The hero sub-line (_scar_sentence).
    assert f"there are {formatted} commits whose message reads like a fix" in html
    # Markdown précis line.
    assert f"{formatted} scar commits" in md


def test_scar_language_is_consistent_across_every_surface(repo: Path, graph):
    """Three surfaces used to give three different answers to one question."""
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    for narrated in (0, 1, 3):
        bio.stats.nodes_with_scars = narrated
        bio.stats.total_scars = 42
        html, md = to_html(bio), to_markdown(bio)
        for text in (html, md):
            # The distinction is defined in words where the reader meets it.
            assert "commits whose message reads like a fix" in text
            # And never restated as a bare, unexplained contradiction.
            assert "carry incident narratives" not in text
            # Item 3: the singular case had no singular branch — "1 of those
            # files also carry a written incident" shipped ungrammatically.
            if narrated == 1:
                assert "1 of those files also carries a written incident" in text
                assert "also carry a written incident" not in text
            elif narrated:
                assert (
                    f"{narrated:,} of those files also carry a written incident"
                    in text
                )
        # The rail names what it is counting rather than calling it "scars".
        assert "Files with a written incident" in html
        assert "Files with scars" not in html
    bio.stats.nodes_with_scars = 0
    assert "None of those files carries a written incident yet" in to_html(bio)


def test_the_page_says_what_a_repository_biography_is(repo: Path, graph):
    """b): the only framing was a two-word kicker."""
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    for text in (to_html(bio), to_markdown(bio)):
        assert "A repository biography is what a codebase" in text
        assert "git history says about itself when someone reads all of it" in text
        # A10: the claim used to end "no opinions, no interviews, no
        # guesses" — false, given the page's own EXTRACTED/INFERRED
        # provenance tags and LLM-written era titles. The honest version
        # keeps "no opinions, no interviews" (still true) and replaces the
        # absolute "no guesses" with an acknowledgement of the confidence
        # system the page actually ships.
        assert "no opinions, no interviews" in text
        assert "no opinions, no interviews, no guesses" not in text
        assert "carries its source and how confident sprawl is in it" in text
        assert "the commit is cited next to it" in text
        # Item 1: "sprawl" the tool vs. the repo being read was never
        # disambiguated. The sentence must name both roles explicitly and be
        # built from the repo's own name, not hardcoded to this repo. (Cut
        # just short of each apostrophe — `_esc` turns `'` into `&#x27;` in
        # the HTML twin, same reason the assertion above stops at "codebase".)
        assert "sprawl is a tool that mines a codebase" in text
        assert "This is sprawl" in text
        assert f"biography of {bio.stats.name}" in text


def test_the_orientation_lands_before_the_first_ambiguous_sentence():
    """Item 1: the h1 was a bare repo name and the very next sentence started
    "sprawl read 384 of its files back through git…" — on a repo literally
    named sprawl (this one, dogfooding its own tooling), that reads as the
    page describing itself with nothing said out loud. The orientation
    sentence must land before that one in the HTML (Markdown already had this
    order), and the fix must work identically for a repo that is not sprawl.
    """
    bio = Biography(
        stats=RepoStats(name="sprawl", excavated_nodes=384, total_scars=1672),
        excavated=True,
    )
    html = to_html(bio)
    assert html.index("sprawl is a tool that mines") < html.index("sprawl read 384")
    other = Biography(
        stats=RepoStats(name="fastapi", excavated_nodes=10, total_scars=5),
        excavated=True,
    )
    assert "biography of fastapi" in to_html(other)


def test_the_era_provenance_chip_defines_itself(repo: Path, graph):
    """The prov-chip next to an era's <h3> used to render as a bare uppercase
    word ("CLAUDE-CLI", "DATE RANGE") with no title, no tooltip, and no
    context — a stranger had no way to know it named the LLM backend that
    wrote the era's title. It must now define itself via <abbr>, for both
    the LLM-labelled case (the value is not always "claude-cli" — it is
    whatever `distill.resolve_backend` returned) and the deterministic,
    no-LLM case.
    """
    # Deterministic: no LLM ran, chip reads "date range" and says so.
    det = bio_mod._prov_chip_html("deterministic")
    assert det.startswith('<span class="prov-chip"><abbr title="')
    assert ">date range</abbr></span>" in det
    assert "no LLM ran" in det
    assert bio_mod._prov_chip_html("") == det  # unset is equivalent to unset

    # LLM-labelled: an arbitrary backend name, not hardcoded to claude-cli.
    kimi = bio_mod._prov_chip_html("kimi")
    assert ">kimi</abbr></span>" in kimi
    assert "written by an LLM (kimi)" in kimi
    assert "claude-cli" not in kimi

    # Wired into the real era HTML, not just reachable in isolation.
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    assert bio.eras[0].labelled_by == "deterministic"
    assert det in to_html(bio)
    bio.eras[0].labelled_by = "kimi"
    assert kimi in to_html(bio)
    # A7: markdown used to repeat "· labelled by kimi" as bare inline prose
    # on every single era with no definition anywhere on the page — the
    # markdown equivalent of the pre-fix HTML chip's problem. It now marks
    # only the LLM-labelled era with a dagger and states the backend once,
    # methodology-note style, after the section.
    md = to_markdown(bio)
    assert "· labelled by kimi" not in md
    assert "title generated by an LLM †" in md
    assert "`kimi`" in md


def test_the_precis_reads_as_a_sentence_not_a_formula(repo: Path, graph):
    """c): "churn 0.93 x 1,658 connections x 0 documented traps"."""
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    bio.load_bearing = LoadBearing(
        node_id="n", label="extract.py", source_file="src/extract.py",
        churn_score=0.93, degree=1658, centrality=0.5, score=0.4,
    )
    for text in (to_html(bio), to_markdown(bio)):
        assert "It changes more often than almost anything else here" in text
        assert "1,658 other parts of the graph connect to it" in text
        assert "no traps have been documented in it yet" in text
        assert "churn 0.93 ×" not in text
    # The badge words a stranger cannot infer carry a definition.
    html = to_html(bio)
    assert "<abbr title=\"how often this file changes" in html
    assert "how central this file is in the dependency graph" in html


def test_load_bearing_score_tooltip_states_the_real_formula(repo: Path, graph):
    """A15: find_load_bearing computes churn * centrality * (1 + len(gotchas))
    but the score badge's tooltip used to say "churn x centrality x
    documented traps" — dropping the +1. On a page whose pitch is "you can
    check the work", the tooltip must match the code exactly."""
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    bio.load_bearing = LoadBearing(
        node_id="n", label="extract.py", source_file="src/extract.py",
        churn_score=0.93, degree=1658, centrality=0.5, gotchas=[], score=0.4,
    )
    html = to_html(bio)
    assert "churn x centrality x documented traps" not in html
    assert "churn x centrality x (1 + documented traps)" in html
    md = to_markdown(bio)
    assert "churn × centrality × gotcha count" not in md
    assert "churn × centrality × (1 + documented traps)" in md


def test_a_long_author_tail_is_measured_and_explained(repo: Path, graph):
    """d): "199 authors" on a four-month-old repo, with no explanation."""
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    assert bio.stats.author_count >= 2
    # Ada wrote most of the fixture's commits; Grace wrote several, so the
    # fixture has no one-commit tail and the page must not invent one.
    bio.stats.author_count = 199
    bio.stats.single_commit_authors = 133
    for text in (to_html(bio), to_markdown(bio)):
        assert "199 distinct names appear as commit authors" in text
        assert "133 of them appear on exactly one commit" in text
        assert "imported, forked or squashed in" in text
    bio.stats.single_commit_authors = 0
    assert "appear on exactly one commit" not in to_html(bio)
    bio.stats.author_count = 1
    assert bio_mod._author_sentence(bio.stats) == ""


def test_same_commit_siblings_collapse_into_one_entry():
    """e): seven of eight entries said "Arrived in the same commit as the entry
    above." — the same true fact, printed seven times."""
    entries = [
        OldestEntry(
            label=f"f{i}.py", source_file=f"src/f{i}.py",
            first_sha="a" * 40, first_date="2024-01-01T00:00:00+00:00",
            first_subject="feat: the big bang", age_days=100.0, commits_since=i + 1,
        )
        for i in range(4)
    ]
    entries.append(
        OldestEntry(
            label="late.py", source_file="src/late.py",
            first_sha="b" * 40, first_date="2024-02-01T00:00:00+00:00",
            first_subject="feat: much later", age_days=70.0, commits_since=2,
        )
    )
    bio = Biography(stats=RepoStats(name="x"), oldest=entries)
    html = to_html(bio)
    assert "Arrived in the same commit as the entry above" not in html
    # One top-level entry per birth commit, the rest folded underneath.
    oldest = html.split('id="oldest"', 1)[1].split("</section>", 1)[0]
    assert oldest.count('<ul class="plain">') == 1
    assert oldest.count('<li class="entry" id=') == 2
    assert "3 more files in this list arrived in that same commit" in oldest
    assert "+3 in the same commit" in oldest
    # Nothing is lost: every file keeps its heading and its own permalink
    # (`_path_html` renders the directory as a chip, so the full path only
    # appears in the anchor), and both birth subjects still render.
    for entry in entries:
        assert f">{entry.label}</span>" in oldest
        assert f'id="old-{entry.source_file.replace("/", "-").replace(".", "-")}"' in oldest
    assert "the big bang" in oldest and "much later" in oldest
    # The section still counts all five.
    assert "5 entries" in html
    # Markdown says it once too, and names what the sibling arrived with.
    md = to_markdown(bio)
    assert md.count("That first commit: *feat: the big bang*") == 1
    assert "Arrived in the same commit as `src/f0.py`" in md


# --------------------------------------------------------------------------
# "How this repo compares" removal, and the self-comparison sentence that
# survives it (A5, docs/plan/26-09-07-audit-launch.md)
# --------------------------------------------------------------------------


def test_comparison_infrastructure_is_gone():
    """A5: the whole synthetic-corpus comparison table/section is removed,
    not shrunk — REFERENCE_GRAPHS had only two synthetic (httpx,
    mixed-corpus) rows left after an earlier audit round removed the two
    real reference corpora, so nothing defensible remained to keep a
    "how this repo compares" section for.
    """
    for name in (
        "REFERENCE_GRAPHS",
        "_reference_graphs",
        "_reference_graph_path",
        "_live_reference_stats",
        "_private_corpus_label",
        "_live_reference_scar_density",
        "_reference_scar_comparison",
        "_comparison_rows",
        "_comparison_html",
    ):
        assert not hasattr(bio_mod, name), f"{name} should have been removed with A5"


def test_no_biography_render_mentions_how_this_repo_compares():
    """A5: neither renderer emits the old section heading, its synthetic-
    benchmark hedge copy, or a `table.compare` at all, on a repo big enough
    to have exercised every other section.
    """
    stats = RepoStats(
        name="fastapi-like", node_count=5000, edge_count=9000, tracked_files=400,
        commit_count=2000, author_count=50, excavated_nodes=400,
        total_scar_touches=200, nodes_with_scars=80,
    )
    scarred = [
        ScarredNode(
            node_id=f"n{i}", label=f"f{i}.py", source_file=f"f{i}.py",
            scar_count=5, churn_score=0.5,
            stories=[ScarStory(desc="a regression", citation=Citation(sha="a" * 40))],
        )
        for i in range(3)
    ]
    bio = Biography(stats=stats, scarred=scarred)
    html = to_html(bio)
    md = to_markdown(bio)
    for text in (html, md):
        assert "How this repo compares" not in text
        assert "synthetic benchmark" not in text
        assert "reference graph" not in text.lower()
    assert 'table class="compare"' not in html


def test_scar_density_self_comparison_survives_inside_the_scarred_section():
    """A5: `_scar_distribution`'s sentence is real self-comparison (this
    repo's featured file against its own median) with no reference corpus
    involved, so it is kept — relocated into "the most scarred" section
    rather than anchoring the removed comparison table.
    """
    stats = RepoStats(
        name="x", node_count=10, edge_count=10, tracked_files=5,
        excavated_nodes=5, total_scar_touches=20, nodes_with_scars=1,
    )
    scarred = [
        ScarredNode(
            node_id="n", label="hot.py", source_file="hot.py",
            scar_count=15, churn_score=0.9,
            stories=[ScarStory(desc="a regression", citation=Citation(sha="a" * 40))],
        )
    ]
    bio = Biography(stats=stats, scarred=scarred)
    line = bio_mod._scar_distribution(bio)
    assert "per file on average" in line
    html = to_html(bio)
    md = to_markdown(bio)
    assert line in html
    assert line in md


# --------------------------------------------------------------------------
# P2 copy/label fixes (A21, A24)
# --------------------------------------------------------------------------


def test_indef_article_picks_an_before_a_vowel_sounding_number():
    """A21: "a 8,338-node" reads wrong — "eight thousand..." starts with a
    vowel sound. Only 8, 11, 18 and 80-89 (as the leading spoken digit group)
    read that way in English; everything else takes "a"."""
    assert bio_mod._indef_article(8338) == "an"
    assert bio_mod._indef_article(8) == "an"
    assert bio_mod._indef_article(11) == "an"
    assert bio_mod._indef_article(18) == "an"
    assert bio_mod._indef_article(80) == "an"
    assert bio_mod._indef_article(89) == "an"
    assert bio_mod._indef_article(800_000) == "an"  # "eight hundred thousand..."
    assert bio_mod._indef_article(11_000) == "an"  # "eleven thousand..."
    assert bio_mod._indef_article(1) == "a"
    assert bio_mod._indef_article(2) == "a"
    assert bio_mod._indef_article(12) == "a"  # "twelve" — consonant sound
    assert bio_mod._indef_article(100) == "a"  # "one hundred"
    assert bio_mod._indef_article(180_000) == "a"  # "one hundred eighty thousand"
    assert bio_mod._indef_article(22) == "a"


def test_footer_uses_an_before_an_eight_leading_node_count():
    """End-to-end: both format footers used to hardcode "a {node_count:,}-node"."""
    stats = RepoStats(name="demo", node_count=8338, commit_count=5)
    bio = Biography(stats=stats)
    html = to_html(bio)
    md = to_markdown(bio)
    assert "an 8,338-node" in html
    assert "a 8,338-node" not in html
    assert "an 8,338-node" in md
    assert "a 8,338-node" not in md


def test_grave_kind_phrase_pluralises_revert_but_not_the_adjective_kinds():
    """A21: "4 revert" should read "4 reverts"; "deprecated"/"deleted" are
    adjectives standing in for an elided noun and never take a trailing "s".

    A14: "abandoned" used to be the same bare adjective, but on its own it
    read as a claim about the *file* even though roughly a third of these
    entries are still tracked (the approach died, not the file) — it is now
    the full noun phrase "abandoned approach(es)" at every count.
    """
    assert bio_mod._grave_kind_phrase(4, "revert") == "4 reverts"
    assert bio_mod._grave_kind_phrase(1, "revert") == "1 revert"
    assert bio_mod._grave_kind_phrase(3, "deprecated") == "3 deprecated"
    assert bio_mod._grave_kind_phrase(2, "abandoned") == "2 abandoned approaches"
    assert bio_mod._grave_kind_phrase(1, "abandoned") == "1 abandoned approach"
    assert bio_mod._grave_kind_phrase(5, "deleted") == "5 deleted"


def test_precis_graveyard_detail_pluralises_reverts():
    """The hero précis line ("Buried: ... — N abandoned, N deleted, N
    revert.") must read "N reverts", not "N revert"."""
    graveyard = [
        GraveEntry(kind="revert", title=f"r{i}.py", detail="reverted") for i in range(4)
    ] + [GraveEntry(kind="deleted", title="gone.py", detail="removed")]
    bio = Biography(stats=RepoStats(name="demo"), graveyard=graveyard)
    html = bio_mod._precis_html(bio)
    assert "4 reverts" in html
    assert "4 revert," not in html and "4 revert " not in html
    md_lines = bio_mod._precis_md(bio)
    md = "\n".join(md_lines)
    assert "4 reverts" in md


def test_precis_graveyard_breakdown_sums_to_the_headline_count():
    """A10: fastapi's own render said "Buried: 13 ... — 6 deleted, 4
    reverts, 2 abandoned" = 12, because `kinds.most_common(3)` silently
    dropped the rarest kind ("Deprecated (1)") from the breakdown while the
    headline count still included it. There are only four possible kinds,
    so the breakdown must always list all of them the graveyard actually
    has, and the counts in it must sum to the headline."""
    graveyard = (
        [GraveEntry(kind="deleted", title=f"d{i}.py", detail="removed") for i in range(6)]
        + [GraveEntry(kind="revert", title=f"r{i}.py", detail="reverted") for i in range(4)]
        + [GraveEntry(kind="abandoned", title=f"a{i}.py", detail="abandoned") for i in range(2)]
        + [GraveEntry(kind="deprecated", title="dep.py", detail="deprecated")]
    )
    bio = Biography(stats=RepoStats(name="demo"), graveyard=graveyard)
    for text in (bio_mod._precis_html(bio), "\n".join(bio_mod._precis_md(bio))):
        assert "6 deleted" in text
        assert "4 reverts" in text
        assert "2 abandoned" in text
        assert "1 deprecated" in text
        counts = [int(n) for n in re.findall(r"(\d+) (?:deleted|reverts?|abandoned|deprecated)", text)]
        assert sum(counts) == len(graveyard) == 13


def test_prose_collapses_an_accidental_double_slash_path_join():
    """A21: "/docs" + "/redoc" naively concatenated reads "/docs//redoc"."""
    assert bio_mod._prose("Interactive docs live at /docs//redoc for now.") == (
        "Interactive docs live at /docs/redoc for now."
    )
    # A scheme separator is never touched — ":" breaks the word-boundary
    # lookbehind the collapse relies on.
    assert bio_mod._prose("See https://example.com/docs for details.") == (
        "See https://example.com/docs for details."
    )
    # A genuine single slash is left alone.
    assert bio_mod._prose("Config lives at app/config.py.") == (
        "Config lives at app/config.py."
    )


def test_bucket_phrase_is_a_complete_noun_phrase():
    """A21: "commits per 8-week" has no noun for "8-week" to modify."""
    assert bio_mod.Activity(bucket_days=7).bucket_phrase == "week"
    assert bio_mod.Activity(bucket_days=56).bucket_phrase == "8-week period"
    assert bio_mod.Activity(bucket_days=5).bucket_phrase == "5-day period"


def test_chart_legend_reads_commits_per_period_not_a_bare_adjective(repo: Path, graph):
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    bio.activity.bucket_days = 56
    html = to_html(bio)
    assert "commits per 8-week period" in html
    assert "commits per 8-week<" not in html


def test_era_note_explains_gitmoji_shortcode_vs_emoji_is_real_history(repo: Path, graph):
    """A21: era one showing raw `:sparkles:` shortcodes while later eras show
    the rendered emoji for the same convention is faithful to real commit
    history, not a rendering bug — the page must say so rather than silently
    render an inconsistency a stranger would read as broken."""
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    html = to_html(bio)
    md = to_markdown(bio)
    for text in (html, md):
        assert "real history, not a rendering bug" in text
        assert "gitmoji" in text.lower()
        assert ":sparkles:" in text


def test_commits_stat_tile_discloses_the_no_merges_count(repo: Path, graph):
    """A24: the "commits" tile is a --no-merges count under the hood (every
    read_history call passes --no-merges) but used to carry no tooltip, while
    the neighbouring "authors" tile already explained itself."""
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    html = to_html(bio)
    stat_block = html.split('class="stats"', 1)[1].split("</div></div>", 1)[0]
    assert "no-merges" in stat_block
    assert "<abbr title=" in stat_block and ">commits</abbr>" in stat_block


def test_author_sentence_states_the_no_attribution_policy(repo: Path, graph):
    """A24: a page listing "911 authors" but never naming FastAPI's creator
    reads as an omission unless it states the policy outright. Decision (b):
    this page counts authors and never ranks or names one as "the creator" —
    most-commits is not reliably "who started it" (could be a bot, could be
    later cleanup work), so no name is ever surfaced."""
    stats = RepoStats(name="demo", author_count=199, commit_count=500,
                       single_commit_authors=133)
    sentence = bio_mod._author_sentence(stats)
    assert "counts authors, not credit" in sentence
    assert "not reliably who started the project" in sentence
    # And with no long tail at all — the policy sentence still must appear,
    # it does not piggyback only on the tail-explanation branch.
    stats_no_tail = RepoStats(name="demo", author_count=5, commit_count=50,
                               single_commit_authors=0)
    sentence_no_tail = bio_mod._author_sentence(stats_no_tail)
    assert "counts authors, not credit" in sentence_no_tail
    # Wired into both real page formats. This fixture repo's own real commit
    # history is small enough that one synthetic author made every commit
    # (a 100% share) — overridden here to keep this test on the "no single
    # author dominates" branch (A25's own dominant-author branch is covered
    # separately, below).
    bio = build_biography(graph, COMMUNITIES, repo, llm=False, verbose=False)
    bio.stats.author_count = 199
    bio.stats.single_commit_authors = 133
    bio.stats.top_author = ""
    bio.stats.top_author_commits = 0
    for text in (to_html(bio), to_markdown(bio)):
        assert "counts authors, not credit" in text


def test_author_sentence_names_the_top_author_past_a_real_majority():
    """A25 (26-08-22 regen2 audit): a 60 KB biography of a project one person
    wrote well over half of, that still says "none is singled out here",
    reads as evasive rather than careful (the audit's own example: FastAPI,
    Sebastian Ramirez, never named). Past a real majority share of the
    commit log — a measured fact about this log, not an inference about who
    started the project or deserves credit for it — the policy sentence is
    replaced by one that names them and states the share.
    """
    stats = RepoStats(
        name="demo", author_count=50, commit_count=1000,
        single_commit_authors=10, top_author="Ada Lovelace", top_author_commits=650,
    )
    sentence = bio_mod._author_sentence(stats)
    assert "Ada Lovelace" in sentence
    assert "65%" in sentence
    assert "counts authors, not credit" not in sentence
    # Exactly 50% (not a majority) must still keep the no-attribution policy.
    stats_tied = RepoStats(
        name="demo", author_count=10, commit_count=100,
        single_commit_authors=0, top_author="Ada Lovelace", top_author_commits=50,
    )
    tied_sentence = bio_mod._author_sentence(stats_tied)
    assert "Ada Lovelace" not in tied_sentence
    assert "counts authors, not credit" in tied_sentence
    # Wired into both real page formats.
    bio = Biography(stats=stats)
    for text in (to_html(bio), to_markdown(bio)):
        assert "Ada Lovelace" in text
        assert "65%" in text


# --------------------------------------------------------------------------
# F2: publish-readiness smoke test over a full, real rendered biography
# --------------------------------------------------------------------------
#
# docs/plan/26-08-13-audit-publish-readiness.md's F2 enhancement: a
# coordinator caught two real bugs (a dead `graph.html` href and a
# mid-clause truncation artifact) specifically by running
# `sprawl biography . --render-only` end to end and reading the output —
# every other test in this file targets one function or one hand-built
# `Biography` in isolation, and unit tests at that scope missed both live
# bugs. The tests below build one deliberately-shaped repo + graph, run the
# real `build_biography` -> `to_html`/`to_markdown` pipeline exactly once
# per test, and assert every one of those bugs — plus three more from the
# same audit day — stays fixed in the *rendered page text*, not just in the
# function that used to cause it.

#: Whole words only, chosen to share no letters with anything this module's
#: own regexes act on (no "revert"/"abandon"/markdown metacharacters/etc.),
#: so a scar description built only out of these can be truncated and
#: checked word-by-word without accidentally tripping an unrelated rule.
_LONG_VOCAB = (
    "resilience", "throughput", "concurrency", "idempotent", "telemetry",
    "observability", "backpressure", "reconciliation", "cardinality", "provenance",
)


def _long_prose(min_chars: int) -> str:
    """Deterministic prose >= *min_chars*, made only of whole words from
    :data:`_LONG_VOCAB`, so a truncation cut partway through it can be
    checked for a mid-word artifact without re-implementing ``_clean``."""
    words: list[str] = []
    total = 0
    i = 0
    while total < min_chars:
        word = _LONG_VOCAB[i % len(_LONG_VOCAB)]
        words.append(word)
        total += len(word) + 1
        i += 1
    return " ".join(words) + "."


@pytest.fixture
def smoke_repo(tmp_path: Path) -> Path:
    """A dedicated repo fixture for the F2 smoke test.

    Deliberately its own fixture rather than a reuse of ``repo`` above: F2's
    checks are length- and word-boundary-sensitive (the truncation check
    needs an exactly-known text length) in a way that must stay stable
    regardless of what unrelated tests do to ``repo``'s shape, so this is a
    self-contained ground truth instead. Same overall shape as ``repo``
    (a graveyard deletion, a revert, an era-splitting lull) plus one
    addition: the very first commit's subject carries backtick-fenced
    inline code, gitmoji-commit style, for the commit-subject-backtick
    check.
    """
    root = tmp_path / "smokedemo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")

    def commit(message: str, day: int, files: dict[str, str], author: str = "Ada") -> None:
        for name, body in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        stamp = (datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(days=day)).isoformat()
        _git(root, "add", "-A", date=stamp, author=author)
        _git(root, "commit", "-q", "-m", message, date=stamp, author=author)

    commit("feat: initial `engine` module", 0, {
        "engine.py": "# engine\nvalue = 0\n",
        "README.md": "# demo\n",
        "util.py": "# util\n",
    })
    for day in range(1, 7):
        commit(f"fix: engine bug {day}", day * 3, {"engine.py": f"# engine\nvalue = {day}\n"})
    commit("chore: scratch file", 21, {"scratch.py": "# temporary\n"})
    commit("fix: scratch again", 24, {"scratch.py": "# temporary v2\n"}, author="Grace")
    commit("feat: rewrite util", 110, {"util.py": "# util v2\n"}, author="Grace")
    for day in range(1, 7):
        commit(f"fix: util regression {day}", 110 + day * 2,
               {"util.py": f"# util v2.{day}\n"}, author="Grace")
    (root / "scratch.py").unlink()
    _git(root, "add", "-A", date="2024-06-01T00:00:00+00:00")
    _git(root, "commit", "-q", "-m", "chore: drop the scratch file",
         date="2024-06-01T00:00:00+00:00")
    commit('Revert "feat: rewrite util"', 160, {"util.py": "# util v2.6 restored\n"})
    return root


@pytest.fixture
def smoke_graph() -> nx.Graph:
    """A graph shaped to exercise all five F2 checks at once through the
    real ``build_biography`` pipeline (not five separate hand-built
    ``Biography`` objects).

    - ``engine.py``'s one scar is deliberately longer than ``MAX_TEXT_CHARS``
      so its rendered description must be truncated, and is built entirely
      out of known whole words so the truncation's word boundary can be
      checked without re-implementing ``_clean``.
    - ``util.py``'s one scar reads as an abandoned approach ("...was tried
      and reverted...") while ``util.py`` itself stays tracked — the "living
      file wrongly headstoned" shape (A2/A7).
    - Nine ``fillerN.py`` nodes exist for one reason only: ``rank_scarred``
      selects the top ``MAX_SCARRED_NODES`` (10) by a rank score, and if
      ``util.py``'s single scar were *also* selected into "the most scarred"
      it would legitimately win A12's cross-section citation dedupe (the
      same ``(file, commit)`` pair would already be cited there first) and
      the graveyard entry's citation would be correctly dropped — a
      different, correct behaviour this test must not confuse with the bug
      it is actually guarding. The fillers outrank ``util.py`` on
      ``rank_scarred``'s own score (measured directly against this
      module's ``_story_interest``/rank formula while building this
      fixture, not guessed) so ``util.py`` is excluded from "most scarred"
      while remaining visible to the graveyard scan (which reads every
      node, not just the selected top 10) — letting the graveyard check
      exercise a citation that is genuinely still live on the page.
    """
    G = nx.Graph()
    G.add_node("engine", label="engine.py", source_file="engine.py",
               source_location="L1", community=0)
    G.add_node("engine_run", label="run()", source_file="engine.py",
               source_location="L4", community=0)
    G.add_node("util", label="util.py", source_file="util.py",
               source_location="L1", community=1)
    G.add_node("readme", label="README.md", source_file="README.md",
               source_location="L1", community=1)
    G.add_edge("engine", "engine_run")
    G.add_edge("engine", "util")
    G.add_edge("util", "readme")

    long_desc = (
        "A regression silently corrupted production output on every request "
        "until it was caught. " + _long_prose(1400)
    )
    G.nodes["engine"].update(
        summary="Runs the engine loop.",
        why="Exists because the original inline loop could not be tested.",
        churn_score=0.91,
        scar_count=3,
        gotchas=["value is read before the config loads, so a default of 1 is load-bearing."],
        scars=[{
            "desc": long_desc,
            "commit": "a" * 40,
            "pr": 1357,
            "date": "2024-01-04T00:00:00+00:00",
            "confidence": "EXTRACTED",
        }],
    )
    G.nodes["util"].update(
        summary="Shared helpers.",
        churn_score=0.55,
        scar_count=1,
        scars=[{
            "desc": "Forcing the parser to be strict was tried and reverted "
                    "because it broke every legacy caller.",
            "commit": "c" * 40,
            "date": "2024-04-20T00:00:00+00:00",
            "confidence": "EXTRACTED",
        }],
    )
    for i in range(9):
        node_id = f"filler{i}"
        G.add_node(node_id, label=f"filler{i}.py", source_file=f"filler{i}.py",
                   source_location="L1", community=2)
        G.nodes[node_id].update(
            churn_score=0.4,
            scar_count=2,
            scars=[{
                "desc": "A regression silently corrupted production data on "
                        f"every write until it was caught by a customer report "
                        f"(case {i}).",
                "commit": f"{i}f" * 20,
                "confidence": "EXTRACTED",
                "date": "2024-02-01T00:00:00+00:00",
            }],
        )
    return G


SMOKE_COMMUNITIES = {
    0: ["engine", "engine_run"],
    1: ["util", "readme"],
    2: [f"filler{i}" for i in range(9)],
}


def _smoke_bio(smoke_graph: nx.Graph, smoke_repo: Path) -> Biography:
    return build_biography(smoke_graph, SMOKE_COMMUNITIES, smoke_repo, llm=False, verbose=False)


def test_publish_readiness_smoke_renders_a_complete_page(smoke_repo: Path, smoke_graph):
    """F2, baseline: the full pipeline runs end to end and produces a page
    that actually contains every section — the check a coordinator's manual
    `--render-only` read-through was standing in for."""
    bio = _smoke_bio(smoke_graph, smoke_repo)
    html = to_html(bio)
    md = to_markdown(bio)
    for text in (html, md):
        assert "engine.py" in text
        assert "util.py" in text
    assert "The most scarred code in the repo" in html
    assert "## 2. The most scarred code in the repo" in md
    assert bio.scarred and bio.graveyard and bio.oldest


def test_publish_readiness_smoke_no_dead_relative_hrefs(smoke_repo: Path, smoke_graph):
    """F2, check 1: no relative href to a path `sprawl biography` never
    writes (the `href="graph.html"` bug, A5) anywhere on the real rendered
    page — every link is either an in-page `#anchor` or a full external URL,
    in both formats."""
    bio = _smoke_bio(smoke_graph, smoke_repo)
    html = to_html(bio)
    md = to_markdown(bio)
    hrefs = re.findall(r'href="([^"]*)"', html)
    assert hrefs, "the fixture page must contain real links to check"
    for href in hrefs:
        assert href.startswith("#") or href.startswith("http"), href
    for target in re.findall(r"\]\(([^)]*)\)", md):
        assert target.startswith("http"), target


def test_publish_readiness_smoke_truncation_lands_on_a_word_boundary(
    smoke_repo: Path, smoke_graph
):
    """F2, check 2: a scar description long enough to force truncation (A6)
    must be cut at a word boundary in the actual rendered HTML, not
    mid-word. The fixture text is built entirely from known whole words
    (`_LONG_VOCAB`) so this is checked without re-implementing `_clean`."""
    bio = _smoke_bio(smoke_graph, smoke_repo)
    html = to_html(bio)
    match = re.search(r"resilience[\s\S]*?…", html)
    assert match, "the long scar description must appear, truncated, in the HTML"
    snippet = match.group(0)
    assert len(snippet) < len(_long_prose(1400)), "it must actually have been cut"
    words = snippet[:-1].split()
    assert words, "there must be visible words before the ellipsis"
    for word in words:
        assert word.rstrip(".,;:") in _LONG_VOCAB, (
            f"{word!r} is not a whole known word — truncation landed mid-word"
        )


def test_publish_readiness_smoke_no_living_file_wrongly_headstoned(
    smoke_repo: Path, smoke_graph
):
    """F2, check 3: `util.py`'s scar reads as an abandoned approach while the
    file itself stays tracked. The graveyard's "abandoned" entry for it must
    not claim the file is gone, in either format (A2/A7)."""
    bio = _smoke_bio(smoke_graph, smoke_repo)
    abandoned = [e for e in bio.graveyard if e.kind == "abandoned" and e.title == "util.py"]
    assert abandoned, "util.py's tried-and-reverted scar must reach the graveyard"
    assert abandoned[0].still_present is True
    html = to_html(bio)
    md = to_markdown(bio)
    assert "did not survive, not the file itself" in html
    assert "did not survive, not the file itself" in md


def test_publish_readiness_smoke_headline_scar_figure_matches_the_chart_everywhere(
    smoke_repo: Path, smoke_graph
):
    """F2, check 4: `stats.total_scars` (the headline "scar commits" figure,
    wherever it is displayed) must equal the activity chart's own
    distinct-commit sum on every surface that prints it, on the same real
    page (A4)."""
    bio = _smoke_bio(smoke_graph, smoke_repo)
    true_count = sum(bio.activity.scars)
    assert true_count > 0, "the fixture repo must contain real fix/revert commits"
    assert bio.stats.total_scars == true_count
    html = to_html(bio)
    md = to_markdown(bio)
    formatted = f"{true_count:,}"
    assert f'<b>{formatted}</b><span><abbr title="commits whose message reads' in html
    assert f"<dt>Scar commits</dt><dd>{formatted}</dd>" in html
    assert f"there are {formatted} commits whose message reads like a fix" in html
    assert f"{formatted} scar commits" in md


def test_publish_readiness_smoke_commit_subject_backtick_becomes_code(
    smoke_repo: Path, smoke_graph
):
    """F2, check 5: the fixture's first commit subject
    ("feat: initial `engine` module") carries gitmoji-style backtick-fenced
    inline code. It must render as a real `<code>`/code span, never a
    literal backtick and never a backslash-escaped one (A13)."""
    bio = _smoke_bio(smoke_graph, smoke_repo)
    html = to_html(bio)
    md = to_markdown(bio)
    assert "`engine`" not in html, "a literal backtick pair must not reach HTML"
    assert "<code>engine</code>" in html
    assert "\\`engine\\`" not in md, "a backslash-escaped backtick pair is also wrong"
    assert "`engine`" in md


# --------------------------------------------------------------------------
# A4: the one-time "recurring themes" synthesis paragraph
# (docs/plan/26-09-07-audit-launch.md)
# --------------------------------------------------------------------------


def test_recurring_themes_empty_with_fewer_than_two_scarred_files():
    """A single scarred file cannot show a *recurring* pattern by definition."""
    bio = Biography(
        stats=RepoStats(name="x"),
        scarred=[
            ScarredNode(
                node_id="n", label="a.py", source_file="a.py",
                scar_count=3, churn_score=0.5,
                stories=[ScarStory(
                    desc="crashed on an empty list from the queue",
                    citation=Citation(sha="a" * 40),
                )],
            )
        ],
    )
    assert bio_mod._recurring_themes(bio) == ""


def test_recurring_themes_empty_when_no_scars_share_a_keyword_pattern():
    """Citation discipline: no shared keyword pattern across the scarred
    files' own descriptions means no theme is invented."""
    scarred = [
        ScarredNode(
            node_id="n1", label="a.py", source_file="a.py",
            scar_count=3, churn_score=0.5,
            stories=[ScarStory(
                desc="fixed a typo in a log message", citation=Citation(sha="a" * 40),
            )],
        ),
        ScarredNode(
            node_id="n2", label="b.py", source_file="b.py",
            scar_count=2, churn_score=0.4,
            stories=[ScarStory(
                desc="renamed a variable for clarity", citation=Citation(sha="b" * 40),
            )],
        ),
    ]
    bio = Biography(stats=RepoStats(name="x"), scarred=scarred)
    assert bio_mod._recurring_themes(bio) == ""


def test_recurring_themes_names_a_pattern_backed_by_real_scars():
    """Two files whose own scar descriptions both name a boundary-condition
    bug recur; a third, unrelated file must not be swept in."""
    scarred = [
        ScarredNode(
            node_id="n1", label="a.py", source_file="a.py",
            scar_count=3, churn_score=0.5,
            stories=[ScarStory(
                desc="crashed on an empty list from the queue",
                citation=Citation(sha="a" * 40),
            )],
        ),
        ScarredNode(
            node_id="n2", label="b.py", source_file="b.py",
            scar_count=2, churn_score=0.4,
            stories=[ScarStory(
                desc="an off-by-one error dropped the last row",
                citation=Citation(sha="b" * 40),
            )],
        ),
        ScarredNode(
            node_id="n3", label="c.py", source_file="c.py",
            scar_count=1, churn_score=0.2,
            stories=[ScarStory(
                desc="a completely unrelated typo fix", citation=Citation(sha="c" * 40),
            )],
        ),
    ]
    bio = Biography(stats=RepoStats(name="x"), scarred=scarred)
    theme = bio_mod._recurring_themes(bio)
    assert theme, "two files sharing a real keyword pattern must synthesize a theme"
    assert "a.py" in theme and "b.py" in theme
    assert "c.py" not in theme, "a file whose own scar text never matched must not be cited"
    assert "boundary condition" in theme


def test_recurring_themes_rendered_inside_the_scarred_section_both_formats():
    scarred = [
        ScarredNode(
            node_id="n1", label="a.py", source_file="a.py",
            scar_count=3, churn_score=0.5,
            stories=[ScarStory(
                desc="crashed on an empty list from the queue",
                citation=Citation(sha="a" * 40),
            )],
        ),
        ScarredNode(
            node_id="n2", label="b.py", source_file="b.py",
            scar_count=2, churn_score=0.4,
            stories=[ScarStory(
                desc="an off-by-one error dropped the last row",
                citation=Citation(sha="b" * 40),
            )],
        ),
    ]
    bio = Biography(stats=RepoStats(name="x", node_count=5, edge_count=5), scarred=scarred)
    bio.recurring_themes = bio_mod._recurring_themes(bio)
    assert bio.recurring_themes
    html = to_html(bio)
    md = to_markdown(bio)
    assert bio.recurring_themes in html
    assert 'class="synth"' in html
    assert bio.recurring_themes in md


def test_build_biography_wires_up_recurring_themes_end_to_end(tmp_path: Path):
    """The wiring in build_biography, not just the helper in isolation."""
    root = tmp_path / "demo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "a.py").write_text("value = 0\n", encoding="utf-8")
    (root / "b.py").write_text("other = 0\n", encoding="utf-8")
    _git(root, "add", "-A", date="2024-01-01T00:00:00+00:00")
    _git(root, "commit", "-q", "-m", "feat: initial", date="2024-01-01T00:00:00+00:00")
    sha = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()

    G = nx.Graph()
    G.add_node(
        "a", label="a.py", source_file="a.py", source_location="L1", community=0,
        churn_score=0.9, scar_count=1,
        scars=[{
            "desc": "crashed on an empty list from the queue",
            "commit": sha, "date": "2024-01-01T00:00:00+00:00",
        }],
    )
    G.add_node(
        "b", label="b.py", source_file="b.py", source_location="L1", community=0,
        churn_score=0.8, scar_count=1,
        scars=[{
            "desc": "an off-by-one error dropped the last row",
            "commit": sha, "date": "2024-01-01T00:00:00+00:00",
        }],
    )
    bio = build_biography(G, {0: ["a", "b"]}, root, llm=False, verbose=False)
    assert bio.recurring_themes
    assert "a.py" in bio.recurring_themes and "b.py" in bio.recurring_themes


# --------------------------------------------------------------------------
# A10: repeated "See <section> above" cross-references collapse to one per
# section (docs/plan/26-09-07-audit-launch.md)
# --------------------------------------------------------------------------


def test_repeated_cross_reference_to_the_same_section_appears_once():
    """Three different files each duplicating their own oldest-section blurb
    in the scarred section all point at the same target section — the audit
    found ~6 mechanical repeats of this exact shape per biography. Only the
    first should state "See <section> above" in full."""
    oldest = [
        OldestEntry(
            source_file=f"f{i}.py", label=f"f{i}.py", first_sha="a" * 40,
            first_date="2024-01-01T00:00:00+00:00", first_subject="feat: x",
            age_days=500.0, commits_since=1,
            why=f"f{i}.py exists for its own reason {i}.",
        )
        for i in range(3)
    ]
    scarred = [
        ScarredNode(
            node_id=f"n{i}", label=f"f{i}.py", source_file=f"f{i}.py",
            scar_count=1, churn_score=0.1,
            why=f"f{i}.py exists for its own reason {i}.",
        )
        for i in range(3)
    ]
    bio = Biography(stats=RepoStats(name="x"), oldest=oldest, scarred=scarred)
    bio_mod._dedupe_cross_section_narrative(bio)
    whys = [n.why for n in bio.scarred]
    full_pointer = "See the oldest surviving code section above"
    assert whys[0].startswith(full_pointer)
    assert sum(w.startswith(full_pointer) for w in whys) == 1, (
        "the mechanical repeat must collapse to one full pointer per section"
    )
    for later in whys[1:]:
        assert later.startswith(bio_mod._XREF_REPEAT_PREFIX)
        assert full_pointer not in later
        # The useful part — the excerpt — must survive the shortening.
        assert "exists for its own reason" in later


def test_cross_reference_to_a_different_section_still_states_it_in_full():
    """Two different files whose duplicates point at two different target
    sections — "a.py" back at oldest, "b.py" back at the most-scarred
    section — are not the same mechanical repeat; both keep their own full
    pointer, since collapsing is scoped per target section, not global."""
    oldest = [
        OldestEntry(
            source_file="a.py", label="a.py", first_sha="a" * 40,
            first_date="2024-01-01T00:00:00+00:00", first_subject="feat: a",
            age_days=500.0, commits_since=1, why="a.py's own reason.",
        )
    ]
    scarred = [
        ScarredNode(
            node_id="n1", label="a.py", source_file="a.py",
            scar_count=1, churn_score=0.1, why="a.py's own reason.",
        ),
        ScarredNode(
            node_id="n2", label="b.py", source_file="b.py",
            scar_count=1, churn_score=0.1, why="b.py's own reason.",
        ),
    ]
    load_bearing = LoadBearing(
        node_id="n2", label="b.py", source_file="b.py",
        score=1.0, churn_score=0.1, centrality=0.5, degree=5,
        why="b.py's own reason.",
    )
    bio = Biography(
        stats=RepoStats(name="x"), oldest=oldest, scarred=scarred, load_bearing=load_bearing,
    )
    bio_mod._dedupe_cross_section_narrative(bio)
    assert bio.scarred[0].why.startswith("See the oldest surviving code section above")
    assert bio.scarred[1].why == "b.py's own reason.", "b.py's first real showing is untouched"
    assert bio.load_bearing.why.startswith("See the most scarred code section above")
