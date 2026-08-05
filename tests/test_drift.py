"""Intent-drift detection (PRD M4, tasks T4.1-T4.4).

Every repo here is a **real throwaway git repo** under ``tmp_path``, for the
same reason ``tests/test_cli_excavate.py`` uses one: the whole module is a join
between a node's ``excavated_at_commit`` and what ``git diff`` says about its
file since, and a mocked bundle would exercise none of that.

The LLM half is the one thing that is *not* real here. ``refresh()`` takes the
distiller as an injectable callable exactly as ``distill(call=...)`` does, so
the two verdicts it can reach — "the fresh record engages with the change, so
refresh the intent" and "it does not, so flag ``drift: possible``" — are driven
deterministically rather than by whatever a model happens to say today. The
live-backend behaviour was verified out of band against ``claude-cli``.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import networkx as nx
import pytest
from networkx.readwrite import json_graph

import graphify.__main__ as mainmod
from graphify import drift as drift_mod

GRAPHIFY_OUT = "graphify-out"


# ── fixtures ─────────────────────────────────────────────────────────────────


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout


def _make_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "Test")
    return root


def _commit(root: Path, message: str, files: dict) -> str:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)
    return _git(root, "rev-parse", "HEAD").strip()


def _file_node(node_id: str, source_file: str, **extra) -> dict:
    node = {
        "id": node_id,
        "label": source_file.rsplit("/", 1)[-1],
        "file_type": "code",
        "source_file": source_file,
        "source_location": "L1",
    }
    node.update(extra)
    return node


def _write_graph(root: Path, nodes: list) -> Path:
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


def _load_nodes(graph_path: Path) -> dict:
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    return {n["id"]: n for n in data["nodes"]}


def _run_cli(monkeypatch, argv):
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv", argv)
    mainmod.main()


_ORIGINAL = '''"""Rate limiter."""

CAPACITY = 100


def allow(bucket, cost=1):
    if bucket["tokens"] >= cost:
        bucket["tokens"] -= cost
        return True
    return False
'''

#: A genuine behaviour change: the charge is now weighted and the ceiling is
#: per-bucket. 5+ changed lines, so it is material under the default threshold.
_CHANGED = '''"""Rate limiter."""

CAPACITY = 100
BURST_MULTIPLIER = 3


def ceiling_for(bucket):
    if bucket.get("trusted"):
        return CAPACITY * BURST_MULTIPLIER
    return CAPACITY


def allow(bucket, cost=1):
    charge = cost * bucket.get("weight", 1)
    if bucket["tokens"] >= charge:
        bucket["tokens"] -= charge
        return True
    return False
'''


def _repo_with_excavated_node(root: Path):
    """A repo whose ``mod.py`` node carries a real ``excavated_at_commit``.

    Returns ``(root, graph_path, excavated_sha)``. A second, untouched file
    (``other.py``) is always present so "only the changed node moves" is
    testable rather than vacuous.
    """
    _make_repo(root)
    _commit(root, "feat: add other", {"other.py": '"""Other."""\n\ndef go():\n    pass\n'})
    sha = _commit(root, "feat: add rate limiter", {"mod.py": _ORIGINAL})
    other_sha = _git(root, "log", "-1", "--format=%H", "--", "other.py").strip()
    nodes = [
        _file_node(
            "mod",
            "mod.py",
            why="Introduced to cap request throughput with a token bucket.",
            gotchas=["allow() charges a flat cost per request."],
            generated_by="excavation-llm",
            summary_version=1,
            source_confidence="INFERRED",
            excavated_at_commit=sha,
        ),
        _file_node(
            "other",
            "other.py",
            why="A second module nothing in these tests touches.",
            generated_by="excavation-llm",
            summary_version=1,
            source_confidence="INFERRED",
            excavated_at_commit=other_sha,
        ),
    ]
    return root, _write_graph(root, nodes), sha


def _change_mod(root: Path) -> str:
    return _commit(root, "chore: tidy", {"mod.py": _CHANGED})


def _pairs(graph_path: Path):
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    return data, drift_mod.node_pairs(data)


# ── the deterministic stage ──────────────────────────────────────────────────


def test_material_change_since_excavation_is_flagged_stale(tmp_path):
    root, graph_path, sha = _repo_with_excavated_node(tmp_path / "repo")
    _change_mod(root)

    _data, pairs = _pairs(graph_path)
    report = drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled())

    assert [f.node_id for f in report.findings] == ["mod"]
    finding = report.findings[0]
    assert finding.status == drift_mod.STATUS_STALE
    assert finding.changed_lines >= drift_mod.MATERIAL_DIFF_LINES
    assert finding.excavated_at_commit == sha
    # The untouched sibling is not flagged and carries no drift key at all.
    by_id = {nid: attrs for nid, attrs in pairs}
    assert drift_mod.DRIFT_FIELD not in by_id["other"]
    assert by_id["mod"][drift_mod.DRIFT_FIELD]["status"] == drift_mod.STATUS_STALE


def test_a_sub_threshold_change_is_not_material(tmp_path):
    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    # One line's content replaced == 2 changed lines, under the default 5.
    _commit(root, "chore: rename a constant", {"mod.py": _ORIGINAL.replace("CAPACITY = 100", "CAPACITY = 250")})

    _data, pairs = _pairs(graph_path)
    report = drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled())
    assert report.findings == []

    # ...but it IS material once the threshold is lowered, proving the knob is
    # the thing deciding and not some other filter.
    _d2, pairs2 = _pairs(graph_path)
    lowered = drift_mod.analyze(
        pairs2, root, cache=drift_mod.DriftCache.disabled(), material_lines=1
    )
    assert [f.node_id for f in lowered.findings] == ["mod"]


def test_whitespace_only_change_is_never_material(tmp_path):
    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    reindented = _ORIGINAL.replace("    ", "        ").replace("\n\n", "\n\n\n")
    _commit(root, "style: reindent", {"mod.py": reindented})

    _data, pairs = _pairs(graph_path)
    # Even at the most sensitive possible threshold, `-w --ignore-blank-lines`
    # has already zeroed this out.
    report = drift_mod.analyze(
        pairs, root, cache=drift_mod.DriftCache.disabled(), material_lines=1
    )
    assert report.findings == []


def test_node_without_excavated_intent_is_never_considered(tmp_path):
    root = _make_repo(tmp_path / "repo")
    _commit(root, "feat: add", {"mod.py": _ORIGINAL})
    graph_path = _write_graph(root, [_file_node("mod", "mod.py")])
    _data, pairs = _pairs(graph_path)

    report = drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled())
    assert report.findings == []
    assert report.stats.eligible == 0


def test_an_unknown_anchor_sha_is_reported_undiffable_not_flagged(tmp_path):
    """A shallow clone / rewritten history must not light up the whole graph."""
    root = _make_repo(tmp_path / "repo")
    _commit(root, "feat: add", {"mod.py": _ORIGINAL})
    graph_path = _write_graph(
        root,
        [_file_node("mod", "mod.py", why="w", excavated_at_commit="a" * 40)],
    )
    _data, pairs = _pairs(graph_path)

    report = drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled())
    assert report.findings == []
    assert report.stats.undiffable == 1


def test_a_resolved_flag_is_cleared_from_the_node(tmp_path):
    root, graph_path, sha = _repo_with_excavated_node(tmp_path / "repo")
    _change_mod(root)
    _data, pairs = _pairs(graph_path)
    drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled())
    by_id = {nid: attrs for nid, attrs in pairs}
    assert drift_mod.DRIFT_FIELD in by_id["mod"]

    # Someone re-excavates: the anchor advances to HEAD, so nothing has moved.
    by_id["mod"]["excavated_at_commit"] = _git(root, "rev-parse", "HEAD").strip()
    report = drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled())
    assert report.findings == []
    assert drift_mod.DRIFT_FIELD not in by_id["mod"]
    assert report.stats.cleared == 1


# ── near-zero cost for unchanged nodes (T4.4, decision D3) ───────────────────


def test_unchanged_nodes_cost_nothing_after_the_first_pass(tmp_path, monkeypatch):
    """The moat: an unchanged node must not reach a single git subprocess.

    Asserted on call counts rather than wall clock — the point is *which work
    is skipped*, and a timing assertion would be flaky in CI (the PRD's own
    cost claim is measured separately, out of band).
    """
    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    _change_mod(root)
    cache = drift_mod.DriftCache.load(root)

    calls: list = []
    real_run_git = drift_mod._run_git

    def _counting(args, repo_root, **kwargs):
        calls.append(list(args)[:2])
        return real_run_git(args, repo_root, **kwargs)

    monkeypatch.setattr(drift_mod, "_run_git", _counting)

    _data, pairs = _pairs(graph_path)
    first = drift_mod.analyze(pairs, root, cache=cache)
    assert first.stats.cache_hits == 0      # cold cache: everything measured
    assert first.stats.diffed == 2          # one `git diff` per eligible node
    first_calls = list(calls)
    assert ["log", "--no-merges"] in first_calls        # ONE repo-wide walk...
    assert sum(1 for c in first_calls if c[0] == "log") == 1  # ...not one per node
    assert sum(1 for c in first_calls if c[0] == "diff") == 2

    # Second pass, nothing touched in between.
    calls.clear()
    cache = drift_mod.DriftCache.load(root)
    _data2, pairs2 = _pairs(graph_path)
    second = drift_mod.analyze(pairs2, root, cache=cache)

    assert second.stats.cache_hits == 2     # every eligible node served warm
    assert second.stats.diffed == 0         # no `git diff` at all
    # ...and no repo-wide history walk either: HEAD has not moved, so the only
    # git invocation left in the whole pass is a single `rev-parse HEAD`.
    assert [c[0] for c in calls] == ["rev-parse"]
    # The verdict is identical either way — the cache is an optimisation, not a
    # second source of truth.
    assert [f.node_id for f in second.findings] == [f.node_id for f in first.findings]


def test_a_moved_head_reuses_the_verdict_for_files_that_did_not_move(tmp_path, monkeypatch):
    """A commit elsewhere invalidates the history walk, not every node's verdict."""
    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    cache = drift_mod.DriftCache.load(root)
    _data, pairs = _pairs(graph_path)
    drift_mod.analyze(pairs, root, cache=cache)

    _commit(root, "docs: unrelated", {"README.md": "# hi\n"})

    calls: list = []
    real_run_git = drift_mod._run_git
    monkeypatch.setattr(
        drift_mod,
        "_run_git",
        lambda args, repo_root, **kw: (calls.append(list(args)[:1]), real_run_git(args, repo_root, **kw))[1],
    )
    cache = drift_mod.DriftCache.load(root)
    _d2, pairs2 = _pairs(graph_path)
    report = drift_mod.analyze(pairs2, root, cache=cache)

    assert report.findings == []
    assert report.stats.cache_hits == 2       # both nodes still served warm
    assert sum(1 for c in calls if c[0] == "diff") == 0
    assert ["log"] in calls                   # the walk DID re-run: HEAD moved


