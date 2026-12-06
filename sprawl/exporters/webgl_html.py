"""webgl_html — WebGL graph exporter built on Sigma.js v3 + graphology.

Replaces the vis-network canvas of :mod:`sprawl.exporters.html` for large
graphs. The old exporter stays untouched and reachable through ``--legacy-viz``.

Three properties the old exporter does not have:

* **No node cap.** ``html.py`` refuses (or degrades to a community-aggregated
  meta-graph) above ``MAX_NODES_FOR_VIZ = 5_000`` because vis-network runs a
  force simulation in the browser. Here the layout is already computed
  server-side by :mod:`sprawl.layout`, so the browser only draws.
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

**Chunked payload (T1.8).** Only the level-0 data (tiles, tile edges, legend,
the community colour/name table) is embedded in the HTML. Every community's file
and symbol nodes, plus its edges, live in a sibling ``viz/chunk_<cid>.js`` file
that is fetched lazily by injecting a ``<script src>`` tag when the user zooms or
clicks into that region. ``<script src>`` — not ``fetch()`` — because Chrome
treats every ``file://`` document as an opaque origin, so a ``fetch()`` of a
sibling file is a CORS failure the moment someone double-clicks the HTML out of
Finder (confirmed in T1.4). Each chunk file is therefore JSONP-shaped: it calls
:data:`CHUNK_REGISTER_FN` with its community id and payload.

Two consequences of clustering that shape the chunk format (T1.7 finding):
a community is **not** self-contained — a file's hub node and its symbols
routinely land in different communities, because a symbol's edges point at what
it *calls*. A chunk therefore carries, besides its own nodes and internal edges,
every edge with exactly one endpoint inside it (``boundary``) plus a **stub** for
each remote endpoint of those edges: id, label, position, size, community and
level — just enough to draw the far end of the edge. A cross-community edge is
consequently present in *both* chunks and renders as soon as *either* side is
loaded; it is never silently dropped. When the remote chunk arrives later, its
full node record upgrades the stub in place.

The wire format is positional: nodes/edges/stubs are arrays ordered by the
``fields`` header rather than objects, which removes the repeated JSON key names
that T1.5 measured at ~6 MB of the 25k fixture's 20 MB. Per-node ``color`` and
``community_name`` are gone as well — both are functions of ``community``, and
the JS re-derives them from the ``communities`` table.

XSS discipline is carried over verbatim from ``html.py``: labels pass through
:func:`~sprawl.security.sanitize_label`, anything injected into markup is
``html.escape``d, and ``</`` is escaped to ``<\\/`` inside the embedded JSON so a
node label containing ``</script>`` cannot break out of its script tag.

**Render budget (T1.9 / PRD M1.3).** Three things, none of them new machinery
bolted onto T1.7/T1.8 — they extend the reducer/level/chunk mechanisms already
there:

* **Viewport culling needs no code.** Sigma draws every node/edge as WebGL
  instances positioned in clip space (``gl_Position``, ``[-1, 1]``); the GPU
  rasterizer discards geometry outside that box as a normal part of drawing a
  frame, at zero JS cost. The vendored bundle has no CPU-side "which nodes are
  on screen" pass (no quadtree/bbox query in the render path — the graph's
  quadtree exists only for *mouse* hit-testing) and T1.5 already measured flat
  14-23 ms frames on the 25k fixture from ratio 1.05 (whole graph on screen)
  down to 0.02 (a sliver of it) — the signature of the GPU doing the discarding
  for free, not of nothing being culled. A hand-written viewport reducer would
  duplicate this for free work and add a per-frame JS cost the GPU path doesn't
  have, so none was added; see the reducers below for where such a thing would
  live if a future renderer ever needed it.
* **Labels below :data:`LABEL_MAX_RATIO` don't render at all.** This is
  independent of ``labelDensity``/``labelGridCellSize`` (T1.7), which only
  choose *which* labels win when multiple are competing for the same screen
  region — they never suppress every label at once. Sigma's own
  ``renderLabels`` setting does that (confirmed in the vendored bundle:
  ``renderLabels()`` returns immediately, before consulting the label grid or
  ``nodesWithForcedLabels``, when the setting is false), so the glue script
  toggles it in the existing ``camera.on('updated', ...)`` handler alongside
  the T1.7 level switch. This is also what keeps level-0 tile labels — forced
  on by the node reducer, T1.7's "a region with no name is a blob" call — from
  turning into overlapping clutter if a graph has enough communities that the
  user zooms out past the point any label is legible.
* **One edge budget, three levels.** :data:`EDGE_BUDGET_DEFAULT` replaces
  T1.8's level-0-only ``LEVEL0_MAX_TILE_EDGES``: :func:`_community_tiles`
  still keeps the heaviest tile edges at export time (level-0 data is inline,
  so trimming it there is what keeps the initial payload small), and the same
  number now also bounds how many node-level edges the glue script leaves
  *visible* at whichever level (1 or 2) is on screen, picked by descending
  ``weight`` and recomputed only when the visible edge set can have changed
  (level switch, chunk load, legend toggle) rather than every frame. It is
  deliberately a render-time filter for levels 1/2, not a wire-time one: those
  edges live in per-community chunks, and trimming them at export time would
  mean two chunks sharing a boundary edge could each decide differently
  whether to keep it — silently breaking the "an edge renders as soon as
  either side is loaded" invariant T1.8 built stubs to guarantee.

**Heat overlay (T1.10 / PRD M1.4).** A rendering hook for data that does not
exist yet: M2 (a future module) mines git history into two optional node
attrs, ``scar_count`` (incident-worthy fixes/reverts on that node) and
``churn_score`` (commit frequency x recency decay). Neither is in
``validate.py`` and neither is required — this module only *reads* them if a
caller's graph happens to carry them (synthetic test data today; M2's
excavation pass later).

* **Absent -> true no-op.** :func:`_node_heat_values` returns ``None`` unless
  at least one node in the graph carries ``scar_count`` or ``churn_score``.
  When it does not, the ``"heat"`` field is never added to the node/tile wire
  format (see ``node_fields``/``tile_fields`` in :func:`_wire_payload`), the
  toggle checkbox is never emitted (:func:`_heat_toggle`), and
  ``meta.heat.enabled`` is ``false`` — the one flag every heat code path in
  the glue script checks before doing anything. No fixture in this repo
  carries either field today, so every existing export's rendered node/tile
  colours are unaffected; ``tests/test_webgl_html.py`` pins this explicitly
  rather than trusting it.
* **Present -> additive blend, not a replacement.** Each node/tile's heat is
  normalised to ``[0, 1]`` in Python (scar/churn each scaled by their own max
  across the graph, averaged when a node has both) and shipped as one extra
  float. The glue script blends the node's existing community colour toward
  :data:`HEAT_HOT_COLOR` by at most :data:`HEAT_BLEND_MAX` of the way (70%),
  so a maximally scarred node still visibly belongs to its community — the
  PRD's "shade... rather than replacing" instruction taken literally.
* **Tile heat = max of member heat, not sum.** A tile already encodes member
  count through its size (:data:`TILE_MIN_SIZE`-:data:`TILE_MAX_SIZE`);
  summing heat would just re-derive that from a different number. Max instead
  answers the question a tile's colour needs to answer — "does this region
  contain something worth zooming into?" — which one severely scarred file in
  an otherwise calm community should still surface, not get diluted by its
  neighbours. See :func:`_community_tiles`.
* **User-controlled, not always-on.** A checkbox next to the legend
  (:func:`_heat_toggle`) toggles the overlay; it defaults to
  :data:`HEAT_DEFAULT_ON` when heat data is present and does not exist in the
  DOM at all when it is not.

**Drift badge (T4.2 / PRD M4).** The same hook shape as the heat overlay, one
channel over: ``sprawl.drift`` writes an optional ``drift`` object onto a node
when its recorded intent may no longer match its code, and this module renders
a badge for it. Every rule above applies verbatim —
:func:`_node_drift_values` returns ``None`` unless some node carries a usable
``drift``, that ``None`` keeps ``"drift"`` out of ``NODE_FIELDS``/``TILE_FIELDS``
entirely, :func:`_drift_toggle` emits no DOM, ``meta.drift.enabled`` is
``false``, and the glue script's ``driftOverlayOn`` can only become true through
a checkbox that does not exist. A graph nothing has been drift-analysed on
renders exactly as it did before this feature.

Two deliberate differences from heat:

* **Drift owns the label, heat owns the colour.** A flagged node is prefixed
  with :data:`DRIFT_BADGE` and force-labelled rather than tinted, so the two
  overlays compose instead of fighting for the same pixel — a node can be hot
  *and* drifting and read as both.
* **Severity is an ordinal, not a magnitude.** Heat is a normalised float;
  drift is one of three named verdicts, shipped as the small integer code in
  :data:`DRIFT_STATUS_CODES` with the code→label table living once in ``meta``
  (T1.8's rule: values derivable from a key are not repeated per node). A
  tile's code is the **max** over its members, for the same reason a tile's
  heat is — the question a region has to answer is "is there anything in here
  worth opening", and one flagged file in a calm community should surface.
"""
from __future__ import annotations

import html as _html
import json
import math
from pathlib import Path

import networkx as nx

from sprawl.analyze import _node_community_map
from sprawl.exporters.base import COMMUNITY_COLORS  # noqa: F401  (re-exported for callers)
from sprawl.security import sanitize_label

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

#: Node radius range in screen pixels at the default fit (Sigma grows it with
#: sqrt(zoom) from there). Deliberately small: the graph reads as a field of
#: points connected by curves, and a hub is signalled by being a few pixels
#: larger plus its label, not by a disc that covers its own neighbours.
MIN_NODE_SIZE = 1.5
MAX_NODE_SIZE = 7.0

# --------------------------------------------------------------------------
# Visual theme (dark viewer)
# --------------------------------------------------------------------------
#: The viewer's own community palette — brighter, cooler hues tuned for the
#: near-black canvas, with no reds (red is reserved for the heat overlay's
#: HEAT_HOT_COLOR) and no greys/browns (they read as "disabled" on dark). Kept
#: separate from ``base.COMMUNITY_COLORS`` on purpose: that table also feeds
#: light-background outputs (SVG, Obsidian canvas, the biography's static map)
#: where these hues would be too pale. Everything the viewer colours by
#: community — nodes, tiles, legend, edges — indexes this one list.
VIEWER_PALETTE = [
    "#5B8DEF", "#F5A05B", "#4FD1C5", "#7BD389", "#F2CC60", "#B48CF2",
    "#F28FC4", "#6CC4F5", "#C3E66E", "#E8A87C", "#8E9CF7", "#5EE6B0",
]
#: Canvas background. Also the colour every "dimmed"/"translucent" effect in
#: the glue script mixes toward: Sigma v3 blends non-premultiplied alpha
#: additively, so a genuinely translucent colour washes out to white where
#: items overlap. Pre-mixing opaque colours toward the background gives the
#: same look without the wash-out.
VIEWER_BACKGROUND = "#0b0d17"
#: At the overview, only this many of the largest regions get a guaranteed
#: label. The rest are labelled by Sigma's own collision grid as space allows
#: (and as the user zooms in), instead of every tile forcing a label and
#: hundreds of names piling on top of each other.
TILE_FORCED_LABELS = 12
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

#: Camera ratio above which the renderer shows NO labels at all — not even the
#: level-0 tiles' forced ones (T1.9). Distinct from `labelDensity`/
#: `labelGridCellSize` (T1.7), which thin a *legible* set of labels down to one
#: per grid cell; this is a hard cutoff for when the camera is zoomed out far
#: enough that no label would be legible regardless of thinning.
#:
#: `DEFAULT_CAMERA_RATIO` (1.05, "whole graph fits") is the closest-to-zoomed-out
#: view T1.7 verified tile labels against — 34 named tiles with no reported
#: clutter. `maxCameraRatio` (set on the Sigma constructor below) lets a user
#: zoom out to 12, i.e. more than 11x further out than the default fit, which
#: existed for panning past the graph's edge, not for reading labels at that
#: scale. Splitting the difference at roughly 3x the default fit keeps labels
#: through a deliberate "step back for context" zoom while cutting them before
#: the far end of the range, where hundreds of communities' forced labels would
#: overlap into noise on a large graph.
LABEL_MAX_RATIO = 3.0 * DEFAULT_CAMERA_RATIO

#: Community tiles stand for many nodes and must read as regions, not as a big
#: node. They are told apart from nodes by shape (a bright ring around a dark,
#: tinted fill, versus a solid dot) rather than by sheer size, so a graph with
#: hundreds of communities does not open as a wall of overlapping discs. The
#: biggest tile is still ~3x the largest node.
TILE_MIN_SIZE = 4.0
TILE_MAX_SIZE = 22.0
#: Tile node ids are namespaced so they cannot collide with real node ids
#: (:func:`_tile_prefix` grows the prefix if a graph somehow uses it already).
TILE_ID_PREFIX = "__community:"

#: Per-node detail level. Level 0 is the tiles themselves and is never a value
#: of the per-node ``level`` field.
LEVEL_FILE = 1
LEVEL_SYMBOL = 2

