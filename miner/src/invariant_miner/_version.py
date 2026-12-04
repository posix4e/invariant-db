"""Single source of truth for the `invariant-miner` package version."""

from __future__ import annotations

import importlib.metadata
import tomllib
from pathlib import Path


def _read_version() -> str:
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    if pyproject.is_file():
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        project = data.get("project")
        if isinstance(project, dict) and isinstance(project.get("version"), str):
            return project["version"]
    try:
        return importlib.metadata.version("invariant-miner")
    except importlib.metadata.PackageNotFoundError:
        return "0.3.0"


__version__ = _read_version()
