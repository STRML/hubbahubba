"""Read-only collector for cc-autodream artifacts.

Reads findings/YYYY-MM-DD/*.json, rollup.tsv, session-cwds.tsv, threads.jsonl,
and dreams/YYYY-MM-DD.md over a trailing window, excluding eval sandboxes,
noise-gated stubs, and nested noise.
"""

from __future__ import annotations

from collections import Counter, defaultdict
import csv
from dataclasses import dataclass, field
from datetime import date, timedelta
import json
import os
from pathlib import Path
import re

DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
FINDING_FILE_RE = re.compile(r"^[0-9a-f]{12}\.json$")
TRIG_BUCKET_RE = re.compile(r"^-private-var-folders-.+-T-trig-[A-Za-z0-9_-]+$")
TRIG_CWD_RE = re.compile(r"^/private/var/folders/.+/T/trig-[^/]+(/repo)?$")
SKIP_DREAM_SECTIONS = {
    "activity snapshot",
    "autodream self-audit",
    "triage failures",
    "auto-applied edits",
    "upstream harness changes",
    "dropped threads",
}


@dataclass
class ProjectDigest:
    name: str
    session_count: int = 0
    outcomes: Counter[str] = field(default_factory=Counter)
    goals: list[str] = field(default_factory=list)
    initiatives: list[str] = field(default_factory=list)
    findings: list[dict[str, str]] = field(default_factory=list)


@dataclass
class Corpus:
    start_date: str
    end_date: str
    days_found: list[str]
    sessions_scanned: int
    sessions_excluded_sandbox: int
    sessions_excluded_gated: int
    sessions_unreadable: int
    projects: dict[str, ProjectDigest]
    open_work_threads: list[dict[str, object]]
    open_idea_threads: list[dict[str, object]]
    deferred_ideas: list[dict[str, str]]
    recurring_findings: list[dict[str, object]]
    instructions_given: list[str]
    dream_highlights: list[dict[str, object]]
    skills_used: dict[str, int]
    local_repo_names: set[str]
    local_identifiers: set[str]


def _valid_date(raw: str) -> date | None:
    if not DATE_RE.fullmatch(raw):
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _read_json_dict(path: Path) -> dict | None:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _read_rollup(path: Path) -> dict[str, dict[str, str]]:
    rows: dict[str, dict[str, str]] = {}
    if not path.is_file():
        return rows
    try:
        with path.open(encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle, delimiter="\t")
            for row in reader:
                session_hash = (row.get("hash") or "").strip()
                if session_hash:
                    rows[session_hash] = {
                        k: (v or "").strip() for k, v in row.items() if k is not None
                    }
    except (OSError, UnicodeError, csv.Error):
        return {}
    return rows


def _read_session_cwds(path: Path) -> dict[str, str]:
    mapping: dict[str, str] = {}
    if not path.is_file():
        return mapping
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            session_hash, sep, cwd = line.partition("\t")
            session_hash = session_hash.strip()
            cwd = cwd.strip()
            if sep and session_hash and cwd and cwd != "?":
                mapping[session_hash] = cwd
    except (OSError, UnicodeError):
        return {}
    return mapping


def _is_sandbox_session(
    rollup_row: dict[str, str] | None,
    cwd: str | None,
    project: str,
) -> bool:
    if rollup_row and rollup_row.get("sandbox") == "yes":
        return True
    if cwd and TRIG_CWD_RE.match(cwd):
        return True
    if project and TRIG_BUCKET_RE.match(project):
        return True
    return False


def _is_nested_session(
    rollup_row: dict[str, str] | None,
    sidecar: dict | None,
) -> bool:
    if rollup_row:
        if rollup_row.get("nested") == "true" or rollup_row.get("is_advisor") == "true":
            return True
    if sidecar:
        if sidecar.get("nested") is True or sidecar.get("isSidechain") is True:
            return True
    return False


def _project_label(cwd: str | None, project_field: str) -> str:
    if cwd and cwd != "?":
        parts = [p for p in Path(cwd).parts if p not in ("/", "")]
        if parts:
            return parts[-1]
    cleaned = project_field.strip()
    if cleaned.startswith("-"):
        segments = [seg for seg in cleaned.lstrip("-").split("-") if seg]
        if segments:
            return segments[-1]
    return cleaned or "unknown"


