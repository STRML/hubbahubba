"""GitHub Trending & Search API candidate fetcher (zero external dependencies).

Never receives private autodream text: only takes sanitized generic queries
and language slugs.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, timedelta
from html.parser import HTMLParser
import json
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request

from .config import Config
from .sanitize import SanitizedQuery

USER_AGENT = "hubbahubba/0.1 (+https://github.com/STRML/hubbahubba)"
PERIOD_STARS_RE = re.compile(
    r"([0-9][0-9,]*)\s+stars\s+(today|this week|this month)", re.IGNORECASE
)
REPO_HREF_RE = re.compile(r"^/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$")
BADGE_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
HTML_TAG_RE = re.compile(r"<[^>]+>")


@dataclass
class CandidateRepo:
    full_name: str
    url: str
    description: str = ""
    language: str = ""
    stars: int = 0
    forks: int = 0
    stars_period: int | None = None
    stars_period_label: str = ""
    topics: list[str] = field(default_factory=list)
    created_at: str = ""
    pushed_at: str = ""
    license_name: str = ""
    sources: list[str] = field(default_factory=list)
    readme_excerpt: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "full_name": self.full_name,
            "url": self.url,
            "description": self.description,
            "language": self.language,
            "stars": self.stars,
            "forks": self.forks,
            "stars_period": self.stars_period,
            "stars_period_label": self.stars_period_label,
            "topics": list(self.topics),
            "created_at": self.created_at,
            "pushed_at": self.pushed_at,
            "license_name": self.license_name,
            "sources": list(self.sources),
            "readme_excerpt": self.readme_excerpt,
        }


class _TrendingHTMLParser(HTMLParser):
    """Parse GitHub's /trending HTML into CandidateRepo items."""

    def __init__(self, source_label: str) -> None:
        super().__init__(convert_charrefs=True)
        self.source_label = source_label
        self.repos: list[CandidateRepo] = []
        self._in_article = False
        self._article_depth = 0
        self._in_h2 = False
        self._in_p = False
        self._capture_target: str | None = None
        self._buf: list[str] = []
        self._current: dict[str, object] | None = None
        self._article_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        cls = attr_map.get("class") or ""

        if tag == "article" and "Box-row" in cls.split():
            self._in_article = True
            self._article_depth = 1
            self._current = {
                "full_name": "",
                "description": "",
                "language": "",
                "stars": 0,
                "forks": 0,
            }
            self._article_text = []
            return

        if not self._in_article or self._current is None:
            return

        if tag == "article":
            self._article_depth += 1

        if tag == "h2":
            self._in_h2 = True
        elif tag == "a":
            href = (attr_map.get("href") or "").strip()
            if self._in_h2 and not self._current["full_name"]:
                match = REPO_HREF_RE.match(href)
                if match:
                    self._current["full_name"] = match.group(1)
            elif href.endswith("/stargazers"):
                self._capture_target = "stars"
                self._buf = []
            elif href.endswith("/forks"):
                self._capture_target = "forks"
                self._buf = []
        elif tag == "p" and not self._current["description"]:
            self._in_p = True
            self._capture_target = "description"
            self._buf = []
        elif tag == "span" and attr_map.get("itemprop") == "programmingLanguage":
            self._capture_target = "language"
            self._buf = []

    def handle_data(self, data: str) -> None:
        if not self._in_article:
            return
        self._article_text.append(data)
        if self._capture_target is not None:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if not self._in_article or self._current is None:
            return

        if tag == "h2":
            self._in_h2 = False
        elif tag == "p" and self._in_p:
            self._in_p = False
            if self._capture_target == "description":
                self._current["description"] = re.sub(r"\s+", " ", "".join(self._buf)).strip()
                self._capture_target = None
                self._buf = []
        elif tag == "a" and self._capture_target in ("stars", "forks"):
            raw_num = re.sub(r"[^0-9]", "", "".join(self._buf))
            if raw_num.isdigit():
                self._current[self._capture_target] = int(raw_num)
            self._capture_target = None
            self._buf = []
        elif tag == "span" and self._capture_target == "language":
            self._current["language"] = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            self._capture_target = None
            self._buf = []
        elif tag == "article":
            self._article_depth -= 1
            if self._article_depth <= 0:
                self._finalize_article()
                self._in_article = False
                self._current = None

    def _finalize_article(self) -> None:
        if not self._current:
            return
        full_name = str(self._current.get("full_name") or "").strip()
        if not full_name or "/" not in full_name:
            return
        all_text = re.sub(r"\s+", " ", " ".join(self._article_text))
        period_match = PERIOD_STARS_RE.search(all_text)
        stars_period: int | None = None
        period_label = ""
        if period_match:
            stars_period = int(period_match.group(1).replace(",", ""))
            period_label = f"{period_match.group(1)} stars {period_match.group(2)}"

        self.repos.append(
            CandidateRepo(
                full_name=full_name,
                url=f"https://github.com/{full_name}",
                description=str(self._current.get("description") or ""),
                language=str(self._current.get("language") or ""),
                stars=int(self._current.get("stars") or 0),
                forks=int(self._current.get("forks") or 0),
                stars_period=stars_period,
                stars_period_label=period_label,
                sources=[self.source_label],
            )
        )


