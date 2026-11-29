#!/usr/bin/env python3
"""Record an animated GIF of `hubbahubba browse` on purely mocked data using VHS.

Usage:
    python3 docs/screenshots/record_gif.py

Requires: vhs, ffmpeg (and optionally gifsicle for extra compression).
Writes:   docs/screenshots/tui.gif
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT))

from docs.screenshots.render import MOCK_DIGEST  # noqa: E402


def build_tape(out_gif: Path, data_dir: Path, bin_path: Path) -> str:
    return f"""Output "{out_gif}"

Set Shell "bash"
Set FontFamily "Menlo"
Set FontSize 13
Set LineHeight 1.24
Set Width 1220
Set Height 680
Set Padding 18
Set Margin 12
Set MarginFill "#0b0e14"
Set BorderRadius 10
Set WindowBar Colorful
Set Framerate 24
Set LoopOffset 0
Set Theme {{ "name": "HubbaMidnight", "black": "#0d1117", "red": "#ff7b72", "green": "#3fb950", "yellow": "#d29922", "blue": "#58a6ff", "magenta": "#bc8cff", "cyan": "#39c5cf", "white": "#e6edf3", "brightBlack": "#6e7681", "brightRed": "#ffa198", "brightGreen": "#56d364", "brightYellow": "#e3b341", "brightBlue": "#79c0ff", "brightMagenta": "#d2a8ff", "brightCyan": "#56d4dd", "brightWhite": "#f0f6fc", "background": "#0d1117", "foreground": "#e6edf3", "selection": "#264f78", "cursor": "#39c5cf" }}

Hide
Type "HUBBAHUBBA_STALE_DAYS=0 HUBBAHUBBA_DIR={data_dir} {bin_path} browse --no-prompt"
Enter
Sleep 700ms
Show

# Card 1: Problem Solver (emerald -> cyan shimmer + Show HN badge)
Sleep 1600ms

# Open Agent Eval Brief (e) — shown on screen & copied to clipboard
Type "e"
Sleep 1800ms
Type "e"
Sleep 400ms

# Slide to Card 2: Interest Match (cyan -> indigo)
Right
Sleep 1300ms

# Save Card 2 (gold badge + toast)
Type "s"
Sleep 1100ms

# Slide to Card 3: Wildcard (violet -> pink)
Right
Sleep 1300ms

# Toggle Split List view and step up to saved Card 2
Type "v"
Sleep 900ms
Up
Sleep 1200ms

# Open Profile, Release Radar & Outbound Privacy Audit view
Type "p"
Sleep 1900ms

# Return cleanly to Deck Card 1 for seamless loop
Type "p"
Sleep 250ms
Type "1"
Sleep 1000ms

Hide
Type "q"
Sleep 200ms
"""


def main() -> int:
    if not shutil.which("vhs"):
        print("record_gif.py: `vhs` not found on PATH", file=sys.stderr)
        return 1

    out_dir = Path(__file__).resolve().parent
    out_gif = out_dir / "tui.gif"
    bin_path = REPO_ROOT / "bin" / "hubbahubba"

    with tempfile.TemporaryDirectory(prefix="hubbahubba-gif-") as tmp:
        tmp_path = Path(tmp)
        data_dir = tmp_path / "data"
        digests_dir = data_dir / "digests"
        digests_dir.mkdir(parents=True, exist_ok=True)
        (digests_dir / "2026-11-28.json").write_text(
            json.dumps(MOCK_DIGEST, indent=2), encoding="utf-8"
        )

        raw_gif = tmp_path / "raw.gif"
        tape_path = tmp_path / "demo.tape"
        tape_path.write_text(build_tape(raw_gif, data_dir, bin_path), encoding="utf-8")

        subprocess.run(["vhs", str(tape_path)], check=True)

        if shutil.which("gifsicle"):
            subprocess.run(
                [
                    "gifsicle",
                    "-O3",
                    "--lossy=30",
                    "--colors",
                    "192",
                    str(raw_gif),
                    "-o",
                    str(out_gif),
                ],
                check=True,
            )
        else:
            shutil.copy2(raw_gif, out_gif)

    size_kb = out_gif.stat().st_size / 1024.0
    print(f"Wrote {out_gif} ({size_kb:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