def test_an_uncommitted_edit_invalidates_the_signature(tmp_path):
    """Content hash, not just history hash — a dirty tree is a real difference."""
    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    cache = drift_mod.DriftCache.load(root)
    _data, pairs = _pairs(graph_path)
    assert drift_mod.analyze(pairs, root, cache=cache).findings == []

    (root / "mod.py").write_text(_CHANGED, encoding="utf-8")  # not committed

    cache = drift_mod.DriftCache.load(root)
    _d2, pairs2 = _pairs(graph_path)
    report = drift_mod.analyze(pairs2, root, cache=cache)
    assert [f.node_id for f in report.findings] == ["mod"]


def test_changing_the_threshold_invalidates_cached_verdicts(tmp_path):
    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    _commit(root, "chore: bump", {"mod.py": _ORIGINAL.replace("CAPACITY = 100", "CAPACITY = 250")})
    cache = drift_mod.DriftCache.load(root)
    _data, pairs = _pairs(graph_path)
    assert drift_mod.analyze(pairs, root, cache=cache).findings == []

    cache = drift_mod.DriftCache.load(root)
    _d2, pairs2 = _pairs(graph_path)
    report = drift_mod.analyze(pairs2, root, cache=cache, material_lines=1)
    assert [f.node_id for f in report.findings] == ["mod"]


def test_a_corrupt_cache_is_a_miss_not_an_exception(tmp_path):
    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    cache = drift_mod.DriftCache.load(root)
    _data, pairs = _pairs(graph_path)
    drift_mod.analyze(pairs, root, cache=cache)
    assert cache.path is not None and cache.path.exists()
    cache.path.write_text("{not json", encoding="utf-8")

    reloaded = drift_mod.DriftCache.load(root)
    assert reloaded.nodes == {}
    _d2, pairs2 = _pairs(graph_path)
    assert drift_mod.analyze(pairs2, root, cache=reloaded).findings == []


# ── deprecated.replacement validation (reflect.py's dead-node rule) ──────────


def test_dangling_deprecated_replacement_is_detected(tmp_path):
    root = _make_repo(tmp_path / "repo")
    _commit(root, "feat: add", {"old.py": _ORIGINAL, "new.py": _ORIGINAL})
    graph_path = _write_graph(
        root,
        [
            _file_node(
                "old",
                "old.py",
                deprecated={"is": True, "replacement": "vanished.py", "since": "v2"},
            ),
            _file_node("new", "new.py"),
        ],
    )
    _data, pairs = _pairs(graph_path)
    report = drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled())

    assert [f.node_id for f in report.findings] == ["old"]
    finding = report.findings[0]
    assert finding.status == drift_mod.STATUS_REPLACEMENT_MISSING
    assert "vanished.py" in finding.reason
    by_id = {nid: attrs for nid, attrs in pairs}
    assert by_id["old"][drift_mod.DRIFT_FIELD]["replacement_missing"] is True


def test_a_replacement_that_still_exists_is_not_flagged(tmp_path):
    root = _make_repo(tmp_path / "repo")
    _commit(root, "feat: add", {"old.py": _ORIGINAL, "new.py": _ORIGINAL})
    graph_path = _write_graph(
        root,
        [
            _file_node(
                "old",
                "old.py",
                deprecated={"is": True, "replacement": "new.py", "since": "v2"},
            ),
            _file_node("new", "new.py"),
        ],
    )
    _data, pairs = _pairs(graph_path)
    assert drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled()).findings == []


def test_prose_replacements_are_left_alone(tmp_path):
    """`reflect.py`'s rule matched against a model-authored free-text field.

    "the new pipeline in the worker service" is not a claim about a node id;
    flagging it would make the section noise, so only reference-shaped values
    are checked at all.
    """
    root = _make_repo(tmp_path / "repo")
    _commit(root, "feat: add", {"old.py": _ORIGINAL})
    graph_path = _write_graph(
        root,
        [
            _file_node(
                "old",
                "old.py",
                deprecated={
                    "is": True,
                    "replacement": "the new pipeline in the worker service",
                    "since": None,
                },
            )
        ],
    )
    _data, pairs = _pairs(graph_path)
    assert drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled()).findings == []


def test_a_replacement_matching_a_label_rather_than_an_id_survives(tmp_path):
    """The specific mistake ``reflect.py`` documents: indexing ids only."""
    root = _make_repo(tmp_path / "repo")
    _commit(root, "feat: add", {"old.py": _ORIGINAL, "pkg/new.py": _ORIGINAL})
    graph_path = _write_graph(
        root,
        [
            _file_node(
                "old",
                "old.py",
                deprecated={"is": True, "replacement": "new.py", "since": None},
            ),
            # id is nothing like the replacement text; only its label/basename matches.
            _file_node("node_7f3a", "pkg/new.py"),
        ],
    )
    _data, pairs = _pairs(graph_path)
    assert drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled()).findings == []


