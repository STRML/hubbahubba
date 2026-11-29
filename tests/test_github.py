"""Tests for GitHub Trending HTML parsing, filtering, merging, and thread-pool fetching."""

from __future__ import annotations

from datetime import date
from pathlib import Path
import threading
import time
import unittest

from hubbahubba.config import load_config
from hubbahubba.github import (
    CandidateRepo,
    GitHubClient,
    clean_readme_excerpt,
    fetch_candidates,
    is_slop_candidate,
    parse_trending_html,
)
from hubbahubba.sanitize import SanitizedQuery

SAMPLE_TRENDING_HTML = """
<html><body>
<article class="Box-row">
  <h2 class="h3 lh-condensed">
    <a href="/coolorg/mlx-prefix-router">
      <span class="text-normal">coolorg /</span> mlx-prefix-router
    </a>
  </h2>
  <p class="col-9 color-fg-muted my-1 pr-4">
    Warm prefix-cache router for local Apple Silicon MLX servers.
  </p>
  <div class="f6 color-fg-muted mt-2">
    <span itemprop="programmingLanguage">Python</span>
    <a href="/coolorg/mlx-prefix-router/stargazers"> 1,420 </a>
    <a href="/coolorg/mlx-prefix-router/forks"> 88 </a>
    <span class="d-inline-block float-sm-right">412 stars this week</span>
  </div>
</article>
<article class="Box-row">
  <h2 class="h3 lh-condensed">
    <a href="/someuser/mlx-serve">someuser / mlx-serve</a>
  </h2>
  <p>User's own local repo name (should be filtered out).</p>
  <div>
    <span itemprop="programmingLanguage">Python</span>
    <a href="/someuser/mlx-serve/stargazers">900</a>
    <span>95 stars this week</span>
  </div>
</article>
</body></html>
"""


class FakeGitHubClient(GitHubClient):
    def __init__(self, config) -> None:
        super().__init__(config)
        self.trending_calls: list[tuple[str | None, str]] = []
        self.readme_calls: list[str] = []
        self._lock = threading.Lock()

    @property
    def is_authenticated(self) -> bool:
        return True

    def fetch_trending(self, *, language=None, since="weekly"):
        time.sleep(0.02)
        with self._lock:
            self.trending_calls.append((language, since))
        if language is None:
            return parse_trending_html(SAMPLE_TRENDING_HTML, "github_trending:weekly:all"), None
        return [
            CandidateRepo(
                full_name="ui-labs/zoom-safe-dnd",
                url="https://github.com/ui-labs/zoom-safe-dnd",
                description="Zoom-resilient pointer capture for React grids.",
                language="TypeScript",
                stars=650,
                stars_period=180,
                stars_period_label="180 stars this week",
                sources=[f"github_trending:{since}:{language}"],
            )
        ], None

    def search_repositories(self, query, *, language=None, created_after=None, pushed_after=None, min_stars=20, per_page=10, source_label="github_search"):
        return [
            CandidateRepo(
                full_name="coolorg/mlx-prefix-router",
                url="https://github.com/coolorg/mlx-prefix-router",
                description="Warm prefix-cache router for local Apple Silicon MLX servers.",
                language="Python",
                stars=1450,
                topics=["mlx", "kv-cache"],
                created_at="2026-10-01",
                pushed_at="2026-11-27",
                sources=[source_label],
            ),
            CandidateRepo(
                full_name="blocked-owner/noisy-repo",
                url="https://github.com/blocked-owner/noisy-repo",
                description="Should be excluded by ignore_owners.",
                language="Python",
                stars=500,
                sources=[source_label],
            ),
            CandidateRepo(
                full_name="other/already-seen",
                url="https://github.com/other/already-seen",
                description="Should be excluded by cooldown.",
                language="Python",
                stars=700,
                sources=[source_label],
            ),
        ], None

    def fetch_readme_excerpt(self, full_name: str, max_chars: int = 1200) -> str:
        time.sleep(0.02)
        with self._lock:
            self.readme_calls.append(full_name)
        return f"README overview for {full_name}"


