"""Deterministic subsampler for graphify's graph.json node-link format.

Loads a graph.json as produced by ``graphify.export.to_json`` (top-level
``directed``, ``multigraph``, ``graph``, ``nodes``, ``links``, ``hyperedges``,
``built_at_commit``) and writes a smaller graph.json covering a target node
count. Used to generate ``tests/fixtures/graph_200node.json`` and
``graph_2knode.json`` from the real (uncommitted, ~38MB) montrai source graph
at ``/Users/uvesk/Documents/Projects/montrai/graphify-out/graph.json``, and to
regenerate them for the byte-identical determinism check in
``tests/test_make_subsample.py``.

Rather than truncating to the first N nodes in file order (which just grabs
whichever community happens to sort first) or sampling at random (which
breaks determinism), this selects whole - or near-whole - communities spread
across the community-id space, so the subsample preserves real community
structure. See ``select_nodes`` for the algorithm.

Determinism: no ``random.random()`` or other unseeded randomness anywhere in
the selection path. All intermediate collections are sorted by a stable key
(community id, then node id) before selection, so the same input + same N
always produces byte-identical output, independent of Python's dict/set
iteration order for a given run.

Usage:
    python tests/fixtures/make_subsample.py <input.json> <output.json> --nodes 200
    python tests/fixtures/make_subsample.py <input.json> <output.json> --nodes 2000 --trim-fields
"""

from __future__ import annotations

import argparse
import json
from itertools import zip_longest
from pathlib import Path
from typing import Any

# Fields kept when --trim-fields is passed. Enough for layout/rendering
# tests (ids, labels, community structure, source locations) without the
# full extractor metadata (_origin, confidence_score, context, norm_label,
# metadata, deferred, ...) that ships in the real graph.json but that no
# layout or rendering test needs.
_TRIMMED_NODE_FIELDS = (
    "id",
    "label",
    "source_file",
    "source_location",
    "community",
    "community_name",
)
_TRIMMED_LINK_FIELDS = ("source", "target", "relation", "weight")


def _sort_key(value: Any) -> tuple:
    """Stable, type-safe sort key.

    Community ids are ints, node ids are strings; either can in principle be
    ``None``. A plain ``sorted()`` over a mixed-type list raises TypeError in
    Python 3, so every value is mapped into a (type_rank, ...) tuple that
    sorts consistently and never touches randomness.
    """
    if value is None:
        return (2, "")
    if isinstance(value, (int, float)):
        return (0, value, "")
    return (1, 0, str(value))


def load_graph(path: Path) -> dict:
    """Load a graph.json file (node-link format)."""
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _group_by_community(nodes: list[dict]) -> dict[Any, list[dict]]:
    """Group nodes by their `community` field.

    Each group's node list is sorted by node id so downstream selection is
    deterministic regardless of the input file's node order.
    """
    groups: dict[Any, list[dict]] = {}
    for node in nodes:
        groups.setdefault(node.get("community"), []).append(node)
    for community_nodes in groups.values():
        community_nodes.sort(key=lambda n: _sort_key(n.get("id")))
    return groups


def select_nodes(nodes: list[dict], target_n: int) -> list[dict]:
    """Pick a deterministic subset of ~target_n nodes that preserves community
    structure.

    Algorithm:
    1. Group nodes by community; sort each group's nodes by id.
    2. Sort communities by size descending (id tie-break), then split that
       list into up to 10 contiguous "size decile" buckets - one bucket of
       the biggest communities, one of the smallest, and a spread between.
       This codebase's real community-size distributions are heavily skewed
       AND size-correlated with id (graphify's clustering output numbers
       the largest community 0, counting down to singletons at the highest
       ids - verified against the 25k montrai graph: id-decile 0 averages
       ~108 nodes/community, id-decile 9 averages ~1). That correlation
       means neither id order (the first community alone can exceed
       target_n, producing a "subsample" that's really one truncated
       community) nor size order (packs in only tiny communities, so a
       200-node sample can end up 90 isolated singleton nodes) preserves
       real community structure on its own.
    3. Round-robin one community at a time across the buckets (biggest
       bucket, next bucket, ..., smallest bucket, then repeat), appending a
       community to the selection - whole - only if it still fits in the
       remaining budget; a community too big for the budget at the moment
       it comes up is set aside rather than truncated on the spot, so a
       single early oversized pick can't cut the round-robin short before
       other buckets get a turn. This guarantees the sample mixes large,
       medium, and small communities instead of being dominated by - or
       entirely missing - either end of the distribution.
    4. If, after that pass, every remaining community was too big to fit
       whole (so budget is left over but nothing set aside fits either),
       top the sample up with a lowest-id slice of the smallest set-aside
       community - the one "near-complete" trim - so the total still lands
       close to target_n.
    """
    if target_n >= len(nodes):
        return sorted(
            nodes,
            key=lambda n: (_sort_key(n.get("community")), _sort_key(n.get("id"))),
        )

    groups = _group_by_community(nodes)
    if not groups:
        return []

    size_sorted = sorted(groups.keys(), key=lambda c: (-len(groups[c]), _sort_key(c)))
    num_buckets = min(10, len(size_sorted))
    bounds = [round(i * len(size_sorted) / num_buckets) for i in range(num_buckets + 1)]
    buckets = [size_sorted[bounds[i] : bounds[i + 1]] for i in range(num_buckets)]
    ordered_ids = [
        community_id
        for row in zip_longest(*buckets)
        for community_id in row
        if community_id is not None
    ]

    selected: list[dict] = []
    too_big: list = []
    for community_id in ordered_ids:
        remaining_budget = target_n - len(selected)
        if remaining_budget <= 0:
            break
        community_nodes = groups[community_id]
        if len(community_nodes) <= remaining_budget:
            selected.extend(community_nodes)
        else:
            too_big.append(community_id)

    remaining_budget = target_n - len(selected)
    if remaining_budget > 0 and too_big:
        fill_id = min(too_big, key=lambda c: (len(groups[c]), _sort_key(c)))
        selected.extend(groups[fill_id][:remaining_budget])

    return selected


