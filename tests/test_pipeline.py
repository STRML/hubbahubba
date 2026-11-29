"""End-to-end offline pipeline and CLI integration tests."""

from __future__ import annotations

from datetime import date
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

from hubbahubba.config import load_config
from hubbahubba.pipeline import run_pipeline
from tests.test_autodream import build_synthetic_autodream
from tests.test_github import FakeGitHubClient

REPO_ROOT = Path(__file__).resolve().parent.parent
MOCK_VAULT = Path(__file__).resolve().parent / "mock_vault.py"
BIN_PATH = REPO_ROOT / "bin" / "hubbahubba"


class TestPipelineEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        MOCK_VAULT.chmod(MOCK_VAULT.stat().st_mode | stat.S_IXUSR)

    def test_full_pipeline_strips_hallucinations_and_caches(self) -> None:
        today = date(2026, 11, 28)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ad_dir, dr_dir = build_synthetic_autodream(root, today)
            data_dir = root / "hubbahubba"

            cfg = load_config(
                env={
                    "HOME": tmp,
                    "AUTODREAM_DIR": str(ad_dir),
                    "DREAMS_DIR": str(dr_dir),
                    "HUBBAHUBBA_DIR": str(data_dir),
                    "HUBBAHUBBA_VAULT_BIN": str(MOCK_VAULT),
                    "HUBBAHUBBA_ALLOW_CUSTOM_VAULT": "1",
                }
            )
            fake_gh = FakeGitHubClient(cfg)

            old_mode = os.environ.get("MOCK_VAULT_MODE")
            os.environ["MOCK_VAULT_MODE"] = "with_hallucination"
            try:
                digest = run_pipeline(cfg, as_of=today, client=fake_gh)
            finally:
                if old_mode is None:
                    os.environ.pop("MOCK_VAULT_MODE", None)
                else:
                    os.environ["MOCK_VAULT_MODE"] = old_mode

            rec_names = [r["full_name"] for r in digest["recommendations"]]
            self.assertEqual(rec_names, ["coolorg/mlx-prefix-router", "ui-labs/zoom-safe-dnd"])
            self.assertNotIn("fake-owner/hallucinated-repo", rec_names)
            self.assertTrue(any("Dropped 1 recommendation" in w for w in digest["warnings"]))

            # Privacy firewall must have blocked the leaked path query from mock_vault.
            sent_queries = [q["query"] for q in digest["queries_sent"]]
            self.assertEqual(sent_queries, ["mlx kv cache prefix", "react virtual grid drag"])
            self.assertEqual(len(digest["queries_rejected"]), 1)

            md_path = data_dir / "digests" / "2026-11-28.md"
            self.assertTrue(md_path.is_file())
            md_text = md_path.read_text(encoding="utf-8")
            self.assertIn("coolorg/mlx-prefix-router", md_text)
            self.assertIn("blocked by the privacy firewall", md_text)

            # Second run hits idempotency cache.
            cached = run_pipeline(cfg, as_of=today, client=fake_gh)
            self.assertTrue(cached.get("cached"))

    def test_cli_dry_run_status_feedback_and_report_script(self) -> None:
        today = date(2026, 11, 28)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ad_dir, dr_dir = build_synthetic_autodream(root, today)
            data_dir = root / "hubbahubba"

            env = os.environ.copy()
            env.update(
                {
                    "HOME": tmp,
                    "AUTODREAM_DIR": str(ad_dir),
                    "DREAMS_DIR": str(dr_dir),
                    "HUBBAHUBBA_DIR": str(data_dir),
                    "HUBBAHUBBA_VAULT_BIN": str(MOCK_VAULT),
                    "HUBBAHUBBA_ALLOW_CUSTOM_VAULT": "1",
                    "MOCK_VAULT_MODE": "think_and_fence",
                }
            )

            BIN_PATH.chmod(BIN_PATH.stat().st_mode | stat.S_IXUSR)

            dry = subprocess.run(
                [str(BIN_PATH), "run", "--dry-run", "--date", "2026-11-28", "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(dry.returncode, 0, msg=dry.stderr)
            dry_json = json.loads(dry.stdout)
            self.assertTrue(dry_json["dry_run"])
            self.assertEqual(len(dry_json["queries_sent"]), 2)
            self.assertEqual(len(dry_json["queries_rejected"]), 1)

            st = subprocess.run(
                [str(BIN_PATH), "status", "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(st.returncode, 0, msg=st.stderr)
            self.assertTrue(json.loads(st.stdout)["vault_ok"])

            save = subprocess.run(
                [str(BIN_PATH), "save", "coolorg/mlx-prefix-router", "--note", "try Monday"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(save.returncode, 0, msg=save.stderr)

            saved = subprocess.run(
                [str(BIN_PATH), "saved", "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(saved.returncode, 0, msg=saved.stderr)
            self.assertEqual(json.loads(saved.stdout)[0]["full_name"], "coolorg/mlx-prefix-router")

            # Seed a digest and check report-script output.
            (data_dir / "digests").mkdir(parents=True, exist_ok=True)
            (data_dir / "digests" / "2026-11-28.json").write_text(
                json.dumps(
                    {
                        "date": "2026-11-28",
                        "recommendations": [
                            {
                                "full_name": "coolorg/mlx-prefix-router",
                                "url": "https://github.com/coolorg/mlx-prefix-router",
                                "bucket": "problem_solver",
                                "stars": 1450,
                                "why_it_helps": "Solves MLX prefix-cache drops.",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            rs = subprocess.run(
                [str(BIN_PATH), "report-script", "--max-age-days", "30"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(rs.returncode, 0, msg=rs.stderr)
            self.assertIn("coolorg/mlx-prefix-router", rs.stdout)


if __name__ == "__main__":
    unittest.main()
