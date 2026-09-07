"""sprawl-out/index.html — the front door linking every generated artifact.

A2 (docs/plan/26-09-07-audit-launch.md, P1): ``sprawl-out/`` can hold a
biography, a WebGL/Sigma.js map, module-docs, a wiki, and a callflow export,
but nothing used to link them together — a newcomer had no single page
saying "start here, then read these". :func:`build_index` scans a
``sprawl-out/``-shaped directory for whichever of those artifacts actually
exist on disk (checked at generation time, not assumed) and writes one
self-contained HTML page: a real link for anything found, and a "not
generated yet — run `<command>`" hint for anything missing. It also renders
:func:`sprawl.querylog.usage_summary`'s local lookup/token-savings numbers
directly on the page, labeled as estimates per that module's own convention.

No external resource of any kind — inline CSS only, matching every other
generated HTML artifact in this codebase (see
:func:`sprawl.exporters.biography.to_html`'s own self-contained-HTML
convention, docs/overview.md's "Styling/UI approach" note: sprawl has no
themed application surface, so this is a plain generated document, not a
themed page).
"""
from __future__ import annotations

import html as _html
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sprawl.querylog import UsageSummary, usage_summary

MAX_TEXT_CHARS = 400


def _esc(value: object, limit: int = MAX_TEXT_CHARS) -> str:
    text = str(value) if value is not None else ""
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return _html.escape(text, quote=True)


@dataclass
class Artifact:
    """One row on the front door: an export format sprawl can produce.

    ``links`` holds every real ``(label, relative_href)`` pair found on disk
    for this artifact — usually one, occasionally more (a biography can have
    both an HTML and a Markdown render sitting side by side). Empty when
    nothing was found, in which case the page shows ``hint`` instead of a
    dead link.
    """

    key: str
    title: str
    description: str
    hint: str
    links: list[tuple[str, str]] = field(default_factory=list)

    @property
    def found(self) -> bool:
        return bool(self.links)


def _find_biography(out: Path) -> list[tuple[str, str]]:
    links = []
    html_path = out / "BIOGRAPHY.html"
    md_path = out / "BIOGRAPHY.md"
    if html_path.is_file():
        links.append(("BIOGRAPHY.html", "BIOGRAPHY.html"))
    if md_path.is_file():
        links.append(("BIOGRAPHY.md", "BIOGRAPHY.md"))
    return links


def _find_webgl_map(out: Path) -> list[tuple[str, str]]:
    path = out / "graph.html"
    return [("graph.html", "graph.html")] if path.is_file() else []


def _find_module_docs(out: Path) -> list[tuple[str, str]]:
    path = out / "module-docs" / "index.md"
    return [("module-docs/index.md", "module-docs/index.md")] if path.is_file() else []


def _find_wiki(out: Path) -> list[tuple[str, str]]:
    path = out / "wiki" / "index.md"
    return [("wiki/index.md", "wiki/index.md")] if path.is_file() else []


def _find_callflow(out: Path) -> list[tuple[str, str]]:
    if not out.is_dir():
        return []
    # T5.3/callflow_html.write_callflow_html's default output filename is
    # derived from the project name (`<project>-callflow.html`), not fixed —
    # so this is a glob, not a single existence check. Sorted for a stable
    # render across re-runs when more than one happens to be present.
    return [(p.name, p.name) for p in sorted(out.glob("*-callflow.html")) if p.is_file()]