def _clean_text(value: object, max_len: int = 220) -> str:
    if not isinstance(value, str):
        return ""
    compact = re.sub(r"\s+", " ", value).strip()
    if len(compact) > max_len:
        return compact[: max_len - 1].rstrip() + "…"
    return compact


def _extract_dream_highlights(dream_path: Path, day: str) -> dict[str, object] | None:
    if not dream_path.is_file():
        return None
    try:
        lines = dream_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None

    section = ""
    patterns: list[str] = []
    project_notes: list[str] = []
    open_questions: list[str] = []

    for raw in lines:
        line = raw.strip()
        if line.startswith("## "):
            section = line[3:].strip().lower()
            continue
        if not section or section in SKIP_DREAM_SECTIONS:
            continue
        if section.startswith("top patterns"):
            if line.startswith("### "):
                title = re.sub(r"^[0-9]+\.\s*", "", line[4:].strip())
                if title:
                    patterns.append(_clean_text(title, 140))
        elif section.startswith("per-project notes"):
            if line.startswith("- ") or line.startswith("* "):
                project_notes.append(_clean_text(line[2:], 200))
        elif section.startswith("open questions"):
            if line in ("AUTODREAM_QUESTIONS_BEGIN", "AUTODREAM_QUESTIONS_END"):
                continue
            if line.startswith("<!--"):
                continue
            if re.match(r"^(?:[0-9]+\.|-|\*)\s+", line):
                item = re.sub(r"^(?:[0-9]+\.|-|\*)\s+", "", line)
                open_questions.append(_clean_text(item, 180))

    if not (patterns or project_notes or open_questions):
        return None
    return {
        "date": day,
        "patterns": patterns[:8],
        "project_notes": project_notes[:6],
        "open_questions": open_questions[:6],
    }


def _read_threads(
    threads_path: Path,
    as_of: date,
    dropped_days: int = 7,
) -> tuple[list[dict[str, object]], list[dict[str, object]], set[str], set[str]]:
    work_threads: list[dict[str, object]] = []
    idea_threads: list[dict[str, object]] = []
    repo_names: set[str] = set()
    identifiers: set[str] = set()

    if not threads_path.is_file():
        return work_threads, idea_threads, repo_names, identifiers

    try:
        lines = threads_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return work_threads, idea_threads, repo_names, identifiers

    cutoff = (as_of - timedelta(days=dropped_days)).isoformat()

    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue

        repo = _clean_text(row.get("repo"), 160)
        if repo:
            base = Path(repo.lstrip("~")).name
            if base:
                repo_names.add(base.lower())
                identifiers.add(base)
            identifiers.add(repo)

        status = str(row.get("status") or "").strip().lower()
        if status in ("done", "closed", "closed_by_sam"):
            continue

        kind = str(row.get("kind") or "work").strip().lower()
        title = _clean_text(row.get("title") or row.get("goal"), 180)
        if not title:
            continue
        last_seen = str(row.get("last_seen") or "").strip()
        kept_open = str(row.get("kept_open") or "").strip()
        sessions = row.get("sessions") if isinstance(row.get("sessions"), list) else []
        latest_outcome = ""
        if sessions and isinstance(sessions[-1], dict):
            latest_outcome = str(sessions[-1].get("outcome") or "")

        entry: dict[str, object] = {
            "id": str(row.get("id") or ""),
            "repo": Path(repo.lstrip("~")).name if repo else "unknown",
            "title": title,
            "last_seen": last_seen,
            "session_count": len(sessions),
            "outcome": latest_outcome,
        }
        if kind == "idea":
            idea_threads.append(entry)
        else:
            effective_date = max(last_seen, kept_open) if kept_open else last_seen
            is_dropped = bool(effective_date and effective_date < cutoff)
            entry["dropped"] = is_dropped
            work_threads.append(entry)

    work_threads.sort(
        key=lambda item: (
            0 if item.get("dropped") else 1,
            0 if item.get("outcome") in ("not_achieved", "partially_achieved") else 1,
            str(item.get("last_seen") or ""),
        )
    )
    idea_threads.sort(key=lambda item: str(item.get("last_seen") or ""), reverse=True)
    return work_threads, idea_threads, repo_names, identifiers


