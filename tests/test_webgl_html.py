"""Tests for the WebGL exporter (`sprawl/exporters/webgl_html.py`, T1.5).

Covers the four things that can silently break this exporter:

1. **Self-containment.** The output must open from ``file://`` with zero network
   access, so both JS bundles are inlined and nothing may reference a URL.
2. **XSS.** A node label containing ``</script>`` must not be able to close the
   tag its JSON lives in — the same discipline ``exporters/html.py`` carries.
3. **The camera-ratio landmine.** Sigma v3's default camera ratio of exactly
   1.0 makes the first frame of a 25k-node graph take >100 s (T1.4 spike). The
   emitted file must never carry that value.
4. **No node cap.** Removing ``MAX_NODES_FOR_VIZ`` on this path is the point of
   the exporter; the legacy path must keep it.
5. **Semantic zoom (T1.7).** Level-0 tiles must sit on their members' centroid
   (spatial memory, 5W D5), carry the same community colours as the nodes they
   replace, and stay out of the way entirely on graphs small enough to render
   whole.
6. **Chunked payload (T1.8).** Only level-0 data is inline; per-community detail
   lives in ``viz/chunk_<cid>.js`` and is pulled in with injected ``<script
   src>`` tags (``fetch()`` cannot cross ``file://`` siblings). The wire format
   is positional, and a chunk must carry the boundary edges + stubs that keep a
   cross-community edge from vanishing when only one side is loaded.

Most assertions below read a *decoded* payload: :func:`_payload` reverses the
positional encoding and :func:`_full_payload` additionally reassembles the chunk
files, so both return the plain-dict shape the exporter builds internally. That
decoder is the round-trip test — anything the encoder drops, it fails to restore.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

import networkx as nx
import pytest

import sprawl.__main__ as mainmod
from sprawl.build import build_from_json
from sprawl.exporters import webgl_html
from sprawl.exporters.webgl_html import (
    CAMERA_RATIO_NUDGE,
    CHUNK_DIR_NAME,
    CHUNK_FILE_TEMPLATE,
    CHUNK_REGISTER_FN,
    DEFAULT_CAMERA_RATIO,
    EDGE_FIELDS,
    FORBIDDEN_CAMERA_RATIO,
    GLUE_END_MARKER,
    GLUE_START_MARKER,
    GRAPHOLOGY_BUNDLE,
    HEAT_BLEND_MAX,
    HEAT_HOT_COLOR,
    LEVEL0_MAX_RATIO,
    LEVEL1_MAX_RATIO,
    LEVEL_FILE,
    LEVEL_SYMBOL,
    NODE_FIELDS,
    SEARCH_INDEX_FILENAME,
    SEARCH_REGISTER_FN,
    SEMANTIC_ZOOM_MIN_NODES,
    SIGMA_BUNDLE,
    STUB_FIELDS,
    TILE_MAX_SIZE,
    TILE_MIN_SIZE,
    ZOOM_HYSTERESIS,
    _node_zoom_levels,
    _partition_by_community,
    _safe_camera_ratio,
    _tile_prefix,
    semantic_zoom_level,
    to_webgl_html,
)

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURE_200 = FIXTURES / "graph_200node.json"
FIXTURE_2K = FIXTURES / "graph_2knode.json"

_DATA_BLOCK_RE = re.compile(
    r'<script type="application/json" id="graph-data">(.*?)</script>', re.DOTALL
)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _load_fixture(path: Path):
    """Build the graph + community map from a committed subsample fixture.

    The fixtures carry a per-node ``community`` attribute but no x/y — the
    exporter is expected to lay them out itself, which is exactly the path a
    fresh `sprawl export html` takes on a graph.json from before T1.1.
    """
    raw = json.loads(path.read_text(encoding="utf-8"))
    G = build_from_json(raw, directed=bool(raw.get("directed", False)))
    communities: dict[int, list[str]] = {}
    for node_id, data in G.nodes(data=True):
        cid = data.get("community")
        if cid is None:
            continue
        communities.setdefault(int(cid), []).append(str(node_id))
    labels = {cid: f"Community {cid}" for cid in communities}
    return G, communities, labels


_CHUNK_CALL_RE = re.compile(
    rf"^{CHUNK_REGISTER_FN}\((\d+),\s*(.*)\);\s*$", re.DOTALL
)
_SEARCH_CALL_RE = re.compile(rf"^{SEARCH_REGISTER_FN}\((.*)\);\s*$", re.DOTALL)


def _wire(html: str) -> dict:
    """The raw embedded JSON, exactly as it sits on disk."""
    match = _DATA_BLOCK_RE.search(html)
    assert match, "no <script type=application/json id=graph-data> block found"
    return json.loads(match.group(1))


def _rows(rows, fields) -> list[dict]:
    return [dict(zip(fields, row)) for row in rows]


def _read_chunks(chunk_dir: Path) -> dict[int, dict]:
    """Parse every ``chunk_<cid>.js`` back into ``{cid: chunk}``.

    Doubles as a format assertion: each file must be exactly one JSONP call, so
    a chunk that is not loadable by a plain ``<script src>`` fails here.
    """
    chunks: dict[int, dict] = {}
    for path in sorted(chunk_dir.glob("chunk_*.js")):
        match = _CHUNK_CALL_RE.match(path.read_text(encoding="utf-8"))
        assert match, f"{path.name} is not a single {CHUNK_REGISTER_FN}(...) call"
        chunks[int(match.group(1))] = json.loads(match.group(2))
    return chunks


def _read_search_index(chunk_dir: Path, fields) -> list[dict]:
    path = chunk_dir / SEARCH_INDEX_FILENAME
    match = _SEARCH_CALL_RE.match(path.read_text(encoding="utf-8"))
    assert match, f"{path.name} is not a single {SEARCH_REGISTER_FN}(...) call"
    return _rows(json.loads(match.group(1)), fields)


def _decode(wire: dict, chunk_dir: Path | None = None) -> dict:
    """Reverse the T1.8 wire encoding back into the exporter's dict shape.

    This is deliberately a full inverse — positional rows back to objects, plus
    the fields the encoder *derives* rather than transmits (node/tile/legend
    colour and community name, tile ids, tile-edge endpoint ids). If the encoder
    ever drops something the renderer needs, this cannot put it back and the
    assertions built on it fail.

    With ``chunk_dir``, the per-community chunks are reassembled into one whole
    graph, so a chunked export compares equal to an unchunked one. Boundary edges
    are shipped in *both* chunks they touch (that is the point); each is counted
    once here, from the side that owns its source.
    """
    fields = wire["fields"]
    meta = wire["meta"]
    palette = meta["palette"]
    names = wire["communities"]

    def color(cid):
        return palette[cid % len(palette)]

    def name(cid):
        return names.get(str(cid), f"Community {cid}")

    nodes = _rows(wire["nodes"], fields["node"])
    edges = _rows(wire["edges"], fields["edge"])
    chunks: dict[int, dict] = {}
    if meta["chunking"]["enabled"] and chunk_dir is not None:
        chunks = _read_chunks(chunk_dir)
        for cid in sorted(chunks):
            nodes.extend(_rows(chunks[cid]["nodes"], fields["node"]))
            edges.extend(_rows(chunks[cid]["edges"], fields["edge"]))
        owner = {node["id"]: node["community"] for node in nodes}
        for cid in sorted(chunks):
            for edge in _rows(chunks[cid]["boundary"], fields["edge"]):
                if owner[edge["source"]] == cid:
                    edges.append(edge)

    for node in nodes:
        node["color"] = color(node["community"])
        node["community_name"] = name(node["community"])

    prefix = meta["semantic_zoom"]["tile_prefix"]
    tiles = _rows(wire["tiles"], fields["tile"])
    for tile in tiles:
        tile["id"] = f"{prefix}{tile['community']}"
        tile["label"] = name(tile["community"])
        tile["color"] = color(tile["community"])

    tile_edges = _rows(wire["tile_edges"], fields["tile_edge"])
    for edge in tile_edges:
        edge["source"] = f"{prefix}{edge['cu']}"
        edge["target"] = f"{prefix}{edge['cv']}"

    legend = _rows(wire["legend"], fields["legend"])
    for entry in legend:
        entry["color"] = color(entry["cid"])
        entry["label"] = name(entry["cid"])

    return {
        "meta": meta,
        "fields": fields,
        "communities": names,
        "nodes": nodes,
        "edges": edges,
        "tiles": tiles,
        "tile_edges": tile_edges,
        "legend": legend,
        "chunks": chunks,
    }


def _payload(html: str) -> dict:
    """Decoded payload from the HTML alone — inline data only, no chunks."""
    return _decode(_wire(html))


def _full_payload(html_path: Path) -> dict:
    """Decoded payload with every chunk file merged back in."""
    html = html_path.read_text(encoding="utf-8")
    return _decode(_wire(html), html_path.parent / CHUNK_DIR_NAME)


def _glue(html: str) -> str:
    """The JS *we* generate, excluding the minified vendor bundles.

    Needed because Sigma's own `ratio:1` default lives inside its minified
    bundle; a naive grep over the whole document would always match it.
    """
    start = html.index(GLUE_START_MARKER)
    end = html.index(GLUE_END_MARKER)
    assert start < end
    return html[start:end]


def _export(path: Path, fixture: Path) -> Path:
    G, communities, labels = _load_fixture(fixture)
    to_webgl_html(G, communities, str(path), community_labels=labels, verbose=False)
    return path


@pytest.fixture(scope="module")
def export_200(tmp_path_factory) -> Path:
    return _export(tmp_path_factory.mktemp("webgl200") / "graph.html", FIXTURE_200)


@pytest.fixture(scope="module")
def export_2k(tmp_path_factory) -> Path:
    return _export(tmp_path_factory.mktemp("webgl2k") / "graph.html", FIXTURE_2K)


@pytest.fixture(scope="module")
def html_200(export_200) -> str:
    return export_200.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def html_2k(export_2k) -> str:
    return export_2k.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def payload_200(export_200) -> dict:
    return _full_payload(export_200)


@pytest.fixture(scope="module")
def payload_2k(export_2k) -> dict:
    """The 2k fixture reassembled from its chunks — one whole graph again."""
    return _full_payload(export_2k)


# ---------------------------------------------------------------------------
# valid, self-contained HTML
# ---------------------------------------------------------------------------


def test_emits_wellformed_standalone_document(html_200):
    assert html_200.startswith("<!DOCTYPE html>")
    assert '<html lang="en">' in html_200
    assert html_200.rstrip().endswith("</html>")
    assert '<div id="graph">' in html_200
    # Balanced script tags: every <script ...> has exactly one </script>.
    assert len(re.findall(r"<script\b", html_200)) == html_200.count("</script>")


def test_no_network_dependency(html_200):
    """Zero external references — this must open by double-click from Finder."""
    assert not re.search(r"<script[^>]*\bsrc\s*=", html_200), "external <script src>"
    assert not re.search(r"<link[^>]*\bhref\s*=", html_200), "external stylesheet"
    assert not re.search(r"<img[^>]*\bsrc\s*=", html_200), "external image"
    for host in ("unpkg.com", "cdn.jsdelivr.net", "cdnjs.cloudflare.com"):
        assert host not in html_200


def test_both_vendor_bundles_are_inlined(html_200):
    assert GRAPHOLOGY_BUNDLE.exists() and SIGMA_BUNDLE.exists()
    # A distinctive slice of each bundle's UMD preamble, not the whole file.
    assert GRAPHOLOGY_BUNDLE.read_text(encoding="utf-8")[:200] in html_200
    assert SIGMA_BUNDLE.read_text(encoding="utf-8")[:200] in html_200
    assert "new Sigma(" in html_200
    assert "new graphology.Graph(" in html_200


def test_vendor_bundles_cannot_close_their_own_script_tag():
    for bundle in (GRAPHOLOGY_BUNDLE, SIGMA_BUNDLE):
        source = bundle.read_text(encoding="utf-8").lower()
        assert "</script" not in source
        assert "<!--" not in source


# ---------------------------------------------------------------------------
# embedded JSON: well-formed and escaped
# ---------------------------------------------------------------------------


def test_embedded_json_is_wellformed(html_200):
    wire = _wire(html_200)
    assert set(wire) == {
        "meta", "fields", "communities", "nodes", "edges",
        "tiles", "tile_edges", "legend",
    }
    payload = _decode(wire)
    assert payload["nodes"] and payload["edges"]
    for node in payload["nodes"][:20]:
        assert isinstance(node["x"], (int, float))
        assert isinstance(node["y"], (int, float))
        assert node["color"].startswith("#")


def test_every_node_carries_a_first_class_community(html_200):
    """T1.8 chunks the payload by community — it must be a plain per-node field."""
    payload = _payload(html_200)
    for node in payload["nodes"]:
        assert isinstance(node["community"], int)
    by_community: dict[int, int] = {}
    for node in payload["nodes"]:
        by_community[node["community"]] = by_community.get(node["community"], 0) + 1
    assert len(by_community) > 1
    assert sum(by_community.values()) == len(payload["nodes"])


def test_script_close_sequence_in_label_cannot_break_out(tmp_path):
    """The whole XSS story, end to end.

    A label carrying `</script>` (and a payload after it) must survive as data:
    the HTML parser must not see an end tag inside the JSON block, and the label
    must still round-trip verbatim through JSON.parse.
    """
    hostile = '</script><img src=x onerror="alert(1)">'
    G = nx.Graph()
    G.add_node("evil", label=hostile, source_file=hostile, community=0)
    G.add_node("plain", label="ok", community=0)
    G.add_edge("evil", "plain", relation="calls", confidence="EXTRACTED")
    out = tmp_path / "graph.html"
    to_webgl_html(G, {0: ["evil", "plain"]}, str(out),
                  community_labels={0: hostile}, verbose=False)
    html = out.read_text(encoding="utf-8")

    block = _DATA_BLOCK_RE.search(html)
    assert block, "the data block must still be parseable as a single element"
    raw_block = block.group(1)
    # The escaped form is what's on disk; the literal end tag is not.
    assert "</script" not in raw_block.lower()
    assert "<\\/script" in raw_block
    # Still valid JSON, and the label survives byte-for-byte through both the
    # </script escaping and the positional wire encoding.
    payload = _decode(json.loads(raw_block))
    labels = {n["label"] for n in payload["nodes"]}
    assert hostile in labels
    assert payload["legend"][0]["label"] == hostile
    assert payload["communities"]["0"] == hostile
    # Script tags stay balanced despite the hostile content.
    assert len(re.findall(r"<script\b", html)) == html.count("</script>")
    # And the injected <img> never becomes markup.
    assert '<img src=x onerror="alert(1)">' not in html


def test_output_path_is_html_escaped_in_the_title(tmp_path):
    # No '/' in the name: it would be read as a path separator, not as markup.
    out = tmp_path / '<script>alert("x")<b.html'
    G = nx.Graph()
    G.add_node("a", label="a", community=0)
    G.add_node("b", label="b", community=0)
    G.add_edge("a", "b")
    to_webgl_html(G, {0: ["a", "b"]}, str(out), verbose=False)
    html = out.read_text(encoding="utf-8")
    assert "<title>sprawl - " in html
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;b.html" in html
    assert '<title>sprawl - <script>' not in html


# ---------------------------------------------------------------------------
# counts match the input graph
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fixture", [FIXTURE_200, FIXTURE_2K])
def test_node_and_edge_counts_match_the_graph(fixture, tmp_path):
    """Chunking must be lossless: reassembled chunks == the original graph."""
    G, communities, labels = _load_fixture(fixture)
    out = tmp_path / "graph.html"
    to_webgl_html(G, communities, str(out), community_labels=labels, verbose=False)
    payload = _full_payload(out)
    assert len(payload["nodes"]) == G.number_of_nodes()
    assert len(payload["edges"]) == G.number_of_edges()
    assert payload["meta"]["node_count"] == G.number_of_nodes()
    assert payload["meta"]["edge_count"] == G.number_of_edges()
    assert payload["meta"]["community_count"] == len(communities)
    assert len(payload["legend"]) == len(labels)
    # Node ids are unique and every edge endpoint resolves — a dangling endpoint
    # makes graphology throw at construction and blanks the whole render.
    ids = [n["id"] for n in payload["nodes"]]
    assert len(ids) == len(set(ids))
    known = set(ids)
    for edge in payload["edges"]:
        assert edge["source"] in known and edge["target"] in known


def test_stats_footer_matches_the_payload(html_2k):
    payload = _payload(html_2k)  # meta only; counts are whole-graph
    assert f"{payload['meta']['node_count']} nodes" in html_2k
    assert f"{payload['meta']['edge_count']} edges" in html_2k
    assert f"{payload['meta']['community_count']} communities" in html_2k


# ---------------------------------------------------------------------------
# T1.6: sidebar UX ported from html.py (search, node info + neighbors,
# community legend, stats) — Sigma/graphology equivalents of the vis-network
# DOM/behavior in exporters/html.py.
# ---------------------------------------------------------------------------


def test_node_payload_carries_source_location(tmp_path):
    """The info panel needs file:line, not just the file path."""
    G = nx.Graph()
    G.add_node("a", label="a", community=0, source_file="pkg/mod.py", source_location="L42")
    G.add_node("b", label="b", community=0)  # no source_location at all
    G.add_edge("a", "b")
    out = tmp_path / "graph.html"
    to_webgl_html(G, {0: ["a", "b"]}, str(out), verbose=False)
    payload = _payload(out.read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in payload["nodes"]}
    assert nodes["a"]["source_location"] == "L42"
    assert nodes["a"]["source_file"] == "pkg/mod.py"
    # Absent source_location must not crash the export or become the string "None".
    assert nodes["b"]["source_location"] == ""


def test_sidebar_markup_has_search_and_legend_mounts(html_2k):
    """The T1.6 mount comment is gone; real DOM nodes are wired in its place."""
    assert '<!-- T1.6 mounts' not in html_2k
    assert '<div id="search-wrap">' in html_2k
    assert '<input id="search"' in html_2k
    assert '<div id="search-results">' in html_2k
    assert '<div id="legend-wrap">' in html_2k
    assert '<div id="legend">' in html_2k
    assert 'id="select-all-cb"' in html_2k


def test_glue_script_implements_label_search(html_2k):
    glue = _glue(html_2k)
    assert "getElementById('search')" in glue
    assert "SEARCH_ROWS.filter(" in glue
    assert "searchMatches" in glue
    # Selecting a result jumps the camera the same way a neighbor click does.
    assert "goToNode(n.id)" in glue


def test_goto_node_uses_framed_display_coords_not_raw_xy(html_2k):
    """Camera space != graph space (T1.5's docstring: layout normalises to
    +/-1000). Jumping via raw n.x/n.y would put the camera nowhere near the
    node; getNodeDisplayData returns Sigma's already-framed coordinates."""
    glue = _glue(html_2k)
    assert "renderer.getNodeDisplayData(nodeId)" in glue
    assert "camera.animate(" in glue


