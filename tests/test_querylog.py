"""Tests for sprawl.querylog."""
import json
import os
import pytest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sprawl.querylog import (
    estimate_full_file_tokens,
    estimate_tokens_from_chars,
    format_usage_footer,
    log_query,
    nodes_from_result,
    usage_summary,
)


# ---------------------------------------------------------------------------
# nodes_from_result
# ---------------------------------------------------------------------------

def test_nodes_from_result_parses_header():
    result = "Traversal: BFS depth=2 | Start: ['foo'] | 7 nodes found\n\nNODE foo"
    assert nodes_from_result(result) == 7


def test_nodes_from_result_singular():
    assert nodes_from_result("1 node found") == 1


def test_nodes_from_result_missing():
    assert nodes_from_result("no match here") is None


def test_nodes_from_result_empty():
    assert nodes_from_result("") is None


# ---------------------------------------------------------------------------
# log_query — basic write
# ---------------------------------------------------------------------------

def test_log_query_writes_jsonl(tmp_path, monkeypatch):
    log_file = tmp_path / "q.log"
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))
    monkeypatch.delenv("SPRAWL_QUERY_LOG_DISABLE", raising=False)

    log_query(kind="query", question="what is X", corpus="/some/graph.json",
              result="3 nodes found\nNODE a", duration_ms=12.5, mode="bfs", depth=2)

    lines = log_file.read_text().splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["kind"] == "query"
    assert rec["question"] == "what is X"
    assert rec["corpus"] == "/some/graph.json"
    assert rec["nodes_returned"] == 3
    assert rec["result_chars"] > 0
    assert rec["duration_ms"] == pytest.approx(12.5, abs=0.01)
    assert rec["mode"] == "bfs"
    assert "ts" in rec


def test_log_query_appends(tmp_path, monkeypatch):
    log_file = tmp_path / "q.log"
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))
    monkeypatch.delenv("SPRAWL_QUERY_LOG_DISABLE", raising=False)

    log_query(kind="query", question="q1", corpus="/g.json")
    log_query(kind="query", question="q2", corpus="/g.json")

    lines = log_file.read_text().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["question"] == "q1"
    assert json.loads(lines[1])["question"] == "q2"


# ---------------------------------------------------------------------------
# opt-out / opt-in
# ---------------------------------------------------------------------------

def test_disable_env(tmp_path, monkeypatch):
    log_file = tmp_path / "q.log"
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))
    monkeypatch.setenv("SPRAWL_QUERY_LOG_DISABLE", "1")

    log_query(kind="query", question="q", corpus="/g.json")

    assert not log_file.exists()


def test_disable_env_true(tmp_path, monkeypatch):
    log_file = tmp_path / "q.log"
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))
    monkeypatch.setenv("SPRAWL_QUERY_LOG_DISABLE", "true")

    log_query(kind="query", question="q", corpus="/g.json")

    assert not log_file.exists()


def test_responses_not_logged_by_default(tmp_path, monkeypatch):
    log_file = tmp_path / "q.log"
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))
    monkeypatch.delenv("SPRAWL_QUERY_LOG_DISABLE", raising=False)
    monkeypatch.delenv("SPRAWL_QUERY_LOG_RESPONSES", raising=False)

    log_query(kind="query", question="q", corpus="/g.json", result="NODE foo")

    rec = json.loads(log_file.read_text())
    assert "response" not in rec


def test_responses_optin(tmp_path, monkeypatch):
    log_file = tmp_path / "q.log"
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))
    monkeypatch.setenv("SPRAWL_QUERY_LOG_RESPONSES", "1")
    monkeypatch.delenv("SPRAWL_QUERY_LOG_DISABLE", raising=False)

    log_query(kind="query", question="q", corpus="/g.json", result="NODE foo bar")

    rec = json.loads(log_file.read_text())
    assert rec["response"] == "NODE foo bar"


# ---------------------------------------------------------------------------
# robustness — never raises
# ---------------------------------------------------------------------------

def test_log_never_raises(tmp_path, monkeypatch):
    # Point at a directory — open() for append will fail
    bad_path = tmp_path / "is_a_dir"
    bad_path.mkdir()
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(bad_path))
    monkeypatch.delenv("SPRAWL_QUERY_LOG_DISABLE", raising=False)

    # Must not raise
    log_query(kind="query", question="q", corpus="/g.json")


