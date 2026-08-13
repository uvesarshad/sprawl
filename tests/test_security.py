"""Tests for sprawl/security.py - URL validation, safe fetch, path guards, label sanitisation."""
from __future__ import annotations

import json
import urllib.error
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from sprawl.security import (
    check_graph_file_size_cap,
    find_secrets,
    redact_secrets,
    sanitize_label,
    sanitize_metadata,
    safe_fetch,
    safe_fetch_text,
    validate_display_url,
    validate_graph_path,
    validate_url,
    _MAX_FETCH_BYTES,
    _MAX_GRAPH_FILE_BYTES,
    _MAX_TEXT_BYTES,
    _max_graph_file_bytes,
    _METADATA_MAX_LIST_ITEMS,
    _METADATA_MAX_VALUE_LEN,
    _sanitize_metadata_string,
    _sanitize_metadata_value,
)


# ---------------------------------------------------------------------------
# validate_url
# ---------------------------------------------------------------------------

def test_validate_url_accepts_http():
    assert validate_url("http://example.com/page") == "http://example.com/page"

def test_validate_url_accepts_https():
    assert validate_url("https://arxiv.org/abs/1706.03762") == "https://arxiv.org/abs/1706.03762"

def test_validate_url_rejects_file():
    with pytest.raises(ValueError, match="file"):
        validate_url("file:///etc/passwd")

def test_validate_url_rejects_ftp():
    with pytest.raises(ValueError, match="ftp"):
        validate_url("ftp://files.example.com/data.zip")

def test_validate_url_rejects_data():
    with pytest.raises(ValueError, match="data"):
        validate_url("data:text/html,<script>alert(1)</script>")

def test_validate_url_rejects_empty_scheme():
    with pytest.raises(ValueError):
        validate_url("//no-scheme.example.com")


# ---------------------------------------------------------------------------
# validate_display_url (F8) - a value sprawl only ever emits into a <meta>,
# never fetches itself, so unlike validate_url this makes no network call and
# does not reject a private/local host (e.g. localhost, used while testing a
# preview image before it is actually hosted).
# ---------------------------------------------------------------------------

def test_validate_display_url_accepts_https():
    url = "https://example.com/preview.png"
    assert validate_display_url(url) == url

def test_validate_display_url_accepts_a_local_host():
    """No DNS/SSRF check at all - this value is never fetched by sprawl."""
    url = "http://localhost:8080/preview.png"
    assert validate_display_url(url) == url

def test_validate_display_url_rejects_javascript_scheme():
    with pytest.raises(ValueError, match="javascript"):
        validate_display_url("javascript:alert(1)")

def test_validate_display_url_rejects_data_scheme():
    with pytest.raises(ValueError, match="data"):
        validate_display_url("data:image/png;base64,AAAA")

def test_validate_display_url_rejects_file_scheme():
    with pytest.raises(ValueError, match="file"):
        validate_display_url("file:///etc/passwd")

def test_validate_display_url_rejects_scheme_relative():
    with pytest.raises(ValueError):
        validate_display_url("//example.com/preview.png")

def test_validate_display_url_rejects_a_bare_path():
    with pytest.raises(ValueError):
        validate_display_url("/preview.png")

def test_validate_display_url_rejects_a_schemed_url_with_no_host():
    with pytest.raises(ValueError, match="host"):
        validate_display_url("https:///preview.png")

def test_validate_display_url_rejects_embedded_whitespace():
    with pytest.raises(ValueError):
        validate_display_url("https://example.com/pre view.png")

def test_validate_display_url_strips_surrounding_whitespace():
    assert validate_display_url("  https://example.com/x.png  ") == "https://example.com/x.png"


# ---------------------------------------------------------------------------
# safe_fetch - scheme and redirect guards (mocked network)
# ---------------------------------------------------------------------------

def _make_mock_response(content: bytes, status: int = 200):
    mock = MagicMock()
    mock.__enter__ = lambda s: s
    mock.__exit__ = MagicMock(return_value=False)
    mock.status = status
    mock.code = status
    chunks = [content[i:i+65536] for i in range(0, len(content), 65536)] + [b""]
    mock.read.side_effect = chunks
    return mock


