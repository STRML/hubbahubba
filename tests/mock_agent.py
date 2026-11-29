#!/usr/bin/env python3
"""Deterministic mock agent CLI for offline tests.

Supports both stdin prompts (claude, codex, custom stdin commands) and
@prompt_file / positional file prompts (omp, custom file templates).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys


def _read_prompt(argv: list[str]) -> str:
    for arg in argv:
        if "AUTODREAM CORPUS" in arg or "USER PROFILE" in arg:
            print("mock_agent: private prompt must never be passed directly in argv", file=sys.stderr)
            raise SystemExit(3)
        if arg.startswith("@"):
            p = Path(arg[1:])
            if p.is_file():
                return p.read_text(encoding="utf-8")
        if Path(arg).is_file() and arg.endswith(".md"):
            return Path(arg).read_text(encoding="utf-8")
    if not sys.stdin.isatty():
        return sys.stdin.read()
    return ""


def main(argv: list[str]) -> int:
    log_path = os.environ.get("MOCK_AGENT_ARGV_LOG")
    if log_path:
        with Path(log_path).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv) + "\n")

    mode = os.environ.get("MOCK_AGENT_MODE", "good")
    counter_path = os.environ.get("MOCK_AGENT_COUNTER")
    call_num = 1
    if counter_path:
        cp = Path(counter_path)
        prev = int(cp.read_text(encoding="utf-8").strip()) if cp.is_file() else 0
        call_num = prev + 1
        cp.write_text(str(call_num), encoding="utf-8")

    if mode == "fail":
        print("mock_agent: backend unavailable", file=sys.stderr)
        return 1

    if mode == "bad_once" and call_num == 1:
        print("Sorry, let me think about that without JSON.")
        return 0

    if mode == "always_bad":
        print("not json at all")
        return 0

    prompt_text = _read_prompt(argv)

    if "--- ACTIVITY CORPUS ---" in prompt_text or "--- AUTODREAM CORPUS ---" in prompt_text:
        payload = {
            "summary": "Building MLX local inference tooling and React layout libraries while automating agent workflows.",
            "languages": ["python", "typescript", "shell"],
            "interests": [
                {
                    "id": "int-1",
                    "topic": "MLX KV cache optimization",
                    "detail": "Benchmarking paged KV caches and speculative decoding on Apple Silicon.",
                    "weight": "high",
                },
                {
                    "id": "int-2",
                    "topic": "High-scale React grid virtualization",
                    "detail": "Rendering 1,000+ draggable grid items smoothly across breakpoints.",
                    "weight": "medium",
                },
            ],
            "problems": [
                {
                    "id": "prob-1",
                    "title": "Prefix-cache hits drop after model swaps",
                    "detail": "KV prefix cache invalidates on model switch and cold loads hurt first-token latency.",
                    "urgency": "high",
                    "status": "blocked",
                },
                {
                    "id": "prob-2",
                    "title": "Pointer capture and browser zoom drift",
                    "detail": "Resize/drag handles drift at non-100% browser zoom and touch devices.",
                    "urgency": "medium",
                    "status": "dropped",
                },
            ],
            "search_queries": [
                {"query": "mlx kv cache prefix", "language": "python", "reason_id": "prob-1"},
                {"query": "react virtual grid drag", "language": "typescript", "reason_id": "prob-2"},
                # Deliberately include a leaked private path to verify the privacy firewall strips it.
                {"query": "/Users/dev/secret-client-app", "language": "python", "reason_id": "prob-1"},
            ],
        }
        if mode == "think_and_fence":
            print("<think>internal reasoning about corpus</think>\n```json\n" + json.dumps(payload) + "\n```")
        else:
            print(json.dumps(payload))
        return 0

    if "--- CANDIDATES ---" in prompt_text:
        recs = [
            {
                "full_name": "coolorg/mlx-prefix-router",
                "fit_score": 9,
                "bucket": "problem_solver",
                "matched_ids": ["prob-1", "int-1"],
                "why_it_helps": "Directly addresses prefix-cache eviction across MLX model swaps with a warm-slot LRU.",
                "how_to_try": "Inspect src/prefix_pool.py for its multi-model slot eviction strategy.",
                "caveat": "Early v0.2 project; check MLX version pin.",
            },
            {
                "full_name": "ui-labs/zoom-safe-dnd",
                "fit_score": 8,
                "bucket": "problem_solver",
                "matched_ids": ["prob-2", "int-2"],
                "why_it_helps": "Normalizes pointer capture coordinates under CSS transforms and non-100% browser zoom.",
                "how_to_try": "Read packages/core/src/coords.ts to compare against your handle math.",
                "caveat": "",
            },
        ]
        if mode == "with_hallucination":
            recs.append(
                {
                    "full_name": "fake-owner/hallucinated-repo",
                    "fit_score": 10,
                    "bucket": "wildcard",
                    "matched_ids": ["int-1"],
                    "why_it_helps": "Invented by the model.",
                    "how_to_try": "N/A",
                    "caveat": "",
                }
            )
        print(
            json.dumps(
                {
                    "overview": "Two strong matches directly target your MLX prefix-cache and React zoom drift problems.",
                    "recommendations": recs,
                }
            )
        )
        return 0

    print(json.dumps({"ok": True}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
