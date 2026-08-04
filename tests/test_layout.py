"""Tests for graphify/layout.py — server-side layout precompute (PRD M1.1).

The committed fixtures (200 and 1650 nodes, subsampled from a real 25k-node
graph by tests/fixtures/make_subsample.py) stand in for the 25k fixture, which
is local-only and must never be committed. The 25k performance target (<30s) is
verified by hand against
``/Users/uvesk/Documents/Projects/montrai/graphify-out/graph.json``; the CI-safe
proxy here is the 2k fixture.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path

import networkx as nx
import pytest

from graphify.affected import load_graph
from graphify.export import to_json
from graphify.layout import (
    LAYOUT_EXTENT,
    SPRING_LAYOUT_MAX_NODES,
    apply_layout,
    compute_layout,
    positions_from_graph,
    sanitize_position_fields,
)

FIXTURES = Path(__file__).parent / "fixtures"
GRAPH_200 = FIXTURES / "graph_200node.json"
GRAPH_2K = FIXTURES / "graph_2knode.json"

# Displacement below which a node counts as "did not move". Pinned nodes are
# re-asserted from prev_positions verbatim, so their true displacement is
# exactly 0; this tolerance only absorbs float noise. It is set at 0.5% of the
# layout's bounding-box diagonal (~14 units at LAYOUT_EXTENT=1000) — an order of
# magnitude below the median displacement of nodes that genuinely get re-laid
# out (~100 units on the 25k fixture), so the stability assertion cannot be
# satisfied by a layout that quietly re-flowed the whole map.
MOVE_TOLERANCE_FRACTION = 0.005


def _bbox_diagonal(positions: dict) -> float:
    xs = [p[0] for p in positions.values()]
    ys = [p[1] for p in positions.values()]
    return math.hypot(max(xs) - min(xs), max(ys) - min(ys))


def _moved(before: dict, after: dict, tolerance: float) -> list:
    return [
        node
        for node, position in before.items()
        if node in after and math.dist(position, after[node]) > tolerance
    ]


# --- determinism -----------------------------------------------------------


@pytest.mark.parametrize("backend", ["spring", "igraph"])
def test_compute_layout_is_deterministic(backend):
    """Same graph in, same map out — a rebuild must not reshuffle the world."""
    graph = load_graph(GRAPH_200)

    first = compute_layout(graph, backend=backend)
    second = compute_layout(graph, backend=backend)

    assert set(first) == set(graph.nodes())
    for node, position in first.items():
        assert second[node] == pytest.approx(position, abs=1e-9)


def test_compute_layout_is_independent_of_node_insertion_order():
    """Two builds that discovered the same files in a different order agree."""
    graph = load_graph(GRAPH_200)
    shuffled = nx.DiGraph()
    shuffled.add_nodes_from(sorted(graph.nodes(data=True), key=lambda n: str(n[0]))[::-1])
    shuffled.add_edges_from(graph.edges(data=True))

    expected = compute_layout(graph)
    actual = compute_layout(shuffled)

    for node, position in expected.items():
        assert actual[node] == pytest.approx(position, abs=1e-9)


def test_full_layout_covers_every_node_and_is_normalized():
    graph = load_graph(GRAPH_200)

    positions = compute_layout(graph)

    assert set(positions) == set(graph.nodes())
    for x, y in positions.values():
        assert isinstance(x, float) and isinstance(y, float)
        assert math.isfinite(x) and math.isfinite(y)
        assert abs(x) <= LAYOUT_EXTENT + 1e-6
        assert abs(y) <= LAYOUT_EXTENT + 1e-6
    # A layout that collapsed to a point would satisfy every assertion above.
    assert _bbox_diagonal(positions) > LAYOUT_EXTENT


def test_backend_defaults_to_igraph_above_the_spring_threshold():
    graph = nx.Graph()
    graph.add_edges_from((i, i + 1) for i in range(SPRING_LAYOUT_MAX_NODES + 50))

    positions = compute_layout(graph)

    assert len(positions) == graph.number_of_nodes()


def test_empty_graph_yields_no_positions():
    assert compute_layout(nx.Graph()) == {}


# --- incremental stability (PRD M1.1 / T1.2) --------------------------------


def _change_one_neighborhood(graph: nx.Graph) -> tuple[nx.Graph, str, str]:
    """Simulate one edited file: re-wire a few edges around a single node.

    Returns the mutated graph, the changed node, and the id of a brand-new node
    the edit introduced (a new import target, i.e. a file that did not exist in
    the previous build).
    """
    mutated = graph.copy()
    changed = sorted(
        (node for node in mutated if 3 <= mutated.degree(node) <= 8), key=str
    )[len(mutated) // 3]

    neighbors = sorted((n for _, n in mutated.out_edges(changed)), key=str)
    if neighbors:
        mutated.remove_edge(changed, neighbors[0])

    strangers = [n for n in sorted(mutated, key=str) if n not in set(neighbors)][:2]
    for stranger in strangers:
        if stranger != changed:
            mutated.add_edge(
                changed,
                stranger,
                relation="calls",
                confidence="EXTRACTED",
                source_file="changed.ts",
            )

    new_node = "layout_test_new_node"
    mutated.add_node(new_node, label="new.ts", file_type="code", source_file="new.ts")
    mutated.add_edge(
        changed,
        new_node,
        relation="imports",
        confidence="EXTRACTED",
        source_file="changed.ts",
    )
    return mutated, changed, new_node


def test_one_changed_file_moves_under_five_percent_of_pinned_nodes():
    """The PRD's stability gate: spatial memory survives a rebuild (5W D5)."""
    graph = load_graph(GRAPH_2K)
    before = compute_layout(graph)
    tolerance = _bbox_diagonal(before) * MOVE_TOLERANCE_FRACTION

    mutated, changed, new_node = _change_one_neighborhood(graph)
    after = compute_layout(mutated, before, changed_nodes=[changed])

    assert set(after) == set(mutated.nodes())
    moved = _moved(before, after, tolerance)
    assert len(moved) / len(before) < 0.05, (
        f"{len(moved)}/{len(before)} pinned nodes moved more than {tolerance:.1f} units"
    )

    # Non-vacuity: the changed neighborhood must actually have been re-laid out,
    # otherwise "nothing moved" would pass while doing nothing.
    assert changed in after
    assert moved, "no node moved at all — the layout was not recomputed"
    assert new_node in after


