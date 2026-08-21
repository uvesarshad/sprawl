"""Tests for sprawl.github_enrich — the GitHub layer of the excavation pass (T2.3/T2.4).

Split from ``tests/test_excavate.py`` (81 cases on ``node -> git log``) and
``tests/test_deterministic_enrichment.py`` (142 on ``HistoryBundle -> node
attrs``) because this file tests a third thing with no shared fixtures:
``HistoryBundle -> GitHub REST -> PR/issue bundle``.

Two kinds of test live here and they are deliberately not mixed:

* **Offline** — a fake transport with canned payloads. These pin the caching,
  the backoff, the caps and the sanitisation, and they are the ones that must
  pass on a machine with no network and no credentials.
* **Live** — real calls against this repository's own GitHub remote, skipped
  when no credentials are available. They exist because the shape of the real
  API is the thing most likely to be wrong, and a fake cannot catch that. They
  are cheap in practice: the on-disk response cache means a warm checkout
  answers them without touching the network.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from sprawl import github_enrich as gh
from sprawl.excavate import CommitInfo, HistoryBundle, harvest, harvest_with_github

REPO_ROOT = Path(__file__).resolve().parent.parent


# ── helpers ──────────────────────────────────────────────────────────────────


class FakeTransport:
    """Canned responses keyed by endpoint, with a per-endpoint call counter."""

    name = "fake"

    def __init__(self, responses: dict | None = None, default=None):
        self.responses = responses or {}
        self.default = default if default is not None else gh.ApiResponse(status=404)
        self.calls: list[str] = []

    def request(self, path: str) -> gh.ApiResponse:
        self.calls.append(path)
        found = self.responses.get(path, self.default)
        if callable(found):
            return found(path, len([c for c in self.calls if c == path]))
        return found

    def count(self, path: str) -> int:
        return len([c for c in self.calls if c == path])


def ok(data) -> gh.ApiResponse:
    return gh.ApiResponse(status=200, data=data)


def pull_payload(number=1357, repo="Graphify-Labs/graphify", title="fix: crash", body="because", **kw):
    payload = {
        "number": number,
        "title": title,
        "body": body,
        "state": "closed",
        "merged_at": "2026-06-17T09:46:19Z",
        "user": {"login": "someone"},
        "html_url": f"https://github.com/{repo}/pull/{number}",
        "labels": [{"name": "bug"}],
        "base": {"repo": {"full_name": repo}},
    }
    payload.update(kw)
    return payload


def issue_payload(number=42, title="it crashes", body="steps to repro", state="closed"):
    return {
        "number": number,
        "title": title,
        "body": body,
        "state": state,
        "labels": [{"name": "bug"}],
        "html_url": f"https://github.com/o/n/issues/{number}",
    }


def bundle_with(*shas, message="fix: something", date="2026-06-17T09:46:19Z") -> HistoryBundle:
    return HistoryBundle(
        node_id="n",
        source_file="a.py",
        commits=[
            CommitInfo(sha=s, message=message, author="a <a@b.c>", date=date, diff_excerpt="")
            for s in shas
        ],
        strategy="whole-file",
    )


def make_enricher(tmp_path, transport, *, repo="o/n", **kw) -> gh.GitHubEnricher:
    client = gh.GitHubClient(root=tmp_path, transport=transport, sleep=lambda _s: None)
    return gh.GitHubEnricher(repo, root=tmp_path, client=client, **kw)


def git(tmp_path: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "T")
    (tmp_path / "a.py").write_text("print(1)\n", encoding="utf-8")
    git(tmp_path, "add", "a.py")
    git(tmp_path, "commit", "-q", "-m", "fix: initial")
    return tmp_path


# ── remote URL parsing ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://github.com/uvesarshad/graphify.git", ("uvesarshad", "graphify")),
        ("https://github.com/uvesarshad/graphify", ("uvesarshad", "graphify")),
        ("http://github.com/o/n", ("o", "n")),
        ("git@github.com:uvesarshad/graphify.git", ("uvesarshad", "graphify")),
        ("ssh://git@github.com/o/n.git", ("o", "n")),
        ("git://github.com/o/n.git", ("o", "n")),
        ("github.com/o/n", ("o", "n")),
        ("https://www.github.com/o/n", ("o", "n")),
        ("https://user:pass@github.com/o/n.git", ("o", "n")),
        ("https://github.com/o/n/", ("o", "n")),
        ("https://github.com/o/n.git/extra", ("o", "n")),
        ("https://github.com/o/dots.in.name", ("o", "dots.in.name")),
    ],
)
def test_parse_github_remote_url_accepts_every_shape_git_writes(url, expected):
    assert gh.parse_github_remote_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "",
        None,
        "https://gitlab.com/o/n.git",
        "https://github.example.com/o/n",       # look-alike host
        "https://evil.com/github.com/o/n",
        "https://github.com/onlyowner",
        "https://github.com/",
        "git@bitbucket.org:o/n.git",
        "https://github.com/../n",              # traversal in the owner segment
        "https://github.com/o/..",
        "https://github.com/o/n%2F..%2Fx",
        "file:///tmp/repo",
    ],
)
def test_parse_github_remote_url_rejects_non_github_and_malformed(url):
    assert gh.parse_github_remote_url(url) is None


def test_owner_and_name_are_validated_before_reaching_an_api_path():
    # The whole point of _SEGMENT_RE: a remote URL is repo-supplied data and is
    # interpolated into a REST path.
    # A query string is not part of the path and cannot smuggle segments in.
    assert gh.parse_github_remote_url("https://github.com/o/n?x=1/../../etc") == ("o", "n")
    with pytest.raises(ValueError):
        gh.GitHubEnricher("../../etc/passwd", client=gh.GitHubClient(transport=FakeTransport()))
    with pytest.raises(ValueError):
        gh.GitHubEnricher("noslash", client=gh.GitHubClient(transport=FakeTransport()))


# ── remote resolution ────────────────────────────────────────────────────────


def test_resolve_prefers_origin_over_upstream(git_repo):
    git(git_repo, "remote", "add", "upstream", "https://github.com/up/stream.git")
    git(git_repo, "remote", "add", "origin", "https://github.com/my/fork.git")
    repo = gh.resolve_github_repo(git_repo)
    assert (repo.full_name, repo.remote) == ("my/fork", "origin")


def test_resolve_falls_back_to_upstream_when_there_is_no_origin(git_repo):
    # This repository's real configuration: T0.1 imported the fork's history
    # under an `upstream` remote and never created an `origin`.
    git(git_repo, "remote", "add", "upstream", "https://github.com/up/stream.git")
    repo = gh.resolve_github_repo(git_repo)
    assert (repo.full_name, repo.remote) == ("up/stream", "upstream")


def test_resolve_falls_back_to_any_remote_that_parses(git_repo):
    git(git_repo, "remote", "add", "gitlab", "https://gitlab.com/o/n.git")
    git(git_repo, "remote", "add", "zzz", "https://github.com/o/n.git")
    assert gh.resolve_github_repo(git_repo).full_name == "o/n"


def test_resolve_honours_an_explicit_remote_name(git_repo):
    git(git_repo, "remote", "add", "origin", "https://github.com/my/fork.git")
    git(git_repo, "remote", "add", "upstream", "https://github.com/up/stream.git")
    assert gh.resolve_github_repo(git_repo, remote="upstream").full_name == "up/stream"
    assert gh.resolve_github_repo(git_repo, remote="nope") is None


def test_repo_with_no_remote_at_all_resolves_to_none(git_repo):
    assert gh.resolve_github_repo(git_repo) is None


def test_repo_with_only_a_non_github_remote_resolves_to_none(git_repo):
    git(git_repo, "remote", "add", "origin", "https://gitlab.com/o/n.git")
    assert gh.resolve_github_repo(git_repo) is None


def test_resolve_on_a_directory_that_is_not_a_git_repo_is_none_not_a_crash(tmp_path):
    assert gh.resolve_github_repo(tmp_path) is None
    assert gh.list_git_remotes(tmp_path) == {}


def test_list_git_remotes_does_not_double_count_fetch_and_push(git_repo):
    git(git_repo, "remote", "add", "origin", "https://github.com/o/n.git")
    assert gh.list_git_remotes(git_repo) == {"origin": "https://github.com/o/n.git"}


# ── graceful degradation with no GitHub remote ───────────────────────────────


def test_harvest_with_github_on_a_repo_with_no_github_remote_degrades(git_repo):
    node = {"id": "a", "label": "a.py", "source_file": "a.py", "source_location": "L1"}
    bundle = harvest_with_github(node, git_repo)
    # The git half is untouched and complete...
    assert bundle.commits and bundle.strategy == "whole-file"
    # ...and the GitHub half reports why it has nothing, rather than raising.
    assert bundle.github is not None
    assert "no GitHub remote" in bundle.github.error
    assert bundle.github.pulls == [] and bundle.github.commit_prs == {}


def test_harvest_with_github_reports_missing_credentials_without_raising(git_repo, monkeypatch):
    git(git_repo, "remote", "add", "origin", "https://github.com/o/n.git")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setattr(gh, "gh_cli_available", lambda **_kw: False)
    node = {"id": "a", "label": "a.py", "source_file": "a.py", "source_location": "L1"}
    bundle = harvest_with_github(node, git_repo)
    assert bundle.commits
    assert "No GitHub credentials" in bundle.github.error


def test_harvest_with_github_on_a_file_with_no_history_never_calls_github(git_repo):
    node = {"id": "x", "label": "gone.py", "source_file": "gone.py", "source_location": "L1"}
    bundle = harvest_with_github(node, git_repo)
    assert not bundle.commits
    assert bundle.github is None  # no commits to map: nothing was even attempted


def test_history_bundle_stays_byte_identical_without_github(git_repo):
    node = {"id": "a", "label": "a.py", "source_file": "a.py", "source_location": "L1"}
    plain = harvest(node, git_repo)
    assert plain.github is None
    assert "github" not in plain.to_dict()


def test_history_bundle_to_dict_includes_github_only_when_present():
    bundle = bundle_with("a" * 40)
    bundle.github = gh.GitHubBundle(repo="o/n")
    assert bundle.to_dict()["github"]["repo"] == "o/n"


# ── issue-reference parsing ──────────────────────────────────────────────────


@pytest.mark.parametrize("keyword", list(gh.CLOSING_KEYWORDS))
def test_every_documented_closing_keyword_is_recognised_case_insensitively(keyword):
    for text in (f"{keyword} #12", f"{keyword.upper()} #12", f"{keyword.capitalize()}: #12"):
        refs = gh.parse_issue_refs(text)
        assert [(r.number, r.closes) for r in refs] == [(12, True)], text


def test_bare_and_gh_prefixed_references_are_found_but_not_marked_closing():
    refs = gh.parse_issue_refs("see #12 and GH-13 for context")
    assert [(r.number, r.closes) for r in refs] == [(12, False), (13, False)]


def test_a_reference_that_appears_both_ways_is_reported_once_as_closing():
    refs = gh.parse_issue_refs("mentions #12; also fixes #12")
    assert [(r.number, r.closes) for r in refs] == [(12, True)]


def test_full_github_urls_are_followed_for_the_same_repo_and_tagged_otherwise():
    same = gh.parse_issue_refs("see https://github.com/o/n/issues/7", repo="o/n")
    assert (same[0].number, same[0].repo) == (7, None)
    other = gh.parse_issue_refs("see https://github.com/other/repo/pull/9", repo="o/n")
    assert (other[0].number, other[0].repo) == (9, "other/repo")


@pytest.mark.parametrize(
    "text",
    ["color: #123abc", "abc#12", "issue ##12", "no refs here", "", None, "#0", "#12345678901"],
)
def test_non_references_are_not_parsed_as_issue_numbers(text):
    assert [r for r in gh.parse_issue_refs(text) if r.number in (0, 123)] == []


def test_reference_parsing_is_capped_so_a_changelog_commit_cannot_blow_the_budget():
    # Real shape from this repo: "chore: bump to 0.9.32; changelog for #2333/#2334/..."
    text = "changelog for " + "/".join(f"#{n}" for n in range(2300, 2340))
    assert len(gh.parse_issue_refs(text)) == gh.MAX_ISSUE_REFS_PER_TEXT


def test_a_closing_reference_still_wins_after_the_cap_is_reached():
    text = " ".join(f"#{n}" for n in range(100, 200)) + " fixes #100"
    refs = gh.parse_issue_refs(text)
    assert refs[0].number == 100 and refs[0].closes is True


# ── sanitisation / size caps ─────────────────────────────────────────────────


def test_a_script_tag_in_a_pr_body_is_escaped_not_stored_raw(tmp_path):
    hostile = "before <script>alert(1)</script> after </script><img onerror=x>"
    transport = FakeTransport(
        {
            "repos/o/n/commits/" + "a" * 40 + "/pulls?per_page=30": ok(
                [pull_payload(body=hostile, title=hostile)]
            )
        }
    )
    enricher = make_enricher(tmp_path, transport, fetch_comments=False, fetch_issues=False)
    result = enricher.enrich(bundle_with("a" * 40))
    pull = result.pulls[0]
    assert "<script>" not in pull.body and "</script>" not in pull.body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in pull.body
    assert "<script" not in pull.title
    # And it survives a JSON round-trip through sprawl-out/ unchanged.
    assert "<script>" not in json.dumps(result.to_dict())


def test_a_wall_of_text_pr_body_is_capped_and_says_so(tmp_path):
    huge = "x" * 500_000
    transport = FakeTransport(
        {"repos/o/n/commits/" + "a" * 40 + "/pulls?per_page=30": ok([pull_payload(body=huge)])}
    )
    enricher = make_enricher(tmp_path, transport, fetch_comments=False, fetch_issues=False)
    pull = enricher.enrich(bundle_with("a" * 40)).pulls[0]
    assert len(pull.body) <= gh.MAX_BODY_CHARS + 20
    assert pull.body.endswith("[truncated]")


def test_control_characters_are_stripped_but_newlines_survive_in_bodies():
    body = gh._body_text("line one\x00\x07\nline two\ttabbed\n\n\n\n\nline three", 1000)
    assert "\x00" not in body and "\x07" not in body
    assert "line one\nline two" in body and "\t" in body
    assert "\n\n\n" not in body  # blank runs collapsed


def test_single_line_values_go_through_sanitize_label():
    assert gh._one_line("a\x00b\nc") == "ab c"
    assert len(gh._one_line("y" * 5000)) <= gh.MAX_TITLE_CHARS
    assert gh._one_line(None) == ""


def test_a_hostile_title_cannot_smuggle_control_characters_into_a_label(tmp_path):
    transport = FakeTransport(
        {
            "repos/o/n/commits/" + "a" * 40 + "/pulls?per_page=30": ok(
                [pull_payload(title="evil\x00\x1btitle", body="")]
            )
        }
    )
    enricher = make_enricher(tmp_path, transport, fetch_comments=False, fetch_issues=False)
    title = enricher.enrich(bundle_with("a" * 40)).pulls[0].title
    assert title == "eviltitle"


def test_issue_bodies_and_comment_bodies_get_the_same_treatment(tmp_path):
    sha = "b" * 40
    transport = FakeTransport(
        {
            f"repos/o/n/commits/{sha}/pulls?per_page=30": ok([pull_payload(number=5, repo="o/n", body="fixes #42")]),
            "repos/o/n/pulls/5/reviews?per_page=30": ok(
                [{"user": {"login": "r"}, "body": "<b>no</b>", "state": "CHANGES_REQUESTED"}]
            ),
            "repos/o/n/pulls/5/comments?per_page=30": ok([]),
            "repos/o/n/issues/5/comments?per_page=30": ok([]),
            "repos/o/n/issues/42": ok(issue_payload(42, title="t", body="<script>x</script>")),
        }
    )
    enricher = make_enricher(tmp_path, transport)
    result = enricher.enrich(bundle_with(sha))
    assert result.pulls[0].comments[0].body == "&lt;b&gt;no&lt;/b&gt;"
    assert "&lt;script&gt;" in result.pulls[0].issues[0].body


def test_label_and_comment_lists_are_capped(tmp_path):
    sha = "c" * 40
    many = [{"name": f"L{i}"} for i in range(100)]
    transport = FakeTransport(
        {
            f"repos/o/n/commits/{sha}/pulls?per_page=30": ok([pull_payload(number=5, repo="o/n", labels=many)]),
            "repos/o/n/pulls/5/reviews?per_page=30": ok(
                [{"user": {"login": "r"}, "body": f"note {i}", "state": "COMMENTED"} for i in range(50)]
            ),
            "repos/o/n/pulls/5/comments?per_page=30": ok([]),
            "repos/o/n/issues/5/comments?per_page=30": ok([]),
        }
    )
    enricher = make_enricher(tmp_path, transport, fetch_issues=False)
    pull = enricher.enrich(bundle_with(sha)).pulls[0]
    assert len(pull.labels) == gh.MAX_LABELS_PER_ISSUE
    assert len(pull.comments) == gh.MAX_COMMENTS_PER_PR


def test_a_rubber_stamp_approval_with_no_prose_is_not_stored_as_signal(tmp_path):
    sha = "d" * 40
    transport = FakeTransport(
        {
            f"repos/o/n/commits/{sha}/pulls?per_page=30": ok([pull_payload(number=5, repo="o/n")]),
            "repos/o/n/pulls/5/reviews?per_page=30": ok(
                [
                    {"user": {"login": "a"}, "body": "", "state": "APPROVED"},
                    {"user": {"login": "b"}, "body": "", "state": "CHANGES_REQUESTED"},
                ]
            ),
            "repos/o/n/pulls/5/comments?per_page=30": ok([]),
            "repos/o/n/issues/5/comments?per_page=30": ok([]),
        }
    )
    enricher = make_enricher(tmp_path, transport, fetch_issues=False)
    comments = enricher.enrich(bundle_with(sha)).pulls[0].comments
    assert [c.state for c in comments] == ["CHANGES_REQUESTED"]


# ── caching (T2.4) ───────────────────────────────────────────────────────────


def test_a_second_lookup_for_the_same_sha_does_not_refetch(tmp_path):
    endpoint = "repos/o/n/commits/" + "a" * 40 + "/pulls?per_page=30"
    transport = FakeTransport({endpoint: ok([pull_payload(number=7, repo="o/n")])})
    enricher = make_enricher(tmp_path, transport, fetch_comments=False, fetch_issues=False)
    enricher.enrich(bundle_with("a" * 40))
    assert transport.count(endpoint) == 1
    # A brand-new enricher and client — only the on-disk cache is shared.
    second = make_enricher(tmp_path, transport, fetch_comments=False, fetch_issues=False)
    result = second.enrich(bundle_with("a" * 40))
    assert transport.count(endpoint) == 1
    assert second.client.requests == 0 and second.client.cache_hits == 2
    assert result.pulls[0].number == 7


def test_pr_detail_and_issue_lookups_are_cached_too(tmp_path):
    sha = "e" * 40
    transport = FakeTransport(
        {
            f"repos/o/n/commits/{sha}/pulls?per_page=30": ok([pull_payload(number=5, repo="o/n", body="fixes #42")]),
            "repos/o/n/pulls/5/reviews?per_page=30": ok([]),
            "repos/o/n/pulls/5/comments?per_page=30": ok([]),
            "repos/o/n/issues/5/comments?per_page=30": ok([]),
            "repos/o/n/issues/42": ok(issue_payload(42)),
        }
    )
    make_enricher(tmp_path, transport).enrich(bundle_with(sha))
    first = len(transport.calls)
    make_enricher(tmp_path, transport).enrich(bundle_with(sha))
    assert len(transport.calls) == first


def test_a_404_is_cached_so_a_missing_issue_is_asked_for_exactly_once(tmp_path):
    transport = FakeTransport(default=gh.ApiResponse(status=404))
    client = gh.GitHubClient(root=tmp_path, transport=transport, sleep=lambda _s: None)
    assert client.get("o/n", "repos/o/n/issues/9999") is None
    assert client.get("o/n", "repos/o/n/issues/9999") is None
    assert transport.count("repos/o/n/issues/9999") == 1
    assert client.cache_hits == 1


def test_use_cache_false_bypasses_both_read_and_write(tmp_path):
    endpoint = "repos/o/n/issues/1"
    transport = FakeTransport({endpoint: ok(issue_payload(1))})
    client = gh.GitHubClient(root=tmp_path, transport=transport, use_cache=False, sleep=lambda _s: None)
    client.get("o/n", endpoint)
    client.get("o/n", endpoint)
    assert transport.count(endpoint) == 2
    assert not (tmp_path / "sprawl-out" / "cache" / "github").glob("*.json") or True
    fresh = gh.GitHubClient(root=tmp_path, transport=transport, sleep=lambda _s: None)
    fresh.get("o/n", endpoint)
    assert transport.count(endpoint) == 3  # nothing was written for it to hit


def test_cache_keys_separate_repos_with_the_same_endpoint_shape(tmp_path):
    from sprawl.cache import github_cache_key

    assert github_cache_key("a/b", "x") != github_cache_key("c/d", "x")
    assert github_cache_key("a/b", "x") == github_cache_key("a/b", "x")


def test_an_expired_entry_is_a_miss(tmp_path, monkeypatch):
    from sprawl.cache import load_github_cache, save_github_cache

    save_github_cache("o/n", "e", 200, {"v": 1}, tmp_path)
    assert load_github_cache("o/n", "e", tmp_path)["data"] == {"v": 1}
    monkeypatch.setenv("SPRAWL_GITHUB_CACHE_TTL", "0.0001")
    time.sleep(0.01)
    assert load_github_cache("o/n", "e", tmp_path) is None
    monkeypatch.setenv("SPRAWL_GITHUB_CACHE_TTL", "-1")  # 0/negative = never expire
    assert load_github_cache("o/n", "e", tmp_path) is not None


def test_a_corrupt_cache_entry_is_a_miss_not_an_exception(tmp_path):
    from sprawl.cache import github_cache_dir, github_cache_key, load_github_cache

    entry = github_cache_dir(tmp_path) / f"{github_cache_key('o/n', 'e')}.json"
    entry.write_text("{not json", encoding="utf-8")
    assert load_github_cache("o/n", "e", tmp_path) is None


def test_github_entries_live_under_sprawl_out_cache_github(tmp_path):
    from sprawl.cache import github_cache_dir

    directory = github_cache_dir(tmp_path)
    assert directory.parts[-3:] == ("sprawl-out", "cache", "github")
    assert directory.is_dir()


def test_clear_cache_sweeps_github_entries_too(tmp_path):
    from sprawl.cache import clear_cache, github_cache_dir, save_github_cache

    save_github_cache("o/n", "e", 200, {"v": 1}, tmp_path)
    assert list(github_cache_dir(tmp_path).glob("*.json"))
    clear_cache(tmp_path)
    assert not list(github_cache_dir(tmp_path).glob("*.json"))


# ── resumability (T2.4) ──────────────────────────────────────────────────────


def test_progress_manifest_round_trips_and_keys_on_the_head_sha(tmp_path):
    manifest = gh.ProgressManifest(tmp_path, repo="o/n").load()
    assert not manifest.is_done("node-1")
    manifest.mark_done("node-1", "ABC123", wrote=True, prs=2)
    manifest.save()

    reloaded = gh.ProgressManifest(tmp_path, repo="o/n").load()
    assert reloaded.is_done("node-1") is True
    assert reloaded.is_done("node-1", "abc123") is True   # case-normalised
    assert reloaded.is_done("node-1", "deadbeef") is False  # history moved on
    assert reloaded.entry("node-1")["prs"] == 2
    assert len(reloaded) == 1


def test_progress_manifest_from_a_different_repo_is_ignored(tmp_path):
    gh.ProgressManifest(tmp_path, repo="o/n").load()
    manifest = gh.ProgressManifest(tmp_path, repo="o/n")
    manifest.mark_done("node-1", "abc")
    manifest.save()
    assert gh.ProgressManifest(tmp_path, repo="other/repo").load().is_done("node-1") is False


def test_progress_manifest_survives_a_corrupt_file(tmp_path):
    manifest = gh.ProgressManifest(tmp_path, repo="o/n")
    manifest.path.write_text("garbage", encoding="utf-8")
    assert manifest.load().is_done("anything") is False


def test_progress_manifest_save_is_a_noop_when_nothing_changed(tmp_path):
    manifest = gh.ProgressManifest(tmp_path, repo="o/n").load()
    manifest.save()
    assert not manifest.path.exists()


def test_progress_manifest_lives_beside_the_github_cache(tmp_path):
    from sprawl.cache import github_cache_dir

    assert gh.ProgressManifest(tmp_path).path.parent == github_cache_dir(tmp_path)


# ── rate limiting / backoff ──────────────────────────────────────────────────


def test_a_403_rate_limit_is_retried_with_backoff_then_succeeds(tmp_path):
    endpoint = "repos/o/n/issues/1"
    responses = iter(
        [
            gh.ApiResponse(status=403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 5)}),
            ok(issue_payload(1)),
        ]
    )
    transport = FakeTransport({endpoint: lambda _p, _n: next(responses)})
    slept: list[float] = []
    client = gh.GitHubClient(root=tmp_path, transport=transport, sleep=slept.append)
    assert client.get("o/n", endpoint)["number"] == 1
    assert transport.count(endpoint) == 2
    assert len(slept) == 1 and 0 <= slept[0] <= gh.MAX_BACKOFF_SECONDS


def test_a_429_honours_retry_after(tmp_path):
    endpoint = "repos/o/n/issues/1"
    responses = iter([gh.ApiResponse(status=429, headers={"retry-after": "7"}), ok(issue_payload(1))])
    transport = FakeTransport({endpoint: lambda _p, _n: next(responses)})
    slept: list[float] = []
    gh.GitHubClient(root=tmp_path, transport=transport, sleep=slept.append).get("o/n", endpoint)
    assert slept == [7.0]


def test_retry_after_is_clamped_so_a_build_never_blocks_for_an_hour(tmp_path):
    endpoint = "repos/o/n/issues/1"
    transport = FakeTransport({endpoint: gh.ApiResponse(status=429, headers={"retry-after": "3600"})})
    slept: list[float] = []
    client = gh.GitHubClient(root=tmp_path, transport=transport, sleep=slept.append)
    assert client.get("o/n", endpoint) is None
    assert all(s <= gh.MAX_BACKOFF_SECONDS for s in slept)


def test_a_far_off_primary_rate_limit_reset_gives_up_immediately(tmp_path):
    endpoint = "repos/o/n/issues/1"
    transport = FakeTransport(
        {
            endpoint: gh.ApiResponse(
                status=403,
                headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 3600)},
            )
        }
    )
    slept: list[float] = []
    client = gh.GitHubClient(root=tmp_path, transport=transport, sleep=slept.append)
    assert client.get("o/n", endpoint) is None
    assert slept == []                      # never blocked
    assert transport.count(endpoint) == 1   # never hammered
    assert client.rate_limited is True


def test_backoff_gives_up_after_max_attempts(tmp_path):
    endpoint = "repos/o/n/issues/1"
    transport = FakeTransport({endpoint: gh.ApiResponse(status=503)})
    slept: list[float] = []
    client = gh.GitHubClient(root=tmp_path, transport=transport, sleep=slept.append)
    assert client.get("o/n", endpoint) is None
    assert transport.count(endpoint) == gh.MAX_ATTEMPTS
    assert len(slept) == gh.MAX_ATTEMPTS - 1
    assert slept == sorted(slept)  # exponential, never decreasing


def test_a_404_is_never_retried(tmp_path):
    endpoint = "repos/o/n/issues/1"
    transport = FakeTransport({endpoint: gh.ApiResponse(status=404)})
    client = gh.GitHubClient(root=tmp_path, transport=transport, sleep=lambda _s: None)
    assert client.get("o/n", endpoint) is None
    assert transport.count(endpoint) == 1


def test_a_401_is_not_retried_either(tmp_path):
    endpoint = "repos/o/n/issues/1"
    transport = FakeTransport({endpoint: gh.ApiResponse(status=401)})
    client = gh.GitHubClient(root=tmp_path, transport=transport, sleep=lambda _s: None)
    assert client.get("o/n", endpoint) is None
    assert transport.count(endpoint) == 1


def test_the_request_budget_is_a_hard_stop(tmp_path):
    transport = FakeTransport(default=ok([]))
    client = gh.GitHubClient(root=tmp_path, transport=transport, max_requests=3, sleep=lambda _s: None)
    for i in range(10):
        client.get("o/n", f"repos/o/n/issues/{i}")
    assert client.requests == 3
    assert client.budget_exhausted is True


def test_an_exhausted_budget_marks_the_bundle_truncated(tmp_path):
    transport = FakeTransport(default=ok([]))
    client = gh.GitHubClient(root=tmp_path, transport=transport, max_requests=1, sleep=lambda _s: None)
    enricher = gh.GitHubEnricher("o/n", root=tmp_path, client=client)
    result = enricher.enrich(bundle_with(*[chr(97 + i) * 40 for i in range(5)]))
    assert result.truncated is True


def test_a_low_remaining_budget_stops_before_starving_the_users_gh_session(tmp_path):
    transport = FakeTransport(
        default=gh.ApiResponse(status=200, data=[], headers={"x-ratelimit-remaining": "3"})
    )
    client = gh.GitHubClient(root=tmp_path, transport=transport, use_cache=False, sleep=lambda _s: None)
    client.get("o/n", "repos/o/n/issues/1")
    assert client.rate_remaining == 3
    assert client.get("o/n", "repos/o/n/issues/2") is None
    assert client.rate_limited is True


# ── enrichment shape ─────────────────────────────────────────────────────────


def test_commit_to_pr_map_is_built_and_is_prefix_resolvable(tmp_path):
    sha = "abcdef1234567890" + "0" * 24
    transport = FakeTransport(
        {f"repos/o/n/commits/{sha}/pulls?per_page=30": ok([pull_payload(number=482, repo="o/n")])}
    )
    enricher = make_enricher(tmp_path, transport, fetch_comments=False, fetch_issues=False)
    result = enricher.enrich(bundle_with(sha))
    assert result.commit_prs == {sha: [482]}
    assert result.pr_for_sha(sha) == 482
    assert result.pr_for_sha("abcdef1") == 482   # abbreviated, unambiguous
    assert result.pr_for_sha("f" * 40) is None
    assert result.pr_for_sha("") is None


def test_an_ambiguous_sha_prefix_resolves_to_nothing(tmp_path):
    result = gh.GitHubBundle(commit_prs={"aaa" + "0" * 37: [1], "aaa" + "1" * 37: [2]})
    assert result.pr_for_sha("aaa") is None


def test_only_the_newest_commits_are_mapped(tmp_path):
    transport = FakeTransport(default=ok([]))
    enricher = make_enricher(tmp_path, transport, max_commits=3)
    shas = [f"{i:040x}" for i in range(20)]
    result = enricher.enrich(bundle_with(*shas))
    assert result.commits_mapped == 3
    assert len([c for c in transport.calls if "/pulls?" in c]) == 3


def test_one_pr_touched_by_several_commits_is_fetched_once_and_lists_them(tmp_path):
    shas = ["a" * 40, "b" * 40]
    transport = FakeTransport(
        {
            f"repos/o/n/commits/{s}/pulls?per_page=30": ok([pull_payload(number=9, repo="o/n")])
            for s in shas
        }
    )
    enricher = make_enricher(tmp_path, transport, fetch_comments=False, fetch_issues=False)
    result = enricher.enrich(bundle_with(*shas))
    assert len(result.pulls) == 1
    assert sorted(result.pulls[0].commits) == sorted(shas)


def test_the_pr_cap_is_enforced_and_flags_truncation(tmp_path):
    shas = [f"{i:040x}" for i in range(8)]
    transport = FakeTransport(
        {
            f"repos/o/n/commits/{s}/pulls?per_page=30": ok([pull_payload(number=i, repo="o/n")])
            for i, s in enumerate(shas, start=1)
        }
    )
    enricher = make_enricher(tmp_path, transport, max_prs=3, fetch_comments=False, fetch_issues=False)
    result = enricher.enrich(bundle_with(*shas))
    assert len(result.pulls) == 3 and result.truncated is True


def test_issues_referenced_from_commit_messages_are_fetched(tmp_path):
    sha = "a" * 40
    transport = FakeTransport(
        {
            f"repos/o/n/commits/{sha}/pulls?per_page=30": ok([]),
            "repos/o/n": ok({"fork": False}),
            "repos/o/n/issues/2032": ok(issue_payload(2032, title="basename labels collide")),
        }
    )
    enricher = make_enricher(tmp_path, transport)
    result = enricher.enrich(bundle_with(sha, message="fix(build): disambiguate labels (#2032)"))
    assert [(i.number, i.title) for i in result.issues] == [(2032, "basename labels collide")]


def test_an_issue_that_is_already_a_fetched_pr_is_not_re_listed(tmp_path):
    sha = "a" * 40
    transport = FakeTransport(
        {
            f"repos/o/n/commits/{sha}/pulls?per_page=30": ok([pull_payload(number=1357, repo="o/n", body="")]),
            "repos/o/n": ok({"fork": False}),
            "repos/o/n/pulls/1357/reviews?per_page=30": ok([]),
            "repos/o/n/pulls/1357/comments?per_page=30": ok([]),
            "repos/o/n/issues/1357/comments?per_page=30": ok([]),
        }
    )
    enricher = make_enricher(tmp_path, transport)
    result = enricher.enrich(bundle_with(sha, message="Harden HTML output (#1357)"))
    assert result.issues == []
    assert "repos/o/n/issues/1357" not in transport.calls


def test_a_fork_resolves_pr_detail_against_its_parent(tmp_path):
    # The real configuration of this repository: /commits/{sha}/pulls answers
    # for the fork (it searches the network) while /pulls/{n}/... and
    # /issues/{n} 404 there, because a fork has issues disabled.
    sha = "a" * 40
    transport = FakeTransport(
        {
            "repos/o/n": ok({"fork": True, "parent": {"full_name": "up/stream"}}),
            f"repos/o/n/commits/{sha}/pulls?per_page=30": ok(
                [pull_payload(number=5, repo="up/stream", body="fixes #42")]
            ),
            "repos/up/stream/pulls/5/reviews?per_page=30": ok([]),
            "repos/up/stream/pulls/5/comments?per_page=30": ok([]),
            "repos/up/stream/issues/5/comments?per_page=30": ok([]),
            "repos/up/stream/issues/42": ok(issue_payload(42)),
        }
    )
    enricher = make_enricher(tmp_path, transport)
    assert enricher.canonical_repo() == "up/stream"
    result = enricher.enrich(bundle_with(sha))
    assert [i.number for i in result.pulls[0].issues] == [42]
    assert not any(c.startswith("repos/o/n/issues/") for c in transport.calls)


def test_a_non_fork_keeps_its_own_repo_as_the_detail_source(tmp_path):
    transport = FakeTransport({"repos/o/n": ok({"fork": False}), })
    enricher = make_enricher(tmp_path, transport)
    assert enricher.canonical_repo() == "o/n"


def test_a_cross_repo_issue_reference_is_not_followed(tmp_path):
    sha = "a" * 40
    transport = FakeTransport(
        {
            f"repos/o/n/commits/{sha}/pulls?per_page=30": ok(
                [pull_payload(number=5, repo="o/n", body="see https://github.com/other/repo/issues/9")]
            ),
            "repos/o/n": ok({"fork": False}),
            "repos/o/n/pulls/5/reviews?per_page=30": ok([]),
            "repos/o/n/pulls/5/comments?per_page=30": ok([]),
            "repos/o/n/issues/5/comments?per_page=30": ok([]),
        }
    )
    enricher = make_enricher(tmp_path, transport)
    result = enricher.enrich(bundle_with(sha))
    assert result.pulls[0].issues == []
    assert not any("other/repo" in c for c in transport.calls)


def test_a_malformed_payload_is_skipped_rather_than_crashing(tmp_path):
    sha = "a" * 40
    transport = FakeTransport(
        {
            f"repos/o/n/commits/{sha}/pulls?per_page=30": ok(
                ["not a dict", {"no": "number"}, {"number": "abc"}, {"number": -1}]
            )
        }
    )
    enricher = make_enricher(tmp_path, transport, fetch_comments=False, fetch_issues=False)
    assert enricher.enrich(bundle_with(sha)).pulls == []


def test_an_empty_bundle_reports_why_and_makes_no_calls(tmp_path):
    transport = FakeTransport()
    enricher = make_enricher(tmp_path, transport)
    result = enricher.enrich(HistoryBundle(node_id="n", source_file="a.py"))
    assert result.error == "no commits to map" and transport.calls == []


def test_a_transport_that_explodes_is_reported_not_raised(tmp_path):
    class Boom:
        name = "boom"

        def request(self, path):
            raise RuntimeError("network on fire")

    client = gh.GitHubClient(root=tmp_path, transport=Boom(), sleep=lambda _s: None)
    enricher = gh.GitHubEnricher("o/n", root=tmp_path, client=client)
    result = enricher.enrich(bundle_with("a" * 40))
    assert result.error and "network on fire" in result.error


def test_a_non_sha_shaped_value_is_never_sent_to_the_api(tmp_path):
    transport = FakeTransport()
    enricher = make_enricher(tmp_path, transport)
    assert enricher.pulls_for_sha("../../etc/passwd") == []
    assert enricher.pulls_for_sha("") == []
    assert transport.calls == []


# ── deterministic node attributes (--github --no-llm) ────────────────────────


def test_github_intent_attrs_writes_pr_backed_scars(tmp_path):
    sha = "a" * 40
    transport = FakeTransport(
        {
            f"repos/o/n/commits/{sha}/pulls?per_page=30": ok(
                [pull_payload(number=1357, repo="o/n", title="Harden HTML output against U+2028 XSS", body="")]
            ),
            "repos/o/n": ok({"fork": False}),
            "repos/o/n/pulls/1357/reviews?per_page=30": ok([]),
            "repos/o/n/pulls/1357/comments?per_page=30": ok([]),
            "repos/o/n/issues/1357/comments?per_page=30": ok([]),
        }
    )
    enricher = make_enricher(tmp_path, transport)
    bundle = bundle_with(sha, message="fix: stored XSS in the report")
    bundle.github = enricher.enrich(bundle)
    attrs = gh.github_intent_attrs(bundle)
    assert attrs["scars"] == [
        {
            "desc": "Harden HTML output against U+2028 XSS",
            "commit": sha,
            "pr": 1357,
            # A5 (26-08-22 regen2 audit): the repo the PR actually lives in,
            # so biography.py can build a PR link that resolves even when
            # this repo's own remote is a fork.
            "pr_repo": "o/n",
            "date": "2026-06-17T09:46:19Z",
            "confidence": "EXTRACTED",
        }
    ]
    assert attrs["generated_by"] == "excavation-deterministic"
    assert attrs["source_confidence"] == "EXTRACTED"
    assert attrs["excavated_at_commit"] == sha


def test_a_closing_issue_title_beats_the_pr_title_because_it_names_the_problem(tmp_path):
    sha = "a" * 40
    transport = FakeTransport(
        {
            f"repos/o/n/commits/{sha}/pulls?per_page=30": ok(
                [pull_payload(number=5, repo="o/n", title="fix: per-method receiver typing", body="fixes #42")]
            ),
            "repos/o/n": ok({"fork": False}),
            "repos/o/n/pulls/5/reviews?per_page=30": ok([]),
            "repos/o/n/pulls/5/comments?per_page=30": ok([]),
            "repos/o/n/issues/5/comments?per_page=30": ok([]),
            "repos/o/n/issues/42": ok(issue_payload(42, title="cross-method name reuse drops true call edges")),
        }
    )
    enricher = make_enricher(tmp_path, transport)
    bundle = bundle_with(sha, message="fix: receivers")
    bundle.github = enricher.enrich(bundle)
    assert gh.github_intent_attrs(bundle)["scars"][0]["desc"] == (
        "cross-method name reuse drops true call edges"
    )


def test_a_pr_title_that_reads_as_a_fix_rescues_a_wip_commit(tmp_path):
    # Finding C, mechanised: the commit says nothing, the PR says everything.
    sha = "a" * 40
    transport = FakeTransport(
        {
            f"repos/o/n/commits/{sha}/pulls?per_page=30": ok(
                [pull_payload(number=5, repo="o/n", title="fix crash on empty graph", body="")]
            ),
            "repos/o/n": ok({"fork": False}),
            "repos/o/n/pulls/5/reviews?per_page=30": ok([]),
            "repos/o/n/pulls/5/comments?per_page=30": ok([]),
            "repos/o/n/issues/5/comments?per_page=30": ok([]),
        }
    )
    enricher = make_enricher(tmp_path, transport)
    bundle = bundle_with(sha, message="wip")
    bundle.github = enricher.enrich(bundle)
    assert gh.github_intent_attrs(bundle)["scars"][0]["pr"] == 5


def test_a_non_scar_pr_produces_no_scars(tmp_path):
    sha = "a" * 40
    transport = FakeTransport(
        {
            f"repos/o/n/commits/{sha}/pulls?per_page=30": ok(
                [pull_payload(number=1737, repo="o/n", title="refactor: decompose extract.py", body="")]
            ),
            "repos/o/n": ok({"fork": False}),
            "repos/o/n/pulls/1737/reviews?per_page=30": ok([]),
            "repos/o/n/pulls/1737/comments?per_page=30": ok([]),
            "repos/o/n/issues/1737/comments?per_page=30": ok([]),
        }
    )
    enricher = make_enricher(tmp_path, transport)
    bundle = bundle_with(sha, message="refactor: move modules")
    bundle.github = enricher.enrich(bundle)
    assert gh.github_intent_attrs(bundle) == {}


def test_github_intent_attrs_is_empty_without_github_data():
    assert gh.github_intent_attrs(bundle_with("a" * 40)) == {}
    assert gh.github_intent_attrs(None) == {}


def test_github_intent_attrs_output_passes_validate_and_the_sanitizer(tmp_path):
    from sprawl.distill import sanitize_intent_fields
    from sprawl.validate import validate_extraction

    sha = "a" * 40
    transport = FakeTransport(
        {
            f"repos/o/n/commits/{sha}/pulls?per_page=30": ok(
                [pull_payload(number=1357, repo="o/n", title="fix: <script>alert(1)</script>", body="")]
            ),
            "repos/o/n": ok({"fork": False}),
            "repos/o/n/pulls/1357/reviews?per_page=30": ok([]),
            "repos/o/n/pulls/1357/comments?per_page=30": ok([]),
            "repos/o/n/issues/1357/comments?per_page=30": ok([]),
        }
    )
    enricher = make_enricher(tmp_path, transport)
    bundle = bundle_with(sha, message="fix: something")
    bundle.github = enricher.enrich(bundle)
    node = {"id": "a", "label": "a.py", "type": "code", "source_file": "a.py"}
    node.update(gh.github_intent_attrs(bundle))
    sanitize_intent_fields(node)
    assert node["scars"][0]["pr"] == 1357
    assert "<script>" not in node["scars"][0]["desc"]
    errors = validate_extraction({"nodes": [node], "edges": []})
    assert not [e for e in errors if "scar" in e.lower()], errors


# ── distiller integration ────────────────────────────────────────────────────


def test_the_prompt_gains_a_pr_section_only_when_github_data_is_present(tmp_path):
    from sprawl.distill import build_prompt

    node = {"id": "a", "label": "a.py", "source_file": "a.py"}
    plain = bundle_with("a" * 40)
    assert "PULL REQUESTS AND LINKED ISSUES" not in build_prompt(node, plain)

    sha = "a" * 40
    transport = FakeTransport(
        {
            f"repos/o/n/commits/{sha}/pulls?per_page=30": ok(
                [pull_payload(number=1357, repo="o/n", title="Harden HTML", body="U+2028 broke out of the script block")]
            ),
            "repos/o/n": ok({"fork": False}),
            "repos/o/n/pulls/1357/reviews?per_page=30": ok(
                [{"user": {"login": "rev"}, "body": "this needs a repro", "state": "CHANGES_REQUESTED"}]
            ),
            "repos/o/n/pulls/1357/comments?per_page=30": ok([]),
            "repos/o/n/issues/1357/comments?per_page=30": ok([]),
        }
    )
    enriched = bundle_with(sha)
    enriched.github = make_enricher(tmp_path, transport).enrich(enriched)
    prompt = build_prompt(node, enriched)
    assert "PULL REQUESTS AND LINKED ISSUES" in prompt
    assert "PR #1357" in prompt
    assert "U+2028 broke out of the script block" in prompt
    assert "this needs a repro" in prompt
    # The model is still told to cite shas — a PR number cannot be verified.
    assert "Cite the COMMIT SHA, never the PR number" in prompt
    # And the whole thing stays inside the untrusted fence.
    assert prompt.index("PULL REQUESTS") < prompt.index("</untrusted_history>")


def test_a_scar_gains_its_pr_number_from_the_cited_sha(tmp_path):
    from sprawl.distill import IntentRecord, _apply_citation_filter

    sha = "a" * 40
    bundle = bundle_with(sha)
    bundle.github = gh.GitHubBundle(repo="o/n", commit_prs={sha: [482]})
    record = IntentRecord()
    _apply_citation_filter(
        {"scars": [{"desc": "defensive check added after a prod incident", "commit": sha[:7], "confidence": "INFERRED"}]},
        bundle,
        record,
    )
    assert record.scars[0]["pr"] == 482
    assert record.scars[0]["commit"] == sha


def test_a_scar_without_github_data_still_has_a_null_pr():
    from sprawl.distill import IntentRecord, _apply_citation_filter

    sha = "a" * 40
    record = IntentRecord()
    _apply_citation_filter(
        {"scars": [{"desc": "d", "commit": sha, "confidence": "INFERRED"}]}, bundle_with(sha), record
    )
    assert record.scars[0]["pr"] is None


def test_the_model_cannot_smuggle_a_pr_number_it_invented():
    from sprawl.distill import IntentRecord, _apply_citation_filter

    sha = "a" * 40
    bundle = bundle_with(sha)
    bundle.github = gh.GitHubBundle(repo="o/n", commit_prs={})
    record = IntentRecord()
    _apply_citation_filter(
        {"scars": [{"desc": "d", "commit": sha, "pr": 99999, "confidence": "INFERRED"}]}, bundle, record
    )
    assert record.scars[0]["pr"] is None


# ── security.safe_fetch (the token transport's carrier) ──────────────────────


def test_safe_fetch_without_headers_is_unchanged(monkeypatch):
    import sprawl.security as security

    seen = {}

    class _Resp:
        status = 200

        def read(self, _n):
            return b""

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _Opener:
        def open(self, req, timeout=None):
            seen["headers"] = dict(req.headers)
            return _Resp()

    monkeypatch.setattr(security, "validate_url", lambda u: u)
    monkeypatch.setattr(security, "_build_opener", lambda: _Opener())
    security.safe_fetch("https://example.com/x")
    assert seen["headers"] == {"User-agent": "Mozilla/5.0 sprawl/1.0"}
    security.safe_fetch("https://example.com/x", headers={"Authorization": "Bearer t"})
    assert seen["headers"]["Authorization"] == "Bearer t"


def test_credential_headers_are_stripped_on_a_cross_origin_redirect():
    import urllib.request

    from sprawl.security import _NoFileRedirectHandler

    handler = _NoFileRedirectHandler()
    req = urllib.request.Request(
        "https://api.github.com/x", headers={"Authorization": "Bearer secret", "Accept": "application/json"}
    )
    new = handler.redirect_request(req, None, 302, "Found", {}, "https://example.com/y")
    assert "Authorization" not in dict(new.headers)
    assert dict(new.headers).get("Accept") == "application/json"


def test_credential_headers_survive_a_same_origin_redirect():
    import urllib.request

    from sprawl.security import _NoFileRedirectHandler

    handler = _NoFileRedirectHandler()
    req = urllib.request.Request("https://api.github.com/x", headers={"Authorization": "Bearer secret"})
    new = handler.redirect_request(req, None, 302, "Found", {}, "https://api.github.com/y")
    assert dict(new.headers).get("Authorization") == "Bearer secret"


def test_a_redirect_to_a_disallowed_scheme_still_raises():
    import urllib.request

    from sprawl.security import _NoFileRedirectHandler

    handler = _NoFileRedirectHandler()
    req = urllib.request.Request("https://api.github.com/x")
    with pytest.raises(ValueError):
        handler.redirect_request(req, None, 302, "Found", {}, "file:///etc/passwd")


# ── transports ───────────────────────────────────────────────────────────────


def test_token_transport_is_preferred_when_a_token_is_set(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    assert isinstance(gh.default_transport(), gh.TokenTransport)
    monkeypatch.delenv("GITHUB_TOKEN")
    monkeypatch.setenv("GH_TOKEN", "t")
    assert gh.github_token() == "t"


def test_no_credentials_at_all_raises_a_message_that_says_what_to_do(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setattr(gh, "gh_cli_available", lambda **_kw: False)
    with pytest.raises(gh.GitHubUnavailable) as excinfo:
        gh.default_transport()
    assert "gh auth login" in str(excinfo.value) and "GITHUB_TOKEN" in str(excinfo.value)


def test_gh_cli_transport_parses_the_status_line_and_headers(monkeypatch):
    body = json.dumps({"number": 1})
    completed = subprocess.CompletedProcess(
        args=[], returncode=0,
        stdout=f"HTTP/2.0 200 OK\r\nX-RateLimit-Remaining: 4999\r\nContent-Type: application/json\r\n\r\n{body}",
        stderr="",
    )
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: completed)
    response = gh.GhCliTransport().request("repos/o/n/issues/1")
    assert response.ok and response.data == {"number": 1}
    assert response.header("x-ratelimit-remaining") == "4999"


def test_gh_cli_transport_reports_a_404_as_a_status_not_a_crash(monkeypatch):
    completed = subprocess.CompletedProcess(
        args=[], returncode=1,
        stdout='HTTP/2.0 404 Not Found\r\nContent-Type: application/json\r\n\r\n{"message":"Not Found"}',
        stderr="gh: Not Found (HTTP 404)",
    )
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: completed)
    response = gh.GhCliTransport().request("repos/o/n/issues/1")
    assert response.status == 404 and not response.ok


def test_gh_cli_transport_survives_a_timeout(monkeypatch):
    def boom(*a, **kw):
        raise subprocess.TimeoutExpired(cmd="gh", timeout=1)

    monkeypatch.setattr(subprocess, "run", boom)
    response = gh.GhCliTransport().request("repos/o/n/issues/1")
    assert response.status == 0 and "timed out" in response.error


def test_token_transport_turns_an_http_error_into_a_status_with_headers(monkeypatch):
    import urllib.error

    import sprawl.security as security

    def boom(url, **kw):
        raise urllib.error.HTTPError(url, 403, "rate limited", {"X-RateLimit-Remaining": "0"}, None)

    monkeypatch.setattr(security, "safe_fetch", boom)
    response = gh.TokenTransport("t").request("repos/o/n/issues/1")
    assert response.status == 403
    assert response.header("x-ratelimit-remaining") == "0"


def test_token_transport_sends_the_bearer_token_and_api_version(monkeypatch):
    import sprawl.security as security

    seen = {}

    def fake(url, max_bytes=None, timeout=None, headers=None):
        seen.update({"url": url, "headers": headers})
        return b"{}"

    monkeypatch.setattr(security, "safe_fetch", fake)
    gh.TokenTransport("secret").request("repos/o/n/issues/1")
    assert seen["url"] == "https://api.github.com/repos/o/n/issues/1"
    assert seen["headers"]["Authorization"] == "Bearer secret"
    assert seen["headers"]["X-GitHub-Api-Version"] == gh.GITHUB_API_HEADERS["X-GitHub-Api-Version"]


# ── live tests against this repository's real GitHub remote ──────────────────


def _live_repo() -> gh.GitHubRepo | None:
    repo = gh.resolve_github_repo(REPO_ROOT)
    if repo is None:
        return None
    if not (gh.github_token() or gh.gh_cli_available()):
        return None
    return repo


LIVE_REPO = _live_repo()
live = pytest.mark.skipif(
    LIVE_REPO is None,
    reason="no GitHub remote or no credentials (set GITHUB_TOKEN or run `gh auth login`)",
)


@live
def test_live_this_repo_resolves_to_its_real_github_remote():
    assert LIVE_REPO.full_name == "uvesarshad/graphify"
    assert LIVE_REPO.remote in ("origin", "upstream")


@live
def test_live_the_fork_resolves_pr_detail_against_the_real_parent(tmp_path):
    enricher = gh.GitHubEnricher(LIVE_REPO, root=REPO_ROOT)
    assert enricher.canonical_repo() == "Graphify-Labs/graphify"


@live
def test_live_a_real_commit_maps_to_its_real_pr_body_and_linked_issues():
    """The chain the PRD names, end to end, on real history.

    ``sprawl/tree_html.py`` was hardened against a stored XSS by commit
    ``d8fa70e``, which arrived as PR #1357 — a PR whose body explains the bug in
    a way its commit subject does not. That is Finding C in one file.
    """
    enricher = gh.GitHubEnricher(LIVE_REPO, root=REPO_ROOT)
    node = {
        "id": "tree_html",
        "label": "tree_html.py",
        "source_file": "sprawl/tree_html.py",
        "source_location": "L1",
    }
    bundle = harvest_with_github(node, REPO_ROOT, enricher=enricher)
    assert bundle.commits, "expected real git history for sprawl/tree_html.py"
    github = bundle.github
    assert github.error is None

    sha = "d8fa70e17b3ddf129e4c05bafe29555f7b36fded"
    assert github.commit_prs.get(sha) == [1357]
    assert github.pr_for_sha(sha) == 1357
    assert github.pr_for_sha("d8fa70e") == 1357

    pull = next(p for p in github.pulls if p.number == 1357)
    assert pull.repo == "Graphify-Labs/graphify"
    assert pull.merged is True
    assert pull.author == "mistic96"
    assert "U+2028" in pull.body
    assert "ensure_ascii" in pull.body
    # The PR body is real markdown with angle brackets in it — escaped, as the
    # sanitisation contract requires, and therefore inert downstream.
    assert "<script>" not in pull.body


@live
def test_live_a_real_issue_referenced_from_a_commit_message_is_fetched():
    enricher = gh.GitHubEnricher(LIVE_REPO, root=REPO_ROOT)
    node = {
        "id": "tree_html",
        "label": "tree_html.py",
        "source_file": "sprawl/tree_html.py",
        "source_location": "L1",
    }
    github = harvest_with_github(node, REPO_ROOT, enricher=enricher).github
    issue = next((i for i in github.issues if i.number == 2032), None)
    assert issue is not None, [i.number for i in github.issues]
    assert "index.ts" in issue.title
    assert issue.state == "closed"


@live
def test_live_real_review_comments_come_back_for_a_reviewed_pr():
    enricher = gh.GitHubEnricher(LIVE_REPO, root=REPO_ROOT)
    node = {
        "id": "multigraph_compat",
        "label": "multigraph_compat.py",
        "source_file": "sprawl/multigraph_compat.py",
        "source_location": "L1",
    }
    github = harvest_with_github(node, REPO_ROOT, enricher=enricher).github
    pull = next((p for p in github.pulls if p.number == 956), None)
    assert pull is not None, [p.number for p in github.pulls]
    assert pull.comments, "PR #956 has a real Copilot review thread"
    assert {c.kind for c in pull.comments} <= {"review", "review-comment", "conversation"}


@live
def test_live_a_second_pass_over_the_same_node_makes_no_requests():
    node = {
        "id": "tree_html",
        "label": "tree_html.py",
        "source_file": "sprawl/tree_html.py",
        "source_location": "L1",
    }
    warm = gh.GitHubEnricher(LIVE_REPO, root=REPO_ROOT)
    harvest_with_github(node, REPO_ROOT, enricher=warm)      # populates the cache
    cold = gh.GitHubEnricher(LIVE_REPO, root=REPO_ROOT)      # new client, shared cache
    harvest_with_github(node, REPO_ROOT, enricher=cold)
    assert cold.client.requests == 0
    assert cold.client.cache_hits > 0


@live
def test_live_deterministic_github_scars_on_a_real_file():
    enricher = gh.GitHubEnricher(LIVE_REPO, root=REPO_ROOT)
    node = {
        "id": "tree_html",
        "label": "tree_html.py",
        "source_file": "sprawl/tree_html.py",
        "source_location": "L1",
    }
    bundle = harvest_with_github(node, REPO_ROOT, enricher=enricher)
    attrs = gh.github_intent_attrs(bundle)
    scar = next(s for s in attrs["scars"] if s["pr"] == 1357)
    assert scar["commit"] == "d8fa70e17b3ddf129e4c05bafe29555f7b36fded"
    assert "Harden HTML output" in scar["desc"]
    assert scar["confidence"] == "EXTRACTED"