def test_safe_fetch_rejects_file_url():
    with pytest.raises(ValueError, match="file"):
        safe_fetch("file:///etc/passwd")

def test_safe_fetch_rejects_ftp_url():
    with pytest.raises(ValueError, match="ftp"):
        safe_fetch("ftp://example.com/file.zip")

def test_safe_fetch_returns_bytes(tmp_path):
    mock_resp = _make_mock_response(b"hello world")
    with patch("sprawl.security._build_opener") as mock_opener_fn:
        mock_opener = MagicMock()
        mock_opener.open.return_value = mock_resp
        mock_opener_fn.return_value = mock_opener
        result = safe_fetch("https://example.com/")
    assert result == b"hello world"

def test_safe_fetch_raises_on_non_2xx():
    mock_resp = _make_mock_response(b"Not Found", status=404)
    with patch("sprawl.security._build_opener") as mock_opener_fn:
        mock_opener = MagicMock()
        mock_opener.open.return_value = mock_resp
        mock_opener_fn.return_value = mock_opener
        with pytest.raises(urllib.error.HTTPError):
            safe_fetch("https://example.com/missing")

def test_safe_fetch_raises_on_size_exceeded():
    # Build a response larger than max_bytes
    big_chunk = b"x" * 65_537
    mock_resp = MagicMock()
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)
    mock_resp.status = 200
    mock_resp.code = 200
    # Return the chunk twice so total > max_bytes=65536
    mock_resp.read.side_effect = [big_chunk, big_chunk, b""]

    with patch("sprawl.security._build_opener") as mock_opener_fn:
        mock_opener = MagicMock()
        mock_opener.open.return_value = mock_resp
        mock_opener_fn.return_value = mock_opener
        with pytest.raises(OSError, match="size limit"):
            safe_fetch("https://example.com/huge", max_bytes=65_536)


# ---------------------------------------------------------------------------
# safe_fetch_text
# ---------------------------------------------------------------------------

def test_safe_fetch_text_decodes_utf8():
    content = "héllo wörld".encode("utf-8")
    mock_resp = _make_mock_response(content)
    with patch("sprawl.security._build_opener") as mock_opener_fn:
        mock_opener = MagicMock()
        mock_opener.open.return_value = mock_resp
        mock_opener_fn.return_value = mock_opener
        result = safe_fetch_text("https://example.com/")
    assert result == "héllo wörld"

def test_safe_fetch_text_replaces_bad_bytes():
    bad = b"hello \xff world"
    mock_resp = _make_mock_response(bad)
    with patch("sprawl.security._build_opener") as mock_opener_fn:
        mock_opener = MagicMock()
        mock_opener.open.return_value = mock_resp
        mock_opener_fn.return_value = mock_opener
        result = safe_fetch_text("https://example.com/")
    assert "hello" in result
    assert "world" in result
    assert "\xff" not in result


# ---------------------------------------------------------------------------
# validate_graph_path
# ---------------------------------------------------------------------------

def test_validate_graph_path_allows_inside_base(tmp_path):
    base = tmp_path / "sprawl-out"
    base.mkdir()
    graph = base / "graph.json"
    graph.write_text("{}")
    result = validate_graph_path(str(graph), base=base)
    assert result == graph.resolve()

def test_validate_graph_path_blocks_traversal(tmp_path):
    base = tmp_path / "sprawl-out"
    base.mkdir()
    evil = tmp_path / "sprawl-out" / ".." / "etc_passwd"
    with pytest.raises(ValueError, match="escapes"):
        validate_graph_path(str(evil), base=base)

def test_validate_graph_path_requires_base_exists(tmp_path):
    base = tmp_path / "sprawl-out"  # not created
    with pytest.raises(ValueError, match="does not exist"):
        validate_graph_path(str(base / "graph.json"), base=base)

