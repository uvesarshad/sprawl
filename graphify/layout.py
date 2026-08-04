"""Server-side graph layout precompute.

Positions are computed **once, in Python**, and only the final coordinates ever
reach the browser (PRD M1.1 / 5W D5). The legacy exporter runs force-directed
physics client-side in vis-network, which is why it caps out at
``MAX_NODES_FOR_VIZ = 5_000`` and hangs for 10+ minutes on a 25k-node graph.
Nothing in this module has a browser-side counterpart, and nothing here should
grow one.

Two backends:

* **igraph DrL** for graphs above :data:`SPRING_LAYOUT_MAX_NODES` — a
  multi-level force layout built for exactly this size class.
* **NetworkX ``spring_layout``** below it, so small graphs need no extra
  dependency and keep upstream's familiar look.

The second job of this module is *spatial memory* (5W D5): a rebuild must not
reshuffle the map. Given ``prev_positions``, unchanged nodes keep their exact
previous coordinates and only the changed neighborhood (computed the same way
``graphify affected`` computes a blast radius) is re-laid-out, anchored to its
pinned boundary.
"""

from __future__ import annotations

import inspect
import math
import random
import sys
from typing import Iterable, Mapping, Sequence

import networkx as nx

from .affected import DEFAULT_AFFECTED_RELATIONS, affected_nodes


Position = tuple[float, float]

# Above this node count the NetworkX spring layout stops being usable (both in
# runtime and in output quality) and igraph's DrL takes over (PRD M1.1).
SPRING_LAYOUT_MAX_NODES = 2_000

# Every randomized step is seeded from this so a rebuild of an unchanged graph
# reproduces the same map, byte for byte.
DEFAULT_SEED = 42

# Full layouts are normalized into a centered square of this half-extent. Fixed
# units (rather than each backend's native scale) keep coordinates comparable
# across backends and make renderer/zoom constants stable.
LAYOUT_EXTENT = 1000.0

# Coordinates are rounded before they are handed out: with LAYOUT_EXTENT=1000
# this is ~1/1000 of a pixel at full zoom, and it keeps float noise out of
# graph.json (smaller diffs, no platform-dependent last digits).
COORD_PRECISION = 3

# Blast-radius depth for the incremental path; matches affected.py's default.
AFFECTED_DEPTH = 2

# Ceiling on how much of the map a single change is allowed to re-flow. Depth-2
# blast radii are usually tiny (median 1.3% of the 2k fixture) but occasionally
# enormous (p90 21%, via one hub node), and a re-flow that large destroys the
# spatial memory the incremental path exists to protect. When depth 2 busts this
# budget the radius shrinks to depth 1. The number is the PRD's own acceptance
# budget: one changed file may move under 5% of the pinned nodes.
MAX_FREE_FRACTION = 0.05

# If a "small" change turns out to touch more than this fraction of the graph,
# incremental re-layout buys nothing and a full layout gives a better map.
MAX_INCREMENTAL_FRACTION = 0.4

# DrL cost is roughly linear in (iterations x nodes). At the stock iteration
# counts a 25k-node graph takes ~37s on a laptop, over the PRD's 30s budget, so
# above this many nodes the per-phase iteration counts are scaled down by
# budget/n. Measured on the 25k montrai fixture: 36s at scale 1.0 -> 22s at
# 0.6, with neighborhood preservation only dropping 0.21 -> 0.17.
DRL_NODE_BUDGET = 15_000
MIN_DRL_ITERATION_SCALE = 0.25

# Golden angle: successive multiples never repeat a direction, so co-located
# new nodes fan out instead of stacking.
_GOLDEN_ANGLE = math.pi * (3.0 - math.sqrt(5.0))

# A new node is seeded this far (as a fraction of the layout radius) off its
# neighbors' centroid — far enough not to overlap, near enough that the force
# pass keeps it in the same neighborhood.
_NEW_NODE_OFFSET = 0.01

# Unattached new nodes (no positioned neighbor at all) are parked just outside
# the existing rim rather than dropped in the middle of the dense core.
_RIM_OFFSET = 1.05


