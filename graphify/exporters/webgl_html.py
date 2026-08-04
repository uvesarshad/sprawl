"""webgl_html — WebGL graph exporter built on Sigma.js v3 + graphology.

Replaces the vis-network canvas of :mod:`graphify.exporters.html` for large
graphs. The old exporter stays untouched and reachable through ``--legacy-viz``.

Three properties the old exporter does not have:

* **No node cap.** ``html.py`` refuses (or degrades to a community-aggregated
  meta-graph) above ``MAX_NODES_FOR_VIZ = 5_000`` because vis-network runs a
  force simulation in the browser. Here the layout is already computed
  server-side by :mod:`graphify.layout`, so the browser only draws.
* **Zero network.** Both JS bundles are vendored under ``exporters/vendor/`` and
  inlined into the emitted file, so it opens from ``file://`` with no CDN, no
  dev server, and no build step. (``html.py`` pulls vis-network from unpkg.)
* **WebGL.** Sigma draws through WebGL rather than 2D canvas, which is what
  makes 25k+ nodes pan and zoom at 60 fps.

**The camera-ratio landmine (DECIDE-1 / T1.4).** Sigma v3's out-of-the-box
camera state is ``ratio: 1`` exactly, and at that *exact float value* the first
frame of a 25k-node graph takes **over 100 seconds**. Nudge it to 1.0001 and the
same frame takes 43 ms — a >2000x cliff measured and isolated in
``docs/plan/26-08-04-decide1-renderer-spike.md``. It needs edges present but is
otherwise independent of edge count, colour format and label rendering. This
module therefore never lets the camera sit at ratio 1: :func:`_safe_camera_ratio`
guards the emitted value, and the emitted JS re-guards it at runtime on every
camera update, so no interaction (double-click reset, wheel zoom, a future
``camera.animatedReset()``) can land back on it.

**Semantic zoom (T1.7).** Above :data:`SEMANTIC_ZOOM_MIN_NODES` nodes the file
opens on a *level-0* view: one tile per community, placed at the centroid of its
members, sized by member count, coloured from ``COMMUNITY_COLORS``. Zooming in
crosses :data:`LEVEL0_MAX_RATIO` and reveals file-level nodes (level 1); zooming
further crosses :data:`LEVEL1_MAX_RATIO` and reveals symbol nodes (level 2).
Clicking a tile expands that one community in place, keeping its neighbours as
tiles for context. See :func:`semantic_zoom_level` and :func:`_node_zoom_levels`.

XSS discipline is carried over verbatim from ``html.py``: labels pass through
:func:`~graphify.security.sanitize_label`, anything injected into markup is
``html.escape``d, and ``</`` is escaped to ``<\\/`` inside the embedded JSON so a
node label containing ``</script>`` cannot break out of its script tag.
"""
from __future__ import annotations

import html as _html
import json
import math
from pathlib import Path

import networkx as nx

from graphify.analyze import _node_community_map
from graphify.exporters.base import COMMUNITY_COLORS  # noqa: F401  (re-exported for callers)
from graphify.security import sanitize_label

# --------------------------------------------------------------------------
# Vendored renderer bundles
# --------------------------------------------------------------------------
# Both are prebuilt UMD files taken straight from the npm tarballs (see
# vendor/README.md for versions and hashes). Neither needs a bundler and neither
# contains a network reference — verified in T1.4 by intercepting every request
# from a cold Chrome profile loading the file from disk.
VENDOR_DIR = Path(__file__).resolve().parent / "vendor"
GRAPHOLOGY_BUNDLE = VENDOR_DIR / "graphology.umd.min.js"
SIGMA_BUNDLE = VENDOR_DIR / "sigma.min.js"

# --------------------------------------------------------------------------
# Camera
# --------------------------------------------------------------------------
#: Fit-to-viewport with a little margin. Sigma normalises node coordinates into
#: a unit box internally, so ratio 1 == "graph exactly fills the viewport" and
#: anything above 1 zooms out. 1.05 gives a 5% breathing margin around the
#: extents AND keeps us off the pathological exact-1.0 value.
DEFAULT_CAMERA_RATIO = 1.05
#: The value that must never be emitted. See the module docstring.
FORBIDDEN_CAMERA_RATIO = 1.0
#: What a caller-supplied 1.0 gets rewritten to — visually identical, 2000x faster.
CAMERA_RATIO_NUDGE = 1.0001

# Markers around the generated glue script. Tests use them to inspect the code
# *we* emit without tripping over `ratio:1` occurrences inside the minified
# vendor bundles (Sigma's own default lives in there, unavoidably).
GLUE_START_MARKER = "<!-- sprawl:glue:start -->"
GLUE_END_MARKER = "<!-- sprawl:glue:end -->"

MIN_NODE_SIZE = 2.0
MAX_NODE_SIZE = 14.0
#: Node coordinates are rounded to this many decimals before embedding. The
#: layout normalises to +/-1000, so 2 decimals is ~1e-5 of the extent: far below
#: a pixel at any usable zoom, and it shrinks the payload noticeably.
COORD_PRECISION = 2

# --------------------------------------------------------------------------
# Semantic zoom (T1.7 / PRD M1.3)
# --------------------------------------------------------------------------
#: Below this node count the file renders every node immediately and the whole
#: level machinery stays dormant — small graphs don't need the ceremony.
#:
#: 500 is a legibility number, not a performance one (T1.5 showed 25k nodes
#: render in 596 ms). Fit-to-viewport at 1440x900 with Sigma's
#: ``labelGridCellSize: 90`` / ``labelDensity: 0.5`` admits roughly
#: ``(1440/90) * (900/90) * 0.5 ~= 80`` labels; past a few hundred nodes the
#: overview is a label-less dot cloud and the community tiles carry strictly
#: more information than the thing they replace.
SEMANTIC_ZOOM_MIN_NODES = 500
#: One tile is not a map. Mirrors ``html.py``'s "Single community - aggregated
#: view not useful" bail-out on the old aggregated fallback.
SEMANTIC_ZOOM_MIN_COMMUNITIES = 2

#: Camera ratio boundaries. Sigma frames node coordinates into a unit box, so
#: ratio == fraction of the graph extent visible: 1.0 shows everything, 0.4
#: shows ~40% of it. Chosen empirically against the 2k fixture in Chrome:
#: * 0.40 — the point where ~13 of 34 communities fill the viewport, which is
#:   where individual file labels first stop colliding and start being useful.
#: * 0.10 — the point where a single community fills the viewport, i.e. where
#:   there is room for a file's symbols without them piling onto each other.
#: Ratio ABOVE ``LEVEL0_MAX_RATIO`` is level 0; between the two is level 1;
#: below ``LEVEL1_MAX_RATIO`` is level 2.
LEVEL0_MAX_RATIO = 0.40
LEVEL1_MAX_RATIO = 0.10
#: Fractional dead band around each boundary. Without it, a wheel notch that
#: lands within a rounding error of a threshold makes the level flicker between
#: two renders. +/-8% is ~one wheel notch at Sigma's default zoom step.
ZOOM_HYSTERESIS = 0.08

