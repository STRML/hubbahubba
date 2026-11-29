"""Tests for the read-only cc-autodream corpus collector."""

from __future__ import annotations

from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from hubbahubba.autodream import collect_corpus, render_corpus_for_vault


def build_synthetic_autodream(root: Path, today: date) -> tuple[Path, Path]:
    """Create a synthetic cc-autodream layout modeled on cc-autodream/docs/screenshots/fixture.py."""
    autodream_dir = root / "autodream"
    dreams_dir = root / "dreams"
    dreams_dir.mkdir(parents=True, exist_ok=True)

    day0 = today.isoformat()
    day1 = (today - timedelta(days=1)).isoformat()
    old_day = (today - timedelta(days=40)).isoformat()

    for day_str, entries in (
        (
            day0,
            [
                (
                    "real1",
                    "/Users/dev/git/oss/mlx-serve",
                    "Find why prefix-cache hits drop after a model swap",
                    "partially_achieved",
                    False,
                    False,
                    False,
                    [{"category": "tool_loop", "severity": "high", "what": "Repeated benchmark flags without clearing cache"}],
                    [{"idea": "Add multi-model warm cache eviction metrics", "quote": "let's defer warm metrics"}],
                ),
                (
                    "real2",
                    "/Users/dev/git/oss/react-grid-layout",
                    "Reproduce resize handle drifting at 125% browser zoom",
                    "not_achieved",
                    False,
                    False,
                    False,
                    [],
                    [],
                ),
                (
                    "gated1",
                    "/Users/dev/git/oss/mlx-serve",
                    "Trivial ping",
                    "unclear_from_transcript",
                    True,
                    False,
                    False,
                    [],
                    [],
                ),
                (
                    "sandbox1",
                    "/private/var/folders/ab/cd/T/trig-eval123/repo",
                    "Skill trigger eval noise",
                    "fully_achieved",
                    False,
                    True,
                    False,
                    [{"category": "missed_skill", "severity": "high", "what": "Should never appear in real corpus"}],
                    [],
                ),
                (
                    "nested1",
                    "/Users/dev/git/oss/mlx-serve",
                    "Subagent worker goal",
                    "fully_achieved",
                    False,
                    False,
                    True,
                    [],
                    [],
                ),
            ],
        ),
        (
            day1,
            [
                (
                    "real3",
                    "/Users/dev/work/acme-billing-v2",
                    "Fix retry idempotency on webhook ingestion",
                    "mostly_achieved",
                    False,
                    False,
                    False,
                    [{"category": "tool_loop", "severity": "high", "what": "Repeated benchmark flags without clearing cache"}],
                    [],
                ),
            ],
        ),
        (
            old_day,
            [
                (
                    "ancient1",
                    "/Users/dev/git/oss/old-project",
                    "Out of window session",
                    "fully_achieved",
                    False,
                    False,
                    False,
                    [],
                    [],
                ),
            ],
        ),
    ):
        fdir = autodream_dir / "findings" / day_str
        fdir.mkdir(parents=True, exist_ok=True)
        rollup_lines = [
            "hash\tstatus\tproject\tsource\tnested\tis_advisor\tparent\toutcome\t"
            "user_message_count\tturn_count\ttool_call_count\tduration_minutes\tmodels_used\t"
            "findings\tskills_invoked_count\tskills_invoked_counts\tskills_authored\t"
            "instructions_given_count\tsandbox_shape_denies\tsandbox"
        ]
        cwd_lines = []
        for tag, cwd, goal, outcome, gated, sandbox, nested, findings, deferred in entries:
            h = hashlib.sha1(f"{day_str}:{tag}".encode()).hexdigest()[:12]
            cwd_lines.append(f"{h}\t{cwd}")
            status = "gated" if gated else "triaged"
            rollup_lines.append(
                f"{h}\t{status}\t{cwd.replace('/', '-')}\tclaude\t"
                f"{'true' if nested else 'false'}\tfalse\t\t{outcome}\t5\t20\t15\t10\tclaude\t\t"
                f"1\tdiagnose=1\t\t0\t0\t{'yes' if sandbox else 'no'}"
            )
            if gated:
                payload = {"skipped": "below_noise_gate", "findings": []}
            else:
                payload = {
                    "session_path": f"/Users/dev/.claude/projects/{tag}.jsonl",
                    "project": cwd.replace("/", "-"),
                    "underlying_goal": goal,
                    "notable_initiatives": [goal],
                    "outcome": outcome,
                    "deferred_ideas": deferred,
                    "instructions_given": ["Always run tests before committing"],
                    "findings": findings,
                }
            (fdir / f"{h}.json").write_text(json.dumps(payload), encoding="utf-8")
            (fdir / f"{h}.stats.json").write_text(
                json.dumps({"nested": nested, "isSidechain": nested}), encoding="utf-8"
            )

        # Add a malformed JSON file to prove graceful handling.
        (fdir / "deadbeef0000.json").write_text("{broken json", encoding="utf-8")
        (fdir / "rollup.tsv").write_text("\n".join(rollup_lines) + "\n", encoding="utf-8")
        (fdir / "session-cwds.tsv").write_text("\n".join(cwd_lines) + "\n", encoding="utf-8")

    threads = [
        {
            "id": "t-00000001",
            "kind": "work",
            "repo": "~/git/oss/mlx-serve",
            "title": "Prefix-cache hit rate after a model swap",
            "status": "open",
            "last_seen": (today - timedelta(days=10)).isoformat(),
            "sessions": [{"date": day0, "outcome": "partially_achieved"}],
        },
        {
            "id": "t-00000002",
            "kind": "idea",
            "repo": "~/git/oss/react-grid-layout",
            "title": "Virtualize rows for grids over 1,000 items",
            "status": "open",
            "last_seen": day1,
            "sessions": [{"date": day1, "outcome": "not_achieved"}],
        },
        {
            "id": "t-00000003",
            "kind": "work",
            "repo": "~/git/oss/mlx-serve",
            "title": "Already finished task",
            "status": "done",
            "last_seen": day0,
            "sessions": [{"date": day0, "outcome": "fully_achieved"}],
        },
    ]
    (autodream_dir / "threads.jsonl").write_text(
        "\n".join(json.dumps(t) for t in threads) + "\n", encoding="utf-8"
    )

    (dreams_dir / f"{day0}.md").write_text(
        f"# Autodream — {day0}\n\n"
        "## Top patterns (ranked)\n\n"
        "### 1. Retries that never changed the input\n"
        "- **Severity**: high\n\n"
        "## Open questions for the user\n\n"
        "AUTODREAM_QUESTIONS_BEGIN\n"
        "1. **Pin benchmark flags?** Keep prefix-cache runs comparable.\n"
        "AUTODREAM_QUESTIONS_END\n\n"
        "<!-- autodream:open-questions=1 -->\n",
        encoding="utf-8",
    )

    return autodream_dir, dreams_dir


