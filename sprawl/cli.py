"""sprawl command dispatch — every non-install subcommand.

Extracted verbatim from __main__.main(); __main__ now calls dispatch_command(cmd)
after the install/platform dispatch. Kept out of __main__ to shrink the CLI entry
module. The path-redirect (`sprawl <path>` -> extract) re-enters via a lazy
import of main to avoid a cli<->__main__ import cycle.
"""
from __future__ import annotations
import json
import os
import re
import sys
import time
from sprawl.paths import SPRAWL_OUT as _SPRAWL_OUT
from pathlib import Path


_SEARCH_NUDGE = json.dumps({
    "hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "additionalContext": (
            'MANDATORY: sprawl-out/graph.json exists. You MUST run '
            '`sprawl query "<question>"` before grepping raw files. Only grep '
            'after sprawl has oriented you, or to modify/debug specific lines.'
        ),
    }
}, ensure_ascii=False, separators=(",", ":")) + "\n"
_READ_NUDGE = json.dumps({
    "hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "additionalContext": (
            'MANDATORY: sprawl-out/graph.json exists. You MUST run sprawl '
            'before reading source files. Use: `sprawl query "<question>"` '
            '(scoped subgraph), `sprawl explain "<concept>"`, or '
            '`sprawl path "<A>" "<B>"`. Only read raw files after sprawl has '
            'oriented you, or to modify/debug specific lines. This rule applies to '
            'subagents too — include it in every subagent prompt involving code '
            'exploration.'
        ),
    }
}, ensure_ascii=False, separators=(",", ":")) + "\n"
_READ_NUDGE_STALE = json.dumps({
    "hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "additionalContext": (
            'sprawl-out/graph.json exists but may be STALE for this file (the file '
            'changed after the last build). Prefer `sprawl query "<question>"` for '
            'orientation, and run `sprawl update` to refresh the graph. Reading the '
            'file directly is fine.'
        ),
    }
}, ensure_ascii=False, separators=(",", ":")) + "\n"
# Strict-mode block (opt-in). Claude Code PreToolUse honors
# hookSpecificOutput.permissionDecision == "deny" and shows permissionDecisionReason
# to the model. Fires at most once per session (see _mark_session_denied) so it can
# never strand an agent: the very next read proceeds with the soft nudge.
_READ_DENY = json.dumps({
    "hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": (
            'sprawl strict mode: this project has a fresh knowledge graph that covers '
            'this file. Run `sprawl query "<your question>"` (or `sprawl explain` / '
            '`sprawl path`) FIRST to orient yourself, then re-issue this Read — it '
            'will be allowed. This block fires at most once per session; reading raw '
            'files to modify or debug specific lines is fine after one query. Apply the '
            'same rule in any subagent prompt that explores code.'
        ),
    }
}, ensure_ascii=False, separators=(",", ":")) + "\n"
_HOOK_SOURCE_EXTS = (
    '.py', '.js', '.cjs', '.ts', '.tsx', '.jsx', '.astro', '.vue', '.svelte', '.go',
    '.rs', '.java', '.rb', '.c', '.h', '.cpp', '.hpp', '.cc', '.cs', '.kt',
    '.swift', '.php', '.scala', '.lua', '.sh', '.md', '.rst', '.txt', '.mdx',
)
_GEMINI_NUDGE_TEXT = (
    'sprawl: knowledge graph at sprawl-out/. For focused questions, run '
    '`sprawl query "<question>"` (scoped subgraph, usually much smaller than '
    'GRAPH_REPORT.md) instead of grepping raw files. Read GRAPH_REPORT.md only '
    'for broad architecture context.'
)


def _default_graph_path() -> str:
    return str(Path(_SPRAWL_OUT) / "graph.json")


def _status_line(kind: str, question: str) -> None:
    """Factual one-line stderr status so tool use is visible (A6): a coding
    agent's transcript, or a human watching the terminal, sees that sprawl did
    the work instead of a silent scroll. Stderr only - never pollutes stdout
    an agent might parse as the answer."""
    print(f"Navigating code with sprawl ({kind}: {question})", file=sys.stderr)


def _stamped_manifest_files(
    files_by_type: dict[str, list[str]],
    sem_result: dict,
    root: Path,
    partial_source_files: "set[str] | None" = None,
) -> dict[str, list[str]]:
    """Manifest-safe files dict: only stamp semantic files that actually
    produced output (cache hit or fresh extraction). Files whose chunk failed
    have no source_file entry in sem_result — leaving their semantic_hash
    empty so detect_incremental re-queues them (#933).

    A file in ``partial_source_files`` DID produce output this run, but only a
    truncated fragment of it, so it is excluded from stamping too — otherwise
    detect_incremental would see it "done" and never re-dispatch it, leaving the
    incomplete node set live forever on the warm-incremental path. Same #933
    mechanism: leave it unstamped and it is re-queued next run.

    Both sides of the membership test are resolved against the scan ``root``
    before comparing (#1897): node/edge/hyperedge ``source_file`` values are
    root-relative on a fresh extraction while ``files_by_type`` entries are
    absolute (from detect()), so a raw string comparison never matched and
    every freshly-extracted semantic doc was dropped from the manifest.
    Mirrors the #1890 path normalization in sprawl.llm.

    Hyperedges are counted as output (#1920): a chunk whose only result for a
    document is a hyperedge (3+ nodes sharing a concept) is valid output that
    the semantic cache persists per-``source_file`` — omitting it here left the
    doc unstamped, so detect_incremental re-queued it on every run. The stamping
    condition mirrors the cache-write keying (a hyperedge carries its own
    ``source_file``); do not derive it from member nodes.
    """
    root = Path(root)

    def _resolve(value: str) -> Path:
        p = Path(value)
        if not p.is_absolute():
            p = root / p
        try:
            return p.resolve()
        except (OSError, RuntimeError):
            return p

    sem_extracted: set[Path] = set()
    for coll in ("nodes", "edges", "hyperedges"):
        for item in sem_result.get(coll, []):
            sf = item.get("source_file", "")
            if sf:
                sem_extracted.add(_resolve(sf))
    partial_resolved = {_resolve(p) for p in (partial_source_files or set())}
    sem_types = {"document", "paper", "image"}
    return {
        ftype: [
            f for f in flist
            if ftype not in sem_types
            or (_resolve(f) in sem_extracted and _resolve(f) not in partial_resolved)
        ]
        for ftype, flist in files_by_type.items()
    }


