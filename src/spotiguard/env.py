"""Lightweight .env file loader and updater without external dependencies."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path


def load_dotenv(path: Path = Path(".env"), override: bool = False) -> dict[str, str]:
    """Load key-value pairs from a .env file into os.environ."""
    loaded: dict[str, str] = {}
    if not path.is_file():
        return loaded

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if not key:
            continue
        loaded[key] = value
        if override or key not in os.environ:
            os.environ[key] = value

    return loaded


def save_dotenv(updates: dict[str, str], path: Path = Path(".env")) -> None:
    """Write or update keys in a .env file while preserving other lines."""
    existing_lines: list[str] = []
    if path.is_file():
        existing_lines = path.read_text(encoding="utf-8").splitlines()

    remaining = dict(updates)
    new_lines: list[str] = []

    for line in existing_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            candidate_key = stripped.partition("=")[0].strip()
            if candidate_key.startswith("export "):
                candidate_key = candidate_key[len("export ") :].strip()
            if candidate_key in remaining:
                val = remaining.pop(candidate_key)
                new_lines.append(f"{candidate_key}={_format_env_value(val)}")
                continue
        new_lines.append(line)

    for key, val in remaining.items():
        new_lines.append(f"{key}={_format_env_value(val)}")

    content = "\n".join(new_lines) + "\n"
    path.write_text(content, encoding="utf-8")

    # Windows and some filesystems do not support POSIX file modes.
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)


def _format_env_value(value: str) -> str:
    """Quote values that contain whitespace or shell metacharacters."""
    if not value:
        return '""'
    if any(ch in value for ch in (" ", "\t", "#", '"', "'")):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value
