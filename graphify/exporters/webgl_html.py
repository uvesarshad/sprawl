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
                "file_type": data.get("file_type", ""),
                "degree": deg,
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

    return {
        "meta": {
            "node_count": len(nodes),
            "edge_count": len(edges),
            "community_count": len(communities),
            # Read by the glue script instead of being hardcoded there, so the
            # regression test can assert on parsed data rather than on a regex
            # over minified JS. Guarded on both sides regardless.
            "camera_ratio": camera_ratio,
            "renderer": "sigma-v3",
        },
        "nodes": nodes,
        "edges": edges,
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
  #sidebar-slot { flex: 1; overflow-y: auto; }
  #info-panel { padding: 14px; border-bottom: 1px solid #2a2a4e; }
  #info-panel h3 { font-size: 12px; color: #aaa; margin-bottom: 8px; text-transform: uppercase; letter-spacing: 0.05em; }
  #info-content { font-size: 13px; color: #ccc; line-height: 1.6; word-break: break-word; }
  #info-content .field { margin-bottom: 4px; }
  #info-content .field b { color: #e0e0e0; }
  .empty { color: #555; font-style: italic; }
  #stats { padding: 10px 14px; border-top: 1px solid #2a2a4e; font-size: 11px; color: #555; }
  #loading { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; background: #0f0f1a; color: #666; font-size: 13px; z-index: 10; }
  #loading.hidden { display: none; }
  #error { position: absolute; left: 16px; top: 16px; right: 16px; padding: 10px 12px; background: #3b1220; border: 1px solid #7f1d1d; color: #fca5a5; font-size: 12px; border-radius: 6px; display: none; white-space: pre-wrap; z-index: 20; }
</style>"""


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
        source_file: n.source_file, file_type: n.file_type, degree: n.degree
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
    camera.on('updated', function (state) {{
      if (state.ratio === 1) camera.setState({{ ratio: 1.0000001 }});
    }});

    var infoEl = document.getElementById('info-content');
    function showInfo(nodeId) {{
      var a = graph.getNodeAttributes(nodeId);
      infoEl.textContent = '';
      [['', a.label], ['Type', a.file_type || 'unknown'], ['Community', a.community_name],
       ['Source', a.source_file || '-'], ['Degree', a.degree]].forEach(function (pair) {{
        var row = document.createElement('div');
        row.className = 'field';
        if (pair[0]) {{
          row.textContent = pair[0] + ': ' + pair[1];
        }} else {{
          var b = document.createElement('b');
          b.textContent = String(pair[1]);
          row.appendChild(b);
        }}
        infoEl.appendChild(row);
      }});
    }}
    renderer.on('clickNode', function (ev) {{ showInfo(ev.node); }});
    renderer.on('enterNode', function () {{ document.body.style.cursor = 'pointer'; }});
    renderer.on('leaveNode', function () {{ document.body.style.cursor = 'default'; }});

    var firstFrame = null;
    renderer.on('afterRender', function () {{
      if (firstFrame === null) {{
        firstFrame = ((window.performance && performance.now) ? performance.now() : Date.now()) - t0;
        if (loadingEl) loadingEl.classList.add('hidden');
        window.SPRAWL.firstRenderMs = firstFrame;
        window.SPRAWL.ready = true;
      }}
    }});

    // Extension point for T1.6 (sidebar: search, neighbours, legend, stats) and
    // T1.10 (heat overlay). Everything a later pass needs is reachable from
    // here; the #sidebar-slot div is the DOM half of the same contract.
    window.SPRAWL = {{
      graph: graph, renderer: renderer, camera: camera, data: DATA,
      esc: esc, showInfo: showInfo, ready: false, firstRenderMs: null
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
    """
    del node_limit  # documented no-op; see the docstring

    ratio = _safe_camera_ratio(camera_ratio)
    payload = _build_payload(
        G, communities, community_labels, member_counts, ratio, verbose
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
</div>
<div id="sidebar">
  <div id="sidebar-header">Graph</div>
  <div id="sidebar-slot">
    <!-- T1.6 mounts search / neighbours / community legend here. -->
    <div id="info-panel">
      <h3>Node Info</h3>
      <div id="info-content"><span class="empty">Click a node to inspect it</span></div>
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
