"""Rich, zero-dependency terminal rendering for hubbahubba.

Provides ANSI colors, OSC 8 clickable links, aligned Unicode cards, wrapped
indented prose, fit-score meters, inline code highlighting, and a lightweight
stderr spinner when running interactively in a TTY.
"""

from __future__ import annotations

from contextlib import contextmanager
import os
import re
import shutil
import sys
import textwrap
import threading
import time
from typing import Iterator, TextIO

CSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
OSC8_RE = re.compile(r"\x1b\]8;;[^\x1b]*\x1b\\")
INLINE_CODE_RE = re.compile(r"`([^`]+)`")

SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")


def should_use_rich(stream: TextIO | None = None, *, plain: bool = False, force_color: bool = False) -> bool:
    if plain:
        return False
    if force_color:
        return True
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR") or os.environ.get("CLICOLOR_FORCE"):
        return True
    target = stream or sys.stdout
    try:
        return bool(target.isatty())
    except Exception:
        return False


def terminal_width(default: int = 92, *, min_width: int = 64, max_width: int = 104) -> int:
    cols = shutil.get_terminal_size(fallback=(default, 24)).columns
    return max(min_width, min(cols, max_width))


def strip_ansi(text: str) -> str:
    without_osc = OSC8_RE.sub("", text)
    return CSI_RE.sub("", without_osc)


def visible_len(text: str) -> int:
    return len(strip_ansi(text))