def test_deprecated_false_is_never_checked(tmp_path):
    root = _make_repo(tmp_path / "repo")
    _commit(root, "feat: add", {"old.py": _ORIGINAL})
    graph_path = _write_graph(
        root,
        [_file_node("old", "old.py", deprecated={"is": False, "replacement": "gone.py", "since": None})],
    )
    _data, pairs = _pairs(graph_path)
    assert drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled()).findings == []


# ── the expensive stage: refresh / drift: possible ──────────────────────────


class _FakeRecord:
    def __init__(self, attrs):
        self._attrs = attrs

    def to_node_attrs(self):
        return dict(self._attrs)


def _distiller(attrs_out):
    """A stand-in for ``distill.distill`` returning a fixed record."""
    calls: list = []

    def _call(node, bundle, **kwargs):
        calls.append(str(node.get("id") or ""))
        return _FakeRecord(attrs_out)

    _call.calls = calls
    return _call


def test_intent_that_ignores_the_change_is_tagged_drift_possible(tmp_path):
    root, graph_path, sha = _repo_with_excavated_node(tmp_path / "repo")
    _change_mod(root)
    _data, pairs = _pairs(graph_path)
    report = drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled())
    assert report.stale_ids == ["mod"]

    # The model restates the old story in new words and names none of the
    # distinctive identifiers the change introduced (`BURST_MULTIPLIER`,
    # `ceiling_for`), nor cites any commit newer than the anchor.
    distiller = _distiller(
        {
            "why": "Exists to cap how much throughput a caller gets, via a token bucket.",
            "gotchas": ["One unit is deducted from the bucket per request."],
            "generated_by": "excavation-llm",
            "summary_version": 1,
            "source_confidence": "INFERRED",
        }
    )
    stats = drift_mod.refresh(
        pairs, root, report.stale_ids, distill_fn=distiller, call=lambda *a, **k: "{}"
    )

    assert stats.flagged == 1 and stats.refreshed == 0
    by_id = {nid: attrs for nid, attrs in pairs}
    flagged = by_id["mod"]
    assert flagged[drift_mod.DRIFT_FIELD]["status"] == drift_mod.STATUS_POSSIBLE
    # The stored prose is KEPT — it is stale, not wrong, and a paraphrase of
    # itself would lose the citations.
    assert flagged["why"].startswith("Introduced to cap request throughput")
    # ...and the anchor advances, so the cheap stage stops re-queueing a node
    # that has already been checked.
    assert flagged["excavated_at_commit"] != sha


def test_intent_that_accounts_for_the_change_is_refreshed_and_unflagged(tmp_path):
    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    _change_mod(root)
    _data, pairs = _pairs(graph_path)
    report = drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled())

    distiller = _distiller(
        {
            "why": "Caps throughput per caller with a token bucket.",
            "gotchas": [
                "allow() charges cost * bucket weight, and ceiling_for() lets a "
                "trusted bucket hold BURST_MULTIPLIER x CAPACITY."
            ],
            "generated_by": "excavation-llm",
            "summary_version": 1,
            "source_confidence": "INFERRED",
        }
    )
    stats = drift_mod.refresh(
        pairs, root, report.stale_ids, distill_fn=distiller, call=lambda *a, **k: "{}"
    )

    assert stats.refreshed == 1 and stats.flagged == 0
    by_id = {nid: attrs for nid, attrs in pairs}
    assert drift_mod.DRIFT_FIELD not in by_id["mod"]
    assert by_id["mod"]["why"] == "Caps throughput per caller with a token bucket."


def test_a_record_citing_a_post_excavation_commit_counts_as_engaged(tmp_path):
    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    new_sha = _change_mod(root)
    _data, pairs = _pairs(graph_path)
    report = drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled())

    # No shared vocabulary with the change at all, but a real citation to the
    # commit that made it — the stronger of the two signals.
    distiller = _distiller(
        {
            "why": "Caps request throughput.",
            "scars": [{"desc": "Reworked the charging model.", "commit": new_sha}],
            "generated_by": "excavation-llm",
            "summary_version": 1,
            "source_confidence": "INFERRED",
        }
    )
    stats = drift_mod.refresh(
        pairs, root, report.stale_ids, distill_fn=distiller, call=lambda *a, **k: "{}"
    )
    assert stats.refreshed == 1 and stats.flagged == 0


def test_refresh_touches_only_the_flagged_nodes(tmp_path):
    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    _change_mod(root)
    _data, pairs = _pairs(graph_path)
    report = drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled())

    distiller = _distiller({"why": "unchanged story", "generated_by": "excavation-llm",
                            "summary_version": 1, "source_confidence": "INFERRED"})
    drift_mod.refresh(pairs, root, report.stale_ids, distill_fn=distiller,
                      call=lambda *a, **k: "{}")

    # One LLM call, for the one node whose code moved. `other` is untouched.
    assert distiller.calls == ["mod"]
    by_id = {nid: attrs for nid, attrs in pairs}
    assert by_id["other"]["why"] == "A second module nothing in these tests touches."


def test_a_node_with_no_baseline_intent_is_skipped_not_flagged(tmp_path):
    """"Unchanged" would be vacuously true with nothing to compare against."""
    root = _make_repo(tmp_path / "repo")
    sha = _commit(root, "feat: add", {"mod.py": _ORIGINAL})
    graph_path = _write_graph(root, [_file_node("mod", "mod.py", excavated_at_commit=sha)])
    _commit(root, "chore: tidy", {"mod.py": _CHANGED})
    _data, pairs = _pairs(graph_path)

    distiller = _distiller({"why": "anything"})
    stats = drift_mod.refresh(pairs, root, ["mod"], distill_fn=distiller,
                              call=lambda *a, **k: "{}")
    assert stats.skipped == 1 and stats.flagged == 0
    assert distiller.calls == []


def test_text_similarity_alone_does_not_separate_changed_from_unchanged():
    """Pins the measurement that killed the obvious implementation.

    Two renderings of the *same* finding — what a re-distill of a byte-identical
    file actually produces — overlap in only a fraction of their content words.
    If the verdict were a similarity threshold, this pair would have to score
    above it while a genuinely-changed file scored below, and it does not: the
    number here is in the same range a real changed file produced against a live
    backend (0.26 vs 0.31 measured). Hence
    :func:`drift.record_engages_with_change`.
    """
    before = ("Introduced as the auth piece of an initial API skeleton, providing "
              "basic session-token verification against a store.")
    after = ("Created as the auth check for an initial API skeleton alongside rate "
             "limiting, verifying session tokens against a store.")
    assert drift_mod.intent_similarity(before, after) < 0.6


def test_changed_identifiers_reports_what_the_change_introduced(tmp_path):
    root, _graph_path, sha = _repo_with_excavated_node(tmp_path / "repo")
    _change_mod(root)
    idents = drift_mod.changed_identifiers(root, "mod.py", sha)
    assert "burst_multiplier" in idents
    assert "ceiling_for" in idents
    # Present before the change too, so not "introduced".
    assert "bucket" not in idents


def test_no_evidence_available_is_never_reported_as_drift():
    """Absence of evidence must not become evidence of absence."""
    assert drift_mod.record_engages_with_change({"why": "x"}, set(), set()) is True


# ── the CLI (T4.3) ───────────────────────────────────────────────────────────


def test_cli_drift_lists_flagged_nodes(tmp_path, monkeypatch, capsys):
    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    _change_mod(root)

    _run_cli(monkeypatch, ["graphify", "drift", str(root)])
    out = capsys.readouterr().out

    assert "Intent drift in" in out
    assert "mod.py" in out
    assert "other.py" not in out
    assert "--fix" in out
    # ...and the verdict was persisted additively.
    nodes = _load_nodes(graph_path)
    assert nodes["mod"]["drift"]["status"] == "stale"
    assert "drift" not in nodes["other"]


