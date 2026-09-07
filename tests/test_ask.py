"""Tests for sprawl.ask — answer-first retrieval (T3.1–T3.4).

The centrepiece is :func:`_button_tsx_graph`, a synthetic reproduction of the
failure this module exists to kill. The real incident (5W §2.2) was: "how does
workflow execution work?" returned 224 BFS nodes in which the actual workflow
engine was interleaved with `button.tsx` / `dialog.tsx` / `badge.tsx` — UI
components that were in the output for one reason only, that they neighbour a
node whose *label* matched a query word. The fixture reproduces exactly that
shape (a label-matching seed wired to three topically-unrelated UI nodes, plus
the real engine deliberately left graph-*distant* so traversal cannot reach it)
and the tests assert the ranking inverts it.

Everything here is offline. Synthesis is exercised through an injected ``call``
callable rather than a live backend, because what needs testing is what this
module does *to* a model's answer — expand only the markers it was given, drop
the ones it invented, enforce the word cap, and fall back to the extractive
answer when nothing survives — none of which needs a model, and all of which
needs adversarial answers a real model will not produce on demand.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import networkx as nx
import pytest

from sprawl import ask as ask_mod
from sprawl.ask import (
    ADJACENCY_ONLY_PENALTY,
    DOC_SIMILARITY_THRESHOLD,
    MAX_ANSWER_WORDS,
    MAX_CONTEXT_TOKENS,
    Answer,
    ask,
    assemble_context,
    dedupe_by_citation,
    estimate_tokens,
    find_doc_answer,
    format_answer,
    gather_candidates,
    limit_words,
    question_terms,
    rank_candidates,
    tokenize,
)

REPO_ROOT = Path(__file__).resolve().parent.parent

WORKFLOW_QUESTION = "how does workflow execution work"


# ── fixtures ─────────────────────────────────────────────────────────────────


def _graph(nodes: list[dict], edges: list[tuple[str, str, str]] | None = None) -> nx.Graph:
    G = nx.Graph()
    for node in nodes:
        data = dict(node)
        G.add_node(data.pop("id"), **data)
    for src, tgt, relation in edges or []:
        G.add_edge(src, tgt, relation=relation, confidence="EXTRACTED", weight=1.0)
    return G


def _button_tsx_graph() -> nx.Graph:
    """The 5W §2.2 failure mode, in miniature.

    ``workflow_registry`` is the label match a query seeds on. Wired to it are
    three UI components with nothing to do with workflow execution — the
    ``button.tsx`` class of noise. ``engine`` is the node that actually answers
    the question and it is **disconnected from everything**, so no amount of
    traversal reaches it: it can only be found by matching its excavated intent
    text, which is what T3.1's lexical pass exists to do.
    """
    nodes = [
        {
            "id": "workflow_registry",
            "label": "workflowRegistry",
            "file_type": "code",
            "source_file": "src/workflow/registry.ts",
            "source_location": "L1",
            "community": 1,
        },
        {
            "id": "button",
            "label": "Button",
            "file_type": "code",
            "source_file": "src/components/ui/button.tsx",
            "source_location": "L1",
            "community": 1,
            "summary": "Rounded primary button with icon and loading states.",
        },
        {
            "id": "dialog",
            "label": "Dialog",
            "file_type": "code",
            "source_file": "src/components/ui/dialog.tsx",
            "source_location": "L1",
            "community": 1,
            "summary": "Modal dialog primitive built on Radix.",
        },
        {
            "id": "badge",
            "label": "Badge",
            "file_type": "code",
            "source_file": "src/components/ui/badge.tsx",
            "source_location": "L1",
            "community": 1,
        },
        {
            "id": "engine",
            "label": "runWorkflow()",
            "file_type": "code",
            "source_file": "src/lib/engine.ts",
            "source_location": "L42",
            "community": 7,
            "summary": "Runs a workflow to completion by walking the node registry and dispatching each step.",
            "why": "Workflow execution used to be inlined in the API route, so retries and resume pointers had nowhere to live.",
            "gotchas": ["Execution resumes from the stored resume pointer, not from the first node."],
        },
    ]
    edges = [
        ("workflow_registry", "button", "references"),
        ("workflow_registry", "dialog", "references"),
        ("workflow_registry", "badge", "references"),
        ("button", "dialog", "references"),
    ]
    return _graph(nodes, edges)


def _ranked(G: nx.Graph, question: str = WORKFLOW_QUESTION):
    return rank_candidates(G, question, gather_candidates(G, question))


def _by_id(ranked, node_id: str):
    for node in ranked:
        if node.node_id == node_id:
            return node
    raise AssertionError(f"{node_id!r} not in ranking: {[n.node_id for n in ranked]}")


# ── tokenisation ─────────────────────────────────────────────────────────────


def test_tokenize_splits_snake_case_into_searchable_parts():
    tokens = tokenize("webgl_html.py")
    assert "webgl_html" in tokens and "webgl" in tokens and "html" in tokens


def test_tokenize_splits_camel_case():
    tokens = tokenize("computeLayout")
    assert "computelayout" in tokens and "compute" in tokens and "layout" in tokens


def test_question_terms_drop_stopwords_but_keep_content():
    terms = question_terms(WORKFLOW_QUESTION)
    assert "workflow" in terms and "execution" in terms
    assert "how" not in terms and "does" not in terms


def test_question_terms_are_deduplicated_in_order():
    terms = question_terms("workflow workflow execution")
    assert terms.count("workflow") == 1
    assert terms.index("workflow") < terms.index("execution")


def test_estimate_tokens_is_monotonic_and_nonzero():
    assert estimate_tokens("") == 0
    small = estimate_tokens("a short line of text")
    large = estimate_tokens("a short line of text " * 50)
    assert 0 < small < large


# ── candidate retrieval (T3.1) ───────────────────────────────────────────────


def test_intent_text_makes_a_graph_distant_node_a_candidate():
    """The engine has no edges at all; only the lexical/intent pass can find it."""
    G = _button_tsx_graph()
    candidates = gather_candidates(G, WORKFLOW_QUESTION)
    assert "engine" in candidates
    assert ask_mod.VIA_INTENT in candidates["engine"].via
    assert ask_mod.VIA_GRAPH not in candidates["engine"].via


def test_graph_adjacent_ui_nodes_are_still_retrieved_just_not_promoted():
    """Retrieval is not where the noise is removed — ranking is. `ask` must see
    everything `query` saw, or it could only be better by being blinder."""
    G = _button_tsx_graph()
    candidates = gather_candidates(G, WORKFLOW_QUESTION)
    assert "badge" in candidates
    assert candidates["badge"].via == {ask_mod.VIA_GRAPH}


def test_candidate_pool_is_capped():
    nodes = [
        {
            "id": f"n{i}",
            "label": f"workflow helper {i}",
            "file_type": "code",
            "source_file": f"src/w{i}.ts",
            "source_location": "L1",
            "community": i % 5,
        }
        for i in range(900)
    ]
    G = _graph(nodes)
    candidates = gather_candidates(G, WORKFLOW_QUESTION, max_candidates=50)
    assert len(candidates) == 50


# ── ranking (T3.2) — the button.tsx failure mode ─────────────────────────────


def test_topically_relevant_graph_distant_node_outranks_graph_adjacent_noise():
    """The regression this module exists for.

    `engine` is unreachable by traversal but is *about* the question.
    `button`/`dialog`/`badge` are one hop from the label match and are about
    nothing of the sort. The old path ranked by traversal and printed all four.
    """
    ranked = _ranked(_button_tsx_graph())
    order = [node.node_id for node in ranked]
    assert order[0] == "engine", order
    for noise in ("button", "dialog", "badge"):
        assert order.index("engine") < order.index(noise), order


def test_adjacency_only_nodes_with_no_topical_overlap_are_demoted():
    ranked = _ranked(_button_tsx_graph())
    badge = _by_id(ranked, "badge")
    assert badge.demoted is True
    assert badge.topical == 0.0
    engine = _by_id(ranked, "engine")
    assert engine.demoted is False
    # Not merely ordered below — an order of magnitude below.
    assert badge.score < engine.score * 0.1


def test_demotion_is_the_penalty_and_nothing_else_moves_the_node():
    """The demoted score is exactly the undemoted score times the penalty, so
    the mechanism is auditable rather than an emergent property of tuning."""
    G = _button_tsx_graph()
    candidates = gather_candidates(G, WORKFLOW_QUESTION)
    demoted = _by_id(rank_candidates(G, WORKFLOW_QUESTION, candidates), "badge")
    # Same node, but reached lexically as well — the demotion no longer applies.
    candidates["badge"].via.add(ask_mod.VIA_LEXICAL)
    undemoted = _by_id(rank_candidates(G, WORKFLOW_QUESTION, candidates), "badge")
    assert undemoted.demoted is False
    assert demoted.score == pytest.approx(undemoted.score * ADJACENCY_ONLY_PENALTY)


def test_community_coherence_never_rescues_a_topical_mismatch():
    """`button`/`dialog`/`badge` share community 1 with the label-matching seed.
    Community coherence must not let that community vote itself relevant."""
    ranked = _ranked(_button_tsx_graph())
    # The seed (`workflow_registry`) is genuinely on topic and does get the
    # bonus. What must not happen is the bonus leaking to the three nodes that
    # share its community and nothing else.
    assert _by_id(ranked, "workflow_registry").coherence is True
    for noise in ("button", "dialog", "badge"):
        assert _by_id(ranked, noise).coherence is False
    assert all(not node.coherence for node in ranked if node.demoted)


def test_community_coherence_does_boost_an_on_topic_sibling():
    """The secondary signal still works where it is legitimate: two nodes in one
    community, both above the topical floor, corroborate each other."""
    nodes = [
        {
            "id": "engine",
            "label": "runWorkflow()",
            "file_type": "code",
            "source_file": "src/lib/engine.ts",
            "source_location": "L42",
            "community": 7,
            "summary": "Runs a workflow execution to completion.",
        },
        {
            "id": "steps",
            "label": "workflowSteps",
            "file_type": "code",
            "source_file": "src/lib/steps.ts",
            "source_location": "L10",
            "community": 7,
            "summary": "Workflow execution step table.",
        },
    ]
    ranked = rank_candidates(
        _graph(nodes), WORKFLOW_QUESTION, gather_candidates(_graph(nodes), WORKFLOW_QUESTION)
    )
    assert all(node.coherence for node in ranked)


def test_intent_fields_boost_a_node_over_an_otherwise_identical_one():
    nodes = [
        {
            "id": "bare",
            "label": "workflow execution",
            "file_type": "code",
            "source_file": "src/a.ts",
            "source_location": "L1",
            "community": 1,
        },
        {
            "id": "excavated",
            "label": "workflow execution",
            "file_type": "code",
            "source_file": "src/b.ts",
            "source_location": "L1",
            "community": 1,
            "why": "Split out when the inline version could not be resumed.",
        },
    ]
    G = _graph(nodes)
    # Identical provenance on both, so the only difference the ranker can see is
    # the intent field (seed selection is `query`'s business, not this test's).
    candidates = {
        "bare": ask_mod.Candidate("bare", {ask_mod.VIA_LEXICAL}),
        "excavated": ask_mod.Candidate("excavated", {ask_mod.VIA_LEXICAL}),
    }
    ranked = rank_candidates(G, WORKFLOW_QUESTION, candidates)
    assert ranked[0].node_id == "excavated"
    assert ranked[0].intent_boost > ranked[1].intent_boost


def test_ranking_is_deterministic_across_runs():
    G = _button_tsx_graph()
    first = [n.node_id for n in _ranked(G)]
    second = [n.node_id for n in rank_candidates(G, WORKFLOW_QUESTION, gather_candidates(G, WORKFLOW_QUESTION))]
    assert first == second


def test_empty_graph_answers_without_raising():
    answer = ask(nx.Graph(), WORKFLOW_QUESTION, use_llm=False)
    assert answer.mode == ask_mod.MODE_EMPTY
    assert answer.answer
    assert answer.citations == []


# ── docs-verbatim-first (T3.3) ───────────────────────────────────────────────


DOC_BODY = """\
## Workflow execution

