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
    hn_points: int | None = None
    hn_comments: int | None = None
    hn_url: str = ""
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
            "hn_points": self.hn_points,
            "hn_comments": self.hn_comments,
            "hn_url": self.hn_url,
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

    def fetch_readme_raw(self, full_name: str) -> str:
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
                    return proc.stdout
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
        return body if status == 200 else ""

    def fetch_readme_excerpt(self, full_name: str, max_chars: int = 1200) -> str:
        raw = self.fetch_readme_raw(full_name)
        return clean_readme_excerpt(raw, max_chars=max_chars) if raw else ""

    def _api_get_any(self, endpoint: str, params: dict[str, str] | None = None) -> tuple[object | None, str | None]:
        params = params or {}
        if self._can_use_gh() and self._gh_bin:
            query_str = urllib.parse.urlencode(params)
            full_endpoint = f"{endpoint}?{query_str}" if query_str else endpoint
            try:
                proc = subprocess.run(
                    [self._gh_bin, "api", full_endpoint],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                return None, f"gh api failed: {exc}"
            if proc.returncode != 0:
                err = (proc.stderr or "").strip().splitlines()
                return None, f"gh api error: {err[0] if err else proc.returncode}"
            try:
                return json.loads(proc.stdout), None
            except ValueError:
                return None, "gh api returned invalid JSON"

        query_str = urllib.parse.urlencode(params)
        url = f"https://api.github.com/{endpoint.lstrip('/')}" + (f"?{query_str}" if query_str else "")
        headers = {"Accept": "application/vnd.github+json"}
        if self.config.github_token:
            headers["Authorization"] = f"Bearer {self.config.github_token}"
        status, body = _http_get(url, headers=headers, timeout=15)
        if status == 403:
            return None, "GitHub API rate limit reached (HTTP 403)"
        if status != 200 or not body:
            return None, f"GitHub API request failed (HTTP {status or 'network'})"
        try:
            return json.loads(body), None
        except ValueError:
            return None, "GitHub API returned invalid JSON"

    def fetch_user_starred(self, *, max_pages: int = 3) -> set[str]:
        """Return lowercase owner/repo set of the authenticated user's GitHub stars."""
        if not self.is_authenticated:
            return set()
        starred: set[str] = set()
        for page in range(1, max_pages + 1):
            payload, err = self._api_get_any(
                "user/starred", {"per_page": "100", "page": str(page)}
            )
            if err or not isinstance(payload, list) or not payload:
                break
            for item in payload:
                if isinstance(item, dict):
                    name = str(item.get("full_name") or "").strip().lower()
                    if name:
                        starred.add(name)
            if len(payload) < 100:
                break
        return starred

    def star_repository(self, full_name: str) -> tuple[bool, str]:
        """Star a repository on GitHub via `gh api` or GITHUB_TOKEN."""
        cleaned = full_name.strip()
        if "/" not in cleaned:
            return False, f"Invalid repo name: {full_name!r}"

        if self._can_use_gh() and self._gh_bin:
            try:
                proc = subprocess.run(
                    [self._gh_bin, "api", "-X", "PUT", f"user/starred/{cleaned}"],
                    capture_output=True,
                    text=True,
                    timeout=12,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                return False, f"gh api failed: {exc}"
            if proc.returncode == 0:
                return True, f"Starred {cleaned} on GitHub"
            err = (proc.stderr or proc.stdout or "").strip().splitlines()
            return False, err[0] if err else f"gh api exited {proc.returncode}"

        if not self.config.github_token:
            return False, "Sign in with `gh auth login` or set GITHUB_TOKEN to star repos"

        req = urllib.request.Request(
            f"https://api.github.com/user/starred/{cleaned}",
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.config.github_token}",
                "Content-Length": "0",
            },
            method="PUT",
        )
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                if resp.status in (200, 204):
                    return True, f"Starred {cleaned} on GitHub"
                return False, f"GitHub returned HTTP {resp.status}"
        except urllib.error.HTTPError as exc:
            return False, f"GitHub returned HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return False, f"Network error: {exc}"

    def fetch_recent_releases(self, full_name: str, *, since_iso: str) -> list[dict[str, str]]:
        """Fetch non-draft GitHub releases published on or after since_iso."""
        payload, err = self._api_get_any(f"repos/{full_name}/releases", {"per_page": "3"})
        if err or not isinstance(payload, list):
            return []
        recent: list[dict[str, str]] = []
        for item in payload:
            if not isinstance(item, dict) or item.get("draft"):
                continue
            published = str(item.get("published_at") or item.get("created_at") or "")[:10]
            if not published or published < since_iso:
                continue
            body_raw = str(item.get("body") or "")
            summary = clean_readme_excerpt(body_raw, max_chars=240)
            recent.append(
                {
                    "full_name": full_name,
                    "tag": str(item.get("tag_name") or "").strip(),
                    "name": str(item.get("name") or item.get("tag_name") or "").strip(),
                    "published_at": published,
                    "url": str(item.get("html_url") or f"https://github.com/{full_name}/releases"),
                    "summary": summary,
                }
            )
        return recent

    def fetch_repo_details(self, full_name: str) -> dict[str, object]:
        """Concurrently fetch live README, top-level tree, metadata, and latest release for TUI inspection."""
        # Evaluate auth once before spawning threads.
        _ = self.is_authenticated

        def _meta():
            data, _ = self._api_get_any(f"repos/{full_name}")
            return data if isinstance(data, dict) else {}

        def _tree():
            data, _ = self._api_get_any(f"repos/{full_name}/contents")
            if not isinstance(data, list):
                return []
            entries = []
            for item in data:
                if isinstance(item, dict) and item.get("name"):
                    entries.append(
                        {
                            "name": str(item["name"]),
                            "type": str(item.get("type") or "file"),
                            "size": int(item.get("size") or 0),
                        }
                    )
            entries.sort(key=lambda e: (0 if e["type"] == "dir" else 1, e["name"].lower()))
            return entries[:24]

        def _release():
            data, _ = self._api_get_any(f"repos/{full_name}/releases/latest")
            if not isinstance(data, dict) or not data.get("tag_name"):
                return None
            return {
                "tag": str(data.get("tag_name") or ""),
                "published_at": str(data.get("published_at") or "")[:10],
                "name": str(data.get("name") or data.get("tag_name") or ""),
            }

        with ThreadPoolExecutor(max_workers=4) as pool:
            f_meta = pool.submit(_meta)
            f_tree = pool.submit(_tree)
            f_rel = pool.submit(_release)
            f_readme = pool.submit(self.fetch_readme_raw, full_name)
            meta = f_meta.result()
            tree = f_tree.result()
            release = f_rel.result()
            readme = f_readme.result()

        license_obj = meta.get("license")
        license_name = ""
        if isinstance(license_obj, dict):
            license_name = str(license_obj.get("spdx_id") or license_obj.get("name") or "")

        return {
            "full_name": full_name,
            "description": str(meta.get("description") or "").strip(),
            "language": str(meta.get("language") or "").strip(),
            "stars": int(meta.get("stargazers_count") or 0),
            "forks": int(meta.get("forks_count") or 0),
            "open_issues": int(meta.get("open_issues_count") or 0),
            "license_name": license_name,
            "default_branch": str(meta.get("default_branch") or "main"),
            "pushed_at": str(meta.get("pushed_at") or "")[:10],
            "created_at": str(meta.get("created_at") or "")[:10],
            "latest_release": release,
            "tree": tree,
            "readme": readme,
        }


