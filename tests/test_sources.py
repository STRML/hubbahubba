"""Tests for Show HN parsing, Release Radar, standalone --from-git collector, and taste memory."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from hubbahubba.config import load_config
from hubbahubba.git_corpus import collect_git_corpus, merge_corpora
from hubbahubba.github import GitHubClient
from hubbahubba.pipeline import stage_extract
from hubbahubba.prompts import build_extract_prompt, build_rank_prompt
from hubbahubba.session_corpus import collect_session_corpus
from hubbahubba.sources import (
    _pick_best_hn_thread,
    extract_github_repo_from_url,
    fetch_release_radar,
    parse_hn_hits,
)
from hubbahubba.state import StateStore

MOCK_AGENT = Path(__file__).resolve().parent / "mock_agent.py"


class _FakeReleaseClient(GitHubClient):
    @property
    def is_authenticated(self) -> bool:
        return True

    def fetch_recent_releases(self, full_name: str, *, since_iso: str) -> list[dict[str, str]]:
        if full_name == "org/saved-tool":
            return [
                {
                    "full_name": full_name,
                    "tag": "v1.4.0",
                    "name": "v1.4.0",
                    "published_at": "2026-11-26",
                    "url": "https://github.com/org/saved-tool/releases/tag/v1.4.0",
                    "summary": "Added prefix cache LRU support.",
                }
            ]
        return []


class TestSourcesAndStandaloneGit(unittest.TestCase):
    def test_extract_github_repo_from_url_and_parse_hn_hits(self) -> None:
        self.assertEqual(
            extract_github_repo_from_url("https://github.com/coolorg/fast-cache/tree/main"),
            "coolorg/fast-cache",
        )
        self.assertIsNone(extract_github_repo_from_url("https://github.com/topics/python"))
        self.assertIsNone(extract_github_repo_from_url("https://example.com/blog"))

        hits = [
            {
                "objectID": "42001",
                "title": "Show HN: Fast KV cache router for local inference",
                "url": "https://github.com/coolorg/fast-cache",
                "points": 185,
                "num_comments": 47,
            },
            {
                "objectID": "42002",
                "title": "Show HN: Non-GitHub launch",
                "url": "https://demo.example.com",
                "points": 90,
                "num_comments": 12,
            },
        ]
        repos = parse_hn_hits(hits, "show_hn:recent")
        self.assertEqual(len(repos), 1)
        self.assertEqual(repos[0].full_name, "coolorg/fast-cache")
        self.assertEqual(repos[0].hn_points, 185)
        self.assertEqual(repos[0].hn_comments, 47)
        self.assertEqual(repos[0].hn_url, "https://news.ycombinator.com/item?id=42001")
        self.assertNotIn("Show HN:", repos[0].description)

        best = _pick_best_hn_thread(
            "coolorg/fast-cache",
            [
                {"objectID": "1", "url": "https://github.com/coolorg/fast-cache", "points": 45, "num_comments": 10},
                {"objectID": "2", "url": "https://github.com/coolorg/fast-cache/tree/main", "points": 310, "num_comments": 88},
                {"objectID": "3", "url": "https://github.com/other/repo", "points": 999, "num_comments": 200},
            ],
        )
        self.assertEqual(best, (310, 88, "https://news.ycombinator.com/item?id=2"))

    def test_fetch_release_radar(self) -> None:
        cfg = load_config(env={"HOME": "/tmp"})
        releases, warnings = fetch_release_radar(
            ["org/saved-tool", "org/quiet-tool"],
            _FakeReleaseClient(cfg),
            as_of=date(2026, 11, 28),
            days=14,
        )
        self.assertEqual(warnings, [])
        self.assertEqual(len(releases), 1)
        self.assertEqual(releases[0]["tag"], "v1.4.0")

    def test_standalone_git_corpus_and_extract_without_autodream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "my-widget-engine"
            repo.mkdir()
            subprocess.run(["git", "-C", str(repo), "init", "-b", "feat/zoom-fix"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "dev@example.com"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Dev"], check=True)
            (repo / "pyproject.toml").write_text('[project]\nname = "my-widget-engine"\n', encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-m", "fix: prevent handle drift at 125% zoom"],
                check=True,
                capture_output=True,
            )

            corpus = collect_git_corpus((root,), lookback_days=14)
            self.assertIn("my-widget-engine", corpus.projects)
            self.assertEqual(corpus.sessions_scanned, 1)
            self.assertIn("python", corpus.skills_used)
            self.assertEqual(len(corpus.open_work_threads), 1)
            self.assertIn("feat/zoom-fix", str(corpus.open_work_threads[0]["title"]))

            merged = merge_corpora(corpus, corpus)
            self.assertIn("my-widget-engine", merged.projects)

            # Run full stage_extract with NO autodream dir, purely via --from-git!
            cfg = load_config(
                env={
                    "HOME": tmp,
                    "AUTODREAM_DIR": str(root / "missing-autodream"),
                    "DREAMS_DIR": str(root / "missing-dreams"),
                    "HUBBAHUBBA_DIR": str(root / "hh"),
                    "HUBBAHUBBA_ENGINE": "claude",
                    "HUBBAHUBBA_AGENT_BIN": str(MOCK_AGENT),
                },
                overrides={"git_roots": (root,)},
            )
            bundle = stage_extract(cfg, save_artifact=False)
            self.assertEqual(bundle["sources"], ["git"])
            self.assertIn("problems", bundle["profile"])

    def test_standalone_session_corpus_and_extract_without_autodream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_dir = root / "claude_sessions" / "proj-a"
            claude_sub = claude_dir / "subagents"
            omp_dir = root / "omp_sessions"
            codex_dir = root / "codex_sessions" / "2026" / "11" / "28"
            for d in (claude_dir, claude_sub, omp_dir, codex_dir):
                d.mkdir(parents=True)

            # Claude Code JSONL (real user prompt + noise that must be filtered)
            (claude_dir / "sess1.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "type": "user",
                                "isMeta": True,
                                "cwd": "/tmp/work/kv-router",
                                "message": {"role": "user", "content": "META NOISE SHOULD SKIP"},
                            }
                        ),
                        json.dumps(
                            {
                                "type": "user",
                                "isSidechain": True,
                                "cwd": "/tmp/work/kv-router",
                                "message": {"role": "user", "content": "SIDECHAIN SHOULD SKIP"},
                            }
                        ),
                        json.dumps(
                            {
                                "type": "user",
                                "cwd": "/tmp/work/kv-router",
                                "message": {
                                    "role": "user",
                                    "content": "<local-command-caveat>ignore me</local-command-caveat>",
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "type": "user",
                                "cwd": "/tmp/work/kv-router",
                                "message": {
                                    "role": "user",
                                    "content": "Fix prefix-cache eviction latency when swapping warm MLX models",
                                },
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            # Subagent & sandbox logs should be skipped entirely
            (claude_sub / "sub.jsonl").write_text(
                json.dumps(
                    {
                        "type": "user",
                        "cwd": "/tmp/work/sub-only",
                        "message": {"role": "user", "content": "SUBAGENT SHOULD SKIP"},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            (claude_dir / "sandbox.jsonl").write_text(
                json.dumps(
                    {
                        "type": "user",
                        "cwd": "/private/var/folders/ab/cd/T/trig-9999/repo",
                        "message": {"role": "user", "content": "SANDBOX PROMPT SHOULD SKIP"},
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            # OMP JSONL
            (omp_dir / "sess2.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps({"type": "session", "cwd": "/tmp/work/ui-grid"}),
                        json.dumps(
                            {
                                "type": "message",
                                "message": {
                                    "role": "user",
                                    "content": [
                                        {
                                            "type": "text",
                                            "text": "Investigate pointer drag handle drift at 125% browser zoom",
                                        }
                                    ],
                                },
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            # Codex JSONL
            (codex_dir / "rollout-1.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps({"type": "session_meta", "payload": {"cwd": "/tmp/work/rust-rpc"}}),
                        json.dumps(
                            {
                                "type": "response_item",
                                "payload": {
                                    "role": "user",
                                    "content": [
                                        {
                                            "type": "input_text",
                                            "text": "Build zero-copy framed RPC decoder with backpressure in Rust",
                                        }
                                    ],
                                },
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            corpus = collect_session_corpus(
                (root / "claude_sessions", omp_dir, root / "codex_sessions"),
                lookback_days=14,
            )
            self.assertEqual(corpus.sessions_scanned, 3)
            self.assertEqual(corpus.sessions_excluded_sandbox, 1)
            self.assertEqual(set(corpus.projects), {"kv-router", "ui-grid", "rust-rpc"})
            joined_goals = " ".join(
                g for proj in corpus.projects.values() for g in proj.goals
            )
            self.assertIn("prefix-cache eviction", joined_goals)
            self.assertIn("pointer drag handle drift", joined_goals)
            self.assertIn("zero-copy framed RPC", joined_goals)
            self.assertNotIn("META NOISE", joined_goals)
            self.assertNotIn("SIDECHAIN", joined_goals)
            self.assertNotIn("SUBAGENT", joined_goals)
            self.assertNotIn("SANDBOX", joined_goals)

            # Full stage_extract with NO autodream dir, purely via --from-sessions
            cfg = load_config(
                env={
                    "HOME": tmp,
                    "AUTODREAM_DIR": str(root / "missing-autodream"),
                    "DREAMS_DIR": str(root / "missing-dreams"),
                    "HUBBAHUBBA_DIR": str(root / "hh"),
                    "HUBBAHUBBA_ENGINE": "claude",
                    "HUBBAHUBBA_AGENT_BIN": str(MOCK_AGENT),
                },
                overrides={
                    "from_sessions": True,
                    "session_roots": (root / "claude_sessions", omp_dir, root / "codex_sessions"),
                },
            )
            bundle = stage_extract(cfg, save_artifact=False)
            self.assertEqual(bundle["sources"], ["sessions"])
            self.assertIn("problems", bundle["profile"])

    def test_taste_memory_flows_into_prompts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state")
            store.save_repo("coolorg/fast-cache", note="love clean zero-dep Rust CLI")
            store.dismiss("hype/prompt-wrapper", reason="thin wrapper / hype")
            taste = store.taste_summary()

            p_ext = build_extract_prompt("corpus text", taste=taste)
            p_rank = build_rank_prompt({"summary": "test"}, [], taste=taste)
            self.assertIn("coolorg/fast-cache", p_ext)
            self.assertIn("thin wrapper / hype", p_ext)
            self.assertIn("coolorg/fast-cache", p_rank)
            self.assertIn("thin wrapper / hype", p_rank)


if __name__ == "__main__":
    unittest.main()
