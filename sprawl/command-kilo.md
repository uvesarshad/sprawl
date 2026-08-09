---
description: Build or query a sprawl knowledge graph
---

Invoke the `sprawl` skill immediately.

Pass the full `/sprawl` argument string through unchanged.
If no arguments were supplied, treat the target path as `.`.

Examples:
- `/sprawl`
- `/sprawl src --update`
- `/sprawl query "what connects auth to billing?"`

Do not answer from raw files before handing off to the `sprawl` skill.
