from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(os.environ.get("JOBAGENT_HOME", Path.cwd()))


# Names this process took from .env. They are for jobagent only and are not passed on to
# Claude Code, so a stray setting there can never redirect or break Claude's connection.
DOTENV_KEYS: set[str] = set()
# Line numbers in .env that are not NAME=value and were ignored (shown by `jobagent doctor`)
DOTENV_IGNORED: list[tuple[int, str]] = []


def load_dotenv(path: Path) -> None:
    """Minimal .env reader: NAME=value lines; real environment variables win."""
    if not path.exists():
        return
    DOTENV_IGNORED.clear()
    for n, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            DOTENV_IGNORED.append((n, line))
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if value[:1] in ("'", '"') and value[:1] in value[1:]:
            value = value[1:value.index(value[0], 1)]
        else:
            value = value.split(" #", 1)[0].strip()   # NAME=value  # comment
        if key and key not in os.environ:
            os.environ[key] = value
            DOTENV_KEYS.add(key)


def _load_yaml(path: Path, example: Path) -> dict[str, Any]:
    if not path.exists():
        raise SystemExit(
            f"Missing {path.name}. Copy {example.name} to {path.name} and fill it in."
        )
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


@dataclass
class Settings:
    root: Path
    config: dict[str, Any]
    profile: dict[str, Any]

    @property
    def data_dir(self) -> Path:
        d = self.root / "data"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def db_path(self) -> Path:
        return self.data_dir / "jobs.sqlite3"

    def section(self, *keys: str, default: Any = None) -> Any:
        node: Any = self.config
        for key in keys:
            if not isinstance(node, dict) or key not in node:
                return default
            node = node[key]
        return node


def secret(name: str) -> str:
    """Non-secret settings come from .env; secrets from the OS credential store (see vault.py)."""
    from . import vault
    return vault.get(name)


def load_settings(root: Path | None = None) -> Settings:
    root = root or ROOT
    load_dotenv(root / ".env")
    config = _load_yaml(root / "config.yaml", root / "config.example.yaml")
    profile = _load_yaml(root / "profile.yaml", root / "profile.example.yaml")
    return Settings(root=root, config=config, profile=profile)


def set_config_value(root: Path, key: str, value: str) -> bool:
    """Change one top-level `key: value` line in config.yaml, keeping comments. Returns True if changed."""
    import re

    path = root / "config.yaml"
    text = path.read_text(encoding="utf-8")
    new, n = re.subn(rf"(?m)^{re.escape(key)}:\s*[^#\n]*", f"{key}: {value}", text, count=1)
    if n:
        path.write_text(new, encoding="utf-8")
    return bool(n)