class TestGitHub(unittest.TestCase):
    def test_parse_trending_html(self) -> None:
        repos = parse_trending_html(SAMPLE_TRENDING_HTML, "github_trending:weekly:all")
        self.assertEqual(len(repos), 2)
        first = repos[0]
        self.assertEqual(first.full_name, "coolorg/mlx-prefix-router")
        self.assertEqual(first.language, "Python")
        self.assertEqual(first.stars, 1420)
        self.assertEqual(first.forks, 88)
        self.assertEqual(first.stars_period, 412)
        self.assertEqual(first.stars_period_label, "412 stars this week")

    def test_clean_readme_excerpt_strips_badges_and_html(self) -> None:
        raw = (
            "[![CI](https://img.shields.io/badge/ci-ok-green)](https://example.com)\n"
            "<p align='center'><img src='logo.png'/></p>\n"
            "# Fast KV Router\n"
            "Routes prefix caches across MLX models without cold eviction.\n"
        )
        cleaned = clean_readme_excerpt(raw, max_chars=200)
        self.assertNotIn("shields.io", cleaned)
        self.assertNotIn("<p", cleaned)
        self.assertIn("Fast KV Router", cleaned)

    def test_fetch_candidates_merges_filters_and_enriches_concurrently(self) -> None:
        cfg = load_config(
            env={"HOME": "/tmp", "HUBBAHUBBA_IGNORE_OWNERS": "blocked-owner"},
            overrides={"fetch_readmes": True},
        )
        fake = FakeGitHubClient(cfg)
        repos, warnings = fetch_candidates(
            [SanitizedQuery(query="mlx kv cache", language="python")],
            ["python", "typescript"],
            cfg,
            as_of=date(2026, 11, 28),
            seen_repos={"other/already-seen"},
            dismissed_repos=set(),
            local_repo_names={"mlx-serve"},
            client=fake,
        )
        self.assertEqual(warnings, [])
        names = [r.full_name for r in repos]
        self.assertEqual(names, ["coolorg/mlx-prefix-router", "ui-labs/zoom-safe-dnd"])
        # Merged star count (1450 > 1420) + kept trending stars_period + merged sources
        top = repos[0]
        self.assertEqual(top.stars, 1450)
        self.assertEqual(top.stars_period, 412)
        self.assertTrue(any(s.startswith("github_trending:") for s in top.sources))
        self.assertTrue(any(s.startswith("github_search:") for s in top.sources))
        self.assertIn("README overview", top.readme_excerpt)
        # All 3 trending targets (all + python + typescript) and both READMEs fetched
        self.assertEqual(len(fake.trending_calls), 3)
        self.assertEqual(set(fake.readme_calls), {"coolorg/mlx-prefix-router", "ui-labs/zoom-safe-dnd"})

    def test_anti_slop_and_starred_exclusion_and_hn_merge(self) -> None:
        slop = CandidateRepo(
            full_name="lists/awesome-ai-prompts",
            url="https://github.com/lists/awesome-ai-prompts",
            description="Curated list of prompts for LLMs",
            language="",
            stars=9000,
        )
        real = CandidateRepo(
            full_name="real/awesome-kv-engine",
            url="https://github.com/real/awesome-kv-engine",
            description="Fast KV engine in Rust",
            language="Rust",
            stars=400,
        )
        self.assertTrue(is_slop_candidate(slop))
        self.assertFalse(is_slop_candidate(real))

        cfg = load_config(env={"HOME": "/tmp"}, overrides={"fetch_readmes": False})
        fake = FakeGitHubClient(cfg)
        hn_hit = CandidateRepo(
            full_name="coolorg/mlx-prefix-router",
            url="https://github.com/coolorg/mlx-prefix-router",
            description="Show HN: Prefix router",
            hn_points=280,
            hn_comments=74,
            hn_url="https://news.ycombinator.com/item?id=99999",
            sources=["show_hn:recent"],
        )
        repos, _ = fetch_candidates(
            [SanitizedQuery(query="mlx kv cache", language="python")],
            ["python"],
            cfg,
            as_of=date(2026, 11, 28),
            starred_repos={"ui-labs/zoom-safe-dnd"},
            local_repo_names={"mlx-serve"},
            extra_candidates=[hn_hit, slop],
            client=fake,
        )
        names = [r.full_name for r in repos]
        self.assertIn("coolorg/mlx-prefix-router", names)
        self.assertNotIn("ui-labs/zoom-safe-dnd", names)  # excluded as already starred
        self.assertNotIn("lists/awesome-ai-prompts", names)  # filtered as slop
        top = next(r for r in repos if r.full_name == "coolorg/mlx-prefix-router")
        self.assertEqual(top.hn_points, 280)
        self.assertEqual(top.hn_url, "https://news.ycombinator.com/item?id=99999")


if __name__ == "__main__":
    unittest.main()
