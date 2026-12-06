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


# Tools served by the "analysis" menu: the computed tools plus the few raw endpoints the analysis
# tools can't answer (food log, weight, advanced activity search).
ANALYSIS_TOOLS = frozenset({
    "get_training_context", "get_day", "get_readiness", "get_training_load", "get_trend",
    "analyze_activity", "get_best_efforts", "list_activities", "sync_history", "archive_status",
    "get_plan_template", "get_food_log", "get_weight", "search_activities",
})


def tool_filter() -> frozenset[str] | None:
    """Which tools to serve, from GARMIN_ATHLETE_TOOLS: unset or "all" = every tool,
    "analysis" = the analysis menu above, or a comma-separated list of tool names."""
    raw = os.environ.get("GARMIN_ATHLETE_TOOLS", "").strip()
    if not raw or raw.lower() == "all":
        return None
    if raw.lower() == "analysis":
        return ANALYSIS_TOOLS
    return frozenset(t.strip() for t in raw.split(",") if t.strip())