Workflow execution starts in `src/lib/engine.ts`. The node registry maps each
step type to a handler, and the trigger dispatcher decides which workflow to
start. The legacy engine in `src/lib/legacy-engine.ts` is deprecated and only
runs for workflows created before the migration. Execution resumes from a stored
resume pointer, so a crashed run restarts at the step it failed on rather than
from the beginning.

## Something else entirely

Unrelated prose about billing.
"""


def _doc_graph(tmp_path: Path) -> nx.Graph:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "overview.md").write_text(DOC_BODY, encoding="utf-8")
    nodes = [
        {
            "id": "doc_overview",
            "label": "Workflow execution",
            "file_type": "document",
            "source_file": "docs/overview.md",
            "source_location": None,
            "community": 0,
        },
        {
            "id": "engine",
            "label": "runWorkflow()",
            "file_type": "code",
            "source_file": "src/lib/engine.ts",
            "source_location": "L42",
            "community": 7,
            "summary": "Runs a workflow execution to completion.",
        },
    ]
    return _graph(nodes)


def test_doc_node_covering_the_question_is_surfaced_first(tmp_path):
    G = _doc_graph(tmp_path)
    answer = ask(G, WORKFLOW_QUESTION, repo_root=tmp_path, use_llm=False)
    assert answer.mode == ask_mod.MODE_DOC_VERBATIM
    assert answer.doc is not None
    assert answer.doc.source_file == "docs/overview.md"
    assert "resume pointer" in answer.doc.text
    rendered = format_answer(answer)
    assert rendered.startswith("From docs/overview.md:L1 — Workflow execution")
    # The doc excerpt precedes the graph synthesis, not the reverse (D6).
    assert rendered.index("Workflow execution starts") < rendered.index("Supplementary")


def test_doc_excerpt_stops_at_the_next_heading(tmp_path):
    G = _doc_graph(tmp_path)
    answer = ask(G, WORKFLOW_QUESTION, repo_root=tmp_path, use_llm=False)
    assert "Unrelated prose about billing" not in answer.doc.text


def test_doc_that_does_not_cover_the_question_is_not_promoted(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "billing.md").write_text("## Billing\n\nInvoices and proration rules.\n", encoding="utf-8")
    nodes = [
        {
            "id": "doc_billing",
            "label": "Billing",
            "file_type": "document",
            "source_file": "docs/billing.md",
            "source_location": None,
            "community": 0,
        },
        {
            "id": "engine",
            "label": "runWorkflow()",
            "file_type": "code",
            "source_file": "src/lib/engine.ts",
            "source_location": "L42",
            "community": 7,
            "summary": "Runs a workflow execution to completion.",
        },
    ]
    answer = ask(_graph(nodes), WORKFLOW_QUESTION, repo_root=tmp_path, use_llm=False)
    assert answer.doc is None
    assert answer.mode == ask_mod.MODE_EXTRACTIVE


def test_docs_first_can_be_switched_off(tmp_path):
    G = _doc_graph(tmp_path)
    answer = ask(G, WORKFLOW_QUESTION, repo_root=tmp_path, use_llm=False, docs_first=False)
    assert answer.doc is None


def test_doc_lookup_refuses_paths_outside_the_repo_root(tmp_path):
    """`source_file` is graph data. A graph is a file a user can be handed."""
    outside = tmp_path.parent / "outside-secret.md"
    outside.write_text(DOC_BODY, encoding="utf-8")
    root = tmp_path / "project"
    root.mkdir()
    nodes = [
        {
            "id": "escape",
            "label": "Workflow execution",
            "file_type": "document",
            "source_file": "../outside-secret.md",
            "source_location": None,
            "community": 0,
        }
    ]
    G = _graph(nodes)
    ranked = _ranked(G)
    assert find_doc_answer(ranked, WORKFLOW_QUESTION, root, ask_mod.corpus_for(G)) is None


def test_doc_similarity_threshold_is_measured_on_the_section_not_the_heading(tmp_path):
    """A heading rarely contains the question's words even when the paragraph
    under it answers it completely, which is why the section text is read."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "overview.md").write_text(
        "## Runtime\n\nWorkflow execution walks the node registry and dispatches each step.\n",
        encoding="utf-8",
    )
    (docs / "overview.md").rename(docs / "workflow-notes.md")
    nodes = [
        {
            "id": "doc_overview",
            "label": "Runtime",
            "file_type": "document",
            "source_file": "docs/workflow-notes.md",
            "source_location": None,
            "community": 0,
        }
    ]
    G = _graph(nodes)
    ranked = _ranked(G)
    # The heading "Runtime" shares nothing with the question (the node is a
    # candidate only because its path says "workflow")...
    assert _by_id(ranked, "doc_overview").topical < DOC_SIMILARITY_THRESHOLD
    # ...but the section under it does, and that is what the threshold sees.
    excerpt = find_doc_answer(ranked, WORKFLOW_QUESTION, tmp_path, ask_mod.corpus_for(G))
    assert excerpt is not None and excerpt.similarity >= DOC_SIMILARITY_THRESHOLD


