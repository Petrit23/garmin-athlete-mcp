"""Paths and settings. Everything is overridable with environment variables."""

from __future__ import annotations

import os
from pathlib import Path


def _xdg(var: str, fallback: str) -> Path:
    base = os.environ.get(var)
    return Path(base).expanduser() if base else Path(fallback).expanduser()


def data_dir() -> Path:
    """Where the local archive and downloaded FIT files live."""
    override = os.environ.get("GARMIN_ATHLETE_DATA_DIR")
    path = Path(override).expanduser() if override else _xdg("XDG_DATA_HOME", "~/.local/share") / "garmin-athlete-mcp"
    path.mkdir(parents=True, exist_ok=True)
    return path


def archive_path() -> Path:
    return data_dir() / "archive.sqlite3"


def fit_dir() -> Path:
    path = data_dir() / "fit"
    path.mkdir(parents=True, exist_ok=True)
    return path


def plan_path() -> Path:
    """The athlete's plan file (TOML): profile, races and planned sessions."""
    override = os.environ.get("GARMIN_ATHLETE_PLAN")
    if override:
        return Path(override).expanduser()
    return _xdg("XDG_CONFIG_HOME", "~/.config") / "garmin-athlete-mcp" / "plan.toml"
