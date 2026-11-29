"""Outbound query privacy firewall.

Ensures that queries sent to GitHub Search / GitHub Trending never contain
file paths, emails, URLs, hostnames, secrets, usernames, or private local
project identifiers learned from autodream logs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re

ALLOWED_LANGUAGES: dict[str, str] = {
    "python": "python",
    "py": "python",
    "typescript": "typescript",
    "ts": "typescript",
    "javascript": "javascript",
    "js": "javascript",
    "rust": "rust",
    "rs": "rust",
    "go": "go",
    "golang": "go",
    "c": "c",
    "c++": "c++",
    "cpp": "c++",
    "swift": "swift",
    "shell": "shell",
    "bash": "shell",
    "sh": "shell",
    "zsh": "shell",
    "zig": "zig",
    "ruby": "ruby",
    "java": "java",
    "kotlin": "kotlin",
    "lua": "lua",
    "nix": "nix",
    "html": "html",
    "css": "css",
    "cuda": "cuda",
    "metal": "metal",
    "dockerfile": "dockerfile",
    "sql": "sql",
    "elixir": "elixir",
    "ocaml": "ocaml",
    "haskell": "haskell",
    "c#": "c#",
    "csharp": "c#",
    "php": "php",
    "scala": "scala",
    "r": "r",
    "julia": "julia",
}

GENERIC_TECH_TERMS = frozenset(
    {
        "agent", "agents", "ai", "api", "app", "ast", "async", "audio", "auth",
        "bash", "benchmark", "browser", "build", "cache", "chat", "chrome",
        "cli", "cloud", "code", "codex", "compiler", "config", "container",
        "context", "cron", "css", "cuda", "data", "database", "db", "debug",
        "decode", "deploy", "dev", "diff", "distributed", "docker", "docs",
        "drag", "draggable", "editor", "eval", "evals", "fast", "file",
        "framework", "frontend", "git", "github", "go", "gpu", "graph", "grid",
        "hook", "hooks", "html", "http", "ide", "image", "index", "inference",
        "ios", "js", "json", "jsonl", "kernel", "kv", "launchd", "layout",
        "lint", "linux", "llm", "local", "log", "logs", "mac", "macos", "mail",
        "markdown", "mcp", "memory", "metal", "mlx", "model", "models",
        "monitor", "native", "network", "next", "node", "notes", "oauth",
        "observability", "ocr", "open", "orchestration", "paged", "parallel",
        "parser", "pdf", "perf", "performance", "pi", "pipeline", "plugin",
        "pointer", "postgres", "privacy", "profile", "prompt", "proxy",
        "python", "quantization", "quantized", "queue", "rag", "react", "redis",
        "release", "remote", "repo", "resizable", "resize", "review", "router",
        "rpc", "runtime", "rust", "sandbox", "scheduler", "script", "search",
        "security", "serve", "server", "session", "sessions", "shell", "skill",
        "skills", "speculative", "sql", "sqlite", "ssh", "stats", "stream",
        "streams", "swift", "sync", "system", "table", "tensor", "terminal",
        "test", "testing", "thread", "threads", "tmux", "tool", "tools",
        "touch", "trace", "transcript", "tree", "triage", "ts", "tui",
        "typescript", "ui", "ux", "vault", "vector", "video", "vite", "voice",
        "wasm", "web", "workflow", "worktree", "xcode", "zig", "zoom",
    }
)

PATH_RE = re.compile(r"(?:^|\s)(?:/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+|~/\S+|[A-Za-z]:\\\S+)")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
INTERNAL_HOST_RE = re.compile(
    r"\b[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.(?:ts\.net|local|internal|corp|lan|home)\b",
    re.IGNORECASE,
)
IPV4_RE = re.compile(r"\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b")
SECRET_RE = re.compile(
    r"\b(?:ghp_[A-Za-z0-9]+|github_pat_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]{12,}|"
    r"AKIA[0-9A-Z]{16}|[0-9a-f]{12,})\b",
    re.IGNORECASE,
)
QUALIFIER_RE = re.compile(r"\b(?:user|org|repo|author|committer|owner):\S+", re.IGNORECASE)
SAFE_QUERY_RE = re.compile(r"[^A-Za-z0-9 +.#_-]+")


@dataclass(frozen=True)
class SanitizedQuery:
    query: str
    language: str | None = None
    reason_id: str | None = None


@dataclass
class SanitizeResult:
    accepted: list[SanitizedQuery] = field(default_factory=list)
    rejected: list[dict[str, str]] = field(default_factory=list)


def normalize_language(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().lower()
    return ALLOWED_LANGUAGES.get(cleaned)


def _build_blocked_terms(
    local_identifiers: set[str],
    extra_blocked: set[str] | None = None,
) -> tuple[set[str], set[str]]:
    """Build (blocked_tokens, blocked_phrases) from local paths/slugs and explicit block terms.

    - Explicit `extra_blocked` terms (e.g. OS username, HUBBAHUBBA_BLOCK_TERMS) block
      matching single tokens.
    - Compound local repo slugs (containing '-' or '_', e.g. `acme-billing-v2`, `mlx-serve`)
      block the exact hyphenated/underscored slug token AND, when they contain a non-generic
      segment, the space-separated phrase (`acme billing v2`) — without splitting them into
      individual everyday words like `catalog` or public vendor names like `nginx`.
    """
    blocked_tokens: set[str] = set()
    blocked_phrases: set[str] = set()

    if extra_blocked:
        for raw in extra_blocked:
            if not raw or not isinstance(raw, str):
                continue
            cleaned = raw.strip().lower()
            if len(cleaned) >= 3:
                blocked_tokens.add(cleaned)

    skip_segments = {
        "users", "home", "git", "oss", "forks", "projects", "work", "src",
        "code", "repos", "private", "var", "folders",
    }

    for raw in local_identifiers:
        if not raw or not isinstance(raw, str):
            continue
        lowered = raw.strip().lower()
        if not lowered:
            continue
        for segment in re.split(r"[/\\:\s]+", lowered):
            segment = segment.strip(".-_~")
            if not segment or len(segment) < 4 or segment in skip_segments:
                continue
            if "-" in segment or "_" in segment:
                blocked_tokens.add(segment)
                parts = [p for p in re.split(r"[-_]+", segment) if p]
                if len(parts) >= 2 and any(
                    p not in GENERIC_TECH_TERMS and not p.isdigit() for p in parts
                ):
                    blocked_phrases.add(" ".join(parts))

    return blocked_tokens, blocked_phrases


def sanitize_single_query(
    raw_query: str,
    blocked_tokens: set[str],
    blocked_phrases: set[str],
) -> tuple[str | None, str | None]:
    """Return (sanitized_query, rejection_reason)."""
    text = raw_query.strip()
    if not text:
        return None, "empty query"

    if PATH_RE.search(text):
        return None, "contains file path"
    if EMAIL_RE.search(text):
        return None, "contains email"
    if URL_RE.search(text):
        return None, "contains URL"
    if INTERNAL_HOST_RE.search(text):
        return None, "contains internal hostname"
    if IPV4_RE.search(text):
        return None, "contains IP address"
    if SECRET_RE.search(text):
        return None, "contains secret or hash-like token"
    if QUALIFIER_RE.search(text):
        return None, "contains user/org/repo qualifier"

    cleaned = SAFE_QUERY_RE.sub(" ", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) < 2:
        return None, "too short after cleanup"

    lowered = cleaned.lower()
    if lowered in blocked_tokens:
        return None, f"matches local identifier '{lowered}'"

    padded = f" {lowered} "
    for phrase in blocked_phrases:
        if f" {phrase} " in padded:
            return None, f"contains local project slug '{phrase}'"

    kept_words: list[str] = []
    for word in cleaned.split():
        norm = word.lower().strip("._-")
        if not norm:
            continue
        if norm in blocked_tokens:
            return None, f"contains blocked identifier '{word}'"
        kept_words.append(word)

    if not kept_words:
        return None, "no words left after filtering"

    if len(kept_words) > 6:
        kept_words = kept_words[:6]

    final = " ".join(kept_words)
    if len(final) > 80:
        final = final[:80].rsplit(" ", 1)[0].strip()
    if len(final) < 2:
        return None, "too short"
    return final, None


def sanitize_queries(
    raw_queries: list[dict[str, object]],
    local_identifiers: set[str],
    *,
    extra_blocked: set[str] | None = None,
    max_queries: int = 8,
) -> SanitizeResult:
    blocked_tokens, blocked_phrases = _build_blocked_terms(
        local_identifiers, extra_blocked=extra_blocked
    )
    result = SanitizeResult()
    seen: set[tuple[str, str | None]] = set()

    for entry in raw_queries:
        if not isinstance(entry, dict):
            continue
        raw_q = str(entry.get("query") or "")
        lang = normalize_language(entry.get("language"))
        reason_id = str(entry.get("reason_id") or "").strip() or None

        sanitized, err = sanitize_single_query(raw_q, blocked_tokens, blocked_phrases)
        if err or not sanitized:
            result.rejected.append({"raw": raw_q, "reason": err or "invalid"})
            continue

        dedup_key = (sanitized.lower(), lang)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        result.accepted.append(
            SanitizedQuery(query=sanitized, language=lang, reason_id=reason_id)
        )
        if len(result.accepted) >= max_queries:
            break

    return result