#: Community tiles are drawn much larger than nodes — they stand for hundreds
#: of them and must read as regions, not as a big node. Even the smallest tile
#: outranks the largest node (:data:`MAX_NODE_SIZE`), so the two never read as
#: the same kind of thing when both are on screen during a click-expand.
TILE_MIN_SIZE = 16.0
TILE_MAX_SIZE = 44.0
#: Tile node ids are namespaced so they cannot collide with real node ids
#: (:func:`_tile_prefix` grows the prefix if a graph somehow uses it already).
TILE_ID_PREFIX = "__community:"

#: Per-node detail level. Level 0 is the tiles themselves and is never a value
#: of the per-node ``level`` field.
LEVEL_FILE = 1
LEVEL_SYMBOL = 2


def semantic_zoom_level(
    ratio: float,
    current_level: int = 0,
    max_level: int = LEVEL_SYMBOL,
    level0_max_ratio: float = LEVEL0_MAX_RATIO,
    level1_max_ratio: float = LEVEL1_MAX_RATIO,
    hysteresis: float = ZOOM_HYSTERESIS,
) -> int:
    """Detail level for a camera ``ratio``, given the level currently displayed.

    This is the reference implementation of the rule the emitted JS applies on
    every ``camera.on('updated')``. The JS mirrors these five lines but reads
    its constants out of ``meta.semantic_zoom`` rather than duplicating them, so
    only the comparison — not the tuning — exists twice.

    ``current_level`` widens the band of the level already on screen by
    ``hysteresis``, so a camera parked on a boundary does not thrash between two
    levels. ``max_level`` caps the result at 1 for graphs with no symbol nodes,
    which is what makes level 2 a pass-through rather than a blank screen.
    """
    lower = current_level == 0
    t0 = level0_max_ratio * ((1 - hysteresis) if lower else (1 + hysteresis))
    t1 = level1_max_ratio * (
        (1 - hysteresis) if current_level <= LEVEL_FILE else (1 + hysteresis)
    )
    if ratio > t0:
        level = 0
    elif ratio > t1:
        level = LEVEL_FILE
    else:
        level = LEVEL_SYMBOL
    return min(level, max_level)


def _tile_prefix(node_ids) -> str:
    """A tile-id prefix guaranteed not to prefix any real node id."""
    prefix = TILE_ID_PREFIX
    ids = list(node_ids)
    while any(nid.startswith(prefix) for nid in ids):
        prefix = "_" + prefix
    return prefix


def _node_zoom_levels(G: nx.Graph) -> dict:
    """Split nodes into level 1 (files) and level 2 (symbols inside a file).

    The graph has no ``symbol`` node type to key off — ``validate.py``'s
    ``VALID_FILE_TYPES`` is ``code|document|paper|image|rationale|concept``, all
    of which describe the *file* a node came from. What distinguishes a symbol
    is structural: the AST extractor emits one file-hub node per source file
    (label == the file's basename or a directory-qualified suffix of its path,
    recognised by ``build._is_file_node_label``) plus one node per symbol it
    found inside, all sharing that ``source_file``.

    So: a node is level 2 when its ``source_file`` also contains a file-hub node
    and it is not that hub. Everything else — hubs, concept nodes, nodes with no
    ``source_file``, and symbols whose hub is missing from the graph — is
    level 1, because at level 1 *something* has to stand for that file. A graph
    where nothing is level 2 (no hubs, or one node per file) makes level 2 a
    pass-through: :func:`semantic_zoom_level` caps at 1 and zooming further just
    zooms.
    """
    from graphify.build import _is_file_node_label

    by_source: dict[str, list] = {}
    for node_id, data in G.nodes(data=True):
        source_file = str(data.get("source_file") or "")
        if source_file:
            by_source.setdefault(source_file, []).append(node_id)

    has_hub = {
        source_file: any(
            _is_file_node_label(str(G.nodes[n].get("label") or ""), source_file)
            for n in members
        )
        for source_file, members in by_source.items()
    }

    levels: dict = {}
    for node_id, data in G.nodes(data=True):
        source_file = str(data.get("source_file") or "")
        label = str(data.get("label") or "")
        if (
            source_file
            and has_hub.get(source_file)
            and not _is_file_node_label(label, source_file)
        ):
            levels[node_id] = LEVEL_SYMBOL
        else:
            levels[node_id] = LEVEL_FILE
    return levels


def _community_tiles(
    nodes: list[dict],
    edges: list[dict],
    labels_map: dict,
    prefix: str,
) -> tuple[list[dict], list[dict]]:
    """Aggregate the emitted nodes/edges into one tile per community.

    This is ``html.py``'s community meta-graph — the old above-the-cap
    consolation prize — promoted to level 0, with two additions it never had:
    a position (the centroid of the community's members, so zooming in lands
    the user where the tile was: 5W D5, spatial memory) and a size.
    """
    groups: dict[int, dict] = {}
    for node in nodes:
        cid = node["community"]
        group = groups.setdefault(cid, {"count": 0, "x": 0.0, "y": 0.0})
        group["count"] += 1
        group["x"] += node["x"]
        group["y"] += node["y"]

    max_count = max((g["count"] for g in groups.values()), default=1) or 1
    tiles = []
    for cid in sorted(groups):
        group = groups[cid]
        count = group["count"]
        size = TILE_MIN_SIZE + (TILE_MAX_SIZE - TILE_MIN_SIZE) * math.sqrt(
            count / max_count
        )
        tiles.append(
            {
                "id": f"{prefix}{cid}",
                "label": sanitize_label(labels_map.get(cid, f"Community {cid}")),
                "x": round(group["x"] / count, COORD_PRECISION),
                "y": round(group["y"] / count, COORD_PRECISION),
                "size": round(size, 2),
                "color": COMMUNITY_COLORS[cid % len(COMMUNITY_COLORS)],
                "community": cid,
                "member_count": count,
            }
        )

    node_community = {node["id"]: node["community"] for node in nodes}
    weights: dict[tuple[int, int], int] = {}
    for edge in edges:
        cu = node_community.get(edge["source"])
        cv = node_community.get(edge["target"])
        if cu is None or cv is None or cu == cv:
            continue
        key = (min(cu, cv), max(cu, cv))
        weights[key] = weights.get(key, 0) + 1

    max_weight = max(weights.values(), default=1) or 1
    tile_edges = [
        {
            "source": f"{prefix}{cu}",
            "target": f"{prefix}{cv}",
            "weight": weight,
            "size": round(0.5 + 3.5 * math.sqrt(weight / max_weight), 2),
        }
        for (cu, cv), weight in sorted(weights.items())
    ]
    return tiles, tile_edges


def _safe_camera_ratio(ratio: float | None = None) -> float:
    """Return a camera ratio guaranteed not to be the pathological exact 1.0.

    A non-finite or non-positive input falls back to :data:`DEFAULT_CAMERA_RATIO`;
    exactly 1.0 becomes :data:`CAMERA_RATIO_NUDGE`.
    """
    if ratio is None:
        ratio = DEFAULT_CAMERA_RATIO
    try:
        value = float(ratio)
    except (TypeError, ValueError):
        return DEFAULT_CAMERA_RATIO
    if not math.isfinite(value) or value <= 0.0:
        return DEFAULT_CAMERA_RATIO
    if value == FORBIDDEN_CAMERA_RATIO:
        return CAMERA_RATIO_NUDGE
    return value


