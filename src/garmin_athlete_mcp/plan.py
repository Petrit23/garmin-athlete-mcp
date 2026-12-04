"""The athlete's own context: profile, target races and planned sessions.

Garmin knows what you did. It doesn't know what you're training for. A small TOML
file fills that gap so answers can be about *your* plan:

    [athlete]
    sex = "male"            # used by the TRIMP formula
    max_hr = 192            # optional: overrides Garmin's max HR (used for training load)
    zone_floors = [115, 134, 152, 167, 179]   # optional: Z1-Z5 lower bounds; else Garmin's zones
    resting_hr = 44         # optional: otherwise taken from Garmin
    pace_units = "mph"      # mph | per_km | per_mile  (how you like paces shown)
    notes = "Trains mostly on a treadmill."

    [[races]]
    name = "Barcelona Marathon"
    date = 2027-03-14
    distance = "marathon"
    goal = "sub 3:30"
    priority = "A"

    [[sessions]]
    date = 2026-12-06
    type = "long"
    description = "18 km easy at 7.5 mph"
    distance_km = 18
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

EXAMPLE = __doc__.split("\n\n", 2)[2] if __doc__ else ""


@dataclass
class Plan:
    athlete: dict[str, Any] = field(default_factory=dict)
    races: list[dict[str, Any]] = field(default_factory=list)
    sessions: list[dict[str, Any]] = field(default_factory=list)
    source: str | None = None

    @property
    def exists(self) -> bool:
        return self.source is not None

    def upcoming_races(self, on: date, horizon_days: int = 400) -> list[dict[str, Any]]:
        out = []
        for r in self.races:
            d = _as_date(r.get("date"))
            if d and on <= d <= on + timedelta(days=horizon_days):
                out.append({**r, "date": d.isoformat(), "days_out": (d - on).days, "weeks_out": round((d - on).days / 7, 1)})
        return sorted(out, key=lambda r: r["days_out"])

    def sessions_between(self, start: date, end: date) -> list[dict[str, Any]]:
        out = []
        for s in self.sessions:
            d = _as_date(s.get("date"))
            if d and start <= d <= end:
                out.append({**s, "date": d.isoformat()})
        return sorted(out, key=lambda s: s["date"])


def _as_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def load_plan(path: Path) -> Plan:
    if not path.exists():
        return Plan()
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    return Plan(
        athlete=data.get("athlete", {}),
        races=data.get("races", []),
        sessions=data.get("sessions", []),
        source=str(path),
    )
