"""Markdown digest and cc-autodream report-script renderers."""

from __future__ import annotations

BUCKET_LABELS = {
    "problem_solver": "Problem Solver",
    "interest_match": "Interest Match",
    "wildcard": "Wildcard",
}


def _format_stars(count: object) -> str:
    if isinstance(count, int) and count > 0:
        return f"{count:,}★"
    return "n/a"


def render_digest_markdown(digest: dict[str, object]) -> str:
    run_date = str(digest.get("date") or "unknown")
    corpus_meta = digest.get("corpus") if isinstance(digest.get("corpus"), dict) else {}
    profile = digest.get("profile") if isinstance(digest.get("profile"), dict) else {}
    recs = digest.get("recommendations") if isinstance(digest.get("recommendations"), list) else []
    queries = digest.get("queries_sent") if isinstance(digest.get("queries_sent"), list) else []
    rejected = digest.get("queries_rejected") if isinstance(digest.get("queries_rejected"), list) else []
    warnings = digest.get("warnings") if isinstance(digest.get("warnings"), list) else []
    overview = str(digest.get("overview") or "").strip()

    lines: list[str] = [f"# HubbaHubba — {run_date}", ""]

    start = corpus_meta.get("start_date", "?")
    end = corpus_meta.get("end_date", "?")
    sessions = corpus_meta.get("sessions_scanned", 0)
    days = corpus_meta.get("days_found", 0)
    candidates_n = digest.get("candidates_evaluated", 0)
    engine_label = str(digest.get("engine") or "agent")
    lines.append(
        f"> Window: `{start}` to `{end}` ({days} days, {sessions} sessions) · "
        f"Engine: `{engine_label}` · Candidates evaluated: {candidates_n}"
    )
    lines.append("")

    if warnings:
        lines.append("## Warnings")
        for warn in warnings:
            lines.append(f"- {warn}")
        lines.append("")

    summary = str(profile.get("summary") or "").strip()
    problems = profile.get("problems") if isinstance(profile.get("problems"), list) else []
    interests = profile.get("interests") if isinstance(profile.get("interests"), list) else []

    if summary or problems or interests:
        lines.append("## Focus & Friction")
        if summary:
            lines.append(summary)
            lines.append("")
        if problems:
            lines.append("### Problems observed")
            for prob in problems:
                if not isinstance(prob, dict):
                    continue
                pid = prob.get("id") or ""
                title = prob.get("title") or ""
                detail = prob.get("detail") or ""
                urgency = prob.get("urgency") or "medium"
                status = prob.get("status") or ""
                tag = f"{urgency}/{status}" if status else str(urgency)
                lines.append(f"- **`{pid}` {title}** ({tag}): {detail}")
            lines.append("")
        if interests:
            lines.append("### Active interests")
            for interest in interests:
                if not isinstance(interest, dict):
                    continue
                iid = interest.get("id") or ""
                topic = interest.get("topic") or ""
                detail = interest.get("detail") or ""
                weight = interest.get("weight") or "medium"
                lines.append(f"- **`{iid}` {topic}** ({weight}): {detail}")
            lines.append("")

    lines.append("## Recommended Trending GitHub Repositories")
    if overview:
        lines.append(overview)
        lines.append("")

    if not recs:
        lines.append("No strong matches cleared the bar in this run.")
        lines.append("")
    else:
        for idx, rec in enumerate(recs, start=1):
            if not isinstance(rec, dict):
                continue
            full_name = str(rec.get("full_name") or "")
            url = str(rec.get("url") or f"https://github.com/{full_name}")
            bucket = BUCKET_LABELS.get(str(rec.get("bucket") or ""), "Match")
            fit = rec.get("fit_score")
            lang = str(rec.get("language") or "—")
            stars_text = _format_stars(rec.get("stars"))
            period = str(rec.get("stars_period_label") or "").strip()
            matched = rec.get("matched_ids") if isinstance(rec.get("matched_ids"), list) else []
            desc = str(rec.get("description") or "").strip()
            why = str(rec.get("why_it_helps") or "").strip()
            try_next = str(rec.get("how_to_try") or "").strip()
            caveat = str(rec.get("caveat") or "").strip()

            meta_parts = [bucket, f"fit {fit}/10" if fit is not None else "", lang, stars_text]
            if period:
                meta_parts.append(period)
            hn_pts = rec.get("hn_points")
            if isinstance(hn_pts, int) and hn_pts > 0:
                meta_parts.append(f"{hn_pts} pts on HN")
            meta = " · ".join(part for part in meta_parts if part)

            lines.append(f"### {idx}. [{full_name}]({url})")
            lines.append(f"- **Meta**: {meta}")
            if rec.get("hn_url"):
                lines.append(f"- **HN thread**: {rec['hn_url']}")
            if matched:
                lines.append(f"- **Matches**: {', '.join(f'`{m}`' for m in matched)}")
            if desc:
                lines.append(f"- **Repo**: {desc}")
            if why:
                lines.append(f"- **Why it helps**: {why}")
            if try_next:
                lines.append(f"- **Try / inspect**: {try_next}")
            if caveat:
                lines.append(f"- **Caveat**: {caveat}")
            lines.append("")

    releases = digest.get("releases") if isinstance(digest.get("releases"), list) else []
    if releases:
        lines.append("## Release Radar (Saved & Watched Repos)")
        for rel in releases[:8]:
            if not isinstance(rel, dict):
                continue
            rname = str(rel.get("full_name") or "")
            tag = str(rel.get("tag") or "")
            pub = str(rel.get("published_at") or "")
            rurl = str(rel.get("url") or "")
            rsum = str(rel.get("summary") or "").strip()
            suffix = f" — {rsum}" if rsum else ""
            lines.append(f"- **[{rname} {tag}]({rurl})** ({pub}){suffix}")
        lines.append("")

    lines.append("## Outbound GitHub Queries (Privacy Audit)")
    if queries:
        for q in queries:
            if not isinstance(q, dict):
                continue
            lang = q.get("language")
            suffix = f" (`language:{lang}`)" if lang else ""
            lines.append(f"- `{q.get('query')}`{suffix}")
    else:
        lines.append("- Trending pages only (no Search API queries sent).")
    if rejected:
        lines.append(
            f"- *{len(rejected)} draft query/queries blocked by the privacy firewall before leaving the machine.*"
        )
    lines.append("")

    lines.append("---")
    lines.append(
        "Feedback: `hubbahubba save owner/repo` · `hubbahubba dismiss owner/repo`"
    )
    return "\n".join(lines) + "\n"


def render_report_script_summary(digest: dict[str, object], *, max_items: int = 5) -> str:
    """Compact summary suitable for cc-autodream's report-scripts.conf."""
    run_date = str(digest.get("date") or "unknown")
    recs = digest.get("recommendations") if isinstance(digest.get("recommendations"), list) else []
    lines = [f"## Trending GitHub picks ({run_date})"]
    if not recs:
        lines.append("No trending repository recommendations in the latest digest.")
        return "\n".join(lines) + "\n"
    for rec in recs[:max_items]:
        if not isinstance(rec, dict):
            continue
        full_name = str(rec.get("full_name") or "")
        url = str(rec.get("url") or f"https://github.com/{full_name}")
        stars_text = _format_stars(rec.get("stars"))
        bucket = BUCKET_LABELS.get(str(rec.get("bucket") or ""), "Match")
        why = str(rec.get("why_it_helps") or "").strip()
        lines.append(f"- **[{full_name}]({url})** ({bucket}, {stars_text}) — {why}")
    return "\n".join(lines) + "\n"
