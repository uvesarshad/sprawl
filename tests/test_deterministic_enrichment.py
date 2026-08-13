"""Deterministic (no-LLM) node enrichment — PRD M2.2 pre-pass, task T2.5.

Split out from `tests/test_excavate.py` (81 cases for the T2.2 harvester) rather
than appended to it: that file tests `node -> git log`, this one tests
`HistoryBundle -> node attributes`, and the two have almost no shared fixtures.

Like its sibling, most of this runs against **this repository's own real
history and real source files**, because the thing under test is a classifier
and a scoring function whose only meaningful failure mode is "plausible on a
fixture, wrong on real commits". Where exact control is required (decay maths,
adversarial inputs, graph serialization) the tests build their own data.
"""
from __future__ import annotations

import json
import math
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import networkx as nx
import pytest

from sprawl import excavate as ex
from sprawl.excavate import (
    CHURN_HALF_LIFE_DAYS,
    CHURN_SATURATION,
    MAX_SUMMARY_CHARS,
    CommitInfo,
    HistoryBundle,
    churn_decay,
    churn_score,
    enrich_graph,
    enrich_node,
    harvest,
    is_scar_commit,
    raw_churn,
    sanitize_enrichment_fields,
    scar_count,
    summarize_source,
)
from sprawl.validate import validate_extraction

REPO_ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 8, 4, 12, 0, 0, tzinfo=timezone.utc)

_HAS_GIT_HISTORY = (REPO_ROOT / ".git").exists() and (
    subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], capture_output=True
    ).returncode
    == 0
)
requires_repo = pytest.mark.skipif(
    not _HAS_GIT_HISTORY, reason="needs this checkout's own git history"
)


def file_node(source_file: str, **overrides) -> dict:
    node = {
        "id": source_file.replace("/", "_").replace(".", "_"),
        "label": source_file.rsplit("/", 1)[-1],
        "file_type": "code",
        "source_file": source_file,
        "source_location": "L1",
    }
    node.update(overrides)
    return node


def bundle_at(*ages_in_days: float, messages: list[str] | None = None) -> HistoryBundle:
    """A synthetic bundle whose commits sit exactly N days before :data:`NOW`."""
    commits = []
    for i, age in enumerate(ages_in_days):
        stamped = NOW - timedelta(days=age)
        commits.append(
            CommitInfo(
                sha=f"{i:040x}",
                message=(messages[i] if messages else f"commit {i}"),
                author="A <a@example.com>",
                date=stamped.isoformat(),
                diff_excerpt="",
            )
        )
    return HistoryBundle(node_id="n", source_file="f.py", commits=commits)


def repo_subjects() -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "log", "--format=%s"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return [line for line in out.stdout.splitlines() if line.strip()]


# ═══════════════════════════════════════════════════════════════════════════
# churn_score
# ═══════════════════════════════════════════════════════════════════════════


def test_churn_decay_halves_at_exactly_the_half_life():
    assert churn_decay(0) == 1.0
    assert churn_decay(CHURN_HALF_LIFE_DAYS) == pytest.approx(0.5)
    assert churn_decay(2 * CHURN_HALF_LIFE_DAYS) == pytest.approx(0.25)


def test_a_three_year_old_commit_counts_for_almost_nothing_next_to_last_weeks():
    """The PRD's explicit requirement, as a number rather than a vibe."""
    last_week = churn_decay(7)
    three_years = churn_decay(365 * 3)
    assert last_week > 0.9
    assert three_years < 0.001
    assert last_week / three_years > 1000


def test_churn_score_is_zero_for_an_empty_or_errored_bundle():
    assert churn_score(HistoryBundle(node_id="n", source_file="f")) == 0.0
    assert churn_score(HistoryBundle(node_id="n", source_file="f", error="boom")) == 0.0


def test_churn_score_stays_inside_zero_to_one_even_for_a_huge_history():
    huge = bundle_at(*[0.0] * 5000)
    score = churn_score(huge, now=NOW)
    assert 0.0 <= score < 1.0
    assert score > 0.99


def test_churn_score_rises_with_commit_count_at_a_fixed_age():
    scores = [churn_score(bundle_at(*[10.0] * n), now=NOW) for n in (1, 2, 5, 20)]
    assert scores == sorted(scores)
    assert len(set(scores)) == 4


def test_churn_score_falls_as_the_same_commits_age():
    fresh = churn_score(bundle_at(*[1.0] * 5), now=NOW)
    stale = churn_score(bundle_at(*[400.0] * 5), now=NOW)
    assert fresh > stale * 10


def test_many_recent_commits_beat_few_old_ones_which_is_the_whole_point():
    many_recent = churn_score(bundle_at(1, 3, 5, 8, 12, 20), now=NOW)
    few_old = churn_score(bundle_at(700, 900), now=NOW)
    assert many_recent > 0.3
    assert few_old < 0.01


def test_raw_churn_of_ten_fresh_commits_lands_on_the_documented_half_point():
    """CHURN_SATURATION's contract: ~10 commits' worth of fresh work == 0.5."""
    raw = raw_churn(bundle_at(*[0.0] * int(CHURN_SATURATION)), now=NOW)
    assert raw == pytest.approx(CHURN_SATURATION)
    assert churn_score(bundle_at(*[0.0] * int(CHURN_SATURATION)), now=NOW) == pytest.approx(0.5)