def _parse_skills_counts(raw: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    if not raw:
        return counts
    for token in raw.split(","):
        token = token.strip()
        if not token:
            continue
        name, sep, num = token.partition("=")
        name = name.strip()
        if not name:
            continue
        if sep and num.strip().isdigit():
            counts[name] += int(num.strip())
        else:
            counts[name] += 1
    return counts


def collect_corpus(
    autodream_dir: Path,
    dreams_dir: Path,
    *,
    lookback_days: int = 14,
    as_of: date | None = None,
) -> Corpus:
    today = as_of or date.today()
    start_day = today - timedelta(days=max(lookback_days - 1, 0))
    start_iso = start_day.isoformat()
    end_iso = today.isoformat()

    findings_root = autodream_dir / "findings"
    projects: dict[str, ProjectDigest] = {}
    deferred_ideas: list[dict[str, str]] = []
    seen_deferred: set[str] = set()
    instructions_given: list[str] = []
    seen_instructions: set[str] = set()
    finding_groups: dict[tuple[str, str], dict[str, object]] = {}
    skills_used: Counter[str] = Counter()
    dream_highlights: list[dict[str, object]] = []
    local_repo_names: set[str] = set()
    local_identifiers: set[str] = set()

    user_name = os.environ.get("USER") or ""
    if user_name:
        local_identifiers.add(user_name)

    days_found: list[str] = []
    sessions_scanned = 0
    sessions_excluded_sandbox = 0
    sessions_excluded_gated = 0
    sessions_unreadable = 0

    if findings_root.is_dir():
        day_dirs = sorted(
            (p for p in findings_root.iterdir() if p.is_dir()),
            key=lambda p: p.name,
            reverse=True,
        )
        for day_dir in day_dirs:
            parsed_day = _valid_date(day_dir.name)
            if parsed_day is None or parsed_day < start_day or parsed_day > today:
                continue
            days_found.append(day_dir.name)

            rollup = _read_rollup(day_dir / "rollup.tsv")
            cwds = _read_session_cwds(day_dir / "session-cwds.tsv")

            for cwd_path in cwds.values():
                local_identifiers.add(cwd_path)
                base = Path(cwd_path).name
                if base:
                    local_repo_names.add(base.lower())
                    local_identifiers.add(base)

            for row in rollup.values():
                if row.get("sandbox") != "yes":
                    skills_used.update(_parse_skills_counts(row.get("skills_invoked_counts", "")))

            json_files = sorted(
                p for p in day_dir.iterdir() if p.is_file() and FINDING_FILE_RE.fullmatch(p.name)
            )
            for finding_path in json_files:
                session_hash = finding_path.stem
                rollup_row = rollup.get(session_hash)
                cwd = cwds.get(session_hash)

                data = _read_json_dict(finding_path)
                if data is None:
                    sessions_unreadable += 1
                    continue

                if data.get("skipped") == "below_noise_gate" or (
                    rollup_row and rollup_row.get("status") == "gated"
                ):
                    sessions_excluded_gated += 1
                    continue

                if data.get("error") and not data.get("findings") and not data.get("underlying_goal"):
                    sessions_unreadable += 1
                    continue

                project_raw = str(data.get("project") or (rollup_row or {}).get("project") or "")
                if _is_sandbox_session(rollup_row, cwd, project_raw):
                    sessions_excluded_sandbox += 1
                    continue

                sidecar_path = day_dir / f"{session_hash}.stats.json"
                sidecar = _read_json_dict(sidecar_path) if sidecar_path.is_file() else None
                nested = _is_nested_session(rollup_row, sidecar)

                sessions_scanned += 1
                proj_name = _project_label(cwd, project_raw)
                local_repo_names.add(proj_name.lower())
                local_identifiers.add(proj_name)
                if project_raw:
                    local_identifiers.add(project_raw)

                digest = projects.setdefault(proj_name, ProjectDigest(name=proj_name))
                if not nested:
                    digest.session_count += 1

                outcome = str(data.get("outcome") or (rollup_row or {}).get("outcome") or "").strip()
                if outcome and not nested:
                    digest.outcomes[outcome] += 1

                if not nested:
                    goal = _clean_text(data.get("underlying_goal"), 200)
                    if goal and goal not in digest.goals:
                        digest.goals.append(goal)

                    initiatives = data.get("notable_initiatives")
                    if isinstance(initiatives, list):
                        for item in initiatives:
                            cleaned = _clean_text(item, 200)
                            if cleaned and cleaned != goal and cleaned not in digest.initiatives:
                                digest.initiatives.append(cleaned)

                    for skill in data.get("skills_invoked") or []:
                        if isinstance(skill, str) and skill.strip() and not rollup:
                            skills_used[skill.strip()] += 1

                    for idea_item in data.get("deferred_ideas") or []:
                        if isinstance(idea_item, dict):
                            idea_text = _clean_text(idea_item.get("idea"), 140)
                        elif isinstance(idea_item, str):
                            idea_text = _clean_text(idea_item, 140)
                        else:
                            idea_text = ""
                        norm_idea = idea_text.lower()
                        if idea_text and norm_idea not in seen_deferred:
                            seen_deferred.add(norm_idea)
                            deferred_ideas.append(
                                {"project": proj_name, "date": day_dir.name, "idea": idea_text}
                            )

                    for instr in data.get("instructions_given") or []:
                        cleaned = _clean_text(instr, 160)
                        norm_instr = cleaned.lower()
                        if cleaned and norm_instr not in seen_instructions:
                            seen_instructions.add(norm_instr)
                            instructions_given.append(cleaned)

                for finding in data.get("findings") or []:
                    if not isinstance(finding, dict):
                        continue
                    category = _clean_text(finding.get("category"), 48) or "other"
                    severity = _clean_text(finding.get("severity"), 16).lower() or "medium"
                    what = _clean_text(finding.get("what"), 200)
                    if not what:
                        continue
                    key = (category, re.sub(r"[^a-z0-9]+", " ", what.lower()).strip()[:90])
                    group = finding_groups.get(key)
                    if group is None:
                        group = {
                            "category": category,
                            "severity": severity,
                            "what": what,
                            "count": 0,
                            "projects": set(),
                        }
                        finding_groups[key] = group
                    group["count"] = int(group["count"]) + 1
                    cast_projects = group["projects"]
                    if isinstance(cast_projects, set):
                        cast_projects.add(proj_name)
                    if severity == "high" or (severity == "medium" and group["severity"] == "low"):
                        group["severity"] = severity
                    if len(digest.findings) < 12:
                        digest.findings.append(
                            {"category": category, "severity": severity, "what": what}
                        )

    if dreams_dir.is_dir():
        dream_files = sorted(dreams_dir.glob("*.md"), key=lambda p: p.name, reverse=True)
        for dream_file in dream_files:
            parsed_day = _valid_date(dream_file.stem)
            if parsed_day is None or parsed_day < start_day or parsed_day > today:
                continue
            highlight = _extract_dream_highlights(dream_file, dream_file.stem)
            if highlight:
                dream_highlights.append(highlight)

    work_threads, idea_threads, thread_repos, thread_ids = _read_threads(
        autodream_dir / "threads.jsonl", today
    )
    local_repo_names.update(thread_repos)
    local_identifiers.update(thread_ids)

    severity_rank = {"critical": 4, "high": 3, "medium": 2, "low": 1}
    recurring_findings: list[dict[str, object]] = []
    for group in finding_groups.values():
        projs = sorted(group["projects"]) if isinstance(group["projects"], set) else []
        recurring_findings.append(
            {
                "category": group["category"],
                "severity": group["severity"],
                "what": group["what"],
                "count": group["count"],
                "projects": projs,
            }
        )
    recurring_findings.sort(
        key=lambda item: (
            int(item["count"]) * severity_rank.get(str(item["severity"]), 1),
            int(item["count"]),
        ),
        reverse=True,
    )

    return Corpus(
        start_date=start_iso,
        end_date=end_iso,
        days_found=days_found,
        sessions_scanned=sessions_scanned,
        sessions_excluded_sandbox=sessions_excluded_sandbox,
        sessions_excluded_gated=sessions_excluded_gated,
        sessions_unreadable=sessions_unreadable,
        projects=projects,
        open_work_threads=work_threads,
        open_idea_threads=idea_threads,
        deferred_ideas=deferred_ideas,
        recurring_findings=recurring_findings,
        instructions_given=instructions_given,
        dream_highlights=dream_highlights,
        skills_used=dict(skills_used.most_common(25)),
        local_repo_names=local_repo_names,
        local_identifiers=local_identifiers,
    )


def render_corpus_for_vault(corpus: Corpus, max_bytes: int = 48000) -> str:
    """Render a compact, high-signal corpus summary bounded to max_bytes."""
    sections: list[str] = []

    header = [
        f"# Autodream Activity Corpus ({corpus.start_date} to {corpus.end_date})",
        f"- Days with findings: {len(corpus.days_found)} ({', '.join(corpus.days_found[:10]) or 'none'})",
        f"- Sessions scanned: {corpus.sessions_scanned} "
        f"(excluded: {corpus.sessions_excluded_sandbox} sandbox, {corpus.sessions_excluded_gated} gated)",
        f"- Active projects: {len(corpus.projects)}",
    ]
    if corpus.skills_used:
        top_skills = ", ".join(
            f"{name}({count})" for name, count in list(corpus.skills_used.items())[:12]
        )
        header.append(f"- Top skills/tools invoked: {top_skills}")
    sections.append("\n".join(header))

    if corpus.open_work_threads:
        lines = ["## Open & Dropped Work Threads (unsolved problems / ongoing work)"]
        for item in corpus.open_work_threads[:25]:
            tag = "DROPPED" if item.get("dropped") else "OPEN"
            outcome = item.get("outcome") or "unknown"
            lines.append(
                f"- [{tag}] ({item['repo']}, last={item['last_seen']}, outcome={outcome}) {item['title']}"
            )
        sections.append("\n".join(lines))

    if corpus.recurring_findings:
        lines = ["## Recurring Friction & Findings"]
        for item in corpus.recurring_findings[:25]:
            projs = ", ".join(item["projects"][:4]) if isinstance(item["projects"], list) else ""
            lines.append(
                f"- [{item['category']}/{item['severity']} x{item['count']}] ({projs}) {item['what']}"
            )
        sections.append("\n".join(lines))

    if corpus.open_idea_threads or corpus.deferred_ideas:
        lines = ["## Open Ideas & Deferred Features (interests / future builds)"]
        for item in corpus.open_idea_threads[:20]:
            lines.append(f"- [IDEA] ({item['repo']}, last={item['last_seen']}) {item['title']}")
        for item in corpus.deferred_ideas[:20]:
            lines.append(f"- [DEFERRED] ({item['project']}, {item['date']}) {item['idea']}")
        sections.append("\n".join(lines))

    if corpus.projects:
        lines = ["## Active Projects & Recent Goals"]
        ranked_projects = sorted(
            corpus.projects.values(),
            key=lambda p: (p.session_count, len(p.goals) + len(p.initiatives)),
            reverse=True,
        )
        for proj in ranked_projects[:18]:
            outcome_summary = ", ".join(
                f"{k}={v}" for k, v in proj.outcomes.most_common(4)
            )
            lines.append(
                f"### {proj.name} ({proj.session_count} top-level sessions"
                + (f"; {outcome_summary}" if outcome_summary else "")
                + ")"
            )
            for goal in proj.goals[:6]:
                lines.append(f"- Goal: {goal}")
            for init in proj.initiatives[:4]:
                lines.append(f"- Work: {init}")
        sections.append("\n".join(lines))

    if corpus.dream_highlights:
        lines = ["## Recent Nightly Dream Highlights"]
        for day in corpus.dream_highlights[:7]:
            lines.append(f"### {day['date']}")
            for pat in day.get("patterns", [])[:5]:
                lines.append(f"- Pattern: {pat}")
            for note in day.get("project_notes", [])[:3]:
                lines.append(f"- Note: {note}")
            for q in day.get("open_questions", [])[:3]:
                lines.append(f"- Question: {q}")
        sections.append("\n".join(lines))

    if corpus.instructions_given:
        lines = ["## Standing Preferences & Workflows"]
        for instr in corpus.instructions_given[:12]:
            lines.append(f"- {instr}")
        sections.append("\n".join(lines))

    joined = "\n\n".join(sections)
    encoded = joined.encode("utf-8")
    if len(encoded) <= max_bytes:
        return joined

    trimmed = encoded[: max_bytes - 48].decode("utf-8", errors="ignore").rstrip()
    return trimmed + "\n\n[corpus truncated to byte budget]\n"
