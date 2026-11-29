"""Tests for configurable agent invocation (claude, omp, codex, custom command)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import tempfile
import unittest

from hubbahubba.config import load_config
from hubbahubba.engine import (
    EngineError,
    extract_json_object,
    resolve_engine,
    run_agent_json,
)

MOCK_AGENT = Path(__file__).resolve().parent / "mock_agent.py"


class TestEngine(unittest.TestCase):
    def setUp(self) -> None:
        MOCK_AGENT.chmod(MOCK_AGENT.stat().st_mode | stat.S_IXUSR)

    def test_rejects_unknown_engine_and_missing_binary(self) -> None:
        cfg = load_config(env={"HOME": "/tmp", "HUBBAHUBBA_ENGINE": "unknown-harness"})
        with self.assertRaises(EngineError):
            resolve_engine(cfg)

        cfg_missing = load_config(
            env={
                "HOME": "/tmp",
                "HUBBAHUBBA_ENGINE": "claude",
                "HUBBAHUBBA_AGENT_BIN": "/nonexistent/agent-bin",
            }
        )
        with self.assertRaises(EngineError):
            resolve_engine(cfg_missing)

    def test_claude_omp_codex_and_custom_command_invocations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "argv.jsonl"
            old_log = os.environ.get("MOCK_AGENT_ARGV_LOG")
            os.environ["MOCK_AGENT_ARGV_LOG"] = str(log_file)
            try:
                for engine, model, expected_flag in (
                    ("claude", "claude-sonnet-4-6", "--no-session-persistence"),
                    ("omp", "deepseek/flash", "--no-session"),
                    ("codex", "gpt-5.2", "exec"),
                ):
                    cfg = load_config(
                        env={
                            "HOME": tmp,
                            "HUBBAHUBBA_ENGINE": engine,
                            "HUBBAHUBBA_AGENT_BIN": str(MOCK_AGENT),
                            "HUBBAHUBBA_MODEL": model,
                        }
                    )
                    res = run_agent_json(
                        "--- AUTODREAM CORPUS ---\nsynthetic",
                        cfg,
                        required_keys=("interests", "problems", "search_queries"),
                        stage_name=f"test-{engine}",
                    )
                    self.assertIn("problems", res)
                    last_argv = json.loads(log_file.read_text(encoding="utf-8").splitlines()[-1])
                    self.assertIn(expected_flag, last_argv)
                    self.assertIn(model, last_argv)

                # Custom command template with {prompt_file} and {model}
                cfg_cmd = load_config(
                    env={
                        "HOME": tmp,
                        "HUBBAHUBBA_AGENT_CMD": f"{MOCK_AGENT} --custom-flag --model {{model}} @{{prompt_file}}",
                        "HUBBAHUBBA_MODEL": "local-qwen",
                    }
                )
                res_cmd = run_agent_json(
                    "--- AUTODREAM CORPUS ---\nsynthetic",
                    cfg_cmd,
                    required_keys=("interests", "problems", "search_queries"),
                    stage_name="test-custom-file",
                )
                self.assertIn("interests", res_cmd)
                last_argv = json.loads(log_file.read_text(encoding="utf-8").splitlines()[-1])
                self.assertIn("--custom-flag", last_argv)
                self.assertIn("local-qwen", last_argv)
                self.assertTrue(any(a.startswith("@") for a in last_argv))

                # Custom stdin command template (no {prompt_file})
                cfg_stdin = load_config(
                    env={
                        "HOME": tmp,
                        "HUBBAHUBBA_AGENT_CMD": f"{MOCK_AGENT} --stdin-mode",
                    }
                )
                res_stdin = run_agent_json(
                    "--- AUTODREAM CORPUS ---\nsynthetic",
                    cfg_stdin,
                    required_keys=("interests", "problems", "search_queries"),
                    stage_name="test-custom-stdin",
                )
                self.assertIn("problems", res_stdin)
            finally:
                if old_log is None:
                    os.environ.pop("MOCK_AGENT_ARGV_LOG", None)
                else:
                    os.environ["MOCK_AGENT_ARGV_LOG"] = old_log

    def test_extract_json_strips_think_and_fences(self) -> None:
        raw = '<think>private chain</think>\nHere you go:\n```json\n{"a": 1, "b": [2]}\n```\n'
        parsed = extract_json_object(raw)
        self.assertEqual(parsed, {"a": 1, "b": [2]})

    def test_retries_once_on_bad_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            counter = Path(tmp) / "count.txt"
            old_mode = os.environ.get("MOCK_AGENT_MODE")
            old_counter = os.environ.get("MOCK_AGENT_COUNTER")
            os.environ["MOCK_AGENT_MODE"] = "bad_once"
            os.environ["MOCK_AGENT_COUNTER"] = str(counter)
            try:
                cfg = load_config(
                    env={
                        "HOME": tmp,
                        "HUBBAHUBBA_ENGINE": "claude",
                        "HUBBAHUBBA_AGENT_BIN": str(MOCK_AGENT),
                    }
                )
                result = run_agent_json(
                    "--- AUTODREAM CORPUS ---\nhello",
                    cfg,
                    required_keys=("interests", "problems", "search_queries"),
                    stage_name="extract",
                )
                self.assertIn("problems", result)
                self.assertEqual(counter.read_text(encoding="utf-8").strip(), "2")
            finally:
                if old_mode is None:
                    os.environ.pop("MOCK_AGENT_MODE", None)
                else:
                    os.environ["MOCK_AGENT_MODE"] = old_mode
                if old_counter is None:
                    os.environ.pop("MOCK_AGENT_COUNTER", None)
                else:
                    os.environ["MOCK_AGENT_COUNTER"] = old_counter


if __name__ == "__main__":
    unittest.main()
