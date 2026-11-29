"""Configurable headless agent invocation for hubbahubba.

Supports built-in presets (`claude`, `omp`, `codex`) as well as arbitrary
custom command templates via `HUBBAHUBBA_AGENT_CMD`.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile

from .config import Config

THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
KNOWN_ENGINES = ("claude", "omp", "codex", "command")


class EngineError(RuntimeError):
    """Raised when the configured agent engine cannot be resolved, run, or parsed."""


@dataclass(frozen=True)
class EngineSpec:
    engine: str
    executable: str
    label: str


def _default_binary(engine: str) -> str:
    found = shutil.which(engine)
    if found:
        return found
    for candidate in (
        Path.home() / ".local" / "bin" / engine,
        Path.home() / "bin" / engine,
    ):
        if candidate.is_file():
            return str(candidate)
    return engine


def _resolve_executable(raw: str) -> Path:
    expanded = Path(raw).expanduser()
    if expanded.is_absolute() or "/" in raw:
        if not expanded.is_file():
            raise EngineError(f"Agent executable not found: {expanded}")
        if not os.access(expanded, os.X_OK):
            raise EngineError(f"Agent executable is not executable: {expanded}")
        return expanded
    found = shutil.which(raw)
    if not found:
        raise EngineError(
            f"Agent executable '{raw}' not found on PATH. "
            "Install it, set HUBBAHUBBA_AGENT_BIN, or configure HUBBAHUBBA_AGENT_CMD."
        )
    resolved = Path(found)
    if not os.access(resolved, os.X_OK):
        raise EngineError(f"Agent executable is not executable: {resolved}")
    return resolved


def resolve_engine(config: Config, *, stage_model: str | None = None) -> EngineSpec:
    """Validate and describe the active agent engine."""
    model = stage_model or config.model

    if config.agent_cmd:
        tokens = shlex.split(config.agent_cmd)
        if not tokens:
            raise EngineError("HUBBAHUBBA_AGENT_CMD is set but empty.")
        exe = _resolve_executable(tokens[0])
        label = exe.name + (f" ({model})" if model else "")
        return EngineSpec(engine="command", executable=str(exe), label=label)

    engine = config.engine.strip().lower()
    if engine not in KNOWN_ENGINES:
        raise EngineError(
            f"Unknown engine '{config.engine}'. Expected one of: {', '.join(KNOWN_ENGINES)} "
            "(or set HUBBAHUBBA_AGENT_CMD)."
        )
    if engine == "command":
        raise EngineError(
            "HUBBAHUBBA_ENGINE=command requires HUBBAHUBBA_AGENT_CMD to be set."
        )

    raw_bin = str(config.agent_bin) if config.agent_bin else _default_binary(engine)
    exe = _resolve_executable(raw_bin)
    base_label = exe.name if config.agent_bin else engine
    label = base_label + (f" ({model})" if model else "")
    return EngineSpec(engine=engine, executable=str(exe), label=label)


def extract_json_object(raw_text: str) -> dict[str, object]:
    """Extract the first valid JSON object from model output."""
    cleaned = THINK_BLOCK_RE.sub("", raw_text).strip()
    if not cleaned:
        raise EngineError("Agent returned empty output")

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
    raise EngineError(f"Agent output did not contain a valid JSON object: {snippet!r}")


def _build_invocation(
    spec: EngineSpec,
    config: Config,
    prompt: str,
    prompt_path: Path,
    model: str | None,
) -> tuple[list[str], str | None, dict[str, str]]:
    """Build (argv, stdin_text, extra_env) for the configured engine."""
    extra_args = shlex.split(config.agent_args) if config.agent_args else []
    extra_env: dict[str, str] = {}

    if spec.engine == "command":
        raw_tokens = shlex.split(config.agent_cmd or "")
        uses_file = any("{prompt_file}" in tok for tok in raw_tokens)
        argv = [spec.executable]
        for tok in raw_tokens[1:]:
            replaced = tok.replace("{prompt_file}", str(prompt_path))
            if "{model}" in replaced:
                replaced = replaced.replace("{model}", model or "")
                if not replaced:
                    continue
            argv.append(replaced)
        argv.extend(extra_args)
        stdin_text = None if uses_file else prompt
        return argv, stdin_text, extra_env

    if spec.engine == "claude":
        argv = [
            spec.executable,
            "--print",
            "--no-session-persistence",
            "--tools",
            "",
            "--disable-slash-commands",
            "--strict-mcp-config",
            "--settings",
            '{"disableAllHooks":true}',
        ]
        if model:
            argv.extend(["--model", model])
        argv.extend(extra_args)
        argv.append(
            "Read the instructions on stdin and output ONLY the requested valid JSON object."
        )
        extra_env.update(
            {
                "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
                "DISABLE_TELEMETRY": "1",
                "DISABLE_ERROR_REPORTING": "1",
            }
        )
        return argv, prompt, extra_env

    if spec.engine == "omp":
        argv = [
            spec.executable,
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
        ]
        if model:
            argv.extend(["--model", model])
        argv.extend(extra_args)
        argv.extend(
            [
                f"@{prompt_path}",
                "Read the attached prompt file and output ONLY the requested valid JSON object.",
            ]
        )
        return argv, None, extra_env

    if spec.engine == "codex":
        argv = [
            spec.executable,
            "exec",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
        ]
        if model:
            argv.extend(["-m", model])
        argv.extend(extra_args)
        argv.append("-")
        return argv, prompt, extra_env

    raise EngineError(f"Unsupported engine: {spec.engine}")


def _invoke_once(
    prompt: str,
    config: Config,
    stage_name: str,
    stage_model: str | None,
) -> str:
    spec = resolve_engine(config, stage_model=stage_model)
    model = stage_model or config.model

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

        cmd, stdin_text, extra_env = _build_invocation(
            spec, config, prompt, prompt_path, model
        )
        env = os.environ.copy()
        env.update(extra_env)

        try:
            proc = subprocess.run(
                cmd,
                input=stdin_text,
                capture_output=True,
                text=True,
                timeout=config.agent_timeout,
                cwd=str(tmp_dir),
                env=env,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise EngineError(
                f"{spec.label} timed out after {config.agent_timeout}s during {stage_name}"
            ) from exc
        except OSError as exc:
            raise EngineError(f"Failed to execute {spec.executable}: {exc}") from exc

        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            first_line = err.splitlines()[0] if err else f"exit code {proc.returncode}"
            raise EngineError(f"{spec.label} failed during {stage_name}: {first_line}")

        return proc.stdout


def run_agent_json(
    prompt: str,
    config: Config,
    *,
    required_keys: tuple[str, ...],
    stage_name: str,
    stage_model: str | None = None,
) -> dict[str, object]:
    """Run the configured agent and parse + validate a required JSON object, retrying once."""
    raw = _invoke_once(prompt, config, stage_name, stage_model)
    try:
        parsed = extract_json_object(raw)
        missing = [key for key in required_keys if key not in parsed]
        if not missing:
            return parsed
        parse_err = f"missing required keys: {', '.join(missing)}"
    except EngineError as exc:
        parse_err = str(exc)

    repair_prompt = (
        f"Your previous response could not be parsed ({parse_err}).\n"
        f"Return ONLY one valid JSON object containing these top-level keys: "
        f"{', '.join(required_keys)}. No prose, no markdown fences.\n\n"
        f"--- ORIGINAL INSTRUCTIONS ---\n{prompt}"
    )
    retry_raw = _invoke_once(repair_prompt, config, f"{stage_name}-retry", stage_model)
    parsed = extract_json_object(retry_raw)
    missing = [key for key in required_keys if key not in parsed]
    if missing:
        raise EngineError(
            f"Agent output for {stage_name} still missing keys after retry: "
            f"{', '.join(missing)}"
        )
    return parsed
