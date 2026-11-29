# hubbahubba

<p>
  <a href="https://github.com/STRML/hubbahubba/actions/workflows/tests.yml"><img src="https://img.shields.io/github/actions/workflow/status/STRML/hubbahubba/tests.yml?branch=main&label=tests" alt="tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/STRML/hubbahubba" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B%20stdlib%20only-3776ab" alt="Python 3.10+ stdlib only">
</p>

**Reads your nightly [autodream](https://github.com/STRML/autodream) logs through a local air-gapped `omp-vault` model, figures out what you are building and getting stuck on, and recommends trending GitHub repositories that actually help.**

No session data goes to a cloud LLM. Outbound GitHub queries pass through a local privacy firewall first, and you can inspect every query with `--dry-run` before anything hits the network.

![hubbahubba run output on mocked data: header card, extracted problems and interests, two ranked trending repo cards, and outbound query audit](docs/screenshots/digest.png)

*Terminal output on synthetic data (rendered by [`docs/screenshots/render.py`](docs/screenshots/render.py)). Repo titles and URLs are clickable OSC 8 hyperlinks.*

## How it works

```text
  LOCAL / AIR-GAPPED                           PUBLIC / NETWORK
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
  2. extract (omp-vault only)
     Distills problems, interests, and
     generic GitHub search queries
        │
        ├─ privacy firewall (sanitize.py) ────► 3. fetch (ThreadPoolExecutor)
        │  blocks paths, emails, hosts,            GitHub Trending + Search API
        │  tokens, $USER, local repo slugs         + README excerpts (concurrent)
        │                                          filters local, seen, dismissed
        ▼                                                  │
  4. rank (omp-vault only) ◄───────────────────────────────┘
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
| `extract` | Local `omp-vault` (`--no-tools --no-session`) | Bounded corpus via `0600` `@file` (never in `argv`) |
| `sanitize` | Local Python | Drops paths, emails, URLs, `.ts.net`/`.local` hosts, IPs, tokens, qualifiers, `$USER`, compound local repo slugs, and `HUBBAHUBBA_BLOCK_TERMS` |
| `fetch` | Public GitHub (`gh api` or HTTPS) | Sanitized keywords and language slugs only |
| `rank` | Local `omp-vault` (`--no-tools --no-session`) | Extracted profile + fetched candidate metadata and README excerpts |

## Inspect queries before any network call

Run `--dry-run` to see the extracted profile, the exact queries that would go to GitHub, and anything the firewall blocked:

![hubbahubba run --dry-run on mocked data showing accepted queries and two blocked by the privacy firewall](docs/screenshots/dry-run.png)

## Requirements

- Python 3.10+ (stdlib only, zero third-party packages)
- `omp-vault` on `PATH` or at `~/bin/omp-vault` (an air-gapped local model wrapper; `hubbahubba` refuses to fall back to `claude`, `omp`, or cloud APIs)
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

Run a full digest:

```bash
hubbahubba run                       # rich terminal view on a TTY; plain Markdown when piped
hubbahubba run --days 21 --top 10 --since weekly --force
hubbahubba show                      # re-display the latest digest (--plain for raw Markdown)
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

## Integration with autodream

`hubbahubba report-script` reads the latest cached JSON digest in milliseconds (zero network, zero model calls) and prints a compact Markdown list for `~/.claude/autodream/report-scripts.conf`:

```text
hubbahubba ~/bin/hubbahubba report-script
```

## Privacy boundary

- **`omp-vault` only.** `hubbahubba/vault.py` checks that the executable basename is `omp-vault` and exits nonzero if it is missing or pointed at another CLI.
- **No self-pollution or argv leaks.** Every `omp-vault` call runs with `-p --no-session --no-tools --no-extensions --no-skills --no-rules --no-context-files --no-title`, reading the prompt from a `0600` temp file via `@<path>` that is removed on exit.
- **Query firewall + audit trail.** Every digest lists the exact queries sent to GitHub and how many drafts the firewall blocked. Add private client or internal project names to `HUBBAHUBBA_BLOCK_TERMS` in config to block them as standalone words.
- **No invented repos.** Stage 4 drops any `full_name` not present verbatim in the fetched candidate list and fills URLs and star counts from GitHub's response.

## Configuration

Settings live in `~/.claude/hubbahubba/config` as plain `KEY=value` lines (see [`example/config.example`](example/config.example)). Exported environment variables win over the file.

| Variable | Default | Effect |
|---|---|---|
| `AUTODREAM_DIR` | `~/.claude/autodream` | Where autodream stores `findings/` and `threads.jsonl` |
| `DREAMS_DIR` | `~/.claude/dreams` | Where autodream writes `YYYY-MM-DD.md` reports |
| `HUBBAHUBBA_DIR` | `~/.claude/hubbahubba` | Digests, cached profiles/candidates, and `state/` ledgers |
| `HUBBAHUBBA_VAULT_BIN` | `omp-vault` on `PATH` or `~/bin/omp-vault` | Path to `omp-vault` |
| `HUBBAHUBBA_DAYS` | `14` | Trailing autodream days to scan |
| `HUBBAHUBBA_TOP` | `8` | Max repos per digest |
| `HUBBAHUBBA_SINCE` | `weekly` | GitHub Trending window (`daily`, `weekly`, `monthly`) |
| `HUBBAHUBBA_COOLDOWN_DAYS` | `30` | Days before a suggested repo can appear again |
| `HUBBAHUBBA_IGNORE_OWNERS` | unset | Comma-separated GitHub owners to exclude |
| `HUBBAHUBBA_IGNORE_REPOS` | unset | Comma-separated `owner/repo` entries to exclude |
| `HUBBAHUBBA_BLOCK_TERMS` | unset | Comma-separated private terms always blocked from outbound queries |

## Testing

All tests run offline against synthetic autodream fixtures and `tests/mock_vault.py`:

```bash
python3 -m unittest discover -s tests -v
```

To regenerate the README screenshots from mocked data (macOS with Chrome):

```bash
python3 docs/screenshots/render.py
```

## License

MIT. See [LICENSE](LICENSE).
