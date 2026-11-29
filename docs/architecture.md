# Architecture, CLI, and privacy

## Pipeline

```text
  LOCAL                                        PUBLIC / NETWORK
  ~/.claude/autodream/{findings,threads}
  ~/.claude/dreams/*.md
        │
        ▼
  1. collect (Python, read-only)
     Trailing 14d of goals, open/dropped
     threads, deferred ideas, friction
     (drops trig-* sandboxes & gated stubs)
        │
        ▼
  2. extract (configured agent / model)
     Distills problems, interests, and
     generic GitHub search queries
        │
        ├─ privacy firewall (sanitize.py) ────► 3. fetch (ThreadPoolExecutor)
        │  blocks paths, emails, hosts,            GitHub Trending + Search API
        │  tokens, $USER, local repo slugs         + README excerpts (concurrent)
        │                                          filters local, seen, dismissed
        ▼                                                  │
  4. rank (configured agent / model) ◄─────────────────────┘
     Scores fetched candidates only
     (drops any hallucinated repo name)
        │
        ▼
  5. render & persist (atomic 0600)
     ~/.claude/hubbahubba/digests/YYYY-MM-DD.{md,json}
     ~/.claude/hubbahubba/state/seen.jsonl
```

| Stage | Where it runs | What it touches |
|---|---|---|
| `collect` | Local Python | `autodream` (`findings/`, `rollup.tsv`, `session-cwds.tsv`, `threads.jsonl`, `dreams/*.md`), `--from-git` local git commits/branches/manifests, and/or `--from-sessions` recent user prompts from Claude Code, OMP, and Codex JSONL logs |
| `extract` | Configured agent (`claude`, `omp`, `codex`, or custom command) | Bounded corpus + taste memory (`saved`/`dismissed` reasons) via stdin or `0600` `@file` (never in `argv`) |
| `sanitize` | Local Python | Drops paths, emails, URLs, `.ts.net`/`.local` hosts, IPs, tokens, qualifiers, `$USER`, compound local repo slugs, and `HUBBAHUBBA_BLOCK_TERMS` |
| `fetch` | Public GitHub + Show HN (`gh api` / HTTPS) | Sanitized keywords and language slugs only; auto-excludes your GitHub stars and Markdown-only awesome-lists; checks Release Radar on saved/watched repos |
| `rank` | Configured agent | Extracted profile + taste memory + fetched candidate metadata, HN signals, and README excerpts |

## Privacy and safety

- **No self-pollution or argv leaks:** built-in presets disable session persistence, tools, hooks, skills, and MCP servers, and pass prompts over stdin or a `0600` temp file that is deleted on exit.
- **Query firewall and audit trail:** every digest lists the exact queries sent to GitHub and how many drafts the firewall blocked. Add private client or internal project names to `HUBBAHUBBA_BLOCK_TERMS` in config to block them as standalone words.
- **No invented repos:** Stage 4 drops any `full_name` not present verbatim in the fetched candidate list and fills URLs and star counts from GitHub's response.

## CLI reference

Run a digest or open the interactive browser:

```bash
hubbahubba status                                        # check paths and config
hubbahubba run --dry-run                                 # inspect profile and sanitized queries (no network)
hubbahubba run --tui                                     # run, then open the animated card TUI
hubbahubba run --from-git ~/git --tui                    # standalone mode: local git repos without autodream
hubbahubba run --from-sessions --tui                     # standalone mode: Claude/OMP/Codex session logs
hubbahubba browse                                        # browse digests in the TUI (alias: hubbahubba)
hubbahubba show                                          # static rich output (--plain for raw Markdown)
```

In the TUI: `←`/`→` slide cards, `Enter`/`o` open on GitHub, `n` open HN thread, `r` live README + file-tree inspector (non-blocking), `*` star on GitHub (non-blocking), `e` show and copy agent evaluation brief, `s` save, `x` instant dismiss, `d` dismiss with taste reason, `u` undo, `v` split list, `p` profile + full digest overview + Release Radar, `R` refresh digest in place, `?` help. Mouse clicks work on top-bar tabs, filter pill, card pills, split/roster rows, stale banner, and modal buttons.

Override engine or model per run:

```bash
hubbahubba run --engine claude --model claude-sonnet-4-6
hubbahubba run --engine omp --model deepseek/flash
hubbahubba run --engine codex --model gpt-5.2
hubbahubba run --agent-cmd "ollama run qwen3"            # reads prompt from stdin
```

Track feedback so future runs stop suggesting noise:

```bash
hubbahubba save owner/repo --note "check radix prefix pool"
hubbahubba dismiss owner/repo --reason "already evaluated"
hubbahubba saved
```

Run stages separately for replay or debugging:

```bash
hubbahubba extract --out profile.json
hubbahubba fetch --profile profile.json --out candidates.json
hubbahubba rank --profile profile.json --candidates candidates.json
```

## Testing and screenshots

All tests run offline against synthetic autodream fixtures and `tests/mock_agent.py`:

```bash
python3 -m unittest discover -s tests -v
```

To regenerate the README screenshots and animated TUI GIF from mocked data (macOS with Chrome and `vhs`):

```bash
python3 docs/screenshots/render.py
python3 docs/screenshots/record_gif.py
```