SLOP_NAME_RE = re.compile(
    r"(?:^|/)(?:awesome[-_]|.*[-_]cheatsheet$|.*[-_]interview[-_]|.*[-_]roadmap$|.*[-_]prompts?$)",
    re.IGNORECASE,
)
SLOP_DESC_RE = re.compile(
    r"\b(?:curated list of|awesome list|collection of prompts|interview questions|cheat ?sheet|study guide)\b",
    re.IGNORECASE,
)


def is_slop_candidate(repo: CandidateRepo) -> bool:
    """Detect low-signal curated lists / prompt dumps without real code."""
    lang = (repo.language or "").strip().lower()
    no_code_lang = lang in ("", "markdown", "mdx", "text", "tex")
    if SLOP_NAME_RE.search(repo.full_name) and no_code_lang:
        return True
    if SLOP_DESC_RE.search(repo.description or "") and no_code_lang:
        return True
    topics_lower = {t.lower() for t in repo.topics}
    if ("awesome" in topics_lower or "awesome-list" in topics_lower) and no_code_lang:
        return True
    return False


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
    if incoming.hn_points is not None and (
        existing.hn_points is None or incoming.hn_points > existing.hn_points
    ):
        existing.hn_points = incoming.hn_points
        existing.hn_comments = incoming.hn_comments
        if incoming.hn_url:
            existing.hn_url = incoming.hn_url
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
    hn_hits = sum(1 for src in repo.sources if src.startswith("show_hn:"))
    score += search_hits * 4.0
    score += trending_hits * 2.5
    score += hn_hits * 3.5
    if repo.hn_points:
        score += min(repo.hn_points / 80.0, 4.0)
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
    starred_repos: set[str] | None = None,
    local_repo_names: set[str] | None = None,
    extra_candidates: list[CandidateRepo] | None = None,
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

    if extra_candidates:
        absorb(extra_candidates)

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
    if starred_repos:
        blocked_full.update(r.lower() for r in starred_repos)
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
        if config.filter_slop and is_slop_candidate(repo):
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
