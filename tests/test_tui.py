"""Offline tests for the animated card TUI renderer and interaction state machine."""

from __future__ import annotations

from pathlib import Path
import json
import tempfile
import threading
import time
import unittest

from hubbahubba.state import StateStore
from hubbahubba.tty import strip_ansi
from hubbahubba.tui import RefreshJob, TUIState, handle_key, render_frame, slice_ansi_line

DIGEST_A = {
    "date": "2026-11-28",
    "engine": "claude (sonnet)",
    "corpus": {"start_date": "2026-11-15", "end_date": "2026-11-28", "days_found": 14, "sessions_scanned": 68},
    "profile": {
        "summary": "Building local inference servers and React grid tools.",
        "problems": [
            {"id": "prob-1", "title": "Prefix-cache hit rate drops after swaps", "detail": "Warm KV cache evicts.", "urgency": "high", "status": "blocked"},
            {"id": "prob-2", "title": "Drag handles drift at 125% zoom", "detail": "Transform scaling mismatch.", "urgency": "medium", "status": "dropped"},
        ],
        "interests": [
            {"id": "int-1", "topic": "Paged KV cache", "detail": "Speculative decoding on Apple Silicon.", "weight": "high"},
        ],
    },
    "candidates_evaluated": 38,
    "recommendations": [
        {
            "full_name": "inference-lab/prefix-lru",
            "url": "https://github.com/inference-lab/prefix-lru",
            "description": "Multi-slot radix prefix cache for MLX servers.",
            "language": "Python",
            "stars": 1840,
            "stars_period_label": "492 stars this week",
            "topics": ["mlx", "kv-cache"],
            "fit_score": 9,
            "bucket": "problem_solver",
            "matched_ids": ["prob-1", "int-1"],
            "why_it_helps": "Pins warm KV prefixes across model swaps in `src/radix_pool.py`.",
            "how_to_try": "Run `pytest benchmarks/swap_ttft.py`.",
            "caveat": "Early v0.3 release.",
        },
        {
            "full_name": "gridcraft/zoom-pointer",
            "url": "https://github.com/gridcraft/zoom-pointer",
            "description": "Transform-aware pointer capture math for DOM layouts.",
            "language": "TypeScript",
            "stars": 920,
            "stars_period_label": "215 stars this week",
            "topics": ["react", "drag-and-drop"],
            "fit_score": 8,
            "bucket": "interest_match",
            "matched_ids": ["prob-2"],
            "why_it_helps": "Normalizes pointer deltas under browser zoom.",
            "how_to_try": "Inspect `packages/core/src/matrix.ts`.",
            "caveat": "",
        },
        {
            "full_name": "sandbox-tools/seatbelt-lint",
            "url": "https://github.com/sandbox-tools/seatbelt-lint",
            "description": "Static analyzer for macOS sandbox-exec profiles.",
            "language": "Rust",
            "stars": 510,
            "stars_period_label": "140 stars this week",
            "topics": ["macos", "sandbox"],
            "fit_score": 7,
            "bucket": "wildcard",
            "matched_ids": [],
            "why_it_helps": "Catches overly broad write rules before running headless agents.",
            "how_to_try": "Run `seatbelt-lint profile.sb`.",
            "caveat": "",
        },
    ],
    "queries_sent": [{"query": "mlx kv cache prefix", "language": "python"}],
    "queries_rejected": [],
}

DIGEST_B = {
    "date": "2026-11-27",
    "engine": "claude (sonnet)",
    "corpus": {"start_date": "2026-11-14", "end_date": "2026-11-27", "days_found": 14, "sessions_scanned": 51},
    "profile": {"summary": "Earlier digest.", "problems": [], "interests": []},
    "candidates_evaluated": 20,
    "recommendations": [DIGEST_A["recommendations"][1]],
    "queries_sent": [],
    "queries_rejected": [],
}


