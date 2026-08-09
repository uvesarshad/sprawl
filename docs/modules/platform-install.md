# Platform Install (Skill Distribution)

> Scope: How sprawl <platform> install writes agent-facing skill files into a consuming project, and how those files themselves are generated. Rendering context: N/A Project tier: 3 Last updated: 2026-08-10

## Overview

sprawl is distributed to AI coding agents as an installable "skill" — a markdown file (plus, for some platforms, a hook) that teaches the agent to run sprawl commands and read sprawl-out/. sprawl install [--platform P] and the per-platform shortcuts (sprawl claude install, sprawl codex install, sprawl opencode install, etc.) copy the right pre-generated file(s) into that platform's config location. sprawl uninstall reverses it; sprawl uninstall --purge additionally deletes sprawl-out/.

## Supported platforms

claude, windows, codebuddy, codex, opencode, aider, amp, agents, claw, droid, trae, trae-cn, gemini, cursor, antigravity, hermes, kiro, pi, devin, copilot, vscode — each has its own install/uninstall subcommand pair (sprawl <platform> install) in addition to the generic sprawl install --platform <name>. Destinations vary by platform convention: some write into the project (.cursor/rules/sprawl.mdc, AGENTS.md sections for Codex/OpenCode/Aider/Claw/Droid/Trae), some into the user's home config (~/.claude/skills/sprawl/, ~/.copilot/skills, ~/.hermes/skills/sprawl/, ~/.pi/agent/skills/sprawl/, ~/.config/devin/skills/sprawl/), and some add a hook alongside the skill file (Claude Code's PreToolUse hook, Gemini's BeforeTool hook, OpenCode's tool.execute.before plugin).

## Key files

- sprawl/install.py — install(platform, *, project, project_dir) is the shared dispatcher; _copy_skill_file(...)/_remove_skill_file(...) do the actual file copy/removal; _platform_skill_destination(...) resolves the per-platform target path; _replace_or_append_section(...)/_remove_marker_section(...) handle the AGENTS.md-style "insert/remove a marked sprawl section without disturbing the rest of the file" pattern used by Codex/OpenCode/Aider/Claw/Droid/Trae; _claude_pretooluse_hooks(...) builds Claude Code's hook config; gemini_install/vscode_install/_kiro_install and similar per-platform functions handle platforms with install steps beyond a plain file copy (hooks, settings.json merges via _write_settings_with_backup/_read_settings_for_merge).
- sprawl/skills/<platform>/ — the committed, generated skill file(s) each install command copies from. 112 markdown files across 14 platform folders.
- sprawl/always_on/<platform>-*.md — the shorter always-loaded fragments (_always_on(basename) in install.py) injected into a project's own CLAUDE.md/AGENTS.md/GEMINI.md/etc. rather than installed as a standalone skill file.
- tools/skillgen/ — the generator, run at development time (never at install time — nothing here ships in the wheel). tools/skillgen/fragments/ is the single source of truth a human edits; tools/skillgen/gen.py renders it into the sprawl/skills/ and sprawl/always_on/ artifacts and self-checks for drift; tools/skillgen/platforms.toml declares the per-platform output shape; tools/skillgen/expected/ holds golden output for CI.

## State

None at runtime beyond the files written into the target project/home directory. sprawl/install.py's settings-merge paths (_write_settings_with_backup) back up the file they modify before writing, matching sprawl/export.py's backup_if_protected convention elsewhere.

## Known edge cases / constraints

AGENT AVOID: never hand-edit a file under sprawl/skills/ or sprawl/always_on/ directly — edit the corresponding fragment under tools/skillgen/fragments/ and regenerate (python -m tools.skillgen), or the change will be silently overwritten on the next regen and CI's skillgen-check job (.github/workflows/ci.yml) will fail the PR (--check byte-diffs the render against what's committed).

AGENT NOTE: tools/skillgen --audit-coverage/--schema-singleton/--monolith-roundtrip/--always-on-roundtrip are drift guards beyond the basic --check — they assert per-host content coverage, a single canonical file_type enum, and that the generated monolith/always-on files round-trip against the v8 baseline. All four run in CI on every push/PR.

AGENT NOTE: _refuse_to_modify(settings_path) is a deliberate guard in some per-platform install paths — certain settings files are refused rather than silently merged if their shape doesn't match what sprawl expects, to avoid corrupting a config file sprawl doesn't fully understand.

## Update Triggers

Update this file when a platform is added/removed from the install matrix, when a platform's destination path or install mechanism (hook vs. plain copy vs. settings merge) changes, or when tools/skillgen's generation/validation steps change.

## Related Docs

- docs/architecture/folder-structure.md — where sprawl/skills/, sprawl/always_on/ and tools/skillgen/ sit in the repo layout
- docs/infra/testing.md — how tools/skillgen's drift guards run in CI
