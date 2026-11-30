"""Load a .env file into the environment (no third-party dependency).

Hosts call `load_env()` before importing the core, because the model settings in `core/llm.py` are read at import.
Variables already set in the real environment win over the file, so deployments (App Service settings, CI secrets)
are never overridden by a stray local file.

Format: KEY=VALUE per line; blank lines and lines starting with # are ignored; an optional leading `export `;
values may be wrapped in single or double quotes; an unquoted value may end with an inline ` # comment`.
"""
from __future__ import annotations

import os
from pathlib import Path


def find_env_file(start: str | os.PathLike | None = None, name: str = ".env") -> Path | None:
    """The nearest `name` in `start` (default: the working directory) or any parent."""
    here = Path(start or os.getcwd()).resolve()
    for d in (here, *here.parents):
        p = d / name
        if p.is_file():
            return p
    return None


def parse_env(text: str) -> dict:
    out = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            hash_at = value.find(" #")
            if hash_at >= 0:
                value = value[:hash_at].rstrip()
        out[key] = value
    return out


def load_env(path: str | os.PathLike | None = None, override: bool = False) -> Path | None:
    """Load `path` (default: the nearest .env) into os.environ. Returns the file loaded, or None."""
    p = Path(path) if path else find_env_file()
    if not p or not p.is_file():
        return None
    for k, v in parse_env(p.read_text(encoding="utf-8")).items():
        if override or k not in os.environ:
            os.environ[k] = v
    return p
