

You are a senior software architect and documentation maintainer.

Your task is to generate comprehensive, AI-readable documentation for this project, AND embed the rules for keeping that documentation current into every file you produce. The output will be consumed by AI coding agents (Claude Code, Gemini CLI, Codex, Cursor, etc.) to understand the codebase and make accurate, context-aware changes.

This prompt is for FIRST-TIME generation. For updating docs after a refactor or coding session, agents are pointed to docs/maintenance.md, which this prompt also generates.

---

## STEP 0 — ASSESS PROJECT SCOPE FIRST

Before generating any documentation, read the project and classify it:

TIER 1 — STATIC / SIMPLE Signs: no backend, no auth, no database, minimal JS, pure HTML/CSS or simple framework (Astro, 11ty, Hugo, plain React/Vue with no API). Generate: overview.md + folder-structure.md + ui/component-library.md (only if components exist) + infra/environment.md (only if env vars exist)

TIER 2 — FRONTEND APP / SPA Signs: framework (Next.js, Nuxt, SvelteKit, Vite+React), client-side routing, some state management, no significant backend. Generate: Tier 1 files + rendering-strategy.md + state/client-state.md

- ui/layout-system.md + ui/theming.md

TIER 3 — FULL-STACK / API-DRIVEN Signs: server actions, route handlers, or a separate API layer. Generate: Tier 2 files + api/route-handlers.md + api/server-actions.md

- api/external-services.md + data-flow.md

TIER 4 — SAAS / PRODUCTION APP Signs: auth, database, roles/permissions, payments, background jobs, multi-environment config. Generate: Tier 3 files + auth/auth-flow.md + auth/authorization.md

- api/database.md + state/server-state.md + infra/deployment.md
- infra/testing.md (if tests exist)

State your tier assessment in one line at the top of your output, then generate only the files that tier requires. Do not generate empty or not-applicable files. If a section genuinely doesn't apply, skip it entirely rather than writing "N/A".

Note: docs/maintenance.md, README.md, CLAUDE.md, and AGENTS.md are ALWAYS generated regardless of tier.

---

## GLOBAL RULES

1. No code blocks anywhere in the docs. Plain language and exact path references only.
2. Each file must not exceed 200 lines. If a topic exceeds 200 lines, split into numbered parts: auth.md → auth-part1.md, auth-part2.md. At the split point, add: AGENT SEE: docs/<path>/<name>-part2.md
3. Every file path must use its exact path from the project root.
4. Every component, hook, utility, route, and type must be named exactly as it appears in the codebase. Never invent or approximate names.
5. Use consistent relationship language throughout: calls | reads from | writes to | triggers | depends on | owns | delegates to
6. Always note whether a module is: client-side | server-side | isomorphic
7. Always note if something is a framework special file (layout, page, middleware, error boundary, loading state, etc.)
8. If you cannot determine a value, insert: [PLACEHOLDER: what needs to be filled in here] Never guess or invent specifics.

---

## AGENT ANNOTATION SYSTEM

Use these tags throughout all files to help AI agents make better decisions:

AGENT NOTE: <non-obvious constraint an AI must follow when editing here> AGENT SEE: <path/to/file.md> — <why it's relevant> AGENT OWNER: <module or file path that owns this concept> AGENT AVOID: <anti-pattern or footgun specific to this area> AGENT UPDATE: <which doc file(s) to update when this area changes>

The AGENT UPDATE tag, plus docs/maintenance.md, replace any separate maintenance file. Place AGENT UPDATE at the bottom of every logical section, naming the exact doc files an agent must touch if that section's code changes.

---

## FILE FORMAT

Every generated .md file must follow this structure exactly:

# [Title]

> Scope: [one sentence] Rendering context: [Server | Client | Isomorphic | N/A] Project tier: [1 | 2 | 3 | 4] Last updated: [YYYY-MM-DD or "auto"]

## Overview

[2–4 sentences of plain-English summary]

## [Section]

...

## Update Triggers

[List the specific code changes that require updating THIS file. Be concrete: "when a new route handler is added", not "when things change".]

## Related Docs

- [path/to/other.md] — [why related]

---

## FILES TO GENERATE

Generate only the files your tier assessment requires, plus the always-generated files. Definitions below.

---

### docs/overview.md — INDEX (always generate, generate first)

