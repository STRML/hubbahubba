"""Tests for atomic state persistence (seen cooldowns, dismissals, bookmarks)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
import tempfile
import unittest

from hubbahubba.state import StateStore


class TestStateStore(unittest.TestCase):
    def test_seen_cooldown_dismiss_and_save(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state")
            store.record_seen(
                [{"full_name": "OrgA/RepoOne", "fit_score": 9, "bucket": "problem_solver"}],
                "2026-11-01",
            )
            store.record_seen(
                [{"full_name": "OrgB/RepoTwo", "fit_score": 8, "bucket": "interest_match"}],
                "2026-11-25",
            )

            recent = store.recently_seen(as_of=date(2026, 11, 28), cooldown_days=14)
            self.assertNotIn("orga/repoone", recent)
            self.assertIn("orgb/repotwo", recent)

            store.dismiss("OrgC/NoThanks", reason="already tried", as_of=date(2026, 11, 28))
            self.assertIn("orgc/nothanks", store.load_dismissed())

            store.save_repo("OrgB/RepoTwo", note="check prefix cache", as_of=date(2026, 11, 28))
            saved = store.load_saved()
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["note"], "check prefix cache")

            store.record_starred("OrgB/RepoTwo", as_of=date(2026, 11, 28))
            self.assertIn("orgb/repotwo", store.load_starred())

            counts = store.counts()
            self.assertEqual(counts, {"seen_unique": 2, "dismissed": 1, "saved": 1, "starred": 1})

    def test_invalid_repo_format_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state")
            with self.assertRaises(ValueError):
                store.dismiss("not-a-repo")


if __name__ == "__main__":
    unittest.main()
