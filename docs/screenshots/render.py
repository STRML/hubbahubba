#!/usr/bin/env python3
"""Render terminal screenshots for README.md from purely mocked data.

Usage:
    python3 docs/screenshots/render.py

Generates:
    docs/screenshots/digest.png
    docs/screenshots/dry-run.png

Every session, problem, interest, query, and repository below is fictional.
"""

from __future__ import annotations

import html
from pathlib import Path
import re
import subprocess
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT))

from hubbahubba.tty import OSC8_RE, render_digest_rich, render_dry_run_rich  # noqa: E402
from hubbahubba.tui import TUIState, render_frame  # noqa: E402

CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
SGR_RE = re.compile(r"\x1b\[([0-9;]*)m")

FG_COLORS = {
    "30": "#0d1117",
    "31": "#ff7b72",
    "32": "#3fb950",
    "33": "#d29922",
    "34": "#58a6ff",
    "35": "#bc8cff",
    "36": "#39c5cf",
    "37": "#e6edf3",
}
BG_COLORS = {
    "40": "#0d1117",
    "41": "#ff7b72",
    "42": "#3fb950",
    "43": "#d29922",
    "44": "#58a6ff",
    "45": "#bc8cff",
    "46": "#39c5cf",
    "47": "#c9d1d9",
}

MOCK_DIGEST = {
    "schema_version": 2,
    "date": "2026-11-28",
    "engine": "claude (sonnet)",
    "corpus": {
        "start_date": "2026-11-15",
        "end_date": "2026-11-28",
        "days_found": 14,
        "sessions_scanned": 68,
    },
    "profile": {
        "summary": (
            "Building a local Apple Silicon inference server and maintaining a React grid "
            "layout library while tightening macOS sandbox rules for headless coding agents."
        ),
        "problems": [
            {
                "id": "prob-1",
                "title": "Prefix-cache hit rate drops after model swaps",
                "detail": "Warm KV cache entries are evicted on switch and cold loads spike time-to-first-token.",
                "urgency": "high",
                "status": "blocked",
            },
            {
                "id": "prob-2",
                "title": "Drag and resize handles drift at 125% browser zoom",
                "detail": "Pointer coordinates diverge under CSS transforms and fractional devicePixelRatio.",
                "urgency": "medium",
                "status": "dropped",
            },
        ],
        "interests": [
            {
                "id": "int-1",
                "topic": "Paged KV cache & speculative decoding",
                "detail": "Benchmarking draft models and prefix reuse on unified-memory Apple Silicon hosts.",
                "weight": "high",
            },
            {
                "id": "int-2",
                "topic": "Virtualizing 1,000+ item responsive grids",
                "detail": "Keeping drag placeholders stable without mounting off-screen rows.",
                "weight": "medium",
            },
        ],
    },
    "overview": "Two rising repos directly target your KV-cache eviction and browser-zoom pointer drift bugs.",
    "candidates_evaluated": 38,
    "recommendations": [
        {
            "full_name": "inference-lab/prefix-lru",
            "url": "https://github.com/inference-lab/prefix-lru",
            "description": "Multi-slot radix prefix cache with zero-copy swap eviction for local MLX servers.",
            "language": "Python",
            "stars": 1840,
            "stars_period_label": "492 stars this week",
            "hn_points": 312,
            "hn_comments": 84,
            "hn_url": "https://news.ycombinator.com/item?id=48100001",
            "fit_score": 9,
            "bucket": "problem_solver",
            "matched_ids": ["prob-1", "int-1"],
            "why_it_helps": (
                "Keeps warm KV prefixes pinned across model swaps using a unified-memory LRU budget "
                "instead of flushing the whole table on reload."
            ),
            "how_to_try": "Read `src/prefix_lru/radix_pool.py` and run `pytest benchmarks/swap_ttft.py`.",
            "caveat": "Early v0.3 release; targets MLX 0.24+.",
        },
        {
            "full_name": "gridcraft/zoom-pointer",
            "url": "https://github.com/gridcraft/zoom-pointer",
            "description": "Transform-aware pointer capture math for draggable and resizable DOM layouts.",
            "language": "TypeScript",
            "stars": 920,
            "stars_period_label": "215 stars this week",
            "topics": ["react", "layout", "pointer-events"],
            "fit_score": 8,
            "bucket": "interest_match",
            "matched_ids": ["prob-2", "int-2"],
            "why_it_helps": (
                "Normalizes clientX/clientY deltas through `getBoundingClientRect` scaling matrices so "
                "drag handles stay locked at 110%-150% browser zoom."
            ),
            "how_to_try": "Inspect `packages/core/src/matrix.ts` for its zero-allocation delta helper.",
            "caveat": "Pointer Events only (no legacy mouse fallback).",
        },
        {
            "full_name": "sandbox-tools/seatbelt-lint",
            "url": "https://github.com/sandbox-tools/seatbelt-lint",
            "description": "Static analyzer and diff viewer for macOS sandbox-exec profiles.",
            "language": "Rust",
            "stars": 640,
            "stars_period_label": "178 stars this week",
            "topics": ["macos", "sandbox", "security"],
            "fit_score": 7,
            "bucket": "wildcard",
            "matched_ids": [],
            "why_it_helps": "Flags overly permissive write rules and symlink escapes in agent sandbox profiles before runtime.",
            "how_to_try": "Run `seatbelt-lint --strict profile.sb` on your headless runner profile.",
            "caveat": "macOS Seatbelt syntax only (no bwrap support yet).",
        },
    ],
    "releases": [
        {
            "full_name": "inference-lab/prefix-lru",
            "tag": "v0.4.0",
            "published_at": "2026-11-27",
            "url": "https://github.com/inference-lab/prefix-lru/releases/tag/v0.4.0",
            "summary": "Zero-copy radix prefix pool with warm slot pinning across MLX reloads.",
        },
        {
            "full_name": "gridcraft/zoom-pointer",
            "tag": "v1.2.0",
            "published_at": "2026-11-25",
            "url": "https://github.com/gridcraft/zoom-pointer/releases/tag/v1.2.0",
            "summary": "Adds subpixel CSS zoom compensation and pointer-capture lock tests.",
        },
    ],
    "queries_sent": [
        {"query": "mlx radix kv cache prefix", "language": "python"},
        {"query": "react grid drag pointer zoom", "language": "typescript"},
        {"query": "macos seatbelt sandbox agent cli", "language": "shell"},
    ],
    "queries_rejected": [],
    "warnings": [],
}