def test_timezone_offsets_are_honoured_not_dropped():
    """The same instant written in three offsets must score identically.

    A naive parse (or a `str[:10]` date-only read) would make these differ by
    up to a day, which is a real error at a 90-day half-life.
    """
    instant = NOW - timedelta(days=30)
    variants = [
        instant.isoformat(),  # +00:00
        instant.astimezone(timezone(timedelta(hours=5, minutes=30))).isoformat(),
        instant.astimezone(timezone(timedelta(hours=-8))).isoformat(),
        instant.strftime("%Y-%m-%dT%H:%M:%SZ"),
        instant.strftime("%Y-%m-%d %H:%M:%S +0000"),  # git's %ai shape
    ]
    scores = {
        churn_score(
            HistoryBundle(
                node_id="n",
                source_file="f",
                commits=[CommitInfo(sha="a" * 40, message="m", author="a", date=d, diff_excerpt="")],
            ),
            now=NOW,
        )
        for d in variants
    }
    assert len(scores) == 1
    assert scores.pop() == pytest.approx(churn_decay(30) / (churn_decay(30) + CHURN_SATURATION))


def test_a_naive_date_is_read_as_utc_not_as_local_time():
    """Otherwise the score would depend on the laptop it was computed on."""
    stamped = (NOW - timedelta(days=45)).strftime("%Y-%m-%dT%H:%M:%S")
    naive = churn_score(
        HistoryBundle(
            node_id="n",
            source_file="f",
            commits=[CommitInfo(sha="a" * 40, message="m", author="a", date=stamped, diff_excerpt="")],
        ),
        now=NOW,
    )
    assert naive == pytest.approx(churn_decay(45) / (churn_decay(45) + CHURN_SATURATION))


def test_future_dated_commits_are_clamped_to_full_weight_not_amplified():
    """Clock skew and rewritten history produce these; a `2 ** -negative` would
    hand a single commit unbounded weight."""
    skewed = bundle_at(-3650)
    assert raw_churn(skewed, now=NOW) == pytest.approx(1.0)


def test_unparseable_dates_are_skipped_rather_than_raising():
    b = HistoryBundle(
        node_id="n",
        source_file="f",
        commits=[
            CommitInfo(sha="a" * 40, message="m", author="a", date="not a date", diff_excerpt=""),
            CommitInfo(sha="b" * 40, message="m", author="a", date="", diff_excerpt=""),
            CommitInfo(sha="c" * 40, message="m", author="a", date=NOW.isoformat(), diff_excerpt=""),
        ],
    )
    assert raw_churn(b, now=NOW) == pytest.approx(1.0)


def test_churn_score_is_deterministic_for_a_fixed_now():
    b = bundle_at(1, 40, 200)
    assert churn_score(b, now=NOW) == churn_score(b, now=NOW)


@requires_repo
def test_a_heavily_worked_real_file_out_churns_a_write_once_one():
    """`sprawl/exporters/webgl_html.py` was built across T1.5-T1.11 in one
    burst; `worked/example/raw/parser.py` is a single ancient sample file."""
    hot = harvest(file_node("sprawl/exporters/webgl_html.py"), REPO_ROOT)
    cold = harvest(file_node("worked/example/raw/parser.py"), REPO_ROOT)
    assert hot.commits and cold.commits, "fixture assumption broken"
    assert len(hot.commits) > len(cold.commits)
    assert churn_score(hot) > churn_score(cold) * 5


@requires_repo
def test_real_repo_churn_scores_spread_across_the_range():
    """A score that pinned every real file near 0 (or near 1) would be useless
    to the heat overlay however elegant its maths."""
    paths = [
        "sprawl/build.py",
        "sprawl/extract.py",
        "sprawl/exporters/webgl_html.py",
        "sprawl/paths.py",
        "worked/example/raw/parser.py",
    ]
    scores = [churn_score(harvest(file_node(p), REPO_ROOT)) for p in paths]
    assert all(0.0 <= s <= 1.0 for s in scores)
    assert max(scores) - min(scores) > 0.5


# ═══════════════════════════════════════════════════════════════════════════
# scar_count / is_scar_commit
# ═══════════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    "subject",
    [
        "fix: catch OSError when Cargo.toml is missing during --cargo introspection",
        "fix(build): never prune a re-extracted source in build_merge (#1796)",
        "fix(extract)!: breaking change to the id scheme",
        "Fix Windows Unicode crash and add skill version staleness check (#47, #46)",
        "hotfix: restore the release pipeline",
        "bugfix(cli): argument parsing",
        "revert: remove importorskip now that uv.lock includes tree-sitter-hcl",
        'Revert "feat(viz): semantic zoom - community tiles, files, symbols"',
        "fix bugs #211, #216, #217, #222 and bump to 0.4.2",
        "Fix 6 bugs: ID collisions, path portability, alias resolution",
        "perf: fix O(n^2) -> O(n) LSH neighbor lookup in dedup",
        "harden ollama metadata egress and cpp path handling (F3, F5)",
        "fix stale wiki nodes (#936), gitignore fallback and --exclude flag",
        "test(build): add regression tests for corrupt graph.json (#1537)",
        "workaround for the upstream tree-sitter panic",
        "restore behaviour broken by the last release",
    ],
)
def test_real_corrective_subjects_are_classified_as_scars(subject):
    assert is_scar_commit(subject) is True


