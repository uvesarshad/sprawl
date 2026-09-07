# Wiki export - Wikipedia-style markdown articles from the knowledge graph
# Generates an agent-crawlable wiki: index.md + one article per community + god node articles
from __future__ import annotations
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
import networkx as nx

from sprawl.build import edge_data


def _safe_filename(name: str) -> str:
    """Make a label safe for use as a filename across platforms.

    Substitutes characters that Windows reserves in filenames
    (< > : " / \\ | ? *) and strips trailing dots/spaces, also reserved.
    Falls back to 'unnamed' for empty results and caps length at 200
    chars to stay well under common filesystem limits.
    """
    import re
    s = name.replace("/", "-").replace(" ", "_").replace(":", "-")
    s = re.sub(r'[<>:"/\\|?*]', '_', s)
    s = s.strip('. ')
    return s[:200] if s else 'unnamed'


def _md_link(label: str, resolver: dict[str, str]) -> str:
    """Render a link to another wiki article as a portable relative markdown link.

    ``resolver`` maps an article's display label to the slug (filename stem) it
    was written under. When the label has an article, emit a standard
    ``[label](slug.md)`` link, URL-encoding the target so any spaces, parens, &
    or # in the slug survive every CommonMark renderer (GitHub, GitLab, VS Code
    preview, a plain browser) and Obsidian alike. The old ``[[label]]`` form
    only resolved inside Obsidian, because the on-disk filename differs from the
    label — _safe_filename turns spaces into underscores and substitutes
    reserved characters — so e.g. ``[[Domain Data Models]]`` pointed at a
    non-existent ``Domain Data Models.md`` everywhere else.

    Labels with no article — most node-level links, since only communities and
    god nodes get article files — render as plain text instead of a dead link
    that points nowhere even inside Obsidian.
    """
    text = label.replace("[", r"\[").replace("]", r"\]")
    slug = resolver.get(label)
    if slug is None:
        return text
    return f"[{text}]({quote(f'{slug}.md')})"


def _cross_community_links(G: nx.Graph, nodes: list[str], own_cid: int, labels: dict[int, str], node_community: dict[str, int]) -> list[tuple[str, int]]:
    """Return (community_label, edge_count) pairs for cross-community connections, sorted descending."""
    counts: dict[str, int] = Counter()
    for nid in nodes:
        for neighbor in G.neighbors(nid):
            ncid = node_community.get(neighbor)
            if ncid is not None and ncid != own_cid:
                counts[labels.get(ncid, f"Community {ncid}")] += 1
    return sorted(counts.items(), key=lambda x: -x[1])


def _community_article(
    G: nx.Graph,
    cid: int,
    nodes: list[str],
    label: str,
    labels: dict[int, str],
    cohesion: float | None,
    node_community: dict[str, int] | None = None,
    resolver: dict[str, str] | None = None,
) -> str:
    resolver = resolver or {}
    top_nodes = sorted(nodes, key=lambda n: G.degree(n), reverse=True)[:25]
    cross = _cross_community_links(G, nodes, cid, labels, node_community or {})

    # Edge confidence breakdown
    conf_counts: Counter = Counter()
    for nid in nodes:
        for neighbor in G.neighbors(nid):
            ed = edge_data(G, nid, neighbor)
            conf_counts[ed.get("confidence", "EXTRACTED")] += 1
    total_edges = sum(conf_counts.values()) or 1

    sources = sorted({G.nodes[n].get("source_file") or "" for n in nodes} - {""})

    lines: list[str] = []
    lines += [f"# {label}", ""]

    meta_parts = [f"{len(nodes)} nodes"]
    if cohesion is not None:
        meta_parts.append(f"cohesion {cohesion:.2f}")
    lines += [f"> {' · '.join(meta_parts)}", ""]

    lines += ["## Key Concepts", ""]
    for nid in top_nodes:
        d = G.nodes[nid]
        node_label = d.get("label", nid)
        src = d.get("source_file", "")
        degree = G.degree(nid)
        src_str = f" — `{src}`" if src else ""
        lines.append(f"- **{node_label}** ({degree} connections){src_str}")
    remaining = len(nodes) - len(top_nodes)
    if remaining > 0:
        lines.append(f"- *... and {remaining} more nodes in this community*")
    lines.append("")

    lines += ["## Relationships", ""]
    if cross:
        for other_label, count in cross[:12]:
            lines.append(f"- {_md_link(other_label, resolver)} ({count} shared connections)")
    else:
        lines.append("- No strong cross-community connections detected")
    lines.append("")

    if sources:
        lines += ["## Source Files", ""]
        for src in sources[:20]:
            lines.append(f"- `{src}`")
        lines.append("")

    lines += ["## Audit Trail", ""]
    for conf in ("EXTRACTED", "INFERRED", "AMBIGUOUS"):
        n = conf_counts.get(conf, 0)
        pct = round(n / total_edges * 100)
        lines.append(f"- {conf}: {n} ({pct}%)")
    lines.append("")

    lines += ["---", "", f"*Part of the sprawl knowledge wiki. See {_md_link('index', resolver)} to navigate.*"]
    return "\n".join(lines)


