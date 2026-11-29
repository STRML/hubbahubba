"""Tests for rich terminal formatting, alignment, OSC 8 links, and plain fallback."""

from __future__ import annotations

import unittest

from hubbahubba.tty import (
    Style,
    render_digest_rich,
    render_dry_run_rich,
    render_saved_rich,
    render_status_rich,
    strip_ansi,
    visible_len,
)

SAMPLE_DIGEST = {
    "date": "2026-11-28",
    "engine": "claude (sonnet)",
    "corpus": {
        "start_date": "2026-11-15",
        "end_date": "2026-11-28",
        "days_found": 14,
        "sessions_scanned": 42,
    },
    "profile": {
        "summary": "Optimizing local MLX inference servers and fixing React grid pointer drift.",
        "problems": [
            {
                "id": "prob-1",
                "title": "Prefix-cache hits drop after model swaps",
                "detail": "Warm KV cache entries are evicted on switch and cold loads spike TTFT.",
                "urgency": "high",
                "status": "blocked",
            }
        ],
        "interests": [
            {
                "id": "int-1",
                "topic": "MLX KV cache optimization",
                "detail": "Paged KV caches and speculative decoding on Apple Silicon.",
                "weight": "high",
            }
        ],
    },
    "overview": "Two strong matches directly target your MLX and React pain points.",
    "candidates_evaluated": 24,
    "recommendations": [
        {
            "full_name": "coolorg/mlx-prefix-router",
            "url": "https://github.com/coolorg/mlx-prefix-router",
            "description": "Warm prefix-cache router for local Apple Silicon MLX servers.",
            "language": "Python",
            "stars": 1450,
            "stars_period_label": "412 stars this week",
            "fit_score": 9,
            "bucket": "problem_solver",
            "matched_ids": ["prob-1", "int-1"],
            "why_it_helps": "Directly addresses prefix-cache eviction with a warm-slot LRU in `src/prefix_pool.py`.",
            "how_to_try": "Inspect `src/prefix_pool.py` and run `pytest tests/test_lru.py`.",
            "caveat": "Early v0.2 project; check MLX version pin.",
        }
    ],
    "queries_sent": [
        {"query": "mlx kv cache prefix", "language": "python"},
    ],
    "queries_rejected": [],
    "warnings": [],
}


class TestTTYRenderer(unittest.TestCase):
    def test_visible_len_ignores_ansi_and_osc8(self) -> None:
        s = Style(enabled=True)
        styled = s.link(s.bold_cyan("coolorg/mlx-prefix-router"), "https://github.com/coolorg/mlx-prefix-router")
        self.assertEqual(visible_len(styled), len("coolorg/mlx-prefix-router"))
        self.assertIn("\x1b]8;;https://github.com/coolorg/mlx-prefix-router\x1b\\", styled)

    def test_digest_rich_has_aligned_boxes_and_colors(self) -> None:
        rendered = render_digest_rich(SAMPLE_DIGEST, width=88, color=True)
        self.assertIn("\x1b[", rendered)
        self.assertIn("\x1b]8;;https://github.com/coolorg/mlx-prefix-router\x1b\\", rendered)
        self.assertIn("PROBLEM SOLVER", strip_ansi(rendered))
        self.assertIn("(1 pick)", strip_ansi(rendered))
        self.assertIn("█████████░ 9/10", strip_ansi(rendered))

        # Every box border line must match the exact target width (88 cols).
        for line in rendered.splitlines():
            plain = strip_ansi(line)
            if plain.startswith(("╭", "├", "╰")):
                self.assertEqual(len(plain), 88, msg=f"Misaligned border: {plain!r}")
            elif plain.startswith("│") and plain.endswith("│"):
                self.assertEqual(len(plain), 88, msg=f"Misaligned card row: {plain!r}")

    def test_narrow_terminal_keeps_card_borders_aligned(self) -> None:
        narrow = render_digest_rich(SAMPLE_DIGEST, width=64, color=True)
        for line in narrow.splitlines():
            plain = strip_ansi(line)
            if plain.startswith(("╭", "├", "╰")) or (plain.startswith("│") and plain.endswith("│")):
                self.assertEqual(len(plain), 64, msg=f"Misaligned narrow row: {plain!r}")

    def test_no_color_mode_emits_zero_escapes(self) -> None:
        rendered = render_digest_rich(SAMPLE_DIGEST, width=80, color=False)
        self.assertNotIn("\x1b", rendered)

    def test_dry_run_status_and_saved_renderers(self) -> None:
        dry = render_dry_run_rich(
            {
                "date": "2026-11-28",
                "engine": "claude (sonnet)",
                "corpus": SAMPLE_DIGEST["corpus"],
                "profile": SAMPLE_DIGEST["profile"],
                "queries_sent": SAMPLE_DIGEST["queries_sent"],
                "queries_rejected": [{"raw": "/Users/dev/secret", "reason": "contains file path"}],
            },
            width=84,
            color=True,
        )
        self.assertIn("DRY RUN", strip_ansi(dry))
        self.assertIn("contains file path", strip_ansi(dry))

        status = render_status_rich(
            {
                "version": "0.1.0",
                "autodream_dir": "/tmp/ad",
                "autodream_dir_exists": True,
                "dreams_dir": "/tmp/dr",
                "dreams_dir_exists": True,
                "data_dir": "/tmp/hh",
                "engine": "claude",
                "engine_label": "claude (sonnet)",
                "engine_executable": "/usr/local/bin/claude",
                "engine_ok": True,
                "engine_error": "",
                "latest_digest": None,
                "state": {"seen_unique": 3, "saved": 1, "dismissed": 2},
            },
            width=84,
            color=True,
        )
        self.assertIn("✓ ok", strip_ansi(status))

        saved = render_saved_rich(
            [{"full_name": "coolorg/mlx-prefix-router", "date": "2026-11-28", "note": "Check `prefix_pool.py`"}],
            width=84,
            color=True,
        )
        self.assertIn("coolorg/mlx-prefix-router", strip_ansi(saved))


if __name__ == "__main__":
    unittest.main()