class TestAutodreamCollector(unittest.TestCase):
    def test_collect_filters_sandboxes_gated_and_old_days(self) -> None:
        today = date(2026, 11, 28)
        with tempfile.TemporaryDirectory() as tmp:
            ad_dir, dr_dir = build_synthetic_autodream(Path(tmp), today)
            corpus = collect_corpus(ad_dir, dr_dir, lookback_days=14, as_of=today)

        self.assertEqual(corpus.days_found, ["2026-11-28", "2026-11-27"])
        self.assertEqual(corpus.sessions_excluded_sandbox, 1)
        self.assertEqual(corpus.sessions_excluded_gated, 1)
        # One malformed JSON file was written into each of the two in-window day dirs.
        self.assertEqual(corpus.sessions_unreadable, 2)
        self.assertIn("mlx-serve", corpus.projects)
        self.assertIn("react-grid-layout", corpus.projects)
        self.assertNotIn("old-project", corpus.projects)

        # Nested worker should not inflate top-level session count or goals.
        self.assertEqual(corpus.projects["mlx-serve"].session_count, 1)
        self.assertNotIn("Subagent worker goal", corpus.projects["mlx-serve"].goals)

        # Sandbox finding must be excluded, recurring real finding aggregated to count=2.
        whats = [f["what"] for f in corpus.recurring_findings]
        self.assertNotIn("Should never appear in real corpus", whats)
        self.assertEqual(corpus.recurring_findings[0]["count"], 2)

        # Open/dropped work threads and idea threads collected, done thread skipped.
        self.assertEqual(len(corpus.open_work_threads), 1)
        self.assertTrue(corpus.open_work_threads[0]["dropped"])
        self.assertEqual(len(corpus.open_idea_threads), 1)
        self.assertEqual(len(corpus.deferred_ideas), 1)
        self.assertEqual(len(corpus.dream_highlights), 1)

        # Local repo names and private identifiers captured for firewall & filtering.
        self.assertIn("acme-billing-v2", corpus.local_repo_names)
        self.assertIn("mlx-serve", corpus.local_repo_names)

        rendered = render_corpus_for_vault(corpus, max_bytes=48000)
        self.assertIn("DROPPED", rendered)
        self.assertIn("Prefix-cache hit rate after a model swap", rendered)
        self.assertNotIn("Should never appear in real corpus", rendered)

    def test_render_respects_byte_budget(self) -> None:
        today = date(2026, 11, 28)
        with tempfile.TemporaryDirectory() as tmp:
            ad_dir, dr_dir = build_synthetic_autodream(Path(tmp), today)
            corpus = collect_corpus(ad_dir, dr_dir, lookback_days=14, as_of=today)
            rendered = render_corpus_for_vault(corpus, max_bytes=400)
            self.assertLessEqual(len(rendered.encode("utf-8")), 420)
            self.assertIn("truncated to byte budget", rendered)


if __name__ == "__main__":
    unittest.main()
