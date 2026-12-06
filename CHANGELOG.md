# Changelog

## Unreleased

- Tool descriptions say when to use which: `get_day` for single-day questions, `get_sleep` /
  `get_hrv` / `get_heart_rate` only for detail it doesn't include, `get_trend` over the raw
  `*_summaries` tools for trends, `analyze_activity` over `get_activity` for laps and zones.
- `--tools` / `GARMIN_ATHLETE_TOOLS`: serve all tools (default), the 14-tool `analysis` menu,
  or a custom list.
- Evals: `--tools` and `--repeat`, token and turn counts per case, and `evals/compare.py` to
  compare two runs. Thanks to the r/mcp thread for the suggestion.

## 0.1.1 (2026-12-05)

- `get_training_load`: long ranges now report `week_load` (sum of the 7 days) per weekly point instead of a single day's load, so rest days no longer look like zero-load weeks.
- PyPI project links, Dockerfile, `glama.json`, Docker check in CI.
- README: ChatGPT/Codex setup, PyPI install, badges.

## 0.1.0 (2026-12-05)

- Every Garmin Personal API endpoint (28) as read-only tools, with automatic splitting of
  long date ranges and trimming of all-day sample arrays.
- Training load: TRIMP, ATL/CTL/TSB, ACWR, monotony/strain, weekly volume.
- Readiness score from HRV, resting HR, sleep, Body Battery and fatigue against the
  athlete's own baseline.
- FIT analysis: laps, km/mile splits, time in zones, aerobic decoupling, best efforts.
- Plan file (TOML) with races and sessions; `get_training_context`.
- Local SQLite archive; `sync` command.
- Demo mode (`--demo`), 4 prompts, model-graded evals.