def test_validate_graph_path_raises_if_file_missing(tmp_path):
    base = tmp_path / "sprawl-out"
    base.mkdir()
    with pytest.raises(FileNotFoundError):
        validate_graph_path(str(base / "missing.json"), base=base)

def test_validate_graph_path_default_base_discovers_output_dir(tmp_path):
    """With base omitted, the output dir is discovered by walking the path's
    parents for the configured output-dir name (default 'sprawl-out')."""
    base = tmp_path / "sprawl-out"
    base.mkdir()
    graph = base / "graph.json"
    graph.write_text("{}")
    assert validate_graph_path(str(graph)) == graph.resolve()

def test_validate_graph_path_default_base_honours_sprawl_out_override(tmp_path, monkeypatch):
    """The base=None discovery must honour SPRAWL_OUT, not the hardcoded
    'sprawl-out' literal — otherwise a renamed output dir validates against the
    wrong base or raises spuriously (#1423)."""
    monkeypatch.setattr("sprawl.security.SPRAWL_OUT_NAME", "custom-out")
    monkeypatch.setattr("sprawl.security.SPRAWL_OUT", "custom-out")
    out = tmp_path / "custom-out"
    out.mkdir()
    graph = out / "graph.json"
    graph.write_text("{}")
    # No base passed → must discover custom-out by name rather than sprawl-out.
    assert validate_graph_path(str(graph)) == graph.resolve()


# ---------------------------------------------------------------------------
# sanitize_label
# ---------------------------------------------------------------------------

def test_sanitize_label_passthrough_html_chars():
    # sanitize_label does NOT HTML-escape — callers that inject into HTML must
    # wrap with html.escape() themselves (e.g. the title in to_html())
    assert sanitize_label("<script>") == "<script>"
    assert sanitize_label("foo & bar") == "foo & bar"

def test_sanitize_label_strips_control_chars():
    result = sanitize_label("hello\x00\x1fworld")
    assert "\x00" not in result
    assert "\x1f" not in result
    assert "helloworld" in result

def test_sanitize_label_caps_at_256():
    long_label = "a" * 300
    assert len(sanitize_label(long_label)) <= 256

def test_sanitize_label_safe_passthrough():
    assert sanitize_label("MyClass") == "MyClass"
    assert sanitize_label("extract_python") == "extract_python"

def test_sanitize_label_none_returns_empty():
    # #1775: a node with source_file=None / label=None (synthetic/aggregate
    # nodes, or JSON `null`) must not raise — .get() returns None, not the
    # default, when the key is present-but-null.
    assert sanitize_label(None) == ""


# ---------------------------------------------------------------------------
# check_graph_file_size_cap (#F4 — graph-load memory bomb protection)
# ---------------------------------------------------------------------------

def test_graph_size_cap_default_is_512_mib():
    assert _MAX_GRAPH_FILE_BYTES == 512 * 1024 * 1024


# ---------------------------------------------------------------------------
# _max_graph_file_bytes — SPRAWL_MAX_GRAPH_BYTES env-var parsing
# ---------------------------------------------------------------------------

def test_max_graph_bytes_default_when_unset(monkeypatch):
    monkeypatch.delenv("SPRAWL_MAX_GRAPH_BYTES", raising=False)
    assert _max_graph_file_bytes() == _MAX_GRAPH_FILE_BYTES


def test_max_graph_bytes_default_when_blank(monkeypatch):
    monkeypatch.setenv("SPRAWL_MAX_GRAPH_BYTES", "   ")
    assert _max_graph_file_bytes() == _MAX_GRAPH_FILE_BYTES


def test_max_graph_bytes_plain_integer(monkeypatch):
    monkeypatch.setenv("SPRAWL_MAX_GRAPH_BYTES", "671088640")
    assert _max_graph_file_bytes() == 671088640


def test_max_graph_bytes_mb_suffix_is_binary(monkeypatch):
    monkeypatch.setenv("SPRAWL_MAX_GRAPH_BYTES", "640MB")
    assert _max_graph_file_bytes() == 640 * 1024 * 1024


