"""Query logging for sprawl — append-only JSONL, fail-silent."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

_NODES_RE = re.compile(r"(\d+)\s+nodes?\s+found")

# The chars-per-token heuristic already used across this codebase
# (sprawl.llm._CHARS_PER_TOKEN, the fallback inside sprawl.ask.estimate_tokens,
# sprawl.benchmark._estimate_tokens). Kept as a plain local constant — not an
# import of those modules — so this always-on-the-hot-path logging module
# stays dependency-light. Every number derived from it is a rough estimate,
# never a real tokenizer count, and must be labeled as such wherever shown.
_CHARS_PER_TOKEN = 4


def _log_path() -> Path | None:
    # Opt-in only (#1797). The log records every query/path/explain question and
    # corpus path (and full responses if SPRAWL_QUERY_LOG_RESPONSES) in a
    # plaintext file under ~/.cache — outside any repo's .gitignore/retention. A
    # default-on record of proprietary queries contradicts sprawl's on-device,
    # no-telemetry posture, so it is OFF unless explicitly enabled:
    #   SPRAWL_QUERY_LOG=<path>   log to that path, or
    #   SPRAWL_QUERY_LOG_ENABLE=1 log to ~/.cache/sprawl-queries.log.
    # SPRAWL_QUERY_LOG_DISABLE=1 still forces it off (back-compat, wins).
    if os.environ.get("SPRAWL_QUERY_LOG_DISABLE", "").lower() in ("1", "true", "yes"):
        return None
    override = os.environ.get("SPRAWL_QUERY_LOG", "").strip()
    if override:
        return Path(override).expanduser()
    if os.environ.get("SPRAWL_QUERY_LOG_ENABLE", "").lower() in ("1", "true", "yes"):
        return Path.home() / ".cache" / "sprawl-queries.log"
    return None


def _log_responses() -> bool:
    return os.environ.get("SPRAWL_QUERY_LOG_RESPONSES", "").lower() in ("1", "true", "yes")


def nodes_from_result(result: str) -> int | None:
    m = _NODES_RE.search(result or "")
    return int(m.group(1)) if m else None


def estimate_tokens_from_chars(n_chars: int) -> int:
    """The chars/4 estimate, as one shared function (A7).

    Used for both the JSONL log's ``result_chars`` and the live `sprawl ask`
    footer, so the two surfaces stay computed the same way.
    """
    return max(1, n_chars // _CHARS_PER_TOKEN) if n_chars > 0 else 0


def _resolve_touched_file(source_file: str, repo_root: Path) -> Path | None:
    """Resolve one node's ``source_file`` to a real file inside *repo_root*.

    Mirrors the containment check ``sprawl.ask._resolve_doc_path`` uses: a
    graph (and therefore a logged ``source_file``) is data, not something to
    trust blindly — a path that escapes *repo_root*, or doesn't resolve to a
    real file, resolves to None rather than being stat()'d.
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
        if not resolved.is_file():
            return None
    except OSError:
        return None
    return resolved


def estimate_full_file_tokens(
    source_files: Iterable[str] | None, repo_root: str | Path | None
) -> int | None:
    """Estimate the token cost of reading *source_files* in full, deduplicated.

    A7: this is the "what would it have cost to just read the touched files"
    side of the usage counter. Uses on-disk file *size* (bytes / 4) rather
    than reading and tokenizing file content — cheap, and close enough for an
    estimate that is labeled as one everywhere it is shown. Returns None
    (rather than 0) when nothing could be sized, so callers can tell
    "genuinely free" apart from "unknown" — no repo root, no files, or none
    of the given paths resolve to a real file under it.
    """
    if not source_files or not repo_root:
        return None
    root = Path(repo_root)
    total_bytes = 0
    seen: set[str] = set()
    matched = False
    for f in source_files:
        if not f or f in seen:
            continue
        seen.add(f)
        resolved = _resolve_touched_file(f, root)
        if resolved is None:
            continue
        try:
            total_bytes += resolved.stat().st_size
        except OSError:
            continue
        matched = True
    if not matched:
        return None
    return max(1, total_bytes // _CHARS_PER_TOKEN)


def format_usage_footer(
    *,
    nodes_used: int,
    result_text: str,
    source_files: list[str] | None = None,
    repo_root: str | Path | None = None,
) -> str | None:
    """One-line, explicitly-labeled-as-estimate footer for an answer (A7).

    Reports how many nodes the answer used and how many tokens it returned,
    against how many tokens reading the touched files in full would have
    cost — the same ``estimate_tokens_from_chars``/``estimate_full_file_tokens``
    sprawl usage's aggregate figures are built from, so a single answer's
    footer and the cumulative counter agree on methodology. Returns None when
    there is nothing to report (no nodes used).
    """
    if nodes_used <= 0:
        return None
    tokens_returned = estimate_tokens_from_chars(len(result_text or ""))
    full_file_tokens = estimate_full_file_tokens(source_files, repo_root)
    line = f"[sprawl] {nodes_used} node(s) used, ~{tokens_returned:,} tokens returned"
    if full_file_tokens is not None:
        line += f" vs. ~{full_file_tokens:,} tokens to read the touched file(s) in full"
    line += " (rough estimate, local only)"
    return line


def log_query(
    *,
    kind: str,
    question: str,
    corpus: str,
    result: str | None = None,
    nodes_returned: int | None = None,
    duration_ms: float | None = None,
    source_files: list[str] | None = None,
    repo_root: str | None = None,
    **extra: Any,
) -> None:
    """Append one JSONL record to the query log. Never raises."""
    try:
        path = _log_path()
        if path is None:
            return
        if nodes_returned is None and result is not None:
            nodes_returned = nodes_from_result(result)
        rec: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "kind": kind,
            "question": question,
            "corpus": corpus,
            "nodes_returned": nodes_returned,
        }
        if result is not None:
            rec["result_chars"] = len(result)
        if duration_ms is not None:
            rec["duration_ms"] = round(duration_ms, 3)
        for k, v in extra.items():
            if v is not None:
                rec[k] = v
        if result is not None and _log_responses():
            rec["response"] = result
        # A7: best-effort, additive — a bad path or missing repo_root just
        # omits these two fields, it never drops the rest of the record.
        if source_files:
            try:
                full_file_tokens = estimate_full_file_tokens(source_files, repo_root)
            except Exception:
                full_file_tokens = None
            if full_file_tokens is not None:
                rec["full_file_tokens_estimate"] = full_file_tokens
                rec["source_files_touched"] = sorted({f for f in source_files if f})
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