def test_cli_drift_json_is_machine_readable(tmp_path, monkeypatch, capsys):
    root, _graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    _change_mod(root)

    with pytest.raises(SystemExit) as exc:
        _run_cli(monkeypatch, ["graphify", "drift", str(root), "--json"])
    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert [f["node_id"] for f in payload["findings"]] == ["mod"]
    assert payload["stats"]["eligible"] == 2


def test_cli_drift_no_write_leaves_the_graph_untouched(tmp_path, monkeypatch, capsys):
    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    _change_mod(root)
    before = graph_path.read_bytes()

    _run_cli(monkeypatch, ["graphify", "drift", str(root), "--no-write"])
    capsys.readouterr()
    assert graph_path.read_bytes() == before


def test_cli_drift_reports_a_clean_graph(tmp_path, monkeypatch, capsys):
    root, _graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    with pytest.raises(SystemExit) as exc:
        _run_cli(monkeypatch, ["graphify", "drift", str(root)])
    assert exc.value.code == 0
    assert "No intent drift detected" in capsys.readouterr().out


def test_cli_drift_fix_re_excavates_only_the_flagged_nodes(tmp_path, monkeypatch, capsys):
    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    _change_mod(root)

    seen: list = []

    def _fake_distill(node, bundle, **kwargs):
        seen.append(str(node.get("id") or ""))
        return _FakeRecord(
            {
                "why": "Now charges cost * weight, with ceiling_for() honouring "
                       "BURST_MULTIPLIER for trusted buckets.",
                "generated_by": "excavation-llm",
                "summary_version": 1,
                "source_confidence": "INFERRED",
            }
        )

    monkeypatch.setattr("graphify.distill.distill", _fake_distill)
    monkeypatch.setattr("graphify.distill.resolve_backend", lambda *a, **k: "fake")

    with pytest.raises(SystemExit) as exc:
        _run_cli(monkeypatch, ["graphify", "drift", str(root), "--fix"])
    assert exc.value.code == 0
    capsys.readouterr()

    # Exactly the flagged node was re-excavated — not the graph, not a rebuild.
    assert seen == ["mod"]
    nodes = _load_nodes(graph_path)
    assert "drift" not in nodes["mod"]
    assert nodes["mod"]["why"].startswith("Now charges cost * weight")
    assert nodes["other"]["why"] == "A second module nothing in these tests touches."


def test_cli_drift_fix_limit_caps_re_excavation(tmp_path, monkeypatch, capsys):
    root = _make_repo(tmp_path / "repo")
    nodes = []
    for i in range(3):
        sha = _commit(root, f"feat: add m{i}", {f"m{i}.py": _ORIGINAL})
        nodes.append(_file_node(f"n{i}", f"m{i}.py", why=f"module {i} intent",
                                excavated_at_commit=sha))
    _write_graph(root, nodes)
    for i in range(3):
        _commit(root, f"chore: tidy m{i}", {f"m{i}.py": _CHANGED})

    seen: list = []
    monkeypatch.setattr(
        "graphify.distill.distill",
        lambda node, bundle, **kw: (seen.append(node["id"]), _FakeRecord({"why": "x"}))[1],
    )
    monkeypatch.setattr("graphify.distill.resolve_backend", lambda *a, **k: "fake")

    _run_cli(monkeypatch, ["graphify", "drift", str(root), "--fix", "--limit", "2"])
    capsys.readouterr()
    assert len(seen) == 2


def test_cli_drift_fix_without_a_backend_fails_before_writing(tmp_path, monkeypatch, capsys):
    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    _change_mod(root)
    before = graph_path.read_bytes()

    from graphify.distill import NoBackendAvailable

    def _no_backend(*a, **k):
        raise NoBackendAvailable("no backend here")

    monkeypatch.setattr("graphify.distill.resolve_backend", _no_backend)
    with pytest.raises(SystemExit) as exc:
        _run_cli(monkeypatch, ["graphify", "drift", str(root), "--fix"])
    assert exc.value.code == 1
    assert graph_path.read_bytes() == before
    assert "no backend here" in capsys.readouterr().err


def test_cli_drift_needs_no_backend_without_fix(tmp_path, monkeypatch, capsys):
    root, _graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    _change_mod(root)

    def _boom(*a, **k):
        raise AssertionError("a plain `graphify drift` must never resolve a backend")

    monkeypatch.setattr("graphify.distill.resolve_backend", _boom)
    monkeypatch.setattr("graphify.distill.distill", _boom)
    _run_cli(monkeypatch, ["graphify", "drift", str(root)])
    assert "mod.py" in capsys.readouterr().out


def test_cli_drift_hook_toggle_writes_and_removes_the_marker(tmp_path, monkeypatch, capsys):
    from graphify.watch import DRIFT_HOOK_MARKER

    root, _graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    marker = root / GRAPHIFY_OUT / DRIFT_HOOK_MARKER

    with pytest.raises(SystemExit):
        _run_cli(monkeypatch, ["graphify", "drift", str(root), "--hook", "on"])
    capsys.readouterr()
    assert marker.exists()

    with pytest.raises(SystemExit):
        _run_cli(monkeypatch, ["graphify", "drift", str(root), "--hook", "off"])
    capsys.readouterr()
    assert not marker.exists()


def test_cli_drift_errors_without_a_graph(tmp_path, monkeypatch, capsys):
    root = _make_repo(tmp_path / "repo")
    with pytest.raises(SystemExit) as exc:
        _run_cli(monkeypatch, ["graphify", "drift", str(root)])
    assert exc.value.code == 1
    assert "graph not found" in capsys.readouterr().err


# ── GRAPH_REPORT.md (T4.2) ───────────────────────────────────────────────────


def _minimal_report(drift=None) -> str:
    from graphify.report import generate

    G = nx.DiGraph()
    G.add_node("a", label="a.py", file_type="code", source_file="a.py")
    G.add_node("b", label="b.py", file_type="code", source_file="b.py")
    G.add_edge("a", "b", relation="imports", confidence="EXTRACTED", source_file="a.py")
    return generate(
        G,
        {0: ["a", "b"]},
        {0: 1.0},
        {0: "Core"},
        [],
        [],
        {"total_files": 2, "total_words": 10},
        {"input": 0, "output": 0},
        "repo",
        drift=drift,
    )


def test_report_renders_the_intent_drift_section():
    findings = [
        drift_mod.DriftFinding(
            node_id="a", label="a.py", source_file="a.py",
            status=drift_mod.STATUS_POSSIBLE,
            reason="re-excavation produced no claim about the 40 line(s) changed",
            changed_lines=40,
        ),
        drift_mod.DriftFinding(
            node_id="b", label="b.py", source_file="b.py",
            status=drift_mod.STATUS_STALE, reason="12 line(s) changed", changed_lines=12,
        ),
    ]
    report = _minimal_report(findings)
    assert "## Intent drift" in report
    assert "2 node(s) whose recorded intent may no longer match the code" in report
    assert "**Intent likely stale**" in report
    assert "**Queued for re-excavation**" in report
    assert "- `a.py` — a.py" in report
    assert "graphify drift --fix" in report


def test_report_omits_the_section_entirely_without_drift_data():
    """A graph nothing has been analysed on must produce the pre-M4 report."""
    assert "Intent drift" not in _minimal_report(None)
    assert _minimal_report(None) == _minimal_report([])


def test_report_accepts_plain_dicts_as_well_as_findings():
    report = _minimal_report(
        [{"node_id": "a", "label": "a.py", "source_file": "a.py", "status": "stale",
          "reason": "moved", "changed_lines": 9}]
    )
    assert "## Intent drift" in report and "- `a.py` — a.py" in report


def test_load_drift_for_report_reads_findings_off_the_graph(tmp_path):
    from graphify.report import load_drift_for_report

    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    assert load_drift_for_report(graph_path) is None

    _change_mod(root)
    data, pairs = _pairs(graph_path)
    drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled())
    graph_path.write_text(json.dumps(data), encoding="utf-8")

    findings = load_drift_for_report(graph_path)
    assert [f.node_id for f in findings] == ["mod"]