def test_max_graph_bytes_gb_suffix_is_binary(monkeypatch):
    monkeypatch.setenv("SPRAWL_MAX_GRAPH_BYTES", "2GB")
    assert _max_graph_file_bytes() == 2 * 1024 * 1024 * 1024


def test_max_graph_bytes_suffix_is_case_insensitive(monkeypatch):
    monkeypatch.setenv("SPRAWL_MAX_GRAPH_BYTES", "3gb")
    assert _max_graph_file_bytes() == 3 * 1024 * 1024 * 1024


def test_max_graph_bytes_tolerates_space_before_suffix(monkeypatch):
    monkeypatch.setenv("SPRAWL_MAX_GRAPH_BYTES", "5 GB")
    assert _max_graph_file_bytes() == 5 * 1024 * 1024 * 1024


@pytest.mark.parametrize("bad", ["not-a-number", "1.5GB", "0x10", "640KB"])
def test_max_graph_bytes_unparseable_falls_back(monkeypatch, bad):
    monkeypatch.setenv("SPRAWL_MAX_GRAPH_BYTES", bad)
    assert _max_graph_file_bytes() == _MAX_GRAPH_FILE_BYTES


@pytest.mark.parametrize("nonpositive", ["0", "-1", "-4GB"])
def test_max_graph_bytes_nonpositive_falls_back(monkeypatch, nonpositive):
    monkeypatch.setenv("SPRAWL_MAX_GRAPH_BYTES", nonpositive)
    assert _max_graph_file_bytes() == _MAX_GRAPH_FILE_BYTES


def test_graph_size_cap_under_limit_returns_none(tmp_path):
    p = tmp_path / "graph.json"
    p.write_text('{"nodes": [], "links": []}', encoding="utf-8")
    assert check_graph_file_size_cap(p) is None


def test_graph_size_cap_over_limit_raises(monkeypatch, tmp_path):
    monkeypatch.setattr("sprawl.security._MAX_GRAPH_FILE_BYTES", 16)
    p = tmp_path / "graph.json"
    p.write_text('{"nodes": [], "links": [], "padding": "x" * 50}', encoding="utf-8")
    with pytest.raises(ValueError, match="exceeds"):
        check_graph_file_size_cap(p)


def test_graph_size_cap_error_message_includes_size_and_cap(monkeypatch, tmp_path):
    monkeypatch.setattr("sprawl.security._MAX_GRAPH_FILE_BYTES", 8)
    p = tmp_path / "graph.json"
    p.write_text("AAAAAAAAAAAAAAAA", encoding="utf-8")  # 16 bytes
    with pytest.raises(ValueError) as excinfo:
        check_graph_file_size_cap(p)
    msg = str(excinfo.value)
    assert "16" in msg  # observed size
    assert "8" in msg   # cap
    assert "byte" in msg.lower()


def test_graph_size_cap_at_boundary_passes(monkeypatch, tmp_path):
    # Boundary: equal to cap is allowed; strictly greater is rejected.
    p = tmp_path / "graph.json"
    payload = "A" * 32
    p.write_text(payload, encoding="utf-8")
    monkeypatch.setattr("sprawl.security._MAX_GRAPH_FILE_BYTES", 32)
    assert check_graph_file_size_cap(p) is None
    monkeypatch.setattr("sprawl.security._MAX_GRAPH_FILE_BYTES", 31)
    with pytest.raises(ValueError):
        check_graph_file_size_cap(p)


def test_graph_size_cap_missing_file_silently_returns(tmp_path):
    # When stat() fails (FileNotFoundError → OSError), the helper returns None
    # so the caller's own existence check can surface a clearer error.
    missing = tmp_path / "does_not_exist.json"
    assert check_graph_file_size_cap(missing) is None


def test_graph_size_cap_unreadable_directory_silently_returns(monkeypatch, tmp_path):
    # Force stat() to raise PermissionError → still OSError → silent return.
    p = tmp_path / "graph.json"
    p.write_text("{}", encoding="utf-8")

    def _boom(self):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "stat", _boom)
    assert check_graph_file_size_cap(p) is None


