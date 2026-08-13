# Security helpers - URL validation, safe fetch, path guards, label sanitisation
from __future__ import annotations

import html
import http.client
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import ipaddress
import socket

from sprawl.paths import SPRAWL_OUT, SPRAWL_OUT_NAME

_ALLOWED_SCHEMES = {"http", "https"}
_MAX_FETCH_BYTES = 52_428_800   # 50 MB hard cap for binary downloads
_MAX_TEXT_BYTES  = 10_485_760   # 10 MB hard cap for HTML / text

# Graph-load memory-bomb cap: reject .json files larger than this before
# JSON-parsing them into a dict. Without this, a multi-gigabyte (or
# specifically crafted) graph.json can exhaust process memory during
# json.loads + node_link_graph rehydration.
# Default fallback cap. Kept as a module-level constant so the value is
# discoverable and so existing callers/tests that reference it directly keep
# working; the effective cap is resolved at call time by
# ``_max_graph_file_bytes`` (which lets ``SPRAWL_MAX_GRAPH_BYTES`` override it).
_MAX_GRAPH_FILE_BYTES = 512 * 1024 * 1024   # 512 MiB


def _max_graph_file_bytes() -> int:
    """Return the graph.json size cap in bytes.

    Honors the ``SPRAWL_MAX_GRAPH_BYTES`` environment variable so users with
    large codebases can raise the limit without editing source. The value may
    be plain bytes (``671088640``) or carry an ``MB`` / ``GB`` suffix
    (``640MB``, ``2GB`` — case-insensitive, binary multipliers: ``MB`` is
    1024*1024 and ``GB`` is 1024*1024*1024, i.e. MiB / GiB).
    Falls back to ``_MAX_GRAPH_FILE_BYTES`` (512 MiB) when the env var is unset,
    blank, or unparseable.

    Read fresh on every call so the env var can be set before import and still
    take effect.
    """
    raw = os.environ.get("SPRAWL_MAX_GRAPH_BYTES", "").strip()
    if not raw:
        return _MAX_GRAPH_FILE_BYTES
    text = raw.upper()
    multiplier = 1
    if text.endswith("GB"):
        multiplier = 1024 * 1024 * 1024
        text = text[:-2].strip()
    elif text.endswith("MB"):
        multiplier = 1024 * 1024
        text = text[:-2].strip()
    try:
        value = int(text)
    except ValueError:
        return _MAX_GRAPH_FILE_BYTES
    if value <= 0:
        return _MAX_GRAPH_FILE_BYTES
    return value * multiplier

# AWS metadata, link-local, and common cloud metadata endpoints
_BLOCKED_HOSTS = {"metadata.google.internal", "metadata.google.com"}

# RFC 6598 Shared Address Space (CGN) -- is_private misses this on Python <3.11
_CGN_NETWORK = ipaddress.ip_network("100.64.0.0/10")

# RFC 6052 NAT64 Well-Known Prefix -- is_reserved=True in Python but these embed
# public IPv4 addresses and are legitimate public internet traffic, not SSRF vectors.
_NAT64_WKP = ipaddress.ip_network("64:ff9b::/96")


# ---------------------------------------------------------------------------
# URL validation
# ---------------------------------------------------------------------------