# --------------------------------------------------------------------------
# Chunked payload (T1.8 / PRD M1.3)
# --------------------------------------------------------------------------
#: Chunk files live in a directory next to the emitted HTML, so
#: ``sprawl-out/graph.html`` gets ``sprawl-out/viz/`` — the path PRD M1.3
#: names. The ``<script src>`` is written relative to the document, which is what
#: keeps the pair portable: copy both and it still opens from ``file://``.
CHUNK_DIR_NAME = "viz"
#: ``{cid}`` is substituted in Python *and* mirrored to the JS through
#: ``meta.chunking.file_template``, so the naming scheme lives in one place.
CHUNK_FILE_TEMPLATE = "chunk_{cid}.js"
SEARCH_INDEX_FILENAME = "search_index.js"
#: The JSONP entry points. Chunk files call these; the glue script defines them
#: before it ever injects a tag, so a chunk can never arrive before its handler.
CHUNK_REGISTER_FN = "SPRAWL_REGISTER_CHUNK"
SEARCH_REGISTER_FN = "SPRAWL_REGISTER_SEARCH_INDEX"

#: Positional wire format. The field lists are emitted as a ``fields`` header and
#: read back by the JS, so adding a field is a one-line change on both sides and
#: an old chunk file never silently mis-decodes (a stale chunk decodes with the
#: header it was written against only if it is regenerated — hence the stale-file
#: sweep in :func:`_write_chunk_files`).
#:
#: ``color`` and ``community_name`` are deliberately absent: both are pure
#: functions of ``community``, and repeating them per node cost ~1.5 MB on the
#: 25k fixture. The JS derives them from ``payload["communities"]``.
NODE_FIELDS = (
    "id", "label", "x", "y", "size", "community",
    "source_file", "source_location", "file_type", "degree", "level",
)
#: Edge ``size`` is likewise derived — it was only ever a two-valued function of
#: ``confidence`` (see :data:`EDGE_SIZE_EXTRACTED`). ``weight`` (T1.9) ships so
#: the glue script can rank level-1/2 edges for :data:`EDGE_BUDGET_DEFAULT`
#: without a lookup table; it mirrors ``graph.json``'s own edge ``weight``
#: (default ``1.0`` when absent, same sanitization ``build.py`` already applies).
EDGE_FIELDS = ("source", "target", "relation", "confidence", "weight")
#: A stub is the far end of a cross-community edge: enough to place and label the
#: endpoint, nothing else. ``source_file``/``degree`` are omitted on purpose —
#: they arrive with the real chunk, and a stub that pretended to have them would
#: show a half-empty info panel as if it were complete data.
STUB_FIELDS = ("id", "label", "x", "y", "size", "community", "level")
#: The lazy search index: every node in the graph, so search stays whole-graph
#: even when almost nothing is loaded (T1.6's contract). Loaded on first use of
#: the search box rather than inlined, because at 25k nodes it is ~1 MB.
SEARCH_FIELDS = ("id", "label", "community")

#: Level-0 data is the part that stays *inline*, so it is the part that decides
#: whether the initial payload meets PRD M1.3's <2 MB-at-100k-nodes budget. It is
#: O(communities), and communities grow with the graph (~28 nodes each on the
#: montrai fixture), so it gets the same positional treatment as the chunks —
#: measured, this is a 5.6x cut of the inline JSON (654 KB -> 116 KB at 25k).
#: A tile's id, label and colour are all derivable from its community id, so
#: none of the three is transmitted.
TILE_FIELDS = ("community", "x", "y", "size", "member_count")
#: ``cu``/``cv`` are community ids, not tile node ids: the JS rebuilds
#: ``<prefix><cid>`` itself rather than shipping the prefix 2x per edge.
TILE_EDGE_FIELDS = ("cu", "cv", "weight", "size")
#: Colour and label come from the palette and the community-name table.
LEGEND_FIELDS = ("cid", "count")

#: Default render budget (T1.9 / PRD M1.3): at most this many edges are kept —
#: by descending weight — at *any single* zoom level. One constant, three
#: places it applies: :func:`_community_tiles` uses it as a hard ceiling on the
#: inline tile-edge list (this is the one term in the initial payload that is
#: not linear in the community count — two communities are joined by a tile
#: edge whenever *any* node pair between them is, so a graph with diffuse
#: cross-community wiring approaches O(C^2); measured, real graphs are nowhere
#: near it — the montrai fixture's 918 communities produce 4,256 tile edges,
#: 1% of the complete graph's 421k — but "the budget holds unless your graph is
#: unusual" is not a budget), and the glue script uses the same number as a
#: render-time cap on level-1 (file) and level-2 (symbol) edges. Replaces T1.8's
#: level-0-only ``LEVEL0_MAX_TILE_EDGES`` — see the module docstring's "Render
#: budget" section for why level 0 stays a wire-time cap while 1/2 are
#: render-time. The strongest connections are the ones worth showing at any
#: level, hence top-by-weight rather than an arbitrary/insertion-order subset.
#: Configurable per export via ``to_webgl_html(edge_budget=...)``.
EDGE_BUDGET_DEFAULT = 2_000

#: Edge thickness by confidence, mirrored into ``meta.edge_size``.
EDGE_SIZE_EXTRACTED = 0.6
EDGE_SIZE_DEFAULT = 0.3

# --------------------------------------------------------------------------
# Heat overlay (T1.10 / PRD M1.4) — stub now, data later (M2)
# --------------------------------------------------------------------------
#: The two optional node attrs M2's excavation pass will populate. Absent from
#: every graph.json today (M2 hasn't shipped) and absent from `validate.py` on
#: purpose — see the module docstring's "Heat overlay" section.
HEAT_SCAR_FIELD = "scar_count"
HEAT_CHURN_FIELD = "churn_score"
#: Wire-format field name for the derived, normalised [0, 1] heat value. Only
#: ever added to `NODE_FIELDS`/`TILE_FIELDS` when at least one node in the
#: graph carries `HEAT_SCAR_FIELD`/`HEAT_CHURN_FIELD` — see `_wire_payload`.
HEAT_FIELD = "heat"
#: Colour the overlay blends toward as heat rises. Warm red/orange, chosen to
#: be visually distinct from every entry in COMMUNITY_COLORS so a hot node
#: never reads as "just another community".
HEAT_HOT_COLOR = "#ff3b30"
#: Ceiling on how much of the blend is HEAT_HOT_COLOR, even at heat == 1.0.
#: Deliberately < 1.0: PRD M1.4 asks for an overlay that shades intensity, not
#: one that replaces the community colour outright — a maximally-scarred node
#: must still read as belonging to its community at a glance.
HEAT_BLEND_MAX = 0.70
#: Whether the toggle starts checked the first time a graph WITH heat data
#: opens. On is the more useful default here — a graph with no heat data at
#: all (every fixture in this repo today) never shows the toggle in the first
#: place, so this constant has zero effect on anything shipped so far.
HEAT_DEFAULT_ON = True


# --------------------------------------------------------------------------
# Drift badge (T4.2 / PRD M4) — same hook shape as the heat overlay above
# --------------------------------------------------------------------------
#: The optional node attr ``sprawl.drift`` writes. Absent from any graph that
#: has not been drift-analysed — see the module docstring's "Drift badge"
#: section for the no-op guarantee that absence buys.
DRIFT_SOURCE_FIELD = "drift"
#: Wire-format field name for the derived severity code. Only ever added to
#: `NODE_FIELDS`/`TILE_FIELDS` when at least one node carries a usable
#: `DRIFT_SOURCE_FIELD` — see `_wire_payload`.
DRIFT_FIELD = "drift"
#: ``status`` -> severity code. Ordinal, so a tile can take the max over its
#: members; 0 means "not flagged" and is what every unflagged node ships.
#: Mirrors ``drift._STATUS_RANK`` — the labels ride in ``meta`` so the strings
#: are transmitted once rather than per node.
DRIFT_STATUS_CODES = {
    "replacement-missing": 1,
    "stale": 2,
    "possible": 3,
}
#: Glyph prefixed to a flagged node's label. A label prefix rather than a colour
#: change so the badge composes with the heat overlay (which owns colour) and
#: stays legible at any zoom the labels themselves are legible at.
DRIFT_BADGE = "⚠"
#: Whether the toggle starts checked the first time a graph WITH drift data
#: opens. On: a drift flag is an action item, and a graph with no drift data
#: never shows the toggle at all, so this has zero effect on anything that has
#: not been analysed.
DRIFT_DEFAULT_ON = True