# ---------------------------------------------------------------------------
# sanitize_metadata (recursive, bounded, HTML-safe)
# ---------------------------------------------------------------------------

def test_sanitize_metadata_string_strips_control_chars():
    result = _sanitize_metadata_string("hello\x00\x1fworld")
    assert "\x00" not in result
    assert "\x1f" not in result
    assert "helloworld" in result


def test_sanitize_metadata_string_escapes_html():
    result = _sanitize_metadata_string("<script>alert('x')</script>")
    assert "&lt;" in result
    assert "&gt;" in result
    assert "<script>" not in result


def test_sanitize_metadata_string_escapes_quotes():
    result = _sanitize_metadata_string('a"b\'c')
    # quote=True escapes both " and '
    assert "&quot;" in result
    assert "&#x27;" in result or "&apos;" in result


def test_sanitize_metadata_string_caps_length():
    long = "a" * (_METADATA_MAX_VALUE_LEN + 100)
    result = _sanitize_metadata_string(long)
    assert len(result) <= _METADATA_MAX_VALUE_LEN


def test_sanitize_metadata_string_coerces_non_string():
    # Non-str/dict/list/scalar inputs route through string sanitisation.
    class _Custom:
        def __str__(self) -> str:
            return "custom-repr"
    assert _sanitize_metadata_string(_Custom()) == "custom-repr"


def test_sanitize_metadata_value_preserves_simple_types():
    assert _sanitize_metadata_value(42) == 42
    assert _sanitize_metadata_value(3.14) == 3.14
    assert _sanitize_metadata_value(True) is True
    assert _sanitize_metadata_value(False) is False
    assert _sanitize_metadata_value(None) is None


def test_sanitize_metadata_value_recurses_into_dict():
    out = _sanitize_metadata_value({"k": "<script>x</script>"})
    assert isinstance(out, dict)
    assert "&lt;" in out["k"]


def test_sanitize_metadata_value_recurses_into_list():
    out = _sanitize_metadata_value(["<a>", "<b>", "<c>"])
    assert isinstance(out, list)
    assert all("&lt;" in s for s in out)


def test_sanitize_metadata_value_caps_list_length():
    huge = list(range(_METADATA_MAX_LIST_ITEMS * 3))
    out = _sanitize_metadata_value(huge)
    assert isinstance(out, list)
    assert len(out) == _METADATA_MAX_LIST_ITEMS


def test_sanitize_metadata_value_converts_tuple_to_list():
    out = _sanitize_metadata_value(("a", "b"))
    assert isinstance(out, list)
    assert out == ["a", "b"]


def test_sanitize_metadata_none_returns_empty_dict():
    assert sanitize_metadata(None) == {}


def test_sanitize_metadata_drops_empty_key():
    # Empty key (after control-char strip) is dropped.
    out = sanitize_metadata({"\x00": "v", "k": "v2"})
    assert "\x00" not in out
    assert out.get("k") == "v2"
    assert len(out) == 1


def test_sanitize_metadata_sanitizes_keys():
    out = sanitize_metadata({"<bad>": "v"})
    assert "<bad>" not in out
    assert any("&lt;" in k for k in out.keys())


def test_sanitize_metadata_recursive_nested():
    raw: dict[str, Any] = {
        "outer": {
            "inner": "<script>x</script>",
            "list": ["a", "<b>", 99, None, True],
        },
        "scalar": 42,
    }
    out = sanitize_metadata(raw)
    assert isinstance(out["outer"], dict)
    inner = out["outer"]
    assert isinstance(inner, dict)
    assert "&lt;" in inner["inner"]
    items = inner["list"]
    assert isinstance(items, list)
    assert items[0] == "a"
    assert "&lt;" in items[1]
    assert items[2] == 99
    assert items[3] is None
    assert items[4] is True
    assert out["scalar"] == 42


