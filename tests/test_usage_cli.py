"""`sprawl usage` CLI subcommand (A7, docs/plan/26-09-07-audit-launch.md).

sprawl/querylog.py already appended every query to a local, opt-in JSONL log
but nothing aggregated it into a usage number. These tests pin the CLI
surface: text and JSON output, the disabled-log message, and that a `--since`
filter is honoured.
"""
from __future__ import annotations

import json

import pytest

import sprawl.__main__ as mainmod


def _run(monkeypatch, argv):
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv", argv)
    mainmod.main()


def _clear_log_env(monkeypatch):
    for k in ("SPRAWL_QUERY_LOG", "SPRAWL_QUERY_LOG_ENABLE", "SPRAWL_QUERY_LOG_DISABLE"):
        monkeypatch.delenv(k, raising=False)


def _write_log(path, records):
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


def test_usage_cli_disabled_by_default(monkeypatch, capsys):
    _clear_log_env(monkeypatch)
    _run(monkeypatch, ["sprawl", "usage"])
    out = capsys.readouterr().out
    assert "disabled" in out.lower()
    assert "SPRAWL_QUERY_LOG_ENABLE" in out


def test_usage_cli_empty_log(monkeypatch, tmp_path, capsys):
    _clear_log_env(monkeypatch)
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(tmp_path / "q.log"))
    _run(monkeypatch, ["sprawl", "usage"])
    out = capsys.readouterr().out
    assert "Lookups logged: 0" in out
    assert "No lookups logged yet." in out


def test_usage_cli_text_output(monkeypatch, tmp_path, capsys):
    _clear_log_env(monkeypatch)
    log_file = tmp_path / "q.log"
    _write_log(log_file, [
        {
            "ts": "2026-01-01T00:00:00+00:00", "kind": "ask", "question": "q1", "corpus": "/g.json",
            "result_chars": 400, "full_file_tokens_estimate": 5000,
        },
        {"ts": "2026-01-01T00:00:01+00:00", "kind": "query", "question": "q2", "corpus": "/g.json", "result_chars": 800},
    ])
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))

    _run(monkeypatch, ["sprawl", "usage"])
    out = capsys.readouterr().out
    assert "Lookups logged: 2" in out
    assert "ask: 1" in out
    assert "query: 1" in out
    assert "~300" in out  # (400+800)//4 tokens returned
    assert "~5,000" in out
    assert "estimate" in out.lower()


def test_usage_cli_json_output(monkeypatch, tmp_path, capsys):
    _clear_log_env(monkeypatch)
    log_file = tmp_path / "q.log"
    _write_log(log_file, [
        {
            "ts": "2026-01-01T00:00:00+00:00", "kind": "ask", "question": "q1", "corpus": "/g.json",
            "result_chars": 400, "full_file_tokens_estimate": 5000,
        },
    ])
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))

    _run(monkeypatch, ["sprawl", "usage", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["enabled"] is True
    assert data["total_lookups"] == 1
    assert data["by_kind"] == {"ask": 1}
    assert data["tokens_returned_estimate"] == 100
    assert data["tokens_full_files_estimate"] == 5000
    assert data["tokens_saved_estimate"] == 4900


def test_usage_cli_log_override_flag(monkeypatch, tmp_path, capsys):
    _clear_log_env(monkeypatch)
    log_file = tmp_path / "elsewhere.log"
    _write_log(log_file, [
        {"ts": "2026-01-01T00:00:00+00:00", "kind": "ask", "question": "q1", "corpus": "/g.json"},
    ])
    # Deliberately do NOT set SPRAWL_QUERY_LOG — --log must work standalone.
    _run(monkeypatch, ["sprawl", "usage", "--log", str(log_file), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["total_lookups"] == 1


def test_usage_cli_since_filters_older_records(monkeypatch, tmp_path, capsys):
    _clear_log_env(monkeypatch)
    log_file = tmp_path / "q.log"
    _write_log(log_file, [
        {"ts": "2020-01-01T00:00:00+00:00", "kind": "ask", "question": "old", "corpus": "/g.json"},
        {"ts": "2026-06-01T00:00:00+00:00", "kind": "ask", "question": "new", "corpus": "/g.json"},
    ])
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(log_file))

    _run(monkeypatch, ["sprawl", "usage", "--since", "2025-01-01", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["total_lookups"] == 1


def test_usage_cli_invalid_since_errors(monkeypatch, tmp_path, capsys):
    _clear_log_env(monkeypatch)
    monkeypatch.setenv("SPRAWL_QUERY_LOG", str(tmp_path / "q.log"))
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, ["sprawl", "usage", "--since", "not-a-date"])
    assert exc.value.code == 1
    assert "ISO 8601" in capsys.readouterr().err