class _DrlOptions:
    """DrL parameters, mirroring igraph's built-in ``default`` preset.

    python-igraph reads these off **attributes** of whatever object it is
    given. A plain mapping is accepted by the signature but silently ignored in
    practice (verified against python-igraph 1.0: a dict asking for 1 iteration
    per phase returned the stock layout in the stock 36s, while the same values
    on an object returned in 2.5s) — hence a class, not a dict.

    Values are igraph's C defaults for ``IGRAPH_LAYOUT_DRL_DEFAULT``; only the
    iteration counts are scaled.
    """

    edge_cut = 32.0 / 40.0

    init_iterations = 0
    init_temperature = 2000.0
    init_attraction = 10.0
    init_damping_mult = 1.0

    liquid_temperature = 2000.0
    liquid_attraction = 2.0
    liquid_damping_mult = 1.0

    expansion_temperature = 2000.0
    expansion_attraction = 10.0
    expansion_damping_mult = 1.0

    cooldown_temperature = 2000.0
    cooldown_attraction = 1.0
    cooldown_damping_mult = 0.1

    crunch_temperature = 250.0
    crunch_attraction = 1.0
    crunch_damping_mult = 0.25

    simmer_temperature = 250.0
    simmer_attraction = 0.5
    simmer_damping_mult = 0.0

    _BASE_ITERATIONS = {
        "liquid_iterations": 200,
        "expansion_iterations": 200,
        "cooldown_iterations": 200,
        "crunch_iterations": 50,
        "simmer_iterations": 100,
    }

    def __init__(self, iteration_scale: float = 1.0) -> None:
        for name, base in self._BASE_ITERATIONS.items():
            setattr(self, name, max(1, int(round(base * iteration_scale))))


def _drl_iteration_scale(node_count: int) -> float:
    """Iteration scale that keeps a DrL run inside the 30s laptop budget."""
    if node_count <= DRL_NODE_BUDGET:
        return 1.0
    return max(MIN_DRL_ITERATION_SCALE, DRL_NODE_BUDGET / float(node_count))


def _undirected_view(G: nx.Graph) -> nx.Graph:
    """Undirected view of ``G`` — a layout has no notion of edge direction.

    A view, not a copy: on 25k nodes the copy alone costs more than the whole
    incremental re-layout.
    """
    return G.to_undirected(as_view=True) if G.is_directed() else G


def _simple_edges(
    G: nx.Graph, index: Mapping, nodes: Sequence
) -> tuple[list[tuple[int, int]], list[float]]:
    """Deduplicated, sorted, self-loop-free edge list in index space.

    Parallel edges (the graph may be a MultiGraph, and dedup/merge legitimately
    produces several relations between the same pair) collapse into one edge
    whose weight is the sum — one spring per pair, pulled proportionally to how
    many relations back it. Sorting keeps the igraph edge order independent of
    NetworkX's insertion order, which is what makes the layout reproducible.
    """
    weights: dict[tuple[int, int], float] = {}
    for source, target, data in G.edges(data=True):
        i, j = index.get(source), index.get(target)
        if i is None or j is None or i == j:
            continue
        if i > j:
            i, j = j, i
        try:
            weight = float(data.get("weight", 1.0))
        except (TypeError, ValueError):
            weight = 1.0
        if not math.isfinite(weight) or weight <= 0:
            weight = 1.0
        weights[(i, j)] = weights.get((i, j), 0.0) + weight
    edges = sorted(weights)
    return edges, [weights[e] for e in edges]