def _god_node_article(G: nx.Graph, nid: str, labels: dict[int, str], node_community: dict[str, int] | None = None, resolver: dict[str, str] | None = None) -> str:
    resolver = resolver or {}
    d = G.nodes[nid]
    node_label = d.get("label", nid)
    src = d.get("source_file", "")
    cid = (node_community or {}).get(nid)
    community_name = labels.get(cid, f"Community {cid}") if cid is not None else None

    lines: list[str] = []
    lines += [f"# {node_label}", ""]
    lines += [f"> God node · {G.degree(nid)} connections · `{src}`", ""]

    if community_name:
        lines += [f"**Community:** {_md_link(community_name, resolver)}", ""]

    # Group neighbors by relation type
    by_relation: dict[str, list[str]] = {}
    for neighbor in sorted(G.neighbors(nid), key=lambda n: G.degree(n), reverse=True):
        nd = G.nodes[neighbor]
        ed = edge_data(G, nid, neighbor)
        rel = ed.get("relation", "related")
        neighbor_label = nd.get("label", neighbor)
        conf = ed.get("confidence", "")
        conf_str = f" `{conf}`" if conf else ""
        by_relation.setdefault(rel, []).append(f"{_md_link(neighbor_label, resolver)}{conf_str}")

    lines += ["## Connections by Relation", ""]
    for rel, targets in sorted(by_relation.items()):
        lines.append(f"### {rel}")
        for t in targets[:20]:
            lines.append(f"- {t}")
        lines.append("")

    lines += ["---", "", f"*Part of the sprawl knowledge wiki. See {_md_link('index', resolver)} to navigate.*"]
    return "\n".join(lines)


