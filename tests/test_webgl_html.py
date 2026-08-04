"""Tests for the WebGL exporter (`graphify/exporters/webgl_html.py`, T1.5).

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
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import networkx as nx
import pytest

import graphify.__main__ as mainmod
from graphify.build import build_from_json
from graphify.exporters import webgl_html
from graphify.exporters.webgl_html import (
    CAMERA_RATIO_NUDGE,
    DEFAULT_CAMERA_RATIO,
    FORBIDDEN_CAMERA_RATIO,
    GLUE_END_MARKER,
    GLUE_START_MARKER,
    GRAPHOLOGY_BUNDLE,
    LEVEL0_MAX_RATIO,
    LEVEL1_MAX_RATIO,
    LEVEL_FILE,
    LEVEL_SYMBOL,
    SEMANTIC_ZOOM_MIN_NODES,
    SIGMA_BUNDLE,
    TILE_MAX_SIZE,
    TILE_MIN_SIZE,
    ZOOM_HYSTERESIS,
    _node_zoom_levels,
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
    fresh `graphify export html` takes on a graph.json from before T1.1.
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


def _payload(html: str) -> dict:
    """Parse the embedded JSON blob back out of the emitted document."""
    match = _DATA_BLOCK_RE.search(html)
    assert match, "no <script type=application/json id=graph-data> block found"
    return json.loads(match.group(1))


def _glue(html: str) -> str:
    """The JS *we* generate, excluding the minified vendor bundles.

    Needed because Sigma's own `ratio:1` default lives inside its minified
    bundle; a naive grep over the whole document would always match it.
    """
    start = html.index(GLUE_START_MARKER)
    end = html.index(GLUE_END_MARKER)
    assert start < end
    return html[start:end]


@pytest.fixture(scope="module")
def html_200(tmp_path_factory) -> str:
    G, communities, labels = _load_fixture(FIXTURE_200)
    out = tmp_path_factory.mktemp("webgl200") / "graph.html"
    to_webgl_html(G, communities, str(out), community_labels=labels, verbose=False)
    return out.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def html_2k(tmp_path_factory) -> str:
    G, communities, labels = _load_fixture(FIXTURE_2K)
    out = tmp_path_factory.mktemp("webgl2k") / "graph.html"
    to_webgl_html(G, communities, str(out), community_labels=labels, verbose=False)
    return out.read_text(encoding="utf-8")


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
    payload = _payload(html_200)
    assert set(payload) == {"meta", "nodes", "edges", "tiles", "tile_edges", "legend"}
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
    # Still valid JSON, and the label survives byte-for-byte.
    payload = json.loads(raw_block)
    labels = {n["label"] for n in payload["nodes"]}
    assert hostile in labels
    assert payload["legend"][0]["label"] == hostile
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
    assert "<title>graphify - " in html
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;b.html" in html
    assert '<title>graphify - <script>' not in html


# ---------------------------------------------------------------------------
# counts match the input graph
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fixture", [FIXTURE_200, FIXTURE_2K])
def test_node_and_edge_counts_match_the_graph(fixture, tmp_path):
    G, communities, labels = _load_fixture(fixture)
    out = tmp_path / "graph.html"
    to_webgl_html(G, communities, str(out), community_labels=labels, verbose=False)
    payload = _payload(out.read_text(encoding="utf-8"))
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
    payload = _payload(html_2k)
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
    assert "DATA.nodes.filter(" in glue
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
    """Legend color-to-community mapping must match COMMUNITY_COLORS exactly,
    the same table Sigma colors the nodes from (T1.5)."""
    from graphify.exporters.base import COMMUNITY_COLORS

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
    assert "DATA.legend.forEach(" in glue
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


def test_every_node_carries_a_zoom_level(html_2k):
    payload = _payload(html_2k)
    assert {n["level"] for n in payload["nodes"]} == {LEVEL_FILE, LEVEL_SYMBOL}
    counts = payload["meta"]["semantic_zoom"]["level_counts"]
    assert counts["1"] == sum(1 for n in payload["nodes"] if n["level"] == LEVEL_FILE)
    assert counts["2"] == sum(1 for n in payload["nodes"] if n["level"] == LEVEL_SYMBOL)
    assert counts["0"] == len(payload["tiles"])


def test_level0_emits_one_tile_per_community(html_2k):
    payload = _payload(html_2k)
    tiles = _tiles(payload)
    node_communities = {n["community"] for n in payload["nodes"]}
    assert set(tiles) == node_communities
    assert len(tiles) == payload["meta"]["community_count"]


def test_level0_tile_sizes_follow_member_count(html_2k):
    payload = _payload(html_2k)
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
    # A tile is drawn much larger than the nodes it stands for.
    assert min(t["size"] for t in tiles) > max(n["size"] for n in payload["nodes"])


def test_level0_tile_sits_on_its_members_centroid(html_2k):
    """5W D5, spatial memory: zooming into a tile must land the user where the
    detail actually is, so the tile has to be *at* the detail's centroid."""
    payload = _payload(html_2k)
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


