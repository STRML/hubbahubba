# Configuration and agent engines

Settings live in `~/.claude/hubbahubba/config` as plain `KEY=value` lines (see [`example/config.example`](../example/config.example)). Exported environment variables win over the file.

## Configurable agent invocation

Pick a built-in preset or point `hubbahubba` at any command that prints JSON on stdout:

| Preset / setting | How hubbahubba invokes it |
|---|---|
| `HUBBAHUBBA_ENGINE=claude` (default) | `claude --print --no-session-persistence --tools "" --disable-slash-commands --strict-mcp-config --settings '{"disableAllHooks":true}'` with prompt on stdin |
| `HUBBAHUBBA_ENGINE=omp` | `omp -p --no-session --no-tools --no-extensions --no-skills --no-rules --no-context-files --no-title --mode text` with `@<prompt_file>` |
| `HUBBAHUBBA_ENGINE=codex` | `codex exec --skip-git-repo-check --sandbox read-only -` with prompt on stdin |
| `HUBBAHUBBA_AGENT_CMD="..."` | Any command template (split with `shlex`, no shell eval). Include `{prompt_file}` to pass a `0600` prompt file path, or omit it to send the prompt on stdin. Optional `{model}` placeholder |

To keep autodream logs completely off cloud APIs, point `HUBBAHUBBA_AGENT_CMD` (or `HUBBAHUBBA_AGENT_BIN` + `HUBBAHUBBA_ENGINE=omp`) at a local model wrapper. You can also split models across stages with `HUBBAHUBBA_EXTRACT_MODEL` and `HUBBAHUBBA_RANK_MODEL`.

## Integration with autodream

`hubbahubba report-script` reads the latest cached JSON digest in milliseconds (zero network, zero model calls) and prints a compact Markdown list for `~/.claude/autodream/report-scripts.conf`:

```text
hubbahubba ~/bin/hubbahubba report-script
```

Or pass `--with-report-script` when running `./install.sh` to wire it up automatically.

## Environment variables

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
| `HUBBAHUBBA_STALE_DAYS` | `1` | Days before `hubbahubba` prompts to refresh a stale digest (`0` disables age check) |
| `HUBBAHUBBA_HN` | `1` | Include Show HN GitHub launches (Algolia HN API) |
| `HUBBAHUBBA_EXCLUDE_STARRED` | `1` | Auto-exclude repos you already starred on GitHub |
| `HUBBAHUBBA_FILTER_SLOP` | `1` | Filter out pure-Markdown awesome-lists and prompt-only repos |
| `HUBBAHUBBA_GIT_ROOTS` | unset | Colon- or comma-separated directories of local git repos (standalone or merged with autodream) |
| `HUBBAHUBBA_FROM_SESSIONS` | `0` | Read recent human prompts directly from local Claude Code, OMP, and Codex JSONL session logs |
| `HUBBAHUBBA_SESSION_ROOTS` | auto-detected (`~/.claude/projects`, `~/.omp/agent/sessions`, `~/.codex/sessions`) | Colon- or comma-separated session log directories when `HUBBAHUBBA_FROM_SESSIONS=1` |
| `HUBBAHUBBA_WATCH_REPOS` | unset | Extra `owner/repo` entries checked by Release Radar (saved repos are always checked) |
| `HUBBAHUBBA_IGNORE_OWNERS` | unset | Comma-separated GitHub owners to exclude |
| `HUBBAHUBBA_IGNORE_REPOS` | unset | Comma-separated `owner/repo` entries to exclude |
| `HUBBAHUBBA_BLOCK_TERMS` | unset | Comma-separated private terms always blocked from outbound queries |
