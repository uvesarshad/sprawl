# "Why does this file exist" answer mode (launch audit F: "the moment the two
# halves — archaeology and documentation — become one product"). This module
# does no new extraction: it resolves a query to a node the same way `sprawl
# affected` does (sprawl.affected.resolve_seed), reads the why/gotchas/scars
# fields sprawl excavate + sprawl/distill.py already wrote onto that node, and
# joins them with a pointer into whatever `sprawl export module-docs` page
# already exists on disk for that file's directory.
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import networkx as nx

from sprawl.affected import resolve_seed
from sprawl.security import sanitize_label
from sprawl.wiki import _module_key

# Matches one row of index.md's "| Module | Files | With intent |" table,
# rendered by sprawl.wiki._module_index: "| [module](slug.md) | N | N |".
_MODULE_DOCS_ROW_RE = re.compile(r"^\|\s*\[(?P<module>.*?)\]\((?P<slug>[^)]+)\.md\)\s*\|")


@dataclass
class ModuleDocsPointer:
    """Where the current-state module-docs page for a file lives, if it exists."""

    module: str
    page_path: Path
    excerpt: str | None = None


@dataclass
class WhyAnswer:
    node_id: str
    label: str
    source_file: str
    why: str = ""
    summary: str = ""
    churn_score: float | None = None
    scar_count: int | None = None
    gotchas: list[str] = field(default_factory=list)
    scars: list[dict] = field(default_factory=list)
    deprecated: dict | None = None
    # None: no module-docs set generated at all, or nothing for this file's
    # module. Never raises — this is the graceful-degradation path.
    module_docs: ModuleDocsPointer | None = None

    @property
    def has_excavated_intent(self) -> bool:
        return bool(self.why or self.summary or self.gotchas or self.scars or self.deprecated)


def _extract_file_excerpt(page_path: Path, source_file: str) -> str | None:
    """Best-effort excerpt for *source_file* from an already-rendered module
    page: the "### `name`" why block under "## Why these files exist" when
    present (sprawl.wiki._build_module_sections), else the file's one-line
    "## What's in here" bullet. Returns None rather than raising if the page
    is missing, unreadable, or predates this file being tracked."""
    name = source_file.rsplit("/", 1)[-1]
    try:
        text = page_path.read_text(encoding="utf-8")
    except OSError:
        return None
    lines = text.splitlines()
    heading = f"### `{name}`"
    for idx, line in enumerate(lines):
        if line.strip() != heading:
            continue
        body: list[str] = []
        for nxt in lines[idx + 1:]:
            if nxt.startswith("## ") or nxt.startswith("### "):
                break
            stripped = nxt.strip()
            if stripped:
                body.append(stripped)
        if body:
            return " ".join(body)
    bullet_prefix = f"- **`{name}`**"
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(bullet_prefix):
            return stripped.lstrip("- ").strip()
    return None


def _find_module_docs_entry(source_file: str, module_docs_dir: Path) -> ModuleDocsPointer | None:
    """Look up *source_file*'s directory in an already-generated module-docs
    index.md (sprawl.wiki._module_index), reusing the slug that generation run
    actually resolved (including any collision-disambiguated slug) instead of
    re-deriving one, which could disagree with what is really on disk."""
    index_path = module_docs_dir / "index.md"
    try:
        text = index_path.read_text(encoding="utf-8")
    except OSError:
        return None
    module = _module_key(source_file)
    slug = None
    for line in text.splitlines():
        match = _MODULE_DOCS_ROW_RE.match(line)
        if match and match.group("module") == module:
            slug = match.group("slug")
            break
    if slug is None:
        return None
    page_path = module_docs_dir / f"{slug}.md"
    excerpt = _extract_file_excerpt(page_path, source_file) if page_path.exists() else None
    return ModuleDocsPointer(module=module, page_path=page_path, excerpt=excerpt)


def why(G: nx.Graph, query: str, *, out_dir: str | Path | None = None) -> WhyAnswer | None:
    """Resolve *query* to a node and assemble its "why does this exist" answer.

    Returns None when *query* does not resolve to a unique node — same
    resolver and same ambiguity contract as sprawl affected/resolve_seed.
    *out_dir* is the sprawl-out/ directory to look for module-docs/ under
    (module-docs missing or not yet generated degrades to module_docs=None,
    never an error).
    """
    node_id = resolve_seed(G, query)
    if node_id is None:
        return None
    data = G.nodes[node_id]
    source_file = str(data.get("source_file") or "")

    module_docs = None
    if out_dir is not None and source_file:
        module_docs = _find_module_docs_entry(source_file, Path(out_dir) / "module-docs")

    raw_deprecated = data.get("deprecated")
    deprecated = (
        dict(raw_deprecated)
        if isinstance(raw_deprecated, dict) and raw_deprecated.get("is")
        else None
    )
    scars = [dict(s) for s in (data.get("scars") or []) if isinstance(s, dict)]
    gotchas = [str(g).strip() for g in (data.get("gotchas") or []) if str(g).strip()]

    return WhyAnswer(
        node_id=str(node_id),
        label=str(data.get("label") or node_id),
        source_file=source_file,
        why=str(data.get("why") or "").strip(),
        summary=str(data.get("summary") or "").strip(),
        churn_score=data.get("churn_score"),
        scar_count=data.get("scar_count"),
        gotchas=gotchas,
        scars=scars,
        deprecated=deprecated,
        module_docs=module_docs,
    )