# ── the rebuild path (T4.1) ──────────────────────────────────────────────────


def test_rebuild_carries_the_excavated_layer_across_a_re_extraction(tmp_path):
    """Without this, drift is unobservable: the anchor dies with the change.

    A node whose file changed is re-minted by the AST pass, so everything
    ``graphify excavate`` wrote — including ``excavated_at_commit`` — used to be
    dropped on exactly the files a user edits.
    """
    from graphify.watch import _EXCAVATED_CARRY_FIELDS, _rebuild_code

    root = _make_repo(tmp_path / "repo")
    sha = _commit(root, "feat: add", {"mod.py": _ORIGINAL})
    assert _rebuild_code(root, drift=False)

    graph_path = root / GRAPHIFY_OUT / "graph.json"
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    target = next(n for n in data["nodes"] if n.get("source_file", "").endswith("mod.py"))
    target["why"] = "Introduced to cap request throughput."
    target["excavated_at_commit"] = sha
    graph_path.write_text(json.dumps(data), encoding="utf-8")

    _commit(root, "chore: tidy", {"mod.py": _CHANGED})
    assert _rebuild_code(root, drift=False)

    after = _load_nodes(graph_path)[target["id"]]
    assert after["excavated_at_commit"] == sha
    assert after["why"] == "Introduced to cap request throughput."


def test_carry_fields_match_the_modules_that_own_them():
    """The literal list in watch.py must not drift from its source of truth."""
    from graphify.distill import INTENT_FIELDS
    from graphify.excavate import ENRICHMENT_FIELDS
    from graphify.watch import _EXCAVATED_CARRY_FIELDS

    assert set(_EXCAVATED_CARRY_FIELDS) == (
        set(ENRICHMENT_FIELDS) | set(INTENT_FIELDS) | {drift_mod.DRIFT_FIELD}
    )


def test_rebuild_runs_drift_when_enabled_and_writes_the_report_section(tmp_path):
    from graphify.watch import _rebuild_code

    root = _make_repo(tmp_path / "repo")
    _commit(root, "feat: other", {"other.py": '"""Other."""\n\ndef go():\n    pass\n'})
    sha = _commit(root, "feat: add", {"mod.py": _ORIGINAL})
    assert _rebuild_code(root, drift=False)

    graph_path = root / GRAPHIFY_OUT / "graph.json"
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    target = next(n for n in data["nodes"] if n.get("source_file", "").endswith("mod.py"))
    target["why"] = "Introduced to cap request throughput."
    target["excavated_at_commit"] = sha
    graph_path.write_text(json.dumps(data), encoding="utf-8")

    _commit(root, "chore: tidy", {"mod.py": _CHANGED})
    assert _rebuild_code(root, drift=True)

    report = (root / GRAPHIFY_OUT / "GRAPH_REPORT.md").read_text(encoding="utf-8")
    assert "## Intent drift" in report
    assert "mod.py" in report
    assert _load_nodes(graph_path)[target["id"]]["drift"]["status"] == "stale"


def test_rebuild_leaves_the_graph_drift_free_when_not_enabled(tmp_path):
    from graphify.watch import _rebuild_code

    root = _make_repo(tmp_path / "repo")
    sha = _commit(root, "feat: add", {"mod.py": _ORIGINAL})
    assert _rebuild_code(root, drift=False)
    graph_path = root / GRAPHIFY_OUT / "graph.json"
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    target = next(n for n in data["nodes"] if n.get("source_file", "").endswith("mod.py"))
    target["why"] = "Introduced to cap request throughput."
    target["excavated_at_commit"] = sha
    graph_path.write_text(json.dumps(data), encoding="utf-8")

    _commit(root, "chore: tidy", {"mod.py": _CHANGED})
    assert _rebuild_code(root, drift=False)

    assert "Intent drift" not in (root / GRAPHIFY_OUT / "GRAPH_REPORT.md").read_text(encoding="utf-8")
    assert all("drift" not in n for n in json.loads(graph_path.read_text(encoding="utf-8"))["nodes"])


def test_rebuild_reads_the_hook_marker_as_the_opt_in(tmp_path):
    from graphify.watch import DRIFT_HOOK_MARKER, _rebuild_code

    root = _make_repo(tmp_path / "repo")
    sha = _commit(root, "feat: add", {"mod.py": _ORIGINAL})
    assert _rebuild_code(root, drift=False)
    graph_path = root / GRAPHIFY_OUT / "graph.json"
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    target = next(n for n in data["nodes"] if n.get("source_file", "").endswith("mod.py"))
    target["why"] = "Introduced to cap request throughput."
    target["excavated_at_commit"] = sha
    graph_path.write_text(json.dumps(data), encoding="utf-8")
    (root / GRAPHIFY_OUT / DRIFT_HOOK_MARKER).write_text("", encoding="utf-8")

    _commit(root, "chore: tidy", {"mod.py": _CHANGED})
    assert _rebuild_code(root)  # drift=None -> marker decides

    assert _load_nodes(graph_path)[target["id"]]["drift"]["status"] == "stale"


def test_changed_scope_seeds_from_the_changed_files(tmp_path):
    G = nx.DiGraph()
    G.add_node("a", source_file="pkg/a.py")
    G.add_node("b", source_file="pkg/b.py")
    G.add_node("c", source_file="pkg/c.py")
    G.add_edge("b", "a", relation="imports")

    scope = drift_mod.changed_scope(G, ["pkg/a.py"])
    assert "a" in scope        # the changed file itself
    assert "b" in scope        # its dependent, via affected.py
    assert "c" not in scope
    assert drift_mod.changed_scope(G, []) == set()


def test_scope_keeps_a_queued_verdict_for_nodes_it_excludes(tmp_path):
    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    _change_mod(root)
    _data, pairs = _pairs(graph_path)
    drift_mod.analyze(pairs, root, cache=drift_mod.DriftCache.disabled())
    by_id = {nid: attrs for nid, attrs in pairs}
    assert by_id["mod"]["drift"]["status"] == "stale"

    # A later rebuild whose blast radius does not include `mod` must not
    # silently clear the queue entry.
    report = drift_mod.analyze(
        pairs, root, cache=drift_mod.DriftCache.disabled(), scope={"other"}
    )
    assert [f.node_id for f in report.findings] == ["mod"]


# ── viz badge (T4.2), mirroring T1.10's no-op test ──────────────────────────


def _payload(html: str) -> dict:
    import re

    match = re.search(
        r'<script type="application/json" id="graph-data">(.*?)</script>', html, re.S
    )
    return json.loads(match.group(1).replace("<\\/", "</"))


def _viz_graph(with_drift: bool) -> nx.DiGraph:
    G = nx.DiGraph()
    for i in range(6):
        G.add_node(
            f"n{i}", label=f"n{i}.py", file_type="code", source_file=f"n{i}.py",
            source_location="L1", x=float(i), y=float(-i),
        )
    for i in range(5):
        G.add_edge(f"n{i}", f"n{i+1}", relation="imports", confidence="EXTRACTED")
    if with_drift:
        G.nodes["n2"]["drift"] = {"status": "possible", "reason": "stale prose"}
    return G


def test_viz_badge_is_a_true_noop_when_no_node_carries_drift(tmp_path):
    """T1.10's contract, applied to T4.2: absent attr -> zero behaviour change."""
    from graphify.exporters.webgl_html import (
        DRIFT_FIELD, NODE_FIELDS, TILE_FIELDS, _node_drift_values, to_webgl_html,
    )

    G = _viz_graph(with_drift=False)
    assert _node_drift_values(G) is None

    out = tmp_path / "plain.html"
    to_webgl_html(G, {}, str(out))
    html = out.read_text(encoding="utf-8")
    payload = _payload(html)

    # The wire format is byte-identical to the pre-T4.2 tuples — not merely
    # "drift absent from the values".
    assert tuple(payload["fields"]["node"]) == NODE_FIELDS
    assert tuple(payload["fields"]["tile"]) == TILE_FIELDS
    assert DRIFT_FIELD not in payload["fields"]["node"]
    assert payload["meta"]["drift"]["enabled"] is False
    # No toggle in the DOM means driftOverlayOn can never become true.
    assert 'id="drift-toggle"' not in html