@dataclass
class UsageSummary:
    """Local, estimate-labeled aggregate over the query log (A7).

    Every ``*_estimate``/``*_tokens*`` field is a rough chars/4-based guess
    computed from what ``log_query`` already wrote — never a real tokenizer
    count, and never derived from anything sent off this machine. Consumers
    (``sprawl usage``, the `ask` footer, a future index-page generator) must
    keep labeling these as estimates rather than presenting them as exact.
    """

    enabled: bool
    log_path: str | None
    total_lookups: int = 0
    by_kind: dict[str, int] = field(default_factory=dict)
    #: Sum of ``estimate_tokens_from_chars(result_chars)`` over every logged
    #: lookup that recorded a result (query/ask/mcp_query/mcp_ask).
    tokens_returned_estimate: int = 0
    tokens_returned_sample_count: int = 0
    #: Sum of ``full_file_tokens_estimate`` over lookups where sprawl knows
    #: which source files were touched (currently: ask / mcp_ask only).
    tokens_full_files_estimate: int = 0
    #: tokens_full_files_estimate minus the *matching* returned-tokens figure,
    #: summed only over the lookups that contributed to both sides above —
    #: an apples-to-apples "tokens saved", not full_files minus the broader
    #: tokens_returned_estimate total.
    tokens_saved_estimate: int = 0
    tokens_saved_sample_count: int = 0


def usage_summary(
    log_path: str | Path | None = None, *, since: datetime | None = None
) -> UsageSummary:
    """Aggregate the query log into local usage numbers (A7).

    Reads whatever `sprawl` has logged via :func:`log_query` — opt-in, off by
    default, see :func:`_log_path` — and returns lookup counts plus two
    rough, clearly-labeled token estimates: what sprawl returned, and what
    reading the files it touched would have cost instead. Never raises; a
    disabled, missing, empty, or partially-corrupt log yields a zero/empty
    summary rather than an error, matching this module's fail-silent design.

    This is the function other code (a CLI command, an index-page generator,
    `ask`'s footer) should import and call directly rather than shelling out
    to `sprawl usage` — see docs/modules/memory.md.

    Args:
        log_path: overrides the configured log location — mainly for tests,
            or a caller that already resolved ``SPRAWL_QUERY_LOG`` itself.
            When omitted, uses the same resolution `log_query` uses.
        since: when given, only records with ``ts`` at or after this instant
            are counted (both must be timezone-aware, matching `log_query`'s
            own ``ts`` values) — a session/timeframe view over the same log.
    """
    try:
        resolved_path = Path(log_path) if log_path is not None else _log_path()
    except Exception:
        resolved_path = None
    summary = UsageSummary(
        enabled=resolved_path is not None,
        log_path=str(resolved_path) if resolved_path is not None else None,
    )
    if resolved_path is None or not resolved_path.exists():
        return summary

    by_kind: dict[str, int] = {}
    tokens_returned = 0
    tokens_returned_n = 0
    tokens_full_files = 0
    tokens_saved = 0
    tokens_saved_n = 0
    total = 0

    try:
        with resolved_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(rec, dict):
                    continue
                if since is not None:
                    ts_raw = rec.get("ts")
                    try:
                        ts = datetime.fromisoformat(ts_raw) if ts_raw else None
                    except (TypeError, ValueError):
                        ts = None
                    if ts is None or ts < since:
                        continue
                total += 1
                kind = str(rec.get("kind") or "unknown")
                by_kind[kind] = by_kind.get(kind, 0) + 1

                result_chars = rec.get("result_chars")
                returned_here: int | None = None
                if isinstance(result_chars, int) and result_chars > 0:
                    returned_here = estimate_tokens_from_chars(result_chars)
                    tokens_returned += returned_here
                    tokens_returned_n += 1

                full_file = rec.get("full_file_tokens_estimate")
                if isinstance(full_file, int) and full_file > 0:
                    tokens_full_files += full_file
                    if returned_here is not None:
                        tokens_saved += full_file - returned_here
                        tokens_saved_n += 1
    except OSError:
        return summary

    summary.total_lookups = total
    summary.by_kind = by_kind
    summary.tokens_returned_estimate = tokens_returned
    summary.tokens_returned_sample_count = tokens_returned_n
    summary.tokens_full_files_estimate = tokens_full_files
    summary.tokens_saved_estimate = tokens_saved
    summary.tokens_saved_sample_count = tokens_saved_n
    return summary