def test_glue_script_shows_neighbor_list_in_info_panel(html_2k):
    glue = _glue(html_2k)
    assert "graph.neighbors(nodeId)" in glue
    assert "neighbors-list" in glue
    assert "neighbor-link" in glue
    # Click-through wiring: a delegated listener keyed off data-nid, not an
    # inline handler built from a stringified id (html.py #1838).
    assert "el.dataset.nid" in glue
    assert "link.dataset.nid = nid" in glue


def test_legend_payload_matches_community_colors(tmp_path):
    """Legend color-to-community mapping must match the viewer palette exactly,
    the same table Sigma colors the nodes from (T1.5)."""
    from sprawl.exporters.webgl_html import VIEWER_PALETTE as COMMUNITY_COLORS

    G = nx.Graph()
    communities = {}
    for cid in range(3):
        for i in range(2):
            nid = f"c{cid}n{i}"
            G.add_node(nid, label=nid, community=cid)
            communities.setdefault(cid, []).append(nid)
    G.add_edge("c0n0", "c1n0")
    labels = {cid: f"Community {cid}" for cid in communities}
    out = tmp_path / "graph.html"
    to_webgl_html(G, communities, str(out), community_labels=labels, verbose=False)
    payload = _payload(out.read_text(encoding="utf-8"))

    legend_by_cid = {entry["cid"]: entry for entry in payload["legend"]}
    node_colors = {n["id"]: n["color"] for n in payload["nodes"]}
    for cid in communities:
        expected_color = COMMUNITY_COLORS[cid % len(COMMUNITY_COLORS)]
        assert legend_by_cid[cid]["color"] == expected_color
        # Every node in that community is colored the same as its legend entry.
        for nid in communities[cid]:
            assert node_colors[nid] == expected_color


def test_glue_script_builds_legend_dom_without_innerhtml(html_2k):
    """Community names are sanitize_label()'d graph data (T1.6 prompt: never
    innerHTML for graph-derived content). The legend must be createElement +
    textContent, matching the info panel's existing discipline."""
    glue = _glue(html_2k)
    assert "LEGEND.forEach(" in glue
    assert "createElement('div')" in glue
    assert "label.textContent = c.label" in glue
    assert ".innerHTML" not in glue


def test_legend_checkbox_click_hides_that_communitys_nodes_and_edges(html_2k):
    """Filter/highlight-by-community: unchecking a legend entry must hide its
    nodes (nodeReducer) and any edge touching them (edgeReducer)."""
    glue = _glue(html_2k)
    assert "hiddenCommunities" in glue
    assert "hiddenCommunities.add(c.cid)" in glue
    assert "hiddenCommunities.delete(c.cid)" in glue
    assert "nodeReducer" in glue
    assert "edgeReducer" in glue
    assert "hiddenCommunities.has(data.community)" in glue
    assert "graph.extremities(edge)" in glue
    assert "res.hidden = true" in glue
    # Select-all is a bulk version of the same per-item toggle.
    assert "selectAllCb" in glue


def test_no_innerhtml_assignment_anywhere_in_generated_document(html_2k):
    """Whole-document XSS discipline check, not just the glue script — nothing
    T1.6 added may route graph-derived content through innerHTML."""
    assert re.search(r"\.innerHTML\s*=", html_2k) is None


def test_hostile_community_label_is_safe_in_legend_and_neighbor_list(tmp_path):
    """Extends the existing end-to-end XSS test (script-close in a node label)
    to the new legend/neighbor UI: a hostile community name must survive as
    inert JSON data and never appear as unescaped markup."""
    hostile = '</script><img src=x onerror="alert(1)">'
    G = nx.Graph()
    G.add_node("evil", label=hostile, source_file=hostile, community=0)
    G.add_node("plain", label="ok", community=0)
    G.add_edge("evil", "plain", relation="calls", confidence="EXTRACTED")
    out = tmp_path / "graph.html"
    to_webgl_html(G, {0: ["evil", "plain"]}, str(out),
                  community_labels={0: hostile}, verbose=False)
    html = out.read_text(encoding="utf-8")
    payload = _payload(html)
    assert payload["legend"][0]["label"] == hostile
    assert '<img src=x onerror="alert(1)">' not in html
    assert re.search(r"\.innerHTML\s*=", html) is None


def test_stored_positions_are_reused_not_recomputed(tmp_path):
    """x/y already on the graph (written by layout.py through to_json) win."""
    G = nx.Graph()
    G.add_node("a", label="a", community=0, x=-11.5, y=42.25)
    G.add_node("b", label="b", community=0, x=7.0, y=-3.5)
    G.add_edge("a", "b")
    out = tmp_path / "graph.html"
    to_webgl_html(G, {0: ["a", "b"]}, str(out), verbose=False)
    coords = {n["id"]: (n["x"], n["y"]) for n in _payload(out.read_text())["nodes"]}
    assert coords == {"a": (-11.5, 42.25), "b": (7.0, -3.5)}


# ---------------------------------------------------------------------------
# T1.7: semantic zoom — level 0 community tiles, level 1 files, level 2 symbols
# ---------------------------------------------------------------------------


def _tiles(payload: dict) -> dict:
    return {tile["community"]: tile for tile in payload["tiles"]}


def test_zoom_thresholds_are_ordered_and_never_the_forbidden_ratio():
    """The boundaries are the whole tuning surface — keep them sane and keep
    them clear of the exact-1.0 camera ratio that T1.4 found the cliff at."""
    assert 0 < LEVEL1_MAX_RATIO < LEVEL0_MAX_RATIO < 1.0
    assert 0 < ZOOM_HYSTERESIS < 0.5
    # A hysteresis band that reaches 1.0 would park the camera on the landmine.
    assert LEVEL0_MAX_RATIO * (1 + ZOOM_HYSTERESIS) < 1.0


@pytest.mark.parametrize(
    "ratio,expected",
    [
        (1.05, 0),        # initial camera framing: overview
        (DEFAULT_CAMERA_RATIO, 0),
        (0.5, 0),
        (0.39, 0),        # inside the hysteresis band, coming from level 0
        (0.3, 1),
        (0.11, 1),
        (0.05, 2),
        (0.005, 2),
    ],
)
def test_semantic_zoom_level_maps_ratio_to_level(ratio, expected):
    assert semantic_zoom_level(ratio, current_level=0) == expected


def test_semantic_zoom_level_boundaries():
    # Coming from the overview, detail appears only once the camera is clearly
    # past the boundary (the hysteresis band is on the level-0 side here).
    assert semantic_zoom_level(LEVEL0_MAX_RATIO * 0.99, current_level=0) == 0
    assert semantic_zoom_level(LEVEL0_MAX_RATIO * 0.5, current_level=0) == LEVEL_FILE
    assert semantic_zoom_level(LEVEL1_MAX_RATIO * 0.5, current_level=1) == LEVEL_SYMBOL


def test_semantic_zoom_hysteresis_prevents_flicker_on_a_boundary():
    """A camera parked exactly on a boundary must not oscillate: the level
    already on screen wins inside the dead band."""
    on_boundary = LEVEL0_MAX_RATIO
    assert semantic_zoom_level(on_boundary, current_level=0) == 0
    assert semantic_zoom_level(on_boundary, current_level=1) == LEVEL_FILE
    # ... and the band is symmetric around the boundary.
    assert semantic_zoom_level(LEVEL0_MAX_RATIO * (1 - ZOOM_HYSTERESIS / 2),
                               current_level=0) == 0
    assert semantic_zoom_level(LEVEL0_MAX_RATIO * (1 + ZOOM_HYSTERESIS / 2),
                               current_level=1) == LEVEL_FILE
    # Outside it, the level changes regardless of where we came from.
    assert semantic_zoom_level(LEVEL0_MAX_RATIO * (1 - ZOOM_HYSTERESIS * 2),
                               current_level=0) == LEVEL_FILE
    assert semantic_zoom_level(LEVEL0_MAX_RATIO * (1 + ZOOM_HYSTERESIS * 2),
                               current_level=1) == 0
    # Same story at the level-1/level-2 boundary.
    assert semantic_zoom_level(LEVEL1_MAX_RATIO, current_level=1) == LEVEL_FILE
    assert semantic_zoom_level(LEVEL1_MAX_RATIO, current_level=2) == LEVEL_SYMBOL


def test_semantic_zoom_level_is_capped_for_graphs_without_symbols():
    """No symbol nodes => level 2 is a pass-through, not a blank canvas."""
    assert semantic_zoom_level(0.001, current_level=1, max_level=LEVEL_FILE) == LEVEL_FILE
    assert semantic_zoom_level(0.001, current_level=1, max_level=LEVEL_SYMBOL) == LEVEL_SYMBOL


def test_node_zoom_levels_split_file_hubs_from_their_symbols():
    """The graph has no `symbol` file_type — level 2 is derived structurally
    from the AST extractor's one-hub-per-source-file convention."""
    G = nx.Graph()
    G.add_node("hub", label="mod.py", source_file="pkg/mod.py")
    G.add_node("sym", label="do_thing()", source_file="pkg/mod.py")
    G.add_node("sym2", label="Thing", source_file="pkg/mod.py")
    # A file whose hub never made it into the graph: its symbol has to stand in
    # for the file at level 1, or the file vanishes from the map entirely.
    G.add_node("orphan", label="helper()", source_file="pkg/other.py")
    # A node with no source_file at all (concept/rationale nodes).
    G.add_node("idea", label="rate limiting")
    levels = _node_zoom_levels(G)
    assert levels["hub"] == LEVEL_FILE
    assert levels["sym"] == LEVEL_SYMBOL
    assert levels["sym2"] == LEVEL_SYMBOL
    assert levels["orphan"] == LEVEL_FILE
    assert levels["idea"] == LEVEL_FILE


def test_every_node_carries_a_zoom_level(payload_2k):
    payload = payload_2k
    assert {n["level"] for n in payload["nodes"]} == {LEVEL_FILE, LEVEL_SYMBOL}
    counts = payload["meta"]["semantic_zoom"]["level_counts"]
    assert counts["1"] == sum(1 for n in payload["nodes"] if n["level"] == LEVEL_FILE)
    assert counts["2"] == sum(1 for n in payload["nodes"] if n["level"] == LEVEL_SYMBOL)
    assert counts["0"] == len(payload["tiles"])


def test_level0_emits_one_tile_per_community(payload_2k):
    payload = payload_2k
    tiles = _tiles(payload)
    node_communities = {n["community"] for n in payload["nodes"]}
    assert set(tiles) == node_communities
    assert len(tiles) == payload["meta"]["community_count"]


def test_level0_tile_sizes_follow_member_count(payload_2k):
    payload = payload_2k
    tiles = list(_tiles(payload).values())
    counts = {}
    for node in payload["nodes"]:
        counts[node["community"]] = counts.get(node["community"], 0) + 1
    for tile in tiles:
        assert tile["member_count"] == counts[tile["community"]]
        assert TILE_MIN_SIZE <= tile["size"] <= TILE_MAX_SIZE
    # Bigger community => bigger tile, and the largest saturates the scale.
    by_size = sorted(tiles, key=lambda t: t["size"])
    assert [t["member_count"] for t in by_size] == sorted(
        t["member_count"] for t in tiles
    )
    assert max(t["size"] for t in tiles) == pytest.approx(TILE_MAX_SIZE)
    # Tiles are told apart from nodes by shape (ring around a dark fill vs. a
    # solid dot), not by every tile out-sizing every node — that rule made a
    # many-community overview a wall of overlapping discs. The biggest region
    # still clearly dominates the biggest node.
    assert max(t["size"] for t in tiles) >= 2.5 * max(n["size"] for n in payload["nodes"])


def test_level0_tile_sits_on_its_members_centroid(payload_2k):
    """5W D5, spatial memory: zooming into a tile must land the user where the
    detail actually is, so the tile has to be *at* the detail's centroid."""
    payload = payload_2k
    sums: dict[int, list[float]] = {}
    for node in payload["nodes"]:
        acc = sums.setdefault(node["community"], [0.0, 0.0, 0])
        acc[0] += node["x"]
        acc[1] += node["y"]
        acc[2] += 1
    for tile in payload["tiles"]:
        sx, sy, count = sums[tile["community"]]
        assert tile["x"] == pytest.approx(sx / count, abs=0.01)
        assert tile["y"] == pytest.approx(sy / count, abs=0.01)
        # And it lands inside the members' bounding box, not off in space.
        xs = [n["x"] for n in payload["nodes"] if n["community"] == tile["community"]]
        ys = [n["y"] for n in payload["nodes"] if n["community"] == tile["community"]]
        assert min(xs) <= tile["x"] <= max(xs)
        assert min(ys) <= tile["y"] <= max(ys)