def _js_safe(obj) -> str:
    """Serialize ``obj`` for embedding inside a ``<script>`` element.

    Identical treatment to ``html.py``: ``</`` becomes ``<\\/``. Inside JSON,
    ``<`` can only ever occur within a string literal, and ``\\/`` is a legal
    JSON string escape for ``/`` — so the result stays valid JSON *and* the HTML
    parser can no longer find a ``</script`` end-tag inside it.
    """
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def _read_bundle(path: Path) -> str:
    """Load a vendored UMD bundle, refusing anything that could close its tag."""
    try:
        source = path.read_text(encoding="utf-8")
    except OSError as exc:  # pragma: no cover - packaging error, not a code path
        raise FileNotFoundError(
            f"vendored renderer bundle missing: {path}. The WebGL exporter "
            f"inlines its JS so the output has zero network dependency; the "
            f"bundles ship in graphify/exporters/vendor/."
        ) from exc
    lowered = source.lower()
    if "</script" in lowered or "<!--" in lowered:  # pragma: no cover - defensive
        raise ValueError(
            f"vendored bundle {path.name} contains a sequence that would "
            f"terminate its <script> element; refusing to emit it"
        )
    return source


def _resolve_positions(G: nx.Graph, verbose: bool = True) -> dict:
    """Return ``{node_id: (x, y)}`` for every node of ``G``.

    Prefers the ``x``/``y`` attributes already written into ``graph.json`` by the
    layout stage. Only when they are missing or incomplete does it compute a
    layout here — passing whatever positions do exist as ``prev_positions`` so a
    partially-laid-out graph keeps its existing coordinate frame rather than
    jumping to a fresh one (5W D5, spatial memory).
    """
    from graphify.layout import compute_layout, positions_from_graph

    positions = positions_from_graph(G)
    if len(positions) >= G.number_of_nodes():
        return positions
    if verbose:
        missing = G.number_of_nodes() - len(positions)
        print(
            f"Computing layout for {missing} node(s) without stored positions "
            f"({G.number_of_nodes()} nodes total)..."
        )
    return compute_layout(G, prev_positions=positions or None)


def _build_payload(
    G: nx.Graph,
    communities: dict[int, list[str]],
    community_labels: dict[int, str] | None,
    member_counts: dict[int, int] | None,
    camera_ratio: float,
    verbose: bool,
    semantic_zoom: bool | None = None,
) -> dict:
    """Assemble the JSON blob the browser reads.

    Shape is deliberately flat and per-node-community-tagged so T1.8 can
    partition ``nodes``/``edges`` by ``community`` into lazy-loaded chunks
    without reshaping anything.
    """
    node_community = _node_community_map(communities)
    positions = _resolve_positions(G, verbose=verbose)
    degree = dict(G.degree())
    max_deg = max(degree.values(), default=1) or 1
    max_mc = (max(member_counts.values(), default=1) or 1) if member_counts else 1
    labels_map = community_labels or {}
    node_levels = _node_zoom_levels(G)

    nodes = []
    for node_id, data in G.nodes(data=True):
        position = positions.get(node_id)
        if position is None:
            # compute_layout covers every node, so this only fires if a caller
            # handed us positions itself. Skipping beats emitting a node Sigma
            # would reject at construction time and abort the whole render on.
            continue
        cid = node_community.get(node_id, 0)
        deg = degree.get(node_id, 1)
        if member_counts:
            size = MIN_NODE_SIZE + (MAX_NODE_SIZE - MIN_NODE_SIZE) * math.sqrt(
                member_counts.get(cid, 1) / max_mc
            )
        else:
            size = MIN_NODE_SIZE + (MAX_NODE_SIZE - MIN_NODE_SIZE) * math.sqrt(
                deg / max_deg
            )
        nodes.append(
            {
                "id": str(node_id),
                "label": sanitize_label(data.get("label", node_id)),
                "x": round(float(position[0]), COORD_PRECISION),
                "y": round(float(position[1]), COORD_PRECISION),
                "size": round(size, 2),
                "color": COMMUNITY_COLORS[cid % len(COMMUNITY_COLORS)],
                # First-class per-node community id — this is the partition key
                # T1.8 will chunk on. Do not fold it into a nested object.
                "community": cid,
                "community_name": sanitize_label(
                    labels_map.get(cid, f"Community {cid}")
                ),
                "source_file": sanitize_label(str(data.get("source_file") or "")),
                "source_location": sanitize_label(str(data.get("source_location") or "")),
                "file_type": data.get("file_type", ""),
                "degree": deg,
                # Semantic-zoom detail level: 1 == shown from level 1 onward
                # (file/concept), 2 == symbol inside a file, revealed at level 2.
                "level": node_levels.get(node_id, LEVEL_FILE),
            }
        )

    present = {n["id"] for n in nodes}
    edges = []
    for u, v, data in G.edges(data=True):
        # Restore the original edge direction stashed by build.py: undirected
        # NetworkX canonicalises endpoint order, which flips `calls` and
        # `rationale_for` in the rendered graph (#563).
        src = str(data.get("_src", u))
        tgt = str(data.get("_tgt", v))
        if src not in present or tgt not in present:
            continue
        confidence = data.get("confidence", "EXTRACTED")
        edges.append(
            {
                "source": src,
                "target": tgt,
                "relation": sanitize_label(str(data.get("relation", ""))),
                "confidence": sanitize_label(str(confidence)),
                "size": 0.6 if confidence == "EXTRACTED" else 0.3,
            }
        )

    legend = []
    for cid in sorted(labels_map.keys()):
        count = (
            member_counts.get(cid, len(communities.get(cid, [])))
            if member_counts
            else len(communities.get(cid, []))
        )
        legend.append(
            {
                "cid": cid,
                "color": COMMUNITY_COLORS[cid % len(COMMUNITY_COLORS)],
                "label": sanitize_label(labels_map.get(cid, f"Community {cid}")),
                "count": count,
            }
        )

    # ----------------------------------------------------------------------
    # Semantic zoom (T1.7). `member_counts` means the caller already handed us
    # an aggregated community meta-graph, so its "nodes" *are* the tiles —
    # aggregating them again would be a level 0 of a level 0.
    # ----------------------------------------------------------------------
    distinct_communities = len({node["community"] for node in nodes})
    auto_enable = (
        len(nodes) > SEMANTIC_ZOOM_MIN_NODES
        and distinct_communities >= SEMANTIC_ZOOM_MIN_COMMUNITIES
        and not member_counts
    )
    enabled = auto_enable if semantic_zoom is None else bool(semantic_zoom)
    if enabled and distinct_communities < SEMANTIC_ZOOM_MIN_COMMUNITIES:
        enabled = False

    tiles: list[dict] = []
    tile_edges: list[dict] = []
    prefix = _tile_prefix(node["id"] for node in nodes)
    if enabled:
        tiles, tile_edges = _community_tiles(nodes, edges, labels_map, prefix)

    symbol_count = sum(1 for node in nodes if node["level"] == LEVEL_SYMBOL)
    max_level = LEVEL_SYMBOL if symbol_count else LEVEL_FILE

    return {
        "meta": {
            "node_count": len(nodes),
            "edge_count": len(edges),
            "community_count": len(communities),
            "semantic_zoom": {
                "enabled": enabled,
                # Everything below is emitted whether or not zoom is enabled so
                # the JS never has to carry a second set of defaults.
                "min_nodes": SEMANTIC_ZOOM_MIN_NODES,
                "level0_max_ratio": LEVEL0_MAX_RATIO,
                "level1_max_ratio": LEVEL1_MAX_RATIO,
                "hysteresis": ZOOM_HYSTERESIS,
                "max_level": max_level,
                "has_symbol_level": bool(symbol_count),
                "tile_prefix": prefix,
                "initial_level": 0 if enabled else max_level,
                "level_counts": {
                    "0": len(tiles),
                    "1": len(nodes) - symbol_count,
                    "2": symbol_count,
                },
            },
            # Read by the glue script instead of being hardcoded there, so the
            # regression test can assert on parsed data rather than on a regex
            # over minified JS. Guarded on both sides regardless.
            "camera_ratio": camera_ratio,
            "renderer": "sigma-v3",
        },
        "nodes": nodes,
        "edges": edges,
        "tiles": tiles,
        "tile_edges": tile_edges,
        "legend": legend,
    }


