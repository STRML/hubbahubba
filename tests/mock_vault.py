#!/usr/bin/env python3
"""Deterministic mock omp-vault executable for offline tests."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys


def main(argv: list[str]) -> int:
    # Verify required safety flags are always passed by vault.py.
    required_flags = {"-p", "--no-session", "--no-tools", "--no-extensions", "--no-skills"}
    missing = required_flags - set(argv)
    if missing:
        print(f"mock_vault: missing required flags: {sorted(missing)}", file=sys.stderr)
        return 2

    prompt_file: Path | None = None
    for arg in argv:
        if arg.startswith("@"):
            prompt_file = Path(arg[1:])
        elif "AUTODREAM CORPUS" in arg or "USER PROFILE" in arg:
            print("mock_vault: private prompt must never be passed directly in argv", file=sys.stderr)
            return 3

    if prompt_file is None or not prompt_file.is_file():
        print("mock_vault: missing @prompt_file argument", file=sys.stderr)
        return 4

    mode = os.environ.get("MOCK_VAULT_MODE", "good")
    counter_path = os.environ.get("MOCK_VAULT_COUNTER")
    call_num = 1
    if counter_path:
        cp = Path(counter_path)
        prev = int(cp.read_text(encoding="utf-8").strip()) if cp.is_file() else 0
        call_num = prev + 1
        cp.write_text(str(call_num), encoding="utf-8")

    if mode == "fail":
        print("omp-vault: local model server is unreachable", file=sys.stderr)
        return 1

    if mode == "bad_once" and call_num == 1:
        print("Sorry, let me think about that without JSON.")
        return 0

    if mode == "always_bad":
        print("not json at all")
        return 0

    prompt_text = prompt_file.read_text(encoding="utf-8")

    if "--- AUTODREAM CORPUS ---" in prompt_text:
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
                # Deliberately include a leaked private path to verify the privacy firewall strips it!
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
