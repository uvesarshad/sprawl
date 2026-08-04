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
    SIGMA_BUNDLE,
    _safe_camera_ratio,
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
    assert set(payload) == {"meta", "nodes", "edges", "legend"}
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
