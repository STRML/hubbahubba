"""Command-line interface for hubbahubba."""

from __future__ import annotations

import argparse
from datetime import date, timedelta
import json
from pathlib import Path
import subprocess
import sys

from . import __version__
from .config import Config, load_config
from .engine import EngineError, KNOWN_ENGINES, resolve_engine
from .pipeline import (
    PipelineError,
    check_digest_freshness,
    run_pipeline,
    stage_extract,
    stage_fetch,
    stage_rank,
)
from .render import render_digest_markdown, render_report_script_summary
from .state import StateStore, write_json_atomic
from .tty import (
    StageProgress,
    Style,
    render_digest_rich,
    render_dry_run_rich,
    render_saved_rich,
    render_status_rich,
    should_use_rich,
)
from .tui import run_tui


def _parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise SystemExit(f"Invalid --date {raw!r}: expected YYYY-MM-DD") from exc


def _latest_digest_path(digests_dir: Path, ext: str = ".json") -> Path | None:
    if not digests_dir.is_dir():
        return None
    matches = sorted(digests_dir.glob(f"????-??-??{ext}"), reverse=True)
    return matches[0] if matches else None


def _engine_overrides(args: argparse.Namespace) -> dict[str, object]:
    overrides: dict[str, object] = {}
    if getattr(args, "engine", None):
        overrides["engine"] = args.engine
    if getattr(args, "model", None):
        overrides["model"] = args.model
    if getattr(args, "agent_cmd", None):
        overrides["agent_cmd"] = args.agent_cmd
    return overrides


def _source_overrides(args: argparse.Namespace) -> dict[str, object]:
    overrides: dict[str, object] = {}
    git_dirs = getattr(args, "from_git", None)
    if git_dirs:
        overrides["git_roots"] = tuple(Path(d).expanduser() for d in git_dirs)
    if getattr(args, "no_hn", False):
        overrides["use_hn"] = False
    if getattr(args, "no_exclude_starred", False):
        overrides["exclude_starred"] = False
    if getattr(args, "allow_slop", False):
        overrides["filter_slop"] = False
    return overrides


def _cmd_run(args: argparse.Namespace) -> int:
    overrides: dict[str, object] = {
        "lookback_days": args.days,
        "top_n": args.top,
        "trending_since": args.since,
        "fetch_readmes": False if args.no_readme else None,
        **_engine_overrides(args),
        **_source_overrides(args),
    }
    config = load_config(overrides=overrides)
    as_of = _parse_date(args.date)
    use_rich = should_use_rich(sys.stdout, plain=args.plain, force_color=args.color)
    progress = StageProgress(sys.stderr, enabled=False if args.json else None)

    result = run_pipeline(
        config,
        as_of=as_of,
        dry_run=args.dry_run,
        force=args.force,
        on_progress=None if args.json else progress.note,
        stage_ctx=None if args.json else progress.stage,
    )

    if args.dry_run:
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        elif use_rich:
            print(render_dry_run_rich(result, color=True), end="")
        else:
            print(f"# HubbaHubba dry-run ({result['date']}) — no network calls made\n")
            print("## Sanitized outbound GitHub queries")
            for q in result.get("queries_sent") or []:
                lang = f" (language:{q['language']})" if q.get("language") else ""
                print(f"- {q['query']}{lang}")
            rejected = result.get("queries_rejected") or []
            if rejected:
                print(f"\n## Rejected by privacy firewall ({len(rejected)})")
                for rej in rejected:
                    print(f"- {rej['raw']!r} -> {rej['reason']}")
        return 0

    if args.print_queries and not args.json:
        for q in result.get("queries_sent") or []:
            progress.note(f"Query: {q['query']}")

    if args.json:
        payload = {k: v for k, v in result.items() if k != "markdown"}
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    elif args.tui and sys.stdout.isatty():
        return run_tui(config, target_date=str(result.get("date") or ""), no_anim=args.no_anim)
    elif use_rich:
        print(render_digest_rich(result, color=True), end="")
    else:
        print(result.get("markdown") or "", end="")

    if args.open and config.open_cmd:
        md_path = config.digests_dir / f"{result['date']}.md"
        subprocess.run(["/bin/sh", "-c", f'{config.open_cmd} "$1"', "_", str(md_path)], check=False)

    return 0


def _cmd_extract(args: argparse.Namespace) -> int:
    config = load_config(
        overrides={"lookback_days": args.days, **_engine_overrides(args), **_source_overrides(args)}
    )
    bundle = stage_extract(config, as_of=_parse_date(args.date), save_artifact=args.out is None)
    if args.out:
        write_json_atomic(Path(args.out), bundle)
    print(json.dumps(bundle, indent=2, ensure_ascii=False))
    return 0