def _styles() -> str:
    return """<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body { height: 100%; }
  body { background: #0f0f1a; color: #e0e0e0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; display: flex; height: 100vh; overflow: hidden; }
  #graph { flex: 1; position: relative; min-width: 0; }
  #graph canvas { display: block; }
  #sidebar { width: 280px; background: #1a1a2e; border-left: 1px solid #2a2a4e; display: flex; flex-direction: column; overflow: hidden; }
  #sidebar-header { padding: 12px 14px; border-bottom: 1px solid #2a2a4e; font-size: 12px; text-transform: uppercase; letter-spacing: 0.05em; color: #aaa; }
  #sidebar-slot { flex: 1; overflow-y: auto; display: flex; flex-direction: column; min-height: 0; }
  #search-wrap { padding: 12px; border-bottom: 1px solid #2a2a4e; position: relative; }
  #search { width: 100%; background: #0f0f1a; border: 1px solid #3a3a5e; color: #e0e0e0; padding: 7px 10px; border-radius: 6px; font-size: 13px; outline: none; }
  #search:focus { border-color: #4E79A7; }
  #search-results { max-height: 160px; overflow-y: auto; padding: 4px 12px; border-bottom: 1px solid #2a2a4e; display: none; }
  .search-item { padding: 4px 6px; cursor: pointer; border-radius: 4px; font-size: 12px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .search-item:hover { background: #2a2a4e; }
  #info-panel { padding: 14px; border-bottom: 1px solid #2a2a4e; }
  #info-panel h3 { font-size: 12px; color: #aaa; margin-bottom: 8px; text-transform: uppercase; letter-spacing: 0.05em; }
  #info-content { font-size: 13px; color: #ccc; line-height: 1.6; word-break: break-word; }
  #info-content .field { margin-bottom: 4px; }
  #info-content .field b { color: #e0e0e0; }
  .empty { color: #555; font-style: italic; }
  .neighbor-link { display: block; padding: 2px 6px; margin: 2px 0; border-radius: 3px; cursor: pointer; font-size: 12px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; border-left: 3px solid #333; }
  .neighbor-link:hover { background: #2a2a4e; }
  #neighbors-list { max-height: 160px; overflow-y: auto; margin-top: 4px; }
  #legend-wrap { padding: 12px; border-bottom: 1px solid #2a2a4e; }
  #legend-wrap h3 { font-size: 12px; color: #aaa; margin-bottom: 10px; text-transform: uppercase; letter-spacing: 0.05em; }
  .legend-item { display: flex; align-items: center; gap: 8px; padding: 4px 0; cursor: pointer; border-radius: 4px; font-size: 12px; }
  .legend-item:hover { background: #2a2a4e; padding-left: 4px; }
  .legend-item.dimmed { opacity: 0.35; }
  .legend-dot { width: 12px; height: 12px; border-radius: 50%; flex-shrink: 0; }
  .legend-label { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .legend-count { color: #666; font-size: 11px; }
  #legend-controls { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; padding: 4px 0; }
  #legend-controls label { display: flex; align-items: center; gap: 6px; cursor: pointer; font-size: 12px; color: #aaa; user-select: none; }
  #legend-controls label:hover { color: #e0e0e0; }
  .legend-cb, #select-all-cb { appearance: none; -webkit-appearance: none; width: 14px; height: 14px; border: 1.5px solid #3a3a5e; border-radius: 3px; background: #0f0f1a; cursor: pointer; position: relative; flex-shrink: 0; }
  .legend-cb:checked, #select-all-cb:checked { background: #4E79A7; border-color: #4E79A7; }
  .legend-cb:checked::after, #select-all-cb:checked::after { content: ''; position: absolute; left: 3.5px; top: 1px; width: 4px; height: 7px; border: solid #fff; border-width: 0 2px 2px 0; transform: rotate(45deg); }
  #select-all-cb:indeterminate { background: #4E79A7; border-color: #4E79A7; }
  #select-all-cb:indeterminate::after { content: ''; position: absolute; left: 2px; top: 5px; width: 8px; height: 2px; background: #fff; border: none; transform: none; }
  #stats { padding: 10px 14px; border-top: 1px solid #2a2a4e; font-size: 11px; color: #555; }
  #loading { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; background: #0f0f1a; color: #666; font-size: 13px; z-index: 10; }
  #loading.hidden { display: none; }
  #error { position: absolute; left: 16px; top: 16px; right: 16px; padding: 10px 12px; background: #3b1220; border: 1px solid #7f1d1d; color: #fca5a5; font-size: 12px; border-radius: 6px; display: none; white-space: pre-wrap; z-index: 20; }
  #zoom-hud { position: absolute; left: 14px; top: 14px; z-index: 15; display: flex; align-items: center; gap: 8px; padding: 6px 8px 6px 10px; background: rgba(26, 26, 46, 0.86); border: 1px solid #2a2a4e; border-radius: 8px; font-size: 12px; color: #ccc; user-select: none; }
  #zoom-levels { display: flex; align-items: center; gap: 4px; }
  .zoom-step { padding: 3px 8px; border-radius: 5px; color: #666; white-space: nowrap; }
  .zoom-step.active { background: #4E79A7; color: #fff; }
  .zoom-step.disabled { opacity: 0.35; }
  .zoom-sep { color: #3a3a5e; }
  #zoom-reset { background: #0f0f1a; border: 1px solid #3a3a5e; color: #aaa; font: inherit; padding: 3px 9px; border-radius: 5px; cursor: pointer; }
  #zoom-reset:hover { border-color: #4E79A7; color: #e0e0e0; }
</style>"""