def test_viz_badge_ships_exactly_one_extra_column_when_drift_is_present(tmp_path):
    from graphify.exporters.webgl_html import DRIFT_FIELD, to_webgl_html

    plain = tmp_path / "plain.html"
    flagged = tmp_path / "flagged.html"
    to_webgl_html(_viz_graph(with_drift=False), {}, str(plain))
    to_webgl_html(_viz_graph(with_drift=True), {}, str(flagged))

    a = _payload(plain.read_text(encoding="utf-8"))
    b = _payload(flagged.read_text(encoding="utf-8"))

    assert b["fields"]["node"] == a["fields"]["node"] + [DRIFT_FIELD]
    assert b["meta"]["drift"]["enabled"] is True
    assert b["meta"]["drift"]["badge"]
    # Every other column of every node row is untouched.
    assert [row[:-1] for row in b["nodes"]] == a["nodes"]
    codes = {row[0]: row[-1] for row in b["nodes"]}
    assert codes["n2"] == 3 and all(v == 0 for k, v in codes.items() if k != "n2")
    assert 'id="drift-toggle"' in flagged.read_text(encoding="utf-8")


def test_tile_drift_is_the_max_of_member_codes(tmp_path):
    from graphify.exporters.webgl_html import _community_tiles

    nodes = [
        {"id": "a", "community": 0, "x": 0.0, "y": 0.0, "drift": 0},
        {"id": "b", "community": 0, "x": 1.0, "y": 1.0, "drift": 3},
        {"id": "c", "community": 0, "x": 2.0, "y": 2.0, "drift": 1},
    ]
    tiles, _edges, _total = _community_tiles(
        nodes, [], {0: "Core"}, "tile_", drift_enabled=True
    )
    assert tiles[0]["drift"] == 3  # max, not sum (6) and not mean (1.33)


def test_unknown_drift_status_scores_zero_in_the_renderer():
    from graphify.exporters.webgl_html import _drift_code

    assert _drift_code({"status": "possible"}) == 3
    assert _drift_code({"status": "stale"}) == 2
    assert _drift_code({"status": "replacement-missing"}) == 1
    for bogus in (None, "possible", [], {}, {"status": "made-up"}):
        assert _drift_code(bogus) == 0


# ── additivity + validation ──────────────────────────────────────────────────


def test_graph_json_without_drift_serialises_identically(tmp_path):
    """PRD hard rule: additive-only. No analysis run -> byte-identical output."""
    from graphify.export import to_json

    G = _viz_graph(with_drift=False)
    a = tmp_path / "a.json"
    to_json(G, {0: list(G.nodes())}, str(a), force=True, built_at_commit="deadbeef")
    before = a.read_bytes()

    b = tmp_path / "b.json"
    to_json(G, {0: list(G.nodes())}, str(b), force=True, built_at_commit="deadbeef")
    assert b.read_bytes() == before
    assert all("drift" not in n for n in json.loads(before)["nodes"])


def test_to_json_sanitises_and_emits_a_present_drift_field(tmp_path):
    from graphify.export import to_json

    G = _viz_graph(with_drift=True)
    G.nodes["n2"]["drift"] = {
        "status": "STALE",                 # normalised to lowercase
        "reason": "  spaced   out  ",      # whitespace-collapsed
        "changed_lines": 12,
        "checked_at_commit": "ABCDEF1234",  # lowercased
        "bogus": "dropped",
    }
    out = tmp_path / "g.json"
    to_json(G, {0: list(G.nodes())}, str(out), force=True, built_at_commit="deadbeef")
    node = next(n for n in json.loads(out.read_text())["nodes"] if n["id"] == "n2")
    assert node["drift"] == {
        "status": "stale",
        "reason": "spaced out",
        "changed_lines": 12,
        "checked_at_commit": "abcdef1234",
    }


@pytest.mark.parametrize(
    "value",
    [
        "not a dict",
        {"status": "made-up"},
        {"reason": "no status"},
        {"status": ""},
    ],
)
def test_sanitizer_drops_an_unusable_drift_field(value):
    node = {"id": "n", "drift": value}
    drift_mod.sanitize_drift_field(node)
    assert "drift" not in node


def test_sanitizer_never_touches_a_node_without_the_field():
    node = {"id": "n", "label": "x"}
    drift_mod.sanitize_drift_field(node)
    assert node == {"id": "n", "label": "x"}


def test_validate_accepts_a_well_formed_drift_field():
    from graphify.validate import validate_extraction

    data = {
        "nodes": [
            {
                "id": "n", "label": "n", "file_type": "code", "source_file": "n.py",
                "drift": {
                    "status": "possible",
                    "reason": "code moved",
                    "changed_lines": 42,
                    "excavated_at_commit": "abc1234",
                    "checked_at_commit": "def5678",
                    "replacement_missing": True,
                },
            }
        ],
        "edges": [],
    }
    assert validate_extraction(data) == []


@pytest.mark.parametrize(
    "bad, needle",
    [
        ({"status": "nope"}, "invalid 'drift.status'"),
        ({"status": "stale", "changed_lines": -1}, "negative 'drift.changed_lines'"),
        ({"status": "stale", "changed_lines": "12"}, "non-integer 'drift.changed_lines'"),
        ({"status": "stale", "checked_at_commit": "ZZZ"}, "invalid 'drift.checked_at_commit'"),
        ({"status": "stale", "reason": ""}, "empty 'drift.reason'"),
        ({"status": "stale", "replacement_missing": "yes"}, "non-boolean"),
    ],
)
def test_validate_rejects_a_malformed_drift_field(bad, needle):
    from graphify.validate import validate_extraction

    data = {
        "nodes": [{"id": "n", "label": "n", "file_type": "code", "source_file": "n.py",
                   "drift": bad}],
        "edges": [],
    }
    errors = validate_extraction(data)
    assert any(needle in e for e in errors), errors


def test_validate_rejects_a_non_object_drift_field():
    from graphify.validate import validate_extraction

    data = {
        "nodes": [{"id": "n", "label": "n", "file_type": "code", "source_file": "n.py",
                   "drift": ["stale"]}],
        "edges": [],
    }
    assert any("non-object 'drift'" in e for e in validate_extraction(data))


def test_validate_statuses_stay_in_sync_with_the_drift_module():
    from graphify.validate import VALID_DRIFT_STATUS as validated

    assert validated == set(drift_mod.VALID_DRIFT_STATUS)


# ── threshold resolution ─────────────────────────────────────────────────────


def test_material_lines_resolution_order(monkeypatch):
    monkeypatch.delenv(drift_mod.MATERIAL_LINES_ENV, raising=False)
    assert drift_mod.material_diff_lines() == drift_mod.MATERIAL_DIFF_LINES
    monkeypatch.setenv(drift_mod.MATERIAL_LINES_ENV, "3")
    assert drift_mod.material_diff_lines() == 3
    assert drift_mod.material_diff_lines(9) == 9        # explicit wins
    monkeypatch.setenv(drift_mod.MATERIAL_LINES_ENV, "junk")
    assert drift_mod.material_diff_lines() == drift_mod.MATERIAL_DIFF_LINES
    assert drift_mod.material_diff_lines(0) == 1        # floored, never zero


def test_path_head_shas_reports_the_newest_touching_commit(tmp_path):
    root = _make_repo(tmp_path / "repo")
    _commit(root, "one", {"a.py": "x = 1\n"})
    second = _commit(root, "two", {"b.py": "y = 1\n"})
    third = _commit(root, "three", {"a.py": "x = 2\n"})

    heads = drift_mod.path_head_shas(root)
    assert heads["a.py"] == third
    assert heads["b.py"] == second