@pytest.mark.parametrize(
    "subject",
    [
        "feat(excavate): deterministic git-history harvester (T2.2)",
        "feat(viz): WebGL exporter (Sigma.js v3 + graphology), no node cap",
        "chore(release): 0.9.29",
        "chore: sync uv.lock to 0.8.51",
        "docs: add sprawl planning docs (5W, PRD, doc-gen prompt, build task list)",
        "refactor(extract): migrate verilog and markdown extractors to extractors/",
        "perf(serve): collapse T+1 per-term scoring passes into one traversal",
        "test(export): cover Obsidian/canvas stems for leading-dot labels",
        "bump version to 0.3.1",
        "Add dedicated video and audio corpus section to README",
    ],
)
def test_feature_and_chore_subjects_are_not_scars(subject):
    assert is_scar_commit(subject) is False


@pytest.mark.parametrize(
    "subject",
    [
        "feat(ids): strip the prefix before hashing",
        "refactor: rename the suffix helper",
        "test: rewrite the graph fixture loader",
        "feat(cli): add a --fixture flag",
        "chore: drop the postfix notation from the parser",
        "feat(serve): add a debug endpoint",
        "docs: document the debugger attach flow",
        "feat(export): use a fixed-width column layout",
    ],
)
def test_substring_traps_do_not_fire(subject):
    """`prefix`/`suffix`/`fixture`/`debug`/`debugger` are the classic false
    positives for a naive `"fix" in message` / `"bug" in message` classifier.
    Whole-word matching is what makes them non-issues without an exclusion list.
    """
    assert is_scar_commit(subject) is False


@pytest.mark.parametrize(
    "subject",
    [
        "docs(changelog): note the #1617/#1607/#1615/#1613 fixes",
        "docs: changelog entries for the #1989/#1971/#1975 fixes",
        "chore: open 0.9.17 with 8 batch fixes (#1895 #1897)",
        "release: bump to v0.5.0 - clone, merge-graphs, shrink guard, dedup, bug fixes",
        "readme: revert to pepy.tech total downloads badge",
        "docs(readme): drop the broken star-history chart",
    ],
)
def test_documentation_about_fixes_is_vetoed(subject):
    """Real subjects from this repo. A changelog entry describing eight fixes is
    not eight scars on CHANGELOG.md."""
    assert is_scar_commit(subject) is False


def test_a_fix_scope_survives_a_veto_looking_type():
    """`fix(build):` and `fix(docs):` are fixes — the veto keys on the *type*,
    never on the scope. This repo uses `fix(build):` heavily for build.py."""
    assert is_scar_commit("fix(build): inherit the on-disk directed flag (#2342)") is True
    assert is_scar_commit("fix(docs): correct the install snippet") is True


def test_git_revert_body_marker_catches_a_hand_edited_revert_subject():
    message = "back out the tiered merge\n\nThis reverts commit 9f8e7d6c5b4a39281706f5e4d3c2b1a098765432.\n"
    assert is_scar_commit(message) is True


def test_only_the_subject_line_is_classified_not_the_body():
    """Deliberate: this repo's feature-commit bodies narrate the bugs they hit,
    so body matching would mark most of the graph as scarred."""
    message = (
        "feat(viz): semantic zoom\n\n"
        "Found a bug while building this: the edge budget was broken at level 0 "
        "and the fix was to widen the condition. Reverted an earlier attempt.\n"
    )
    assert is_scar_commit(message) is False


def test_empty_and_non_string_messages_are_not_scars():
    for value in ("", None, 0, [], {}):
        assert is_scar_commit(value) is False


def test_scar_count_counts_exactly_the_matching_commits():
    b = bundle_at(
        1,
        2,
        3,
        4,
        messages=[
            "fix(a): one",
            "feat(a): two",
            'Revert "feat(a): two"',
            "chore: three",
        ],
    )
    assert scar_count(b) == 2


def test_scar_count_is_zero_for_an_empty_bundle():
    assert scar_count(HistoryBundle(node_id="n", source_file="f")) == 0


@requires_repo
def test_classifier_calibration_against_this_repos_whole_history():
    """A drift trip-wire on the real corpus. The band is wide enough that a
    genuine tuning change passes and a broken regex (matching everything or
    nothing) fails loudly."""
    subjects = repo_subjects()
    assert len(subjects) > 1000, "fixture assumption broken: shallow history"
    hits = sum(1 for s in subjects if is_scar_commit(s))
    ratio = hits / len(subjects)
    assert 0.35 < ratio < 0.60, f"classified {hits}/{len(subjects)} = {ratio:.1%}"


@requires_repo
def test_classifier_beats_a_prefix_only_rule_on_this_repos_older_history():
    """Half this history predates conventional commits ("Fix 6 bugs: ...",
    "fix #862 #861 #857: ..."). A `^fix:`-only classifier misses all of it, so
    the keyword rule must add a substantial number of genuine hits."""
    subjects = repo_subjects()
    prefix_only = sum(1 for s in subjects if s.lower().startswith(("fix:", "fix(", "revert")))
    full = sum(1 for s in subjects if is_scar_commit(s))
    assert full - prefix_only > 100


@requires_repo
def test_scar_count_on_a_real_file_matches_a_hand_count_of_its_messages():
    bundle = harvest(file_node("sprawl/build.py"), REPO_ROOT)
    assert bundle.commits, "fixture assumption broken"
    expected = sum(1 for c in bundle.commits if is_scar_commit(c.message))
    assert scar_count(bundle) == expected
    assert 0 < scar_count(bundle) < len(bundle.commits)