def _format_scar(scar: dict) -> str | None:
    desc = str(scar.get("desc") or "").strip()
    if not desc:
        return None
    sha = str(scar.get("commit") or "")[:9]
    pr = scar.get("pr")
    pr_repo = scar.get("pr_repo")
    cite_bits = []
    if sha:
        cite_bits.append(sha)
    if pr:
        cite_bits.append(f"PR #{pr}" + (f" in {pr_repo}" if pr_repo else ""))
    cite = f" ({', '.join(cite_bits)})" if cite_bits else ""
    return sanitize_label(f"{desc}{cite}")


def format_why(G: nx.Graph, query: str, *, out_dir: str | Path | None = None) -> str:
    """Plain-text rendering of `why()`, matching sprawl.affected.format_affected's
    "resolve inside, plain-English fallback for no match" convention. Every
    excavated (LLM-derived) field is passed through sanitize_label before
    concatenation, matching sprawl.ask.format_answer's discipline (F-010) —
    this text is read back by whatever agent ran the command."""
    answer = why(G, query, out_dir=out_dir)
    if answer is None:
        return f"No unique node match for {query}"

    lines = [f"Why does {sanitize_label(answer.source_file or answer.label)} exist?"]
    lines.append(f"Node: {sanitize_label(answer.label)} ({sanitize_label(answer.node_id)})")
    lines.append("")

    lines.append("-- History (excavated from git) --")
    if not answer.has_excavated_intent:
        lines.append(
            "No excavated history for this file yet. Run `sprawl excavate <path>` "
            "to recover intent from git history."
        )
    else:
        if answer.why:
            lines.append(f"Why: {sanitize_label(answer.why)}")
        elif answer.summary:
            lines.append(f"Summary: {sanitize_label(answer.summary)}")
        if answer.churn_score is not None or answer.scar_count is not None:
            churn = (
                f"{answer.churn_score:.2f}"
                if isinstance(answer.churn_score, (int, float))
                else "-"
            )
            lines.append(f"Churn score: {churn}   Scars: {answer.scar_count or 0}")
        if answer.gotchas:
            lines.append("Gotchas:")
            lines.extend(f"  - {sanitize_label(g)}" for g in answer.gotchas)
        if answer.scars:
            scar_lines = [_format_scar(s) for s in answer.scars]
            scar_lines = [s for s in scar_lines if s]
            if scar_lines:
                lines.append("Incident history:")
                lines.extend(f"  - {s}" for s in scar_lines)
        if answer.deprecated:
            replacement = str(answer.deprecated.get("replacement") or "").strip()
            since = str(answer.deprecated.get("since") or "").strip()
            detail = []
            if replacement:
                detail.append(f"use {replacement} instead")
            if since:
                detail.append(f"since {since}")
            suffix = f" ({'; '.join(detail)})" if detail else ""
            lines.append(sanitize_label(f"Deprecated{suffix}"))

    lines.append("")
    lines.append("-- Current documentation (module-docs) --")
    if answer.module_docs is None:
        lines.append(
            "No module-docs page generated yet for this file's directory. "
            "Run `sprawl export module-docs` to generate one."
        )
    else:
        lines.append(f"Module: {sanitize_label(answer.module_docs.module)}")
        lines.append(f"Page: {answer.module_docs.page_path}")
        if answer.module_docs.excerpt:
            lines.append(f"Excerpt: {sanitize_label(answer.module_docs.excerpt)}")
    return "\n".join(lines)


def why_to_dict(answer: WhyAnswer) -> dict:
    return {
        "node_id": answer.node_id,
        "label": answer.label,
        "source_file": answer.source_file,
        "why": answer.why,
        "summary": answer.summary,
        "churn_score": answer.churn_score,
        "scar_count": answer.scar_count,
        "gotchas": answer.gotchas,
        "scars": answer.scars,
        "deprecated": answer.deprecated,
        "module_docs": (
            {
                "module": answer.module_docs.module,
                "page_path": str(answer.module_docs.page_path),
                "excerpt": answer.module_docs.excerpt,
            }
            if answer.module_docs is not None
            else None
        ),
    }