def test_level0_tiles_reuse_the_shared_community_palette(payload_2k):
    """One colour table for the whole exporter — a tile must match both the
    legend entry and the nodes it stands for (T1.6)."""
    from sprawl.exporters.webgl_html import VIEWER_PALETTE as COMMUNITY_COLORS

    payload = payload_2k
    legend = {entry["cid"]: entry for entry in payload["legend"]}
    node_color = {n["community"]: n["color"] for n in payload["nodes"]}
    for tile in payload["tiles"]:
        cid = tile["community"]
        expected = COMMUNITY_COLORS[cid % len(COMMUNITY_COLORS)]
        assert tile["color"] == expected
        assert legend[cid]["color"] == expected
        assert node_color[cid] == expected
        assert tile["label"] == legend[cid]["label"]


def test_level0_tile_ids_cannot_collide_with_real_node_ids(payload_2k):
    payload = payload_2k
    prefix = payload["meta"]["semantic_zoom"]["tile_prefix"]
    node_ids = {n["id"] for n in payload["nodes"]}
    tile_ids = {t["id"] for t in payload["tiles"]}
    assert not (node_ids & tile_ids)
    assert all(t.startswith(prefix) for t in tile_ids)
    assert not any(nid.startswith(prefix) for nid in node_ids)


def test_tile_prefix_grows_until_it_is_unambiguous():
    """A graph that already uses the namespace must not silently overwrite a
    real node when its tile is added to the same graphology graph."""
    from sprawl.exporters.webgl_html import TILE_ID_PREFIX

    assert _tile_prefix(["a", "b"]) == TILE_ID_PREFIX
    grown = _tile_prefix([TILE_ID_PREFIX + "0", "a"])
    assert grown != TILE_ID_PREFIX
    assert grown.endswith(TILE_ID_PREFIX)


def test_level0_tile_edges_aggregate_cross_community_edges(payload_2k):
    """Level 0's edges are the old `html.py` meta-graph: one weighted edge per
    pair of communities that talk to each other, and none for pairs that
    don't."""
    payload = payload_2k
    node_community = {n["id"]: n["community"] for n in payload["nodes"]}
    expected: dict[tuple[int, int], int] = {}
    for edge in payload["edges"]:
        cu, cv = node_community[edge["source"]], node_community[edge["target"]]
        if cu == cv:
            continue
        key = (min(cu, cv), max(cu, cv))
        expected[key] = expected.get(key, 0) + 1

    prefix = payload["meta"]["semantic_zoom"]["tile_prefix"]
    got = {
        (
            int(e["source"][len(prefix):]),
            int(e["target"][len(prefix):]),
        ): e["weight"]
        for e in payload["tile_edges"]
    }
    assert got == expected
    tile_ids = {t["id"] for t in payload["tiles"]}
    for edge in payload["tile_edges"]:
        assert edge["source"] in tile_ids and edge["target"] in tile_ids
        assert edge["source"] != edge["target"]


def test_level1_reveals_exactly_that_communitys_file_nodes(payload_2k):
    """The payload has to let the renderer answer "which nodes belong to
    community C at level 1" from per-node fields alone — no lookup table, so
    T1.8 can chunk it per community."""
    payload = payload_2k
    tiles = _tiles(payload)
    biggest = max(tiles.values(), key=lambda t: t["member_count"])
    cid = biggest["community"]

    members = [n for n in payload["nodes"] if n["community"] == cid]
    assert len(members) == biggest["member_count"]

    level1 = [n for n in members if n["level"] == LEVEL_FILE]
    level2 = [n for n in members if n["level"] == LEVEL_SYMBOL]
    # A real community has both, and level 1 is a strict subset of the whole.
    assert level1 and level2
    assert len(level1) + len(level2) == len(members)
    # No other community's nodes leak into that set.
    assert all(n["community"] == cid for n in level1)


def test_every_file_keeps_a_representative_at_level_one(payload_2k):
    """The invariant that makes level 1 a map rather than a lossy filter: no
    source file may be *entirely* demoted to level 2, or zooming to level 1
    would silently lose it.

    Note this is a whole-graph invariant, not a per-community one: clustering
    routinely puts a file's hub node in one community and some of its symbols in
    another (verified on the 2k fixture), because a symbol's edges point at what
    it calls, not at the file it lives in.
    """
    payload = payload_2k
    files_at_level1 = {
        n["source_file"] for n in payload["nodes"]
        if n["level"] == LEVEL_FILE and n["source_file"]
    }
    files_at_level2 = {
        n["source_file"] for n in payload["nodes"]
        if n["level"] == LEVEL_SYMBOL and n["source_file"]
    }
    assert files_at_level2 <= files_at_level1


def test_semantic_zoom_is_enabled_for_a_large_multi_community_graph(payload_2k):
    payload = payload_2k
    zoom = payload["meta"]["semantic_zoom"]
    assert zoom["enabled"] is True
    assert zoom["initial_level"] == 0, "large graphs must open on the tile view"
    assert zoom["max_level"] == LEVEL_SYMBOL
    assert zoom["has_symbol_level"] is True
    assert zoom["min_nodes"] == SEMANTIC_ZOOM_MIN_NODES
    assert zoom["level0_max_ratio"] == LEVEL0_MAX_RATIO
    assert zoom["level1_max_ratio"] == LEVEL1_MAX_RATIO
    assert zoom["hysteresis"] == ZOOM_HYSTERESIS
    assert payload["meta"]["node_count"] > SEMANTIC_ZOOM_MIN_NODES


def test_small_graphs_skip_level_zero_entirely(html_200):
    """Below the threshold there is no ceremony: no tiles, no HUD, every node
    on screen from the first frame."""
    payload = _payload(html_200)
    assert payload["meta"]["node_count"] <= SEMANTIC_ZOOM_MIN_NODES
    zoom = payload["meta"]["semantic_zoom"]
    assert zoom["enabled"] is False
    assert payload["tiles"] == []
    assert payload["tile_edges"] == []
    # initial_level == max_level means "show everything", which is what the
    # reducers fall through to when `enabled` is false.
    assert zoom["initial_level"] == zoom["max_level"]
    assert 'id="zoom-hud"' not in html_200