@requires_repo
def test_a_fix_heavy_real_file_out_scars_a_freshly_written_one():
    scarred = harvest(file_node("sprawl/detect.py"), REPO_ROOT)
    clean = harvest(file_node("sprawl/exporters/webgl_html.py"), REPO_ROOT)
    assert scar_count(scarred) > scar_count(clean)


# ═══════════════════════════════════════════════════════════════════════════
# summarize_source
# ═══════════════════════════════════════════════════════════════════════════


@requires_repo
def test_python_module_docstring_is_extracted_from_a_real_file():
    summary = summarize_source("sprawl/paths.py", REPO_ROOT)
    assert summary
    assert "single source of truth" in summary.lower()
    assert "\n" not in summary


@requires_repo
def test_only_the_first_paragraph_of_a_long_docstring_is_used():
    """excavate.py's own docstring is many paragraphs; a summary is one."""
    summary = summarize_source("sprawl/excavate.py", REPO_ROOT)
    assert summary
    assert summary.startswith("excavate")
    assert "Safety discipline" not in summary


@requires_repo
def test_a_real_file_without_a_module_docstring_gets_a_structural_summary():
    summary = summarize_source("sprawl/build.py", REPO_ROOT)
    assert summary
    assert "No module docstring" in summary
    assert "function" in summary


def test_structural_summary_counts_exactly_the_names_it_lists(tmp_path):
    """Regression: an earlier draft counted *all* top-level defs but listed only
    the public ones, so a module with 32 defs and 14 public ones reported
    "32 functions (a, b, c, d, e, f and 8 more)" — 6 + 8 != 32."""
    src = tmp_path / "m.py"
    src.write_text(
        "\n".join(
            [f"def pub{i}(): pass" for i in range(10)]
            + [f"def _priv{i}(): pass" for i in range(20)]
        ),
        encoding="utf-8",
    )
    summary = summarize_source("m.py", tmp_path)
    assert "10 functions" in summary
    assert "and 4 more" in summary  # 10 public - 6 listed


def test_a_module_declaring_dunder_all_is_summarised_by_it(tmp_path):
    src = tmp_path / "m.py"
    src.write_text(
        '__all__ = ["alpha", "beta"]\n\ndef alpha(): pass\ndef beta(): pass\ndef gamma(): pass\n',
        encoding="utf-8",
    )
    summary = summarize_source("m.py", tmp_path)
    assert "exports" in summary
    assert "alpha, beta" in summary
    assert "gamma" not in summary


def test_a_module_with_nothing_in_it_says_so(tmp_path):
    (tmp_path / "m.py").write_text("import os\nX = 1\n", encoding="utf-8")
    assert summarize_source("m.py", tmp_path) == "No module docstring and no top-level definitions."


def test_a_function_docstring_is_never_mistaken_for_the_modules(tmp_path):
    """The reason this uses `ast` and not a regex for the first triple-quote."""
    (tmp_path / "m.py").write_text(
        'import os\n\n\ndef f():\n    """Not the module summary."""\n    return 1\n',
        encoding="utf-8",
    )
    summary = summarize_source("m.py", tmp_path)
    assert "Not the module summary" not in summary
    assert "No module docstring" in summary


def test_a_python_file_that_does_not_parse_falls_back_to_its_header_comment(tmp_path):
    (tmp_path / "m.py").write_text(
        "# Templated build script, not valid Python 3.\nprint 'hello'\n", encoding="utf-8"
    )
    assert summarize_source("m.py", tmp_path) == "Templated build script, not valid Python 3."


@requires_repo
def test_markdown_summary_prefers_real_prose_over_badge_soup():
    """This repo's README opens with 29 lines of logos, shields and a
    language-picker table before any sentence."""
    summary = summarize_source("README.md", REPO_ROOT)
    assert summary
    assert "img src" not in summary
    assert "shields.io" not in summary
    assert "sprawl" in summary.lower()


def test_markdown_heading_and_first_paragraph(tmp_path):
    (tmp_path / "d.md").write_text(
        "# Widget Registry\n\nMaps widget ids to handlers.\nUsed by the dispatcher.\n\nMore later.\n",
        encoding="utf-8",
    )
    summary = summarize_source("d.md", tmp_path)
    assert summary == "Widget Registry. Maps widget ids to handlers. Used by the dispatcher."


def test_js_family_falls_back_to_its_exported_surface(tmp_path):
    (tmp_path / "m.ts").write_text(
        "import x from 'y';\n"
        "export function alpha() {}\n"
        "export const beta = 1;\n"
        "export default class Gamma {}\n"
        "export interface Delta {}\n"
        "function hidden() {}\n",
        encoding="utf-8",
    )
    summary = summarize_source("m.ts", tmp_path)
    assert "exports" in summary
    for name in ("alpha", "beta", "Gamma", "Delta"):
        assert name in summary
    assert "hidden" not in summary


def test_a_js_header_comment_wins_over_the_export_list(tmp_path):
    (tmp_path / "m.ts").write_text(
        "/**\n * Rate limiter for the AI endpoints.\n */\nexport function alpha() {}\n",
        encoding="utf-8",
    )
    assert summarize_source("m.ts", tmp_path) == "Rate limiter for the AI endpoints."


