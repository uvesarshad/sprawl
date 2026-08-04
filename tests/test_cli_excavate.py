"""`graphify excavate` CLI dispatch (PRD M2.2, task T2.9).

Wires two independently-tested modules together — graphify.excavate's
deterministic churn/scar/summary pre-pass (T2.5, tests/test_excavate.py /
tests/test_deterministic_enrichment.py) and graphify.distill's opt-in LLM
distiller (T2.6-T2.8, tests/test_distill.py) — so these tests are deliberately
about the *wiring*, not re-proving either module's own behavior:

* ``--no-llm`` really runs zero LLM code (asserted by making the LLM entry
  points raise if called, not just by checking output).
* ``--limit`` really caps how many nodes get processed, end to end.
* ``--github`` fails loudly before touching git or a backend at all.
* ``--backend`` reaches ``distill()`` unchanged.
* a small real git repo, excavated with ``--no-llm``, produces real
  enrichment fields in ``graph.json`` (fast/deterministic/CI-safe: no network,
  no LLM, matching what the smoke test in the task brief asks for).
* progress is printed somewhere during a multi-node run.

All git repos here are real throwaway repos under ``tmp_path`` — the join key
this whole module exists to test is ``node -> source_file -> git log``, so a
mocked bundle would not exercise the CLI's own harvesting/candidate-selection
code at all.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import networkx as nx
import pytest
from networkx.readwrite import json_graph

import graphify.__main__ as mainmod

GRAPHIFY_OUT = "graphify-out"


# ── repo + graph fixtures ────────────────────────────────────────────────────


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _make_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "Test")
    return root


def _commit(root: Path, message: str, files: dict[str, str]) -> None:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)


def _file_node(node_id: str, source_file: str) -> dict:
    """A file-hub node in the AST extractor's shape (T2.2's ``file_node``)."""
    return {
        "id": node_id,
        "label": source_file.rsplit("/", 1)[-1],
        "file_type": "code",
        "source_file": source_file,
        "source_location": "L1",
    }


def _write_graph(root: Path, nodes: list[dict]) -> Path:
    """Write ``<root>/graphify-out/graph.json`` from a list of node dicts."""
    G = nx.DiGraph()
    for node in nodes:
        G.add_node(node["id"], **{k: v for k, v in node.items() if k != "id"})
    out_dir = root / GRAPHIFY_OUT
    out_dir.mkdir(parents=True, exist_ok=True)
    graph_path = out_dir / "graph.json"
    graph_path.write_text(
        json.dumps(json_graph.node_link_data(G, edges="links")), encoding="utf-8"
    )
    return graph_path


def _repo_with_n_files(root: Path, n: int) -> tuple[Path, list[dict], Path]:
    """A real git repo with *n* committed, distinctly-authored files.

    Each file carries a real module docstring so the deterministic summarizer
    (T2.5) has something to say, and its own commit so the harvester has real
    history to walk.
    """
    _make_repo(root)
    nodes = []
    for i in range(n):
        rel = f"mod_{i}.py"
        _commit(
            root,
            f"feat: add mod_{i}",
            {rel: f'"""Module {i} does the {i}-th thing."""\n\ndef run():\n    pass\n'},
        )
        nodes.append(_file_node(f"n{i}", rel))
    graph_path = _write_graph(root, nodes)
    return root, nodes, graph_path


def _run(monkeypatch, argv):
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv", argv)
    mainmod.main()


def _load_nodes(graph_path: Path) -> dict[str, dict]:
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    return {n["id"]: n for n in data["nodes"]}


# ── --no-llm skips the distill pass entirely ─────────────────────────────────


def test_no_llm_skips_the_distill_pass(monkeypatch, tmp_path):
    root, nodes, graph_path = _repo_with_n_files(tmp_path / "repo", 1)

    def _boom(*args, **kwargs):
        raise AssertionError("distill() must never be called under --no-llm")

    def _boom_resolve(*args, **kwargs):
        raise AssertionError("resolve_backend() must never be called under --no-llm")

    monkeypatch.setattr("graphify.distill.distill", _boom)
    monkeypatch.setattr("graphify.distill.resolve_backend", _boom_resolve)

    _run(monkeypatch, ["graphify", "excavate", str(root), "--no-llm"])

    out = _load_nodes(graph_path)["n0"]
    assert out.get("churn_score") is not None
    assert out.get("summary")
    assert "why" not in out
    assert "scars" not in out
    assert "generated_by" not in out


def test_no_llm_never_imports_a_backend_credential_path(monkeypatch, tmp_path):
    """Belt-and-suspenders: even graphify.llm.detect_backend must not run."""
    root, nodes, graph_path = _repo_with_n_files(tmp_path / "repo", 1)

    def _boom(*args, **kwargs):
        raise AssertionError("llm.detect_backend() must never run under --no-llm")

    monkeypatch.setattr("graphify.llm.detect_backend", _boom)

    _run(monkeypatch, ["graphify", "excavate", str(root), "--no-llm"])
    assert _load_nodes(graph_path)["n0"].get("churn_score") is not None


# ── --limit caps how many nodes are processed ────────────────────────────────


def test_limit_caps_the_number_of_nodes_enriched(monkeypatch, tmp_path):
    root, nodes, graph_path = _repo_with_n_files(tmp_path / "repo", 3)

    _run(monkeypatch, ["graphify", "excavate", str(root), "--no-llm", "--limit", "2"])

    written = _load_nodes(graph_path)
    enriched = [nid for nid, n in written.items() if "churn_score" in n]
    assert len(enriched) == 2, f"expected exactly 2 enriched nodes, got {enriched}"


def test_limit_also_caps_the_llm_pass(monkeypatch, tmp_path):
    root, nodes, graph_path = _repo_with_n_files(tmp_path / "repo", 3)
    calls = []

    def _fake_distill(node, bundle, *, backend=None, enrichment=None, deterministic_summary=None):
        calls.append(node["id"])

        class _Rec:
            error = None

            @staticmethod
            def to_node_attrs():
                return {}

        return _Rec()

    monkeypatch.setattr("graphify.distill.distill", _fake_distill)

    _run(
        monkeypatch,
        ["graphify", "excavate", str(root), "--backend", "claude-cli", "--limit", "2"],
    )
    assert len(calls) == 2, f"expected distill() called exactly twice, got {calls}"


# ── --github fails loudly, before touching git or a backend ─────────────────


def test_github_flag_errors_clearly_and_exits_nonzero(monkeypatch, tmp_path, capsys):
    root, nodes, graph_path = _repo_with_n_files(tmp_path / "repo", 1)
    before = graph_path.read_bytes()

    def _boom_harvest(*args, **kwargs):
        raise AssertionError("--github must not touch git history at all")

    def _boom_distill(*args, **kwargs):
        raise AssertionError("--github must not invoke the distiller")

    monkeypatch.setattr("graphify.excavate.harvest", _boom_harvest)
    monkeypatch.setattr("graphify.distill.distill", _boom_distill)

    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, ["graphify", "excavate", str(root), "--github"])

    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "--github" in err
    assert "T2.3" in err
    assert "gh auth login" in err
    # graph.json must be byte-identical - the command must bail before any
    # write, not just before a GitHub API call.
    assert graph_path.read_bytes() == before


def test_github_flag_wins_even_combined_with_other_flags(monkeypatch, tmp_path):
    root, nodes, graph_path = _repo_with_n_files(tmp_path / "repo", 1)
    with pytest.raises(SystemExit) as exc:
        _run(
            monkeypatch,
            ["graphify", "excavate", str(root), "--no-llm", "--limit", "1", "--github"],
        )
    assert exc.value.code != 0


# ── --backend is passed through to distill() ─────────────────────────────────


def test_backend_flag_reaches_distill_unchanged(monkeypatch, tmp_path):
    root, nodes, graph_path = _repo_with_n_files(tmp_path / "repo", 1)
    captured = {}

    def _fake_distill(node, bundle, *, backend=None, enrichment=None, deterministic_summary=None):
        captured["backend"] = backend

        class _Rec:
            error = None

            @staticmethod
            def to_node_attrs():
                return {}

        return _Rec()

    monkeypatch.setattr("graphify.distill.distill", _fake_distill)

    _run(monkeypatch, ["graphify", "excavate", str(root), "--backend", "codex-cli"])

    assert captured.get("backend") == "codex-cli"


def test_unknown_backend_fails_fast_before_the_deterministic_pass(monkeypatch, tmp_path, capsys):
    root, nodes, graph_path = _repo_with_n_files(tmp_path / "repo", 1)
    before = graph_path.read_bytes()

    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, ["graphify", "excavate", str(root), "--backend", "not-a-real-backend"])

    assert exc.value.code != 0
    # Fails before any write: the deterministic pass never ran either.
    assert graph_path.read_bytes() == before


# ── end-to-end smoke test: --no-llm --limit 5 on a real repo ────────────────


def test_end_to_end_no_llm_limit_5_produces_real_enrichment(monkeypatch, tmp_path):
    root, nodes, graph_path = _repo_with_n_files(tmp_path / "repo", 7)

    _run(monkeypatch, ["graphify", "excavate", str(root), "--no-llm", "--limit", "5"])

    written = _load_nodes(graph_path)
    enriched = {nid: n for nid, n in written.items() if "churn_score" in n}
    assert len(enriched) == 5

    sample = next(iter(enriched.values()))
    assert isinstance(sample["churn_score"], float)
    assert 0.0 <= sample["churn_score"] <= 1.0
    assert isinstance(sample["scar_count"], int)
    assert isinstance(sample["summary"], str) and sample["summary"]
    # No LLM fields anywhere - --no-llm is a hard guarantee, not a default.
    assert all("why" not in n and "generated_by" not in n for n in written.values())


# ── progress output ───────────────────────────────────────────────────────────


def test_progress_is_printed_during_a_multi_node_run(monkeypatch, tmp_path, capsys):
    root, nodes, graph_path = _repo_with_n_files(tmp_path / "repo", 4)

    _run(monkeypatch, ["graphify", "excavate", str(root), "--no-llm"])

    err = capsys.readouterr().err
    assert "excavate" in err.lower()
    # At least one per-node progress line, not just a start/summary banner.
    assert "1/4" in err or "1/4:" in err


# ── path defaulting / missing-graph error ────────────────────────────────────


def test_missing_graph_json_gives_a_clear_error_not_a_traceback(monkeypatch, tmp_path, capsys):
    empty_repo = tmp_path / "no-graph"
    _make_repo(empty_repo)

    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, ["graphify", "excavate", str(empty_repo), "--no-llm"])

    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "graph not found" in err
    assert "extract" in err