class TestTUI(unittest.TestCase):
    def test_slice_ansi_line_preserves_visible_slice(self) -> None:
        styled = "\x1b[38;2;56;189;248mhello world\x1b[0m"
        sliced = slice_ansi_line(styled, 6, 5)
        self.assertEqual(strip_ansi(sliced), "world")

    def test_renders_carousel_peek_split_profile_help_and_slide_frames(self) -> None:
        state = TUIState(digests=[("2026-11-28", DIGEST_A)], anim_enabled=True, anim_start=10.0)

        # Wide terminal with peeking neighbor cards, mid-slide & settled
        for ts in (10.05, 10.12, 10.50):
            frame = render_frame(state, 128, 32, now=ts)
            lines = frame.split("\r\n")
            self.assertEqual(len(lines), 32)
            plain = strip_ansi(frame)
            self.assertIn("HUBBAHUBBA", plain)
            self.assertIn("prefix-lru", plain)

        # Compact terminal
        compact = render_frame(state, 72, 22, now=10.50)
        self.assertEqual(len(compact.split("\r\n")), 22)

        # Very tall terminal (portrait monitor): renders full multi-line Digest Focus, unclipped card, and Deck Overview
        tall_digest = json.loads(json.dumps(DIGEST_A))
        tall_digest["overview"] = (
            "The strongest matches are two agent-skill frameworks that force verification and "
            "review evidence before an agent claims completion, plus the canonical skill format "
            "and a typed harness runner for local inference."
        )
        tall_state = TUIState(digests=[("2026-11-28", tall_digest)], anim_enabled=True, anim_start=10.0)
        tall = render_frame(tall_state, 124, 78, now=10.50)
        self.assertEqual(len(tall.split("\r\n")), 78)
        tall_plain = strip_ansi(tall)
        self.assertIn("DIGEST FOCUS", tall_plain)
        self.assertIn("local inference.", tall_plain)
        self.assertIn("DECK OVERVIEW", tall_plain)
        self.assertIn("FOCUS SIGNALS", tall_plain)
        self.assertIn("Early v0.3 release.", tall_plain)
        self.assertNotIn("j/k scroll", tall_plain)

        # Split view
        state.view_mode = "split"
        split = render_frame(state, 110, 30, now=10.50)
        self.assertIn("REPOSITORIES", strip_ansi(split))
        self.assertIn("zoom-pointer", strip_ansi(split))

        # Profile view
        state.view_mode = "profile"
        prof = render_frame(state, 100, 30, now=10.50)
        self.assertIn("PROBLEMS OBSERVED", strip_ansi(prof))
        self.assertIn("OUTBOUND GITHUB QUERIES", strip_ansi(prof))

        # Help overlay
        state.show_help = True
        helped = render_frame(state, 100, 30, now=10.50)
        self.assertIn("KEYBOARD SHORTCUTS", strip_ansi(helped))

    def test_keybindings_navigation_save_dismiss_undo_filter_and_dates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state")
            state = TUIState(digests=[("2026-11-28", DIGEST_A), ("2026-11-27", DIGEST_B)])
            opened: list[str] = []
            copied: list[str] = []

            # Navigate cards right / jump / left
            self.assertTrue(handle_key("right", state, store, now=1.0))
            self.assertEqual(state.selected_idx, 1)
            self.assertTrue(handle_key("3", state, store, now=2.0))
            self.assertEqual(state.selected_idx, 2)
            self.assertTrue(handle_key("left", state, store, now=3.0))
            self.assertEqual(state.selected_idx, 1)

            # Open & copy
            self.assertTrue(handle_key("o", state, store, now=4.0, opener=lambda u: opened.append(u) or True))
            self.assertEqual(opened, ["https://github.com/gridcraft/zoom-pointer"])
            self.assertTrue(handle_key("c", state, store, now=5.0, copier=lambda u: copied.append(u) or True))
            self.assertEqual(copied, ["https://github.com/gridcraft/zoom-pointer"])

            # Save persists
            self.assertTrue(handle_key("s", state, store, now=6.0))
            self.assertIn("gridcraft/zoom-pointer", state.saved_repos)
            self.assertEqual(len(store.load_saved()), 1)

            # Dismiss persists, undo restores both state & store
            self.assertTrue(handle_key("x", state, store, now=7.0))
            self.assertIn("gridcraft/zoom-pointer", store.load_dismissed())
            self.assertTrue(handle_key("u", state, store, now=8.0))
            self.assertNotIn("gridcraft/zoom-pointer", store.load_dismissed())

            # Filter cycling
            self.assertTrue(handle_key("f", state, store, now=9.0))
            self.assertEqual(state.active_filter, "problem_solver")
            self.assertEqual(len(state.visible_recs()), 1)

            # Reset filter to all & switch date
            state.filter_idx = 0
            self.assertTrue(handle_key("[", state, store, now=10.0))
            self.assertEqual(state.current_date, "2026-11-27")

            # Toggle views & quit
            self.assertTrue(handle_key("v", state, store, now=11.0))
            self.assertEqual(state.view_mode, "split")
            self.assertTrue(handle_key("p", state, store, now=12.0))
            self.assertEqual(state.view_mode, "profile")
            self.assertFalse(handle_key("q", state, store, now=13.0))

    def test_star_inspector_eval_and_dismiss_reason_actions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state")
            digest = json.loads(json.dumps(DIGEST_A))
            digest["recommendations"][0]["hn_points"] = 240
            digest["recommendations"][0]["hn_url"] = "https://news.ycombinator.com/item?id=12345"
            digest["releases"] = [
                {
                    "full_name": "inference-lab/prefix-lru",
                    "tag": "v0.4.0",
                    "published_at": "2026-11-27",
                    "url": "https://github.com/inference-lab/prefix-lru/releases/tag/v0.4.0",
                    "summary": "Added warm-slot radix cache eviction.",
                }
            ]
            state = TUIState(digests=[("2026-11-28", digest)])
            copied: list[str] = []
            opened: list[str] = []

            # Star directly on GitHub (*)
            self.assertTrue(
                handle_key(
                    "*",
                    state,
                    store,
                    now=1.0,
                    starrer=lambda repo: (True, f"Starred {repo} on GitHub"),
                )
            )
            self.assertIn("inference-lab/prefix-lru", state.starred_repos)
            self.assertIn("inference-lab/prefix-lru", store.load_starred())

            # Live Repo Inspector (r)
            fake_details = {
                "full_name": "inference-lab/prefix-lru",
                "language": "Python",
                "stars": 1840,
                "forks": 92,
                "open_issues": 14,
                "license_name": "MIT",
                "pushed_at": "2026-11-28",
                "latest_release": {"tag": "v0.4.0", "published_at": "2026-11-27"},
                "tree": [{"name": "src", "type": "dir"}, {"name": "pyproject.toml", "type": "file"}],
                "readme": "# Prefix LRU\n\nFast warm KV prefix cache for Apple Silicon.",
            }
            self.assertTrue(
                handle_key("r", state, store, now=2.0, inspector=lambda _: fake_details)
            )
            self.assertEqual(state.view_mode, "inspect")
            insp_frame = strip_ansi(render_frame(state, 110, 32, now=2.0))
            self.assertIn("REPO INSPECTOR", insp_frame)
            self.assertIn("TOP-LEVEL FILES", insp_frame)
            self.assertIn("v0.4.0", insp_frame)
            self.assertIn("Fast warm KV prefix cache", insp_frame)
            # Close inspector
            self.assertTrue(handle_key("r", state, store, now=3.0))
            self.assertEqual(state.view_mode, "carousel")

            # Agent eval prompt (e) opens full eval brief on screen AND copies to clipboard
            self.assertTrue(handle_key("e", state, store, now=4.0, copier=lambda t: copied.append(t) or True))
            self.assertEqual(state.view_mode, "eval")
            self.assertIn("git clone --depth 1", copied[0])
            self.assertIn("Prefix-cache hit rate drops after swaps", copied[0])
            eval_frame = strip_ansi(render_frame(state, 110, 34, now=4.0))
            self.assertIn("EVAL BRIEF", eval_frame)
            self.assertIn("COPIED TO CLIPBOARD", eval_frame)
            self.assertIn("git clone --depth 1", eval_frame)
            self.assertIn("Prefix-cache hit rate drops after swaps", eval_frame)
            # Pressing e again closes back to carousel
            self.assertTrue(handle_key("e", state, store, now=4.5))
            self.assertEqual(state.view_mode, "carousel")
            self.assertTrue(handle_key("n", state, store, now=5.0, opener=lambda u: opened.append(u) or True))
            self.assertEqual(opened, ["https://news.ycombinator.com/item?id=12345"])

            # Dismiss with structured reason (d -> 1)
            self.assertTrue(handle_key("d", state, store, now=6.0))
            self.assertEqual(state.dismiss_prompt_repo, "inference-lab/prefix-lru")
            self.assertTrue(handle_key("1", state, store, now=7.0))
            self.assertIsNone(state.dismiss_prompt_repo)
            taste = store.taste_summary()
            self.assertEqual(taste["disliked"][0]["reason"], "thin wrapper / hype")

            # Release Radar appears in Profile view
            state.view_mode = "profile"
            prof_frame = strip_ansi(render_frame(state, 110, 36, now=8.0))
            self.assertIn("RELEASE RADAR", prof_frame)
            self.assertIn("v0.4.0", prof_frame)

            # Stale banner, in-TUI update modal, and live in-TUI refresh progress overlay
            state.view_mode = "carousel"
            state.stale_reason = "digest is 2 days old (2026-11-27)"
            state.refresh_prompt = True
            modal_frame = strip_ansi(render_frame(state, 110, 32, now=9.0))
            self.assertIn("UPDATE AVAILABLE", modal_frame)
            self.assertIn("Refresh now", modal_frame)
            self.assertIn("Browse cached", modal_frame)

            # Esc dismisses modal back to cached deck with top banner
            self.assertTrue(handle_key("esc", state, store, now=9.2))
            self.assertFalse(state.refresh_prompt)
            stale_frame = strip_ansi(render_frame(state, 110, 32, now=9.3))
            self.assertIn("press R to refresh", stale_frame)

            # Pressing R launches live in-TUI refresh progress modal
            fake_job = RefreshJob(
                started_at=9.0,
                stages=[
                    {"index": 1, "total": 3, "label": "Collecting corpus", "status": "done", "started_at": 9.0, "elapsed": 1.2},
                    {"index": 2, "total": 3, "label": "Fetching GitHub & HN", "status": "running", "started_at": 10.2, "elapsed": 0.0},
                ],
                notes=["Fetching 6 sanitized queries..."],
            )
            self.assertTrue(handle_key("R", state, store, now=9.5, refresher=lambda: fake_job))
            self.assertIs(state.refresh_job, fake_job)
            prog_frame = strip_ansi(render_frame(state, 110, 32, now=11.0))
            self.assertIn("REFRESHING DIGEST", prog_frame)
            self.assertIn("Collecting corpus", prog_frame)
            self.assertIn("Fetching GitHub & HN", prog_frame)

            # First-run empty state renders cleanly without crashing
            empty_state = TUIState(digests=[], refresh_prompt=True)
            empty_frame = strip_ansi(render_frame(empty_state, 100, 30, now=1.0))
            self.assertIn("FIRST RUN", empty_frame)

    def test_async_inspector_and_star_actions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state")
            state = TUIState(digests=[("2026-11-28", DIGEST_A)])
            inspect_gate = threading.Event()
            star_gate = threading.Event()

            def slow_inspector(_repo: str) -> dict[str, object]:
                inspect_gate.wait(timeout=2.0)
                return {
                    "full_name": "inference-lab/prefix-lru",
                    "language": "Python",
                    "stars": 1840,
                    "forks": 92,
                    "open_issues": 14,
                    "license_name": "MIT",
                    "pushed_at": "2026-11-28",
                    "latest_release": {"tag": "v0.4.0", "published_at": "2026-11-27"},
                    "tree": [{"name": "src", "type": "dir"}],
                    "readme": "# Prefix LRU\n\nAsync loaded README body.",
                }

            def slow_starrer(repo: str) -> tuple[bool, str]:
                star_gate.wait(timeout=2.0)
                return True, f"Starred {repo} on GitHub"

            # Trigger async inspect: switches immediately to inspect view with spinner
            self.assertTrue(
                handle_key("r", state, store, now=1.0, inspector=slow_inspector, async_actions=True)
            )
            self.assertEqual(state.view_mode, "inspect")
            self.assertIn("inference-lab/prefix-lru", state.inspect_loading)
            loading_frame = strip_ansi(render_frame(state, 110, 32, now=1.2))
            self.assertIn("REPO INSPECTOR", loading_frame)
            self.assertIn("Fetching README, file tree & latest release from GitHub", loading_frame)

            # Release background inspector thread and wait for completion
            inspect_gate.set()
            deadline = time.monotonic() + 2.0
            while "inference-lab/prefix-lru" in state.inspect_loading and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertNotIn("inference-lab/prefix-lru", state.inspect_loading)
            loaded_frame = strip_ansi(render_frame(state, 110, 32, now=1.5))
            self.assertIn("Async loaded README body.", loaded_frame)
            self.assertIn("v0.4.0", loaded_frame)

            # Trigger async star: non-blocking toast, completes on background thread
            self.assertTrue(handle_key("r", state, store, now=2.0))
            self.assertTrue(
                handle_key("*", state, store, now=2.1, starrer=slow_starrer, async_actions=True)
            )
            self.assertIn("inference-lab/prefix-lru", state.star_loading)
            self.assertIn("Starring", state.toast_text)
            star_gate.set()
            deadline = time.monotonic() + 2.0
            while "inference-lab/prefix-lru" in state.star_loading and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertNotIn("inference-lab/prefix-lru", state.star_loading)
            self.assertIn("inference-lab/prefix-lru", state.starred_repos)
            self.assertIn("inference-lab/prefix-lru", store.load_starred())

    def test_sgr_mouse_clicks_tabs_pills_split_roster_and_modal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state")
            state = TUIState(digests=[("2026-11-28", DIGEST_A)])

            def find_box(action: str) -> tuple[int, int]:
                for row, x1, x2, act in state.hitboxes:
                    if act == action:
                        return (x1 + x2) // 2, row
                raise AssertionError(f"Hitbox {action!r} not found in {state.hitboxes}")

            # Carousel top bar hitboxes: tabs, filter pill, card pills
            render_frame(state, 110, 32, now=1.0)
            col, row = find_box("tab:split")
            self.assertTrue(handle_key(f"click:{col}:{row}", state, store, now=1.1))
            self.assertEqual(state.view_mode, "split")

            # Split view registers list row hitboxes -> click second repo
            render_frame(state, 110, 32, now=1.2)
            col, row = find_box("jump:1")
            # Use the split list row (row > 2) specifically
            split_row = [hb for hb in state.hitboxes if hb[3] == "jump:1" and hb[0] > 2]
            self.assertTrue(split_row)
            s_row, sx1, sx2, _ = split_row[0]
            self.assertTrue(handle_key(f"click:{(sx1 + sx2) // 2}:{s_row}", state, store, now=1.3))
            self.assertEqual(state.selected_idx, 1)

            # Click filter pill cycles active filter
            col, row = find_box("f")
            self.assertTrue(handle_key(f"click:{col}:{row}", state, store, now=1.4))
            self.assertEqual(state.active_filter, "problem_solver")
            # Cycle back to all via carousel view
            state.filter_idx = 0
            state.view_mode = "carousel"
            state.selected_idx = 0

            # Tall screen registers DECK OVERVIEW roster rows and DIGEST FOCUS banner
            render_frame(state, 110, 52, now=2.0)
            roster_hits = [hb for hb in state.hitboxes if hb[3] == "jump:1" and hb[0] > 5]
            self.assertTrue(roster_hits)
            r_row, rx1, rx2, _ = roster_hits[0]
            self.assertTrue(handle_key(f"click:{(rx1 + rx2) // 2}:{r_row}", state, store, now=2.1))
            self.assertEqual(state.selected_idx, 1)

            # Clicking DIGEST FOCUS opens Profile view
            focus_hits = [hb for hb in state.hitboxes if hb[3] == "tab:profile" and hb[0] > 2]
            self.assertTrue(focus_hits)
            f_row, fx1, fx2, _ = focus_hits[0]
            self.assertTrue(handle_key(f"click:{(fx1 + fx2) // 2}:{f_row}", state, store, now=2.2))
            self.assertEqual(state.view_mode, "profile")

            # Modal buttons replace underlying hitboxes; clicking Browse cached dismisses modal
            state.view_mode = "carousel"
            state.stale_reason = "digest is 2 days old"
            state.refresh_prompt = True
            render_frame(state, 110, 32, now=3.0)
            self.assertEqual([hb[3] for hb in state.hitboxes], ["enter", "esc"])
            col, row = find_box("esc")
            self.assertTrue(handle_key(f"click:{col}:{row}", state, store, now=3.1))
            self.assertFalse(state.refresh_prompt)

            # Error refresh modal exposes clickable Retry / Back buttons
            state.refresh_job = RefreshJob(started_at=3.0, error="network error", done=True)
            render_frame(state, 110, 32, now=3.5)
            self.assertEqual([hb[3] for hb in state.hitboxes], ["R", "esc"])
            col, row = find_box("esc")
            self.assertTrue(handle_key(f"click:{col}:{row}", state, store, now=3.6))
            self.assertIsNone(state.refresh_job)


if __name__ == "__main__":
    unittest.main()