def discover_artifacts(out_dir: str | Path) -> list[Artifact]:
    """What of sprawl's human-facing export formats exists in *out_dir* right now."""
    out = Path(out_dir)
    return [
        Artifact(
            key="biography",
            title="Biography",
            description=(
                "A long-form history of the codebase: oldest surviving code, "
                "the most-scarred files and their incidents, the graveyard of "
                "deleted code, the load-bearing hack nobody's removed, and the "
                "eras of the project."
            ),
            hint="sprawl biography .",
            links=_find_biography(out),
        ),
        Artifact(
            key="webgl-map",
            title="Interactive graph (WebGL map)",
            description=(
                "A zoomable Sigma.js view of every node and edge in the graph, "
                "colour-coded by region — the same map that seeds a biography's "
                "hero region map."
            ),
            hint="sprawl export html",
            links=_find_webgl_map(out),
        ),
        Artifact(
            key="module-docs",
            title="Module docs",
            description=(
                "One overview page per source directory — what's in it, why "
                "those files exist, gotchas, and incident history — built from "
                "excavated intent, describing what the code does today."
            ),
            hint="sprawl export module-docs",
            links=_find_module_docs(out),
        ),
        Artifact(
            key="wiki",
            title="Wiki",
            description=(
                "A fuller, community-aware, cross-linked wiki over the graph's "
                "clustered regions."
            ),
            hint="sprawl export wiki",
            links=_find_wiki(out),
        ),
        Artifact(
            key="callflow",
            title="Callflow export",
            description=(
                "A Mermaid-based architecture / call-flow diagram, grouped into "
                "sections."
            ),
            hint="sprawl export callflow-html",
            links=_find_callflow(out),
        ),
    ]


def _artifact_card_html(a: Artifact) -> str:
    if a.found:
        link_html = " · ".join(
            f'<a href="{_esc(href)}">{_esc(label)}</a>' for label, href in a.links
        )
        status = f'<p class="links">{link_html}</p>'
        card_class = "card found"
    else:
        status = (
            f'<p class="missing">Not generated yet — run <code>{_esc(a.hint)}</code></p>'
        )
        card_class = "card missing"
    return (
        f'<li class="{card_class}"><h3>{_esc(a.title)}</h3>'
        f'<p class="desc">{_esc(a.description, 500)}</p>'
        f"{status}</li>"
    )


def _usage_html(usage: UsageSummary) -> str:
    if not usage.enabled:
        return (
            '<div class="usage off"><h2>Usage</h2>'
            "<p>Query logging is disabled (the default), so there is nothing "
            "to summarise yet. Enable it with "
            "<code>SPRAWL_QUERY_LOG_ENABLE=1</code> or "
            "<code>SPRAWL_QUERY_LOG=&lt;path&gt;</code>, then re-run "
            "<code>sprawl index</code>. See docs/modules/memory.md.</p></div>"
        )
    if usage.total_lookups == 0:
        return (
            '<div class="usage empty"><h2>Usage</h2>'
            f"<p>Logging is on ({_esc(usage.log_path)}) but nothing has been "
            "logged yet.</p></div>"
        )
    by_kind = "".join(
        f"<li>{_esc(kind)}: {count:,}</li>" for kind, count in sorted(usage.by_kind.items())
    )
    saved = (
        f"<p>Estimated tokens to read the touched files in full: "
        f"~{usage.tokens_full_files_estimate:,} "
        f"(from {usage.tokens_saved_sample_count} of those lookups where sprawl "
        "knows which files were touched)</p>"
        f"<p>Estimated savings: ~{usage.tokens_saved_estimate:,} tokens</p>"
        if usage.tokens_saved_sample_count
        else "<p>No lookups yet where sprawl knows which files were touched "
        "(currently tracked for <code>ask</code> / MCP <code>ask</code> "
        "lookups).</p>"
    )
    return (
        '<div class="usage"><h2>Usage</h2>'
        f"<p>Lookups logged: {usage.total_lookups:,}</p>"
        f"<ul class=\"bykind\">{by_kind}</ul>"
        f"<p>Estimated tokens returned by sprawl: "
        f"~{usage.tokens_returned_estimate:,} "
        f"(from {usage.tokens_returned_sample_count} lookup(s) with a recorded "
        "response)</p>"
        f"{saved}"
        "<p class=\"caption\">All numbers above are rough chars/4 estimates "
        "computed locally from the query log; nothing is sent anywhere. See "
        "<code>sprawl usage</code> for the same numbers on the command "
        "line.</p></div>"
    )