def _index_md(
    communities: dict[int, list[str]],
    labels: dict[int, str],
    god_nodes_data: list[dict],
    total_nodes: int,
    total_edges: int,
    resolver: dict[str, str] | None = None,
) -> str:
    resolver = resolver or {}
    lines: list[str] = [
        "# Knowledge Graph Index",
        "",
        "> Auto-generated by sprawl. Start here — read community articles for context, then drill into god nodes for detail.",
        "",
        f"**{total_nodes} nodes · {total_edges} edges · {len(communities)} communities**",
        "",
        "---",
        "",
        "## Communities",
        "(sorted by size, largest first)",
        "",
    ]

    for cid, nodes in sorted(communities.items(), key=lambda x: -len(x[1])):
        label = labels.get(cid, f"Community {cid}")
        lines.append(f"- {_md_link(label, resolver)} — {len(nodes)} nodes")
    lines.append("")

    if god_nodes_data:
        lines += ["## God Nodes", "(most connected concepts — the load-bearing abstractions)", ""]
        for node in god_nodes_data:
            lines.append(f"- {_md_link(node['label'], resolver)} — {node['degree']} connections")
        lines.append("")

    lines += [
        "---",
        "",
        "*Generated by sprawl*",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Module overviews from excavated intent (PRD M5 / T5.3; upgraded for F4
# toward docs/plan/my-documentation-prompt.md's output conventions)
# ---------------------------------------------------------------------------
#
# The wiki above is organised the way the *graph* is — one article per detected
# community, one per god node. That is the right shape for an agent crawling
# for structure and the wrong shape for a human handed a `docs/` folder, which
# wants one page per directory in the order the source tree already has.
#
# These functions emit that second shape, and they read a different layer: the
# M2 intent fields (`summary`, `why`, `gotchas`, `scars`, `deprecated`) rather
# than degree and edge confidence. Directory in, one page out, plus an index —
# the "hand your client a generated docs folder" output of 5W §2.2.
#
# F4 adapted docs/plan/my-documentation-prompt.md's *output format and
# conventions* into these pages, without requiring an LLM or network access
# anywhere in this path (the prompt itself is written for one-off, human/LLM
# driven first-time doc generation on someone else's repo — this exporter
# stays deterministic and re-runnable): a `> Scope: ... Rendering context:
# ... Project tier: ... Last updated: ...` header per the spec's file format,
# real `AGENT NOTE:` / `AGENT SEE:` / `AGENT UPDATE:` tags, `## Update
# Triggers` / `## Related Docs` sections, a once-per-run project-tier
# heuristic, and 200-line page splits. See _assess_tier, _module_page, and
# _paginate below.


#: Intent fields a node must have at least one of to appear in a module page.
#: A node with none of them contributes nothing a reader could not get from
#: `ls`, so it is counted in the file total and not listed.
_INTENT_FIELDS = ("summary", "why", "gotchas", "scars", "deprecated")

#: Gotchas / scars listed per module page before the list is cut. Module pages
#: are meant to be read start to finish; an uncapped scar dump on a 60-commit
#: module is a changelog, not an overview.
_MAX_MODULE_GOTCHAS = 12
_MAX_MODULE_SCARS = 10

#: my-documentation-prompt.md's global rule 2: no generated file exceeds 200
#: lines; split into `-part1.md`/`-part2.md`/... at the boundary. The packer
#: (_paginate) targets a *content* budget below the hard cap, leaving room for
#: the per-part title/header/continuation-marker/footer overhead added back on
#: top in _module_page — see that function's own accounting.
_MAX_PAGE_LINES = 200
_PAGE_LINE_BUDGET = 168

#: AGENT SEE cross-references rendered per module page — a pointer to the
#: most-connected sibling modules, not an exhaustive dump.
_MAX_AGENT_SEE = 5


def _module_key(source_file: str) -> str:
    """The directory a file belongs to, or ``"(root)"``."""
    normalised = str(source_file or "").replace("\\", "/").strip("/")
    if "/" not in normalised:
        return "(root)"
    return normalised.rsplit("/", 1)[0]


def _best_node_per_file(G: nx.Graph) -> dict[str, dict]:
    """``{source_file: node attrs}``, richest node per file.

    The extractor emits more than one node per ``source_file`` (a file hub plus
    a ``*_rationale_N`` twin, plus one per symbol), and they can carry
    different subsets of the intent fields. Merging by "most intent fields,
    then shortest id" gives one stable row per file.
    """
    best: dict[str, tuple[tuple, dict]] = {}
    for node_id, data in G.nodes(data=True):
        source = str(data.get("source_file") or "")
        if not source:
            continue
        score = (
            sum(1 for key in _INTENT_FIELDS if data.get(key)),
            -len(str(node_id)),
        )
        current = best.get(source)
        if current is None or score > current[0]:
            best[source] = (score, dict(data))
    return {source: data for source, (_score, data) in best.items()}


# ---------------------------------------------------------------------------
# Project-tier heuristic (my-documentation-prompt.md STEP 0, adapted)
# ---------------------------------------------------------------------------

#: Directory segments that mark a path as test/fixture/vendored/example data
#: rather than real project source, for the tier heuristic only (module pages
#: are still generated for these directories as normal — this exclusion is
#: scoped to _assess_tier's signal scan). Beyond test/fixture names, this also
#: covers the common cross-ecosystem conventions for code that lives in the
#: repo but was not authored as part of the host project's own architecture:
#: vendored/third-party trees (vendor, vendored, third_party, node_modules)
#: and unprocessed/generated data dumps (raw) — see _is_test_or_fixture_path's
#: docstring for the concrete false positive this last one fixes.
_TEST_DIR_NAMES = {
    "test", "tests", "fixture", "fixtures", "__fixtures__", "spec", "specs",
    "vendor", "vendored", "third_party", "thirdparty", "node_modules", "raw",
}


def _is_test_or_fixture_path(path: str) -> bool:
    """True when *path* has a test/fixture/vendored/example-data directory segment.

    Test suites deliberately plant synthetic exemplars of every domain the
    tier heuristic below looks for (an ``auth.py`` fixture, a ``models.py``
    fixture, a ``sample_schema.sql``) to exercise the extractor across
    ecosystems. Counting those toward *this* project's own tier would make
    sprawl's own docs render classify itself SaaS-shaped off its own test
    fixtures — confirmed live: without this exclusion, sprawl's own graph
    trips a "views" match purely from
    ``tests/fixtures/xaml_viewmodel/Views/*.xaml`` (a WPF UI test fixture,
    not a route handler) and a "schema" match from
    ``tests/fixtures/sample_schema_qualified.sql`` (a SQL-parsing fixture,
    not a database this project owns).

    The same failure mode reaches beyond ``tests/``/``fixtures/``: this
    project's own ``worked/`` tree (tracked example output from running
    sprawl against other real repositories — see
    docs/architecture/folder-structure.md) embeds a raw, unprocessed copy of
    httpx's source at ``worked/httpx/raw/``, which happens to contain both an
    ``auth.py`` and a ``models.py`` in the same directory — exactly the
    two-category corroboration the tier-4 check requires, and enough on its
    own (independent of the ``sprawl/extractors/models.py`` false-positive
    case above) to trip TIER 4 for a plain CLI/library. ``worked/`` itself is
    a sprawl-specific directory name not worth hardcoding here, but the
    directory it embeds the foreign source *under* — ``raw`` — is a
    cross-ecosystem convention for "unprocessed/generated data, not authored
    application code" (a data-science repo's ``data/raw/``, a build
    pipeline's ``raw/`` output stage), so excluding it generalizes past this
    one repo. ``vendor``/``vendored``/``third_party``/``node_modules`` cover
    the more familiar case of an actual vendored dependency tree.
    """
    segments = str(path or "").replace("\\", "/").split("/")
    return any(seg.lower() in _TEST_DIR_NAMES for seg in segments)


_TIER4_SIGNALS: dict[str, re.Pattern] = {
    "auth": re.compile(r'(?:^|[/_.-])(auth|login|session|jwt|oauth)(?:[/_.-]|$)', re.I),
    "database/ORM": re.compile(r'(?:^|[/_.-])(models?|orm|schema|migrations?|database)(?:[/_.-]|$)', re.I),
    "payments": re.compile(r'(?:^|[/_.-])(stripe|payment|billing|paypal|checkout)(?:[/_.-]|$)', re.I),
    "background jobs/queue": re.compile(r'(?:^|[/_.-])(tasks?|worker|jobs?|celery|queue|sidekiq|bullmq)(?:[/_.-]|$)', re.I),
    "multi-environment config": re.compile(r'docker-compose\.(prod|production|staging|dev)\.|\.env\.(prod|production|staging)', re.I),
}

_TIER3_API_RE = re.compile(r'(?:^|[/_.-])(routes?|urls?|views?|handlers?|controllers?|api)(?:[/_.-]|$)', re.I)

_TIER2_FRONTEND_RE = re.compile(
    r'(?:^|/)(package\.json|next\.config\.\w+|nuxt\.config\.\w+|vite\.config\.\w+|svelte\.config\.\w+)$', re.I
)

_TIER_LABELS = {
    1: "TIER 1 - STATIC / SIMPLE",
    2: "TIER 2 - FRONTEND APP / SPA",
    3: "TIER 3 - FULL-STACK / API-DRIVEN",
    4: "TIER 4 - SAAS / PRODUCTION APP",
}

#: Driving-module back-references listed in index.md, capped for the same
#: reason _MAX_AGENT_SEE is.
_MAX_DRIVING_MODULES = 5


@dataclass
class TierAssessment:
    """Result of :func:`_assess_tier` — a whole-project, not per-module, call."""

    tier: int
    label: str
    rationale: str
    signals: list[str]  #: matched tier-4 category names, when tier is 4
    driving_modules: list[str]  #: module keys (see _module_key) that drove the call, capped


def _driving_modules(paths: list[str]) -> list[str]:
    seen: list[str] = []
    for p in paths:
        m = _module_key(p)
        if m not in seen:
            seen.append(m)
        if len(seen) >= _MAX_DRIVING_MODULES:
            break
    return seen


def _assess_tier(G: nx.Graph) -> TierAssessment:
    """Heuristic, deterministic, no-LLM project-tier classifier.

    docs/plan/my-documentation-prompt.md's STEP 0 asks a human or LLM to read
    the whole project and classify it TIER 1-4 before generating docs. This is
    the closest a non-LLM, no-network exporter can get to that judgment call:
    a filename/path-pattern sweep over every node's ``source_file`` (test and
    fixture paths excluded — see :func:`_is_test_or_fixture_path`). It runs
    ONCE per :func:`to_module_docs` call, not once per module — project tier
    is a whole-project concept — and the result is reported once, in
    ``index.md``, never repeated with its full rationale on every module page.

    Signals checked:

    * **tier 4 (SaaS/production)** — five categories: auth
      (auth/login/session/jwt/oauth), database/ORM
      (models/orm/schema/migrations/database), payments
      (stripe/payment/billing/paypal/checkout), background jobs
      (tasks/worker/jobs/celery/queue/sidekiq/bullmq), and multi-environment
      config (a ``docker-compose.prod.*``/``.env.production``-shaped
      filename). Tier 4 requires signals from **at least two** of those five
      categories, not just one — a single generic filename (a data
      ``models.py`` that is not actually an ORM model — this repo's own
      ``sprawl/extractors/models.py`` is exactly that case) is common enough
      alone that treating it as "this is a SaaS app" would be a false
      positive on sprawl itself.
    * **tier 3 (full-stack/API-driven)** — any API/route-handler-shaped path
      (routes/urls/views/handlers/controllers/api) with no tier-4 signal.
    * **tier 2 (frontend app/SPA)** — a frontend framework config file
      (package.json, next/nuxt/vite/svelte config) with no tier-3 or tier-4
      signal.
    * otherwise **tier 1 (static/simple)**.

    This is a heuristic, not authoritative. False *negatives* are expected and
    accepted (a real SaaS app with unconventional naming can still read as
    tier 1) — the design goal is avoiding false *positives* (a small CLI or
    library reading as tier 4), not perfect recall. Do not treat the returned
    tier as a verdict; it is a starting point for a human or an agent to
    confirm or correct.
    """
    tier4_hits: dict[str, list[str]] = {}
    tier3_hits: list[str] = []
    tier2_hits: list[str] = []

    for _node_id, data in G.nodes(data=True):
        source = str(data.get("source_file") or "")
        if not source or _is_test_or_fixture_path(source):
            continue
        for category, pattern in _TIER4_SIGNALS.items():
            if pattern.search(source):
                tier4_hits.setdefault(category, []).append(source)
        if _TIER3_API_RE.search(source):
            tier3_hits.append(source)
        if _TIER2_FRONTEND_RE.search(source):
            tier2_hits.append(source)

    if len(tier4_hits) >= 2:
        matched_paths = sorted({p for paths in tier4_hits.values() for p in paths})
        cats = ", ".join(sorted(tier4_hits))
        return TierAssessment(
            tier=4, label=_TIER_LABELS[4],
            rationale=f"multiple SaaS-shaped signals detected ({cats})",
            signals=sorted(tier4_hits), driving_modules=_driving_modules(matched_paths),
        )

    if tier3_hits:
        return TierAssessment(
            tier=3, label=_TIER_LABELS[3],
            rationale="API/route-handler-shaped path(s) detected, no corroborated "
                      "auth/database/payment/queue/multi-env signal",
            signals=["API/route-handler"], driving_modules=_driving_modules(tier3_hits),
        )

    if tier2_hits:
        return TierAssessment(
            tier=2, label=_TIER_LABELS[2],
            rationale="frontend framework config detected, no API/route-handler layer found",
            signals=["frontend framework config"], driving_modules=_driving_modules(tier2_hits),
        )

    weak = sorted(tier4_hits)
    extra = f"; one uncorroborated signal seen: {weak[0]}" if weak else ""
    return TierAssessment(
        tier=1, label=_TIER_LABELS[1],
        rationale="no corroborated auth/database/payment/queue/multi-env/API/frontend "
                  f"signal found in source_file paths{extra}",
        signals=weak, driving_modules=[],
    )


# ---------------------------------------------------------------------------
# Per-module rendering context, scope sentence, and cross-module references
# ---------------------------------------------------------------------------

_CLIENT_HINT_RE = re.compile(r'\.(jsx|tsx)$|(?:^|/)(client|components|pages)(?:/|$)', re.I)
_SERVER_HINT_RE = re.compile(r'(?:^|/)(server|api|routes|handlers|controllers)(?:/|$)', re.I)


def _module_rendering_context(rows: list[tuple[str, dict]]) -> str:
    """``Client`` | ``Server`` | ``Isomorphic`` | ``N/A``, from path shape alone.

    sprawl targets arbitrary codebases, most of which — including sprawl
    itself, a Python CLI with no client/server split — have no rendering
    context in the web-app sense at all. ``N/A`` is the correct, honest
    default, not a placeholder standing in for missing effort; this only
    fires when a directory's own file paths carry an actual framework-shaped
    naming signal, per the my-documentation-prompt.md convention of writing
    ``[PLACEHOLDER: ...]`` rather than guessing when no signal exists (here,
    the equivalent honest value is the literal ``N/A`` the spec itself lists
    as one of this field's four valid values).
    """
    paths = [p for p, _d in rows]
    has_client = any(_CLIENT_HINT_RE.search(p) for p in paths)
    has_server = any(_SERVER_HINT_RE.search(p) for p in paths)
    if has_client and has_server:
        return "Isomorphic"
    if has_client:
        return "Client"
    if has_server:
        return "Server"
    return "N/A"


def _module_scope_sentence(module: str, rows: list, documented: list) -> str:
    """One-sentence ``Scope:`` header value, derived from the existing count logic."""
    where = "the repository root" if module == "(root)" else f"`{module}/`"
    if not documented:
        return f"Source files at {where} — none excavated yet."
    return (
        f"Source files at {where} — {len(rows)} file(s), "
        f"{len(documented)} with intent recovered from git history."
    )


def _all_module_cross_links(G: nx.Graph) -> dict[str, Counter]:
    """``{module: Counter({other_module: shared_edge_count})}``, computed once.

    Backs the ``AGENT SEE`` / ``Related Docs`` cross-references — real graph
    edges between nodes whose ``source_file`` falls in different modules, not
    a guess. Computed in one O(nodes + edges) pass over the whole graph,
    independent of how many module pages end up getting rendered.
    """
    node_module: dict[str, str] = {}
    for node_id, data in G.nodes(data=True):
        source = str(data.get("source_file") or "")
        if source:
            node_module[node_id] = _module_key(source)
    result: dict[str, Counter] = {}
    for u, v in G.edges():
        mu = node_module.get(u)
        mv = node_module.get(v)
        if not mu or not mv or mu == mv:
            continue
        result.setdefault(mu, Counter())[mv] += 1
        result.setdefault(mv, Counter())[mu] += 1
    return result


# ---------------------------------------------------------------------------
# Page assembly + 200-line pagination
# ---------------------------------------------------------------------------


@dataclass
class _Section:
    """One ``## Heading`` worth of module-page content, pre-pagination."""

    heading: str
    intro: list[str]
    items: list[list[str]]
    #: True for a plain one-line-per-item bullet list ("What's in here",
    #: "Gotchas", "Incident history", "Deprecated", "Related Docs"): items
    #: render as a tight list, no blank line between them, matching the
    #: hand-written docs/ tree's own bullet-list convention. False (default)
    #: for multi-line items ("Why these files exist"'s "### `file`" blocks),
    #: which read better with a blank line between consecutive entries.
    tight: bool = False


def _flatten_chunks(sections: list[_Section]) -> list[tuple[bool, list[str]]]:
    """*sections* -> a flat list of ``(glue_to_next, lines)`` pagination chunks.

    A section with an intro but no items (``## Overview``, or the "nothing
    excavated yet" message) becomes one atomic chunk — never split. A section
    with items becomes a heading chunk glued to its first item (so a heading
    never lands alone at the bottom of a page with nothing under it), plus one
    chunk per remaining item, so a long bullet list can still split across
    parts at an item boundary — never mid-bullet, mid-why-blurb, or
    mid-heading. A ``tight`` section only appends the blank-line separator
    after its LAST item (a tight bullet list); other sections keep a blank
    line after every item, since those hold multi-line ``### `` blocks that
    read better spaced apart.
    """
    chunks: list[tuple[bool, list[str]]] = []
    for section in sections:
        if not section.intro and not section.items:
            continue
        if section.intro and not section.items:
            chunks.append((False, [section.heading, ""] + section.intro + [""]))
            continue
        heading_lines = [section.heading, ""] + (section.intro + [""] if section.intro else [])
        chunks.append((True, heading_lines))
        last = len(section.items) - 1
        for i, item in enumerate(section.items):
            trailer = [] if (section.tight and i != last) else [""]
            chunks.append((False, list(item) + trailer))
    return chunks


def _paginate(chunks: list[tuple[bool, list[str]]], budget: int = _PAGE_LINE_BUDGET) -> list[list[str]]:
    """Greedy line-budget packer over pagination chunks.

    Splits only *between* chunks, never inside one, so a bullet, a
    why-blurb, or a heading-plus-its-first-item always stays together on one
    page — the my-documentation-prompt.md rule ("split at the boundary, not
    mid-list") applied at the granularity this exporter actually has. A
    single chunk larger than *budget* on its own (a very long ``why`` blurb)
    still gets its own page rather than being torn apart.
    """
    pages: list[list[str]] = []
    current: list[str] = []
    current_len = 0
    i = 0
    while i < len(chunks):
        glue, lines = chunks[i]
        needed = len(lines)
        if glue and i + 1 < len(chunks):
            needed += len(chunks[i + 1][1])
        if current and current_len + needed > budget:
            pages.append(current)
            current = []
            current_len = 0
        current.extend(lines)
        current_len += len(lines)
        i += 1
    if current:
        pages.append(current)
    return pages or [[]]


def _module_header(
    module: str, *, tier: int, rendering_context: str, last_updated: str,
    rows: list, documented: list, part: int, total_parts: int,
) -> list[str]:
    """The spec's ``# Title`` + ``> Scope: ... Rendering context: ... Project
    tier: ... Last updated: ...`` block, repeated at the top of every part of
    a split page so each part is self-contained for a reader who lands on it
    directly."""
    scope = _module_scope_sentence(module, rows, documented)
    suffix = f" (part {part} of {total_parts})" if total_parts > 1 else ""
    lines = [f"# {module}{suffix}", ""]
    lines += [
        f"> Scope: {scope} Rendering context: {rendering_context} "
        f"Project tier: {tier} Last updated: {last_updated}",
        "",
    ]
    return lines


def _build_module_sections(module: str, rows: list, *, related: list[tuple[str, str, int]]) -> list[_Section]:
    """The page's content as an ordered list of :class:`_Section`, before pagination."""
    documented = [(path, data) for path, data in rows
                  if any(data.get(key) for key in _INTENT_FIELDS)]
    deprecated = [(p, d) for p, d in documented
                  if isinstance(d.get("deprecated"), dict) and d["deprecated"].get("is")]
    where = "The repository root" if module == "(root)" else f"`{module}/`"
    where_lower = "the repository root" if module == "(root)" else f"`{module}/`"

    sections: list[_Section] = []

    overview = [
        f"{where} has {len(rows)} file(s) tracked in the graph, {len(documented)} with "
        "intent recovered from git history via `sprawl excavate`. This page is "
        "generated by `sprawl export module-docs`, not hand-written."
    ]
    if deprecated:
        overview.append("⚠️ This module contains deprecated files — see **Deprecated** below.")
    sections.append(_Section("## Overview", overview, []))

    whats_in_here_intro: list[str] = []
    whats_in_here_items: list[list[str]] = []
    if documented:
        for path, data in documented:
            name = path.rsplit("/", 1)[-1]
            summary = str(data.get("summary") or "").strip()
            line = f"- **`{name}`** — {summary}" if summary else f"- **`{name}`**"
            whats_in_here_items.append([line])
    else:
        whats_in_here_intro = [
            "*No file in this directory has been excavated yet. Run "
            "`sprawl excavate <path>` to recover intent from git history.*"
        ]
    sections.append(_Section("## What's in here", whats_in_here_intro, whats_in_here_items, tight=True))

    why_items = []
    for path, data in documented:
        why = str(data.get("why") or "").strip()
        if why:
            why_items.append([f"### `{path.rsplit('/', 1)[-1]}`", "", why])
    if why_items:
        sections.append(_Section("## Why these files exist", [], why_items))

    gotcha_rows: list[tuple[str, str]] = []
    for path, data in documented:
        name = path.rsplit("/", 1)[-1]
        for item in data.get("gotchas") or ():
            text = str(item).strip()
            if text:
                gotcha_rows.append((name, text))
    if gotcha_rows:
        # AGENT NOTE: every gotcha is a non-obvious constraint an editing
        # agent must respect, so each one is tagged with the literal
        # AGENT NOTE: prefix per docs/plan/my-documentation-prompt.md's
        # annotation system — not just a plain bullet.
        items = [[f"- AGENT NOTE: **`{name}`** — {text}"] for name, text in gotcha_rows[:_MAX_MODULE_GOTCHAS]]
        if len(gotcha_rows) > _MAX_MODULE_GOTCHAS:
            items.append([f"- *… and {len(gotcha_rows) - _MAX_MODULE_GOTCHAS} more*"])
        sections.append(_Section(
            "## Gotchas",
            ["Non-obvious behaviour a maintainer would otherwise be bitten by."],
            items,
            tight=True,
        ))

    scar_rows: list[tuple[str, str, str]] = []
    for path, data in documented:
        name = path.rsplit("/", 1)[-1]
        for scar in data.get("scars") or ():
            if not isinstance(scar, dict):
                continue
            desc = str(scar.get("desc") or "").strip()
            if not desc:
                continue
            sha = str(scar.get("commit") or "")[:9]
            scar_rows.append((name, desc, sha))
    if scar_rows:
        items = []
        for name, desc, sha in scar_rows[:_MAX_MODULE_SCARS]:
            citation = f" (`{sha}`)" if sha else ""
            items.append([f"- **`{name}`** — {desc}{citation}"])
        if len(scar_rows) > _MAX_MODULE_SCARS:
            items.append([f"- *… and {len(scar_rows) - _MAX_MODULE_SCARS} more*"])
        sections.append(_Section(
            "## Incident history",
            ["Bugs, reverts and defensive changes this module has been through. "
             "Each is cited to the commit it came from."],
            items,
            tight=True,
        ))

    if deprecated:
        # AGENT NOTE: a deprecated file is exactly the kind of non-obvious
        # constraint (don't build new work on this) the tag exists for.
        items = []
        for path, data in deprecated:
            dep = data["deprecated"]
            replacement = str(dep.get("replacement") or "").strip()
            since = str(dep.get("since") or "").strip()
            detail = []
            if replacement:
                detail.append(f"use {replacement} instead")
            if since:
                detail.append(f"since {since}")
            suffix = f" — {'; '.join(detail)}" if detail else ""
            items.append([f"- AGENT NOTE: **`{path.rsplit('/', 1)[-1]}`**{suffix}"])
        sections.append(_Section("## Deprecated", [], items, tight=True))

    sections.append(_Section(
        "## Update Triggers",
        [f"AGENT UPDATE: this page is generated, not hand-maintained — re-run "
         f"`sprawl export module-docs` after any change under {where_lower} "
         "rather than editing this file directly."],
        [],
    ))

    if related:
        items = [[f"- AGENT SEE: [{name}]({quote(f'{slug}.md')}) — {count} shared graph reference(s)"]
                  for name, slug, count in related]
        sections.append(_Section("## Related Docs", [], items, tight=True))

    return sections


def _module_page(
    module: str, rows: list[tuple[str, dict]], *, slug: str, tier: int,
    last_updated: str, related: list[tuple[str, str, int]],
) -> list[str]:
    """Render one directory's overview page(s).

    Returns a list of complete file bodies: one entry when the page fits
    under 200 lines, more when :func:`_paginate` had to split it. The caller
    (:func:`to_module_docs`) decides filenames — a bare ``{slug}.md`` for a
    single page, ``{slug}-part1.md``/``{slug}-part2.md``/... for a split one.
    """
    rendering_context = _module_rendering_context(rows)
    documented = [(path, data) for path, data in rows
                  if any(data.get(key) for key in _INTENT_FIELDS)]
    sections = _build_module_sections(module, rows, related=related)
    body_pages = _paginate(_flatten_chunks(sections))
    total = len(body_pages)

    footer = ["---", "", "*Generated by `sprawl export module-docs`.*"]

    out: list[str] = []
    for i, body in enumerate(body_pages):
        lines = _module_header(
            module, tier=tier, rendering_context=rendering_context,
            last_updated=last_updated, rows=rows, documented=documented,
            part=i + 1, total_parts=total,
        )
        if i > 0:
            lines += [f"> Continued from `{slug}-part{i}.md`.", ""]
        lines += body
        if i < total - 1:
            # my-documentation-prompt.md's split rule: "At the split point,
            # add: AGENT SEE: <name>-part2.md" — this is that line.
            lines += [f"AGENT SEE: {slug}-part{i + 2}.md — continued", ""]
        else:
            lines += footer
        out.append("\n".join(lines))
    return out


def _module_index(
    pages: list[tuple[str, str, int, int]],
    tier_assessment: TierAssessment,
    driving_slugs: list[tuple[str, str | None]],
) -> str:
    """``pages`` is ``(module, entry_slug, file_count, documented_count)``,
    where ``entry_slug`` is the file that actually exists on disk — ``slug``
    for a single-page module, ``slug-part1`` for one that had to split.
    """
    total_files = sum(item[2] for item in pages)
    total_documented = sum(item[3] for item in pages)
    lines = [
        "# Module overviews",
        "",
        "> Generated by sprawl from git history and excavated intent. "
        f"{len(pages)} module(s), {total_files} file(s), "
        f"{total_documented} with recovered intent.",
        "",
        f"**Project tier: {tier_assessment.tier} — {tier_assessment.label}** "
        f"({tier_assessment.rationale})",
    ]
    for name, slug in driving_slugs:
        if slug:
            lines.append(f"AGENT SEE: [{name}]({quote(f'{slug}.md')}) — flagged a tier signal")
        else:
            lines.append(f"AGENT SEE: `{name}` — flagged a tier signal (not itself a documented page)")
    lines += [
        "",
        "This is a heuristic classification (`_assess_tier` in `sprawl/wiki.py`), "
        "not authoritative — a starting point to confirm or correct, not a verdict.",
        "",
        "## How these pages stay current",
        "",
        "Every page in this set, including this index, is fully auto-regenerated "
        "from the graph — there is no hand-maintained decision tree for them, "
        "unlike docs/maintenance.md's rules for the project's own docs/ tree. "
        "If a directory's files change, re-run `sprawl export module-docs` to "
        "bring these pages back in sync; do not hand-edit a page here, a rerun "
        "overwrites it.",
        "",
        "| Module | Files | With intent |",
        "| --- | ---: | ---: |",
    ]
    for module, entry_slug, files, documented in pages:
        lines.append(f"| [{module}]({quote(f'{entry_slug}.md')}) | {files} | {documented} |")
    lines += [
        "",
        "---",
        "",
        "*Each page is one directory: what the files are for, why they exist, "
        "the gotchas they carry, and the incidents in their history.*",
    ]
    return "\n".join(lines)


def to_module_docs(
    G: nx.Graph,
    output_dir: str | Path,
    *,
    min_files: int = 1,
    include_undocumented: bool = False,
    now: datetime | None = None,
) -> int:
    """Write one ``docs/``-style overview per source directory. Returns the count.

    Writes ``index.md`` plus ``<module>.md`` for each directory that has at
    least *min_files* files in the graph. ``include_undocumented`` keeps
    directories where nothing has been excavated (useful for seeing the shape
    of a repo before running ``sprawl excavate``); by default they are
    skipped, so an un-excavated graph produces an index that honestly says so
    rather than a hundred empty pages.

    Each page follows docs/plan/my-documentation-prompt.md's file-format
    conventions (F4): a ``Scope``/``Rendering context``/``Project tier``/
    ``Last updated`` header, real ``AGENT NOTE:``/``AGENT SEE:``/
    ``AGENT UPDATE:`` tags, and ``## Update Triggers``/``## Related Docs``
    sections. *now* pins ``Last updated`` for reproducible tests, matching the
    ``now``-parameter convention :func:`sprawl.exporters.biography.build_biography`
    uses (default: the real current UTC date). Project tier is a whole-project
    heuristic (:func:`_assess_tier`) computed once and reported in ``index.md``,
    not repeated with its rationale on every page. A page over 200 lines
    splits into ``<slug>-part1.md``, ``<slug>-part2.md``, ...; ``index.md``
    always links to the first part.

    Unlike :func:`to_wiki`, this does **not** clear the output directory. A
    module doc set is something a user commits next to their own docs, and
    silently deleting neighbouring ``.md`` files there would be hostile.
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    reference = now or datetime.now(timezone.utc)
    last_updated = reference.strftime("%Y-%m-%d")
    tier_assessment = _assess_tier(G)

    by_module: dict[str, list[tuple[str, dict]]] = {}
    for source, data in _best_node_per_file(G).items():
        by_module.setdefault(_module_key(source), []).append((source, data))

    # Pass 1: which modules actually get a page (same filter as before), in
    # the same deterministic (sorted) order slugs have always been assigned
    # in.
    included: list[tuple[str, list[tuple[str, dict]]]] = []
    for module in sorted(by_module):
        rows = sorted(by_module[module], key=lambda item: item[0])
        if len(rows) < min_files:
            continue
        documented = sum(1 for _p, d in rows if any(d.get(key) for key in _INTENT_FIELDS))
        if not documented and not include_undocumented:
            continue
        included.append((module, rows))

    # Pass 2: assign every included module's slug up front (mirrors to_wiki's
    # two-pass slug-then-render structure) so Related Docs / AGENT SEE
    # cross-references can link to a sibling module before that sibling's own
    # page has been rendered.
    used: set[str] = set()
    module_slug: dict[str, str] = {}
    for module, _rows in included:
        slug = _safe_filename(module.replace("/", "."))
        base, n = slug, 2
        while slug.lower() in used:
            slug = f"{base}_{n}"
            n += 1
        used.add(slug.lower())
        module_slug[module] = slug

    cross_links = _all_module_cross_links(G)

    def _related_for(module: str, target_entry_slug: dict[str, str]) -> list[tuple[str, str, int]]:
        counts = [(other, count) for other, count in cross_links.get(module, Counter()).most_common()
                  if other in module_slug][:_MAX_AGENT_SEE]
        return [(other, target_entry_slug[other], count) for other, count in counts]

    # Pass 3 (dry run): a Related Docs item's *link text* depends on whether
    # its target module ended up split (`slug` vs `slug-part1`), but its
    # *line count* does not — one bullet either way. So a module's own part
    # count can be decided using bare-slug placeholder links, entirely
    # independent of any other module's real split status, and re-pagination
    # in the real pass below is guaranteed to agree with this dry run.
    provisional_entry_slug: dict[str, str] = {}
    for module, rows in included:
        slug = module_slug[module]
        bodies = _module_page(module, rows, slug=slug, tier=tier_assessment.tier,
                               last_updated=last_updated, related=_related_for(module, module_slug))
        provisional_entry_slug[module] = slug if len(bodies) == 1 else f"{slug}-part1"

    pages: list[tuple[str, str, int, int]] = []
    written = 0
    for module, rows in included:
        documented = sum(1 for _p, d in rows if any(d.get(key) for key in _INTENT_FIELDS))
        slug = module_slug[module]

        bodies = _module_page(module, rows, slug=slug, tier=tier_assessment.tier,
                               last_updated=last_updated,
                               related=_related_for(module, provisional_entry_slug))
        if len(bodies) == 1:
            (out / f"{slug}.md").write_text(bodies[0], encoding="utf-8")
            entry_slug = slug
        else:
            for i, body in enumerate(bodies):
                (out / f"{slug}-part{i + 1}.md").write_text(body, encoding="utf-8")
            entry_slug = f"{slug}-part1"
        assert entry_slug == provisional_entry_slug[module], (
            "module-docs pagination diverged between the dry run and the real "
            f"render for {module!r} — Related Docs link text must never change a "
            "page's own line count"
        )
        pages.append((module, entry_slug, len(rows), documented))
        written += 1

    driving_slugs = [(m, module_slug.get(m)) for m in tier_assessment.driving_modules]
    (out / "index.md").write_text(_module_index(pages, tier_assessment, driving_slugs), encoding="utf-8")
    return written


def to_wiki(
    G: nx.Graph,
    communities: dict[int, list[str]],
    output_dir: str | Path,
    community_labels: dict[int, str] | None = None,
    cohesion: dict[int, float] | None = None,
    god_nodes_data: list[dict] | None = None,
) -> int:
    """Generate a Wikipedia-style wiki from the graph.

    Writes:
      - index.md            — agent entry point, catalog of all articles
      - <CommunityName>.md  — one article per community
      - <GodNodeLabel>.md   — one article per god node

    Returns the number of articles written (excluding index.md).
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    if not communities:
        raise ValueError(
            "communities dict is empty — refusing to clear wiki/. "
            "Run `sprawl extract .` or `sprawl cluster-only .` first."
        )

    # Filter stale node IDs that exist in communities but not in G.
    # Analysis JSON can drift from the graph after dedup / re-extract / update.
    # NetworkX 3.x returns DegreeView({}) for missing nodes instead of raising,
    # which crashes sorted() with TypeError; G.neighbors()/G.nodes[] also raise.
    import sys as _sys
    _g_nodes = set(G.nodes)
    _orig_total = sum(len(ns) for ns in communities.values())
    communities = {cid: [n for n in nodes if n in _g_nodes] for cid, nodes in communities.items()}
    communities = {cid: nodes for cid, nodes in communities.items() if nodes}
    _kept_total = sum(len(ns) for ns in communities.values())
    if _kept_total < _orig_total:
        print(
            f"wiki: dropped {_orig_total - _kept_total} stale node ID(s) not in graph "
            f"({len(communities)} communities remaining)",
            file=_sys.stderr,
        )

    if not communities:
        raise ValueError(
            "all community node IDs are stale — none exist in the graph. "
            "Re-run `sprawl extract .` to regenerate .sprawl_analysis.json."
        )

    # Clear stale .md files from previous runs to prevent orphan accumulation.
    # Community labels are LLM-generated (per skill.md Step 5) and non-deterministic
    # across runs — the same conceptual community may be named differently each time
    # (e.g. "AutoAgent Skills" → "AutoAgent Methodology"), leaving the previous file
    # as an orphan. Since to_wiki() owns wiki/ entirely (always writes the full set),
    # it can safely clear .md files at the start of each call.
    for old_article in out.glob("*.md"):
        old_article.unlink()

    labels = community_labels or {cid: f"Community {cid}" for cid in communities}
    cohesion = cohesion or {}
    god_nodes_data = god_nodes_data or []

    # Build node->community lookup once; node attrs never carry community (it lives in
    # the communities dict), so _cross_community_links and _god_node_article need this.
    node_community: dict[str, int] = {n: cid for cid, nodes in communities.items() for n in nodes}

    count = 0
    used_slugs: set[str] = set()

    def _unique_slug(base: str) -> str:
        # Fold case in the collision check: two labels differing only by case
        # (e.g. "Parser" vs "parser") resolve to one path on case-insensitive
        # filesystems (macOS/APFS, Windows/NTFS), so they must dedup against each
        # other while still emitting the original-case filename.
        slug = base
        n = 2
        while slug.lower() in used_slugs:
            slug = f"{base}_{n}"
            n += 1
        used_slugs.add(slug.lower())
        return slug

    # First pass: assign every article its slug before rendering any body, so the
    # bodies can link to one another. A link's target is the on-disk filename (the
    # slug), which differs from the label — _safe_filename turns spaces into
    # underscores and substitutes reserved chars, and a slug may pick up a numeric
    # suffix from collision dedup — so the final slug must be known up front.
    # resolver maps display label -> slug; labels with no article are absent, so
    # _md_link renders them as plain text. Communities are slugged before god nodes
    # (and setdefault keeps the first), preserving the filename-assignment order
    # the case-collision dedup relies on.
    resolver: dict[str, str] = {"index": "index"}

    community_slugs: dict[int, str] = {}
    for cid in communities:
        label = labels.get(cid, f"Community {cid}")
        slug = _unique_slug(_safe_filename(label))
        community_slugs[cid] = slug
        resolver.setdefault(label, slug)

    god_articles: list[tuple[str, str]] = []  # (node_id, slug)
    for node_data in god_nodes_data:
        nid = node_data.get("id")
        if nid and nid in G:
            slug = _unique_slug(_safe_filename(node_data['label']))
            god_articles.append((nid, slug))
            resolver.setdefault(node_data['label'], slug)

    # Second pass: render and write each article with the full resolver in hand.
    for cid, nodes in communities.items():
        label = labels.get(cid, f"Community {cid}")
        article = _community_article(G, cid, nodes, label, labels, cohesion.get(cid), node_community, resolver)
        (out / f"{community_slugs[cid]}.md").write_text(article, encoding="utf-8")
        count += 1

    for nid, slug in god_articles:
        article = _god_node_article(G, nid, labels, node_community, resolver)
        (out / f"{slug}.md").write_text(article, encoding="utf-8")
        count += 1

    # Index
    (out / "index.md").write_text(
        _index_md(communities, labels, god_nodes_data, G.number_of_nodes(), G.number_of_edges(), resolver),
        encoding="utf-8",
    )

    return count