def test_head_sha_is_none_outside_a_repo(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert drift_mod.head_sha(plain) is None


# ── T4.5 regressions: drift must survive the paths that used to drop it ──────
#
# Two bugs the M4 verification pass found, both about drift reaching the user
# rather than about drift itself being computed:
#
#   F1  `watch._rebuild_code` short-circuited on `same_topology` BEFORE the
#       drift pass, so the PRD's own acceptance edit — "edit one function's
#       behavior", which by construction adds and removes no node or edge —
#       was never drift-checked at all. Drift only ever fired on rebuilds that
#       happened to also change the graph's shape.
#   F2  `report.load_drift_for_report` had no production caller: the section
#       existed only because `watch` passed `drift=`, so `graphify drift` never
#       reached the report and `cluster-only` actively STRIPPED an existing
#       section from a graph still carrying flags.

#: The same public surface as ``_ORIGINAL`` — same names, same import list,
#: same line count, same docstrings on the same lines — with genuinely
#: different arithmetic inside ``allow``. Adds and removes nothing the graph
#: can see, which is the whole point: this is the edit the topology gate used
#: to swallow. 8 changed lines, material under the default threshold of 5.
_BEHAVIOUR_ONLY = '''"""Rate limiter."""

CAPACITY = 100


def allow(bucket, cost=1):
    if bucket["tokens"] >= cost + 1:
        bucket["tokens"] -= cost + 1
        return bucket["tokens"] >= 0
    return bucket["tokens"] == cost
'''


def _topology_of(graph_path: Path) -> tuple:
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    nodes = tuple(sorted(str(n["id"]) for n in data["nodes"]))
    edges = tuple(sorted(
        (str(e.get("source")), str(e.get("target")))
        for e in data.get("links", data.get("edges", []))
    ))
    return nodes, edges


def _excavated_rebuild_repo(tmp_path: Path):
    """A rebuilt graph whose ``mod.py`` node carries a real excavation anchor.

    Returns ``(root, graph_path, node_id)``. ``other.py`` is present and never
    touched, so "only the edited file moves" stays testable.
    """
    from graphify.watch import _rebuild_code

    root = _make_repo(tmp_path / "repo")
    _commit(root, "feat: other", {"other.py": '"""Other."""\n\ndef go():\n    pass\n'})
    sha = _commit(root, "feat: add rate limiter", {"mod.py": _ORIGINAL})
    assert _rebuild_code(root, drift=False)

    graph_path = root / GRAPHIFY_OUT / "graph.json"
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    target = next(n for n in data["nodes"] if n.get("source_file", "").endswith("mod.py"))
    target["why"] = "Introduced to cap request throughput with a token bucket."
    target["excavated_at_commit"] = sha
    graph_path.write_text(json.dumps(data), encoding="utf-8")
    return root, graph_path, target["id"]


def test_a_body_only_edit_is_drift_checked_through_the_rebuild_path(tmp_path, capsys):
    """F1, the PRD's acceptance scenario: behaviour changed, topology did not.

    Two assertions in one test on purpose. The first pins that this edit really
    is topology-neutral (the rebuild takes the cheap early return and leaves
    everything untouched) — without it the test could silently stop covering
    the regression the day the extractor starts minting a node for it. The
    second is the fix: the same edit, drift enabled, is flagged anyway.
    """
    from graphify.watch import _rebuild_code

    root, graph_path, node_id = _excavated_rebuild_repo(tmp_path)
    before = _topology_of(graph_path)
    _commit(root, "perf: retune the charge", {"mod.py": _BEHAVIOUR_ONLY})

    # 1. The topology gate genuinely fires for this edit.
    capsys.readouterr()
    assert _rebuild_code(root, drift=False)
    assert "No code-graph topology changes detected" in capsys.readouterr().out
    assert _topology_of(graph_path) == before
    assert all("drift" not in n for n in json.loads(
        graph_path.read_text(encoding="utf-8"))["nodes"])

    # 2. ...and drift is checked regardless, because its inputs are git history
    #    and content hash, not the graph's shape.
    assert _rebuild_code(root, drift=True)
    flagged = _load_nodes(graph_path)
    assert flagged[node_id]["drift"]["status"] == "stale"
    assert _topology_of(graph_path) == before, "the fix must not change the graph's shape"

    # Siblings stay clean: only the edited file's node moved.
    others = [nid for nid, n in flagged.items() if nid != node_id and "drift" in n]
    assert others == []

    report = (root / GRAPHIFY_OUT / "GRAPH_REPORT.md").read_text(encoding="utf-8")
    assert "## Intent drift" in report and "mod.py" in report


def test_the_hook_opt_ins_also_reach_a_body_only_edit(tmp_path):
    """The marker file and the env var must work on the path F1 blocked.

    Both opt-ins were read correctly all along; control flow simply never got
    to the block that used them, so a hook-driven rebuild saw nothing.
    """
    from graphify.watch import DRIFT_HOOK_MARKER, _rebuild_code

    root, graph_path, node_id = _excavated_rebuild_repo(tmp_path)
    (root / GRAPHIFY_OUT / DRIFT_HOOK_MARKER).write_text("", encoding="utf-8")
    _commit(root, "perf: retune the charge", {"mod.py": _BEHAVIOUR_ONLY})

    assert _rebuild_code(root)  # drift=None -> the marker decides
    assert _load_nodes(graph_path)[node_id]["drift"]["status"] == "stale"


def test_the_env_var_opt_in_also_reaches_a_body_only_edit(tmp_path, monkeypatch):
    from graphify.watch import _rebuild_code

    root, graph_path, node_id = _excavated_rebuild_repo(tmp_path)
    _commit(root, "perf: retune the charge", {"mod.py": _BEHAVIOUR_ONLY})
    monkeypatch.setenv("GRAPHIFY_DRIFT", "1")

    assert _rebuild_code(root)
    assert _load_nodes(graph_path)[node_id]["drift"]["status"] == "stale"


def test_an_unchanged_drift_verdict_keeps_the_cheap_early_return(tmp_path, capsys):
    """The fix carves out an exception, it does not delete the optimisation.

    Only a CHANGE in the verdicts is worth a rebuild. A repo that is already
    flagged and has not moved since must still skip clustering, the report and
    the graph write — otherwise every commit in a drifting repo pays for a full
    rebuild forever.
    """
    from graphify.watch import _rebuild_code

    root, graph_path, node_id = _excavated_rebuild_repo(tmp_path)
    _commit(root, "perf: retune the charge", {"mod.py": _BEHAVIOUR_ONLY})
    assert _rebuild_code(root, drift=True)
    assert _load_nodes(graph_path)[node_id]["drift"]["status"] == "stale"

    settled = graph_path.read_text(encoding="utf-8")
    report_path = root / GRAPHIFY_OUT / "GRAPH_REPORT.md"
    settled_report = report_path.read_text(encoding="utf-8")

    capsys.readouterr()
    assert _rebuild_code(root, drift=True)
    assert "No code-graph topology changes detected" in capsys.readouterr().out
    assert graph_path.read_text(encoding="utf-8") == settled
    assert report_path.read_text(encoding="utf-8") == settled_report


def test_a_resolved_verdict_also_re_opens_the_gate(tmp_path):
    """The exception is symmetric: a flag DISAPPEARING is a change too.

    A stale flag that is left in graph.json after the code goes back to what
    the intent describes would be a lie the report keeps repeating.
    """
    from graphify.watch import _rebuild_code

    root, graph_path, node_id = _excavated_rebuild_repo(tmp_path)
    _commit(root, "perf: retune the charge", {"mod.py": _BEHAVIOUR_ONLY})
    assert _rebuild_code(root, drift=True)
    assert _load_nodes(graph_path)[node_id]["drift"]["status"] == "stale"
    assert "## Intent drift" in (root / GRAPHIFY_OUT / "GRAPH_REPORT.md").read_text(
        encoding="utf-8")

    _commit(root, "revert: back to the flat charge", {"mod.py": _ORIGINAL})
    assert _rebuild_code(root, drift=True)

    assert "drift" not in _load_nodes(graph_path)[node_id]
    assert "## Intent drift" not in (root / GRAPHIFY_OUT / "GRAPH_REPORT.md").read_text(
        encoding="utf-8")


def test_a_body_only_edit_is_untouched_when_drift_is_off(tmp_path, capsys):
    """No opt-in, no cost: the gate behaves exactly as it did before M4."""
    from graphify.watch import _rebuild_code

    root, graph_path, _node_id = _excavated_rebuild_repo(tmp_path)
    settled = graph_path.read_text(encoding="utf-8")
    _commit(root, "perf: retune the charge", {"mod.py": _BEHAVIOUR_ONLY})

    capsys.readouterr()
    assert _rebuild_code(root, drift=False)
    assert "No code-graph topology changes detected" in capsys.readouterr().out
    assert graph_path.read_text(encoding="utf-8") == settled


# ── F2: the report section must not depend on who generated the report ───────


def _flag_the_graph(root: Path, graph_path: Path) -> list:
    """Run the deterministic pass and persist its verdicts. Returns findings."""
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    report = drift_mod.analyze(
        drift_mod.node_pairs(data), root, cache=drift_mod.DriftCache.disabled()
    )
    graph_path.write_text(json.dumps(data), encoding="utf-8")
    return report.findings


def test_generate_reads_drift_off_the_graph_when_no_caller_passes_it(tmp_path):
    """The robust half of the F2 fix: verdicts live ON the nodes.

    Any report generated from a graph that carries them surfaces the section,
    so no code path has to remember to wire a `drift=` kwarg in.
    """
    from graphify.report import generate

    G = nx.DiGraph()
    G.add_node("a", label="a.py", file_type="code", source_file="a.py",
               drift={"status": "stale", "reason": "moved", "changed_lines": 9})
    G.add_node("b", label="b.py", file_type="code", source_file="b.py")
    G.add_edge("a", "b", relation="imports", confidence="EXTRACTED")

    report = generate(G, {0: ["a", "b"]}, {0: 0.5}, {0: "C"}, [], [],
                      {"total_files": 2, "total_words": 10}, {"input": 0, "output": 0}, ".")
    assert "## Intent drift" in report and "- `a.py` — a.py" in report

    # An explicit empty list is a caller SAYING "no drift" and still wins.
    assert "## Intent drift" not in generate(
        G, {0: ["a", "b"]}, {0: 0.5}, {0: "C"}, [], [],
        {"total_files": 2, "total_words": 10}, {"input": 0, "output": 0}, ".", drift=[])


def test_cluster_only_preserves_an_existing_intent_drift_section(tmp_path, monkeypatch):
    """F2(b): a re-cluster used to silently strip the section off a flagged graph."""
    import graphify.__main__ as cli
    from graphify.watch import _rebuild_code

    root, graph_path, node_id = _excavated_rebuild_repo(tmp_path)
    _commit(root, "perf: retune the charge", {"mod.py": _BEHAVIOUR_ONLY})
    assert _rebuild_code(root, drift=True)
    report_path = root / GRAPHIFY_OUT / "GRAPH_REPORT.md"
    assert "## Intent drift" in report_path.read_text(encoding="utf-8")

    monkeypatch.setattr(cli, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        cli.sys, "argv",
        ["graphify", "cluster-only", str(root), "--no-label", "--no-viz"],
    )
    cli.main()

    assert _load_nodes(graph_path)[node_id]["drift"]["status"] == "stale"
    assert "## Intent drift" in report_path.read_text(encoding="utf-8"), (
        "cluster-only stripped the drift section from a graph that is still flagged"
    )


def test_cli_drift_surfaces_its_verdicts_in_the_report(tmp_path, monkeypatch, capsys):
    """F2(a): `graphify drift` wrote flags nobody could see.

    It re-clusters nothing, so it splices its own section into the existing
    report rather than regenerating one it has no analysis for.
    """
    from graphify.watch import _rebuild_code

    root, graph_path, _node_id = _excavated_rebuild_repo(tmp_path)
    assert _rebuild_code(root, drift=False)
    report_path = root / GRAPHIFY_OUT / "GRAPH_REPORT.md"
    assert "## Intent drift" not in report_path.read_text(encoding="utf-8")

    _commit(root, "perf: retune the charge", {"mod.py": _BEHAVIOUR_ONLY})
    _run_cli(monkeypatch, ["graphify", "drift", str(root)])
    capsys.readouterr()

    assert "## Intent drift" in report_path.read_text(encoding="utf-8")
    assert "mod.py" in report_path.read_text(encoding="utf-8")


def test_the_spliced_section_is_identical_to_a_generated_one(tmp_path):
    """Splicing must produce the same bytes as regenerating, not merely similar.

    Same slot (immediately before ``## Suggested Questions``), same blank-line
    discipline — so a report that has been refreshed in place and one built
    from scratch cannot diverge.
    """
    from graphify.report import generate, refresh_drift_section

    G = nx.DiGraph()
    G.add_node("a", label="a.py", file_type="code", source_file="a.py")
    G.add_node("b", label="b.py", file_type="code", source_file="b.py")
    G.add_edge("a", "b", relation="imports", confidence="EXTRACTED")
    args = (G, {0: ["a", "b"]}, {0: 0.5}, {0: "C"}, [], [],
            {"total_files": 2, "total_words": 10}, {"input": 0, "output": 0}, ".")
    kwargs = {"suggested_questions": [{"question": "q?", "why": "because"}]}

    findings = [{"node_id": "a", "label": "a.py", "source_file": "a.py",
                 "status": "stale", "reason": "moved", "changed_lines": 9}]
    without = generate(*args, drift=[], **kwargs)
    with_drift = generate(*args, drift=findings, **kwargs)

    path = tmp_path / "GRAPH_REPORT.md"
    path.write_text(without, encoding="utf-8")
    assert refresh_drift_section(path, findings)
    assert path.read_text(encoding="utf-8") == with_drift

    # ...and removing it again restores the original byte-for-byte.
    assert refresh_drift_section(path, [])
    assert path.read_text(encoding="utf-8") == without
    # Idempotent: nothing to do is reported as "not rewritten".
    assert refresh_drift_section(path, []) is False


def test_refresh_drift_section_is_best_effort(tmp_path):
    """Never raises, whatever it is pointed at — a report is not worth a crash."""
    from graphify.report import refresh_drift_section

    assert refresh_drift_section(tmp_path / "missing.md", []) is False
    assert refresh_drift_section(tmp_path, []) is False

    # A report with no "## Suggested Questions" anchor appends at the end.
    path = tmp_path / "GRAPH_REPORT.md"
    path.write_text("# Graph Report\n\n## Summary\n\n- one node\n", encoding="utf-8")
    findings = [{"node_id": "a", "label": "a.py", "source_file": "a.py",
                 "status": "stale", "reason": "moved", "changed_lines": 9}]
    assert refresh_drift_section(path, findings)
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Graph Report\n\n## Summary\n\n- one node\n")
    assert "## Intent drift" in text


def test_findings_from_pairs_and_drift_findings_agree(tmp_path):
    """One reader, two entry points — a live graph and a loaded graph.json."""
    root, graph_path, _sha = _repo_with_excavated_node(tmp_path / "repo")
    _change_mod(root)
    _flag_the_graph(root, graph_path)

    data = json.loads(graph_path.read_text(encoding="utf-8"))
    from_dict = drift_mod.drift_findings(data)
    from_pairs = drift_mod.findings_from_pairs(drift_mod.node_pairs(data))
    assert from_dict == from_pairs
    assert [f.node_id for f in from_dict] == ["mod"]