@pytest.mark.parametrize(
    "name,text",
    [
        ("m.go", "// Package widget wires the registry.\npackage widget\n"),
        ("m.sql", "-- Seeds the tenant table.\nSELECT 1;\n"),
        ("m.sh", "#!/bin/sh\n# Deploys the worker fleet.\nexit 0\n"),
        ("m.lisp", ";; Reader macros for the parser.\n(defun f ())\n"),
        ("m.c", "/* Ring buffer used by the audio path. */\nint main(){}\n"),
    ],
)
def test_leading_comment_blocks_in_other_languages(tmp_path, name, text):
    (tmp_path / name).write_text(text, encoding="utf-8")
    summary = summarize_source(name, tmp_path)
    assert summary and summary[0].isupper() and summary.endswith(".")


def test_a_comment_further_down_the_file_is_not_used_as_the_summary(tmp_path):
    (tmp_path / "m.go").write_text(
        "package widget\n\n// This comment describes one function, not the file.\nfunc f() {}\n",
        encoding="utf-8",
    )
    assert summarize_source("m.go", tmp_path) is None


def test_a_file_that_says_nothing_about_itself_gets_no_summary(tmp_path):
    (tmp_path / "data.csv").write_text("a,b,c\n1,2,3\n", encoding="utf-8")
    assert summarize_source("data.csv", tmp_path) is None


def test_summaries_are_capped_and_single_line(tmp_path):
    (tmp_path / "m.py").write_text('"""' + ("word " * 400) + '"""\n', encoding="utf-8")
    summary = summarize_source("m.py", tmp_path)
    assert len(summary) <= MAX_SUMMARY_CHARS
    assert "\n" not in summary
    assert summary.endswith("…")


def test_a_docstring_full_of_control_characters_is_sanitized(tmp_path):
    (tmp_path / "m.py").write_text('"""Alpha\x07 beta."""\n', encoding="utf-8")
    summary = summarize_source("m.py", tmp_path)
    assert summary == "Alpha beta."


def test_a_source_file_with_a_nul_byte_is_refused_not_summarised(tmp_path):
    """CPython rejects NUL in source outright, so `ast` cannot parse it and the
    comment fallback finds nothing — the field is simply absent."""
    (tmp_path / "m.py").write_text('"""Alpha\x00 beta."""\n', encoding="utf-8")
    assert summarize_source("m.py", tmp_path) is None


def test_missing_deleted_and_escaping_paths_yield_no_summary(tmp_path):
    (tmp_path / "real.py").write_text('"""Here."""\n', encoding="utf-8")
    assert summarize_source("gone.py", tmp_path) is None
    assert summarize_source("../../etc/passwd", tmp_path) is None
    assert summarize_source("", tmp_path) is None
    assert summarize_source(None, tmp_path) is None
    assert summarize_source("real.py", tmp_path / "nope") is None


def test_an_enormous_file_is_not_parsed(tmp_path):
    """A minified vendor bundle has no summary worth the read."""
    (tmp_path / "big.js").write_text(
        "// Vendored bundle.\n" + ("x" * (ex.MAX_SUMMARY_SOURCE_BYTES + 10)), encoding="utf-8"
    )
    assert summarize_source("big.js", tmp_path) is None


def test_a_directory_is_not_summarised(tmp_path):
    (tmp_path / "pkg").mkdir()
    assert summarize_source("pkg", tmp_path) is None


# ═══════════════════════════════════════════════════════════════════════════
# sanitize_enrichment_fields  (the graph.json contract)
# ═══════════════════════════════════════════════════════════════════════════


def test_sanitize_is_a_no_op_on_a_node_that_was_never_excavated():
    node = {"id": "n", "label": "n", "source_file": "a.py"}
    before = dict(node)
    sanitize_enrichment_fields(node)
    assert node == before


def test_sanitize_keeps_good_values_and_coerces_types():
    node = {"id": "n", "churn_score": 1, "scar_count": 3.0, "summary": "  Does a thing.\n"}
    sanitize_enrichment_fields(node)
    assert node["churn_score"] == 1.0
    assert node["scar_count"] == 3 and isinstance(node["scar_count"], int)
    assert node["summary"] == "Does a thing."


@pytest.mark.parametrize(
    "field,value",
    [
        ("churn_score", float("nan")),
        ("churn_score", float("inf")),
        ("churn_score", "0.5"),
        ("churn_score", True),
        ("churn_score", None),
        ("scar_count", float("nan")),
        ("scar_count", "3"),
        ("scar_count", True),
        ("scar_count", None),
        ("summary", ""),
        ("summary", "   "),
        ("summary", None),
        ("summary", "\x00\x07"),
    ],
)
def test_sanitize_drops_unusable_values_rather_than_serializing_them(field, value):
    node = {"id": "n", field: value}
    sanitize_enrichment_fields(node)
    assert field not in node
    json.dumps(node, allow_nan=False)  # would raise on a leaked NaN


def test_sanitize_clamps_churn_and_floors_scar_count():
    node = {"id": "n", "churn_score": 7.5, "scar_count": -4}
    sanitize_enrichment_fields(node)
    assert node["churn_score"] == 1.0
    assert node["scar_count"] == 0
    node = {"id": "n", "churn_score": -2.0}
    sanitize_enrichment_fields(node)
    assert node["churn_score"] == 0.0


