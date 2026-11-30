from __future__ import annotations

import os
from pathlib import Path

from agent.config import ConfigError


def load_workspace_secrets(workspace: Path) -> Path | None:
    path = workspace.resolve() / ".agent" / "secrets.env"
    if not path.exists():
        return None

    for key, value in _read_pairs(path):
        if key not in os.environ:
            os.environ[key] = value
    return path


def workspace_secret_keys(workspace: Path) -> tuple[str, ...]:
    path = workspace.resolve() / ".agent" / "secrets.env"
    if not path.exists():
        return ()
    return tuple(dict.fromkeys(key for key, _ in _read_pairs(path)))


def _read_pairs(path: Path):
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"Could not read secrets file {path}.") from exc

    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key.removeprefix("export ").strip()
        if key:
            yield key, _unquote(value.strip())


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value