def _cmd_fetch(args: argparse.Namespace) -> int:
    config = load_config(
        overrides={
            "trending_since": args.since,
            "fetch_readmes": False if args.no_readme else None,
            **_source_overrides(args),
        }
    )
    profile_path = Path(args.profile)
    if not profile_path.is_file():
        raise SystemExit(f"Profile file not found: {profile_path}")
    profile_bundle = json.loads(profile_path.read_text(encoding="utf-8"))
    bundle = stage_fetch(
        config,
        profile_bundle,
        as_of=_parse_date(args.date),
        save_artifact=args.out is None,
    )
    if args.out:
        write_json_atomic(Path(args.out), bundle)
    print(json.dumps(bundle, indent=2, ensure_ascii=False))
    return 0


def _cmd_rank(args: argparse.Namespace) -> int:
    config = load_config(overrides={"top_n": args.top, **_engine_overrides(args)})
    profile_bundle = json.loads(Path(args.profile).read_text(encoding="utf-8"))
    candidates_bundle = json.loads(Path(args.candidates).read_text(encoding="utf-8"))
    digest = stage_rank(
        config,
        profile_bundle,
        candidates_bundle,
        as_of=_parse_date(args.date),
        record_seen=not args.no_record_seen,
        save_artifact=True,
    )
    use_rich = should_use_rich(sys.stdout, plain=args.plain, force_color=args.color)
    if args.json:
        payload = {k: v for k, v in digest.items() if k != "markdown"}
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    elif use_rich:
        print(render_digest_rich(digest, color=True), end="")
    else:
        print(digest.get("markdown") or "", end="")
    return 0