def test_level0_tiles_reuse_the_shared_community_palette(html_2k):
    """One colour table for the whole exporter — a tile must match both the
    legend entry and the nodes it stands for (T1.6)."""
    from graphify.exporters.base import COMMUNITY_COLORS

    payload = _payload(html_2k)
    legend = {entry["cid"]: entry for entry in payload["legend"]}
    node_color = {n["community"]: n["color"] for n in payload["nodes"]}
    for tile in payload["tiles"]:
        cid = tile["community"]
        expected = COMMUNITY_COLORS[cid % len(COMMUNITY_COLORS)]
        assert tile["color"] == expected
        assert legend[cid]["color"] == expected
        assert node_color[cid] == expected
        assert tile["label"] == legend[cid]["label"]


def test_level0_tile_ids_cannot_collide_with_real_node_ids(html_2k):
    payload = _payload(html_2k)
    prefix = payload["meta"]["semantic_zoom"]["tile_prefix"]
    node_ids = {n["id"] for n in payload["nodes"]}
    tile_ids = {t["id"] for t in payload["tiles"]}
    assert not (node_ids & tile_ids)
    assert all(t.startswith(prefix) for t in tile_ids)
    assert not any(nid.startswith(prefix) for nid in node_ids)


def test_tile_prefix_grows_until_it_is_unambiguous():
    """A graph that already uses the namespace must not silently overwrite a
    real node when its tile is added to the same graphology graph."""
    from graphify.exporters.webgl_html import TILE_ID_PREFIX

    assert _tile_prefix(["a", "b"]) == TILE_ID_PREFIX
    grown = _tile_prefix([TILE_ID_PREFIX + "0", "a"])
    assert grown != TILE_ID_PREFIX
    assert grown.endswith(TILE_ID_PREFIX)


def test_level0_tile_edges_aggregate_cross_community_edges(html_2k):
    """Level 0's edges are the old `html.py` meta-graph: one weighted edge per
    pair of communities that talk to each other, and none for pairs that
    don't."""
    payload = _payload(html_2k)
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


def test_level1_reveals_exactly_that_communitys_file_nodes(html_2k):
    """The payload has to let the renderer answer "which nodes belong to
    community C at level 1" from per-node fields alone — no lookup table, so
    T1.8 can chunk it per community."""
    payload = _payload(html_2k)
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


def test_every_file_keeps_a_representative_at_level_one(html_2k):
    """The invariant that makes level 1 a map rather than a lossy filter: no
    source file may be *entirely* demoted to level 2, or zooming to level 1
    would silently lose it.

    Note this is a whole-graph invariant, not a per-community one: clustering
    routinely puts a file's hub node in one community and some of its symbols in
    another (verified on the 2k fixture), because a symbol's edges point at what
    it calls, not at the file it lives in.
    """
    payload = _payload(html_2k)
    files_at_level1 = {
        n["source_file"] for n in payload["nodes"]
        if n["level"] == LEVEL_FILE and n["source_file"]
    }
    files_at_level2 = {
        n["source_file"] for n in payload["nodes"]
        if n["level"] == LEVEL_SYMBOL and n["source_file"]
    }
    assert files_at_level2 <= files_at_level1


def test_semantic_zoom_is_enabled_for_a_large_multi_community_graph(html_2k):
    payload = _payload(html_2k)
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
    # And search still runs over the full node list, not a level-filtered one.
    assert "DATA.nodes.filter(" in glue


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
    from graphify.exporters.html import MAX_NODES_FOR_VIZ

    n = MAX_NODES_FOR_VIZ + 1_000
    G, communities = _big_graph(n)
    out = tmp_path / "graph.html"
    # node_limit is accepted for drop-in compatibility and deliberately ignored.
    to_webgl_html(G, communities, str(out), node_limit=10, verbose=False)
    payload = _payload(out.read_text(encoding="utf-8"))
    assert len(payload["nodes"]) == n
    assert len(payload["edges"]) == n - 1


def test_legacy_exporter_is_untouched_and_still_functional(tmp_path):
    """`html.py` must stay importable, capped, and able to render."""
    from graphify.exporters.html import MAX_NODES_FOR_VIZ, to_html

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
# CLI wiring
# ---------------------------------------------------------------------------


def _run_export_html(monkeypatch, tmp_path, extra_argv):
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(FIXTURE_200.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys, "argv",
        ["graphify", "export", "html", "--graph", str(graph_path)] + extra_argv,
    )
    mainmod.main()
    return tmp_path / "graph.html"


def test_cli_export_html_defaults_to_the_webgl_renderer(monkeypatch, tmp_path):
    out = _run_export_html(monkeypatch, tmp_path, [])
    html = out.read_text(encoding="utf-8")
    assert "new Sigma(" in html
    assert "vis-network" not in html
    assert _payload(html)["meta"]["renderer"] == "sigma-v3"


def test_cli_legacy_viz_flag_selects_the_old_renderer(monkeypatch, tmp_path):
    out = _run_export_html(monkeypatch, tmp_path, ["--legacy-viz"])
    html = out.read_text(encoding="utf-8")
    assert "vis-network" in html
    assert "new Sigma(" not in html


def test_cli_no_viz_still_skips_rendering(monkeypatch, tmp_path):
    out = _run_export_html(monkeypatch, tmp_path, ["--no-viz"])
    assert not out.exists()


def test_module_exposes_to_webgl_html_through_export():
    import graphify
    from graphify.export import to_webgl_html as exported

    assert exported is webgl_html.to_webgl_html
    assert graphify.to_webgl_html is webgl_html.to_webgl_html