def test_the_three_fields_are_independent_unlike_x_and_y():
    """A summary with no history is legitimate (an uncommitted file), and so is
    history with no summary (a deleted file)."""
    a = {"id": "n", "summary": "Only a summary."}
    sanitize_enrichment_fields(a)
    assert a == {"id": "n", "summary": "Only a summary."}
    b = {"id": "n", "churn_score": 0.3, "scar_count": 2}
    sanitize_enrichment_fields(b)
    assert b == {"id": "n", "churn_score": 0.3, "scar_count": 2}


def test_sanitize_drops_an_overlong_summary_to_the_label_cap():
    node = {"id": "n", "summary": "x" * 5000}
    sanitize_enrichment_fields(node)
    assert len(node["summary"]) <= MAX_SUMMARY_CHARS


# ═══════════════════════════════════════════════════════════════════════════
# to_json additivity
# ═══════════════════════════════════════════════════════════════════════════


def _small_graph(**node_attrs) -> nx.Graph:
    G = nx.Graph()
    G.add_node("a", label="a.py", file_type="code", source_file="a.py", **node_attrs)
    G.add_node("b", label="b.py", file_type="code", source_file="b.py")
    G.add_edge("a", "b", relation="imports", confidence="EXTRACTED", source_file="a.py")
    return G


def test_an_unexcavated_graph_serializes_with_no_new_keys(tmp_path):
    """The additivity guarantee, asserted on key sets rather than by eyeball."""
    from sprawl.export import to_json

    out = tmp_path / "graph.json"
    assert to_json(_small_graph(), {}, str(out)) is True
    data = json.loads(out.read_text())
    for node in data["nodes"]:
        assert not (set(node) & set(ex.ENRICHMENT_FIELDS))


def test_an_unexcavated_graph_is_byte_identical_to_the_pre_change_output(tmp_path, monkeypatch):
    """Stronger than a key check: with the sanitizer neutralised the bytes must
    not move at all, so nothing about this change can alter an un-enriched
    graph.json."""
    from sprawl import export

    a = tmp_path / "with.json"
    b = tmp_path / "without.json"
    assert export.to_json(_small_graph(), {}, str(a)) is True
    monkeypatch.setattr(export, "_sanitize_enrichment_fields", lambda node: None)
    assert export.to_json(_small_graph(), {}, str(b), force=True) is True
    assert a.read_bytes() == b.read_bytes()


def test_enrichment_attrs_reach_graph_json_when_present(tmp_path):
    from sprawl.export import to_json

    out = tmp_path / "graph.json"
    G = _small_graph(churn_score=0.42, scar_count=7, summary="Does a thing.")
    assert to_json(G, {}, str(out)) is True
    data = json.loads(out.read_text())
    enriched = next(n for n in data["nodes"] if n["id"] == "a")
    assert enriched["churn_score"] == 0.42
    assert enriched["scar_count"] == 7
    assert enriched["summary"] == "Does a thing."
    other = next(n for n in data["nodes"] if n["id"] == "b")
    assert not (set(other) & set(ex.ENRICHMENT_FIELDS))


def test_a_nan_churn_score_never_reaches_graph_json(tmp_path):
    """`json.dump` emits a bare `NaN` by default, which no browser can parse —
    exactly the failure the x/y sanitizer exists to prevent."""
    from sprawl.export import to_json

    out = tmp_path / "graph.json"
    assert to_json(_small_graph(churn_score=float("nan"), scar_count=2), {}, str(out)) is True
    raw = out.read_text()
    assert "NaN" not in raw
    json.loads(raw, parse_constant=lambda c: (_ for _ in ()).throw(AssertionError(c)))


@requires_repo
def test_the_webgl_heat_overlay_lights_up_on_a_deterministically_enriched_graph():
    """T1.10 shipped a renderer hook with no data source; this is the first data
    that turns it on. Heat must be off before enrichment and on after."""
    from sprawl.exporters.webgl_html import _node_heat_values

    G = _small_graph()
    assert _node_heat_values(G) is None
    nx.set_node_attributes(G, {"a": 0.8, "b": 0.1}, "churn_score")
    nx.set_node_attributes(G, {"a": 5, "b": 0}, "scar_count")
    heat = _node_heat_values(G)
    assert heat is not None
    assert heat["a"] > heat["b"]


# ═══════════════════════════════════════════════════════════════════════════
# validate.py
# ═══════════════════════════════════════════════════════════════════════════


def _extraction(**node_attrs) -> dict:
    return {
        "nodes": [
            {"id": "a", "label": "a", "file_type": "code", "source_file": "a.py", **node_attrs}
        ],
        "edges": [],
    }


def test_validate_accepts_a_node_without_any_enrichment():
    assert validate_extraction(_extraction()) == []


def test_validate_accepts_well_formed_enrichment():
    assert validate_extraction(
        _extraction(churn_score=0.5, scar_count=3, summary="A thing.")
    ) == []
    assert validate_extraction(_extraction(churn_score=0.0, scar_count=0)) == []
    assert validate_extraction(_extraction(churn_score=1)) == []


def test_validate_accepts_each_field_on_its_own():
    for attrs in ({"churn_score": 0.1}, {"scar_count": 2}, {"summary": "Solo."}):
        assert validate_extraction(_extraction(**attrs)) == []