class Style:
    """Minimal semantic ANSI palette readable on both dark and light themes."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled

    def wrap(self, text: str, *codes: str) -> str:
        if not self.enabled or not codes or not text:
            return text
        return f"\x1b[{';'.join(codes)}m{text}\x1b[0m"

    def bold(self, text: str) -> str:
        return self.wrap(text, "1")

    def dim(self, text: str) -> str:
        return self.wrap(text, "2")

    def italic(self, text: str) -> str:
        return self.wrap(text, "3")

    def cyan(self, text: str) -> str:
        return self.wrap(text, "36")

    def bold_cyan(self, text: str) -> str:
        return self.wrap(text, "1", "36")

    def green(self, text: str) -> str:
        return self.wrap(text, "32")

    def bold_green(self, text: str) -> str:
        return self.wrap(text, "1", "32")

    def yellow(self, text: str) -> str:
        return self.wrap(text, "33")

    def bold_yellow(self, text: str) -> str:
        return self.wrap(text, "1", "33")

    def red(self, text: str) -> str:
        return self.wrap(text, "31")

    def bold_red(self, text: str) -> str:
        return self.wrap(text, "1", "31")

    def blue(self, text: str) -> str:
        return self.wrap(text, "34")

    def bold_blue(self, text: str) -> str:
        return self.wrap(text, "1", "34")

    def magenta(self, text: str) -> str:
        return self.wrap(text, "35")

    def bold_magenta(self, text: str) -> str:
        return self.wrap(text, "1", "35")

    def pill(self, text: str, fg: str, bg: str) -> str:
        if not self.enabled:
            return f"[{text}]"
        return f"\x1b[1;{fg};{bg}m {text} \x1b[0m"

    def link(self, label: str, url: str) -> str:
        if not self.enabled or not url:
            return label
        return f"\x1b]8;;{url}\x1b\\{label}\x1b]8;;\x1b\\"

    def inline_code(self, text: str) -> str:
        if not self.enabled:
            return text
        return INLINE_CODE_RE.sub(lambda m: self.cyan(m.group(1)), text)


def _pad_right(text: str, width: int) -> str:
    gap = width - visible_len(text)
    return text + (" " * gap if gap > 0 else "")


def _split_rows(left: str, right: str, inner_width: int) -> list[str]:
    left_w = visible_len(left)
    right_w = visible_len(right)
    if right_w == 0:
        return [left]
    gap = inner_width - left_w - right_w
    if gap >= 2:
        return [f"{left}{' ' * gap}{right}"]
    return [left, f"{' ' * max(0, inner_width - right_w)}{right}"]


def _join_wrapped_meta(parts: list[str], sep: str, inner_width: int) -> list[str]:
    if not parts:
        return []
    lines: list[str] = []
    current = parts[0]
    for part in parts[1:]:
        candidate = f"{current}{sep}{part}"
        if visible_len(candidate) <= inner_width:
            current = candidate
        else:
            lines.append(current)
            current = part
    lines.append(current)
    return lines


def _wrap_paragraphs(text: str, width: int, indent: str, style: Style) -> list[str]:
    clean = re.sub(r"\s+", " ", text).strip()
    if not clean:
        return []
    raw_lines = textwrap.wrap(
        clean,
        width=max(24, width - visible_len(indent)),
        break_long_words=False,
        break_on_hyphens=False,
    )
    return [f"{indent}{style.inline_code(line)}" for line in raw_lines]


def _box_lines(title: str, rows: list[str], width: int, style: Style, border_color: str = "36") -> list[str]:
    inner = width - 4  # "│ " + content + " │"
    b = lambda ch: style.wrap(ch, border_color)

    title_piece = f" {title} " if title else ""
    title_w = visible_len(title_piece)
    top_fill = max(1, width - 3 - title_w)
    out = [f"{b('╭─')}{title_piece}{b('─' * top_fill + '╮')}"]

    for row in rows:
        if row == "---":
            out.append(f"{b('├')}{b('─' * (width - 2))}{b('┤')}")
            continue
        if visible_len(row) > inner:
            # Overflow gracefully without breaking borders
            out.append(f"{b('│')} {row} {b('│')}")
        else:
            out.append(f"{b('│')} {_pad_right(row, inner)} {b('│')}")

    out.append(f"{b('╰' + '─' * (width - 2) + '╯')}")
    return out


def _section_header(title: str, subtitle: str, width: int, style: Style) -> str:
    label = style.bold(title.upper())
    sub = f" {style.dim(subtitle)}" if subtitle else ""
    prefix = f"{style.cyan('▸')} {label}{sub} "
    fill = max(3, width - visible_len(prefix))
    return f"{prefix}{style.dim('─' * fill)}"


def _fit_meter(score: object, style: Style) -> str:
    if not isinstance(score, int) or score < 1:
        return ""
    clamped = min(score, 10)
    filled = "█" * clamped
    empty = "░" * (10 - clamped)
    if clamped >= 8:
        bar = style.green(filled) + style.dim(empty)
        num = style.bold_green(f"{clamped}/10")
    elif clamped >= 6:
        bar = style.yellow(filled) + style.dim(empty)
        num = style.bold_yellow(f"{clamped}/10")
    else:
        bar = style.dim(filled + empty)
        num = style.dim(f"{clamped}/10")
    return f"{bar} {num}"


def _bucket_badge(bucket: str, style: Style) -> str:
    if bucket == "problem_solver":
        return style.pill("PROBLEM SOLVER", "30", "42")
    if bucket == "interest_match":
        return style.pill("INTEREST MATCH", "30", "46")
    if bucket == "wildcard":
        return style.pill("WILDCARD", "30", "45")
    return style.pill("MATCH", "30", "47")


def _urgency_badge(level: str, style: Style) -> str:
    norm = level.lower()
    if norm in ("critical", "high"):
        return style.bold_red("HIGH")
    if norm == "medium":
        return style.bold_yellow("MED ")
    return style.dim("LOW ")


def _weight_dot(level: str, style: Style) -> str:
    norm = level.lower()
    if norm == "high":
        return style.bold_cyan("●")
    if norm == "medium":
        return style.cyan("◐")
    return style.dim("○")


def render_digest_rich(
    digest: dict[str, object],
    *,
    width: int | None = None,
    color: bool = True,
) -> str:
    w = width or terminal_width()
    s = Style(enabled=color)

    run_date = str(digest.get("date") or "unknown")
    corpus_meta = digest.get("corpus") if isinstance(digest.get("corpus"), dict) else {}
    profile = digest.get("profile") if isinstance(digest.get("profile"), dict) else {}
    recs = digest.get("recommendations") if isinstance(digest.get("recommendations"), list) else []
    queries = digest.get("queries_sent") if isinstance(digest.get("queries_sent"), list) else []
    rejected = digest.get("queries_rejected") if isinstance(digest.get("queries_rejected"), list) else []
    warnings = digest.get("warnings") if isinstance(digest.get("warnings"), list) else []
    overview = str(digest.get("overview") or "").strip()

    start = str(corpus_meta.get("start_date") or "?")
    end = str(corpus_meta.get("end_date") or "?")
    days = corpus_meta.get("days_found", 0)
    sessions = corpus_meta.get("sessions_scanned", 0)
    candidates_n = digest.get("candidates_evaluated", 0)
    inner = w - 4

    out: list[str] = [""]

    engine_label = str(digest.get("engine") or "agent")

    # Header card
    left1 = f"{s.dim('Window')}  {s.bold(start)} {s.dim('→')} {s.bold(end)} {s.dim(f'({days}d · {sessions} sessions)')}"
    right1 = f"{s.dim('Engine')}  {s.bold_green(engine_label)}"
    left2 = f"{s.dim('Repos')}   {s.bold(str(len(recs)))} picked {s.dim(f'from {candidates_n} candidates')}"
    priv_val = (
        s.green("✓ 0 blocked")
        if not rejected
        else s.yellow(f"⚑ {len(rejected)} blocked")
    )
    right2 = f"{s.dim('Privacy')} {priv_val}"

    header_title = f"{s.bold_cyan('HUBBAHUBBA')} {s.dim('·')} {s.bold(run_date)}"
    out.extend(
        _box_lines(
            header_title,
            _split_rows(left1, right1, inner) + _split_rows(left2, right2, inner),
            w,
            s,
            border_color="36",
        )
    )
    out.append("")

    # Warnings
    if warnings:
        out.append(_section_header("Warnings", f"({len(warnings)})", w, s))
        for warn in warnings:
            for line in _wrap_paragraphs(str(warn), w, f"  {s.yellow('▌')} ", s):
                out.append(line)
        out.append("")

    # Focus & Friction
    summary = str(profile.get("summary") or "").strip()
    problems = [p for p in (profile.get("problems") or []) if isinstance(p, dict)]
    interests = [i for i in (profile.get("interests") or []) if isinstance(i, dict)]

    if summary or problems or interests:
        out.append(_section_header("Focus & Friction", f"extracted via {engine_label}", w, s))
        out.append("")
        if summary:
            for line in _wrap_paragraphs(summary, w, f"  {s.dim('│')} ", s):
                out.append(line)
            out.append("")

        if problems:
            out.append(f"  {s.bold('Problems observed')}")
            for prob in problems:
                pid = str(prob.get("id") or "")
                title = str(prob.get("title") or "")
                detail = str(prob.get("detail") or "")
                urgency = str(prob.get("urgency") or "medium")
                status = str(prob.get("status") or "")
                badge = _urgency_badge(urgency, s)
                status_txt = f" {s.dim(f'[{status}]')}" if status else ""
                id_txt = f"{s.dim(pid)} " if pid else ""
                out.append(f"    {badge}  {id_txt}{s.bold(title)}{status_txt}")
                for line in _wrap_paragraphs(detail, w, "          ", s):
                    out.append(s.dim(line) if not color else line)
            out.append("")

        if interests:
            out.append(f"  {s.bold('Active interests')}")
            for interest in interests:
                iid = str(interest.get("id") or "")
                topic = str(interest.get("topic") or "")
                detail = str(interest.get("detail") or "")
                weight = str(interest.get("weight") or "medium")
                dot = _weight_dot(weight, s)
                id_txt = f"{s.dim(iid)} " if iid else ""
                out.append(f"    {dot} {id_txt}{s.bold(topic)}")
                for line in _wrap_paragraphs(detail, w, "      ", s):
                    out.append(line)
            out.append("")

    # Recommendations
    picks_label = "1 pick" if len(recs) == 1 else f"{len(recs)} picks"
    out.append(
        _section_header(
            "Recommended Trending GitHub Repositories",
            f"({picks_label})",
            w,
            s,
        )
    )
    out.append("")
    if overview:
        for line in _wrap_paragraphs(overview, w, "  ", s):
            out.append(line)
        out.append("")

    if not recs:
        out.append(f"  {s.dim('No strong matches cleared the bar in this run.')}")
        out.append("")
    else:
        for idx, rec in enumerate(recs, start=1):
            if not isinstance(rec, dict):
                continue
            full_name = str(rec.get("full_name") or "")
            url = str(rec.get("url") or f"https://github.com/{full_name}")
            bucket = str(rec.get("bucket") or "interest_match")
            fit = rec.get("fit_score")
            lang = str(rec.get("language") or "")
            stars = rec.get("stars")
            period = str(rec.get("stars_period_label") or "").strip()
            matched = [str(m) for m in (rec.get("matched_ids") or []) if isinstance(m, str) and m.strip()]
            desc = str(rec.get("description") or "").strip()
            why = str(rec.get("why_it_helps") or "").strip()
            try_next = str(rec.get("how_to_try") or "").strip()
            caveat = str(rec.get("caveat") or "").strip()

            border_col = {"problem_solver": "32", "interest_match": "36", "wildcard": "35"}.get(bucket, "36")
            linked_name = s.link(s.bold(full_name), url)
            title_left = f"{s.dim(f'#{idx}')} {linked_name}  {_bucket_badge(bucket, s)}"
            meter = _fit_meter(fit, s)

            # Meta line
            meta_parts: list[str] = []
            if lang:
                meta_parts.append(s.cyan(lang))
            if isinstance(stars, int) and stars > 0:
                meta_parts.append(s.bold_yellow(f"★ {stars:,}"))
            if period:
                meta_parts.append(s.green(f"▲ {period}"))
            hn_pts = rec.get("hn_points")
            if isinstance(hn_pts, int) and hn_pts > 0:
                hn_txt = f"▲ {hn_pts} pts HN"
                hn_url = str(rec.get("hn_url") or "")
                meta_parts.append(s.link(s.bold_yellow(hn_txt), hn_url) if hn_url else s.bold_yellow(hn_txt))
            if matched:
                meta_parts.append(s.dim("matches ") + " ".join(s.magenta(m) for m in matched))
            meta_line = f"  {s.dim('·')}  ".join(meta_parts)

            card_rows: list[str] = []
            card_rows.extend(_split_rows(title_left, meter, inner))
            if meta_parts:
                card_rows.extend(_join_wrapped_meta(meta_parts, f"  {s.dim('·')}  ", inner))
            card_rows.append("---")

            body_width = inner
            if desc:
                for line in textwrap.wrap(desc, width=max(24, body_width)):
                    card_rows.append(s.italic(s.dim(line)))
                card_rows.append("")

            if why:
                card_rows.append(s.bold("Why it helps"))
                for line in textwrap.wrap(re.sub(r"\s+", " ", why).strip(), width=max(24, body_width - 2)):
                    card_rows.append(f"  {s.inline_code(line)}")

            if try_next:
                if why:
                    card_rows.append("")
                card_rows.append(s.bold_cyan("Try / inspect"))
                for line in textwrap.wrap(re.sub(r"\s+", " ", try_next).strip(), width=max(24, body_width - 2)):
                    card_rows.append(f"  {s.inline_code(line)}")

            if caveat:
                card_rows.append("")
                card_rows.append(s.bold_yellow("Caveat"))
                for line in textwrap.wrap(re.sub(r"\s+", " ", caveat).strip(), width=max(24, body_width - 2)):
                    card_rows.append(f"  {s.dim(line)}")

            card_rows.append("")
            card_rows.append(s.dim(s.link(url, url)))

            out.extend(_box_lines("", card_rows, w, s, border_color=border_col))
            out.append("")

    releases = [r for r in (digest.get("releases") or []) if isinstance(r, dict)]
    if releases:
        out.append(_section_header("Release Radar", f"({len(releases)} recent)", w, s))
        out.append("")
        for rel in releases[:8]:
            rname = str(rel.get("full_name") or "")
            tag = str(rel.get("tag") or "")
            pub = str(rel.get("published_at") or "")
            rurl = str(rel.get("url") or "")
            rsum = str(rel.get("summary") or "").strip()
            out.append(
                f"  {s.bold_green('✦')} {s.link(s.bold_cyan(f'{rname} {tag}'), rurl)}  {s.dim(pub)}"
            )
            if rsum:
                for line in _wrap_paragraphs(rsum, w, "      ", s):
                    out.append(s.dim(line) if not color else line)
        out.append("")

    # Outbound privacy audit
    out.append(_section_header("Outbound GitHub Queries", "privacy audit", w, s))
    out.append("")
    if queries:
        for q in queries:
            if not isinstance(q, dict):
                continue
            qtext = str(q.get("query") or "")
            qlang = q.get("language")
            lang_badge = f"  {s.dim('[' + str(qlang) + ']')}" if qlang else ""
            out.append(f"  {s.green('✓')} {s.cyan(qtext)}{lang_badge}")
    else:
        out.append(f"  {s.dim('Trending pages only (no Search API queries sent).')}")
    if rejected:
        out.append(
            f"  {s.yellow('⚑')} {s.yellow(f'{len(rejected)} draft query/queries blocked by the privacy firewall.')}"
        )
    out.append("")

    # Footer
    out.append(s.dim("─" * w))
    out.append(
        f"  {s.dim('Save:')} {s.cyan('hubbahubba save owner/repo')}   "
        f"{s.dim('Hide:')} {s.cyan('hubbahubba dismiss owner/repo')}   "
        f"{s.dim('Raw MD:')} {s.cyan('hubbahubba show --plain')}"
    )
    out.append("")
    return "\n".join(out)


def render_dry_run_rich(
    result: dict[str, object],
    *,
    width: int | None = None,
    color: bool = True,
) -> str:
    w = width or terminal_width()
    s = Style(enabled=color)
    inner = w - 4

    run_date = str(result.get("date") or "unknown")
    corpus_meta = result.get("corpus") if isinstance(result.get("corpus"), dict) else {}
    profile = result.get("profile") if isinstance(result.get("profile"), dict) else {}
    queries = result.get("queries_sent") if isinstance(result.get("queries_sent"), list) else []
    rejected = result.get("queries_rejected") if isinstance(result.get("queries_rejected"), list) else []

    start = str(corpus_meta.get("start_date") or "?")
    end = str(corpus_meta.get("end_date") or "?")
    days = corpus_meta.get("days_found", 0)
    sessions = corpus_meta.get("sessions_scanned", 0)

    out: list[str] = [""]
    title = f"{s.bold_cyan('HUBBAHUBBA')} {s.dim('·')} {s.bold_yellow('DRY RUN')} {s.dim('·')} {s.bold(run_date)}"
    out.extend(
        _box_lines(
            title,
            _split_rows(
                f"{s.dim('Window')}  {s.bold(start)} {s.dim('→')} {s.bold(end)} {s.dim(f'({days}d · {sessions} sessions)')}",
                f"{s.dim('Network')} {s.bold_green('OFF (0 calls)')}",
                inner,
            ),
            w,
            s,
            border_color="33",
        )
    )
    out.append("")

    summary = str(profile.get("summary") or "").strip()
    problems = [p for p in (profile.get("problems") or []) if isinstance(p, dict)]
    interests = [i for i in (profile.get("interests") or []) if isinstance(i, dict)]
    engine_label = str(result.get("engine") or "agent")
    if summary or problems or interests:
        out.append(_section_header("Extracted Profile", f"via {engine_label}", w, s))
        out.append("")
        if summary:
            for line in _wrap_paragraphs(summary, w, f"  {s.dim('│')} ", s):
                out.append(line)
            out.append("")
        if problems:
            out.append(f"  {s.bold('Problems')} {s.dim(f'({len(problems)})')}")
            for prob in problems:
                badge = _urgency_badge(str(prob.get("urgency") or "medium"), s)
                out.append(f"    {badge}  {s.bold(str(prob.get('title') or ''))}")
            out.append("")
        if interests:
            out.append(f"  {s.bold('Interests')} {s.dim(f'({len(interests)})')}")
            for interest in interests:
                dot = _weight_dot(str(interest.get("weight") or "medium"), s)
                out.append(f"    {dot} {s.bold(str(interest.get('topic') or ''))}")
            out.append("")

    out.append(_section_header("Outbound GitHub Queries", f"({len(queries)} ready)", w, s))
    out.append("")
    if queries:
        for q in queries:
            if not isinstance(q, dict):
                continue
            lang = q.get("language")
            lang_badge = f"  {s.dim('[' + str(lang) + ']')}" if lang else ""
            out.append(f"  {s.green('✓')} {s.bold_cyan(str(q.get('query') or ''))}{lang_badge}")
    else:
        out.append(f"  {s.dim('No search queries accepted; only GitHub Trending would be fetched.')}")
    out.append("")

    if rejected:
        out.append(_section_header("Blocked by Privacy Firewall", f"({len(rejected)})", w, s))
        out.append("")
        for rej in rejected:
            if not isinstance(rej, dict):
                continue
            out.append(
                f"  {s.red('✗')} {s.dim(repr(rej.get('raw', '')))}  {s.dim('→')}  {s.yellow(str(rej.get('reason') or ''))}"
            )
        out.append("")

    out.append(s.dim("─" * w))
    out.append(f"  {s.dim('Run for real:')} {s.cyan('hubbahubba run')}")
    out.append("")
    return "\n".join(out)


def render_status_rich(info: dict[str, object], *, width: int | None = None, color: bool = True) -> str:
    w = width or terminal_width(default=84, max_width=88)
    s = Style(enabled=color)

    ok_badge = lambda ok, err="": s.bold_green("✓ ok") if ok else s.bold_red(f"✗ {err or 'missing'}")
    counts = info.get("state") if isinstance(info.get("state"), dict) else {}

    rows = [
        f"{s.dim('autodream dir ')}  {info.get('autodream_dir')}  {ok_badge(bool(info.get('autodream_dir_exists')))}",
        f"{s.dim('dreams dir    ')}  {info.get('dreams_dir')}  {ok_badge(bool(info.get('dreams_dir_exists')))}",
        f"{s.dim('data dir      ')}  {info.get('data_dir')}",
        f"{s.dim('agent engine  ')}  {info.get('engine_label')} ({info.get('engine_executable')})  "
        f"{ok_badge(bool(info.get('engine_ok')), str(info.get('engine_error') or ''))}",
        "---",
        f"{s.dim('latest digest ')}  {s.cyan(str(info.get('latest_digest') or 'none'))}",
        f"{s.dim('state         ')}  "
        f"{s.bold(str(counts.get('seen_unique', 0)))} {s.dim('seen')}  ·  "
        f"{s.bold(str(counts.get('saved', 0)))} {s.dim('saved')}  ·  "
        f"{s.bold(str(counts.get('dismissed', 0)))} {s.dim('dismissed')}",
    ]
    title = f"{s.bold_cyan('HUBBAHUBBA')} {s.dim('v' + str(info.get('version', '')))}"
    return "\n" + "\n".join(_box_lines(title, rows, w, s, border_color="36")) + "\n"


def render_saved_rich(rows: list[dict[str, object]], *, width: int | None = None, color: bool = True) -> str:
    w = width or terminal_width()
    s = Style(enabled=color)
    out = ["", _section_header("Saved Repositories", f"({len(rows)})", w, s), ""]
    if not rows:
        out.append(f"  {s.dim('No saved repositories yet. Use `hubbahubba save owner/repo`.')}")
        out.append("")
        return "\n".join(out)
    for row in rows:
        name = str(row.get("full_name") or "")
        url = f"https://github.com/{name}"
        saved_date = str(row.get("date") or "?")
        note = str(row.get("note") or "").strip()
        out.append(f"  {s.yellow('★')} {s.link(s.bold_cyan(name), url)}  {s.dim(saved_date)}")
        if note:
            for line in _wrap_paragraphs(note, w, "      ", s):
                out.append(line)
    out.append("")
    return "\n".join(out)


class StageProgress:
    """Interactive stderr progress spinner with per-stage timing."""

    def __init__(self, stream: TextIO | None = None, *, enabled: bool | None = None) -> None:
        self.stream = stream or sys.stderr
        self.interactive = should_use_rich(self.stream) if enabled is None else enabled
        self.style = Style(enabled=self.interactive)

    @contextmanager
    def stage(self, index: int, total: int, label: str) -> Iterator[None]:
        start = time.monotonic()
        badge = self.style.bold_cyan(f"[{index}/{total}]")

        if not self.interactive:
            self.stream.write(f"[{index}/{total}] {label}\n")
            self.stream.flush()
            yield
            return

        stop_event = threading.Event()

        def spin() -> None:
            frame_idx = 0
            while not stop_event.is_set():
                elapsed = time.monotonic() - start
                frame = self.style.cyan(SPINNER_FRAMES[frame_idx % len(SPINNER_FRAMES)])
                self.stream.write(f"\r\x1b[2K{badge} {frame} {label} {self.style.dim(f'({elapsed:.1f}s)')}")
                self.stream.flush()
                frame_idx += 1
                stop_event.wait(0.1)

        worker = threading.Thread(target=spin, daemon=True)
        worker.start()
        ok = True
        try:
            yield
        except Exception:
            ok = False
            raise
        finally:
            stop_event.set()
            worker.join(timeout=0.5)
            elapsed = time.monotonic() - start
            mark = self.style.bold_green("✓") if ok else self.style.bold_red("✗")
            self.stream.write(
                f"\r\x1b[2K{badge} {mark} {label} {self.style.dim(f'({elapsed:.1f}s)')}\n"
            )
            self.stream.flush()

    def note(self, message: str) -> None:
        if self.interactive:
            self.stream.write(f"  {self.style.dim('▸')} {self.style.dim(message)}\n")
        else:
            self.stream.write(f"{message}\n")
        self.stream.flush()