def _igraph_coords(
    node_count: int,
    edges: Sequence[tuple[int, int]],
    weights: Sequence[float],
    seed: int,
) -> list[Position] | None:
    """DrL coordinates from igraph, or None when igraph is unavailable.

    igraph draws from Python's ``random`` module, so the RNG is swapped for a
    private seeded one and restored afterwards — determinism without stomping
    on the caller's global random state (a build sets seeds of its own).
    """
    try:
        import igraph  # type: ignore[import-untyped]
    except ImportError:  # pragma: no cover - python-igraph is a hard dependency
        print(
            "[graphify] WARNING: python-igraph is not installed; falling back to "
            "the NetworkX spring layout, which is slow and low-quality above "
            f"{SPRING_LAYOUT_MAX_NODES} nodes. Install it with 'uv sync'.",
            file=sys.stderr,
        )
        return None

    graph = igraph.Graph(n=node_count, edges=list(edges), directed=False)
    scale = _drl_iteration_scale(node_count)
    options = "default" if scale >= 1.0 else _DrlOptions(scale)

    # igraph exposes no getter for the active generator; the `random` module is
    # its documented default, so that is what gets restored.
    igraph.set_random_number_generator(random.Random(seed))
    try:
        layout = graph.layout_drl(weights=list(weights) or None, options=options)
    except Exception as exc:  # pragma: no cover - defensive across igraph versions
        print(
            f"[graphify] WARNING: igraph DrL layout failed ({exc}); falling back "
            "to the NetworkX spring layout.",
            file=sys.stderr,
        )
        return None
    finally:
        igraph.set_random_number_generator(random)

    return [(float(x), float(y)) for x, y in layout.coords]


def _spring_coords(
    G: nx.Graph,
    nodes: Sequence,
    *,
    pos: dict | None = None,
    fixed: Sequence | None = None,
    seed: int = DEFAULT_SEED,
    iterations: int = 50,
) -> dict:
    """``nx.spring_layout`` on a stably ordered copy of ``G``.

    The copy exists so the result depends on the graph's *content* and not on
    the order nodes happened to be inserted in — NetworkX builds its adjacency
    matrix in iteration order (same trick as ``cluster.py``'s ``stable`` graph).
    """
    stable = nx.Graph()
    stable.add_nodes_from(nodes)
    index = {node: i for i, node in enumerate(nodes)}
    edges, weights = _simple_edges(G, index, nodes)
    for (i, j), weight in zip(edges, weights):
        stable.add_edge(nodes[i], nodes[j], weight=weight)

    kwargs: dict = {}
    # NetworkX >= 3.5 defaults to method="auto", which switches to an L-BFGS
    # energy minimizer above 500 nodes. That solver spends most of its budget
    # re-optimizing the pinned frame it is not allowed to move: on the
    # incremental path (198 free nodes anchored to a 1696-node boundary) it took
    # 4.2s versus 0.57s for the classic Fruchterman-Reingold. Ask for "force"
    # where the argument exists; older NetworkX only has that algorithm anyway.
    if "method" in inspect.signature(nx.spring_layout).parameters:
        kwargs["method"] = "force"

    try:
        return nx.spring_layout(
            stable,
            pos=pos,
            fixed=list(fixed) if fixed else None,
            seed=seed,
            iterations=iterations,
            **kwargs,
        )
    except ImportError:  # pragma: no cover - scipy missing, >=500 nodes
        # NetworkX only needs SciPy for its sparse path; igraph's grid-based FR
        # is the closest equivalent that is always available here.
        coords = _igraph_fr_coords(len(nodes), edges, weights, seed)
        if coords is None:
            raise
        return {node: coords[i] for i, node in enumerate(nodes)}


def _igraph_fr_coords(
    node_count: int,
    edges: Sequence[tuple[int, int]],
    weights: Sequence[float],
    seed: int,
) -> list[Position] | None:
    try:
        import igraph  # type: ignore[import-untyped]
    except ImportError:
        return None
    graph = igraph.Graph(n=node_count, edges=list(edges), directed=False)
    igraph.set_random_number_generator(random.Random(seed))
    try:
        layout = graph.layout_fruchterman_reingold(weights=list(weights) or None)
    finally:
        igraph.set_random_number_generator(random)
    return [(float(x), float(y)) for x, y in layout.coords]