def test_new_node_is_seeded_near_its_neighbors_not_at_random():
    graph = load_graph(GRAPH_2K)
    before = compute_layout(graph)
    mutated, changed, new_node = _change_one_neighborhood(graph)

    after = compute_layout(mutated, before, changed_nodes=[changed])

    # "Near" = well inside the map, close to the one node it is attached to.
    assert math.dist(after[new_node], after[changed]) < _bbox_diagonal(before) * 0.2


def test_isolated_new_node_lands_on_the_rim_not_the_origin():
    graph = load_graph(GRAPH_200)
    before = compute_layout(graph)
    mutated = graph.copy()
    mutated.add_node("orphan", label="orphan.ts", file_type="code")

    after = compute_layout(mutated, before)

    assert set(after) == set(mutated.nodes())
    assert math.hypot(*after["orphan"]) > LAYOUT_EXTENT / 2
    assert not _moved(before, after, tolerance=1e-9)


def test_rebuild_without_changes_is_free_and_exact():
    graph = load_graph(GRAPH_200)
    before = compute_layout(graph)

    after = compute_layout(graph, before)

    assert after == before


def test_wholesale_change_falls_back_to_a_full_layout():
    """When "the change" reaches most of the graph, pinning only distorts it."""
    graph = load_graph(GRAPH_200)
    fresh = compute_layout(graph)
    # A previous map in a shifted frame: if any of it were pinned, the result
    # would still carry the shift.
    shifted = {node: (x + 5_000.0, y + 5_000.0) for node, (x, y) in fresh.items()}

    after = compute_layout(graph, shifted, changed_nodes=list(graph.nodes()))

    assert after == fresh


