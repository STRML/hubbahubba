<p align="left">
  <img src="docs/assets/logo.png" alt="hubbahubba" width="420">
</p>

<p align="left">
  <a href="https://github.com/STRML/hubbahubba/actions/workflows/tests.yml"><img src="https://img.shields.io/github/actions/workflow/status/STRML/hubbahubba/tests.yml?branch=main&label=tests" alt="tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/STRML/hubbahubba" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B%20stdlib%20only-3776ab" alt="Python 3.10+ stdlib only">
</p>

**Find the GitHub repos you wish you had found yesterday.**

`hubbahubba` reads your nightly [autodream](https://github.com/STRML/autodream) logs - or works standalone against your local git repos (`--from-git`) and coding-agent transcripts (`--from-sessions`) - sees what you have been building and getting stuck on, and pulls trending GitHub and Show HN repositories that directly match your work inside an interactive terminal card browser.

![hubbahubba browse interactive TUI animation: TrueColor gradient repo cards sliding smoothly, Show HN badges, Eval Brief view, saving a repo, split list view, and Release Radar](docs/screenshots/tui.gif)

*Slide through picks with `←`/`→` or mouse clicks on tabs, pills, and list rows; press `Enter` to open, `n` for the HN thread, `r` for live README + file-tree inspection, `*` to star on GitHub, `e` to show and copy an agent evaluation brief, `s` to save, `x`/`d` to dismiss (`u` to undo), `v` for split list view, `p` for your profile and Release Radar, and `R` to refresh in place.*

## Why it beats scrolling GitHub Trending

| | |
|---|---|
| Matched to your real bottlenecks | Picks repos against the bugs, dropped threads, WIP branches, and interests from your last 14 days of work - via `autodream`, standalone `--from-git ~/git`, or `--from-sessions` (Claude Code, OMP, Codex logs). |
| Higher signal, less slop | Combines GitHub Trending, GitHub Search, and Show HN (with points and thread links), auto-excludes repos you already starred, filters out pure-Markdown awesome-lists, and drops any hallucinated name. |
| Learns your taste | Saved repos, notes, and dismissal reasons feed directly into extraction and ranking so each run gets sharper. |
| Actionable TUI | Inspect full READMEs and top-level file trees (`r`, loaded asynchronously), star repos on GitHub (`*`), watch releases on saved repos, open and copy a ready-made agent evaluation brief (`e`), or refresh stale digests in place (`R`) without leaving your terminal. |
| Built-in privacy firewall | Outbound queries are scrubbed locally before touching GitHub or HN - paths, emails, hostnames, tokens, `$USER`, local repo slugs, and your custom blocklist never leave the machine. |
| Bring any model or local LLM | Works out of the box with `claude`, `omp`, `codex`, or any local command such as `ollama run qwen3`. Zero third-party Python dependencies. |

## What your morning digest looks like

Run `hubbahubba` for the interactive card browser, or `hubbahubba show` for a static digest with problem-solver badges, `9/10` fit meters, and the exact file to inspect first:

![hubbahubba run output showing extracted problems and interests, ranked trending repo cards, and outbound query audit](docs/screenshots/digest.png)

## Inspect every query before anything leaves your machine

Run `hubbahubba run --dry-run` to preview your extracted profile, every sanitized GitHub query, and every draft the firewall blocked - with zero network calls:

![hubbahubba run --dry-run showing accepted queries and two blocked by the privacy firewall](docs/screenshots/dry-run.png)

## Get started

Requires Python 3.10+, any configured agent CLI (`claude`, `omp`, `codex`, or a local model command), and at least one activity source: nightly logs from [STRML/autodream](https://github.com/STRML/autodream), local git checkouts (`--from-git`), or local coding-agent session logs (`--from-sessions`).

```bash
git clone https://github.com/STRML/hubbahubba ~/git/oss/hubbahubba
cd ~/git/oss/hubbahubba
./install.sh --with-report-script    # symlinks ~/bin/hubbahubba, starter config, launchd job, autodream hook
hubbahubba run --dry-run             # preview queries without hitting GitHub or HN
hubbahubba run --tui                 # fetch, rank, and open the card browser
hubbahubba run --from-git ~/git --tui        # standalone mode: scan local git repos without autodream
hubbahubba run --from-sessions --tui         # standalone mode: scan Claude/OMP/Codex session prompts
```

Save repos you want to revisit or dismiss noise so future runs learn your taste:

```bash
hubbahubba save owner/repo --note "check radix prefix pool"
hubbahubba dismiss owner/repo --reason "already evaluated"
hubbahubba                           # open the interactive card browser anytime
```

## Built to pair with autodream

[autodream](https://github.com/STRML/autodream) reviews your coding-agent sessions while you sleep and writes your nightly findings. `hubbahubba` reads those local findings, filters out private details, and turns your real friction into a short list of rising open-source repos by morning - and can append its top picks straight into your morning autodream report via `hubbahubba report-script`.

## Go deeper

- [docs/architecture.md](docs/architecture.md) - 5-stage pipeline diagram, privacy firewall guarantees, full CLI commands, and offline test suite
- [docs/configuration.md](docs/configuration.md) - agent presets (`claude`, `omp`, `codex`, local commands), `autodream` integration, and all `HUBBAHUBBA_*` environment variables
- [example/config.example](example/config.example) - starter config file
- [LICENSE](LICENSE) - MIT