def _normalize(coords: Sequence[Position]) -> list[Position]:
    """Center on the origin and scale the longer axis to ±LAYOUT_EXTENT.

    Aspect ratio is preserved — squashing one axis would misrepresent distances,
    and distance is the whole signal a map carries.
    """
    if not coords:
        return []
    xs = [c[0] for c in coords]
    ys = [c[1] for c in coords]
    cx = (min(xs) + max(xs)) / 2.0
    cy = (min(ys) + max(ys)) / 2.0
    half_span = max(max(xs) - min(xs), max(ys) - min(ys)) / 2.0
    factor = LAYOUT_EXTENT / half_span if half_span > 0 else 1.0
    return [
        (
            round((x - cx) * factor, COORD_PRECISION),
            round((y - cy) * factor, COORD_PRECISION),
        )
        for x, y in coords
    ]


def _full_layout(
    G: nx.Graph, nodes: Sequence, *, backend: str | None, seed: int
) -> dict:
    """Lay the whole graph out from scratch."""
    index = {node: i for i, node in enumerate(nodes)}
    edges, weights = _simple_edges(G, index, nodes)

    resolved = backend or (
        "igraph" if len(nodes) > SPRING_LAYOUT_MAX_NODES else "spring"
    )
    coords: list[Position] | None = None
    if resolved == "igraph":
        coords = _igraph_coords(len(nodes), edges, weights, seed)
    if coords is None:
        positions = _spring_coords(G, nodes, seed=seed)
        coords = [
            (float(positions[node][0]), float(positions[node][1])) for node in nodes
        ]

    return dict(zip(nodes, _normalize(coords)))


def _changed_neighborhood(
    G: nx.Graph,
    seeds: Iterable,
    *,
    depth: int = AFFECTED_DEPTH,
    relations: Iterable[str] = DEFAULT_AFFECTED_RELATIONS,
) -> set:
    """Nodes allowed to move because ``seeds`` changed — seeds included.

    The directed part reuses ``affected.affected_nodes`` (the same blast radius
    ``graphify affected`` reports) and is unioned with the plain undirected ball
    of the same depth, because a force layout is pulled by callees as much as by
    callers. On an *undirected* graph that ball is already a superset of the
    relation-filtered reverse walk, so ``affected_nodes`` is skipped there: it
    has no ``in_edges`` to use and degrades to an O(V·E) edge scan per visited
    node, which is minutes on a 25k-node graph.
    """
    undirected = _undirected_view(G)
    ball = {seed for seed in seeds if seed in G}
    frontier = set(ball)
    for _ in range(depth):
        following: set = set()
        for node in frontier:
            following.update(undirected.neighbors(node))
        frontier = following - ball
        if not frontier:
            break
        ball |= frontier

    if G.is_directed():
        relation_list = tuple(relations)
        for seed in list(ball & set(seeds)):
            for hit in affected_nodes(G, seed, relations=relation_list, depth=depth):
                ball.add(hit.node_id)
    return ball


def _free_nodes(G: nx.Graph, seeds: Iterable, node_count: int) -> set:
    """The widest blast radius that still fits inside :data:`MAX_FREE_FRACTION`.

    Depth 1 is the floor rather than a candidate: a changed node's immediate
    neighbours have to be free to move, otherwise its new edges get drawn across
    the map. Above that the depth shrinks as needed to keep the re-flow small.
    """
    ball: set = set()
    for depth in range(AFFECTED_DEPTH, 0, -1):
        ball = _changed_neighborhood(G, seeds, depth=depth)
        if len(ball) <= MAX_FREE_FRACTION * node_count:
            break
    return ball


