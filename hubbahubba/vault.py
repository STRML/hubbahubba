"""Air-gapped omp-vault runner.

All LLM calls that touch private autodream data or user profiles MUST go
through this module. It refuses to fall back to any cloud CLI or non-vault
binary.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from .config import Config

THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


class VaultError(RuntimeError):
    """Raised when omp-vault cannot be verified, executed, or parsed."""


def resolve_vault_bin(config: Config) -> Path:
    path = config.vault_bin
    if not path.is_file():
        raise VaultError(
            f"omp-vault binary not found at {path}. "
            "hubbahubba refuses to fall back to cloud LLMs for private autodream data."
        )
    if not os.access(path, os.X_OK):
        raise VaultError(f"omp-vault binary is not executable: {path}")

    if not config.allow_custom_vault:
        basename = path.name
        if basename != "omp-vault":
            raise VaultError(
                f"Refusing to run '{basename}' as vault engine: only 'omp-vault' is allowed "
                "(set HUBBAHUBBA_ALLOW_CUSTOM_VAULT=1 only in offline test harnesses)."
            )
    return path


def extract_json_object(raw_text: str) -> dict[str, object]:
    """Extract the first valid JSON object from model output."""
    cleaned = THINK_BLOCK_RE.sub("", raw_text).strip()
    if not cleaned:
        raise VaultError("omp-vault returned empty output")

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass

    for match in FENCE_RE.finditer(cleaned):
        try:
            parsed = json.loads(match.group(1))
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            continue

    decoder = json.JSONDecoder()
    for idx, ch in enumerate(cleaned):
        if ch != "{":
            continue
        try:
            parsed, _ = decoder.raw_decode(cleaned[idx:])
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed

    snippet = cleaned[:240].replace("\n", " ")
    raise VaultError(f"omp-vault output did not contain a valid JSON object: {snippet!r}")


def _invoke_vault_once(prompt: str, config: Config, stage_name: str) -> str:
    vault_bin = resolve_vault_bin(config)

    with tempfile.TemporaryDirectory(prefix=f"hubbahubba-{stage_name}-") as tmp:
        tmp_dir = Path(tmp)
        os.chmod(tmp_dir, 0o700)
        prompt_path = tmp_dir / "prompt.md"
        fd = os.open(prompt_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(prompt)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise

        cmd = [
            str(vault_bin),
            "-p",
            "--no-session",
            "--no-tools",
            "--no-extensions",
            "--no-skills",
            "--no-rules",
            "--no-context-files",
            "--no-title",
            "--mode",
            "text",
            f"@{prompt_path}",
            "Read the attached prompt file and output ONLY the requested valid JSON object.",
        ]

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=config.vault_timeout,
                cwd=str(tmp_dir),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise VaultError(
                f"omp-vault timed out after {config.vault_timeout}s during {stage_name}"
            ) from exc
        except OSError as exc:
            raise VaultError(f"Failed to execute omp-vault ({vault_bin}): {exc}") from exc

        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            first_line = err.splitlines()[0] if err else f"exit code {proc.returncode}"
            raise VaultError(f"omp-vault failed during {stage_name}: {first_line}")

        return proc.stdout


def run_vault_json(
    prompt: str,
    config: Config,
    *,
    required_keys: tuple[str, ...],
    stage_name: str,
) -> dict[str, object]:
    """Run omp-vault and parse + validate a required JSON object, retrying once on bad JSON."""
    raw = _invoke_vault_once(prompt, config, stage_name)
    try:
        parsed = extract_json_object(raw)
        missing = [key for key in required_keys if key not in parsed]
        if not missing:
            return parsed
        parse_err = f"missing required keys: {', '.join(missing)}"
    except VaultError as exc:
        parse_err = str(exc)

    repair_prompt = (
        f"Your previous response could not be parsed ({parse_err}).\n"
        f"Return ONLY one valid JSON object containing these top-level keys: "
        f"{', '.join(required_keys)}. No prose, no markdown fences.\n\n"
        f"--- ORIGINAL INSTRUCTIONS ---\n{prompt}"
    )
    retry_raw = _invoke_vault_once(repair_prompt, config, f"{stage_name}-retry")
    parsed = extract_json_object(retry_raw)
    missing = [key for key in required_keys if key not in parsed]
    if missing:
        raise VaultError(
            f"omp-vault output for {stage_name} still missing keys after retry: "
            f"{', '.join(missing)}"
        )
    return parsed
