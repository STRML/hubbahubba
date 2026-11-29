"""Flashy, zero-dependency interactive TUI with animated repo cards.

Features:
- 24-bit TrueColor gradient borders with subtle traveling highlight shimmer
- Smooth cubic ease-out horizontal slide transitions between cards
- Animated fit-score bar sweep on card focus
- Wide-screen card carousel with peeking neighbor cards + split-list toggle (`v`)
- Instant actions: save (`s`), dismiss (`x`) + undo (`u`), open in browser (`o`/Enter),
  copy URL (`c`), filter by bucket (`f`), profile/privacy tab (`p`), historical dates (`[`/`]`),
  number jumps (`1`-`9`), mouse scroll/click, and help overlay (`?`)
- Zero flicker via DEC synchronized output (`?2026h`/`?2026l`)
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re
import select
import shutil
import signal
import subprocess
import sys
import termios
import textwrap
import threading
import time
import tty as term_tty
from typing import Iterator
import webbrowser

from .config import Config
from .github import GitHubClient, clean_readme_excerpt
from .pipeline import check_digest_freshness, run_pipeline
from .state import StateStore
from .tty import INLINE_CODE_RE, SPINNER_FRAMES, strip_ansi, visible_len

RGB = tuple[int, int, int]

BUCKET_THEMES: dict[str, dict[str, object]] = {
    "problem_solver": {
        "label": "PROBLEM SOLVER",
        "grad_a": (16, 185, 129),   # emerald
        "grad_b": (34, 211, 238),   # cyan
        "accent": (52, 211, 153),
        "pill_bg": (16, 185, 129),
        "pill_fg": (9, 13, 18),
    },
    "interest_match": {
        "label": "INTEREST MATCH",
        "grad_a": (6, 182, 212),    # cyan
        "grad_b": (129, 140, 248),  # indigo
        "accent": (56, 189, 248),
        "pill_bg": (56, 189, 248),
        "pill_fg": (9, 13, 18),
    },
    "wildcard": {
        "label": "WILDCARD",
        "grad_a": (168, 85, 247),   # violet
        "grad_b": (244, 114, 182),  # pink
        "accent": (217, 70, 239),
        "pill_bg": (192, 132, 252),
        "pill_fg": (9, 13, 18),
    },
}

FILTER_MODES = ("all", "problem_solver", "interest_match", "wildcard", "saved")
FILTER_LABELS = {
    "all": "All",
    "problem_solver": "Problem Solvers",
    "interest_match": "Interest Matches",
    "wildcard": "Wildcards",
    "saved": "Saved",
}

RESET = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"
ITALIC = "\x1b[3m"


def fg_rgb(rgb: RGB) -> str:
    return f"\x1b[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m"


def bg_rgb(rgb: RGB) -> str:
    return f"\x1b[48;2;{rgb[0]};{rgb[1]};{rgb[2]}m"


def lerp_rgb(a: RGB, b: RGB, t: float) -> RGB:
    t = max(0.0, min(1.0, t))
    return (
        int(round(a[0] + (b[0] - a[0]) * t)),
        int(round(a[1] + (b[1] - a[1]) * t)),
        int(round(a[2] + (b[2] - a[2]) * t)),
    )


def ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    inv = 1.0 - t
    return 1.0 - inv * inv * inv


def paint(text: str, *, fg: RGB | None = None, bg: RGB | None = None, bold: bool = False, dim: bool = False, italic: bool = False) -> str:
    if not text:
        return ""
    codes: list[str] = []
    if bold:
        codes.append(BOLD)
    if dim:
        codes.append(DIM)
    if italic:
        codes.append(ITALIC)
    if fg is not None:
        codes.append(fg_rgb(fg))
    if bg is not None:
        codes.append(bg_rgb(bg))
    if not codes:
        return text
    return "".join(codes) + text + RESET


def osc8_link(label: str, url: str) -> str:
    if not url:
        return label
    return f"\x1b]8;;{url}\x1b\\{label}\x1b]8;;\x1b\\"


def highlight_inline_code(text: str, base_fg: RGB = (226, 232, 240)) -> str:
    parts: list[str] = []
    pos = 0
    for match in INLINE_CODE_RE.finditer(text):
        if match.start() > pos:
            parts.append(paint(text[pos : match.start()], fg=base_fg))
        parts.append(
            paint(
                f" {match.group(1)} ",
                fg=(103, 232, 249),
                bg=(23, 37, 54),
                bold=True,
            )
        )
        pos = match.end()
    if pos < len(text):
        parts.append(paint(text[pos:], fg=base_fg))
    return "".join(parts)


def pad_to(text: str, width: int) -> str:
    gap = width - visible_len(text)
    return text + (" " * gap if gap > 0 else "")


def truncate_plain(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width == 1:
        return "…"
    return text[: width - 1] + "…"


def slice_ansi_line(line: str, start_col: int, max_cols: int) -> str:
    """Slice a single ANSI-styled line by visible character columns [start_col, start_col + max_cols)."""
    if max_cols <= 0:
        return ""
    end_col = start_col + max_cols
    out: list[str] = []
    active_sgr: list[str] = []
    vis_col = 0
    i = 0
    n = len(line)
    emitted_any = False

    while i < n:
        ch = line[i]
        if ch == "\x1b":
            if i + 1 < n and line[i + 1] == "[":
                j = i + 2
                while j < n and not ("@" <= line[j] <= "~"):
                    j += 1
                seq = line[i : j + 1]
                if seq == RESET:
                    active_sgr.clear()
                else:
                    active_sgr.append(seq)
                if start_col <= vis_col < end_col and emitted_any:
                    out.append(seq)
                i = j + 1
                continue
            if i + 1 < n and line[i + 1] == "]":
                j = line.find("\x1b\\", i + 2)
                if j != -1:
                    seq = line[i : j + 2]
                    if start_col <= vis_col < end_col:
                        out.append(seq)
                    i = j + 2
                    continue
        if start_col <= vis_col < end_col:
            if not emitted_any and active_sgr:
                out.extend(active_sgr)
            out.append(ch)
            emitted_any = True
        vis_col += 1
        i += 1
        if vis_col >= end_col and not active_sgr:
            break

    if emitted_any and active_sgr:
        out.append(RESET)
    return "".join(out)


def gradient_rule(length: int, a: RGB, b: RGB, *, phase: float = 0.0, ch: str = "─", shimmer: bool = True) -> str:
    if length <= 0:
        return ""
    out: list[str] = []
    denom = max(1, length - 1)
    for idx in range(length):
        t = idx / denom
        color = lerp_rgb(a, b, t)
        if shimmer:
            # Traveling specular highlight along border
            dist = abs(((t - phase + 0.5) % 1.0) - 0.5)
            glow = max(0.0, 1.0 - dist * 11.0)
            if glow > 0.0:
                color = lerp_rgb(color, (248, 250, 252), glow * 0.72)
        out.append(f"{fg_rgb(color)}{ch}")
    out.append(RESET)
    return "".join(out)


def animated_fit_bar(score: object, fill_progress: float, theme: dict[str, object]) -> str:
    if not isinstance(score, int) or score < 1:
        return ""
    clamped = min(score, 10)
    shown = clamped * ease_out_cubic(fill_progress)
    full_blocks = int(math.floor(shown + 0.05))
    grad_a: RGB = theme["grad_a"]  # type: ignore[assignment]
    grad_b: RGB = theme["grad_b"]  # type: ignore[assignment]
    segments: list[str] = []
    for idx in range(10):
        if idx < full_blocks:
            col = lerp_rgb(grad_a, grad_b, idx / 9.0)
            segments.append(paint("█", fg=col))
        elif idx == full_blocks and shown - full_blocks >= 0.4:
            col = lerp_rgb(grad_a, grad_b, idx / 9.0)
            segments.append(paint("▓", fg=col))
        else:
            segments.append(paint("░", fg=(51, 65, 85)))
    score_col = (74, 222, 128) if clamped >= 8 else (250, 204, 21) if clamped >= 6 else (148, 163, 184)
    return "".join(segments) + " " + paint(f"{clamped}/10", fg=score_col, bold=True)


DISMISS_REASONS: dict[str, str] = {
    "1": "thin wrapper / hype",
    "2": "already know / use",
    "3": "wrong stack / language",
    "4": "not relevant to current work",
}


@dataclass
class RefreshJob:
    """Thread-safe state for an in-TUI background pipeline refresh."""

    started_at: float
    stages: list[dict[str, object]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    done: bool = False
    error: str | None = None
    result_date: str | None = None
    result_count: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @contextmanager
    def stage(self, index: int, total: int, label: str) -> Iterator[None]:
        t0 = time.monotonic()
        entry: dict[str, object] = {
            "index": index,
            "total": total,
            "label": label,
            "status": "running",
            "started_at": t0,
            "elapsed": 0.0,
        }
        with self._lock:
            self.stages.append(entry)
        try:
            yield
        except Exception:
            with self._lock:
                entry["status"] = "error"
                entry["elapsed"] = time.monotonic() - t0
            raise
        else:
            with self._lock:
                entry["status"] = "done"
                entry["elapsed"] = time.monotonic() - t0

    def note(self, message: str) -> None:
        with self._lock:
            self.notes.append(message)
            if len(self.notes) > 4:
                self.notes = self.notes[-4:]

    def snapshot(self) -> tuple[list[dict[str, object]], list[str], bool, str | None]:
        with self._lock:
            return (
                [dict(s) for s in self.stages],
                list(self.notes),
                self.done,
                self.error,
            )


@dataclass
class TUIState:
    digests: list[tuple[str, dict[str, object]]]
    digest_idx: int = 0
    selected_idx: int = 0
    filter_idx: int = 0
    view_mode: str = "carousel"  # "carousel" | "split" | "profile" | "inspect" | "eval"
    prev_view_mode: str = "carousel"
    show_help: bool = False
    saved_repos: set[str] = field(default_factory=set)
    starred_repos: set[str] = field(default_factory=set)
    dismissed_repos: set[str] = field(default_factory=set)
    undo_stack: list[str] = field(default_factory=list)
    inspect_cache: dict[str, dict[str, object]] = field(default_factory=dict)
    inspect_loading: set[str] = field(default_factory=set)
    inspect_errors: dict[str, str] = field(default_factory=dict)
    star_loading: set[str] = field(default_factory=set)
    hitboxes: list[tuple[int, int, int, str]] = field(default_factory=list)
    _bg_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    eval_prompt_text: str = ""
    eval_copied: bool = False
    dismiss_prompt_repo: str | None = None
    stale_reason: str | None = None
    refresh_prompt: bool = False
    refresh_job: RefreshJob | None = None
    refresh_requested: bool = False
    toast_text: str = ""
    toast_color: RGB = (56, 189, 248)
    toast_until: float = 0.0
    # Animation state
    anim_enabled: bool = True
    anim_dir: int = 1            # +1 from right, -1 from left
    anim_start: float = 0.0
    anim_duration: float = 0.22
    shimmer_phase: float = 0.0
    card_scroll: int = 0

    @property
    def current_date(self) -> str:
        if not self.digests:
            return "no digest"
        return self.digests[self.digest_idx][0]

    @property
    def current_digest(self) -> dict[str, object]:
        if not self.digests:
            return {}
        return self.digests[self.digest_idx][1]

    @property
    def active_filter(self) -> str:
        return FILTER_MODES[self.filter_idx]

    def visible_recs(self) -> list[dict[str, object]]:
        raw = self.current_digest.get("recommendations")
        if not isinstance(raw, list):
            return []
        mode = self.active_filter
        result: list[dict[str, object]] = []
        for rec in raw:
            if not isinstance(rec, dict):
                continue
            name = str(rec.get("full_name") or "").lower()
            if name in self.dismissed_repos:
                continue
            if mode == "saved":
                if name not in self.saved_repos:
                    continue
            elif mode != "all":
                if str(rec.get("bucket") or "") != mode:
                    continue
            result.append(rec)
        return result

    def clamp_selection(self) -> None:
        recs = self.visible_recs()
        if not recs:
            self.selected_idx = 0
        else:
            self.selected_idx = max(0, min(self.selected_idx, len(recs) - 1))

    def current_rec(self) -> dict[str, object] | None:
        recs = self.visible_recs()
        if not recs:
            return None
        self.clamp_selection()
        return recs[self.selected_idx]

    def trigger_slide(self, direction: int, now: float) -> None:
        self.anim_dir = direction
        self.anim_start = now
        self.card_scroll = 0

    def anim_progress(self, now: float) -> float:
        if not self.anim_enabled or self.anim_start <= 0.0:
            return 1.0
        elapsed = now - self.anim_start
        if elapsed >= self.anim_duration:
            return 1.0
        return max(0.0, elapsed / self.anim_duration)

    def set_toast(self, text: str, now: float, color: RGB = (56, 189, 248), duration: float = 2.4) -> None:
        self.toast_text = text
        self.toast_color = color
        self.toast_until = now + duration

    def lookup_profile_item(self, item_id: str) -> tuple[str, str] | None:
        profile = self.current_digest.get("profile")
        if not isinstance(profile, dict):
            return None
        for prob in profile.get("problems") or []:
            if isinstance(prob, dict) and str(prob.get("id") or "") == item_id:
                return ("problem", str(prob.get("title") or ""))
        for interest in profile.get("interests") or []:
            if isinstance(interest, dict) and str(interest.get("id") or "") == item_id:
                return ("interest", str(interest.get("topic") or ""))
        return None


def _render_card_lines(
    rec: dict[str, object],
    *,
    card_width: int,
    max_height: int,
    min_height: int = 14,
    index: int,
    total: int,
    saved: bool,
    state: TUIState,
    fill_progress: float,
    shimmer_phase: float,
    muted: bool = False,
) -> list[str]:
    bucket = str(rec.get("bucket") or "interest_match")
    theme = BUCKET_THEMES.get(bucket, BUCKET_THEMES["interest_match"])
    grad_a: RGB = (71, 85, 105) if muted else theme["grad_a"]  # type: ignore[assignment]
    grad_b: RGB = (51, 65, 85) if muted else theme["grad_b"]   # type: ignore[assignment]
    accent: RGB = (100, 116, 139) if muted else theme["accent"]  # type: ignore[assignment]
    pill_bg: RGB = (51, 65, 85) if muted else theme["pill_bg"]   # type: ignore[assignment]
    pill_fg: RGB = (148, 163, 184) if muted else theme["pill_fg"]  # type: ignore[assignment]
    bucket_label = str(theme["label"])

    inner = max(24, card_width - 4)
    full_name = str(rec.get("full_name") or "")
    url = str(rec.get("url") or f"https://github.com/{full_name}")
    lang = str(rec.get("language") or "")
    stars = rec.get("stars")
    period = str(rec.get("stars_period_label") or "").strip()
    topics = [str(t) for t in (rec.get("topics") or []) if isinstance(t, str) and t.strip()]
    matched = [str(m) for m in (rec.get("matched_ids") or []) if isinstance(m, str) and m.strip()]
    desc = str(rec.get("description") or "").strip()
    why = str(rec.get("why_it_helps") or "").strip()
    try_next = str(rec.get("how_to_try") or "").strip()
    caveat = str(rec.get("caveat") or "").strip()

    body: list[str] = []

    # Card title row
    num_badge = paint(f"#{index + 1}/{total}", fg=(148, 163, 184), bold=True)
    owner, sep, repo = full_name.partition("/")
    if sep:
        styled_name = paint(owner + "/", fg=(148, 163, 184)) + paint(repo, fg=(248, 250, 252) if not muted else (148, 163, 184), bold=True)
    else:
        styled_name = paint(full_name, fg=(248, 250, 252), bold=True)
    linked_name = osc8_link(styled_name, url) if not muted else styled_name
    bucket_pill = paint(f" {bucket_label} ", fg=pill_fg, bg=pill_bg, bold=True)
    starred = full_name.lower() in state.starred_repos
    saved_pill = (" " + paint(" ★ SAVED ", fg=(9, 13, 18), bg=(250, 204, 21), bold=True)) if saved else ""
    starred_pill = (" " + paint(" ★ GH ", fg=(9, 13, 18), bg=(251, 146, 60), bold=True)) if starred else ""
    meter = "" if muted else animated_fit_bar(rec.get("fit_score"), fill_progress, theme)

    title_left = f"{num_badge}  {linked_name}  {bucket_pill}{saved_pill}{starred_pill}"
    gap = inner - visible_len(title_left) - visible_len(meter)
    if gap >= 2 and meter:
        body.append(f"{title_left}{' ' * gap}{meter}")
    else:
        body.append(title_left)
        if meter:
            body.append(f"{' ' * max(0, inner - visible_len(meter))}{meter}")

    # Metadata bar
    meta_parts: list[str] = []
    if lang:
        meta_parts.append(paint("● ", fg=accent) + paint(lang, fg=(226, 232, 240), bold=True))
    if isinstance(stars, int) and stars > 0:
        meta_parts.append(paint(f"★ {stars:,}", fg=(250, 204, 21), bold=True))
    if period:
        meta_parts.append(paint(f"▲ {period}", fg=(74, 222, 128), bold=True))
    hn_pts = rec.get("hn_points")
    if isinstance(hn_pts, int) and hn_pts > 0:
        hn_lbl = paint(f"▲ {hn_pts} pts HN", fg=(251, 146, 60), bold=True)
        hn_url = str(rec.get("hn_url") or "")
        meta_parts.append(osc8_link(hn_lbl, hn_url) if (hn_url and not muted) else hn_lbl)
    if topics:
        topic_str = " ".join(paint(f"#{t}", fg=(148, 163, 184)) for t in topics[:4])
        meta_parts.append(topic_str)
    if meta_parts:
        sep_dot = paint("  ·  ", fg=(71, 85, 105))
        line = meta_parts[0]
        for part in meta_parts[1:]:
            if visible_len(line) + visible_len(sep_dot) + visible_len(part) <= inner:
                line += sep_dot + part
            else:
                body.append(line)
                line = part
        body.append(line)

    body.append("__DIVIDER__")

    # Scrollable content section
    content: list[str] = []
    if desc:
        for line in textwrap.wrap(desc, width=inner):
            content.append(paint(line, fg=(203, 213, 225) if not muted else (100, 116, 139), italic=True))
        content.append("")

    # Resolved matched problems & interests right inside the card
    if matched and not muted:
        matched_rows: list[str] = []
        for mid in matched[:4]:
            resolved = state.lookup_profile_item(mid)
            if resolved:
                kind, title_txt = resolved
                tag_col = (248, 113, 113) if kind == "problem" else (56, 189, 248)
                tag_lbl = "PROBLEM" if kind == "problem" else "INTEREST"
                prefix = paint(f"  ▸ {tag_lbl} ", fg=tag_col, bold=True) + paint(f"({mid}) ", fg=(100, 116, 139))
                avail = max(16, inner - visible_len(prefix))
                matched_rows.append(prefix + paint(truncate_plain(title_txt, avail), fg=(226, 232, 240)))
        if matched_rows:
            content.append(paint("MATCHED TO YOUR LOGS", fg=(148, 163, 184), bold=True))
            content.extend(matched_rows)
            content.append("")

    if why:
        content.append(paint("WHY IT HELPS", fg=accent, bold=True))
        for line in textwrap.wrap(re.sub(r"\s+", " ", why).strip(), width=max(20, inner - 2)):
            content.append("  " + highlight_inline_code(line, base_fg=(241, 245, 249) if not muted else (100, 116, 139)))
        content.append("")

    if try_next:
        content.append(paint("TRY / INSPECT", fg=(56, 189, 248) if not muted else (100, 116, 139), bold=True))
        for line in textwrap.wrap(re.sub(r"\s+", " ", try_next).strip(), width=max(20, inner - 2)):
            content.append("  " + highlight_inline_code(line, base_fg=(226, 232, 240) if not muted else (100, 116, 139)))
        content.append("")

    if caveat:
        content.append(paint("CAVEAT", fg=(250, 204, 21) if not muted else (100, 116, 139), bold=True))
        for line in textwrap.wrap(re.sub(r"\s+", " ", caveat).strip(), width=max(20, inner - 2)):
            content.append("  " + paint(line, fg=(203, 213, 225) if not muted else (100, 116, 139)))
        content.append("")

    while content and content[-1] == "":
        content.pop()

    # Size card naturally to fit all content up to max_height (with 1 blank line above URL footer)
    natural_height = 2 + len(body) + len(content) + 2
    card_height = max(min(min_height, max_height), min(max_height, natural_height))

    max_content_rows = max(3, card_height - 2 - len(body) - 1)
    scroll = 0 if muted else max(0, min(state.card_scroll, max(0, len(content) - max_content_rows)))
    visible_content = content[scroll : scroll + max_content_rows]
    more_below = len(content) > scroll + max_content_rows

    body.extend(visible_content)
    while len(body) < card_height - 3:
        body.append("")
    body = body[: max(1, card_height - 3)]

    # Bottom URL + scroll hint row
    url_str = paint(truncate_plain(url, max(20, inner - 18)), fg=(100, 116, 139))
    url_linked = osc8_link(url_str, url) if not muted else url_str
    hint = paint("↓ j/k scroll", fg=accent) if more_below else paint("↵ open  ·  s save  ·  x hide", fg=(100, 116, 139))
    if muted:
        hint = ""
    url_gap = inner - visible_len(url_linked) - visible_len(hint)
    if url_gap >= 2 and hint:
        body.append(f"{url_linked}{' ' * url_gap}{hint}")
    else:
        body.append(url_linked)

    # Assemble gradient rounded box
    lines: list[str] = []
    shimmer = state.anim_enabled and not muted
    top_border = (
        paint("╭", fg=grad_a)
        + gradient_rule(card_width - 2, grad_a, grad_b, phase=shimmer_phase, ch="─", shimmer=shimmer)
        + paint("╮", fg=grad_b)
    )
    lines.append(top_border)

    total_rows = max(1, len(body))
    for row_idx, row in enumerate(body):
        v_t = row_idx / max(1, total_rows - 1)
        left_col = lerp_rgb(grad_a, grad_b, v_t * 0.45)
        right_col = lerp_rgb(grad_b, grad_a, v_t * 0.45)
        if row == "__DIVIDER__":
            lines.append(
                paint("├", fg=left_col)
                + gradient_rule(card_width - 2, (51, 65, 85), (71, 85, 105), ch="─", shimmer=False)
                + paint("┤", fg=right_col)
            )
        else:
            clipped = slice_ansi_line(row, 0, inner) if visible_len(row) > inner else pad_to(row, inner)
            lines.append(f"{paint('│', fg=left_col)} {clipped} {paint('│', fg=right_col)}")

    bottom_border = (
        paint("╰", fg=grad_a)
        + gradient_rule(card_width - 2, grad_a, grad_b, phase=(shimmer_phase + 0.5) % 1.0, ch="─", shimmer=shimmer)
        + paint("╯", fg=grad_b)
    )
    lines.append(bottom_border)
    return lines


def _render_top_bar(state: TUIState, width: int) -> list[str]:
    digest = state.current_digest
    engine = str(digest.get("engine") or "agent")
    recs = state.visible_recs()

    logo = paint(" ◆ HUBBAHUBBA ", fg=(9, 13, 18), bg=(56, 189, 248), bold=True)
    date_badge = paint(f" {state.current_date} ", fg=(226, 232, 240), bg=(30, 41, 59), bold=True)
    if len(state.digests) > 1:
        date_nav = paint(f" [{state.digest_idx + 1}/{len(state.digests)}]", fg=(100, 116, 139))
    else:
        date_nav = ""

    # View tabs (with clickable hitboxes on row 1)
    tabs = [
        ("carousel", "Deck"),
        ("split", "Split"),
        ("inspect", "Inspect"),
        ("profile", "Profile"),
    ]
    tab_pieces: list[tuple[str, str]] = []
    for key, label in tabs:
        if state.view_mode == key:
            styled = paint(f" {label} ", fg=(9, 13, 18), bg=(226, 232, 240), bold=True)
        else:
            styled = paint(f" {label} ", fg=(148, 163, 184), bg=(15, 23, 42))
        tab_pieces.append((key, styled))

    left = f"{logo} {date_badge}{date_nav}"
    tabs_joined = " ".join(styled for _, styled in tab_pieces)
    right = tabs_joined + "  " + paint(engine, fg=(74, 222, 128), bold=True)
    gap = width - visible_len(left) - visible_len(right)
    if gap >= 2:
        row1 = f"{left}{' ' * gap}{right}"
        tab_x = visible_len(left) + gap + 1  # 1-based terminal column
        for key, styled in tab_pieces:
            tw = visible_len(styled)
            state.hitboxes.append((1, tab_x, tab_x + tw - 1, f"tab:{key}"))
            tab_x += tw + 1
    else:
        row1 = left

    # Filter + Deck indicator strip (row 2, clickable!)
    filter_pill = paint(
        f" Filter: {FILTER_LABELS[state.active_filter]} ({len(recs)}) ",
        fg=(226, 232, 240),
        bg=(30, 41, 59),
    )
    fw = visible_len(filter_pill)
    state.hitboxes.append((2, 1, fw, "f"))

    dots: list[str] = []
    dot_x = fw + 4  # "   " separator + 1-based
    for idx, rec in enumerate(recs):
        bucket = str(rec.get("bucket") or "interest_match")
        theme = BUCKET_THEMES.get(bucket, BUCKET_THEMES["interest_match"])
        accent: RGB = theme["accent"]  # type: ignore[assignment]
        is_saved = str(rec.get("full_name") or "").lower() in state.saved_repos
        star = "★" if is_saved else ""
        if idx == state.selected_idx:
            pill = paint(f" {idx + 1}{star} ", fg=(9, 13, 18), bg=accent, bold=True)
        else:
            pill = paint(f" {idx + 1}{star} ", fg=accent, bg=(15, 23, 42))
        pw = visible_len(pill)
        if dot_x + pw - 1 <= width:
            state.hitboxes.append((2, dot_x, dot_x + pw - 1, f"jump:{idx}"))
        dot_x += pw + 1
        dots.append(pill)

    deck_strip = " ".join(dots) if dots else paint("no cards match filter", fg=(100, 116, 139), italic=True)
    row2 = f"{filter_pill}   {deck_strip}"
    if visible_len(row2) > width:
        row2 = slice_ansi_line(row2, 0, width)

    rule = gradient_rule(width, (30, 41, 59), (56, 189, 248), phase=state.shimmer_phase, ch="─", shimmer=False)
    rows = [pad_to(row1, width), pad_to(row2, width)]
    if state.stale_reason:
        notice = (
            paint(" ⚠ ", fg=(9, 13, 18), bg=(250, 204, 21), bold=True)
            + paint(f" {state.stale_reason}  ", fg=(250, 204, 21))
            + paint("click or press R to refresh", fg=(56, 189, 248), bold=True)
        )
        state.hitboxes.append((3, 1, min(width, visible_len(notice)), "R"))
        rows.append(pad_to(slice_ansi_line(notice, 0, width), width))
    rows.append(rule)
    return rows


def _render_footer(state: TUIState, width: int, now: float) -> list[str]:
    rule = gradient_rule(width, (51, 65, 85), (30, 41, 59), ch="─", shimmer=False)
    if state.dismiss_prompt_repo:
        prompt = (
            paint(f"  Dismiss {state.dismiss_prompt_repo}: ", fg=(248, 113, 113), bold=True)
            + paint("[1]", fg=(56, 189, 248), bold=True) + paint(" hype  ", fg=(203, 213, 225))
            + paint("[2]", fg=(56, 189, 248), bold=True) + paint(" know  ", fg=(203, 213, 225))
            + paint("[3]", fg=(56, 189, 248), bold=True) + paint(" stack  ", fg=(203, 213, 225))
            + paint("[4]", fg=(56, 189, 248), bold=True) + paint(" irrelevant  ", fg=(203, 213, 225))
            + paint("[↵]", fg=(56, 189, 248), bold=True) + paint(" none  ", fg=(148, 163, 184))
            + paint("[Esc]", fg=(148, 163, 184), bold=True) + paint(" cancel", fg=(100, 116, 139))
        )
        return [rule, pad_to(slice_ansi_line(prompt, 0, width), width)]

    if state.toast_text and now < state.toast_until:
        toast = paint(f"  ✦ {state.toast_text}", fg=state.toast_color, bold=True)
        return [rule, pad_to(slice_ansi_line(toast, 0, width), width)]

    keys = [
        ("←/→", "card"),
        ("↵/o", "open"),
        ("r", "inspect"),
        ("*", "star"),
        ("s", "save"),
        ("e", "eval"),
        ("x/d", "hide"),
        ("u", "undo"),
        ("v", "view"),
        ("f", "filter"),
        ("p", "profile"),
        ("?", "help"),
        ("q", "quit"),
    ]
    pieces = [
        paint(k, fg=(56, 189, 248), bold=True) + paint(f" {lbl}", fg=(148, 163, 184))
        for k, lbl in keys
    ]
    bar = "  " + paint(" · ", fg=(51, 65, 85)).join(pieces)
    if visible_len(bar) > width:
        bar = slice_ansi_line(bar, 0, width)
    return [rule, pad_to(bar, width)]


def _render_focus_banner(state: TUIState, card_width: int, total_width: int, *, max_lines: int = 6) -> list[str]:
    """Compact digest context strip shown above the hero card on tall screens."""
    digest = state.current_digest
    corpus = digest.get("corpus") if isinstance(digest.get("corpus"), dict) else {}
    profile = digest.get("profile") if isinstance(digest.get("profile"), dict) else {}
    overview = str(digest.get("overview") or profile.get("summary") or "").strip()

    inner = max(36, card_width - 4)
    left_pad = " " * max(0, (total_width - card_width) // 2)

    start = str(corpus.get("start_date") or "?")
    end = str(corpus.get("end_date") or "?")
    days = corpus.get("days_found", 0)
    sessions = corpus.get("sessions_scanned", 0)
    cands = digest.get("candidates_evaluated", 0)

    title_left = paint("DIGEST FOCUS", fg=(56, 189, 248), bold=True)
    meta_right = paint(f"{start} → {end} · {days}d · {sessions} sessions · {cands} candidates", fg=(100, 116, 139))
    gap = inner - visible_len(title_left) - visible_len(meta_right)
    header = f"{title_left}{' ' * max(2, gap)}{meta_right}" if gap >= 2 else title_left

    content_rows = [header]
    if overview:
        wrapped = textwrap.wrap(re.sub(r"\s+", " ", overview), width=inner)
        if len(wrapped) > max_lines:
            suffix = "… (p for full)"
            last = truncate_plain(wrapped[max_lines - 1], max(12, inner - len(suffix))).rstrip(".,;: ")
            wrapped = wrapped[: max_lines - 1] + [last + suffix]
        for line in wrapped:
            content_rows.append(paint(line, fg=(203, 213, 225)))

    border_col: RGB = (51, 65, 85)
    out = [
        pad_to(
            left_pad + paint("╭" + "─" * (card_width - 2) + "╮", fg=border_col),
            total_width,
        )
    ]
    for row in content_rows:
        clipped = slice_ansi_line(row, 0, inner) if visible_len(row) > inner else pad_to(row, inner)
        out.append(
            pad_to(
                f"{left_pad}{paint('│', fg=border_col)} {clipped} {paint('│', fg=border_col)}",
                total_width,
            )
        )
    out.append(
        pad_to(
            left_pad + paint("╰" + "─" * (card_width - 2) + "╯", fg=border_col),
            total_width,
        )
    )
    return out


def _render_deck_roster(
    state: TUIState,
    recs: list[dict[str, object]],
    card_width: int,
    total_width: int,
    max_rows: int,
) -> list[str]:
    """Scannable deck list rendered beneath the hero card on tall screens."""
    if max_rows < 4 or not recs:
        return []
    inner = max(36, card_width - 4)
    left_pad = " " * max(0, (total_width - card_width) // 2)
    border_col: RGB = (51, 65, 85)

    max_items = max(1, max_rows - 3)
    # Keep selected item inside visible window when roster has more rows than space
    start = 0
    if len(recs) > max_items:
        start = max(0, min(state.selected_idx - max_items // 2, len(recs) - max_items))
    visible = recs[start : start + max_items]

    head_left = paint("DECK OVERVIEW", fg=(148, 163, 184), bold=True)
    head_right = paint("click, 1-9, or ←/→ to jump", fg=(100, 116, 139))
    head_gap = inner - visible_len(head_left) - visible_len(head_right)
    head_row = f"{head_left}{' ' * max(2, head_gap)}{head_right}" if head_gap >= 2 else head_left

    out = [
        pad_to(left_pad + paint("╭" + "─" * (card_width - 2) + "╮", fg=border_col), total_width),
        pad_to(f"{left_pad}{paint('│', fg=border_col)} {pad_to(head_row, inner)} {paint('│', fg=border_col)}", total_width),
    ]

    for offset_idx, rec in enumerate(visible):
        idx = start + offset_idx
        bucket = str(rec.get("bucket") or "interest_match")
        theme = BUCKET_THEMES.get(bucket, BUCKET_THEMES["interest_match"])
        accent: RGB = theme["accent"]  # type: ignore[assignment]
        short_tag = {"problem_solver": "PROB", "interest_match": "INT ", "wildcard": "WILD"}.get(bucket, "REPO")
        name = str(rec.get("full_name") or "")
        lang = str(rec.get("language") or "—")
        stars = rec.get("stars")
        stars_txt = f"★ {stars:,}" if isinstance(stars, int) and stars > 0 else ""
        fit = rec.get("fit_score")
        fit_txt = f"{fit}/10" if isinstance(fit, int) else "—"
        saved = name.lower() in state.saved_repos
        star_mark = "★" if saved else " "
        selected = idx == state.selected_idx

        right_cols = f"  {lang:<11}  {stars_txt:>9}  {fit_txt:>4}"
        name_budget = max(14, inner - len(right_cols) - 12)
        name_txt = truncate_plain(name, name_budget)

        if selected:
            row_body = (
                paint("▌", fg=accent, bold=True)
                + paint(f" {idx + 1} ", fg=(9, 13, 18), bg=accent, bold=True)
                + paint(f" {short_tag} ", fg=accent, bg=(23, 37, 54), bold=True)
                + paint(f"{star_mark}", fg=(250, 204, 21), bg=(23, 37, 54), bold=True)
                + paint(pad_to(name_txt, name_budget), fg=(248, 250, 252), bg=(23, 37, 54), bold=True)
                + paint(f"  {lang:<11}", fg=(148, 163, 184), bg=(23, 37, 54))
                + paint(f"  {stars_txt:>9}", fg=(250, 204, 21), bg=(23, 37, 54), bold=True)
                + paint(f"  {fit_txt:>4}", fg=accent, bg=(23, 37, 54), bold=True)
            )
        else:
            row_body = (
                paint("  ", fg=accent)
                + paint(f"{idx + 1}  ", fg=(100, 116, 139))
                + paint(f"{short_tag} ", fg=accent)
                + paint(f"{star_mark}", fg=(250, 204, 21))
                + paint(pad_to(name_txt, name_budget), fg=(203, 213, 225))
                + paint(f"  {lang:<11}", fg=(100, 116, 139))
                + paint(f"  {stars_txt:>9}", fg=(148, 163, 184))
                + paint(f"  {fit_txt:>4}", fg=(148, 163, 184))
            )
        clipped = slice_ansi_line(row_body, 0, inner) if visible_len(row_body) > inner else pad_to(row_body, inner)
        out.append(
            pad_to(
                f"{left_pad}{paint('│', fg=border_col)} {clipped} {paint('│', fg=border_col)}",
                total_width,
            )
        )

    out.append(
        pad_to(left_pad + paint("╰" + "─" * (card_width - 2) + "╯", fg=border_col), total_width)
    )
    return out


def _render_signals_panel(
    state: TUIState,
    active_rec: dict[str, object],
    card_width: int,
    total_width: int,
    max_rows: int,
) -> list[str]:
    """Observed problems & interests panel for very tall screens; highlights active card matches."""
    if max_rows < 5:
        return []
    profile = state.current_digest.get("profile")
    if not isinstance(profile, dict):
        return []
    problems = [p for p in (profile.get("problems") or []) if isinstance(p, dict)]
    interests = [i for i in (profile.get("interests") or []) if isinstance(i, dict)]
    if not problems and not interests:
        return []

    matched_ids = {
        str(m).strip()
        for m in (active_rec.get("matched_ids") or [])
        if isinstance(m, str) and m.strip()
    }
    bucket = str(active_rec.get("bucket") or "interest_match")
    theme = BUCKET_THEMES.get(bucket, BUCKET_THEMES["interest_match"])
    accent: RGB = theme["accent"]  # type: ignore[assignment]

    inner = max(36, card_width - 4)
    left_pad = " " * max(0, (total_width - card_width) // 2)
    border_col: RGB = (51, 65, 85)

    head_left = paint("FOCUS SIGNALS", fg=(148, 163, 184), bold=True)
    head_right = paint("highlighted = matched by active card", fg=(100, 116, 139))
    head_gap = inner - visible_len(head_left) - visible_len(head_right)
    head_row = f"{head_left}{' ' * max(2, head_gap)}{head_right}" if head_gap >= 2 else head_left

    items: list[tuple[str, str, str, bool]] = []
    for prob in problems:
        pid = str(prob.get("id") or "")
        items.append(("PROB", pid, str(prob.get("title") or ""), pid in matched_ids))
    for item in interests:
        iid = str(item.get("id") or "")
        items.append(("INT ", iid, str(item.get("topic") or ""), iid in matched_ids))

    max_items = max(1, max_rows - 3)
    out = [
        pad_to(left_pad + paint("╭" + "─" * (card_width - 2) + "╮", fg=border_col), total_width),
        pad_to(f"{left_pad}{paint('│', fg=border_col)} {pad_to(head_row, inner)} {paint('│', fg=border_col)}", total_width),
    ]
    for kind, item_id, title_txt, is_match in items[:max_items]:
        title_budget = max(16, inner - 16)
        short_title = truncate_plain(title_txt, title_budget)
        if is_match:
            tag_col = (248, 113, 113) if kind == "PROB" else (56, 189, 248)
            row = (
                paint("▸ ", fg=accent, bold=True)
                + paint(f"{kind} ", fg=tag_col, bold=True)
                + paint(f"{item_id:<7} ", fg=accent, bold=True)
                + paint(short_title, fg=(248, 250, 252), bold=True)
            )
        else:
            row = (
                paint("  ", fg=(71, 85, 105))
                + paint(f"{kind} ", fg=(100, 116, 139))
                + paint(f"{item_id:<7} ", fg=(71, 85, 105))
                + paint(short_title, fg=(100, 116, 139))
            )
        clipped = slice_ansi_line(row, 0, inner) if visible_len(row) > inner else pad_to(row, inner)
        out.append(
            pad_to(
                f"{left_pad}{paint('│', fg=border_col)} {clipped} {paint('│', fg=border_col)}",
                total_width,
            )
        )
    out.append(
        pad_to(left_pad + paint("╰" + "─" * (card_width - 2) + "╯", fg=border_col), total_width)
    )
    return out


def _render_carousel_body(
    state: TUIState,
    width: int,
    height: int,
    now: float,
    *,
    top_offset: int = 0,
) -> list[str]:
    recs = state.visible_recs()
    if not recs:
        empty = [
            "",
            paint("No repositories match the current filter.", fg=(148, 163, 184), bold=True),
            paint("Press `f` to cycle filters or `u` to undo a dismissal.", fg=(100, 116, 139)),
        ]
        out: list[str] = []
        top_pad = max(0, (height - len(empty)) // 2)
        out.extend([" " * width] * top_pad)
        for line in empty:
            left_pad = max(0, (width - visible_len(line)) // 2)
            out.append(pad_to((" " * left_pad) + line, width))
        while len(out) < height:
            out.append(" " * width)
        return out[:height]

    state.clamp_selection()
    rec = recs[state.selected_idx]
    prog = state.anim_progress(now)
    eased = ease_out_cubic(prog)

    show_peeks = width >= 112 and len(recs) > 1
    card_w = min(96, width - (22 if show_peeks else 4))
    card_w = max(56, min(card_w, width - 2))

    # On tall screens (>=42 body rows), show a Digest Focus header strip and a Deck Overview roster below.
    tall_mode = height >= 42
    focus_max_lines = max(4, min(8, height // 10))
    focus_banner = _render_focus_banner(state, card_w, width, max_lines=focus_max_lines) if tall_mode else []
    roster_reserve = min(len(recs) + 4, max(7, height // 4)) if (tall_mode and len(recs) > 1) else 0
    card_max_h = max(16, height - len(focus_banner) - roster_reserve - (3 if tall_mode else 1))

    is_saved = str(rec.get("full_name") or "").lower() in state.saved_repos
    main_card = _render_card_lines(
        rec,
        card_width=card_w,
        max_height=card_max_h,
        min_height=min(22, card_max_h),
        index=state.selected_idx,
        total=len(recs),
        saved=is_saved,
        state=state,
        fill_progress=prog,
        shimmer_phase=state.shimmer_phase,
        muted=False,
    )
    actual_h = len(main_card)

    # Slide animation offset: starts shifted by +-slide_dist and eases smoothly to 0
    slide_dist = min(22, max(8, card_w // 4))
    offset = int(round((1.0 - eased) * slide_dist * state.anim_dir))

    # Optional left/right peeking neighbor cards on wide terminals
    left_peek: list[str] | None = None
    right_peek: list[str] | None = None
    peek_w = 0
    if show_peeks:
        peek_w = max(6, (width - card_w - 4) // 2)
        peek_h = max(12, actual_h - 2)
        prev_idx = (state.selected_idx - 1) % len(recs)
        next_idx = (state.selected_idx + 1) % len(recs)
        prev_rec = recs[prev_idx]
        next_rec = recs[next_idx]
        left_full = _render_card_lines(
            prev_rec,
            card_width=card_w,
            max_height=peek_h,
            min_height=peek_h,
            index=prev_idx,
            total=len(recs),
            saved=str(prev_rec.get("full_name") or "").lower() in state.saved_repos,
            state=state,
            fill_progress=1.0,
            shimmer_phase=0.0,
            muted=True,
        )
        right_full = _render_card_lines(
            next_rec,
            card_width=card_w,
            max_height=peek_h,
            min_height=peek_h,
            index=next_idx,
            total=len(recs),
            saved=str(next_rec.get("full_name") or "").lower() in state.saved_repos,
            state=state,
            fill_progress=1.0,
            shimmer_phase=0.0,
            muted=True,
        )
        left_peek = [slice_ansi_line(line, max(0, card_w - peek_w), peek_w) for line in left_full]
        right_peek = [slice_ansi_line(line, 0, peek_w) for line in right_full]

    card_rows: list[str] = []
    for row_idx in range(actual_h):
        card_line = main_card[row_idx]
        if offset != 0:
            target_x = (width - card_w) // 2 + offset
            if target_x >= 0:
                vis_w = max(0, width - target_x)
                composed = (" " * target_x) + slice_ansi_line(card_line, 0, vis_w)
            else:
                composed = slice_ansi_line(card_line, -target_x, width)
            card_rows.append(pad_to(composed, width))
        elif show_peeks and left_peek is not None and right_peek is not None:
            l_str = left_peek[row_idx - 1] if 1 <= row_idx <= len(left_peek) else (" " * peek_w)
            r_str = right_peek[row_idx - 1] if 1 <= row_idx <= len(right_peek) else (" " * peek_w)
            mid_gap = max(1, (width - card_w - 2 * peek_w) // 2)
            composed = f"{pad_to(l_str, peek_w)}{' ' * mid_gap}{card_line}{' ' * mid_gap}{r_str}"
            card_rows.append(pad_to(slice_ansi_line(composed, 0, width), width))
        else:
            left_pad = max(0, (width - card_w) // 2)
            card_rows.append(pad_to((" " * left_pad) + card_line, width))

    remaining = height - len(focus_banner) - len(card_rows)
    roster_rows: list[str] = []
    if tall_mode and len(recs) > 1 and remaining >= 6:
        roster_rows = _render_deck_roster(state, recs, card_w, width, max_rows=min(len(recs) + 3, remaining - 2))

    remaining_after_roster = remaining - len(roster_rows)
    signals_rows: list[str] = []
    if tall_mode and remaining_after_roster >= 8:
        signals_rows = _render_signals_panel(
            state, rec, card_w, width, max_rows=remaining_after_roster - 3
        )

    slack = max(0, height - len(focus_banner) - len(card_rows) - len(roster_rows) - len(signals_rows))
    if tall_mode:
        top_pad = min(2, slack // 5)
        gap_top = min(2, max(1, (slack - top_pad) // 4)) if focus_banner else 0
        gap_mid = min(2, max(1, (slack - top_pad - gap_top) // 3)) if roster_rows else 0
        gap_bot = min(2, max(1, (slack - top_pad - gap_top - gap_mid) // 2)) if signals_rows else 0
        rows = (
            ([" " * width] * top_pad)
            + focus_banner
            + ([" " * width] * gap_top)
            + card_rows
            + ([" " * width] * gap_mid)
            + roster_rows
            + ([" " * width] * gap_bot)
            + signals_rows
        )
        if top_offset > 0:
            x1 = max(0, (width - card_w) // 2) + 1
            x2 = x1 + card_w - 1
            if focus_banner:
                for off in range(len(focus_banner)):
                    state.hitboxes.append((top_offset + top_pad + off + 1, x1, x2, "tab:profile"))
            if roster_rows:
                max_items = max(1, len(roster_rows) - 3)
                r_start = 0
                if len(recs) > max_items:
                    r_start = max(0, min(state.selected_idx - max_items // 2, len(recs) - max_items))
                roster_body_y = top_pad + len(focus_banner) + gap_top + len(card_rows) + gap_mid
                for off in range(min(max_items, len(recs) - r_start)):
                    row_1based = top_offset + roster_body_y + 2 + off + 1
                    state.hitboxes.append((row_1based, x1, x2, f"jump:{r_start + off}"))
    else:
        top_pad = slack // 2
        rows = ([" " * width] * top_pad) + card_rows

    while len(rows) < height:
        rows.append(" " * width)
    return rows[:height]


def _render_split_body(state: TUIState, width: int, height: int, now: float) -> list[str]:
    recs = state.visible_recs()
    if not recs:
        return _render_carousel_body(state, width, height, now)

    state.clamp_selection()
    list_w = max(28, min(38, width // 3))
    detail_w = max(36, width - list_w - 2)
    prog = state.anim_progress(now)

    left_rows: list[str] = [
        paint(" REPOSITORIES", fg=(148, 163, 184), bold=True),
        gradient_rule(list_w, (51, 65, 85), (30, 41, 59), ch="─", shimmer=False),
    ]
    for idx, rec in enumerate(recs):
        bucket = str(rec.get("bucket") or "interest_match")
        theme = BUCKET_THEMES.get(bucket, BUCKET_THEMES["interest_match"])
        accent: RGB = theme["accent"]  # type: ignore[assignment]
        name = str(rec.get("full_name") or "")
        fit = rec.get("fit_score")
        is_saved = name.lower() in state.saved_repos
        star = "★" if is_saved else " "
        fit_txt = f"{fit}" if isinstance(fit, int) else "-"
        selected = idx == state.selected_idx

        max_name = max(10, list_w - 10)
        short_name = truncate_plain(name, max_name)
        if selected:
            row = (
                paint("▌", fg=accent, bold=True)
                + paint(f" {idx + 1} {star}", fg=(248, 250, 252), bg=(30, 41, 59), bold=True)
                + paint(pad_to(short_name, max_name), fg=(248, 250, 252), bg=(30, 41, 59), bold=True)
                + paint(f" {fit_txt:>2} ", fg=accent, bg=(30, 41, 59), bold=True)
            )
        else:
            row = (
                paint("  ", fg=accent)
                + paint(f"{idx + 1} ", fg=(100, 116, 139))
                + paint(star, fg=(250, 204, 21))
                + paint(pad_to(short_name, max_name), fg=(203, 213, 225))
                + paint(f" {fit_txt:>2} ", fg=(100, 116, 139))
            )
        left_rows.append(slice_ansi_line(row, 0, list_w))

    while len(left_rows) < height:
        left_rows.append(" " * list_w)

    rec = recs[state.selected_idx]
    right_rows = _render_card_lines(
        rec,
        card_width=detail_w,
        max_height=height,
        min_height=min(20, height),
        index=state.selected_idx,
        total=len(recs),
        saved=str(rec.get("full_name") or "").lower() in state.saved_repos,
        state=state,
        fill_progress=prog,
        shimmer_phase=state.shimmer_phase,
        muted=False,
    )
    while len(right_rows) < height:
        right_rows.append(" " * detail_w)

    combined: list[str] = []
    for i in range(height):
        combined.append(pad_to(f"{pad_to(left_rows[i], list_w)}  {right_rows[i]}", width))
    return combined


def _render_profile_body(state: TUIState, width: int, height: int) -> list[str]:
    digest = state.current_digest
    profile = digest.get("profile") if isinstance(digest.get("profile"), dict) else {}
    queries = digest.get("queries_sent") if isinstance(digest.get("queries_sent"), list) else []
    rejected = digest.get("queries_rejected") if isinstance(digest.get("queries_rejected"), list) else []
    corpus = digest.get("corpus") if isinstance(digest.get("corpus"), dict) else {}

    inner = min(92, width - 4)
    left_pad = max(2, (width - inner) // 2)
    pad = " " * left_pad
    lines: list[str] = [""]

    meta = (
        f"Window {corpus.get('start_date', '?')} → {corpus.get('end_date', '?')}  ·  "
        f"{corpus.get('days_found', 0)}d  ·  {corpus.get('sessions_scanned', 0)} sessions  ·  "
        f"{digest.get('candidates_evaluated', 0)} candidates evaluated"
    )
    lines.append(pad + paint(meta, fg=(148, 163, 184)))
    lines.append("")

    overview = str(digest.get("overview") or "").strip()
    if overview:
        lines.append(pad + paint("DIGEST OVERVIEW", fg=(52, 211, 153), bold=True))
        for ln in textwrap.wrap(overview, width=inner - 2):
            lines.append(pad + paint("│ ", fg=(52, 211, 153)) + paint(ln, fg=(241, 245, 249)))
        lines.append("")

    summary = str(profile.get("summary") or "").strip()
    if summary:
        lines.append(pad + paint("PROFILE SUMMARY", fg=(56, 189, 248), bold=True))
        for ln in textwrap.wrap(summary, width=inner - 2):
            lines.append(pad + paint("│ ", fg=(51, 65, 85)) + paint(ln, fg=(226, 232, 240)))
        lines.append("")

    problems = [p for p in (profile.get("problems") or []) if isinstance(p, dict)]
    if problems:
        lines.append(pad + paint("PROBLEMS OBSERVED", fg=(248, 113, 113), bold=True))
        for prob in problems:
            urg = str(prob.get("urgency") or "medium").upper()
            u_col = (248, 113, 113) if urg in ("HIGH", "CRITICAL") else (250, 204, 21) if urg == "MEDIUM" else (148, 163, 184)
            lines.append(
                pad
                + paint(f"  {urg[:4]:<4} ", fg=u_col, bold=True)
                + paint(f"{prob.get('id', '')} ", fg=(100, 116, 139))
                + paint(str(prob.get("title") or ""), fg=(248, 250, 252), bold=True)
            )
            detail = str(prob.get("detail") or "").strip()
            for ln in textwrap.wrap(detail, width=max(20, inner - 10)):
                lines.append(pad + "        " + paint(ln, fg=(148, 163, 184)))
        lines.append("")

    interests = [i for i in (profile.get("interests") or []) if isinstance(i, dict)]
    if interests:
        lines.append(pad + paint("ACTIVE INTERESTS", fg=(52, 211, 153), bold=True))
        for item in interests:
            lines.append(
                pad
                + paint("  ● ", fg=(52, 211, 153))
                + paint(f"{item.get('id', '')} ", fg=(100, 116, 139))
                + paint(str(item.get("topic") or ""), fg=(248, 250, 252), bold=True)
            )
            detail = str(item.get("detail") or "").strip()
            for ln in textwrap.wrap(detail, width=max(20, inner - 6)):
                lines.append(pad + "      " + paint(ln, fg=(148, 163, 184)))
        lines.append("")

    releases = [r for r in (digest.get("releases") or []) if isinstance(r, dict)]
    if releases:
        lines.append(pad + paint("RELEASE RADAR (SAVED & WATCHED REPOS)", fg=(250, 204, 21), bold=True))
        for rel in releases[:8]:
            rname = str(rel.get("full_name") or "")
            tag = str(rel.get("tag") or "")
            pub = str(rel.get("published_at") or "")
            rurl = str(rel.get("url") or "")
            rsum = str(rel.get("summary") or "").strip()
            linked = osc8_link(paint(f"{rname} {tag}", fg=(103, 232, 249), bold=True), rurl)
            lines.append(pad + paint("  ✦ ", fg=(74, 222, 128)) + linked + paint(f"  ({pub})", fg=(100, 116, 139)))
            if rsum:
                for ln in textwrap.wrap(rsum, width=max(20, inner - 6))[:2]:
                    lines.append(pad + "      " + paint(ln, fg=(148, 163, 184)))
        lines.append("")

    lines.append(pad + paint("OUTBOUND GITHUB QUERIES (PRIVACY AUDIT)", fg=(192, 132, 252), bold=True))
    for q in queries:
        if isinstance(q, dict):
            lang = f" [{q['language']}]" if q.get("language") else ""
            lines.append(pad + paint("  ✓ ", fg=(74, 222, 128)) + paint(str(q.get("query") or ""), fg=(103, 232, 249)) + paint(lang, fg=(100, 116, 139)))
    if rejected:
        lines.append(pad + paint(f"  ⚑ {len(rejected)} draft query/queries blocked by privacy firewall", fg=(250, 204, 21)))

    scroll = max(0, min(state.card_scroll, max(0, len(lines) - height)))
    visible = [pad_to(slice_ansi_line(ln, 0, width), width) for ln in lines[scroll : scroll + height]]
    while len(visible) < height:
        visible.append(" " * width)
    return visible[:height]


def _render_inspect_body(state: TUIState, width: int, height: int, *, now: float = 0.0) -> list[str]:
    """Live Repo Inspector drawer showing file tree, release/health stats, and full README."""
    rec = state.current_rec()
    if rec is None:
        return [" " * width] * height

    full_name = str(rec.get("full_name") or "")
    url = str(rec.get("url") or f"https://github.com/{full_name}")
    cache_key = full_name.lower()
    with state._bg_lock:
        is_loading = cache_key in state.inspect_loading
        load_error = state.inspect_errors.get(cache_key)
        details = dict(state.inspect_cache.get(cache_key) or {})

    inner = min(96, width - 4)
    left_pad = " " * max(2, (width - inner) // 2)
    lines: list[str] = [""]

    title = paint("REPO INSPECTOR  ", fg=(56, 189, 248), bold=True) + osc8_link(
        paint(full_name, fg=(248, 250, 252), bold=True), url
    )
    hint = paint("j/k scroll  ·  r/Esc back", fg=(100, 116, 139))
    gap = inner - visible_len(title) - visible_len(hint)
    lines.append(left_pad + (f"{title}{' ' * gap}{hint}" if gap >= 2 else title))
    lines.append(left_pad + gradient_rule(inner, (56, 189, 248), (129, 140, 248), ch="─", shimmer=False))

    if is_loading:
        spinner = SPINNER_FRAMES[int(now * 10) % len(SPINNER_FRAMES)]
        wave = gradient_rule(
            max(20, inner - 4),
            (56, 189, 248),
            (129, 140, 248),
            phase=(now * 0.55) % 1.0,
            ch="━",
            shimmer=state.anim_enabled,
        )
        lines.extend(
            [
                "",
                left_pad + paint(f"  {spinner} Fetching README, file tree & latest release from GitHub…", fg=(56, 189, 248), bold=True),
                "",
                left_pad + "  " + wave,
                "",
                left_pad + paint("  Press r or Esc anytime to return to the card deck.", fg=(100, 116, 139)),
            ]
        )
        visible = [pad_to(slice_ansi_line(ln, 0, width), width) for ln in lines[:height]]
        while len(visible) < height:
            visible.append(" " * width)
        return visible[:height]

    if load_error and not details:
        lines.extend(
            [
                "",
                left_pad + paint(f"  ✗ Could not load repo details: {load_error}", fg=(248, 113, 113), bold=True),
                left_pad + paint("  Press r to return, or o/Enter to open on GitHub.", fg=(148, 163, 184)),
            ]
        )
        visible = [pad_to(slice_ansi_line(ln, 0, width), width) for ln in lines[:height]]
        while len(visible) < height:
            visible.append(" " * width)
        return visible[:height]

    lang = str(details.get("language") or rec.get("language") or "—")
    stars = details.get("stars") or rec.get("stars") or 0
    forks = details.get("forks") or 0
    issues = details.get("open_issues") or 0
    lic = str(details.get("license_name") or "—")
    pushed = str(details.get("pushed_at") or "—")
    rel = details.get("latest_release")

    meta_parts = [
        paint(f"● {lang}", fg=(56, 189, 248), bold=True),
        paint(f"★ {int(stars):,}", fg=(250, 204, 21), bold=True),
        paint(f"forks {int(forks):,}", fg=(148, 163, 184)),
        paint(f"issues {int(issues):,}", fg=(148, 163, 184)),
        paint(f"license {lic}", fg=(148, 163, 184)),
        paint(f"pushed {pushed}", fg=(74, 222, 128)),
    ]
    if isinstance(rel, dict) and rel.get("tag"):
        meta_parts.append(paint(f"release {rel['tag']} ({rel.get('published_at', '')})", fg=(192, 132, 252), bold=True))

    sep_dot = paint("  ·  ", fg=(71, 85, 105))
    cur = meta_parts[0]
    for part in meta_parts[1:]:
        if visible_len(cur) + visible_len(sep_dot) + visible_len(part) <= inner:
            cur += sep_dot + part
        else:
            lines.append(left_pad + cur)
            cur = part
    lines.append(left_pad + cur)
    lines.append("")

    tree = details.get("tree") if isinstance(details.get("tree"), list) else []
    if tree:
        lines.append(left_pad + paint("TOP-LEVEL FILES", fg=(148, 163, 184), bold=True))
        cols_n = 3 if inner >= 78 else 2
        col_w = inner // cols_n
        row_buf: list[str] = []
        for entry in tree:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "")
            is_dir = entry.get("type") == "dir"
            icon = paint("▸ ", fg=(56, 189, 248)) if is_dir else paint("· ", fg=(100, 116, 139))
            label = paint(truncate_plain(name + ("/" if is_dir else ""), col_w - 4), fg=(226, 232, 240) if is_dir else (148, 163, 184), bold=is_dir)
            row_buf.append(pad_to(icon + label, col_w))
            if len(row_buf) == cols_n:
                lines.append(left_pad + "".join(row_buf))
                row_buf = []
        if row_buf:
            lines.append(left_pad + "".join(row_buf))
        lines.append("")

    readme_raw = str(details.get("readme") or "")
    lines.append(left_pad + paint("README", fg=(52, 211, 153), bold=True))
    if readme_raw:
        # Clean markdown lightly while preserving headings and paragraph structure
        for raw_line in readme_raw.splitlines()[:220]:
            stripped = raw_line.strip()
            if stripped.startswith("[![") or stripped.startswith("![") or stripped.startswith("<img"):
                continue
            if stripped.startswith("#"):
                heading = stripped.lstrip("#").strip()
                if heading:
                    lines.append("")
                    lines.append(left_pad + paint(truncate_plain(heading, inner), fg=(248, 250, 252), bold=True))
                continue
            cleaned = re.sub(r"<[^>]+>", " ", stripped)
            cleaned = re.sub(r"\s+", " ", cleaned).strip()
            if not cleaned:
                if lines and lines[-1] != "":
                    lines.append("")
                continue
            for wrapped in textwrap.wrap(cleaned, width=inner):
                lines.append(left_pad + highlight_inline_code(wrapped, base_fg=(203, 213, 225)))
    else:
        fallback = str(rec.get("description") or "No README available.")
        lines.append(left_pad + paint(fallback, fg=(148, 163, 184)))

    scroll = max(0, min(state.card_scroll, max(0, len(lines) - height)))
    visible = [pad_to(slice_ansi_line(ln, 0, width), width) for ln in lines[scroll : scroll + height]]
    while len(visible) < height:
        visible.append(" " * width)
    return visible[:height]


def build_eval_prompt(rec: dict[str, object], state: TUIState) -> str:
    """Build a ready-to-paste evaluation prompt comparing this repo against the user's matched problems."""
    full_name = str(rec.get("full_name") or "")
    url = str(rec.get("url") or f"https://github.com/{full_name}")
    matched_lines: list[str] = []
    for mid in rec.get("matched_ids") or []:
        if isinstance(mid, str):
            resolved = state.lookup_profile_item(mid)
            if resolved:
                matched_lines.append(f"- ({mid}) {resolved[1]}")
    matched_block = "\n".join(matched_lines) if matched_lines else "- General fit for recent work"
    why = str(rec.get("why_it_helps") or "").strip()
    try_next = str(rec.get("how_to_try") or "").strip()
    return (
        f"Evaluate {full_name} ({url}) for my codebase.\n\n"
        f"Quick shallow clone:\n  git clone --depth 1 {url} /tmp/eval-{full_name.split('/')[-1]}\n\n"
        f"Problems / interests to check it against:\n{matched_block}\n\n"
        f"Why it was flagged:\n{why}\n\n"
        f"Suggested starting point:\n{try_next or 'Inspect README and core implementation.'}\n\n"
        "Give me a blunt verdict: adopt, borrow a pattern, or skip — with concrete file:line evidence."
    )