def test_a_long_section_cannot_win_on_vocabulary_it_merely_contains(tmp_path):
    """Coverage rises with length, so a long section eventually contains every
    word. Scoring the *excerpt that will be returned* is what stops a sprawling
    section from outranking the passage that answers the question — found on
    real data, where a 5W "WHO" section beat every code node."""
    docs = tmp_path / "docs"
    docs.mkdir()
    filler = "\n\n".join(
        f"Paragraph {i} about org charts and staffing and roadmaps." for i in range(40)
    )
    (docs / "sprawling.md").write_text(
        "## Everything\n\nWorkflow planning notes.\n\n"
        + filler
        + "\n\nAnd separately, execution of unrelated batch jobs.\n",
        encoding="utf-8",
    )
    nodes = [
        {
            "id": "doc_sprawl",
            "label": "Everything",
            "file_type": "document",
            "source_file": "docs/sprawling.md",
            "source_location": "L1",
            "community": 0,
        }
    ]
    G = _graph(nodes)
    excerpt = find_doc_answer(_ranked(G), WORKFLOW_QUESTION, tmp_path, ask_mod.corpus_for(G))
    # "workflow" and "execution" both appear in the section, thousands of
    # characters apart. No 1400-char window holds both, so nothing qualifies.
    assert excerpt is None


def test_a_paragraph_with_no_blank_lines_is_scored_in_returnable_slices(tmp_path):
    """The unit scored must be the unit returned, even inside one paragraph.

    A CHANGELOG release section is a bullet list with no blank line in it — one
    "paragraph" of many kilobytes. The window loop admits its first block
    whatever its size, and the excerpt is clipped to ``MAX_DOC_EXCERPT_CHARS``
    afterwards, so before the split an oversized paragraph was scored on all of
    its text and shown as its opening 1400 characters. Measured on this repo:
    "what does the `--cargo` flag on `sprawl extract` do" scored release 0.8.38
    at coverage 0.92 on the strength of a `--cargo` bullet 4 KB into it, and
    printed unrelated bullets about `calls`-edge direction.
    """
    docs = tmp_path / "docs"
    docs.mkdir()
    noise = "\n".join(
        f"- Fix: unrelated change number {i} to the packaging shim and its cache key."
        for i in range(40)
    )
    (docs / "changelog.md").write_text(
        "## 1.2.3\n\n"
        + noise
        + "\n- Feat: workflow execution now resumes from a stored resume pointer.\n",
        encoding="utf-8",
    )
    nodes = [
        {
            "id": "doc_changelog",
            "label": "1.2.3",
            "file_type": "document",
            "source_file": "docs/changelog.md",
            "source_location": "L1",
            "community": 0,
        }
    ]
    G = _graph(nodes)
    excerpt = find_doc_answer(
        _ranked(G), WORKFLOW_QUESTION, tmp_path, ask_mod.corpus_for(G), graph=G
    )
    assert excerpt is not None
    # The excerpt is the bullet that earned the score, not the top of the file.
    assert "workflow execution now resumes" in excerpt.text
    assert len(excerpt.text) <= ask_mod.MAX_DOC_EXCERPT_CHARS
    # And it was not clipped into existence: what was scored is what is shown.
    assert "[...]" not in excerpt.text


def test_an_oversized_block_is_split_rather_than_clipped_after_scoring():
    """Unit test of the split itself, independent of any file on disk."""
    lines = [f"- bullet {i} " + "x" * 60 for i in range(60)]
    blocks = ask_mod._paragraph_blocks(lines, 0, len(lines), [False] * len(lines))
    assert len(blocks) > 1
    assert all(len(b.raw) <= ask_mod.MAX_DOC_EXCERPT_CHARS for b in blocks)
    # Every line survives exactly once, in order: splitting must not drop text.
    assert [line for b in blocks for line in b.raw.splitlines()] == lines


def _support_tier_graph(tmp_path):
    """A corpus where each question term has the same document frequency.

    Coverage is IDF-weighted, so a synthetic graph with two nodes gives the
    words it does *not* contain all of the weight. Five terms at equal weight,
    two of them in the doc passage, puts the passage at 0.4 — between the two
    thresholds, which is the case under test.
    """
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "overview.md").write_text(DOC_BODY, encoding="utf-8")
    nodes = [
        {
            "id": "doc_overview",
            "label": "Workflow execution",
            "file_type": "document",
            "source_file": "docs/overview.md",
            "source_location": "L1",
            "community": 0,
        },
        {
            "id": "engine",
            "label": "runWorkflow()",
            "file_type": "code",
            "source_file": "src/lib/engine.ts",
            "source_location": "L42",
            "community": 7,
            "summary": "Runs a workflow execution to completion.",
        },
    ]
    for i in (1, 2):
        nodes.append(
            {
                "id": f"billing{i}",
                "label": f"billingModule{i}",
                "file_type": "code",
                "source_file": f"src/billing/{i}.ts",
                "source_location": "L1",
                "community": 3,
                "summary": "Invoices and proration.",
            }
        )
    return _graph(nodes)


SUPPORT_QUESTION = "workflow execution billing invoices proration"


def test_a_doc_below_the_lead_threshold_still_reaches_the_answer_as_evidence(tmp_path):
    """The second tier: cited as evidence, never quoted as the headline.

    Coverage is not comparable across questions — the rarest words in a long
    question are the asker's own rhetoric, which no passage can contain — so a
    single gate either buries genuine hand-written answers (measured on this
    repo: README's "`ask` vs `query`" section, the highest-relevance passage in
    the tree for the question it describes by name, reaches only 0.361) or
    promotes passages that merely share nouns. The headline stays conservative;
    the prose still reaches the synthesiser.
    """
    G = _support_tier_graph(tmp_path)
    excerpt = find_doc_answer(
        _ranked(G, SUPPORT_QUESTION),
        SUPPORT_QUESTION,
        tmp_path,
        ask_mod.corpus_for(G),
        threshold=ask_mod.DOC_SUPPORT_THRESHOLD,
        graph=G,
    )
    assert excerpt is not None
    assert ask_mod.DOC_SUPPORT_THRESHOLD <= excerpt.similarity < DOC_SIMILARITY_THRESHOLD

    seen: list[str] = []

    def _call(prompt: str) -> str:
        seen.append(prompt)
        return "The resume pointer is documented [C1]."

    answer = ask(G, SUPPORT_QUESTION, repo_root=tmp_path, call=_call)
    assert answer.doc is None  # not the headline
    assert answer.supporting_doc is not None  # but in the evidence
    assert answer.supporting_doc.source_file == "docs/overview.md"
    assert "resume pointer" in seen[0]
    assert "docs/overview.md:L1" in answer.citations
    rendered = format_answer(answer)
    assert not rendered.startswith("From docs/overview.md")