def test_log_creates_parent_dirs(tmp_path, monkeypatch):
    log_file = tmp_path / "deep" / "nested" / "q.log"
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))
    monkeypatch.delenv("SPRAWL_QUERY_LOG_DISABLE", raising=False)

    log_query(kind="query", question="q", corpus="/g.json")

    assert log_file.exists()


# ---------------------------------------------------------------------------
# field coverage
# ---------------------------------------------------------------------------

def test_nodes_returned_inferred_from_result(tmp_path, monkeypatch):
    log_file = tmp_path / "q.log"
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))
    monkeypatch.delenv("SPRAWL_QUERY_LOG_DISABLE", raising=False)

    log_query(kind="query", question="q", corpus="/g.json",
              result="5 nodes found\nNODE a\nNODE b")

    rec = json.loads(log_file.read_text())
    assert rec["nodes_returned"] == 5


def test_explicit_nodes_returned_takes_precedence(tmp_path, monkeypatch):
    log_file = tmp_path / "q.log"
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))
    monkeypatch.delenv("SPRAWL_QUERY_LOG_DISABLE", raising=False)

    log_query(kind="path", question="A -> B", corpus="/g.json", nodes_returned=3)

    rec = json.loads(log_file.read_text())
    assert rec["nodes_returned"] == 3


def test_kind_mcp_query(tmp_path, monkeypatch):
    log_file = tmp_path / "q.log"
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))
    monkeypatch.delenv("SPRAWL_QUERY_LOG_DISABLE", raising=False)

    log_query(kind="mcp_query", question="q", corpus="/g.json")

    rec = json.loads(log_file.read_text())
    assert rec["kind"] == "mcp_query"


# ---------------------------------------------------------------------------
# #1797 — query log is opt-in (default OFF)
# ---------------------------------------------------------------------------

def _clear_log_env(monkeypatch):
    for k in ("SPRAWL_QUERY_LOG", "SPRAWL_QUERY_LOG_ENABLE", "SPRAWL_QUERY_LOG_DISABLE"):
        monkeypatch.delenv(k, raising=False)


def test_query_log_off_by_default(monkeypatch):
    from sprawl.querylog import _log_path
    _clear_log_env(monkeypatch)
    assert _log_path() is None


def test_query_log_enabled_by_explicit_flag(monkeypatch):
    from sprawl.querylog import _log_path
    _clear_log_env(monkeypatch)
    monkeypatch.setenv("SPRAWL_QUERY_LOG_ENABLE", "1")
    assert str(_log_path()).endswith("sprawl-queries.log")


def test_query_log_enabled_by_explicit_path(monkeypatch, tmp_path):
    from sprawl.querylog import _log_path
    _clear_log_env(monkeypatch)
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(tmp_path / "q.log"))
    assert _log_path() == tmp_path / "q.log"


def test_query_log_disable_wins(monkeypatch):
    from sprawl.querylog import _log_path
    _clear_log_env(monkeypatch)
    monkeypatch.setenv("SPRAWL_QUERY_LOG_ENABLE", "1")
    monkeypatch.setenv("SPRAWL_QUERY_LOG_DISABLE", "1")
    assert _log_path() is None


def test_log_query_writes_nothing_by_default(monkeypatch, tmp_path):
    """End-to-end: with no opt-in, log_query must not create the default log."""
    _clear_log_env(monkeypatch)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    log_query(kind="query", question="secret internal ticket TICKET-123", corpus=".", result="1 node found")
    assert not (tmp_path / ".cache" / "sprawl-queries.log").exists()


# ---------------------------------------------------------------------------
# A7 — estimate_tokens_from_chars
# ---------------------------------------------------------------------------

def test_estimate_tokens_from_chars_zero():
    assert estimate_tokens_from_chars(0) == 0


def test_estimate_tokens_from_chars_minimum_one():
    assert estimate_tokens_from_chars(1) == 1
    assert estimate_tokens_from_chars(3) == 1


def test_estimate_tokens_from_chars_divides_by_four():
    assert estimate_tokens_from_chars(400) == 100


# ---------------------------------------------------------------------------
# A7 — estimate_full_file_tokens
# ---------------------------------------------------------------------------