def build_index(
    out_dir: str | Path,
    *,
    project_name: str | None = None,
    now: datetime | None = None,
    usage: UsageSummary | None = None,
) -> str:
    """Render the front-door page as one self-contained HTML document.

    *out_dir* is scanned for whichever artifacts actually exist right now —
    nothing here is assumed or hardcoded as present. *usage* lets a caller
    (mainly tests) inject a :class:`~sprawl.querylog.UsageSummary` instead of
    reading the real query log; omitted, this calls
    :func:`sprawl.querylog.usage_summary` itself.
    """
    out = Path(out_dir)
    if project_name is None:
        # Mirrors callflow_html.infer_project_name's fallback: sprawl-out/'s
        # own parent directory name, when out_dir looks like the conventional
        # "<project>/sprawl-out" shape.
        resolved = out.resolve()
        project_name = resolved.parent.name if resolved.name else resolved.name
        project_name = project_name or "this project"
    generated_at = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M UTC")
    artifacts = discover_artifacts(out)
    usage_summary_obj = usage if usage is not None else usage_summary()

    cards = "".join(_artifact_card_html(a) for a in artifacts)
    found_count = sum(1 for a in artifacts if a.found)

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{_esc(project_name, 120)} — sprawl-out</title>
<style>
  :root {{
    --bg: #0f0f1a; --panel: #171727; --text: #e0e0e0; --muted: #9a9ab0;
    --line: #2a2a40; --accent: #7aa2f7; --good: #59a14f; --warn: #9a9ab0;
  }}
  @media (prefers-color-scheme: light) {{
    :root {{
      --bg: #f7f7fb; --panel: #ffffff; --text: #1b1b2a; --muted: #5b5b73;
      --line: #dcdce8; --accent: #3355bb; --good: #2f7d3a; --warn: #5b5b73;
    }}
  }}
  * {{ box-sizing: border-box; }}
  body {{
    background: var(--bg); color: var(--text); margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    line-height: 1.55;
  }}
  main {{ max-width: 860px; margin: 0 auto; padding: 48px 24px 80px; }}
  h1 {{ font-size: 1.9rem; margin: 0 0 4px; }}
  h2 {{ font-size: 1.2rem; margin: 40px 0 12px; border-top: 1px solid var(--line); padding-top: 24px; }}
  h3 {{ font-size: 1.05rem; margin: 0 0 6px; }}
  p {{ margin: 0 0 8px; }}
  .kicker {{ color: var(--muted); margin: 0 0 18px; }}
  .meta {{ color: var(--muted); font-size: 0.9rem; }}
  a {{ color: var(--accent); }}
  code {{ background: var(--panel); border: 1px solid var(--line); border-radius: 4px; padding: 1px 5px; font-size: 0.9em; }}
  ul.cards {{ list-style: none; margin: 0; padding: 0; display: grid; gap: 14px; }}
  li.card {{
    background: var(--panel); border: 1px solid var(--line); border-radius: 10px;
    padding: 16px 18px;
  }}
  li.card.found {{ border-left: 3px solid var(--good); }}
  li.card.missing {{ border-left: 3px solid var(--line); }}
  .desc {{ color: var(--muted); font-size: 0.92rem; }}
  .links a {{ font-weight: 600; }}
  .missing {{ color: var(--muted); font-size: 0.9rem; }}
  .usage {{ background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 16px 18px; }}
  .usage ul.bykind {{ margin: 4px 0 10px; padding-left: 20px; }}
  .caption {{ color: var(--muted); font-size: 0.85rem; }}
  footer {{ margin-top: 48px; color: var(--muted); font-size: 0.85rem; border-top: 1px solid var(--line); padding-top: 16px; }}
</style>
</head>
<main>
<h1>{_esc(project_name, 120)}</h1>
<p class="kicker">Generated documentation, indexed — {found_count} of {len(artifacts)} artifacts found</p>
<p class="meta">Generated {_esc(generated_at)} by <code>sprawl index</code></p>

<h2>Generated docs</h2>
<ul class="cards">{cards}</ul>

{_usage_html(usage_summary_obj)}

<footer>
This page lists what sprawl has generated into <code>{_esc(str(out))}</code> so
far. Re-run <code>sprawl index</code> after generating a new artifact to pick
it up.
</footer>
</main>
</html>
"""


def write_index_html(
    out_dir: str | Path,
    *,
    project_name: str | None = None,
    now: datetime | None = None,
    usage: UsageSummary | None = None,
) -> Path:
    """Build and write ``<out_dir>/index.html``. Returns the path written."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    text = build_index(out, project_name=project_name, now=now, usage=usage)
    target = out / "index.html"
    target.write_text(text, encoding="utf-8")
    return target