def select_links(links: list[dict], node_ids: set) -> list[dict]:
    """Keep only links whose source and target both survived node selection.

    Preserves the source file's original link order (already deterministic)
    rather than re-sorting, since order carries no semantic weight here.
    """
    return [link for link in links if link.get("source") in node_ids and link.get("target") in node_ids]


def select_hyperedges(hyperedges: list[dict], node_ids: set) -> list[dict]:
    """Filter each hyperedge's member list to surviving nodes.

    Drops hyperedges left with fewer than two surviving members - a
    hyperedge connecting 0 or 1 sampled nodes no longer represents a
    relationship within the subsample.
    """
    result = []
    for hyperedge in hyperedges:
        members = [n for n in hyperedge.get("nodes", []) if n in node_ids]
        if len(members) < 2:
            continue
        trimmed = dict(hyperedge)
        trimmed["nodes"] = members
        result.append(trimmed)
    return result


def _trim_node(node: dict) -> dict:
    return {field: node[field] for field in _TRIMMED_NODE_FIELDS if field in node}


def _trim_link(link: dict) -> dict:
    return {field: link[field] for field in _TRIMMED_LINK_FIELDS if field in link}


def make_subsample(graph: dict, target_n: int, *, trim_fields: bool = False) -> dict:
    """Build a subsample graph.json-shaped dict from a full graph.json dict.

    Deterministic: for a given (graph, target_n, trim_fields), always
    produces the same output - see select_nodes for why.
    """
    nodes = select_nodes(graph.get("nodes", []), target_n)
    node_ids = {n.get("id") for n in nodes}
    links = select_links(graph.get("links", []), node_ids)
    hyperedges = select_hyperedges(graph.get("graph", {}).get("hyperedges", []), node_ids)

    if trim_fields:
        nodes = [_trim_node(n) for n in nodes]
        links = [_trim_link(link) for link in links]

    return {
        "directed": graph.get("directed", False),
        "multigraph": graph.get("multigraph", False),
        "graph": {"hyperedges": hyperedges},
        "nodes": nodes,
        "links": links,
        "hyperedges": hyperedges,
        "built_at_commit": graph.get("built_at_commit"),
    }


def write_graph(graph: dict, path: Path, *, compact: bool = False) -> None:
    """Write a graph dict as JSON with a fixed key order and trailing
    newline, so re-runs against the same input are byte-identical.

    ``compact`` drops the indentation (no other content changes) to keep
    larger fixtures under the repo's committed-fixture size budget.
    """
    if compact:
        text = json.dumps(graph, separators=(",", ":"))
    else:
        text = json.dumps(graph, indent=2)
    path.write_text(text + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("input", type=Path, help="Source graph.json (node-link format)")
    parser.add_argument("output", type=Path, help="Destination path for the subsampled graph.json")
    parser.add_argument("--nodes", type=int, required=True, help="Target node count")
    parser.add_argument(
        "--trim-fields",
        action="store_true",
        help="Keep only the node/link fields layout and rendering tests need, to keep output small",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Write without indentation, to keep larger fixtures under the size budget",
    )
    args = parser.parse_args(argv)

    graph = load_graph(args.input)
    subsample = make_subsample(graph, args.nodes, trim_fields=args.trim_fields)
    write_graph(subsample, args.output, compact=args.compact)
    print(
        f"Wrote {len(subsample['nodes'])} nodes, {len(subsample['links'])} links "
        f"-> {args.output} ({args.output.stat().st_size} bytes)"
    )


if __name__ == "__main__":
    main()