@pytest.mark.parametrize(
    "attrs,needle",
    [
        ({"churn_score": "0.5"}, "non-numeric 'churn_score'"),
        ({"churn_score": True}, "non-numeric 'churn_score'"),
        ({"churn_score": float("nan")}, "non-finite 'churn_score'"),
        ({"churn_score": float("inf")}, "non-finite 'churn_score'"),
        ({"churn_score": 1.5}, "out-of-range 'churn_score'"),
        ({"churn_score": -0.1}, "out-of-range 'churn_score'"),
        ({"scar_count": 1.5}, "non-integer 'scar_count'"),
        ({"scar_count": "3"}, "non-integer 'scar_count'"),
        ({"scar_count": True}, "non-integer 'scar_count'"),
        ({"scar_count": -1}, "negative 'scar_count'"),
        ({"summary": 12}, "non-string 'summary'"),
        ({"summary": "   "}, "empty 'summary'"),
        ({"summary": "x" * 300}, "over-long 'summary'"),
    ],
)
def test_validate_rejects_malformed_enrichment(attrs, needle):
    errors = validate_extraction(_extraction(**attrs))
    assert any(needle in e for e in errors), errors


def test_validate_still_reports_position_errors_alongside_enrichment_errors():
    errors = validate_extraction(_extraction(x=1.0, scar_count=-2))
    assert any("x and y must be given together" in e for e in errors)
    assert any("negative 'scar_count'" in e for e in errors)


def test_everything_summarize_source_produces_passes_validation(tmp_path):
    """The producer and the validator must agree — including on the cap."""
    (tmp_path / "m.py").write_text('"""' + ("word " * 400) + '"""\n', encoding="utf-8")
    summary = summarize_source("m.py", tmp_path)
    assert validate_extraction(_extraction(summary=summary)) == []


# ═══════════════════════════════════════════════════════════════════════════
# enrich_node / enrich_graph  (the T2.9 CLI seam)
# ═══════════════════════════════════════════════════════════════════════════


@requires_repo
def test_enrich_node_on_a_real_file_produces_all_three_fields():
    node = file_node("sprawl/exporters/webgl_html.py")
    enrichment = enrich_node(node, REPO_ROOT)
    assert set(enrichment) == set(ex.ENRICHMENT_FIELDS)
    assert 0.0 < enrichment["churn_score"] < 1.0
    assert enrichment["scar_count"] >= 0
    assert "Sigma" in enrichment["summary"]
    assert validate_extraction(_extraction(**enrichment)) == []


def test_enrich_node_reuses_a_supplied_bundle_instead_of_shelling_out(monkeypatch):
    def explode(*a, **k):  # pragma: no cover - must never run
        raise AssertionError("harvest() called despite a supplied bundle")

    monkeypatch.setattr(ex, "harvest", explode)
    enrichment = enrich_node(
        {"id": "n", "source_file": "nope.py"},
        REPO_ROOT,
        bundle=bundle_at(1, 2, messages=["fix: a", "feat: b"]),
        now=NOW,
    )
    assert enrichment["scar_count"] == 1
    assert enrichment["churn_score"] > 0


def test_a_file_with_no_history_gets_no_churn_or_scar_only_a_summary(tmp_path):
    """0.0/0 would read as a genuinely cold node in the heat overlay and be
    indistinguishable from a real measurement; absent reads as unknown."""
    (tmp_path / "new.py").write_text('"""Brand new."""\n', encoding="utf-8")
    enrichment = enrich_node(file_node("new.py"), tmp_path)
    assert enrichment == {"summary": "Brand new."}


def test_enrich_node_never_raises_on_junk():
    for node in ({}, {"id": "x"}, {"source_file": "../../../etc/passwd"}, None):
        assert isinstance(enrich_node(node, "/definitely/not/a/repo"), dict)


@requires_repo
def test_enrich_graph_mutates_nodes_in_place_and_reports_stats():
    graph_data = {
        "nodes": [
            file_node("sprawl/paths.py"),
            file_node("sprawl/ids.py"),
            {"id": "sym", "label": "make_id", "source_file": "sprawl/ids.py", "source_location": "L12"},
            {"id": "nofile", "label": "orphan"},
        ],
        "links": [],
    }
    stats = enrich_graph(graph_data, REPO_ROOT)
    assert stats.considered == 2
    assert stats.enriched == 2
    assert stats.skipped == 2  # the symbol node (v1 is file-level) and the orphan
    for node in graph_data["nodes"][:2]:
        assert set(ex.ENRICHMENT_FIELDS) <= set(node)
    assert "churn_score" not in graph_data["nodes"][2]
    assert validate_extraction({"nodes": graph_data["nodes"][:2], "edges": []}) == []


@requires_repo
def test_enrich_graph_limit_is_honoured_and_reproducible():
    def data():
        return {
            "nodes": [file_node(p) for p in ("sprawl/paths.py", "sprawl/ids.py", "sprawl/build.py")],
            "links": [],
        }

    first, second = data(), data()
    assert enrich_graph(first, REPO_ROOT, limit=2).enriched == 2
    assert enrich_graph(second, REPO_ROOT, limit=2).enriched == 2
    assert [n.get("scar_count") for n in first["nodes"]] == [n.get("scar_count") for n in second["nodes"]]
    assert "scar_count" not in first["nodes"][2]