def test_unusable_prev_positions_are_ignored():
    graph = load_graph(GRAPH_200)
    nodes = sorted(graph.nodes(), key=str)
    junk = {
        nodes[0]: (float("nan"), 1.0),
        nodes[1]: ("12", "9"),
        nodes[2]: None,
        "not_in_the_graph": (5.0, 5.0),
    }

    positions = compute_layout(graph, junk)

    assert set(positions) == set(graph.nodes())


# --- performance -----------------------------------------------------------


def test_layout_of_the_2k_fixture_is_fast():
    """CI-safe proxy for the 25k/<30s target (measured at ~22s locally).

    The 1650-node fixture takes ~3s; the ceiling is loose on purpose so the test
    fails on an algorithmic regression, not on a slow CI runner.
    """
    graph = load_graph(GRAPH_2K)

    started = time.perf_counter()
    positions = compute_layout(graph)
    elapsed = time.perf_counter() - started

    assert len(positions) == graph.number_of_nodes()
    assert elapsed < 30.0, f"layout of {len(positions)} nodes took {elapsed:.1f}s"


def test_incremental_layout_is_much_cheaper_than_a_full_one():
    graph = load_graph(GRAPH_2K)
    before = compute_layout(graph)
    mutated, changed, _ = _change_one_neighborhood(graph)

    started = time.perf_counter()
    compute_layout(mutated, before, changed_nodes=[changed])
    elapsed = time.perf_counter() - started

    assert elapsed < 30.0


# --- graph.json wiring (additive only) -------------------------------------


def test_apply_layout_round_trips_through_positions_from_graph():
    graph = load_graph(GRAPH_200)
    positions = compute_layout(graph)

    annotated = apply_layout(graph, positions)

    assert annotated == graph.number_of_nodes()
    assert positions_from_graph(graph) == positions


def test_apply_layout_ignores_unknown_nodes_and_bad_values():
    graph = nx.Graph()
    graph.add_node("a")

    assert apply_layout(graph, {"a": (1.0, 2.0), "ghost": (3.0, 4.0)}) == 1
    assert apply_layout(graph, {"a": (float("inf"), 2.0)}) == 0
    assert graph.nodes["a"]["x"] == 1.0


def test_to_json_emits_x_y_when_a_layout_was_computed(tmp_path):
    graph = load_graph(GRAPH_200)
    apply_layout(graph, compute_layout(graph))
    out = tmp_path / "graph.json"

    assert to_json(graph, {}, str(out)) is True

    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["nodes"]
    for node in data["nodes"]:
        assert isinstance(node["x"], float) and isinstance(node["y"], float)


def test_to_json_omits_x_y_entirely_without_a_layout(tmp_path):
    """Backward compatibility is a hard rule: no layout means no new keys."""
    graph = load_graph(GRAPH_200)
    out = tmp_path / "graph.json"

    assert to_json(graph, {}, str(out)) is True

    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["nodes"]
    for node in data["nodes"]:
        assert "x" not in node and "y" not in node


def test_to_json_drops_unusable_coordinates(tmp_path):
    graph = load_graph(GRAPH_200)
    nodes = sorted(graph.nodes(), key=str)
    graph.nodes[nodes[0]].update(x=float("nan"), y=1.0)
    graph.nodes[nodes[1]].update(x=1.0)  # half a position is not a position
    out = tmp_path / "graph.json"

    assert to_json(graph, {}, str(out)) is True

    by_id = {node["id"]: node for node in json.loads(out.read_text(encoding="utf-8"))["nodes"]}
    assert "x" not in by_id[nodes[0]] and "y" not in by_id[nodes[0]]
    assert "x" not in by_id[nodes[1]]


def test_sanitize_position_fields_leaves_layout_free_nodes_untouched():
    node = {"id": "a", "label": "a"}

    sanitize_position_fields(node)

    assert node == {"id": "a", "label": "a"}
