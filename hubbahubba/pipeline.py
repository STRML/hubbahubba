"""End-to-end hubbahubba pipeline orchestration."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import date
import os
from pathlib import Path
from typing import Callable, ContextManager

from . import DIGEST_SCHEMA_VERSION, __version__
from .autodream import Corpus, collect_corpus, render_corpus
from .config import Config
from .engine import resolve_engine, run_agent_json
from .git_corpus import collect_git_corpus, merge_corpora
from .github import CandidateRepo, GitHubClient, fetch_candidates
from .prompts import build_extract_prompt, build_rank_prompt
from .render import render_digest_markdown
from .sanitize import SanitizedQuery, normalize_language, sanitize_queries
from .session_corpus import collect_session_corpus, default_session_roots
from .sources import enrich_candidates_with_hn, fetch_release_radar, fetch_show_hn
from .state import StateStore, write_atomic, write_json_atomic


class PipelineError(RuntimeError):
    """Raised when a pipeline stage cannot proceed."""


def check_digest_freshness(
    digest: dict[str, object],
    *,
    as_of: date | None = None,
    stale_days: int = 1,
) -> str | None:
    """Return a human-readable reason if a digest is stale or from an older schema, else None."""
    today = as_of or date.today()
    raw_ver = digest.get("schema_version")
    schema_ver = raw_ver if isinstance(raw_ver, int) else 1
    if schema_ver < DIGEST_SCHEMA_VERSION:
        app_ver = str(digest.get("app_version") or "0.1.x")
        return f"built with older release ({app_ver}, schema v{schema_ver} → v{DIGEST_SCHEMA_VERSION})"

    raw_date = str(digest.get("date") or "").strip()
    if stale_days > 0 and raw_date:
        try:
            age = (today - date.fromisoformat(raw_date)).days
            if age >= stale_days:
                unit = "day" if age == 1 else "days"
                return f"digest is {age} {unit} old ({raw_date})"
        except ValueError:
            pass
    return None


def _corpus_meta(corpus: Corpus) -> dict[str, object]:
    return {
        "start_date": corpus.start_date,
        "end_date": corpus.end_date,
        "days_found": len(corpus.days_found),
        "sessions_scanned": corpus.sessions_scanned,
        "sessions_excluded_sandbox": corpus.sessions_excluded_sandbox,
        "sessions_excluded_gated": corpus.sessions_excluded_gated,
        "sessions_unreadable": corpus.sessions_unreadable,
        "projects_count": len(corpus.projects),
        "open_work_threads": len(corpus.open_work_threads),
        "open_idea_threads": len(corpus.open_idea_threads),
    }


def _has_corpus_signal(corpus: Corpus) -> bool:
    return bool(
        corpus.sessions_scanned > 0
        or corpus.open_work_threads
        or corpus.open_idea_threads
        or corpus.dream_highlights
    )


def stage_extract(
    config: Config,
    *,
    as_of: date | None = None,
    save_artifact: bool = True,
) -> dict[str, object]:
    """Stages 1 & 2: collect autodream and/or local git corpus -> agent extract -> sanitize."""
    today = as_of or date.today()
    run_date = today.isoformat()
    spec = resolve_engine(config, stage_model=config.extract_model)

    autodream_corpus = collect_corpus(
        config.autodream_dir,
        config.dreams_dir,
        lookback_days=config.lookback_days,
        as_of=today,
    )
    sources_used: list[str] = []
    corpus: Corpus | None = None

    if _has_corpus_signal(autodream_corpus):
        corpus = autodream_corpus
        sources_used.append("autodream")

    if config.git_roots:
        git_corpus = collect_git_corpus(
            config.git_roots,
            lookback_days=config.lookback_days,
            as_of=today,
        )
        if _has_corpus_signal(git_corpus):
            corpus = merge_corpora(corpus, git_corpus) if corpus is not None else git_corpus
            sources_used.append("git")

    if config.from_sessions or config.session_roots:
        s_roots = config.session_roots or default_session_roots()
        session_corpus = collect_session_corpus(
            s_roots,
            lookback_days=config.lookback_days,
            as_of=today,
        )
        if _has_corpus_signal(session_corpus):
            corpus = merge_corpora(corpus, session_corpus) if corpus is not None else session_corpus
            sources_used.append("sessions")

    if corpus is None:
        hint = (
            f"under {config.autodream_dir} or {config.dreams_dir}"
            + (f" or --from-git ({', '.join(str(p) for p in config.git_roots)})" if config.git_roots else " (tip: pass --from-git ~/git or --from-sessions to run standalone without autodream)")
        )
        raise PipelineError(
            f"No activity data found between {autodream_corpus.start_date} and "
            f"{autodream_corpus.end_date} {hint}."
        )

    taste = StateStore(config.state_dir).taste_summary()
    corpus_text = render_corpus(corpus, max_bytes=config.max_corpus_bytes)
    extract_prompt = build_extract_prompt(
        corpus_text, max_queries=config.max_search_queries, taste=taste
    )
    profile = run_agent_json(
        extract_prompt,
        config,
        required_keys=("interests", "problems", "search_queries"),
        stage_name="extract",
        stage_model=config.extract_model,
    )

    extra_blocked = set(config.block_terms)
    user_name = os.environ.get("USER") or ""
    if user_name:
        extra_blocked.add(user_name)

    raw_queries = profile.get("search_queries")
    if not isinstance(raw_queries, list):
        raw_queries = []
    sanitized = sanitize_queries(
        raw_queries,
        corpus.local_identifiers,
        extra_blocked=extra_blocked,
        max_queries=config.max_search_queries,
    )

    raw_langs = profile.get("languages")
    clean_langs: list[str] = []
    if isinstance(raw_langs, list):
        for item in raw_langs:
            norm = normalize_language(item)
            if norm and norm not in clean_langs:
                clean_langs.append(norm)
    profile["languages"] = clean_langs

    bundle: dict[str, object] = {
        "date": run_date,
        "engine": spec.label,
        "sources": sources_used,
        "corpus": _corpus_meta(corpus),
        "profile": profile,
        "sanitized_queries": [
            {"query": q.query, "language": q.language, "reason_id": q.reason_id}
            for q in sanitized.accepted
        ],
        "rejected_queries": sanitized.rejected,
        "local_repo_names": sorted(corpus.local_repo_names),
    }
    if save_artifact:
        write_json_atomic(config.profiles_dir / f"{run_date}.json", bundle)
    return bundle


def stage_fetch(
    config: Config,
    profile_bundle: dict[str, object],
    *,
    as_of: date | None = None,
    save_artifact: bool = True,
    client: GitHubClient | None = None,
    hn_fetcher: Callable[..., tuple[list[CandidateRepo], list[str]]] | None = None,
) -> dict[str, object]:
    """Stage 3: fetch GitHub Trending, GitHub Search, Show HN, and Release Radar."""
    today = as_of or date.today()
    run_date = str(profile_bundle.get("date") or today.isoformat())

    raw_sq = profile_bundle.get("sanitized_queries")
    queries: list[SanitizedQuery] = []
    if isinstance(raw_sq, list):
        for item in raw_sq:
            if isinstance(item, dict) and item.get("query"):
                queries.append(
                    SanitizedQuery(
                        query=str(item["query"]),
                        language=normalize_language(item.get("language")),
                        reason_id=str(item.get("reason_id") or "") or None,
                    )
                )

    profile = profile_bundle.get("profile")
    languages: list[str] = []
    if isinstance(profile, dict) and isinstance(profile.get("languages"), list):
        for item in profile["languages"]:
            norm = normalize_language(item)
            if norm and norm not in languages:
                languages.append(norm)

    store = StateStore(config.state_dir)
    seen = store.recently_seen(as_of=today, cooldown_days=config.cooldown_days)
    dismissed = store.load_dismissed()
    starred = store.load_starred()
    local_repos = {
        str(name).lower()
        for name in (profile_bundle.get("local_repo_names") or [])
        if isinstance(name, str)
    }

    gh = client or GitHubClient(config)
    warnings: list[str] = []

    if config.exclude_starred:
        try:
            starred |= gh.fetch_user_starred()
        except Exception:
            pass

    hn_candidates: list[CandidateRepo] = []
    if config.use_hn:
        # When an offline fake GitHub client is injected without an explicit hn_fetcher, skip live HN network calls.
        run_hn = hn_fetcher if hn_fetcher is not None else (fetch_show_hn if client is None else None)
        if run_hn is not None:
            hn_repos, hn_warns = run_hn(queries, as_of=today, days=config.lookback_days)
            hn_candidates.extend(hn_repos)
            warnings.extend(hn_warns)

    candidates, gh_warnings = fetch_candidates(
        queries,
        languages,
        config,
        as_of=today,
        seen_repos=seen,
        dismissed_repos=dismissed,
        starred_repos=starred if config.exclude_starred else None,
        local_repo_names=local_repos,
        extra_candidates=hn_candidates,
        client=gh,
    )
    warnings.extend(gh_warnings)

    if config.use_hn and client is None:
        enrich_candidates_with_hn(candidates)

    saved_names = [
        str(row.get("full_name") or "")
        for row in store.load_saved()
        if isinstance(row, dict) and row.get("full_name")
    ]
    watch_list = list(dict.fromkeys([*saved_names, *config.watch_repos]))
    releases, rel_warns = fetch_release_radar(
        watch_list, gh, as_of=today, days=config.lookback_days
    )
    warnings.extend(rel_warns)

    bundle: dict[str, object] = {
        "date": run_date,
        "queries_sent": [
            {"query": q.query, "language": q.language, "reason_id": q.reason_id}
            for q in queries
        ],
        "languages": languages,
        "warnings": warnings,
        "releases": releases,
        "candidates": [repo.to_dict() for repo in candidates],
    }
    if save_artifact:
        write_json_atomic(config.candidates_dir / f"{run_date}.json", bundle)
    return bundle


def _validate_recommendations(
    raw_recs: object,
    candidates: list[dict[str, object]],
    top_n: int,
) -> tuple[list[dict[str, object]], int]:
    """Drop any hallucinated repo names and attach authoritative candidate metadata."""
    by_lower: dict[str, dict[str, object]] = {}
    for cand in candidates:
        name = str(cand.get("full_name") or "").strip()
        if name:
            by_lower[name.lower()] = cand

    validated: list[dict[str, object]] = []
    dropped = 0
    seen: set[str] = set()

    if not isinstance(raw_recs, list):
        return validated, 0

    for item in raw_recs:
        if not isinstance(item, dict):
            continue
        name = str(item.get("full_name") or "").strip()
        cand = by_lower.get(name.lower())
        if cand is None:
            dropped += 1
            continue
        canon_key = str(cand["full_name"]).lower()
        if canon_key in seen:
            continue
        seen.add(canon_key)

        fit_raw = item.get("fit_score")
        fit_score = fit_raw if isinstance(fit_raw, int) and 1 <= fit_raw <= 10 else None
        bucket = str(item.get("bucket") or "interest_match").strip().lower()
        if bucket not in ("problem_solver", "interest_match", "wildcard"):
            bucket = "interest_match"
        matched = item.get("matched_ids")
        matched_ids = (
            [str(m).strip() for m in matched if isinstance(m, str) and m.strip()]
            if isinstance(matched, list)
            else []
        )

        validated.append(
            {
                "full_name": cand["full_name"],
                "url": cand.get("url") or f"https://github.com/{cand['full_name']}",
                "description": cand.get("description") or "",
                "language": cand.get("language") or "",
                "stars": cand.get("stars", 0),
                "stars_period": cand.get("stars_period"),
                "stars_period_label": cand.get("stars_period_label") or "",
                "hn_points": cand.get("hn_points"),
                "hn_comments": cand.get("hn_comments"),
                "hn_url": cand.get("hn_url") or "",
                "topics": cand.get("topics") or [],
                "sources": cand.get("sources") or [],
                "fit_score": fit_score,
                "bucket": bucket,
                "matched_ids": matched_ids,
                "why_it_helps": str(item.get("why_it_helps") or "").strip(),
                "how_to_try": str(item.get("how_to_try") or "").strip(),
                "caveat": str(item.get("caveat") or "").strip(),
            }
        )
        if len(validated) >= top_n:
            break

    return validated, dropped


def stage_rank(
    config: Config,
    profile_bundle: dict[str, object],
    candidates_bundle: dict[str, object],
    *,
    as_of: date | None = None,
    record_seen: bool = True,
    save_artifact: bool = True,
) -> dict[str, object]:
    """Stages 4 & 5: agent ranks candidates -> validate -> persist digest + seen ledger."""
    today = as_of or date.today()
    run_date = str(
        candidates_bundle.get("date")
        or profile_bundle.get("date")
        or today.isoformat()
    )
    spec = resolve_engine(config, stage_model=config.rank_model)

    profile = profile_bundle.get("profile")
    if not isinstance(profile, dict):
        raise PipelineError("Profile bundle is missing 'profile' object.")

    candidates = candidates_bundle.get("candidates")
    if not isinstance(candidates, list):
        candidates = []

    warnings = list(candidates_bundle.get("warnings") or [])
    overview = ""
    recommendations: list[dict[str, object]] = []

    if candidates:
        taste = StateStore(config.state_dir).taste_summary()
        rank_prompt = build_rank_prompt(profile, candidates, top_n=config.top_n, taste=taste)
        ranked = run_agent_json(
            rank_prompt,
            config,
            required_keys=("recommendations",),
            stage_name="rank",
            stage_model=config.rank_model,
        )
        overview = str(ranked.get("overview") or "").strip()
        recommendations, dropped = _validate_recommendations(
            ranked.get("recommendations"), candidates, config.top_n
        )
        if dropped > 0:
            warnings.append(
                f"Dropped {dropped} recommendation(s) not present in fetched candidate list."
            )
    else:
        warnings.append("No GitHub candidates survived fetching and filtering.")

    digest: dict[str, object] = {
        "date": run_date,
        "schema_version": DIGEST_SCHEMA_VERSION,
        "app_version": __version__,
        "engine": spec.label,
        "sources": profile_bundle.get("sources") or ["autodream"],
        "corpus": profile_bundle.get("corpus") or {},
        "profile": profile,
        "overview": overview,
        "candidates_evaluated": len(candidates),
        "recommendations": recommendations,
        "releases": candidates_bundle.get("releases") or [],
        "queries_sent": candidates_bundle.get("queries_sent")
        or profile_bundle.get("sanitized_queries")
        or [],
        "queries_rejected": profile_bundle.get("rejected_queries") or [],
        "warnings": warnings,
    }

    markdown = render_digest_markdown(digest)
    digest["markdown"] = markdown

    if save_artifact:
        write_atomic(config.digests_dir / f"{run_date}.md", markdown, mode=0o600)
        digest_to_store = {k: v for k, v in digest.items() if k != "markdown"}
        write_json_atomic(config.digests_dir / f"{run_date}.json", digest_to_store)

    if record_seen and recommendations:
        StateStore(config.state_dir).record_seen(recommendations, run_date)

    return digest


def run_pipeline(
    config: Config,
    *,
    as_of: date | None = None,
    dry_run: bool = False,
    force: bool = False,
    client: GitHubClient | None = None,
    on_progress: Callable[[str], None] | None = None,
    stage_ctx: Callable[[int, int, str], ContextManager[None]] | None = None,
) -> dict[str, object]:
    """Run the complete pipeline with idempotency guard and dry-run support."""
    today = as_of or date.today()
    run_date = today.isoformat()

    def notify(msg: str) -> None:
        if on_progress:
            on_progress(msg)

    def enter_stage(idx: int, total: int, label: str) -> ContextManager[None]:
        if stage_ctx is not None:
            return stage_ctx(idx, total, label)
        notify(f"[{idx}/{total}] {label}")
        return nullcontext()

    existing_json = config.digests_dir / f"{run_date}.json"
    existing_md = config.digests_dir / f"{run_date}.md"
    if not dry_run and not force and existing_json.is_file() and existing_md.is_file():
        import json

        cached = json.loads(existing_json.read_text(encoding="utf-8"))
        cached_ver = cached.get("schema_version")
        if isinstance(cached_ver, int) and cached_ver >= DIGEST_SCHEMA_VERSION:
            cached["markdown"] = existing_md.read_text(encoding="utf-8")
            cached["cached"] = True
            notify(f"Using cached digest for {run_date} (pass --force to rebuild).")
            return cached
        notify(
            f"Cached digest for {run_date} uses older schema "
            f"(v{cached_ver if isinstance(cached_ver, int) else 1} < v{DIGEST_SCHEMA_VERSION}); rebuilding."
        )

    extract_spec = resolve_engine(config, stage_model=config.extract_model)
    rank_spec = resolve_engine(config, stage_model=config.rank_model)

    total_stages = 1 if dry_run else 3
    with enter_stage(
        1,
        total_stages,
        f"Collecting autodream corpus & extracting profile via {extract_spec.label}",
    ):
        profile_bundle = stage_extract(config, as_of=today, save_artifact=not dry_run)

    if dry_run:
        return {
            "date": run_date,
            "engine": extract_spec.label,
            "dry_run": True,
            "corpus": profile_bundle["corpus"],
            "profile": profile_bundle["profile"],
            "queries_sent": profile_bundle["sanitized_queries"],
            "queries_rejected": profile_bundle["rejected_queries"],
        }

    q_count = len(profile_bundle["sanitized_queries"])
    with enter_stage(
        2,
        total_stages,
        f"Fetching GitHub Trending ({config.trending_since}) & {q_count} sanitized search queries",
    ):
        candidates_bundle = stage_fetch(
            config, profile_bundle, as_of=today, save_artifact=True, client=client
        )

    c_count = len(candidates_bundle["candidates"])
    with enter_stage(3, total_stages, f"Ranking {c_count} candidates via {rank_spec.label}"):
        digest = stage_rank(
            config, profile_bundle, candidates_bundle, as_of=today, record_seen=True, save_artifact=True
        )
    notify(f"Saved digest to {config.digests_dir / (run_date + '.md')}")
    return digest
