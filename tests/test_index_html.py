"""Tests for the sprawl-out/index.html front door (A2, docs/plan/26-09-07-audit-launch.md).

Covers :func:`sprawl.exporters.index_html.discover_artifacts`/``build_index``/
``write_index_html`` (existence-based link inclusion/omission, escaping, usage
numbers) and the ``sprawl index`` CLI command plus its auto-refresh hook on
``sprawl biography``.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import networkx as nx
import pytest

from sprawl.exporters.index_html import (
    Artifact,
    build_index,
    discover_artifacts,
    write_index_html,
)
from sprawl.querylog import UsageSummary

NOW = datetime(2026, 9, 7, 12, 0, tzinfo=timezone.utc)


# --------------------------------------------------------------------------
# discover_artifacts: existence-based inclusion/omission
# --------------------------------------------------------------------------


def test_discover_artifacts_all_missing_on_an_empty_dir(tmp_path: Path):
    artifacts = discover_artifacts(tmp_path)
    assert {a.key for a in artifacts} == {
        "biography", "webgl-map", "module-docs", "wiki", "callflow",
    }
    assert all(not a.found for a in artifacts)
    for a in artifacts:
        assert a.links == []
        assert a.hint  # every missing artifact still names a command


def test_discover_artifacts_finds_biography_html(tmp_path: Path):
    (tmp_path / "BIOGRAPHY.html").write_text("<html></html>", encoding="utf-8")
    artifacts = {a.key: a for a in discover_artifacts(tmp_path)}
    assert artifacts["biography"].found
    assert artifacts["biography"].links == [("BIOGRAPHY.html", "BIOGRAPHY.html")]


def test_discover_artifacts_finds_both_biography_formats(tmp_path: Path):
    (tmp_path / "BIOGRAPHY.html").write_text("<html></html>", encoding="utf-8")
    (tmp_path / "BIOGRAPHY.md").write_text("# demo", encoding="utf-8")
    bio = {a.key: a for a in discover_artifacts(tmp_path)}["biography"]
    assert bio.found
    assert ("BIOGRAPHY.html", "BIOGRAPHY.html") in bio.links
    assert ("BIOGRAPHY.md", "BIOGRAPHY.md") in bio.links
    assert len(bio.links) == 2


def test_discover_artifacts_finds_webgl_map(tmp_path: Path):
    (tmp_path / "graph.html").write_text("<html></html>", encoding="utf-8")
    m = {a.key: a for a in discover_artifacts(tmp_path)}["webgl-map"]
    assert m.found
    assert m.links == [("graph.html", "graph.html")]


def test_discover_artifacts_finds_module_docs_only_with_index(tmp_path: Path):
    (tmp_path / "module-docs").mkdir()
    assert not discover_artifacts(tmp_path)[2].found  # dir alone is not enough
    (tmp_path / "module-docs" / "index.md").write_text("# docs", encoding="utf-8")
    md = {a.key: a for a in discover_artifacts(tmp_path)}["module-docs"]
    assert md.found
    assert md.links == [("module-docs/index.md", "module-docs/index.md")]


def test_discover_artifacts_finds_wiki(tmp_path: Path):
    (tmp_path / "wiki").mkdir()
    (tmp_path / "wiki" / "index.md").write_text("# wiki", encoding="utf-8")
    w = {a.key: a for a in discover_artifacts(tmp_path)}["wiki"]
    assert w.found
    assert w.links == [("wiki/index.md", "wiki/index.md")]


def test_discover_artifacts_finds_callflow_via_glob(tmp_path: Path):
    # callflow_html.write_callflow_html's default filename is derived from
    # the project name, not fixed — this must be a glob, not a literal path.
    (tmp_path / "acme-widgets-callflow.html").write_text("<html></html>", encoding="utf-8")
    cf = {a.key: a for a in discover_artifacts(tmp_path)}["callflow"]
    assert cf.found
    assert cf.links == [("acme-widgets-callflow.html", "acme-widgets-callflow.html")]


def test_discover_artifacts_callflow_glob_finds_multiple(tmp_path: Path):
    (tmp_path / "a-callflow.html").write_text("x", encoding="utf-8")
    (tmp_path / "b-callflow.html").write_text("x", encoding="utf-8")
    cf = {a.key: a for a in discover_artifacts(tmp_path)}["callflow"]
    assert len(cf.links) == 2


def test_discover_artifacts_on_a_directory_that_does_not_exist(tmp_path: Path):
    missing = tmp_path / "does-not-exist"
    artifacts = discover_artifacts(missing)
    assert all(not a.found for a in artifacts)


# --------------------------------------------------------------------------
# build_index: rendering, escaping, missing-artifact hints
# --------------------------------------------------------------------------


def test_build_index_is_self_contained_html(tmp_path: Path):
    html = build_index(tmp_path, project_name="demo", now=NOW,
                        usage=UsageSummary(enabled=False, log_path=None))
    assert html.startswith("<!doctype html>")
    assert "<script" not in html
    assert "<link" not in html or "stylesheet" not in html
    assert "cdn" not in html.lower()


def test_build_index_shows_a_real_link_for_a_found_artifact(tmp_path: Path):
    (tmp_path / "graph.html").write_text("<html></html>", encoding="utf-8")
    html = build_index(tmp_path, project_name="demo", now=NOW,
                        usage=UsageSummary(enabled=False, log_path=None))
    assert '<a href="graph.html">graph.html</a>' in html
    assert "found" in html


def test_build_index_shows_a_hint_for_a_missing_artifact(tmp_path: Path):
    html = build_index(tmp_path, project_name="demo", now=NOW,
                        usage=UsageSummary(enabled=False, log_path=None))
    assert "Not generated yet" in html
    assert "<code>sprawl biography .</code>" in html
    assert "<code>sprawl export wiki</code>" in html
    assert "<code>sprawl export callflow-html</code>" in html


def test_build_index_escapes_a_hostile_project_name(tmp_path: Path):
    hostile = '</title><script>alert(1)</script><title>x'
    html = build_index(tmp_path, project_name=hostile, now=NOW,
                        usage=UsageSummary(enabled=False, log_path=None))
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_build_index_counts_found_vs_total(tmp_path: Path):
    (tmp_path / "graph.html").write_text("<html></html>", encoding="utf-8")
    (tmp_path / "BIOGRAPHY.html").write_text("<html></html>", encoding="utf-8")
    html = build_index(tmp_path, project_name="demo", now=NOW,
                        usage=UsageSummary(enabled=False, log_path=None))
    assert "2 of 5 artifacts found" in html


# --------------------------------------------------------------------------
# Usage-stats rendering (A7's UsageSummary, labeled as estimates)
# --------------------------------------------------------------------------


def test_build_index_usage_disabled(tmp_path: Path):
    html = build_index(tmp_path, project_name="demo", now=NOW,
                        usage=UsageSummary(enabled=False, log_path=None))
    assert "Query logging is disabled" in html
    assert "SPRAWL_QUERY_LOG_ENABLE" in html


def test_build_index_usage_enabled_but_empty(tmp_path: Path):
    html = build_index(tmp_path, project_name="demo", now=NOW,
                        usage=UsageSummary(enabled=True, log_path="/tmp/q.log", total_lookups=0))
    assert "nothing has been logged yet" in html


def test_build_index_usage_with_real_numbers(tmp_path: Path):
    usage = UsageSummary(
        enabled=True,
        log_path="/tmp/q.log",
        total_lookups=2,
        by_kind={"ask": 1, "query": 1},
        tokens_returned_estimate=300,
        tokens_returned_sample_count=2,
        tokens_full_files_estimate=5000,
        tokens_saved_estimate=4900,
        tokens_saved_sample_count=1,
    )
    html = build_index(tmp_path, project_name="demo", now=NOW, usage=usage)
    assert "Lookups logged: 2" in html
    assert "ask: 1" in html
    assert "query: 1" in html
    assert "~300" in html
    assert "~5,000" in html
    assert "~4,900" in html
    # A7's labeling convention: every number states it is an estimate.
    assert "estimate" in html.lower()
    assert "nothing is sent anywhere" in html


# --------------------------------------------------------------------------
# write_index_html
# --------------------------------------------------------------------------


def test_write_index_html_creates_dir_and_file(tmp_path: Path):
    out_dir = tmp_path / "sprawl-out"
    target = write_index_html(out_dir, project_name="demo", now=NOW,
                               usage=UsageSummary(enabled=False, log_path=None))
    assert target == out_dir / "index.html"
    assert target.exists()
    assert target.read_text(encoding="utf-8").startswith("<!doctype html>")


def test_write_index_html_reflects_artifacts_present_at_call_time(tmp_path: Path):
    out_dir = tmp_path / "sprawl-out"
    out_dir.mkdir()
    (out_dir / "graph.html").write_text("<html></html>", encoding="utf-8")
    target = write_index_html(out_dir, project_name="demo", now=NOW,
                               usage=UsageSummary(enabled=False, log_path=None))
    text = target.read_text(encoding="utf-8")
    assert '<a href="graph.html">graph.html</a>' in text
    assert "1 of 5 artifacts found" in text


# --------------------------------------------------------------------------
# CLI: `sprawl index`
# --------------------------------------------------------------------------


def _run(monkeypatch, argv):
    import sprawl.__main__ as mainmod
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv", argv)
    mainmod.main()


def test_cli_index_writes_a_front_door(tmp_path: Path, monkeypatch, capsys):
    project = tmp_path / "proj"
    (project / "sprawl-out").mkdir(parents=True)
    (project / "sprawl-out" / "graph.html").write_text("<html></html>", encoding="utf-8")
    _run(monkeypatch, ["sprawl", "index", str(project)])
    out = capsys.readouterr().out
    assert "Front door written" in out
    assert "Interactive graph" in out
    written = project / "sprawl-out" / "index.html"
    assert written.exists()


def test_cli_index_dir_override(tmp_path: Path, monkeypatch, capsys):
    custom = tmp_path / "custom-out"
    custom.mkdir()
    _run(monkeypatch, ["sprawl", "index", "--dir", str(custom)])
    assert (custom / "index.html").exists()


def test_cli_index_help(monkeypatch, capsys):
    # -h/--help is caught by __main__._run_cli's universal help guard before
    # dispatch_command runs (same as every other non-free-text command) — it
    # prints a pointer at `sprawl --help` and returns cleanly, no SystemExit.
    _run(monkeypatch, ["sprawl", "index", "--help"])
    out = capsys.readouterr().out
    assert "sprawl --help" in out


# --------------------------------------------------------------------------
# CLI: `sprawl biography` auto-refreshes the front door
# --------------------------------------------------------------------------


def _minimal_graph() -> nx.Graph:
    G = nx.Graph()
    G.add_node("a", label="a.py", source_file="a.py", source_location="L1", community=0)
    G.add_node("b", label="b.py", source_file="b.py", source_location="L1", community=0)
    G.add_edge("a", "b")
    return G


def _git_repo(root: Path) -> None:
    import os
    import subprocess

    root.mkdir(parents=True, exist_ok=True)
    (root / "a.py").write_text("# a\n", encoding="utf-8")
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(root),
        "GIT_AUTHOR_NAME": "Ada", "GIT_AUTHOR_EMAIL": "ada@example.com",
        "GIT_COMMITTER_NAME": "Ada", "GIT_COMMITTER_EMAIL": "ada@example.com",
        "GIT_AUTHOR_DATE": "2024-01-01T00:00:00+00:00",
        "GIT_COMMITTER_DATE": "2024-01-01T00:00:00+00:00",
    }
    subprocess.run(["git", "-C", str(root), "init", "-q", "-b", "main"], check=True, env=env)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, env=env)
    subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", "init"], check=True, env=env)


def test_cli_biography_refreshes_the_front_door(tmp_path: Path, monkeypatch, capsys):
    repo = tmp_path / "demo"
    _git_repo(repo)
    out_dir = repo / "sprawl-out"
    out_dir.mkdir(parents=True, exist_ok=True)
    from networkx.readwrite import json_graph

    data = json_graph.node_link_data(_minimal_graph(), edges="links")
    (out_dir / "graph.json").write_text(json.dumps(data), encoding="utf-8")
    (out_dir / ".sprawl_analysis.json").write_text(
        json.dumps({"communities": {"0": ["a", "b"]}}), encoding="utf-8",
    )

    from sprawl.cli import dispatch_command

    monkeypatch.setattr(sys, "argv", [
        "sprawl", "biography", str(repo), "--render-only", "--no-llm",
    ])
    dispatch_command("biography")
    out = capsys.readouterr().out
    assert "Front door updated" in out
    index_path = out_dir / "index.html"
    assert index_path.exists()
    text = index_path.read_text(encoding="utf-8")
    assert '<a href="BIOGRAPHY.html">BIOGRAPHY.html</a>' in text
    # The pre-refresh pass in the CLI's biography block runs before
    # write_biography, so even a first-ever render can already confirm
    # index.html exists and link back to it (see write_biography's own
    # docstring for why the check has to happen there, not in a pure
    # renderer).
    bio_text = (out_dir / "BIOGRAPHY.html").read_text(encoding="utf-8")
    assert '<a href="index.html">the sprawl-out front door</a>' in bio_text