def test_estimate_full_file_tokens_sums_real_files(tmp_path):
    (tmp_path / "a.py").write_text("x" * 400, encoding="utf-8")
    (tmp_path / "b.py").write_text("y" * 400, encoding="utf-8")
    result = estimate_full_file_tokens(["a.py", "b.py"], tmp_path)
    assert result == 200  # (400 + 400) // 4


def test_estimate_full_file_tokens_dedupes_repeated_paths(tmp_path):
    (tmp_path / "a.py").write_text("x" * 400, encoding="utf-8")
    once = estimate_full_file_tokens(["a.py"], tmp_path)
    twice = estimate_full_file_tokens(["a.py", "a.py"], tmp_path)
    assert once == twice == 100


def test_estimate_full_file_tokens_no_files_returns_none(tmp_path):
    assert estimate_full_file_tokens([], tmp_path) is None
    assert estimate_full_file_tokens(None, tmp_path) is None


def test_estimate_full_file_tokens_no_repo_root_returns_none():
    assert estimate_full_file_tokens(["a.py"], None) is None


def test_estimate_full_file_tokens_missing_file_returns_none(tmp_path):
    assert estimate_full_file_tokens(["does_not_exist.py"], tmp_path) is None


def test_estimate_full_file_tokens_partial_match_counts_only_existing(tmp_path):
    (tmp_path / "a.py").write_text("x" * 400, encoding="utf-8")
    result = estimate_full_file_tokens(["a.py", "missing.py"], tmp_path)
    assert result == 100


def test_estimate_full_file_tokens_rejects_path_escaping_repo_root(tmp_path):
    outside = tmp_path.parent / "outside_secret.py"
    outside.write_text("z" * 4000, encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    try:
        result = estimate_full_file_tokens(["../outside_secret.py"], repo)
        assert result is None
    finally:
        outside.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# A7 — format_usage_footer
# ---------------------------------------------------------------------------

def test_format_usage_footer_none_when_no_nodes_used():
    assert format_usage_footer(nodes_used=0, result_text="anything") is None


def test_format_usage_footer_without_resolvable_files():
    footer = format_usage_footer(nodes_used=2, result_text="x" * 40, source_files=None, repo_root=None)
    assert footer is not None
    assert "2 node(s) used" in footer
    assert "vs." not in footer
    assert "estimate" in footer.lower()


def test_format_usage_footer_with_resolvable_files(tmp_path):
    (tmp_path / "a.py").write_text("x" * 4000, encoding="utf-8")
    footer = format_usage_footer(
        nodes_used=1, result_text="x" * 40, source_files=["a.py"], repo_root=tmp_path
    )
    assert footer is not None
    assert "vs." in footer
    assert "1000" in footer.replace(",", "")


# ---------------------------------------------------------------------------
# A7 — log_query records source_files / full_file_tokens_estimate
# ---------------------------------------------------------------------------

def test_log_query_records_full_file_tokens(tmp_path, monkeypatch):
    log_file = tmp_path / "q.log"
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))
    monkeypatch.delenv("SPRAWL_QUERY_LOG_DISABLE", raising=False)
    (tmp_path / "a.py").write_text("x" * 400, encoding="utf-8")

    log_query(
        kind="ask", question="q", corpus="/g.json", result="answer text",
        source_files=["a.py"], repo_root=str(tmp_path),
    )

    rec = json.loads(log_file.read_text())
    assert rec["full_file_tokens_estimate"] == 100
    assert rec["source_files_touched"] == ["a.py"]


def test_log_query_omits_full_file_tokens_without_repo_root(tmp_path, monkeypatch):
    log_file = tmp_path / "q.log"
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))
    monkeypatch.delenv("SPRAWL_QUERY_LOG_DISABLE", raising=False)

    log_query(kind="ask", question="q", corpus="/g.json", result="answer text", source_files=["a.py"])

    rec = json.loads(log_file.read_text())
    assert "full_file_tokens_estimate" not in rec
    assert "source_files_touched" not in rec


def test_log_query_still_writes_core_fields_when_file_estimate_fails(tmp_path, monkeypatch):
    """A broken source_files/repo_root pairing must never drop the rest of the record."""
    log_file = tmp_path / "q.log"
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))
    monkeypatch.delenv("SPRAWL_QUERY_LOG_DISABLE", raising=False)

    log_query(
        kind="ask", question="q", corpus="/g.json", result="answer text",
        source_files=["does_not_exist.py"], repo_root=str(tmp_path),
    )

    rec = json.loads(log_file.read_text())
    assert rec["kind"] == "ask"
    assert rec["question"] == "q"
    assert "full_file_tokens_estimate" not in rec


