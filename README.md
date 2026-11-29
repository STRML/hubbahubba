<p align="left">
  <img src="docs/assets/logo.png" alt="hubbahubba" width="420">
</p>

<p align="left">
  <a href="https://github.com/STRML/hubbahubba/actions/workflows/tests.yml"><img src="https://img.shields.io/github/actions/workflow/status/STRML/hubbahubba/tests.yml?branch=main&label=tests" alt="tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/STRML/hubbahubba" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B%20stdlib%20only-3776ab" alt="Python 3.10+ stdlib only">
</p>

**Find the GitHub repos you wish you had found yesterday.**

`hubbahubba` reads your nightly [autodream](https://github.com/STRML/autodream) logs, sees what you have been building and getting stuck on, and pulls trending GitHub repositories that directly match your work - inside an interactive terminal card browser.

![hubbahubba browse interactive TUI animation: TrueColor gradient repo cards sliding smoothly, fit meter sweep, saving a repo, split list view, and profile drawer](docs/screenshots/tui.gif)

*Slide through picks with `←`/`→`, press `Enter` to open in your browser, `s` to save, `x` to dismiss (`u` to undo), `v` for split list view, and `p` for your extracted profile.*

## Why it beats scrolling GitHub Trending

| | |
|---|---|
| Matched to your real bottlenecks | Instead of generic daily hype, every repo is picked against the bugs, dropped threads, and interests found in your last 14 days of coding sessions. |
| No hallucinated links | Every recommendation comes from a live GitHub Trending or Search API hit with real star counts, weekly velocity, and README excerpts. Anything not fetched is dropped. |
| Built-in privacy firewall | Outbound queries are scrubbed locally before touching GitHub - paths, emails, hostnames, tokens, `$USER`, local repo slugs, and your custom blocklist never leave the machine. |
| Bring any model or local LLM | Works out of the box with `claude`, `omp`, `codex`, or any local command such as `ollama run qwen3`. |
| Zero dependencies | Pure Python 3.10+ stdlib. Nothing to install into a virtualenv. |

## What your morning digest looks like

Run `hubbahubba` for the interactive card browser, or `hubbahubba show` for a static digest with problem-solver badges, `9/10` fit meters, and the exact file to inspect first:

![hubbahubba run output showing extracted problems and interests, ranked trending repo cards, and outbound query audit](docs/screenshots/digest.png)

## Inspect every query before anything leaves your machine

Run `hubbahubba run --dry-run` to preview your extracted profile, every sanitized GitHub query, and every draft the firewall blocked - with zero network calls:

![hubbahubba run --dry-run showing accepted queries and two blocked by the privacy firewall](docs/screenshots/dry-run.png)

## Get started

Requires Python 3.10+, nightly logs from [STRML/autodream](https://github.com/STRML/autodream), and any configured agent CLI (`claude`, `omp`, `codex`, or a local model command).

```bash
git clone https://github.com/STRML/hubbahubba ~/git/oss/hubbahubba
cd ~/git/oss/hubbahubba
./install.sh --with-report-script    # symlinks ~/bin/hubbahubba, starter config, launchd job, autodream hook
hubbahubba run --dry-run             # preview queries without hitting GitHub
hubbahubba run --tui                 # fetch, rank, and open the card browser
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