@requires_repo
def test_enrich_graph_limit_does_not_starve_the_free_summary_pass():
    """Node-summaries RFC gap: `--limit` exists to bound the *expensive* per-node
    work (one `git log` subprocess per file for churn/scar). `summarize_source`
    has no subprocess and no network call, so a node cut by `--limit` must still
    get a `summary` — just not `churn_score`/`scar_count`, which really do cost
    a git call and stay limited."""
    graph_data = {
        "nodes": [file_node(p) for p in ("sprawl/paths.py", "sprawl/ids.py", "sprawl/build.py")],
        "links": [],
    }
    stats = enrich_graph(graph_data, REPO_ROOT, limit=2)
    assert stats.enriched == 2
    assert stats.summary_only == 1
    by_id = {n["id"]: n for n in graph_data["nodes"]}
    limited_out = by_id["sprawl_build_py"]
    # Never got the expensive git-backed fields...
    assert "churn_score" not in limited_out
    assert "scar_count" not in limited_out
    # ...but did get the cheap one.
    assert isinstance(limited_out.get("summary"), str) and limited_out["summary"]


def test_enrich_graph_summary_backfill_skips_uninteresting_paths_and_existing_summaries(tmp_path):
    """The unlimited backfill must not waste a read on a vendored/lockfile path
    `--limit` was right to skip, and must not clobber a summary a node already
    carries (e.g. an LLM-distilled one from a prior excavate run)."""
    (tmp_path / "real.py").write_text('"""A real module."""\n', encoding="utf-8")
    (tmp_path / "package-lock.json").write_text('{"already": "summarised"}\n', encoding="utf-8")
    graph_data = {
        "nodes": [
            file_node("real.py", id="real"),
            file_node("package-lock.json", id="lock"),
            {**file_node("has-one.py", id="hasone"), "summary": "Hand-written summary."},
        ],
        "links": [],
    }
    (tmp_path / "has-one.py").write_text('"""Would otherwise say something else."""\n', encoding="utf-8")
    stats = enrich_graph(graph_data, tmp_path, limit=0)
    assert stats.enriched == 0  # limit=0: nothing enters the limited candidate pass
    by_id = {n["id"]: n for n in graph_data["nodes"]}
    assert by_id["real"]["summary"] == "A real module."
    assert "summary" not in by_id["lock"]  # lockfile: uninteresting, correctly skipped
    assert by_id["hasone"]["summary"] == "Hand-written summary."  # not clobbered
    assert stats.summary_only == 1


@requires_repo
def test_enrich_graph_harvests_each_source_file_once_not_once_per_node():
    calls: list[str] = []
    real = ex.harvest

    def counting(node, repo_root, **kwargs):
        calls.append(str(node.get("source_file")))
        return real(node, repo_root, **kwargs)

    graph_data = {
        "nodes": [
            file_node("sprawl/paths.py", id="p1"),
            file_node("sprawl/paths.py", id="p2"),
            file_node("sprawl/ids.py", id="i1"),
        ],
        "links": [],
    }
    import unittest.mock

    with unittest.mock.patch.object(ex, "harvest", counting):
        enrich_graph(graph_data, REPO_ROOT)
    assert sorted(calls) == ["sprawl/ids.py", "sprawl/paths.py"]


def test_enrich_graph_can_opt_into_non_file_level_nodes(tmp_path):
    (tmp_path / "m.py").write_text('"""Sym."""\n', encoding="utf-8")
    graph_data = {
        "nodes": [{"id": "s", "label": "helper", "source_file": "m.py", "source_location": "L3"}],
        "links": [],
    }
    assert enrich_graph(graph_data, tmp_path, file_level_only=True).considered == 0
    assert enrich_graph(graph_data, tmp_path, file_level_only=False).considered == 1
    assert graph_data["nodes"][0]["summary"] == "Sym."


def test_enrich_graph_tolerates_a_malformed_graph():
    for junk in ({}, {"nodes": None}, {"nodes": "x"}, []):
        stats = enrich_graph(junk, REPO_ROOT)
        assert stats.considered == 0
        assert stats.to_dict()["enriched"] == 0


def test_enrich_graph_ignores_a_failing_progress_callback(tmp_path):
    (tmp_path / "m.py").write_text('"""Sym."""\n', encoding="utf-8")
    graph_data = {"nodes": [file_node("m.py")], "links": []}

    def boom(*_args):
        raise RuntimeError("reporting must never break the pass")

    assert enrich_graph(graph_data, tmp_path, progress=boom).enriched == 1


@requires_repo
def test_full_pipeline_shape_on_a_handful_of_real_files():
    """End-to-end sanity on real data: harvest -> enrich -> validate -> serialize,
    with values a human would recognise as correct for these files."""
    graph_data = {
        "nodes": [
            file_node(p)
            for p in ("sprawl/build.py", "sprawl/paths.py", "sprawl/exporters/webgl_html.py")
        ],
        "links": [],
    }
    enrich_graph(graph_data, REPO_ROOT)
    by_id = {n["id"]: n for n in graph_data["nodes"]}
    busy = by_id["sprawl_build_py"]
    quiet = by_id["sprawl_paths_py"]
    assert busy["churn_score"] > quiet["churn_score"]
    assert busy["scar_count"] > quiet["scar_count"]
    assert "single source of truth" in quiet["summary"].lower()
    assert validate_extraction({"nodes": graph_data["nodes"], "edges": []}) == []
    payload = json.dumps(graph_data, allow_nan=False)
    assert math.isfinite(json.loads(payload)["nodes"][0]["churn_score"])
