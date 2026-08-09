"""Answer-first retrieval over the knowledge graph (PRD M3, T3.1-T3.4).

``sprawl query`` answers a question with a BFS traversal: it picks seed nodes
by label match, walks the graph *depth* hops, and prints every node it reached
until a token budget cuts it off. On the benchmark question that framed this
module ("how does workflow execution work?", 5W SS2.2) that produced **224
nodes**, truncated, with real hits interleaved with UI components (``button.tsx``,
``dialog.tsx``) that were in the output for one reason only: they were adjacent
to something that matched. Adjacency was being read as relevance.

This module answers the same question with a paragraph. Four stages:

1. **Candidate retrieval** (T3.1) - the existing query machinery
   (``serve._score_query`` -> ``serve._pick_seeds`` -> ``serve._bfs``) supplies
   the structural candidates, *and* a lexical pass over the excavated intent
   fields (``summary`` / ``why`` / ``gotchas`` / ``scars[].desc``, written by
   :mod:`sprawl.excavate` and :mod:`sprawl.distill`) supplies nodes whose
   prose answers the question even when no path in the graph would have reached
   them. Every candidate records *how* it was found; that provenance is what
   stage 2 needs.

2. **Ranking** (T3.2) - BM25 over each node's text, times an intent-field boost,
   **gated on topical similarity**. The gate is the ``button.tsx`` fix: a
   candidate that arrived only because it is graph-adjacent to a real hit, and
   whose own text shares nothing with the question, is multiplied by
   :data:`ADJACENCY_ONLY_PENALTY` and lands below every node with actual textual
   evidence. Community coherence is a secondary signal and is *itself* gated on
   topical similarity, so it can never rescue a topical mismatch - which is
   exactly the mistake the old path made by trusting the neighbourhood. Since M6
   (T6.3) a third signal joins them: :mod:`sprawl.reflect`'s time-decayed record
   of which sources earlier answers were marked useful or dead-end on. It is
   bounded, it decays, and it can demote anything but can only promote a node
   that already carries textual evidence - so the loop makes the tool better
   with use without letting popularity become relevance.

3. **Docs-verbatim-first** (T3.3, 5W D6) - hand-written docs beat the graph on
   why-questions where they exist. If a doc node's *section text on disk* covers
   the question above :data:`DOC_SIMILARITY_THRESHOLD`, the excerpt is returned
   first and the graph synthesis becomes a supplement. The graph does not compete
   with the docs; it defers to them and fills the gaps.

4. **Synthesis** (T3.4) - the top-K nodes are assembled into a context capped at
   :data:`MAX_CONTEXT_TOKENS` (~2000) and turned into a <=250-word cited answer.
   With an LLM backend (:func:`sprawl.distill.resolve_backend`, which finds an
   already-authenticated ``claude``/``codex`` CLI with no API key) that is real
   prose; **without one it degrades to an extractive answer** - the same top
   nodes' own summaries, concatenated with the same citations - rather than
   failing. Either way node *lists* are never the primary output; they live in
   the ``--verbose`` appendix, which is the failure mode this module exists to
   kill.

Citation discipline follows T2.7's: the model is shown ``[C1]``-style markers and
can only cite those. Markers are expanded to ``path:Lline`` deterministically
afterwards, so a citation the graph cannot back does not survive - an invented
marker is dropped, and an answer left with no valid citation at all falls back
to the extractive path instead of shipping uncited prose.

No LLM call happens on any path that did not ask for one: :func:`ask` with
``use_llm=False`` never imports :mod:`sprawl.distill`.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, NamedTuple, Sequence

import networkx as nx

from sprawl.security import sanitize_label

# ── budgets ──────────────────────────────────────────────────────────────────

#: Assembled-context ceiling for the synthesis step (PRD M3: "<=2000 tokens
#: context assembled"). This bounds what goes *into* synthesis - the cost knob -
#: and is a different number from :data:`MAX_ANSWER_WORDS`, which bounds what
#: comes out.
MAX_CONTEXT_TOKENS = 2000

#: PRD M3 win condition: "a ~200-word cited answer". 250 is the stated ceiling.
MAX_ANSWER_WORDS = 250

#: How many ranked nodes are offered to synthesis. The context budget is the
#: real limit; this stops a pathological node with a huge intent record from
#: being the only thing in the answer, and keeps the citation marker list short
#: enough for a model to use reliably.
DEFAULT_TOP_K = 8

#: Traversal depth for the structural candidate pass. Matches `sprawl query`'s
#: CLI default (`cli.py` passes depth=2), so `ask` sees the same neighbourhood
#: `query` would have dumped - it just refuses to print most of it.
DEFAULT_DEPTH = 2

#: Hard ceiling on the candidate pool. BFS from a hub can reach thousands of
#: nodes; ranking them all is wasted work when only DEFAULT_TOP_K survive.
MAX_CANDIDATES = 400

# ── ranking constants ────────────────────────────────────────────────────────

BM25_K1 = 1.5

#: BM25 length normalisation, deliberately below the textbook 0.75. Standard
#: BM25 assumes a long document matches more terms by luck and should be
#: discounted for it. Here "long" mostly means *excavated*: a node carrying a
#: summary, a why and three scars is several times the length of a bare label
#: node, and at b=0.75 that extra prose is a net penalty - the module would rank
#: the nodes with the least to say the highest, which inverts the whole point of
#: M2. 0.4 keeps enough normalisation to stop a vendored 5000-line blob from
#: matching everything, without taxing the intent fields the answer is written
#: from.
BM25_B = 0.4

#: IDF-weighted share of the question's content terms that must appear in a
#: node's own text before that node counts as topically on-subject. Below it, a
#: node has to justify itself some other way (an exact label/seed match, or a
#: lexical hit in an intent field) or be demoted.
TOPICAL_FLOOR = 0.15

#: What a purely graph-adjacent, topically-unrelated candidate is multiplied by.
#: This is the ``button.tsx`` demotion, and it is deliberately brutal: such a
#: node is in the pool *only* because it neighbours a hit, which is not evidence
#: about the question. It stays retrievable (it still has a score, and still
#: appears in the --verbose appendix) but cannot outrank a node with real
#: textual evidence.
ADJACENCY_ONLY_PENALTY = 0.05

#: Floor of the *global* topical weighting. Every candidate's score is scaled by
#: ``TOPICAL_WEIGHT_FLOOR + (1 - TOPICAL_WEIGHT_FLOOR) * topical``, not just the
#: adjacency-only ones. BM25 rewards term rarity and repetition but is blind to
#: *coverage*: a test file that says "graphs" ten times outscores the module the
#: question is actually about, because the module says each of the question's
#: five words once. Coverage is the signal that separates "mentions a word from
#: the question" from "is about the question", so it weights everything - the
#: floor keeps a strong lexical hit with poor coverage retrievable rather than
#: erasing it.
TOPICAL_WEIGHT_FLOOR = 0.25

#: Structural prior for a node reached by traversal. Small and non-zero so
#: adjacency contributes *something* (it is weak evidence, not no evidence) and
#: so BM25-zero neighbours order deterministically rather than tying at 0.
ADJACENCY_PRIOR = 0.5

#: Extra prior for a node the query machinery chose as a BFS seed - an exact or
#: near-exact label match, the strongest structural signal available.
SEED_PRIOR = 3.0

#: Multiplicative bonus for sitting in the same community as the best hits.
#: Applied *only* when the node is already above TOPICAL_FLOOR, so community
#: membership can promote an on-topic node but never rescue an off-topic one.
COMMUNITY_COHERENCE_BONUS = 0.20

#: How many top-scoring nodes define "the best hits" for community coherence.
COMMUNITY_COHERENCE_SEEDS = 3

#: Weight of the **work-memory** signal (PRD M6, T6.3): how much a node's
#: accumulated useful/dead_end/corrected history from `sprawl save-result` is
#: allowed to move it. The factor is ``1 + LEARNING_WEIGHT * tanh(score/scale)``,
#: so it is bounded in ``[1 - w, 1 + w]`` however many results pile up - a node
#: cannot be voted to the top of every question by sheer repetition, which is
#: the failure mode of any unbounded feedback loop. 0.6 is large enough to
#: reorder genuine near-ties (which is what a "was this useful?" signal is
#: evidence about) and too small to overturn a real topical mismatch.
LEARNING_WEIGHT = 0.6

#: Score at which the work-memory factor reaches ~76% of its ceiling. reflect's
#: scores are sums of time-decayed +-1 events, so 2.0 means "about two fresh
#: corroborating results", which is also `reflect`'s own default corroboration
#: threshold for promoting a node to "preferred". Keeping the two numbers
#: aligned means a node the lessons doc calls preferred is a node this ranking
#: has meaningfully promoted, rather than the two surfaces disagreeing.
LEARNING_SCORE_SCALE = 2.0

#: Multiplicative boosts for excavated intent fields - the material an answer is
#: actually written from. A node that says why it exists is worth more to a
#: why-question than a node that only has a label.
INTENT_BOOST_SUMMARY = 0.20
INTENT_BOOST_WHY = 0.35
INTENT_BOOST_GOTCHAS = 0.20
INTENT_BOOST_SCARS = 0.20

# ── docs-verbatim-first ──────────────────────────────────────────────────────

#: File suffixes treated as hand-written prose documentation.
DOC_SUFFIXES = frozenset({".md", ".mdx", ".markdown", ".qmd", ".rst", ".txt", ".adoc", ".org"})

#: IDF-weighted question coverage a doc *section* must reach before it is
#: returned verbatim ahead of the graph synthesis. High on purpose: promoting a
#: doc that only half-covers the question would bury the graph answer that did.
DOC_SIMILARITY_THRESHOLD = 0.5

#: Coverage at which a doc passage becomes *evidence* rather than the headline:
#: below :data:`DOC_SIMILARITY_THRESHOLD` it does not lead the answer, but it is
#: still put in the synthesis context as a citable block.
#:
#: The two thresholds exist because coverage is **not comparable across
#: questions**, and measurement says so. Coverage is the IDF-weighted share of
#: *every* question term the passage contains, and the terms a passage cannot
#: contain are the asker's own rhetoric — "suffers", "problem", "mean" are rare
#: in a code corpus and therefore carry the *most* IDF weight. So a twelve-word
#: question cannot reach 0.5 even when the section answering it is the highest
#: relevance passage in the repository (measured: README's "`ask` vs `query`"
#: section, which describes the asked-about scenario by name, tops relevance at
#: 44.4 and reaches coverage 0.361), while a four-word question clears 0.5 on a
#: passage that merely shares its nouns. Re-weighting does not fix it: under
#: sqrt(IDF) and under uniform weights the ordering between the genuine hits and
#: the near-miss stays inverted. Raising or lowering the single gate therefore
#: only trades a false negative for a false positive.
#:
#: The two-tier answer is the one that does not have to make that trade. The
#: headline stays conservative — a wrong verbatim excerpt is the worst output
#: this module produces, because it reads as the answer — while prose the graph
#: cannot hold (the graph stores a doc's *headings*, never its paragraphs)
#: reaches the synthesiser as one more cited block, to be used if it helps and
#: ignored if it does not.
DOC_SUPPORT_THRESHOLD = 0.30

#: Doc *files* opened from disk per question. Files, not candidates: the file
#: that answers a question is often one whose headings match nothing, so a
#: candidate-only probe cannot reach it (see :func:`find_doc_answer`). 25 covers
#: a normal repository's whole `docs/` tree while staying a hard bound.
MAX_DOC_PROBE_FILES = 25

#: Total bytes read while probing docs for one question. The second, harder
#: bound: a repo with a thousand markdown files must not turn one question into
#: a full-tree read, and a single vendored 400 KB doc must not eat the budget.
MAX_DOC_PROBE_BYTES = 2 * 1024 * 1024

#: Ceiling on a returned doc excerpt. ~1200 chars is roughly the 200-word
#: `overview.md` paragraph the 5W benchmark asks for, with headroom.
MAX_DOC_EXCERPT_CHARS = 1400

#: Never read more than this much of a doc file looking for a section.
MAX_DOC_FILE_BYTES = 512 * 1024

#: Reference passage length (tokens) for BM25 length normalisation when ranking
#: doc excerpts. A corpus average is meaningless here — the "documents" being
#: compared are windows of one file, not the graph — so this is the length of a
#: well-written explanatory section, roughly the ~200-word `overview.md`
#: paragraph the 5W benchmark asks for. Windows longer than this are discounted,
#: which is what stops a changelog dump from beating a focused explanation.
DOC_SECTION_REF_TOKENS = 250

#: How much a section heading that covers the question multiplies its windows'
#: relevance. A heading is the author's own one-line statement of what the
#: passage below it is about — the single strongest signal a markdown file
#: offers, and the one thing term frequency cannot recover. Without it, on
#: montrai, "how does workflow execution work" lost to a "Landmines" section in
#: an old handoff doc that happened to name `workflow-execution.service` three
#: times, and never reached the section literally titled "Workflow Execution
#: Path". 1.0 means a fully-covering heading doubles the score.
DOC_HEADING_BONUS = 1.0

# ── answer modes ─────────────────────────────────────────────────────────────

MODE_DOC_VERBATIM = "docs-verbatim"
MODE_LLM = "llm-synthesis"
MODE_EXTRACTIVE = "extractive"
MODE_EMPTY = "no-match"

#: Bound on the prose the synthesiser is allowed to emit.
SYNTHESIS_MAX_OUTPUT_TOKENS = 900

# ─────────────────────────────────────────────────────────────────────────────
# tokenisation
# ─────────────────────────────────────────────────────────────────────────────

_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_CAMEL_RE = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]{2,}(?![a-z])")


def _subtokens(token: str) -> list[str]:
    """``webgl_html`` -> ``[webgl_html, webgl, html]``; ``toWebglHtml`` -> its parts.

    Node text is dominated by identifiers and paths, and a question is written in
    words. Without splitting, "how does the webgl exporter work" cannot match a
    node whose entire evidence is the filename ``webgl_html.py``.
    """
    out = [token]
    if "_" in token:
        out.extend(part for part in token.split("_") if part)
    if any(c.isupper() for c in token) and not token.isupper():
        out.extend(m.group(0).lower() for m in _CAMEL_RE.finditer(token))
    return out


def tokenize(text: object) -> list[str]:
    """Lowercased word tokens of *text*, with identifier sub-tokens folded in."""
    if not text:
        return []
    tokens: list[str] = []
    # Case is preserved until *after* the sub-token split: lowercasing first
    # destroys the camelCase boundary the split depends on, so `computeLayout`
    # would stop matching a question that says "layout".
    for raw in _WORD_RE.findall(str(text)):
        for part in _subtokens(raw):
            lowered = part.lower()
            if lowered:
                tokens.append(lowered)
    return tokens


#: Words `serve._QUERY_STOPWORDS` keeps but that carry no topic on their own.
#: They matter more here than they do for `query`: that path uses terms only to
#: pick seeds, where a stray match is diluted by the traversal, while this one
#: uses them as the *relevance measure*, where a rare-but-empty word is actively
#: harmful. Measured case: "why does the layout algorithm use igraph instead of
#: pure NetworkX" ranked a `PreToolUse` hook test above `layout.py` itself,
#: because "instead" appears in 18 of 10,543 nodes and therefore scores as a
#: rare, highly informative term. It is not one. Kept short and strictly
#: function-word: anything that could name a real concept stays out.
_ASK_STOPWORDS = frozenset({
    "use", "uses", "used", "using", "usage",
    "instead", "rather", "versus", "vs",
    "do", "doing", "done", "get", "gets", "make", "makes", "made",
    "need", "needs", "want", "wants", "actually", "really", "just",
    "thing", "things", "stuff", "way", "ways",
})


def question_terms(question: str) -> list[str]:
    """Content terms of *question*, de-duplicated, order preserved.

    Delegates the stopword/CJK handling to ``serve._query_terms`` - the same
    splitter `sprawl query` seeds from, so `ask` and `query` agree on what the
    question is *about* - then expands identifier sub-tokens the same way node
    text is expanded.
    """
    from sprawl.serve import _query_terms

    seen: set[str] = set()
    ordered: list[str] = []
    for term in _query_terms(question):
        for part in _subtokens(term):
            lowered = part.lower()
            if lowered and lowered not in seen:
                seen.add(lowered)
                ordered.append(lowered)
    content = [t for t in ordered if t not in _ASK_STOPWORDS]
    # Same fallback discipline as `_query_terms`: an all-stopword question must
    # still seed on something rather than on nothing.
    return content or ordered


def estimate_tokens(text: str) -> int:
    """Token count for *text*.

    Uses the tokenizer :mod:`sprawl.llm` already loads (``tiktoken``'s
    ``cl100k_base``, cached at import) when it is installed, and otherwise the
    same 4-chars-per-token heuristic the rest of this codebase uses
    (``llm._CHARS_PER_TOKEN``, ``benchmark._estimate_tokens``). No new
    dependency is introduced for this - the budget only needs to be right to
    within a few percent.
    """
    if not text:
        return 0
    try:
        from sprawl import llm as _llm

        encoder = _llm._TOKENIZER
        if encoder is not None:
            return len(encoder.encode(text))
        chars_per_token = _llm._CHARS_PER_TOKEN
    except Exception:  # pragma: no cover - defensive; llm.py is always importable
        chars_per_token = 4
    return max(1, len(text) // chars_per_token)


# ─────────────────────────────────────────────────────────────────────────────
# node text
# ─────────────────────────────────────────────────────────────────────────────


def _scar_descs(data: dict) -> list[str]:
    out: list[str] = []
    scars = data.get("scars")
    if isinstance(scars, list):
        for scar in scars:
            if isinstance(scar, dict):
                desc = scar.get("desc")
                if isinstance(desc, str) and desc.strip():
                    out.append(desc.strip())
    return out


def _gotchas(data: dict) -> list[str]:
    got = data.get("gotchas")
    if isinstance(got, list):
        return [g.strip() for g in got if isinstance(g, str) and g.strip()]
    return []


def intent_text(data: dict) -> str:
    """The excavated prose on a node: summary, why, gotchas, scar descriptions.

    This is what a lexical hit is scored against, and the reason a node with a
    rich excavation record can be a strong candidate even when graph distance
    alone would never have surfaced it (T3.1).
    """
    parts: list[str] = []
    for key in ("summary", "why"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
    parts.extend(_gotchas(data))
    parts.extend(_scar_descs(data))
    deprecated = data.get("deprecated")
    if isinstance(deprecated, dict) and deprecated.get("is"):
        replacement = deprecated.get("replacement")
        parts.append(f"deprecated {replacement}" if replacement else "deprecated")
    return "\n".join(parts)


def node_text(data: dict) -> str:
    """Everything about a node that a question can legitimately match against."""
    parts = [
        str(data.get("label") or ""),
        str(data.get("source_file") or ""),
        str(data.get("community_name") or ""),
        intent_text(data),
    ]
    return "\n".join(p for p in parts if p)


def _is_doc_node(data: dict) -> bool:
    """Whether this node stands for hand-written prose documentation.

    Two independent signals, because the graph has two doc ingestion paths: the
    semantic pass writes ``file_type: "document"`` (see `build._FILE_TYPE_MAP`),
    and `extractors/markdown.py` writes document nodes for a markdown file's
    headings. Either way the join key back to the prose is ``source_file``, so a
    doc-suffixed source is accepted on its own - a graph built by a future
    ingestion path still resolves.
    """
    if str(data.get("file_type") or "") == "document":
        return True
    source = str(data.get("source_file") or "")
    return bool(source) and Path(source).suffix.lower() in DOC_SUFFIXES


# ─────────────────────────────────────────────────────────────────────────────
# BM25 corpus statistics
# ─────────────────────────────────────────────────────────────────────────────


class _Corpus:
    """Per-graph BM25 statistics: document frequencies, lengths, term counts.

    Cached on ``G.graph`` exactly like ``serve._idf_cache`` and
    ``serve._trigram_index``, so a hot-reload that swaps in a fresh graph object
    invalidates it for free.
    """

    __slots__ = ("df", "doc_len", "term_freq", "avg_len", "n")

    def __init__(self, G: nx.Graph):
        self.df: dict[str, int] = {}
        self.doc_len: dict[str, int] = {}
        self.term_freq: dict[str, dict[str, int]] = {}
        total = 0
        for nid, data in G.nodes(data=True):
            tokens = tokenize(node_text(data))
            freq: dict[str, int] = {}
            for tok in tokens:
                freq[tok] = freq.get(tok, 0) + 1
            self.term_freq[nid] = freq
            self.doc_len[nid] = len(tokens)
            total += len(tokens)
            for tok in freq:
                self.df[tok] = self.df.get(tok, 0) + 1
        self.n = G.number_of_nodes()
        self.avg_len = (total / self.n) if self.n else 0.0

    def idf(self, term: str) -> float:
        """BM25 probabilistic IDF, shifted by +1 so it is never negative.

        A term in every document scores ~0 (it separates nothing); a term in one
        document scores high. This is what stops "how"/"does"/"work" - and, more
        importantly, the language's own filler identifiers - from dominating.
        """
        df = self.df.get(term, 0)
        return math.log(1.0 + (self.n - df + 0.5) / (df + 0.5))

    def score(self, nid: str, terms: Sequence[str]) -> float:
        freq = self.term_freq.get(nid)
        if not freq:
            return 0.0
        length = self.doc_len.get(nid, 0)
        denom_len = BM25_K1 * (1.0 - BM25_B + BM25_B * (length / self.avg_len if self.avg_len else 1.0))
        total = 0.0
        for term in terms:
            f = freq.get(term, 0)
            if not f:
                continue
            total += self.idf(term) * (f * (BM25_K1 + 1.0)) / (f + denom_len)
        return total

    def topical(self, nid: str, terms: Sequence[str]) -> float:
        """IDF-weighted share of the question's terms present in this node.

        In [0, 1]. This is the "topical similarity between the question and the
        node's own text" the PRD asks for, and unlike BM25 it is *comparable
        across nodes* - a long node cannot buy coverage with term repetition.
        """
        return topical_similarity(self.term_freq.get(nid, {}), terms, self.idf)


def topical_similarity(
    freq: dict[str, int] | set[str],
    terms: Sequence[str],
    idf: Callable[[str], float],
) -> float:
    """IDF-weighted question coverage of a bag of tokens, in [0, 1]."""
    if not terms:
        return 0.0
    total = 0.0
    hit = 0.0
    for term in terms:
        weight = idf(term)
        total += weight
        if term in freq:
            hit += weight
    return (hit / total) if total else 0.0


def corpus_for(G: nx.Graph) -> _Corpus:
    """Memoised BM25 statistics for *G*.

    Stashed on ``G.graph`` under a private key, the same place and the same
    convention as ``serve._idf_cache`` / ``serve._trigram_index`` (which already
    park non-JSON objects there). Like those, it is a read-path cache only: this
    module never writes a graph back, so the attribute never reaches
    ``graph.json``.
    """
    corpus = G.graph.get("_ask_corpus")
    if corpus is None:
        corpus = _Corpus(G)
        G.graph["_ask_corpus"] = corpus
    return corpus


# ─────────────────────────────────────────────────────────────────────────────
# candidate retrieval (T3.1)
# ─────────────────────────────────────────────────────────────────────────────

VIA_SEED = "seed"
VIA_GRAPH = "graph"
VIA_INTENT = "intent"
VIA_LEXICAL = "lexical"


@dataclass
class Candidate:
    node_id: str
    via: set[str] = field(default_factory=set)


def gather_candidates(
    G: nx.Graph,
    question: str,
    *,
    depth: int = DEFAULT_DEPTH,
    max_candidates: int = MAX_CANDIDATES,
) -> dict[str, Candidate]:
    """Structural + lexical candidate pool, each entry tagged with its provenance.

    The structural half is literally `sprawl query`'s retrieval - the same
    scorer, the same seed picker, the same BFS - so nothing `query` could find is
    lost. The lexical half adds nodes whose *excavated intent text* matches the
    question, which traversal cannot reach: a file three hops from anything the
    question names, but whose ``why`` describes the exact problem asked about, is
    a strong candidate and the graph has no way to say so.

    Provenance matters downstream: ``VIA_GRAPH`` alone means "a neighbour of a
    hit", which is the weakest possible evidence and the thing that flooded the
    old output with UI components.
    """
    from sprawl.serve import _bfs, _pick_seeds, _score_query

    terms = question_terms(question)
    candidates: dict[str, Candidate] = {}

    def mark(nid: str, tag: str) -> None:
        entry = candidates.get(nid)
        if entry is None:
            entry = Candidate(node_id=nid)
            candidates[nid] = entry
        entry.via.add(tag)

    # -- structural: exactly what `query` does -------------------------------
    seeds: list[str] = []
    if G.number_of_nodes():
        scored = _score_query(G, terms or question.split(), collect_per_term_seeds=True)
        seeds = _pick_seeds(scored.ranked, G=G, best_seed_by_term=scored.best_seed_by_term)
        for nid in seeds:
            mark(nid, VIA_SEED)
            mark(nid, VIA_GRAPH)
        if seeds:
            reached, _edges = _bfs(G, seeds, depth)
            for nid in reached:
                mark(nid, VIA_GRAPH)

    # -- lexical over node text, with intent fields called out separately ----
    corpus = corpus_for(G)
    term_set = set(terms)
    if term_set:
        for nid, data in G.nodes(data=True):
            freq = corpus.term_freq.get(nid) or {}
            if not any(t in freq for t in term_set):
                continue
            mark(nid, VIA_LEXICAL)
            itext = intent_text(data)
            if itext:
                itokens = set(tokenize(itext))
                if itokens & term_set:
                    mark(nid, VIA_INTENT)

    if len(candidates) <= max_candidates:
        return candidates

    # Trim by a cheap pre-score so ranking stays bounded on hub-heavy graphs.
    # Seeds and intent hits are never trimmed: they are the two signals the
    # whole module exists to preserve.
    def _keep_rank(item: tuple[str, Candidate]) -> tuple[int, float, str]:
        nid, cand = item
        protected = 0 if (VIA_SEED in cand.via or VIA_INTENT in cand.via or VIA_LEXICAL in cand.via) else 1
        return (protected, -corpus.score(nid, terms), str(nid))

    kept = sorted(candidates.items(), key=_keep_rank)[:max_candidates]
    return dict(kept)


# ─────────────────────────────────────────────────────────────────────────────
# ranking (T3.2)
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class ScoredNode:
    node_id: str
    label: str
    source_file: str
    source_location: str
    community: object
    community_name: str
    score: float
    bm25: float
    topical: float
    intent_boost: float
    coherence: bool
    demoted: bool
    via: set[str]
    data: dict = field(default_factory=dict, repr=False)
    #: Multiplier applied by the work-memory signal (1.0 = no memory about this
    #: node), and the raw signed reflect score behind it. Both are carried so
    #: `--verbose` and `--json` can show *why* a node moved - a re-ranking the
    #: user cannot see the reason for is indistinguishable from a bug.
    learning: float = 1.0
    learning_score: float = 0.0

    @property
    def citation(self) -> str:
        """``path:Lline`` - the traceable half of every claim in the answer."""
        location = self.source_location or ""
        if location and not location.startswith("L"):
            location = f"L{location}" if location.isdigit() else location
        return f"{self.source_file}:{location}" if location else (self.source_file or self.node_id)

    @property
    def is_doc(self) -> bool:
        return _is_doc_node(self.data)


def _intent_boost(data: dict) -> float:
    boost = 1.0
    if isinstance(data.get("summary"), str) and data["summary"].strip():
        boost += INTENT_BOOST_SUMMARY
    if isinstance(data.get("why"), str) and data["why"].strip():
        boost += INTENT_BOOST_WHY
    if _gotchas(data):
        boost += INTENT_BOOST_GOTCHAS
    if _scar_descs(data):
        boost += INTENT_BOOST_SCARS
    return boost


def _learning_entry(
    learning: dict[str, dict[str, Any]] | None, node_id: str, label: str
) -> dict[str, Any] | None:
    """The work-memory record for a node, looked up by id *and* by label.

    `sprawl save-result` records the source nodes an agent cited, and an agent
    cites what it saw: the human-readable label (``build_from_json()``), not the
    internal id (``module_build_from_json``). ``reflect`` deliberately keeps
    citations verbatim for exactly this reason, so the resolution has to happen
    here, where both forms are in hand. Indexing on ids alone silently ignores
    the common case - the same bug ``reflect._load_known_nodes`` documents.

    **Known amplification, accepted.** A label is not unique: this repository's
    own graph has 195 nodes labelled ``Path``, so one entry recorded under a
    common label moves every homonym at once. Verified and left in, for two
    reasons - an id-only lookup would ignore the majority of real citations
    (which is the larger error), and the effect is bounded by
    :data:`LEARNING_WEIGHT` regardless of how many nodes it touches. An agent
    that cites by id gets the precise behaviour; one that cites a bare common
    label gets a blunt one, which is a fair reflection of how much information
    the citation carried.
    """
    if not learning:
        return None
    entry = learning.get(node_id)
    if entry is None and label:
        entry = learning.get(label)
    return entry if isinstance(entry, dict) else None


def learning_factor(score: float) -> float:
    """Map a signed reflect score to a bounded ranking multiplier.

    ``tanh`` rather than anything linear because the signal saturates in
    reality: the difference between one corroborating result and three is
    informative, the difference between twenty and thirty is not, and a linear
    factor would let a well-trodden node dominate every question in the
    repository regardless of what was asked.
    """
    return 1.0 + LEARNING_WEIGHT * math.tanh(score / LEARNING_SCORE_SCALE)


def rank_candidates(
    G: nx.Graph,
    question: str,
    candidates: dict[str, Candidate],
    *,
    learning: dict[str, dict[str, Any]] | None = None,
) -> list[ScoredNode]:
    """Score and order the candidate pool. This is where ``button.tsx`` dies.

    The score is ``(bm25 + structural prior) * intent boost``, then:

    * **topical gate** - a candidate whose only provenance is graph adjacency
      (``VIA_GRAPH`` without ``VIA_SEED``/``VIA_LEXICAL``/``VIA_INTENT``) and
      whose IDF-weighted question coverage is below :data:`TOPICAL_FLOOR` is
      multiplied by :data:`ADJACENCY_ONLY_PENALTY`. It is still in the ranking,
      still in the ``--verbose`` appendix, and cannot reach the answer.
    * **work memory** (PRD M6, T6.3) - ``reflect``'s time-decayed
      useful/dead_end/corrected score for the node, mapped through
      :func:`learning_factor`. This is the flywheel: a source two sessions
      confirmed rises, a source someone marked as a dead end sinks, and a signal
      from three months ago has mostly decayed away.

      The two directions are **not** symmetric, on purpose. The penalty applies
      to every candidate; the boost applies only to candidates that were not
      demoted by the topical gate. Otherwise a node that is in the pool solely
      because it neighbours a hit could be promoted into the answer by its
      history on *other* questions, and "adjacency is not evidence" - the one
      invariant this module was written to enforce - would hold everywhere
      except for nodes that happen to be popular. Memory corroborates textual
      evidence; it does not substitute for it.
    * **community coherence** - a small bonus for sharing a community with the
      current top hits, applied only to nodes already above the topical floor.
      Coherence is corroboration between two on-topic nodes; it is not evidence
      on its own, which is precisely the assumption that produced 224 nodes.

    ``learning`` is ``{node id or label -> {"score", "pos", "neg", "last"}}``,
    as produced by :func:`sprawl.reflect.load_node_scores`. Absent or empty, the
    factor is exactly 1.0 for every node and the ranking is bit-for-bit what it
    was before M6 - a repository with no saved results pays nothing for this.
    """
    corpus = corpus_for(G)
    terms = question_terms(question)
    scored: list[ScoredNode] = []
    for nid, cand in candidates.items():
        data = dict(G.nodes[nid]) if nid in G.nodes else {}
        label = str(data.get("label") or nid)
        bm25 = corpus.score(nid, terms)
        topical = corpus.topical(nid, terms)
        boost = _intent_boost(data)
        prior = 0.0
        if VIA_SEED in cand.via:
            prior += SEED_PRIOR
        elif VIA_GRAPH in cand.via:
            prior += ADJACENCY_PRIOR
        base = (bm25 + prior) * boost
        base *= TOPICAL_WEIGHT_FLOOR + (1.0 - TOPICAL_WEIGHT_FLOOR) * topical
        adjacency_only = (
            VIA_GRAPH in cand.via
            and VIA_SEED not in cand.via
            and VIA_LEXICAL not in cand.via
            and VIA_INTENT not in cand.via
        )
        demoted = adjacency_only and topical < TOPICAL_FLOOR
        if demoted:
            base *= ADJACENCY_ONLY_PENALTY
        entry = _learning_entry(learning, nid, label)
        memory_score = float(entry.get("score") or 0.0) if entry else 0.0
        factor = 1.0
        if memory_score and not (demoted and memory_score > 0):
            factor = learning_factor(memory_score)
            base *= factor
        scored.append(
            ScoredNode(
                node_id=nid,
                label=label,
                source_file=str(data.get("source_file") or ""),
                source_location=str(data.get("source_location") or ""),
                community=data.get("community"),
                community_name=str(data.get("community_name") or ""),
                score=base,
                bm25=bm25,
                topical=topical,
                intent_boost=boost,
                coherence=False,
                demoted=demoted,
                via=set(cand.via),
                data=data,
                learning=factor,
                learning_score=memory_score,
            )
        )

    scored.sort(key=lambda s: (-s.score, str(s.node_id)))

    # Community coherence, second pass. Gated on the topical floor by
    # construction: a node below it never receives the bonus, so a whole
    # community of off-topic neighbours cannot lift itself.
    leaders = [s for s in scored[:COMMUNITY_COHERENCE_SEEDS] if s.topical >= TOPICAL_FLOOR]
    lead_communities = {s.community for s in leaders if s.community is not None}
    if lead_communities:
        for s in scored:
            if s.topical >= TOPICAL_FLOOR and s.community in lead_communities:
                s.coherence = True
                s.score *= 1.0 + COMMUNITY_COHERENCE_BONUS
        scored.sort(key=lambda s: (-s.score, str(s.node_id)))
    return scored


# ─────────────────────────────────────────────────────────────────────────────
# docs-verbatim-first (T3.3)
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class DocExcerpt:
    source_file: str
    line: int
    heading: str
    text: str
    similarity: float
    node_id: str

    @property
    def citation(self) -> str:
        return f"{self.source_file}:L{self.line}"


_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def _resolve_doc_path(source_file: str, repo_root: Path) -> Path | None:
    """Resolve a node's ``source_file`` to a readable file inside *repo_root*.

    Containment is enforced the same way ``security.validate_graph_path`` and
    ``excavate._repo_relative_path`` enforce it: a graph is data, its
    ``source_file`` values are attacker-influenceable in the general case, and
    this function opens files. A path that escapes the root resolves to None.
    """
    if not source_file:
        return None
    try:
        root = repo_root.resolve()
        candidate = Path(source_file)
        resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
        resolved.relative_to(root)
    except (OSError, ValueError):
        return None
    try:
        if not resolved.is_file() or resolved.stat().st_size > MAX_DOC_FILE_BYTES:
            return None
    except OSError:
        return None
    return resolved


def doc_sections(lines: list[str]) -> list[tuple[int, int, str]]:
    """Every ``(start, end, heading)`` section of a markdown file.

    A section runs from its heading to the **next heading of any level**, so
    sections do not nest and never overlap. Non-nesting is what keeps an excerpt
    honest: a window inside one section can never quietly swallow the section
    after it (the regression that would let a question about workflow execution
    return the billing paragraph underneath it). Any prose before the first
    heading is a section too, since plenty of files open with a paragraph.
    Headings inside fenced code blocks are not headings.
    """
    headings: list[tuple[int, str]] = []
    fenced = False
    for i, line in enumerate(lines):
        if line.strip().startswith("```"):
            fenced = not fenced
            continue
        if fenced:
            continue
        match = _HEADING_RE.match(line)
        if match:
            headings.append((i, match.group(2).strip()))
    if not headings:
        return [(0, len(lines), "")]
    sections: list[tuple[int, int, str]] = []
    if headings[0][0] > 0:
        sections.append((0, headings[0][0], ""))
    for index, (line_index, text) in enumerate(headings):
        end = headings[index + 1][0] if index + 1 < len(headings) else len(lines)
        sections.append((line_index, end, text))
    return sections


def _fenced_lines(lines: list[str]) -> list[bool]:
    """Per-line flag: is this line inside a fenced code block (or a fence itself)?"""
    inside = False
    flags: list[bool] = []
    for line in lines:
        fence = line.strip().startswith("```")
        flags.append(inside or fence)
        if fence:
            inside = not inside
    return flags


class _Block(NamedTuple):
    """One scoring unit of a doc file: a paragraph, or a slice of one."""

    start: int  #: first line index (inclusive)
    end: int  #: last line index (exclusive)
    raw: str  #: the lines as written, fences included
    prose: str  #: the same lines with fenced code dropped — what votes on relevance


def _paragraph_blocks(
    lines: list[str],
    start: int,
    end: int,
    fenced: list[bool],
    *,
    max_chars: int = MAX_DOC_EXCERPT_CHARS,
) -> list[_Block]:
    """Blank-line-separated blocks, none longer than *max_chars*.

    ``prose`` drops fenced code. D6 is about deferring to hand-written *prose*,
    and a fence is not prose: this repository's own README lists the
    `sprawl excavate` flags in a code block, which scored as documentation
    "covering" how excavation mines git history purely on the vocabulary in the
    command comments. The fence still ships in the returned excerpt — it is
    useful to read — it just does not vote on relevance.

    **A paragraph longer than *max_chars* is split into consecutive line runs**
    rather than kept whole. Without the split, :func:`best_section` scores a
    window it cannot return: the window loop always admits its first block
    regardless of size, and the excerpt is clipped to *max_chars* afterwards, so
    an unsplit 10 KB paragraph is scored on 10 KB of text and shown as its first
    1.4 KB. Every measured false lead-in on this repository was that bug — a
    CHANGELOG release section is one blank-line-free bullet list, so "what does
    `--cargo` do" scored a whole release (which does mention `--cargo`, 4 KB
    down) and printed the unrelated bullets at the top of it. Splitting makes
    the unit scored the unit returned, which is what this module's ranking has
    always claimed to do.
    """
    blocks: list[_Block] = []

    def flush(rows: list[int]) -> None:
        """Emit *rows* (line indices of one paragraph) as one or more blocks.

        A paragraph that fits is one block, so an excerpt still starts where the
        author started a paragraph. An oversized one is cut into short runs —
        a quarter of the ceiling, so the window loop can begin at any of them
        and still grow back to a full-size excerpt. The fine granularity is what
        lets "what does `--cargo` do" return the window *around* the `--cargo`
        bullet rather than whichever 1400 characters happened to start where the
        blob was cut. Windows re-merge adjacent blocks up to *max_chars*, and
        the merge is bounded by that same ceiling, so the loop stays linear in
        the number of lines however finely this splits.
        """
        if sum(len(lines[i]) + 1 for i in rows) <= max_chars:
            blocks.append(_make_block(lines, fenced, rows))
            return
        split_chars = max(1, max_chars // 4)
        run: list[int] = []
        size = 0
        for i in rows:
            width = len(lines[i]) + 1
            if run and size + width > split_chars:
                blocks.append(_make_block(lines, fenced, run))
                run, size = [], 0
            run.append(i)
            size += width
        if run:
            blocks.append(_make_block(lines, fenced, run))

    rows: list[int] = []
    for i in range(start, end):
        if lines[i].strip():
            rows.append(i)
        elif rows:
            flush(rows)
            rows = []
    if rows:
        flush(rows)
    return blocks


def _make_block(lines: list[str], fenced: list[bool], rows: list[int]) -> _Block:
    return _Block(
        start=rows[0],
        end=rows[-1] + 1,
        raw="\n".join(lines[i] for i in rows),
        prose="\n".join(lines[i] for i in rows if not fenced[i]),
    )


def best_section(
    lines: list[str],
    terms: Sequence[str],
    idf: Callable[[str], float],
    *,
    max_chars: int = MAX_DOC_EXCERPT_CHARS,
) -> tuple[int, str, str, float, float] | None:
    """The excerpt of *lines* that best answers *terms*.

    Returns ``(1-based start line, heading, text, coverage, relevance)``.
    *coverage* is the IDF-weighted share of the question's terms the excerpt
    contains — the number :data:`DOC_SIMILARITY_THRESHOLD` is applied to.
    *relevance* is the ranking score described below. Both are returned because
    they answer different questions and the caller needs both: coverage decides
    *whether* a doc covers the question, relevance decides *which* doc covers it
    best. Ranking files by coverage instead is a real bug with a real symptom —
    three planning docs tied at 0.524 on "why does the layout algorithm use
    igraph" and the longest one won, which was the one section of the three that
    did not discuss the choice.

    **The unit scored is the excerpt that will actually be returned**, a window
    of whole paragraphs no larger than *max_chars*, never the section it came
    from. Sections were tried first and are wrong in a measurable way: coverage
    rises monotonically with length, so a long enough section contains every word
    eventually and "how does the excavation pass mine intent from git history"
    returned the 5W document's *WHO* section.

    **Among windows, coverage picks the eligible ones and BM25 picks the
    winner.** Coverage alone cannot order two passages that both mention every
    query term, and both ways of breaking that tie by size are wrong on real
    data: preferring the smaller window returned montrai's one-line
    "AGENT SEE: … — Detailed workflow execution path." instead of the ten-step
    walkthrough three lines above it, and preferring the larger one returned a
    dated changelog entry that happened to be the longest passage containing both
    words. What separates them is *density* — how often the question's terms
    occur relative to how much else the passage is about — which is exactly what
    BM25's term-frequency saturation and length normalisation measure. The
    reference length is :data:`DOC_SECTION_REF_TOKENS` rather than a corpus
    average, since a window is a passage, not a document.

    Windows never cross a heading (:func:`doc_sections` is non-nesting), so an
    excerpt always belongs to exactly one section, and a fenced code block does
    not vote (see :func:`_paragraph_blocks`).
    """
    best: tuple[int, str, str, float, float] | None = None
    best_key: tuple[float, int] | None = None
    total_weight = sum(idf(term) for term in terms)
    if not total_weight:
        return None
    term_set = set(terms)
    fenced = _fenced_lines(lines)
    for start, end, heading in doc_sections(lines):
        blocks = _paragraph_blocks(lines, start, end, fenced)
        if not blocks:
            continue
        heading_hit = {term for term in terms if term in set(tokenize(heading))}
        heading_weight = 1.0 + DOC_HEADING_BONUS * (
            sum(idf(term) for term in heading_hit) / total_weight
        )
        counts: list[dict[str, int]] = []
        lengths: list[int] = []
        for block in blocks:
            tokens = tokenize(block.prose)
            freq: dict[str, int] = {}
            for token in tokens:
                if token in term_set:
                    freq[token] = freq.get(token, 0) + 1
            counts.append(freq)
            lengths.append(len(tokens))
        for i in range(len(blocks)):
            window: dict[str, int] = {}
            chars = 0
            length = 0
            j = i
            while j < len(blocks):
                block_chars = len(blocks[j].raw) + 1
                if j > i and chars + block_chars > max_chars:
                    break
                for token, count in counts[j].items():
                    window[token] = window.get(token, 0) + count
                chars += block_chars
                length += lengths[j]
                j += 1
            if not window:
                continue
            coverage = sum(idf(term) for term in window) / total_weight
            denom = BM25_K1 * (
                1.0 - BM25_B + BM25_B * (length / DOC_SECTION_REF_TOKENS if length else 0.0)
            )
            relevance = heading_weight * sum(
                idf(term) * (freq * (BM25_K1 + 1.0)) / (freq + denom)
                for term, freq in window.items()
            )
            key = (relevance, chars)
            if best_key is not None and key <= best_key:
                continue
            # Rebuilt from the source lines rather than by re-joining the
            # blocks, so the excerpt keeps the file's own paragraph breaks
            # (and so a split paragraph is not re-emitted with blank lines
            # injected into the middle of a bullet list).
            body = "\n".join(lines[blocks[i].start : blocks[j - 1].end]).strip()
            if not body:
                continue
            best_key = key
            best = (blocks[i].start + 1, heading, body, coverage, relevance)
    return best


def _read_doc_lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def find_doc_answer(
    ranked: Sequence[ScoredNode],
    question: str,
    repo_root: Path,
    corpus: _Corpus,
    *,
    threshold: float = DOC_SIMILARITY_THRESHOLD,
    graph: nx.Graph | None = None,
) -> DocExcerpt | None:
    """Best hand-written doc passage covering *question*, or None (5W D6).

    Node-level ranking cannot make this call on its own, for two reasons found on
    real graphs:

    * a doc node's graph text is a *heading*, and a heading rarely contains the
      question's terms even when the paragraph under it answers it completely;
    * worse, a doc whose headings match nothing never enters the candidate pool
      at all, so a purely candidate-driven probe cannot see the file that
      actually answers the question. On this repository, "why does the layout
      algorithm use igraph?" reached `README.md` (whose headings mention it) and
      never opened the planning doc that records the decision in full.

    So the probe set is *doc files*, not doc candidates: files whose nodes made
    the ranking first, then every other doc file in the graph ordered by the best
    lexical score among its nodes. Each file is read once, every section in it is
    scored, and the threshold is applied to the winning passage. Bounded twice —
    :data:`MAX_DOC_PROBE_FILES` and :data:`MAX_DOC_PROBE_BYTES` — because this is
    the only I/O in the whole path and a docs-heavy repo must not turn one
    question into a full-tree read.
    """
    terms = question_terms(question)
    if not terms:
        return None
    best: DocExcerpt | None = None
    best_key: tuple[float, int] | None = None
    budget = MAX_DOC_PROBE_BYTES
    for source_file, label, node_id in _doc_probe_files(ranked, graph, corpus, terms):
        path = _resolve_doc_path(source_file, repo_root)
        if path is None:
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > budget:
            continue
        budget -= size
        lines = _read_doc_lines(path)
        if not lines:
            continue
        section = best_section(lines, terms, corpus.idf)
        if section is None:
            continue
        line, heading, body, similarity, relevance = section
        if similarity < threshold:
            continue
        # Coverage gates, relevance ranks — the same split `best_section` applies
        # between windows of one file, applied again between files.
        key = (relevance, len(body))
        if best_key is not None and key <= best_key:
            continue
        best_key = key
        best = DocExcerpt(
            source_file=source_file,
            line=line,
            heading=heading or label,
            text=_clip(body, MAX_DOC_EXCERPT_CHARS),
            similarity=similarity,
            node_id=node_id,
        )
    return best


def _doc_probe_files(
    ranked: Sequence[ScoredNode],
    graph: nx.Graph | None,
    corpus: _Corpus,
    terms: Sequence[str],
) -> list[tuple[str, str, str]]:
    """``(source_file, label, node_id)`` for each doc file worth reading.

    Ranked doc nodes come first, in rank order — they are the strongest evidence
    that a file is relevant. Everything else in the graph that looks like a doc
    follows, ordered by the best BM25 score among that file's nodes, so a file
    whose headings say nothing about the question still gets a chance to be read
    when there is probe budget left.
    """
    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for node in ranked:
        if node.is_doc and node.source_file and node.source_file not in seen:
            seen.add(node.source_file)
            out.append((node.source_file, node.label, node.node_id))
    if graph is not None and len(out) < MAX_DOC_PROBE_FILES:
        rest: dict[str, tuple[float, str, str]] = {}
        for nid, data in graph.nodes(data=True):
            source = str(data.get("source_file") or "")
            if not source or source in seen or not _is_doc_node(data):
                continue
            score = corpus.score(nid, terms)
            current = rest.get(source)
            if current is None or score > current[0]:
                rest[source] = (score, str(data.get("label") or nid), str(nid))
        for source, (_score, label, nid) in sorted(
            rest.items(), key=lambda item: (-item[1][0], item[0])
        ):
            out.append((source, label, nid))
    return out[:MAX_DOC_PROBE_FILES]


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    boundary = max(cut.rfind("\n\n"), cut.rfind(". "))
    if boundary > limit // 2:
        cut = cut[: boundary + 1]
    return cut.rstrip() + "\n[...]"


# ─────────────────────────────────────────────────────────────────────────────
# context assembly (T3.4)
# ─────────────────────────────────────────────────────────────────────────────


def _neighbour_lines(G: nx.Graph, nid: str, used: set[str], limit: int = 4) -> list[str]:
    """Relation lines from *nid* to other nodes in the answer set.

    Restricted to the used set on purpose: an edge to a node the answer does not
    cite is context the reader cannot verify, and listing it re-opens the door to
    the neighbour dump.
    """
    out: list[str] = []
    seen: set[tuple[str, str]] = set()
    if nid not in G:
        return out
    from sprawl.build import edge_data

    if G.is_directed():
        pairs = [(nid, nb, "->") for nb in G.successors(nid)]
        pairs += [(nb, nid, "<-") for nb in G.predecessors(nid)]
    else:
        pairs = [(nid, nb, "--") for nb in G.neighbors(nid)]
    for src, tgt, arrow in pairs:
        other = tgt if src == nid else src
        if other not in used or other == nid:
            continue
        data = edge_data(G, src, tgt) or {}
        relation = sanitize_label(str(data.get("relation") or "related"))
        label = sanitize_label(str(G.nodes[other].get("label") or other))
        key = (relation, label)
        if key in seen:
            continue
        seen.add(key)
        out.append(f"  edge: {arrow} {relation} {label}")
        if len(out) >= limit:
            break
    return out


def _node_block(index: int, node: ScoredNode) -> str:
    """One citable evidence block. Every line is copied from the node, never
    inferred - the synthesiser can only restate what is here."""
    lines = [f"[C{index}] {node.citation} — {sanitize_label(node.label)}"]
    if node.community_name:
        lines.append(f"  community: {sanitize_label(node.community_name)}")
    summary = node.data.get("summary")
    if isinstance(summary, str) and summary.strip():
        lines.append(f"  summary: {sanitize_label(summary)}")
    why = node.data.get("why")
    if isinstance(why, str) and why.strip():
        lines.append(f"  why: {sanitize_label(why)}")
    for gotcha in _gotchas(node.data)[:3]:
        lines.append(f"  gotcha: {sanitize_label(gotcha)}")
    for scar in (node.data.get("scars") or [])[:3]:
        if not isinstance(scar, dict):
            continue
        desc = scar.get("desc")
        if not isinstance(desc, str) or not desc.strip():
            continue
        ref = str(scar.get("commit") or "")[:12]
        pr = scar.get("pr")
        suffix = f" (commit {ref}{f', PR #{pr}' if pr else ''})" if ref else ""
        lines.append(f"  scar: {sanitize_label(desc)}{suffix}")
    return "\n".join(lines)


_INTENT_KEYS = ("summary", "why", "gotchas", "scars", "deprecated", "churn_score", "scar_count")


def dedupe_by_citation(ranked: Sequence[ScoredNode]) -> list[ScoredNode]:
    """Collapse ranked nodes that resolve to the same ``file:line`` citation.

    Real extractions routinely carry **two file-level nodes per source file** —
    the AST extractor's file hub and the semantic pass's document node, a
    duplication T2.10 measured directly ("a blind --limit 40 distils ~20 files
    twice"). They cite the same line, so shipping both spends the answer's budget
    saying one thing twice, and only one of them carries the excavated intent
    fields. Keep the higher-ranked one and **fold the loser's intent fields into
    it**, so the surviving block is the union of what the graph knows about that
    location rather than whichever twin happened to win.
    """
    kept: list[ScoredNode] = []
    by_citation: dict[str, ScoredNode] = {}
    for node in ranked:
        citation = node.citation
        winner = by_citation.get(citation)
        if winner is None:
            by_citation[citation] = node
            kept.append(node)
            continue
        for key in _INTENT_KEYS:
            if key not in winner.data and key in node.data:
                winner.data[key] = node.data[key]
    return kept


@dataclass
class AssembledContext:
    text: str
    used: list[ScoredNode]
    tokens: int
    #: Citation for each ``[Cn]`` marker, in marker order. The doc excerpt, when
    #: present, is marker 1 - it is evidence like any other block and must be
    #: citable the same way. Giving it a special ``[DOC]`` label instead made a
    #: model write the literal string "[DOC]" into the answer, where the marker
    #: filter could only delete it.
    markers: list[str] = field(default_factory=list)


def assemble_context(
    G: nx.Graph,
    ranked: Sequence[ScoredNode],
    *,
    top_k: int = DEFAULT_TOP_K,
    token_budget: int = MAX_CONTEXT_TOKENS,
    doc: DocExcerpt | None = None,
) -> AssembledContext:
    """Top-K evidence blocks, capped at *token_budget* assembled tokens (T3.4).

    Blocks are added whole and in rank order until the next one would breach the
    budget; a candidate pool of any size therefore produces the same bounded
    context. The doc excerpt, when there is one, is charged against the same
    budget first - it is the primary answer, so it gets the first claim on the
    space.
    """
    used: list[ScoredNode] = []
    blocks: list[str] = []
    markers: list[str] = []
    tokens = 0
    if doc is not None:
        doc_block = f"[C1] {doc.citation} — {doc.heading} (hand-written documentation)\n{doc.text}"
        doc_tokens = estimate_tokens(doc_block)
        if doc_tokens < token_budget:
            blocks.append(doc_block)
            markers.append(doc.citation)
            tokens += doc_tokens
    # Demoted nodes are excluded from the answer outright, not merely ranked
    # below it. On a small graph the top-K window is wider than the ranking is
    # deep, so ordering alone would still let `button.tsx` into the prose - the
    # demotion has to be enforced at the output boundary too. They remain in
    # `ranked`, so `--verbose` can still show what was considered and why.
    survivors = dedupe_by_citation(ranked)
    on_topic = [s for s in survivors if not s.demoted]
    shortlist = (on_topic or survivors)[:top_k]
    used_ids = {s.node_id for s in shortlist}
    for node in shortlist:
        block_lines = [_node_block(len(markers) + 1, node)]
        block_lines.extend(_neighbour_lines(G, node.node_id, used_ids))
        block = "\n".join(block_lines)
        cost = estimate_tokens(block) + 1
        if tokens + cost > token_budget:
            break
        blocks.append(block)
        used.append(node)
        markers.append(node.citation)
        tokens += cost
    return AssembledContext(
        text="\n\n".join(blocks), used=used, tokens=tokens, markers=markers
    )


# ─────────────────────────────────────────────────────────────────────────────
# synthesis
# ─────────────────────────────────────────────────────────────────────────────

_SYNTHESIS_INSTRUCTIONS = """\
You are answering a question about a codebase from a knowledge graph.

Rules, all of them hard:
- Answer in about {target_words} words of plain prose and never more than
  {max_words}. No bullet lists of files, no headings, no preamble like "Based on
  the context".
- Use ONLY the evidence blocks below. If they do not answer the question, say so
  plainly and describe only what they do establish.
- Cite with the bracket markers exactly as given ([C1], [C2], ...). Every factual
  claim needs the marker of the block it came from, placed right after the claim.
- Never invent a marker, a file path, a line number, a commit or a PR number.
- Do not speculate past the evidence. If the blocks do not establish something,
  leave it out rather than hedging it into the answer.
- Do not describe the graph, the blocks or this prompt. Describe the code.

Question: {question}

Evidence:
{context}

Answer:"""


_MARKER_RE = re.compile(r"\[C(\d+)\]")


def build_synthesis_prompt(question: str, context: str, *, max_words: int = MAX_ANSWER_WORDS) -> str:
    # The prompt asks for ~80% of the hard cap. Asking for exactly the cap makes
    # a model land just over it, and `limit_words` then amputates the last
    # sentence - which is usually a real claim with a real citation.
    return _SYNTHESIS_INSTRUCTIONS.format(
        max_words=max_words,
        target_words=max(60, int(max_words * 0.8)),
        question=question.strip(),
        context=context,
    )


def _expand_markers(text: str, markers: Sequence[str]) -> tuple[str, list[str], int]:
    """Replace ``[Cn]`` with ``(path:Lline)``; drop markers with no block.

    This is the anti-hallucination seam, and it is the same shape as T2.7's
    citation filter: the model never writes a path, it writes an index into
    evidence it was given, and an index that does not resolve is deleted rather
    than trusted. Returns the rewritten text, the citations actually used, and
    the number of invented markers dropped.
    """
    citations: list[str] = []
    dropped = 0

    def _sub(match: re.Match[str]) -> str:
        nonlocal dropped
        index = int(match.group(1))
        if 1 <= index <= len(markers):
            citation = markers[index - 1]
            if citation not in citations:
                citations.append(citation)
            return f"({citation})"
        dropped += 1
        return ""

    expanded = _MARKER_RE.sub(_sub, text)
    # A claim supported by two blocks comes out as "(a.py:L1)(b.py:L2)". Fold
    # those into one parenthetical so the prose reads like prose.
    expanded = re.sub(r"\)\(", ", ", expanded)
    return expanded, citations, dropped


def limit_words(text: str, max_words: int = MAX_ANSWER_WORDS) -> str:
    """Truncate to *max_words*, preferring the last sentence boundary."""
    words = text.split()
    if len(words) <= max_words:
        return text
    clipped = " ".join(words[:max_words])
    boundary = max(clipped.rfind(". "), clipped.rfind(".\n"))
    if boundary > len(clipped) // 2:
        return clipped[: boundary + 1]
    return clipped.rstrip(",;:") + "…"


def _clean_answer(raw: str) -> str:
    text = (raw or "").strip()
    # Backends occasionally wrap prose in a fence even when not asked to.
    if text.startswith("```"):
        parts = text.split("```")
        if len(parts) >= 3:
            body = parts[1]
            text = body.split("\n", 1)[1] if "\n" in body else body
        text = text.strip()
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def call_synthesis_backend(prompt: str, *, backend: str, model: str | None = None) -> str:
    """Send *prompt* to *backend* for prose (not the distiller's JSON schema).

    ``distill.call_backend`` constrains every reply to ``INTENT_JSON_SCHEMA``,
    which is wrong here - we want a paragraph. This mirrors its dispatch (codex
    handled locally, everything else through ``llm._call_llm``) with the schema
    dropped and tools still disabled: a CLI agent left holding Read/Grep would go
    and read the repository, and a claim sourced from a file rather than from the
    evidence blocks is exactly the claim the marker filter cannot check.
    """
    from sprawl import distill, llm

    if backend == distill.BACKEND_CODEX_CLI:
        return _call_codex_prose(prompt)
    return llm._call_llm(
        prompt,
        backend=backend,
        max_tokens=SYNTHESIS_MAX_OUTPUT_TOKENS,
        model=model,
        disable_tools=True,
    )


def _call_codex_prose(prompt: str) -> str:
    """``codex exec`` without ``--output-schema`` - same flags as the distiller."""
    import subprocess
    import tempfile

    from sprawl import distill

    command = distill._codex_command()
    with tempfile.TemporaryDirectory(prefix="sprawl-ask-") as scratch:
        output_path = Path(scratch) / "response.txt"
        args = [
            command,
            "exec",
            "--sandbox", "read-only",
            "--skip-git-repo-check",
            "--ephemeral",
            "--color", "never",
            "--cd", scratch,
            "-o", str(output_path),
            "-",
        ]
        proc = subprocess.run(  # noqa: S603 - argument list, never shell=True
            args,
            input=prompt,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=distill.CLI_AGENT_TIMEOUT_SECONDS,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"codex exec exited {proc.returncode}: {(proc.stderr or '').strip()[:300]}"
            )
        try:
            text = output_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
    return text or (proc.stdout or "")


#: Shortest label that can stand as a claim on its own. Below this a
#: `file_type: "rationale"` label is a fragment ("Fast path.") rather than a
#: statement worth quoting as an answer.
MIN_RATIONALE_CLAIM_CHARS = 30


def _rationale_claim(node: ScoredNode) -> list[str]:
    """A `rationale` node's label, when it is prose worth quoting.

    `extract.py` emits `file_type: "rationale"` nodes whose *label is the
    docstring or comment sentence itself* - the extractor's whole purpose is to
    lift the prose that explains why code is the way it is. Those nodes carry no
    `summary` attribute, so an extractive answer that only reads `summary`/`why`
    skips them. Measured: "why does the layout algorithm use igraph instead of
    pure NetworkX" ranked four `layout.py` rationale nodes first and then quoted
    neither, because their content was in the field the answer was not reading.
    """
    if str(node.data.get("file_type") or "") != "rationale":
        return []
    label = str(node.data.get("label") or "").strip()
    if len(label) < MIN_RATIONALE_CLAIM_CHARS or " " not in label:
        return []
    return [label.rstrip(".").rstrip("…")]


def extractive_answer(used: Sequence[ScoredNode], question: str) -> tuple[str, list[str]]:
    """The no-LLM answer: the nodes' own words, cited, bounded (documented fallback).

    Deliberately still an *answer shape* - one sentence per node, each ending in
    its citation - and not a node table. It is worse prose than the synthesised
    version and strictly better than nothing: every sentence in it was written by
    a human (a docstring, a commit, a PR body) and survived the excavation
    citation filter, so it cannot be wrong in the way a model can be wrong.
    """
    citations: list[str] = []
    sentences: list[str] = []
    for node in used:
        claims: list[str] = []
        why = node.data.get("why")
        summary = node.data.get("summary")
        if isinstance(summary, str) and summary.strip():
            claims.append(summary.strip().rstrip("."))
        if isinstance(why, str) and why.strip():
            # Kept as its own sentence rather than spliced after "because": a
            # `why` is a full sentence in its own right ("Built to replace..."),
            # and welding it onto a connector produces "because Built to...".
            claims.append(f"Why: {why.strip().rstrip('.')}")
        if not claims:
            claims.extend(_rationale_claim(node))
        claim = ". ".join(claims)
        if not claim:
            # A node with no excavated prose has nothing to *say*. Emitting
            # "`X` is part of the answer path" for it would be a node list
            # wearing a sentence, which is the exact output this module exists
            # to stop shipping. Skip it; it is still in the --verbose appendix.
            continue
        citation = node.citation
        if citation not in citations:
            citations.append(citation)
        sentences.append(f"{claim} ({citation}).")
        gotchas = _gotchas(node.data)
        if gotchas:
            sentences.append(f"Gotcha: {gotchas[0].rstrip('.')} ({citation}).")
    if not sentences:
        # Nothing in the top-K has been excavated. Say that, and point at the
        # best-matching locations - one sentence, not a table.
        pointers = [n for n in used[:3]]
        if not pointers:
            return "", citations
        for node in pointers:
            if node.citation not in citations:
                citations.append(node.citation)
        listed = ", ".join(f"{sanitize_label(n.label)} ({n.citation})" for n in pointers)
        return (
            "No node on this path carries an excavated summary yet, so there is nothing to "
            f"quote; the closest structural matches are {listed}. Run `sprawl excavate` to "
            "mine their history.",
            citations,
        )
    return limit_words(" ".join(sentences)), citations


# ─────────────────────────────────────────────────────────────────────────────
# the answer
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class Answer:
    question: str
    mode: str
    answer: str
    citations: list[str]
    doc: DocExcerpt | None
    used: list[ScoredNode]
    ranked: list[ScoredNode]
    context: str
    context_tokens: int
    backend: str | None
    notes: list[str]
    #: A doc passage that cleared :data:`DOC_SUPPORT_THRESHOLD` but not
    #: :data:`DOC_SIMILARITY_THRESHOLD`: it is in the synthesis context as a
    #: citable block, but it does not lead the answer (``doc`` stays None).
    supporting_doc: DocExcerpt | None = None

    @property
    def word_count(self) -> int:
        return len(self.answer.split())


def ask(
    G: nx.Graph,
    question: str,
    *,
    repo_root: Path | str | None = None,
    top_k: int = DEFAULT_TOP_K,
    depth: int = DEFAULT_DEPTH,
    token_budget: int = MAX_CONTEXT_TOKENS,
    max_words: int = MAX_ANSWER_WORDS,
    use_llm: bool | None = None,
    backend: str | None = None,
    model: str | None = None,
    call: Callable[[str], str] | None = None,
    docs_first: bool = True,
    learning: dict[str, dict[str, Any]] | None = None,
) -> Answer:
    """Answer *question* from *G*.

    ``use_llm``: ``True`` requires a backend (raises if none resolves), ``False``
    guarantees no LLM code path is even imported, ``None`` (default) uses one if
    :func:`sprawl.distill.resolve_backend` finds one and degrades to the
    extractive answer if it does not - the documented fallback, so a machine with
    no key, no local model and no agentic CLI still gets a cited answer.

    ``call`` injects a synthesis function (used by tests) and bypasses backend
    resolution entirely.

    ``learning`` is the work-memory signal (PRD M6, T6.3) - see
    :func:`rank_candidates`. It defaults to *nothing*, so a caller holding only a
    graph object gets the pure retrieval ranking; :func:`ask_graph_path` is the
    seam that loads it, because it is the one that knows where
    ``sprawl-out/memory/`` is.
    """
    notes: list[str] = []
    root = Path(repo_root) if repo_root is not None else Path.cwd()
    corpus = corpus_for(G)
    candidates = gather_candidates(G, question, depth=depth)
    ranked = rank_candidates(G, question, candidates, learning=learning)
    if learning:
        promoted = sum(1 for s in ranked if s.learning > 1.0)
        sunk = sum(1 for s in ranked if s.learning < 1.0)
        if promoted or sunk:
            # Surfaced as a note rather than silently: a ranking that moved
            # because of something the user marked weeks ago is only trustworthy
            # if the tool says so.
            notes.append(
                f"work memory re-ranked {promoted + sunk} candidate(s) "
                f"({promoted} corroborated, {sunk} previously unhelpful)"
            )

    # One probe, two verdicts: `doc` leads the answer, `support` only rides
    # along in the context. Probing at the lower threshold costs nothing extra —
    # it is the same read of the same files.
    probe = (
        find_doc_answer(
            ranked, question, root, corpus, graph=G, threshold=DOC_SUPPORT_THRESHOLD
        )
        if docs_first
        else None
    )
    doc = probe if probe is not None and probe.similarity >= DOC_SIMILARITY_THRESHOLD else None
    support = probe if doc is None else None
    if support is not None and use_llm is False and call is None:
        # The extractive path never reads the doc block (it writes the nodes'
        # own sentences), so spending budget on it would only cost a node.
        support = None
    if support is not None:
        notes.append(
            f"doc {support.citation} covers {support.similarity:.2f} of the question "
            f"(< {DOC_SIMILARITY_THRESHOLD}); cited as evidence, not quoted as the answer"
        )

    assembled = assemble_context(
        G, ranked, top_k=top_k, token_budget=token_budget, doc=doc or support
    )

    if not ranked and probe is None:
        return Answer(
            question=question,
            mode=MODE_EMPTY,
            answer="No part of the graph matches this question. Try naming a file, symbol or concept from the codebase.",
            citations=[],
            doc=None,
            used=[],
            ranked=[],
            context="",
            context_tokens=0,
            backend=None,
            notes=notes,
        )

    resolved_backend: str | None = None
    synthesized: str | None = None
    citations: list[str] = []

    if call is not None:
        resolved_backend = backend or "injected"
    elif use_llm is not False:
        try:
            from sprawl import distill

            resolved_backend = distill.resolve_backend(backend)
        except Exception as exc:  # NoBackendAvailable and anything it wraps
            if use_llm is True:
                raise
            notes.append(f"no LLM backend ({exc.__class__.__name__}); extractive answer")
            resolved_backend = None

    if resolved_backend is not None and assembled.used:
        prompt = build_synthesis_prompt(question, assembled.text, max_words=max_words)
        try:
            raw = call(prompt) if call is not None else call_synthesis_backend(
                prompt, backend=resolved_backend, model=model
            )
            text, citations, dropped = _expand_markers(_clean_answer(raw), assembled.markers)
            if dropped:
                notes.append(f"dropped {dropped} citation marker(s) with no matching evidence block")
            text = limit_words(re.sub(r"\s+([.,;:])", r"\1", text).strip(), max_words)
            # Re-derive the citation list from the FINAL text. Markers are
            # expanded before the word cap is applied, so a claim that the cap
            # amputated would otherwise leave its citation listed under
            # "Sources" with nothing in the answer pointing at it — a reference
            # to a claim the reader cannot see is worse than no reference.
            # A trailing-digit lookahead, not a plain substring test: an answer
            # citing `a.py:L12` must not keep `a.py:L1` alive on the strength of
            # being a prefix of it.
            citations = [c for c in citations if re.search(re.escape(c) + r"(?!\d)", text)]
            if text and citations:
                synthesized = text
            else:
                notes.append(
                    "synthesised answer carried no verifiable citation; fell back to the extractive answer"
                )
        except Exception as exc:
            notes.append(f"synthesis failed ({exc.__class__.__name__}: {exc}); extractive answer")

    if synthesized is not None:
        mode = MODE_LLM
        answer = synthesized
    else:
        answer, citations = extractive_answer(assembled.used, question)
        mode = MODE_EXTRACTIVE
    if doc is not None:
        # The doc excerpt is the answer's headline, so it names the mode even
        # when a model wrote the supplementary paragraph. `backend` still records
        # whether one did.
        mode = MODE_DOC_VERBATIM
        if doc.citation not in citations:
            citations.insert(0, doc.citation)

    return Answer(
        question=question,
        mode=mode,
        answer=answer,
        citations=citations,
        doc=doc,
        used=assembled.used,
        ranked=ranked,
        context=assembled.text,
        context_tokens=assembled.tokens,
        backend=resolved_backend,
        notes=notes,
        supporting_doc=support,
    )


# ─────────────────────────────────────────────────────────────────────────────
# rendering
# ─────────────────────────────────────────────────────────────────────────────


def _via_label(node: ScoredNode) -> str:
    order = [VIA_SEED, VIA_INTENT, VIA_LEXICAL, VIA_GRAPH]
    return "+".join(v for v in order if v in node.via) or "-"


def format_answer(answer: Answer, *, verbose: bool = False) -> str:
    """Render an :class:`Answer` for a terminal.

    The primary output is prose and citations. **Node lists appear only under
    ``verbose``** - PRD M3's "AVOID: returning node lists as the primary output"
    is the whole point of the module, so it is enforced here rather than left to
    the caller's discretion.
    """
    out: list[str] = []
    if answer.doc is not None:
        out.append(f"From {answer.doc.citation} — {answer.doc.heading}")
        out.append("")
        out.append(answer.doc.text)
        if answer.answer:
            out.append("")
            out.append("Supplementary (from the graph):")
            out.append("")
            out.append(answer.answer)
    else:
        out.append(answer.answer)

    if answer.citations:
        out.append("")
        out.append("Sources: " + ", ".join(answer.citations))

    if verbose:
        out.append("")
        out.append(
            f"— appendix — mode={answer.mode} backend={answer.backend or 'none'} "
            f"context={answer.context_tokens} tokens words={answer.word_count} "
            f"candidates={len(answer.ranked)}"
        )
        for note in answer.notes:
            out.append(f"  note: {note}")
        out.append("")
        out.append("Ranked nodes:")
        for i, node in enumerate(answer.ranked, 1):
            flags = []
            if node.demoted:
                flags.append("demoted")
            if node.coherence:
                flags.append("coherent")
            if any(u.node_id == node.node_id for u in answer.used):
                flags.append("used")
            # `mem=` is printed only when the work memory actually moved this
            # node, so the appendix of a repository with no saved results reads
            # exactly as it did before M6.
            memory = f" mem={node.learning:.2f}" if node.learning != 1.0 else ""
            out.append(
                f"  {i:3d}. {node.score:8.3f}  bm25={node.bm25:6.2f} topical={node.topical:4.2f} "
                f"via={_via_label(node)}{memory}"
                f"{(' [' + ','.join(flags) + ']') if flags else ''}  "
                f"{sanitize_label(node.label)}  {node.citation}"
            )
    return "\n".join(out).rstrip() + "\n"


def _doc_to_dict(doc: DocExcerpt | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    return {
        "source_file": doc.source_file,
        "line": doc.line,
        "heading": doc.heading,
        "text": doc.text,
        "similarity": round(doc.similarity, 4),
        "citation": doc.citation,
    }


def answer_to_dict(answer: Answer) -> dict[str, Any]:
    """JSON-serialisable form, for `--json` and any programmatic consumer."""
    return {
        "question": answer.question,
        "mode": answer.mode,
        "answer": answer.answer,
        "word_count": answer.word_count,
        "citations": list(answer.citations),
        "doc": _doc_to_dict(answer.doc),
        "doc_support": _doc_to_dict(answer.supporting_doc),
        "context_tokens": answer.context_tokens,
        "backend": answer.backend,
        "notes": list(answer.notes),
        "used": [
            {
                "node_id": n.node_id,
                "label": n.label,
                "citation": n.citation,
                "score": round(n.score, 4),
            }
            for n in answer.used
        ],
        "ranked": [
            {
                "node_id": n.node_id,
                "label": n.label,
                "citation": n.citation,
                "score": round(n.score, 4),
                "bm25": round(n.bm25, 4),
                "topical": round(n.topical, 4),
                "via": sorted(n.via),
                "demoted": n.demoted,
                "coherence": n.coherence,
                "learning": round(n.learning, 4),
                "learning_score": round(n.learning_score, 4),
            }
            for n in answer.ranked
        ],
    }


def memory_scores_for_graph(graph_path: str | Path) -> dict[str, dict[str, Any]]:
    """Work-memory node scores for the graph at *graph_path* (PRD M6, T6.3).

    Reads ``<graph dir>/memory/`` - the directory `sprawl save-result` writes to
    and `sprawl reflect` aggregates - and returns reflect's decayed per-node
    scores. Deliberately reads the memory docs directly rather than the
    ``.sprawl_learning.json`` sidecar: the sidecar is a *display* projection and
    carries only nodes with positive history (``build_learning_overlay`` leaves
    dead ends out on purpose), so ranking from it could promote but never demote
    - which is half a feedback loop and the wrong half.

    **The signal is per-node and question-agnostic**, which is what the PRD
    specifies ("reflect's time-decayed useful/dead_end/corrected *node* scores")
    and which has a real cost worth naming: ``reflect`` keys dead ends by
    question, this does not, so marking a file unhelpful for one question damps
    it for every question. That is defensible - "this source did not answer what
    it looked like it would answer" usually generalises - and it is bounded to
    at worst a 0.4x multiplier, so a node that is genuinely the best textual
    match for a different question still wins. Making the signal question-scoped
    (nearest-neighbour over the recorded questions rather than a flat sum) is
    the obvious next iteration and needs a corpus of real saved results to tune
    against, which does not exist yet.

    Best-effort: no memory directory, an unreadable one, or a repository that
    has never saved a result all yield ``{}``, and the ranking is unchanged.
    """
    memory_dir = Path(graph_path).parent / "memory"
    if not memory_dir.is_dir():
        return {}
    try:
        from sprawl.reflect import load_node_scores

        return load_node_scores(memory_dir)
    except Exception:  # pragma: no cover - defensive; ranking must not depend on it
        return {}


def ask_graph_path(
    graph_path: str | Path,
    question: str,
    **kwargs: Any,
) -> Answer:
    """Load a graph.json and answer *question* against it.

    ``repo_root`` defaults to the graph's project root (``sprawl-out/``'s
    parent), which is what ``source_file`` values are relative to since #1941 —
    so the docs-verbatim path resolves without the caller having to know that.

    ``learning`` defaults to the work memory sitting next to the graph, so the
    flywheel turns for anyone using the CLI without their having to wire it up.
    Pass ``learning=False`` (or ``{}``) to answer as if nothing had ever been
    marked - which is what ``sprawl ask --no-memory`` does, and the only honest
    way to show what the memory changed.
    """
    from sprawl.paths import load_node_link_graph

    path = Path(graph_path)
    kwargs.setdefault("repo_root", path.parent.parent)
    if kwargs.get("learning") is None:
        kwargs["learning"] = memory_scores_for_graph(path)
    elif kwargs["learning"] is False:
        kwargs["learning"] = None
    return ask(load_node_link_graph(path), question, **kwargs)