def test_the_supporting_doc_block_is_skipped_on_the_extractive_path(tmp_path):
    """`--no-llm` writes the nodes' own sentences and never reads the doc block,
    so charging the budget for one would only cost a node."""
    G = _support_tier_graph(tmp_path)
    answer = ask(G, SUPPORT_QUESTION, repo_root=tmp_path, use_llm=False)
    assert answer.doc is None
    assert answer.supporting_doc is None
    assert answer.mode == ask_mod.MODE_EXTRACTIVE


def test_coverage_gates_the_docs_but_relevance_ranks_them(tmp_path):
    """Two docs cover the question equally; the denser one wins. Ranking by
    coverage instead is a real bug: three planning docs tied at 0.524 on the
    igraph question and the longest — the one that never discussed the choice —
    was returned."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "passing-mention.md").write_text(
        "## Roadmap\n\n"
        + "Scheduling, billing, notifications, imports, exports, and reporting. " * 12
        + "\nWorkflow execution is one of the areas on the list.\n",
        encoding="utf-8",
    )
    (docs / "the-answer.md").write_text(
        "## Workflow execution\n\n"
        "Workflow execution walks the node registry. Each workflow step is "
        "dispatched by the execution engine, and execution resumes from the "
        "stored pointer when a workflow is retried.\n",
        encoding="utf-8",
    )
    nodes = [
        {"id": "doc_roadmap", "label": "Roadmap", "file_type": "document",
         "source_file": "docs/passing-mention.md", "source_location": "L1", "community": 0},
        {"id": "doc_answer", "label": "Workflow execution", "file_type": "document",
         "source_file": "docs/the-answer.md", "source_location": "L1", "community": 0},
    ]
    G = _graph(nodes)
    excerpt = find_doc_answer(_ranked(G), WORKFLOW_QUESTION, tmp_path, ask_mod.corpus_for(G))
    assert excerpt is not None
    assert excerpt.source_file == "docs/the-answer.md"


def test_a_matching_heading_outweighs_raw_term_frequency(tmp_path):
    """A heading is the author's own statement of what the passage is about.
    Without weighting it, montrai's "Landmines" section — which names
    `workflow-execution.service` three times — beat the section actually titled
    "Workflow Execution Path"."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "landmines.md").write_text(
        "## Landmines\n\n"
        "Do not delete workflow-execution.service or workflow-execution.model; the "
        "legacy workflow execution path is the only live executor.\n",
        encoding="utf-8",
    )
    (docs / "path.md").write_text(
        "## Workflow Execution Path\n\n"
        "The route handler creates a record, the engine walks the registry, and "
        "each step publishes an event.\n",
        encoding="utf-8",
    )
    nodes = [
        {"id": "doc_landmines", "label": "Landmines", "file_type": "document",
         "source_file": "docs/landmines.md", "source_location": "L1", "community": 0},
        {"id": "doc_path", "label": "Workflow Execution Path", "file_type": "document",
         "source_file": "docs/path.md", "source_location": "L1", "community": 0},
    ]
    G = _graph(nodes)
    excerpt = find_doc_answer(_ranked(G), WORKFLOW_QUESTION, tmp_path, ask_mod.corpus_for(G))
    assert excerpt is not None
    assert excerpt.source_file == "docs/path.md"


def test_a_cross_reference_line_cannot_outrank_the_passage_it_points_at(tmp_path):
    """Equal coverage goes to the fuller passage. Preferring the shorter one
    returned montrai's "AGENT SEE: … — Detailed workflow execution path." instead
    of the ten-step walkthrough three lines above it."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "canvas.md").write_text(
        "## Execution Flow\n\n"
        "1. The route handler creates a workflow execution record.\n"
        "2. The engine processes each node via the registry.\n"
        "3. Each step publishes a workflow execution event.\n\n"
        "SEE ALSO: data-flow.md — detailed workflow execution path.\n",
        encoding="utf-8",
    )
    nodes = [
        {
            "id": "doc_canvas",
            "label": "Execution Flow",
            "file_type": "document",
            "source_file": "docs/canvas.md",
            "source_location": "L1",
            "community": 0,
        }
    ]
    G = _graph(nodes)
    excerpt = find_doc_answer(_ranked(G), WORKFLOW_QUESTION, tmp_path, ask_mod.corpus_for(G))
    assert excerpt is not None
    assert "1. The route handler" in excerpt.text
    assert not excerpt.text.startswith("SEE ALSO")


def test_a_code_fence_does_not_vote_on_whether_a_doc_covers_the_question(tmp_path):
    """D6 defers to hand-written *prose*. This repo's README lists the excavate
    flags in a fence, and the comments in it scored as documentation "covering"
    how excavation works."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "cli.md").write_text(
        "## Commands\n\n"
        "```bash\n"
        "run --workflow --execution   # start a workflow execution\n"
        "```\n",
        encoding="utf-8",
    )
    nodes = [
        {
            "id": "doc_cli",
            "label": "Commands",
            "file_type": "document",
            "source_file": "docs/cli.md",
            "source_location": "L1",
            "community": 0,
        }
    ]
    G = _graph(nodes)
    assert find_doc_answer(_ranked(G), WORKFLOW_QUESTION, tmp_path, ask_mod.corpus_for(G)) is None