def _stale_graph_sources(
    graph_path: Path,
    scan_root: Path,
    seen_files: set[str],
    detection: dict | None = None,
) -> list[str]:
    """Source files graph.json still references but the current scan no longer
    contains (#1909).

    Incremental extract's prune set was historically derived from the manifest
    alone (``manifest - corpus``), so a file that became EXCLUDED
    (.sprawlignore/.gitignore/--exclude changed) without being listed in the
    manifest kept its stale nodes in graph.json forever. Derive prune
    candidates from the graph's own node ``source_file``s instead: anything
    the graph references that the post-exclude detect corpus no longer
    contains is stale, whether the file was deleted or newly excluded.

    Only IN-ROOT paths are candidates: out-of-root/absolute entries
    (--include sources, symlinked external corpora) are never walked by
    detect, so their absence from the corpus is not staleness evidence.
    Relative entries are re-anchored against both the scan root and the
    graph's own output root; only anchors that land inside the scan root
    count. Since #1941 extracts always store source_file relative to the SCAN
    root, so the scan-root anchor is the live one; the out-root anchor stays
    for graphs written by <=0.9.16, which stored them relative to the OUT root
    (e.g. ``../project/x.py``, #555/#1899).
    ``seen_files`` must be the FULL detect output including unclassified
    files, so nodes from walked-but-unsupported sources (e.g. introspected
    Cargo.toml manifests) are not misread as stale.

    Paths are compared NFC-normalized on both sides: macOS reports NFD
    filenames while graph ``source_file`` entries are typically NFC, and a
    raw-string membership test misread every accented live file as stale
    (#2210; same class as the manifest-layer #2221/#2224).

    Fail-closed liveness guard (#2210, mirrors watch.py's excluded-vs-deleted
    distinction): a source missing from the scan corpus is only pruned when
    the file is gone from disk, or when its exclusion is PROVABLE from the
    same scan that produced ``seen_files`` — ``detection``'s ``ignored`` /
    ``pruned_noise_dirs`` / ``skipped_sensitive`` output, or detect's
    sensitivity predicate. An alive file that merely failed the membership
    test (path-spelling drift the normalization didn't cover, walk errors,
    …) is KEPT and reported, never mass-evicted.
    """
    from sprawl.paths import nfc
    try:
        data = json.loads(graph_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    try:
        root_res = scan_root.resolve()
    except (OSError, RuntimeError):
        root_res = scan_root
    # <out>/sprawl-out/graph.json — relative source_files may be anchored here.
    out_base = graph_path.parent.parent
    try:
        out_base = out_base.resolve()
    except (OSError, RuntimeError):
        pass

    def _within_root(p: Path) -> bool:
        try:
            p.relative_to(root_res)
            return True
        except ValueError:
            pass
        try:
            p.resolve().relative_to(root_res)
            return True
        except (ValueError, OSError, RuntimeError):
            return False

    seen_nfc = {nfc(s) for s in seen_files}
    seen_basenames = {nfc(os.path.basename(s)) for s in seen_files}

    def _in_seen(p: Path) -> bool:
        if nfc(str(p)) in seen_nfc:
            return True
        try:
            return nfc(str(p.resolve())) in seen_nfc
        except (OSError, RuntimeError):
            return False

    # Provable-exclusion evidence from the scan that produced seen_files:
    # individually ignored files are exact entries; ignored/noise-pruned
    # directories are recorded once with a trailing separator and cover
    # their whole subtree. skipped_sensitive entries may carry a
    # " [reason]" suffix.
    excluded_exact: set[str] = set()
    excluded_prefixes: list[str] = []
    if detection:
        for entry in list(detection.get("ignored", [])) + list(
            detection.get("pruned_noise_dirs", [])
        ):
            e = nfc(str(entry))
            if e.endswith(os.sep) or e.endswith("/"):
                excluded_prefixes.append(e)
            else:
                excluded_exact.add(e)
        for entry in detection.get("skipped_sensitive", []):
            excluded_exact.add(nfc(str(entry).split(" [", 1)[0]))

    def _provably_excluded(c: Path) -> bool:
        spellings = [nfc(str(c))]
        try:
            spellings.append(nfc(str(c.resolve())))
        except (OSError, RuntimeError):
            pass
        for s in spellings:
            if s in excluded_exact:
                return True
            if any(s.startswith(pref) for pref in excluded_prefixes):
                return True
        try:
            from sprawl.detect import _is_sensitive as _det_sensitive
            if _det_sensitive(c):
                return True
        except Exception:
            pass
        return False

    stale: list[str] = []
    kept_alive: list[str] = []
    checked: set[str] = set()
    for n in data.get("nodes", []):
        if not isinstance(n, dict):
            continue
        sf = n.get("source_file")
        if not sf or not isinstance(sf, str) or sf in checked:
            continue
        checked.add(sf)
        if "://" in sf:
            continue  # remote/virtual source (e.g. Google Workspace), not a scanned path
        p = Path(sf)
        if p.is_absolute():
            candidates = [p]
        else:
            rel = sf.replace("\\", "/")
            bases = [root_res]
            if out_base != root_res:
                bases.append(out_base)
            candidates = [
                Path(os.path.normpath(str(base / rel))) for base in bases
            ]
        in_root = [c for c in candidates if _within_root(c)]
        if not in_root:
            continue  # out-of-root under every anchor: never prune
        if any(_in_seen(c) for c in in_root):
            continue  # still part of the scan corpus
        # Fail-closed liveness guard (#2210): absence from the corpus is
        # only deletion evidence when the file is actually gone from disk.
        alive = []
        for c in in_root:
            try:
                if c.exists():
                    alive.append(c)
            except OSError:
                pass
        if alive:
            if all(_provably_excluded(c) for c in alive):
                stale.append(sf)  # alive but excluded under current rules (#1909)
            else:
                kept_alive.append(sf)
            continue
        # No anchored candidate exists, but a legacy bare-basename spelling
        # can't be anchored reliably — a live corpus file with the same name
        # means deletion is unproven; keep.
        rel_sf = sf.replace("\\", "/")
        if "/" not in rel_sf and nfc(rel_sf) in seen_basenames:
            kept_alive.append(sf)
            continue
        stale.append(sf)
    if kept_alive:
        print(
            f"[sprawl] fail-closed: kept node(s) from {len(kept_alive)} "
            "source file(s) that left the scan corpus but still exist on disk "
            "(ignore rules or filters changed?). Run a full re-extraction to "
            "purge them if the exclusion is intentional.",
            file=sys.stderr,
        )
    return stale


def _prune_graph_json_sources(graph_path: Path, stale_sources: list[str]) -> int:
    """Drop nodes/edges/hyperedges owned by ``stale_sources`` from graph.json
    in place. Returns the number of nodes removed.

    Used by the ``--no-cluster`` incremental early-exit: that path never runs
    ``build_merge`` (it would raw-dump only the new chunks), so an
    exclusion-only change must prune the existing raw graph directly or the
    newly-excluded file's nodes survive forever (#1909).
    ``stale_sources`` comes from :func:`_stale_graph_sources`, i.e. the
    graph's own ``source_file`` spellings, so exact string matching is enough.
    """
    try:
        data = json.loads(graph_path.read_text(encoding="utf-8"))
    except Exception:
        return 0
    if not isinstance(data, dict):
        return 0
    stale = set(stale_sources)
    links_key = "links" if "links" in data else "edges"
    nodes = [n for n in data.get("nodes", []) if isinstance(n, dict)]
    kept_nodes = [n for n in nodes if n.get("source_file") not in stale]
    removed_ids = {
        n.get("id") for n in nodes if n.get("source_file") in stale
    }
    n_removed = len(nodes) - len(kept_nodes)
    kept_edges = [
        e for e in data.get(links_key, [])
        if isinstance(e, dict)
        and e.get("source_file") not in stale
        and e.get("source") not in removed_ids
        and e.get("target") not in removed_ids
    ]
    kept_hyper = [
        h for h in data.get("hyperedges", [])
        if isinstance(h, dict) and h.get("source_file") not in stale
    ]
    if n_removed == 0 and len(kept_edges) == len(data.get(links_key, [])) and (
        len(kept_hyper) == len(data.get("hyperedges", []))
    ):
        return 0
    data["nodes"] = kept_nodes
    data[links_key] = kept_edges
    if "hyperedges" in data:
        data["hyperedges"] = kept_hyper
    from sprawl.export import backup_if_protected as _backup
    _backup(graph_path.parent)
    from sprawl.paths import write_json_atomic
    write_json_atomic(graph_path, data, indent=2)
    return n_removed


class _StageTimer:
    """Print per-stage wall-clock timings to stderr when --timing is set (#1490).

    Monotonic (perf_counter), diagnostic-only: emits ``[sprawl timing] <stage>:
    N.Ns`` after each stage and a final total. Off by default, so normal output is
    byte-identical and machine-read stdout is untouched.
    """

    def __init__(self, enabled: bool) -> None:
        import time as _time
        self._now = _time.perf_counter
        self.enabled = enabled
        self.start = self._now()
        self._last = self.start

    def mark(self, stage: str) -> None:
        now = self._now()
        if self.enabled:
            print(f"[sprawl timing] {stage}: {now - self._last:.1f}s", file=sys.stderr)
        self._last = now

    def total(self) -> None:
        if self.enabled:
            print(f"[sprawl timing] total: {self._now() - self.start:.1f}s", file=sys.stderr)
def _enforce_graph_size_cap_or_exit(gp: Path) -> None:
    """Reject oversized graph files before parsing (CLI exit-on-fail flavor).

    Delegates to ``sprawl.security.check_graph_file_size_cap`` and turns the
    raised ``ValueError`` into a CLI-style ``error: ...`` message + exit 1.
    Use this from ``__main__.py`` subcommands that already use the ``print +
    sys.exit(1)`` idiom. Library/MCP/loader callers (``serve._load_graph``,
    ``build``, ``benchmark``, ``tree_html``, ``callflow_html``, ``prs``,
    ``global_graph``, ``watch``, ``export``) call the security helper directly
    and let the ``ValueError`` propagate.
    """
    from sprawl.security import check_graph_file_size_cap
    try:
        check_graph_file_size_cap(gp)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
def _hook_strict_enabled(flag: bool) -> bool:
    """Resolve strict mode: SPRAWL_HOOK_STRICT env overrides the baked-in flag
    (truthy forces on without a reinstall, falsy is the kill switch); unset defers
    to the flag the installed hook command carried."""
    v = os.environ.get("SPRAWL_HOOK_STRICT", "").strip().lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    return flag


def _touch_query_stamp(graph_path: "Path") -> None:
    """Record that sprawl oriented the agent recently, next to the queried graph.
    The strict guard suppresses its block while this stamp is fresh. Fail-silent."""
    try:
        from sprawl.paths import write_text_atomic
        stamp = Path(graph_path).parent / "cache" / "last_query_stamp"
        stamp.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(stamp, str(time.time()))
    except Exception:
        pass


def _query_stamp_fresh() -> bool:
    """True if a query/explain/path ran within SPRAWL_HOOK_STRICT_TTL (default
    1800s) — recent orientation, so strict mode does not block this read."""
    from sprawl.paths import out_path
    try:
        ttl = float(os.environ.get("SPRAWL_HOOK_STRICT_TTL", "1800"))
        return (time.time() - out_path("cache", "last_query_stamp").stat().st_mtime) < ttl
    except Exception:
        return False


def _mark_session_denied(session_id: str) -> bool:
    """Atomically claim a one-time strict block for this session. Returns True only
    on the FIRST call for a given session id (O_EXCL create wins once); every later
    call — or any error — returns False, so a session is blocked at most once and an
    agent can never be stranded. Best-effort GC of markers older than 24h."""
    from sprawl.paths import out_path
    sid = re.sub(r"[^A-Za-z0-9_-]", "_", str(session_id))[:64]
    if not sid:
        return False
    try:
        d = out_path("cache", "hook_sessions")
        d.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(d / f"{sid}.denied"), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        os.close(fd)
        try:
            cutoff = time.time() - 86400
            for entry in os.scandir(d):
                try:
                    if entry.stat().st_mtime < cutoff:
                        os.unlink(entry.path)
                except OSError:
                    pass
        except OSError:
            pass
        return True
    except FileExistsError:
        return False
    except Exception:
        return False


def _run_hook_guard(kind: str, strict: bool = False) -> None:
    """Shell-agnostic PreToolUse guard (#522).

    Reads the tool-call JSON from stdin and, when a fresh in-project knowledge graph
    exists, nudges the agent to use sprawl instead of grepping/reading raw files.
    Replaces the old inline bash hooks that failed to parse on Windows.

    Fails open everywhere: any error, or a non-matching tool call, prints nothing
    and the caller exits 0, so a legitimate tool call is never blocked by a bug.

    In strict mode (opt-in, Claude Code Read only) the FIRST raw read of indexed,
    in-project, fresh code per session is DENIED with a redirect to `sprawl query`
    (permissionDecision), then downgrades to the soft nudge — it fires at most once
    per session and can never strand the agent. Search (Bash) and Glob stay
    nudge-only: a compound shell command has no single parseable target and blocking
    file listing would strand navigation. #1840: reads of out-of-project files are
    ignored, and a graph that is stale for the target file softens to a non-mandatory
    nudge instead of blocking or demanding.
    """
    from sprawl.paths import out_path, SPRAWL_OUT_NAME
    # Gemini's BeforeTool hook takes no stdin and must ALWAYS return a decision so
    # the tool is never blocked; the graph nudge is appended only when a graph
    # exists. Handled before the stdin read below (which the search/read guards need).
    if kind == "gemini":
        payload = {"decision": "allow"}
        try:
            if out_path("graph.json").is_file():
                payload["additionalContext"] = _GEMINI_NUDGE_TEXT
        except Exception:
            pass
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
        return
    try:
        d = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
    except Exception:
        return
    if not isinstance(d, dict):
        return
    t = d.get("tool_input", d)
    if not isinstance(t, dict):
        return
    try:
        if kind == "search":
            cmd_str = str(t.get("command", "") or "")
            # Two input shapes reach this guard (matcher "Bash|Grep", #1986):
            # the Bash tool carries `command`, while Claude Code's dedicated
            # Grep tool carries `pattern` (plus optional path/glob) and no
            # command — a Grep call IS a content search by definition, so it
            # nudges whenever a graph exists. For Bash, keep matching the same
            # set the old `case` matched: *grep*, *ripgrep*, and rg/find/fd/
            # ack/ag as a token (name followed by a space). Nudge-only, even in
            # strict mode — see the docstring.
            is_grep_tool = not cmd_str and bool(t.get("pattern"))
            is_bash_search = any(tok in cmd_str for tok in (
                "grep", "ripgrep", "rg ", "find ", "fd ", "ack ", "ag "))
            if (is_grep_tool or is_bash_search) and out_path("graph.json").is_file():
                sys.stdout.write(_SEARCH_NUDGE)
        elif kind == "read":
            vals = [str(t.get("file_path") or ""), str(t.get("pattern") or ""), str(t.get("path") or "")]
            j = " ".join(vals).lower().replace("\\", "/")
            tails = [
                "." + seg.rsplit(".", 1)[-1]
                for v in vals if v
                for seg in [v.lower().replace("\\", "/").rsplit("/", 1)[-1]]
                if "." in seg
            ]
            under_out = "sprawl-out/" in j or (SPRAWL_OUT_NAME.lower() + "/") in j
            if under_out or not any(tl in _HOOK_SOURCE_EXTS for tl in tails):
                return
            # #1840 (a): skip files outside the graph's project. cwd (or
            # CLAUDE_PROJECT_DIR, which Claude Code sets) is the project root, since
            # the guard only triggers when graph.json exists relative to cwd. A path
            # candidate that resolves outside that root is out-of-project.
            root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
            try:
                root = root.resolve()
            except (OSError, RuntimeError):
                pass
            path_vals = [str(t.get("file_path") or ""), str(t.get("path") or "")]
            explicit = [v for v in path_vals if v]
            if explicit:
                in_project = False
                for v in explicit:
                    p = Path(v)
                    if not p.is_absolute():
                        in_project = True  # relative -> anchored at cwd == in project
                        break
                    try:
                        p.resolve().relative_to(root)
                        in_project = True
                        break
                    except (ValueError, OSError, RuntimeError):
                        continue
                if not in_project:
                    return
            # One stat for existence + mtime of the graph.
            try:
                gmtime = os.stat(str(out_path("graph.json"))).st_mtime
            except OSError:
                return
            # #1840 (b): stale-for-target -> soften, never block. The target file
            # changed after the last build, or watch flagged the tree.
            stale = False
            fp = str(t.get("file_path") or "")
            if fp:
                try:
                    stale = os.stat(fp).st_mtime > gmtime
                except OSError:
                    stale = False
            try:
                if out_path("needs_update").exists():
                    stale = True
            except Exception:
                pass
            if stale:
                sys.stdout.write(_READ_NUDGE_STALE)
                return
            # Strict block: Read tool only, first time per session, not recently
            # oriented, and the file is demonstrably indexed.
            tool_name = d.get("tool_name")
            if _hook_strict_enabled(strict) and tool_name in (None, "Read") \
                    and not _query_stamp_fresh() \
                    and _target_is_indexed(fp, root) \
                    and _mark_session_denied(str(d.get("session_id") or "")):
                sys.stdout.write(_READ_DENY)
                return
            sys.stdout.write(_READ_NUDGE)
    except Exception:
        pass


def _target_is_indexed(file_path: str, root: "Path") -> bool:
    """Guard the strict deny: only block a read of a file the graph actually indexes.
    Reads manifest.json (cheap, capped); on any doubt (missing/corrupt/oversized
    manifest, unresolvable path) returns True so the once-per-session deny still
    applies — that block is self-limiting, so erring toward it is safe."""
    from sprawl.paths import out_path
    if not file_path:
        return True
    try:
        mp = out_path("manifest.json")
        st = mp.stat()
        if st.st_size > 2_000_000:
            return True
        manifest = json.loads(mp.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or not manifest:
            return True
        p = Path(file_path)
        rels = set()
        try:
            rels.add(p.resolve().relative_to(root).as_posix())
        except (ValueError, OSError, RuntimeError):
            pass
        rels.add(p.name)
        keys = {str(k).replace("\\", "/") for k in manifest}
        abskey = str(p).replace("\\", "/")
        return abskey in keys or any(r and (r in keys or any(k.endswith("/" + r) or k == r for k in keys)) for r in rels)
    except Exception:
        return True
def _clone_repo(
    url: str, branch: str | None = None, out_dir: Path | None = None,
    *, full_history: bool = False,
) -> Path:
    """Clone a GitHub repo to a local cache dir and return the path.

    Clones into ~/.sprawl/repos/<owner>/<repo> by default so repeated
    runs on the same URL reuse the existing clone (git pull instead of clone).

    ``full_history`` drops the ``--depth 1`` this has always used, and
    un-shallows an existing shallow clone in place. `sprawl biography`
    (PRD M5) needs it and nothing else does: a depth-1 clone has exactly one
    commit, so every history-derived section of a biography — scars, eras, the
    graveyard, the age in the hero — would come out empty or, worse, confidently
    wrong. Default stays False so `sprawl clone` keeps its cheap behaviour.
    """
    import subprocess as _sp
    import re as _re

    # Normalise URL — strip trailing .git if present
    url = url.rstrip("/")
    if not url.endswith(".git"):
        git_url = url + ".git"
    else:
        git_url = url
        url = url[:-4]

    # Extract owner/repo from URL
    m = _re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?$", url)
    if not m:
        print(f"error: not a recognised GitHub URL: {url}", file=sys.stderr)
        sys.exit(1)
    owner, repo = m.group(1), m.group(2)

    if out_dir:
        dest = out_dir
    else:
        dest = Path.home() / ".sprawl" / "repos" / owner / repo

    if branch and branch.startswith("-"):
        print(f"error: invalid branch name: {branch!r}", file=sys.stderr)
        sys.exit(1)

    if dest.exists():
        print(f"Repo already cloned at {dest} - pulling latest...", flush=True)
        if full_history and (dest / ".git" / "shallow").exists():
            # A previous `sprawl clone` left a depth-1 checkout here. Deepen
            # it rather than re-cloning: --unshallow fetches only the commits
            # that are missing.
            print("Existing clone is shallow - fetching full history...", flush=True)
            unshallow = _sp.run(
                ["git", "-C", str(dest), "fetch", "--unshallow", "--tags"],
                capture_output=True, text=True,
            )
            if unshallow.returncode != 0:
                print(
                    f"warning: could not un-shallow the clone:\n{unshallow.stderr}",
                    file=sys.stderr,
                )
        cmd = ["git", "-C", str(dest), "pull"]
        if branch:
            cmd += ["origin", "--", branch]
        result = _sp.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            print(f"warning: git pull failed:\n{result.stderr}", file=sys.stderr)
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        print(f"Cloning {url} -> {dest} ...", flush=True)
        cmd = ["git", "clone"]
        if not full_history:
            cmd += ["--depth", "1"]
        if branch:
            cmd += ["--branch", branch]
        cmd += ["--", git_url, str(dest)]
        result = _sp.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            print(f"error: git clone failed:\n{result.stderr}", file=sys.stderr)
            sys.exit(1)

    print(f"Ready at: {dest}", flush=True)
    return dest


def _reenter_main() -> None:
    from sprawl.__main__ import main
    main()


def dispatch_command(cmd: str) -> None:
    if cmd == "provider":
        from sprawl.llm import _custom_providers_path, BACKENDS
        import json as _json
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        global_path = _custom_providers_path(global_=True)

        if subcmd == "list":
            global_path.parent.mkdir(parents=True, exist_ok=True)
            existing: dict = {}
            if global_path.is_file():
                try:
                    existing = _json.loads(global_path.read_text(encoding="utf-8"))
                except Exception:
                    pass
            if not existing:
                print("No custom providers registered.")
            else:
                for name in existing:
                    print(f"  {name}  ({existing[name].get('base_url', '')})")

        elif subcmd == "show":
            name = sys.argv[3] if len(sys.argv) > 3 else ""
            if not name:
                print("Usage: sprawl provider show <name>", file=sys.stderr)
                sys.exit(1)
            existing = {}
            if global_path.is_file():
                try:
                    existing = _json.loads(global_path.read_text(encoding="utf-8"))
                except Exception:
                    pass
            if name not in existing:
                print(f"Provider '{name}' not found.", file=sys.stderr)
                sys.exit(1)
            print(_json.dumps({name: existing[name]}, indent=2))

        elif subcmd == "add":
            args = sys.argv[3:]
            name = args[0] if args and not args[0].startswith("-") else ""
            if not name:
                print("Usage: sprawl provider add <name> --base-url URL --default-model MODEL --env-key KEY", file=sys.stderr)
                sys.exit(1)
            if name in BACKENDS:
                print(f"Error: '{name}' is a built-in provider and cannot be overridden.", file=sys.stderr)
                sys.exit(1)
            base_url = ""
            default_model = ""
            env_key = ""
            pricing_input = 0.0
            pricing_output = 0.0
            i = 1
            while i < len(args):
                a = args[i]
                if a == "--base-url" and i + 1 < len(args):
                    base_url = args[i + 1]; i += 2
                elif a.startswith("--base-url="):
                    base_url = a.split("=", 1)[1]; i += 1
                elif a == "--default-model" and i + 1 < len(args):
                    default_model = args[i + 1]; i += 2
                elif a.startswith("--default-model="):
                    default_model = a.split("=", 1)[1]; i += 1
                elif a == "--env-key" and i + 1 < len(args):
                    env_key = args[i + 1]; i += 2
                elif a.startswith("--env-key="):
                    env_key = a.split("=", 1)[1]; i += 1
                elif a == "--pricing-input" and i + 1 < len(args):
                    pricing_input = float(args[i + 1]); i += 2
                elif a == "--pricing-output" and i + 1 < len(args):
                    pricing_output = float(args[i + 1]); i += 2
                else:
                    i += 1
            if not base_url or not default_model or not env_key:
                print("Error: --base-url, --default-model, and --env-key are required.", file=sys.stderr)
                sys.exit(1)
            from sprawl.llm import provider_base_url_ok
            if not provider_base_url_ok(base_url, name):
                print(f"Error: refusing to add provider with unsafe base_url {base_url!r}.", file=sys.stderr)
                sys.exit(1)
            global_path.parent.mkdir(parents=True, exist_ok=True)
            existing = {}
            if global_path.is_file():
                try:
                    existing = _json.loads(global_path.read_text(encoding="utf-8"))
                except Exception:
                    pass
            existing[name] = {
                "base_url": base_url,
                "default_model": default_model,
                "env_key": env_key,
                "pricing": {"input": pricing_input, "output": pricing_output},
                "temperature": 0,
            }
            global_path.write_text(_json.dumps(existing, indent=2) + "\n", encoding="utf-8")
            print(f"Provider '{name}' added. Use with: sprawl extract . --backend {name}")

        elif subcmd == "remove":
            name = sys.argv[3] if len(sys.argv) > 3 else ""
            if not name:
                print("Usage: sprawl provider remove <name>", file=sys.stderr)
                sys.exit(1)
            existing = {}
            if global_path.is_file():
                try:
                    existing = _json.loads(global_path.read_text(encoding="utf-8"))
                except Exception:
                    pass
            if name not in existing:
                print(f"Provider '{name}' not found.", file=sys.stderr)
                sys.exit(1)
            del existing[name]
            global_path.write_text(_json.dumps(existing, indent=2) + "\n", encoding="utf-8")
            print(f"Provider '{name}' removed.")

        else:
            print("Usage: sprawl provider [add|list|show|remove]", file=sys.stderr)
            if subcmd:
                sys.exit(1)
    elif cmd == "prs":
        from sprawl.prs import cmd_prs
        cmd_prs(sys.argv[2:])
    elif cmd == "hook":
        from sprawl.hooks import (
            install as hook_install,
            uninstall as hook_uninstall,
            status as hook_status,
        )

        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd == "install":
            print(hook_install(Path(".")))
        elif subcmd == "uninstall":
            print(hook_uninstall(Path(".")))
        elif subcmd == "status":
            print(hook_status(Path(".")))
        else:
            print("Usage: sprawl hook [install|uninstall|status]", file=sys.stderr)
            sys.exit(1)
    elif cmd == "query":
        if len(sys.argv) < 3:
            print("Usage: sprawl query \"<question>\" [--dfs] [--context C] [--budget N] [--graph path]", file=sys.stderr)
            sys.exit(1)
        from sprawl.serve import _query_graph_text
        from sprawl.security import sanitize_label
        from networkx.readwrite import json_graph
        from sprawl import querylog

        question = sys.argv[2]
        use_dfs = "--dfs" in sys.argv
        budget = 2000
        graph_path = _default_graph_path()
        context_filters: list[str] = []
        args = sys.argv[3:]
        i = 0
        while i < len(args):
            if args[i] == "--budget" and i + 1 < len(args):
                try:
                    budget = int(args[i + 1])
                except ValueError:
                    print(f"error: --budget must be an integer", file=sys.stderr)
                    sys.exit(1)
                i += 2
            elif args[i].startswith("--budget="):
                try:
                    budget = int(args[i].split("=", 1)[1])
                except ValueError:
                    print(f"error: --budget must be an integer", file=sys.stderr)
                    sys.exit(1)
                i += 1
            elif args[i] == "--context" and i + 1 < len(args):
                context_filters.append(args[i + 1])
                i += 2
            elif args[i].startswith("--context="):
                context_filters.append(args[i].split("=", 1)[1])
                i += 1
            elif args[i] == "--graph" and i + 1 < len(args):
                graph_path = args[i + 1]
                i += 2
            else:
                i += 1
        gp = Path(graph_path).resolve()
        if not gp.exists():
            print(f"error: graph file not found: {gp}", file=sys.stderr)
            sys.exit(1)
        if not gp.suffix == ".json":
            print(f"error: graph file must be a .json file", file=sys.stderr)
            sys.exit(1)
        _enforce_graph_size_cap_or_exit(gp)
        try:
            import json as _json
            import networkx as _nx

            _raw = _json.loads(gp.read_text(encoding="utf-8"))
            if "links" not in _raw and "edges" in _raw:
                _raw = dict(_raw, links=_raw["edges"])
            # `query` deliberately keeps the graph undirected (unlike `path` /
            # `explain`, which force directed=True): BFS/DFS here must explore
            # both callers and callees of the seed node to build useful
            # context, and forcing a DiGraph would make G.neighbors() return
            # successors only, silently dropping every caller-side result for
            # a seed with no outgoing edges. Direction is instead preserved
            # per-edge below (mirrors sprawl/build.py's _src/_tgt pattern)
            # so the *rendering* stays correct without narrowing traversal.
            # Keep in-file markers when present (#2309): unconditionally
            # overwriting them with source/target would clobber the true
            # direction of a link persisted in flipped endpoint order.
            _raw = dict(
                _raw,
                links=[
                    {
                        **link,
                        "_src": link.get("_src", link.get("source")),
                        "_tgt": link.get("_tgt", link.get("target")),
                    }
                    for link in _raw.get("links", [])
                ],
            )
            try:
                G = json_graph.node_link_graph(_raw, edges="links")
            except TypeError:
                G = json_graph.node_link_graph(_raw)
            try:
                from sprawl.build import graph_has_legacy_ids as _legacy
                if _legacy(_raw.get("nodes", [])):
                    print(
                        "[sprawl] note: this graph uses the pre-#1504 node-ID scheme; "
                        "rebuild with `sprawl extract --force` to get path-qualified IDs "
                        "(fixes same-name-file collisions).",
                        file=sys.stderr,
                    )
            except Exception:
                pass
        except Exception as exc:
            print(f"error: could not load graph: {exc}", file=sys.stderr)
            sys.exit(1)
        import time as _time
        _t0 = _time.perf_counter()
        _mode = "dfs" if use_dfs else "bfs"
        _status_line("query", question)
        _result = _query_graph_text(
            G,
            question,
            mode=_mode,
            depth=2,
            token_budget=budget,
            context_filters=context_filters,
        )
        querylog.log_query(
            kind="query",
            question=question,
            corpus=str(gp),
            result=_result,
            mode=_mode,
            depth=2,
            token_budget=budget,
            duration_ms=(_time.perf_counter() - _t0) * 1000,
        )
        _touch_query_stamp(gp)
        print(_result)
    elif cmd == "ask":
        # Answer-first counterpart to `query` (PRD M3). `query` prints the
        # subgraph it traversed; `ask` prints a <=250-word cited answer and puts
        # the node list behind --verbose. Same manual argv parsing as every
        # other subcommand.
        if len(sys.argv) < 3 or sys.argv[2].startswith("-"):
            print(
                'Usage: sprawl ask "<question>" [--graph path] [--repo-root path] '
                "[--verbose] [--no-llm] [--no-memory] [--backend X] [--model M] "
                "[--top-k N] [--budget N] [--depth N] [--json]",
                file=sys.stderr,
            )
            sys.exit(1)
        from sprawl import ask as _ask_mod
        from sprawl import querylog

        question = sys.argv[2]
        graph_path = _default_graph_path()
        repo_root: str | None = None
        verbose = False
        use_llm: bool | None = None
        ask_backend: str | None = None
        ask_model: str | None = None
        top_k = _ask_mod.DEFAULT_TOP_K
        ask_budget = _ask_mod.MAX_CONTEXT_TOKENS
        ask_depth = _ask_mod.DEFAULT_DEPTH
        as_json = False
        # PRD M6 T6.3: the work-memory signal is on by default (that is the
        # flywheel), and --no-memory answers as if nothing had ever been marked.
        use_memory = True

        def _ask_int(raw: str, flag: str) -> int:
            try:
                return int(raw)
            except ValueError:
                print(f"error: {flag} must be an integer", file=sys.stderr)
                sys.exit(1)

        args = sys.argv[3:]
        i = 0
        while i < len(args):
            a = args[i]
            if a == "--graph" and i + 1 < len(args):
                graph_path = args[i + 1]; i += 2
            elif a.startswith("--graph="):
                graph_path = a.split("=", 1)[1]; i += 1
            elif a == "--repo-root" and i + 1 < len(args):
                repo_root = args[i + 1]; i += 2
            elif a.startswith("--repo-root="):
                repo_root = a.split("=", 1)[1]; i += 1
            elif a in ("--verbose", "-v"):
                verbose = True; i += 1
            elif a == "--no-llm":
                use_llm = False; i += 1
            elif a in ("--no-memory", "--no-learning"):
                use_memory = False; i += 1
            elif a == "--backend" and i + 1 < len(args):
                ask_backend = args[i + 1]; i += 2
            elif a.startswith("--backend="):
                ask_backend = a.split("=", 1)[1]; i += 1
            elif a == "--model" and i + 1 < len(args):
                ask_model = args[i + 1]; i += 2
            elif a.startswith("--model="):
                ask_model = a.split("=", 1)[1]; i += 1
            elif a == "--top-k" and i + 1 < len(args):
                top_k = _ask_int(args[i + 1], "--top-k"); i += 2
            elif a.startswith("--top-k="):
                top_k = _ask_int(a.split("=", 1)[1], "--top-k"); i += 1
            elif a == "--budget" and i + 1 < len(args):
                ask_budget = _ask_int(args[i + 1], "--budget"); i += 2
            elif a.startswith("--budget="):
                ask_budget = _ask_int(a.split("=", 1)[1], "--budget"); i += 1
            elif a == "--depth" and i + 1 < len(args):
                ask_depth = _ask_int(args[i + 1], "--depth"); i += 2
            elif a.startswith("--depth="):
                ask_depth = _ask_int(a.split("=", 1)[1], "--depth"); i += 1
            elif a == "--json":
                as_json = True; i += 1
            else:
                i += 1
        gp = Path(graph_path).resolve()
        if not gp.exists():
            print(f"error: graph file not found: {gp}", file=sys.stderr)
            sys.exit(1)
        if gp.suffix != ".json":
            print("error: graph file must be a .json file", file=sys.stderr)
            sys.exit(1)
        _enforce_graph_size_cap_or_exit(gp)
        import time as _time
        _t0 = _time.perf_counter()
        _status_line("ask", question)
        _ask_repo_root = repo_root if repo_root else str(gp.parent.parent)
        try:
            _answer = _ask_mod.ask_graph_path(
                gp,
                question,
                repo_root=_ask_repo_root,
                top_k=top_k,
                depth=ask_depth,
                token_budget=ask_budget,
                use_llm=use_llm,
                backend=ask_backend,
                model=ask_model,
                learning=None if use_memory else False,
            )
        except Exception as exc:
            print(f"error: could not answer: {exc}", file=sys.stderr)
            sys.exit(1)
        # A7: touched files, deduplicated — feeds both the query-log's usage
        # aggregation (source_files/repo_root below) and the footer's own
        # "tokens vs. reading the files" estimate, computed the same way.
        _ask_source_files = sorted({s.source_file for s in _answer.used if s.source_file})
        if as_json:
            import json as _json
            print(_json.dumps(_ask_mod.answer_to_dict(_answer), indent=2))
        else:
            print(_ask_mod.format_answer(_answer, verbose=verbose), end="")
            _footer = querylog.format_usage_footer(
                nodes_used=len(_answer.used),
                result_text=_answer.answer,
                source_files=_ask_source_files,
                repo_root=_ask_repo_root,
            )
            if _footer:
                print(_footer)
        querylog.log_query(
            kind="ask",
            question=question,
            corpus=str(gp),
            result=_answer.answer,
            mode=_answer.mode,
            nodes_returned=len(_answer.used),
            depth=ask_depth,
            token_budget=ask_budget,
            duration_ms=(_time.perf_counter() - _t0) * 1000,
            source_files=_ask_source_files,
            repo_root=_ask_repo_root,
        )
        _touch_query_stamp(gp)
    elif cmd == "usage":
        # A7 (docs/plan/26-09-07-audit-launch.md): local usage counter over
        # sprawl/querylog.py's JSONL log — lookup count plus a rough,
        # clearly-labeled tokens-returned-vs-tokens-to-read-the-files
        # estimate. Named `usage`, not `stats`: `stats`/`graph_stats` already
        # means node/edge/community counts elsewhere in this CLI/MCP surface
        # (the `sprawl://stats` MCP resource, the `graph_stats` MCP tool), so
        # reusing that name here for a different kind of number would
        # collide in meaning even though no CLI command is literally named
        # `stats` today.
        from datetime import datetime as _datetime, timezone as _timezone
        from sprawl import querylog

        log_override: str | None = None
        since_raw: str | None = None
        as_json = False
        _u_args = sys.argv[2:]
        i = 0
        while i < len(_u_args):
            a = _u_args[i]
            if a == "--log" and i + 1 < len(_u_args):
                log_override = _u_args[i + 1]; i += 2
            elif a.startswith("--log="):
                log_override = a.split("=", 1)[1]; i += 1
            elif a == "--since" and i + 1 < len(_u_args):
                since_raw = _u_args[i + 1]; i += 2
            elif a.startswith("--since="):
                since_raw = a.split("=", 1)[1]; i += 1
            elif a == "--json":
                as_json = True; i += 1
            else:
                i += 1

        since_dt = None
        if since_raw:
            try:
                since_dt = _datetime.fromisoformat(since_raw)
                if since_dt.tzinfo is None:
                    since_dt = since_dt.replace(tzinfo=_timezone.utc)
            except ValueError:
                print(
                    f"error: --since must be an ISO 8601 timestamp (e.g. 2026-09-01), got '{since_raw}'",
                    file=sys.stderr,
                )
                sys.exit(1)

        summary = querylog.usage_summary(log_override, since=since_dt)

        if as_json:
            import json as _json
            print(_json.dumps(
                {
                    "enabled": summary.enabled,
                    "log_path": summary.log_path,
                    "total_lookups": summary.total_lookups,
                    "by_kind": summary.by_kind,
                    "tokens_returned_estimate": summary.tokens_returned_estimate,
                    "tokens_returned_sample_count": summary.tokens_returned_sample_count,
                    "tokens_full_files_estimate": summary.tokens_full_files_estimate,
                    "tokens_saved_estimate": summary.tokens_saved_estimate,
                    "tokens_saved_sample_count": summary.tokens_saved_sample_count,
                },
                indent=2,
            ))
        else:
            print("sprawl usage (local estimate — nothing here leaves this machine)\n")
            if not summary.enabled:
                print("Query logging is disabled (the default). Enable it with SPRAWL_QUERY_LOG_ENABLE=1")
                print("or SPRAWL_QUERY_LOG=<path> to start counting lookups. See docs/modules/memory.md.")
            else:
                print(f"Log: {summary.log_path}")
                print(f"Lookups logged: {summary.total_lookups}")
                for kind in sorted(summary.by_kind):
                    print(f"  {kind}: {summary.by_kind[kind]}")
                if summary.total_lookups == 0:
                    print("\nNo lookups logged yet.")
                else:
                    print(
                        f"\nEstimated tokens returned by sprawl: ~{summary.tokens_returned_estimate:,}"
                        f" (from {summary.tokens_returned_sample_count} lookup(s) with a recorded response)"
                    )
                    if summary.tokens_saved_sample_count:
                        print(
                            f"Estimated tokens to read the touched files in full: ~{summary.tokens_full_files_estimate:,}"
                            f" (from {summary.tokens_saved_sample_count} of those lookups where sprawl knows"
                            " which files were touched)"
                        )
                        print(f"Estimated savings: ~{summary.tokens_saved_estimate:,} tokens")
                    else:
                        print(
                            "\nNo lookups yet where sprawl knows which files were touched (currently tracked"
                            " for `ask` / MCP `ask` lookups) — run `sprawl ask` a few times."
                        )
            print("\nAll numbers are rough chars/4 estimates computed locally from the query log; nothing is sent anywhere.")

    elif cmd == "affected":
        if len(sys.argv) < 3:
            print("Usage: sprawl affected \"<node-or-label>\" [--relation R] [--depth N] [--graph path]", file=sys.stderr)
            sys.exit(1)
        from sprawl.affected import DEFAULT_AFFECTED_RELATIONS, format_affected, load_graph
        query = sys.argv[2]
        graph_path = _default_graph_path()
        depth = 2
        relations: list[str] = []
        args = sys.argv[3:]
        i = 0
        while i < len(args):
            if args[i] == "--graph" and i + 1 < len(args):
                graph_path = args[i + 1]
                i += 2
            elif args[i].startswith("--graph="):
                graph_path = args[i].split("=", 1)[1]
                i += 1
            elif args[i] == "--depth" and i + 1 < len(args):
                try:
                    depth = int(args[i + 1])
                except ValueError:
                    print("error: --depth must be an integer", file=sys.stderr)
                    sys.exit(1)
                i += 2
            elif args[i].startswith("--depth="):
                try:
                    depth = int(args[i].split("=", 1)[1])
                except ValueError:
                    print("error: --depth must be an integer", file=sys.stderr)
                    sys.exit(1)
                i += 1
            elif args[i] == "--relation" and i + 1 < len(args):
                relations.append(args[i + 1])
                i += 2
            elif args[i].startswith("--relation="):
                relations.append(args[i].split("=", 1)[1])
                i += 1
            else:
                i += 1
        gp = Path(graph_path).resolve()
        if not gp.exists():
            print(f"error: graph file not found: {gp}", file=sys.stderr)
            sys.exit(1)
        if not gp.suffix == ".json":
            print("error: graph file must be a .json file", file=sys.stderr)
            sys.exit(1)
        try:
            graph = load_graph(gp)
        except Exception as exc:
            print(f"error: could not load graph: {exc}", file=sys.stderr)
            sys.exit(1)
        _status_line("affected", query)
        print(
            format_affected(
                graph,
                query,
                relations=relations or DEFAULT_AFFECTED_RELATIONS,
                depth=depth,
            )
        )
    elif cmd == "why":
        # sprawl why "<path-or-node>" [--graph path] [--dir path] [--json]
        #
        # Launch audit suggested enhancement: join the excavated "why" for a
        # file (sprawl excavate/distill's why/gotchas/scars/deprecated fields)
        # with a pointer into its already-generated module-docs page (the
        # current-state "what"), assembled from data both already produce —
        # no new extraction, no LLM call here.
        if len(sys.argv) < 3:
            print('Usage: sprawl why "<path-or-node>" [--graph path] [--dir path] [--json]', file=sys.stderr)
            sys.exit(1)
        from sprawl.affected import load_graph
        from sprawl.why import format_why, why as _why, why_to_dict

        query = sys.argv[2]
        graph_path = _default_graph_path()
        dir_override: str | None = None
        as_json = False
        args = sys.argv[3:]
        i = 0
        while i < len(args):
            if args[i] == "--graph" and i + 1 < len(args):
                graph_path = args[i + 1]
                i += 2
            elif args[i].startswith("--graph="):
                graph_path = args[i].split("=", 1)[1]
                i += 1
            elif args[i] == "--dir" and i + 1 < len(args):
                dir_override = args[i + 1]
                i += 2
            elif args[i].startswith("--dir="):
                dir_override = args[i].split("=", 1)[1]
                i += 1
            elif args[i] == "--json":
                as_json = True
                i += 1
            else:
                i += 1
        gp = Path(graph_path).resolve()
        if not gp.exists():
            print(f"error: graph file not found: {gp}", file=sys.stderr)
            sys.exit(1)
        if gp.suffix != ".json":
            print("error: graph file must be a .json file", file=sys.stderr)
            sys.exit(1)
        _enforce_graph_size_cap_or_exit(gp)
        try:
            graph = load_graph(gp)
        except Exception as exc:
            print(f"error: could not load graph: {exc}", file=sys.stderr)
            sys.exit(1)
        _status_line("why", query)
        out_dir = Path(dir_override).expanduser() if dir_override is not None else gp.parent
        answer = _why(graph, query, out_dir=out_dir)
        if as_json:
            output = (
                json.dumps({"error": f"No unique node match for {query}"}, indent=2)
                if answer is None
                else json.dumps(why_to_dict(answer), indent=2)
            )
        else:
            output = format_why(graph, query, out_dir=out_dir)
        print(output)
        from sprawl import querylog
        querylog.log_query(
            kind="why",
            question=query,
            corpus=str(gp),
            result=output,
            nodes_returned=1 if answer is not None else 0,
        )
        _touch_query_stamp(gp)
    elif cmd in ("god-nodes", "god_nodes"):
        # god_nodes has long been an analyzer (analyze.py), an MCP tool, and a
        # README-advertised capability, but never a CLI subcommand — `sprawl
        # god_nodes` fell through to "unknown command" (#2004). Wire it as a
        # read-only graph query, mirroring `affected`.
        from sprawl.affected import load_graph
        from sprawl.analyze import god_nodes as _god_nodes
        from sprawl.security import sanitize_label as _sanitize_label
        graph_path = _default_graph_path()
        top_n = 10
        as_json = "--json" in sys.argv
        args = sys.argv[2:]
        i = 0
        while i < len(args):
            if args[i] == "--graph" and i + 1 < len(args):
                graph_path = args[i + 1]
                i += 2
            elif args[i].startswith("--graph="):
                graph_path = args[i].split("=", 1)[1]
                i += 1
            elif args[i] == "--top" and i + 1 < len(args):
                try:
                    top_n = int(args[i + 1])
                except ValueError:
                    print("error: --top must be an integer", file=sys.stderr)
                    sys.exit(1)
                i += 2
            elif args[i].startswith("--top="):
                try:
                    top_n = int(args[i].split("=", 1)[1])
                except ValueError:
                    print("error: --top must be an integer", file=sys.stderr)
                    sys.exit(1)
                i += 1
            else:
                i += 1
        gp = Path(graph_path).resolve()
        if not gp.exists():
            print(f"error: graph file not found: {gp}", file=sys.stderr)
            sys.exit(1)
        if not gp.suffix == ".json":
            print("error: graph file must be a .json file", file=sys.stderr)
            sys.exit(1)
        try:
            G = load_graph(gp)
        except Exception as exc:
            print(f"error: could not load graph: {exc}", file=sys.stderr)
            sys.exit(1)
        gods = _god_nodes(G, top_n=top_n)
        if as_json:
            print(json.dumps(gods, indent=2))
        else:
            print("God nodes (most connected):")
            for rank, n in enumerate(gods, 1):
                print(f"  {rank}. {_sanitize_label(str(n['label']))} - {n['degree']} edges")
    elif cmd == "save-result":
        # sprawl save-result --question Q --answer A [--type T] [--nodes N1 N2 ...]
        #                      [--outcome useful|dead_end|corrected] [--correction TEXT]
        import argparse as _ap

        p = _ap.ArgumentParser(prog="sprawl save-result")
        p.add_argument("--question", required=True)
        p.add_argument("--answer", default=None)
        p.add_argument("--answer-file", dest="answer_file", default=None)
        p.add_argument("--type", dest="query_type", default="query")
        p.add_argument("--nodes", nargs="*", default=[])
        p.add_argument("--outcome", choices=("useful", "dead_end", "corrected"), default=None)
        p.add_argument("--correction", default=None)
        p.add_argument("--memory-dir", default=str(Path(_SPRAWL_OUT) / "memory"))
        opts = p.parse_args(sys.argv[2:])
        if opts.answer_file:
            opts.answer = Path(opts.answer_file).read_text(encoding="utf-8").strip()
        elif not opts.answer:
            p.error("--answer or --answer-file is required")
        from sprawl.ingest import save_query_result as _sqr

        out = _sqr(
            question=opts.question,
            answer=opts.answer,
            memory_dir=Path(opts.memory_dir),
            query_type=opts.query_type,
            source_nodes=opts.nodes or None,
            outcome=opts.outcome,
            correction=opts.correction,
        )
        print(f"Saved to {out}")
    elif cmd == "capture":
        # sprawl capture [--note TEXT] [--asked T] [--decided T] [--constraint T]
        #                [--commit REF] [--force] [--hook on|off]
        #                [--git-notes on|off] [--keep-session] [--dry-run]
        #
        # Forward capture (PRD M6, T6.1): file the session's own context —
        # what was asked, what was decided, what constrained it — into
        # sprawl-out/memory/ alongside the Q&A results `save-result` writes.
        # Deterministic, no LLM. Everything captured is redacted first (T6.2).
        import argparse as _ap

        p = _ap.ArgumentParser(prog="sprawl capture")
        p.add_argument("--note", default=None,
                       help="append TEXT to the session note and exit (what an "
                            "agent calls mid-session; captured at the next commit)")
        p.add_argument("--asked", default=None)
        p.add_argument("--decided", default=None)
        p.add_argument("--constraint", action="append", default=[])
        p.add_argument("--commit", default="HEAD")
        p.add_argument("--out", default=str(_SPRAWL_OUT))
        p.add_argument("--root", default=".")
        p.add_argument("--force", action="store_true",
                       help="write a note even with no session context to capture")
        p.add_argument("--keep-session", action="store_true",
                       help="do not empty the session note after capturing it")
        p.add_argument("--hook", choices=("on", "off"), default=None,
                       help="turn capture on/off for hook-driven rebuilds")
        p.add_argument("--git-notes", dest="git_notes", choices=("on", "off"),
                       default=None,
                       help="mirror captured notes to refs/notes/sprawl "
                            "(DECIDE-3: off by default; the memory dir is the "
                            "source of truth)")
        p.add_argument("--dry-run", action="store_true",
                       help="print the note that would be written, write nothing")
        opts = p.parse_args(sys.argv[2:])

        from sprawl import capture as _cap

        _root = Path(opts.root)
        _outp = Path(opts.out)
        if not _outp.is_absolute():
            _outp = _root / _outp

        if opts.note is not None:
            _sp = _cap.write_session_note(_outp, opts.note)
            print(f"Session note appended -> {_sp}")
            return
        if opts.hook is not None or opts.git_notes is not None:
            _outp.mkdir(parents=True, exist_ok=True)
            if opts.hook is not None:
                _marker = _outp / _cap.CAPTURE_HOOK_MARKER
                if opts.hook == "on":
                    _marker.write_text(
                        "# Presence of this file turns on sprawl's forward-capture\n"
                        "# pass during hook-driven rebuilds (PRD M6).\n"
                        "# Remove it, or run `sprawl capture --hook off`, to turn it off.\n",
                        encoding="utf-8",
                    )
                    print(f"forward capture enabled for rebuilds ({_marker})")
                else:
                    _marker.unlink(missing_ok=True)
                    print("forward capture disabled for rebuilds")
            if opts.git_notes is not None:
                _marker = _outp / _cap.GIT_NOTES_MARKER
                if opts.git_notes == "on":
                    _marker.write_text(
                        "# Presence of this file mirrors each captured note to\n"
                        f"# {_cap.GIT_NOTES_REF} as well as sprawl-out/memory/ (DECIDE-3).\n"
                        "# Remove it, or run `sprawl capture --git-notes off`, to stop.\n",
                        encoding="utf-8",
                    )
                    print(f"git-notes mirroring enabled ({_cap.GIT_NOTES_REF})")
                else:
                    _marker.unlink(missing_ok=True)
                    print("git-notes mirroring disabled")
            return

        if opts.dry_run:
            _info = _cap.commit_info(_root, opts.commit)
            _commit_ctx = _cap.parse_commit_message(str(_info.get("message") or ""))
            _session = _cap.read_session_file(_outp / _cap.SESSION_FILE_NAME)
            _ctx = _cap.merge_context(
                {"asked": opts.asked or "", "decided": opts.decided or "",
                 "constraints": list(opts.constraint)},
                _cap.parse_context(_session),
                _commit_ctx,
            )
            _note, _kinds = _cap.build_capture_note(
                context=_ctx,
                subject=str(_commit_ctx.get("subject") or ""),
                commit=str(_info.get("sha") or ""),
                changed_files=list(_info.get("changed_files") or []),
            )
            print(_note, end="")
            if _kinds:
                print(f"\n[{len(_kinds)} credential pattern(s) redacted: "
                      f"{', '.join(sorted(_kinds))}]", file=sys.stderr)
            return

        _res = _cap.capture_commit(
            root=_root,
            out_dir=_outp,
            commit=opts.commit,
            asked=opts.asked,
            decided=opts.decided,
            constraints=opts.constraint or None,
            require_context=not opts.force,
            keep_session_file=opts.keep_session,
        )
        if _res.path is None:
            print(f"Nothing captured: {_res.skipped}")
        else:
            _extra = ""
            if _res.redacted:
                _extra += f" ({len(_res.redacted)} credential pattern(s) redacted)"
            if _res.mirrored:
                _extra += f" (mirrored to {_cap.GIT_NOTES_REF})"
            print(f"Captured -> {_res.path}{_extra}")
    elif cmd == "reflect":
        import argparse as _ap

        p = _ap.ArgumentParser(prog="sprawl reflect")
        p.add_argument("--memory-dir", default=str(Path(_SPRAWL_OUT) / "memory"))
        p.add_argument(
            "--out",
            default=str(Path(_SPRAWL_OUT) / "reflections" / "LESSONS.md"),
        )
        p.add_argument("--graph", default=None)
        p.add_argument("--analysis", default=None)
        p.add_argument("--labels", default=None)
        p.add_argument("--half-life-days", type=float, default=30.0,
                       help="signal weight halves every N days (default 30)")
        p.add_argument("--min-corroboration", type=int, default=2,
                       help="distinct useful results to promote a node to preferred (default 2)")
        p.add_argument("--if-stale", action="store_true",
                       help="skip when LESSONS.md is already newer than every input "
                            "(e.g. the git hook just refreshed it)")
        opts = p.parse_args(sys.argv[2:])
        from sprawl.reflect import reflect as _reflect, lessons_fresh as _lessons_fresh

        graph_arg = opts.graph
        if graph_arg is None:
            default_graph = Path(_SPRAWL_OUT) / "graph.json"
            if default_graph.exists():
                graph_arg = str(default_graph)

        _gp = Path(graph_arg) if graph_arg else None
        _analysis_path = None
        _labels_path = None
        if _gp is not None:
            _analysis_path = Path(opts.analysis) if opts.analysis else (
                _gp.parent / ".sprawl_analysis.json")
            _labels_path = Path(opts.labels) if opts.labels else (
                _gp.parent / ".sprawl_labels.json")

        if opts.if_stale and _lessons_fresh(
            Path(opts.out), Path(opts.memory_dir), _gp, _analysis_path, _labels_path
        ):
            print(f"Lessons already up to date -> {opts.out} (skipped; omit --if-stale to force)")
        else:
            out_path, agg = _reflect(
                memory_dir=Path(opts.memory_dir),
                out_path=Path(opts.out),
                graph_path=_gp,
                analysis_path=_analysis_path,
                labels_path=_labels_path,
                half_life_days=opts.half_life_days,
                min_corroboration=opts.min_corroboration,
            )
            c = agg["counts"]
            print(
                f"Reflected {agg['total']} memories "
                f"({c['useful']} useful, {c['dead_end']} dead ends, "
                f"{c['corrected']} corrected) -> {out_path}"
            )
    elif cmd == "path":
        if len(sys.argv) < 4:
            print(
                'Usage: sprawl path "<source>" "<target>" [--graph path]',
                file=sys.stderr,
            )
            sys.exit(1)
        from sprawl.serve import _pick_scored_endpoint, _score_nodes
        from networkx.readwrite import json_graph
        import networkx as _nx

        source_label = sys.argv[2]
        target_label = sys.argv[3]
        graph_path = _default_graph_path()
        args = sys.argv[4:]
        for i, a in enumerate(args):
            if a == "--graph" and i + 1 < len(args):
                graph_path = args[i + 1]
        gp = Path(graph_path).resolve()
        if not gp.exists():
            print(f"error: graph file not found: {gp}", file=sys.stderr)
            sys.exit(1)
        _enforce_graph_size_cap_or_exit(gp)
        _raw = json.loads(gp.read_text(encoding="utf-8"))
        if "links" not in _raw and "edges" in _raw:
            _raw = dict(_raw, links=_raw["edges"])
        # Force directed so the renderer can recover stored caller→callee
        # direction, and multigraph so exact-pair parallel links (e.g. a
        # `references` and a `calls` edge between the same two nodes) survive load
        # instead of being silently collapsed last-writer-wins — otherwise the
        # printed relation could be one the traversed pair doesn't actually
        # carry (#2074). Local to this read; serve's shared graph is untouched.
        _raw = {**_raw, "directed": True, "multigraph": True}
        try:
            G = json_graph.node_link_graph(_raw, edges="links")
        except TypeError:
            G = json_graph.node_link_graph(_raw)
        src_scored = _score_nodes(G, [t.lower() for t in source_label.split()])
        tgt_scored = _score_nodes(G, [t.lower() for t in target_label.split()])
        if not src_scored:
            print(f"No node matching '{source_label}' found.", file=sys.stderr)
            sys.exit(1)
        if not tgt_scored:
            print(f"No node matching '{target_label}' found.", file=sys.stderr)
            sys.exit(1)
        src_nid = _pick_scored_endpoint(G, src_scored, source_label)
        tgt_nid = _pick_scored_endpoint(G, tgt_scored, target_label)
        # Ambiguity guard: when both queries resolve to the same node, the
        # shortest path is trivially zero hops, which is almost never what the
        # caller wanted (see bug #828).
        if src_nid == tgt_nid:
            print(
                f"'{source_label}' and '{target_label}' both resolved to the same "
                f"node '{src_nid}'. Use a more specific label or the exact node ID.",
                file=sys.stderr,
            )
            sys.exit(1)
        for _name, _scored, _nid in (
            ("source", src_scored, src_nid),
            ("target", tgt_scored, tgt_nid),
        ):
            # A close runner-up only made the resolution ambiguous when the raw
            # score head is what got picked; a full-token override was chosen on
            # token coverage, not score, so the head's margin is irrelevant.
            if len(_scored) >= 2 and _nid == _scored[0][1]:
                _top, _runner = _scored[0][0], _scored[1][0]
                if _top > 0 and (_top - _runner) / _top < 0.10:
                    print(
                        f"warning: {_name} match was ambiguous "
                        f"(top score {_top:g}, runner-up {_runner:g})",
                        file=sys.stderr,
                    )
        # Deterministic shortest path (#2074): to_undirected(as_view=True)
        # iterates neighbors via a hash-seeded set union, so among equal-length
        # paths BFS returned an arbitrary route that varied per process. Build a
        # sorted, materialized undirected graph so neighbor order — and thus the
        # chosen path — is canonical for a given graph.json.
        _und = _nx.Graph()
        _und.add_nodes_from(sorted(G.nodes))
        _und.add_edges_from(sorted((min(u, v), max(u, v)) for u, v in G.edges()))
        try:
            path_nodes = _nx.shortest_path(_und, src_nid, tgt_nid)
        except (_nx.NetworkXNoPath, _nx.NodeNotFound):
            print(f"No path found between '{source_label}' and '{target_label}'.")
            sys.exit(0)
        hops = len(path_nodes) - 1
        segments = []
        from sprawl.build import edge_datas
        for i in range(len(path_nodes) - 1):
            u, v = path_nodes[i], path_nodes[i + 1]
            # Report the ACTUAL stored relation(s) of the traversed pair and
            # direction — never a fabricated `calls` (#2074). A pair may carry
            # several parallel relations; show all, and fall back to an honest
            # "related" when the stored edge has no relation.
            # Direction truth lives in the per-link _src/_tgt markers (#2309):
            # undirected NetworkX storage canonicalizes endpoint order, so the
            # persisted source/target arc can be flipped relative to the real
            # caller→callee direction. Recover it from _src when present, else
            # fall back to the loaded arc tail (markerless canonical files keep
            # today's behavior).
            fwd, bwd = [], []
            for a, b in ((u, v), (v, u)):
                if G.has_edge(a, b):
                    for d in edge_datas(G, a, b):
                        (fwd if d.get("_src", a) == u else bwd).append(d)
            datas = fwd or bwd
            forward = bool(fwd)
            rels = sorted({d.get("relation") for d in datas if d.get("relation")})
            rel = "/".join(rels) if rels else "related"
            confs = sorted({d.get("confidence") for d in datas if d.get("confidence")})
            conf_str = f" [{'/'.join(confs)}]" if confs else ""
            if i == 0:
                segments.append(G.nodes[u].get("label", u))
            if forward:
                segments.append(f"--{rel}{conf_str}--> {G.nodes[v].get('label', v)}")
            else:
                segments.append(f"<--{rel}{conf_str}-- {G.nodes[v].get('label', v)}")
        print(f"Shortest path ({hops} hops):\n  " + " ".join(segments))
        from sprawl import querylog
        querylog.log_query(
            kind="path",
            question=f"{sys.argv[2]} -> {sys.argv[3]}",
            corpus=str(gp),
            nodes_returned=hops,
        )
        _touch_query_stamp(gp)

    elif cmd == "explain":
        if len(sys.argv) < 3:
            print('Usage: sprawl explain "<node>" [--graph path]', file=sys.stderr)
            sys.exit(1)
        from sprawl.serve import _find_node, find_node_ambiguity
        from networkx.readwrite import json_graph

        label = sys.argv[2]
        graph_path = _default_graph_path()
        args = sys.argv[3:]
        for i, a in enumerate(args):
            if a == "--graph" and i + 1 < len(args):
                graph_path = args[i + 1]
        gp = Path(graph_path).resolve()
        if not gp.exists():
            print(f"error: graph file not found: {gp}", file=sys.stderr)
            sys.exit(1)
        _enforce_graph_size_cap_or_exit(gp)
        _raw = json.loads(gp.read_text(encoding="utf-8"))
        if "links" not in _raw and "edges" in _raw:
            _raw = dict(_raw, links=_raw["edges"])
        # Force directed so the renderer can recover stored caller→callee direction.
        _raw = {**_raw, "directed": True}
        try:
            G = json_graph.node_link_graph(_raw, edges="links")
        except TypeError:
            G = json_graph.node_link_graph(_raw)
        matches = _find_node(G, label)
        if not matches:
            print(f"No node matching '{label}' found.")
            sys.exit(0)
        rivals = find_node_ambiguity(G, label)
        if rivals:
            print(f"Ambiguous: '{label}' matches {len(rivals)} nodes in different files.")
            for rival in rivals:
                print(f"  {G.nodes[rival].get('source_file') or rival}")
                print(f"    id: {rival}")
            print("Retry with the repo-relative path or the full node id.")
            sys.exit(1)
        nid = matches[0]
        d = G.nodes[nid]
        print(f"Node: {d.get('label', nid)}")
        print(f"  ID:        {nid}")
        print(
            f"  Source:    {d.get('source_file', '')} {d.get('source_location', '')}".rstrip()
        )
        print(f"  Type:      {d.get('file_type', '')}")
        print(f"  Community: {d.get('community_name') or d.get('community', '')}")
        # Node-summaries RFC: a bounded, one-line "what is this" when the graph
        # has one (sprawl excavate, with or without --llm). `generated_by` is
        # only ever written by the LLM/hand-doc/captured paths (distill.py's
        # IntentRecord.to_node_attrs); a `summary` with no `generated_by` can
        # only have come from excavate.py's deterministic floor
        # (GENERATED_BY_DETERMINISTIC itself is written by github_enrich, not
        # by the summary path), so that's the honest default label rather than
        # leaving the reader to guess.
        _summary = d.get("summary")
        if isinstance(_summary, str) and _summary.strip():
            _generated_by = str(d.get("generated_by") or "")
            _provenance = {
                "excavation-llm": "LLM-derived",
                "excavation-deterministic": "deterministic",
                "hand-doc": "hand-authored",
                "captured": "captured from a session",
            }.get(_generated_by, "deterministic" if not _generated_by else _generated_by)
            print(f"  Summary:   {_summary.strip()} ({_provenance})")
        # Work-memory overlay: a derived experiential hint from `sprawl reflect`,
        # merged in display-only from the .sprawl_learning.json sidecar next to
        # graph.json. No line when the node has no overlay entry.
        try:
            from sprawl.reflect import load_learning_overlay as _llo
            from sprawl.security import sanitize_label as _sl
            _overlay = _llo(gp)
            _entry = _overlay.get(str(nid))
            if _entry:
                _status = _sl(str(_entry.get("status", "")))
                if _status == "contested":
                    _line = (f"  Lesson: contested (useful {_entry.get('uses', 0)} / "
                             f"dead-end {_entry.get('neg', 0)})")
                elif _status == "preferred":
                    _line = (f"  Lesson: preferred source (start here) — "
                             f"{_entry.get('uses', 0)} useful, score={_entry.get('score', 0)}")
                else:
                    _line = (f"  Lesson: {_status or 'tentative'} — "
                             f"{_entry.get('uses', 0)} useful, score={_entry.get('score', 0)}")
                if _entry.get("stale"):
                    _line += " [code changed since — re-verify]"
                print(_line)
        except Exception:
            pass
        print(f"  Degree:    {G.degree(nid)}")
        from sprawl.build import edge_data
        connections: list[tuple[str, str, dict]] = []  # (direction, neighbor_id, edge_data)
        # Classify by the edge's TRUE direction, not the loaded arc order:
        # a link persisted in flipped endpoint order carries its truth in the
        # per-edge _src marker (#2309). Markerless edges fall back to the arc
        # tail (today's behavior).
        for nb in G.successors(nid):
            _ed = edge_data(G, nid, nb)
            connections.append(
                ("out" if _ed.get("_src", nid) == nid else "in", nb, _ed)
            )
        for nb in G.predecessors(nid):
            _ed = edge_data(G, nb, nid)
            connections.append(
                ("in" if _ed.get("_src", nb) == nb else "out", nb, _ed)
            )
        if connections:
            print(f"\nConnections ({len(connections)}):")
            connections.sort(key=lambda c: G.degree(c[1]), reverse=True)
            for direction, nb, edata in connections[:20]:
                rel = edata.get("relation", "")
                conf = edata.get("confidence", "")
                arrow = "-->" if direction == "out" else "<--"
                # Append the edge's location — the actual call/import/reference
                # SITE (in the caller's file for an incoming call), not a def
                # line (#BUG1). Labeled by [rel] so the meaning is unambiguous.
                loc = edata.get("source_location") or ""
                sfile = edata.get("source_file") or ""
                at = f" {sfile}:{loc}" if loc else ""
                print(f"  {arrow} {G.nodes[nb].get('label', nb)} [{rel}] [{conf}]{at}")
            if len(connections) > 20:
                remainder = connections[20:]
                print(f"  ... and {len(remainder)} more")
                # #2009: a bare count silently hides the answer on high-degree
                # nodes ("who calls this, what's the impact?"). Group the cut
                # connections by direction + file so their shape is visible
                # without falling back to a repo-wide grep.
                by_file: dict[tuple[str, str], int] = {}
                for direction, _nb, edata in remainder:
                    sfile = edata.get("source_file") or "(unknown file)"
                    key = (direction, sfile)
                    by_file[key] = by_file.get(key, 0) + 1
                # Count desc, then (direction, file) so equal-count groups have a
                # byte-stable order (not the degree-derived insertion order).
                grouped = sorted(by_file.items(), key=lambda kv: (-kv[1], kv[0]))
                print("  Grouped by file:")
                for (direction, sfile), count in grouped[:20]:
                    arrow = "-->" if direction == "out" else "<--"
                    noun = "connection" if count == 1 else "connections"
                    print(f"    {arrow} {sfile}: {count} {noun}")
                if len(grouped) > 20:
                    print(f"    ... and {len(grouped) - 20} more files")
        from sprawl import querylog
        querylog.log_query(
            kind="explain",
            question=sys.argv[2],
            corpus=str(gp),
            nodes_returned=len(connections),
        )
        _touch_query_stamp(gp)

    elif cmd == "diagnose":
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd != "multigraph":
            print(
                "Usage: sprawl diagnose multigraph "
                "[--graph path] [--json] [--max-examples N] "
                "[--directed] [--undirected] [--extract-path path]",
                file=sys.stderr,
            )
            sys.exit(1)

        graph_path = Path(_default_graph_path())
        max_examples = 5
        directed: bool | None = None
        direction_flag: str | None = None
        json_output = False
        extract_path: Path | None = None

        i = 3
        while i < len(sys.argv):
            arg = sys.argv[i]
            if arg == "--graph":
                i += 1
                if i >= len(sys.argv):
                    print("error: --graph requires a path", file=sys.stderr)
                    sys.exit(1)
                graph_path = Path(sys.argv[i])
            elif arg == "--json":
                json_output = True
            elif arg == "--max-examples":
                i += 1
                if i >= len(sys.argv):
                    print("error: --max-examples requires an integer", file=sys.stderr)
                    sys.exit(1)
                try:
                    max_examples = int(sys.argv[i])
                except ValueError:
                    print("error: --max-examples requires an integer", file=sys.stderr)
                    sys.exit(1)
                if max_examples < 0:
                    print("error: --max-examples must be >= 0", file=sys.stderr)
                    sys.exit(1)
            elif arg == "--directed":
                if direction_flag == "undirected":
                    print(
                        "error: --directed and --undirected are mutually exclusive",
                        file=sys.stderr,
                    )
                    sys.exit(1)
                direction_flag = "directed"
                directed = True
            elif arg == "--undirected":
                if direction_flag == "directed":
                    print(
                        "error: --directed and --undirected are mutually exclusive",
                        file=sys.stderr,
                    )
                    sys.exit(1)
                direction_flag = "undirected"
                directed = False
            elif arg == "--extract-path":
                i += 1
                if i >= len(sys.argv):
                    print("error: --extract-path requires a path", file=sys.stderr)
                    sys.exit(1)
                extract_path = Path(sys.argv[i])
            else:
                print(f"error: unknown diagnose option {arg}", file=sys.stderr)
                sys.exit(1)
            i += 1

        from sprawl.diagnostics import (
            diagnose_file,
            format_diagnostic_json,
            format_diagnostic_report,
        )

        try:
            summary = diagnose_file(
                graph_path,
                directed=directed,
                root=Path(".").resolve(),
                max_examples=max_examples,
                extract_path=extract_path,
            )
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            sys.exit(1)

        if json_output:
            print(json.dumps(format_diagnostic_json(summary), indent=2))
        else:
            print(format_diagnostic_report(summary))

    elif cmd == "add":
        if len(sys.argv) < 3:
            print(
                "Usage: sprawl add <url> [--author Name] [--contributor Name] [--dir ./raw]",
                file=sys.stderr,
            )
            sys.exit(1)
        from sprawl.ingest import ingest as _ingest

        url = sys.argv[2]
        author: str | None = None
        contributor: str | None = None
        target_dir = Path("raw")
        args = sys.argv[3:]
        i = 0
        while i < len(args):
            if args[i] == "--author" and i + 1 < len(args):
                author = args[i + 1]
                i += 2
            elif args[i] == "--contributor" and i + 1 < len(args):
                contributor = args[i + 1]
                i += 2
            elif args[i] == "--dir" and i + 1 < len(args):
                target_dir = Path(args[i + 1])
                i += 2
            else:
                i += 1
        try:
            saved = _ingest(url, target_dir, author=author, contributor=contributor)
            print(f"Saved to {saved}")
            print("Run /sprawl --update in your AI assistant to update the graph.")
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            sys.exit(1)

    elif cmd == "watch":
        watch_path = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(".")
        if not watch_path.exists():
            print(f"error: path not found: {watch_path}", file=sys.stderr)
            sys.exit(1)
        from sprawl.watch import watch as _watch

        try:
            _watch(watch_path)
        except ImportError as exc:
            print(f"error: {exc}", file=sys.stderr)
            sys.exit(1)

    elif cmd in ("cluster-only", "label"):
        # `label` is `cluster-only` that always (re)generates community names with
        # the configured backend, even when a .sprawl_labels.json already exists.
        force_relabel = cmd == "label"
        # Mirror the tree/export arg-parsing pattern: walk argv so flags and
        # the optional positional path can appear in any order (#724).
        no_viz = "--no-viz" in sys.argv
        # WebGL (Sigma.js v3) is the default renderer as of PRD M1.2; --legacy-viz
        # opts back into the untouched vis-network exporter.
        legacy_viz = "--legacy-viz" in sys.argv
        no_label = "--no-label" in sys.argv
        missing_only = "--missing-only" in sys.argv
        co_timing = "--timing" in sys.argv
        _backend_arg = next((a for a in sys.argv if a.startswith("--backend=")), None)
        label_backend = _backend_arg.split("=", 1)[1] if _backend_arg else None
        _model_arg = next((a for a in sys.argv if a.startswith("--model=")), None)
        label_model = _model_arg.split("=", 1)[1] if _model_arg else None
        _min_cs_arg = next((a for a in sys.argv if a.startswith("--min-community-size=")), None)
        min_community_size = int(_min_cs_arg.split("=")[1]) if _min_cs_arg else 3
        args = sys.argv[2:]
        watch_path: Path | None = None
        graph_override: Path | None = None
        co_resolution: float = 1.0
        co_exclude_hubs: float | None = None
        label_max_concurrency: int = 4
        label_batch_size: int = 100
        i_arg = 0
        while i_arg < len(args):
            a = args[i_arg]
            if a == "--graph" and i_arg + 1 < len(args):
                graph_override = Path(args[i_arg + 1]); i_arg += 2
            elif a == "--backend" and i_arg + 1 < len(args):
                label_backend = args[i_arg + 1]; i_arg += 2
            elif a.startswith("--backend="):
                label_backend = a.split("=", 1)[1]; i_arg += 1
            elif a == "--model" and i_arg + 1 < len(args):
                label_model = args[i_arg + 1]; i_arg += 2
            elif a.startswith("--model="):
                label_model = a.split("=", 1)[1]; i_arg += 1
            elif a == "--resolution" and i_arg + 1 < len(args):
                co_resolution = float(args[i_arg + 1]); i_arg += 2
            elif a.startswith("--resolution="):
                co_resolution = float(a.split("=", 1)[1]); i_arg += 1
            elif a == "--exclude-hubs" and i_arg + 1 < len(args):
                co_exclude_hubs = float(args[i_arg + 1]); i_arg += 2
            elif a.startswith("--exclude-hubs="):
                co_exclude_hubs = float(a.split("=", 1)[1]); i_arg += 1
            elif a == "--max-concurrency" and i_arg + 1 < len(args):
                label_max_concurrency = int(args[i_arg + 1]); i_arg += 2
            elif a.startswith("--max-concurrency="):
                label_max_concurrency = int(a.split("=", 1)[1]); i_arg += 1
            elif a == "--batch-size" and i_arg + 1 < len(args):
                label_batch_size = int(args[i_arg + 1]); i_arg += 2
            elif a.startswith("--batch-size="):
                label_batch_size = int(a.split("=", 1)[1]); i_arg += 1
            elif a in ("--no-viz", "--legacy-viz", "--missing-only") or a.startswith("--min-community-size="):
                i_arg += 1
            elif a.startswith("--"):
                i_arg += 1
            elif watch_path is None:
                watch_path = Path(a); i_arg += 1
            else:
                i_arg += 1
        if watch_path is None:
            watch_path = Path(".")
        graph_json = graph_override if graph_override is not None else watch_path / _SPRAWL_OUT / "graph.json"
        if not graph_json.exists():
            print(
                f"error: no graph found at {graph_json} — run /sprawl first",
                file=sys.stderr,
            )
            sys.exit(1)
        from networkx.readwrite import json_graph as _jg
        from sprawl.build import build_from_json
        from sprawl.cluster import cluster, score_all, remap_communities_to_previous
        from sprawl.analyze import (
            god_nodes,
            surprising_connections,
            suggest_questions,
        )
        from sprawl.report import generate
        from sprawl.export import to_json, to_html, to_webgl_html

        stages = _StageTimer(co_timing)
        print("Loading existing graph...")
        # Solution 3 (#1019): don't hard-exit on an oversized graph.json here.
        # Core outputs (graph.json + GRAPH_REPORT.md) still get written; the
        # graph.html render below falls back to the community-aggregation view
        # (node_limit=5000) when over the cap.
        from sprawl.security import check_graph_file_size_cap as _check_cap
        _over_cap = False
        try:
            _check_cap(graph_json)
        except ValueError:
            _over_cap = True
            try:
                _over_cap_bytes = graph_json.stat().st_size
            except OSError:
                _over_cap_bytes = -1
            print(
                f"warning: graph.json exceeds cap ({_over_cap_bytes} bytes); "
                f"falling back to community-aggregation view (node_limit=5000)",
                file=sys.stderr,
            )
        _raw = json.loads(graph_json.read_text(encoding="utf-8"))
        _directed = bool(_raw.get("directed", False))
        G = build_from_json(_raw, directed=_directed)
        print(f"Graph: {G.number_of_nodes()} nodes, {G.number_of_edges()} edges")
        stages.mark("load")
        print("Re-clustering...")
        communities = cluster(G, resolution=co_resolution, exclude_hubs_percentile=co_exclude_hubs)
        # Mirror the watch/update path (#822): map new cids to prior ones by
        # node-overlap so the existing .sprawl_labels.json keeps attaching
        # to the same conceptual community after re-clustering. Without this,
        # labels follow raw cid index and become misaligned whenever the
        # graph has changed between labeling and cluster-only (#1027).
        previous_node_community = {
            n["id"]: n["community"]
            for n in _raw.get("nodes", [])
            if n.get("community") is not None and n.get("id") is not None
        }
        if previous_node_community:
            communities = remap_communities_to_previous(communities, previous_node_community)
        stages.mark("cluster")
        cohesion = score_all(G, communities)
        gods = god_nodes(G)
        surprises = surprising_connections(G, communities)
        stages.mark("analyze")
        # Where outputs (GRAPH_REPORT.md, re-clustered graph.json, labels,
        # analysis, html) land. When `--graph` points at a graph INSIDE a
        # sprawl-out/ dir (another project/tenant's output), write beside it,
        # not into a stray sprawl-out/ in the CWD (#1747). But when `--graph`
        # points at an arbitrary path — e.g. a `backup/graph.json` archived
        # before re-clustering (#934) — fall back to the CWD's sprawl-out/,
        # which is the restore-into-place workflow that test pins. The default
        # (no --graph) case already has graph_json under watch_path/sprawl-out.
        _out_name = Path(_SPRAWL_OUT).name
        if graph_override is not None and graph_json.parent.name == _out_name:
            out = graph_json.parent
        else:
            out = watch_path / _SPRAWL_OUT
        out.mkdir(parents=True, exist_ok=True)
        labels_path = out / ".sprawl_labels.json"
        existing_labels: dict[int, str] = {}
        if labels_path.exists():
            try:
                existing_labels = {
                    int(k): v
                    for k, v in json.loads(labels_path.read_text(encoding="utf-8")).items()
                    if isinstance(v, str)
                }
            except Exception:
                existing_labels = {}
        # Accumulate token usage from the labeling LLM calls so cluster-only mode
        # reports real cost instead of a hardcoded zero (#1694). Stays {0, 0} on
        # the reuse / no-label paths, which make no LLM calls.
        label_token_usage = {"input": 0, "output": 0}
        # #2073: a --no-label run produces only "Community N" placeholders.
        # Persisting them (plus a matching .sig) made the reuse branch treat them
        # as fresh forever, permanently blocking real labeling on later runs.
        placeholder_only = False
        if labels_path.exists() and not force_relabel:
            # Reuse saved labels, but don't blindly trust them: the graph may have
            # been re-scoped/re-clustered since labeling, in which case a cid now
            # covers a DIFFERENT community and its old (LLM) name is wrong (#label-stale).
            # Validate each community against the membership signature saved beside the
            # labels; any community that changed (or has no saved label) is renamed by
            # its current hub — deterministic and correct-by-construction — and the user
            # is told to `sprawl label` for fresh LLM names. Unchanged communities keep
            # their saved label. When no signature sidecar exists (labels predate this),
            # fall back to hub-filling only the communities missing a label.
            from sprawl.cluster import community_member_sigs, label_communities_by_hub
            sig_path = labels_path.parent / (labels_path.name + ".sig")
            saved_sigs: dict[int, str] = {}
            if sig_path.exists():
                try:
                    saved_sigs = {
                        int(k): v for k, v in
                        json.loads(sig_path.read_text(encoding="utf-8")).items()
                        if isinstance(v, str)
                    }
                except Exception:
                    saved_sigs = {}
            cur_sigs = community_member_sigs(communities)
            count_mismatch = len(existing_labels) != len(communities)
            labels = {}
            hub_labels: dict[int, str] | None = None
            changed = 0
            for cid in communities:
                # A persisted "Community {cid}" is a placeholder, not an earned
                # label — treat it as absent so the hub labeler replaces it and an
                # already-polluted sidecar (e.g. from a prior --no-label run) heals
                # instead of suppressing real labels forever (#2073).
                have_label = (
                    cid in existing_labels
                    and existing_labels[cid] != f"Community {cid}"
                )
                if saved_sigs:
                    # Precise: the membership signature tells us if this exact
                    # community changed since it was labeled.
                    fresh = have_label and saved_sigs.get(cid) == cur_sigs.get(cid)
                else:
                    # No signature sidecar (labels predate it). A differing community
                    # COUNT means the labels describe a different clustering, so a cid's
                    # old label can't be trusted; equal count is the best "same" signal.
                    fresh = have_label and not count_mismatch
                if fresh:
                    labels[cid] = existing_labels[cid]
                else:
                    if hub_labels is None:
                        hub_labels = label_communities_by_hub(G, communities)
                    labels[cid] = hub_labels[cid]
                    if have_label:
                        changed += 1
            if changed:
                print(
                    f"[sprawl] community set changed since labeling "
                    f"({len(existing_labels)} saved labels, {len(communities)} communities now; "
                    f"renamed {changed} community(ies) by their hub). "
                    f"Run `sprawl label` to refresh names with the LLM.",
                    file=sys.stderr,
                )
        elif no_label and not force_relabel:
            labels = {cid: f"Community {cid}" for cid in communities}
            placeholder_only = True
        else:
            # No labels file yet (or `sprawl label` forced a refresh). When run
            # standalone there is no orchestrating agent to do skill.md Step 5, so
            # auto-name communities rather than leave "Community N" (#1097).
            from sprawl.cluster import label_communities_by_hub
            from sprawl.llm import generate_community_labels
            print("Labeling communities...")
            # Deterministic, LLM-free base labels: name each community after its
            # highest-degree hub, so the report is readable even with no backend
            # (previously bare "Community N"). A configured LLM backend overrides these
            # with richer names below; its no-backend placeholder fallback does NOT.
            hub_labels = label_communities_by_hub(G, communities)
            label_communities_input = communities
            labels = dict(hub_labels)
            if missing_only:
                labels = {
                    cid: existing_labels.get(cid, hub_labels[cid])
                    for cid in communities
                }
                label_communities_input = {
                    cid: members
                    for cid, members in communities.items()
                    if cid not in existing_labels or existing_labels.get(cid) == f"Community {cid}"
                }
            generated_labels, _ = generate_community_labels(
                G, label_communities_input, backend=label_backend, model=label_model, gods=gods,
                max_concurrency=label_max_concurrency, batch_size=label_batch_size,
                usage_out=label_token_usage,
            )
            # Only let the LLM OVERRIDE where it produced a real name — its no-backend
            # fallback returns "Community {cid}" placeholders, which must not clobber
            # the deterministic hub labels.
            labels.update({
                cid: v for cid, v in generated_labels.items()
                if v and v != f"Community {cid}"
            })
        stages.mark("label")
        questions = suggest_questions(G, communities, labels)
        tokens = label_token_usage
        from sprawl.export import _git_head as _gh
        _commit = _gh()
        from sprawl.report import load_learning_for_report as _llfr
        from sprawl.report import load_drift_for_report as _ldfr
        # `drift=` explicitly, so a re-cluster cannot silently drop the `## Intent
        # drift` section from a report whose graph is still flagged. (generate()
        # also falls back to the graph's own node attributes, but reading the
        # persisted graph.json here is the same source `sprawl drift` wrote to.)
        report = generate(G, communities, cohesion, labels, gods, surprises,
                          {"warning": "cluster-only mode — file stats not available"},
                          tokens, str(watch_path), suggested_questions=questions,
                          min_community_size=min_community_size, built_at_commit=_commit,
                          learning=_llfr(out / "graph.json"),
                          drift=_ldfr(out / "graph.json"))
        (out / "GRAPH_REPORT.md").write_text(report, encoding="utf-8")
        stages.mark("report")
        from sprawl.export import backup_if_protected as _backup
        _backup(out)
        analysis = {
            "communities": {str(k): v for k, v in communities.items()},
            "cohesion": {str(k): v for k, v in cohesion.items()},
            "gods": gods,
            "surprises": surprises,
            "questions": questions,
        }
        (out / ".sprawl_analysis.json").write_text(
            json.dumps(analysis, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        to_json(G, communities, str(out / "graph.json"), community_labels=labels)
        # Don't persist placeholder-only labels (or their .sig): leaving the
        # sidecar absent lets a later run generate real labels instead of reading
        # back "Community N" as authoritative (#2073).
        if not placeholder_only:
            from sprawl.paths import write_json_atomic as _wja
            _wja(labels_path, {str(k): v for k, v in labels.items()}, ensure_ascii=False)
            # Membership signatures beside the labels so a later cluster-only can
            # detect which communities changed and avoid reusing a stale label
            # (see reuse above).
            from sprawl.cluster import community_member_sigs as _cms
            (labels_path.parent / (labels_path.name + ".sig")).write_text(
                json.dumps({str(k): v for k, v in _cms(communities).items()}), encoding="utf-8")

        # Mirror watch.py pattern: gate the HTML render so core outputs
        # (graph.json + GRAPH_REPORT.md) always land. Honor --no-viz explicitly;
        # otherwise fall back to ValueError handling so an oversized graph
        # doesn't crash the CLI mid-write and leave a stale graph.html on disk.
        html_target = out / "graph.html"
        if no_viz:
            if html_target.exists():
                html_target.unlink()
            stages.mark("export"); stages.total()
            print(f"Done - {len(communities)} communities. GRAPH_REPORT.md and graph.json updated (--no-viz; graph.html removed).")
        else:
            try:
                if legacy_viz:
                    # Over-cap fallback (#1019): force the community-aggregation
                    # path so an oversized graph still renders a usable graph.html.
                    _node_limit = 5000 if _over_cap else None
                    to_html(G, communities, str(html_target), community_labels=labels or None,
                            node_limit=_node_limit)
                else:
                    # Default (PRD M1.2): WebGL renderer, no node cap.
                    to_webgl_html(G, communities, str(html_target),
                                  community_labels=labels or None)
                stages.mark("export"); stages.total()
                print(f"Done - {len(communities)} communities. GRAPH_REPORT.md, graph.json and graph.html updated.")
            except ValueError as viz_err:
                if html_target.exists():
                    html_target.unlink()
                print(f"Skipped graph.html: {viz_err}")
                stages.mark("export"); stages.total()
                print(f"Done - {len(communities)} communities. GRAPH_REPORT.md and graph.json updated.")

    elif cmd == "update":
        force = os.environ.get("SPRAWL_FORCE", "").lower() in ("1", "true", "yes")
        no_cluster = False
        # None = fall through to SPRAWL_DRIFT / the per-repo marker file, so
        # `--drift` is an override rather than a second, competing switch.
        update_drift: bool | None = None
        args = sys.argv[2:]
        watch_arg: str | None = None
        for a in args:
            if a == "--force":
                force = True
                continue
            if a == "--no-cluster":
                no_cluster = True
                continue
            if a == "--drift":
                update_drift = True
                continue
            if a == "--no-drift":
                update_drift = False
                continue
            if a.startswith("-"):
                print(f"error: unknown update option: {a}", file=sys.stderr)
                sys.exit(2)
            if watch_arg is not None:
                print("error: update accepts at most one path argument", file=sys.stderr)
                sys.exit(2)
            watch_arg = a

        if watch_arg is not None:
            watch_path = Path(watch_arg)
        else:
            # Try to recover the scan root saved by the last full build
            saved = Path(_SPRAWL_OUT) / ".sprawl_root"
            if saved.exists():
                watch_path = Path(saved.read_text(encoding="utf-8").strip())
            else:
                watch_path = Path(".")
        if not watch_path.exists():
            print(f"error: path not found: {watch_path}", file=sys.stderr)
            sys.exit(1)
        from sprawl.watch import _rebuild_code

        print(f"Re-extracting code files in {watch_path} (no LLM needed)...")
        # Interactive CLI: block on the per-repo lock rather than skip, so the
        # user sees their explicit `sprawl update` complete instead of
        # exiting silently when a hook-driven rebuild happens to be running.
        ok = _rebuild_code(watch_path, force=force, no_cluster=no_cluster,
                           block_on_lock=True, drift=update_drift)
        if ok:
            print("Code graph updated. For doc/paper/image changes run /sprawl --update in your AI assistant.")
            if not (
                os.environ.get("GEMINI_API_KEY")
                or os.environ.get("GOOGLE_API_KEY")
                or os.environ.get("MOONSHOT_API_KEY")
                or os.environ.get("DEEPSEEK_API_KEY")
                or os.environ.get("SPRAWL_NO_TIPS")
            ):
                print("Tip: set GEMINI_API_KEY or GOOGLE_API_KEY to use Gemini for semantic extraction.")
        else:
            print(
                "Nothing to update or rebuild failed — check output above.",
                file=sys.stderr,
            )
            sys.exit(1)

    elif cmd == "hook-check":
        # Codex Desktop rejects hookSpecificOutput.additionalContext on PreToolUse.
        # Keep this as a cross-platform no-op so installed hooks never break Bash
        # tool calls. Graph guidance reaches the agent via AGENTS.md / skill instead.
        sys.exit(0)
    elif cmd == "hook-guard":
        # Shell-agnostic Claude/Codebuddy PreToolUse guard (#522). Replaces the old
        # inline-bash hooks that failed on Windows. Prints an additionalContext nudge
        # toward sprawl when a fresh in-project graph exists; always exits 0. In
        # strict mode (opt-in, `hook-guard read --strict`) it blocks the first raw
        # read per session via the JSON permissionDecision payload — never via exit
        # code — and downgrades to the nudge thereafter.
        _run_hook_guard(
            sys.argv[2] if len(sys.argv) > 2 else "",
            strict="--strict" in sys.argv[3:],
        )
        sys.exit(0)
    elif cmd == "check-update":
        if len(sys.argv) < 3:
            print("Usage: sprawl check-update <path>", file=sys.stderr)
            sys.exit(1)
        from sprawl.watch import check_update

        check_update(Path(sys.argv[2]).resolve())
        sys.exit(0)
    elif cmd == "tree":
        # Emit a D3 v7 collapsible-tree HTML view of graph.json:
        # expand-all / collapse-all / reset-view buttons, multi-line
        # wrapText labels with separately-coloured name + count,
        # depth-based palette, click-to-toggle subtree, hover inspector
        # showing top-K outbound edges per symbol.
        from typing import Optional as _Opt
        from sprawl.tree_html import write_tree_html, DEFAULT_MAX_CHILDREN
        graph_path = Path(_SPRAWL_OUT) / "graph.json"
        output_path: "_Opt[Path]" = None
        root: "_Opt[str]" = None
        max_children = DEFAULT_MAX_CHILDREN
        top_k_edges = 0
        project_label: "_Opt[str]" = None
        args = sys.argv[2:]
        i_arg = 0
        while i_arg < len(args):
            a = args[i_arg]
            if a == "--graph" and i_arg + 1 < len(args):
                graph_path = Path(args[i_arg + 1]); i_arg += 2
            elif a == "--output" and i_arg + 1 < len(args):
                output_path = Path(args[i_arg + 1]); i_arg += 2
            elif a == "--root" and i_arg + 1 < len(args):
                root = args[i_arg + 1]; i_arg += 2
            elif a == "--max-children" and i_arg + 1 < len(args):
                max_children = int(args[i_arg + 1]); i_arg += 2
            elif a == "--top-k-edges" and i_arg + 1 < len(args):
                top_k_edges = int(args[i_arg + 1]); i_arg += 2
            elif a == "--label" and i_arg + 1 < len(args):
                project_label = args[i_arg + 1]; i_arg += 2
            elif a in ("-h", "--help"):
                print("Usage: sprawl tree [--graph PATH] [--output HTML]")
                print("  --graph PATH         path to graph.json (default sprawl-out/graph.json)")
                print("  --output HTML        output path (default sprawl-out/GRAPH_TREE.html)")
                print("  --root PATH          filesystem root (default: longest common dir of all source_files)")
                print("  --max-children N     cap visible children per node (default 200)")
                print("  --top-k-edges N      pre-compute top-K outbound edges per symbol (default 12)")
                print("  --label NAME         project label shown in the page header")
                return
            else:
                i_arg += 1
        if not graph_path.is_file():
            print(f"error: graph.json not found at {graph_path}", file=sys.stderr)
            sys.exit(1)
        _enforce_graph_size_cap_or_exit(graph_path)
        if output_path is None:
            output_path = graph_path.parent / "GRAPH_TREE.html"
        out = write_tree_html(
            graph_path=graph_path, output_path=output_path,
            root=root, max_children=max_children,
            top_k_edges=top_k_edges, project_label=project_label,
        )
        size_kb = out.stat().st_size / 1024
        print(f"wrote {out} ({size_kb:.1f} KB)")
        print(f"open with: xdg-open {out}  (or file://{out.resolve()})")
        sys.exit(0)

    elif cmd == "merge-driver":
        # git merge driver for graph.json — takes (base, current, other) and writes
        # the union of current+other nodes/edges back to current. Exits 1 on
        # corrupt input so git surfaces the conflict instead of silently
        # accepting a poisoned merge (see F-005).
        # Usage: sprawl merge-driver %O %A %B  (set in .git/config merge driver)
        if len(sys.argv) < 5:
            print("Usage: sprawl merge-driver <base> <current> <other>", file=sys.stderr)
            sys.exit(1)
        _base_path, _current_path, _other_path = sys.argv[2], sys.argv[3], sys.argv[4]
        # Hard caps so a malicious or corrupted graph.json cannot exhaust memory
        # at parse time. 50 MB / 100k nodes are well above any realistic graph
        # (typical graphs are <5 MB / <50k nodes); anything larger should fail
        # the merge so a human can investigate.
        _MERGE_MAX_BYTES = 50 * 1024 * 1024
        _MERGE_MAX_NODES = 100_000
        import networkx as _nx
        from networkx.readwrite import json_graph as _jg
        def _load_graph(p: str):
            path_obj = Path(p)
            try:
                size = path_obj.stat().st_size
            except OSError as exc:
                raise RuntimeError(f"cannot stat {p}: {exc}") from exc
            if size > _MERGE_MAX_BYTES:
                raise RuntimeError(
                    f"graph.json {p} is {size} bytes, exceeds {_MERGE_MAX_BYTES}-byte cap"
                )
            data = json.loads(path_obj.read_text(encoding="utf-8"))
            # A committed raw (--no-cluster) graph stores edges under "edges";
            # parse via the shared links/edges-normalizing loader (#2212).
            from sprawl.paths import load_node_link_graph as _lnlg
            return _lnlg(data), data
        try:
            G_cur, _ = _load_graph(_current_path)
            G_oth, _ = _load_graph(_other_path)
        except Exception as exc:
            print(f"[sprawl merge-driver] error loading graphs: {exc}", file=sys.stderr)
            sys.exit(1)  # surface the conflict so git doesn't accept a corrupt merge
        merged = _nx.compose(G_cur, G_oth)
        if merged.number_of_nodes() > _MERGE_MAX_NODES:
            print(
                f"[sprawl merge-driver] merged graph has {merged.number_of_nodes()} nodes, "
                f"exceeds {_MERGE_MAX_NODES}-node cap; aborting merge.",
                file=sys.stderr,
            )
            sys.exit(1)
        try:
            out_data = _jg.node_link_data(merged, edges="links")
        except TypeError:
            out_data = _jg.node_link_data(merged)
        from sprawl.paths import write_json_atomic
        write_json_atomic(_current_path, out_data, indent=2)
        sys.exit(0)

    elif cmd == "merge-graphs":
        # sprawl merge-graphs graph1.json graph2.json ... --out merged.json
        args = sys.argv[2:]
        graph_paths: list[Path] = []
        out_path = Path(_SPRAWL_OUT) / "merged-graph.json"
        i = 0
        while i < len(args):
            if args[i] == "--out" and i + 1 < len(args):
                out_path = Path(args[i + 1])
                i += 2
            else:
                graph_paths.append(Path(args[i]))
                i += 1
        if len(graph_paths) < 2:
            print(
                "Usage: sprawl merge-graphs <graph1.json> <graph2.json> [...] [--out merged.json]",
                file=sys.stderr,
            )
            sys.exit(1)
        import networkx as _nx
        from networkx.readwrite import json_graph as _jg
        from sprawl.build import prefix_graph_for_global as _prefix, distinct_repo_tags as _repo_tags
        graphs = []
        for gp in graph_paths:
            if not gp.exists():
                print(f"error: not found: {gp}", file=sys.stderr)
                sys.exit(1)
            _enforce_graph_size_cap_or_exit(gp)
            data = json.loads(gp.read_text(encoding="utf-8"))
            # Normalize edges/links key before loading — sprawl writes "links"
            # via node_link_data but older runs may have used "edges" (#738).
            if "links" not in data and "edges" in data:
                data = dict(data, links=data["edges"])
            # Preserve stored edge direction across undirected node_link_graph (#2261).
            # Mirrors cli.py's query pattern and export.py's _src/_tgt restoration.
            # Keep in-file markers when present (#2309): unconditionally
            # overwriting them with source/target would clobber the true
            # direction of a link persisted in flipped endpoint order.
            data = dict(
                data,
                links=[
                    {
                        **link,
                        "_src": link.get("_src", link.get("source")),
                        "_tgt": link.get("_tgt", link.get("target")),
                    }
                    for link in data.get("links", [])
                ],
            )
            try:
                G = _jg.node_link_graph(data, edges="links")
            except TypeError:
                G = _jg.node_link_graph(data)
            graphs.append(G)
        # nx.compose requires all graphs to be the same type.  When input graphs
        # come from different sources (e.g. an AST-only run vs a full LLM run) one
        # may be a MultiGraph and another a Graph.  Normalise everything to Graph
        # (the sprawl default) by converting MultiGraphs with nx.Graph().
        def _to_simple(g: "_nx.Graph") -> "_nx.Graph":
            # nx.compose requires every graph to be the same type. Inputs may
            # disagree on BOTH axes — directed vs undirected, and multi vs simple
            # — because per-repo graph.json files are written by different extract
            # paths at different times. Normalise everything to a plain undirected
            # Graph (the merged cross-repo view is undirected anyway), which covers
            # DiGraph / MultiGraph / MultiDiGraph. Without this a directed input
            # crashed compose with "All graphs must be directed or undirected" (#1606).
            if type(g) is not _nx.Graph:
                return _nx.Graph(g)
            return g
        # Unique repo tag per graph. The bare `sprawl-out/..` dir name is not
        # unique across inputs (src/sprawl-out and frontend/src/sprawl-out both
        # → "src"), which collides same-stem node ids and silently merges unrelated
        # entities (#1729). distinct_repo_tags guarantees a distinct prefix per graph.
        repo_tags = _repo_tags(graph_paths)
        naive_tags = [gp.parent.parent.name for gp in graph_paths]
        if len(set(naive_tags)) != len(naive_tags):
            print(f"  note: repo dir names collide; using distinct tags: {', '.join(repo_tags)}")
        merged = _nx.Graph()
        for G, repo_tag in zip(graphs, repo_tags):
            prefixed = _to_simple(_prefix(G, repo_tag))
            merged = _nx.compose(merged, prefixed)
        try:
            out_data = _jg.node_link_data(merged, edges="links")
        except TypeError:
            out_data = _jg.node_link_data(merged)
        # Restore original edge direction from _src/_tgt markers (same pattern as export.py #563/#2261)
        for link in out_data.get("links", []):
            tsrc = link.pop("_src", None)
            ttgt = link.pop("_tgt", None)
            if tsrc is not None and ttgt is not None:
                link["source"] = tsrc
                link["target"] = ttgt
        out_path.parent.mkdir(parents=True, exist_ok=True)
        from sprawl.paths import write_json_atomic as _wja
        _wja(out_path, out_data, indent=2)
        print(f"Merged {len(graphs)} graphs -> {merged.number_of_nodes()} nodes, {merged.number_of_edges()} edges")
        print(f"Written to: {out_path}")

    elif cmd == "clone":
        if len(sys.argv) < 3:
            print(
                "Usage: sprawl clone <github-url> [--branch <branch>] [--out <dir>]",
                file=sys.stderr,
            )
            sys.exit(1)
        url = sys.argv[2]
        branch: str | None = None
        out_dir: Path | None = None
        args = sys.argv[3:]
        i = 0
        while i < len(args):
            if args[i] == "--branch" and i + 1 < len(args):
                branch = args[i + 1]
                i += 2
            elif args[i] == "--out" and i + 1 < len(args):
                out_dir = Path(args[i + 1])
                i += 2
            else:
                i += 1
        local_path = _clone_repo(url, branch=branch, out_dir=out_dir)
        print(local_path)

    elif cmd == "export":
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd not in ("html", "callflow-html", "obsidian", "wiki", "module-docs", "svg", "graphml", "neo4j", "falkordb"):
            print("Usage: sprawl export <format>", file=sys.stderr)
            print("  html      [--graph PATH] [--labels PATH] [--node-limit N] [--no-viz] [--legacy-viz]", file=sys.stderr)
            print("            (default: WebGL/Sigma.js renderer, no node cap; --legacy-viz uses the", file=sys.stderr)
            print("             old vis-network renderer, capped at 5000 nodes)", file=sys.stderr)
            print("  callflow-html [GRAPH|DIR] [--graph PATH] [--labels PATH] [--report PATH] [--sections PATH] [--output HTML]", file=sys.stderr)
            print("            [--lang auto|zh-CN|en] [--max-sections N] [--diagram-scale N]", file=sys.stderr)
            print("  obsidian  [--graph PATH] [--labels PATH] [--dir PATH]", file=sys.stderr)
            print("  wiki      [--graph PATH] [--labels PATH]", file=sys.stderr)
            print("  module-docs [--graph PATH] [--dir PATH] [--all]", file=sys.stderr)
            print("            docs/-style overview per source directory, built from the", file=sys.stderr)
            print("            intent fields `sprawl excavate` recovers (--all also emits", file=sys.stderr)
            print("            directories with nothing excavated yet)", file=sys.stderr)
            print("  svg       [--graph PATH] [--labels PATH]", file=sys.stderr)
            print("  graphml   [--graph PATH]", file=sys.stderr)
            print("  neo4j     [--graph PATH] [--push URI] [--user U] [--password P]", file=sys.stderr)
            print("            (or set NEO4J_PASSWORD instead of --password to keep it off argv)", file=sys.stderr)
            print("  falkordb  [--graph PATH] [--push URI] [--user U] [--password P]", file=sys.stderr)
            print("            (or set FALKORDB_PASSWORD instead of --password to keep it off argv)", file=sys.stderr)
            sys.exit(1)

        # Parse shared args
        args = sys.argv[3:]
        graph_path = Path(_SPRAWL_OUT) / "graph.json"
        graph_path_explicit = False
        labels_path = Path(_SPRAWL_OUT) / ".sprawl_labels.json"
        labels_path_explicit = False
        report_path = Path(_SPRAWL_OUT) / "GRAPH_REPORT.md"
        report_path_explicit = False
        sections_path: Path | None = None
        callflow_output: Path | None = None
        callflow_lang = "auto"
        callflow_max_sections = 15
        callflow_diagram_scale = 1.0
        callflow_max_diagram_nodes = 18
        callflow_max_diagram_edges = 24
        analysis_path = Path(_SPRAWL_OUT) / ".sprawl_analysis.json"
        node_limit = 5000
        no_viz = False
        # WebGL (Sigma.js v3) is the default renderer as of PRD M1.2; the old
        # vis-network exporter stays reachable, untouched, behind --legacy-viz.
        legacy_viz = False
        obsidian_dir = Path(_SPRAWL_OUT) / "obsidian"
        # T5.3: `export module-docs` shares obsidian's --dir flag; --all keeps
        # directories with nothing excavated yet.
        module_docs_all = False
        # Shared push-connection settings for the graph-database sinks (neo4j,
        # falkordb), parsed from the generic --push/--user/--password flags below.
        push_uri: str | None = None
        push_user = "neo4j"  # Neo4j default user; FalkorDB auth is optional and ignores it
        # F-031: prefer an env var so the password never appears on argv (visible
        # in `ps` output / shell history). The explicit --password flag still
        # overrides it. Each sink reads its own var: FALKORDB_PASSWORD for falkordb,
        # NEO4J_PASSWORD otherwise.
        push_password: str | None = (
            os.environ.get("FALKORDB_PASSWORD") if subcmd == "falkordb"
            else os.environ.get("NEO4J_PASSWORD")
        ) or None
        i = 0
        while i < len(args):
            a = args[i]
            if a == "--graph" and i + 1 < len(args):
                graph_path = Path(args[i + 1])
                graph_path_explicit = True
                i += 2
            elif a == "--labels" and i + 1 < len(args):
                labels_path = Path(args[i + 1])
                labels_path_explicit = True
                i += 2
            elif a == "--report" and i + 1 < len(args):
                report_path = Path(args[i + 1])
                report_path_explicit = True
                i += 2
            elif a == "--sections" and i + 1 < len(args):
                sections_path = Path(args[i + 1]); i += 2
            elif a == "--output" and i + 1 < len(args):
                callflow_output = Path(args[i + 1]).expanduser()
                if not callflow_output.is_absolute():
                    callflow_output = Path.cwd() / callflow_output
                i += 2
            elif a == "--lang" and i + 1 < len(args):
                callflow_lang = args[i + 1]; i += 2
            elif a == "--max-sections" and i + 1 < len(args):
                callflow_max_sections = int(args[i + 1]); i += 2
            elif a == "--diagram-scale" and i + 1 < len(args):
                callflow_diagram_scale = float(args[i + 1]); i += 2
            elif a == "--max-diagram-nodes" and i + 1 < len(args):
                callflow_max_diagram_nodes = int(args[i + 1]); i += 2
            elif a == "--max-diagram-edges" and i + 1 < len(args):
                callflow_max_diagram_edges = int(args[i + 1]); i += 2
            elif a in ("-h", "--help") and subcmd == "callflow-html":
                print("Usage: sprawl export callflow-html [GRAPH|DIR] [--graph PATH] [--labels PATH]")
                print("  --report PATH          path to GRAPH_REPORT.md")
                print("  --sections PATH        JSON section definitions")
                print("  --output HTML          output path (default sprawl-out/<project>-callflow.html)")
                print("  --lang LANG            auto, zh-CN, en, etc. (default auto)")
                print("  --max-sections N       maximum auto-derived sections (default 15)")
                print("  --diagram-scale N      Mermaid diagram scale (default 1.0)")
                print("  --max-diagram-nodes N  representative nodes per section (default 18)")
                print("  --max-diagram-edges N  representative edges per section (default 24)")
                sys.exit(0)
            elif a == "--node-limit" and i + 1 < len(args):
                node_limit = int(args[i + 1]); i += 2
            elif a == "--no-viz":
                no_viz = True; i += 1
            elif a == "--legacy-viz":
                legacy_viz = True; i += 1
            elif a == "--dir" and i + 1 < len(args):
                obsidian_dir = Path(args[i + 1]); i += 2
            elif a == "--all" and subcmd == "module-docs":
                module_docs_all = True; i += 1
            elif a == "--push" and i + 1 < len(args):
                push_uri = args[i + 1]; i += 2
            elif a == "--user" and i + 1 < len(args):
                push_user = args[i + 1]; i += 2
            elif a == "--password" and i + 1 < len(args):
                push_password = args[i + 1]; i += 2
            elif subcmd == "callflow-html" and not a.startswith("-") and not graph_path_explicit:
                candidate = Path(a)
                if candidate.name == "graph.json" or candidate.suffix.lower() == ".json":
                    graph_path = candidate
                elif (candidate / "graph.json").exists():
                    graph_path = candidate / "graph.json"
                else:
                    graph_path = candidate / _SPRAWL_OUT / "graph.json"
                graph_path_explicit = True
                i += 1
            else:
                i += 1

        graph_path = graph_path.expanduser()
        if graph_path_explicit:
            graph_out_dir = graph_path.parent
            if not labels_path_explicit:
                labels_path = graph_out_dir / ".sprawl_labels.json"
            if not report_path_explicit:
                report_path = graph_out_dir / "GRAPH_REPORT.md"
            # Bug (T2.10): analysis_path was left at its cwd-relative default
            # even when --graph pointed elsewhere, so a repo-root sprawl-out/
            # left over from a different run would silently supply an unrelated
            # community sidecar (or none at all) for the graph actually being
            # exported. Anchor it next to the explicit --graph path, same as
            # labels_path/report_path above.
            analysis_path = graph_out_dir / ".sprawl_analysis.json"
        labels_path = labels_path.expanduser()
        report_path = report_path.expanduser()

        if not graph_path.exists():
            print(f"error: graph not found: {graph_path}. Run /sprawl <path> first.", file=sys.stderr)
            sys.exit(1)

        if subcmd == "callflow-html":
            from sprawl.callflow_html import write_callflow_html as _write_callflow_html
            out = _write_callflow_html(
                graph=graph_path,
                report=report_path,
                labels=labels_path,
                sections=sections_path,
                output=callflow_output,
                lang=callflow_lang,
                max_sections=callflow_max_sections,
                diagram_scale=callflow_diagram_scale,
                max_diagram_nodes=callflow_max_diagram_nodes,
                max_diagram_edges=callflow_max_diagram_edges,
                verbose=True,
            )
            print(f"callflow HTML written - open in any browser: {out}")
            sys.exit(0)

        from networkx.readwrite import json_graph as _jg
        from sprawl.build import build_from_json as _bfj
        from sprawl.security import check_graph_file_size_cap as _check_cap

        # Solution 3 (#1019): for the HTML view, an oversized graph.json should
        # not be a hard error. Detect the over-cap condition here and fall back
        # to the community-aggregation view (node_limit=5000) below instead of
        # exiting 1. All other subcommands keep the hard cap.
        _over_cap = False
        try:
            _check_cap(graph_path)
        except ValueError as _cap_err:
            if subcmd == "html":
                _over_cap = True
                try:
                    _over_cap_bytes = graph_path.stat().st_size
                except OSError:
                    _over_cap_bytes = -1
                if legacy_viz:
                    print(
                        f"warning: graph.json exceeds cap ({_over_cap_bytes} bytes); "
                        f"falling back to community-aggregation view (node_limit=5000)",
                        file=sys.stderr,
                    )
                else:
                    # The WebGL renderer has no node cap, so an oversized
                    # graph.json is not a degradation trigger here — it only
                    # means the file-size guard fired. Render it in full.
                    print(
                        f"warning: graph.json exceeds cap ({_over_cap_bytes} bytes); "
                        f"rendering in full anyway (WebGL renderer has no node limit)",
                        file=sys.stderr,
                    )
            else:
                print(f"error: {_cap_err}", file=sys.stderr)
                sys.exit(1)
        _raw = json.loads(graph_path.read_text(encoding="utf-8"))
        if "links" not in _raw and "edges" in _raw:
            _raw = dict(_raw, links=_raw["edges"])
        try:
            G = _jg.node_link_graph(_raw, edges="links")
        except TypeError:
            G = _jg.node_link_graph(_raw)

        # Load optional analysis/labels
        communities: dict[int, list[str]] = {}
        if analysis_path.exists():
            _an = json.loads(analysis_path.read_text(encoding="utf-8"))
            communities = {int(k): v for k, v in _an.get("communities", {}).items()}
            cohesion: dict[int, float] = {int(k): v for k, v in _an.get("cohesion", {}).items()}
            gods_data = _an.get("gods", [])
        else:
            cohesion = {}
            gods_data = []

        # Fallback: graph.json carries the per-node community as a node attribute
        # (`to_json` writes it on every node). The analysis sidecar is the
        # canonical source — but the post-commit / watch rebuild path doesn't
        # regenerate it, and `extract` may have its temp files cleaned up. When
        # that happens, `sprawl export html` previously bailed with
        # "Single community - aggregated view not useful." even though the
        # per-node attribute had the right data all along. Reconstruct from
        # the graph itself so downstream subcommands (html, obsidian, wiki,
        # svg, graphml, neo4j) don't silently produce a degraded artifact.
        if not communities:
            reconstructed: dict[int, list[str]] = {}
            for node_id, data in G.nodes(data=True):
                cid_raw = data.get("community")
                if cid_raw is None:
                    continue
                try:
                    cid = int(cid_raw)
                except (TypeError, ValueError):
                    continue
                reconstructed.setdefault(cid, []).append(str(node_id))
            if reconstructed:
                communities = reconstructed

        labels: dict[int, str] = {}
        if labels_path.exists():
            labels = {int(k): v for k, v in json.loads(labels_path.read_text(encoding="utf-8")).items()}

        out_dir = graph_path.parent

        if subcmd == "html":
            html_target = out_dir / "graph.html"
            if no_viz:
                if html_target.exists():
                    html_target.unlink()
                print("--no-viz: skipped graph.html")
            elif legacy_viz:
                from sprawl.export import to_html as _to_html
                # Over-cap fallback (#1019): force the community-aggregation
                # path so the oversized graph still renders a usable artifact.
                _effective_node_limit = 5000 if _over_cap else node_limit
                _to_html(G, communities, str(html_target),
                         community_labels=labels or None, node_limit=_effective_node_limit)
                if G.number_of_nodes() <= _effective_node_limit:
                    print("graph.html written (legacy vis-network renderer) - open in any browser, no server needed")
                if _over_cap:
                    sys.exit(0)
            else:
                # Default path (PRD M1.2): WebGL renderer, no node cap, both JS
                # bundles inlined so the file opens straight off disk.
                from sprawl.export import to_webgl_html as _to_webgl_html
                _to_webgl_html(G, communities, str(html_target),
                               community_labels=labels or None)
                print("graph.html written - open in any browser, no server needed")
                if _over_cap:
                    sys.exit(0)

        elif subcmd == "obsidian":
            from sprawl.export import to_obsidian as _to_obsidian, to_canvas as _to_canvas
            n = _to_obsidian(G, communities, str(obsidian_dir),
                             community_labels=labels or None, cohesion=cohesion or None)
            print(f"Obsidian vault: {n} notes in {obsidian_dir}/")
            _to_canvas(G, communities, str(obsidian_dir / "graph.canvas"),
                       community_labels=labels or None)
            print(f"Canvas: {obsidian_dir}/graph.canvas")
            print(f"Open {obsidian_dir}/ as a vault in Obsidian.")

        elif subcmd == "wiki":
            from sprawl.wiki import to_wiki as _to_wiki
            from sprawl.analyze import god_nodes as _god_nodes
            if not communities:
                print(
                    "error: .sprawl_analysis.json is missing or empty — refusing to export wiki to prevent data loss.\n"
                    "Run `sprawl extract .` (or `sprawl cluster-only .`) to regenerate community data first.",
                    file=sys.stderr,
                )
                sys.exit(1)
            if not gods_data:
                gods_data = _god_nodes(G)
            n = _to_wiki(G, communities, str(out_dir / "wiki"),
                         community_labels=labels or None, cohesion=cohesion or None,
                         god_nodes_data=gods_data)
            print(f"Wiki: {n} articles written to {out_dir}/wiki/")
            print(f"  {out_dir}/wiki/index.md  ->  agent entry point")

        elif subcmd == "module-docs":
            # T5.3 / PRD M5: the "hand your client a generated docs folder"
            # output. Unlike `export wiki` this needs no community data at all
            # — it reads the per-file intent fields `sprawl excavate` writes.
            from sprawl.wiki import to_module_docs as _to_module_docs

            docs_dir = (
                obsidian_dir
                if obsidian_dir != Path(_SPRAWL_OUT) / "obsidian"
                else out_dir / "module-docs"
            )
            n = _to_module_docs(G, str(docs_dir), include_undocumented=module_docs_all)
            print(f"Module docs: {n} overview(s) written to {docs_dir}/")
            print(f"  {docs_dir}/index.md  ->  start here")
            if n == 0:
                print(
                    "  (nothing in this graph has excavated intent yet — run "
                    "`sprawl excavate <path>`, or pass --all to emit the "
                    "directory shape anyway)",
                    file=sys.stderr,
                )

        elif subcmd == "svg":
            from sprawl.export import to_svg as _to_svg
            _to_svg(G, communities, str(out_dir / "graph.svg"),
                    community_labels=labels or None)
            print(f"graph.svg written - embeds in Obsidian, Notion, GitHub READMEs")

        elif subcmd == "graphml":
            from sprawl.export import to_graphml as _to_graphml
            _to_graphml(G, communities, str(out_dir / "graph.graphml"))
            print(f"graph.graphml written - open in Gephi, yEd, or any GraphML tool")

        elif subcmd == "neo4j":
            if push_uri:
                from sprawl.export import push_to_neo4j as _push
                if push_password is None:
                    print("error: --password required for --push", file=sys.stderr)
                    sys.exit(1)
                result = _push(G, uri=push_uri, user=push_user,
                               password=push_password, communities=communities)
                print(f"Pushed to Neo4j: {result['nodes']} nodes, {result['edges']} edges")
            else:
                from sprawl.export import to_cypher as _to_cypher
                _to_cypher(G, str(out_dir / "cypher.txt"))
                print(f"cypher.txt written - import with: cypher-shell < {out_dir}/cypher.txt")

        elif subcmd == "falkordb":
            if push_uri:
                from sprawl.export import push_to_falkordb as _push
                result = _push(G, uri=push_uri, user=push_user,
                               password=push_password, communities=communities)
                print(f"Pushed to FalkorDB: {result['nodes']} nodes, {result['edges']} edges")
            else:
                from sprawl.export import to_cypher as _to_cypher
                _to_cypher(G, str(out_dir / "cypher.txt"))
                print(f"cypher.txt written ({out_dir}/cypher.txt) - statements are OpenCypher. "
                      f"FalkorDB's GRAPH.QUERY runs one statement at a time (no bulk script "
                      f"import), so load a graph with: sprawl export falkordb --push "
                      f"falkordb://localhost:6379")

    elif cmd == "benchmark":
        from sprawl.benchmark import run_benchmark, print_benchmark

        _bench_args = [a for a in sys.argv[2:] if not a.startswith("-")]
        graph_path = _bench_args[0] if _bench_args else _default_graph_path()
        _enforce_graph_size_cap_or_exit(Path(graph_path))
        # Try to load corpus_words from detect output
        corpus_words = None
        detect_path = Path(".sprawl_detect.json")
        if detect_path.exists():
            try:
                detect_data = json.loads(detect_path.read_text(encoding="utf-8"))
                corpus_words = detect_data.get("total_words")
            except Exception:
                pass
        if "--ask" in sys.argv:
            # T3.4: score `ask` against the old `query` on the same questions.
            from sprawl.benchmark import compare_ask_vs_query, print_ask_comparison

            print_ask_comparison(compare_ask_vs_query(graph_path))
        else:
            result = run_benchmark(graph_path, corpus_words=corpus_words)
            print_benchmark(result)

    elif cmd == "global":
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        from sprawl.global_graph import (
            global_add as _global_add,
            global_remove as _global_remove,
            global_list as _global_list,
            global_path as _global_path,
        )
        if subcmd == "add":
            # sprawl global add <graph.json> [--as <tag>]
            args = sys.argv[3:]
            source = None
            tag = None
            i = 0
            while i < len(args):
                if args[i] == "--as" and i + 1 < len(args):
                    tag = args[i + 1]; i += 2
                elif not source:
                    source = Path(args[i]); i += 1
                else:
                    i += 1
            if not source:
                print("Usage: sprawl global add <graph.json> [--as <repo-tag>]", file=sys.stderr)
                sys.exit(1)
            tag = tag or source.parent.parent.name
            try:
                result = _global_add(source, tag)
                if result["skipped"]:
                    print(f"'{tag}' unchanged since last add - global graph not modified.")
                else:
                    print(f"Added '{tag}' to global graph: +{result['nodes_added']} nodes, "
                          f"-{result['nodes_removed']} pruned. Global: {_global_path()}")
            except Exception as exc:
                print(f"error: {exc}", file=sys.stderr); sys.exit(1)
        elif subcmd == "remove":
            tag = sys.argv[3] if len(sys.argv) > 3 else ""
            if not tag:
                print("Usage: sprawl global remove <repo-tag>", file=sys.stderr); sys.exit(1)
            try:
                removed = _global_remove(tag)
                print(f"Removed '{tag}' from global graph ({removed} nodes pruned).")
            except KeyError as exc:
                print(f"error: {exc}", file=sys.stderr); sys.exit(1)
        elif subcmd == "list":
            repos = _global_list()
            if not repos:
                print("Global graph is empty. Use 'sprawl global add' to add a project.")
            else:
                print(f"Global graph: {_global_path()}")
                for tag, info in repos.items():
                    print(f"  {tag}: {info.get('node_count', '?')} nodes, added {info.get('added_at', '?')[:10]}")
        elif subcmd == "path":
            print(_global_path())
        else:
            print("Usage: sprawl global [add|remove|list|path]", file=sys.stderr); sys.exit(1)

    elif cmd == "extract":
        # Headless full-pipeline extraction for CI / scripts (#698).
        # Runs detect -> AST extraction on code -> semantic LLM extraction on
        # docs/papers/images -> merge -> build -> cluster -> write outputs.
        # Unlike the skill.md path (which runs through Claude Code subagents),
        # this calls extract_corpus_parallel directly using whichever backend
        # has an API key set.
        if len(sys.argv) < 3:
            print(
                "Usage: sprawl extract <path> [--backend gemini|kimi|claude|openai|deepseek|ollama] "
                "[--model M] [--mode deep] [--out DIR|--output DIR] [--google-workspace] [--no-cluster] "
                "[--no-gitignore] [--code-only] "
                "[--max-workers N] [--token-budget N] [--max-concurrency N] "
                "[--api-timeout S] [--postgres DSN] [--cargo] [--allow-partial] [--timing]",
                file=sys.stderr,
            )
            sys.exit(1)

        has_path = True
        if sys.argv[2].startswith("-"):
            has_path = False
            target = Path(".").resolve()
        else:
            target = Path(sys.argv[2]).resolve()
            if not target.exists():
                print(f"error: path not found: {target}", file=sys.stderr)
                sys.exit(1)

        backend: str | None = None
        model: str | None = None
        extract_mode: str | None = None
        out_dir: Path | None = None
        cli_postgres_dsn: str | None = None
        cli_cargo: bool = False
        cli_allow_partial: bool = False
        no_cluster = False
        dedup_llm = False
        google_workspace = False
        global_merge = False
        code_only = False
        no_gitignore = False
        global_repo_tag: str | None = None
        # Performance/tuning knobs (issue #792). None means "use library default".
        cli_max_workers: int | None = None
        cli_token_budget: int | None = None
        cli_max_concurrency: int | None = None
        cli_api_timeout: float | None = None
        # Clustering tuning knobs
        cli_resolution: float = 1.0
        cli_exclude_hubs: float | None = None
        cli_excludes: list[str] = []
        cli_timing: bool = False
        # --force parity with `sprawl update`: the flag or SPRAWL_FORCE=1
        # disables the incremental gate and skips semantic-cache reads (#1894).
        force = os.environ.get("SPRAWL_FORCE", "").lower() in ("1", "true", "yes")

        def _parse_int(name: str, raw: str) -> int:
            try:
                v = int(raw)
            except ValueError:
                print(f"error: {name} must be a positive integer (got {raw!r})", file=sys.stderr)
                sys.exit(2)
            if v <= 0:
                print(f"error: {name} must be > 0 (got {v})", file=sys.stderr)
                sys.exit(2)
            return v

        def _parse_float(name: str, raw: str) -> float:
            try:
                v = float(raw)
            except ValueError:
                print(f"error: {name} must be a positive number (got {raw!r})", file=sys.stderr)
                sys.exit(2)
            if v <= 0:
                print(f"error: {name} must be > 0 (got {v})", file=sys.stderr)
                sys.exit(2)
            return v

        args = sys.argv[3:] if has_path else sys.argv[2:]
        i = 0
        while i < len(args):
            a = args[i]
            if a == "--backend" and i + 1 < len(args):
                backend = args[i + 1]; i += 2
            elif a.startswith("--backend="):
                backend = a.split("=", 1)[1]; i += 1
            elif a == "--model" and i + 1 < len(args):
                model = args[i + 1]; i += 2
            elif a.startswith("--model="):
                model = a.split("=", 1)[1]; i += 1
            elif a == "--mode" and i + 1 < len(args):
                extract_mode = args[i + 1]; i += 2
            elif a.startswith("--mode="):
                extract_mode = a.split("=", 1)[1]; i += 1
            elif a in ("--out", "--output") and i + 1 < len(args):
                # --output is an alias of --out (#2004): it was silently dropped
                # before, and `sprawl tree` already documents --output, so the
                # mistake is natural. (--output= does not startswith --out=.)
                out_dir = Path(args[i + 1]); i += 2
            elif a.startswith(("--out=", "--output=")):
                out_dir = Path(a.split("=", 1)[1]); i += 1
            elif a == "--no-cluster":
                no_cluster = True; i += 1
            elif a == "--dedup-llm":
                dedup_llm = True; i += 1
            elif a == "--code-only":
                code_only = True; i += 1
            elif a == "--google-workspace":
                google_workspace = True; i += 1
            elif a == "--no-gitignore":
                no_gitignore = True; i += 1
            elif a == "--global":
                global_merge = True; i += 1
            elif a == "--as" and i + 1 < len(args):
                global_repo_tag = args[i + 1]; i += 2
            elif a == "--max-workers" and i + 1 < len(args):
                cli_max_workers = _parse_int("--max-workers", args[i + 1]); i += 2
            elif a.startswith("--max-workers="):
                cli_max_workers = _parse_int("--max-workers", a.split("=", 1)[1]); i += 1
            elif a == "--token-budget" and i + 1 < len(args):
                cli_token_budget = _parse_int("--token-budget", args[i + 1]); i += 2
            elif a.startswith("--token-budget="):
                cli_token_budget = _parse_int("--token-budget", a.split("=", 1)[1]); i += 1
            elif a == "--max-concurrency" and i + 1 < len(args):
                cli_max_concurrency = _parse_int("--max-concurrency", args[i + 1]); i += 2
            elif a.startswith("--max-concurrency="):
                cli_max_concurrency = _parse_int("--max-concurrency", a.split("=", 1)[1]); i += 1
            elif a == "--api-timeout" and i + 1 < len(args):
                cli_api_timeout = _parse_float("--api-timeout", args[i + 1]); i += 2
            elif a.startswith("--api-timeout="):
                cli_api_timeout = _parse_float("--api-timeout", a.split("=", 1)[1]); i += 1
            elif a == "--resolution" and i + 1 < len(args):
                cli_resolution = _parse_float("--resolution", args[i + 1]); i += 2
            elif a.startswith("--resolution="):
                cli_resolution = _parse_float("--resolution", a.split("=", 1)[1]); i += 1
            elif a == "--exclude-hubs" and i + 1 < len(args):
                cli_exclude_hubs = float(args[i + 1]); i += 2
            elif a.startswith("--exclude-hubs="):
                cli_exclude_hubs = float(a.split("=", 1)[1]); i += 1
            elif a == "--exclude" and i + 1 < len(args):
                cli_excludes.append(args[i + 1]); i += 2
            elif a.startswith("--exclude="):
                cli_excludes.append(a.split("=", 1)[1]); i += 1
            elif a == "--postgres" and i + 1 < len(args):
                cli_postgres_dsn = args[i + 1]; i += 2
            elif a.startswith("--postgres="):
                cli_postgres_dsn = a.split("=", 1)[1]; i += 1
            elif a == "--cargo":
                cli_cargo = True
                i += 1
            elif a == "--force":
                force = True; i += 1
            elif a == "--allow-partial":
                cli_allow_partial = True; i += 1
            elif a == "--timing":
                cli_timing = True; i += 1
            else:
                i += 1

        if not has_path and cli_postgres_dsn is None:
            print("error: must specify a path to scan or a --postgres DSN", file=sys.stderr)
            sys.exit(1)

        _VALID_MODES = {"deep"}
        if extract_mode is not None and extract_mode not in _VALID_MODES:
            print(
                f"error: unknown --mode '{extract_mode}'. "
                f"Available: {', '.join(sorted(_VALID_MODES))}",
                file=sys.stderr,
            )
            sys.exit(2)
        deep_mode = extract_mode == "deep"
        if deep_mode:
            print("[sprawl extract] deep mode enabled: richer semantic extraction")

        # CLI flag wins over env var. Setting SPRAWL_API_TIMEOUT here so
        # _call_openai_compat picks it up without needing a new kwarg path.
        if cli_api_timeout is not None:
            os.environ["SPRAWL_API_TIMEOUT"] = str(cli_api_timeout)
        if cli_max_workers is not None:
            os.environ["SPRAWL_MAX_WORKERS"] = str(cli_max_workers)

        # Resolve output dir. The user-facing contract is "<out>/sprawl-out/"
        # so a fresh checkout writes sprawl-out/ at the project root, matching
        # the skill.md pipeline.
        out_root = (out_dir.resolve() if out_dir else target)
        sprawl_out = out_root / _SPRAWL_OUT
        sprawl_out.mkdir(parents=True, exist_ok=True)
        # Persist corpus-shaping options so later update/watch/hook rebuilds
        # use the same file set as the initial extraction (#1886).
        from sprawl.watch import (
            _write_build_config as _write_build_cfg,
            _read_build_excludes as _read_build_ex,
            _read_build_gitignore as _read_build_gi,
        )
        # #1971 persistence: an explicit --no-gitignore persists False; a later
        # flag-less `sprawl extract` must NOT clobber it back to True, which
        # would make the git-ignored code silently disappear again (the exact
        # complaint #1971 is about). Honor the persisted value for THIS run when
        # the flag is absent (read before the write below), and write False only
        # when the flag is set — None leaves the setting as-is, mirroring how
        # #1886 persists --exclude.
        _effective_gitignore = False if no_gitignore else _read_build_gi(sprawl_out)
        # An explicit list replaces the persisted one; omission reuses it.
        _effective_excludes = cli_excludes or _read_build_ex(sprawl_out)
        _write_build_cfg(
            sprawl_out,
            excludes=cli_excludes or None,
            gitignore=False if no_gitignore else None,
        )

        stages = _StageTimer(cli_timing)

        from sprawl.detect import (
            detect as _detect,
            detect_incremental as _detect_incremental,
            save_manifest as _save_manifest,
        )
        manifest_path = sprawl_out / "manifest.json"
        existing_graph_path = sprawl_out / "graph.json"
        # #1925: a missing manifest.json must not degrade to a full scan that
        # discards the existing graph's semantic layer. An existing graph.json
        # is a sufficient incremental baseline: detect_incremental treats an
        # absent manifest as "everything is new" (re-extract all, nothing
        # deleted), and build_merge + _stale_graph_sources reconcile replaced
        # and genuinely-deleted sources against the current corpus, so doc/
        # paper/image nodes survive a --code-only rebuild instead of being
        # dropped with the rest of the committed graph.
        incremental_mode = existing_graph_path.exists() if has_path else False
        # --force: full scan, not the manifest-gated incremental diff — a warm
        # unchanged tree would otherwise dispatch zero files (#1894).
        incremental_mode = incremental_mode and not force
        if force:
            print("[sprawl extract] --force: full re-scan, semantic cache reads skipped")
        elif incremental_mode and not manifest_path.exists():
            print(
                "[sprawl extract] manifest.json missing; using existing "
                "graph.json as the incremental baseline (all files re-checked; "
                "nodes for files outside this run's scope are preserved)"
            )

        if not has_path:
            detection = {}
            code_files = []
            doc_files = []
            paper_files = []
            image_files = []
            deleted_files = []
            excluded_files = []
            graph_stale_sources = []
            unchanged_total = 0
            files_by_type = {}
        elif incremental_mode:
            print(f"[sprawl extract] incremental scan of {target}")
            detection = _detect_incremental(
                target,
                manifest_path=str(manifest_path),
                google_workspace=google_workspace or None,
                extra_excludes=_effective_excludes or None,
                gitignore=_effective_gitignore,
            )
            files_by_type = detection.get("files", {})
            new_by_type = detection.get("new_files", {})
            code_files = [Path(p) for p in new_by_type.get("code", [])]
            doc_files = [Path(p) for p in new_by_type.get("document", [])]
            paper_files = [Path(p) for p in new_by_type.get("paper", [])]
            image_files = [Path(p) for p in new_by_type.get("image", [])]
            deleted_files = list(detection.get("deleted_files", []))
            excluded_files = list(detection.get("excluded_files", []))
            unchanged_total = sum(len(v) for v in detection.get("unchanged_files", {}).values())
            # #1909: derive the prune set from the existing graph itself, not
            # just the manifest. A file that became excluded without ever
            # being manifest-listed (every pre-#1897 graph is in this state)
            # still has stale nodes carried forward by build_merge unless the
            # graph's own sources are reconciled against the current corpus.
            _seen_files = {f for _fl in files_by_type.values() for f in _fl}
            _seen_files.update(detection.get("unclassified", []))
            graph_stale_sources = _stale_graph_sources(
                existing_graph_path, target, _seen_files, detection=detection
            )
        else:
            print(f"[sprawl extract] scanning {target}")
            detection = _detect(
                target,
                google_workspace=google_workspace or None,
                extra_excludes=_effective_excludes or None,
                cache_root=out_root,
                gitignore=_effective_gitignore,
            )
            files_by_type = detection.get("files", {})
            code_files = [Path(p) for p in files_by_type.get("code", [])]
            doc_files = [Path(p) for p in files_by_type.get("document", [])]
            paper_files = [Path(p) for p in files_by_type.get("paper", [])]
            image_files = [Path(p) for p in files_by_type.get("image", [])]
            deleted_files = []
            excluded_files = []
            graph_stale_sources = []
            unchanged_total = 0

        semantic_files = doc_files + paper_files + image_files
        # --code-only: index code (pure local AST, no key) and skip the semantic
        # (doc/paper/image) pass entirely, so a mixed repo doesn't hard-fail when no
        # LLM backend is configured (#1734). Report what was skipped rather than
        # silently dropping it.
        if code_only and semantic_files:
            print(
                f"[sprawl extract] --code-only: skipping {len(semantic_files)} "
                f"non-code file(s) ({len(doc_files)} docs, {len(paper_files)} papers, "
                f"{len(image_files)} images) — no LLM extraction"
            )
            semantic_files = []
            doc_files = []
            paper_files = []
            image_files = []
        if deep_mode and incremental_mode and not code_only:
            # Deep mode reads/writes its own cache namespace
            # (cache/semantic-deep/), so the manifest's changed-file gate is
            # not a valid proxy for deep coverage: over a warm unchanged tree
            # it dispatches zero files and `--mode deep` silently no-ops
            # (#1894). Widen the semantic pass to the FULL live
            # doc/paper/image set (``files_by_type`` from detect_incremental,
            # which already excludes excluded files) and let the
            # mode-namespaced cache decide hits/misses — the first deep run
            # re-dispatches everything (deep namespace cold), later deep runs
            # hit the deep cache.
            _deep_all = [
                Path(p)
                for _ftype in ("document", "paper", "image")
                for p in files_by_type.get(_ftype, [])
            ]
            if len(_deep_all) != len(semantic_files):
                print(
                    f"[sprawl extract] deep mode: widening semantic pass from "
                    f"{len(semantic_files)} changed to {len(_deep_all)} live "
                    f"doc/paper/image file(s); the deep semantic cache decides "
                    f"what is re-extracted"
                )
            semantic_files = _deep_all
        if incremental_mode:
            # Excluded-but-alive files are reported separately from deletions
            # (#1908): they still exist on disk, the scan just stopped
            # covering them (ignore rules / --exclude changed).
            _excl_note = f"; {len(excluded_files)} excluded" if excluded_files else ""
            print(
                f"[sprawl extract] {len(code_files)} code, {len(doc_files)} docs, "
                f"{len(paper_files)} papers, {len(image_files)} images changed; "
                f"{unchanged_total} unchanged; {len(deleted_files)} deleted"
                f"{_excl_note}"
            )
        else:
            print(
                f"[sprawl extract] found {len(code_files)} code, "
                f"{len(doc_files)} docs, {len(paper_files)} papers, "
                f"{len(image_files)} images"
            )
        # Surface files that were seen but not classified (extensionless non-shebang
        # project files like Dockerfile/Makefile, or unsupported extensions), so they
        # are no longer invisible in sprawl's own output (#1692).
        _unclassified = detection.get("unclassified", []) if isinstance(detection, dict) else []
        if _unclassified:
            _names = ", ".join(sorted({Path(p).name for p in _unclassified})[:6])
            _more = f" (+{len(_unclassified) - 6} more)" if len(_unclassified) > 6 else ""
            print(
                f"[sprawl extract] {len(_unclassified)} file(s) not classified "
                f"(no supported extension or shebang), skipped: {_names}{_more}"
            )
        # Name the files dropped by the sensitive-file filter so a wrongly-flagged
        # source/doc is visible, not just a count (#2106). Operational skips
        # (symlink/office/Workspace) carry a " [reason]" suffix; exclude those here
        # so this line reports only the security-heuristic drops.
        _sensitive = detection.get("skipped_sensitive", []) if isinstance(detection, dict) else []
        _sec = [s for s in _sensitive if " [" not in s]
        if _sec:
            _snames = ", ".join(sorted({Path(p).name for p in _sec})[:6])
            _smore = f" (+{len(_sec) - 6} more)" if len(_sec) > 6 else ""
            print(
                f"[sprawl extract] {len(_sec)} file(s) skipped as potentially sensitive "
                f"(rename or move if wrongly flagged): {_snames}{_smore}"
            )
        stages.mark("detect")

        # Resolve the LLM backend only now that we know whether the corpus
        # needs one. A code-only corpus is pure local AST and must not require
        # an API key; the key is enforced below only when there's LLM work.
        from sprawl.llm import (
            BACKENDS as _BACKENDS,
            detect_backend as _detect_backend,
            estimate_cost as _estimate_cost,
            extract_corpus_parallel as _extract_corpus_parallel,
            _format_backend_env_keys,
            _get_backend_api_key,
        )
        needs_llm = bool(semantic_files) or dedup_llm
        if backend is None and needs_llm:
            backend = _detect_backend()
        if backend is not None and backend not in _BACKENDS:
            print(
                f"error: unknown backend '{backend}'. "
                f"Available: {', '.join(sorted(_BACKENDS))}",
                file=sys.stderr,
            )
            sys.exit(1)
        if needs_llm:
            if backend is None:
                reasons = []
                if semantic_files:
                    reasons.append(
                        f"{len(semantic_files)} doc/paper/image file(s) need semantic extraction"
                    )
                if dedup_llm:
                    reasons.append("--dedup-llm was passed")
                hint = ""
                if semantic_files:
                    hint = (" Or pass --code-only to index just the code "
                            "(local AST, no key) and skip the non-code files.")
                print(
                    "error: no LLM API key found (" + "; ".join(reasons) + "). "
                    "Set GEMINI_API_KEY or GOOGLE_API_KEY (gemini), MOONSHOT_API_KEY "
                    "(kimi), ANTHROPIC_API_KEY (claude), OPENAI_API_KEY (openai), "
                    "DEEPSEEK_API_KEY (deepseek), or pass --backend. A code-only "
                    "corpus needs no key." + hint,
                    file=sys.stderr,
                )
                sys.exit(1)
            if backend == "ollama":
                from sprawl.llm import _validate_ollama_base_url
                _oll_url = os.environ.get("OLLAMA_BASE_URL", _BACKENDS["ollama"].get("base_url", ""))
                try:
                    _validate_ollama_base_url(_oll_url, warn=False)
                except ValueError as exc:
                    print(f"error: {exc}", file=sys.stderr)
                    sys.exit(2)
            if not _get_backend_api_key(backend):
                allow_no_key = False
                if backend == "ollama":
                    from urllib.parse import urlparse
                    ollama_url = os.environ.get(
                        "OLLAMA_BASE_URL",
                        _BACKENDS["ollama"].get("base_url", ""),
                    )
                    try:
                        host = (urlparse(ollama_url).hostname or "").lower()
                    except Exception:
                        host = ""
                    allow_no_key = (
                        host in ("localhost", "127.0.0.1", "::1")
                        or host.startswith("127.")
                    )
                elif backend == "bedrock":
                    allow_no_key = bool(
                        os.environ.get("AWS_PROFILE")
                        or os.environ.get("AWS_REGION")
                        or os.environ.get("AWS_DEFAULT_REGION")
                        or os.environ.get("AWS_ACCESS_KEY_ID")
                    )
                elif backend == "claude-cli":
                    import shutil as _shutil
                    allow_no_key = _shutil.which("claude") is not None
                    if not allow_no_key:
                        print(
                            "error: backend 'claude-cli' requires the `claude` CLI on $PATH "
                            "(install Claude Code and run `claude` once to authenticate).",
                            file=sys.stderr,
                        )
                        sys.exit(1)
                if not allow_no_key:
                    print(
                        f"error: backend '{backend}' requires {_format_backend_env_keys(backend)} to be set.",
                        file=sys.stderr,
                    )
                    sys.exit(1)

        # Track whether this run's extraction was incomplete (a whole extractor
        # pass crashed, or some semantic chunks failed). A partial result must not
        # be force-written over a good complete graph — the final write falls back
        # to the #479 shrink guard unless --allow-partial is set.
        _extraction_incomplete = False
        # A walk that couldn't fully enumerate the corpus (permission-denied
        # subtree, I/O error) yields a legitimately smaller graph that must not
        # be force-written over a complete one — same failure class as a crashed
        # pass. detect()/detect_incremental() already record these; consume them.
        if detection.get("walk_errors"):
            _extraction_incomplete = True

        # AST extraction on code files. Empty code list (docs-only corpus) is
        # the issue #698 case — skip cleanly instead of crashing inside extract().
        ast_result: dict = {"nodes": [], "edges": [], "input_tokens": 0, "output_tokens": 0}
        if code_files:
            from sprawl.extract import extract as _ast_extract
            # Anchor the cache at the output root, not the scanned project:
            # with --out, a <target>/sprawl-out/cache/ would leak a
            # sprawl-out/ dir into a project that asked for external output.
            # `root` stays the scanned project so source_file/ids relativize
            # against it; conflating the two basenamed every node (#1941).
            ast_kwargs: dict = {"cache_root": out_root, "root": target}
            if cli_max_workers is not None:
                ast_kwargs["max_workers"] = cli_max_workers
            print(f"[sprawl extract] AST extraction on {len(code_files)} code files...")
            try:
                ast_result = _ast_extract(code_files, **ast_kwargs)
            except Exception as exc:
                print(f"[sprawl extract] AST extraction failed: {exc}", file=sys.stderr)
                ast_result = {"nodes": [], "edges": [], "input_tokens": 0, "output_tokens": 0}
                _extraction_incomplete = True  # the whole AST pass was lost
        stages.mark("AST extract")

        # Semantic extraction on docs/papers/images. Check cache first.
        from sprawl.cache import (
            check_semantic_cache as _check_semantic_cache,
            prune_semantic_cache as _prune_semantic_cache,
            save_semantic_cache as _save_semantic_cache,
        )
        sem_result: dict = {
            "nodes": [], "edges": [], "hyperedges": [],
            "input_tokens": 0, "output_tokens": 0,
        }
        # Semantic files whose extraction truncated this run. They are left
        # unstamped in the manifest so detect_incremental re-queues them next run
        # (mirrors the #933 failed-chunk handling); captured below before the
        # _partial markers are stripped from the corpus.
        _partial_semantic_files: set[str] = set()
        sem_cache_hits = 0
        sem_cache_misses = 0
        # Deep mode uses its own namespace (cache/semantic-deep/) so deep and
        # standard results for the same content never shadow each other (#1894).
        sem_cache_mode = "deep" if deep_mode else None
        # Entries are attributed to the extraction prompt that produced them, so
        # a release that changes the prompt re-extracts rather than replaying the
        # older vintage alongside the new one (#1939). Read and write must pass
        # the same prompt, or the write lands where the next read won't look.
        from sprawl.llm import _extraction_system as _sem_prompt_for
        sem_prompt = _sem_prompt_for(deep=deep_mode)
        if semantic_files:
            sem_paths_str = [str(p) for p in semantic_files]
            if force:
                # --force: skip the cache READ so every semantic file is
                # re-dispatched; the save below still runs so the fresh
                # results replace the stale entries.
                cached_nodes, cached_edges, cached_hyperedges = [], [], []
                uncached_paths = list(sem_paths_str)
            else:
                cached_nodes, cached_edges, cached_hyperedges, uncached_paths = (
                    _check_semantic_cache(sem_paths_str, root=target, cache_root=out_root,
                                          mode=sem_cache_mode, prompt=sem_prompt)
                )
            sem_cache_hits = len(semantic_files) - len(uncached_paths)
            sem_cache_misses = len(uncached_paths)
            sem_result["nodes"].extend(cached_nodes)
            sem_result["edges"].extend(cached_edges)
            sem_result["hyperedges"].extend(cached_hyperedges)
            if sem_cache_hits:
                print(f"[sprawl extract] semantic cache: {sem_cache_hits} hit / {sem_cache_misses} miss")

            if uncached_paths:
                print(f"[sprawl extract] semantic extraction on {len(uncached_paths)} files via {backend}...")
                corpus_kwargs: dict = {
                    "backend": backend,
                    "model": model,
                    "root": target,
                    "cache_root": out_root,
                }
                if deep_mode:
                    corpus_kwargs["deep_mode"] = True
                if cli_token_budget is not None:
                    corpus_kwargs["token_budget"] = cli_token_budget
                if cli_max_concurrency is not None:
                    corpus_kwargs["max_concurrency"] = cli_max_concurrency

                # Minimal progress callback so the CLI is no longer silent
                # during long local-inference runs (issue #792 addendum).
                # Also track per-chunk success so we can fail loudly when
                # every chunk errors (e.g. missing backend SDK package).
                _chunk_stats = {"total": 0, "succeeded": 0}
                def _progress(idx: int, total: int, _result: dict) -> None:
                    _chunk_stats["total"] = total
                    _chunk_stats["succeeded"] += 1
                    print(
                        f"[sprawl extract] chunk {idx + 1}/{total} done",
                        flush=True,
                    )
                corpus_kwargs["on_chunk_done"] = _progress

                try:
                    fresh = _extract_corpus_parallel(
                        [Path(p) for p in uncached_paths],
                        **corpus_kwargs,
                    )
                except ImportError as exc:
                    print(f"error: {exc}", file=sys.stderr)
                    sys.exit(1)
                except Exception as exc:
                    print(
                        f"[sprawl extract] semantic extraction failed: {exc}",
                        file=sys.stderr,
                    )
                    fresh = {"nodes": [], "edges": [], "hyperedges": [], "input_tokens": 0, "output_tokens": 0}
                    _extraction_incomplete = True  # the semantic pass crashed

                # on_chunk_done only fires after a chunk succeeds. If fresh
                # semantic extraction was requested and no chunks completed,
                # fail instead of writing an AST-only graph with exit 0.
                if uncached_paths and _chunk_stats["succeeded"] == 0:
                    print(
                        f"[sprawl extract] error: all semantic chunks failed "
                        f"for backend '{backend}' ({len(uncached_paths)} uncached files) - "
                        f"see per-chunk errors above. If you see 'requires the X package', "
                        f"run `pip install X` and retry.",
                        file=sys.stderr,
                    )
                    sys.exit(1)
                # Some (but not all) chunks failed — the graph is missing nodes
                # from the failed chunks, so it must not clobber a larger complete
                # graph without an explicit --allow-partial override.
                if _chunk_stats["total"] and _chunk_stats["succeeded"] < _chunk_stats["total"]:
                    _extraction_incomplete = True
                # Which files truncated this run (item markers + the empty-parse
                # _partial_files set). Computed BEFORE the save so it can be passed
                # as partial_source_files: without it, a file whose only truncated
                # chunk parsed empty (so it has no item markers here) would be
                # written as a complete cache entry, re-promoting it (#1950).
                from sprawl.llm import (
                    _partial_source_files as _partial_sf,
                    _strip_partial_markers as _strip_partial,
                )
                _partial_semantic_files = set(_partial_sf(fresh))
                try:
                    _save_semantic_cache(
                        fresh.get("nodes", []),
                        fresh.get("edges", []),
                        fresh.get("hyperedges", []),
                        root=target,
                        cache_root=out_root,
                        allowed_source_files=uncached_paths,
                        mode=sem_cache_mode,
                        prompt=sem_prompt,
                        partial_source_files=_partial_semantic_files or None,
                    )
                except Exception as exc:
                    print(f"[sprawl extract] warning: could not write semantic cache: {exc}", file=sys.stderr)
                # Strip the markers before the corpus feeds the graph so the
                # internal flag never leaks into graph.json.
                _strip_partial(fresh)
                sem_result["nodes"].extend(fresh.get("nodes", []))
                sem_result["edges"].extend(fresh.get("edges", []))
                sem_result["hyperedges"].extend(fresh.get("hyperedges", []))
                sem_result["input_tokens"] += fresh.get("input_tokens", 0)
                sem_result["output_tokens"] += fresh.get("output_tokens", 0)

        # Prune orphaned semantic cache entries. The semantic cache is
        # content-hash-keyed and unversioned, so it is never swept by the AST
        # version-cleanup: every content change or file deletion leaves a
        # permanent orphan that accumulates unbounded (#1527). Sweep it against
        # the FULL live document set (``files_by_type`` — present in both the
        # incremental and full branches), NOT the incremental ``semantic_files``
        # changed-subset, which would delete every unchanged doc's valid entry.
        # Best-effort: a prune failure must never break extraction.
        # Hash keys are anchored to the corpus (``target``) — the same anchor
        # the cache read/write above use — while the stat-index artifact
        # follows the cache location (``out_root``). Anchoring these hashes to
        # ``out_root`` instead would mismatch every key under ``--out`` and
        # sweep the entire fresh cache as orphaned (#1990/#1991).
        try:
            from sprawl.cache import file_hash as _file_hash
            _live_hashes: set[str] = set()
            for _kind in ("document", "paper", "image"):
                for _fp in files_by_type.get(_kind, []):
                    _abs = Path(_fp)
                    if not _abs.is_absolute():
                        _abs = Path(target) / _abs
                    if not _abs.is_file():
                        continue  # deleted/missing — leave out so its entry is pruned
                    try:
                        _live_hashes.add(_file_hash(_abs, target, cache_root=out_root))
                    except OSError:
                        pass
            # A pathless database extraction has no filesystem corpus to sweep.
            if has_path:
                _prune_semantic_cache(out_root, _live_hashes)
        except Exception as exc:
            print(f"[sprawl extract] warning: could not prune semantic cache: {exc}", file=sys.stderr)
        stages.mark("semantic extract")

        pg_result: dict = {"nodes": [], "edges": []}
        if cli_postgres_dsn is not None:
            from sprawl.pg_introspect import introspect_postgres
            print(f"[sprawl extract] introspecting PostgreSQL schema...")
            try:
                pg_result = introspect_postgres(cli_postgres_dsn)
            except (ConnectionError, ImportError) as exc:
                print(f"error: {exc}", file=sys.stderr)
                sys.exit(1)
            print(f"[sprawl extract] PostgreSQL: {len(pg_result['nodes'])} nodes, "
                  f"{len(pg_result['edges'])} edges")

        cargo_result: dict = {"nodes": [], "edges": []}
        if cli_cargo:
            from sprawl.cargo_introspect import introspect_cargo
            print("[sprawl extract] introspecting Cargo workspace...")
            try:
                cargo_result = introspect_cargo(target)
            except (ConnectionError, ImportError, OSError) as exc:
                print(f"error: {exc}", file=sys.stderr)
                sys.exit(1)
            print(f"[sprawl extract] Cargo: {len(cargo_result['nodes'])} nodes, "
                  f"{len(cargo_result['edges'])} edges")

        # Merge AST + semantic + pg_result + cargo_result. Order matters for deduplication: passing AST
        # first means semantic node attributes win on collision (richer labels
        # for symbols also referenced in docs). Hyperedges only come from the
        # semantic side.
        merged: dict = {
            "nodes": list(ast_result.get("nodes", [])) + list(sem_result.get("nodes", [])) + list(pg_result.get("nodes", [])) + list(cargo_result.get("nodes", [])),
            "edges": list(ast_result.get("edges", [])) + list(sem_result.get("edges", [])) + list(pg_result.get("edges", [])) + list(cargo_result.get("edges", [])),
            "hyperedges": list(sem_result.get("hyperedges", [])),
            "input_tokens": ast_result.get("input_tokens", 0) + sem_result.get("input_tokens", 0),
            "output_tokens": ast_result.get("output_tokens", 0) + sem_result.get("output_tokens", 0),
        }

        graph_json_path = sprawl_out / "graph.json"
        analysis_path = sprawl_out / ".sprawl_analysis.json"

        # Build a manifest-safe files dict: only stamp semantic_hash for files
        # that actually produced output (cache hit or fresh extraction). Files
        # whose chunk failed have no source_file entry in sem_result — leaving
        # their semantic_hash empty so detect_incremental re-queues them (#933).
        # Path normalization against the scan root happens inside the helper
        # (#1897) so fresh root-relative source_files match detect()'s
        # absolute file lists.
        _manifest_files = _stamped_manifest_files(files_by_type, sem_result, target,
                                                   partial_source_files=_partial_semantic_files)

        # Files dispatched this run but dropped by _stamped_manifest_files
        # above (failed chunk, LLM omission, or any future exclusion) still
        # carry a stale semantic_hash from a prior successful run in the
        # on-disk manifest; save_manifest's seed loop would otherwise copy it
        # verbatim and mask the omission (#1948). Derived from semantic_files
        # — what was actually SENT to the backend this run (narrowed by the
        # incremental gate and --code-only, widened by deep mode) — NOT from
        # files_by_type: the full live corpus includes untouched files that
        # were never dispatched, and clearing those would blank the whole
        # manifest on every partial incremental run, forcing a full-corpus
        # re-extraction on the next one.
        _stamped_semantic = {
            f for _flist in _manifest_files.values() for f in _flist
        }
        _cleared_semantic = {str(p) for p in semantic_files} - _stamped_semantic

        # Full-scan manifest saves prune rows for in-root files that left the
        # scan corpus but still exist on disk (#1908). The corpus must be the
        # RAW detect output (files_by_type), NOT the #933-stamp-filtered
        # _manifest_files above — pruning to the filtered set would erase
        # failed-chunk/omitted-doc rows and every doc row on --code-only runs.
        _scan_corpus = (
            {f for _fl in files_by_type.values() for f in _fl}
            if has_path else None
        )

        def _invalidate_file_manifest_for_db_graph() -> None:
            if has_path:
                return
            try:
                manifest_path.unlink(missing_ok=True)
            except OSError as exc:
                print(f"error: could not invalidate file manifest: {exc}", file=sys.stderr)
                sys.exit(1)

        if no_cluster:
            # --no-cluster: dump the raw merged extraction as graph.json.
            # No NetworkX, no community detection, no analysis sidecar.
            # Dedupe nodes (by id) and parallel edges so the raw output matches the
            # clustered path (whose DiGraph collapses both) and stays deterministic
            # across modes (#1317; node dedup also collapses shared Swift module
            # anchors emitted per importing file, #1327).
            from sprawl.build import dedupe_edges as _dedupe_edges, dedupe_nodes as _dedupe_nodes
            from sprawl.export import (
                backup_if_protected as _backup,
                existing_graph_node_count as _existing_graph_node_count,
            )
            if (
                incremental_mode
                and not code_files
                and not semantic_files
                and not deleted_files
                and not pg_result.get("nodes")
                and not pg_result.get("edges")
                and not cargo_result.get("nodes")
                and not cargo_result.get("edges")
            ):
                # An exclusion-only change reaches this gate (excluded files
                # are deliberately NOT in deleted_files, #1908) but must still
                # scrub the newly-excluded sources from the raw graph (#1909).
                # This path never runs build_merge, so prune in place.
                if graph_stale_sources:
                    _n_pruned = _prune_graph_json_sources(
                        existing_graph_path, graph_stale_sources
                    )
                    if _n_pruned:
                        print(
                            f"[sprawl extract] pruned {_n_pruned} node(s) from "
                            f"{len(graph_stale_sources)} source file(s) no longer "
                            "in the scan (deleted or excluded)."
                        )
                print(
                    "[sprawl extract] no incremental changes detected "
                    "(--no-cluster); outputs left untouched."
                )
                try:
                    _save_manifest(_manifest_files, manifest_path=str(manifest_path), kind="both", root=target, scan_corpus=_scan_corpus, clear_semantic=_cleared_semantic)
                except Exception as exc:
                    print(f"[sprawl extract] warning: could not write manifest: {exc}", file=sys.stderr)
                stages.total()
                sys.exit(0)

            if incremental_mode:
                # #2169: this raw path used to write ONLY this run's extraction
                # over graph.json — on an incremental run that is just the
                # changed files, silently dropping every node/edge owned by an
                # unchanged file. Merge the existing graph forward first, with
                # the same replace/prune semantics as the clustered path's
                # build_merge: re-extracted sources replaced, deleted +
                # excluded + graph-stale sources pruned, everything else
                # carried. Survivors are prepended, so the dedupe below keeps
                # this run's fresh attributes for re-extracted nodes.
                from sprawl.build import merge_raw_extraction as _merge_raw_extraction
                _raw_prune_sources: list[str] = list(deleted_files)
                for _src in list(excluded_files) + graph_stale_sources:
                    if _src not in _raw_prune_sources:
                        _raw_prune_sources.append(_src)
                try:
                    merged = _merge_raw_extraction(
                        merged,
                        graph_path=existing_graph_path,
                        prune_sources=_raw_prune_sources or None,
                        root=target,
                    )
                except RuntimeError as exc:
                    # Existing graph present but unparseable: refuse to
                    # raw-dump this run's partial extraction over it.
                    print(f"error: {exc}", file=sys.stderr)
                    sys.exit(1)
            merged["nodes"] = _dedupe_nodes(merged["nodes"])
            merged["edges"] = _dedupe_edges(merged["edges"])
            # Disambiguate colliding-basename file-node labels (#2032). This raw
            # --no-cluster path bypasses build_from_json (where the clustered path
            # gets this), so apply it directly on the merged node list.
            from sprawl.build import disambiguate_file_labels_in_nodes as _disamb_labels
            _disamb_labels(merged["nodes"])
            # Backfill source_file from endpoint nodes — this raw path bypasses
            # build_from_json's backfill, and semantic edges sometimes omit it (#1279).
            _node_sf = {n.get("id"): n.get("source_file") for n in merged["nodes"]}
            for _e in merged["edges"]:
                if not _e.get("source_file"):
                    _e["source_file"] = (
                        _node_sf.get(_e.get("source")) or _node_sf.get(_e.get("target")) or ""
                    )
            # RT-parity for the raw path: an incomplete build must not force a
            # partial graph over a larger complete one here either. The clustered
            # path gets this from to_json's #479 guard; this path never calls
            # to_json, so replicate the shrink check against the existing file and
            # exit before the write/manifest unless --allow-partial is set.
            if _extraction_incomplete and not cli_allow_partial:
                from sprawl.export import MALFORMED_GRAPH as _MALFORMED_GRAPH
                _existing_n = _existing_graph_node_count(graph_json_path)
                _malformed = _existing_n is _MALFORMED_GRAPH
                _shrinks = isinstance(_existing_n, int) and len(merged["nodes"]) < _existing_n
                if _malformed or _shrinks:
                    _detail = (
                        f"the existing {graph_json_path} is present but unparseable "
                        "(corrupt or a mid-write), so a shrink cannot be ruled out"
                        if _malformed
                        else f"smaller than the existing {graph_json_path} "
                        f"({len(merged['nodes'])} < {_existing_n} nodes)"
                    )
                    print(
                        "[sprawl extract] error: extraction was incomplete (an AST/"
                        f"semantic pass failed) and the resulting --no-cluster graph is {_detail}. "
                        "Refusing to overwrite a complete graph with a partial one. Re-run after "
                        "fixing the failures, or pass --allow-partial to overwrite anyway.",
                        file=sys.stderr,
                    )
                    sys.exit(1)
            _backup(sprawl_out)
            _invalidate_file_manifest_for_db_graph()
            from sprawl.paths import write_json_atomic as _write_json_atomic
            _write_json_atomic(graph_json_path, merged, indent=2)
            try:
                # Record the scan root so a later build_merge / update runbook can
                # relativize deleted-file paths correctly even for a custom --out
                # (its grandparent-of-graph.json fallback points at the wrong dir
                # otherwise, and deleted files never prune — #2012/#1571).
                (sprawl_out / ".sprawl_root").write_text(
                    str(Path(target).resolve()), encoding="utf-8"
                )
            except OSError:
                pass
            stages.mark("write")
            cost = _estimate_cost(
                backend, merged["input_tokens"], merged["output_tokens"]
            )
            print(
                f"[sprawl extract] wrote {graph_json_path} — "
                f"{len(merged['nodes'])} nodes, {len(merged['edges'])} edges "
                f"(no clustering)"
            )
            if merged["input_tokens"] or merged["output_tokens"]:
                print(
                    f"[sprawl extract] tokens: "
                    f"{merged['input_tokens']:,} in / "
                    f"{merged['output_tokens']:,} out, "
                    f"est. cost: ${cost:.4f}"
                )
            try:
                if has_path:
                    _save_manifest(_manifest_files, manifest_path=str(manifest_path), kind="both", root=target, scan_corpus=_scan_corpus, clear_semantic=_cleared_semantic)
            except Exception as exc:
                print(f"[sprawl extract] warning: could not write manifest: {exc}", file=sys.stderr)
            if global_merge:
                from sprawl.global_graph import global_add as _global_add
                _tag = global_repo_tag or target.name
                try:
                    result = _global_add(sprawl_out / "graph.json", _tag)
                    if result["skipped"]:
                        print(f"[sprawl global] '{_tag}' unchanged since last add - skipped.")
                    else:
                        print(f"[sprawl global] '{_tag}' merged into global graph "
                              f"(+{result['nodes_added']} nodes, -{result['nodes_removed']} pruned).")
                except Exception as exc:
                    print(f"[sprawl global] warning: failed to merge into global graph: {exc}", file=sys.stderr)
            stages.total()
            sys.exit(0)

        # Build graph + cluster + score + write.
        from sprawl.build import (
            build as _build,
            build_from_json as _build_from_json,
            build_merge as _build_merge,
        )
        from sprawl.cluster import cluster as _cluster, score_all as _score_all
        from sprawl.export import to_json as _to_json
        from sprawl.analyze import god_nodes as _god_nodes, surprising_connections as _surprising
        dedup_backend = backend if dedup_llm else None
        if incremental_mode:
            # Prune everything the current scan no longer covers: genuinely
            # deleted manifest rows, excluded-but-alive manifest rows (#1908),
            # and the graph's own stale sources — which catches files that
            # became excluded without ever being manifest-listed (#1909).
            _prune_sources: list[str] = list(deleted_files)
            for _src in list(excluded_files) + graph_stale_sources:
                if _src not in _prune_sources:
                    _prune_sources.append(_src)
            G = _build_merge(
                [merged],
                graph_path=existing_graph_path,
                prune_sources=_prune_sources or None,
                dedup=True,
                dedup_llm_backend=dedup_backend,
                root=target,
            )
        else:
            G = _build([merged], dedup=True, dedup_llm_backend=dedup_backend, root=target)
        stages.mark("build")
        if G.number_of_nodes() == 0:
            print(
                "[sprawl extract] graph is empty — extraction produced no nodes. "
                "Possible causes: all files skipped, binary-only corpus, or LLM "
                "returned no edges.",
                file=sys.stderr,
            )
            sys.exit(1)

        communities = _cluster(G, resolution=cli_resolution, exclude_hubs_percentile=cli_exclude_hubs)
        stages.mark("cluster")
        cohesion = _score_all(G, communities)
        try:
            gods = _god_nodes(G)
        except Exception:
            gods = []
        try:
            surprises = _surprising(G, communities)
        except Exception:
            surprises = []
        stages.mark("analyze")

        from sprawl.export import backup_if_protected as _backup
        _backup(sprawl_out)
        _invalidate_file_manifest_for_db_graph()
        # force=True bypasses the #479 shrink guard entirely. A full build
        # legitimately shrinks (fuzzy dedup collapse, deleted code) so it keeps
        # force=True — EXCEPT when this run's extraction was incomplete (an
        # extractor pass crashed or some semantic chunks failed). Then a partial
        # graph could silently overwrite a good complete one, so fall back to the
        # shrink guard (force=False) unless the user opts in with --allow-partial.
        #
        # Both write paths are guarded: the clustered path here via to_json's
        # #479 check, and the `--no-cluster` raw-dump path above via the same
        # shrink check against the existing file (existing_graph_node_count).
        #
        # Trade-off: this reuses to_json's coarse node-count guard, not the
        # source-aware _check_shrink that watch/update use. On an incremental run
        # a legitimate deletion that coincides with an unrelated transient chunk
        # failure can therefore be refused here — recoverable by re-running or
        # passing --allow-partial (the good graph is preserved and the manifest
        # is not stamped, so the retry re-extracts).
        _force_write = cli_allow_partial or not _extraction_incomplete
        _wrote = _to_json(G, communities, str(graph_json_path), force=_force_write)
        if not _wrote:
            # The shrink guard refused: this partial build is smaller than the
            # existing graph. Exit before writing the manifest/marker below, which
            # would otherwise stamp these files as done and make the next
            # incremental run skip re-extracting them (poisoning the manifest
            # against the graph we declined to write). Exit non-zero so a retry
            # re-attempts.
            print(
                "[sprawl extract] error: extraction was incomplete (an AST/semantic "
                f"pass failed) and the resulting graph is smaller than the existing "
                f"{graph_json_path}. Refusing to overwrite a complete graph with a "
                "partial one. Re-run after fixing the failures, or pass --allow-partial "
                "to overwrite anyway.",
                file=sys.stderr,
            )
            sys.exit(1)
        try:
            # See the --no-cluster path above: persist the scan root so build_merge
            # can relativize deleted-file paths under a custom --out (#2012/#1571).
            (sprawl_out / ".sprawl_root").write_text(
                str(Path(target).resolve()), encoding="utf-8"
            )
        except OSError:
            pass
        stages.mark("export")
        if merged.get("output_tokens", 0) > 0:
            (sprawl_out / ".sprawl_semantic_marker").write_text(
                json.dumps({"output_tokens": merged["output_tokens"]}), encoding="utf-8"
            )
        if global_merge:
            from sprawl.global_graph import global_add as _global_add
            _tag = global_repo_tag or target.name
            try:
                result = _global_add(sprawl_out / "graph.json", _tag)
                if result["skipped"]:
                    print(f"[sprawl global] '{_tag}' unchanged since last add - skipped.")
                else:
                    print(f"[sprawl global] '{_tag}' merged into global graph "
                          f"(+{result['nodes_added']} nodes, -{result['nodes_removed']} pruned).")
            except Exception as exc:
                print(f"[sprawl global] warning: failed to merge into global graph: {exc}", file=sys.stderr)
        analysis = {
            "communities": {str(k): v for k, v in communities.items()},
            "cohesion": {str(k): v for k, v in cohesion.items()},
            "gods": gods,
            "surprises": surprises,
            "tokens": {
                "input": merged["input_tokens"],
                "output": merged["output_tokens"],
            },
        }
        from sprawl.paths import write_json_atomic as _wja
        _wja(analysis_path, analysis, indent=2)
        try:
            if has_path:
                _save_manifest(_manifest_files, manifest_path=str(manifest_path), kind="both", root=target, scan_corpus=_scan_corpus, clear_semantic=_cleared_semantic)
        except Exception as exc:
            print(f"[sprawl extract] warning: could not write manifest: {exc}", file=sys.stderr)

        cost = _estimate_cost(backend, merged["input_tokens"], merged["output_tokens"])
        print(
            f"[sprawl extract] wrote {graph_json_path}: "
            f"{G.number_of_nodes()} nodes, {G.number_of_edges()} edges, "
            f"{len(communities)} communities"
        )
        print(f"[sprawl extract] wrote {analysis_path}")
        if incremental_mode:
            _excl_note = f", {len(excluded_files)} excluded" if excluded_files else ""
            print(
                f"[sprawl extract] incremental summary: "
                f"{sem_cache_hits + unchanged_total} files cached/unchanged, "
                f"{len(code_files) + sem_cache_misses} re-extracted, "
                f"{len(deleted_files)} deleted{_excl_note}"
            )
        elif sem_cache_hits:
            print(f"[sprawl extract] semantic cache: {sem_cache_hits} cached, {sem_cache_misses} re-extracted")
        if merged["input_tokens"] or merged["output_tokens"]:
            print(
                f"[sprawl extract] tokens: "
                f"{merged['input_tokens']:,} in / "
                f"{merged['output_tokens']:,} out, "
                f"est. cost (~{backend}): ${cost:.4f}"
            )
        # extract intentionally stops at graph.json + analysis; the report and
        # community labels are produced by `cluster-only` (or an agent's Step 5).
        # Point standalone users at it so communities get named (#1097).
        print(
            "[sprawl extract] next: run "
            f"`sprawl cluster-only {sprawl_out.parent}` "
            "to generate GRAPH_REPORT.md and name communities"
        )
        stages.total()

    elif cmd == "excavate":
        # sprawl excavate [path] [--github] [--no-llm] [--backend X] [--limit N]
        #
        # PRD M2.2 CLI (T2.9). Wires the two independently-built M2 stages —
        # sprawl.excavate's deterministic churn/scar/summary pre-pass (T2.5)
        # and sprawl.distill's opt-in LLM intent distiller (T2.6-T2.8) — onto
        # an already-built graph.json, in that order: deterministic pass over
        # every eligible file-level node first (so `--no-llm` alone is a
        # complete, offline-safe run), THEN one distill() call per node unless
        # `--no-llm` was given. Both passes share the same `path` positional
        # argument as the git repo root, following `extract <path>`'s
        # convention: the target graph.json lives at `<path>/sprawl-out/
        # graph.json`, not the CLI's usual `--graph`-overridable
        # cwd-relative default (query/affected/export) — excavate's join key is
        # git history under `path`, so the repo root and the graph location are
        # the same thing here, not two independent settings.
        args = sys.argv[2:]
        if args and not args[0].startswith("-"):
            target = Path(args[0]).expanduser().resolve()
            rest = args[1:]
        else:
            target = Path(".").resolve()
            rest = args

        github = False
        no_llm = False
        smart_limit = False
        backend: str | None = None
        limit: int | None = None
        i = 0
        while i < len(rest):
            a = rest[i]
            if a == "--github":
                github = True; i += 1
            elif a == "--smart-limit":
                smart_limit = True; i += 1
            elif a == "--no-llm":
                no_llm = True; i += 1
            elif a == "--backend" and i + 1 < len(rest):
                backend = rest[i + 1]; i += 2
            elif a.startswith("--backend="):
                backend = a.split("=", 1)[1]; i += 1
            elif a == "--limit" and i + 1 < len(rest):
                try:
                    limit = int(rest[i + 1])
                except ValueError:
                    print("error: --limit must be an integer", file=sys.stderr)
                    sys.exit(2)
                i += 2
            elif a.startswith("--limit="):
                try:
                    limit = int(a.split("=", 1)[1])
                except ValueError:
                    print("error: --limit must be an integer", file=sys.stderr)
                    sys.exit(2)
                i += 1
            elif a in ("-h", "--help"):
                print(
                    "Usage: sprawl excavate [path] [--github] [--no-llm] "
                    "[--backend X] [--limit N]",
                    file=sys.stderr,
                )
                print("  path            repo to excavate (default: cwd)", file=sys.stderr)
                print("  --no-llm        deterministic pass only: churn_score, scar_count,", file=sys.stderr)
                print("                  summary. No network/LLM calls of any kind.", file=sys.stderr)
                print("  --backend X     backend for the LLM distiller (see `sprawl.distill`", file=sys.stderr)
                print("                  for the current set, e.g. claude-cli, codex-cli, ollama,", file=sys.stderr)
                print("                  or a provider name from `sprawl provider list`)", file=sys.stderr)
                print("  --limit N       cap how many file-level nodes are processed", file=sys.stderr)
                print("                  (default: all eligible nodes)", file=sys.stderr)
                print("  --smart-limit   spend --limit well: one node per source_file, skip", file=sys.stderr)
                print("                  vendored/minified/lockfile paths, deepest git", file=sys.stderr)
                print("                  history first (instead of raw graph order)", file=sys.stderr)
                print("  --github        enrich from the GitHub remote: commits -> PRs ->", file=sys.stderr)
                print("                  review threads -> linked issues. Auth via GITHUB_TOKEN", file=sys.stderr)
                print("                  or an authenticated `gh` CLI. Responses are cached in", file=sys.stderr)
                print("                  sprawl-out/cache/github/ and re-runs resume.", file=sys.stderr)
                sys.exit(0)
            else:
                i += 1

        if limit is not None and limit < 0:
            print("error: --limit must be >= 0", file=sys.stderr)
            sys.exit(2)

        if not target.is_dir():
            print(f"error: path not found: {target}", file=sys.stderr)
            sys.exit(1)

        graph_path = target / _SPRAWL_OUT / "graph.json"
        if not graph_path.exists():
            print(
                f"error: graph not found: {graph_path}. Run `sprawl extract {target}` first.",
                file=sys.stderr,
            )
            sys.exit(1)
        _enforce_graph_size_cap_or_exit(graph_path)

        try:
            graph_data = json.loads(graph_path.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"error: could not load graph: {exc}", file=sys.stderr)
            sys.exit(1)
        if not isinstance(graph_data, dict) or not isinstance(graph_data.get("nodes"), list):
            print(f"error: {graph_path} is not a valid graph.json (missing 'nodes')", file=sys.stderr)
            sys.exit(1)

        # Fail fast on a missing backend *before* spending time on the
        # deterministic pass - resolved once here for a clear upfront error;
        # each per-node distill() call below re-resolves independently (cheap:
        # an explicit/env name is a membership check, auto-detect a probe) so a
        # long run degrades the same way a fresh invocation would.
        resolved_backend: str | None = None
        if not no_llm:
            from sprawl.distill import NoBackendAvailable, resolve_backend
            try:
                resolved_backend = resolve_backend(backend)
            except NoBackendAvailable as exc:
                print(f"error: {exc}", file=sys.stderr)
                sys.exit(1)

        from sprawl.excavate import (
            enrich_graph,
            harvest,
            is_file_level_node,
            rank_candidates,
        )

        def _select_candidates() -> list:
            """The node set both post-deterministic passes iterate.

            Kept in one place so `--github`-only and the LLM pass can never
            drift onto different node sets, and so `--smart-limit` changes both
            at once (it must, or the two passes would enrich different files).
            """
            if smart_limit:
                return rank_candidates(graph_data["nodes"], target, limit=limit)
            picked = [
                n
                for n in graph_data["nodes"]
                if isinstance(n, dict) and n.get("source_file") and is_file_level_node(n)
            ]
            return picked[:limit] if limit is not None else picked

        def _progress(prefix: str):
            def _cb(index: int, total: int, node_id: str) -> None:
                print(
                    f"[sprawl excavate] {prefix} {index + 1}/{total}: {node_id}",
                    file=sys.stderr,
                    flush=True,
                )
            return _cb

        print(f"[sprawl excavate] deterministic pass over {target}...", file=sys.stderr)
        stats = enrich_graph(
            graph_data, target, limit=limit, smart_limit=smart_limit,
            progress=_progress("enriching"),
        )
        print(
            f"[sprawl excavate] deterministic pass: considered {stats.considered}, "
            f"enriched {stats.enriched}, no history {stats.no_history}, "
            f"skipped {stats.skipped}"
            + (
                f", {stats.summary_only} more got a summary-only backfill "
                "(cheap, unlimited by --limit)"
                if stats.summary_only
                else ""
            ),
            file=sys.stderr,
        )

        # --github (T2.3/T2.4). Resolved once for the whole run: the enricher
        # carries the request budget, the on-disk response cache and the
        # per-run memo tables, so one instance shared across every node is the
        # difference between one lookup per commit and one per (node, commit).
        # Every failure here is a warning, never an exit: git-only mode is the
        # documented degraded fallback (PRD M2.1), and a missing remote is a
        # normal answer for a repo that simply is not on GitHub.
        enricher = None
        manifest = None
        if github:
            from sprawl import github_enrich as ghx

            gh_repo = ghx.resolve_github_repo(target)
            if gh_repo is None:
                print(
                    "[sprawl excavate] --github: no GitHub remote found for "
                    f"{target} - continuing with git history only",
                    file=sys.stderr,
                )
            else:
                try:
                    enricher = ghx.GitHubEnricher(gh_repo, root=target)
                except (ghx.GitHubUnavailable, ValueError) as exc:
                    print(
                        f"[sprawl excavate] --github: {exc} - continuing with git history only",
                        file=sys.stderr,
                    )
                else:
                    manifest = ghx.ProgressManifest(target, repo=gh_repo.full_name).load()
                    canonical = enricher.canonical_repo()
                    where = (
                        f"{gh_repo.full_name} (detail from {canonical})"
                        if canonical != gh_repo.full_name
                        else gh_repo.full_name
                    )
                    print(
                        f"[sprawl excavate] --github: {where} via remote "
                        f"{gh_repo.remote!r}, transport {enricher.client.transport.name}"
                        + (f", resuming {len(manifest)} completed node(s)" if len(manifest) else ""),
                        file=sys.stderr,
                    )

        def _github_resume(node: dict) -> bool:
            """Whether *node* can be skipped because a previous run finished it."""
            if manifest is None:
                return False
            node_id = str(node.get("id") or "")
            if not manifest.is_done(node_id):
                return False
            entry = manifest.entry(node_id) or {}
            # A run that wrote attributes is only genuinely done if those
            # attributes are still on the node - `sprawl extract` may have
            # rebuilt graph.json since. A run that had nothing to write is
            # always done.
            return (not entry.get("wrote")) or "scars" in node

        if no_llm:
            if enricher is not None:
                from sprawl.excavate import harvest_with_github
                from sprawl.github_enrich import github_intent_attrs

                candidates = _select_candidates()
                total = len(candidates)
                enriched_nodes = resumed = 0
                for index, node in enumerate(candidates):
                    if _github_resume(node):
                        resumed += 1
                        continue
                    print(
                        f"[sprawl excavate] github {index + 1}/{total}: {node.get('id')}",
                        file=sys.stderr,
                        flush=True,
                    )
                    bundle = harvest_with_github(node, target, enricher=enricher)
                    attrs = github_intent_attrs(bundle)
                    if attrs:
                        node.update(attrs)
                        enriched_nodes += 1
                    if manifest is not None:
                        head = bundle.commits[0].sha if bundle.commits else ""
                        manifest.mark_done(
                            node.get("id"), head, wrote=bool(attrs),
                            prs=len(getattr(bundle.github, "pulls", ()) or ()),
                        )
                client = enricher.client
                print(
                    f"[sprawl excavate] --github: {enriched_nodes} node(s) got PR-backed "
                    f"scars, {resumed} resumed from a previous run, "
                    f"{client.requests} API request(s), {client.cache_hits} cache hit(s)",
                    file=sys.stderr,
                )
            print("[sprawl excavate] --no-llm: skipping the LLM distillation pass", file=sys.stderr)
        else:
            from sprawl.distill import distill

            print(f"[sprawl excavate] LLM pass via backend {resolved_backend!r}...", file=sys.stderr)
            # Same candidate selection enrich_graph() applied above (file-level
            # nodes carrying a source_file, capped at the same --limit) so the
            # LLM pass covers exactly the nodes the deterministic pass just
            # enriched - not a re-derived, potentially different, node set.
            candidates = _select_candidates()
            total = len(candidates)
            distilled = 0
            errored = 0
            for index, node in enumerate(candidates):
                print(
                    f"[sprawl excavate] distilling {index + 1}/{total}: {node.get('id')}",
                    file=sys.stderr,
                    flush=True,
                )
                if enricher is not None:
                    from sprawl.excavate import harvest_with_github

                    bundle = harvest_with_github(node, target, enricher=enricher)
                else:
                    bundle = harvest(node, target)
                if not bundle.commits:
                    continue
                if enricher is not None:
                    # Deterministic PR-backed scars first, so a node keeps real
                    # citations even when the model's own claims are all
                    # filtered out; distill()'s record then merges over them.
                    from sprawl.github_enrich import github_intent_attrs

                    gh_attrs = github_intent_attrs(bundle)
                    if gh_attrs:
                        node.update(gh_attrs)
                    if manifest is not None:
                        manifest.mark_done(
                            node.get("id"), bundle.commits[0].sha, wrote=bool(gh_attrs),
                            prs=len(getattr(bundle.github, "pulls", ()) or ()),
                        )
                enrichment = {
                    k: node[k] for k in ("churn_score", "scar_count", "summary") if k in node
                }
                record = distill(
                    node,
                    bundle,
                    backend=backend,
                    enrichment=enrichment,
                    deterministic_summary=enrichment.get("summary"),
                )
                attrs = record.to_node_attrs()
                if attrs:
                    node.update(attrs)
                    distilled += 1
                elif record.error:
                    errored += 1
            print(
                f"[sprawl excavate] LLM pass: distilled {distilled}/{total}"
                + (f", {errored} error(s)" if errored else ""),
                file=sys.stderr,
            )

        if manifest is not None:
            manifest.save()

        # Additive write-back: the same sanitizers `export.to_json` runs on
        # every node, applied here since excavate writes graph.json directly
        # rather than going through the build->to_json pipeline.
        from sprawl.distill import sanitize_intent_fields
        from sprawl.excavate import sanitize_enrichment_fields

        for node in graph_data["nodes"]:
            if isinstance(node, dict):
                sanitize_enrichment_fields(node)
                sanitize_intent_fields(node)

        from sprawl.export import backup_if_protected
        from sprawl.paths import write_json_atomic

        backup_if_protected(graph_path.parent)
        write_json_atomic(graph_path, graph_data, indent=2)
        print(f"[sprawl excavate] wrote {graph_path}")

    elif cmd == "drift":
        # sprawl drift [path] [--fix] [--json] [--limit N] [--material-lines N]
        #                [--backend X] [--hook on|off] [--no-write]
        #
        # PRD M4 CLI (T4.3). Two stages, and the flag boundary between them is
        # the same one the rest of this codebase draws: the default run is
        # deterministic and offline (git diffs against each node's
        # `excavated_at_commit`), and `--fix` is the opt-in that may spend an
        # LLM call — one per flagged node, never a full rebuild.
        #
        # Shares `excavate`'s argument convention rather than `query`'s: the
        # positional path is BOTH the git repo and the location of
        # sprawl-out/graph.json, because drift's join key is git history under
        # that path — the repo root and the graph location are the same thing
        # here, not two independent settings.
        from sprawl.drift import MATERIAL_DIFF_LINES as _DRIFT_DEFAULT_LINES

        args = sys.argv[2:]
        if args and not args[0].startswith("-"):
            target = Path(args[0]).expanduser().resolve()
            rest = args[1:]
        else:
            target = Path(".").resolve()
            rest = args

        do_fix = False
        as_json = False
        no_write = False
        drift_backend: str | None = None
        drift_limit: int | None = None
        material_lines: int | None = None
        hook_toggle: str | None = None
        i = 0
        while i < len(rest):
            a = rest[i]
            if a == "--fix":
                do_fix = True; i += 1
            elif a == "--json":
                as_json = True; i += 1
            elif a == "--no-write":
                no_write = True; i += 1
            elif a == "--backend" and i + 1 < len(rest):
                drift_backend = rest[i + 1]; i += 2
            elif a.startswith("--backend="):
                drift_backend = a.split("=", 1)[1]; i += 1
            elif a in ("--limit", "--material-lines") and i + 1 < len(rest):
                try:
                    value = int(rest[i + 1])
                except ValueError:
                    print(f"error: {a} must be an integer", file=sys.stderr)
                    sys.exit(2)
                if a == "--limit":
                    drift_limit = value
                else:
                    material_lines = value
                i += 2
            elif a.startswith("--limit=") or a.startswith("--material-lines="):
                flag, _, raw = a.partition("=")
                try:
                    value = int(raw)
                except ValueError:
                    print(f"error: {flag} must be an integer", file=sys.stderr)
                    sys.exit(2)
                if flag == "--limit":
                    drift_limit = value
                else:
                    material_lines = value
                i += 1
            elif a == "--hook" and i + 1 < len(rest):
                hook_toggle = rest[i + 1].strip().lower(); i += 2
            elif a.startswith("--hook="):
                hook_toggle = a.split("=", 1)[1].strip().lower(); i += 1
            elif a in ("-h", "--help"):
                print(
                    "Usage: sprawl drift [path] [--fix] [--json] [--limit N] "
                    "[--material-lines N] [--backend X] [--hook on|off]",
                    file=sys.stderr,
                )
                print("  path              repo to check (default: cwd)", file=sys.stderr)
                print("  (no flags)        deterministic scan: which excavated nodes have", file=sys.stderr)
                print("                    had their code change materially since the commit", file=sys.stderr)
                print("                    their intent was mined from. No LLM, no network.", file=sys.stderr)
                print("  --fix             re-excavate the flagged nodes ONLY (not a full", file=sys.stderr)
                print("                    rebuild). Intent that comes back different is", file=sys.stderr)
                print("                    refreshed in place; intent that comes back the", file=sys.stderr)
                print("                    same despite a material code change is tagged", file=sys.stderr)
                print("                    `drift: possible` — the stale-prose case.", file=sys.stderr)
                print("  --backend X       distiller backend for --fix (see `sprawl excavate`)", file=sys.stderr)
                print("  --limit N         cap how many flagged nodes --fix re-excavates", file=sys.stderr)
                print(f"  --material-lines N  changed-line threshold for \"materially changed\"", file=sys.stderr)
                print(f"                    (default {_DRIFT_DEFAULT_LINES}; whitespace-insensitive added+deleted)", file=sys.stderr)
                print("  --hook on|off     turn on/off drift analysis during hook-driven and", file=sys.stderr)
                print("                    `sprawl update` rebuilds for this repo", file=sys.stderr)
                print("  --json            machine-readable output", file=sys.stderr)
                print("  --no-write        report only; leave graph.json untouched", file=sys.stderr)
                sys.exit(0)
            else:
                i += 1

        if not target.is_dir():
            print(f"error: path not found: {target}", file=sys.stderr)
            sys.exit(1)

        if hook_toggle is not None:
            from sprawl.watch import DRIFT_HOOK_MARKER

            if hook_toggle not in ("on", "off"):
                print("error: --hook takes 'on' or 'off'", file=sys.stderr)
                sys.exit(2)
            marker = target / _SPRAWL_OUT / DRIFT_HOOK_MARKER
            if hook_toggle == "on":
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(
                    "# Presence of this file turns on sprawl's intent-drift pass\n"
                    "# during hook-driven and `sprawl update` rebuilds (PRD M4).\n"
                    "# Remove it, or run `sprawl drift --hook off`, to turn it back off.\n",
                    encoding="utf-8",
                )
                print(f"drift analysis enabled for rebuilds in {target} ({marker})")
            else:
                marker.unlink(missing_ok=True)
                print(f"drift analysis disabled for rebuilds in {target}")
            sys.exit(0)

        graph_path = target / _SPRAWL_OUT / "graph.json"
        if not graph_path.exists():
            print(
                f"error: graph not found: {graph_path}. Run `sprawl extract {target}` first.",
                file=sys.stderr,
            )
            sys.exit(1)
        _enforce_graph_size_cap_or_exit(graph_path)
        try:
            graph_data = json.loads(graph_path.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"error: could not load graph: {exc}", file=sys.stderr)
            sys.exit(1)
        if not isinstance(graph_data, dict) or not isinstance(graph_data.get("nodes"), list):
            print(f"error: {graph_path} is not a valid graph.json (missing 'nodes')", file=sys.stderr)
            sys.exit(1)

        from sprawl.drift import (
            STATUS_POSSIBLE,
            STATUS_REPLACEMENT_MISSING,
            STATUS_STALE,
            analyze as _drift_analyze,
            node_pairs as _drift_pairs,
            refresh as _drift_refresh,
        )

        # Fail fast on a missing backend before any work, exactly as `excavate`
        # does — a --fix run that discovers halfway through that it has nowhere
        # to send a prompt has already rewritten part of the graph.
        if do_fix:
            from sprawl.distill import NoBackendAvailable, resolve_backend

            try:
                resolve_backend(drift_backend)
            except NoBackendAvailable as exc:
                print(f"error: {exc}", file=sys.stderr)
                print(
                    "hint: `sprawl drift` without --fix needs no backend at all.",
                    file=sys.stderr,
                )
                sys.exit(1)

        pairs = _drift_pairs(graph_data)
        report = _drift_analyze(pairs, target, material_lines=material_lines)

        refresh_stats = None
        if do_fix:
            queued = report.stale_ids
            if drift_limit is not None and drift_limit >= 0:
                queued = queued[:drift_limit]
            if not queued:
                print("[sprawl drift] nothing queued for re-excavation.", file=sys.stderr)
            else:
                def _fix_progress(index: int, total: int, node_id: str) -> None:
                    print(
                        f"[sprawl drift] re-excavating {index + 1}/{total}: {node_id}",
                        file=sys.stderr,
                        flush=True,
                    )

                refresh_stats = _drift_refresh(
                    pairs, target, queued,
                    backend=drift_backend, progress=_fix_progress,
                )
                print(
                    f"[sprawl drift] --fix: {refresh_stats.refreshed} intent(s) refreshed, "
                    f"{refresh_stats.flagged} tagged `drift: possible`, "
                    f"{refresh_stats.skipped} skipped, {refresh_stats.errored} error(s)",
                    file=sys.stderr,
                )
                # Re-read the settled state off the nodes rather than re-running
                # the deterministic pass: refresh() has already advanced
                # excavated_at_commit on the nodes it checked, so a second scan
                # would just re-derive what the nodes now say.
                from sprawl.drift import drift_findings as _drift_findings

                report.findings = _drift_findings(graph_data)

        if not no_write:
            from sprawl.distill import sanitize_intent_fields
            from sprawl.drift import sanitize_drift_field
            from sprawl.excavate import sanitize_enrichment_fields
            from sprawl.export import backup_if_protected
            from sprawl.paths import write_json_atomic

            for node in graph_data["nodes"]:
                if isinstance(node, dict):
                    sanitize_enrichment_fields(node)
                    sanitize_intent_fields(node)
                    sanitize_drift_field(node)
            backup_if_protected(graph_path.parent)
            write_json_atomic(graph_path, graph_data, indent=2)

            # PRD M4 says the flags are "surfaced in GRAPH_REPORT.md". This
            # command re-clusters nothing, so it has no analysis with which to
            # regenerate the whole report — but the drift section is a pure
            # function of what was just written to graph.json, so splice exactly
            # that section in place. Without this the verdicts stayed invisible
            # until some unrelated rebuild happened to regenerate the report.
            from sprawl.report import refresh_drift_section

            _report_path = graph_path.parent / "GRAPH_REPORT.md"
            if refresh_drift_section(_report_path, report.findings):
                print(
                    f"[sprawl drift] updated the Intent drift section in {_report_path}",
                    file=sys.stderr,
                )

        if as_json:
            payload = report.to_dict()
            if refresh_stats is not None:
                payload["refresh"] = refresh_stats.to_dict()
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            sys.exit(0)

        stats = report.stats
        if not report.findings:
            print(
                f"No intent drift detected ({stats.eligible} excavated node(s) checked, "
                f"{stats.cache_hits} unchanged)."
            )
            if stats.eligible == 0:
                print(
                    "Nothing in this graph carries excavated intent yet — run "
                    f"`sprawl excavate {target}` first.",
                    file=sys.stderr,
                )
            sys.exit(0)

        headings = (
            (STATUS_POSSIBLE, "Intent likely stale (re-excavation said the same thing)"),
            (STATUS_STALE, "Queued for re-excavation (code moved since excavation)"),
            (STATUS_REPLACEMENT_MISSING, "Dangling deprecated.replacement"),
        )
        print(f"Intent drift in {target}")
        for status, heading in headings:
            group = [f for f in report.findings if f.status == status]
            if not group:
                continue
            print(f"\n{heading} — {len(group)}:")
            for f in group:
                where = f" ({f.source_file})" if f.source_file else ""
                print(f"  - {f.label}{where}")
                if f.reason:
                    print(f"      {f.reason}")
        print(
            f"\n{stats.eligible} excavated node(s) checked · {stats.cache_hits} unchanged "
            f"(cache hit) · {stats.diffed} diffed"
            + (f" · {stats.undiffable} undiffable" if stats.undiffable else "")
        )
        if not do_fix and report.stale_ids:
            print(f"Run `sprawl drift {target} --fix` to re-excavate the queued nodes.")

    elif cmd == "biography":
        # sprawl biography [path|github-url] [--md] [--out PATH] [--limit N]
        #                    [--backend X] [--no-llm] [--no-github] [--render-only]
        #                    [--branch B] [--name NAME] [--full-extract]
        #                    [--theme T] [--interactive-map] [--og-image URL]
        #
        # PRD M5 (T5.1/T5.2): one command from a public GitHub URL to a
        # rendered biography — clone (full history, not the depth-1 `sprawl
        # clone` uses), extract, excavate, render. A local path skips the clone
        # and is the fast path for iterating.
        args = sys.argv[2:]
        if args and not args[0].startswith("-"):
            source = args[0]
            rest = args[1:]
        else:
            source = "."
            rest = args

        md = False
        out_path: Path | None = None
        bio_limit = 40
        bio_backend: str | None = None
        bio_no_llm = False
        bio_no_github = False
        render_only = False
        bio_branch: str | None = None
        bio_name: str | None = None
        full_extract = False
        bio_theme = "auto"
        bio_interactive_map = False
        bio_repo_url: str | None = None
        bio_og_image: str | None = None
        i = 0
        while i < len(rest):
            a = rest[i]
            if a == "--md":
                md = True; i += 1
            elif a in ("--out", "--output") and i + 1 < len(rest):
                out_path = Path(rest[i + 1]).expanduser(); i += 2
            elif a.startswith("--out="):
                out_path = Path(a.split("=", 1)[1]).expanduser(); i += 1
            elif a == "--limit" and i + 1 < len(rest):
                try:
                    bio_limit = int(rest[i + 1])
                except ValueError:
                    print("error: --limit must be an integer", file=sys.stderr)
                    sys.exit(2)
                i += 2
            elif a.startswith("--limit="):
                try:
                    bio_limit = int(a.split("=", 1)[1])
                except ValueError:
                    print("error: --limit must be an integer", file=sys.stderr)
                    sys.exit(2)
                i += 1
            elif a == "--backend" and i + 1 < len(rest):
                bio_backend = rest[i + 1]; i += 2
            elif a.startswith("--backend="):
                bio_backend = a.split("=", 1)[1]; i += 1
            elif a == "--no-llm":
                bio_no_llm = True; i += 1
            elif a == "--no-github":
                bio_no_github = True; i += 1
            elif a == "--render-only":
                render_only = True; i += 1
            elif a == "--full-extract":
                full_extract = True; i += 1
            elif a == "--interactive-map":
                bio_interactive_map = True; i += 1
            elif a == "--theme" and i + 1 < len(rest):
                bio_theme = rest[i + 1]; i += 2
            elif a.startswith("--theme="):
                bio_theme = a.split("=", 1)[1]; i += 1
            elif a == "--og-image" and i + 1 < len(rest):
                bio_og_image = rest[i + 1]; i += 2
            elif a.startswith("--og-image="):
                bio_og_image = a.split("=", 1)[1]; i += 1
            elif a == "--branch" and i + 1 < len(rest):
                bio_branch = rest[i + 1]; i += 2
            elif a == "--name" and i + 1 < len(rest):
                bio_name = rest[i + 1]; i += 2
            elif a.startswith("--name="):
                bio_name = a.split("=", 1)[1]; i += 1
            elif a in ("-h", "--help"):
                print(
                    "Usage: sprawl biography [path|github-url] [options]",
                    file=sys.stderr,
                )
                print("  Writes a long-form biography of a codebase: oldest surviving", file=sys.stderr)
                print("  code, the most scarred files and their incidents, the graveyard,", file=sys.stderr)
                print("  the load-bearing hack, and the eras of the project.", file=sys.stderr)
                print("", file=sys.stderr)
                print("  --md            write markdown instead of self-contained HTML", file=sys.stderr)
                print("  --out PATH      output file (default: <path>/sprawl-out/BIOGRAPHY.html)", file=sys.stderr)
                print("  --limit N       excavation budget in files (default 40)", file=sys.stderr)
                print("  --backend X     LLM backend (default: auto-detect; an installed", file=sys.stderr)
                print("                  `claude` or `codex` CLI needs no API key)", file=sys.stderr)
                print("  --no-llm        deterministic only: no intent distillation, no era labels", file=sys.stderr)
                print("  --no-github     skip GitHub PR/issue enrichment during excavation", file=sys.stderr)
                print("  --render-only   render from the existing graph.json; no extract/excavate", file=sys.stderr)
                print("  --full-extract  semantic (LLM) extraction too, not just AST/code", file=sys.stderr)
                print("  --theme T       light|dark|auto colour scheme (default: auto —", file=sys.stderr)
                print("                  follows the reader's system preference, dark when unset)", file=sys.stderr)
                print("  --interactive-map  swap the static region map for a live Sigma.js", file=sys.stderr)
                print("                  canvas. Adds ~262 KB of inlined JS; still zero network.", file=sys.stderr)
                print("  --og-image URL  social-preview image (og:image/twitter:image) for the", file=sys.stderr)
                print("                  HTML output. Opt-in: a file://-opened artifact has no URL", file=sys.stderr)
                print("                  of its own to point at, so this is never guessed. Must be", file=sys.stderr)
                print("                  an absolute http(s) URL to an already-hosted image.", file=sys.stderr)
                print("  --branch B      branch to clone (github-url only)", file=sys.stderr)
                print("  --name NAME     display name in the biography (default: directory name)", file=sys.stderr)
                sys.exit(0)
            else:
                i += 1

        if bio_limit < 0:
            print("error: --limit must be >= 0", file=sys.stderr)
            sys.exit(2)
        if bio_theme not in ("auto", "light", "dark"):
            print("error: --theme must be one of light|dark|auto", file=sys.stderr)
            sys.exit(2)
        if bio_og_image is not None:
            from sprawl.security import validate_display_url
            try:
                bio_og_image = validate_display_url(bio_og_image)
            except ValueError as exc:
                print(f"error: --og-image: {exc}", file=sys.stderr)
                sys.exit(2)

        # A GitHub URL (or bare owner/repo) clones; anything else is a path.
        looks_remote = bool(
            re.match(r"^(https?://|git@|github\.com[:/])", source)
            or (
                re.match(r"^[\w.-]+/[\w.-]+$", source)
                and not Path(source).exists()
            )
        )
        if looks_remote:
            url = source
            if not re.match(r"^(https?://|git@)", url):
                url = "https://github.com/" + url.lstrip("/")
            # full_history=True is the whole point: a depth-1 clone has one
            # commit, and every section of a biography reads history.
            bio_target = _clone_repo(url, branch=bio_branch, full_history=True)
            bio_repo_url = url
            if bio_name is None:
                bio_name = bio_target.name
        else:
            bio_target = Path(source).expanduser().resolve()
        if not bio_target.is_dir():
            print(f"error: path not found: {bio_target}", file=sys.stderr)
            sys.exit(1)

        bio_graph_path = bio_target / _SPRAWL_OUT / "graph.json"

        def _run_stage(stage_args: list, label: str) -> None:
            import subprocess as _sp
            print(f"[sprawl biography] {label}...", file=sys.stderr, flush=True)
            proc = _sp.run([sys.executable, "-m", "sprawl", *stage_args])
            if proc.returncode != 0:
                print(
                    f"error: `sprawl {' '.join(str(a) for a in stage_args[:2])}` "
                    f"failed with exit code {proc.returncode}",
                    file=sys.stderr,
                )
                sys.exit(proc.returncode)

        if not render_only:
            if not bio_graph_path.exists():
                extract_args = ["extract", str(bio_target)]
                if not full_extract:
                    # Code-only keeps the zero-config promise: AST extraction
                    # needs no API key at all, and every biography section is
                    # driven by git history plus graph structure rather than by
                    # semantic doc nodes. --full-extract opts back in.
                    extract_args.append("--code-only")
                _run_stage(extract_args, f"building the graph for {bio_target}")
            else:
                print(
                    f"[sprawl biography] using the existing graph at {bio_graph_path}",
                    file=sys.stderr,
                )
            excavate_args = [
                "excavate", str(bio_target), "--limit", str(bio_limit), "--smart-limit",
            ]
            if bio_no_llm:
                excavate_args.append("--no-llm")
            if bio_backend:
                excavate_args += ["--backend", bio_backend]
            if not bio_no_github:
                excavate_args.append("--github")
            _run_stage(
                excavate_args,
                f"excavating the {bio_limit} deepest-history files "
                f"(dedup'd by source_file, vendored paths skipped)",
            )

        if not bio_graph_path.exists():
            print(
                f"error: graph not found: {bio_graph_path}. "
                f"Run `sprawl extract {bio_target}` first, or drop --render-only.",
                file=sys.stderr,
            )
            sys.exit(1)

        from sprawl.paths import load_node_link_graph as _lnlg

        try:
            _bio_raw = json.loads(bio_graph_path.read_text(encoding="utf-8"))
            bio_G = _lnlg(_bio_raw)
        except Exception as exc:
            print(f"error: could not load graph: {exc}", file=sys.stderr)
            sys.exit(1)

        bio_communities: dict[int, list[str]] = {}
        bio_labels: dict[int, str] = {}
        _bio_analysis = bio_target / _SPRAWL_OUT / ".sprawl_analysis.json"
        if _bio_analysis.exists():
            try:
                _an = json.loads(_bio_analysis.read_text(encoding="utf-8"))
                bio_communities = {int(k): v for k, v in (_an.get("communities") or {}).items()}
            except Exception:
                bio_communities = {}
        if not bio_communities:
            # Fallback to the per-node `community` attribute graph.json carries,
            # same as `export html` does when the analysis sidecar is missing.
            _grouped: dict[int, list[str]] = {}
            for _nid, _nd in bio_G.nodes(data=True):
                _cid = _nd.get("community")
                if isinstance(_cid, int):
                    _grouped.setdefault(_cid, []).append(_nid)
            bio_communities = _grouped
        _bio_labels_path = bio_target / _SPRAWL_OUT / ".sprawl_labels.json"
        if _bio_labels_path.exists():
            try:
                _lb = json.loads(_bio_labels_path.read_text(encoding="utf-8"))
                bio_labels = {int(k): str(v) for k, v in (_lb or {}).items()}
            except Exception:
                bio_labels = {}

        if out_path is None:
            out_path = bio_target / _SPRAWL_OUT / (
                "BIOGRAPHY.md" if md else "BIOGRAPHY.html"
            )

        from sprawl.exporters.biography import write_biography

        # A2: write_biography only links back to index.html/module-docs when
        # it finds them already on disk next to `out_path` (see its own
        # docstring — to_html/to_markdown are pure and cannot check
        # themselves). Refresh the front door *before* rendering so a
        # first-ever `sprawl biography` run can still link to it, not just a
        # second one; best-effort, since a stale/missing front door must
        # never block the biography itself from being written.
        try:
            from sprawl.exporters.index_html import write_index_html as _write_index_html

            _write_index_html(out_path.parent)
        except Exception:
            pass

        written = write_biography(
            bio_G,
            bio_communities,
            bio_target,
            out_path,
            community_labels=bio_labels or None,
            repo_name=bio_name or bio_target.name,
            markdown=md,
            llm=not bio_no_llm,
            backend=bio_backend,
            verbose=True,
            repo_url=bio_repo_url,
            theme=bio_theme,
            interactive_map=bio_interactive_map,
            og_image=bio_og_image or "",
        )
        print(f"Biography written: {written}")
        if not md:
            print("  open it in any browser - it is fully self-contained")

        # A2 (docs/plan/26-09-07-audit-launch.md): biography is the natural
        # "end of a workflow" moment to refresh the front door — it is the
        # flagship human-readable artifact and usually the last thing
        # generated in a session. Best-effort and silent on failure: a front
        # door refresh must never turn a successful `sprawl biography` run
        # into a failure.
        try:
            from sprawl.exporters.index_html import write_index_html as _write_index_html

            _index_written = _write_index_html(written.parent)
            print(f"Front door updated: {_index_written}")
        except Exception:
            pass

    elif cmd == "index":
        # sprawl index [path] [--dir PATH]
        #
        # A2 (docs/plan/26-09-07-audit-launch.md): sprawl-out/ can hold a
        # biography, a WebGL map, module-docs, a wiki, and a callflow export
        # with nothing linking them together. This scans whichever of those
        # actually exist on disk right now and writes one front-door page,
        # sprawl-out/index.html, plus the local usage-counter summary.
        _idx_args = sys.argv[2:]
        _idx_source = "."
        _idx_dir_override: str | None = None
        i = 0
        while i < len(_idx_args):
            a = _idx_args[i]
            if a == "--dir" and i + 1 < len(_idx_args):
                _idx_dir_override = _idx_args[i + 1]; i += 2
            elif a.startswith("--dir="):
                _idx_dir_override = a.split("=", 1)[1]; i += 1
            # -h/--help is caught by __main__._run_cli's universal help guard
            # before dispatch_command ever runs (index is not in
            # _FREE_TEXT_CMDS) — no per-subcommand handler needed here.
            elif not a.startswith("-"):
                _idx_source = a; i += 1
            else:
                i += 1

        if _idx_dir_override is not None:
            _idx_out_dir = Path(_idx_dir_override).expanduser()
        else:
            _idx_out_dir = Path(_idx_source).expanduser().resolve() / _SPRAWL_OUT

        from sprawl.exporters.index_html import discover_artifacts as _discover_artifacts
        from sprawl.exporters.index_html import write_index_html as _write_index_html

        _idx_written = _write_index_html(_idx_out_dir)
        _idx_found = [a for a in _discover_artifacts(_idx_out_dir) if a.found]
        print(f"Front door written: {_idx_written}")
        print(f"  {len(_idx_found)} artifact(s) found: " + (
            ", ".join(a.title for a in _idx_found) if _idx_found else "none yet"
        ))
        print("  open it in any browser - it is fully self-contained")

    elif cmd == "cache-check":
        # sprawl cache-check <files_from> [--root <dir>] [--mode <m> | --deep]
        #                       [--prompt-file <path>]
        # Reads file paths (one per line) from <files_from>, checks semantic cache.
        # --mode deep (or --deep) checks the cache/semantic-deep/ namespace
        # written by `extract --mode deep` instead of cache/semantic/ (#1894).
        # --prompt-file names the extraction prompt the caller will use (an agent's
        # references/extraction-spec.md), restricting hits to entries produced by
        # that same prompt (#1939). Omitting it reads the unattributed layout, which
        # cannot see entries a fingerprinted run wrote.
        # Writes:
        #   sprawl-out/.sprawl_cached.json   — already-cached nodes/edges/hyperedges
        #   sprawl-out/.sprawl_uncached.txt  — paths that need extraction
        # Stdout: "Cache: N hit, M miss"
        from sprawl.cache import check_semantic_cache
        if len(sys.argv) < 3:
            print("Usage: sprawl cache-check <files_from> [--root <dir>] "
                  "[--mode <m> | --deep] [--prompt-file <path>]", file=sys.stderr)
            sys.exit(1)
        files_from = Path(sys.argv[2])
        root = Path(".")
        cache_mode: str | None = None
        prompt_file: str | None = None
        i = 3
        while i < len(sys.argv):
            if sys.argv[i] == "--root" and i + 1 < len(sys.argv):
                root = Path(sys.argv[i + 1])
                i += 2
            elif sys.argv[i] == "--mode" and i + 1 < len(sys.argv):
                cache_mode = sys.argv[i + 1]
                i += 2
            elif sys.argv[i].startswith("--mode="):
                cache_mode = sys.argv[i].split("=", 1)[1]
                i += 1
            elif sys.argv[i] == "--deep":
                cache_mode = "deep"
                i += 1
            elif sys.argv[i] == "--prompt-file" and i + 1 < len(sys.argv):
                prompt_file = sys.argv[i + 1]
                i += 2
            elif sys.argv[i].startswith("--prompt-file="):
                prompt_file = sys.argv[i].split("=", 1)[1]
                i += 1
            else:
                i += 1
        files = [f for f in files_from.read_text(encoding="utf-8").splitlines() if f.strip()]
        cached_nodes, cached_edges, cached_hyperedges, uncached = check_semantic_cache(
            files, root, mode=cache_mode, prompt_file=prompt_file
        )
        out = root / _SPRAWL_OUT
        out.mkdir(parents=True, exist_ok=True)
        if cached_nodes or cached_edges or cached_hyperedges:
            (out / ".sprawl_cached.json").write_text(
                json.dumps({"nodes": cached_nodes, "edges": cached_edges, "hyperedges": cached_hyperedges},
                           ensure_ascii=False),
                encoding="utf-8",
            )
        (out / ".sprawl_uncached.txt").write_text("\n".join(uncached), encoding="utf-8")
        print(f"Cache: {len(files) - len(uncached)} hit, {len(uncached)} miss")

    elif cmd == "merge-chunks":
        # sprawl merge-chunks <chunk_glob_or_files...> --out <path>
        # Concatenates .sprawl_chunk_*.json files written by semantic subagents.
        # Deduplicates nodes by id (first writer wins). Sums token counts.
        import glob as _glob
        if len(sys.argv) < 3:
            print("Usage: sprawl merge-chunks <chunk_files...> --out <path>", file=sys.stderr)
            sys.exit(1)
        out_path: Path | None = None
        chunk_args: list[str] = []
        i = 2
        while i < len(sys.argv):
            if sys.argv[i] == "--out" and i + 1 < len(sys.argv):
                out_path = Path(sys.argv[i + 1])
                i += 2
            else:
                chunk_args.append(sys.argv[i])
                i += 1
        if not out_path:
            print("error: --out <path> required", file=sys.stderr)
            sys.exit(1)
        chunk_files: list[str] = []
        for arg in chunk_args:
            expanded = _glob.glob(arg)
            chunk_files.extend(sorted(expanded) if expanded else [arg])
        merged: dict = {"nodes": [], "edges": [], "hyperedges": [], "input_tokens": 0, "output_tokens": 0}
        seen_ids: set[str] = set()
        valid_chunks = 0
        # These chunk files are untrusted subagent output. load_validated_...
        # stats the file size BEFORE reading it (so a multi-GB chunk can't blow up
        # memory), parses the JSON, and validates the security caps + the node/
        # edge id charset that blocks path traversal (#825) — the same enforcement
        # the skill merge path applies. A bad chunk is skipped with a warning
        # while valid siblings still merge; if every chunk is invalid, fail
        # closed instead of reporting success and replacing --out with an empty
        # semantic layer. Deliberately NOT wired into
        # build_from_json/load_graph_json, which must keep loading valid
        # pre-existing graphs. file_type is left to build's coercion (#840).
        from sprawl.semantic_cleanup import load_validated_semantic_fragment
        for cf in chunk_files:
            chunk, _chunk_errs = load_validated_semantic_fragment(Path(cf))
            if _chunk_errs:
                print(
                    f"[sprawl merge-chunks] warning: skipping invalid chunk {cf}: "
                    f"{'; '.join(_chunk_errs[:3])}",
                    file=sys.stderr,
                )
                continue
            valid_chunks += 1
            for n in chunk.get("nodes", []):
                if n.get("id") not in seen_ids:
                    seen_ids.add(n["id"])
                    merged["nodes"].append(n)
            merged["edges"].extend(chunk.get("edges", []))
            merged["hyperedges"].extend(chunk.get("hyperedges", []))
            # Coerce token counts: a chunk is untrusted, so a non-numeric
            # input_tokens/output_tokens must not abort the whole merge with a
            # TypeError after other chunks already merged.
            for _tok in ("input_tokens", "output_tokens"):
                _v = chunk.get(_tok, 0)
                merged[_tok] += _v if isinstance(_v, (int, float)) else 0
        if not valid_chunks:
            print(
                f"[sprawl merge-chunks] error: no valid chunks to merge; "
                f"refusing to write {out_path}",
                file=sys.stderr,
            )
            sys.exit(1)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        from sprawl.paths import write_json_atomic as _wja
        _wja(out_path, merged, ensure_ascii=False)
        chunk_summary = (
            f"{valid_chunks} chunks"
            if valid_chunks == len(chunk_files)
            else f"{valid_chunks} of {len(chunk_files)} chunks"
        )
        print(
            f"Merged {chunk_summary}: {len(merged['nodes'])} nodes, {len(merged['edges'])} edges, "
            f"{merged['input_tokens']:,} in / {merged['output_tokens']:,} out tokens"
        )

    elif cmd == "merge-semantic":
        # sprawl merge-semantic --cached <path> --new <path> --out <path>
        # Merges cached semantic results with freshly-extracted chunk results.
        # Deduplicates nodes by id (cached entries take priority over new ones).
        if len(sys.argv) < 3:
            print("Usage: sprawl merge-semantic --cached <path> --new <path> --out <path>", file=sys.stderr)
            sys.exit(1)
        cached_path: Path | None = None
        new_path: Path | None = None
        out_path2: Path | None = None
        i = 2
        while i < len(sys.argv):
            if sys.argv[i] == "--cached" and i + 1 < len(sys.argv):
                cached_path = Path(sys.argv[i + 1]); i += 2
            elif sys.argv[i] == "--new" and i + 1 < len(sys.argv):
                new_path = Path(sys.argv[i + 1]); i += 2
            elif sys.argv[i] == "--out" and i + 1 < len(sys.argv):
                out_path2 = Path(sys.argv[i + 1]); i += 2
            else:
                i += 1
        if not out_path2:
            print("error: --out <path> required", file=sys.stderr)
            sys.exit(1)
        empty: dict = {"nodes": [], "edges": [], "hyperedges": []}
        cached_data = json.loads(cached_path.read_text(encoding="utf-8")) if cached_path and cached_path.exists() else empty
        new_data = json.loads(new_path.read_text(encoding="utf-8")) if new_path and new_path.exists() else empty
        seen_ids2: set[str] = set()
        all_nodes: list[dict] = []
        for n in cached_data.get("nodes", []) + new_data.get("nodes", []):
            if n.get("id") not in seen_ids2:
                seen_ids2.add(n["id"])
                all_nodes.append(n)
        merged2 = {
            "nodes": all_nodes,
            "edges": cached_data.get("edges", []) + new_data.get("edges", []),
            "hyperedges": cached_data.get("hyperedges", []) + new_data.get("hyperedges", []),
        }
        out_path2.parent.mkdir(parents=True, exist_ok=True)
        from sprawl.paths import write_json_atomic as _wja
        _wja(out_path2, merged2, ensure_ascii=False)
        print(f"Merged: {len(merged2['nodes'])} nodes, {len(merged2['edges'])} edges")

    elif Path(cmd).exists() or cmd in (".", "..") or cmd.startswith(("./", "../", "/", "~")):
        # User ran `sprawl <path>` directly — treat as `sprawl extract <path>`.
        # Common when following the PowerShell note in README (`sprawl .`) or
        # copy-pasting skill invocations without the leading slash.
        sys.argv.insert(2, sys.argv[1])
        sys.argv[1] = "extract"
        _reenter_main()
    else:
        print(f"error: unknown command '{cmd}'", file=sys.stderr)
        print("Run 'sprawl --help' for usage.", file=sys.stderr)
        sys.exit(1)