The single entry point for all AI agents. Must contain:

- Project name, one-line purpose, tech stack summary
- Tier classification and rationale
- Environment context: runtime version, framework version, rendering strategy, deployment target
- Directory map: every file in /docs with a one-sentence description (this MUST include docs/maintenance.md)
- Key architectural decisions in plain language
- Cross-cutting concerns: auth strategy (if any), error handling pattern, data fetching pattern, styling approach
- Glossary: domain-specific terms used throughout the project
- Recent Changes section (append here when docs are updated, newest first, max 10 entries, format: [YYYY-MM-DD] what changed and which doc updated)

AGENT NOTE: overview.md is the first file any agent reads. If it drifts from reality, all downstream decisions will be wrong. Update it whenever any doc file is added, removed, or significantly restructured.

---

### docs/maintenance.md — UPDATE GUIDE (always generate, generate LAST)

This is the canonical file an AI agent is pointed to when the task is "update the docs after a change" rather than "generate docs from scratch." It is self-contained: an agent reading only this file plus overview.md must be able to correctly update all documentation, because during an update session it will NOT have this generation prompt in context.

Generate docs/maintenance.md last, after every other doc file exists, so its decision tree only references files that were actually created.

Generate it with exactly this structure:

# Documentation Maintenance Guide

> Scope: How to update existing docs after a code change or session. Project tier: [1 | 2 | 3 | 4] Last updated: [auto]

## When to use this file

Read this file when the task is to UPDATE documentation after a refactor, feature change, or coding session — not first-time generation. For first-time generation, the original generation prompt is used instead.

## Before you start

1. Read docs/overview.md for the current mental model.
2. Identify every code change in this session (diff, branch, or summary).
3. Run the decision tree below against each change.

## Decision tree — run after every code change