MOCK_DRY_RUN = {
    "date": "2026-11-28",
    "engine": "claude (sonnet)",
    "corpus": MOCK_DIGEST["corpus"],
    "profile": MOCK_DIGEST["profile"],
    "queries_sent": MOCK_DIGEST["queries_sent"],
    "queries_rejected": [
        {"raw": "/Users/dev/work/acme-billing-v2", "reason": "contains file path"},
        {"raw": "workstation.tail00000.ts.net metrics", "reason": "contains internal hostname"},
    ],
}


def ansi_to_html(text: str) -> str:
    clean = OSC8_RE.sub("", text)
    out: list[str] = []
    pos = 0
    bold = False
    dim = False
    italic = False
    fg: str | None = None
    bg: str | None = None

    def emit(chunk: str) -> None:
        if not chunk:
            return
        escaped = html.escape(chunk)
        styles: list[str] = []
        if fg:
            styles.append(f"color:{fg}")
        if bg:
            styles.append(f"background:{bg}")
        if bold:
            styles.append("font-weight:700")
        if dim:
            styles.append("opacity:0.58")
        if italic:
            styles.append("font-style:italic")
        if styles:
            out.append(f'<span style="{";".join(styles)}">{escaped}</span>')
        else:
            out.append(escaped)

    for match in SGR_RE.finditer(clean):
        emit(clean[pos : match.start()])
        pos = match.end()
        codes = [c for c in match.group(1).split(";") if c] or ["0"]
        idx = 0
        while idx < len(codes):
            code = codes[idx]
            if code == "0":
                bold = dim = italic = False
                fg = bg = None
            elif code == "1":
                bold = True
            elif code == "2":
                dim = True
            elif code == "3":
                italic = True
            elif code in ("38", "48") and idx + 4 < len(codes) and codes[idx + 1] == "2":
                rgb_css = f"rgb({codes[idx + 2]},{codes[idx + 3]},{codes[idx + 4]})"
                if code == "38":
                    fg = rgb_css
                else:
                    bg = rgb_css
                idx += 4
            elif code in FG_COLORS:
                fg = FG_COLORS[code]
            elif code in BG_COLORS:
                bg = BG_COLORS[code]
            idx += 1
    emit(clean[pos:])
    return "".join(out)


