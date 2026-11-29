"""Prompts for the two agent stages (extract and rank), with taste memory."""

from __future__ import annotations

import json


def _format_taste_block(taste: dict[str, list[dict[str, str]]] | None) -> str:
    if not taste:
        return ""
    liked = taste.get("liked") or []
    disliked = taste.get("disliked") or []
    if not liked and not disliked:
        return ""
    lines = ["\n--- USER TASTE FEEDBACK (from prior runs) ---"]
    if liked:
        lines.append("Previously saved / liked repos:")
        for item in liked:
            note = f" — {item['note']}" if item.get("note") else ""
            lines.append(f"- {item['full_name']}{note}")
    if disliked:
        lines.append("Previously dismissed repos (avoid similar low-signal patterns):")
        for item in disliked:
            reason = f" — reason: {item['reason']}" if item.get("reason") else ""
            lines.append(f"- {item['full_name']}{reason}")
    return "\n".join(lines) + "\n"


def build_extract_prompt(
    corpus_text: str,
    max_queries: int = 8,
    *,
    taste: dict[str, list[dict[str, str]]] | None = None,
) -> str:
    taste_block = _format_taste_block(taste)
    return f"""You are a technical analyst summarizing a developer's recent coding activity.
Analyze the activity corpus below and identify:
1. Their core technical interests (what they are actively building, exploring, or deferring as ideas).
2. Their concrete, recurring technical problems, blockers, and friction points (especially open/dropped threads, WIP branches, and repeated findings).
3. Up to {max_queries} DE-IDENTIFIED, generic GitHub search queries that could surface trending open-source repositories capable of helping with those problems or interests.

CRITICAL PRIVACY RULES FOR `search_queries` AND `languages`:
- `search_queries` will be sent to the public GitHub Search API and Show HN search.
- NEVER include private repository names, local folder names, usernames, company/client names, internal hostnames, file paths, secrets, or proprietary identifiers in `search_queries`.
- Every query MUST be 2 to 5 generic technical keywords (e.g. "mlx kv cache inference", "react grid virtualization", "cli agent sandbox macos", "sqlite jsonl log viewer").
- Prefer specific technical problem keywords over broad buzzwords like "ai" or "devtools".

Return ONLY a single valid JSON object (no markdown fences, no commentary) matching this exact schema:
{{
  "summary": "2-3 sentence overview of the user's current focus and main friction areas",
  "languages": ["lowercase language names like python, typescript, rust, shell, swift"],
  "interests": [
    {{
      "id": "int-1",
      "topic": "short label (3-6 words)",
      "detail": "1 sentence describing the specific technical interest",
      "weight": "high|medium|low"
    }}
  ],
  "problems": [
    {{
      "id": "prob-1",
      "title": "short problem title (3-8 words)",
      "detail": "1-2 sentences describing the concrete technical pain point or blocker",
      "urgency": "high|medium|low",
      "status": "recurring|blocked|dropped|emerging"
    }}
  ],
  "search_queries": [
    {{
      "query": "2-5 generic technical words",
      "language": "optional single language or null",
      "reason_id": "matching prob-N or int-N id"
    }}
  ]
}}

Limits:
- 3 to 7 interests
- 3 to 7 problems
- Up to {max_queries} search_queries
- Up to 5 languages
{taste_block}
--- ACTIVITY CORPUS ---
{corpus_text}
"""


def build_rank_prompt(
    profile: dict[str, object],
    candidates: list[dict[str, object]],
    top_n: int = 8,
    *,
    taste: dict[str, list[dict[str, str]]] | None = None,
) -> str:
    compact_candidates = []
    for item in candidates:
        compact_candidates.append(
            {
                "full_name": item.get("full_name"),
                "description": item.get("description") or "",
                "language": item.get("language") or "",
                "stars": item.get("stars", 0),
                "stars_period": item.get("stars_period"),
                "hn_points": item.get("hn_points"),
                "hn_comments": item.get("hn_comments"),
                "topics": item.get("topics") or [],
                "created_at": item.get("created_at") or "",
                "pushed_at": item.get("pushed_at") or "",
                "sources": item.get("sources") or [],
                "readme_excerpt": item.get("readme_excerpt") or "",
            }
        )

    profile_json = json.dumps(profile, indent=2, ensure_ascii=False)
    candidates_json = json.dumps(compact_candidates, indent=2, ensure_ascii=False)
    taste_block = _format_taste_block(taste)

    return f"""You are a technical curator matching trending open-source repositories to a developer's real work.
Given the extracted interests & problems and a list of trending/rising public GitHub repositories (from GitHub Trending, GitHub Search, and Show HN), select the up to {top_n} repositories that would genuinely help this developer the most.

SELECTION RULES:
- You MUST ONLY pick `full_name` values that appear verbatim in the CANDIDATES list below. Never invent or modify a repository name.
- Prioritize repositories that directly solve or shed light on one of the concrete `problems` (`bucket: "problem_solver"`), followed by strong `interests` matches (`bucket: "interest_match"`), and at most 1-2 genuinely clever trending discoveries (`bucket: "wildcard"`).
- Respect USER TASTE FEEDBACK if present: favor repos aligned with previously saved tools/notes and reject repos matching dismissed patterns or reasons.
- Reject generic tutorials, awesome-lists, thin prompt wrappers, unrelated hype repos, or baseline tools the developer clearly already uses.
- Be honest and specific in `why_it_helps`: name the exact problem or interest and explain concretely what the repo provides (using its description/README excerpt).
- If fewer than {top_n} candidates are genuinely relevant, return fewer rather than padding with weak matches.

Return ONLY a single valid JSON object (no markdown fences, no commentary) matching this exact schema:
{{
  "overview": "1-2 sentence synthesis of the strongest matches in this batch",
  "recommendations": [
    {{
      "full_name": "exact owner/repo from CANDIDATES",
      "fit_score": 9,
      "bucket": "problem_solver|interest_match|wildcard",
      "matched_ids": ["prob-1", "int-2"],
      "why_it_helps": "2-3 concrete sentences tying this repo to the specific problem or interest",
      "how_to_try": "1 concrete next step or thing to inspect in the repo",
      "caveat": "1 short honest caveat (maturity, license, overlap, scope) or empty string"
    }}
  ]
}}
{taste_block}
--- USER PROFILE ---
{profile_json}

--- CANDIDATES ---
{candidates_json}
"""
