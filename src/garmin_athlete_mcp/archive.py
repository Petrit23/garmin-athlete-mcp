"""Local SQLite archive of your own Garmin data.

Why: Garmin's API doesn't promise how far back it reaches, trend questions need
months of history, and re-fetching the same past days on every question is slow
and wasteful. Past days are fetched once; the last couple of days are always
refreshed because Garmin keeps updating them (late syncs, sleep scored later).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from .api import GarminApi, chunk_range
from .metrics import activity_date

SCHEMA = """
CREATE TABLE IF NOT EXISTS daily (
    day TEXT NOT NULL, kind TEXT NOT NULL, json TEXT, fetched_at TEXT NOT NULL,
    PRIMARY KEY (day, kind)
);
CREATE TABLE IF NOT EXISTS activities (
    id INTEGER PRIMARY KEY, day TEXT, type TEXT, name TEXT, json TEXT NOT NULL, fetched_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS activities_day ON activities(day);
CREATE TABLE IF NOT EXISTS coverage (
    kind TEXT NOT NULL, day TEXT NOT NULL, fetched_at TEXT NOT NULL, PRIMARY KEY (kind, day)
);
"""

REFRESH_RECENT_DAYS = 2  # today and yesterday are re-fetched...
RECENT_REFRESH_SECONDS = 300  # ...but at most every 5 minutes

# Garmin reports the specific type (treadmill_running, trail_running...). A filter on the
# parent type should include its children.
TYPE_FAMILIES = {
    "running": {"running", "treadmill_running", "trail_running", "track_running", "indoor_running", "street_running",
                "ultra_run", "virtual_run", "obstacle_run"},
    "cycling": {"cycling", "road_biking", "mountain_biking", "gravel_cycling", "indoor_cycling", "virtual_ride",
                "e_bike_fitness", "e_bike_mountain", "cyclocross", "track_cycling", "bmx", "recumbent_cycling"},
    "swimming": {"swimming", "lap_swimming", "open_water_swimming"},
    "walking": {"walking", "casual_walking", "speed_walking", "hiking"},
}


def type_matches(activity_type: str | None, wanted: str) -> bool:
    if activity_type is None:
        return False
    family = TYPE_FAMILIES.get(wanted)
    if family:
        return activity_type in family
    return activity_type == wanted


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _days(start: date, end: date) -> Iterator[date]:
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


# kind -> (range-limit key, fetcher(api, start, end) -> list of (day, record))
def _hrv(api: GarminApi, s: date, e: date) -> list[tuple[date, Any]]:
    resp = api.ranged("hrv_summaries", s, e, lambda c, a, b: c.get_daily_hrv_summaries(a, b)) or {}
    items = resp.get("hrvSummaries", []) if isinstance(resp, dict) else resp
    return [(date.fromisoformat(i["calendarDate"]), i) for i in items if i.get("calendarDate")]


def _sleep(api: GarminApi, s: date, e: date) -> list[tuple[date, Any]]:
    resp = api.ranged("sleep_summaries", s, e, lambda c, a, b: c.get_daily_sleep_summaries(a, b)) or []
    items = resp if isinstance(resp, list) else resp.get("dailySleepDTOList") or resp.get("data") or [resp]
    out = []
    for i in items:
        dto = i.get("dailySleepDTO", i) if isinstance(i, dict) else None
        if dto and dto.get("calendarDate"):
            out.append((date.fromisoformat(dto["calendarDate"]), i))
    return out


def _summary(api: GarminApi, s: date, e: date) -> list[tuple[date, Any]]:
    resp = api.ranged("daily_summaries", s, e, lambda c, a, b: c.get_daily_summaries(a, b)) or {}
    items = resp.get("data", []) if isinstance(resp, dict) else resp
    return [(date.fromisoformat(i["calendarDate"]), i) for i in items if i.get("calendarDate")]


def _vo2(api: GarminApi, s: date, e: date) -> list[tuple[date, Any]]:
    resp = api.ranged("vo2_max", s, e, lambda c, a, b: c.get_daily_vo2_max(a, b)) or []
    out = []
    for item in resp if isinstance(resp, list) else [resp]:
        for sport, v in (item or {}).items():
            if isinstance(v, dict) and v.get("calendarDate"):
                out.append((date.fromisoformat(v["calendarDate"]), item))
                break
    return out


FETCHERS: dict[str, Callable[[GarminApi, date, date], list[tuple[date, Any]]]] = {
    "hrv": _hrv,
    "sleep": _sleep,
    "summary": _summary,
    "vo2max": _vo2,
}
FETCH_WINDOW = {"hrv": 31, "sleep": 31, "summary": 90, "vo2max": 180}


class Archive:
    def __init__(self, path: Path, api: GarminApi | None = None, today: Callable[[], date] = date.today):
        self.path = path
        self.api = api
        self.today = today
        with self._conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ---- coverage bookkeeping ---------------------------------------------------------------
    def _missing(self, kind: str, start: date, end: date) -> list[date]:
        recent_cutoff = self.today() - timedelta(days=REFRESH_RECENT_DAYS - 1)
        stale_before = (datetime.now(timezone.utc) - timedelta(seconds=RECENT_REFRESH_SECONDS)).isoformat(timespec="seconds")
        with self._conn() as c:
            have = {r[0]: r[1] for r in c.execute(
                "SELECT day, fetched_at FROM coverage WHERE kind=? AND day BETWEEN ? AND ?",
                (kind, start.isoformat(), end.isoformat()))}
        return [d for d in _days(start, end)
                if d.isoformat() not in have or (d >= recent_cutoff and have[d.isoformat()] < stale_before)]

    def _mark(self, kind: str, start: date, end: date) -> None:
        now = _now()
        with self._conn() as c:
            c.executemany("INSERT OR REPLACE INTO coverage VALUES (?,?,?)",
                          [(kind, d.isoformat(), now) for d in _days(start, end)])

    @staticmethod
    def _spans(days: list[date], max_len: int) -> list[tuple[date, date]]:
        spans: list[tuple[date, date]] = []
        for d in sorted(days):
            if spans and d == spans[-1][1] + timedelta(days=1) and (d - spans[-1][0]).days < max_len:
                spans[-1] = (spans[-1][0], d)
            else:
                spans.append((d, d))
        return spans

    # ---- daily data ----------------------------------------------------------------------
    def ensure_daily(self, kind: str, start: date, end: date) -> None:
        end = min(end, self.today())
        if start > end or self.api is None:
            return
        for s, e in self._spans(self._missing(kind, start, end), FETCH_WINDOW[kind]):
            rows = FETCHERS[kind](self.api, s, e)
            now = _now()
            with self._conn() as c:
                c.executemany("INSERT OR REPLACE INTO daily VALUES (?,?,?,?)",
                              [(d.isoformat(), kind, json.dumps(rec), now) for d, rec in rows])
            self._mark(kind, s, e)

    def daily(self, kind: str, start: date, end: date, fetch: bool = True) -> dict[date, Any]:
        if fetch:
            self.ensure_daily(kind, start, end)
        with self._conn() as c:
            rows = c.execute("SELECT day, json FROM daily WHERE kind=? AND day BETWEEN ? AND ? ORDER BY day",
                             (kind, start.isoformat(), end.isoformat())).fetchall()
        return {date.fromisoformat(d): json.loads(j) for d, j in rows if j}

    # ---- activities ----------------------------------------------------------------------
    def ensure_activities(self, start: date, end: date) -> None:
        end = min(end, self.today())
        if start > end or self.api is None:
            return
        for s, e in self._spans(self._missing("activities", start, end), 366):
            for cs, ce in chunk_range(s, e, 366):
                acts = self.api.activities_between(cs, ce)
                self.store_activities(acts)
                self._mark("activities", cs, ce)

    def store_activities(self, acts: list[dict]) -> None:
        now = _now()
        rows = []
        for a in acts:
            if a.get("activityId") is None:
                continue
            d = activity_date(a)
            t = (a.get("activityType") or {}).get("typeKey")
            rows.append((a["activityId"], d.isoformat() if d else None, t, a.get("activityName"), json.dumps(a), now))
        with self._conn() as c:
            c.executemany("INSERT OR REPLACE INTO activities VALUES (?,?,?,?,?,?)", rows)

    def activities(self, start: date, end: date, activity_type: str | None = None, fetch: bool = True) -> list[dict]:
        if fetch:
            self.ensure_activities(start, end)
        q = "SELECT type, json FROM activities WHERE day BETWEEN ? AND ? ORDER BY day, id"
        with self._conn() as c:
            rows = c.execute(q, (start.isoformat(), end.isoformat())).fetchall()
        return [json.loads(j) for t, j in rows if not activity_type or type_matches(t, activity_type)]

    def stats(self) -> dict[str, Any]:
        with self._conn() as c:
            out = {}
            for kind, n, lo, hi in c.execute("SELECT kind, COUNT(*), MIN(day), MAX(day) FROM daily GROUP BY kind"):
                out[kind] = {"days": n, "from": lo, "to": hi}
            n, lo, hi = c.execute("SELECT COUNT(*), MIN(day), MAX(day) FROM activities").fetchone()
            out["activities"] = {"count": n, "from": lo, "to": hi}
        return out