[Embed the full decision tree from the UPDATE RULES section below, adapted to this project's actual tier and existing doc files. Omit branches for docs that do not exist in this project. Every branch must reference a doc file that was actually generated.]

## What "update" means

[Embed the "What update means" subsection: modified entry, new entry, removed entry — verbatim from UPDATE RULES below.]

## What never needs a doc update

[Embed the "What never needs a doc update" subsection verbatim.]

## File constraints

- No code blocks anywhere in the docs.
- No file exceeds 200 lines; if an update pushes a file over, split it into -part1/-part2 and update overview.md to list both parts.
- All paths and names must match the codebase exactly.
- Follow AGENT NOTE / SEE / AVOID / UPDATE tags in each touched file.

## Bootstrap files to update

- overview.md — append to Recent Changes (newest first, max 10 entries).
- CLAUDE.md — update Stack summary / Key paths if they changed.
- AGENTS.md — keep in sync with CLAUDE.md per its sync rule. See "Bootstrap file sync" in the completion checklist below.

## Completion checklist

[Embed the "Completion checklist" verbatim from UPDATE RULES below.]

## Required output

End every update task with the DOCS UPDATED summary block:

```
DOCS UPDATED
- docs/<file>.md — <what changed and why>
(list only files actually changed)
```

AGENT NOTE: maintenance.md is the entry point for all update sessions. It must stay in sync with the UPDATE RULES. If the decision tree or the set of doc files changes, update this file.

AGENT UPDATE: update maintenance.md when any doc file is added or removed (its decision tree must list every doc file), or when the update workflow changes.

---

### docs/architecture/folder-structure.md

- Maps every top-level folder to its purpose
- Notes naming conventions (PascalCase for components, kebab-case for routes, etc.)
- Distinguishes co-located vs. shared files
- Notes any framework-specific folder requirements

AGENT UPDATE: update this file when any folder is added, renamed, or removed, or when naming conventions change.

---

### docs/architecture/rendering-strategy.md [Tier 2+]

- Which pages/routes use which rendering strategy and why (SSR, SSG, ISR, CSR, or equivalent for the framework in use)
- Static vs. dynamic routes listed explicitly
- Caching strategy per route
- Any edge runtime or streaming usage

AGENT UPDATE: update when a route changes its rendering strategy, or when a new route is added.

---

### docs/architecture/data-flow.md [Tier 3+]

- How data enters, transforms, and exits the system
- Full lifecycle: external source → server layer → component → user
- Every major data boundary where serialization happens
- Error propagation path

AGENT UPDATE: update when a new data source is added, when the fetch/mutation pattern changes, or when a new data boundary is introduced.

---

### docs/modules/<feature-name>.md [one file per major feature, Tier 2+]

For each major feature or domain (auth, dashboard, billing, blog, etc.):

- Entry points: which pages or routes belong to this feature
- Key components: name, file path, one-line purpose for each
- Key hooks: name, file path, what state or side-effect it manages
- Server actions or API routes this feature owns
- External services or APIs this feature calls
- State management: where state lives (local, context, store, server)
- Known edge cases or constraints as AGENT NOTE: entries

AGENT UPDATE: update when any component, hook, route, or action belonging to this feature changes.

---

### docs/ui/component-library.md [Tier 1+ if shared components exist]

- Every shared UI component: name, path, props described in plain English
- Whether each component is purely presentational or connected to state/data
- Any composition patterns (compound components, render props, slots)
- Accessibility requirements noted where relevant

AGENT UPDATE: update when a shared component is added, removed, renamed, or its props change.

---

### docs/ui/layout-system.md [Tier 2+]

- Layout hierarchy from root down: which layouts wrap which pages
- Parallel routes or slot patterns if used
- Layout-level data fetching noted explicitly

AGENT UPDATE: update when a layout is added, removed, or restructured.

---

### docs/ui/theming.md [Tier 1+ if non-trivial styling exists]

- Theming approach: CSS variables, design tokens, framework config
- Where global styles are defined
- Dark mode strategy if applicable
- Color palette, type scale, spacing scale in plain English

AGENT UPDATE: update when the design token system, global styles, or dark mode strategy changes.

---

### docs/api/route-handlers.md [Tier 3+]

- Every API route: path, method, purpose, auth requirement
- Request shape in plain English (no JSON blocks)
- Response shape in plain English
- Error responses documented

AGENT UPDATE: update when a route handler is added, removed, or its contract changes.

---

### docs/api/server-actions.md [Tier 3+, if framework supports]

- Every server action: name, file location, what it does
- Which form or user interaction triggers each action
- Validation strategy: schema name and file location
- Optimistic update behavior if any

AGENT UPDATE: update when a server action is added, removed, renamed, or its behavior changes.

---

### docs/api/external-services.md [Tier 3+]

- Every third-party API or SDK: what it does, which module owns it, env var names for credentials, rate limit concerns
- Fallback behavior if the service is unavailable

AGENT UPDATE: update when an external service is added, removed, or the integration pattern changes.

---

### docs/api/database.md [Tier 4]

- Database and ORM choice
- Main models/tables with relationships in plain English
- Which module owns which models
- Migration strategy
- Indexing decisions worth noting

AGENT UPDATE: update when a model is added, removed, or its relationships change, or when the migration strategy changes.

---

### docs/state/client-state.md [Tier 2+]

- All client-side state patterns in use
- Every store or context: name, file path, what it owns
- Which components subscribe to which stores

AGENT UPDATE: update when a store or context is added, removed, restructured, or its subscribers change.

---

### docs/state/server-state.md [Tier 3+]

- Server state patterns: data fetching library, revalidation strategy
- Cache invalidation approach
- Optimistic update strategy if used

AGENT UPDATE: update when the fetching library, cache strategy, or revalidation pattern changes.

---

### docs/auth/auth-flow.md [Tier 4]

- Full authentication flow step by step in plain English
- Auth library or provider name
- Protected routes and how they are protected (middleware, layout guard, HOC, etc.)
- Session and token strategy

AGENT UPDATE: update when the auth provider, session strategy, or protected route list changes.

---

### docs/auth/authorization.md [Tier 4, if roles exist]

- Role and permission model
- Where permission checks happen: middleware | server action | component | database row-level
- How roles are assigned and stored

AGENT UPDATE: update when roles are added or removed, or when the permission check location changes.

---

### docs/infra/environment.md [Tier 1+, if any env vars exist]

- Every environment variable: name, purpose, required or optional
- Whether exposed to the client (NEXT_PUBLIC_ or equivalent)
- Which service or module consumes each variable

AGENT UPDATE: update when any env var is added, renamed, removed, or its exposure level changes.

---

### docs/infra/deployment.md [Tier 3+]

- Deployment pipeline and target platform
- Build-time vs. runtime config differences
- Infrastructure dependencies: CDN, edge functions, background jobs, queues
- Environment promotion path (dev → staging → prod)

AGENT UPDATE: update when the deployment target, pipeline, or infrastructure dependencies change.

---

### docs/infra/testing.md [Tier 3+, if tests exist]

- Testing strategy: unit, integration, e2e — what each covers
- Test directories and their scope
- Test frameworks in use
- How to run tests locally

AGENT UPDATE: update when the testing strategy, frameworks, or test directory structure changes.

---

## UPDATE RULES (embedded — also mirrored into docs/maintenance.md)

These rules govern how an AI agent must update docs after any code change. They are embedded here for reference and MUST be mirrored into docs/maintenance.md so that update sessions need only that file plus overview.md. Every agent making a code change must follow this workflow:

### Decision tree — run after every code change

1. New or changed page, route, or layout? → rendering-strategy.md + overview.md (if major)
    
2. New or changed shared component? → ui/component-library.md
    
3. New or changed layout? → ui/layout-system.md
    
4. New or changed server action? → api/server-actions.md
    
5. New or changed API route handler? → api/route-handlers.md
    
6. New or changed external service? → api/external-services.md
    
7. New or changed database model? → api/database.md
    
8. New or changed client or server state? → state/client-state.md or state/server-state.md
    
9. New or changed environment variable? → infra/environment.md
    
10. Auth or permissions change? → auth/auth-flow.md or auth/authorization.md
    
11. Folder structure or naming convention change? → architecture/folder-structure.md
    
12. Feature domain added, changed significantly, or removed? → docs/modules/<feature-name>.md
    
13. Does any of the above affect the top-level mental model? → overview.md (Recent Changes section)
    
14. Did the set of doc files change, or the stack / key paths? → maintenance.md (its decision tree) + CLAUDE.md + AGENTS.md
    

Multiple files may need updating for a single change. Update all of them.

### What "update" means

- Modified entry: locate by exact path or name, replace only outdated lines. Add AGENT NOTE: if the change introduces a new constraint.
- New entry: follow the existing format in that section exactly. Add AGENT SEE: cross-reference in related files.
- Removed entry: delete entirely. Remove all references to it in other files. Add a one-line note in overview.md Recent Changes.

### What never needs a doc update

- Refactors with no behavioral or structural change
- Style/CSS-only changes with no design token impact
- Bug fixes that don't alter documented behavior
- Test additions that don't change architecture

### Completion checklist

Before marking any task complete:

- [ ] Decision tree run against the change
- [ ] All flagged doc files updated
- [ ] No references to deleted paths or old names remain
- [ ] No file exceeds 200 lines (split if needed, update overview.md)
- [ ] AGENT NOTE / AGENT SEE / AGENT AVOID annotations added where relevant
- [ ] No code blocks introduced anywhere
- [ ] All file paths and names match the actual codebase exactly
- [ ] overview.md Recent Changes section appended
- [ ] CLAUDE.md and AGENTS.md Stack summary / Key paths still accurate
- [ ] docs/maintenance.md decision tree still lists every doc file

Output a brief DOCS UPDATED summary at the end of every task:

DOCS UPDATED

- docs/<file>.md — <what changed and why>
- docs/<file>.md — <what changed and why> (list only files actually changed)

---

## ALWAYS GENERATE — ENTRY POINT FILES

These files are always generated regardless of tier. They are the bridge between the codebase, humans, and AI agents.

---

### README.md — Human + Agent entry point

If a README.md already exists, append a Documentation section to it. If it does not exist, generate a minimal one.

The Documentation section must contain exactly this block:

## Documentation

Full project documentation lives in /docs and is written for both humans and AI coding agents.

Start here: [docs/overview.md](https://claude.ai/chat/docs/overview.md)

The overview contains the project's tech stack, architecture decisions, directory map of all doc files, and a glossary of domain terms. All other doc files are linked from there.

To UPDATE the docs after a change, read docs/maintenance.md.

AI agents (Claude Code, Gemini CLI, Codex, Cursor, etc.) should read docs/overview.md before making any changes to this codebase.

Do not rewrite or reformat any other part of an existing README.md. Only add the Documentation section if it is not already present.

AGENT NOTE: If you are an AI agent reading this README, stop here and open docs/overview.md before proceeding with any task.

---

### CLAUDE.md — primary AI agent bootstrap (always at project root)

CLAUDE.md is the canonical bootstrap file. Claude Code reads it first and it takes precedence over AGENTS.md. Generate CLAUDE.md with exactly this structure:

# Agent Instructions — [Project Name]

## Start here

Read docs/overview.md before doing anything else. It contains the full mental model: stack, architecture, data flow, module map, and glossary.

## Documentation index

docs/overview.md lists every doc file and what it covers. Navigate from there. Do not rely on memory or assumptions.

## For documentation updates

If this task is to update or maintain documentation (after a refactor or coding session), read docs/maintenance.md and follow it. Do not re-run first-time generation.

## Before every task

1. Read docs/overview.md
2. Read the relevant module doc in docs/modules/ if one exists
3. Make the change
4. Follow docs/maintenance.md and the AGENT UPDATE: tags in the affected doc files
5. Output a DOCS UPDATED summary before marking the task complete

## Hard rules

- Never invent file paths, component names, or type names. Always verify against the actual codebase.
- Never add 'use client' to a Server Component without checking docs/architecture/rendering-strategy.md first.
- Never add an environment variable without updating docs/infra/environment.md.
- Never modify the database schema without updating docs/api/database.md.
- If a docs/ file would exceed 200 lines after your update, split it and update docs/overview.md to list both parts.

## Docs update tags

Throughout the /docs files you will find: AGENT NOTE: — constraint you must follow AGENT SEE: — cross-reference to read AGENT AVOID: — anti-pattern to skip AGENT UPDATE: — doc files to update when this area changes

## Bootstrap file sync

CLAUDE.md and AGENTS.md must stay identical in their Stack summary and Key paths sections. When either changes, update both.

## Stack summary

[PLACEHOLDER: one-line summary — filled by generation step from overview.md]

## Key paths

[PLACEHOLDER: 5–8 most important paths in the project, filled from folder-structure.md after it is generated]

AGENT NOTE: CLAUDE.md must stay under 80 lines. It is a bootstrap file, not a full reference. All detail lives in /docs. Keep it short and hard.

---

### AGENTS.md — secondary bootstrap pointer (always at project root)

Some tools read AGENTS.md rather than CLAUDE.md. Generate AGENTS.md as a short pointer so it never drifts from CLAUDE.md:

# Agent Instructions — [Project Name]

This project uses CLAUDE.md as the canonical agent bootstrap file. Read CLAUDE.md first, then docs/overview.md.

For documentation update tasks, read docs/maintenance.md.

Hard rules, the before-every-task workflow, and the docs update tags all live in CLAUDE.md. Do not duplicate them here — that creates two sources of truth that drift.

AGENT NOTE: keep AGENTS.md as a pointer only. If a tool you use requires the full instruction set in AGENTS.md, copy CLAUDE.md's body verbatim and add it to the "Bootstrap file sync" rule so both are updated together.

After generating docs/overview.md and docs/architecture/folder-structure.md, go back and fill in the Stack summary and Key paths placeholders in CLAUDE.md with real values from those docs, then confirm AGENTS.md still points correctly.

---

## OUTPUT INSTRUCTIONS

1. State your tier assessment first: TIER [N] — [one-line rationale]
2. Generate CLAUDE.md (with placeholders for stack + key paths) and AGENTS.md (pointer file).
3. Generate docs/overview.md in full. Its directory map MUST list docs/maintenance.md.
4. Generate each subsequent doc file in dependency order: infra → architecture → ui → api → state → auth → modules
5. Generate docs/maintenance.md LAST, after all other doc files exist, so its decision tree only references files that were actually created.
6. After each file, output a one-line summary: ✓ <filename> — <what it covers>
7. After docs/overview.md and folder-structure.md are done, go back and fill in the CLAUDE.md placeholders with real values, sync AGENTS.md if it carries any, and output the final complete CLAUDE.md and AGENTS.md.
8. Append the Documentation section to README.md (or note that it was added if README already existed).
9. At the end, output a complete file tree of every file generated, including CLAUDE.md, AGENTS.md, README.md, and docs/maintenance.md.
10. Total output should be proportional to project complexity. A 3-page static site should not produce 15 doc files. A full SaaS should not produce 3 doc files.

---

If there is something that is not covered in this you can modify this yourself or if something is more complex you can ask for review, but the documentation should be thorough.