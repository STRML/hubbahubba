# hubbahubba

<p>
  <a href="https://github.com/STRML/hubbahubba/actions/workflows/tests.yml"><img src="https://img.shields.io/github/actions/workflow/status/STRML/hubbahubba/tests.yml?branch=main&label=tests" alt="tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/STRML/hubbahubba" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B%20stdlib%20only-3776ab" alt="Python 3.10+ stdlib only">
</p>

**Reads your nightly [autodream](https://github.com/STRML/autodream) logs with whatever agent CLI or model you configure (`claude`, `omp`, `codex`, or any custom local command), figures out what you are building and getting stuck on, and recommends trending GitHub repositories that actually help.**

Outbound GitHub queries pass through a local privacy firewall first, and you can inspect every query with `--dry-run` before anything hits the network.

![hubbahubba browse interactive TUI animation on mocked data: TrueColor gradient repo cards sliding smoothly, fit meter sweep, saving a repo, split list view, and profile drawer](docs/screenshots/tui.gif)

*Interactive card browser (`hubbahubba browse`, or bare `hubbahubba`) on synthetic data (recorded by [`docs/screenshots/record_gif.py`](docs/screenshots/record_gif.py)). Slide between cards with `←`/`→`, press `Enter` to open in your browser, `s` to save, `x` to dismiss (`u` to undo), `v` to toggle split list view, and `p` for your extracted profile.*

![hubbahubba run output on mocked data: header card, extracted problems and interests, two ranked trending repo cards, and outbound query audit](docs/screenshots/digest.png)

## How it works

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
| `collect` | Local Python | `findings/YYYY-MM-DD/*.json`, `rollup.tsv`, `session-cwds.tsv`, `threads.jsonl`, `dreams/*.md` |
| `extract` | Configured agent (`claude`, `omp`, `codex`, or custom command) | Bounded corpus via stdin or `0600` `@file` (never in `argv`) |
| `sanitize` | Local Python | Drops paths, emails, URLs, `.ts.net`/`.local` hosts, IPs, tokens, qualifiers, `$USER`, compound local repo slugs, and `HUBBAHUBBA_BLOCK_TERMS` |
| `fetch` | Public GitHub (`gh api` or HTTPS) | Sanitized keywords and language slugs only |
| `rank` | Configured agent | Extracted profile + fetched candidate metadata and README excerpts |

## Inspect queries before any network call

Run `--dry-run` to see the extracted profile, the exact queries that would go to GitHub, and anything the firewall blocked:

![hubbahubba run --dry-run on mocked data showing accepted queries and two blocked by the privacy firewall](docs/screenshots/dry-run.png)

## Requirements

- Python 3.10+ (stdlib only, zero third-party packages)
- An agent CLI or local model command: `claude` (default), `omp`, `codex`, or any custom executable via `HUBBAHUBBA_AGENT_CMD`
- Nightly logs from [STRML/autodream](https://github.com/STRML/autodream) (`~/.claude/autodream` and `~/.claude/dreams`)
- Optional: authenticated `gh` CLI (or `GITHUB_TOKEN`) for higher GitHub Search API rate limits

## Quick start

```bash
git clone https://github.com/STRML/hubbahubba ~/git/oss/hubbahubba
cd ~/git/oss/hubbahubba
./install.sh --dry-run
./install.sh                         # symlinks ~/bin/hubbahubba, starter config, macOS launchd job
./install.sh --with-report-script    # also registers with autodream's report-scripts.conf
```

Check paths and preview queries:

```bash
hubbahubba status
hubbahubba run --dry-run
```

Run a full digest or open the interactive card browser:

```bash
hubbahubba run --tui                                     # run, then open the animated card TUI
hubbahubba browse                                        # browse digests in the TUI (alias: `hubbahubba`)
hubbahubba run --engine claude --model claude-sonnet-4-6
hubbahubba run --engine omp --model deepseek/flash
hubbahubba run --engine codex --model gpt-5.2
hubbahubba run --agent-cmd "ollama run qwen3"            # reads prompt from stdin
hubbahubba show                                          # static rich output (--plain for raw Markdown)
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

## Configurable agent invocation

Pick a built-in preset or hand hubbahubba any command that prints JSON on stdout:

| Preset / setting | How hubbahubba invokes it |
|---|---|
| `HUBBAHUBBA_ENGINE=claude` (default) | `claude --print --no-session-persistence --tools "" --disable-slash-commands --strict-mcp-config --settings '{"disableAllHooks":true}'` with prompt on stdin |
| `HUBBAHUBBA_ENGINE=omp` | `omp -p --no-session --no-tools --no-extensions --no-skills --no-rules --no-context-files --no-title --mode text` with `@<prompt_file>` |
| `HUBBAHUBBA_ENGINE=codex` | `codex exec --skip-git-repo-check --sandbox read-only -` with prompt on stdin |
| `HUBBAHUBBA_AGENT_CMD="..."` | Any command template (split with `shlex`, no shell eval). Include `{prompt_file}` to pass a `0600` prompt file path, or omit it to send the prompt on stdin. Optional `{model}` placeholder. |

To keep autodream logs completely off cloud APIs, point `HUBBAHUBBA_AGENT_CMD` (or `HUBBAHUBBA_AGENT_BIN` + `HUBBAHUBBA_ENGINE=omp`) at a local model wrapper. You can also split models across stages with `HUBBAHUBBA_EXTRACT_MODEL` and `HUBBAHUBBA_RANK_MODEL`.

## Integration with autodream

`hubbahubba report-script` reads the latest cached JSON digest in milliseconds (zero network, zero model calls) and prints a compact Markdown list for `~/.claude/autodream/report-scripts.conf`:

```text
hubbahubba ~/bin/hubbahubba report-script
```

## Privacy and safety

- **No self-pollution or argv leaks.** Built-in presets disable session persistence, tools, hooks, skills, and MCP servers, and pass prompts via stdin or a `0600` temp file that is deleted on exit.
- **Query firewall + audit trail.** Every digest lists the exact queries sent to GitHub and how many drafts the firewall blocked. Add private client or internal project names to `HUBBAHUBBA_BLOCK_TERMS` in config to block them as standalone words.
- **No invented repos.** Stage 4 drops any `full_name` not present verbatim in the fetched candidate list and fills URLs and star counts from GitHub's response.

## Configuration

Settings live in `~/.claude/hubbahubba/config` as plain `KEY=value` lines (see [`example/config.example`](example/config.example)). Exported environment variables win over the file.

| Variable | Default | Effect |
|---|---|---|
| `AUTODREAM_DIR` | `~/.claude/autodream` | Where autodream stores `findings/` and `threads.jsonl` |
| `DREAMS_DIR` | `~/.claude/dreams` | Where autodream writes `YYYY-MM-DD.md` reports |
| `HUBBAHUBBA_DIR` | `~/.claude/hubbahubba` | Digests, cached profiles/candidates, and `state/` ledgers |
| `HUBBAHUBBA_ENGINE` | `claude` | Harness preset: `claude`, `omp`, `codex`, or `command` |
| `HUBBAHUBBA_MODEL` | unset | Model passed to the configured harness |
| `HUBBAHUBBA_EXTRACT_MODEL` | unset | Optional model override for Stage 2 (`extract`) |
| `HUBBAHUBBA_RANK_MODEL` | unset | Optional model override for Stage 4 (`rank`) |
| `HUBBAHUBBA_AGENT_BIN` | auto-detected on `PATH` | Override executable path for the chosen preset |
| `HUBBAHUBBA_AGENT_ARGS` | unset | Extra CLI flags passed to the agent (split with `shlex`) |
| `HUBBAHUBBA_AGENT_CMD` | unset | Custom command template (overrides `HUBBAHUBBA_ENGINE`) |
| `HUBBAHUBBA_TIMEOUT` | `300` | Timeout in seconds per agent call |
| `HUBBAHUBBA_DAYS` | `14` | Trailing autodream days to scan |
| `HUBBAHUBBA_TOP` | `8` | Max repos per digest |
| `HUBBAHUBBA_SINCE` | `weekly` | GitHub Trending window (`daily`, `weekly`, `monthly`) |
| `HUBBAHUBBA_COOLDOWN_DAYS` | `30` | Days before a suggested repo can appear again |
| `HUBBAHUBBA_IGNORE_OWNERS` | unset | Comma-separated GitHub owners to exclude |
| `HUBBAHUBBA_IGNORE_REPOS` | unset | Comma-separated `owner/repo` entries to exclude |
| `HUBBAHUBBA_BLOCK_TERMS` | unset | Comma-separated private terms always blocked from outbound queries |

## Testing

All tests run offline against synthetic autodream fixtures and `tests/mock_agent.py`:

```bash
python3 -m unittest discover -s tests -v
```

To regenerate the README screenshots and animated TUI GIF from mocked data (macOS with Chrome and `vhs`):

```bash
python3 docs/screenshots/render.py
python3 docs/screenshots/record_gif.py
```

## License

MIT. See [LICENSE](LICENSE).
