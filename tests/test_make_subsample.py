"""Tests for tests/fixtures/make_subsample.py.

The determinism test drives the real montrai source graph (38MB, lives
outside this repo, never committed here - see the module docstring in
make_subsample.py) and skips with a clear reason when that file isn't
present, since it's a local-only fixture source. The rest of the tests run
against small in-memory graphs so they always run in CI.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_MODULE_PATH = Path(__file__).parent / "fixtures" / "make_subsample.py"
_MONTRAI_SOURCE = Path("/Users/uvesk/Documents/Projects/montrai/graphify-out/graph.json")
_FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _load_module():
    spec = importlib.util.spec_from_file_location("make_subsample", _MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ms = _load_module()


def _sample_graph(num_communities=5, per_community=4):
    """A small node-link graph with a handful of differently-sized
    communities and cross-community links, shaped like graphify's
    export.to_json output."""
    nodes = []
    links = []
    for community in range(num_communities):
        # Vary community size so selection logic is exercised on more than
        # one size (community 0 gets 1 node, community 1 gets 2, ...).
        size = community + 1
        for i in range(size):
            node_id = f"c{community}_n{i}"
            nodes.append(
                {
                    "id": node_id,
                    "label": node_id,
                    "file_type": "code",
                    "source_file": f"pkg/{node_id}.py",
                    "source_location": "L1",
                    "_origin": "ast",
                    "community": community,
                    "community_name": f"Community {community}",
                    "norm_label": node_id,
                }
            )
            if i > 0:
                links.append(
                    {
                        "relation": "calls",
                        "confidence": "EXTRACTED",
                        "source_file": f"pkg/{node_id}.py",
                        "source_location": "L2",
                        "weight": 1.0,
                        "_origin": "ast",
                        "source": f"c{community}_n{i - 1}",
                        "target": node_id,
                        "confidence_score": 1.0,
                    }
                )
    # A cross-community link and a dangling one (target does not exist) -
    # the dangling link must never survive subsampling.
    links.append(
        {
            "relation": "imports",
            "confidence": "EXTRACTED",
            "source_file": "pkg/c0_n0.py",
            "source_location": "L3",
            "weight": 1.0,
            "_origin": "ast",
            "source": "c0_n0",
            "target": f"c{num_communities - 1}_n0",
            "confidence_score": 1.0,
        }
    )
    links.append(
        {
            "relation": "calls",
            "confidence": "EXTRACTED",
            "source_file": "pkg/ghost.py",
            "source_location": "L1",
            "weight": 1.0,
            "_origin": "ast",
            "source": "c0_n0",
            "target": "does_not_exist",
            "confidence_score": 1.0,
        }
    )
    return {
        "directed": False,
        "multigraph": False,
        "graph": {"hyperedges": []},
        "nodes": nodes,
        "links": links,
        "hyperedges": [],
        "built_at_commit": "deadbeef",
    }


def test_select_nodes_returns_everything_when_target_exceeds_total():
    graph = _sample_graph()
    nodes = ms.select_nodes(graph["nodes"], target_n=1000)
    assert len(nodes) == len(graph["nodes"])


def test_select_nodes_drops_dangling_links():
    graph = _sample_graph()
    subsample = ms.make_subsample(graph, target_n=3)
    node_ids = {n["id"] for n in subsample["nodes"]}
    for link in subsample["links"]:
        assert link["source"] in node_ids
        assert link["target"] in node_ids
    # The "ghost" dangling-target link must never appear.
    assert not any(link["target"] == "does_not_exist" for link in subsample["links"])


def test_select_nodes_prefers_complete_communities_over_first_n():
    """A naive "first N nodes in file order" truncation would just grab a
    prefix of community 0; the real selection should include more than one
    community when the budget allows it."""
    graph = _sample_graph(num_communities=5, per_community=4)  # 15 nodes total
    subsample = ms.make_subsample(graph, target_n=6)
    communities = {n["community"] for n in subsample["nodes"]}
    assert len(communities) > 1


def test_make_subsample_is_deterministic_across_runs():
    graph = _sample_graph()
    first = ms.make_subsample(graph, target_n=6)
    second = ms.make_subsample(graph, target_n=6)
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def test_trim_fields_keeps_only_minimal_node_and_link_fields():
    graph = _sample_graph()
    subsample = ms.make_subsample(graph, target_n=6, trim_fields=True)
    for node in subsample["nodes"]:
        assert set(node.keys()) <= set(ms._TRIMMED_NODE_FIELDS)
    for link in subsample["links"]:
        assert set(link.keys()) <= set(ms._TRIMMED_LINK_FIELDS)


def test_make_subsample_preserves_top_level_shape():
    graph = _sample_graph()
    subsample = ms.make_subsample(graph, target_n=6)
    assert set(subsample.keys()) == {
        "directed",
        "multigraph",
        "graph",
        "nodes",
        "links",
        "hyperedges",
        "built_at_commit",
    }
    assert subsample["built_at_commit"] == "deadbeef"


@pytest.mark.parametrize(
    "fixture_name,target_n,trim_fields,compact",
    [
        ("graph_200node.json", 200, False, False),
        ("graph_2knode.json", 1650, True, True),
    ],
)
def test_committed_fixtures_are_reproducible_from_the_real_source(
    tmp_path, fixture_name, target_n, trim_fields, compact
):
    """Re-running make_subsample.py against the real montrai source graph
    must reproduce the committed fixture byte-for-byte. Local-only: the 38MB
    source graph is never committed to this repo, so this test skips with a
    clear reason when it isn't present on disk (e.g. in CI or on another
    machine)."""
    if not _MONTRAI_SOURCE.exists():
        pytest.skip(
            f"local-only fixture source not present at {_MONTRAI_SOURCE} "
            "(38MB montrai graph.json, intentionally never committed to this repo)"
        )

    committed_path = _FIXTURES_DIR / fixture_name
    graph = ms.load_graph(_MONTRAI_SOURCE)
    regenerated = ms.make_subsample(graph, target_n, trim_fields=trim_fields)
    regenerated_path = tmp_path / fixture_name
    ms.write_graph(regenerated, regenerated_path, compact=compact)

    assert regenerated_path.read_bytes() == committed_path.read_bytes(), (
        f"{fixture_name} is stale - regenerate it with "
        f"`python tests/fixtures/make_subsample.py {_MONTRAI_SOURCE} "
        f"tests/fixtures/{fixture_name} --nodes {target_n}"
        f"{' --trim-fields' if trim_fields else ''}"
        f"{' --compact' if compact else ''}`"
    )


@pytest.mark.parametrize("fixture_name", ["graph_200node.json", "graph_2knode.json"])
def test_committed_fixtures_are_under_size_budget(fixture_name):
    fixture_path = _FIXTURES_DIR / fixture_name
    assert fixture_path.stat().st_size < 1_000_000, f"{fixture_name} exceeds the 1MB fixture budget"


@pytest.mark.parametrize("fixture_name", ["graph_200node.json", "graph_2knode.json"])
def test_committed_fixtures_have_no_dangling_links(fixture_name):
    data = json.loads((_FIXTURES_DIR / fixture_name).read_text())
    node_ids = {n["id"] for n in data["nodes"]}
    for link in data["links"]:
        assert link["source"] in node_ids
        assert link["target"] in node_ids