def build_html(command: str | None, ansi_output: str, title: str = "hubbahubba — zsh") -> str:
    body = ansi_to_html(ansi_output.replace("\r\n", "\n").strip("\n"))
    prompt_line = (
        f'<span class="prompt">❯</span> <span class="cmd">{html.escape(command)}</span>\n\n'
        if command
        else ""
    )
    return f"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
  * {{ box-sizing: border-box; }}
  html, body {{
    margin: 0;
    padding: 0;
    background: #0b0e14;
    font-family: "SF Mono", "JetBrains Mono", Menlo, Monaco, Consolas, monospace;
    -webkit-font-smoothing: antialiased;
  }}
  .canvas {{
    display: inline-block;
    padding: 24px;
    background: #0b0e14;
  }}
  .window {{
    background: #0d1117;
    border: 1px solid #263040;
    border-radius: 12px;
    box-shadow: 0 22px 60px rgba(0, 0, 0, 0.55);
    overflow: hidden;
  }}
  .titlebar {{
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 11px 16px;
    background: #161b22;
    border-bottom: 1px solid #21262d;
  }}
  .dot {{
    width: 11px;
    height: 11px;
    border-radius: 50%;
  }}
  .dot.r {{ background: #ff5f56; }}
  .dot.y {{ background: #ffbd2e; }}
  .dot.g {{ background: #27c93f; }}
  .title {{
    margin-left: 10px;
    color: #8b949e;
    font-size: 12px;
    letter-spacing: 0.02em;
  }}
  pre {{
    margin: 0;
    padding: 18px 22px 22px 22px;
    color: #e6edf3;
    font-family: inherit;
    font-size: 13.5px;
    line-height: 1.32;
    white-space: pre;
  }}
  .prompt {{
    color: #39c5cf;
    font-weight: 700;
  }}
  .cmd {{
    color: #e6edf3;
    font-weight: 600;
  }}
</style>
</head>
<body>
  <div class="canvas" id="shot">
    <div class="window">
      <div class="titlebar">
        <span class="dot r"></span>
        <span class="dot y"></span>
        <span class="dot g"></span>
        <span class="title">{html.escape(title)}</span>
      </div>
      <pre>{prompt_line}{body}</pre>
    </div>
  </div>
</body>
</html>
"""


def capture(html_text: str, out_png: Path, *, width: int = 1040, height: int = 1400) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        html_path = Path(tmp) / "shot.html"
        raw_png = Path(tmp) / "raw.png"
        html_path.write_text(html_text, encoding="utf-8")

        subprocess.run(
            [
                str(CHROME),
                "--headless=new",
                "--no-first-run",
                "--no-default-browser-check",
                f"--user-data-dir={Path(tmp) / 'chrome-profile'}",
                "--disable-gpu",
                "--hide-scrollbars",
                "--force-device-scale-factor=2",
                f"--window-size={width},{height}",
                f"--screenshot={raw_png}",
                html_path.as_uri(),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        # Auto-crop symmetrically around the terminal window with 24px (48px @2x) margin.
        crop_script = f"""
from PIL import Image, ImageChops
img = Image.open({str(raw_png)!r}).convert('RGB')
bg = Image.new('RGB', img.size, (11, 14, 20))
diff = ImageChops.difference(img, bg)
bbox = diff.getbbox()
if bbox:
    pad = 48
    box = (
        max(0, bbox[0] - pad),
        max(0, bbox[1] - pad),
        min(img.width, bbox[2] + pad),
        min(img.height, bbox[3] + pad),
    )
    img = img.crop(box)
img.save({str(out_png)!r}, optimize=True)
print('saved', img.size)
"""
        venv_py = Path.home() / ".cache/claude/venv/bin/python"
        py_bin = str(venv_py) if venv_py.is_file() else sys.executable
        proc = subprocess.run([py_bin, "-c", crop_script], capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            out_png.write_bytes(raw_png.read_bytes())


def main() -> int:
    out_dir = Path(__file__).resolve().parent
    out_dir.mkdir(parents=True, exist_ok=True)

    digest_for_static = dict(MOCK_DIGEST)
    digest_for_static["recommendations"] = MOCK_DIGEST["recommendations"][:2]
    digest_ansi = render_digest_rich(digest_for_static, width=92, color=True)
    dry_ansi = render_dry_run_rich(MOCK_DRY_RUN, width=92, color=True)

    tui_state = TUIState(
        digests=[("2026-11-28", MOCK_DIGEST)],
        saved_repos={"gridcraft/zoom-pointer"},
        anim_enabled=True,
        shimmer_phase=0.32,
        anim_start=0.0,
    )
    tui_ansi = render_frame(tui_state, 122, 31, now=10.0)

    capture(build_html("hubbahubba run", digest_ansi), out_dir / "digest.png", width=980, height=1600)
    capture(build_html("hubbahubba run --dry-run", dry_ansi), out_dir / "dry-run.png", width=980, height=1100)
    capture(build_html(None, tui_ansi, title="hubbahubba browse"), out_dir / "tui.png", width=1240, height=900)
    print(f"Wrote {out_dir / 'digest.png'}, {out_dir / 'dry-run.png'}, and {out_dir / 'tui.png'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