def test_sibling_sections_of_a_matched_doc_file_are_probed_too(tmp_path):
    """A doc file becomes many nodes; the section that answers the question is
    often not the one whose heading matched it."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "guide.md").write_text(
        "## Workflow overview\n\nA short blurb.\n\n"
        "## Runtime internals\n\n"
        "Workflow execution walks the node registry and dispatches each step in order.\n",
        encoding="utf-8",
    )
    nodes = [
        # Only this node matches the question; the answering section is its sibling.
        {
            "id": "doc_overview",
            "label": "Workflow overview",
            "file_type": "document",
            "source_file": "docs/guide.md",
            "source_location": "L1",
            "community": 0,
        },
        {
            "id": "doc_internals",
            "label": "Runtime internals",
            "file_type": "document",
            "source_file": "docs/guide.md",
            "source_location": "L5",
            "community": 0,
        },
    ]
    G = _graph(nodes)
    excerpt = find_doc_answer(
        _ranked(G), WORKFLOW_QUESTION, tmp_path, ask_mod.corpus_for(G), graph=G
    )
    assert excerpt is not None
    assert excerpt.heading == "Runtime internals"


# ── token budget (T3.4) ──────────────────────────────────────────────────────


def _huge_pool_graph(n: int = 600) -> nx.Graph:
    nodes = []
    for i in range(n):
        nodes.append(
            {
                "id": f"n{i}",
                "label": f"workflowExecutionStep{i}",
                "file_type": "code",
                "source_file": f"src/steps/step{i}.ts",
                "source_location": f"L{i + 1}",
                "community": i % 12,
                "summary": (
                    "Workflow execution step handler number %d. " % i
                ) * 12,
                "why": ("This workflow execution step exists because the previous inline "
                        "implementation could not be resumed. ") * 8,
                "gotchas": ["Workflow execution is not idempotent here."] * 4,
            }
        )
    edges = [(f"n{i}", f"n{i + 1}", "calls") for i in range(n - 1)]
    return _graph(nodes, edges)


def test_assembled_context_stays_within_budget_on_a_huge_candidate_pool():
    G = _huge_pool_graph()
    answer = ask(G, WORKFLOW_QUESTION, use_llm=False)
    assert len(answer.ranked) > 100
    assert answer.context_tokens <= MAX_CONTEXT_TOKENS
    assert estimate_tokens(answer.context) <= MAX_CONTEXT_TOKENS


def test_context_budget_is_honoured_at_any_setting():
    G = _huge_pool_graph()
    for budget in (200, 500, 1000, 2000):
        answer = ask(G, WORKFLOW_QUESTION, token_budget=budget, use_llm=False, top_k=100)
        assert answer.context_tokens <= budget, budget


def test_top_k_bounds_the_nodes_offered_to_synthesis():
    G = _huge_pool_graph()
    answer = ask(G, WORKFLOW_QUESTION, top_k=3, use_llm=False)
    assert len(answer.used) <= 3


def test_doc_excerpt_is_charged_against_the_same_budget(tmp_path):
    G = _doc_graph(tmp_path)
    answer = ask(G, WORKFLOW_QUESTION, repo_root=tmp_path, use_llm=False)
    assert answer.context_tokens <= MAX_CONTEXT_TOKENS
    # The doc excerpt is evidence block 1, citable like any other block — not a
    # special "[DOC]" label a model can echo but the marker filter cannot bind.
    assert answer.context.startswith("[C1] docs/overview.md:L1")
    assert "[DOC]" not in answer.context
    assert answer.used and answer.context.count("[C2]") == 1


def test_duplicate_file_level_nodes_collapse_to_one_citation():
    """Real graphs carry two file-level nodes per source file (T2.10). Both
    would otherwise spend budget saying the same thing about the same line."""
    nodes = [
        {
            "id": "hub",
            "label": "engine.ts",
            "file_type": "code",
            "source_file": "src/lib/engine.ts",
            "source_location": "L1",
            "community": 1,
            "summary": "Workflow execution entry point.",
        },
        {
            "id": "doc_twin",
            "label": "engine — workflow execution",
            "file_type": "document",
            "source_file": "src/lib/engine.ts",
            "source_location": "L1",
            "community": 1,
            "why": "Workflow execution needed a resumable home.",
        },
    ]
    G = _graph(nodes)
    ranked = _ranked(G)
    assert len({n.citation for n in ranked}) == 1
    collapsed = dedupe_by_citation(ranked)
    assert len(collapsed) == 1
    # The survivor carries the union of what the graph knew about that line.
    assert collapsed[0].data.get("summary") and collapsed[0].data.get("why")


# ── the primary output is never a node list ──────────────────────────────────


def test_verbose_appendix_holds_the_node_list_and_the_primary_output_does_not():
    G = _huge_pool_graph(60)
    answer = ask(G, WORKFLOW_QUESTION, use_llm=False)
    plain = format_answer(answer, verbose=False)
    verbose = format_answer(answer, verbose=True)

    assert "Ranked nodes:" not in plain
    assert "Ranked nodes:" in verbose
    assert "appendix" in verbose and "appendix" not in plain

    unused = [n for n in answer.ranked if all(u.node_id != n.node_id for u in answer.used)]
    assert unused, "fixture must produce nodes that did not make the answer"
    sample = unused[0]
    assert sample.citation not in plain
    assert sample.citation in verbose


def test_plain_output_is_prose_plus_sources_only():
    G = _button_tsx_graph()
    plain = format_answer(ask(G, WORKFLOW_QUESTION, use_llm=False))
    # No per-node score/telemetry columns leak into the answer.
    assert "bm25=" not in plain and "topical=" not in plain and "via=" not in plain
    assert plain.count("\n\n") <= 3


def test_demoted_noise_never_reaches_the_answer_body():
    G = _button_tsx_graph()
    answer = ask(G, WORKFLOW_QUESTION, use_llm=False)
    assert "button.tsx" not in answer.answer
    assert "dialog.tsx" not in answer.answer
    assert "engine.ts" in answer.answer


# ── synthesis, citations, length ─────────────────────────────────────────────


def _synth(text: str):
    return lambda _prompt: text


def test_the_doc_excerpt_is_citable_as_marker_one(tmp_path):
    G = _doc_graph(tmp_path)
    answer = ask(
        G,
        WORKFLOW_QUESTION,
        repo_root=tmp_path,
        use_llm=True,
        call=_synth("The docs already cover this [C1]."),
    )
    assert "(docs/overview.md:L1)" in answer.answer
    assert answer.doc is not None


def test_markers_expand_to_real_file_line_citations():
    G = _button_tsx_graph()
    answer = ask(
        G,
        WORKFLOW_QUESTION,
        use_llm=True,
        call=_synth("Workflows run through the engine [C1]."),
    )
    assert answer.mode == ask_mod.MODE_LLM
    assert "src/lib/engine.ts:L42" in answer.answer
    assert answer.citations == ["src/lib/engine.ts:L42"]
    assert "[C1]" not in answer.answer


def test_invented_markers_are_dropped_not_trusted():
    G = _button_tsx_graph()
    answer = ask(
        G,
        WORKFLOW_QUESTION,
        use_llm=True,
        call=_synth("Real claim [C1]. Invented claim [C99]."),
    )
    assert "C99" not in answer.answer
    assert any("dropped 1 citation marker" in note for note in answer.notes)
    assert answer.citations == ["src/lib/engine.ts:L42"]


def test_an_answer_with_no_verifiable_citation_falls_back_to_extractive():
    G = _button_tsx_graph()
    answer = ask(
        G,
        WORKFLOW_QUESTION,
        use_llm=True,
        call=_synth("Workflows are executed by the runtime. No citation here."),
    )
    assert answer.mode == ask_mod.MODE_EXTRACTIVE
    assert answer.citations
    assert any("no verifiable citation" in note for note in answer.notes)


def test_synthesised_answer_is_capped_near_the_target_length():
    G = _button_tsx_graph()
    long_answer = " ".join(["workflow"] * 600) + " [C1]."
    answer = ask(G, WORKFLOW_QUESTION, use_llm=True, call=_synth(long_answer))
    assert answer.word_count <= MAX_ANSWER_WORDS


def test_a_custom_word_cap_is_honoured():
    G = _button_tsx_graph()
    long_answer = "[C1] " + " ".join(["step"] * 400)
    answer = ask(G, WORKFLOW_QUESTION, use_llm=True, call=_synth(long_answer), max_words=60)
    assert answer.word_count <= 60


def test_extractive_answer_stays_within_the_word_cap():
    G = _huge_pool_graph(40)
    answer = ask(G, WORKFLOW_QUESTION, use_llm=False)
    assert answer.mode == ask_mod.MODE_EXTRACTIVE
    assert 0 < answer.word_count <= MAX_ANSWER_WORDS


def test_sources_list_only_carries_citations_still_present_in_the_answer():
    """The word cap runs after marker expansion; a citation whose claim was
    amputated must not survive in the Sources line."""
    G = _huge_pool_graph(20)
    body = "[C1] " + " ".join(["filler"] * 400) + " tail claim [C2]."
    answer = ask(G, WORKFLOW_QUESTION, use_llm=True, call=_synth(body))
    for citation in answer.citations:
        assert citation in answer.answer


def test_a_backend_failure_degrades_to_the_extractive_answer():
    def _boom(_prompt: str) -> str:
        raise RuntimeError("backend exploded")

    G = _button_tsx_graph()
    answer = ask(G, WORKFLOW_QUESTION, use_llm=True, call=_boom)
    assert answer.mode == ask_mod.MODE_EXTRACTIVE
    assert answer.answer
    assert any("synthesis failed" in note for note in answer.notes)


def test_fenced_prose_from_a_chatty_backend_is_unwrapped():
    G = _button_tsx_graph()
    answer = ask(
        G,
        WORKFLOW_QUESTION,
        use_llm=True,
        call=_synth("```\nThe engine runs workflows [C1].\n```"),
    )
    assert answer.answer.startswith("The engine runs workflows")
    assert "```" not in answer.answer


def test_synthesis_prompt_carries_the_context_and_the_rules():
    prompt = ask_mod.build_synthesis_prompt("why does X exist", "[C1] a.py:L1 — A")
    assert "why does X exist" in prompt
    assert "[C1] a.py:L1 — A" in prompt
    assert "Never invent a marker" in prompt


def test_two_markers_on_one_claim_fold_into_one_parenthetical():
    G = _huge_pool_graph(20)
    answer = ask(G, WORKFLOW_QUESTION, use_llm=True, call=_synth("A claim [C1][C2]."))
    assert ")(" not in answer.answer
    assert answer.answer.count("(") == 1
    assert len(answer.citations) == 2


def test_a_prefix_citation_is_not_kept_alive_by_a_longer_one():
    """`a.py:L1` must not survive in Sources just because `a.py:L12` is cited."""
    nodes = [
        {"id": "a", "label": "workflow execution one", "file_type": "code",
         "source_file": "src/a.py", "source_location": "L1", "community": 0,
         "summary": "Workflow execution."},
        {"id": "b", "label": "workflow execution two", "file_type": "code",
         "source_file": "src/a.py", "source_location": "L12", "community": 0,
         "summary": "Workflow execution."},
    ]
    G = _graph(nodes)
    ranked = ask_mod.dedupe_by_citation(_ranked(G))
    citations = [n.citation for n in ranked]
    assert "src/a.py:L1" in citations and "src/a.py:L12" in citations
    index = citations.index("src/a.py:L12") + 1
    answer = ask(G, WORKFLOW_QUESTION, use_llm=True, call=_synth(f"Only the long one [C{index}]."))
    assert answer.citations == ["src/a.py:L12"]


def test_limit_words_prefers_a_sentence_boundary():
    text = "One two three four five. Six seven eight nine ten."
    assert limit_words(text, 7) == "One two three four five."


# ── graceful degradation with no backend ─────────────────────────────────────


def test_no_backend_available_still_produces_a_useful_cited_answer(monkeypatch):
    from sprawl import distill

    def _no_backend(_explicit=None):
        raise distill.NoBackendAvailable("nothing configured")

    monkeypatch.setattr(distill, "resolve_backend", _no_backend)
    G = _button_tsx_graph()
    answer = ask(G, WORKFLOW_QUESTION, use_llm=None)
    assert answer.mode == ask_mod.MODE_EXTRACTIVE
    assert answer.backend is None
    assert answer.word_count > 0
    assert answer.citations == ["src/lib/engine.ts:L42"]
    assert "resume pointer" in answer.answer  # the gotcha survived into the prose
    assert any("no LLM backend" in note for note in answer.notes)


def test_use_llm_true_with_no_backend_raises_rather_than_pretending(monkeypatch):
    from sprawl import distill

    def _no_backend(_explicit=None):
        raise distill.NoBackendAvailable("nothing configured")

    monkeypatch.setattr(distill, "resolve_backend", _no_backend)
    with pytest.raises(distill.NoBackendAvailable):
        ask(_button_tsx_graph(), WORKFLOW_QUESTION, use_llm=True)


def test_no_llm_never_touches_the_distiller_at_all(monkeypatch):
    """`--no-llm` is a guarantee, not a default (the discipline T2.9 established
    for `sprawl excavate`): the LLM code path must not even be consulted."""
    from sprawl import distill, llm

    def _explode(*_args, **_kwargs):
        raise AssertionError("the LLM path must not be reached with use_llm=False")

    monkeypatch.setattr(distill, "resolve_backend", _explode)
    monkeypatch.setattr(llm, "detect_backend", _explode)
    monkeypatch.setattr(ask_mod, "call_synthesis_backend", _explode)
    answer = ask(_button_tsx_graph(), WORKFLOW_QUESTION, use_llm=False)
    assert answer.mode == ask_mod.MODE_EXTRACTIVE
    assert answer.backend is None


def test_a_node_with_no_excavated_prose_never_becomes_filler_prose():
    """The extractive fallback must not turn a node list into sentences."""
    nodes = [
        {
            "id": "bare",
            "label": "workflowExecution",
            "file_type": "code",
            "source_file": "src/a.ts",
            "source_location": "L1",
            "community": 1,
        }
    ]
    answer = ask(_graph(nodes), WORKFLOW_QUESTION, use_llm=False)
    assert "part of the answer path" not in answer.answer
    assert "sprawl excavate" in answer.answer  # tells the user what to do instead


# ── serialisation, CLI, MCP ──────────────────────────────────────────────────


def test_answer_to_dict_is_json_serialisable_and_complete(tmp_path):
    G = _doc_graph(tmp_path)
    payload = ask_mod.answer_to_dict(ask(G, WORKFLOW_QUESTION, repo_root=tmp_path, use_llm=False))
    text = json.dumps(payload)
    assert '"mode"' in text and '"citations"' in text
    assert payload["doc"]["source_file"] == "docs/overview.md"
    assert payload["context_tokens"] <= MAX_CONTEXT_TOKENS
    assert payload["ranked"] and "topical" in payload["ranked"][0]


def _write_graph(tmp_path: Path, G: nx.Graph) -> Path:
    from networkx.readwrite import json_graph

    out = tmp_path / "sprawl-out"
    out.mkdir(parents=True, exist_ok=True)
    data = json_graph.node_link_data(G, edges="links")
    path = out / "graph.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _run_cli(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "sprawl", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        env={"PATH": "", "HOME": str(cwd), "PYTHONPATH": str(REPO_ROOT)},
    )


def test_cli_ask_prints_an_answer_and_hides_the_node_list(tmp_path):
    graph_path = _write_graph(tmp_path, _button_tsx_graph())
    plain = _run_cli(["ask", WORKFLOW_QUESTION, "--graph", str(graph_path), "--no-llm"], tmp_path)
    assert plain.returncode == 0, plain.stderr
    assert "Sources:" in plain.stdout
    assert "Ranked nodes:" not in plain.stdout
    # A6 (launch audit): tool use must be visible, not a silent scroll, and
    # the status line must go to stderr so it never pollutes the answer.
    assert f"Navigating code with sprawl (ask: {WORKFLOW_QUESTION})" in plain.stderr
    assert "Navigating code with sprawl" not in plain.stdout

    verbose = _run_cli(
        ["ask", WORKFLOW_QUESTION, "--graph", str(graph_path), "--no-llm", "--verbose"], tmp_path
    )
    assert verbose.returncode == 0, verbose.stderr
    assert "Ranked nodes:" in verbose.stdout
    assert "button.tsx" in verbose.stdout  # demoted, but still auditable


def test_cli_ask_json_mode(tmp_path):
    graph_path = _write_graph(tmp_path, _button_tsx_graph())
    proc = _run_cli(
        ["ask", WORKFLOW_QUESTION, "--graph", str(graph_path), "--no-llm", "--json"], tmp_path
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["mode"] == ask_mod.MODE_EXTRACTIVE
    assert payload["citations"]


def test_cli_ask_footer_reports_nodes_used(tmp_path):
    """A7: the CLI footer states nodes used + a rough token estimate, always
    labeled as an estimate, and never in --json mode (which must stay
    machine-parseable)."""
    graph_path = _write_graph(tmp_path, _button_tsx_graph())
    plain = _run_cli(["ask", WORKFLOW_QUESTION, "--graph", str(graph_path), "--no-llm"], tmp_path)
    assert plain.returncode == 0, plain.stderr
    assert "node(s) used" in plain.stdout
    assert "estimate" in plain.stdout.lower()

    as_json = _run_cli(
        ["ask", WORKFLOW_QUESTION, "--graph", str(graph_path), "--no-llm", "--json"], tmp_path
    )
    assert as_json.returncode == 0, as_json.stderr
    json.loads(as_json.stdout)  # must still be pure, parseable JSON — no footer mixed in
    assert "node(s) used" not in as_json.stdout


def test_cli_ask_footer_compares_against_the_real_touched_file(tmp_path):
    """When the touched file actually exists under repo_root, the footer's
    "vs. reading the file" side is populated, not silently dropped."""
    graph_path = _write_graph(tmp_path, _button_tsx_graph())
    engine_file = tmp_path / "src" / "lib" / "engine.ts"
    engine_file.parent.mkdir(parents=True, exist_ok=True)
    engine_file.write_text("x" * 4000, encoding="utf-8")

    plain = _run_cli(["ask", WORKFLOW_QUESTION, "--graph", str(graph_path), "--no-llm"], tmp_path)
    assert plain.returncode == 0, plain.stderr
    assert "tokens to read the touched file(s) in full" in plain.stdout


def test_cli_ask_logs_nodes_used_and_source_files(tmp_path, monkeypatch):
    """A7: the ask/mcp_ask query-log entries now carry enough for
    querylog.usage_summary() to compute the "tokens vs. reading files" side —
    previously `nodes_returned` was always None for `ask` (its answer text
    never matched the "N nodes found" pattern query's does) and no touched
    files were recorded at all."""
    graph_path = _write_graph(tmp_path, _button_tsx_graph())
    engine_file = tmp_path / "src" / "lib" / "engine.ts"
    engine_file.parent.mkdir(parents=True, exist_ok=True)
    engine_file.write_text("x" * 4000, encoding="utf-8")
    log_file = tmp_path / "q.log"

    proc = subprocess.run(
        [sys.executable, "-m", "sprawl", "ask", WORKFLOW_QUESTION, "--graph", str(graph_path), "--no-llm"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        env={"PATH": "", "HOME": str(tmp_path), "PYTHONPATH": str(REPO_ROOT), "SPRAWL_QUERY_LOG": str(log_file)},
    )
    assert proc.returncode == 0, proc.stderr
    rec = json.loads(log_file.read_text().splitlines()[-1])
    assert rec["kind"] == "ask"
    assert rec["nodes_returned"] and rec["nodes_returned"] > 0
    assert rec["full_file_tokens_estimate"] == 1000  # 4000 chars // 4
    assert "src/lib/engine.ts" in rec["source_files_touched"]

    from sprawl.querylog import usage_summary
    summary = usage_summary(log_file)
    assert summary.total_lookups == 1
    assert summary.tokens_saved_sample_count == 1


def test_cli_ask_without_a_question_shows_usage(tmp_path):
    proc = _run_cli(["ask"], tmp_path)
    assert proc.returncode == 1
    assert "Usage: sprawl ask" in proc.stderr


def test_cli_ask_reports_a_missing_graph_clearly(tmp_path):
    proc = _run_cli(["ask", "anything", "--graph", str(tmp_path / "nope.json")], tmp_path)
    assert proc.returncode == 1
    assert "graph file not found" in proc.stderr


def test_ask_is_a_free_text_command_so_a_question_containing_help_still_runs(tmp_path):
    """`sprawl ask "how do I get help?"` must not be swallowed by the global
    -h/--help guard, which is why "ask" joins _FREE_TEXT_CMDS."""
    from sprawl import __main__ as main_mod

    source = Path(main_mod.__file__).read_text(encoding="utf-8")
    assert '_FREE_TEXT_CMDS = {"ask"' in source


def _mcp_session(graph_path: Path):
    """An initialised MCP HTTP session against *graph_path*, or a skip."""
    pytest.importorskip("mcp")
    pytest.importorskip("starlette")
    from starlette.testclient import TestClient

    from sprawl import serve as serve_mod

    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    app = serve_mod._build_http_app(str(graph_path), json_response=True)
    client = TestClient(app, base_url="http://127.0.0.1")
    client.__enter__()
    init = client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                       "clientInfo": {"name": "test", "version": "0"}},
        },
    )
    assert init.status_code == 200
    headers = {**headers, "mcp-session-id": init.headers.get("mcp-session-id")}
    client.post("/mcp", headers=headers,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    return client, headers


def test_mcp_exposes_ask_and_it_answers(tmp_path):
    """End to end over the real MCP transport, not a source grep."""
    graph_path = _write_graph(tmp_path, _button_tsx_graph())
    client, headers = _mcp_session(graph_path)
    try:
        listed = client.post(
            "/mcp", headers=headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        ).json()["result"]["tools"]
        by_name = {t["name"]: t for t in listed}
        assert "ask" in by_name
        schema = by_name["ask"].get("inputSchema") or by_name["ask"]["input_schema"]
        assert schema["required"] == ["question"]
        # Multi-project support is injected for every tool; `ask` must not be
        # the one that misses it.
        assert "project_path" in schema["properties"]

        result = client.post(
            "/mcp", headers=headers,
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                  "params": {"name": "ask", "arguments": {"question": WORKFLOW_QUESTION}}},
        ).json()["result"]["content"][0]["text"]
        assert "src/lib/engine.ts:L42" in result
        assert "Ranked nodes:" not in result  # verbose defaults off over MCP too
        assert "button.tsx" not in result
    finally:
        client.__exit__(None, None, None)


def test_mcp_ask_verbose_returns_the_appendix(tmp_path):
    graph_path = _write_graph(tmp_path, _button_tsx_graph())
    client, headers = _mcp_session(graph_path)
    try:
        result = client.post(
            "/mcp", headers=headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                  "params": {"name": "ask",
                             "arguments": {"question": WORKFLOW_QUESTION, "verbose": True}}},
        ).json()["result"]["content"][0]["text"]
        assert "Ranked nodes:" in result
        assert "button.tsx" in result
    finally:
        client.__exit__(None, None, None)


def test_mcp_ask_does_not_call_an_llm_unless_asked(tmp_path, monkeypatch):
    """`synthesize` defaults off over MCP: the caller is already a model, and a
    nested agentic-CLI call would cost tens of seconds per tool invocation."""
    from sprawl import distill

    def _explode(*_args, **_kwargs):
        raise AssertionError("MCP ask must not resolve a backend by default")

    monkeypatch.setattr(distill, "resolve_backend", _explode)
    graph_path = _write_graph(tmp_path, _button_tsx_graph())
    client, headers = _mcp_session(graph_path)
    try:
        result = client.post(
            "/mcp", headers=headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                  "params": {"name": "ask", "arguments": {"question": WORKFLOW_QUESTION}}},
        ).json()["result"]["content"][0]["text"]
        assert "Sources:" in result
    finally:
        client.__exit__(None, None, None)


def test_ask_graph_path_defaults_the_repo_root_to_the_project_dir(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "overview.md").write_text(DOC_BODY, encoding="utf-8")
    G = _graph(
        [
            {
                "id": "doc_overview",
                "label": "Workflow execution",
                "file_type": "document",
                "source_file": "docs/overview.md",
                "source_location": None,
                "community": 0,
            }
        ]
    )
    graph_path = _write_graph(tmp_path, G)
    answer = ask_mod.ask_graph_path(graph_path, WORKFLOW_QUESTION, use_llm=False)
    assert answer.doc is not None


# ── benchmark extension (T3.4) ───────────────────────────────────────────────


def test_benchmark_compares_ask_against_query(tmp_path):
    from sprawl.benchmark import compare_ask_vs_query

    graph_path = _write_graph(tmp_path, _button_tsx_graph())
    result = compare_ask_vs_query(str(graph_path), [WORKFLOW_QUESTION])
    row = result["questions"][0]
    assert row["query_nodes"] >= 1
    assert row["ask_context_tokens"] <= MAX_CONTEXT_TOKENS
    assert result["within_budget"] is True
    # `query` puts every traversed node in front of the reader; `ask` uses a
    # bounded handful and only ones that survived the topical gate.
    assert row["ask_nodes_used"] <= ask_mod.DEFAULT_TOP_K
    assert row["ask_answer_words"] <= MAX_ANSWER_WORDS


# ── work-memory ranking (PRD M6, T6.3) ───────────────────────────────────────
#
# The flywheel: `sprawl save-result` records whether an answer's sources turned
# out useful or were dead ends; `sprawl reflect` decays those signals over time;
# ranking consumes them. What has to hold is that the signal moves near-ties,
# that it decays, that it cannot manufacture relevance out of adjacency, and
# that a repository which has never saved a result pays nothing for any of it.


def _two_rivals_graph() -> nx.Graph:
    """Two nodes that answer the same question about equally well.

    Deliberately near-tied on text: they are the case where experiential
    evidence is the only thing that *can* break the tie, and therefore the case
    the memory signal exists for.
    """
    return _graph(
        [
            {
                "id": "runner_a",
                "label": "runWorkflowA()",
                "file_type": "code",
                "source_file": "src/a/runner.ts",
                "source_location": "L10",
                "community": 3,
                "summary": "Runs a workflow to completion by walking the registry.",
            },
            {
                "id": "runner_b",
                "label": "runWorkflowB()",
                "file_type": "code",
                "source_file": "src/b/runner.ts",
                "source_location": "L10",
                "community": 3,
                "summary": "Runs a workflow to completion by walking the registry.",
            },
        ]
    )


def _positions(ranked, *node_ids):
    order = [n.node_id for n in ranked]
    return tuple(order.index(nid) for nid in node_ids)


def test_no_memory_leaves_the_ranking_bit_for_bit_unchanged():
    """A repo that never saved a result must rank exactly as it did pre-M6."""
    G = _button_tsx_graph()
    before = _ranked(G)
    after = rank_candidates(G, WORKFLOW_QUESTION, gather_candidates(G, WORKFLOW_QUESTION),
                            learning={})
    assert [(n.node_id, n.score) for n in before] == [(n.node_id, n.score) for n in after]
    assert all(n.learning == 1.0 for n in after)


def test_a_corroborated_source_outranks_a_known_dead_end():
    """The M6 acceptance in miniature, on the same question, both directions."""
    G = _two_rivals_graph()
    candidates = gather_candidates(G, WORKFLOW_QUESTION)

    baseline = rank_candidates(G, WORKFLOW_QUESTION, candidates)
    a_before, b_before = _positions(baseline, "runner_a", "runner_b")

    learning = {
        # cited by label, exactly as `save-result` records it
        "runWorkflowA()": {"score": -2.0, "pos": 0, "neg": 3, "last": ""},
        "runWorkflowB()": {"score": 2.0, "pos": 3, "neg": 0, "last": ""},
    }
    after = rank_candidates(G, WORKFLOW_QUESTION, candidates, learning=learning)
    a_after, b_after = _positions(after, "runner_a", "runner_b")

    assert a_before < b_before          # A led on text alone (id tiebreak)
    assert b_after < a_after            # the corroborated one now leads
    assert _by_id(after, "runner_b").learning > 1.0
    assert _by_id(after, "runner_a").learning < 1.0


def test_the_memory_factor_is_bounded_however_much_evidence_piles_up():
    """An unbounded feedback loop would let one popular node win every question."""
    from sprawl.ask import LEARNING_WEIGHT, learning_factor

    assert learning_factor(0.0) == 1.0
    assert learning_factor(1000.0) < 1.0 + LEARNING_WEIGHT + 1e-9
    assert learning_factor(-1000.0) > 1.0 - LEARNING_WEIGHT - 1e-9
    # Monotone, so more corroboration never hurts.
    assert learning_factor(0.5) < learning_factor(1.0) < learning_factor(4.0)


def test_memory_cannot_promote_an_adjacency_only_node_into_the_answer():
    """`button.tsx` must not be rescued by being popular on other questions —
    memory corroborates textual evidence, it does not substitute for it."""
    G = _button_tsx_graph()
    candidates = gather_candidates(G, WORKFLOW_QUESTION)
    learning = {"Badge": {"score": 50.0, "pos": 50, "neg": 0, "last": ""}}
    ranked = rank_candidates(G, WORKFLOW_QUESTION, candidates, learning=learning)
    badge = _by_id(ranked, "badge")
    assert badge.demoted is True
    assert badge.learning == 1.0  # boost withheld
    assert badge.score < _by_id(ranked, "engine").score


def test_memory_still_demotes_a_dead_end_even_when_it_is_adjacency_only():
    """The penalty is unconditional: a node someone marked as a dead end sinks
    wherever it came from."""
    G = _button_tsx_graph()
    candidates = gather_candidates(G, WORKFLOW_QUESTION)
    plain = rank_candidates(G, WORKFLOW_QUESTION, candidates)
    sunk = rank_candidates(G, WORKFLOW_QUESTION, candidates,
                           learning={"Badge": {"score": -3.0, "pos": 0, "neg": 3, "last": ""}})
    assert _by_id(sunk, "badge").score < _by_id(plain, "badge").score
    assert _by_id(sunk, "badge").learning < 1.0


def test_lookup_resolves_a_citation_by_node_id_as_well_as_by_label():
    G = _two_rivals_graph()
    candidates = gather_candidates(G, WORKFLOW_QUESTION)
    by_id = rank_candidates(G, WORKFLOW_QUESTION, candidates,
                            learning={"runner_b": {"score": 2.0, "pos": 2, "neg": 0}})
    assert _by_id(by_id, "runner_b").learning > 1.0


def test_ask_graph_path_picks_up_saved_results_and_no_memory_turns_it_off(tmp_path):
    """End to end through the real save path: `save-result` writes the docs,
    `ask` reads them without anyone running `reflect` first."""
    from sprawl.ingest import save_query_result

    graph_path = _write_graph(tmp_path, _two_rivals_graph())
    memory = graph_path.parent / "memory"
    for _ in range(3):
        save_query_result(WORKFLOW_QUESTION, "A led nowhere", memory,
                          source_nodes=["runWorkflowA()"], outcome="dead_end")
        save_query_result(WORKFLOW_QUESTION, "B was right", memory,
                          source_nodes=["runWorkflowB()"], outcome="useful")

    with_memory = ask_mod.ask_graph_path(graph_path, WORKFLOW_QUESTION, use_llm=False)
    without = ask_mod.ask_graph_path(graph_path, WORKFLOW_QUESTION, use_llm=False,
                                     learning=False)

    a_with, b_with = _positions(with_memory.ranked, "runner_a", "runner_b")
    a_without, b_without = _positions(without.ranked, "runner_a", "runner_b")
    assert a_without < b_without
    assert b_with < a_with
    assert any("work memory re-ranked" in note for note in with_memory.notes)
    assert not any("work memory" in note for note in without.notes)


def test_memory_signal_decays_with_age(tmp_path):
    """A dead end marked once, months ago, must not outweigh fresh corroboration."""
    from datetime import datetime, timedelta, timezone

    from sprawl.reflect import score_nodes

    now = datetime(2026, 8, 9, tzinfo=timezone.utc)
    old = (now - timedelta(days=180)).isoformat()
    fresh = now.isoformat()
    scores = score_nodes(
        [
            {"outcome": "useful", "date": old, "source_nodes": ["X"], "question": "q"},
            {"outcome": "useful", "date": fresh, "source_nodes": ["Y"], "question": "q"},
        ],
        now=now,
    )
    assert scores["Y"]["score"] > scores["X"]["score"]
    assert scores["X"]["score"] < 0.1  # six months at a 30-day half-life


def test_verbose_appendix_and_json_report_why_a_node_moved():
    G = _two_rivals_graph()
    answer = ask(G, WORKFLOW_QUESTION, use_llm=False,
                 learning={"runWorkflowB()": {"score": 2.0, "pos": 2, "neg": 0}})
    verbose = format_answer(answer, verbose=True)
    assert "mem=" in verbose
    payload = ask_mod.answer_to_dict(answer)
    moved = [r for r in payload["ranked"] if r["node_id"] == "runner_b"][0]
    assert moved["learning"] > 1.0
    assert moved["learning_score"] == 2.0
    # An untouched node prints no mem= at all, so a repo with no memory reads
    # exactly as it did before M6.
    assert "mem=" not in format_answer(ask(G, WORKFLOW_QUESTION, use_llm=False), verbose=True)


def test_memory_ranking_makes_no_llm_call(tmp_path, monkeypatch):
    import sprawl.llm as llm_mod

    monkeypatch.setattr(llm_mod, "_call_llm",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no LLM")))
    graph_path = _write_graph(tmp_path, _two_rivals_graph())
    (graph_path.parent / "memory").mkdir()
    ask_mod.ask_graph_path(graph_path, WORKFLOW_QUESTION, use_llm=False)
