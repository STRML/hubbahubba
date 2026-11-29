"""Atomic state persistence for seen cooldowns, dismissals, bookmarks, and artifacts."""

from __future__ import annotations

from datetime import date, timedelta
import json
import os
from pathlib import Path
import secrets


def write_atomic(path: Path, content: str, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".{path.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}"
    tmp_path = path.parent / tmp_name
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def write_json_atomic(path: Path, payload: object, *, mode: int = 0o600) -> None:
    write_atomic(path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n", mode=mode)


def _read_jsonl(path: Path) -> list[dict[str, object]]:
    if not path.is_file():
        return []
    rows: list[dict[str, object]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            rows.append(parsed)
    return rows


def _write_jsonl_atomic(path: Path, rows: list[dict[str, object]]) -> None:
    content = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    write_atomic(path, content, mode=0o600)


class StateStore:
    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.seen_path = state_dir / "seen.jsonl"
        self.dismissed_path = state_dir / "dismissed.jsonl"
        self.saved_path = state_dir / "saved.jsonl"
        self.starred_path = state_dir / "starred.jsonl"

    def recently_seen(self, *, as_of: date, cooldown_days: int) -> set[str]:
        if cooldown_days <= 0:
            return set()
        cutoff = (as_of - timedelta(days=cooldown_days)).isoformat()
        recent: set[str] = set()
        for row in _read_jsonl(self.seen_path):
            repo = str(row.get("full_name") or "").strip().lower()
            seen_date = str(row.get("date") or "").strip()
            if repo and seen_date >= cutoff:
                recent.add(repo)
        return recent

    def record_seen(self, recommendations: list[dict[str, object]], run_date: str) -> None:
        existing = _read_jsonl(self.seen_path)
        by_key: dict[tuple[str, str], dict[str, object]] = {}
        for row in existing:
            repo = str(row.get("full_name") or "").strip().lower()
            dt = str(row.get("date") or "").strip()
            if repo and dt:
                by_key[(repo, dt)] = row
        for rec in recommendations:
            full_name = str(rec.get("full_name") or "").strip()
            if not full_name:
                continue
            by_key[(full_name.lower(), run_date)] = {
                "full_name": full_name,
                "date": run_date,
                "fit_score": rec.get("fit_score"),
                "bucket": rec.get("bucket"),
            }
        ordered = sorted(
            by_key.values(),
            key=lambda r: (str(r.get("date") or ""), str(r.get("full_name") or "").lower()),
        )
        _write_jsonl_atomic(self.seen_path, ordered)

    def load_dismissed(self) -> set[str]:
        result: set[str] = set()
        for row in _read_jsonl(self.dismissed_path):
            repo = str(row.get("full_name") or "").strip().lower()
            if repo:
                result.add(repo)
        return result

    def dismiss(self, full_name: str, *, reason: str = "", as_of: date | None = None) -> None:
        cleaned = full_name.strip()
        if "/" not in cleaned:
            raise ValueError(f"Expected 'owner/repo', got {full_name!r}")
        rows = _read_jsonl(self.dismissed_path)
        key = cleaned.lower()
        rows = [r for r in rows if str(r.get("full_name") or "").strip().lower() != key]
        rows.append(
            {
                "full_name": cleaned,
                "date": (as_of or date.today()).isoformat(),
                "reason": reason.strip(),
            }
        )
        _write_jsonl_atomic(self.dismissed_path, rows)

    def undismiss(self, full_name: str) -> None:
        key = full_name.strip().lower()
        rows = [
            r
            for r in _read_jsonl(self.dismissed_path)
            if str(r.get("full_name") or "").strip().lower() != key
        ]
        _write_jsonl_atomic(self.dismissed_path, rows)

    def load_saved(self) -> list[dict[str, object]]:
        return _read_jsonl(self.saved_path)

    def save_repo(self, full_name: str, *, note: str = "", as_of: date | None = None) -> None:
        cleaned = full_name.strip()
        if "/" not in cleaned:
            raise ValueError(f"Expected 'owner/repo', got {full_name!r}")
        rows = _read_jsonl(self.saved_path)
        key = cleaned.lower()
        rows = [r for r in rows if str(r.get("full_name") or "").strip().lower() != key]
        rows.append(
            {
                "full_name": cleaned,
                "date": (as_of or date.today()).isoformat(),
                "note": note.strip(),
            }
        )
        _write_jsonl_atomic(self.saved_path, rows)

    def load_starred(self) -> set[str]:
        result: set[str] = set()
        for row in _read_jsonl(self.starred_path):
            repo = str(row.get("full_name") or "").strip().lower()
            if repo:
                result.add(repo)
        return result

    def record_starred(self, full_name: str, *, as_of: date | None = None) -> None:
        cleaned = full_name.strip()
        if "/" not in cleaned:
            raise ValueError(f"Expected 'owner/repo', got {full_name!r}")
        rows = _read_jsonl(self.starred_path)
        key = cleaned.lower()
        rows = [r for r in rows if str(r.get("full_name") or "").strip().lower() != key]
        rows.append({"full_name": cleaned, "date": (as_of or date.today()).isoformat()})
        _write_jsonl_atomic(self.starred_path, rows)

    def taste_summary(self, *, max_saved: int = 15, max_dismissed: int = 20) -> dict[str, list[dict[str, str]]]:
        """Compact feedback history passed into extract & rank prompts."""
        saved_rows = _read_jsonl(self.saved_path)[-max_saved:]
        dismissed_rows = _read_jsonl(self.dismissed_path)[-max_dismissed:]
        liked = [
            {
                "full_name": str(r.get("full_name") or ""),
                "note": str(r.get("note") or ""),
            }
            for r in saved_rows
            if r.get("full_name")
        ]
        disliked = [
            {
                "full_name": str(r.get("full_name") or ""),
                "reason": str(r.get("reason") or ""),
            }
            for r in dismissed_rows
            if r.get("full_name")
        ]
        return {"liked": liked, "disliked": disliked}

    def counts(self) -> dict[str, int]:
        seen_repos = {
            str(r.get("full_name") or "").strip().lower()
            for r in _read_jsonl(self.seen_path)
            if r.get("full_name")
        }
        return {
            "seen_unique": len(seen_repos),
            "dismissed": len(self.load_dismissed()),
            "saved": len(self.load_saved()),
            "starred": len(self.load_starred()),
        }
