# CLAUDE.md — hubbahubba

## What it is
A zero-dependency Python 3 tool that reads nightly `autodream` logs (`~/.claude/autodream/findings/`, `threads.jsonl`, and `~/.claude/dreams/`) and recommends trending GitHub repositories that address observed problems and active interests.

## Key invariants
- **Configurable headless agent invocation.** `hubbahubba/engine.py` supports built-in presets (`claude`, `omp`, `codex`) and arbitrary custom command templates via `HUBBAHUBBA_AGENT_CMD` (`{prompt_file}` or stdin), with optional `HUBBAHUBBA_MODEL`, `HUBBAHUBBA_EXTRACT_MODEL`, `HUBBAHUBBA_RANK_MODEL`, `HUBBAHUBBA_AGENT_BIN`, and `HUBBAHUBBA_AGENT_ARGS`.
- **No private data in `argv`, no session self-pollution.** Prompts are passed via stdin or a `0600` temp file in a `0700` dir (deleted on exit), with tool/session/hook persistence disabled on the built-in presets.
- **Outbound network calls (`hubbahubba/github.py`) never receive raw autodream data.** Only queries cleared by `hubbahubba/sanitize.py` (blocking paths, emails, URLs, internal hostnames, IPs, secrets, hashes, qualifiers, `$USER`, compound local repo slugs, and `HUBBAHUBBA_BLOCK_TERMS`) leave the machine.

## Architecture
1. `hubbahubba/autodream.py` — read-only collector for autodream artifacts (excludes `trig-*` eval sandboxes, noise-gated stubs, and nested worker noise).
2. `hubbahubba/engine.py` & `hubbahubba/prompts.py` — configurable agent runner with `<think>`/fence stripping and 1-shot JSON repair retry.
3. `hubbahubba/sanitize.py` — outbound GitHub query privacy firewall.
4. `hubbahubba/github.py` — concurrent (`ThreadPoolExecutor`) GitHub Trending HTML parser + GitHub Search API (`gh api` or HTTPS REST) + README excerpt enrichment.
5. `hubbahubba/state.py` — atomic (`os.replace`, `0600`) ledgers for `seen.jsonl` cooldowns, `dismissed.jsonl`, and `saved.jsonl`.
6. `hubbahubba/pipeline.py`, `hubbahubba/render.py`, `hubbahubba/tty.py`, `hubbahubba/cli.py` — staged orchestration, anti-hallucination candidate verification, rich ANSI/OSC 8 terminal rendering + Markdown output, and `autodream` `report-script` integration.

## Test it
All tests run completely offline against synthetic autodream fixtures and `tests/mock_agent.py`:

```bash
python3 -m unittest discover -s tests -v
```