def _render_eval_body(state: TUIState, width: int, height: int) -> list[str]:
    """Display the full agent evaluation brief (also copied to clipboard)."""
    rec = state.current_rec()
    if rec is None:
        return [" " * width] * height

    full_name = str(rec.get("full_name") or "")
    url = str(rec.get("url") or f"https://github.com/{full_name}")
    brief = state.eval_prompt_text or build_eval_prompt(rec, state)

    box_w = min(96, width - 4)
    inner = max(36, box_w - 4)
    left_pad = " " * max(0, (width - box_w) // 2)
    grad_a: RGB = (16, 185, 129)
    grad_b: RGB = (56, 189, 248)

    status_pill = (
        paint(" ✓ COPIED TO CLIPBOARD ", fg=(9, 13, 18), bg=(52, 211, 153), bold=True)
        if state.eval_copied
        else paint(" COPY FROM SCREEN ", fg=(9, 13, 18), bg=(250, 204, 21), bold=True)
    )
    title_left = (
        paint("EVAL BRIEF  ", fg=(52, 211, 153), bold=True)
        + osc8_link(paint(full_name, fg=(248, 250, 252), bold=True), url)
    )
    gap = inner - visible_len(title_left) - visible_len(status_pill)
    head_row = f"{title_left}{' ' * gap}{status_pill}" if gap >= 2 else title_left

    content: list[str] = []
    for raw_line in brief.splitlines():
        if not raw_line.strip():
            content.append("")
            continue
        if raw_line.startswith("  git clone "):
            cmd = raw_line.strip()
            for wrapped in textwrap.wrap(cmd, width=max(20, inner - 4)):
                content.append("  " + paint(f" {wrapped} ", fg=(103, 232, 249), bg=(23, 37, 54), bold=True))
        elif raw_line.endswith(":") and not raw_line.startswith(" "):
            content.append(paint(raw_line, fg=(56, 189, 248), bold=True))
        elif raw_line.startswith("- "):
            for i, wrapped in enumerate(textwrap.wrap(raw_line[2:], width=max(20, inner - 4))):
                prefix = paint("  ▸ ", fg=(52, 211, 153), bold=True) if i == 0 else "    "
                content.append(prefix + paint(wrapped, fg=(226, 232, 240)))
        else:
            for wrapped in textwrap.wrap(raw_line, width=inner):
                content.append(highlight_inline_code(wrapped, base_fg=(226, 232, 240)))

    card_max_h = max(14, height - 2)
    natural_h = 5 + len(content) + 2
    box_h = min(card_max_h, max(14, natural_h))
    max_content = max(4, box_h - 6)
    scroll = max(0, min(state.card_scroll, max(0, len(content) - max_content)))
    visible_content = content[scroll : scroll + max_content]
    while len(visible_content) < max_content:
        visible_content.append("")

    hint_left = paint("Paste into Claude Code, OMP, or Codex to vet this repo", fg=(148, 163, 184))
    hint_right = paint("c copy again  ·  j/k scroll  ·  e/Esc back", fg=(100, 116, 139))
    hgap = inner - visible_len(hint_left) - visible_len(hint_right)
    footer_row = f"{hint_left}{' ' * hgap}{hint_right}" if hgap >= 2 else hint_right

    box_lines = [
        paint("╭", fg=grad_a)
        + gradient_rule(box_w - 2, grad_a, grad_b, phase=state.shimmer_phase, ch="─", shimmer=state.anim_enabled)
        + paint("╮", fg=grad_b),
        f"{paint('│', fg=grad_a)} {pad_to(slice_ansi_line(head_row, 0, inner), inner)} {paint('│', fg=grad_b)}",
        paint("├", fg=grad_a)
        + gradient_rule(box_w - 2, (51, 65, 85), (71, 85, 105), ch="─", shimmer=False)
        + paint("┤", fg=grad_b),
    ]
    for row in visible_content:
        clipped = slice_ansi_line(row, 0, inner) if visible_len(row) > inner else pad_to(row, inner)
        box_lines.append(f"{paint('│', fg=grad_a)} {clipped} {paint('│', fg=grad_b)}")
    box_lines.append(f"{paint('│', fg=grad_a)} {pad_to(slice_ansi_line(footer_row, 0, inner), inner)} {paint('│', fg=grad_b)}")
    box_lines.append(
        paint("╰", fg=grad_a)
        + gradient_rule(box_w - 2, grad_a, grad_b, phase=(state.shimmer_phase + 0.5) % 1.0, ch="─", shimmer=state.anim_enabled)
        + paint("╯", fg=grad_b)
    )

    top_pad = max(0, (height - len(box_lines)) // 2)
    rows = [" " * width] * top_pad
    for ln in box_lines:
        rows.append(pad_to(left_pad + ln, width))
    while len(rows) < height:
        rows.append(" " * width)
    return rows[:height]


def _overlay_modal_box(
    rows: list[str],
    box_lines: list[str],
    box_w: int,
    width: int,
    height: int,
) -> list[str]:
    start_y = max(1, (height - len(box_lines)) // 2)
    start_x = max(0, (width - box_w) // 2)
    # Softly dim backdrop lines behind the modal for crisp visual depth
    out = [
        paint(strip_ansi(line), fg=(51, 65, 85)) if line.strip() else line
        for line in rows
    ]
    for i, b_line in enumerate(box_lines):
        y = start_y + i
        if 0 <= y < len(out):
            out[y] = pad_to((" " * start_x) + b_line, width)
    return out


def _overlay_refresh_prompt(
    rows: list[str],
    state: TUIState,
    width: int,
    height: int,
) -> list[str]:
    """Fancy animated modal prompting to refresh a stale/older digest (or first run)."""
    has_digests = bool(state.digests)
    box_w = min(72, width - 4)
    inner = max(36, box_w - 4)
    grad_a: RGB = (250, 204, 21) if has_digests else (56, 189, 248)
    grad_b: RGB = (56, 189, 248) if has_digests else (168, 85, 247)

    if has_digests:
        badge = paint(" ✦ UPDATE AVAILABLE ", fg=(9, 13, 18), bg=(250, 204, 21), bold=True)
        headline = paint(f"Digest {state.current_date} can be refreshed", fg=(248, 250, 252), bold=True)
        reason_line = str(state.stale_reason or "A newer digest is available.")
        detail = (
            "Refresh now to pull fresh GitHub Trending, Show HN threads, "
            "Release Radar updates, and your latest taste feedback."
        )
    else:
        badge = paint(" ◆ FIRST RUN ", fg=(9, 13, 18), bg=(56, 189, 248), bold=True)
        headline = paint("No hubbahubba digest found yet", fg=(248, 250, 252), bold=True)
        reason_line = "Generate your first digest right inside the TUI."
        detail = (
            "Scans your recent activity, scrubs outbound queries through the local "
            "privacy firewall, and ranks trending GitHub + Show HN repos."
        )

    btn_primary = paint("  ↵ / R  Refresh now  ", fg=(9, 13, 18), bg=(52, 211, 153), bold=True)
    if has_digests:
        btn_secondary = paint("  Esc / b  Browse cached  ", fg=(226, 232, 240), bg=(30, 41, 59), bold=True)
    else:
        btn_secondary = paint("  q  Quit  ", fg=(203, 213, 225), bg=(30, 41, 59), bold=True)
    buttons = f"{btn_primary}    {btn_secondary}"
    btn_pad = " " * max(0, (inner - visible_len(buttons)) // 2)

    content: list[str] = [
        f"{badge}  {headline}",
        "__DIV__",
        "",
        paint("  ▸ ", fg=grad_a, bold=True) + paint(truncate_plain(reason_line, inner - 4), fg=(250, 204, 21) if has_digests else (103, 232, 249), bold=True),
        "",
    ]
    for ln in textwrap.wrap(detail, width=max(24, inner - 4)):
        content.append("  " + paint(ln, fg=(203, 213, 225)))
    content.extend(["", btn_pad + buttons, ""])

    shimmer = state.anim_enabled
    box: list[str] = [
        paint("╭", fg=grad_a)
        + gradient_rule(box_w - 2, grad_a, grad_b, phase=state.shimmer_phase, ch="─", shimmer=shimmer)
        + paint("╮", fg=grad_b)
    ]
    for item in content:
        if item == "__DIV__":
            box.append(
                paint("├", fg=grad_a)
                + gradient_rule(box_w - 2, (51, 65, 85), (71, 85, 105), ch="─", shimmer=False)
                + paint("┤", fg=grad_b)
            )
        else:
            clipped = slice_ansi_line(item, 0, inner) if visible_len(item) > inner else pad_to(item, inner)
            box.append(f"{paint('│', fg=grad_a)} {clipped} {paint('│', fg=grad_b)}")
    box.append(
        paint("╰", fg=grad_a)
        + gradient_rule(box_w - 2, grad_a, grad_b, phase=(state.shimmer_phase + 0.5) % 1.0, ch="─", shimmer=shimmer)
        + paint("╯", fg=grad_b)
    )
    # Register clickable modal button hitboxes (replacing underlying hitboxes while modal is up)
    state.hitboxes.clear()
    start_y = max(1, (height - len(box)) // 2)
    start_x = max(0, (width - box_w) // 2)
    btn_row_1based = start_y + len(box) - 2  # row containing buttons (1-based)
    p_start = start_x + 2 + len(btn_pad) + 1
    p_end = p_start + visible_len(btn_primary) - 1
    s_start = p_end + 5  # "    " gap
    s_end = s_start + visible_len(btn_secondary) - 1
    state.hitboxes.append((btn_row_1based, p_start, p_end, "enter"))
    state.hitboxes.append((btn_row_1based, s_start, s_end, "esc" if has_digests else "q"))
    return _overlay_modal_box(rows, box, box_w, width, height)


def _overlay_refresh_progress(
    rows: list[str],
    state: TUIState,
    width: int,
    height: int,
    now: float,
) -> list[str]:
    """Live animated in-TUI pipeline refresh progress modal."""
    job = state.refresh_job
    if job is None:
        return rows
    stages, notes, done, error = job.snapshot()
    box_w = min(78, width - 4)
    inner = max(40, box_w - 4)

    grad_a: RGB = (248, 113, 113) if error else (16, 185, 129)
    grad_b: RGB = (250, 204, 21) if error else (56, 189, 248)
    spinner = SPINNER_FRAMES[int(now * 10) % len(SPINNER_FRAMES)]
    total_elapsed = max(0.0, now - job.started_at)

    if error:
        badge = paint(" ✗ REFRESH FAILED ", fg=(9, 13, 18), bg=(248, 113, 113), bold=True)
        right = paint(f"{total_elapsed:.1f}s", fg=(148, 163, 184))
    else:
        badge = paint(f" {spinner} REFRESHING DIGEST ", fg=(9, 13, 18), bg=(56, 189, 248), bold=True)
        right = paint(f"elapsed {total_elapsed:.1f}s", fg=(148, 163, 184))
    hgap = inner - visible_len(badge) - visible_len(right)
    header = f"{badge}{' ' * max(2, hgap)}{right}"

    # Animated traveling wave progress bar
    bar_w = max(20, inner - 2)
    wave_bar = " " + gradient_rule(
        bar_w,
        grad_a,
        grad_b,
        phase=(now * 0.55) % 1.0,
        ch="━",
        shimmer=state.anim_enabled and not error,
    )

    content: list[str] = [header, "__DIV__", "", wave_bar, ""]

    expected_labels = [
        (1, 3, "Collecting activity corpus & extracting profile"),
        (2, 3, "Fetching GitHub Trending, Search & HN threads"),
        (3, 3, "Ranking candidates against your profile"),
    ]
    by_idx = {int(s["index"]): s for s in stages}
    for idx, total, default_lbl in expected_labels:
        st = by_idx.get(idx)
        if st is None:
            line = (
                paint("  ○ ", fg=(71, 85, 105))
                + paint(f"[{idx}/{total}] ", fg=(71, 85, 105))
                + paint(default_lbl, fg=(100, 116, 139))
            )
        else:
            status = str(st.get("status") or "running")
            lbl = truncate_plain(str(st.get("label") or default_lbl), inner - 22)
            if status == "done":
                el = float(st.get("elapsed") or 0.0)
                line = (
                    paint("  ✓ ", fg=(74, 222, 128), bold=True)
                    + paint(f"[{idx}/{total}] ", fg=(52, 211, 153), bold=True)
                    + paint(lbl, fg=(226, 232, 240))
                    + paint(f"  {el:.1f}s", fg=(100, 116, 139))
                )
            elif status == "error":
                line = (
                    paint("  ✗ ", fg=(248, 113, 113), bold=True)
                    + paint(f"[{idx}/{total}] ", fg=(248, 113, 113), bold=True)
                    + paint(lbl, fg=(248, 113, 113))
                )
            else:
                el = max(0.0, now - float(st.get("started_at") or now))
                line = (
                    paint(f"  {spinner} ", fg=(56, 189, 248), bold=True)
                    + paint(f"[{idx}/{total}] ", fg=(56, 189, 248), bold=True)
                    + paint(lbl, fg=(248, 250, 252), bold=True)
                    + paint(f"  {el:.1f}s", fg=(56, 189, 248))
                )
        content.append(line)

    if notes and not error:
        content.append("")
        content.append("  " + paint(truncate_plain(notes[-1], inner - 4), fg=(148, 163, 184), italic=True))

    err_pad = ""
    retry_btn = ""
    back_btn = ""
    if error:
        content.append("")
        for ln in textwrap.wrap(error, width=max(24, inner - 4))[:3]:
            content.append("  " + paint(ln, fg=(248, 113, 113)))
        content.append("")
        retry_btn = paint("  R  Retry  ", fg=(9, 13, 18), bg=(52, 211, 153), bold=True)
        back_btn = paint("  Esc  Back  ", fg=(226, 232, 240), bg=(30, 41, 59), bold=True)
        btns = f"{retry_btn}   {back_btn}"
        err_pad = " " * max(0, (inner - visible_len(btns)) // 2)
        content.append(err_pad + btns)
    else:
        content.append("")
        content.append(
            "  " + paint("Running locally in background — results will slide in automatically", fg=(100, 116, 139))
        )

    content.append("")
    shimmer = state.anim_enabled and not error
    box = [
        paint("╭", fg=grad_a)
        + gradient_rule(box_w - 2, grad_a, grad_b, phase=state.shimmer_phase, ch="─", shimmer=shimmer)
        + paint("╮", fg=grad_b)
    ]
    for item in content:
        if item == "__DIV__":
            box.append(
                paint("├", fg=grad_a)
                + gradient_rule(box_w - 2, (51, 65, 85), (71, 85, 105), ch="─", shimmer=False)
                + paint("┤", fg=grad_b)
            )
        else:
            clipped = slice_ansi_line(item, 0, inner) if visible_len(item) > inner else pad_to(item, inner)
            box.append(f"{paint('│', fg=grad_a)} {clipped} {paint('│', fg=grad_b)}")
    box.append(
        paint("╰", fg=grad_a)
        + gradient_rule(box_w - 2, grad_a, grad_b, phase=(state.shimmer_phase + 0.5) % 1.0, ch="─", shimmer=shimmer)
        + paint("╯", fg=grad_b)
    )
    # Replace underlying hitboxes while progress modal is active; expose Retry/Back on error
    state.hitboxes.clear()
    if error:
        start_y = max(1, (height - len(box)) // 2)
        start_x = max(0, (width - box_w) // 2)
        btn_row_1based = start_y + len(box) - 2
        r_start = start_x + 2 + len(err_pad) + 1
        r_end = r_start + visible_len(retry_btn) - 1
        b_start = r_end + 4  # "   " gap
        b_end = b_start + visible_len(back_btn) - 1
        state.hitboxes.append((btn_row_1based, r_start, r_end, "R"))
        state.hitboxes.append((btn_row_1based, b_start, b_end, "esc"))
    return _overlay_modal_box(rows, box, box_w, width, height)


def _overlay_help(rows: list[str], width: int, height: int) -> list[str]:
    box_w = min(68, width - 4)
    entries = [
        ("← / →  or  h / l  or  Tab", "Slide to previous / next card"),
        ("1 - 9", "Jump directly to card #"),
        ("↑ / ↓  or  j / k", "Scroll card / inspector / list"),
        ("Enter  or  o", "Open repository in browser"),
        ("n", "Open Hacker News thread (when present)"),
        ("r", "Live Repo Inspector (README, file tree, release)"),
        ("*", "Star repository directly on GitHub"),
        ("e", "Copy agent evaluation brief (+ shallow clone)"),
        ("s", "Save / bookmark repository"),
        ("x  /  d", "Instant dismiss  /  dismiss with reason"),
        ("u", "Undo last dismissal"),
        ("c", "Copy repository URL to clipboard"),
        ("v", "Toggle Carousel Deck ↔ Split List"),
        ("f", "Filter by bucket (All/Problem/Interest/Wildcard/Saved)"),
        ("p", "Toggle Profile, Release Radar & Privacy Audit"),
        ("R", "Refresh digest now (rerun pipeline in place)"),
        ("[ / ]", "Step to older / newer digest date"),
        ("?  or  Esc  or  q", "Close help / back / quit"),
    ]
    inner = box_w - 4
    box: list[str] = [
        paint("╭", fg=(56, 189, 248))
        + gradient_rule(box_w - 2, (56, 189, 248), (192, 132, 252), ch="─", shimmer=False)
        + paint("╮", fg=(192, 132, 252)),
        paint("│", fg=(56, 189, 248))
        + " "
        + pad_to(paint("KEYBOARD SHORTCUTS", fg=(248, 250, 252), bold=True), inner)
        + " "
        + paint("│", fg=(192, 132, 252)),
        paint("├", fg=(56, 189, 248))
        + gradient_rule(box_w - 2, (51, 65, 85), (71, 85, 105), ch="─", shimmer=False)
        + paint("┤", fg=(192, 132, 252)),
    ]
    for key_lbl, desc in entries:
        line = paint(f"{key_lbl:<26}", fg=(103, 232, 249), bold=True) + paint(desc, fg=(226, 232, 240))
        box.append(
            paint("│", fg=(56, 189, 248))
            + " "
            + pad_to(slice_ansi_line(line, 0, inner), inner)
            + " "
            + paint("│", fg=(192, 132, 252))
        )
    box.append(
        paint("╰", fg=(56, 189, 248))
        + gradient_rule(box_w - 2, (56, 189, 248), (192, 132, 252), ch="─", shimmer=False)
        + paint("╯", fg=(192, 132, 252))
    )

    start_y = max(1, (height - len(box)) // 2)
    start_x = max(0, (width - box_w) // 2)
    out = list(rows)
    for i, b_line in enumerate(box):
        y = start_y + i
        if 0 <= y < len(out):
            out[y] = pad_to((" " * start_x) + b_line, width)
    return out


def render_frame(state: TUIState, width: int, height: int, *, now: float | None = None) -> str:
    """Render a complete screen buffer for (width x height)."""
    ts = time.monotonic() if now is None else now
    width = max(60, width)
    height = max(18, height)
    state.hitboxes.clear()

    top = _render_top_bar(state, width)
    footer = _render_footer(state, width, ts)
    body_h = max(10, height - len(top) - len(footer))

    if state.view_mode == "profile":
        body = _render_profile_body(state, width, body_h)
    elif state.view_mode == "inspect":
        body = _render_inspect_body(state, width, body_h, now=ts)
    elif state.view_mode == "eval":
        body = _render_eval_body(state, width, body_h)
    elif state.view_mode == "split":
        body = _render_split_body(state, width, body_h, ts)
        # Register split-list row hitboxes (body starts at 1-based row len(top)+1; list items start at +2)
        list_w = max(28, min(38, width // 3))
        for idx in range(len(state.visible_recs())):
            row_1based = len(top) + 3 + idx
            if row_1based <= len(top) + body_h:
                state.hitboxes.append((row_1based, 1, list_w, f"jump:{idx}"))
    else:
        body = _render_carousel_body(state, width, body_h, ts, top_offset=len(top))

    rows = top + body + footer
    if state.refresh_job is not None:
        rows = _overlay_refresh_progress(rows, state, width, height, ts)
    elif state.refresh_prompt:
        rows = _overlay_refresh_prompt(rows, state, width, height)
    elif state.show_help:
        rows = _overlay_help(rows, width, height)

    return "\r\n".join(rows[:height])


def load_all_digests(digests_dir: Path, target_date: str | None = None) -> tuple[list[tuple[str, dict[str, object]]], int]:
    if not digests_dir.is_dir():
        return [], 0
    files = sorted(digests_dir.glob("????-??-??.json"), reverse=True)
    digests: list[tuple[str, dict[str, object]]] = []
    start_idx = 0
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            dt = str(data.get("date") or path.stem)
            if target_date and dt == target_date:
                start_idx = len(digests)
            digests.append((dt, data))
    return digests, start_idx


def _copy_to_clipboard(text: str) -> bool:
    for cmd in (["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"]):
        if shutil.which(cmd[0]):
            try:
                proc = subprocess.run(cmd, input=text, text=True, capture_output=True, timeout=3, check=False)
                if proc.returncode == 0:
                    return True
            except (OSError, subprocess.TimeoutExpired):
                pass
    return False


def _open_url(url: str) -> bool:
    if sys.platform == "darwin" and shutil.which("open"):
        try:
            subprocess.Popen(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except OSError:
            pass
    try:
        return bool(webbrowser.open(url))
    except Exception:
        return False


def _resolve_click(key: str, state: TUIState) -> str | None:
    if not key.startswith("click:"):
        return None
    parts = key.split(":")
    if len(parts) != 3:
        return None
    try:
        col, row = int(parts[1]), int(parts[2])
    except ValueError:
        return None
    for h_row, x1, x2, action in state.hitboxes:
        if row == h_row and x1 <= col <= x2:
            return action
    return None


def handle_key(
    key: str,
    state: TUIState,
    store: StateStore | None,
    *,
    now: float,
    opener=_open_url,
    copier=_copy_to_clipboard,
    starrer=None,
    inspector=None,
    refresher=None,
    async_actions: bool = False,
) -> bool:
    """Process one logical key or mouse click event. Returns False to exit the TUI."""
    raw_click = key.startswith("click:")
    if raw_click:
        if state.show_help:
            state.show_help = False
            return True
        mapped = _resolve_click(key, state)
        if not mapped:
            return True
        key = mapped

    if state.refresh_job is not None:
        if key == "ctrl-c":
            return False
        if state.refresh_job.error:
            if key in ("r", "R", "enter"):
                state.refresh_job = None
                if refresher is not None:
                    state.refresh_job = refresher()
                else:
                    state.refresh_requested = True
                return True
            if key in ("esc", "q"):
                state.refresh_job = None
                return bool(state.digests)
        return True

    if state.refresh_prompt:
        if key == "ctrl-c":
            return False
        if key in ("enter", "r", "R", "y", "Y"):
            state.refresh_prompt = False
            if refresher is not None:
                state.refresh_job = refresher()
            else:
                state.refresh_requested = True
            return True
        if key in ("esc", "n", "N", "b", "B", " "):
            state.refresh_prompt = False
            return bool(state.digests)
        if key == "q":
            return False
        return True

    if state.dismiss_prompt_repo:
        target_repo = state.dismiss_prompt_repo
        if key in ("esc", "q"):
            state.dismiss_prompt_repo = None
            state.set_toast("Dismiss cancelled", now, color=(148, 163, 184))
            return True
        if key in DISMISS_REASONS or key == "enter":
            reason = DISMISS_REASONS.get(key, "")
            lowered = target_repo.lower()
            state.dismissed_repos.add(lowered)
            state.undo_stack.append(lowered)
            if store is not None:
                store.dismiss(target_repo, reason=reason)
            state.dismiss_prompt_repo = None
            state.clamp_selection()
            state.trigger_slide(1, now)
            suffix = f" ({reason})" if reason else ""
            state.set_toast(f"Dismissed {target_repo}{suffix} — press u to undo", now, color=(248, 113, 113))
            return True
        return True

    if state.show_help:
        if key in ("?", "esc", "q", "enter", " "):
            state.show_help = False
            return True
        return True

    if key.startswith("tab:"):
        target_tab = key.split(":", 1)[1]
        if target_tab == "inspect":
            if state.view_mode != "inspect":
                return handle_key(
                    "r",
                    state,
                    store,
                    now=now,
                    opener=opener,
                    copier=copier,
                    starrer=starrer,
                    inspector=inspector,
                    refresher=refresher,
                    async_actions=async_actions,
                )
            return True
        if target_tab in ("carousel", "split", "profile"):
            state.view_mode = target_tab
            state.card_scroll = 0
            if target_tab in ("carousel", "split"):
                state.trigger_slide(1, now)
        return True

    if key.startswith("jump:"):
        try:
            idx = int(key.split(":", 1)[1])
        except ValueError:
            return True
        recs = state.visible_recs()
        if 0 <= idx < len(recs):
            if state.view_mode in ("profile", "inspect", "eval"):
                state.view_mode = "carousel"
            if idx != state.selected_idx:
                direction = 1 if idx > state.selected_idx else -1
                state.selected_idx = idx
                state.trigger_slide(direction, now)
        return True

    if key == "R":
        if refresher is not None:
            state.refresh_job = refresher()
            return True
        state.refresh_requested = True
        return False

    if key in ("q", "ctrl-c"):
        return False
    if key == "esc":
        if state.view_mode in ("inspect", "eval"):
            state.view_mode = state.prev_view_mode
            state.card_scroll = 0
            return True
        if state.view_mode != "carousel":
            state.view_mode = "carousel"
            state.card_scroll = 0
            return True
        return False
    if key == "?":
        state.show_help = True
        return True

    if key == "v":
        state.view_mode = "split" if state.view_mode == "carousel" else "carousel"
        state.trigger_slide(1, now)
        return True
    if key == "p":
        state.view_mode = "carousel" if state.view_mode == "profile" else "profile"
        state.card_scroll = 0
        return True

    if key == "f":
        state.filter_idx = (state.filter_idx + 1) % len(FILTER_MODES)
        state.selected_idx = 0
        state.trigger_slide(1, now)
        state.set_toast(f"Filter: {FILTER_LABELS[state.active_filter]}", now)
        return True

    if key in ("[", "]") and len(state.digests) > 1:
        delta = 1 if key == "[" else -1
        new_idx = (state.digest_idx + delta) % len(state.digests)
        state.digest_idx = new_idx
        state.selected_idx = 0
        state.trigger_slide(delta, now)
        state.set_toast(f"Loaded digest {state.current_date}", now)
        return True

    recs = state.visible_recs()

    if key in ("right", "l", "tab", " ") and state.view_mode not in ("profile", "inspect", "eval"):
        if len(recs) > 1:
            state.selected_idx = (state.selected_idx + 1) % len(recs)
            state.trigger_slide(1, now)
        return True

    if key in ("left", "h", "shift-tab") and state.view_mode not in ("profile", "inspect", "eval"):
        if len(recs) > 1:
            state.selected_idx = (state.selected_idx - 1) % len(recs)
            state.trigger_slide(-1, now)
        return True

    if key in ("down", "j"):
        if state.view_mode == "split" and len(recs) > 1:
            state.selected_idx = (state.selected_idx + 1) % len(recs)
            state.trigger_slide(1, now)
        else:
            state.card_scroll += 3 if state.view_mode in ("inspect", "eval") else 2
        return True

    if key in ("up", "k"):
        if state.view_mode == "split" and len(recs) > 1:
            state.selected_idx = (state.selected_idx - 1) % len(recs)
            state.trigger_slide(-1, now)
        else:
            state.card_scroll = max(0, state.card_scroll - (3 if state.view_mode in ("inspect", "eval") else 2))
        return True

    if len(key) == 1 and "1" <= key <= "9" and state.view_mode not in ("profile", "inspect", "eval"):
        idx = int(key) - 1
        if 0 <= idx < len(recs) and idx != state.selected_idx:
            direction = 1 if idx > state.selected_idx else -1
            state.selected_idx = idx
            state.trigger_slide(direction, now)
        return True

    rec = state.current_rec()
    if rec is None:
        if key == "u" and state.undo_stack:
            restored = state.undo_stack.pop()
            state.dismissed_repos.discard(restored)
            if store is not None:
                store.undismiss(restored)
            state.set_toast(f"Restored {restored}", now, color=(74, 222, 128))
        return True

    full_name = str(rec.get("full_name") or "")
    url = str(rec.get("url") or f"https://github.com/{full_name}")

    if key == "r":
        if state.view_mode == "inspect":
            state.view_mode = state.prev_view_mode
            state.card_scroll = 0
            return True
        cache_key = full_name.lower()
        state.prev_view_mode = state.view_mode if state.view_mode in ("carousel", "split") else "carousel"
        state.view_mode = "inspect"
        state.card_scroll = 0
        with state._bg_lock:
            already_cached = cache_key in state.inspect_cache
            already_loading = cache_key in state.inspect_loading
        if not already_cached and not already_loading and inspector is not None:
            if async_actions:
                with state._bg_lock:
                    state.inspect_loading.add(cache_key)
                    state.inspect_errors.pop(cache_key, None)

                def _fetch_inspect(repo_name: str = full_name, ckey: str = cache_key) -> None:
                    try:
                        data = inspector(repo_name)
                        with state._bg_lock:
                            state.inspect_cache[ckey] = data
                    except Exception as exc:
                        with state._bg_lock:
                            state.inspect_errors[ckey] = str(exc)
                    finally:
                        with state._bg_lock:
                            state.inspect_loading.discard(ckey)

                threading.Thread(target=_fetch_inspect, daemon=True).start()
            else:
                try:
                    data = inspector(full_name)
                    with state._bg_lock:
                        state.inspect_cache[cache_key] = data
                except Exception as exc:
                    state.view_mode = state.prev_view_mode
                    state.set_toast(f"Inspect failed: {exc}", now, color=(248, 113, 113))
        return True

    if key == "*":
        if starrer is None:
            state.set_toast("GitHub starring unavailable in offline mode", now, color=(250, 204, 21))
            return True
        cache_key = full_name.lower()
        if async_actions:
            with state._bg_lock:
                if cache_key in state.star_loading:
                    return True
                state.star_loading.add(cache_key)
            state.set_toast(f"Starring {full_name} on GitHub…", now, color=(56, 189, 248), duration=4.0)

            def _do_star(repo_name: str = full_name, ckey: str = cache_key) -> None:
                try:
                    ok, msg = starrer(repo_name)
                except Exception as exc:
                    ok, msg = False, str(exc)
                ts_done = time.monotonic()
                with state._bg_lock:
                    state.star_loading.discard(ckey)
                    if ok:
                        state.starred_repos.add(ckey)
                if ok and store is not None:
                    try:
                        store.record_starred(repo_name)
                    except Exception:
                        pass
                state.set_toast(
                    f"★ {msg}" if ok else f"Star failed: {msg}",
                    ts_done,
                    color=(251, 146, 60) if ok else (248, 113, 113),
                    duration=3.0,
                )

            threading.Thread(target=_do_star, daemon=True).start()
            return True

        ok, msg = starrer(full_name)
        if ok:
            state.starred_repos.add(cache_key)
            if store is not None:
                store.record_starred(full_name)
            state.set_toast(f"★ {msg}", now, color=(251, 146, 60))
        else:
            state.set_toast(f"Star failed: {msg}", now, color=(248, 113, 113))
        return True

    if key == "e":
        if state.view_mode == "eval":
            state.view_mode = state.prev_view_mode
            state.card_scroll = 0
            return True
        brief = build_eval_prompt(rec, state)
        copied = copier(brief)
        state.eval_prompt_text = brief
        state.eval_copied = copied
        state.prev_view_mode = state.view_mode if state.view_mode in ("carousel", "split") else "carousel"
        state.view_mode = "eval"
        state.card_scroll = 0
        msg = (
            f"Copied agent evaluation brief for {full_name}"
            if copied
            else "Clipboard unavailable — copy evaluation brief from screen"
        )
        state.set_toast(msg, now, color=(52, 211, 153), duration=2.5)
        return True

    if key == "n":
        hn_url = str(rec.get("hn_url") or "")
        if hn_url:
            opener(hn_url)
            state.set_toast(f"Opened HN discussion for {full_name}", now, color=(251, 146, 60))
        else:
            state.set_toast("No HN thread attached to this card", now, color=(148, 163, 184))
        return True

    if key in ("enter", "o"):
        opened = opener(url)
        msg = f"Opened {full_name} in browser" if opened else f"URL: {url}"
        state.set_toast(msg, now, color=(56, 189, 248))
        return True

    if key == "c":
        if state.view_mode == "eval" and state.eval_prompt_text:
            copied = copier(state.eval_prompt_text)
            state.eval_copied = copied
            msg = "Copied evaluation brief to clipboard" if copied else "Clipboard unavailable"
            state.set_toast(msg, now, color=(52, 211, 153))
            return True
        copied = copier(url)
        msg = f"Copied {url}" if copied else f"Clipboard unavailable — {url}"
        state.set_toast(msg, now, color=(103, 232, 249))
        return True

    if key == "s":
        lowered = full_name.lower()
        if lowered not in state.saved_repos:
            state.saved_repos.add(lowered)
            if store is not None:
                store.save_repo(full_name)
            state.set_toast(f"★ Saved {full_name}", now, color=(250, 204, 21))
        else:
            state.set_toast(f"Already saved: {full_name}", now, color=(250, 204, 21))
        return True

    if key == "d":
        state.dismiss_prompt_repo = full_name
        return True

    if key == "x":
        lowered = full_name.lower()
        state.dismissed_repos.add(lowered)
        state.undo_stack.append(lowered)
        if store is not None:
            store.dismiss(full_name, reason="dismissed in tui")
        state.clamp_selection()
        state.trigger_slide(1, now)
        state.set_toast(f"Dismissed {full_name} (press u to undo)", now, color=(248, 113, 113))
        return True

    if key == "u" and state.undo_stack:
        restored = state.undo_stack.pop()
        state.dismissed_repos.discard(restored)
        if store is not None:
            store.undismiss(restored)
        state.trigger_slide(-1, now)
        state.set_toast(f"Restored {restored}", now, color=(74, 222, 128))
        return True

    return True


def _read_key(fd: int, timeout: float) -> str | None:
    ready, _, _ = select.select([fd], [], [], timeout)
    if not ready:
        return None
    data = os.read(fd, 32)
    if not data:
        return None
    if data == b"\x03":
        return "ctrl-c"
    if data in (b"\r", b"\n"):
        return "enter"
    if data == b"\t":
        return "tab"
    if data == b"\x1b":
        return "esc"
    if data.startswith(b"\x1b["):
        seq = data[2:]
        if seq == b"C":
            return "right"
        if seq == b"D":
            return "left"
        if seq == b"A":
            return "up"
        if seq == b"B":
            return "down"
        if seq == b"Z":
            return "shift-tab"
        # SGR mouse wheel & left-click: \x1b[<button;x;yM
        if seq.startswith(b"<64;"):
            return "left"
        if seq.startswith(b"<65;"):
            return "right"
        if seq.startswith(b"<0;") and seq.endswith(b"M"):
            try:
                coords = seq[3:-1].decode("ascii").split(";")
                if len(coords) == 2 and coords[0].isdigit() and coords[1].isdigit():
                    return f"click:{coords[0]}:{coords[1]}"
            except Exception:
                return None
        return None
    try:
        ch = data.decode("utf-8", errors="ignore")
    except Exception:
        return None
    return ch[0] if ch else None


def _start_refresh_job(config: Config) -> RefreshJob:
    job = RefreshJob(started_at=time.monotonic())

    def _worker() -> None:
        try:
            refreshed = run_pipeline(
                config,
                force=True,
                on_progress=job.note,
                stage_ctx=job.stage,
            )
            recs = refreshed.get("recommendations")
            with job._lock:
                job.result_date = str(refreshed.get("date") or "") or None
                job.result_count = len(recs) if isinstance(recs, list) else 0
                job.done = True
        except Exception as exc:
            with job._lock:
                job.error = str(exc)
                job.done = True

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    return job


def run_tui(
    config: Config,
    *,
    target_date: str | None = None,
    no_anim: bool = False,
    auto_refresh: bool = False,
    prompt_stale: bool = True,
) -> int:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("hubbahubba browse requires an interactive terminal (TTY).", file=sys.stderr)
        return 1

    store = StateStore(config.state_dir)
    gh_client = GitHubClient(config)
    motion_env = (os.environ.get("HUBBAHUBBA_MOTION") or "").strip().lower()
    anim_enabled = not no_anim and motion_env not in ("none", "off", "0")

    digests, start_idx = load_all_digests(config.digests_dir, target_date=target_date)
    saved = {str(r.get("full_name") or "").lower() for r in store.load_saved() if r.get("full_name")}
    starred = store.load_starred()
    dismissed = store.load_dismissed()

    now = time.monotonic()
    stale_reason = (
        check_digest_freshness(digests[start_idx][1], stale_days=config.stale_days)
        if (digests and start_idx == 0 and not target_date)
        else None
    )
    should_prompt = prompt_stale and not auto_refresh and (not digests or stale_reason is not None)

    state = TUIState(
        digests=digests,
        digest_idx=start_idx,
        saved_repos=saved,
        starred_repos=starred,
        dismissed_repos=dismissed,
        stale_reason=stale_reason,
        refresh_prompt=should_prompt,
        refresh_job=_start_refresh_job(config) if auto_refresh else None,
        anim_enabled=anim_enabled,
        anim_start=now,
    )

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    resized = [True]

    def _on_winch(_sig, _frame) -> None:
        resized[0] = True

    old_winch = signal.signal(signal.SIGWINCH, _on_winch)

    try:
        term_tty.setraw(fd)
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h")
        sys.stdout.flush()

        last_draw = 0.0
        last_size = (0, 0)
        while True:
            now = time.monotonic()

            # Check if an active background refresh job just completed cleanly
            if state.refresh_job is not None:
                _, _, job_done, job_err = state.refresh_job.snapshot()
                if job_done and not job_err:
                    new_date = state.refresh_job.result_date
                    count = state.refresh_job.result_count
                    new_digests, new_idx = load_all_digests(config.digests_dir, target_date=new_date)
                    state.digests = new_digests
                    state.digest_idx = new_idx
                    state.selected_idx = 0
                    state.filter_idx = 0
                    state.view_mode = "carousel"
                    state.stale_reason = None
                    state.refresh_job = None
                    state.refresh_prompt = False
                    state.trigger_slide(1, now)
                    state.set_toast(
                        f"Refreshed digest for {new_date or 'today'} ({count} picks)",
                        now,
                        color=(52, 211, 153),
                        duration=3.2,
                    )
                    resized[0] = True

            with state._bg_lock:
                bg_busy = bool(state.inspect_loading or state.star_loading)
            in_transition = state.anim_progress(now) < 1.0 or state.refresh_job is not None or bg_busy
            fps_interval = (1.0 / 28.0) if in_transition else (0.08 if anim_enabled else 0.25)

            if resized[0] or (now - last_draw) >= fps_interval:
                if anim_enabled:
                    state.shimmer_phase = (now * 0.22) % 1.0
                cols, rows = shutil.get_terminal_size(fallback=(100, 30))
                size_changed = (cols, rows) != last_size
                last_size = (cols, rows)
                frame = render_frame(state, cols, rows, now=now)
                clear_seq = "\x1b[2J" if size_changed else ""
                sys.stdout.write(f"\x1b[?2026h\x1b[H{clear_seq}{frame}\x1b[?2026l")
                sys.stdout.flush()
                resized[0] = False
                last_draw = now

            key = _read_key(fd, timeout=0.035 if in_transition else 0.08)
            if key is not None:
                if not handle_key(
                    key,
                    state,
                    store,
                    now=time.monotonic(),
                    starrer=gh_client.star_repository,
                    inspector=gh_client.fetch_repo_details,
                    refresher=lambda: _start_refresh_job(config),
                    async_actions=True,
                ):
                    break
                resized[0] = True
    finally:
        signal.signal(signal.SIGWINCH, old_winch)
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
        sys.stdout.write("\x1b[?1006l\x1b[?1000l\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()

    return 0
