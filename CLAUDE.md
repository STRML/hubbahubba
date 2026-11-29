# CLAUDE.md — hubbahubba

## What it is
A zero-dependency Python 3 tool that reads nightly `cc-autodream` logs (`~/.claude/autodream/findings/`, `threads.jsonl`, and `~/.claude/dreams/`) and recommends trending GitHub repositories that address the user's observed problems and active interests.

## Hard privacy invariant
- **NEVER read the user's real session logs or autodream logs from cloud-hosted agents.**
- **Every LLM call in `hubbahubba` MUST use `omp-vault` ONLY** (air-gapped local model). `hubbahubba/vault.py` enforces that the executable basename is `omp-vault` and refuses to fall back to `claude`, `omp`, `codex`, or any cloud provider.
- **Outbound network calls (`hubbahubba/github.py`) NEVER receive raw autodream data.** Only queries cleared by `hubbahubba/sanitize.py` (which blocks file paths, emails, URLs, internal hostnames, secrets, hashes, qualifiers, usernames, and private local project slugs) leave the machine.
- **No private data in `argv`.** Prompts are written to `0600` files inside a `0700` temp directory and passed to `omp-vault` via `@<prompt_file>` with `--no-session --no-tools --no-extensions --no-skills --no-rules --no-context-files --no-title`.

## Architecture
1. `hubbahubba/autodream.py` — read-only collector for `cc-autodream` artifacts (excludes `trig-*` eval sandboxes, noise-gated stubs, and nested worker noise).
2. `hubbahubba/vault.py` & `hubbahubba/prompts.py` — `omp-vault` runner with `<think>`/fence stripping and 1-shot JSON repair retry.
3. `hubbahubba/sanitize.py` — outbound GitHub query privacy firewall.
4. `hubbahubba/github.py` — concurrent (`ThreadPoolExecutor`) GitHub Trending HTML parser + GitHub Search API (`gh api` or HTTPS REST) + README excerpt enrichment.
5. `hubbahubba/state.py` — atomic (`os.replace`, `0600`) ledgers for `seen.jsonl` cooldowns, `dismissed.jsonl`, and `saved.jsonl`.
6. `hubbahubba/pipeline.py`, `hubbahubba/render.py`, `hubbahubba/cli.py` — staged orchestration, anti-hallucination candidate verification, Markdown/JSON output, and `cc-autodream` `report-script` integration.

## Test it
All tests run completely offline against synthetic autodream fixtures and `tests/mock_vault.py`:

```bash
python3 -m unittest discover -s tests -v
```
