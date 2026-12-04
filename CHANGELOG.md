# Changelog

## 0.1.0 (unreleased)

- Every Garmin Personal API endpoint (28) as read-only tools, with automatic splitting of
  long date ranges and trimming of all-day sample arrays.
- Training load: TRIMP, ATL/CTL/TSB, ACWR, monotony/strain, weekly volume.
- Readiness score from HRV, resting HR, sleep, Body Battery and fatigue against the
  athlete's own baseline.
- FIT analysis: laps, km/mile splits, time in zones, aerobic decoupling, best efforts.
- Plan file (TOML) with races and sessions; `get_training_context`.
- Local SQLite archive; `sync` command.
- Demo mode (`--demo`), 4 prompts, model-graded evals.