def _zoom_hud(meta: dict) -> str:
    """The level indicator + "back to overview" control, or nothing.

    Emitted only when semantic zoom is on: a small graph shows every node
    already, and a HUD announcing a single level would be noise.
    """
    zoom = meta.get("semantic_zoom", {})
    if not zoom.get("enabled"):
        return ""
    counts = zoom.get("level_counts", {})
    max_level = zoom.get("max_level", LEVEL_SYMBOL)
    steps = [
        ("Regions", counts.get("0", 0), 0),
        ("Files", counts.get("1", 0), 1),
        ("Symbols", counts.get("2", 0), 2),
    ]
    rendered = []
    for index, (name, count, level) in enumerate(steps):
        classes = "zoom-step" + (" disabled" if level > max_level else "")
        if index:
            rendered.append('<span class="zoom-sep">&rsaquo;</span>')
        rendered.append(
            f'<span class="{classes}">{_html.escape(name)} '
            f"{_html.escape(str(count))}</span>"
        )
    return (
        '  <div id="zoom-hud">\n'
        f'    <div id="zoom-levels">{"".join(rendered)}</div>\n'
        '    <button id="zoom-reset" type="button">Overview</button>\n'
        "  </div>\n"
    )


def _glue_script(camera_ratio: float) -> str:
    """The ~90 lines of glue between the embedded payload and Sigma.

    Everything data-dependent is read out of the JSON payload; this string is
    constant apart from the fallback ratio, so it stays greppable and diffable.
    """
    fallback_ratio = repr(_safe_camera_ratio(camera_ratio))
    return f"""<script>
(function () {{
  'use strict';

  var loadingEl = document.getElementById('loading');
  var errorEl = document.getElementById('error');

  function fail(err) {{
    if (loadingEl) loadingEl.classList.add('hidden');
    if (errorEl) {{
      errorEl.style.display = 'block';
      // textContent, never innerHTML: the message can quote graph data.
      errorEl.textContent = 'Render failed: ' + (err && err.message ? err.message : String(err));
    }}
    throw err;
  }}

  // HTML-escape helper, kept for T1.6's sidebar. Nothing in this file builds
  // markup from graph data — the info panel writes through textContent — but
  // any future innerHTML use must route through here.
  function esc(s) {{
    return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }}

  try {{
    var t0 = (window.performance && performance.now) ? performance.now() : Date.now();
    var DATA = JSON.parse(document.getElementById('graph-data').textContent);

    var graph = new graphology.Graph({{ type: 'mixed', multi: false }});
    var i, n, e;
    for (i = 0; i < DATA.nodes.length; i++) {{
      n = DATA.nodes[i];
      graph.addNode(n.id, {{
        label: n.label, x: n.x, y: n.y, size: n.size, color: n.color,
        community: n.community, community_name: n.community_name,
        source_file: n.source_file, source_location: n.source_location,
        file_type: n.file_type, degree: n.degree, level: n.level
      }});
    }}
    for (i = 0; i < DATA.edges.length; i++) {{
      e = DATA.edges[i];
      // mergeEdge, not addEdge: parallel/duplicate pairs collapse instead of
      // throwing and aborting the whole render.
      graph.mergeEdge(e.source, e.target, {{
        size: e.size, color: '#2f3350', relation: e.relation, confidence: e.confidence
      }});
    }}

    // ---------------------------------------------------------------------
    // T1.7 semantic zoom — level-0 community tiles live in the SAME graphology
    // graph as the real nodes, distinguished by `isTile`. Two reasons: Sigma
    // frames one coordinate system per graph, so tiles drawn from a second
    // graph could not stay registered with the nodes they stand for; and every
    // tile centroid is inside the real nodes' bounding box, so adding them
    // cannot move anything already on screen.
    // ---------------------------------------------------------------------
    var SZ = (DATA.meta && DATA.meta.semantic_zoom) || {{ enabled: false }};
    var tiles = DATA.tiles || [];
    if (SZ.enabled) {{
      for (i = 0; i < tiles.length; i++) {{
        n = tiles[i];
        graph.addNode(n.id, {{
          label: n.label, x: n.x, y: n.y, size: n.size, color: n.color,
          community: n.community, community_name: n.label,
          member_count: n.member_count, isTile: true, level: 0
        }});
      }}
      var tileEdges = DATA.tile_edges || [];
      for (i = 0; i < tileEdges.length; i++) {{
        e = tileEdges[i];
        graph.mergeEdge(e.source, e.target, {{
          size: e.size, color: '#39406b', weight: e.weight, isTile: true
        }});
      }}
    }}

    var renderer = new Sigma(graph, document.getElementById('graph'), {{
      renderLabels: true,
      labelColor: {{ color: '#d5d5e5' }},
      labelSize: 11,
      labelWeight: '500',
      labelFont: '-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
      labelRenderedSizeThreshold: 8,
      labelDensity: 0.5,
      labelGridCellSize: 90,
      defaultNodeColor: '#4E79A7',
      defaultEdgeColor: '#2f3350',
      enableEdgeEvents: false,
      zIndex: false,
      minCameraRatio: 0.005,
      maxCameraRatio: 12,
      allowInvalidContainer: true
    }});

    var camera = renderer.getCamera();

    // ---------------------------------------------------------------------
    // T1.4 SPIKE FINDING — DO NOT REMOVE.
    // Sigma v3's default camera state is ratio exactly 1.0. At that exact float
    // value the first frame of a 25k-node graph takes >100 SECONDS; at 1.0001
    // it takes 43 ms. Setting an explicit ratio here (which we want anyway, to
    // fit the graph with a margin) avoids it, and the guard below makes sure no
    // later interaction or API call can drift back onto it.
    // ---------------------------------------------------------------------
    var ratio = (DATA.meta && DATA.meta.camera_ratio) || {fallback_ratio};
    if (!isFinite(ratio) || ratio <= 0 || ratio === 1) ratio = {fallback_ratio};
    camera.setState({{ x: 0.5, y: 0.5, ratio: ratio, angle: 0 }});

    // -----------------------------------------------------------------------
    // T1.7 semantic zoom state.
    //
    //   level 0  communities as tiles          ratio >  level0_max_ratio
    //   level 1  file / concept nodes          level1_max_ratio < ratio <= level0_max_ratio
    //   level 2  symbols inside those files    ratio <= level1_max_ratio
    //
    // `expanded` is the click-to-peek override: a community in it renders its
    // file nodes even while the camera is still at level-0 ratio, so clicking
    // one tile explodes that region while its neighbours stay tiles for
    // context, instead of dropping the user into an isolated subgraph.
    // -----------------------------------------------------------------------
    var currentLevel = SZ.enabled ? (SZ.initial_level || 0) : (SZ.max_level || 2);
    var expanded = new Set();

    // Mirror of webgl_html.semantic_zoom_level() — the Python reference
    // implementation that the tests pin. Constants come from SZ, never from
    // literals here, so the tuning lives in exactly one place.
    function levelForRatio(r, current) {{
      var h = SZ.hysteresis;
      var t0 = SZ.level0_max_ratio * (current === 0 ? (1 - h) : (1 + h));
      var t1 = SZ.level1_max_ratio * (current <= 1 ? (1 - h) : (1 + h));
      var lvl = r > t0 ? 0 : (r > t1 ? 1 : 2);
      return Math.min(lvl, SZ.max_level);
    }}

    // How much detail community `cid` shows right now.
    function levelOf(cid) {{
      if (currentLevel === 0 && expanded.has(cid)) return 1;
      return currentLevel;
    }}

    // Single visibility rule, shared by both reducers so an edge can never
    // outlive the node it hangs off.
    function isVisible(nodeId, data) {{
      if (hiddenCommunities.has(data.community)) return false;
      if (!SZ.enabled) return true;
      // Search hits and the selected node stay visible at any level — search
      // spans every node in the graph, not just the ones the level reveals.
      if (nodeId === selectedNode) return true;
      if (searchMatches && searchMatches.has(nodeId)) return true;
      var lvl = levelOf(data.community);
      if (data.isTile) return lvl === 0;
      return data.level <= lvl;
    }}

    function applyLevel(next) {{
      if (next === currentLevel) return;
      currentLevel = next;
      updateZoomHud();
      renderer.refresh();
    }}

    camera.on('updated', function (state) {{
      if (state.ratio === 1) camera.setState({{ ratio: 1.0000001 }});
      if (SZ.enabled) applyLevel(levelForRatio(state.ratio, currentLevel));
    }});

    // -----------------------------------------------------------------------
    // T1.6 sidebar state. All three interact through the shared node/edge
    // reducers below rather than mutating the graphology graph directly, so
    // hide/highlight is purely a render-time concern and never touches DATA.
    // -----------------------------------------------------------------------
    var selectedNode = null;
    var searchMatches = null; // Set<nodeId> | null (null == no active search)
    var hiddenCommunities = new Set();

    var infoEl = document.getElementById('info-content');

    function neighborColor(nid) {{
      var attrs = graph.getNodeAttributes(nid);
      return (attrs && attrs.color) || '#555';
    }}

    // Populates the info panel via textContent/createElement only — node
    // labels, source paths and community names are graph-derived (ultimately
    // user-controlled, e.g. via `graphify add`), so nothing here ever touches
    // innerHTML.
    function showInfo(nodeId) {{
      var a = graph.getNodeAttributes(nodeId);
      if (!a) return;
      infoEl.textContent = '';

      var nameRow = document.createElement('div');
      nameRow.className = 'field';
      var b = document.createElement('b');
      b.textContent = String(a.label);
      nameRow.appendChild(b);
      infoEl.appendChild(nameRow);

      var sourceText = a.source_file || '-';
      if (a.source_location) sourceText += ':' + a.source_location;

      [['Type', a.file_type || 'unknown'],
       ['Community', a.community_name],
       ['Source', sourceText],
       ['Degree', a.degree]].forEach(function (pair) {{
        var row = document.createElement('div');
        row.className = 'field';
        row.textContent = pair[0] + ': ' + pair[1];
        infoEl.appendChild(row);
      }});

      var neighborIds = graph.neighbors(nodeId);
      if (neighborIds.length) {{
        var heading = document.createElement('div');
        heading.className = 'field';
        heading.style.marginTop = '8px';
        heading.style.color = '#aaa';
        heading.style.fontSize = '11px';
        heading.textContent = 'Neighbors (' + neighborIds.length + ')';
        infoEl.appendChild(heading);

        var list = document.createElement('div');
        list.id = 'neighbors-list';
        neighborIds.forEach(function (nid) {{
          var nAttrs = graph.getNodeAttributes(nid);
          var link = document.createElement('div');
          link.className = 'neighbor-link';
          link.style.borderLeftColor = neighborColor(nid);
          link.textContent = nAttrs ? nAttrs.label : nid;
          link.dataset.nid = nid;
          list.appendChild(link);
        }});
        infoEl.appendChild(list);
      }}

      selectedNode = nodeId;
      renderer.refresh();
    }}

    // The level-0 counterpart of showInfo: a tile stands for a whole community,
    // so it gets member/edge counts instead of a source location. Same
    // createElement/textContent discipline — the label is graph-derived.
    function showTileInfo(tileId) {{
      var a = graph.getNodeAttributes(tileId);
      if (!a) return;
      infoEl.textContent = '';

      var nameRow = document.createElement('div');
      nameRow.className = 'field';
      var b = document.createElement('b');
      b.textContent = String(a.label);
      nameRow.appendChild(b);
      infoEl.appendChild(nameRow);

      [['Type', 'community region'],
       ['Members', a.member_count],
       ['Neighbor regions', graph.neighbors(tileId).length]].forEach(function (pair) {{
        var row = document.createElement('div');
        row.className = 'field';
        row.textContent = pair[0] + ': ' + pair[1];
        infoEl.appendChild(row);
      }});

      selectedNode = null;
    }}

    // Neighbor links use a data attribute + one delegated listener, mirroring
    // html.py's #1838 fix: dropping a stringified id unescaped into an inline
    // handler is how a hostile label/id becomes stored XSS. Delegation also
    // survives showInfo() rebuilding #neighbors-list from scratch each call.
    document.addEventListener('click', function (e) {{
      var el = e.target.closest('.neighbor-link');
      if (el && el.dataset.nid !== undefined) goToNode(el.dataset.nid);
    }});

    // Jumps the camera to a node using Sigma's framed display coordinates
    // (not the raw graph x/y, which live in layout space, not camera space)
    // and opens its info panel.
    function goToNode(nodeId) {{
      var display = renderer.getNodeDisplayData(nodeId);
      if (!display) return;
      // Reveal on the way in: a search hit three levels down must not land the
      // camera on a node the level rule is still hiding. Expanding its
      // community covers the level-0 case; `selectedNode` (set by showInfo)
      // covers the node itself at any level.
      if (SZ.enabled) {{
        var attrs = graph.getNodeAttributes(nodeId);
        if (attrs) expanded.add(attrs.community);
      }}
      // Land at full detail so the node arrives with its real neighbourhood
      // around it, not alone on a field of tiles.
      var deep = SZ.enabled ? SZ.level1_max_ratio * 0.8 : 0.2;
      var targetRatio = Math.min(camera.getState().ratio, deep);
      camera.animate(
        {{ x: display.x, y: display.y, ratio: targetRatio }},
        {{ duration: 500 }}
      );
      showInfo(nodeId);
    }}

    // Clicking a level-0 tile frames that community and expands it in place.
    // The target ratio is derived from the community's own on-screen extent so
    // a 600-node region and a 12-node one both end up framed, but it is held
    // just above the level-0 boundary on purpose: a click is "open this
    // region", and it should leave the neighbouring regions as tiles for
    // context rather than exploding the whole graph. Explode-everything is what
    // the wheel does — two affordances, two outcomes.
    function zoomIntoCommunity(cid) {{
      var members = graph.filterNodes(function (nid, data) {{
        return !data.isTile && data.community === cid;
      }});
      var minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
      members.forEach(function (nid) {{
        var d = renderer.getNodeDisplayData(nid);
        if (!d) return;
        if (d.x < minX) minX = d.x;
        if (d.x > maxX) maxX = d.x;
        if (d.y < minY) minY = d.y;
        if (d.y > maxY) maxY = d.y;
      }});
      expanded.add(cid);
      updateZoomHud();
      renderer.refresh();
      if (!isFinite(minX)) return;
      var span = Math.max(maxX - minX, maxY - minY, 0.01) * 1.25;
      // Clear of the hysteresis band around level0_max_ratio, so the expanded
      // community does not immediately trip the global level change.
      var floor = SZ.level0_max_ratio * (1 + SZ.hysteresis) * 1.02;
      span = Math.min(Math.max(span, floor), 1.05);
      if (span === 1) span = 1.0001;  // never the pathological ratio
      camera.animate(
        {{ x: (minX + maxX) / 2, y: (minY + maxY) / 2, ratio: span }},
        {{ duration: 600 }}
      );
    }}

    renderer.on('clickNode', function (ev) {{
      var attrs = graph.getNodeAttributes(ev.node);
      if (attrs && attrs.isTile) {{
        showTileInfo(ev.node);
        zoomIntoCommunity(attrs.community);
        return;
      }}
      showInfo(ev.node);
    }});
    renderer.on('enterNode', function () {{ document.body.style.cursor = 'pointer'; }});
    renderer.on('leaveNode', function () {{ document.body.style.cursor = 'default'; }});
    renderer.on('clickStage', function () {{
      selectedNode = null;
      renderer.refresh();
    }});

    // -------------------------------------------------------------------
    // Search — filters/highlights nodes by label as you type; selecting a
    // result jumps the camera to it (goToNode) the same way a neighbor or
    // legend click does.
    // -------------------------------------------------------------------
    var searchInput = document.getElementById('search');
    var searchResults = document.getElementById('search-results');

    function clearSearch() {{
      searchInput.value = '';
      searchResults.textContent = '';
      searchResults.style.display = 'none';
      searchMatches = null;
      renderer.refresh();
    }}

    searchInput.addEventListener('input', function () {{
      var q = searchInput.value.toLowerCase().trim();
      searchResults.textContent = '';
      if (!q) {{
        searchResults.style.display = 'none';
        searchMatches = null;
        renderer.refresh();
        return;
      }}
      var matches = DATA.nodes.filter(function (n) {{
        return n.label.toLowerCase().indexOf(q) !== -1;
      }}).slice(0, 20);
      searchMatches = new Set(matches.map(function (n) {{ return n.id; }}));
      renderer.refresh();
      if (!matches.length) {{
        searchResults.style.display = 'none';
        return;
      }}
      searchResults.style.display = 'block';
      matches.forEach(function (n) {{
        var el = document.createElement('div');
        el.className = 'search-item';
        el.textContent = n.label;
        el.style.borderLeft = '3px solid ' + n.color;
        el.style.paddingLeft = '8px';
        el.addEventListener('click', function () {{
          goToNode(n.id);
          clearSearch();
        }});
        searchResults.appendChild(el);
      }});
    }});
    document.addEventListener('click', function (e) {{
      if (!searchResults.contains(e.target) && e.target !== searchInput) {{
        searchResults.style.display = 'none';
      }}
    }});

    // -------------------------------------------------------------------
    // Community legend — checkbox per community (mirrors html.py's UX);
    // unchecking hides that community's nodes (and their incident edges)
    // via the reducers below. Built with createElement/textContent only:
    // community_name is sanitize_label()'d graph data, not a literal.
    // -------------------------------------------------------------------
    var legendEl = document.getElementById('legend');
    var selectAllCb = document.getElementById('select-all-cb');

    function updateSelectAllState() {{
      var total = DATA.legend.length;
      var hidden = hiddenCommunities.size;
      selectAllCb.checked = hidden === 0;
      selectAllCb.indeterminate = hidden > 0 && hidden < total;
    }}

    DATA.legend.forEach(function (c) {{
      var item = document.createElement('div');
      item.className = 'legend-item';

      var cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.className = 'legend-cb';
      cb.checked = true;
      cb.addEventListener('change', function (e) {{
        e.stopPropagation();
        if (cb.checked) {{
          hiddenCommunities.delete(c.cid);
          item.classList.remove('dimmed');
        }} else {{
          hiddenCommunities.add(c.cid);
          item.classList.add('dimmed');
        }}
        updateSelectAllState();
        renderer.refresh();
      }});

      var dot = document.createElement('div');
      dot.className = 'legend-dot';
      dot.style.background = c.color;

      var label = document.createElement('span');
      label.className = 'legend-label';
      label.textContent = c.label;

      var count = document.createElement('span');
      count.className = 'legend-count';
      count.textContent = String(c.count);

      item.appendChild(cb);
      item.appendChild(dot);
      item.appendChild(label);
      item.appendChild(count);

      item.addEventListener('click', function (e) {{
        if (e.target === cb) return;
        cb.checked = !cb.checked;
        cb.dispatchEvent(new Event('change'));
      }});

      legendEl.appendChild(item);
    }});

    selectAllCb.addEventListener('change', function () {{
      var hide = !selectAllCb.checked;
      document.querySelectorAll('.legend-item').forEach(function (item) {{
        item.classList.toggle('dimmed', hide);
      }});
      document.querySelectorAll('.legend-cb').forEach(function (cb) {{
        cb.checked = !hide;
      }});
      DATA.legend.forEach(function (c) {{
        if (hide) hiddenCommunities.add(c.cid); else hiddenCommunities.delete(c.cid);
      }});
      updateSelectAllState();
      renderer.refresh();
    }});

    // -------------------------------------------------------------------
    // Reducers — the single place hide/highlight state actually reaches the
    // canvas. Sigma calls these per node/edge on every render, so toggling
    // `hiddenCommunities`/`searchMatches`/`selectedNode` above and calling
    // renderer.refresh() is all any interaction needs to do.
    // -------------------------------------------------------------------
    renderer.setSetting('nodeReducer', function (node, data) {{
      var res = Object.assign({{}}, data);
      if (!isVisible(node, data)) {{
        res.hidden = true;
        return res;
      }}
      if (data.isTile) {{
        // Tiles always label themselves — a region with no name is a blob, and
        // naming the regions is the entire point of level 0.
        res.forceLabel = true;
        res.zIndex = 1;
        return res;
      }}
      if (searchMatches) {{
        if (searchMatches.has(node)) {{
          res.zIndex = 1;
          res.forceLabel = true;
        }} else {{
          res.color = '#23233a';
          res.label = '';
        }}
      }}
      if (selectedNode === node) {{
        res.zIndex = 2;
        res.forceLabel = true;
        res.highlighted = true;
      }}
      return res;
    }});
    renderer.setSetting('edgeReducer', function (edge, data) {{
      var res = Object.assign({{}}, data);
      var extremities = graph.extremities(edge);
      // Same predicate as the nodes, so an edge is never left dangling off a
      // node the current level has hidden.
      if (!isVisible(extremities[0], graph.getNodeAttributes(extremities[0]))
          || !isVisible(extremities[1], graph.getNodeAttributes(extremities[1]))) {{
        res.hidden = true;
      }}
      return res;
    }});

    // -------------------------------------------------------------------
    // Zoom HUD — names the current level and offers the way back out.
    // Absent entirely when semantic zoom is off (small graphs).
    // -------------------------------------------------------------------
    var hudEl = document.getElementById('zoom-hud');
    var hudSteps = hudEl ? hudEl.querySelectorAll('.zoom-step') : [];

    function updateZoomHud() {{
      if (!hudEl) return;
      for (var s = 0; s < hudSteps.length; s++) {{
        hudSteps[s].classList.toggle('active', s === currentLevel);
        // A graph with no symbol nodes still shows the third step, greyed:
        // "there is no more detail" beats a silently missing affordance.
        hudSteps[s].classList.toggle('disabled', s > SZ.max_level);
      }}
    }}

    var resetBtn = document.getElementById('zoom-reset');
    if (resetBtn) {{
      resetBtn.addEventListener('click', function () {{
        expanded.clear();
        selectedNode = null;
        camera.animate(
          {{ x: 0.5, y: 0.5, ratio: ratio, angle: 0 }}, {{ duration: 500 }}
        );
        applyLevel(0);
        updateZoomHud();
        renderer.refresh();
      }});
    }}
    updateZoomHud();

    var firstFrame = null;
    renderer.on('afterRender', function () {{
      if (firstFrame === null) {{
        firstFrame = ((window.performance && performance.now) ? performance.now() : Date.now()) - t0;
        if (loadingEl) loadingEl.classList.add('hidden');
        window.SPRAWL.firstRenderMs = firstFrame;
        window.SPRAWL.ready = true;
      }}
    }});

    // T1.10's heat overlay hook lands in the reducers above (extend, don't
    // duplicate). window.SPRAWL is the test/automation surface for T1.6.
    window.SPRAWL = {{
      graph: graph, renderer: renderer, camera: camera, data: DATA,
      esc: esc, showInfo: showInfo, goToNode: goToNode, ready: false, firstRenderMs: null,
      levelForRatio: levelForRatio, zoomIntoCommunity: zoomIntoCommunity,
      isVisible: isVisible,
      // Counts what is actually on the canvas right now — the assertion surface
      // a browser test needs to tell "level 0" from "level 1 that looks empty".
      visibleCounts: function () {{
        var out = {{ tiles: 0, files: 0, symbols: 0 }};
        graph.forEachNode(function (nid, data) {{
          if (!isVisible(nid, data)) return;
          if (data.isTile) out.tiles++;
          else if (data.level === 2) out.symbols++;
          else out.files++;
        }});
        return out;
      }},
      state: {{
        get selectedNode() {{ return selectedNode; }},
        get searchMatches() {{ return searchMatches; }},
        get hiddenCommunities() {{ return hiddenCommunities; }},
        get level() {{ return currentLevel; }},
        get expanded() {{ return expanded; }},
        get semanticZoom() {{ return SZ; }}
      }}
    }};
  }} catch (err) {{
    fail(err);
  }}
}})();
</script>"""


