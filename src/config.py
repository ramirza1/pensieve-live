"""
Settings loader: config.yaml (shared defaults) + config.local.yaml (your personal settings).

Anything you put in config.local.yaml overrides the same key in config.yaml; nested
sections are merged key by key, so you only list what you change, e.g.

    # config.local.yaml
    vault:
      path: 'C:\\Users\\you\\Documents\\pensieve-vault'
      git_autopush: true
    paths:
      taxonomy: taxonomy.local.csv

Keep personal values in config.local.yaml, so pulling a new version of Pensieve
(which may change config.yaml) never clashes with them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

LOCAL_NAME = "config.local.yaml"


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    return data if isinstance(data, dict) else {}


def deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(root: Path) -> dict[str, Any]:
    root = Path(root)
    return deep_merge(_read(root / "config.yaml"), _read(root / LOCAL_NAME))


def resolve_path(root: Path, value: str | None, default: str) -> Path:
    """A path setting: absolute as given, or relative to the project root."""
    p = Path(str(value or default)).expanduser()
    return p if p.is_absolute() else Path(root) / p
