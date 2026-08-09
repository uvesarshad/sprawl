# sprawl reference: GitHub clone and cross-repo merge

Load this when the user passed one or more `https://github.com/...` URLs, or named several local subfolders to merge into one graph.

### Step 0 - Clone GitHub repo(s) (only if a GitHub URL was given)

**Single repo:**
```bash
LOCAL_PATH=$(sprawl clone <github-url> [--branch <branch>])
# Use LOCAL_PATH as the target for all subsequent steps
```

**Multiple repos (cross-repo graph):**
```bash
# Clone each repo, run the full pipeline on each, then merge
sprawl clone <url1>   # → ~/.sprawl/repos/<owner1>/<repo1>
sprawl clone <url2>   # → ~/.sprawl/repos/<owner2>/<repo2>
# Run /sprawl on each local path to produce their graph.json files
# Then merge:
sprawl merge-graphs \
  ~/.sprawl/repos/<owner1>/<repo1>/sprawl-out/graph.json \
  ~/.sprawl/repos/<owner2>/<repo2>/sprawl-out/graph.json \
  --out sprawl-out/cross-repo-graph.json
```

Sprawl clones into `~/.sprawl/repos/<owner>/<repo>` and reuses existing clones on repeat runs. Each node in the merged graph carries a `repo` attribute so you can filter by origin.

**Multiple local subfolders (monorepo or multi-service layout):**

The skill pipeline writes all intermediate and final outputs to `sprawl-out/` in the current working directory. Running the skill on each subfolder separately will clobber the same output dir. Instead, use the CLI directly for each subfolder — it places `sprawl-out/` *inside* the scanned path:

```bash
sprawl extract ./core/     # → ./core/sprawl-out/graph.json
sprawl extract ./service/  # → ./service/sprawl-out/graph.json
sprawl extract ./platform/ # → ./platform/sprawl-out/graph.json
# Add --backend gemini|kimi|openai|deepseek|claude-cli depending on which API key you have set

# Then merge at the project root:
sprawl merge-graphs \
  ./core/sprawl-out/graph.json \
  ./service/sprawl-out/graph.json \
  ./platform/sprawl-out/graph.json \
  --out sprawl-out/graph.json
```

Once `sprawl-out/graph.json` exists, the fast path above takes over: any codebase question runs `sprawl query` directly on the merged graph — no re-extraction, no size gate.
