"""Additional public discovery sources: Show HN (Algolia API) and GitHub Release Radar.

Never receives private autodream text: Show HN only receives sanitized generic
queries, and Release Radar only inspects public saved/watched GitHub repos.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
import json
import re
import urllib.parse

from .github import CandidateRepo, GitHubClient, _http_get
from .sanitize import SanitizedQuery

GITHUB_URL_RE = re.compile(
    r"https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?(?:/(?:tree|blob|releases|issues|pull)/.*|/?(?:[#?].*)?)$",
    re.IGNORECASE,
)
SKIP_GH_OWNERS = frozenset({"topics", "trending", "explore", "sponsors", "features", "orgs", "marketplace", "settings", "login"})


def extract_github_repo_from_url(url: str) -> str | None:
    if not url:
        return None
    match = GITHUB_URL_RE.match(url.strip())
    if not match:
        return None
    full_name = match.group(1).rstrip("/")
    owner, sep, name = full_name.partition("/")
    if not sep or not owner or not name:
        return None
    if owner.lower() in SKIP_GH_OWNERS:
        return None
    return f"{owner}/{name}"


def parse_hn_hits(hits: list[object], source_label: str) -> list[CandidateRepo]:
    repos: list[CandidateRepo] = []
    seen: set[str] = set()
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        url = str(hit.get("url") or "").strip()
        full_name = extract_github_repo_from_url(url)
        if not full_name:
            continue
        key = full_name.lower()
        if key in seen:
            continue
        seen.add(key)

        points = hit.get("points")
        comments = hit.get("num_comments")
        obj_id = str(hit.get("objectID") or "").strip()
        title = str(hit.get("title") or "").strip()
        title = re.sub(r"^Show HN:\s*", "", title, flags=re.IGNORECASE).strip()
        hn_url = f"https://news.ycombinator.com/item?id={obj_id}" if obj_id else ""

        repos.append(
            CandidateRepo(
                full_name=full_name,
                url=f"https://github.com/{full_name}",
                description=title,
                hn_points=int(points) if isinstance(points, int) else None,
                hn_comments=int(comments) if isinstance(comments, int) else None,
                hn_url=hn_url,
                sources=[source_label],
            )
        )
    return repos


def fetch_show_hn(
    queries: list[SanitizedQuery],
    *,
    as_of: date | None = None,
    days: int = 14,
    min_points: int = 25,
) -> tuple[list[CandidateRepo], list[str]]:
    """Fetch recent HN GitHub launches (Show HN + top github.com stories + query hits) via Algolia HN API."""
    today = as_of or date.today()
    cutoff_dt = datetime(today.year, today.month, today.day, tzinfo=timezone.utc) - timedelta(
        days=max(days, 7)
    )
    cutoff_ts = int(cutoff_dt.timestamp())

    requests: list[tuple[str, str]] = []
    recent_show = urllib.parse.urlencode(
        {
            "tags": "show_hn",
            "numericFilters": f"created_at_i>{cutoff_ts},points>{min_points}",
            "hitsPerPage": "40",
        }
    )
    requests.append(
        (f"https://hn.algolia.com/api/v1/search?{recent_show}", "show_hn:recent")
    )

    recent_gh_stories = urllib.parse.urlencode(
        {
            "query": "github.com",
            "restrictSearchableAttributes": "url",
            "tags": "story",
            "numericFilters": f"created_at_i>{cutoff_ts},points>{max(min_points, 40)}",
            "hitsPerPage": "40",
        }
    )
    requests.append(
        (f"https://hn.algolia.com/api/v1/search?{recent_gh_stories}", "show_hn:github_stories")
    )

    for sq in queries[:4]:
        q_params = urllib.parse.urlencode(
            {
                "query": sq.query,
                "tags": "story",
                "numericFilters": f"created_at_i>{cutoff_ts - 86400 * 120},points>20",
                "hitsPerPage": "15",
            }
        )
        requests.append(
            (f"https://hn.algolia.com/api/v1/search?{q_params}", f"show_hn:{sq.query}")
        )

    repos: list[CandidateRepo] = []
    warnings: list[str] = []

    def _run(url: str, label: str) -> tuple[list[CandidateRepo], str | None]:
        status, body = _http_get(url, headers={"Accept": "application/json"}, timeout=12)
        if status != 200 or not body:
            return [], f"HN fetch failed for {label} (HTTP {status or 'network'})"
        try:
            payload = json.loads(body)
        except ValueError:
            return [], f"HN returned invalid JSON for {label}"
        hits = payload.get("hits") if isinstance(payload, dict) else None
        if not isinstance(hits, list):
            return [], None
        return parse_hn_hits(hits, label), None

    with ThreadPoolExecutor(max_workers=min(6, len(requests))) as pool:
        futures = [pool.submit(_run, url, label) for url, label in requests]
        for fut in as_completed(futures):
            found, warn = fut.result()
            if warn:
                warnings.append(warn)
            repos.extend(found)

    return repos, warnings


def _pick_best_hn_thread(full_name: str, hits: list[object]) -> tuple[int, int, str] | None:
    target = full_name.lower()
    best: tuple[int, int, str] | None = None
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        url = str(hit.get("url") or "")
        extracted = extract_github_repo_from_url(url)
        if not extracted or extracted.lower() != target:
            continue
        pts = hit.get("points")
        if not isinstance(pts, int) or pts < 10:
            continue
        comments = int(hit.get("num_comments") or 0)
        obj_id = str(hit.get("objectID") or "").strip()
        if not obj_id:
            continue
        hn_url = f"https://news.ycombinator.com/item?id={obj_id}"
        if best is None or pts > best[0]:
            best = (pts, comments, hn_url)
    return best


def enrich_candidates_with_hn(
    candidates: list[CandidateRepo],
    *,
    max_lookups: int = 24,
) -> None:
    """Attach the highest-point HN discussion thread to GitHub candidates missing one."""
    targets = [c for c in candidates if not c.hn_url][:max_lookups]
    if not targets:
        return

    def _lookup(repo: CandidateRepo) -> tuple[CandidateRepo, tuple[int, int, str] | None]:
        params = urllib.parse.urlencode(
            {
                "query": f"github.com/{repo.full_name}",
                "restrictSearchableAttributes": "url",
                "tags": "story",
                "hitsPerPage": "5",
            }
        )
        status, body = _http_get(
            f"https://hn.algolia.com/api/v1/search?{params}",
            headers={"Accept": "application/json"},
            timeout=10,
        )
        if status != 200 or not body:
            return repo, None
        try:
            payload = json.loads(body)
        except ValueError:
            return repo, None
        hits = payload.get("hits") if isinstance(payload, dict) else None
        if not isinstance(hits, list):
            return repo, None
        return repo, _pick_best_hn_thread(repo.full_name, hits)

    with ThreadPoolExecutor(max_workers=min(6, len(targets))) as pool:
        futures = [pool.submit(_lookup, repo) for repo in targets]
        for fut in as_completed(futures):
            try:
                repo, found = fut.result()
            except Exception:
                continue
            if found is not None:
                pts, comments, hn_url = found
                repo.hn_points = pts
                repo.hn_comments = comments
                repo.hn_url = hn_url
                if "hn_thread" not in repo.sources:
                    repo.sources.append("hn_thread")


def fetch_release_radar(
    watch_repos: list[str],
    client: GitHubClient,
    *,
    as_of: date | None = None,
    days: int = 14,
) -> tuple[list[dict[str, str]], list[str]]:
    """Check saved and watched GitHub repos for recent releases."""
    cleaned = list(dict.fromkeys(r.strip() for r in watch_repos if "/" in r.strip()))[:15]
    if not cleaned:
        return [], []

    today = as_of or date.today()
    since_iso = (today - timedelta(days=max(days, 1))).isoformat()
    _ = client.is_authenticated

    releases: list[dict[str, str]] = []
    warnings: list[str] = []

    with ThreadPoolExecutor(max_workers=min(5, len(cleaned))) as pool:
        future_map = {
            pool.submit(client.fetch_recent_releases, repo, since_iso=since_iso): repo
            for repo in cleaned
        }
        for fut in as_completed(future_map):
            try:
                releases.extend(fut.result())
            except Exception as exc:
                warnings.append(f"Release radar failed for {future_map[fut]}: {exc}")

    releases.sort(key=lambda r: (r.get("published_at") or "", r.get("full_name") or ""), reverse=True)
    return releases[:12], warnings