def _ip_is_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if *ip* falls in a private/reserved/internal range.

    Shared by validate_url (pre-flight DNS check) and the SSRF-guarded
    connection classes (connect-time check) so both use identical logic.
    NAT64 well-known-prefix addresses are unwrapped to their embedded IPv4
    before the check, since those carry legitimate public traffic.
    """
    # For NAT64 addresses, check the embedded IPv4 instead of the wrapper
    if isinstance(ip, ipaddress.IPv6Address) and ip in _NAT64_WKP:
        ip = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
    return (
        ip.is_private
        or ip.is_reserved
        or ip.is_loopback
        or ip.is_link_local
        or ip in _CGN_NETWORK
    )


def validate_url(url: str) -> str:
    """Raise ValueError if *url* is not http or https, or targets a private/internal IP.

    Blocks file://, ftp://, data:, and any other scheme that could be used
    for SSRF or local file access. Also blocks requests to private/reserved
    IP ranges (127.x, 10.x, 169.254.x, etc.) and cloud metadata endpoints
    to prevent SSRF in cloud environments.
    """
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise ValueError(
            f"Blocked URL scheme '{parsed.scheme}' - only http and https are allowed. "
            f"Got: {url!r}"
        )

    hostname = parsed.hostname
    if hostname:
        # Block known cloud metadata hostnames
        if hostname.lower() in _BLOCKED_HOSTS:
            raise ValueError(
                f"Blocked cloud metadata endpoint '{hostname}'. "
                f"Got: {url!r}"
            )

        # Resolve hostname and block private/reserved IP ranges
        try:
            infos = socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
            for info in infos:
                addr = info[4][0]
                ip = ipaddress.ip_address(addr)
                if _ip_is_blocked(ip):
                    raise ValueError(
                        f"Blocked private/internal IP {addr} (resolved from '{hostname}'). "
                        f"Got: {url!r}"
                    )
        except socket.gaierror as exc:
            raise ValueError(
                f"DNS resolution failed for '{hostname}': {exc}. Got: {url!r}"
            ) from exc

    return url


def validate_display_url(url: str) -> str:
    """Raise ValueError if *url* is not a plausible absolute http(s) URL.

    For a value this process only ever *displays* — interpolates into an
    emitted ``<meta>``/href for a reader's browser or a social-media scraper
    to fetch later — rather than a value this process fetches itself (e.g.
    ``sprawl biography --og-image``). :func:`validate_url` is the wrong tool
    for that case: its DNS-resolution/private-IP check exists to stop *this
    process* being tricked into connecting somewhere it shouldn't (SSRF), but
    sprawl never connects to a display-only URL at all, so that check would
    add a live network dependency for no protective effect and would
    incorrectly reject a legitimate `http://localhost:8080/...` used while
    testing a preview image locally before it is actually hosted.

    What still matters, and is checked here, is the same scheme discipline
    every other data sink in this codebase applies before a string reaches an
    href or content attribute: only ``http``/``https`` (blocks ``javascript:``,
    ``data:``, ``file:`` and any other scheme misuse), an absolute URL with a
    real host (not a bare path, not a scheme-relative ``//host`` trick), and
    no embedded whitespace or control characters.
    """
    text = str(url or "").strip()
    if any(ord(ch) < 0x20 or ch.isspace() for ch in text):
        raise ValueError(f"URL contains whitespace/control characters. Got: {url!r}")
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise ValueError(
            f"Blocked URL scheme '{parsed.scheme}' - only http and https are allowed. "
            f"Got: {url!r}"
        )
    if not parsed.hostname:
        raise ValueError(f"Not an absolute URL (missing host). Got: {url!r}")
    return text


# ---------------------------------------------------------------------------
# SSRF-guarded connections
#
# Instead of monkey-patching the process-global socket.getaddrinfo (a
# non-thread-safe TOCTOU hazard when multiple fetches run concurrently),
# we subclass the HTTP(S) connection so each connection resolves DNS exactly
# once, validates the resulting IP, and then connects to that exact IP. There
# is no second resolution, so a DNS-rebind attack cannot swap in a private
# address (e.g. 169.254.169.254) between validation and connection.
# ---------------------------------------------------------------------------


def _resolve_and_validate(host: str, port: int) -> tuple[int, str]:
    """Resolve *host* once and return (family, validated_ip) for the first
    address that is not in a blocked range.

    Raises OSError if every resolved address is private/reserved/internal,
    matching the failure mode urllib/http.client expect from connect().
    """
    infos = socket.getaddrinfo(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
    for family, _type, _proto, _canon, sockaddr in infos:
        addr = sockaddr[0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if _ip_is_blocked(ip):
            raise OSError(
                f"SSRF blocked: IP {addr} resolved from '{host}' is private/reserved"
            )
        return family, addr
    raise OSError(f"SSRF blocked: no usable address resolved from '{host}'")


class _SSRFGuardedHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection that resolves + validates DNS once, then connects to the
    exact validated IP (no second resolution = no DNS-rebind TOCTOU)."""

    def connect(self) -> None:
        family, ip = _resolve_and_validate(self.host, self.port)
        self.sock = socket.create_connection(
            (ip, self.port),
            self.timeout,
            self.source_address,
        )
        if self._tunnel_host:
            self._tunnel()


class _SSRFGuardedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection variant of _SSRFGuardedHTTPConnection.

    Connects to the validated IP but performs the TLS handshake with
    server_hostname set to the original hostname so SNI / certificate
    validation work correctly (validating against the IP would break TLS).
    """

    def connect(self) -> None:
        family, ip = _resolve_and_validate(self.host, self.port)
        sock = socket.create_connection(
            (ip, self.port),
            self.timeout,
            self.source_address,
        )
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
            sock = self.sock
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _SSRFGuardedHTTPHandler(urllib.request.HTTPHandler):
    """urllib handler that routes http:// through _SSRFGuardedHTTPConnection."""

    def http_open(self, req):
        return self.do_open(_SSRFGuardedHTTPConnection, req)


class _SSRFGuardedHTTPSHandler(urllib.request.HTTPSHandler):
    """urllib handler that routes https:// through _SSRFGuardedHTTPSConnection."""

    def https_open(self, req):
        return self.do_open(_SSRFGuardedHTTPSConnection, req)


# Headers that must never survive a cross-origin redirect. urllib copies a
# Request's headers onto the redirected request verbatim, so without this an
# API host that redirects to a third party would hand that third party the
# caller's credentials.
_SENSITIVE_HEADERS = {"authorization", "proxy-authorization", "cookie"}


class _NoFileRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler that re-validates every redirect target.

    Prevents open-redirect SSRF attacks where an http:// URL redirects
    to file:// or an internal address. Also strips credential headers when the
    redirect crosses to a different origin, so an ``Authorization`` header set
    by the caller (see :func:`safe_fetch`'s ``headers``) cannot leak.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl)          # raises ValueError if scheme is wrong
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        old = urllib.parse.urlparse(req.full_url)
        new = urllib.parse.urlparse(newurl)
        if (old.scheme.lower(), old.hostname, old.port) != (new.scheme.lower(), new.hostname, new.port):
            for name in list(new_req.headers):
                if name.lower() in _SENSITIVE_HEADERS:
                    new_req.headers.pop(name, None)
            for name in list(getattr(new_req, "unredirected_hdrs", {})):
                if name.lower() in _SENSITIVE_HEADERS:
                    new_req.unredirected_hdrs.pop(name, None)
        return new_req


def _build_opener() -> urllib.request.OpenerDirector:
    # build_opener replaces the default HTTP(S)Handlers with our SSRF-guarded
    # subclasses, so every connection resolves+validates DNS once and connects
    # to that exact IP. Thread-safe: no process-global state is mutated.
    return urllib.request.build_opener(
        _SSRFGuardedHTTPHandler,
        _SSRFGuardedHTTPSHandler,
        _NoFileRedirectHandler,
    )


# ---------------------------------------------------------------------------
# Safe fetch
# ---------------------------------------------------------------------------

def safe_fetch(
    url: str,
    max_bytes: int = _MAX_FETCH_BYTES,
    timeout: int = 30,
    headers: Mapping[str, str] | None = None,
) -> bytes:
    """Fetch *url* and return raw bytes.

    Protections applied:
    - URL scheme validated (http / https only)
    - Redirects re-validated via _NoFileRedirectHandler
    - Response body capped at *max_bytes* (streaming read)
    - Non-2xx status raises urllib.error.HTTPError
    - Network errors propagate as urllib.error.URLError / OSError

    ``headers`` (optional, default None → byte-identical behaviour to before)
    adds request headers on top of the default User-Agent, so callers that must
    authenticate — the GitHub REST enrichment in ``github_enrich.py`` — can do
    so *through* this function rather than around it, keeping the SSRF guard,
    the redirect re-validation and the size cap on the authenticated path too.
    Credential headers are stripped on a cross-origin redirect by
    :class:`_NoFileRedirectHandler`.

    Raises:
        ValueError        - disallowed scheme or redirect target
        urllib.error.HTTPError  - non-2xx HTTP status
        urllib.error.URLError   - DNS / connection failure
        OSError               - size cap exceeded
    """
    validate_url(url)
    opener = _build_opener()
    request_headers = {"User-Agent": "Mozilla/5.0 sprawl/1.0"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    req = urllib.request.Request(url, headers=request_headers)

    with opener.open(req, timeout=timeout) as resp:
        # urllib raises HTTPError for non-2xx when using urlopen directly;
        # with a custom opener we check manually to be safe.
        status = getattr(resp, "status", None) or getattr(resp, "code", None)
        if status is not None and not (200 <= status < 300):
            raise urllib.error.HTTPError(url, status, f"HTTP {status}", {}, None)

        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = resp.read(65_536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise OSError(
                    f"Response from {url!r} exceeds size limit "
                    f"({max_bytes // 1_048_576} MB). Aborting download."
                )
            chunks.append(chunk)

    return b"".join(chunks)


def safe_fetch_text(url: str, max_bytes: int = _MAX_TEXT_BYTES, timeout: int = 15) -> str:
    """Fetch *url* and return decoded text (UTF-8, replacing bad bytes).

    Wraps safe_fetch with tighter defaults for HTML / text content.
    """
    raw = safe_fetch(url, max_bytes=max_bytes, timeout=timeout)
    return raw.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Path validation
# ---------------------------------------------------------------------------

def validate_graph_path(path: str | Path, base: Path | None = None) -> Path:
    """Resolve *path* and verify it stays inside *base*.

    *base* defaults to the `sprawl-out` directory relative to CWD.
    Also requires the base directory to exist, so a caller cannot
    trick sprawl into reading files before any graph has been built.

    Raises:
        ValueError  - path escapes base, or base does not exist
        FileNotFoundError - resolved path does not exist
    """
    if base is None:
        resolved_hint = Path(path).resolve()
        for candidate in [resolved_hint, *resolved_hint.parents]:
            if candidate.name == SPRAWL_OUT_NAME:
                base = candidate
                break
        if base is None:
            base = Path(SPRAWL_OUT).resolve()

    base = base.resolve()
    if not base.exists():
        raise ValueError(
            f"Graph base directory does not exist: {base}. "
            "Run /sprawl first to build the graph."
        )

    resolved = Path(path).resolve()
    try:
        resolved.relative_to(base)
    except ValueError:
        raise ValueError(
            f"Path {path!r} escapes the allowed directory {base}. "
            "Only paths inside sprawl-out/ are permitted."
        )

    if not resolved.exists():
        raise FileNotFoundError(f"Graph file not found: {resolved}")

    return resolved


def check_graph_file_size_cap(path: Path) -> None:
    """Reject *path* if its size exceeds the configured graph-file cap.

    Protects callers from memory bombs by failing fast before a multi-GiB
    graph.json is read into memory and JSON-parsed. Silently returns when
    ``path.stat()`` cannot be read — the caller's own existence/path check
    is expected to surface a clearer error in that case.

    The cap is resolved on every call via :func:`_max_graph_file_bytes`, so the
    ``SPRAWL_MAX_GRAPH_BYTES`` env var can be set before import and still
    apply.

    Raises:
        ValueError - file size exceeds the cap. The message includes the
        observed size, the cap, and how to raise the limit.
    """
    cap = _max_graph_file_bytes()
    try:
        size = path.stat().st_size
    except OSError:
        return
    if size > cap:
        raise ValueError(
            f"graph file {path} is {size:_d} bytes, exceeds {cap:_d}-byte cap\n"
            f"(set SPRAWL_MAX_GRAPH_BYTES=<bytes> or "
            f"SPRAWL_MAX_GRAPH_BYTES=<N>GB to raise the limit)"
        )


# ---------------------------------------------------------------------------
# Label sanitisation (mirrors code-review-graph's _sanitize_name pattern)
# ---------------------------------------------------------------------------

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_MAX_LABEL_LEN = 256


def sanitize_label(text: str | None) -> str:
    """Strip control characters and cap length.

    Safe for embedding in JSON data (inside <script> tags) and plain text.
    For direct HTML injection, wrap the result with html.escape().
    """
    if text is None:
        return ""
    text = _CONTROL_CHAR_RE.sub("", str(text))
    if len(text) > _MAX_LABEL_LEN:
        text = text[:_MAX_LABEL_LEN]
    return text


# ---------------------------------------------------------------------------
# Secret redaction (deterministic, no LLM) — PRD M6 "AVOID: capturing secrets"
# ---------------------------------------------------------------------------
#
# `sprawl capture` files whatever an agent session left behind — a commit
# message, a scratch note — into sprawl-out/memory/, where it is committed,
# shared and later fed back into answers. Anything that reaches disk through
# that path has to be scrubbed first, and scrubbed *deterministically*: the
# capture path is on the no-LLM side of the PRD's hard rule, so this is regexes
# and nothing else.
#
# Two layers, in this order:
#
#   1. **Shaped credentials** — provider tokens whose format is a fingerprint
#      (`ghp_…`, `sk-ant-…`, `AKIA…`, a PEM block, a JWT). These are matched on
#      their own, without needing a nearby keyword, because a token pasted into
#      prose carries no keyword at all.
#   2. **Keyword assignments** — `api_key = …`, `password: …`. Here the value
#      has no shape, so the *key* is the signal and a value test decides whether
#      it looks like a credential rather than like prose or an identifier. The
#      key survives redaction (`api_key = [REDACTED:secret]`), because knowing
#      that a key was configured is context worth keeping; its value is not.
#
# Over-redaction is the safe direction and is chosen deliberately where the two
# trade off — but not blindly: `token = compute_next_token` (a real line in a
# tokeniser) must not turn into noise, so the value test requires a credential
# shape (mixed alphanumerics, or length, or base64 padding) and not merely a
# suggestive variable name.

#: Replacement marker. Kept greppable and kind-tagged so a reader of a captured
#: note can tell *what* was removed without recovering it.
_REDACTION_FORMAT = "[REDACTED:{kind}]"

_PLACEHOLDER_VALUES = frozenset({
    "changeme", "password", "secret", "example", "redacted", "your_api_key",
    "yourapikey", "xxxxxxxx", "none", "null", "true", "false", "todo",
})


def _looks_like_secret(value: str) -> bool:
    """Whether an assignment's value has the shape of a credential.

    The keyword rules fire on the *name* (``token``, ``secret``, ``password``),
    which is common in ordinary source and prose, so the value has to carry the
    evidence. A credential is long and mixes character classes; a variable name
    or an English word does not. Known placeholder values are redacted anyway —
    they cost nothing and a "placeholder" that turns out to be real is exactly
    the failure this function exists to prevent.
    """
    if len(value) < 8:
        return False
    if value.lower().strip("<>[]{}\"'") in _PLACEHOLDER_VALUES:
        return True
    has_digit = any(c.isdigit() for c in value)
    has_alpha = any(c.isalpha() for c in value)
    return (has_digit and has_alpha) or len(value) >= 20 or any(c in "+/=" for c in value)


def _whole(kind: str):
    """Replace the entire match — the match *is* the credential."""
    def _repl(match: "re.Match[str]") -> str:
        return _REDACTION_FORMAT.format(kind=kind)
    return _repl


def _keep_group(kind: str, *groups: int):
    """Replace only the tail, keeping the named groups (a prefix/suffix frame).

    Used where the surrounding text is meaningful and must survive: the word
    ``Bearer``, the ``user:`` half of a URL credential, the quoting around an
    assignment's value.
    """
    def _repl(match: "re.Match[str]") -> str:
        head = "".join(match.group(g) or "" for g in groups if g > 0)
        tail = "".join(match.group(-g) or "" for g in groups if g < 0)
        return f"{head}{_REDACTION_FORMAT.format(kind=kind)}{tail}"
    return _repl


def _assignment(kind: str):
    """Keyword-assignment rule: keep ``key = `` and the quotes, drop the value.

    Skips values that do not look like credentials, so ordinary code and prose
    that happens to use the word "token" survives intact.
    """
    def _repl(match: "re.Match[str]") -> str:
        value = match.group(3)
        if not _looks_like_secret(value):
            return match.group(0)
        quote = match.group(2) or ""
        return f"{match.group(1)}{quote}{_REDACTION_FORMAT.format(kind=kind)}{quote}"
    return _repl


#: Words that make the thing on the left of a ``:`` / ``=`` / ``=>`` a credential
#: name. The key is matched as ``<anything><one of these>`` and is **anchored at
#: the end**, which is what separates a credential from a variable that merely
#: contains the word:
#:
#:   ``AWS_SECRET_ACCESS_KEY=…``  -> prefix ``AWS_SECRET_`` + ``ACCESS_KEY``  ✓
#:   ``DJANGO_SECRET_KEY=…``      -> prefix ``DJANGO_``     + ``SECRET_KEY``  ✓
#:   ``tokenizer = build_gpt2``   -> ends in ``izer``, not ``token``          ✗
#:   ``access_token_expiry = 30`` -> ends in ``expiry``, not ``token``        ✗
#:
#: The unanchored version of this rule was the first thing written and it was
#: wrong in both directions at once: it missed ``AWS_SECRET_ACCESS_KEY`` (no
#: word boundary exists between ``AWS_`` and ``SECRET``, so a ``\b``-anchored
#: keyword can never match inside a screaming-snake-case name) while flagging
#: ``tokenizer``.
#: A single space is allowed where a separator goes, so the prose spelling
#: ("api key: …", "secret key = …") is caught alongside the identifier one.
_SECRET_KEY_WORD = (
    r"(?:api[ _-]?keys?|apikeys?|access[ _-]?keys?|secret[ _-]?keys?|"
    r"signing[ _-]?keys?|session[ _-]?keys?|account[ _-]?keys?|"
    r"private[ _-]?keys?|client[ _-]?secrets?|secrets?|tokens?|passwords?|"
    r"passwd|pwd|passphrases?|credentials?|creds|connection[ _-]?strings?|"
    r"oauth|dsn)"
)

#: Value charset. Deliberately excludes brackets and whitespace so a call
#: expression (``token = compute_next_token(stream)``) is read as the bare
#: identifier and then rejected by :func:`_looks_like_secret`, and includes the
#: punctuation real passwords use (``S3cret P@ssw0rd!!``) and base64 padding.
_SECRET_VALUE = r"[A-Za-z0-9_\-./+=~!@#$%^&*?]{8,}"


#: ``(kind, pattern, replacement)``, applied in order. Specific provider shapes
#: run before the generic keyword rule so a matched token is labelled with what
#: it actually is, which is the difference between "a secret leaked" and "an AWS
#: key leaked" when someone reads the note later.
_SECRET_RULES: list[tuple[str, "re.Pattern[str]", Any]] = [
    # A PEM block, terminated or not: a note truncated mid-key must not ship the
    # half that made it in, so the unterminated alternative swallows the rest.
    ("private-key", re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
        r"(?:[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----|[\s\S]*)"
    ), _whole("private-key")),
    ("jwt", re.compile(
        r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}"
    ), _whole("jwt")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}\b"), _whole("github-token")),
    ("github-token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), _whole("github-token")),
    ("slack-token", re.compile(r"\bxox[abprse]-[A-Za-z0-9-]{10,}"), _whole("slack-token")),
    ("stripe-key", re.compile(r"\b[srp]k_(?:live|test)_[A-Za-z0-9]{10,}\b"), _whole("stripe-key")),
    # Covers OpenAI (`sk-`, `sk-proj-`) and Anthropic (`sk-ant-…`) alike.
    ("api-key", re.compile(r"\bsk-(?:[A-Za-z0-9]+-)?[A-Za-z0-9_-]{20,}"), _whole("api-key")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"), _whole("google-api-key")),
    ("aws-access-key-id", re.compile(
        r"\b(?:AKIA|ASIA|AGPA|AIDA|AROA|AIPA|ANPA|ANVA|ABIA|ACCA)[0-9A-Z]{16}\b"
    ), _whole("aws-access-key-id")),
    ("npm-token", re.compile(r"\bnpm_[A-Za-z0-9]{30,}\b"), _whole("npm-token")),
    ("gitlab-token", re.compile(r"\bglpat-[A-Za-z0-9_-]{16,}"), _whole("gitlab-token")),
    ("pypi-token", re.compile(r"\bpypi-[A-Za-z0-9_-]{16,}"), _whole("pypi-token")),
    ("sendgrid-key", re.compile(
        r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"
    ), _whole("sendgrid-key")),
    ("bearer-token", re.compile(
        r"\b([Bb]earer\s+)[A-Za-z0-9._~+/=-]{16,}"
    ), _keep_group("bearer-token", 1)),
    ("basic-auth", re.compile(
        r"\b([Bb]asic\s+)[A-Za-z0-9+/=]{16,}"
    ), _keep_group("basic-auth", 1)),
    # `postgres://user:hunter2@host` — the host is context, the password is not.
    ("url-credentials", re.compile(
        r"([a-zA-Z][a-zA-Z0-9+.\-]*://[^\s:/@]+:)[^\s/@]{3,}(@)"
    ), _keep_group("url-credentials", 1, -2)),
    # A single opaque credential in the userinfo position and no password half —
    # a Sentry DSN (`https://<key>@o1.ingest.sentry.io/2`) is the common shape,
    # and the rule above cannot see it because there is no colon to key on.
    ("url-token", re.compile(
        r"([a-zA-Z][a-zA-Z0-9+.\-]*://)[A-Za-z0-9]{16,}(@)"
    ), _keep_group("url-token", 1, -2)),
    # The generic keyword rule, last: anything the shaped rules recognised has
    # already been replaced and labelled with what it actually was. Handles the
    # quoted-key forms too (`"client_secret": "…"` in a pasted JSON response is
    # the single most likely way a credential enters a session note) and the
    # `=>` / `:=` assignment spellings.
    ("secret", re.compile(
        # The trailing `]`/`)` covers the subscripted form, which is how a
        # credential is most often assigned in real code:
        # `config["api_key"] = "…"`, `os.environ.get("TOKEN") or "…"`.
        r"(?i)([\"'`]?[A-Za-z0-9_.\-]*" + _SECRET_KEY_WORD + r"[\"'`]?[\]\)]?"
        r"\s*(?:=>|:=|[:=]{1,2})\s*)"
        r"([\"'`]?)(" + _SECRET_VALUE + r")\2"
    ), _assignment("secret")),
]


def _redact(text: str) -> tuple[str, list[str]]:
    """Apply every rule in order; return the scrubbed text and the kinds hit."""
    kinds: list[str] = []
    for kind, pattern, repl in _SECRET_RULES:
        text, count = pattern.subn(repl, text)
        if count and kind not in kinds:
            # subn counts *matches*, and the assignment rule can match without
            # replacing, so confirm the marker actually landed before claiming a
            # redaction happened.
            if _REDACTION_FORMAT.format(kind=kind) in text:
                kinds.append(kind)
    return text, kinds


def redact_secrets(text: str | None) -> str:
    """Return *text* with anything that looks like a credential replaced.

    Deterministic and idempotent: the replacement markers match no rule, so
    redacting twice is the same as redacting once. Use this on every piece of
    free text captured from outside the graph before it reaches disk.
    """
    if not text:
        return ""
    return _redact(str(text))[0]


def find_secrets(text: str | None) -> list[str]:
    """The kinds of credential :func:`redact_secrets` would remove, in rule order.

    Reporting only — the caller still has to redact. Kept separate so a capture
    can *say* "3 secrets removed" without the reporting path re-deriving the
    rules or, worse, logging the secret it found.
    """
    if not text:
        return []
    return _redact(str(text))[1]


# ---------------------------------------------------------------------------
# Metadata sanitisation (recursive, bounded, HTML-safe)
# ---------------------------------------------------------------------------

_METADATA_MAX_VALUE_LEN = 512
_METADATA_MAX_LIST_ITEMS = 50


def _sanitize_metadata_string(value: object) -> str:
    """Return a control-character-free, HTML-escaped, bounded string."""
    text = _CONTROL_CHAR_RE.sub("", str(value))
    text = html.escape(text, quote=True)
    if len(text) > _METADATA_MAX_VALUE_LEN:
        text = text[:_METADATA_MAX_VALUE_LEN]
    return text  # html is imported at module level (line 5)


def _sanitize_metadata_value(value: object) -> object:
    """Sanitize a metadata value while preserving simple JSON-compatible types."""
    if isinstance(value, bool):
        # bool is a subclass of int — must be checked first to avoid coercion.
        return value
    if isinstance(value, str):
        return _sanitize_metadata_string(value)
    if isinstance(value, dict):
        return sanitize_metadata(value)
    if isinstance(value, (list, tuple)):
        return [_sanitize_metadata_value(item) for item in value[:_METADATA_MAX_LIST_ITEMS]]
    if isinstance(value, (int, float)) or value is None:
        return value
    return _sanitize_metadata_string(value)


def sanitize_metadata(metadata: Mapping[str, Any] | None) -> dict[str, object]:
    """Sanitize metadata keys and values before graph export.

    Metadata is less constrained than node labels: it can contain nested
    dicts, lists, source snippets, external index symbols, and docstring
    text. This helper keeps the data JSON-compatible, strips control
    characters, escapes HTML-sensitive characters in strings, caps long
    strings/lists, and drops entries whose key becomes empty after
    sanitization.
    """
    if metadata is None:
        return {}

    result: dict[str, object] = {}
    for key, value in metadata.items():
        clean_key = _sanitize_metadata_string(key)
        if not clean_key:
            continue
        result[clean_key] = _sanitize_metadata_value(value)
    return result