def _top_by_weight(items, budget: int) -> list:
    """Keep the ``budget`` heaviest ``(item, weight)`` pairs, heaviest first.

    Shared by every place :data:`EDGE_BUDGET_DEFAULT` applies:
    :func:`_community_tiles` calls it directly for the level-0 tile-edge cap,
    and it is the reference implementation the glue script's level-1/2
    ``candidates.sort(...)`` mirrors (same tie-break, for the same reason —
    truncation must not vary run-to-run on an unchanged graph, 5W D5). ``item``
    must be orderable so the tie-break is deterministic; callers pass a node-id
    pair or an edge key, never a bare dict.
    """
    ordered = sorted(items, key=lambda pair: (-pair[1], pair[0]))
    return [item for item, _weight in ordered[: max(0, budget)]]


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
    from sprawl.build import _is_file_node_label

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
    edge_budget: int = EDGE_BUDGET_DEFAULT,
    heat_enabled: bool = False,
    drift_enabled: bool = False,
    palette: list[str] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Aggregate the emitted nodes/edges into one tile per community.

    This is ``html.py``'s community meta-graph — the old above-the-cap
    consolation prize — promoted to level 0, with additions it never had:
    a position (the centroid of the community's members, so zooming in lands
    the user where the tile was: 5W D5, spatial memory), a size, and —
    when ``heat_enabled`` — a heat value.

    ``edge_budget`` caps the tile-edge list, kept by descending weight — see
    :data:`EDGE_BUDGET_DEFAULT`.

    ``heat_enabled`` (T1.10): a tile's heat is the MAX of its members' heat,
    not the sum or mean — see the module docstring's "Heat overlay" section
    for why (in short: size already encodes member count, so heat should
    answer a different question — "is anything in here worth a closer look" —
    which max preserves and averaging would dilute away).

    ``drift_enabled`` (T4.2): a tile's drift code is the MAX of its members'
    codes, for exactly the same reason and with the same consequence — a region
    holding one flagged file is a region worth opening.

    ``palette`` picks the tile colours; defaults to the shared
    ``COMMUNITY_COLORS`` (the biography's static map calls this directly), the
    viewer passes :data:`VIEWER_PALETTE`.
    """
    palette = palette or COMMUNITY_COLORS
    groups: dict[int, dict] = {}
    for node in nodes:
        cid = node["community"]
        group = groups.setdefault(
            cid, {"count": 0, "x": 0.0, "y": 0.0, "heat_max": 0.0, "drift_max": 0}
        )
        group["count"] += 1
        group["x"] += node["x"]
        group["y"] += node["y"]
        if heat_enabled:
            group["heat_max"] = max(group["heat_max"], float(node.get("heat") or 0.0))
        if drift_enabled:
            group["drift_max"] = max(group["drift_max"], int(node.get("drift") or 0))

    max_count = max((g["count"] for g in groups.values()), default=1) or 1
    tiles = []
    for cid in sorted(groups):
        group = groups[cid]
        count = group["count"]
        size = TILE_MIN_SIZE + (TILE_MAX_SIZE - TILE_MIN_SIZE) * math.sqrt(
            count / max_count
        )
        tile = {
            "id": f"{prefix}{cid}",
            "label": sanitize_label(labels_map.get(cid, f"Community {cid}")),
            "x": round(group["x"] / count, COORD_PRECISION),
            "y": round(group["y"] / count, COORD_PRECISION),
            "size": round(size, 2),
            "color": palette[cid % len(palette)],
            "community": cid,
            "member_count": count,
        }
        if heat_enabled:
            tile["heat"] = round(group["heat_max"], 4)
        if drift_enabled:
            tile["drift"] = int(group["drift_max"])
        tiles.append(tile)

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
    total_tile_edges = len(weights)
    # _top_by_weight breaks ties on the (cu, cv) key for a run-to-run stable
    # truncation (5W D5: a tile edge should not appear and disappear between
    # rebuilds of an unchanged graph); re-sorted to id order afterwards purely
    # for a stable *display* order, independent of which ones survived.
    kept_keys = sorted(_top_by_weight(list(weights.items()), edge_budget))
    tile_edges = [
        {
            "source": f"{prefix}{cu}",
            "target": f"{prefix}{cv}",
            # The community ids the endpoints stand for. Kept alongside the
            # rendered node ids so the wire format can ship two ints instead of
            # two prefixed strings (T1.8).
            "cu": cu,
            "cv": cv,
            "weight": weights[(cu, cv)],
            "size": round(0.5 + 3.5 * math.sqrt(weights[(cu, cv)] / max_weight), 2),
        }
        for cu, cv in kept_keys
    ]
    return tiles, tile_edges, total_tile_edges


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


def _safe_edge_weight(value, default: float = 1.0) -> float:
    """Coerce a graph edge's ``weight`` attribute for the T1.9 render budget.

    Mirrors ``build.py``'s own edge-weight sanitization (#1960): non-numeric,
    NaN/inf, or negative values fall back to ``default`` rather than reaching
    the browser's sort and either throwing or silently sorting wrong.
    """
    try:
        weight = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(weight) or weight < 0:
        return default
    return round(weight, 4)


def _heat_component(value) -> float | None:
    """Coerce one raw ``scar_count``/``churn_score`` attr, or ``None``.

    ``None`` covers "absent" (the attr isn't set) and "unusable" (non-numeric,
    negative, or non-finite) identically — both mean this node contributes
    nothing to the heat computation, same as if the attr had never been
    written. This is what lets a partially-populated graph (some nodes tagged,
    some not) degrade gracefully instead of erroring.
    """
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed) or parsed < 0:
        return None
    return parsed


def _node_heat_values(G: nx.Graph) -> dict | None:
    """``{node_id: heat}`` in ``[0, 1]``, or ``None`` if no node has heat data.

    ``None`` is the signal :func:`_build_payload` and :func:`_wire_payload`
    both key off to skip the overlay entirely (module docstring, "Absent ->
    true no-op") — returning an all-zero dict instead would look identical in
    every value but would still turn the overlay "on" with nothing to show,
    which is not the same guarantee.

    Each present component (``scar_count``, ``churn_score``) is min-max
    normalised against its own maximum across the graph, independently — they
    are different units (a count vs. a decayed rate) and cannot be compared on
    a shared scale without one. A node's heat is the mean of whichever
    components it has; a node with neither is simply not hot (0.0) but does
    not disable the overlay for the rest of the graph.
    """
    raw: dict = {}
    any_present = False
    for node_id, data in G.nodes(data=True):
        scar = _heat_component(data.get(HEAT_SCAR_FIELD))
        churn = _heat_component(data.get(HEAT_CHURN_FIELD))
        if scar is not None or churn is not None:
            any_present = True
        raw[node_id] = (scar, churn)

    if not any_present:
        return None

    max_scar = max((s for s, _ in raw.values() if s is not None), default=0.0)
    max_churn = max((c for _, c in raw.values() if c is not None), default=0.0)

    heat: dict = {}
    for node_id, (scar, churn) in raw.items():
        parts = []
        if scar is not None:
            parts.append(scar / max_scar if max_scar > 0 else 0.0)
        if churn is not None:
            parts.append(churn / max_churn if max_churn > 0 else 0.0)
        value = sum(parts) / len(parts) if parts else 0.0
        heat[node_id] = round(min(1.0, max(0.0, value)), 4)
    return heat


def _drift_code(value) -> int:
    """Coerce one raw ``drift`` node attr into a severity code (0 = not flagged).

    Anything that is not a dict carrying a known ``status`` scores 0 — the same
    "absent and unusable are identical" rule :func:`_heat_component` applies,
    which is what lets a partially-analysed graph render without erroring.
    """
    if not isinstance(value, dict):
        return 0
    status = str(value.get("status") or "").strip().lower()
    return DRIFT_STATUS_CODES.get(status, 0)


def _node_drift_values(G: nx.Graph) -> dict | None:
    """``{node_id: severity code}``, or ``None`` if no node carries drift data.

    ``None`` is the single gate every other drift code path checks (module
    docstring, "Drift badge") — returning an all-zero dict instead would look
    identical in every value but would still turn the badge machinery on with
    nothing to badge, which is not the same guarantee.
    """
    codes: dict = {}
    any_present = False
    for node_id, data in G.nodes(data=True):
        code = _drift_code(data.get(DRIFT_SOURCE_FIELD))
        if code:
            any_present = True
        codes[node_id] = code
    return codes if any_present else None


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
            f"bundles ship in sprawl/exporters/vendor/."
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
    from sprawl.layout import compute_layout, positions_from_graph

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
    edge_budget: int | None = None,
) -> dict:
    """Assemble the JSON blob the browser reads.

    Shape is deliberately flat and per-node-community-tagged so T1.8 can
    partition ``nodes``/``edges`` by ``community`` into lazy-loaded chunks
    without reshaping anything.
    """
    budget = EDGE_BUDGET_DEFAULT if edge_budget is None else max(0, int(edge_budget))
    node_community = _node_community_map(communities)
    positions = _resolve_positions(G, verbose=verbose)
    degree = dict(G.degree())
    max_deg = max(degree.values(), default=1) or 1
    max_mc = (max(member_counts.values(), default=1) or 1) if member_counts else 1
    labels_map = community_labels or {}
    # A community the caller did not name (e.g. `sprawl export html` run
    # without a .sprawl_labels.json next to the graph) is named after its hub
    # — the same LLM-free rule `sprawl extract` uses — so the viewer shows
    # "auth" rather than "Community 70". Name table only: `legend` below still
    # lists just the caller's labels, as before.
    display_names = dict(labels_map)
    missing = {cid: members for cid, members in communities.items() if cid not in display_names}
    if missing:
        from sprawl.cluster import label_communities_by_hub

        display_names.update(label_communities_by_hub(G, missing))
    node_levels = _node_zoom_levels(G)
    # T1.10: None on every graph until M2 ships scar_count/churn_score onto
    # nodes — see _node_heat_values and the module docstring's "Heat overlay"
    # section. heat_enabled gates every other heat code path below.
    heat_values = _node_heat_values(G)
    heat_enabled = heat_values is not None
    # T4.2: identical gate for the drift badge — `None` unless some node
    # actually carries a `drift` attr, and that `None` keeps every other drift
    # code path (wire field, tile aggregation, toggle, reducer) inert.
    drift_values = _node_drift_values(G)
    drift_enabled = drift_values is not None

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
        node_record = {
            "id": str(node_id),
            "label": sanitize_label(data.get("label", node_id)),
            "x": round(float(position[0]), COORD_PRECISION),
            "y": round(float(position[1]), COORD_PRECISION),
            "size": round(size, 2),
            # First-class per-node community id — this is the partition key
            # T1.8 chunks on. Do not fold it into a nested object. Colour and
            # community name are NOT stored per node: they are functions of
            # this id, looked up from ``payload["communities"]`` by the JS.
            "community": cid,
            "source_file": sanitize_label(str(data.get("source_file") or "")),
            "source_location": sanitize_label(str(data.get("source_location") or "")),
            "file_type": data.get("file_type", ""),
            "degree": deg,
            # Semantic-zoom detail level: 1 == shown from level 1 onward
            # (file/concept), 2 == symbol inside a file, revealed at level 2.
            "level": node_levels.get(node_id, LEVEL_FILE),
        }
        if heat_enabled:
            # Only added to the dict when the graph has heat data anywhere —
            # keeps a heat-less export's node records identical in shape to
            # before T1.10, not just identical in the fields that get shipped.
            node_record[HEAT_FIELD] = heat_values.get(node_id, 0.0)
        if drift_enabled:
            # Same rule for T4.2's severity code.
            node_record[DRIFT_FIELD] = drift_values.get(node_id, 0)
        nodes.append(node_record)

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
                # T1.9: what the glue script ranks level-1/2 edges by. Same
                # sanitization build.py applies when it first reads `weight` off
                # an extraction (non-numeric/NaN/negative -> the schema default).
                "weight": _safe_edge_weight(data.get("weight")),
            }
        )

    # Community colour/name table. Every cid that appears on a node or in the
    # caller's labels gets an entry, so the renderer can colour and name a node
    # from its `community` alone — including on graphs exported with no
    # `community_labels` at all, where `legend` below is empty.
    # The colour is a pure function of the id through VIEWER_PALETTE, which
    # the renderer gets once as `meta.palette`, so only the name is stored.
    communities_meta = {}
    for cid in sorted({node["community"] for node in nodes} | set(labels_map)):
        communities_meta[str(cid)] = sanitize_label(
            display_names.get(cid, f"Community {cid}")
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
                "color": VIEWER_PALETTE[cid % len(VIEWER_PALETTE)],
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
    total_tile_edges = 0
    prefix = _tile_prefix(node["id"] for node in nodes)
    if enabled:
        tiles, tile_edges, total_tile_edges = _community_tiles(
            nodes, edges, display_names, prefix, edge_budget=budget,
            heat_enabled=heat_enabled,
            drift_enabled=drift_enabled,
            palette=VIEWER_PALETTE,
        )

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
                # Emitted vs. aggregated, so a truncated overview is visible in
                # the data rather than being a silent omission.
                "tile_edge_count": len(tile_edges),
                "tile_edge_total": total_tile_edges,
                # Same number as top-level `edge_budget` (T1.9) — kept under its
                # old name too so a level-0-only reader never has to know the
                # budget is now shared with levels 1/2.
                "tile_edge_cap": budget,
            },
            # Read by the glue script instead of being hardcoded there, so the
            # regression test can assert on parsed data rather than on a regex
            # over minified JS. Guarded on both sides regardless.
            "camera_ratio": camera_ratio,
            "renderer": "sigma-v3",
            # One copy of the community palette for the whole document: node,
            # tile and legend colour are all `palette[cid % len(palette)]`.
            "palette": list(VIEWER_PALETTE),
            # Canvas colour the glue script mixes dimmed/tinted colours toward
            # (see VIEWER_BACKGROUND), and how many of the biggest tiles get a
            # guaranteed label at the overview (TILE_FORCED_LABELS).
            "background": VIEWER_BACKGROUND,
            "tile_forced_labels": TILE_FORCED_LABELS,
            # Edge thickness is a function of confidence; emitting the two values
            # here keeps the tuning in Python instead of hardcoded in the glue.
            "edge_size": {
                "extracted": EDGE_SIZE_EXTRACTED,
                "default": EDGE_SIZE_DEFAULT,
            },
            # T1.9: the same per-level edge budget `_community_tiles` already
            # applied to tile edges above, read by the glue script to cap
            # level-1/2 edges at render time (see the module docstring's
            # "Render budget" section for why those two are wire-time vs.
            # render-time despite sharing this one number).
            "edge_budget": budget,
            # T1.9: camera ratio above which no label renders, tiles included —
            # see :data:`LABEL_MAX_RATIO`.
            "label_max_ratio": LABEL_MAX_RATIO,
            # T1.10: always present so the glue script has one flag to check
            # rather than a key that sometimes doesn't exist; `enabled` is the
            # only field every heat code path (reducer, toggle) looks at, and
            # it is `false` on every graph.json in this repo today (M2 hasn't
            # shipped scar_count/churn_score) — see the module docstring's
            # "Heat overlay" section.
            "heat": {
                "enabled": heat_enabled,
                "hot_color": HEAT_HOT_COLOR,
                "blend_max": HEAT_BLEND_MAX,
                "default_on": HEAT_DEFAULT_ON if heat_enabled else False,
            },
            # T4.2: always present so the glue script has one flag to check,
            # `false` on every graph that has not been drift-analysed. The
            # code -> label table lives here rather than per node (T1.8's rule
            # for values derivable from a key).
            "drift": {
                "enabled": drift_enabled,
                "badge": DRIFT_BADGE,
                "default_on": DRIFT_DEFAULT_ON if drift_enabled else False,
                "labels": {
                    str(code): status
                    for status, code in sorted(
                        DRIFT_STATUS_CODES.items(), key=lambda kv: kv[1]
                    )
                },
            },
        },
        "nodes": nodes,
        "edges": edges,
        "tiles": tiles,
        "tile_edges": tile_edges,
        "legend": legend,
        "communities": communities_meta,
    }


# --------------------------------------------------------------------------
# Wire encoding + per-community chunking (T1.8)
# --------------------------------------------------------------------------


def _encode_rows(items, fields) -> list[list]:
    """Objects -> positional arrays ordered by ``fields``.

    The single biggest payload win available (T1.5): at 72k edges the repeated
    ``"source":``/``"target":``/``"relation":``/``"confidence":`` key names cost
    more bytes than the values they label.
    """
    return [[item.get(field) for field in fields] for item in items]


def _partition_by_community(nodes: list[dict], edges: list[dict]) -> dict[int, dict]:
    """Split nodes/edges into one self-*renderable* bucket per community.

    Self-renderable, not self-contained — the distinction is the whole point.
    Clustering routinely puts a file's hub node and its symbols in different
    communities (T1.7), so a bucket that held only its own nodes would lose every
    edge crossing its boundary the moment the neighbour's chunk was not loaded:
    an edge silently vanishing on zoom-in, which is exactly the M1.2/T1.7
    regression T1.8 must not introduce.

    So each bucket carries:

    ``nodes``     its own nodes, in full.
    ``edges``     edges with *both* endpoints inside it.
    ``boundary``  edges with *exactly one* endpoint inside it. Such an edge lands
                  in both of the buckets it touches, so it renders as soon as
                  either side is loaded.
    ``stubs``     the far endpoints of those boundary edges, reduced to
                  :data:`STUB_FIELDS`. Enough to draw and label the endpoint;
                  upgraded in place when the owning chunk eventually loads.
    """
    node_by_id = {node["id"]: node for node in nodes}
    community_of = {node["id"]: node["community"] for node in nodes}

    buckets: dict[int, dict] = {}

    def bucket(cid: int) -> dict:
        return buckets.setdefault(
            cid, {"nodes": [], "edges": [], "boundary": [], "stub_ids": set()}
        )

    for node in nodes:
        bucket(node["community"])["nodes"].append(node)

    for edge in edges:
        cu = community_of.get(edge["source"])
        cv = community_of.get(edge["target"])
        if cu is None or cv is None:  # pragma: no cover - filtered upstream
            continue
        if cu == cv:
            bucket(cu)["edges"].append(edge)
            continue
        bucket(cu)["boundary"].append(edge)
        bucket(cu)["stub_ids"].add(edge["target"])
        bucket(cv)["boundary"].append(edge)
        bucket(cv)["stub_ids"].add(edge["source"])

    for cid, data in buckets.items():
        data["stubs"] = [
            node_by_id[nid] for nid in sorted(data.pop("stub_ids"))
        ]
    return buckets


def _chunk_js(cid: int, chunk: dict) -> str:
    """One chunk file: a JSONP-style call, not JSON.

    ``fetch()`` of a sibling file fails under ``file://`` — Chrome gives every
    ``file://`` document an opaque origin, so the sibling is cross-origin and the
    request is blocked before it starts (T1.4 confirmed this on the real build).
    ``<script src>`` has no such restriction, so the chunk has to *be* code. The
    same ``</`` escaping as the inline payload is applied for good measure; it is
    legal JavaScript inside a string literal either way.
    """
    return f"{CHUNK_REGISTER_FN}({int(cid)}, {_js_safe(chunk)});\n"


def _wire_payload(payload: dict, chunked: bool) -> tuple[dict, dict[str, str]]:
    """Convert the dict payload into what actually goes on the wire.

    Returns ``(inline, files)``: ``inline`` is the JSON embedded in the HTML,
    ``files`` maps a filename inside ``viz/`` to its JavaScript source.

    When ``chunked`` is false everything stays inline (still positionally
    encoded, so there is exactly one wire format to read on the JS side).
    """
    meta = dict(payload["meta"])
    # T1.10: "heat" only joins the wire format when the graph actually has
    # heat data anywhere (module docstring, "Absent -> true no-op") — a
    # heat-less export's `fields.node`/`fields.tile` are byte-identical to
    # before this feature existed.
    heat_enabled = bool(meta.get("heat", {}).get("enabled"))
    node_fields = NODE_FIELDS + (HEAT_FIELD,) if heat_enabled else NODE_FIELDS
    tile_fields = TILE_FIELDS + (HEAT_FIELD,) if heat_enabled else TILE_FIELDS
    # T4.2: same rule once more — `drift` joins the wire format only when the
    # graph carries drift data, so a non-analysed export's `fields.node` /
    # `fields.tile` are byte-identical to before this feature existed.
    if bool(meta.get("drift", {}).get("enabled")):
        node_fields = node_fields + (DRIFT_FIELD,)
        tile_fields = tile_fields + (DRIFT_FIELD,)
    inline = {
        "meta": meta,
        # The decoder header. Emitted whether or not chunking is on, because the
        # inline arrays use the same encoding as the chunks.
        "fields": {
            "node": list(node_fields),
            "edge": list(EDGE_FIELDS),
            "stub": list(STUB_FIELDS),
            "search": list(SEARCH_FIELDS),
            "tile": list(tile_fields),
            "tile_edge": list(TILE_EDGE_FIELDS),
            "legend": list(LEGEND_FIELDS),
        },
        "communities": payload["communities"],
        "tiles": _encode_rows(payload["tiles"], tile_fields),
        "tile_edges": _encode_rows(payload["tile_edges"], TILE_EDGE_FIELDS),
        "legend": _encode_rows(payload["legend"], LEGEND_FIELDS),
        "nodes": [],
        "edges": [],
    }
    files: dict[str, str] = {}

    if not chunked:
        meta["chunking"] = {"enabled": False, "dir": CHUNK_DIR_NAME,
                            "communities": [], "chunk_count": 0,
                            "search_index": None}
        inline["nodes"] = _encode_rows(payload["nodes"], node_fields)
        inline["edges"] = _encode_rows(payload["edges"], EDGE_FIELDS)
        return inline, files

    buckets = _partition_by_community(payload["nodes"], payload["edges"])
    for cid in sorted(buckets):
        data = buckets[cid]
        files[CHUNK_FILE_TEMPLATE.format(cid=cid)] = _chunk_js(
            cid,
            {
                "nodes": _encode_rows(data["nodes"], node_fields),
                "edges": _encode_rows(data["edges"], EDGE_FIELDS),
                "boundary": _encode_rows(data["boundary"], EDGE_FIELDS),
                "stubs": _encode_rows(data["stubs"], STUB_FIELDS),
            },
        )

    search_rows = _encode_rows(payload["nodes"], SEARCH_FIELDS)
    files[SEARCH_INDEX_FILENAME] = (
        f"{SEARCH_REGISTER_FN}({_js_safe(search_rows)});\n"
    )

    meta["chunking"] = {
        "enabled": True,
        "dir": CHUNK_DIR_NAME,
        "file_template": CHUNK_FILE_TEMPLATE,
        "register_fn": CHUNK_REGISTER_FN,
        "search_register_fn": SEARCH_REGISTER_FN,
        "search_index": SEARCH_INDEX_FILENAME,
        "communities": sorted(buckets),
        "chunk_count": len(buckets),
    }
    return inline, files


def _write_chunk_files(output_path: str, files: dict[str, str]) -> Path:
    """Write ``viz/`` beside the HTML, sweeping stale chunks from earlier runs.

    A previous export of a bigger graph leaves ``chunk_<cid>.js`` files for
    communities that no longer exist; left in place they would be dead weight at
    best and — after a re-clustering that reuses the id — a chunk decoded against
    a stale ``fields`` header at worst. The sweep is scoped to the two filename
    shapes this module writes, so nothing else in ``viz/`` is touched.
    """
    chunk_dir = Path(output_path).parent / CHUNK_DIR_NAME
    if chunk_dir.exists():
        stale = list(chunk_dir.glob("chunk_*.js"))
        index = chunk_dir / SEARCH_INDEX_FILENAME
        if index.exists():
            stale.append(index)
        for path in stale:
            try:
                path.unlink()
            except OSError:  # pragma: no cover - permissions, not a code path
                pass
    if not files:
        return chunk_dir
    chunk_dir.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (chunk_dir / name).write_text(content, encoding="utf-8")  # nosec
    return chunk_dir


def _styles() -> str:
    return """<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body { height: 100%; }
  body { background: #0b0d17; color: #e0e3ee; font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; display: flex; height: 100vh; overflow: hidden; }
  #graph { flex: 1; position: relative; min-width: 0; background: radial-gradient(ellipse 80% 70% at 50% 45%, #161a30 0%, #0e1020 55%, #0b0d17 100%); }
  #graph canvas { display: block; }
  #sidebar { width: 288px; background: #10121f; border-left: 1px solid rgba(255,255,255,0.06); display: flex; flex-direction: column; overflow: hidden; }
  #sidebar-header { padding: 14px 16px; border-bottom: 1px solid rgba(255,255,255,0.06); font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.08em; color: #8a90a8; }
  #sidebar-slot { flex: 1; overflow-y: auto; display: flex; flex-direction: column; min-height: 0; }
  #search-wrap { padding: 12px; border-bottom: 1px solid rgba(255,255,255,0.06); position: relative; }
  #search { width: 100%; background: #0b0d17; border: 1px solid #262a42; color: #e0e3ee; padding: 8px 11px; border-radius: 8px; transition: border-color 0.15s, box-shadow 0.15s; font-size: 13px; outline: none; }
  #search:focus { border-color: #5B8DEF; box-shadow: 0 0 0 3px rgba(91,141,239,0.18); }
  #search-results { max-height: 160px; overflow-y: auto; padding: 4px 12px; border-bottom: 1px solid rgba(255,255,255,0.06); display: none; }
  .search-item { padding: 4px 6px; cursor: pointer; border-radius: 4px; font-size: 12px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .search-item:hover { background: #1b1f35; }
  #info-panel { padding: 14px 16px; border-bottom: 1px solid rgba(255,255,255,0.06); }
  #info-panel h3 { font-size: 11px; font-weight: 600; color: #8a90a8; margin-bottom: 8px; text-transform: uppercase; letter-spacing: 0.08em; }
  #info-content { font-size: 13px; color: #ccc; line-height: 1.6; word-break: break-word; }
  #info-content .field { margin-bottom: 4px; }
  #info-content .field b { color: #e0e0e0; }
  .empty { color: #5a5f78; font-style: italic; }
  .neighbor-link { display: block; padding: 2px 6px; margin: 2px 0; border-radius: 3px; cursor: pointer; font-size: 12px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; border-left: 3px solid #333; }
  .neighbor-link:hover { background: #1b1f35; }
  #neighbors-list { max-height: 160px; overflow-y: auto; margin-top: 4px; }
  #legend-wrap { padding: 12px 16px; border-bottom: 1px solid rgba(255,255,255,0.06); }
  #legend-wrap h3 { font-size: 11px; font-weight: 600; color: #8a90a8; margin-bottom: 10px; text-transform: uppercase; letter-spacing: 0.08em; }
  .legend-item { display: flex; align-items: center; gap: 8px; padding: 4px 0; cursor: pointer; border-radius: 4px; font-size: 12px; }
  .legend-item:hover { background: #1b1f35; padding-left: 4px; }
  .legend-item.dimmed { opacity: 0.35; }
  .legend-dot { width: 10px; height: 10px; border-radius: 50%; flex-shrink: 0; box-shadow: 0 0 0 2px rgba(255,255,255,0.06); }
  .legend-label { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .legend-count { color: #5a5f78; font-size: 11px; font-variant-numeric: tabular-nums; }
  #legend-controls { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; padding: 4px 0; }
  #legend-controls label { display: flex; align-items: center; gap: 6px; cursor: pointer; font-size: 12px; color: #aaa; user-select: none; }
  #legend-controls label:hover { color: #e0e0e0; }
  .legend-cb, #select-all-cb { appearance: none; -webkit-appearance: none; width: 14px; height: 14px; border: 1.5px solid #33384f; border-radius: 3px; background: #0b0d17; cursor: pointer; position: relative; flex-shrink: 0; }
  .legend-cb:checked, #select-all-cb:checked { background: #5B8DEF; border-color: #5B8DEF; }
  .legend-cb:checked::after, #select-all-cb:checked::after { content: ''; position: absolute; left: 3.5px; top: 1px; width: 4px; height: 7px; border: solid #fff; border-width: 0 2px 2px 0; transform: rotate(45deg); }
  #select-all-cb:indeterminate { background: #5B8DEF; border-color: #5B8DEF; }
  #select-all-cb:indeterminate::after { content: ''; position: absolute; left: 2px; top: 5px; width: 8px; height: 2px; background: #fff; border: none; transform: none; }
  #stats { padding: 10px 16px; border-top: 1px solid rgba(255,255,255,0.06); font-size: 11px; color: #5a5f78; }
  #loading { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; background: #0b0d17; color: #666; font-size: 13px; z-index: 10; }
  #loading.hidden { display: none; }
  #error { position: absolute; left: 16px; top: 16px; right: 16px; padding: 10px 12px; background: #3b1220; border: 1px solid #7f1d1d; color: #fca5a5; font-size: 12px; border-radius: 6px; display: none; white-space: pre-wrap; z-index: 20; }
  #zoom-hud { position: absolute; left: 14px; top: 14px; z-index: 15; display: flex; align-items: center; gap: 8px; padding: 6px 8px 6px 10px; background: rgba(16, 18, 31, 0.82); border: 1px solid rgba(255,255,255,0.07); border-radius: 10px; backdrop-filter: blur(8px); -webkit-backdrop-filter: blur(8px); box-shadow: 0 6px 24px rgba(0,0,0,0.35); font-size: 12px; color: #ccc; user-select: none; }
  #zoom-levels { display: flex; align-items: center; gap: 4px; }
  .zoom-step { padding: 3px 9px; border-radius: 6px; color: #6b7090; white-space: nowrap; }
  .zoom-step.active { background: #5B8DEF; color: #fff; }
  .zoom-step.disabled { opacity: 0.35; }
  .zoom-sep { color: #33384f; }
  #zoom-reset { background: transparent; border: 1px solid #2c3150; color: #b4b9cf; font: inherit; padding: 3px 10px; border-radius: 6px; cursor: pointer; }
  #zoom-reset:hover { border-color: #5B8DEF; color: #fff; }
  #heat-wrap { padding: 10px 16px; border-bottom: 1px solid rgba(255,255,255,0.06); }
  #heat-wrap label { display: flex; align-items: center; gap: 8px; cursor: pointer; font-size: 12px; color: #aaa; user-select: none; }
  #heat-wrap label:hover { color: #e0e0e0; }
  #heat-toggle { appearance: none; -webkit-appearance: none; width: 14px; height: 14px; border: 1.5px solid #33384f; border-radius: 3px; background: #0b0d17; cursor: pointer; position: relative; flex-shrink: 0; }
  #heat-toggle:checked { background: #ff3b30; border-color: #ff3b30; }
  #heat-toggle:checked::after { content: ''; position: absolute; left: 3.5px; top: 1px; width: 4px; height: 7px; border: solid #fff; border-width: 0 2px 2px 0; transform: rotate(45deg); }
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


def _heat_toggle(meta: dict) -> str:
    """The heat-overlay checkbox, or nothing (T1.10 / PRD M1.4).

    Emitted only when the graph actually carries ``scar_count``/
    ``churn_score`` on at least one node — every ``graph.json`` in this repo
    until M2 ships (module docstring), so this returns ``""`` for every
    fixture today and the sidebar gets no extra DOM at all. Placed next to the
    legend (:func:`_zoom_hud` covers the top-of-canvas HUD; this is sidebar
    chrome, matching where T1.6 put search/legend controls).
    """
    heat = meta.get("heat", {})
    if not heat.get("enabled"):
        return ""
    checked = " checked" if heat.get("default_on") else ""
    return (
        '    <div id="heat-wrap">\n'
        f'      <label><input type="checkbox" id="heat-toggle"{checked}>'
        "Heat overlay (scar/churn)</label>\n"
        "    </div>\n"
    )


def _drift_toggle(meta: dict) -> str:
    """The drift-badge checkbox, or nothing (T4.2 / PRD M4).

    Emitted only when some node actually carries a ``drift`` attr, mirroring
    :func:`_heat_toggle` exactly — so on a graph nothing has been drift-analysed
    on, the sidebar gets no extra DOM at all and the glue script's
    ``driftOverlayOn`` has no way to become true.
    """
    drift = meta.get("drift", {})
    if not drift.get("enabled"):
        return ""
    checked = " checked" if drift.get("default_on") else ""
    return (
        '    <div id="drift-wrap">\n'
        f'      <label><input type="checkbox" id="drift-toggle"{checked}>'
        "Intent drift badges</label>\n"
        "    </div>\n"
    )


def _glue_script(camera_ratio: float) -> str:
    """The ~90 lines of glue between the embedded payload and Sigma.

    Everything data-dependent is read out of the JSON payload; this string is
    constant apart from the fallback ratio, so it stays greppable and diffable.
    """
    fallback_ratio = repr(_safe_camera_ratio(camera_ratio))
    fallback_label_max_ratio = repr(LABEL_MAX_RATIO)
    fallback_edge_budget = repr(EDGE_BUDGET_DEFAULT)
    register_fn = CHUNK_REGISTER_FN
    search_register_fn = SEARCH_REGISTER_FN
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

    // ---------------------------------------------------------------------
    // T1.8 wire format. Nodes/edges/stubs arrive as positional arrays ordered
    // by DATA.fields — the repeated JSON key names were ~6 MB of the 25k
    // fixture's 20 MB (T1.5). Colour and community name are not transmitted per
    // node at all; they are functions of `community`, resolved through COMM.
    // ---------------------------------------------------------------------
    var FIELDS = DATA.fields || {{}};
    var COMM = DATA.communities || {{}};
    var PALETTE = (DATA.meta && DATA.meta.palette) || ['#4E79A7'];
    var EDGE_SIZE = (DATA.meta && DATA.meta.edge_size) || {{ extracted: 0.6, default: 0.3 }};

    function rowsToObjects(rows, fields) {{
      var out = new Array(rows.length), k, j, row, obj;
      for (k = 0; k < rows.length; k++) {{
        row = rows[k];
        obj = {{}};
        for (j = 0; j < fields.length; j++) obj[fields[j]] = row[j];
        out[k] = obj;
      }}
      return out;
    }}
    // Colour and name are functions of the community id, not per-node data.
    // Mirrors exporters/base.COMMUNITY_COLORS indexing exactly (the double
    // modulo only guards a hypothetical negative id).
    function commColor(cid) {{
      return PALETTE[((Number(cid) % PALETTE.length) + PALETTE.length) % PALETTE.length];
    }}
    function commName(cid) {{
      var name = COMM[cid];
      return name === undefined ? ('Community ' + cid) : name;
    }}

    // -----------------------------------------------------------------------
    // Visual theme. Sigma v3 blends non-premultiplied alpha additively, so a
    // translucent colour turns white wherever items overlap (dense edge
    // bundles, stacked tiles). Every "faded" colour is therefore an OPAQUE
    // colour pre-mixed toward the canvas background instead. `mixBg` is
    // memoised: the reducers call it per node per frame.
    // -----------------------------------------------------------------------
    var BG = (DATA.meta && DATA.meta.background) || '#0b0d17';
    var TILE_FORCED_LABELS = (DATA.meta && typeof DATA.meta.tile_forced_labels === 'number')
      ? DATA.meta.tile_forced_labels : 12;
    var mixCache = new Map();
    function mixBg(hex, t) {{
      var key = hex + '|' + t;
      var hit = mixCache.get(key);
      if (hit !== undefined) return hit;
      var a = hexToRgb(hex), b = hexToRgb(BG), out = hex;
      if (a && b) {{
        out = '#' + toHex2(a.r + (b.r - a.r) * t)
                  + toHex2(a.g + (b.g - a.g) * t)
                  + toHex2(a.b + (b.b - a.b) * t);
      }}
      mixCache.set(key, out);
      return out;
    }}
    // Fill / rim / edge tints, as fractions of the way to the background.
    var TILE_FILL_FADE = 0.74;   // tiles: dark tinted disc inside a bright ring
    var NODE_RIM_FADE = 0.55;    // nodes: a darker rim of their own hue
    var EDGE_FADE = 0.62;        // edges: tinted by their source's community
    var TILE_EDGE_FADE = 0.72;
    var DIM_FADE = 0.86;         // anything outside the hovered neighbourhood
    var HOVER_LABEL_MAX = 24;    // neighbours named on hover, at most

    // -----------------------------------------------------------------------
    // T1.10 heat overlay (PRD M1.4) — stub now, data later (M2 mines git
    // history into scar_count/churn_score). HEAT.enabled is false on every
    // graph.json in this repo today, and every function below is a no-op
    // whenever it is: blendToHot returns its input unchanged, and nothing
    // calls it at all once heatOverlayOn (below) is false. See the Python
    // module docstring's "Heat overlay" section for the full design.
    // -----------------------------------------------------------------------
    var HEAT = (DATA.meta && DATA.meta.heat) || {{ enabled: false }};
    var HEAT_HOT = HEAT.hot_color || '#ff3b30';
    var HEAT_BLEND_MAX = typeof HEAT.blend_max === 'number' ? HEAT.blend_max : 0.7;

    // -----------------------------------------------------------------------
    // T4.2 drift badge. Identical contract to HEAT above: DRIFT.enabled is
    // false on every graph that has not been drift-analysed, the per-node
    // `drift` field is absent from the wire format when it is, and no code
    // path below does anything at all in that state.
    // -----------------------------------------------------------------------
    var DRIFT = (DATA.meta && DATA.meta.drift) || {{ enabled: false }};
    var DRIFT_BADGE = DRIFT.badge || '';
    var DRIFT_LABELS = DRIFT.labels || {{}};

    function hexToRgb(hex) {{
      var m = /^#?([0-9a-f]{{6}})$/i.exec(String(hex || ''));
      if (!m) return null;
      var n = parseInt(m[1], 16);
      return {{ r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 }};
    }}
    function toHex2(v) {{
      var b = v < 0 ? 0 : (v > 255 ? 255 : Math.round(v));
      var s = b.toString(16);
      return s.length === 1 ? '0' + s : s;
    }}
    // Blends `hex` toward HEAT_HOT by `t * HEAT_BLEND_MAX` (t clamped to
    // [0, 1]). Additive, never a replacement: HEAT_BLEND_MAX < 1 guarantees
    // the base community colour is still visible at t == 1 (PRD M1.4 — "shade
    // intensity" not "recolour"). Returns `hex` unchanged for any input that
    // is not a real heat value, which is what makes this a true no-op when
    // heat data is absent (t is then always undefined).
    function blendToHot(hex, t) {{
      if (typeof t !== 'number' || !isFinite(t) || t <= 0) return hex;
      var c1 = hexToRgb(hex), c2 = hexToRgb(HEAT_HOT);
      if (!c1 || !c2) return hex;
      var f = (t > 1 ? 1 : t) * HEAT_BLEND_MAX;
      return '#' + toHex2(c1.r + (c2.r - c1.r) * f)
                 + toHex2(c1.g + (c2.g - c1.g) * f)
                 + toHex2(c1.b + (c2.b - c1.b) * f);
    }}

    var graph = new graphology.Graph({{ type: 'mixed', multi: false }});
    var i, n, e;

    function nodeAttrs(o) {{
      return {{
        label: o.label, x: o.x, y: o.y, size: o.size, color: commColor(o.community),
        community: o.community, community_name: commName(o.community),
        source_file: o.source_file || '', source_location: o.source_location || '',
        file_type: o.file_type || '', degree: o.degree || 0, level: o.level,
        // Undefined whenever HEAT.enabled is false (the field isn't even in
        // FIELDS.node then) — the reducer's typeof check treats that exactly
        // like "no heat", which is the point.
        heat: o.heat,
        borderSize: o.level === 1 ? 0.24 : 0.16,
        isStub: false
      }};
    }}
    // A real node always wins over a stub of the same id: this is how a chunk
    // arriving later upgrades a boundary stub in place rather than duplicating
    // it or leaving a half-empty info panel behind.
    function addFullNode(o) {{
      if (graph.hasNode(o.id)) graph.mergeNodeAttributes(o.id, nodeAttrs(o));
      else graph.addNode(o.id, nodeAttrs(o));
    }}
    // The far end of a cross-community edge, drawn from a chunk that does not
    // own it. Never overwrites anything already present.
    function addStubNode(o) {{
      if (graph.hasNode(o.id)) return;
      graph.addNode(o.id, {{
        label: o.label, x: o.x, y: o.y, size: o.size, color: commColor(o.community),
        community: o.community, community_name: commName(o.community),
        source_file: '', source_location: '', file_type: '', degree: 0,
        level: o.level, borderSize: o.level === 1 ? 0.24 : 0.16, isStub: true
      }});
    }}
    // Edges are tinted by their source's community, pre-faded (see mixBg).
    function edgeTint(nodeId) {{
      return mixBg(commColor(graph.getNodeAttribute(nodeId, 'community')), EDGE_FADE);
    }}
    function addEdgeObj(o) {{
      // Both endpoints are guaranteed present within a chunk (its own nodes plus
      // a stub for every remote boundary endpoint), but a defensive check beats
      // graphology throwing and blanking the canvas mid-load.
      if (!graph.hasNode(o.source) || !graph.hasNode(o.target)) return;
      // mergeEdge, not addEdge: a boundary edge is shipped in BOTH of the chunks
      // it touches, so the second copy must collapse rather than throw.
      graph.mergeEdge(o.source, o.target, {{
        size: o.confidence === 'EXTRACTED' ? EDGE_SIZE.extracted : EDGE_SIZE.default,
        color: edgeTint(o.source),
        relation: o.relation, confidence: o.confidence,
        // T1.9: what the per-level edge budget ranks on. New edges arriving
        // (chunk load) invalidate the cached budget — see markBudgetDirty().
        weight: typeof o.weight === 'number' ? o.weight : 1
      }});
      markBudgetDirty();
    }}

    // Inline nodes/edges: the whole graph when chunking is off, empty when on.
    var inlineNodes = rowsToObjects(DATA.nodes || [], FIELDS.node || []);
    for (i = 0; i < inlineNodes.length; i++) addFullNode(inlineNodes[i]);
    var inlineEdges = rowsToObjects(DATA.edges || [], FIELDS.edge || []);
    for (i = 0; i < inlineEdges.length; i++) addEdgeObj(inlineEdges[i]);

    // ---------------------------------------------------------------------
    // T1.7 semantic zoom — level-0 community tiles live in the SAME graphology
    // graph as the real nodes, distinguished by `isTile`. Two reasons: Sigma
    // frames one coordinate system per graph, so tiles drawn from a second
    // graph could not stay registered with the nodes they stand for; and every
    // tile centroid is inside the real nodes' bounding box, so adding them
    // cannot move anything already on screen.
    // ---------------------------------------------------------------------
    var SZ = (DATA.meta && DATA.meta.semantic_zoom) || {{ enabled: false }};
    // Tile id/label/colour are all derived from the community id — see
    // TILE_FIELDS in webgl_html.py for why none of the three is transmitted.
    var TILE_PREFIX = SZ.tile_prefix || '__community:';
    function tileId(cid) {{ return TILE_PREFIX + cid; }}
    var tiles = rowsToObjects(DATA.tiles || [], FIELDS.tile || []);
    for (i = 0; i < tiles.length; i++) {{
      tiles[i].id = tileId(tiles[i].community);
      tiles[i].label = commName(tiles[i].community);
      tiles[i].color = commColor(tiles[i].community);
    }}
    if (SZ.enabled) {{
      for (i = 0; i < tiles.length; i++) {{
        n = tiles[i];
        graph.addNode(n.id, {{
          label: n.label, x: n.x, y: n.y, size: n.size, color: n.color,
          community: n.community, community_name: n.label,
          member_count: n.member_count, isTile: true, level: 0,
          borderSize: 0.13,
          // T1.10: MAX of member heat, not sum/mean — see _community_tiles.
          // Undefined when HEAT.enabled is false, same as a real node.
          heat: n.heat
        }});
      }}
      var tileEdges = rowsToObjects(DATA.tile_edges || [], FIELDS.tile_edge || []);
      for (i = 0; i < tileEdges.length; i++) {{
        e = tileEdges[i];
        graph.mergeEdge(tileId(e.cu), tileId(e.cv), {{
          // Wire size runs 0.5-4 px; drawn at ~55% so the overview reads as
          // threads between regions rather than ropes.
          size: Math.max(0.35, e.size * 0.55),
          color: mixBg(commColor(e.cu), TILE_EDGE_FADE),
          weight: e.weight, isTile: true
        }});
      }}
    }}

    var LEGEND = rowsToObjects(DATA.legend || [], FIELDS.legend || []);
    for (i = 0; i < LEGEND.length; i++) {{
      LEGEND[i].color = commColor(LEGEND[i].cid);
      LEGEND[i].label = commName(LEGEND[i].cid);
    }}

    // Only the biggest regions are guaranteed a label at the overview; the
    // rest compete for space through Sigma's label grid (see the reducer).
    var forcedTileLabels = new Set();
    (function () {{
      var ranked = tiles.slice().sort(function (a, b) {{
        return (b.member_count || 0) - (a.member_count || 0);
      }});
      for (var k = 0; k < ranked.length && k < TILE_FORCED_LABELS; k++) {{
        forcedTileLabels.add(ranked[k].id);
      }}
    }})();

    var LABEL_FONT = 'Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
    // Labels get a background-coloured halo so they stay legible over edges,
    // and tiles (regions) are set bolder and larger than node labels.
    function drawLabel(ctx, data, settings) {{
      if (!data.label) return;
      var tile = !!data.isTile;
      var size = tile ? 13 : settings.labelSize;
      ctx.font = (tile ? '600 ' : '500 ') + size + 'px ' + LABEL_FONT;
      var x = data.x + data.size + 4, y = data.y + size / 3;
      ctx.lineJoin = 'round';
      ctx.lineWidth = 3.5;
      ctx.strokeStyle = BG;
      ctx.strokeText(data.label, x, y);
      ctx.fillStyle = tile ? '#eef0fa' : '#c4c9de';
      ctx.fillText(data.label, x, y);
    }}
    // Hover: a dark pill with a ring in the node's own colour, instead of
    // Sigma's default white box (which glares on a dark canvas).
    function drawHover(ctx, data, settings) {{
      var tile = !!data.isTile;
      var size = tile ? 13 : settings.labelSize;
      ctx.font = '600 ' + size + 'px ' + LABEL_FONT;
      var label = data.label || '';
      var w = label ? ctx.measureText(label).width : 0;
      var pad = 6, h = size + pad * 2 - 2;
      var x0 = data.x - data.size - 4, y0 = data.y - h / 2;
      var width = (label ? data.size * 2 + w + pad * 2 + 4 : data.size * 2 + 8);
      var r = h / 2;
      ctx.beginPath();
      ctx.moveTo(x0 + r, y0);
      ctx.arcTo(x0 + width, y0, x0 + width, y0 + h, r);
      ctx.arcTo(x0 + width, y0 + h, x0, y0 + h, r);
      ctx.arcTo(x0, y0 + h, x0, y0, r);
      ctx.arcTo(x0, y0, x0 + width, y0, r);
      ctx.closePath();
      ctx.fillStyle = 'rgba(18, 21, 38, 0.94)';
      ctx.shadowColor = 'rgba(0, 0, 0, 0.5)';
      ctx.shadowBlur = 12;
      ctx.fill();
      ctx.shadowBlur = 0;
      ctx.lineWidth = 1.25;
      ctx.strokeStyle = data.borderColor || data.color || '#5B8DEF';
      ctx.stroke();
      if (label) {{
        ctx.fillStyle = '#f2f4fb';
        ctx.fillText(label, data.x + data.size + 4, data.y + size / 3);
      }}
    }}

    var R = Sigma.rendering || {{}};
    // Ring + fill in one node program. Per-node `borderColor`/`borderSize`
    // are set by the node reducer: tiles get a bright ring around a dark fill,
    // nodes a darker rim of their own hue (which also separates overlaps).
    var nodePrograms = {{}};
    if (R.createNodeBorderProgram) {{
      nodePrograms.circle = R.createNodeBorderProgram({{
        borders: [
          {{ size: {{ attribute: 'borderSize', defaultValue: 0.16 }}, color: {{ attribute: 'borderColor' }} }},
          {{ size: {{ fill: true }}, color: {{ attribute: 'color' }} }}
        ],
        drawLabel: drawLabel,
        drawHover: drawHover
      }});
    }}
    var edgePrograms = {{}};
    if (R.EdgeRectangleProgram) edgePrograms.line = R.EdgeRectangleProgram;
    if (R.EdgeCurveProgram) edgePrograms.curve = R.EdgeCurveProgram;

    var renderer = new Sigma(graph, document.getElementById('graph'), {{
      renderLabels: true,
      labelColor: {{ color: '#c4c9de' }},
      labelSize: 11,
      labelWeight: '500',
      labelFont: LABEL_FONT,
      labelRenderedSizeThreshold: 6,
      labelDensity: 0.4,
      labelGridCellSize: 140,
      defaultDrawNodeLabel: drawLabel,
      defaultDrawNodeHover: drawHover,
      nodeProgramClasses: nodePrograms,
      edgeProgramClasses: edgePrograms,
      defaultEdgeType: edgePrograms.curve ? 'curve' : 'line',
      defaultNodeColor: '#5B8DEF',
      defaultEdgeColor: '#1c2036',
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
    // T1.9 label threshold — a hard cutoff distinct from labelDensity/
    // labelGridCellSize (T1.7), which only pick *which* labels win once
    // labels are already on. Sigma's `renderLabels` setting short-circuits
    // its whole label pass (including forced ones — see the module docstring)
    // when false, so past this ratio nothing is labeled at all, tile names
    // included. Applied once here for the opening frame and again on every
    // `camera.on('updated', ...)` below.
    // -----------------------------------------------------------------------
    var LABEL_MAX_RATIO = (DATA.meta && DATA.meta.label_max_ratio) || {fallback_label_max_ratio};
    renderer.setSetting('renderLabels', ratio <= LABEL_MAX_RATIO);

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

    // -----------------------------------------------------------------------
    // T1.8 chunk loading.
    //
    // Only level-0 data ships inside this file. A community's nodes and edges
    // live in viz/chunk_<cid>.js and are pulled in by injecting a script tag
    // with a src — deliberately NOT the fetch API, which Chrome refuses across
    // file:// siblings (opaque origin => cross-origin). Each chunk file calls
    // SPRAWL_REGISTER_CHUNK below, so a chunk can never land before its handler.
    // -----------------------------------------------------------------------
    var CH = (DATA.meta && DATA.meta.chunking) || {{ enabled: false }};
    var chunkAvailable = new Set(CH.communities || []);
    var chunkLoaded = new Set();
    var chunkPending = new Set();
    var chunkFailed = new Set();
    var chunkWaiters = {{}};

    function chunkUrl(cid) {{
      return CH.dir + '/' + String(CH.file_template).replace('{{cid}}', String(cid));
    }}

    function applyChunk(chunk) {{
      var objs, k;
      // Own nodes first, so a stub shipped by a neighbour is upgraded rather
      // than the other way round.
      objs = rowsToObjects(chunk.nodes || [], FIELDS.node || []);
      for (k = 0; k < objs.length; k++) addFullNode(objs[k]);
      objs = rowsToObjects(chunk.stubs || [], FIELDS.stub || []);
      for (k = 0; k < objs.length; k++) addStubNode(objs[k]);
      objs = rowsToObjects(chunk.edges || [], FIELDS.edge || []);
      for (k = 0; k < objs.length; k++) addEdgeObj(objs[k]);
      objs = rowsToObjects(chunk.boundary || [], FIELDS.edge || []);
      for (k = 0; k < objs.length; k++) addEdgeObj(objs[k]);
    }}

    window.{register_fn} = function (cid, chunk) {{
      cid = Number(cid);
      chunkPending.delete(cid);
      if (chunkLoaded.has(cid)) return;
      chunkLoaded.add(cid);
      try {{
        applyChunk(chunk);
      }} catch (err) {{
        chunkFailed.add(cid);
      }}
      var waiters = chunkWaiters[cid] || [];
      chunkWaiters[cid] = [];
      renderer.refresh();
      for (var k = 0; k < waiters.length; k++) {{
        try {{ waiters[k](); }} catch (err) {{ /* one waiter must not kill the rest */ }}
      }}
    }};

    // Loads community `cid` if it is not already here, then calls `cb`. Calling
    // it for an already-loaded or non-existent community is a synchronous no-op,
    // so callers never need to know whether chunking is on.
    function ensureChunk(cid, cb) {{
      cid = Number(cid);
      if (!CH.enabled || chunkLoaded.has(cid) || !chunkAvailable.has(cid)) {{
        if (cb) cb();
        return;
      }}
      if (cb) {{
        if (!chunkWaiters[cid]) chunkWaiters[cid] = [];
        chunkWaiters[cid].push(cb);
      }}
      if (chunkPending.has(cid)) return;
      chunkPending.add(cid);
      chunkFailed.delete(cid);
      var el = document.createElement('script');
      el.src = chunkUrl(cid);
      el.async = true;
      el.onerror = function () {{
        chunkPending.delete(cid);
        chunkFailed.add(cid);
        // Waiters are dropped, not run: they exist to act on data that is not
        // coming. The tile label and the info panel report the failure instead
        // of spinning forever.
        chunkWaiters[cid] = [];
        if (selectedTile === tileId(cid)) showTileInfo(selectedTile);
        renderer.refresh();
      }};
      document.head.appendChild(el);
      // Immediate repaint so the tile picks up its "loading..." label instead of
      // the click looking dead while the file is in flight.
      renderer.refresh();
    }}

    // Anything whose tile is on (or near) screen gets its chunk, so panning at
    // level 1 fills in as you go. The half-viewport margin covers communities
    // whose centroid is just off-screen while their members are not.
    function ensureVisibleChunks() {{
      if (!CH.enabled || !tiles.length) return;
      var dims = renderer.getDimensions();
      var mx = dims.width * 0.5, my = dims.height * 0.5, t, p;
      for (var k = 0; k < tiles.length; k++) {{
        t = tiles[k];
        if (chunkLoaded.has(t.community) || chunkPending.has(t.community)) continue;
        if (hiddenCommunities && hiddenCommunities.has(t.community)) continue;
        p = renderer.graphToViewport({{ x: t.x, y: t.y }});
        if (p.x >= -mx && p.x <= dims.width + mx &&
            p.y >= -my && p.y <= dims.height + my) {{
          ensureChunk(t.community);
        }}
      }}
    }}

    var chunkSweepTimer = null;
    function scheduleChunkSweep() {{
      if (!CH.enabled || chunkSweepTimer) return;
      chunkSweepTimer = setTimeout(function () {{
        chunkSweepTimer = null;
        // Level 0 is the tile view: it needs no chunk at all, which is what
        // keeps the initial payload small.
        if (currentLevel >= 1) ensureVisibleChunks();
      }}, 120);
    }}

    // Defensive: chunking without semantic zoom would leave the graph empty with
    // nothing to trigger a load. The exporter never emits that combination, but
    // a hand-edited payload must degrade to "load everything", not to a blank
    // canvas.
    if (CH.enabled && !SZ.enabled) {{
      (CH.communities || []).forEach(function (cid) {{ ensureChunk(cid); }});
    }}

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
      if (data.isTile) {{
        // A tile normally belongs to level 0 only, but it survives past that
        // while its chunk is in flight (or failed): it is the loading indicator,
        // and it sits exactly where the missing detail will appear.
        return lvl === 0 ||
          chunkPending.has(data.community) || chunkFailed.has(data.community);
      }}
      // Stubs obey the same rule as the real node they stand in for, so a
      // partially-loaded graph draws its cross-community edges exactly the way
      // a fully-loaded one does — never a vanished edge (T1.7 finding).
      return data.level <= lvl;
    }}

    // -----------------------------------------------------------------------
    // T1.9 per-level edge budget for levels 1/2 (level 0's tile edges are
    // already capped at export time — see EDGE_BUDGET_DEFAULT in
    // webgl_html.py). At most EDGE_BUDGET edges stay visible at whichever
    // level is on screen, kept by descending `weight`.
    //
    // This is a render-time filter, not a wire-time one, on purpose: unlike
    // tile edges (inline, one shot), level-1/2 edges arrive from per-community
    // chunks, and a boundary edge is shipped in *both* chunks it touches
    // (T1.8). Trimming at export time could not guarantee both copies make the
    // same keep/drop decision without either chunk knowing about the other,
    // which would either silently vanish an edge or violate "renders as soon
    // as either side is loaded". Filtering the whole loaded graph at render
    // time sidesteps that entirely.
    //
    // The candidate scan is O(edges currently in the graph) and only runs when
    // `budgetDirty` — set by a level change, a chunk landing, or a legend
    // toggle, all of which can change which edges are even candidates — so the
    // reducer's per-frame cost is a Set lookup, same as every other check in
    // it.
    // -----------------------------------------------------------------------
    var EDGE_BUDGET = (DATA.meta && DATA.meta.edge_budget);
    if (typeof EDGE_BUDGET !== 'number' || !isFinite(EDGE_BUDGET) || EDGE_BUDGET < 0) {{
      EDGE_BUDGET = {fallback_edge_budget};
    }}
    var budgetedEdges = null; // null == no cap in effect right now
    var budgetDirty = true;

    function markBudgetDirty() {{ budgetDirty = true; }}

    function ensureEdgeBudget() {{
      if (!budgetDirty) return;
      budgetDirty = false;
      // Tiles have their own export-time cap, and at level 0 with nothing
      // click-expanded there is no node-level edge on screen to filter. But a
      // tile click (T1.7's "click-to-peek": expand one community's file nodes
      // in place while the camera stays above the level-0 boundary) puts real
      // edges on screen without changing `currentLevel` — skipping the budget
      // whenever `currentLevel === 0` used to skip it then too, letting an
      // expanded community's edges render uncapped. `expanded.size` is what
      // actually decides whether node-level edges can be visible right now.
      if ((currentLevel === 0 && expanded.size === 0) || EDGE_BUDGET <= 0) {{
        budgetedEdges = null; return;
      }}
      var candidates = [];
      graph.forEachEdge(function (edge, attrs, source, target, sAttrs, tAttrs) {{
        if (attrs.isTile) return;
        if (!isVisible(source, sAttrs) || !isVisible(target, tAttrs)) return;
        candidates.push(edge);
      }});
      if (candidates.length <= EDGE_BUDGET) {{ budgetedEdges = null; return; }}
      // Heaviest first; edge key as a tie-break so the truncation is stable
      // run-to-run for an unchanged graph (same rationale as the tile-edge cap).
      candidates.sort(function (a, b) {{
        var wa = graph.getEdgeAttribute(a, 'weight') || 0;
        var wb = graph.getEdgeAttribute(b, 'weight') || 0;
        if (wb !== wa) return wb - wa;
        return a < b ? -1 : (a > b ? 1 : 0);
      }});
      budgetedEdges = new Set(candidates.slice(0, EDGE_BUDGET));
    }}

    function applyLevel(next) {{
      if (next === currentLevel) return;
      currentLevel = next;
      markBudgetDirty();
      updateZoomHud();
      scheduleChunkSweep();
      renderer.refresh();
    }}

    camera.on('updated', function (state) {{
      if (state.ratio === 1) camera.setState({{ ratio: 1.0000001 }});
      renderer.setSetting('renderLabels', state.ratio <= LABEL_MAX_RATIO);
      if (SZ.enabled) applyLevel(levelForRatio(state.ratio, currentLevel));
      scheduleChunkSweep();
    }});

    // -----------------------------------------------------------------------
    // T1.6 sidebar state. All three interact through the shared node/edge
    // reducers below rather than mutating the graphology graph directly, so
    // hide/highlight is purely a render-time concern and never touches DATA.
    // -----------------------------------------------------------------------
    var selectedNode = null;
    // The tile whose info panel is currently open, if any — so a chunk landing
    // can refresh the panel it is described in rather than leaving it stale.
    var selectedTile = null;
    var searchMatches = null; // Set<nodeId> | null (null == no active search)
    var hiddenCommunities = new Set();

    var infoEl = document.getElementById('info-content');

    function neighborColor(nid) {{
      var attrs = graph.getNodeAttributes(nid);
      return (attrs && attrs.color) || '#555';
    }}

    // Populates the info panel via textContent/createElement only — node
    // labels, source paths and community names are graph-derived (ultimately
    // user-controlled, e.g. via `sprawl add`), so nothing here ever touches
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

      // A stub carries only id/label/position — its real fields arrive with its
      // own chunk. Say so rather than rendering "unknown" as if it were known.
      var infoRows = [
       ['Type', a.isStub ? '(loading full record...)' : (a.file_type || 'unknown')],
       ['Community', a.community_name],
       ['Source', sourceText],
       ['Degree', a.degree]];
      // T4.2: only ever appended when this node actually carries a severity
      // code, so an un-analysed graph's panel is byte-identical to before.
      if (a.drift) {{
        infoRows.push(['Intent drift',
          (DRIFT_LABELS[String(a.drift)] || 'flagged')]);
      }}
      infoRows.forEach(function (pair) {{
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
      selectedTile = null;
      renderer.refresh();
    }}

    // The level-0 counterpart of showInfo: a tile stands for a whole community,
    // so it gets member/edge counts instead of a source location. Same
    // createElement/textContent discipline — the label is graph-derived.
    function showTileInfo(tid) {{
      var a = graph.getNodeAttributes(tid);
      if (!a) return;
      infoEl.textContent = '';

      var nameRow = document.createElement('div');
      nameRow.className = 'field';
      var b = document.createElement('b');
      b.textContent = String(a.label);
      nameRow.appendChild(b);
      infoEl.appendChild(nameRow);

      var loadState = !CH.enabled || chunkLoaded.has(a.community) ? 'loaded'
        : (chunkFailed.has(a.community) ? 'failed to load'
          : (chunkPending.has(a.community) ? 'loading...' : 'not loaded yet'));

      [['Type', 'community region'],
       ['Members', a.member_count],
       ['Detail', loadState],
       ['Neighbor regions', graph.neighbors(tid).length]].forEach(function (pair) {{
        var row = document.createElement('div');
        row.className = 'field';
        row.textContent = pair[0] + ': ' + pair[1];
        infoEl.appendChild(row);
      }});

      selectedNode = null;
      selectedTile = tid;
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
      if (!display) {{
        // A node added by a chunk that landed microseconds ago has no display
        // data until Sigma reprocesses. One refresh, one retry, then give up.
        renderer.refresh();
        display = renderer.getNodeDisplayData(nodeId);
      }}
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
    // Two steps because the community's nodes may not be here yet: ask for the
    // chunk (which paints the tile as "loading..." immediately), then frame the
    // region once it has arrived. Already-loaded communities take the callback
    // synchronously, so nothing changes for the non-chunked path.
    function zoomIntoCommunity(cid) {{
      expanded.add(cid);
      // A newly-expanded community's edges must be considered by the T1.9
      // budget even when its chunk was already loaded (nothing else marks
      // this dirty in that case — a repeat ensureChunk() call runs its
      // callback synchronously without re-merging edges, so addEdgeObj's
      // markBudgetDirty() side effect never fires). Without this, a second
      // expanded community sharing the stale candidate set would have every
      // one of its edges hidden outright instead of merely budget-capped.
      markBudgetDirty();
      updateZoomHud();
      var tid = tileId(cid);
      ensureChunk(cid, function () {{
        frameCommunity(cid);
        // Repaint the panel if it is still showing this tile, so "Detail:
        // loading..." becomes "loaded" instead of lying until the next click.
        if (selectedTile === tid) showTileInfo(tid);
      }});
      // ... and repaint it now too, so the state it reports is post-request.
      // (For an already-loaded community the callback above ran synchronously
      // and this is a harmless second identical render.)
      if (selectedTile === tid) showTileInfo(tid);
    }}

    function frameCommunity(cid) {{
      var members = graph.filterNodes(function (nid, data) {{
        return !data.isTile && !data.isStub && data.community === cid;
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
      // Clicking the far end of a cross-community edge is a request for that
      // community: pull its chunk, then show the real record rather than the
      // stub's placeholder fields.
      if (attrs && attrs.isStub) {{
        var stubId = ev.node, stubCid = attrs.community;
        showInfo(stubId);
        ensureChunk(stubCid, function () {{ showInfo(stubId); }});
        return;
      }}
      showInfo(ev.node);
    }});
    // Hover focus: the hovered node and its direct neighbours stay lit, every
    // other node and edge fades toward the background (see the reducers).
    renderer.on('enterNode', function (ev) {{
      document.body.style.cursor = 'pointer';
      hoveredNode = ev.node;
      hoveredNeighbors = new Set(graph.neighbors(ev.node));
      renderer.refresh({{ skipIndexation: true }});
    }});
    renderer.on('leaveNode', function () {{
      document.body.style.cursor = 'default';
      hoveredNode = null;
      hoveredNeighbors = null;
      renderer.refresh({{ skipIndexation: true }});
    }});
    renderer.on('clickStage', function () {{
      selectedNode = null;
      selectedTile = null;
      renderer.refresh();
    }});

    // -------------------------------------------------------------------
    // Search — filters/highlights nodes by label as you type; selecting a
    // result jumps the camera to it (goToNode) the same way a neighbor or
    // legend click does.
    // -------------------------------------------------------------------
    var searchInput = document.getElementById('search');
    var searchResults = document.getElementById('search-results');

    // -------------------------------------------------------------------
    // Search index. Search spans EVERY node in the graph, loaded or not — the
    // contract T1.6 established and T1.8 must not quietly narrow. At 25k nodes
    // an inline id+label table is ~1 MB, so it ships as one more lazy chunk
    // (viz/search_index.js) pulled on first use of the box. Until it lands the
    // dropdown says so instead of returning a truthful-looking empty result.
    // -------------------------------------------------------------------
    var SEARCH_ROWS = null;
    var searchIndexPending = false;
    var searchIndexWaiters = [];

    window.{search_register_fn} = function (rows) {{
      SEARCH_ROWS = rowsToObjects(rows || [], FIELDS.search || []);
      searchIndexPending = false;
      var waiters = searchIndexWaiters;
      searchIndexWaiters = [];
      for (var k = 0; k < waiters.length; k++) {{
        try {{ waiters[k](); }} catch (err) {{ /* keep the rest alive */ }}
      }}
    }};

    function ensureSearchIndex(cb) {{
      if (SEARCH_ROWS) {{ if (cb) cb(); return; }}
      if (!CH.enabled || !CH.search_index) {{
        // Not chunked: every node is already inline, so the index is free.
        SEARCH_ROWS = inlineNodes;
        if (cb) cb();
        return;
      }}
      if (cb) searchIndexWaiters.push(cb);
      if (searchIndexPending) return;
      searchIndexPending = true;
      var el = document.createElement('script');
      el.src = CH.dir + '/' + CH.search_index;
      el.async = true;
      el.onerror = function () {{
        searchIndexPending = false;
        // Degrade to what is loaded rather than to nothing, and stay honest
        // about it in the dropdown (renderSearch's footer).
        SEARCH_ROWS = [];
        graph.forEachNode(function (nid, data) {{
          if (!data.isTile) SEARCH_ROWS.push({{ id: nid, label: data.label, community: data.community }});
        }});
        var waiters = searchIndexWaiters;
        searchIndexWaiters = [];
        for (var k = 0; k < waiters.length; k++) waiters[k]();
      }};
      document.head.appendChild(el);
    }}
    // Warm it on focus so the first keystroke is usually instant.
    searchInput.addEventListener('focus', function () {{ ensureSearchIndex(); }});

    function clearSearch() {{
      searchInput.value = '';
      searchResults.textContent = '';
      searchResults.style.display = 'none';
      searchMatches = null;
      renderer.refresh();
    }}

    function searchNotice(text) {{
      searchResults.textContent = '';
      var el = document.createElement('div');
      el.className = 'search-item';
      el.style.color = '#666';
      el.style.fontStyle = 'italic';
      el.textContent = text;
      searchResults.appendChild(el);
      searchResults.style.display = 'block';
    }}

    function renderSearch() {{
      var q = searchInput.value.toLowerCase().trim();
      if (!q) {{
        searchResults.textContent = '';
        searchResults.style.display = 'none';
        searchMatches = null;
        renderer.refresh();
        return;
      }}
      if (!SEARCH_ROWS) {{
        searchNotice('Loading search index...');
        ensureSearchIndex(renderSearch);
        return;
      }}
      searchResults.textContent = '';
      var matches = SEARCH_ROWS.filter(function (n) {{
        return String(n.label).toLowerCase().indexOf(q) !== -1;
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
        el.style.borderLeft = '3px solid ' + commColor(n.community);
        el.style.paddingLeft = '8px';
        el.addEventListener('click', function () {{
          // The hit may live in a community that has never been loaded; pull it
          // first so the camera lands on a real node, not on nothing.
          ensureChunk(n.community, function () {{ goToNode(n.id); }});
          clearSearch();
        }});
        searchResults.appendChild(el);
      }});
    }}

    searchInput.addEventListener('input', renderSearch);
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
      var total = LEGEND.length;
      var hidden = hiddenCommunities.size;
      selectAllCb.checked = hidden === 0;
      selectAllCb.indeterminate = hidden > 0 && hidden < total;
    }}

    LEGEND.forEach(function (c) {{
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
        markBudgetDirty(); // hiding a community changes the level's edge candidates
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
      LEGEND.forEach(function (c) {{
        if (hide) hiddenCommunities.add(c.cid); else hiddenCommunities.delete(c.cid);
      }});
      updateSelectAllState();
      markBudgetDirty();
      renderer.refresh();
    }});

    // -------------------------------------------------------------------
    // T1.10 heat overlay toggle. The checkbox only exists in the DOM when
    // HEAT.enabled (see _heat_toggle in webgl_html.py), so heatToggle is null
    // — and heatOverlayOn stays permanently false — on every graph without
    // heat data. That is the whole no-op guarantee for this block: nothing
    // here can turn heatOverlayOn true unless the checkbox exists, and the
    // checkbox cannot exist unless the payload actually carries heat.
    // -------------------------------------------------------------------
    var heatToggle = document.getElementById('heat-toggle');
    var heatOverlayOn = !!(HEAT.enabled && heatToggle && heatToggle.checked);
    if (heatToggle) {{
      heatToggle.addEventListener('change', function () {{
        heatOverlayOn = heatToggle.checked;
        renderer.refresh();
      }});
    }}

    // -------------------------------------------------------------------
    // T4.2 drift badge toggle. Same no-op guarantee as the heat toggle
    // directly above: the checkbox only exists when DRIFT.enabled (see
    // _drift_toggle in webgl_html.py), so driftOverlayOn is permanently
    // false on any graph without drift data and driftBadge() cannot fire.
    // -------------------------------------------------------------------
    var driftToggle = document.getElementById('drift-toggle');
    var driftOverlayOn = !!(DRIFT.enabled && driftToggle && driftToggle.checked);
    if (driftToggle) {{
      driftToggle.addEventListener('change', function () {{
        driftOverlayOn = driftToggle.checked;
        renderer.refresh();
      }});
    }}
    // Badge a node/tile's label. Returns the label untouched unless the
    // overlay is on AND this record carries a non-zero severity code, so it
    // is safe to call unconditionally from the reducers.
    function driftBadge(label, code) {{
      if (!driftOverlayOn || !code) return label;
      return DRIFT_BADGE + ' ' + label;
    }}

    // -------------------------------------------------------------------
    // Reducers — the single place hide/highlight state actually reaches the
    // canvas. Sigma calls these per node/edge on every render, so toggling
    // `hiddenCommunities`/`searchMatches`/`selectedNode` above and calling
    // renderer.refresh() is all any interaction needs to do.
    // -------------------------------------------------------------------
    var hoveredNode = null;
    var hoveredNeighbors = null; // Set<nodeId> | null
    function inFocus(node) {{
      return node === hoveredNode || (hoveredNeighbors !== null && hoveredNeighbors.has(node));
    }}
    // Final colouring, applied last in the node reducer: `res.color` holds the
    // node's base hue (community colour, possibly heat-tinted or search-dimmed)
    // and is turned into fill + ring here.
    function paintNode(node, data, res) {{
      var base = res.color;
      if (hoveredNode !== null && !inFocus(node)) {{
        base = mixBg(base, DIM_FADE);
        res.label = '';
        res.forceLabel = false;
      }}
      if (data.isTile) {{
        res.borderColor = base;
        res.color = mixBg(base, TILE_FILL_FADE);
      }} else {{
        res.color = base;
        res.borderColor = mixBg(base, NODE_RIM_FADE);
      }}
      // Name the whole lit neighbourhood when it is small enough to read;
      // a hub with hundreds of neighbours falls back to the label grid.
      if (node === hoveredNode ||
          (hoveredNode !== null && hoveredNeighbors.size <= HOVER_LABEL_MAX && inFocus(node))) {{
        res.forceLabel = true;
      }}
      return res;
    }}

    renderer.setSetting('nodeReducer', function (node, data) {{
      var res = Object.assign({{}}, data);
      if (!isVisible(node, data)) {{
        res.hidden = true;
        return res;
      }}
      if (data.isTile) {{
        // The biggest regions always label themselves — a region with no
        // name is a blob. The rest are labelled by Sigma's collision grid as
        // space allows, so hundreds of tiles never pile their names up.
        res.forceLabel = forcedTileLabels.has(node);
        res.zIndex = 1;
        // T1.10: additive tint, applied before the loading-label text below
        // so a "(loading...)" tile can still be hot. No-op unless the toggle
        // is on AND this tile has a numeric heat.
        if (heatOverlayOn) res.color = blendToHot(res.color, data.heat);
        // T1.8 loading UX: the tile IS the progress indicator, in place, where
        // the detail is about to appear. Beats a dead click.
        if (chunkPending.has(data.community)) res.label = data.label + ' (loading...)';
        else if (chunkFailed.has(data.community)) res.label = data.label + ' (load failed)';
        // T4.2: badge last so it survives the loading-label rewrite above —
        // a region with a flagged member stays flagged while its chunk loads.
        res.label = driftBadge(res.label, data.drift);
        if (selectedNode === node) res.forceLabel = true;
        return paintNode(node, data, res);
      }}
      // T1.10: same additive tint for real nodes, applied before search
      // dimming so a dimmed (non-matching) node still reads as dimmed rather
      // than fighting the overlay for its colour.
      if (heatOverlayOn) res.color = blendToHot(res.color, data.heat);
      // T4.2: drift owns the LABEL, heat owns the COLOUR, so the two overlays
      // compose on the same node instead of overwriting each other. Applied
      // before the search branch, which may blank the label outright for a
      // non-matching node — a dimmed node should not shout a badge.
      if (driftOverlayOn && data.drift) {{
        res.label = driftBadge(res.label, data.drift);
        res.forceLabel = true;
        res.zIndex = 1;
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
      return paintNode(node, data, res);
    }});
    renderer.setSetting('edgeReducer', function (edge, data) {{
      var res = Object.assign({{}}, data);
      var extremities = graph.extremities(edge);
      // Same predicate as the nodes, so an edge is never left dangling off a
      // node the current level has hidden.
      if (!isVisible(extremities[0], graph.getNodeAttributes(extremities[0]))
          || !isVisible(extremities[1], graph.getNodeAttributes(extremities[1]))) {{
        res.hidden = true;
        return res;
      }}
      // T1.9 per-level edge budget. Tile edges (level 0) are pre-capped at
      // export time and skip this; a level-1/2 edge beyond the top
      // EDGE_BUDGET by weight stays in the graph (so search/neighbor-list
      // queries against it are unaffected) but does not draw.
      if (!data.isTile) {{
        ensureEdgeBudget();
        if (budgetedEdges && !budgetedEdges.has(edge)) res.hidden = true;
      }}
      // Hover focus: edges touching the hovered node light up in its
      // colour; everything else recedes.
      if (hoveredNode !== null) {{
        if (extremities[0] === hoveredNode || extremities[1] === hoveredNode) {{
          res.hidden = false;
          res.color = mixBg(commColor(graph.getNodeAttribute(hoveredNode, 'community')), 0.15);
          res.size = Math.max(1.2, (data.size || 0.5) * 2);
        }} else {{
          res.color = mixBg(data.color || '#1c2036', 0.7);
        }}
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
        // applyLevel(0) below is a no-op (and skips its own markBudgetDirty)
        // when the camera is already at level 0 with communities expanded —
        // exactly the state this button exists to leave. Without this, a
        // collapsed community's edges linger as budget candidates until
        // something else happens to dirty them.
        markBudgetDirty();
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
      }}
      // T1.8 added synchronous renderer.refresh() calls (chunk requests) that
      // could in principle run before window.SPRAWL exists a few lines below.
      // Guarded here and re-armed after the assignment, so `ready` flips
      // exactly once either way rather than a TypeError blanking the render.
      markReady();
    }});

    function markReady() {{
      if (firstFrame === null || !window.SPRAWL || window.SPRAWL.ready) return;
      window.SPRAWL.firstRenderMs = firstFrame;
      window.SPRAWL.ready = true;
    }}

    // window.SPRAWL is the test/automation surface, first built for T1.6.
    window.SPRAWL = {{
      graph: graph, renderer: renderer, camera: camera, data: DATA,
      esc: esc, showInfo: showInfo, goToNode: goToNode, ready: false, firstRenderMs: null,
      levelForRatio: levelForRatio, zoomIntoCommunity: zoomIntoCommunity,
      isVisible: isVisible,
      // T1.10 heat-overlay surface: what a browser test needs to prove the
      // overlay tints a hot node/tile and, critically, that it does nothing
      // at all when HEAT.enabled is false.
      heat: {{
        enabled: HEAT.enabled,
        get on() {{ return heatOverlayOn; }},
        set on(v) {{ heatOverlayOn = !!v; renderer.refresh(); }},
        blend: blendToHot
      }},
      // T4.2 drift surface — what a browser test needs to prove the badge
      // appears on a flagged node and, critically, that nothing exists at all
      // when DRIFT.enabled is false.
      drift: {{
        enabled: DRIFT.enabled,
        labels: DRIFT_LABELS,
        get on() {{ return driftOverlayOn; }},
        set on(v) {{ driftOverlayOn = !!v; renderer.refresh(); }},
        badge: driftBadge
      }},
      // T1.8 chunk surface — what a browser test needs to prove lazy loading
      // actually happened rather than everything having shipped inline.
      chunks: {{
        config: CH,
        url: chunkUrl,
        ensure: ensureChunk,
        ensureVisible: ensureVisibleChunks,
        ensureSearchIndex: ensureSearchIndex,
        get loaded() {{ return chunkLoaded; }},
        get pending() {{ return chunkPending; }},
        get failed() {{ return chunkFailed; }},
        get available() {{ return chunkAvailable; }},
        get searchRows() {{ return SEARCH_ROWS; }},
        counts: function () {{
          var out = {{ nodes: 0, stubs: 0, edges: graph.size, tiles: 0 }};
          graph.forEachNode(function (nid, data) {{
            if (data.isTile) out.tiles++;
            else if (data.isStub) out.stubs++;
            else out.nodes++;
          }});
          return out;
        }}
      }},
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
      // T1.9 render-budget surface: what a browser test needs to prove dense
      // areas stay bounded (edges) and that labels really do vanish past
      // LABEL_MAX_RATIO rather than just thinning.
      renderBudget: {{
        edgeLimit: EDGE_BUDGET,
        labelMaxRatio: LABEL_MAX_RATIO,
        get labelsOn() {{ return renderer.getSetting('renderLabels'); }},
        // Edges Sigma will actually draw this frame — hidden-by-reducer ones
        // excluded — not just "how many edges are in the graphology graph".
        visibleEdgeCount: function () {{
          var n = 0;
          graph.forEachEdge(function (edge) {{
            var d = renderer.getEdgeDisplayData(edge);
            if (d && !d.hidden) n++;
          }});
          return n;
        }},
        recompute: function () {{ markBudgetDirty(); ensureEdgeBudget(); return budgetedEdges; }}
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
    markReady();  // in case the first frame beat this assignment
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
    chunked: bool | None = None,
    edge_budget: int | None = None,
) -> None:
    """Write a WebGL visualization of ``G`` (plus its lazy chunks, if any).

    The ``.html`` file carries both JS bundles inline, so it renders by
    double-click from Finder with no server, no CDN and no build step. Above the
    semantic-zoom threshold it also writes a sibling ``viz/`` directory holding
    one ``chunk_<cid>.js`` per community plus ``search_index.js``; the HTML pulls
    those in on demand via injected ``<script src>`` tags, which is the one
    sibling-file mechanism that survives ``file://`` (T1.4: ``fetch()`` does
    not). Keep the two together when moving the output.

    Args:
        G: the graph. Nodes carrying ``x``/``y`` (written by
            :mod:`sprawl.layout` through ``to_json``) are drawn where the
            server put them; if they are missing, a layout is computed here.
        communities: ``{community_id: [node_id, ...]}``, as from ``cluster.py``.
        output_path: destination ``.html`` path.
        community_labels: ``{community_id: name}`` for the legend and node info.
        member_counts: when given (aggregated community view), node size follows
            community membership instead of node degree.
        node_limit: **accepted and ignored.** Present only so this is a drop-in
            for :func:`sprawl.exporters.html.to_html`. Removing the cap is the
            entire point of this exporter — see PRD M1.2.
        camera_ratio: initial zoom. Defaults to :data:`DEFAULT_CAMERA_RATIO`;
            an exact 1.0 is rewritten (module docstring explains why).
        verbose: print progress for the layout step on large graphs.
        semantic_zoom: force the level-0 community view on or off. ``None``
            (default) decides from the graph: on above
            :data:`SEMANTIC_ZOOM_MIN_NODES` nodes with at least
            :data:`SEMANTIC_ZOOM_MIN_COMMUNITIES` communities.
        chunked: force per-community chunk files on or off. ``None`` (default)
            follows semantic zoom, which is the only thing that makes chunking
            safe: level 0 is what stands in for a community whose detail has not
            been fetched. Forcing it on without tiles is honoured but degrades to
            loading every chunk immediately.
        edge_budget: maximum edges kept visible at any single zoom level, by
            descending weight. Defaults to :data:`EDGE_BUDGET_DEFAULT` (2000).
            Applies at level 0 as an export-time cap on tile edges (same
            mechanism T1.8 shipped as ``LEVEL0_MAX_TILE_EDGES``) and at levels
            1/2 as a render-time cap the glue script enforces — see the module
            docstring's "Render budget" section.

    No parameter controls the heat overlay (T1.10): it is entirely
    data-driven. ``G`` nodes carrying ``scar_count``/``churn_score`` turn it on
    automatically (toggle defaults to :data:`HEAT_DEFAULT_ON`); a graph with
    neither, which is every graph.json in this repo until M2 ships, gets no
    overlay, no toggle, and no extra bytes on the wire — see the module
    docstring's "Heat overlay" section.
    """
    del node_limit  # documented no-op; see the docstring

    ratio = _safe_camera_ratio(camera_ratio)
    payload = _build_payload(
        G, communities, community_labels, member_counts, ratio, verbose,
        semantic_zoom=semantic_zoom, edge_budget=edge_budget,
    )

    zoom_enabled = bool(payload["meta"]["semantic_zoom"]["enabled"])
    do_chunk = zoom_enabled if chunked is None else bool(chunked)
    inline, chunk_files = _wire_payload(payload, do_chunk)
    _write_chunk_files(output_path, chunk_files)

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
<title>sprawl - {title}</title>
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
{_heat_toggle(payload["meta"])}{_drift_toggle(payload["meta"])}  </div>
  <div id="stats">{stats}</div>
</div>
<script type="application/json" id="graph-data">{_js_safe(inline)}</script>
<script>{_read_bundle(GRAPHOLOGY_BUNDLE)}</script>
<script>{_read_bundle(SIGMA_BUNDLE)}</script>
{GLUE_START_MARKER}
{_glue_script(ratio)}
{GLUE_END_MARKER}
</body>
</html>"""

    Path(output_path).write_text(document, encoding="utf-8")  # nosec