def _seed_new_positions(
    G: nx.Graph,
    new_nodes: Sequence,
    known: Mapping,
) -> dict:
    """Place nodes that have no previous position.

    A new node lands next to its already-placed neighbors' centroid — it is part
    of that neighborhood, and dropping it at a random point would make the force
    pass drag it (and everything around it) across the map. A node with no
    placed neighbor at all is parked on the rim, where "new and unattached"
    reads correctly instead of being buried in the dense core.
    """
    if not known:
        return {}
    xs = [p[0] for p in known.values()]
    ys = [p[1] for p in known.values()]
    center = ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)
    radius = max(
        max(xs) - min(xs), max(ys) - min(ys), 1.0
    ) / 2.0

    undirected = _undirected_view(G)
    seeded: dict = {}
    for order, node in enumerate(new_nodes):
        angle = _GOLDEN_ANGLE * (order + 1)
        anchors = [known[n] for n in undirected.neighbors(node) if n in known]
        if anchors:
            base_x = sum(p[0] for p in anchors) / len(anchors)
            base_y = sum(p[1] for p in anchors) / len(anchors)
            offset = radius * _NEW_NODE_OFFSET
        else:
            base_x, base_y = center
            offset = radius * _RIM_OFFSET
        seeded[node] = (
            base_x + offset * math.cos(angle),
            base_y + offset * math.sin(angle),
        )
    return seeded


def _incremental_layout(
    G: nx.Graph,
    nodes: Sequence,
    prev_positions: Mapping,
    changed_nodes: Iterable | None,
    seed: int,
) -> dict | None:
    """Re-layout only what changed; return None to ask for a full layout."""
    known = {
        node: pos
        for node in nodes
        if (pos := _as_position(prev_positions.get(node))) is not None
    }
    if not known:
        return None

    new_nodes = [node for node in nodes if node not in known]
    seeds = set(new_nodes)
    seeds.update(node for node in (changed_nodes or ()) if node in G)
    if not seeds:
        # Nothing moved: the map is literally unchanged. This is the common case
        # on a rebuild with no edits and it must cost nothing.
        return dict(known)

    free = _free_nodes(G, seeds, len(nodes))
    if len(free) > MAX_INCREMENTAL_FRACTION * len(nodes):
        # The "change" reaches most of the graph — pinning the remainder would
        # only distort it. Better to redraw the map honestly.
        return None

    seeded = _seed_new_positions(G, new_nodes, known)
    positions = {**known, **seeded}
    result = {node: positions[node] for node in nodes if node in positions}

    undirected = _undirected_view(G)
    boundary = {
        neighbor
        for node in free
        for neighbor in undirected.neighbors(node)
        if neighbor not in free and neighbor in known
    }

    movable = [node for node in nodes if node in free and node in positions]
    if boundary and len(movable) + len(boundary) > 2:
        subgraph_nodes = movable + sorted(boundary, key=str)
        # Work in a unit frame centered on the affected patch: spring_layout's
        # force constants assume a ~unit domain, so feeding it raw LAYOUT_EXTENT
        # coordinates would collapse the free nodes into a dot.
        frame_center, frame_scale = _frame(positions, subgraph_nodes)
        local = {
            node: (
                (positions[node][0] - frame_center[0]) / frame_scale,
                (positions[node][1] - frame_center[1]) / frame_scale,
            )
            for node in subgraph_nodes
        }
        laid_out = _spring_coords(
            G.subgraph(subgraph_nodes),
            subgraph_nodes,
            pos=local,
            fixed=sorted(boundary, key=str),
            seed=seed,
        )
        for node in movable:
            x, y = laid_out[node]
            result[node] = (
                round(float(x) * frame_scale + frame_center[0], COORD_PRECISION),
                round(float(y) * frame_scale + frame_center[1], COORD_PRECISION),
            )
    else:
        for node in movable:
            x, y = result[node]
            result[node] = (round(float(x), COORD_PRECISION), round(float(y), COORD_PRECISION))

    # Pinned nodes are re-asserted from prev_positions verbatim: no rounding, no
    # float round-trip, no drift. Spatial memory is exact or it is not memory.
    for node in nodes:
        if node in known and node not in free:
            result[node] = known[node]
    return result


def _frame(positions: Mapping, subgraph_nodes: Sequence) -> tuple[Position, float]:
    xs = [positions[n][0] for n in subgraph_nodes]
    ys = [positions[n][1] for n in subgraph_nodes]
    center = ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)
    scale = max(max(xs) - min(xs), max(ys) - min(ys)) / 2.0
    return center, scale if scale > 0 else 1.0