def _maybe_refresh_before_browse(
    config: Config,
    *,
    target_date: str | None,
    force_refresh: bool,
    no_prompt: bool,
) -> str | None:
    """Prompt or refresh when launching browse if results are missing, stale, or from an older release."""
    if target_date and not force_refresh:
        return target_date

    latest_path = _latest_digest_path(config.digests_dir, ext=".json")
    should_run = force_refresh
    reason = ""

    if not should_run and not no_prompt and sys.stdin.isatty() and sys.stdout.isatty():
        if latest_path is None:
            reason = "No digest found yet."
            prompt = f"{reason} Run hubbahubba now? [Y/n] "
            default_yes = True
        else:
            try:
                latest_data = json.loads(latest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                latest_data = {}
            stale = check_digest_freshness(latest_data, stale_days=config.stale_days)
            if stale:
                reason = f"Latest digest ({latest_path.stem}) is {stale}."
                prompt = f"{reason} Refresh now? [y/N] "
                default_yes = False
            else:
                prompt = ""
                default_yes = False

        if prompt:
            s = Style(enabled=should_use_rich(sys.stderr))
            try:
                sys.stderr.write(f"{s.bold_yellow('▸')} {prompt}")
                sys.stderr.flush()
                answer = sys.stdin.readline().strip().lower()
            except (EOFError, KeyboardInterrupt):
                answer = "n"
            should_run = (answer in ("", "y", "yes")) if default_yes else (answer in ("y", "yes"))

    if should_run:
        progress = StageProgress(sys.stderr)
        result = run_pipeline(
            config,
            force=True,
            on_progress=progress.note,
            stage_ctx=progress.stage,
        )
        return str(result.get("date") or "") or target_date
    return target_date


def _cmd_browse(args: argparse.Namespace) -> int:
    config = load_config()
    target_date = _maybe_refresh_before_browse(
        config,
        target_date=args.date,
        force_refresh=args.refresh,
        no_prompt=args.no_prompt,
    )
    return run_tui(config, target_date=target_date, no_anim=args.no_anim)


def _cmd_show(args: argparse.Namespace) -> int:
    config = load_config()
    if args.tui:
        return run_tui(config, target_date=args.date, no_anim=args.no_anim)
    use_rich = should_use_rich(sys.stdout, plain=args.plain, force_color=args.color)

    if args.json:
        target = (
            config.digests_dir / f"{args.date}.json"
            if args.date
            else _latest_digest_path(config.digests_dir, ext=".json")
        )
        if not target or not target.is_file():
            raise SystemExit(f"No digest found in {config.digests_dir}")
        print(target.read_text(encoding="utf-8"), end="")
        return 0

    if use_rich:
        json_target = (
            config.digests_dir / f"{args.date}.json"
            if args.date
            else _latest_digest_path(config.digests_dir, ext=".json")
        )
        if json_target and json_target.is_file():
            digest = json.loads(json_target.read_text(encoding="utf-8"))
            print(render_digest_rich(digest, color=True), end="")
            return 0

    md_target = (
        config.digests_dir / f"{args.date}.md"
        if args.date
        else _latest_digest_path(config.digests_dir, ext=".md")
    )
    if md_target and md_target.is_file():
        print(md_target.read_text(encoding="utf-8"), end="")
        return 0
    json_fallback = (
        config.digests_dir / f"{args.date}.json"
        if args.date
        else _latest_digest_path(config.digests_dir, ext=".json")
    )
    if json_fallback and json_fallback.is_file():
        digest = json.loads(json_fallback.read_text(encoding="utf-8"))
        print(render_digest_markdown(digest), end="")
        return 0
    raise SystemExit(f"No digest found in {config.digests_dir}")


def _cmd_dismiss(args: argparse.Namespace) -> int:
    config = load_config()
    StateStore(config.state_dir).dismiss(args.repo, reason=args.reason or "")
    s = Style(enabled=should_use_rich(sys.stdout))
    print(f"{s.yellow('✗')} Dismissed {s.bold(args.repo)}")
    return 0


def _cmd_save(args: argparse.Namespace) -> int:
    config = load_config()
    StateStore(config.state_dir).save_repo(args.repo, note=args.note or "")
    s = Style(enabled=should_use_rich(sys.stdout))
    print(f"{s.bold_yellow('★')} Saved {s.bold_cyan(args.repo)}")
    return 0


def _cmd_saved(args: argparse.Namespace) -> int:
    config = load_config()
    rows = StateStore(config.state_dir).load_saved()
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    if should_use_rich(sys.stdout, plain=args.plain, force_color=args.color):
        print(render_saved_rich(rows, color=True), end="")
        return 0
    if not rows:
        print("No saved repositories yet.")
        return 0
    for row in rows:
        note = f" — {row['note']}" if row.get("note") else ""
        print(f"- {row['full_name']} (saved {row.get('date', '?')}){note}")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    config = load_config(overrides=_engine_overrides(args))
    try:
        spec = resolve_engine(config)
        engine_ok = True
        engine_err = ""
        engine_label = spec.label
        engine_exe = spec.executable
    except EngineError as exc:
        engine_ok = False
        engine_err = str(exc)
        engine_label = config.engine
        engine_exe = str(config.agent_bin or config.agent_cmd or config.engine)

    latest = _latest_digest_path(config.digests_dir, ext=".md")
    counts = StateStore(config.state_dir).counts()
    info = {
        "version": __version__,
        "autodream_dir": str(config.autodream_dir),
        "autodream_dir_exists": config.autodream_dir.is_dir(),
        "dreams_dir": str(config.dreams_dir),
        "dreams_dir_exists": config.dreams_dir.is_dir(),
        "data_dir": str(config.data_dir),
        "engine": config.engine,
        "engine_label": engine_label,
        "engine_executable": engine_exe,
        "engine_ok": engine_ok,
        "engine_error": engine_err,
        "latest_digest": str(latest) if latest else None,
        "state": counts,
    }
    if args.json:
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return 0
    if should_use_rich(sys.stdout, plain=args.plain, force_color=args.color):
        print(render_status_rich(info, color=True), end="")
        return 0 if engine_ok else 1

    print(f"hubbahubba {__version__}")
    print(f"  autodream dir : {config.autodream_dir} ({'ok' if info['autodream_dir_exists'] else 'missing'})")
    print(f"  dreams dir    : {config.dreams_dir} ({'ok' if info['dreams_dir_exists'] else 'missing'})")
    print(f"  data dir      : {config.data_dir}")
    print(f"  agent engine  : {engine_label} ({engine_exe}) ({'ok' if engine_ok else 'ERROR: ' + engine_err})")
    print(f"  latest digest : {info['latest_digest'] or 'none'}")
    print(
        f"  state         : {counts['seen_unique']} seen, "
        f"{counts['dismissed']} dismissed, {counts['saved']} saved"
    )
    return 0 if engine_ok else 1


def _cmd_report_script(args: argparse.Namespace) -> int:
    """Fast, offline stdout output for cc-autodream's report-scripts.conf."""
    config = load_config()
    latest = _latest_digest_path(config.digests_dir, ext=".json")
    if not latest or not latest.is_file():
        print("No hubbahubba digest available yet.")
        return 0
    try:
        digest = json.loads(latest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print(f"Could not read hubbahubba digest: {latest}")
        return 0

    digest_date = str(digest.get("date") or latest.stem)
    if args.max_age_days is not None:
        try:
            parsed = date.fromisoformat(digest_date)
            cutoff = date.today() - timedelta(days=args.max_age_days)
            if parsed < cutoff:
                print(
                    f"Latest hubbahubba digest is from {digest_date} "
                    f"(older than {args.max_age_days}d); run `hubbahubba run` to refresh."
                )
                return 0
        except ValueError:
            pass

    print(render_report_script_summary(digest, max_items=args.top), end="")
    return 0


def _add_engine_args(subparser: argparse.ArgumentParser) -> None:
    subparser.add_argument(
        "--engine",
        choices=KNOWN_ENGINES,
        help="Agent harness preset (claude, omp, codex, command)",
    )
    subparser.add_argument("--model", help="Model ID passed to the configured harness")
    subparser.add_argument(
        "--agent-cmd",
        help="Custom command template (use {prompt_file} or read prompt from stdin)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hubbahubba",
        description="Suggest trending GitHub repositories from nightly autodream logs.",
    )
    parser.add_argument("--version", action="version", version=f"hubbahubba {__version__}")
    sub = parser.add_subparsers(dest="command", required=False)

    p_browse = sub.add_parser(
        "browse",
        aliases=["tui"],
        help="Launch the interactive animated card TUI to browse digests",
    )
    p_browse.add_argument("date", nargs="?", help="Optional digest date (YYYY-MM-DD)")
    p_browse.add_argument("--refresh", action="store_true", help="Refresh today's digest before opening the TUI")
    p_browse.add_argument("--no-prompt", action="store_true", help="Do not prompt to refresh stale/older digests")
    p_browse.add_argument("--no-anim", action="store_true", help="Disable slide and shimmer animations")
    p_browse.set_defaults(func=_cmd_browse)

    p_run = sub.add_parser("run", help="Run the full pipeline (extract -> fetch -> rank -> digest)")
    p_run.add_argument("--days", type=int, help="Trailing autodream days to analyze")
    p_run.add_argument("--top", type=int, help="Max repositories to recommend")
    p_run.add_argument("--since", choices=("daily", "weekly", "monthly"), help="GitHub Trending window")
    p_run.add_argument("--date", help="Override run date (YYYY-MM-DD)")
    p_run.add_argument(
        "--from-git",
        action="append",
        metavar="DIR",
        help="Scan local git repositories under DIR (works standalone without autodream; repeatable)",
    )
    _add_engine_args(p_run)
    p_run.add_argument("--dry-run", action="store_true", help="Extract & sanitize queries only; no network calls")
    p_run.add_argument("--print-queries", action="store_true", help="Print sanitized outbound queries to stderr")
    p_run.add_argument("--force", action="store_true", help="Rebuild even if today's digest exists")
    p_run.add_argument("--no-readme", action="store_true", help="Skip README excerpt fetches")
    p_run.add_argument("--no-hn", action="store_true", help="Skip Show HN discovery")
    p_run.add_argument("--no-exclude-starred", action="store_true", help="Do not auto-exclude repos you already starred on GitHub")
    p_run.add_argument("--allow-slop", action="store_true", help="Keep curated awesome-lists and prompt-only repos")
    p_run.add_argument("--json", action="store_true", help="Print JSON output instead of formatted digest")
    p_run.add_argument("--plain", "--markdown", dest="plain", action="store_true", help="Emit plain Markdown without ANSI colors")
    p_run.add_argument("--color", action="store_true", help="Force rich ANSI terminal output even when piped")
    p_run.add_argument("--tui", action="store_true", help="Open the interactive card TUI after the run finishes")
    p_run.add_argument("--no-anim", action="store_true", help="Disable TUI animations (with --tui)")
    p_run.add_argument("--open", action="store_true", help="Open generated digest via HUBBAHUBBA_OPEN")
    p_run.set_defaults(func=_cmd_run)

    p_ext = sub.add_parser("extract", help="Stage 1+2: extract profile & sanitized queries via configured agent")
    p_ext.add_argument("--days", type=int, help="Trailing days to analyze")
    p_ext.add_argument("--date", help="Override run date (YYYY-MM-DD)")
    p_ext.add_argument(
        "--from-git",
        action="append",
        metavar="DIR",
        help="Scan local git repositories under DIR (repeatable)",
    )
    _add_engine_args(p_ext)
    p_ext.add_argument("--out", help="Write profile JSON to path")
    p_ext.set_defaults(func=_cmd_extract)

    p_fetch = sub.add_parser("fetch", help="Stage 3: fetch trending & rising GitHub + Show HN candidates")
    p_fetch.add_argument("--profile", required=True, help="Path to profile JSON from extract")
    p_fetch.add_argument("--since", choices=("daily", "weekly", "monthly"), help="GitHub Trending window")
    p_fetch.add_argument("--date", help="Override run date (YYYY-MM-DD)")
    p_fetch.add_argument("--no-readme", action="store_true", help="Skip README excerpt fetches")
    p_fetch.add_argument("--no-hn", action="store_true", help="Skip Show HN discovery")
    p_fetch.add_argument("--no-exclude-starred", action="store_true", help="Do not exclude GitHub stars")
    p_fetch.add_argument("--allow-slop", action="store_true", help="Keep awesome-lists / prompt-only repos")
    p_fetch.add_argument("--out", help="Write candidates JSON to path")
    p_fetch.set_defaults(func=_cmd_fetch)

    p_rank = sub.add_parser("rank", help="Stage 4+5: rank candidates via configured agent and render digest")
    p_rank.add_argument("--profile", required=True, help="Path to profile JSON from extract")
    p_rank.add_argument("--candidates", required=True, help="Path to candidates JSON from fetch")
    p_rank.add_argument("--top", type=int, help="Max repositories to recommend")
    p_rank.add_argument("--date", help="Override run date (YYYY-MM-DD)")
    _add_engine_args(p_rank)
    p_rank.add_argument("--no-record-seen", action="store_true", help="Do not update seen cooldown ledger")
    p_rank.add_argument("--json", action="store_true", help="Print JSON output instead of formatted digest")
    p_rank.add_argument("--plain", "--markdown", dest="plain", action="store_true", help="Emit plain Markdown without ANSI colors")
    p_rank.add_argument("--color", action="store_true", help="Force rich ANSI terminal output even when piped")
    p_rank.set_defaults(func=_cmd_rank)

    p_show = sub.add_parser("show", help="Show the latest or a specific date's digest")
    p_show.add_argument("date", nargs="?", help="Optional YYYY-MM-DD")
    p_show.add_argument("--json", action="store_true", help="Show raw JSON instead of formatted digest")
    p_show.add_argument("--plain", "--markdown", dest="plain", action="store_true", help="Show plain Markdown without ANSI colors")
    p_show.add_argument("--color", action="store_true", help="Force rich ANSI terminal output even when piped")
    p_show.add_argument("--tui", "-i", action="store_true", help="Open the interactive card TUI")
    p_show.add_argument("--no-anim", action="store_true", help="Disable TUI animations (with --tui)")
    p_show.set_defaults(func=_cmd_show)

    p_dis = sub.add_parser("dismiss", help="Permanently hide a repository from future suggestions")
    p_dis.add_argument("repo", help="owner/repo")
    p_dis.add_argument("--reason", default="", help="Optional note")
    p_dis.set_defaults(func=_cmd_dismiss)

    p_save = sub.add_parser("save", help="Bookmark a suggested repository")
    p_save.add_argument("repo", help="owner/repo")
    p_save.add_argument("--note", default="", help="Optional note")
    p_save.set_defaults(func=_cmd_save)

    p_saved = sub.add_parser("saved", help="List bookmarked repositories")
    p_saved.add_argument("--json", action="store_true")
    p_saved.add_argument("--plain", action="store_true", help="Plain text output without ANSI colors")
    p_saved.add_argument("--color", action="store_true", help="Force rich ANSI output")
    p_saved.set_defaults(func=_cmd_saved)

    p_status = sub.add_parser("status", help="Show environment, agent engine, and state status")
    _add_engine_args(p_status)
    p_status.add_argument("--json", action="store_true")
    p_status.add_argument("--plain", action="store_true", help="Plain text output without ANSI colors")
    p_status.add_argument("--color", action="store_true", help="Force rich ANSI output")
    p_status.set_defaults(func=_cmd_status)

    p_rs = sub.add_parser("report-script", help="Emit compact digest summary for autodream report-scripts.conf")
    p_rs.add_argument("--max-age-days", type=int, default=3, help="Warn if latest digest is older than N days")
    p_rs.add_argument("--top", type=int, default=5, help="Max repos to include")
    p_rs.set_defaults(func=_cmd_report_script)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        config = load_config()
        if sys.stdin.isatty() and sys.stdout.isatty():
            target = _maybe_refresh_before_browse(
                config,
                target_date=None,
                force_refresh=False,
                no_prompt=False,
            )
            if _latest_digest_path(config.digests_dir, ext=".json"):
                return run_tui(config, target_date=target)
        parser.print_help()
        return 0
    try:
        return int(args.func(args))
    except (EngineError, PipelineError, ValueError) as exc:
        print(f"hubbahubba: error: {exc}", file=sys.stderr)
        return 1
