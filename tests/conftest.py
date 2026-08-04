from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest


def _resolve_github_token() -> str | None:
    """The ``gh`` CLI's stored token, read once at collection time.

    ``_sandbox_home`` below points ``HOME`` at a throwaway directory for every
    test, which is generally correct isolation — but ``gh``'s credentials
    (and the rest of its config) live under the *real* ``HOME``, in its OS
    keyring / config file. A test that shells out to ``gh api`` (via
    :class:`graphify.github_enrich.GhCliTransport`) after the sandbox is in
    place can't see them, so it silently falls back to GitHub's unauthenticated
    60-req/hr rate limit and fails — not because the code under test is wrong,
    but because the sandbox took its credentials away (T2.10 finding).

    Reading the token here, before any test (and therefore before any
    sandboxing) runs, and handing it to every test as ``GITHUB_TOKEN`` sidesteps
    the whole problem: ``graphify.github_enrich.default_transport()`` prefers
    an env-var token over shelling out to ``gh`` at all, so live tests
    authenticate the same way CI does, regardless of ``HOME``. Best-effort and
    silent — no ``gh``, not logged in, or a caller-supplied ``GITHUB_TOKEN``/
    ``GH_TOKEN`` already in the environment all just mean "nothing to add
    here"; the existing ``@live`` skip machinery (which also runs this same
    check, unsandboxed, at collection time) handles the rest gracefully.
    """
    if os.environ.get("GITHUB_TOKEN", "").strip() or os.environ.get("GH_TOKEN", "").strip():
        return None  # caller already set one (e.g. CI) — don't override it
    if shutil.which("gh") is None:
        return None
    try:
        proc = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    token = proc.stdout.strip()
    return token or None


#: Resolved once, with the real (unsandboxed) HOME still in effect — see
#: `_resolve_github_token`'s docstring.
_GITHUB_TOKEN = _resolve_github_token()


@pytest.fixture(autouse=True)
def _sandbox_home(tmp_path_factory, monkeypatch):
    """Every test gets a throwaway HOME so installers/uninstallers can never
    touch the developer's real ~/.claude, ~/.gemini, ~/.codebuddy, ~/.copilot,
    ~/.config, ~/.agents (issue #2168).

    Allocated via tmp_path_factory (not inside tmp_path) so tests that assert
    the exact contents of their own tmp_path are unaffected."""
    home = tmp_path_factory.mktemp("sandbox-home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))              # Windows ntpath.expanduser
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)     # escape hatch that bypasses Path.home
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    if _GITHUB_TOKEN:
        # Re-applied per test since monkeypatch unwinds env changes at
        # teardown; the token itself was only ever fetched once, above.
        monkeypatch.setenv("GITHUB_TOKEN", _GITHUB_TOKEN)
    return home

_ANALYZE_WARNING_FILTERS = (
    "ignore:Tensorflow not installed; ParametricUMAP will be unavailable:ImportWarning:umap",
    "ignore:Please import `random` from the `scipy\\.sparse` namespace.*:"
    "DeprecationWarning:hyppo\\.independence\\.hhg",
    "ignore:The keyword argument 'nopython=False' was supplied.*:Warning:numba\\.core\\.decorators",
)


def pytest_collection_modifyitems(items: list[Any]) -> None:
    for item in items:
        if item.path.name != "test_analyze.py":
            continue
        for warning_filter in _ANALYZE_WARNING_FILTERS:
            item.add_marker(pytest.mark.filterwarnings(warning_filter))