# ---------------------------------------------------------------------------
# A7 — usage_summary
# ---------------------------------------------------------------------------

def test_usage_summary_disabled_by_default(monkeypatch):
    _clear_log_env(monkeypatch)
    summary = usage_summary()
    assert summary.enabled is False
    assert summary.log_path is None
    assert summary.total_lookups == 0


def test_usage_summary_enabled_but_no_log_file_yet(monkeypatch, tmp_path):
    log_file = tmp_path / "does_not_exist_yet.log"
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))
    monkeypatch.delenv("SPRAWL_QUERY_LOG_DISABLE", raising=False)

    summary = usage_summary()
    assert summary.enabled is True
    assert summary.total_lookups == 0


def test_usage_summary_counts_lookups_and_by_kind(tmp_path):
    log_file = tmp_path / "q.log"
    lines = [
        {"ts": "2026-01-01T00:00:00+00:00", "kind": "ask", "question": "q1", "corpus": "/g.json"},
        {"ts": "2026-01-01T00:00:01+00:00", "kind": "ask", "question": "q2", "corpus": "/g.json"},
        {"ts": "2026-01-01T00:00:02+00:00", "kind": "query", "question": "q3", "corpus": "/g.json"},
    ]
    log_file.write_text("\n".join(json.dumps(r) for r in lines) + "\n", encoding="utf-8")

    summary = usage_summary(log_file)
    assert summary.total_lookups == 3
    assert summary.by_kind == {"ask": 2, "query": 1}


def test_usage_summary_tokens_returned_and_saved(tmp_path):
    log_file = tmp_path / "q.log"
    lines = [
        # 400 chars -> 100 tokens returned, and a matching full-file estimate.
        {
            "ts": "2026-01-01T00:00:00+00:00", "kind": "ask", "question": "q1", "corpus": "/g.json",
            "result_chars": 400, "full_file_tokens_estimate": 5000,
        },
        # No full-file estimate for this one — still counts toward tokens_returned.
        {
            "ts": "2026-01-01T00:00:01+00:00", "kind": "query", "question": "q2", "corpus": "/g.json",
            "result_chars": 800,
        },
    ]
    log_file.write_text("\n".join(json.dumps(r) for r in lines) + "\n", encoding="utf-8")

    summary = usage_summary(log_file)
    assert summary.tokens_returned_estimate == 100 + 200
    assert summary.tokens_returned_sample_count == 2
    assert summary.tokens_full_files_estimate == 5000
    assert summary.tokens_saved_estimate == 5000 - 100
    assert summary.tokens_saved_sample_count == 1


def test_usage_summary_since_filters_older_records(tmp_path):
    log_file = tmp_path / "q.log"
    lines = [
        {"ts": "2020-01-01T00:00:00+00:00", "kind": "ask", "question": "old", "corpus": "/g.json"},
        {"ts": "2026-06-01T00:00:00+00:00", "kind": "ask", "question": "new", "corpus": "/g.json"},
    ]
    log_file.write_text("\n".join(json.dumps(r) for r in lines) + "\n", encoding="utf-8")

    cutoff = datetime(2025, 1, 1, tzinfo=timezone.utc)
    summary = usage_summary(log_file, since=cutoff)
    assert summary.total_lookups == 1
    assert summary.by_kind == {"ask": 1}


def test_usage_summary_skips_malformed_lines(tmp_path):
    log_file = tmp_path / "q.log"
    log_file.write_text(
        '{"ts": "2026-01-01T00:00:00+00:00", "kind": "ask", "question": "ok", "corpus": "/g.json"}\n'
        "not json at all\n"
        "\n",
        encoding="utf-8",
    )
    summary = usage_summary(log_file)
    assert summary.total_lookups == 1


def test_usage_summary_never_raises_on_unreadable_path(tmp_path):
    bad_path = tmp_path / "is_a_dir"
    bad_path.mkdir()
    summary = usage_summary(bad_path)
    assert summary.total_lookups == 0