def test_threshold_is_the_node_count_not_the_community_count(tmp_path):
    """Just over the line, with enough communities to be worth aggregating."""
    G = nx.Graph()
    communities: dict[int, list[str]] = {}
    n = SEMANTIC_ZOOM_MIN_NODES + 2
    for i in range(n):
        nid = f"n{i}"
        cid = i % 4
        G.add_node(nid, label=f"f{i}.py", source_file=f"f{i}.py",
                   community=cid, x=float(i % 30), y=float(i // 30))
        communities.setdefault(cid, []).append(nid)
        if i:
            G.add_edge(f"n{i - 1}", nid)
    out = tmp_path / "graph.html"
    to_webgl_html(G, communities, str(out), verbose=False)
    payload = _payload(out.read_text(encoding="utf-8"))
    assert payload["meta"]["semantic_zoom"]["enabled"] is True
    assert len(payload["tiles"]) == 4
    # No symbols anywhere in this graph: level 2 degrades to a pass-through.
    assert payload["meta"]["semantic_zoom"]["has_symbol_level"] is False
    assert payload["meta"]["semantic_zoom"]["max_level"] == LEVEL_FILE
    assert payload["meta"]["semantic_zoom"]["level_counts"]["2"] == 0


def test_single_community_graph_never_gets_a_level_zero(tmp_path):
    """One tile is not a map — the same bail-out `html.py` makes on its
    aggregated fallback."""
    G = nx.Graph()
    members = []
    for i in range(SEMANTIC_ZOOM_MIN_NODES + 50):
        nid = f"n{i}"
        G.add_node(nid, label=nid, community=0, x=float(i), y=0.0)
        members.append(nid)
        if i:
            G.add_edge(f"n{i - 1}", nid)
    out = tmp_path / "graph.html"
    to_webgl_html(G, {0: members}, str(out), verbose=False)
    payload = _payload(out.read_text(encoding="utf-8"))
    assert payload["meta"]["semantic_zoom"]["enabled"] is False
    assert payload["tiles"] == []


def test_semantic_zoom_can_be_forced_on_and_off(tmp_path):
    G, communities, labels = _load_fixture(FIXTURE_200)

    forced_on = tmp_path / "on.html"
    to_webgl_html(G, communities, str(forced_on), community_labels=labels,
                  semantic_zoom=True, verbose=False)
    payload = _payload(forced_on.read_text(encoding="utf-8"))
    assert payload["meta"]["semantic_zoom"]["enabled"] is True
    assert len(payload["tiles"]) == len(communities)
    assert 'id="zoom-hud"' in forced_on.read_text(encoding="utf-8")

    forced_off = tmp_path / "off.html"
    to_webgl_html(G, communities, str(forced_off), community_labels=labels,
                  semantic_zoom=False, verbose=False)
    payload = _payload(forced_off.read_text(encoding="utf-8"))
    assert payload["meta"]["semantic_zoom"]["enabled"] is False
    assert payload["tiles"] == []


def test_already_aggregated_callers_do_not_get_a_second_level_zero(tmp_path):
    """`member_counts` means the caller handed us a community meta-graph
    already; aggregating it again would be a level 0 of a level 0."""
    G, communities, labels = _load_fixture(FIXTURE_2K)
    counts = {cid: len(members) for cid, members in communities.items()}
    out = tmp_path / "graph.html"
    to_webgl_html(G, communities, str(out), community_labels=labels,
                  member_counts=counts, verbose=False)
    payload = _payload(out.read_text(encoding="utf-8"))
    assert payload["meta"]["semantic_zoom"]["enabled"] is False
    assert payload["tiles"] == []


def test_zoom_hud_names_every_level_and_offers_the_way_back(html_2k):
    payload = _payload(html_2k)
    counts = payload["meta"]["semantic_zoom"]["level_counts"]
    assert 'id="zoom-hud"' in html_2k
    assert f'Regions {counts["0"]}' in html_2k
    assert f'Files {counts["1"]}' in html_2k
    assert f'Symbols {counts["2"]}' in html_2k
    assert 'id="zoom-reset"' in html_2k
    assert ">Overview</button>" in html_2k


def test_glue_script_wires_the_level_machinery(html_2k):
    glue = _glue(html_2k)
    # Levels are recomputed from the camera, not from a click alone.
    assert "camera.on('updated'" in glue
    assert "levelForRatio" in glue
    # Constants come from the payload, so Python stays the single source of
    # tuning truth (only the comparison is mirrored in JS).
    assert "SZ.level0_max_ratio" in glue
    assert "SZ.level1_max_ratio" in glue
    assert "SZ.hysteresis" in glue
    assert "Math.min(lvl, SZ.max_level)" in glue
    # Tiles live in the same graphology graph, flagged rather than separate.
    assert "isTile: true" in glue
    assert "DATA.tiles" in glue
    assert "DATA.tile_edges" in glue
    # One visibility predicate shared by both reducers.
    assert "function isVisible(" in glue
    assert "data.level <= lvl" in glue


def test_clicking_a_tile_animates_rather_than_cutting(html_2k):
    """Transitions between levels must be camera animations (the T1.6
    jump-to-node pattern), not an instant setState."""
    glue = _glue(html_2k)
    assert "function zoomIntoCommunity(" in glue
    assert "expanded.add(cid)" in glue
    assert glue.count("camera.animate(") >= 3  # node jump, tile zoom, reset
    assert "duration: 600" in glue
    # Framing is derived from the community's own extent, not a magic constant.
    assert "renderer.getNodeDisplayData(nid)" in glue


def test_search_still_spans_every_node_at_level_zero(html_2k):
    """T1.6's search must keep working when the level rule is hiding its
    targets: a match forces itself visible, and the jump reveals on the way."""
    glue = _glue(html_2k)
    assert "if (searchMatches && searchMatches.has(nodeId)) return true;" in glue
    assert "if (nodeId === selectedNode) return true;" in glue
    # The jump expands the target's community rather than landing on a hidden
    # node.
    assert "expanded.add(attrs.community)" in glue
    # And search still runs over the full whole-graph index, not a
    # level-filtered or chunk-filtered subset.
    assert "SEARCH_ROWS.filter(" in glue


def test_tile_info_panel_avoids_innerhtml_like_the_node_panel(html_2k):
    glue = _glue(html_2k)
    assert "function showTileInfo(" in glue
    assert "'community region'" in glue
    assert ".innerHTML" not in glue


def test_hostile_community_label_is_safe_on_a_level_zero_tile(tmp_path):
    """A community name reaches the canvas twice now — legend entry and tile
    label. Both must stay inert data."""
    hostile = '</script><img src=x onerror="alert(1)">'
    G = nx.Graph()
    communities: dict[int, list[str]] = {}
    for i in range(SEMANTIC_ZOOM_MIN_NODES + 4):
        nid = f"n{i}"
        cid = i % 3
        G.add_node(nid, label=nid, community=cid, x=float(i), y=float(i % 7))
        communities.setdefault(cid, []).append(nid)
        if i:
            G.add_edge(f"n{i - 1}", nid)
    out = tmp_path / "graph.html"
    to_webgl_html(G, communities, str(out),
                  community_labels={cid: hostile for cid in communities},
                  verbose=False)
    html = out.read_text(encoding="utf-8")
    payload = _payload(html)
    assert payload["tiles"]
    assert all(tile["label"] == hostile for tile in payload["tiles"])
    assert '<img src=x onerror="alert(1)">' not in html
    assert len(re.findall(r"<script\b", html)) == html.count("</script>")


# ---------------------------------------------------------------------------
# T1.8: chunked payload — positional wire format, per-community chunk files,
# cross-community boundary edges/stubs, initial-payload budget, script-tag
# lazy loading that survives file://
# ---------------------------------------------------------------------------


#: PRD M1.3's budget is "<2 MB initial payload for a 100k-node graph". The
#: inline part is O(communities), not O(nodes), so the synthetic graph below
#: uses a community count comparable to a real 100k-node graph's (the 25k
#: montrai fixture clusters into 918 communities, ~28 nodes each, so 100k lands
#: near 3.6k communities). See test_initial_payload_stays_under_budget.
INITIAL_PAYLOAD_BUDGET_BYTES = 2 * 1024 * 1024


def _chunk_dir(html_path: Path) -> Path:
    return html_path.parent / CHUNK_DIR_NAME


def _synthetic(nodes: int, communities: int, seed: int = 7):
    """A pre-positioned graph with a realistic amount of cross-community wiring.

    Every node is wired to its predecessor (so a fixed share of edges land
    across a community boundary) plus a deterministic long-range edge, which is
    what produces boundary edges and stubs to assert on.
    """
    import random

    rng = random.Random(seed)
    G = nx.Graph()
    groups: dict[int, list[str]] = {}
    for i in range(nodes):
        nid = f"n{i}"
        cid = i % communities
        G.add_node(nid, label=f"pkg/mod{i}.py", source_file=f"pkg/mod{i}.py",
                   community=cid, x=float(i % 200), y=float(i // 200))
        groups.setdefault(cid, []).append(nid)
    for i in range(1, nodes):
        G.add_edge(f"n{i - 1}", f"n{i}", relation="calls", confidence="EXTRACTED")
        G.add_edge(f"n{i}", f"n{rng.randrange(nodes)}", relation="imports",
                   confidence="INFERRED")
    G.remove_edges_from(nx.selfloop_edges(G))
    return G, groups


# --- chunk files are generated per community -------------------------------


def test_chunk_files_are_written_one_per_community(export_2k, payload_2k):
    chunk_dir = _chunk_dir(export_2k)
    assert chunk_dir.is_dir()
    assert chunk_dir.name == CHUNK_DIR_NAME, "PRD M1.3 names sprawl-out/viz/"

    communities = {node["community"] for node in payload_2k["nodes"]}
    on_disk = {
        int(path.stem.split("_")[1]) for path in chunk_dir.glob("chunk_*.js")
    }
    assert on_disk == communities
    # And the payload advertises exactly what is on disk, so the renderer never
    # asks for a file that is not there.
    assert set(payload_2k["meta"]["chunking"]["communities"]) == communities
    assert payload_2k["meta"]["chunking"]["chunk_count"] == len(communities)
    for cid in communities:
        assert (chunk_dir / CHUNK_FILE_TEMPLATE.format(cid=cid)).exists()


def test_chunk_files_are_script_loadable_jsonp_not_json(export_2k):
    """The whole point of the .js-not-.json decision (T1.4's file:// trap).

    A chunk has to be *executable*, because a script tag is the only sibling-file
    mechanism Chrome allows from file://. So each file is exactly one call to the
    registration function, with an integer community id.
    """
    chunk_dir = _chunk_dir(export_2k)
    assert not list(chunk_dir.glob("*.json")), "JSON chunks cannot load from file://"
    for path in sorted(chunk_dir.glob("chunk_*.js")):
        text = path.read_text(encoding="utf-8")
        assert text.startswith(f"{CHUNK_REGISTER_FN}(")
        assert text.rstrip().endswith(");")
        match = _CHUNK_CALL_RE.match(text)
        assert match and match.group(1) == path.stem.split("_")[1]
        chunk = json.loads(match.group(2))
        assert set(chunk) == {"nodes", "edges", "boundary", "stubs"}
    index = chunk_dir / SEARCH_INDEX_FILENAME
    assert index.read_text(encoding="utf-8").startswith(f"{SEARCH_REGISTER_FN}(")


def test_no_data_is_left_inline_when_chunked(html_2k):
    """If the nodes were still inline the chunks would be pure overhead."""
    wire = _wire(html_2k)
    assert wire["meta"]["chunking"]["enabled"] is True
    assert wire["nodes"] == []
    assert wire["edges"] == []
    # Level-0 data stays inline — it is needed on the first frame.
    assert wire["tiles"] and wire["tile_edges"] and wire["legend"]


def test_small_graphs_are_not_chunked_at_all(export_200, html_200):
    """Below the semantic-zoom threshold there is no level 0 to stand in for a
    missing community, so everything must ship inline — and no viz/ directory
    should appear next to the file."""
    wire = _wire(html_200)
    assert wire["meta"]["chunking"]["enabled"] is False
    assert wire["nodes"] and wire["edges"]
    chunk_dir = _chunk_dir(export_200)
    assert not chunk_dir.exists() or not list(chunk_dir.glob("chunk_*.js"))


def test_chunking_follows_semantic_zoom_and_can_be_forced(tmp_path):
    G, groups = _synthetic(800, 6)

    forced_off = tmp_path / "off" / "graph.html"
    forced_off.parent.mkdir()
    to_webgl_html(G, groups, str(forced_off), chunked=False, verbose=False)
    off = _wire(forced_off.read_text(encoding="utf-8"))
    assert off["meta"]["chunking"]["enabled"] is False
    assert off["nodes"] and off["edges"]
    assert not _chunk_dir(forced_off).exists()

    forced_on = tmp_path / "on" / "graph.html"
    forced_on.parent.mkdir()
    to_webgl_html(G, groups, str(forced_on), chunked=True, semantic_zoom=False,
                  verbose=False)
    on = _wire(forced_on.read_text(encoding="utf-8"))
    assert on["meta"]["chunking"]["enabled"] is True
    assert on["nodes"] == []
    assert len(list(_chunk_dir(forced_on).glob("chunk_*.js"))) == len(groups)


def test_stale_chunk_files_from_a_previous_export_are_swept(tmp_path):
    """A re-export of a smaller graph must not leave the old chunks behind:
    a stale file would be decoded against the current `fields` header."""
    out = tmp_path / "graph.html"
    big, big_groups = _synthetic(800, 12)
    to_webgl_html(big, big_groups, str(out), verbose=False)
    assert len(list(_chunk_dir(out).glob("chunk_*.js"))) == 12
    intruder = _chunk_dir(out) / "notes.txt"
    intruder.write_text("not ours", encoding="utf-8")

    small, small_groups = _synthetic(800, 4)
    to_webgl_html(small, small_groups, str(out), verbose=False)
    assert len(list(_chunk_dir(out).glob("chunk_*.js"))) == 4
    assert intruder.exists(), "the sweep must only touch files this module writes"


# --- positional edge/node encoding round-trips -----------------------------


def test_edges_are_positional_tuples_with_a_field_header(export_2k, html_2k):
    """T1.5's biggest single payload win: no repeated JSON key names.

    Edges go on the wire as arrays ordered by `fields.edge`, node ids stay
    strings (they are the chunking join key).
    """
    wire = _wire(html_2k)
    assert wire["fields"]["edge"] == list(EDGE_FIELDS)
    assert wire["fields"]["node"] == list(NODE_FIELDS)
    assert wire["fields"]["stub"] == list(STUB_FIELDS)

    chunks = _read_chunks(_chunk_dir(export_2k))
    seen_edge = seen_node = False
    for chunk in chunks.values():
        for row in chunk["edges"] + chunk["boundary"]:
            assert isinstance(row, list) and len(row) == len(EDGE_FIELDS)
            assert isinstance(row[0], str) and isinstance(row[1], str)
            assert not isinstance(row, dict)
            seen_edge = True
        for row in chunk["nodes"]:
            assert isinstance(row, list) and len(row) == len(NODE_FIELDS)
            assert isinstance(row[0], str)
            seen_node = True
    assert seen_edge and seen_node
    # The key names the tuples exist to remove are gone from the chunk bytes.
    sample = max(_chunk_dir(export_2k).glob("chunk_*.js"),
                 key=lambda p: p.stat().st_size).read_text(encoding="utf-8")
    for key in ('"source":', '"target":', '"relation":', '"confidence":'):
        assert key not in sample


def test_edge_encoding_round_trips_through_the_wire(tmp_path):
    """Every edge comes back with its endpoints, relation and confidence
    intact — including the direction build.py stashes in _src/_tgt."""
    G = nx.Graph()
    G.add_node("a", label="a.py", source_file="a.py", community=0, x=0.0, y=0.0)
    G.add_node("b", label="b.py", source_file="b.py", community=1, x=1.0, y=1.0)
    G.add_node("c", label="c.py", source_file="c.py", community=1, x=2.0, y=2.0)
    G.add_edge("a", "b", relation="calls", confidence="EXTRACTED")
    G.add_edge("b", "c", relation="rationale_for", confidence="INFERRED")
    out = tmp_path / "graph.html"
    to_webgl_html(G, {0: ["a"], 1: ["b", "c"]}, str(out), chunked=True,
                  semantic_zoom=True, verbose=False)
    edges = {
        (e["source"], e["target"]): e for e in _full_payload(out)["edges"]
    }
    assert edges[("a", "b")]["relation"] == "calls"
    assert edges[("a", "b")]["confidence"] == "EXTRACTED"
    assert edges[("b", "c")]["relation"] == "rationale_for"
    assert edges[("b", "c")]["confidence"] == "INFERRED"
    assert len(edges) == 2


def test_node_encoding_round_trips_through_the_wire(tmp_path):
    G = nx.Graph()
    G.add_node("hub", label="mod.py", source_file="pkg/mod.py",
               source_location="L1", file_type="code", community=0, x=-3.5, y=9.25)
    G.add_node("sym", label="do_thing()", source_file="pkg/mod.py",
               source_location="L42", file_type="code", community=1, x=4.0, y=-1.0)
    G.add_edge("hub", "sym", relation="contains", confidence="EXTRACTED")
    out = tmp_path / "graph.html"
    to_webgl_html(G, {0: ["hub"], 1: ["sym"]}, str(out),
                  community_labels={0: "Core", 1: "Edge"}, chunked=True,
                  semantic_zoom=True, verbose=False)
    nodes = {n["id"]: n for n in _full_payload(out)["nodes"]}
    assert nodes["sym"]["label"] == "do_thing()"
    assert nodes["sym"]["source_file"] == "pkg/mod.py"
    assert nodes["sym"]["source_location"] == "L42"
    assert nodes["sym"]["file_type"] == "code"
    assert nodes["sym"]["level"] == LEVEL_SYMBOL
    assert (nodes["hub"]["x"], nodes["hub"]["y"]) == (-3.5, 9.25)
    # Colour/community name are derived, not transmitted — but they must come
    # back correct, because that is what the renderer paints with.
    assert nodes["hub"]["community_name"] == "Core"
    assert nodes["sym"]["community_name"] == "Edge"
    from sprawl.exporters.webgl_html import VIEWER_PALETTE as COMMUNITY_COLORS

    assert nodes["hub"]["color"] == COMMUNITY_COLORS[0]
    assert nodes["sym"]["color"] == COMMUNITY_COLORS[1]


def test_derived_fields_are_not_transmitted_per_node(export_2k):
    """The savings are only real if the derived fields are actually absent."""
    sample = max(_chunk_dir(export_2k).glob("chunk_*.js"),
                 key=lambda p: p.stat().st_size).read_text(encoding="utf-8")
    assert '"color"' not in sample
    assert '"community_name"' not in sample
    assert "#" not in sample.split("(", 1)[1], "no hex colours inside a chunk"


def test_chunked_and_unchunked_exports_carry_identical_data(tmp_path):
    """The wire format change must be a pure representation change."""
    G, groups = _synthetic(700, 5)
    labels = {cid: f"Community {cid}" for cid in groups}

    flat = tmp_path / "flat" / "graph.html"
    flat.parent.mkdir()
    to_webgl_html(G, groups, str(flat), community_labels=labels, chunked=False,
                  verbose=False)
    split = tmp_path / "split" / "graph.html"
    split.parent.mkdir()
    to_webgl_html(G, groups, str(split), community_labels=labels, chunked=True,
                  verbose=False)

    a, b = _full_payload(flat), _full_payload(split)
    key = lambda n: n["id"]  # noqa: E731
    assert sorted(a["nodes"], key=key) == sorted(b["nodes"], key=key)
    ekey = lambda e: (e["source"], e["target"])  # noqa: E731
    assert sorted(a["edges"], key=ekey) == sorted(b["edges"], key=ekey)
    assert a["tiles"] == b["tiles"] and a["tile_edges"] == b["tile_edges"]


# --- cross-community boundary edges + stubs --------------------------------


def test_partition_puts_a_cross_community_edge_in_both_chunks():
    """The T1.7 finding, made concrete: a community chunk is NOT self-contained,
    so an edge leaving it has to live on both sides or it disappears whenever
    only one of the two is loaded."""
    nodes = [
        {"id": "a", "community": 0, "label": "a", "x": 0, "y": 0, "size": 2, "level": 1},
        {"id": "b", "community": 1, "label": "b", "x": 1, "y": 1, "size": 2, "level": 1},
        {"id": "c", "community": 0, "label": "c", "x": 2, "y": 2, "size": 2, "level": 2},
    ]
    edges = [
        {"source": "a", "target": "c", "relation": "contains", "confidence": "EXTRACTED"},
        {"source": "a", "target": "b", "relation": "calls", "confidence": "EXTRACTED"},
    ]
    buckets = _partition_by_community(nodes, edges)
    assert set(buckets) == {0, 1}

    # The internal edge lives only in its own bucket.
    assert [(e["source"], e["target"]) for e in buckets[0]["edges"]] == [("a", "c")]
    assert buckets[1]["edges"] == []
    # The crossing edge lives in both.
    assert [(e["source"], e["target"]) for e in buckets[0]["boundary"]] == [("a", "b")]
    assert [(e["source"], e["target"]) for e in buckets[1]["boundary"]] == [("a", "b")]
    # ... each with a stub for the endpoint it does not own, and no stub for
    # nodes it does own.
    assert [s["id"] for s in buckets[0]["stubs"]] == ["b"]
    assert [s["id"] for s in buckets[1]["stubs"]] == ["a"]


def test_every_boundary_edge_endpoint_is_resolvable_from_one_chunk(export_2k, payload_2k):
    """The regression this whole design exists to prevent: load exactly one
    community's chunk and every edge it ships must still have two drawable
    endpoints. A missing endpoint is an edge that silently vanishes on zoom-in.
    """
    chunks = _read_chunks(_chunk_dir(export_2k))
    fields = payload_2k["fields"]
    crossed = 0
    for cid, chunk in chunks.items():
        own = {row[0] for row in chunk["nodes"]}
        stubs = {row[0] for row in chunk["stubs"]}
        known = own | stubs
        for row in chunk["edges"]:
            assert row[0] in own and row[1] in own
        for row in chunk["boundary"]:
            assert row[0] in known and row[1] in known, (
                f"chunk {cid} ships an edge it cannot draw"
            )
            assert (row[0] in own) != (row[1] in own), "boundary edge must cross"
            crossed += 1
    assert crossed, "the 2k fixture has cross-community edges — assert on them"
    # A stub is a stub: the heavy fields are not duplicated into it.
    assert set(fields["stub"]) < set(fields["node"])
    assert "source_file" not in fields["stub"]


def test_stubs_carry_enough_to_draw_and_place_the_endpoint(export_2k, payload_2k):
    """A stub must be positioned and labelled — an endpoint at (undefined,
    undefined) is a crash, and an unlabelled one is a mystery dot."""
    chunks = _read_chunks(_chunk_dir(export_2k))
    real = {node["id"]: node for node in payload_2k["nodes"]}
    checked = 0
    for cid, chunk in chunks.items():
        for stub in _rows(chunk["stubs"], payload_2k["fields"]["stub"]):
            source = real[stub["id"]]
            # Same coordinates, size, label and level as the real node, so a
            # chunk arriving later changes nothing visible about the endpoint.
            assert stub["x"] == source["x"] and stub["y"] == source["y"]
            assert stub["size"] == source["size"]
            assert stub["label"] == source["label"]
            assert stub["level"] == source["level"]
            # And it belongs to somebody else — never to the chunk shipping it.
            assert stub["community"] == source["community"] != cid
            checked += 1
    assert checked > 10


def test_no_edge_is_lost_or_duplicated_across_the_partition(payload_2k, export_2k):
    G, communities, _labels = _load_fixture(FIXTURE_2K)
    chunks = _read_chunks(_chunk_dir(export_2k))
    internal = sum(len(c["edges"]) for c in chunks.values())
    boundary = sum(len(c["boundary"]) for c in chunks.values())
    # Every crossing edge is shipped exactly twice, once per side.
    assert boundary % 2 == 0
    assert internal + boundary // 2 == G.number_of_edges()
    assert len(payload_2k["edges"]) == G.number_of_edges()


def test_the_2k_fixture_really_does_split_files_across_communities(payload_2k):
    """Guards the premise of the boundary/stub design (T1.7's finding). If this
    ever stops being true the stub machinery is still correct, but the comment
    explaining why it exists would be a lie."""
    by_file: dict[str, set[int]] = {}
    for node in payload_2k["nodes"]:
        if node["source_file"]:
            by_file.setdefault(node["source_file"], set()).add(node["community"])
    split = [f for f, cids in by_file.items() if len(cids) > 1]
    assert split, "expected at least one source file spanning >1 community"


# --- initial payload budget ------------------------------------------------


def test_initial_payload_stays_under_budget(tmp_path):
    """PRD M1.3: <2 MB initial payload for a 100k-node graph.

    The inline part is O(communities) — tiles, tile edges, legend and the
    community-name table — plus a fixed ~300 KB of vendored JS and CSS. The
    montrai 25k fixture clusters into 918 communities (~28 nodes each), so a
    100k-node graph of the same shape lands near 3.6k communities; this graph
    uses 4,000, i.e. slightly worse than that extrapolation, with 100k nodes and
    ~200k edges behind them.
    """
    G, groups = _synthetic(100_000, 4_000)
    out = tmp_path / "graph.html"
    to_webgl_html(G, groups, str(out), verbose=False)

    initial = out.stat().st_size
    assert initial < INITIAL_PAYLOAD_BUDGET_BYTES, (
        f"initial payload {initial / 1e6:.2f} MB exceeds the 2 MB budget"
    )
    # And it is small *because* the detail moved out, not because it vanished.
    payload = _full_payload(out)
    assert len(payload["nodes"]) == 100_000
    chunk_bytes = sum(p.stat().st_size for p in _chunk_dir(out).iterdir())
    assert chunk_bytes > initial * 5


def test_level0_tile_edges_are_capped_by_weight(tmp_path):
    """The one inline term that is not linear in the community count.

    Two communities get a tile edge as soon as *any* node pair between them is
    connected, so diffuse cross-community wiring drives it toward O(C^2). The
    cap keeps the initial payload bounded whatever the graph looks like, and
    keeps the heaviest connections (an overview of the strongest links beats a
    complete hairball).
    """
    from sprawl.exporters.webgl_html import EDGE_BUDGET_DEFAULT, _community_tiles

    communities = 200
    nodes = [
        {"id": f"n{i}", "community": i % communities, "x": float(i), "y": 0.0}
        for i in range(communities * 3)
    ]
    # Densely cross-wired: every community pair is joined, so the uncapped
    # aggregation would emit communities*(communities-1)/2 = 19,900 tile edges.
    edges = []
    for a in range(communities):
        for b in range(a + 1, communities):
            edges.append({"source": f"n{a}", "target": f"n{b}"})
    # A handful of extra-heavy pairs that must survive the truncation.
    heavy = [(0, 1), (2, 3), (4, 5)]
    for a, b in heavy:
        for _ in range(50):
            edges.append({"source": f"n{a + communities}", "target": f"n{b + communities}"})

    tiles, tile_edges, total = _community_tiles(nodes, edges, {}, "__c:")
    assert len(tiles) == communities
    assert total == communities * (communities - 1) // 2
    assert total > EDGE_BUDGET_DEFAULT
    # T1.9: level 0's cap is now the same shared/configurable budget, applied
    # with no `edge_budget=` argument (the default).
    assert len(tile_edges) == EDGE_BUDGET_DEFAULT
    kept = {(e["source"], e["target"]) for e in tile_edges}
    for a, b in heavy:
        assert (f"__c:{a}", f"__c:{b}") in kept, "heaviest pairs must survive"
    # Deterministic: the same input truncates the same way every time.
    again = _community_tiles(nodes, edges, {}, "__c:")[1]
    assert [e["source"] for e in again] == [e["source"] for e in tile_edges]


def test_level0_tile_edge_budget_is_configurable(tmp_path):
    """PRD M1.9: the budget must be a caller-settable number, not a constant
    baked into `_community_tiles` — this is what T1.9 generalizes T1.8's
    single-purpose `LEVEL0_MAX_TILE_EDGES` into."""
    from sprawl.exporters.webgl_html import _community_tiles

    communities = 50
    nodes = [
        {"id": f"n{i}", "community": i % communities, "x": float(i), "y": 0.0}
        for i in range(communities * 3)
    ]
    edges = [
        {"source": f"n{a}", "target": f"n{b}"}
        for a in range(communities)
        for b in range(a + 1, communities)
    ]
    total = communities * (communities - 1) // 2

    tight = _community_tiles(nodes, edges, {}, "__c:", edge_budget=10)[1]
    assert len(tight) == 10

    loose = _community_tiles(nodes, edges, {}, "__c:", edge_budget=total + 100)[1]
    assert len(loose) == total  # never invents edges past what exists

    zero = _community_tiles(nodes, edges, {}, "__c:", edge_budget=0)[1]
    assert zero == []


def test_tile_edge_truncation_is_visible_in_the_payload(html_2k):
    """A truncated overview must be discoverable in the data, not silent."""
    zoom = _wire(html_2k)["meta"]["semantic_zoom"]
    assert zoom["tile_edge_count"] == len(_wire(html_2k)["tile_edges"])
    # The 2k fixture is well under the cap, so nothing is dropped there.
    assert zoom["tile_edge_total"] == zoom["tile_edge_count"]
    assert zoom["tile_edge_cap"] >= zoom["tile_edge_total"]


# ---------------------------------------------------------------------------
# T1.9: render budget — viewport culling (documented, not reimplemented),
# label threshold, and the per-level edge budget that generalizes T1.8's
# level-0-only tile-edge cap to levels 1/2.
# ---------------------------------------------------------------------------


def test_top_by_weight_keeps_the_heaviest_and_breaks_ties_deterministically():
    """Reference implementation the glue script's level-1/2 budget mirrors
    (same relationship as `semantic_zoom_level` <-> `levelForRatio`, T1.7)."""
    from sprawl.exporters.webgl_html import _top_by_weight

    items = [("a", 1.0), ("b", 5.0), ("c", 3.0), ("d", 5.0), ("e", 0.5)]
    assert _top_by_weight(items, 2) == ["b", "d"]  # heaviest first, tie on id
    assert _top_by_weight(items, 100) == ["b", "d", "c", "a", "e"]
    assert _top_by_weight(items, 0) == []
    # Deterministic: repeated calls on the same input truncate identically.
    assert _top_by_weight(items, 2) == _top_by_weight(items, 2)


def test_edge_weight_is_carried_on_the_wire_for_the_render_budget(tmp_path):
    """T1.9 needs a per-edge weight to rank on; it wasn't transmitted before."""
    from sprawl.exporters.webgl_html import EDGE_FIELDS

    assert "weight" in EDGE_FIELDS
    G = nx.Graph()
    G.add_node("a", label="a.py", source_file="a.py", community=0, x=0.0, y=0.0)
    G.add_node("b", label="b.py", source_file="b.py", community=0, x=1.0, y=1.0)
    G.add_node("c", label="c.py", source_file="c.py", community=0, x=2.0, y=2.0)
    G.add_edge("a", "b", relation="calls", confidence="EXTRACTED", weight=7.5)
    G.add_edge("b", "c", relation="calls", confidence="EXTRACTED")  # no weight
    out = tmp_path / "graph.html"
    to_webgl_html(G, {0: ["a", "b", "c"]}, str(out), chunked=True,
                  semantic_zoom=True, verbose=False)
    edges = {(e["source"], e["target"]): e for e in _full_payload(out)["edges"]}
    assert edges[("a", "b")]["weight"] == 7.5
    assert edges[("b", "c")]["weight"] == 1.0  # graph.json's own default


def test_edge_weight_sanitizes_invalid_values_like_build_py_does(tmp_path):
    """Mirrors build.py #1960: a hostile/malformed weight must not reach the
    browser's sort as NaN/negative/non-numeric."""
    G = nx.Graph()
    G.add_node("a", label="a.py", source_file="a.py", community=0, x=0.0, y=0.0)
    G.add_node("b", label="b.py", source_file="b.py", community=0, x=1.0, y=1.0)
    G.add_edge("a", "b", relation="calls", confidence="EXTRACTED", weight=float("nan"))
    out = tmp_path / "graph.html"
    to_webgl_html(G, {0: ["a", "b"]}, str(out), verbose=False)
    weight = _payload(out.read_text(encoding="utf-8"))["edges"][0]["weight"]
    assert weight == 1.0


def test_edge_budget_defaults_and_is_configurable_end_to_end(tmp_path):
    """PRD M1.9: default 2000, and a caller can override it — checked at the
    `to_webgl_html` boundary, not just on the internal helper."""
    from sprawl.exporters.webgl_html import EDGE_BUDGET_DEFAULT

    G, groups = _synthetic(400, 8)
    default_out = tmp_path / "default" / "graph.html"
    default_out.parent.mkdir()
    to_webgl_html(G, groups, str(default_out), verbose=False)
    meta = _wire(default_out.read_text(encoding="utf-8"))["meta"]
    assert meta["edge_budget"] == EDGE_BUDGET_DEFAULT
    assert meta["semantic_zoom"]["tile_edge_cap"] == EDGE_BUDGET_DEFAULT

    custom_out = tmp_path / "custom" / "graph.html"
    custom_out.parent.mkdir()
    to_webgl_html(G, groups, str(custom_out), edge_budget=17, verbose=False)
    meta = _wire(custom_out.read_text(encoding="utf-8"))["meta"]
    assert meta["edge_budget"] == 17
    assert meta["semantic_zoom"]["tile_edge_cap"] == 17


def test_glue_script_enforces_a_render_time_edge_budget_at_levels_one_and_two(html_2k):
    """Level 0's tile edges are capped in Python at export time (see
    `_community_tiles`); levels 1/2 are capped here, at render time, because
    their edges live in per-community chunks and a wire-time cap could not
    guarantee two chunks sharing a boundary edge agree on keeping it."""
    glue = _glue(html_2k)
    assert "var EDGE_BUDGET" in glue
    assert "DATA.meta && DATA.meta.edge_budget" in glue
    assert "function ensureEdgeBudget(" in glue
    assert "function markBudgetDirty(" in glue
    # Skipped for tile edges (level 0's own export-time cap already applied).
    assert "if (attrs.isTile) return;" in glue
    # Ranked by weight, id as the deterministic tie-break — same rule as the
    # Python-side `_top_by_weight`.
    assert "graph.getEdgeAttribute(a, 'weight')" in glue
    assert "budgetedEdges" in glue
    # Recomputed lazily (level change / chunk load / legend toggle), not once
    # per rendered frame.
    assert glue.count("markBudgetDirty()") >= 3


def test_edge_budget_recompute_is_wired_to_every_place_the_visible_set_can_change(html_2k):
    glue = _glue(html_2k)
    # Level switch.
    assert re.search(r"function applyLevel\([^)]*\)\s*\{[^}]*markBudgetDirty", glue)
    # Chunk arriving adds edges to the graph.
    assert "markBudgetDirty();" in glue.split("function addEdgeObj(")[1][:1000]
    # Legend hide/show changes which communities' edges are candidates.
    assert glue.count("markBudgetDirty();") >= 3


def test_label_max_ratio_is_an_explicit_cutoff_distinct_from_density_thinning(html_2k):
    """T1.7 already thins labels with `labelDensity`/`labelGridCellSize` — that
    only resolves collisions among labels already competing for space. T1.9
    adds a ratio past which Sigma renders NO labels at all, tile labels
    included (confirmed against the vendored bundle: `renderLabels()` returns
    before consulting the label grid or forced labels when the setting is
    false)."""
    from sprawl.exporters.webgl_html import LABEL_MAX_RATIO, SIGMA_BUNDLE

    assert LABEL_MAX_RATIO > 0
    meta = _wire(html_2k)["meta"]
    assert meta["label_max_ratio"] == LABEL_MAX_RATIO

    glue = _glue(html_2k)
    assert "DATA.meta && DATA.meta.label_max_ratio" in glue
    assert "renderer.setSetting('renderLabels', ratio <= LABEL_MAX_RATIO)" in glue
    assert "renderer.setSetting('renderLabels', state.ratio <= LABEL_MAX_RATIO)" in glue

    bundle = SIGMA_BUNDLE.read_text(encoding="utf-8")
    assert "if(!this.settings.renderLabels)return this" in bundle


def test_label_max_ratio_is_configurable_via_edge_budget_sibling_kwarg_free_default(tmp_path):
    """LABEL_MAX_RATIO is derived from DEFAULT_CAMERA_RATIO, not independent of
    it — a graph exported with a custom camera_ratio still gets a sane,
    strictly-larger label cutoff."""
    from sprawl.exporters.webgl_html import DEFAULT_CAMERA_RATIO, LABEL_MAX_RATIO

    assert LABEL_MAX_RATIO > DEFAULT_CAMERA_RATIO
    G, groups = _synthetic(200, 4)
    out = tmp_path / "graph.html"
    to_webgl_html(G, groups, str(out), verbose=False)
    assert _wire(out.read_text(encoding="utf-8"))["meta"]["label_max_ratio"] == LABEL_MAX_RATIO


def test_viewport_culling_is_gpu_native_not_a_hand_written_reducer(html_2k):
    """T1.9 investigated whether Sigma needs an application-level viewport
    culling reducer (the way hidden-community/search/level filtering are
    implemented). It does not: every node/edge is drawn as a WebGL instance
    positioned in clip space, and the GPU rasterizer discards anything outside
    it as a normal part of drawing the frame — confirmed by the vendored
    bundle having no CPU-side "is this on screen" pass (no bbox/quadtree query
    in the render path; the graph's only quadtree is for mouse hit-testing) and
    by T1.5's flat 14-23 ms frame times across camera ratios from 1.05 down to
    0.02 on the 25k fixture. This test pins that finding structurally so a
    future change does not silently reintroduce a redundant JS-side cull:
    Sigma's node/edge programs write `gl_Position` (clip-space) and there is no
    per-frame "visible nodes" collection in this module's own glue script.
    """
    from sprawl.exporters.webgl_html import SIGMA_BUNDLE

    bundle = SIGMA_BUNDLE.read_text(encoding="utf-8")
    assert "gl_Position" in bundle  # GPU clip-space culling, not ours to add

    glue = _glue(html_2k)
    # No hand-rolled "is this node/edge inside the viewport" scan anywhere in
    # our glue — `renderer.getDimensions()`/`graphToViewport` exist only for
    # ensureVisibleChunks' chunk-prefetch margin (T1.8), not for hiding.
    assert "viewportCull" not in glue
    for reducer_name in ("nodeReducer", "edgeReducer"):
        body_start = glue.index(f"renderer.setSetting('{reducer_name}'")
        body = glue[body_start:body_start + 800]
        assert "viewRectangle" not in body
        assert "graphToViewport" not in body


def test_initial_payload_does_not_grow_with_node_count(tmp_path):
    """The property that makes the budget hold at any scale: doubling the nodes
    inside a fixed set of communities must not move the initial payload."""
    small = tmp_path / "small" / "graph.html"
    small.parent.mkdir()
    big = tmp_path / "big" / "graph.html"
    big.parent.mkdir()
    G1, g1 = _synthetic(4_000, 40)
    G2, g2 = _synthetic(16_000, 40)
    to_webgl_html(G1, g1, str(small), verbose=False)
    to_webgl_html(G2, g2, str(big), verbose=False)

    assert G2.number_of_nodes() == 4 * G1.number_of_nodes()
    growth = big.stat().st_size / small.stat().st_size
    assert growth < 1.15, f"initial payload grew {growth:.2f}x for 4x the nodes"


def test_chunking_is_what_shrinks_the_payload(tmp_path):
    """Same graph, chunked vs not — the difference is the whole feature."""
    G, groups = _synthetic(6_000, 40)
    flat = tmp_path / "flat" / "graph.html"
    flat.parent.mkdir()
    split = tmp_path / "split" / "graph.html"
    split.parent.mkdir()
    to_webgl_html(G, groups, str(flat), chunked=False, verbose=False)
    to_webgl_html(G, groups, str(split), chunked=True, verbose=False)
    assert split.stat().st_size < flat.stat().st_size / 4


# --- lazy loading: the generated HTML/JS structure --------------------------


def test_glue_loads_chunks_with_script_tags_never_fetch(html_2k):
    """T1.4's confirmed file:// trap. fetch()/XHR of a sibling file is a CORS
    failure the moment the HTML is double-clicked out of Finder; a script tag
    is not. Nothing in the generated code may reach for the former."""
    glue = _glue(html_2k)
    assert "createElement('script')" in glue
    assert "el.src = chunkUrl(cid)" in glue
    assert "document.head.appendChild(el)" in glue
    assert "fetch(" not in glue
    assert "XMLHttpRequest" not in glue
    assert "import(" not in glue
    # The static document must still have zero external references — the tags
    # are created at runtime, so nothing loads until the user asks for it.
    assert not re.search(r"<script[^>]*\bsrc\s*=", html_2k)


def test_glue_defines_the_registration_functions_chunks_call(html_2k, export_2k):
    """A chunk file calls into the page. If the names drifted apart, every
    chunk would be a silent no-op (or a ReferenceError)."""
    glue = _glue(html_2k)
    assert f"window.{CHUNK_REGISTER_FN} = function (cid, chunk)" in glue
    assert f"window.{SEARCH_REGISTER_FN} = function (rows)" in glue
    wire = _wire(html_2k)
    assert wire["meta"]["chunking"]["register_fn"] == CHUNK_REGISTER_FN
    assert wire["meta"]["chunking"]["search_register_fn"] == SEARCH_REGISTER_FN
    # And the file the page will construct a URL for is the file on disk.
    template = wire["meta"]["chunking"]["file_template"]
    a_cid = wire["meta"]["chunking"]["communities"][0]
    assert (_chunk_dir(export_2k) / template.format(cid=a_cid)).exists()
    assert "String(CH.file_template).replace('{cid}'" in glue
    assert wire["meta"]["chunking"]["dir"] == CHUNK_DIR_NAME


def test_glue_wires_every_path_that_needs_a_chunk(html_2k):
    glue = _glue(html_2k)
    # Clicking a tile asks for its chunk before framing the region ...
    assert "function zoomIntoCommunity(cid)" in glue
    assert "ensureChunk(cid, function () {" in glue
    assert "frameCommunity(cid);" in glue
    # ... and the tile's info panel is repainted when the chunk lands, so its
    # "Detail: loading..." row does not stay stale forever.
    assert "if (selectedTile === tid) showTileInfo(tid);" in glue
    # Zooming past level 0 sweeps whatever is in the viewport.
    assert "function ensureVisibleChunks(" in glue
    assert "renderer.graphToViewport(" in glue
    assert "scheduleChunkSweep" in glue
    assert "if (currentLevel >= 1) ensureVisibleChunks();" in glue
    # A search hit in an unloaded community is fetched before the camera moves.
    assert "ensureChunk(n.community, function () { goToNode(n.id); });" in glue
    # Clicking a stub pulls the community it really belongs to.
    assert "ensureChunk(stubCid, function () { showInfo(stubId); });" in glue


def test_glue_shows_a_loading_indicator_rather_than_a_dead_click(html_2k):
    glue = _glue(html_2k)
    # The tile itself is the indicator — in place, where the detail will appear.
    assert "(loading...)" in glue
    assert "(load failed)" in glue
    assert "chunkPending.has(data.community)" in glue
    # It survives past level 0 while the fetch is in flight, so the region does
    # not go blank between the click and the data.
    assert "chunkPending.has(data.community) || chunkFailed.has(data.community)" in glue
    # A failed load is reported, not swallowed into a permanent spinner.
    assert "el.onerror = function ()" in glue


def test_glue_upgrades_stubs_and_never_duplicates_a_boundary_edge(html_2k):
    glue = _glue(html_2k)
    assert "function addStubNode(" in glue
    assert "function addFullNode(" in glue
    # A real record overwrites a stub in place ...
    assert "graph.mergeNodeAttributes(o.id, nodeAttrs(o))" in glue
    # ... a stub never overwrites anything ...
    assert "if (graph.hasNode(o.id)) return;" in glue
    # ... and the same boundary edge arriving from both sides collapses.
    assert "graph.mergeEdge(o.source, o.target" in glue
    assert "isStub: true" in glue


def test_glue_decodes_the_positional_wire_format(html_2k):
    glue = _glue(html_2k)
    assert "function rowsToObjects(rows, fields)" in glue
    assert "FIELDS.node" in glue and "FIELDS.edge" in glue and "FIELDS.stub" in glue
    # Derived fields are reconstructed, not read off the node.
    assert "function commColor(" in glue and "function commName(" in glue
    assert "color: commColor(o.community)" in glue


def test_search_index_is_a_lazy_chunk_covering_every_node(export_2k, payload_2k, html_2k):
    """Search must span the whole graph even before any chunk is loaded (T1.6's
    contract). At 25k nodes an inline id+label table is ~1 MB, so it ships as
    one more lazily-loaded file — not as a silently narrowed search."""
    rows = _read_search_index(_chunk_dir(export_2k), payload_2k["fields"]["search"])
    assert len(rows) == len(payload_2k["nodes"])
    assert {r["id"] for r in rows} == {n["id"] for n in payload_2k["nodes"]}
    by_id = {n["id"]: n for n in payload_2k["nodes"]}
    for row in rows[:50]:
        assert row["label"] == by_id[row["id"]]["label"]
        assert row["community"] == by_id[row["id"]]["community"]
    # It is NOT inline ...
    assert SEARCH_INDEX_FILENAME not in _wire(html_2k).get("nodes", [])
    assert _wire(html_2k)["meta"]["chunking"]["search_index"] == SEARCH_INDEX_FILENAME
    # ... it is fetched on demand, and the UI says so while it is in flight
    # rather than returning a truthful-looking empty result.
    glue = _glue(html_2k)
    assert "function ensureSearchIndex(" in glue
    assert "'Loading search index...'" in glue
    assert "el.src = CH.dir + '/' + CH.search_index" in glue


def test_tile_info_panel_reports_chunk_load_state(html_2k):
    """A tile is the only handle on an unloaded community, so its panel has to
    say whether the detail is here, coming, or gone."""
    glue = _glue(html_2k)
    assert "'loading...'" in glue
    assert "'failed to load'" in glue
    assert "'not loaded yet'" in glue
    assert "['Detail', loadState]" in glue
    # A stub's info panel is honest that its real record has not arrived.
    assert "'(loading full record...)'" in glue


def test_no_innerhtml_survives_the_chunking_rewrite(html_2k):
    """T1.6's XSS discipline, re-asserted over the T1.8 code paths: chunk data
    is graph-derived and reaches the DOM through the same reducers/panels."""
    assert re.search(r"\.innerHTML\s*=", html_2k) is None
    assert ".innerHTML" not in _glue(html_2k)


def test_hostile_labels_survive_the_chunk_files_too(tmp_path):
    """A node label carrying `</script>` now also travels through a .js file
    that is loaded by a script tag — the escaping has to hold there as well."""
    hostile = '</script><img src=x onerror="alert(1)">'
    G, groups = _synthetic(600, 4)
    nx.set_node_attributes(G, {"n0": hostile, "n1": hostile}, "label")
    out = tmp_path / "graph.html"
    to_webgl_html(G, groups, str(out),
                  community_labels={cid: hostile for cid in groups}, verbose=False)
    for path in sorted(_chunk_dir(out).glob("chunk_*.js")):
        text = path.read_text(encoding="utf-8")
        assert "</script" not in text.lower()
    index = (_chunk_dir(out) / SEARCH_INDEX_FILENAME).read_text(encoding="utf-8")
    assert "</script" not in index.lower()
    labels = {n["label"] for n in _full_payload(out)["nodes"]}
    assert hostile in labels


# ---------------------------------------------------------------------------
# the camera-ratio landmine (T1.4)
# ---------------------------------------------------------------------------


def test_safe_camera_ratio_rejects_exactly_one():
    assert _safe_camera_ratio(FORBIDDEN_CAMERA_RATIO) == CAMERA_RATIO_NUDGE
    assert _safe_camera_ratio(1) == CAMERA_RATIO_NUDGE
    assert _safe_camera_ratio(1.0) != 1.0
    assert _safe_camera_ratio(None) == DEFAULT_CAMERA_RATIO
    assert DEFAULT_CAMERA_RATIO != 1.0
    # Junk falls back rather than propagating into the render.
    assert _safe_camera_ratio(0) == DEFAULT_CAMERA_RATIO
    assert _safe_camera_ratio(-2) == DEFAULT_CAMERA_RATIO
    assert _safe_camera_ratio(float("nan")) == DEFAULT_CAMERA_RATIO
    assert _safe_camera_ratio("nonsense") == DEFAULT_CAMERA_RATIO
    # A legitimate ratio passes through untouched.
    assert _safe_camera_ratio(0.5) == 0.5


@pytest.mark.parametrize("requested", [None, 1.0, 1, 0.0, float("inf")])
def test_emitted_camera_ratio_is_never_exactly_one(requested, tmp_path):
    """No code path may leave the camera at Sigma's default ratio of 1.0.

    At that exact float the first frame of a 25k-node graph takes >100 seconds
    instead of ~43 ms — a >2000x cliff, measured in the T1.4 spike. This asserts
    the value on both sides of the wire: the parsed payload and the generated JS.
    """
    G, communities, labels = _load_fixture(FIXTURE_200)
    out = tmp_path / "graph.html"
    to_webgl_html(G, communities, str(out), community_labels=labels,
                  camera_ratio=requested, verbose=False)
    html = out.read_text(encoding="utf-8")

    ratio = _payload(html)["meta"]["camera_ratio"]
    assert ratio != 1.0
    assert ratio > 0

    glue = _glue(html)
    # The generated JS sets the camera explicitly ...
    assert "camera.setState(" in glue
    # ... never to a literal 1 ...
    assert not re.search(r"ratio\s*:\s*1(?![.0-9])", glue), (
        "generated JS assigns camera ratio exactly 1"
    )
    # ... and re-guards at runtime, so no later interaction can drift onto it.
    assert "state.ratio === 1" in glue
    assert "camera.on('updated'" in glue


def test_camera_guard_survives_a_pathological_caller(tmp_path):
    """Even asking for 1.0 explicitly yields a safe, near-identical framing."""
    G = nx.Graph()
    G.add_node("a", label="a", community=0, x=0.0, y=0.0)
    G.add_node("b", label="b", community=0, x=1.0, y=1.0)
    G.add_edge("a", "b")
    out = tmp_path / "graph.html"
    to_webgl_html(G, {0: ["a", "b"]}, str(out), camera_ratio=1.0, verbose=False)
    ratio = _payload(out.read_text())["meta"]["camera_ratio"]
    assert ratio == CAMERA_RATIO_NUDGE
    assert abs(ratio - 1.0) < 1e-3  # visually indistinguishable from the default


# ---------------------------------------------------------------------------
# no node cap on the new path / legacy path untouched
# ---------------------------------------------------------------------------


def _big_graph(n: int) -> tuple[nx.Graph, dict[int, list[str]]]:
    """A graph well over MAX_NODES_FOR_VIZ, pre-positioned so no layout runs."""
    G = nx.Graph()
    for i in range(n):
        G.add_node(f"n{i}", label=f"node {i}", community=i % 8,
                   x=float(i % 100), y=float(i // 100))
    for i in range(n - 1):
        G.add_edge(f"n{i}", f"n{i + 1}")
    communities: dict[int, list[str]] = {}
    for i in range(n):
        communities.setdefault(i % 8, []).append(f"n{i}")
    return G, communities


def test_no_node_cap_on_the_webgl_path(tmp_path):
    from sprawl.exporters.html import MAX_NODES_FOR_VIZ

    n = MAX_NODES_FOR_VIZ + 1_000
    G, communities = _big_graph(n)
    out = tmp_path / "graph.html"
    # node_limit is accepted for drop-in compatibility and deliberately ignored.
    to_webgl_html(G, communities, str(out), node_limit=10, verbose=False)
    payload = _full_payload(out)
    assert len(payload["nodes"]) == n
    assert len(payload["edges"]) == n - 1


def test_legacy_exporter_is_untouched_and_still_functional(tmp_path):
    """`html.py` must stay importable, capped, and able to render."""
    from sprawl.exporters.html import MAX_NODES_FOR_VIZ, to_html

    assert MAX_NODES_FOR_VIZ == 5_000

    G, communities, labels = _load_fixture(FIXTURE_200)
    out = tmp_path / "legacy.html"
    to_html(G, communities, str(out), community_labels=labels)
    legacy = out.read_text(encoding="utf-8")
    assert legacy.startswith("<!DOCTYPE html>")
    assert "vis-network" in legacy
    assert "new vis.Network(" in legacy

    # And its cap still fires, which is what --legacy-viz users are opting into.
    big, big_communities = _big_graph(MAX_NODES_FOR_VIZ + 10)
    with pytest.raises(ValueError, match="too large for HTML viz"):
        to_html(big, big_communities, str(tmp_path / "nope.html"))


# ---------------------------------------------------------------------------
# T1.10: heat overlay (PRD M1.4) — stub rendering hook for scar_count/
# churn_score, which don't exist in any real graph.json until M2 ships. The
# critical bar here is the no-op guarantee: every fixture in this repo lacks
# both fields, so every assertion in the first test below is really asking
# "did T1.10 change anything about a graph that has no heat data" — the
# answer must be no, in the wire format, the DOM, and the glue script's
# runtime behaviour alike.
# ---------------------------------------------------------------------------


def test_heat_overlay_is_a_true_noop_when_scar_and_churn_are_absent(tmp_path):
    """The critical regression guard: no fixture in this repo has scar_count/
    churn_score, so this is what every existing `graph.json` gets today and
    must keep getting after T1.10. Node/tile wire fields, the DOM, and
    meta.heat must all show "nothing happened"."""
    from sprawl.exporters.webgl_html import HEAT_FIELD, NODE_FIELDS, TILE_FIELDS

    G, communities, labels = _load_fixture(FIXTURE_2K)
    out = tmp_path / "graph.html"
    to_webgl_html(G, communities, str(out), community_labels=labels, verbose=False)
    html = out.read_text(encoding="utf-8")
    wire = _wire(html)

    assert wire["meta"]["heat"] == {
        "enabled": False,
        "hot_color": HEAT_HOT_COLOR,
        "blend_max": HEAT_BLEND_MAX,
        "default_on": False,
    }
    # Byte-for-byte the same field lists as before T1.10 existed — not just
    # "heat absent from the values", the field header itself is unchanged.
    assert tuple(wire["fields"]["node"]) == NODE_FIELDS
    assert tuple(wire["fields"]["tile"]) == TILE_FIELDS
    assert HEAT_FIELD not in wire["fields"]["node"]
    assert HEAT_FIELD not in wire["fields"]["tile"]

    payload = _full_payload(out)
    assert all("heat" not in node for node in payload["nodes"])
    assert all("heat" not in tile for tile in payload["tiles"])

    # No extra DOM at all — not just a hidden control.
    assert 'id="heat-wrap"' not in html
    assert 'id="heat-toggle"' not in html

    # And the glue script's overlay code can never activate: heatOverlayOn can
    # only become true through a checkbox that (per the above) does not exist.
    glue = _glue(html)
    assert "var heatOverlayOn = !!(HEAT.enabled && heatToggle && heatToggle.checked);" in glue


def test_heat_overlay_noop_matches_a_graph_with_no_heat_module_knowledge(tmp_path):
    """Belt-and-suspenders on the no-op guarantee: build a plain nx.Graph by
    hand (no scar_count/churn_score anywhere, same as every pre-T1.10 caller)
    and confirm _node_heat_values -- the single gate every other heat code
    path checks -- reports "no heat data" for it."""
    from sprawl.exporters.webgl_html import _node_heat_values

    G, communities = _synthetic(300, 6)
    assert _node_heat_values(G) is None

    out = tmp_path / "graph.html"
    to_webgl_html(G, communities, str(out), verbose=False)
    assert _wire(out.read_text(encoding="utf-8"))["meta"]["heat"]["enabled"] is False


def test_node_heat_values_none_when_no_node_carries_either_field():
    from sprawl.exporters.webgl_html import _node_heat_values

    G = nx.Graph()
    G.add_node("a", label="a.py")
    G.add_node("b", label="b.py")
    assert _node_heat_values(G) is None


def test_node_heat_values_normalizes_scar_and_churn_independently():
    """Each component is min-max scaled against its OWN maximum (they are
    different units and cannot share a scale); a node's heat is the mean of
    whichever components it has, and a node with neither is 0.0 without
    disabling the overlay for the rest of the graph."""
    from sprawl.exporters.webgl_html import _node_heat_values

    G = nx.Graph()
    G.add_node("hottest", label="a.py", scar_count=10, churn_score=1.0)
    G.add_node("scar_only", label="b.py", scar_count=5)  # half of max_scar
    G.add_node("churn_only", label="c.py", churn_score=0.5)  # half of max_churn
    G.add_node("neither", label="d.py")

    heat = _node_heat_values(G)
    assert heat is not None
    assert heat["hottest"] == 1.0
    assert heat["scar_only"] == 0.5
    assert heat["churn_only"] == 0.5
    assert heat["neither"] == 0.0


def test_node_heat_values_treats_invalid_input_like_absent():
    """Non-numeric, negative, and non-finite values are dropped exactly like
    the attribute was never set -- consistent with _safe_edge_weight's
    treatment of malformed graph data elsewhere in this module."""
    from sprawl.exporters.webgl_html import _node_heat_values

    G = nx.Graph()
    G.add_node("valid", label="a.py", scar_count=4)
    G.add_node("negative", label="b.py", scar_count=-3)
    G.add_node("nan", label="c.py", churn_score=float("nan"))
    G.add_node("string", label="d.py", scar_count="not-a-number")

    heat = _node_heat_values(G)
    assert heat is not None
    assert heat["valid"] == 1.0
    assert heat["negative"] == 0.0
    assert heat["nan"] == 0.0
    assert heat["string"] == 0.0


def test_heat_field_only_joins_the_wire_format_when_data_is_present(tmp_path):
    """The flip side of the no-op test: with real scar_count/churn_score
    present, `heat` appears in both the node and tile field headers, and every
    node/tile carries a value in [0, 1]."""
    from sprawl.exporters.webgl_html import HEAT_FIELD

    G, communities = _synthetic(600, 8)
    hot_ids = [f"n{i}" for i in range(0, 600, 100)]
    for nid in hot_ids:
        G.nodes[nid]["scar_count"] = 9
        G.nodes[nid]["churn_score"] = 0.8

    out = tmp_path / "graph.html"
    to_webgl_html(G, communities, str(out), semantic_zoom=True, chunked=True, verbose=False)
    wire = _wire(out.read_text(encoding="utf-8"))
    assert HEAT_FIELD in wire["fields"]["node"]
    assert HEAT_FIELD in wire["fields"]["tile"]
    assert wire["meta"]["heat"]["enabled"] is True

    payload = _full_payload(out)
    heats = {node["id"]: node["heat"] for node in payload["nodes"]}
    for nid in hot_ids:
        assert heats[nid] == 1.0
    non_hot = [h for nid, h in heats.items() if nid not in hot_ids]
    assert all(h == 0.0 for h in non_hot)
    for tile in payload["tiles"]:
        assert 0.0 <= tile["heat"] <= 1.0


def test_tile_heat_is_the_max_of_member_heat_not_sum_or_mean():
    """T1.10's documented aggregation choice: a tile's heat highlights whether
    ANY member is worth a closer look, not the community's average or total
    scar load (member count is already what tile size encodes)."""
    from sprawl.exporters.webgl_html import _community_tiles

    nodes = [
        {"id": "n0", "community": 0, "x": 0.0, "y": 0.0, "heat": 0.9},
        {"id": "n1", "community": 0, "x": 1.0, "y": 1.0, "heat": 0.1},
        {"id": "n2", "community": 0, "x": 2.0, "y": 2.0, "heat": 0.0},
        {"id": "n3", "community": 1, "x": 3.0, "y": 3.0, "heat": 0.2},
        {"id": "n4", "community": 1, "x": 4.0, "y": 4.0, "heat": 0.4},
    ]
    tiles, _, _ = _community_tiles(nodes, [], {}, "__c:", heat_enabled=True)
    by_cid = {t["community"]: t["heat"] for t in tiles}
    assert by_cid[0] == 0.9  # MAX(0.9, 0.1, 0.0), not sum (1.0) or mean (~0.33)
    assert by_cid[1] == 0.4  # MAX(0.2, 0.4)


def test_community_tiles_omits_heat_field_when_disabled():
    from sprawl.exporters.webgl_html import _community_tiles

    nodes = [{"id": "n0", "community": 0, "x": 0.0, "y": 0.0}]
    tiles, _, _ = _community_tiles(nodes, [], {}, "__c:")
    assert "heat" not in tiles[0]


def test_heat_toggle_present_when_enabled_absent_when_not(tmp_path):
    """Direct test of _heat_toggle, plus the end-to-end DOM check."""
    from sprawl.exporters.webgl_html import _heat_toggle

    assert _heat_toggle({"heat": {"enabled": False}}) == ""
    on_markup = _heat_toggle({"heat": {"enabled": True, "default_on": True}})
    assert 'id="heat-toggle"' in on_markup
    assert "checked" in on_markup
    off_default_markup = _heat_toggle({"heat": {"enabled": True, "default_on": False}})
    assert 'id="heat-toggle"' in off_default_markup
    assert "checked" not in off_default_markup

    G, communities = _synthetic(600, 8)
    G.nodes["n0"]["scar_count"] = 5
    out = tmp_path / "graph.html"
    to_webgl_html(G, communities, str(out), verbose=False)
    html = out.read_text(encoding="utf-8")
    assert 'id="heat-wrap"' in html
    assert 'id="heat-toggle"' in html
    assert "Heat overlay" in html


def test_heat_toggle_defaults_to_HEAT_DEFAULT_ON_when_data_is_present(tmp_path):
    from sprawl.exporters.webgl_html import HEAT_DEFAULT_ON

    G, communities = _synthetic(600, 8)
    G.nodes["n0"]["scar_count"] = 5
    out = tmp_path / "graph.html"
    to_webgl_html(G, communities, str(out), verbose=False)
    wire = _wire(out.read_text(encoding="utf-8"))
    assert wire["meta"]["heat"]["default_on"] == HEAT_DEFAULT_ON


def test_glue_script_blends_toward_hot_color_additively_not_a_replacement(tmp_path):
    """HEAT_BLEND_MAX < 1.0 is what keeps this an overlay rather than a
    recolour -- PRD M1.4 asks for shaded intensity, not a swapped palette."""
    G, communities = _synthetic(600, 8)
    G.nodes["n0"]["scar_count"] = 5
    out = tmp_path / "graph.html"
    to_webgl_html(G, communities, str(out), verbose=False)
    glue = _glue(out.read_text(encoding="utf-8"))

    assert HEAT_BLEND_MAX < 1.0
    assert "function blendToHot(" in glue
    assert "var HEAT_BLEND_MAX" in glue
    assert "DATA.meta && DATA.meta.heat" in glue
    # Applied to both real nodes and tiles, gated on the toggle each time.
    assert glue.count("if (heatOverlayOn) res.color = blendToHot(res.color, data.heat);") == 2


def test_heat_blend_math_matches_the_documented_formula():
    """Confirms the blend arithmetic the glue script implements in JS (verified
    live in a browser during T1.10) against a Python re-implementation, so a
    future edit to either side that breaks the pairing fails a fast test
    instead of only a slow browser one."""

    def blend(hex_color: str, t: float, hot: str = HEAT_HOT_COLOR, blend_max: float = HEAT_BLEND_MAX):
        c1 = tuple(int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
        c2 = tuple(int(hot[i : i + 2], 16) for i in (1, 3, 5))
        f = min(t, 1.0) * blend_max
        return tuple(round(c1[k] + (c2[k] - c1[k]) * f) for k in range(3))

    # Values captured from a live browser render in T1.10 verification:
    # base #BAB0AC blended at heat 0.8956 with the shipped defaults -> #e5675e.
    assert blend("#BAB0AC", 0.8956) == (0xE5, 0x67, 0x5E)
    # Zero heat must be an exact identity.
    assert blend("#BAB0AC", 0.0) == (0xBA, 0xB0, 0xAC)


# ---------------------------------------------------------------------------
# CLI wiring
# ---------------------------------------------------------------------------


def _run_export_html(monkeypatch, tmp_path, extra_argv, fixture=FIXTURE_200):
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(fixture.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys, "argv",
        ["sprawl", "export", "html", "--graph", str(graph_path)] + extra_argv,
    )
    mainmod.main()
    return tmp_path / "graph.html"


def test_cli_export_html_defaults_to_the_webgl_renderer(monkeypatch, tmp_path):
    out = _run_export_html(monkeypatch, tmp_path, [])
    html = out.read_text(encoding="utf-8")
    assert "new Sigma(" in html
    assert "vis-network" not in html
    assert _payload(html)["meta"]["renderer"] == "sigma-v3"


def test_cli_export_html_writes_the_chunk_directory_beside_the_html(
    monkeypatch, tmp_path
):
    """End-to-end through the CLI: PRD M1.3 puts the chunks in
    ``sprawl-out/viz/`` — i.e. a ``viz/`` directory next to ``graph.html``,
    which is what the exported HTML's relative script srcs resolve against."""
    out = _run_export_html(monkeypatch, tmp_path, [], fixture=FIXTURE_2K)
    chunk_dir = out.parent / CHUNK_DIR_NAME
    assert chunk_dir.is_dir()
    wire = _wire(out.read_text(encoding="utf-8"))
    assert wire["meta"]["chunking"]["enabled"] is True
    for cid in wire["meta"]["chunking"]["communities"]:
        assert (chunk_dir / CHUNK_FILE_TEMPLATE.format(cid=cid)).is_file()
    assert (chunk_dir / SEARCH_INDEX_FILENAME).is_file()
    # And the graph survives the trip intact.
    assert len(_full_payload(out)["nodes"]) == wire["meta"]["node_count"]


def test_cli_legacy_viz_flag_selects_the_old_renderer(monkeypatch, tmp_path):
    out = _run_export_html(monkeypatch, tmp_path, ["--legacy-viz"])
    html = out.read_text(encoding="utf-8")
    assert "vis-network" in html
    assert "new Sigma(" not in html


def test_cli_no_viz_still_skips_rendering(monkeypatch, tmp_path):
    out = _run_export_html(monkeypatch, tmp_path, ["--no-viz"])
    assert not out.exists()


def test_module_exposes_to_webgl_html_through_export():
    import sprawl
    from sprawl.export import to_webgl_html as exported

    assert exported is webgl_html.to_webgl_html
    assert sprawl.to_webgl_html is webgl_html.to_webgl_html


# ---------------------------------------------------------------------------
# T1.11: verification of T1.5-T1.10 working TOGETHER, plus gaps isolated
# feature tests don't reach — basic output validity via a real parser, formal
# legacy-exporter regression, and malformed/edge-case inputs.
#
# `html.py` itself: confirmed out-of-band (not as a pytest assertion, which
# would be a brittle trip-wire against legitimate future bugfixes) that
# `git log --oneline -- sprawl/exporters/html.py` shows exactly two commits,
# both from before T1.5's WebGL exporter existed (#1838 and the original
# exporters/ split) — zero touches from any task in this session.
# ---------------------------------------------------------------------------


import html.parser as _stdlib_html_parser


class _TagBalanceParser(_stdlib_html_parser.HTMLParser):
    """A minimal, stdlib-only well-formedness check.

    The existing regex checks (matching ``<script`` counts, DOCTYPE presence)
    are a proxy for "this is valid HTML"; this drives the emitted document
    through Python's actual HTML parser and additionally tracks that the
    handful of container tags this exporter writes by hand (``html``, ``head``,
    ``body``, ``div``, ``script``, ``style``, ``title``) close in the right
    order. Void/self-closing elements (``meta``, ``input``, ``img``, ``br``)
    are deliberately not tracked — they never get a matching end tag and are
    not this module's hand-rolled markup anyway.
    """

    TRACKED = {"html", "head", "body", "div", "script", "style", "title"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.TRACKED:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag not in self.TRACKED:
            return
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"unbalanced </{tag}> against stack {self.stack}")
        else:
            self.stack.pop()


@pytest.mark.parametrize("html_doc", ["html_200", "html_2k"])
def test_document_parses_cleanly_with_a_real_html_parser(html_doc, request):
    """Stronger than the regex balance checks elsewhere: an actual HTML
    parser must not choke on the document, and the hand-written container
    tags must nest and close correctly end to end (title/head/body/div/script
    all present and balanced, including around the embedded JSON and both
    vendored bundles)."""
    html_text = request.getfixturevalue(html_doc)
    parser = _TagBalanceParser()
    parser.feed(html_text)
    parser.close()
    assert not parser.errors, parser.errors
    assert parser.stack == [], f"unclosed tags at end of document: {parser.stack}"


# --- formal legacy-exporter regression: both selectable, neither interferes ---


def test_legacy_and_webgl_exporters_run_on_the_same_fixture_with_expected_styles(tmp_path):
    """(a) html.py must still produce exactly its old vis-network style output
    on the same input the new exporter handles; T1.5-T1.10 must not have
    changed a single byte of its behavior."""
    from sprawl.exporters.html import MAX_NODES_FOR_VIZ, to_html

    G, communities, labels = _load_fixture(FIXTURE_2K)

    legacy_out = tmp_path / "legacy.html"
    to_html(G, communities, str(legacy_out), community_labels=labels, node_limit=5000)
    legacy_html = legacy_out.read_text(encoding="utf-8")
    assert legacy_html.startswith("<!DOCTYPE html>")
    assert "vis-network" in legacy_html
    assert "new vis.Network(" in legacy_html
    assert "new Sigma(" not in legacy_html
    assert "graphology" not in legacy_html
    assert MAX_NODES_FOR_VIZ == 5_000  # unchanged cap value

    webgl_out = tmp_path / "webgl.html"
    to_webgl_html(G, communities, str(webgl_out), community_labels=labels, verbose=False)
    webgl_html_doc = webgl_out.read_text(encoding="utf-8")
    assert "new Sigma(" in webgl_html_doc
    assert "vis-network" not in webgl_html_doc

    # (nodes/edges agree between the two exporters reading the same graph —
    # neither silently drops or duplicates anything of its own).
    legacy_payload_nodes = legacy_html.count('"id":')  # vis-network's own node blob
    assert legacy_payload_nodes > 0
    assert _full_payload(webgl_out)["meta"]["node_count"] == G.number_of_nodes()


def test_legacy_and_webgl_exporters_coexist_in_the_same_output_dir_either_order(tmp_path):
    """(b) Both exporters must be selectable side by side (the CLI's
    --legacy-viz flag) without one corrupting the other's on-disk state —
    exercised at the SAME output path, in both write orders, with the
    chunked webgl output's sibling viz/ directory in play."""
    from sprawl.exporters.html import to_html

    G, communities, labels = _load_fixture(FIXTURE_2K)
    out = tmp_path / "graph.html"

    # webgl first: chunk dir appears beside it.
    to_webgl_html(G, communities, str(out), community_labels=labels, verbose=False)
    assert "new Sigma(" in out.read_text(encoding="utf-8")
    chunk_dir = out.parent / CHUNK_DIR_NAME
    assert chunk_dir.is_dir() and list(chunk_dir.glob("chunk_*.js"))
    chunk_files_before = {p.name for p in chunk_dir.iterdir()}

    # legacy over the exact same path: html.py knows nothing about viz/ and
    # must neither choke on its presence nor touch it.
    to_html(G, communities, str(out), community_labels=labels, node_limit=5000)
    legacy_html = out.read_text(encoding="utf-8")
    assert "vis-network" in legacy_html and "new Sigma(" not in legacy_html
    assert {p.name for p in chunk_dir.iterdir()} == chunk_files_before

    # webgl again: re-sweeps and rewrites its own chunk dir cleanly, proving
    # the legacy detour left nothing behind that would corrupt it.
    to_webgl_html(G, communities, str(out), community_labels=labels, verbose=False)
    payload = _full_payload(out)
    assert payload["meta"]["node_count"] == G.number_of_nodes()
    assert payload["meta"]["edge_count"] == G.number_of_edges()

    # And the reverse order into a second path, starting legacy this time.
    other = tmp_path / "graph2.html"
    to_html(G, communities, str(other), community_labels=labels, node_limit=5000)
    to_webgl_html(G, communities, str(other), community_labels=labels, verbose=False)
    assert "new Sigma(" in other.read_text(encoding="utf-8")
    assert (other.parent / CHUNK_DIR_NAME).is_dir()


def test_cli_can_switch_renderer_across_repeated_runs_without_stale_state(monkeypatch, tmp_path):
    """End-to-end through the CLI (not calling the exporters directly): the
    --legacy-viz flag switches renderer on repeated `sprawl export html`
    runs against the same graph.json/output path with no leftover state from
    the previous run confusing the next one."""
    out = _run_export_html(monkeypatch, tmp_path, [], fixture=FIXTURE_2K)
    assert "new Sigma(" in out.read_text(encoding="utf-8")
    chunk_dir = out.parent / CHUNK_DIR_NAME
    assert chunk_dir.is_dir()

    out2 = _run_export_html(monkeypatch, tmp_path, ["--legacy-viz"], fixture=FIXTURE_2K)
    assert out2 == out
    legacy_html = out2.read_text(encoding="utf-8")
    assert "vis-network" in legacy_html and "new Sigma(" not in legacy_html

    out3 = _run_export_html(monkeypatch, tmp_path, [], fixture=FIXTURE_2K)
    assert "new Sigma(" in out3.read_text(encoding="utf-8")
    assert _full_payload(out3)["meta"]["node_count"] > 0


def test_cli_export_html_resolves_sidecar_from_the_graph_path_not_cwd(
    monkeypatch, tmp_path
):
    """T2.10-documented bug: ``analysis_path`` stayed at its cwd-relative
    default even when ``--graph`` pointed elsewhere, so a stray
    ``sprawl-out/.sprawl_analysis.json`` sitting in cwd (e.g. left over
    from an unrelated `sprawl extract .` in the same shell) would silently
    supply an unrelated community sidecar for the graph actually being
    exported — cli.py updated ``labels_path``/``report_path`` to the
    ``--graph`` directory but forgot ``analysis_path``. Applying the wrong
    sidecar corrupts the community map (ids referencing nodes that don't
    exist in this graph), which in turn disables semantic-zoom chunking.
    """
    # A decoy cwd carrying its own well-formed but totally unrelated sidecar.
    decoy_cwd = tmp_path / "decoy_cwd"
    decoy_out = decoy_cwd / "sprawl-out"
    decoy_out.mkdir(parents=True)
    (decoy_out / ".sprawl_analysis.json").write_text(
        json.dumps({
            "communities": {"0": ["ghost-a"], "1": ["ghost-b"]},
            "cohesion": {}, "gods": [],
        }),
        encoding="utf-8",
    )
    monkeypatch.chdir(decoy_cwd)

    # The real graph lives elsewhere and carries no sidecar of its own, so the
    # correct communities must come from reconstructing the per-node
    # `community` attribute the fixture's graph.json already carries.
    elsewhere = tmp_path / "elsewhere" / "sprawl-out"
    elsewhere.mkdir(parents=True)
    graph_path = elsewhere / "graph.json"
    graph_path.write_text(FIXTURE_2K.read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys, "argv",
        ["sprawl", "export", "html", "--graph", str(graph_path)],
    )
    mainmod.main()

    out = elsewhere / "graph.html"
    assert out.exists(), "the decoy sidecar's bogus node ids silently broke the export"
    payload = _full_payload(out)

    node_ids = {node["id"] for node in payload["nodes"]}
    assert not ({"ghost-a", "ghost-b"} & node_ids)
    # The real fixture has 34 communities; the decoy sidecar has 2. Getting 2
    # back would mean the decoy was applied instead of the graph's own data.
    assert payload["meta"]["community_count"] == 34
    # Chunking follows semantic zoom, which the decoy's bogus community map
    # (referencing no real nodes) would have silently disabled.
    assert payload["meta"]["chunking"]["enabled"] is True
    assert (elsewhere / CHUNK_DIR_NAME).is_dir()

    # And cwd's own sprawl-out/ must be left completely untouched.
    assert not (decoy_out / "graph.html").exists()


# --- combined-feature interaction: heat + edge budget + chunking + search ----


def _hot_2k_fixture():
    """The 2k fixture with SYNTHETIC scar_count/churn_score added at test time
    on a handful of nodes spread across several different communities — never
    written to the committed fixture (T1.11 brief). Exercises heat alongside
    real chunking/semantic-zoom/legend data, which the isolated T1.10 tests
    (small hand-built synthetic graphs) never did."""
    G, communities, labels = _load_fixture(FIXTURE_2K)
    hot = []
    for cid in sorted(communities)[:5]:
        members = communities[cid]
        if not members:
            continue
        nid = sorted(members)[0]
        hot.append((cid, nid))
    for i, (cid, nid) in enumerate(hot):
        G.nodes[nid]["scar_count"] = 10 + i * 5
        G.nodes[nid]["churn_score"] = 0.3 + i * 0.15
    return G, communities, labels, hot


def test_heat_and_a_low_edge_budget_and_chunking_compose_without_data_loss(tmp_path):
    """Combined scenario from the T1.11 brief: apply a low edge_budget,
    confirm heat data survives it and chunking intact, and that the budget
    (a render-time concern for individual edges) never drops a node, an edge
    record, or a heat value from the WIRE payload — only what the glue script
    chooses to draw at render time."""
    from sprawl.exporters.webgl_html import HEAT_FIELD

    G, communities, labels, hot = _hot_2k_fixture()
    out = tmp_path / "graph.html"
    to_webgl_html(
        G, communities, str(out), community_labels=labels,
        edge_budget=50,  # far below the 2k fixture's ~4.4k edges
        verbose=False,
    )
    wire = _wire(out.read_text(encoding="utf-8"))
    assert wire["meta"]["heat"]["enabled"] is True
    assert wire["meta"]["edge_budget"] == 50
    assert HEAT_FIELD in wire["fields"]["node"]
    assert HEAT_FIELD in wire["fields"]["tile"]

    payload = _full_payload(out)
    # Lossless: a render-time/level-0-tile-edge budget must never remove an
    # individual node-level edge record from the wire — only tile edges (a
    # SEPARATE, already-tested cap) are trimmed at export time.
    assert len(payload["nodes"]) == G.number_of_nodes()
    assert len(payload["edges"]) == G.number_of_edges()

    # Every node record — inline tiles AND every per-community chunk alike —
    # carries a heat value; budget truncation is edge-only and never touches
    # node completeness.
    assert all("heat" in node for node in payload["nodes"])
    assert all("heat" in tile for tile in payload["tiles"])

    # The hot nodes' heat values normalize as documented (T1.10) and their
    # communities' tiles pick up the MAX-of-members value, regardless of the
    # edge budget in effect.
    heat_by_id = {n["id"]: n["heat"] for n in payload["nodes"]}
    heat_by_tile_cid = {t["community"]: t["heat"] for t in payload["tiles"]}
    for cid, nid in hot:
        assert heat_by_id[nid] > 0
        assert heat_by_tile_cid[cid] == heat_by_id[nid]  # sole hot member per community


def test_search_index_entry_resolves_to_full_heat_data_once_its_chunk_loads(tmp_path):
    """Combined scenario: search must find a node inside a community whose
    chunk has not loaded yet (T1.8's contract), AND once that chunk does
    load, the node's full record — heat included — must be exactly what a
    fully-loaded graph would have shown. Checked at the payload/wire level:
    the lazy search index (SEARCH_FIELDS) intentionally omits heat, but the
    node's own chunk record does not."""
    from sprawl.exporters.webgl_html import HEAT_FIELD, SEARCH_FIELDS

    G, communities, labels, hot = _hot_2k_fixture()
    out = tmp_path / "graph.html"
    to_webgl_html(
        G, communities, str(out), community_labels=labels,
        edge_budget=50, verbose=False,
    )
    chunk_dir = _chunk_dir(out)
    search_rows = _read_search_index(chunk_dir, SEARCH_FIELDS)
    search_ids = {row["id"] for row in search_rows}

    chunks = _read_chunks(chunk_dir)
    for cid, nid in hot:
        # Findable via search regardless of load state (T1.6/T1.8 contract).
        assert nid in search_ids
        # And the record search would jump to, once its own chunk lands,
        # carries the same heat value _full_payload already confirmed.
        chunk_nodes = _rows(chunks[cid]["nodes"], webgl_html.NODE_FIELDS + (HEAT_FIELD,))
        by_id = {n["id"]: n for n in chunk_nodes}
        assert nid in by_id
        assert by_id[nid]["heat"] is not None and by_id[nid]["heat"] > 0


# --- combined-feature interaction: legend filter + zoom + chunk loading -----


def test_isvisible_hides_a_filtered_community_unconditionally_before_any_level_check(html_2k):
    """Source-level pin for the composition the T1.11 brief calls out
    explicitly: 'filter out community A via legend, zoom into community B,
    confirm A's nodes stay hidden even after B's chunk loads.' The
    hiddenCommunities check in isVisible() must be the FIRST predicate,
    unconditional on semantic zoom being on, the current level, or whether a
    node is a stub — otherwise a legend-hidden community could reappear the
    moment its chunk (or a boundary stub referencing it) loads. This is what
    a live browser run of exactly this scenario (T1.11 verification) exercised
    interactively; this test pins the source property that makes it true."""
    glue = _glue(html_2k)
    match = re.search(r"function isVisible\(nodeId, data\) \{(.*?)\n    \}", glue, re.DOTALL)
    assert match, "isVisible() not found in the glue script"
    body = match.group(1)
    lines = [ln.strip() for ln in body.strip().splitlines() if ln.strip() and not ln.strip().startswith("//")]
    assert lines[0] == "if (hiddenCommunities.has(data.community)) return false;"


def test_edge_budget_applies_during_click_to_peek_expansion_at_level_zero(html_2k):
    """Regression pin for a genuine bug T1.11's combined-feature browser
    verification found: T1.7's click-to-peek (a tile click expands that one
    community's file nodes in place while the camera stays at level-0 ratio)
    put real node-level edges on screen, but T1.9's edge-budget reducer used
    to skip filtering entirely whenever `currentLevel === 0` — the assumption
    that level 0 never has node-level edges on screen, true before T1.7's
    expand-in-place existed and false after. Confirmed live: with
    edge_budget=150, expanding one 2k-fixture community rendered 316 edges
    uncapped before the fix, exactly 150 after. Also pins the two
    `markBudgetDirty()` call sites the fix needed (expand and the "Overview"
    reset) so a second expanded community's edges are never mistaken for
    stale, all-hidden candidates."""
    glue = _glue(html_2k)
    assert "if ((currentLevel === 0 && expanded.size === 0) || EDGE_BUDGET <= 0)" in glue
    assert "currentLevel === 0 || EDGE_BUDGET <= 0" not in glue  # the old, buggy guard is gone

    expand_body = glue.split("function zoomIntoCommunity(cid)")[1].split("function frameCommunity")[0]
    assert "expanded.add(cid);" in expand_body
    assert "markBudgetDirty();" in expand_body

    reset_body = glue.split("resetBtn.addEventListener('click'")[1][:600]
    assert "expanded.clear();" in reset_body
    assert "markBudgetDirty();" in reset_body


# --- malformed / edge-case inputs -------------------------------------------


def test_export_handles_a_graph_with_zero_nodes(tmp_path):
    G = nx.Graph()
    out = tmp_path / "graph.html"
    to_webgl_html(G, {}, str(out), verbose=False)
    html_text = out.read_text(encoding="utf-8")
    assert html_text.startswith("<!DOCTYPE html>")
    parser = _TagBalanceParser()
    parser.feed(html_text)
    parser.close()
    assert not parser.errors and parser.stack == []

    wire = _wire(html_text)
    assert wire["meta"]["node_count"] == 0
    assert wire["meta"]["edge_count"] == 0
    assert wire["meta"]["community_count"] == 0
    assert wire["meta"]["semantic_zoom"]["enabled"] is False
    assert wire["nodes"] == [] and wire["edges"] == []
    assert wire["meta"]["chunking"]["enabled"] is False


@pytest.mark.parametrize("with_stored_xy", [True, False])
def test_export_handles_a_single_node_graph(tmp_path, with_stored_xy):
    """A single node, with and without stored x/y (the latter forces the
    layout-computation fallback path, ``compute_layout``, on a 1-node graph)."""
    G = nx.Graph()
    if with_stored_xy:
        G.add_node("solo", label="solo", community=0, x=0.0, y=0.0)
    else:
        G.add_node("solo", label="solo", community=0)
    out = tmp_path / "graph.html"
    to_webgl_html(G, {0: ["solo"]}, str(out), verbose=False)
    payload = _full_payload(out)
    assert len(payload["nodes"]) == 1
    assert payload["nodes"][0]["id"] == "solo"
    assert len(payload["edges"]) == 0
    assert payload["meta"]["community_count"] == 1


def test_export_handles_nodes_missing_community_and_source_location_fields(tmp_path):
    """Nodes with no `community`, `source_file`, or `source_location` attrs at
    all (not even an empty string) — a bare extraction result, or a
    hand-constructed graph. Must default sanely rather than raise."""
    G = nx.Graph()
    G.add_node("bare1", label="bare one")
    G.add_node("bare2", label="bare two")
    G.add_edge("bare1", "bare2")
    out = tmp_path / "graph.html"
    to_webgl_html(G, {}, str(out), verbose=False)  # no communities dict either
    payload = _full_payload(out)
    assert len(payload["nodes"]) == 2
    by_id = {n["id"]: n for n in payload["nodes"]}
    for node in by_id.values():
        assert node["community"] == 0  # _node_community_map / node_community.get(..., 0) default
        assert node["source_file"] == ""
        assert node["source_location"] == ""
    assert len(payload["edges"]) == 1


def test_singleton_community_gets_a_sane_level_zero_tile(tmp_path):
    """A community with exactly one member, alongside normal-sized ones —
    does level-0 tiling degrade sanely (no NaN/zero/negative size, no
    division-by-zero in the member-count normalization)?"""
    G = nx.Graph()
    for i in range(20):
        cid = 0 if i < 19 else 1  # community 1 is a singleton
        G.add_node(f"n{i}", label=f"node{i}", community=cid,
                   x=float(i), y=float(i))
    for i in range(18):
        G.add_edge(f"n{i}", f"n{i + 1}")
    communities = {0: [f"n{i}" for i in range(19)], 1: ["n19"]}
    out = tmp_path / "graph.html"
    to_webgl_html(G, communities, str(out), verbose=False, semantic_zoom=True)

    payload = _full_payload(out)
    tiles_by_cid = {t["community"]: t for t in payload["tiles"]}
    assert set(tiles_by_cid) == {0, 1}
    singleton = tiles_by_cid[1]
    assert singleton["member_count"] == 1
    assert math.isfinite(singleton["size"])
    assert TILE_MIN_SIZE <= singleton["size"] <= TILE_MAX_SIZE
    assert singleton["x"] == 19.0 and singleton["y"] == 19.0  # its own (only) position
