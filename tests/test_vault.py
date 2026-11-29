"""Tests for omp-vault enforcement, JSON extraction, and retry handling."""

from __future__ import annotations

import os
from pathlib import Path
import stat
import tempfile
import unittest

from hubbahubba.config import load_config
from hubbahubba.vault import VaultError, extract_json_object, resolve_vault_bin, run_vault_json

MOCK_VAULT = Path(__file__).resolve().parent / "mock_vault.py"


class TestVault(unittest.TestCase):
    def test_refuses_non_omp_vault_binary_without_test_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_claude = Path(tmp) / "claude"
            fake_claude.write_text("#!/bin/sh\necho '{}'\n", encoding="utf-8")
            fake_claude.chmod(0o755)

            cfg = load_config(
                env={
                    "HOME": tmp,
                    "HUBBAHUBBA_VAULT_BIN": str(fake_claude),
                    "HUBBAHUBBA_ALLOW_CUSTOM_VAULT": "0",
                }
            )
            with self.assertRaises(VaultError) as ctx:
                resolve_vault_bin(cfg)
            self.assertIn("only 'omp-vault' is allowed", str(ctx.exception))

    def test_accepts_named_omp_vault_binary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_vault = Path(tmp) / "omp-vault"
            fake_vault.write_text("#!/bin/sh\necho '{}'\n", encoding="utf-8")
            fake_vault.chmod(0o755)
            cfg = load_config(env={"HOME": tmp, "HUBBAHUBBA_VAULT_BIN": str(fake_vault)})
            self.assertEqual(resolve_vault_bin(cfg), fake_vault)

    def test_extract_json_strips_think_and_fences(self) -> None:
        raw = '<think>private chain</think>\nHere you go:\n```json\n{"a": 1, "b": [2]}\n```\n'
        parsed = extract_json_object(raw)
        self.assertEqual(parsed, {"a": 1, "b": [2]})

    def test_run_vault_retries_once_on_bad_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            counter = Path(tmp) / "count.txt"
            old_mode = os.environ.get("MOCK_VAULT_MODE")
            old_counter = os.environ.get("MOCK_VAULT_COUNTER")
            os.environ["MOCK_VAULT_MODE"] = "bad_once"
            os.environ["MOCK_VAULT_COUNTER"] = str(counter)
            try:
                MOCK_VAULT.chmod(MOCK_VAULT.stat().st_mode | stat.S_IXUSR)
                cfg = load_config(
                    env={
                        "HOME": tmp,
                        "HUBBAHUBBA_VAULT_BIN": str(MOCK_VAULT),
                        "HUBBAHUBBA_ALLOW_CUSTOM_VAULT": "1",
                    }
                )
                result = run_vault_json(
                    "--- AUTODREAM CORPUS ---\nhello",
                    cfg,
                    required_keys=("interests", "problems", "search_queries"),
                    stage_name="extract",
                )
                self.assertIn("problems", result)
                self.assertEqual(counter.read_text(encoding="utf-8").strip(), "2")
            finally:
                if old_mode is None:
                    os.environ.pop("MOCK_VAULT_MODE", None)
                else:
                    os.environ["MOCK_VAULT_MODE"] = old_mode
                if old_counter is None:
                    os.environ.pop("MOCK_VAULT_COUNTER", None)
                else:
                    os.environ["MOCK_VAULT_COUNTER"] = old_counter


if __name__ == "__main__":
    unittest.main()
