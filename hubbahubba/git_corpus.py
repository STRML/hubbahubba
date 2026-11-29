"""Standalone local git repository corpus collector (--from-git).

Allows hubbahubba to work without autodream by reading recent commit subjects,
active/WIP branches, and dependency manifests across local git checkouts.
Strictly read-only; never reads .env or secret files.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
import json
import os
from pathlib import Path
import re
import subprocess

from .autodream import Corpus, ProjectDigest

SKIP_DIRS = frozenset(
    {
        ".git", "node_modules", ".venv", "venv", "__pycache__", "target",
        "dist", "build", ".next", ".turbo", ".cache", "vendor", "Pods",
    }
)
REMOTE_SLUG_RE = re.compile(r"[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?$")


def _discover_git_repos(roots: tuple[Path, ...], *, max_depth: int = 3, max_repos: int = 40) -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()

    def walk(directory: Path, depth: int) -> None:
        if len(found) >= max_repos or depth > max_depth:
            return
        try:
            resolved = directory.resolve()
        except OSError:
            return
        if resolved in seen or not resolved.is_dir():
            return
        if (resolved / ".git").exists():
            seen.add(resolved)
            found.append(resolved)
            return
        try:
            entries = sorted(resolved.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        for entry in entries:
            if len(found) >= max_repos:
                break
            if entry.name.startswith(".") or entry.name in SKIP_DIRS:
                continue
            if entry.is_dir() and not entry.is_symlink():
                walk(entry, depth + 1)

    for root in roots:
        if root.is_dir():
            walk(root, 0)
    return found


def _run_git(repo: Path, args: list[str]) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _detect_stack_hints(repo: Path) -> list[str]:
    hints: list[str] = []
    if (repo / "pyproject.toml").is_file() or (repo / "requirements.txt").is_file():
        hints.append("python")
    if (repo / "Cargo.toml").is_file():
        hints.append("rust")
    if (repo / "go.mod").is_file():
        hints.append("go")
    if (repo / "Package.swift").is_file():
        hints.append("swift")
    if (repo / "tsconfig.json").is_file():
        hints.append("typescript")
    elif (repo / "package.json").is_file():
        hints.append("javascript")

    pkg_json = repo / "package.json"
    if pkg_json.is_file():
        try:
            data = json.loads(pkg_json.read_text(encoding="utf-8"))
            deps = list((data.get("dependencies") or {}).keys())[:6]
            for dep in deps:
                if isinstance(dep, str) and not dep.startswith("@types/"):
                    hints.append(dep)
        except (OSError, ValueError, AttributeError):
            pass

    return hints[:8]


def collect_git_corpus(
    roots: tuple[Path, ...],
    *,
    lookback_days: int = 14,
    as_of: date | None = None,
) -> Corpus:
    today = as_of or date.today()
    start_day = today - timedelta(days=max(lookback_days - 1, 0))
    since_iso = start_day.isoformat()
    until_iso = (today + timedelta(days=1)).isoformat()

    repos = _discover_git_repos(roots)
    projects: dict[str, ProjectDigest] = {}
    open_work_threads: list[dict[str, object]] = []
    recurring_findings: list[dict[str, object]] = []
    skills_used: Counter[str] = Counter()
    days_active: set[str] = set()
    local_repo_names: set[str] = set()
    local_identifiers: set[str] = set()
    total_commits = 0

    user_name = os.environ.get("USER") or ""
    if user_name:
        local_identifiers.add(user_name)

    for repo_path in repos:
        name = repo_path.name
        local_repo_names.add(name.lower())
        local_identifiers.add(str(repo_path))
        local_identifiers.add(name)

        remote_url = _run_git(repo_path, ["config", "--get", "remote.origin.url"])
        if remote_url:
            rm = REMOTE_SLUG_RE.search(remote_url)
            if rm:
                slug = rm.group(1)
                local_identifiers.add(slug)
                local_repo_names.add(slug.split("/")[-1].lower())

        log_out = _run_git(
            repo_path,
            [
                "log",
                f"--since={since_iso}",
                f"--until={until_iso}",
                "--max-count=25",
                "--pretty=format:%ad\t%s",
                "--date=short",
            ],
        )
        if not log_out:
            continue

        digest = projects.setdefault(name, ProjectDigest(name=name))
        commit_lines = [ln for ln in log_out.splitlines() if ln.strip()]
        total_commits += len(commit_lines)
        digest.session_count = len(commit_lines)

        fix_count = 0
        for line in commit_lines:
            cdate, sep, subject = line.partition("\t")
            if sep and cdate:
                days_active.add(cdate.strip())
            subject = subject.strip() if sep else line.strip()
            if not subject or subject.lower().startswith("merge "):
                continue
            if len(digest.goals) < 8 and subject not in digest.goals:
                digest.goals.append(subject)
            if re.match(r"^(?:fix|bug|hotfix|revert)\b", subject, re.IGNORECASE):
                fix_count += 1
                if len(recurring_findings) < 15:
                    recurring_findings.append(
                        {
                            "category": "git_fix",
                            "severity": "medium",
                            "what": subject[:180],
                            "count": 1,
                            "projects": [name],
                        }
                    )

        if fix_count:
            digest.outcomes["fixes"] = fix_count

        for hint in _detect_stack_hints(repo_path):
            skills_used[hint] += 1

        # Active non-main branch indicates ongoing WIP work
        branch = _run_git(repo_path, ["branch", "--show-current"])
        if branch and branch not in ("main", "master", "HEAD"):
            open_work_threads.append(
                {
                    "id": f"git-{name}",
                    "repo": name,
                    "title": f"Active branch: {branch}",
                    "last_seen": today.isoformat(),
                    "session_count": len(commit_lines),
                    "outcome": "in_progress",
                    "dropped": False,
                }
            )

    return Corpus(
        start_date=since_iso,
        end_date=today.isoformat(),
        days_found=sorted(days_active, reverse=True),
        sessions_scanned=total_commits,
        sessions_excluded_sandbox=0,
        sessions_excluded_gated=0,
        sessions_unreadable=0,
        projects=projects,
        open_work_threads=open_work_threads,
        open_idea_threads=[],
        deferred_ideas=[],
        recurring_findings=recurring_findings,
        instructions_given=[],
        dream_highlights=[],
        skills_used=dict(skills_used.most_common(25)),
        local_repo_names=local_repo_names,
        local_identifiers=local_identifiers,
    )


def merge_corpora(primary: Corpus, secondary: Corpus) -> Corpus:
    """Combine autodream and local git corpora into a single unified Corpus."""
    projects = dict(primary.projects)
    for name, proj in secondary.projects.items():
        if name not in projects:
            projects[name] = proj
        else:
            existing = projects[name]
            for g in proj.goals:
                if g not in existing.goals:
                    existing.goals.append(g)
            for i in proj.initiatives:
                if i not in existing.initiatives:
                    existing.initiatives.append(i)

    skills = Counter(primary.skills_used)
    skills.update(secondary.skills_used)
    days = sorted(set(primary.days_found) | set(secondary.days_found), reverse=True)

    return Corpus(
        start_date=min(primary.start_date, secondary.start_date),
        end_date=max(primary.end_date, secondary.end_date),
        days_found=days,
        sessions_scanned=primary.sessions_scanned + secondary.sessions_scanned,
        sessions_excluded_sandbox=primary.sessions_excluded_sandbox + secondary.sessions_excluded_sandbox,
        sessions_excluded_gated=primary.sessions_excluded_gated + secondary.sessions_excluded_gated,
        sessions_unreadable=primary.sessions_unreadable + secondary.sessions_unreadable,
        projects=projects,
        open_work_threads=primary.open_work_threads + secondary.open_work_threads,
        open_idea_threads=primary.open_idea_threads + secondary.open_idea_threads,
        deferred_ideas=primary.deferred_ideas + secondary.deferred_ideas,
        recurring_findings=primary.recurring_findings + secondary.recurring_findings,
        instructions_given=primary.instructions_given + secondary.instructions_given,
        dream_highlights=primary.dream_highlights + secondary.dream_highlights,
        skills_used=dict(skills.most_common(25)),
        local_repo_names=primary.local_repo_names | secondary.local_repo_names,
        local_identifiers=primary.local_identifiers | secondary.local_identifiers,
    )
