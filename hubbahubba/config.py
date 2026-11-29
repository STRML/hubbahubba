"""Configuration loading for hubbahubba.

Supports plain KEY=value config files (same convention as autodream) with
environment variables always taking precedence.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path


def _parse_config_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return values
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, sep, val = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        val = val.strip()
        if not key or not all(ch.isalnum() or ch == "_" for ch in key):
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        elif " #" in val:
            val = val.split(" #", 1)[0].rstrip()
        values[key] = os.path.expandvars(os.path.expanduser(val))
    return values


def _parse_int(raw: str | None, default: int, minimum: int = 1) -> int:
    if raw is None or raw == "":
        return default
    try:
        parsed = int(raw.strip())
    except ValueError:
        return default
    return parsed if parsed >= minimum else default


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or raw == "":
        return default
    lowered = raw.strip().lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off"):
        return False
    return default


def _parse_csv(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return ()
    items = [item.strip().lower() for item in raw.split(",") if item.strip()]
    return tuple(dict.fromkeys(items))


def _parse_paths(raw: str | None) -> tuple[Path, ...]:
    if not raw:
        return ()
    # Support both colon-separated and comma-separated path lists.
    sep = ":" if ":" in raw and "," not in raw else ","
    paths: list[Path] = []
    for item in raw.split(sep):
        cleaned = item.strip()
        if cleaned:
            paths.append(Path(os.path.expandvars(os.path.expanduser(cleaned))))
    return tuple(dict.fromkeys(paths))


@dataclass(frozen=True)
class Config:
    autodream_dir: Path
    dreams_dir: Path
    data_dir: Path
    config_path: Path
    engine: str = "claude"
    agent_bin: Path | None = None
    agent_cmd: str | None = None
    agent_args: str | None = None
    model: str | None = None
    extract_model: str | None = None
    rank_model: str | None = None
    agent_timeout: int = 300
    lookback_days: int = 14
    max_corpus_bytes: int = 48000
    top_n: int = 8
    trending_since: str = "weekly"
    cooldown_days: int = 30
    stale_days: int = 1
    max_search_queries: int = 8
    max_candidates: int = 40
    fetch_readmes: bool = True
    exclude_starred: bool = True
    filter_slop: bool = True
    use_hn: bool = True
    git_roots: tuple[Path, ...] = field(default_factory=tuple)
    from_sessions: bool = False
    session_roots: tuple[Path, ...] = field(default_factory=tuple)
    watch_repos: tuple[str, ...] = field(default_factory=tuple)
    ignore_owners: tuple[str, ...] = field(default_factory=tuple)
    ignore_repos: tuple[str, ...] = field(default_factory=tuple)
    block_terms: tuple[str, ...] = field(default_factory=tuple)
    github_token: str | None = None
    open_cmd: str | None = None
    eval_cmd: str | None = None

    @property
    def digests_dir(self) -> Path:
        return self.data_dir / "digests"

    @property
    def profiles_dir(self) -> Path:
        return self.data_dir / "profiles"

    @property
    def candidates_dir(self) -> Path:
        return self.data_dir / "candidates"

    @property
    def state_dir(self) -> Path:
        return self.data_dir / "state"


def load_config(
    env: dict[str, str] | None = None,
    *,
    overrides: dict[str, object] | None = None,
) -> Config:
    environ = dict(os.environ) if env is None else dict(env)
    home = Path(environ.get("HOME", str(Path.home()))).expanduser()

    default_data_dir = home / ".claude" / "hubbahubba"
    data_dir = Path(environ.get("HUBBAHUBBA_DIR", str(default_data_dir))).expanduser()
    config_path = Path(
        environ.get("HUBBAHUBBA_CONFIG", str(data_dir / "config"))
    ).expanduser()
    file_vals = _parse_config_file(config_path)

    def get(key: str, default: str | None = None) -> str | None:
        if key in environ and environ[key] != "":
            return environ[key]
        if key in file_vals and file_vals[key] != "":
            return file_vals[key]
        return default

    autodream_dir = Path(
        get("AUTODREAM_DIR", str(home / ".claude" / "autodream")) or ""
    ).expanduser()
    dreams_dir = Path(
        get("DREAMS_DIR", str(home / ".claude" / "dreams")) or ""
    ).expanduser()

    engine = (get("HUBBAHUBBA_ENGINE", "claude") or "claude").strip().lower()
    agent_bin_raw = get("HUBBAHUBBA_AGENT_BIN")
    agent_bin = Path(agent_bin_raw).expanduser() if agent_bin_raw else None
    agent_cmd = get("HUBBAHUBBA_AGENT_CMD")
    agent_args = get("HUBBAHUBBA_AGENT_ARGS")
    model = get("HUBBAHUBBA_MODEL")
    extract_model = get("HUBBAHUBBA_EXTRACT_MODEL")
    rank_model = get("HUBBAHUBBA_RANK_MODEL")

    since = (get("HUBBAHUBBA_SINCE", "weekly") or "weekly").strip().lower()
    if since not in ("daily", "weekly", "monthly"):
        since = "weekly"

    github_token = (
        get("HUBBAHUBBA_GITHUB_TOKEN")
        or get("GITHUB_TOKEN")
        or get("GH_TOKEN")
    )

    cfg = Config(
        autodream_dir=autodream_dir,
        dreams_dir=dreams_dir,
        data_dir=data_dir,
        config_path=config_path,
        engine=engine,
        agent_bin=agent_bin,
        agent_cmd=agent_cmd,
        agent_args=agent_args,
        model=model,
        extract_model=extract_model,
        rank_model=rank_model,
        agent_timeout=_parse_int(get("HUBBAHUBBA_TIMEOUT"), 300, minimum=10),
        lookback_days=_parse_int(get("HUBBAHUBBA_DAYS"), 14, minimum=1),
        max_corpus_bytes=_parse_int(
            get("HUBBAHUBBA_MAX_CORPUS_BYTES"), 48000, minimum=4096
        ),
        top_n=_parse_int(get("HUBBAHUBBA_TOP"), 8, minimum=1),
        trending_since=since,
        cooldown_days=_parse_int(get("HUBBAHUBBA_COOLDOWN_DAYS"), 30, minimum=0),
        stale_days=_parse_int(get("HUBBAHUBBA_STALE_DAYS"), 1, minimum=0),
        max_search_queries=_parse_int(get("HUBBAHUBBA_MAX_QUERIES"), 8, minimum=1),
        max_candidates=_parse_int(get("HUBBAHUBBA_MAX_CANDIDATES"), 40, minimum=5),
        fetch_readmes=_parse_bool(get("HUBBAHUBBA_FETCH_READMES"), True),
        exclude_starred=_parse_bool(get("HUBBAHUBBA_EXCLUDE_STARRED"), True),
        filter_slop=_parse_bool(get("HUBBAHUBBA_FILTER_SLOP"), True),
        use_hn=_parse_bool(get("HUBBAHUBBA_HN"), True),
        git_roots=_parse_paths(get("HUBBAHUBBA_GIT_ROOTS")),
        from_sessions=_parse_bool(get("HUBBAHUBBA_FROM_SESSIONS"), False),
        session_roots=_parse_paths(get("HUBBAHUBBA_SESSION_ROOTS")),
        watch_repos=_parse_csv(get("HUBBAHUBBA_WATCH_REPOS")),
        ignore_owners=_parse_csv(get("HUBBAHUBBA_IGNORE_OWNERS")),
        ignore_repos=_parse_csv(get("HUBBAHUBBA_IGNORE_REPOS")),
        block_terms=_parse_csv(get("HUBBAHUBBA_BLOCK_TERMS")),
        github_token=github_token,
        open_cmd=get("HUBBAHUBBA_OPEN"),
        eval_cmd=get("HUBBAHUBBA_EVAL_CMD"),
    )

    if overrides:
        data = cfg.__dict__.copy()
        for key, value in overrides.items():
            if value is not None and key in data:
                data[key] = value
        cfg = Config(**data)

    return cfg