def test_sanitize_metadata_bool_not_coerced_to_int():
    # bool is an int subclass — order of isinstance checks must preserve bool.
    out = sanitize_metadata({"flag_t": True, "flag_f": False, "num": 1})
    assert out["flag_t"] is True
    assert out["flag_f"] is False
    assert out["num"] == 1


# ---------------------------------------------------------------------------
# Secret redaction (PRD M6 T6.2) — deterministic, no LLM
# ---------------------------------------------------------------------------
#
# Every credential below is a fake with a real *shape*. The redactor keys on
# shape, so that is what has to be exercised; validity is irrelevant to it.

_SECRET_CASES = [
    ("github-token", "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"),
    ("github-token", "github_pat_" + "11ABCDEFG0abcdefghijklmnop_qrstuvwxyz012345"),
    ("api-key", "sk-ant-api03-" + "ZzYyXxWwVvUuTtSsRrQqPpOo1234567890"),
    ("api-key", "sk-proj-" + "abcdefghijklmnopqrstuvwxyz0123456789"),
    ("aws-access-key-id", "AKIAIOSFODNN7EXAMPLE"),
    ("google-api-key", "AIzaSyD-1234567890abcdefghijklmnopqrstu"),
    ("slack-token", "xoxb-123456789012-abcdefghijklmnop"),
    ("stripe-key", "sk_live_abcdefghij1234567890"),
    ("npm-token", "npm_" + "abcdefghijklmnopqrstuvwxyz0123456789"),
    ("sendgrid-key", "SG.abcdefghijklmnopqr.stuvwxyz0123456789"),
    ("jwt", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVP92K27uhbUJU1p"),
]


@pytest.mark.parametrize("kind,secret", _SECRET_CASES)
def test_redact_removes_shaped_credentials(kind, secret):
    text = f"the deploy failed with {secret} in the log"
    assert find_secrets(text) == [kind]
    out = redact_secrets(text)
    assert secret not in out
    assert f"[REDACTED:{kind}]" in out
    # Surrounding prose is untouched — a redaction that eats the sentence makes
    # the note it was protecting worthless.
    assert out.startswith("the deploy failed with")
    assert out.endswith("in the log")


def test_redact_pem_private_key_block_including_an_unterminated_one():
    body = "MIIEowIBAAKCAQEAxGgQ0f1n2m3k4j5h6g7f8d9s0a1z2x3c4v5b6n7m8"
    whole = f"-----BEGIN RSA PRIVATE KEY-----\n{body}\n-----END RSA PRIVATE KEY-----"
    assert body not in redact_secrets(f"key:\n{whole}\nend")
    # Truncated mid-key (a size-capped note): the surviving half must still go.
    assert body not in redact_secrets(f"-----BEGIN OPENSSH PRIVATE KEY-----\n{body}\n")


def test_redact_keeps_the_frame_and_drops_the_value():
    assert redact_secrets("Authorization: Bearer abcdef1234567890ABCDEF") == (
        "Authorization: Bearer [REDACTED:bearer-token]"
    )
    assert redact_secrets("db=postgres://admin:hunter2pass@db.internal/app") == (
        "db=postgres://admin:[REDACTED:url-credentials]@db.internal/app"
    )
    assert redact_secrets('api_key = "9f8e7d6c5b4a39281706"') == (
        'api_key = "[REDACTED:secret]"'
    )
    assert redact_secrets("password: correcthorse123") == "password: [REDACTED:secret]"


@pytest.mark.parametrize("text", [
    "token = compute_next_token",
    "the auth token flow lives in auth.py",
    "the tokenizer emits one token per identifier and the token budget is 2000",
    "secret sauce",
    "password reset emails are sent by the mailer",
])
def test_redact_leaves_ordinary_prose_and_code_alone(text):
    """Over-redaction is the safe direction but not a free one: a codebase full
    of the words token/secret/password must survive being captured."""
    assert find_secrets(text) == []
    assert redact_secrets(text) == text


def test_redact_is_idempotent_and_total_on_repeats():
    secret = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    text = f"{secret} then again {secret}"
    once = redact_secrets(text)
    assert secret not in once
    assert once.count("[REDACTED:github-token]") == 2
    assert redact_secrets(once) == once


def test_redact_handles_none_and_empty():
    assert redact_secrets(None) == ""
    assert redact_secrets("") == ""
    assert find_secrets(None) == []


def test_redact_finds_every_kind_in_one_blob():
    blob = "\n".join(secret for _kind, secret in _SECRET_CASES)
    kinds = find_secrets(blob)
    assert set(kinds) == {kind for kind, _ in _SECRET_CASES}
    out = redact_secrets(blob)
    for _kind, secret in _SECRET_CASES:
        assert secret not in out


# --- regressions from the M6 independent verification (defect D1) -----------
#
# Six credential shapes reached sprawl-out/memory/ unredacted in the first
# implementation. Each is pinned here by the exact shape that leaked.

@pytest.mark.parametrize("text,leaked", [
    # Quoted keys: a pasted JSON response is the likeliest way a credential
    # enters a session note, and the keyword rule keyed on `word:` only.
    ('{"client_secret": "abc123DEF456ghi789JKL"}', "abc123DEF456ghi789JKL"),
    ('{"password": "hunter2hunter2hunter2"}', "hunter2hunter2hunter2"),
    # No word boundary exists between AWS_ and SECRET, so a \b-anchored keyword
    # could never match — the ID was scrubbed and the secret half survived.
    ("AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
     "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"),
    ("DJANGO_SECRET_KEY=django-insecure-9f8e7d6c5b4a3928", "9f8e7d6c5b4a3928"),
    # Shapes with no rule at all.
    ("runner registered with glpat-AbCdEfGhIjKlMnOpQrSt", "glpat-AbCdEfGhIjKlMnOpQrSt"),
    ("pypi-AgEIcHlwaS5vcmcCJDAwMDAwMDAwLTAwMDAtMDAwMC0wMDAw", "AgEIcHlwaS5vcmc"),
    ("AccountKey=Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MDEyMzQ1Njc4OTA=;EndpointSuffix=core",
     "Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MDEyMzQ1Njc4OTA="),
    # Alternative assignment spellings and the subscripted form.
    ('password => "S3cretP@ssw0rd!!"', "S3cretP@ssw0rd!!"),
    ("api key : hunter2hunter2hunter2", "hunter2hunter2hunter2"),
    ("creds: abc123def456ghi789", "abc123def456ghi789"),
    ("config['api_key'] = 'AAAA1111BBBB2222'", "AAAA1111BBBB2222"),
    ("X-Api-Key: abcd1234efgh5678ijkl", "abcd1234efgh5678ijkl"),
    # A Sentry DSN has no password half, so the url-credentials rule was blind.
    ("https://a1b2c3d4e5f6a7b8c9d0e1f2@o12345.ingest.sentry.io/2",
     "a1b2c3d4e5f6a7b8c9d0e1f2"),
])
def test_redact_closes_the_shapes_that_leaked(text, leaked):
    out = redact_secrets(text)
    assert leaked not in out
    assert "[REDACTED:" in out


@pytest.mark.parametrize("text", [
    # The precision half of the same fix. The key is matched as
    # <anything><secret word> anchored at the END, so a name that merely
    # contains the word is not an assignment of a credential.
    "tokenizer = build_tokenizer(vocab)",
    "access_token_expiry_seconds = 3600",
    "author = jsmith2024xyz",
    "SELECT user_id, password_reset_token FROM users",
    "secret = load_from(Path('config/secrets.yaml'))",
    "Constraint: the credentials must never be written to sprawl-out/memory/",
    "Decided: keep the secret sauce in one module",
    "Asked: how does the token budget work",
    "commit 65583adf1a2b3c4d5e6f70819293a4b5c6d7e8f9",
])
def test_widened_rules_did_not_start_eating_ordinary_text(text):
    assert redact_secrets(text) == text