def to_webgl_html(
    G: nx.Graph,
    communities: dict[int, list[str]],
    output_path: str,
    community_labels: dict[int, str] | None = None,
    member_counts: dict[int, int] | None = None,
    node_limit: int | None = None,
    camera_ratio: float | None = None,
    verbose: bool = True,
    semantic_zoom: bool | None = None,
) -> None:
    """Write a single self-contained WebGL visualization of ``G``.

    The output is one ``.html`` file with both JS bundles and the whole graph
    payload inlined: double-click it in Finder and it renders, with no server,
    no CDN and no build step.

    Args:
        G: the graph. Nodes carrying ``x``/``y`` (written by
            :mod:`graphify.layout` through ``to_json``) are drawn where the
            server put them; if they are missing, a layout is computed here.
        communities: ``{community_id: [node_id, ...]}``, as from ``cluster.py``.
        output_path: destination ``.html`` path.
        community_labels: ``{community_id: name}`` for the legend and node info.
        member_counts: when given (aggregated community view), node size follows
            community membership instead of node degree.
        node_limit: **accepted and ignored.** Present only so this is a drop-in
            for :func:`graphify.exporters.html.to_html`. Removing the cap is the
            entire point of this exporter — see PRD M1.2.
        camera_ratio: initial zoom. Defaults to :data:`DEFAULT_CAMERA_RATIO`;
            an exact 1.0 is rewritten (module docstring explains why).
        verbose: print progress for the layout step on large graphs.
        semantic_zoom: force the level-0 community view on or off. ``None``
            (default) decides from the graph: on above
            :data:`SEMANTIC_ZOOM_MIN_NODES` nodes with at least
            :data:`SEMANTIC_ZOOM_MIN_COMMUNITIES` communities.
    """
    del node_limit  # documented no-op; see the docstring

    ratio = _safe_camera_ratio(camera_ratio)
    payload = _build_payload(
        G, communities, community_labels, member_counts, ratio, verbose,
        semantic_zoom=semantic_zoom,
    )

    title = _html.escape(sanitize_label(str(output_path)))
    stats = (
        f"{payload['meta']['node_count']} nodes &middot; "
        f"{payload['meta']['edge_count']} edges &middot; "
        f"{payload['meta']['community_count']} communities"
    )
    loading_msg = _html.escape(
        f"Rendering {payload['meta']['node_count']} nodes..."
    )

    document = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>graphify - {title}</title>
{_styles()}
</head>
<body>
<div id="graph">
  <div id="loading">{loading_msg}</div>
  <div id="error"></div>
{_zoom_hud(payload["meta"])}</div>
<div id="sidebar">
  <div id="sidebar-header">Graph</div>
  <div id="sidebar-slot">
    <div id="search-wrap">
      <input id="search" type="text" placeholder="Search nodes..." autocomplete="off">
      <div id="search-results"></div>
    </div>
    <div id="info-panel">
      <h3>Node Info</h3>
      <div id="info-content"><span class="empty">Click a node to inspect it</span></div>
    </div>
    <div id="legend-wrap">
      <h3>Communities</h3>
      <div id="legend-controls">
        <label><input type="checkbox" id="select-all-cb" checked>Select All</label>
      </div>
      <div id="legend"></div>
    </div>
  </div>
  <div id="stats">{stats}</div>
</div>
<script type="application/json" id="graph-data">{_js_safe(payload)}</script>
<script>{_read_bundle(GRAPHOLOGY_BUNDLE)}</script>
<script>{_read_bundle(SIGMA_BUNDLE)}</script>
{GLUE_START_MARKER}
{_glue_script(ratio)}
{GLUE_END_MARKER}
</body>
</html>"""

    Path(output_path).write_text(document, encoding="utf-8")  # nosec