def _as_position(value) -> Position | None:
    """Coerce a stored position to a finite (x, y) float pair, or None."""
    if value is None or isinstance(value, (str, bytes)):
        return None
    try:
        x, y = value
        x, y = float(x), float(y)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    return (x, y)


def compute_layout(
    G: nx.Graph,
    prev_positions: dict[str, tuple[float, float]] | None = None,
    *,
    changed_nodes: Iterable[str] | None = None,
    backend: str | None = None,
    seed: int = DEFAULT_SEED,
) -> dict[str, tuple[float, float]]:
    """Compute 2D positions for every node of ``G``.

    Args:
        G: the graph, as built by ``build.py`` / loaded by ``affected.load_graph``.
        prev_positions: ``{node_id: (x, y)}`` from the previous build (read off
            ``graph.json`` with :func:`positions_from_graph`). When given, nodes
            outside the changed neighborhood keep their exact previous
            coordinates so the map stays recognizable across rebuilds (5W D5).
        changed_nodes: node ids whose content changed since ``prev_positions``
            was produced. Nodes new to ``G`` are detected automatically; edits to
            an existing node's file are not visible from the graph alone, so the
            caller (watch/hook path) supplies them.
        backend: force ``"igraph"`` or ``"spring"``. Defaults to igraph DrL above
            :data:`SPRING_LAYOUT_MAX_NODES` nodes, spring below.
        seed: RNG seed; the same graph and seed always give the same map.

    Returns:
        ``{node_id: (x, y)}`` covering every node of ``G``. A full layout is
        normalized to ±:data:`LAYOUT_EXTENT`; an incremental one stays in the
        coordinate frame of ``prev_positions``.
    """
    # Sorting decouples the result from insertion order, so two builds that
    # discovered the same files in a different order still draw the same map.
    nodes = sorted(G.nodes(), key=str)
    if not nodes:
        return {}

    if prev_positions:
        incremental = _incremental_layout(
            G, nodes, prev_positions, changed_nodes, seed
        )
        if incremental is not None:
            return incremental

    return _full_layout(G, nodes, backend=backend, seed=seed)


def positions_from_graph(G: nx.Graph) -> dict[str, tuple[float, float]]:
    """Read previously stored ``x``/``y`` node attributes back out of a graph.

    Nodes without a (finite, numeric) pair are omitted — that is exactly the
    "no previous position" signal :func:`compute_layout` expects.
    """
    positions: dict = {}
    for node, data in G.nodes(data=True):
        if "x" not in data or "y" not in data:
            continue
        position = _as_position((data.get("x"), data.get("y")))
        if position is not None:
            positions[node] = position
    return positions


def apply_layout(G: nx.Graph, positions: Mapping[str, tuple[float, float]]) -> int:
    """Attach ``positions`` to ``G`` as ``x``/``y`` node attributes.

    Purely additive: no existing attribute is read or overwritten, and nodes
    without a position keep no ``x``/``y`` key at all, so a graph that never had
    a layout serializes exactly as it did before this module existed.
    Returns the number of nodes annotated.
    """
    annotated = 0
    for node, value in positions.items():
        if node not in G:
            continue
        position = _as_position(value)
        if position is None:
            continue
        G.nodes[node]["x"], G.nodes[node]["y"] = position
        annotated += 1
    return annotated


def sanitize_position_fields(node: dict) -> None:
    """Normalize a serialized node's ``x``/``y`` in place (used by ``to_json``).

    Coerces to plain floats (numpy scalars are not JSON-serializable) and drops
    the pair outright when it is absent, incomplete or non-finite — ``json.dump``
    would otherwise emit bare ``NaN``/``Infinity``, which no strict JSON parser
    (including every browser) accepts.
    """
    if "x" not in node and "y" not in node:
        return
    position = _as_position((node.get("x"), node.get("y")))
    if position is None:
        node.pop("x", None)
        node.pop("y", None)
        return
    node["x"], node["y"] = position