def parse_trending_html(html: str, source_label: str = "github_trending") -> list[CandidateRepo]:
    parser = _TrendingHTMLParser(source_label)
    parser.feed(html)
    parser.close()
    return parser.repos


def clean_readme_excerpt(raw_markdown: str, max_chars: int = 1200) -> str:
    if not raw_markdown:
        return ""
    text = BADGE_IMG_RE.sub("", raw_markdown)
    text = HTML_TAG_RE.sub(" ", text)
    lines = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("[![") or line.startswith("!["):
            continue
        if set(line) <= set("-=_*#`| "):
            continue
        lines.append(line)
        if sum(len(x) for x in lines) >= max_chars + 200:
            break
    joined = re.sub(r"\s+", " ", " ".join(lines)).strip()
    if len(joined) > max_chars:
        return joined[: max_chars - 1].rsplit(" ", 1)[0].rstrip() + "…"
    return joined


def _http_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 20,
) -> tuple[int, str]:
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return resp.status, body
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, ""


class GitHubClient:
    """Fetches GitHub Trending pages and GitHub Search API results."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._gh_bin = shutil.which("gh")
        self._gh_ready: bool | None = None

    def _can_use_gh(self) -> bool:
        if self.config.github_token:
            return False
        if self._gh_ready is not None:
            return self._gh_ready
        if not self._gh_bin:
            self._gh_ready = False
            return False
        try:
            proc = subprocess.run(
                [self._gh_bin, "auth", "status"],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            self._gh_ready = proc.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            self._gh_ready = False
        return self._gh_ready

    @property
    def is_authenticated(self) -> bool:
        return bool(self.config.github_token) or self._can_use_gh()

    def fetch_trending(self, *, language: str | None = None, since: str = "weekly") -> tuple[list[CandidateRepo], str | None]:
        lang_slug = urllib.parse.quote(language.lower(), safe="") if language else ""
        base = f"https://github.com/trending/{lang_slug}" if lang_slug else "https://github.com/trending"
        url = f"{base}?since={urllib.parse.quote(since, safe='')}"
        label = f"github_trending:{since}:{language.lower()}" if language else f"github_trending:{since}:all"
        status, html = _http_get(url, headers={"Accept": "text/html"}, timeout=20)
        if status != 200 or not html:
            return [], f"trending fetch failed for {label} (HTTP {status or 'network'})"
        repos = parse_trending_html(html, source_label=label)
        return repos, None

    def _api_get_json(self, endpoint: str, params: dict[str, str]) -> tuple[dict | None, str | None]:
        if self._can_use_gh() and self._gh_bin:
            query_str = urllib.parse.urlencode(params)
            full_endpoint = f"{endpoint}?{query_str}" if query_str else endpoint
            try:
                proc = subprocess.run(
                    [self._gh_bin, "api", full_endpoint],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                return None, f"gh api failed: {exc}"
            if proc.returncode != 0:
                err = (proc.stderr or "").strip().splitlines()
                return None, f"gh api error: {err[0] if err else proc.returncode}"
            try:
                parsed = json.loads(proc.stdout)
                return (parsed if isinstance(parsed, dict) else None), None
            except ValueError:
                return None, "gh api returned invalid JSON"

        query_str = urllib.parse.urlencode(params)
        url = f"https://api.github.com/{endpoint.lstrip('/')}?{query_str}"
        headers = {"Accept": "application/vnd.github+json"}
        if self.config.github_token:
            headers["Authorization"] = f"Bearer {self.config.github_token}"
        status, body = _http_get(url, headers=headers, timeout=20)
        if status == 403:
            return None, "GitHub API rate limit reached (HTTP 403)"
        if status != 200 or not body:
            return None, f"GitHub API request failed (HTTP {status or 'network'})"
        try:
            parsed = json.loads(body)
            return (parsed if isinstance(parsed, dict) else None), None
        except ValueError:
            return None, "GitHub API returned invalid JSON"

    def search_repositories(
        self,
        query: str,
        *,
        language: str | None = None,
        created_after: str | None = None,
        pushed_after: str | None = None,
        min_stars: int = 20,
        per_page: int = 10,
        source_label: str = "github_search",
    ) -> tuple[list[CandidateRepo], str | None]:
        parts = [query]
        if language:
            parts.append(f"language:{language}")
        if created_after:
            parts.append(f"created:>={created_after}")
        if pushed_after:
            parts.append(f"pushed:>={pushed_after}")
        parts.append(f"stars:>={min_stars}")
        parts.append("archived:false")
        parts.append("fork:false")

        payload, err = self._api_get_json(
            "search/repositories",
            {
                "q": " ".join(parts),
                "sort": "stars",
                "order": "desc",
                "per_page": str(per_page),
            },
        )
        if err or not payload:
            return [], err

        repos: list[CandidateRepo] = []
        for item in payload.get("items") or []:
            if not isinstance(item, dict):
                continue
            if item.get("archived") or item.get("fork") or item.get("private"):
                continue
            full_name = str(item.get("full_name") or "").strip()
            if not full_name:
                continue
            license_obj = item.get("license")
            license_name = ""
            if isinstance(license_obj, dict):
                license_name = str(license_obj.get("spdx_id") or license_obj.get("name") or "")
            topics = [
                str(t).strip()
                for t in (item.get("topics") or [])
                if isinstance(t, str) and t.strip()
            ]
            repos.append(
                CandidateRepo(
                    full_name=full_name,
                    url=str(item.get("html_url") or f"https://github.com/{full_name}"),
                    description=str(item.get("description") or "").strip(),
                    language=str(item.get("language") or "").strip(),
                    stars=int(item.get("stargazers_count") or 0),
                    forks=int(item.get("forks_count") or 0),
                    topics=topics[:10],
                    created_at=str(item.get("created_at") or "")[:10],
                    pushed_at=str(item.get("pushed_at") or "")[:10],
                    license_name=license_name,
                    sources=[source_label],
                )
            )
        return repos, None

    def fetch_readme_excerpt(self, full_name: str, max_chars: int = 1200) -> str:
        if self._can_use_gh() and self._gh_bin:
            try:
                proc = subprocess.run(
                    [
                        self._gh_bin,
                        "api",
                        "-H",
                        "Accept: application/vnd.github.raw+json",
                        f"repos/{full_name}/readme",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=12,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout:
                    return clean_readme_excerpt(proc.stdout, max_chars=max_chars)
            except (OSError, subprocess.TimeoutExpired):
                return ""
            return ""

        headers = {"Accept": "application/vnd.github.raw+json"}
        if self.config.github_token:
            headers["Authorization"] = f"Bearer {self.config.github_token}"
        status, body = _http_get(
            f"https://api.github.com/repos/{full_name}/readme",
            headers=headers,
            timeout=12,
        )
        if status != 200 or not body:
            return ""
        return clean_readme_excerpt(body, max_chars=max_chars)


def _merge_candidate(existing: CandidateRepo, incoming: CandidateRepo) -> None:
    if not existing.description and incoming.description:
        existing.description = incoming.description
    if not existing.language and incoming.language:
        existing.language = incoming.language
    if incoming.stars > existing.stars:
        existing.stars = incoming.stars
    if incoming.forks > existing.forks:
        existing.forks = incoming.forks
    if incoming.stars_period is not None and (
        existing.stars_period is None or incoming.stars_period > existing.stars_period
    ):
        existing.stars_period = incoming.stars_period
        existing.stars_period_label = incoming.stars_period_label
    if not existing.created_at and incoming.created_at:
        existing.created_at = incoming.created_at
    if not existing.pushed_at and incoming.pushed_at:
        existing.pushed_at = incoming.pushed_at
    if not existing.license_name and incoming.license_name:
        existing.license_name = incoming.license_name
    for topic in incoming.topics:
        if topic not in existing.topics:
            existing.topics.append(topic)
    for src in incoming.sources:
        if src not in existing.sources:
            existing.sources.append(src)


def _pre_rank_score(repo: CandidateRepo) -> float:
    score = 0.0
    search_hits = sum(1 for src in repo.sources if src.startswith("github_search:"))
    trending_hits = sum(1 for src in repo.sources if src.startswith("github_trending:"))
    score += search_hits * 4.0
    score += trending_hits * 2.5
    if repo.stars_period:
        score += min(repo.stars_period / 250.0, 4.0)
    if repo.stars > 0:
        score += min(repo.stars / 2000.0, 2.0)
    if repo.description:
        score += 0.5
    return score


def fetch_candidates(
    queries: list[SanitizedQuery],
    languages: list[str],
    config: Config,
    *,
    as_of: date | None = None,
    seen_repos: set[str] | None = None,
    dismissed_repos: set[str] | None = None,
    local_repo_names: set[str] | None = None,
    client: GitHubClient | None = None,
) -> tuple[list[CandidateRepo], list[str]]:
    """Fetch, merge, filter, and optionally enrich trending/rising GitHub candidates."""
    today = as_of or date.today()
    gh = client or GitHubClient(config)
    warnings: list[str] = []
    merged: dict[str, CandidateRepo] = {}

    def absorb(items: list[CandidateRepo]) -> None:
        for repo in items:
            key = repo.full_name.lower()
            if key in merged:
                _merge_candidate(merged[key], repo)
            else:
                merged[key] = repo

    # Evaluate auth once on the main thread before fanning out worker threads.
    authed = gh.is_authenticated

    trending_targets: list[str | None] = [None] + list(languages[:3])
    max_workers = min(6, max(1, len(trending_targets)))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        trending_futures = [
            pool.submit(gh.fetch_trending, language=lang, since=config.trending_since)
            for lang in trending_targets
        ]
        for future in as_completed(trending_futures):
            repos, warn = future.result()
            if warn:
                warnings.append(warn)
            absorb(repos)

    created_cutoff = (today - timedelta(days=120)).isoformat()
    pushed_cutoff = (today - timedelta(days=45)).isoformat()
    query_limit = config.max_search_queries if authed else min(config.max_search_queries, 6)

    for sq in queries[:query_limit]:
        rising_repos, warn = gh.search_repositories(
            sq.query,
            language=sq.language,
            created_after=created_cutoff,
            min_stars=15,
            per_page=8,
            source_label=f"github_search:rising:{sq.query}",
        )
        if warn:
            warnings.append(warn)
            if "rate limit" in warn.lower():
                break
        absorb(rising_repos)

        if authed:
            active_repos, warn = gh.search_repositories(
                sq.query,
                language=sq.language,
                pushed_after=pushed_cutoff,
                min_stars=40,
                per_page=6,
                source_label=f"github_search:active:{sq.query}",
            )
            if warn:
                warnings.append(warn)
                if "rate limit" in warn.lower():
                    break
            absorb(active_repos)

    blocked_full = {r.lower() for r in config.ignore_repos}
    if seen_repos:
        blocked_full.update(r.lower() for r in seen_repos)
    if dismissed_repos:
        blocked_full.update(r.lower() for r in dismissed_repos)
    blocked_owners = {o.lower() for o in config.ignore_owners}
    local_names = {n.lower() for n in (local_repo_names or set())}

    filtered: list[CandidateRepo] = []
    for key, repo in merged.items():
        if key in blocked_full:
            continue
        owner, _, name = key.partition("/")
        if owner in blocked_owners:
            continue
        if name in local_names:
            continue
        filtered.append(repo)

    filtered.sort(key=_pre_rank_score, reverse=True)
    selected = filtered[: config.max_candidates]

    if config.fetch_readmes and selected:
        readme_limit = min(len(selected), 20 if authed else 8)
        targets = selected[:readme_limit]
        with ThreadPoolExecutor(max_workers=min(6, len(targets))) as pool:
            future_to_repo = {
                pool.submit(gh.fetch_readme_excerpt, repo.full_name): repo
                for repo in targets
            }
            for future in as_completed(future_to_repo):
                repo = future_to_repo[future]
                try:
                    repo.readme_excerpt = future.result()
                except Exception:
                    repo.readme_excerpt = ""

    return selected, warnings
