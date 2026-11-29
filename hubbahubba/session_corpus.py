"""Standalone direct session log collector (--from-sessions).

Reads recent human prompts and working directories directly from local
Claude Code, OMP, and Codex JSONL transcripts when autodream is not installed.
Strictly read-only; skips eval sandboxes, tool results, and harness scaffolding.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re

from .autodream import Corpus, ProjectDigest, TRIG_BUCKET_RE, TRIG_CWD_RE

SCAFFOLD_PREFIXES = (
    "<task-notification",
    "<teammate-message",
    "<command-message",
    "<command-name",
    "<local-command",
    "<system-reminder",
    "Session transcript to analyze",
    "Findings directory to aggregate",
)
MAX_FILE_READ_BYTES = 256 * 1024
MAX_FILES_PER_ROOT = 120


def default_session_roots(home: Path | None = None) -> tuple[Path, ...]:
    base = home or Path.home()
    roots: list[Path] = []
    for candidate in (
        base / ".claude" / "projects",
        base / ".omp" / "agent" / "sessions",
        base / ".codex" / "sessions",
    ):
        if candidate.is_dir():
            roots.append(candidate)
    return tuple(roots)


def _extract_text_from_content(content: object) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str) and block.strip():
                parts.append(block.strip())
            elif isinstance(block, dict):
                btype = str(block.get("type") or "").lower()
                if btype in ("tool_result", "image", "thinking"):
                    continue
                txt = block.get("text") or block.get("input_text")
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
        return " ".join(parts).strip()
    return ""


def _clean_user_prompt(raw: str) -> str:
    text = re.sub(r"\s+", " ", raw).strip()
    if not text or len(text) < 8:
        return ""
    if any(text.startswith(prefix) for prefix in SCAFFOLD_PREFIXES):
        return ""
    if text.startswith("{") and text.endswith("}"):
        return ""
    if len(text) > 180:
        return text[:179].rsplit(" ", 1)[0].rstrip() + "…"
    return text


def _parse_session_file(path: Path) -> tuple[str | None, list[str]]:
    """Return (cwd, [cleaned_user_prompts]) from a Claude, OMP, or Codex JSONL file."""
    cwd: str | None = None
    prompts: list[str] = []
    seen: set[str] = set()

    try:
        with path.open("rb") as handle:
            raw_bytes = handle.read(MAX_FILE_READ_BYTES)
    except OSError:
        return None, []

    for raw_line in raw_bytes.decode("utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue

        if not cwd:
            for key in ("cwd", "working_directory", "workdir"):
                val = obj.get(key)
                if isinstance(val, str) and val.startswith("/"):
                    cwd = val
                    break
            payload = obj.get("payload")
            if not cwd and isinstance(payload, dict):
                val = payload.get("cwd")
                if isinstance(val, str) and val.startswith("/"):
                    cwd = val

        # Skip meta/sidechain scaffolding
        if obj.get("isMeta") is True or obj.get("isSidechain") is True:
            continue

        extracted = ""
        rec_type = str(obj.get("type") or "").lower()
        role = str(obj.get("role") or "").lower()

        # Claude Code: {"type": "user", "message": {"role": "user", "content": ...}}
        if rec_type == "user" and isinstance(obj.get("message"), dict):
            extracted = _extract_text_from_content(obj["message"].get("content"))
        # OMP: {"type": "message", "message": {"role": "user", "content": ...}}
        elif rec_type == "message" and isinstance(obj.get("message"), dict):
            if str(obj["message"].get("role") or "").lower() == "user":
                extracted = _extract_text_from_content(obj["message"].get("content"))
        # Codex: {"type": "response_item"|"event_msg", "payload": {"role": "user", "content": ...}}
        elif isinstance(obj.get("payload"), dict):
            p = obj["payload"]
            if str(p.get("role") or "").lower() == "user":
                extracted = _extract_text_from_content(p.get("content"))
            elif str(p.get("type") or "").lower() == "user_message":
                extracted = _extract_text_from_content(p.get("message") or p.get("text"))
        # Generic JSONL: {"role": "user", "content": ...}
        elif role == "user":
            extracted = _extract_text_from_content(obj.get("content"))

        cleaned = _clean_user_prompt(extracted)
        if cleaned:
            norm = cleaned.lower()
            if norm not in seen:
                seen.add(norm)
                prompts.append(cleaned)
                if len(prompts) >= 6:
                    break

    return cwd, prompts


def _project_from_path(cwd: str | None, file_path: Path) -> str:
    if cwd:
        parts = [p for p in Path(cwd).parts if p not in ("/", "")]
        if parts:
            return parts[-1]
    parent = file_path.parent.name
    if parent.startswith("-"):
        segs = [s for s in parent.lstrip("-").split("-") if s]
        if segs:
            return segs[-1]
    return parent or "session"


def collect_session_corpus(
    roots: tuple[Path, ...],
    *,
    lookback_days: int = 14,
    as_of: date | None = None,
) -> Corpus:
    today = as_of or date.today()
    start_day = today - timedelta(days=max(lookback_days - 1, 0))
    cutoff_ts = datetime(start_day.year, start_day.month, start_day.day, tzinfo=timezone.utc).timestamp()

    projects: dict[str, ProjectDigest] = {}
    days_active: set[str] = set()
    local_repo_names: set[str] = set()
    local_identifiers: set[str] = set()
    sessions_scanned = 0
    sessions_excluded_sandbox = 0

    user_name = os.environ.get("USER") or ""
    if user_name:
        local_identifiers.add(user_name)

    for root in roots:
        if not root.is_dir():
            continue
        candidates: list[tuple[float, Path]] = []
        try:
            for path in root.rglob("*.jsonl"):
                if "subagents" in path.parts:
                    continue
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                if mtime >= cutoff_ts:
                    candidates.append((mtime, path))
        except OSError:
            continue

        candidates.sort(key=lambda item: item[0], reverse=True)
        for mtime, path in candidates[:MAX_FILES_PER_ROOT]:
            if TRIG_BUCKET_RE.match(path.parent.name):
                sessions_excluded_sandbox += 1
                continue

            cwd, prompts = _parse_session_file(path)
            if cwd and TRIG_CWD_RE.match(cwd):
                sessions_excluded_sandbox += 1
                continue
            if not prompts:
                continue

            sessions_scanned += 1
            day_str = datetime.fromtimestamp(mtime, tz=timezone.utc).date().isoformat()
            days_active.add(day_str)

            proj_name = _project_from_path(cwd, path)
            local_repo_names.add(proj_name.lower())
            local_identifiers.add(proj_name)
            if cwd:
                local_identifiers.add(cwd)

            digest = projects.setdefault(proj_name, ProjectDigest(name=proj_name))
            digest.session_count += 1
            for prompt in prompts:
                if len(digest.goals) < 8 and prompt not in digest.goals:
                    digest.goals.append(prompt)

    return Corpus(
        start_date=start_day.isoformat(),
        end_date=today.isoformat(),
        days_found=sorted(days_active, reverse=True),
        sessions_scanned=sessions_scanned,
        sessions_excluded_sandbox=sessions_excluded_sandbox,
        sessions_excluded_gated=0,
        sessions_unreadable=0,
        projects=projects,
        open_work_threads=[],
        open_idea_threads=[],
        deferred_ideas=[],
        recurring_findings=[],
        instructions_given=[],
        dream_highlights=[],
        skills_used={},
        local_repo_names=local_repo_names,
        local_identifiers=local_identifiers,
    )
